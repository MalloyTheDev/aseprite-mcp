"""Locating the Aseprite executable, the workspace directory, and run settings.

All of these can be overridden with environment variables so the same server
works on any machine:

    ASEPRITE_PATH            Absolute path to Aseprite.exe (or `aseprite` binary).
    ASEPRITE_MCP_WORKSPACE   Directory where relative sprite paths are resolved. Unset,
                             it defaults to `<repo>/workspace` from a source checkout and
                             to a per-user data directory otherwise (see
                             `_source_checkout_root`), never to a path inside the Python
                             installation.
    ASEPRITE_MCP_TIMEOUT     Per-invocation timeout in seconds (default 90). A numeric
                             value outside 1-3600 is clamped to the nearest bound; an
                             unparseable, empty or non-finite value falls back to the
                             default. Neither case can disable the timeout.
    ASEPRITE_MCP_ALLOW_ABSOLUTE  Set to 1/true to permit absolute paths and paths
                             that escape the workspace. Off by default (sandboxed).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from .errors import AsepriteNotFoundError, WorkspaceError

# Project root = three levels up (src/aseprite_mcp/core/config.py -> repo root).
# Only meaningful in a source checkout; see `_source_checkout_root` for why the
# workspace default no longer trusts this arithmetic on an installed package.
PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Install locations checked, per platform, when ASEPRITE_PATH is not set and the binary is
# not on PATH. Only the running platform's list is tried (and named in the error), so a
# macOS user is never told about a C:\ path. Sources: aseprite.org/docs/cli names the
# standalone Windows and macOS paths and the Steam paths for Windows, macOS and Ubuntu
# (~/.steam/debian-installation). The rest follow convention and are not in Aseprite's
# documentation: Steam in "C:\Program Files", a per-user ~/Applications on macOS,
# the other two Steam roots on Linux (~/.steam/steam and ~/.local/share/Steam), and
# /usr/bin or /usr/local/bin for a build from source or a distribution package (macOS
# keeps /usr/local/bin, where a source build or a symlink lands and which a client
# started from the GUI does not have on its short launchd PATH). "~" is expanded when the
# list is read.
# A plain list in its place (a test, or a local patch) is tried on every platform.
_CANDIDATES: dict[str, list[str]] | list[str] = {
    "win32": [
        r"C:\Program Files (x86)\Steam\steamapps\common\Aseprite\Aseprite.exe",
        r"C:\Program Files\Steam\steamapps\common\Aseprite\Aseprite.exe",
        r"C:\Program Files\Aseprite\Aseprite.exe",
        r"C:\Program Files (x86)\Aseprite\Aseprite.exe",
    ],
    "darwin": [
        "/Applications/Aseprite.app/Contents/MacOS/aseprite",
        "~/Applications/Aseprite.app/Contents/MacOS/aseprite",
        "~/Library/Application Support/Steam/steamapps/common/Aseprite/"
        "Aseprite.app/Contents/MacOS/aseprite",
        "/usr/local/bin/aseprite",
    ],
    "linux": [
        "~/.steam/debian-installation/steamapps/common/Aseprite/aseprite",
        "~/.steam/steam/steamapps/common/Aseprite/aseprite",
        "~/.local/share/Steam/steamapps/common/Aseprite/aseprite",
        "/usr/bin/aseprite",
        "/usr/local/bin/aseprite",
    ],
}

# What to suggest for ASEPRITE_PATH, per platform.
_EXAMPLES = {
    "win32": r"C:\Program Files (x86)\Steam\steamapps\common\Aseprite\Aseprite.exe",
    "darwin": "/Applications/Aseprite.app/Contents/MacOS/aseprite",
    "linux": "~/.steam/debian-installation/steamapps/common/Aseprite/aseprite",
}

# The names PATH is searched for, in order.
_PATH_NAMES = ("aseprite", "Aseprite")


def _platform_key(platform: str | None = None) -> str:
    """"win32", "darwin" or "linux" (every other POSIX system is treated as Linux)."""
    platform = sys.platform if platform is None else platform
    if platform.startswith(("win", "cygwin", "msys")):
        return "win32"
    return "darwin" if platform == "darwin" else "linux"


def _candidates(platform: str | None = None) -> list[str]:
    """The install locations tried on `platform`, with "~" expanded."""
    listed = _CANDIDATES if isinstance(_CANDIDATES, list) else _CANDIDATES[_platform_key(platform)]
    return [os.path.expanduser(path) for path in listed]


def _not_found_message(env: str | None = None, tried: list[str] | None = None,
                       platform: str | None = None) -> str:
    """Where the search looked, and what to set, for the running platform. `tried`
    defaults to this platform's install locations."""
    tried = _candidates(platform) if tried is None else tried
    start = "ASEPRITE_PATH is not set" if env is None else "ASEPRITE_PATH is set but empty"
    names = " and ".join(f"'{name}'" for name in _PATH_NAMES)
    places = ", ".join(f"'{path}'" for path in tried) if tried else "(none for this platform)"
    example = os.path.expanduser(_EXAMPLES[_platform_key(platform)])
    return (
        f"Could not locate Aseprite. {start}; PATH was searched for {names} and neither was "
        f"found; these install locations were checked and none exists: {places}. Set the "
        "ASEPRITE_PATH environment variable to the full path of the Aseprite executable "
        f"(e.g. {example})."
    )


# Cache of the last successful lookup, keyed by the ASEPRITE_PATH value it was
# resolved under. Keying on the env var means a caller (or a test) that changes
# ASEPRITE_PATH is never served a stale executable from a previous value.
_cached_exe: str | None = None
_cached_for_env: str | None = None


def _is_executable_file(path: str) -> bool:
    """True if `path` names an existing file (a directory is not a binary)."""
    return Path(path).is_file()


def find_aseprite() -> str:
    """Return the path to the Aseprite executable, or raise AsepriteNotFoundError
    (which is also a FileNotFoundError, for backwards compatibility)."""
    global _cached_exe, _cached_for_env

    env = os.environ.get("ASEPRITE_PATH")
    if _cached_exe and _cached_for_env == env and _is_executable_file(_cached_exe):
        return _cached_exe

    if env:
        if Path(env).is_dir():
            raise AsepriteNotFoundError(
                f"ASEPRITE_PATH is set to '{env}', which is a directory. Point it at the "
                "Aseprite executable itself (e.g. .../Aseprite/Aseprite.exe)."
            )
        if _is_executable_file(env):
            _cached_exe, _cached_for_env = env, env
            return env
        raise AsepriteNotFoundError(
            f"ASEPRITE_PATH is set to '{env}' but no file exists there."
        )

    for name in _PATH_NAMES:
        on_path = shutil.which(name)
        if on_path:
            _cached_exe, _cached_for_env = on_path, env
            return on_path

    tried = _candidates()
    for candidate in tried:
        if _is_executable_file(candidate):
            _cached_exe, _cached_for_env = candidate, env
            return candidate

    raise AsepriteNotFoundError(_not_found_message(env, tried))


def _source_checkout_root(module_file: str | Path | None = None) -> Path | None:
    """Repo root when this module is running from a `src/` checkout, else None.

    `PROJECT_ROOT` is `parents[3]` of this file, which is the repo root only for the
    `src/aseprite_mcp/core/config.py` layout. `pyproject.toml` ships an `aseprite-mcp`
    console script, so `uvx aseprite-mcp` is the normal setup for anyone who has not
    cloned the repo, and there the same arithmetic points *inside* the Python
    installation: `<venv>/Lib/workspace` on Windows, `/usr/lib/python3.12/workspace`
    on POSIX. Sprites written there are invisible to the user at best and a bare
    `PermissionError` at worst, so the sibling default is used only when the layout is
    genuinely a checkout.

    `module_file` exists so the installed layout can be simulated in a test instead of
    asserting on whatever layout the test run happens to use.
    """
    here = Path(module_file if module_file is not None else __file__).resolve()
    if len(here.parents) < 4:
        return None
    root = here.parents[3]
    # Both halves matter: a `src` directory name alone could occur inside a site-packages
    # tree, and pyproject.toml alone is not shipped in a wheel.
    if here.parents[2].name == "src" and (root / "pyproject.toml").is_file():
        return root
    return None


def _per_user_workspace() -> Path:
    """Per-user data directory used when there is no source checkout to sit beside.

    Standard library only, by design: the platform conventions are three `os.environ`
    lookups, not worth a dependency.
    """
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "aseprite-mcp" / "workspace"


def default_workspace() -> Path:
    """Where relative paths resolve when ASEPRITE_MCP_WORKSPACE is unset."""
    root = _source_checkout_root()
    return (root / "workspace") if root is not None else _per_user_workspace()


def workspace() -> Path:
    """Directory where relative sprite filenames are resolved. Created if missing."""
    env = os.environ.get("ASEPRITE_MCP_WORKSPACE")
    base = Path(env) if env and env.strip() else default_workspace()
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # A raw PermissionError here reaches the client as an untyped failure with no
        # remedy in it, which is exactly how sprites ended up aimed at site-packages.
        raise WorkspaceError(
            f"Cannot use '{base}' as the workspace: {exc}. Set ASEPRITE_MCP_WORKSPACE "
            "to a directory you can write to."
        ) from exc
    return base


def resolved_workspace() -> Path:
    """The workspace with links resolved: the directory files actually land in.

    `resolve` canonicalises before it checks containment, which is what makes the
    junction-escape protection work. One definition of it lives here so the report and
    the sandbox cannot drift apart about where the workspace is.
    """
    return workspace().resolve()


def describe_workspace(configured: Path | str, resolved: Path | str) -> dict:
    """What a report should say about the workspace, given both spellings of it.

    Canonicalising before the containment check is correct, and it also means every tool
    returns a path that can look nothing like the configured one. Behind a junction, a
    workspace configured as `C:\\Users\\x\\Documents\\w` hands back
    `F:\\Users\\x\\Documents\\w`. Both name the same directory, but two paths on
    different drives is also exactly what a sandbox escape looks like, and a caller
    comparing the two strings has no way to tell which it is being shown. It cost real
    investigation time once, including checking whether a file had been written outside
    the workspace.

    So the resolved path is reported as *the* workspace, because it is where files land,
    and the configured value appears beside it only when they differ, with a line saying
    they are the same place.

    Pure, and given both paths rather than reading them, so the differing case is
    testable on a runner with no junction to build one with. The comparison is on the
    strings rather than on `Path` equality because `Path` compares case-insensitively on
    Windows and case-sensitively elsewhere, and a report should not depend on which
    machine is printing it: a spelling that differs only in case is still worth showing,
    since it is the spelling every other tool will hand back.
    """
    resolved_s, configured_s = str(resolved), str(configured)
    out = {"workspace": resolved_s}
    if resolved_s != configured_s:
        out["workspace_configured"] = configured_s
        out["workspace_note"] = (
            f"The workspace is configured as '{configured_s}' and resolves to "
            f"'{resolved_s}'. That is one directory reached two ways, through a link or "
            "a junction, not two directories: paths are canonicalised before the "
            "containment check, so every tool reports the resolved spelling and files "
            "land there."
        )
    return out


def allow_absolute() -> bool:
    """Whether absolute / workspace-escaping paths are permitted (off by default)."""
    return os.environ.get("ASEPRITE_MCP_ALLOW_ABSOLUTE", "").strip().lower() in (
        "1", "true", "yes", "on"
    )


# Windows device names. Opening one of these talks to the device instead of creating a
# file: a write to NUL is discarded and reported as a success (silent data loss with a
# positive result), and COM1/LPT1 on a machine where the port exists would block until
# the invocation timeout. The check is on the *stem* because whether `NUL.png` is
# device-mapped varies by Windows build, and nothing here can tell which behaviour the
# host has.
_RESERVED_DEVICE_STEMS = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"COM{d}" for d in "0123456789"]
    + [f"LPT{d}" for d in "0123456789"]
)


# Characters Windows does not allow in a file name (":" has its own message above them).
_WINDOWS_FORBIDDEN = '"<>|?*' + "".join(chr(c) for c in range(1, 32))


def _check_component(component: str, filename: str) -> None:
    """Reject a path component that Windows interprets as something other than a file.

    Containment (`..`, absolute paths) is checked separately; this is about components
    that pass containment and then do not behave like the file the caller named. Gated on
    Windows because each of these is a legal POSIX filename, and rejecting them there
    would refuse work the sandbox has no reason to refuse.
    """
    if component in (".", ".."):
        return  # a navigation segment, not a name; containment handles these
    if os.name != "nt":
        return
    if component != component.rstrip(" ."):
        raise WorkspaceError(
            f"Path component {component!r} in '{filename}' ends with a space or a dot. "
            "Windows strips those when creating the file, so the path reported back to "
            "you would not be the path that exists on disk."
        )
    if ":" in component:
        raise WorkspaceError(
            f"Path component {component!r} in '{filename}' contains ':', which names an "
            "NTFS alternate data stream rather than a file. A stream is invisible to "
            "every listing and export tool here, so it is refused."
        )
    bad = next((ch for ch in component if ch in _WINDOWS_FORBIDDEN), None)
    if bad is not None:
        raise WorkspaceError(
            f"Path component {component!r} in '{filename}' contains {bad!r}, which Windows "
            "does not allow in a file name."
        )
    stem = component.split(".", 1)[0].rstrip(" ")
    if stem.upper() in _RESERVED_DEVICE_STEMS:
        raise WorkspaceError(
            f"Path component {component!r} in '{filename}' is the reserved Windows "
            f"device name {stem.upper()}. Writing to a device discards the data and "
            "still reports success, so the name is refused. Pick another filename."
        )


# Top-level workspace folders no tool may read or write, by `_folder_key`. Empty for the
# MCP server; the studio reserves its own folder (conversations and the undo store live
# there) when its session starts, so neither the page nor the model can name a file in it.
_RESERVED: frozenset[str] = frozenset()


def _folder_key(part: str) -> str:
    """A folder name as a file system might take it: case ignored (Windows and macOS
    volumes usually ignore it) and trailing dots and spaces dropped (Windows drops them).
    A rule, never a question to the file system, so it is the same on every platform."""
    return part.rstrip(". ").casefold()


def reserve_folder(name: str) -> None:
    """Refuse, from now on in this process, any path inside the workspace folder `name`,
    in any spelling `_folder_key` takes for it and after symlinks are resolved."""
    global _RESERVED
    _RESERVED = _RESERVED | {_folder_key(name)}


def is_reserved(name: str) -> bool:
    """Whether a top-level workspace entry called `name` is a reserved folder."""
    return bool(_RESERVED) and _folder_key(name) in _RESERVED


def reserved_roots() -> list[str]:
    """Where each reserved folder in the workspace really is (links resolved, case
    normalised), for a tool that walks the workspace and must not report inside one."""
    if not _RESERVED:
        return []
    ws = workspace()
    try:
        entries = os.listdir(ws)
    except OSError:
        return []
    return [os.path.normcase(os.path.realpath(os.path.join(ws, e)))
            for e in entries if is_reserved(e)]


def _without_device_prefix(path: Path) -> Path:
    r"""`path` with a Windows device prefix taken off, for comparing it with the workspace.

    `\\?\C:\ws\.studio\x` (also spelled `//?/C:/ws/.studio/x`, or with `\\.\`) names
    the same file as `C:\ws\.studio\x`, and resolving keeps the prefix, so `relative_to`
    the plain workspace failed and, under ASEPRITE_MCP_ALLOW_ABSOLUTE, a reserved folder
    was let through. Only the comparison uses this; the path returned is not changed.
    `\\?\UNC\server\share` becomes `\\server\share`.
    """
    text = str(path)
    if os.name != "nt" or not text.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    rest = text[4:]
    if rest[:4].upper() == "UNC\\":
        return Path("\\\\" + rest[4:])
    return Path(rest)


def _reserved_marks(ws: Path) -> list[os.stat_result]:
    """The identity of each reserved folder that exists, by statting its own path.

    No listing of the workspace: with 10,000 entries at its top, a listing on every
    `resolve` made a 2000-file export five times slower (review round 33). Each folder is
    stat'ed under its reserved name, which finds it in any case on a volume that ignores
    case (Windows, macOS); on a case-sensitive volume a folder spelled otherwise is a
    different folder, and a path that resolves into it is still refused by spelling. A
    folder whose volume reports no identity (inode 0) has none to compare.
    """
    marks = []
    for key in _RESERVED:
        try:
            mark = os.stat(os.path.join(ws, key))
        except OSError:
            continue
        if mark.st_ino:
            marks.append(mark)
    return marks


def _under_reserved(full: Path, ws: Path) -> str | None:
    r"""Whether `full`, or a folder above it, is a reserved folder of the workspace, by
    file identity rather than by spelling: None if not; "inside" if it is; "holds" when
    that reserved folder is the workspace itself or a folder above it (the reserved name
    is a link to there), so no path in the workspace can be told apart from it.

    A spelling check cannot know every name a folder has: `\\localhost\C$\...` and
    `\\?\UNC\localhost\C$\...` reach the same folder as `C:\...` (measured: the same
    volume serial and file index through the loopback share), and so would any other
    share, mount or alias. A folder that does not exist yet has no identity and is left
    to the spelling check.
    """
    marks = _reserved_marks(ws)
    if not marks:
        return None
    for step in (full, *full.parents):
        try:
            here = os.stat(step)
        except OSError:
            continue
        if any(os.path.samestat(here, mark) for mark in marks):
            for above in (ws, *ws.parents):
                try:
                    if os.path.samestat(os.stat(above), here):
                        return "holds"
                except OSError:
                    continue
            return "inside"
    return None


def resolve(filename: str, *, create_parent: bool = False) -> Path:
    """Resolve a user-supplied filename to an absolute path, sandboxed to the workspace.

    By default the file capability is scoped to the workspace: relative paths only,
    and any path that escapes the workspace (absolute, or via ``..``) is rejected.
    Set ASEPRITE_MCP_ALLOW_ABSOLUTE=1 to opt out and allow arbitrary paths.

    `create_parent` is off by default so a *read* creates nothing: resolving
    ``a/b/c/d/e/absent.png`` used to leave five directories behind whether or not the
    call went on to succeed, which let a caller build arbitrary trees inside the
    workspace out of nothing but failing calls. The output helpers in `core.paths` pass
    `create_parent=True` so saves still never fail on a missing folder.
    """
    ws = resolved_workspace()
    if not filename or not str(filename).strip():
        raise WorkspaceError(
            "No filename was given. Pass a path relative to the workspace "
            f"({ws}), e.g. 'sprites/hero.aseprite'."
        )
    # Rejected here, explicitly, rather than left to pathlib. Through Python 3.12 an
    # embedded NUL made `Path.resolve()` raise ValueError, so this failed closed as a
    # side effect; 3.13 resolves such a path without complaint and the sandbox then
    # returned it as accepted. A guard that holds only because of an implementation
    # detail of the standard library is not a guard, and this one had already stopped
    # holding on the newest interpreter the project supports.
    if "\x00" in str(filename):
        raise WorkspaceError(
            "Filenames may not contain a null byte. Remove it and use a plain path "
            f"relative to the workspace ({ws})."
        )
    p = Path(filename).expanduser()
    permissive = allow_absolute()

    if p.is_absolute() and not permissive:
        raise WorkspaceError(
            f"Absolute paths are disabled. Use a path relative to the workspace "
            f"({ws}), or set ASEPRITE_MCP_ALLOW_ABSOLUTE=1 to allow absolute paths."
        )

    # Skip the anchor ("C:\\", "/") so a drive letter's colon is not read as a stream.
    for component in p.parts[1:] if p.anchor else p.parts:
        _check_component(component, str(filename))

    try:
        # A relative path is joined to the workspace on both branches: permissive mode
        # widens what is *allowed*, it does not move the anchor to the process working
        # directory. Both branches canonicalise, though: skipping `.resolve()` under
        # ASEPRITE_MCP_ALLOW_ABSOLUTE handed back a path still containing '..' segments,
        # which then landed verbatim in manifests and in the mkdir below.
        full = p.resolve() if p.is_absolute() else (ws / p).resolve()
    except (OSError, ValueError) as exc:
        # An unusable name (embedded NUL, bad syntax) must still be a typed error.
        raise WorkspaceError(f"Path '{filename}' is not a usable filename: {exc}") from None

    if not permissive:
        try:
            full.relative_to(ws)
        except ValueError:
            raise WorkspaceError(
                f"Path '{filename}' escapes the workspace ({ws}). Remove '..' "
                f"segments, or set ASEPRITE_MCP_ALLOW_ABSOLUTE=1 to allow it."
            ) from None
        if full == ws:
            raise WorkspaceError(
                f"Path '{filename}' names the workspace directory itself, not a file "
                f"in it ({ws}). Include a filename."
            )

    if _RESERVED:
        # Both the name as given and where it resolves to: a link elsewhere in the
        # workspace that points into the folder is refused as the folder itself is.
        given = p.parts[0] if p.parts and not p.anchor else ""
        try:
            first = _without_device_prefix(full).relative_to(
                _without_device_prefix(ws)).parts[:1]
        except ValueError:
            first = ()
        by_name = _folder_key(given) in _RESERVED or bool(
            first and _folder_key(first[0]) in _RESERVED)
        found = None if by_name else _under_reserved(full, ws)
        if found == "holds":
            raise WorkspaceError(
                f"Path '{filename}' cannot be used: a folder the studio keeps for itself in "
                f"the workspace ({ws}) is a link to the workspace or to a folder above it, "
                "so every path there counts as inside the studio's folder. Remove that "
                "link, then try again."
            )
        if by_name or found:
            raise WorkspaceError(
                f"Path '{filename}' is inside a folder the studio keeps for itself. "
                "Use a path elsewhere in the workspace."
            )

    if create_parent:
        try:
            full.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceError(
                f"Cannot create the directory for '{full}': {exc}."
            ) from exc
    return full


# Per-invocation timeout bounds. A timeout is a safety device: a value of 0 or a
# negative number would make every call fail instantly, and inf/NaN would disable
# the guard entirely, so both ends are clamped rather than honoured.
DEFAULT_TIMEOUT = 90.0
MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 3600.0


def timeout() -> float:
    """Per-invocation Aseprite timeout in seconds, clamped to [MIN_TIMEOUT, MAX_TIMEOUT].

    An unset, unparseable, or non-finite ASEPRITE_MCP_TIMEOUT falls back to
    DEFAULT_TIMEOUT; anything outside the range is clamped to the nearest bound.
    """
    raw = os.environ.get("ASEPRITE_MCP_TIMEOUT")
    if raw is None or raw.strip() == "":
        return DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT
    if value != value or value in (float("inf"), float("-inf")):  # NaN / +-inf
        return DEFAULT_TIMEOUT
    return max(MIN_TIMEOUT, min(MAX_TIMEOUT, value))
