"""The frame split around a layer, for the studio's floating transform (issue 310), against
a real Aseprite.

A transform floating on the studio's page used to show the place it lifted from as the
checker, over every layer. The page now puts the frame back together from the pictures
`layer_split` renders (the layers below, the layer at full strength, each layer above)
with Aseprite's own normal blend. These check those pictures pixel for pixel against
values worked out by hand and against the stage's own render, check that every stack the
split cannot reproduce is answered not exact (so the page keeps the checker), and check
that the blend the page uses is still Aseprite's (the fixture in tests/data).
"""

from __future__ import annotations

import base64
import io
import json
import random
import time
import zlib
from pathlib import Path

import pytest
from PIL import Image

from aseprite_mcp import config
from aseprite_mcp.core.errors import AsepriteMCPError
from aseprite_mcp.core.paths import scratch_folder
from aseprite_mcp.core.runner import run_cli, run_lua
from aseprite_mcp.studio import split, web
from aseprite_mcp.tools import cels, drawing, frames, layers, palette, reference, sprite, tilemap
from aseprite_mcp.tools.common import lua_path, resolve_path

RED, GREEN, BLUE = (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)
NONE = (0, 0, 0, 0)
BLEND_FIXTURE = Path(__file__).parent / "data" / "aseprite_normal_blend.json"


def canvas(request, width: int = 8, height: int = 8, mode: str = "rgb") -> str:
    name = f"split/{request.node.name}.aseprite"
    sprite.create_sprite(name, width, height, color_mode=mode, overwrite=True)
    return name


def three_layers(request, **kw) -> str:
    """Bottom: red over the whole canvas. Middle: green, 2..5 square. Top: blue at 4..7."""
    name = canvas(request, **kw)
    layers.rename_layer(name, "Layer 1", "bottom")
    drawing.draw_rectangle(name, 0, 0, 8, 8, "#ff0000", filled=True, layer="bottom")
    layers.add_layer(name, "middle")
    drawing.draw_rectangle(name, 2, 2, 4, 4, "#00ff00", filled=True, layer="middle")
    layers.add_layer(name, "top")
    drawing.draw_rectangle(name, 4, 4, 4, 4, "#0000ff", filled=True, layer="top")
    return name


def unpacked(got: dict, data: str) -> Image.Image:
    """A picture as the route sends it (deflated RGBA rows, base64) as an image."""
    raw = zlib.decompress(base64.b64decode(data))
    assert len(raw) == got["width"] * got["height"] * 4
    return Image.frombytes("RGBA", (got["width"], got["height"]), raw)


def picture(got: dict, which: str) -> Image.Image:
    """"below" or "own"; "above" when there is at most one layer above with anything on the
    frame (none is an empty picture)."""
    if which != "above":
        return unpacked(got, got[which])
    assert len(got["above"]) <= 1, "more than one layer above"
    if not got["above"]:
        return Image.new("RGBA", (got["width"], got["height"]), NONE)
    return unpacked(got, got["above"][0])


def above(got: dict) -> list[Image.Image]:
    return [unpacked(got, data) for data in got["above"]]


def at(got: dict, which: str, x: int, y: int) -> tuple[int, ...]:
    return picture(got, which).getpixel((x, y))


def stage(name: str, frame: int = 1) -> Image.Image:
    """The frame as the studio's stage shows it: the CLI render `/api/preview` makes."""
    out = config.workspace() / "stage.png"
    run_cli([str(config.workspace() / name), "--frame-range", f"{frame - 1},{frame - 1}",
             "--save-as", str(out)])
    try:
        with Image.open(out) as made:
            return made.convert("RGBA")
    finally:
        out.unlink()


def _mul(a: int, b: int) -> int:
    t = a * b + 0x80
    return ((t >> 8) + t) >> 8


def blend(onto: list[list[int]], src, opacity: int) -> None:
    """Aseprite's normal blend, as the page's `blendNormal` does it (a port, held to the
    same fixture below)."""
    for px, s in zip(onto, src, strict=True):
        if not px[3]:
            px[:] = [s[0], s[1], s[2], _mul(s[3], opacity)]
            continue
        if not s[3]:
            continue
        a = _mul(s[3], opacity)
        ra = a + px[3] - _mul(px[3], a)
        for k in range(3):
            px[k] += int((s[k] - px[k]) * a / ra)
        px[3] = ra


def composed(got: dict) -> list[tuple[int, ...]]:
    """The frame put back together as the page puts it together, alpha 0 as (0, 0, 0, 0)."""
    out = [list(p) for p in picture(got, "below").getdata()]
    blend(out, list(picture(got, "own").getdata()), got["opacity"])
    for layer in above(got):
        blend(out, list(layer.getdata()), 255)
    return [tuple(p) if p[3] else NONE for p in out]


def shown(name: str, frame: int = 1) -> list[tuple[int, ...]]:
    return [p if p[3] else NONE for p in stage(name, frame).getdata()]


def workspace_files() -> set[Path]:
    return {p for p in config.workspace().rglob("*") if p.is_file()}


def test_a_three_layer_frame_splits_into_below_own_and_above_pixel_for_pixel(request):
    name = three_layers(request)
    before = workspace_files()

    got = split.layer_split(name, "middle")

    assert got["exact"] is True and got["opacity"] == 255 and got["format"] == "rgba-deflate"
    assert (got["width"], got["height"]) == (8, 8)
    for x, y in [(0, 0), (3, 3), (5, 5), (7, 7)]:
        assert at(got, "below", x, y) == RED                 # the bottom layer alone
    assert at(got, "own", 0, 0) == NONE and at(got, "own", 3, 3) == GREEN
    assert at(got, "own", 5, 5) == GREEN, "the layer's own pixels, under what covers them"
    assert at(got, "own", 6, 6) == NONE
    assert at(got, "above", 3, 3) == NONE and at(got, "above", 5, 5) == BLUE
    assert workspace_files() == before, "nothing is left in, or written to, the workspace"
    assert composed(got) == shown(name)


def test_the_bottom_and_top_layers_split_with_nothing_below_or_above(request):
    name = three_layers(request)

    bottom = split.layer_split(name, "#1")
    top = split.layer_split(name, "#3")

    assert set(picture(bottom, "below").getdata()) == {NONE}
    assert at(bottom, "own", 5, 5) == RED
    assert [layer.getpixel((3, 3)) for layer in above(bottom)] == [GREEN, NONE]
    assert [layer.getpixel((5, 5)) for layer in above(bottom)] == [GREEN, BLUE]
    assert top["above"] == []
    assert at(top, "below", 3, 3) == GREEN and at(top, "below", 0, 0) == RED


def test_a_translucent_layer_comes_at_full_strength_with_the_opacity_the_frame_draws_it_at(request):
    name = three_layers(request)
    drawing.draw_pixels(name, [{"x": 0, "y": 7}], color="#0000ff80", layer="top")
    drawing.draw_pixels(name, [{"x": 2, "y": 2}], color="#00ff0040", layer="middle")
    layers.set_layer_properties(name, "middle", opacity=128)
    cels.set_cel_opacity(name, "middle", 1, 200)

    got = split.layer_split(name, "middle")
    top = split.layer_split(name, "top")

    # Layer and cel opacity multiplied and rounded once, as Aseprite draws the cel; the
    # page draws the layer (with the float put down in it) at this.
    assert got["exact"] is True and got["opacity"] == (128 * 200 + 127) // 255 == 100
    assert at(got, "own", 3, 3) == GREEN, "the layer's own pixels, not scaled"
    assert at(got, "own", 2, 2) == (0, 255, 0, 64), "a partly transparent pixel as it is"
    assert at(got, "above", 0, 7) == (0, 0, 255, 128), "no blending: the layer above alone"
    assert top["opacity"] == 255
    # The layers set back after the full-strength picture: the frame as it was.
    assert composed(got) == shown(name)


def test_the_opacity_is_rounded_as_aseprite_rounds_it(request):
    """100 x 130 / 255 is 50.98: Aseprite draws the cel at 51, and so does the page."""
    name = three_layers(request)
    layers.set_layer_properties(name, "middle", opacity=100)
    cels.set_cel_opacity(name, "middle", 1, 130)

    got = split.layer_split(name, "middle")

    assert got["opacity"] == 51
    assert composed(got) == shown(name)


def test_overlapping_translucent_layers_above_are_sent_one_by_one_and_stay_exact(request):
    """Blending is not associative: two half-transparent layers above drawn into one
    picture first would be a level or two off where they overlap. Each comes on its own,
    bottom first, and the page draws them in turn; a layer above with nothing on the frame
    is left out."""
    name = three_layers(request)
    layers.set_layer_properties(name, "middle", opacity=77)
    drawing.draw_rectangle(name, 0, 0, 8, 8, "#ffffff80", filled=True, layer="top")
    layers.add_layer(name, "empty")
    layers.add_layer(name, "veil", opacity=200)
    drawing.draw_rectangle(name, 1, 1, 6, 6, "#20406080", filled=True, layer="veil")
    drawing.draw_pixels(name, [{"x": 0, "y": 0}], color="#ff00ff01", layer="veil")

    got = split.layer_split(name, "middle")

    assert got["exact"] is True and len(got["above"]) == 2
    assert above(got)[1].getpixel((2, 2)) == (32, 64, 96, _mul(128, 200))
    assert composed(got) == shown(name)


def test_the_self_check_holds_the_full_strength_layer_to_the_layer_the_frame_draws(request, monkeypatch):
    """With the full-strength picture made wrongly (the layer left at 254), the pictures put
    back together are no longer the stage."""
    name = three_layers(request)
    layers.set_layer_properties(name, "middle", opacity=128)
    lua = split._SPLIT_LUA.replace("target.opacity = 255", "target.opacity = 254")
    assert lua != split._SPLIT_LUA
    monkeypatch.setattr(split, "_SPLIT_LUA", lua)

    assert split.layer_split(name, "middle") == {"exact": False, "why": split.MISMATCH}


def test_the_self_check_compares_with_the_picture_the_stage_shows(request):
    """`stage` is the stage's own picture (the studio gives its preview cache): one that
    differs by a single level in one pixel makes the split not exact."""
    name = three_layers(request)
    rendered = stage(name)
    off = rendered.copy()
    off.putpixel((0, 0), (254, 0, 0, 255))
    png = Path(scratch_folder()) / "split_stage_test.png"
    try:
        rendered.save(png)
        same = png.read_bytes()
        off.save(png)
        differs = png.read_bytes()
    finally:
        png.unlink()

    assert split.layer_split(name, "middle", stage=lambda: same)["exact"] is True
    assert split.layer_split(name, "middle", stage=lambda: differs) == {"exact": False,
                                                                        "why": split.MISMATCH}


def test_without_a_stage_given_it_is_rendered_as_the_preview_route_renders_it(request, monkeypatch):
    from aseprite_mcp.tools import inspect as inspect_tools

    name = three_layers(request)
    real, asked = inspect_tools.render_preview, []

    def preview(filename, frame=1, scale=8, **kw):
        asked.append((filename, frame, scale, kw))
        return real(filename, frame=frame, scale=scale, **kw)

    monkeypatch.setattr(inspect_tools, "render_preview", preview)

    assert split.layer_split(name, "middle")["exact"] is True
    assert asked == [(name, 1, 1, {})]
    asked.clear()
    assert split.layer_split(name, "middle", check=False)["exact"] is True
    assert asked == [], "no stage without the self-check"


def test_a_hidden_layer_stays_hidden_in_every_picture(request):
    name = three_layers(request)
    layers.add_layer(name, "hidden", visible=False)
    drawing.draw_rectangle(name, 0, 0, 8, 8, "#ffffff", filled=True, layer="hidden")
    layers.set_layer_properties(name, "bottom", visible=False)

    got = split.layer_split(name, "middle")

    assert got["exact"] is True
    assert set(picture(got, "below").getdata()) == {NONE}
    assert at(got, "above", 0, 0) == NONE and at(got, "above", 5, 5) == BLUE


def test_a_frame_other_than_the_first_and_a_linked_cel_split_that_frame(request):
    name = three_layers(request)
    frames.add_frame(name, copy_from=1)
    cels.link_cels(name, "middle", [1, 2])                  # one image on both frames
    drawing.draw_rectangle(name, 0, 0, 2, 2, "#00ff00", filled=True, layer="bottom", frame=2)
    cels.delete_cel(name, "top", 2)

    got = split.layer_split(name, "middle", 2)

    assert at(got, "below", 0, 0) == GREEN and at(got, "below", 5, 5) == RED
    assert at(got, "own", 3, 3) == GREEN
    assert got["above"] == [], "the top layer has no cel on frame 2"
    assert composed(got) == shown(name, 2)


def test_a_layer_in_a_group_splits_against_the_layers_inside_and_outside_the_group(request):
    name = three_layers(request)
    layers.add_group_layer(name, "folder")
    layers.add_layer(name, "inner", group="folder")
    drawing.draw_rectangle(name, 0, 0, 1, 1, "#00ff00", filled=True, layer="inner")
    layers.add_layer(name, "over")
    drawing.draw_rectangle(name, 7, 0, 1, 1, "#0000ff", filled=True, layer="over")

    inner = split.layer_split(name, "inner")
    middle = split.layer_split(name, "middle")

    assert inner["exact"] is True
    assert at(inner, "below", 5, 5) == BLUE and at(inner, "below", 0, 0) == RED
    assert at(inner, "own", 0, 0) == GREEN and at(inner, "above", 7, 0) == BLUE
    assert [layer.getpixel((0, 0)) for layer in above(middle)] == [NONE, GREEN, NONE], \
        "top, the grouped layer, over: each above the middle, in order"
    assert composed(middle) == shown(name)


def test_a_layer_in_a_hidden_group_is_hidden_and_keeps_the_checker(request):
    name = three_layers(request)
    layers.add_group_layer(name, "folder")
    layers.add_layer(name, "inner", group="folder")
    layers.set_layer_properties(name, "folder", visible=False)

    assert split.layer_split(name, "inner") == {"exact": False, "why": split.HIDDEN}


@pytest.mark.parametrize("mode", ["indexed", "grayscale"])
def test_indexed_and_grayscale_sprites_split_to_colour_pictures(request, mode):
    name = three_layers(request, mode=mode)

    got = split.layer_split(name, "middle")

    assert got["exact"] is True
    full = composed(got)
    assert full == shown(name)
    assert len({full[0], full[3 * 8 + 3], full[5 * 8 + 5]}) == 3
    if mode == "grayscale":
        assert len(set(full[3 * 8 + 3][:3])) == 1, "grey"


def indexed_with_a_translucent_layer(request, top: int = 255, cel: int | None = None) -> str:
    """The review's sprite: indexed, palette black, red, green, blue, yellow, index 3 (blue)
    transparent. Layer 1 all red; "mid" a green block with a transparent and a black one in
    it; "top" a yellow bar at x 3 to 4, at opacity `top`; `cel`, the mid cel's opacity."""
    name = canvas(request, mode="indexed")
    for index, colour in enumerate(["#000000", "#ff0000", "#00ff00", "#0000ff", "#ffff00"]):
        palette.set_palette_color(name, index, colour)
    palette.set_transparent_color(name, 3)
    drawing.draw_rectangle(name, 0, 0, 8, 8, "index:1", filled=True, layer="Layer 1")
    layers.add_layer(name, "mid")
    drawing.draw_rectangle(name, 1, 1, 5, 5, "index:2", filled=True, layer="mid")
    drawing.draw_rectangle(name, 2, 2, 2, 2, "index:3", filled=True, layer="mid")
    drawing.draw_rectangle(name, 4, 4, 2, 2, "index:0", filled=True, layer="mid")
    layers.add_layer(name, "top", opacity=top)
    drawing.draw_rectangle(name, 3, 0, 2, 8, "index:4", filled=True, layer="top")
    if cel is not None:
        cels.set_cel_opacity(name, "mid", 1, cel)
    return name


@pytest.mark.parametrize("top, cel", [(128, None), (255, 100)])
def test_an_indexed_sprite_whose_stage_does_not_draw_a_translucent_layer_so_is_not_exact(
        request, top, cel):
    """The stage's render of an indexed sprite does not apply a layer's or a cel's opacity
    below 255 (measured: the yellow bar at opacity 128 shows as full yellow), so no split of
    any of its layers puts back what it shows."""
    name = indexed_with_a_translucent_layer(request, top, cel)

    for layer in ("Layer 1", "mid", "top"):
        assert split.layer_split(name, layer) == {"exact": False, "why": split.MISMATCH}, layer


def test_an_indexed_sprite_at_full_opacity_is_exact(request):
    name = indexed_with_a_translucent_layer(request)

    for layer in ("Layer 1", "mid", "top"):
        got = split.layer_split(name, layer)
        assert got["exact"] is True, layer
        assert composed(got) == shown(name), layer


def test_a_grayscale_sprite_with_translucent_layers_and_pixels_is_exact(request):
    name = three_layers(request, mode="grayscale")
    layers.set_layer_properties(name, "middle", opacity=128)
    cels.set_cel_opacity(name, "middle", 1, 201)
    drawing.draw_pixels(name, [{"x": 2, "y": 2}, {"x": 5, "y": 5}], color="#80808040", layer="middle")
    drawing.draw_pixels(name, [{"x": 5, "y": 5}, {"x": 0, "y": 0}], color="#ffffff90", layer="top")

    for layer in ("bottom", "middle", "top"):
        got = split.layer_split(name, layer)
        assert got["exact"] is True, layer
        assert composed(got) == shown(name), layer


def test_the_background_layer_splits_as_the_bottom_of_the_stack(request):
    name = canvas(request)
    drawing.draw_rectangle(name, 0, 0, 8, 8, "#ff0000", filled=True)
    sprite.convert_layer_to_background(name, "Layer 1")
    layers.add_layer(name, "top")
    drawing.draw_rectangle(name, 4, 4, 4, 4, "#0000ff", filled=True, layer="top")

    background = split.layer_split(name, "Background")
    top = split.layer_split(name, "top")

    assert background["exact"] is True and at(background, "own", 1, 1) == RED
    assert at(top, "below", 5, 5) == RED and at(top, "own", 5, 5) == BLUE
    assert composed(background) == composed(top) == shown(name)


@pytest.mark.parametrize("change, why", [
    ("hidden", split.HIDDEN),
    ("blend", split.BLEND),
    ("blend above", split.BLEND),
    ("z-index", split.Z_INDEX),
])
def test_a_stack_the_split_cannot_reproduce_is_not_exact_and_sends_no_pictures(request, change, why):
    name = three_layers(request)
    if change == "hidden":
        layers.set_layer_properties(name, "middle", visible=False)
    if change == "blend":
        layers.set_layer_properties(name, "middle", blend_mode="multiply")
    if change == "blend above":
        layers.set_layer_properties(name, "top", blend_mode="screen")
    if change == "z-index":
        cels.set_cel_z_index(name, "bottom", 1, 1)

    assert split.layer_split(name, "middle") == {"exact": False, "why": why}


def test_a_blend_mode_below_the_layer_is_drawn_into_the_picture_below_and_stays_exact(request):
    name = three_layers(request)
    layers.add_layer(name, "lowest")
    layers.move_layer(name, "lowest", 1)
    layers.set_layer_properties(name, "bottom", blend_mode="multiply")

    got = split.layer_split(name, "middle")
    assert got["exact"] is True
    assert composed(got) == shown(name)


def test_a_hidden_blend_mode_above_does_not_count(request):
    name = three_layers(request)
    layers.set_layer_properties(name, "top", blend_mode="screen", visible=False)

    assert split.layer_split(name, "middle")["exact"] is True


def test_a_tilemap_layer_lifted_is_not_exact_and_one_elsewhere_is_checked(request):
    name = three_layers(request, width=16, height=16)
    tilemap.create_tilemap_layer(name, "tiles", tile_width=8, tile_height=8)
    tilemap.add_tile(name, "tiles", color="#00ff00")
    tilemap.fill_tilemap(name, "tiles", 1)

    assert split.layer_split(name, "tiles") == {"exact": False, "why": split.TILEMAP}
    got = split.layer_split(name, "middle")
    if got["exact"]:
        assert composed(got) == shown(name)
        drawn = {at(got, "below", 0, 0)} | {layer.getpixel((0, 0)) for layer in above(got)}
        assert GREEN in drawn, "the tiles are drawn"
    else:
        assert got == {"exact": False, "why": split.MISMATCH}


def real_reference_layer(name: str, below: str) -> None:
    """An Aseprite reference layer, yellow, put below `below`. `add_reference_layer` makes
    an ordinary locked layer at half opacity; this is the editor's own kind, which no
    render shows."""
    run_lua("""
    local spr = open_sprite(ARG.src)
    app.command.NewLayer{ reference = true }
    local lyr = app.layer
    lyr.name = "real reference"
    local img = Image(spr.width, spr.height, ColorMode.RGB)
    img:clear(Color{ r = 255, g = 255, b = 0, a = 255 })
    spr:newCel(lyr, 1, img, Point(0, 0))
    lyr.stackIndex = find_layer(spr, ARG.below).stackIndex
    if not lyr.isReference then error("not a reference layer", 0) end
    save_sprite(spr)
    """, {"src": lua_path(resolve_path(name)), "below": below})


@pytest.mark.parametrize("where", ["bottom", "top"])
def test_a_reference_layer_below_or_above_is_exact_only_where_it_equals_the_stage(request, where):
    name = three_layers(request)
    real_reference_layer(name, where)

    got = split.layer_split(name, "middle")

    if got["exact"]:
        assert composed(got) == shown(name)
        assert (255, 255, 0, 255) not in set(composed(got))
    else:
        assert got == {"exact": False, "why": split.MISMATCH}


def test_a_reference_layer_lifted_from_is_not_exact(request):
    name = three_layers(request)
    real_reference_layer(name, "top")

    assert split.layer_split(name, "real reference") == {"exact": False, "why": split.REFERENCE}


def test_the_tools_reference_layer_is_an_ordinary_layer_and_splits_as_one(request):
    name = three_layers(request)
    source = config.workspace() / "split" / f"{request.node.name}_ref.png"
    Image.new("RGBA", (8, 8), (255, 255, 0, 255)).save(source)
    reference.add_reference_layer(name, str(source.relative_to(config.workspace())))

    got = split.layer_split(name, "middle")

    assert got["exact"] is True
    assert (255, 255, 0, 128) in {layer.getpixel((0, 0)) for layer in above(got)}
    assert composed(got) == shown(name)


def test_more_layers_above_than_are_sent_is_not_exact(request, monkeypatch):
    name = three_layers(request)
    layers.add_layer(name, "over")
    drawing.draw_pixels(name, [{"x": 0, "y": 0}], color="#ffffff", layer="over")
    layers.add_layer(name, "empty")                         # nothing on the frame: not counted

    monkeypatch.setattr(split, "MAX_SPLIT_ABOVE", 2)
    assert split.layer_split(name, "middle")["exact"] is True
    monkeypatch.setattr(split, "MAX_SPLIT_ABOVE", 1)
    assert split.layer_split(name, "middle") == {"exact": False, "why": split.TOO_MANY}


def test_an_answer_over_the_byte_bound_is_not_exact(request, monkeypatch):
    name = three_layers(request)
    got = split.layer_split(name, "middle")
    size = len(got["below"]) + len(got["own"]) + sum(map(len, got["above"]))

    monkeypatch.setattr(split, "MAX_SPLIT_BYTES", size)
    assert split.layer_split(name, "middle")["exact"] is True
    monkeypatch.setattr(split, "MAX_SPLIT_BYTES", size - 1)
    assert split.layer_split(name, "middle") == {"exact": False, "why": split.TOO_LARGE}


def split_leftovers() -> set[Path]:
    return set(Path(scratch_folder()).glob("asemcp_split_*"))


@pytest.mark.parametrize("outcome", ["exact", "not exact", "mismatch", "refused"])
def test_the_pictures_are_rendered_to_a_temp_folder_that_is_always_deleted(request, outcome):
    name = three_layers(request)
    if outcome == "not exact":
        layers.set_layer_properties(name, "middle", visible=False)
    before = split_leftovers()

    if outcome == "refused":
        with pytest.raises(AsepriteMCPError):
            split.layer_split(name, "no such layer")
    elif outcome == "mismatch":
        blank = Image.new("RGBA", (8, 8), NONE)
        png = Path(scratch_folder()) / "split_blank_test.png"
        blank.save(png)
        data = png.read_bytes()
        png.unlink()
        assert split.layer_split(name, "middle", stage=lambda: data)["why"] == split.MISMATCH
    else:
        split.layer_split(name, "middle")

    assert split_leftovers() == before


def test_a_canvas_at_the_cap_is_split(request):
    name = canvas(request, 512, 128)                         # 65,536 pixels

    assert split.layer_split(name, "Layer 1")["exact"] is True


def no_launch(monkeypatch) -> None:
    def launched(*_args, **_kw):
        raise AssertionError("Aseprite was launched")

    monkeypatch.setattr(split, "run_lua", launched)


def test_a_canvas_over_the_cap_is_not_split_and_no_aseprite_is_launched(request, monkeypatch):
    name = canvas(request, 257, 256)
    no_launch(monkeypatch)

    assert split.layer_split(name, "Layer 1") == {"exact": False, "why": split.TOO_LARGE}


@pytest.mark.parametrize("kind", ["png", "gif", "bmp", "jpg", "tga"])
def test_an_image_file_over_the_cap_is_refused_from_its_header_without_a_launch(request, monkeypatch, kind):
    """A 2048 x 2048 picture of noise once took 11 s and sent 22 MB: the size of every file
    type the studio lists is read from its header, before anything else."""
    name = f"split/{request.node.name}.{kind}"
    path = config.workspace() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = Image.frombytes("RGB", (2048, 2048), random.Random(310).randbytes(2048 * 2048 * 3))
    noise.save(path)
    no_launch(monkeypatch)

    started = time.perf_counter()
    assert split.layer_split(name, "Layer 1") == {"exact": False, "why": split.TOO_LARGE}
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize("kind", ["png", "gif"])
def test_an_image_file_within_the_cap_splits(request, kind):
    name = f"split/{request.node.name}.{kind}"
    path = config.workspace() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 8), (255, 0, 0)).save(path)

    got = split.layer_split(name, "#1")

    assert got["exact"] is True and (got["width"], got["height"]) == (16, 8)
    assert composed(got) == shown(name)


@pytest.mark.parametrize("content", [b"", b"not a picture at all", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8])
def test_a_file_whose_size_cannot_be_read_cheaply_is_refused_without_a_launch(request, monkeypatch, content):
    name = f"split/{request.node.name.replace('[', '_').replace(']', '')}.png"
    path = config.workspace() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    no_launch(monkeypatch)

    assert split.layer_split(name, "Layer 1") == {"exact": False, "why": split.UNKNOWN_SIZE}


def test_the_self_check_catches_what_the_named_checks_miss(request, monkeypatch):
    """A blend mode above is refused by name; with that check taken out, the comparison
    with the stage still finds the pictures do not put back what it shows."""
    name = three_layers(request)
    layers.set_layer_properties(name, "top", blend_mode="difference")
    lua = split._SPLIT_LUA.replace("lyr.blendMode ~= BlendMode.NORMAL", "false")
    assert lua != split._SPLIT_LUA
    monkeypatch.setattr(split, "_SPLIT_LUA", lua)

    assert split.layer_split(name, "middle") == {"exact": False, "why": split.MISMATCH}
    assert split.layer_split(name, "middle", check=False)["exact"] is True


@pytest.mark.parametrize("layer, frame, words", [
    ("nothing", 1, "nothing"),
    ("#9", 1, "#9"),
    ("middle", 3, "frame"),
])
def test_a_layer_or_frame_that_is_not_there_is_refused(request, layer, frame, words):
    name = three_layers(request)

    with pytest.raises(AsepriteMCPError, match=words):
        split.layer_split(name, layer, frame)


def test_a_group_is_refused_because_it_holds_no_pixels(request):
    name = three_layers(request)
    layers.add_group_layer(name, "folder")

    with pytest.raises(AsepriteMCPError, match="group"):
        split.layer_split(name, "folder")


def query(name: str, layer: str = "middle", **more: str) -> dict[str, list[str]]:
    return {"file": [name], "layer": [layer], **{k: [v] for k, v in more.items()}}


def test_the_route_answers_with_the_stamp_and_refuses_a_stale_expect(request):
    name = three_layers(request)
    stamp = web._stamp(name)

    got = web._split(query(name, expect=stamp))

    assert got["exact"] is True and got["stamp"] == stamp
    with pytest.raises(web.Stale):
        web._split(query(name, expect="1-2"))


def test_the_route_judges_against_the_stage_s_own_preview_and_reuses_it(request, monkeypatch):
    """The route compares with `/api/preview`'s own PNG for the frame at scale 1, from its
    cache: the picture the stage already has costs no second render."""
    from aseprite_mcp.tools import inspect as inspect_tools

    name = three_layers(request)
    previews = web._Previews()
    real, renders = inspect_tools.render_preview, []

    def preview(*args, **kw):
        renders.append(args)
        return real(*args, **kw)

    monkeypatch.setattr(inspect_tools, "render_preview", preview)
    shown_png = previews.get({"file": [name], "frame": ["1"], "scale": ["1"]})
    assert len(renders) == 1

    got = web._split(query(name), previews)

    assert got["exact"] is True and len(renders) == 1, "the stage's picture, from the cache"
    with Image.open(io.BytesIO(shown_png)) as png:
        assert composed(got) == [p if p[3] else NONE for p in png.convert("RGBA").getdata()]


def test_the_route_refuses_a_change_made_while_it_rendered(request, monkeypatch):
    name = three_layers(request)
    real = split.layer_split

    def changed_meanwhile(*args, **kw):
        out = real(*args, **kw)
        drawing.draw_pixels(name, [{"x": 0, "y": 0}], color="#ffffff", layer="top")
        return out

    monkeypatch.setattr(split, "layer_split", changed_meanwhile)
    with pytest.raises(web.Stale):
        web._split(query(name))


@pytest.mark.parametrize("bad", [
    {"layer": ["a\nb"]},
    {"frame": ["0"]},
    {"frame": ["x"]},
    {"file": ["../outside.aseprite"]},
    {"file": ["missing.aseprite"]},
])
def test_the_route_refuses_bad_arguments(request, bad):
    name = three_layers(request)
    asked = {**query(name), **bad}

    with pytest.raises((web.Refused, ValueError, AsepriteMCPError)):
        web._split(asked)


def test_the_route_refuses_a_missing_layer(request):
    name = three_layers(request)
    with pytest.raises(web.Refused, match="layer"):
        web._split({"file": [name]})


def aseprite_renders(stacks: list, mode: str, ops: list[int], folder: Path) -> list[list[list[int]]]:
    """Each stack (below, layer, above: one RGBA pixel each) drawn as a real three-layer
    sprite, one stack a column, with the middle layer at each opacity in turn, and rendered
    by the CLI as the stage renders a frame: the pixels, by opacity, then stack."""
    run_lua(r"""
    local n, gray = #ARG.stacks, ARG.mode == "gray"
    local mode = gray and ColorMode.GRAY or ColorMode.RGB
    local function pc(p)
      if gray then return app.pixelColor.graya(p[1], p[4]) end
      return app.pixelColor.rgba(p[1], p[2], p[3], p[4])
    end
    for _, op in ipairs(ARG.ops) do
      local spr = Sprite(n, 1, mode)
      local lyrs = { spr.layers[1], spr:newLayer(), spr:newLayer() }
      for k, lyr in ipairs(lyrs) do
        local img = Image(n, 1, mode)
        img:clear()
        for i, stack in ipairs(ARG.stacks) do img:drawPixel(i - 1, 0, pc(stack[k])) end
        spr:newCel(lyr, 1, img, Point(0, 0))
      end
      lyrs[2].opacity = op
      spr:saveAs(ARG.dir .. "/blend" .. op .. ".aseprite")
      spr:close()
    end
    """, {"stacks": stacks, "ops": ops, "mode": mode, "dir": lua_path(folder)})
    out = []
    for op in ops:
        png = folder / f"blend{op}.png"
        run_cli([str(folder / f"blend{op}.aseprite"), "--frame-range", "0,0", "--save-as", str(png)])
        with Image.open(png) as made:
            out.append([list(made.convert("RGBA").getpixel((i, 0))) for i in range(len(stacks))])
    return out


def test_the_blend_fixture_is_still_what_aseprite_renders(tmp_path):
    """The page's blend is held to these numbers (test_studio_js.py); this holds the numbers
    to the Aseprite installed, so a change in how it blends fails here first."""
    fixture = json.loads(BLEND_FIXTURE.read_text(encoding="utf-8"))
    for mode in ("rgb", "gray"):
        got = aseprite_renders(fixture[mode]["stacks"], mode, fixture["ops"], tmp_path)
        want = fixture[mode]["stage"]
        for op, rows, wanted in zip(fixture["ops"], got, want, strict=True):
            for n, (pixel, expected) in enumerate(zip(rows, wanted, strict=True)):
                assert (pixel[3] == 0 and expected[3] == 0) or pixel == expected, (mode, op, n)


def test_the_python_port_of_the_blend_matches_the_fixture():
    fixture = json.loads(BLEND_FIXTURE.read_text(encoding="utf-8"))
    for mode in ("rgb", "gray"):
        for op, wanted in zip(fixture["ops"], fixture[mode]["stage"], strict=True):
            for (below, layer, top), expected in zip(fixture[mode]["stacks"], wanted, strict=True):
                out = [list(below)]
                blend(out, [layer], op)
                blend(out, [top], 255)
                assert (out[0][3] == 0 and expected[3] == 0) or out[0] == expected, (mode, op)


def test_the_split_and_its_check_are_timed(request, capsys):
    """Not a speed limit: prints the time at 64 x 64 and at the cap (256 x 256), with and
    without the self-check (which renders the stage, a second launch, unless the studio's
    preview cache has it), for the record (run with -s to see it)."""
    rows = []
    for width, height in [(64, 64), (256, 256)]:
        name = f"split/{request.node.name}_{width}.aseprite"
        sprite.create_sprite(name, width, height, overwrite=True)
        drawing.draw_rectangle(name, 0, 0, width, height, "#ff0000", filled=True)
        layers.add_layer(name, "middle", opacity=128)
        drawing.draw_rectangle(name, 1, 1, width - 2, height - 2, "#00ff0080", filled=True, layer="middle")
        layers.add_layer(name, "top")
        drawing.draw_rectangle(name, 2, 2, width // 2, height // 2, "#0000ff80", filled=True, layer="top")
        layers.add_layer(name, "veil")
        drawing.draw_rectangle(name, 0, 0, width // 2, height, "#ffffff40", filled=True, layer="veil")
        previews = web._Previews()
        previews.get({"file": [name], "frame": ["1"], "scale": ["1"]})
        def cached(n=name, p=previews):
            return p.get({"file": [n], "frame": ["1"], "scale": ["1"]})

        def run_split(n=name, **kw):
            return split.layer_split(n, "middle", **kw)

        for label, run in [("no check", lambda r=run_split: r(check=False)),
                           ("check, stage rendered", lambda r=run_split: r()),
                           ("check, stage cached", lambda r=run_split, s=cached: r(stage=s))]:
            best = min(_timed(run) for _ in range(3))
            rows.append((f"{width}x{height}", label, round(best, 3)))
    with capsys.disabled():
        print("\nsplit timing (size, how, best of 3 seconds):", rows)


def _timed(run) -> float:
    start = time.perf_counter()
    assert run()["exact"] is True
    return time.perf_counter() - start
