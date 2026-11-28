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
from pathlib import Path
from typing import Any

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
            waiting = self.path.with_suffix(".tmp")
            waiting.write_bytes(packed)
            os.replace(waiting, self.path)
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


# -- a shortcut, so the studio starts from an icon -------------------------------------------

_SHORTCUT = r"""
$folder = $env:STUDIO_SHORTCUT_FOLDER
if (-not $folder) { $folder = [Environment]::GetFolderPath('Desktop') }
$link = Join-Path $folder 'Aseprite Studio.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $env:STUDIO_SHORTCUT_TARGET
$shortcut.Arguments = '-m aseprite_mcp.studio'
$shortcut.WorkingDirectory = $env:STUDIO_SHORTCUT_START
$shortcut.Description = 'Aseprite Studio (beta)'
$shortcut.Save()
Write-Output $link
"""


def windowless_python() -> str:
    """The interpreter that runs without a console window, where there is one."""
    here = Path(sys.executable)
    quiet = here.with_name("pythonw.exe")
    return str(quiet if quiet.is_file() else here)


def make_shortcut(folder: str | None = None) -> str:
    """Put an Aseprite Studio shortcut on the desktop (Windows). Returns where it is.

    The shortcut runs this installation's own interpreter, so it keeps working as long
    as the clone and its environment stay where they are. Everything it needs is passed
    through the environment, not written into the script, so a path with a quote or a
    dollar sign in it cannot change what the script does.
    """
    if sys.platform != "win32":
        raise OSError("Shortcuts are made on Windows only for now. Start the studio with "
                      "`aseprite-studio` from a terminal.")
    env = {**os.environ, "STUDIO_SHORTCUT_TARGET": windowless_python(),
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
