"""Tilemap & tileset support (Aseprite 1.3+).

A tilemap layer paints a grid of *tiles* drawn from a *tileset*. Tile index 0 is
always the empty tile. Workflow:
  1. `create_tilemap_layer` (sets the tile size and an empty map sized to the canvas)
  2. `add_tile` / `fill_tile` / `paint_tile_pixels` to define the tileset artwork
  3. `set_tile` / `set_tiles` / `fill_tilemap` to place tiles on the grid
  4. `get_tilemap` to read back the grid of indices, and any flipped cells;
     `get_tileset` to see the tiles themselves

Every `frame` argument here must name a frame that already exists: an out-of-range
number is rejected with the sprite's valid range rather than clamped into it.
"""

from __future__ import annotations

import io

from mcp.server.mcpserver import Image

from ..app import mcp
from ..core import pixelmap
from ..core.errors import ValidationFailed
from ..core.limits import (
    MAX_CANVAS_DIMENSION,
    MAX_PIXEL_LIST_LENGTH,
    MAX_TILE_LIST_LENGTH,
    MAX_TILESET_STRIP_PIXELS,
    check_list_length,
)
from ..core.models import FRAME_GUARD_LUA, FrameRef
from ..core.runner import AsepriteError, run_lua
from ..core.tileflags import decode_flips, encode_flips
from .common import lua_path, parse_color, resolve_path

# Common preamble: open sprite, resolve a tilemap layer, grab tileset + frame.
_TM = FRAME_GUARD_LUA + """
local spr = open_sprite(ARG.src)
local layer = find_layer(spr, ARG.layer)
if not layer.isTilemap then error("Layer '" .. layer.name .. "' is not a tilemap layer.", 0) end
local ts = layer.tileset
local framenum = require_frame(spr, ARG.frame, "frame")
"""

# Get an editable tilemap cel image (existing copy, or a fresh canvas-sized map).
_TM_CEL = """
local cel = layer:cel(framenum)
local tw = ts.grid.tileSize.width
local th = ts.grid.tileSize.height
local tm
if cel ~= nil and cel.image ~= nil then
  tm = Image(cel.image)
else
  local cols = math.max(1, math.ceil(spr.width / tw))
  local rows = math.max(1, math.ceil(spr.height / th))
  tm = Image(ImageSpec{ width = cols, height = rows, colorMode = ColorMode.TILEMAP })
  tm:clear()
end
"""

_TM_COMMIT = """
if cel ~= nil then cel.image = tm else spr:newCel(layer, framenum, tm, Point(0, 0)) end
save_sprite(spr)
"""


@mcp.tool()
def create_tilemap_layer(
    filename: str,
    name: str,
    tile_width: int = 16,
    tile_height: int = 16,
    columns: int | None = None,
    rows: int | None = None,
    frame: int = 1,
) -> dict:
    """Create a tilemap layer with an empty grid.

    Args:
        name: Layer name.
        tile_width, tile_height: Tile size in pixels (sets the sprite grid).
        columns, rows: Grid size in tiles (default: enough to cover the canvas).
    """
    args = {
        "src": lua_path(resolve_path(filename)),
        "name": name,
        "tw": max(1, int(tile_width)),
        "th": max(1, int(tile_height)),
        "columns": columns,
        "rows": rows,
        "frame": FrameRef.arg("frame", frame),
    }
    body = FRAME_GUARD_LUA + """
    local spr = open_sprite(ARG.src)
    spr.gridBounds = Rectangle(0, 0, ARG.tw, ARG.th)
    app.command.NewLayer{ tilemap = true }
    local layer = app.activeLayer
    layer.name = ARG.name
    local cols = ARG.columns or math.max(1, math.ceil(spr.width / ARG.tw))
    local rows = ARG.rows or math.max(1, math.ceil(spr.height / ARG.th))
    local tm = Image(ImageSpec{ width = cols, height = rows, colorMode = ColorMode.TILEMAP })
    tm:clear()
    local framenum = require_frame(spr, ARG.frame, "frame")
    spr:newCel(layer, framenum, tm, Point(0, 0))
    save_sprite(spr)
    RESULT = { ok = true, layer = layer.name, columns = cols, rows = rows,
               tileWidth = ARG.tw, tileHeight = ARG.th, tileCount = #layer.tileset }
    """
    return run_lua(body, args)


@mcp.tool()
def add_tile(filename: str, layer: str, color: str | None = None, frame: int = 1) -> dict:
    """Add a new tile to the layer's tileset (optionally filled with a solid colour).
    Returns the new tile's index."""
    args = {
        "src": lua_path(resolve_path(filename)),
        "layer": layer, "frame": FrameRef.arg("frame", frame),
        "color": parse_color(color) if color else None,
    }
    body = _TM + """
    local t = spr:newTile(ts)
    if ARG.color ~= nil then t.image:clear(to_pixel(spr, ARG.color)) end
    save_sprite(spr)
    RESULT = { ok = true, index = t.index, tileCount = #ts }
    """
    return run_lua(body, args)


@mcp.tool()
def fill_tile(filename: str, layer: str, tile_index: int, color: str, frame: int = 1) -> dict:
    """Fill an existing tile's artwork with a solid colour.

    Returns `pixels` (the tile's area, all of which is written) so the result says the fill
    reached the tile rather than only that the call returned.
    """
    args = {
        "src": lua_path(resolve_path(filename)),
        "layer": layer, "frame": FrameRef.arg("frame", frame),
        "index": int(tile_index), "color": parse_color(color),
    }
    body = _TM + """
    if ARG.index < 0 or ARG.index >= #ts then error("No tile at index " .. ARG.index, 0) end
    -- Cleared on a copy and assigned back, rather than clearing the tile's live image in
    -- place. `Image:clear` really does write the pixels (a fresh `ts:tile(i).image` reads
    -- them back changed, so the accessor is a live reference and the colour argument is
    -- being understood), but it does not mark the tile dirty, so `saveAs` wrote the file
    -- without it: the tool returned `ok: true` and painted nothing, on any index. An
    -- assignment to `.image` is what registers the change, which is why
    -- `paint_tile_pixels` next door always worked and why a single `drawPixel` after the
    -- clear used to rescue the whole fill.
    local im = Image(ts:tile(ARG.index).image)
    im:clear(to_pixel(spr, ARG.color))
    ts:tile(ARG.index).image = im
    save_sprite(spr)
    RESULT = { ok = true, index = ARG.index, pixels = im.width * im.height,
               tile_size = { width = im.width, height = im.height } }
    """
    return run_lua(body, args)


@mcp.tool()
def paint_tile_pixels(
    filename: str,
    layer: str,
    tile_index: int,
    pixels: list[dict] | None = None,
    color: str | None = None,
    frame: int = 1,
    rows: list[str] | None = None,
    legend: dict | None = None,
) -> dict:
    """Paint a tile's artwork, in tile-local coordinates, usually as a character map.

    The map form is `rows` plus `legend`, exactly as `draw_pixel_map` takes them: one
    string per row, one character per pixel, every row the same length, starting at the
    tile's top-left pixel. `"."` (or a legend value of `"transparent"`) leaves a pixel as
    it is; a colour of `"#00000000"` erases it; a character the legend does not define is
    refused. A ragged map is refused, naming the rows to pad or trim.

    The per-pixel form is `pixels`, a list of {"x", "y", "color"?}, each falling back to
    the shared `color`. Give one form or the other, not both, and no argument of the
    other form (`color` with a map, `legend` with `pixels`).

    Tile 0 is the empty tile and is refused: Aseprite never draws it. Add a tile with
    `add_tile` and paint that one (index 1 or above).

    Returns `pixels_written`, and `pixels_clipped` for any that fell outside the tile.
    """
    # Tile 0 is the empty tile. Measured with Aseprite 1.3.18: painting it is saved in the
    # tileset (the pixel reads back after a reload), but every cell holding index 0 still
    # draws nothing on the canvas, so the call reported pixels written that no one would
    # ever see. No use was found that needs it, so it is refused.
    if int(tile_index) == 0:
        raise ValidationFailed(
            "Tile 0 is the empty tile: Aseprite never draws it, so paint written there would "
            "not show. Add a tile with add_tile and paint that one (index 1 or above).")
    if (pixels is None) == (rows is None):
        raise ValidationFailed(
            "Give the tile's pixels one way: `rows` with a `legend` (a character map), or "
            "`pixels` (a list of {x, y, color}).")
    # An argument that belongs to the other form is refused, not ignored: a `color` sent
    # with a map, or a `legend` sent with a pixel list, says the caller meant something
    # the call would not do.
    if rows is not None and color is not None:
        raise ValidationFailed(
            "`color` goes with `pixels`; a character map takes its colours from `legend`. "
            "Leave `color` out, or send `pixels` instead of the map.")
    if pixels is not None and legend is not None:
        raise ValidationFailed(
            "`legend` goes with `rows`; a pixel list takes its colours from each pixel or "
            "from `color`. Leave `legend` out, or send `rows` instead of `pixels`.")
    if rows is not None:
        if legend is None:
            raise ValidationFailed("A character map needs its `legend` too.")
        plan = pixelmap.expand(rows, legend)
        pixels = plan["pixels"]
    elif not pixels:
        raise ValidationFailed("pixels must be non-empty.")
    check_list_length("pixels", pixels, MAX_PIXEL_LIST_LENGTH)
    default = parse_color(color) if color else None
    lua_pixels = []
    for p in pixels:
        item = {"x": int(p["x"]), "y": int(p["y"])}
        if p.get("color") is not None:
            item["c"] = parse_color(p["color"])
        elif default is None:
            raise ValidationFailed("A pixel lacks its own colour and no shared `color` was given.")
        lua_pixels.append(item)
    args = {
        "src": lua_path(resolve_path(filename)),
        "layer": layer, "frame": FrameRef.arg("frame", frame),
        "index": int(tile_index), "color": default, "pixels": lua_pixels,
    }
    body = _TM + """
    if ARG.index < 0 or ARG.index >= #ts then error("No tile at index " .. ARG.index, 0) end
    -- `im:drawPixel` below, not `img_set`: this writes a tileset tile's own image and the
    -- coordinates are tile-local, so a canvas-space selection does not address it.
    local im = ts:tile(ARG.index).image
    local default = nil
    if ARG.color ~= nil then default = to_pixel(spr, ARG.color) end
    local written, clipped = 0, 0
    for _, p in ipairs(ARG.pixels) do
      local px = default
      if p.c ~= nil then px = to_pixel(spr, p.c) end
      if p.x >= 0 and p.y >= 0 and p.x < im.width and p.y < im.height then
        im:drawPixel(p.x, p.y, px)
        written = written + 1
      else
        clipped = clipped + 1
      end
    end
    save_sprite(spr)
    RESULT = { ok = true, index = ARG.index, pixels_written = written }
    if clipped > 0 then RESULT.pixels_clipped = clipped end
    """
    result = run_lua(body, args)
    if rows is not None:
        result["map_width"] = plan["width"]
        result["map_height"] = plan["height"]
        result["pixels_transparent"] = plan["transparent"]
    return result


@mcp.tool()
def set_tile(
    filename: str,
    layer: str,
    column: int,
    row: int,
    tile_index: int,
    frame: int = 1,
    flip_x: bool = False,
    flip_y: bool = False,
    flip_d: bool = False,
) -> dict:
    """Place a tile (by tileset index, 0 = empty) at grid cell (column, row).

    Args:
        flip_x, flip_y: Draw the tile mirrored left-right / top-bottom.
        flip_d: Draw it with its x and y axes swapped. With flip_x that is a quarter
            turn clockwise, with flip_y a quarter turn anticlockwise.

    The flips replace the cell's old ones, so a tile placed with none is unflipped.
    """
    args = {
        "src": lua_path(resolve_path(filename)),
        "layer": layer, "frame": FrameRef.arg("frame", frame),
        "col": int(column), "row": int(row), "index": int(tile_index),
        "flags": encode_flips({"flip_x": flip_x, "flip_y": flip_y, "flip_d": flip_d}),
    }
    body = _TM + _TM_CEL + """
    if ARG.index < 0 or ARG.index >= #ts then error("No tile at index " .. ARG.index, 0) end
    if ARG.col < 0 or ARG.row < 0 or ARG.col >= tm.width or ARG.row >= tm.height then
      error("Cell (" .. ARG.col .. "," .. ARG.row .. ") is outside the " ..
            tm.width .. "x" .. tm.height .. " tilemap.", 0)
    end
    tm:drawPixel(ARG.col, ARG.row, app.pixelColor.tile(ARG.index, ARG.flags))
    """ + _TM_COMMIT + """
    RESULT = { ok = true, column = ARG.col, row = ARG.row, index = ARG.index }
    """
    return run_lua(body, args)


@mcp.tool()
def set_tiles(filename: str, layer: str, tiles: list[dict], frame: int = 1) -> dict:
    """Place many tiles at once. tiles: list of {"column", "row", "index"}.

    An entry may also carry "flip_x", "flip_y" and "flip_d" (booleans, as for `set_tile`);
    a flip left out is off. To write back what `get_tilemap` read, give each cell its
    index from `tiles` and, for a flipped cell, the flips from its `flips` entry.

    Returns `placed`, the cells written, and `skipped`, the entries left out because
    their cell is outside the grid or their index is not a tile in the tileset.
    """
    if not tiles:
        raise ValidationFailed("tiles must be non-empty.")
    check_list_length("tiles", tiles, MAX_TILE_LIST_LENGTH)
    lua_tiles = [
        {"col": int(t["column"]), "row": int(t["row"]), "index": int(t["index"]),
         "flags": encode_flips(t)}
        for t in tiles
    ]
    args = {
        "src": lua_path(resolve_path(filename)),
        "layer": layer, "frame": FrameRef.arg("frame", frame), "tiles": lua_tiles,
    }
    # `placed` counts the cells actually written. It used to be the length of the list,
    # so an entry off the grid or naming a tile that does not exist was skipped in
    # silence and still reported as placed; `skipped` says how many there were.
    body = _TM + _TM_CEL + """
    local placed = 0
    for _, t in ipairs(ARG.tiles) do
      if t.index >= 0 and t.index < #ts
         and t.col >= 0 and t.row >= 0 and t.col < tm.width and t.row < tm.height then
        tm:drawPixel(t.col, t.row, app.pixelColor.tile(t.index, t.flags))
        placed = placed + 1
      end
    end
    """ + _TM_COMMIT + """
    RESULT = { ok = true, placed = placed, skipped = #ARG.tiles - placed }
    """
    return run_lua(body, args)


@mcp.tool()
def fill_tilemap(filename: str, layer: str, tile_index: int, frame: int = 1) -> dict:
    """Fill the entire tilemap grid with a single tile index."""
    args = {
        "src": lua_path(resolve_path(filename)),
        "layer": layer, "frame": FrameRef.arg("frame", frame), "index": int(tile_index),
    }
    body = _TM + _TM_CEL + """
    if ARG.index < 0 or ARG.index >= #ts then error("No tile at index " .. ARG.index, 0) end
    for r = 0, tm.height - 1 do
      for c = 0, tm.width - 1 do tm:drawPixel(c, r, ARG.index) end
    end
    """ + _TM_COMMIT + """
    RESULT = { ok = true, columns = tm.width, rows = tm.height, index = ARG.index }
    """
    return run_lua(body, args)


@mcp.tool()
def get_tilemap(filename: str, layer: str, frame: int = 1) -> dict:
    """Read the tilemap as a 2D grid of tile indices, plus tile size and count.

    `tiles` holds plain indices. When any cell is flipped, `flips` lists those cells as
    {"column", "row", "flip_x", "flip_y", "flip_d"}, the keys `set_tile` and `set_tiles`
    take; with no flipped cell there is no `flips` key.
    """
    args = {"src": lua_path(resolve_path(filename)), "layer": layer, "frame": FrameRef.arg("frame", frame)}
    body = _TM + """
    local cel = layer:cel(framenum)
    if cel == nil or cel.image == nil then
      RESULT = { columns = 0, rows = 0, tileCount = #ts, tiles = {} }
      return
    end
    local tm = cel.image
    local grid, flips = {}, {}
    for r = 0, tm.height - 1 do
      local rowt = {}
      for c = 0, tm.width - 1 do
        local cell = tm:getPixel(c, r)
        rowt[c + 1] = app.pixelColor.tileI(cell)
        local flags = app.pixelColor.tileF(cell)
        if flags ~= 0 then flips[#flips + 1] = { column = c, row = r, flags = flags } end
      end
      grid[r + 1] = rowt
    end
    RESULT = {
      columns = tm.width, rows = tm.height, tileCount = #ts,
      tileWidth = ts.grid.tileSize.width, tileHeight = ts.grid.tileSize.height,
      tiles = grid,
    }
    -- Only when a cell is flipped, so a tilemap without flips reads exactly as before.
    if #flips > 0 then RESULT.flips = flips end
    """
    result = run_lua(body, args)
    if "flips" in result:
        result["flips"] = [
            {"column": f["column"], "row": f["row"], **decode_flips(f["flags"])}
            for f in result["flips"]
        ]
    return result


def read_tilemap_cell(filename: str, layer: str, column: int, row: int, frame: int = 1) -> dict:
    """One cell of a tilemap, for the studio's tile picker: not a tool.

    `get_tilemap` sends the whole grid, which for small tiles on a large canvas is
    millions of cells to pick one. Returns {"inside": false} for a cell outside the map,
    otherwise {"inside": true, "index", "flip_x", "flip_y", "flip_d"}. The cell is
    counted from the map's own top left corner, as `get_tilemap` and `set_tiles` count.
    """
    args = {"src": lua_path(resolve_path(filename)), "layer": layer,
            "frame": FrameRef.arg("frame", frame), "column": column, "row": row}
    body = _TM + """
    local cel = layer:cel(framenum)
    if cel == nil or cel.image == nil or ARG.column < 0 or ARG.row < 0
        or ARG.column >= cel.image.width or ARG.row >= cel.image.height then
      RESULT = { inside = false }
      return
    end
    local cell = cel.image:getPixel(ARG.column, ARG.row)
    RESULT = { inside = true, index = app.pixelColor.tileI(cell), flags = app.pixelColor.tileF(cell) }
    """
    result = run_lua(body, args)
    if not result.get("inside"):
        return {"inside": False}
    return {"inside": True, "index": result["index"], **decode_flips(result["flags"])}


@mcp.tool()
def get_tileset(filename: str, layer: str) -> list[dict | Image]:
    """Show the tiles of a tilemap layer as one PNG strip, in index order, at 1x.

    Tile 0, the empty tile, is the first in the strip, so tile N starts N tile widths
    from the left. Also returns `tileWidth`, `tileHeight` and `tileCount`. A strip wider
    than 16384 px or larger than 262144 px is refused; nothing is saved.
    """
    from PIL import Image as PILImage

    src = resolve_path(filename)
    if not src.exists():
        raise AsepriteError(f"No such sprite: {src}")
    args = {"src": lua_path(src), "layer": layer,
            "maxw": MAX_CANVAS_DIMENSION, "maxpx": MAX_TILESET_STRIP_PIXELS}
    # The pixels come back as text and the PNG is made here, so the tool writes no file
    # at all: Aseprite saving the strip would make this a writer, and a read-only one
    # needs a reviewed exemption. Each pixel goes through px_to_rgba because the tiles
    # share the sprite's colour mode, and an indexed tile is indices without a palette.
    body = FRAME_GUARD_LUA + """
    local spr = open_sprite(ARG.src)
    local layer = find_layer(spr, ARG.layer)
    if not layer.isTilemap then error("Layer '" .. layer.name .. "' is not a tilemap layer.", 0) end
    local ts = layer.tileset
    local tw, th, count = ts.grid.tileSize.width, ts.grid.tileSize.height, #ts
    if count * tw > ARG.maxw or count * tw * th > ARG.maxpx then
      error("The tileset is " .. count .. " tiles of " .. tw .. "x" .. th .. ", a strip of " ..
            (count * tw) .. "x" .. th .. " px; a strip can be up to " .. ARG.maxw ..
            " px wide and " .. ARG.maxpx .. " px in all.", 0)
    end
    local rows = {}
    for y = 0, th - 1 do
      local row = {}
      for i = 0, count - 1 do
        local tile = ts:tile(i)
        local im = tile and tile.image
        local mode = im and im.colorMode
        for x = 0, tw - 1 do
          local r, g, b, a = 0, 0, 0, 0
          if im ~= nil and x < im.width and y < im.height then
            r, g, b, a = px_to_rgba(spr, im:getPixel(x, y), mode)
          end
          row[#row + 1] = string.format("%02x%02x%02x%02x", r, g, b, a)
        end
      end
      rows[y + 1] = table.concat(row)
    end
    RESULT = { layer = layer.name, tileWidth = tw, tileHeight = th, tileCount = count,
               rows = rows }
    """
    info = run_lua(body, args)
    width, height = info["tileCount"] * info["tileWidth"], info["tileHeight"]
    strip = PILImage.frombytes("RGBA", (width, height),
                               bytes.fromhex("".join(info.pop("rows"))))
    packed = io.BytesIO()
    strip.save(packed, "PNG")
    info["path"] = str(src)
    return [info, Image(data=packed.getvalue(), format="png")]
