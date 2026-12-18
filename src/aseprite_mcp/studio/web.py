"""The page and the HTTP API behind it, on the loopback interface only.

Whoever can use this API can have the agent write files in the workspace and spend the
API key, so several things stand in front of it:

  * the socket is bound to 127.0.0.1 on a port chosen at random for each launch, held
    exclusively, and there is no option to bind it anywhere else;
  * the Host header must name exactly that address and port, which is what stops a web
    page elsewhere from reaching the port by pointing a hostname it controls at it;
  * the launch URL carries a ticket that works once. The page trades it for a session
    token that lives only in that page's memory, so the URL left behind in a browser's
    history, a terminal scrollback or a process list opens nothing;
  * every API request carries the session token in a header, compared in constant time;
  * a POST is accepted only as JSON, which a form on another site cannot send.

The page itself holds no secret, so it is served to anyone who asks on the right
address. It is sent with a Content-Security-Policy that allows exactly its own script
and style and no connection to anywhere but this server.

The API key can be given to the studio through the page. It travels one way: a route
takes it and hands it to the keychain, and no route returns it.

It is the standard library server on purpose. One person uses this at a time, and a
framework would be a new runtime dependency for a handful of routes.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import socket
import sys
import threading
import traceback
from collections import OrderedDict
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .. import __version__, config
from ..core import asefile
from ..core.errors import AsepriteMCPError
from ..core.limits import MAX_CANVAS_DIMENSION, MAX_CANVAS_PIXELS, MAX_TILE_LIST_LENGTH
from ..tools.common import resolve_path
from . import keys as key_checks
from . import launch
from .agent import EFFORTS, MODELS, Busy, Session, relative_price
from .history import OutsideChange
from .keys import KeyStore, check_shape, looks_like_key, redact
from .project import FOLDER, MAX_JSON_DEPTH, OPENED, LastOpened, TooDeep, read_json

HOST = "127.0.0.1"
_MAX_BODY = 2_000_000
# A reference image arrives as base64 inside JSON, so its request is allowed to be larger.
_MAX_IMAGE_BODY = 12_000_000
MAX_REFERENCE_BYTES = 8_000_000
MAX_REFERENCE_PIXELS = 16_777_216
_REFERENCE_EDGE_KEPT = 2048      # the copy saved to the workspace
_REFERENCE_EDGE_SHOWN = 1024     # the copy the model is shown
_STYLE_FILE = "studio-style.txt"
# What the page is told when a key is refused, by what the check found. Fixed text: the
# key is never part of what goes back.
_KEY_REFUSED = {
    key_checks.KEY_BAD: (
        "Anthropic did not accept that key. Check that you copied all of it, or make a new "
        "one in the Claude Console. It was not saved."),
    key_checks.KEY_NOT_ALLOWED: (
        "That key is not allowed to use the Claude API. Check its workspace and role in "
        "the Claude Console, or make a new key. It was not saved."),
    key_checks.KEY_NEEDS_WORKSPACE: (
        "That key is not scoped to a workspace, so every request would have to name one, "
        "and the studio does not. In the Claude Console, make a key for a single workspace "
        "and paste that. It was not saved."),
}
_KEY_UNCHECKED = {
    key_checks.KEY_UNREACHABLE: (
        "The key is saved, but the studio could not reach Anthropic to check it. If your "
        "first message fails, check the network, or replace the key."),
    key_checks.KEY_UNKNOWN: (
        "The key is saved, but Anthropic did not give a clear answer when the studio "
        "checked it. If your first message fails, replace the key."),
    # The key works; its account cannot pay. Kept, because replacing it would not help.
    key_checks.KEY_NO_CREDIT: (
        "The key is saved, but its account has no credit left for the Claude API. Add "
        "credit in the Claude Console under Plans and Billing, then send your message."),
}
_VIEWS = ("color", "value", "silhouette", "actual")
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")
MAX_EDIT_PIXELS = 20_000
# The most a selection may cover. Reading it back is one Aseprite launch per 4096
# pixels, which is where `get_pixels` caps a single read.
MAX_SELECTION_PIXELS = 65_536
_READ_AT_ONCE = 4096
MAX_NEW_EDGE = 512
_PREVIEWS_KEPT = 256


def new_token() -> str:
    return secrets.token_urlsafe(24)


def _same(offered: str, expected: str) -> bool:
    return hmac.compare_digest(offered.encode("utf-8", "replace"), expected.encode())


# -- the page ----------------------------------------------------------------------------


def page() -> bytes:
    """The whole page as one document: the markup with its style and script inlined."""
    static = resources.files(__package__).joinpath("static")
    html = static.joinpath("index.html").read_text("utf-8")
    html = html.replace("/*STUDIO_CSS*/", static.joinpath("studio.css").read_text("utf-8"))
    html = html.replace("/*STUDIO_JS*/", static.joinpath("studio.js").read_text("utf-8"))
    return html.encode("utf-8")


def _hash_of(document: str, tag: str) -> str:
    inner = re.search(rf"<{tag}>(.*?)</{tag}>", document, re.S).group(1)
    return "sha256-" + base64.b64encode(hashlib.sha256(inner.encode("utf-8")).digest()).decode()


def content_security_policy(document: bytes) -> str:
    """A policy that names the one script and the one style block by their hashes.

    Nothing the page displays can become script: it builds every node as text. This is
    the second lock on that door. If a mistake ever let markup through, the injected
    script would not match the hash and could not run, and nothing on the page can open
    a connection to anywhere but this server.
    """
    text = document.decode("utf-8")
    return "; ".join([
        "default-src 'none'",
        f"script-src '{_hash_of(text, 'script')}'",
        f"style-src '{_hash_of(text, 'style')}'",
        "img-src 'self' blob: data:",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ])


# -- reading sprites ---------------------------------------------------------------------


def _sprites() -> dict[str, Any]:
    from ..tools import inspect as inspect_tools

    listing = inspect_tools.list_sprites()
    for entry in listing["files"]:
        head = asefile.read_header(os.path.join(listing["workspace"], entry["name"]))
        if head is not None:
            entry.update(width=head.width, height=head.height, frames=head.frames)
    return listing


def _sprite(filename: str) -> dict[str, Any]:
    from ..tools import inspect as inspect_tools
    from ..tools import palette as palette_tools

    info = inspect_tools.get_sprite_info(filename)
    # Whether every cel is fully opaque, read from the file itself: the page lets the
    # flattened picture stand in for a large one-layer sprite's layer only when it is,
    # because a cel under full opacity blends its pixels into something else (issue 307).
    path = info.get("path")
    info["cels_opaque"] = bool(path) and asefile.lowest_cel_opacity(path) == 255
    info.pop("path", None)
    info.pop("filename", None)
    info["palette"] = palette_tools.get_palette(filename)["colors"][:256]
    return info


_QUERY_WHOLE = re.compile(r"-?[0-9]{1,9}")


def _query_whole(query: dict[str, list[str]], name: str, default: str, low: int,
                 high: int) -> int:
    """A whole number from the query string, or a refusal that names it.

    Checked before `int()` because what `int()` says about "abc" or "1e9" is Python's
    message, not one a person can act on, and a nine-digit bound keeps a thousand-digit
    string from being converted at all.
    """
    raw = query.get(name, [default])[0]
    if not _QUERY_WHOLE.fullmatch(raw) or not low <= int(raw) <= high:
        raise Refused(f"{name} has to be a whole number from {low} to {high}.")
    return int(raw)


def _layer_pixels(query: dict[str, list[str]]) -> dict[str, Any]:
    """One layer's own pixels inside a box, as rows of #RRGGBBAA, for the selection."""
    from ..tools import inspect as inspect_tools

    reach = MAX_CANVAS_DIMENSION
    x, y = _query_whole(query, "x", "0", -reach, reach), _query_whole(query, "y", "0", -reach, reach)
    width = _query_whole(query, "w", "0", 1, MAX_SELECTION_PIXELS)
    height = _query_whole(query, "h", "0", 1, MAX_SELECTION_PIXELS)
    if width * height > MAX_SELECTION_PIXELS:
        raise Refused(f"A selection can cover up to {MAX_SELECTION_PIXELS} pixels.")
    # Absent is the top layer; present is a layer's name or address, the empty name too
    # (#305): an empty name used to fall back to the top layer, which is another layer.
    filename, layer = query.get("file", [""])[0], query.get("layer", [None])[0]
    frame = _query_whole(query, "frame", "1", 1, 100_000)
    rows: list[list[str]] = []
    band = max(1, _READ_AT_ONCE // width)
    for top in range(y, y + height, band):
        read = inspect_tools.get_pixels(filename, x, top, width, min(band, y + height - top),
                                        frame=frame, layer=layer)
        rows.extend(read["pixels"])
    return {"rows": rows}


def _split(query: dict[str, list[str]], previews: _Previews | None = None) -> dict[str, Any]:
    """The frame split around one layer, for a floating transform (see `split.py`).

    Read-only, and checked like a write: with `expect`, a file that changed since the page
    read it is refused as stale, before the render and again after it, so pictures of a
    file the page no longer holds are never sent. "Exact" is judged against the very PNG
    `/api/preview` gives the stage at scale 1, from `previews` when one is given (the
    studio's cache, which usually has it), so a split is exact only if it equals what the
    stage shows.
    """
    from .split import layer_split

    filename = query.get("file", [""])[0]
    layer = _layer_needed({"layer": query.get("layer", [None])[0]})
    frame = _query_whole(query, "frame", "1", 1, 100_000)
    expect = _expect({"expect": query["expect"][0]} if "expect" in query else {})
    stamp = _stamp(filename)
    if stamp is None:
        raise Refused("That file is not in the workspace.")
    if expect is not None and stamp != expect:
        raise Stale(stamp)
    stage = None
    if previews is not None:
        def stage() -> bytes:
            return previews.get({"file": [filename], "frame": [str(frame)], "scale": ["1"]})
    got = layer_split(filename, layer, frame, stage=stage)
    after = _stamp(filename)
    if after != stamp:
        raise Stale(after)
    return {**got, "stamp": stamp}


class _Previews:
    """Rendered frames and tileset strips, kept until the file changes.

    A frame is one Aseprite launch, and the page asks for the same ones again and again
    (a thumbnail per file, a cell per frame, the tileset after every stamp). The file's
    size and modification time are part of the key, so an edit by anyone is seen on the
    next request.
    """

    def __init__(self) -> None:
        self._kept: OrderedDict[tuple, bytes] = OrderedDict()
        self._lock = threading.Lock()       # requests arrive on several threads

    def _kept_or(self, filename: str, detail: tuple, make: Callable[[], bytes]) -> bytes:
        path = resolve_path(filename)
        try:
            stat = path.stat()
            key = (str(path), stat.st_mtime_ns, stat.st_size, *detail)
        except OSError:
            key = None
        with self._lock:
            if key is not None and key in self._kept:
                self._kept.move_to_end(key)
                return self._kept[key]
        data = make()
        with self._lock:
            if key is not None:
                self._kept[key] = data
                while len(self._kept) > _PREVIEWS_KEPT:
                    self._kept.popitem(last=False)
        return data

    def get(self, query: dict[str, list[str]]) -> bytes:
        from ..tools import inspect as inspect_tools

        filename = query.get("file", [""])[0]
        frame = _query_whole(query, "frame", "1", 1, 100_000)
        scale = _query_whole(query, "scale", "8", 1, 32)
        views = [v for v in query.get("views", [""])[0].split(",") if v]
        unknown = [v for v in views if v not in _VIEWS]
        if unknown:
            raise ValueError(f"views has {unknown[0]!r}; choose from {', '.join(_VIEWS)}.")
        return self._kept_or(filename, ("frame", frame, scale, tuple(views)), lambda: (
            inspect_tools.render_preview(filename, frame=frame, scale=scale,
                                         views=views or None).data))

    def tileset(self, query: dict[str, list[str]]) -> bytes:
        """A tilemap layer's tiles as one strip at 1x, tile 0 first."""
        from ..tools import tilemap as tilemap_tools

        filename, layer = query.get("file", [""])[0], query.get("layer", [""])[0]
        if not filename or not layer:
            raise Refused("Say which file and which tilemap layer.")
        return self._kept_or(filename, ("tileset", layer), lambda: (
            tilemap_tools.get_tileset(filename, layer)[1].data))

    def tilemap(self, query: dict[str, list[str]]) -> bytes:
        """One cell of a tilemap layer, as JSON, for picking.

        One cell and not the map: with 1 px tiles a large canvas is millions of cells, and
        the picker wants one. A grid has at most one cell per canvas pixel, so the bound
        on `column` and `row` is the canvas's.
        """
        from ..tools import tilemap as tilemap_tools

        filename, layer = query.get("file", [""])[0], query.get("layer", [""])[0]
        if not filename or not layer:
            raise Refused("Say which file and which tilemap layer.")
        frame = _query_whole(query, "frame", "1", 1, 100_000)
        column = _query_whole(query, "column", "", 0, MAX_CANVAS_DIMENSION - 1)
        row = _query_whole(query, "row", "", 0, MAX_CANVAS_DIMENSION - 1)
        return self._kept_or(filename, ("tilecell", layer, frame, column, row), lambda: json.dumps(
            tilemap_tools.read_tilemap_cell(filename, layer, column, row, frame=frame)).encode())


def _reference(payload: dict[str, Any]) -> dict[str, Any]:
    """Check an uploaded picture, save a clean copy in the workspace, and describe it.

    The bytes are decoded and written out again as PNG, so what lands in the workspace
    and what the model is sent is a picture and nothing else: no metadata, no trailing
    data, no file that merely claims an image extension.
    """
    from PIL import Image

    name = payload.get("name") if isinstance(payload.get("name"), str) else "reference"
    data = payload.get("data")
    if not isinstance(data, str) or not data:
        raise Refused("There is no image in that.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise Refused("That image did not arrive intact.") from None
    if len(raw) > MAX_REFERENCE_BYTES:
        raise Refused(f"A reference image can be up to {MAX_REFERENCE_BYTES // 1_000_000} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as picture:
            if picture.format not in ("PNG", "JPEG", "GIF", "WEBP", "BMP"):
                raise Refused("A reference image has to be a PNG, JPEG, GIF, WebP or BMP.")
            if picture.width * picture.height > MAX_REFERENCE_PIXELS:
                raise Refused("That image is too large to use as a reference.")
            picture.seek(0)
            clean = picture.convert("RGBA")
    except Refused:
        raise
    except Exception:
        raise Refused("That file is not an image the studio can read.") from None

    clean.thumbnail((_REFERENCE_EDGE_KEPT, _REFERENCE_EDGE_KEPT))
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(name).stem).strip("_")[:40] or "reference"
    path = None
    for number in range(1, 1000):
        candidate = f"references/{stem}{'' if number == 1 else f'_{number}'}.png"
        if not resolve_path(candidate).exists():
            path = candidate
            break
    if path is None:
        raise Refused("references/ already holds a thousand images with that name.")
    target = resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    clean.save(target, "PNG")

    shown = clean.copy()
    shown.thumbnail((_REFERENCE_EDGE_SHOWN, _REFERENCE_EDGE_SHOWN))
    packed = io.BytesIO()
    shown.save(packed, "PNG")
    return {"name": Path(name).name[:80], "path": path, "width": clean.width, "height": clean.height,
            "media_type": "image/png", "data": base64.b64encode(packed.getvalue()).decode("ascii")}


def _read_style() -> str:
    try:
        return resolve_path(_STYLE_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _aseprite_status() -> dict[str, Any]:
    try:
        return {"found": True, "path": config.find_aseprite()}
    except Exception as exc:
        return {"found": False, "error": str(exc)}


# -- what a person does by hand ----------------------------------------------------------


# ---- the file's stamp (issue 303) ----------------------------------------------------------
# What the page last heard a file was, so a write made from pixels it read earlier can be
# refused when someone else (Aseprite, an MCP client) changed the file since. The basis is
# the one `_Previews` keys on: modification time in nanoseconds and size.
#
# Its limit: an outside save that leaves the size unchanged and lands within one tick of
# the file system's clock after the stamp was taken is not noticed. On NTFS and APFS a tick
# is far shorter than an Aseprite launch, but on FAT it is 2 seconds, on exFAT 10 ms, and
# some network shares round to the second, so there it can happen. The creation time and
# file id would not close it (an in-place save changes neither); only a hash of the bytes
# would, at the price of reading the whole file on every write, which is not paid here.
# The modification time can be negative (a file dated before 1970), hence the sign.
_STAMP = re.compile(r"-?[0-9]{1,24}-[0-9]{1,20}")
STALE = ("This file was changed outside the studio, so nothing was drawn. "
         "It has been read again.")


def _stamp(filename: Any) -> str | None:
    """The file's stamp, or None when it is not a file in the workspace."""
    if not isinstance(filename, str) or not filename:
        return None
    try:
        info = resolve_path(filename).stat()
    except (OSError, AsepriteMCPError, ValueError):
        return None
    return f"{info.st_mtime_ns}-{info.st_size}"


def _expect(payload: dict[str, Any]) -> str | None:
    """The stamp a write was worked out against, or None when the page sent none (another
    client, or a file the page holds no stamp for): then nothing is compared."""
    expect = payload.get("expect")
    if expect is None:
        return None
    if not isinstance(expect, str) or not _STAMP.fullmatch(expect):
        raise Refused("expect is the stamp the studio gave for the file, or left out.")
    return expect


class Stale(Exception):
    """A write whose `expect` no longer matches the file. Nothing was written."""

    def __init__(self, stamp: str | None) -> None:
        super().__init__(STALE)
        self.stamp = stamp


def _check_stamp(filename: Any, expect: str | None) -> Callable[[], None] | None:
    """What the session runs, holding its lock, before the write: the comparison and the
    write are one step for every writer that goes through the studio."""
    if expect is None or not filename:
        return None

    def check() -> None:
        now = _stamp(filename)
        if now != expect:
            raise Stale(now)

    return check


def _stamps_of(paths: list[Any]) -> dict[str, str]:
    """Stamps for the files an undo or redo put back, by workspace name ("a/b.aseprite")."""
    root = config.workspace().resolve()
    found: dict[str, str] = {}
    for path in paths:
        try:
            name = Path(path).resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        stamp = _stamp(name)
        if stamp is not None:
            found[name] = stamp
    return found


class Refused(ValueError):
    """A request the studio will not act on; the message is for the person."""


def _on_screen(view: Any) -> str:
    """One sentence for the model about what the person has open, built from checked
    fields. Nothing the page sends is passed on as it came."""
    if not isinstance(view, dict):
        return ""
    name = view.get("file")
    if not isinstance(name, str) or not name or len(name) > 260 or "\n" in name:
        return ""
    said = [f"the file {name}"]
    frame, frames = view.get("frame"), view.get("frames")
    if isinstance(frame, int) and isinstance(frames, int) and 0 < frame <= frames <= 100_000:
        said.append(f"frame {frame} of {frames}")
    layer = _layer_words(view)
    if layer:
        said.append(layer)
    box = view.get("selection")
    if (isinstance(box, list) and len(box) == 4
            and all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 16_384 for n in box)
            and box[2] > 0 and box[3] > 0):
        # A free-form selection is described by its box: the mask itself is not sent.
        shape = ("a free-form selection inside a box" if view.get("freeform") is True
                 else "a selected box")
        said.append(f"{shape} {box[2]} wide and {box[3]} tall with its top left at "
                    f"x={box[0]}, y={box[1]}")
    return ", ".join(said) + "."


def _one_line(value: Any, limit: int = 100) -> str | None:
    """A short single-line string from the page, or None."""
    if isinstance(value, str) and len(value) <= limit and "\n" not in value and "\r" not in value:
        return value
    return None


# The longest layer reference the studio passes on: the same bound for what a tool is
# given and what a note says, so no note can leave out a layer a tool was sent.
_LAYER_LIMIT = 260


def _layer_words(payload: Any, kind: str = "layer") -> str:
    """How a note the model reads names the page's layer: by its display name and its
    address, "the layer 'body' ('#2')". `layer_name` is used here and nowhere else; what a
    tool is given is `layer`, the address."""
    layer = _one_line(payload.get("layer"), _LAYER_LIMIT)
    name = _one_line(payload.get("layer_name"))
    if layer is None:
        return ""
    if name is not None and name != layer:
        return f"the {kind} {name!r} ({layer!r})"
    return f"the {kind} named {layer!r}"


def _layer_arg(payload: dict[str, Any]) -> str | None:
    """The layer a tool call goes to: absent is the top layer, and any string, the empty
    name included, is a name or an address for `find_layer` (#305)."""
    layer = payload.get("layer")
    if layer is None:
        return None
    if _one_line(layer, _LAYER_LIMIT) is None:
        raise Refused("layer has to be a layer's name or address, on one line.")
    return layer


def _layer_needed(payload: dict[str, Any]) -> str:
    """`_layer_arg` for a call that has to name its layer."""
    layer = _layer_arg(payload)
    if layer is None:
        raise Refused("layer is missing.")
    return layer


def _text(payload: dict[str, Any], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"{name} is missing.")
    return value.strip()


def _whole(payload: dict[str, Any], name: str, low: int, high: int) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused(f"{name} has to be a whole number from {low} to {high}.")
    return value


def _edit_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    filename, frame = _text(payload, "file"), _whole(payload, "frame", 1, 100_000)
    pixels = payload.get("pixels")
    if not isinstance(pixels, list) or not pixels:
        raise Refused("There is nothing to draw.")
    if len(pixels) > MAX_EDIT_PIXELS:
        raise Refused(f"That is {len(pixels)} pixels in one stroke; the limit is {MAX_EDIT_PIXELS}.")
    clean = []
    for pixel in pixels:
        if not isinstance(pixel, dict):
            raise Refused("A pixel has to be an object with x, y and color.")
        colour = pixel.get("color")
        if not isinstance(colour, str) or not _COLOUR.fullmatch(colour):
            raise Refused("A pixel's color has to be #RRGGBB or #RRGGBBAA.")
        clean.append({"x": _whole(pixel, "x", 0, 16_383), "y": _whole(pixel, "y", 0, 16_383),
                      "color": colour.lower()})
    arguments: dict[str, Any] = {"filename": filename, "pixels": clean, "frame": frame}
    layer = _layer_arg(payload)
    if layer is not None:
        arguments["layer"] = layer
    return "draw_pixels", arguments, f"I drew on {filename} by hand (frame {frame})."


# The largest index a tilemap cell can hold: the low 29 bits, the top three being flips.
_MAX_TILE_INDEX = (1 << 29) - 1


def _flag(cell: dict[str, Any], name: str) -> bool:
    value = cell.get(name, False)
    if not isinstance(value, bool):
        raise Refused(f"A cell's {name} has to be true or false.")
    return value


def _tiles_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """A stamp, a drag of stamps or an erase on a tilemap layer, as one `set_tiles`."""
    filename, layer = _text(payload, "file"), _layer_needed(payload)
    frame = _whole(payload, "frame", 1, 100_000)
    cells = payload.get("cells")
    if not isinstance(cells, list) or not cells:
        raise Refused("There are no cells to place.")
    if len(cells) > MAX_TILE_LIST_LENGTH:
        raise Refused(f"That is {len(cells)} cells at once; the limit is {MAX_TILE_LIST_LENGTH}.")
    tiles = []
    for cell in cells:
        if not isinstance(cell, dict):
            raise Refused("A cell has to be an object with column, row and index.")
        tiles.append({
            "column": _whole(cell, "column", 0, MAX_CANVAS_DIMENSION - 1),
            "row": _whole(cell, "row", 0, MAX_CANVAS_DIMENSION - 1),
            "index": _whole(cell, "index", 0, _MAX_TILE_INDEX),
            "flip_x": _flag(cell, "flip_x"), "flip_y": _flag(cell, "flip_y"),
            "flip_d": _flag(cell, "flip_d"),
        })
    arguments = {"filename": filename, "layer": layer, "tiles": tiles, "frame": frame}
    return ("set_tiles", arguments,
            f"I placed tiles by hand on {_layer_words(payload, 'tilemap layer')} of {filename} "
            f"(frame {frame}).")


def _new_tile_steps(payload: dict[str, Any]) -> tuple[Callable[[Callable], Any], str]:
    """A tile-sized box of pixels made into a new tile: `add_tile`, then its pixels.

    The page sends the box's pixels rather than where it is, because it has already read
    them to show the selection; the tool clips anything past the tile's own size.
    """
    filename, layer = _text(payload, "file"), _layer_needed(payload)
    frame = _whole(payload, "frame", 1, 100_000)
    rows = payload.get("rows")
    if (not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows)
            or len({len(r) for r in rows}) != 1 or not rows[0]):
        raise Refused("A tile has to be rows of colours, all the same length.")
    if len(rows) * len(rows[0]) > MAX_SELECTION_PIXELS:
        raise Refused(f"A tile can be up to {MAX_SELECTION_PIXELS} pixels.")
    pixels = []
    for y, row in enumerate(rows):
        for x, colour in enumerate(row):
            if not isinstance(colour, str) or not _COLOUR.fullmatch(colour):
                raise Refused("A pixel's color has to be #RRGGBB or #RRGGBBAA.")
            if not colour.lower().endswith("00") or len(colour) == 7:
                pixels.append({"x": x, "y": y, "color": colour.lower()})
    if not pixels:
        raise Refused("The selection is empty, and tile 0 is already the empty tile.")

    def steps(run: Callable[[str, dict[str, Any]], Any]) -> Any:
        added = run("add_tile", {"filename": filename, "layer": layer, "frame": frame})
        if added.is_error:
            return added
        try:
            index = json.loads(added.text)["index"]
        except (ValueError, KeyError, TypeError):
            return added
        painted = run("paint_tile_pixels", {"filename": filename, "layer": layer,
                                            "tile_index": index, "pixels": pixels,
                                            "frame": frame})
        if not painted.is_error:
            painted.text = json.dumps({"ok": True, "index": index})
        return painted

    return steps, (f"I made a new tile on {_layer_words(payload, 'tilemap layer')} of {filename} "
                   "from a selection.")


def _new_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    name = _text(payload, "name").replace("\\", "/")
    if not name.lower().endswith((".aseprite", ".ase")):
        name += ".aseprite"
    arguments = {"filename": name, "width": _whole(payload, "width", 1, MAX_NEW_EDGE),
                 "height": _whole(payload, "height", 1, MAX_NEW_EDGE)}
    return "create_sprite", arguments, f"I made a blank sprite, {name}."


def _frame_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    filename, action = _text(payload, "file"), payload.get("action")
    if action == "add":
        return "add_frame", {"filename": filename}, f"I added a blank frame to {filename}."
    frame = _whole(payload, "frame", 1, 100_000)
    if action == "duplicate":
        return ("duplicate_frame", {"filename": filename, "frame": frame},
                f"I duplicated frame {frame} of {filename}.")
    if action == "remove":
        return ("remove_frame", {"filename": filename, "frame": frame},
                f"I deleted frame {frame} of {filename}.")
    if action == "duration":
        duration = _whole(payload, "value", 10, 60_000)
        return ("set_frame_duration", {"filename": filename, "frame": frame, "duration_ms": duration},
                f"I set frame {frame} of {filename} to {duration} ms.")
    if action == "move":
        # `to` is the frame's number once it has moved, which is how move_frame counts.
        to = _whole(payload, "to", 1, 100_000)
        if to == frame:
            raise Refused(f"Frame {frame} is already at {to}.")
        return ("move_frame", {"filename": filename, "frame": frame, "to": to},
                f"I moved frame {frame} of {filename} to be frame {to}.")
    raise Refused("action is add, duplicate, remove, duration or move.")


_DIRECTIONS = ("forward", "reverse", "pingpong", "pingpong_reverse")


def _tag_name(payload: dict[str, Any], name: str, *, existing: bool = False) -> str:
    """A tag's name from the request. It goes into what the model is told, so it is one
    line and short.

    A new name is trimmed. The name of a tag that already exists is taken exactly as it
    is, spaces and all: the model may have named a tag " walk", and trimming it would
    make the request about a different tag.
    """
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"{name} is missing.")
    if not existing:
        value = value.strip()
    if len(value) > 100 or any(ord(character) < 32 for character in value):
        raise Refused(f"{name} has to be one line of up to 100 characters.")
    return value


def _tag_names(filename: str) -> list[str] | None:
    """The names of the sprite's tags, or None when they cannot be read."""
    from ..tools import inspect as inspect_tools

    try:
        return [str(tag.get("name")) for tag in inspect_tools.get_sprite_info(filename).get("tags") or []]
    except Exception:
        return None


def _refuse_a_second_tag_called(name: str, filename: str) -> None:
    """Two tags with one name cannot be told apart by rename or delete, which find a tag
    by its name. If the sprite cannot be read the tool is left to say why."""
    if name in (_tag_names(filename) or ()):
        raise Refused(f"This sprite already has a tag named {name!r}. Give this one another name.")


def _tag_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    filename, action = _text(payload, "file"), payload.get("action")
    if action == "add":
        name = _tag_name(payload, "name")
        _refuse_a_second_tag_called(name, filename)
        first, last = sorted((_whole(payload, "from", 1, 100_000), _whole(payload, "to", 1, 100_000)))
        direction = payload.get("direction", "forward")
        if direction not in _DIRECTIONS:
            raise Refused(f"direction is one of {', '.join(_DIRECTIONS)}.")
        arguments: dict[str, Any] = {"filename": filename, "name": name,
                                     "from_frame": first, "to_frame": last}
        if direction != "forward":
            arguments["direction"] = direction
        return "add_tag", arguments, f"I tagged frames {first} to {last} of {filename} as {name!r}."
    tag = _tag_name(payload, "tag", existing=True)
    if action == "rename":
        name = _tag_name(payload, "name")
        if name != tag:
            _refuse_a_second_tag_called(name, filename)
        return ("set_tag", {"filename": filename, "name": tag, "new_name": name},
                f"I renamed the tag {tag!r} to {name!r} in {filename}.")
    if action == "remove":
        return ("remove_tag", {"filename": filename, "name": tag},
                f"I deleted the tag {tag!r} from {filename}. Its frames are unchanged.")
    raise Refused("action is add, rename or remove.")


def _layer_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    filename, action = _text(payload, "file"), payload.get("action")
    if action == "add":
        name = _text(payload, "name")
        return "add_layer", {"filename": filename, "name": name}, f"I added a layer, {name}, to {filename}."
    layer = _layer_needed(payload)
    target = {"filename": filename, "layer": layer}
    # The note names the layer as the person sees it, with its address (#305).
    which = _layer_words(payload)
    if action == "remove":
        return "remove_layer", target, f"I deleted {which} from {filename}."
    if action == "duplicate":
        return "duplicate_layer", target, f"I duplicated {which} in {filename}."
    if action == "rename":
        name = _text(payload, "name")
        return ("rename_layer", {**target, "new_name": name},
                f"I renamed {which} to {name} in {filename}.")
    if action == "clear":
        frame = _whole(payload, "frame", 1, 100_000)
        return ("clear_layer", {**target, "frame": frame},
                f"I cleared {which} on frame {frame} of {filename}.")
    if action == "visible":
        if not isinstance(payload.get("value"), bool):
            raise Refused("value is true or false.")
        shown = "showed" if payload["value"] else "hid"
        return ("set_layer_properties", {**target, "visible": payload["value"]},
                f"I {shown} {which} in {filename}.")
    if action == "opacity":
        return ("set_layer_properties", {**target, "opacity": _whole(payload, "value", 0, 255)},
                f"I changed the opacity of {which} in {filename}.")
    if action == "move":
        return ("move_layer", {**target, "to_index": _whole(payload, "value", 1, 10_000)},
                f"I reordered the layers of {filename}.")
    raise Refused("action is add, remove, duplicate, rename, clear, visible, opacity or move.")


def _colour(payload: dict[str, Any], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not _COLOUR.fullmatch(value):
        raise Refused(f"{name} has to be #RRGGBB or #RRGGBBAA.")
    return value.lower()


def _colour_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    # Adding a colour to the palette is /api/palette's, so there is one way to do it.
    filename, action = _text(payload, "file"), payload.get("action")
    if action == "replace":
        old, new = _colour(payload, "from"), _colour(payload, "to")
        arguments: dict[str, Any] = {"filename": filename, "from_color": old, "to_color": new,
                                     "frame": _whole(payload, "frame", 1, 100_000)}
        layer = _layer_arg(payload)
        if layer is not None:
            arguments["layer"] = layer
        return "replace_color", arguments, f"I replaced {old} with {new} in {filename}."
    raise Refused("action is replace. Palette changes go to /api/palette.")


_PALETTE_ORDERS = ("luminance", "hue", "saturation", "value")
_MAX_PALETTE = 256


def _palette_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    filename, action = _text(payload, "file"), payload.get("action")
    if action == "add":
        colour = _colour(payload, "color")
        return ("add_palette_color", {"filename": filename, "color": colour},
                f"I added {colour} to the palette of {filename}.")
    if action == "set":
        index, colour = _whole(payload, "index", 0, _MAX_PALETTE - 1), _colour(payload, "color")
        size = _palette_size(filename)
        if size is not None and index >= size:
            # The tool would grow the palette to reach it, padding with black.
            raise Refused(f"The palette has {size} entries, so there is no entry {index} to change.")
        return ("set_palette_color", {"filename": filename, "index": index, "color": colour},
                f"I changed palette entry {index} of {filename} to {colour}.")
    if action == "remove":
        return _palette_removal(filename, payload)
    if action == "sort":
        order = payload.get("by")
        if order not in _PALETTE_ORDERS:
            raise Refused(f"by is one of {', '.join(_PALETTE_ORDERS)}.")
        return ("sort_palette", {"filename": filename, "by": order},
                f"I sorted the palette of {filename} by {order}.")
    if action == "reduce":
        most = _whole(payload, "value", 2, _MAX_PALETTE)
        return ("quantize_palette", {"filename": filename, "max_colors": most},
                f"I replaced the palette of {filename} with at most {most} colours taken from its art.")
    raise Refused("action is add, set, remove, sort or reduce.")


def _palette_size(filename: str) -> int | None:
    """How many entries the sprite's palette has, or None when it cannot be read."""
    from ..tools import inspect as inspect_tools

    try:
        return int(inspect_tools.get_sprite_info(filename)["paletteSize"])
    except Exception:
        return None


def _palette_removal(filename: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Taking one entry out is writing the palette back without it, which no tool does
    in one step, so the route reads the palette first.

    The page names the colour it showed at that index, and nothing is written unless
    the palette still holds it there: Claude may have changed the palette since the page
    drew it, and taking out whatever had moved into that place would be a silent loss.
    """
    index, shown = _whole(payload, "index", 0, _MAX_PALETTE - 1), _colour(payload, "color")
    try:
        info = _sprite(filename)
    except AsepriteMCPError as exc:
        # The same refusal the tool would give, for a file that is not there or not a sprite.
        raise Refused(redact(str(exc))) from None
    if info.get("colorMode") == "indexed":
        # set_palette leaves every pixel's index alone, so each entry after this one
        # would show its neighbour's colour and the last would point past the end.
        raise Refused("This sprite is indexed: its pixels are palette positions, so taking an "
                      "entry out would recolour everything drawn with the entries after it. "
                      "Change the entry's colour instead.")
    colours = [str(colour).lower() for colour in info.get("palette") or []]
    if int(info.get("paletteSize") or 0) > len(colours):
        # Only the first entries are read. Writing those back without one would also
        # throw away every entry past them.
        raise Refused(f"This palette has {info['paletteSize']} entries, more than the "
                      f"{len(colours)} the studio reads, so it cannot take one out without "
                      "losing the rest. Remove it in Aseprite.")
    if index >= len(colours):
        raise Refused(f"The palette has {len(colours)} entries, so there is no entry {index}.")
    if colours[index] != (shown if len(shown) == 9 else shown + "ff"):
        raise Refused(f"Palette entry {index} is not {shown} any more: the palette has changed "
                      "since it was shown. Nothing was removed; look at it again.")
    if len(colours) == 1:
        raise Refused("A palette keeps at least one colour.")
    rest = colours[:index] + colours[index + 1:]
    return ("set_palette", {"filename": filename, "colors": rest},
            f"I removed palette entry {index} ({shown}) from the palette of {filename}.")


_FLIPS = ("horizontal", "vertical")
_TURNS = {90: "90 degrees clockwise", 180: "180 degrees", 270: "90 degrees counter-clockwise"}
# Where the old canvas sits in a resized one, as Aseprite's Canvas Size names the nine
# places: (left, centre or right) and (top, middle or bottom), in halves of the change.
_ANCHORS = {
    "top_left": (0, 0), "top": (1, 0), "top_right": (2, 0),
    "left": (0, 1), "center": (1, 1), "right": (2, 1),
    "bottom_left": (0, 2), "bottom": (1, 2), "bottom_right": (2, 2),
}


def _canvas_size(filename: str) -> tuple[int, int] | None:
    """The sprite's canvas from its file header, without an Aseprite launch, or None when
    it cannot be read. None leaves the tool to say what is wrong with the file."""
    try:
        head = asefile.read_header(resolve_path(filename))
    except Exception:
        return None
    return (head.width, head.height) if head is not None else None


def _check_canvas(width: int, height: int, what: str) -> None:
    """The caps every tool that makes a canvas applies, said before Aseprite starts."""
    if width > MAX_CANVAS_DIMENSION or height > MAX_CANVAS_DIMENSION:
        raise Refused(f"{what} would be {width} x {height}; a side can be up to "
                      f"{MAX_CANVAS_DIMENSION} pixels.")
    if width * height > MAX_CANVAS_PIXELS:
        raise Refused(f"{what} would be {width} x {height}, over the {MAX_CANVAS_PIXELS:,} pixels a "
                      "canvas can hold.")


def _transform_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """A change to the whole sprite: every frame, every layer. One tool call each."""
    filename, action = _text(payload, "file"), payload.get("action")
    target: dict[str, Any] = {"filename": filename}
    if action == "flip":
        direction = payload.get("direction")
        if not isinstance(direction, str) or direction not in _FLIPS:
            raise Refused("direction is horizontal or vertical.")
        return "flip_sprite", {**target, "direction": direction}, f"I flipped {filename} {direction}ly."
    if action == "rotate":
        angle = payload.get("angle")
        if isinstance(angle, bool) or not isinstance(angle, int) or angle not in _TURNS:
            raise Refused("angle is 90, 180 or 270, clockwise.")
        return "rotate_sprite", {**target, "angle": angle}, f"I rotated {filename} {_TURNS[angle]}."
    if action == "trim":
        return "trim_sprite", target, f"I trimmed the empty border off {filename}."
    size = _canvas_size(filename)
    if action == "scale":
        factor = _whole(payload, "factor", 2, MAX_CANVAS_DIMENSION)
        if size is not None:
            _check_canvas(size[0] * factor, size[1] * factor, "Scaled, the sprite")
        return ("scale_sprite", {**target, "factor": factor, "method": "nearest"},
                f"I scaled {filename} up {factor} times, nearest neighbour.")
    if action == "resize":
        width = _whole(payload, "width", 1, MAX_CANVAS_DIMENSION)
        height = _whole(payload, "height", 1, MAX_CANVAS_DIMENSION)
        _check_canvas(width, height, "The canvas")
        anchor = payload.get("anchor", "top_left")
        if not isinstance(anchor, str) or anchor not in _ANCHORS:
            raise Refused(f"anchor is one of {', '.join(_ANCHORS)}.")
        note = (f"I resized the canvas of {filename} to {width} x {height}, keeping the art at "
                f"the {anchor.replace('_', ' ')}. The art was not scaled.")
        if anchor in ("top_left", "center"):
            return "resize_canvas", {**target, "width": width, "height": height, "anchor": anchor}, note
        # The other seven places are the same crop with the art offset; resize_canvas
        # knows only these two, and crop_sprite grows a canvas as readily as it shrinks it.
        if size is None:
            raise Refused(f"The size of {filename} could not be read, so the art cannot be placed.")
        across, down = _ANCHORS[anchor]
        x = -((width - size[0]) * across // 2)
        y = -((height - size[1]) * down // 2)
        return "crop_sprite", {**target, "x": x, "y": y, "width": width, "height": height}, note
    if action == "crop":
        x = _whole(payload, "x", 0, MAX_CANVAS_DIMENSION - 1)
        y = _whole(payload, "y", 0, MAX_CANVAS_DIMENSION - 1)
        width = _whole(payload, "width", 1, MAX_CANVAS_DIMENSION)
        height = _whole(payload, "height", 1, MAX_CANVAS_DIMENSION)
        if size is not None and (x + width > size[0] or y + height > size[1]):
            # A crop past the edge grows the canvas, which is a resize and not this.
            raise Refused(f"That box runs past the {size[0]} x {size[1]} canvas. Select inside it.")
        return ("crop_sprite", {**target, "x": x, "y": y, "width": width, "height": height},
                f"I cropped {filename} to the {width} x {height} box at x={x}, y={y}.")
    raise Refused("action is flip, rotate, scale, resize, crop or trim.")


def _free_name(stem: str, suffix: str) -> str:
    """A name under exports/ that is not taken, so an export never replaces a file."""
    for number in range(1, 1000):
        name = f"exports/{stem}{'' if number == 1 else f'_{number}'}{suffix}"
        if not resolve_path(name).exists():
            return name
    raise Refused("exports/ already holds a thousand files with that name.")


def _export_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    filename, kind = _text(payload, "file"), payload.get("kind")
    stem = Path(filename).stem
    scale = _whole(payload, "scale", 1, 16) if "scale" in payload else 1
    extra = {"scale": scale} if scale != 1 else {}
    size = f"_{scale}x" if scale != 1 else ""
    if kind == "png":
        frame = _whole(payload, "frame", 1, 100_000)
        output = _free_name(f"{stem}_frame{frame}{size}", ".png")
        return "export_png", {"filename": filename, "output": output, "frame": frame, **extra}, ""
    if kind == "gif":
        return "export_gif", {"filename": filename, "output": _free_name(stem + size, ".gif"), **extra}, ""
    if kind == "sheet":
        output = _free_name(f"{stem}_sheet{size}", ".png")
        return "export_spritesheet", {"filename": filename, "output": output, **extra}, ""
    raise Refused("kind is png, gif or sheet.")


# -- whether the key in use works ----------------------------------------------------------

KEY_CHECKING = "checking"
KEY_NONE = "none"                 # no key at all
KEY_MALFORMED = "malformed"       # a key in the environment that is not shaped like one
KEY_NOT_CHECKED = "not_checked"   # only ANTHROPIC_AUTH_TOKEN, which the SDK sends its own way


class _KeyChecks:
    """What is known about the key in use: checked once per key per run, never waited for.

    A key typed into the page is checked before it is saved, and that answer is kept. A
    key the studio finds instead (in the environment, or in the keychain from an earlier
    run) is checked the first time the page asks for the state, on a thread of its own,
    so start-up and the request that asked do not wait on the network; until the answer
    comes the state says "checking", and offline it says the check could not be made,
    which leaves the studio as usable as before.

    Keys are told apart by a mark held in memory only: scrypt of the key (n=2**12, r=8,
    p=1), salted with a random secret made for this object, so a mark means nothing outside
    this process and is deliberately slow to test guesses against. The key itself is not
    kept here, and nothing about it is logged. scrypt is in `hashlib` on every supported
    Python: 3.10 and later require OpenSSL 1.1.1 or newer (PEP 644), which has it.

    A mark costs about 40 ms, and the page asks for the state on every poll, so the last
    mark is remembered beside `hash(key)`, the 64-bit number Python itself computes for a
    string and keeps on the string object (randomised per process). That is no copy of the
    key: it cannot be turned back into it, it is never logged or stored, and the string it
    came from is already holding it. A different key with the same number (one chance in
    2**64) would only be shown the earlier key's answer, never be sent anywhere.
    """

    def __init__(self, check: Any) -> None:
        self._check = check
        self._secret = secrets.token_bytes(32)
        self._found: dict[str, str] = {}
        self._last: tuple[int, str] | None = None
        self._lock = threading.Lock()

    def _mark(self, key: str) -> str:
        quick = hash(key)
        with self._lock:
            last = self._last
        if last is not None and last[0] == quick:
            return last[1]
        mark = hashlib.scrypt(key.encode("utf-8"), salt=self._secret, n=2**12, r=8, p=1,
                              dklen=32).hex()
        with self._lock:
            self._last = (quick, mark)
        return mark

    def record(self, key: str, found: str) -> None:
        mark = self._mark(key)          # outside the lock: `_mark` takes it itself
        with self._lock:
            self._found[mark] = found

    def status(self, keys: KeyStore) -> str:
        try:
            key = keys.for_client()
        except ValueError:
            return KEY_MALFORMED
        if key is None:
            return KEY_NOT_CHECKED if keys.source() else KEY_NONE
        mark = self._mark(key)
        with self._lock:
            if mark in self._found:
                return self._found[mark]
            self._found[mark] = KEY_CHECKING
        threading.Thread(target=self._run, args=(key, mark), daemon=True,
                         name="studio-key-check").start()
        return KEY_CHECKING

    def _run(self, key: str, mark: str) -> None:
        try:
            found = self._check(key)
        except Exception:
            # check_key answers rather than raises; a stand-in that raised says nothing
            # either way, and its text is not repeated anywhere.
            found = key_checks.KEY_UNKNOWN
        with self._lock:
            self._found[mark] = found


# -- the server --------------------------------------------------------------------------


class _Server(ThreadingHTTPServer):
    # The default lets a second socket bind a port that is already in use on Windows,
    # which is how another program would put itself in front of this one.
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


def make_server(session: Session, *, port: int = 0, ticket: str | None = None,
                keys: KeyStore | None = None, opened: LastOpened | None = None,
                check_key: Any = None):
    """A server for `session` on a free loopback port (`port` is for the tests).

    `check_key` asks Anthropic whether a key works before it is stored; the tests give
    it a stand-in so that nothing they do reaches the network.
    """
    keys = keys or KeyStore()
    check_key = check_key or key_checks.check_key
    key_checks_run = _KeyChecks(check_key)
    opened = opened or LastOpened(config.workspace() / FOLDER / OPENED)
    previews = _Previews()
    # A style file somebody made too long by hand is ignored, not fatal.
    with contextlib.suppress(ValueError):
        session.set_style(_read_style())
    document = page()
    policy = content_security_policy(document)
    # The ticket opens one page once; the session token is what that page then uses.
    gate = {"ticket": ticket or new_token(), "token": None}

    class Handler(BaseHTTPRequestHandler):
        server_version = "AsepriteStudio"
        # An idle connection is dropped, so holding sockets open cannot use up threads.
        timeout = 30

        def log_message(self, *_args: Any) -> None:
            return

        # -- gates -------------------------------------------------------------------

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") == f"{HOST}:{self.server.server_address[1]}"

        def _signed_in(self, query: dict[str, list[str]]) -> bool:
            token = gate["token"]
            if token is None:
                return False
            # The query form exists for images, which cannot send a header.
            offered = self.headers.get("X-Studio-Token") or query.get("s", [""])[0]
            return _same(offered, token)

        def _refuse(self, status: int, message: str) -> None:
            self._json(status, {"error": message})

        # -- replies -----------------------------------------------------------------

        def _send(self, status: int, body: bytes, content_type: str, **headers: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

        def _state(self) -> dict[str, Any]:
            return {
                "version": __version__,
                # What is running, for the page and for a bug report: the packaged app or
                # an install of the package.
                "packaged": launch.packaged(),
                "model": session.model,
                "effort": session.effort,
                "models": list(MODELS),
                # Each model's price against the default, for the picker's labels.
                "model_prices": {name: relative_price(name) for name in MODELS},
                "efforts": list(EFFORTS),
                "spend_cap": session.spend_cap,
                "review_passes": session.review_passes,
                "last_review_cost": session.last_review_cost,
                # The page waits a bound longer than this before a call counts as failed.
                "aseprite_timeout": config.timeout(),
                "attached": session.attached,
                "style": session.style,
                "workspace": str(config.workspace()),
                # Where the key is and whether it works, never the key. A session with a
                # stand-in client (the demo) has no use for a key, so none is checked.
                "key": {"source": keys.source(), "can_store": keys.can_store(),
                        "check": key_checks_run.status(keys) if session.needs_key else KEY_NOT_CHECKED},
                # Whether a message would fail for want of a key. Not the same as "no key
                # is known": a session with a stand-in client needs none.
                "needs_key": session.needs_key and not keys.source(),
                "aseprite": _aseprite_status(),
                "busy": session.busy,
                "can_undo": session.checkpoints.can_undo(),
                "can_redo": session.checkpoints.can_redo(),
                # Whose step each button would take back or put back, and whether the
                # history outlasts the studio (and if not, why not).
                "undo_next": session.checkpoints.next_undo(),
                "redo_next": session.checkpoints.next_redo(),
                "undo_kept": session.checkpoints.durable,
                "undo_note": session.history_note,
                "conversation": {"id": session.conversation_id, "title": session.title,
                                 "usage": session.conversation_usage.as_event(),
                                 "note": session.conversation_note},
                # What to put back on the stage at start, if it is still there.
                "last_open": opened.load(),
                "usage": session.usage.as_event(),
            }

        # -- GET ---------------------------------------------------------------------

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if not self._host_ok():
                self._refuse(403, "This studio answers only on its own loopback address.")
                return
            if url.path == "/":
                self._send(200, document, "text/html; charset=utf-8",
                           Content_Security_Policy=policy)
                return
            if url.path == "/favicon.ico":
                # Browsers ask for one unprompted; there is none, and that is not an error.
                self._send(204, b"", "image/x-icon")
                return
            if not self._signed_in(query):
                self._refuse(403, "This page is not signed in to the studio. Start the studio "
                                  "again to get a fresh window.")
                return
            try:
                if url.path == "/api/state":
                    self._json(200, self._state())
                elif url.path == "/api/sprites":
                    self._json(200, _sprites())
                elif url.path == "/api/sprite":
                    wanted = query.get("file", [""])[0]
                    # Taken before the read: if the file changes during it, the stamp is
                    # the older one and the next write is refused rather than passed.
                    stamp = _stamp(wanted)
                    self._json(200, {**_sprite(wanted), "stamp": stamp})
                elif url.path == "/api/stamp":
                    wanted = query.get("file", [""])[0]
                    # `_stamp` resolves through the workspace's rules (.studio closed, no
                    # path outside it) and says None for anything they refuse.
                    stamp = _stamp(wanted)
                    if stamp is None:
                        raise Refused("That file is not in the workspace.")
                    self._json(200, {"file": wanted, "stamp": stamp})
                elif url.path == "/api/transcript":
                    self._json(200, {"events": session.events})
                elif url.path == "/api/conversations":
                    self._json(200, session.conversations() or {"conversations": None})
                elif url.path == "/api/preview":
                    self._send(200, previews.get(query), "image/png")
                elif url.path == "/api/pixels":
                    stamp = _stamp(query.get("file", [""])[0])
                    # Blank values kept, so `layer=` reaches a layer with an empty name.
                    blank = parse_qs(url.query, keep_blank_values=True)
                    self._json(200, {**_layer_pixels(blank), "stamp": stamp})
                elif url.path == "/api/split":
                    # Blank values kept, as for /api/pixels: an empty name is a layer.
                    self._json(200, _split(parse_qs(url.query, keep_blank_values=True), previews))
                elif url.path == "/api/tileset":
                    self._send(200, previews.tileset(query), "image/png")
                elif url.path == "/api/tilemap":
                    self._send(200, previews.tilemap(query), "application/json")
                else:
                    self._refuse(404, "No such route.")
            except Stale as exc:
                self._json(409, {"error": str(exc), "stale": True, "stamp": exc.stamp})
            except Exception as exc:
                self._refuse(400, redact(str(exc)))

        # -- POST --------------------------------------------------------------------

        def _body(self, limit: int = _MAX_BODY) -> dict[str, Any] | None:
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                self._refuse(415, "Send JSON.")
                return None
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= limit:
                self._refuse(413 if length > limit else 400, "That request is not a size the "
                                                             "studio accepts.")
                return None
            try:
                payload = read_json(self.rfile.read(length) or b"{}")
            except TooDeep:
                self._refuse(400, f"That is not JSON the studio accepts: it nests more than "
                                  f"{MAX_JSON_DEPTH} levels deep.")
                return None
            except ValueError:
                self._refuse(400, "That is not JSON.")
                return None
            if not isinstance(payload, dict):
                self._refuse(400, "Send a JSON object.")
                return None
            return payload

        def do_POST(self) -> None:
            url = urlsplit(self.path)
            if not self._host_ok():
                self._refuse(403, "This studio answers only on its own loopback address.")
                return
            payload = self._body(_MAX_IMAGE_BODY if url.path == "/api/reference" else _MAX_BODY)
            if payload is None:
                return
            if url.path == "/api/session":
                self._sign_in(payload)
                return
            if not self._signed_in({}):
                self._refuse(403, "This page is not signed in to the studio.")
                return
            try:
                self._route(url.path, payload)
            except Busy:
                self._refuse(409, "The studio is busy with another change. Try again in a moment.")
            except Stale as exc:
                # Nothing was written. The page reads the file again.
                self._json(409, {"error": str(exc), "stale": True, "stamp": exc.stamp})
            except Refused as exc:
                self._refuse(400, str(exc))
            except Exception as exc:
                # Whatever went wrong, the page gets an answer and not a dropped
                # connection, and the answer is fixed text: an error raised deep in a
                # library is not something to forward.
                traceback.print_exc(file=sys.stderr)
                # If the reply had already started, nothing more can be sent.
                with contextlib.suppress(OSError):
                    self._refuse(500, f"That did not work ({type(exc).__name__}). The details "
                                      "are in the studio's log.")

        def _sign_in(self, payload: dict[str, Any]) -> None:
            offered = payload.get("ticket")
            if gate["ticket"] is None or not isinstance(offered, str) or not _same(offered, gate["ticket"]):
                self._refuse(403, "This link has already been used, or is not this studio's. "
                                  "Start the studio again to get a fresh one.")
                return
            gate["ticket"] = None
            gate["token"] = new_token()
            self._json(200, {"token": gate["token"]})

        def _route(self, path: str, payload: dict[str, Any]) -> None:
            if path == "/api/chat":
                self._chat(payload)
            elif path == "/api/stop":
                session.stop()
                self._json(200, {"ok": True})
            elif path in ("/api/undo", "/api/redo"):
                force = payload.get("force", False)
                if not isinstance(force, bool):
                    raise Refused("force is true or false.")
                taken: dict[str, Any] = {}

                def stamps(moved: dict[str, list[str]]) -> None:
                    # Inside the session's lock: no other write can land between the
                    # files being put back and their stamps being taken.
                    taken["stamps"] = _stamps_of(moved.get("restored", []))

                try:
                    moved = (session.undo(force, after=stamps) if path == "/api/undo"
                             else session.redo(force, after=stamps))
                except OutsideChange as exc:
                    # Nothing was touched. The page asks, and sends it again with force.
                    self._json(409, {"error": str(exc), "outside": True, "files": exc.names})
                    return
                # Each file put back has a new stamp, which the page needs or its next
                # stroke on that file would be refused as changed outside the studio.
                self._json(200, {**moved, "stamps": taken.get("stamps", {})})
            elif path.startswith("/api/conversation/"):
                self._conversation(path.rsplit("/", 1)[1], payload)
            elif path == "/api/opened":
                file, frame = payload.get("file"), payload.get("frame")
                if not opened.can_reopen(file, frame):
                    raise Refused("That is not a file and frame in the workspace, so it was not remembered.")
                # A save that failed is already in the log, and costs only where the
                # stage opens next time: not worth interrupting the person over.
                self._json(200, {"ok": opened.save(file, frame)})
            elif path == "/api/reset":
                try:
                    session.reset()
                except ValueError as exc:
                    raise Refused(str(exc)) from None
                self._json(200, {"ok": True})
            elif path == "/api/settings":
                self._settings(payload)
            elif path == "/api/reference":
                picture = _reference(payload)
                try:
                    session.attach(picture)
                except ValueError as exc:
                    raise Refused(str(exc)) from None
                self._json(200, {"attached": session.attached})
            elif path == "/api/reference/remove":
                session.detach(_text(payload, "path"))
                self._json(200, {"attached": session.attached})
            elif path == "/api/style":
                text = payload.get("text")
                if not isinstance(text, str):
                    raise Refused("text is missing.")
                try:
                    session.set_style(text)
                except ValueError as exc:
                    raise Refused(str(exc)) from None
                resolve_path(_STYLE_FILE).write_text(session.style, encoding="utf-8")
                self._json(200, {"style": session.style})
            elif path == "/api/key":
                self._key(payload)
            elif path == "/api/key/forget":
                session.forget_client()
                keys.forget()
                self._json(200, {"source": keys.source()})
            elif path == "/api/edit":
                self._manual(*_edit_call(payload), expect=_expect(payload))
            elif path == "/api/tiles":
                self._manual(*_tiles_call(payload), expect=_expect(payload))
            elif path == "/api/tile/new":
                steps, note = _new_tile_steps(payload)
                check = _check_stamp(payload.get("file"), _expect(payload))
                taken = self._stamp_taker(payload.get("file"))
                outcome = session.manual_steps(steps, note, label="You: new tile", check=check,
                                               after=taken)
                self._answer(outcome, payload.get("file"), taken.stamp)
            elif path == "/api/sprite/new":
                self._manual(*_new_call(payload), expect=_expect(payload))
            elif path == "/api/frame":
                self._manual(*_frame_call(payload), expect=_expect(payload))
            elif path == "/api/layer":
                self._manual(*_layer_call(payload), expect=_expect(payload))
            elif path == "/api/tag":
                self._manual(*_tag_call(payload), expect=_expect(payload))
            elif path == "/api/colour":
                self._manual(*_colour_call(payload), expect=_expect(payload))
            elif path == "/api/palette":
                if payload.get("action") == "remove" and session.busy:
                    # Said before the palette is read, which is an Aseprite launch.
                    raise Busy("a turn is running")
                self._manual(*_palette_call(payload), expect=_expect(payload))
            elif path == "/api/transform":
                self._manual(*_transform_call(payload), expect=_expect(payload))
            elif path == "/api/export":
                self._manual(*_export_call(payload), expect=_expect(payload))
            elif path == "/api/assess":
                arguments = {"filename": _text(payload, "file"),
                             "frame": _whole(payload, "frame", 1, 100_000)}
                self._manual("assess_sprite", arguments, "", expect=_expect(payload))
            else:
                self._refuse(404, "No such route.")

        def _conversation(self, action: str, payload: dict[str, Any]) -> None:
            """Switch, start, rename or delete a conversation. Ids are checked by the
            session against the studio's own pattern before any path is built."""
            try:
                if action == "open":
                    self._json(200, session.open_conversation(payload.get("id")))
                    return
                if action == "new":
                    session.reset()
                elif action == "rename":
                    session.rename_conversation(payload.get("id"), payload.get("title"))
                elif action == "delete":
                    session.delete_conversation(payload.get("id"))
                else:
                    self._refuse(404, "No such route.")
                    return
            except ValueError as exc:
                raise Refused(str(exc)) from None
            self._json(200, session.conversations() or {"conversations": None})

        def _manual(self, tool: str, arguments: dict[str, Any], note: str,
                    expect: str | None = None) -> None:
            sprite = arguments.get("filename")
            taken = self._stamp_taker(sprite)
            outcome = session.manual(tool, arguments, note, check=_check_stamp(sprite, expect),
                                     after=taken)
            self._answer(outcome, arguments.get("output") or sprite, taken.stamp)

        @staticmethod
        def _stamp_taker(sprite: Any) -> Any:
            """What the session runs, still holding its lock, once the call is done: the
            sprite's stamp then, so no other write can slip in between the call and it.
            It is the sprite's (an export's sprite, not the file it wrote)."""
            def take() -> None:
                take.stamp = _stamp(sprite)  # type: ignore[attr-defined]
            take.stamp = None  # type: ignore[attr-defined]
            return take

        def _answer(self, outcome: Any, file: Any, stamp: str | None) -> None:
            """A failed call carries the stamp too: one that failed part way (a new tile
            added and its pixels refused) still changed the file."""
            if outcome.is_error:
                self._json(400, {"error": redact(outcome.text), "stamp": stamp})
                return
            self._json(200, {"text": outcome.text, "file": file, "stamp": stamp})

        def _settings(self, payload: dict[str, Any]) -> None:
            try:
                session.configure(model=payload.get("model"), effort=payload.get("effort"),
                                  spend_cap=payload.get("spend_cap"),
                                  review_passes=payload.get("review_passes"))
            except ValueError as exc:
                raise Refused(str(exc)) from None
            self._json(200, {"ok": True})

        def _key(self, payload: dict[str, Any]) -> None:
            # Checked first, so a key is never stored while a turn is using the old one.
            session.forget_client()
            try:
                key = check_shape(payload.get("key"))
            except ValueError as exc:
                self._refuse(400, str(exc))
                return
            if not keys.can_store():
                # Said before the key goes anywhere: there is no point checking a key
                # that cannot be kept.
                self._refuse(400, key_checks.NO_KEYCHAIN)
                return
            found = check_key(key)
            if found in _KEY_REFUSED:
                self._refuse(400, _KEY_REFUSED[found])
                return
            try:
                keys.save(key)
            except ValueError as exc:
                self._refuse(400, str(exc))
                return
            except Exception as exc:
                # Whatever the keychain raised, the reply is fixed text: nothing that
                # might quote what it was given goes back to the page.
                self._refuse(500, f"The keychain refused the key ({type(exc).__name__}). "
                                  "It was not saved.")
                return
            key_checks_run.record(key, found)
            # Offline, or an answer that settles nothing: the key may well be fine, so it
            # is kept, and the page says it was not checked.
            reply: dict[str, Any] = {"source": keys.source(), "checked": found == key_checks.KEY_OK}
            if found in _KEY_UNCHECKED:
                reply["note"] = _KEY_UNCHECKED[found]
            self._json(200, reply)

        def _chat(self, payload: dict[str, Any]) -> None:
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                raise Refused("Say something first.")
            if looks_like_key(text):
                raise Refused("That looks like an API key, so it was not sent. Keys go in the "
                              "key box, never in the conversation.")
            if session.busy:
                raise Busy("a turn is running")
            # No Content-Length: the events are written as they happen and the reply
            # ends when the connection closes, which HTTP/1.0 framing allows.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            def write(event: dict[str, Any]) -> None:
                self.wfile.write(b"data: " + json.dumps(event).encode("utf-8") + b"\n\n")
                self.wfile.flush()

            try:
                session.run_turn(text.strip(), write, _on_screen(payload.get("view")))
            except Busy:
                # Lost a race with another request between the check above and the lock.
                write({"type": "error", "text": "A turn is already running."})
                write({"type": "done", "reason": "error"})

    server = _Server((HOST, port), Handler)
    server.studio_ticket = gate["ticket"]  # type: ignore[attr-defined]
    server.studio_gate = gate  # type: ignore[attr-defined]
    return server


def url_for(server: Any) -> str:
    return f"http://{HOST}:{server.server_address[1]}/?t={server.studio_ticket}"
