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

import base64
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
const [, , scriptPath, scenarioPath, markupPath] = process.argv;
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
      // A control the page clicks (`$("solid").click()`) runs the handler it was given.
      if (key === "click") {
        return () => {
          const fn = store.get("onclick");
          if (typeof fn === "function") fn.call(self, { target: self });
        };
      }
      if (key === Symbol.toPrimitive) return (hint) => (hint === "string" ? "" : 0);
      if (key === Symbol.iterator) return function* () {};
      if (key === "length") return 0;
      if (key === "children") return [];
      // A flag and a class list are what a real element has: `hidden` is false until it is
      // set, and a class that was toggled on is there to be asked about.
      if (key === "hidden") return false;
      if (key === "classList") {
        if (!store.has("__classes")) {
          const names = new Set();
          store.set("__classes", {
            add: (...n) => n.forEach((x) => names.add(x)),
            remove: (...n) => n.forEach((x) => names.delete(x)),
            contains: (n) => names.has(n),
            toggle: (n, force) => {
              const on = force === undefined ? !names.has(n) : Boolean(force);
              if (on) names.add(n); else names.delete(n);
              return on;
            },
          });
        }
        return store.get("__classes");
      }
      if (key === "style" || key === "dataset") return stub();
      return stub();
    },
    set(_, key, value) { store.set(key, value); return true; },
    apply() { return stub(); },
    construct() { return stub(); },
  });
  return self;
}

// The screen's frames. A callback asked for with requestAnimationFrame is queued, and runs
// when the scenario settles (a browser would run it before showing the next frame), so
// every scenario that draws also paints. A frame that throws is kept, and fails the
// scenario at the next settle or at its end: a painting error is never swallowed.
const frames = new Map();
let nextFrame = 1;
const frameErrors = [];
function runFrames() {
  const batch = [...frames.values()];
  frames.clear();                   // asked for during a frame, a frame runs on the next round
  for (const fn of batch) {
    try { fn(0); } catch (problem) { frameErrors.push(problem); }
  }
}
function checkFrames() {
  if (frameErrors.length) { const first = frameErrors[0]; frameErrors.length = 0; throw first; }
}
const requests = [];     // every fetch: { path, method, body }
const timers = new Map(); // pending fake timers: id -> { fn, ms }
let nextTimer = 1;
const routes = [];       // [prefix, handler(request) -> {status, body} | Promise of it]
const elements = new Map();   // one stub per id, so `$("view")` is the same element each time
const handlers = new Map();   // id -> { type: [fn] } from addEventListener
// What the page's own markup starts hidden, so `hidden` reads as it would in a browser.
const startsHidden = new Set();
for (const [tag] of fs.readFileSync(markupPath, "utf8").matchAll(/<[a-z][^>]*>/gi)) {
  const id = /\sid="([^"]+)"/.exec(tag);
  if (id && /\shidden(\s|>|=|\/)/.test(tag)) startsHidden.add(id[1]);
}
function element(id) {
  if (!elements.has(id)) {
    const listeners = {};
    handlers.set(id, listeners);
    elements.set(id, stub(listeners));
    if (startsHidden.has(id)) elements.get(id).hidden = true;
  }
  return elements.get(id);
}

// ---- a recording 2D context -----------------------------------------------------------
// The default canvas context is a stub: every call is accepted and nothing is kept, so a
// paint that draws the wrong thing, or the right thing in the wrong place, passes. A test
// that cares makes a recorder (`T.context()`), paints into it (`paint(ctx)`), and reads
// `ctx.log`: one entry per call, in order, each with the transform in force after it (`m`,
// as [a, b, c, d, e, f]), the global alpha and the fill and stroke styles. A draw (drawImage,
// fillRect, clearRect, strokeRect, putImageData) also says where it landed on the canvas:
// `quad`, its four corners in device pixels, and `box`, the bounding box of those. An
// image is kept by reference (`image`) and named by `T.named` (else "?"), so a test can
// say "the float, then the layers above" without comparing pixels. `T.pixelBox(entry, x,
// y)` is where pixel (x, y) of the image an entry drew (a drawImage, or a fill with an
// image pattern) landed. Nothing here changes what an existing test sees: the page's own
// contexts are still stubs unless a scenario asks otherwise (`T.realCanvases()`).
const names = new WeakMap();
let unnamed = 0;
function nameOf(thing) {
  if (thing === null || thing === undefined) return String(thing);
  if (typeof thing !== "object" && typeof thing !== "function") return String(thing);
  return names.get(thing) || "?";
}
const IDENTITY = [1, 0, 0, 1, 0, 0];
function multiply(m, n) {          // m then n, as the canvas composes: m * n
  return [m[0] * n[0] + m[2] * n[1], m[1] * n[0] + m[3] * n[1],
          m[0] * n[2] + m[2] * n[3], m[1] * n[2] + m[3] * n[3],
          m[0] * n[4] + m[2] * n[5] + m[4], m[1] * n[4] + m[3] * n[5] + m[5]];
}
function apply(m, x, y) { return [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]]; }
function quadOf(m, x, y, w, h) {
  return [apply(m, x, y), apply(m, x + w, y), apply(m, x + w, y + h), apply(m, x, y + h)];
}
function boxOf4(quad) {
  const xs = quad.map((p) => p[0]), ys = quad.map((p) => p[1]);
  const x = Math.min(...xs), y = Math.min(...ys);
  return { x, y, w: Math.max(...xs) - x, h: Math.max(...ys) - y };
}
function matrixOf(t) {             // a DOMMatrix-like { a..f } or six numbers
  if (t && typeof t === "object") return [t.a ?? 1, t.b ?? 0, t.c ?? 0, t.d ?? 1, t.e ?? 0, t.f ?? 0];
  return IDENTITY.slice();
}
// Pixels for a canvas that keeps them: RGBA bytes, sized to the canvas when first used and
// again whenever its size has changed (as assigning width or height clears a real one).
function pixelsOf(canvas) {
  if (!canvas || !canvas.keepsPixels) return null;
  const w = Math.max(0, Math.floor(+canvas.width || 0)), h = Math.max(0, Math.floor(+canvas.height || 0));
  if (!canvas.__px || canvas.__px.w !== w || canvas.__px.h !== h) {
    canvas.__px = { w, h, data: new Uint8ClampedArray(w * h * 4) };
  }
  return canvas.__px;
}
function invert(m) {
  const det = m[0] * m[3] - m[1] * m[2];
  if (!det) return null;
  return [m[3] / det, -m[1] / det, -m[2] / det, m[0] / det,
          (m[2] * m[5] - m[3] * m[4]) / det, (m[1] * m[4] - m[0] * m[5]) / det];
}
function hexBytes(colour) {
  const match = /^#([0-9a-f]{6})([0-9a-f]{2})?$/i.exec(String(colour));
  if (!match) return null;
  const n = parseInt(match[1], 16);
  return [n >> 16, (n >> 8) & 255, n & 255, match[2] ? parseInt(match[2], 16) : 255];
}
// One source pixel onto one kept pixel: source-over, destination-out or copy, at `alpha`,
// on straight (not premultiplied) bytes, rounded. Another operation is not modelled and
// writes nothing, so a test relying on it fails rather than passes on a guess.
function blendInto(data, at, src, alpha, operation) {
  const sa = (src[3] / 255) * alpha, da = data[at + 3] / 255;
  if (operation === "copy") { data.set([src[0], src[1], src[2], Math.round(sa * 255)], at); return; }
  if (operation === "destination-out") {
    data[at + 3] = Math.round(da * (1 - sa) * 255);
    if (!data[at + 3]) data.fill(0, at, at + 3);     // a canvas keeps no colour where nothing is
    return;
  }
  if (operation !== "source-over") return;
  const oa = sa + da * (1 - sa);
  if (oa <= 0) { data.fill(0, at, at + 4); return; }
  for (let k = 0; k < 3; k++) data[at + k] = Math.round((src[k] * sa + data[at + k] * da * (1 - sa)) / oa);
  data[at + 3] = Math.round(oa * 255);
}
// Whether a device point is inside every clip in force (each a box, or "path" for a clip
// the recorder cannot place, which keeps everything).
function insideClips(clips, x, y) {
  return clips.every((c) => c === "path" || (x >= c.x && y >= c.y && x < c.x + c.w && y < c.y + c.h));
}
function recorder(canvas) {
  let m = IDENTITY.slice();
  let clips = [];          // the clip in force: boxes in device pixels, each narrowing the last
  let path = [];           // the current path's rectangles, as boxes in device pixels
  const style = { fillStyle: "#000000", strokeStyle: "#000000", globalAlpha: 1, lineWidth: 1,
                  globalCompositeOperation: "source-over", imageSmoothingEnabled: true };
  const stack = [];
  const log = [];
  const styleName = (s) => (s && typeof s === "object" ? "pattern:" + nameOf(s.image) : s);
  const note = (op, args, extra) => {
    const entry = Object.assign({ op, args: args.map((a) => (a && typeof a === "object" ? nameOf(a) : a)),
      m: m.slice(), alpha: style.globalAlpha, fill: styleName(style.fillStyle),
      stroke: styleName(style.strokeStyle), composite: style.globalCompositeOperation,
      clip: clips.length ? clips.map((c) => (c === "path" ? c : Object.assign({}, c))) : null }, extra || {});
    if (style.fillStyle && typeof style.fillStyle === "object") entry.pattern = style.fillStyle;
    log.push(entry);
    return entry;
  };
  const where = (x, y, w, h) => { const quad = quadOf(m, x, y, w, h); return { quad, box: boxOf4(quad) }; };
  const own = {
    log, canvas,
    get recorder() { return true; },
    save() {
      stack.push({ m: m.slice(), style: Object.assign({}, style), clips: clips.slice() });
      note("save", []);
    },
    restore() {
      const top = stack.pop();
      if (top) { m = top.m; Object.assign(style, top.style); clips = top.clips; }
      note("restore", []);
    },
    // The path is modelled as far as rectangles go, which is what a clip to a box needs;
    // any other shape in it makes a clip that is recorded but keeps every pixel.
    beginPath() { path = []; note("beginPath", []); },
    rect(x, y, w, h) {
      path.push(boxOf4(quadOf(m, x, y, w, h)));
      note("rect", [x, y, w, h], where(x, y, w, h));
    },
    clip(...args) {
      if (args.length || path.length !== 1) clips.push("path");
      else clips.push(Object.assign({}, path[0]));
      note("clip", args);
    },
    translate(x, y) { m = multiply(m, [1, 0, 0, 1, x, y]); note("translate", [x, y]); },
    rotate(a) {
      const c = Math.cos(a), s = Math.sin(a);
      m = multiply(m, [c, s, -s, c, 0, 0]); note("rotate", [a]);
    },
    scale(x, y) { m = multiply(m, [x, 0, 0, y, 0, 0]); note("scale", [x, y]); },
    transform(a, b, c, d, e, f) {
      m = multiply(m, [a, b, c, d, e, f]); note("transform", [a, b, c, d, e, f]);
    },
    setTransform(...args) {
      m = args.length >= 6 ? args.slice(0, 6) : matrixOf(args[0]);
      note("setTransform", args.length >= 6 ? args.slice(0, 6) : [m.slice()]);
    },
    resetTransform() { m = IDENTITY.slice(); note("resetTransform", []); },
    getTransform() { const [a, b, c, d, e, f] = m; return { a, b, c, d, e, f }; },
    drawImage(image, ...rest) {
      let sx = 0, sy = 0, sw = +image.width || 0, sh = +image.height || 0, dx, dy, dw = sw, dh = sh;
      if (rest.length >= 8) [sx, sy, sw, sh, dx, dy, dw, dh] = rest;
      else if (rest.length >= 4) [dx, dy, dw, dh] = rest;
      else [dx, dy] = rest;
      const entry = note("drawImage", [image, ...rest], Object.assign({ image,
        source: { x: sx, y: sy, w: sw, h: sh },
        dest: { x: dx, y: dy, w: dw, h: dh } }, where(dx, dy, dw, dh)));
      // Between two canvases that keep pixels, the pixels are drawn too: each device pixel
      // whose centre the destination covers takes the nearest source pixel (smoothing off).
      const to = pixelsOf(canvas), from = image && image.keepsPixels ? pixelsOf(image) : null;
      if (!to || !from || !sw || !sh) return;
      const back = invert(multiply(m, [dw / sw, 0, 0, dh / sh, dx - sx * dw / sw, dy - sy * dh / sh]));
      if (!back) return;
      const b = entry.box;
      for (let y = Math.max(0, Math.floor(b.y)); y < Math.min(to.h, Math.ceil(b.y + b.h)); y++) {
        for (let x = Math.max(0, Math.floor(b.x)); x < Math.min(to.w, Math.ceil(b.x + b.w)); x++) {
          if (!insideClips(clips, x + 0.5, y + 0.5)) continue;
          const [u, v] = apply(back, x + 0.5, y + 0.5), i = Math.floor(u), j = Math.floor(v);
          if (i < sx || j < sy || i >= sx + sw || j >= sy + sh) continue;
          if (i < 0 || j < 0 || i >= from.w || j >= from.h) continue;
          const at = (j * from.w + i) * 4;
          blendInto(to.data, (y * to.w + x) * 4, from.data.subarray(at, at + 4), style.globalAlpha,
                    style.globalCompositeOperation);
        }
      }
    },
    fillRect(x, y, w, h) {
      const entry = note("fillRect", [x, y, w, h], where(x, y, w, h));
      const to = pixelsOf(canvas), fill = style.fillStyle;
      // A pattern of a canvas that keeps pixels (no repeat): each device pixel whose centre
      // the rectangle covers takes the nearest pattern pixel, through the pattern's own
      // transform and the context's.
      const image = fill && typeof fill === "object" ? fill.image : null;
      const from = image && image.keepsPixels ? pixelsOf(image) : null;
      if (to && from) {
        const back = invert(multiply(m, fill.transform)), b = entry.box;
        if (!back) return;
        for (let j = Math.max(0, Math.floor(b.y)); j < Math.min(to.h, Math.ceil(b.y + b.h)); j++) {
          for (let i = Math.max(0, Math.floor(b.x)); i < Math.min(to.w, Math.ceil(b.x + b.w)); i++) {
            if (!insideClips(clips, i + 0.5, j + 0.5)) continue;
            const [u, v] = apply(back, i + 0.5, j + 0.5), si = Math.floor(u), sj = Math.floor(v);
            if (si < 0 || sj < 0 || si >= from.w || sj >= from.h) continue;
            const at = (sj * from.w + si) * 4;
            blendInto(to.data, (j * to.w + i) * 4, from.data.subarray(at, at + 4), style.globalAlpha,
                      style.globalCompositeOperation);
          }
        }
        return;
      }
      const colour = hexBytes(fill);
      if (!to || !colour || m[1] || m[2]) return;       // a plain colour, not turned
      const b = entry.box;
      for (let j = Math.max(0, Math.round(b.y)); j < Math.min(to.h, Math.round(b.y + b.h)); j++) {
        for (let i = Math.max(0, Math.round(b.x)); i < Math.min(to.w, Math.round(b.x + b.w)); i++) {
          if (insideClips(clips, i + 0.5, j + 0.5)) {
            blendInto(to.data, (j * to.w + i) * 4, colour, style.globalAlpha, style.globalCompositeOperation);
          }
        }
      }
    },
    strokeRect(x, y, w, h) { note("strokeRect", [x, y, w, h], where(x, y, w, h)); },
    clearRect(x, y, w, h) {
      note("clearRect", [x, y, w, h], where(x, y, w, h));
      const px = pixelsOf(canvas);
      if (!px || m.some((v, i) => v !== IDENTITY[i])) return;      // only a plain clear is kept
      for (let j = Math.max(0, y); j < Math.min(px.h, y + h); j++)
        for (let i = Math.max(0, x); i < Math.min(px.w, x + w); i++) {
          px.data.fill(0, (j * px.w + i) * 4, (j * px.w + i) * 4 + 4);
        }
    },
    fill(...args) { note("fill", args); },
    stroke(...args) { note("stroke", args); },
    fillText(text, x, y) { note("fillText", [String(text), x, y], where(x, y, 0, 0)); },
    measureText: (text) => ({ width: String(text).length * 6 }),
    createPattern(image, repetition) {
      return { image, repetition, transform: IDENTITY.slice(),
               setTransform(t) { this.transform = matrixOf(t); } };
    },
    createImageData(w, h) {
      if (w && typeof w === "object") { h = w.height; w = w.width; }
      return { width: w, height: h, data: new Uint8ClampedArray(w * h * 4) };
    },
    getImageData(x, y, w, h) {
      const out = own.createImageData(w, h), px = pixelsOf(canvas);
      if (px) for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
        const sx = x + i, sy = y + j;
        if (sx < 0 || sy < 0 || sx >= px.w || sy >= px.h) continue;
        out.data.set(px.data.subarray((sy * px.w + sx) * 4, (sy * px.w + sx) * 4 + 4), (j * w + i) * 4);
      }
      return out;
    },
    putImageData(image, x, y) {
      // Not transformed, as in a browser: it writes device pixels.
      note("putImageData", [image, x, y], { image, quad: quadOf(IDENTITY, x, y, image.width, image.height),
        box: { x, y, w: image.width, h: image.height } });
      const px = pixelsOf(canvas);
      if (!px) return;
      for (let j = 0; j < image.height; j++) for (let i = 0; i < image.width; i++) {
        const tx = x + i, ty = y + j;
        if (tx < 0 || ty < 0 || tx >= px.w || ty >= px.h) continue;
        const from = (j * image.width + i) * 4;
        px.data.set(image.data.subarray(from, from + 4), (ty * px.w + tx) * 4);
      }
    },
  };
  return new Proxy(own, {
    get(target, key) {
      if (key in target) return target[key];
      if (key in style) return style[key];
      if (typeof key === "symbol" || key === "then") return undefined;
      // Anything else the page calls (beginPath, rect, arc, setLineDash) is logged by name
      // and does nothing, as the stub did.
      return (...args) => { note(String(key), args); return stub(); };
    },
    set(target, key, value) {
      if (key in style || !(key in target)) style[key] = value;
      else target[key] = value;
      return true;
    },
  });
}
// A canvas element that keeps its pixels and whose context records: what `T.realCanvases()`
// makes `document.createElement("canvas")` return. `colour(x, y)` reads one pixel back as
// "#rrggbbaa", or "" off the canvas.
function recordingCanvas(w = 0, h = 0) {
  const canvas = { tagName: "CANVAS", width: w, height: h, style: stub(), dataset: {}, keepsPixels: true };
  names.set(canvas, "canvas" + (++unnamed));
  let ctx = null;
  canvas.getContext = () => (ctx = ctx || recorder(canvas));
  canvas.colour = (x, y) => {
    const px = pixelsOf(canvas);
    if (x < 0 || y < 0 || x >= px.w || y >= px.h) return "";
    const i = (y * px.w + x) * 4;
    return "#" + [...px.data.subarray(i, i + 4)].map((n) => n.toString(16).padStart(2, "0")).join("");
  };
  return canvas;
}
// Where pixel (x, y) of the image an entry drew landed, as a box in device pixels: through
// a drawImage's source and destination rectangles, or a pattern fill's own transform, and
// then the context's transform. Null for an entry that drew no image.
function pixelBox(entry, x, y) {
  let toUser;
  if (entry.op === "drawImage") {
    const s = entry.source, d = entry.dest, kx = d.w / s.w, ky = d.h / s.h;
    toUser = [kx, 0, 0, ky, d.x - s.x * kx, d.y - s.y * ky];
  } else if (entry.pattern) {
    toUser = entry.pattern.transform;
  } else return null;
  return boxOf4(quadOf(multiply(entry.m, toUser), x, y, 1, 1));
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
    get: (target, key) => {
      if (key in target) return target[key];
      if (typeof key === "symbol" || BROWSER_DOCUMENT.has(key)) return stub();
      throw new ReferenceError("document." + String(key) + " is not something the page has");
    },
  }),
  Image: function () { return stub(); },
  requestAnimationFrame(fn) { const id = nextFrame++; frames.set(id, fn); return id; },
  cancelAnimationFrame(id) { frames.delete(id); },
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
  settle: async () => {
    for (let i = 0; i < 20; i++) { await new Promise((resolve) => setImmediate(resolve)); runFrames(); }
    checkFrames();
  },
  frames: () => frames.size,
  frame: () => { runFrames(); checkFrames(); },
  deferred: () => {
    let go;
    const promise = new Promise((resolve) => { go = resolve; });
    return { promise, go };
  },
  // The recording canvas (see `recorder`): a context to paint into, a canvas that keeps its
  // pixels, a name for a picture in the log, and where a picture's pixel landed.
  context: (canvas) => recorder(canvas || null),
  canvas: (w, h) => recordingCanvas(w, h),
  named: (thing, name) => { names.set(thing, name); return thing; },
  nameOf,
  pixelBox,
  at: (m, x, y) => apply(m, x, y),
  // From here on every canvas the page makes keeps its pixels and records what is drawn.
  realCanvases: () => {
    const make = sandbox.document.createElement;
    sandbox.document.createElement = (tag, ...rest) =>
      (String(tag).toLowerCase() === "canvas" ? recordingCanvas() : make(tag, ...rest));
  },
  },
};
// The page's global object refuses a read of anything the page does not really have: a name
// that is not declared by the page, not given by the harness and not one of the browser's
// own that the page uses throws, instead of reaching a stub or undefined. (The vm context
// itself cannot be a Proxy: its builtins, Math and Array, are looked up through it and
// would come back undefined. A bare unknown name is a ReferenceError already; this closes
// `window.name`, `globalThis.name` and `document.name`.)
const BROWSER_WINDOW = new Set(["confirm", "addEventListener", "removeEventListener", "devicePixelRatio",
  "history", "getSelection", "innerWidth", "innerHeight", "scrollTo"]);
const BROWSER_DOCUMENT = new Set(["querySelectorAll", "querySelector", "createElement", "createTextNode",
  "activeElement", "getElementById", "body", "addEventListener"]);
function strict(target, allowed, label) {
  return new Proxy(target, {
    get(t, key, receiver) {
      if (typeof key === "symbol" || key in t || allowed.has(key)) return Reflect.get(t, key, receiver);
      throw new ReferenceError(label + "." + key + " is not something the page has");
    },
  });
}
sandbox.window = strict(sandbox, BROWSER_WINDOW, "window");
sandbox.globalThis = sandbox.window;

const source = fs.readFileSync(scriptPath, "utf8");
// A second `function name` at the top level is legal in a script and silently replaces the
// first, so the page would run with the wrong one. Declarations at the left margin are the
// page's top level; none may be declared twice.
const declared = new Map();
for (const [, name] of source.matchAll(/^(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(/gm)) {
  declared.set(name, (declared.get(name) || 0) + 1);
}
const twice = [...declared].filter(([, count]) => count > 1).map(([name]) => name);
if (twice.length) throw new Error("top-level function declared more than once: " + twice.join(", "));
const context = vm.createContext(sandbox);
// The browser classes the page uses that a vm context lacks get a stub. Only these: any
// other `new Name(` that is not a builtin is a ReferenceError, as in a browser.
const BROWSER_CLASSES = ["Path2D", "ResizeObserver", "FileReader", "TextDecoder"];
for (const name of BROWSER_CLASSES) {
  if (vm.runInContext(`typeof ${name}`, context) === "undefined") {
    sandbox[name] = function () { return stub(); };
  }
}
for (const name of ["matchMedia", "getComputedStyle"]) sandbox[name] = () => stub();
// What the page decodes the split's pictures with: Node has the browser's own.
Object.assign(sandbox, { atob, Blob, Response, DecompressionStream });
new vm.Script(source, { filename: "studio.js" }).runInContext(context);

(async () => {
  await sandbox.T.settle();                // let start() run to its end
  sandbox.T.requests.length = 0;
  const run = new vm.Script("(async () => {" + scenario + "\n})()", { filename: "scenario.js" });
  const out = await run.runInContext(context);
  await sandbox.T.settle();                // the frames the last step asked for are painted too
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
    done = subprocess.run([node, str(harness), str(page), str(body), str(_STATIC / "index.html")],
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
doc.file = "a.aseprite"; doc.frame = 1; doc.layer = "#1"; doc.w = 64; doc.h = 64;
doc.layers = [{ name: "Tiles", isTilemap: true, tileWidth: 8, tileHeight: 8, tileCount: 4, stackIndex: 1 }];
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
         layer: body && body.layer, layerName: body && body.layer_name }};
""", tmp_path)

    assert seen["requests"] == 1
    assert seen["cells"] == sorted(cells)
    assert seen["tiles"] == [2] and seen["layer"] == "#1"      # the layer's address
    assert seen["layerName"] == "Tiles"                        # and its name, for the note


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
doc.layers = [{ name: "square", isTilemap: true, tileWidth: 8, tileHeight: 8, tileCount: 3, stackIndex: 1 },
              { name: "wide", isTilemap: true, tileWidth: 16, tileHeight: 8, tileCount: 3, stackIndex: 2 }];
T.route("/api/tileset", () => ({ status: 500, body: { error: "no strip in the fake" } }));
doc.layer = "#1";
tiles.flips = { x: true, y: false, d: true };
await showTiles();
const onSquare = { ...tiles.flips };
doc.layer = "#2";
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
  doc.celsOpaque = true;       // as the server says of a sprite whose cels are all at full strength
  doc.layers = layers || [{ name: "Layer 1", isVisible: true, opacity: 255, stackIndex: 1 }];
  // The page names the layer it draws on by its address (issue 305), and shows its name.
  const drawn = doc.layers[doc.layers.length - 1];
  doc.layer = "#" + drawn.stackIndex; doc.layerName = drawn.name;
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
      if (prop === "createPattern") return () => ({ setTransform() {} });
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
  return { status: p.get("layer") === "#2" ? 200 : 404, body: { rows } };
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
  sprite(8, 8, LAYERS); file = new Map([["#2", new Map(top || [])], ["#1", new Map()]]);
  lay.data = null; lay.target = null; lay.asking = ""; lay.token += 1; heldEdit = null; heldRead = null;
  T.requests.length = 0;
};
const held = (x, y) => {
  const L = layerFor(targetNow());
  return L ? colourIn(L.data, L.w, x, y) : "unknown";
};
const inFile = (x, y) => file.get("#2").get(x + "," + y) || ERASE;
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
doc.layer = "#1"; askLayer();
doc.layer = "#2"; askLayer();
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
  file.get("#2").set("2,2", "#0000ffff");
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
  sprite(8, 8, LAYERS); file = new Map([["#2", new Map()], ["#1", new Map()]]);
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
         file: [1, 2, 3].map((x) => file.get("#2").get(x + ",1")) };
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
doc.layer = "#1";
const otherLayer = known();
commit(new Map([["5,5", "#ff0000"]]), targetNow()); await drain();          // a write to Bottom
doc.layer = "#2";
return { otherFrame, backFrame, otherLayer, backAfterBottomWrite: known(), reads: reads() };
""", tmp_path)

    assert seen == {"otherFrame": False, "backFrame": True, "otherLayer": False,
                    "backAfterBottomWrite": True, "reads": 0}


def test_a_write_to_another_frame_of_the_layer_lets_it_go_since_the_two_may_share_a_cel(tmp_path):
    seen = _life("""
await ready();
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
commit(new Map([["5,5", "#ff0000"]]), { file: doc.file, frame: 2, layer: "#2" }); await drain();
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
    assert seen["boxes"] == [["#2", 5, 1], ["#2", 5, 1]]     # the box the stroke covers, not the sprite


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


@pytest.mark.parametrize("says", ["false", "undefined", "1", '"true"'])
def test_the_picture_stands_in_for_a_large_layer_only_when_the_server_says_every_cel_is_opaque(
        tmp_path, says):
    # Issue 307: a cel below full strength is not in the layer's pixels the way the stage
    # shows it, so anything but a plain `true` from the server is a no.
    seen = _run(_canvas("""
const canvas = sprite(300, 300);
doc.celsOpaque = SAYS;
canvas.ctx.fillStyle = "#808080"; canvas.ctx.fillRect(1, 1, 1, 1);
canvas.ctx.fillStyle = "#404040"; canvas.ctx.fillRect(3, 3, 1, 1);
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/pixels")).length;
doc.used = ["#808080", "#404040"];
doc.usedFor = doc.file + "|" + doc.frame + "|" + doc.version;
pen.tool = "shade";
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));
await T.settle();
return { edits: edits().length, reads: reads(), oneLayer: oneLayer() };
""".replace("SAYS", says)), tmp_path)

    assert seen == {"edits": 0, "reads": 0, "oneLayer": False}


def test_a_sprite_read_from_the_server_takes_the_cels_opaque_answer_literally(tmp_path):
    seen = _run(_canvas("""
const answers = [];
for (const said of [true, false, undefined, "true", 1]) {
  T.route("/api/sprite?", () => ({ status: 200, body: { width: 8, height: 8, frames: [{ duration: 0.1 }],
    layers: [{ name: "Layer 1", isVisible: true, opacity: 255, stackIndex: 1 }], colorMode: "rgb",
    palette: [], tags: [], cels_opaque: said } }));
  await openFile("b.aseprite", false);
  answers.push(doc.celsOpaque);
}
return answers;
"""), tmp_path)

    assert seen == [True, False, False, False, False]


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


# ---- canvas round, part 2: drawing tools and view aids -------------------------------------

_TOOLS = r"""
// Helpers for the drawing tools: a pointer event with a button or a key held, a key pressed
// with its modifiers, and a drag from one canvas pixel to another.
const mod = (event, held) => Object.assign(event, held);
const right = (x, y) => Object.assign(over(x, y), { button: 2 });
const press = (name, held) => onWindow("keydown", Object.assign({ key: name, target: { tagName: "CANVAS" },
  preventDefault() {}, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false }, held || {}));
const shifted = (name) => press(name, { shiftKey: true });
const drag3 = (a, b, held) => {
  fire("pointerdown", mod(over(...a), held));
  fire("pointermove", mod(over(...b), held));
  fire("pointerup", mod(over(...b), held));
};
const cells = (n) => written(n).map((s) => s.split("=")[0]);
const GRID = (w, h, f) => {
  const out = [];
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (f(x, y)) out.push(x + "," + y);
  return out;
};
"""


def _tools(body: str):
    return _canvas(_TOOLS + body)


def test_the_brushs_outline_under_the_pointer_writes_nothing_and_sends_nothing(tmp_path):
    seen = _run(_tools("""
const pic = sprite(16, 16);
pic.ctx.fillStyle = "#123456"; pic.ctx.fillRect(3, 3, 2, 2);
const before = GRID(16, 16, () => true).map((k) => pic.colour(...k.split(",").map(Number)));
pen.tool = "pencil"; pen.size = 5; pen.shape = "round"; pen.symmetry = "both";
const calls = { stroke: 0 };
const ctx = new Proxy({}, {
  get: (t, k) => (k in t ? t[k] : k === "measureText" ? () => ({ width: 10 })
    : () => { if (k === "stroke") calls.stroke += 1; }),
  set: (t, k, v) => { t[k] = v; return true; } });
for (let i = 0; i < 30; i++) {
  fire("pointermove", over(i % 16, (i * 3) % 16));
  paint(ctx);
}
fire("pointermove", over(7, 7));
const at77 = cursorPixels(hover.point).map(([x, y]) => x + "," + y).sort();
const after = GRID(16, 16, () => true).map((k) => pic.colour(...k.split(",").map(Number)));
await T.settle();
return {
  requests: T.requests.map((r) => r.path),
  same: JSON.stringify(before) === JSON.stringify(after),
  dragOn: drag.on, stroke: drag.stroke, lineJobs: lineJobs.length,
  outlined: calls.stroke > 0, at77: at77.length, hasCopy: at77.includes("8,8") && at77.includes("7,7"),
};
"""), tmp_path)

    assert seen == {"requests": [], "same": True, "dragOn": False, "stroke": None, "lineJobs": 0,
                    "outlined": True, "at77": 32, "hasCopy": True}


def test_the_right_button_draws_with_the_second_colour_and_the_picker_picks_into_it(tmp_path):
    seen = _run(_tools("""
const pic = sprite(12, 12);
pen.ink = "#ff0000"; pen.second = "#00ff00"; pen.perfect = false; pen.size = 1;
pen.symmetry = "off"; pen.dither = false;
const out = {};
pen.tool = "pencil";
fire("pointerdown", right(1, 1)); fire("pointermove", right(3, 1)); fire("pointerup", right(3, 1));
await T.settle();
out.pencilRight = written(0);
fire("pointerdown", over(1, 3)); fire("pointerup", over(1, 3));
await T.settle();
out.pencilLeft = written(1);
pen.tool = "rect";
fire("pointerdown", right(5, 5)); fire("pointermove", right(6, 6)); fire("pointerup", right(6, 6));
await T.settle();
out.rectRight = written(2);
pen.tool = "fill";                       // the first press waits for the layer to be read
fire("pointerdown", right(10, 10));
await T.settle();
fire("pointerdown", right(10, 10)); fire("pointerup", right(10, 10));
await T.settle();
out.fillColours = [...new Set(edits()[3].body.pixels.map((p) => p.color))];
pic.ctx.fillStyle = "#abcdef"; pic.ctx.fillRect(0, 11, 1, 1);
pen.tool = "picker";
fire("pointerdown", right(0, 11)); fire("pointerup", right(0, 11));
out.picked = { ink: pen.ink, second: pen.second };
key("x");
out.swapped = { ink: pen.ink, second: pen.second };
return out;
"""), tmp_path)

    assert seen == {
        "pencilRight": ["1,1=#00ff00", "2,1=#00ff00", "3,1=#00ff00"],
        "pencilLeft": ["1,3=#ff0000"],
        "rectRight": ["5,5=#00ff00", "5,6=#00ff00", "6,5=#00ff00", "6,6=#00ff00"],
        "fillColours": ["#00ff00"],
        "picked": {"ink": "#ff0000", "second": "#abcdef"},
        "swapped": {"ink": "#abcdef", "second": "#ff0000"},
    }


def test_the_wand_selects_by_the_fills_rules_and_delete_then_erases_exactly_its_pixels(tmp_path):
    seen = _run(_tools("""
const pic = sprite(10, 8);
const paint1 = (c, list) => {
  pic.ctx.fillStyle = c;
  for (const [x, y] of list) pic.ctx.fillRect(x, y, 1, 1);
};
// An L of red, a red pixel touching it only at a corner, a lone red pixel far away, and
// one pixel a step off red: in only with a tolerance.
paint1("#ff0000", [[1, 1], [1, 2], [1, 3], [2, 3], [3, 3], [4, 4], [8, 1]]);
paint1("#fe0000", [[0, 1]]);
pen.tool = "wand"; pen.sampleAll = false; pen.contiguous = true; pen.eight = false;
pen.tolerance = 0; pen.wandMode = "replace";
const shift = (e) => Object.assign(e, { shiftKey: true }), alt = (e) => Object.assign(e, { altKey: true });
const click = (e) => { fire("pointerdown", e); fire("pointerup", e); };
const selected = () => GRID(10, 8, (x, y) => sel.rect && selectedIn(sel.rect, x, y)).sort();
const out = {};
click(over(1, 1));                                       // the layer is read first
await T.settle();
out.beforeRead = selected();
click(over(1, 1));
out.replace = selected();
out.isMask = Boolean(sel.rect && sel.rect.mask);
click(shift(over(8, 1)));
out.added = selected();
click(alt(over(1, 1)));
out.subtracted = selected();
click(over(1, 1)); click(shift(over(8, 1)));
click(shift(alt(over(8, 1))));
out.intersected = selected();
pen.eight = true; click(over(1, 1)); out.eightWay = selected(); pen.eight = false;
pen.tolerance = 1; click(over(1, 1)); out.tolerance1 = selected(); pen.tolerance = 0;
pen.contiguous = false; click(over(1, 1)); out.global = selected(); pen.contiguous = true;
click(over(1, 1));
const wanded = selected();
out.writesBefore = edits().length;
key("Delete");
await T.settle();
out.deleteWrites = edits().length;
out.erased = cells(0).sort();
out.erasedColours = [...new Set(edits()[0].body.pixels.map((p) => p.color))];
out.matches = JSON.stringify(out.erased) === JSON.stringify(wanded);
return out;
"""), tmp_path)

    ell = ["1,1", "1,2", "1,3", "2,3", "3,3"]
    assert seen == {
        "beforeRead": [], "replace": ell, "isMask": True,
        "added": [*ell, "8,1"], "subtracted": ["8,1"], "intersected": ["8,1"],
        "eightWay": [*ell, "4,4"], "tolerance1": ["0,1", *ell],
        "global": [*ell, "4,4", "8,1"],
        "writesBefore": 0, "deleteWrites": 1, "erased": ell, "erasedColours": ["#00000000"],
        "matches": True,
    }


def test_the_gradient_writes_only_selected_pixels_as_one_bands_colour_and_stops_at_the_cap(tmp_path):
    seen = _run(_tools("""
sprite(16, 16);
pen.ink = "#000000"; pen.second = "#ffffff"; pen.steps = 3; pen.bayer = 4;
const holes = Array.from({ length: 4 }, (_, y) => Array.from({ length: 6 }, (_, x) => (x + y) % 3 !== 0));
sel.rect = { x: 2, y: 2, w: 6, h: 4, mask: holes };
pen.tool = "gradient";
fire("pointerdown", over(2, 3)); fire("pointermove", over(5, 3)); fire("pointermove", over(7, 3));
const previewMap = drag.gradient ? [...drag.gradient.pixels.entries()].sort() : null;
fire("pointerup", over(7, 3));
await T.settle();
const got = edits()[0].body.pixels;
const want = [];
for (let y = 0; y < 4; y++) for (let x = 0; x < 6; x++) if (holes[y][x]) want.push((x + 2) + "," + (y + 2));
const out = {
  edits: edits().length,
  insideSelection: JSON.stringify(got.map((p) => p.x + "," + p.y).sort()) === JSON.stringify(want.sort()),
  colours: [...new Set(got.map((p) => p.color))].sort(),
  previewIsCommit: JSON.stringify(previewMap)
    === JSON.stringify(got.map((p) => [p.x + "," + p.y, p.color]).sort()),
  previewCount: previewMap.length,
};
// No selection on 200 x 200 = 40,000 pixels: refused before anything is worked out.
sprite(200, 200);
sel.rect = null;
const n = edits().length;
fire("pointerdown", over(10, 10)); fire("pointermove", over(100, 10)); fire("pointerup", over(100, 10));
await T.settle();
out.overCap = { edits: edits().length - n, dragOn: drag.on };
// A selection on the large sprite is fine.
sel.rect = { x: 0, y: 0, w: 100, h: 100 };
fire("pointerdown", over(0, 0)); fire("pointermove", over(99, 0)); fire("pointerup", over(99, 0));
await T.settle();
out.selectedOnLarge = edits().length - n === 1 ? edits()[edits().length - 1].body.pixels.length : null;
// Indexed: the bands are the nearest palette colours, so only palette colours are sent.
sprite(8, 4);
doc.mode = "indexed"; doc.palette = ["#00000000", "#101010ff", "#808080ff", "#f0f0f0ff", "#ff0000ff"];
sel.rect = null; pen.steps = 5; pen.ink = "#000000"; pen.second = "#ffffff";
const m = edits().length;
fire("pointerdown", over(0, 0)); fire("pointermove", over(7, 0)); fire("pointerup", over(7, 0));
await T.settle();
out.indexed = [...new Set(edits()[m].body.pixels.map((p) => p.color))].sort();
return out;
"""), tmp_path)

    assert seen == {
        "edits": 1, "insideSelection": True, "colours": ["#000000", "#808080", "#ffffff"],
        "previewIsCommit": True, "previewCount": 16,
        "overCap": {"edits": 0, "dragOn": False}, "selectedOnLarge": 10000,
        "indexed": ["#101010", "#808080", "#f0f0f0"],
    }


def test_a_reference_image_stays_in_the_page_and_a_bad_file_is_refused_before_it_is_decoded(tmp_path):
    seen = _run(_tools("""
sprite(16, 16);
const decoded = [];
let bitmapSize = { width: 32, height: 16 };
globalThis.createImageBitmap = async (file) => {
  decoded.push(file.name);
  return { width: bitmapSize.width, height: bitmapSize.height,
           close() { decoded.push("closed " + file.name); } };
};
// The first bytes of a PNG of w x h: the signature and the IHDR chunk.
const png = (w, h) => {
  const b = new Uint8Array(33);
  b.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13, 0x49, 0x48, 0x44, 0x52]);
  b.set([w >>> 24, (w >>> 16) & 255, (w >>> 8) & 255, w & 255,
         h >>> 24, (h >>> 16) & 255, (h >>> 8) & 255, h & 255], 16);
  return b;
};
const fileOf = (name, type, bytes, size) => ({ name, type,
  size: size === undefined ? bytes.length : size, marker: "REFERENCE-BYTES",
  arrayBuffer: async () => bytes.buffer });
const pick = (f) => $("reffile").onchange({ target: { files: [f], value: "C:\\fakepath\\\\" + f.name } });
const before = T.requests.length;
pick(fileOf("secret-reference.png", "image/png", png(32, 16)));
await T.settle();
const afterLoad = T.requests.length;
const loaded = { has: Boolean(ref.bitmap), name: ref.name, scale: ref.scale };
// Wrong type, too large, empty: refused, never decoded.
pick(fileOf("notes.txt", "text/plain", png(4, 4)));
pick(fileOf("huge.png", "image/png", png(4, 4), 9 * 1024 * 1024));
pick(fileOf("empty.png", "image/png", new Uint8Array(0)));
// A small file whose header claims a huge picture, one a pixel too wide, and one that is not
// a picture at all: refused from the header, never decoded.
pick(fileOf("bomb.png", "image/png", png(60000, 60000)));
pick(fileOf("wide.png", "image/png", png(4097, 10)));
pick(fileOf("garbage.png", "image/png", new Uint8Array(
  [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26])));
await T.settle();
const decodedBeforeLie = decoded.slice();
// A header that says 10 x 10 over a picture that decodes larger: let go after decoding.
bitmapSize = { width: 5000, height: 10 };
pick(fileOf("liar.png", "image/png", png(10, 10)));
await T.settle();
const stillFirst = ref.name;
// Drawing, the hand moving the unlocked reference, a stroke saved: nothing carries it.
pen.tool = "hand"; ref.locked = false;
fire("pointerdown", over(2, 2)); fire("pointermove", over(5, 4)); fire("pointerup", over(5, 4));
const moved = { x: ref.x, y: ref.y };
ref.locked = true;
pen.tool = "pencil"; pen.ink = "#ff0000";
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));
await T.settle();
const text = JSON.stringify(T.requests);
return {
  requestsDuringLoad: afterLoad - before, loaded, decodedBeforeLie, decoded, stillFirst, moved,
  anyRequestCarriesIt: /secret-reference|REFERENCE-BYTES|fakepath|bomb|liar/.test(text),
  paths: T.requests.map((r) => r.path.split("?")[0]),
};
"""), tmp_path)

    assert seen == {
        "requestsDuringLoad": 0, "loaded": {"has": True, "name": "secret-reference.png", "scale": 0.5},
        # Everything refused from its header or its kind was never decoded.
        "decodedBeforeLie": ["secret-reference.png"],
        "decoded": ["secret-reference.png", "liar.png", "closed liar.png"],
        "stillFirst": "secret-reference.png", "moved": {"x": 3, "y": 2},
        "anyRequestCarriesIt": False, "paths": ["/api/edit", "/api/preview"],
    }


def test_guides_and_the_axis_snap_and_no_view_aid_writes_or_reads_a_layer(tmp_path):
    seen = _run(_tools("""
view.getBoundingClientRect = () => ({ width: 800, height: 600, left: 0, top: 0 });
const pic = sprite(16, 16);
const snap = () => JSON.stringify(
  GRID(16, 16, () => true).map((k) => pic.colour(...k.split(",").map(Number))));
const before = snap();
const ox = 400 - 16 * ZOOM / 2, oy = 300 - 16 * ZOOM / 2;
const at = (cx, cy) => ({ pointerId: 1, button: 0, altKey: false, shiftKey: false, ctrlKey: false,
  preventDefault() {}, clientX: cx, clientY: cy });
const out = {};
// A horizontal guide out of the top ruler, let go between pixel edges: it lands on one.
fire("pointerdown", at(ox + 40, 5)); fire("pointermove", at(ox + 40, oy + 3.3 * ZOOM));
fire("pointerup", at(ox + 40, oy + 3.3 * ZOOM));
out.guideY = viewOf().guides.y.slice();
// A vertical guide out of the left ruler, then picked up by its mark and moved.
fire("pointerdown", at(5, oy + 40)); fire("pointermove", at(ox + 9.6 * ZOOM, oy + 40));
fire("pointerup", at(ox + 9.6 * ZOOM, oy + 40));
out.guideX = viewOf().guides.x.slice();
fire("pointerdown", at(ox + 10 * ZOOM, 5)); fire("pointermove", at(ox + 12 * ZOOM, oy + 50));
fire("pointerup", at(ox + 12 * ZOOM, oy + 50));
out.guideXMoved = viewOf().guides.x.slice();
// Taken back onto a ruler, it is gone.
fire("pointerdown", at(ox + 12 * ZOOM, 5)); fire("pointermove", at(ox + 12 * ZOOM, oy + 50));
fire("pointermove", at(ox + 12 * ZOOM, 4)); fire("pointerup", at(ox + 12 * ZOOM, 4));
out.guideXRemoved = viewOf().guides.x.slice();
// Escape during a guide drag puts it back.
fire("pointerdown", at(ox + 40, 5)); fire("pointermove", at(ox + 40, oy + 7 * ZOOM));
const during = viewOf().guides.y.slice();
key("Escape");
out.duringDrag = during; out.afterEscape = viewOf().guides.y.slice();
// The symmetry axis, dragged on the top ruler, snaps to a pixel centre, then to an edge.
pen.symmetry = "lr";
out.axisAtStart = symmetryAxes().x;
fire("pointerdown", at(ox + 8 * ZOOM, 5)); fire("pointermove", at(ox + 5.4 * ZOOM, 5));
fire("pointermove", at(ox + 5.4 * ZOOM, oy + 30));
out.axisCentre = symmetryAxes().x;
fire("pointermove", at(ox + 6.1 * ZOOM, oy + 30)); fire("pointerup", at(ox + 6.1 * ZOOM, oy + 30));
out.axisEdge = symmetryAxes().x;
// Escape puts a dragged axis back too.
fire("pointerdown", at(ox + 6 * ZOOM, 5)); fire("pointermove", at(ox + 3 * ZOOM, oy + 30));
const axisDuring = symmetryAxes().x;
key("Escape");
out.axisDuring = axisDuring; out.axisEscaped = symmetryAxes().x;
// The other switches, and the pointer going over the stage.
shifted("T"); out.tiled = cam.tiled;
shifted("R"); out.rulersOff = cam.rulers; shifted("R");
key("'"); out.grid = viewOf().grid.on;
shifted("P"); out.mini = cam.mini; playMini(); await T.settle(); stopMini();
shifted("O"); out.onionTag = cam.onionTag;
key("`");
snapTargets();
for (let i = 0; i < 20; i++) {
  fire("pointermove", at(ox + i * 7, oy + i * 5));
  paint(view.getContext("2d"));
}
await T.settle();
out.writes = edits().length;
out.layerReads = T.requests.filter((r) => r.path.startsWith("/api/pixels")).length;
out.otherPaths = [...new Set(T.requests.map((r) => r.path.split("?")[0]))];
out.pictureSame = before === snap();
out.lineJobs = lineJobs.length;
return out;
"""), tmp_path)

    assert seen == {
        "guideY": [3], "guideX": [10], "guideXMoved": [12], "guideXRemoved": [],
        "duringDrag": [3, 7], "afterEscape": [3],
        "axisAtStart": 16, "axisCentre": 11, "axisEdge": 12, "axisDuring": 6, "axisEscaped": 12,
        "tiled": "both", "rulersOff": False, "grid": True, "mini": True, "onionTag": True,
        "writes": 0, "layerReads": 0, "otherPaths": ["/api/preview"], "pictureSame": True, "lineJobs": 0,
    }


def test_shift_alt_and_ctrl_change_a_shape_as_it_is_dragged_and_as_the_key_goes_down_or_up(tmp_path):
    seen = _run(_tools("""
sprite(16, 16);
pen.ink = "#ff0000"; pen.size = 1; pen.symmetry = "off"; pen.dither = false;
pen.solid = false; pen.perfect = false;
const out = {};
const grab = async (tool, a, b, held) => {
  pen.tool = tool;
  const n = edits().length;
  drag3(a, b, held);
  await T.settle();
  return edits().length > n ? cells(n) : null;
};
out.rect = (await grab("rect", [2, 2], [6, 4])).length;
out.rectShift = await grab("rect", [2, 2], [6, 4], { shiftKey: true });
out.rectAlt = await grab("rect", [4, 4], [6, 5], { altKey: true });
out.rectCtrl = (await grab("rect", [2, 2], [4, 4], { ctrlKey: true })).length;
out.ellipseShift = await grab("ellipse", [1, 1], [7, 3], { shiftKey: true });
out.line = await grab("line", [1, 1], [7, 2]);
out.lineShift = await grab("line", [1, 1], [7, 2], { shiftKey: true });
out.lineShiftDiagonal = await grab("line", [1, 1], [5, 6], { shiftKey: true });
out.lineShiftTwoToOne = await grab("line", [1, 1], [9, 5], { shiftKey: true });
out.lineAlt = await grab("line", [4, 4], [6, 4], { altKey: true });
// Held down or let go while the pointer rests: the preview changes at once.
pen.tool = "rect";
fire("pointerdown", over(2, 2)); fire("pointermove", over(6, 4));
const plain = drag.preview.length;
press("Shift", { shiftKey: true });
const withShift = drag.preview.length;
press("Shift", { shiftKey: false });
const letGo = drag.preview.length;
press("Control", { ctrlKey: true });
const withCtrl = drag.preview.length;
fire("pointerup", over(6, 4));
out.mid = { plain, withShift, letGo, withCtrl };
return out;
"""), tmp_path)

    assert seen == {
        "rect": 12,
        # Both sides take the longer one, toward the pointer: 5 by 5, hollow.
        "rectShift": ["2,2", "2,3", "2,4", "2,5", "2,6", "3,2", "3,6", "4,2", "4,6", "5,2", "5,6",
                      "6,2", "6,3", "6,4", "6,5", "6,6"],
        # Dragged from the middle: the box reaches as far the other way, 5 by 3.
        "rectAlt": ["2,3", "2,4", "2,5", "3,3", "3,5", "4,3", "4,5", "5,3", "5,5", "6,3", "6,4", "6,5"],
        "rectCtrl": 9,
        "ellipseShift": ["1,3", "1,4", "1,5", "2,2", "2,6", "3,1", "3,7", "4,1", "4,7", "5,1", "5,7",
                         "6,2", "6,6", "7,3", "7,4", "7,5"],
        "line": ["1,1", "2,1", "3,1", "4,2", "5,2", "6,2", "7,2"],
        "lineShift": ["1,1", "2,1", "3,1", "4,1", "5,1", "6,1", "7,1"],
        "lineShiftDiagonal": ["1,1", "2,2", "3,3", "4,4", "5,5", "6,6"],
        "lineShiftTwoToOne": ["1,1", "2,1", "3,2", "4,2", "5,3", "6,3", "7,4", "8,4", "9,5"],
        "lineAlt": ["2,4", "3,4", "4,4", "5,4", "6,4"],
        "mid": {"plain": 12, "withShift": 16, "letGo": 12, "withCtrl": 15},
    }


def test_symmetry_mirrors_a_pencil_stroke_about_an_edge_axis_and_about_a_centre_axis(tmp_path):
    seen = _run(_tools("""
sprite(8, 8);
pen.ink = "#ff0000"; pen.size = 1; pen.dither = false; pen.perfect = false; pen.tool = "pencil";
const out = {};
const stroke = async (points) => {
  const n = edits().length;
  fire("pointerdown", over(...points[0]));
  for (const p of points.slice(1)) fire("pointermove", over(...p));
  fire("pointerup", over(...points[points.length - 1]));
  await T.settle();
  return cells(n);
};
pen.symmetry = "lr";
out.axisDefault = symmetryAxes();                  // the middle: an edge between pixels 3 and 4
out.edgeDab = await stroke([[1, 2]]);
out.edgeStroke = await stroke([[1, 1], [2, 1]]);
viewOf().axisX = 7;                                // through the middle of pixel 3
out.axisCentre = symmetryAxes();
out.centreDab = await stroke([[1, 5]]);
out.onTheAxis = await stroke([[3, 6]]);
pen.symmetry = "both"; viewOf().axisX = 8; viewOf().axisY = 7;
out.both = await stroke([[1, 1]]);
out.bothOnRow = await stroke([[1, 3]]);
pen.symmetry = "tb";
out.tb = await stroke([[0, 0]]);
return out;
"""), tmp_path)

    assert seen == {
        "axisDefault": {"x": 8, "y": None},
        "edgeDab": ["1,2", "6,2"],
        "edgeStroke": ["1,1", "2,1", "5,1", "6,1"],
        "axisCentre": {"x": 7, "y": None},
        "centreDab": ["1,5", "5,5"],
        "onTheAxis": ["3,6"],
        "both": ["1,1", "1,5", "6,1", "6,5"],
        "bothOnRow": ["1,3", "6,3"],
        "tb": ["0,0", "0,6"],
    }


def test_the_bracket_keys_size_the_brush_and_u_makes_it_round(tmp_path):
    seen = _run(_tools("""
sprite(8, 8);
pen.ink = "#ff0000"; pen.dither = false; pen.perfect = false; pen.tool = "pencil";
pen.size = 1; pen.shape = "square"; pen.symmetry = "off";
const out = {};
const dab = async (x, y) => {
  const n = edits().length;
  fire("pointerdown", over(x, y)); fire("pointerup", over(x, y));
  await T.settle();
  return cells(n);
};
press("]"); press("]");
out.size = pen.size;
press("u");
out.shape = pen.shape;
out.round = await dab(5, 5);
press("u");
out.square = (await dab(5, 2)).length;
for (let i = 0; i < 30; i++) press("]");
out.most = pen.size;
for (let i = 0; i < 30; i++) press("[");
out.least = pen.size;
return out;
"""), tmp_path)

    assert seen == {
        "size": 3, "shape": "round",
        # A disc three across leaves out its box's four corners.
        "round": ["4,5", "5,4", "5,5", "5,6", "6,5"],
        "square": 9, "most": 16, "least": 1,
    }


def test_the_tiled_preview_and_the_onion_options_write_nothing_and_read_no_layer(tmp_path):
    seen = _run(_tools("""
view.getBoundingClientRect = () => ({ width: 800, height: 600, left: 0, top: 0 });
const pic = sprite(8, 8);
pic.ctx.fillStyle = "#336699"; pic.ctx.fillRect(1, 1, 3, 3);
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }, { duration: 0.1 }];
const out = { tiled: [] };
for (let i = 0; i < 4; i++) { shifted("T"); out.tiled.push(cam.tiled); }
$("tiled").onchange({ target: { value: "x" } });
out.select = cam.tiled;
$("tiled").onchange({ target: { value: "nonsense" } });
out.refused = cam.tiled;
$("tiled").onchange({ target: { value: "both" } });
$("onionon").onchange({ target: { checked: true } });
$("onionbefore").onchange({ target: { value: "2" } });
$("onionafter").onchange({ target: { value: "1" } });
$("onionalpha").onchange({ target: { value: "50" } });
$("oniontint").onchange({ target: { checked: true } });
$("oniontag").onchange({ target: { checked: true } });
out.onion = { on: cam.onion, before: cam.before, after: cam.after, alpha: cam.onionAlpha,
              tint: cam.tint, tag: cam.onionTag };
const centre = (x, y) => ({ pointerId: 1, button: 0, altKey: false, shiftKey: false, preventDefault() {},
  clientX: 400 + (x - doc.w / 2) * ZOOM + ZOOM / 2, clientY: 300 + (y - doc.h / 2) * ZOOM + ZOOM / 2 });
for (let i = 0; i < 5; i++) { fire("pointermove", centre(i - 2, i * 3 - 4)); paint(view.getContext("2d")); }
out.readout = $("where").textContent;
await T.settle();
out.writes = edits().length;
out.layerReads = T.requests.filter((r) => r.path.startsWith("/api/pixels")).length;
out.pictureSame = pic.colour(1, 1) === "#336699ff" && pic.colour(0, 0) === "empty";
return out;
"""), tmp_path)

    assert seen == {
        "tiled": ["both", "x", "y", "off"], "select": "x", "refused": "off",
        "onion": {"on": True, "before": 2, "after": 1, "alpha": 0.5, "tint": True, "tag": True},
        "readout": seen["readout"], "writes": 0, "layerReads": 0, "pictureSame": True,
    }
    # Over a copy the status bar names the sprite's own pixel, and says it is a copy.
    assert seen["readout"].endswith("(tiled copy)")


def test_every_key_in_the_table_does_what_it_says(tmp_path):
    seen = _run(_tools("""
view.getBoundingClientRect = () => ({ width: 800, height: 600, left: 0, top: 0 });
sprite(16, 16);
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }, { duration: 0.1 }];
const out = {};
const toggled = (k, read, held) => { const a = read(); (held ? shifted : press)(k); return [a, read()]; };
const cycled = (k, read, n, held) => {
  const seen = [];
  for (let i = 0; i < n; i++) { (held ? shifted : press)(k); seen.push(read()); }
  return seen;
};
out.tools = {};
for (const k of "begl" + "rcdsqwih") { press(k); out.tools[k] = pen.tool; }
shifted("G"); out.gradient = pen.tool;
pen.tool = "pencil";
out.fill = toggled("f", () => pen.solid);
out.perfect = toggled("p", () => pen.perfect);
out.contiguous = toggled("a", () => pen.contiguous);
out.eight = toggled("8", () => pen.eight);
out.sampleAll = toggled("y", () => pen.sampleAll);
out.pickLayer = toggled("k", () => pen.pickLayer);
out.round = toggled("u", () => pen.shape);
out.dither = cycled("t", () => pen.dither, 4);
out.bayer = cycled("n", () => pen.bayer, 4);
out.symmetry = cycled("m", () => pen.symmetry, 4);
pen.tolerance = 0;
out.tolerance = [];
for (const k of ["}", "}", "{"]) { press(k); out.tolerance.push(pen.tolerance); }
for (let i = 0; i < 40; i++) press("}");
out.tolerance.push(pen.tolerance);
for (let i = 0; i < 40; i++) press("{");
out.tolerance.push(pen.tolerance);
viewOf().axisX = 3; viewOf().axisY = 5;
shifted("M");
out.axes = [viewOf().axisX, viewOf().axisY];
out.customGrid = toggled("'", () => viewOf().grid.on);
out.pixelGrid = toggled("#", () => cam.grid);
out.onion = toggled("o", () => cam.onion);
out.check = toggled("v", () => cam.sheet);
$("viewpanel").hidden = true;
press("`"); out.panelOpen = !$("viewpanel").hidden;
press("`"); out.panelShut = $("viewpanel").hidden;
out.tiled = cycled("T", () => cam.tiled, 4, true);
out.rulers = toggled("R", () => cam.rulers, true);
out.onionTag = toggled("O", () => cam.onionTag, true);
out.mini = toggled("P", () => cam.mini, true);
out.noReference = toggled("I", () => ref.shown, true);       // nothing loaded: nothing to switch
ref.bitmap = { width: 4, height: 4 };
out.referenceShown = toggled("I", () => ref.shown, true);
out.referenceLocked = toggled("K", () => ref.locked, true);
out.referenceAbove = toggled("J", () => ref.above, true);
cam.zoom = 8;
press("+"); out.zoomIn = cam.zoom;
press("-"); press("-"); out.zoomOut = cam.zoom;
press("0"); out.fit = cam.zoom;
out.zooms = {};
for (const k of "123456") { press(k); out.zooms[k] = cam.zoom; }
doc.frame = 1;
press("."); out.next = doc.frame;
await T.settle();
press(","); out.previous = doc.frame;
await T.settle();
pen.ink = "#111111"; pen.second = "#222222";
press("x"); out.swap = [pen.ink, pen.second];
pen.size = 1;
press("]"); out.larger = pen.size;
press("["); out.smaller = pen.size;
out.writes = edits().length;
return out;
"""), tmp_path)

    assert seen == {
        "tools": {"b": "pencil", "e": "eraser", "g": "fill", "l": "line", "r": "rect", "c": "ellipse",
                  "d": "shade", "s": "select", "q": "lasso", "w": "wand", "i": "picker", "h": "hand"},
        "gradient": "gradient",
        "fill": [False, True], "perfect": [True, False], "contiguous": [True, False],
        "eight": [False, True], "sampleAll": [False, True], "pickLayer": [False, True],
        "round": ["square", "round"],
        "dither": ["checker", "25", "75", False], "bayer": [8, 1, 2, 4],
        "symmetry": ["lr", "tb", "both", "off"],
        "tolerance": [8, 16, 8, 255, 0], "axes": [16, 16],
        "customGrid": [False, True], "pixelGrid": [True, False], "onion": [False, True],
        "check": [False, True], "panelOpen": True, "panelShut": True,
        "tiled": ["both", "x", "y", "off"], "rulers": [True, False], "onionTag": [False, True],
        "mini": [False, True], "noReference": [True, True],
        "referenceShown": [True, False], "referenceLocked": [True, False], "referenceAbove": [False, True],
        "zoomIn": 12, "zoomOut": 6, "fit": 32, "zooms": {"1": 1, "2": 2, "3": 4, "4": 8, "5": 16, "6": 32},
        "next": 2, "previous": 1, "swap": ["#222222", "#111111"], "larger": 2, "smaller": 1,
        "writes": 0,
    }


def test_escape_in_the_view_panel_only_closes_it_and_every_answered_key_is_kept_from_the_browser(
    tmp_path,
):
    seen = _run(_canvas("""
sprite(16, 16);
sel.rect = { x: 2, y: 2, w: 4, h: 4 };
const pressAt = (where, name, extra) => {
  const event = Object.assign({ key: name,
    target: { tagName: where === "viewpanel" ? "BUTTON" : "CANVAS" }, defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    ctrlKey: false, metaKey: false, altKey: false, shiftKey: false }, extra || {});
  // The panel hears it first, as it bubbles up to the window.
  if (where === "viewpanel") T.listeners("viewpanel", "keydown").forEach((fn) => fn(event));
  T.listeners("window", "keydown").forEach((fn) => fn(event));
  return event;
};
openViewPanel(true);
const opened = !$("viewpanel").hidden;
pressAt("viewpanel", "Escape");
const inPanel = { panelClosed: $("viewpanel").hidden, selectionKept: Boolean(sel.rect) };
pressAt("stage", "Escape");
const onStage = { selectionDropped: sel.rect === null };
const kept = {};
for (const name of ["'", "`", "[", "]", "x", "m", "u", "t", "a", "8", "y", "n", "3", "#", "b", "w"]) {
  kept[name] = pressAt("stage", name).defaultPrevented;
  if (name === "`") openViewPanel(false);
}
const shifted = pressAt("stage", "T", { shiftKey: true }).defaultPrevented;
const leftAlone = { j: pressAt("stage", "j").defaultPrevented,
  F5: pressAt("stage", "F5").defaultPrevented, Tab: pressAt("stage", "Tab").defaultPrevented };
return { opened, inPanel, onStage, kept, shifted, leftAlone };
"""), tmp_path)

    assert seen == {
        "opened": True, "inPanel": {"panelClosed": True, "selectionKept": True},
        "onStage": {"selectionDropped": True},
        "kept": dict.fromkeys(["'", "`", "[", "]", "x", "m", "u", "t", "a", "8", "y", "n", "3", "#",
                               "b", "w"], True),
        "shifted": True, "leftAlone": {"j": False, "F5": False, "Tab": False},
    }


def test_a_wand_click_over_the_selection_cap_is_refused_before_any_mask_is_built(tmp_path):
    seen = _run(_canvas("""
// A one-pixel diagonal across a 300 x 300 sprite, joined 8-way, is 300 pixels in a box of
// 90,000 cells, over the 65,536 a selection may span.
const pic = sprite(300, 300);
pic.ctx.fillStyle = "#ff0000";
for (let i = 0; i < 300; i++) pic.ctx.fillRect(i, i, 1, 1);
pen.tool = "wand"; pen.sampleAll = true; pen.eight = true; pen.contiguous = true; pen.tolerance = 0;
const realFrom = Array.from;
let rowsAsked = 0;
Array.from = function (source, ...rest) {
  if (source && typeof source.length === "number" && !Array.isArray(source)) {
    rowsAsked = Math.max(rowsAsked, source.length);
  }
  return realFrom.call(this, source, ...rest);
};
const out = {};
for (const mode of ["replace", "add"]) {
  sel.rect = null; pen.wandMode = mode; rowsAsked = 0;
  fire("pointerdown", over(0, 0)); fire("pointerup", over(0, 0));
  out[mode] = { selection: sel.rect, largestMaskRows: rowsAsked };
}
// Under the cap it still works: a 200-pixel diagonal is a 40,000-cell box.
const small = sprite(200, 200);
small.ctx.fillStyle = "#ff0000";
for (let i = 0; i < 200; i++) small.ctx.fillRect(i, i, 1, 1);
sel.rect = null; pen.wandMode = "replace";
fire("pointerdown", over(0, 0)); fire("pointerup", over(0, 0));
out.underCap = sel.rect ? { w: sel.rect.w, h: sel.rect.h, mask: Boolean(sel.rect.mask) } : null;
Array.from = realFrom;
out.writes = edits().length;
return out;
"""), tmp_path)

    assert seen == {
        "replace": {"selection": None, "largestMaskRows": 0},
        "add": {"selection": None, "largestMaskRows": 0},
        "underCap": {"w": 200, "h": 200, "mask": True}, "writes": 0,
    }


def test_dragging_a_huge_shape_lists_no_more_points_than_the_limit_and_a_filled_box_is_refused(
    tmp_path,
):
    seen = _run(_canvas("""
doc.file = "a.aseprite"; doc.frame = 1; doc.w = 4000; doc.h = 4000; doc.mode = "rgb";
doc.frames = [{ duration: 0.1 }];
doc.layers = [{ name: "Layer 1", isVisible: true, opacity: 255, stackIndex: 1 }];
doc.layer = "Layer 1";
const limit = shapeClip().limit, out = {};
const cases = [
  ["rect", true, {}, { x: 0, y: 0 }, { x: 3999, y: 3999 }],
  ["ellipse", true, {}, { x: 0, y: 0 }, { x: 3999, y: 3999 }],
  ["ellipse", false, {}, { x: 0, y: 0 }, { x: 3999, y: 3999 }],
  ["rect", false, { shift: true, alt: true }, { x: 3990, y: 3990 }, { x: 10, y: 3000 }],
  ["ellipse", false, {}, { x: -1e6, y: -1e6 }, { x: 1e6, y: 1e6 }],
  ["line", false, {}, { x: -1e6, y: 5 }, { x: 1e6, y: 5 }],
  ["line", false, { shift: true, alt: true }, { x: 2000, y: 2000 }, { x: 1e6, y: 1e6 }],
];
for (const [tool, solid, mods, from, to] of cases) {
  pen.tool = tool; pen.solid = solid; pen.size = 16; pen.shape = "round"; pen.symmetry = "both";
  const points = shapeCentres(from, to, mods, shapeClip());
  Object.assign(drag, { on: true, pan: false, from, to, mods, colour: "#ff0000" });
  shapePreview();
  out[tool + (solid ? " filled " : " ") + JSON.stringify(mods) + " " + from.x] = {
    listed: points.length <= limit + 1 ? points.length : -1,
    over: Boolean(drag.preview.over), box: Boolean(drag.preview.box),
  };
  clearDrag();
}
pen.symmetry = "off";
return { limit, out, writes: edits().length };
"""), tmp_path)

    assert seen["limit"] == 80000 and seen["writes"] == 0
    got = seen["out"]
    # No case lists more than the limit (and the one point that shows it was passed).
    assert all(row["listed"] >= 0 for row in got.values())
    # A filled box over the limit is refused before a single point is listed.
    assert got["rect filled {} 0"] == {"listed": 0, "over": True, "box": True}
    # A filled ellipse, an outlined one and a square from the centre are bounded, and say so.
    assert got["ellipse filled {} 0"]["over"] and got["ellipse filled {} 0"]["box"]
    assert got["ellipse {} 0"]["over"] and got['rect {"shift":true,"alt":true} 3990']["over"]
    # A line out to a million pixels is refused whole.
    assert got["line {} -1000000"] == {"listed": 0, "over": True, "box": True}


def test_the_right_button_on_a_tile_layer_picks_stamps_the_empty_tile_or_does_nothing(tmp_path):
    seen = _run(_canvas("""
sprite(32, 16, [{ name: "tiles", isTilemap: true, tileWidth: 8, tileHeight: 8, tileCount: 3,
                  isVisible: true, stackIndex: 1 }]);
const c = doc.buf.ctx;           // a stamp is drawn on the stage while it is dragged
for (const m of ["save", "restore", "translate", "scale", "rotate", "transform", "setTransform",
                 "beginPath", "rect", "clip", "fill", "stroke"]) c[m] = c[m] || (() => {});
T.route("/api/tiles", () => ({ status: 200, body: { text: "{}" } }));
T.route("/api/tilemap", () => ({ status: 200, body: { text: JSON.stringify(
  { inside: true, index: 2, flip_x: false, flip_y: false, flip_d: false }) } }));
T.route("/api/tileset", () => ({ status: 500, body: { error: "no strip in the fake" } }));
tiles.pick = 1;
const right = (x, y) => Object.assign(over(x, y), { button: 2 });
const sent = () => T.requests.filter((r) => r.path.startsWith("/api/tiles"))
  .map((r) => r.body.cells.map((c) => c.column + "," + c.row + "=" + c.index));
const asked = () => T.requests.filter((r) => r.path.startsWith("/api/tilemap")).length;
const out = {};
for (const tool of ["pencil", "eraser", "picker", "fill", "rect", "wand"]) {
  pen.tool = tool; tiles.pick = 1;
  const s = sent().length, a = asked();
  fire("pointerdown", right(9, 1)); fire("pointerup", right(9, 1));
  await T.settle();
  out[tool] = { stamps: sent().slice(s), picks: asked() - a, pick: tiles.pick };
}
pen.tool = "pencil"; tiles.pick = 1;
const s = sent().length;
fire("pointerdown", over(17, 1)); fire("pointerup", over(17, 1));
await T.settle();
out.leftPencil = sent().slice(s);
return out;
"""), tmp_path)

    assert seen == {
        "pencil": {"stamps": [["1,0=0"]], "picks": 0, "pick": 1},
        "eraser": {"stamps": [["1,0=0"]], "picks": 0, "pick": 1},
        "picker": {"stamps": [], "picks": 1, "pick": 1},
        "fill": {"stamps": [], "picks": 0, "pick": 1},
        "rect": {"stamps": [], "picks": 0, "pick": 1},
        "wand": {"stamps": [], "picks": 0, "pick": 1},
        "leftPencil": [["2,0=1"]],
    }


def test_the_small_preview_is_drawn_again_only_when_the_picture_changes(tmp_path):
    seen = _run(_canvas("""
sprite(16, 16);
let drawn = 0;
const mc = $("minicanvas");
mc.getContext = () => ({ clearRect() {}, drawImage() { drawn += 1; }, set imageSmoothingEnabled(v) {} });
mc.width = 0; mc.height = 0;
setMini(true);
const ctx = new Proxy({}, {
  get: (t, k) => (k in t ? t[k] : k === "measureText" ? () => ({ width: 10 }) : () => {}),
  set: (t, k, v) => { t[k] = v; return true; } });
paint(ctx);
const first = drawn;
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false; pen.size = 1;
pen.symmetry = "off"; pen.dither = false;
for (let i = 0; i < 20; i++) { fire("pointermove", over(i % 16, 3)); paint(ctx); }
const afterMoves = drawn;
fire("pointerdown", over(1, 1)); paint(ctx); fire("pointermove", over(4, 1)); paint(ctx);
const duringStroke = drawn;
paint(ctx); paint(ctx);
const repaintsWithoutChange = drawn;
fire("pointerup", over(4, 1));
await T.settle();
setMini(false);
return { first, movesAdded: afterMoves - first, strokeAdded: duringStroke - afterMoves,
         idleRepaintsAdded: repaintsWithoutChange - duringStroke };
"""), tmp_path)

    assert seen == {"first": 1, "movesAdded": 0, "strokeAdded": 2, "idleRepaintsAdded": 0}


def test_a_stroke_makes_one_preview_fetch_and_no_separate_picture_load(tmp_path):
    seen = _run(_canvas("""
sprite(8, 8);
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false; pen.size = 1;
pen.symmetry = "off"; pen.dither = false;
const realFetch = globalThis.fetch;
globalThis.fetch = (path, options) => realFetch(path, options).then((reply) =>
  Object.assign(reply, { blob: async () => ({ png: path }) }));
const made = [], revoked = [];
globalThis.URL = { createObjectURL: (blob) => { made.push(blob.png); return "blob:" + made.length; },
                   revokeObjectURL: (url) => revoked.push(url) };
globalThis.createImageBitmap = async () => ({ width: 8, height: 8, close() {} });
T.route("/api/preview", () => ({ status: 200, body: {} }));
// A picture the browser loads when its src is set to a preview URL counts as a request too.
const loads = [];
const thumb = (frame) => {
  const img = { srcs: [], addEventListener(type, fn) { this.on = this.on || {}; this.on[type] = fn; } };
  Object.defineProperty(img, "src", {
    get() { return this.srcs[this.srcs.length - 1] || ""; },
    set(v) { this.srcs.push(v); if (String(v).startsWith("/api/preview")) loads.push(v); } });
  return { dataset: { frame: String(frame) }, firstElementChild: img };
};
const cells = [thumb(1), thumb(2)];
$("frames").children = cells;
const previews = () => T.requests.filter((r) => r.path.startsWith("/api/preview"));
const before = previews().length, loadsBefore = loads.length;
fire("pointerdown", over(1, 1)); fire("pointermove", over(3, 1)); fire("pointerup", over(3, 1));
await T.settle();
const onStage = { edits: edits().length, previewReads: previews().length - before,
                  pictureLoads: loads.length - loadsBefore, thumb: cells[0].firstElementChild.src,
                  madeFrom: made.slice() };
cells[0].firstElementChild.on.load();
onStage.revokedOnLoad = revoked.slice();
// Frame 2 written while frame 1 is shown: the strip asks for frame 2's picture; the stage
// reads nothing.
const p2 = previews().length, l2 = loads.length;
lineWrite({ file: doc.file, frame: 2, layer: doc.layer }, () => ({ pixels: new Map([["0,0", "#00ff00"]]) }));
await T.settle();
const otherFrame = { previewReads: previews().length - p2, pictureLoads: loads.length - l2,
                     thumb: cells[1].firstElementChild.src.split("?")[0] };
return { onStage, otherFrame };
"""), tmp_path)

    assert seen == {
        "onStage": {"edits": 1, "previewReads": 1, "pictureLoads": 0, "thumb": "blob:1",
                    "revokedOnLoad": ["blob:1"],
                    "madeFrom": ["/api/preview?file=a.aseprite&frame=1&scale=1&v=1&s="]},
        "otherFrame": {"previewReads": 0, "pictureLoads": 1, "thumb": "/api/preview"},
    }


def test_a_frame_strip_picture_goes_only_to_its_own_files_strip_and_its_object_url_is_never_leaked(
    tmp_path,
):
    seen = _run(_canvas("""
sprite(8, 8);
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
const made = [], revoked = [];
globalThis.URL = { createObjectURL: (blob) => { made.push(blob.png); return "blob:" + made.length; },
                   revokeObjectURL: (url) => revoked.push(url) };
globalThis.createImageBitmap = async () => ({ width: 8, height: 8, close() {} });
const realFetch = globalThis.fetch;
globalThis.fetch = (path, options) => realFetch(path, options).then((reply) =>
  Object.assign(reply, { blob: async () => ({ png: String(path).split("&v=")[0] }) }));
const gates = [];
let failNext = false;
T.route("/api/preview", () => {
  const gate = T.deferred(), fail = failNext;
  gates.push(gate);
  return gate.promise.then(() => (fail
    ? { status: 500, body: { error: "The frame could not be read." } } : { status: 200, body: {} }));
});
const strip = (file) => [1, 2].map((frame) => {
  const img = { file, srcs: [], on: {},
    addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); } };
  Object.defineProperty(img, "src", {
    get() { return this.srcs[this.srcs.length - 1] || ""; }, set(v) { this.srcs.push(v); } });
  return { dataset: { frame: String(frame) }, classList: { toggle() {} }, setAttribute() {},
           firstElementChild: img };
});
const out = {};

// other: the read-back of a.aseprite answers after b.aseprite was opened and its strip built.
let cells = strip("a.aseprite");
$("frames").children = cells;
doc.file = "a.aseprite"; doc.frame = 1;
doc.thumbFor = thumbKey(doc.file, 1, doc.version);
let reading = showFrame(1);
await T.settle();
const bCells = strip("b.aseprite");
doc.loading += 1; doc.file = "b.aseprite"; doc.version += 1;       // as openFile() does
$("frames").children = bCells;
gates.shift().go(); await T.settle(); await reading;
out.other = { bFrame1: bCells[0].firstElementChild.srcs.slice(),
              aFrame1: cells[0].firstElementChild.srcs.slice(), made: made.length };

// rebuilt: the picture has its object URL, and the strip is built again before it loads.
doc.file = "a.aseprite"; doc.version += 1;
cells = strip("a.aseprite");
$("frames").children = cells;
doc.thumbFor = thumbKey(doc.file, 1, doc.version);
reading = showFrame(1);
await T.settle(); gates.shift().go(); await T.settle(); await reading;
const given = cells[0].firstElementChild.src;
const before = revoked.length;
showReel();
out.rebuilt = { given, revokedOnRebuild: revoked.slice(before) };
for (const g of gates.splice(0)) g.go();
await T.settle();

// failed: the read-back fails, and the strip asks for its own picture.
cells = strip("a.aseprite");
$("frames").children = cells;
doc.version += 1;
doc.thumbFor = thumbKey(doc.file, 1, doc.version);
failNext = true;
reading = showFrame(1);
await T.settle(); gates.shift().go(); await T.settle(); await reading;
failNext = false;
out.failed = { frame1: cells[0].firstElementChild.srcs.map((s) => s.split("?")[0]) };

// replaced: a picture given an object URL is pointed elsewhere before it loads.
const img = cells[1].firstElementChild, n0 = revoked.length;
setThumb(img, "blob:x", "blob:x");
setThumb(img, "/api/preview?frame=2", null);
out.replaced = { revoked: revoked.slice(n0), loadAfter: (img.on.load || []).length };
for (const fn of img.on.load || []) fn();
out.replaced.afterLoad = revoked.slice(n0);
return out;
"""), tmp_path)

    assert seen == {
        "other": {"bFrame1": [], "aFrame1": [], "made": 0},
        "rebuilt": {"given": "blob:1", "revokedOnRebuild": ["blob:1"]},
        "failed": {"frame1": ["/api/preview"]},
        "replaced": {"revoked": ["blob:x"], "loadAfter": 1, "afterLoad": ["blob:x"]},
    }


def test_a_mirrored_stroke_or_shape_with_the_pointer_off_the_canvas_puts_its_other_half_on_it(tmp_path):
    seen = _run(_tools("""
sprite(16, 16);
pen.ink = "#ff0000"; pen.size = 1; pen.dither = false; pen.perfect = false; pen.symmetry = "lr";
viewOf().axisX = 20;                         // the axis runs through x = 10, off the middle
const out = {};
const grab = async (f) => {
  const a = edits().length;
  f();
  await T.settle();
  return edits().length > a ? cells(a) : null;
};
pen.tool = "pencil";
out.dab = await grab(() => { fire("pointerdown", over(18, 5)); fire("pointerup", over(18, 5)); });
out.stroke = await grab(() => {
  fire("pointerdown", over(18, 7)); fire("pointermove", over(16, 7)); fire("pointerup", over(16, 7)); });
out.crossing = await grab(() => {
  fire("pointerdown", over(14, 8)); fire("pointermove", over(18, 8)); fire("pointerup", over(18, 8)); });
pen.tool = "rect"; pen.solid = false;
out.rect = await grab(() => drag3([17, 2], [19, 4]));
out.filled = await grab(() => drag3([17, 10], [19, 11], { ctrlKey: true }));
return out;
"""), tmp_path)

    assert seen == {
        "dab": ["1,5"],
        "stroke": ["1,7", "2,7", "3,7"],
        "crossing": ["1,8", "14,8", "15,8", "2,8", "3,8", "4,8", "5,8"],
        "rect": ["0,2", "0,3", "0,4", "1,2", "1,4", "2,2", "2,3", "2,4"],
        "filled": ["0,10", "0,11", "1,10", "1,11", "2,10", "2,11"],
    }


def test_a_filled_shape_or_gradient_over_a_big_sprite_writes_only_what_the_selection_holds(tmp_path):
    seen = _run(_tools("""
// Over 262,144 cells, the most a drag inside a selection may list: the whole box would be
// refused, so only the selection's own part can be what is counted.
sprite(600, 600);
pen.ink = "#ff0000"; pen.second = "#0000ff"; pen.size = 1; pen.dither = false;
pen.symmetry = "off"; pen.solid = false; pen.steps = 3; pen.bayer = 4;
sel.rect = { x: 290, y: 290, w: 10, h: 10 };
const out = {};
const done = async () => { for (let i = 0; i < 4; i++) await T.settle(); };
pen.tool = "rect"; drag3([0, 0], [599, 599], { ctrlKey: true }); await done();
out.rect = edits().length ? written(0).length : 0;
pen.tool = "ellipse"; drag3([0, 0], [599, 599], { ctrlKey: true }); await done();
out.ellipse = edits().length > 1 ? written(1).length : 0;
pen.tool = "gradient"; drag3([0, 0], [599, 599]); await done();
out.gradient = edits().length > 2 ? written(2).length : 0;
out.inside = edits().every((e) => e.body.pixels.every(
  (p) => p.x >= 290 && p.x < 300 && p.y >= 290 && p.y < 300));
return out;
"""), tmp_path)

    assert seen == {"rect": 100, "ellipse": 100, "gradient": 100, "inside": True}


def test_after_pause_the_small_preview_shows_the_stage_and_a_late_tick_draws_nothing(tmp_path):
    seen = _run(_canvas("""
sprite(4, 4);
const drawn = [];
$("minicanvas").getContext = () => ({ clearRect() {},
  drawImage(p) { drawn.push(p.tag || "stage"); }, set imageSmoothingEnabled(v) {} });
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }, { duration: 0.1 }];
cam.mini = true;
doc.buf.tag = "stage-frame-1";
const reads = [];
frameBitmap = (f) => new Promise((resolve) =>
  reads.push({ f, go: () => resolve({ tag: "played-frame-" + f }) }));
const out = {};
paintMini();
out.first = drawn.slice();

// Play, one tick lands, Pause: the stage's frame is drawn again.
playMini();
T.fire(T.pending().findIndex((t) => t.ms === 0)); await T.settle();   // its read is held open
reads.shift().go(); await T.settle();
stopMini();
paintMini();
out.afterPause = drawn.slice();

// Play, a tick asks for its frame, Pause, then the read lands: it draws nothing.
const before = drawn.length;
playMini();
T.fire(T.pending().findIndex((t) => t.ms === 0)); await T.settle();
stopMini();
paintMini();
const afterStop = drawn.slice(before);
reads.shift().go(); await T.settle();
out.lateTick = { afterStop, afterLanding: drawn.slice(before), timers: T.pending().length };

// A tick from an older Play, whose read lands after a newer Play began, draws nothing.
const mark = drawn.length;
playMini();
T.fire(T.pending().findIndex((t) => t.ms === 0)); await T.settle();
const older = reads.shift();
stopMini();
playMini();
older.go(); await T.settle();
out.olderPlay = drawn.slice(mark);
stopMini();

// The main stage: a tick's read lands after Pause. The frame it was reading becomes the
// frame on the stage, its number and its picture together, and no further tick is set.
doc.frame = 1;
play();
T.fire(T.pending().findIndex((t) => t.ms >= 20)); await T.settle();
play();                                     // Pause, while frame 2 is being read
const frameWhilePaused = doc.frame;
reads.shift().go(); await T.settle();
out.stage = { frameWhilePaused, frame: doc.frame, shown: doc.shown && doc.shown.frame,
              playing: Boolean(doc.playing) };
return out;
"""), tmp_path)

    assert seen["first"] == ["stage-frame-1"]
    assert seen["afterPause"] == ["stage-frame-1", "played-frame-2", "stage-frame-1"]
    assert seen["lateTick"] == {"afterStop": ["stage-frame-1"], "afterLanding": ["stage-frame-1"],
                                "timers": 0}
    assert seen["olderPlay"] == []
    assert seen["stage"] == {"frameWhilePaused": 2, "frame": 2, "shown": 2, "playing": False}


def test_a_read_back_answered_after_the_version_moved_points_the_strip_at_its_current_picture(tmp_path):
    seen = _run(_canvas("""
sprite(8, 8);
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
const made = [];
globalThis.URL = { createObjectURL: (blob) => { made.push(blob.png); return "blob:" + made.length; },
                   revokeObjectURL() {} };
globalThis.createImageBitmap = async () => ({ width: 8, height: 8, close() {} });
const realFetch = globalThis.fetch;
globalThis.fetch = (path, options) => realFetch(path, options).then((reply) =>
  Object.assign(reply, { blob: async () => ({ png: String(path).split("&v=")[0] }) }));
const gates = [];
T.route("/api/preview", () => {
  const gate = T.deferred();
  gates.push(gate);
  return gate.promise.then(() => ({ status: 200, body: {} }));
});
const strip = (file) => [1, 2].map((frame) => {
  const img = { file, srcs: [], on: {},
    addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); } };
  Object.defineProperty(img, "src", {
    get() { return this.srcs[this.srcs.length - 1] || ""; }, set(v) { this.srcs.push(v); } });
  return { dataset: { frame: String(frame) }, classList: { toggle() {} }, setAttribute() {},
           firstElementChild: img };
});
// A stroke on frame 1 is read back; before the read answers, a write to frame 2 of the same
// file bumps the version. The read is already old, so frame 1's strip picture is asked for as
// the file is now, not left at its picture from before the stroke.
const cells = strip("a.aseprite");
$("frames").children = cells;
doc.file = "a.aseprite"; doc.frame = 1;
cells[0].firstElementChild.src = "before-stroke";
const version = doc.version;
doc.thumbFor = thumbKey(doc.file, 1, version);
const reading = showFrame(1);
await T.settle();
doc.version += 1;                                  // the frame 2 write's completion
thumbAfterWrite({ file: "a.aseprite", frame: 2 });
gates.shift().go(); await T.settle(); await reading;
for (const g of gates.splice(0)) g.go();
await T.settle();
return { frame1: cells[0].firstElementChild.src.split("&s=")[0],
         frame2: cells[1].firstElementChild.src.split("&s=")[0],
         objectUrls: made.length, versions: [version, doc.version] };
"""), tmp_path)

    assert seen == {
        "frame1": "/api/preview?file=a.aseprite&frame=1&scale=1&v=1",
        "frame2": "/api/preview?file=a.aseprite&frame=2&scale=1&v=1",
        "objectUrls": 0, "versions": [0, 1],
    }


def test_the_work_a_pointer_move_does_is_bounded_whatever_the_selection_brush_and_axes(tmp_path):
    seen = _run(_canvas("""
// A wand-sized selection (a 256 x 256 box holding two pixels) on a 4000 x 4000 sprite, a
// round brush 16 across, symmetry both ways about x = 1300 and y = 1300, and a filled
// rectangle and ellipse dragged over the selection and its mirror images.
doc.file = "a.aseprite"; doc.frame = 1; doc.w = 4000; doc.h = 4000; doc.mode = "rgb";
doc.frames = [{ duration: 0.1 }];
doc.layers = [{ name: "Layer 1", isVisible: true, opacity: 255, stackIndex: 1 }];
doc.layer = "Layer 1";
const mask = Array.from({ length: 256 }, () => new Array(256).fill(false));
mask[0][0] = true; mask[255][255] = true;
sel.rect = { x: 1000, y: 1000, w: 256, h: 256, mask };
pen.size = 16; pen.shape = "round"; pen.symmetry = "both"; pen.dither = false;
const v = viewOf(); v.axisX = 2600; v.axisY = 2600;
const out = { axes: symmetryAxes(), most: 8 * 65536 };
for (const tool of ["rect", "ellipse"]) for (const to of [{ x: 1300, y: 1300 }, { x: 1700, y: 1700 }]) {
  pen.tool = tool; pen.solid = true;
  const from = { x: 900, y: 900 };
  Object.assign(drag, { on: true, pan: false, from, to, mods: {}, colour: "#ff0000" });
  shapePreview();
  const centres = shapeCentres(from, to, {}, shapeClip());
  out[tool + " to " + to.x] = { listed: centres.length, withinBudget: centres.length <= 8 * 65536,
    over: Boolean(drag.preview.over), shown: drag.preview.map((p) => p.join(",")).sort() };
  clearDrag();
}
return out;
"""), tmp_path)

    assert seen["axes"] == {"x": 2600, "y": 2600}
    for name, shown in [("rect to 1300", ["1000,1000", "1255,1255"]),
                        ("rect to 1700", ["1000,1000", "1255,1255"]),
                        ("ellipse to 1300", ["1000,1000"]), ("ellipse to 1700", ["1255,1255"])]:
        assert seen[name]["withinBudget"] and not seen[name]["over"], name
        assert seen[name]["shown"] == shown, name


def test_the_row_path_and_the_stamp_path_give_the_same_stroke(tmp_path, monkeypatch):
    scenario = _tools("""
sprite(200, 200);
pen.ink = "#ff0000"; pen.dither = false; pen.perfect = false;
const mask = Array.from({ length: 60 }, (_, y) =>
  Array.from({ length: 60 }, (_, x) => (x * 7 + y * 3) % 5 !== 0));
sel.rect = { x: 40, y: 50, w: 60, h: 60, mask };
pen.symmetry = "both"; viewOf().axisX = 261; viewOf().axisY = 207;     // off the middle, through pixels
const sets = [];
const grab = async (f) => {
  const a = edits().length;
  f();
  for (let i = 0; i < 4; i++) await T.settle();
  sets.push(edits().length > a ? cells(a).sort() : null);
};
pen.size = 5; pen.shape = "round"; pen.tool = "pencil";
await grab(() => { fire("pointerdown", over(45, 55)); fire("pointermove", over(90, 100));
                   fire("pointermove", over(60, 70)); fire("pointerup", over(60, 70)); });
pen.size = 16; pen.shape = "square"; pen.tool = "rect"; pen.solid = true;
await grab(() => drag3([30, 40], [150, 150]));
pen.size = 7; pen.shape = "round"; pen.tool = "ellipse"; pen.solid = false;
await grab(() => drag3([20, 30], [160, 170]));
pen.dither = "checker"; pen.size = 3; pen.tool = "line";
await grab(() => drag3([30, 60], [140, 120]));
return sets;
""")
    page = pathlib.Path(os.environ.get("STUDIO_JS_UNDER_TEST") or _PAGE)
    source = page.read_text(encoding="utf-8")
    assert source.count("const STAMP_WORK = 2000000;") == 1
    rows = tmp_path / "rows.js"
    rows.write_text(source.replace("const STAMP_WORK = 2000000;", "const STAMP_WORK = 0;"),
                    encoding="utf-8")
    stamps = _run(scenario, tmp_path)
    monkeypatch.setenv("STUDIO_JS_UNDER_TEST", str(rows))
    by_rows = _run(scenario, tmp_path)

    assert all(stamps), "every drag put something down"
    assert by_rows == stamps


def test_a_filled_shape_inside_a_selection_is_not_refused_for_a_box_over_the_no_selection_limit(
    tmp_path,
):
    seen = _run(_tools("""
sprite(1000, 1000);
const mask = Array.from({ length: 256 }, () => new Array(256).fill(false));
mask[0][0] = true; mask[255][255] = true;
sel.rect = { x: 100, y: 100, w: 256, h: 256, mask };
pen.ink = "#ff0000"; pen.size = 16; pen.shape = "round"; pen.symmetry = "lr"; pen.dither = false;
pen.solid = true; viewOf().axisX = 1000;          // the mirror image of the selection is on the canvas
pen.tool = "rect";
const out = {};
fire("pointerdown", over(0, 0)); fire("pointermove", over(999, 999));
out.over = Boolean(drag.preview.over);
out.shown = drag.preview.map((p) => p.join(",")).sort();
out.listed = shapeCentres({ x: 0, y: 0 }, { x: 999, y: 999 }, {}, shapeClip()).length;
fire("pointerup", over(999, 999));
for (let i = 0; i < 4; i++) await T.settle();
out.written = edits().length ? written(0) : null;
return out;
"""), tmp_path)

    # Two mirrored copies of the selection's reach are listed: over the 80,000 a drag with no
    # selection may list, and under the eight selections' worth one inside a selection may.
    assert 80000 < seen["listed"] <= 8 * 65536
    assert seen["over"] is False
    assert seen["shown"] == ["100,100", "355,355"]
    assert seen["written"] == ["100,100=#ff0000", "355,355=#ff0000"]


# ---- the on-canvas transform, snapping and the layout (canvas part 3) ----------------------

_XFORM = r"""
// Helpers for the on-canvas transform: a pointer at a fractional sprite position, the reads
// made, a box as text, a selection made by dragging, a picture as text, and a paint with a
// recording context, to see which handles are drawn. Snapping has its own tests.
cam.snap = false;
const at = (x, y, held) => Object.assign({ pointerId: 1, button: 0, altKey: false, shiftKey: false,
  ctrlKey: false, preventDefault() {},
  clientX: x * cam.zoom - doc.w * cam.zoom / 2, clientY: y * cam.zoom - doc.h * cam.zoom / 2 },
  held || {});
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/pixels")).length;
const box = (r) => r && [r.x, r.y, r.w, r.h].join(",");
const floatBox = () => carry && box(carry.t);
const settle = async () => { for (let i = 0; i < 4; i++) await T.settle(); };
const select = (x0, y0, x1, y1) => {
  setTool("select"); key("Escape"); key("Escape");
  fire("pointerdown", over(x0, y0)); fire("pointermove", over(x1, y1)); fire("pointerup", over(x1, y1));
};
const pull = (a, b, held) => {
  fire("pointerdown", at(...a, held)); fire("pointermove", at(...b, held));
  fire("pointerup", at(...b, held));
};
const snapshot = (pic) => {
  const out = [];
  for (let y = 0; y < doc.h; y++) for (let x = 0; x < doc.w; x++) out.push(pic.colour(x, y));
  return out.join(" ");
};
const block = (pic, x = 8, y = 8) => {
  pic.ctx.fillStyle = "#ff0000"; pic.ctx.fillRect(x, y, 4, 4);
  pic.ctx.fillStyle = "#00ff00"; pic.ctx.fillRect(x, y, 1, 1);
};
const spy = (calls) => new Proxy({}, {
  get: (t, k) => (k in t ? t[k] : k === "measureText" ? () => ({ width: 10 })
    : () => { calls[k] = (calls[k] || 0) + 1; }),
  set: (t, k, v) => { t[k] = v; return true; } });
const arcs = () => { const c = {}; paint(spy(c)); return c.arc || 0; };
const drawn = () => { const c = {}; paint(spy(c)); return c; };
// What the page says to the person, kept: each refusal and each cancel has to say so.
const said = [];
toast = (text) => { said.push(text); };
const heard = () => said.splice(0);
// Text typed into an options field, with the field focused as it is in a browser (so the
// page leaves what is typed alone), then Enter, or a change.
const typeInto = (id, text, how = "change") => {
  $(id).value = text; document.activeElement = $(id);
  if (how === "enter") T.listeners(id, "keydown").forEach((fn) => fn({ key: "Enter", preventDefault() {} }));
  else $(id).onchange();
  document.activeElement = null;
};
"""


def _xform(body: str):
    return _tools(_XFORM + body)


def test_a_transform_lifts_with_one_read_and_writes_nothing_until_it_is_committed(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const before = snapshot(pic);
select(8, 8, 11, 11);
const r0 = sel.rect, reads0 = reads(), out = {};
fire("pointerdown", at(12, 12));
out.grabbed = drag.xform && drag.xform.name;
await settle();
out.lifted = reads() - reads0;
for (let i = 1; i <= 8; i++) fire("pointermove", at(12 + i, 12 + i));
fire("pointerup", at(20, 20));
let pos = 20;
for (let k = 0; k < 3; k++) { pull([pos, pos], [pos - 1, pos - 1]); pos -= 1; }
await settle();
out.reads = reads() - reads0;
out.writes = edits().length;
out.buffer = snapshot(pic) === before;
out.sameSelection = sel.rect === r0 && box(r0) === "8,8,4,4";
out.floating = floatBox();
return out;
"""), tmp_path)

    assert seen == {"grabbed": "se", "lifted": 1, "reads": 1, "writes": 0, "buffer": True,
                    "sameSelection": True, "floating": "8,8,9,9"}


_COMMITS = {
    "enter": 'key("Enter")',
    "apply": '$("xfapply").click()',
    "click outside": 'fire("pointerdown", at(30, 30)); fire("pointerup", at(30, 30))',
    "tool change": 'setTool("pencil")',
}


@pytest.mark.parametrize("how", list(_COMMITS))
def test_each_way_of_committing_a_transform_is_exactly_one_write(how, tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
pull([12, 12], [14, 14]);
await settle();
const out = { floating: floatBox() };
COMMIT;
key("Enter");                              // a second commit before the first has reached the server
await settle();
out.writes = edits().length;
out.written = edits().length ? written(0) : [];
out.carry = carry;
out.selection = box(sel.rect);
key("Enter"); await settle();
out.afterAgain = edits().length;
return out;
""".replace("COMMIT", _COMMITS[how])), tmp_path)

    assert seen["floating"] == "8,8,6,6"
    assert seen["writes"] == 1, "one write, so one undo step"
    assert len(seen["written"]) == 36 and "8,8=#00ff00" in seen["written"]
    # A press outside commits and starts a new selection there; a plain click selects nothing.
    assert seen["carry"] is None and seen["selection"] == (None if how == "click outside" else "8,8,6,6")
    assert seen["afterAgain"] == 1, "nothing is left floating to write again"


_CANCELS = {"Escape": 'key("Escape")', "the Cancel button": '$("xfcancel").click()'}


@pytest.mark.parametrize("how", list(_CANCELS))
def test_cancelling_a_transform_writes_nothing_and_leaves_the_selection_as_it_was(how, tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const before = snapshot(pic);
select(8, 8, 11, 11);
const r0 = sel.rect;
pull([12, 12], [16, 16]);
await settle();
const out = { floating: floatBox() }, reads1 = reads();
CANCEL;
await settle();
out.carry = carry;
out.sameSelection = sel.rect === r0 && box(r0) === "8,8,4,4";
out.buffer = snapshot(pic) === before;
out.reads = reads() - reads1;
key("Enter"); await settle();
out.writes = edits().length;
return out;
""".replace("CANCEL", _CANCELS[how])), tmp_path)

    assert seen == {"floating": "8,8,8,8", "carry": None, "sameSelection": True, "buffer": True,
                    "reads": 0, "writes": 0}


_LOSES = {
    "another file": 'openFile("b.aseprite")',
    "another frame": "doc.frames = [{ duration: 0.1 }, { duration: 0.1 }]; showFrame(2)",
    "another layer": 'doc.layer = "Other"; key("Enter")',
    "the sprite read again": "openFile(doc.file, true)",
    "Undo": 'press("z", { ctrlKey: true })',
    "Redo": 'press("y", { ctrlKey: true })',
    "Claude's turn starting": "setBusy(true)",
}


@pytest.mark.parametrize("how", list(_LOSES))
def test_a_floating_transform_is_cancelled_with_nothing_written_by(how, tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
T.route("/api/undo", () => ({ status: 409, body: { error: "Nothing to undo" } }));
T.route("/api/redo", () => ({ status: 409, body: { error: "Nothing to redo" } }));
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
const out = { began: Boolean(carry) };
LOSE;
out.dropped = carry === null;
await settle();
// Whatever the page was moved to is put back: a float that had survived would be there again.
setBusy(false);
doc.file = "a.aseprite"; doc.layer = "Layer 1"; doc.frame = 1; doc.buf = pic;
doc.shown = { file: doc.file, frame: 1, w: 40, h: 40, version: doc.version };
key("Enter"); await settle();
out.writes = edits().length;
return out;
""".replace("LOSE", _LOSES[how])), tmp_path)

    assert seen == {"began": True, "dropped": True, "writes": 0}


def test_delete_cancels_a_floating_transform_and_then_erases_the_selection_as_it_was(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
press("ArrowRight"); press("ArrowRight"); press("ArrowRight"); await settle();
const out = { floated: floatBox() };
key("Delete"); await settle();
out.carry = carry;
out.writes = edits().length;
out.written = written(0);
return out;
"""), tmp_path)

    assert seen["floated"] == "11,8,4,4" and seen["carry"] is None and seen["writes"] == 1
    cells = [w.split("=") for w in seen["written"]]
    assert len(cells) == 16 and all(c == "#00000000" for _, c in cells), "an erase"
    assert {tuple(map(int, p.split(","))) for p, _ in cells} == {
        (x, y) for x in range(8, 12) for y in range(8, 12)}, "where the pixels were, not where they floated"


def test_each_of_the_eight_handles_scales_the_edges_it_sits_on(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const spots = { nw: [8, 8], n: [12, 8], ne: [16, 8], e: [16, 12], se: [16, 16], s: [12, 16],
                sw: [8, 16], w: [8, 12] };
const out = {};
for (const [name, [x, y]] of Object.entries(spots)) {
  select(8, 8, 15, 15);
  fire("pointerdown", at(x, y));
  await settle();
  fire("pointermove", at(x + 2, y + 3));
  out[name] = [drag.xform && drag.xform.name, floatBox()];
  fire("pointerup", at(x + 2, y + 3));
}
return out;
"""), tmp_path)

    # Each handle dragged 2 across and 3 down from the 8 x 8 box at 8, 8: the edges it sits on
    # move by that much, the others stay.
    assert seen == {
        "nw": ["nw", "10,11,6,5"], "n": ["n", "8,11,8,5"], "ne": ["ne", "8,11,10,5"],
        "e": ["e", "8,8,10,8"], "se": ["se", "8,8,10,11"], "s": ["s", "8,8,8,11"],
        "sw": ["sw", "10,8,6,11"], "w": ["w", "10,8,6,8"]}


def test_shift_keeps_the_proportions_alt_scales_about_the_centre_and_dragging_across_flips(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const out = {};
const grab = async (x, y, to, held) => {
  fire("pointerdown", at(x, y));
  await settle();
  fire("pointermove", at(...to, held));
  const got = [floatBox(), carry.t.fx, carry.t.fy];
  fire("pointerup", at(...to, held));
  return got;
};
select(8, 8, 15, 11);                                     // 8 x 4
out.freeCorner = (await grab(16, 12, [24, 14], {}))[0];
select(8, 8, 15, 11);
out.shiftCorner = (await grab(16, 12, [24, 14], { shiftKey: true }))[0];
select(8, 8, 15, 11);
out.shiftSide = (await grab(16, 10, [20, 10], { shiftKey: true }))[0];
select(8, 8, 15, 15);                                     // 8 x 8
out.alt = (await grab(16, 16, [18, 18], { altKey: true }))[0];
select(8, 8, 15, 15);
out.noAlt = (await grab(16, 16, [18, 18], {}))[0];
select(8, 8, 11, 11);                                     // 4 x 4, the marker at its top left
out.across = await grab(12, 12, [4, 4], {});
key("Enter"); await settle();
out.written = edits().length ? written(0) : [];
return out;
"""), tmp_path)

    assert seen["freeCorner"] == "8,8,16,6", "without Shift the corner goes where the pointer is"
    assert seen["shiftCorner"] == "8,8,16,8", "Shift: the same shape, scaled"
    assert seen["shiftSide"] == "8,7,12,6", "a side handle scales the other way about the middle"
    assert seen["alt"] == "6,6,12,12" and seen["noAlt"] == "8,8,10,10"
    assert seen["across"] == ["4,4,4,4", True, True], "dragged past the opposite corner: mirrored"
    assert len(seen["written"]) == 32
    assert "7,7=#00ff00" in seen["written"] and "4,4=#ff0000" in seen["written"], \
        "the marker that was top left is now bottom right"


def test_the_turn_handle_turns_by_nearest_neighbour_while_dragged_and_shift_steps_fifteen_degrees(
    tmp_path,
):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);                      // centre 10, 10
const k = 1 + (TURN_GAP / cam.zoom) / Math.hypot(2, 2);
const spot = [10 + 2 * k, 10 - 2 * k];     // beyond the top right corner, at -45 degrees
const to = (deg, held) => at(10 + 6 * Math.cos((-45 + deg) * Math.PI / 180),
                             10 + 6 * Math.sin((-45 + deg) * Math.PI / 180), held);
const out = {};
fire("pointerdown", at(...spot));
out.grabbed = drag.xform && drag.xform.name;
await settle();
fire("pointermove", to(20, { shiftKey: true })); out.shift20 = carry.t.angle;
fire("pointermove", to(40, { shiftKey: true })); out.shift40 = carry.t.angle;
fire("pointermove", to(40)); out.free40 = carry.t.angle;
out.whileDragging = carry.fine;
fire("pointerup", to(40));
out.afterRelease = carry.fine;
out.writesBefore = edits().length;
key("Enter"); await settle();
out.writes = edits().length;
return out;
"""), tmp_path)

    assert seen == {"grabbed": "turn", "shift20": 15, "shift40": 45, "free40": 40,
                    "whileDragging": False, "afterRelease": True, "writesBefore": 0, "writes": 1}


def test_arrows_nudge_one_pixel_and_shift_arrows_eight_and_the_whole_nudge_is_one_write(tmp_path):
    seen = _run(_xform("""
const pic = sprite(60, 60); block(pic); await settle();
select(8, 8, 11, 11);
const reads0 = reads(), out = { steps: [] };
const step = (name, held) => { press(name, held); out.steps.push(floatBox()); };
step("ArrowRight"); step("ArrowRight"); step("ArrowRight");
step("ArrowDown", { shiftKey: true });
step("ArrowLeft", { shiftKey: true });
step("ArrowUp");
await settle();
out.reads = reads() - reads0;
out.writesBefore = edits().length;
key("Enter"); await settle();
out.writes = edits().length;
out.selection = box(sel.rect);
return out;
"""), tmp_path)

    assert seen["steps"] == ["9,8,4,4", "10,8,4,4", "11,8,4,4", "11,16,4,4", "3,16,4,4", "3,15,4,4"]
    assert seen == {"steps": seen["steps"], "reads": 1, "writesBefore": 0, "writes": 1,
                    "selection": "3,15,4,4"}


def test_the_typed_fields_set_the_transform_and_apply_writes_it(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const fields = () => ["xfx", "xfy", "xfw", "xfh", "xfangle"].map((id) => $(id).value);
// As in a browser, the field being typed in is the focused one and is left as typed.
const type = (id, text) => {
  $(id).value = text; document.activeElement = $(id); $(id).onchange(); document.activeElement = null;
};
select(8, 8, 11, 11);
paint(spy({}));
const out = { before: fields(), applyBefore: $("xfapply").disabled };
type("xfx", "12.6"); type("xfy", "14"); type("xfw", "6"); type("xfh", "5");
out.box = floatBox();
type("xfw", "abc"); type("xfh", "");
out.junk = floatBox();
type("xfangle", "30");
out.angle = [floatBox(), carry.t.angle];
out.fields = fields();
out.applyDuring = $("xfapply").disabled;
out.writesBefore = edits().length;
$("xfapply").click(); await settle();
out.writes = edits().length;
out.written = edits().length > 0 && written(0).length > 0;
out.carry = carry;
paint(spy({}));
out.applyAfter = $("xfapply").disabled;
return out;
"""), tmp_path)

    assert seen == {"before": ["8", "8", "4", "4", "0"], "applyBefore": True, "box": "13,14,6,5",
                    "junk": "13,14,6,5", "angle": ["13,14,6,5", 30],
                    "fields": ["13", "14", "6", "5", "30"], "applyDuring": False, "writesBefore": 0,
                    "writes": 1, "written": True, "carry": None, "applyAfter": True}


def test_a_transform_larger_than_a_selection_can_be_is_refused_and_writes_nothing(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const out = {};
// Typed: the box stays as it was, the note says why, and Apply has nothing to write.
select(8, 8, 11, 11);
$("xfw").value = "70000"; document.activeElement = $("xfw"); $("xfw").onchange();
document.activeElement = null;
out.typed = [floatBox(), carry.hint, carry.note];
$("xfapply").click(); await settle();
out.typedWrites = edits().length;
// Dragged: the handle stops at the last size that fitted; Enter writes that and no more.
select(8, 8, 11, 11);
fire("pointerdown", at(12, 12)); await settle();
fire("pointermove", at(30, 30));
fire("pointermove", at(400, 400));
out.dragged = [floatBox(), carry.hint, carry.note];
fire("pointerup", at(400, 400));
key("Enter"); await settle();
out.draggedWrites = edits().length;
out.draggedCells = edits().length ? written(0).length : 0;
return out;
"""), tmp_path)

    # Said while it is asked for (the hint); it is not a refusal of anything that can be applied.
    assert seen["typed"] == ["8,8,4,4", "Too large: a selection holds up to 65,536 pixels", ""]
    assert seen["typedWrites"] == 0
    assert seen["dragged"] == ["8,8,22,22", "Too large: a selection holds up to 65,536 pixels", ""]
    assert seen["draggedWrites"] == 1 and seen["draggedCells"] == 22 * 22


def test_a_commit_that_cannot_be_made_is_refused_with_a_message_and_the_float_is_kept(tmp_path):
    seen = _run(_xform("""
const pic = sprite(200, 200); block(pic); block(pic, 194, 194); await settle();
const out = {};
// The write is counted when the handle is let go, so the note is read after pointerup.
const outcome = async () => {
  const before = edits().length; heard();
  key("Enter"); await settle();
  return { writes: edits().length - before, kept: Boolean(carry), said: heard().length };
};
const dragTo = async (to, corner = 8) => {
  select(corner, corner, corner + 3, corner + 3);
  fire("pointerdown", at(corner + 4, corner + 4)); await settle();
  fire("pointermove", at(...to));
  const during = carry.note;
  fire("pointerup", at(...to));
  return [during, carry.note, carry.warn];
};
out.tooMany = [await dragTo([150, 150]), await outcome()];      // 142 x 142 is 20,164 pixels
key("Escape");
out.fits = [await dragTo([100, 100]), await outcome()];         // 92 x 92 is 8,464
out.partOff = [await dragTo([215, 215], 194), await outcome()]; // 21 x 21 from 194, 200 wide
out.partSelection = box(sel.rect);
out.partCells = written(edits().length - 1).length;
// Wholly off the canvas, by a nudge of eight past the right edge.
pic.ctx.clearRect(0, 0, 200, 200); block(pic, 194, 194);
select(194, 194, 197, 197); press("ArrowRight", { shiftKey: true }); await settle();
out.wholly = [carry.note, carry.warn, await outcome()];
key("Escape");
// Too large for a selection, after one change that fitted: the float stays at the last size
// that fits, the hint says why, and Enter applies that float.
pic.ctx.clearRect(0, 0, 200, 200); block(pic);
select(8, 8, 11, 11); press("ArrowDown"); await settle();
typeInto("xfw", "70000");
out.large = [carry.hint, carry.note, floatBox(), await outcome()];
return out;
"""), tmp_path)

    over = "Too many pixels for one change: 20,164 of 20,000"
    # Nothing is counted while the pointer moves; the note appears when it is let go.
    assert seen["tooMany"] == [["", over, ""], {"writes": 0, "kept": True, "said": 1}]
    assert seen["fits"] == [["", "", ""], {"writes": 1, "kept": False, "said": 0}]
    part = "Part is off the canvas and will be cut"
    assert seen["partOff"] == [["", "", part], {"writes": 1, "kept": False, "said": 0}]
    assert seen["partSelection"] == "194,194,6,6" and seen["partCells"] == 36, "cut, art and selection"
    off = "Off the canvas: move it back in to apply"
    assert seen["wholly"] == [off, "", {"writes": 0, "kept": True, "said": 1}]
    large = "Too large: a selection holds up to 65,536 pixels"
    assert seen["large"] == [large, "", "8,9,4,4", {"writes": 1, "kept": False, "said": 0}]


def test_a_tilemap_layer_has_no_handles_and_the_arrows_lift_nothing(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); await settle();
const out = {};
select(8, 8, 11, 11);
paint(spy({}));
out.pixels = [arcs(), handlesShown()];
doc.layers = [{ name: "Tiles", isTilemap: true, isVisible: true, opacity: 255, stackIndex: 1,
  tileWidth: 8, tileHeight: 8, tileCount: 2 }];
doc.layer = "#1";
out.tiles = [arcs(), handlesShown()];
const reads0 = reads();
press("ArrowRight"); await settle();
out.arrow = [carry, reads() - reads0];
out.fields = ["xfx", "xfy", "xfw", "xfh", "xfangle"].map((id) => $(id).disabled);
out.why = $("xfwhy").textContent;
return out;
"""), tmp_path)

    assert seen["pixels"] == [2, True], "the turn handle is drawn as a ring and a disc"
    assert seen["tiles"] == [0, False] and seen["arrow"] == [None, 0]
    assert seen["fields"] == [True] * 5 and "tilemap" in seen["why"]


def test_custom_grid_snaps_beyond_the_old_cap_without_changing_target_priority(tmp_path):
    seen = _run("""
doc.file = "wide.aseprite"; doc.w = 12000; doc.h = 12000;
const v = viewOf();
v.grid = { on: true, w: 2, h: 2, x: -1, y: 0 };
v.guides.x = [10004];
const target = snapTargets({ x: 10008, y: 0, w: 4, h: 4 });
v.grid.on = false;
const noGrid = snapTargets();
return {
  far: [snapFind(10001.4, target.x, 0.5), snapFind(10000.4, target.y, 0.5)],
  misses: [snapFind(10000.4, target.x, 0.5), snapFind(12000.75, target.y, 0.5)],
  ties: [snapFind(10003.5, target.x, 0.5), snapFind(10008.5, target.x, 0.5),
         snapFind(10010, target.x, 1)],
  disabled: snapFind(10001.4, noGrid.x, 0.5),
};
""", tmp_path)

    assert seen == {
        "far": [10001, 10000],
        "misses": [None, None],
        "ties": [10004, 10008, 10009],
        "disabled": None,
    }


def test_a_dragged_selection_snaps_to_each_target_within_the_reach_and_not_outside_it(tmp_path):
    seen = _run(_xform("""
const pic = sprite(64, 48); block(pic, 4, 4); await settle();
cam.snap = true;
// A floating 4 x 4 box at 4, 4, dragged from its middle by (dx, dy); the reach is 6 CSS
// pixels, which at this zoom is 0.75 of a sprite pixel. Reported: where the box went, and
// the target it snapped to on the axis it was moved along (null when it did not). The box's
// own starting edges are targets too, so the other axis reads as snapped when it is not moved.
const moved = async (dx, dy) => {
  select(4, 4, 7, 7); press("ArrowRight"); press("ArrowLeft"); await settle();
  fire("pointerdown", at(6, 6));
  fire("pointermove", at(6 + dx, 6 + dy));
  const got = floatBox(), s = drag.snapped, along = dy ? "y" : "x";
  const target = s && s[along] !== undefined ? s[along] : null;
  fire("pointerup", at(6 + dx, 6 + dy));
  return [got, target];
};
const out = {};
viewOf().guides.x = [30];
out.guide = await moved(21.3, 0);            // the right edge 0.7 from the guide at 30
out.guideOut = await moved(21, 0);           // 1 away: too far
viewOf().guides.x = [];
Object.assign(viewOf().grid, { on: true, x: 0, y: 0, w: 10, h: 10 });
out.grid = await moved(11.3, 0);             // the right edge 0.7 from the grid line at 20
out.gridOut = await moved(11, 0);
viewOf().grid.on = false;
out.left = await moved(-3.3, 0);             // the left edge 0.7 from the canvas's left edge
out.leftOut = await moved(-3, 0);
out.right = await moved(55.4, 0);            // the right edge 0.6 from the canvas's right edge, 64
out.centreX = await moved(25.4, 0);          // the middle 0.6 from the canvas's middle, 32
out.centreY = await moved(0, 17.4);          // and down the middle, 24
out.top = await moved(0, -3.3);
out.own = await moved(3.3, 0);               // the left edge 0.7 from where the selection's right was
return out;
"""), tmp_path)

    assert seen == {
        "guide": ["26,4,4,4", 30], "guideOut": ["25,4,4,4", None],
        "grid": ["16,4,4,4", 20], "gridOut": ["15,4,4,4", None],
        "left": ["0,4,4,4", 0], "leftOut": ["1,4,4,4", None],
        "right": ["60,4,4,4", 64],
        "centreX": ["30,4,4,4", 32], "centreY": ["4,22,4,4", 24],
        "top": ["4,0,4,4", 0],
        "own": ["8,4,4,4", 8],
    }


def test_a_scale_handle_snaps_the_side_it_drags_and_ctrl_and_shift_s_turn_snapping_over(tmp_path):
    seen = _run(_xform("""
const pic = sprite(64, 48); block(pic, 4, 4); await settle();
viewOf().guides.x = [30];
const out = {};
// The right side handle dragged to 29.4, 0.6 from the guide; the box's width says where it went.
const scaled = async (held) => {
  select(4, 4, 7, 7);
  fire("pointerdown", at(8, 6)); await settle();
  fire("pointermove", at(29.4, 6, held));
  const w = carry.t.w, snapped = drag.snapped && drag.snapped.x;
  fire("pointerup", at(29.4, 6, held));
  return [w, snapped];
};
// A floating box moved so that its right edge is 0.7 from the guide.
const moved = async (held) => {
  select(4, 4, 7, 7); press("ArrowRight"); press("ArrowLeft"); await settle();
  fire("pointerdown", at(6, 6, held)); fire("pointermove", at(27.3, 6, held));
  const x = carry.t.x;
  fire("pointerup", at(27.3, 6, held));
  return x;
};
cam.snap = true;
out.on = [await scaled({}), await moved({})];
out.onCtrl = [await scaled({ ctrlKey: true }), await moved({ ctrlKey: true })];
cam.snap = false;
out.off = [await scaled({}), await moved({})];
out.offCtrl = [await scaled({ ctrlKey: true }), await moved({ ctrlKey: true })];
// Shift+S turns the setting over, and the button says so.
cam.snap = true;
shifted("s"); out.toggled = [cam.snap, await moved({})];
shifted("s"); out.toggledBack = [cam.snap, await moved({})];
return out;
"""), tmp_path)

    # The guide at 30: snapped, the side lands on it (width 26) and the box's right edge does
    # (x = 26); unsnapped, the pointer's own position rounds (width 25, x = 25).
    assert seen["on"] == [[26, 30], 26] and seen["onCtrl"] == [[25, None], 25]
    assert seen["off"] == [[25, None], 25] and seen["offCtrl"] == [[26, 30], 26]
    assert seen["toggled"] == [False, 25] and seen["toggledBack"] == [True, 26]


def test_a_shapes_end_snaps_and_ctrl_turns_snapping_over_for_the_line_but_fills_the_others(tmp_path):
    seen = _run(_xform("""
const pic = sprite(64, 48); await settle();
cam.zoom = 2;                                  // the reach is then 3 sprite pixels
viewOf().guides.x = [30];
pen.size = 1; pen.shape = "square"; pen.symmetry = "off"; pen.dither = false; pen.solid = false;
pen.ink = "#ff0000";
// The right-most column drawn by a drag from 2, 2 to x, 9.
const ends = async (tool, held, snap, x = 27.4) => {
  cam.snap = snap;
  setTool(tool);
  const n = edits().length;
  pull([2, 2], [x, 9], held); await settle();
  return edits().length > n ? Math.max(...written(n).map((s) => +s.split(",")[0])) : null;
};
const out = {};
out.line = [await ends("line", {}, true), await ends("line", { ctrlKey: true }, true),
            await ends("line", {}, false), await ends("line", { ctrlKey: true }, false),
            await ends("line", {}, true, 25.5)];
out.rect = [await ends("rect", {}, true), await ends("rect", { ctrlKey: true }, true),
            await ends("rect", { ctrlKey: true }, false), await ends("rect", {}, false)];
out.ellipse = [await ends("ellipse", {}, true), await ends("ellipse", { ctrlKey: true }, true),
               await ends("ellipse", { ctrlKey: true }, false)];
return out;
"""), tmp_path)

    # The pixel touching the guide at 30 on the pointer's side is 29; unsnapped, the pixel under
    # the pointer at 27.4 is 27; 4.5 from the guide is out of the reach, so 25.
    assert seen["line"] == [29, 27, 27, 29, 25], "Ctrl turns it over for the line, both ways"
    assert seen["rect"] == [29, 29, 27, 27], "Ctrl fills the rectangle; only Snap decides"
    assert seen["ellipse"] == [29, 29, 27]


def test_changing_tool_never_hides_the_bars_and_saving_changes_only_its_own_place(tmp_path):
    # The fake has no layout, so this is the state a layout would follow: the options bar and
    # its row keep their attributes whatever the tool, only the groups a tool uses are shown,
    # and the status bar's other cells keep their text while Saving comes and goes.
    seen = _run(_xform("""
const groups = [
  { dataset: { tools: "pencil eraser" }, hidden: false },
  { dataset: { tools: "select lasso" }, hidden: false },
  { dataset: { tools: "fill wand" }, hidden: false },
];
document.querySelectorAll = (q) => (String(q).includes("data-tools") ? groups : []);
const pic = sprite(16, 16); await settle();
$("options").hidden = false; $("options").className = "bar";
$("optrow").hidden = false; $("optrow").className = "row";
const out = { shown: {} };
for (const tool of ["pencil", "select", "wand", "lasso", "fill", "eraser"]) {
  setTool(tool);
  out.shown[tool] = groups.map((g) => (g.hidden ? "-" : "x")).join("");
}
out.bars = [$("options").hidden, $("options").className, $("optrow").hidden, $("optrow").className];
const status = () => ["selsize", "spot", "toolname", "footzoom"].map((id) => String($(id).textContent));
setTool("pencil"); paint(spy({}));
const before = status();
fire("pointerdown", over(2, 2)); fire("pointermove", over(5, 2)); fire("pointerup", over(5, 2));
out.saving1 = [$("saving").hidden, $("saving").textContent];
const during = status();
await settle(); paint(spy({}));
out.saving2 = [$("saving").hidden, $("saving").textContent];
// A write the server refuses leaves "Not saved", in the same place.
T.route("/api/edit", () => ({ status: 500, body: { error: "no" } }));
fire("pointerdown", over(2, 6)); fire("pointermove", over(5, 6)); fire("pointerup", over(5, 6));
await settle();
out.refused = [$("saving").hidden, $("saving").textContent];
out.statusSame = JSON.stringify(before) === JSON.stringify(during)
  && JSON.stringify(before) === JSON.stringify(status());
return out;
"""), tmp_path)

    assert seen["shown"] == {"pencil": "x--", "select": "-x-", "wand": "--x", "lasso": "-x-",
                             "fill": "--x", "eraser": "x--"}
    assert seen["bars"] == [False, "bar", False, "row"]
    assert seen["saving1"] == [False, "Saving"]
    assert seen["saving2"] == [True, ""] and seen["refused"] == [False, "Not saved"]
    assert seen["statusSame"] is True


def test_the_options_bar_moves_what_does_not_fit_into_more_from_the_end_and_back(tmp_path):
    seen = _run(_xform("""
const names = ["a", "b", "c", "d"];
const groups = names.map((name) => ({ name, hidden: false }));
const rowList = [...groups], popList = [];
const row = $("optrow"), pop = $("optpop"), more = $("optmore");
const take = (g) => {
  for (const l of [rowList, popList]) { const i = l.indexOf(g); if (i >= 0) l.splice(i, 1); }
};
const width = () => { row.scrollWidth = rowList.filter((g) => !g.hidden).length * 100; };
row.children = rowList; pop.children = popList;
row.append = (...gs) => { for (const g of gs) { take(g); rowList.push(g); } width(); };
pop.prepend = (...gs) => { for (const g of gs) take(g); popList.unshift(...gs); width(); };
row.clientWidth = 250; width();
const where = () => [rowList.map((g) => g.name).join(""), popList.map((g) => g.name).join("")];
const out = {};
fitOptions();
out.tight = [...where(), more.hidden];
row.clientWidth = 450; fitOptions();
out.roomy = [...where(), more.hidden, pop.hidden];
// A group the tool does not use takes no room, and is not worth a More button.
groups[3].hidden = true; row.clientWidth = 250; fitOptions();
out.hiddenGroup = [...where(), more.hidden];
groups[0].hidden = true; groups[1].hidden = true; groups[2].hidden = true; fitOptions();
out.allHidden = [...where(), more.hidden];
return out;
"""), tmp_path)

    assert seen["tight"] == ["ab", "cd", False], "the last groups go first, in order"
    assert seen["roomy"] == ["abcd", "", True, True], "they come back when there is room"
    assert seen["hiddenGroup"] == ["ab", "cd", False]
    assert seen["allHidden"] == ["abcd", "", True]


def test_each_flyout_leads_with_the_tool_used_last_and_opening_one_closes_the_other(tmp_path):
    seen = _run(_xform("""
const button = (tool) => ({ dataset: { tool }, lead: null,
  classList: { toggle(name, on) { if (name === "lead") this.owner.lead = on; } } });
const make = (tools) => tools.map((t) => { const b = button(t); b.classList.owner = b; return b; });
const shapes = make(["line", "rect", "ellipse"]), selects = make(["select", "lasso", "wand"]);
$("shapeset").querySelectorAll = () => shapes;
$("selectset").querySelectorAll = () => selects;
for (const id of ["shapeset", "selectset"]) {
  const state = { open: false };
  $(id).classList = { toggle(name, on) { if (name === "open") state.open = on; },
                      contains(name) { return name === "open" && state.open; } };
  $(id).state = state;
}
const lead = (set) => set.filter((b) => b.lead).map((b) => b.dataset.tool).join();
const leads = () => [shapes, selects].map(lead);
const out = {};
setTool("pencil"); out.start = leads();
setTool("ellipse"); out.ellipse = leads();
setTool("pencil"); out.kept = leads();
setTool("line"); setTool("wand"); out.both = leads();
// Opening one closes the other.
$("shapemore").onclick(); out.opened = [$("shapeset").state.open, $("selectset").state.open];
$("selectmore").onclick(); out.swapped = [$("shapeset").state.open, $("selectset").state.open];
$("selectmore").onclick(); out.closed = [$("shapeset").state.open, $("selectset").state.open];
return out;
"""), tmp_path)

    assert seen["start"] == ["rect", "select"], "the rectangle and the select tool lead to begin with"
    assert seen["ellipse"] == ["ellipse", "select"] and seen["kept"] == ["ellipse", "select"]
    assert seen["both"] == ["line", "wand"]
    assert seen["opened"] == [True, False] and seen["swapped"] == [False, True]
    assert seen["closed"] == [False, False]


def test_a_freehand_stroke_at_the_cap_keeps_the_same_pixels_on_the_row_path_and_the_stamp_path(
    tmp_path, monkeypatch,
):
    # One long move with a big brush fills the stroke up. The stamps reach pixels one brush
    # position at a time, so the cap cuts the stroke short along its length with every row
    # complete; the row path lists pixels row by row, and used to cut it by rows instead.
    scenario = _tools("""
const pic = sprite(1500, 60);
pen.tool = "pencil"; pen.size = 16; pen.shape = "square"; pen.ink = "#ff0000";
pen.symmetry = "off"; pen.dither = false; pen.perfect = false;
fire("pointerdown", over(0, 10)); fire("pointermove", over(1499, 10)); fire("pointerup", over(1499, 10));
for (let i = 0; i < 4; i++) await T.settle();
const px = written(0);
const xs = px.map((s) => +s.split(",")[0]), ys = new Set(px.map((s) => s.split(",")[1].split("=")[0]));
return { count: px.length, widest: Math.max(...xs), rows: ys.size, pixels: px };
""")
    page = pathlib.Path(os.environ.get("STUDIO_JS_UNDER_TEST") or _PAGE)
    source = page.read_text(encoding="utf-8")
    assert source.count("const STAMP_WORK = 2000000;") == 1
    rows = tmp_path / "rows.js"
    rows.write_text(source.replace("const STAMP_WORK = 2000000;", "const STAMP_WORK = 0;"),
                    encoding="utf-8")
    stamps = _run(scenario, tmp_path)
    monkeypatch.setenv("STUDIO_JS_UNDER_TEST", str(rows))
    by_rows = _run(scenario, tmp_path)

    assert stamps["count"] == 20000, "the stroke stopped at the cap"
    assert stamps["rows"] == 16 and stamps["widest"] < 1300, "every row of the brush, cut along its length"
    assert (by_rows["count"], by_rows["rows"], by_rows["widest"]) == (
        stamps["count"], stamps["rows"], stamps["widest"])
    assert sorted(by_rows["pixels"]) == sorted(stamps["pixels"]), "the same pixels, whichever path"


def test_every_preview_is_built_from_the_lifted_pixels_never_from_the_last_preview(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const out = {};
const scaled = async (via) => {
  pic.ctx.clearRect(0, 0, 40, 40); block(pic);              // a write is painted on the stage
  select(8, 8, 11, 11);
  fire("pointerdown", at(12, 12)); await settle();
  let from = [12, 12];
  for (const to of via) { fire("pointermove", at(...to)); from = to; }
  fire("pointerup", at(...from));
  const shown = JSON.stringify(carry.built.out);            // the preview, as it was built
  const before = edits().length;
  key("Enter"); await settle();
  return [shown, written(before)];
};
const direct = await scaled([[16, 16]]);                  // 4 x 4 to 8 x 8 at once
const viaSmall = await scaled([[10, 10], [16, 16]]);      // down to 2 x 2, then up to 8 x 8
out.same = JSON.stringify(direct[1]) === JSON.stringify(viaSmall[1]);
out.sameShown = direct[0] === viaSmall[0];
out.cells = direct[1].length;
out.marker = direct[1].filter((c) => c.endsWith("#00ff00"));
return out;
"""), tmp_path)

    assert seen["same"] is True and seen["sameShown"] is True and seen["cells"] == 64
    assert len(seen["marker"]) == 4, "the marker pixel, scaled to 2 x 2, with nothing blurred into it"


def test_a_plain_drag_inside_a_selection_with_nothing_floating_still_moves_it_and_writes_at_once(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
pull([9.5, 9.5], [12.5, 9.5]); await settle();
return { carry, writes: edits().length, selection: box(sel.rect), cells: written(0).length };
"""), tmp_path)

    assert seen == {"carry": None, "writes": 1, "selection": "11,8,4,4", "cells": 28}


def test_a_symmetry_axis_is_a_snap_target_only_while_symmetry_is_on(tmp_path):
    seen = _run(_xform("""
const pic = sprite(64, 48); block(pic, 4, 4); await settle();
cam.snap = true;
viewOf().axisX = 40;                         // the axis at x = 20
const moved = async () => {
  select(4, 4, 7, 7); press("ArrowRight"); press("ArrowLeft"); await settle();
  fire("pointerdown", at(6, 6)); fire("pointermove", at(17.3, 6));   // the right edge 0.7 from 20
  const x = carry.t.x;
  fire("pointerup", at(17.3, 6));
  return x;
};
const out = {};
pen.symmetry = "lr"; out.lr = await moved();
pen.symmetry = "tb"; out.tb = await moved();
pen.symmetry = "off"; out.off = await moved();
return out;
"""), tmp_path)

    assert seen == {"lr": 16, "tb": 15, "off": 15}


_STILL = "The last transform is still being written. Try again once it lands."


def test_after_enter_with_a_slow_server_the_float_stays_drawn_and_nothing_new_starts_on_it(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const gate = T.deferred();
T.route("/api/edit", async () => { await gate.promise; return { status: 200, body: {} }; });
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
press("Enter"); await settle();
const out = { floating: carry, drawn: box(shownCarry() && shownCarry().t), handles: arcs() };
out.pictureDrawn = (drawn().drawImage || 0) > 0;
heard();
press("ArrowRight");                                   // a nudge
press("Enter");                                        // another commit
typeInto("xfw", "9");                                  // a field
fire("pointerdown", at(12, 12)); fire("pointerup", at(12, 12));    // a handle
fire("pointerdown", at(9.5, 9.5)); fire("pointerup", at(9.5, 9.5)); // inside it
await settle();
out.refused = heard();
out.writes = edits().length;
out.carry = carry;
// A press outside starts a new selection, and the write still completes.
fire("pointerdown", over(20, 12)); fire("pointermove", over(24, 15)); fire("pointerup", over(24, 15));
out.newSelection = box(sel.rect);
gate.go(); await settle(); await settle();
out.landed = { applying, writes: edits().length, selection: box(sel.rect), cells: written(0).length };
return out;
"""), tmp_path)

    assert seen["floating"] is None and seen["drawn"] == "9,8,4,4" and seen["handles"] == 0
    assert seen["pictureDrawn"] is True
    assert seen["refused"] == [_STILL] * 4, "the nudge, the field, the handle and a press inside"
    assert seen["writes"] == 1 and seen["carry"] is None, "nothing lost, nothing written twice"
    assert seen["newSelection"] == "20,12,5,4"
    assert seen["landed"] == {"applying": None, "writes": 1, "selection": "20,12,5,4", "cells": 20}


def test_a_commit_stopped_by_claudes_turn_or_by_a_changed_pixel_says_so(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const out = {};
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
heard();
const edits0 = edits().length;
press("Enter");
setBusy(true);
await settle(); await settle();
out.claude = [edits().length - edits0, heard().filter((t) => t.includes("Claude")).length, applying];
setBusy(false);
// A selected pixel changed between the lift and the write.
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
pic.ctx.fillStyle = "#0000ff"; pic.ctx.fillRect(9, 9, 1, 1);
heard();
const edits1 = edits().length;
press("Enter"); await settle(); await settle();
out.changed = [edits().length - edits1, heard().filter((t) => t.includes("changed while")).length];
return out;
"""), tmp_path)

    assert seen["claude"] == [0, 1, None] and seen["changed"] == [0, 1]


@pytest.mark.parametrize("keyname,held,route", [("z", {}, "undo"), ("y", {}, "redo"),
                                                ("z", {"shiftKey": True}, "redo")])
def test_ctrl_z_and_redo_with_a_float_cancel_only_the_float_and_the_next_press_acts(
    keyname, held, route, tmp_path,
):
    held = dict(held, ctrlKey=True)
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
T.route("/api/undo", () => ({ status: 409, body: { error: "Nothing to undo" } }));
T.route("/api/redo", () => ({ status: 409, body: { error: "Nothing to redo" } }));
const asked = () => T.requests.filter((r) => r.path.startsWith("/api/ROUTE")).length;
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
heard();
press("KEY", HELD); await settle();
const out = { first: { carry, asked: asked(), said: heard() } };
out.first.writes = edits().length;
press("KEY", HELD); await settle();
out.second = asked();
return out;
""".replace("ROUTE", route).replace("KEY", keyname).replace("HELD", json.dumps(held))), tmp_path)

    assert seen["first"] == {"carry": None, "asked": 0, "said": ["Transform cancelled"], "writes": 0}
    assert seen["second"] == 1


def test_escape_closes_the_innermost_popover_and_does_nothing_else(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
const r0 = sel.rect, out = { order: [] };
openFlyout("selectset", true); showOptionsPopover(true); openViewPanel(true);
const state = () => [flyOpen, $("optpop").hidden === false, $("viewpanel").hidden === false];
// Nothing floating: the popups close one at a time, and the selection stays throughout.
out.start = state();
for (let i = 0; i < 3; i++) { key("Escape"); out.order.push([state(), sel.rect === r0]); }
// A float and a flyout: Escape closes the flyout first, then cancels the float, then lets go.
press("ArrowRight"); await settle();
openFlyout("shapeset", true);
key("Escape"); out.flyout = [flyOpen, Boolean(carry), sel.rect === r0];
key("Escape"); out.float = [Boolean(carry), sel.rect === r0];
key("Escape"); out.last = sel.rect;
return out;
"""), tmp_path)

    assert seen["start"] == ["selectset", True, True]
    assert seen["order"] == [[[None, True, True], True], [[None, False, True], True],
                             [[None, False, False], True]]
    assert seen["flyout"] == [None, True, True] and seen["float"] == [False, True]
    assert seen["last"] is None


def test_play_is_refused_with_a_message_while_a_float_is_up(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
heard();
play();
return { carry: Boolean(carry), playing: Boolean(doc.playing), said: heard() };
"""), tmp_path)

    assert seen["carry"] is True and seen["playing"] is False
    assert len(seen["said"]) == 1 and "transform" in seen["said"][0]


def test_a_lasso_float_commits_over_a_changed_unselected_pixel_and_not_a_changed_selected_one(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40);
const ring = (x, y) => ({ x, y, w: 3, h: 3,
  mask: [[true, true, true], [true, false, true], [true, true, true]] });
const run = async (changeAt) => {
  pic.ctx.clearRect(0, 0, 40, 40); block(pic);
  setTool("select"); key("Escape"); key("Escape");
  sel.rect = ring(8, 8);
  press("ArrowDown"); await settle();
  pic.ctx.fillStyle = "#0000ff"; pic.ctx.fillRect(...changeAt, 1, 1);
  heard();
  const before = edits().length;
  press("Enter"); await settle(); await settle();
  return [edits().length - before, heard().filter((t) => t.includes("changed while")).length];
};
await settle();
return { hole: await run([9, 9]), ring: await run([8, 8]) };
"""), tmp_path)

    assert seen == {"hole": [1, 0], "ring": [0, 1]}


def test_enter_in_a_field_applies_the_value_and_keeps_the_float_and_a_second_enter_commits(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
typeInto("xfw", "6", "enter");
const out = { first: [floatBox(), edits().length] };
await settle();
typeInto("xfw", "7", "enter");                // a float is up now: a new value is applied only
await settle();
out.changed = [floatBox(), Boolean(carry), edits().length];
typeInto("xfw", "7", "enter");                // nothing new typed: this one commits
await settle();
out.second = [Boolean(carry), edits().length];
return out;
"""), tmp_path)

    assert seen == {"first": ["8,8,6,4", 0], "changed": ["8,8,7,4", True, 0], "second": [False, 1]}


def test_copy_during_a_float_copies_what_is_shown_where_it_is_shown(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
pull([12, 12], [16, 16]); await settle();                  // 4 x 4 scaled to 8 x 8
press("ArrowRight");
press("c", { ctrlKey: true }); await settle();
const clip = sel.clip;
return { box: [clip.x, clip.y, clip.rows[0].length, clip.rows.length],
         corner: clip.rows[0][0], second: clip.rows[2][2], reads: reads() };
"""), tmp_path)

    assert seen["box"] == [9, 8, 8, 8], "the 8 x 8 float, one pixel along, not the 4 x 4 layer"
    assert seen["corner"].startswith("#00ff00") and seen["second"].startswith("#ff0000")


def test_a_flip_of_a_scaled_float_is_the_mirror_of_what_is_shown(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
typeInto("xfw", "6"); await settle();      // 4 wide scaled to 6 by nearest neighbour
const greens = (row) => row.map((c, i) => (c.startsWith("#00ff00") ? i : -1)).filter((i) => i >= 0);
const before = greens(carry.built.out[0]);
const shown = carry.built.out.map((row) => row.slice());
shifted("h");
const after = greens(carry.built.out[0]);
const mirror = shown.map((row) => row.slice().reverse());
return { before, after, mirrored: JSON.stringify(carry.built.out) === JSON.stringify(mirror) };
"""), tmp_path)

    assert seen == {"before": [0], "after": [5], "mirrored": True}, "flipping first would give 4 and 5"


def test_a_turned_box_does_not_snap_and_the_same_drag_unturned_does(tmp_path):
    seen = _run(_xform("""
const pic = sprite(64, 64); block(pic); await settle();
cam.snap = true;
viewOf().guides.y = [30];
// The bottom middle handle of the 4 x 4 box at 8, 8, dragged down to 0.6 from the guide.
const dragged = async (turn) => {
  select(8, 8, 11, 11);
  if (turn) typeInto("xfangle", "180");
  fire("pointerdown", at(10, 12)); await settle();
  fire("pointermove", at(10, 29.4));
  const out = [drag.xform && drag.xform.name, drag.snapped && drag.snapped.y];
  fire("pointerup", at(10, 29.4));
  return out;
};
const out = { plain: await dragged(false) };
key("Escape");
out.turned = await dragged(true);
return out;
"""), tmp_path)

    assert seen["plain"] == ["s", 30]
    assert seen["turned"][1] is None and seen["turned"][0] is not None


def test_a_move_partly_off_the_canvas_cuts_art_and_selection_and_wholly_off_is_refused(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic, 34, 8); await settle();
const out = {};
select(34, 8, 37, 11);
press("ArrowRight"); press("ArrowRight"); press("ArrowRight"); await settle();   // x = 37
out.part = [floatBox(), carry.note, carry.warn];
heard();
press("Enter"); await settle();
out.written = [edits().length, written(0).filter((c) => !c.endsWith("#00000000")).length,
               written(0).filter((c) => c.endsWith("#00000000")).length];
out.selection = box(sel.rect);
pic.ctx.clearRect(0, 0, 40, 40); block(pic, 34, 8);
select(34, 8, 37, 11);
press("ArrowRight", { shiftKey: true }); await settle();                           // x = 42
out.wholly = [carry.note, carry.warn];
heard();
press("Enter"); await settle();
out.refused = [edits().length, Boolean(carry), heard().length];
return out;
"""), tmp_path)

    assert seen["part"] == ["37,8,4,4", "", "Part is off the canvas and will be cut"]
    assert seen["written"] == [1, 12, 12], "three columns put down, the four old ones' pixels erased"
    assert seen["selection"] == "37,8,3,4"
    assert seen["wholly"] == ["Off the canvas: move it back in to apply", ""]
    assert seen["refused"] == [1, True, 1], "no second write, the float kept, one message"


def test_a_selection_over_65536_pixels_is_refused_before_any_read(tmp_path):
    seen = _run(_xform("""
const pic = sprite(300, 300); await settle();
setTool("select");
sel.rect = { x: 0, y: 0, w: 300, h: 300 };            // 90,000 pixels
heard(); const reads0 = reads();
press("ArrowRight"); await settle();
return { carry, reads: reads() - reads0, said: heard() };
"""), tmp_path)

    assert seen["carry"] is None and seen["reads"] == 0
    assert len(seen["said"]) == 1 and "90,000" in seen["said"][0]


def test_alt_on_a_handle_scales_from_the_centre_instead_of_picking_a_colour(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
pen.ink = "#123456";
select(8, 8, 15, 15);
fire("pointerdown", at(16, 16, { altKey: true })); await settle();
const grabbed = drag.xform && drag.xform.name;
fire("pointermove", at(18, 18, { altKey: true }));
const box1 = floatBox();
fire("pointerup", at(18, 18, { altKey: true }));
return { grabbed, box: box1, ink: pen.ink };
"""), tmp_path)

    assert seen == {"grabbed": "se", "box": "6,6,12,12", "ink": "#123456"}


def test_angles_are_whole_tenths_of_a_degree(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
const out = {};
for (const text of ["30.04", "30.06", "-0.04", "359.97", "-90", "0.3"]) {
  typeInto("xfangle", text); out[text] = carry.t.angle;
}
typeInto("xfangle", "30"); shifted("h"); out.flipped = carry.t.angle;
return out;
"""), tmp_path)

    assert seen == {"30.04": 30, "30.06": 30.1, "-0.04": 0, "359.97": 0, "-90": 270, "0.3": 0.3,
                    "flipped": 330}


_CHANGED = "The transform was not applied because the frame, layer or file changed."
_REREAD = "The transform was not applied because the sprite was read again."
_QUEUED = {
    "nothing drops it": ("", None),
    "the next frame by key": ('key(".")', _CHANGED),
    "a frame cell": ("cellClick(2)", _CHANGED),
    "another layer": ('doc.layer = "Other"; key("Enter")', _CHANGED),
    "another file": ('openFile("b.aseprite")', _REREAD),
    "the sprite read again": ("openFile(doc.file, true)", _REREAD),
    # Issue 311: a reworded sentence here passed while only "Claude started drawing" was
    # checked, so each message is pinned whole.
    "Claude's turn": ("setBusy(true)", "Claude started drawing, so the transform was cancelled."),
    "a replaced selection": ("sel.rect = { x: 0, y: 0, w: 2, h: 2 }",
                             "The transform was cancelled because the selection changed."),
    "a failed lift read": ("failing = true", "The transform was not applied: boom"),
    "Escape": ('key("Escape")', "The transform was not applied."),
    "Ctrl+Z": ('press("z", { ctrlKey: true })', "Transform cancelled"),
}


@pytest.mark.parametrize("how", list(_QUEUED))
def test_an_enter_queued_while_the_lift_is_read_writes_once_or_says_once_why_not(how, tmp_path):
    drop, expected = _QUEUED[how]
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }];
T.route("/api/undo", () => ({ status: 409, body: { error: "Nothing to undo" } }));
// The cells of the frame strip, to click one as a person does.
const made = [];
document.createElement = (tag) => {
  const node = { tag, children: [], className: "", textContent: "", dataset: {}, style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, setAttribute() {},
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    getContext: () => ({ clearRect() {}, fillRect() {}, putImageData() {}, drawImage() {},
      createImageData: (w, h) => ({ data: new Uint8ClampedArray(w * h * 4) }) }) };
  made.push(node);
  return node;
};
showReel();
const cellClick = (n) => made.filter((x) => x.title && x.title.startsWith("Frame " + n)).pop().onclick();
// The lift's read is held back, so the Enter comes in while it is still being read.
let failing = false;
const gate = T.deferred();
const lifted = Array.from({ length: 4 }, () => Array(4).fill("#ff0000ff"));
T.route("/api/pixels", async () => {
  await gate.promise;
  return failing ? { status: 500, body: { error: "boom" } } : { status: 200, body: { rows: lifted } };
});
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
heard();
const before = edits().length;
key("Enter"); await settle();
const queued = Boolean(carry && carry.whenRead), writesBefore = edits().length - before;
DROP;
gate.go(); await settle(); await settle();
return { queued, writesBefore, writes: edits().length - before, said: heard(), carry: Boolean(carry) };
""".replace("DROP", drop or "0")), tmp_path)

    assert seen["queued"] is True and seen["writesBefore"] == 0 and seen["carry"] is False
    if expected is None:
        assert seen["writes"] == 1 and seen["said"] == [], "one write when the read lands"
    else:
        assert seen["writes"] == 0 and len(seen["said"]) == 1, "nothing written, one message"
        assert seen["said"] == [expected], "the whole sentence: a reworded one is a change"


def test_play_pressed_while_an_enter_is_still_being_read_says_the_transform_is_being_applied(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
const gate = T.deferred();
const rows = Array.from({ length: 4 }, () => Array(4).fill("#ff0000ff"));
T.route("/api/pixels", async () => { await gate.promise; return { status: 200, body: { rows } }; });
select(8, 8, 11, 11);
press("ArrowRight"); await settle();
key("Enter"); await settle();
const queued = Boolean(carry && carry.whenRead);
heard();
await play(); await settle();
const out = { queued, said: heard() };
gate.go(); await settle(); await settle();
return out;
"""), tmp_path)

    assert seen["queued"] is True
    assert len(seen["said"]) == 1 and "being applied" in seen["said"][0], seen["said"]


def test_a_flip_pressed_while_a_handle_is_dragged_is_refused_with_a_message_and_writes_nothing(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
fire("pointerdown", at(12, 12));
for (let i = 1; i <= 4; i++) fire("pointermove", at(12 + i, 12 + i));
await settle();
heard();
const before = edits().length;
const dragging = Boolean(drag.xform);
$("fliph").onclick(); await settle();
const out = { dragging, writes: edits().length - before, said: heard(), still: Boolean(drag.xform) };
fire("pointerup", at(16, 16)); await settle();
return out;
"""), tmp_path)

    assert seen["dragging"] is True and seen["still"] is True
    assert seen["writes"] == 0, "the flip is not sent"
    assert seen["said"] == ["Finish dragging the transform handle first."], seen["said"]


def test_copy_of_a_float_partly_off_the_canvas_is_cut_and_paste_puts_back_what_was_shown(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
typeInto("xfx", "-2"); await settle();           // 4 x 4 with two columns left of the canvas
heard();
press("c", { ctrlKey: true }); await settle();
const k = sel.clip;
const out = { said: heard(), clip: k && [k.x, k.y, k.rows[0].length, k.rows.length] };
// Nothing selected, so the paste lands where the copy came from.
key("Escape"); key("Escape");
const before = edits().length;
press("v", { ctrlKey: true }); await settle();
out.written = written(before).slice().sort();
return out;
"""), tmp_path)

    assert seen["said"] == ["Copied"] and seen["clip"] == [0, 8, 2, 4]
    # Columns 0 and 1 of the canvas, rows 8 to 11: the green marker was off the canvas.
    assert seen["written"] == sorted(f"{x},{y}=#ff0000" for x in (0, 1) for y in range(8, 12))


def test_copy_of_a_float_wholly_off_the_canvas_copies_nothing_and_says_so(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
typeInto("xfx", "-10"); await settle();
sel.clip = null;
heard();
press("c", { ctrlKey: true }); await settle();
return { said: heard(), clip: sel.clip, kept: Boolean(carry) };
"""), tmp_path)

    assert seen["clip"] is None and seen["kept"] is True
    assert seen["said"] == ["None of it is on the canvas, so nothing was copied."]


_NOUNS = {
    "transform": ('select(8, 8, 11, 11); press("ArrowRight"); await settle(); key("Enter")',
                  "That transform"),
    "selection change": ('select(8, 8, 11, 11); shifted("h")', "That change to the selection"),
    "erase": ('select(8, 8, 11, 11); key("Delete")', "That erase"),
    "paste": ('select(8, 8, 11, 11); sel.clip = { x: 8, y: 8, rows: [["#ff0000ff"]], mask: null }; '
              'press("v", { ctrlKey: true })', "That paste"),
    "stroke": ("setTool('pencil'); fire('pointerdown', over(20, 20)); fire('pointerup', over(20, 20))",
               "That stroke"),
}


@pytest.mark.parametrize("what", list(_NOUNS))
def test_a_refused_write_is_named_for_what_was_asked(what, tmp_path):
    todo, start = _NOUNS[what]
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
T.route("/api/edit", () => ({ status: 500, body: { error: "disk full" } }));
heard();
TODO;
await settle(); await settle();
return heard();
""".replace("TODO", todo)), tmp_path)

    assert seen == [start + " was not saved. disk full"]


def test_while_a_handle_is_dragged_nothing_is_built_and_it_is_built_once_on_release(tmp_path):
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic); await settle();
// Every result worked out from the lifted pixels goes through transformChange(...).grid.
const real = transformChange;
let builds = 0;
transformChange = (t, fine) => {
  const change = real(t, fine), grid = change.grid;
  change.grid = (...args) => { builds += 1; return grid(...args); };
  return change;
};
const out = {};
select(8, 8, 11, 11);
fire("pointerdown", at(12, 12)); await settle();          // the corner handle: the lift is built
builds = 0;
for (let i = 1; i <= 8; i++) fire("pointermove", at(12 + i * 0.5, 12 + i * 0.5));
out.duringScale = builds;
out.sketch = [carry.sketch, carry.note, carry.hint];
fire("pointerup", at(16, 16));
out.onRelease = builds; builds = 0;
out.box = floatBox();
const before = edits().length;
key("Enter"); await settle();
out.commitBuilds = builds;                                // the write's own build, from a fresh read
out.writes = edits().length - before;
out.cells = written(before).filter((c) => c.endsWith("#ff0000") || c.endsWith("#00ff00")).sort();

// A turn handle is the same.
pic.ctx.clearRect(0, 0, 40, 40); block(pic);
select(8, 8, 11, 11);
const k = 1 + (TURN_GAP / cam.zoom) / Math.hypot(2, 2);
fire("pointerdown", at(10 + 2 * k, 10 - 2 * k)); await settle();
builds = 0;
for (let deg = 5; deg <= 40; deg += 5) {
  const a = (-45 + deg) * Math.PI / 180;
  fire("pointermove", at(10 + 6 * Math.cos(a), 10 + 6 * Math.sin(a)));
}
out.duringTurn = builds;
fire("pointerup", at(10 + 6 * Math.cos(-5 * Math.PI / 180), 10 + 6 * Math.sin(-5 * Math.PI / 180)));
out.turnOnRelease = builds;
return out;
"""), tmp_path)

    assert seen["duringScale"] == 0 and seen["sketch"] == [True, "", ""]
    assert seen["onRelease"] == 1 and seen["box"] == "8,8,8,8"
    assert seen["commitBuilds"] == 1 and seen["writes"] == 1
    # 4 x 4 scaled to 8 x 8 by nearest neighbour, worked out here from the picture itself:
    # every pixel becomes a 2 x 2 block, and the green marker the one at the top left.
    expected = [f"{x},{y}=" + ("#00ff00" if x < 10 and y < 10 else "#ff0000")
                for x in range(8, 16) for y in range(8, 16)]
    assert seen["cells"] == sorted(expected)
    assert seen["duringTurn"] == 0 and seen["turnOnRelease"] == 1


def test_the_stage_paints_at_every_zoom_and_pixel_ratio_with_every_view_aid_and_state(tmp_path):
    seen = _run(_xform("""
const pic = sprite(32, 24); block(pic); await settle();
const sizes = ZOOMS.slice(), ratios = [1, 1.25, 1.5, 2];
// A stage of a real size for the painting: the stub's box is empty, and nothing would be
// laid out in it. The states are made with the stub's box, as the other tests make theirs.
const emptyBox = view.getBoundingClientRect;
const realBox = () => ({ width: 640, height: 480, left: 0, top: 0, right: 640, bottom: 480 });
const aids = {
  grid: () => { cam.grid = true; viewOf().grid.on = true; },
  tiled: () => { cam.tiled = "both"; },
  onion: () => { cam.onion = true; doc.onion = [{ alpha: 0.3, picture: doc.buf }]; },
  rulers: () => { cam.rulers = true; viewOf().guides.x = [5]; viewOf().guides.y = [7]; },
  mini: () => { cam.mini = true; },
  reference: () => { Object.assign(ref, { bitmap: { width: 8, height: 8 }, shown: true, above: true }); },
  symmetry: () => { pen.symmetry = "both"; viewOf().axisX = 32; viewOf().axisY = 24; },
};
const reset = () => {
  cam.grid = false; cam.tiled = "off"; cam.onion = false; doc.onion = []; cam.rulers = false;
  viewOf().guides.x = []; viewOf().guides.y = []; viewOf().grid.on = false; cam.mini = false;
  ref.bitmap = null; pen.symmetry = "off"; viewOf().axisX = null; viewOf().axisY = null;
};
const configs = [["none", []], ["all", Object.keys(aids)], ...Object.keys(aids).map((k) => [k, [k]])];
const states = {
  selection: () => { select(8, 8, 11, 11); },
  lasso: () => {
    setTool("lasso"); key("Escape"); key("Escape");
    const ring = [[true, true, true], [true, false, true], [true, true, true]];
    sel.rect = { x: 8, y: 8, w: 3, h: 3, mask: ring };
  },
  float: async () => { select(8, 8, 11, 11); press("ArrowRight"); await settle(); },
  "float mid-drag": async () => {
    select(8, 8, 11, 11);
    fire("pointerdown", at(12, 12)); await settle();
    fire("pointermove", at(15, 15));
  },
};
const out = { paints: 0, states: {} };
for (const [state, make] of Object.entries(states)) {
  reset(); cam.zoom = 8; window.devicePixelRatio = 1; view.getBoundingClientRect = emptyBox;
  await make();
  view.getBoundingClientRect = realBox;
  out.states[state] = { carrying: Boolean(carry), dragging: Boolean(drag.xform),
    selected: Boolean(sel.rect) };
  for (const [name, on] of configs) {
    reset(); for (const k of on) aids[k]();
    for (const zoom of sizes) for (const ratio of ratios) {
      cam.zoom = zoom; window.devicePixelRatio = ratio;
      paint(spy({}));
      out.paints += 1;
    }
  }
  // The same through the page's own frame queue: asked for, then run when the page settles.
  draw(); await settle();
  view.getBoundingClientRect = emptyBox; cam.zoom = 8; window.devicePixelRatio = 1;
  if (drag.on) fire("pointerup", at(15, 15));
  key("Escape"); key("Escape");
}
out.zoomSteps = sizes.length;
return out;
"""), tmp_path)

    assert seen["zoomSteps"] == 15 and seen["paints"] == 4 * 9 * 15 * 4
    assert seen["states"] == {
        "selection": {"carrying": False, "dragging": False, "selected": True},
        "lasso": {"carrying": False, "dragging": False, "selected": True},
        "float": {"carrying": True, "dragging": False, "selected": True},
        "float mid-drag": {"carrying": True, "dragging": True, "selected": True},
    }


# A page of real nodes for the conversation: the harness's stubs would hide what a reply is
# built from. Every property a node is given, every attribute and every tag is recorded,
# so a test can say what a reply may contain.
_CHAT = r"""
class TextNode { constructor(text) { this.nodeType = 3; this.textContent = text; } }
const given = new Set(), attributes = [], tags = new Set();
class Element {
  constructor(tag) {
    this.nodeType = 1; this.tag = tag; this.kids = []; this.dataset = {}; this.className = "";
    this.scrollTop = 0; this.scrollHeight = 0; this.clientHeight = 0; this.parent = null;
    this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
  }
  querySelector(tag) {
    for (const k of this.kids) {
      if (k.nodeType !== 1) continue;
      if (k.tag === tag) return k;
      const deeper = k.querySelector(tag);
      if (deeper) return deeper;
    }
    return null;
  }
  get textContent() { return this.kids.map((k) => k.textContent).join(""); }
  set textContent(value) { this.kids = [new TextNode(String(value))]; }
  get children() { return this.kids.filter((k) => k.nodeType === 1); }
  get lastElementChild() { const c = this.children; return c.length ? c[c.length - 1] : null; }
  get firstElementChild() { return this.children[0] || null; }
  append(...items) {
    for (const item of items) {
      const node = typeof item === "string" ? new TextNode(item) : item;
      if (node.nodeType === 1) node.parent = this;
      this.kids.push(node);
    }
  }
  replaceChildren(...items) { this.kids = []; this.append(...items); }
  remove() { if (this.parent) this.parent.kids = this.parent.kids.filter((k) => k !== this); }
  setAttribute(name, value) { attributes.push([name, String(value)]); }
  querySelectorAll(selector) {
    const wanted = selector.split(".").filter(Boolean), out = [];
    const walk = (node) => node.kids.forEach((k) => {
      if (k.nodeType !== 1) return;
      if (wanted.every((w) => k.className.split(" ").includes(w))) out.push(k);
      walk(k);
    });
    walk(this);
    return out;
  }
}
const makeElement = (tag) => {
  tags.add(tag);
  const mine = ["kids", "parent", "scrollTop", "scrollHeight", "clientHeight", "classList"];
  return new Proxy(new Element(tag), {
    set(t, k, v) { if (!mine.includes(k)) given.add(String(k)); t[k] = v; return true; },
  });
};
document.createElement = makeElement;
document.createTextNode = (text) => new TextNode(String(text));
const logNode = makeElement("div");
const realById = document.getElementById;
document.getElementById = (id) => (id === "log" ? logNode : id === "starters" ? null : realById(id));
// What a node is, as plain data: tags and classes down to the text.
const describe = (node) => (node.nodeType === 3 ? node.textContent
  : { t: node.tag, c: node.className, k: node.kids.map(describe) });
const everyElement = (node, out = []) => {
  for (const k of node.kids) if (k.nodeType === 1) { out.push(k); everyElement(k, out); }
  return out;
};
// A reply as the page draws it once it is whole: a text event, then the turn's end.
const reply = (text) => {
  logNode.kids = [];
  render({ type: "text", text }, false);
  render({ type: "done" }, false);
  return logNode.lastElementChild;
};
"""


def _chat(body: str):
    return _CHAT + body


_ATTACKS = {
    "an image that runs script": ("<img src=x onerror=alert(1)>", "<img src=x onerror=alert(1)>"),
    "a script element": ("<script>alert(1)</script>", "<script>alert(1)</script>"),
    "a javascript link": ("[x](javascript:alert(1))", "[x](javascript:alert(1))"),
    "a remote image": ("![x](http://evil.example/x.png)", "![x](http://evil.example/x.png)"),
    "an autolink": ("<http://evil.example/> and https://evil.example/", "<http://evil.example/> and https://evil.example/"),
    "html entities": ("&lt;b&gt; &amp; &#60;script&#62; &quot;", "&lt;b&gt; &amp; &#60;script&#62; &quot;"),
    "a heading": ("# Title\n## Smaller", "# Title\n## Smaller"),
    "a table": ("| a | b |\n|---|---|\n| 1 | 2 |", "| a | b |\n|---|---|\n| 1 | 2 |"),
    "markers inside code": ("`<b>**x**</b>` and **b**", "<b>**x**</b> and b"),
    "an unclosed bold": ("**open and *nested", "**open and *nested"),
    "nested markers": ("**bold *both* still** and _it *x* it_", "bold both still and it x it"),
    "an unclosed fence": ("```\nconst a = 1;\nnever closed", "const a = 1;\nnever closed"),
    "a fence with html inside": ("```\n<img src=x onerror=1>\n```", "<img src=x onerror=1>"),
    "numbers out of order": ("3. c\n1. a\n2. b", "cab"),
    "mixed lists": ("- a\n- b\n\n1. c\n2. d", "abcd"),
    "carriage returns": ("one\r\n\r\ntwo **b**\r\nthree", "onetwo b\nthree"),
    "snake_case names": ("use draw_pixel_map and get_pixels_now", "use draw_pixel_map and get_pixels_now"),
    "stars that are not emphasis": ("2 * 3 * 4 and a ** b", "2 * 3 * 4 and a ** b"),
    "a very long line": ("x" * 300000, "x" * 300000),
}
_ALLOWED_TAGS = ["code", "div", "em", "li", "ol", "p", "pre", "strong", "ul"]


@pytest.mark.parametrize("name", list(_ATTACKS))
def test_a_reply_builds_only_safe_nodes_whatever_it_says(name, tmp_path):
    source, shown = _ATTACKS[name]
    seen = _run(_chat("""
const source = SOURCE;
const root = reply(source);
const nodes = everyElement(root);
return {
  tags: [...tags].sort(),
  assigned: [...given].sort(),
  attributes,
  classes: [...new Set(nodes.map((n) => n.className))].sort(),
  root: root.className,
  text: root.textContent.replace(/\\r/g, ""),
  hrefs: nodes.filter((n) => "href" in n || "src" in n).length,
  logKids: logNode.children.length,
};
""".replace("SOURCE", json.dumps(source))), tmp_path)

    assert set(seen["tags"]) <= set(_ALLOWED_TAGS) | {"div"}, "nothing but the allowed kinds of element"
    # Nothing is set on a node but its class, its text and an ordered list's first number
    # (and `raw`, the page's own note of a reply's text, which is no attribute).
    assert set(seen["assigned"]) <= {"className", "textContent", "start", "raw"}
    assert seen["attributes"] == []
    assert set(seen["classes"]) <= {"", "msg reply"}, "no class but the reply's own"
    assert seen["root"] == "msg reply" and seen["hrefs"] == 0 and seen["logKids"] == 1
    assert seen["text"] == shown.replace("\r", "")


def test_a_reply_is_read_by_what_it_says_and_never_as_markup(tmp_path):
    seen = _run(_chat("""
const out = {};
const shape = (text) => describe(reply(text)).k;
out.bold = shape("a **b** c");
out.italic = shape("an *i* and _j_");
out.code = shape("a `c` b");
out.fence = shape("```\\nx = 1\\n```");
out.ordered = shape("3. a\\n4. b");
out.unordered = shape("- a\\n* b\\n+ c");
out.link = shape("[x](http://e.example)");
out.listStart = given.has("start");
return out;
"""), tmp_path)

    def p(*kids):
        return {"t": "p", "c": "", "k": list(kids)}

    def tag(name, *kids):
        return {"t": name, "c": "", "k": list(kids)}

    assert seen["bold"] == [p("a ", tag("strong", "b"), " c")]
    assert seen["italic"] == [p("an ", tag("em", "i"), " and ", tag("em", "j"))]
    assert seen["code"] == [p("a ", tag("code", "c"), " b")]
    assert seen["fence"] == [tag("pre", tag("code", "x = 1"))]
    assert seen["ordered"] == [tag("ol", tag("li", "a"), tag("li", "b"))] and seen["listStart"] is True
    assert seen["unordered"] == [tag("ul", tag("li", "a"), tag("li", "b"), tag("li", "c"))]
    assert seen["link"] == [p("[x](http://e.example)")]


def test_a_200_kb_reply_is_drawn_whole_and_quickly(tmp_path):
    seen = _run(_chat("""
const source = "lorem **ipsum** `x` dolor _sit_ amet\\n\\n- one\\n- two\\n\\n".repeat(4000);
const t0 = Date.now();
const root = reply(source);
return { ms: Date.now() - t0, size: source.length, blocks: root.children.length,
         text: root.textContent.length };
"""), tmp_path)

    assert seen["size"] > 190_000 and seen["blocks"] == 8000
    assert seen["ms"] < 3000, "a long reply must not freeze the page"
    expected = len("lorem ipsum x dolor sit amet" "onetwo") * 4000
    assert seen["text"] == expected


def test_a_reply_of_markers_that_never_close_does_not_freeze_the_page(tmp_path):
    seen = _run(_chat("""
const t0 = Date.now();
const root = reply("**a ".repeat(25000));
return { ms: Date.now() - t0, text: root.textContent.length };
"""), tmp_path)

    assert seen["text"] == 100_000 and seen["ms"] < 2000


# Replies as they arrive: a few characters at a time, then the turn's end.
_STREAMED = [
    "Here is **bold** and `code` and _it_.\n\nSecond paragraph with *two* parts.\n\n- one\n- two\n\nDone.",
    "Steps:\n\n1. first\n2. second\n\n```\nlet a = 1;\n\nlet b = 2;\n```\n\nThat is all.",
    "**unclosed at the end and a `tick",
    "a\n\n\n\nb\n\n- x\n  continues\n- y",
]


@pytest.mark.parametrize("which", range(len(_STREAMED)))
def test_a_reply_arriving_in_pieces_never_loses_text_and_ends_as_the_whole_reply_draws(which, tmp_path):
    seen = _run(_chat("""
const source = SOURCE;
const bare = (text) => text.replace(/[*_`\\s\\d.+-]/g, "");
// Where the finished blocks end, worked out here: the last blank line outside a code fence.
const finished = (text) => {
  let open = false, cut = 0, at = 0;
  for (const line of text.split("\\n")) {
    const end = at + line.length + 1;
    if (/^ {0,3}```/.test(line)) open = !open;
    else if (!open && line.trim() === "" && end <= text.length) cut = end;
    at = end;
  }
  return cut;
};
const out = { counts: [], lost: [], tails: [], wrongTail: 0 };
logNode.kids = [];
let shown = "";
for (let n = 1; n <= source.length; n++) {
  render({ type: "text", text: source[n - 1] }, true);
  shown += source[n - 1];
  const node = logNode.lastElementChild;
  const arriving = node.children.filter((k) => k.className === "arriving");
  out.counts.push(node.children.length - arriving.length);
  if (bare(node.textContent) !== bare(shown)) out.lost.push(n);
  const rest = shown.slice(finished(shown));
  if ((arriving.length ? arriving[0].textContent : "") !== rest) out.wrongTail += 1;
}
render({ type: "done" }, false);
out.final = JSON.stringify(describe(logNode.lastElementChild));
out.once = JSON.stringify(describe(reply(source)));
return out;
""".replace("SOURCE", json.dumps(_STREAMED[which]))), tmp_path)

    counts = seen["counts"]
    steady = all(counts[i + 1] >= counts[i] for i in range(len(counts) - 1))
    assert steady, "a finished block is never taken back"
    assert seen["lost"] == [], "no text lost at any prefix"
    assert seen["wrongTail"] == 0, "what is not finished shows as it came, and nothing else does"
    assert seen["final"] == seen["once"], "the streamed reply ends as the one-shot reply"


# The working line beside Stop. `ticking` counts the page's one-second timers; a stream is
# fed to `send` a piece at a time, so a turn can be ended in any way.
_WORKING = r"""
const ticking = () => T.pending().filter((t) => t.every && t.ms === 1000).length;
const line = () => $("working").textContent;
$("working").textContent = "";                      // as the markup has it
const clock = { now: 1000000 };
Date.now = () => clock.now;
// What follows a turn (reading the state and the files again) is not what is under test.
refresh = async () => null;
loadFiles = async () => [];
const originalFetch = fetch;
let pieces = null, readFails = false, hold = null;
fetch = (path, options) => {
  if (!String(path).startsWith("/api/chat") || !pieces) return originalFetch(path, options);
  const queue = pieces;
  return Promise.resolve({ ok: true, status: 200, json: async () => ({}), body: { getReader: () => ({
    read: async () => {
      if (queue.length) return { done: false, value: queue.shift() };
      if (hold) await hold.promise;
      if (readFails) throw new Error("cut off");
      return { done: true };
    } }) } });
};
TextDecoder = class { decode(value) { return typeof value === "string" ? value : ""; } };
const sse = (event) => "data: " + JSON.stringify(event) + "\n\n";
"""


def _working(body: str):
    return _chat(_WORKING + body)


def test_the_working_line_counts_the_turns_time_and_says_what_is_arriving(tmp_path):
    seen = _run(_working("""
const out = { idle: line(), timers: [ticking()] };
setBusy(true);
out.timers.push(ticking());
out.start = line();
clock.now += 65000; showWorking(); out.minute = line();
const says = (event) => { render(event, true); return line(); };
out.thinking = says({ type: "arriving", what: "thinking" });
out.thought = says({ type: "thinking", text: "12345" });
out.thoughtMore = says({ type: "thinking", text: "678" });
out.writing = says({ type: "arriving", what: "text" });
out.text = says({ type: "text", text: "hello" });
out.call = says({ type: "arriving", what: "tool", name: "draw_pixel_map", size: 0 });
out.callSize = says({ type: "arriving", what: "tool", name: "draw_pixel_map", size: 1536 });
out.callBig = says({ type: "arriving", what: "tool", name: "draw_pixel_map", size: 12000 });
out.unnamed = says({ type: "arriving", what: "tool", name: null, size: 40 });
out.hostile = says({ type: "arriving", what: "tool", name: "<b>x</b>", size: 1 });
out.running = says({ type: "tool_call", name: "draw_line", input: {} });
out.waiting = says({ type: "tool_result", name: "draw_line", text: "ok" });
setBusy(false);
out.after = line(); out.timers.push(ticking());
return out;
"""), tmp_path)

    assert seen["idle"] == "" and seen["timers"] == [0, 1, 0] and seen["after"] == ""
    assert seen["start"] == "Working 0:00" and seen["minute"] == "Working 1:05"
    assert seen["thinking"] == "Working 1:05, thinking"
    assert seen["thought"] == "Working 1:05, thinking, 5 characters so far"
    assert seen["thoughtMore"] == "Working 1:05, thinking, 8 characters so far"
    assert seen["writing"] == seen["text"] == "Working 1:05, writing a reply"
    assert seen["call"] == "Working 1:05, writing a call to draw_pixel_map"
    assert seen["callSize"] == "Working 1:05, writing a call to draw_pixel_map, 1.5k characters so far"
    assert seen["callBig"].endswith("12.0k characters so far")
    assert seen["unnamed"] == "Working 1:05, writing a call to a tool, 40 characters so far"
    assert seen["hostile"] == "Working 1:05, writing a call to <b>x</b>, 1 characters so far", "as text"
    assert seen["running"] == "Working 1:05, running draw_line"
    assert seen["waiting"] == "Working 1:05, waiting for Claude"


_ENDINGS = {
    "the stream ends": ("", False),
    "the connection is cut": ("", True),
    "the studio refuses": ("refuse", False),
    "the studio is not answering": ("down", False),
}


@pytest.mark.parametrize("how", list(_ENDINGS))
def test_the_working_timer_is_cleared_whichever_way_a_turn_ends(how, tmp_path):
    mode, cut = _ENDINGS[how]
    seen = _run(_working("""
const mode = MODE;
readFails = CUT;
hold = T.deferred();
pieces = [sse({ type: "arriving", what: "text" }), sse({ type: "text", text: "hi" })];
if (mode === "refuse") {
  T.route("/api/chat", () => ({ status: 500, body: { error: "no" } }));
  pieces = null;
}
if (mode === "down") { T.route("/api/chat", () => ({ reject: "down" })); pieces = null; }
const out = {};
const turn = send("draw a cat");
await T.settle();
out.during = [ticking(), app.busy, line()];
hold.go();
await turn;
await T.settle();
out.after = [ticking(), app.busy, line()];
// A second turn starts clean: one timer, and the line begins again.
clock.now += 90000;
hold = T.deferred(); readFails = false;
T.route("/api/chat", () => ({ status: 200, body: {} }));
pieces = [sse({ type: "arriving", what: "thinking" })];
const again = send("again");
await T.settle();
out.second = [ticking(), line()];
hold.go();
await again;
await T.settle();
out.end = [ticking(), app.busy, line()];
return out;
""".replace("MODE", json.dumps(mode)).replace("CUT", "true" if cut else "false")), tmp_path)

    if how in ("the stream ends", "the connection is cut"):
        assert seen["during"] == [1, True, "Working 0:00, writing a reply"]
        assert seen["second"] == [1, "Working 0:00, thinking"], "a new turn counts from its own start"
    else:
        assert seen["during"][1] is False, "refused before it began"
    assert seen["after"] == [0, False, ""], "no timer, not busy, no line"
    assert seen["end"] == [0, False, ""]


def test_one_timer_at_most_across_turns_stop_and_a_file_switch(tmp_path):
    seen = _run(_working("""
const out = [];
const note = (what) => out.push([what, ticking()]);
setBusy(true); note("start");
setBusy(true); note("start again");
await openFile("b.aseprite"); note("a file opened mid-turn");
doc.file = "c.aseprite"; note("another file");
setBusy(false); note("stopped");
setBusy(false); note("stopped again");
setBusy(true); note("a second turn");
setBusy(false); note("its end");
return out;
"""), tmp_path)

    assert seen == [["start", 1], ["start again", 1], ["a file opened mid-turn", 1], ["another file", 1],
                    ["stopped", 0], ["stopped again", 0], ["a second turn", 1], ["its end", 0]]


def test_arriving_events_after_the_turn_ended_or_replayed_do_not_start_the_working_line(tmp_path):
    seen = _run(_working("""
const out = {};
// Not busy: a late event from a turn that is over.
for (const event of [{ type: "arriving", what: "tool", name: "draw_line", size: 5 },
                     { type: "thinking", text: "abc" }, { type: "text", text: "x" },
                     { type: "tool_call", name: "draw_line", input: {} },
                     { type: "tool_result", name: "t", text: "" }]) {
  render(event, true);
}
out.late = [line(), ticking(), working.what];
// Replayed from the transcript (live is false), even while a turn is on.
setBusy(true);
const before = JSON.stringify(working);
for (const event of [{ type: "thinking", text: "abc" }, { type: "tool_call", name: "draw_line", input: {} },
                     { type: "arriving", what: "tool", name: "x", size: 3 }]) {
  render(event, false);
}
out.replayed = [JSON.stringify(working) === before, line()];
setBusy(false);
out.ended = [line(), ticking()];
return out;
"""), tmp_path)

    assert seen["late"] == ["", 0, ""] and seen["ended"] == ["", 0]
    assert seen["replayed"] == [True, "Working 0:00"]


def test_the_sprite_is_filled_as_whole_pixel_patterns_at_every_zoom_ratio_and_pan(tmp_path):
    seen = _run(_xform("""
const pic = sprite(32, 24); block(pic); await settle();
const realBox = () => ({ width: 640, height: 480, left: 0, top: 0, right: 640, bottom: 480 });
view.getBoundingClientRect = realBox;
// A drawing context that keeps what was filled with a pattern, and what the pattern was.
const record = () => {
  const fills = [], target = {};
  const ctx = new Proxy(target, {
    get(t, k) {
      if (k in t) return t[k];
      if (k === "createPattern") {
        return (picture) => {
          const p = { picture, transform: null, setTransform(m) { p.transform = m; } };
          return p;
        };
      }
      if (k === "fillRect") {
        return (x, y, w, h) => {
          const style = t.fillStyle;
          if (style && style.picture) fills.push({ picture: style.picture, m: style.transform, x, y, w, h });
        };
      }
      if (k === "measureText") return () => ({ width: 10 });
      return () => {};
    },
    set(t, k, v) { t[k] = v; return true; } });
  return { ctx, fills };
};
const out = { runs: 0, partly: 0, whole: 0, bad: [] };
const pans = [[0, 0], [0.37, -0.61], [11.5, 7.25], [-20.3, 30.9], [400, 300]];
for (const zoom of ZOOMS) for (const ratio of [1, 1.25, 1.5, 2]) for (const [px, py] of pans) {
  cam.zoom = zoom; cam.x = px; cam.y = py; window.devicePixelRatio = ratio;
  const L = stageLayout(), { ctx, fills } = record();
  paint(ctx);
  const mine = fills.filter((f) => f.picture === doc.buf);
  out.runs += 1;
  const tag = [zoom, ratio, px, py].join(" ");
  const sees = L.ox < L.cw && L.ox + doc.w * L.cell > 0 && L.oy < L.ch && L.oy + doc.h * L.cell > 0;
  if (L.cell < 1 || !sees) {
    if (mine.length) out.bad.push(["filled when it should not", tag]);
    continue;
  }
  if (mine.length !== 1) { out.bad.push(["fills", mine.length, tag]); continue; }
  const f = mine[0], m = f.m;
  const isWhole = [m.e, m.f, m.a, m.d, f.x, f.y, f.w, f.h].every(Number.isInteger);
  if (!isWhole) out.bad.push(["not whole device pixels", tag, m.e, m.f, m.a, f.x, f.y, f.w, f.h]);
  // The picture's corner is the sprite's corner, scaled by the layout's own cell.
  if (m.e !== L.ox || m.f !== L.oy || m.a !== L.cell || m.d !== L.cell || m.b !== 0 || m.c !== 0) {
    out.bad.push(["pattern not at the sprite's corner", tag, m.e, m.f, m.a, L.ox, L.oy, L.cell]);
  }
  // The rectangle is whole sprite pixels covering what is on the canvas, and no more than one
  // pixel past it on any side.
  const left = Math.max(0, L.ox), top = Math.max(0, L.oy);
  const right = Math.min(L.cw, L.ox + doc.w * L.cell), bottom = Math.min(L.ch, L.oy + doc.h * L.cell);
  const aligned = (f.x - L.ox) % L.cell === 0 && (f.y - L.oy) % L.cell === 0
    && f.w % L.cell === 0 && f.h % L.cell === 0;
  const covers = f.x <= left && f.x > left - L.cell && f.y <= top && f.y > top - L.cell
    && f.x + f.w >= right && f.x + f.w < right + L.cell && f.y + f.h >= bottom && f.y + f.h < bottom + L.cell;
  if (!aligned || !covers) out.bad.push(["rectangle", tag, f.x, f.y, f.w, f.h, L.ox, L.oy, L.cell]);
  if (f.x < 0 || f.y < 0 || f.x + f.w > L.cw || f.y + f.h > L.ch) out.partly += 1; else out.whole += 1;
}
return out;
"""), tmp_path)

    assert seen["bad"] == []
    assert seen["runs"] == 15 * 4 * 5
    assert seen["partly"] > 50 and seen["whole"] > 50, "both a sprite that fits and one cut by the edge"


def test_the_tiled_copies_and_the_reference_are_filled_on_whole_pixels_too(tmp_path):
    seen = _run(_xform("""
const pic = sprite(32, 24); block(pic); await settle();
view.getBoundingClientRect = () => ({ width: 640, height: 480, left: 0, top: 0, right: 640, bottom: 480 });
const bitmap = { width: 20, height: 10 };
const record = () => {
  const fills = [], target = {};
  const ctx = new Proxy(target, {
    get(t, k) {
      if (k in t) return t[k];
      if (k === "createPattern") {
        return (picture) => {
          const p = { picture, transform: null, setTransform(m) { p.transform = m; } };
          return p;
        };
      }
      if (k === "fillRect") {
        return (x, y, w, h) => {
          const style = t.fillStyle;
          if (style && style.picture) fills.push({ picture: style.picture, m: style.transform, x, y, w, h });
        };
      }
      if (k === "measureText") return () => ({ width: 10 });
      return () => {};
    },
    set(t, k, v) { t[k] = v; return true; } });
  return { ctx, fills };
};
const out = { bad: [], tiles: 0, refs: 0 };
cam.tiled = "both";
Object.assign(ref, { bitmap, shown: true, above: true, x: 3.5, y: -2.25, scale: 1.5 });
const pans = [[0, 0], [0.37, -0.61], [-20.3, 30.9]];
const zooms = [1, 2, 3, 6, 8, 12, 24, 64];
for (const zoom of zooms) for (const ratio of [1, 1.25, 1.5, 2]) for (const [px, py] of pans) {
  cam.zoom = zoom; cam.x = px; cam.y = py; window.devicePixelRatio = ratio;
  const L = stageLayout(), { ctx, fills } = record();
  paint(ctx);
  const tag = [zoom, ratio, px, py].join(" ");
  const copies = fills.filter((f) => f.picture === doc.buf);
  for (const f of copies) {
    out.tiles += 1;
    const m = f.m, w = doc.w * L.cell, h = doc.h * L.cell;
    const whole = [m.e, m.f, m.a, m.d, f.x, f.y, f.w, f.h].every(Number.isInteger);
    const onGrid = (m.e - L.ox) % w === 0 && (m.f - L.oy) % h === 0 && m.a === L.cell && m.d === L.cell;
    if (!whole || !onGrid) out.bad.push(["tile", tag, m.e, m.f, L.ox, L.oy, w, h]);
  }
  for (const f of fills.filter((f) => f.picture === bitmap)) {
    out.refs += 1;
    const m = f.m, step = ref.scale * L.cell, ax = L.ox + ref.x * L.cell, ay = L.oy + ref.y * L.cell;
    const whole = [f.x, f.y, f.w, f.h].every(Number.isInteger);
    const exact = m.e === ax && m.f === ay && m.a === step && m.d === step;
    const boxed = f.x === Math.round(ax) && f.y === Math.round(ay)
      && f.x + f.w === Math.round(ax + bitmap.width * step)
      && f.y + f.h === Math.round(ay + bitmap.height * step);
    if (!whole || !exact || !boxed) out.bad.push(["reference", tag, m.e, m.f, ax, ay, f.x, f.y, f.w, f.h]);
  }
}
return out;
"""), tmp_path)

    assert seen["bad"] == [] and seen["tiles"] > 100 and seen["refs"] == 8 * 4 * 3


# Names the page declares at the top level, which are also names a browser gives its window:
# a function or a constant of the same name replaces or hides the browser's own, so the page
# calls its own version where it meant the browser's (`open(file)` once was one of these).
_WINDOW_NAMES = {
    "alert", "atob", "blur", "btoa", "caches", "cancelAnimationFrame", "clearInterval", "clearTimeout",
    "close", "closed", "confirm", "crypto", "customElements", "devicePixelRatio", "document", "event",
    "external", "fetch", "find", "focus", "frameElement", "frames", "getComputedStyle", "getSelection",
    "history", "indexedDB", "innerHeight", "innerWidth", "isSecureContext", "length", "localStorage",
    "location", "locationbar", "matchMedia", "menubar", "moveBy", "moveTo", "name", "navigator", "open",
    "opener", "origin", "outerHeight", "outerWidth", "pageXOffset", "pageYOffset", "parent", "performance",
    "personalbar", "postMessage", "print", "prompt", "queueMicrotask", "reportError", "requestAnimationFrame",
    "resizeBy", "resizeTo", "screen", "screenLeft", "screenTop", "screenX", "screenY", "scroll", "scrollBy",
    "scrollTo", "scrollX", "scrollY", "scrollbars", "self", "sessionStorage", "setInterval", "setTimeout",
    "speechSynthesis", "status", "statusbar", "stop", "structuredClone", "toolbar", "top", "visualViewport",
    "window", "Image", "Option", "Audio", "Text", "Range", "Selection", "Event", "Node", "Element",
    "Document", "Request", "Response", "Headers", "Blob", "File", "URL", "Map", "Set", "Date", "Promise",
    "Error", "Symbol", "Math", "JSON", "Object", "Array", "String", "Number", "Boolean", "Function",
}


def test_the_page_declares_no_top_level_name_that_a_browser_gives_its_window():
    import re

    page = pathlib.Path(os.environ.get("STUDIO_JS_UNDER_TEST") or _PAGE).read_text(encoding="utf-8")
    declared = re.findall(r"^(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(", page, re.M)
    declared += re.findall(r"^(?:const|let|var|class)\s+([A-Za-z_$][\w$]*)", page, re.M)
    for names in re.findall(r"^(?:const|let|var)\s+\{([^}]*)\}", page, re.M):
        declared += [n.split(":")[-1].strip() for n in names.split(",") if n.strip()]

    assert len(declared) > 300, "the scan found the page's top level"
    assert sorted(set(declared) & _WINDOW_NAMES) == []


# ---- a write the server never answers (issue 304) ------------------------------------------

_BOUND = 2 * 90 * 1000 + 30 * 1000          # twice the default Aseprite timeout, and 30 s


def test_a_call_that_is_never_answered_gives_up_after_the_stated_time_and_says_it_was_late(tmp_path):
    seen = _run("""
const never = T.deferred();
T.route("/api/x", async () => { await never.promise; return { status: 200, body: { fine: true } }; });
let result = "waiting";
const asked = call("/api/x", {}).then((r) => { result = r; });
await T.settle();
const before = { result, timers: T.pending().filter((t) => t.ms === BOUND).length };
await T.fire(T.pending().findIndex((t) => t.ms === BOUND));
await T.settle();
await asked;
never.go();
await T.settle();
return { before, result, left: T.pending().filter((t) => t.ms === BOUND).length };
""".replace("BOUND", str(_BOUND)), tmp_path)

    assert seen["before"] == {"result": "waiting", "timers": 1}       # nothing is decided early
    assert seen["result"]["ok"] is False and seen["result"]["late"] is True
    assert "did not answer in time" in seen["result"]["error"]
    assert seen["left"] == 0


def test_a_call_that_is_answered_leaves_no_timer_behind_and_is_not_marked_late(tmp_path):
    seen = _run("""
T.route("/api/x", () => ({ status: 200, body: { fine: true } }));
T.route("/api/y", () => ({ status: 409, body: { error: "no" } }));
const good = await call("/api/x", {});
const refused = await call("/api/y", {});
return { good, refused, timers: T.pending().length };
""", tmp_path)

    assert seen["good"] == {"ok": True, "fine": True}
    assert seen["refused"] == {"ok": False, "error": "no", "outside": False}
    assert seen["timers"] == 0


def test_a_call_that_fails_outright_still_says_the_studio_is_not_answering_and_clears_its_timer(tmp_path):
    seen = _run("""
T.route("/api/x", () => ({ reject: "connection refused" }));
const got = await call("/api/x", {});
return { got, timers: T.pending().length };
""", tmp_path)

    assert seen["got"]["ok"] is False and "late" not in seen["got"]
    assert "not answering" in seen["got"]["error"]
    assert seen["timers"] == 0


def test_the_wait_follows_the_servers_own_timeout_and_ignores_what_is_not_a_positive_number(tmp_path):
    seen = _run("""
const bound = () => callBound() / 1000;
const out = { start: bound() };
takeServerTimeout(10); out.ten = bound();
for (const bad of [0, -5, "soon", null, undefined, NaN, Infinity]) takeServerTimeout(bad);
out.afterBad = bound();
takeServerTimeout("20"); out.twenty = bound();
return out;
""", tmp_path)

    assert seen == {"start": 210, "ten": 50, "afterBad": 50, "twenty": 70}


def test_a_write_never_answered_counts_as_failed_the_line_moves_on_once_and_the_frame_is_read_again(tmp_path):
    seen = _run(_canvas("""
sprite(8, 8);
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
const said = []; toast = (text) => { said.push(text); };
const hung = T.deferred();
T.route("/api/edit", async (q) => {
  if (q.body.pixels.some((p) => p.x === 3)) await hung.promise;
  return { status: 200, body: {} };
});
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/preview")).length;
fire("pointerdown", over(3, 3)); fire("pointerup", over(3, 3));
fire("pointerdown", over(5, 5)); fire("pointerup", over(5, 5));
await T.settle();
const stuck = { sent: edits().length, waiting, said: said.length };
await T.fire(T.pending().findIndex((t) => t.ms === BOUND));
await T.settle(); await saving; await T.settle();
const moved = { sent: edits().length, waiting, said: said.slice(), unsaved: app.unsaved, reads: reads() };
hung.go();
await T.settle();
const late = { sent: edits().length, waiting, said: said.length, reads: reads(), unsaved: app.unsaved };
return { stuck, moved, late };
""".replace("BOUND", str(_BOUND))), tmp_path)

    assert seen["stuck"] == {"sent": 1, "waiting": 2, "said": 0}       # the second waits behind the first
    moved = seen["moved"]
    assert moved["sent"] == 2 and moved["waiting"] == 0 and moved["unsaved"] is True
    assert len(moved["said"]) == 1, "one message for the one write that was given up on"
    assert "was not saved" in moved["said"][0] and "did not answer in time" in moved["said"][0]
    assert moved["reads"] >= 1, "the frame is read again rather than trusted either way"
    # The answer that comes in afterwards changes nothing: no second message, no second read.
    assert seen["late"] == {"sent": 2, "waiting": 0, "said": 1, "reads": moved["reads"], "unsaved": True}


# ---- a stroke built on a write that was then refused (issue 306) ---------------------------

_ON_TOP = _MODES + """
const run306 = async (refuseWhich) => {
  sprite(4, 1, LAYERS); doc.mode = "rgb";
  lay.data = null; lay.target = null; lay.asking = ""; lay.token += 1;
  const file = new Map([["1,0", "#ff0000ff"], ["2,0", "#ff0000ff"], ["3,0", "#ff0000ff"]]);
  const row = () => [0, 1, 2, 3].map((x) => file.get(x + ",0") || "#00000000");
  T.route("/api/pixels", () => ({ status: 200, body: { rows: [row()] } }));
  const gate = T.deferred(); let n = 0;
  T.route("/api/edit", async (q) => {
    n += 1;
    const mine = n;
    if (mine === 1) await gate.promise;
    if (refuseWhich.includes(mine)) return { status: 409, body: { error: "The file changed." } };
    for (const p of q.body.pixels) file.set(p.x + "," + p.y, p.color + "ff");
    return { status: 200, body: {} };
  });
  const said = []; toast = (text) => { said.push(text); };
  T.requests.length = 0;
  askLayer(); await settleAll();
  commit(new Map([["0,0", "#fe0101"]]), targetNow());
  commit(new Map([["3,0", "#010101"]]), targetNow());
  await T.settle();
  pen.tool = "fill"; pen.ink = "#00ff00"; pen.dither = false;
  fire("pointerdown", over(0, 0)); fire("pointerup", over(0, 0));
  await T.settle();
  const sentWhileWaiting = edits().length;
  gate.go();
  await settleAll();
  return { sentWhileWaiting, sent: edits().map((e) => e.body.pixels.map((p) => p.x + "=" + p.color).join()),
           again: said.filter((s) => s.includes("Draw it again")).length, said: said.length,
           waiting, unsaved: app.unsaved };
};
"""


@pytest.mark.parametrize("refused, sends_third, again", [
    ("[1]", False, 1),          # the write it was drawn on top of is refused
    ("[2]", False, 1),          # so is any one of the writes it rests on
    ("[]", True, 0),            # all kept: the stroke goes out
    ("[3]", True, 0),           # the stroke's own refusal is the plain case, not this one
])
def test_a_stroke_worked_out_on_top_of_a_refused_write_is_not_sent_and_the_person_is_told(
        tmp_path, refused, sends_third, again):
    seen = _run(_canvas(_ON_TOP + "return await run306(" + refused + ");"), tmp_path)

    assert seen["sentWhileWaiting"] == 1                    # the line is held on the first write
    assert seen["waiting"] == 0
    third = [s for s in seen["sent"] if s.startswith("0=#00ff00")]
    assert (len(third) == 1) is sends_third, seen["sent"]
    assert seen["again"] == again
    if refused == "[3]":
        # Refusing the stroke itself is the plain case: it was sent, and one message says so.
        assert seen["said"] == 1
    assert seen["unsaved"] is (refused != "[]")


def test_a_stroke_worked_out_after_a_refusal_has_settled_does_not_inherit_it(tmp_path):
    seen = _run(_canvas(_ON_TOP + """
const first = await run306([1]);
// Everything is through. The next stroke is drawn on the layer as it is read again.
const before = edits().length;
pen.tool = "fill"; pen.ink = "#0000ff"; pen.dither = false;
doc.shown = { file: doc.file, frame: 1, w: 4, h: 1, version: doc.version };    // the frame was read again
// (the first press waits for the layer the refusal dropped; the second fills)
for (let press = 0; press < 2; press++) {
  fire("pointerdown", over(1, 0)); fire("pointerup", over(1, 0)); await settleAll();
}
return { first: first.again, later: edits().length - before };
"""), tmp_path)

    assert seen == {"first": 1, "later": 1}


# ---- the picker's prices, the review cost, and a conversation's own model and effort --------

_PICKERS = """
const selects = { model: makeElement("select"), effort: makeElement("select") };
const plainById = document.getElementById;
document.getElementById = (id) => selects[id] || plainById(id);
const labels = (select) => select.kids.map((o) => [o.value, o.textContent]);
const fullState = (over) => Object.assign({
  models: ["opus-x", "sonnet-x", "haiku-x"], model: "sonnet-x",
  model_prices: { "opus-x": "2x", "sonnet-x": "1x", "haiku-x": "1/3" },
  efforts: ["low", "high"], effort: "high",
  aseprite: { found: true }, workspace: "w", key: { source: "environment", check: "ok", can_store: false },
  needs_key: false, busy: false, can_undo: false, can_redo: false, undo_next: null, redo_next: null,
  review_passes: 2, last_review_cost: null, aseprite_timeout: 90, attached: [], usage: null,
  conversation: { id: "c-aaaaaaaaaaaa", note: null }, undo_note: null,
}, over || {});
T.route("/api/state", () => ({ status: 200, body: STATE }));
"""


def test_the_model_picker_shows_each_models_price_beside_its_name(tmp_path):
    seen = _run(_chat(_PICKERS.replace("STATE", "fullState()") + """
await refresh();
return labels(selects.model);
"""), tmp_path)

    assert seen == [["opus-x", "opus-x (2x price)"], ["sonnet-x", "sonnet-x (1x price)"],
                    ["haiku-x", "haiku-x (1/3 price)"]]


def test_a_model_without_a_price_is_shown_by_its_name_alone_and_the_effort_list_has_no_prices(tmp_path):
    state = "fullState({ model_prices: { 'opus-x': '', 'sonnet-x': 7 } })"
    seen = _run(_chat(_PICKERS.replace("STATE", state) + """
await refresh();
return { models: labels(selects.model), efforts: labels(selects.effort) };
"""), tmp_path)

    # An empty note and one that is not text are both left out, as is a missing one.
    assert seen["models"] == [["opus-x", "opus-x"], ["sonnet-x", "sonnet-x"], ["haiku-x", "haiku-x"]]
    assert seen["efforts"] == [["low", "low"], ["high", "high"]]


def test_the_state_with_no_prices_at_all_still_fills_the_picker(tmp_path):
    seen = _run(_chat(_PICKERS.replace("STATE", "fullState({ model_prices: undefined })") + """
await refresh();
return labels(selects.model);
"""), tmp_path)

    assert seen == [["opus-x", "opus-x"], ["sonnet-x", "sonnet-x"], ["haiku-x", "haiku-x"]]


def test_the_picker_follows_the_model_and_effort_the_open_conversation_was_left_with(tmp_path):
    seen = _run(_chat(_PICKERS.replace("STATE", "answers.shift()") + """
const other = { id: "c-bbbbbbbbbbbb", note: null };
const answers = [fullState(), fullState({ model: "haiku-x", effort: "low", conversation: other }),
                 fullState({ model: "legacy-x", effort: "high" })];
const shown = () => [selects.model.value, selects.effort.value];
await refresh(); const first = shown();
await refresh(); const second = shown();
await refresh(); const third = shown();
return { first, second, third, listed: labels(selects.model).map((l) => l[0]) };
"""), tmp_path)

    # Switching to another conversation gives its own choice back; a model the list does not
    # have (an older conversation's) is added so the picker still says what is in use.
    assert seen["first"] == ["sonnet-x", "high"]
    assert seen["second"] == ["haiku-x", "low"]
    assert seen["third"] == ["legacy-x", "high"]
    assert seen["listed"] == ["opus-x", "sonnet-x", "haiku-x", "legacy-x"]


def test_a_change_in_the_pickers_is_sent_to_the_studio_as_the_setting(tmp_path):
    seen = _run(_chat(_PICKERS.replace("STATE", "fullState()") + """
T.route("/api/settings", () => ({ status: 200, body: {} }));
await refresh();
// The handlers were put on the page's own elements when it loaded.
plainById("model").onchange({ target: { value: "haiku-x" } });
plainById("effort").onchange({ target: { value: "low" } });
await T.settle();
return T.requests.filter((r) => r.method === "POST").map((r) => [r.path, r.body]);
"""), tmp_path)

    assert seen == [["/api/settings", {"model": "haiku-x"}], ["/api/settings", {"effort": "low"}]]


@pytest.mark.parametrize("cost, shown", [
    (0.1234, "last pass ~$0.12"), (2, "last pass ~$2.00"), (0.004, "last pass ~$0.00"),
    ("0.5", "last pass ~$0.50"),
    (None, ""), (0, ""), (-1, ""), ("soon", ""),
])
def test_the_cost_of_the_last_review_pass_shows_beside_the_switch_and_is_empty_when_there_is_none(
        tmp_path, cost, shown):
    seen = _run(_chat(_PICKERS.replace("STATE", "fullState({ last_review_cost: COST })".replace(
        "COST", json.dumps(cost))) + """
await refresh();
return $("reviewcost").textContent;
"""), tmp_path)

    assert seen == shown


def test_a_review_pass_that_finishes_updates_the_cost_beside_the_switch_and_the_next_state_keeps_it(tmp_path):
    seen = _run(_chat(_PICKERS.replace("STATE", "fullState({ last_review_cost: 0.25 })") + """
const out = {};
render({ type: "review_cost", number: 1, cost: 0.0712, rough: false }, true);
out.afterPass = $("reviewcost").textContent;
out.note = logNode.children.map((n) => n.textContent);
render({ type: "review_cost", number: 2, cost: 0.1, rough: true }, true);
out.second = $("reviewcost").textContent;
await refresh();
out.fromState = $("reviewcost").textContent;
return out;
"""), tmp_path)

    assert seen["afterPass"] == "last pass ~$0.07"
    assert seen["note"] == ["Review pass 1 cost about $0.07 (an estimate)."]
    assert seen["second"] == "last pass ~$0.10"
    assert seen["fromState"] == "last pass ~$0.25"


def test_the_wait_for_a_call_is_taken_from_the_state_the_studio_reports(tmp_path):
    seen = _run(_chat(_PICKERS.replace("STATE", "fullState({ aseprite_timeout: 20 })") + """
const before = callBound();
await refresh();
return { before, after: callBound() };
"""), tmp_path)

    assert seen == {"before": 210000, "after": 70000}


# ---- layer addresses (issue 305) and the read-again mark (issue 328) ----------------------

# A server that keeps a stack of layers whose names may repeat, as after Duplicate here
# (Aseprite would add " Copy"; the fake keeps the name, which only an address tells apart).
# A layer is found by its address, and each keeps the pixels written to it. The layer list
# is a node that remembers its rows.
_STACK = _canvas(r"""
let stack = [{ name: "body", px: new Map() }];
const info = () => ({ width: 8, height: 8, frames: [{ duration: 0.1 }], colorMode: "rgb",
  palette: [], tags: [], cels_opaque: true,
  layers: stack.map((l, i) => ({ name: l.name, isVisible: true, opacity: 255, stackIndex: i + 1 })) });
const at = (address) => stack[Number(address.slice(1)) - 1];
T.route("/api/sprite?", () => ({ status: 200, body: info() }));
T.route("/api/layer", (q) => {
  const i = Number(q.body.layer.slice(1)) - 1;
  if (q.body.action === "duplicate") {
    stack.splice(i + 1, 0, { name: stack[i].name, px: new Map(stack[i].px) });
  }
  if (q.body.action === "remove") stack.splice(i, 1);
  if (q.body.action === "rename") stack[i].name = q.body.name;
  return { status: 200, body: { text: "{}" } };
});
T.route("/api/edit", (q) => {
  for (const p of q.body.pixels) at(q.body.layer).px.set(p.x + "," + p.y, p.color);
  return { status: 200, body: {} };
});
T.route("/api/state", () => ({ status: 503, body: { error: "not in this scenario" } }));
T.route("/api/sprites", () => ({ status: 200, body: { files: [] } }));
T.route("/api/transcript", () => ({ status: 200, body: { events: [] } }));
const box = { children: [], replaceChildren(...items) { this.children = items; },
  append(...items) { this.children.push(...items); }, contains: () => false, querySelectorAll: () => [] };
const byId = document.getElementById;
document.getElementById = (id) => (id === "layers" ? box : byId(id));
const makeElement = document.createElement;
document.createElement = (tag) => (tag === "canvas" ? makeElement(tag)
  : { tag, children: [], className: "", textContent: "", dataset: {}, style: {},
      classList: { add() {}, remove() {}, toggle() {} },
      setAttribute() {}, append(...items) { this.children.push(...items); } });
const marked = () => box.children.filter((row) => /(^| )on( |$)/.test(row.className)).length;
const restage = () => {
  doc.buf = fakeCanvas(8, 8);
  doc.shown = { file: doc.file, frame: 1, w: 8, h: 8, version: doc.version };
};
const said = [];
toast = (text, bad) => { said.push(String(text)); };
sprite(8, 8, info().layers);
""")


def test_after_two_duplicates_one_row_is_marked_and_the_write_carries_the_copys_address(tmp_path):
    seen = _run(_STACK + """
$("duplayer").onclick(); await T.settle();
const once = { layer: doc.layer, marked: marked(), rows: box.children.length };
$("duplayer").onclick(); await T.settle();
restage();
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));
await T.settle();
return { once, layer: doc.layer, name: doc.layerName, marked: marked(), rows: box.children.length,
         wrote: edits().map((r) => r.body.layer), names: stack.map((l) => l.name),
         pixels: stack.map((l) => [...l.px.keys()]),
         duplicated: T.requests.filter((r) => r.path === "/api/layer").map((r) => r.body.layer) };
""", tmp_path)

    assert seen["once"] == {"layer": "#2", "marked": 1, "rows": 2}
    assert seen["names"] == ["body", "body", "body"]
    assert seen["duplicated"] == ["#1", "#2"]            # the second Duplicate copies the copy
    assert seen["layer"] == "#3" and seen["name"] == "body"
    assert seen["marked"] == 1 and seen["rows"] == 3     # three rows called body, one marked
    assert seen["wrote"] == ["#3"]
    assert seen["pixels"] == [[], [], ["1,1"]]           # only the copy drawn on changed


def test_a_layer_whose_name_no_other_has_is_followed_to_where_it_went(tmp_path):
    seen = _run(_STACK + """
stack = [{ name: "base", px: new Map() }, { name: "ink", px: new Map() }, { name: "top", px: new Map() }];
await openFile(doc.file, true);
box.children.find((row) => row.children[1].textContent === "ink").onclick();
const chosen = [doc.layer, doc.layerName];
await openFile(doc.file, true);                   // nothing changed: kept
const kept = [doc.layer, doc.layerName, said.length];
stack.splice(0, 1);                               // an undo, a turn of Claude's: ink is now #1
await openFile(doc.file, true);
const followed = [doc.layer, doc.layerName, said.length];
stack.splice(0, 1);                               // ink itself gone: the top layer, said
await openFile(doc.file, true);
return { chosen, kept, followed, after: [doc.layer, doc.layerName], said: said.slice(-1), marked: marked() };
""", tmp_path)

    assert seen["chosen"] == ["#2", "ink"]
    assert seen["kept"][:2] == ["#2", "ink"]
    # ink is the only layer with its name, before and after: it is followed to #1, unsaid.
    assert seen["followed"] == ["#1", "ink", seen["kept"][2]]
    assert seen["after"] == ["#1", "top"]
    assert seen["said"] == ["The layer being drawn on is not where it was, so drawing is on top now."]
    assert seen["marked"] == 1


def test_moving_and_deleting_layers_keep_the_address_on_the_layer_drawn_on(tmp_path):
    seen = _run(_STACK + """
stack = [{ name: "a", px: new Map() }, { name: "b", px: new Map() }, { name: "c", px: new Map() }];
T.route("/api/layer", (q) => {
  const i = Number(q.body.layer.slice(1)) - 1;
  if (q.body.action === "move") { const [l] = stack.splice(i, 1); stack.splice(q.body.value - 1, 0, l); }
  if (q.body.action === "remove") stack.splice(i, 1);
  return { status: 200, body: { text: "{}" } };
});
await openFile(doc.file, true);
said.length = 0;                       // the stack was replaced above: what it said then is not counted
const row = (name) => box.children.find((r) => r.children[1].textContent === name);
row("a").onclick();                                       // drawing on a, at #1
const up = (name) => row(name).children.find((c) => c.className === "nudge" && c.textContent === "^");
up("a").onclick({ stopPropagation() {} }); await T.settle();     // a goes from #1 to #2
const moved = [doc.layer, doc.layerName, stack.map((l) => l.name).join("")];
row("b").onclick();                                       // b is #1 now
$("dellayer").onclick(); await T.settle();
// Delete asks first; the fake window answers yes. b is gone, so the top layer is drawn on
// and the page says so (L1).
return { moved, afterDelete: [doc.layer, doc.layerName, stack.map((l) => l.name).join("")], said };
""".replace('$("dellayer")', 'window.confirm = () => true; $("dellayer")'), tmp_path)

    assert seen["moved"] == ["#2", "a", "bac"]
    assert seen["afterDelete"] == ["#2", "c", "ac"]
    # The move is followed without a word; the layer deleted is said, with the one taken.
    lost = [s for s in seen["said"] if "not where it was" in s]
    assert lost == ["The layer being drawn on is not where it was, so drawing is on c now."]


def test_a_superseded_read_again_and_a_file_that_fails_to_open_leave_no_mark(tmp_path):
    """Issue 328: A is being read again, B is opened meanwhile and fails. A stays on the
    stage; its mark used to stay too, refusing every stroke until A was opened again."""
    seen = _run(_STACK + """
let gate = T.deferred();
T.route("/api/sprite?", async (q) => {
  if (q.path.includes("b.aseprite")) return { status: 500, body: { error: "B cannot be opened" } };
  await gate.promise;
  return { status: 200, body: info() };
});
changedOutside("a.aseprite", false);
const markedWhileReading = rereading.has("a.aseprite");
await openFile("b.aseprite");
gate.go(); await T.settle(); await T.settle();
restage();
pen.tool = "pencil"; pen.ink = "#ff0000"; pen.perfect = false;
fire("pointerdown", over(1, 1)); fire("pointerup", over(1, 1));
await T.settle();
return { markedWhileReading, still: rereading.has("a.aseprite"), file: doc.file,
         writes: edits().length, refused: said.filter((s) => s.includes("being read again")).length };
""", tmp_path)

    assert seen["markedWhileReading"] is True
    assert seen["file"] == "a.aseprite"
    assert seen["still"] is False
    assert seen["writes"] == 1 and seen["refused"] == 0


def test_restack_follows_the_layer_drawn_on_through_a_move_an_add_and_a_remove(tmp_path):
    seen = _run("""
return {
  up: restack("#1", "", 1, 3), passedOver: restack("#2", "", 1, 3), above: restack("#4", "", 1, 3),
  down: restack("#3", "", 3, 1), pushedUp: restack("#1", "", 3, 1),
  added: restack("#2", "", null, 2), addedAbove: restack("#2", "", null, 3),
  removed: restack("#2", "", 2, null), belowRemoved: restack("#3", "", 2, null),
  keptBelow: restack("#1", "", 2, null),
  inside: restack("#3/2", "#3", 2, null), otherGroup: restack("#4/2", "#3", 1, null),
  inMoved: restack("#3/2", "", 3, 1), none: restack(null, "", 1, 2),
  parents: [parentOf("#2"), parentOf("#3/1"), parentOf("#3/1/4")],
  indices: [indexOf("#2"), indexOf("#3/1"), indexOf("#12/10")],
};
""", tmp_path)

    assert seen == {
        "up": "#3", "passedOver": "#1", "above": "#4", "down": "#1", "pushedUp": "#2",
        "added": "#3", "addedAbove": "#2", "removed": None, "belowRemoved": "#2",
        "keptBelow": "#1", "inside": None, "otherGroup": "#4/2", "inMoved": "#1/2", "none": None,
        "parents": ["", "#3", "#3/1"], "indices": [2, 1, 10],
    }


def test_a_layer_inside_a_group_has_its_path_as_its_address(tmp_path):
    seen = _run("""
const tree = [{ name: "body", stackIndex: 1 },
              { name: "grp", isGroup: true, stackIndex: 2, layers: [
                  { name: "body", stackIndex: 1 },
                  { name: "inner", isGroup: true, stackIndex: 2,
                    layers: [{ name: "eye", stackIndex: 1 }] }] },
              { name: "top", stackIndex: 3 }];
return leaves(tree).map((l) => [l.address, l.name, l.nested]);
""", tmp_path)

    assert seen == [["#1", "body", False], ["#2/1", "body", True], ["#2/2/1", "eye", True],
                    ["#3", "top", False]]


# ---- issue 305, round 17: a selection the page cannot vouch for, and groups -------------

# A server whose stack has groups: `tree` is a list of { name, layers? }, bottom first,
# and an address walks it. `/api/layer` does what Aseprite does to it (a copy directly
# above the original in the same group), unless `refuse` names the action, and `gate`,
# when set, holds every answer until it is let go. `files` answers for another file.
_TREE = _STACK + r"""
let tree = [], refuse = null, gate = null;
const files = {};
const node = (address) => {
  let list = tree, found = null;
  for (const step of address.slice(1).split("/")) {
    found = list[Number(step) - 1]; list = found && found.layers;
  }
  return found;
};
const listOf = (address) => {
  const cut = address.lastIndexOf("/");
  return cut < 0 ? tree : node(address.slice(0, cut)).layers;
};
const describe = (list) => list.map((l, i) => Object.assign(
  { name: l.name, isVisible: true, opacity: 255, stackIndex: i + 1 },
  l.layers ? { isGroup: true, layers: describe(l.layers) } : {}));
const infoOf = (list) => ({ width: 8, height: 8, frames: [{ duration: 0.1 }], colorMode: "rgb",
  palette: [], tags: [], cels_opaque: true, layers: describe(list) });
T.route("/api/sprite?", (q) => {
  const other = Object.keys(files).find((f) => q.path.includes(encodeURIComponent(f)) || q.path.includes(f));
  if (other) return files[other] === null ? { status: 500, body: { error: other + " cannot be opened" } }
                                          : { status: 200, body: infoOf(files[other]) };
  return { status: 200, body: infoOf(tree) };
});
T.route("/api/layer", async (q) => {
  if (gate) await gate.promise;
  if (refuse === q.body.action) return { status: 500, body: { error: "Aseprite refused " + refuse } };
  const list = listOf(q.body.layer), i = indexOf(q.body.layer) - 1;
  if (q.body.action === "duplicate") list.splice(i + 1, 0, { name: list[i].name + " Copy" });
  if (q.body.action === "remove") list.splice(i, 1);
  if (q.body.action === "rename") list[i].name = q.body.name;
  return { status: 200, body: { text: "{}" } };
});
const pick = (address) => {             // as a click on the layer's row does
  const layer = leaves(doc.layers).find((l) => l.address === address);
  doc.layer = layer.address; doc.layerName = layer.name;
};
const notices = () => said.filter((s) => s.includes("not where it was"));
const reads = () => T.requests.filter((r) => r.path.startsWith("/api/sprite?")).length;
window.confirm = () => true;
"""


def test_a_layer_whose_groups_were_reordered_is_followed_by_its_chain_of_names(tmp_path):
    """`armL/line` drawn on at #1/1; the groups swap outside the page. #1/1 is now armR's
    line, a layer of the same name; armL/line, the only layer with that chain, is followed
    to #2/1 (round 17 kept the address and drew on armR's line, unsaid)."""
    seen = _run(_TREE + """
tree = [{ name: "armL", layers: [{ name: "line" }] }, { name: "armR", layers: [{ name: "line" }] },
        { name: "top" }];
await openFile(doc.file, true); said.length = 0;
pick("#1/1");
await openFile(doc.file, true);                     // nothing changed: kept
const kept = [doc.layer, doc.layerName, notices().length];
tree = [tree[1], tree[0], tree[2]];                 // Claude moves armR below armL
await openFile(doc.file, true);
return { kept, after: [doc.layer, doc.layerName], notices: notices() };
""", tmp_path)

    assert seen["kept"] == ["#1/1", "line", 0]
    assert seen["after"] == ["#2/1", "line"] and seen["notices"] == []


def test_one_of_two_layers_with_one_name_removed_outside_is_not_kept(tmp_path):
    """M1: two `body` at the top level, drawing on #1; #1 is removed outside, so #1 is
    the other `body` now. The chain of names is the same; the stack is not."""
    seen = _run(_TREE + """
tree = [{ name: "body" }, { name: "body" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
await openFile(doc.file, true);
const kept = [doc.layer, notices().length];
tree.splice(0, 1);
await openFile(doc.file, true);
return { kept, after: [doc.layer, doc.layerName], notices: notices().length };
""", tmp_path)

    assert seen["kept"] == ["#1", 0]
    assert seen["after"] == ["#1", "body"] and seen["notices"] == 1


def test_a_shared_name_is_kept_while_nothing_changed_and_a_unique_one_through_other_changes(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "body" }, { name: "g", layers: [{ name: "body" }, { name: "eye" }] }];
await openFile(doc.file, true); said.length = 0;
pick("#2/1");
await openFile(doc.file, true); await openFile(doc.file, true);
const shared = [doc.layer, doc.layerName];
pick("#2/2");
tree.push({ name: "new" });                        // a layer added above: eye's chain is the same
await openFile(doc.file, true);
return { shared, unique: [doc.layer, doc.layerName], notices: notices().length };
""", tmp_path)

    assert seen["shared"] == ["#2/1", "body"]
    assert seen["unique"] == ["#2/2", "eye"] and seen["notices"] == 0


def test_duplicate_inside_a_group_draws_on_the_copy_above_it_in_the_group(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "g", layers: [{ name: "a" }, { name: "b" }] }, { name: "top" }];
await openFile(doc.file, true); said.length = 0;
pick("#1/1");
$("duplayer").onclick(); await T.settle();
return { layer: doc.layer, name: doc.layerName, notices: notices().length,
         names: tree[0].layers.map((l) => l.name) };
""", tmp_path)

    assert seen["names"] == ["a", "a Copy", "b"]
    assert seen["layer"] == "#1/2" and seen["name"] == "a Copy" and seen["notices"] == 0


def test_a_layer_deleted_inside_a_group_moves_the_one_drawn_on_down_in_that_group(tmp_path):
    """The delete is answered after another layer was chosen: the chosen one, above the
    deleted one in the same group, moves down one place there."""
    seen = _run(_TREE + """
tree = [{ name: "g", layers: [{ name: "a" }, { name: "b" }, { name: "c" }, { name: "d" }] }];
await openFile(doc.file, true); said.length = 0;
pick("#1/2");
gate = T.deferred();
$("dellayer").onclick(); await T.settle();
pick("#1/3");                                       // c, chosen while b is being deleted
gate.go(); await T.settle(); await T.settle();
return { layer: doc.layer, name: doc.layerName, notices: notices().length,
         names: tree[0].layers.map((l) => l.name) };
""", tmp_path)

    assert seen["names"] == ["a", "c", "d"]
    assert seen["layer"] == "#1/2" and seen["name"] == "c" and seen["notices"] == 0


@pytest.mark.parametrize("action", ["duplicate", "remove"])
def test_a_refused_layer_change_moves_nothing_and_reads_nothing(tmp_path, action):
    seen = _run(_TREE + f"""
tree = [{{ name: "g", layers: [{{ name: "a" }}, {{ name: "b" }}] }}, {{ name: "top" }}];
await openFile(doc.file, true); said.length = 0;
pick("#1/1");
refuse = "{action}";
const before = reads();
$("{'duplayer' if action == 'duplicate' else 'dellayer'}").onclick(); await T.settle();
return {{ layer: doc.layer, name: doc.layerName, reads: reads() - before, known: doc.known !== null,
          notices: notices().length, refused: said.filter((s) => s.includes("refused")).length }};
""", tmp_path)

    assert seen == {"layer": "#1/1", "name": "a", "reads": 0, "known": True, "notices": 0,
                    "refused": 1}


def test_renaming_the_layer_drawn_on_keeps_it_without_a_notice(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "body" }, { name: "body" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
ask = async () => "head";
await $("renlayer").onclick(); await T.settle();
return { layer: doc.layer, name: doc.layerName, notices: notices().length, names: tree.map((l) => l.name) };
""", tmp_path)

    assert seen == {"layer": "#1", "name": "head", "notices": 0, "names": ["head", "body"]}


def test_another_file_starts_on_its_top_layer_without_a_notice(tmp_path):
    """Opening another file never carries the address over, and says nothing: it is a new
    sprite, not a layer that moved."""
    seen = _run(_TREE + """
tree = [{ name: "x" }, { name: "y" }];
files["b.aseprite"] = [{ name: "x" }, { name: "y" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
await openFile("b.aseprite");
return { file: doc.file, layer: doc.layer, name: doc.layerName, notices: notices().length };
""", tmp_path)

    assert seen == {"file": "b.aseprite", "layer": "#2", "name": "y", "notices": 0}


def test_a_layer_change_answered_after_another_file_opened_leaves_that_file_alone(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "a" }, { name: "b" }];
files["b.aseprite"] = [{ name: "only" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
gate = T.deferred();
$("duplayer").onclick(); await T.settle();
await openFile("b.aseprite");                       // b's top layer is #1 too
const known = doc.known !== null;
gate.go(); await T.settle(); await T.settle();
return { file: doc.file, layer: doc.layer, name: doc.layerName, known: doc.known !== null && known };
""", tmp_path)

    assert seen == {"file": "b.aseprite", "layer": "#1", "name": "only", "known": True}


def test_another_file_failing_to_open_reads_nothing_again_when_nothing_was_being_read(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "a" }];
files["b.aseprite"] = null;
await openFile(doc.file, true);
const before = reads();
await openFile("b.aseprite"); await T.settle();
return { file: doc.file, reads: reads() - before };
""", tmp_path)

    assert seen == {"file": "a.aseprite", "reads": 1}       # b's own attempt, and nothing else


def test_the_status_line_the_chat_and_a_stamp_carry_the_layers_name(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "body" }, { name: "body" }];
await openFile(doc.file, true);
pick("#1");
showWhere();
T.route("/api/chat", () => ({ status: 500, body: { error: "not in this scenario" } }));
await send("hello"); await T.settle();
const chat = T.requests.find((r) => r.path.startsWith("/api/chat"));
return { spot: String($("spot").textContent), view: chat && chat.body.view };
""", tmp_path)

    assert seen["spot"].startswith("body, frame 1")
    assert seen["view"]["layer"] == "#1" and seen["view"]["layer_name"] == "body"


def test_a_layer_of_a_unique_name_now_in_another_group_is_not_kept(tmp_path):
    """The chain counts the groups: `eye`, the only one, drawn on at #1/1 inside `L`, is
    at #1/1 inside `R` after the groups were rearranged outside. That may be the same
    layer moved or another made since, and the page cannot tell, so it does not guess."""
    seen = _run(_TREE + """
tree = [{ name: "L", layers: [{ name: "eye" }] }, { name: "R", layers: [{ name: "nose" }] }];
await openFile(doc.file, true); said.length = 0;
pick("#1/1");
tree = [{ name: "R", layers: [{ name: "eye" }] }, { name: "L", layers: [{ name: "nose" }] }];
await openFile(doc.file, true);
return { after: [doc.layer, doc.layerName], notices: notices().length };
""", tmp_path)

    assert seen == {"after": ["#2/1", "nose"], "notices": 1}


# ---- round 18: stamps on the page's own changes, and the stack the page expects ---------

_MANUAL_PATHS = ["/api/layer", "/api/frame", "/api/tag", "/api/colour", "/api/palette",
                 "/api/transform", "/api/export", "/api/sprite/new"]


def test_every_change_the_page_makes_by_hand_carries_the_files_stamp(tmp_path):
    """The routes that change the file carry `expect`; an export and a new sprite do not
    change a file the page has read. The layer buttons go through the same door."""
    seen = _run(_TREE + f"""
tree = [{{ name: "a" }}, {{ name: "b" }}];
await openFile(doc.file, true);
stamps.set(doc.file, "5-1");
for (const path of {json.dumps(_MANUAL_PATHS)}) {{
  T.route(path, () => ({{ status: 200, body: {{ text: "{{}}" }} }}));
}}
const sent = (path) => T.requests.filter((r) => r.path === path).map((r) => r.body.expect);
const out = {{}};
for (const path of {json.dumps(_MANUAL_PATHS)}) {{
  stamps.set(doc.file, "5-1");
  await manual(path, {{ file: doc.file, action: "x" }});
  out[path] = sent(path).slice(-1)[0] || null;
}}
pick("#1");
ask = async () => "renamed";
for (const id of ["duplayer", "renlayer", "clearlayer", "dellayer"]) {{
  stamps.set(doc.file, "5-1");
  await $(id).onclick(); await T.settle();
}}
out.buttons = sent("/api/layer").slice(-4);
return out;
""", tmp_path)

    for path in _MANUAL_PATHS:
        assert seen[path] == (None if path in ("/api/export", "/api/sprite/new") else "5-1"), path
    assert seen["buttons"] == ["5-1"] * 4


@pytest.mark.parametrize("button", ["dellayer", "duplayer", "renlayer"])
def test_a_layer_change_refused_as_stale_applies_nothing_and_reads_the_file_again(tmp_path, button):
    seen = _run(_TREE + f"""
tree = [{{ name: "a" }}, {{ name: "b" }}];
await openFile(doc.file, true); said.length = 0;
pick("#1");
stamps.set(doc.file, "5-1");
const shape = JSON.stringify(doc.known);
T.route("/api/layer", () => ({{ status: 409,
  body: {{ error: "The file changed outside the studio.", stale: true }} }}));
ask = async () => "renamed";
const before = reads();
await $("{button}").onclick(); await T.settle(); await T.settle();
return {{ layer: doc.layer, name: doc.layerName, reads: reads() - before, stamp: stamps.get(doc.file) || null,
          same: JSON.stringify(doc.known) === shape, rereading: rereading.has(doc.file),
          said: said.filter((s) => s.includes("changed outside")).length, names: tree.map((l) => l.name) }};
""", tmp_path)

    assert seen["layer"] == "#1" and seen["name"] == "a" and seen["names"] == ["a", "b"]
    assert seen["reads"] == 1 and seen["same"] and not seen["rereading"]
    assert seen["said"] == 1


def test_a_change_by_hand_while_the_file_is_being_read_again_is_not_sent(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "a" }];
await openFile(doc.file, true);
rereading.add(doc.file);
const got = await manual("/api/layer", { file: doc.file, action: "visible", layer: "#1", value: false });
return { got, sent: T.requests.filter((r) => r.path === "/api/layer").length };
""", tmp_path)

    assert seen == {"got": None, "sent": 0}


def test_an_outside_change_after_the_pages_own_change_and_before_the_read_is_caught(tmp_path):
    """L1: the page hides `top` while, outside, one of two `body` is removed. The page
    expects [body, body, top]; it reads [body, top], so #1 cannot be told to be the one."""
    seen = _run(_TREE + """
tree = [{ name: "body" }, { name: "body" }, { name: "top" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
T.route("/api/layer", () => { tree.splice(0, 1); return { status: 200, body: { text: "{}" } }; });
await layerAction({ action: "visible", layer: "#3", layer_name: "top", value: false });
await T.settle();
return { after: [doc.layer, doc.layerName], notices: notices().length };
""", tmp_path)

    assert seen == {"after": ["#2", "top"], "notices": 1}


def test_the_reviewers_case_a_page_change_and_groups_swapped_outside_follows_the_layer(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "armL", layers: [{ name: "line" }] }, { name: "armR", layers: [{ name: "line" }] },
        { name: "top" }];
await openFile(doc.file, true); said.length = 0;
pick("#1/1");
T.route("/api/layer", () => {
  tree = [tree[1], tree[0], tree[2]];
  return { status: 200, body: { text: "{}" } };
});
await layerAction({ action: "visible", layer: "#3", layer_name: "top", value: false });
await T.settle();
return { after: [doc.layer, doc.layerName], holder: tree[1].name, notices: notices().length };
""", tmp_path)

    assert seen == {"after": ["#2/1", "line"], "holder": "armL", "notices": 0}


def test_a_shared_name_with_a_layer_added_elsewhere_is_given_up_and_said(tmp_path):
    """Left as it is (L2): telling which `body` is which through an unrelated addition
    would need the stack diffed, so the page takes the top layer and says so."""
    seen = _run(_TREE + """
tree = [{ name: "body" }, { name: "body" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
tree.push({ name: "new" });
await openFile(doc.file, true);
return { after: [doc.layer, doc.layerName], notices: notices().length };
""", tmp_path)

    assert seen == {"after": ["#3", "new"], "notices": 1}


def test_a_copy_just_made_is_drawn_on_only_while_the_stack_is_as_expected(tmp_path):
    seen = _run(_TREE + """
tree = [{ name: "a" }, { name: "b" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
$("duplayer").onclick(); await T.settle();
const kept = [doc.layer, doc.layerName, notices().length];
T.route("/api/layer", (q) => {           // the second copy, and something added outside
  tree.splice(2, 0, { name: "a Copy Copy" }); tree.push({ name: "outside" });
  return { status: 200, body: { text: "{}" } };
});
$("duplayer").onclick(); await T.settle();
return { kept, after: [doc.layer, doc.layerName], notices: notices().length };
""", tmp_path)

    assert seen["kept"] == ["#2", "a Copy", 0]
    assert seen["after"] == ["#5", "outside"] and seen["notices"] == 1


def test_the_stack_the_page_expects_after_each_of_its_changes(tmp_path):
    seen = _run("""
const s = [{ name: "a" }, { name: "g", layers: [{ name: "x" }, { name: "y" }] }, { name: "b" }];
const names = (shape) => JSON.stringify(
  shape.map((e) => (e.layers ? [e.name, e.layers.map((l) => l.name)] : e.name)));
return {
  add: names(expectChange(s, { action: "add", name: "n" })),
  remove: names(expectChange(s, { action: "remove", layer: "#2/1" })),
  duplicate: names(expectChange(s, { action: "duplicate", layer: "#2/2" })),
  duplicateGroup: names(expectChange(s, { action: "duplicate", layer: "#2" })),
  rename: names(expectChange(s, { action: "rename", layer: "#3", name: "c" })),
  move: names(expectChange(s, { action: "move", layer: "#1", value: 3 })),
  hide: names(expectChange(s, { action: "visible", layer: "#1", value: false })),
  missing: names(expectChange(s, { action: "remove", layer: "#9" })),
  untouched: names(s),
  chains: chainsOf(s).map((c) => c.address + "=" + c.chain.join(">")),
  wild: [sameShape([{ name: null }], [{ name: "z" }]), sameShape([{ name: "a" }], [{ name: "z" }]),
         sameShape([{ name: "g", layers: [] }], [{ name: "g" }]), sameChain(["g", null], ["g", "q"])],
};
""", tmp_path)

    assert seen["add"] == '["a",["g",["x","y"]],"b","n"]'
    assert seen["remove"] == '["a",["g",["y"]],"b"]'
    assert seen["duplicate"] == '["a",["g",["x","y",null]],"b"]'
    assert seen["duplicateGroup"] == '["a",["g",["x","y"]],[null,["x","y"]],"b"]'
    assert seen["rename"] == '["a",["g",["x","y"]],"c"]'
    assert seen["move"] == '[["g",["x","y"]],"b","a"]'
    assert seen["hide"] == seen["untouched"] == seen["missing"]
    assert seen["chains"] == ["#1=a", "#2/1=g>x", "#2/2=g>y", "#3=b"]
    assert seen["wild"] == [True, False, False, True]


def test_a_rename_by_the_page_is_expected_and_an_outside_change_with_it_is_caught(tmp_path):
    """The page renames the layer drawn on, `a` at #1, to `x`, a name #2 has too, while
    outside #2 is removed. The page expects [x, x, top] and reads [x, top]: with a name
    shared and the stack not as expected, it cannot vouch for #1, and says so. A rename
    with nothing else changed keeps the layer, unsaid."""
    seen = _run(_TREE + """
tree = [{ name: "a" }, { name: "x" }, { name: "top" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
ask = async () => "x";
await $("renlayer").onclick(); await T.settle();
const plain = [doc.layer, doc.layerName, notices().length];
tree = [{ name: "a" }, { name: "x" }, { name: "top" }];
await openFile(doc.file, true); said.length = 0;
pick("#1");
T.route("/api/layer", (q) => {
  tree[0].name = q.body.name; tree.splice(1, 1);
  return { status: 200, body: { text: "{}" } };
});
await $("renlayer").onclick(); await T.settle();
return { plain, after: [doc.layer, doc.layerName], notices: notices().length };
""", tmp_path)

    assert seen["plain"] == ["#1", "x", 0]
    assert seen["after"] == ["#2", "top"] and seen["notices"] == 1


# ---- issue 311: what is drawn, where, and with which transform -------------------------
# The stand-in's canvas used to accept every call and keep nothing, so a paint that drew
# the wrong thing, or the right thing in the wrong place, passed. These read the recording
# context (`T.context()`, see the harness) instead.


def test_the_recording_context_composes_transforms_as_a_canvas_does(tmp_path):
    """The recorder is what the tests below stand on, so it is checked against hand-worked
    numbers: a translate, then a quarter turn, then a scale, compose right to left on the
    point, and save and restore bring back the transform and the alpha."""
    seen = _run("""
const ctx = T.context(), pic = T.named({ width: 4, height: 2 }, "pic");
ctx.save();
ctx.translate(10, 20); ctx.rotate(Math.PI / 2); ctx.scale(2, 1);
ctx.globalAlpha = 0.5; ctx.fillStyle = "#123456";
ctx.fillRect(1, 0, 1, 1);
ctx.drawImage(pic, 0, 0, 8, 4);
ctx.restore();
ctx.fillRect(0, 0, 1, 1);
const pattern = ctx.createPattern(pic, "no-repeat");
pattern.setTransform({ a: 3, b: 0, c: 0, d: 3, e: 5, f: 7 });
ctx.fillStyle = pattern; ctx.fillRect(5, 7, 12, 6);
// Pixels kept by a canvas that keeps them; a quarter-turned clear is not applied to them.
const canvas = T.canvas(2, 2), c = canvas.getContext("2d"), image = c.createImageData(2, 2);
image.data.set([1, 2, 3, 4], 4);
c.putImageData(image, 0, 0);
const round = (b) => [b.x, b.y, b.w, b.h].map((v) => Math.round(v * 1e6) / 1e6);
const [fill, draw, plain, patterned] = ctx.log.filter((e) => ["fillRect", "drawImage"].includes(e.op));
return {
  ops: ctx.log.map((e) => e.op),
  fill: [round(fill.box), fill.alpha, fill.fill],
  draw: [round(draw.box), draw.args[0], round(T.pixelBox(draw, 1, 0))],
  plain: [round(plain.box), plain.alpha, plain.m],
  patterned: [patterned.fill, round(T.pixelBox(patterned, 1, 1))],
  kept: [canvas.colour(0, 0), canvas.colour(1, 0), canvas.colour(2, 0)],
  read: [...c.getImageData(1, 0, 1, 1).data],
};
""", tmp_path)

    assert seen["ops"] == ["save", "translate", "rotate", "scale", "fillRect", "drawImage",
                           "restore", "fillRect", "fillRect"]
    # (1, 0)-(2, 1) scaled by 2 across is (2, 0)-(4, 1); a quarter turn takes (x, y) to
    # (-y, x), so (-1, 2)-(0, 4); moved by (10, 20): x 9 to 10, y 22 to 24.
    assert seen["fill"] == [[9, 22, 1, 2], 0.5, "#123456"]
    # The 4 x 2 picture drawn 8 x 4 is 16 x 4 after the scale, turned: x 6 to 10, y 20 to 36.
    # Its pixel (1, 0) is 2 x 2 user units at (2, 0), scaled to (4, 0)-(8, 2), turned and moved.
    assert seen["draw"] == [[6, 20, 4, 16], "pic", [8, 24, 2, 4]]
    assert seen["plain"] == [[0, 0, 1, 1], 1, [1, 0, 0, 1, 0, 0]]
    assert seen["patterned"] == ["pattern:pic", [8, 10, 3, 3]]
    assert seen["kept"] == ["#00000000", "#01020304", ""]
    assert seen["read"] == [1, 2, 3, 4]


def test_the_recording_canvas_draws_pixels_through_transforms_clips_and_composite_modes(tmp_path):
    """drawImage between two canvases that keep pixels writes the pixels, nearest
    neighbour, through the transform and only inside a box clip; destination-out cuts;
    every entry says which composite operation and which clip were in force."""
    seen = _run("""
const src = T.named(T.canvas(2, 1), "src"), s = src.getContext("2d"), img = s.createImageData(2, 1);
img.data.set([255, 0, 0, 255, 0, 0, 255, 128]);
s.putImageData(img, 0, 0);
const dst = T.canvas(6, 2), d = dst.getContext("2d");
d.save();
d.beginPath(); d.rect(0, 0, 3, 2); d.clip();               // the right half is cut off
d.translate(1, 0); d.scale(2, 2);
d.drawImage(src, 0, 0);                                       // 2 x 1 drawn 4 x 2 from x = 1
d.restore();
d.globalCompositeOperation = "destination-out";
d.fillStyle = "#000000"; d.fillRect(1, 1, 1, 1);
d.globalCompositeOperation = "source-over";
d.globalAlpha = 0.5; d.fillStyle = "#00ff00"; d.fillRect(4, 0, 1, 1);
const row = (y) => [0, 1, 2, 3, 4, 5].map((x) => dst.colour(x, y));
const drawn = d.log.find((e) => e.op === "drawImage");
const cut = d.log.find((e) => e.op === "fillRect");
return { top: row(0), bottom: row(1), clip: drawn.clip, composite: [drawn.composite, cut.composite],
         after: d.log[d.log.length - 1].clip };
""", tmp_path)

    red, half_green, none = "#ff0000ff", "#00ff0080", "#00000000"
    # Red covers x 1-2, blue x 3-4; the clip keeps x 0-2, so blue is cut entirely.
    assert seen["top"] == [none, red, red, none, half_green, none]
    assert seen["bottom"] == [none, none, red, none, none, none]
    assert seen["clip"] == [{"x": 0, "y": 0, "w": 3, "h": 2}]
    assert seen["composite"] == ["source-over", "destination-out"]
    assert seen["after"] is None, "restore takes the clip away"


def test_the_handle_preview_is_mirrored_and_turned_about_the_floats_centre(tmp_path):
    """The preview drawn while the turn handle is dragged, read from the drawImage that
    shows the lifted pixels: each pixel lands where mirroring the float left to right and
    turning it about its own centre puts it. Worked out here from that description, not
    from the page's code. Kills: no mirror, no turn, a turn about a corner."""
    seen = _run(_xform("""
T.realCanvases();
const pic = sprite(40, 40); block(pic); await settle();
select(8, 8, 11, 11);
press("ArrowRight"); press("ArrowLeft"); await settle();       // lifted, not moved
shifted("h"); await settle();                                  // mirrored left to right
const k = 1 + (TURN_GAP / cam.zoom) / Math.hypot(2, 2);
fire("pointerdown", at(10 + 2 * k, 10 - 2 * k)); await settle();
const a = (-45 + 35) * Math.PI / 180;
fire("pointermove", at(10 + 6 * Math.cos(a), 10 + 6 * Math.sin(a)));
const t = carry.t, L = stageLayout();
T.named(carry.lifted, "lifted");
const ctx = T.context(); paint(ctx);
const shown = ctx.log.filter((e) => e.op === "drawImage" && e.image === carry.lifted);
const centre = (b) => [b.x + b.w / 2, b.y + b.h / 2];
const expected = (i, j) => {
  let u = i + 0.5 - t.w / 2, v = j + 0.5 - t.h / 2;
  if (t.fx) u = -u;
  if (t.fy) v = -v;
  const r = t.angle * Math.PI / 180;
  const x = u * Math.cos(r) - v * Math.sin(r), y = u * Math.sin(r) + v * Math.cos(r);
  return [L.ox + (t.x + t.w / 2 + x) * L.cell, L.oy + (t.y + t.h / 2 + y) * L.cell];
};
const gap = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1]);
const out = { grabbed: drag.xform && drag.xform.name, sketch: carry.sketch, fx: t.fx, angle: t.angle,
  draws: shown.length, gaps: [] };
for (const [i, j] of [[0, 0], [3, 0], [0, 3], [2, 1]]) {
  out.gaps.push(gap(centre(T.pixelBox(shown[0], i, j)), expected(i, j)));
}
fire("pointerup", at(10 + 6 * Math.cos(a), 10 + 6 * Math.sin(a)));
return out;
"""), tmp_path)

    assert seen["grabbed"] == "turn" and seen["sketch"] is True and seen["fx"] is True
    assert seen["angle"] not in (0, 90, 180, 270), "a turn the quarter-turn path does not take"
    assert seen["draws"] == 1
    assert all(g < 1e-6 for g in seen["gaps"]), seen["gaps"]


def test_the_lifted_pictures_keep_a_lassos_mask_and_each_colour_channel(tmp_path):
    """A ring-shaped lasso over a block of one colour with another in its corner: the
    lifted picture (drawn while a handle is dragged) and the built one (drawn otherwise)
    hold the ring's pixels with every channel as read, and nothing in the hole. Colours with
    four different channels, so a swapped or misplaced byte shows."""
    seen = _run(_xform("""
T.realCanvases();
const pic = sprite(40, 40);
pic.ctx.fillStyle = "#12345678"; pic.ctx.fillRect(8, 8, 3, 3);
pic.ctx.fillStyle = "#fedcba98"; pic.ctx.fillRect(8, 8, 1, 1);
await settle();
setTool("lasso"); key("Escape"); key("Escape");
sel.rect = { x: 8, y: 8, w: 3, h: 3, mask: [[true, true, true], [true, false, true], [true, true, true]] };
press("ArrowRight"); press("ArrowLeft"); await settle();
const rows = (canvas) => [0, 1, 2].map((y) => [0, 1, 2].map((x) => canvas.colour(x, y)));
return { lifted: rows(carry.lifted), built: rows(carry.picture) };
"""), tmp_path)

    a, b, none = "#fedcba98", "#12345678", "#00000000"
    ring = [[a, b, b], [b, none, b], [b, b, b]]
    assert seen["lifted"] == ring
    assert seen["built"] == ring


def test_the_off_the_canvas_note_shows_while_a_handle_is_dragged(tmp_path):
    """A float wholly off the canvas, dragged by a corner handle: the note is there during
    the drag, not only once the handle is let go, and the paint marks the box in red."""
    seen = _run(_xform("""
const pic = sprite(40, 40); block(pic, 34, 8); await settle();
select(34, 8, 37, 11);
press("ArrowRight", { shiftKey: true }); await settle();             // x = 42: off the canvas
fire("pointerdown", at(46, 12)); await settle();
fire("pointermove", at(47, 13));
const L = stageLayout(), b = angleBox(carry.t, carry.t.angle);
const ctx = T.context(); paint(ctx);
const red = ctx.log.filter((e) => e.op === "fillRect" && e.fill === "#ff728533").map((e) => e.box);
const out = { grabbed: drag.xform && drag.xform.name, sketch: carry.sketch, note: carry.note,
  red, box: { x: L.ox + b.x * L.cell, y: L.oy + b.y * L.cell, w: b.w * L.cell, h: b.h * L.cell } };
fire("pointerup", at(47, 13));
return out;
"""), tmp_path)

    assert seen["grabbed"] == "se" and seen["sketch"] is True
    assert seen["note"] == "Off the canvas: move it back in to apply"
    assert seen["red"] == [seen["box"]]


def test_a_tile_stamp_on_the_second_frame_is_sent_for_the_second_frame(tmp_path):
    seen = _run(_TILEMAP + """
doc.frames = [{ duration: 0.1 }, { duration: 0.1 }]; doc.frame = 2;
pen.tool = "pencil";
press(4, 4); endStroke();
await T.settle();
return sent().map((r) => [r.body.frame, r.body.layer, cellKeys(r.body)]);
""", tmp_path)

    assert seen == [[2, "#1", ["0,0"]]]


_GRID_SNAP = """
doc.file = "g.aseprite"; doc.w = 20; doc.h = 20;
const v = viewOf();
const targets = (x, y) => { v.grid = { on: true, w: 8, h: 8, x, y }; return snapTargets(); };
"""


def test_grid_snapping_never_reaches_a_line_past_the_canvas_edge(tmp_path):
    """Lines every 8 from 0 on a canvas 20 across are 0, 8 and 16; the next, 24, is past
    the edge and is not a target, even when it is the nearest."""
    seen = _run(_GRID_SNAP + """
const t = targets(0, 0);
return { nearEdge: snapFind(23, t.x, 4), pastEdge: snapFind(22.6, t.x, 1.5),
         below: snapFind(17.2, t.y, 1.5) };
""", tmp_path)

    # 23: the canvas edge (20) is 3 away and wins; the line at 24 would be 1 away.
    assert seen == {"nearEdge": 20, "pastEdge": None, "below": 16}


def test_grid_snapping_never_reaches_a_line_before_the_canvas_start(tmp_path):
    """Lines every 8 from 6 are 6 and 14; the one before them, -2, is off the canvas."""
    seen = _run(_GRID_SNAP + """
const t = targets(6, 6);
return { before: snapFind(-1.5, t.x, 1), first: snapFind(6.4, t.y, 1) };
""", tmp_path)

    assert seen == {"before": None, "first": 6}


@pytest.mark.parametrize("offset, value, expected", [
    (-3, -2.6, None),     # lines at 5 and 13; -3 is not one of them
    (-3, 5.3, 5),
    (13, 5.2, 5),         # an offset past one step is the same grid as 13 - 8
    (-11, 13.4, 13),      # and one more than a step below zero
])
def test_a_grid_offset_outside_one_step_is_wrapped_into_it(tmp_path, offset, value, expected):
    seen = _run(_GRID_SNAP + f"""
const t = targets({offset}, {offset});
return [snapFind({value}, t.x, 0.5), snapFind({value}, t.y, 0.5)];
""", tmp_path)

    assert seen == [expected, expected]


def test_a_custom_grid_with_a_negative_offset_draws_its_lines_on_the_sprite_only(tmp_path):
    """Lines every 4 offset by -3 on a sprite 10 across are at 1, 5 and 9: each drawn where
    the sprite pixel edge is, none at -3 and none past the right edge."""
    seen = _run(_canvas("""
sprite(10, 10); await T.settle();
view.getBoundingClientRect = () => ({ width: 200, height: 160, left: 0, top: 0 });
Object.assign(viewOf().grid, { on: true, w: 4, h: 4, x: -3, y: -3, colour: "#00ff7f" });
const L = stageLayout(), ctx = T.context(); paint(ctx);
const rects = ctx.log.filter((e) => e.op === "rect" && e.fill === "#00ff7f").map((e) => e.args);
return { ox: L.ox, oy: L.oy, cell: L.cell, w: L.w, h: L.h,
  xs: rects.filter((r) => r[2] === 1).map((r) => r[0]), ys: rects.filter((r) => r[3] === 1).map((r) => r[1]),
  spans: rects.map((r) => (r[2] === 1 ? [r[1], r[3]] : [r[0], r[2]])) };
"""), tmp_path)

    ox, oy, cell = seen["ox"], seen["oy"], seen["cell"]
    assert cell == 8                                  # the zoom the canvas helpers set
    assert seen["xs"] == [ox + n * cell for n in (1, 5, 9)]
    assert seen["ys"] == [oy + n * cell for n in (1, 5, 9)]
    # Each line runs across the sprite and no further.
    assert all(span in ([oy, seen["h"]], [ox, seen["w"]]) for span in seen["spans"]), seen["spans"]


@pytest.mark.parametrize("ratio", [1, 1.25, 1.5, 2])
def test_a_pixel_drawn_at_every_zoom_lands_where_the_stage_shows_that_pixel(tmp_path, ratio):
    """At each zoom step and this device pixel ratio: paint the stage into a recorder, find
    where it shows sprite pixel (x, y), press the pencil there, and the stroke is written to
    (x, y), the stage's picture holds it, and the next paint shows it in the same place. A
    pixel is chosen only where whole device pixels can reach it: below 100% several sprite
    pixels share one, and only every (1 / cell)-th starts on a device pixel. The rulers are
    off: their band covers the canvas's top and left edges, and a press there is a guide."""
    seen = _run(_tools(f"""
const pic = sprite(16, 16); await T.settle();
setTool("pencil"); pen.ink = "#ff0000"; pen.size = 1; cam.rulers = false;
window.devicePixelRatio = {ratio};
view.getBoundingClientRect = () => ({{ width: 301, height: 199, left: 10, top: 20 }});
// The draw that shows the stage's picture: a drawImage of it, or a fill with it as a pattern.
const shows = (e) => (e.op === "drawImage" && e.image === doc.buf) ||
                     (e.op === "fillRect" && e.pattern && e.pattern.image === doc.buf);
const shownAt = (ctx) => ctx.log.filter(shows);
const out = [];
for (const zoom of ZOOMS) {{
  cam.zoom = zoom; cam.x = 0; cam.y = 0;
  pic.ctx.clearRect(0, 0, 16, 16);
  const L = stageLayout(), ctx = T.context(); paint(ctx);
  const shown = shownAt(ctx);
  const per = Math.round(1 / L.cell);
  const picks = L.cell >= 1 ? [[8, 8], [7, 9], [0, 15], [15, 0]] : [[0, 0], [per, per], [2 * per, per]];
  const step = {{ zoom, cell: L.cell, draws: shown.length, hits: [] }};
  for (const [x, y] of picks) {{
    const where = T.pixelBox(shown[0], x, y);
    if (x >= 16 || y >= 16) continue;
    const inside = where.x >= 0 && where.y >= 0 &&
                   where.x + where.w <= view.width && where.y + where.h <= view.height;
    if (!inside) continue;
    // A point inside the device pixel the sprite pixel starts in, back in CSS pixels.
    const dx = where.x + Math.min(where.w, 1) / 2, dy = where.y + Math.min(where.h, 1) / 2;
    const event = {{ pointerId: 1, button: 0, altKey: false, shiftKey: false, ctrlKey: false,
      preventDefault() {{}},
      clientX: 10 + dx * 301 / view.width, clientY: 20 + dy * 199 / view.height }};
    const before = edits().length;
    fire("pointerdown", event); fire("pointerup", event);
    await T.settle();
    const sent = edits().slice(before).map((r) => r.body.pixels.map((p) => p.x + "," + p.y).join(" "));
    // The paint that follows shows the new pixel in the same place.
    const again = T.context(); paint(again);
    const box = T.pixelBox(shownAt(again)[0], x, y);
    step.hits.push({{ want: x + "," + y, sent, held: pic.colour(x, y),
      same: [box.x, box.y, box.w, box.h].join() === [where.x, where.y, where.w, where.h].join(),
      covered: shownAt(again).some((e) => e.box.x <= box.x + 1e-9 && e.box.y <= box.y + 1e-9 &&
        e.box.x + e.box.w >= box.x + box.w - 1e-9 && e.box.y + e.box.h >= box.y + box.h - 1e-9) }});
    pic.ctx.clearRect(0, 0, 16, 16);
  }}
  out.push(step);
}}
return out;
"""), tmp_path)

    assert len(seen) == 15, "every zoom step"
    for step in seen:
        assert step["draws"] >= 1, step
        assert step["hits"], f"no pixel of the sprite reachable at {step['zoom']}"
        for hit in step["hits"]:
            assert hit["sent"] == [hit["want"]], (step["zoom"], hit)
            assert hit["held"] == "#ff0000ff", (step["zoom"], hit)
            assert hit["same"] and hit["covered"], (step["zoom"], hit)


# ---- issue 310: a floating transform drawn between the layers around it ------------------

# The server's split of the frame, faked: `answer` is what /api/split says (a promise or a
# value), and its pictures are RGBA bytes the size of the sprite, by name. `drawnOrder()`
# paints the stage into a recorder and lists what each draw showed: "split" for the frame
# put back together from the split, "checker" for the place the float left, "stage" for the
# server's whole-frame picture, "float" for the float drawn over it. `shownPixel(x, y)` is a
# pixel of that put-together frame, `layerPixel(x, y)` one of the layer with the float put
# down in it, each as "#rrggbbaa".
_SPLIT = r"""
T.realCanvases();
const pic = sprite(16, 16); block(pic, 4, 4); await settle();
T.named(doc.buf, "stage");
const hex = (bytes, x, y, w = 16) => "#" + [...bytes.subarray((y * w + x) * 4, (y * w + x) * 4 + 4)]
  .map((n) => n.toString(16).padStart(2, "0")).join("");
// Below: blue everywhere. The layer (at full strength): red everywhere. Above: one black
// pixel at 15, 15.
const bytes = (colour, only) => {
  const out = new Uint8ClampedArray(16 * 16 * 4);
  const [r, g, b, a] = [1, 3, 5, 7].map((i) => parseInt(colour.slice(i, i + 2) || "ff", 16));
  for (let i = 0; i < 16 * 16; i++) if (only === undefined || i === only) out.set([r, g, b, a], i * 4);
  return out;
};
const sent = { below: bytes("#0000ff"), own: bytes("#ff0000"), above: bytes("#000000", 15 * 16 + 15) };
let decoded = 0;
const realPictureFrom = pictureFrom;
pictureFrom = async (name) => { decoded += 1; return sent[name]; };
let answer = { status: 200, body: { exact: true, opacity: 255, width: 16, height: 16,
                                    below: "below", own: "own", above: ["above"] } };
T.route("/api/split", () => answer);
const splits = () => T.requests.filter((r) => r.path.startsWith("/api/split"));
// Painted on a stage of a real size: the stub's box is empty, and the pointer helpers are
// worked out for that, so the box is real only while the picture is painted.
const paintedOnStage = () => {
  const emptyBox = view.getBoundingClientRect;
  view.getBoundingClientRect = () => ({ width: 200, height: 200, left: 0, top: 0 });
  const ctx = T.context();
  try { paint(ctx); } finally { view.getBoundingClientRect = emptyBox; }
  return ctx;
};
const drawnOrder = () => {
  // Whichever picture the stage holds now, unless the test named it.
  if (doc.buf && T.nameOf(doc.buf) !== "new stage") T.named(doc.buf, "stage");
  const c = shownCarry();
  if (c && c.picture) T.named(c.picture, "float");
  if (c && c.lifted) T.named(c.lifted, "lifted");
  if (c && c.gone) T.named(c.gone, "checker");
  const ctx = paintedOnStage();
  const split = splitShown();
  if (split && split.made) T.named(split.made.canvas, "split");   // made as the stage is painted
  // The paper under the sprite is a pattern of its own small canvas; it is not listed.
  if (checkers.pattern) T.named(checkers.pattern.image, "paper");
  return ctx.log.filter((e) => e.op === "drawImage" || (e.op === "fillRect" && e.pattern))
    .map((e) => (e.op === "drawImage" ? T.nameOf(e.image) : T.nameOf(e.pattern.image)))
    .filter((n) => n !== "?" && n !== "paper");
};
const shownPixel = (x, y) => { drawnOrder(); return splitShown().made.canvas.colour(x, y); };
const layerPixel = (x, y) => { drawnOrder(); return hex(splitShown().made.layer, x, y); };
const lift = async () => { select(4, 4, 7, 7); press("ArrowRight"); await settle(); };
"""


def _split(body: str):
    return _xform(_SPLIT + body)


def test_a_lifted_area_shows_the_layers_below_it_and_the_float_sits_between_its_neighbours(tmp_path):
    """The issue's case: the float's layer is drawn without the lifted pixels, over the
    layers below, so they show through where the pixels were; the layers above go over the
    float. One request, for the layer by address, carrying the file's stamp; one picture
    drawn."""
    seen = _run(_split("""
stamps.set(doc.file, "123-456");
const before = drawnOrder();
await lift();
const asked = splits().map((r) => Object.fromEntries(new URLSearchParams(r.path.split("?")[1])));
const out = { before, during: drawnOrder(), asked };
// The layer alone, red everywhere, with the lifted 4 x 4 (now one to the right) cut out
// where it was: x 4 to 7.
out.own = [3, 4, 7, 8].map((x) => hex(sent.own, x, 5));
out.shown = [[3, 5], [4, 5], [5, 5], [5, 4], [8, 5], [15, 15]].map(([x, y]) => shownPixel(x, y));
return out;
"""), tmp_path)

    assert seen["before"] == ["stage"]
    assert seen["during"] == ["split"], "no checker, no stage picture, no float on top"
    assert seen["asked"] == [{"file": "a.aseprite", "frame": "1", "layer": "#1", "expect": "123-456"}]
    assert seen["own"] == ["#ff0000ff", "#00000000", "#00000000", "#ff0000ff"]
    # The layer's own red; below through the hole the lift left; the float (red, green
    # corner at 5, 4) in the layer; the layer above over everything.
    assert seen["shown"] == ["#ff0000ff", "#0000ffff", "#ff0000ff", "#00ff00ff", "#ff0000ff", "#000000ff"]


@pytest.mark.parametrize("opacity, red, green", [(255, "#ff0000ff", "#00ff00ff"),
                                                 (128, "#80007fff", "#00807fff"),
                                                 (77, "#4d00b2ff", "#004db2ff"),
                                                 (0, "#0000ffff", "#0000ffff")])
def test_the_layer_and_its_float_are_drawn_at_the_layer_s_opacity_with_aseprite_s_blend(
        tmp_path, opacity, red, green):
    """The layer, with the float in it, goes over the layers below at the opacity the server
    gives (layer times cel), by Aseprite's integer blend: red over blue at 128 is
    (128, 0, 127), not the (128, 0, 128) a canvas would round to. The same for the sketch of
    a handle drag."""
    seen = _run(_split(f"""
answer.body.opacity = {opacity};
await lift();
const still = [shownPixel(6, 5), shownPixel(5, 4), shownPixel(4, 5)];
fire("pointerdown", at(9, 8)); await settle();        // the float's bottom right corner
fire("pointermove", at(10, 9));
const dragging = [carry.sketch, shownPixel(6, 5), shownPixel(5, 4), shownPixel(4, 5), shownPixel(0, 0)];
fire("pointerup", at(10, 9));
return {{ still, dragging, order: drawnOrder() }};
"""), tmp_path)

    assert seen["still"] == [red, green, "#0000ffff"]
    assert seen["dragging"] == [True, red, green, "#0000ffff", red], "the layer kept round the sketch"
    assert seen["order"] == ["split"]


def test_the_float_replaces_the_pixels_its_layer_kept_as_the_write_does(tmp_path):
    """Partly transparent float pixels over pixels the layer kept: the preview's layer has
    each float pixel with any alpha in place of the layer's pixel, exactly as the write sets
    it, and a float pixel with no alpha leaves the layer's pixel. Checked against the very
    pixels the commit sends."""
    seen = _run(_split("""
// The lifted 4 x 4 at (4, 4): green corner, red, a half-transparent blue at (5, 5), an
// alpha-1 grey at (7, 7) and an empty pixel at (6, 6).
pic.ctx.fillStyle = "#0000ff80"; pic.ctx.fillRect(5, 5, 1, 1);
pic.ctx.fillStyle = "#80808001"; pic.ctx.fillRect(7, 7, 1, 1);
pic.ctx.clearRect(6, 6, 1, 1);
await lift();
for (let i = 0; i < 4; i++) { press("ArrowRight"); await settle(); }   // over kept red, x 9 to 12
const preview = {}, shown = {};
for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) {
  preview[x + "," + y] = layerPixel(x, y); shown[x + "," + y] = shownPixel(x, y);
}
const kept = {};
for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) kept[x + "," + y] = hex(sent.own, x, y);
key("Enter"); await settle();
const write = edits()[0].body.pixels.map((p) => [p.x + "," + p.y, p.color]);
return { preview, shown, kept, write };
"""), tmp_path)

    preview, kept = seen["preview"], seen["kept"]
    write = dict(seen["write"])
    whole = {k: (v + "ff" if len(v) == 7 else v) for k, v in write.items()}
    for where, colour in preview.items():
        assert colour == whole.get(where, kept[where]), where
    assert preview["10,5"] == "#0000ff80", "replaced, not blended over the red"
    assert preview["12,7"] == "#80808001", "an alpha of 1 is kept, not lost to a canvas"
    assert "11,6" not in write and preview["11,6"] == "#ff0000ff", "no alpha: the layer's pixel stays"
    assert preview["5,5"] == "#00000000", "lifted and not covered: erased"
    # On the stage, over the blue below: the half-transparent blue is blue, and the alpha-1
    # grey, which took the red's place in the layer, moves the blue by less than a level.
    assert seen["shown"]["10,5"] == "#0000ffff"
    assert seen["shown"]["12,7"] == "#0000ffff"
    assert seen["shown"]["13,7"] == "#ff0000ff"


def test_a_float_that_cannot_be_applied_is_not_put_down_and_is_drawn_faint_over_the_frame(tmp_path):
    seen = _run(_split("""
answer.body.opacity = 128;
await lift();
for (let i = 0; i < 3; i++) { press("ArrowRight"); await settle(); }   // green corner at 8, 4
const on = layerPixel(8, 4);
carry.note = "Too many pixels for one change";       // as a count over the cap says it
const noted = layerPixel(8, 4);
for (let i = 0; i < 12; i++) { press("ArrowRight"); await settle(); }  // wholly off the canvas
const ctx = paintedOnStage();
const float = ctx.log.find((e) => e.op === "drawImage" && e.image === carry.picture);
return { note: Boolean(carry.note), on, noted, layer: layerPixel(9, 5), order: drawnOrder(),
         alpha: Math.round(float.alpha * 1000) / 1000 };
"""), tmp_path)

    assert seen["note"] is True
    assert seen["on"] == "#00ff00ff" and seen["noted"] == "#ff0000ff", "not put down"
    assert seen["layer"] == "#ff0000ff"
    assert seen["order"] == ["split", "float"]
    assert seen["alpha"] == 0.251


def test_a_lasso_lift_cuts_only_its_selected_pixels_from_the_layer(tmp_path):
    seen = _run(_split("""
setTool("lasso"); key("Escape"); key("Escape");
sel.rect = { x: 4, y: 4, w: 3, h: 3, mask: [[true, true, true], [true, false, true], [true, true, true]] };
press("ArrowRight"); await settle();
return [4, 5, 6].map((x) => hex(sent.own, x, 5));
"""), tmp_path)

    assert seen == ["#00000000", "#ff0000ff", "#00000000"], "the hole in the ring stays on its layer"


def test_every_layer_above_is_drawn_in_turn_over_the_float(tmp_path):
    """Two overlapping half-transparent layers above: each goes over what is under it in
    turn, as Aseprite draws them, which is not the same as the two drawn into one picture
    first."""
    seen = _run(_split("""
sent.a1 = bytes("#ffffff80"); sent.a2 = bytes("#00000080");
answer.body.above = ["a1", "a2"];
await lift();
return [shownPixel(6, 5), shownPixel(4, 5)];
"""), tmp_path)

    # Red, then white at 128: (255, 128, 128); then black at 128: (127, 64, 64).
    # Blue through the hole, then white: (128, 128, 255); then black: (64, 64, 127).
    assert seen == ["#7f4040ff", "#40407fff"]


@pytest.mark.parametrize("why", ["hidden", "tilemap", "reference", "blend", "z-index", "mismatch",
                                 "too large", "too many layers", "size unknown"])
def test_a_split_the_server_says_is_not_exact_keeps_the_checker(tmp_path, why):
    seen = _run(_split(f"""
answer = {{ status: 200, body: {{ exact: false, why: "{why}" }} }};
await lift();
return {{ order: drawnOrder(), split: Boolean(carry.split), said: heard(), decoded }};
"""), tmp_path)

    assert seen == {"order": ["stage", "checker", "float"], "split": False, "said": [], "decoded": 0}


@pytest.mark.parametrize("change", ["width", "height", "above"])
def test_a_split_of_another_size_or_shape_is_not_used(tmp_path, change):
    seen = _run(_split(f"""
const change = "{change}";
if (change === "above") answer.body.above = "above";
else answer.body[change] = 17;
await lift();
return {{ order: drawnOrder(), split: Boolean(carry.split) }};
"""), tmp_path)

    assert seen == {"order": ["stage", "checker", "float"], "split": False}


def test_a_sprite_over_the_layer_cap_is_not_split_and_keeps_the_checker(tmp_path):
    seen = _run(_xform(_SPLIT + """
const big = sprite(300, 300); block(big, 4, 4); await settle();
T.named(doc.buf, "stage");
await lift();
return { asked: splits().length, order: drawnOrder() };
"""), tmp_path)

    assert seen == {"asked": 0, "order": ["stage", "checker", "float"]}


def test_a_late_split_does_not_hold_up_the_lift_and_shows_when_it_comes(tmp_path):
    seen = _run(_split("""
const gate = T.deferred();
const body = answer.body;
answer = gate.promise.then(() => ({ status: 200, body }));
await lift();
const out = { lifted: Boolean(carry && carry.rows), waiting: drawnOrder() };
press("ArrowRight"); await settle();                      // still works meanwhile
out.moved = floatBox();
gate.go(); await settle();
out.after = drawnOrder();
return out;
"""), tmp_path)

    assert seen["lifted"] is True and seen["waiting"] == ["stage", "checker", "float"]
    assert seen["moved"] == "6,4,4,4"
    assert seen["after"] == ["split"]


@pytest.mark.parametrize("meanwhile", ["write", "escape", "layer"])
def test_a_split_that_comes_when_it_is_no_longer_wanted_is_not_decoded_or_used(tmp_path, meanwhile):
    """Pictures of the frame as it was before a write would hide that write; a float that
    has gone, or a stage showing another layer, has no use for them. Not even decoded."""
    seen = _run(_split(f"""
const gate = T.deferred();
const body = answer.body;
answer = gate.promise.then(() => ({{ status: 200, body }}));
await lift();
const c = carry, how = "{meanwhile}";
if (how === "write") doc.version += 1;     // a write answered while the split was rendering
if (how === "escape") {{ key("Escape"); await settle(); }}
if (how === "layer") doc.layer = "#2";      // the stage moved to another layer
gate.go(); await settle();
return {{ split: Boolean(c.split), decoded, order: drawnOrder()[0] }};
"""), tmp_path)

    assert seen["split"] is False and seen["decoded"] == 0
    assert seen["order"] == "stage"


@pytest.mark.parametrize("meanwhile", ["write", "escape", "layer"])
def test_a_split_that_stops_being_wanted_while_it_is_decoded_is_not_used(tmp_path, meanwhile):
    seen = _run(_split(f"""
const gate = T.deferred();
pictureFrom = async (name) => {{ decoded += 1; await gate.promise; return sent[name]; }};
await lift();
const c = carry, how = "{meanwhile}";
if (how === "write") doc.version += 1;
if (how === "escape") {{ key("Escape"); await settle(); }}
if (how === "layer") doc.layer = "#2";
gate.go(); await settle();
return {{ split: Boolean(c.split), decoded }};
"""), tmp_path)

    assert seen == {"split": False, "decoded": 3}


@pytest.mark.parametrize("failure", ["status", "reject", "undecodable"])
def test_a_failed_split_leaves_the_checker_and_says_nothing(tmp_path, failure):
    seen = _run(_split(f"""
const how = "{failure}";
if (how === "status") answer = {{ status: 500, body: {{ error: "Aseprite did not answer." }} }};
if (how === "reject") answer = {{ reject: "network" }};
if (how === "undecodable") pictureFrom = async () => {{ throw new Error("not a picture"); }};
await lift();
return {{ order: drawnOrder(), said: heard(), carrying: Boolean(carry) }};
"""), tmp_path)

    assert seen == {"order": ["stage", "checker", "float"], "said": [], "carrying": True}


def test_the_split_s_pictures_are_decoded_as_exact_bytes_and_a_wrong_size_is_refused(tmp_path):
    """The real decoder: base64 of deflated RGBA rows, partly transparent pixels kept to the
    last bit, which a PNG drawn into a canvas would not keep."""
    import zlib

    raw = bytes([10, 20, 30, 1, 200, 100, 50, 128] * 8)            # 4 x 4 pixels
    data = base64.b64encode(zlib.compress(raw)).decode()
    seen = _run(f"""
const got = await pictureFrom("{data}", 4, 4);
let wrong = null;
try {{ await pictureFrom("{data}", 4, 5); }} catch (problem) {{ wrong = String(problem.message); }}
let broken = null;
try {{ await pictureFrom("bm90IGRlZmxhdGVk", 4, 4); }} catch (problem) {{ broken = "refused"; }}
return {{ got: [...got], type: got.constructor.name, wrong, broken }};
""", tmp_path)

    assert seen["got"] == list(raw) and seen["type"] == "Uint8ClampedArray"
    assert seen["wrong"] == "a picture of the wrong size"
    assert seen["broken"] == "refused"


def test_a_split_answered_stale_drops_the_float_and_its_pictures(tmp_path):
    seen = _run(_split("""
answer = { status: 409, body: { error: "changed", stale: true } };
await lift();
return { carrying: Boolean(carry), order: drawnOrder() };
"""), tmp_path)

    assert seen == {"carrying": False, "order": ["stage"]}


def test_an_outside_change_after_the_split_came_drops_the_float_and_its_pictures(tmp_path):
    seen = _run(_split("""
await lift();
const c = carry, had = Boolean(c.split);
changedOutside(doc.file); await settle();
return { had, carrying: Boolean(carry), kept: Boolean(c.split), order: drawnOrder() };
"""), tmp_path)

    assert seen == {"had": True, "carrying": False, "kept": False, "order": ["stage"]}


def test_a_write_while_floating_makes_the_split_old_and_the_checker_comes_back(tmp_path):
    seen = _run(_split("""
await lift();
const during = drawnOrder();
doc.version += 1;                       // what any answered write does to the frame
return { during, after: drawnOrder() };
"""), tmp_path)

    assert seen["during"] == ["split"]
    assert seen["after"][0] == "stage" and "checker" in seen["after"]


def test_escape_drops_the_split_and_the_stage_is_the_servers_picture_at_once(tmp_path):
    seen = _run(_split("""
await lift();
const c = carry;
key("Escape"); await settle();
return { order: drawnOrder(), kept: Boolean(c.split) };
"""), tmp_path)

    assert seen == {"order": ["stage"], "kept": False}


def test_the_frame_is_put_back_together_once_for_each_state_of_the_float(tmp_path):
    """Not for each paint: painting again with the float where it was reuses the picture;
    a move makes a new one, worked out only where the float is, and the same as the whole
    frame worked out again, the place it moved from included."""
    seen = _run(_split("""
sent.a1 = bytes("#ffffff80"); answer.body.above = ["above", "a1"]; answer.body.opacity = 77;
await lift();
drawnOrder();
const first = splitShown().made;
drawnOrder(); drawnOrder();
const same = splitShown().made === first;
const whole = () => {
  const split = splitShown(), all = composeSplit(split, split.made.layer);
  let wrong = 0;
  for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) {
    if (split.made.canvas.colour(x, y) !== hex(all, x, y)) wrong += 1;
  }
  return wrong;
};
const out = { same, wrongFirst: whole() };
for (let i = 0; i < 3; i++) { press("ArrowDown"); await settle(); drawnOrder(); }
out.moved = splitShown().made !== first; out.canvasKept = splitShown().made.canvas === first.canvas;
out.wrongMoved = whole();
return out;
"""), tmp_path)

    assert seen == {"same": True, "wrongFirst": 0, "moved": True, "canvasKept": True, "wrongMoved": 0}


def test_a_committed_result_is_held_with_its_layer_at_the_layer_s_opacity(tmp_path):
    seen = _run(_split("""
answer.body.opacity = 128;
await lift();
key("Enter"); await settle();
const shown = held();
return [[6, 5], [4, 5], [0, 0], [15, 15]].map(([x, y]) => shown.colour(x, y));
"""), tmp_path)

    # The float's red and the layer's red over blue at 128; blue through the hole; above.
    assert seen == ["#80007fff", "#0000ffff", "#80007fff", "#000000ff"]


def test_a_committed_split_float_stays_drawn_from_the_split_until_the_frame_is_read_again(tmp_path):
    """Applied: while the write is on its way the stage is still the split; once it is
    answered, the result drawn from the split stays until the frame is read again, then
    the stage is the server's new picture, and the split's pictures are let go."""
    seen = _run(_split("""
const editGate = T.deferred();
T.route("/api/edit", async () => { await editGate.promise; return { status: 200, body: {} }; });
// The frame read after the write, held back so the moment between can be looked at.
const frameGate = T.deferred();
const realShow = showFrame;
showFrame = async () => {
  await frameGate.promise;
  doc.buf = T.named(T.canvas(16, 16), "new stage"); doc.shown = null; draw();
};
await lift();
const c = carry;
key("Enter"); await settle();
const writing = drawnOrder();
editGate.go(); await settle();
const answered = drawnOrder();
const shown = held();
const pixels = shown && [[3, 5], [4, 5], [5, 5], [5, 4], [15, 15]].map(([x, y]) => shown.colour(x, y));
doc.version += 1;                       // another write to the frame: the hold would hide it
const afterWrite = drawnOrder();
frameGate.go(); await settle();
const released = c.split === null;
return { writing, answered, pixels, afterWrite, released, read: drawnOrder() };
"""), tmp_path)

    assert seen["writing"] == ["split"]
    assert len(seen["answered"]) == 1 and seen["answered"][0].startswith("canvas"), seen["answered"]
    # Own layer left of the hole; below through the hole; the float (moved one right, red
    # with its green corner now at 5, 4); the layer above over everything.
    assert seen["pixels"] == ["#ff0000ff", "#0000ffff", "#ff0000ff", "#00ff00ff", "#000000ff"]
    assert seen["afterWrite"] == ["stage"]
    assert seen["released"] is True
    assert seen["read"] == ["new stage"]


@pytest.mark.parametrize("moved", ["buf", "file", "frame"])
def test_a_held_result_is_let_go_when_the_stage_shows_something_else(tmp_path, moved):
    seen = _run(_split(f"""
await lift();
key("Enter"); await settle();
const had = Boolean(held()), how = "{moved}";
if (how === "buf") doc.buf = T.named(T.canvas(16, 16), "new stage");
if (how === "file") doc.file = "b.aseprite";
if (how === "frame") doc.frame = 2;
return {{ had, now: held() === null, kept: stageHold === null }};
"""), tmp_path)

    assert seen == {"had": True, "now": True, "kept": True}


# Aseprite's own render of random stacks (below, layer, above; each pixel any colour and any
# alpha, many at 0, 1 and 255) with the middle layer at five opacities, RGB and grayscale:
# made by drawing each stack into a real sprite and rendering it with the CLI, as the stage
# does (tests/data/aseprite_normal_blend.json; `test_studio_split.py` checks it still holds).
_BLEND_FIXTURE = pathlib.Path(__file__).parent / "data" / "aseprite_normal_blend.json"


def test_the_page_s_blend_is_aseprite_s_to_the_last_level(tmp_path):
    fixture = json.loads(_BLEND_FIXTURE.read_text(encoding="utf-8"))
    seen = _run(f"""
const fx = {json.dumps(fixture)};
const out = {{}};
for (const mode of ["rgb", "gray"]) {{
  const {{ stacks, stage }} = fx[mode];
  out[mode] = fx.ops.map((op, oi) => {{
    let wrong = 0;
    stacks.forEach(([below, layer, above], n) => {{
      const bytes = (pixel) => new Uint8ClampedArray(pixel);
      const split = {{ below: bytes(below), above: [bytes(above)], opacity: op }};
      const got = [...composeSplit(split, new Uint8ClampedArray(layer))];
      const want = stage[oi][n];
      if (want[3] === 0 ? got[3] !== 0 : got.join() !== want.join()) wrong += 1;
    }});
    return [stacks.length, wrong];
  }});
}}
return out;
""", tmp_path)

    for mode in ("rgb", "gray"):
        assert len(seen[mode]) == 5
        for count, wrong in seen[mode]:
            assert count >= 64 and wrong == 0, (mode, seen[mode])
