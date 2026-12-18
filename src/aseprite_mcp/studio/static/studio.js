"use strict";
// Aseprite Studio. Everything shown here is model output, tool output or a file name,
// so every node is built with textContent and nothing is ever parsed as markup.

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
};
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

// The launch link carries a ticket that works once. The page trades it for a session
// token, keeps that in memory (and in this tab's session storage, so a reload works),
// and takes the ticket out of the address bar. Every request then carries the token.
let TOKEN = "";
function api(path, body) {
  const options = { headers: { "X-Studio-Token": TOKEN } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  return fetch(path, options);
}
// How long a call waits before it counts as failed (issue 304): longer than two of the
// server's Aseprite runs, each bounded by its own timeout, which the state reports. Without
// it, a request the server took and never answered would hold every write behind it.
let serverTimeout = 90;
function takeServerTimeout(seconds) {
  const value = Number(seconds);
  if (Number.isFinite(value) && value > 0) serverTimeout = value;
}
function callBound() { return (2 * serverTimeout + 30) * 1000; }
async function call(path, body) {
  let timer = 0;
  const late = new Promise((resolve) => { timer = setTimeout(() => resolve(null), callBound()); });
  const answer = (async () => { const reply = await api(path, body); return { reply, data: await reply.json().catch(() => ({})) }; })();
  answer.catch(() => {});      // one that fails after the bound has nobody left to tell
  let got;
  try { got = await Promise.race([answer, late]); } catch (problem) { clearTimeout(timer); return { ok: false, error: "The studio is not answering. Is it still running?" }; }
  clearTimeout(timer);
  // The request may still land. The message claims nothing about what happens next: a
  // write that was answered late drops the held layer and marks the stage out of date, but
  // whether the frame is read at once depends on what else is waiting and on the frame shown.
  if (got === null) return { ok: false, late: true, error: "The studio did not answer in time, so it may or may not have been kept." };
  const { reply, data } = got;
  // `outside`: an undo or redo the person has to confirm first (see stepBack). `stale`: a
  // write refused because the file changed outside the studio (see `stamps`).
  if (!reply.ok) {
    const refused = { ok: false, error: data.error || "The studio refused that.", outside: data.outside === true };
    if (data.stale === true) refused.stale = true;
    return refused;
  }
  return Object.assign({ ok: true }, data);
}
function toast(text, bad) {
  const node = el("div", bad ? "toast bad" : "toast", text);
  $("toasts").append(node);
  setTimeout(() => node.remove(), bad ? 6000 : 2600);
}
// ---- the file's stamp (issue 303) --------------------------------------------------------
// What the server last said each file was ("<mtime ns>-<size>"), from the sprite's
// description, each layer read and each write's answer. A pixel write sends the stamp held
// when it is sent, inside the write line, so a chain of the page's own writes passes: each
// answer brings the stamp the next one sends. A write the server refuses because the file
// was changed outside the studio (Aseprite, an MCP client) wrote nothing, and the file is
// read again. A file with no stamp held sends none and is not compared, which is where any
// doubt goes: a turn of Claude's may change any file, an undo replaces files, and a write
// answered too late (issue 304) may or may not have landed, and one that failed may have
// stopped part way (a new tile added, its pixels refused), so each of those forgets stamps
// rather than keep one that would refuse the next stroke wrongly.
const stamps = new Map();
// Files found changed outside the studio whose sprite is being read again. Until that read
// answers, a write to one is refused here rather than sent: it was drawn on pixels the
// file no longer has, and with the stamp forgotten nothing would stop it on the server.
const rereading = new Set();
const REREADING = "The file changed outside the studio and is being read again. Draw it again once it shows.";
// Nothing is kept while a turn of Claude's runs: a stamp read part way through may be older
// than the turn's last write. The full read when the turn ends takes the stamp afresh.
function noteStamp(file, answer) {
  if (!file || !answer || app.busy) return;
  if (answer.late || answer.ok === false) stamps.delete(file);
  else if (typeof answer.stamp === "string") stamps.set(file, answer.stamp);
}
function withStamp(body) {
  const stamp = stamps.get(body.file);
  return stamp ? Object.assign({}, body, { expect: stamp }) : body;
}
const CHANGED_OUTSIDE = "This file was changed outside the studio, so it has been read again.";
// The file on the stage changed underneath the page: what is held of its layer is dropped
// and the sprite read again (which cancels a transform under way). `said` is false when the
// refused write's own message has said so already.
function changedOutside(file, said) {
  stamps.delete(file);
  if (file !== doc.file || rereading.has(file)) return;
  rereading.add(file);
  forgetLayer();
  if (said !== false) toast(CHANGED_OUTSIDE);
  reopen(file);
}
// On coming back to the window, when nothing is under way (no stroke, nothing in the write
// line, no turn of Claude's): one cheap question to the server, and the sprite is read again
// if someone else changed it meanwhile. Anything that starts while the question is out
// makes the answer moot, and it is dropped.
async function checkOutside() {
  const file = doc.file, known = stamps.get(file);
  const idle = () => file === doc.file && !app.busy && !drag.on && !lineJobs.length && stamps.get(file) === known;
  if (!file || !idle()) return;
  // With no stamp held there is nothing to compare with, and adopting the file's stamp now
  // would bless pixels the page read before it: the sprite is read again instead, quietly,
  // which takes its stamp with its pixels.
  if (!known) { changedOutside(file, false); return; }
  const got = await call("/api/stamp?" + new URLSearchParams({ file }));
  if (!got.ok || !idle() || got.stamp === known) return;
  changedOutside(file);
}

// ---- pixel icons ----------------------------------------------------------------------
// Drawn from grids, in the colour of the text around them. A pixel-art tool can draw its
// own icons, and this way the page ships no image files and no icon font.
const ICONS = {
  moon:   ["....####...", "..######...", ".#####.....", ".####......", "####.......", "####.......", "####.......", ".####....#.", ".#####..##.", "..#######..", "....####..."],
  pencil: [".......##", "......###", ".....###.", "....###..", "...###...", "..###....", ".###.....", "##.......", "#........"],
  eraser: ["....###..", "...#####.", "..#######", ".#######.", "#######..", "######...", ".####....", "..##.....", "........."],
  fill:   ["...#.....", "..#.#....", ".#...#...", "#.....#.#", ".#...#..#", "..#.#..##", "...#...##", "........#", "........."],
  line:   ["........#", ".......#.", "......#..", ".....#...", "....#....", "...#.....", "..#......", ".#.......", "#........"],
  rect:   ["#########", "#.......#", "#.......#", "#.......#", "#.......#", "#.......#", "#.......#", "#.......#", "#########"],
  picker: [".......##", "......###", ".....###.", "...####..", "...###...", "..#.#....", ".#.#.....", "#.#......", "##......."],
  hand:   ["...#.#...", "..#####..", "..#####.#", "#.######.", "########.", ".#######.", ".######..", "..#####..", "..####..."],
  mirror: ["....#....", "..#.#.#..", ".##.#.##.", "###.#.###", ".##.#.##.", "..#.#.#..", "....#....", "....#....", "....#...."],
  ellipse: ["..#####..", ".#.....#.", "#.......#", "#.......#", "#.......#", "#.......#", "#.......#", ".#.....#.", "..#####.."],
  shade:  ["..#####..", ".#..####.", "#...#####", "#...#####", "#...#####", "#...#####", "#...#####", ".#..####.", "..#####.."],
  select: ["##.##.##.", "#.......#", ".........", "#.......#", "#.......#", ".........", "#.......#", "#.......#", ".##.##.##"],
  lasso:  ["..#####..", ".#.....#.", "#.......#", "#.......#", ".#.....#.", "..##.##..", "....#....", "...#.....", "...##...."],
  solid:  [".........", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", "........."],
  dither: ["#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#"],
  perfect: ["#........", "#........", ".#.......", "..#......", "...##....", ".....#...", "......#..", ".......#.", "........#"],
  picklayer: [".......##", "......###", ".....###.", "....###..", "...#.#...", "..#.#....", ".........", "#########", "#########"],
  wand:   ["......#.#", ".......#.", "......#.#", ".....#...", "....#....", "...#.....", "..#......", ".#.......", "#........"],
  gradient: ["####.#.#.", "#####.#..", "####.#.#.", "#####.#..", "####.#.#.", "#####.#..", "####.#.#.", "#####.#..", "####.#.#."],
  swap:   ["..#......", ".##......", "#######..", ".##...#..", "..#...#..", "..#...#..", "..#...##.", "..######.", "......#.."],
};
// Each pixel of an icon is a whole number of device pixels (two CSS pixels at 100%, three
// device pixels at 150%), so its 1 pixel strokes stay sharp at every display scaling.
function paintIcons() {
  const ratio = window.devicePixelRatio || 1, per = Math.max(1, Math.round(2 * ratio)) / ratio;
  for (const canvas of document.querySelectorAll("canvas[data-icon]")) {
    const rows = ICONS[canvas.dataset.icon];
    canvas.style.width = canvas.width * per + "px"; canvas.style.height = canvas.height * per + "px";
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = getComputedStyle(canvas.parentElement).color;
    rows.forEach((row, y) => { for (let x = 0; x < row.length; x++) if (row[x] === "#") ctx.fillRect(x, y, 1, 1); });
  }
}

// ---- state ----------------------------------------------------------------------------
// Below 1, one screen pixel shows several sprite pixels, so a large sheet can be seen whole.
const ZOOMS = [0.125, 0.25, 0.5, 1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64];
const KEY_ZOOMS = { 1: 1, 2: 2, 3: 4, 4: 8, 5: 16, 6: 32 };      // the number keys, as in Aseprite
const ERASE = "#00000000";
const app = { busy: false, state: null, steps: new Map(), files: [], thumbs: 0, unsaved: false };
const doc = {                      // the sprite on the stage
  // `layer` is the address of the layer drawn on (`#2`, `#3/1`: see `leaves`), which is
  // what every read and write names; `layerName` is only what is shown (issue 305).
  // `known` is the layer stack the page expects the file to hold (`shapeOf`): as it was
  // last read, with the page's own layer changes since applied to it (`expectChange`), so
  // `layer` and `known` always count addresses the same way. `layerLost` is set when the
  // page deleted the layer drawn on, so the layer taken instead is said.
  file: null, w: 0, h: 0, frame: 1, frames: [], layers: [], layer: null, layerName: null, palette: [],
  known: null, layerLost: false,
  buf: null, onion: [], version: 0, cache: new Map(), playing: null, reel: Promise.resolve(),
  loading: 0, opening: 0, used: [], usedFor: "", retired: [],
  shown: null,                     // which file, frame and size `buf` is a picture of
  painted: false,                  // strokes are painted on `buf` that it was not read with
  mode: "", tags: [], entry: -1, tag: null,   // colour mode, tags, the chosen palette entry and tag
};
// The pen. `ink` draws with the left button and `second` with the right; X swaps them.
// `dither` is false or a pattern ("checker", "25", "75"); `symmetry` is "off", "lr" (left
// and right of a vertical axis), "tb" (above and below a horizontal one) or "both". The
// fill and the magic wand share `contiguous`, `tolerance`, `eight` and `sampleAll`.
const pen = { tool: "pencil", ink: "#f4f0e0", second: "#1a1c2c", size: 1, shape: "square", symmetry: "off",
              solid: false, dither: false, perfect: true, pickLayer: false,
              contiguous: true, tolerance: 0, eight: false, sampleAll: false, wandMode: "replace",
              bayer: 4, steps: 2, recent: [] };
// The selected area, what was copied, a move in progress. `rect` is the selection's box;
// a free-form selection also carries `rect.mask`, a row per y of true or false, and a box
// with no mask is selected whole. The mask lives on the box object so that every place
// that drops or replaces the box drops its mask with it.
const sel = { rect: null, clip: null, moving: null };
// An on-canvas transform under way (see "the on-canvas transform"), or null.
let carry = null;
let applying = null;               // a committed transform whose write has not been answered yet
// The view: none of it is ever written into a sprite. `tiled` is "off", "both", "x" or "y";
// onion skin shows `before` and `after` frames (0 to 3 each) at `onionAlpha`, tinted red
// before and blue after with `tint`, and only within the chosen tag with `onionTag`.
const cam = { zoom: 8, x: 0, y: 0, grid: true, onion: false, sheet: false, tiled: "off", rulers: true, snap: true,
              before: 1, after: 0, onionAlpha: 0.3, tint: false, onionTag: false, mini: false, miniScale: 1 };
// A gesture on the stage. `id` is the pointer that began it, and no other pointer touches
// it. `stroke` maps "x,y" to the colour each pixel gets; `before` maps the same keys to
// what the stage and the layer showed there first, so the stroke can be taken back.
// `preview` is a shape's or a fill's pixel set before it is put down; `snap` is the stage's
// picture when the stroke began, read once.
// `colour` is what the gesture draws with (the ink, or the second colour for the right
// button); `mods` the Shift, Alt and Ctrl held; `handle` a guide, the symmetry axis or the
// reference image being dragged; `gradient` the pixels a gradient drag would put down.
// `xform` a transform handle being dragged; `targets` what the drag snaps to, fixed when it
// starts; `snapped` the target it is on now ({ x, y }, either null), drawn as a line.
const drag = { on: false, pan: false, id: null, stroke: null, before: null, path: null, outline: null, tiles: null,
               from: null, to: null, px: 0, py: 0, preview: null, snap: null, full: false, selWas: null, where: null, layer: null,
               colour: null, mods: null, handle: null, gradient: null, region: null, bands: null, picked: 0,
               xform: null, targets: null, snapped: null };
const view = $("view");
const vctx = view.getContext("2d");

// ---- colours --------------------------------------------------------------------------
function hex(r, g, b, a) {
  const part = (n) => n.toString(16).padStart(2, "0");
  return "#" + part(r) + part(g) + part(b) + (a === 255 ? "" : part(a));
}
function setInk(colour) {
  if (colour === ERASE) return;
  pen.ink = colour.slice(0, 7);
  $("ink").style.backgroundColor = pen.ink;
  $("inkpick").value = pen.ink;
  markSwatches();
}
function setSecond(colour) {
  if (colour === ERASE) return;
  pen.second = colour.slice(0, 7);
  $("second").style.backgroundColor = pen.second;
  $("secondpick").value = pen.second;
}
function swapColours() { const ink = pen.ink; setInk(pen.second); setSecond(ink); }
// The colours drawn with lately, newest first, at most twelve, each once.
function recentWith(recent, colour, most) { return [colour, ...recent.filter((c) => c !== colour)].slice(0, most); }
function addRecent(colour) {
  if (!colour || colour === ERASE || pen.recent[0] === colour) return;
  pen.recent = recentWith(pen.recent, colour, 12);
  const row = $("recent");
  row.replaceChildren(el("span", "", "Recent"));
  for (const c of pen.recent) row.append(swatch(c));
  markSwatches();
}
function markSwatches() {
  for (const node of document.querySelectorAll(".sw")) {
    const on = node.dataset.colour === pen.ink;
    node.classList.toggle("on", on);
    node.setAttribute("aria-pressed", String(on));
  }
}
function swatch(colour) {
  const node = el("button", "sw");
  node.type = "button";
  node.dataset.colour = colour.slice(0, 7);
  node.title = colour;
  node.setAttribute("aria-label", "Draw with " + colourWords(colour));
  const fill = el("i");
  fill.style.backgroundColor = colour;
  node.append(fill);
  node.onclick = () => { setInk(colour); setTool(pen.tool === "eraser" || pen.tool === "picker" ? "pencil" : pen.tool); };
  return node;
}
// The colours a picture uses and how often, counted as numbers: a colour's text is made
// once per colour and not once per pixel.
function colourCounts(data) {
  const counts = new Map();
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] === 0) continue;
    const packed = ((data[i] << 24) | (data[i + 1] << 16) | (data[i + 2] << 8) | data[i + 3]) >>> 0;
    counts.set(packed, (counts.get(packed) || 0) + 1);
  }
  const named = new Map();
  for (const [packed, count] of counts) named.set(hex(packed >>> 24, (packed >>> 16) & 255, (packed >>> 8) & 255, packed & 255), count);
  return named;
}
// The swatches are counted from the whole frame, so they wait until the stage has been
// still for a moment and are never counted while the animation plays.
const swatchesLater = { timer: 0 };
function swatchesSoon() {
  clearTimeout(swatchesLater.timer);
  swatchesLater.timer = setTimeout(() => { swatchesLater.timer = 0; if (!doc.playing) showSwatches(); }, 250);
}
function showSwatches() {
  const box = $("swatches");
  box.replaceChildren();
  if (!doc.buf) return;
  const counts = colourCounts(doc.buf.getContext("2d").getImageData(0, 0, doc.buf.width, doc.buf.height).data);
  doc.used = [...counts.keys()].filter((colour) => colour.length === 7);
  doc.usedFor = doc.file + "|" + doc.frame + "|" + doc.version;
  const used = [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 40).map((entry) => entry[0]);
  box.append(el("span", "", used.length ? "In this frame" : "Nothing drawn yet"));
  for (const colour of used) box.append(swatch(colour));
  const extra = doc.palette.filter((colour) => !counts.has(colour.slice(0, 7)) && !colour.endsWith("00")).slice(0, 32);
  if (extra.length > 1) {
    box.append(el("span", "", "  Palette"));
    for (const colour of extra) box.append(swatch(opaque(colour)));
  }
  markSwatches();
}

// ---- loading a sprite ------------------------------------------------------------------
function previewUrl(file, frame, extra) {
  const query = new URLSearchParams(Object.assign({ file, frame: String(frame), scale: "1", v: String(doc.version), s: TOKEN }, extra || {}));
  return "/api/preview?" + query;
}
const frameBlobs = new WeakMap();      // each frame read, as the file came, for its thumbnail
async function frameBitmap(frame) {
  const key = doc.file + "|" + frame + "|" + doc.version;
  if (doc.cache.has(key)) return doc.cache.get(key);
  const reply = await api(previewUrl(doc.file, frame));
  if (!reply.ok) throw new Error((await reply.json().catch(() => ({}))).error || "The frame could not be read.");
  const blob = await reply.blob(), bitmap = await createImageBitmap(blob);
  frameBlobs.set(bitmap, blob);
  doc.cache.set(key, bitmap);
  return bitmap;
}
// A frame's thumbnail in the strip after a write. When the stage is about to read the same
// frame back, that one read serves both (`thumbOwed`), instead of the strip asking for the
// same picture again.
function thumbAfterWrite(where) {
  if (waiting === 0 && where.frame === doc.frame) return;
  for (const cell of $("frames").children) if (Number(cell.dataset.frame) === where.frame) setThumb(cell.firstElementChild, previewUrl(where.file, where.frame));
}
// The strip picture owed by a write, keyed by file, frame and version, so it is given only
// to the strip of the file it was read from, as that file still is.
function thumbKey(file, frame, version) { return file + "|" + frame + "|" + version; }
// Object URLs given to strip pictures and not yet let go, by picture. Each is revoked once
// its picture has loaded or failed, when the picture is given another source, and when the
// strip is built again (a picture taken out before it loaded may never say either).
const thumbUrls = new Map();
function letThumbGo(img) {
  const url = thumbUrls.get(img);
  if (!url) return;
  thumbUrls.delete(img);
  URL.revokeObjectURL(url);
}
function letThumbsGo() { for (const img of [...thumbUrls.keys()]) letThumbGo(img); }
function setThumb(img, src, url) {
  letThumbGo(img);
  if (url) {
    thumbUrls.set(img, url);
    const done = () => { if (thumbUrls.get(img) === url) letThumbGo(img); };    // the picture shown keeps what it needs
    img.addEventListener("load", done, { once: true });
    img.addEventListener("error", done, { once: true });
  }
  img.src = src;
}
// Gives frame `frame` of `file` its strip picture after a write, if one is owed and the
// file is still the one shown: from the stage's own read (`bitmap`), or, when that read
// failed or the file has changed since, by the strip asking for it itself.
function thumbOwed(file, frame, version, bitmap) {
  if (doc.thumbFor !== thumbKey(file, frame, version)) return;
  doc.thumbFor = null;
  if (doc.file !== file) return;
  // The same file changed again while this was read (another write): the picture read is
  // already old, so the strip asks for the frame as the file is now.
  const blob = bitmap && doc.version === version ? frameBlobs.get(bitmap) : null;
  for (const cell of $("frames").children) {
    if (Number(cell.dataset.frame) !== frame) continue;
    let url = null;
    try { url = blob ? URL.createObjectURL(blob) : null; } catch (problem) { url = null; }
    setThumb(cell.firstElementChild, url || previewUrl(file, frame), url);
  }
}
function toBuffer(bitmap) {
  const canvas = document.createElement("canvas");
  canvas.width = doc.w; canvas.height = doc.h;
  canvas.getContext("2d", { willReadFrequently: true }).drawImage(bitmap, 0, 0);
  return canvas;
}
// The frames read so far are let go when the file changes. A bitmap holds memory outside
// the page's own until it is closed, so they are closed, but only once the stage has its
// next picture: one may still be on its way into a frame being shown.
function dropCache() {
  doc.retired.push(...doc.cache.values());
  doc.cache.clear();
}
function closeRetired() {
  const kept = new Set(doc.cache.values());
  for (const bitmap of doc.retired) if (!kept.has(bitmap) && bitmap && typeof bitmap.close === "function") bitmap.close();
  doc.retired = [];
}
// A frame that cannot be read leaves the last good picture on the stage with a note and a
// Retry button, never an empty stage. Drawing stays possible when that picture is of the
// frame being drawn on as the file is now; when it is of another frame, another size or
// an older version of the file (read before an Undo or a turn of Claude's), it is shown and
// not drawn on, since a stroke would land on something other than what was seen.
function shownIsCurrent() {
  const s = doc.shown;          // null for a picture put on the stage some other way than showFrame
  return Boolean(doc.buf) && (!s || (s.file === doc.file && s.frame === doc.frame && s.w === doc.w && s.h === doc.h && s.version === doc.version));
}
function showStageNote(text) {
  const note = $("stagenote");
  note.hidden = !text;
  note.firstElementChild.textContent = text || "";
}
async function showFrame(frame) {
  if (!doc.file) return;
  const ticket = ++doc.loading;
  doc.frame = clamp(frame, 1, doc.frames.length || 1);
  carrying();                      // another frame cancels a transform
  const want = doc.frame, version = doc.version, file = doc.file;
  let buf = null, skins = [], problem = null, bitmap = null;
  try {
    bitmap = await frameBitmap(want);
    buf = toBuffer(bitmap);
    if (cam.onion) skins = await onionSkins(want);
  } catch (failure) { problem = failure; }
  thumbOwed(file, want, version, bitmap);      // only to this file's strip, as it still is
  if (ticket !== doc.loading) return;          // something newer was asked for meanwhile
  markCells();
  showFrameButtons();
  if (problem) {
    showStageNote((problem.message || "The frame could not be read.") + (shownIsCurrent() ? " The last picture read is shown." : ""));
    draw();
    return;
  }
  if (drag.on && !drag.pan) return;            // never swap the picture under a stroke
  doc.buf = buf; doc.onion = skins;
  doc.shown = { file: doc.file, frame: want, w: doc.w, h: doc.h, version };
  closeRetired();
  showStageNote("");
  app.unsaved = false;                         // what the stage shows is what the file holds
  showSaving();
  if (!doc.playing) swatchesSoon();
  if (cam.sheet) showSheet();
  if (version === doc.version) doc.painted = false;   // the stage is the file again
  draw();
  askLayerSoon();
  remember();
}
// The frames around `frame` that onion skin shows, each a copy of its picture (a bitmap in
// the cache is closed when the cache is let go), fainter the further it is, tinted red
// before and blue after when asked. Within the chosen tag when limited to it, and nothing
// for a frame outside that tag.
async function onionSkins(frame) {
  const tag = cam.onionTag ? chosenTag() : null, count = doc.frames.length || 1;
  const first = tag ? clamp(tag.from, 1, count) : 1, last = tag ? clamp(tag.to, first, count) : count;
  if (frame < first || frame > last) return [];
  const out = [];
  for (const f of onionFrames(frame, cam.before, cam.after, first, last)) {
    const picture = toBuffer(await frameBitmap(f.frame));
    if (cam.tint) tintPicture(picture, f.side < 0 ? "#ff4040" : "#4080ff");
    out.push({ picture, alpha: cam.onionAlpha / f.distance });
  }
  return out;
}
function tintPicture(canvas, colour) {
  const c = canvas.getContext("2d");
  c.globalCompositeOperation = "source-atop"; c.globalAlpha = 0.65; c.fillStyle = colour;
  c.fillRect(0, 0, canvas.width, canvas.height);
  c.globalCompositeOperation = "source-over"; c.globalAlpha = 1;
}
// Where the stage is, kept in the workspace so the next start reopens it. Sent once the
// stage has stayed put for a moment, so stepping through frames sends one save and not
// one per frame, and never while the animation plays.
const kept = { said: "", timer: 0 };
function remember() {
  if (!doc.file || doc.playing) return;
  clearTimeout(kept.timer);
  kept.timer = setTimeout(async () => {
    if (!doc.file || doc.playing) return;
    const now = { file: doc.file, frame: doc.frame };
    if (JSON.stringify(now) === kept.said) return;
    kept.said = JSON.stringify(now);
    const done = await call("/api/opened", now);
    if (!done.ok) kept.said = "";     // try again the next time the stage moves
  }, 800);
}
// A picture's src is set and the request goes out on its own, so nothing would otherwise
// wait for it. This settles when the picture has arrived or failed, or after a while in
// any case: a picture replaced before it loaded may never say either, and whatever waits
// on this must not wait for ever.
function arrived(img) {
  return new Promise((resolve) => { img.onload = resolve; img.onerror = resolve; setTimeout(resolve, 20000); });
}
function showReel() {
  const box = $("frames");
  const loading = [];
  letThumbsGo();
  keepFocus(box, () => {
    box.replaceChildren();
    doc.frames.forEach((info, index) => {
      const cell = el("button", "cell");
      cell.type = "button";
      cell.dataset.frame = cell.dataset.key = String(index + 1);
      cell.title = "Frame " + (index + 1) + ", " + Math.round(info.duration * 1000) + " ms";
      cell.setAttribute("aria-label", cell.title);
      const img = el("img");
      loading.push(arrived(img));
      img.src = previewUrl(doc.file, index + 1);
      img.alt = "";
      cell.append(img, el("b", "", String(index + 1)));
      cell.onclick = () => { stopPlaying(); showFrame(index + 1); };
      box.append(cell);
    });
  });
  markCells();
  showFrameButtons();
  return Promise.all(loading);
}
// Which cell is the frame on the stage, and which frames the chosen tag covers.
function markCells() {
  const tag = chosenTag();
  for (const cell of $("frames").children) {
    const number = Number(cell.dataset.frame);
    cell.classList.toggle("on", number === doc.frame);
    cell.setAttribute("aria-pressed", String(number === doc.frame));
    cell.classList.toggle("intag", Boolean(tag) && number >= tag.from && number <= tag.to);
  }
}
function showFrameButtons() {
  $("frameearlier").disabled = app.busy || !doc.file || doc.frame <= 1;
  $("framelater").disabled = app.busy || !doc.file || doc.frame >= doc.frames.length;
  $("play").disabled = !doc.playing && playOrder().length < 2;
}
function showInspector(info) {
  const facts = $("facts");
  facts.replaceChildren();
  const rows = [["File", doc.file], ["Canvas", doc.w + " x " + doc.h + " px"], ["Colour mode", info.colorMode],
                ["Frames", String(doc.frames.length)], ["Palette", info.paletteSize + " colours"],
                ["Tags", (info.tags || []).map((tag) => tag.name).join(", ") || "none"]];
  for (const [name, value] of rows) facts.append(el("dt", "", name), el("dd", "", value));
  const box = $("layers");
  const drawable = leaves(doc.layers);
  // Each part of a row is a button of its own, so the keyboard reaches all of them. The
  // name is the one that chooses the layer; a click anywhere else on the row does too.
  keepFocus(box, () => {
    box.replaceChildren();
    for (const layer of [...drawable].reverse()) {
      // Rows are told apart by address, so two layers with one name are two rows, and only
      // the one being drawn on is marked.
      const row = el("div", "layer" + (layer.address === doc.layer ? " on" : "") + (layer.isVisible ? "" : " off"));
      const which = { layer: layer.address, layer_name: layer.name };
      const eye = control("eye", layer.isVisible ? "o" : "-", "eye\n" + layer.address, (layer.isVisible ? "Hide " : "Show ") + layer.name);
      eye.title = layer.isVisible ? "Hide this layer" : "Show this layer";
      eye.onclick = (event) => { event.stopPropagation(); layerAction(Object.assign({ action: "visible", value: !layer.isVisible }, which)); };
      const up = control("nudge", "^", "up\n" + layer.address, "Move " + layer.name + " up");
      const down = control("nudge", "v", "down\n" + layer.address, "Move " + layer.name + " down");
      up.title = "Move up"; down.title = "Move down";
      // A position is counted among the top-level entries, groups included, which is how
      // the server counts it. A layer inside a group is reordered in Aseprite.
      // Every top-level layer between the two places moves by one, so the address of the
      // layer being drawn on follows the move (`restack`).
      const move = (to) => {
        const from = layer.stackIndex;
        layerAction(Object.assign({ action: "move", value: to }, which), undefined, undefined,
                    () => { doc.layer = restack(doc.layer, "", from, to); });
      };
      up.onclick = (event) => { event.stopPropagation(); move(Math.min(doc.layers.length, layer.stackIndex + 1)); };
      down.onclick = (event) => { event.stopPropagation(); move(Math.max(1, layer.stackIndex - 1)); };
      const name = control("name", layer.name, "name\n" + layer.address, "Draw on " + layer.name);
      name.title = "Draw on this layer";
      name.setAttribute("aria-pressed", String(layer.address === doc.layer));
      row.append(eye, name, el("small", "", Math.round(layer.opacity / 2.55) + "%"));
      if (!layer.nested) row.append(up, down);
      row.onclick = () => { doc.layer = layer.address; doc.layerName = layer.name; carrying(); showInspector(info); askLayer(); draw(); toast("Drawing on " + layer.name); };
      box.append(row);
    }
  });
  $("readings").hidden = true;
  showPalette();
  showTags();
  showTiles();
}
// A button inside a list row. `key` names it across a rebuild of the list.
function control(cls, text, key, label) {
  const node = el("button", cls, text);
  node.type = "button";
  node.dataset.key = key;
  node.setAttribute("aria-label", label);
  return node;
}
// A list rebuilt under the focus would drop it to the page. The control with the same
// key in the new list takes it back, so someone on the keyboard stays where they were.
function keepFocus(box, build) {
  const had = box.contains(document.activeElement) ? document.activeElement.dataset.key : undefined;
  build();
  if (had === undefined) return;
  const again = [...box.querySelectorAll("[data-key]")].find((node) => node.dataset.key === had);
  if (again) again.focus();
}
// Every layer that can be drawn on, groups opened up, each with its address: the stack
// path from the sprite down through its groups, each step a stackIndex counted from 1 at
// the bottom, as the server's `find_layer` reads it (`#2`, `#3/1`). A name need not be
// unique (a duplicated layer, or one in each of two groups); an address is (issue 305).
function leaves(layers, parent) {
  const found = [];
  for (const layer of layers || []) {
    const address = (parent ? parent + "/" : "#") + layer.stackIndex;
    if (layer.isGroup) found.push(...leaves(layer.layers, address));
    else found.push(Object.assign({}, layer, { nested: Boolean(parent), address }));
  }
  return found;
}
// The stack, groups included, as names only: a list from the bottom of { name, layers }
// (`layers` for a group). A name of null is one the page cannot know yet, the copy a
// Duplicate made, and matches any name.
function shapeOf(layers) {
  return (layers || []).map((layer) => (layer.isGroup ? { name: layer.name, layers: shapeOf(layer.layers) } : { name: layer.name }));
}
function sameName(a, b) { return a === null || b === null || a === b; }
function sameShape(a, b) {
  return a.length === b.length && a.every((x, i) => sameName(x.name, b[i].name)
    && Boolean(x.layers) === Boolean(b[i].layers) && (!x.layers || sameShape(x.layers, b[i].layers)));
}
// The list an address's last step counts in, and the entry it leads to (undefined: none).
function placeOf(shape, address) {
  let list = shape, entry;
  const steps = address.slice(1).split("/").map(Number);
  for (const [i, n] of steps.entries()) {
    entry = list && list[n - 1];
    if (i < steps.length - 1) list = entry && entry.layers;
  }
  return { list, entry, at: steps[steps.length - 1] - 1 };
}
// Every layer that can be drawn on with its address and its chain of names: its groups'
// names, then its own.
function chainsOf(shape, parent = "", above = []) {
  const out = [];
  shape.forEach((entry, i) => {
    const address = (parent ? parent + "/" : "#") + (i + 1), chain = [...above, entry.name];
    if (entry.layers) out.push(...chainsOf(entry.layers, address, chain));
    else out.push({ address, chain });
  });
  return out;
}
function sameChain(a, b) { return a.length === b.length && a.every((name, i) => sameName(name, b[i])); }
// The stack the page expects after one of its own layer changes, made on a copy.
function expectChange(shape, change) {
  const next = JSON.parse(JSON.stringify(shape)), a = change.action;
  if (a === "add") { next.push({ name: change.name }); return next; }
  if (!["remove", "duplicate", "rename", "move"].includes(a)) return next;
  const { list, entry, at } = placeOf(next, change.layer);
  if (!list || !entry) return next;
  if (a === "remove") list.splice(at, 1);
  if (a === "duplicate") list.splice(at + 1, 0, Object.assign(JSON.parse(JSON.stringify(entry)), { name: null }));
  if (a === "rename") entry.name = change.name;
  if (a === "move") { list.splice(at, 1); list.splice(change.value - 1, 0, entry); }
  return next;
}
// The address of the layer being drawn on after one layer in the group at `parent` (""
// for the sprite) left index `from` and arrived at `to`: `from` null for a layer added,
// `to` null for one removed, and null back when the layer drawn on is the one removed.
// The layers in between move up or down by one, and so does a layer inside one of them.
function restack(address, parent, from, to) {
  const prefix = parent ? parent + "/" : "#";
  if (!address || !address.startsWith(prefix)) return address;
  const rest = address.slice(prefix.length), cut = rest.indexOf("/");
  let n = Number(cut < 0 ? rest : rest.slice(0, cut));
  const tail = cut < 0 ? "" : rest.slice(cut);
  if (from !== null && n === from) {
    if (to === null) return null;
    n = to;
  } else {
    if (from !== null && n > from) n -= 1;
    if (to !== null && n >= to) n += 1;
  }
  return prefix + n + tail;
}
function parentOf(address) { const cut = address.lastIndexOf("/"); return cut < 0 ? "" : address.slice(0, cut); }
function indexOf(address) { return Number(address.slice(Math.max(address.lastIndexOf("/"), 0) + 1)); }
// `how.pixels` is the set of frames whose pixels changed and nothing else: no layer,
// frame, size or palette. Then the sprite's description (two Aseprite launches) is not
// asked for again, and only those frames are rendered again. `how.frame` is the frame to
// show, for a sprite that is not on the stage yet.
async function openFile(file, keep, how) {
  how = how || {};
  if (how.pixels && file === doc.file && doc.buf) return redrawPixels(how.pixels);
  stopPlaying();
  dropCarry("", NOT_APPLIED + " because the sprite was read again.");   // a transform under way is cancelled
  const ticket = ++doc.opening;
  doc.loading += 1;                              // whatever frame was on its way is stale now
  if (doc.file !== file) { sel.rect = null; sel.moving = null; }
  const info = await call("/api/sprite?" + new URLSearchParams({ file }));
  if (ticket !== doc.opening) return;
  rereading.delete(file);         // read again (or failing to be): see `rereading`
  if (!info.ok) {
    toast(info.error, true);
    // Another file failed to open over one whose read-again this open superseded: that
    // one is still on the stage and still marked, and every stroke on it would be refused
    // until it was opened again by hand (issue 328). It is read again now.
    if (doc.file && doc.file !== file && rereading.has(doc.file)) reopen(doc.file);
    return;
  }
  noteStamp(file, info);
  const same = doc.file === file;
  // The same sprite at a new size (cropped, scaled, rotated, by hand or by Claude): a box
  // selected on the old canvas would mask the wrong pixels, and the view was fitted to
  // the old size, so both start again as for a sprite just opened.
  const resized = same && (doc.w !== info.width || doc.h !== info.height);
  if (resized) { sel.rect = null; sel.moving = null; }
  doc.file = file; doc.w = info.width; doc.h = info.height;
  doc.frames = info.frames || [{ duration: 0.1 }];
  doc.layers = info.layers || [];
  doc.celsOpaque = info.cels_opaque === true;
  doc.palette = info.palette || [];
  doc.mode = info.colorMode || "";
  doc.tags = info.tags || [];
  if (!same) { doc.entry = -1; doc.tag = null; }
  // Which layer is the one drawn on now, against the stack the page expected (`known`):
  // anything (an undo, a turn of Claude's, a change outside) may have moved it. Never a
  // guess:
  //  * its chain of names, its groups' included, is had by no other layer, as expected and
  //    as read: it is that layer, wherever it is now (layers reordered by Claude);
  //  * a chain another layer has too, or one not yet known (a copy just made), is that
  //    layer only while the whole stack is as expected: two "body" swapped, or one removed,
  //    or any other change, and the page cannot tell which is which;
  //  * otherwise (gone, or not to be told apart) the top layer is taken, and said so.
  const drawable = leaves(doc.layers), now = shapeOf(doc.layers), known = same ? doc.known : null;
  let still = null;
  if (same && known && doc.layer) {
    const expected = chainsOf(known), read = chainsOf(now);
    const mine = expected.find((c) => c.address === doc.layer);
    const twins = (list) => list.filter((c) => mine && sameChain(c.chain, mine.chain));
    const before = twins(expected), after = twins(read);
    const unique = mine && !mine.chain.includes(null) && before.length === 1 && after.length === 1;
    const address = unique ? after[0].address : mine && sameShape(known, now) ? doc.layer : null;
    still = address && drawable.find((layer) => layer.address === address);
  } else if (same) {
    still = drawable.find((layer) => layer.address === doc.layer);
    if (still && doc.layerName !== null && still.name !== doc.layerName) still = null;
  }
  if (still) {
    doc.layer = still.address;
    doc.layerName = still.name;
  } else {
    const had = same && (doc.layer !== null || doc.layerLost), top = drawable.length ? drawable[drawable.length - 1] : null;
    doc.layer = top ? top.address : null;
    doc.layerName = top ? top.name : null;
    if (had && top) toast("The layer being drawn on is not where it was, so drawing is on " + top.name + " now.");
  }
  doc.known = now; doc.layerLost = false;
  if (!same) doc.frame = 1;
  doc.version += 1;
  dropCache();
  dropLayer();          // the file may have been changed outside the studio; read it afresh
  $("hint").hidden = true;
  $("deck").hidden = false;
  const crumb = $("crumb");
  crumb.replaceChildren(el("b", "", file), "   " + doc.w + " x " + doc.h + ", " + doc.frames.length + (doc.frames.length === 1 ? " frame" : " frames"));
  for (const row of $("list").children) row.classList.toggle("on", row.dataset.file === file);
  doc.reel = showReel();
  showInspector(info);
  if (!same && mini.timer) stopMini();
  showViewPanel();                               // this sprite's own grid, guides and axes
  await showFrame(how.frame || (keep || same ? doc.frame : 1));
  if (!same || resized) fit();
}
async function redrawPixels(frames) {
  doc.version += 1;
  dropCache();
  // Claude changed the file, so the stamp is taken afresh, in the write line, so a stroke
  // queued after this sends the new one (once the turn is over: see `noteStamp`).
  const file = doc.file;
  queued(async () => {
    if (app.busy) return;
    const got = await call("/api/stamp?" + new URLSearchParams({ file }));
    if (got.ok && !app.busy) stamps.set(file, got.stamp); else stamps.delete(file);
  }, keeps());
  const loading = [];
  for (const cell of $("frames").children) {
    const number = Number(cell.dataset.frame);
    if (!frames.has(number)) continue;
    loading.push(arrived(cell.firstElementChild));
    setThumb(cell.firstElementChild, previewUrl(doc.file, number));
  }
  doc.reel = Promise.all(loading);
  // Always, not only when this frame was named: a cel linked across frames changes on
  // all of them when one is drawn on, and the event names only the one.
  await showFrame(doc.frame);
}
// After a change the sprite is read again, but only if it is still the one on the stage:
// the change was made to the file it was asked for, whatever the stage shows now.
async function reopen(file) { if (doc.file === file) await openFile(file, true); }
function closeFile(message) {
  doc.file = null; doc.buf = null; doc.shown = null;
  showStageNote("");
  $("deck").hidden = true;
  $("hint").hidden = false;
  $("hint").firstElementChild.textContent = message;
  $("crumb").textContent = "No sprite open";
  draw();
}

// ---- the workspace list ----------------------------------------------------------------
async function loadFiles() {
  const data = await call("/api/sprites");
  if (!data.ok) return [];
  app.files = data.files || [];
  app.thumbs += 1;
  showFiles();
  return app.files;
}
function showFiles() {
  const list = $("list");
  const wanted = $("find").value.trim().toLowerCase();
  list.replaceChildren();
  const shown = app.files.filter((file) => file.name.toLowerCase().includes(wanted));
  if (!shown.length) list.append(el("p", "empty", app.files.length ? "No file matches that." : "Nothing here yet. Sprites you and Claude make will appear here."));
  for (const file of shown) {
    const row = el("button", "file" + (file.name === doc.file ? " on" : ""));
    row.dataset.file = file.name;
    row.title = file.name;
    const thumb = el("span", "thumb");
    const img = el("img");
    img.loading = "lazy";
    img.alt = "";
    img.src = "/api/preview?" + new URLSearchParams({ file: file.name, frame: "1", scale: "1", v: String(app.thumbs), s: TOKEN });
    img.onerror = () => img.remove();
    thumb.append(img);
    const text = el("span");
    text.append(el("span", "name", file.name.split("/").pop()));
    const where = file.name.includes("/") ? file.name.slice(0, file.name.lastIndexOf("/")) + "  " : "";
    text.append(el("span", "info", where + (file.width ? file.width + "x" + file.height + ", " + file.frames + "f" : Math.max(1, Math.round(file.bytes / 1024)) + " KB")));
    row.append(thumb, text);
    row.onclick = () => openFile(file.name);
    list.append(row);
  }
}

// ---- drawing the stage -----------------------------------------------------------------
// Where the sprite sits, worked out in device pixels, the screen's own. At 125%, 150% or
// 175% display scaling a CSS pixel is not a whole number of device pixels, so a sprite
// placed in CSS pixels has edges between them: some of its pixels come out a device pixel
// wider than others and the grid lines smear. Here the origin is a whole device pixel and,
// from 1x up, so is one sprite pixel's size, so every edge lands on a device pixel's edge
// and every sprite pixel is the same size. Below 1x one device pixel shows a whole number
// of sprite pixels. `deviceW` by `deviceH` is the canvas in device pixels; the pan is kept
// in CSS pixels, so it is the same distance on any screen.
function layout(deviceW, deviceH, ratio, zoom, panX, panY, spriteW, spriteH) {
  const r = Number.isFinite(ratio) && ratio > 0 ? ratio : 1;
  const cell = zoom >= 1 ? Math.max(1, Math.round(zoom * r)) : 1 / Math.max(1, Math.round(1 / (zoom * r)));
  const w = spriteW * cell, h = spriteH * cell;
  return { ratio: r, cell, w, h, cw: deviceW, ch: deviceH,
           ox: Math.round(deviceW / 2 - w / 2 + panX * r), oy: Math.round(deviceH / 2 - h / 2 + panY * r) };
}
// The sprite pixel at a point on the canvas given in device pixels, the inverse of
// `layout`: any point in a device pixel, its top and left edges included, gives the sprite
// pixel that device pixel shows. The small allowances absorb rounding in a position that
// came from CSS pixels times a ratio such as 1.25.
function pixelUnder(L, deviceX, deviceY) {
  const dx = Math.floor(deviceX + 1e-6), dy = Math.floor(deviceY + 1e-6);
  return { x: Math.floor((dx - L.ox) / L.cell + 1e-9), y: Math.floor((dy - L.oy) / L.cell + 1e-9) };
}
// The pan, nearest to the one asked for, that leaves at least `keep` CSS pixels of the
// sprite on the canvas each way (all of it, when it is smaller), so it cannot be lost.
function clampPan(deviceW, deviceH, ratio, zoom, panX, panY, spriteW, spriteH, keep) {
  const L = layout(deviceW, deviceH, ratio, zoom, 0, 0, spriteW, spriteH);
  // The origin is deviceW / 2 - w / 2 + pan: at least `kept` of the sprite stays on the
  // canvas while the pan is within (deviceW + w) / 2 - kept of the middle.
  const room = (size, drawn) => Math.max(0, (size + drawn) / 2 - Math.min(keep * L.ratio, drawn, size)) / L.ratio;
  const rx = room(deviceW, L.w), ry = room(deviceH, L.h);
  return { x: clamp(panX, -rx, rx), y: clamp(panY, -ry, ry) };
}
// The pan that keeps the point of the sprite under `ax, ay` (device pixels on the canvas)
// where it is when the zoom changes from `from` to `to`.
function panForZoom(deviceW, deviceH, ratio, from, to, panX, panY, spriteW, spriteH, ax, ay) {
  const a = layout(deviceW, deviceH, ratio, from, panX, panY, spriteW, spriteH);
  const b = layout(deviceW, deviceH, ratio, to, 0, 0, spriteW, spriteH);
  const u = (ax - a.ox) / a.cell, v = (ay - a.oy) / a.cell;     // the point, in sprite pixels
  return { x: (ax - u * b.cell - (deviceW / 2 - b.w / 2)) / b.ratio, y: (ay - v * b.cell - (deviceH / 2 - b.h / 2)) / b.ratio };
}
// The largest of `zooms` at which the whole sprite fits with a margin of 30 CSS pixels a
// side. A canvas with no size yet (the page still laying out) gets 1x.
// The next zoom level in `direction` that draws a sprite pixel at a different size on this
// screen: at 300% scaling, 1/4 and 1/2 both come out as one device pixel, so a step from
// one to the other would change nothing, and is passed over. The zoom itself when no level
// that way differs.
function nextZoom(zooms, zoom, direction, ratio) {
  const cell = (z) => layout(1, 1, ratio, z, 0, 0, 1, 1).cell, now = cell(zoom);
  const ordered = direction > 0 ? zooms : [...zooms].reverse();
  for (const z of ordered) if ((direction > 0 ? z > zoom : z < zoom) && cell(z) !== now) return z;
  return zoom;
}
function fitZoom(deviceW, deviceH, ratio, spriteW, spriteH, zooms) {
  if (!(deviceW > 0 && deviceH > 0)) return 1;
  for (const zoom of [...zooms].reverse()) {
    const L = layout(deviceW, deviceH, ratio, zoom, 0, 0, spriteW, spriteH);
    if (L.w <= deviceW - 60 * L.ratio && L.h <= deviceH - 60 * L.ratio) return zoom;
  }
  return zooms[0];
}
// A wheel's turn as zoom steps. A mouse wheel's notch is about 100 pixels of scroll and a
// trackpad sends a stream of small amounts; they are added up and a step is taken each time
// the total passes 100, at most one step an event, so a trackpad swipe zooms a step or two
// and does not run to the end of the range. Turning the other way starts the total again.
// A pinch arrives as a wheel with Ctrl held, in small amounts, and counts five times over.
function wheelStep(total, deltaY, deltaMode, pinch, pageHeight) {
  const unit = deltaMode === 1 ? 100 / 3 : deltaMode === 2 ? (pageHeight || 800) : 1;
  const delta = deltaY * unit * (pinch ? 5 : 1);
  let sum = total && Math.sign(total) !== Math.sign(delta) ? delta : total + delta;
  if (!Number.isFinite(sum)) sum = 0;
  if (Math.abs(sum) < 100) return { total: sum, step: 0 };
  const step = sum < 0 ? 1 : -1;
  return { total: clamp(sum + step * 100, -99, 99), step };
}
// The device positions of the grid lines that are on the canvas: one every `step` sprite
// pixels, inside the sprite, between 0 and `size`. How many depends on the canvas, never on
// the sprite's size.
function visibleLines(origin, cell, step, count, size) {
  const out = [], gap = cell * step;
  for (let k = Math.max(1, Math.ceil(-origin / gap)); k * step < count; k++) {
    const at = Math.round(origin + k * gap);
    if (at >= size) break;
    out.push(at);
  }
  return out;
}
function zoomWords(zoom) { return Math.round(zoom * 1000) / 10 + "%"; }
// Every side of a selected pixel that faces an unselected one, joined into runs along each
// row and column, in the mask's own pixels, as [x0, y0, x1, y1].
function maskSides(mask) {
  const h = mask.length, w = h ? mask[0].length : 0;
  const on = (x, y) => y >= 0 && x >= 0 && y < h && x < w && Boolean(mask[y][x]);
  const out = [];
  for (let y = 0; y <= h; y++) {
    let start = -1;
    for (let x = 0; x <= w; x++) {
      const side = x < w && on(x, y - 1) !== on(x, y);
      if (side && start < 0) start = x;
      if (!side && start >= 0) { out.push([start, y, x, y]); start = -1; }
    }
  }
  for (let x = 0; x <= w; x++) {
    let start = -1;
    for (let y = 0; y <= h; y++) {
      const side = y < h && on(x - 1, y) !== on(x, y);
      if (side && start < 0) start = y;
      if (!side && start >= 0) { out.push([x, start, x, y]); start = -1; }
    }
  }
  return out;
}
// A selection's outline is worked out once per mask, not on every frame.
const sidesOf = new WeakMap();
function cachedSides(mask) {
  if (!sidesOf.has(mask)) sidesOf.set(mask, maskSides(mask));
  return sidesOf.get(mask);
}
// ---- view aids ---------------------------------------------------------------------------
// What the view shows around a sprite: the symmetry axes, a grid, guides, a tiled preview,
// onion skin, rulers, a small preview and a reference image. None of it is ever written
// into a sprite, and none of it reads a layer. The settings that belong to one sprite are
// kept per file for as long as the page is open; nothing here goes into the file.
const views = new Map();
function viewOf(file) {
  const name = file === undefined ? doc.file : file;
  if (!views.has(name)) {
    views.set(name, { axisX: null, axisY: null, guides: { x: [], y: [] }, pixelFrom: 6,
                      grid: { on: false, w: 16, h: 16, x: 0, y: 0, colour: "#6fe0c2", opacity: 0.45 } });
  }
  return views.get(name);
}
// The symmetry axes, in half pixels (see `mirrorCopies`), or null when symmetry is off. An
// axis not yet placed is the middle of the canvas.
function symmetryAxes() {
  if (pen.symmetry === "off" || !doc.file) return null;
  const v = viewOf(), lr = pen.symmetry === "lr" || pen.symmetry === "both", tb = pen.symmetry === "tb" || pen.symmetry === "both";
  return { x: lr ? clamp(v.axisX === null ? doc.w : v.axisX, 0, 2 * doc.w) : null,
           y: tb ? clamp(v.axisY === null ? doc.h : v.axisY, 0, 2 * doc.h) : null };
}
// Where a dragged symmetry axis lands, from a place in sprite pixels: the nearest pixel edge
// or pixel centre, in half pixels, so an axis can mirror an even-width or an odd-width
// drawing; never off the canvas.
function axisAt(v, size) { return clamp(Math.round(v * 2), 0, 2 * size); }
// Where a dragged guide lands: the nearest pixel edge, on the canvas.
function guideAt(v, size) { return clamp(Math.round(v), 0, size); }
// The nearest of `targets` to `v` when one is within `within`, otherwise `v` itself; of two
// as near, the first. (`snapFind` says which target, or null.)
function snapTo(v, targets, within) {
  const t = snapFind(v, targets, within);
  return t === null ? v : t;
}
// Everything a tool that places things may snap to, in sprite pixels, for each direction:
// the canvas's edges and middle, the guides, the symmetry axes and the custom grid's lines;
// with `box`, a selection's own edges too. Worked out once when a drag starts, so what is
// dragged (a guide, the axis) is a target only where it started. Nothing about it depends
// on who asks.
function snapTargets(box) {
  if (!doc.file) return { x: [], y: [] };
  const v = viewOf(), axes = symmetryAxes();
  const axis = (size, guides, pivot, step, start) => {
    const fixed = [0, size / 2, size, ...guides];
    if (pivot !== null) fixed.push(pivot / 2);
    const first = ((start % step) + step) % step;
    const grid = v.grid.on ? { first, step, lastIndex: Math.floor((size - first) / step) } : null;
    return { fixed, grid };
  };
  const out = { x: axis(doc.w, v.guides.x, axes ? axes.x : null, v.grid.w, v.grid.x),
                y: axis(doc.h, v.guides.y, axes ? axes.y : null, v.grid.h, v.grid.y) };
  if (box) {
    out.x.fixed.unshift(box.x, box.x + box.w);
    out.y.fixed.unshift(box.y, box.y + box.h);
  }
  return out;
}
// The copies a tiled preview draws around the sprite, as whole-sprite steps: "both" the
// eight around it, "x" the two beside it, "y" the two above and below, "off" none.
function tileCopies(mode) {
  const out = [];
  for (let j = -1; j <= 1; j++) for (let i = -1; i <= 1; i++) {
    if ((!i && !j) || mode === "off" || (mode === "x" && j) || (mode === "y" && i)) continue;
    out.push([i, j]);
  }
  return out;
}
// The sprite pixel shown at `p` (in sprite pixels, past the edges included) in a tiled
// preview, with `copy` true when it is one of the copies; null where nothing is shown.
function wrapPixel(p, w, h, mode) {
  const rx = mode === "both" || mode === "x", ry = mode === "both" || mode === "y";
  const inX = p.x >= 0 && p.x < w, inY = p.y >= 0 && p.y < h;
  if (!(inX || (rx && p.x >= -w && p.x < 2 * w)) || !(inY || (ry && p.y >= -h && p.y < 2 * h))) return null;
  return { x: ((p.x % w) + w) % w, y: ((p.y % h) + h) % h, copy: !(inX && inY) };
}
// The frames onion skin shows around `frame`: up to `before` earlier ones and `after` later
// ones, nearest first, between `first` and `last` (the tag's frames, or all of them).
function onionFrames(frame, before, after, first, last) {
  const out = [];
  for (let d = 1; d <= before; d++) if (frame - d >= first) out.push({ frame: frame - d, side: -1, distance: d });
  for (let d = 1; d <= after; d++) if (frame + d <= last) out.push({ frame: frame + d, side: 1, distance: d });
  return out;
}
// The device positions of a grid's lines that are on the canvas: one every `step` sprite
// pixels starting from `offset`, inside the sprite (its edges are drawn by the border), at
// most one per canvas pixel. As `visibleLines`, the count depends on the canvas only.
function gridLines(origin, cell, step, offset, count, size) {
  const out = [], start = ((offset % step) + step) % step;
  for (let k = Math.max(0, Math.ceil((-origin / cell - start) / step)); ; k++) {
    const s = start + k * step;
    if (s >= count) break;
    const at = Math.round(origin + s * cell);
    if (at >= size) break;
    if (s > 0) out.push(at);
  }
  return out;
}
// How many sprite pixels apart the rulers' numbered marks are: the smallest of 1, 2, 5, 10,
// 20, 50 ... that leaves at least `room` device pixels between two marks.
function rulerStep(cell, room) {
  for (let base = 1; ; base *= 10) for (const k of [1, 2, 5]) if (base * k * cell >= room) return base * k;
}
// The unnumbered ticks between a ruler's numbers: the finest of a tenth, a fifth or a half of
// `step` that is a whole number of sprite pixels and at least `least` screen pixels apart,
// or 0 for none.
function rulerMinor(step, cell, least) {
  for (const parts of [10, 5, 2]) {
    const m = step / parts;
    if (Number.isInteger(m) && m * cell >= least) return m;
  }
  return 0;
}
// What a file chosen as a reference image may be: a picture of a common kind, of at most
// 8 MB. Said in words when it is not; null when it is.
const REFERENCE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"];
function referenceProblem(file) {
  if (!file || !REFERENCE_TYPES.includes(file.type)) return "A reference has to be a PNG, JPEG, GIF, WebP or BMP picture.";
  if (!(file.size > 0) || file.size > 8 * 1024 * 1024) return "A reference picture can be up to 8 MB.";
  return null;
}
// A picture's width and height from its file's bytes, without decoding it. The file is read
// whole (it is at most 8 MB, checked first), but only its header is looked at: the first 24
// bytes for PNG (IHDR), 10 for GIF (logical screen), 26 for BMP, 30 for WebP (VP8, VP8L or
// VP8X), and for JPEG the segments up to its first frame header, which can follow tables and
// metadata of any length. Null for anything it cannot read, which is refused, not decoded.
function imageSize(b) {
  const n = b.length, u16be = (i) => (b[i] << 8) | b[i + 1], u16le = (i) => b[i] | (b[i + 1] << 8);
  const u24le = (i) => b[i] | (b[i + 1] << 8) | (b[i + 2] << 16), u32be = (i) => ((b[i] << 24) >>> 0) + (b[i + 1] << 16) + (b[i + 2] << 8) + b[i + 3];
  const i32le = (i) => b[i] | (b[i + 1] << 8) | (b[i + 2] << 16) | (b[i + 3] << 24);
  const text = (i, s) => i + s.length <= n && [...s].every((c, k) => b[i + k] === c.charCodeAt(0));
  if (n >= 24 && b[0] === 0x89 && text(1, "PNG\r\n\x1a\n") && text(12, "IHDR")) return { w: u32be(16), h: u32be(20) };
  if (n >= 10 && (text(0, "GIF87a") || text(0, "GIF89a"))) return { w: u16le(6), h: u16le(8) };
  if (n >= 26 && text(0, "BM")) {
    const header = i32le(14);
    if (header === 12) return { w: u16le(18), h: u16le(20) };
    if (header >= 40) return { w: Math.abs(i32le(18)), h: Math.abs(i32le(22)) };
    return null;
  }
  if (n >= 30 && text(0, "RIFF") && text(8, "WEBP")) {
    if (text(12, "VP8 ") && b[23] === 0x9d && b[24] === 0x01 && b[25] === 0x2a) return { w: u16le(26) & 0x3fff, h: u16le(28) & 0x3fff };
    if (text(12, "VP8L") && b[20] === 0x2f) { const v = (b[21] | (b[22] << 8) | (b[23] << 16) | (b[24] << 24)) >>> 0; return { w: (v & 0x3fff) + 1, h: ((v >>> 14) & 0x3fff) + 1 }; }
    if (text(12, "VP8X")) return { w: u24le(24) + 1, h: u24le(27) + 1 };
    return null;
  }
  if (n >= 4 && b[0] === 0xff && b[1] === 0xd8) {
    let i = 2;
    while (i + 3 < n) {
      if (b[i] !== 0xff) return null;
      const m = b[i + 1];
      if (m === 0xff) { i += 1; continue; }                       // fill byte
      if (m === 0xd8 || m === 0x01 || (m >= 0xd0 && m <= 0xd7)) { i += 2; continue; }
      if (m === 0xd9 || m === 0xda) return null;                  // no frame header before the data
      if (m >= 0xc0 && m <= 0xcf && m !== 0xc4 && m !== 0xc8 && m !== 0xcc) return i + 8 < n ? { w: u16be(i + 7), h: u16be(i + 5) } : null;
      i += 2 + u16be(i + 2);
    }
    return null;
  }
  return null;
}
const REFERENCE_SIDE = 4096;
// The reference image, held in the page only: read from the disk by the browser, never sent
// to the studio or anywhere else, and never written into a sprite. Placed in sprite pixels.
const ref = { bitmap: null, name: "", x: 0, y: 0, scale: 1, opacity: 0.5, locked: true, above: false, shown: true };

// The canvas's size in device pixels, from the browser when it says (it then matches the
// screen exactly), otherwise from the CSS box and the ratio.
const stageSize = { device: null };
try {
  new ResizeObserver((entries) => {
    const box = entries[0] && entries[0].devicePixelContentBoxSize && entries[0].devicePixelContentBoxSize[0];
    stageSize.device = box ? [box.inlineSize, box.blockSize] : null;
    if (doc.buf) keepInView();
    draw();
  }).observe(view, { box: "device-pixel-content-box" });
} catch (problem) { stageSize.device = null; /* a browser without it: the CSS box is used */ }
function stageLayout() {
  const box = view.getBoundingClientRect(), ratio = window.devicePixelRatio || 1, exact = stageSize.device;
  const L = layout(exact ? exact[0] : Math.round(+box.width * ratio), exact ? exact[1] : Math.round(+box.height * ratio),
                   ratio, cam.zoom, cam.x, cam.y, doc.w, doc.h);
  L.box = box;
  return L;
}
// Where a pointer event is on the canvas, in device pixels.
function deviceAt(event, L) {
  const box = L.box, sx = +box.width > 0 ? L.cw / box.width : L.ratio, sy = +box.height > 0 ? L.ch / box.height : L.ratio;
  return { x: (event.clientX - box.left) * sx, y: (event.clientY - box.top) * sy };
}
// Where the pointer is over the stage: `at` in device pixels, for the zoom keys and the
// readout; `point` the sprite pixel, for the brush's outline and the rulers' marks.
const hover = { at: null, point: null };
// Drawing is asked for often (each pointer move, each change) and done at most once a
// screen frame, just before the browser shows one.
const painting = { asked: false };
// Whether the page has been replaced by a sentence saying why it cannot be used.
function pageGone() { return view.isConnected === false; }
function draw() {
  if (painting.asked || pageGone()) return;
  painting.asked = true;
  requestAnimationFrame(() => { painting.asked = false; if (!pageGone()) paint(vctx); });
}
// The paper under the sprite, a quiet checker so that transparency reads as transparency:
// one pattern, so it is one fill however many squares it has.
const checkers = { square: 0, pattern: null };
function checker(ctx, square) {
  if (checkers.square !== square || !checkers.pattern) {
    const tile = document.createElement("canvas");
    tile.width = tile.height = square * 2;
    const t = tile.getContext("2d");
    t.fillStyle = "#2b3058"; t.fillRect(0, 0, square * 2, square * 2);
    t.fillStyle = "#333963"; t.fillRect(square, 0, square, square); t.fillRect(0, square, square, square);
    checkers.pattern = ctx.createPattern(tile, "repeat");
    checkers.square = square;
  }
  return checkers.pattern;
}
// The sprite pixels on the canvas, as a box, or null when none are.
function visiblePart(L, spriteW, spriteH) {
  const x0 = clamp(Math.floor(-L.ox / L.cell), 0, spriteW), x1 = clamp(Math.ceil((L.cw - L.ox) / L.cell), 0, spriteW);
  const y0 = clamp(Math.floor(-L.oy / L.cell), 0, spriteH), y1 = clamp(Math.ceil((L.ch - L.oy) / L.cell), 0, spriteH);
  return x1 > x0 && y1 > y0 ? { x: x0, y: y0, w: x1 - x0, h: y1 - y0 } : null;
}
function paint(ctx) {
  const L = stageLayout();
  if (view.width !== L.cw || view.height !== L.ch) { view.width = L.cw; view.height = L.ch; }
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, L.cw, L.ch);
  $("zoom").textContent = zoomWords(cam.zoom);
  setText("footzoom", zoomWords(cam.zoom));
  showSelectionButtons();
  showWhere();
  if (!doc.buf) return;
  const { ox, oy, w, h, cell } = L, thick = Math.max(1, Math.floor(L.ratio));
  ctx.imageSmoothingEnabled = false;
  // The canvas sits on the stage with a soft shadow, cast only round the part in view.
  const lit = { x: clamp(ox, -64, L.cw + 64), y: clamp(oy, -64, L.ch + 64) };
  lit.w = clamp(ox + w, -64, L.cw + 64) - lit.x; lit.h = clamp(oy + h, -64, L.ch + 64) - lit.y;
  if (lit.w > 0 && lit.h > 0) {
    ctx.save();
    ctx.shadowColor = "#000000a0"; ctx.shadowBlur = 18 * L.ratio; ctx.shadowOffsetY = 3 * L.ratio;
    ctx.fillStyle = "#0c0f22"; ctx.fillRect(lit.x, lit.y, lit.w, lit.h);
    ctx.restore();
  }
  ctx.save();
  ctx.translate(ox, oy);                       // the checker starts at the sprite's corner
  ctx.fillStyle = checker(ctx, cam.zoom >= 8 ? cell : Math.max(1, Math.round(8 * L.ratio)));
  ctx.fillRect(0, 0, w, h);
  ctx.restore();
  // Only the part of the sprite on the canvas is drawn, pixel for pixel. A picture of
  // another size (a frame that could not be read after a resize) is drawn whole.
  const scaled = shownIsCurrent() && cell >= 1, part = scaled ? visiblePart(L, doc.w, doc.h) : null;
  const blit = (picture) => {
    if (!scaled) ctx.drawImage(picture, ox, oy, w, h);
    else if (part) paintScaled(ctx, picture, ox, oy, cell, part);   // none of it on the canvas: nothing
  };
  // The tiled preview: the sprite again around itself, dimmed, from the same picture, so a
  // stroke near an edge shows in the copies as it is drawn. Each copy only where it is on
  // the canvas.
  if (cell >= 1) {
    ctx.globalAlpha = 0.55;
    for (const [i, j] of tileCopies(cam.tiled)) {
      const cx = ox + i * w, cy = oy + j * h, seen = visiblePart({ ox: cx, oy: cy, cell, cw: L.cw, ch: L.ch }, doc.w, doc.h);
      if (seen) paintScaled(ctx, doc.buf, cx, cy, cell, seen);
    }
    ctx.globalAlpha = 1;
  }
  if (!ref.above) paintReference(ctx, L);
  for (const skin of doc.onion) { ctx.globalAlpha = skin.alpha; blit(skin.picture); }
  ctx.globalAlpha = 1;
  // While a transform floats over a frame the server split around its layer, the frame is
  // the split put back together with the float put down in its layer (`splitPicture`),
  // drawn as the stage's picture is.
  const split = splitShown();
  blit(split ? splitPicture(split, shownCarry()) : held() || doc.buf);
  if (ref.above) paintReference(ctx, L);
  const view2 = { L, thick, part };
  for (const overlay of OVERLAYS) overlay(ctx, view2);
  paintMini();
}
function paintReference(ctx, L) {
  if (!ref.bitmap || !ref.shown) return;
  ctx.globalAlpha = ref.opacity;
  // Its own scale need not be whole, so the box it fills is rounded to whole device
  // pixels; the picture inside is placed and scaled exactly.
  const step = ref.scale * L.cell, ax = L.ox + ref.x * L.cell, ay = L.oy + ref.y * L.cell;
  const x0 = Math.round(ax), y0 = Math.round(ay);
  const x1 = Math.round(ax + ref.bitmap.width * step), y1 = Math.round(ay + ref.bitmap.height * step);
  const pattern = ctx.createPattern(ref.bitmap, "no-repeat");
  if (pattern && x1 > x0 && y1 > y0) {
    pattern.setTransform({ a: step, b: 0, c: 0, d: step, e: ax, f: ay });
    ctx.fillStyle = pattern;
    ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
  }
  ctx.globalAlpha = 1;
}
// A picture the size of the sprite, scaled by a whole `cell` with its corner at the whole
// device pixel (ax, ay), and only the sprite pixels in `part` painted. Drawn as a pattern
// filling one rectangle on whole device pixels rather than as a scaled drawImage: the
// browser may draw a scaled image as two triangles, and where their edges meet on the
// diagonal it can leave faint gaps that show what is underneath. A rectangle fill has no
// such seam, and each device pixel takes the nearest sprite pixel (smoothing is off).
function paintScaled(ctx, picture, ax, ay, cell, part) {
  const pattern = ctx.createPattern(picture, "no-repeat");
  if (!pattern) return;
  pattern.setTransform({ a: cell, b: 0, c: 0, d: cell, e: ax, f: ay });
  ctx.fillStyle = pattern;
  ctx.fillRect(ax + part.x * cell, ay + part.y * cell, part.w * cell, part.h * cell);
}
// The small preview: the frame on the stage, strokes under way included, at 1x or 2x; a
// sprite too large for that is shown smaller, so it costs no more than a 512 pixel square.
// While the preview plays the animation on its own it shows each frame as the file has it,
// read as the stage reads frames: no layer is read and nothing is written.
const mini = { timer: 0, at: -1, drawn: null, marks: 0, run: 0 };
// Redrawn only when the picture it would show has changed: a new frame read, or a pixel put
// down on the stage (`markMini`); a pointer move or a view change does not.
function markMini() { mini.marks += 1; }
function paintMini() {
  if (!cam.mini || mini.timer || !doc.buf) return;
  const key = [doc.buf, mini.marks, cam.miniScale, doc.w, doc.h];
  if (mini.drawn && key.every((v, i) => v === mini.drawn[i])) return;
  mini.drawn = key;
  showMini(doc.buf);
}
function showMini(picture) {
  const canvas = $("minicanvas"), fit = Math.min(cam.miniScale, 512 / Math.max(1, doc.w), 512 / Math.max(1, doc.h));
  const w = Math.max(1, Math.round(doc.w * fit)), h = Math.max(1, Math.round(doc.h * fit));
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const c = canvas.getContext("2d");
  c.imageSmoothingEnabled = false;
  c.clearRect(0, 0, w, h);
  try { c.drawImage(picture, 0, 0, w, h); } catch (problem) { /* a frame let go meanwhile: the next one is drawn */ }
}
function playMini() {
  if (mini.timer) { stopMini(); return; }
  const order = playOrder(), file = doc.file;
  if (order.length < 2 || !cam.mini) return;
  mini.at = Math.max(0, order.indexOf(doc.frame));
  const run = ++mini.run;          // a tick of an earlier Play, still reading, draws nothing
  const tick = async () => {
    if (!cam.mini || doc.file !== file || !mini.timer || run !== mini.run) { if (run === mini.run) stopMini(); return; }
    mini.at = (mini.at + 1) % order.length;
    const frame = order[mini.at];
    let picture = null;
    try { picture = await frameBitmap(frame); } catch (problem) { if (run === mini.run && mini.timer) stopMini(); return; }
    // Paused while the frame was read: the preview has gone back to the stage's frame.
    if (!mini.timer || run !== mini.run) return;
    showMini(picture);
    mini.drawn = null;             // what is shown is a played frame, not the stage's
    if (mini.timer) mini.timer = setTimeout(tick, Math.max(20, (doc.frames[frame - 1] || { duration: 0.1 }).duration * 1000));
  };
  mini.timer = setTimeout(tick, 0);
  $("miniplay").textContent = "Pause";
  $("miniplay").setAttribute("aria-pressed", "true");
}
function stopMini() {
  clearTimeout(mini.timer);
  mini.timer = 0;
  mini.run += 1;
  mini.drawn = null;               // the canvas holds a played frame: the stage's is drawn again
  $("miniplay").textContent = "Play";
  $("miniplay").setAttribute("aria-pressed", "false");
  draw();
}
// Everything drawn over the sprite, in this order, in the one paint a screen frame gets.
// Each takes the canvas and { L, thick, part } and draws nothing when it has nothing to
// show; what each draws depends on the canvas and what is under way, never on the size of
// the sprite.
const OVERLAYS = [overlayPreview, overlayMoving, overlayCarry, overlayGrids, overlayGuides, overlayAxes, overlaySnap,
                  overlaySelection, overlayHandles, overlayCursor, overlayReadout, overlayRulers];
// A shape on its way is shown with the same pixels it will put down; one over the most a
// stroke can hold is shown as its outline, in red, and is not put down. A gradient is shown
// as the picture of its own pixels.
function overlayPreview(ctx, { L }) {
  const { ox, oy, cell } = L;
  if (drag.on && drag.gradient && drag.gradient.picture) {
    const g = drag.gradient;
    ctx.drawImage(g.picture, ox + g.box.x * cell, oy + g.box.y * cell, g.box.w * cell, g.box.h * cell);
  }
  if (!drag.on || !drag.preview) return;
  const over = drag.preview.over;
  ctx.fillStyle = over ? "#ff6b6b66" : drag.colour || pen.ink;
  ctx.beginPath();
  if (over) {                                // too large to put down: its box, in red, once
    const b = drag.preview.box, x0 = clamp(b.x, -1, doc.w + 1), y0 = clamp(b.y, -1, doc.h + 1);
    const x1 = clamp(b.x + b.w, -1, doc.w + 1), y1 = clamp(b.y + b.h, -1, doc.h + 1);
    ctx.rect(ox + x0 * cell, oy + y0 * cell, (x1 - x0) * cell, (y1 - y0) * cell);
  } else for (const [x, y] of drag.preview) ctx.rect(ox + x * cell, oy + y * cell, cell, cell);
  ctx.fill();
}
// A transform under way: where the pixels were, shown as the empty checker, and the
// pixels where they would land, from the lifted pixels; never put into the stage's picture.
// One refused (too large, too many pixels, off the canvas) is its box in red.
function overlayCarry(ctx, { L, thick }) {
  const c = shownCarry();
  if (!c) return;
  const { ox, oy, cell } = L, r = c.r, b = angleBox(c.t, c.t.angle);
  // Put down in its layer by `paint` when the frame was split, unless it cannot be applied:
  // then it is drawn over the frame, faint, at its layer's opacity. Without a split the
  // place the pixels left is the checker and the float goes on top of everything.
  const split = splitShown();
  if (!split) {
    if (c.gone) ctx.drawImage(c.gone, ox + r.x * cell, oy + r.y * cell, r.w * cell, r.h * cell);
    drawFloat(ctx, c, L, 1);
  } else if (c.note) drawFloat(ctx, c, L, split.opacity / 255);
  if (c.note) {
    ctx.fillStyle = "#ff728533";
    ctx.fillRect(ox + b.x * cell, oy + b.y * cell, b.w * cell, b.h * cell);
    ctx.strokeStyle = "#ff7285"; ctx.lineWidth = thick;
    ctx.strokeRect(ox + b.x * cell + thick / 2, oy + b.y * cell + thick / 2, b.w * cell - thick, b.h * cell - thick);
  }
}
// The float itself, at `opacity`, half that again while a note says it cannot be applied as
// it is.
function drawFloat(ctx, c, L, opacity) {
  if (!c) return;
  const { ox, oy, cell } = L, b = angleBox(c.t, c.t.angle);
  if (c.sketch && c.lifted) {        // a handle being dragged: scaled, mirrored and turned about the centre the build turns about
    // A quarter turn is built by `turnedRows`, which fills the turned box `b` exactly, so its
    // centre is b's; every other angle is turned about the scaled box's own centre, and `b`
    // is only the frame around it. The test is the one `angleBox` and `angleRows` make.
    const t = c.t, a = angleOf(t.angle), q = a === 90 || a === 270 ? b : t;
    ctx.save();
    ctx.imageSmoothingEnabled = false;
    ctx.globalAlpha = (c.note ? 0.5 : 1) * opacity;
    ctx.translate(ox + (q.x + q.w / 2) * cell, oy + (q.y + q.h / 2) * cell);
    ctx.rotate(angleOf(t.angle) * Math.PI / 180);
    ctx.scale(t.fx ? -1 : 1, t.fy ? -1 : 1);
    ctx.drawImage(c.lifted, -t.w * cell / 2, -t.h * cell / 2, t.w * cell, t.h * cell);
    ctx.restore();
  } else if (c.picture && transformFits(c.t)) {
    ctx.globalAlpha = (c.note ? 0.5 : 1) * opacity;
    ctx.drawImage(c.picture, ox + b.x * cell, oy + b.y * cell, b.w * cell, b.h * cell);
    ctx.globalAlpha = 1;
  }
}
// Whether the handles are shown: the selecting tools, a selection, a layer of pixels, and
// no other drag under way.
function handlesShown() {
  const writing = Boolean(applying) && !carry && sel.rect === applying.r;   // until its write is answered
  return Boolean(sel.rect) && SELECTING.includes(pen.tool) && !tileLayer() && !sel.moving && !keys.space && !writing &&
         (!drag.on || Boolean(drag.xform));
}
// The handles: a square at each corner and side, and a round one for turning beyond the
// top right corner on a short stalk. Each is a dark ring round a light one, placed on whole
// device pixels, so it is crisp at any display scaling and shows on light and dark art.
function overlayHandles(ctx, { L, thick }) {
  if (!handlesShown()) return;
  const c = carrying(), t = c ? c.t : liftedTransform(sel.rect), unit = L.ratio / L.cell;
  const spots = handleSpots(t, TURN_GAP * unit), at = (p) => [Math.round(L.ox + p.x * L.cell), Math.round(L.oy + p.y * L.cell)];
  const size = Math.max(5, Math.round(7 * L.ratio)) | 1, half = (size - 1) / 2;
  const [cx, cy] = at(spots.ne), [tx, ty] = at(spots.turn);
  ctx.lineWidth = thick;
  ctx.strokeStyle = "#0c0f22"; ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(tx, ty); ctx.stroke();
  ctx.setLineDash([2 * thick, 2 * thick]); ctx.strokeStyle = "#e9ecff"; ctx.stroke(); ctx.setLineDash([]);
  const boxes = new Path2D(), inner = new Path2D();
  for (const name of Object.keys(SIDES)) {
    const [x, y] = at(spots[name]);
    boxes.rect(x - half - thick, y - half - thick, size + 2 * thick, size + 2 * thick);
    inner.rect(x - half, y - half, size, size);
  }
  ctx.fillStyle = "#0c0f22"; ctx.fill(boxes);
  ctx.fillStyle = c && c.note ? "#ff7285" : "#e9ecff"; ctx.fill(inner);
  ctx.beginPath(); ctx.arc(tx, ty, half + thick, 0, 2 * Math.PI); ctx.fillStyle = "#0c0f22"; ctx.fill();
  ctx.beginPath(); ctx.arc(tx, ty, half, 0, 2 * Math.PI); ctx.fillStyle = "#ffb454"; ctx.fill();
}
// The target a drag has snapped to, as a line across the canvas while it holds.
function overlaySnap(ctx, { L, thick }) {
  const s = drag.on ? drag.snapped : null;
  if (!s) return;
  const lines = new Path2D(), crisp = (v) => Math.round(v) + (thick % 2) / 2;
  if (s.x !== null) { const x = crisp(L.ox + s.x * L.cell); lines.moveTo(x, 0); lines.lineTo(x, L.ch); }
  if (s.y !== null) { const y = crisp(L.oy + s.y * L.cell); lines.moveTo(0, y); lines.lineTo(L.cw, y); }
  ctx.lineWidth = thick;
  ctx.strokeStyle = "#0c0f22"; ctx.stroke(lines);
  ctx.setLineDash([4 * thick, 3 * thick]); ctx.strokeStyle = "#ffb454"; ctx.stroke(lines); ctx.setLineDash([]);
}
function overlayMoving(ctx, { L }) {        // the area being carried, shown where it would land
  if (!sel.moving || !sel.rect) return;
  const r = sel.rect, m = sel.moving, x = L.ox + (r.x + m.dx) * L.cell, y = L.oy + (r.y + m.dy) * L.cell;
  ctx.globalAlpha = 0.85;
  if (m.picture) ctx.drawImage(m.picture, x, y, r.w * L.cell, r.h * L.cell);
  else ctx.drawImage(doc.buf, r.x, r.y, r.w, r.h, x, y, r.w * L.cell, r.h * L.cell);
  ctx.globalAlpha = 1;
}
// The grids: only the lines on the canvas, each one device pixel wide (two on a screen at
// 200%), all of a grid in one fill. The tile grid of a tilemap layer, the custom grid with
// its own colour, size and offset, and the pixel grid from its zoom up; then the border.
function overlayGrids(ctx, { L, thick }) {
  const { ox, oy, w, h, cell, ratio } = L, v = viewOf();
  const left = Math.max(0, ox), top = Math.max(0, oy), right = Math.min(L.cw, ox + w), bottom = Math.min(L.ch, oy + h);
  const lines = (xs, ys, colour, alpha) => {
    ctx.fillStyle = colour; ctx.globalAlpha = alpha;
    ctx.beginPath();
    for (const x of xs) ctx.rect(x, top, thick, bottom - top);
    for (const y of ys) ctx.rect(left, y, right - left, thick);
    ctx.fill();
    ctx.globalAlpha = 1;
  };
  if (right > left && bottom > top) {
    const tiled = tileLayer();
    if (tiled && tiled.tileWidth * cell >= 4 * ratio && tiled.tileHeight * cell >= 4 * ratio) {
      lines(visibleLines(ox, cell, tiled.tileWidth, doc.w, L.cw), visibleLines(oy, cell, tiled.tileHeight, doc.h, L.ch), "#ffb454", 0.6);
    }
    const g = v.grid;
    if (g.on && g.w * cell >= 4 * ratio && g.h * cell >= 4 * ratio) {
      lines(gridLines(ox, cell, g.w, g.x, doc.w, L.cw), gridLines(oy, cell, g.h, g.y, doc.h, L.ch), g.colour, g.opacity);
    }
    if (cam.grid && cam.zoom >= v.pixelFrom) lines(visibleLines(ox, cell, 1, doc.w, L.cw), visibleLines(oy, cell, 1, doc.h, L.ch), "#0c0f22", 1 / 3);
  }
  ctx.strokeStyle = "#a595ff66"; ctx.lineWidth = thick;
  ctx.strokeRect(ox - thick / 2, oy - thick / 2, w + thick, h + thick);
}
// The guides, across the whole canvas, in one stroke.
// Each line is centred on whole device pixels and drawn over a dark one three times as wide,
// so it is sharp at every display scaling and shows on light and dark art.
function crispAt(v, thick) { return Math.round(v) + (thick % 2) / 2; }
function haloStroke(ctx, path, thick, colour, dash) {
  ctx.lineWidth = 3 * thick; ctx.strokeStyle = "#0c0f22b0"; ctx.stroke(path);
  ctx.lineWidth = thick; ctx.strokeStyle = colour;
  if (dash) ctx.setLineDash(dash);
  ctx.stroke(path);
  ctx.setLineDash([]);
}
function overlayGuides(ctx, { L, thick }) {
  const g = viewOf().guides;
  if (!g.x.length && !g.y.length) return;
  const path = new Path2D();
  for (const x of g.x) { const at = crispAt(L.ox + x * L.cell, thick); path.moveTo(at, 0); path.lineTo(at, L.ch); }
  for (const y of g.y) { const at = crispAt(L.oy + y * L.cell, thick); path.moveTo(0, at); path.lineTo(L.cw, at); }
  haloStroke(ctx, path, thick, "#6fe0c2");
}
// The symmetry axes, dashed, across the sprite.
function overlayAxes(ctx, { L, thick }) {
  const axes = symmetryAxes();
  if (!axes) return;
  const path = new Path2D();
  if (axes.x !== null) { const at = crispAt(L.ox + axes.x / 2 * L.cell, thick); path.moveTo(at, L.oy); path.lineTo(at, L.oy + L.h); }
  if (axes.y !== null) { const at = crispAt(L.oy + axes.y / 2 * L.cell, thick); path.moveTo(L.ox, at); path.lineTo(L.ox + L.w, at); }
  haloStroke(ctx, path, thick, "#ff7285", [6 * thick, 4 * thick]);
}
function overlaySelection(ctx, { L, thick }) {
  const { ox, oy, cell } = L;
  let box2 = sel.rect;
  if (drag.on && pen.tool === "select" && !sel.moving && drag.from && drag.to) box2 = boxOf(drag.from, drag.to);
  const outlining = drag.on && pen.tool === "lasso" && !sel.moving && drag.outline;
  if (outlining) box2 = null;
  const c = shownCarry();
  if (c && !outlining) {                     // a transform: the turned box, in ants
    const corners = ["nw", "ne", "se", "sw"].map((name) => handleSpots(c.t, 0)[name]);
    const edge = new Path2D();
    corners.forEach((p, i) => edge[i ? "lineTo" : "moveTo"](Math.round(ox + p.x * cell) + (thick % 2) / 2, Math.round(oy + p.y * cell) + (thick % 2) / 2));
    edge.closePath();
    ants(ctx, edge, thick);
    return;
  }
  if (!box2 && !outlining) return;
  const shift = sel.moving && sel.rect ? sel.moving : null;
  // A box is outlined just inside its pixels; a free-form selection along the edges
  // between selected and unselected pixels; an outline being drawn through the centres
  // of the pixels the pointer passed, closed back to where it started.
  const edge = new Path2D(), half = thick / 2;
  if (outlining) {
    drag.outline.forEach(([x, y], index) => edge[index ? "lineTo" : "moveTo"](ox + (x + 0.5) * cell, oy + (y + 0.5) * cell));
    edge.closePath();
  } else {
    const bx = box2.x + (shift ? shift.dx : 0), by = box2.y + (shift ? shift.dy : 0);
    if (box2.mask) {
      for (const [x0, y0, x1, y1] of cachedSides(box2.mask)) {
        edge.moveTo(ox + (bx + x0) * cell + half, oy + (by + y0) * cell + half);
        edge.lineTo(ox + (bx + x1) * cell + half, oy + (by + y1) * cell + half);
      }
    } else edge.rect(ox + bx * cell + half, oy + by * cell + half, box2.w * cell - thick, box2.h * cell - thick);
  }
  ants(ctx, edge, thick);
}
// Marching ants without the march: dark dashes, light dashes in the gaps, so the edge shows
// on light and dark art alike.
function ants(ctx, edge, thick) {
  ctx.lineWidth = thick;
  ctx.setLineDash([4 * thick, 3 * thick]);
  ctx.strokeStyle = "#0c0f22"; ctx.stroke(edge);
  ctx.lineDashOffset = 3.5 * thick;
  ctx.strokeStyle = "#ffb454"; ctx.stroke(edge);
  ctx.setLineDash([]); ctx.lineDashOffset = 0;
}
// The sides of a set of pixels that face a pixel not in it, as [x0, y0, x1, y1] in sprite
// pixels: the outline of exactly those pixels, worked out from them alone, so its cost is
// the number of pixels and not the size of the box they are spread over.
function pixelOutline(pixels) {
  const on = new Set(pixels.map(([x, y]) => x + "," + y)), out = [];
  for (const [x, y] of pixels) {
    if (!on.has(x + "," + (y - 1))) out.push([x, y, x + 1, y]);
    if (!on.has(x + "," + (y + 1))) out.push([x, y + 1, x + 1, y + 1]);
    if (!on.has((x - 1) + "," + y)) out.push([x, y, x, y + 1]);
    if (!on.has((x + 1) + "," + y)) out.push([x + 1, y, x + 1, y + 1]);
  }
  return out;
}
// The tools whose cursor is their brush: the pixels a dab at the pointer would write, from
// `pixelSet`, outlined. Shown only, never written.
const BRUSHED = ["pencil", "eraser", "shade", "line", "rect", "ellipse"];
function cursorPixels(point) {
  if (!point || drag.on || tileLayer() || keys.space) return null;
  if (BRUSHED.includes(pen.tool)) return pixelSet([[point.x, point.y]], brushOptions(pen.tool));
  if (["fill", "wand", "gradient", "picker"].includes(pen.tool) && point.x >= 0 && point.y >= 0 && point.x < doc.w && point.y < doc.h) return [[point.x, point.y]];
  return null;
}
function overlayCursor(ctx, { L, thick }) {
  const pixels = cursorPixels(hover.point);
  if (!pixels) return;
  const edge = new Path2D(), { ox, oy, cell } = L;
  for (const [x0, y0, x1, y1] of pixelOutline(pixels)) { edge.moveTo(ox + x0 * cell, oy + y0 * cell); edge.lineTo(ox + x1 * cell, oy + y1 * cell); }
  ctx.lineWidth = thick;
  ctx.strokeStyle = "#0c0f22"; ctx.stroke(edge);
  ctx.setLineDash([2 * thick, 2 * thick]);
  ctx.strokeStyle = "#e9ecff"; ctx.stroke(edge);
  ctx.setLineDash([]);
}
// What a drag measures, said beside the pointer: width by height for the box tools, length
// and angle for the line, how many pixels for a fill or the wand, where a guide or the axis
// is going.
function dragWords() {
  if (!drag.on || drag.pan) return "";
  if (drag.xform && carry) return transformWords(carry.t) + (carry.note ? ". " + carry.note : "");
  const h = drag.handle;
  if (h && h.kind === "guide") return h.at === null ? "Let go on a ruler to remove" : (h.axis === "x" ? "x " : "y ") + h.at;
  if (h && h.kind === "axis") return "Axis " + (h.axis === "x" ? "x " : "y ") + symmetryAxes()[h.axis] / 2;
  if (h) return "";
  if (drag.wand || pen.tool === "fill") return (drag.picked || 0).toLocaleString("en-US") + " px";
  if (!drag.from || !drag.to) return "";
  if (pen.tool === "line" || pen.tool === "gradient") return lineWords(drag.from, drag.to, pen.tool === "line" ? drag.mods : null);
  if (["rect", "ellipse", "select"].includes(pen.tool) && !sel.moving) {
    const [a, b] = pen.tool === "rect" || pen.tool === "ellipse" ? shapeCorners(drag.from, drag.to, drag.mods && drag.mods.shift, drag.mods && drag.mods.alt) : [drag.from, drag.to];
    const r = boxOf(a, b);
    return r.w + " x " + r.h;
  }
  return "";
}
// A line's length in pixels, both halves for one drawn from its centre, and its angle
// counter-clockwise from the right, as the eye reads it, to a tenth of a degree.
function lineWords(from, to, mods) {
  const m = mods || {}, step = m.shift ? constrainedStep(from, to) : null;
  const n = step ? step.n : Math.max(Math.abs(to.x - from.x), Math.abs(to.y - from.y)) + 1, end = step ? step.at(n - 1) : [to.x, to.y];
  const deg = Math.round(Math.atan2(from.y - end[1], end[0] - from.x) * 1800 / Math.PI) / 10;
  return (m.alt ? 2 * n - 1 : n) + " px at " + (deg < 0 ? Math.round((deg + 360) * 10) / 10 : deg) + " deg";
}
function overlayReadout(ctx, { L }) {
  const words = dragWords();
  if (!words || !hover.at) return;
  const size = Math.round(11 * L.ratio), x = Math.min(hover.at.x + 14 * L.ratio, L.cw - 8 * size), y = Math.max(hover.at.y - 10 * L.ratio, size + 4);
  ctx.font = size + "px sans-serif";
  const measured = ctx.measureText(words), wide = measured && measured.width > 0 ? measured.width : words.length * size * 0.6;
  ctx.fillStyle = "#0c0f22dd"; ctx.fillRect(x - 4, y - size, wide + 8, size + 6);
  ctx.fillStyle = "#e9ecff"; ctx.fillText(words, x, y);
}
// Rulers along the top and the left, numbered in sprite pixels, with the pointer's place
// marked, the guides' places and the axes' places on them; guides are dragged out of them.
function rulerBand(L) { return cam.rulers ? Math.round(16 * L.ratio) : 0; }
function overlayRulers(ctx, { L }) {
  const band = rulerBand(L);
  if (!band) return;
  const { ox, oy, cell } = L, step = rulerStep(cell, 48 * L.ratio), minor = rulerMinor(step, cell, 5 * L.ratio);
  ctx.fillStyle = "#14182f"; ctx.fillRect(0, 0, L.cw, band); ctx.fillRect(0, 0, band, L.ch);
  const marks = new Path2D(), small = new Path2D(), size = Math.round(9 * L.ratio);
  ctx.font = size + "px \"Cascadia Mono\", Consolas, ui-monospace, monospace"; ctx.fillStyle = "#b4bbe0";
  ctx.textBaseline = "alphabetic";
  // Numbered ticks every `step` sprite pixels, at least 48 screen pixels apart, and unnumbered
  // ones between them every `minor`, when those are at least 5 apart.
  const ticks = (origin, length, along) => {
    const every = minor || step;
    for (let k = Math.floor(-origin / cell / every); origin + k * every * cell < length; k++) {
      const v = k * every, at = Math.round(origin + v * cell) + 0.5;
      if (at < band) continue;
      const major = v % step === 0;
      along(major ? marks : small, at, major ? 0.4 : 0.7);
      if (major) {
        if (along === alongTop) ctx.fillText(String(v), at + 2 * L.ratio, size);
        else { ctx.save(); ctx.translate(size, at + 2 * L.ratio); ctx.rotate(Math.PI / 2); ctx.fillText(String(v), 0, 0); ctx.restore(); }
      }
    }
  };
  const alongTop = (path, at, from) => { path.moveTo(at, band * from); path.lineTo(at, band); };
  const alongLeft = (path, at, from) => { path.moveTo(band * from, at); path.lineTo(band, at); };
  ticks(ox, L.cw, alongTop);
  ticks(oy, L.ch, alongLeft);
  ctx.lineWidth = 1;
  ctx.strokeStyle = "#5a6399"; ctx.stroke(marks);
  ctx.strokeStyle = "#3a4274"; ctx.stroke(small);
  ctx.fillStyle = "#2a3058"; ctx.fillRect(0, band - 1, L.cw, 1); ctx.fillRect(band - 1, 0, 1, L.ch);
  const v = viewOf(), axes = symmetryAxes(), pins = new Path2D();
  for (const x of v.guides.x) pins.rect(ox + x * cell - 2 * L.ratio, 0, 4 * L.ratio, band);
  for (const y of v.guides.y) pins.rect(0, oy + y * cell - 2 * L.ratio, band, 4 * L.ratio);
  ctx.fillStyle = "#6fe0c2"; ctx.fill(pins);
  if (axes) {
    const handles = new Path2D();
    if (axes.x !== null) handles.rect(ox + axes.x / 2 * cell - 3 * L.ratio, 0, 6 * L.ratio, band);
    if (axes.y !== null) handles.rect(0, oy + axes.y / 2 * cell - 3 * L.ratio, band, 6 * L.ratio);
    ctx.fillStyle = "#ff7285"; ctx.fill(handles);
  }
  const p = hover.point;
  if (p) {
    ctx.fillStyle = "#ffb454";
    ctx.fillRect(ox + p.x * cell, band - 3 * L.ratio, Math.max(1, cell), 3 * L.ratio);
    ctx.fillRect(band - 3 * L.ratio, oy + p.y * cell, 3 * L.ratio, Math.max(1, cell));
  }
}
// Every change of the view goes through here, so the sprite always stays in sight.
function keepInView() {
  const L = stageLayout(), p = clampPan(L.cw, L.ch, L.ratio, cam.zoom, cam.x, cam.y, doc.w, doc.h, 32);
  cam.x = p.x; cam.y = p.y;
}
// `anchor` is a point on the canvas in device pixels whose sprite pixel stays where it is;
// without one, the middle of the canvas.
function setZoom(zoom, anchor) {
  if (doc.buf && zoom !== cam.zoom) {
    const L = stageLayout(), a = anchor || { x: L.cw / 2, y: L.ch / 2 };
    const p = panForZoom(L.cw, L.ch, L.ratio, cam.zoom, zoom, cam.x, cam.y, doc.w, doc.h, a.x, a.y);
    cam.x = p.x; cam.y = p.y;
  }
  cam.zoom = zoom;
  keepInView();
  draw();
}
function stepZoom(direction, anchor) {
  const next = nextZoom(ZOOMS, cam.zoom, direction, stageLayout().ratio);
  if (next !== cam.zoom) setZoom(next, anchor);
}
function fit() {
  if (!doc.buf) return;
  const L = stageLayout();
  cam.zoom = fitZoom(L.cw, L.ch, L.ratio, doc.w, doc.h, ZOOMS);
  cam.x = 0; cam.y = 0;
  draw();
}
async function showSheet() {
  const sheet = $("sheet");
  sheet.hidden = !cam.sheet;
  $("check").classList.toggle("on", cam.sheet);
  $("check").setAttribute("aria-pressed", String(cam.sheet));
  if (!cam.sheet || !doc.file) return;
  sheet.firstElementChild.src = "/api/preview?" + new URLSearchParams({ file: doc.file, frame: String(doc.frame), scale: "8", views: "color,value,silhouette", v: String(doc.version), s: TOKEN });
}

// ---- hand editing ----------------------------------------------------------------------
function spot(event) {
  const L = stageLayout(), at = deviceAt(event, L);
  return pixelUnder(L, at.x, at.y);
}
// A list that says it went past what was allowed, so nothing of it is used.
function overList() { const out = []; out.over = true; return out; }
// The pixels of a line from `a` to `b`. Past `limit` pixels (when given) none are listed:
// the length is known before the first is.
function line(a, b, limit) {
  if (limit && Math.max(Math.abs(b.x - a.x), Math.abs(b.y - a.y)) + 1 > limit) return overList();
  const points = [];
  lineWalk(a, b, (x, y) => { points.push([x, y]); });
  return points;
}
// Each pixel of the line from `a` to `b` in turn, given to `visit`, without listing them.
function lineWalk(a, b, visit) {
  let x = a.x, y = a.y;
  const dx = Math.abs(b.x - a.x), dy = -Math.abs(b.y - a.y), sx = a.x < b.x ? 1 : -1, sy = a.y < b.y ? 1 : -1;
  let err = dx + dy;
  for (;;) {
    visit(x, y);
    if (x === b.x && y === b.y) break;
    const twice = 2 * err;
    if (twice >= dy) { err += dy; x += sx; }
    if (twice <= dx) { err += dx; y += sy; }
  }
}
const SHAPES = ["line", "rect", "ellipse"];
function boxOf(a, b) {
  const x = Math.min(a.x, b.x), y = Math.min(a.y, b.y);
  return { x, y, w: Math.abs(a.x - b.x) + 1, h: Math.abs(a.y - b.y) + 1 };
}
// Row `j` (0 at the top) of a filled ellipse `w` by `h` pixels, as [first, last] column,
// worked out in constant time. A pixel is in when its centre is inside the curve: column i
// is in when |2i + 1 - w| <= w * sqrt(1 - v^2), v being the row's centre on the same -1 to
// 1 scale, so each row is symmetric about the middle and row j matches row h - 1 - j. The
// ellipse touches every side of its box: the middle row (or two) is the box's full width,
// and a row the test leaves empty keeps its centre pixel (one, or two for an even width),
// so a thin ellipse reaches its top and bottom. With three or more pixels each way the
// four corners are out (the centre test alone drew a 3 x 3 square); with two or fewer
// either way the box is all there is, as in Aseprite. Up to 4 x 4 this is pixel for pixel
// what Aseprite's own ellipse tool draws.
function ellipseSpan(w, h, j) {
  if (w <= 2 || h <= 2 || Math.abs(2 * j + 1 - h) <= 1) return [0, w - 1];
  const v = (2 * j + 1 - h) / h, t = w * Math.sqrt(Math.max(0, 1 - v * v));
  let reach = Math.floor(t + 1e-9);
  if ((reach - (w - 1)) % 2) reach -= 1;            // |2i + 1 - w| has the parity of w - 1
  if (reach < 0) reach = (w - 1) % 2;               // empty: the centre pixel or pixels
  if ((j === 0 || j === h - 1) && reach === w - 1) reach -= 2;    // no corners
  return [(w - 1 - reach) / 2, (w - 1 + reach) / 2];
}
// As a test for one pixel, for the round brush.
function ellipseInside(r) {
  return (x, y) => {
    if (y < r.y || y >= r.y + r.h) return false;
    const [from, to] = ellipseSpan(r.w, r.h, y - r.y);
    return x >= r.x + from && x <= r.x + to;
  };
}
// Row y of the filled rectangle or ellipse in box `r`, as [first x, last x].
function shapeSpan(r, y, round) {
  if (!round) return [r.x, r.x + r.w - 1];
  const [from, to] = ellipseSpan(r.w, r.h, y - r.y);
  return [r.x + from, r.x + to];
}
// The pixels of a rectangle or ellipse from `a` to `b` (a line, for the line tool), filled
// with `solid` (left out, the pen's own setting). Worked out a row at a time from its
// spans, so an outline costs its perimeter and not its area. With `clip` (from `clipFor`)
// only the centres inside its rectangles are listed, the ones whose stamp can still put a
// pixel down, and past `clip.limit` of them the list stops and is marked `over`: a filled
// rectangle with more than that inside the rectangles is refused before any is listed. No
// call does more than the rows of its rectangles and `limit` pixels of work, whatever the box.
function shape(a, b, solid, clipped) {
  // Left out, the canvas in use bounds it (null asks for the whole box, for the tests).
  const clip = clipped !== undefined ? clipped : typeof doc !== "undefined" && doc.w ? shapeClip() : null;
  if (pen.tool === "line") return clip ? clippedLine(a, b, {}, clip) : line(a, b);
  const r = boxOf(a, b), y1 = r.y + r.h - 1, filled = solid === undefined ? pen.solid : solid, round = pen.tool === "ellipse";
  const limit = clip ? clip.limit : Infinity, rects = clip ? clip.rects : [{ x0: -Infinity, y0: -Infinity, x1: Infinity, y1: Infinity }];
  const top = Math.max(r.y, Math.min(...rects.map((c) => c.y0))), bottom = Math.min(y1, Math.max(...rects.map((c) => c.y1)));
  if (filled && !round && clip && clippedArea({ x0: r.x, y0: r.y, x1: r.x + r.w - 1, y1 }, rects) > limit) return overList();
  const points = [];
  for (let y = top; y <= bottom; y++) {
    const cols = clipRuns(rects, y);
    if (!cols.length) continue;
    const s = shapeSpan(r, y, round);
    let runs = [s];
    if (!filled && y !== r.y && y !== y1) {
      // inside: its neighbours left and right, above and below, are all in the shape
      const up = shapeSpan(r, y - 1, round), down = shapeSpan(r, y + 1, round);
      const lo = Math.max(s[0] + 1, up[0], down[0]), hi = Math.min(s[1] - 1, up[1], down[1]);
      if (lo <= hi) runs = [[s[0], lo - 1], [hi + 1, s[1]]];
    }
    for (const [from, to] of runs) {
      for (const [left, right] of cols) {
        for (let x = Math.max(from, left), end = Math.min(to, right); x <= end; x++) {
          points.push([x, y]);
          if (points.length > limit) { points.over = true; return points; }
        }
      }
    }
  }
  return points;
}
// The columns of row `y` inside any of the rectangles `rects` ({ x0, y0, x1, y1 }, inclusive),
// as [first, last] runs, left to right, none overlapping.
function clipRuns(rects, y) {
  const spans = rects.filter((c) => y >= c.y0 && y <= c.y1).map((c) => [c.x0, c.x1]).sort((p, q) => p[0] - q[0]);
  const out = [];
  for (const [from, to] of spans) {
    const last = out[out.length - 1];
    if (last && from <= last[1] + 1) last[1] = Math.max(last[1], to);
    else out.push([from, to]);
  }
  return out;
}
// How many cells of box `b` lie inside any of `rects`, counted once each, from the few bands
// of rows the rectangles' edges make (four rectangles at most, so a handful of bands).
function clippedArea(b, rects) {
  const edges = [...new Set(rects.flatMap((c) => [c.y0, c.y1 + 1]).concat([b.y0, b.y1 + 1]))].sort((p, q) => p - q);
  let total = 0;
  for (let i = 0; i + 1 < edges.length; i++) {
    const y = edges[i], rows = edges[i + 1] - y;
    if (y < b.y0 || y > b.y1) continue;
    for (const [from, to] of clipRuns(rects, y)) total += rows * Math.max(0, Math.min(to, b.x1) - Math.max(from, b.x0) + 1);
  }
  return total;
}
// Where a shape's centres can still put a pixel down, as the later stages will see it. A
// pixel lands only on the canvas (`w` by `h`) inside the selection's box (`s`), so those are
// the target; under symmetry (`axes`, as `pixelSet` takes them) a centre also lands through
// each of its mirror images, so the target's mirror images join it; and a brush `size`
// across reaches from its centre, so each rectangle grows by that reach. At most `limit`
// centres are listed. No rectangle is ever narrower than what `pixelSet` could keep, so the
// clipped shape puts down exactly what the whole one would.
function clipFor(w, h, s, axes, size, limit) {
  const x0 = s ? Math.max(0, s.x) : 0, y0 = s ? Math.max(0, s.y) : 0;
  const x1 = s ? Math.min(w, s.x + s.w) - 1 : w - 1, y1 = s ? Math.min(h, s.y + s.h) - 1 : h - 1;
  if (x0 > x1 || y0 > y1) return { rects: [], limit };
  const n = Math.max(1, Math.floor(size) || 1), half = Math.floor((n - 1) / 2), after = n - 1 - half;
  // a centre c stamps c - half to c + after, so it reaches a target from x0 - after to x1 + half
  const xs = [[x0, x1]], ys = [[y0, y1]];
  if (axes && Number.isFinite(axes.x)) xs.push([axes.x - 1 - x1, axes.x - 1 - x0]);
  if (axes && Number.isFinite(axes.y)) ys.push([axes.y - 1 - y1, axes.y - 1 - y0]);
  const rects = [];
  for (const [a, b] of xs) for (const [c, d] of ys) rects.push({ x0: a - after, x1: b + half, y0: c - after, y1: d + half });
  return { rects, limit };
}
// The clip for the canvas, selection, symmetry and brush in use: at most four strokes'
// worth of centres (a dither pattern can leave out three in four of the pixels), or, inside
// a selection, eight selections' worth: a selection's box (at most SELECTION_CAP cells)
// grown by the largest brush's reach, and its three mirror images, all fit (4 x 271 x 271
// for a 256 x 256 box), so a selection drawn into is never refused for the canvas around it.
function shapeClip() {
  return clipFor(doc.w, doc.h, sel.rect, symmetryAxes(), pen.size, sel.rect ? 8 * SELECTION_CAP : 4 * EDIT_CAP);
}
// The corners of a rectangle or ellipse dragged from `a` to `b`. With `square` both sides
// take the longer one, toward the pointer, for a square or a circle. With `centre` the drag
// began at the middle, so the box reaches as far the other way and is always an odd number
// of pixels across, centred on `a`.
function shapeCorners(a, b, square, centre) {
  let dx = b.x - a.x, dy = b.y - a.y;
  if (square) {
    const n = Math.max(Math.abs(dx), Math.abs(dy));
    dx = (dx < 0 ? -1 : 1) * n; dy = (dy < 0 ? -1 : 1) * n;
  }
  return centre ? [{ x: a.x - dx, y: a.y - dy }, { x: a.x + dx, y: a.y + dy }] : [a, { x: a.x + dx, y: a.y + dy }];
}
// Shift on the line tool: the line from `a` toward `b` at whichever of 0, 45 and 90 degrees
// and the pixel-art slopes 2:1 and 1:2 is nearest in angle. Laid out here rather than by
// Bresenham, so a 2:1 line steps one pixel across for exactly every two along, in even
// runs from its first pixel. As long as the pointer is along its longer side.
const SLOPES = [[1, 0], [2, 1], [1, 1], [1, 2], [0, 1]];
// The slope chosen and the pixel count, and pixel i of that line, in constant time.
function constrainedStep(a, b) {
  const dx = b.x - a.x, dy = b.y - a.y, sx = dx < 0 ? -1 : 1, sy = dy < 0 ? -1 : 1;
  const ax = Math.abs(dx), ay = Math.abs(dy), angle = Math.atan2(ay, ax);
  let best = SLOPES[0], gap = Infinity;
  for (const s of SLOPES) {
    const g = Math.abs(Math.atan2(s[1], s[0]) - angle);
    if (g < gap - 1e-12) { gap = g; best = s; }
  }
  const [run, rise] = best, n = (run > rise ? ax : run < rise ? ay : Math.max(ax, ay)) + 1;
  const at = (i) => {
    const along = run >= rise ? [i, Math.floor(i * rise / run)] : [Math.floor(i * run / rise), i];
    return [a.x + sx * along[0], a.y + sy * along[1]];
  };
  return { n, at };
}
function constrainedLine(a, b, limit) {
  const step = constrainedStep(a, b), points = [];
  if (limit && step.n > limit) return overList();
  for (let i = 0; i < step.n; i++) points.push(step.at(i));
  return points;
}
// The centres of a shape being dragged, with the modifiers held: Shift constrains (a line's
// angle, a square, a circle), Alt draws from the centre, Ctrl fills.
// With `clip` (see `shape`) the work is bounded however far the pointer is dragged.
function shapeCentres(from, to, mods, clip) {
  const m = mods || {};
  if (pen.tool === "line") {
    if (!clip) {
      const points = m.shift ? constrainedLine(from, to) : line(from, to);
      return m.alt ? points.concat(points.slice(1).map(([x, y]) => [2 * from.x - x, 2 * from.y - y])) : points;
    }
    return clippedLine(from, to, m, clip);
  }
  const [a, b] = shapeCorners(from, to, m.shift, m.alt);
  return shape(a, b, pen.solid || Boolean(m.ctrl), clip);
}
// The most pixels a line is walked for. Its length is known before it is walked, and no
// pointer reaches this far from where it was pressed (a quarter of a million sprite pixels).
const LINE_MAX = 262144;
// A line being dragged (`mods` as for `shapeCentres`), with only the centres inside `clip`
// listed, the line itself first and then, with Alt, its other half, as unclipped. Walked
// without being listed, so a line far longer than the canvas costs its length and no more.
function clippedLine(from, to, mods, clip) {
  const step = mods.shift ? constrainedStep(from, to) : null;
  const n = step ? step.n : Math.max(Math.abs(to.x - from.x), Math.abs(to.y - from.y)) + 1;
  if (n > LINE_MAX) return overList();
  const inside = (x, y) => clip.rects.some((c) => x >= c.x0 && x <= c.x1 && y >= c.y0 && y <= c.y1);
  const ahead = [], behind = [];
  let first = true;
  const visit = (x, y) => {
    if (ahead.length + behind.length > clip.limit) return;    // over already: nothing more is kept
    if (inside(x, y)) ahead.push([x, y]);
    if (mods.alt && !first && inside(2 * from.x - x, 2 * from.y - y)) behind.push([2 * from.x - x, 2 * from.y - y]);
    first = false;
  };
  if (step) for (let i = 0; i < n; i++) visit(...step.at(i));
  else lineWalk(from, to, visit);
  if (ahead.length + behind.length > clip.limit) return overList();
  return ahead.concat(behind);
}
// The box a shape being dragged covers, for showing one that is too large without
// listing its pixels.
function shapeBox(from, to, mods) {
  const m = mods || {};
  if (pen.tool === "line") {
    const end = m.shift ? (() => { const s = constrainedStep(from, to); return s.at(s.n - 1); })() : [to.x, to.y];
    const start = m.alt ? { x: 2 * from.x - end[0], y: 2 * from.y - end[1] } : from;
    return boxOf(start, { x: end[0], y: end[1] });
  }
  const [a, b] = shapeCorners(from, to, m.shift, m.alt);
  return boxOf(a, b);
}
// Whether a pixel is selected in the selection `r`, or true with none: a selection is a mask.
function selectedIn(r, x, y) {
  if (!r) return true;
  if (x < r.x || y < r.y || x >= r.x + r.w || y >= r.y + r.h) return false;
  return !r.mask || Boolean(r.mask[y - r.y][x - r.x]);
}
function inSelection(x, y) { return selectedIn(sel.rect, x, y); }
// The pixels of a brush `size` across, as offsets from the pixel it is centred on (the one
// left of and above the middle, for an even size). Square, or a disc: a pixel is in when
// its centre is inside the circle, and a disc three or more across leaves out its box's
// four corners (as the ellipse does), so it never has a stray pixel at a corner. The same
// rule both ways, so every disc is symmetric left to right and top to bottom.
const BRUSH_MAX = 16;
function brushOffsets(size, round) {
  const n = Math.max(1, Math.floor(size) || 1), half = Math.floor((n - 1) / 2), out = [];
  const inside = round ? ellipseInside({ x: 0, y: 0, w: n, h: n }) : null;
  for (let dy = 0; dy < n; dy++) for (let dx = 0; dx < n; dx++) if (!inside || inside(dx, dy)) out.push([dx - half, dy - half]);
  return out;
}
// A pixel and its copies under symmetry. `axes.x` is twice the x of a vertical axis, so an
// even number is an edge between two pixels and an odd one runs through a pixel's centre
// (which is then its own copy); it mirrors left to right. `axes.y` is the same for a
// horizontal axis, mirroring top to bottom. Pixel x has its centre at x + 0.5, and its
// mirror image's centre is at axis * 2 - x - 0.5, which is pixel axes.x - 1 - x.
// `pixelSet` works the same copies out in place, for speed; a test holds the two together.
function mirrorCopies(x, y, axes) {
  const out = [[x, y]];
  if (!axes) return out;
  if (Number.isFinite(axes.x) && axes.x - 1 - x !== x) out.push([axes.x - 1 - x, y]);
  if (Number.isFinite(axes.y) && axes.y - 1 - y !== y) for (const [cx] of out.slice()) out.push([cx, axes.y - 1 - y]);
  return out;
}
// Whether a dither pattern draws at a pixel. Worked out from the sprite's own x and y, so
// the pattern lines up across strokes wherever each one starts: "checker" every other
// pixel, "25" one in each 2 x 2 block, "75" three in each.
function ditherKeeps(pattern, x, y) {
  if (pattern === "checker") return (x + y) % 2 === 0;
  if (pattern === "25") return x % 2 === 0 && y % 2 === 0;
  if (pattern === "75") return !(x % 2 === 1 && y % 2 === 1);
  return true;
}
// The one place the pixels a tool puts down are worked out, for a dab, a line, a shape and
// a fill alike. Each point is stamped with the brush (`size` across, `shape` "square" or
// "round", centred on it), with its copies under symmetry (`axes`; `mirror: true` is left
// to right about the middle); a pixel is kept only on the canvas (`w` by `h`), inside the
// selection `sel`, and where the `dither` pattern draws (true is the checker). Each pixel
// comes once, in the order first reached. A shape shown while it is dragged and the shape
// put down when it is let go come from the same call, so they are the same pixels, and so
// does the outline of the brush under the pointer. Past `cap` pixels it stops early and
// marks the result `over`.
function pixelSet(points, o) {
  if (points.over) return overList();
  const offsets = brushOffsets(o.size || 1, o.shape === "round"), seen = new Set(), out = [];
  const axes = o.mirror === true ? { x: o.w, y: null } : o.axes || null, pattern = o.dither === true ? "checker" : o.dither || "";
  const reach = Math.floor(((o.size || 1) - 1) / 2) + 1;
  // One pixel, decided once: kept when it is on the canvas, in the selection and where the
  // pattern draws. Keyed by number (it is on the canvas by then), and the copies worked out
  // in place rather than listed, which is what keeps a wide mirrored brush quick.
  const take = (x, y) => {
    if (x < 0 || y < 0 || x >= o.w || y >= o.h) return false;
    const key = y * o.w + x;
    if (seen.has(key)) return false;
    seen.add(key);
    if (!ditherKeeps(pattern, x, y) || !selectedIn(o.sel, x, y)) return false;
    out.push([x, y]);
    return Boolean(o.cap && out.length > o.cap);
  };
  const ax = axes && Number.isFinite(axes.x) ? axes.x - 1 : null, ay = axes && Number.isFinite(axes.y) ? axes.y - 1 : null;
  // Past STAMP_WORK stamp pixels the stamps are not visited one by one: they are joined into
  // runs a row at a time first (`pixelRuns`), which costs no more than the pixels it keeps.
  if (stampWork(points.length, o) > STAMP_WORK) return pixelRuns(points, offsets, o, ax, ay, pattern);
  // Whether a stamp's columns (or rows), or their mirror images, can meet the canvas. Its
  // copies are every pairing of its own or mirrored columns with its own or mirrored rows,
  // so it puts nothing down only when its columns and theirs miss, or its rows and theirs.
  const meets = (c, size, axis) => (c + reach >= 0 && c - reach < size) ||
                                   (axis !== null && axis - c + reach >= 0 && axis - c - reach < size);
  for (const [cx, cy] of points) {
    if (!meets(cx, o.w, ax) || !meets(cy, o.h, ay)) continue;
    for (const [dx, dy] of offsets) {
      const x = cx + dx, y = cy + dy;
      // the same copies, in the same order, as `mirrorCopies`
      if (take(x, y) || (ax !== null && ax - x !== x && take(ax - x, y)) ||
          (ay !== null && ay - y !== y && (take(x, ay - y) || (ax !== null && ax - x !== x && take(ax - x, ay - y))))) {
        out.over = true;
        return out;
      }
    }
  }
  return out;
}
// The most stamp pixels `pixelSet` visits one at a time (a stamp's pixel and each of its
// copies is one): a few tens of milliseconds. Past it the same pixels come from `pixelRuns`.
const STAMP_WORK = 2000000;
// The stamp pixels `pixelSet` would visit for `count` points with options `o`: each point's
// brush, times its copies under symmetry.
function stampWork(count, o) {
  const axes = o.mirror === true ? { x: o.w, y: null } : o.axes || null;
  const copies = (axes && Number.isFinite(axes.x) ? 2 : 1) * (axes && Number.isFinite(axes.y) ? 2 : 1);
  return count * brushOffsets(o.size || 1, o.shape === "round").length * copies;
}
// `pixelSet` for a freehand move that stops part way, kept exactly as the stamps reach the
// pixels: the row path lists them in another order, so a stroke that fills up there would
// keep a different part of the move. The move stops at the first pixel where more than `cap`
// are kept (as `pixelSet` stops) or more than `room` of them `count` (pixels the stroke will
// draw). Both only grow with the points, so the first point at which it stops is found by
// halving, each try one `pixelSet` of a prefix (row path or stamps, the same pixels whenever
// it does not stop); the pixels before that point are all kept whatever their order, and
// that one point's own stamp is walked in stamp order until it stops. The work is about
// twenty `pixelSet` calls of the move, not its stamp pixels one by one.
function reachedFirst(points, o, counts, room, whole = pixelSet(points, o)) {
  const stops = (set) => {
    if (set.over) return true;
    let n = 0;
    for (const p of set) if (counts(p) && ++n > room) return true;
    return false;
  };
  if (points.over || !stops(whole)) return whole;
  let lo = 0, hi = points.length;                  // stops with `hi` points, not with `lo`
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (stops(pixelSet(points.slice(0, mid), o))) hi = mid; else lo = mid;
  }
  const out = pixelSet(points.slice(0, lo), o), have = new Set(out.map(([x, y]) => y * o.w + x));
  let n = out.filter(counts).length;
  for (const p of pixelSet([points[lo]], Object.assign({}, o, { cap: 0 }))) {
    if (have.has(p[1] * o.w + p[0])) continue;
    out.push(p);
    if ((o.cap && out.length > o.cap) || (counts(p) && ++n > room)) break;
  }
  return out;
}
// `pixelSet` for many stamps: the same pixels, kept by the same tests, listed row by row
// rather than in the order the stamps reach them. Each row of the brush is one run of
// columns (a square or a disc), so the stamps on a row of centres make runs, and those
// runs, moved down by each brush row and widened by its columns, cover each pixel row as a
// few merged runs. Each run and each of its mirror images is then cut to the canvas and the
// selection's box before a pixel of it is looked at, so the work is the runs (the centres'
// rows times the brush's) plus at most each pixel of the canvas inside the selection's box
// once for each copy, and it stops one past `cap` kept, as `pixelSet` does.
function pixelRuns(points, offsets, o, ax, ay, pattern) {
  const brush = new Map();
  for (const [dx, dy] of offsets) {
    const run = brush.get(dy);
    if (run) { run[0] = Math.min(run[0], dx); run[1] = Math.max(run[1], dx); } else brush.set(dy, [dx, dx]);
  }
  const merge = (spans) => {
    spans.sort((p, q) => p[0] - q[0]);
    const out = [];
    for (const [from, to] of spans) {
      const last = out[out.length - 1];
      if (last && from <= last[1] + 1) last[1] = Math.max(last[1], to); else out.push([from, to]);
    }
    return out;
  };
  const centres = new Map();
  for (const [x, y] of points) {
    const row = centres.get(y);
    if (row) row.push([x, x]); else centres.set(y, [[x, x]]);
  }
  const covered = new Map();
  for (const [cy, row] of centres) {
    const runs = merge(row);
    for (const [dy, [lo, hi]] of brush) {
      let list = covered.get(cy + dy);
      if (!list) covered.set(cy + dy, list = []);
      for (const [from, to] of runs) list.push([from + lo, to + hi]);
    }
  }
  const s = o.sel;
  const x0 = s ? Math.max(0, s.x) : 0, y0 = s ? Math.max(0, s.y) : 0;
  const x1 = s ? Math.min(o.w, s.x + s.w) - 1 : o.w - 1, y1 = s ? Math.min(o.h, s.y + s.h) - 1 : o.h - 1;
  const xCopies = ax !== null ? [(a, b) => [a, b], (a, b) => [ax - b, ax - a]] : [(a, b) => [a, b]];
  const yCopies = ay !== null ? [(y) => y, (y) => ay - y] : [(y) => y];
  const seen = new Set(), out = [];
  for (const [y, list] of covered) {
    const runs = merge(list);
    for (const toY of yCopies) {
      const ty = toY(y);
      if (ty < y0 || ty > y1) continue;
      for (const run of runs) for (const toX of xCopies) {
        const [a, b] = toX(run[0], run[1]);
        for (let x = Math.max(a, x0), end = Math.min(b, x1); x <= end; x++) {
          const key = ty * o.w + x;
          if (seen.has(key)) continue;
          seen.add(key);
          if (!ditherKeeps(pattern, x, ty) || !selectedIn(s, x, ty)) continue;
          out.push([x, ty]);
          if (o.cap && out.length > o.cap) { out.over = true; return out; }
        }
      }
    }
  }
  return out;
}
// A pencil line drawn freehand doubles up at corners: wherever a point makes an L with the
// two before it, the middle one is taken out. Worked out over the whole path, so it gives
// the same line however the pointer's moves were split up.
function perfectPath(points) {
  const path = [];
  for (const [x, y] of points) {
    const last = path[path.length - 1];
    if (last && last[0] === x && last[1] === y) continue;
    path.push([x, y]);
    if (path.length < 3) continue;
    const [ax, ay] = path[path.length - 3], [bx, by] = path[path.length - 2];
    if (Math.abs(x - ax) === 1 && Math.abs(y - ay) === 1 && (bx === ax || by === ay) && (bx === x || by === y)) path.splice(path.length - 2, 1);
  }
  return path;
}
// The pixels a fill covers: those joined to `start` that match its colour in `data` (RGBA,
// `w` by `h`) and are selected. The selection is a wall: the fill does not run out through
// it and back in. Null past `cap` pixels, so nothing is filled: half a fill, saved, is worse
// than none. `o` holds the options, all off when left out: `tolerance` (0 to 255) lets a
// pixel match when none of its red, green, blue and alpha differs from the start's by more;
// `eight` joins pixels corner to corner as well as side by side; `contiguous: false` takes
// every matching selected pixel on the canvas, joined or not.
function floodArea(start, data, w, h, sel, cap, o) {
  if (start.x < 0 || start.y < 0 || start.x >= w || start.y >= h) return [];
  const tol = o && o.tolerance > 0 ? Math.min(255, Math.floor(o.tolerance)) : 0, eight = Boolean(o && o.eight);
  const first = (start.y * w + start.x) * 4;
  const want = [data[first], data[first + 1], data[first + 2], data[first + 3]];
  const same = (i) => Math.abs(data[i] - want[0]) <= tol && Math.abs(data[i + 1] - want[1]) <= tol &&
                      Math.abs(data[i + 2] - want[2]) <= tol && Math.abs(data[i + 3] - want[3]) <= tol;
  const area = [];
  if (o && o.contiguous === false) {
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      if (!same((y * w + x) * 4) || !selectedIn(sel, x, y)) continue;
      area.push([x, y]);
      if (area.length > cap) return null;
    }
    return area;
  }
  // The walk keeps pixel numbers on its stack, each looked at once, in the same order as
  // before: right, left, down, up, then the four corners.
  const seen = new Uint8Array(w * h), stack = [start.y * w + start.x];
  while (stack.length) {
    const i = stack.pop();
    if (seen[i]) continue;
    seen[i] = 1;
    const x = i % w, y = (i - x) / w;
    if (!selectedIn(sel, x, y) || !same(i * 4)) continue;
    area.push([x, y]);
    if (area.length > cap) return null;
    const right = x + 1 < w, left = x > 0, down = y + 1 < h, up = y > 0;
    if (right) stack.push(i + 1);
    if (left) stack.push(i - 1);
    if (down) stack.push(i + w);
    if (up) stack.push(i - w);
    if (eight) {
      if (right && down) stack.push(i + w + 1);
      if (left && up) stack.push(i - w - 1);
      if (left && down) stack.push(i + w - 1);
      if (right && up) stack.push(i - w + 1);
    }
  }
  return area;
}
// The fill's and the wand's options as the pen stands now, for `floodArea`.
function fillOptions() { return { tolerance: pen.tolerance, eight: pen.eight, contiguous: pen.contiguous }; }
// A list of pixels as a selection: their box, with a mask unless they fill it. Null for none,
// and { over: true } when the box would hold more than `cap` cells (when given), found
// before any mask is built. Every wand mode comes through here, so none can make a larger one.
function areaSelection(area, cap) {
  if (!area || !area.length) return null;
  if (cap === undefined && typeof SELECTION_CAP === "number") cap = SELECTION_CAP;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [x, y] of area) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
  if (cap && (x1 - x0 + 1) * (y1 - y0 + 1) > cap) return { over: true };
  const mask = Array.from({ length: y1 - y0 + 1 }, () => new Array(x1 - x0 + 1).fill(false));
  for (const [x, y] of area) mask[y - y0][x - x0] = true;
  return trimmed(x0, y0, mask);
}
// The magic wand's selection `b` put together with the selection `a` there was: "add" keeps
// what either selects, "subtract" what `a` selects and `b` does not, "intersect" what both
// select, and anything else is `b` alone. With nothing selected before, add gives `b` and
// subtract and intersect give nothing. The result is a selection like any other (a box, with
// a mask unless it is whole), null when nothing is left, or { over: true } when its box would
// hold more than `cap` pixels, which is more than a selection can be read back with.
function combineSelections(a, b, op, cap) {
  if (b && b.over) return b;
  if (op !== "add" && op !== "subtract" && op !== "intersect") return b;
  if (!a) return op === "add" ? b : null;
  if (!b) return op === "intersect" ? null : a;
  let box;
  if (op === "add") {
    const x = Math.min(a.x, b.x), y = Math.min(a.y, b.y);
    box = { x, y, w: Math.max(a.x + a.w, b.x + b.w) - x, h: Math.max(a.y + a.h, b.y + b.h) - y };
  } else if (op === "subtract") box = { x: a.x, y: a.y, w: a.w, h: a.h };
  else {
    const x = Math.max(a.x, b.x), y = Math.max(a.y, b.y);
    box = { x, y, w: Math.min(a.x + a.w, b.x + b.w) - x, h: Math.min(a.y + a.h, b.y + b.h) - y };
    if (box.w < 1 || box.h < 1) return null;
  }
  if (box.w * box.h > cap) return { over: true };
  const keep = op === "add" ? (x, y) => selectedIn(a, x, y) || selectedIn(b, x, y)
    : op === "subtract" ? (x, y) => selectedIn(a, x, y) && !selectedIn(b, x, y)
    : (x, y) => selectedIn(a, x, y) && selectedIn(b, x, y);
  const mask = Array.from({ length: box.h }, (_, j) => Array.from({ length: box.w }, (_, i) => keep(box.x + i, box.y + j)));
  return trimmed(box.x, box.y, mask);
}
// Which way the wand combines, from the keys held as it is clicked, as in Aseprite: Shift
// adds, Alt subtracts, both intersect; with neither, the mode chosen in the tool's options.
function wandOperation(shift, alt, chosen) { return shift && alt ? "intersect" : shift ? "add" : alt ? "subtract" : chosen; }
// Bayer's ordered-dither matrix, `n` by `n` (1, 2, 4 or 8): each of 0 to n*n - 1 once, laid
// out so that every run of thresholds is spread evenly. Built by doubling, from the one
// cell [[0]]: M(2k) = [[4M, 4M + 2], [4M + 3, 4M + 1]].
function bayer(n) {
  let m = [[0]];
  while (m.length < n) {
    const k = m.length, next = Array.from({ length: 2 * k }, () => new Array(2 * k));
    for (let y = 0; y < k; y++) for (let x = 0; x < k; x++) {
      const v = 4 * m[y][x];
      next[y][x] = v; next[y][x + k] = v + 2; next[y + k][x] = v + 3; next[y + k][x + k] = v + 1;
    }
    m = next;
  }
  return m;
}
function rgbOf(colour) { const n = parseInt(colour.slice(1, 7), 16); return [n >> 16, (n >> 8) & 255, n & 255]; }
// The colours of a gradient's bands: `steps` whole colours evenly from `a` to `b`. With a
// `palette` (an indexed sprite's), each is the nearest of its opaque colours instead, so
// every band is a colour the sprite has; two bands that come out the same are one.
const STEPS_MAX = 16;
function gradientColours(a, b, steps, palette) {
  const n = clamp(Math.floor(steps) || 2, 2, STEPS_MAX), from = rgbOf(a), to = rgbOf(b), out = [];
  const choices = (palette || []).filter((c) => /^#[0-9a-fA-F]{6}([fF]{2})?$/.test(c)).map((c) => c.slice(0, 7).toLowerCase());
  for (let i = 0; i < n; i++) {
    const t = i / (n - 1), rgb = from.map((v, k) => Math.round(v + (to[k] - v) * t));
    let colour = hex(rgb[0], rgb[1], rgb[2], 255);
    if (choices.length) {
      let gap = Infinity;
      for (const c of choices) {
        const d = rgbOf(c).reduce((sum, v, k) => sum + (v - rgb[k]) ** 2, 0);
        if (d < gap) { gap = d; colour = c; }
      }
    }
    if (out[out.length - 1] !== colour) out.push(colour);
  }
  return out;
}
// A linear gradient from pixel `a` to pixel `b` over `points`, as a Map of "x,y" to colour.
// A pixel's place along the drag runs from 0 at `a` to 1 at `b`, held there past either
// end, and falls between two neighbouring bands; the Bayer threshold at the pixel decides
// which of the two it takes. The threshold comes from the pixel's own x and y, so the
// pattern lines up with the sprite's grid and not with the drag. Every pixel is one band's
// colour: nothing is blended. `n` 1 is no dither: the nearest band, in flat stripes.
function gradientPixels(points, a, b, colours, n) {
  const m = bayer(n > 1 ? n : 1), size = m.length, out = new Map(), last = colours.length - 1;
  const vx = b.x - a.x, vy = b.y - a.y, len2 = vx * vx + vy * vy;
  for (const [x, y] of points) {
    const t = len2 ? clamp(((x - a.x) * vx + (y - a.y) * vy) / len2, 0, 1) : 0;
    const v = t * last, lo = Math.floor(v), frac = v - lo;
    const threshold = size > 1 ? (m[y % size][x % size] + 0.5) / (size * size) : 0.5;
    out.set(x + "," + y, colours[Math.min(last, frac > threshold ? lo + 1 : lo)]);
  }
  return out;
}
// The pixels a gradient covers: the selected ones, or the whole canvas with none, and no
// more than `cap`: past it the list stops and is marked `over`, before the rest is looked at.
function gradientRegion(w, h, s, cap) {
  const box = s ? { x: Math.max(0, s.x), y: Math.max(0, s.y), x1: Math.min(w, s.x + s.w), y1: Math.min(h, s.y + s.h) } : { x: 0, y: 0, x1: w, y1: h };
  const out = [];
  for (let y = box.y; y < box.y1; y++) for (let x = box.x; x < box.x1; x++) {
    if (!selectedIn(s, x, y)) continue;
    out.push([x, y]);
    if (out.length > cap) { out.over = true; return out; }
  }
  return out;
}
// The brush as the pen stands now, for `pixelSet`. Dither leaves gaps in what is drawn, not
// in what is erased or shaded.
function brushOptions(tool) {
  return { size: pen.size, shape: pen.shape, axes: symmetryAxes(), w: doc.w, h: doc.h, sel: sel.rect, cap: EDIT_CAP,
           dither: tool !== "eraser" && tool !== "shade" ? pen.dither : false };
}
// The next colour darker or lighter than `colour` among the colours the sprite already
// uses and that sit near it in hue. It never invents a colour, so shading by hand keeps
// the palette as tight as it was.
function hsl(colour) {
  const r = parseInt(colour.slice(1, 3), 16) / 255, g = parseInt(colour.slice(3, 5), 16) / 255, b = parseInt(colour.slice(5, 7), 16) / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
  if (!d) return [0, 0, l];
  const s = d / (1 - Math.abs(2 * l - 1));
  const h = max === r ? ((g - b) / d + 6) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [h * 60, s, l];
}
function stepShade(colour, lighter) {
  const [h, s, l] = hsl(colour);
  let best = null, gap = Infinity;
  for (const other of doc.used || []) {
    if (other === colour) continue;
    const [h2, s2, l2] = hsl(other);
    const hueGap = Math.min(Math.abs(h - h2), 360 - Math.abs(h - h2));
    const grey = s <= 0.12, grey2 = s2 <= 0.12;
    if (grey !== grey2) continue;                          // a grey steps to greys, a colour to colours
    if (!grey && hueGap > 50) continue;                    // a different material
    const step = lighter ? l2 - l : l - l2;
    if (step > 0.004 && step < gap) { gap = step; best = other; }
  }
  return best;
}
// ---- the layer being drawn on ------------------------------------------------------------
// The stage shows every layer together, and a stroke goes onto one of them. Shade, the
// fill's region, the eraser and the picker's "this layer" mode need what that one layer
// holds: shading a pixel another layer shows would work out the new colour from the wrong
// layer and write it to this one. So the layer's own pixels are read through /api/pixels
// (for sprites of up to 65,536 pixels) and kept here, under one rule:
//
//   `lay.data` is what a read made in the write line found, with every pixel write that
//   has finished in the line since painted in, each in its own turn, by `settleWrite`.
//   Any other job in the line drops it when its turn starts (`queued`), as does a write the
//   server refused; so does a turn of Claude's, which does not go through the line.
//
// Everything that changes `lay.data` therefore runs in line order, inside the line, and a
// read can only see the file as the line left it. What a tool works from (`layerFor`) is
// `lay.data` with the writes still waiting in the line painted over it, in line order; a
// write whose pixels are not worked out yet (a paste waits for its turn to read them), or
// any other change waiting in the line, means the layer is not known and the tool waits.
// The stroke under way is never painted into it, so taking a stroke or a corner back out
// needs nothing put back.
const LAYER_CAP = 65536;
const lay = { target: null, w: 0, h: 0, data: null, token: 0, asking: "", problem: "" };
function layerKey(t) { return JSON.stringify([t.file, t.frame, t.layer]); }
// One pixel of an RGBA array (`w` wide) as the page writes colours: "#rrggbb" when opaque,
// "#rrggbbaa" when not, ERASE when empty.
function colourIn(data, w, x, y) {
  const i = (y * w + x) * 4, a = data[i + 3];
  return a ? hex(data[i], data[i + 1], data[i + 2], a) : ERASE;
}
function putColour(data, w, x, y, colour) {
  const m = /^#([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$/.exec(colour);
  if (!m) return false;
  const i = (y * w + x) * 4, n = parseInt(m[1], 16), a = m[2] === undefined ? 255 : parseInt(m[2], 16);
  if (!a) { data[i] = data[i + 1] = data[i + 2] = data[i + 3] = 0; return true; }
  data[i] = n >> 16; data[i + 1] = (n >> 8) & 255; data[i + 2] = n & 255; data[i + 3] = a;
  return true;
}
// The same, for a grid with few colours and many pixels: each colour is read once.
function putCached(cache, data, w, x, y, colour) {
  let bytes = cache.get(colour);
  if (bytes === undefined) {
    const one = [0, 0, 0, 0];
    bytes = putColour(one, 1, 0, 0, colour) ? one : null;
    cache.set(colour, bytes);
  }
  if (!bytes) return;
  const i = (y * w + x) * 4;
  data[i] = bytes[0]; data[i + 1] = bytes[1]; data[i + 2] = bytes[2]; data[i + 3] = bytes[3];
}
// What /api/pixels sends (rows of "#RRGGBBAA") as one RGBA array, or null when it is not a
// `w` by `h` grid of colours.
function rowsToBytes(rows, w, h) {
  if (!Array.isArray(rows) || rows.length !== h) return null;
  const data = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) {
    const row = rows[y];
    if (!Array.isArray(row) || row.length !== w) return null;
    for (let x = 0; x < w; x++) if (!putColour(data, w, x, y, row[x])) return null;
  }
  return data;
}
function paintBytes(data, w, pixels) {
  const h = data.length / 4 / w;
  for (const [key, colour] of pixels) {
    const [x, y] = key.split(",").map(Number);
    if (x >= 0 && y >= 0 && x < w && y < h) putColour(data, w, x, y, colour);   // the file drops the rest
  }
}
// Every job in the write line that has not finished, in line order. A job is
// { kind: "read" | "keeps" | "write" | "other" }; a write also names its file, frame and
// layer and carries its pixels (null until its turn works them out).
const lineJobs = [];
function otherWaiting() { return lineJobs.some((job) => job.kind === "other"); }
// Called from inside the line: no read can be under way, so the next one queued is good.
function dropLayer() { lay.data = null; }
// Called from outside the line (a turn of Claude's starting): a read queued or under way
// may see the file part way through the change, so none of them may keep what it read.
function forgetLayer() { lay.data = null; lay.token += 1; lay.asking = ""; }
// A pixel write has its answer: its pixels go into the layer, in the write's own turn.
// Whether they are kept as sent is the write's own sprite's colour mode, taken when the
// write was asked for, never the mode of whatever sprite is on the stage when it is
// answered. Only on an RGB sprite is what the file keeps the colour sent (measured: alpha, erasing,
// a Background layer and a locked one included). An indexed sprite keeps the nearest
// palette colour and a grayscale one a grey, which the page does not work out, so there a
// write drops the layer's pixels and they are read again when a tool needs them.
function settleWrite(job, ok) {
  const i = lineJobs.indexOf(job);
  if (i >= 0) lineJobs.splice(i, 1);
  if (!ok) { job.refused = true; dropLayer(); return; }
  const t = lay.target;
  if (!lay.data || !t || job.file !== t.file || job.layer !== t.layer) return;
  if (job.frame !== t.frame || !job.exact) { dropLayer(); return; }   // frames may share one cel
  paintBytes(lay.data, lay.w, job.pixels);
}
function exactColours() { return doc.mode === "rgb"; }
// The layer's pixels as they will be once the write line is through, for `where`, or null
// when that is not known. `basis` is the waiting writes painted in: a stroke worked out from
// these pixels carries it, and is not sent if one of them is refused (issue 306).
function layerFor(where) {
  if (!where || !lay.data || !lay.target || layerKey(lay.target) !== layerKey(where) || lay.w !== doc.w || lay.h !== doc.h) return null;
  let data = lay.data;
  const basis = [];
  for (const job of lineJobs) {
    if (job.kind === "read" || job.kind === "keeps") continue;
    if (job.kind !== "write") return null;
    if (job.file !== where.file || job.layer !== where.layer) continue;
    if (job.frame !== where.frame || !job.pixels || !job.exact) return null;
    if (data === lay.data) data = data.slice();
    paintBytes(data, lay.w, job.pixels);
    basis.push(job);
  }
  return { data, w: lay.w, h: lay.h, basis };
}
// Whether the stage's picture can stand in for the layer: one layer, shown at full strength.
// Used only for sprites too large to read layer by layer. Measured in Aseprite, the picture
// of a sprite's one layer is not the layer when the layer is hidden or under full opacity,
// or when its cel's opacity is (which the sprite's description does not say); blend modes,
// a Background layer and an indexed sprite's transparent index change nothing. So a sprite
// small enough to read always has its layer read, whatever its layers are.
// The stage's flattened picture equals the layer's own pixels only with one visible layer
// at full opacity whose cels are all at full opacity too; the server reads the cels'
// opacity from the file, and anything but a plain yes is a no (issue 307).
function oneLayer() {
  const l = doc.layers || [];
  return l.length === 1 && !l[0].isGroup && l[0].isVisible !== false && !(l[0].opacity < 255) && doc.celsOpaque === true;
}
function layerTooBig() { return doc.w * doc.h > LAYER_CAP; }
const SHADE_REASON = "Shade works from the pixels of the layer it draws on, which the studio reads for sprites of up to 65,536 pixels. This sprite is larger and has more than one layer, so Shade is off for it.";
function shadeOff() { return Boolean(doc.file) && layerTooBig() && !oneLayer(); }
// Whether a read of `key` waits in the line behind everything that would drop what it reads.
function readComing(key) {
  for (let i = lineJobs.length - 1; i >= 0; i--) {
    const job = lineJobs[i];
    if (job.kind === "other") return false;
    if (job.kind === "read" && job.key === key && job.token === lay.token) return true;
  }
  return false;
}
// Read the layer on the stage, unless it is held already (and nothing waiting would drop
// it), a read of it is coming, or the stage's picture stands in for it (one layer: then
// nothing is read at all). Each read carries a token, and only the newest one asked runs
// and keeps what it read: one asked for before the person moved to another layer and back
// is skipped, not run.
function askLayer() {
  const t = targetNow(), w = doc.w, h = doc.h, key = layerKey(t);
  if (app.busy || doc.playing || !doc.file || !t.layer || !doc.buf || tileLayer() || w < 1 || h < 1 || w * h > LAYER_CAP) return;
  const held = lay.data && lay.target && layerKey(lay.target) === key && lay.w === w && lay.h === h;
  if ((held && !otherWaiting()) || readComing(key)) return;
  const token = ++lay.token;
  lay.asking = key; lay.problem = "";
  queued(async () => {
    if (token !== lay.token) return;           // a newer read was asked for
    const query = new URLSearchParams({ file: t.file, frame: String(t.frame), layer: t.layer, x: "0", y: "0", w: String(w), h: String(h) });
    const got = await call("/api/pixels?" + query);
    if (token !== lay.token) return;
    lay.asking = "";
    // A read that finds a stamp other than the one the line left: someone else wrote.
    const known = stamps.get(t.file);
    if (got.ok && typeof got.stamp === "string" && known && got.stamp !== known) { changedOutside(t.file); return; }
    if (got.ok) noteStamp(t.file, got);
    const data = got.ok ? rowsToBytes(got.rows, w, h) : null;
    if (!data) { lay.problem = got.ok ? "The layer's pixels did not come back as a grid." : got.error || "The layer could not be read."; return; }
    Object.assign(lay, { target: t, w, h, data });
  }, { kind: "read", key, token });
}
// After a frame is shown: the layer is read once the stage has stayed on it for a moment,
// so stepping or scrubbing through frames, or playing them, reads nothing. A tool that
// needs the layer sooner asks for it itself.
const layerTimer = { id: 0 };
function askLayerSoon() {
  clearTimeout(layerTimer.id);
  layerTimer.id = setTimeout(askLayer, 300);
}
// The stage's picture stands in for the layer of a sprite too large to read: on an indexed
// or grayscale sprite only once it has been read from the file since the last stroke, since
// until then it shows the colours asked for, not those the file keeps.
function pictureExact(say) {
  if (exactColours() || (!doc.painted && !lineJobs.some((job) => job.kind === "write"))) return true;
  if (say) toast("The stage is being read again from the file, which keeps this sprite's own colours. Try again in a moment.");
  if (!doc.painted || lineJobs.some((job) => job.kind === "write")) return false;
  if ($("stagenote").hidden) showFrame(doc.frame);
  return false;
}
// Before a tool that works from the layer: true when its pixels are known, or the stage's
// picture stands in for them (one layer, or a sprite too large to read layer by layer,
// with no other change waiting in the line); otherwise they are asked for and the person
// is told to try again.
function layerOrWait() {
  if (layerFor(targetNow())) return true;
  if (otherWaiting()) { toast("A change is still on its way to the file. Try again in a moment."); return false; }
  if (layerTooBig()) return pictureExact(true);
  askLayer();
  if (lay.problem) toast("This layer's own pixels could not be read, so nothing was drawn. " + lay.problem, true);
  else toast("Still reading this layer's pixels. Try again in a moment.");
  return false;
}
// The layer's pixels for the stroke under way, worked out once (with the writes before it).
function strokeLayer() {
  if (!drag.layer) drag.layer = layerFor(drag.where);
  return drag.layer;
}

// ---- strokes -----------------------------------------------------------------------------
function setPixel(ctx, x, y, colour) {
  ctx.clearRect(x, y, 1, 1);
  if (colour !== ERASE) { ctx.fillStyle = colour; ctx.fillRect(x, y, 1, 1); }
}
// What the stage showed at a pixel when the stroke began, from one read of the whole
// picture made the first time it is needed.
function snapshot() {
  if (!drag.snap) drag.snap = doc.buf.getContext("2d").getImageData(0, 0, doc.buf.width, doc.buf.height);
  return drag.snap;
}
function shownAt(x, y) { const snap = snapshot(); return colourIn(snap.data, snap.width, x, y); }
// One pixel of the stroke in progress, on the stage. The layer's pixels are left alone:
// the stroke goes into them only when the server has it.
function plot(x, y, colour) {
  const key = x + "," + y;
  if (!drag.before.has(key)) drag.before.set(key, shownAt(x, y));
  setPixel(doc.buf.getContext("2d"), x, y, colour);
  drag.stroke.set(key, colour);
  markMini();
}
function unplot(key) {          // put one pixel of the stroke in progress back as it was
  const was = drag.before.get(key);
  if (was === undefined) return;
  const [x, y] = key.split(",").map(Number);
  setPixel(doc.buf.getContext("2d"), x, y, was);
  drag.stroke.delete(key);
  drag.before.delete(key);
  markMini();
}
// The colour a freehand tool gives a pixel, or null to leave it. The eraser leaves what the
// layer has nothing at (another layer's pixel shown there is not this layer's to erase), and
// shade steps the layer's own colour. A pixel the stroke has already is never asked about
// again, so what the layer held before the stroke is what counts. On a sprite with more than
// one layer and too large to read them, the eraser marks every pixel it crosses, and
// `eraseUnseen` keeps only those the layer has, from a read made just before the write.
function strokeColour(tool, x, y) {
  const L = strokeLayer();
  if (tool === "eraser") {
    const now = L ? colourIn(L.data, L.w, x, y) : oneLayer() ? shownAt(x, y) : null;
    return now === ERASE ? null : ERASE;
  }
  if (tool !== "shade") return drag.colour || pen.ink;
  const now = L ? colourIn(L.data, L.w, x, y) : shownAt(x, y);
  return now === ERASE || now.length !== 7 ? null : stepShade(now, drag.lighter);
}
// The freehand tools: the new points of the path, as pixels, brought onto the stage. A
// pixel-perfect pencil may take a corner back out, so its whole path is worked out again
// (it is one pixel wide); any other brush only adds pixels. A stroke stops growing at the
// most one write can carry, and says so.
function extendStroke(points) {
  const tool = pen.tool, single = pen.perfect && tool === "pencil" && pen.size === 1 && !symmetryAxes() && !pen.dither;
  for (const p of points) {
    const last = drag.path[drag.path.length - 1];
    if (!last || last[0] !== p[0] || last[1] !== p[1]) drag.path.push(p);
  }
  // A stroke stops at EDIT_CAP pixels (below), so a move lists no more than it could still
  // draw: the pixels it already has, which it may meet again, and EDIT_CAP more. The pixel-
  // perfect pencil lists its whole one-pixel path, which costs only the path.
  const path = single ? perfectPath(drag.path) : points;
  const o = Object.assign(brushOptions(tool), { cap: single ? 0 : drag.stroke.size + EDIT_CAP });
  let want = pixelSet(path, o);
  if (single) {
    const keep = new Set(want.map(([x, y]) => x + "," + y));
    for (const key of [...drag.stroke.keys()]) if (!keep.has(key)) unplot(key);
  }
  // A move that took the row path and fills the stroke up keeps the pixels its stamps reach
  // first, as a shorter move would: the stroke ends the same way however fast it was drawn.
  if (!path.over && stampWork(path.length, o) > STAMP_WORK) {
    const counts = ([x, y]) => !drag.stroke.has(x + "," + y) && strokeColour(tool, x, y) !== null;
    want = reachedFirst(path, o, counts, EDIT_CAP - drag.stroke.size, want);
  }
  // Full is when a pixel it would draw is refused; one it leaves (the eraser over nothing)
  // is not a pixel lost.
  for (const [x, y] of want) {
    if (drag.stroke.has(x + "," + y)) continue;
    const colour = strokeColour(tool, x, y);
    if (!colour) continue;
    if (drag.stroke.size >= EDIT_CAP) {
      if (!drag.full) toast("A stroke can change up to 20,000 pixels, and this one has; the rest of it is not drawn. Let go to save it.", true);
      drag.full = true;
      break;
    }
    plot(x, y, colour);
  }
}
// A shape being dragged: its pixels, worked out as they will be put down, with the keys held.
function shapePreview() {
  const set = pixelSet(shapeCentres(drag.from, drag.to, drag.mods, shapeClip()), brushOptions(pen.tool));
  if (set.over) set.box = shapeBox(drag.from, drag.to, drag.mods);
  drag.preview = set;
}
// The fill works from this layer's pixels, or from the picture of every layer shown when
// it samples all layers; either way it puts down only on this layer.
function fillAt(point) {
  const L = pen.sampleAll ? null : strokeLayer();
  const data = L ? L.data : snapshot().data;
  const area = floodArea(point, data, doc.w, doc.h, sel.rect, EDIT_CAP, fillOptions());
  if (area === null) { toast("That area is over 20,000 pixels, which is the most one fill can cover. Select part of it and fill that.", true); return; }
  for (const [x, y] of pixelSet(area, { size: 1, w: doc.w, h: doc.h, sel: null, dither: pen.dither })) plot(x, y, drag.colour || pen.ink);
  drag.picked = drag.stroke.size;
}
// The gradient tool: what it covers (the selection, or the canvas) and its bands are fixed
// when the drag begins; each move works out its pixels again, with the function that puts
// them down, and shows them as one picture. Over the most one write can carry, it does not
// start at all.
function startGradient(second) {
  const region = gradientRegion(doc.w, doc.h, sel.rect, EDIT_CAP);
  if (region.over) {
    toast("A gradient can cover up to 20,000 pixels at once, and this one would cover more. Select the part to fill first.", true);
    return false;
  }
  if (!region.length) return false;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [x, y] of region) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
  const a = second ? pen.second : pen.ink, b = second ? pen.ink : pen.second;
  drag.region = region;
  drag.bands = gradientColours(a, b, pen.steps, doc.mode === "indexed" ? doc.palette : null);
  const picture = document.createElement("canvas");
  picture.width = x1 - x0 + 1; picture.height = y1 - y0 + 1;
  drag.gradient = { pixels: new Map(), box: { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 }, picture };
  updateGradient();
  return true;
}
function updateGradient() {
  const g = drag.gradient, c = g.picture.getContext("2d"), image = c.createImageData(g.box.w, g.box.h);
  g.pixels = gradientPixels(drag.region, drag.from, drag.to, drag.bands, pen.bayer);
  for (const [key, colour] of g.pixels) {
    const [x, y] = key.split(",").map(Number);
    putColour(image.data, g.box.w, x - g.box.x, y - g.box.y, colour);
  }
  c.putImageData(image, 0, 0);
}
// How many pixels the stroke or shape under way changes, in the status bar.
function showCount() {
  const note = $("count");
  const set = drag.on && !drag.pan && !drag.tiles ? (drag.preview || (drag.gradient && drag.gradient.pixels) || drag.stroke) : null;
  const over = Boolean(set && (set.over || drag.full));
  const size = set ? (set.over ? EDIT_CAP + 1 : set.length !== undefined ? set.length : set.size) : 0;
  note.hidden = !set || (!size && !over);
  note.textContent = over ? "Over 20,000 px, too many for one stroke" : size.toLocaleString("en-US") + " px";
  note.classList.toggle("bad", over);
}
// `second`: the right button picks into the second colour.
function pick(point, second) {
  if (point.x < 0 || point.y < 0 || point.x >= doc.w || point.y >= doc.h) return;
  let colour;
  if (pen.pickLayer) {
    const L = layerFor(targetNow());
    if (!L) {
      if (tileLayer()) toast("This is a tilemap layer; Alt or the picker takes a cell's tile on it.");
      else if (layerTooBig()) toast("This sprite is over 65,536 pixels, so its layers are not read one by one, and the picker takes colours from the picture as shown. Turn off This layer to pick that way.");
      else { askLayer(); toast(lay.problem ? "This layer's own pixels could not be read. " + lay.problem : "Still reading this layer's pixels. Try again in a moment.", Boolean(lay.problem)); }
      return;
    }
    colour = colourIn(L.data, L.w, point.x, point.y);
    if (colour === ERASE) { toast("This layer has nothing at that pixel."); return; }
  } else {
    if (!pictureExact(true)) return;
    const p = doc.buf.getContext("2d").getImageData(point.x, point.y, 1, 1).data;
    if (p[3] === 0) { toast("That pixel is empty."); return; }
    colour = hex(p[0], p[1], p[2], 255);
  }
  if (second) setSecond(colour.slice(0, 7)); else setInk(colour.slice(0, 7));
}
// The magic wand: one click selects what the fill would cover from there (the same
// `floodArea`, with the same options, from this layer or the picture of every layer), and
// puts it together with what was selected (see `combineSelections`). The result is the
// page's usual selection, so every selection action works on it. It writes nothing. Like
// the fill and the gradient it ignores symmetry on purpose: what it covers is a region of
// the picture, and a mirrored copy of a region is not the same region.
function wandAt(point, event) {
  if (point.x < 0 || point.y < 0 || point.x >= doc.w || point.y >= doc.h || !canEdit()) return;
  if (pen.sampleAll ? !pictureExact(true) : !layerOrWait()) return;
  const L = pen.sampleAll ? null : layerFor(targetNow());
  const data = L ? L.data : doc.buf.getContext("2d").getImageData(0, 0, doc.w, doc.h).data;
  const area = floodArea(point, data, doc.w, doc.h, null, SELECTION_CAP, fillOptions());
  if (area === null) { toast("That area is over 65,536 pixels, which is the most a selection can hold.", true); return; }
  const next = combineSelections(sel.rect, areaSelection(area, SELECTION_CAP), wandOperation(event.shiftKey, event.altKey, pen.wandMode), SELECTION_CAP);
  if (next && next.over) { toast("Put together, that selection would span more than 65,536 pixels, which is the most a selection can. Make a smaller one.", true); return; }
  clearDrag();
  Object.assign(drag, { on: true, pan: false, wand: true, picked: area.length, selWas: sel.rect, from: point, to: point });
  sel.moving = null;
  sel.rect = next;
  draw();
}
const EDIT_CAP = 20000;
const SELECTION_CAP = 65536;      // the most /api/pixels reads back; a selection is never larger
let saving = Promise.resolve();
let waiting = 0;
// Every write goes through this one line, in order, so the server never has two at once
// and a failure in one does not stop the ones behind it. `job` says what the work is (see
// `lineJobs`); left out, it is a change the page cannot follow pixel by pixel ("other"),
// which drops the layer's pixels and makes the stage's picture out of date as its turn
// starts, before its call is sent, so nothing can work from them in the meantime.
function queued(work, job) {
  job = job || { kind: "other" };
  lineJobs.push(job);
  const start = async () => {
    if (job.kind === "other") { dropLayer(); doc.version += 1; dropCache(); }
    try { return await work(); }
    finally { const i = lineJobs.indexOf(job); if (i >= 0) lineJobs.splice(i, 1); }
  };
  const run = saving.then(start, start);
  saving = run.catch(() => {});
  return run;
}
// A job that reads, or changes nothing in any sprite.
function keeps() { return { kind: "keeps" }; }
// Where a change goes, fixed when it is asked for: it is worked out and answered later, when
// another sprite may be on the stage. `exact` is whether that sprite keeps colours as sent.
function targetNow() { return { file: doc.file, frame: doc.frame, layer: doc.layer, exact: exactColours() }; }
function onStage(target) { return target.file === doc.file && target.frame === doc.frame && target.layer === doc.layer; }
function writeJob(where, pixels) {
  return { kind: "write", file: where.file, frame: where.frame, layer: where.layer, exact: where.exact === true, pixels };
}
// `basis`: the waiting writes the stroke was worked out on top of (see `layerFor`).
function commit(stroke, target, basis) {
  if (!stroke || !stroke.size) return;
  const where = target || targetNow(), job = writeJob(where, stroke);
  job.basis = Array.isArray(basis) ? basis : [];
  doc.painted = true;
  waiting += 1;
  showSaving();
  queued(() => store(stroke, where, null, job), job);
}
// Writes waiting in the line show as "Saving" by the zoom; a write the server refused shows
// as "Not saved" until the frame is next read from the file, which shows what it holds.
function showSaving() {
  const note = $("saving");
  note.hidden = !waiting && !app.unsaved;
  note.textContent = waiting ? "Saving" : app.unsaved ? "Not saved" : "";
  note.classList.toggle("bad", !waiting && app.unsaved);
  note.title = waiting ? "Changes on their way to the file: " + waiting
    : app.unsaved ? "A change was refused and is not in the file. The stage shows what the file holds once the frame is read again." : "";
}
// The write itself, made from inside the write line; whoever queued it counted it in
// `waiting`. `saved` runs only once the server has taken the write, so page state that
// rests on it (where the selection is) never gets ahead of the file.
async function store(stroke, where, saved, job, noun = "stroke") {
  const pixels = [...stroke.entries()].map(([key, colour]) => { const [x, y] = key.split(",").map(Number); return { x, y, color: colour }; });
  // Worked out from a write that was then refused: its colours rest on pixels the file
  // never had, so it is not sent.
  const stale = job && Array.isArray(job.basis) && job.basis.some((before) => before.refused);
  const done = stale ? { ok: false, error: "It was worked out from a change that was not saved. Draw it again." }
    : rereading.has(where.file) ? { ok: false, error: REREADING }
    : await call("/api/edit", withStamp({ file: where.file, frame: where.frame, layer: where.layer, pixels }));
  waiting -= 1;
  settleWrite(job, done.ok);
  if (!stale) noteStamp(where.file, done);
  if (done.stale) changedOutside(where.file, false);
  // The stage has the stroke painted on it already, so its picture stays current when the
  // server takes the stroke; refused, the stage shows pixels the file does not have.
  // Carried only when the write cannot have changed what the stage shows otherwise: it was
  // painted there, or went to another sprite. Another frame of this sprite may share a cel.
  const current = done.ok && shownIsCurrent() && (where.file !== doc.file || where.frame === doc.frame);
  doc.version += 1; dropCache();
  if (current && doc.shown) doc.shown.version = doc.version;
  if (!done.ok) { app.unsaved = true; toast("That " + noun + " was not saved. " + done.error, true); }
  // A stroke is a new change, so whatever was undone before it can no longer be redone.
  else { $("undo").disabled = false; $("redo").disabled = true; if (saved) saved(); }
  showSaving();
  if (where.file !== doc.file) return;
  thumbAfterWrite(where);
  // The stage shows every layer together, and the stroke went onto one of them, so
  // once nothing else is on its way the frame is read back from the file.
  if (waiting === 0 && where.frame === doc.frame) { doc.thumbFor = thumbKey(doc.file, doc.frame, doc.version); await showFrame(doc.frame); }
}
function canEdit() {
  if (!doc.buf || app.busy) return false;
  if (doc.playing) { toast("Pause the animation to draw."); return false; }
  if (cam.sheet) { toast("Close Check views to draw."); return false; }
  if (!doc.layer) { toast("This sprite has no layer to draw on.", true); return false; }
  if (!shownIsCurrent()) {
    const s = doc.shown, older = s && s.file === doc.file && s.frame === doc.frame && s.version !== doc.version;
    if (older && !otherWaiting() && $("stagenote").hidden) { showFrame(doc.frame); toast("The file changed, so the frame is being read again. Draw in a moment."); }
    else toast("This frame could not be read, so the stage shows an older picture. Press Retry on the stage, then draw.", true);
    return false;
  }
  return true;
}
function clearDrag() {
  Object.assign(drag, { stroke: null, before: null, path: null, outline: null, from: null, to: null,
                        preview: null, snap: null, full: false, selWas: null, where: null, layer: null,
                        colour: null, mods: null, handle: null, gradient: null, region: null, bands: null, picked: 0,
                        wand: false, second: false, xform: null, targets: null, snapped: null });
}
function modsOf(event) { return { shift: Boolean(event.shiftKey), alt: Boolean(event.altKey), ctrl: Boolean(event.ctrlKey) }; }
// With these tools Alt means something of their own (draw from the centre, subtract from the
// selection); with every other tool, holding it picks a colour.
const ALT_KEEPS = ["line", "rect", "ellipse", "wand"];
// Where a point on the canvas (device pixels) is in sprite pixels, not rounded.
function spriteAt(L, at) { return { x: (at.x - L.ox) / L.cell, y: (at.y - L.oy) / L.cell }; }
function inRuler(L, at) {
  const band = rulerBand(L);
  return band > 0 && at.x >= 0 && at.y >= 0 && at.x < L.cw && at.y < L.ch && (at.x < band || at.y < band);
}
// What a press on the rulers takes hold of: on the top ruler, the vertical symmetry axis or a
// vertical guide where they are marked, or else a new horizontal guide; on the left ruler the
// same the other way round. The corner where they meet takes nothing.
function handleAt(L, at) {
  if (!inRuler(L, at)) return null;
  const band = rulerBand(L), v = viewOf(), axes = symmetryAxes(), near = 4 * L.ratio;
  if (at.x < band && at.y < band) return { kind: "none" };
  const top = at.y < band, axis = top ? "x" : "y", other = top ? "y" : "x", along = top ? at.x : at.y, origin = top ? L.ox : L.oy;
  const was = { x: v.guides.x.slice(), y: v.guides.y.slice(), axisX: v.axisX, axisY: v.axisY };
  if (axes && axes[axis] !== null && Math.abs(origin + axes[axis] / 2 * L.cell - along) <= near) return { kind: "axis", axis, was };
  const index = v.guides[axis].findIndex((g) => Math.abs(origin + g * L.cell - along) <= near);
  if (index >= 0) return { kind: "guide", axis, index, at: v.guides[axis][index], was };
  return { kind: "guide", axis: other, index: -1, at: null, was };
}
// A guide or an axis follows the pointer, to a pixel edge (an axis also to a pixel's centre)
// and, with snapping on, to the nearest target within a few screen pixels (Ctrl held turns
// snapping the other way); a guide taken back onto a ruler is removed. The reference image
// moves by whole sprite pixels.
function moveHandle(L, at, event) {
  const h = drag.handle, v = viewOf(), s = spriteAt(L, at), along = h.axis === "y" ? "y" : "x";
  drag.snapped = null;
  if (h.kind !== "reference" && cam.snap !== Boolean(event && event.ctrlKey) && drag.targets) {
    const hit = snapFind(s[along], drag.targets[along], SNAP_REACH * L.ratio / L.cell);
    if (hit !== null) { s[along] = hit; drag.snapped = along === "x" ? { x: hit, y: null } : { x: null, y: hit }; }
  }
  if (h.kind === "axis") {
    if (h.axis === "x") v.axisX = axisAt(s.x, doc.w); else v.axisY = axisAt(s.y, doc.h);
    showSymmetry();
  } else if (h.kind === "guide") {
    const list = v.guides[h.axis];
    h.at = inRuler(L, at) ? null : guideAt(h.axis === "x" ? s.x : s.y, h.axis === "x" ? doc.w : doc.h);
    if (h.at === null) drag.snapped = null;
    if (h.at === null && h.index >= 0) { list.splice(h.index, 1); h.index = -1; }
    else if (h.at !== null && h.index < 0) { list.push(h.at); h.index = list.length - 1; }
    else if (h.at !== null) list[h.index] = h.at;
  } else if (h.kind === "reference") {
    ref.x = h.x + Math.round(s.x - h.from.x); ref.y = h.y + Math.round(s.y - h.from.y);
    showReference();
  }
}
function referenceMovable() { return Boolean(ref.bitmap) && ref.shown && !ref.locked; }
view.addEventListener("pointerdown", (event) => {
  if (!doc.buf) return;
  // One gesture at a time: a second finger, a pen while the mouse is down or another
  // button pressed mid-stroke is ignored, and the stroke under way carries on.
  if (drag.on) { event.preventDefault(); return; }
  view.setPointerCapture(event.pointerId);
  drag.id = event.pointerId;
  drag.px = event.clientX; drag.py = event.clientY;
  const L = stageLayout(), at = deviceAt(event, L);
  hover.at = at;
  const panning = event.button === 1 || keys.space || (pen.tool === "hand" && !referenceMovable());
  if (panning) { drag.on = true; drag.pan = true; view.style.cursor = "grabbing"; return; }
  // The rulers' guides, the symmetry axes and an unlocked reference image are dragged with
  // the left button; they belong to the view, so dragging them writes nothing.
  const handle = event.button === 0 ? handleAt(L, at) : null;
  if (handle || (pen.tool === "hand" && event.button === 0)) {
    clearDrag();
    drag.on = true; drag.pan = false;
    drag.handle = handle || { kind: "reference", from: spriteAt(L, at), x: ref.x, y: ref.y };
    drag.targets = snapTargets();
    draw();
    return;
  }
  if (pen.tool === "hand") return;
  const tiled = tileLayer();
  if (tiled) { tileDown(event, tiled); return; }
  // The right button draws with the second colour; the selecting tools take the left only.
  if (event.button !== 0 && !(event.button === 2 && !SELECTING.includes(pen.tool) && pen.tool !== "wand")) return;
  let point = pixelUnder(L, at.x, at.y);
  const second = event.button === 2;
  // The selection's handles and a floating transform come before Alt's colour pick, so Alt
  // on a handle scales from the centre. A press outside a floating transform commits it and
  // goes on to start a new selection where it was made.
  let fresh = false;
  if (SELECTING.includes(pen.tool) && event.button === 0 && !app.busy) {
    const took = transformDown(L, at, event);
    if (took === "done") return;
    fresh = took === "fresh";
  }
  if (pen.tool === "picker" || (event.altKey && !ALT_KEEPS.includes(pen.tool))) { pick(point, second); return; }
  if (pen.tool === "wand") { wandAt(point, event); return; }
  if (!canEdit()) { if (app.busy) toast("Claude is drawing. Stop the turn or wait for it."); return; }
  if (pen.tool === "shade" && shadeOff()) { toast(SHADE_REASON, true); return; }
  const fromLayer = pen.tool === "shade" || pen.tool === "eraser" || (pen.tool === "fill" && !pen.sampleAll);
  if (fromLayer && !layerOrWait()) return;
  if (pen.tool === "fill" && pen.sampleAll && !pictureExact(true)) return;
  if (pen.tool === "shade" && doc.usedFor !== doc.file + "|" + doc.frame + "|" + doc.version) showSwatches();
  clearDrag();
  drag.on = true; drag.pan = false; drag.stroke = new Map(); drag.before = new Map(); drag.path = [];
  if (SHAPES.includes(pen.tool)) { drag.targets = snapTargets(sel.rect); point = snappedPoint(L, at, point, event); }
  drag.where = targetNow(); drag.from = point; drag.to = point;
  drag.second = second; drag.colour = second ? pen.second : pen.ink; drag.mods = modsOf(event);
  drag.lighter = event.shiftKey || second;          // the right button shades lighter, as Shift does
  if (pen.tool === "gradient" && !startGradient(second)) { clearDrag(); drag.on = false; drag.id = null; return; }
  if (SELECTING.includes(pen.tool)) {
    const r = sel.rect;
    drag.selWas = r;
    sel.moving = r && !fresh && inSelection(point.x, point.y) ? { dx: 0, dy: 0, picture: r.mask ? liftedPicture(r) : null } : null;
    if (!sel.moving) sel.rect = null;
    drag.outline = pen.tool === "lasso" && !sel.moving ? [[point.x, point.y]] : null;
    draw();
    return;
  }
  if (pen.tool === "fill") fillAt(point);
  else if (FREEHAND.includes(pen.tool)) extendStroke([[point.x, point.y]]);
  else if (SHAPES.includes(pen.tool)) shapePreview();
  showCount();
  draw();
});
// What is under the pointer, in the status bar; over a copy in the tiled preview, the pixel
// of the sprite that copy shows there.
function readout(point) {
  const p0 = doc.buf ? wrapPixel(point, doc.w, doc.h, cam.tiled) : null;
  if (p0) {
    $("where").textContent = "x " + p0.x + ", y " + p0.y + (p0.copy ? " (tiled copy)" : "");
    const p = doc.buf.getContext("2d").getImageData(p0.x, p0.y, 1, 1).data;
    $("under").textContent = p[3] ? hex(p[0], p[1], p[2], p[3]) : "empty";
    $("chip").style.backgroundColor = p[3] ? hex(p[0], p[1], p[2], 255) : "transparent";
  } else $("where").textContent = "x -, y -";
}
view.addEventListener("pointermove", (event) => {
  if (drag.on && event.pointerId !== drag.id) return;      // only the pointer that began it
  const L = stageLayout(), at = deviceAt(event, L), point = pixelUnder(L, at.x, at.y);
  hover.at = at; hover.point = point;
  readout(point);
  if (!drag.on) { draw(); return; }                        // the brush's outline follows the pointer
  if (drag.pan) {
    cam.x += event.clientX - drag.px; cam.y += event.clientY - drag.py;
    drag.px = event.clientX; drag.py = event.clientY;
    keepInView();
    draw();
    return;
  }
  if (drag.handle) { moveHandle(L, at, event); draw(); return; }
  if (drag.xform) { moveTransform(L, at, event); draw(); return; }
  if (drag.wand) { draw(); return; }
  drag.lighter = event.shiftKey || drag.second;
  drag.mods = modsOf(event);
  if (drag.tiles) {
    for (const [x, y] of line(drag.to, point).slice(1)) addTileCell({ x, y });
    drag.to = point;
    draw();
    return;
  }
  if (sel.moving) { sel.moving.dx = point.x - drag.from.x; sel.moving.dy = point.y - drag.from.y; }
  else if (drag.outline) {
    const last = drag.outline[drag.outline.length - 1];
    if (last[0] !== point.x || last[1] !== point.y) drag.outline.push([point.x, point.y]);
  } else if (FREEHAND.includes(pen.tool)) extendStroke(line(drag.to, point).slice(1));
  drag.to = SHAPES.includes(pen.tool) ? snappedPoint(L, at, point, event) : point;
  if (SHAPES.includes(pen.tool)) shapePreview();
  if (drag.gradient) updateGradient();
  showCount();
  draw();
});
view.addEventListener("pointerleave", () => { hover.at = null; hover.point = null; draw(); });
function endStroke(event) {
  if (!drag.on) return;
  if (event && event.pointerId !== undefined && drag.id !== null && event.pointerId !== drag.id) return;
  drag.on = false; drag.id = null;
  view.style.cursor = "";
  showCount();
  if (drag.pan) { drag.pan = false; return; }
  if (drag.xform) { clearDrag(); settleCarry(); return; }        // the transform floats on until committed
  if (drag.handle || drag.wand) { clearDrag(); draw(); return; }   // the view or the selection: nothing to write
  if (drag.tiles) {
    const stamp = drag.tiles;
    drag.tiles = null; drag.from = null; drag.to = null;
    sendTiles(stamp);
    return;
  }
  if (SELECTING.includes(pen.tool)) {
    const from = drag.from, to = drag.to, moving = sel.moving, outline = drag.outline;
    clearDrag(); sel.moving = null;
    if (moving) { if (moving.dx || moving.dy) moveSelection(moving.dx, moving.dy); else draw(); return; }
    if (outline) sel.rect = outlineSelection(outline);
    else {
      const r = boxOf(from, to);
      sel.rect = r.w > 1 || r.h > 1 ? onCanvas(r) : null;
    }
    draw();
    return;
  }
  // A shape or a gradient is put down as it was shown, or not at all.
  const shown = SHAPES.includes(pen.tool) ? drag.preview : null, colour = drag.colour || pen.ink;
  if (shown && shown.over) toast("That shape would change more than 20,000 pixels, the most one stroke can. Draw it smaller, or in parts.", true);
  else if (shown) for (const [x, y] of shown) plot(x, y, colour);
  if (drag.gradient) {
    for (const [key, c] of drag.gradient.pixels) { const [x, y] = key.split(",").map(Number); plot(x, y, c); }
  }
  const stroke = drag.stroke, where = drag.where, blind = pen.tool === "eraser" && !drag.layer && !oneLayer();
  const basis = drag.layer ? drag.layer.basis : [];
  const inked = stroke && stroke.size && ["pencil", "fill", "line", "rect", "ellipse"].includes(pen.tool);
  clearDrag();
  draw();
  if (inked) addRecent(colour);
  if (blind) eraseUnseen(stroke, where);
  else commit(stroke, where, basis);
}
// An eraser stroke on a layer that was not read (a sprite with several layers, too large to
// read them): just before it is written, the box it covers is read from the layer, and only
// pixels the layer has are erased. A stroke over nothing of the layer's sends nothing and
// makes no undo step (Aseprite saves the file again for a write that changes no pixel, and
// the studio would keep that as a step). A box over 65,536 pixels is erased as drawn.
function eraseUnseen(stroke, where) {
  if (!stroke || !stroke.size) return;
  lineWrite(where, async () => {
    const box = boxAround(stroke);
    if (box.w * box.h > LAYER_CAP) return { pixels: stroke };
    const query = new URLSearchParams({ file: where.file, frame: String(where.frame), layer: where.layer, x: String(box.x), y: String(box.y), w: String(box.w), h: String(box.h) });
    const got = await call("/api/pixels?" + query);
    const rows = got.ok ? got.rows : null;
    if (!Array.isArray(rows) || rows.length !== box.h) return { pixels: stroke };
    const there = new Map();
    for (const key of stroke.keys()) {
      const [x, y] = key.split(",").map(Number), row = rows[y - box.y], colour = Array.isArray(row) ? row[x - box.x] : null;
      if (typeof colour !== "string" || !(colour.length === 9 && /00$/.test(colour))) there.set(key, ERASE);
    }
    // Nothing to erase: the stage showed other layers' pixels erased, so it is read again.
    return { pixels: there, saved: there.size ? null : () => { if (onStage(where)) showFrame(doc.frame); } };
  });
}
function boxAround(pixels) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const key of pixels.keys()) {
    const [x, y] = key.split(",").map(Number);
    x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
  }
  return { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 };
}
// Escape: the gesture under way is taken back, and nothing is sent.
function cancelStroke() {
  if (!drag.on) return false;
  const id = drag.id;
  drag.on = false; drag.id = null;
  view.style.cursor = "";
  if (drag.pan) drag.pan = false;
  else if (drag.xform) dropCarry();             // the transform is cancelled, as Escape cancels it
  else if (drag.handle) {                       // a guide, an axis or the reference goes back
    const h = drag.handle, v = viewOf();
    if (h.was) { v.guides.x = h.was.x; v.guides.y = h.was.y; v.axisX = h.was.axisX; v.axisY = h.was.axisY; showSymmetry(); }
    if (h.kind === "reference") { ref.x = h.x; ref.y = h.y; showReference(); }
  } else if (drag.wand) sel.rect = drag.selWas;
  else if (drag.tiles) { drag.tiles = null; showFrame(doc.frame); }    // the cells shown are read back
  else if (SELECTING.includes(pen.tool)) { sel.moving = null; sel.rect = drag.selWas; }
  else if (drag.before) for (const key of [...drag.before.keys()]) unplot(key);
  clearDrag();
  try { view.releasePointerCapture(id); } catch (problem) { /* already let go */ }
  showCount();
  draw();
  return true;
}
// The pointer is captured on pointerdown, so a release outside the canvas still ends here,
// and a capture lost some other way (the window losing focus, a touch taken over by the
// system) ends the stroke as a release would, so it is never left stuck on.
view.addEventListener("pointerup", endStroke);
view.addEventListener("pointercancel", endStroke);
view.addEventListener("lostpointercapture", (event) => { if (drag.on && event.pointerId === drag.id) endStroke(event); });
const wheel = { total: 0, at: 0 };
view.addEventListener("wheel", (event) => {
  event.preventDefault();
  // A pause between turns starts the total again, so a notch is never half used up.
  if (event.timeStamp - wheel.at > 400) wheel.total = 0;
  wheel.at = event.timeStamp;
  const moved = wheelStep(wheel.total, event.deltaY, event.deltaMode, event.ctrlKey, view.clientHeight);
  wheel.total = moved.total;
  if (moved.step) stepZoom(moved.step, deviceAt(event, stageLayout()));
}, { passive: false });
new ResizeObserver(draw).observe($("stage"));
// The right button erases a cell on a tilemap layer, and on any layer the browser's menu
// would only get in the way of drawing.
view.addEventListener("contextmenu", (event) => event.preventDefault());

// ---- the selection ---------------------------------------------------------------------
// What is selected is the active layer's own pixels inside the box, read from the file,
// so moving a shape does not drag along what other layers show through it.
// Only ever called from inside the write line, so the file already holds every write
// queued before this one and none queued after it. (Waiting on `saving` here instead would
// wait on the job doing the reading, which never finishes.)
async function readSelected(target, r, said = (error) => toast(error, true)) {
  const query = new URLSearchParams({ file: target.file, frame: String(target.frame), layer: target.layer, x: String(r.x), y: String(r.y), w: String(r.w), h: String(r.h) });
  const got = await call("/api/pixels?" + query);
  if (!got.ok) { said(got.error); return null; }
  return got.rows;
}
// Everything done to the selected pixels (a move, flip, turn, scale, Delete, paste, copy)
// is worked out inside the write line, when its turn comes, from the selection as it is
// then. So a key that repeats, or a Delete pressed while a turn is still on its way, acts
// on what the change before it left, never on pixels read before that change was written.
// A selection a change makes descends from the one the person made, and a change asked
// for on one acts on whichever of its descendants is current when it runs; one the person
// replaced in the meantime is gone, and the change is dropped.
const lineage = new WeakMap();            // a selection a change made -> the one it came from
function rootOf(s) { return s ? lineage.get(s) || s : null; }
function stillSelected(asked) { return asked && rootOf(sel.rect) === rootOf(asked) ? sel.rect : null; }
function changedSelection(from, to) {
  if (to) lineage.set(to, rootOf(from));
  sel.rect = to;
  draw();
}
// One write worked out in the line. `plan` runs when its turn comes and gives the pixels
// and what to do once the server has them (`saved`), or null for nothing to do. Nothing
// the page shows changes until the server has said yes, except the pixels painted on the
// stage, which a refused write reads back from the file.
function lineWrite(target, plan, noun = "stroke") {
  const job = writeJob(target, null);
  waiting += 1;
  showSaving();
  return queued(async () => {
    let todo = null;
    try { todo = await plan(); } finally { if (!todo || !todo.pixels.size || todo.pixels.size > EDIT_CAP) { waiting -= 1; showSaving(); } }
    if (!todo) { draw(); return; }
    const pixels = todo.pixels;
    if (!pixels.size) { if (todo.saved) todo.saved(); draw(); return; }
    if (pixels.size > EDIT_CAP) { toast("That is " + pixels.size + " pixels at once, and the most is 20,000. Use a smaller selection.", true); draw(); return; }
    job.pixels = pixels;
    if (onStage(target) && doc.buf) {
      doc.painted = true;
      const ctx = doc.buf.getContext("2d");
      for (const [key, colour] of pixels) {
        const [x, y] = key.split(",").map(Number);
        setPixel(ctx, x, y, colour);
      }
      markMini();
    }
    draw();
    await store(pixels, target, todo.saved, job, noun);
  }, job);
}
function placed(rows, x0, y0, into) {
  rows.forEach((row, dy) => row.forEach((colour, dx) => {
    const x = x0 + dx, y = y0 + dy;
    if (colour.endsWith("00") && colour.length === 9) return;
    if (x >= 0 && y >= 0 && x < doc.w && y < doc.h) into.set(x + "," + y, colour.endsWith("ff") ? colour.slice(0, 7) : colour);
  }));
  return into;
}
function onCanvas(r) {               // the part of a box that is on the canvas, or null
  const x0 = Math.max(0, r.x), y0 = Math.max(0, r.y), x1 = Math.min(doc.w, r.x + r.w), y1 = Math.min(doc.h, r.y + r.h);
  return x1 > x0 && y1 > y0 ? { x: x0, y: y0, w: x1 - x0, h: y1 - y0 } : null;
}
// ---- selection shapes ------------------------------------------------------------------
// A selection is a box, with a mask when it is not the whole box. These keep it in one
// form: a mask is cut to the rows and columns that hold a selected pixel, and a mask that
// selects its whole box is dropped, so a free-form selection that happens to be a
// rectangle behaves exactly as a box does.
function trimmed(x, y, mask) {
  const h = mask.length, w = h ? mask[0].length : 0;
  let top = h, bottom = -1, left = w, right = -1;
  for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
    if (!mask[j][i]) continue;
    top = Math.min(top, j); bottom = Math.max(bottom, j); left = Math.min(left, i); right = Math.max(right, i);
  }
  if (bottom < 0) return null;
  const cut = mask.slice(top, bottom + 1).map((row) => row.slice(left, right + 1));
  const box = { x: x + left, y: y + top, w: right - left + 1, h: bottom - top + 1 };
  if (cut.some((row) => row.includes(false))) box.mask = cut;
  return box;
}
function fullMask(w, h) { return Array.from({ length: h }, () => new Array(w).fill(true)); }
// The part of a selection that is on the canvas, or null.
function clipped(s) {
  if (!s) return null;
  const box = onCanvas(s);
  if (!box || !s.mask) return box;
  return trimmed(box.x, box.y, s.mask.slice(box.y - s.y, box.y - s.y + box.h).map((row) => row.slice(box.x - s.x, box.x - s.x + box.w)));
}
// The selected pixels of a box read from the layer; the rest count as empty.
function masked(rows, mask) { return mask ? rows.map((row, y) => row.map((colour, x) => (mask[y][x] ? colour : ERASE))) : rows; }

// The inside rule for a free-form outline. `points` are the pixels the pointer passed, in
// order, and the outline runs straight from each to the next and from the last back to the
// first. A pixel is selected when the outline passes through it, or when its centre is
// inside the outline by the even-odd rule: a line from the centre out to the right crosses
// the outline an odd number of times. A side counts for a row only when one of its ends
// is below the row and the other is on it or above it, which settles a corner that
// touches the row the same way every time; a centre that sits exactly on a side is on the
// traced outline and selected anyway. The result is cut to the canvas; null when it
// selects nothing, which is also what fewer than two distinct points give (a click).
function outlineMask(points, width, height) {
  const ring = points.filter((p, i) => i === 0 || p[0] !== points[i - 1][0] || p[1] !== points[i - 1][1]);
  if (ring.length > 1 && ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1]) ring.pop();
  if (ring.length < 2) return null;
  const xs = ring.map((p) => p[0]), ys = ring.map((p) => p[1]);
  const box = { x: Math.max(0, Math.min(...xs)), y: Math.max(0, Math.min(...ys)) };
  box.w = Math.min(width, Math.max(...xs) + 1) - box.x;
  box.h = Math.min(height, Math.max(...ys) + 1) - box.y;
  if (box.w < 1 || box.h < 1) return null;
  const mask = Array.from({ length: box.h }, () => new Array(box.w).fill(false));
  for (let py = box.y; py < box.y + box.h; py++) {
    const crossings = [];
    ring.forEach((a, i) => {
      const b = ring[(i + 1) % ring.length];
      if ((a[1] > py) !== (b[1] > py)) crossings.push(a[0] + (py - a[1]) * (b[0] - a[0]) / (b[1] - a[1]));
    });
    crossings.sort((p, q) => p - q);
    // Between the first and second crossing is inside, and so on in pairs.
    for (let k = 0; k + 1 < crossings.length; k += 2) {
      for (let px = Math.max(box.x, Math.ceil(crossings[k])); px < Math.min(box.x + box.w, Math.ceil(crossings[k + 1])); px++) mask[py - box.y][px - box.x] = true;
    }
  }
  ring.forEach((a, i) => {
    const b = ring[(i + 1) % ring.length];
    for (const [x, y] of line({ x: a[0], y: a[1] }, { x: b[0], y: b[1] })) {
      if (x >= box.x && y >= box.y && x < box.x + box.w && y < box.y + box.h) mask[y - box.y][x - box.x] = true;
    }
  });
  return trimmed(box.x, box.y, mask);
}
// The selection an outline drawn on the stage makes. One the size of a selection that
// cannot be read back is refused before its mask is built.
function outlineSelection(points) {
  const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
  const box = onCanvas({ x: Math.min(...xs), y: Math.min(...ys), w: Math.max(...xs) - Math.min(...xs) + 1, h: Math.max(...ys) - Math.min(...ys) + 1 });
  if (box && box.w * box.h > SELECTION_CAP) {
    toast("That outline covers more than 65,536 pixels, which is the most a selection can hold. Draw a smaller one.", true);
    return null;
  }
  return outlineMask(points, doc.w, doc.h);
}
// What a free-form selection holds, cut out of the frame on the stage, for showing it
// carried while a move is dragged.
function liftedPicture(r) {
  const canvas = document.createElement("canvas");
  canvas.width = r.w; canvas.height = r.h;
  const image = doc.buf.getContext("2d").getImageData(r.x, r.y, r.w, r.h);
  for (let y = 0; y < r.h; y++) for (let x = 0; x < r.w; x++) if (!r.mask[y][x]) image.data[(y * r.w + x) * 4 + 3] = 0;
  canvas.getContext("2d").putImageData(image, 0, 0);
  return canvas;
}

// ---- changing the selected pixels --------------------------------------------------------
// The selected pixels flipped or turned a quarter: "h" and "v" flip, "cw" and "ccw" turn.
// `rows` is a box of colours as the layer holds them, a row per y.
function turnedRows(rows, how) {
  const h = rows.length, w = h ? rows[0].length : 0;
  if (how === "h") return rows.map((row) => [...row].reverse());
  if (how === "v") return [...rows].reverse();
  const out = [];
  for (let y = 0; y < w; y++) {
    const row = [];
    for (let x = 0; x < h; x++) row.push(how === "cw" ? rows[h - 1 - x][y] : rows[x][w - 1 - y]);
    out.push(row);
  }
  return out;
}
// Where the box is after the turn. A flip stays put. A quarter turn swaps width and height
// about the box's centre, as Aseprite turns a selection, so a box that is not square ends
// up covering pixels it did not cover before; it is drawn over only where the turned
// pixels are not empty. A turn whose box would leave the canvas is not made at all, since
// the pixels that left would be lost.
function turnedBox(r, how) {
  if (how === "h" || how === "v") return r;
  return { x: r.x + Math.floor((r.w - r.h) / 2), y: r.y + Math.floor((r.h - r.w) / 2), w: r.h, h: r.w };
}
// A box resized by nearest neighbour to `w` by `h`. Each new pixel takes the old pixel
// under its centre: column x takes old column floor((2x + 1) * oldWidth / (2 * w)), in
// whole numbers, so a whole-number enlargement makes exact blocks and nothing is blended.
function scaledRows(rows, w, h) {
  const oldH = rows.length, oldW = oldH ? rows[0].length : 0;
  if (!oldH || !oldW) return [];
  const out = [];
  for (let y = 0; y < h; y++) {
    const from = rows[Math.floor((2 * y + 1) * oldH / (2 * h))];
    const row = [];
    for (let x = 0; x < w; x++) row.push(from[Math.floor((2 * x + 1) * oldW / (2 * w))]);
    out.push(row);
  }
  return out;
}
// Turning by any angle, in degrees, clockwise on the screen for a positive angle. angleOf,
// angleFrame, angleBox and angleRows are the whole of it.
// Quarter turns are the exact rearrangements above, so 90 and 270 (and -270 and -90)
// give what Rotate 90 gives. Any other angle turns the box about its centre with
// RotSprite, the method Aseprite's own rotation uses: the pixels are enlarged to 8x by
// Scale2x applied three times, which grows each diagonal edge as a diagonal instead of a
// staircase of blocks, the 8x picture is turned by nearest neighbour, and each new pixel
// takes the 8x pixel under the centre of its 8 x 8 block. Scale2x only ever copies a
// pixel or one of its four neighbours, and the sampling only ever copies, so every colour
// out is one that went in. References: RotSprite is Xenowhirl's (2007); Scale2x, the
// EPX-style 2x rule, is Andrea Mazzoleni's. Both are written here from their published
// descriptions.
// The new box is the smallest whole-pixel box around the turned one, offset as a quarter
// turn offsets it, and a centre that lands outside the old box is empty. Rounding is fixed
// so the result does not depend on the browser: the sine and cosine are rounded to 12
// decimal places, and a position within a billionth of a pixel edge counts as past it.
function angleOf(degrees) { return ((degrees % 360) + 360) % 360; }
// An angle of a transform: 0 up to 360, to a tenth of a degree, rounded after it is brought
// into that range (a remainder of a negative angle carries a binary fraction otherwise).
function tenthOf(degrees) { const a = Math.round(angleOf(degrees) * 10) / 10; return a >= 360 ? 0 : a; }
function angleFrame(w, h, degrees) {
  const t = angleOf(degrees) * Math.PI / 180;
  const c = Math.round(Math.cos(t) * 1e12) / 1e12, s = Math.round(Math.sin(t) * 1e12) / 1e12;
  const w2 = Math.max(1, Math.ceil(Math.abs(w * c) + Math.abs(h * s) - 1e-9));
  const h2 = Math.max(1, Math.ceil(Math.abs(w * s) + Math.abs(h * c) - 1e-9));
  return { c, s, w: w2, h: h2, dx: Math.floor((w - w2) / 2), dy: Math.floor((h - h2) / 2) };
}
function angleBox(r, degrees) {
  const a = angleOf(degrees);
  if (a === 0 || a === 180) return { x: r.x, y: r.y, w: r.w, h: r.h };
  if (a === 90 || a === 270) return turnedBox(r, a === 90 ? "cw" : "ccw");
  const f = angleFrame(r.w, r.h, a);
  return { x: r.x + f.dx, y: r.y + f.dy, w: f.w, h: f.h };
}
function angleRows(rows, degrees, blank) {
  const h = rows.length, w = h ? rows[0].length : 0, a = angleOf(degrees);
  if (!h || !w) return [];
  if (a === 0) return rows.map((row) => [...row]);
  if (a === 90) return turnedRows(rows, "cw");
  if (a === 180) return turnedRows(turnedRows(rows, "h"), "v");
  if (a === 270) return turnedRows(rows, "ccw");
  // Said before anything is allocated: at the cap the 8x picture is 4,194,304 cells.
  if (w * h > SELECTION_CAP) throw new RangeError("A turn can take up to " + SELECTION_CAP + " pixels.");
  const { ids, values } = pixelIds(rows);
  let big = ids, bw = w, bh = h;
  for (let pass = 0; pass < 3; pass++) { big = scale2x(big, bw, bh); bw *= 2; bh *= 2; }
  const f = angleFrame(w, h, a), out = [];
  for (let ty = 0; ty < f.h; ty++) {
    const row = [];
    for (let tx = 0; tx < f.w; tx++) {
      // The centre of the new pixel's 8 x 8 block, turned back into the 8x picture.
      const u = f.dx + tx + 0.5 - w / 2, v = f.dy + ty + 0.5 - h / 2;
      const sx = Math.floor((u * f.c + v * f.s + w / 2) * 8 + 1e-9), sy = Math.floor((v * f.c - u * f.s + h / 2) * 8 + 1e-9);
      row.push(sx >= 0 && sy >= 0 && sx < bw && sy < bh ? values[big[sy * bw + sx]] : blank);
    }
    out.push(row);
  }
  return out;
}
// A grid as small whole numbers, one per distinct pixel, so Scale2x compares numbers. Two
// pixels are the same when their packed RGBA is ("#ff0000" and "#FF0000ff" are one red),
// and every fully transparent pixel is the same as every other whatever its RGB, as it is
// on the canvas. A mask's true and false are two values of their own. Each number maps
// back to the first pixel seen with it, so what comes out is always something that went in.
function pixelIds(rows) {
  const h = rows.length, w = rows[0].length, ids = new Int32Array(w * h), seen = new Map(), values = [];
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const value = rows[y][x];
    let key = value;
    if (typeof value === "string") {
      key = value.toLowerCase();
      if (key.length === 7) key += "ff";
      if (key.endsWith("00")) key = "#00000000";
    }
    let id = seen.get(key);
    if (id === undefined) { id = values.length; seen.set(key, id); values.push(value); }
    ids[y * w + x] = id;
  }
  return { ids, values };
}
// Scale2x: each pixel becomes four. With b above, d left, f right and h below the pixel e,
// a quarter takes the neighbour on its two sides when those two match each other and the
// pixel is not on a straight edge (b differs from h and d from f); otherwise it stays e.
// Past the edge of the picture a pixel's neighbour is itself.
function scale2x(src, w, h) {
  const out = new Int32Array(w * h * 4), w2 = w * 2;
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const e = src[y * w + x];
    const b = y > 0 ? src[(y - 1) * w + x] : e, hh = y < h - 1 ? src[(y + 1) * w + x] : e;
    const d = x > 0 ? src[y * w + x - 1] : e, f = x < w - 1 ? src[y * w + x + 1] : e;
    let e0 = e, e1 = e, e2 = e, e3 = e;
    if (b !== hh && d !== f) {
      if (d === b) e0 = d;
      if (b === f) e1 = f;
      if (d === hh) e2 = d;
      if (hh === f) e3 = f;
    }
    const at = 2 * y * w2 + 2 * x;
    out[at] = e0; out[at + 1] = e1; out[at + w2] = e2; out[at + w2 + 1] = e3;
  }
  return out;
}
// One change to the selected pixels: where their box goes, and what becomes of a grid laid
// over it (the pixels, with "#00000000" for empty, or the mask, with false). `how` is a
// flip or quarter turn by name, { dx, dy } to move, { angle } to turn, or { w, h } to scale
// from the top left corner. `whole` says a whole box stays a whole box.
function reshape(r, how) {
  if (typeof how === "string") return { box: turnedBox(r, how), grid: (g) => turnedRows(g, how), whole: true };
  if ("dx" in how) return { box: { x: r.x + how.dx, y: r.y + how.dy, w: r.w, h: r.h }, grid: (g) => g, whole: true };
  if ("angle" in how) return { box: angleBox(r, how.angle), grid: (g, blank) => angleRows(g, how.angle, blank), whole: angleOf(how.angle) % 90 === 0 };
  return { box: { x: r.x, y: r.y, w: how.w, h: how.h }, grid: (g) => scaledRows(g, how.w, how.h), whole: true };
}
// Whether a selection lies wholly on the canvas. Measured after its empty margin is cut,
// so a turn whose box pokes past an edge only where nothing is selected is still made.
function fitsCanvas(s) { return Boolean(s) && s.x >= 0 && s.y >= 0 && s.x + s.w <= doc.w && s.y + s.h <= doc.h; }
// What a change does, worked out once from the pixels read: the selection after it (not
// yet cut to the canvas) and the one write it makes. Each selected pixel that is not empty
// is erased, and the changed pixels are put down where the change takes them, over what is
// there. The pixels and the mask go through the change together, as one grid in which an
// unselected pixel is `false`, a value of its own and not the same as a selected empty
// pixel. So RotSprite, which looks at neighbours, makes one decision per pixel, and every
// pixel put down is inside the new selection: a selection that fits the canvas covers
// everything written.
function changed(rows, r, change) {
  const grid = rows.map((row, y) => row.map((colour, x) => (!r.mask || r.mask[y][x] ? colour : false)));
  const out = change.grid(grid, false), b = change.box, pixels = new Map();
  grid.forEach((row, y) => row.forEach((colour, x) => { if (colour !== false && !(colour.endsWith("00") && colour.length === 9)) pixels.set((r.x + x) + "," + (r.y + y), ERASE); }));
  placed(out.map((row) => row.map((cell) => (cell === false ? ERASE : cell))), b.x, b.y, pixels);
  return { to: trimmed(b.x, b.y, out.map((row) => row.map((cell) => cell !== false))), pixels };
}
// ---- the on-canvas transform: its maths ------------------------------------------------
// A transform is `t`: the box the selected pixels are scaled to (x, y, w, h, whole pixels),
// mirrored left to right (`fx`) and top to bottom (`fy`) inside it, then turned `angle`
// degrees clockwise about its centre. It is always worked out from the pixels as they were
// lifted, never from an earlier preview, so scaling down and back up loses nothing.
function liftedTransform(r) { return { x: r.x, y: r.y, w: r.w, h: r.h, fx: false, fy: false, angle: 0 }; }
// Only moved: the same size, unmirrored and unturned.
function onlyMoved(t, r) { return t.w === r.w && t.h === r.h && !t.fx && !t.fy && angleOf(t.angle) === 0; }
// A turn by nearest neighbour, in the frame `angleRows` uses: the cheap preview of a turn
// while its handle is dragged. RotSprite is run once, when the handle is let go.
function nearestRows(rows, degrees, blank) {
  const h = rows.length, w = h ? rows[0].length : 0, a = angleOf(degrees);
  if (!h || !w) return [];
  if (a % 90 === 0) return angleRows(rows, a, blank);
  const f = angleFrame(w, h, a), out = [];
  for (let ty = 0; ty < f.h; ty++) {
    const row = [];
    for (let tx = 0; tx < f.w; tx++) {
      const u = f.dx + tx + 0.5 - w / 2, v = f.dy + ty + 0.5 - h / 2;
      const sx = Math.floor(u * f.c + v * f.s + w / 2 + 1e-9), sy = Math.floor(v * f.c - u * f.s + h / 2 + 1e-9);
      row.push(sx >= 0 && sy >= 0 && sx < w && sy < h ? rows[sy][sx] : blank);
    }
    out.push(row);
  }
  return out;
}
// The transform as one change for `changed`: scaled to the box by `scaledRows`, mirrored
// inside it, then turned, by RotSprite (`fine`) or by nearest neighbour. Mirrored after the
// scale, so a flip of a scaled float is exactly the mirror image of what is shown (nearest
// neighbour scaling to an odd ratio does not commute with a mirror).
function transformChange(t, fine) {
  return {
    box: angleBox(t, t.angle),
    grid: (g, blank) => {
      let out = g;
      if (!out.length || out.length !== t.h || out[0].length !== t.w) out = scaledRows(out, t.w, t.h);
      if (t.fx) out = turnedRows(out, "h");
      if (t.fy) out = turnedRows(out, "v");
      return (fine ? angleRows : nearestRows)(out, t.angle, blank);
    },
  };
}
// Whether a transform can be built at all: its scaled box and its turned box are each no
// more than a selection can hold. Asked before anything is built.
function transformFits(t) {
  const b = angleBox(t, t.angle);
  return t.w >= 1 && t.h >= 1 && t.w * t.h <= SELECTION_CAP && b.w * b.h <= SELECTION_CAP;
}
// Sine and cosine of a transform's angle, rounded as `angleFrame` rounds them.
function turnOf(degrees) {
  const a = angleOf(degrees) * Math.PI / 180;
  return { c: Math.round(Math.cos(a) * 1e12) / 1e12, s: Math.round(Math.sin(a) * 1e12) / 1e12 };
}
// A point of the box's own frame (from its centre, before the turn) on the sprite.
function fromBox(t, lx, ly) {
  const { c, s } = turnOf(t.angle), cx = t.x + t.w / 2, cy = t.y + t.h / 2;
  return { x: cx + lx * c - ly * s, y: cy + lx * s + ly * c };
}
// A point on the sprite in the box's own frame.
function intoBox(t, p) {
  const { c, s } = turnOf(t.angle), dx = p.x - (t.x + t.w / 2), dy = p.y - (t.y + t.h / 2);
  return { x: dx * c + dy * s, y: -dx * s + dy * c };
}
// The eight scale handles, by the sides they move (-1, 0 or 1 across and down).
const SIDES = { nw: [-1, -1], n: [0, -1], ne: [1, -1], e: [1, 0], se: [1, 1], s: [0, 1], sw: [-1, 1], w: [-1, 0] };
// Where the handles are, in sprite pixels: the corners and the middles of the sides of the
// turned box, and the turn handle `gap` beyond the top right corner, away from the centre.
function handleSpots(t, gap) {
  const out = {};
  for (const [name, [sx, sy]] of Object.entries(SIDES)) out[name] = fromBox(t, sx * t.w / 2, sy * t.h / 2);
  const len = Math.hypot(t.w / 2, t.h / 2) || 1;
  out.turn = fromBox(t, (t.w / 2) * (1 + gap / len), -(t.h / 2) * (1 + gap / len));
  return out;
}
// What a press at `p` takes hold of: a handle within `reach`, "inside" the turned box, or
// null. The turn handle first, then the corners, then the sides; in a box too small on the
// screen for handles and a move both, the inside is the move.
function handleUnder(t, p, reach, gap) {
  const spots = handleSpots(t, gap), q = intoBox(t, p);
  const inside = Math.abs(q.x) <= t.w / 2 && Math.abs(q.y) <= t.h / 2;
  if (inside && Math.min(t.w, t.h) < 4 * reach) return "inside";
  for (const name of ["turn", "nw", "ne", "se", "sw", "n", "e", "s", "w"]) {
    if (Math.hypot(spots[name].x - p.x, spots[name].y - p.y) <= reach) return name;
  }
  return inside ? "inside" : null;
}
// A scale handle dragged to `p`, from the transform `t0` it started on. The opposite side
// stays put, or with Alt the centre does; Shift keeps the proportions (a side handle then
// scales the other way about the centre too). Dragged across the opposite side, the box
// mirrors. Worked out in the box's own frame, so a turned box scales along its own sides.
function scaledBy(t0, name, p, mods) {
  const [sx, sy] = SIDES[name], m = mods || {}, q = intoBox(t0, p);
  const along = (side, size, at) => (!side ? size : m.alt ? 2 * side * at : side * at + size / 2);
  let sw = along(sx, t0.w, q.x), sh = along(sy, t0.h, q.y);
  if (m.shift) {
    if (sx && sy) {
      const k = Math.max(Math.abs(sw) / t0.w, Math.abs(sh) / t0.h);
      sw = (sw < 0 ? -1 : 1) * k * t0.w; sh = (sh < 0 ? -1 : 1) * k * t0.h;
    } else if (sx) sh = Math.abs(sw) / t0.w * t0.h;
    else sw = Math.abs(sh) / t0.h * t0.w;
  }
  const w = Math.max(1, Math.round(Math.abs(sw))), h = Math.max(1, Math.round(Math.abs(sh)));
  const gx = sw < 0 ? -1 : 1, gy = sh < 0 ? -1 : 1;
  // The new centre in the old box's frame: the side that stays put, then half the new size
  // towards the pointer; with Alt, or on an axis the handle does not move, the centre.
  const lx = !sx || m.alt ? 0 : -sx * t0.w / 2 + sx * gx * w / 2;
  const ly = !sy || m.alt ? 0 : -sy * t0.h / 2 + sy * gy * h / 2;
  const c = fromBox(t0, lx, ly);
  return { x: Math.round(c.x - w / 2), y: Math.round(c.y - h / 2), w, h, fx: t0.fx !== (gx < 0), fy: t0.fy !== (gy < 0), angle: t0.angle };
}
// The turn handle dragged from `from` to `p`: turned by the angle the pointer swept about
// the centre, to a tenth of a degree; with Shift, to the nearest 15 degrees.
function turnedBy(t0, from, p, mods) {
  const cx = t0.x + t0.w / 2, cy = t0.y + t0.h / 2;
  const swept = (Math.atan2(p.y - cy, p.x - cx) - Math.atan2(from.y - cy, from.x - cx)) * 180 / Math.PI;
  let angle = t0.angle + swept;
  if (mods && mods.shift) angle = Math.round(angle / 15) * 15;
  return Object.assign({}, t0, { angle: tenthOf(angle) });
}
// A transform's place and size in words, for the readout beside the pointer.
function transformWords(t) {
  return "x " + t.x + ", y " + t.y + ", " + t.w + " x " + t.h + (angleOf(t.angle) ? ", " + angleOf(t.angle) + " deg" : "") +
         (t.fx ? ", mirrored" : "") + (t.fy ? ", flipped" : "");
}
// ---- snapping --------------------------------------------------------------------------
// Snapping is pure: a value and the targets in, the target it lands on out. The nearest
// target within `within` wins; of two as near, the first listed; nothing further away.
function snapFind(v, targets, within) {
  const fixed = Array.isArray(targets) ? targets : targets.fixed;
  const grid = Array.isArray(targets) ? null : targets.grid;
  let best = null, gap = Infinity;
  for (const t of fixed) {
    const d = Math.abs(t - v);
    if (d <= within && d < gap) { gap = d; best = t; }
  }
  // Test only the nearest grid line on the canvas. At the midpoint take the
  // lower line, as the old ascending list did; fixed targets win equal gaps.
  if (grid && grid.lastIndex >= 0) {
    const index = Math.min(grid.lastIndex, Math.max(0, Math.ceil((v - grid.first) / grid.step - 0.5)));
    const t = grid.first + index * grid.step, d = Math.abs(t - v);
    if (d <= within && d < gap) best = t;
  }
  return best;
}
// A box's edges (and middle) moving together: the shift that puts the nearest of `edges`
// on its nearest target, and which target, or null. Ties go to the first edge, then the
// first target.
function snapShift(edges, targets, within) {
  let best = null;
  for (const e of edges) {
    const t = snapFind(e, targets, within);
    if (t !== null && (!best || Math.abs(t - e) < Math.abs(best.d))) best = { d: t - e, at: t };
  }
  return best;
}
// A pixel snapped by its nearer edge: the pixel touching the target on the side the pointer
// is, or the pixel under the pointer when no target is near. `at` is the target, or null.
function snapPixel(v, targets, within) {
  const t = snapFind(v, targets, within);
  return { pixel: t === null ? Math.floor(v) : v >= t ? t : t - 1, at: t };
}
// Written the way a stroke is: the selected pixels are read from the layer, erased, and
// put down again changed, all in one write, so it is one undo step and Claude hears of it.
// The read and the write are one job in the write line (see lineWrite), and the selection
// moves only once the server has taken the write. `how` is as reshape takes it. The rule
// is the floating transform's: what a change carries off the canvas is cut, and the
// selection with it (said, for a change that is not a move); a change that would leave
// nothing on the canvas is not made.
function changeSelection(how) {
  if (!sel.rect || !canEdit() || !pixelLayer()) { draw(); return Promise.resolve(); }
  // Where the change belongs is fixed now: the frame, layer or file on the stage may be a
  // different one by the time its turn comes, and it still finishes where it was started.
  const asked = sel.rect, target = targetNow(), moving = typeof how === "object" && "dx" in how;
  return lineWrite(target, async () => {
    const r = stillSelected(asked);
    if (!r || app.busy) return null;
    const change = reshape(r, how);
    // Refused before anything is read: a box too large to read back or to turn.
    const most = Math.max(r.w * r.h, change.box.w * change.box.h);
    if (most > SELECTION_CAP) {
      toast("That needs a selection of " + most + " pixels, and the most a selection can cover is 65,536.", true);
      return null;
    }
    const rows = await readSelected(target, r);
    if (!rows || app.busy) return null;
    const { to, pixels } = changed(rows, r, change), kept = clipped(to);
    if (!kept) { toast("Changed that way, nothing would be left on the canvas, so nothing was changed.", true); return null; }
    if (!moving && !fitsCanvas(to)) toast("Part went off the canvas and was cut.");
    return { pixels, saved: () => { if (sel.rect === r) changedSelection(r, kept); } };
  }, "change to the selection");
}
function moveSelection(dx, dy) { return changeSelection({ dx, dy }); }
function turnSelection(how) { return changeCarry(how) ? Promise.resolve() : changeSelection(how); }
// A tilemap layer has no pixels for a selection to change.
function pixelLayer() {
  if (!tileLayer()) return true;
  toast("This is a tilemap layer, which holds tiles rather than pixels. Choose a pixel layer to change the selected pixels.");
  return false;
}
function eraseSelection() {
  dropCarry();                     // Delete during a transform erases the selection as it was
  if (!sel.rect || !canEdit() || !pixelLayer()) return Promise.resolve();
  const asked = sel.rect;
  return lineWrite(targetNow(), () => {
    const r = stillSelected(asked), pixels = new Map();
    if (!r) return null;
    for (let y = r.y; y < r.y + r.h; y++) for (let x = r.x; x < r.x + r.w; x++) if (!r.mask || r.mask[y - r.y][x - r.x]) pixels.set(x + "," + y, ERASE);
    return { pixels };
  }, "erase");
}
// A read in the write line, like a change's, so a copy made while a turn is on its way
// takes the turned pixels from where the turn left them.
function copySelection() {
  const c = carrying();
  if (c) {                         // a transform under way: what it shows, where it shows it
    if (!c.rows) { toast("The selected pixels are still being read. Try again in a moment.", true); return Promise.resolve(); }
    if (!c.fine || !c.built) buildCarry(c, true, true);
    if (!c.built) { toast(c.note, true); return Promise.resolve(); }
    // Cut to the canvas as the commit cuts it (`clipped`), so a paste puts back exactly the
    // pixels that were shown, where they were shown.
    const b = angleBox(c.t, c.t.angle), out = c.built.out;
    const kept = clipped({ x: b.x, y: b.y, w: b.w, h: b.h, mask: out.map((row) => row.map((cell) => cell !== false)) });
    if (!kept) { toast("None of it is on the canvas, so nothing was copied.", true); return Promise.resolve(); }
    const rows = out.slice(kept.y - b.y, kept.y - b.y + kept.h).map((row) => row.slice(kept.x - b.x, kept.x - b.x + kept.w).map((cell) => (cell === false ? ERASE : cell)));
    sel.clip = { rows, mask: kept.mask || null, x: kept.x, y: kept.y };
    toast("Copied");
    return Promise.resolve();
  }
  if (!sel.rect || !doc.layer) return Promise.resolve();
  const asked = sel.rect, target = targetNow();
  return queued(async () => {
    const r = stillSelected(asked);
    if (!r) return;
    const rows = await readSelected(target, r);
    if (rows) { sel.clip = { rows: masked(rows, r.mask), mask: r.mask || null, x: r.x, y: r.y }; toast("Copied"); }
  }, keeps());
}
// A paste goes where the selection it was asked on is when its turn comes (or, asked with
// none, where the copy came from), and the pasted pixels become the selection once the
// server has them.
function pasteSelection() {
  if (!sel.clip || !canEdit() || !pixelLayer()) return Promise.resolve();
  if (!commitCarry()) return Promise.resolve();   // the transform is written first; the paste lands after it
  const clip = sel.clip, asked = sel.rect;
  return lineWrite(targetNow(), () => {
    // Like every queued change, a paste asked about a selection the person has since
    // replaced is dropped: it would land where they no longer are and take the selection.
    const now = stillSelected(asked);
    if (asked && !now) return null;
    const before = sel.rect, at = now || clip;
    const pasted = { x: at.x, y: at.y, w: clip.rows[0].length, h: clip.rows.length };
    if (clip.mask) pasted.mask = clip.mask;
    return {
      pixels: placed(clip.rows, at.x, at.y, new Map()),    // not masked by the old selection
      saved: () => {
        if (sel.rect !== before) return;                     // the person has moved on
        changedSelection(null, clipped(pasted));
        setTool(pen.tool === "lasso" ? "lasso" : "select");
      },
    };
  }, "paste");
}

// ---- the on-canvas transform -----------------------------------------------------------
// Handles round the selection scale it, turn it and move it. The selected pixels are read
// once (the same read every selection change makes, in the write line), and from then on
// they float over the stage as a picture: nothing is written and nothing is read again
// until the transform is committed, and the layer's pixels on the stage are never touched,
// so Escape leaves everything exactly as it was. Every preview is worked out from the
// pixels as read, never from the last preview.
// The rule, the same everywhere:
// - Enter, the options bar's Apply, a click outside the box and a change of tool commit it
//   as one write (one undo step). A commit that cannot be made (too many pixels for one
//   write, wholly off the canvas) is refused with a message and the float stays, so it can
//   be changed; a change of tool then cancels it, and says so. One asked for while the
//   pixels are still being read is made as soon as they are in (or refused then, the same
//   way); dropped before that for any reason, it says it was not applied.
// - Escape, the options bar's Cancel, Undo, Redo, another file, frame or layer, the sprite
//   being read again and Claude's turn starting cancel it; the ones the person did not ask
//   for directly say so. Delete cancels it and erases the selection as it was.
// - Play is refused while a transform is under way, and nothing floats while playing.
// - Part of it off the canvas is cut when it is written, and the selection is cut with it;
//   the float says so before. Wholly off the canvas, it is not written.
// - Once committed it is written whatever the person does next, or the reason it was not
//   is shown. Until its write is answered it stays drawn where it lands, and no new
//   transform starts on its selection (the selection it leaves is known only then).
const TURN_GAP = 18;              // CSS pixels from the top right corner to the turn handle
const HANDLE_REACH = 5;           // CSS pixels around a handle that take hold of it
const SNAP_REACH = 6;             // CSS pixels within which a dragged edge snaps
const STILL_WRITING = "The last transform is still being written. Try again once it lands.";
const TOO_LARGE = "Too large: a selection holds up to 65,536 pixels";
const OFF_CANVAS = "Off the canvas: move it back in to apply";
const PART_OFF = "Part is off the canvas and will be cut";
const NOT_APPLIED = "The transform was not applied";
// Whether a cell of a lifted or built grid puts a pixel down: selected and not empty.
function solidCell(cell) { return cell !== false && !(cell.length === 9 && cell.endsWith("00")); }
// The transform under way, or null; one whose selection, file, frame or layer is no longer
// the one on the stage is cancelled here, wherever it is asked about.
function carrying() {
  if (!carry) return null;
  if (sel.rect !== carry.r) dropCarry("The transform was cancelled because the selection changed.");
  else if (!onStage(carry.target) || tileLayer()) dropCarry("", NOT_APPLIED + " because the frame, layer or file changed.");
  return carry;
}
// Every float that goes, goes here. `why` is said whenever it is given; one whose commit
// was accepted while its pixels were still being read (Enter, Apply) always says it was
// not applied, with `owed` as the reason when there is one, so an accepted commit ends in
// exactly one write or exactly one message whatever drops it.
function dropCarry(why, owed) {
  if (!carry) return;
  const queuedCommit = Boolean(carry.whenRead);
  carry.split = null;              // its pictures go with it
  carry = null;
  if (why) toast(why);
  else if (queuedCommit) toast(owed || NOT_APPLIED + ".");
  showTransform();
  draw();
}
// A committed transform still on its way, when it is on the stage, so it is drawn there.
function landing() { return applying && onStage(applying.target) ? applying : null; }
// The transform the overlays draw: the one under way, or one committed whose selection is
// still the one shown.
function shownCarry() {
  const c = carrying();
  if (c) return c;
  const a = landing();
  return a && sel.rect === a.r ? a : null;
}
// ---- the frame split around a floating transform (issue 310) ---------------------------
// The stage's picture is the server's render of every layer, so the place the pixels were
// lifted from could only be shown as the checker, hiding the layers under it, and the
// float was drawn over layers that should cover it. Once the lift is read, the page asks
// the server once for the frame split around the layer: the layers below as one picture,
// the layer alone at full strength with the opacity the frame draws it at, and each shown
// layer above. It puts them back together itself, with the float put down in its layer
// as the write will put it, with Aseprite's own arithmetic (`blendNormal`), so what it
// shows is the stage's picture after the write. Asked for without waiting: the float works
// with the checker until the pictures come, and keeps it if they never do. The server
// answers not exact (and the checker stays) unless the pictures put back together equal
// the stage's own render of the frame (see split.py for what that leaves out). The page
// does not ask for a sprite over LAYER_CAP pixels. Any write to the frame makes the
// pictures old, and they are not used.
function askSplit(c) {
  if (doc.w * doc.h > LAYER_CAP) return;
  const t = c.target, version = doc.version, w = doc.w, h = doc.h;
  const query = new URLSearchParams(withStamp({ file: t.file, frame: String(t.frame), layer: t.layer }));
  call("/api/split?" + query).then(async (got) => {
    if (!splitWanted(c, version)) return;
    if (!got.ok) { if (got.stale) changedOutside(t.file); return; }
    if (!got.exact || got.width !== w || got.height !== h || !Array.isArray(got.above)) return;
    let pictures = null;
    try { pictures = await Promise.all([got.below, got.own, ...got.above].map((data) => pictureFrom(data, w, h))); } catch (problem) { return; }
    if (!splitWanted(c, version)) return;
    const [below, own, ...above] = pictures;
    c.split = { w, h, below, layer: withoutLifted(own, w, h, c), above,
                opacity: clamp(Math.round(Number(got.opacity)) || 0, 0, 255), version, made: null };
    draw();
  }, () => {});
}
function splitWanted(c, version) { return carry === c && doc.version === version && onStage(c.target); }
// The split the stage is drawn from now, or null: the float's, while it is under way and
// the frame is as it was split, or while its commit is being written.
function splitShown() {
  const c = shownCarry();
  if (!c || !c.split) return null;
  return (c === carry && c.split.version === doc.version) || c === applying ? c.split : null;
}
// A picture the server sent: the sprite's RGBA bytes, straight (not premultiplied, so a
// partly transparent pixel keeps its exact colour, which a PNG drawn into a canvas does
// not), deflated, in base64.
async function pictureFrom(data, w, h) {
  const bytes = Uint8Array.from(atob(String(data)), (ch) => ch.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("deflate"));
  const raw = new Uint8ClampedArray(await new Response(stream).arrayBuffer());
  if (raw.length !== w * h * 4) throw new Error("a picture of the wrong size");
  return raw;
}
// Aseprite's normal blend, as its renderer draws a cel onto what is under it
// (`rgba_blender_normal` with the cel's opacity, doc/blend_funcs.cpp), in integers: the
// source's alpha times the opacity (MUL_UN8, rounded), then each channel moved toward the
// source by alpha over the result's alpha, truncated. Measured against Aseprite's own
// render of RGB and grayscale stacks at five opacities with no difference at all (the
// fixture in tests). `onto` is changed in place, from byte `from` to byte `to`; both are
// RGBA bytes of one size.
function mulUn8(a, b) { const t = a * b + 0x80; return ((t >> 8) + t) >> 8; }
function blendNormal(onto, src, opacity, from = 0, to = onto.length) {
  for (let i = from; i < to; i += 4) {
    const sa = src[i + 3];
    if (!onto[i + 3]) {
      onto[i] = src[i]; onto[i + 1] = src[i + 1]; onto[i + 2] = src[i + 2]; onto[i + 3] = mulUn8(sa, opacity);
      continue;
    }
    if (!sa) continue;
    const a = mulUn8(sa, opacity), ba = onto[i + 3], ra = a + ba - mulUn8(ba, a);
    for (let k = i; k < i + 3; k++) onto[k] += Math.trunc((src[k] - onto[k]) * a / ra);
    onto[i + 3] = ra;
  }
  return onto;
}
// The frame put back together: below, the layer at its opacity, each layer above in turn.
// Into `out` only inside `box` (the rest is left as `out` has it), or the whole frame.
function composeSplit(split, layer, out = null, box = null) {
  const spans = [];
  if (out && box) {
    for (let y = box.y; y < box.y + box.h; y++) spans.push([(y * split.w + box.x) * 4, (y * split.w + box.x + box.w) * 4]);
  } else {
    out = new Uint8ClampedArray(split.below.length);
    spans.push([0, out.length]);
  }
  for (const [from, to] of spans) {
    out.set(split.below.subarray(from, to), from);
    blendNormal(out, layer, split.opacity, from, to);
    for (const above of split.above) blendNormal(out, above, 255, from, to);
  }
  return out;
}
// RGBA bytes the size of the sprite as a canvas, for the stage to draw like its own picture.
function bytesPicture(bytes, w, h, canvas) {
  canvas = canvas || document.createElement("canvas");
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const ctx = canvas.getContext("2d"), image = ctx.createImageData(w, h);
  image.data.set(bytes);
  ctx.putImageData(image, 0, 0);
  return canvas;
}
// The layer with the float put down in it as the write puts it down: the write (`changed`,
// `placed`) erases the lifted pixels and sets each float pixel with any alpha to exactly its
// colour, partly transparent ones included, so a pixel the layer kept under the float is
// replaced, not blended under it; a float pixel with no alpha leaves the layer as it is.
// Built from the very cells the commit sends. While a handle is dragged the float is the
// sketch, drawn by the canvas at one pixel a cell and read back (a canvas keeps partly
// transparent pixels premultiplied, so those can be a level off until the handle is let
// go). A float that cannot be applied is not put down. With it, the box of the pixels the
// float set, or null.
function layerWithFloat(split, c) {
  const layer = new Uint8ClampedArray(split.layer), w = split.w, h = split.h;
  let x0 = w, y0 = h, x1 = -1, y1 = -1;
  const set = (x, y) => { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); };
  if (!c || c.note) return { layer, box: null };
  if (c.sketch && c.lifted) {
    split.sketch = split.sketch || document.createElement("canvas");
    const canvas = split.sketch;
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, w, h);
    drawFloat(ctx, c, { ox: 0, oy: 0, cell: 1 }, 1);
    const float = ctx.getImageData(0, 0, w, h).data;
    for (let i = 0; i < layer.length; i += 4) {
      if (float[i + 3]) { layer.set(float.subarray(i, i + 4), i); set((i / 4) % w, Math.floor(i / 4 / w)); }
    }
  } else if (c.built && c.built.out) {
    const b = angleBox(c.t, c.t.angle), cache = new Map();
    c.built.out.forEach((row, dy) => row.forEach((cell, dx) => {
      const x = b.x + dx, y = b.y + dy;
      if (solidCell(cell) && x >= 0 && y >= 0 && x < w && y < h) { putCached(cache, layer, w, x, y, cell); set(x, y); }
    }));
  }
  return { layer, box: x1 < 0 ? null : { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 } };
}
// The picture the stage shows while the split is: worked out once for each state of the
// float (where it is, its build, whether it is the sketch), not for each paint, and then
// only where the float is: the frame without it is put together once.
function splitPicture(split, c) {
  const key = c ? [JSON.stringify(c.t), c.sketch, c.note].join("|") : "", built = c ? c.built : null;
  const made = split.made;
  if (made && made.key === key && made.built === built) return made.canvas;
  if (!split.base) split.base = composeSplit(split, split.layer);
  const { layer, box } = layerWithFloat(split, c), pixels = new Uint8ClampedArray(split.base);
  if (box) composeSplit(split, layer, pixels, box);
  split.made = { key, built, layer, canvas: bytesPicture(pixels, split.w, split.h, made && made.canvas) };
  return split.made.canvas;
}
// The layer alone with the pixels the float lifted taken out: selected and not empty.
function withoutLifted(layer, w, h, c) {
  const r = c.r;
  c.rows.forEach((row, y) => row.forEach((colour, x) => {
    const px = r.x + x, py = r.y + y;
    if ((r.mask && !r.mask[y][x]) || !solidCell(colour) || px < 0 || py < 0 || px >= w || py >= h) return;
    layer.fill(0, (py * w + px) * 4, (py * w + px) * 4 + 4);
  }));
  return layer;
}
// A committed transform's result drawn from its split, shown in place of the stage's
// picture until the frame is read again (`doc.buf` replaced) or the stage moves on.
let stageHold = null;
// The layer is the written layer: the split's layer with the very pixels the write sent
// set in it, so it is what the file now holds, put back together as the frame is drawn.
function holdSplit(c, pixels) {
  const s = c.split, layer = new Uint8ClampedArray(s.layer), cache = new Map();
  for (const [key, colour] of pixels) {
    const [x, y] = key.split(",").map(Number), at = (y * s.w + x) * 4;
    if (x < 0 || y < 0 || x >= s.w || y >= s.h) continue;
    layer.fill(0, at, at + 4);
    if (colour !== ERASE) putCached(cache, layer, s.w, x, y, colour);
  }
  stageHold = { picture: bytesPicture(composeSplit(s, layer), s.w, s.h), layer,
                buf: doc.buf, file: doc.file, frame: doc.frame, version: doc.version };
}
// The held result, until the stage's picture is replaced, the stage moves to another
// frame or file, or anything else is written to the frame.
function held() {
  const h = stageHold;
  if (h && (h.buf !== doc.buf || h.file !== doc.file || h.frame !== doc.frame || h.version !== doc.version)) stageHold = null;
  return stageHold ? stageHold.picture : null;
}
// The selection's pixels lifted: the read is queued like any change's, so it sees every
// write asked for before it, and the preview shows the box until it comes back. Refused
// before anything is read when the selection is larger than a transform can lift, and
// while a transform of this selection is still being written.
function beginCarry() {
  if (carrying()) return carry;
  if (!sel.rect || !canEdit() || !pixelLayer()) return null;
  const r = sel.rect;
  if (applying && applying.r === r) { toast(STILL_WRITING); return null; }
  if (r.w * r.h > SELECTION_CAP) {
    toast("That selection covers " + (r.w * r.h).toLocaleString("en-US") + " pixels, and a transform can lift up to 65,536. Select less.", true);
    return null;
  }
  const c = { r, target: targetNow(), rows: null, t: liftedTransform(r), fine: true, built: null, picture: null, gone: null,
              lifted: null, sketch: false, note: "", hint: "", warn: "", erased: 0, counted: false, whenRead: null };
  carry = c;
  queued(async () => {
    if (carry !== c) return;
    let failed = "";
    const rows = await readSelected(c.target, c.r, (error) => { failed = error; });
    if (carry !== c) return;
    if (!rows) {                     // said once: as the transform's, when a commit waits on it
      if (!c.whenRead) toast(failed, true);
      dropCarry("", NOT_APPLIED + ": " + failed);
      return;
    }
    if (app.busy) { dropCarry("", NOT_APPLIED + " because Claude started drawing."); return; }
    c.rows = rows;
    c.erased = rows.reduce((n, row, y) => n + row.filter((colour, x) => (!r.mask || r.mask[y][x]) && solidCell(colour)).length, 0);
    c.gone = gonePicture(rows, c.r);
    c.lifted = floatPicture(rows, c.r);
    askSplit(c);                     // never waited for: the float works with the checker meanwhile
    const dragging = drag.on && Boolean(drag.xform);
    buildCarry(c, dragging ? c.fine : true, !dragging);
    showTransform();
    draw();
    // Committed while it was being read: committed now, as it is. Refused, it stays to be
    // changed, unless the commit came from leaving the selecting tools.
    const then = c.whenRead;
    c.whenRead = null;
    if (then && !commitCarry() && then === "leaving") dropCarry("So the transform was cancelled.");
  }, keeps());
  showTransform();
  return c;
}
// Where the lifted pixels were, as the stage's checker, so they read as gone from there.
function gonePicture(rows, r) {
  const canvas = document.createElement("canvas");
  canvas.width = r.w; canvas.height = r.h;
  const ctx = canvas.getContext("2d"), image = ctx.createImageData(r.w, r.h);
  rows.forEach((row, y) => row.forEach((colour, x) => {
    if ((r.mask && !r.mask[y][x]) || !solidCell(colour)) return;
    putColour(image.data, r.w, x, y, (r.x + x + r.y + y) % 2 ? "#333963" : "#2b3058");
  }));
  ctx.putImageData(image, 0, 0);
  return canvas;
}
// The lifted pixels as they were, drawn scaled and turned by the canvas while a handle is
// dragged (see `sketchCarry`).
function floatPicture(rows, r) {
  const canvas = document.createElement("canvas");
  canvas.width = r.w; canvas.height = r.h;
  const ctx = canvas.getContext("2d"), image = ctx.createImageData(r.w, r.h), cache = new Map();
  rows.forEach((row, y) => row.forEach((colour, x) => {
    if ((!r.mask || r.mask[y][x]) && solidCell(colour)) putCached(cache, image.data, r.w, x, y, colour);
  }));
  ctx.putImageData(image, 0, 0);
  return canvas;
}
// The preview for the transform as it is now. Refused before anything is built when it
// is larger than a selection can be; otherwise built from the lifted pixels (RotSprite
// when `fine`, nearest neighbour while a turn handle is dragged). The turned and scaled
// grid depends only on the size, the mirrors, the angle and the method, so a move reuses it
// (a RotSprite result is never worked out again for a nudge). Where it lands is checked
// against the canvas from the box of its selected cells, found once per grid. How many
// pixels the write would be is counted (`counting`) when a handle is let go and for each
// key, field and button, never for each move of the pointer.
function buildCarry(c, fine, counting = true) {
  c.note = ""; c.hint = ""; c.warn = ""; c.fine = fine; c.counted = false; c.sketch = false;
  if (!c.rows) return;
  const t = c.t;
  if (!transformFits(t)) { c.note = TOO_LARGE; c.picture = null; return; }
  const shape = [t.w, t.h, t.fx, t.fy, t.angle, fine].join(" ");
  if (!c.built || c.built.shape !== shape) {
    const grid = c.rows.map((row, y) => row.map((colour, x) => (!c.r.mask || c.r.mask[y][x] ? colour : false)));
    const out = transformChange(t, fine).grid(grid, false), h = out.length, w = h ? out[0].length : 0;
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, w); canvas.height = Math.max(1, h);
    const ctx = canvas.getContext("2d"), image = ctx.createImageData(canvas.width, canvas.height), cache = new Map();
    let solid = 0, x0 = w, y0 = h, x1 = -1, y1 = -1;
    out.forEach((row, y) => row.forEach((cell, x) => {
      if (cell === false) return;
      x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
      if (solidCell(cell)) { solid += 1; putCached(cache, image.data, canvas.width, x, y, cell); }
    }));
    ctx.putImageData(image, 0, 0);
    c.built = { shape, out, solid, inset: x1 < 0 ? null : { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 } };
    c.picture = canvas;
  }
  const b = angleBox(t, t.angle), i = c.built.inset;
  const kept = i && onCanvas({ x: b.x + i.x, y: b.y + i.y, w: i.w, h: i.h });
  if (!kept) { c.note = OFF_CANVAS; return; }
  if (kept.w !== i.w || kept.h !== i.h) c.warn = PART_OFF;
  if (counting) countCarry(c);
}
// How many pixels the write would be: each selected pixel that shows is erased and each
// pixel put down is set, once each. Settled by bounds where they can settle it (more than
// the most erased alone, or no more than the most with both added up), so a nudge of a
// large float does not count it pixel by pixel; counted exactly only between the two.
function countCarry(c) {
  if (!c.rows || !c.built || c.note) return;
  c.counted = true;
  const erased = c.erased;
  if (erased > EDIT_CAP) { c.note = "Too many pixels for one change: " + erased.toLocaleString("en-US") + " or more of 20,000"; return; }
  if (erased + c.built.solid <= EDIT_CAP) return;
  const out = c.built.out, n = changed(c.rows, c.r, { box: angleBox(c.t, c.t.angle), grid: () => out }).pixels.size;
  if (n > EDIT_CAP) c.note = "Too many pixels for one change: " + n.toLocaleString("en-US") + " of 20,000";
}
// While a scale or turn handle is dragged nothing is built: the lifted pixels are drawn
// scaled, mirrored and turned by the canvas itself, nearest neighbour, which costs the same
// at any size, and where it lands is judged from its box. It is built (RotSprite) and
// counted once, when the handle is let go, and before anything reads it (a commit, a copy).
function sketchCarry(c) {
  c.note = ""; c.hint = ""; c.warn = ""; c.fine = false; c.counted = false; c.sketch = true;
  const b = angleBox(c.t, c.t.angle), kept = onCanvas(b);
  if (!kept) c.note = OFF_CANVAS;
  else if (kept.w !== b.w || kept.h !== b.h) c.warn = PART_OFF;
}
// A new transform for the one under way: refused, and the handles stay where they were,
// when it is larger than a selection can be. That is said while it is asked for (`hint`),
// and is not a reason to refuse the commit of the transform that stays, which fits.
function setCarry(c, t, fine, counting = true, sketching = false) {
  if (!transformFits(t)) { c.hint = TOO_LARGE; showTransform(); return false; }
  c.t = t;
  if (sketching && c.rows) sketchCarry(c);
  else buildCarry(c, fine, counting);
  showTransform();
  return true;
}
// Why a commit cannot be made now, or "".
function carryRefusal(c) {
  if (!c.fine) buildCarry(c, true, true);
  else if (!c.counted) countCarry(c);
  return c.note;
}
// The selected pixels read again are the ones lifted: unselected pixels in the box are not
// part of the transform, and a change to them does not stop it.
function sameSelected(rows, lifted, mask) {
  if (!rows || rows.length !== lifted.length) return false;
  return rows.every((row, y) => row.length === lifted[y].length && row.every((colour, x) => (mask && !mask[y][x]) || colour === lifted[y][x]));
}
// Commit: one write, worked out in the write line from the selection read again, which has
// to hold what was lifted (anything else has changed it, and nothing is written). True when
// it is on its way (or there was nothing to write); false when it was refused, and then the
// float stays and the reason is shown. Accepted, it is written even if the person moves on
// to another selection meanwhile, and if it cannot be, the reason is shown.
function commitCarry(leaving) {
  const c = carrying();
  if (!c) return true;
  // Nothing changed: no write, so no undo step.
  if (JSON.stringify(c.t) === JSON.stringify(liftedTransform(c.r))) { dropCarry(); return true; }
  // Still being read: committed as soon as the read is in (the read is ahead in the line).
  if (!c.rows) { c.whenRead = leaving ? "leaving" : "commit"; showTransform(); return true; }
  const why = carryRefusal(c);
  if (why) {
    toast(why + ". Change the transform, or press Escape to cancel it.", true);
    showTransform(); draw();
    return false;
  }
  carry = null;
  applying = c;
  const t = c.t, r = c.r, claude = "Claude started drawing before the transform was written, so it was not applied.";
  const done = lineWrite(c.target, async () => {
    if (app.busy) { toast(claude, true); return null; }
    const rows = await readSelected(c.target, r);
    if (!rows) return null;                               // the read has said why
    if (app.busy) { toast(claude, true); return null; }
    if (!sameSelected(rows, c.rows, r.mask)) {
      toast("The selected pixels changed while they were being transformed, so nothing was changed.", true);
      return null;
    }
    const { to, pixels } = changed(rows, r, transformChange(t, true));
    const kept = clipped(to);
    if (!kept) { toast("The transform is wholly off the canvas, so nothing was changed.", true); return null; }
    // Written over a split frame: the result, drawn from the split, is the stage until the
    // frame is read again, rather than the stage's own picture with the pixels painted
    // over every layer. Held from the answer on, before the selection moves on.
    return { pixels, saved: () => { if (c.split) holdSplit(c, pixels); if (sel.rect === r) changedSelection(r, kept); } };
  }, "transform");
  const landed = () => {
    if (applying === c) applying = null;
    c.split = null;                  // its pictures go with it; a written result is held
    showTransform(); draw();
  };
  done.then(landed, landed);
  showTransform();
  draw();
  return true;
}
// The arrow keys: one pixel, or eight with Shift.
function nudgeCarry(dx, dy) {
  const c = beginCarry();
  if (!c) return;
  setCarry(c, Object.assign({}, c.t, { x: c.t.x + dx, y: c.t.y + dy }), c.fine);
  draw();
}
// The flip and turn buttons, Shift+H and Shift+V act on a transform under way: a mirror on
// the screen is the box's own mirror with the turn reversed.
function changeCarry(how) {
  const c = carrying();
  if (!c) return false;
  const t = Object.assign({}, c.t);
  if (how === "h") { t.fx = !t.fx; t.angle = tenthOf(-t.angle); }
  else if (how === "v") { t.fy = !t.fy; t.angle = tenthOf(-t.angle); }
  else if (how === "cw" || how === "ccw") t.angle = tenthOf(t.angle + (how === "cw" ? 90 : -90));
  else if ("angle" in how) t.angle = tenthOf(t.angle + how.angle);
  else if ("w" in how) { t.w = how.w; t.h = how.h; }
  setCarry(c, t, true);
  draw();
  return true;
}
// Text that a page element shows, set only when it changes, so a live region is not read
// out again for every paint.
function setText(id, text) { const node = $(id); if (node.textContent !== text) node.textContent = text; }
// The options bar's fields: the transform as it is, or the selection's box.
function showTransform() {
  const c = carry, a = !c && landing() && sel.rect === applying.r ? applying : null, r = sel.rect;
  const t = c ? c.t : a ? a.t : r ? liftedTransform(r) : null, off = !t || Boolean(tileLayer()) || Boolean(a);
  const values = { xfx: t && t.x, xfy: t && t.y, xfw: t && t.w, xfh: t && t.h, xfangle: t && angleOf(t.angle) };
  for (const [id, value] of Object.entries(values)) {
    const field = $(id);
    field.disabled = off;
    if (document.activeElement !== field) field.value = t ? String(value) : "";
  }
  $("xfapply").disabled = !c; $("xfcancel").disabled = !c;
  setText("xfnote", c ? c.note || c.hint || (c.rows ? c.warn : c.whenRead ? "Reading the selection, then applying it" : "Reading the selection")
    : a ? "Writing the transform" : "");
  setText("xfwhy", !r ? "Select an area first" : tileLayer() ? "A tilemap layer holds tiles, so it has no pixels to transform"
    : a ? "The last transform is still being written" : "");
}
// A press with the selecting tools, asked before anything else the press could do: "done"
// when it was taken here (a handle grabbed, a floating transform moved), "fresh" when a
// floating transform was committed by a press outside it and the press goes on to start a
// new selection there (never to move the old one), false when it is the press it always
// was (a move inside a selection that is not floating, a new selection outside one).
function transformDown(L, at, event) {
  const r = sel.rect;
  if (!r || tileLayer()) return false;
  const c = carrying(), a = !c && applying && applying.r === r ? applying : null;
  const p = spriteAt(L, at), unit = L.ratio / L.cell, t = c ? c.t : a ? a.t : liftedTransform(r);
  const hit = handleUnder(t, p, HANDLE_REACH * unit, TURN_GAP * unit);
  if (a) {
    if (hit === null) return "fresh";
    toast(STILL_WRITING);
    return "done";
  }
  if (!c && (hit === null || hit === "inside")) return false;
  if (c && hit === null) return commitCarry() ? "fresh" : "done";
  const k = beginCarry();
  if (!k) return "done";
  clearDrag();
  drag.on = true; drag.pan = false; drag.mods = modsOf(event);
  drag.xform = { name: hit, start: Object.assign({}, k.t), from: p };
  drag.targets = snapTargets(k.r);
  draw();
  return "done";
}
// A handle dragged: the transform worked out again from where the drag started, so moving
// back and forth never adds anything up. Edges snap with snapping on (Ctrl held turns it the
// other way): a move by the box's sides and middle, a scale by the side being dragged on an
// unturned box. While a handle is dragged the preview is the lifted pixels drawn by the
// canvas (`sketchCarry`): nothing is built or counted until it is let go.
function moveTransform(L, at, event) {
  const c = carrying(), x = drag.xform;
  if (!c) { cancelStroke(); return; }
  const p = spriteAt(L, at), mods = modsOf(event), within = SNAP_REACH * L.ratio / L.cell;
  const snapping = cam.snap !== mods.ctrl;
  drag.mods = mods; drag.snapped = null;
  let t;
  if (x.name === "inside") {
    let dx = p.x - x.from.x, dy = p.y - x.from.y;
    if (snapping) {
      const b = angleBox(x.start, x.start.angle);
      const sx = snapShift([b.x + dx, b.x + b.w + dx, b.x + b.w / 2 + dx], drag.targets.x, within);
      const sy = snapShift([b.y + dy, b.y + b.h + dy, b.y + b.h / 2 + dy], drag.targets.y, within);
      if (sx) dx += sx.d;
      if (sy) dy += sy.d;
      if (sx || sy) drag.snapped = { x: sx ? sx.at : null, y: sy ? sy.at : null };
    }
    t = Object.assign({}, x.start, { x: x.start.x + Math.round(dx), y: x.start.y + Math.round(dy) });
  } else if (x.name === "turn") t = turnedBy(x.start, x.from, p, mods);
  else {
    let q = p;
    if (snapping && angleOf(x.start.angle) === 0) {
      const [sx, sy] = SIDES[x.name];
      const ax = sx ? snapFind(p.x, drag.targets.x, within) : null, ay = sy ? snapFind(p.y, drag.targets.y, within) : null;
      q = { x: ax === null ? p.x : ax, y: ay === null ? p.y : ay };
      if (ax !== null || ay !== null) drag.snapped = { x: ax, y: ay };
    }
    t = scaledBy(x.start, x.name, q, mods);
  }
  if (x.name === "inside" && !c.sketch) setCarry(c, t, c.fine, false);
  else setCarry(c, t, false, false, true);
}
// A handle let go: a turn is worked out once more, by RotSprite, which is what is written,
// and the write it would make is counted.
function settleCarry() {
  const c = carrying();
  if (c) buildCarry(c, true, true);
  showTransform();
  draw();
}
// A shape's end, snapped: the pixel touching the nearest target on the pointer's side.
// For the line Ctrl turns snapping the other way; for the rectangle and ellipse Ctrl
// already means filled, so there only the Snap switch decides.
function snappedPoint(L, at, point, event) {
  drag.snapped = null;
  const on = pen.tool === "line" ? cam.snap !== Boolean(event.ctrlKey) : cam.snap;
  if (!on || !doc.file || !drag.targets) return point;
  const s = spriteAt(L, at), within = SNAP_REACH * L.ratio / L.cell;
  const x = snapPixel(s.x, drag.targets.x, within), y = snapPixel(s.y, drag.targets.y, within);
  if (x.at === null && y.at === null) return point;
  drag.snapped = { x: x.at, y: y.at };
  return { x: x.at === null ? point.x : x.pixel, y: y.at === null ? point.y : y.pixel };
}
// The transform the options bar's fields ask for, from `t`.
function typedOf(t) {
  const read = (id, low, high, was) => { const n = Number($(id).value); return $(id).value !== "" && Number.isFinite(n) ? clamp(Math.round(n), low, high) : was; };
  const out = Object.assign({}, t, {
    x: read("xfx", -doc.w * 4, doc.w * 4, t.x), y: read("xfy", -doc.h * 4, doc.h * 4, t.y),
    w: read("xfw", 1, 65536, t.w), h: read("xfh", 1, 65536, t.h),
  });
  const angle = Number($("xfangle").value);
  if ($("xfangle").value !== "" && Number.isFinite(angle)) out.angle = tenthOf(angle);
  return out;
}
// A value typed in the options bar starts a transform, or changes the one under way.
function typedTransform() {
  const c = beginCarry();
  if (!c) { showTransform(); return; }
  setCarry(c, typedOf(c.t), true);
  draw();
}
// Enter in one of the fields: a value that changes the transform is applied (the float
// stays, to be looked at); Enter again, with nothing new typed, commits it.
function fieldEnter() {
  const c = carrying();
  if (c && JSON.stringify(typedOf(c.t)) === JSON.stringify(c.t)) { commitCarry(); return; }
  typedTransform();
}

// ---- tilemap layers --------------------------------------------------------------------
// A tilemap layer holds tile numbers in a grid, not pixels. On one, the pencil places the
// chosen tile, the eraser (or the right button) places tile 0, which is empty, Alt or the
// picker takes a cell's tile and flips, and the pixel tools are off. A click or a drag is
// sent as one set_tiles when the pointer comes up: one Aseprite launch and one undo step,
// however many cells it crossed. The grid starts at the canvas's top left corner, which is
// where create_tilemap_layer puts it.
const TILE_TOOLS = ["pencil", "eraser", "picker", "hand"];
const TILE_REASON = "That tool draws pixels, and this layer holds tiles. On a tilemap layer the pencil places the chosen tile, the eraser clears a cell, and Alt picks a cell's tile.";
const NO_FLIPS = { x: false, y: false, d: false };
const tiles = { pick: 1, flips: NO_FLIPS, strip: null, stripKey: "" };
function tileLayer() {
  const layer = leaves(doc.layers).find((entry) => entry.address === doc.layer);
  return layer && layer.isTilemap ? layer : null;
}
// The brush's flips after a button. Aseprite swaps a cell's axes first (d) and then mirrors
// it (x, y), so mirroring what is shown toggles x or y alone, and a quarter turn clockwise
// of what is shown is x' = not y, y' = x, d' = not d. Four turns come back to the start,
// and the four turns with and without a mirror are the eight ways a tile can lie.
function flippedTile(f, how) {
  if (how === "x") return { x: !f.x, y: f.y, d: f.d };
  if (how === "y") return { x: f.x, y: !f.y, d: f.d };
  return { x: !f.y, y: f.x, d: !f.d };
}
// The brush as a layer can take it. Only a square tile can lie with its axes swapped (the
// turn is off for any other), so a swap kept from a square layer is dropped on another.
function brushFor(layer, f) { return layer.tileWidth === layer.tileHeight || !f.d ? f : { x: f.x, y: f.y, d: false }; }
// The grid cell under a canvas pixel, or null off the canvas.
function cellAt(point, layer, width, height) {
  if (point.x < 0 || point.y < 0 || point.x >= width || point.y >= height) return null;
  return { column: Math.floor(point.x / layer.tileWidth), row: Math.floor(point.y / layer.tileHeight) };
}
// What one stamp or erase sends: every cell it crossed, each with the same tile and flips.
function tileCells(cells, index, f) {
  return [...cells.values()].map((cell) => ({ column: cell.column, row: cell.row, index, flip_x: f.x, flip_y: f.y, flip_d: f.d }));
}
// What /api/tilemap said about one cell: its tile and flips, or null outside the map.
function tileOfCell(said) {
  if (!said || !said.inside || !Number.isInteger(said.index)) return null;
  return { index: said.index, flips: { x: Boolean(said.flip_x), y: Boolean(said.flip_y), d: Boolean(said.flip_d) } };
}
function tileWords(index, f) {
  if (index === 0) return "Tile 0, empty";
  const how = [f.x && "mirrored left to right", f.y && "mirrored top to bottom", f.d && "axes swapped"].filter(Boolean);
  return "Tile " + index + (how.length ? ", " + how.join(", ") : "");
}
// The tileset strip in Inspect: tiles in rows, each with its number under it, drawn about
// 32 px across.
function stripLayout(count, tw, th) {
  const scale = clamp(Math.floor(32 / Math.max(tw, th)), 1, 8), cw = tw * scale + 6, ch = th * scale + 18;
  const per = Math.max(1, Math.floor(272 / cw));
  return { scale, cw, ch, per, width: per * cw, height: Math.max(1, Math.ceil(count / per)) * ch };
}
function stripIndexAt(layout, x, y, count) {
  const column = Math.floor(x / layout.cw), row = Math.floor(y / layout.ch);
  if (column < 0 || row < 0 || column >= layout.per) return -1;
  const index = row * layout.per + column;
  return index < count ? index : -1;
}
// The strip is one Aseprite launch, so it is kept for as long as the stage's picture is,
// and the server keeps it until the file changes.
async function tileStrip(layer) {
  const key = doc.file + "|" + layer.address + "|" + doc.version;
  if (tiles.stripKey === key) return tiles.strip;
  const reply = await api("/api/tileset?" + new URLSearchParams({ file: doc.file, layer: layer.address }));
  if (!reply.ok) { toast((await reply.json().catch(() => ({}))).error || "The tiles could not be read.", true); return null; }
  const bitmap = await createImageBitmap(await reply.blob());
  if (key !== doc.file + "|" + layer.address + "|" + doc.version) return bitmap;
  if (tiles.strip && tiles.strip !== bitmap && typeof tiles.strip.close === "function") tiles.strip.close();
  tiles.strip = bitmap; tiles.stripKey = key;
  return bitmap;
}
async function showTiles() {
  const layer = tileLayer();
  $("tilebox").hidden = !layer;
  showTileMode(layer);
  if (!layer) return;
  if (tiles.pick >= layer.tileCount) tiles.pick = layer.tileCount > 1 ? 1 : 0;
  tiles.flips = brushFor(layer, tiles.flips);
  $("tilebrush").textContent = tileWords(tiles.pick, tiles.flips);
  $("tileturn").disabled = layer.tileWidth !== layer.tileHeight;
  $("tileturn").title = layer.tileWidth === layer.tileHeight ? "Turn the tile being placed a quarter clockwise" : "Only a square tile can be turned";
  const bitmap = await tileStrip(layer);
  const now = tileLayer();
  // A strip read for a picture that has moved on since is used once and let go.
  const spare = bitmap && bitmap !== tiles.strip && typeof bitmap.close === "function";
  if (!now || now.address !== layer.address) { if (spare) bitmap.close(); return; }      // another layer was chosen meanwhile
  const canvas = $("tilestrip"), at = stripLayout(layer.tileCount, layer.tileWidth, layer.tileHeight);
  canvas.width = at.width; canvas.height = at.height;
  const ctx = canvas.getContext("2d");
  ctx.imageSmoothingEnabled = false;
  ctx.font = "10px sans-serif";
  const tw = layer.tileWidth * at.scale, th = layer.tileHeight * at.scale;
  for (let i = 0; i < layer.tileCount; i++) {
    const x = (i % at.per) * at.cw + 3, y = Math.floor(i / at.per) * at.ch + 3;
    ctx.fillStyle = "#2b3058"; ctx.fillRect(x, y, tw, th);
    if (i === 0) {             // the empty tile, shown as a crossed box
      ctx.strokeStyle = "#a595ff66"; ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + tw, y + th); ctx.moveTo(x + tw, y); ctx.lineTo(x, y + th); ctx.stroke();
    } else if (bitmap) ctx.drawImage(bitmap, i * layer.tileWidth, 0, layer.tileWidth, layer.tileHeight, x, y, tw, th);
    if (i === tiles.pick) { ctx.strokeStyle = "#ffb454"; ctx.lineWidth = 2; ctx.strokeRect(x - 1, y - 1, tw + 2, th + 2); ctx.lineWidth = 1; }
    ctx.fillStyle = i === tiles.pick ? "#ffb454" : "#c8c3e8";
    ctx.fillText(String(i), x, y + th + 12);
  }
  if (spare) bitmap.close();
}
function pickStripTile(index) {
  const layer = tileLayer();
  if (!layer || index < 0 || index >= layer.tileCount) return;
  tiles.pick = index;
  showTiles();
}
// The pixel tools are switched off on a tilemap layer, each saying why.
// So is Shade on a sprite too large to read layer by layer that has more than one layer.
function showTileMode(layer) {
  const noShade = !layer && shadeOff();
  for (const button of document.querySelectorAll(".tool[data-tool]")) {
    if (button.dataset.title === undefined) button.dataset.title = button.title;
    const pixelTool = Boolean(layer) && !TILE_TOOLS.includes(button.dataset.tool), shade = noShade && button.dataset.tool === "shade";
    button.disabled = pixelTool || shade;
    button.title = pixelTool ? TILE_REASON : shade ? SHADE_REASON : button.dataset.title;
  }
  if (layer && !TILE_TOOLS.includes(pen.tool)) setTool("pencil");
  else if (noShade && pen.tool === "shade") setTool("pencil");
  else setTool(pen.tool);
}
// Paint a cell into the stage's picture as Aseprite will show it, so a drag is seen
// before it is saved. Without the strip the cell is left as it was until the frame is read.
function paintTile(ctx, layer, cell, index, f) {
  const tw = layer.tileWidth, th = layer.tileHeight, x = cell.column * tw, y = cell.row * th;
  if (index !== 0 && !tiles.strip) return;
  ctx.save();
  ctx.clearRect(x, y, tw, th);
  if (index !== 0) {
    // Canvas transforms apply last first: the swap, then the mirrors, as Aseprite does.
    ctx.translate(x + tw / 2, y + th / 2);
    ctx.scale(f.x ? -1 : 1, f.y ? -1 : 1);
    if (f.d) ctx.transform(0, 1, 1, 0, 0, 0);
    ctx.drawImage(tiles.strip, index * tw, 0, tw, th, -tw / 2, -th / 2, tw, th);
  }
  ctx.restore();
}
function addTileCell(point) {
  const t = drag.tiles, layer = t.layer, cell = cellAt(point, layer, doc.w, doc.h);
  if (!cell || t.cells.has(cell.column + "," + cell.row)) return;
  t.cells.set(cell.column + "," + cell.row, cell);
  paintTile(doc.buf.getContext("2d"), layer, cell, t.index, t.flips);
  markMini();
}
function tileDown(event, layer) {
  if (event.button !== 0 && event.button !== 2) return;
  const point = spot(event);
  // On a tile layer the stamp (the pencil) puts down the chosen tile and the eraser the
  // empty one; the right button stamps the empty one, as it draws with the second colour
  // on pixels. The picker picks with either button; every other tool does nothing here.
  if (pen.tool === "picker" || (event.button === 0 && event.altKey)) { pickTile(point, layer); return; }
  if (!["pencil", "eraser"].includes(pen.tool)) { toast(TILE_REASON); return; }
  if (!canEdit()) { if (app.busy) toast("Claude is drawing. Stop the turn or wait for it."); return; }
  const erase = event.button === 2 || pen.tool === "eraser";
  if (!erase && (tiles.pick < 1 || tiles.pick >= layer.tileCount)) { toast("Choose a tile under Tiles in Inspect first.", true); return; }
  drag.on = true; drag.pan = false; drag.from = point; drag.to = point;
  drag.tiles = { layer, index: erase ? 0 : tiles.pick, flips: erase ? NO_FLIPS : brushFor(layer, tiles.flips), cells: new Map(), target: targetNow() };
  addTileCell(point);
  draw();
}
// The one write a stamp makes, queued behind every other write.
function sendTiles(t) {
  if (!t.cells.size) { draw(); return; }
  const where = t.target, body = { file: where.file, frame: where.frame, layer: t.layer.address, layer_name: t.layer.name, cells: tileCells(t.cells, t.index, t.flips) };
  const job = writeJob({ file: where.file, frame: where.frame, layer: t.layer.address }, new Map());
  waiting += 1;
  showSaving();
  queued(async () => {
    const done = rereading.has(where.file) ? { ok: false, error: REREADING } : await call("/api/tiles", withStamp(body));
    waiting -= 1;
    settleWrite(job, done.ok);        // a tilemap layer: no pixel layer's pixels change
    noteStamp(where.file, done);
    if (done.stale) changedOutside(where.file, false);
    const had = tiles.stripKey === where.file + "|" + t.layer.address + "|" + doc.version;
    const current = done.ok && shownIsCurrent() && (where.file !== doc.file || where.frame === doc.frame);
    doc.version += 1; dropCache();
    if (current && doc.shown) doc.shown.version = doc.version;
    // Placing tiles changes none of them, so the strip shown is still the tileset.
    if (had) tiles.stripKey = where.file + "|" + t.layer.address + "|" + doc.version;
    if (!done.ok) { app.unsaved = true; toast("Those tiles were not placed. " + done.error, true); }
    else {
      $("undo").disabled = false; $("redo").disabled = true;
      const said = parsed(done.text);
      if (said && said.skipped) toast(said.skipped + (said.skipped === 1 ? " cell was" : " cells were") + " outside the tilemap and left as they were.", true);
    }
    showSaving();
    if (where.file !== doc.file) return;
    thumbAfterWrite(where);
    if (waiting === 0 && where.frame === doc.frame) { doc.thumbFor = thumbKey(doc.file, doc.frame, doc.version); await showFrame(doc.frame); }
  }, job);
}
async function pickTile(point, layer) {
  const cell = cellAt(point, layer, doc.w, doc.h);
  if (!cell) return;
  await saving;
  const got = await call("/api/tilemap?" + new URLSearchParams({ file: doc.file, layer: layer.address, frame: String(doc.frame), column: String(cell.column), row: String(cell.row) }));
  if (!got.ok) { toast(got.error, true); return; }
  const found = tileOfCell(got);
  if (!found) { toast("That cell is outside the tilemap."); return; }
  tiles.pick = found.index; tiles.flips = found.flips;
  toast("Picked " + tileWords(found.index, found.flips).toLowerCase());
  showTiles();
}
// A box selected on a pixel layer, the size of a tilemap layer's tiles, can become a tile.
function tileTargetFor(r) {
  if (!r || r.mask || !doc.layer || tileLayer()) return null;
  return leaves(doc.layers).find((layer) => layer.isTilemap && layer.tileWidth === r.w && layer.tileHeight === r.h) || null;
}
// The read and the new tile are one job in the write line, like a selection change, so the
// tile holds what the writes before it left. The server makes the tile's two calls one
// step for Undo.
async function makeTile() {
  const asked = sel.rect, into = tileTargetFor(asked);
  if (!into || !canEdit()) return;
  const target = targetNow();
  const made = await queued(async () => {
    const r = stillSelected(asked);
    if (!r || r.mask || r.w !== into.tileWidth || r.h !== into.tileHeight) return null;
    if (rereading.has(target.file)) return { ok: false, error: REREADING };
    const rows = await readSelected(target, r);
    const done = rows && await call("/api/tile/new", withStamp({ file: target.file, frame: target.frame, layer: into.address, layer_name: into.name, rows }));
    if (done) noteStamp(target.file, done);
    if (done && done.stale) stamps.delete(target.file);       // read again below
    return done;
  });
  if (!made) return;
  if (!made.ok) toast(made.error, true);
  else {
    const said = parsed(made.text);
    if (said && Number.isInteger(said.index)) { tiles.pick = said.index; toast("Made tile " + said.index + " on " + into.name); }
  }
  // The tile can be made and its pixels then fail, so the sprite and the undo state are
  // read again whatever the outcome.
  await refresh();
  await reopen(target.file);
}

const FREEHAND = ["pencil", "eraser", "shade"];
const SELECTING = ["select", "lasso"];        // the wand selects too, with a click and not a drag
const TOOL_NAMES = { pencil: "Pencil", eraser: "Eraser", fill: "Fill", gradient: "Gradient", line: "Line", rect: "Rectangle", ellipse: "Ellipse",
                     shade: "Shade (Shift for lighter)", select: "Select", lasso: "Lasso select", wand: "Magic wand",
                     picker: "Colour picker", hand: "Move the view" };
function setTool(tool) {
  if (tileLayer() && !TILE_TOOLS.includes(tool)) { toast(TILE_REASON); return; }
  if (tool === "shade" && shadeOff()) { toast(SHADE_REASON); return; }
  // A change of tool commits a transform; one that cannot be written is cancelled, and says so.
  if (tool !== pen.tool && carrying() && !commitCarry(true)) dropCarry("So the transform was cancelled.");
  pen.tool = tool;
  for (const button of document.querySelectorAll(".tool[data-tool]")) {
    button.classList.toggle("on", button.dataset.tool === tool);
    button.setAttribute("aria-pressed", String(button.dataset.tool === tool));
  }
  showFlyouts();
  showOptions();
  const extras = [pen.symmetry !== "off" && "mirrored", pen.solid && SHAPES.includes(tool) && tool !== "line" && "filled",
                  pen.dither && "dithered"].filter(Boolean);
  $("toolname").textContent = TOOL_NAMES[tool] + (extras.length ? ", " + extras.join(", ") : "");
  const tiled = tileLayer();
  if (tiled) $("toolname").textContent = { pencil: "Place tiles", eraser: "Clear tiles", picker: "Pick a cell's tile", hand: TOOL_NAMES.hand }[tool] + " on " + tiled.name;
  view.style.cursor = tool === "hand" ? "grab" : "crosshair";
  paintIcons();
  draw();                       // the brush's outline is the new tool's
}
// The shape tools and the selecting tools each take one place in the strip: the one used
// last, with the others in a flyout opened from the small corner button.
const FLYOUTS = { shapeset: ["line", "rect", "ellipse"], selectset: ["select", "lasso", "wand"] };
const flyLead = { shapeset: "rect", selectset: "select" };
function showFlyouts() {
  for (const [id, tools] of Object.entries(FLYOUTS)) {
    if (tools.includes(pen.tool)) flyLead[id] = pen.tool;
    for (const button of $(id).querySelectorAll(".tool[data-tool]")) button.classList.toggle("lead", button.dataset.tool === flyLead[id]);
  }
}
let flyOpen = null;                 // the flyout set that is open, or null
function openFlyout(id, open) {
  const set = $(id), toggle = $(id === "shapeset" ? "shapemore" : "selectmore");
  for (const other of Object.keys(FLYOUTS)) if (other !== id && open) openFlyout(other, false);
  if (open) flyOpen = id; else if (flyOpen === id) flyOpen = null;
  set.classList.toggle("open", open);
  toggle.setAttribute("aria-expanded", String(open));
  if (!open) return;
  // Placed beside the strip on the page, so the strip's own scrolling never cuts it off.
  const box = toggle.parentElement.getBoundingClientRect();
  set.style.left = Math.round(box.right + 6) + "px"; set.style.top = Math.round(box.top) + "px";
  const first = set.querySelector(".tool.on") || set.querySelector(".tool");
  if (first) first.focus();
}
for (const id of Object.keys(FLYOUTS)) {
  const toggle = $(id === "shapeset" ? "shapemore" : "selectmore");
  toggle.onclick = () => openFlyout(id, flyOpen !== id);
  $(id).addEventListener("click", (event) => { if (event.target.closest(".tool") && flyOpen === id) { openFlyout(id, false); toggle.focus(); } });
  $(id).addEventListener("keydown", (event) => { if (event.key === "Escape" && flyOpen === id) { event.preventDefault(); openFlyout(id, false); toggle.focus(); } });
  $(id).addEventListener("focusout", (event) => { if (flyOpen === id && !$(id).contains(event.relatedTarget) && event.relatedTarget !== toggle) openFlyout(id, false); });
}
// The options bar keeps one row at one height: the groups that do not fit, from the end,
// go into the More popover, in the same order, and come back when there is room.
function fitOptions() {
  if (pageGone()) return;                    // the page says why it cannot be used; no bar to fit
  const row = $("optrow"), pop = $("optpop");
  for (const group of [...pop.children]) row.append(group);
  for (let guard = 0; row.scrollWidth > row.clientWidth + 1 && guard < 32; guard++) {
    const groups = [...row.children], last = groups.map((g) => !g.hidden).lastIndexOf(true);
    if (last <= 0) break;
    pop.prepend(...groups.slice(last));
  }
  const spilled = [...pop.children].some((g) => !g.hidden);
  $("optmore").hidden = !spilled;
  if (!spilled) showOptionsPopover(false);
}
function showOptionsPopover(open) {
  const was = $("optpop").hidden === false;
  $("optpop").hidden = !open;
  $("optmore").setAttribute("aria-expanded", String(open));
  pressed("optmore", open);
  if (open && !was) {                // focus goes in on opening; Escape brings it back to More
    const first = $("optpop").querySelector("button:not([disabled]), input:not([disabled]), select:not([disabled])");
    if (first) first.focus();
  }
}
// Escape closes the innermost open thing first and does nothing else: an open flyout, then
// the options bar's More popover, then the View panel. Focus goes back to what opened it.
function closePopups() {
  if (flyOpen) {
    const id = flyOpen;
    openFlyout(id, false);
    $(id === "shapeset" ? "shapemore" : "selectmore").focus();
    return true;
  }
  if ($("optpop").hidden === false) { showOptionsPopover(false); $("optmore").focus(); return true; }
  if ($("viewpanel").hidden === false) { openViewPanel(false); return true; }
  return false;
}
// A press anywhere outside an open flyout or the More popover closes it.
document.addEventListener("pointerdown", (event) => {
  const inside = (node) => Boolean(node && event.target && node.contains(event.target));
  if (flyOpen && !inside($(flyOpen)) && !inside($(flyOpen === "shapeset" ? "shapemore" : "selectmore"))) openFlyout(flyOpen, false);
  if ($("optpop").hidden === false && !inside($("optpop")) && !inside($("optmore"))) showOptionsPopover(false);
}, true);
$("optmore").onclick = () => showOptionsPopover($("optpop").hidden);
$("optpop").addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); showOptionsPopover(false); $("optmore").focus(); } });
try { new ResizeObserver(() => fitOptions()).observe($("options")); } catch (problem) { /* no observer: the bar is fitted when a tool is chosen */ }
// The status bar: the selection's size, and the layer and frame being drawn on.
function showWhere() {
  const c = shownCarry(), r = c ? angleBox(c.t, c.t.angle) : sel.rect;
  setText("selsize", r ? "Sel " + r.w + " x " + r.h : "");
  setText("spot", doc.file ? (doc.layer ? doc.layerName : "No layer") + ", frame " + doc.frame + " of " + (doc.frames.length || 1) : "");
}
for (const id of ["xfx", "xfy", "xfw", "xfh", "xfangle"]) {
  $(id).onchange = () => typedTransform();
  $(id).addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); fieldEnter(); } });
}
$("xfapply").onclick = () => commitCarry();
$("xfcancel").onclick = () => dropCarry();
// The tool-options bar shows only what the active tool uses, each control as the pen has it.
const SYMMETRIES = ["off", "lr", "tb", "both"];
const DITHERS = [false, "checker", "25", "75"];
const BAYERS = [1, 2, 4, 8];
function showOptions() {
  for (const group of document.querySelectorAll("#options [data-tools]")) group.hidden = !group.dataset.tools.split(" ").includes(pen.tool);
  const toggles = [["solid", pen.solid], ["perfect", pen.perfect], ["picklayer", pen.pickLayer],
                   ["contiguous", pen.contiguous], ["eight", pen.eight], ["sampleall", pen.sampleAll]];
  for (const [id, on] of toggles) {
    $(id).classList.toggle("on", on);
    $(id).setAttribute("aria-pressed", String(on));
  }
  $("optname").textContent = TOOL_NAMES[pen.tool] || "";
  $("size").value = pen.size; $("brushshape").value = pen.shape; $("symmetry").value = pen.symmetry;
  $("dither").value = pen.dither || ""; $("tolerance").value = pen.tolerance; $("wandmode").value = pen.wandMode;
  $("bayer").value = String(pen.bayer); $("steps").value = pen.steps;
  showSymmetry();
  showTransform();
  fitOptions();
}
// The axis boxes say where the axes are, in sprite pixels (a half for a pixel's centre).
function showSymmetry() {
  const axes = symmetryAxes();
  for (const [id, key] of [["axisx", "x"], ["axisy", "y"]]) {
    const on = Boolean(axes) && axes[key] !== null;
    $(id).disabled = !on;
    $(id).value = on ? String(axes[key] / 2) : "";
  }
  draw();
}
function setSymmetry(mode) {
  pen.symmetry = SYMMETRIES.includes(mode) ? mode : "off";
  setTool(pen.tool);
  toast({ off: "Symmetry off", lr: "Mirrored left and right", tb: "Mirrored top and bottom", both: "Mirrored both ways" }[pen.symmetry]);
}
function centreAxes() {
  if (!doc.file) return;
  const v = viewOf();
  v.axisX = doc.w; v.axisY = doc.h;
  showSymmetry();
}
// The next of `list` after `now`, round to the first again.
function nextOf(list, now) { return list[(list.indexOf(now) + 1) % list.length]; }

// ---- animation -------------------------------------------------------------------------
function stopPlaying() {
  if (!doc.playing) return;
  clearTimeout(doc.playing);
  doc.playing = null;
  $("play").textContent = "Play";
  swatchesSoon();
  askLayerSoon();
  remember();
}
// The frames Play steps through, in order: every frame, or the chosen tag's frames in the
// tag's own direction. A tag's repeat count is not followed; Play loops until paused.
function playOrder() {
  const tag = chosenTag();
  if (!tag) return doc.frames.map((_, index) => index + 1);
  const first = clamp(tag.from, 1, doc.frames.length), last = clamp(tag.to, first, doc.frames.length);
  const run = [];
  for (let frame = first; frame <= last; frame++) run.push(frame);
  const back = [...run].reverse();
  // A ping-pong turns at each end without showing the end frame twice.
  if (tag.aniDir === "reverse") return back;
  if (tag.aniDir === "pingpong") return run.concat(back.slice(1, -1));
  if (tag.aniDir === "pingpong_reverse") return back.concat(run.slice(1, -1));
  return run;
}
async function play() {
  if (doc.playing) { stopPlaying(); return; }
  const floating = carrying();
  if (floating) {
    // An Enter still waiting for the pixels to be read is applying the transform already.
    toast(floating.whenRead === "commit" ? "The transform is being applied; play once it is written."
      : "Apply the transform (Enter) or cancel it (Escape) before playing.");
    return;
  }
  const order = playOrder();
  if (order.length < 2) return;
  // From the frame on the stage if it is part of what plays, otherwise from the start.
  let at = order.indexOf(doc.frame);
  $("play").textContent = "Pause";
  const tick = async () => {
    at = (at + 1) % order.length;
    const next = order[at];
    await showFrame(next);
    if (doc.playing) doc.playing = setTimeout(tick, Math.max(20, (doc.frames[next - 1] || { duration: 0.1 }).duration * 1000));
  };
  doc.playing = setTimeout(tick, at < 0 ? 0 : Math.max(20, doc.frames[doc.frame - 1].duration * 1000));
}

// ---- the conversation ------------------------------------------------------------------
const STARTERS = [
  "Draw a 32x32 health potion icon: a round glass flask, red liquid, cork stopper.",
  "Make a 16x16 gold coin and give it a 4 frame spin.",
  "Draw a 48x48 treasure chest, closed, lit from the top left.",
];
function nearBottom(log) { return log.scrollHeight - log.scrollTop - log.clientHeight < 80; }
function add(node, kind) {
  const log = $("log");
  const stick = nearBottom(log);
  const starters = $("starters");
  if (starters) starters.remove();
  node.dataset.kind = kind;
  log.append(node);
  if (stick) log.scrollTop = log.scrollHeight;
  return node;
}
function tail(kind) {
  const last = $("log").lastElementChild;
  return last && last.dataset.kind === kind ? last : null;
}
function brief(input) {
  if (!input || typeof input !== "object") return "";
  const parts = [];
  for (const [key, value] of Object.entries(input)) {
    if (typeof value === "string" && value.length <= 40) parts.push(key + "=" + value);
    else if (typeof value === "number" || typeof value === "boolean") parts.push(key + "=" + value);
    if (parts.length === 4) break;
  }
  return parts.join("  ");
}
// ---- Claude's replies: a small, safe part of Markdown -----------------------------------
// Bold, italic, inline code, fenced code blocks, ordered and unordered lists and
// paragraphs. The text is parsed into plain objects (`readMarkdown`), and those are built
// into nodes with textContent only (`markdownNodes`): nothing is ever parsed as HTML, no
// link is made clickable and no image is loaded. Anything not recognised (a heading, a
// link, a table, a marker left open) stays as the text it was.
const FENCE = /^ {0,3}```/;
const BULLET = /^\s*[-*+]\s+(.*)$/;
const NUMBERED = /^\s*(\d{1,9})[.)]\s+(.*)$/;
// While a reply is still arriving, only the blocks that are finished (up to the last blank
// line outside a code block) are read as Markdown; the rest shows as plain text until its
// block is done, so a marker that has half arrived is never drawn and then taken back.
function finishedPart(text) {
  let open = false, cut = 0, at = 0;
  for (const line of text.split("\n")) {
    const end = at + line.length + 1;
    if (FENCE.test(line)) open = !open;
    else if (!open && !line.trim() && end <= text.length) cut = end;
    at = end;
  }
  return cut;
}
function readMarkdown(text) {
  const lines = text.split("\n"), blocks = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    if (FENCE.test(line)) {                      // to the closing fence, or to the end
      const body = [];
      for (i += 1; i < lines.length && !FENCE.test(lines[i]); i += 1) body.push(lines[i]);
      i += 1;
      blocks.push({ t: "pre", text: body.join("\n") });
      continue;
    }
    const kind = BULLET.test(line) ? "ul" : NUMBERED.test(line) ? "ol" : null;
    if (kind) {
      const list = { t: kind, start: kind === "ol" ? Number(NUMBERED.exec(line)[1]) : 1, items: [] };
      let item = null;
      for (; i < lines.length && lines[i].trim(); i += 1) {
        const bullet = BULLET.exec(lines[i]), numbered = NUMBERED.exec(lines[i]);
        const next = kind === "ul" ? bullet : numbered;
        if (next) { item = [kind === "ul" ? next[1] : next[2]]; list.items.push(item); continue; }
        if (bullet || numbered || FENCE.test(lines[i])) break;     // a list of the other kind
        item.push(lines[i].trim());                                // the item goes on
      }
      list.items = list.items.map((parts) => readInline(parts.join("\n")));
      blocks.push(list);
      continue;
    }
    const para = [];
    for (; i < lines.length && lines[i].trim() && !FENCE.test(lines[i]) && !BULLET.test(lines[i]) && !NUMBERED.test(lines[i]); i += 1) para.push(lines[i]);
    blocks.push({ t: "p", c: readInline(para.join("\n")) });
  }
  return blocks;
}
// Code first (nothing inside it is read), then bold, then italic. A marker counts only
// when it closes with something other than space just inside it; `_` only at word edges,
// so snake_case names stay as they are.
//
// The rules are those of one regular expression, scanned left to right:
//   (`+)([^`\n](?:[\s\S]*?[^`])?)\1 | \*\*(?=\S)([\s\S]*?\S)\*\* | __(?=\S)([\s\S]*?\S)__(?!\w)
//   | \*(?=[^\s*])([\s\S]*?[^\s*])\* | (?<!\w)_(?=[^\s_])([\s\S]*?[^\s_])_(?!\w)
// but read in one pass rather than by that expression, which looks for a closer from every
// opener again and so took seconds on a reply of markers that never close. Here, for each
// kind of marker, the nearest closer at or after every position is worked out once, from
// the end backwards; an opener then finds its closer in one lookup. A closer depends only
// on the characters around it, never on its opener, so the nearest one is the one the
// expression's shortest match would reach.
const WORD = /[A-Za-z0-9_]/, SPACE = /\s/;
function nearestCloser(n, is) {        // next[i]: the first j >= i where is(j), else -1
  const next = new Int32Array(n + 2).fill(-1);
  for (let j = n - 1; j >= 0; j--) next[j] = is(j) ? j : next[j + 1];
  return next;
}
function readInline(text, depth = 0) {
  const n = text.length, out = [];
  if (!/[`*_]/.test(text)) return n ? [text] : [];
  const at = (i) => (i >= 0 && i < n ? text[i] : "");
  const space = new Uint8Array(n);
  for (let i = 0; i < n; i++) space[i] = SPACE.test(text[i]) ? 1 : 0;
  const shown = (i) => i >= 0 && i < n && !space[i];                 // \S
  const word = (i) => i >= 0 && i < n && WORD.test(text[i]);         // \w
  const bold = nearestCloser(n, (j) => text[j] === "*" && at(j + 1) === "*" && shown(j - 1));
  const under2 = nearestCloser(n, (j) => text[j] === "_" && at(j + 1) === "_" && shown(j - 1) && !word(j + 2));
  const star = nearestCloser(n, (j) => text[j] === "*" && shown(j - 1) && text[j - 1] !== "*");
  const under = nearestCloser(n, (j) => text[j] === "_" && shown(j - 1) && text[j - 1] !== "_" && !word(j + 1));
  // Inline code: an opener of k backticks closes at a later run of at least k, and the
  // content may not start with a newline. The expression prefers content of two or more
  // characters, so a run straight after one character closes it only when no later run
  // does. Worked out from the right: best[k] is the nearest run start to the right with
  // at least k backticks, and nearest[] keeps that for every opener before it is moved on.
  const runEnd = new Int32Array(n), nearest = new Int32Array(n).fill(-1);
  const codeClose = new Int32Array(n).fill(-1), best = [];
  for (let i = n - 1; i >= 0; i--) {
    if (text[i] !== "`") continue;
    let s = i;
    while (s > 0 && text[s - 1] === "`") s--;
    const length = i - s + 1, open = i + 1;
    for (let k = 1; k <= length; k++) {
      const p = i - k + 1, first = best[k] === undefined ? -1 : best[k];
      runEnd[p] = open;
      nearest[p] = first;
      let close = first;
      if (first === open + 1) {          // one character of content: only if nothing later
        const later = nearest[runEnd[first] - k];
        if (later >= 0) close = later;
      }
      codeClose[p] = close;
    }
    for (let k = 1; k <= length; k++) best[k] = s;
    i = s;
  }
  let from = 0, i = 0;
  const take = (end, part) => {
    if (i > from) out.push(text.slice(from, i));
    out.push(part);
    from = i = end;
  };
  while (i < n) {
    const c = text[i];
    if (c === "`") {
      const open = runEnd[i], k = open - i, close = codeClose[i];
      if (open < n && text[open] !== "\n" && close >= 0) {
        const inner = text.slice(open, close);
        take(close + k, { t: "code", text: inner.length > 2 && inner.startsWith(" ") && inner.endsWith(" ") ? inner.slice(1, -1) : inner });
        continue;
      }
    } else if (c === "*" || c === "_") {
      let end = -1, inner = null, kind = null;
      if (at(i + 1) === c && shown(i + 2)) {
        const j = (c === "*" ? bold : under2)[i + 3];
        if (j >= 0) { end = j + 2; inner = text.slice(i + 2, j); kind = "strong"; }
      }
      if (end < 0 && at(i + 1) !== c && shown(i + 1) && (c === "*" || !word(i - 1))) {
        const j = (c === "*" ? star : under)[i + 2];
        if (j >= 0) { end = j + 1; inner = text.slice(i + 1, j); kind = "em"; }
      }
      if (end >= 0) {
        take(end, depth > 3 ? text.slice(i, end) : { t: kind, c: readInline(inner, depth + 1) });
        continue;
      }
    }
    i += 1;
  }
  if (from < n) out.push(text.slice(from));
  return out;
}
function inlineNodes(parts) {
  return parts.map((part) => {
    if (typeof part === "string") return document.createTextNode(part);
    if (part.t === "code") return el("code", "", part.text);
    const node = el(part.t);
    node.append(...inlineNodes(part.c));
    return node;
  });
}
function markdownNodes(blocks) {
  return blocks.map((block) => {
    if (block.t === "pre") { const pre = el("pre"); pre.append(el("code", "", block.text)); return pre; }
    if (block.t === "p") { const p = el("p"); p.append(...inlineNodes(block.c)); return p; }
    const list = el(block.t);
    if (block.t === "ol" && block.start !== 1) list.start = block.start;
    for (const item of block.items) { const li = el("li"); li.append(...inlineNodes(item)); list.append(li); }
    return list;
  });
}
// A reply's node, drawn from its text so far. `node.raw` holds the text as it came; `live`
// while it is still arriving.
//
// A finished block never changes (it ends at a blank line outside a code block, where
// reading starts afresh), so while a reply arrives only what is new is read: the lines
// that completed since the last piece, once each, and the blocks they finished, once
// each. The rest is the tail, shown as it came, and each piece is appended to it. So a
// piece costs about its own length plus the blocks it finished, not the whole reply.
// When the reply is whole it is read once more from the start, which is how it is drawn
// on a reload too.
const replyReads = new WeakMap();     // node -> how far its text has been read
// Every reply drawn whole. A turn can end without `done` (stopped, refused, an error, the
// connection lost part way, or a turn that ended while the page was reconnecting), and
// a reply left as it was streamed keeps its last lines unformatted; so this runs on
// `done` and again whenever the page stops being busy. A reply already whole is skipped.
function finishReplies() {
  for (const node of $("log").querySelectorAll(".msg.reply")) showReply(node, false);
}
function showReply(node, live) {
  const text = node.raw;
  let read = replyReads.get(node);
  if (!live) {
    if (read && read.whole === text.length) return;          // already drawn whole
    node.replaceChildren(...markdownNodes(readMarkdown(text)));
    replyReads.set(node, { whole: text.length });
    return;
  }
  if (!read || read.whole !== undefined || read.shown > text.length) {
    read = { at: 0, open: false, cut: 0, shown: 0, tail: null };
    node.replaceChildren();
    replyReads.set(node, read);
  }
  let cut = read.cut;
  for (let end = text.indexOf("\n", read.at); end >= 0; end = text.indexOf("\n", read.at)) {
    const line = text.slice(read.at, end);             // a whole line, as finishedPart reads it
    if (FENCE.test(line)) read.open = !read.open;
    else if (!read.open && !line.trim()) cut = end + 1;
    read.at = end + 1;
  }
  if (cut > read.cut) {
    if (read.tail) read.tail.remove();
    node.append(...markdownNodes(readMarkdown(text.slice(read.cut, cut))));
    read.cut = cut;
    read.tail = null;
    read.shown = cut;
  }
  if (text.length > read.shown) {
    if (!read.tail) { read.tail = el("div", "arriving"); node.append(read.tail); }
    read.tail.append(text.slice(read.shown));
    read.shown = text.length;
  }
}
function render(event, live) {
  const log = $("log");
  const stick = nearBottom(log);
  if (live && app.busy) {
    if (event.type === "arriving") noteWorking(event.what, event.what === "tool" ? event.name || null : null, event.size);
    else if (event.type === "thinking" || event.type === "text") {
      const before = working.what === event.type ? working.size : 0;
      noteWorking(event.type, null, before + String(event.text || "").length);
    } else if (event.type === "tool_call") noteWorking("running", event.name || null);
    else if (event.type === "tool_result") noteWorking("waiting", null);
  }
  switch (event.type) {
    case "user": {
      const bubble = add(el("div", "msg user", event.text), "user");
      for (const image of event.images || []) {
        const img = el("img");
        img.src = "data:" + image.media_type + ";base64," + image.data;
        img.alt = "Reference image";
        bubble.append(img);
      }
      break;
    }
    case "review": {
      add(el("div", "msg note", event.text), "note");
      for (const image of event.images || []) {
        const img = el("img", "shot");
        img.src = "data:" + image.media_type + ";base64," + image.data;
        img.alt = "What Claude is reviewing";
        add(img, "shot");
      }
      break;
    }
    case "text": {
      const node = tail("text") || add(el("div", "msg reply"), "text");
      node.raw = (node.raw || "") + event.text;
      showReply(node, live);
      break;
    }
    case "thinking": {
      let node = tail("thinking");
      if (!node) {
        node = add(el("details", "step think"), "thinking");
        const summary = el("summary");
        summary.append(el("span", "dot"), el("span", "", "Thinking"));
        node.append(summary, el("pre"));
      }
      node.querySelector("pre").textContent += event.text;
      break;
    }
    case "tool_call": {
      const node = add(el("details", "step run"), "tool");
      const summary = el("summary");
      summary.append(el("span", "dot"), el("span", "what", event.name), el("span", "args", brief(event.input)));
      node.append(summary, el("pre", "", JSON.stringify(event.input, null, 1)));
      app.steps.set(event.id, node);
      break;
    }
    case "tool_result": {
      const node = app.steps.get(event.id);
      if (!node) break;
      node.classList.remove("run");
      node.classList.add(event.is_error ? "err" : "ok");
      if (event.is_error) node.open = true;
      const shown = event.text.length > 6000 ? event.text.slice(0, 6000) + "\n[shortened here; the model received all of it]" : event.text;
      if (shown) node.append(el("pre", "", shown));
      for (const image of event.images || []) {
        const img = el("img", "shot");
        img.src = "data:" + image.media_type + ";base64," + image.data;
        img.alt = "What Claude looked at";
        img.title = "What Claude looked at";
        add(img, "shot");
      }
      break;
    }
    case "files": if (live) follow(event); break;
    case "manual": add(el("div", "msg note", event.text), "note"); break;
    case "notice": add(el("div", event.urgent ? "msg error" : "msg note", event.text), "note"); break;
    case "error": add(el("div", "msg error", event.text), "error"); break;
    case "usage": showSpend(event); break;
    case "review_cost": add(el("div", "msg note", "Review pass " + event.number + " cost about $" + Number(event.cost || 0).toFixed(2) + (event.rough ? " or more" : "") + " (an estimate)."), "note"); showReviewCost(event.cost); break;
    case "done": finishReplies(); break;
  }
  if (stick) log.scrollTop = log.scrollHeight;
}
function showStarters() {
  const box = el("div");
  box.id = "starters";
  box.append(el("p", "", "Say what you want drawn, or start from one of these."));
  for (const text of STARTERS) {
    const button = el("button", "btn", text);
    button.type = "button";
    button.onclick = () => { $("input").value = text; $("input").focus(); };
    box.append(button);
  }
  $("log").append(box);
}
async function replay() {
  const data = await call("/api/transcript");
  $("log").replaceChildren();
  app.steps.clear();
  const events = data.events || [];
  if (!events.length) showStarters();
  for (const event of events) render(event, false);
  for (const node of $("log").querySelectorAll(".step.run")) node.classList.remove("run");
  $("log").scrollTop = $("log").scrollHeight;
}
// Why a message cannot be sent yet, or "" when it can. Without the editor nothing can be
// drawn or shown, and without a key the message could only fail once it had been sent;
// either way it is said before anything is spent. Both reasons are given when both hold.
function sendBlocked() {
  const state = app.state;
  if (!state) return "";
  const why = [];
  if (!state.aseprite.found) why.push("Aseprite was not found, so Claude cannot draw yet. Set ASEPRITE_PATH to the Aseprite program and start the studio again.");
  if (state.needs_key) {
    why.push(state.key.can_store ? "Add your Anthropic API key in the box above, then send."
      : "This computer has no keychain the studio can use. Set ANTHROPIC_API_KEY and start the studio again.");
  }
  return why.join(" ");
}
// The one place Send is enabled or disabled, so that ending a turn, or any other path
// that touches it, cannot let a message through what is still missing. The message box
// stays open for typing: what is written before the key is saved is still there after.
function showSendable() {
  const why = sendBlocked();
  $("send").disabled = Boolean(why);
  $("send").title = why;
  $("blocked").textContent = why;
  $("blocked").hidden = !why;
}
function setBusy(busy) {
  app.busy = busy;
  // Claude's turn changes files outside the write line: nothing read before or during it
  // is kept, and nothing is read until it is over.
  // A turn may change any file, so no stamp held before it is trusted after it.
  if (busy) { forgetLayer(); stamps.clear(); dropCarry("Claude started drawing, so the transform was cancelled."); }
  $("send").hidden = busy; $("stop").hidden = !busy;
  showSendable();
  $("input").disabled = busy; $("reset").disabled = busy;
  $("stage").classList.toggle("busy", busy);
  clearInterval(working.timer);
  working.timer = 0;
  if (busy) {
    Object.assign(working, { since: Date.now(), what: "", name: null, size: 0 });
    working.timer = setInterval(showWorking, 1000);
  } else finishReplies();
  showWorking();
  for (const id of ["undo", "redo", "addframe", "dupframe", "newsprite", "model", "effort", "attach", "review"]) $(id).disabled = busy || (id === "undo" && !(app.state && app.state.can_undo)) || (id === "redo" && !(app.state && app.state.can_redo));
  showFrameButtons();
}
// ---- the working line -------------------------------------------------------------------
// A long request can stream for minutes before a tool runs, so beside Stop the page says
// how long the turn has run, counted here each second, and what is arriving, from the
// events the turn already sends. Nothing is asked of the server for it.
const working = { since: 0, timer: 0, what: "", name: null, size: 0 };
function noteWorking(what, name, size) {
  if (what !== working.what || name !== working.name) Object.assign(working, { what, name, size: 0 });
  if (size != null) working.size = size;
  showWorking();
}
function workingWords() {
  const n = working.size, size = n >= 1000 ? (n / 1000).toFixed(1) + "k characters" : n + " characters";
  const tool = working.name || "a tool";
  switch (working.what) {
    case "thinking": return n ? "thinking, " + size + " so far" : "thinking";
    case "text": return "writing a reply";
    case "tool": return "writing a call to " + tool + (n ? ", " + size + " so far" : "");
    case "running": return "running " + tool;
    case "waiting": return "waiting for Claude";
    default: return "";
  }
}
function showWorking() {
  const line = $("working");
  if (!app.busy) { line.textContent = ""; return; }
  const seconds = Math.max(0, Math.floor((Date.now() - working.since) / 1000));
  const words = workingWords();
  line.textContent = "Working " + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0") + (words ? ", " + words : "");
}
// ---- following Claude while it draws ----------------------------------------------------
// Every tool call that writes sends a `files` event. Answering each with a full reload
// (the file list, the sprite's layers and palette, a render of every frame) costs several
// Aseprite launches, and they queue behind the per-file lock that Claude's next tool call
// needs, so a busy turn slowed itself down. So the stage is refreshed at most one at a
// time, with at most one more waiting behind it. A newer event folds into the waiting one
// rather than queueing a third: the latest file wins, and pixels-only stays pixels-only
// only while every event folded in was pixels-only on that same file. The stage still
// moves while the turn runs, about as often as a refresh takes, and when the turn ends
// `settle` hands back the file for one full refresh, so nothing skipped stays stale.
const following = { running: null, waiting: null, owed: new Set() };
function follow(event) {
  const file = event.filename || doc.file;
  if (!file) return;
  // A change to layers, frames or palette is owed a full refresh, and stays owed even if
  // a newer event for another file takes its place in the queue.
  if (!event.pixels_only) following.owed.add(file);
  const asked = { file, pixels: event.pixels_only ? new Set([event.frame || 1]) : null };
  const was = following.waiting;
  if (was && was.file === file && was.pixels && asked.pixels) for (const frame of was.pixels) asked.pixels.add(frame);
  else if (was && was.file === file) asked.pixels = null;
  following.waiting = asked;
  if (!following.running) following.running = catchUp();
}
async function catchUp() {
  while (following.waiting) {
    const next = following.waiting;
    following.waiting = null;
    try {
      // A file the list has not seen yet is one this turn made: list it so it can be opened.
      if (!app.files.some((entry) => entry.name === next.file)) await loadFiles();
      const full = following.owed.has(next.file);
      await openFile(next.file, true, { pixels: full ? null : next.pixels });
      if (full && doc.file === next.file) following.owed.delete(next.file);
      // The frame pictures under the stage are renders too, and count as part of this
      // refresh: the next one does not start until they are in.
      await doc.reel;
    } catch (problem) { /* the next refresh, or the final one, tries again */ }
  }
  following.running = null;
}
async function settle() {
  const left = following.waiting;
  following.waiting = null;
  if (following.running) await following.running;
  following.owed.clear();            // the full refresh that follows settles every debt
  return left ? left.file : doc.file;
}
function looksLikeKey(text) { return /sk-ant-[A-Za-z0-9_-]{16,}/.test(text); }
async function send(text) {
  if (looksLikeKey(text)) { render({ type: "error", text: "That looks like an API key, so it was not sent. Keys go in the key box, never in the conversation." }, true); return; }
  stopPlaying();
  await saving;
  setBusy(true);
  let reply;
  const on = doc.file ? { file: doc.file, frame: doc.frame, frames: doc.frames.length, layer: doc.layer, layer_name: doc.layerName } : null;
  if (on && sel.rect) {
    on.selection = [sel.rect.x, sel.rect.y, sel.rect.w, sel.rect.h];
    if (sel.rect.mask) on.freeform = true;
  }
  try { reply = await api("/api/chat", { text, view: on }); }
  catch (problem) { render({ type: "error", text: "The studio is not answering. Is it still running?" }, true); setBusy(false); return; }
  if (!reply.ok || !reply.body) {
    const problem = await reply.json().catch(() => ({}));
    render({ type: "error", text: problem.error || "The studio refused the message." }, true);
    setBusy(false);
    return;
  }
  const reader = reply.body.getReader(), decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        if (chunk.startsWith("data: ")) render(JSON.parse(chunk.slice(6)), true);
      }
    }
  } catch (problem) { render({ type: "error", text: "Lost the connection to the studio part way through the turn." }, true); }
  setBusy(false);
  const last = await settle();
  await refresh();
  await loadFiles();
  // In full, whatever the turn did: anything skipped while it ran is caught up here.
  if (last) await openFile(last, true);
  $("input").focus();
}

// ---- settings, spend, key --------------------------------------------------------------
// Beside the review switch: what the last pass cost, so the price of turning it up is in
// view where it is chosen. Empty until a pass has run.
function showReviewCost(cost) {
  const value = Number(cost);
  $("reviewcost").textContent = cost == null || !Number.isFinite(value) || value <= 0 ? "" : "last pass ~$" + value.toFixed(2);
}

function showSpend(usage) {
  if (!usage) return;
  const k = (n) => n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n);
  const cap = app.state ? app.state.spend_cap : null;
  const cost = usage.estimated_cost;
  $("tokens").textContent = usage.requests ? k(usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens) + " tokens in, " + k(usage.output_tokens) + " out" : "";
  $("spendtext").textContent = cost == null ? (usage.requests ? "Cost not known for this model" : "No spend yet")
    : "About $" + cost.toFixed(2) + (cap ? " of $" + cap.toFixed(2) : "");
  const share = cost != null && cap ? clamp(cost / cap, 0, 1) : 0;
  $("spendbar").style.width = Math.round(share * 100) + "%";
  $("spend").classList.toggle("near", share >= 0.75 && share < 1);
  $("spend").classList.toggle("over", share >= 1);
}
// `notes` maps a value to a few words shown after it in its label (a model's price).
function fillSelect(select, values, current, notes) {
  const label = (value) => notes && typeof notes[value] === "string" && notes[value] ? value + " (" + notes[value] + " price)" : value;
  select.replaceChildren(...values.map((value) => { const option = el("option", "", label(value)); option.value = value; return option; }));
  if (!values.includes(current)) { const option = el("option", "", current); option.value = current; select.append(option); }
  select.value = current;
}
// Whose step the Undo or Redo button would act on: a few words saved with the step, and
// whether it came from a conversation other than the one open.
function stepTitle(verb, next, state, otherwise) {
  if (!next) return otherwise;
  const own = state.conversation && state.conversation.id;
  const elsewhere = next.conversation && own && next.conversation !== own ? " (in another conversation)" : "";
  return verb + ": " + next.label + elsewhere;
}
// What the studio could not do as usual this run, said once at the top of the
// conversation: undo kept only until it closes, or an old conversation file left alone.
function showPageNote(state) {
  const said = [state.undo_note, state.conversation && state.conversation.note].filter(Boolean);
  $("pagenote").hidden = !said.length;
  $("pagenote").textContent = said.join(" ");
}
async function refresh() {
  const state = await call("/api/state");
  if (!state.ok) {
    // One failed answer must not end the wait for a key check that is still running.
    if (app.state && app.state.key.check === "checking") {
      clearTimeout(keyPoll.timer);
      keyPoll.timer = setTimeout(refresh, 2000);
    }
    return null;
  }
  app.state = state;
  fillSelect($("model"), state.models, state.model, state.model_prices);
  fillSelect($("effort"), state.efforts, state.effort);
  $("place").textContent = state.aseprite.found ? state.workspace : "Aseprite was not found";
  if (!state.aseprite.found && !doc.file) {
    $("hint").hidden = false;
    $("hint").firstElementChild.textContent = "Aseprite was not found, so the studio cannot draw or show anything yet. " + state.aseprite.error + " Set ASEPRITE_PATH to the Aseprite program and start the studio again.";
  }
  $("place").title = state.workspace;
  $("forget").hidden = state.key.source !== "keychain";
  showKeyState(state.key);
  $("keybox").hidden = !state.needs_key;
  $("savekey").disabled = !state.key.can_store;
  $("key").disabled = !state.key.can_store;
  $("keynote").textContent = state.key.can_store
    ? "Use a key made only for the studio, with a low monthly limit set in the Anthropic console. It is kept in this computer's keychain: other accounts and web pages cannot read it, but programs you run can. The studio never shows it again."
    : "This computer has no keychain the studio can use. Set ANTHROPIC_API_KEY before starting the studio instead.";
  $("undo").disabled = state.busy || !state.can_undo;
  $("redo").disabled = state.busy || !state.can_redo;
  $("undo").title = stepTitle("Undo", state.undo_next, state, "Take back the last change, yours or Claude's (Ctrl+Z)");
  $("redo").title = stepTitle("Redo", state.redo_next, state, "Put back the change you last undid (Ctrl+Shift+Z or Ctrl+Y)");
  showPageNote(state);
  $("review").value = String(state.review_passes);
  showReviewCost(state.last_review_cost);
  takeServerTimeout(state.aseprite_timeout);
  showChips(state.attached);
  showSpend(state.usage);
  showSendable();
  return state;
}
// Whether the key in use works, as far as the studio has been able to find out. A key the
// studio found rather than was given is checked in the background, so while the answer
// is on its way the state is asked for again now and then. Where the check could not be
// made (offline), nothing is held back: the first message is the real test.
const KEY_WORDS = {
  checking: ["Checking the key", ""],
  ok: ["Key checked", "good"],
  bad_key: ["Anthropic did not accept this key", "bad"],
  no_permission: ["This key may not use the Claude API", "bad"],
  needs_workspace: ["This key is not scoped to a workspace", "bad"],
  no_network: ["Key not checked: Anthropic could not be reached", ""],
  unknown: ["Key not checked: no clear answer from Anthropic", ""],
  no_credit: ["Key accepted, but its account has no credit", "bad"],
  malformed: ["The key in ANTHROPIC_API_KEY is not a usable key", "bad"],
};
const keyPoll = { timer: 0 };
function showKeyState(key) {
  const node = $("keystate"), words = key.source ? KEY_WORDS[key.check] : null;
  node.hidden = !words;
  if (!words) return;
  node.textContent = words[0];
  node.className = words[1];
  node.title = key.source === "environment" ? "The key comes from the environment the studio was started in." : "The key is kept in this computer's keychain.";
  clearTimeout(keyPoll.timer);
  if (key.check === "checking") keyPoll.timer = setTimeout(refresh, 2000);
}
async function setting(change) {
  const done = await queued(() => call("/api/settings", change), keeps());
  if (!done.ok) toast(done.error, true);
  await refresh();
}

// ---- reference images and style --------------------------------------------------------
function showChips(attached) {
  const box = $("chips");
  box.replaceChildren();
  box.hidden = !attached.length;
  for (const item of attached) {
    const chip = el("div", "chip");
    const drop = el("button", "", "x");
    drop.type = "button";
    drop.title = "Do not send this image";
    drop.onclick = async () => { const done = await call("/api/reference/remove", { path: item.path }); if (done.ok) showChips(done.attached); };
    chip.append(el("span", "", item.name), drop);
    chip.title = "Saved as " + item.path;
    box.append(chip);
  }
}
function attachFile(file) {
  if (!file || !file.type.startsWith("image/")) { toast("That is not an image.", true); return; }
  if (file.size > 8000000) { toast("A reference image can be up to 8 MB.", true); return; }
  const reader = new FileReader();
  reader.onload = async () => {
    const data = String(reader.result).split(",")[1] || "";
    const done = await call("/api/reference", { name: file.name || "pasted.png", data });
    if (!done.ok) { toast(done.error, true); return; }
    showChips(done.attached);
    toast("Reference attached. It goes with your next message.");
    loadFiles();
  };
  reader.readAsDataURL(file);
}
const PRESETS = {
  "Outlined, 16 colours": "At most 16 colours in the whole sprite. A 1 pixel outline in the darkest colour, never pure black. Light from the top left. One ramp of 3 to 4 steps per material, hue shifted: shadows cooler, highlights warmer.",
  "Soft, no outline": "No outline. Shapes are separated by value and colour alone. Light from the top left, soft shading in 4 to 5 steps per material, no dithering.",
  "Four greens": "Exactly four colours, all greens, from near black to pale: a handheld console look. No other hue anywhere. Forms are carried by value steps and dithering.",
  "Chunky and bright": "Bold, saturated colours with a 2 pixel dark outline on the outer edge and 1 pixel inside. Big readable shapes first, small details only where they help the silhouette.",
};

// ---- wiring ----------------------------------------------------------------------------
const keys = { space: false, shift: false };
// Escape closes a dialog without setting its result, which would leave the result of
// the time before: an OK from last time. Every opening starts from no result.
function show(dialog) { dialog.returnValue = ""; dialog.showModal(); }
// `step` is "any" for a number that need not be whole; otherwise a number must be.
function ask(title, label, value, numeric, step) {
  return new Promise((resolve) => {
    $("asktitle").textContent = title; $("asklabel").textContent = label;
    $("askvalue").type = numeric ? "number" : "text"; $("askvalue").value = value;
    if (step) $("askvalue").step = step; else $("askvalue").removeAttribute("step");
    $("askdlg").onclose = () => resolve($("askdlg").returnValue === "ok" ? $("askvalue").value.trim() : null);
    show($("askdlg"));
    $("askvalue").select();
  });
}
// `after` runs once the change is made, while its file is still on the stage, before the
// sprite is read again: it is where the address of the layer drawn on follows the change.
async function layerAction(change, done, target, after) {
  target = target || { file: doc.file, frame: doc.frame };
  if (!target.file) return;
  if (!await manual("/api/layer", Object.assign({ file: target.file, frame: target.frame }, change), done)) return;
  if (doc.file === target.file) {
    // The stack the page now expects, and the layer drawn on followed into it.
    if (doc.known) doc.known = expectChange(doc.known, change);
    if (after) after();
  }
  await reopen(target.file);
}
function typing(event) { return /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName) || document.querySelector("dialog[open]"); }
async function manual(path, body, done) {
  // Every route here but an export and a new sprite changes a file the page has read, and
  // a layer one names its layer by address: each carries the file's stamp, as a stroke
  // does, so a change made meanwhile by anyone else is refused (the server compares inside
  // its lock) rather than landing on whatever layer now sits at that address. Refused so,
  // or while the file is being read again, nothing is applied and the file is read again.
  const guarded = path !== "/api/export" && path !== "/api/sprite/new";
  // The answer's stamp is taken inside the line, before the next job can send one.
  const result = await queued(async () => {
    if (guarded && rereading.has(body.file)) return { ok: false, error: REREADING };
    const got = await call(path, guarded ? withStamp(body) : body); noteStamp(body.file, got); return got;
  }, path === "/api/export" ? keeps() : undefined);
  if (!result.ok) {
    toast(result.error, true);
    if (result.stale) changedOutside(body.file, false);
    return null;
  }
  if (done) toast(done);
  // A tool that did what it was asked can still have something to say about the result,
  // such as a palette entry that can no longer be drawn with.
  const said = parsed(result.text);
  if (said && Array.isArray(said.warnings) && said.warnings.length) toast(String(said.warnings[0]), true);
  await refresh();
  return result;
}
function parsed(text) { try { return JSON.parse(text); } catch (problem) { return null; } }
// Undo and redo are writes like any other, so they wait their turn behind the strokes
// still being saved: an undo that overtook a stroke would take back the wrong change.
// Not named `history`: a function declared at the top of a page script replaces the
// browser's own `history`, which signing in uses to take the ticket out of the address.
// A step whose file was changed outside the studio since (in Aseprite, say) is put back
// only once the person says so: the server says what would happen, and keeps what is
// there now so the opposite button brings it back.
async function stepBack(kind) {
  // With a transform under way, Undo and Redo cancel it and do nothing else: one press, one
  // thing, and the change before it is still there to undo with the next press.
  if (carrying()) { dropCarry("Transform cancelled"); return; }
  // An undo puts files back, so every stamp held is forgotten and those of the files it
  // put back taken from its answer, inside the line, before the next stroke is sent.
  const step = (body) => queued(async () => {
    const got = await call("/api/" + kind, body);
    if (got.ok || got.late) stamps.clear();
    if (got.ok) for (const [file, stamp] of Object.entries(got.stamps || {})) stamps.set(file, stamp);
    return got;
  });
  let moved = await step({});
  if (!moved.ok && moved.outside) {
    if (!window.confirm(moved.error + " Go ahead?")) return;
    moved = await step({ force: true });
  }
  if (!moved.ok) { toast(moved.error, true); return; }
  const count = moved.restored.length + moved.removed.length;
  toast(kind === "undo" ? (count ? "Undone" : "Nothing to undo") : (count ? "Redone" : "Nothing to redo"));
  const files = await loadFiles();
  if (doc.file && !files.some((file) => file.name === doc.file)) closeFile(kind === "undo" ? "That sprite was made by the change you undid." : "That sprite was taken away by the change you redid.");
  else if (doc.file) await openFile(doc.file, true);
  else if (kind === "redo" && moved.restored.length) {
    // A redo can bring back the sprite an undo took off the stage.
    const root = app.state ? app.state.workspace.replace(/\\/g, "/").replace(/\/$/, "") + "/" : "";
    const back = files.find((file) => moved.restored.some((path) => path.replace(/\\/g, "/") === root + file.name));
    if (back) await openFile(back.name);
  }
  await refresh();
}
const undo = () => stepBack("undo");
const redo = () => stepBack("redo");
$("composer").onsubmit = (event) => {
  event.preventDefault();
  const text = $("input").value.trim();
  if (!text || app.busy) return;
  // Enter in the message box submits without the button, so the button being disabled
  // is not enough. The text stays where it is, ready for when it can go.
  const why = sendBlocked();
  if (why) { toast(why, true); return; }
  $("input").value = "";
  send(text);
};
$("input").onkeydown = (event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("composer").requestSubmit(); } };
$("stop").onclick = () => api("/api/stop", {});
$("undo").onclick = undo;
$("redo").onclick = redo;
$("refresh").onclick = () => loadFiles();
$("find").oninput = showFiles;
$("reset").onclick = async () => { const done = await queued(() => call("/api/reset", {}), keeps()); if (done.ok) { await replay(); await refresh(); } else toast(done.error, true); };
// ---- conversations --------------------------------------------------------------------
// The list is built from the server's answer with textContent only: titles are the
// person's own words or the first line they sent. Every change waits its turn in the
// write line, and ids are only ever ones the server listed.
const money = (usage) => "about $" + (usage && usage.cost ? usage.cost : 0).toFixed(2) + (usage && usage.rough ? " or more" : "");
const sizeWords = (bytes) => bytes >= 1e6 ? (bytes / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round((bytes || 0) / 1e3)) + " KB";
function showConversations(listed) {
  const rows = $("chatlist");
  rows.replaceChildren();
  for (const chat of listed.conversations || []) {
    const row = el("div", chat.id === listed.active ? "chat on" : "chat");
    const when = chat.updated ? new Date(chat.updated * 1000).toLocaleString() : "";
    row.append(el("b", "", chat.title || "Untitled"),
      el("small", "", [when, money(chat.usage) + " (estimate)", sizeWords(chat.bytes)].filter(Boolean).join(", ")));
    const tools = el("span", "row");
    const opener = el("button", "btn quiet", chat.id === listed.active ? "Open now" : "Open");
    opener.type = "button";
    opener.disabled = chat.id === listed.active;
    opener.onclick = () => conversationAction("open", { id: chat.id });
    const renamer = el("button", "btn quiet", "Rename");
    renamer.type = "button";
    renamer.onclick = async () => {
      const id = chat.id;
      const title = await ask("Rename the conversation", "Title", chat.title || "");
      if (title) await conversationAction("rename", { id, title });
    };
    const deleter = el("button", "btn quiet", "Delete");
    deleter.type = "button";
    deleter.onclick = () => {
      if (window.confirm("Delete the conversation " + (chat.title || "Untitled") + "? It cannot be brought back. Your files stay as they are, and its spend stays in the total.")) conversationAction("delete", { id: chat.id });
    };
    tools.append(opener, renamer, deleter);
    row.append(tools);
    rows.append(row);
  }
  const retired = listed.retired && listed.retired.requests ? " Deleted conversations: " + money(listed.retired) + "." : "";
  $("chatnote").textContent = (listed.conversations || []).length + " of " + listed.most + " conversations kept in this workspace. Costs are estimates." + retired;
}
async function conversationAction(action, body) {
  const done = await queued(() => call("/api/conversation/" + action, body), keeps());
  if (!done.ok) { toast(done.error, true); return; }
  if (action === "open") {
    if (done.adopted) toast("This conversation was made with " + done.model + ", so the studio switched to it.");
    await replay();
    await refresh();
    $("chatsdlg").close();
    return;
  }
  if (action === "delete") { await replay(); await refresh(); }
  showConversations(done);
}
$("chats").onclick = async () => {
  const listed = await call("/api/conversations");
  if (!listed.ok) { toast(listed.error, true); return; }
  if (!listed.conversations) { toast("This studio keeps one conversation.", true); return; }
  showConversations(listed);
  show($("chatsdlg"));
};
for (const button of document.querySelectorAll(".tool[data-tool]")) button.onclick = () => setTool(button.dataset.tool);
$("solid").onclick = () => { pen.solid = !pen.solid; setTool(pen.tool); };
$("perfect").onclick = () => { pen.perfect = !pen.perfect; setTool(pen.tool); };
// The tool options. Every value is checked here, whatever the control let through.
const wholeIn = (value, low, high, fallback) => { const n = Math.round(Number(value)); return Number.isFinite(n) ? clamp(n, low, high) : fallback; };
$("brushshape").onchange = (event) => { pen.shape = event.target.value === "round" ? "round" : "square"; setTool(pen.tool); };
$("symmetry").onchange = (event) => setSymmetry(event.target.value);
for (const [id, key, size] of [["axisx", "axisX", "w"], ["axisy", "axisY", "h"]]) {
  $(id).onchange = (event) => {
    const v = Number(event.target.value);
    if (doc.file && event.target.value !== "" && Number.isFinite(v)) viewOf()[key] = axisAt(v, doc[size]);
    showSymmetry();
  };
}
$("axiscentre").onclick = centreAxes;
$("dither").onchange = (event) => { pen.dither = DITHERS.includes(event.target.value) ? event.target.value : false; setTool(pen.tool); };
$("contiguous").onclick = () => { pen.contiguous = !pen.contiguous; showOptions(); };
$("eight").onclick = () => { pen.eight = !pen.eight; showOptions(); };
$("sampleall").onclick = () => { pen.sampleAll = !pen.sampleAll; showOptions(); };
$("tolerance").onchange = (event) => { pen.tolerance = wholeIn(event.target.value, 0, 255, 0); showOptions(); };
$("wandmode").onchange = (event) => { pen.wandMode = ["add", "subtract", "intersect"].includes(event.target.value) ? event.target.value : "replace"; showOptions(); };
$("bayer").onchange = (event) => { pen.bayer = BAYERS.includes(Number(event.target.value)) ? Number(event.target.value) : 4; showOptions(); };
$("steps").max = String(STEPS_MAX);
$("steps").onchange = (event) => { pen.steps = wholeIn(event.target.value, 2, STEPS_MAX, 2); showOptions(); };
$("secondpick").oninput = (event) => setSecond(event.target.value);
$("swapcolours").onclick = swapColours;
// ---- the View panel ------------------------------------------------------------------------
// Every view aid's settings in one place, each control kept in step with what the view
// does (`showViewPanel`), whichever way it was changed: a key, a button or the panel.
function pressed(id, on) { $(id).classList.toggle("on", on); $(id).setAttribute("aria-pressed", String(on)); }
function showViewPanel() {
  const v = viewOf(), g = v.grid;
  pressed("grid", cam.grid); pressed("onion", cam.onion); pressed("snap", cam.snap);
  $("gridon").checked = g.on; $("gridw").value = g.w; $("gridh").value = g.h; $("gridx").value = g.x; $("gridy").value = g.y;
  $("gridcolour").value = g.colour; $("gridalpha").value = String(Math.round(g.opacity * 100)); $("pixelfrom").value = String(v.pixelFrom);
  $("tiled").value = cam.tiled; $("rulers").checked = cam.rulers;
  $("onionon").checked = cam.onion; $("onionbefore").value = String(cam.before); $("onionafter").value = String(cam.after);
  $("onionalpha").value = String(Math.round(cam.onionAlpha * 100)); $("oniontint").checked = cam.tint; $("oniontag").checked = cam.onionTag;
  $("minion").checked = cam.mini; $("mini2x").checked = cam.miniScale === 2; $("mini").hidden = !cam.mini;
  showReference();
  showSymmetry();
}
function showReference() {
  const has = Boolean(ref.bitmap);
  $("refname").textContent = has ? ref.name : "None loaded";
  $("refshown").checked = ref.shown; $("reflock").checked = ref.locked; $("refabove").checked = ref.above;
  $("refx").value = ref.x; $("refy").value = ref.y; $("refscale").value = ref.scale; $("refalpha").value = String(Math.round(ref.opacity * 100));
  for (const id of ["refshown", "reflock", "refabove", "refx", "refy", "refscale", "refalpha", "refdrop"]) $(id).disabled = !has;
  draw();
}
function openViewPanel(want) {
  const panel = $("viewpanel"), now = want === undefined ? panel.hidden : want;
  panel.hidden = !now;
  $("viewbtn").setAttribute("aria-expanded", String(now));
  pressed("viewbtn", now);
  if (now) { showViewPanel(); $("viewclose").focus(); } else $("viewbtn").focus();
}
$("viewbtn").onclick = () => openViewPanel();
$("viewclose").onclick = () => openViewPanel(false);
$("viewpanel").addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); openViewPanel(false); } });
// Changing a sprite's own settings needs a sprite on the stage; without one they wait.
function gridSetting(change) { if (doc.file) change(viewOf().grid); showViewPanel(); }
$("gridon").onchange = (event) => gridSetting((g) => { g.on = event.target.checked; });
for (const [id, key, low] of [["gridw", "w", 1], ["gridh", "h", 1], ["gridx", "x", -1024], ["gridy", "y", -1024]]) {
  $(id).onchange = (event) => gridSetting((g) => { g[key] = wholeIn(event.target.value, low, 1024, g[key]); });
}
$("gridcolour").oninput = (event) => gridSetting((g) => { if (/^#[0-9a-fA-F]{6}$/.test(event.target.value)) g.colour = event.target.value; });
$("gridalpha").oninput = (event) => gridSetting((g) => { g.opacity = wholeIn(event.target.value, 5, 100, 45) / 100; });
$("pixelfrom").onchange = (event) => { if (doc.file) viewOf().pixelFrom = ZOOMS.includes(Number(event.target.value)) ? Number(event.target.value) : 6; showViewPanel(); };
function setTiled(mode) {
  cam.tiled = ["both", "x", "y"].includes(mode) ? mode : "off";
  showViewPanel();
}
$("tiled").onchange = (event) => setTiled(event.target.value);
function setRulers(on) { cam.rulers = on; showViewPanel(); }
// Snapping, for every drag that snaps: a selection moved or scaled, a guide, the axis, a
// shape's ends. Ctrl held turns it the other way for as long as it is held.
function setSnap(on) { cam.snap = on; pressed("snap", on); toast(on ? "Snapping on" : "Snapping off"); }
$("snap").onclick = () => setSnap(!cam.snap);
$("rulers").onchange = (event) => setRulers(event.target.checked);
function addGuide(axis, value) {
  if (!doc.file || value === "" || !Number.isFinite(Number(value))) return;
  const list = viewOf().guides[axis], at = guideAt(Number(value), axis === "x" ? doc.w : doc.h);
  if (!list.includes(at)) list.push(at);
  draw();
}
$("addguidex").onclick = () => addGuide("x", $("guidex").value);
$("addguidey").onclick = () => addGuide("y", $("guidey").value);
$("clearguides").onclick = () => { if (doc.file) viewOf().guides = { x: [], y: [] }; draw(); };
// Onion skin: every change reads the frames around this one again, as the file has them.
function onionSetting(change) { change(); showViewPanel(); if (doc.file) showFrame(doc.frame); }
$("onionon").onchange = (event) => onionSetting(() => { cam.onion = event.target.checked; });
$("onionbefore").onchange = (event) => onionSetting(() => { cam.before = wholeIn(event.target.value, 0, 3, 1); });
$("onionafter").onchange = (event) => onionSetting(() => { cam.after = wholeIn(event.target.value, 0, 3, 0); });
$("onionalpha").onchange = (event) => onionSetting(() => { cam.onionAlpha = wholeIn(event.target.value, 5, 100, 30) / 100; });
$("oniontint").onchange = (event) => onionSetting(() => { cam.tint = event.target.checked; });
$("oniontag").onchange = (event) => onionSetting(() => { cam.onionTag = event.target.checked; });
function setMini(on) {
  cam.mini = on;
  if (!on && mini.timer) stopMini();
  showViewPanel();
}
$("minion").onchange = (event) => setMini(event.target.checked);
$("mini2x").onchange = (event) => { cam.miniScale = event.target.checked ? 2 : 1; showViewPanel(); };
$("miniplay").onclick = playMini;
// The reference image is read from the disk by the browser and kept in this page. It is
// checked here before it is decoded: a picture of a common kind, at most 8 MB, and at most
// 4096 pixels a side as its own header says, so a small file claiming a huge picture is
// never decoded. The decoded picture is checked again, and let go if it is larger.
async function loadReference(file) {
  const why = referenceProblem(file);
  if (why) { toast(why, true); return; }
  let size = null;
  try { size = imageSize(new Uint8Array(await file.arrayBuffer())); } catch (problem) { size = null; }
  if (!size) { toast("That picture could not be read.", true); return; }
  if (!(size.w > 0 && size.h > 0 && size.w <= REFERENCE_SIDE && size.h <= REFERENCE_SIDE)) {
    toast("A reference picture can be up to 4096 pixels a side.", true);
    return;
  }
  let bitmap = null;
  try { bitmap = await createImageBitmap(file); } catch (problem) { toast("That picture could not be read.", true); return; }
  if (!(bitmap.width > 0 && bitmap.height > 0 && bitmap.width <= REFERENCE_SIDE && bitmap.height <= REFERENCE_SIDE)) {
    if (typeof bitmap.close === "function") bitmap.close();
    toast("A reference picture can be up to 4096 pixels a side.", true);
    return;
  }
  if (ref.bitmap && typeof ref.bitmap.close === "function") ref.bitmap.close();
  // Fitted to the sprite to begin with, at its top left corner.
  const fitTo = doc.file ? Math.min(doc.w / bitmap.width, doc.h / bitmap.height) : 1;
  Object.assign(ref, { bitmap, name: String(file.name || "picture").slice(0, 200), x: 0, y: 0, shown: true,
                       scale: Math.max(0.05, Math.round(fitTo * 100) / 100) });
  showViewPanel();
}
$("refload").onclick = () => $("reffile").click();
$("reffile").onchange = (event) => {
  const input = event.target, file = input.files && input.files[0];
  input.value = "";                    // the same file can be chosen again
  if (file) loadReference(file);
};
function referenceSetting(change) { if (ref.bitmap) change(); showReference(); }
$("refshown").onchange = (event) => referenceSetting(() => { ref.shown = event.target.checked; });
$("reflock").onchange = (event) => referenceSetting(() => { ref.locked = event.target.checked; });
$("refabove").onchange = (event) => referenceSetting(() => { ref.above = event.target.checked; });
$("refx").onchange = (event) => referenceSetting(() => { ref.x = wholeIn(event.target.value, -16384, 16384, ref.x); });
$("refy").onchange = (event) => referenceSetting(() => { ref.y = wholeIn(event.target.value, -16384, 16384, ref.y); });
$("refscale").onchange = (event) => referenceSetting(() => {
  const s = Number(event.target.value);
  if (Number.isFinite(s)) ref.scale = clamp(s, 0.05, 64);
});
$("refalpha").oninput = (event) => referenceSetting(() => { ref.opacity = wholeIn(event.target.value, 5, 100, 50) / 100; });
$("refdrop").onclick = () => {
  if (ref.bitmap && typeof ref.bitmap.close === "function") ref.bitmap.close();
  Object.assign(ref, { bitmap: null, name: "" });
  showReference();
};
$("picklayer").onclick = () => {
  pen.pickLayer = !pen.pickLayer;
  setTool(pen.tool);
  if (pen.pickLayer) askLayer();
  toast(pen.pickLayer ? "The picker takes colours from the layer being drawn on" : "The picker takes colours as the sprite shows them");
};
$("retry").onclick = () => { if (doc.file) showFrame(doc.frame); };
$("addlayer").onclick = async () => {
  if (!doc.file) return;
  const target = { file: doc.file, frame: doc.frame };
  const name = await ask("Add a layer", "Layer name", "Layer " + (doc.layers.length + 1));
  if (name) await layerAction({ action: "add", name }, "Layer added", target);
};
function drawnOn() { return { layer: doc.layer, layer_name: doc.layerName }; }
// The copy lands directly above the layer, in the same group, and is drawn on next, as in
// Aseprite; the layers above it move up one. Its name is whatever Aseprite gave it.
$("duplayer").onclick = () => {
  if (!doc.layer) return;
  const was = doc.layer, parent = parentOf(was), at = indexOf(was);
  layerAction(Object.assign({ action: "duplicate" }, drawnOn()), "Layer duplicated", undefined, () => {
    if (doc.layer === was) { doc.layer = (parent ? parent + "/" : "#") + (at + 1); doc.layerName = null; }
  });
};
$("renlayer").onclick = async () => {
  if (!doc.file || !doc.layer) return;
  const target = { file: doc.file }, was = doc.layer, called = doc.layerName;
  const name = await ask("Rename the layer", "New name", called);
  if (!name || name === called) return;
  if (!await manual("/api/layer", { file: target.file, action: "rename", layer: was, layer_name: called, name })) return;
  if (doc.file === target.file) {
    if (doc.known) doc.known = expectChange(doc.known, { action: "rename", layer: was, name });
    if (doc.layer === was) doc.layerName = name;
  }
  await reopen(target.file);
};
$("clearlayer").onclick = () => doc.layer && layerAction(Object.assign({ action: "clear" }, drawnOn()), "Layer cleared on this frame");
$("dellayer").onclick = () => {
  if (!doc.layer || !window.confirm("Delete the layer " + doc.layerName + "? Undo brings it back.")) return;
  const was = doc.layer;
  layerAction(Object.assign({ action: "remove" }, drawnOn()), "Layer deleted", undefined,
              () => {
                if (doc.layer === was) { doc.layer = null; doc.layerLost = true; }
                else doc.layer = restack(doc.layer, parentOf(was), indexOf(was), null);
              });
};
$("timeframe").onclick = async () => {
  if (!doc.file) return;
  const target = { file: doc.file, frame: doc.frame };
  const ms = await ask("Frame timing", "How long frame " + target.frame + " is shown, in milliseconds", Math.round(doc.frames[target.frame - 1].duration * 1000), true);
  if (ms && await manual("/api/frame", { file: target.file, action: "duration", frame: target.frame, value: Number(ms) }, "Timing set")) await reopen(target.file);
};
$("delframe").onclick = async () => {
  if (!doc.file || doc.frames.length < 2) { toast("A sprite keeps at least one frame."); return; }
  const target = { file: doc.file, frame: doc.frame };
  if (!await manual("/api/frame", { file: target.file, action: "remove", frame: target.frame }, "Frame deleted")) return;
  if (doc.file === target.file) doc.frame = Math.max(1, target.frame - 1);
  await reopen(target.file);
};
// One place earlier or later. The frame goes on being the one on the stage, at its new
// number, and the tags it passed are named: they keep their numbers, not their drawings.
async function moveFrame(step) {
  if (!doc.file) return;
  const target = { file: doc.file, frame: doc.frame, to: doc.frame + step };
  if (target.to < 1 || target.to > doc.frames.length) return;
  stopPlaying();
  const done = await manual("/api/frame", { file: target.file, action: "move", frame: target.frame, to: target.to }, step < 0 ? "Frame moved earlier" : "Frame moved later");
  if (!done) return;
  const said = parsed(done.text);
  const touched = said && Array.isArray(said.tags_affected) ? said.tags_affected : [];
  if (touched.length) toast("Tags keep their frame numbers, so " + touched.join(", ") + (touched.length === 1 ? " now covers" : " now cover") + " different drawings.");
  if (doc.file === target.file && doc.frame === target.frame) doc.frame = target.to;
  await reopen(target.file);
}
$("frameearlier").onclick = () => moveFrame(-1);
$("framelater").onclick = () => moveFrame(1);
// What an open dialog will act on, fixed when it opened: by the time it closes, the
// stage may be showing another sprite, frame or layer.
const pending = { swap: null, entry: null, tag: null, canvas: null, scale: null };
$("swap").onclick = () => {
  if (!doc.file) return;
  pending.swap = targetNow();
  $("swapfrom").value = pen.ink; $("swapto").value = pen.second;
  show($("swapdlg"));
};
$("swapdlg").onclose = async () => {
  const target = pending.swap;
  pending.swap = null;
  if ($("swapdlg").returnValue !== "ok" || !target) return;
  const change = { file: target.file, frame: target.frame, layer: target.layer, action: "replace", from: $("swapfrom").value, to: $("swapto").value };
  if (await manual("/api/colour", change, "Colour replaced")) await reopen(target.file);
};

// ---- the palette -----------------------------------------------------------------------
// The sprite's own palette, entry by entry. One entry is chosen at a time and the buttons
// under the grid act on it; choosing one also makes it the drawing colour. The grid is a
// single stop for Tab and the arrow keys move inside it, so a full palette is not 256
// stops on the way to the next control.
const PALETTE_COLUMNS = 16;
function opaque(colour) { return colour.length === 9 && colour.endsWith("ff") ? colour.slice(0, 7) : colour; }
function colourWords(colour) {
  const shown = opaque(colour);
  if (shown.length !== 9) return shown;
  const alpha = parseInt(shown.slice(7), 16);
  return shown.slice(0, 7) + (alpha === 0 ? ", fully transparent" : ", " + Math.round(alpha / 2.55) + "% opaque");
}
function showPalette() {
  const box = $("palette");
  if (doc.entry >= doc.palette.length) doc.entry = -1;
  keepFocus(box, () => {
    box.replaceChildren();
    doc.palette.forEach((colour, index) => {
      const node = control("sw pal", undefined, String(index), "Entry " + index + ", " + colourWords(colour));
      node.title = "Entry " + index + ": " + colourWords(colour);
      const fill = el("i");
      fill.style.backgroundColor = colour;
      node.append(fill);
      node.onclick = () => chooseEntry(index);
      box.append(node);
    });
  });
  const indexed = doc.mode === "indexed";
  $("palmode").textContent = indexed
    ? "This sprite is indexed: each pixel is a palette entry, so changing an entry recolours everything drawn with it. Sorting keeps the art looking the same."
    : "Changing an entry changes the palette only; pixels already drawn keep their colour. Replace a colour changes pixels.";
  $("palreduce").disabled = indexed;
  $("palreduce").title = indexed
    ? "Not for an indexed sprite: its pixels are palette positions, so a new palette would change what they show."
    : "Replace the palette with at most a number of colours chosen from the art. The pixels are not changed.";
  markEntry();
}
function markEntry() {
  const nodes = $("palette").children, roving = doc.entry >= 0 ? doc.entry : 0;
  for (let index = 0; index < nodes.length; index++) {
    nodes[index].classList.toggle("picked", index === doc.entry);
    nodes[index].setAttribute("aria-pressed", String(index === doc.entry));
    nodes[index].tabIndex = index === roving ? 0 : -1;
  }
  const chosen = doc.palette[doc.entry];
  $("palpicked").textContent = chosen ? "Entry " + doc.entry + ": " + colourWords(chosen)
    : doc.palette.length ? "Choose an entry to change or remove it." : "The palette is empty.";
  $("palset").disabled = !chosen;
  const indexed = doc.mode === "indexed";
  $("paldel").disabled = !chosen || indexed || doc.palette.length < 2;
  $("paldel").title = indexed
    ? "Not for an indexed sprite: every entry after this one would shift, and the art drawn with them would change colour."
    : "Take the chosen entry out of the palette";
}
function chooseEntry(index) {
  doc.entry = index;
  const colour = doc.palette[index];
  // A see-through entry can be chosen to change it, but it is nothing to draw with.
  if (colour && !(colour.length === 9 && colour.endsWith("00"))) {
    setInk(colour);
    if (pen.tool === "eraser" || pen.tool === "picker") setTool("pencil");
  }
  markEntry();
}
$("palette").addEventListener("keydown", (event) => {
  const at = Number(event.target.dataset.key);
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  if (!event.target.classList.contains("pal") || Number.isNaN(at)) return;
  const moves = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -PALETTE_COLUMNS, ArrowDown: PALETTE_COLUMNS,
                  Home: -at, End: doc.palette.length - 1 - at };
  if (!Object.prototype.hasOwnProperty.call(moves, event.key)) return;
  event.preventDefault();
  const nodes = $("palette").children, next = clamp(at + moves[event.key], 0, nodes.length - 1);
  for (let index = 0; index < nodes.length; index++) nodes[index].tabIndex = index === next ? 0 : -1;
  nodes[next].focus();
});
async function paletteAction(target, change, done) {
  const result = await manual("/api/palette", Object.assign({ file: target.file }, change), done);
  if (result && change.action !== "set" && doc.file === target.file) doc.entry = target.entry === undefined ? -1 : target.entry;
  if (result) await reopen(target.file);
  return result;
}
$("keepink").onclick = () => {
  if (!doc.file) return;
  // The new entry goes on the end, and is the one chosen afterwards.
  paletteAction({ file: doc.file, entry: doc.palette.length }, { action: "add", color: pen.ink }, "Added to the palette");
};
$("palset").onclick = () => {
  const colour = doc.palette[doc.entry];
  if (!doc.file || !colour) return;
  pending.entry = { file: doc.file, index: doc.entry, was: colour };
  $("entrytitle").textContent = "Palette entry " + doc.entry;
  const notes = [doc.mode === "indexed"
    ? "This sprite is indexed, so every pixel drawn with this entry turns the new colour, on every frame and layer."
    : "This changes the palette only. Pixels already drawn in this colour keep it; Replace a colour changes those."];
  if (opaque(colour).length === 9) notes.push("The entry is see-through now; the new colour will be solid.");
  notes.push("Undo puts it back.");
  $("entrynote").textContent = notes.join(" ");
  $("entrycolour").value = colour.slice(0, 7);
  show($("entrydlg"));
};
$("entrydlg").onclose = () => {
  const target = pending.entry;
  pending.entry = null;
  if ($("entrydlg").returnValue !== "ok" || !target) return;
  const colour = $("entrycolour").value;
  if (colour === opaque(target.was)) return;          // nothing to change
  paletteAction(target, { action: "set", index: target.index, color: colour }, "Palette entry changed");
};
$("paldel").onclick = () => {
  const colour = doc.palette[doc.entry];
  if (!doc.file || !colour) return;
  const target = { file: doc.file, index: doc.entry };
  if (!window.confirm("Remove palette entry " + target.index + " (" + colourWords(colour) + ")? Undo brings it back.")) return;
  // The colour goes too, so the server can tell whether the entry is still the one shown.
  paletteAction(target, { action: "remove", index: target.index, color: colour }, "Palette entry removed");
};
$("palsort").onclick = () => {
  if (!doc.file) return;
  paletteAction({ file: doc.file }, { action: "sort", by: $("palorder").value }, "Palette sorted");
};
$("palreduce").onclick = async () => {
  if (!doc.file) return;
  const target = { file: doc.file };
  const most = await ask("Rebuild the palette from the art", "The most colours to keep, from 2 to 256. The palette is replaced; the pixels are not changed.", clamp(doc.used.length || 16, 2, 256), true);
  if (most === null) return;
  paletteAction(target, { action: "reduce", value: Number(most) }, "Palette rebuilt from the art");
};

// ---- tags ------------------------------------------------------------------------------
// A tag names a range of frames. Choosing one makes Play play only its frames, in its own
// direction; choosing it again, or All frames, goes back to the whole animation.
const DIRECTION_WORDS = { forward: "forward", reverse: "reverse", pingpong: "ping-pong", pingpong_reverse: "ping-pong from the end" };
function chosenTag() { return doc.tag === null ? null : doc.tags.find((tag) => tag.name === doc.tag) || null; }
function showTags() {
  if (!chosenTag()) doc.tag = null;
  const box = $("tags");
  keepFocus(box, () => {
    box.replaceChildren();
    if (!doc.tags.length) box.append(el("p", "empty", "No tags yet."));
    for (const tag of doc.tags) {
      const on = tag.name === doc.tag;
      const row = el("div", "layer" + (on ? " on" : ""));
      const name = control("name", tag.name, tag.name, tag.name + ", frames " + tag.from + " to " + tag.to + ". " + (on ? "Play every frame again" : "Play only these frames"));
      name.title = on ? "Play every frame again" : "Play only these frames";
      name.setAttribute("aria-pressed", String(on));
      row.append(name, el("small", "", tag.from + " to " + tag.to + ", " + (DIRECTION_WORDS[tag.aniDir] || tag.aniDir)));
      row.onclick = () => chooseTag(on ? null : tag.name);
      box.append(row);
    }
  });
  // Indexes, not names, for the choices: a sprite made elsewhere can have a tag with an
  // empty name, which would be mistaken for All frames.
  const span = $("span");
  const all = el("option", "", "All frames");
  all.value = "";
  span.replaceChildren(all, ...doc.tags.map((tag, index) => { const option = el("option", "", tag.name + " (" + tag.from + " to " + tag.to + ")"); option.value = String(index); return option; }));
  const at = doc.tags.findIndex((tag) => tag.name === doc.tag);
  span.value = at < 0 ? "" : String(at);
  span.hidden = !doc.tags.length;
  $("rentag").disabled = $("deltag").disabled = doc.tag === null;
}
function chooseTag(name) {
  stopPlaying();
  doc.tag = name;
  showTags();
  markCells();
  showFrameButtons();
}
$("span").onchange = (event) => {
  const tag = event.target.value === "" ? null : doc.tags[Number(event.target.value)];
  chooseTag(tag ? tag.name : null);
};
async function tagAction(target, change, done, then) {
  const result = await manual("/api/tag", Object.assign({ file: target.file }, change), done);
  if (!result) return null;
  if (then && doc.file === target.file) then();
  await reopen(target.file);
  return result;
}
$("addtag").onclick = () => {
  if (!doc.file) return;
  pending.tag = { file: doc.file };
  const taken = new Set(doc.tags.map((tag) => tag.name));
  let name = "Tag 1";
  for (let n = 2; taken.has(name); n++) name = "Tag " + n;
  $("tagname").value = name;
  $("tagfrom").max = $("tagto").max = String(doc.frames.length);
  $("tagfrom").value = "1";
  $("tagto").value = String(doc.frames.length);
  $("tagdir").value = "forward";
  show($("tagdlg"));
  $("tagname").select();
};
$("tagdlg").onclose = () => {
  const target = pending.tag;
  pending.tag = null;
  if ($("tagdlg").returnValue !== "ok" || !target) return;
  const change = { action: "add", name: $("tagname").value.trim(), from: Number($("tagfrom").value), to: Number($("tagto").value), direction: $("tagdir").value };
  // The new tag is the one chosen, so Play plays it straight away.
  tagAction(target, change, "Tag added", () => { doc.tag = change.name; });
};
$("rentag").onclick = async () => {
  if (!doc.file || doc.tag === null) return;
  const target = { file: doc.file }, was = doc.tag;
  const name = await ask("Rename the tag", "New name", was);
  if (!name || name === was) return;
  tagAction(target, { action: "rename", tag: was, name }, "Tag renamed", () => { if (doc.tag === was) doc.tag = name; });
};
$("deltag").onclick = () => {
  if (!doc.file || doc.tag === null) return;
  const target = { file: doc.file }, name = doc.tag;
  if (!window.confirm("Delete the tag " + name + "? Its frames stay as they are, and Undo brings the tag back.")) return;
  tagAction(target, { action: "remove", tag: name }, "Tag deleted");
};

// ---- transforms ------------------------------------------------------------------------
// The whole sprite, every frame and layer, one tool call each. Most change the canvas
// size; openFile() sees that, drops the selection and fits the view again. A flip or a turn
// of the same size moves the art out from under the selection all the same, so it goes.
async function transformSprite(change, done, file) {
  const target = { file: file || doc.file };
  if (!target.file) return;
  // A flip or turn of the whole sprite would be overwritten by the handle drag still under way.
  if (drag.xform) { toast("Finish dragging the transform handle first."); return; }
  stopPlaying();
  if (!await manual("/api/transform", Object.assign({ file: target.file }, change), done)) return;
  if (doc.file === target.file) { sel.rect = null; sel.moving = null; }
  await reopen(target.file);
}
// A disabled control says why, in the text its aria-describedby names.
function showSelectionButtons() {
  showTransform();
  setText("selwhy", sel.rect ? "" : "Select an area on the stage first: these act on a selection.");
  setText("histwhy", app.busy ? "Not while Claude is drawing." :
    [$("undo").disabled && "Nothing to undo.", $("redo").disabled && "Nothing to redo."].filter(Boolean).join(" "));
  for (const id of ["selfliph", "selflipv", "selturncw", "selturnccw", "selturn", "selscale"]) $(id).disabled = !sel.rect;
  $("cropsel").disabled = !sel.rect;
  $("seltile").disabled = !tileTargetFor(sel.rect);
}
$("seltile").onclick = () => makeTile();
$("tileflipx").onclick = () => { tiles.flips = flippedTile(tiles.flips, "x"); showTiles(); };
$("tileflipy").onclick = () => { tiles.flips = flippedTile(tiles.flips, "y"); showTiles(); };
$("tileturn").onclick = () => { tiles.flips = flippedTile(tiles.flips, "cw"); showTiles(); };
$("tilestrip").onclick = (event) => {
  const layer = tileLayer(), canvas = event.currentTarget;
  if (!layer) return;
  const at = stripLayout(layer.tileCount, layer.tileWidth, layer.tileHeight), box = canvas.getBoundingClientRect();
  const x = (event.clientX - box.left) * canvas.width / box.width, y = (event.clientY - box.top) * canvas.height / box.height;
  pickStripTile(stripIndexAt(at, x, y, layer.tileCount));
};
$("tilestrip").onkeydown = (event) => {
  const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (step) { event.preventDefault(); pickStripTile(tiles.pick + step); }
};
$("fliph").onclick = () => transformSprite({ action: "flip", direction: "horizontal" }, "Flipped horizontally");
$("flipv").onclick = () => transformSprite({ action: "flip", direction: "vertical" }, "Flipped vertically");
$("turncw").onclick = () => transformSprite({ action: "rotate", angle: 90 }, "Rotated clockwise");
$("turnccw").onclick = () => transformSprite({ action: "rotate", angle: 270 }, "Rotated counter-clockwise");
$("turn180").onclick = () => transformSprite({ action: "rotate", angle: 180 }, "Rotated 180 degrees");
$("trim").onclick = () => transformSprite({ action: "trim" }, "Empty border trimmed");
$("cropsel").onclick = () => {
  const r = sel.rect;
  if (!doc.file || !r) return;
  transformSprite({ action: "crop", x: r.x, y: r.y, width: r.w, height: r.h }, "Cropped to the selection");
};
$("scaleup").onclick = async () => {
  if (!doc.file) return;
  const target = { file: doc.file };
  const factor = await ask("Scale the sprite up", "How many times larger, a whole number. Every pixel becomes a square block, so the art stays crisp.", 2, true);
  if (factor === null) return;
  transformSprite({ action: "scale", factor: Number(factor) }, "Scaled up", target.file);
};
$("canvassize").onclick = () => {
  if (!doc.file) return;
  pending.canvas = { file: doc.file };
  $("canvasw").value = String(doc.w); $("canvash").value = String(doc.h);
  $("canvasanchor").value = "center";
  show($("canvasdlg"));
};
$("canvasdlg").onclose = () => {
  const target = pending.canvas;
  pending.canvas = null;
  if ($("canvasdlg").returnValue !== "ok" || !target) return;
  transformSprite({ action: "resize", width: Number($("canvasw").value), height: Number($("canvash").value), anchor: $("canvasanchor").value }, "Canvas resized", target.file);
};
$("selfliph").onclick = () => turnSelection("h");
$("selflipv").onclick = () => turnSelection("v");
$("selturncw").onclick = () => turnSelection("cw");
$("selturnccw").onclick = () => turnSelection("ccw");
// A turn of Claude's that is still running can change the stage under an open dialog, so
// what the dialog acts on is fixed when it opens, and nothing is changed if the selection
// is not the same one when it closes.
function sameSelection(was) {
  // One a change of the person's own made from it (a flip still on its way) is the same.
  if (stillSelected(was.rect) && onStage(was.target)) return true;
  toast("The selection changed while the dialog was open, so nothing was changed.", true);
  return false;
}
$("selturn").onclick = async () => {
  if (!sel.rect) return;
  const was = { rect: sel.rect, target: targetNow() };
  const answer = await ask("Rotate the selection", "Degrees clockwise; a negative number turns the other way. The pixels are turned about the selection's centre, nearest neighbour, with no blending.", 45, true, "any");
  if (answer === null) return;
  const degrees = Number(answer);
  if (answer === "" || !Number.isFinite(degrees) || Math.abs(degrees) > 36000) { toast("The angle has to be a number of degrees.", true); return; }
  if (sameSelection(was)) turnSelection({ angle: degrees });
};
$("selscale").onclick = () => {
  const r = sel.rect;
  if (!r) return;
  pending.scale = { rect: r, target: targetNow() };
  $("selw").value = String(r.w); $("selh").value = String(r.h);
  $("selw").max = String(doc.w); $("selh").max = String(doc.h);
  show($("scaledlg"));
};
$("scaledlg").onclose = () => {
  const was = pending.scale;
  pending.scale = null;
  if ($("scaledlg").returnValue !== "ok" || !was) return;
  const w = Number($("selw").value), h = Number($("selh").value);
  if (!Number.isInteger(w) || !Number.isInteger(h) || w < 1 || h < 1) { toast("The width and height have to be whole numbers of pixels, 1 or more.", true); return; }
  if (sameSelection(was)) turnSelection({ w, h });
};
$("inkpick").oninput = (event) => setInk(event.target.value);
$("size").onchange = (event) => { pen.size = wholeIn(event.target.value, 1, BRUSH_MAX, 1); event.target.value = pen.size; draw(); };
$("grid").onclick = () => { cam.grid = !cam.grid; showViewPanel(); };
$("onion").onclick = () => { cam.onion = !cam.onion; showViewPanel(); showFrame(doc.frame); };
$("check").onclick = () => { cam.sheet = !cam.sheet; showSheet(); };
$("zoomin").onclick = () => stepZoom(1);
$("zoomout").onclick = () => stepZoom(-1);
$("fit").onclick = fit;
$("play").onclick = play;
$("model").onchange = (event) => setting({ model: event.target.value });
$("effort").onchange = (event) => setting({ effort: event.target.value });
$("attach").onclick = () => $("attachfile").click();
$("attachfile").onchange = (event) => { attachFile(event.target.files[0]); event.target.value = ""; };
$("input").addEventListener("paste", (event) => {
  const picture = [...(event.clipboardData ? event.clipboardData.files : [])].find((file) => file.type.startsWith("image/"));
  if (picture) { event.preventDefault(); attachFile(picture); }
});
$("composer").addEventListener("dragover", (event) => { event.preventDefault(); $("composer").classList.add("drop"); });
$("composer").addEventListener("dragleave", () => $("composer").classList.remove("drop"));
$("composer").addEventListener("drop", (event) => {
  event.preventDefault();
  $("composer").classList.remove("drop");
  if (event.dataTransfer && event.dataTransfer.files[0]) attachFile(event.dataTransfer.files[0]);
});
$("review").onchange = (event) => setting({ review_passes: Number(event.target.value) });
$("styleopen").onclick = () => {
  $("styletext").value = app.state ? app.state.style : "";
  const box = $("presets");
  box.replaceChildren();
  for (const [name, text] of Object.entries(PRESETS)) {
    const button = el("button", "btn", name);
    button.type = "button";
    button.title = text;
    button.onclick = () => { $("styletext").value = text; };
    box.append(button);
  }
  show($("styledlg"));
};
$("styledlg").onclose = async () => {
  if ($("styledlg").returnValue !== "ok") return;
  const done = await call("/api/style", { text: $("styletext").value });
  if (!done.ok) { toast(done.error, true); return; }
  toast(done.style ? "Style saved. Claude gets it with your next message." : "Style cleared");
  await refresh();
};
$("help").onclick = () => show($("helpdlg"));
for (const button of document.querySelectorAll("dialog .cancel")) button.onclick = () => button.closest("dialog").close("cancel");
$("spend").onclick = () => { $("cap").value = app.state && app.state.spend_cap ? app.state.spend_cap : 5; show($("capdlg")); };
$("capdlg").onclose = () => { if ($("capdlg").returnValue === "ok") setting({ spend_cap: Number($("cap").value) }); };
$("newsprite").onclick = () => {
  const taken = new Set(app.files.map((file) => file.name));
  let name = "untitled.aseprite";
  for (let n = 2; taken.has(name); n++) name = "untitled_" + n + ".aseprite";
  $("newname").value = name;
  show($("newdlg"));
};
$("newdlg").onclose = async () => {
  if ($("newdlg").returnValue !== "ok") return;
  const name = $("newname").value.trim();
  const made = await manual("/api/sprite/new", { name, width: Number($("neww").value), height: Number($("newh").value) }, "Sprite created");
  if (made) { await loadFiles(); await openFile(made.file || name); }
};
$("addframe").onclick = async () => {
  if (!doc.file) return;
  const target = { file: doc.file, frame: doc.frame, frames: doc.frames.length };
  if (!await manual("/api/frame", { file: target.file, action: "add", frame: target.frame }, "Frame added")) return;
  if (doc.file === target.file) doc.frame = target.frames + 1;
  await reopen(target.file);
};
$("dupframe").onclick = async () => {
  if (!doc.file) return;
  const target = { file: doc.file, frame: doc.frame };
  if (!await manual("/api/frame", { file: target.file, action: "duplicate", frame: target.frame }, "Frame duplicated")) return;
  if (doc.file === target.file) doc.frame = target.frame + 1;
  await reopen(target.file);
};
async function exportAs(kind, what) {
  if (!doc.file) return;
  const target = { file: doc.file, frame: doc.frame };
  const scale = await ask("Export " + what, "Scale. 1 is actual size for a game; 4 or 8 is easier to share.", 1, true);
  if (scale === null) return;
  const done = await manual("/api/export", { file: target.file, kind, frame: target.frame, scale: Number(scale) || 1 });
  if (done) { toast("Saved in the workspace as " + done.file); loadFiles(); }
}
$("exportpng").onclick = () => exportAs("png", "this frame as a PNG");
$("exportgif").onclick = () => exportAs("gif", "the animation as a GIF");
$("exportsheet").onclick = () => exportAs("sheet", "every frame as one sprite sheet");
$("assess").onclick = async () => {
  if (!doc.file) return;
  $("readings").hidden = false;
  $("readings").textContent = "Measuring...";
  const asked = { file: doc.file, frame: doc.frame };
  const done = await queued(() => call("/api/assess", asked), keeps());
  $("readings").textContent = done.ok ? done.text : done.error;
};
for (const tab of document.querySelectorAll("#tabs .tab")) tab.onclick = () => {
  for (const other of document.querySelectorAll("#tabs .tab")) other.classList.toggle("on", other === tab);
  $("talk").hidden = tab.dataset.pane !== "talk";
  $("inspectpane").hidden = tab.dataset.pane !== "inspect";
};
$("savekey").onclick = async () => {
  const field = $("key");
  const value = field.value;
  field.value = "";                 // gone from the page before anything can fail
  const done = await call("/api/key", { key: value });
  if (!done.ok) { $("keynote").textContent = done.error; return; }
  await refresh();
  // Saved but not checked (offline, or no clear answer). The key box closes once a key
  // is stored, so the note goes where the person is looking next: the conversation.
  if (done.note) { $("keynote").textContent = done.note; render({ type: "notice", text: done.note }, true); }
  $("input").focus();
};
$("key").onkeydown = (event) => { if (event.key === "Enter") { event.preventDefault(); $("savekey").click(); } };
$("forget").onclick = async () => {
  if (!window.confirm("Remove the stored API key from this computer? You will need to paste it again to use the studio.")) return;
  const done = await call("/api/key/forget", {});
  if (!done.ok) { toast(done.error, true); return; }
  toast("The stored key was removed");
  await refresh();
};
window.addEventListener("keydown", (event) => {
  if (typing(event) || event.defaultPrevented) return;      // already answered where it was pressed
  // A focused button answers Space and Enter itself; taking them here as well would
  // press it and run a shortcut on top.
  const onButton = event.target.tagName === "BUTTON";
  if (event.key === " ") { if (onButton) return; keys.space = true; view.style.cursor = "grab"; event.preventDefault(); draw(); return; }
  if (event.key === "Shift" || event.key === "Alt" || event.key === "Control") { modifierChanged(event); return; }
  if (event.key === "Escape" && drag.on) { event.preventDefault(); cancelStroke(); return; }
  if (event.key === "Escape" && closePopups()) { event.preventDefault(); return; }
  if (drag.on && !drag.pan) return;        // a stroke is under way: it keeps its tool until it ends
  const command = event.ctrlKey || event.metaKey, letter = event.key.toLowerCase();
  // A transform under way: Enter commits it, Escape cancels it.
  const finish = { Enter: commitCarry, Escape: dropCarry }[event.key];
  if (finish && carrying() && !command && !event.altKey && !(onButton && finish === commitCarry)) {
    event.preventDefault();
    finish();
    return;
  }
  // The arrows nudge the selection's pixels, floating them as a transform: one pixel, or
  // eight with Shift.
  const nudge = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
  if (nudge && !command && !event.altKey && sel.rect && SELECTING.includes(pen.tool)) {
    event.preventDefault();
    const step = event.shiftKey ? 8 : 1;
    nudgeCarry(nudge[0] * step, nudge[1] * step);
    return;
  }
  if (command && (letter === "z" || letter === "y")) {
    event.preventDefault();
    if (app.busy) return;
    if (letter === "y" || event.shiftKey) redo();
    else undo();
    return;
  }
  // Copy and paste belong to the stage only when something is selected there and no
  // text is: otherwise they are how a reply gets copied out of the conversation.
  const textPicked = String(window.getSelection()) !== "";
  if (command && letter === "c" && sel.rect && !textPicked) { event.preventDefault(); copySelection(); return; }
  if (command && letter === "v" && sel.clip && !textPicked) { event.preventDefault(); pasteSelection(); return; }
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === "Delete" || event.key === "Backspace") { eraseSelection(); return; }
  if (event.key === "Escape") { sel.rect = null; draw(); return; }
  const tools = { b: "pencil", e: "eraser", g: "fill", l: "line", r: "rect", c: "ellipse", d: "shade", s: "select", q: "lasso",
                  w: "wand", i: "picker", h: "hand" };
  const key = event.key.toLowerCase();
  // Shift+H and Shift+V flip what is selected, as in Aseprite.
  if (event.shiftKey && sel.rect && (key === "h" || key === "v")) { turnSelection(key); return; }
  // Shift with a letter: the gradient tool, and the view aids' switches.
  if (event.shiftKey && SHIFTED[key]) { event.preventDefault(); SHIFTED[key](); return; }
  // A key answered here is kept from the browser too (Firefox opens Quick Find on ').
  let answered = true;
  if (tools[key]) setTool(tools[key]);
  else if (key === "[" || key === "]") { pen.size = clamp(pen.size + (key === "]" ? 1 : -1), 1, BRUSH_MAX); showOptions(); }
  else if (key === "{" || key === "}") { pen.tolerance = clamp(pen.tolerance + (key === "}" ? 8 : -8), 0, 255); showOptions(); }
  else if (key === "x") swapColours();
  else if (key === "m") setSymmetry(nextOf(SYMMETRIES, pen.symmetry));
  else if (key === "u") { pen.shape = pen.shape === "round" ? "square" : "round"; setTool(pen.tool); }
  else if (key === "f") $("solid").click();
  else if (key === "t") { pen.dither = nextOf(DITHERS, pen.dither); setTool(pen.tool); }
  else if (key === "p") $("perfect").click();
  else if (key === "a") $("contiguous").click();
  else if (key === "8") $("eight").click();
  else if (key === "y") $("sampleall").click();
  else if (key === "n") { pen.bayer = nextOf(BAYERS, pen.bayer); showOptions(); }
  else if (key === "'") { gridSetting((g) => { g.on = !g.on; }); }
  else if (key === "`") openViewPanel();
  else if (key === "+" || key === "=") stepZoom(1);
  else if (key === "-") stepZoom(-1);
  else if (key === "0") fit();
  else if (KEY_ZOOMS[key]) setZoom(KEY_ZOOMS[key], hover.at);
  else if (key === "k") $("picklayer").click();
  else if (key === ",") { stopPlaying(); showFrame(doc.frame - 1); }
  else if (key === ".") { stopPlaying(); showFrame(doc.frame + 1); }
  else if (key === "enter" && !onButton) play();
  else if (key === "#") $("grid").click();
  else if (key === "o") $("onion").click();
  else if (key === "v") $("check").click();
  else if (key === "?") $("help").click();
  else answered = false;
  if (answered) event.preventDefault();
});
window.addEventListener("keyup", (event) => {
  if (event.key === " ") { keys.space = false; setTool(pen.tool); }
  if (event.key === "Shift" || event.key === "Alt" || event.key === "Control") modifierChanged(event);
});
// Shift with a letter. Each also has a control, in the tool strip or the View panel.
const SHIFTED = {
  g: () => setTool("gradient"),
  s: () => setSnap(!cam.snap),
  m: centreAxes,
  t: () => setTiled(nextOf(["off", "both", "x", "y"], cam.tiled)),
  r: () => setRulers(!cam.rulers),
  o: () => onionSetting(() => { cam.onionTag = !cam.onionTag; }),
  p: () => setMini(!cam.mini),
  i: () => referenceSetting(() => { ref.shown = !ref.shown; }),
  k: () => referenceSetting(() => { ref.locked = !ref.locked; }),
  j: () => referenceSetting(() => { ref.above = !ref.above; }),
};
// Shift, Alt or Ctrl pressed or let go while a shape is dragged changes it at once (square,
// from the centre, filled), without waiting for the pointer to move. Alt is kept from the
// browser, which would otherwise take it to its menu.
function modifierChanged(event) {
  if (event.key === "Alt") event.preventDefault();
  if (!drag.on || drag.pan || !drag.mods || !SHAPES.includes(pen.tool)) return;
  drag.mods = modsOf(event);
  shapePreview();
  showCount();
  draw();
}
// A key let go while another window had the focus is never heard of again, and nor is a
// button: a stroke under way ends there as if it had been let go.
window.addEventListener("focus", checkOutside);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") checkOutside(); });
window.addEventListener("blur", () => {
  if (drag.on) endStroke();
  if (keys.space) { keys.space = false; setTool(pen.tool); }
});

async function signIn() {
  const ticket = new URLSearchParams(location.search).get("t");
  try { TOKEN = sessionStorage.getItem("studio") || ""; } catch (problem) { TOKEN = ""; }
  if (ticket) {
    window.history.replaceState(null, "", "/");
    const reply = await fetch("/api/session", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ticket }) });
    if (reply.ok) TOKEN = (await reply.json()).token;
    try { sessionStorage.setItem("studio", TOKEN); } catch (problem) { /* a reload will need a new launch */ }
  }
  return Boolean(TOKEN);
}

// The page replaced by one sentence saying why it cannot be used. From then on nothing is
// painted or fitted (`pageGone`): the observers and frames already asked for would find
// nothing to draw on.
function closePage(text) { document.body.replaceChildren(el("p", "empty", text)); }
(async function start() {
  if (!await signIn()) { closePage("This window is not signed in to the studio. Start the studio again to get a fresh one."); return; }
  paintIcons();
  setTool("pencil");
  setInk("#f4f0e0");
  setSecond("#1a1c2c");
  showViewPanel();
  const state = await refresh();
  if (!state) { closePage("The studio is not answering. Start it again from the terminal."); return; }
  await replay();
  // The first thing a new person has to do, so it is where the focus starts.
  if (!state.key.source && state.key.can_store) $("key").focus();
  const files = await loadFiles();
  // The sprite and frame that were open last time, unless the file has gone since; the
  // server checked it exists, and the list says whether the stage can show it.
  const last = state.last_open;
  const again = last && files.find((file) => file.name === last.file);
  if (again) kept.said = JSON.stringify({ file: last.file, frame: last.frame });
  const first = again || files.find((file) => file.width);
  if (first) await openFile(first.name, false, again ? { frame: last.frame } : {});
  if (state.busy) {      // a turn survived a reload: follow it until it ends
    setBusy(true);
    const timer = setInterval(async () => {
      const now = await refresh();
      await replay();
      if (now && !now.busy) { clearInterval(timer); setBusy(false); await loadFiles(); if (doc.file) await openFile(doc.file, true); }
    }, 1500);
  }
})();
