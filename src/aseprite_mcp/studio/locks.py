"""A file lock that ends when the process that took it ends, however it ends.

A lock that is only a file with a process id in it is stale after a crash, and telling
a stale one from a live one means asking whether that process still exists, which goes
wrong when the number has been given to some other program since. So the lock here is
the operating system's own: `LockFileEx` on Windows (through `msvcrt.locking`) and
`flock` elsewhere. The system drops it when the holder closes the file or dies, so a
crash cannot leave anything locked, and a second holder is refused even within the same
process, because both kinds belong to an open file and not to a process.

The file also holds a short note (who took it, and when), which is only for messages.
On Windows a locked byte cannot be read by anyone else, so the lock is taken on a byte
far past the end of the note and the note stays readable.

A workspace can come from someone else, in an archive or a clone, so the lock file's
name is not trusted to be an ordinary file. Opened as it stood, a link planted under
that name would have had the note written over whatever it pointed at. The file is
therefore refused unless it is a regular file with this one name and nothing else:
not a symbolic link, not a junction, and not a hard link to a file elsewhere.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# Past anything a note will ever hold. Locking beyond the end of a file is allowed on
# both systems and does not make the file any larger.
_AT = 1 << 20
# What a refusal looks like. Anything else (a file system that cannot lock at all) is
# raised, because "someone else has it" would then be a guess.
_TAKEN = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


# Windows reparse points that stand for another place: a symbolic link and a junction.
# Others (a file kept in cloud storage, for one) are still the file itself.
_LINK_TAGS = {0xA000000C, 0xA0000003}


class NotALockFile(OSError):
    """The lock file's name leads somewhere else, or is not an ordinary file."""


def is_link(path: Path | str) -> bool:
    """Whether `path` itself is a symbolic link or a junction. False if it is missing."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(status.st_mode) or getattr(status, "st_reparse_tag", 0) in _LINK_TAGS


def _open(path: Path) -> int:
    """Open the lock file, creating it if need be, without following a link to it."""
    if is_link(path):
        raise NotALockFile(errno.EPERM, "the lock file is a link to somewhere else", str(path))
    flags = (os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
             | getattr(os, "O_NOFOLLOW", 0))
    for _ in range(3):
        try:
            return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        try:
            return os.open(path, flags)
        except FileNotFoundError:
            continue                    # removed between the two; make it
    raise NotALockFile(errno.EAGAIN, "the lock file keeps appearing and vanishing", str(path))


def _check(fd: int, path: Path) -> None:
    """Raise unless what was opened is an ordinary file known by this one name."""
    opened = os.fstat(fd)
    if not stat.S_ISREG(opened.st_mode):
        raise NotALockFile(errno.EPERM, "the lock file is not an ordinary file", str(path))
    if opened.st_nlink != 1:
        raise NotALockFile(errno.EPERM, "the lock file is also a file somewhere else "
                                        "(a hard link)", str(path))
    # The name is looked at again: it must still be the file that was opened, and
    # still not a link, or the name was swapped while it was being opened.
    if is_link(path) or not os.path.samestat(opened, os.lstat(path)):
        raise NotALockFile(errno.EPERM, "the lock file is a link to somewhere else", str(path))


class Held:
    """A lock this process holds. `release` is safe to call more than once."""

    def __init__(self, fd: int, path: Path) -> None:
        self._fd: int | None = fd
        self.path = path

    def note(self, text: str) -> None:
        """Replace what the file says. Raises OSError if it cannot be written."""
        if self._fd is None:
            raise OSError(errno.EBADF, "the lock has been released", str(self.path))
        os.ftruncate(self._fd, 0)
        os.lseek(self._fd, 0, os.SEEK_SET)
        os.write(self._fd, text.encode("utf-8"))

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        # Released before the file is closed: Windows otherwise frees a lock left on a
        # closed handle "when resources allow", which is not a promise of now.
        with contextlib.suppress(OSError):
            if os.name == "nt":
                os.lseek(fd, _AT, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


def try_hold(path: Path, note: str | None = None) -> Held | None:
    """Take the lock on `path`, creating the file if need be. None if someone holds it.

    `note`, when given, replaces what the file says, and is written only once the lock
    is held, so a note is never the work of a process that did not get the lock.

    Raises `NotALockFile` (an OSError) when the name is a link, a hard link to a file
    elsewhere, or not a regular file. Nothing is locked or written in that case.
    """
    path = Path(path)
    fd = _open(path)
    try:
        _check(fd, path)
    except OSError:
        os.close(fd)
        raise
    try:
        if os.name == "nt":
            os.lseek(fd, _AT, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in _TAKEN:
            return None
        raise
    held = Held(fd, path)
    if note is not None:
        try:
            held.note(note)
        except OSError:
            held.release()
            raise
    return held


def note_of(path: Path) -> str:
    """What the lock file says, or "" when it cannot be read."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")[:1000]
    except OSError:
        return ""
