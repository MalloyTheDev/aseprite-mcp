"""Inspection & preview: structured info, a visual PNG preview, raw pixels, listing."""

from __future__ import annotations

import contextlib
import io
import math
import os
import re
import tempfile
from pathlib import Path

from mcp.server.mcpserver import Image

from ..app import mcp
from ..core import asefile, config, craft, figure, indexed, quality, ramplint, spritediff
from ..core.errors import ValidationFailed
from ..core.limits import (
    MAX_ASSESS_PIXELS,
    MAX_COLOR_LIST_LENGTH,
    MAX_DIFF_COLORS,
    MAX_PREVIEW_EDGE,
    MAX_READ_REGION_PIXELS,
    check_list_length,
    check_region_size,
)
from ..core.models import FRAME_GUARD_LUA
from ..core.paths import scratch_folder
from ..core.runner import AsepriteError, run_cli, run_lua
from .common import lua_path, parse_color, resolve_path


@mcp.tool()
def get_sprite_info(filename: str) -> dict:
    """Return structured info about a sprite: size, colour mode, frames (with
    durations), the full layer tree (names, opacity, blend mode, visibility),
    animation tags, and palette size."""
    src = resolve_path(filename)
    body = """
    local spr = open_sprite(ARG.src)
    RESULT = sprite_info(spr)
    """
    info = run_lua(body, {"src": lua_path(src)})
    info["path"] = str(src)
    return info


@mcp.tool()
def render_preview(filename: str, frame: int = 1, scale: int = 8,
                   views: list[str] | None = None,
                   frames: list[int] | None = None) -> Image:
    """Render a frame, or several side by side, as an image you can view. Writes no file.

    Use this to *see* your work. frame is 1-based; scale enlarges small sprites
    (default 8x) so individual pixels are visible. A large sprite is shown at a lower
    scale, so the image is at most 2048 px on its longer side; one already longer than
    that is shown at 1x. A frame the sprite does not have is refused, not swapped for
    another.

    Args:
        frames: Several frames in one image, left to right in the order given, each
            labelled with its number: `[1, 2, 3, 4]` shows a cycle at once, which is how
            to look at an animation (do not export a sheet to look at it). Up to 16
            frames; replaces `frame`. With `views`, each view is a row. A strip that
            would pass 2048 px even at 1x is refused before anything is drawn; a list
            of one frame is the same as `frame`.
        views: Show the frame several ways side by side, labelled, instead of in colour
            alone. Choose from "color"; "value", the frame in greys of each colour's own
            lightness, which shows whether the forms read without hue (a figure drawn in
            dark colours on a dark outline turns to mud here and nowhere else);
            "silhouette", every drawn pixel black on white, which shows whether the shape
            reads with no interior and whether its parts have air between them; and
            "actual", the frame at 1x, the size a player sees. `["color", "value",
            "silhouette"]` is the usual check after a pass. Still one launch.
    """
    if views is not None:
        views = _check_views(views)
    if frames is not None:
        frames = _check_frames(frames)
    src = resolve_path(filename)
    if not src.exists():
        raise AsepriteError(f"No such sprite: {src}")
    scale = max(1, min(int(scale), 32))
    head = asefile.read_header(src)
    if frames is not None and len(frames) == 1:
        # One frame is not a strip: it takes the single-frame route, so it is shown and
        # sized (an oversized frame at 1x) exactly as `frame=` would show it.
        frame, frames = frames[0], None
    if frames is not None:
        return Image(data=_frames_strip(src, head, frames, views or ["color"], scale),
                     format="png")
    if head is not None:
        # Both from the header, so neither costs a launch. Aseprite renders frame 1 for a
        # frame range past the end, which showed the caller a frame it had not asked for.
        if not 1 <= int(frame) <= head.frames:
            raise ValidationFailed(
                f"frame {frame} does not exist; the sprite has {head.frames} frame(s), "
                f"numbered 1-{head.frames}."
            )
        scale = min(scale, max(1, MAX_PREVIEW_EDGE // max(head.width, head.height)))
    f0 = max(0, int(frame) - 1)
    # The views are built from one render at 1x and scaled here, where each panel's
    # scale can be fitted to the sheet rather than to the frame alone.
    render_scale = 1 if views else scale

    fd, out = tempfile.mkstemp(suffix=".png", prefix="asemcp_prev_", dir=scratch_folder())
    os.close(fd)
    try:
        run_cli([
            str(src),
            "--frame-range", f"{f0},{f0}",
            "--scale", str(render_scale),
            "--save-as", out,
        ])
        data = Path(out).read_bytes()
    finally:
        with contextlib.suppress(OSError):
            os.unlink(out)
    if views:
        data = _views_sheet(data, views, scale)
    return Image(data=data, format="png")


# The ways render_preview can show a frame besides colour. Each is a check pixel artists
# make by eye, and a model judging its own work only gets to make it if it is shown.
PREVIEW_VIEWS = ("color", "value", "silhouette", "actual")
_SHEET_GAP = 12
_LABEL_H = 14
_CHECKER = ((205, 205, 205, 255), (230, 230, 230, 255))
_CHECKER_CELL = 8


def _check_views(views: list[str]) -> list[str]:
    if not isinstance(views, list) or not views:
        raise ValidationFailed(
            f"views is empty; choose one or more of {list(PREVIEW_VIEWS)}, or leave it "
            "out for the colour image alone.")
    unknown = [v for v in views if v not in PREVIEW_VIEWS]
    if unknown:
        raise ValidationFailed(
            f"views has {unknown}, which render_preview does not draw; choose from "
            f"{list(PREVIEW_VIEWS)}.")
    if len(set(views)) != len(views):
        raise ValidationFailed(f"views names a view twice: {views}.")
    return list(views)


MAX_PREVIEW_FRAMES = 16

# Draws each asked-for frame as the whole sprite shows it (visible layers, blend modes and
# opacity, as an export does) into its own image, and saves those to the given temporary
# files. The sprite itself is never saved.
_FRAMES_LUA = """
local spr = open_sprite(ARG.src)
for i, f in ipairs(ARG.frames) do
  if f < 1 or f > #spr.frames then
    error("frame " .. f .. " does not exist; the sprite has " .. #spr.frames .. " frame(s).", 0)
  end
  local image = Image(spr.spec)
  image:drawSprite(spr, f)
  image:saveAs{ filename = ARG.out[i], palette = spr.palettes[1] }
end
RESULT = { ok = true }
"""


def _check_frames(frames: list[int]) -> list[int]:
    if not isinstance(frames, list) or not frames:
        raise ValidationFailed("frames is empty; list the 1-based frames to show, such as [1, 2, 3].")
    if len(frames) > MAX_PREVIEW_FRAMES:
        raise ValidationFailed(
            f"frames lists {len(frames)} frames; one preview shows at most {MAX_PREVIEW_FRAMES}. "
            "Look at the rest in a second call.")
    if any(isinstance(f, bool) or not isinstance(f, int) or f < 1 for f in frames):
        raise ValidationFailed(f"frames must be whole frame numbers from 1; it was {frames}.")
    return list(frames)


def _frames_strip(src: Path, head, frames: list[int], views: list[str], scale: int) -> bytes:
    """Several frames side by side, each labelled, in one launch and no file left behind."""
    from PIL import Image as PILImage

    if head is not None:
        missing = [f for f in frames if f > head.frames]
        if missing:
            raise ValidationFailed(
                f"frame(s) {missing} do not exist; the sprite has {head.frames} frame(s), "
                f"numbered 1-{head.frames}.")
        # Sized from the header before the launch: a strip refused only after it was
        # drawn had every frame rendered first (16 frames of a 4096 px sprite is about
        # a gigabyte of pixels) for nothing.
        _grid_geometry(len(frames), head.width, head.height, views, scale,
                       _label_width(_grid_labels(frames, views)))
    folder = tempfile.mkdtemp(prefix="asemcp_frames_", dir=scratch_folder())
    outs = [os.path.join(folder, f"f{n}.png") for n in range(len(frames))]
    try:
        run_lua(_FRAMES_LUA, {"src": lua_path(src), "frames": frames,
                              "out": [lua_path(Path(o)) for o in outs]})
        images = []
        for out in outs:
            with PILImage.open(out) as rendered:
                images.append(rendered.convert("RGBA"))
    finally:
        for out in outs:
            with contextlib.suppress(OSError):
                os.unlink(out)
        with contextlib.suppress(OSError):
            os.rmdir(folder)
    return _grid_sheet(frames, images, views, scale)


def _backed(panel):
    """`panel` over a checkerboard, as an editor shows transparency."""
    from PIL import Image as PILImage

    backdrop = PILImage.new("RGBA", panel.size, _CHECKER[0])
    cells = backdrop.load()
    for py in range(panel.height):
        for px in range(panel.width):
            if (px // _CHECKER_CELL + py // _CHECKER_CELL) % 2:
                cells[px, py] = _CHECKER[1]
    backdrop.alpha_composite(panel)
    return backdrop


def _grid_labels(frames: list[int], views: list[str]) -> list[list[str]]:
    several = len(views) > 1
    return [[f"frame {f} {view}" if several else f"frame {f}" for view in views] for f in frames]


def _label_width(labels: list[list[str]]) -> int:
    from PIL import Image as PILImage
    from PIL import ImageDraw

    measure = ImageDraw.Draw(PILImage.new("RGB", (1, 1)))
    return max(math.ceil(measure.textlength(t)) for row in labels for t in row)


def _grid_geometry(n: int, w: int, h: int, views: list[str], scale: int, label_w: int):
    """(scale, cell width, row heights, width, height) of a strip of `n` frames of w x h,
    or a refusal when it cannot fit MAX_PREVIEW_EDGE even at 1x."""
    scaled = [v for v in views if v != "actual"]
    if scaled:
        scale = min(scale,
                    max(1, (MAX_PREVIEW_EDGE - _SHEET_GAP * (n + 1)) // (n * w)),
                    max(1, (MAX_PREVIEW_EDGE - _SHEET_GAP * (len(views) + 1)
                            - _LABEL_H * len(views) - h * (len(views) - len(scaled)))
                        // (len(scaled) * h)))
    cell_w = max(w * (scale if scaled else 1), label_w)
    row_h = {v: _LABEL_H + h * (1 if v == "actual" else scale) for v in views}
    width = _SHEET_GAP * (n + 1) + cell_w * n
    height = _SHEET_GAP * (len(views) + 1) + sum(row_h.values())
    if max(width, height) > MAX_PREVIEW_EDGE:
        raise ValidationFailed(
            f"{n} frames of {w}x{h} side by side come to {width}x{height} even at 1x, past "
            f"the {MAX_PREVIEW_EDGE} px a preview may be. Ask for fewer frames or views.")
    return scale, cell_w, row_h, width, height


def _grid_sheet(frames: list[int], images: list, views: list[str], scale: int) -> bytes:
    """Frames as columns and views as rows, labelled, within MAX_PREVIEW_EDGE.

    Every scaled panel shares one scale, lowered until the sheet fits; "actual" is 1x. A
    sheet that cannot fit even at 1x is refused rather than shrunk below 1x.
    """
    from PIL import Image as PILImage
    from PIL import ImageDraw

    w, h = images[0].size
    labels = _grid_labels(frames, views)
    scale, cell_w, row_h, width, height = _grid_geometry(
        len(frames), w, h, views, scale, _label_width(labels))
    columns = list(zip(frames, images, strict=True))
    sheet = PILImage.new("RGB", (width, height), (244, 244, 244))
    draw = ImageDraw.Draw(sheet)
    y = _SHEET_GAP
    for row, view in enumerate(views):
        k = 1 if view == "actual" else scale
        x = _SHEET_GAP
        for col, (_name, frame) in enumerate(columns):
            panel = _view_panel(frame, view).resize((w * k, h * k), PILImage.NEAREST)
            if view != "silhouette":
                panel = _backed(panel)
            sheet.paste(panel.convert("RGB"), (x, y + _LABEL_H))
            draw.text((x, y), labels[col][row], fill=(40, 36, 52))
            x += cell_w + _SHEET_GAP
        y += row_h[view] + _SHEET_GAP
    out = io.BytesIO()
    sheet.save(out, format="PNG")
    return out.getvalue()


def _grey(lum: float) -> int:
    """The sRGB grey whose relative luminance is `lum`, so it looks as light as the colour."""
    encoded = 12.92 * lum if lum <= 0.0031308 else 1.055 * lum ** (1 / 2.4) - 0.055
    return max(0, min(255, round(encoded * 255)))


def _view_panel(frame, view: str):
    """One view of an RGBA frame at 1x, before scaling and backdrop."""
    from PIL import Image as PILImage

    if view in ("color", "actual"):
        return frame
    fill = (0, 0, 0, 0) if view == "value" else (255, 255, 255, 255)
    out = PILImage.new("RGBA", frame.size, fill)
    src, dst = frame.load(), out.load()
    # quality.luminance, not HLS lightness, which calls pure yellow and pure blue equally
    # light; cached per colour because a frame repeats a handful of them.
    greys: dict[tuple[int, int, int], int] = {}
    for y in range(frame.height):
        for x in range(frame.width):
            r, g, b, a = src[x, y]
            if not a:
                continue
            if view == "silhouette":
                dst[x, y] = (0, 0, 0, 255)
                continue
            grey = greys.get((r, g, b))
            if grey is None:
                grey = greys[(r, g, b)] = _grey(quality.luminance((r, g, b, a)))
            dst[x, y] = (grey, grey, grey, a)
    return out


def _views_sheet(png: bytes, views: list[str], scale: int) -> bytes:
    """The frame in `views`, side by side and labelled, within MAX_PREVIEW_EDGE.

    The scaled panels share one scale, lowered until the sheet fits; "actual" is always
    1x. A sheet that cannot fit even at 1x is refused rather than shrunk, because a pixel
    art preview below 1x no longer shows the pixels.
    """
    from PIL import Image as PILImage
    from PIL import ImageDraw

    with PILImage.open(io.BytesIO(png)) as rendered:
        frame = rendered.convert("RGBA")
    w, h = frame.size
    labels = {v: "actual (1x)" if v == "actual" else v for v in views}
    # A column is as wide as its label where the panel is narrower: a 1x panel of a
    # 32 px sprite is narrower than "actual (1x)", and the label ran off the sheet.
    measure = ImageDraw.Draw(PILImage.new("RGB", (1, 1)))
    label_w = {v: math.ceil(measure.textlength(labels[v])) for v in views}
    scaled = [v for v in views if v != "actual"]
    fixed = _SHEET_GAP * (len(views) + 1)
    if "actual" in views:
        fixed += max(w, label_w["actual"])
    if scaled:
        scale = min(scale,
                    max(1, (MAX_PREVIEW_EDGE - fixed) // (len(scaled) * w)),
                    max(1, (MAX_PREVIEW_EDGE - _LABEL_H - 2 * _SHEET_GAP) // h))
    column = {v: max(w * (1 if v == "actual" else scale), label_w[v]) for v in views}
    width = _SHEET_GAP * (len(views) + 1) + sum(column.values())
    height = _LABEL_H + 2 * _SHEET_GAP + h * (scale if scaled else 1)
    if max(width, height) > MAX_PREVIEW_EDGE:
        raise ValidationFailed(
            f"{len(views)} views of a {w}x{h} frame side by side come to {width}x{height} "
            f"even at 1x, past the {MAX_PREVIEW_EDGE} px a preview may be. Ask for fewer "
            "views.")

    sheet = PILImage.new("RGB", (width, height), (244, 244, 244))
    draw = ImageDraw.Draw(sheet)
    x = _SHEET_GAP
    for view in views:
        k = 1 if view == "actual" else scale
        panel = _view_panel(frame, view).resize((w * k, h * k), PILImage.NEAREST)
        if view != "silhouette":
            # A checkerboard behind anything with transparency, as an editor shows it, so
            # an empty pixel cannot pass for a light grey one.
            backdrop = PILImage.new("RGBA", panel.size, _CHECKER[0])
            cells = backdrop.load()
            for py in range(panel.height):
                for px in range(panel.width):
                    if (px // _CHECKER_CELL + py // _CHECKER_CELL) % 2:
                        cells[px, py] = _CHECKER[1]
            backdrop.alpha_composite(panel)
            panel = backdrop
        sheet.paste(panel.convert("RGB"), (x, _SHEET_GAP + _LABEL_H))
        draw.text((x, _SHEET_GAP // 2), labels[view], fill=(40, 36, 52))
        x += column[view] + _SHEET_GAP
    out = io.BytesIO()
    sheet.save(out, format="PNG")
    return out.getvalue()


@mcp.tool()
def get_pixels(
    filename: str,
    x: int = 0,
    y: int = 0,
    width: int | None = None,
    height: int | None = None,
    frame: int = 1,
    layer: str | None = None,
    format: str = "rows",
    legend: dict[str, str] | None = None,
) -> dict:
    """Read the pixel colours of a region.

    Args:
        layer: Read this layer alone instead of the composite. This matters more than
            it sounds: drawing tools write to ONE layer, so the composite is not the
            surface your next edit will act on. A fill whose boundary is drawn on a
            different layer will flood the whole canvas while the composite looks as
            though it should have stopped.
        format: "rows" (default) gives rows of "#RRGGBBAA" strings. "map" gives a
            `legend` of symbol to colour plus one string per row, which is around a
            tenth the size: a 16x16 icon of three colours costs roughly 3,400
            characters as rows and 350 as a map, and defects like a one-pixel offset
            are visible in it at a glance. More than 62 colours cannot be mapped, so
            the result comes back as rows, with a `note` saying so.
        legend: With format "map", the symbols to keep, as symbol to "#RRGGBB" or
            "#RRGGBBAA": pass the legend an earlier read returned and each colour in it
            keeps its symbol, so two reads can be compared character for character.
            Colours not in it get unused symbols. The result's legend is this one plus
            those.

    The region is capped at 64x64 (4096 pixels) per call to keep responses small, so
    read in tiles for bigger areas.
    """
    if format not in ("rows", "map"):
        raise ValidationFailed('format must be "rows" or "map".')
    if legend is not None and format != "map":
        raise ValidationFailed('legend is used only with format="map".')
    kept = _given_legend(legend) if legend is not None else {}
    # Bounded here as well as in the body, and the two are not redundant. Measured at
    # v0.10.0 with `assemble_script` intercepted: every over-cap region reached Lua, so a
    # request that cannot succeed paid a process launch and came back as an untyped Lua
    # error instead of the typed refusal every other over-cap argument produces. The body
    # keeps its own check because it bounds the *derived* extent (`ARG.width or
    # (spr.width - x0)`), which needs the sprite open; this bounds what the caller stated.
    #
    # The product goes first, ahead of the shared region check, because 4,096 is the
    # tighter of the two whenever both axes are given, so this is the message that tells
    # the caller what to ask for next.
    if width is not None and height is not None:
        try:
            w_asked, h_asked = int(width), int(height)
        except (TypeError, ValueError):
            raise ValidationFailed(
                f"region size must be whole numbers of pixels, got {width!r}x{height!r}."
            ) from None
        if w_asked * h_asked > MAX_READ_REGION_PIXELS:
            raise ValidationFailed(
                f"region size {w_asked}x{h_asked} exceeds the "
                f"{MAX_READ_REGION_PIXELS}-pixel ceiling on one read "
                f"({w_asked * h_asked} px). Max {MAX_READ_REGION_PIXELS} (e.g. 64x64) "
                "per call, because the cost is the serialized payload; read in tiles."
            )
    # Then the region family's own check, for what the product cannot see: an origin
    # further from the canvas than any canvas is wide (which becomes the extent when
    # width/height are unset), and the case where only one axis was given.
    check_region_size(
        width, height, x=x, y=y, field="region",
        remedy=f"Read a smaller region: up to {MAX_READ_REGION_PIXELS} pixels "
               "(e.g. 64x64) per call, in tiles.",
    )
    src = resolve_path(filename)
    args = {
        "src": lua_path(src),
        "x": int(x),
        "y": int(y),
        "width": width,
        "height": height,
        "frame": int(frame),
        "layer": layer,
    }
    body = FRAME_GUARD_LUA + """
    local spr = open_sprite(ARG.src)
    local framenum = require_frame(spr, ARG.frame, "frame")
    local x0 = ARG.x
    local y0 = ARG.y
    local w = ARG.width or (spr.width - x0)
    local h = ARG.height or (spr.height - y0)
    -- The backstop, not the only bound: the pre-flight in Python refuses a stated extent
    -- before Aseprite is launched. This one stays because it measures the DERIVED extent,
    -- so a width left unset with a far-away origin is refused by this route and by no
    -- other. MAX_READ_REGION comes from core.limits through the prelude, so the number
    -- has one definition; "64x64" is the request shape it is sized for, and is the part
    -- of the message that tells the caller what to ask for next.
    if w * h > MAX_READ_REGION then
      error("Region too large (" .. (w * h) .. " px). Max " .. MAX_READ_REGION ..
            " (e.g. 64x64) per call.")
    end
    -- The prelude's decode, not a local copy of it. Two copies of this function used to
    -- live here and both went straight to the palette, missing the transparentColor
    -- check that px_to_rgba does first: on an indexed sprite whose transparent index
    -- points at an opaque palette entry, every transparent pixel read back as that
    -- colour and the whole canvas counted as drawn.
    local img
    if ARG.layer ~= nil then
      -- One layer, not the composite: the surface the drawing tools write to, so what the
      -- caller reads back is what its next edit will modify.
      img = readable_layer(spr, find_layer(spr, ARG.layer), framenum)
    else
      img = readable_composite(spr, framenum)
    end
    -- Decoded in the image's own mode, which for an indexed sprite with a Background is
    -- Aseprite's RGB render: its transparent index is a colour there, and reading it as
    -- "no pixel" returned a whole background as #00000000.
    local mode = img.colorMode
    local function px_hex(px)
      local r, g, b, a = px_to_rgba(spr, px, mode)
      return string.format("#%02x%02x%02x%02x", r, g, b, a)
    end
    local rows = {}
    for yy = 0, h - 1 do
      local row = {}
      for xx = 0, w - 1 do
        local sx, sy = x0 + xx, y0 + yy
        if sx >= 0 and sy >= 0 and sx < img.width and sy < img.height then
          row[xx + 1] = px_hex(img:getPixel(sx, sy))
        else
          row[xx + 1] = "#00000000"
        end
      end
      rows[yy + 1] = row
    end
    RESULT = { x = x0, y = y0, width = w, height = h, frame = framenum, pixels = rows }
    if ARG.layer ~= nil then RESULT.layer = ARG.layer end
    """
    result = run_lua(body, args)
    if format == "map":
        result = _as_map(result, kept)
    return result


# Transparent reads as a dot because it is the absence of a pixel, and a dot is the
# conventional way to draw that. The rest are assigned in first-seen order so the same
# sprite always produces the same legend. First-seen order alone gives the same colour a
# different symbol in two reads of different regions, which is what `legend` is for.
_MAP_SYMBOLS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_HEX_COLOUR = re.compile(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?")


def _given_legend(legend: object) -> dict[str, str]:
    """A caller's legend as colour to symbol, in the lowercase #rrggbbaa a read returns.

    Refused rather than repaired: two symbols for one colour, or a symbol for nothing at
    all, would make the map ambiguous in exactly the way it exists to prevent.
    """
    if not isinstance(legend, dict):
        raise ValidationFailed("legend must be an object of symbol to colour.")
    kept: dict[str, str] = {}
    for symbol, colour in legend.items():
        if symbol == "." and colour == "transparent":
            continue  # what every map's legend carries; transparent is always "."
        if not isinstance(symbol, str) or len(symbol) != 1 or symbol not in _MAP_SYMBOLS:
            raise ValidationFailed(
                f"legend symbol {symbol!r} is not one of the map's symbols: a single "
                "letter or digit (\".\" is transparent and is not set)."
            )
        if not isinstance(colour, str) or not _HEX_COLOUR.fullmatch(colour):
            raise ValidationFailed(
                f"legend colour for {symbol!r} is {colour!r}; give \"#RRGGBB\" or \"#RRGGBBAA\"."
            )
        colour = colour.lower() + ("ff" if len(colour) == 7 else "")
        if colour.endswith("00"):
            raise ValidationFailed(
                f"legend colour for {symbol!r} is transparent, which a map always shows as \".\"."
            )
        if colour in kept:
            raise ValidationFailed(
                f"legend gives {colour} two symbols, {kept[colour]!r} and {symbol!r}."
            )
        kept[colour] = symbol
    return kept


def _as_map(result: dict, kept: dict[str, str] | None = None) -> dict:
    """Rewrite a rows result as a legend plus one string per row.

    Rows of hex strings are an honest but unreadable shape: a 16x16 of three colours is
    about 3,400 characters, nearly all of it repeated. The same data as a map is about
    350, and a human or a model can see the picture in it, which is the point of
    reading pixels back at all.
    """
    rows = result.get("pixels") or []
    legend: dict[str, str] = dict(kept or {})
    # Without a given legend this is _MAP_SYMBOLS in order, so the output is what it was.
    free = iter([s for s in _MAP_SYMBOLS if s not in set(legend.values())])
    mapped: list[str] = []
    for row in rows:
        chars = []
        for px in row:
            if px.lower().endswith("00"):
                chars.append(".")
                continue
            symbol = legend.get(px)
            if symbol is None:
                symbol = next(free, None)
                if symbol is None:
                    # More distinct colours than symbols. Fall back rather than lie:
                    # a truncated legend would silently merge different colours.
                    return result | {"note": (
                        "Returned as rows, not a map: the region and the legend hold "
                        f"more distinct colours than the {len(_MAP_SYMBOLS)} symbols a map "
                        "has. Read a smaller region, or one with fewer colours."
                    )}
                legend[px] = symbol
            chars.append(symbol)
        mapped.append("".join(chars))

    out = {k: v for k, v in result.items() if k != "pixels"}
    out["legend"] = {v: k for k, v in legend.items()} | {".": "transparent"}
    out["rows"] = mapped
    return out


def _within(root: str, path: str | Path) -> bool:
    """True if `path`, with every link resolved, is `root` or lives under it.

    `root` must already be `normcase(realpath(...))`-normalised.
    """
    real = os.path.normcase(os.path.realpath(path))
    prefix = root if root.endswith(os.sep) else root + os.sep
    return real == root or real.startswith(prefix)


@mcp.tool()
def list_sprites() -> dict:
    """List sprite/image files in the workspace directory."""
    ws = config.workspace()
    root = os.path.normcase(os.path.realpath(ws))
    exts = {".aseprite", ".ase", ".png", ".gif", ".bmp", ".jpg", ".jpeg", ".tga"}
    files = []
    # An NTFS junction is not a symlink as far as Python is concerned (`is_symlink()` is
    # False for one), so `rglob` walked straight through a junction in the workspace and
    # reported names and byte sizes from outside it. Every directory is re-checked with
    # `realpath` before descending, which stops the disclosure and also stops a junction
    # aimed at C:\ from walking the whole drive; every file is re-checked too, because a
    # file symlink pointing outside is followed by `is_file()` and `stat()`.
    #
    # A folder the studio keeps for itself (its conversations, undo history) is not the
    # user's work and no tool may reach it, so it is not listed either, nor anything a
    # link elsewhere in the workspace leads to inside it.
    reserved = config.reserved_roots()

    def hidden(path: str | Path) -> bool:
        return any(_within(r, path) for r in reserved)

    for dirpath, dirnames, filenames in os.walk(ws):
        dirnames[:] = [d for d in dirnames if _within(root, os.path.join(dirpath, d))
                       and not hidden(os.path.join(dirpath, d))]
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() not in exts or not p.is_file():
                continue
            if not _within(root, p) or hidden(p):
                continue
            files.append({
                "name": str(p.relative_to(ws)).replace("\\", "/"),
                "bytes": p.stat().st_size,
            })
    files.sort(key=lambda entry: entry["name"])
    return {"workspace": str(ws), "count": len(files), "files": files}


# The whole frame, run-length encoded against a colour table. `get_pixels` caps a read at
# 4096 pixels because its rows go back to the caller and a model should not be handed a
# megabyte of hex; here the pixels never leave the process, only the measurements do, so
# the cap that applies is the one on how long the measuring takes.
# The pixels of one image as run-length rows of palette indices. The palette is passed in
# so several frames read in one launch intern their colours into one shared list, which is
# what lets a whole animation be read for the price of a single Aseprite start.
_RLE_ROWS_LUA = """
local function rle_rows(spr, img, palette, seen)
  -- In the image's own mode: Aseprite's RGB render for an indexed sprite with a
  -- Background, whose transparent index would otherwise measure as empty canvas.
  local mode = img.colorMode
  local rows = {}
  for yy = 0, spr.height - 1 do
    local row, n, run, length = {}, 0, nil, 0
    for xx = 0, spr.width - 1 do
      local r, g, b, a = px_to_rgba(spr, img:getPixel(xx, yy), mode)
      local hex = string.format("#%02x%02x%02x%02x", r, g, b, a)
      local index = seen[hex]
      if index == nil then
        palette[#palette + 1] = hex
        index = #palette
        seen[hex] = index
      end
      if index == run then
        length = length + 1
      else
        if run ~= nil then
          n = n + 1; row[n] = run
          n = n + 1; row[n] = length
        end
        run, length = index, 1
      end
    end
    n = n + 1; row[n] = run
    n = n + 1; row[n] = length
    rows[yy + 1] = row
  end
  return rows
end
"""

_ASSESS_LUA = FRAME_GUARD_LUA + _RLE_ROWS_LUA + """
local spr = open_sprite(ARG.src)
local framenum = require_frame(spr, ARG.frame, "frame")
if spr.width * spr.height > ARG.max_pixels then
  error("This frame is " .. spr.width .. "x" .. spr.height .. " (" ..
        (spr.width * spr.height) .. " px); assess_sprite measures at most " ..
        ARG.max_pixels .. ". Assess a smaller sprite, or crop a copy of this one.", 0)
end

local img
if ARG.layer ~= nil then
  img = readable_layer(spr, find_layer(spr, ARG.layer), framenum)
else
  img = readable_composite(spr, framenum)
end
local palette = {}
local rows = rle_rows(spr, img, palette, {})

RESULT = {
  width = spr.width, height = spr.height, frame = framenum,
  palette = palette, rows = rows,
}
"""


def _expand(measured: dict) -> quality.Grid:
    """Turn the run-length rows back into the grid the metrics read.

    The colour strings are shared rather than copied, so a 512x512 frame of twelve
    colours costs twelve strings and a list of references to them.
    """
    palette = measured["palette"]
    grid: quality.Grid = []
    for row in measured["rows"]:
        line: list[str] = []
        for i in range(0, len(row), 2):
            line.extend([palette[row[i] - 1]] * row[i + 1])
        grid.append(line)
    return grid


@mcp.tool()
def assess_sprite(
    filename: str,
    frame: int = 1,
    layer: str | None = None,
    ramp: list[str] | None = None,
    check_tiling: bool = False,
    standing: bool = False,
    check_cvd: bool = False,
    subject: str = "character",
) -> dict:
    """Measure the drawing itself and say what is worth fixing.

    Reports the colours in use and roughly how many ramps they form; pixels with no
    neighbour of their own colour above, below or beside them (noise; a diagonal dither
    counts too, and `remove_stray_pixels` leaves it alone); jagged corners on diagonals
    (which `normalize_edge_runs` may decline, as it does a sawtooth of one-pixel runs);
    the drawn bounding box, how much of the canvas it fills, whether it is centred, and
    how far the silhouette is from its own mirror. And five readings of *form*:

    * `row_structure`: drawn rows with background between two parts of the silhouette,
      rows that are one run across most of the width, and the widest run.
    * `edge_contact`: drawn pixels on the canvas border, where a silhouette is cut off.
    * `tone_shares`: the most-used colour and its share; one tone over a large share is
      a fill, not a form.
    * `separator`: the share of the darkest colour and how dark it is (the keyline).
    * `ramp_chroma`, with a `ramp`: its hue span, its saturation floor and how many steps
      are too grey for hue to show. The floor is HLS saturation, the scale
      `generate_ramp`'s `chroma` takes (#ff8080 reads 1.00, not HSV's 0.50).

    Silhouette and form readings are withheld for art that fills its canvas and for art
    of fewer than three colours.

    Each reading worth acting on comes with a line saying why. Every line is in
    `readings` and in exactly one of `defects` or `observations`, in the same order. A
    *defect* (an absent keyline on a figure of several masses, a pixel off a declared
    ramp) is what `export_game_asset_bundle` refuses on; everything else is an
    *observation*, worth a look and not a verdict. Neither says the art is good.

    Args:
        ramp: The ramp the art should be on; adds the fraction of drawn pixels exactly
            on it (omitted without a ramp). On an **indexed** sprite it also says how
            much of the ramp the palette can hold: a step that collapsed onto its
            neighbour still scores as on the ramp.
        check_tiling: For a tile, how much worse the wrapping edge looks than the
            interior, per axis. Near 1.0 wraps; well above 1.0 has a seam.
        layer: Measure one layer instead of the flattened frame.
        standing: The subject is a figure standing on its feet: adds the signed margin
            between its mass centroid and its support base.
        check_cvd: Also measure through red-green and blue-yellow colour vision
            deficiency and report colours that collapse into one. Off by default: it
            costs about half again as much.
        subject: "character" (the default), "prop", "icon" or "tile". "prop" drops the
            limb and keyline readings, which would read a vase's waist as separate masses;
            "icon" is judged the same way. "tile" also drops the readings about filling,
            centring and touching the canvas, and turns on `check_tiling`. Anything else
            is refused.

    One Aseprite launch; returns measurements only, no pixels, so it is cheap after
    every pass.
    """
    quality.check_subject(subject)
    # A tile is judged on whether it wraps, which is the question the canvas-placement
    # readings it is spared were standing in for.
    check_tiling = check_tiling or subject == "tile"
    if ramp:
        # The cap its seven siblings apply, and the only route to a palette that was
        # missing it. The cost here is linear in the ramp rather than quadratic
        # (`quality.palette_conformance` builds a set once and then does O(pixels)
        # membership tests, and the prelude's `ramp_palette_state` is O(ramp x palette)
        # with the palette capped at 256), so this is consistency and not a weakness: a
        # cap that holds for seven of eight call sites is a cap nobody can rely on.
        check_list_length("ramp", ramp, MAX_COLOR_LIST_LENGTH)
        ramp = ramp_as_hex(ramp)
    src = resolve_path(filename)
    measured = run_lua(_ASSESS_LUA, {
        "src": lua_path(src), "frame": int(frame), "layer": layer,
        "max_pixels": MAX_ASSESS_PIXELS,
        # Passed through so the harness can report what the ramp becomes on an indexed
        # palette. Conformance against a ramp the palette cannot hold is not a
        # meaningful number, and it is the misleading direction: a pixel that snapped to
        # a neighbouring ramp step is still on the ramp, so conformance reads 1.0 for
        # shading that banded. The Lua does nothing else with it.
        "ramp": [parse_color(c) for c in ramp] if ramp else None,
    })
    grid = _expand(measured)
    metrics = quality.score(grid, ramp)
    # The form and colour measures, which live in `core.figure` and `core.ramplint`
    # because they are judgement over a grid and nothing else.
    #
    # What is unconditional here and what is a flag was decided by timing them, at the
    # size cap and at a real size, rather than by taste.
    #
    # At 1024x1024, MAX_ASSESS_PIXELS, `quality.score` above already costs about 39
    # seconds. The figure measures add roughly 4 and the notan about 4, a tenth each of a
    # cost already being paid, while the colour-vision recheck adds 18 and so nearly half
    # again: that one is the flag. On the 64x64 golem the same list reads 119ms for
    # `quality.score`, 21ms for the figure measures, 13ms for the notan and 48ms for the
    # recheck, so the unconditional additions are a worse *proportion* at a small size
    # and irrelevant in absolute terms, because the `run_lua` above launches Aseprite and
    # that subprocess dominates both. The flag is therefore chosen for the cap, where the
    # cost is real, and nothing here is withheld to save tens of milliseconds.
    mask = figure.mask_from_grid(grid)
    line = figure.centerline(mask)
    topo = figure.topology(mask)
    metrics["form"] = {
        # A deliberate lean drifts smoothly and a misplaced part jumps, so this is the
        # second difference of the row midpoints and not their spread.
        "centerline_peak": round(line.peak, 2),
        "centerline_normalized": round(line.normalized, 3),
        "centerline_rows_measured": line.rows_measured,
        "components": len(topo.components),
        "holes": len(topo.holes),
        "thin_parts": len(figure.thin_parts(mask)),
    }
    metrics["notan"] = ramplint.notan(grid)
    # How the drawing was made, as opposed to what it depicts. Cheap (one pass for the
    # regions, one for the edges) and reported without judgement: every threshold
    # proposed for these failed the ranking gate on the corpus, which `core.craft`
    # records rather than hides.
    metrics["craft"] = craft.score(grid)
    if standing:
        # Only when the caller says the subject stands. `base_of_support` is about
        # whether the mass sits over the feet, and that question has no answer for an
        # item, a tile or a scene, so the module takes the claim as an argument rather
        # than guessing it from the pixels.
        support = figure.base_of_support(mask, standing=True)
        if support is not None:
            metrics["form"]["support"] = {
                "centroid_x": round(support.centroid_x, 2),
                "base": list(support.base) if support.base else None,
                "margin": round(support.margin, 2) if support.margin is not None else None,
                "contact_runs": support.contact_runs,
            }
    if ramp:
        # The ramp itself, as opposed to how well the pixels sit on it. Conformance
        # cannot fault a declared ramp that is not monotone in lightness or that steps
        # unevenly, because every pixel is on it: the ramp is the thing at fault.
        metrics["ramp_lints"] = ramplint.ramp_lints(ramp)
    if check_cvd:
        metrics["cvd"] = ramplint.cvd_recheck(grid)
    if check_tiling:
        horizontal, vertical = quality.tile_seam_ratio(grid)
        metrics["tile_seam"] = {"horizontal": round(horizontal, 3),
                                "vertical": round(vertical, 3)}

    found = quality.tiered_readings(metrics, width=measured["width"],
                                    height=measured["height"], subject=subject)
    # Everything appended below is an observation: none of it has been scored against a
    # corpus, and the bundle gate refuses only on what has.
    notes: list[str] = []
    # Before the tiling note, because it changes how palette_conformance above should be
    # read: on an indexed sprite whose palette does not hold the declared ramp, the
    # conformance number is measuring the palette rather than the shading.
    notes.extend(indexed.ramp_readings(measured.get("ramp_on_palette") or {}))
    # Qualified rather than imported bare, because `indexed` has a function of the same
    # name immediately above and the two answer different questions: that one is about
    # what an indexed palette can hold, this one about whether the ramp is well formed.
    if "ramp_lints" in metrics:
        notes.extend(ramplint.ramp_readings(metrics["ramp_lints"]))
    if "cvd" in metrics:
        notes.extend(ramplint.cvd_readings(metrics["cvd"]))
    if check_tiling and "tile_seam" in metrics:
        seam = metrics["tile_seam"]
        for axis in ("horizontal", "vertical"):
            if seam[axis] > 1.5:
                notes.append(
                    f"The {axis} wrap is {seam[axis]:.1f}x as different as the interior, "
                    "so this tile shows a seam on that axis."
                )
    found.extend((quality.OBSERVATION, note) for note in notes)
    return {
        "ok": True,
        "frame": measured["frame"],
        "layer": layer,
        "width": measured["width"],
        "height": measured["height"],
        "metrics": metrics,
        **quality.by_tier(found),
    }


def ramp_as_hex(ramp: list[str]) -> list[str]:
    """A declared ramp as hex, whatever notation each colour was given in.

    The metrics compare against hex and parse nothing else, so a ramp named the way every
    drawing tool accepts colours (`"red"`, `"10,20,30"`, `"#abc"`) crashed the assessment
    after its launch, or for three-digit hex was silently misread. Opaque colours come
    back as `#rrggbb`, the form a caller usually wrote, and translucent ones keep alpha.
    """
    out = []
    for colour in ramp:
        parsed = parse_color(colour)
        if "index" in parsed:
            raise ValidationFailed(
                f"ramp colour {colour!r} is a palette index; a ramp is measured against "
                "the colours drawn, so give each step as a colour.")
        hex_colour = "#{r:02x}{g:02x}{b:02x}".format(**parsed)
        out.append(hex_colour if parsed["a"] == 255 else f"{hex_colour}{parsed['a']:02x}")
    return out


_ASSESS_FRAMES_LUA = FRAME_GUARD_LUA + _RLE_ROWS_LUA + """
local spr = open_sprite(ARG.src)
local palette, seen, frames = {}, {}, {}
for i, number in ipairs(ARG.frames) do
  local framenum = require_frame(spr, number, "frame")
  frames[i] = { frame = framenum,
                rows = rle_rows(spr, readable_composite(spr, framenum), palette, seen) }
end
RESULT = { width = spr.width, height = spr.height, palette = palette, frames = frames }
"""


def _spread(count: int, budget: int) -> list[int]:
    """`budget` frame numbers out of `count`, evenly spaced and keeping the first and last."""
    if budget >= count:
        return list(range(1, count + 1))
    if budget == 1:
        return [1]
    step = (count - 1) / (budget - 1)
    return sorted({1 + round(i * step) for i in range(budget)})


def assess_frames(filename: str, *, frame_count: int, width: int, height: int,
                  ramp: list[str] | None = None, subject: str = "character") -> dict:
    """Judge the frames of a sprite the way `assess_sprite` judges one, in one launch.

    For a finishing step, which has to look at the whole animation and cannot afford a
    launch per frame. Every frame is read in a single Aseprite run, identical frames are
    scored once, and the readings come back grouped by `quality.frame_findings`: the
    `defects` tier, which earned the right to call art wrong against a scored corpus,
    apart from the `observations`, which are worth a look and not a verdict.

    Bounded by `MAX_ASSESS_PIXELS` in total, the same cost one `assess_sprite` call may
    run to. Past it, an evenly spaced sample including the first and last frame is judged
    and `frames_assessed` says which; a single frame past it is not judged at all, and
    `skipped` says why rather than the gate passing in silence.

    With a `ramp` on an indexed sprite, `ramp_on_palette` carries the harness's
    measurement of what the ramp became on the palette, for `indexed.ramp_readings`.
    `subject` is `assess_sprite`'s, refused before anything is launched.
    """
    quality.check_subject(subject)
    if ramp:
        check_list_length("ramp", ramp, MAX_COLOR_LIST_LENGTH)
        ramp = ramp_as_hex(ramp)
    result: dict = {"frames_total": frame_count, "frames_assessed": [],
                    "defects": [], "observations": []}
    budget = MAX_ASSESS_PIXELS // max(1, width * height)
    if budget == 0:
        result["skipped"] = (
            f"each frame is {width}x{height}, past the {MAX_ASSESS_PIXELS:,} pixels an "
            "assessment measures, so no frame was judged")
        return result
    measured = run_lua(_ASSESS_FRAMES_LUA, {
        "src": lua_path(resolve_path(filename)),
        "frames": _spread(frame_count, budget),
        # Passed through only so the harness measures what the ramp becomes on an
        # indexed palette, as it does for assess_sprite; the Lua does nothing else with it.
        "ramp": [parse_color(c) for c in ramp] if ramp else None,
    })
    if measured.get("ramp_on_palette"):
        result["ramp_on_palette"] = measured["ramp_on_palette"]
    palette = measured["palette"]
    scored: dict[tuple, dict] = {}
    per_frame: list[tuple[int, dict]] = []
    for entry in measured["frames"]:
        key = tuple(tuple(row) for row in entry["rows"])
        if key not in scored:
            scored[key] = quality.score(_expand({"palette": palette, "rows": entry["rows"]}),
                                        ramp)
        per_frame.append((entry["frame"], scored[key]))
    result["frames_assessed"] = [number for number, _ in per_frame]
    result.update(quality.frame_findings(per_frame, width=measured["width"],
                                         height=measured["height"], subject=subject))
    return result


# How a diff finds its differences, and why it is not one pass over both images.
#
# The expensive part of reading a frame is the per-pixel work in Lua: a getPixel, a
# px_to_rgba and a string.format at the size cap take seconds. Almost none of it is
# needed, because almost no pixel changes. So the scan narrows three times:
#
#   1. `Image:isEqual` over the whole frame. It is native, and it settles the common
#      "did anything happen at all" case outright.
#   2. One row of `Image.bytes` against the same row of the other buffer, as a single
#      string comparison per row. That reduces the pixels worth looking at to the rows
#      that actually hold a difference.
#   3. px_to_rgba on the pixels of those rows, which is where a pixel is classified and
#      the only place a colour mode is interpreted.
#
# Step 3 is the authority on what counts as changed; steps 1 and 2 may only ever skip
# work. That ordering is the point: isEqual treats two fully transparent pixels as equal
# whatever bytes sit under them and a byte comparison does not, so a tool that trusted
# the bytes would report "identical" and "47 pixels differ" in the same breath.
_DIFF_LUA = FRAME_GUARD_LUA + """
-- app.open rather than the prelude's open_sprite, deliberately. open_sprite loads a
-- .msk sidecar into the shared _sel global, so opening a second sprite here would leave
-- one sprite's selection in place for a tool that writes no pixels at all, and the
-- harness would go on to report selection_applied on a read-only result. A diff is also
-- a question about the whole frame: scoping it to whatever happened to be selected
-- would quietly answer a different one.
local function load_sprite(path, what)
  local spr = app.open(path)
  if spr == nil then error("Could not open the " .. what .. ": " .. tostring(path), 0) end
  if spr.width * spr.height > ARG.max_pixels then
    error("The " .. what .. " is " .. spr.width .. "x" .. spr.height .. " (" ..
          (spr.width * spr.height) .. " px); diff_sprites compares at most " ..
          ARG.max_pixels .. " pixels per frame.", 0)
  end
  return spr
end

local function box_text(box)
  if box == nil then return "empty" end
  return box.width .. "x" .. box.height .. " at " .. box.x .. "," .. box.y
end

local function frame_image(spr, framenum, layer_ref)
  if layer_ref ~= nil then
    -- One layer, the same surface the drawing tools write to. The composite is not it:
    -- an edit that landed on the wrong layer is invisible in the composite of a sprite
    -- whose other layer happens to cover it.
    return readable_layer(spr, find_layer(spr, layer_ref), framenum)
  end
  return readable_composite(spr, framenum)
end

local a = load_sprite(ARG.a, "sprite")
-- Opening the same path twice gives two independent documents, which is what lets a
-- frame-to-frame diff inside one sprite be this same code rather than a second tool.
local b = load_sprite(ARG.b, "sprite to compare against")
local fa = require_frame(a, ARG.frame_a, "frame")
local fb = require_frame(b, ARG.frame_b, "other_frame")

local ia = frame_image(a, fa, ARG.layer_a)
local ib = frame_image(b, fb, ARG.layer_b)

-- One measurement per side for both numbers this result reports about it. They used to
-- come from two: the count from the prelude's byte scan and the box from
-- `Image:shrinkBounds`, which honours an indexed sprite's transparent index but not a
-- palette entry whose own alpha is 0. On an 8x8 indexed sprite with one pixel held in
-- such an entry that reported `drawn_pixels: 4` beside a 5x5 `content` box whose corner
-- nothing in the sprite could draw (#172). Measuring once removes the chance of the two
-- disagreeing rather than correcting one of them.
local a_drawn, a_box = visible_extent(a, ia)
local b_drawn, b_box = visible_extent(b, ib)

if a.width ~= b.width or a.height ~= b.height then
  error("These frames cannot be compared pixel for pixel: " .. ARG.a_name .. " is " ..
        a.width .. "x" .. a.height .. " and " .. ARG.b_name .. " is " .. b.width .. "x" ..
        b.height .. ". The art inside them is " .. box_text(a_box) .. " and " ..
        box_text(b_box) .. ", so if the canvases differ only in padding, " ..
        "trim_sprite or resize_canvas on a copy will line them up.", 0)
end

-- Which rows are worth looking at.
local rows = {}
-- The images' modes rather than the sprites': an indexed sprite with a Background is read
-- as Aseprite's RGB render, so two indexed sprites can arrive in different modes.
if not (ia.colorMode == ib.colorMode and ia:isEqual(ib)) then
  local sa, sb = ia.bytes, ib.bytes
  local per = a.width * a.height
  local narrowed = false
  if ia.colorMode == ib.colorMode and #sa == #sb and per > 0 and #sa % per == 0 then
    local stride = math.floor(#sa / per) * a.width
    for y = 0, a.height - 1 do
      local off = y * stride
      if string.sub(sa, off + 1, off + stride) ~= string.sub(sb, off + 1, off + stride) then
        rows[#rows + 1] = y
      end
    end
    narrowed = true
  end
  if not narrowed then
    -- Different colour modes, or a buffer that is not the shape assumed above. Every
    -- row, and px_to_rgba decides, because it is the one thing that reads both modes.
    for y = 0, a.height - 1 do rows[#rows + 1] = y end
  end
end

local changed, added, removed, interior, coverage = 0, 0, 0, 0, 0
local minx, miny, maxx, maxy = nil, nil, nil, nil
local was, now = {}, {}

for _, y in ipairs(rows) do
  for x = 0, a.width - 1 do
    local r1, g1, b1, a1 = px_to_rgba(a, ia:getPixel(x, y), ia.colorMode)
    local r2, g2, b2, a2 = px_to_rgba(b, ib:getPixel(x, y), ib.colorMode)
    local same
    if a1 == 0 and a2 == 0 then
      -- Both absent. Whatever colour an invisible pixel carries underneath is not art,
      -- and counting it would mean a diff that disagrees with every preview of the two
      -- frames it just compared.
      same = true
    else
      same = (a1 == a2 and r1 == r2 and g1 == g2 and b1 == b2)
    end
    if not same then
      changed = changed + 1
      if a1 == 0 then
        added = added + 1
      elseif a2 == 0 then
        removed = removed + 1
      elseif r1 == r2 and g1 == g2 and b1 == b2 then
        coverage = coverage + 1
      else
        interior = interior + 1
      end
      if minx == nil or x < minx then minx = x end
      if maxx == nil or x > maxx then maxx = x end
      if miny == nil or y < miny then miny = y end
      if maxy == nil or y > maxy then maxy = y end
      if a1 > 0 then
        local k = string.format("#%02x%02x%02x%02x", r1, g1, b1, a1)
        was[k] = (was[k] or 0) + 1
      end
      if a2 > 0 then
        local k = string.format("#%02x%02x%02x%02x", r2, g2, b2, a2)
        now[k] = (now[k] or 0) + 1
      end
    end
  end
end

-- pairs() has no defined order, so the colour is the tiebreak: the same two frames have
-- to produce the same list every time or nothing downstream can be tested.
local function tally(t)
  local out = {}
  for color, count in pairs(t) do out[#out + 1] = { color = color, pixels = count } end
  table.sort(out, function(p, q)
    if p.pixels ~= q.pixels then return p.pixels > q.pixels end
    return p.color < q.color
  end)
  return out
end

local box = nil
if minx ~= nil then
  box = { x = minx, y = miny, width = maxx - minx + 1, height = maxy - miny + 1 }
end

RESULT = {
  width = a.width, height = a.height,
  a = { frame = fa, color_mode = colormode_name(a.colorMode), frames = #a.frames,
        drawn_pixels = a_drawn, content = a_box },
  b = { frame = fb, color_mode = colormode_name(b.colorMode), frames = #b.frames,
        drawn_pixels = b_drawn, content = b_box },
  changed_pixels = changed,
  silhouette_added = added,
  silhouette_removed = removed,
  interior_changed = interior,
  coverage_changed = coverage,
  change_box = box,
  colors_before = tally(was),
  colors_after = tally(now),
}
"""


def _tally(colors) -> list[dict]:
    """A colour tally as a list, whatever shape Lua handed it back in.

    An empty Lua table carries no evidence of whether it was meant as a list or a map, so
    one arrives here as `{}` rather than `[]`. Coercing is cheaper than teaching the
    encoder to guess, and a diff that found nothing changed is the common case.
    """
    return colors if isinstance(colors, list) else []


@mcp.tool()
def diff_sprites(
    filename: str,
    frame: int = 1,
    layer: str | None = None,
    other: str | None = None,
    other_frame: int = 1,
    other_layer: str | None = None,
    expect: str | None = None,
) -> dict:
    """Compare two frames pixel for pixel and say what changed.

    This is the tool for the question an editing agent cannot otherwise answer: *did my
    last call do what I meant?* `assess_sprite` judges one frame on its own and
    `render_preview` returns a picture a text-only model cannot read. This reports the
    difference between two frames as counts, which is the only form in which "the shading
    pass moved the outline" is visible without eyes.

    **Nothing changed is the loudest result, not the quiet one.** An edit that silently
    went nowhere, to the wrong layer, inside a stale selection, off the canvas, looks
    exactly like an edit that was not needed. When the two frames are identical this says
    so first and names the usual causes.

    A difference is never reported as a fault, because different is not wrong. Pass
    `expect` to turn the measurement into a check.

    Args:
        filename: The sprite to compare, and the "before" side of the report.
        frame: Which frame of it (1-based).
        layer: Compare this layer alone instead of the composite, on both sides unless
            `other_layer` says otherwise. Worth reaching for: drawing tools write to ONE
            layer, so a composite diff can show nothing while the layer underneath
            changed completely, and the reverse.
        other: The sprite to compare against. Defaults to `filename`, which is what makes
            a frame-to-frame diff inside one animation this same call.
        other_frame: Which frame of `other` (1-based).
        other_layer: The layer to read on the `other` side, when it is named differently.
        expect: What the change should be: "identical", "silhouette", "interior",
            "coverage" or "mixed". Adds a verdict block with a pass or a fail, and is
            omitted rather than guessed at.

    Returns counts in four buckets that add up to `changed_pixels`, so a change is never
    reported as a single number that could mean two different things:

    * `silhouette_added` / `silhouette_removed`: pixels that entered or left the shape.
      These are the ones that move a collision box, an outline and a trimmed export box.
    * `interior_changed`: pixels that were visible before and after and changed colour.
    * `coverage_changed`: pixels that kept their colour and changed only their alpha,
      which is an opacity or anti-aliasing change rather than a repaint.

    Both frames must be the same size; a mismatch is refused with both canvas sizes and
    both content boxes, because a diff of differently sized frames is an offset question
    in disguise. Different colour modes compare fine: both sides are read as RGBA, so an
    indexed sprite and its RGB export can be checked against each other.
    """
    if expect is not None and expect not in spritediff.CLASSIFICATIONS:
        raise ValidationFailed(
            f"expect must be one of {', '.join(spritediff.CLASSIFICATIONS)}; "
            f"got {expect!r}."
        )
    src = resolve_path(filename)
    dst = resolve_path(other) if other is not None else src
    layer_b = other_layer if other_layer is not None else layer
    if src == dst and int(frame) == int(other_frame) and layer_b == layer:
        raise ValidationFailed(
            "This would compare a frame with itself, which always reports identical. "
            "Pass other= for a second sprite, or other_frame= for another frame of this "
            "one. To check whether an edit landed, diff against a copy taken before it "
            "(save_sprite_as) rather than against the same frame."
        )

    measured = run_lua(_DIFF_LUA, {
        "a": lua_path(src), "b": lua_path(dst),
        "a_name": filename, "b_name": other if other is not None else filename,
        "frame_a": int(frame), "frame_b": int(other_frame),
        "layer_a": layer, "layer_b": layer_b,
        "max_pixels": MAX_ASSESS_PIXELS,
    })

    # Pixels drawn in either frame, which is the denominator that makes `changed_share`
    # mean something. It is exact rather than estimated: a pixel visible in the second
    # frame and not the first is precisely one that was counted into silhouette_added.
    counts = {k: v for k, v in measured.items() if k not in ("a", "b", "width", "height")}
    counts["drawn_union"] = measured["a"]["drawn_pixels"] + measured["silhouette_added"]

    # The full tallies are what the readings reason over; the capped ones are what goes
    # back to the caller. A diff that says "introduced 40 colours" while listing 24 is
    # honest about both, and `colors_total` below says so explicitly.
    counts["colors_before"] = _tally(measured.get("colors_before"))
    counts["colors_after"] = _tally(measured.get("colors_after"))
    new = spritediff.introduced(counts)
    before, after = counts["colors_before"], counts["colors_after"]

    metrics = {
        "changed_pixels": measured["changed_pixels"],
        "silhouette_added": measured["silhouette_added"],
        "silhouette_removed": measured["silhouette_removed"],
        "interior_changed": measured["interior_changed"],
        "coverage_changed": measured["coverage_changed"],
        **spritediff.shares(counts),
        "change_box": measured.get("change_box"),
        "drawn_union": counts["drawn_union"],
        "colors_before": before[:MAX_DIFF_COLORS],
        "colors_after": after[:MAX_DIFF_COLORS],
        "colors_introduced": new[:MAX_DIFF_COLORS],
    }
    if max(len(before), len(after), len(new)) > MAX_DIFF_COLORS:
        # The lists are capped but the counts are not, so a diff of a photo import says
        # how many colours were involved without returning the histogram.
        metrics["colors_total"] = {
            "before": len(before), "after": len(after), "introduced": len(new),
        }

    names = {
        "before": f"{filename} frame {measured['a']['frame']}",
        "after": f"{other or filename} frame {measured['b']['frame']}",
    }
    result = {
        "ok": True,
        "identical": measured["changed_pixels"] == 0,
        "change": spritediff.classify(counts),
        "width": measured["width"],
        "height": measured["height"],
        "a": {"path": str(src), "layer": layer, **measured["a"]},
        "b": {"path": str(dst), "layer": layer_b, **measured["b"]},
        "metrics": metrics,
        "readings": spritediff.readings(counts, names=names),
    }
    if expect is not None:
        result["verdict"] = spritediff.verdict(counts, expect)
    return result
