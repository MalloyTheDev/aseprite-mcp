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
async function call(path, body) {
  let reply;
  try { reply = await api(path, body); } catch (problem) { return { ok: false, error: "The studio is not answering. Is it still running?" }; }
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) return { ok: false, error: data.error || "The studio refused that." };
  return Object.assign({ ok: true }, data);
}
function toast(text, bad) {
  const node = el("div", bad ? "toast bad" : "toast", text);
  $("toasts").append(node);
  setTimeout(() => node.remove(), bad ? 6000 : 2600);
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
  solid:  [".........", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", ".#######.", "........."],
  dither: ["#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#", ".#.#.#.#.", "#.#.#.#.#"],
  perfect: ["#........", "#........", ".#.......", "..#......", "...##....", ".....#...", "......#..", ".......#.", "........#"],
};
function paintIcons() {
  for (const canvas of document.querySelectorAll("canvas[data-icon]")) {
    const rows = ICONS[canvas.dataset.icon];
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = getComputedStyle(canvas.parentElement).color;
    rows.forEach((row, y) => { for (let x = 0; x < row.length; x++) if (row[x] === "#") ctx.fillRect(x, y, 1, 1); });
  }
}

// ---- state ----------------------------------------------------------------------------
const ZOOMS = [1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64];
const ERASE = "#00000000";
const app = { busy: false, state: null, steps: new Map(), files: [], thumbs: 0 };
const doc = {                      // the sprite on the stage
  file: null, w: 0, h: 0, frame: 1, frames: [], layers: [], layer: null, palette: [],
  buf: null, under: null, version: 0, cache: new Map(), playing: null, reel: Promise.resolve(),
  loading: 0, opening: 0, used: [],
};
const pen = { tool: "pencil", ink: "#f4f0e0", last: "#1a1c2c", size: 1, mirror: false, solid: false, dither: false, perfect: true };
const sel = { rect: null, clip: null, moving: null };   // the selected area, what was copied, a move in progress
const cam = { zoom: 8, x: 0, y: 0, grid: true, onion: false, sheet: false };
const drag = { on: false, pan: false, stroke: null, before: null, path: null, from: null, to: null, px: 0, py: 0 };
const view = $("view");
const vctx = view.getContext("2d");

// ---- colours --------------------------------------------------------------------------
function hex(r, g, b, a) {
  const part = (n) => n.toString(16).padStart(2, "0");
  return "#" + part(r) + part(g) + part(b) + (a === 255 ? "" : part(a));
}
function setInk(colour) {
  if (colour === ERASE) return;
  if (colour.slice(0, 7) !== pen.ink) pen.last = pen.ink;
  pen.ink = colour.slice(0, 7);
  $("ink").style.backgroundColor = pen.ink;
  $("inkpick").value = pen.ink;
  for (const swatch of $("swatches").querySelectorAll(".sw")) swatch.classList.toggle("on", swatch.dataset.colour === pen.ink);
}
function swatch(colour) {
  const node = el("button", "sw");
  node.dataset.colour = colour.slice(0, 7);
  node.title = colour;
  const fill = el("i");
  fill.style.backgroundColor = colour;
  node.append(fill);
  node.onclick = () => { setInk(colour); setTool(pen.tool === "eraser" || pen.tool === "picker" ? "pencil" : pen.tool); };
  return node;
}
function showSwatches() {
  const box = $("swatches");
  box.replaceChildren();
  if (!doc.buf) return;
  const data = doc.buf.getContext("2d").getImageData(0, 0, doc.w, doc.h).data;
  const counts = new Map();
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] === 0) continue;
    const colour = hex(data[i], data[i + 1], data[i + 2], data[i + 3]);
    counts.set(colour, (counts.get(colour) || 0) + 1);
  }
  doc.used = [...counts.keys()].filter((colour) => colour.length === 7);
  const used = [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 40).map((entry) => entry[0]);
  box.append(el("span", "", used.length ? "In this frame" : "Nothing drawn yet"));
  for (const colour of used) box.append(swatch(colour));
  const extra = doc.palette.filter((colour) => !counts.has(colour.slice(0, 7)) && !colour.endsWith("00")).slice(0, 32);
  if (extra.length > 1) {
    box.append(el("span", "", "  Palette"));
    for (const colour of extra) box.append(swatch(colour.length === 9 && colour.endsWith("ff") ? colour.slice(0, 7) : colour));
  }
  for (const node of box.querySelectorAll(".sw")) node.classList.toggle("on", node.dataset.colour === pen.ink);
}

// ---- loading a sprite ------------------------------------------------------------------
function previewUrl(file, frame, extra) {
  const query = new URLSearchParams(Object.assign({ file, frame: String(frame), scale: "1", v: String(doc.version), s: TOKEN }, extra || {}));
  return "/api/preview?" + query;
}
async function frameBitmap(frame) {
  const key = doc.file + "|" + frame + "|" + doc.version;
  if (doc.cache.has(key)) return doc.cache.get(key);
  const reply = await api(previewUrl(doc.file, frame));
  if (!reply.ok) throw new Error((await reply.json().catch(() => ({}))).error || "The frame could not be read.");
  const bitmap = await createImageBitmap(await reply.blob());
  doc.cache.set(key, bitmap);
  return bitmap;
}
function toBuffer(bitmap) {
  const canvas = document.createElement("canvas");
  canvas.width = doc.w; canvas.height = doc.h;
  canvas.getContext("2d", { willReadFrequently: true }).drawImage(bitmap, 0, 0);
  return canvas;
}
async function showFrame(frame) {
  if (!doc.file) return;
  const ticket = ++doc.loading;
  doc.frame = clamp(frame, 1, doc.frames.length || 1);
  let buf = null, under = null, problem = null;
  try {
    buf = toBuffer(await frameBitmap(doc.frame));
    under = cam.onion && doc.frame > 1 ? await frameBitmap(doc.frame - 1) : null;
  } catch (failure) { problem = failure; }
  if (ticket !== doc.loading) return;          // something newer was asked for meanwhile
  if (drag.on && !drag.pan && !problem) return;  // never swap the picture under a stroke
  doc.buf = buf; doc.under = under;
  $("hint").hidden = !problem;
  if (problem) $("hint").firstElementChild.textContent = problem.message;
  for (const cell of $("frames").children) cell.classList.toggle("on", Number(cell.dataset.frame) === doc.frame);
  showSwatches();
  if (cam.sheet) showSheet();
  draw();
  if (!problem) remember();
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
  box.replaceChildren();
  const loading = [];
  doc.frames.forEach((info, index) => {
    const cell = el("button", "cell" + (index + 1 === doc.frame ? " on" : ""));
    cell.dataset.frame = String(index + 1);
    cell.title = "Frame " + (index + 1) + ", " + Math.round(info.duration * 1000) + " ms";
    const img = el("img");
    loading.push(arrived(img));
    img.src = previewUrl(doc.file, index + 1);
    img.alt = "";
    cell.append(img, el("b", "", String(index + 1)));
    cell.onclick = () => { stopPlaying(); showFrame(index + 1); };
    box.append(cell);
  });
  $("play").disabled = doc.frames.length < 2;
  return Promise.all(loading);
}
function showInspector(info) {
  const facts = $("facts");
  facts.replaceChildren();
  const rows = [["File", doc.file], ["Canvas", doc.w + " x " + doc.h + " px"], ["Colour mode", info.colorMode],
                ["Frames", String(doc.frames.length)], ["Palette", info.paletteSize + " colours"],
                ["Tags", (info.tags || []).map((tag) => tag.name).join(", ") || "none"]];
  for (const [name, value] of rows) facts.append(el("dt", "", name), el("dd", "", value));
  const box = $("layers");
  box.replaceChildren();
  const drawable = leaves(doc.layers);
  for (const layer of [...drawable].reverse()) {
    const row = el("div", "layer" + (layer.name === doc.layer ? " on" : "") + (layer.isVisible ? "" : " off"));
    const eye = el("span", "eye", layer.isVisible ? "o" : "-");
    eye.title = layer.isVisible ? "Hide this layer" : "Show this layer";
    eye.onclick = (event) => { event.stopPropagation(); layerAction({ action: "visible", layer: layer.name, value: !layer.isVisible }); };
    const up = el("span", "nudge", "^"), down = el("span", "nudge", "v");
    up.title = "Move up"; down.title = "Move down";
    // A position is counted among the top-level entries, groups included, which is how
    // the server counts it. A layer inside a group is reordered in Aseprite.
    up.onclick = (event) => { event.stopPropagation(); layerAction({ action: "move", layer: layer.name, value: Math.min(doc.layers.length, layer.stackIndex + 1) }); };
    down.onclick = (event) => { event.stopPropagation(); layerAction({ action: "move", layer: layer.name, value: Math.max(1, layer.stackIndex - 1) }); };
    row.append(eye, el("span", "name", layer.name), el("small", "", Math.round(layer.opacity / 2.55) + "%"));
    if (!layer.nested) row.append(up, down);
    row.onclick = () => { doc.layer = layer.name; showInspector(info); toast("Drawing on " + layer.name); };
    box.append(row);
  }
  $("readings").hidden = true;
}
function leaves(layers, nested) {       // every layer that can be drawn on, groups opened up
  const found = [];
  for (const layer of layers || []) {
    if (layer.isGroup) found.push(...leaves(layer.layers, true));
    else found.push(Object.assign({}, layer, { nested: Boolean(nested) }));
  }
  return found;
}
// `how.pixels` is the set of frames whose pixels changed and nothing else: no layer,
// frame, size or palette. Then the sprite's description (two Aseprite launches) is not
// asked for again, and only those frames are rendered again. `how.frame` is the frame to
// show, for a sprite that is not on the stage yet.
async function open(file, keep, how) {
  how = how || {};
  if (how.pixels && file === doc.file && doc.buf) return redrawPixels(how.pixels);
  stopPlaying();
  const ticket = ++doc.opening;
  doc.loading += 1;                              // whatever frame was on its way is stale now
  if (doc.file !== file) { sel.rect = null; sel.moving = null; }
  const info = await call("/api/sprite?" + new URLSearchParams({ file }));
  if (ticket !== doc.opening) return;
  if (!info.ok) { toast(info.error, true); return; }
  const same = doc.file === file;
  doc.file = file; doc.w = info.width; doc.h = info.height;
  doc.frames = info.frames || [{ duration: 0.1 }];
  doc.layers = info.layers || [];
  doc.palette = info.palette || [];
  const drawable = leaves(doc.layers);
  if (!same || !drawable.some((layer) => layer.name === doc.layer)) doc.layer = drawable.length ? drawable[drawable.length - 1].name : null;
  if (!same) doc.frame = 1;
  doc.version += 1;
  doc.cache.clear();
  $("hint").hidden = true;
  $("deck").hidden = false;
  const crumb = $("crumb");
  crumb.replaceChildren(el("b", "", file), "   " + doc.w + " x " + doc.h + ", " + doc.frames.length + (doc.frames.length === 1 ? " frame" : " frames"));
  for (const row of $("list").children) row.classList.toggle("on", row.dataset.file === file);
  doc.reel = showReel();
  showInspector(info);
  await showFrame(how.frame || (keep || same ? doc.frame : 1));
  if (!same) fit();
}
async function redrawPixels(frames) {
  doc.version += 1;
  doc.cache.clear();
  const loading = [];
  for (const cell of $("frames").children) {
    const number = Number(cell.dataset.frame);
    if (!frames.has(number)) continue;
    loading.push(arrived(cell.firstElementChild));
    cell.firstElementChild.src = previewUrl(doc.file, number);
  }
  doc.reel = Promise.all(loading);
  // Always, not only when this frame was named: a cel linked across frames changes on
  // all of them when one is drawn on, and the event names only the one.
  await showFrame(doc.frame);
}
function close(message) {
  doc.file = null; doc.buf = null;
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
    row.onclick = () => open(file.name);
    list.append(row);
  }
}

// ---- drawing the stage -----------------------------------------------------------------
function origin() {
  const box = view.getBoundingClientRect();
  return { x: Math.round(box.width / 2 - doc.w * cam.zoom / 2 + cam.x), y: Math.round(box.height / 2 - doc.h * cam.zoom / 2 + cam.y) };
}
function draw() {
  const box = view.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  if (view.width !== Math.round(box.width * ratio) || view.height !== Math.round(box.height * ratio)) {
    view.width = Math.round(box.width * ratio); view.height = Math.round(box.height * ratio);
  }
  vctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  vctx.clearRect(0, 0, box.width, box.height);
  if (!doc.buf) return;
  const z = cam.zoom, o = origin(), w = doc.w * z, h = doc.h * z;
  vctx.imageSmoothingEnabled = false;
  // the paper: a quiet checker so transparency reads as transparency
  vctx.fillStyle = "#2b3058"; vctx.fillRect(o.x, o.y, w, h);
  vctx.fillStyle = "#333963";
  const tile = Math.max(4, z >= 8 ? z : 8);
  vctx.save(); vctx.beginPath(); vctx.rect(o.x, o.y, w, h); vctx.clip();
  for (let y = 0; y * tile < h; y++) for (let x = (y % 2); x * tile < w; x += 2) vctx.fillRect(o.x + x * tile, o.y + y * tile, tile, tile);
  vctx.restore();
  if (doc.under) { vctx.globalAlpha = 0.28; vctx.drawImage(doc.under, o.x, o.y, w, h); vctx.globalAlpha = 1; }
  vctx.drawImage(doc.buf, o.x, o.y, w, h);
  if (drag.on && drag.from && drag.to && SHAPES.includes(pen.tool)) {
    vctx.fillStyle = pen.ink;
    for (const [x, y] of shape(drag.from, drag.to)) if (x >= 0 && y >= 0 && x < doc.w && y < doc.h && allowed(x, y)) vctx.fillRect(o.x + x * z, o.y + y * z, z, z);
  }
  let box2 = sel.rect;
  if (drag.on && pen.tool === "select" && !sel.moving && drag.from && drag.to) box2 = boxOf(drag.from, drag.to);
  if (sel.moving && sel.rect) {       // the area being carried, shown where it would land
    const r = sel.rect, m = sel.moving;
    vctx.globalAlpha = 0.85;
    vctx.drawImage(doc.buf, r.x, r.y, r.w, r.h, o.x + (r.x + m.dx) * z, o.y + (r.y + m.dy) * z, r.w * z, r.h * z);
    vctx.globalAlpha = 1;
    box2 = { x: r.x + m.dx, y: r.y + m.dy, w: r.w, h: r.h };
  }
  if (cam.grid && z >= 6) {
    vctx.strokeStyle = "#0c0f2255"; vctx.lineWidth = 1; vctx.beginPath();
    for (let x = 1; x < doc.w; x++) { vctx.moveTo(o.x + x * z + 0.5, o.y); vctx.lineTo(o.x + x * z + 0.5, o.y + h); }
    for (let y = 1; y < doc.h; y++) { vctx.moveTo(o.x, o.y + y * z + 0.5); vctx.lineTo(o.x + w, o.y + y * z + 0.5); }
    vctx.stroke();
  }
  vctx.strokeStyle = "#a595ff66"; vctx.lineWidth = 1; vctx.strokeRect(o.x - 0.5, o.y - 0.5, w + 1, h + 1);
  if (box2) {
    vctx.setLineDash([4, 3]);
    vctx.strokeStyle = "#0c0f22"; vctx.strokeRect(o.x + box2.x * z + 0.5, o.y + box2.y * z + 0.5, box2.w * z - 1, box2.h * z - 1);
    vctx.lineDashOffset = 3.5;
    vctx.strokeStyle = "#ffb454"; vctx.strokeRect(o.x + box2.x * z + 0.5, o.y + box2.y * z + 0.5, box2.w * z - 1, box2.h * z - 1);
    vctx.setLineDash([]); vctx.lineDashOffset = 0;
  }
  $("zoom").textContent = z * 100 + "%";
}
function setZoom(zoom, anchor) {
  const before = cam.zoom;
  cam.zoom = zoom;
  if (anchor && doc.buf) {       // keep the pixel under the pointer where it is
    const box = view.getBoundingClientRect();
    const dx = anchor.x - box.width / 2 - cam.x, dy = anchor.y - box.height / 2 - cam.y;
    cam.x -= dx * (zoom / before - 1); cam.y -= dy * (zoom / before - 1);
  }
  draw();
}
function stepZoom(direction, anchor) {
  const at = ZOOMS.indexOf(cam.zoom);
  const next = ZOOMS[clamp((at < 0 ? ZOOMS.findIndex((zoom) => zoom >= cam.zoom) : at) + direction, 0, ZOOMS.length - 1)];
  if (next !== cam.zoom) setZoom(next, anchor);
}
function fit() {
  if (!doc.buf) return;
  const box = view.getBoundingClientRect();
  const room = Math.min((box.width - 60) / doc.w, (box.height - 60) / doc.h);
  cam.zoom = [...ZOOMS].reverse().find((zoom) => zoom <= room) || 1;
  cam.x = 0; cam.y = 0;
  draw();
}
async function showSheet() {
  const sheet = $("sheet");
  sheet.hidden = !cam.sheet;
  $("check").classList.toggle("on", cam.sheet);
  if (!cam.sheet || !doc.file) return;
  sheet.firstElementChild.src = "/api/preview?" + new URLSearchParams({ file: doc.file, frame: String(doc.frame), scale: "8", views: "color,value,silhouette", v: String(doc.version), s: TOKEN });
}

// ---- hand editing ----------------------------------------------------------------------
function spot(event) {
  const box = view.getBoundingClientRect();
  const o = origin();
  return { x: Math.floor((event.clientX - box.left - o.x) / cam.zoom), y: Math.floor((event.clientY - box.top - o.y) / cam.zoom) };
}
function line(a, b) {
  const points = [];
  let x = a.x, y = a.y;
  const dx = Math.abs(b.x - a.x), dy = -Math.abs(b.y - a.y), sx = a.x < b.x ? 1 : -1, sy = a.y < b.y ? 1 : -1;
  let err = dx + dy;
  for (;;) {
    points.push([x, y]);
    if (x === b.x && y === b.y) break;
    const twice = 2 * err;
    if (twice >= dy) { err += dy; x += sx; }
    if (twice <= dx) { err += dx; y += sy; }
  }
  return points;
}
const SHAPES = ["line", "rect", "ellipse"];
function boxOf(a, b) {
  const x = Math.min(a.x, b.x), y = Math.min(a.y, b.y);
  return { x, y, w: Math.abs(a.x - b.x) + 1, h: Math.abs(a.y - b.y) + 1 };
}
function shape(a, b) {
  if (pen.tool === "line") return line(a, b);
  const r = boxOf(a, b), x1 = r.x + r.w - 1, y1 = r.y + r.h - 1;
  let inside = () => true;
  if (pen.tool === "ellipse") {
    // An ellipse fitted to the box: a pixel is in when its centre is inside the curve.
    const cx = r.x + r.w / 2, cy = r.y + r.h / 2, rx = r.w / 2, ry = r.h / 2;
    inside = (x, y) => ((x + 0.5 - cx) / rx) ** 2 + ((y + 0.5 - cy) / ry) ** 2 <= 1;
  }
  const points = [];
  for (let y = r.y; y <= y1; y++) for (let x = r.x; x <= x1; x++) {
    if (!inside(x, y)) continue;
    const edge = x === r.x || x === x1 || y === r.y || y === y1 ||
                 !inside(x - 1, y) || !inside(x + 1, y) || !inside(x, y - 1) || !inside(x, y + 1);
    if (pen.solid || edge) points.push([x, y]);
  }
  return points;
}
function allowed(x, y) {
  const r = sel.rect;
  if (r && (x < r.x || y < r.y || x >= r.x + r.w || y >= r.y + r.h)) return false;   // a selection is a mask
  return !(pen.dither && pen.tool !== "eraser" && pen.tool !== "shade" && (x + y) % 2);
}
function pixelAt(x, y) {
  const p = doc.buf.getContext("2d").getImageData(x, y, 1, 1).data;
  return p[3] === 0 ? ERASE : hex(p[0], p[1], p[2], p[3]);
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
    const turn = Math.min(Math.abs(h - h2), 360 - Math.abs(h - h2));
    const grey = s <= 0.12, grey2 = s2 <= 0.12;
    if (grey !== grey2) continue;                          // a grey steps to greys, a colour to colours
    if (!grey && turn > 50) continue;                      // a different material
    const step = lighter ? l2 - l : l - l2;
    if (step > 0.004 && step < gap) { gap = step; best = other; }
  }
  return best;
}
function plot(x, y, colour, force) {
  if (x < 0 || y < 0 || x >= doc.w || y >= doc.h) return;
  if (!force && !allowed(x, y)) return;
  const key = x + "," + y;
  if (drag.before && !drag.before.has(key)) drag.before.set(key, pixelAt(x, y));
  const ctx = doc.buf.getContext("2d");
  ctx.clearRect(x, y, 1, 1);
  if (colour !== ERASE) { ctx.fillStyle = colour; ctx.fillRect(x, y, 1, 1); }
  drag.stroke.set(x + "," + y, colour);
}
function unplot(x, y) {          // put one pixel of the stroke in progress back as it was
  const key = x + "," + y, was = drag.before.get(key);
  if (was === undefined) return;
  const ctx = doc.buf.getContext("2d");
  ctx.clearRect(x, y, 1, 1);
  if (was !== ERASE) { ctx.fillStyle = was; ctx.fillRect(x, y, 1, 1); }
  drag.stroke.delete(key);
  drag.before.delete(key);
}
function dab(x, y, colour) {
  const half = Math.floor((pen.size - 1) / 2);
  for (let dy = 0; dy < pen.size; dy++) for (let dx = 0; dx < pen.size; dx++) {
    const px = x - half + dx, py = y - half + dy;
    for (const tx of pen.mirror ? [px, doc.w - 1 - px] : [px]) {
      if (pen.tool !== "shade") { plot(tx, py, colour); continue; }
      if (tx < 0 || py < 0 || tx >= doc.w || py >= doc.h || drag.stroke.has(tx + "," + py)) continue;
      const now = pixelAt(tx, py);
      const next = now === ERASE || now.length !== 7 ? null : stepShade(now, drag.lighter);
      if (next) plot(tx, py, next);
    }
  }
}
// A pencil line drawn freehand doubles up at corners. When the newest point makes an L
// with the two before it, the middle one is taken out again.
function trace(x, y, colour) {
  // Off with dither: at a corner the dithered pixel is the one this would take out.
  const single = pen.perfect && pen.tool === "pencil" && pen.size === 1 && !pen.mirror && !pen.dither;
  dab(x, y, colour);
  if (!single) return;
  const path = drag.path;
  if (path.length && path[path.length - 1][0] === x && path[path.length - 1][1] === y) return;
  path.push([x, y]);
  if (path.length < 3) return;
  const [ax, ay] = path[path.length - 3], [bx, by] = path[path.length - 2];
  if (Math.abs(x - ax) === 1 && Math.abs(y - ay) === 1 && (bx === ax || by === ay) && (bx === x || by === y)) {
    unplot(bx, by);
    path.splice(path.length - 2, 1);
  }
}
function flood(start, colour) {
  if (start.x < 0 || start.y < 0 || start.x >= doc.w || start.y >= doc.h) return;
  const data = doc.buf.getContext("2d").getImageData(0, 0, doc.w, doc.h).data;
  const at = (x, y) => (y * doc.w + x) * 4;
  const first = at(start.x, start.y);
  const want = [data[first], data[first + 1], data[first + 2], data[first + 3]];
  const same = (i) => data[i] === want[0] && data[i + 1] === want[1] && data[i + 2] === want[2] && data[i + 3] === want[3];
  // The selection is a wall: the fill does not run out through it and back in.
  const r = sel.rect || { x: 0, y: 0, w: doc.w, h: doc.h };
  const seen = new Uint8Array(doc.w * doc.h);
  const stack = [[start.x, start.y]], area = [];
  while (stack.length) {
    const [x, y] = stack.pop();
    if (x < r.x || y < r.y || x >= r.x + r.w || y >= r.y + r.h || seen[y * doc.w + x] || !same(at(x, y))) continue;
    seen[y * doc.w + x] = 1;
    area.push([x, y]);
    // Half a fill, saved, is worse than none: refuse the whole thing.
    if (area.length > EDIT_CAP) { toast("That area is over 20,000 pixels, which is the most one fill can cover. Select part of it and fill that.", true); return; }
    stack.push([x + 1, y], [x - 1, y], [x, y + 1], [x, y - 1]);
  }
  for (const [x, y] of area) plot(x, y, colour);
}
function pick(point) {
  if (point.x < 0 || point.y < 0 || point.x >= doc.w || point.y >= doc.h) return;
  const p = doc.buf.getContext("2d").getImageData(point.x, point.y, 1, 1).data;
  if (p[3] === 0) { toast("That pixel is empty."); return; }
  setInk(hex(p[0], p[1], p[2], 255));
}
const EDIT_CAP = 20000;
let saving = Promise.resolve();
let waiting = 0;
// Every write goes through this one line, in order, so the server never has two at once
// and a failure in one does not stop the ones behind it.
function queued(work) {
  const run = saving.then(work, work);
  saving = run.catch(() => {});
  return run;
}
function targetNow() { return { file: doc.file, frame: doc.frame, layer: doc.layer }; }
function onStage(target) { return target.file === doc.file && target.frame === doc.frame && target.layer === doc.layer; }
function commit(stroke, target) {
  if (!stroke || !stroke.size) return;
  const pixels = [...stroke.entries()].map(([key, colour]) => { const [x, y] = key.split(",").map(Number); return { x, y, color: colour }; });
  const where = target || targetNow();
  waiting += 1;
  queued(async () => {
    const done = await call("/api/edit", Object.assign({ pixels }, where));
    waiting -= 1;
    doc.version += 1; doc.cache.clear();
    if (!done.ok) toast("That stroke was not saved. " + done.error, true);
    // A stroke is a new change, so whatever was undone before it can no longer be redone.
    else { $("undo").disabled = false; $("redo").disabled = true; }
    if (where.file !== doc.file) return;
    for (const cell of $("frames").children) if (Number(cell.dataset.frame) === where.frame) cell.firstElementChild.src = previewUrl(where.file, where.frame);
    // The stage shows every layer together, and the stroke went onto one of them, so
    // once nothing else is on its way the frame is read back from the file.
    if (waiting === 0 && where.frame === doc.frame) await showFrame(doc.frame);
  });
}
function canEdit() {
  if (!doc.buf || app.busy) return false;
  if (doc.playing) { toast("Pause the animation to draw."); return false; }
  if (cam.sheet) { toast("Close Check views to draw."); return false; }
  if (!doc.layer) { toast("This sprite has no layer to draw on.", true); return false; }
  return true;
}
view.addEventListener("pointerdown", (event) => {
  if (!doc.buf) return;
  view.setPointerCapture(event.pointerId);
  drag.px = event.clientX; drag.py = event.clientY;
  const panning = event.button === 1 || pen.tool === "hand" || keys.space;
  if (panning) { drag.on = true; drag.pan = true; view.style.cursor = "grabbing"; return; }
  if (event.button !== 0) return;
  const point = spot(event);
  if (pen.tool === "picker" || event.altKey) { pick(point); return; }
  if (!canEdit()) { if (app.busy) toast("Claude is drawing. Stop the turn or wait for it."); return; }
  drag.on = true; drag.pan = false; drag.stroke = new Map(); drag.before = new Map(); drag.path = [];
  drag.from = point; drag.to = point; drag.lighter = event.shiftKey;
  if (pen.tool === "select") {
    const r = sel.rect;
    sel.moving = r && point.x >= r.x && point.y >= r.y && point.x < r.x + r.w && point.y < r.y + r.h ? { dx: 0, dy: 0 } : null;
    if (!sel.moving) sel.rect = null;
    draw();
    return;
  }
  const colour = pen.tool === "eraser" ? ERASE : pen.ink;
  if (pen.tool === "fill") flood(point, colour);
  else if (FREEHAND.includes(pen.tool)) trace(point.x, point.y, colour);
  draw();
});
view.addEventListener("pointermove", (event) => {
  const point = spot(event);
  if (doc.buf && point.x >= 0 && point.y >= 0 && point.x < doc.w && point.y < doc.h) {
    $("where").textContent = "x " + point.x + ", y " + point.y;
    const p = doc.buf.getContext("2d").getImageData(point.x, point.y, 1, 1).data;
    $("under").textContent = p[3] ? hex(p[0], p[1], p[2], p[3]) : "empty";
    $("chip").style.backgroundColor = p[3] ? hex(p[0], p[1], p[2], 255) : "transparent";
  } else $("where").textContent = "x -, y -";
  if (!drag.on) return;
  if (drag.pan) { cam.x += event.clientX - drag.px; cam.y += event.clientY - drag.py; drag.px = event.clientX; drag.py = event.clientY; draw(); return; }
  drag.lighter = event.shiftKey;
  if (sel.moving) { sel.moving.dx = point.x - drag.from.x; sel.moving.dy = point.y - drag.from.y; }
  else if (FREEHAND.includes(pen.tool)) {
    const colour = pen.tool === "eraser" ? ERASE : pen.ink;
    for (const [x, y] of line(drag.to, point).slice(1)) trace(x, y, colour);
  }
  drag.to = point;
  draw();
});
function endStroke() {
  if (!drag.on) return;
  drag.on = false;
  view.style.cursor = "";
  if (drag.pan) { drag.pan = false; return; }
  if (pen.tool === "select") {
    const from = drag.from, to = drag.to, moving = sel.moving;
    drag.stroke = null; drag.before = null; drag.from = null; drag.to = null; sel.moving = null;
    if (moving) { if (moving.dx || moving.dy) moveSelection(moving.dx, moving.dy); else draw(); return; }
    const r = boxOf(from, to);
    sel.rect = r.w > 1 || r.h > 1 ? onCanvas(r) : null;
    draw();
    return;
  }
  if (SHAPES.includes(pen.tool)) for (const [x, y] of shape(drag.from, drag.to)) dab(x, y, pen.ink);
  const stroke = drag.stroke;
  drag.stroke = null; drag.before = null; drag.from = null; drag.to = null;
  draw();
  commit(stroke);
}

// ---- the selection ---------------------------------------------------------------------
// What is selected is the active layer's own pixels inside the box, read from the file,
// so moving a shape does not drag along what other layers show through it.
async function liftSelection(target, r) {
  await saving;                       // the file has to hold every stroke drawn so far
  const query = new URLSearchParams({ file: target.file, frame: String(target.frame), layer: target.layer, x: String(r.x), y: String(r.y), w: String(r.w), h: String(r.h) });
  const got = await call("/api/pixels?" + query);
  if (!got.ok) { toast(got.error, true); return null; }
  return got.rows;
}
function sendPixels(pixels, target) {
  if (!pixels.size) { draw(); return; }
  if (pixels.size > EDIT_CAP) { toast("That is " + pixels.size + " pixels at once, and the most is 20,000. Use a smaller selection.", true); draw(); return; }
  if (onStage(target) && doc.buf) {
    const ctx = doc.buf.getContext("2d");
    for (const [key, colour] of pixels) {
      const [x, y] = key.split(",").map(Number);
      ctx.clearRect(x, y, 1, 1);
      if (colour !== ERASE) { ctx.fillStyle = colour; ctx.fillRect(x, y, 1, 1); }
    }
  }
  draw();
  commit(pixels, target);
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
async function moveSelection(dx, dy) {
  if (!canEdit() || !sel.rect) { draw(); return; }
  // Where this move belongs is fixed now. Reading the layer back takes a moment, and
  // the frame, layer or file on the stage may be a different one by the time it returns.
  const target = targetNow(), r = sel.rect;
  const rows = await liftSelection(target, r);
  if (!rows || app.busy) { draw(); return; }
  // If the stage has moved on, the move still finishes where it was started.
  const pixels = new Map();
  rows.forEach((row, y) => row.forEach((colour, x) => { if (!(colour.endsWith("00") && colour.length === 9)) pixels.set((r.x + x) + "," + (r.y + y), ERASE); }));
  placed(rows, r.x + dx, r.y + dy, pixels);
  if (sel.rect === r) sel.rect = onCanvas({ x: r.x + dx, y: r.y + dy, w: r.w, h: r.h });
  sendPixels(pixels, target);
}
function eraseSelection() {
  if (!sel.rect || !canEdit()) return;
  const r = sel.rect, pixels = new Map();
  for (let y = r.y; y < r.y + r.h; y++) for (let x = r.x; x < r.x + r.w; x++) pixels.set(x + "," + y, ERASE);
  sendPixels(pixels, targetNow());
}
async function copySelection() {
  if (!sel.rect || !doc.layer) return;
  const r = sel.rect, rows = await liftSelection(targetNow(), r);
  if (rows) { sel.clip = { rows, x: r.x, y: r.y }; toast("Copied"); }
}
function pasteSelection() {
  if (!sel.clip || !canEdit()) return;
  const clip = sel.clip, at = sel.rect || clip;
  sel.rect = null;                                // a paste is not masked by the old selection
  sendPixels(placed(clip.rows, at.x, at.y, new Map()), targetNow());
  sel.rect = onCanvas({ x: at.x, y: at.y, w: clip.rows[0].length, h: clip.rows.length });
  setTool("select");
  draw();
}

const FREEHAND = ["pencil", "eraser", "shade"];
const TOOL_NAMES = { pencil: "Pencil", eraser: "Eraser", fill: "Fill", line: "Line", rect: "Rectangle", ellipse: "Ellipse",
                     shade: "Shade (Shift for lighter)", select: "Select", picker: "Colour picker", hand: "Move the view" };
function setTool(tool) {
  pen.tool = tool;
  for (const button of document.querySelectorAll(".tool[data-tool]")) button.classList.toggle("on", button.dataset.tool === tool);
  for (const [id, on] of [["mirror", pen.mirror], ["solid", pen.solid], ["dither", pen.dither], ["perfect", pen.perfect]]) {
    $(id).classList.toggle("on", on);
    $(id).setAttribute("aria-pressed", String(on));
  }
  const extras = [pen.mirror && "mirrored", pen.solid && "filled", pen.dither && "dithered"].filter(Boolean);
  $("toolname").textContent = TOOL_NAMES[tool] + (extras.length ? ", " + extras.join(", ") : "");
  view.style.cursor = tool === "hand" ? "grab" : "crosshair";
  paintIcons();
}

// ---- animation -------------------------------------------------------------------------
function stopPlaying() {
  if (!doc.playing) return;
  clearTimeout(doc.playing);
  doc.playing = null;
  $("play").textContent = "Play";
  remember();
}
async function play() {
  if (doc.playing) { stopPlaying(); return; }
  if (doc.frames.length < 2) return;
  $("play").textContent = "Pause";
  const tick = async () => {
    const next = doc.frame % doc.frames.length + 1;
    await showFrame(next);
    if (doc.playing) doc.playing = setTimeout(tick, Math.max(20, doc.frames[next - 1].duration * 1000));
  };
  doc.playing = setTimeout(tick, Math.max(20, doc.frames[doc.frame - 1].duration * 1000));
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
function withCode(node) {          // `like this` becomes a code span, built as nodes
  const text = node.textContent;
  if (!text.includes("`")) return;
  const parts = text.split("`");
  if (parts.length % 2 === 0) return;
  node.replaceChildren(...parts.map((part, index) => index % 2 ? el("code", "", part) : document.createTextNode(part)));
}
function render(event, live) {
  const log = $("log");
  const stick = nearBottom(log);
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
    case "text": { const node = tail("text") || add(el("div", "msg"), "text"); node.textContent += event.text; if (!live) withCode(node); break; }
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
    case "done": for (const node of log.querySelectorAll(".msg:not(.user):not(.note):not(.error)")) withCode(node); break;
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
function setBusy(busy) {
  app.busy = busy;
  $("send").hidden = busy; $("stop").hidden = !busy;
  $("input").disabled = busy; $("reset").disabled = busy;
  $("stage").classList.toggle("busy", busy);
  for (const id of ["undo", "redo", "addframe", "dupframe", "newsprite", "model", "effort", "attach", "review"]) $(id).disabled = busy || (id === "undo" && !(app.state && app.state.can_undo)) || (id === "redo" && !(app.state && app.state.can_redo));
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
      await open(next.file, true, { pixels: full ? null : next.pixels });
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
  const on = doc.file ? { file: doc.file, frame: doc.frame, frames: doc.frames.length, layer: doc.layer } : null;
  if (on && sel.rect) on.selection = [sel.rect.x, sel.rect.y, sel.rect.w, sel.rect.h];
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
  if (last) await open(last, true);
  $("input").focus();
}

// ---- settings, spend, key --------------------------------------------------------------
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
function fillSelect(select, values, current) {
  select.replaceChildren(...values.map((value) => { const option = el("option", "", value); option.value = value; return option; }));
  if (!values.includes(current)) { const option = el("option", "", current); option.value = current; select.append(option); }
  select.value = current;
}
async function refresh() {
  const state = await call("/api/state");
  if (!state.ok) return null;
  app.state = state;
  fillSelect($("model"), state.models, state.model);
  fillSelect($("effort"), state.efforts, state.effort);
  $("place").textContent = state.aseprite.found ? state.workspace : "Aseprite was not found";
  // Without the editor nothing can be drawn or shown, and a message would only spend
  // the key on tool calls that fail.
  $("send").disabled = !state.aseprite.found;
  if (!state.aseprite.found && !doc.file) {
    $("hint").hidden = false;
    $("hint").firstElementChild.textContent = "Aseprite was not found, so the studio cannot draw or show anything yet. " + state.aseprite.error + " Set ASEPRITE_PATH to the Aseprite program and start the studio again.";
  }
  $("place").title = state.workspace;
  $("forget").hidden = state.key.source !== "keychain";
  $("keybox").hidden = Boolean(state.key.source);
  $("savekey").disabled = !state.key.can_store;
  $("key").disabled = !state.key.can_store;
  $("keynote").textContent = state.key.can_store
    ? "Use a key made only for the studio, with a low monthly limit set in the Anthropic console. It is kept in this computer's keychain: other accounts and web pages cannot read it, but programs you run can. The studio never shows it again."
    : "This computer has no keychain the studio can use. Set ANTHROPIC_API_KEY before starting the studio instead.";
  $("undo").disabled = state.busy || !state.can_undo;
  $("redo").disabled = state.busy || !state.can_redo;
  $("review").value = String(state.review_passes);
  showChips(state.attached);
  showSpend(state.usage);
  return state;
}
async function setting(change) {
  const done = await queued(() => call("/api/settings", change));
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
function ask(title, label, value, numeric) {
  return new Promise((resolve) => {
    $("asktitle").textContent = title; $("asklabel").textContent = label;
    $("askvalue").type = numeric ? "number" : "text"; $("askvalue").value = value;
    $("askdlg").onclose = () => resolve($("askdlg").returnValue === "ok" ? $("askvalue").value.trim() : null);
    show($("askdlg"));
    $("askvalue").select();
  });
}
async function layerAction(change, done) {
  if (!doc.file) return;
  if (await manual("/api/layer", Object.assign({ file: doc.file, frame: doc.frame }, change), done)) await open(doc.file, true);
}
function typing(event) { return /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName) || document.querySelector("dialog[open]"); }
async function manual(path, body, done) {
  const result = await queued(() => call(path, body));
  if (!result.ok) { toast(result.error, true); return null; }
  if (done) toast(done);
  await refresh();
  return result;
}
// Undo and redo are writes like any other, so they wait their turn behind the strokes
// still being saved: an undo that overtook a stroke would take back the wrong change.
// Not named `history`: a function declared at the top of a page script replaces the
// browser's own `history`, which signing in uses to take the ticket out of the address.
async function stepBack(kind) {
  const moved = await queued(() => call("/api/" + kind, {}));
  if (!moved.ok) { toast(moved.error, true); return; }
  const count = moved.restored.length + moved.removed.length;
  toast(kind === "undo" ? (count ? "Undone" : "Nothing to undo") : (count ? "Redone" : "Nothing to redo"));
  const files = await loadFiles();
  if (doc.file && !files.some((file) => file.name === doc.file)) close(kind === "undo" ? "That sprite was made by the change you undid." : "That sprite was taken away by the change you redid.");
  else if (doc.file) await open(doc.file, true);
  else if (kind === "redo" && moved.restored.length) {
    // A redo can bring back the sprite an undo took off the stage.
    const root = app.state ? app.state.workspace.replace(/\\/g, "/").replace(/\/$/, "") + "/" : "";
    const back = files.find((file) => moved.restored.some((path) => path.replace(/\\/g, "/") === root + file.name));
    if (back) await open(back.name);
  }
  await refresh();
}
const undo = () => stepBack("undo");
const redo = () => stepBack("redo");
$("composer").onsubmit = (event) => {
  event.preventDefault();
  const text = $("input").value.trim();
  if (!text || app.busy) return;
  $("input").value = "";
  send(text);
};
$("input").onkeydown = (event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("composer").requestSubmit(); } };
$("stop").onclick = () => api("/api/stop", {});
$("undo").onclick = undo;
$("redo").onclick = redo;
$("refresh").onclick = () => loadFiles();
$("find").oninput = showFiles;
$("reset").onclick = async () => { const done = await call("/api/reset", {}); if (done.ok) await replay(); else toast(done.error, true); };
for (const button of document.querySelectorAll(".tool[data-tool]")) button.onclick = () => setTool(button.dataset.tool);
$("mirror").onclick = () => { pen.mirror = !pen.mirror; setTool(pen.tool); };
$("solid").onclick = () => { pen.solid = !pen.solid; setTool(pen.tool); };
$("dither").onclick = () => { pen.dither = !pen.dither; setTool(pen.tool); };
$("perfect").onclick = () => { pen.perfect = !pen.perfect; setTool(pen.tool); };
$("addlayer").onclick = async () => { const name = await ask("Add a layer", "Layer name", "Layer " + (doc.layers.length + 1)); if (name) { await layerAction({ action: "add", name }, "Layer added"); } };
$("duplayer").onclick = () => doc.layer && layerAction({ action: "duplicate", layer: doc.layer }, "Layer duplicated");
$("renlayer").onclick = async () => {
  if (!doc.layer) return;
  const was = doc.layer, name = await ask("Rename the layer", "New name", was);
  if (!name || name === was) return;
  if (await manual("/api/layer", { file: doc.file, action: "rename", layer: was, name })) { doc.layer = name; await open(doc.file, true); }
};
$("clearlayer").onclick = () => doc.layer && layerAction({ action: "clear", layer: doc.layer }, "Layer cleared on this frame");
$("dellayer").onclick = () => { if (doc.layer && window.confirm("Delete the layer " + doc.layer + "? Undo brings it back.")) layerAction({ action: "remove", layer: doc.layer }, "Layer deleted"); };
$("timeframe").onclick = async () => {
  if (!doc.file) return;
  const ms = await ask("Frame timing", "How long frame " + doc.frame + " is shown, in milliseconds", Math.round(doc.frames[doc.frame - 1].duration * 1000), true);
  if (ms && await manual("/api/frame", { file: doc.file, action: "duration", frame: doc.frame, value: Number(ms) }, "Timing set")) await open(doc.file, true);
};
$("delframe").onclick = async () => {
  if (!doc.file || doc.frames.length < 2) { toast("A sprite keeps at least one frame."); return; }
  if (await manual("/api/frame", { file: doc.file, action: "remove", frame: doc.frame }, "Frame deleted")) { doc.frame = Math.max(1, doc.frame - 1); await open(doc.file, true); }
};
$("swap").onclick = () => { if (!doc.file) return; $("swapfrom").value = pen.ink; $("swapto").value = pen.last; show($("swapdlg")); };
$("swapdlg").onclose = async () => {
  if ($("swapdlg").returnValue !== "ok" || !doc.file) return;
  const change = { file: doc.file, frame: doc.frame, layer: doc.layer, action: "replace", from: $("swapfrom").value, to: $("swapto").value };
  if (await manual("/api/colour", change, "Colour replaced")) await open(doc.file, true);
};
$("keepink").onclick = async () => { if (doc.file && await manual("/api/colour", { file: doc.file, action: "add", to: pen.ink }, "Added to the palette")) await open(doc.file, true); };
$("inkpick").oninput = (event) => setInk(event.target.value);
$("size").onchange = (event) => { pen.size = clamp(Number(event.target.value) || 1, 1, 8); event.target.value = pen.size; };
$("grid").onclick = () => { cam.grid = !cam.grid; $("grid").classList.toggle("on", cam.grid); draw(); };
$("onion").onclick = () => { cam.onion = !cam.onion; $("onion").classList.toggle("on", cam.onion); showFrame(doc.frame); };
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
  if (made) { await loadFiles(); await open(made.file || name); }
};
$("addframe").onclick = async () => { if (doc.file && await manual("/api/frame", { file: doc.file, action: "add", frame: doc.frame }, "Frame added")) { doc.frame = doc.frames.length + 1; await open(doc.file, true); } };
$("dupframe").onclick = async () => { if (doc.file && await manual("/api/frame", { file: doc.file, action: "duplicate", frame: doc.frame }, "Frame duplicated")) { doc.frame += 1; await open(doc.file, true); } };
async function exportAs(kind, what) {
  if (!doc.file) return;
  const scale = await ask("Export " + what, "Scale. 1 is actual size for a game; 4 or 8 is easier to share.", 1, true);
  if (scale === null) return;
  const done = await manual("/api/export", { file: doc.file, kind, frame: doc.frame, scale: Number(scale) || 1 });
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
  const done = await queued(() => call("/api/assess", asked));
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
  if (typing(event)) return;
  // A focused button answers Space and Enter itself; taking them here as well would
  // press it and run a shortcut on top.
  const onButton = event.target.tagName === "BUTTON";
  if (event.key === " ") { if (onButton) return; keys.space = true; view.style.cursor = "grab"; event.preventDefault(); return; }
  if (event.key === "Shift") return;
  if (drag.on && !drag.pan) return;        // a stroke is under way: it keeps its tool until it ends
  const command = event.ctrlKey || event.metaKey, letter = event.key.toLowerCase();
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
  const tools = { b: "pencil", e: "eraser", g: "fill", l: "line", r: "rect", c: "ellipse", d: "shade", s: "select", i: "picker", h: "hand" };
  const key = event.key.toLowerCase();
  if (tools[key]) setTool(tools[key]);
  else if (key === "[") { pen.size = clamp(pen.size - 1, 1, 8); $("size").value = pen.size; }
  else if (key === "]") { pen.size = clamp(pen.size + 1, 1, 8); $("size").value = pen.size; }
  else if (key === "x") setInk(pen.last);
  else if (key === "m") $("mirror").click();
  else if (key === "f") $("solid").click();
  else if (key === "t") $("dither").click();
  else if (key === "p") $("perfect").click();
  else if (key === "+" || key === "=") stepZoom(1);
  else if (key === "-") stepZoom(-1);
  else if (key === "0") fit();
  else if (key === ",") { stopPlaying(); showFrame(doc.frame - 1); }
  else if (key === ".") { stopPlaying(); showFrame(doc.frame + 1); }
  else if (key === "enter" && !onButton) play();
  else if (key === "#") $("grid").click();
  else if (key === "o") $("onion").click();
  else if (key === "v") $("check").click();
  else if (key === "?") $("help").click();
});
window.addEventListener("keyup", (event) => {
  if (event.key === " ") { keys.space = false; setTool(pen.tool); }
});
// A key let go while another window had the focus is never heard of again.
window.addEventListener("blur", () => { if (keys.space) { keys.space = false; setTool(pen.tool); } });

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

(async function start() {
  if (!await signIn()) { document.body.replaceChildren(el("p", "empty", "This window is not signed in to the studio. Start the studio again to get a fresh one.")); return; }
  paintIcons();
  setTool("pencil");
  setInk("#f4f0e0");
  const state = await refresh();
  if (!state) { document.body.replaceChildren(el("p", "empty", "The studio is not answering. Start it again from the terminal.")); return; }
  await replay();
  const files = await loadFiles();
  // The sprite and frame that were open last time, unless the file has gone since; the
  // server checked it exists, and the list says whether the stage can show it.
  const last = state.last_open;
  const again = last && files.find((file) => file.name === last.file);
  if (again) kept.said = JSON.stringify({ file: last.file, frame: last.frame });
  const first = again || files.find((file) => file.width);
  if (first) await open(first.name, false, again ? { frame: last.frame } : {});
  if (state.busy) {      // a turn survived a reload: follow it until it ends
    setBusy(true);
    const timer = setInterval(async () => {
      const now = await refresh();
      await replay();
      if (now && !now.busy) { clearInterval(timer); setBusy(false); await loadFiles(); if (doc.file) await open(doc.file, true); }
    }, 1500);
  }
})();
