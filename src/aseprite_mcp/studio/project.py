"""The conversation, kept beside the sprites so closing the window does not end it.

It is written to `.studio/conversation.json` in the workspace after every round of a
turn, so a crash costs at most the round that was in flight. The write goes to a
temporary file that is then moved into place, so a crash during the write leaves the
previous copy and never half of a new one.

Two things are saved and they are restored on different terms. The transcript, which is
what the page shows, always comes back. The history, which is what Claude is sent, comes
back only if the model, the system prompt and the tool list are exactly what they were:
a history replayed against a different prompt is at best wasted cache and at worst
refused, because the thinking in it is bound to the request it was produced under. When
they differ, the transcript is shown and Claude starts fresh, and the page says so.

The file is plain JSON in the workspace. It holds what was said and drawn, never the
API key, which is stopped before it can enter a conversation.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..tools.common import resolve_path
from . import launch, locks

FOLDER = ".studio"
NAME = "conversation.json"
VERSION = 1
# Past this the file is not written: a conversation that large is mostly rendered
# previews, and rewriting it every round would cost more than it protects.
MAX_BYTES = 64_000_000


def plain(value: Any) -> Any:
    """`value` as JSON can hold it. SDK objects become the dicts the API sent."""
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    # A stand-in object in a test, or a type the SDK has not modelled: keep its fields.
    return {key: plain(item) for key, item in vars(value).items()}


def fingerprint(request: dict[str, Any]) -> str:
    """What a history was produced under: the model, the system prompt and the tools."""
    basis = json.dumps([request["model"], request["system"], request["tools"]], sort_keys=True)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _replace_with(path: Path, data: bytes) -> None:
    """Put `data` at `path` whole, or leave what was there. Raises OSError.

    It is written to a temporary file first and moved into place. The temporary file
    has a random name and is made exclusively, without following a link: a fixed name
    (`conversation.tmp`) could be planted as a link in a workspace that came from
    someone else, and writing to it would have overwritten whatever it pointed at.
    Moving onto `path` replaces a link there with the file; it does not write through.
    A random name also keeps two saves at once from sharing a temporary file.
    """
    handle, waiting = tempfile.mkstemp(dir=path.parent, prefix=path.stem + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(waiting, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(waiting)
        raise


class ConversationFile:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def save(self, *, fingerprint: str, messages: list[Any], events: list[dict[str, Any]],
             style: str | None = None) -> bool:
        """Write the conversation. Never raises: a failed save must not fail a turn.

        `style` is the style notes this conversation has been given, so that notes
        edited between runs are recognised as new.
        """
        try:
            packed = json.dumps({"version": VERSION, "fingerprint": fingerprint, "style": style,
                                 "messages": plain(messages), "events": events}).encode("utf-8")
            if len(packed) > MAX_BYTES:
                print("aseprite-studio: the conversation is too large to keep saving",
                      file=sys.stderr)
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _replace_with(self.path, packed)
            return True
        except Exception as exc:
            print(f"aseprite-studio: the conversation was not saved ({type(exc).__name__}: {exc})",
                  file=sys.stderr)
            return False

    def load(self) -> dict[str, Any] | None:
        """The saved conversation, or None when there is none worth restoring."""
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(saved, dict) or saved.get("version") != VERSION:
            return None
        if not isinstance(saved.get("messages"), list) or not isinstance(saved.get("events"), list):
            return None
        return saved

    def forget(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()


# -- what was on the stage --------------------------------------------------------------

OPENED = "opened.json"
_MAX_FRAME = 100_000


class LastOpened:
    """The sprite and frame on the stage, so the studio reopens where the person left it.

    It is its own small file and not part of the conversation, because a new chat, a
    conversation too large to save or `--fresh` should not lose it. What it names may
    have been deleted or renamed since, so `load` checks the file is still there and the
    page falls back to the first sprite when it is not.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def can_reopen(self, file: Any, frame: Any) -> bool:
        """Whether `file` names a file in the workspace and `frame` is a frame number."""
        if not isinstance(file, str) or not file or len(file) > 260 or "\n" in file:
            return False
        if isinstance(frame, bool) or not isinstance(frame, int) or not 1 <= frame <= _MAX_FRAME:
            return False
        # Resolved the way the tools resolve a name, so one edited by hand to point
        # outside the workspace is not reopened.
        try:
            return resolve_path(file).is_file()
        except Exception:
            return False

    def save(self, file: Any, frame: Any) -> bool:
        """Remember `file` at `frame`. Never raises; refuses what it could not reopen."""
        if not self.can_reopen(file, frame):
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _replace_with(self.path, json.dumps(
                {"version": VERSION, "file": file, "frame": frame}).encode("utf-8"))
            return True
        except OSError as exc:
            print(f"aseprite-studio: what was open was not remembered ({type(exc).__name__}: {exc})",
                  file=sys.stderr)
            return False

    def load(self) -> dict[str, Any] | None:
        """{file, frame} as last saved, or None when there is nothing that can be reopened."""
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(saved, dict) or saved.get("version") != VERSION:
            return None
        if not self.can_reopen(saved.get("file"), saved.get("frame")):
            return None
        return {"file": saved["file"], "frame": saved["frame"]}


# -- a shortcut, so the studio starts from an icon -------------------------------------------

_SHORTCUT = r"""
$folder = $env:STUDIO_SHORTCUT_FOLDER
if (-not $folder) { $folder = [Environment]::GetFolderPath('Desktop') }
$link = Join-Path $folder 'Aseprite Studio.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $env:STUDIO_SHORTCUT_TARGET
$shortcut.Arguments = [string]$env:STUDIO_SHORTCUT_ARGS
$shortcut.WorkingDirectory = $env:STUDIO_SHORTCUT_START
$shortcut.Description = 'Aseprite Studio (beta)'
$shortcut.Save()
Write-Output $link
"""


# The packaged app's windowed executable. The packaged folder also holds a console one,
# for --help and for debugging, and a shortcut made from that should still open the
# windowed one, as a shortcut made from python.exe runs pythonw.exe.
APP_EXE = "Aseprite Studio.exe"


def windowless_python() -> str:
    """What a shortcut runs: the program that starts without a console window.

    From an install of the package, that is this installation's pythonw.exe. In the
    packaged app there is no interpreter to name: the program is the app itself.
    """
    here = Path(sys.executable)
    quiet = here.with_name(APP_EXE if launch.packaged() else "pythonw.exe")
    return str(quiet if quiet.is_file() else here)


def shortcut_arguments() -> str:
    """What the shortcut passes to `windowless_python()`: none to the packaged app."""
    return "" if launch.packaged() else "-m aseprite_mcp.studio"


def make_shortcut(folder: str | None = None) -> str:
    """Put an Aseprite Studio shortcut on the desktop (Windows). Returns where it is.

    The shortcut runs this installation's own interpreter, or the packaged app itself,
    so it keeps working as long as the clone and its environment, or the app's folder,
    stay where they are. Everything it needs is passed through the environment, not
    written into the script, so a path with a quote or a dollar sign in it cannot change
    what the script does.
    """
    if sys.platform != "win32":
        raise OSError("Shortcuts are made on Windows only for now. Start the studio with "
                      "`aseprite-studio` from a terminal.")
    env = {**os.environ, "STUDIO_SHORTCUT_TARGET": windowless_python(),
           "STUDIO_SHORTCUT_ARGS": shortcut_arguments(),
           "STUDIO_SHORTCUT_START": str(Path.home())}
    if folder:
        env["STUDIO_SHORTCUT_FOLDER"] = folder
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _SHORTCUT],
        capture_output=True, text=True, timeout=60, env=env, check=False,
    )
    if done.returncode != 0 or not done.stdout.strip():
        raise OSError(f"Windows did not create the shortcut: {done.stderr.strip() or 'no reason given'}")
    return done.stdout.strip().splitlines()[-1]


# -- one studio per workspace -------------------------------------------------------------

LOCK = "studio.lock"


class WorkspaceRefused(Exception):
    """The studio will not start on this workspace. The message says what to do."""


class WorkspaceInUse(WorkspaceRefused):
    """Another studio is running on this workspace."""


def claim_workspace(workspace: Path) -> locks.Held | None:
    """Hold `workspace` for this studio until `release`, or until the process ends.

    Two studios on one workspace would each overwrite the other's conversation and
    record of what was open, so a second is refused. The lock is the system's (see
    `locks`), so a studio that crashed holds nothing and a new one starts as usual. Two
    studios on different workspaces never meet.

    Returns None when the workspace's file system cannot lock at all (some network
    drives): the studio then runs unguarded rather than not at all, because this guards
    against an accident, not an attacker.
    """
    path = Path(workspace) / FOLDER / LOCK
    if locks.is_link(path.parent):
        # The conversation and the record of what was open are written in that folder.
        # A workspace from someone else could point it at a folder of the person's own.
        raise WorkspaceRefused(
            f"The {FOLDER} folder in this workspace is a link to somewhere else, so the "
            f"studio will not write through it: {path.parent}. Delete the link (not what "
            "it points to) and start the studio again; it makes a new folder.")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        held = locks.try_hold(path, f"pid {os.getpid()}\n")
    except OSError as exc:
        print(f"aseprite-studio: could not check for another studio on this workspace "
              f"({type(exc).__name__}: {exc}); carrying on without the check.", file=sys.stderr)
        return None
    if held is None:
        said = locks.note_of(path).split()
        which = f" (process {said[1]})" if len(said) >= 2 and said[0] == "pid" and said[1].isdigit() else ""
        raise WorkspaceInUse(
            f"Aseprite Studio is already open on this workspace{which}: {workspace}. "
            "Switch to that window, or close it and start the studio again. To run a second "
            "studio at the same time, give it a different workspace by setting "
            "ASEPRITE_MCP_WORKSPACE.")
    return held
