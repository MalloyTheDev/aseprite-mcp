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
  buf: null, under: null, version: 0, cache: new Map(), playing: null,
};
const pen = { tool: "pencil", ink: "#f4f0e0", last: "#1a1c2c", size: 1, mirror: false };
const cam = { zoom: 8, x: 0, y: 0, grid: true, onion: false, sheet: false };
const drag = { on: false, pan: false, stroke: null, from: null, to: null, px: 0, py: 0 };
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
  doc.frame = clamp(frame, 1, doc.frames.length || 1);
  try {
    doc.buf = toBuffer(await frameBitmap(doc.frame));
    doc.under = cam.onion && doc.frame > 1 ? await frameBitmap(doc.frame - 1) : null;
  } catch (problem) {
    doc.buf = null;
    $("hint").hidden = false;
    $("hint").firstElementChild.textContent = problem.message;
  }
  for (const cell of $("frames").children) cell.classList.toggle("on", Number(cell.dataset.frame) === doc.frame);
  showSwatches();
  if (cam.sheet) showSheet();
  draw();
}
function showReel() {
  const box = $("frames");
  box.replaceChildren();
  doc.frames.forEach((info, index) => {
    const cell = el("button", "cell" + (index + 1 === doc.frame ? " on" : ""));
    cell.dataset.frame = String(index + 1);
    cell.title = "Frame " + (index + 1) + ", " + Math.round(info.duration * 1000) + " ms";
    const img = el("img");
    img.src = previewUrl(doc.file, index + 1);
    img.alt = "";
    cell.append(img, el("b", "", String(index + 1)));
    cell.onclick = () => { stopPlaying(); showFrame(index + 1); };
    box.append(cell);
  });
  $("play").disabled = doc.frames.length < 2;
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
  for (const layer of [...doc.layers].reverse()) {
    if (layer.isGroup) continue;
    const row = el("button", "layer" + (layer.name === doc.layer ? " on" : ""), layer.name);
    row.append(el("small", "", layer.isVisible ? Math.round(layer.opacity / 2.55) + "%" : "hidden"));
    row.onclick = () => { doc.layer = layer.name; showInspector(info); toast("Drawing on " + layer.name); };
    box.append(row);
  }
  $("readings").hidden = true;
}
async function open(file, keep) {
  stopPlaying();
  const info = await call("/api/sprite?" + new URLSearchParams({ file }));
  if (!info.ok) { toast(info.error, true); return; }
  const same = doc.file === file;
  doc.file = file; doc.w = info.width; doc.h = info.height;
  doc.frames = info.frames || [{ duration: 0.1 }];
  doc.layers = info.layers || [];
  doc.palette = info.palette || [];
  const drawable = doc.layers.filter((layer) => !layer.isGroup);
  if (!same || !drawable.some((layer) => layer.name === doc.layer)) doc.layer = drawable.length ? drawable[drawable.length - 1].name : null;
  if (!same) doc.frame = 1;
  doc.version += 1;
  doc.cache.clear();
  $("hint").hidden = true;
  $("deck").hidden = false;
  const crumb = $("crumb");
  crumb.replaceChildren(el("b", "", file), "   " + doc.w + " x " + doc.h + ", " + doc.frames.length + (doc.frames.length === 1 ? " frame" : " frames"));
  for (const row of $("list").children) row.classList.toggle("on", row.dataset.file === file);
  showReel();
  showInspector(info);
  await showFrame(keep ? doc.frame : (same ? doc.frame : 1));
  if (!same) fit();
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
  if (drag.on && drag.from && drag.to && (pen.tool === "line" || pen.tool === "rect")) {
    vctx.fillStyle = pen.ink;
    for (const [x, y] of shape(drag.from, drag.to)) if (x >= 0 && y >= 0 && x < doc.w && y < doc.h) vctx.fillRect(o.x + x * z, o.y + y * z, z, z);
  }
  if (cam.grid && z >= 6) {
    vctx.strokeStyle = "#0c0f2255"; vctx.lineWidth = 1; vctx.beginPath();
    for (let x = 1; x < doc.w; x++) { vctx.moveTo(o.x + x * z + 0.5, o.y); vctx.lineTo(o.x + x * z + 0.5, o.y + h); }
    for (let y = 1; y < doc.h; y++) { vctx.moveTo(o.x, o.y + y * z + 0.5); vctx.lineTo(o.x + w, o.y + y * z + 0.5); }
    vctx.stroke();
  }
  vctx.strokeStyle = "#a595ff66"; vctx.lineWidth = 1; vctx.strokeRect(o.x - 0.5, o.y - 0.5, w + 1, h + 1);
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
function shape(a, b) {
  if (pen.tool === "line") return line(a, b);
  const x0 = Math.min(a.x, b.x), x1 = Math.max(a.x, b.x), y0 = Math.min(a.y, b.y), y1 = Math.max(a.y, b.y);
  const points = [];
  for (let x = x0; x <= x1; x++) { points.push([x, y0]); if (y1 !== y0) points.push([x, y1]); }
  for (let y = y0 + 1; y < y1; y++) { points.push([x0, y]); if (x1 !== x0) points.push([x1, y]); }
  return points;
}
function plot(x, y, colour) {
  if (x < 0 || y < 0 || x >= doc.w || y >= doc.h) return;
  const ctx = doc.buf.getContext("2d");
  ctx.clearRect(x, y, 1, 1);
  if (colour !== ERASE) { ctx.fillStyle = colour; ctx.fillRect(x, y, 1, 1); }
  drag.stroke.set(x + "," + y, colour);
}
function dab(x, y, colour) {
  const half = Math.floor((pen.size - 1) / 2);
  for (let dy = 0; dy < pen.size; dy++) for (let dx = 0; dx < pen.size; dx++) {
    const px = x - half + dx, py = y - half + dy;
    plot(px, py, colour);
    if (pen.mirror) plot(doc.w - 1 - px, py, colour);
  }
}
function flood(start, colour) {
  const ctx = doc.buf.getContext("2d");
  const image = ctx.getImageData(0, 0, doc.w, doc.h), data = image.data;
  const at = (x, y) => (y * doc.w + x) * 4;
  const first = at(start.x, start.y);
  const want = [data[first], data[first + 1], data[first + 2], data[first + 3]];
  const same = (i) => data[i] === want[0] && data[i + 1] === want[1] && data[i + 2] === want[2] && data[i + 3] === want[3];
  const seen = new Uint8Array(doc.w * doc.h);
  const stack = [[start.x, start.y]];
  let count = 0;
  while (stack.length) {
    const [x, y] = stack.pop();
    if (x < 0 || y < 0 || x >= doc.w || y >= doc.h || seen[y * doc.w + x] || !same(at(x, y))) continue;
    seen[y * doc.w + x] = 1;
    plot(x, y, colour);
    if (++count >= 20000) { toast("That area is too large to fill in one go; the first 20,000 pixels were filled.", true); break; }
    stack.push([x + 1, y], [x - 1, y], [x, y + 1], [x, y - 1]);
  }
}
function pick(point) {
  if (point.x < 0 || point.y < 0 || point.x >= doc.w || point.y >= doc.h) return;
  const p = doc.buf.getContext("2d").getImageData(point.x, point.y, 1, 1).data;
  if (p[3] === 0) { toast("That pixel is empty."); return; }
  setInk(hex(p[0], p[1], p[2], 255));
}
let saving = Promise.resolve();
function commit(stroke) {
  if (!stroke.size) return;
  const pixels = [...stroke.entries()].map(([key, colour]) => { const [x, y] = key.split(",").map(Number); return { x, y, color: colour }; });
  const target = { file: doc.file, frame: doc.frame, layer: doc.layer };
  saving = saving.then(async () => {
    const done = await call("/api/edit", Object.assign({ pixels }, target));
    if (!done.ok) {
      toast(done.error, true);
      doc.version += 1; doc.cache.clear();
      if (doc.file === target.file) await showFrame(doc.frame);
      return;
    }
    doc.version += 1; doc.cache.clear();
    $("undo").disabled = false;
    for (const cell of $("frames").children) if (Number(cell.dataset.frame) === target.frame) cell.firstElementChild.src = previewUrl(target.file, target.frame);
    showSwatches();
  });
}
function canEdit() {
  if (!doc.buf || app.busy || doc.playing || cam.sheet) return false;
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
  drag.on = true; drag.pan = false; drag.stroke = new Map(); drag.from = point; drag.to = point;
  const colour = pen.tool === "eraser" ? ERASE : pen.ink;
  if (pen.tool === "fill") flood(point, colour);
  else if (pen.tool === "pencil" || pen.tool === "eraser") dab(point.x, point.y, colour);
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
  if (pen.tool === "pencil" || pen.tool === "eraser") {
    const colour = pen.tool === "eraser" ? ERASE : pen.ink;
    for (const [x, y] of line(drag.to, point)) dab(x, y, colour);
  }
  drag.to = point;
  draw();
});
function endStroke() {
  if (!drag.on) return;
  drag.on = false;
  view.style.cursor = "";
  if (drag.pan) { drag.pan = false; return; }
  if (pen.tool === "line" || pen.tool === "rect") for (const [x, y] of shape(drag.from, drag.to)) dab(x, y, pen.ink);
  const stroke = drag.stroke;
  drag.stroke = null; drag.from = null; drag.to = null;
  draw();
  commit(stroke);
}
view.addEventListener("pointerup", endStroke);
view.addEventListener("pointercancel", endStroke);
view.addEventListener("wheel", (event) => {
  event.preventDefault();
  const box = view.getBoundingClientRect();
  stepZoom(event.deltaY < 0 ? 1 : -1, { x: event.clientX - box.left, y: event.clientY - box.top });
}, { passive: false });
new ResizeObserver(draw).observe($("stage"));

const TOOL_NAMES = { pencil: "Pencil", eraser: "Eraser", fill: "Fill", line: "Line", rect: "Rectangle", picker: "Colour picker", hand: "Move the view" };
function setTool(tool) {
  pen.tool = tool;
  for (const button of document.querySelectorAll(".tool[data-tool]")) button.classList.toggle("on", button.dataset.tool === tool);
  $("toolname").textContent = TOOL_NAMES[tool] + (pen.mirror ? ", mirrored" : "");
  view.style.cursor = tool === "hand" ? "grab" : "crosshair";
  paintIcons();
}

// ---- animation -------------------------------------------------------------------------
function stopPlaying() {
  if (!doc.playing) return;
  clearTimeout(doc.playing);
  doc.playing = null;
  $("play").textContent = "Play";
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
    case "user": add(el("div", "msg user", event.text), "user"); break;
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
    case "files":
      if (live) loadFiles().then(() => { if (event.filename) open(event.filename, true); else if (doc.file) open(doc.file, true); });
      break;
    case "manual": add(el("div", "msg note", event.text), "note"); break;
    case "notice": add(el("div", "msg note", event.text), "note"); break;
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
  for (const id of ["undo", "addframe", "dupframe", "newsprite", "model", "effort"]) $(id).disabled = busy || (id === "undo" && !(app.state && app.state.can_undo));
}
function looksLikeKey(text) { return /sk-ant-[A-Za-z0-9_-]{16,}/.test(text); }
async function send(text) {
  if (looksLikeKey(text)) { render({ type: "error", text: "That looks like an API key, so it was not sent. Keys go in the key box, never in the conversation." }, true); return; }
  stopPlaying();
  await saving;
  setBusy(true);
  let reply;
  try { reply = await api("/api/chat", { text }); }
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
  await refresh();
  await loadFiles();
  if (doc.file) await open(doc.file, true);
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
  $("place").textContent = state.aseprite.found ? state.workspace : "Aseprite was not found: " + state.aseprite.error;
  $("place").title = state.workspace;
  $("forget").hidden = state.key.source !== "keychain";
  $("keybox").hidden = Boolean(state.key.source);
  $("savekey").disabled = !state.key.can_store;
  $("key").disabled = !state.key.can_store;
  $("keynote").textContent = state.key.can_store
    ? "Use a key made only for the studio, with a low monthly limit set in the Anthropic console. It is kept in this computer's keychain: other accounts and web pages cannot read it, but programs you run can. The studio never shows it again."
    : "This computer has no keychain the studio can use. Set ANTHROPIC_API_KEY before starting the studio instead.";
  $("undo").disabled = state.busy || !state.can_undo;
  showSpend(state.usage);
  return state;
}
async function setting(change) {
  const done = await call("/api/settings", change);
  if (!done.ok) toast(done.error, true);
  await refresh();
}

// ---- wiring ----------------------------------------------------------------------------
const keys = { space: false };
function typing(event) { return /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName) || document.querySelector("dialog[open]"); }
async function manual(path, body, done) {
  await saving;
  const result = await call(path, body);
  if (!result.ok) { toast(result.error, true); return null; }
  if (done) toast(done);
  await refresh();
  return result;
}
async function undo() {
  await saving;
  const moved = await call("/api/undo", {});
  if (!moved.ok) { toast(moved.error, true); return; }
  const count = moved.restored.length + moved.removed.length;
  toast(count ? "Undone" : "Nothing to undo");
  const files = await loadFiles();
  if (doc.file && !files.some((file) => file.name === doc.file)) close("That sprite was made by the change you undid.");
  else if (doc.file) await open(doc.file, true);
  await refresh();
}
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
$("refresh").onclick = () => loadFiles();
$("find").oninput = showFiles;
$("reset").onclick = async () => { const done = await call("/api/reset", {}); if (done.ok) await replay(); else toast(done.error, true); };
for (const button of document.querySelectorAll(".tool[data-tool]")) button.onclick = () => setTool(button.dataset.tool);
$("mirror").onclick = () => { pen.mirror = !pen.mirror; $("mirror").classList.toggle("on", pen.mirror); setTool(pen.tool); };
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
$("help").onclick = () => $("helpdlg").showModal();
$("spend").onclick = () => { $("cap").value = app.state && app.state.spend_cap ? app.state.spend_cap : 5; $("capdlg").showModal(); };
$("capdlg").onclose = () => { if ($("capdlg").returnValue === "ok") setting({ spend_cap: Number($("cap").value) }); };
$("newsprite").onclick = () => $("newdlg").showModal();
$("newdlg").onclose = async () => {
  if ($("newdlg").returnValue !== "ok") return;
  const name = $("newname").value.trim();
  const made = await manual("/api/sprite/new", { name, width: Number($("neww").value), height: Number($("newh").value) }, "Sprite created");
  if (made) { await loadFiles(); await open(made.file || name); }
};
$("addframe").onclick = async () => { if (doc.file && await manual("/api/frame", { file: doc.file, action: "add", frame: doc.frame }, "Frame added")) { doc.frame = doc.frames.length + 1; await open(doc.file, true); } };
$("dupframe").onclick = async () => { if (doc.file && await manual("/api/frame", { file: doc.file, action: "duplicate", frame: doc.frame }, "Frame duplicated")) { doc.frame += 1; await open(doc.file, true); } };
$("exportpng").onclick = async () => { if (!doc.file) return; const done = await manual("/api/export", { file: doc.file, kind: "png", frame: doc.frame }); if (done) { toast("Saved " + done.file); loadFiles(); } };
$("exportgif").onclick = async () => { if (!doc.file) return; const done = await manual("/api/export", { file: doc.file, kind: "gif", frame: doc.frame }); if (done) { toast("Saved " + done.file); loadFiles(); } };
$("assess").onclick = async () => {
  if (!doc.file) return;
  $("readings").hidden = false;
  $("readings").textContent = "Measuring...";
  const done = await call("/api/assess", { file: doc.file, frame: doc.frame });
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
  if (event.key === " ") { keys.space = true; view.style.cursor = "grab"; event.preventDefault(); return; }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") { event.preventDefault(); if (!app.busy) undo(); return; }
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const tools = { b: "pencil", e: "eraser", g: "fill", l: "line", r: "rect", i: "picker", h: "hand" };
  const key = event.key.toLowerCase();
  if (tools[key]) setTool(tools[key]);
  else if (key === "[") { pen.size = clamp(pen.size - 1, 1, 8); $("size").value = pen.size; }
  else if (key === "]") { pen.size = clamp(pen.size + 1, 1, 8); $("size").value = pen.size; }
  else if (key === "x") setInk(pen.last);
  else if (key === "m") $("mirror").click();
  else if (key === "+" || key === "=") stepZoom(1);
  else if (key === "-") stepZoom(-1);
  else if (key === "0") fit();
  else if (key === ",") { stopPlaying(); showFrame(doc.frame - 1); }
  else if (key === ".") { stopPlaying(); showFrame(doc.frame + 1); }
  else if (key === "enter") play();
  else if (key === "#") $("grid").click();
  else if (key === "o") $("onion").click();
  else if (key === "v") $("check").click();
  else if (key === "?") $("help").click();
});
window.addEventListener("keyup", (event) => { if (event.key === " ") { keys.space = false; setTool(pen.tool); } });

async function signIn() {
  const ticket = new URLSearchParams(location.search).get("t");
  try { TOKEN = sessionStorage.getItem("studio") || ""; } catch (problem) { TOKEN = ""; }
  if (ticket) {
    history.replaceState(null, "", "/");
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
  const first = files.find((file) => file.width);
  if (first) await open(first.name);
  if (state.busy) {      // a turn survived a reload: follow it until it ends
    setBusy(true);
    const timer = setInterval(async () => {
      const now = await refresh();
      await replay();
      if (now && !now.busy) { clearInterval(timer); setBusy(false); await loadFiles(); if (doc.file) await open(doc.file, true); }
    }, 1500);
  }
})();
