"""How the studio was started, and how it reaches a person who has no console.

Started from an icon (the desktop shortcut runs pythonw, the packaged app is a windowed
executable) the studio has no console: `sys.stdout` and `sys.stderr` are None, whatever
it prints goes nowhere, and a start that fails shows nothing at all. The window simply
never appears. So without a console the output goes to a small log file, and a reason
for stopping is also shown in a message box, with where the log is.

Each decision is a small function here so that the tests can replace it: whether this is
a packaged build, whether there is a console, where the log goes, and the message box
itself, which a test must never really open.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

from ..core import config as core_config
from .keys import redact

TITLE = "Aseprite Studio"
# Each of the two files the log is kept in stops at this, so the log is never more than
# twice it. Plenty for a start-up and the errors of a long session; nothing to clean up.
MAX_LOG = 512_000
_HIDDEN = "[hidden]"


def packaged() -> bool:
    """Whether this is the packaged app (a frozen build) rather than an install of the
    Python package. The one place the question is answered."""
    return bool(getattr(sys, "frozen", False))


def has_console() -> bool:
    """Whether the process started with somewhere to print to.

    The original streams are asked, not the current ones, so the answer is the same
    after the output has been sent to the log.
    """
    return sys.__stderr__ is not None


def log_path() -> Path:
    """Where the log goes: the per-user data folder the workspace default also uses.

    That folder is chosen whether or not this is a source checkout, because a packaged
    app is never one and the log must not land inside the program's own folder.
    """
    return core_config._per_user_workspace().parent / "logs" / "studio.log"


def show_message(text: str, title: str = TITLE) -> None:
    """A native message box on Windows. Elsewhere, nothing: the log has the text."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        # MB_ICONERROR | MB_SETFOREGROUND: an icon start has no window of its own to
        # come in front of, and a box hidden behind other windows is not seen.
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 | 0x10000)
    except Exception:
        pass


class LogFile(io.TextIOBase):
    """A text stream to the log that takes secrets out of everything written to it.

    Keys are recognised by their shape (`keys.redact`); the launch link's ticket is
    added with `hide` once it exists. Whatever reaches the log, a traceback from a route
    included, passes through here first.
    """

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = Path(path)
        self._hidden: list[str] = []
        self._handle = self._open()

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            if self.path.stat().st_size > MAX_LOG:
                try:
                    os.replace(self.path, self.path.with_name(self.path.name + ".1"))
                except OSError:
                    # A second studio without a console has the file open, and Windows
                    # will not rename it. Emptied in place instead: losing the older
                    # lines is better than a log that never stops growing.
                    os.truncate(self.path, 0)
        return open(self.path, "a", encoding="utf-8", errors="replace")

    def hide(self, secret: str) -> None:
        if secret and secret not in self._hidden:
            self._hidden.append(secret)

    def scrub(self, text: str) -> str:
        shown = redact(str(text))
        for secret in self._hidden:
            shown = shown.replace(secret, _HIDDEN)
        return shown

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if self.closed:
            return len(text)
        if self._handle is None:
            # The last rollover could not reopen the file. Tried again here, so one
            # bad moment does not silence the log for the rest of the session.
            try:
                self._handle = self._open()
            except OSError:
                return len(text)
        shown = self.scrub(text)
        try:
            self._handle.write(shown)
            # Flushed every time: the process may be gone a moment later, and the
            # last lines are the ones that say why.
            self._handle.flush()
            if self._handle.tell() > MAX_LOG:
                full, self._handle = self._handle, None
                full.close()
                self._handle = self._open()
        except (OSError, ValueError):
            pass
        return len(text)

    def flush(self) -> None:
        with contextlib.suppress(OSError, ValueError, AttributeError):
            self._handle.flush()

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None:
            with contextlib.suppress(OSError):
                handle.close()
        super().close()


def to_log() -> LogFile | None:
    """Send whichever of stdout and stderr is missing to the log. None if neither is.

    Never raises: a log that cannot be opened leaves the streams as they were, and the
    message box is then the only thing that says anything.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return None
    try:
        log = LogFile(log_path())
    except Exception:
        # Not only OSError: finding the folder can fail in its own ways, and this runs
        # before anything is in place to report an error.
        return None
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log
    return log


def current_log() -> LogFile | None:
    """The log the output is going to, if it is going to one."""
    for stream in (sys.stderr, sys.stdout):
        if isinstance(stream, LogFile):
            return stream
    return None


def hide(secret: str) -> None:
    """Keep `secret` out of the log, if there is one."""
    log = current_log()
    if log is not None:
        log.hide(secret)


def tell(text: str) -> None:
    """Say why the studio is stopping where a person without a console will see it.

    The text goes to the log as well, so the log reads as the console would have.
    """
    log = current_log()
    if log is not None:
        log.write(f"\n{text.rstrip()}\n")
        text = log.scrub(f"{text.rstrip()}\n\nThe log is at {log.path}")
    show_message(redact(text))
