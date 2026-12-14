"""Build the packaged Aseprite Studio, check it, and zip it.

The package is a PyInstaller one-folder build of the studio, for people who do not have
Python. Windows only for now: the one platform it has been built and checked on. Run it
with the locked PyInstaller, which lives in the `package` dependency group:

    uv sync --locked --extra studio --group package
    uv run --no-sync python scripts/build_studio.py

Steps, stopping at the first that fails:

  1. build      PyInstaller, from packaging/studio.spec, into build/studio and
                dist/studio/AsepriteStudio (both git-ignored)
  2. scan       the built folder must hold both executables and the page, and nothing
                that should not ship: Aseprite itself, a `.env` or key file, the
                `workspace/` folder, tests, `.git`
  3. smoke      start the built console executable with --no-open against a throwaway
                workspace, with no API key and no keychain; read the link it prints,
                request `/`, and require the page to be byte for byte what
                `aseprite_mcp.studio.web.page()` returns from source, with the
                Content-Security-Policy header the source computes; then stop it and
                everything it started
  4. windowed   start the real windowed executable (no console) as a second studio on a
                workspace the console executable holds, so it must stop before its window
                opens; find the message box it shows without a person (user32, from the
                standard library), read it, close it, and check the title, the text, the
                exit code and the log it wrote. Windows only; --skip-windowed leaves it out
  5. zip        dist/aseprite-studio-<version>-<platform>.zip and a `.sha256` file beside
                it, then a summary

Aseprite is paid software that people install themselves. It is never in the package, and
step 2 is what makes that a check and not a hope.

No check opens the studio's window. The smoke test starts only the console executable,
with --no-open; the windowed check starts the windowed one where it must stop before its
window, and shows only a message box, which the check closes itself. Every subprocess has
a time limit, and both checks always stop what they started, in a `finally`.

Options:

    --skip-build   verify and zip the folder already in dist/studio
    --skip-windowed  leave out the check of the windowed executable (step 4)
    --keep         keep the throwaway folders the checks used, and print their paths
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
SPEC = PROJECT_ROOT / "packaging" / "studio.spec"
WORK_DIR = PROJECT_ROOT / "build" / "studio"
DIST_DIR = PROJECT_ROOT / "dist"
APP_PARENT = DIST_DIR / "studio"
APP_NAME = "AsepriteStudio"            # the folder, as named in the spec's COLLECT
GUI_EXE = "Aseprite Studio.exe"
CLI_EXE = "aseprite-studio.exe"
PAGE_FILE = "_internal/aseprite_mcp/studio/static/index.html"

# Libraries the packaged app needs and the studio extra provides. Without one of them
# the build would succeed and produce an app that falls back or fails when started.
REQUIRED_MODULES = ("anthropic", "webview", "keyring")

BUILD_LIMIT = 1200.0       # seconds; a build takes about a minute on a slow disk
START_LIMIT = 90.0         # seconds for the console executable to print its link
REQUEST_LIMIT = 20.0       # seconds for the page to be served
HELPER_LIMIT = 60.0        # taskkill, tasklist

_VERSION = re.compile(r'__version__\s*=\s*"([^"]+)"')
_PIN = re.compile(r'"pyinstaller==([^"]+)"')


class BuildError(Exception):
    """The build or one of its checks failed; the message says what and why."""


# -- platform and naming -------------------------------------------------------------------


def platform_tag(system: str, machine: str) -> str:
    """The part of the zip name that says what it runs on, or BuildError if unsupported."""
    if system != "Windows":
        raise BuildError(
            f"Building the packaged studio is supported on Windows only, for now; this is "
            f"{system or 'an unknown platform'}. The studio still runs from a source "
            f"checkout everywhere (see docs/STUDIO.md)."
        )
    arch = {"AMD64": "x64", "X86_64": "x64", "ARM64": "arm64", "AARCH64": "arm64"}.get(
        machine.upper())
    if arch is None:
        raise BuildError(f"The packaged studio is built for 64-bit Windows; this is {machine!r}.")
    return f"windows-{arch}"


def package_version(root: Path = PROJECT_ROOT) -> str:
    """The version in `aseprite_mcp/__init__.py`, read as text so no copy is imported."""
    text = (root / "src" / "aseprite_mcp" / "__init__.py").read_text(encoding="utf-8")
    found = _VERSION.search(text)
    if not found:
        raise BuildError("no __version__ in src/aseprite_mcp/__init__.py")
    return found.group(1)


def zip_name(version: str, tag: str) -> str:
    return f"aseprite-studio-{version}-{tag}.zip"


def pinned_pyinstaller(root: Path = PROJECT_ROOT) -> str:
    """The PyInstaller version pyproject.toml pins in the `package` group."""
    found = _PIN.search((root / "pyproject.toml").read_text(encoding="utf-8"))
    if not found:
        raise BuildError('pyproject.toml has no "pyinstaller==X" pin in a dependency group')
    return found.group(1)


# -- what must not be in the package -------------------------------------------------------

# Whole path components that mean part of the repository or a user's machine got in.
FORBIDDEN_DIRS = frozenset({
    "workspace", "tests", ".git", ".github", ".venv", ".studio", ".claude", ".pytest_cache",
    ".hypothesis", ".ruff_cache",
})
# File names (lower case) that are secrets or repository files; mirrors what .gitignore
# keeps out of the repository.
FORBIDDEN_NAMES = frozenset({"id_rsa", "id_ed25519", "secrets.json", "credentials.json",
                             ".gitignore", "uv.lock"})
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".aseprite", ".ase")
# Aseprite's own files: the editor itself or its library, with any extension.
_ASEPRITE_FILE = re.compile(r"^(lib)?aseprite(\.[a-z0-9]+)*$")


def forbidden_reason(relative: str) -> str | None:
    """Why a path inside the built folder must not ship, or None if it may.

    `relative` is the path from the folder's root. The studio's own executables and its
    `aseprite_mcp` package contain the word Aseprite and are fine: what is refused is
    something named for the editor itself, never a lookalike.
    """
    parts = relative.replace("\\", "/").split("/")
    name = parts[-1].lower()
    if _ASEPRITE_FILE.match(name):
        return "looks like Aseprite itself (the editor is paid software and is never bundled)"
    if any(part.lower() == "aseprite" for part in parts[:-1]):
        return "sits in a folder named aseprite (the editor is never bundled)"
    for part in parts:
        if part.lower() in FORBIDDEN_DIRS:
            return f"is under {part!r}, which is part of the repository or a user's machine"
    if name == ".env" or name.startswith(".env."):
        return "is an environment file, which can hold keys"
    if name in FORBIDDEN_NAMES:
        return "is a secret or a repository file"
    if name.endswith(FORBIDDEN_SUFFIXES):
        return "is a key, certificate or sprite file"
    return None


def scan_folder(folder: Path) -> list[str]:
    """Every problem with the folder's contents: a missing piece or a forbidden file.

    Empty means the folder passes. Directories are checked as well as files, because an
    install of the editor shows up as a folder before it shows up as any one file.
    """
    if not folder.is_dir():
        return [f"{folder} is not a folder; nothing was built there"]
    problems: list[str] = []
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        reason = forbidden_reason(relative)
        if reason:
            problems.append(f"{relative}: {reason}")
    for needed in (GUI_EXE, CLI_EXE, PAGE_FILE):
        target = folder / needed
        if not target.is_file():
            problems.append(f"{needed}: missing from the build")
        elif target.stat().st_size == 0:
            problems.append(f"{needed}: is empty")
    return problems


# -- the zip and its hash ------------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def files_in(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.is_file())


def make_zip(folder: Path, destination: Path) -> str:
    """Zip `folder` as `destination`, with the folder's name as the one top-level entry.

    Writes `<destination>.sha256` beside it, in the format `sha256sum -c` reads, and
    returns the hash. An existing zip of the same name is replaced.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    members = files_in(folder)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in members:
            archive.write(path, (Path(folder.name) / path.relative_to(folder)).as_posix())
    with zipfile.ZipFile(destination) as archive:
        bad = archive.testzip()
        if bad is not None:
            raise BuildError(f"the zip is corrupt at {bad}")
        if len(archive.namelist()) != len(members):
            raise BuildError("the zip does not hold every file of the build")
    digest = sha256_of(destination)
    sidecar = destination.with_name(destination.name + ".sha256")
    sidecar.write_text(f"{digest} *{destination.name}\n", encoding="utf-8", newline="\n")
    return digest


# -- running and stopping processes --------------------------------------------------------


def kill_tree(proc: subprocess.Popen) -> None:
    """End `proc` and everything it started (`taskkill /T /F`), then reap it."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, timeout=HELPER_LIMIT)
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=HELPER_LIMIT)


def pids_of(image: str) -> set[int]:
    """Process ids currently running an executable of this name (Windows `tasklist`)."""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=HELPER_LIMIT, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {int(m.group(1)) for m in re.finditer(r'^"[^"]*","(\d+)"', out, re.M)}


def _pump(stream, lines: queue.Queue) -> None:
    for line in iter(stream.readline, ""):
        lines.put(line.rstrip("\r\n"))
    lines.put(None)


def _redact(text: str) -> str:
    """Hide the one-time launch ticket in anything printed."""
    return re.sub(r"(\?t=|token=)[\w-]+", r"\1<redacted>", text)


def smoke_test(folder: Path, keep: bool = False) -> list[str]:
    """Start the built console executable and check the page it serves.

    Returns the lines of what was checked, for the summary. Raises BuildError on any
    failure. The executable is always stopped, and a process it leaked is a failure too.
    """
    exe = folder / CLI_EXE
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    from aseprite_mcp.studio.web import content_security_policy, page

    expected = page()
    expected_policy = content_security_policy(expected)

    base = Path(tempfile.mkdtemp(prefix="aseprite-studio-check-"))
    workspace, scratch = base / "workspace", base / "temp"
    workspace.mkdir()
    scratch.mkdir()
    before = pids_of(CLI_EXE)
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("ANTHROPIC", "ASEPRITE_STUDIO"))}
    env.update({
        "ASEPRITE_MCP_WORKSPACE": str(workspace),
        # No keychain: the check must not read or write the person's real one.
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "PYTHONIOENCODING": "utf-8",
        # Its own temporary folder: the studio clears leftover undo folders at start and
        # makes one of its own, and the check stops it without letting it tidy up.
        "TEMP": str(scratch), "TMP": str(scratch), "TMPDIR": str(scratch),
    })
    proc = None
    seen: list[str] = []
    try:
        proc = subprocess.Popen(
            [str(exe), "--no-open", "--fresh"], cwd=workspace, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines: queue.Queue = queue.Queue()
        threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True).start()

        url = None
        started = time.monotonic()
        while url is None:
            left = START_LIMIT - (time.monotonic() - started)
            if left <= 0:
                raise BuildError(f"{CLI_EXE} printed no link within {START_LIMIT:.0f} seconds")
            try:
                line = lines.get(timeout=min(left, 1.0))
            except queue.Empty:
                continue
            if line is None:
                raise BuildError(f"{CLI_EXE} exited (code {proc.poll()}) before printing a link:\n"
                                 + _redact("\n".join(seen[-30:])))
            seen.append(line)
            found = re.search(r"http://\S+", line)
            if found:
                url = found.group(0)
        seen_text = _redact("\n".join(seen))
        if "Traceback" in seen_text:
            raise BuildError("the start-up output holds a traceback:\n" + seen_text)
        if not any("api key" in line and "not set yet" in line for line in seen):
            raise BuildError("the start-up output does not say that no API key is set, so "
                             "the check may have read a real one:\n" + seen_text)

        try:
            with urllib.request.urlopen(url, timeout=REQUEST_LIMIT) as response:
                body = response.read()
                status = response.status
                policy = response.headers.get("Content-Security-Policy")
        except (urllib.error.URLError, OSError) as exc:
            raise BuildError(f"requesting the page failed: {exc}\n{seen_text}") from None
        if status != 200:
            raise BuildError(f"the page answered {status}, not 200")
        if body != expected:
            raise BuildError(
                f"the served page ({len(body)} bytes) is not what page() returns from "
                f"source ({len(expected)} bytes)")
        if not policy:
            raise BuildError("the page came without a Content-Security-Policy header")
        if policy != expected_policy:
            raise BuildError("the Content-Security-Policy differs from the one source computes")
        report = [
            f"started {CLI_EXE} with --no-open, no API key, no keychain",
            f"GET / -> 200, {len(body)} bytes, identical to page() from source",
            "Content-Security-Policy present and equal to the source's",
        ]
    finally:
        if proc is not None:
            kill_tree(proc)
        leaked = pids_of(CLI_EXE) - before
        if keep:
            print(f"kept the throwaway workspace: {workspace}")
        else:
            shutil.rmtree(base, ignore_errors=True)
    if leaked:
        raise BuildError(f"{CLI_EXE} left processes running after it was stopped: {sorted(leaked)}")
    return report


# -- the windowed executable ---------------------------------------------------------------

BOX_TITLE = "Aseprite Studio"          # launch.TITLE
REFUSAL = "already open on this workspace"
LOG_MARK = "The log is at"
BOX_LIMIT = 90.0           # seconds for the windowed executable to show its message box
EXIT_LIMIT = 30.0          # seconds for it to exit once the box is closed
_TICKET = re.compile(r"(\?t=|token=)[\w-]+")
_KEY_SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}")      # keys.py's own test of a key
_DIALOG_CLASS = "#32770"


class MessageBox(NamedTuple):
    hwnd: int
    title: str
    text: str


def isolated_env(workspace: Path, scratch: Path, local_appdata: Path,
                 environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a checked executable gets: nothing of the person's own.

    Its own workspace, temporary folder and LOCALAPPDATA (which is what decides where a
    packaged app's log goes, `core.config._per_user_workspace`), no keychain, and no
    Anthropic or studio setting passed down from whoever runs the build.
    """
    env = {k: v for k, v in (os.environ if environ is None else environ).items()
           if not k.upper().startswith(("ANTHROPIC", "ASEPRITE_STUDIO"))}
    env.update({
        "ASEPRITE_MCP_WORKSPACE": str(workspace),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "PYTHONIOENCODING": "utf-8",
        "TEMP": str(scratch), "TMP": str(scratch), "TMPDIR": str(scratch),
        "LOCALAPPDATA": str(local_appdata),
    })
    return env


def expected_log(local_appdata: Path) -> Path:
    """Where the packaged app puts its log when LOCALAPPDATA is `local_appdata`."""
    return local_appdata / "aseprite-mcp" / "logs" / "studio.log"


def real_log(environ: Mapping[str, str] | None = None) -> Path:
    """Where the same app would put its log for the person running the build."""
    env = os.environ if environ is None else environ
    return expected_log(Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"))


def file_state(path: Path) -> tuple[int, int] | None:
    """(modification time in ns, size) of a file, or None if there is none."""
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


def _inside(path: str, folder: Path) -> bool:
    try:
        return Path(os.path.normcase(os.path.normpath(path))).is_relative_to(
            os.path.normcase(os.path.normpath(folder)))
    except (ValueError, OSError):
        return False


def outcome_problems(box: MessageBox, exit_code: int | None, log_file: Path,
                     log_text: str | None, base: Path) -> list[str]:
    """What is wrong with what the refused windowed start showed and left behind.

    Empty means it behaved as `launch.py` and `__main__.py` promise: a box titled for the
    studio that says why and where the log is, an exit code of 1, and a log that holds
    the reason and no secret. `base` is the throwaway folder everything must be inside.
    """
    problems: list[str] = []
    if box.title != BOX_TITLE:
        problems.append(f"the box is titled {box.title!r}, not {BOX_TITLE!r}")
    if REFUSAL not in box.text:
        problems.append(f"the box text does not say {REFUSAL!r}")
    _head, mark, tail = box.text.partition(LOG_MARK)
    if not mark:
        problems.append(f"the box text does not say {LOG_MARK!r}")
    else:
        named = tail.strip()
        if not named:
            problems.append("the box names no log path")
        elif not _inside(named, base):
            problems.append(f"the box names a log outside the throwaway folder: {named}")
        elif os.path.normcase(os.path.normpath(named)) != os.path.normcase(
                os.path.normpath(log_file)):
            problems.append(f"the box names {named}, not the log under LOCALAPPDATA: {log_file}")
    if exit_code != 1:
        problems.append(f"the process exited with code {exit_code}, not 1")
    if log_text is None:
        problems.append(f"no log was written at {log_file}")
    else:
        if REFUSAL not in log_text:
            problems.append(f"the log does not hold {REFUSAL!r}")
        if _TICKET.search(log_text):
            problems.append("the log holds something shaped like a launch ticket")
        if _KEY_SHAPE.search(log_text):
            problems.append("the log holds something shaped like an API key")
    return problems


def find_message_boxes(pid: int) -> list[MessageBox]:
    """Message boxes (dialog class #32770) among process `pid`'s top-level windows.

    Standard library only: ctypes and user32. Called again and again while waiting, so
    every call is a fresh look.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, callback, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    def class_of(hwnd) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buffer, 256)
        return buffer.value

    def text_of(hwnd) -> str:
        size = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(size + 1)
        user32.GetWindowTextW(hwnd, buffer, size + 1)
        return buffer.value

    found: list[MessageBox] = []

    def per_window(hwnd, _):
        owner = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid or class_of(hwnd) != _DIALOG_CLASS:
            return True
        pieces: list[str] = []

        def per_child(child, _):
            if class_of(child) == "Static" and (text := text_of(child)):
                pieces.append(text)
            return True

        user32.EnumChildWindows(hwnd, callback(per_child), 0)
        found.append(MessageBox(int(hwnd), text_of(hwnd), "\n".join(pieces)))
        return True

    user32.EnumWindows(callback(per_window), 0)
    return found


def close_message_box(hwnd: int) -> None:
    """Close a message box by posting WM_CLOSE, then IDOK as well (a box with only an OK
    button answers either; one that is already gone ignores both)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                    wintypes.LPARAM]
    user32.PostMessageW(hwnd, 0x0010, 0, 0)       # WM_CLOSE
    user32.PostMessageW(hwnd, 0x0111, 1, 0)       # WM_COMMAND, IDOK


def wait_for_box(proc, find=find_message_boxes, limit: float = BOX_LIMIT, pause: float = 0.25,
                 clock=time.monotonic, sleep=time.sleep) -> MessageBox:
    """The first message box `proc` shows. BuildError if it exits without one or the
    time runs out; the caller stops the process."""
    deadline = clock() + limit
    while True:
        boxes = find(proc.pid)
        if boxes:
            return boxes[0]
        code = proc.poll()
        if code is not None:
            raise BuildError(f"{GUI_EXE} exited (code {code}) without showing a message box")
        if clock() >= deadline:
            raise BuildError(f"{GUI_EXE} showed no message box within {limit:.0f} seconds")
        sleep(pause)


def _start_console_holder(exe: Path, workspace: Path, env: dict[str, str]):
    """Start the console executable on `workspace` and wait for its link, so the
    workspace is held. Returns the process; the caller stops it."""
    proc = subprocess.Popen(
        [str(exe), "--no-open", "--fresh"], cwd=workspace, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        lines: queue.Queue = queue.Queue()
        threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True).start()
        seen: list[str] = []
        started = time.monotonic()
        while True:
            left = START_LIMIT - (time.monotonic() - started)
            if left <= 0:
                raise BuildError(f"{CLI_EXE} printed no link within {START_LIMIT:.0f} seconds")
            try:
                line = lines.get(timeout=min(left, 1.0))
            except queue.Empty:
                continue
            if line is None:
                raise BuildError(f"{CLI_EXE} exited (code {proc.poll()}) before holding the "
                                 "workspace:\n" + _redact("\n".join(seen[-30:])))
            seen.append(line)
            if re.search(r"http://\S+", line):
                return proc
    except BaseException:
        kill_tree(proc)
        raise


def windowed_check(folder: Path, keep: bool = False, system: str | None = None) -> list[str]:
    """Start the real windowed executable where it must stop, and see what it shows.

    The studio is held by a console executable on a throwaway workspace, so the windowed
    one is a second studio and is refused. It has no console, so the refusal is a message
    box and a log: the box is found and read through user32, closed, and the exit code,
    the log and what was left behind are checked. Nothing is written outside the
    throwaway folder, no box is left on the screen and no process is left running,
    whatever fails. Returns the lines for the summary; BuildError on any failure.
    """
    if (system or platform.system()) != "Windows":
        return ["skipped: the windowed check reads a Windows message box and runs on Windows only"]
    exe, holder_exe = folder / GUI_EXE, folder / CLI_EXE
    base = Path(tempfile.mkdtemp(prefix="aseprite-studio-window-"))
    workspace, scratch, local = base / "workspace", base / "temp", base / "localappdata"
    for made in (workspace, scratch, local):
        made.mkdir()
    log_file = expected_log(local)
    outside = real_log()
    outside_before = file_state(outside)
    before = pids_of(GUI_EXE) | pids_of(CLI_EXE)
    env = isolated_env(workspace, scratch, local)
    holder = proc = None
    box: MessageBox | None = None
    exit_code: int | None = None
    try:
        holder = _start_console_holder(holder_exe, workspace, env)
        # No standard handle at all, as when started from an icon. Handing it DEVNULL
        # would give it a stderr, so it would count as having a console and show no box.
        proc = subprocess.Popen([str(exe)], cwd=workspace, env=env)
        box = wait_for_box(proc)
        close_message_box(box.hwnd)
        try:
            exit_code = proc.wait(timeout=EXIT_LIMIT)
        except subprocess.TimeoutExpired:
            raise BuildError(f"{GUI_EXE} did not exit within {EXIT_LIMIT:.0f} seconds of its "
                             f"message box being closed; the box said:\n{box.text}") from None
        try:
            log_text = log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            log_text = None
        problems = outcome_problems(box, exit_code, log_file, log_text, base)
        if file_state(outside) != outside_before:
            problems.append(f"the real per-user log changed: {outside}")
        if problems:
            seen = f"box {box.title!r}:\n{_redact(box.text)}\nexit code {exit_code}"
            raise BuildError("the windowed executable did not behave as promised:\n  "
                             + "\n  ".join(problems) + "\n" + seen)
    finally:
        for running in (proc, holder):
            if running is not None:
                kill_tree(running)
        leaked = (pids_of(GUI_EXE) | pids_of(CLI_EXE)) - before
        if keep:
            print(f"kept the windowed check's throwaway folder: {base}")
        else:
            shutil.rmtree(base, ignore_errors=True)
    if leaked:
        raise BuildError(f"the windowed check left processes running: {sorted(leaked)}")
    return [
        f"{GUI_EXE} started as a second studio on a held workspace, with its own LOCALAPPDATA",
        f"message box titled {BOX_TITLE!r} read and closed; it says {REFUSAL!r} and where the log is",
        "exit code 1; log written under the throwaway folder, no ticket, no key; "
        "real per-user log untouched; no process left running",
    ]


# -- the build -----------------------------------------------------------------------------


def check_build_environment() -> None:
    """The locked PyInstaller, and the studio's own dependencies, must be installed."""
    want = pinned_pyinstaller()
    hint = "uv sync --locked --extra studio --group package"
    if importlib.util.find_spec("PyInstaller") is None:
        raise BuildError(f"PyInstaller is not installed. Install the locked one with: {hint}")
    import PyInstaller

    if PyInstaller.__version__ != want:
        raise BuildError(f"PyInstaller {PyInstaller.__version__} is installed but pyproject.toml "
                         f"pins {want}. Sync the locked one with: {hint}")
    missing = [m for m in REQUIRED_MODULES if importlib.util.find_spec(m) is None]
    if missing:
        raise BuildError(f"the studio's dependencies are not installed ({', '.join(missing)}). "
                         f"Install them with: {hint}")


def run_build() -> None:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
           "--workpath", str(WORK_DIR), "--distpath", str(APP_PARENT), str(SPEC)]
    print("building:", " ".join(cmd[1:]), flush=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        done = subprocess.run(cmd, cwd=PROJECT_ROOT, env=env, timeout=BUILD_LIMIT, check=False)
    except subprocess.TimeoutExpired:
        raise BuildError(f"PyInstaller ran past {BUILD_LIMIT:.0f} seconds and was stopped") from None
    if done.returncode != 0:
        raise BuildError(f"PyInstaller failed with exit code {done.returncode}")


def human(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build, check and zip the packaged Aseprite Studio (Windows only for now).")
    parser.add_argument("--skip-build", action="store_true",
                        help="do not run PyInstaller; check and zip the folder already built")
    parser.add_argument("--keep", action="store_true",
                        help="keep the throwaway folders the checks used")
    parser.add_argument("--skip-windowed", action="store_true",
                        help="do not start the windowed executable to check its message box "
                             "and log (the smoke test of the console one still runs)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    started = time.monotonic()
    try:
        tag = platform_tag(platform.system(), platform.machine())
        version = package_version()
        folder = APP_PARENT / APP_NAME
        if not args.skip_build:
            check_build_environment()
            run_build()
        print(f"\nchecking {folder}", flush=True)
        problems = scan_folder(folder)
        if problems:
            raise BuildError("the built folder is not fit to ship:\n  " + "\n  ".join(problems))
        print("  scan: both executables and the page are there; nothing forbidden")
        for line in smoke_test(folder, keep=args.keep):
            print(f"  smoke: {line}")
        if args.skip_windowed:
            print("  windowed: skipped (--skip-windowed)")
        else:
            for line in windowed_check(folder, keep=args.keep):
                print(f"  windowed: {line}")
        target = DIST_DIR / zip_name(version, tag)
        digest = make_zip(folder, target)
    except BuildError as exc:
        print(f"\nFAILED: {exc}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired as exc:
        print(f"\nFAILED: {exc.cmd} ran past its time limit", file=sys.stderr)
        return 1

    files = files_in(folder)
    print("\nBuilt the packaged Aseprite Studio")
    print(f"  version   {version} ({tag})")
    print(f"  folder    {folder}")
    print(f"            {human(sum(f.stat().st_size for f in files))} in {len(files)} files")
    print(f"  zip       {target} ({human(target.stat().st_size)})")
    print(f"  sha256    {digest}")
    print(f"  took      {time.monotonic() - started:.0f} seconds")
    print("  unsigned: Windows SmartScreen will warn about it (docs/DEVELOPMENT.md).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
