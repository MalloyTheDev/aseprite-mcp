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
  // The window's own listeners (keydown, blur) are kept like an element's, under "window".
  addEventListener(type, fn) {
    if (!handlers.has("window")) handlers.set("window", {});
    const listeners = handlers.get("window");
    (listeners[type] = listeners[type] || []).push(fn);
  },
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



# ---- the stage's canvas: pointers, frames, the layer buffer, the wheel ---------------------

# A canvas that keeps its pixels, a sprite on the stage made of one, and pointer events over
# a canvas pixel. The fake view has a zero-size box and a ratio of 1, so the page's origin is
# the canvas centred on it, at the zoom set here. `written(n)` is what the n-th write sent.
_CANVAS = r"""
// Shared by s12 to s16: a canvas that keeps its pixels, a sprite on the stage made of one,
// and pointer events over a canvas pixel. The fake view has a zero-size box and a ratio of
// 1, so the page's origin is the canvas centred on it, at the zoom set here.
function fakeCanvas(w, h) {
  const px = new Uint8ClampedArray(w * h * 4);
  const parse = (c) => {
    const n = parseInt(c.slice(1, 7), 16);
    return [n >> 16, (n >> 8) & 255, n & 255, c.length === 9 ? parseInt(c.slice(7), 16) : 255];
  };
  const box = (x, y, cw, ch, fn) => {
    for (let j = Math.max(0, y); j < Math.min(h, y + ch); j++)
      for (let i = Math.max(0, x); i < Math.min(w, x + cw); i++) fn((j * w + i) * 4);
  };
  const ctx = {
    fillStyle: "#000000",
    clearRect(x, y, cw, ch) { box(x, y, cw, ch, (i) => px.fill(0, i, i + 4)); },
    fillRect(x, y, cw, ch) { const c = parse(this.fillStyle); box(x, y, cw, ch, (i) => px.set(c, i)); },
    getImageData(x, y, cw, ch) {
      const data = new Uint8ClampedArray(cw * ch * 4);
      for (let j = 0; j < ch; j++) for (let i = 0; i < cw; i++) {
        const at = ((y + j) * w + x + i) * 4;
        data.set(px.slice(at, at + 4), (j * cw + i) * 4);
      }
      return { data, width: cw, height: ch };
    },
    drawImage() {}, putImageData() {},
  };
  const hex2 = (n) => n.toString(16).padStart(2, "0");
  const colour = (x, y) => {
    const i = (y * w + x) * 4;
    return px[i + 3] ? "#" + [px[i], px[i + 1], px[i + 2], px[i + 3]].map(hex2).join("") : "empty";
  };
  return { width: w, height: h, getContext: () => ctx, colour, ctx };
}
const ZOOM = 8;
cam.zoom = ZOOM; cam.x = 0; cam.y = 0;
const over = (x, y, id = 1) => ({ pointerId: id, button: 0, altKey: false, shiftKey: false,
  preventDefault() {},
  clientX: x * ZOOM - doc.w * ZOOM / 2 + ZOOM / 2, clientY: y * ZOOM - doc.h * ZOOM / 2 + ZOOM / 2 });
const fire = (type, event) => T.listeners("view", type).forEach((fn) => fn(event));
const onWindow = (type, event) => T.listeners("window", type).forEach((fn) => fn(event));
const key = (name) => onWindow("keydown", { key: name, target: { tagName: "CANVAS" }, preventDefault() {},
  ctrlKey: false, metaKey: false, altKey: false, shiftKey: false });
document.querySelector = () => null;              // no dialog open
window.getSelection = () => "";
const sprite = (w, h, layers) => {
  doc.file = "a.aseprite"; doc.frame = 1; doc.w = w; doc.h = h;
  doc.frames = [{ duration: 0.1 }]; doc.mode = "rgb";
  doc.layers = layers || [{ name: "Layer 1", isVisible: true, opacity: 255, stackIndex: 1 }];
  doc.layer = doc.layers[doc.layers.length - 1].name;
  doc.buf = fakeCanvas(w, h);
  doc.shown = { file: doc.file, frame: 1, w, h, version: doc.version };
  return doc.buf;
};
const edits = () => T.requests.filter((r) => r.path.startsWith("/api/edit"));
const written = (n) => edits()[n].body.pixels.map((p) => p.x + "," + p.y + "=" + p.color).sort();
T.route("/api/edit", () => ({ status: 200, body: {} }));
// A layer read, unless a scenario says otherwise: the layer as the stage shows it.
T.route("/api/pixels", (q) => {
  const p = new URLSearchParams(q.path.split("?")[1]);
  const w = +p.get("w"), h = +p.get("h"), x0 = +p.get("x"), y0 = +p.get("y");
  const cell = (i, j) => {
    const c = doc.buf.colour(x0 + i, y0 + j);
    return c === "empty" ? "#00000000" : c;
  };
  const row = (j) => Array.from({ length: w }, (_, i) => cell(i, j));
  return { status: 200, body: { rows: Array.from({ length: h }, (_, j) => row(j)) } };
});
"""


def _canvas(body: str):
    return _CANVAS + body


def test_a_second_pointer_during_a_stroke_is_ignored_and_the_stroke_is_saved_whole(tmp_path):
    seen = _run(_canvas("""
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
sprite(16, 16);
fire("pointerdown", over(1, 1, 1));
fire("pointermove", over(3, 1, 1));
fire("pointerdown", over(8, 8, 2));
fire("pointermove", over(9, 9, 2));
fire("pointerup", over(9, 9, 2));
const stillOn = drag.on;
fire("pointermove", over(3, 2, 1));
fire("pointerup", over(3, 2, 1));
await T.settle();
return { stillOn, edits: edits().length, pixels: written(0) };
"""), tmp_path)

    assert seen["stillOn"] is True               # the second pointer's release ended nothing
    assert seen["edits"] == 1
    assert seen["pixels"] == ["1,1=#ff0000", "2,1=#ff0000", "3,1=#ff0000", "3,2=#ff0000"]


def test_a_lost_pointer_capture_ends_the_stroke_and_sends_it_once(tmp_path):
    seen = _run(_canvas("""
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
sprite(16, 16);
fire("pointerdown", over(5, 5, 7));
fire("pointermove", over(6, 5, 7));
fire("lostpointercapture", { pointerId: 7 });
const endedByLoss = !drag.on;
fire("pointerup", over(6, 5, 7));
await T.settle();
return { endedByLoss, edits: edits().length, pixels: written(0) };
"""), tmp_path)

    assert seen["endedByLoss"] is True and seen["edits"] == 1
    assert seen["pixels"] == ["5,5=#ff0000", "6,5=#ff0000"]


def test_the_window_losing_focus_ends_the_stroke_and_sends_it(tmp_path):
    seen = _run(_canvas("""
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
sprite(16, 16);
fire("pointerdown", over(2, 9, 3));
fire("pointermove", over(2, 10, 3));
onWindow("blur", {});
await T.settle();
return { on: drag.on, edits: edits().length, pixels: written(0) };
"""), tmp_path)

    assert seen["on"] is False and seen["edits"] == 1
    assert seen["pixels"] == ["2,10=#ff0000", "2,9=#ff0000"]


def test_escape_takes_a_stroke_back_off_the_stage_and_sends_nothing(tmp_path):
    seen = _run(_canvas("""
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
const canvas = sprite(16, 16);
canvas.ctx.fillStyle = "#00ff00"; canvas.ctx.fillRect(4, 4, 1, 1);     // a pixel the stroke crosses
fire("pointerdown", over(3, 4, 1));
fire("pointermove", over(6, 4, 1));
const painted = [3, 4, 5, 6].map((x) => canvas.colour(x, 4));
key("Escape");
fire("pointerup", over(6, 4, 1));
await T.settle();
return { painted, after: [3, 4, 5, 6].map((x) => canvas.colour(x, 4)), on: drag.on, edits: edits().length };
"""), tmp_path)

    assert seen["painted"] == ["#ff0000ff"] * 4  # the stroke was visible while it lasted
    assert seen["after"] == ["empty", "#00ff00ff", "empty", "empty"]   # and the picture is as it was
    assert seen["on"] is False and seen["edits"] == 0


def test_escape_during_a_select_drag_gives_the_selection_back_as_it_was(tmp_path):
    seen = _run(_canvas("""
sprite(16, 16);
pen.tool = "select";
sel.rect = { x: 1, y: 1, w: 3, h: 3 };
const before = sel.rect;
fire("pointerdown", over(10, 10, 1));
fire("pointermove", over(12, 12, 1));
const moved = sel.rect !== before;
key("Escape");
return { moved, same: sel.rect === before };
"""), tmp_path)

    assert seen["moved"] is True and seen["same"] is True


def test_the_browsers_menu_is_kept_off_the_stage(tmp_path):
    seen = _run(_canvas("""
let prevented = 0;
fire("contextmenu", { preventDefault() { prevented += 1; } });
return prevented;
"""), tmp_path)

    assert seen == 1


_FRAMES = """
const frames = [];
window.requestAnimationFrame = (fn) => { frames.push(fn); return frames.length; };
painting.asked = false;                   // the start-up draw asked a frame the stub never ran
const counting = () => {
  const calls = {};
  const count = (name) => () => { calls[name] = (calls[name] || 0) + 1; };
  const ctx = new Proxy({}, {
    get(target, prop) {
      if (prop in target) return target[prop];
      if (prop === "createPattern") return () => ({});
      return count(prop);
    },
    set(target, prop, value) { target[prop] = value; return true; },
  });
  return { ctx, calls };
};
let paints = 0, last = null;
const realPaint = paint;
paint = () => { paints += 1; last = counting(); realPaint(last.ctx); };
view.getBoundingClientRect = () => ({ width: 800, height: 600, left: 0, top: 0 });
const centre = (x, y, id = 1) => ({ pointerId: id, button: 0, altKey: false, shiftKey: false,
  preventDefault() {},
  clientX: 400 + (x - doc.w / 2) * ZOOM + ZOOM / 2, clientY: 300 + (y - doc.h / 2) * ZOOM + ZOOM / 2 });
"""


def test_fifty_pointer_moves_between_two_screen_frames_paint_once(tmp_path):
    seen = _run(_canvas(_FRAMES + """
sprite(64, 64);
pen.tool = "pencil"; pen.ink = "#ff0000"; cam.grid = true;
fire("pointerdown", centre(10, 10));
for (let i = 0; i < 50; i++) fire("pointermove", centre(10 + (i % 20), 10 + Math.floor(i / 20)));
const asked = frames.length;
frames.splice(0).forEach((fn) => fn());
const paintsBefore = paints;
fire("pointerup", centre(30, 12));
await T.settle();
return { asked, paints: paintsBefore };
"""), tmp_path)

    assert seen["asked"] == 1                    # one frame asked for, whatever the number of moves
    assert seen["paints"] == 1


def test_a_paints_draw_calls_do_not_grow_with_the_size_of_the_sprite(tmp_path):
    seen = _run(_canvas(_FRAMES + """
cam.grid = true;
const callsFor = (w, h) => {
  sprite(w, h);
  cam.zoom = ZOOM; cam.x = 0; cam.y = 0;
  draw();
  frames.splice(0).forEach((fn) => fn());
  const drawing = ["fill", "fillRect", "stroke", "strokeRect", "drawImage", "clearRect"];
  const sum = (names) => names.reduce((total, name) => total + (last.calls[name] || 0), 0);
  return { draws: sum(drawing), rects: last.calls.rect || 0 };
};
return { small: callsFor(16, 16), huge: callsFor(4000, 4000), wide: callsFor(20000, 30) };
"""), tmp_path)

    assert seen["small"]["draws"] == seen["huge"]["draws"] == seen["wide"]["draws"]
    # The grid lines drawn are those on the 800 by 600 canvas, never those of the sprite.
    assert seen["huge"]["rects"] <= 800 // 8 + 600 // 8 + 10
    assert seen["wide"]["rects"] <= 800 // 8 + 600 // 8 + 10


_UNREADABLE = """
let previewStatus = 500;
T.route("/api/preview", () => ({ status: previewStatus, body: { error: "Aseprite did not answer." } }));
const picture = sprite(8, 8);
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
"""


def test_a_frame_that_cannot_be_read_leaves_the_picture_and_a_note_and_drawing_still_works(tmp_path):
    seen = _run(_canvas(_UNREADABLE + """
await showFrame(1);
const failed = { same: doc.buf === picture, noteHidden: $("stagenote").hidden };
fire("pointerdown", over(1, 1));
fire("pointerup", over(1, 1));
await T.settle();
return { failed, drawn: edits().length, pixels: written(0) };
"""), tmp_path)

    assert seen["failed"] == {"same": True, "noteHidden": False}     # the picture stays, a note says why
    assert seen["drawn"] == 1 and seen["pixels"] == ["1,1=#ff0000"]  # and the same frame can be drawn on


def test_a_picture_of_another_frame_is_shown_but_not_drawn_on(tmp_path):
    seen = _run(_canvas(_UNREADABLE + """
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
await showFrame(2);
fire("pointerdown", over(2, 2));
fire("pointerup", over(2, 2));
await T.settle();
return { still: doc.buf === picture, noteHidden: $("stagenote").hidden, edits: edits().length };
"""), tmp_path)

    assert seen == {"still": True, "noteHidden": False, "edits": 0}


def test_retry_reads_the_frame_again_and_the_note_goes(tmp_path):
    seen = _run(_canvas(_UNREADABLE + """
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
await showFrame(2);
const noteBefore = $("stagenote").hidden;
const fresh = { width: 8, height: 8 };
doc.cache.set(doc.file + "|" + 2 + "|" + doc.version, fresh);     // a frame read already is in the cache
$("retry").onclick();
await T.settle();
return { noteBefore, noteHidden: $("stagenote").hidden, replaced: doc.buf !== picture };
"""), tmp_path)

    assert seen == {"noteBefore": False, "noteHidden": True, "replaced": True}


def test_writes_on_their_way_show_saving_and_a_refused_one_shows_not_saved_until_a_good_read(tmp_path):
    seen = _run(_canvas("""
sprite(8, 8);
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
const gate = T.deferred();
T.route("/api/edit", async () => {
  await gate.promise;
  return { status: 409, body: { error: "The file changed." } };
});
fire("pointerdown", over(3, 3));
fire("pointerup", over(3, 3));
await T.settle();
const waiting = { hidden: $("saving").hidden, text: $("saving").textContent };
gate.go();
await T.settle();
const refused = { hidden: $("saving").hidden, text: $("saving").textContent };
doc.cache.set(doc.file + "|" + doc.frame + "|" + doc.version, { width: 8, height: 8 });
await showFrame(doc.frame);
return { waiting, refused, readAgain: { hidden: $("saving").hidden, text: $("saving").textContent } };
"""), tmp_path)

    assert seen["waiting"] == {"hidden": False, "text": "Saving"}
    assert seen["refused"] == {"hidden": False, "text": "Not saved"}
    assert seen["readAgain"] == {"hidden": True, "text": ""}


# Two layers: Top is drawn on. The stage shows red at (2,2), dark grey at (3,3) and a grey
# at (0,3) from Bottom, and a grey at (1,1) that is Top's own. `top` is what the server holds for Top;
# Bottom's pixels are never served (a read of any other layer is a 404). `warm()` makes the
# first stroke, which waits for the layer's read, and lets it arrive.
_TWO_LAYERS = """
const out = {};
const LAYERS = [{ name: "Bottom", isVisible: true, opacity: 255, stackIndex: 1 },
                { name: "Top", isVisible: true, opacity: 255, stackIndex: 2 }];
const canvas = sprite(4, 4, LAYERS);
for (const [x, y, c] of [[2, 2, "#ff0000"], [3, 3, "#404040"], [1, 1, "#808080"], [0, 3, "#808080"]]) {
  canvas.ctx.fillStyle = c; canvas.ctx.fillRect(x, y, 1, 1);
}
const top = new Map([["1,1", "#808080ff"]]);
let gate = T.deferred(); gate.go();
T.route("/api/pixels", async (q) => {
  const p = new URLSearchParams(q.path.split("?")[1]);
  const row = (y) => Array.from({ length: 4 }, (_, x) => top.get(x + "," + y) || "#00000000");
  const rows = Array.from({ length: 4 }, (_, y) => row(y));
  await gate.promise;
  return { status: p.get("layer") === "Top" ? 200 : 404, body: { rows } };
});
T.route("/api/edit", (q) => {
  for (const p of q.body.pixels) {
    const at = p.x + "," + p.y;
    if (p.color === "#00000000") top.delete(at);
    else top.set(at, p.color.length === 7 ? p.color + "ff" : p.color);
  }
  return { status: 200, body: {} };
});
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/pixels")).length;
const stroke = async (tool, x, y, shift) => {
  pen.tool = tool;
  fire("pointerdown", Object.assign(over(x, y), { shiftKey: Boolean(shift) }));
  fire("pointerup", over(x, y));
  await T.settle();
};
const warm = async () => { await stroke("shade", 2, 2); await T.settle(); };
"""


def test_shade_and_fill_wait_for_the_layer_to_be_read_and_draw_nothing_meanwhile(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await stroke("shade", 2, 2);
const beforeRead = { edits: edits().length, reads: reads() };
await T.settle();
return { beforeRead, ready: Boolean(layerFor(targetNow())) };
"""), tmp_path)

    assert seen["beforeRead"] == {"edits": 0, "reads": 1}
    assert seen["ready"] is True


def test_shade_works_from_the_layer_it_draws_on_not_from_the_picture_of_every_layer(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await warm();
await stroke("shade", 2, 2);                 // Bottom's red shows here; Top has nothing
await stroke("shade", 0, 3);                 // Bottom's grey, which has a darker one to step to
const overOtherLayer = edits().length;
await stroke("shade", 1, 1);                 // Top's own grey: the darker grey the sprite uses
return { overOtherLayer, written: written(edits().length - 1) };
"""), tmp_path)

    assert seen["overOtherLayer"] == 0
    assert seen["written"] == ["1,1=#404040"]


def test_the_eraser_sends_nothing_for_a_pixel_the_layer_does_not_have(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await warm();
await stroke("eraser", 3, 3);                // Bottom's grey shows here
const other = edits().length;
await stroke("eraser", 1, 1);                // Top's own pixel
return { other, own: written(edits().length - 1) };
"""), tmp_path)

    assert seen["other"] == 0
    assert seen["own"] == ["1,1=#00000000"]


def test_the_this_layer_picker_reads_the_active_layer_and_the_usual_one_the_picture(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await warm();
pen.pickLayer = true; pen.ink = "#123456";
pick({ x: 2, y: 2 });
const atOtherLayer = pen.ink;
pick({ x: 1, y: 1 });
const atOwn = pen.ink;
pen.pickLayer = false;
pick({ x: 2, y: 2 });
return { atOtherLayer, atOwn, shown: pen.ink };
"""), tmp_path)

    assert seen["atOtherLayer"] == "#123456"      # nothing on Top there: the ink stays
    assert seen["atOwn"] == "#808080"
    assert seen["shown"] == "#ff0000"


def test_a_fill_covers_the_active_layers_empty_area_through_what_other_layers_show(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await warm();
pen.ink = "#0000ff";
await stroke("fill", 0, 0);
return edits()[edits().length - 1].body.pixels.length;
"""), tmp_path)

    assert seen == 15                             # 16 pixels, less Top's own at (1,1)


def test_strokes_the_page_made_cost_no_read_of_the_layer(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await warm();
await stroke("shade", 1, 1);
await stroke("eraser", 1, 1);
pen.ink = "#0000ff"; pen.perfect = false;
await stroke("pencil", 0, 3);
await stroke("fill", 0, 0);
askLayer();
await T.settle();
return { reads: reads(), edits: edits().length };
"""), tmp_path)

    assert seen["reads"] == 1                     # the strokes were painted into the layer held
    assert seen["edits"] == 4


def test_a_stroke_made_while_the_layer_is_being_read_is_in_the_layer_once_both_are_done(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await warm();
lay.data = null;
gate = T.deferred();
askLayer();
await T.settle();
pen.ink = "#00ff00"; pen.perfect = false;
await stroke("pencil", 3, 0);
gate.go();
await T.settle();
const L = layerFor(targetNow());
return { reads: reads(), pixel: L ? colourIn(L.data, 4, 3, 0) : null };
"""), tmp_path)

    assert seen == {"reads": 2, "pixel": "#00ff00"}


def test_a_write_the_server_refuses_drops_the_layer_so_it_is_read_again(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await warm();
const before = Boolean(layerFor(targetNow()));
T.route("/api/edit", () => ({ status: 409, body: { error: "The file changed." } }));
pen.ink = "#00ff00"; pen.perfect = false;
await stroke("pencil", 0, 3);
return { before, after: Boolean(layerFor(targetNow())) };
"""), tmp_path)

    assert seen == {"before": True, "after": False}


def test_the_wheel_adds_small_amounts_up_and_a_pause_starts_the_total_again(tmp_path):
    seen = _run(_canvas("""
view.getBoundingClientRect = () => ({ width: 800, height: 600, left: 0, top: 0 });
sprite(32, 32);
const wheelAt = (dy, t, extra) => fire("wheel", Object.assign({ deltaY: dy, deltaMode: 0, ctrlKey: false,
  timeStamp: t,
  clientX: 400, clientY: 300, preventDefault() {} }, extra || {}));
const out = {};
cam.zoom = 8;
for (let i = 0; i < 50; i++) wheelAt(-4, 1000 + i * 10);           // a 200 pixel trackpad swipe
out.swipe = cam.zoom;
cam.zoom = 8;
wheelAt(-100, 5000);                                                // one mouse notch
out.notch = cam.zoom;
cam.zoom = 8;
wheelAt(-60, 9000); wheelAt(-60, 9600);                             // a pause between them: no step
out.paused = cam.zoom;
cam.zoom = 1;
for (let i = 0; i < 4; i++) wheelAt(100, 20000 + i * 500);          // zooming out below 1x
out.out = cam.zoom;
return out;
"""), tmp_path)

    assert seen["swipe"] == 16, "200 pixels of trackpad is two levels (8 to 12 to 16), not fifty"
    assert seen["notch"] == 12
    assert seen["paused"] == 8
    assert seen["out"] == 0.125


def test_the_number_keys_zoom_to_fixed_levels_about_the_pointer(tmp_path):
    seen = _run(_canvas("""
view.getBoundingClientRect = () => ({ width: 800, height: 600, left: 0, top: 0 });
sprite(32, 32);
cam.zoom = 1; cam.x = 0; cam.y = 0;
fire("pointermove", { pointerId: 1, clientX: 412, clientY: 300 });
const under = pixelUnder(stageLayout(), 412, 300);
const zooms = {};
key("4");
zooms[4] = cam.zoom;
const same = JSON.stringify(pixelUnder(stageLayout(), 412, 300)) === JSON.stringify(under);
for (const k of ["1", "2", "3", "5", "6"]) { key(k); zooms[k] = cam.zoom; }
return { zooms, same };
"""), tmp_path)

    assert seen["zooms"] == {"1": 1, "2": 2, "3": 4, "4": 8, "5": 16, "6": 32}
    assert seen["same"] is True                  # the sprite pixel under the pointer did not move


def test_the_hand_cannot_drag_the_sprite_out_of_sight(tmp_path):
    seen = _run(_canvas("""
view.getBoundingClientRect = () => ({ width: 800, height: 600, left: 0, top: 0 });
sprite(32, 32);
cam.zoom = 8; cam.x = 0; cam.y = 0; pen.tool = "hand";
fire("pointerdown", { pointerId: 2, button: 0, clientX: 400, clientY: 300, preventDefault() {} });
fire("pointermove", { pointerId: 2, clientX: 40000, clientY: -40000 });
fire("pointerup", { pointerId: 2, clientX: 40000, clientY: -40000 });
const L = stageLayout();
return { left: L.ox, right: L.ox + L.w, top: L.oy, bottom: L.oy + L.h, cw: L.cw, ch: L.ch };
"""), tmp_path)

    # At least 32 CSS pixels of the sprite stay on the canvas each way.
    assert seen["left"] <= seen["cw"] - 32 and seen["right"] >= 32
    assert seen["top"] <= seen["ch"] - 32 and seen["bottom"] >= 32



# ---- the layer's pixels: what a read found plus the writes after it, in line order -----------

# The layer's pixels are what a read in the write line found plus the writes that finished
# after it, in line order. `file` is what the fake server holds for each layer; `held(x, y)`
# is what the page holds for Top, `inFile(x, y)` what the file holds, `reset()` starts over.
_LINE_ORDER = r"""
const LAYERS = [{ name: "Bottom", isVisible: true, opacity: 255, stackIndex: 1 },
                { name: "Top", isVisible: true, opacity: 255, stackIndex: 2 }];
const norm = (c) => (c.length === 7 ? c + "ff" : c).toLowerCase();
let file = new Map(), heldEdit = null, heldRead = null;
const layerOf = (name) => file.get(name) || file.set(name, new Map()).get(name);
T.route("/api/pixels", async (q) => {
  const p = new URLSearchParams(q.path.split("?")[1]), w = +p.get("w"), h = +p.get("h");
  const m = layerOf(p.get("layer"));
  if (heldRead) await heldRead.promise;
  const row = (y) => Array.from({ length: w }, (_, x) => m.get(x + "," + y) || "#00000000");
  return { status: 200, body: { rows: Array.from({ length: h }, (_, y) => row(y)) } };
});
T.route("/api/edit", async (q) => {
  if (heldEdit) await heldEdit.promise;
  const m = layerOf(q.body.layer);
  for (const p of q.body.pixels) {
    const c = norm(p.color), at = p.x + "," + p.y;
    if (c.endsWith("00")) m.delete(at); else m.set(at, c);
  }
  return { status: 200, body: {} };
});
const reset = (top) => {
  sprite(8, 8, LAYERS); file = new Map([["Top", new Map(top || [])], ["Bottom", new Map()]]);
  lay.data = null; lay.target = null; lay.asking = ""; lay.token += 1; heldEdit = null; heldRead = null;
  T.requests.length = 0;
};
const held = (x, y) => {
  const L = layerFor(targetNow());
  return L ? colourIn(L.data, L.w, x, y) : "unknown";
};
const inFile = (x, y) => file.get("Top").get(x + "," + y) || ERASE;
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/pixels?")
                                      && r.path.includes("w=8")).length;
const drain = async () => { for (let i = 0; i < 4; i++) { await T.settle(); await saving; } };

"""


def _line_order(case: str, tmp_path):
    return _run(_canvas(_LINE_ORDER + case), tmp_path)


def test_a_stroke_after_a_read_after_a_waiting_write_lands_in_the_file_and_in_the_layer(tmp_path):
    seen = _line_order("""
reset([["2,2", "#ff0000ff"]]);
heldEdit = T.deferred();
lineWrite(targetNow(), async () => ({ pixels: new Map([["2,2", ERASE]]) }));    // a selection write
askLayer();
commit(new Map([["2,2", "#0000ff"]]), targetNow());
await T.settle(); heldEdit.go(); await drain();
return { file: inFile(2, 2), held: held(2, 2) };
""", tmp_path)

    assert seen == {"file": "#0000ffff", "held": "#0000ff"}


def test_shade_after_that_steps_from_the_colour_the_file_holds(tmp_path):
    seen = _line_order("""
reset();
heldEdit = T.deferred();
lineWrite(targetNow(), async () => ({ pixels: new Map([["2,2", "#ff0000"]]) }));
askLayer();
commit(new Map([["2,2", "#0000ff"]]), targetNow());
await T.settle(); heldEdit.go(); await drain();
doc.used = ["#ff0000", "#800000", "#0000ff", "#000080"];
clearDrag(); drag.where = targetNow(); drag.lighter = false;
return { file: inFile(2, 2), held: held(2, 2), shade: strokeColour("shade", 2, 2) };
""", tmp_path)

    assert seen == {"file": "#0000ffff", "held": "#0000ff", "shade": "#000080"}


def test_a_layer_asked_for_then_another_then_the_first_again_is_read_once_with_the_stroke_in_it(tmp_path):
    seen = _line_order("""
reset();
heldRead = T.deferred();
askLayer();
commit(new Map([["3,3", "#ff0000"]]), targetNow());
doc.layer = "Bottom"; askLayer();
doc.layer = "Top"; askLayer();
heldRead.go(); await drain();
return { file: inFile(3, 3), held: held(3, 3), reads: reads() };
""", tmp_path)

    assert seen == {"file": "#ff0000ff", "held": "#ff0000", "reads": 1}


def test_a_stroke_taken_back_after_a_read_landed_leaves_the_layer_as_the_file_has_it(tmp_path):
    seen = _line_order("""
reset();
heldRead = T.deferred();
askLayer(); await T.settle();
pen.tool = "pencil"; pen.size = 1; pen.mirror = false; pen.dither = false;
pen.perfect = true; pen.ink = "#ff0000";
fire("pointerdown", over(1, 1)); fire("pointermove", over(2, 1));
heldRead.go(); await drain();
fire("pointermove", over(2, 2));            // an L: the pixel-perfect pencil takes 2,1 back out
const stroke = [...drag.stroke.keys()].sort();
key("Escape"); await drain();
return { stroke, edits: edits().length, held: [held(1, 1), held(2, 1), held(2, 2)], file: inFile(1, 1) };
""", tmp_path)

    assert seen["stroke"] == ["1,1", "2,2"] and seen["edits"] == 0
    assert seen["held"] == [ "#00000000"] * 3 and seen["file"] == "#00000000"


def test_after_an_undo_is_answered_nothing_is_held_and_shade_waits_for_the_next_read(tmp_path):
    seen = _line_order("""
reset([["2,2", "#ff0000ff"]]);
askLayer(); await drain();
const before = held(2, 2);
const gate = T.deferred();
T.route("/api/undo", () => {
  file.get("Top").set("2,2", "#0000ffff");
  return { status: 200, body: { restored: ["a.aseprite"], removed: [] } };
});
T.route("/api/sprites", async () => { await gate.promise; return { status: 200, body: { files: [] } }; });
undo(); await T.settle();
pen.tool = "shade";
fire("pointerdown", over(2, 2)); fire("pointerup", over(2, 2)); await T.settle();
return { before, file: inFile(2, 2), held: held(2, 2), shadeEdits: edits().length,
         stageCurrent: shownIsCurrent() };
""", tmp_path)

    assert seen == {"before": "#ff0000", "file": "#0000ffff", "held": "unknown", "shadeEdits": 0,
                    "stageCurrent": False}


# The life of the layer's pixels: read once, kept current by the page's own writes, and let
# go by every event the page cannot follow pixel by pixel, as it happens. `known()` says
# whether a tool could work from them now; `ready()` reads them afresh.
_LAYER_LIFE = r"""
const LAYERS = [{ name: "Bottom", isVisible: true, opacity: 255, stackIndex: 1 },
                { name: "Top", isVisible: true, opacity: 255, stackIndex: 2 }];
let file = new Map(), heldRead = null;
const layerOf = (name) => file.get(name) || file.set(name, new Map()).get(name);
T.route("/api/pixels", async (q) => {
  const p = new URLSearchParams(q.path.split("?")[1]), w = +p.get("w"), h = +p.get("h");
  const m = layerOf(p.get("layer"));
  const row = (y) => Array.from({ length: w }, (_, x) => m.get(x + "," + y) || "#00000000");
  const rows = Array.from({ length: h }, (_, y) => row(y));
  if (heldRead) await heldRead.promise;
  return { status: 200, body: { rows } };
});
let editStatus = 200;
T.route("/api/edit", (q) => {
  if (editStatus !== 200) return { status: editStatus, body: { error: "No." } };
  const m = layerOf(q.body.layer);
  for (const p of q.body.pixels) m.set(p.x + "," + p.y, p.color);
  return { status: 200, body: {} };
});
const never = T.deferred();                 // what follows an event (reading the sprite again) waits here
T.route("/api/sprites", async () => { await never.promise; return { status: 200, body: { files: [] } }; });
T.route("/api/sprite", async () => { await never.promise; return { status: 200, body: {} }; });
T.route("/api/state", async () => { await never.promise; return { status: 200, body: {} }; });
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/pixels?")).length;
const drain = async () => { for (let i = 0; i < 4; i++) { await T.settle(); await saving; } };
const ready = async () => {
  sprite(8, 8, LAYERS); file = new Map([["Top", new Map()], ["Bottom", new Map()]]);
  lay.data = null; lay.target = null; lay.asking = ""; lay.token += 1; heldRead = null; editStatus = 200;
  setBusy(false);
  askLayer(); await drain();
  T.requests.length = 0;
  return Boolean(layerFor(targetNow()));
};
const known = () => Boolean(layerFor(targetNow()));
// An event in the line, held at the server: is anything known while it waits, and after?
const inLine = async (path, start) => {
  const readyBefore = await ready();
  const gate = T.deferred();
  T.route(path, async () => {
    await gate.promise;
    return { status: 200, body: { restored: [], removed: [] } };
  });
  start(); await T.settle();
  const waiting = known();
  gate.go(); await T.settle(); await T.settle();
  return { readyBefore, whileWaiting: waiting, afterAnswer: known() };
};

"""


def _life(case: str, tmp_path):
    return _run(_canvas(_LAYER_LIFE + case), tmp_path)


def test_the_layer_is_read_once_and_the_pages_own_strokes_keep_it_current(tmp_path):
    seen = _life("""
const read = await ready();
for (const [x, c] of [[1, "#ff0000"], [2, "#00ff00"], [3, "#0000ff"]]) {
  commit(new Map([[x + ",1", c]]), targetNow());
}
await drain();
const L = layerFor(targetNow());
return { read, reads: reads(), pixels: [1, 2, 3].map((x) => colourIn(L.data, L.w, x, 1)),
         file: [1, 2, 3].map((x) => file.get("Top").get(x + ",1")) };
""", tmp_path)

    assert seen["read"] is True and seen["reads"] == 0
    assert seen["pixels"] == ["#ff0000", "#00ff00", "#0000ff"]
    assert seen["file"] == ["#ff0000", "#00ff00", "#0000ff"]      # what the layer holds is what the file has


@pytest.mark.parametrize("path, start", [
    ("/api/undo", "undo()"),
    ("/api/redo", "redo()"),
    ("/api/layer", 'layerAction({ action: "add", name: "New" })'),
    ("/api/transform", 'manual("/api/transform", { file: doc.file, action: "flip", axis: "horizontal" })'),
    ("/api/palette", 'manual("/api/palette", { file: doc.file, action: "set", index: 1, color: "#ffffff" })'),
])
def test_an_event_the_page_cannot_follow_lets_the_layer_go_as_it_starts(tmp_path, path, start):
    seen = _life("""
const readyBefore = await ready();
const gate = T.deferred();
T.route(PATH, async () => {
  await gate.promise;
  return { status: 200, body: { restored: [], removed: [] } };
});
START; await T.settle();
const waiting = known();
gate.go(); await T.settle(); await T.settle();
return { readyBefore, whileWaiting: waiting, afterAnswer: known() };
""".replace("PATH", json.dumps(path)).replace("START", start), tmp_path)

    assert seen == {"readyBefore": True, "whileWaiting": False, "afterAnswer": False}


@pytest.mark.parametrize("status", [409, 500])
def test_a_write_the_server_refuses_or_fails_means_the_layer_is_not_known(tmp_path, status):
    seen = _life("""
await ready(); editStatus = STATUS;
commit(new Map([["4,4", "#ff0000"]]), targetNow()); await drain();
return known();
""".replace("STATUS", str(status)), tmp_path)

    assert seen is False


def test_a_turn_of_claudes_lets_the_layer_go_and_a_read_under_way_keeps_nothing(tmp_path):
    seen = _life("""
await ready();
lay.data = null; heldRead = T.deferred(); askLayer(); await T.settle();     // a read on its way
setBusy(true);
heldRead.go(); await drain();
const during = known(), sent = reads();
askLayer(); await drain();
const asked = reads() - sent;
setBusy(false);
return { during, asked };
""", tmp_path)

    assert seen == {"during": False, "asked": 0}


def test_another_frame_or_layer_is_not_what_is_held_and_coming_back_finds_it_still_held(tmp_path):
    seen = _life("""
await ready();
doc.frame = 2; doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
const otherFrame = known();
doc.frame = 1;
const backFrame = known();
doc.layer = "Bottom";
const otherLayer = known();
commit(new Map([["5,5", "#ff0000"]]), targetNow()); await drain();          // a write to Bottom
doc.layer = "Top";
return { otherFrame, backFrame, otherLayer, backAfterBottomWrite: known(), reads: reads() };
""", tmp_path)

    assert seen == {"otherFrame": False, "backFrame": True, "otherLayer": False,
                    "backAfterBottomWrite": True, "reads": 0}


def test_a_write_to_another_frame_of_the_layer_lets_it_go_since_the_two_may_share_a_cel(tmp_path):
    seen = _life("""
await ready();
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
commit(new Map([["5,5", "#ff0000"]]), { file: doc.file, frame: 2, layer: "Top" }); await drain();
return known();
""", tmp_path)

    assert seen is False


def test_another_file_or_another_size_is_not_what_is_held(tmp_path):
    seen = _life("""
await ready();
doc.file = "b.aseprite";
const otherFile = known();
await ready();
doc.w = 16;
return { otherFile, resized: known() };
""", tmp_path)

    assert seen == {"otherFile": False, "resized": False}


_STALE_PICTURE = """
const LAYERS = [{ name: "Bottom", isVisible: true, opacity: 255, stackIndex: 1 },
                { name: "Top", isVisible: true, opacity: 255, stackIndex: 2 }];
sprite(8, 8, LAYERS);
"""


def test_a_change_the_page_cannot_follow_makes_the_picture_stale_and_a_failed_read_leaves_it_so(tmp_path):
    seen = _run(_canvas(_STALE_PICTURE + """
T.route("/api/preview", () => ({ status: 500, body: { error: "Aseprite did not answer." } }));
T.route("/api/layer", () => ({ status: 200, body: {} }));
T.route("/api/state", () => ({ status: 200, body: {} }));
await queued(() => call("/api/layer", { file: doc.file, action: "add", name: "New" }));
await showFrame(1);
return { stageCurrent: shownIsCurrent(), canEdit: canEdit() };
"""), tmp_path)

    assert seen == {"stageCurrent": False, "canEdit": False}


def test_drawing_on_a_picture_older_than_the_file_reads_the_frame_again_and_says_so(tmp_path):
    seen = _run(_canvas(_STALE_PICTURE + """
T.route("/api/layer", () => ({ status: 200, body: {} }));
const said = [];
toast = (text) => { said.push(text); };
let shows = 0;
showFrame = async () => { shows += 1; };
$("stagenote").hidden = true;
await queued(() => call("/api/layer", { file: doc.file, action: "add", name: "New" }));
const can = canEdit();
return { can, shows, said };
"""), tmp_path)

    assert seen["can"] is False and seen["shows"] == 1
    assert seen["said"] == ["The file changed, so the frame is being read again. Draw in a moment."]


def _big_sprite_with_one_top_pixel(body: str):
    return _STALE_PICTURE + """
const big = sprite(300, 300, LAYERS);
big.ctx.fillStyle = "#808080"; big.ctx.fillRect(0, 0, 300, 300);    // Bottom shows everywhere
const top = new Map([["10,10", "#ff0000ff"]]);
T.route("/api/pixels", (q) => {
  const p = new URLSearchParams(q.path.split("?")[1]);
  const w = +p.get("w"), h = +p.get("h"), x0 = +p.get("x"), y0 = +p.get("y");
  const cell = (i, j) => top.get((x0 + i) + "," + (y0 + j)) || "#00000000";
  const row = (j) => Array.from({ length: w }, (_, i) => cell(i, j));
  return { status: 200, body: { rows: Array.from({ length: h }, (_, j) => row(j)) } };
});
pen.tool = "eraser"; pen.size = 1; pen.mirror = false; pen.dither = false;
const drag5 = async (x0, x1, y) => {
  fire("pointerdown", over(x0, y)); fire("pointermove", over(x1, y)); fire("pointerup", over(x1, y));
  await T.settle(); await saving; await T.settle();
};
""" + body


def test_on_a_large_sprite_with_several_layers_the_eraser_erases_only_what_the_layer_has(tmp_path):
    seen = _run(_canvas(_big_sprite_with_one_top_pixel("""
const before = edits().length;
await drag5(20, 24, 20);                      // over nothing the layer has
const nothing = edits().length - before;
await drag5(8, 12, 10);                       // over its one pixel at (10, 10)
const boxes = T.requests.filter((r) => r.path.startsWith("/api/pixels?")).map((r) => {
  const p = new URLSearchParams(r.path.split("?")[1]); return [p.get("layer"), +p.get("w"), +p.get("h")]; });
return { overNothing: nothing, overOne: written(edits().length - 1), boxes };
""")), tmp_path)

    assert seen["overNothing"] == 0                  # nothing sent, so no undo step that changes nothing
    assert seen["overOne"] == ["10,10=#00000000"]
    assert seen["boxes"] == [["Top", 5, 1], ["Top", 5, 1]]     # the box the stroke covers, not the sprite


def test_an_eraser_stroke_waits_for_the_layer_to_be_read_like_shade(tmp_path):
    seen = _run(_canvas(_TWO_LAYERS + """
await stroke("eraser", 1, 1);                 // the layer has not been read: nothing is drawn yet
const first = { edits: edits().length, reads: reads() };
await T.settle();
await stroke("eraser", 1, 1);
return { first, then: written(edits().length - 1) };
"""), tmp_path)

    assert seen["first"] == {"edits": 0, "reads": 1}
    assert seen["then"] == ["1,1=#00000000"]


@pytest.mark.parametrize("size, first_edits, first_reads", [(8, 0, 1), (300, 1, 0)])
def test_a_one_layer_sprite_reads_its_layer_under_the_cap_and_uses_the_picture_above_it(
        tmp_path, size, first_edits, first_reads):
    seen = _run(_canvas("""
const canvas = sprite(SIZE, SIZE);                   // one layer, shown whole
canvas.ctx.fillStyle = "#808080"; canvas.ctx.fillRect(1, 1, 1, 1);
canvas.ctx.fillStyle = "#404040"; canvas.ctx.fillRect(3, 3, 1, 1);
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/pixels")).length;
doc.used = ["#808080", "#404040"];
doc.usedFor = doc.file + "|" + doc.frame + "|" + doc.version;
pen.tool = "shade";
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));
await T.settle();
return { edits: edits().length, reads: reads() };
""".replace("SIZE", str(size))), tmp_path)

    assert seen == {"edits": first_edits, "reads": first_reads}


def test_a_zoom_step_skips_levels_that_would_look_the_same_on_this_screen(tmp_path):
    seen = _run("""
return { skips: nextZoom(ZOOMS, 0.25, 1, 4), plain: nextZoom(ZOOMS, 1, 1, 1),
         down: nextZoom(ZOOMS, 0.5, -1, 4), end: nextZoom(ZOOMS, 64, 1, 1) };
""", tmp_path)

    # At 400% display scaling 1/4 and 1/2 both draw a sprite pixel one device pixel wide, so
    # a step from either to the other changes nothing and is passed over.
    assert seen == {"skips": 1, "plain": 2, "down": 0.125, "end": 64}



# ---- colour modes, quick frames, and the layer while a change waits in the line --------------

# Two layers, and a sprite 4 pixels wide whose Top layer is red from x = 1 to 3. `run(mode)`
# reads the layer, writes a near-red at (0,0), then fills there twice. The fake server keeps
# what Aseprite keeps: the colour as sent in RGB, the nearest palette red otherwise.
_MODES = """
const LAYERS = [{ name: "Bottom", isVisible: true, opacity: 255, stackIndex: 1 },
                { name: "Top", isVisible: true, opacity: 255, stackIndex: 2 }];
const settleAll = async () => { await T.settle(); await saving; await T.settle(); };
const run = async (mode) => {
  sprite(4, 1, LAYERS); doc.mode = mode;
  lay.data = null; lay.target = null; lay.asking = ""; lay.token += 1;
  const file = new Map([["1,0", "#ff0000ff"], ["2,0", "#ff0000ff"], ["3,0", "#ff0000ff"]]);
  const row = () => [0, 1, 2, 3].map((x) => file.get(x + ",0") || "#00000000");
  T.route("/api/pixels", () => ({ status: 200, body: { rows: [row()] } }));
  T.route("/api/edit", (q) => {
    for (const p of q.body.pixels) file.set(p.x + "," + p.y, mode === "rgb" ? p.color + "ff" : "#ff0000ff");
    return { status: 200, body: {} };
  });
  T.requests.length = 0;
  askLayer(); await settleAll();
  commit(new Map([["0,0", "#fe0101"]]), targetNow()); await settleAll();
  const L = layerFor(targetNow());
  const held = L ? colourIn(L.data, 4, 0, 0) : "dropped";
  pen.tool = "fill"; pen.ink = "#00ff00"; pen.dither = false;
  // The first press waits for the layer when it was dropped; the second fills.
  for (let press = 0; press < 2; press++) {
    fire("pointerdown", over(0, 0)); fire("pointerup", over(0, 0)); await settleAll();
  }
  const fills = edits().slice(1).map((e) => e.body.pixels.length);
  pen.tool = "pencil";
  return { held, fills, reads: T.requests.filter((r) => r.path.startsWith("/api/pixels?")).length };
};
"""


@pytest.mark.parametrize("mode, held, fills, reads", [
    ("indexed", "dropped", [4], 2),
    ("gray", "dropped", [4], 2),
    ("rgb", "#fe0101", [1, 1], 1),
    # A mode the page does not know is treated as not RGB, on purpose: the layer is read
    # again rather than trusted to be what was sent.
    ("", "dropped", [4], 2),
    ("something new", "dropped", [4], 2),
])
def test_where_the_file_keeps_another_colour_a_write_drops_the_layer(tmp_path, mode, held, fills, reads):
    seen = _run(_canvas(_MODES + "return await run(MODE);".replace("MODE", json.dumps(mode))), tmp_path)

    # Indexed and grayscale: the fill covers the 4 pixels the file holds as red, not the 1
    # the page would have believed, because the layer was read again after the write.
    assert seen == {"held": held, "fills": fills, "reads": reads}


_QUICK = """
const LAYERS = [{ name: "Bottom", isVisible: true, opacity: 255, stackIndex: 1 },
                { name: "Top", isVisible: true, opacity: 255, stackIndex: 2 }];
const settleAll = async () => { await T.settle(); await saving; await T.settle(); };
// The layer is asked for 300 ms after the stage settles: fire that timer.
const settled = async () => {
  const i = T.pending().findIndex((t) => t.ms === 300);
  if (i >= 0) await T.fire(i);
  await settleAll();
};
sprite(8, 8, LAYERS);
doc.frames = Array.from({ length: 8 }, () => ({ duration: 0.1 }));
const picture = doc.buf;
frameBitmap = async () => picture; toBuffer = () => picture;
lay.data = null; lay.target = null; lay.asking = ""; lay.token += 1;
let reads = 0;
T.route("/api/pixels", () => {
  reads += 1;
  return { status: 200, body: { rows: Array.from({ length: 8 }, () => Array(8).fill("#00000000")) } };
});
"""


def test_playing_frames_reads_no_layer_and_stopping_reads_it_once(tmp_path):
    seen = _run(_canvas(_QUICK + """
doc.playing = 1;
for (let lap = 0; lap < 3; lap++) for (let f = 1; f <= 8; f++) { await showFrame(f); await T.settle(); }
await settled();
const whilePlaying = reads;
stopPlaying(); await settled();
return { whilePlaying, afterStop: reads };
"""), tmp_path)

    assert seen == {"whilePlaying": 0, "afterStop": 1}       # 24 frames shown, none read


def test_stepping_through_frames_quickly_reads_the_layer_once_after_the_stage_settles(tmp_path):
    seen = _run(_canvas(_QUICK + """
await showFrame(1); await settled(); reads = 0;
for (let i = 0; i < 6; i++) { key("."); await T.settle(); }
const whileStepping = reads;
const waiting = T.pending().filter((t) => t.ms === 300).length;
await settled();
return { whileStepping, waiting, settled: reads };
"""), tmp_path)

    assert seen == {"whileStepping": 0, "waiting": 1, "settled": 1}


def test_a_tool_that_needs_the_layer_asks_at_once_without_waiting_for_the_stage_to_settle(tmp_path):
    seen = _run(_canvas(_QUICK + """
await showFrame(1); await settled(); reads = 0;
key("."); await T.settle();
const before = reads;
pen.tool = "fill"; pen.ink = "#0000ff";
fire("pointerdown", over(4, 4)); fire("pointerup", over(4, 4)); await settleAll();
return { before, afterTool: reads };
"""), tmp_path)

    assert seen == {"before": 0, "afterTool": 1}


@pytest.mark.parametrize("path, start", [
    ("/api/undo", "undo()"),
    ("/api/redo", "redo()"),
    ("/api/transform", 'manual("/api/transform", { file: doc.file, action: "flip", axis: "horizontal" })'),
])
def test_while_an_undo_redo_or_transform_waits_no_tool_works_from_the_layer(tmp_path, path, start):
    seen = _run(_canvas(_LAYER_LIFE + """
await ready();
const gate = T.deferred();
T.route("/api/edit", async () => { await gate.promise; return { status: 200, body: {} }; });
commit(new Map([["1,1", "#ff0000"]]), targetNow());           // a write on its way to the file
T.route(PATH, async () => ({ status: 200, body: { restored: [], removed: [] } }));
START;                                                         // and the change behind it
await T.settle();
const unknown = !known();
const before = edits().length;
pen.tool = "fill"; pen.ink = "#0000ff";
fire("pointerdown", over(4, 4)); fire("pointerup", over(4, 4)); await T.settle();
const filled = edits().length - before;
pen.tool = "pencil";
gate.go(); await T.settle();
return { unknown, filled };
""".replace("PATH", json.dumps(path)).replace("START", start)), tmp_path)

    assert seen == {"unknown": True, "filled": 0}       # the fill waits instead of working from old pixels


def test_a_write_past_the_canvas_edge_does_not_wrap_into_the_next_row_of_the_layer(tmp_path):
    seen = _run(_canvas(_MODES + """
sprite(4, 2, LAYERS);
lay.data = null; lay.target = null; lay.asking = ""; lay.token += 1;
const blank = () => Array(4).fill("#00000000");
T.route("/api/pixels", () => ({ status: 200, body: { rows: [blank(), blank()] } }));
T.route("/api/edit", () => ({ status: 200, body: {} }));
askLayer(); await settleAll();
const pixels = [["4,0", "#ff0000"], ["-1,1", "#ff0000"], ["1,5", "#ff0000"], ["3,1", "#00ff00"]];
commit(new Map(pixels), targetNow());
await settleAll();
const L = layerFor(targetNow());
const cells = [];
for (let y = 0; y < 2; y++) for (let x = 0; x < 4; x++) cells.push(colourIn(L.data, 4, x, y));
return cells;
"""), tmp_path)

    assert seen == ["#00000000"] * 7 + ["#00ff00"]        # only the pixel on the canvas landed


@pytest.mark.parametrize("mode, filled", [("indexed", 0), ("rgb", 1)])
def test_a_write_still_waiting_is_counted_in_the_layer_only_where_the_file_keeps_what_was_sent(
        tmp_path, mode, filled):
    seen = _run(_canvas(_LAYER_LIFE + """
await ready(); doc.mode = MODE;
const gate = T.deferred();
T.route("/api/edit", async () => { await gate.promise; return { status: 200, body: {} }; });
commit(new Map([["1,1", "#ff0000"]]), targetNow());          // on its way to the file
await T.settle();
const writes = () => lineJobs.filter((job) => job.kind === "write").length;
const before = writes();
pen.tool = "fill"; pen.ink = "#0000ff";
fire("pointerdown", over(4, 4)); fire("pointerup", over(4, 4)); await T.settle();
const filled = writes() - before;
gate.go(); await T.settle();
return filled;
""".replace("MODE", json.dumps(mode))), tmp_path)

    assert seen == filled       # an indexed or grayscale layer is read again first; RGB is not


# ---- a write keeps the colour mode of the sprite it was asked for ----------------------------

_ONE_LAYER = """
const ONE = [{ name: "Layer 1", isVisible: true, opacity: 255, stackIndex: 1 }];
const settleAll = async () => { await T.settle(); await saving; await T.settle(); };
"""


def test_a_write_answered_while_another_sprite_is_on_the_stage_still_drops_its_own_layer(tmp_path):
    # Sprite x is indexed, y is RGB and the same size. A stroke on x waits at the server, the
    # person opens y, the write is answered, and back on x the layer is read again.
    seen = _run(_canvas(_ONE_LAYER + """
const LAYERS = [{ name: "Bottom", isVisible: true, opacity: 255, stackIndex: 1 },
                { name: "Top", isVisible: true, opacity: 255, stackIndex: 2 }];
sprite(4, 1, LAYERS); doc.file = "x.aseprite"; doc.mode = "indexed";
const file = new Map([["1,0", "#ff0000ff"], ["2,0", "#ff0000ff"], ["3,0", "#ff0000ff"]]);
const gate = T.deferred();
const row = () => [0, 1, 2, 3].map((x) => file.get(x + ",0") || "#00000000");
T.route("/api/pixels", () => ({ status: 200, body: { rows: [row()] } }));
T.route("/api/edit", async (q) => {
  await gate.promise;
  if (q.body.file === "x.aseprite") for (const p of q.body.pixels) file.set(p.x + "," + p.y, "#ff0000ff");
  return { status: 200, body: {} };
});
T.route("/api/preview", () => ({ status: 500, body: { error: "not now" } }));
askLayer(); await settleAll();
commit(new Map([["0,0", "#fe0101"]]), targetNow()); await T.settle();
doc.file = "y.aseprite"; doc.mode = "rgb";                      // the person opens another sprite
gate.go(); await settleAll();
doc.file = "x.aseprite"; doc.mode = "indexed";                  // and comes back
const L = layerFor(targetNow());
return { file: file.get("0,0"), held: L ? colourIn(L.data, 4, 0, 0) : "dropped" };
"""), tmp_path)

    # The file stored the palette red, not the colour sent, so the page must not hold the latter.
    assert seen == {"file": "#ff0000ff", "held": "dropped"}


_BIG_FILL = _ONE_LAYER + """
// The stage: black all over but the one empty pixel the fill is tried on, so its region is small.
const walled = (canvas) => {
  canvas.ctx.fillStyle = "#000000"; canvas.ctx.fillRect(0, 0, 300, 300); canvas.ctx.clearRect(5, 5, 1, 1);
};
// Fills sent or queued: a write held at the server keeps the ones behind it from being sent.
const writes = () => edits().length + lineJobs.filter((job) => job.kind === "write").length;
const fillTries = async () => {
  const before = writes();
  pen.tool = "fill"; pen.ink = "#00ff00"; pen.dither = false;
  fire("pointerdown", over(5, 5)); fire("pointerup", over(5, 5));
  await T.settle();
  pen.tool = "pencil";
  return writes() - before;
};
T.route("/api/preview", () => ({ status: 500, body: { error: "not now" } }));
pen.perfect = false; pen.size = 1; pen.ink = "#fe0101";
"""


def test_on_a_large_indexed_sprite_a_fill_waits_until_the_picture_is_read_back_after_a_stroke(tmp_path):
    seen = _run(_canvas(_BIG_FILL + """
let hold = T.deferred();
T.route("/api/edit", async () => { await hold.promise; return { status: 200, body: {} }; });
walled(sprite(300, 300, ONE)); doc.mode = "indexed"; doc.painted = false;
pen.tool = "pencil";
fire("pointerdown", over(6, 5)); fire("pointerup", over(6, 5)); await T.settle();
const whileWaiting = await fillTries();
hold.go(); await settleAll();                  // answered; the read back fails (preview 500)
const afterAnswer = await fillTries();
return { whileWaiting, afterAnswer };
"""), tmp_path)

    # The picture shows the colours asked for, not those an indexed file keeps, so it does not
    # stand in for the layer until it has been read back.
    assert seen == {"whileWaiting": 0, "afterAnswer": 0}


def test_on_a_large_rgb_sprite_the_same_fill_goes_ahead_at_once(tmp_path):
    seen = _run(_canvas(_BIG_FILL + """
T.route("/api/edit", async () => ({ status: 200, body: {} }));
walled(sprite(300, 300, ONE)); doc.mode = "rgb"; doc.painted = false;
pen.tool = "pencil";
fire("pointerdown", over(6, 5)); fire("pointerup", over(6, 5)); await settleAll();
return await fillTries();
"""), tmp_path)

    assert seen == 1


def test_a_write_to_another_frame_of_this_sprite_does_not_carry_the_pictures_version_forward(tmp_path):
    seen = _run(_canvas(_ONE_LAYER + """
sprite(8, 8, ONE);
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
T.route("/api/preview", () => ({ status: 500, body: { error: "not now" } }));
const before = shownIsCurrent();
commit(new Map([["1,1", "#ff0000"]]), { file: doc.file, frame: 2, layer: "Layer 1", exact: true });
await settleAll();
const otherFrame = shownIsCurrent();           // the two frames may share a cel: the picture may be old
sprite(8, 8, ONE);
commit(new Map([["1,1", "#ff0000"]]), { file: "other.aseprite", frame: 1, layer: "Layer 1", exact: true });
await settleAll();
return { before, otherFrame, otherFile: shownIsCurrent() };
"""), tmp_path)

    assert seen == {"before": True, "otherFrame": False, "otherFile": True}


def test_a_selection_write_whose_target_left_the_stage_does_not_mark_the_stage_painted(tmp_path):
    seen = _run(_canvas(_ONE_LAYER + """
sprite(8, 8, ONE);
doc.painted = false;
T.route("/api/preview", () => ({ status: 500, body: { error: "not now" } }));
const away = { file: "other.aseprite", frame: 1, layer: "Layer 1", exact: true };
await lineWrite(away, async () => ({ pixels: new Map([["1,1", "#ff0000"]]) }));
await settleAll();
const awayPainted = doc.painted;
await lineWrite(targetNow(), async () => ({ pixels: new Map([["2,2", "#ff0000"]]) }));
return { awayPainted, onStagePainted: doc.painted };
"""), tmp_path)

    assert seen == {"awayPainted": False, "onStagePainted": True}
