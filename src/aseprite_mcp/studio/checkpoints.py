"""Undo for a turn: what the files a turn named looked like before it touched them.

The tools save in place, so without this an instruction that goes wrong costs the
drawing it went wrong on. Before a tool that can write runs, every file its arguments
name is copied aside once per turn; a file the arguments name that does not exist yet is
remembered as one the turn may create.

What this does not see is a file written under a name the arguments do not spell out,
which is how the multi-file exports name their frames. Those are new files that never
replace anything unless `overwrite` is passed, and undo leaves them where they are.

Nothing is deleted. Undoing moves a file the turn created into the session folder
instead of removing it, so an undo that was itself a mistake can be recovered by hand
until the studio exits.
"""

from __future__ import annotations

import shutil
import tempfile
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


class Checkpoints:
    """One entry per turn: path -> the copy taken before the turn, or None if absent."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = Path(root) if root else Path(tempfile.mkdtemp(prefix="aseprite_studio_"))
        self._root.mkdir(parents=True, exist_ok=True)
        self._turns: list[dict[Path, Path | None]] = []
        self._copies = 0

    @property
    def root(self) -> Path:
        return self._root

    def begin_turn(self) -> None:
        self._turns.append({})

    def can_undo(self) -> bool:
        return any(self._turns)

    def _slot(self, path: Path) -> Path:
        self._copies += 1
        return self._root / f"{self._copies:05d}{path.suffix}"

    def discard_turn(self) -> None:
        """Forget the newest turn without restoring anything: nothing was written in it."""
        if self._turns:
            self._turns.pop()

    def before_write(self, arguments: Any) -> None:
        """Record the state of every file `arguments` names, once per turn each."""
        if not self._turns:
            self.begin_turn()
        turn = self._turns[-1]
        for path in named_files(arguments):
            if path in turn:
                continue
            if path.is_file():
                copy = self._slot(path)
                shutil.copy2(path, copy)
                turn[path] = copy
            elif not path.exists():
                turn[path] = None

    def undo(self) -> dict[str, list[str]]:
        """Put back the most recent turn that touched a file. Returns what moved."""
        while self._turns and not self._turns[-1]:
            self._turns.pop()
        if not self._turns:
            return {"restored": [], "removed": []}
        # The turn is only forgotten once every file is back. If a copy fails part way
        # (a file held open by another program), the entry stays, and undoing again
        # finishes the job: putting a file back twice is harmless.
        turn = self._turns[-1]
        restored: list[str] = []
        removed: list[str] = []
        for path, copy in turn.items():
            if copy is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copy, path)
                restored.append(str(path))
            elif path.is_file():
                shutil.move(str(path), str(self._slot(path)))
                removed.append(str(path))
        self._turns.pop()
        return {"restored": restored, "removed": removed}
