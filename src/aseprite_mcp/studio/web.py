"""The page and the small HTTP API behind it, on the loopback interface only.

Whoever can reach this port can have the agent write files in the workspace and spend
the API key, so three things stand in front of every request:

  * the socket is bound to 127.0.0.1, and there is no option to bind it anywhere else;
  * the Host header must name that address, which is what stops a web page elsewhere
    from reaching the port by pointing a hostname it controls at 127.0.0.1;
  * every request carries a token made at launch and printed in the start URL, so
    another page in the same browser, or another account on the same machine, cannot
    drive the studio by guessing the port.

The API key can be given to the studio through the page. It travels one way: a route
takes it and hands it to the keychain, and no route returns it.

It is the standard library server on purpose. One person uses this at a time, and a
framework would be a new runtime dependency for a page with eight routes.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .. import __version__, config
from ..core import asefile
from .agent import Busy, Session
from .keys import KeyStore

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
_MAX_BODY = 1_000_000
_VIEWS = ("color", "value", "silhouette", "actual")


def new_token() -> str:
    return secrets.token_urlsafe(24)


def _page() -> bytes:
    return resources.files(__package__).joinpath("static", "index.html").read_bytes()


def _sprites() -> dict[str, Any]:
    from ..tools import inspect as inspect_tools

    listing = inspect_tools.list_sprites()
    for entry in listing["files"]:
        head = asefile.read_header(os.path.join(listing["workspace"], entry["name"]))
        if head is not None:
            entry.update(width=head.width, height=head.height, frames=head.frames)
    return listing


def _preview(query: dict[str, list[str]]) -> bytes:
    from ..tools import inspect as inspect_tools

    filename = query.get("file", [""])[0]
    frame = int(query.get("frame", ["1"])[0])
    scale = int(query.get("scale", ["8"])[0])
    views = [v for v in query.get("views", [""])[0].split(",") if v]
    unknown = [v for v in views if v not in _VIEWS]
    if unknown:
        raise ValueError(f"views has {unknown[0]!r}; choose from {', '.join(_VIEWS)}.")
    return inspect_tools.render_preview(filename, frame=frame, scale=scale, views=views or None).data


def _aseprite_status() -> dict[str, Any]:
    try:
        return {"found": True, "path": config.find_aseprite()}
    except Exception as exc:
        return {"found": False, "error": str(exc)}


def make_server(session: Session, *, port: int = DEFAULT_PORT, token: str | None = None,
                keys: KeyStore | None = None):
    """A server for `session`. `port=0` takes any free port."""
    token = token or new_token()
    keys = keys or KeyStore()

    class Handler(BaseHTTPRequestHandler):
        server_version = "AsepriteStudio"

        def log_message(self, *_args: Any) -> None:
            # Every request line would carry the token in its query string.
            return

        # -- gates -------------------------------------------------------------------

        def _host_ok(self) -> bool:
            port_now = self.server.server_address[1]
            return self.headers.get("Host", "") in (f"{HOST}:{port_now}", f"localhost:{port_now}")

        def _token_ok(self, query: dict[str, list[str]]) -> bool:
            offered = self.headers.get("X-Studio-Token") or query.get("t", [""])[0]
            return hmac.compare_digest(offered.encode(), token.encode())

        def _gate(self, query: dict[str, list[str]]) -> bool:
            if not self._host_ok():
                self._json(403, {"error": "This studio answers only on its own loopback address."})
                return False
            if not self._token_ok(query):
                self._json(403, {"error": (
                    "Missing or wrong token. Open the studio with the URL it printed when it "
                    "started."
                )})
                return False
            return True

        # -- replies -----------------------------------------------------------------

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

        def _state(self) -> dict[str, Any]:
            return {
                "version": __version__,
                "model": session.model,
                "effort": session.effort,
                "workspace": str(config.workspace()),
                # Where the key is, never the key.
                "key": {"source": keys.source(), "can_store": keys.can_store()},
                "aseprite": _aseprite_status(),
                "busy": session.busy,
                "can_undo": session.checkpoints.can_undo(),
                "usage": session.usage.as_event(session.model),
            }

        # -- routes ------------------------------------------------------------------

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if not self._gate(query):
                return
            if url.path == "/":
                self._send(200, _page(), "text/html; charset=utf-8")
            elif url.path == "/api/state":
                self._json(200, self._state())
            elif url.path == "/api/sprites":
                self._json(200, _sprites())
            elif url.path == "/api/transcript":
                self._json(200, {"events": session.events})
            elif url.path == "/api/preview":
                try:
                    self._send(200, _preview(query), "image/png")
                except Exception as exc:
                    self._json(400, {"error": str(exc)})
            else:
                self._json(404, {"error": "No such route."})

        def _body(self) -> dict[str, Any] | None:
            # A cross-site form cannot send this content type without a preflight, which
            # this server never answers.
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                self._json(415, {"error": "Send JSON."})
                return None
            length = int(self.headers.get("Content-Length") or 0)
            if length > _MAX_BODY:
                self._json(413, {"error": "That message is too long."})
                return None
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._json(400, {"error": "That is not JSON."})
                return None
            if not isinstance(payload, dict):
                self._json(400, {"error": "Send a JSON object."})
                return None
            return payload

        def do_POST(self) -> None:
            url = urlsplit(self.path)
            if not self._gate(parse_qs(url.query)):
                return
            payload = self._body()
            if payload is None:
                return
            try:
                if url.path == "/api/chat":
                    self._chat(payload)
                elif url.path == "/api/stop":
                    session.stop()
                    self._json(200, {"ok": True})
                elif url.path == "/api/undo":
                    self._json(200, session.undo())
                elif url.path == "/api/reset":
                    session.reset()
                    self._json(200, {"ok": True})
                elif url.path == "/api/key":
                    self._key(payload)
                elif url.path == "/api/key/forget":
                    session.forget_client()
                    keys.forget()
                    self._json(200, {"source": keys.source()})
                else:
                    self._json(404, {"error": "No such route."})
            except Busy:
                self._json(409, {"error": "A turn is running. Stop it first, or wait for it."})

        def _key(self, payload: dict[str, Any]) -> None:
            # Checked first, so a key is never stored while a turn is using the old one.
            session.forget_client()
            try:
                keys.save(payload.get("key"))
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, {"source": keys.source()})

        def _chat(self, payload: dict[str, Any]) -> None:
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                self._json(400, {"error": "Say something first."})
                return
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
                session.run_turn(text.strip(), write)
            except Busy:
                # Lost a race with another tab between the check above and the lock.
                write({"type": "error", "text": "A turn is already running."})
                write({"type": "done", "reason": "error"})

    server = ThreadingHTTPServer((HOST, port), Handler)
    server.daemon_threads = True
    server.studio_token = token  # type: ignore[attr-defined]
    return server


def url_for(server: Any) -> str:
    return f"http://{HOST}:{server.server_address[1]}/?t={server.studio_token}"
