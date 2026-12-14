"""Tile flips survive `get_tilemap` and `set_tile` / `set_tiles` (#260).

A tilemap cell keeps its flips in the top three bits beside the tile index. The tools used
to read only the index and write only the index, so reading a tilemap and writing back
what was read un-flipped every flipped tile, and both calls reported success.

The editor tests give one tile a single pixel at (1, 0), which lands somewhere different
in each of the eight orientations, so a rendered pixel shows which flips were applied.
Flags are written and read raw through Aseprite's own `app.pixelColor` constants, not this
server's, so the tools are checked against the editor rather than against themselves.
Every tool call is a separate Aseprite process that opens the saved file, so each read
below is a read after a save and reopen.
"""

from __future__ import annotations

import pytest

from aseprite_mcp.core.errors import ValidationFailed
from aseprite_mcp.core.runner import run_lua
from aseprite_mcp.core.tileflags import FLIP_BITS, decode_flips, encode_flips
from aseprite_mcp.tools import inspect, sprite, tilemap
from aseprite_mcp.tools.common import lua_path, resolve_path

RED = "#ff0000ff"
TILE = 4

# Each combination of flips, and where Aseprite draws the tile's (1, 0) pixel with it.
ORIENTATIONS = [
    ({"flip_x": False, "flip_y": False, "flip_d": False}, (1, 0)),
    ({"flip_x": True, "flip_y": False, "flip_d": False}, (2, 0)),
    ({"flip_x": False, "flip_y": True, "flip_d": False}, (1, 3)),
    ({"flip_x": True, "flip_y": True, "flip_d": False}, (2, 3)),
    ({"flip_x": False, "flip_y": False, "flip_d": True}, (0, 1)),
    ({"flip_x": True, "flip_y": False, "flip_d": True}, (3, 1)),  # quarter turn clockwise
    ({"flip_x": False, "flip_y": True, "flip_d": True}, (0, 2)),  # quarter turn anticlockwise
    ({"flip_x": True, "flip_y": True, "flip_d": True}, (3, 2)),
]

# Cell i of a 4x2 grid holds orientation i.
CELLS = [
    {"column": i % 4, "row": i // 4, "index": 1, **flips}
    for i, (flips, _) in enumerate(ORIENTATIONS)
]

_WRITE_RAW = """
local spr = open_sprite(ARG.src)
local cel = find_layer(spr, ARG.layer):cel(1)
local tm = Image(cel.image)
local pc = app.pixelColor
for _, t in ipairs(ARG.cells) do
  local flags = 0
  if t.flip_x then flags = flags | pc.TILE_XFLIP end
  if t.flip_y then flags = flags | pc.TILE_YFLIP end
  if t.flip_d then flags = flags | pc.TILE_DFLIP end
  tm:drawPixel(t.column, t.row, pc.tile(t.index, flags))
end
cel.image = tm
save_sprite(spr)
RESULT = { ok = true }
"""

_READ_RAW = """
local spr = open_sprite(ARG.src)
local tm = find_layer(spr, ARG.layer):cel(1).image
local cells = {}
for r = 0, tm.height - 1 do
  for c = 0, tm.width - 1 do cells[#cells + 1] = tm:getPixel(c, r) end
end
RESULT = { cells = cells }
"""


def write_raw(name: str, cells: list[dict]) -> None:
    """Write cells with Aseprite's own flag constants, bypassing the tools under test."""
    run_lua(_WRITE_RAW, {"src": lua_path(resolve_path(name)), "layer": "tiles", "cells": cells})


def read_raw(name: str) -> list[int]:
    """Every cell's raw 32-bit value, row by row."""
    return run_lua(_READ_RAW, {"src": lua_path(resolve_path(name)), "layer": "tiles"})["cells"]


def red_pixels(name: str) -> set[tuple[int, int]]:
    rows = inspect.get_pixels(name, 0, 0, 4 * TILE, 2 * TILE)["pixels"]
    return {(x, y) for y, row in enumerate(rows) for x, px in enumerate(row) if px == RED}


def expected_red_pixels() -> set[tuple[int, int]]:
    return {
        (cell["column"] * TILE + x, cell["row"] * TILE + y)
        for cell, (_, (x, y)) in zip(CELLS, ORIENTATIONS, strict=True)
    }


def flipped_cells() -> list[dict]:
    """What `get_tilemap` should list under `flips` for CELLS: every cell but the first."""
    return [{k: v for k, v in cell.items() if k != "index"} for cell in CELLS[1:]]


@pytest.fixture()
def tiles(request) -> str:
    """A 4x2 grid of 4px tiles, all empty; tile 1 is one red pixel at (1, 0)."""
    name = f"flips/{request.node.name}.aseprite"
    sprite.create_sprite(name, 4 * TILE, 2 * TILE, overwrite=True)
    tilemap.create_tilemap_layer(name, "tiles", TILE, TILE)
    tilemap.add_tile(name, "tiles")
    tilemap.paint_tile_pixels(name, "tiles", 1, [{"x": 1, "y": 0}], color=RED)
    return name


# ===== the flag arithmetic, which needs no editor ======================================


@pytest.mark.pure
def test_the_flips_are_the_top_three_bits_of_a_cell():
    """The values of `tile_f_xflip`, `tile_f_yflip` and `tile_f_dflip` in Aseprite's
    src/doc/tile.h. The editor tests check them against the running editor."""
    assert FLIP_BITS == {"flip_x": 0x80000000, "flip_y": 0x40000000, "flip_d": 0x20000000}
    for flips, _ in ORIENTATIONS:
        bits = encode_flips(flips)
        assert decode_flips(bits | 0x1FFFFFFF) == flips  # the index bits are not flips
    assert encode_flips({}) == 0
    assert encode_flips({"index": 5, "column": 1}) == 0
    assert encode_flips({"flip_x": None, "flip_y": None, "flip_d": None}) == 0


@pytest.mark.pure
@pytest.mark.parametrize("value", ["false", "true", 1, 0])
def test_a_flip_that_is_not_a_boolean_is_refused_before_aseprite_launches(value):
    """`bool("false")` is True, so reading a flip for its truthiness would flip the tile."""
    with pytest.raises(ValidationFailed, match="flip_y must be true or false"):
        encode_flips({"flip_y": value})
    with pytest.raises(ValidationFailed, match="flip_y must be true or false"):
        tilemap.set_tiles("flips/x.aseprite", "tiles",
                          [{"column": 0, "row": 0, "index": 1, "flip_y": value}])
    with pytest.raises(ValidationFailed, match="flip_y must be true or false"):
        tilemap.set_tile("flips/x.aseprite", "tiles", 0, 0, 1, flip_y=value)


# ===== reading =========================================================================


def test_get_tilemap_reports_the_flips_aseprite_wrote(tiles):
    write_raw(tiles, CELLS)

    result = tilemap.get_tilemap(tiles, "tiles")

    assert result["tiles"] == [[1, 1, 1, 1], [1, 1, 1, 1]], "tiles must stay plain indices"
    assert result["flips"] == flipped_cells()
    assert red_pixels(tiles) == expected_red_pixels()


def test_a_tilemap_without_flips_reads_as_it_did_before(tiles):
    tilemap.set_tiles(tiles, "tiles", [{"column": 1, "row": 0, "index": 1}])

    result = tilemap.get_tilemap(tiles, "tiles")

    assert result == {
        "columns": 4, "rows": 2, "tileCount": 2, "tileWidth": TILE, "tileHeight": TILE,
        "tiles": [[0, 1, 0, 0], [0, 0, 0, 0]],
    }


# ===== writing =========================================================================


def test_set_tiles_draws_each_combination_of_flips(tiles):
    tilemap.set_tiles(tiles, "tiles", CELLS)

    assert red_pixels(tiles) == expected_red_pixels()
    assert tilemap.get_tilemap(tiles, "tiles")["flips"] == flipped_cells()
    assert read_raw(tiles) == [1 | encode_flips(flips) for flips, _ in ORIENTATIONS]


def test_set_tile_writes_its_flips_and_replaces_the_cells_old_ones(tiles):
    tilemap.set_tile(tiles, "tiles", 0, 0, 1, flip_x=True, flip_d=True)
    assert read_raw(tiles)[0] == 1 | 0x80000000 | 0x20000000
    assert red_pixels(tiles) == {(3, 1)}

    tilemap.set_tile(tiles, "tiles", 0, 0, 1, flip_y=True)
    assert read_raw(tiles)[0] == 1 | 0x40000000

    tilemap.set_tile(tiles, "tiles", 0, 0, 1)
    assert read_raw(tiles)[0] == 1, "a write with no flips leaves the tile unflipped"
    assert "flips" not in tilemap.get_tilemap(tiles, "tiles")


def test_set_tiles_leaves_the_cells_it_was_not_given_alone(tiles):
    write_raw(tiles, CELLS)
    before = read_raw(tiles)

    tilemap.set_tiles(tiles, "tiles", [{"column": 0, "row": 0, "index": 0}])

    assert read_raw(tiles) == [0, *before[1:]]


# ===== the round trip that closes #260 ==================================================


def test_writing_back_what_was_read_changes_nothing(tiles):
    """Read the grid, write it back, reopen: the raw cells and the drawn pixels match."""
    write_raw(tiles, CELLS)
    raw_before, pixels_before = read_raw(tiles), red_pixels(tiles)

    read = tilemap.get_tilemap(tiles, "tiles")
    flips = {(f["column"], f["row"]): f for f in read["flips"]}
    cells = []
    for row, indices in enumerate(read["tiles"]):
        for column, index in enumerate(indices):
            cells.append({**flips.get((column, row), {}), "column": column, "row": row,
                          "index": index})
    tilemap.set_tiles(tiles, "tiles", cells)

    assert read_raw(tiles) == raw_before
    assert red_pixels(tiles) == pixels_before == expected_red_pixels()


# ===== what the other tilemap tools report =============================================


def test_set_tiles_counts_the_cells_it_wrote_and_the_ones_it_skipped(tiles):
    """`placed` used to be the length of the list, skipped entries included."""
    result = tilemap.set_tiles(tiles, "tiles", [
        {"column": 0, "row": 0, "index": 1},
        {"column": 3, "row": 1, "index": 1, "flip_x": True},
        {"column": 4, "row": 0, "index": 1},     # off the grid
        {"column": 0, "row": -1, "index": 1},    # off the grid
        {"column": 1, "row": 0, "index": 2},     # no tile 2
    ])
    assert (result["placed"], result["skipped"]) == (2, 3)
    assert tilemap.get_tilemap(tiles, "tiles")["tiles"] == [[1, 0, 0, 0], [0, 0, 0, 1]]

    result = tilemap.set_tiles(tiles, "tiles", [{"column": 2, "row": 1, "index": 0}])
    assert (result["placed"], result["skipped"]) == (1, 0)


def test_sprite_info_says_which_layer_is_a_tilemap_and_its_tile_size(tiles):
    sprite_layers = inspect.get_sprite_info(tiles)["layers"]
    tiled = next(lyr for lyr in sprite_layers if lyr["name"] == "tiles")
    assert (tiled["isTilemap"], tiled["tileWidth"], tiled["tileHeight"],
            tiled["tileCount"]) == (True, TILE, TILE, 2)
    for plain in (lyr for lyr in sprite_layers if lyr["name"] != "tiles"):
        assert not {"isTilemap", "tileWidth", "tileHeight", "tileCount"} & set(plain), plain


def test_get_tileset_shows_every_tile_in_index_order(tiles):
    import io

    from PIL import Image as PILImage

    tilemap.add_tile(tiles, "tiles", color="#0000ff")
    info, image = tilemap.get_tileset(tiles, "tiles")

    assert (info["tileWidth"], info["tileHeight"], info["tileCount"]) == (TILE, TILE, 3)
    with PILImage.open(io.BytesIO(image.data)) as strip:
        assert strip.format == "PNG" and strip.size == (3 * TILE, TILE)
        px = strip.convert("RGBA").load()
    assert all(px[x, y][3] == 0 for x in range(TILE) for y in range(TILE)), "tile 0 is empty"
    assert px[TILE + 1, 0] == (255, 0, 0, 255)
    assert px[TILE, 0][3] == 0
    assert all(px[2 * TILE + x, y] == (0, 0, 255, 255) for x in range(TILE) for y in range(TILE))


def test_get_tileset_through_the_server_is_a_text_block_and_an_image(tiles):
    import asyncio
    import json

    from aseprite_mcp.app import mcp

    result = asyncio.run(mcp.call_tool("get_tileset", {"filename": tiles, "layer": "tiles"}))
    blocks = getattr(result, "content", result)
    kinds = [getattr(b, "type", None) for b in blocks]
    assert kinds == ["text", "image"], kinds
    assert json.loads(blocks[0].text)["tileCount"] == 2
    assert blocks[1].mime_type == "image/png"


def test_get_tileset_refuses_a_layer_that_is_not_a_tilemap(tiles):
    from aseprite_mcp.core.errors import AsepriteMCPError

    with pytest.raises(AsepriteMCPError, match="not a tilemap layer"):
        tilemap.get_tileset(tiles, "Layer 1")


def test_get_tileset_refuses_a_strip_past_its_cap_and_writes_nothing():
    from aseprite_mcp.core.errors import AsepriteMCPError
    from aseprite_mcp.core.limits import MAX_TILESET_STRIP_PIXELS

    name = "flips/huge_tiles.aseprite"
    sprite.create_sprite(name, 8, 8, overwrite=True)
    tilemap.create_tilemap_layer(name, "tiles", 512, 512)
    # One 512 x 512 tile, the empty one, is exactly the cap and is shown; two are past it.
    assert tilemap.get_tileset(name, "tiles")[0]["tileCount"] == 1
    tilemap.add_tile(name, "tiles")
    before = resolve_path(name).stat().st_mtime_ns

    with pytest.raises(AsepriteMCPError, match=f"{MAX_TILESET_STRIP_PIXELS} px in all"):
        tilemap.get_tileset(name, "tiles")
    assert resolve_path(name).stat().st_mtime_ns == before


# ---------------------------------------------------------------- tile 0 (issue 321)
@pytest.mark.pure
@pytest.mark.parametrize("form", [
    {"pixels": [{"x": 0, "y": 0}], "color": "#ff0000"},
    {"rows": ["a"], "legend": {"a": "#ff0000"}},
])
def test_painting_tile_0_is_refused_before_aseprite_starts(form, monkeypatch):
    """Measured: tile 0's paint is saved but every index-0 cell still draws nothing."""
    import aseprite_mcp.tools.tilemap as module

    monkeypatch.setattr(module, "run_lua", lambda *a, **k: pytest.fail("Aseprite was started"),
                        raising=False)
    with pytest.raises(ValidationFailed, match=r"Tile 0 is the empty tile.*add_tile"):
        tilemap.paint_tile_pixels("t/x.aseprite", "tiles", 0, **form)


@pytest.mark.pure
def test_the_message_for_neither_form_reads_as_a_sentence():
    with pytest.raises(ValidationFailed, match=r"Give the tile's pixels one way: `rows` with a `legend`"):
        tilemap.paint_tile_pixels("t/x.aseprite", "tiles", 1)
