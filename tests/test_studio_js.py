"""Behavioural tests for the studio page's own JavaScript, run under node.

`tests/test_studio.py` pulls single functions out of `studio.js` by name. This module
loads the WHOLE page script instead, into a `vm` context whose browser globals are a
small fake, so a test can call a real page function (`turnSelection`, `refresh`) and
watch what it does to the network, the timers and the page's own state.

How the harness works:
  1. A fresh node process per scenario reads `studio.js` from disk (nothing is cached,
     and nothing depends on line numbers), and runs it in a `vm` context.
  2. The context gets a fake `document`, `window`, `fetch`, timers, `sessionStorage`
     and `Image`. Any element or method the page touches that is not spelled out is a
     permissive stub (a Proxy that can be called, indexed and awaited), so a function
     the page gains later does not need the fake to change.
  3. `fetch` is scripted per scenario and logged. Timers are recorded, never run, so a
     test decides when a pending one fires (`T.fire()`); `T.settle()` drains microtasks.
  4. The page's `start()` finds no session token and stops at once, so nothing else is
     in flight when the scenario begins.
  5. Top-level `const`/`let` bindings of the page (`turn`, `app`, `doc`, `sel`) are
     visible to the scenario, because both run in the one context. The scenario is a
     JS async body whose returned value is printed as JSON.

Set STUDIO_JS_UNDER_TEST to a path to run the same tests against another copy of the
script, which is how each test was shown to fail when the behaviour it guards is broken.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.pure

_STATIC = pathlib.Path(__file__).resolve().parent.parent / "src" / "aseprite_mcp" / "studio" / "static"
_PAGE = _STATIC / "studio.js"

_HARNESS = r"""
const vm = require("vm");
const fs = require("fs");
const [, , scriptPath, scenarioPath] = process.argv;
const scenario = fs.readFileSync(scenarioPath, "utf8");

// A stand-in for anything the page touches that the scenario does not care about: it can
// be called, indexed, iterated and assigned to, and it is not "thenable", so awaiting it
// does not hang. Numeric use reads as 0 and string use as "". A value assigned to one
// reads back (`.value`, `.onclick`, `.returnValue`), and `addEventListener` keeps its
// handlers in `listeners`, so a test can call what the page wired to an element.
function stub(listeners = {}) {
  const target = function () {};
  const store = new Map();
  const self = new Proxy(target, {
    get(_, key) {
      if (key === "then") return undefined;
      if (store.has(key)) return store.get(key);
      if (key === "addEventListener") {
        return (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); };
      }
      if (key === Symbol.toPrimitive) return (hint) => (hint === "string" ? "" : 0);
      if (key === Symbol.iterator) return function* () {};
      if (key === "length") return 0;
      if (key === "children") return [];
      if (key === "classList" || key === "style" || key === "dataset") return stub();
      return stub();
    },
    set(_, key, value) { store.set(key, value); return true; },
    apply() { return stub(); },
    construct() { return stub(); },
  });
  return self;
}

const requests = [];     // every fetch: { path, method, body }
const timers = new Map(); // pending fake timers: id -> { fn, ms }
let nextTimer = 1;
const routes = [];       // [prefix, handler(request) -> {status, body} | Promise of it]
const elements = new Map();   // one stub per id, so `$("view")` is the same element each time
const handlers = new Map();   // id -> { type: [fn] } from addEventListener
function element(id) {
  if (!elements.has(id)) {
    const listeners = {};
    handlers.set(id, listeners);
    elements.set(id, stub(listeners));
  }
  return elements.get(id);
}

const sandbox = {
  console,
  URLSearchParams,
  location: { search: "", href: "http://localhost/" },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  history: stub(),
  document: new Proxy({
    body: stub(), createElement: () => stub(), getElementById: element, querySelectorAll: () => [],
  }, {
    get: (target, key) => (key in target ? target[key] : stub()),
  }),
  Image: function () { return stub(); },
  requestAnimationFrame: () => 0,
  cancelAnimationFrame() {},
  setTimeout(fn, ms) { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
  clearTimeout(id) { timers.delete(id); },
  setInterval(fn, ms) { const id = nextTimer++; timers.set(id, { fn, ms, every: true }); return id; },
  clearInterval(id) { timers.delete(id); },
  addEventListener() {},
  removeEventListener() {},
  fetch(path, options = {}) {
    const request = {
      path: String(path), method: options.method || "GET",
      body: options.body ? JSON.parse(options.body) : undefined,
    };
    requests.push(request);
    const route = routes.find(([prefix]) => request.path.startsWith(prefix));
    const answer = route ? route[1](request) : { status: 200, body: {} };
    return Promise.resolve(answer).then((got) => {
      if (got && got.reject) throw new Error(got.reject);
      return { ok: got.status >= 200 && got.status < 300, status: got.status, json: async () => got.body };
    });
  },
  // Scenario helpers, all under `T` so they cannot collide with a name the page declares.
  T: {
  requests,
  listeners: (id, type) => (handlers.get(id) || {})[type] || [],
  route: (prefix, handler) => { routes.unshift([prefix, handler]); },
  pending: () => [...timers.values()].map((t) => ({ ms: t.ms, every: Boolean(t.every) })),
  fire: async (index) => {      // does nothing when no timer is pending, so the assertions speak first
    const entry = [...timers.entries()][index];
    if (!entry) return;
    timers.delete(entry[0]);
    await entry[1].fn();
  },
  settle: async () => { for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve)); },
  deferred: () => {
    let go;
    const promise = new Promise((resolve) => { go = resolve; });
    return { promise, go };
  },
  },
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

const source = fs.readFileSync(scriptPath, "utf8");
const context = vm.createContext(sandbox);
// A browser class the page starts using later (Path2D, ResizeObserver...) gets a stub
// instead of a ReferenceError: every `new Name(` the page spells out and the context
// does not already have is defined here.
for (const [, name] of source.matchAll(/\bnew\s+([A-Z]\w*)\s*\(/g)) {
  if (vm.runInContext(`typeof ${name}`, context) === "undefined") {
    sandbox[name] = function () { return stub(); };
  }
}
for (const name of ["matchMedia", "getComputedStyle"]) sandbox[name] = () => stub();
new vm.Script(source, { filename: "studio.js" }).runInContext(context);

(async () => {
  await sandbox.T.settle();                // let start() run to its end
  sandbox.T.requests.length = 0;
  const run = new vm.Script("(async () => {" + scenario + "\n})()", { filename: "scenario.js" });
  const out = await run.runInContext(context);
  process.stdout.write(JSON.stringify(out === undefined ? null : out));
})().catch((problem) => {
  process.stderr.write(String((problem && problem.stack) || problem));
  process.exit(1);
});
"""


def _run(scenario: str, tmp_path: pathlib.Path):
    """Run `scenario` (the body of an async JS function) against the page; return what it
    returned, decoded from JSON. Skips without node, like the other node tests."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed, so the page's own functions cannot be run")
    page = pathlib.Path(os.environ.get("STUDIO_JS_UNDER_TEST") or _PAGE)
    harness = tmp_path / "harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")
    body = tmp_path / "scenario.js"
    body.write_text(scenario, encoding="utf-8")
    done = subprocess.run([node, str(harness), str(page), str(body)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# What the page needs to believe it has a sprite open with a selection on it.
_READY_TO_TURN = """
doc.file = "a.aseprite"; doc.frame = 1; doc.layer = "Layer 1"; doc.w = 16; doc.h = 16;
const stage = () => { doc.buf = { getContext: () => ({ clearRect() {}, fillRect() {} }) }; };
stage();      // a finished write reloads the frame, which the fake cannot draw, so tests stage again
sel.rect = { x: 2, y: 2, w: 2, h: 2 };
T.route("/api/pixels", async () => {
  await gate.promise;
  return { status: 200, body: { rows: [["#ff0000ff", "#00000000"], ["#00000000", "#00ff00ff"]] } };
});
T.route("/api/edit", () => ({ status: 200, body: {} }));
"""


def _counts(extra: str = ""):
    return ("const reads = () => T.requests.filter((r) => r.path.startsWith('/api/pixels')).length;"
            "const writes = () => T.requests.filter((r) => r.path.startsWith('/api/edit')).length;" + extra)








_STATE_FAILS = """
T.route("/api/state", () => failure);
"""


@pytest.mark.parametrize("failure", [
    "({ status: 500, body: { error: 'down' } })",
    "({ reject: 'connection refused' })",
], ids=["server error", "no answer"])
def test_a_failed_state_request_while_the_key_is_being_checked_arms_the_poll_again(tmp_path, failure):
    seen = _run(f"const failure = {failure};" + _STATE_FAILS + """
app.state = { key: { check: "checking", source: "environment" } };
const answer = await refresh();
const armed = T.pending().filter((t) => t.ms === 2000 && !t.every).length;
// The timer must call refresh again, not just exist.
await T.fire(0);
await T.settle();
return { answer, armed, asks: T.requests.filter((r) => r.path === "/api/state").length,
         armedAgain: T.pending().filter((t) => t.ms === 2000).length };
""", tmp_path)

    assert seen["answer"] is None
    assert seen["armed"] == 1
    assert seen["asks"] == 2              # the first, and the one the poll made
    assert seen["armedAgain"] == 1        # it keeps going while the check is still running


def test_one_failed_state_request_does_not_stack_a_second_poll(tmp_path):
    seen = _run(_STATE_FAILS.replace("failure", "({ status: 500, body: {} })") + """
app.state = { key: { check: "checking", source: "environment" } };
await refresh();
await refresh();
return T.pending().filter((t) => t.ms === 2000).length;
""", tmp_path)

    assert seen == 1


def test_a_failed_state_request_arms_no_poll_when_no_key_check_is_running(tmp_path):
    seen = _run(_STATE_FAILS.replace("failure", "({ status: 500, body: {} })") + """
app.state = { key: { check: "ok", source: "environment" } };
await refresh();
const settled = T.pending().length;
app.state = null;
await refresh();
return { settled, none: T.pending().length };
""", tmp_path)

    assert seen == {"settled": 0, "none": 0}


# ---- the selection under a drag, a refused write and an open dialog -------------------

# A pointer event over canvas pixel (x, y): the fake view has a zero-size box, so the page's
# origin is the canvas centred on it, at zoom 8.
_POINTER = """
const over = (x, y) => ({ pointerId: 1, button: 0, altKey: false, shiftKey: false,
  clientX: x * 8 - doc.w * 4 + 4, clientY: y * 8 - doc.h * 4 + 4 });
const press = (x, y) => T.listeners("view", "pointerdown").forEach((fn) => fn(over(x, y)));
const slide = (x, y) => T.listeners("view", "pointermove").forEach((fn) => fn(over(x, y)));
const release = (x, y) => T.listeners("view", "pointerup").forEach((fn) => fn(over(x, y)));
"""




# A fake layer the routes read and write, so a scenario checks what the file ends up
# holding and not only how many requests were made. `layer` maps "x,y" to a colour; the
# page reads it through /api/pixels and writes it through /api/edit. `gate` holds every
# read until it is let go, so a scenario can start a second change while the first is
# still in flight; `editStatus` makes the server refuse (or accept) every write.
_LAYER = """
const layer = new Map([["2,2", "#ff0000ff"], ["3,3", "#00ff00ff"]]);
doc.file = "a.aseprite"; doc.frame = 1; doc.layer = "Layer 1"; doc.w = 16; doc.h = 16;
const stage = () => { doc.buf = { getContext: () => ({
  clearRect() {}, fillRect() {}, getImageData: () => ({ data: [0, 0, 0, 0] }) }) }; };
stage();
sel.rect = { x: 2, y: 2, w: 2, h: 2 };
let gate = T.deferred(); gate.go();
let editStatus = 200;
T.route("/api/pixels", async (q) => {
  // The server reads the layer when the request arrives, then the answer waits for the
  // gate: a write that lands in between does not change what this read already saw.
  const p = new URLSearchParams(q.path.split("?")[1]);
  const x0 = +p.get("x"), y0 = +p.get("y"), w = +p.get("w"), h = +p.get("h");
  const rows = Array.from({ length: h }, (_, y) => Array.from({ length: w },
    (_, x) => layer.get((x0 + x) + "," + (y0 + y)) || "#00000000"));
  await gate.promise;
  return { status: 200, body: { rows } };
});
T.route("/api/edit", (q) => {
  if (editStatus !== 200) return { status: editStatus, body: { error: "busy" } };
  for (const p of q.body.pixels) {
    if (p.color === "#00000000") layer.delete(p.x + "," + p.y);
    else layer.set(p.x + "," + p.y, p.color.length === 7 ? p.color + "ff" : p.color);
  }
  return { status: 200, body: {} };
});
const picture = () => Object.fromEntries([...layer].sort());
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/pixels")).length;
const writes = () => T.requests.filter((r) => r.path.startsWith("/api/edit")).length;
"""

# A 150 by 150 selection is under the 65,536 a selection may hold, but writing it back is
# 22,500 pixels, which is over the 20,000 one write may carry, so the page refuses it.
_TOO_BIG_TO_WRITE = """
doc.file = "a.aseprite"; doc.frame = 1; doc.layer = "Layer 1"; doc.w = 200; doc.h = 200;
doc.buf = { getContext: () => ({ clearRect() {}, fillRect() {} }) };
const row = Array.from({ length: 150 }, () => "#ff0000ff");

T.route("/api/pixels", () => ({ status: 200, body: { rows: Array.from({ length: 150 }, () => row) } }));
T.route("/api/edit", () => ({ status: 200, body: {} }));
const edits = () => T.requests.filter((r) => r.path.startsWith("/api/edit")).length;
"""


@pytest.mark.parametrize("change", ['moveSelection(1, 0)', 'turnSelection("cw")'], ids=["move", "turn"])
def test_a_change_whose_write_is_refused_leaves_the_selection_where_it_was(tmp_path, change):
    seen = _run(_TOO_BIG_TO_WRITE + f"""
sel.rect = {{ x: 10, y: 10, w: 150, h: 150 }};
const was = sel.rect;
await {change};
await T.settle();
return {{ same: sel.rect === was, at: [sel.rect.x, sel.rect.y], edits: edits() }};
""", tmp_path)

    assert seen == {"same": True, "at": [10, 10], "edits": 0}


def test_a_change_whose_write_is_accepted_moves_the_selection(tmp_path):
    """The other half of the pair above: without it, a selection that never moved would pass."""
    seen = _run("const gate = T.deferred(); gate.go();" + _READY_TO_TURN + """
await moveSelection(1, 0);
await T.settle();
return [sel.rect.x, sel.rect.y];
""", tmp_path)

    assert seen == [3, 2]


def test_the_scale_dialog_changes_nothing_when_the_selection_changed_while_it_was_open(tmp_path):
    seen = _run("const gate = T.deferred(); gate.go();" + _READY_TO_TURN + _counts() + """
const dialog = $("scaledlg");
$("selscale").onclick();                    // opens the dialog on the selection as it is now
sel.rect = { x: 5, y: 5, w: 2, h: 2 };      // Claude's turn changes it underneath
$("selw").value = "4"; $("selh").value = "4";
dialog.returnValue = "ok";
await dialog.onclose();
await T.settle();
return { reads: reads(), writes: writes(), rect: sel.rect };
""", tmp_path)

    assert seen == {"reads": 0, "writes": 0, "rect": {"x": 5, "y": 5, "w": 2, "h": 2}}


def test_the_scale_dialog_scales_the_selection_it_was_opened_on(tmp_path):
    """Without this, a dialog that never did anything would pass the test above."""
    seen = _run("const gate = T.deferred(); gate.go();" + _READY_TO_TURN + _counts() + """
const dialog = $("scaledlg");
$("selscale").onclick();
$("selw").value = "4"; $("selh").value = "4";
dialog.returnValue = "ok";
await dialog.onclose();
await T.settle();
return { reads: reads(), writes: writes() };
""", tmp_path)

    assert seen == {"reads": 1, "writes": 1}


def test_the_rotate_dialog_changes_nothing_when_the_selection_changed_while_it_was_open(tmp_path):
    seen = _run("const gate = T.deferred(); gate.go();" + _READY_TO_TURN + _counts() + """
const asking = $("selturn").onclick();
$("askvalue").value = "30";
sel.rect = { x: 5, y: 5, w: 2, h: 2 };
$("askdlg").returnValue = "ok";
$("askdlg").onclose();
await asking;
await T.settle();
return { reads: reads(), writes: writes() };
""", tmp_path)

    assert seen == {"reads": 0, "writes": 0}


def test_the_rotate_dialog_turns_the_selection_it_was_opened_on(tmp_path):
    seen = _run("const gate = T.deferred(); gate.go();" + _READY_TO_TURN + _counts() + """
const asking = $("selturn").onclick();
$("askvalue").value = "90";
$("askdlg").returnValue = "ok";
$("askdlg").onclose();
await asking;
await T.settle();
return { reads: reads(), writes: writes() };
""", tmp_path)

    assert seen == {"reads": 1, "writes": 1}


# ---- tilemap stamping -----------------------------------------------------------------

# A 64 by 64 canvas on a tilemap layer of 8 by 8 tiles (an 8 by 8 grid of cells), tile 2
# chosen. `endStroke()` is called directly to end a drag, as the page does on release.
_TILEMAP = _POINTER + """
doc.file = "a.aseprite"; doc.frame = 1; doc.layer = "Tiles"; doc.w = 64; doc.h = 64;
doc.layers = [{ name: "Tiles", isTilemap: true, tileWidth: 8, tileHeight: 8, tileCount: 4 }];
doc.buf = { getContext: () => ({
  save() {}, restore() {}, clearRect() {}, translate() {}, scale() {}, transform() {},
  drawImage() {}, fillRect() {}, getImageData: () => ({ data: [0, 0, 0, 0] }),
}) };
tiles.pick = 2;
T.route("/api/tiles", () => ({ status: 200, body: { text: "{}" } }));
T.route("/api/tileset", () => ({ status: 404, body: { error: "no strip in the fake" } }));
const move = (x, y) => T.listeners("view", "pointermove").forEach((fn) => fn(over(x, y)));
const sent = () => T.requests.filter((r) => r.path === "/api/tiles");
const cellKeys = (body) => body.cells.map((c) => c.column + "," + c.row).sort();
"""


@pytest.mark.parametrize("stops, cells", [
    ([(4, 4)], ["0,0"]),
    ([(4, 4), (28, 4), (12, 4)], ["0,0", "1,0", "2,0", "3,0"]),
    ([(4, 4), (20, 20)], ["0,0", "1,1", "2,2"]),
], ids=["a click", "a drag along a row, back over a cell", "a diagonal drag"])
def test_a_stamp_drag_sends_one_request_with_each_cell_it_crossed_once(tmp_path, stops, cells):
    seen = _run(_TILEMAP + f"""
const stops = {json.dumps(stops)};
pen.tool = "pencil";
press(...stops[0]);
for (const stop of stops.slice(1)) move(...stop);
endStroke();
await T.settle();
const body = sent().length ? sent()[0].body : null;
return {{ requests: sent().length, cells: body && cellKeys(body),
         tiles: body && [...new Set(body.cells.map((c) => c.index))],
         layer: body && body.layer }};
""", tmp_path)

    assert seen["requests"] == 1
    assert seen["cells"] == sorted(cells)
    assert seen["tiles"] == [2] and seen["layer"] == "Tiles"


@pytest.mark.parametrize("tool, button", [("eraser", 0), ("pencil", 2)],
                         ids=["the eraser", "the right button"])
def test_erasing_places_tile_zero_with_no_flips_whatever_the_brush_holds(tmp_path, tool, button):
    seen = _run(_TILEMAP + f"""
tiles.flips = {{ x: true, y: true, d: true }};       // a brush that is mirrored and turned
pen.tool = "{tool}";
T.listeners("view", "pointerdown").forEach((fn) => fn({{ ...over(4, 4), button: {button} }}));
move(20, 4);
endStroke();
await T.settle();
return {{ requests: sent().length, cells: sent()[0] && sent()[0].body.cells }};
""", tmp_path)

    assert seen["requests"] == 1
    assert [c["column"] for c in seen["cells"]] == [0, 1, 2]
    assert all(c["index"] == 0 and not (c["flip_x"] or c["flip_y"] or c["flip_d"]) for c in seen["cells"])


def test_the_brush_turn_goes_round_four_states_and_stamps_what_it_shows(tmp_path):
    """Aseprite swaps axes first, then mirrors: a clockwise quarter is x' = not y, y' = x,
    d' = not d, so the brush is back where it began after four."""
    seen = _run(_TILEMAP + """
const state = () => [tiles.flips.x, tiles.flips.y, tiles.flips.d].map(Number).join("");
const states = [state()];
for (let i = 0; i < 4; i++) { $("tileturn").onclick(); states.push(state()); }
$("tileturn").onclick();                             // one turn, then stamp with it
pen.tool = "pencil";
press(4, 4);
endStroke();
await T.settle();
const c = sent()[0].body.cells[0];
return { states, stamped: [c.flip_x, c.flip_y, c.flip_d].map(Number).join("") };
""", tmp_path)

    assert seen["states"] == ["000", "101", "110", "011", "000"]
    assert seen["stamped"] == "101"


def test_mirroring_the_brush_toggles_one_axis_and_leaves_the_others(tmp_path):
    seen = _run(_TILEMAP + """
const state = () => [tiles.flips.x, tiles.flips.y, tiles.flips.d].map(Number).join("");
$("tileflipx").onclick(); const x = state();
$("tileflipy").onclick(); const xy = state();
$("tileflipx").onclick(); const y = state();
return { x, xy, y };
""", tmp_path)

    assert seen == {"x": "100", "xy": "110", "y": "010"}


# ---- every selection change is one read and one write, in order -----------------------

_RED_GREEN = {"2,2": "#ff0000ff", "3,3": "#00ff00ff"}


def test_two_flips_fired_back_to_back_each_read_what_the_one_before_wrote(tmp_path):
    """A held Shift+H repeats. The second flip must see the first's result, so two flips
    leave the picture as it began; two reads of the same stale pixels would leave one."""
    seen = _run(_LAYER + """
gate = T.deferred();
const first = turnSelection("h"), second = turnSelection("h");
await T.settle();
const readsWhileHeld = reads();                    // only the first has read so far
gate.go();
await Promise.all([first, second]); await T.settle();
const twice = picture(), counts = { reads: reads(), writes: writes() };
stage();
// Two quarter turns of a box that is not square: the second turns the box the first left.
layer.clear(); layer.set("2,2", "#ff0000ff"); layer.set("4,2", "#0000ffff");
sel.rect = { x: 2, y: 2, w: 3, h: 1 };
const a = turnSelection("cw"), b = turnSelection("cw");
await Promise.all([a, b]); await T.settle();
return { readsWhileHeld, counts, twice, half: picture(), rect: sel.rect };
""", tmp_path)

    assert seen["readsWhileHeld"] == 1
    assert seen["counts"] == {"reads": 2, "writes": 2}
    assert seen["twice"] == _RED_GREEN
    assert seen["half"] == {"2,2": "#0000ffff", "4,2": "#ff0000ff"}   # turned 180 degrees
    assert seen["rect"] == {"x": 2, "y": 2, "w": 3, "h": 1}


def test_a_paste_made_during_a_turn_lands_after_it(tmp_path):
    seen = _run(_LAYER + """
gate = T.deferred();
sel.clip = { rows: [["#0000ffff", "#0000ffff"], ["#0000ffff", "#0000ffff"]], mask: null, x: 2, y: 2 };
const turning = turnSelection("h");
await T.settle();
const pasting = pasteSelection();
await T.settle();
gate.go();
await Promise.all([turning, pasting]); await T.settle();
return picture();
""", tmp_path)

    # The paste is the last word: all four cells are the pasted blue, none of the flipped pair.
    assert seen == {"2,2": "#0000ffff", "2,3": "#0000ffff", "3,2": "#0000ffff", "3,3": "#0000ffff"}


def test_a_delete_made_during_a_turn_finds_the_turned_pixels_and_takes_them_all(tmp_path):
    seen = _run(_LAYER + """
gate = T.deferred();
const turning = turnSelection("h");
await T.settle();
const erasing = eraseSelection();                  // Delete pressed while the flip is reading
gate.go();
await Promise.all([turning, erasing]); await T.settle();
return picture();
""", tmp_path)

    assert seen == {}


def test_a_drag_move_and_a_copy_made_during_a_turn_act_on_the_turned_pixels(tmp_path):
    seen = _run(_LAYER + _POINTER + """
pen.tool = "select";
gate = T.deferred();
const turning = turnSelection("h");
await T.settle();
const copying = copySelection();
press(2, 2);
const dragging = drag.on;
slide(7, 2);
release(7, 2);
gate.go();
await Promise.all([turning, copying]); await T.settle(); await T.settle();
return { dragging, picture: picture(), rect: sel.rect, clip: sel.clip && sel.clip.rows };
""", tmp_path)

    assert seen["dragging"] is True                  # a drag is no longer refused; it waits its turn
    # Flipped (red to 3,2 and green to 2,3), then moved five to the right.
    assert seen["picture"] == {"8,2": "#ff0000ff", "7,3": "#00ff00ff"}
    assert seen["rect"] == {"x": 7, "y": 2, "w": 2, "h": 2}
    # The copy was ahead of the move and behind the flip: the flipped pixels, not the original.
    assert seen["clip"] == [["#00000000", "#ff0000ff"], ["#00ff00ff", "#00000000"]]


def test_a_write_the_server_refuses_changes_neither_the_selection_nor_the_picture(tmp_path):
    """A 409 from /api/edit: a move, a turn and a paste do nothing on the page, and the same
    paste afterwards, accepted, selects what it put down."""
    seen = _run(_LAYER + """
editStatus = 409;
const was = sel.rect;
await moveSelection(5, 0); await T.settle(); stage();
const afterMove = sel.rect === was;
await turnSelection("cw"); await T.settle(); stage();
const afterTurn = sel.rect === was;
sel.clip = { rows: [["#0000ffff"]], mask: null, x: 9, y: 9 };
await pasteSelection(); await T.settle(); stage();
const afterPaste = sel.rect === was;
const refusedPicture = picture();
sel.rect = null;
await pasteSelection(); await T.settle(); stage();
const noneAfterPaste = sel.rect;
editStatus = 200;
sel.rect = was;
await pasteSelection(); await T.settle(); stage();
return { afterMove, afterTurn, afterPaste, refusedPicture, noneAfterPaste,
         writes: writes(), accepted: sel.rect, picture: picture() };
""", tmp_path)

    assert seen["afterMove"] and seen["afterTurn"] and seen["afterPaste"]
    assert seen["refusedPicture"] == _RED_GREEN      # nothing was written
    assert seen["noneAfterPaste"] is None            # a refused paste selects nothing
    assert seen["writes"] == 5                       # four refused attempts, one accepted
    assert seen["accepted"] == {"x": 2, "y": 2, "w": 1, "h": 1}
    assert seen["picture"] == {"2,2": "#0000ffff", "3,3": "#00ff00ff"}


def test_a_failed_read_writes_nothing_and_the_next_change_still_goes_through(tmp_path):
    seen = _run(_LAYER + """
T.route("/api/pixels", () => ({ status: 500, body: { error: "no" } }));
await turnSelection("h"); await T.settle();
const failed = { writes: writes(), picture: picture(), rect: sel.rect };
T.route("/api/pixels", async (q) => {
  const p = new URLSearchParams(q.path.split("?")[1]);
  return { status: 200, body: { rows: [[layer.get("2,2") || "#00000000", "#00000000"],
                                       ["#00000000", layer.get("3,3") || "#00000000"]] } };
});
stage();
await turnSelection("h"); await T.settle();
return { failed, picture: picture() };
""", tmp_path)

    assert seen["failed"] == {"writes": 0, "picture": _RED_GREEN, "rect": {"x": 2, "y": 2, "w": 2, "h": 2}}
    assert seen["picture"] == {"3,2": "#ff0000ff", "2,3": "#00ff00ff"}


# ---- tilemap layers: the brush on wide tiles, and a tile that could not be made ----------


def test_a_swapped_brush_loses_its_swap_on_a_layer_whose_tiles_are_not_square(tmp_path):
    seen = _run(_LAYER + """
doc.layers = [{ name: "square", isTilemap: true, tileWidth: 8, tileHeight: 8, tileCount: 3 },
              { name: "wide", isTilemap: true, tileWidth: 16, tileHeight: 8, tileCount: 3 }];
T.route("/api/tileset", () => ({ status: 500, body: { error: "no strip in the fake" } }));
doc.layer = "square";
tiles.flips = { x: true, y: false, d: true };
await showTiles();
const onSquare = { ...tiles.flips };
doc.layer = "wide";
await showTiles();
return { onSquare, onWide: { ...tiles.flips } };
""", tmp_path)

    assert seen["onSquare"] == {"x": True, "y": False, "d": True}    # a square tile keeps it
    assert seen["onWide"] == {"x": True, "y": False, "d": False}     # a wide one cannot swap axes


def test_a_new_tile_that_failed_after_it_was_added_refreshes_the_page_state(tmp_path):
    """The tile exists and its pixels do not, so the sprite and the undo state are read again."""
    seen = _run(_LAYER + """
doc.layers = [{ name: "Layer 1" },
              { name: "ground", isTilemap: true, tileWidth: 2, tileHeight: 2, tileCount: 2 }];
T.route("/api/state", () => ({ status: 500, body: { error: "not in the fake" } }));
T.route("/api/tile/new", () => ({ status: 400, body: { error: "paint_tile_pixels refused" } }));
await makeTile(); await T.settle();
const after = T.requests.map((r) => r.path.split("?")[0]);
const made = after.indexOf("/api/tile/new");
return { made: made >= 0, read: after.slice(0, made).includes("/api/pixels"), then: after.slice(made + 1) };
""", tmp_path)

    assert seen["made"] and seen["read"]                 # it read the pixels, then asked for the tile
    assert "/api/state" in seen["then"] and "/api/sprite" in seen["then"]


# ---- a paste on a replaced selection, undo and the chat list ---------------------------


def test_a_paste_asked_on_a_selection_that_was_then_replaced_is_dropped(tmp_path):
    seen = _run(_LAYER + """
gate = T.deferred();
sel.clip = { rows: [["#0000ffff"]], mask: null, x: 9, y: 9 };
const turning = turnSelection("h");          // holds the line on its read
await T.settle();
const pasting = pasteSelection();            // asked on A = (2, 2, 2, 2)
const b = { x: 10, y: 10, w: 3, h: 3 };
sel.rect = b;                                // the person draws selection B
gate.go();
await Promise.all([turning, pasting]); await T.settle();
const dropped = { picture: picture(), keptB: sel.rect === b, writes: writes() };
stage();
sel.rect = null;
await pasteSelection(); await T.settle();    // asked with no selection: still lands
return { dropped, none: { picture: picture(), rect: sel.rect } };
""", tmp_path)

    # Only the flip wrote: nothing blue anywhere, and B is still the selection.
    assert seen["dropped"] == {"picture": {"3,2": "#ff0000ff", "2,3": "#00ff00ff"},
                               "keptB": True, "writes": 1}
    # With no selection the paste goes where the copy came from, and selects what it put down.
    assert seen["none"]["picture"]["9,9"] == "#0000ffff"
    assert seen["none"]["rect"] == {"x": 9, "y": 9, "w": 1, "h": 1}


# What the page reads on every refresh, answered so nothing crashes, and DOM nodes that
# remember what was put in them (the harness's stubs forget a list's rows).
_PAGE_STATE = """
T.route("/api/state", () => ({ status: 503, body: { error: "not in this scenario" } }));
T.route("/api/sprites", () => ({ status: 200, body: { files: [] } }));
T.route("/api/transcript", () => ({ status: 200, body: { events: [] } }));
const made = [];
document.createElement = (tag) => {
  const node = { tag, children: [], className: "", textContent: "", disabled: false, type: "",
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; } };
  made.push(node);
  return node;
};
const posts = () => T.requests.filter((r) => r.method === "POST").map((r) => [r.path, r.body]);
const asked = [];
let answer = true;
window.confirm = (text) => { asked.push(text); return answer; };
"""


def test_undo_of_a_file_changed_outside_asks_first_and_only_a_yes_resends_with_force(tmp_path):
    seen = _run(_PAGE_STATE + """
T.route("/api/undo", (q) => {
  if (!q.body.force) return { status: 409, body: { outside: true, files: ["a.aseprite"],
    error: "a.aseprite was changed outside the studio since this step." } };
  return { status: 200, body: { restored: ["a.aseprite"], removed: [] } };
});
answer = false;
await undo(); await T.settle();
const declined = { posts: posts().filter(([p]) => p === "/api/undo"), asked: asked.slice() };
T.requests.length = 0; asked.length = 0;
answer = true;
await undo(); await T.settle();
const accepted = { posts: posts().filter(([p]) => p === "/api/undo"), asked: asked.length };
// A plain refusal (not `outside`) is not asked about: it is shown as before.
T.route("/api/redo", () => ({ status: 409, body: { error: "a turn is running" } }));
asked.length = 0; T.requests.length = 0;
await redo(); await T.settle();
return { declined, accepted, plainAsked: asked.length,
         redoPosts: posts().filter(([p]) => p === "/api/redo").length };
""", tmp_path)

    # Declined: one request, no force, and the person was shown the server's words.
    assert seen["declined"]["posts"] == [["/api/undo", {}]]
    assert len(seen["declined"]["asked"]) == 1
    assert "changed outside the studio" in seen["declined"]["asked"][0]
    # Accepted: the same request again, now with force.
    assert seen["accepted"] == {"posts": [["/api/undo", {}], ["/api/undo", {"force": True}]], "asked": 1}
    assert seen["plainAsked"] == 0 and seen["redoPosts"] == 1


def test_the_undo_and_redo_buttons_say_whose_step_they_act_on_and_the_page_note_says_why(tmp_path):
    seen = _run(_PAGE_STATE + """
const state = { conversation: { id: "c-aaaaaaaaaaaa", note: null }, undo_note: null };
const own = stepTitle("Undo", { label: "Claude: draw a sword", conversation: "c-aaaaaaaaaaaa" },
                      state, "default");
const other = stepTitle("Undo", { label: "You: fill", conversation: "c-bbbbbbbbbbbb" }, state, "default");
const none = stepTitle("Redo", null, state, "default");
showPageNote(state);
const quiet = { hidden: $("pagenote").hidden, text: $("pagenote").textContent };
showPageNote({ undo_note: "The undo history kept in this workspace was not used (<b>x</b>).",
               conversation: { note: "conversation.json could not be read." } });
const said = { hidden: $("pagenote").hidden, text: $("pagenote").textContent };
return { own, other, none, quiet, said };
""", tmp_path)

    assert seen["own"] == "Undo: Claude: draw a sword"
    assert seen["other"] == "Undo: You: fill (in another conversation)"
    assert seen["none"] == "default"
    assert seen["quiet"] == {"hidden": True, "text": ""}
    # Both notes, as text: the markup in one is shown, never built.
    assert seen["said"]["hidden"] is False
    assert "<b>x</b>" in seen["said"]["text"]
    assert "conversation.json could not be read." in seen["said"]["text"]


def test_the_chat_list_is_text_deletes_only_after_a_yes_and_every_change_waits_in_line(tmp_path):
    seen = _run(_PAGE_STATE + """
const listed = { active: "c-aaaaaaaaaaaa", most: 50, retired: { cost: 0.5, requests: 3, rough: false },
  conversations: [
    { id: "c-aaaaaaaaaaaa", title: "Sword", updated: 1, usage: { cost: 0.12, requests: 2 }, bytes: 2048 },
    { id: "c-bbbbbbbbbbbb", title: "<img src=x onerror=alert(1)>", updated: 2,
      usage: { cost: 0, requests: 0 }, bytes: 900 },
  ] };
T.route("/api/conversation/", () => ({ status: 200, body: Object.assign({}, listed,
  { restored: "all", model: "claude-opus-5-5", adopted: false }) }));
const rows = [];
$("chatlist").replaceChildren = (...items) => { rows.length = 0; rows.push(...items); };
$("chatlist").append = (...items) => { rows.push(...items); };
let closed = 0;
$("chatsdlg").close = () => { closed++; };
showConversations(listed);
const texts = rows.map((row) => row.children.filter((c) => c.tag !== "span").map((c) => c.textContent));
const buttons = (row) => row.children.find((c) => c.tag === "span").children;
const openNow = buttons(rows[0])[0];
answer = false; buttons(rows[1])[2].onclick(); await T.settle();       // Delete, declined
const afterNo = posts().length;
answer = true; buttons(rows[1])[2].onclick(); await T.settle();        // Delete, accepted
const afterYes = posts().slice();
T.requests.length = 0;
const gate = T.deferred();
const held = queued(() => gate.promise);                               // a write still in the line
buttons(rows[1])[0].onclick(); await T.settle();                       // Open
const whileHeld = posts().length;
gate.go(); await held; await T.settle();
return { texts, openNowDisabled: openNow.disabled, openNowText: openNow.textContent,
  note: $("chatnote").textContent, afterNo, afterYes, whileHeld, afterHeld: posts(),
  dialogClosed: closed, transcriptFetched: T.requests.some((r) => r.path === "/api/transcript"),
  imgBuilt: made.some((n) => n.tag === "img") };
""", tmp_path)

    # Titles are shown as text: the markup in one is a string, and no img node was made.
    assert [row[0] for row in seen["texts"]] == ["Sword", "<img src=x onerror=alert(1)>"]
    assert seen["texts"][0][1].endswith("about $0.12 (estimate), 2 KB")
    assert seen["texts"][1][1].endswith("about $0.00 (estimate), 1 KB")
    assert seen["imgBuilt"] is False
    assert seen["openNowDisabled"] is True and seen["openNowText"] == "Open now"
    assert seen["note"] == ("2 of 50 conversations kept in this workspace. Costs are estimates. "
                            "Deleted conversations: about $0.50.")
    # Delete: nothing sent on a no, one request on a yes.
    assert seen["afterNo"] == 0
    assert seen["afterYes"] == [["/api/conversation/delete", {"id": "c-bbbbbbbbbbbb"}]]
    # Open waits behind the write already in the line, then goes, reloads the transcript
    # and closes the dialog.
    assert seen["whileHeld"] == 0
    assert seen["afterHeld"] == [["/api/conversation/open", {"id": "c-bbbbbbbbbbbb"}]]
    assert seen["transcriptFetched"] is True and seen["dialogClosed"] == 1


def test_new_chat_waits_behind_a_write_in_the_line_and_a_refusal_does_not_reload(tmp_path):
    seen = _run(_PAGE_STATE + """
T.route("/api/reset", () => ({ status: 200, body: { ok: true } }));
const gate = T.deferred();
const held = queued(() => gate.promise);
const clicked = $("reset").onclick(); await T.settle();
const whileHeld = posts().length;
gate.go(); await held; await clicked; await T.settle();
const after = posts().map(([p]) => p);
const reloaded = T.requests.some((r) => r.path === "/api/transcript");
T.route("/api/reset", () => ({ status: 400, body: { error:
  "There are 50 conversations, which is the most the studio keeps. Delete one first." } }));
T.requests.length = 0;
await $("reset").onclick(); await T.settle();
return { whileHeld, after, reloaded, refusedReloaded: T.requests.some((r) => r.path === "/api/transcript") };
""", tmp_path)

    assert seen["whileHeld"] == 0                    # held behind the write in the line
    assert seen["after"] == ["/api/reset"] and seen["reloaded"] is True
    assert seen["refusedReloaded"] is False          # at the cap: said, and nothing reloaded
