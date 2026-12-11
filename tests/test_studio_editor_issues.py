"""The studio editor's write line and layer shortcut: issues 304, 306 and 307.

The page-side tests run the whole of `studio.js` under node through the harness in
`test_studio_js.py`; the file-side tests read cel opacity straight from an .aseprite file.
Tests marked `pure` run in the pure tier; the one without the marker needs Aseprite.
"""

from __future__ import annotations

import struct

import pytest

from aseprite_mcp.core import asefile
from test_studio_js import _canvas, _run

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
