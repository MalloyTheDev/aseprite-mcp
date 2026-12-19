"""Output-path helpers: resolve through the workspace sandbox with no-clobber protection.

Output-writing tools are **no-clobber by default**: `ensure_output_path` refuses to write
over an existing file unless `overwrite=True`. Sandbox/escape violations still raise
`WorkspaceError`; an existing-target conflict raises the caller's chosen error type
(`WorkspaceError` for sprite saves, `ExportError` for exports).

The pattern exports (``frames/walk_{frame}.png``) expand their names in Python
(`core.exportplan`) and put each literal path through `config.resolve` and the same
no-clobber check, so no pattern ever reaches Aseprite.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import stat
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from . import config
from .errors import WorkspaceError


def ensure_output_path(
    path: str,
    *,
    overwrite: bool = False,
    create_parent: bool = True,
    error_type: type = WorkspaceError,
) -> Path:
    """Resolve `path` through the workspace sandbox and enforce the no-clobber policy.

    - Resolves via `config.resolve` (rejects absolute/`..`-escaping paths unless
      `ASEPRITE_MCP_ALLOW_ABSOLUTE=1`, and creates the parent directory only after the
      path is confirmed safe).
    - If the target already exists and `overwrite` is False, raises `error_type`.
    - Returns the resolved absolute `Path`.

    `create_parent` defaults to True because Aseprite will not create an output folder
    itself; pass False to validate a target without touching the filesystem.
    """
    refuse_placeholders(str(path))
    # sandbox check, then the parent mkdir only once the path is confirmed safe
    resolved = config.resolve(str(path), create_parent=create_parent)
    if resolved.exists() and not overwrite:
        raise error_type(
            f"Output '{resolved}' already exists. Pass overwrite=True to replace it."
        )
    return resolved


# ===== braces ===========================================================================
# Aseprite fills placeholders into any filename it saves to, by the CLI or a script:
# {layer}, {tag}, {group}, and any brace word starting with "frame" ({frame+1}, {framex}),
# measured with Aseprite 1.3.18. Any difference between a model of that expansion and
# the real one can put a file outside the workspace, so no filename holding a brace is
# ever handed to Aseprite: single outputs and every path a script gets are refused here,
# `run_cli` refuses a brace in any filename argument, and the pattern exports expand their
# names in Python (`core.exportplan`).


def refuse_placeholders(path: str) -> None:
    """A file Aseprite saves or opens may not have a brace in its path. Every path handed
    to a script (`lua_path`) and every single output (`ensure_output_path`) goes here."""
    if "{" in str(path) or "}" in str(path):
        raise WorkspaceError(
            f"The path '{path}' contains a brace. Aseprite reads braces as placeholders "
            "and fills them in, writing files nobody named, so a single file's name may "
            "not have one. Patterns belong to export_frames, export_layers and export_tags.")


# ===== scratch files Aseprite reads or writes ===========================================
# A preview, a stamp from base64 and the health check pass a temporary file to Aseprite,
# and the brace rule above holds for those paths too. A temporary folder whose path holds
# a brace (TMP=C:\{work}\tmp) used to fail every such call with a refusal that blamed the
# file's name. The usual folder is used when it has no brace. Otherwise the files go in a
# private folder (`mkdtemp`: readable by this user only) made inside the first of the
# platform's standard temporary folders that has no brace and takes one: those folders
# are shared with every user of the machine (C:\Windows\Temp, /tmp), so files are never
# put in them directly. The private folder is made once per process and reused, and
# removed with what is in it when the process exits (issue 328: each server start that
# fell back used to leave one behind). With none to be had, the refusal names the
# temporary folder as the cause.
_SCRATCH: dict[str, str] = {}


def remove_scratch_folder() -> None:
    """Remove the private scratch folder, if this process made one. Run at exit."""
    made = _SCRATCH.pop("folder", None)
    if made:
        shutil.rmtree(made, ignore_errors=True)


atexit.register(remove_scratch_folder)


def _platform_temp_folders() -> list[str]:
    if sys.platform == "win32":
        folders = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Temp")
                   if os.environ.get("LOCALAPPDATA") else "",
                   os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "Temp"),
                   r"C:\Temp", r"C:\Tmp"]
    else:
        folders = ["/tmp", "/var/tmp", "/usr/tmp"]
    return [f for f in folders if f]


def _braced(path: str) -> bool:
    return "{" in path or "}" in path


def scratch_folder(candidates: list[str] | None = None) -> str:
    """A temporary folder whose path has no brace, for files handed to Aseprite.

    `candidates` replaces the platform's standard folders, for tests."""
    usual = tempfile.gettempdir()
    if not _braced(usual):
        return usual
    made = _SCRATCH.get("folder")
    if made and os.path.isdir(made):
        return made
    for folder in (_platform_temp_folders() if candidates is None else candidates):
        if _braced(folder) or not os.path.isdir(folder):
            continue
        # Neither the prefix nor mkdtemp's random part (letters, digits, "_") has a
        # brace, so the folder made inside one without a brace has none either.
        try:
            made = tempfile.mkdtemp(prefix="asemcp_scratch_", dir=folder)
        except OSError:
            continue                # not one this user can write to
        _SCRATCH["folder"] = made
        return made
    raise WorkspaceError(
        f"The temporary folder '{usual}' has a brace in its path. Aseprite reads braces as "
        "placeholders, so it cannot be handed a file there, and no standard temporary "
        "folder without one could be written to. Set TMP and TEMP (TMPDIR on macOS and "
        "Linux) to a folder whose path has no brace, and start the server again.")


# ===== staging for the pattern exports ================================================
# A pattern export (export_frames, export_layers, export_tags) used to hand Aseprite the
# final paths after checking them, so anything another process did in between (a target
# created, a folder swapped for a link) went unseen while the render ran, which grows with
# the number of files (issue 317). Aseprite now renders into a private folder made for the
# one call, and the server copies each file into place itself (`core.placement`).
#
# The folder is made by `tempfile.mkdtemp` in the temporary folder `scratch_folder` picks,
# outside the workspace, so a second writer in the workspace has no way into it: measured
# on Windows (Python 3.12.13) the folder gets a protected ACL of SYSTEM, Administrators
# and OWNER RIGHTS only, nothing inherited; on POSIX mkdtemp makes it mode 0700. It is
# still checked after the render (`verify_staging`), as a second line, and removed
# without following a link on every way out of the call, and at exit for a call still
# running then. There is no sweep: a folder is left behind only when the process is
# killed, it holds the caller's own export, in the caller's own temporary folder, which
# the system's temporary-file cleaning covers; a sweep of a shared temporary folder would
# have to prove whose folder it is and that nothing is using it, for little gain.
_LIVE_STAGING: dict[str, tuple[int, int]] = {}
_LIVE_LOCK = threading.Lock()
STAGING_PREFIX = "asemcp_exp_"


def file_stamp(status: os.stat_result) -> tuple[int, ...] | None:
    """What tells one file from another that later took its place: None when the volume
    reports no identity (inode 0).

    On Windows the file ID: NTFS puts a sequence number in its top bits, so a file
    created after another was deleted never gets the same ID (measured, 200 of 200
    differed though the record was reused). POSIX volumes reuse a freed inode at once
    (measured on ext4: the same inode 200 times in 200 for a file deleted and created
    again), so the inode's change time joins it: it is set when the file is made and
    cannot be set back by its owner (measured: 200 of 200 differed). It also moves when
    the file is renamed or its metadata changes, so a stamp is taken after this server's
    last change to the file, and a change by anyone else counts as the file changing.

    The size joins it too, for free: anything that changes a file's size moves its change
    time anyway, so it adds no false alarm, and it tells apart a new file of another size
    made within one tick of a coarse change time (whole seconds on HFS+; on Linux before
    6.13 the kernel's coarse clock, a few milliseconds, even where the volume stores
    nanoseconds). A new file of the same size, made within one tick, on the same inode,
    is still not told apart; Python 3.12 has no birth time on Linux to add (`os.stat`
    does not use statx).
    """
    if not status.st_ino:
        return None
    if sys.platform == "win32":
        return (status.st_dev, status.st_ino)
    return (status.st_dev, status.st_ino, status.st_ctime_ns, status.st_size)


def _platform_has_folder_descriptors() -> bool:
    """Whether files can be opened, looked at, listed, renamed and removed relative to an
    open folder, never through a link: what staging and placement do through a held
    folder on POSIX.

    Checked against CPython's own sets, entry by entry. `os.replace` is never in
    `os.supports_dir_fd`, though it takes `src_dir_fd`/`dst_dir_fd` wherever `os.rename`
    does (both are `renameat`; CPython lists only `os.rename`, measured on Python 3.12.13
    and 3.14.4, Linux), so `os.rename` stands for it. True on Linux and macOS; False on
    Windows, which has none of them.
    """
    return (all(f in os.supports_dir_fd for f in (os.open, os.stat, os.unlink, os.rename))
            and os.stat in os.supports_follow_symlinks and os.listdir in os.supports_fd
            and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"))


# Decided once, at import: the sets hold the functions themselves, so asking later would
# depend on nothing having replaced `os.listdir` and the like in the meantime.
_FOLDER_DESCRIPTORS = _platform_has_folder_descriptors()


def folder_descriptors() -> bool:
    """`_platform_has_folder_descriptors`, as decided at import."""
    return _FOLDER_DESCRIPTORS


def plain_folder(status: os.stat_result) -> bool:
    """An lstat result that is a real folder: not a symlink, and not a Windows junction or
    other reparse point (a junction is a directory to lstat; its attribute tells it apart)."""
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISDIR(status.st_mode) and not getattr(status, "st_file_attributes", 0) & reparse


def plain_file(status: os.stat_result) -> bool:
    """An lstat result that is an ordinary file with one name: not a link of either kind."""
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return (stat.S_ISREG(status.st_mode) and status.st_nlink == 1
            and not getattr(status, "st_file_attributes", 0) & reparse)


class Staging:
    """One export's private folder, and its identity when it was made.

    `fd`, on POSIX once `verify_staging` has checked the folder, is that folder held open:
    the staged files are read through it (`placement.Move.folder_fd`), so the reads are of
    the folder that was checked even if its path is swapped afterwards. Closed when the
    `staging` block ends."""

    def __init__(self, path: Path, ident: tuple[int, int]) -> None:
        self.path = path
        self.ident = ident
        self.fd: int | None = None

    def release(self) -> None:
        if self.fd is not None:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = None


def remove_staging(folder: str | Path, ident: tuple[int, int] | None) -> None:
    """Remove a staging folder and what is in it, never following a link.

    Only the folder that was made (same identity, still a plain folder) is emptied; a link
    or junction put in its place is removed as a link and what it leads to is left alone.
    `shutil.rmtree` does not descend into a link or junction inside the folder either.
    Never raises.
    """
    try:
        status = os.lstat(folder)
    except OSError:
        return
    try:
        if plain_folder(status) and (ident is None or (status.st_dev, status.st_ino) == ident):
            shutil.rmtree(folder, ignore_errors=True)
        elif stat.S_ISDIR(status.st_mode) and not stat.S_ISLNK(status.st_mode):
            os.rmdir(folder)                    # a junction: the link goes, not its target
        elif stat.S_ISLNK(status.st_mode):
            os.unlink(folder)
    except OSError:
        pass


def _inside(path: str, folder: str) -> bool:
    """Whether `path` is `folder` or lies inside it, by file identity, so that any
    spelling of either (a link, an 8.3 short name, `\\\\localhost\\C$`) is seen through."""
    try:
        mark = os.stat(folder)
    except OSError:
        return False
    if not mark.st_ino:
        # No identity to compare (FAT, some shares): by the resolved path instead.
        return _plain_under(os.path.realpath(path), os.path.realpath(folder))
    for step in (Path(path), *Path(path).parents):
        try:
            if os.path.samestat(os.stat(step), mark):
                return True
        except OSError:
            continue
    return False


def _plain_under(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


@contextlib.contextmanager
def staging() -> Iterator[Staging]:
    """A fresh private folder outside the workspace for one export's files, removed when
    the block ends, by any route out of it.

    The folder's path is resolved once, here: the temporary folder may be reached through
    a link (macOS's /var is a link to /private/var; TMP may be a junction or an 8.3 short
    name), and `verify_staging` compares where the folder leads after the render with
    where it led when it was made. A temporary folder inside the workspace is refused:
    anything else writing in the workspace could then swap the staging folder, which is
    the hole staging outside the workspace closes.
    """
    root = os.path.realpath(scratch_folder())
    ws = str(config.resolved_workspace())
    if _inside(root, ws):
        raise WorkspaceError(
            f"The temporary folder {root} is inside the workspace {ws}. A pattern export "
            "renders into a private folder made there, and inside the workspace anything "
            "else that writes there could swap it while Aseprite runs. TMP or TEMP (TMPDIR "
            "on macOS and Linux) may be set to a folder in the workspace, or the workspace "
            "may hold the usual temporary folder, as a drive root or a home folder does. "
            "Set TMP and TEMP (TMPDIR on macOS and Linux) to a folder outside the "
            "workspace, and start the server again. Nothing was exported.")
    made = tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=root)
    folder = os.path.realpath(made)
    status = os.lstat(folder)
    ident = (status.st_dev, status.st_ino)
    first = os.lstat(made)
    if not plain_folder(status) or (first.st_dev, first.st_ino) != ident:
        remove_staging(made, (first.st_dev, first.st_ino))
        raise WorkspaceError(f"The export's working folder {made} changed as it was made. "
                             "Nothing was exported.")
    with _LIVE_LOCK:
        _LIVE_STAGING[folder] = ident
    stage = Staging(Path(folder), ident)
    try:
        yield stage
    finally:
        stage.release()
        remove_staging(folder, ident)
        with _LIVE_LOCK:
            _LIVE_STAGING.pop(folder, None)


def _hold(folder: Path) -> tuple[int | None, Callable[[], None]]:
    """The folder held for a look at it, and how to let it go.

    On POSIX an open descriptor, never through a link, that the look (and later the
    reading of the staged files) is made through. On Windows a handle that does not let
    anyone else delete or rename the folder, or any folder above it, while it is held
    (measured: WinError 32 for the folder, WinError 5 for its parent), so what is looked
    at cannot be swapped part-way; the descriptor is None there and the look goes by path.
    A POSIX platform without the calls `folder_descriptors` needs gets neither, and the
    look goes by path, as it did before the folder was held.
    """
    if os.name == "nt":
        import _winapi
        # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES; share read and write, not delete;
        # OPEN_EXISTING; FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT.
        handle = _winapi.CreateFile(str(folder), 0x1 | 0x80, 0x1 | 0x2, 0, 3,
                                    0x02000000 | 0x00200000, 0)
        return None, lambda: _winapi.CloseHandle(handle)
    if not folder_descriptors():
        return None, lambda: None
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0))
    return fd, lambda: os.close(fd)


def verify_staging(stage: Staging, names: list[str]) -> tuple[list[int], list[str], dict]:
    """Look at the staging folder after the render, before anything in it is used.

    Raises WorkspaceError unless the folder is the one made (same identity, a plain
    folder, where it was). Returns the indices of `names` that are missing or are not
    ordinary single-name files (a link, a folder, a hard link to some other file), the
    names of anything else in it, and the identity of each good file, which placement
    checks again when it opens the file.

    The folder is held (`_hold`) from before its identity is checked until the listing
    is done, so the listing is of the folder that was checked: a swap part-way through
    used to be read as missing and unlisted files rather than as a replaced folder. On
    POSIX the descriptor is then kept on `stage.fd` for reading the staged files.
    """
    try:
        fd, release = _hold(stage.path)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError):
            raise WorkspaceError(f"The export's working folder {stage.path} is gone ({exc}). "
                                 "Nothing was exported.") from None
        _replaced(stage)                    # a link where the folder was (ELOOP), or worse
    try:
        try:
            status = os.fstat(fd) if fd is not None else os.lstat(stage.path)
            real = os.path.realpath(stage.path)
        except OSError:
            _replaced(stage)
        if (not plain_folder(status) or (status.st_dev, status.st_ino) != stage.ident
                or os.path.normcase(real) != os.path.normcase(str(stage.path))):
            _replaced(stage)
        listed = os.listdir(fd if fd is not None else stage.path)
        wanted = {name: i for i, name in enumerate(names)}
        found: dict[str, tuple[int, ...] | None] = {}
        extra: list[str] = []
        for name in sorted(listed):
            try:
                entry = (os.stat(name, dir_fd=fd, follow_symlinks=False) if fd is not None
                         else os.lstat(stage.path / name))
            except OSError:
                extra.append(name)
                continue
            if name in wanted and plain_file(entry):
                found[name] = file_stamp(entry)
            else:
                extra.append(name)
    except BaseException:
        release()
        raise
    if fd is None:
        release()
    else:
        stage.release()
        stage.fd = fd
    missing = sorted(i for name, i in wanted.items() if name not in found)
    bad = [name for name in extra if name in wanted]
    return missing, [n for n in extra if n not in bad] + bad, found


def _replaced(stage: Staging):
    """Refuse a staging folder that is not the one made. Aseprite wrote through the path
    while the folder was not ours, so its files may be wherever the replacement led."""
    try:
        real = os.path.realpath(stage.path)
    except OSError:
        real = str(stage.path)
    led = "" if os.path.normcase(real) == os.path.normcase(str(stage.path)) \
        else f" (the path now leads to {real})"
    raise WorkspaceError(
        f"The export's working folder {stage.path} was replaced while Aseprite ran{led}, "
        "so nothing was put in place. Aseprite may have written the rendered files wherever "
        "the replacement led; this server neither placed nor removed anything there.")


def remove_live_staging() -> None:
    """Remove the staging folders this process is still using. Run at exit."""
    with _LIVE_LOCK:
        folders = list(_LIVE_STAGING.items())
        _LIVE_STAGING.clear()
    for folder, ident in folders:
        remove_staging(folder, ident)


atexit.register(remove_live_staging)


# ===== the selection sidecar ==========================================================
# A selection is not stored in the .aseprite file, so it is kept in a `.msk` beside the
# sprite and reloaded whenever that sprite is opened. The suffix lives here, with the rest
# of the path policy, because two different tools need to agree on it: the selection tools
# that write it and the sprite tools that have to throw it away.
SELECTION_SUFFIX = ".msk"


def selection_sidecar(sprite_path: Path) -> Path:
    """Where this sprite's selection is kept.

    Beside the sprite rather than in a subdirectory, so it is discoverable: someone
    looking at the workspace can see that a sprite has a selection attached.

    The suffix is *appended* to the whole filename (`hero.aseprite` ->
    `hero.aseprite.msk`) rather than replacing the extension, and that is the whole
    point of this function rather than a `with_suffix` call at each site.
    `with_suffix(".msk")` mapped `hero.aseprite` and `hero.png` onto one `hero.msk`,
    which is two sprites sharing one selection:

      * a selection set on `hero.aseprite` then scoped every edit to `hero.png`, with a
        rectangle measured against a different sprite's dimensions, and both calls
        reported `selection_applied: true` because from the Lua side it was;
      * `save_sprite_as("hero.aseprite", "hero.png")` called
        `discard_selection_sidecar` on the destination and deleted `hero.msk`, which was
        the *source's* selection, directly against the comment at that call site saying
        the source's own sidecar is untouched;
      * and the prelude derived the sidecar a third way, by stripping the last extension
        with a Lua pattern, which disagreed with `with_suffix` for any name whose final
        component begins with a dot: `.hidden` saved to `.hidden.msk` and loaded from
        `.msk`, so a selection on such a sprite was written and then never read.

    Appending removes all three at once, because the mapping from sprite to sidecar is
    now injective and the two derivations are the same operation. The Lua half lives in
    `core.luagen`'s `open_sprite`; the two have to be changed together, and
    `test_hardening` pins that they agree.
    """
    path = Path(sprite_path)
    return path.with_name(path.name + SELECTION_SUFFIX)


def discard_selection_sidecar(sprite_path: Path) -> bool:
    """Forget the selection belonging to a sprite that is being replaced.

    A selection is part of a sprite's state, and replacing the sprite replaces its state.
    Without this, `create_sprite(overwrite=True)` wrote a brand new sprite over an old one
    and left the old one's `.msk` sitting beside it, so the new sprite silently opened with
    a selection inherited from a sprite that no longer existed. Every edit outside that
    rectangle was then dropped, and the error that eventually surfaced came from a later
    call ("Nothing to shade: no pixel matched"), several steps from the cause and clean on
    a fresh workspace, which made it look like nondeterminism rather than a leftover file.

    Only for tools that write a *sprite*. An export still must not call this, but the
    reason is now only the obvious one, that an export is not a new sprite: since
    `selection_sidecar` appends rather than replacing the extension, `hero.png` and
    `hero.aseprite` no longer name one `hero.msk`, so an export that did call this would
    forget its own target's selection and not the source sprite's.

    Returns whether there was one to forget. A sidecar that exists and cannot be removed
    raises rather than being swallowed, because that is the bug this exists to prevent: the
    caller asked for the sprite to be replaced, and handing back a new sprite still carrying
    an old one's selection is the failure, not the error about it.
    """
    try:
        selection_sidecar(sprite_path).unlink()
    except FileNotFoundError:
        return False
    return True
