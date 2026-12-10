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
  // `outside`: an undo or redo the person has to confirm first (see stepBack).
  if (!reply.ok) return { ok: false, error: data.error || "The studio refused that.", outside: data.outside === true };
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
  lasso:  ["..#####..", ".#.....#.", "#.......#", "#.......#", ".#.....#.", "..##.##..", "....#....", "...#.....", "...##...."],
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
  mode: "", tags: [], entry: -1, tag: null,   // colour mode, tags, the chosen palette entry and tag
};
const pen = { tool: "pencil", ink: "#f4f0e0", last: "#1a1c2c", size: 1, mirror: false, solid: false, dither: false, perfect: true };
// The selected area, what was copied, a move in progress. `rect` is the selection's box;
// a free-form selection also carries `rect.mask`, a row per y of true or false, and a box
// with no mask is selected whole. The mask lives on the box object so that every place
// that drops or replaces the box drops its mask with it.
const sel = { rect: null, clip: null, moving: null };
const cam = { zoom: 8, x: 0, y: 0, grid: true, onion: false, sheet: false };
const drag = { on: false, pan: false, stroke: null, before: null, path: null, outline: null, tiles: null, from: null, to: null, px: 0, py: 0 };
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
  markSwatches();
}
function markSwatches() {
  for (const node of $("swatches").querySelectorAll(".sw")) {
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
    for (const colour of extra) box.append(swatch(opaque(colour)));
  }
  markSwatches();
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
  markCells();
  showFrameButtons();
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
  const loading = [];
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
      const row = el("div", "layer" + (layer.name === doc.layer ? " on" : "") + (layer.isVisible ? "" : " off"));
      const eye = control("eye", layer.isVisible ? "o" : "-", "eye\n" + layer.name, (layer.isVisible ? "Hide " : "Show ") + layer.name);
      eye.title = layer.isVisible ? "Hide this layer" : "Show this layer";
      eye.onclick = (event) => { event.stopPropagation(); layerAction({ action: "visible", layer: layer.name, value: !layer.isVisible }); };
      const up = control("nudge", "^", "up\n" + layer.name, "Move " + layer.name + " up");
      const down = control("nudge", "v", "down\n" + layer.name, "Move " + layer.name + " down");
      up.title = "Move up"; down.title = "Move down";
      // A position is counted among the top-level entries, groups included, which is how
      // the server counts it. A layer inside a group is reordered in Aseprite.
      up.onclick = (event) => { event.stopPropagation(); layerAction({ action: "move", layer: layer.name, value: Math.min(doc.layers.length, layer.stackIndex + 1) }); };
      down.onclick = (event) => { event.stopPropagation(); layerAction({ action: "move", layer: layer.name, value: Math.max(1, layer.stackIndex - 1) }); };
      const name = control("name", layer.name, "name\n" + layer.name, "Draw on " + layer.name);
      name.title = "Draw on this layer";
      name.setAttribute("aria-pressed", String(layer.name === doc.layer));
      row.append(eye, name, el("small", "", Math.round(layer.opacity / 2.55) + "%"));
      if (!layer.nested) row.append(up, down);
      row.onclick = () => { doc.layer = layer.name; showInspector(info); toast("Drawing on " + layer.name); };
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
  // The same sprite at a new size (cropped, scaled, rotated, by hand or by Claude): a box
  // selected on the old canvas would mask the wrong pixels, and the view was fitted to
  // the old size, so both start again as for a sprite just opened.
  const resized = same && (doc.w !== info.width || doc.h !== info.height);
  if (resized) { sel.rect = null; sel.moving = null; }
  doc.file = file; doc.w = info.width; doc.h = info.height;
  doc.frames = info.frames || [{ duration: 0.1 }];
  doc.layers = info.layers || [];
  doc.palette = info.palette || [];
  doc.mode = info.colorMode || "";
  doc.tags = info.tags || [];
  if (!same) { doc.entry = -1; doc.tag = null; }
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
  if (!same || resized) fit();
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
// After a change the sprite is read again, but only if it is still the one on the stage:
// the change was made to the file it was asked for, whatever the stage shows now.
async function reopen(file) { if (doc.file === file) await open(file, true); }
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
  const outlining = drag.on && pen.tool === "lasso" && !sel.moving && drag.outline;
  if (outlining) box2 = null;
  if (sel.moving && sel.rect) {       // the area being carried, shown where it would land
    const r = sel.rect, m = sel.moving;
    vctx.globalAlpha = 0.85;
    if (m.picture) vctx.drawImage(m.picture, o.x + (r.x + m.dx) * z, o.y + (r.y + m.dy) * z, r.w * z, r.h * z);
    else vctx.drawImage(doc.buf, r.x, r.y, r.w, r.h, o.x + (r.x + m.dx) * z, o.y + (r.y + m.dy) * z, r.w * z, r.h * z);
    vctx.globalAlpha = 1;
    box2 = Object.assign({}, r, { x: r.x + m.dx, y: r.y + m.dy });
  }
  const tiled = tileLayer();
  if (tiled && tiled.tileWidth * z >= 4 && tiled.tileHeight * z >= 4) {   // the tile grid
    vctx.strokeStyle = "#ffb45499"; vctx.lineWidth = 1; vctx.beginPath();
    for (let x = tiled.tileWidth; x < doc.w; x += tiled.tileWidth) { vctx.moveTo(o.x + x * z + 0.5, o.y); vctx.lineTo(o.x + x * z + 0.5, o.y + h); }
    for (let y = tiled.tileHeight; y < doc.h; y += tiled.tileHeight) { vctx.moveTo(o.x, o.y + y * z + 0.5); vctx.lineTo(o.x + w, o.y + y * z + 0.5); }
    vctx.stroke();
  }
  if (cam.grid && z >= 6) {
    vctx.strokeStyle = "#0c0f2255"; vctx.lineWidth = 1; vctx.beginPath();
    for (let x = 1; x < doc.w; x++) { vctx.moveTo(o.x + x * z + 0.5, o.y); vctx.lineTo(o.x + x * z + 0.5, o.y + h); }
    for (let y = 1; y < doc.h; y++) { vctx.moveTo(o.x, o.y + y * z + 0.5); vctx.lineTo(o.x + w, o.y + y * z + 0.5); }
    vctx.stroke();
  }
  vctx.strokeStyle = "#a595ff66"; vctx.lineWidth = 1; vctx.strokeRect(o.x - 0.5, o.y - 0.5, w + 1, h + 1);
  if (box2 || outlining) {
    // A box is outlined just inside its pixels; a free-form selection along the edges
    // between selected and unselected pixels; an outline being drawn through the centres
    // of the pixels the pointer passed, closed back to where it started.
    const edge = new Path2D();
    if (outlining) {
      drag.outline.forEach(([x, y], index) => edge[index ? "lineTo" : "moveTo"](o.x + (x + 0.5) * z, o.y + (y + 0.5) * z));
      edge.closePath();
    } else if (box2.mask) maskEdges(edge, box2, o, z);
    else edge.rect(o.x + box2.x * z + 0.5, o.y + box2.y * z + 0.5, box2.w * z - 1, box2.h * z - 1);
    vctx.setLineDash([4, 3]);
    vctx.strokeStyle = "#0c0f22"; vctx.stroke(edge);
    vctx.lineDashOffset = 3.5;
    vctx.strokeStyle = "#ffb454"; vctx.stroke(edge);
    vctx.setLineDash([]); vctx.lineDashOffset = 0;
  }
  $("zoom").textContent = z * 100 + "%";
  showSelectionButtons();
}
// Every side of a selected pixel that faces an unselected one, as a line on the stage.
function maskEdges(path, box, o, z) {
  const on = (x, y) => y >= 0 && x >= 0 && y < box.h && x < box.w && box.mask[y][x];
  const side = (x0, y0, x1, y1) => { path.moveTo(o.x + x0 * z + 0.5, o.y + y0 * z + 0.5); path.lineTo(o.x + x1 * z + 0.5, o.y + y1 * z + 0.5); };
  for (let y = 0; y < box.h; y++) for (let x = 0; x < box.w; x++) {
    if (!on(x, y)) continue;
    const px = box.x + x, py = box.y + y;
    if (!on(x, y - 1)) side(px, py, px + 1, py);
    if (!on(x, y + 1)) side(px, py + 1, px + 1, py + 1);
    if (!on(x - 1, y)) side(px, py, px, py + 1);
    if (!on(x + 1, y)) side(px + 1, py, px + 1, py + 1);
  }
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
  $("check").setAttribute("aria-pressed", String(cam.sheet));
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
// An ellipse fitted to the box: a pixel is in when its centre is inside the curve. An
// ellipse meets its box only at the middle of each side, so with three or more pixels
// each way the four corners are out, which the centre test alone lets in for a 3x3 box
// (it drew a square). With two or fewer either way the box is all there is, as in
// Aseprite. Up to 4 x 4 this is pixel for pixel what Aseprite's own ellipse tool draws.
function ellipseInside(r) {
  const cx = r.x + r.w / 2, cy = r.y + r.h / 2, rx = r.w / 2, ry = r.h / 2;
  const x1 = r.x + r.w - 1, y1 = r.y + r.h - 1, round = r.w > 2 && r.h > 2;
  return (x, y) => !(round && (x === r.x || x === x1) && (y === r.y || y === y1)) &&
    ((x + 0.5 - cx) / rx) ** 2 + ((y + 0.5 - cy) / ry) ** 2 <= 1;
}
function shape(a, b) {
  if (pen.tool === "line") return line(a, b);
  const r = boxOf(a, b), x1 = r.x + r.w - 1, y1 = r.y + r.h - 1;
  const inside = pen.tool === "ellipse" ? ellipseInside(r) : () => true;
  const points = [];
  for (let y = r.y; y <= y1; y++) for (let x = r.x; x <= x1; x++) {
    if (!inside(x, y)) continue;
    const edge = x === r.x || x === x1 || y === r.y || y === y1 ||
                 !inside(x - 1, y) || !inside(x + 1, y) || !inside(x, y - 1) || !inside(x, y + 1);
    if (pen.solid || edge) points.push([x, y]);
  }
  return points;
}
// Whether a pixel is selected, or true when nothing is: a selection is a mask.
function inSelection(x, y) {
  const r = sel.rect;
  if (!r) return true;
  if (x < r.x || y < r.y || x >= r.x + r.w || y >= r.y + r.h) return false;
  return !r.mask || r.mask[y - r.y][x - r.x];
}
function allowed(x, y) {
  if (!inSelection(x, y)) return false;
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
    const hueGap = Math.min(Math.abs(h - h2), 360 - Math.abs(h - h2));
    const grey = s <= 0.12, grey2 = s2 <= 0.12;
    if (grey !== grey2) continue;                          // a grey steps to greys, a colour to colours
    if (!grey && hueGap > 50) continue;                    // a different material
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
  const seen = new Uint8Array(doc.w * doc.h);
  const stack = [[start.x, start.y]], area = [];
  while (stack.length) {
    const [x, y] = stack.pop();
    if (x < 0 || y < 0 || x >= doc.w || y >= doc.h || !inSelection(x, y) || seen[y * doc.w + x] || !same(at(x, y))) continue;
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
const SELECTION_CAP = 65536;      // the most /api/pixels reads back; a selection is never larger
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
  const where = target || targetNow();
  waiting += 1;
  queued(() => store(stroke, where));
}
// The write itself, made from inside the write line; whoever queued it counted it in
// `waiting`. `saved` runs only once the server has taken the write, so page state that
// rests on it (where the selection is) never gets ahead of the file.
async function store(stroke, where, saved) {
  const pixels = [...stroke.entries()].map(([key, colour]) => { const [x, y] = key.split(",").map(Number); return { x, y, color: colour }; });
  const done = await call("/api/edit", Object.assign({ pixels }, where));
  waiting -= 1;
  doc.version += 1; doc.cache.clear();
  if (!done.ok) toast("That stroke was not saved. " + done.error, true);
  // A stroke is a new change, so whatever was undone before it can no longer be redone.
  else { $("undo").disabled = false; $("redo").disabled = true; if (saved) saved(); }
  if (where.file !== doc.file) return;
  for (const cell of $("frames").children) if (Number(cell.dataset.frame) === where.frame) cell.firstElementChild.src = previewUrl(where.file, where.frame);
  // The stage shows every layer together, and the stroke went onto one of them, so
  // once nothing else is on its way the frame is read back from the file.
  if (waiting === 0 && where.frame === doc.frame) await showFrame(doc.frame);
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
  const tiled = tileLayer();
  if (tiled) { tileDown(event, tiled); return; }
  if (event.button !== 0) return;
  const point = spot(event);
  if (pen.tool === "picker" || event.altKey) { pick(point); return; }
  if (!canEdit()) { if (app.busy) toast("Claude is drawing. Stop the turn or wait for it."); return; }
  drag.on = true; drag.pan = false; drag.stroke = new Map(); drag.before = new Map(); drag.path = [];
  drag.from = point; drag.to = point; drag.lighter = event.shiftKey;
  if (SELECTING.includes(pen.tool)) {
    const r = sel.rect;
    sel.moving = r && inSelection(point.x, point.y) ? { dx: 0, dy: 0, picture: r.mask ? liftedPicture(r) : null } : null;
    if (!sel.moving) sel.rect = null;
    drag.outline = pen.tool === "lasso" && !sel.moving ? [[point.x, point.y]] : null;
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
  } else if (FREEHAND.includes(pen.tool)) {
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
  if (drag.tiles) {
    const stamp = drag.tiles;
    drag.tiles = null; drag.from = null; drag.to = null;
    sendTiles(stamp);
    return;
  }
  if (SELECTING.includes(pen.tool)) {
    const from = drag.from, to = drag.to, moving = sel.moving, outline = drag.outline;
    drag.stroke = null; drag.before = null; drag.from = null; drag.to = null; drag.outline = null; sel.moving = null;
    if (moving) { if (moving.dx || moving.dy) moveSelection(moving.dx, moving.dy); else draw(); return; }
    if (outline) sel.rect = outlineSelection(outline);
    else {
      const r = boxOf(from, to);
      sel.rect = r.w > 1 || r.h > 1 ? onCanvas(r) : null;
    }
    draw();
    return;
  }
  if (SHAPES.includes(pen.tool)) for (const [x, y] of shape(drag.from, drag.to)) dab(x, y, pen.ink);
  const stroke = drag.stroke;
  drag.stroke = null; drag.before = null; drag.from = null; drag.to = null;
  draw();
  commit(stroke);
}
// The pointer is captured on pointerdown, so a release outside the canvas still ends here.
view.addEventListener("pointerup", endStroke);
view.addEventListener("pointercancel", endStroke);
view.addEventListener("wheel", (event) => {
  event.preventDefault();
  const box = view.getBoundingClientRect();
  stepZoom(event.deltaY < 0 ? 1 : -1, { x: event.clientX - box.left, y: event.clientY - box.top });
}, { passive: false });
new ResizeObserver(draw).observe($("stage"));

// ---- the selection ---------------------------------------------------------------------
// What is selected is the active layer's own pixels inside the box, read from the file,
// so moving a shape does not drag along what other layers show through it.
// Only ever called from inside the write line, so the file already holds every write
// queued before this one and none queued after it. (Waiting on `saving` here instead would
// wait on the job doing the reading, which never finishes.)
async function readSelected(target, r) {
  const query = new URLSearchParams({ file: target.file, frame: String(target.frame), layer: target.layer, x: String(r.x), y: String(r.y), w: String(r.w), h: String(r.h) });
  const got = await call("/api/pixels?" + query);
  if (!got.ok) { toast(got.error, true); return null; }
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
function lineWrite(target, plan) {
  waiting += 1;
  return queued(async () => {
    let todo = null;
    try { todo = await plan(); } finally { if (!todo || !todo.pixels.size || todo.pixels.size > EDIT_CAP) waiting -= 1; }
    if (!todo) { draw(); return; }
    const pixels = todo.pixels;
    if (!pixels.size) { if (todo.saved) todo.saved(); draw(); return; }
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
    await store(pixels, target, todo.saved);
  });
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
// Written the way a stroke is: the selected pixels are read from the layer, erased, and
// put down again changed, all in one write, so it is one undo step and Claude hears of it.
// The read and the write are one job in the write line (see lineWrite), and the selection
// moves only once the server has taken the write. `how` is as reshape takes it. A move
// keeps what is left on the canvas; any other change that would carry selected pixels off
// the canvas, where they would be lost, is not made.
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
    const { to, pixels } = changed(rows, r, change);
    if (!moving && !fitsCanvas(to)) {
      toast("Changed that way, the selection would not fit on the canvas, so nothing was changed. Move it in from the edge, or make it smaller.", true);
      return null;
    }
    return { pixels, saved: () => { if (sel.rect === r) changedSelection(r, moving ? clipped(to) : to); } };
  });
}
function moveSelection(dx, dy) { return changeSelection({ dx, dy }); }
function turnSelection(how) { return changeSelection(how); }
// A tilemap layer has no pixels for a selection to change.
function pixelLayer() {
  if (!tileLayer()) return true;
  toast("This is a tilemap layer, which holds tiles rather than pixels. Choose a pixel layer to change the selected pixels.");
  return false;
}
function eraseSelection() {
  if (!sel.rect || !canEdit() || !pixelLayer()) return Promise.resolve();
  const asked = sel.rect;
  return lineWrite(targetNow(), () => {
    const r = stillSelected(asked), pixels = new Map();
    if (!r) return null;
    for (let y = r.y; y < r.y + r.h; y++) for (let x = r.x; x < r.x + r.w; x++) if (!r.mask || r.mask[y - r.y][x - r.x]) pixels.set(x + "," + y, ERASE);
    return { pixels };
  });
}
// A read in the write line, like a change's, so a copy made while a turn is on its way
// takes the turned pixels from where the turn left them.
function copySelection() {
  if (!sel.rect || !doc.layer) return Promise.resolve();
  const asked = sel.rect, target = targetNow();
  return queued(async () => {
    const r = stillSelected(asked);
    if (!r) return;
    const rows = await readSelected(target, r);
    if (rows) { sel.clip = { rows: masked(rows, r.mask), mask: r.mask || null, x: r.x, y: r.y }; toast("Copied"); }
  });
}
// A paste goes where the selection it was asked on is when its turn comes (or, asked with
// none, where the copy came from), and the pasted pixels become the selection once the
// server has them.
function pasteSelection() {
  if (!sel.clip || !canEdit() || !pixelLayer()) return Promise.resolve();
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
  });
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
  const layer = leaves(doc.layers).find((entry) => entry.name === doc.layer);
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
  const key = doc.file + "|" + layer.name + "|" + doc.version;
  if (tiles.stripKey === key) return tiles.strip;
  const reply = await api("/api/tileset?" + new URLSearchParams({ file: doc.file, layer: layer.name }));
  if (!reply.ok) { toast((await reply.json().catch(() => ({}))).error || "The tiles could not be read.", true); return null; }
  const bitmap = await createImageBitmap(await reply.blob());
  if (key !== doc.file + "|" + layer.name + "|" + doc.version) return bitmap;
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
  if (!now || now.name !== layer.name) return;      // another layer was chosen meanwhile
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
}
function pickStripTile(index) {
  const layer = tileLayer();
  if (!layer || index < 0 || index >= layer.tileCount) return;
  tiles.pick = index;
  showTiles();
}
// The pixel tools are switched off on a tilemap layer, each saying why.
function showTileMode(layer) {
  for (const button of document.querySelectorAll(".tool[data-tool]")) {
    if (button.dataset.title === undefined) button.dataset.title = button.title;
    const off = Boolean(layer) && !TILE_TOOLS.includes(button.dataset.tool);
    button.disabled = off;
    button.title = off ? TILE_REASON : button.dataset.title;
  }
  if (layer && !TILE_TOOLS.includes(pen.tool)) setTool("pencil");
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
}
function tileDown(event, layer) {
  if (event.button !== 0 && event.button !== 2) return;
  const point = spot(event);
  if (event.button === 0 && (pen.tool === "picker" || event.altKey)) { pickTile(point, layer); return; }
  if (!canEdit()) { if (app.busy) toast("Claude is drawing. Stop the turn or wait for it."); return; }
  if (event.button === 0 && !["pencil", "eraser"].includes(pen.tool)) { toast(TILE_REASON); return; }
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
  const where = t.target, body = { file: where.file, frame: where.frame, layer: t.layer.name, cells: tileCells(t.cells, t.index, t.flips) };
  waiting += 1;
  queued(async () => {
    const done = await call("/api/tiles", body);
    waiting -= 1;
    const had = tiles.stripKey === where.file + "|" + t.layer.name + "|" + doc.version;
    doc.version += 1; doc.cache.clear();
    // Placing tiles changes none of them, so the strip shown is still the tileset.
    if (had) tiles.stripKey = where.file + "|" + t.layer.name + "|" + doc.version;
    if (!done.ok) toast("Those tiles were not placed. " + done.error, true);
    else {
      $("undo").disabled = false; $("redo").disabled = true;
      const said = parsed(done.text);
      if (said && said.skipped) toast(said.skipped + (said.skipped === 1 ? " cell was" : " cells were") + " outside the tilemap and left as they were.", true);
    }
    if (where.file !== doc.file) return;
    for (const cell of $("frames").children) if (Number(cell.dataset.frame) === where.frame) cell.firstElementChild.src = previewUrl(where.file, where.frame);
    if (waiting === 0 && where.frame === doc.frame) await showFrame(doc.frame);
  });
}
async function pickTile(point, layer) {
  const cell = cellAt(point, layer, doc.w, doc.h);
  if (!cell) return;
  await saving;
  const got = await call("/api/tilemap?" + new URLSearchParams({ file: doc.file, layer: layer.name, frame: String(doc.frame), column: String(cell.column), row: String(cell.row) }));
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
    const rows = await readSelected(target, r);
    return rows && call("/api/tile/new", { file: target.file, frame: target.frame, layer: into.name, rows });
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
const SELECTING = ["select", "lasso"];
const TOOL_NAMES = { pencil: "Pencil", eraser: "Eraser", fill: "Fill", line: "Line", rect: "Rectangle", ellipse: "Ellipse",
                     shade: "Shade (Shift for lighter)", select: "Select", lasso: "Lasso select", picker: "Colour picker", hand: "Move the view" };
function setTool(tool) {
  if (tileLayer() && !TILE_TOOLS.includes(tool)) { toast(TILE_REASON); return; }
  pen.tool = tool;
  for (const button of document.querySelectorAll(".tool[data-tool]")) {
    button.classList.toggle("on", button.dataset.tool === tool);
    button.setAttribute("aria-pressed", String(button.dataset.tool === tool));
  }
  for (const [id, on] of [["mirror", pen.mirror], ["solid", pen.solid], ["dither", pen.dither], ["perfect", pen.perfect]]) {
    $(id).classList.toggle("on", on);
    $(id).setAttribute("aria-pressed", String(on));
  }
  const extras = [pen.mirror && "mirrored", pen.solid && "filled", pen.dither && "dithered"].filter(Boolean);
  $("toolname").textContent = TOOL_NAMES[tool] + (extras.length ? ", " + extras.join(", ") : "");
  const tiled = tileLayer();
  if (tiled) $("toolname").textContent = { pencil: "Place tiles", eraser: "Clear tiles", picker: "Pick a cell's tile", hand: TOOL_NAMES.hand }[tool] + " on " + tiled.name;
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
    case "review_cost": add(el("div", "msg note", "Review pass " + event.number + " cost about $" + Number(event.cost || 0).toFixed(2) + (event.rough ? " or more" : "") + " (an estimate)."), "note"); break;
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
  $("send").hidden = busy; $("stop").hidden = !busy;
  showSendable();
  $("input").disabled = busy; $("reset").disabled = busy;
  $("stage").classList.toggle("busy", busy);
  for (const id of ["undo", "redo", "addframe", "dupframe", "newsprite", "model", "effort", "attach", "review"]) $(id).disabled = busy || (id === "undo" && !(app.state && app.state.can_undo)) || (id === "redo" && !(app.state && app.state.can_redo));
  showFrameButtons();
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
  fillSelect($("model"), state.models, state.model);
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
async function layerAction(change, done, target) {
  target = target || { file: doc.file, frame: doc.frame };
  if (!target.file) return;
  if (await manual("/api/layer", Object.assign({ file: target.file, frame: target.frame }, change), done)) await reopen(target.file);
}
function typing(event) { return /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName) || document.querySelector("dialog[open]"); }
async function manual(path, body, done) {
  const result = await queued(() => call(path, body));
  if (!result.ok) { toast(result.error, true); return null; }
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
  let moved = await queued(() => call("/api/" + kind, {}));
  if (!moved.ok && moved.outside) {
    if (!window.confirm(moved.error + " Go ahead?")) return;
    moved = await queued(() => call("/api/" + kind, { force: true }));
  }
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
$("reset").onclick = async () => { const done = await queued(() => call("/api/reset", {})); if (done.ok) { await replay(); await refresh(); } else toast(done.error, true); };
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
  const done = await queued(() => call("/api/conversation/" + action, body));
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
$("mirror").onclick = () => { pen.mirror = !pen.mirror; setTool(pen.tool); };
$("solid").onclick = () => { pen.solid = !pen.solid; setTool(pen.tool); };
$("dither").onclick = () => { pen.dither = !pen.dither; setTool(pen.tool); };
$("perfect").onclick = () => { pen.perfect = !pen.perfect; setTool(pen.tool); };
$("addlayer").onclick = async () => {
  if (!doc.file) return;
  const target = { file: doc.file, frame: doc.frame };
  const name = await ask("Add a layer", "Layer name", "Layer " + (doc.layers.length + 1));
  if (name) await layerAction({ action: "add", name }, "Layer added", target);
};
$("duplayer").onclick = () => doc.layer && layerAction({ action: "duplicate", layer: doc.layer }, "Layer duplicated");
$("renlayer").onclick = async () => {
  if (!doc.file || !doc.layer) return;
  const target = { file: doc.file }, was = doc.layer;
  const name = await ask("Rename the layer", "New name", was);
  if (!name || name === was) return;
  if (!await manual("/api/layer", { file: target.file, action: "rename", layer: was, name })) return;
  if (doc.file === target.file && doc.layer === was) doc.layer = name;
  await reopen(target.file);
};
$("clearlayer").onclick = () => doc.layer && layerAction({ action: "clear", layer: doc.layer }, "Layer cleared on this frame");
$("dellayer").onclick = () => { if (doc.layer && window.confirm("Delete the layer " + doc.layer + "? Undo brings it back.")) layerAction({ action: "remove", layer: doc.layer }, "Layer deleted"); };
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
  $("swapfrom").value = pen.ink; $("swapto").value = pen.last;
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
// size; open() sees that, drops the selection and fits the view again. A flip or a turn
// of the same size moves the art out from under the selection all the same, so it goes.
async function transformSprite(change, done, file) {
  const target = { file: file || doc.file };
  if (!target.file) return;
  stopPlaying();
  if (!await manual("/api/transform", Object.assign({ file: target.file }, change), done)) return;
  if (doc.file === target.file) { sel.rect = null; sel.moving = null; }
  await reopen(target.file);
}
function showSelectionButtons() {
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
// The right button erases a cell, so its menu does not open over a tilemap layer.
view.addEventListener("contextmenu", (event) => { if (tileLayer()) event.preventDefault(); });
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
$("size").onchange = (event) => { pen.size = clamp(Number(event.target.value) || 1, 1, 8); event.target.value = pen.size; };
$("grid").onclick = () => { cam.grid = !cam.grid; $("grid").classList.toggle("on", cam.grid); $("grid").setAttribute("aria-pressed", String(cam.grid)); draw(); };
$("onion").onclick = () => { cam.onion = !cam.onion; $("onion").classList.toggle("on", cam.onion); $("onion").setAttribute("aria-pressed", String(cam.onion)); showFrame(doc.frame); };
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
  const tools = { b: "pencil", e: "eraser", g: "fill", l: "line", r: "rect", c: "ellipse", d: "shade", s: "select", q: "lasso", i: "picker", h: "hand" };
  const key = event.key.toLowerCase();
  // Shift+H and Shift+V flip what is selected, as in Aseprite.
  if (event.shiftKey && sel.rect && (key === "h" || key === "v")) { turnSelection(key); return; }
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
  // The first thing a new person has to do, so it is where the focus starts.
  if (!state.key.source && state.key.can_store) $("key").focus();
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
