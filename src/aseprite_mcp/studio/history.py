"""Undo that outlives the studio: the history kept in the workspace, in `.studio/undo`.

`checkpoints.Checkpoints` keeps its copies in a temporary folder for one run. This keeps
the same history in the workspace, so closing the studio and opening it again does not
lose it. It is used only when the workspace is claimed (`project.claim_workspace`), which
is what keeps two studios from writing one history; without a claim, or when what is on
disk cannot be trusted, the studio falls back to the temporary folder and says so.

Layout:

  .studio/undo/index.json       the steps, newest last, and the steps undone since
  .studio/undo/blobs/<sha256>   each file state, named by the SHA-256 of its bytes

A blob has no extension, so nothing in it is ever listed as a sprite. Every hash the
index names is a blob, and blobs are written before the index that names them: a crash
can leave a blob nobody names, which the next tidy removes, never an index naming a blob
that is not there.

A step records, for each file it wrote, what the file held before (`before`) and after
(`after`), as hashes, or null for a file that was not there. `after` is taken when the
step ends. Before an undo the files are hashed again: one that no longer matches `after`
was changed outside the studio since, and the undo waits for the person to confirm it,
having kept what is there now, which is what Redo then brings back. A redo checks the
files against `before` the same way.

A workspace can come from someone else, so `index.json` is read as untrusted input: its
size and counts are bounded, every path must be a plain relative path that resolves
inside the workspace, the folders must be real folders and the blobs regular files that
match their names. Anything else and none of it is used, nothing is deleted, and the
studio runs on the temporary folder for this run.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import locks
from .checkpoints import Checkpoints, named_files
from .project import (
    CONVERSATION_ID,
    FOLDER,
    MAX_JSON_DEPTH,
    TooDeep,
    _replace_with,
    file_hash,
    inside,
    names_studio_folder,
    plain_file,
    plain_folder,
    read_json,
    relative_name,
    workspace_file,
)

VERSION = 1
UNDO = "undo"
INDEX = "index.json"
BLOBS = "blobs"
MAX_STEPS = 200
DEFAULT_BUDGET_MB = 256
# What ASEPRITE_STUDIO_UNDO_MB may be set to.
BUDGET_RANGE_MB = (16, 65_536)
# Bounds on what is read from an index that may not be this studio's.
MAX_INDEX_BYTES = 16_000_000
MAX_FILES_PER_STEP = 4096
MAX_LABEL = 200
_HASH = re.compile(r"[0-9a-f]{64}")
_STEP = re.compile(r"s-[0-9a-f]{12}")
_CHUNK = 1 << 20
ENVIRONMENT = "ASEPRITE_STUDIO_UNDO_MB"


class Untrusted(Exception):
    """The undo folder will not be used. The message says why, in words for the page."""


class OutsideChange(Exception):
    """Files were changed outside the studio since the step; the person has to confirm."""

    def __init__(self, names: list[str], *, redo: bool = False) -> None:
        self.names = names
        shown = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        were = "was" if len(names) == 1 else "were"
        if redo:
            text = (f"{shown} {were} changed outside the studio since the undo. Redo puts back "
                    "the later picture; what is there now is kept and Undo brings it back.")
        else:
            text = (f"{shown} {were} changed outside the studio since this step. Undo puts back "
                    "the older picture; what is there now is kept and Redo brings it back.")
        super().__init__(text)


def budget_from_environment() -> int:
    """The blob budget in bytes, from ASEPRITE_STUDIO_UNDO_MB. Raises ValueError."""
    raw = os.environ.get(ENVIRONMENT, "")
    if not raw.strip():
        return DEFAULT_BUDGET_MB * 1_000_000
    low, high = BUDGET_RANGE_MB
    # ASCII digits and nothing else: str.isdigit() also takes full-width and other
    # scripts' digits, which int() reads, so a value no one can see is wrong would pass.
    if not re.fullmatch(r"[0-9]+", raw) or not low <= int(raw) <= high:
        raise ValueError(f"{ENVIRONMENT} is {raw!r}; it is a whole number of megabytes from "
                         f"{low} to {high}.")
    return int(raw) * 1_000_000


@dataclass
class _Entry:
    # Workspace-relative, with forward slashes. None for a file the history cannot keep
    # across runs (outside the workspace, which ASEPRITE_MCP_ALLOW_ABSOLUTE permits, or
    # inside .studio): it is undone in this run like any other and not written down.
    rel: str | None
    before: str | None
    after: str | None = None


@dataclass
class _Step:
    id: str
    time: float
    label: str
    conversation: str | None
    files: dict[Path, _Entry] = field(default_factory=dict)
    # Whether `after` was taken. A step that never ended (the studio stopped mid-turn)
    # has no reliable `after`, so its undo is confirmed like an outside change.
    ended: bool = False
    # The redo list this step's first write ended, handed back if the step wrote nothing.
    cleared: list[_Step] | None = None
    # "undo" or "redo" while that is putting files back, saved before the first file is
    # touched: a retry after a crash or a refused file then finishes it without asking,
    # since a file holding either of the step's two states was left by the studio.
    moving: str | None = None


class DurableCheckpoints:
    """The same history as `Checkpoints`, kept in the workspace. See the module notes."""

    def __init__(self, workspace: Path, budget: int) -> None:
        """Use `open`, which checks what is on disk first."""
        self._workspace = Path(workspace).resolve()
        self._root = self._workspace / FOLDER / UNDO
        self._blobs = self._root / BLOBS
        self._index = self._root / INDEX
        self._budget = budget
        self._undo: list[_Step] = []
        self._redo: list[_Step] = []

    # -- opening --------------------------------------------------------------------------

    @classmethod
    def open(cls, workspace: Path, budget: int | None = None) -> DurableCheckpoints:
        """The history kept in `workspace`. Raises Untrusted when it is not one to use."""
        history = cls(workspace, budget_from_environment() if budget is None else budget)
        history._load()
        return history

    def _load(self) -> None:
        studio = self._root.parent
        if not plain_folder(studio):
            raise Untrusted(f"the {FOLDER} folder is not a plain folder")
        for folder in (self._root, self._blobs):
            if os.path.lexists(folder) and not plain_folder(folder):
                raise Untrusted(f"{folder.relative_to(self._workspace).as_posix()} is a link "
                                "or not a folder")
        if os.path.lexists(self._index):
            self._read_index()
        # Made only once what is there has passed every check: a history that is not
        # used is left exactly as it was found.
        for folder in (self._root, self._blobs):
            if not os.path.lexists(folder):
                try:
                    folder.mkdir()
                except OSError as exc:
                    raise Untrusted(f"{folder.name} could not be made ({exc})") from None
            if not plain_folder(folder):
                raise Untrusted(f"{folder.name} is not a plain folder")
        # Blobs a crash left with no step naming them.
        self._tidy()

    def _read_index(self) -> None:
        status = plain_file(self._index)
        if status is None:
            raise Untrusted("its index is not an ordinary file")
        if status.st_size > MAX_INDEX_BYTES:
            raise Untrusted("its index is larger than the studio reads")
        try:
            saved = read_json(self._index.read_bytes().decode("utf-8"))
        except TooDeep:
            raise Untrusted(f"its index nests more than {MAX_JSON_DEPTH} levels deep") from None
        except (OSError, ValueError) as exc:
            raise Untrusted(f"its index could not be read ({type(exc).__name__})") from None
        if not isinstance(saved, dict) or saved.get("version") != VERSION:
            raise Untrusted("its index is not one this studio writes")
        undo, redo = saved.get("undo"), saved.get("redo")
        if not isinstance(undo, list) or not isinstance(redo, list):
            raise Untrusted("its index has no step lists")
        if len(undo) + len(redo) > MAX_STEPS:
            raise Untrusted(f"its index holds more than {MAX_STEPS} steps")
        self._undo = [self._step(item) for item in undo]
        self._redo = [self._step(item) for item in redo]
        for sha in self._referenced():
            self._check_blob(sha)

    def _step(self, item: Any) -> _Step:
        if not isinstance(item, dict):
            raise Untrusted("a step in its index is not an object")
        ident, when, label = item.get("id"), item.get("time"), item.get("label")
        conversation, files, ended = item.get("conversation"), item.get("files"), item.get("ended")
        if not isinstance(ident, str) or not _STEP.fullmatch(ident):
            raise Untrusted("a step in its index has a malformed id")
        if isinstance(when, bool) or not isinstance(when, (int, float)):
            raise Untrusted("a step in its index has no time")
        if not isinstance(label, str) or len(label) > MAX_LABEL:
            raise Untrusted("a step in its index has a malformed label")
        if conversation is not None and (not isinstance(conversation, str)
                                         or not CONVERSATION_ID.fullmatch(conversation)):
            raise Untrusted("a step in its index names a malformed conversation")
        if not isinstance(ended, bool):
            raise Untrusted("a step in its index does not say whether it ended")
        moving = item.get("moving")
        if moving not in (None, "undo", "redo"):
            raise Untrusted("a step in its index has a malformed state")
        if not isinstance(files, list) or len(files) > MAX_FILES_PER_STEP:
            raise Untrusted("a step in its index has a malformed file list")
        step = _Step(ident, float(when), label, conversation, ended=ended, moving=moving)
        for entry in files:
            if not isinstance(entry, dict):
                raise Untrusted("a file in its index is not an object")
            rel, before, after = entry.get("path"), entry.get("before"), entry.get("after")
            for sha in (before, after):
                if sha is not None and (not isinstance(sha, str) or not _HASH.fullmatch(sha)):
                    raise Untrusted("a file in its index has a malformed hash")
            path = self._resolve(rel)
            if path in step.files:
                raise Untrusted("a step in its index names one file twice")
            step.files[path] = _Entry(rel, before, after)
        return step

    def _resolve(self, rel: Any) -> Path:
        """Where a path from the index is, if it is a plain relative path in the workspace."""
        path = workspace_file(rel, self._workspace)
        if path is None:
            shown = rel[:80] if isinstance(rel, str) else type(rel).__name__
            raise Untrusted(f"its index names a path that is not a plain path inside the "
                            f"workspace ({shown})")
        return path

    def _check_blob(self, sha: str) -> None:
        path = self._blobs / sha
        if plain_file(path) is None:
            raise Untrusted(f"a stored file it names is missing or not an ordinary file ({sha[:12]})")
        if file_hash(path) != sha:
            raise Untrusted(f"a stored file does not match its name ({sha[:12]})")

    # -- what Session reads ---------------------------------------------------------------

    @property
    def root(self) -> Path:
        return self._root

    @property
    def kept(self) -> bool:
        return True

    @property
    def durable(self) -> bool:
        return True

    def close(self) -> bool:
        """Nothing to tidy away: the history is meant to stay."""
        return False

    def can_undo(self) -> bool:
        return any(step.files for step in self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def next_undo(self) -> dict[str, Any] | None:
        for step in reversed(self._undo):
            if step.files:
                return {"label": step.label, "conversation": step.conversation}
        return None

    def next_redo(self) -> dict[str, Any] | None:
        if not self._redo:
            return None
        step = self._redo[-1]
        return {"label": step.label, "conversation": step.conversation}

    # -- recording ------------------------------------------------------------------------

    def begin_turn(self, label: str = "", conversation: str | None = None) -> None:
        self._undo.append(_Step(f"s-{secrets.token_hex(6)}", time.time(), label[:MAX_LABEL],
                                conversation))

    def discard_turn(self) -> None:
        """Forget the newest step without restoring anything: nothing was written in it."""
        if self._undo and not self._undo[-1].ended:
            step = self._undo.pop()
            if step.cleared is not None and not self._redo:
                self._redo = step.cleared
            if step.files or step.cleared is not None:
                self._save()

    def checkpoint_paths(self) -> frozenset[Path]:
        """Which files the current unfinished step already protects."""
        if self._undo and not self._undo[-1].ended:
            return frozenset(self._undo[-1].files)
        return frozenset()

    def discard_prepared_paths(self, keep: frozenset[Path]) -> None:
        """Forget paths first prepared for a canceled tool without restoring them."""
        if self._undo and not self._undo[-1].ended:
            files = self._undo[-1].files
            extra = files.keys() - keep
            for path in extra:
                del files[path]
            if extra:
                self._save()

    def before_write(self, arguments: Any) -> None:
        """Keep what every file `arguments` names holds now, once per step each.

        Any write ends the redo list, as with the temporary folder.
        """
        if not self._undo or self._undo[-1].ended:
            self.begin_turn()
        step = self._undo[-1]
        changed = False
        if self._redo:
            if step.cleared is None:
                step.cleared = self._redo
            self._redo = []
            changed = True
        for path in named_files(arguments):
            if path in step.files:
                continue
            if path.is_file():
                step.files[path] = _Entry(self._relative(path), self._keep(path))
            elif not os.path.lexists(path):
                step.files[path] = _Entry(self._relative(path), None)
            else:
                continue
            changed = True
        if changed:
            self._save()

    def end_turn(self) -> None:
        """Take `after` for the newest step, then keep within the caps. Never raises."""
        if not self._undo or self._undo[-1].ended:
            return
        step = self._undo[-1]
        try:
            for path, entry in step.files.items():
                entry.after = self._keep(path) if path.is_file() else None
            step.ended = True
            if not step.files:
                self._undo.pop()
            self._evict()
            self._save()
            self._tidy()
        except OSError as exc:
            # The step stays unended, which only means its undo is confirmed first.
            print(f"aseprite-studio: the end of an undo step was not recorded "
                  f"({type(exc).__name__}: {exc})", file=sys.stderr)

    def _relative(self, path: Path) -> str | None:
        return relative_name(path, self._workspace)

    def _keep(self, path: Path) -> str:
        """Copy `path` into the blobs. Returns its hash. Raises OSError."""
        handle, waiting = tempfile.mkstemp(dir=self._blobs, prefix="incoming.", suffix=".tmp")
        digest = hashlib.sha256()
        try:
            with os.fdopen(handle, "wb") as out, open(path, "rb") as source:
                for chunk in iter(lambda: source.read(_CHUNK), b""):
                    digest.update(chunk)
                    out.write(chunk)
            sha = digest.hexdigest()
            final = self._blobs / sha
            if plain_file(final) is not None:
                os.unlink(waiting)          # the same bytes are already kept
            else:
                # Replacing the name, never writing through it, whatever it is now.
                os.replace(waiting, final)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(waiting)
            raise
        return sha

    def _read(self, sha: str) -> bytes:
        """A blob's bytes, checked against its name. Raises OSError."""
        path = self._blobs / sha
        if plain_file(path) is None:
            raise OSError(f"the stored copy {sha[:12]} is missing or not an ordinary file")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise OSError(f"the stored copy {sha[:12]} does not match what was kept")
        return data

    # -- keeping it on disk ---------------------------------------------------------------

    def _referenced(self) -> set[str]:
        return {sha for step in (*self._undo, *self._redo) for entry in step.files.values()
                for sha in (entry.before, entry.after) if sha is not None}

    def _save(self) -> None:
        """Write the index whole. Every blob it names was written before. Raises OSError."""
        def plain(step: _Step) -> dict[str, Any]:
            return {"id": step.id, "time": step.time, "label": step.label,
                    "conversation": step.conversation, "ended": step.ended,
                    "moving": step.moving,
                    "files": [{"path": entry.rel, "before": entry.before, "after": entry.after}
                              for entry in step.files.values() if entry.rel is not None]}

        data = {"version": VERSION, "undo": [plain(step) for step in self._undo],
                "redo": [plain(step) for step in self._redo]}
        _replace_with(self._index, json.dumps(data).encode("utf-8"))

    def _evict(self) -> None:
        """Drop the oldest steps until the history is within its caps.

        Any step but the newest can go, ended or not: an old step the studio never
        finished must not become a floor nothing below can pass, or the history would
        grow past the count it is read back under and never be used again.
        """
        def size() -> int:
            total = 0
            for sha in self._referenced():
                status = plain_file(self._blobs / sha)
                total += status.st_size if status is not None else 0
            return total

        while len(self._undo) + len(self._redo) > MAX_STEPS and len(self._undo) > 1:
            self._undo.pop(0)
        while len(self._undo) > 1 and size() > self._budget:
            self._undo.pop(0)

    def _tidy(self) -> None:
        """Delete blobs no step names. Only regular files with a hash for a name, only
        in the blobs folder, and only once the index without them is written."""
        if not plain_folder(self._blobs):
            return
        wanted = self._referenced()
        with os.scandir(self._blobs) as entries:
            for entry in entries:
                if not _HASH.fullmatch(entry.name) or entry.name in wanted:
                    continue
                if not entry.is_file(follow_symlinks=False) or locks.is_link(entry.path):
                    continue
                with contextlib.suppress(OSError):
                    os.unlink(entry.path)

    # -- undo and redo --------------------------------------------------------------------

    def _put(self, states: dict[Path, str | None]) -> dict[str, list[str]]:
        """Make each path hold its blob, or take it away where it should be absent.

        Through a temporary file moved into place, so a link at the path is replaced,
        never written through. A file taken away is already kept as a blob.
        """
        restored: list[str] = []
        removed: list[str] = []
        for path, sha in states.items():
            if sha is not None:
                data = self._read(sha)
                self._safe_parent(path, make=True)
                _replace_with(path, data)
                restored.append(str(path))
            elif os.path.lexists(path) and not path.is_dir():
                self._safe_parent(path, make=False)
                os.unlink(path)
                removed.append(str(path))
        return {"restored": restored, "removed": removed}

    def _safe_parent(self, path: Path, *, make: bool) -> None:
        """Check, just before a file is replaced or removed, that every folder from the
        workspace down to it is a plain folder (no link or junction swapped in since the
        index was read) and that it is still in the workspace and outside `.studio`.
        Missing folders are made one at a time, each checked. Raises OSError."""
        try:
            rel = path.relative_to(self._workspace)
        except ValueError:
            # Outside the workspace, which only ASEPRITE_MCP_ALLOW_ABSOLUTE permits and
            # which is never read from the index: as the temporary history does it.
            if make:
                path.parent.mkdir(parents=True, exist_ok=True)
            return
        folder = self._workspace
        for part in rel.parts[:-1]:
            folder = folder / part
            if not os.path.lexists(folder) and make:
                folder.mkdir()
            if not plain_folder(folder):
                raise OSError(f"{folder} is a link or not a folder now, so nothing was "
                              "written through it")
        # The parent, not the file: a link at the file itself is replaced, not followed.
        # The studio's folder in any spelling is refused by rule too (`names_studio_folder`),
        # from the parent's name, or the file's own when it sits at the top.
        studio = self._workspace / FOLDER
        at_top = path.parent.resolve() == self._workspace.resolve()
        spelled = names_studio_folder(path.name) if at_top \
            else relative_name(path.parent, self._workspace) is None
        if not inside(path.parent, self._workspace) or inside(path.parent, studio) \
                or inside(path.parent / path.name.rstrip(". "), studio) or spelled:
            raise OSError(f"{path} is no longer a file the studio may change")

    def _named(self, paths: list[Path]) -> list[str]:
        return [self._relative(path) or str(path) for path in paths]

    def undo(self, force: bool = False) -> dict[str, list[str]]:
        """Put back the newest step that wrote a file. Raises OutsideChange unless `force`
        when a file no longer holds what the step left in it."""
        while self._undo and not self._undo[-1].files:
            self._undo.pop()
        if not self._undo:
            return {"restored": [], "removed": []}
        step = self._undo[-1]
        now = {path: file_hash(path) for path in step.files}
        if not step.ended:
            # No `after` was ever taken: what is there now is the step's result.
            changed = list(step.files)
        elif step.moving == "undo":
            # An undo stopped part way: a file already back at `before` was put back by
            # it. Only a file holding neither state changed outside since.
            changed = [path for path, entry in step.files.items()
                       if now[path] not in (entry.before, entry.after)]
        else:
            changed = [path for path, entry in step.files.items() if now[path] != entry.after]
        if changed and not force:
            raise OutsideChange(self._named(changed))
        # What is there now is kept, and named, before any file is touched: it is what
        # Redo brings back, outside changes included. A file holding `before` or `after`
        # keeps `after` as it is, so a half-finished undo never replaces the real result
        # with its own half-way state (whose loss would lose a picture for good).
        for path, entry in step.files.items():
            if not step.ended or now[path] not in (entry.before, entry.after):
                entry.after = self._keep(path) if now[path] is not None else None
        step.ended = True
        step.moving = "undo"
        self._save()
        moved = self._put({path: entry.before for path, entry in step.files.items()})
        step.moving = None
        self._undo.pop()
        self._redo.append(step)
        self._save()
        return moved

    def redo(self, force: bool = False) -> dict[str, list[str]]:
        """Put back the most recently undone step. Raises OutsideChange unless `force`
        when a file no longer holds what the undo left in it."""
        if not self._redo:
            return {"restored": [], "removed": []}
        step = self._redo[-1]
        now = {path: file_hash(path) for path in step.files}
        if step.moving == "redo":
            changed = [path for path, entry in step.files.items()
                       if now[path] not in (entry.before, entry.after)]
        else:
            changed = [path for path, entry in step.files.items() if now[path] != entry.before]
        if changed and not force:
            raise OutsideChange(self._named(changed), redo=True)
        for path, entry in step.files.items():
            # Kept, and what Undo now brings back instead; the mirror of undo's rule.
            if now[path] not in (entry.before, entry.after):
                entry.before = self._keep(path) if now[path] is not None else None
        step.moving = "redo"
        self._save()
        moved = self._put({path: entry.after for path, entry in step.files.items()})
        step.moving = None
        self._redo.pop()
        step.cleared = None
        self._undo.append(step)
        self._save()
        return moved


def open_history(workspace: Path, claimed: bool) -> tuple[Any, str | None]:
    """The undo history for this run, and a sentence for the page when it is not the
    one kept in the workspace. Raises ValueError for a malformed ASEPRITE_STUDIO_UNDO_MB."""
    budget = budget_from_environment()
    if not claimed:
        return Checkpoints(), ("This workspace's drive cannot be locked, so the undo history "
                               "lasts only until the studio closes.")
    try:
        return DurableCheckpoints.open(workspace, budget), None
    except (Untrusted, OSError) as exc:
        return Checkpoints(), (f"The undo history kept in this workspace was not used ({exc}), "
                               "so undo lasts only until the studio closes. Nothing in it was "
                               "changed or deleted.")
