"""The picture of a frame split around one layer, for a floating transform (issue 310).

The stage shows the server's flattened render of a frame. While a transform floats, the
page draws the frame itself instead: the layers below the lifted layer as one picture,
then the layer with the float put down in it as the write will put it, at the layer's
opacity, then each shown layer above, one at a time. Aseprite's renderer draws a frame
the same way, layer after layer onto what is already there, so the page composites with
Aseprite's own integer arithmetic for a normal blend (`rgba_blender_normal`, measured
equal to `Image:drawImage` and to the CLI render with no difference at all) and its
picture is the stage's picture to the last level.

One read-only Aseprite launch makes the pictures: the other layers are hidden in memory,
each picture is drawn with `Image:drawSprite`, and nothing is saved. The layer comes at
full strength (its own and its cel's opacity set to 255 in memory) with the opacity the
frame draws it at; each layer above comes as the frame draws it, at its own opacity, and
one with nothing on the frame is left out. The pictures travel as raw RGBA, deflated: a
PNG decoded into a browser canvas is premultiplied, which would change the colour of a
partly transparent pixel.

"Exact" means: the pictures put together with that arithmetic, the same steps the page
takes, equal the very render the stage shows (`/api/preview` at scale 1, from its cache
when it has it), pixel for pixel. Anything that breaks that is not exact by construction,
whatever the cause; measured, that is an indexed sprite with a layer or cel below full
opacity, which its stage render does not apply. Some stacks are
refused by name before anything is drawn: a lifted layer that is hidden, a reference or a
tilemap layer; a blend mode other than normal on the layer or a shown layer above it; a
cel z-index; more than MAX_SPLIT_ABOVE shown layers above; a canvas over MAX_SPLIT_PIXELS
or of a size that cannot be read without launching Aseprite. An answer over
MAX_SPLIT_BYTES is refused too. Not exact sends no pictures, and the page keeps the
checker.
"""

from __future__ import annotations

import base64
import contextlib
import io
import shutil
import tempfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image as PILImage

from ..core import asefile
from ..core.models import FRAME_GUARD_LUA
from ..core.paths import scratch_folder
from ..core.runner import run_lua
from ..tools.common import lua_path, resolve_path

# The most canvas pixels a split is made for: the page's own cap on a layer it holds
# (`LAYER_CAP` in studio.js).
MAX_SPLIT_PIXELS = 65_536
# The most shown layers above the lifted one (with anything on the frame) that are sent one
# by one. The page blends each over the float's box on every move: measured in Node at the
# cap, a 256 x 256 float of noise under eight such layers takes 35 ms a move.
MAX_SPLIT_ABOVE = 8
# The most bytes of pictures (deflated, base64) in one answer: a second bound on its size,
# whatever the pixel count and the layers come to. Ten pictures of noise at the pixel cap
# come to about 3.5 MB, so this is reached only if a bound above is not kept.
MAX_SPLIT_BYTES = 4 * 1024 * 1024
# The image types the studio lists whose size is read from the file's header.
_PIL_SIZED = {".png", ".gif", ".bmp", ".jpg", ".jpeg", ".tga"}

# Why a split is not exact, as the page and the tests read them.
HIDDEN = "hidden"
TILEMAP = "tilemap"
REFERENCE = "reference"
BLEND = "blend"
Z_INDEX = "z-index"
MISMATCH = "mismatch"
TOO_LARGE = "too large"
TOO_MANY = "too many layers"
UNKNOWN_SIZE = "size unknown"

_SPLIT_LUA = r"""
local spr = open_sprite(ARG.src)
local framenum = require_frame(spr, ARG.frame, "frame")
local target = find_layer(spr, ARG.layer)
if target.isGroup then error("'" .. target.name .. "' is a group, which holds no pixels.", 0) end

-- Every layer that draws, bottom first, as the renderer meets them; and whether each one
-- is shown at all, which needs every group above it shown too. Kept by position: a layer
-- read twice is two Lua objects, equal by `==` but not the same table key.
local leaves, shown = {}, {}
local function walk(layers, visible)
  for _, lyr in ipairs(layers) do
    local on = visible and lyr.isVisible
    if lyr.isGroup then walk(lyr.layers, on)
    else leaves[#leaves + 1] = lyr; shown[#leaves] = on end
  end
end
walk(spr.layers, true)
local at = nil
for i, lyr in ipairs(leaves) do if lyr == target then at = i end end

local function refuse(why)
  RESULT = { exact = false, why = why }
end
local function flag(lyr, name)
  local ok, value = pcall(function() return lyr[name] end)
  return ok and value == true
end

local cel = target:cel(framenum)
-- The opacity Aseprite draws the layer's cel at: layer and cel opacity multiplied and
-- rounded once (MUL_UN8; measured).
local opacity = (target.opacity * (cel and cel.opacity or 255) + 127) // 255
local why = nil
-- A reference layer elsewhere is left out of both the stage's render and these pictures
-- (measured: `drawSprite` and the CLI's `--save-as` skip it alike); one lifted from shows
-- pixels the stage never did.
if not shown[at] then why = ARG.HIDDEN
elseif flag(target, "isTilemap") then why = ARG.TILEMAP
elseif flag(target, "isReference") then why = ARG.REFERENCE
else
  for i, lyr in ipairs(leaves) do
    if i >= at and shown[i] and lyr.blendMode ~= BlendMode.NORMAL then why = ARG.BLEND break end
    local c = lyr:cel(framenum)
    if c ~= nil and c.zIndex ~= 0 then why = ARG.Z_INDEX break end
  end
end
if why ~= nil then refuse(why) return end

-- A picture of the frame with only the layers `keep` says yes to, as shown; every layer is
-- put back as it was before the next.
local function picture(keep)
  local was = {}
  for i, lyr in ipairs(leaves) do was[i] = lyr.isVisible; lyr.isVisible = was[i] and keep(i) end
  local img = Image(spr.width, spr.height, ColorMode.RGB)
  img:clear()
  img:drawSprite(spr, framenum)
  for i, lyr in ipairs(leaves) do lyr.isVisible = was[i] end
  return img
end

-- Each shown layer above with something on the frame, as the frame draws it.
local above = {}
for i = at + 1, #leaves do
  if shown[i] then
    local img = picture(function(j) return j == i end)
    if not img:isEmpty() then
      if #above == ARG.max_above then refuse(ARG.TOO_MANY) return end
      above[#above + 1] = img
    end
  end
end
local below = picture(function(i) return i < at end)
-- The layer alone at full strength, which the page puts the float in before it draws the
-- two at `opacity`, as the written layer will be drawn.
local was_layer, was_cel = target.opacity, cel and cel.opacity
target.opacity = 255
if cel then cel.opacity = 255 end
local full = picture(function(i) return i == at end)
target.opacity = was_layer
if cel then cel.opacity = was_cel end

below:saveAs(ARG.below)
full:saveAs(ARG.own)
-- The layers above as one strip, bottom first, each a band the height of the sprite: every
-- save is to a path the server handed in. Drawn onto an empty strip, a picture is copied.
if #above > 0 then
  local strip = Image(spr.width, spr.height * #above, ColorMode.RGB)
  strip:clear()
  for k, img in ipairs(above) do
    strip:drawImage(img, Point(0, (k - 1) * spr.height), 255, BlendMode.NORMAL)
  end
  strip:saveAs(ARG.above)
end
if ARG.check then
  -- The pictures put together as the page puts them together: below, the layer at its
  -- opacity, each layer above in turn, with Aseprite's own normal blend.
  local frame = Image(below)
  frame:drawImage(full, Point(0, 0), opacity, BlendMode.NORMAL)
  for _, img in ipairs(above) do frame:drawImage(img, Point(0, 0), 255, BlendMode.NORMAL) end
  frame:saveAs(ARG.made)
end
RESULT = { exact = true, opacity = opacity, width = spr.width, height = spr.height, above = #above }
"""


def canvas_size(path: Path) -> tuple[int, int] | None:
    """The canvas size of a file the studio lists, read from its header without launching
    Aseprite, or None when it cannot be read that way."""
    if path.suffix.lower() in (".aseprite", ".ase"):
        head = asefile.read_header(path)
        return None if head is None else (head.width, head.height)
    if path.suffix.lower() in _PIL_SIZED:
        try:
            with PILImage.open(path) as picture:       # the header only; nothing decoded
                return picture.size
        except (OSError, ValueError, PILImage.DecompressionBombError):
            return None
    return None


def _rgba(data: bytes) -> PILImage.Image:
    with PILImage.open(io.BytesIO(data)) as picture:
        return picture.convert("RGBA")


def same_picture(a: PILImage.Image, b: PILImage.Image) -> bool:
    """Equal pixel for pixel, a pixel with no alpha being equal to any other: its colour
    shows nowhere and is not kept the same way by every path."""
    if a.size != b.size:
        return False

    def kept(picture: PILImage.Image) -> bytes:
        clean = PILImage.new("RGBA", picture.size, (0, 0, 0, 0))
        clean.paste(picture, mask=picture.getchannel("A").point(lambda v: 255 if v else 0))
        return clean.tobytes()

    return kept(a) == kept(b)


def _packed(picture: PILImage.Image) -> str:
    """A picture as the page reads it: raw RGBA rows, deflated, in base64."""
    return base64.b64encode(zlib.compress(picture.convert("RGBA").tobytes(), 6)).decode("ascii")


def _read(path: Path) -> PILImage.Image:
    with PILImage.open(path) as picture:
        return picture.convert("RGBA")


def layer_split(filename: str, layer: str, frame: int = 1, *, check: bool = True,
                stage: Callable[[], bytes] | None = None) -> dict[str, Any]:
    """The frame split around `layer` (a name or an address).

    Exact: `{"exact": True, "opacity": <layer x cel, 0-255>, "width", "height",
    "format": "rgba-deflate", "below": <picture>, "own": <picture>, "above": [<picture>,
    ...]}`, where "own" is the layer alone at full strength (the frame draws it at
    "opacity") and "above" the shown layers above with something on the frame, bottom
    first, each as the frame draws it. Not exact: `{"exact": False, "why": <reason>}` and
    no pictures. `stage` gives the PNG the stage shows for the frame (the studio passes
    its preview cache); by default it is rendered as `/api/preview` renders it.
    `check=False` skips the comparison with it; it exists to measure what it costs.
    """
    src = resolve_path(filename)
    size = canvas_size(src)
    if size is None:
        return {"exact": False, "why": UNKNOWN_SIZE}
    if size[0] * size[1] > MAX_SPLIT_PIXELS:
        return {"exact": False, "why": TOO_LARGE}
    folder = Path(tempfile.mkdtemp(prefix="asemcp_split_", dir=scratch_folder()))
    try:
        args: dict[str, Any] = {
            "src": lua_path(src), "layer": layer, "frame": int(frame), "check": bool(check),
            "max_above": MAX_SPLIT_ABOVE,
            **{name: lua_path(folder / f"{name}.png") for name in ("below", "own", "above", "made")},
            "HIDDEN": HIDDEN, "TILEMAP": TILEMAP, "REFERENCE": REFERENCE, "BLEND": BLEND,
            "Z_INDEX": Z_INDEX, "TOO_MANY": TOO_MANY,
        }
        got = run_lua(FRAME_GUARD_LUA + _SPLIT_LUA, args)
        if not got.get("exact"):
            return {"exact": False, "why": str(got.get("why") or MISMATCH)}
        if check:
            if stage is None:
                from ..tools import inspect as inspect_tools

                def stage() -> bytes:
                    return inspect_tools.render_preview(filename, frame=int(frame), scale=1).data

            if not same_picture(_read(folder / "made.png"), _rgba(stage())):
                return {"exact": False, "why": MISMATCH}
        width, height, count = int(got["width"]), int(got["height"]), int(got["above"])
        strip = _read(folder / "above.png") if count else None
        out: dict[str, Any] = {"exact": True, "opacity": int(got["opacity"]),
                               "width": width, "height": height, "format": "rgba-deflate",
                               "below": _packed(_read(folder / "below.png")),
                               "own": _packed(_read(folder / "own.png")),
                               "above": [_packed(strip.crop((0, k * height, width, (k + 1) * height)))
                                         for k in range(count)] if strip else []}
        if len(out["below"]) + len(out["own"]) + sum(map(len, out["above"])) > MAX_SPLIT_BYTES:
            return {"exact": False, "why": TOO_LARGE}
        return out
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(folder)
