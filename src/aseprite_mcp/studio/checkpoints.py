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
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..tools.common import resolve_path

# Deep enough for an asset spec or an operation batch, shallow enough to stop.
_MAX_DEPTH = 6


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


class Checkpoints:
    """The undo history, newest last, and the turns undone since the last write."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = Path(root) if root else Path(tempfile.mkdtemp(prefix="aseprite_studio_"))
        self._root.mkdir(parents=True, exist_ok=True)
        self._turns: list[_Turn] = []
        self._undone: list[_Turn] = []
        self._copies = 0

    @property
    def root(self) -> Path:
        return self._root

    def begin_turn(self) -> None:
        self._turns.append(_Turn(before={}))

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

    def undo(self) -> dict[str, list[str]]:
        """Put back the most recent turn that touched a file. Returns what moved."""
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
        if turn.after is None:
            turn.after = self._snapshot(turn.before)
        moved = self._put(turn.before)
        self._turns.pop()
        self._undone.append(turn)
        return moved

    def redo(self) -> dict[str, list[str]]:
        """Put back the most recently undone turn. Returns what moved.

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
