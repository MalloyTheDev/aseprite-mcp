"""Aseprite Studio against a real Aseprite, driven over HTTP the way its page does it (editor tier).

`test_studio.py` runs the studio against a fake toolbox, so it proves the routes and the
gates but never that a stroke ends up in a real `.aseprite` file. These start the real
server in this process, with a real `Session` and the real tools, and sign in through
`/api/session` with the launch ticket as the page does. Only two things are stand-ins: Claude
(the scripted client from `scripts/studio_demo.py`) and the keychain (a key store that finds
none), so nothing here reaches the network, Anthropic or a real keychain.

Every request has a timeout, and the chat stream is read against a deadline, so a studio
that stops answering fails the test instead of holding the run: an editor-tier hang once
cost a night. Each test makes sprites under names of its own in the suite's workspace and
removes them (and what it exported) afterwards.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest
from PIL import Image

from aseprite_mcp import config
from aseprite_mcp.studio import keys
from aseprite_mcp.studio.agent import Session
from aseprite_mcp.studio.checkpoints import Checkpoints
from aseprite_mcp.studio.web import make_server

DEMO = Path(__file__).resolve().parents[1] / "scripts" / "studio_demo.py"

CALL_TIMEOUT = 90      # seconds for one request (an Aseprite launch is a second or two)
CHAT_TIMEOUT = 180     # seconds for a whole scripted turn, and the longest silence in it
RED, BLUE = "#ff0000", "#0000ff"
SIZE = 12


@pytest.fixture(scope="module")
def demo():
    spec = importlib.util.spec_from_file_location("studio_demo", DEMO)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Page:
    """What the studio's page does: sign in once, then call the API with the token."""

    def __init__(self, server) -> None:
        self.server = server
        self.port = server.server_address[1]
        self.token = ""
        self.token = self.post("/api/session", {"ticket": server.studio_ticket})["token"]

    def _request(self, path: str, body=None) -> urllib.request.Request:
        headers = {"X-Studio-Token": self.token}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        return urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                      headers=headers)

    def _open(self, path: str, body=None, timeout: float = CALL_TIMEOUT):
        try:
            return urllib.request.urlopen(self._request(path, body), timeout=timeout)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")
            raise AssertionError(f"{path} answered {error.code}: {detail}") from None

    def get(self, path: str) -> dict:
        with self._open(path) as reply:
            return json.loads(reply.read())

    def get_bytes(self, path: str) -> tuple[str, bytes]:
        with self._open(path) as reply:
            return reply.headers["Content-Type"], reply.read()

    def post(self, path: str, body: dict) -> dict:
        with self._open(path, body) as reply:
            return json.loads(reply.read())

    def refused(self, path: str, body: dict) -> tuple[int, str]:
        try:
            self._open(path, body).close()
        except AssertionError as error:
            text = str(error)
            return int(text.split("answered ")[1].split(":")[0]), text
        raise AssertionError(f"{path} was not refused")

    def chat(self, text: str) -> list[dict]:
        """One turn through /api/chat: every event, read to the end of the stream."""
        events: list[dict] = []
        deadline = time.monotonic() + CHAT_TIMEOUT
        with self._open("/api/chat", {"text": text}, timeout=CHAT_TIMEOUT) as reply:
            assert reply.headers["Content-Type"].startswith("text/event-stream")
            for raw in reply:
                if time.monotonic() > deadline:
                    raise AssertionError(f"the turn did not end within {CHAT_TIMEOUT}s; "
                                         f"events so far: {[e['type'] for e in events]}")
                line = raw.decode("utf-8").strip()
                if line.startswith("data: "):
                    events.append(json.loads(line[len("data: "):]))
                    if events[-1]["type"] == "done":
                        break
        return events

    def pixel(self, name: str, x: int, y: int, *, layer: str | None = None) -> str:
        query = f"/api/pixels?file={name}&x={x}&y={y}&w=1&h=1&frame=1"
        if layer:
            query += f"&layer={layer}"
        return self.get(query)["rows"][0][0].lower()

    def stroke(self, name: str, x: int, y: int, colour: str) -> dict:
        return self.post("/api/edit", {"file": name, "frame": 1,
                                       "pixels": [{"x": x, "y": y, "color": colour}]})


def _script(name: str):
    """One scripted turn: a stroke that works, a call the server refuses, a preview, a close."""
    return [
        ("Painting a corner.",
         [("draw_pixels", {"filename": name, "color": BLUE,
                           "pixels": [{"x": 1, "y": 1}, {"x": 2, "y": 1}]}),
          ("draw_rectangle", {"filename": name, "x": 4, "y": 4, "width": 2, "height": 2,
                              "color": RED, "fill": True})],
         "tool_use"),
        ("", [("render_preview", {"filename": name, "views": ["color"]})], "tool_use"),
        ("Done.", [], "end_turn"),
    ]


@pytest.fixture
def made():
    """Names of the sprites a test made, and whatever it exported, removed afterwards."""
    names: list[str] = []
    yield names
    root = config.workspace()
    for name in names:
        stem = Path(name).stem
        with contextlib.suppress(OSError):
            (root / name).unlink()
        for leftover in (root / "exports").glob(f"{stem}*"):
            with contextlib.suppress(OSError):
                leftover.unlink()


@pytest.fixture
def live(demo, made):
    """A running studio on a free loopback port, signed in, and shut down afterwards."""
    clients: list = []

    def factory():
        client = demo.ScriptedClaude(_script(made[0] if made else "unused.aseprite"))
        clients.append(client)
        return client

    # Undo copies live in the workspace too, so nothing is written anywhere else.
    undo = config.workspace() / f".live-undo-{uuid.uuid4().hex[:8]}"
    session = Session(factory, review_passes=0, checkpoints=Checkpoints(undo))
    server = make_server(session, keys=demo.NoKeychain(),
                         check_key=lambda _key: keys.KEY_OK)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        page = Page(server)
        page.clients = clients
        page.session = session
        yield page
    finally:
        session.stop()
        server.shutdown()
        server.server_close()
        thread.join(30)
        shutil.rmtree(undo, ignore_errors=True)


def _new_sprite(page: Page, made: list[str], size: int = SIZE) -> str:
    name = f"live_{uuid.uuid4().hex[:10]}.aseprite"
    made.append(name)
    page.post("/api/sprite/new", {"name": name, "width": size, "height": size})
    return name


def test_a_sprite_made_through_the_page_is_listed(live, made):
    name = _new_sprite(live, made)

    listed = {entry["name"]: entry for entry in live.get("/api/sprites")["files"]}

    assert name in listed
    assert (listed[name]["width"], listed[name]["height"]) == (SIZE, SIZE)
    assert (config.workspace() / name).is_file()


def test_a_stroke_is_in_the_file_when_the_pixel_is_read_back(live, made):
    name = _new_sprite(live, made)
    assert live.pixel(name, 3, 4) == "#00000000"

    live.stroke(name, 3, 4, RED)

    assert live.pixel(name, 3, 4) == RED + "ff"
    assert live.pixel(name, 4, 4) == "#00000000", "only the stroke's own pixel changed"


def test_undo_takes_a_stroke_back_and_redo_puts_it_back(live, made):
    name = _new_sprite(live, made)
    live.stroke(name, 5, 6, RED)
    assert live.pixel(name, 5, 6) == RED + "ff"
    assert live.get("/api/state")["can_undo"] is True

    undone = live.post("/api/undo", {})
    assert name in undone["restored"] or any(name in path for path in undone["restored"])
    assert live.pixel(name, 5, 6) == "#00000000"
    assert live.get("/api/state")["can_redo"] is True

    live.post("/api/redo", {})
    assert live.pixel(name, 5, 6) == RED + "ff"


def test_a_layer_added_through_the_page_shows_in_the_sprite(live, made):
    name = _new_sprite(live, made)
    before = [layer["name"] for layer in live.get(f"/api/sprite?file={name}")["layers"]]

    live.post("/api/layer", {"file": name, "action": "add", "name": "Shadow"})

    after = [layer["name"] for layer in live.get(f"/api/sprite?file={name}")["layers"]]
    assert "Shadow" not in before and "Shadow" in after
    assert len(after) == len(before) + 1


def test_a_duplicated_frame_makes_a_second_frame_with_the_same_picture(live, made):
    name = _new_sprite(live, made)
    live.stroke(name, 2, 2, BLUE)
    assert len(live.get(f"/api/sprite?file={name}")["frames"]) == 1

    live.post("/api/frame", {"file": name, "action": "duplicate", "frame": 1})

    assert len(live.get(f"/api/sprite?file={name}")["frames"]) == 2
    second = live.get(f"/api/pixels?file={name}&x=2&y=2&w=1&h=1&frame=2")["rows"][0][0].lower()
    assert second == BLUE + "ff"


def test_an_export_through_the_page_is_an_image_that_opens(live, made):
    name = _new_sprite(live, made)
    live.stroke(name, 0, 0, RED)

    answer = live.post("/api/export", {"file": name, "kind": "png", "frame": 1})

    exported = config.workspace() / answer["file"]
    assert exported.is_file() and exported.parent.name == "exports"
    with Image.open(exported) as picture:
        picture.load()
        assert picture.size == (SIZE, SIZE)
        assert picture.convert("RGBA").getpixel((0, 0)) == (255, 0, 0, 255)


def test_a_preview_is_a_png_of_the_right_size(live, made):
    name = _new_sprite(live, made)
    live.stroke(name, 1, 1, RED)

    kind, data = live.get_bytes(f"/api/preview?file={name}&frame=1&scale=4")

    assert kind == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(data)) as picture:
        assert picture.size == (SIZE * 4, SIZE * 4)


def test_a_page_that_is_not_signed_in_is_refused(live, made):
    name = _new_sprite(live, made)
    token, live.token = live.token, "not-the-token"
    try:
        status, _ = live.refused("/api/edit", {"file": name, "frame": 1,
                                               "pixels": [{"x": 0, "y": 0, "color": RED}]})
    finally:
        live.token = token
    assert status == 403
    assert live.pixel(name, 0, 0) == "#00000000"


def test_one_scripted_chat_turn_runs_its_tools_and_shows_the_model_the_refusal(live, made):
    name = _new_sprite(live, made)

    events = live.chat("paint a corner")

    kinds = [event["type"] for event in events]
    assert kinds[0] == "user" and kinds[-1] == "done"
    assert events[-1]["reason"] == "end", events[-1]
    assert not [e for e in events if e["type"] == "error"], events
    calls = [e for e in events if e["type"] == "tool_call"]
    assert [c["name"] for c in calls] == ["draw_pixels", "draw_rectangle", "render_preview"]
    results = {e["id"]: e for e in events if e["type"] == "tool_result"}
    worked, refused, preview = (results[c["id"]] for c in calls)
    assert worked["is_error"] is False
    assert refused["is_error"] is True and "fill" in refused["text"]
    assert preview["is_error"] is False and preview["images"]
    assert any(e["type"] == "text" and e["text"] == "Done." for e in events)

    # The pixels the working call drew are in the file; the refused call drew nothing.
    assert live.pixel(name, 1, 1) == BLUE + "ff" and live.pixel(name, 2, 1) == BLUE + "ff"
    assert live.pixel(name, 4, 4) == "#00000000"

    # The model was told about the refusal: its next request carries the error result.
    (client,) = live.clients
    sent = client.requests[1]["messages"][-1]
    assert sent["role"] == "user"
    flagged = [b for b in sent["content"] if b.get("type") == "tool_result" and b.get("is_error")]
    assert len(flagged) == 1 and "fill" in json.dumps(flagged[0]["content"])

    # And the stroke is one undo step.
    live.post("/api/undo", {})
    assert live.pixel(name, 1, 1) == "#00000000"
