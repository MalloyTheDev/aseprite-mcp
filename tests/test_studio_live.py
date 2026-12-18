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

import base64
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
import zlib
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


def test_the_split_of_a_frame_is_read_through_the_page_and_a_stale_one_is_refused(live, made):
    """Issue 310's route, end to end: signed in, by address, with the file's stamp."""
    name = _new_sprite(live, made)
    live.stroke(name, 1, 1, RED)
    stamp = live.get(f"/api/pixels?file={name}&x=0&y=0&w=1&h=1&frame=1")["stamp"]

    got = live.get(f"/api/split?file={name}&layer=%231&frame=1&expect={stamp}")
    status, text = live.refused(f"/api/split?file={name}&layer=%231&frame=1&expect=1-2", None)
    token, live.token = live.token, "not-the-token"
    try:
        unsigned, _ = live.refused(f"/api/split?file={name}&layer=%231", None)
    finally:
        live.token = token

    assert got["exact"] is True and got["opacity"] == 255 and got["stamp"] == stamp
    own = zlib.decompress(base64.b64decode(got["own"]))
    assert own[(1 * SIZE + 1) * 4:(1 * SIZE + 1) * 4 + 4] == bytes([255, 0, 0, 255])
    assert status == 409 and '"stale": true' in text
    assert unsigned == 403


def _png_pixels(data: bytes) -> list[str]:
    """A PNG's pixels as "#rrggbbaa", any with no alpha as "#00000000"."""
    with Image.open(io.BytesIO(data)) as picture:
        return ["#" + "".join(f"{v:02x}" for v in p) if p[3] else "#00000000"
                for p in picture.convert("RGBA").getdata()]


@pytest.mark.parametrize("opacity", [255, 128, 77])
def test_the_split_preview_of_a_float_is_the_stage_the_write_leaves(live, made, tmp_path, opacity):
    """Issue 310, end to end. Under the float's layer, opaque and partly transparent pixels;
    above it, two partly transparent layers that overlap each other and the float. A float
    with a partly transparent pixel and an empty one is moved over pixels its layer kept.
    The page, fed the real split through its own decoder, puts the frame back together;
    that, and the result it holds once the write is answered, are compared pixel for pixel
    with the stage's own render of the frame after the page's write lands in the file."""
    from aseprite_mcp.tools import drawing, layers
    from test_studio_js import _run, _split

    name = _new_sprite(live, made, 16)
    drawing.draw_rectangle(name, 0, 0, 8, 16, "#0000ff", filled=True, layer="#1")
    layers.add_layer(name, "glass")
    drawing.draw_rectangle(name, 6, 0, 10, 16, "#00ff0060", filled=True, layer="glass")
    layers.add_layer(name, "art", opacity=opacity)
    drawing.draw_rectangle(name, 0, 0, 16, 12, "#ff0000", filled=True, layer="art")
    drawing.draw_pixels(name, [{"x": 4, "y": 4, "color": "#00ff00"}, {"x": 5, "y": 5, "color": "#0000ff80"},
                               {"x": 6, "y": 6, "color": "#00000000"}], layer="art")
    layers.add_layer(name, "veil")
    drawing.draw_rectangle(name, 8, 2, 8, 8, "#ffffff60", filled=True, layer="veil")
    layers.add_layer(name, "tint", opacity=200)
    drawing.draw_rectangle(name, 9, 4, 4, 8, "#ff00ff40", filled=True, layer="tint")
    before = live.get(f"/api/split?file={name}&layer=%233&frame=1")
    rows = live.get(f"/api/pixels?file={name}&layer=%233&x=0&y=0&w=16&h=16&frame=1")["rows"]
    assert before["exact"] is True and before["opacity"] == opacity and len(before["above"]) == 2

    seen = _run(_split(f"""
sprite(16, 16, [{{ name: "Layer 1", isVisible: true, opacity: 255, stackIndex: 1 }},
                {{ name: "glass", isVisible: true, opacity: 255, stackIndex: 2 }},
                {{ name: "veil", isVisible: true, opacity: 255, stackIndex: 4 }},
                {{ name: "tint", isVisible: true, opacity: 200, stackIndex: 5 }},
                {{ name: "art", isVisible: true, opacity: {opacity}, stackIndex: 3 }}]);
pictureFrom = realPictureFrom;             // the real split, through the page's own decoder
answer = {{ status: 200, body: {json.dumps(before)} }};
const layerRows = {json.dumps(rows)};
T.route("/api/pixels", (q) => {{
  const p = new URLSearchParams(q.path.split("?")[1]);
  const x0 = +p.get("x"), y0 = +p.get("y"), w = +p.get("w"), h = +p.get("h");
  const cut = layerRows.slice(y0, y0 + h).map((row) => row.slice(x0, x0 + w));
  return {{ status: 200, body: {{ rows: cut }} }};
}});
select(4, 4, 7, 7); press("ArrowRight"); await settle();
for (let i = 0; i < 3; i++) {{ press("ArrowRight"); await settle(); }}
const read = (picture) => {{
  const out = [];
  for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) {{
    const c = picture.colour(x, y);
    out.push(c.endsWith("00") ? "#00000000" : c);
  }}
  return out;
}};
drawnOrder();
const preview = read(splitShown().made.canvas);
key("Enter"); await settle();
return {{ preview, held: read(held()), edit: edits()[0].body }};
"""), tmp_path)

    edit = {**seen["edit"], "file": name}
    edit.pop("expect", None)
    live.post("/api/edit", edit)
    _, png = live.get_bytes(f"/api/preview?file={name}&frame=1&scale=1")
    stage_after = _png_pixels(png)

    assert edit["layer"] == "#3"
    assert seen["preview"] == stage_after, "the float's preview is the stage after its write"
    assert seen["held"] == stage_after, "and so is the result held until the frame is read"
    after = live.get(f"/api/split?file={name}&layer=%233&frame=1")
    own = zlib.decompress(base64.b64decode(after["own"]))
    assert own[(5 * 16 + 9) * 4:(5 * 16 + 9) * 4 + 4] == bytes([0, 0, 255, 128]), "replaced the red"
    assert own[(6 * 16 + 10) * 4:(6 * 16 + 10) * 4 + 4] == bytes([255, 0, 0, 255]), "the empty one left it"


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


# --- transforms ---------------------------------------------------------------------------


def _sprite_of(page: Page, made: list[str], width: int, height: int, *pixels: tuple[int, int]) -> str:
    name = f"live_{uuid.uuid4().hex[:10]}.aseprite"
    made.append(name)
    page.post("/api/sprite/new", {"name": name, "width": width, "height": height})
    if pixels:
        page.post("/api/edit", {"file": name, "frame": 1,
                                "pixels": [{"x": x, "y": y, "color": RED} for x, y in pixels]})
    return name


def _size(page: Page, name: str) -> tuple[int, int]:
    info = page.get(f"/api/sprite?file={name}")
    return info["width"], info["height"]


def _drawn(page: Page, name: str) -> set[tuple[int, int]]:
    """Every pixel of the sprite's one layer that is not empty."""
    width, height = _size(page, name)
    rows = page.get(f"/api/pixels?file={name}&x=0&y=0&w={width}&h={height}&frame=1")["rows"]
    return {(x, y) for y, row in enumerate(rows) for x, colour in enumerate(row)
            if not colour.lower().endswith("00")}


def _transform(page: Page, name: str, **change) -> dict:
    return page.post("/api/transform", {"file": name, **change})


def test_a_flip_moves_the_art_to_the_mirrored_place(live, made):
    name = _sprite_of(live, made, SIZE, SIZE, (1, 2))

    _transform(live, name, action="flip", direction="horizontal")
    assert _drawn(live, name) == {(SIZE - 2, 2)}
    _transform(live, name, action="flip", direction="vertical")
    assert _drawn(live, name) == {(SIZE - 2, SIZE - 3)}


def test_a_rotation_turns_the_canvas_and_the_art_with_it(live, made):
    name = _sprite_of(live, made, 8, 4, (1, 0))

    _transform(live, name, action="rotate", angle=90)
    assert _size(live, name) == (4, 8) and _drawn(live, name) == {(3, 1)}, "a quarter clockwise"
    _transform(live, name, action="rotate", angle=180)
    assert _size(live, name) == (4, 8) and _drawn(live, name) == {(0, 6)}, "and half a turn"


def test_a_counter_clockwise_rotation_turns_the_canvas_back(live, made):
    """The tool used to pass 270 to Aseprite's Rotate command, which ignores it."""
    name = _sprite_of(live, made, 8, 4, (1, 0))

    _transform(live, name, action="rotate", angle=270)

    assert _size(live, name) == (4, 8) and _drawn(live, name) == {(0, 6)}


def test_scaling_makes_each_pixel_a_block_and_undo_takes_it_back(live, made):
    name = _sprite_of(live, made, 6, 6, (1, 2))

    _transform(live, name, action="scale", factor=2)

    assert _size(live, name) == (12, 12)
    assert _drawn(live, name) == {(2, 4), (3, 4), (2, 5), (3, 5)}, "nearest neighbour, nothing blurred"
    assert live.pixel(name, 3, 5) == RED + "ff"
    live.post("/api/undo", {})
    assert _size(live, name) == (6, 6) and _drawn(live, name) == {(1, 2)}


def test_a_canvas_resized_around_an_anchor_keeps_the_art_at_that_place(live, made):
    name = _sprite_of(live, made, 6, 6, (5, 5))

    _transform(live, name, action="resize", width=10, height=8, anchor="bottom_right")
    assert _size(live, name) == (10, 8) and _drawn(live, name) == {(9, 7)}
    _transform(live, name, action="resize", width=12, height=10, anchor="center")
    assert _size(live, name) == (12, 10) and _drawn(live, name) == {(10, 8)}
    _transform(live, name, action="resize", width=4, height=3, anchor="top_left")
    assert _size(live, name) == (4, 3) and _drawn(live, name) == set(), "cut off, not scaled in"


def test_a_crop_to_a_box_keeps_only_what_is_inside_it(live, made):
    name = _sprite_of(live, made, SIZE, SIZE, (5, 6), (0, 0))

    _transform(live, name, action="crop", x=4, y=5, width=3, height=3)

    assert _size(live, name) == (3, 3) and _drawn(live, name) == {(1, 1)}
    status, said = live.refused("/api/transform", {"file": name, "action": "crop", "x": 2, "y": 0,
                                                   "width": 3, "height": 3})
    assert status == 400 and "runs past the 3 x 3 canvas" in said, "read from the real file's header"


def test_a_trim_cuts_the_empty_border_away(live, made):
    name = _sprite_of(live, made, SIZE, SIZE, (3, 4), (6, 8))

    _transform(live, name, action="trim")

    assert _size(live, name) == (4, 5) and _drawn(live, name) == {(0, 0), (3, 4)}


def _node_or_skip() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed, so the page's own functions cannot be run")
    return node


def _page_js(*names: str) -> str:
    """The source of top-level functions in the page script, as test_studio reads them."""
    import re

    from aseprite_mcp.studio import web

    script = web.page().decode()
    found = []
    if "pixelSet" in names and "pixelRuns" not in names:
        # pixelSet's path for many stamps, and the threshold it takes it past
        names = (*names, "pixelRuns", "stampWork")
        found.append(f"const STAMP_WORK = {_page_number('STAMP_WORK')};")
    for name in names:
        start = re.search(rf"^(?:async )?function {name}\(", script, re.M).start()
        depth, end = 0, script.index("{", start)
        while True:
            depth += {"{": 1, "}": -1}.get(script[end], 0)
            if depth == 0:
                break
            end += 1
        found.append(script[start:end + 1])
    return "\n".join(found)


def _page_number(name: str) -> int:
    """A whole-number constant of the page script, so a test uses the page's own value."""
    import re

    from aseprite_mcp.studio import web

    return int(re.search(rf"^const {name} = (\d+);", web.page().decode(), re.M).group(1))


def _run_js(code: str):
    import subprocess

    done = subprocess.run([_node_or_skip(), "-e", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_selection_turned_on_the_page_lands_in_the_file_as_one_undo_step(live, made):
    """What the page does for Rotate 90 on a 3 x 2 box: read the box, erase it, put it down
    turned about its centre, in one write."""
    _node_or_skip()
    # Not symmetric under a half turn, so a clockwise turn cannot pass for the other way.
    name = _sprite_of(live, made, SIZE, SIZE, (4, 4), (5, 5))
    box = {"x": 4, "y": 4, "w": 3, "h": 2}
    rows = live.get(f"/api/pixels?file={name}&x=4&y=4&w=3&h=2&frame=1")["rows"]
    code = _page_js("turnedRows", "turnedBox", "placed") + f"""
const ERASE = "#00000000", doc = {{ w: {SIZE}, h: {SIZE} }};
const r = {json.dumps(box)}, rows = {json.dumps(rows)}, to = turnedBox(r, "cw"), pixels = new Map();
rows.forEach((row, y) => row.forEach((colour, x) => {{
  if (!(colour.endsWith("00") && colour.length === 9)) pixels.set((r.x + x) + "," + (r.y + y), ERASE); }}));
placed(turnedRows(rows, "cw"), to.x, to.y, pixels);
console.log(JSON.stringify({{ to, pixels: [...pixels].map(([key, color]) => {{
  const [x, y] = key.split(",").map(Number); return {{ x, y, color }}; }}) }}));
"""
    turned = _run_js(code)
    assert turned["to"] == {"x": 4, "y": 3, "w": 2, "h": 3}

    live.post("/api/edit", {"file": name, "frame": 1, "pixels": turned["pixels"]})

    # The box's (0,0) goes to the turned box's top right, its (1,1) to (0,1).
    assert _drawn(live, name) == {(5, 3), (4, 4)}
    live.post("/api/undo", {})
    assert _drawn(live, name) == {(4, 4), (5, 5)}



_SELECTION_JS = ("line", "lineWalk", "onCanvas", "trimmed", "fullMask", "clipped", "masked", "outlineMask",
                 "turnedRows", "turnedBox", "scaledRows", "angleOf", "angleFrame", "angleBox",
                 "angleRows", "pixelIds", "scale2x", "reshape", "changed", "placed", "fitsCanvas")


def _change_selection(page: Page, name: str, selection: dict | list, how) -> dict:
    """What the page writes for one change to a selection: `selection` is a box, or the
    points of a lasso outline. The layer is read back the way the page reads it, the
    page's own functions work out the write, and it is sent as the page sends it."""
    _node_or_skip()
    code = _page_js(*_SELECTION_JS) + f"""
const ERASE = "#00000000", SELECTION_CAP = 65536, doc = {{ w: {SIZE}, h: {SIZE} }};
const given = {json.dumps(selection)};
const r = Array.isArray(given) ? outlineMask(given, doc.w, doc.h) : given;
console.log(JSON.stringify(r));
"""
    r = _run_js(code)
    rows = page.get(f"/api/pixels?file={name}&x={r['x']}&y={r['y']}&w={r['w']}&h={r['h']}&frame=1")["rows"]
    code = _page_js(*_SELECTION_JS) + f"""
const ERASE = "#00000000", SELECTION_CAP = 65536, doc = {{ w: {SIZE}, h: {SIZE} }};
const r = {json.dumps(r)}, rows = {json.dumps(rows)}, change = reshape(r, {json.dumps(how)});
const done = changed(rows, r, change), after = done.to, pixels = [...done.pixels];
console.log(JSON.stringify({{ fits: fitsCanvas(after), after, pixels: pixels.map(([key, color]) => {{
  const [x, y] = key.split(",").map(Number); return {{ x, y, color }}; }}) }}));
"""
    done = _run_js(code)
    assert done["fits"], done
    page.post("/api/edit", {"file": name, "frame": 1, "pixels": done["pixels"]})
    return done


def test_a_lasso_selection_turned_half_round_moves_only_what_is_inside_the_outline(live, made):
    # (2, 2) is inside the triangle; (6, 5) is inside its box but outside the outline.
    name = _sprite_of(live, made, SIZE, SIZE, (2, 2), (6, 5))

    done = _change_selection(live, name, [[1, 1], [7, 1], [1, 7]], {"angle": 180})

    assert done["after"]["mask"], "still free-form"
    assert _drawn(live, name) == {(6, 6), (6, 5)}, "turned about the box centre; the outsider stays"
    live.post("/api/undo", {})
    assert _drawn(live, name) == {(2, 2), (6, 5)}, "one undo step"


def test_a_selection_scaled_on_the_page_is_blocks_of_its_pixels_in_the_file(live, made):
    name = _sprite_of(live, made, SIZE, SIZE)
    live.post("/api/edit", {"file": name, "frame": 1, "pixels": [{"x": 2, "y": 2, "color": RED},
                                                                 {"x": 3, "y": 2, "color": BLUE}]})

    _change_selection(live, name, {"x": 2, "y": 2, "w": 2, "h": 1}, {"w": 4, "h": 2})

    reds = {(x, y) for x in (2, 3) for y in (2, 3)}
    blues = {(x, y) for x in (4, 5) for y in (2, 3)}
    assert _drawn(live, name) == reds | blues
    assert all(live.pixel(name, x, y) == RED + "ff" for x, y in reds)
    assert all(live.pixel(name, x, y) == BLUE + "ff" for x, y in blues)
    live.post("/api/undo", {})
    assert _drawn(live, name) == {(2, 2), (3, 2)}


def test_a_selection_turned_an_eighth_lands_on_the_diagonal_in_the_file(live, made):
    name = _sprite_of(live, made, SIZE, SIZE, (4, 4), (5, 4), (6, 4))

    done = _change_selection(live, name, {"x": 4, "y": 4, "w": 3, "h": 1}, {"angle": 45})

    assert done["after"] == {"x": 4, "y": 3, "w": 3, "h": 3,
                             "mask": [[True, False, False], [False, True, False], [False, False, True]]}
    assert _drawn(live, name) == {(4, 3), (5, 4), (6, 5)}

_HANDLES_JS = (*_SELECTION_JS, "tenthOf", "nearestRows", "transformChange", "liftedTransform", "turnOf",
               "fromBox", "intoBox", "scaledBy", "turnedBy", "transformFits")


def test_a_selection_scaled_and_turned_by_its_handles_is_one_write_and_one_undo_step(live, made):
    """What the page commits after the bottom right handle is dragged to double the box and
    the turn handle is swept a quarter turn: the page's own handle maths, built from the
    lifted pixels with RotSprite, sent as the one write Enter sends, and taken back by one
    undo."""
    import re

    from aseprite_mcp.studio import web

    _node_or_skip()
    name = _sprite_of(live, made, SIZE, SIZE, (3, 5), (4, 5))
    live.post("/api/edit", {"file": name, "frame": 1, "pixels": [{"x": 5, "y": 5, "color": BLUE}]})
    r = {"x": 3, "y": 5, "w": 3, "h": 1}
    rows = live.get(f"/api/pixels?file={name}&x=3&y=5&w=3&h=1&frame=1")["rows"]
    sides = re.search(r"^const SIDES = .*;$", web.page().decode(), re.M).group(0)
    code = _page_js(*_HANDLES_JS) + "\n" + sides + f"""
const ERASE = "#00000000", SELECTION_CAP = 65536, doc = {{ w: {SIZE}, h: {SIZE} }};
const r = {json.dumps(r)}, rows = {json.dumps(rows)};
const scaled = scaledBy(liftedTransform(r), "se", {{ x: 9, y: 7 }}, {{}});
const c = {{ x: scaled.x + scaled.w / 2, y: scaled.y + scaled.h / 2 }};
const t = turnedBy(scaled, {{ x: c.x + 10, y: c.y }}, {{ x: c.x, y: c.y + 10 }}, {{}});
const done = changed(rows, r, transformChange(t, true));
const pixels = [...done.pixels].map(([key, color]) => {{
  const [x, y] = key.split(",").map(Number); return {{ x, y, color }}; }});
console.log(JSON.stringify({{ scaled, t, fits: transformFits(t) && fitsCanvas(done.to), pixels }}));
"""
    done = _run_js(code)
    assert [done["scaled"][k] for k in ("x", "y", "w", "h")] == [3, 5, 6, 2]
    assert done["t"]["angle"] == 90 and done["fits"]

    live.post("/api/edit", {"file": name, "frame": 1, "pixels": done["pixels"]})

    reds = {(x, y) for x in (5, 6) for y in range(3, 7)}
    blues = {(x, y) for x in (5, 6) for y in (7, 8)}
    assert _drawn(live, name) == reds | blues, "doubled, then turned a quarter about its centre"
    assert all(live.pixel(name, x, y) == RED + "ff" for x, y in reds)
    assert all(live.pixel(name, x, y) == BLUE + "ff" for x, y in blues)
    live.post("/api/undo", {})
    assert _drawn(live, name) == {(3, 5), (4, 5), (5, 5)}, "one undo step takes the whole transform back"
    assert live.pixel(name, 5, 5) == BLUE + "ff"


def test_the_ellipse_tool_draws_what_aseprite_s_own_ellipse_tool_draws(live, made):
    """Every box from 1 x 1 to 4 x 4, outline and filled: the page's shapes, drawn through
    the studio, read back from the file, against app.useTool in the same Aseprite."""
    from aseprite_mcp.core.runner import run_lua

    _node_or_skip()
    spots = [(w, h, 1 + 6 * (w - 1), 1 + 6 * (h - 1)) for w in range(1, 5) for h in range(1, 5)]
    reference = run_lua("""
    local found = {}
    for _, filled in ipairs({ false, true }) do
      local spr = Sprite(24, 24)
      for _, s in ipairs(ARG.spots) do
        app.useTool{ tool = filled and "filled_ellipse" or "ellipse", color = Color(255, 0, 0),
                     brush = Brush(1),
                     points = { Point(s[3], s[4]), Point(s[3] + s[1] - 1, s[4] + s[2] - 1) } }
      end
      local img = Image(spr.width, spr.height)
      img:drawSprite(spr, 1)
      local on = {}
      for y = 0, 23 do for x = 0, 23 do
        if app.pixelColor.rgbaA(img:getPixel(x, y)) > 0 then on[#on + 1] = { x, y } end
      end end
      found[#found + 1] = on
      spr:close()
    end
    RESULT = { outline = found[1], filled = found[2] }
    """, {"spots": [list(spot) for spot in spots]})

    for solid in (False, True):
        names = ("overList", "ellipseSpan", "ellipseInside", "shapeSpan", "boxOf", "line", "lineWalk",
                 "clipRuns", "shape")
        code = _page_js(*names) + f"""
const pen = {{ tool: "ellipse", solid: {str(solid).lower()} }}, points = [];
for (const [w, h, x, y] of {json.dumps(spots)})
  points.push(...shape({{ x, y }}, {{ x: x + w - 1, y: y + h - 1 }}));
console.log(JSON.stringify(points));
"""
        points = _run_js(code)
        name = _sprite_of(live, made, 24, 24)
        live.post("/api/edit", {"file": name, "frame": 1,
                                "pixels": [{"x": x, "y": y, "color": RED} for x, y in points]})

        expected = {tuple(p) for p in reference["filled" if solid else "outline"]}
        assert _drawn(live, name) == expected, solid


# -- tilemap layers ----------------------------------------------------------------------
TILE = 4


# ---- the layer being drawn on ------------------------------------------------------------

_LAYER_JS = ("hex", "colourIn", "putColour", "rowsToBytes", "selectedIn", "overList", "ellipseSpan",
             "ellipseInside", "brushOffsets", "mirrorCopies", "ditherKeeps", "pixelSet", "floodArea", "hsl",
             "stepShade")


def _run_js_file(code: str, folder: Path):
    """As _run_js, from a file: a whole layer's pixels are too long for a command line."""
    import subprocess

    script = folder / "page.js"
    script.write_text(code, encoding="utf-8")
    done = subprocess.run([_node_or_skip(), str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _two_layers(page: Page, made: list[str], size: int) -> tuple[str, str]:
    """A sprite with its first layer under a new one, "Top"; the first layer's name."""
    name = _sprite_of(page, made, size, size)
    bottom = page.get(f"/api/sprite?file={name}")["layers"][0]["name"]
    page.post("/api/layer", {"file": name, "action": "add", "name": "Top"})
    return name, bottom


def _layer_rows(page: Page, name: str, layer: str, size: int) -> list[list[str]]:
    """The whole layer, read as the page reads it: one /api/pixels call, which the server
    reads in bands when it is over 4,096 pixels."""
    from urllib.parse import quote

    return page.get(f"/api/pixels?file={name}&layer={quote(layer)}&x=0&y=0&w={size}&h={size}&frame=1")["rows"]


def test_shade_on_a_layer_steps_that_layer_s_colours_not_the_ones_shown_from_below(live, made, tmp_path):
    """Shade on Top over a pixel shown from the layer below used to work the new colour out
    from the picture of every layer and write it to Top."""
    _node_or_skip()
    size = 80                                     # 6,400 pixels: the layer is read in two bands
    name, bottom = _two_layers(live, made, size)
    live.post("/api/edit", {"file": name, "frame": 1, "layer": bottom,
                            "pixels": [{"x": 10, "y": 10, "color": RED}]})
    live.post("/api/edit", {"file": name, "frame": 1, "layer": "Top",
                            "pixels": [{"x": 12, "y": 12, "color": "#808080"}]})
    rows = _layer_rows(live, name, "Top", size)
    shown = live.get(f"/api/pixels?file={name}&x=0&y=0&w={size}&h={size}&frame=1")["rows"]

    code = _page_js(*_LAYER_JS) + f"""
const ERASE = "#00000000";
// the colours the sprite uses, as the swatches count them: a darker red and a darker grey
const doc = {{ used: ["#ff0000", "#800000", "#808080", "#404040"] }};
const size = {size}, layer = rowsToBytes({json.dumps(rows)}, size, size);
const picture = rowsToBytes({json.dumps(shown)}, size, size);
const shade = (data) => [[10, 10], [12, 12]].map(([x, y]) => {{
  const now = colourIn(data, size, x, y);
  return now === ERASE || now.length !== 7 ? null : {{ x, y, color: stepShade(now, false) }};
}}).filter(Boolean);
console.log(JSON.stringify({{ layer: shade(layer), picture: shade(picture), read: Boolean(layer) }}));
"""
    shaded = _run_js_file(code, tmp_path)
    assert shaded["read"], "the whole layer came back as a grid the page can read"
    from_picture = [{"x": 10, "y": 10, "color": "#800000"}, {"x": 12, "y": 12, "color": "#404040"}]
    assert shaded["picture"] == from_picture, "from the picture, the red shown below would be shaded onto Top"
    assert shaded["layer"] == [{"x": 12, "y": 12, "color": "#404040"}]

    live.post("/api/edit", {"file": name, "frame": 1, "layer": "Top", "pixels": shaded["layer"]})

    assert live.pixel(name, 12, 12, layer="Top") == "#404040ff"
    assert live.pixel(name, 10, 10, layer="Top") == "#00000000", "Top has nothing where it had nothing"
    assert _layer_rows(live, name, bottom, size)[10][10].lower() == RED + "ff"


def test_a_fill_on_a_layer_covers_that_layer_s_region_whatever_the_others_show(live, made, tmp_path):
    """The fill's region comes from the layer it fills: a wall on the layer below does not
    stop it, a wall on its own layer does."""
    _node_or_skip()
    size = 70                                     # 4,900 pixels, two bands
    name, bottom = _two_layers(live, made, size)
    live.post("/api/edit", {"file": name, "frame": 1, "layer": bottom,
                            "pixels": [{"x": 30, "y": y, "color": RED} for y in range(size)]})
    live.post("/api/edit", {"file": name, "frame": 1, "layer": "Top",
                            "pixels": [{"x": 50, "y": y, "color": BLUE} for y in range(size)]})
    rows = _layer_rows(live, name, "Top", size)

    code = _page_js(*_LAYER_JS) + f"""
const ERASE = "#00000000", size = {size};
const layer = rowsToBytes({json.dumps(rows)}, size, size);
const area = floodArea({{ x: 5, y: 5 }}, layer, size, size, null, 20000);
const pixels = pixelSet(area, {{ size: 1, mirror: false, w: size, h: size, sel: null, dither: false }});
console.log(JSON.stringify(pixels.map(([x, y]) => ({{ x, y, color: "#00ff00" }}))));
"""
    pixels = _run_js_file(code, tmp_path)
    assert len(pixels) == 50 * size

    live.post("/api/edit", {"file": name, "frame": 1, "layer": "Top", "pixels": pixels})

    top = _layer_rows(live, name, "Top", size)
    assert {top[y][x].lower() for y in range(size) for x in range(50)} == {"#00ff00ff"}, \
        "filled up to Top's own wall, through the wall on the layer below"
    assert {top[y][50].lower() for y in range(size)} == {BLUE + "ff"}
    assert {top[y][x].lower() for y in range(size) for x in range(51, size)} == {"#00000000"}
    below = _layer_rows(live, name, bottom, size)
    assert {below[y][30].lower() for y in range(size)} == {RED + "ff"} and below[5][5].lower() == "#00000000"


def _picture(page: Page, name: str) -> list[list[str]]:
    """The frame as the stage shows it: the studio's render, every layer together."""
    import io

    from PIL import Image

    _, data = page.get_bytes(f"/api/preview?file={name}&frame=1&scale=1")
    image = Image.open(io.BytesIO(data)).convert("RGBA")
    return [["#{:02x}{:02x}{:02x}{:02x}".format(*image.getpixel((x, y))) for x in range(image.width)]
            for y in range(image.height)]


def _seen(rows: list[list[str]]) -> list[str]:
    """The first three pixels as a tool works from them: an empty pixel is empty, whatever
    colour it carries."""
    return ["empty" if colour.lower().endswith("00") else colour.lower() for colour in rows[0][:3]]


def test_the_picture_of_a_one_layer_sprite_is_not_its_layer_under_a_cel_s_opacity(live, made):
    """Why the page reads the layer of a sprite with one layer instead of taking the stage's
    picture for it: a cel's opacity, which the sprite's description does not give, scales
    every pixel of the picture. Blend modes, a Background layer and an indexed sprite's
    transparent index leave the picture equal to the layer as a tool sees it."""
    from aseprite_mcp.tools import cels, layers, palette
    from aseprite_mcp.tools import sprite as sprite_tools

    changes = {
        "none": lambda name, layer: None,
        "cel opacity": lambda name, layer: cels.set_cel_opacity(name, layer, 1, 128),
        "layer opacity": lambda name, layer: layers.set_layer_properties(name, layer, opacity=128),
        "hidden": lambda name, layer: layers.set_layer_properties(name, layer, visible=False),
        "multiply": lambda name, layer: layers.set_layer_properties(name, layer, blend_mode="multiply"),
        "background": lambda name, layer: sprite_tools.convert_layer_to_background(name, layer),
        "transparent index": lambda name, layer: (sprite_tools.set_color_mode(name, "indexed"),
                                                  palette.set_transparent_color(name, 1)),
    }
    equal = {}
    for what, change in changes.items():
        name = _sprite_of(live, made, 4, 4)
        live.post("/api/edit", {"file": name, "frame": 1, "pixels": [
            {"x": 0, "y": 0, "color": RED}, {"x": 1, "y": 0, "color": "#00ff0080"},
            {"x": 2, "y": 0, "color": "#2040c0"}]})
        change(name, live.get(f"/api/sprite?file={name}")["layers"][0]["name"])
        info = live.get(f"/api/sprite?file={name}")["layers"]
        assert len(info) == 1
        equal[what] = _seen(_layer_rows(live, name, info[0]["name"], 4)) == _seen(_picture(live, name))
        if what == "cel opacity":
            assert info[0]["opacity"] == 255 and "celOpacity" not in info[0], "the description cannot tell"

    assert equal == {"none": True, "cel opacity": False, "layer opacity": False, "hidden": False,
                     "multiply": True, "background": True, "transparent index": True}


def test_erasing_a_pixel_a_layer_does_not_have_still_makes_an_undo_step(live, made):
    """Why the eraser on a layer it could not read checks the box it covers before writing:
    a write that changes no pixel is still saved and kept as a step Undo would take."""
    name, _ = _two_layers(live, made, 4)
    before = live.get("/api/state")["undo_next"]

    live.post("/api/edit", {"file": name, "frame": 1, "layer": "Top",
                            "pixels": [{"x": 1, "y": 1, "color": "#00000000"}]})

    after = live.get("/api/state")["undo_next"]
    assert before["label"] != after["label"] and after["label"] == "You: draw pixels"
    assert _layer_rows(live, name, "Top", 4)[1][1].lower() == "#00000000"


def test_only_an_rgb_sprite_keeps_the_colour_a_write_sent(live, made):
    """Why the page drops the layer it holds after a write to an indexed or grayscale sprite
    and keeps it on an RGB one: the file keeps the sprite's own colour, not the one sent."""
    from aseprite_mcp.tools import sprite as sprite_tools

    kept = {}
    for mode in ("rgb", "indexed", "grayscale"):
        name = _sprite_of(live, made, 4, 4, (1, 0))          # one red pixel: indexed keeps red
        if mode != "rgb":
            sprite_tools.set_color_mode(name, mode)
        info = live.get(f"/api/sprite?file={name}")
        layer = info["layers"][0]["name"]
        live.post("/api/edit", {"file": name, "frame": 1, "pixels": [
            {"x": 0, "y": 0, "color": "#fe0101"}, {"x": 2, "y": 0, "color": "#00ff0080"}]})
        kept[info["colorMode"]] = [colour.lower() for colour in _layer_rows(live, name, layer, 4)[0][:3]]

    assert kept == {"rgb": ["#fe0101ff", RED + "ff", "#00ff0080"],
                    "indexed": [RED + "ff", RED + "ff", RED + "ff"],
                    "gray": ["#363636ff", "#363636ff", "#b6b6b680"]}, kept


def _tilemap_sprite(page: Page, made: list[str]) -> str:
    """A 16 x 8 sprite with a tilemap layer of 4 px tiles; tile 1 is one red pixel at
    (1, 0), which lands somewhere different in each of the eight ways a tile can lie."""
    from aseprite_mcp.tools import tilemap

    name = f"live_{uuid.uuid4().hex[:10]}.aseprite"
    made.append(name)
    page.post("/api/sprite/new", {"name": name, "width": 4 * TILE, "height": 2 * TILE})
    tilemap.create_tilemap_layer(name, "tiles", TILE, TILE)
    tilemap.add_tile(name, "tiles")
    tilemap.paint_tile_pixels(name, "tiles", 1, [{"x": 1, "y": 0}], color=RED)
    return name


def _red(page: Page, name: str) -> set[tuple[int, int]]:
    rows = page.get(f"/api/pixels?file={name}&x=0&y=0&w={4 * TILE}&h={2 * TILE}&frame=1")["rows"]
    return {(x, y) for y, row in enumerate(rows) for x, colour in enumerate(row)
            if colour.lower() == RED + "ff"}


def test_the_brush_buttons_turn_and_mirror_a_placed_tile_as_the_render_shows(live, made):
    """The rule behind the buttons was worked out from core/tileflags.py, not seen. Each of
    the eight brushes the buttons make (0 to 3 quarter turns clockwise, each with and
    without Flip X) is stamped and rendered, and the red pixel must be where turning and
    mirroring the tile by hand puts it."""
    name = _tilemap_sprite(live, made)
    code = _page_js("flippedTile") + """
const brushes = [];
let f = { x: false, y: false, d: false };
for (let k = 0; k < 4; k++) { brushes.push(f, flippedTile(f, "x")); f = flippedTile(f, "cw"); }
console.log(JSON.stringify(brushes));
"""
    brushes = _run_js(code)
    cells = [{"column": i % 4, "row": i // 4, "index": 1,
              "flip_x": b["x"], "flip_y": b["y"], "flip_d": b["d"]} for i, b in enumerate(brushes)]

    live.post("/api/tiles", {"file": name, "layer": "tiles", "frame": 1, "cells": cells})

    expected = set()
    for i in range(8):
        x, y = 1, 0
        for _ in range(i // 2):                  # a quarter turn clockwise, by hand
            x, y = TILE - 1 - y, x
        if i % 2:                                # then Flip X
            x = TILE - 1 - x
        expected.add(((i % 4) * TILE + x, (i // 4) * TILE + y))
    assert len({(x % TILE, y % TILE) for x, y in expected}) == 8, "eight different orientations"
    assert _red(live, name) == expected
    live.post("/api/undo", {})
    assert _red(live, name) == set(), "the whole stamp was one undo step"


def test_tiles_are_stamped_erased_and_picked_through_the_page_routes(live, made):
    name = _tilemap_sprite(live, made)
    info = live.get(f"/api/sprite?file={name}")
    tiles_layer = next(layer for layer in info["layers"] if layer["name"] == "tiles")
    assert (tiles_layer["isTilemap"], tiles_layer["tileWidth"], tiles_layer["tileCount"]) == (True, TILE, 2)

    live.post("/api/tiles", {"file": name, "layer": "tiles", "frame": 1, "cells": [
        {"column": 0, "row": 0, "index": 1, "flip_x": True},
        {"column": 1, "row": 1, "index": 1, "flip_y": True, "flip_d": True}]})
    def cell(column, row):
        return live.get(f"/api/tilemap?file={name}&layer=tiles&frame=1&column={column}&row={row}")

    assert cell(0, 0) == {"inside": True, "index": 1, "flip_x": True, "flip_y": False, "flip_d": False}
    assert cell(1, 1) == {"inside": True, "index": 1, "flip_x": False, "flip_y": True, "flip_d": True}
    assert cell(1, 0) == {"inside": True, "index": 0, "flip_x": False, "flip_y": False, "flip_d": False}
    assert cell(9, 0) == {"inside": False}, "past the map's edge"

    done = live.post("/api/tiles", {"file": name, "layer": "tiles", "frame": 1, "cells": [
        {"column": 0, "row": 0, "index": 0}, {"column": 9, "row": 0, "index": 1}]})
    said = json.loads(done["text"])
    assert (said["placed"], said["skipped"]) == (1, 1)
    assert cell(0, 0)["index"] == 0

    kind, strip = live.get_bytes(f"/api/tileset?file={name}&layer=tiles")
    assert kind == "image/png"
    with Image.open(io.BytesIO(strip)) as picture:
        assert picture.size == (2 * TILE, TILE)
        assert picture.convert("RGBA").getpixel((TILE + 1, 0)) == (255, 0, 0, 255)


def test_a_tile_made_from_a_selection_is_one_undo_step_in_the_file(live, made):
    name = _tilemap_sprite(live, made)
    rows = [["#0000ffff"] * TILE for _ in range(TILE)]
    rows[0][0] = "#00000000"

    done = live.post("/api/tile/new", {"file": name, "layer": "tiles", "frame": 1, "rows": rows})

    assert json.loads(done["text"])["index"] == 2
    _, strip = live.get_bytes(f"/api/tileset?file={name}&layer=tiles")
    with Image.open(io.BytesIO(strip)) as picture:
        tile = picture.convert("RGBA")
        assert picture.size == (3 * TILE, TILE)
        assert tile.getpixel((2 * TILE, 0))[3] == 0
        assert tile.getpixel((2 * TILE + 1, 0)) == (0, 0, 255, 255)
    live.post("/api/undo", {})
    layers = live.get(f"/api/sprite?file={name}")["layers"]
    assert next(layer for layer in layers if layer["name"] == "tiles")["tileCount"] == 2


# ---- the gradient and the magic wand ----------------------------------------------------

_GRADIENT_JS = ("hex", "rgbOf", "bayer", "selectedIn", "gradientColours", "gradientPixels", "gradientRegion")


def test_a_gradient_on_an_indexed_sprite_is_only_palette_colours_in_the_file(live, made, tmp_path):
    """The page bands an indexed sprite's gradient in the nearest palette colours, so what it
    sends is what the file keeps: nothing is remapped on the way in."""
    from aseprite_mcp.tools import palette
    from aseprite_mcp.tools import sprite as sprite_tools

    _node_or_skip()
    name = _sprite_of(live, made, 24, 6)
    sprite_tools.set_color_mode(name, "indexed")
    palette.set_palette(name, ["#000000", "#1a1c2c", "#5d275d", "#b13e53", "#ef7d57", "#ffcd75", "#f4f4f4"])
    info = live.get(f"/api/sprite?file={name}")
    assert info["colorMode"] == "indexed"
    colours = [str(colour).lower() for colour in info["palette"]]

    code = _page_js(*_GRADIENT_JS) + f"""
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const STEPS_MAX = {_page_number("STEPS_MAX")};
const bands = gradientColours("#101020", "#ffffff", 6, {json.dumps(colours)});
const region = gradientRegion(24, 6, {{ x: 2, y: 1, w: 20, h: 4 }}, 4096);
const pixels = [...gradientPixels(region, {{ x: 2, y: 1 }}, {{ x: 21, y: 4 }}, bands, 4)]
  .map(([key, color]) => {{ const [x, y] = key.split(",").map(Number); return {{ x, y, color }}; }});
console.log(JSON.stringify({{ bands, pixels }}));
"""
    made_by_page = _run_js_file(code, tmp_path)
    bands, pixels = made_by_page["bands"], made_by_page["pixels"]
    opaque = {colour[:7] for colour in colours if colour.endswith("ff") or len(colour) == 7}
    assert len(bands) >= 3 and set(bands) <= opaque, bands
    assert len(pixels) == 80

    live.post("/api/edit", {"file": name, "frame": 1, "pixels": pixels})

    from urllib.parse import quote

    layer = quote(info["layers"][0]["name"])
    rows = live.get(f"/api/pixels?file={name}&layer={layer}&x=0&y=0&w=24&h=6&frame=1")["rows"]
    kept = {(p["x"], p["y"]): rows[p["y"]][p["x"]].lower() for p in pixels}
    assert all(kept[(p["x"], p["y"])] == p["color"] + "ff" for p in pixels), "kept as sent"
    assert {colour[:7] for colour in kept.values()} <= opaque
    assert len(set(kept.values())) >= 3, "banded, not one colour"
    assert rows[0][0].lower().endswith("00") and rows[5][23].lower().endswith("00"), "outside left alone"


_WAND_JS = ("hex", "colourIn", "putColour", "rowsToBytes", "selectedIn", "floodArea", "trimmed",
            "areaSelection", "combineSelections", "rootOf", "stillSelected", "eraseSelection")


def test_a_wand_selection_then_delete_erases_exactly_the_wand_s_pixels_in_the_file(live, made, tmp_path):
    """The wand's region read from the layer, made into the page's mask selection and then
    erased by the page's own Delete (`eraseSelection`, which the Delete key calls; the key
    map test holds that). Only the write line is stood in for: it runs the page's plan when
    its turn comes and the test sends what the plan gives, as `store` does. Only those
    pixels go, in one undo step."""
    _node_or_skip()
    size = 12
    name = _sprite_of(live, made, size, size)
    ell = [(2, 2), (2, 3), (2, 4), (3, 4), (4, 4)]
    live.post("/api/edit", {"file": name, "frame": 1, "pixels": [
        *({"x": x, "y": y, "color": RED} for x, y in ell),
        {"x": 5, "y": 5, "color": RED},                    # touches the L only at a corner
        {"x": 9, "y": 2, "color": RED},                    # elsewhere
        {"x": 3, "y": 3, "color": BLUE}]})
    layer = live.get(f"/api/sprite?file={name}")["layers"][0]["name"]
    rows = _layer_rows(live, name, layer, size)

    code = _page_js(*_WAND_JS) + f"""
const ERASE = "#00000000", size = {size};
const data = rowsToBytes({json.dumps(rows)}, size, size);
const area = floodArea({{ x: 2, y: 2 }}, data, size, size, null, 65536, {{ tolerance: 0, eight: false }});
const s = combineSelections(null, areaSelection(area), "replace", 65536);
const sel = {{ rect: s }}, lineage = new WeakMap(), lines = [];
const canEdit = () => true, pixelLayer = () => true, targetNow = () => ({{ frame: 1 }});
const dropCarry = () => {{}};                      // no transform under way
const lineWrite = (target, plan) => {{ lines.push(plan()); return Promise.resolve(); }};
eraseSelection();
const pixels = [...lines[0].pixels].map(([key, color]) => {{
  const [x, y] = key.split(",").map(Number); return {{ x, y, color }}; }});
console.log(JSON.stringify({{ mask: Boolean(s.mask), lines: lines.length, pixels }}));
"""
    wand = _run_js_file(code, tmp_path)
    assert wand["mask"] is True and wand["lines"] == 1
    assert sorted((p["x"], p["y"]) for p in wand["pixels"]) == sorted(ell)

    live.post("/api/edit", {"file": name, "frame": 1, "pixels": wand["pixels"]})

    after = _layer_rows(live, name, layer, size)
    for x, y in ell:
        assert after[y][x].lower().endswith("00"), (x, y)
    assert after[5][5].lower() == RED + "ff" and after[2][9].lower() == RED + "ff"
    assert after[3][3].lower() == BLUE + "ff", "inside the box, outside the wand's mask"
    live.post("/api/undo", {})
    undone = _layer_rows(live, name, layer, size)
    assert all(undone[y][x].lower() == RED + "ff" for x, y in ell), "one undo step puts it back"


# --- the undo history kept in the workspace --------------------------------------------


@contextlib.contextmanager
def _studio_on(demo, workspace: Path):
    """One run of the studio on `workspace` with the history kept there, as a start does."""
    from aseprite_mcp.studio.history import DurableCheckpoints

    session = Session(lambda: demo.ScriptedClaude([]), review_passes=0,
                      checkpoints=DurableCheckpoints.open(workspace))
    server = make_server(session, keys=demo.NoKeychain(), check_key=lambda _key: keys.KEY_OK)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Page(server)
    finally:
        session.stop()
        server.shutdown()
        server.server_close()
        thread.join(30)


@pytest.fixture
def own_workspace(tmp_path, monkeypatch):
    """A workspace of this test's own, so its `.studio/undo` is nobody else's."""
    workspace = tmp_path / "ws"
    (workspace / ".studio").mkdir(parents=True)
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(workspace))
    return workspace.resolve()


def test_undo_and_redo_work_after_the_studio_is_closed_and_opened_again(demo, own_workspace):
    name = "kept.aseprite"
    with _studio_on(demo, own_workspace) as page:
        page.post("/api/sprite/new", {"name": name, "width": SIZE, "height": SIZE})
        page.stroke(name, 5, 6, RED)

    with _studio_on(demo, own_workspace) as page:
        state = page.get("/api/state")
        assert state["can_undo"] and state["undo_kept"] and state["undo_note"] is None
        page.post("/api/undo", {})
        assert page.pixel(name, 5, 6) == "#00000000"

    with _studio_on(demo, own_workspace) as page:
        assert page.get("/api/state")["can_redo"]
        page.post("/api/redo", {})
        assert page.pixel(name, 5, 6) == RED + "ff"
        page.post("/api/undo", {})
        page.stroke(name, 1, 1, BLUE)
        assert page.get("/api/state")["can_redo"] is False, "a new write ends the redo list"

    with _studio_on(demo, own_workspace) as page:
        assert page.get("/api/state")["can_redo"] is False


def test_a_sprite_changed_outside_the_studio_is_undone_only_when_confirmed(demo, own_workspace):
    from aseprite_mcp.studio import toolbox

    name = "outside.aseprite"
    with _studio_on(demo, own_workspace) as page:
        page.post("/api/sprite/new", {"name": name, "width": SIZE, "height": SIZE})
        page.stroke(name, 5, 6, RED)

    # Another program (here the tool itself, not through the studio) edits the sprite.
    outside = toolbox.call("draw_pixels", {"filename": name, "color": BLUE,
                                            "pixels": [{"x": 2, "y": 2}]})
    assert not outside.is_error

    with _studio_on(demo, own_workspace) as page:
        code, said = page.refused("/api/undo", {})
        assert code == 409 and "changed outside the studio since this step" in said
        assert page.pixel(name, 2, 2) == BLUE + "ff", "nothing moved"

        page.post("/api/undo", {"force": True})
        assert page.pixel(name, 5, 6) == "#00000000" and page.pixel(name, 2, 2) == "#00000000"

        page.post("/api/redo", {})
        assert page.pixel(name, 2, 2) == BLUE + "ff", "the outside edit is recoverable"
        assert page.pixel(name, 5, 6) == RED + "ff"
