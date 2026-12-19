"""Undo and redo for a turn: what the files a turn named looked like before and after it.

The tools save in place, so without this an instruction that goes wrong costs the
drawing it went wrong on. Before a tool that can write runs, every file its arguments
name is copied aside once per turn; a file the arguments name that does not exist yet is
remembered as one the turn may create.

What this does not see is a file written under a name the arguments do not spell out,
which is how the multi-file exports name their frames. Those are new files that never
replace anything unless `overwrite` is passed, and undo leaves them where they are.

Undoing a turn first copies aside what its files hold now, which is what a redo puts
back. A redo is only offered until the next write: a turn redone on top of work made
after the undo would overwrite that work with the older picture.

Nothing is deleted. Undoing moves a file the turn created into the session folder
instead of removing it, and every copy is kept until the studio exits, so an undo or a
redo that was itself a mistake can be recovered by hand.

When the studio exits, the folder goes, unless an undo or a redo was ever taken in it.
Until then every copy in it is an older state of a file that is still in the workspace,
and the undo history is only for the session. From the first undo on, the folder can
hold the only copy of something: a file that was taken away, or the work an undo
replaced. Telling those apart from the plain copies would mean trusting bookkeeping to
decide what to destroy, so the whole folder is kept instead, with a note in it saying
what it is, until the system clears its temporary files.

A folder this studio made carries a lock file, held for as long as the studio runs (see
`locks`). That is what lets a later start remove folders left by a studio that crashed:
one with the lock file, no note, and a lock nobody holds is provably this app's and
provably finished with. Anything else in the temporary folder is left alone.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..tools.common import resolve_path
from . import locks

# Deep enough for an asset spec or an operation batch, shallow enough to stop.
_MAX_DEPTH = 6

PREFIX = "aseprite_studio_"
# Held by the running studio; its first line is what marks the folder as this app's.
OWNER = "owner.lock"
_MARK = "aseprite-studio undo folder"
# Written before the first undo or redo touches a file, for the person who finds the
# folder. The decision to keep it is also a line in the owner file (`_KEPT_LINE`), so
# that deleting this note alone does not turn the folder into one to sweep away.
KEPT = "KEPT-README.txt"
_KEPT_LINE = "kept"
_KEPT_TEXT = (
    "Aseprite Studio kept this folder when it closed, because an undo or a redo was\n"
    "taken in that session. It may hold the only copy of a file that undo took away, or\n"
    "of work that an undo replaced. Files are numbered in the order they were copied;\n"
    "each keeps its original extension. Delete the whole folder once you are sure you do\n"
    "not need anything in it; the studio will not delete it.\n"
)


def scratch_parent() -> Path:
    """Where the undo folders are made: the system temporary folder."""
    return Path(tempfile.gettempdir())


def named_files(arguments: Any) -> list[Path]:
    """Every workspace path the arguments spell out, in the order they appear.

    A string counts as a path when it has a file extension and resolves to somewhere
    the server would let a tool write, which is the workspace unless the operator has
    allowed absolute paths. Colours, layer names and easing names have no extension, so
    they are not mistaken for files; a string that only looks like a path resolves to a
    file that does not exist and never comes to matter.
    """
    found: list[Path] = []

    def walk(value: Any, depth: int) -> None:
        if depth > _MAX_DEPTH:
            return
        if isinstance(value, str):
            if not value or len(value) > 260 or "\n" in value or not Path(value).suffix:
                return
            try:
                path = resolve_path(value)
            except Exception:
                return
            if path not in found:
                found.append(path)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item, depth + 1)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item, depth + 1)

    walk(arguments, 0)
    return found


@dataclass
class _Turn:
    """One step of history. Each map is path -> a copy of the file, or None if absent."""

    before: dict[Path, Path | None]
    # What the files held when the turn was undone. Taken by undo, put back by redo.
    after: dict[Path, Path | None] | None = None
    # What the files held just before a redo wrote over them. Never put back by anything:
    # it is there so that an edit made outside the studio between the undo and the redo
    # still has a copy.
    overwritten: dict[Path, Path | None] | None = None
    # The redo history this turn's first write ended, so a turn that turns out to have
    # written nothing (a stroke the tool refused) can hand it back.
    cleared: list[_Turn] | None = None
    # Whose step it is, for the Undo button: a few words, and the conversation it was in.
    label: str = ""
    conversation: str | None = None


class Checkpoints:
    """The undo history, newest last, and the turns undone since the last write."""

    def __init__(self, root: Path | None = None) -> None:
        """`root` is a folder the caller owns, which is never removed. Without one, a
        folder of the studio's own is made, held, and removed at `close`."""
        self._held: locks.Held | None = None
        self._owned = not root
        self._closed = False
        self._kept = False
        self._noted = False
        if root:
            self._root = Path(root)
            self._root.mkdir(parents=True, exist_ok=True)
        else:
            self._root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=scratch_parent()))
            try:
                self._held = locks.try_hold(self._root / OWNER, f"{_MARK}\npid {os.getpid()}\n")
            except OSError:
                # Undo still works. Without the mark the folder is simply never taken
                # for a crashed run's, and `close` still removes it.
                self._held = None
        self._turns: list[_Turn] = []
        self._undone: list[_Turn] = []
        self._copies = 0

    @property
    def root(self) -> Path:
        return self._root

    @property
    def kept(self) -> bool:
        """Whether the folder may hold the only copy of something, and so stays."""
        return self._kept

    def _keep(self) -> None:
        """Mark the folder as one to keep, before anything that makes it one.

        Raises if the note cannot be written, so the undo stops before it has touched
        a file: a crashed run's folder without the note would be removed at the next
        start, taken-away files and all.
        """
        self._kept = True
        if self._owned:
            if self._held is not None and not self._noted:
                # Remembered only once it is written: a write that failed stopped that
                # undo, and the next one must try again before it moves anything.
                self._held.note(f"{_MARK}\npid {os.getpid()}\n{_KEPT_LINE}\n")
                self._noted = True
            note = self._root / KEPT
            if not note.is_file():
                note.write_text(_KEPT_TEXT, encoding="utf-8")

    def close(self) -> bool:
        """At exit: remove the folder unless it is one to keep. Returns whether it went.

        Never raises, because a failure to tidy up must not stop the studio exiting.
        A folder the caller gave is never removed.
        """
        if not self._owned or self._closed:
            return False
        self._closed = True
        held, self._held = self._held, None
        keep = self._kept or _marked_kept(self._root)
        if held is not None:
            held.release()
        if keep:
            return False
        try:
            shutil.rmtree(self._root)
        except OSError:
            # Something still has a file open (an antivirus scan, another studio's
            # sweep). What is left has the mark and no lock, so a later start removes it.
            return False
        return True

    @property
    def durable(self) -> bool:
        """False: this history lasts for one run (see `history` for the one that stays)."""
        return False

    def begin_turn(self, label: str = "", conversation: str | None = None) -> None:
        self._turns.append(_Turn(before={}, label=label, conversation=conversation))

    def end_turn(self) -> None:
        """Nothing to do here: `after` is taken when the turn is undone."""

    def next_undo(self) -> dict[str, Any] | None:
        for turn in reversed(self._turns):
            if turn.before:
                return {"label": turn.label, "conversation": turn.conversation}
        return None

    def next_redo(self) -> dict[str, Any] | None:
        if not self._undone:
            return None
        return {"label": self._undone[-1].label, "conversation": self._undone[-1].conversation}

    def can_undo(self) -> bool:
        return any(turn.before for turn in self._turns)

    def can_redo(self) -> bool:
        return bool(self._undone)

    def _slot(self, path: Path) -> Path:
        self._copies += 1
        return self._root / f"{self._copies:05d}{path.suffix}"

    def discard_turn(self) -> None:
        """Forget the newest turn without restoring anything: nothing was written in it."""
        if self._turns:
            turn = self._turns.pop()
            if turn.cleared is not None and not self._undone:
                self._undone = turn.cleared

    def checkpoint_paths(self) -> frozenset[Path]:
        """Which files this turn already protected before preparing another write."""
        return frozenset(self._turns[-1].before) if self._turns else frozenset()

    def discard_prepared_paths(self, keep: frozenset[Path]) -> None:
        """Drop only checkpoints first prepared for a tool that never dispatched."""
        if self._turns:
            before = self._turns[-1].before
            for path in before.keys() - keep:
                del before[path]

    def before_write(self, arguments: Any) -> None:
        """Record the state of every file `arguments` names, once per turn each.

        Any write ends the redo history, as in any editor: what was undone was undone
        from a picture that is about to change.
        """
        if not self._turns:
            self.begin_turn()
        turn = self._turns[-1]
        if self._undone:
            if turn.cleared is None:
                turn.cleared = self._undone
            self._undone = []
        for path in named_files(arguments):
            if path in turn.before:
                continue
            if path.is_file():
                copy = self._slot(path)
                shutil.copy2(path, copy)
                turn.before[path] = copy
            elif not path.exists():
                turn.before[path] = None

    def _snapshot(self, paths: Any) -> dict[Path, Path | None]:
        """A copy of each of `paths` as it is now, or None for one that is not there."""
        taken: dict[Path, Path | None] = {}
        for path in paths:
            if path.is_file():
                copy = self._slot(path)
                shutil.copy2(path, copy)
                taken[path] = copy
            else:
                taken[path] = None
        return taken

    def _put(self, states: dict[Path, Path | None]) -> dict[str, list[str]]:
        """Make each path hold its copy, or move it aside where it should be absent.

        Copying a file back twice is harmless and a file already moved aside is skipped,
        so running this again after it failed part way finishes the job.
        """
        restored: list[str] = []
        removed: list[str] = []
        for path, copy in states.items():
            if copy is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copy, path)
                restored.append(str(path))
            elif path.is_file():
                shutil.move(str(path), str(self._slot(path)))
                removed.append(str(path))
        return {"restored": restored, "removed": removed}

    def undo(self, force: bool = False) -> dict[str, list[str]]:
        """Put back the most recent turn that touched a file. Returns what moved.

        `force` is for the history kept in the workspace, which checks for changes made
        outside the studio; this one copies aside whatever is there and needs no asking.
        """
        while self._turns and not self._turns[-1].before:
            self._turns.pop()
        if not self._turns:
            return {"restored": [], "removed": []}
        # The turn is only forgotten once every file is back. If a copy fails part way
        # (a file held open by another program), the entry stays, and undoing again
        # finishes the job. What the files held is taken once, before any of them is
        # touched, and kept on the turn: a retry that took it again would record a file
        # it had already put back as the turn's own work, and redo would lose that work.
        turn = self._turns[-1]
        self._keep()
        if turn.after is None:
            turn.after = self._snapshot(turn.before)
        moved = self._put(turn.before)
        self._turns.pop()
        self._undone.append(turn)
        return moved

    def redo(self, force: bool = False) -> dict[str, list[str]]:
        """Put back the most recently undone turn. Returns what moved. `force` as for undo.

        Any write through the studio since the undo would have ended the redo history,
        so the copies taken before the turn still describe the files as the studio left
        them, and the turn goes back on the undo history exactly as it was. A write from
        outside (the same file saved in Aseprite meanwhile) is the one thing that could
        have changed them, so they are copied aside before being written over. Nothing
        reads that copy back; it exists so that redo, like undo, destroys nothing.
        """
        if not self._undone:
            return {"restored": [], "removed": []}
        # As with undo, the step is only taken off once every file is back, so a redo
        # that fails part way is finished by redoing again.
        turn = self._undone[-1]
        self._keep()
        if turn.overwritten is None:
            turn.overwritten = self._snapshot(list(turn.after or {}))
        moved = self._put(turn.after or {})
        self._undone.pop()
        # Taken afresh on the next undo, from whatever the files hold then.
        turn.after = None
        turn.overwritten = None
        turn.cleared = None
        self._turns.append(turn)
        return moved


# -- what crashed runs left behind --------------------------------------------------------


def _only_plain_files(folder: Path) -> bool:
    """Whether everything in `folder` is an ordinary file: no folder, link or junction.

    The studio puts nothing else in its folders, so anything else means the folder is
    not one of them, and deleting through a link could reach somewhere that is not.
    """
    with os.scandir(folder) as entries:
        return all(entry.is_file(follow_symlinks=False) for entry in entries)


def _marked_kept(folder: Path) -> bool:
    """Whether the folder says to keep it: by its note, or by the line in its owner file."""
    if (folder / KEPT).exists():
        return True
    return _KEPT_LINE in locks.note_of(folder / OWNER).splitlines()


def _ours(folder: Path) -> bool:
    """Whether `folder` is a real folder of this user's, marked as a studio undo folder."""
    try:
        status = os.lstat(folder)
    except OSError:
        return False
    if not stat.S_ISDIR(status.st_mode) or locks.is_link(folder):
        return False
    if sys.platform != "win32" and status.st_uid != os.getuid():
        # The temporary folder is shared between accounts there; another's is not ours.
        return False
    owner = folder / OWNER
    if locks.is_link(owner) or not owner.is_file():
        return False
    return locks.note_of(owner).startswith(_MARK)


def sweep(parent: Path | None = None) -> list[Path]:
    """Remove undo folders left by studios that stopped without closing. Never raises.

    A folder goes only if it is marked as this app's, holds nothing but ordinary files,
    has no note saying to keep it, and its lock can be taken, which the system allows
    only once the studio that held it has ended. The lock is held while the folder is
    emptied, so the check and the removal are about the same moment.
    """
    removed: list[Path] = []
    parent = Path(parent) if parent is not None else scratch_parent()
    try:
        candidates = sorted(parent.glob(PREFIX + "*"))
    except OSError:
        return removed
    for folder in candidates:
        try:
            if not _ours(folder) or _marked_kept(folder) or not _only_plain_files(folder):
                continue
            owner = folder / OWNER
            held = locks.try_hold(owner)
            if held is None:
                continue                    # a studio that is running now
            try:
                # Looked at again under the lock: the note could have been written by
                # the owner just before it ended.
                if _marked_kept(folder) or not _only_plain_files(folder):
                    continue
                for item in folder.iterdir():
                    if item.name != OWNER:
                        item.unlink()
            finally:
                held.release()
            owner.unlink()
            folder.rmdir()
            removed.append(folder)
        except OSError:
            # A folder that could not be looked at or emptied is left for next time.
            continue
    return removed
