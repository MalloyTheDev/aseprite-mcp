"""The studio editor's write line and layer shortcut: issues 304, 306 and 307.

The page-side tests run the whole of `studio.js` under node through the harness in
`test_studio_js.py`; the file-side tests read cel opacity straight from an .aseprite file.
Tests marked `pure` run in the pure tier; the one without the marker needs Aseprite.
"""

from __future__ import annotations

import struct

import pytest

from aseprite_mcp.core import asefile
from test_studio_js import _LAYER, _TILEMAP, _canvas, _run

# --- 307: the stage stands in for the layer only when the cels are fully opaque -------

_BIG_ONE_LAYER = """
doc.file = "big.aseprite"; doc.w = 300; doc.h = 300;
doc.layers = [{ name: "Layer 1", isGroup: false, isVisible: true, opacity: 255 }];
"""


@pytest.mark.pure
@pytest.mark.parametrize(("opaque", "shortcut"), [("false", False), ("true", True),
                                                   ("undefined", False)])
def test_the_stage_stands_in_for_the_layer_only_when_its_cels_are_opaque(tmp_path, opaque, shortcut):
    """Issue 307: a cel at opacity 128 makes the flattened picture differ from the
    layer's own pixels, so the shortcut is not taken; an unknown answer is a no."""
    got = _run(_BIG_ONE_LAYER + f"doc.celsOpaque = {opaque};\n"
               "return { one: oneLayer(), off: shadeOff() };", tmp_path)
    assert got == {"one": shortcut, "off": not shortcut}


def _chunk(kind: int, data: bytes) -> bytes:
    return struct.pack("<IH", 6 + len(data), kind) + data


def _frame(chunks: list[bytes]) -> bytes:
    body = b"".join(chunks)
    return struct.pack("<IHHHHI", 16 + len(body), 0xF1FA, len(chunks), 100, 0, len(chunks)) + body


def _cel(opacity: int) -> bytes:
    # layer index, x, y, opacity, cel type 0 (raw), z-index, 5 reserved, then 1x1 RGBA.
    return _chunk(0x2005, struct.pack("<HhhBHh5xHH", 0, 0, 0, opacity, 0, 0, 1, 1) + b"\0\0\0\0")


def _file(frames: list[bytes]) -> bytes:
    body = b"".join(frames)
    head = struct.pack("<IHHHHH", 128 + len(body), 0xA5E0, len(frames), 300, 300, 32)
    return head + b"\0" * (128 - len(head)) + body


@pytest.mark.pure
def test_the_lowest_cel_opacity_is_read_from_the_file(tmp_path):
    path = tmp_path / "a.aseprite"
    path.write_bytes(_file([_frame([_cel(255)]), _frame([_chunk(0x2004, b"x"), _cel(128)])]))
    assert asefile.lowest_cel_opacity(path) == 128

    path.write_bytes(_file([_frame([_cel(255)]), _frame([])]))
    assert asefile.lowest_cel_opacity(path) == 255

    path.write_bytes(_file([_frame([])]))
    assert asefile.lowest_cel_opacity(path) == 255, "no cel blends nothing"


@pytest.mark.pure
@pytest.mark.parametrize("broken", [
    b"not an aseprite file",
    "truncated",
    "chunk too small",
    "frame magic",
])
def test_a_file_that_cannot_be_walked_gives_no_answer(tmp_path, broken):
    good = _file([_frame([_cel(255)])])
    if broken == "truncated":
        data = good[:-8]
    elif broken == "chunk too small":
        data = good[:128 + 16] + struct.pack("<IH", 2, 0x2005) + good[128 + 22:]
    elif broken == "frame magic":
        data = good[:128 + 4] + b"\0\0" + good[128 + 6:]
    else:
        data = broken
    path = tmp_path / "a.aseprite"
    path.write_bytes(data)
    assert asefile.lowest_cel_opacity(path) is None
    assert asefile.lowest_cel_opacity(tmp_path / "missing.aseprite") is None


def test_a_cel_set_to_half_opacity_is_read_back_from_a_file_aseprite_wrote(tmp_path, monkeypatch):
    """The walk agrees with Aseprite's own files, not only with hand-built ones."""
    from aseprite_mcp.tools import cels, sprite

    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path))
    sprite.create_sprite("big.aseprite", width=300, height=300)
    from aseprite_mcp.tools import drawing

    drawing.draw_rectangle("big.aseprite", 0, 0, 10, 10, color="#ff0000", filled=True)
    assert asefile.lowest_cel_opacity(tmp_path / "big.aseprite") == 255
    cels.set_cel_opacity("big.aseprite", layer="Layer 1", frame=1, opacity=128)
    assert asefile.lowest_cel_opacity(tmp_path / "big.aseprite") == 128


# --- 304: a write that never gets an answer does not hold the line ---------------------

_WRITES = """
doc.file = "a.aseprite"; doc.frame = 1; doc.layer = "Layer 1"; doc.w = 16; doc.h = 16;
doc.buf = { getContext: () => ({ clearRect() {}, fillRect() {},
                                  getImageData: () => ({ data: [0, 0, 0, 0] }) }) };
const said = [];
toast = (text, bad) => { if (bad) said.push(text); };
let answered = 0;
T.route("/api/edit", (q) => {
  if (q.body.pixels[0].x === 1) return new Promise(() => {});      // never answers
  answered += 1;
  return { status: 200, body: {} };
});
const writes = () => T.requests.filter((r) => r.path.startsWith("/api/edit")).length;
"""


@pytest.mark.pure
def test_a_write_that_is_never_answered_gives_way_to_the_writes_behind_it(tmp_path):
    """Issue 304: past a bound longer than the server's own Aseprite timeout the write
    counts as failed, the line moves on, and one message says so."""
    seen = _run(_WRITES + """
commit(new Map([["1,1", "#ff0000ff"]]));
commit(new Map([["2,2", "#00ff00ff"]]));
await T.settle();
const before = { writes: writes(), said: said.length };
const bound = T.pending().findIndex((t) => t.ms === callBound());
await T.fire(bound);
await T.settle();
return { before, bound, after: writes(), answered, said, unsaved: app.unsaved };
""", tmp_path)

    assert seen["before"] == {"writes": 1, "said": 0}, "the second write waits behind the first"
    assert seen["bound"] >= 0, "the first write has a bound waiting"
    assert seen["after"] == 2 and seen["answered"] == 1
    assert len(seen["said"]) == 1 and "did not answer" in seen["said"][0]
    assert "read again" not in seen["said"][0], "no claim of a read that may not happen"
    assert seen["unsaved"] is True


@pytest.mark.pure
def test_the_bound_outlasts_the_servers_own_timeout(tmp_path):
    seen = _run("""
const first = callBound();
takeServerTimeout(600);
takeServerTimeout("not a number"); takeServerTimeout(-1);
return { first, later: callBound() };
""", tmp_path)
    assert seen["first"] > 90 * 1000 * 2
    assert seen["later"] > 600 * 1000 * 2


# --- 306: a stroke worked out on top of a refused write is not sent as computed -----------

_TWO_SHADES = """
const canvas = sprite(16, 16);
canvas.ctx.fillStyle = "#808080"; canvas.ctx.fillRect(1, 1, 1, 1);
doc.used = ["#c0c0c0", "#808080", "#404040", "#202020"];
doc.usedFor = doc.file + "|" + doc.frame + "|" + doc.version;
const said = [];
toast = (text, bad) => { if (bad) said.push(text); };
const held = T.deferred();
let first = true;
T.route("/api/edit", async () => {
  if (!first) return { status: 200, body: {} };
  first = false;
  await held.promise;
  return { status: REFUSED, body: { error: "busy" } };
});
pen.tool = "shade";
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));     // reads the layer first
await T.settle();
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));     // shade once: held
await T.settle();
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));     // again, on top of it
await T.settle();
const queued = edits().length;
held.go();
await T.settle(); await T.settle();
return { queued, edits: edits().map((e) => e.body.pixels.map((p) => p.color)), said };
"""


@pytest.mark.pure
def test_a_shade_worked_out_on_a_refused_write_is_not_sent(tmp_path):
    """Issue 306: the second stroke was worked out from the first one's pixels; once the
    first is refused, the second is dropped with a message instead of sent as computed."""
    seen = _run(_canvas(_TWO_SHADES.replace("REFUSED", "409")), tmp_path)

    assert seen["queued"] == 1, "the second waits behind the first"
    assert len(seen["edits"]) == 1, seen["edits"]
    assert len(seen["said"]) == 2, seen["said"]
    assert "not saved" in seen["said"][0]
    assert "was not saved" in seen["said"][1] and "Draw it again" in seen["said"][1]


@pytest.mark.pure
def test_a_shade_worked_out_on_an_accepted_write_is_sent(tmp_path):
    seen = _run(_canvas(_TWO_SHADES.replace("REFUSED", "200")), tmp_path)

    assert len(seen["edits"]) == 2 and seen["said"] == []
    assert seen["edits"][0] != seen["edits"][1], "the second steps on from the first"


def test_the_sprite_route_says_whether_every_cel_is_opaque(tmp_path, monkeypatch):
    """What the page's shortcut rests on (307) comes from the file through the route: a
    server that always answered "opaque" would let a half-opacity cel through."""
    import json as _json

    from aseprite_mcp.tools import cels, drawing, sprite
    from test_studio import _http, _serve, _session

    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path))
    sprite.create_sprite("half.aseprite", width=300, height=300)
    drawing.draw_rectangle("half.aseprite", 0, 0, 10, 10, color="#ff0000", filled=True)
    sprite.create_sprite("full.aseprite", width=300, height=300)
    drawing.draw_rectangle("full.aseprite", 0, 0, 10, 10, color="#ff0000", filled=True)
    cels.set_cel_opacity("half.aseprite", layer="Layer 1", frame=1, opacity=128)
    session, _ = _session(tmp_path)
    server = _serve(session)
    try:
        said = {name: _json.loads(_http(server, f"/api/sprite?file={name}")[1])
                for name in ("half.aseprite", "full.aseprite")}
    finally:
        server.shutdown()
        server.server_close()
    assert said["half.aseprite"]["cels_opaque"] is False
    assert said["full.aseprite"]["cels_opaque"] is True
    assert "path" not in said["half.aseprite"]


@pytest.mark.pure
def test_a_frame_that_counts_its_chunks_in_the_old_field_is_walked_too(tmp_path):
    """The frame header's chunk count is a DWORD that may be 0, and then the old WORD
    count stands; a cel counted only there is still read."""
    chunks = [_cel(255), _cel(64)]
    body = b"".join(chunks)
    old_only = struct.pack("<IHHHHI", 16 + len(body), 0xF1FA, len(chunks), 100, 0, 0) + body
    path = tmp_path / "old.aseprite"
    path.write_bytes(_file([old_only]))
    assert asefile.lowest_cel_opacity(path) == 64


# --- 303: a change made to the open file outside the studio is noticed ----------------

# The file's layer lives in `file`; every read and write answers with its stamp, which
# moves with each change, and a write whose `expect` is not the current stamp is refused
# as the server refuses it. `reopen` stands in for reading the sprite again: it puts the
# file's pixels on the stage, as the read would.
_OUTSIDE = """
const canvas = sprite(16, 16);
const file = new Map([["1,1", "START"]]);
let stamp = 1;
const paintStage = () => {
  canvas.ctx.clearRect(0, 0, 16, 16);
  for (const [k, c] of file) {
    const [x, y] = k.split(",").map(Number);
    canvas.ctx.fillStyle = c; canvas.ctx.fillRect(x, y, 1, 1);
  }
};
paintStage();
doc.used = ["#c0c0c0", "#808080", "#404040", "#202020"];
doc.usedFor = doc.file + "|" + doc.frame + "|" + doc.version;
const reopened = [];
reopen = async (name) => {
  reopened.push(name); rereading.delete(name); paintStage();
  doc.version += 1; doc.shown.version = doc.version;
  doc.usedFor = doc.file + "|" + doc.frame + "|" + doc.version;
};
const said = [];
toast = (text) => said.push(text);
T.route("/api/pixels", (q) => {
  const p = new URLSearchParams(q.path.split("?")[1]);
  const w = +p.get("w"), h = +p.get("h");
  const rows = Array.from({ length: h }, (_, y) => Array.from({ length: w }, (_, x) => {
    const c = file.get(x + "," + y); return c ? c + "ff" : "#00000000"; }));
  return { status: 200, body: { rows, stamp: "s" + stamp } };
});
T.route("/api/stamp", () => ({ status: 200, body: { stamp: "s" + stamp } }));
T.route("/api/edit", (q) => {
  if (q.body.expect !== undefined && q.body.expect !== "s" + stamp)
    return { status: 409, body: { error: "changed outside", stale: true, stamp: "s" + stamp } };
  for (const px of q.body.pixels) file.set(px.x + "," + px.y, px.color.slice(0, 7));
  stamp += 1;
  return { status: 200, body: { text: "{}", file: q.body.file, stamp: "s" + stamp } };
});
const shadeOnce = async () => {
  fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));
  await T.settle();
};
"""


def _shade_from(start: str, change: str) -> dict:
    return _OUTSIDE.replace("START", start) + change


_SHADE_AFTER = """
pen.tool = "shade";
await shadeOnce();                    // the first press reads the layer
const heldStamp = stamps.get("a.aseprite");
CHANGE
await shadeOnce();                    // reads again if the buffer was dropped
if (!edits().length) await shadeOnce();
return { heldStamp, reopened, said,
         edits: edits().map((e) => [e.body.pixels.map((p) => p.color), e.body.expect]),
         stamp: stamps.get("a.aseprite"), file: file.get("1,1") };
"""


@pytest.mark.pure
def test_focus_after_an_outside_change_drops_the_layer_and_the_next_shade_uses_the_new_pixels(tmp_path):
    """The issue's acceptance: the file changes behind the page, the window gets focus,
    the held layer is dropped and the sprite read again, and Shade then works from the
    pixels the file has now: the same stroke as on a page that had read them first."""
    change = """
file.set("1,1", "#404040"); stamp += 7;         // saved from Aseprite meanwhile
onWindow("focus", {});
await T.settle();
"""
    seen = _run(_canvas(_shade_from("#808080", _SHADE_AFTER.replace("CHANGE", change))), tmp_path)
    fresh = _run(_canvas(_shade_from("#404040", _SHADE_AFTER.replace("CHANGE", ""))), tmp_path)
    stale = _run(_canvas(_shade_from("#808080", _SHADE_AFTER.replace("CHANGE", ""))), tmp_path)

    assert seen["heldStamp"] == "s1"
    assert seen["reopened"] == ["a.aseprite"]
    assert any("changed outside the studio" in text for text in seen["said"]), seen["said"]
    assert len(seen["edits"]) == 1
    colours, expect = seen["edits"][0]
    assert colours == fresh["edits"][0][0], "worked out from the file's new pixels"
    assert colours != stale["edits"][0][0], "not from the pixels held before"
    assert expect == "s8", "sent with the stamp read afresh"


@pytest.mark.pure
def test_focus_while_a_stroke_is_under_way_does_nothing(tmp_path):
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
stamps.set("a.aseprite", "s1");
fire("pointerdown", over(5, 5));
stamp += 3;
onWindow("focus", {});
await T.settle();
const asked = T.requests.filter((r) => r.path.startsWith("/api/stamp")).length;
const during = reopened.length;
return { asked, during, on: drag.on };
"""), tmp_path)
    assert seen == {"asked": 0, "during": 0, "on": True}


@pytest.mark.pure
def test_focus_with_the_file_unchanged_reads_nothing_again(tmp_path):
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
stamps.set("a.aseprite", "s1");
onWindow("focus", {});
await T.settle();
return { asked: T.requests.filter((r) => r.path.startsWith("/api/stamp")).length, reopened };
"""), tmp_path)
    assert seen == {"asked": 1, "reopened": []}


@pytest.mark.pure
def test_three_strokes_queued_behind_each_other_are_all_accepted(tmp_path):
    """Each is sent with the stamp the one before it was answered with, inside the line,
    so the page's own writes never look like a change from outside."""
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
stamps.set("a.aseprite", "s1");
const gate = T.deferred();
let held = true;
T.route("/api/edit", async (q) => {
  if (held) { held = false; await gate.promise; }
  if (q.body.expect !== "s" + stamp) return { status: 409, body: { error: "changed outside", stale: true } };
  stamp += 1;
  return { status: 200, body: { text: "{}", stamp: "s" + stamp } };
});
for (const x of [3, 5, 7]) { fire("pointerdown", over(x, 3)); fire("pointerup", over(x, 3)); }
await T.settle();
gate.go();
await T.settle(); await T.settle();
return { expects: edits().map((e) => e.body.expect), refused: said.filter((t) => /not saved/.test(t)),
         stamp: stamps.get("a.aseprite") };
"""), tmp_path)
    assert seen["expects"] == ["s1", "s2", "s3"]
    assert seen["refused"] == [] and seen["stamp"] == "s4"


@pytest.mark.pure
def test_a_write_refused_as_changed_outside_reads_the_sprite_again(tmp_path):
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
stamps.set("a.aseprite", "s0");                    // older than the file
fire("pointerdown", over(4, 4)); fire("pointerup", over(4, 4));
await T.settle(); await T.settle();
return { reopened, said, held: stamps.has("a.aseprite"), layer: lay.data === null };
"""), tmp_path)
    assert seen["reopened"] == ["a.aseprite"]
    assert len(seen["said"]) == 1 and "changed outside" in seen["said"][0], "one message, the server's"
    assert seen["held"] is False and seen["layer"] is True


@pytest.mark.pure
def test_a_turn_of_claudes_forgets_every_stamp_and_none_is_taken_while_it_runs(tmp_path):
    """A stamp read part way through a turn may be older than its last write; the next
    stroke would then be refused wrongly. With none held, it is sent without one."""
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
stamps.set("a.aseprite", "s1");
setBusy(true);
const cleared = stamps.size;
noteStamp("a.aseprite", { stamp: "s5" });
const during = stamps.size;
setBusy(false);
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
fire("pointerdown", over(6, 6)); fire("pointerup", over(6, 6));
await T.settle();
return { cleared, during, expect: edits()[0].body.expect === undefined,
         refused: said.filter((t) => /not saved/.test(t)) };
"""), tmp_path)
    assert seen == {"cleared": 0, "during": 0, "expect": True, "refused": []}


@pytest.mark.pure
def test_a_write_answered_too_late_forgets_the_stamp_rather_than_keep_a_wrong_one(tmp_path):
    """Issue 304's late answer: the write may or may not have landed, so the stamp held
    could be right or wrong. It is forgotten: the next stroke goes without one and is not
    refused for a change the page itself may have made."""
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
stamps.set("a.aseprite", "s1");
const never = T.deferred();
let first = true;
T.route("/api/edit", async (q) => {
  if (first) { first = false; await never.promise; }
  return { status: 200, body: { text: "{}", stamp: "s9" } };
});
fire("pointerdown", over(2, 2)); fire("pointerup", over(2, 2));
await T.settle();
const bound = T.pending().findIndex((t) => t.ms === callBound());
await T.fire(bound);
await T.settle();
const after = stamps.has("a.aseprite");
doc.shown.version = doc.version;                  // the frame read again, as the page does
fire("pointerdown", over(3, 3)); fire("pointerup", over(3, 3));
await T.settle();
return { bound, after, second: edits()[1].body.expect === undefined, stamp: stamps.get("a.aseprite") };
"""), tmp_path)
    assert seen["bound"] >= 0
    assert seen["after"] is False and seen["second"] is True
    assert seen["stamp"] == "s9", "the next answer gives a stamp to hold again"


# ---- round 13: what each answer does to the stamps held ---------------------------------


@pytest.mark.pure
def test_undo_forgets_every_stamp_held_and_takes_those_of_the_files_it_put_back(tmp_path):
    seen = _run(_LAYER + """
reopen = async () => {}; refresh = async () => {};
stamps.set("a.aseprite", "s1"); stamps.set("b.aseprite", "s2");
T.route("/api/undo", () => ({ status: 200, body: { restored: ["a.aseprite"], removed: [],
                                                   stamps: { "a.aseprite": "s7" } } }));
await undo(); await T.settle();
return { a: stamps.get("a.aseprite") || null, b: stamps.has("b.aseprite") };
""", tmp_path)
    assert seen == {"a": "s7", "b": False}


@pytest.mark.pure
def test_a_stroke_started_while_the_focus_question_is_out_is_not_read_over(tmp_path):
    """The second idle check, after the answer: a stroke under way makes it moot."""
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
stamps.set("a.aseprite", "s1");
const out = T.deferred();
T.route("/api/stamp", async () => {
  await out.promise; return { status: 200, body: { stamp: "s" + stamp } };
});
stamp += 3;
onWindow("focus", {});
await T.settle();
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
fire("pointerdown", over(5, 5));
out.go();
await T.settle();
return { reopened, on: drag.on };
"""), tmp_path)
    assert seen == {"reopened": [], "on": True}


@pytest.mark.pure
def test_a_layer_read_that_finds_another_stamp_reads_the_sprite_again(tmp_path):
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
stamps.set("a.aseprite", "s1");
stamp = 4;                                         // saved elsewhere, no focus event
pen.tool = "shade";
await shadeOnce();
return { reopened, said, held: stamps.get("a.aseprite") || null };
"""), tmp_path)
    assert seen["reopened"] == ["a.aseprite"]
    assert any("changed outside the studio" in text for text in seen["said"])


@pytest.mark.pure
@pytest.mark.parametrize("status, kept", [(200, "s9"), (400, None)], ids=["done", "failed"])
def test_a_manual_action_holds_its_answers_stamp_or_forgets_on_failure(tmp_path, status, kept):
    seen = _run(_LAYER + f"""
reopen = async () => {{}}; refresh = async () => {{}}; toast = () => {{}};
stamps.set("a.aseprite", "s1");
T.route("/api/layer", () => ({{ status: {status}, body: {{ text: "{{}}", error: "no", stamp: "s9" }} }}));
await layerAction({{ action: "add", name: "New" }});
await T.settle();
return {{ held: stamps.get("a.aseprite") || null }};
""", tmp_path)
    assert seen == {"held": kept}


@pytest.mark.pure
def test_claudes_pixel_change_takes_a_fresh_stamp_in_the_line(tmp_path):
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
stamps.set("a.aseprite", "s0");
stamp = 6;
redrawPixels(new Set());
await T.settle();
return { held: stamps.get("a.aseprite") || null };
"""), tmp_path)
    assert seen == {"held": "s6"}


@pytest.mark.pure
@pytest.mark.parametrize("status, kept", [(200, "s5"), (400, None)], ids=["made", "pixels failed"])
def test_a_new_tile_holds_its_answers_stamp_or_forgets_when_it_stopped_part_way(tmp_path, status, kept):
    seen = _run(_LAYER + f"""
reopen = async () => {{}}; refresh = async () => {{}}; toast = () => {{}};
doc.layers = [{{ name: "Layer 1" }},
              {{ name: "ground", isTilemap: true, tileWidth: 2, tileHeight: 2, tileCount: 2 }}];
stamps.set("a.aseprite", "s1");
T.route("/api/tile/new", () => ({{ status: {status},
  body: {{ text: '{{"index": 2}}', error: "paint_tile_pixels refused", stamp: "s5" }} }}));
await makeTile(); await T.settle();
const asked = T.requests.find((r) => r.path === "/api/tile/new");
return {{ expect: asked.body.expect, held: stamps.get("a.aseprite") || null }};
""", tmp_path)
    assert seen == {"expect": "s1", "held": kept}


@pytest.mark.pure
def test_placed_tiles_refused_as_changed_outside_read_the_sprite_again(tmp_path):
    seen = _run(_TILEMAP + """
const reopened = [];
reopen = async (name) => { reopened.push(name); rereading.delete(name); };
toast = () => {};
stamps.set("a.aseprite", "s1");
T.route("/api/tiles", () => ({ status: 409, body: { error: "changed outside", stale: true } }));
pen.tool = "pencil";
press(4, 4);
endStroke();
await T.settle();
return { reopened, held: stamps.has("a.aseprite"), expect: sent()[0].body.expect };
""", tmp_path)
    assert seen == {"reopened": ["a.aseprite"], "held": False, "expect": "s1"}


# ---- low (8): no stamp is adopted over pixels read before it ---------------------------


@pytest.mark.pure
def test_focus_with_no_stamp_held_reads_the_sprite_again_rather_than_adopt_one(tmp_path):
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
stamps.clear();
onWindow("focus", {});
await T.settle();
return { asked: T.requests.filter((r) => r.path.startsWith("/api/stamp")).length, reopened, said };
"""), tmp_path)
    assert seen == {"asked": 0, "reopened": ["a.aseprite"], "said": []}


@pytest.mark.pure
def test_strokes_between_a_stale_refusal_and_the_read_again_are_refused_not_sent(tmp_path):
    """With the stamp forgotten, nothing on the server would stop them, and they were
    drawn on pixels the file no longer has. Once the sprite is read, strokes go again."""
    seen = _run(_canvas(_OUTSIDE.replace("START", "#808080") + """
const hold = T.deferred();
reopen = async (name) => {
  reopened.push(name); await hold.promise; rereading.delete(name);
  paintStage(); doc.version += 1; doc.shown.version = doc.version;
};
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
stamps.set("a.aseprite", "s0");                    // older than the file
fire("pointerdown", over(4, 4)); fire("pointerup", over(4, 4));
await T.settle();
doc.shown.version = doc.version;                  // the stage current, so the stroke is drawn
fire("pointerdown", over(9, 9)); fire("pointerup", over(9, 9));
await T.settle();
changedOutside("a.aseprite");                      // found again (a read, a focus) meanwhile
await T.settle();
const during = edits().length;
hold.go();
await T.settle();
fire("pointerdown", over(11, 11)); fire("pointerup", over(11, 11));
await T.settle();
return { during, after: edits().length, reopened, said };
"""), tmp_path)
    assert seen["during"] == 1, "the second stroke was not sent"
    assert seen["after"] == 2 and seen["reopened"] == ["a.aseprite"]
    assert any("being read again" in text for text in seen["said"]), seen["said"]


@pytest.mark.pure
def test_tiles_placed_while_the_sprite_is_being_read_again_are_not_sent(tmp_path):
    seen = _run(_TILEMAP + """
const said = [];
toast = (text) => said.push(text);
rereading.add("a.aseprite");
pen.tool = "pencil";
press(4, 4);
endStroke();
await T.settle();
return { sent: sent().length, said };
""", tmp_path)
    assert seen["sent"] == 0 and any("being read again" in text for text in seen["said"])


@pytest.mark.pure
def test_a_new_tile_asked_while_the_sprite_is_being_read_again_is_not_made(tmp_path):
    seen = _run(_LAYER + """
reopen = async () => {}; refresh = async () => {};
const said = [];
toast = (text) => said.push(text);
doc.layers = [{ name: "Layer 1" },
              { name: "ground", isTilemap: true, tileWidth: 2, tileHeight: 2, tileCount: 2 }];
rereading.add("a.aseprite");
await makeTile(); await T.settle();
return { asked: T.requests.filter((r) => r.path === "/api/tile/new").length, said };
""", tmp_path)
    assert seen["asked"] == 0 and any("being read again" in text for text in seen["said"])


@pytest.mark.pure
def test_reading_the_sprite_again_lets_strokes_go_again(tmp_path):
    """The real openFile ends the wait, whether the read succeeded or not."""
    seen = _run(_LAYER + """
let ok = true;
T.route("/api/sprite", () => ok
  ? { status: 200, body: { width: 16, height: 16, frames: [{ duration: 0.1 }],
                           layers: [{ name: "Layer 1" }], stamp: "s3" } }
  : { status: 400, body: { error: "gone" } });
toast = () => {};
rereading.add("a.aseprite");
await openFile("a.aseprite", true).catch(() => {});
const afterRead = rereading.has("a.aseprite");
ok = false;
rereading.add("a.aseprite");
await openFile("a.aseprite", true).catch(() => {});
return { afterRead, afterFailure: rereading.has("a.aseprite") };
""", tmp_path)
    assert seen == {"afterRead": False, "afterFailure": False}
