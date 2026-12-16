"""The conversation, kept beside the sprites so closing the window does not end it.

It is written to `.studio/conversation.json` in the workspace after every round of a
turn, so a crash costs at most the round that was in flight. The write goes to a
temporary file that is then moved into place, so a crash during the write leaves the
previous copy and never half of a new one.

Two things are saved and they are restored on different terms. The transcript, which is
what the page shows, always comes back. The history, which is what Claude is sent, comes
back when it was made with the same model and the same tools: the same names and the
same argument schemas (`fingerprint`), and the same `HISTORY_VERSION`. When those differ
the transcript is shown and Claude starts fresh, and the page says so.

The wording of the system prompt and of the tool descriptions is kept apart (`wording`).
A thinking block is bound to the exact request it was produced under, so a history whose
wording has changed since is replayed without its thinking blocks: Claude keeps what was
said, drawn and called, and a rewording of the prompt does not cost anyone their
conversation. The first request after it writes the prompt cache again, once.

The file is plain JSON in the workspace. It holds what was said and drawn, never the
API key, which is stopped before it can enter a conversation.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ..core.runner import child_environment
from ..tools.common import resolve_path
from . import launch, locks

FOLDER = ".studio"
NAME = "conversation.json"
VERSION = 1
# Past this the file is not written: a conversation that large is mostly rendered
# previews, and rewriting it every round would cost more than it protects.
MAX_BYTES = 64_000_000
# A conversation's id, made by the studio. Checked on every route and every read, and
# the only thing a conversation's file name is ever built from.
CONVERSATION_ID = re.compile(r"c-[0-9a-f]{12}")


# How deep JSON the studio did not write itself may nest. Real data is a few levels deep
# (a conversation's content blocks are the deepest, at about eight); this leaves room.
MAX_JSON_DEPTH = 64
class TooDeep(ValueError):
    """JSON nested deeper than MAX_JSON_DEPTH."""


def _as_scanned(raw: bytes | bytearray | str) -> bytes | str:
    """Text to scan for depth: UTF-8 bytes as they are (no multi-byte UTF-8 sequence holds
    an ASCII byte, so a bracket or quote byte is always that character; a BOM is not one
    of them), anything else `json` would accept decoded once, the way `json.loads` would."""
    if isinstance(raw, str):
        return raw
    encoding = json.detect_encoding(raw)
    if encoding in ("utf-8", "utf-8-sig"):
        return bytes(raw)
    return bytes(raw).decode(encoding)          # UnicodeDecodeError is a ValueError


def check_depth(raw: bytes | str, limit: int = MAX_JSON_DEPTH) -> None:
    """Raise TooDeep if `raw` nests arrays and objects deeper than `limit`.

    One loop along the text, looking at each character once, keeping only whether it is
    inside a string, whether the last character was an escaping backslash, and the depth.
    No recursion, no regular expression and no parsing, so it is decided the same way on
    every platform whatever the interpreter's stack allows, a string that never closes
    costs one pass like anything else, and it stops at the first level past the limit.
    Brackets inside strings are not counted. Text that is not JSON is left for the parser
    to refuse; a lone backslash or an unterminated string simply ends the loop.

    Bytes are scanned as bytes when they are UTF-8 (no byte of a multi-byte UTF-8
    sequence is an ASCII quote, backslash or bracket, and a BOM is none of them), and
    decoded once otherwise, as `json.loads` would decode them."""
    data = _as_scanned(raw)
    if isinstance(data, bytes):
        quote, backslash, opens, closes = 34, 92, (91, 123), (93, 125)
    else:
        quote, backslash, opens, closes = '"', "\\", ("[", "{"), ("]", "}")
    depth, inside, escaped = 0, False, False
    for ch in data:
        if inside:
            if escaped:
                escaped = False
            elif ch == backslash:
                escaped = True
            elif ch == quote:
                inside = False
        elif ch == quote:
            inside = True
        elif ch in opens:
            depth += 1
            if depth > limit:
                raise TooDeep(f"the JSON is nested more than {limit} levels deep")
        elif ch in closes:
            depth -= 1


def read_json(raw: bytes | str) -> Any:
    """Parse JSON the studio did not write in this run. Raises ValueError for anything
    malformed, and TooDeep (a ValueError) for nesting past MAX_JSON_DEPTH.

    A workspace can come from someone else. The depth is bounded here by rule, before
    parsing, because how deep `json.loads` can go before RecursionError depends on the
    platform's stack and the Python version: the same document was refused for its depth
    on one system and parsed on another. RecursionError is still caught, as a second line.
    Bytes in UTF-16 or UTF-32 are decoded once here and parsed as that text.
    """
    data = _as_scanned(raw)
    check_depth(data)
    try:
        return json.loads(data)
    except RecursionError:
        raise TooDeep("the JSON is nested too deeply") from None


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


# Raised by hand when a change of the studio's means an old history must not be replayed
# even though the model and the tools' schemas are unchanged (a new kind of block in the
# history, a change in what a tool result means). Wording changes do not need it. 2 is the
# split of the fingerprint into what a history needs and how the prompt is worded; every
# conversation saved before it starts fresh once.
HISTORY_VERSION = 2


def fingerprint(request: dict[str, Any]) -> str:
    """What a history needs to be replayed: the model and each tool's name and schema."""
    tools = [[tool.get("name"), tool.get("type"), tool.get("input_schema"),
              bool(tool.get("defer_loading"))] for tool in request["tools"]]
    basis = json.dumps([HISTORY_VERSION, request["model"], tools], sort_keys=True)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def wording(request: dict[str, Any]) -> str:
    """How the request is worded: the system prompt and the tool descriptions."""
    basis = json.dumps([request["system"], [tool.get("description") for tool in request["tools"]]],
                       sort_keys=True)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def without_thinking(messages: list[Any]) -> list[Any]:
    """`messages` with every thinking block taken out, for a history replayed under new
    wording: a thinking block is only valid under the request it was produced under."""
    kept: list[Any] = []
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and message.get("role") == "assistant":
            blocks = [b for b in content if not (isinstance(b, dict)
                      and b.get("type") in ("thinking", "redacted_thinking"))]
            if not blocks:
                continue
            message = {**message, "content": blocks}
        kept.append(message)
    return kept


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
             style: str | None = None, wording: str | None = None) -> bool:
        """Write the conversation. Never raises: a failed save must not fail a turn.

        `style` is the style notes this conversation has been given, so that notes
        edited between runs are recognised as new.
        """
        try:
            packed = json.dumps({"version": VERSION, "fingerprint": fingerprint, "wording": wording,
                                 "style": style, "messages": plain(messages),
                                 "events": events}).encode("utf-8")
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
            saved = read_json(self.path.read_text(encoding="utf-8"))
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


# -- several conversations ----------------------------------------------------------------

CONVERSATIONS = "conversations"
CONVERSATIONS_INDEX = "index.json"
FILE_VERSION = 2
INDEX_VERSION = 1
MAX_CONVERSATIONS = 50
MAX_TITLE = 120
# What a conversation remembers about the files it worked on, at most.
MAX_KNOWN_FILES = 500
MIGRATED = NAME + ".migrated"
_SHA = re.compile(r"[0-9a-f]{64}")
_CHUNK = 1 << 20
# An index larger than this is not one the studio wrote; it is rebuilt from the files.
_MAX_INDEX_BYTES = 4_000_000


class ConversationsRefused(Exception):
    """The conversations folder will not be used. The message says what to do."""


def new_conversation_id() -> str:
    return "c-" + secrets.token_hex(6)


def file_hash(path: Path) -> str | None:
    """The SHA-256 of what `path` holds, or None when it is not a file. Raises OSError."""
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def plain_file(path: Path) -> os.stat_result | None:
    """`path`'s status if it is a regular file known by this one name, else None."""
    try:
        status = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(status.st_mode) or locks.is_link(path) or status.st_nlink != 1:
        return None
    return status


def plain_folder(path: Path) -> bool:
    """Whether `path` is a real folder: not a link, not a junction, not a file."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(status.st_mode) and not locks.is_link(path)


def workspace_file(rel: Any, workspace: Path) -> Path | None:
    """Where `rel` is, if it is a plain relative path (forward slashes, no `..`, not in
    .studio) that resolves inside `workspace`; otherwise None. For paths read from a
    file in the workspace, which may have come from someone else."""
    if not isinstance(rel, str) or not rel or len(rel) > 260 or "\x00" in rel or "\\" in rel:
        return None
    if PurePosixPath(rel).is_absolute() or PureWindowsPath(rel).is_absolute() \
            or PureWindowsPath(rel).drive or rel.startswith("/"):
        return None
    parts = PurePosixPath(rel).parts
    if ".." in parts or "." in parts or not parts or names_studio_folder(parts[0]):
        return None
    try:
        path = resolve_path(rel)
    except Exception:
        return None
    return path if relative_name(path, workspace) is not None else None


def inside(path: Path, folder: Path) -> bool:
    """Whether `path` is `folder` or under it, both resolved, compared the way the file
    system compares names (without regard to case on Windows). A string test on the
    unresolved parts would let `.STUDIO`, `.studio.` or a short 8.3 name past it."""
    try:
        child = os.path.normcase(str(Path(path).resolve()))
        parent = os.path.normcase(str(Path(folder).resolve()))
    except (OSError, ValueError, RuntimeError):
        return False
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def names_studio_folder(part: str) -> bool:
    """Whether a workspace-relative name's first part is the studio's own folder in any
    spelling a file system might take for it: case is ignored (Windows and macOS volumes
    usually ignore it, and a workspace on either can be reached from any system), and
    trailing dots and spaces are dropped (Windows drops them). Decided by rule, never by
    asking the file system, so it is the same on every platform."""
    return part.rstrip(". ").casefold() == FOLDER.casefold()


def relative_name(path: Path, workspace: Path) -> str | None:
    """`path` as a workspace-relative name with forward slashes, or None when it is
    outside the workspace or inside the studio's own folder (in any spelling of it, see
    `names_studio_folder`)."""
    workspace = Path(workspace).resolve()
    if not inside(path, workspace) or inside(path, workspace / FOLDER):
        return None
    try:
        resolved = Path(path).resolve()
        rel = resolved.relative_to(workspace).as_posix()
    except (OSError, ValueError):
        # Inside by the file system's comparison, but spelled with another case.
        resolved_text = str(Path(path).resolve())
        rel = PureWindowsPath(resolved_text[len(str(workspace)):].lstrip(os.sep)).as_posix()
    if rel and names_studio_folder(rel.split("/")[0]):
        return None
    return rel or None


def _summary(usage: Any) -> dict[str, Any]:
    """The part of a usage record the list shows: an estimate of cost, and requests."""
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    requests = usage.get("requests")
    return {"cost": float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool)
            and cost >= 0 else 0.0,
            "requests": requests if isinstance(requests, int) and not isinstance(requests, bool)
            and requests >= 0 else 0,
            "rough": bool(usage.get("rough"))}


class Conversations:
    """The conversations kept in `.studio/conversations`, one file each, and which is open.

    The files are the truth. `index.json` beside them is a cache of what the list shows,
    plus the active id and the spend of deleted conversations (`retired`); a missing or
    corrupt index is rebuilt by reading the files, and only `retired` is lost then. Ids
    are made here, checked against `CONVERSATION_ID` wherever one arrives, and a file
    name is only ever built from a checked id.
    """

    def __init__(self, studio: Path, *, provider: str = "anthropic") -> None:
        if provider not in ("anthropic", "openai"):
            raise ValueError("Unknown Studio conversation provider.")
        self.provider = provider
        self.studio = Path(studio)
        self.folder = self.studio / (CONVERSATIONS if provider == "anthropic" else "conversations-openai")
        self.legacy = self.studio / NAME
        self._index = self.folder / CONVERSATIONS_INDEX
        self.active: str | None = None
        self.retired: dict[str, Any] = _summary(None)
        # Whether conversation.json from before was brought in, so it never is twice.
        self.imported = False
        self._entries: dict[str, dict[str, Any]] = {}

    # -- starting -----------------------------------------------------------------------

    def start(self) -> str | None:
        """Make the folder, bring in a conversation.json from before, and read the index.

        Returns a sentence for the page when something was left alone. Raises
        ConversationsRefused when the folder is a link.
        """
        if os.path.lexists(self.folder) and not plain_folder(self.folder):
            raise ConversationsRefused(
                f"The {FOLDER}/{self.folder.name} folder in this workspace is a link or not a "
                f"folder, so the studio will not read or write through it: {self.folder}. "
                "Delete the link (not what it points to) and start the studio again.")
        self.folder.mkdir(parents=True, exist_ok=True)
        self._read_index()
        return self._migrate() if self.provider == "anthropic" else None

    def _migrate(self) -> str | None:
        """conversation.json, from a studio before several conversations, as one of them.

        Safe at any point of a crash: the old file is renamed only after its copy and
        the index are written. The index records that the import happened (`imported`),
        so deleting every conversation later does not bring it in again; if the index
        was lost, a copy marked `migrated` says the same. An import happens only while
        no conversation exists.
        """
        if not os.path.lexists(self.legacy):
            return None
        existing = self.ids()
        if not self.imported and any((self.load(ident) or {}).get("migrated") for ident in existing):
            self.imported = True
            self._write_index()
        if self.imported:
            return self._retire_legacy()
        if existing:
            return None
        status = plain_file(self.legacy)
        if status is None or status.st_size > MAX_BYTES:
            return (f"{NAME} from an earlier version is not an ordinary file of a size the "
                    "studio reads, so it was left where it is and not brought in.")
        old = ConversationFile(self.legacy).load()
        if old is None:
            return (f"{NAME} from an earlier version could not be read, so it was left where "
                    "it is and the studio started a new conversation.")
        ident = new_conversation_id()
        now = time.time()
        record = {"title": _title_of(old.get("events")), "created": now, "updated": now,
                  "model": None, "effort": None, "usage": None, "files": {},
                  "fingerprint": old.get("fingerprint"), "style": old.get("style"),
                  "messages": old["messages"], "events": old["events"], "migrated": True}
        self.imported = True
        if not self.save(ident, record):
            self.imported = False
            return f"{NAME} from an earlier version could not be copied, so it was left where it is."
        self.active = ident
        self._write_index()
        return self._retire_legacy()

    def _retire_legacy(self) -> str | None:
        """Rename the brought-in conversation.json out of the way, never over anything:
        to conversation.json.migrated, or .migrated.1 to .migrated.99 when that is taken.
        One that cannot be renamed stays where it is, is never brought in again, and is
        mentioned at each start until it is gone."""
        for n in range(100):
            target = self.studio / (MIGRATED if n == 0 else f"{MIGRATED}.{n}")
            if os.path.lexists(target):
                continue
            try:
                os.rename(self.legacy, target)
            except FileExistsError:
                continue
            except OSError as exc:
                return (f"{NAME} was brought in but could not be renamed ({exc}). It will not "
                        "be brought in again; delete it once you no longer need it.")
            return None
        return (f"{NAME} was brought in, but every name it could be renamed to is taken, so it "
                "was left where it is. It will not be brought in again; delete it once you no "
                "longer need it.")

    # -- the files ----------------------------------------------------------------------

    def _path(self, ident: Any) -> Path:
        if not isinstance(ident, str) or not CONVERSATION_ID.fullmatch(ident):
            raise ValueError("That is not a conversation id.")
        return self.folder / f"{ident}.json"

    def ids(self) -> list[str]:
        """The conversations on disk, by their files."""
        found = []
        with contextlib.suppress(OSError), os.scandir(self.folder) as entries:
            for entry in entries:
                ident = entry.name[:-5] if entry.name.endswith(".json") else ""
                if CONVERSATION_ID.fullmatch(ident) and plain_file(Path(entry.path)) is not None:
                    found.append(ident)
        return sorted(found)

    def load(self, ident: Any) -> dict[str, Any] | None:
        """A conversation as saved, or None when it is missing or not one to trust."""
        path = self._path(ident)
        status = plain_file(path)
        if status is None or status.st_size > MAX_BYTES:
            return None
        try:
            saved = read_json(path.read_bytes().decode("utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(saved, dict) or saved.get("version") != FILE_VERSION or saved.get("id") != ident:
            return None
        if saved.get("provider", "anthropic") != self.provider:
            return None
        if not isinstance(saved.get("messages"), list) or not isinstance(saved.get("events"), list):
            return None
        title = saved.get("title")
        saved["title"] = title[:MAX_TITLE] if isinstance(title, str) else ""
        for key in ("model", "effort"):
            if not isinstance(saved.get(key), str) or len(saved[key]) > 80:
                saved[key] = None
        files = saved.get("files")
        saved["files"] = {rel: sha for rel, sha in (files.items() if isinstance(files, dict) else [])
                          if isinstance(rel, str) and isinstance(sha, str) and _SHA.fullmatch(sha)
                          }
        if len(saved["files"]) > MAX_KNOWN_FILES:
            saved["files"] = dict(list(saved["files"].items())[-MAX_KNOWN_FILES:])
        saved["usage"] = saved.get("usage") if isinstance(saved.get("usage"), dict) else None
        saved["bytes"] = status.st_size
        return saved

    def save(self, ident: str, record: dict[str, Any]) -> bool:
        """Write one conversation and its line in the index. Never raises."""
        try:
            path = self._path(ident)
            if self.provider == "openai":
                record = {**record, "provider": "openai"}
            packed = json.dumps({**{key: plain(value) for key, value in record.items()},
                                 "version": FILE_VERSION, "id": ident}).encode("utf-8")
            if len(packed) > MAX_BYTES:
                print("aseprite-studio: the conversation is too large to keep saving", file=sys.stderr)
                return False
            _replace_with(path, packed)
            self._entries[ident] = self._entry(record, len(packed))
            self._write_index()
            return True
        except Exception as exc:
            print(f"aseprite-studio: the conversation was not saved ({type(exc).__name__}: {exc})",
                  file=sys.stderr)
            return False

    @staticmethod
    def _entry(record: dict[str, Any], size: int) -> dict[str, Any]:
        def number(value: Any) -> float:
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0

        title = record.get("title")
        return {"title": title[:MAX_TITLE] if isinstance(title, str) else "",
                "created": number(record.get("created")), "updated": number(record.get("updated")),
                "model": record.get("model") if isinstance(record.get("model"), str) else None,
                "usage": _summary(record.get("usage")), "bytes": size}

    # -- the index ----------------------------------------------------------------------

    def _read_index(self) -> None:
        on_disk = set(self.ids())
        saved: Any = None
        status = plain_file(self._index)
        if status is not None and status.st_size <= _MAX_INDEX_BYTES:
            with contextlib.suppress(OSError, ValueError):
                saved = read_json(self._index.read_bytes().decode("utf-8"))
        entries = saved.get("conversations") if isinstance(saved, dict) else None
        if (isinstance(saved, dict) and saved.get("version") == INDEX_VERSION
                and isinstance(entries, dict) and set(entries) == on_disk):
            self._entries = {}
            for ident in on_disk:
                entry = entries[ident] if isinstance(entries[ident], dict) else {}
                size = entry.get("bytes")
                self._entries[ident] = self._entry(entry, size if isinstance(size, int)
                                                   and not isinstance(size, bool) else 0)
            self.retired = _summary(saved.get("retired"))
            self.imported = saved.get("imported") is True
            active = saved.get("active")
        else:
            # Missing, damaged or out of step with the files: read the files instead.
            retired = saved.get("retired") if isinstance(saved, dict) else None
            self.retired = _summary(retired)
            self.imported = isinstance(saved, dict) and saved.get("imported") is True
            self._entries = {}
            for ident in on_disk:
                found = self.load(ident)
                if found is not None:
                    self._entries[ident] = self._entry(found, found["bytes"])
            active = saved.get("active") if isinstance(saved, dict) else None
        if not (isinstance(active, str) and active in self._entries):
            active = max(self._entries, key=lambda ident: self._entries[ident]["updated"], default=None)
        self.active = active
        with contextlib.suppress(OSError):
            self._write_index()

    def _write_index(self) -> None:
        _replace_with(self._index, json.dumps({
            "version": INDEX_VERSION, "conversations": self._entries,
            "retired": self.retired, "active": self.active,
            "imported": self.imported}).encode("utf-8"))

    def listing(self) -> dict[str, Any]:
        """What the page's list shows, newest first."""
        order = sorted(self._entries, key=lambda ident: self._entries[ident]["updated"], reverse=True)
        return {"active": self.active, "retired": dict(self.retired), "most": MAX_CONVERSATIONS,
                "conversations": [{"id": ident, **self._entries[ident]} for ident in order]}

    # -- changes ------------------------------------------------------------------------

    def create(self, model: str | None, effort: str | None) -> str:
        """A new, empty conversation, made the active one. Raises ValueError at the cap."""
        if len(self._entries) >= MAX_CONVERSATIONS:
            raise ValueError(f"There are {MAX_CONVERSATIONS} conversations, which is the most "
                             "the studio keeps. Delete one you no longer need first.")
        ident = new_conversation_id()
        now = time.time()
        record = {"title": "", "created": now, "updated": now, "model": model, "effort": effort,
                  "usage": None, "files": {}, "fingerprint": None, "style": None,
                  "messages": [], "events": []}
        if not self.save(ident, record):
            raise ValueError("The new conversation could not be written to the workspace.")
        self.set_active(ident)
        return ident

    def set_active(self, ident: str) -> None:
        """Remember which is open. Written last in a switch, so a crash before it leaves
        the old one open, intact."""
        self._path(ident)
        if ident not in self._entries:
            raise ValueError("There is no such conversation.")
        self.active = ident
        self._write_index()

    def rename(self, ident: str, title: str) -> None:
        saved = self.load(ident)
        if saved is None:
            raise ValueError("There is no such conversation.")
        saved["title"] = title
        saved.pop("bytes", None)
        if not self.save(ident, saved):
            raise ValueError("The conversation could not be renamed.")

    def delete(self, ident: str) -> None:
        """Delete one conversation's file. Its spend moves to `retired`, so the total
        of what the workspace has cost does not fall when a conversation goes."""
        path = self._path(ident)
        if ident == self.active:
            raise ValueError("Switch to another conversation before deleting this one.")
        entry = self._entries.get(ident)
        if entry is None:
            raise ValueError("There is no such conversation.")
        if plain_file(path) is not None:
            path.unlink()
        spent = entry["usage"]
        self.retired = {"cost": self.retired["cost"] + spent["cost"],
                        "requests": self.retired["requests"] + spent["requests"],
                        "rough": self.retired["rough"] or spent["rough"]}
        del self._entries[ident]
        self._write_index()


def _title_of(events: Any) -> str:
    """A title from the first thing the person said: its first line, cut short."""
    for event in events if isinstance(events, list) else []:
        if isinstance(event, dict) and event.get("type") == "user" and isinstance(event.get("text"), str):
            line = event["text"].strip().splitlines()[0] if event["text"].strip() else ""
            return line[:60]
    return ""


# -- what was on the stage --------------------------------------------------------------

OPENED = "opened.json"
_MAX_FRAME = 100_000
_MAX_OPENED_BYTES = 4096        # {version, file, frame}: a 260-character name fits many times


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
        # Read like the other records: a plain file of a sane size, never through a link,
        # so a hand-made link or a huge file in its place is ignored rather than followed.
        status = plain_file(self.path)
        if status is None or status.st_size > _MAX_OPENED_BYTES:
            return None
        try:
            saved = read_json(self.path.read_bytes().decode("utf-8"))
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
    env = {**child_environment(), "STUDIO_SHORTCUT_TARGET": windowless_python(),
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
