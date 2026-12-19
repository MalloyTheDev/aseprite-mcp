"""Putting rendered files in place: the last step of a pattern export (issue 317).

Aseprite renders a pattern export into a private staging folder outside the workspace
(`core.paths.staging`); this module then writes each file to its planned destination
itself. Checking a path and then letting Aseprite write it leaves a gap as long as the
render, in which another process could create a target the check found free, or swap a
destination folder for a link that leads out of the workspace. Here the gap is one
file's placement, and each step closes what it can:

* Every file is a fresh copy: the staged file is opened, checked to be the file the
  staging check saw, read, and written to a file this call creates exclusively. Nothing
  is linked or moved out of the staging folder, so nothing outside the destination is
  ever unlinked, and the staging folder's volume does not matter.
* **No-clobber** (`overwrite=False`) creates the final name exclusively, never through a
  link: `O_CREAT | O_EXCL | O_NOFOLLOW` on POSIX, and on Windows `CreateFile` with
  `CREATE_NEW` and `FILE_FLAG_OPEN_REPARSE_POINT`, because `os.open` with `O_EXCL` there
  follows a dangling symlink and creates the file it points to (measured, Python 3.12,
  NTFS). A target that appeared during the render is refused, never replaced.
* **Overwrite** writes a new file under a fresh exclusive name in the destination folder
  and `os.replace`s it onto the target, which replaces the name itself: a link at the
  name is replaced, not followed, and a reader sees the old bytes or the new. The new
  file is not fsynced first: that made a 2000-file export twice as slow (measured, 19 s
  against 8 s on Windows), and Aseprite's own saves, the old route, are not synced
  either, so a crash part-way can leave what it always could.
* **The folder** is checked against where it was planned to be, by `realpath`, before
  and after each file. Where the platform can (`paths.folder_descriptors`: Linux and
  macOS), it is also opened once without following a link and every operation is made
  relative to that descriptor, so a swap after the check cannot move where the file
  goes. Windows has no such descriptor; there the file's own handle is asked where the
  file really is (`GetFinalPathNameByHandle`) before it is let go, and a file that landed
  anywhere else is deleted through that handle, so exactly that file is removed, wherever
  it is. In no-clobber the handles are kept until the call ends, so a rollback deletes
  this call's files through them too, and a folder flapping between a folder and a
  junction cannot make it remove the wrong file or miss one silently. The handle kept
  only reads attributes, so other programs can read the placed files meanwhile.
* **At the end** each placed file must still be at its name (by identity): one that
  another program deleted, moved or replaced in the meantime fails the call, naming it,
  rather than being counted as written.
* **One file on two names** (issue 316): two planned paths that the volume takes as one
  file (case folding the name key did not know about, an 8.3 short name) are caught by
  identity: a name about to be written that already holds a file this call placed is
  refused, naming both items. A volume that reports no file identity (inode 0) is
  compared by normalised path instead, which cannot see that case but never refuses
  falsely.

Pure Python and no Aseprite, so every rule is tested in the pure tier.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .paths import file_stamp, folder_descriptors

# `os.replace` onto a file another program holds open fails on Windows with
# PermissionError (WinError 5); an indexer, an antivirus scan or an image viewer can hold
# one briefly. Retried this many times, after these pauses (about a second in all).
REPLACE_RETRIES = (0.1, 0.3, 0.6)
_sleep: Callable[[float], None] = time.sleep

_WINDOWS = sys.platform == "win32"


def _dir_fds() -> bool:
    """Whether operations can be made relative to an open folder without following a
    link (`paths.folder_descriptors`: Linux and macOS, not Windows)."""
    return folder_descriptors()


@dataclass
class Move:
    """One file to put in place: the staged file, its planned destination (absolute,
    resolved by `config.resolve`), how the caller names the item in a message, the
    staged file's identity as the staging check saw it (None: not checked), and, on
    POSIX, the staging folder as the check held it open: the file is then read through
    that descriptor, so it is read from the folder that was checked, not from whatever
    the path leads to now."""

    staged: Path
    target: Path
    said: str
    source: tuple[int, int] | None = None
    folder_fd: int | None = None


class PlacementFailed(Exception):
    """A file could not be put in place.

    `placed` lists, in order, the destinations written before the failure that are still
    this call's files. With no-clobber `rolled_back` is true and `left` lists those of
    them that could not be removed again (empty when the rollback is verified complete).
    `changed` lists those another program changed after they were placed (POSIX: same
    inode, newer change time); they are left as they are, removed by neither mode, and
    are not in `placed` or `left`.
    """

    def __init__(self, move: Move, reason: str, placed: list[Path], *,
                 rolled_back: bool = False, left: list[Path] | None = None,
                 changed: list[Path] | None = None,
                 cause: BaseException | None = None) -> None:
        super().__init__(f"{move.target} could not be put in place: {reason}")
        self.move = move
        self.reason = reason
        self.placed = placed
        self.rolled_back = rolled_back
        self.left = left or []
        self.changed = changed or []
        self.cause = cause


class _Changed(Exception):
    """The destination folder, or a file in it, is not where it was planned to be."""


class _Clash(Exception):
    """Two planned names turned out to be one file on this volume (issue 316)."""


def _plain(path: str | Path) -> str:
    r"""A path as compared here: case folded the platform's way, `\\?\` taken off."""
    text = str(path)
    if _WINDOWS and text.startswith(("\\\\?\\", "\\\\.\\")):
        text = "\\\\" + text[8:] if text[4:8].upper() == "UNC\\" else text[4:]
    return os.path.normcase(text)


def _same_path(a: str | Path, b: str | Path) -> bool:
    return _plain(a) == _plain(b)


def _identity(status: os.stat_result) -> tuple[int, int] | None:
    """A file's identity, or None when the volume does not report one (inode 0)."""
    return None if not status.st_ino else (status.st_dev, status.st_ino)


# ---------------------------------------------------------------- Windows handles
if _WINDOWS:
    import _winapi
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR,
                                               wintypes.DWORD, wintypes.DWORD]
    _k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _k32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                ctypes.c_void_p, wintypes.DWORD]
    _k32.SetFileInformationByHandle.restype = wintypes.BOOL
    _k32.ReOpenFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
    _k32.ReOpenFile.restype = wintypes.HANDLE
    _k32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                  ctypes.c_void_p, wintypes.DWORD]
    _k32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    _INVALID = wintypes.HANDLE(-1).value

    _GENERIC_WRITE, _DELETE = 0x40000000, 0x00010000
    _READ_ATTRIBUTES, _SYNCHRONIZE = 0x80, 0x00100000
    _SHARE_READ, _SHARE_WRITE, _SHARE_DELETE = 0x1, 0x2, 0x4
    _SHARE_ALL = _SHARE_READ | _SHARE_WRITE | _SHARE_DELETE
    _CREATE_NEW, _OPEN_REPARSE_POINT, _ATTRIBUTE_NORMAL = 1, 0x00200000, 0x80

    class _DispositionEx(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD)]

    class _Disposition(ctypes.Structure):
        _fields_ = [("DeleteFile", wintypes.BOOLEAN)]

    class _Standard(ctypes.Structure):              # FILE_STANDARD_INFO
        _fields_ = [("AllocationSize", ctypes.c_longlong), ("EndOfFile", ctypes.c_longlong),
                    ("NumberOfLinks", wintypes.DWORD), ("DeletePending", wintypes.BOOLEAN),
                    ("Directory", wintypes.BOOLEAN)]


def _reopen(raw: int, access: int) -> int:
    """Another handle on the very file `raw` is on, wherever it is now (not by name)."""
    new = _k32.ReOpenFile(raw, access, _SHARE_ALL, 0)
    if new is None or new == _INVALID:
        raise ctypes.WinError(ctypes.get_last_error())
    return new


class _Handle:
    """A file this call created, held open. On Windows a handle that can say where the
    file really is and delete exactly it; elsewhere nothing is held.

    The handle kept after writing asks only to read attributes, which takes no part in
    sharing: anyone may open, read, write, rename or delete the file while it is held, as
    they could a file Aseprite wrote (measured: Python's open, CreateFile with share-read
    only, and Aseprite opening the file all succeed; with the writing handle kept they got
    WinError 32 or Errno 13). Windows still refuses to rename or delete the folder the
    file is in, or any folder above it, while any handle on the file is open (measured:
    WinError 5), which is what keeping it is for. Deleting asks for a new handle with
    delete access on the same file; that fails while a reader holds it without sharing
    delete, and the caller then reports the file as not removed.
    """

    def __init__(self, raw: int | None, fd: int | None = None) -> None:
        self.raw = raw
        # POSIX: the descriptor the file was written through, open while the file is
        # being placed, so its inode cannot be freed and reused under another file while
        # it is compared by identity. Closed when the file is placed (`close_fd`): one
        # descriptor per file for a whole call would run past the usual limit of 1024.
        self.fd = fd

    def close_fd(self) -> None:
        if self.fd is not None:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = None

    def where(self) -> str | None:
        if self.raw is None:
            return None
        size = 1024
        while True:
            buf = ctypes.create_unicode_buffer(size)
            n = _k32.GetFinalPathNameByHandleW(self.raw, buf, size, 0)
            if n == 0:
                raise ctypes.WinError(ctypes.get_last_error())
            if n < size:
                return buf.value
            size = n + 1

    def delete(self) -> bool:
        """Delete the file this handle is on, wherever it is now. True when done."""
        if self.raw is None:
            return False
        try:
            deleting = _reopen(self.raw, _DELETE)
        except OSError:
            return False
        try:
            ex = _DispositionEx(0x1 | 0x2)          # DELETE | POSIX_SEMANTICS
            if _k32.SetFileInformationByHandle(deleting, 21, ctypes.byref(ex),
                                               ctypes.sizeof(ex)):
                return True
            plain = _Disposition(True)
            return bool(_k32.SetFileInformationByHandle(deleting, 4, ctypes.byref(plain),
                                                        ctypes.sizeof(plain)))
        finally:
            _winapi.CloseHandle(deleting)

    def deleted(self) -> bool:
        """Whether the file this handle is on has been deleted (by anyone): no name left,
        or deletion pending. Measured: after another program deletes it, NumberOfLinks is 0
        and DeletePending set; after a rename, neither."""
        if self.raw is None:
            return False
        info = _Standard()
        if not _k32.GetFileInformationByHandleEx(self.raw, 1, ctypes.byref(info),
                                                 ctypes.sizeof(info)):
            return False
        return info.NumberOfLinks == 0 or bool(info.DeletePending)

    def close(self) -> None:
        self.close_fd()
        if self.raw is not None:
            with contextlib.suppress(OSError):
                _winapi.CloseHandle(self.raw)
            self.raw = None


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


@dataclass
class _Folder:
    """A destination folder, checked against its planned path, and on POSIX held open."""

    path: Path
    fd: int | None = None
    _ident: tuple[int, int] | None = field(default=None, repr=False)

    def open(self) -> None:
        self.check()
        if not _dir_fds():
            return
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        self.fd = os.open(self.path, flags)
        # O_NOFOLLOW guards only the last name; the folder opened has to be the one the
        # path names now, which `check` just found to be the planned folder.
        if not os.path.samestat(os.fstat(self.fd), os.stat(self.path)):
            raise _Changed(f"the folder {self.path} changed while it was opened")
        self._ident = _identity(os.fstat(self.fd))

    def check(self) -> None:
        """The folder still resolves to its planned path, is a folder, and (when held
        open) is still the folder that was opened."""
        try:
            real = os.path.realpath(self.path)
            here = os.stat(self.path)
        except OSError as exc:
            raise _Changed(f"the folder {self.path} is gone ({exc.strerror or exc})") from None
        if not _same_path(real, self.path):
            raise _Changed(f"the folder {self.path} now leads to {real}")
        if not stat.S_ISDIR(here.st_mode):
            raise _Changed(f"the folder {self.path} is not a folder now")
        if self.fd is not None and self._ident is not None and _identity(here) != self._ident:
            raise _Changed(f"the folder {self.path} was replaced by another")

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def _where(self, name: str) -> tuple[str, dict]:
        if self.fd is None:
            return str(self.path / name), {}
        return name, {"dir_fd": self.fd}

    def lstat(self, name: str) -> os.stat_result:
        where, fd = self._where(name)
        return os.stat(where, follow_symlinks=False, **fd)

    def unlink(self, name: str) -> None:
        where, fd = self._where(name)
        os.unlink(where, **fd)

    def create(self, name: str, data: bytes) -> tuple[_Handle, os.stat_result]:
        """Create `name` exclusively, never through a link, and write `data` to it.

        Returns the held handle (on POSIX holding the descriptor written through) and the
        new file's status. A file made here and then not finished is removed again before
        the error goes on.
        """
        where, fd = self._where(name)
        if not _WINDOWS:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) \
                | getattr(os, "O_CLOEXEC", 0)
            handle = os.open(where, flags, 0o666, **fd)
            try:
                _write_all(handle, data)
                return _Handle(None, handle), os.fstat(handle)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(where, **fd)
                os.close(handle)
                raise
        raw = _winapi.CreateFile(where, _GENERIC_WRITE | _DELETE, _SHARE_READ | _SHARE_DELETE,
                                 0, _CREATE_NEW, _OPEN_REPARSE_POINT | _ATTRIBUTE_NORMAL, 0)
        held = _Handle(raw)
        try:
            # A duplicate for the C runtime, so the original stays open for `where` and
            # `delete` after the writing is done.
            me = _winapi.GetCurrentProcess()
            dup = _winapi.DuplicateHandle(me, raw, me, 0, False, 2)   # DUPLICATE_SAME_ACCESS
            crt = msvcrt.open_osfhandle(dup, os.O_WRONLY | os.O_BINARY)
            try:
                _write_all(crt, data)
                status = os.fstat(crt)
            finally:
                os.close(crt)
            # Keep only a handle that reads attributes, so readers are not shut out.
            kept = _Handle(_reopen(raw, _READ_ATTRIBUTES | _SYNCHRONIZE))
        except BaseException:
            held.delete()
            held.close()
            raise
        held.close()
        return kept, status


def place(moves: Sequence[Move], *, overwrite: bool) -> list[Path]:
    """Put every staged file at its target, in order; returns the targets.

    Raises `PlacementFailed` at the first file that cannot be placed. With
    `overwrite=False` every file this call placed is then removed again (each was made by
    exclusive create, so it is this call's), and `left` says which could not be; with
    `overwrite=True` the files placed before the failure stay, and the rest were not
    touched. When every file is placed, each is checked to still be this call's file at
    its name, unchanged; one that is not fails the call as above, and with
    `overwrite=True` is left out of `placed`. A file another program changed in place is
    left as it is in both modes and listed in `changed`.
    """
    folders: dict[str, _Folder] = {}
    placed: list[Path] = []
    # What each placed name holds, by its stamp (`paths.file_stamp`), or by normalised
    # path where the volume reports no identity; for the 316 check.
    mine: dict[tuple, Move] = {}
    owned: list[tuple[_Folder, Move, tuple[int, ...] | None, _Handle]] = []
    done: list[tuple[Move, tuple[int, ...] | None]] = []
    gone: list[Move] = []
    touched: list[Move] = []
    current: Move | None = None
    try:
        try:
            for move in moves:
                current = move
                key = os.path.normcase(str(move.target.parent))
                folder = folders.get(key)
                if folder is None:
                    folder = folders[key] = _Folder(move.target.parent)
                    folder.open()
                ident, handle = _place_one(folder, move, overwrite=overwrite, mine=mine)
                mine[ident if ident is not None else ("path", _plain(move.target))] = move
                placed.append(move.target)
                done.append((move, ident))
                if overwrite:
                    handle.close()
                else:
                    owned.append((folder, move, ident, handle))
            current = None
            gone, touched = _not_ours(done)
            if gone or touched:
                raise _Changed(_end_reason(done, gone, touched))
        except (OSError, _Changed, _Clash) as exc:
            if current is None:                 # the check at the end: name the first
                ended = {id(m) for m in (*gone, *touched)}
                current = next(m for m, _i in done if id(m) in ended)
            left: list[Path] = []
            changed: list[Move] = []
            if not overwrite:
                left, changed = _roll_back(owned)
                lost = gone
            else:
                # The files placed before the failure stay; only those still this call's
                # at their names are reported written (the folder may have been swapped
                # away with them in it, or another program changed them).
                lost, changed = (gone, touched) if gone or touched else _not_ours(done)
            out = {id(m) for m in (*lost, *changed)}
            kept = [m.target for m, _i in done if id(m) not in out]
            raise PlacementFailed(current, _reason(exc), kept, rolled_back=not overwrite,
                                  left=left, changed=[m.target for m in changed],
                                  cause=exc) from exc
    finally:
        for _folder, _move, _ident, handle in owned:
            handle.close()
        for folder in folders.values():
            folder.close()
    return placed


def _compare(status: os.stat_result, ident) -> str:
    """How the file `status` describes stands to this call's file of stamp `ident`:
    "same"; "changed", the same file (device and inode) with a newer change time, which is
    another program changing it (chmod, a hard link, utime, a rewrite) or deleting it and
    making a new file that the volume gave the same inode, which cannot be told apart; or
    "other", another file."""
    stamp = file_stamp(status)
    if stamp == ident:
        return "same"
    return "changed" if stamp is not None and stamp[:2] == ident[:2] else "other"


def _not_ours(done: list[tuple[Move, tuple[int, ...] | None]]) -> tuple[list[Move], list[Move]]:
    """The placed files that are not as this call left them when it ends: those no longer
    at their names (deleted, moved or replaced by another program while the rest were
    being placed), and those another program changed in place (`_compare`). By stamp,
    which on POSIX tells a new file apart even when it reuses the inode; on a volume that
    reports no identity, a plain file still at the path the name resolves to."""
    lost, changed = [], []
    for move, ident in done:
        try:
            status = os.lstat(move.target)
        except OSError:
            lost.append(move)
            continue
        if not stat.S_ISREG(status.st_mode):
            lost.append(move)
        elif ident is not None and file_stamp(status) is not None:
            how = _compare(status, ident)
            if how != "same":
                (changed if how == "changed" else lost).append(move)
        elif not _same_path(os.path.realpath(move.target), move.target):
            lost.append(move)
    return lost, changed


def _end_reason(done, gone: list[Move], touched: list[Move]) -> str:
    """Why the check at the end failed, about the first file it found (in placing order)."""
    ended = {id(m) for m in (*gone, *touched)}
    first = next(m for m, _i in done if id(m) in ended)
    count = len(gone) + len(touched)
    if not touched:
        more = "" if count == 1 else f" (and so were {count - 1} more of this export's files)"
        return f"once it was in place, something else removed or replaced it before the " \
               f"export finished{more}"
    more = "" if count == 1 else \
        f" ({count - 1} more of this export's files were removed, replaced or changed too)"
    if any(m is first for m in touched):
        return ("once it was in place, another program changed it before the export "
                "finished (or deleted it and made a new file in its place on the volume; the "
                f"two cannot be told apart), so it was left as it is{more}")
    return f"once it was in place, something else removed or replaced it before the " \
           f"export finished{more}"


def _reason(exc: BaseException) -> str:
    if isinstance(exc, (_Changed, _Clash)):
        return str(exc)
    if isinstance(exc, FileExistsError):
        return "a file appeared there while the export was running, and was left as it is"
    if isinstance(exc, PermissionError):
        return f"permission was refused ({exc.strerror or exc})"
    return f"{type(exc).__name__}: {exc.strerror or exc}" if isinstance(exc, OSError) \
        else str(exc)


def _clash_check(folder: _Folder, move: Move, mine: dict) -> None:
    """Refuse a name that already holds a file this call placed under another name.

    By identity; on a volume that reports none (inode 0), by normalised path, which
    cannot see two spellings of one file but never refuses two different files."""
    try:
        there = folder.lstat(move.target.name)
    except FileNotFoundError:
        return
    ident = file_stamp(there)
    other = mine.get(ident if ident is not None else ("path", _plain(move.target)))
    if other is not None:
        raise _Clash(f"{other.said} and {move.said} name one file on this volume "
                     f"({other.target} and {move.target}), so one would replace the "
                     "other. Rename one of them, or add a placeholder that tells them apart")


def _read_staged(move: Move) -> bytes:
    """The staged file's bytes, from the very file the staging check saw.

    A staged file that cannot be opened any more (gone, or a link now: O_NOFOLLOW) has
    changed since the check, and is reported so."""
    changed = _Changed(f"the rendered file {move.staged} changed after it was checked")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        if move.folder_fd is not None:
            fd = os.open(move.staged.name, flags | os.O_NOFOLLOW, dir_fd=move.folder_fd)
        else:
            fd = os.open(move.staged, flags)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
        raise changed from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise changed from exc
        raise
    with open(fd, "rb") as source:
        status = os.fstat(source.fileno())
        seen = file_stamp(status)
        if (not stat.S_ISREG(status.st_mode) or status.st_nlink != 1
                or (move.source is not None and seen is not None and seen != move.source)):
            raise changed
        return source.read()


def _place_one(folder: _Folder, move: Move, *, overwrite: bool,
               mine: dict) -> tuple[tuple[int, ...] | None, _Handle]:
    """Place one file; returns its stamp, taken after this call's last change to it, and
    its handle. While it is placed it is compared by (device, inode) only: on POSIX its
    descriptor is open meanwhile, so the inode cannot be another file's."""
    name = move.target.name
    data = _read_staged(move)
    folder.check()
    _clash_check(folder, move, mine)
    if not overwrite:
        handle, status = folder.create(name, data)
        try:
            _landed(folder, move, handle, _identity(status))
            return _stamped(handle, status), handle
        except BaseException:
            handle.close()
            raise
    # The temporary name is removed again on every way out before the replace, an
    # interrupt included; only a killed process leaves one behind.
    temp = f".asemcp-{secrets.token_hex(6)}.tmp"
    handle, status = folder.create(temp, data)
    replaced = False
    try:
        _landed(folder, Move(move.staged, move.target.with_name(temp), move.said),
                handle, _identity(status))
        _replace(folder, temp, name)
        replaced = True
        _landed(folder, move, handle, _identity(status), replaced=True)
        return _stamped(handle, status), handle
    except BaseException:
        if not replaced:
            _discard(folder, temp, handle, _identity(status))
        handle.close()
        raise


def _stamped(handle: _Handle, status: os.stat_result) -> tuple[int, ...] | None:
    """The placed file's stamp, now that this call is done changing it (a rename moves
    the inode change time on POSIX), and its descriptor let go."""
    if handle.fd is not None:
        status = os.fstat(handle.fd)
        handle.close_fd()
    return file_stamp(status)


def _discard(folder: _Folder, name: str, handle: _Handle, ident) -> None:
    """Remove a file this call made and did not finish placing."""
    if handle.delete():
        return
    with contextlib.suppress(OSError):
        if ident is not None and _identity(folder.lstat(name)) == ident:
            folder.unlink(name)


def _replace(folder: _Folder, temp: str, name: str) -> None:
    for pause in (*REPLACE_RETRIES, None):
        try:
            if folder.fd is None:
                os.replace(folder.path / temp, folder.path / name)
            else:
                os.replace(temp, name, src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
            return
        except PermissionError:
            if pause is None:
                raise
            _sleep(pause)


def _landed(folder: _Folder, move: Move, handle: _Handle, ident, *,
            replaced: bool = False) -> None:
    """The file just written (or, `replaced`, just renamed onto its name) must be at its
    planned path.

    If its folder was swapped for a link while it was written, the file is elsewhere:
    delete exactly it (through its handle on Windows, through the folder held open on
    POSIX) and fail saying where it was; see `_escaped` for the one file kept. If the
    folder is fine but the name now leads elsewhere, someone replaced the file with a
    link: fail, and leave the link (it is not this call's).
    """
    target = move.target
    actual = handle.where()
    try:
        folder.check()
    except _Changed as exc:
        _escaped(folder, move, handle, ident, actual, str(exc), replaced)
    real = os.path.realpath(target)
    if not _same_path(real, target):
        # The folder may have been swapped just after the check above (review round 34,
        # LOW 1): then the name is fine and the file is in the folder that moved away.
        try:
            folder.check()
        except _Changed as exc:
            _escaped(folder, move, handle, ident, actual, str(exc), replaced)
        # Swapped out and back between the checks: the folder is the held one again and
        # holds this call's file at the name, so the file is in place after all.
        if not (folder.fd is not None and ident is not None
                and _held_here(folder, target.name, ident)):
            if actual is not None and not _same_path(actual, target):
                handle.delete()                     # this call's file, wherever it went
            raise _Changed(f"{target} was replaced by a link to {real} as it was put in "
                           "place, so the export's file is not there")
    moved = actual is not None and not _same_path(actual, target)
    if ident is not None:
        try:
            here = _identity(folder.lstat(target.name))
        except OSError:
            here = None
        if here is not None and here != ident:
            if moved:
                handle.delete()                 # this call's file, wherever it went
            raise _Changed(f"{target} was replaced by another file as it was put in place")
    if moved:
        # The folder looks right now, but the file is not in it: it was swapped out and
        # back while the file was written, or the file was moved away since.
        _escaped(folder, move, handle, ident, actual,
                 f"the folder {folder.path} changed while the file was written", replaced)


def _held_here(folder: _Folder, name: str, ident) -> bool:
    """Whether the folder held open has the file `ident` at `name` (by identity)."""
    try:
        return _identity(folder.lstat(name)) == ident
    except OSError:
        return False


def _escaped(folder: _Folder, move: Move, handle: _Handle, ident, actual, changed: str,
             replaced: bool = False):
    """Fail for a file that is not at its planned path because its folder changed, after
    removing exactly that file where it can be found, and say truly where it is.

    One file is kept: with overwrite on POSIX, once the new file has been renamed onto its
    name in the folder held open, it has already replaced the old file there (review round
    34, the attacker that swaps the folder as the temporary name appears). That folder is
    the real destination, moved; removing the new file would leave neither file, so it is
    left in place and the failure says where."""
    target = move.target
    if handle.raw is not None:
        # Windows: the handle knows where the file is and deletes exactly it.
        where = actual or str(target)
        state = ("it was removed again" if handle.delete() else
                 "it could not be removed, and is still there")
        raise _Changed(f"{changed}, so the file was written outside its folder, at {where}; "
                       + state)
    if folder.fd is not None:
        # POSIX: the file went into the folder held open, which is no longer at its path
        # (moved away, or swapped for a link); it is removed through that folder, and only
        # while the name there still holds this call's file.
        if replaced:
            raise _Changed(f"{changed}, so the file replaced {target.name} in the folder that "
                           f"was at {folder.path} when the export started, which is not there "
                           "now; it was left there")
        removed = False
        with contextlib.suppress(OSError):
            if ident is not None and _held_here(folder, target.name, ident):
                folder.unlink(target.name)
                removed = True
        raise _Changed(f"{changed}, so the file was written as {target.name} in the folder "
                       f"that was at {folder.path} when the export started, which is not "
                       "there now; " + ("it was removed again" if removed else
                                         "it could not be removed, and is still in that folder"))
    # Neither (no POSIX platform this runs on): only the path can be looked at.
    where = os.path.realpath(target)
    state = "it could not be found there to be removed; it may be in the folder that was " \
            f"at {folder.path}"
    with contextlib.suppress(OSError):
        if ident is not None and _identity(os.stat(where, follow_symlinks=False)) == ident:
            try:
                os.unlink(where)
                state = "it was removed again"
            except OSError:
                state = "it could not be removed, and is still there"
    raise _Changed(f"{changed}, so the file may have been written outside its folder, at "
                   f"{where}; " + state)


def _roll_back(owned) -> tuple[list[Path], list[Move]]:
    """Remove each file this call placed. Returns those that could not be removed, and
    those left as they are because another program changed them (`_compare`): such a
    file may be this call's or a new one in its place, so it is not deleted.

    Through the held handle where there is one (Windows), which deletes exactly that
    file wherever it is now, or shows that someone else already deleted it; otherwise
    by name, and only while the name still holds the file this call made (by stamp, or,
    on a volume without identity, by its path).
    """
    left: list[Path] = []
    changed: list[Move] = []
    for folder, move, ident, handle in reversed(owned):
        if handle.raw is not None and (handle.delete() or handle.deleted()):
            continue
        try:
            status = folder.lstat(move.target.name)
            if ident is not None and file_stamp(status):
                how = _compare(status, ident)
            else:
                how = "same" if _same_path(os.path.realpath(move.target), move.target) \
                    else "other"
            if how == "same":
                folder.unlink(move.target.name)
            elif how == "changed":
                changed.append(move)
            else:
                left.append(move.target)
        except OSError:
            # Gone from its name is not proof it is gone: it may have been moved. Only
            # the handle (Windows) can say; without one it is reported, not assumed.
            left.append(move.target)
    return list(reversed(left)), list(reversed(changed))
