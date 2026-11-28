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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .. import __version__, config
from ..core import asefile
from ..tools.common import resolve_path
from . import keys as key_checks
from .agent import EFFORTS, MODELS, Busy, Session
from .keys import KeyStore, check_shape, looks_like_key, redact
from .project import FOLDER, OPENED, LastOpened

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
    info.pop("path", None)
    info.pop("filename", None)
    info["palette"] = palette_tools.get_palette(filename)["colors"][:256]
    return info


def _layer_pixels(query: dict[str, list[str]]) -> dict[str, Any]:
    """One layer's own pixels inside a box, as rows of #RRGGBBAA, for the selection."""
    from ..tools import inspect as inspect_tools

    def number(name: str) -> int:
        return int(query.get(name, ["0"])[0])

    x, y, width, height = number("x"), number("y"), number("w"), number("h")
    if width < 1 or height < 1 or width * height > MAX_SELECTION_PIXELS:
        raise ValueError(f"A selection can cover up to {MAX_SELECTION_PIXELS} pixels.")
    filename, layer = query.get("file", [""])[0], query.get("layer", [""])[0] or None
    frame = int(query.get("frame", ["1"])[0])
    rows: list[list[str]] = []
    band = max(1, _READ_AT_ONCE // width)
    for top in range(y, y + height, band):
        read = inspect_tools.get_pixels(filename, x, top, width, min(band, y + height - top),
                                        frame=frame, layer=layer)
        rows.extend(read["pixels"])
    return {"rows": rows}


class _Previews:
    """Rendered frames, kept until the file changes.

    A frame is one Aseprite launch, and the page asks for the same ones again and again
    (a thumbnail per file, a cell per frame). The file's size and modification time are
    part of the key, so an edit by anyone is seen on the next request.
    """

    def __init__(self) -> None:
        self._kept: OrderedDict[tuple, bytes] = OrderedDict()
        self._lock = threading.Lock()       # requests arrive on several threads

    def get(self, query: dict[str, list[str]]) -> bytes:
        from ..tools import inspect as inspect_tools

        filename = query.get("file", [""])[0]
        frame = int(query.get("frame", ["1"])[0])
        scale = int(query.get("scale", ["8"])[0])
        views = [v for v in query.get("views", [""])[0].split(",") if v]
        unknown = [v for v in views if v not in _VIEWS]
        if unknown:
            raise ValueError(f"views has {unknown[0]!r}; choose from {', '.join(_VIEWS)}.")
        path = resolve_path(filename)
        try:
            stat = path.stat()
            key = (str(path), stat.st_mtime_ns, stat.st_size, frame, scale, tuple(views))
        except OSError:
            key = None
        with self._lock:
            if key is not None and key in self._kept:
                self._kept.move_to_end(key)
                return self._kept[key]
        data = inspect_tools.render_preview(filename, frame=frame, scale=scale, views=views or None).data
        with self._lock:
            if key is not None:
                self._kept[key] = data
                while len(self._kept) > _PREVIEWS_KEPT:
                    self._kept.popitem(last=False)
        return data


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
    layer = view.get("layer")
    if isinstance(layer, str) and layer and len(layer) <= 100 and "\n" not in layer:
        said.append(f"the layer named {layer!r}")
    box = view.get("selection")
    if (isinstance(box, list) and len(box) == 4
            and all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 16_384 for n in box)
            and box[2] > 0 and box[3] > 0):
        said.append(f"a selected box {box[2]} wide and {box[3]} tall with its top left at "
                    f"x={box[0]}, y={box[1]}")
    return ", ".join(said) + "."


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
    layer = payload.get("layer")
    if isinstance(layer, str) and layer:
        arguments["layer"] = layer
    return "draw_pixels", arguments, f"I drew on {filename} by hand (frame {frame})."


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
    raise Refused("action is add, duplicate, remove or duration.")


def _layer_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    filename, action = _text(payload, "file"), payload.get("action")
    if action == "add":
        name = _text(payload, "name")
        return "add_layer", {"filename": filename, "name": name}, f"I added a layer, {name}, to {filename}."
    layer = _text(payload, "layer")
    target = {"filename": filename, "layer": layer}
    if action == "remove":
        return "remove_layer", target, f"I deleted the layer {layer} from {filename}."
    if action == "duplicate":
        return "duplicate_layer", target, f"I duplicated the layer {layer} in {filename}."
    if action == "rename":
        name = _text(payload, "name")
        return ("rename_layer", {**target, "new_name": name},
                f"I renamed the layer {layer} to {name} in {filename}.")
    if action == "clear":
        frame = _whole(payload, "frame", 1, 100_000)
        return ("clear_layer", {**target, "frame": frame},
                f"I cleared the layer {layer} on frame {frame} of {filename}.")
    if action == "visible":
        if not isinstance(payload.get("value"), bool):
            raise Refused("value is true or false.")
        shown = "showed" if payload["value"] else "hid"
        return ("set_layer_properties", {**target, "visible": payload["value"]},
                f"I {shown} the layer {layer} in {filename}.")
    if action == "opacity":
        return ("set_layer_properties", {**target, "opacity": _whole(payload, "value", 0, 255)},
                f"I changed the opacity of the layer {layer} in {filename}.")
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
    filename, action = _text(payload, "file"), payload.get("action")
    if action == "add":
        return "add_palette_color", {"filename": filename, "color": _colour(payload, "to")}, ""
    if action == "replace":
        old, new = _colour(payload, "from"), _colour(payload, "to")
        arguments: dict[str, Any] = {"filename": filename, "from_color": old, "to_color": new,
                                     "frame": _whole(payload, "frame", 1, 100_000)}
        if isinstance(payload.get("layer"), str) and payload["layer"]:
            arguments["layer"] = payload["layer"]
        return "replace_color", arguments, f"I replaced {old} with {new} in {filename}."
    raise Refused("action is add or replace.")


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
                "model": session.model,
                "effort": session.effort,
                "models": list(MODELS),
                "efforts": list(EFFORTS),
                "spend_cap": session.spend_cap,
                "review_passes": session.review_passes,
                "attached": session.attached,
                "style": session.style,
                "workspace": str(config.workspace()),
                # Where the key is, never the key.
                "key": {"source": keys.source(), "can_store": keys.can_store()},
                "aseprite": _aseprite_status(),
                "busy": session.busy,
                "can_undo": session.checkpoints.can_undo(),
                "can_redo": session.checkpoints.can_redo(),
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
                    self._json(200, _sprite(query.get("file", [""])[0]))
                elif url.path == "/api/transcript":
                    self._json(200, {"events": session.events})
                elif url.path == "/api/preview":
                    self._send(200, previews.get(query), "image/png")
                elif url.path == "/api/pixels":
                    self._json(200, _layer_pixels(query))
                else:
                    self._refuse(404, "No such route.")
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
                payload = json.loads(self.rfile.read(length) or b"{}")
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
            elif path == "/api/undo":
                self._json(200, session.undo())
            elif path == "/api/redo":
                self._json(200, session.redo())
            elif path == "/api/opened":
                file, frame = payload.get("file"), payload.get("frame")
                if not opened.can_reopen(file, frame):
                    raise Refused("That is not a file and frame in the workspace, so it was not remembered.")
                # A save that failed is already in the log, and costs only where the
                # stage opens next time: not worth interrupting the person over.
                self._json(200, {"ok": opened.save(file, frame)})
            elif path == "/api/reset":
                session.reset()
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
                self._manual(*_edit_call(payload))
            elif path == "/api/sprite/new":
                self._manual(*_new_call(payload))
            elif path == "/api/frame":
                self._manual(*_frame_call(payload))
            elif path == "/api/layer":
                self._manual(*_layer_call(payload))
            elif path == "/api/colour":
                self._manual(*_colour_call(payload))
            elif path == "/api/export":
                self._manual(*_export_call(payload))
            elif path == "/api/assess":
                arguments = {"filename": _text(payload, "file"),
                             "frame": _whole(payload, "frame", 1, 100_000)}
                self._manual("assess_sprite", arguments, "")
            else:
                self._refuse(404, "No such route.")

        def _manual(self, tool: str, arguments: dict[str, Any], note: str) -> None:
            outcome = session.manual(tool, arguments, note)
            if outcome.is_error:
                self._refuse(400, redact(outcome.text))
                return
            self._json(200, {"text": outcome.text,
                             "file": arguments.get("output") or arguments.get("filename")})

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
