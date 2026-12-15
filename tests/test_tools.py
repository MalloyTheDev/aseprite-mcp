"""Integration tests covering the core tool surface. Require a real Aseprite
install (skipped automatically otherwise; see conftest.py)."""

import pytest

from aseprite_mcp.tools import (
    cels,
    drawing,
    export,
    frames,
    inspect,
    layers,
    palette,
    sprite,
    tags,
    transform,
)


def test_create_and_info():
    info = sprite.create_sprite("t/a.aseprite", 16, 16, "rgb", "#1d2b53")
    assert info["width"] == 16 and info["height"] == 16
    assert info["colorMode"] == "rgb"
    again = inspect.get_sprite_info("t/a.aseprite")
    assert again["frameCount"] == 1
    assert again["layers"][0]["name"] == "Layer 1"


def test_drawing_and_pixels():
    sprite.create_sprite("t/draw.aseprite", 8, 8, "rgb")
    drawing.fill_layer("t/draw.aseprite", "#000000")
    drawing.draw_rectangle("t/draw.aseprite", 1, 1, 4, 4, "#ff0000", filled=True)
    drawing.draw_pixels("t/draw.aseprite", [{"x": 0, "y": 0, "color": "#00ff00"}])
    px = inspect.get_pixels("t/draw.aseprite", 0, 0, 8, 8)
    assert px["pixels"][0][0] == "#00ff00ff"   # the green pixel
    assert px["pixels"][2][2] == "#ff0000ff"   # inside the red rect


def test_layers():
    sprite.create_sprite("t/layers.aseprite", 8, 8, "rgb")
    layers.add_layer("t/layers.aseprite", "fg")
    info = layers.add_group_layer("t/layers.aseprite", "grp")
    names = [lyr["name"] for lyr in info["layers"]]
    assert "fg" in names and "grp" in names
    info = layers.set_layer_properties("t/layers.aseprite", "fg", opacity=100, blend_mode="multiply")
    fg = next(lyr for lyr in info["layers"] if lyr["name"] == "fg")
    assert fg["opacity"] == 100 and fg["blendMode"] == "multiply"


def test_frames_and_durations():
    sprite.create_sprite("t/anim.aseprite", 8, 8, "rgb")
    frames.add_frame("t/anim.aseprite", 100, copy_from=1)
    out = frames.add_frame("t/anim.aseprite", 100)
    assert out["frameCount"] == 3
    frames.set_all_frame_durations("t/anim.aseprite", 80)
    info = inspect.get_sprite_info("t/anim.aseprite")
    assert all(abs(f["duration"] - 0.08) < 1e-6 for f in info["frames"])


def test_tags():
    sprite.create_sprite("t/tags.aseprite", 8, 8, "rgb")
    frames.add_frame("t/tags.aseprite", 100)
    frames.add_frame("t/tags.aseprite", 100)
    info = tags.add_tag("t/tags.aseprite", "walk", 1, 3, "pingpong", "#00ff00")
    assert info["tags"][0]["name"] == "walk"
    assert info["tags"][0]["aniDir"] == "pingpong"
    info = tags.remove_tag("t/tags.aseprite", "walk")
    assert info["tags"] == []


def test_cels():
    sprite.create_sprite("t/cels.aseprite", 8, 8, "rgb")
    drawing.fill_layer("t/cels.aseprite", "#ffffff")
    frames.add_frame("t/cels.aseprite", 100)
    cels.copy_cel("t/cels.aseprite", "Layer 1", 1, 2)
    cels.set_cel_position("t/cels.aseprite", "Layer 1", 2, 2, 2)
    info = cels.get_cel("t/cels.aseprite", "Layer 1", 2)
    assert info["exists"] is True
    assert info["position"] == {"x": 2, "y": 2}


def test_palette():
    sprite.create_sprite("t/pal.aseprite", 8, 8, "indexed")
    palette.set_palette("t/pal.aseprite", ["#000000", "#ffffff", "#ff0000"])
    pal = palette.get_palette("t/pal.aseprite")
    assert pal["size"] == 3
    assert pal["colors"][2] == "#ff0000ff"


def test_transforms():
    sprite.create_sprite("t/tx.aseprite", 10, 6, "rgb")
    info = transform.rotate_sprite("t/tx.aseprite", 90)
    assert info["width"] == 6 and info["height"] == 10  # dims swap on 90deg
    transform.flip_sprite("t/tx.aseprite", "horizontal")


# ---- #288: flip_sprite moves every pixel, on every layer and frame --------------------
_FW, _FH = 7, 5          # odd and unequal, so a mirror that is off by one, or that swaps
                         # the axes, lands a pixel somewhere it can be seen not to belong


def _opaque(name, layer, frame):
    """{(x, y): "#rrggbbaa"} for the opaque pixels of one cel, in sprite coordinates."""
    rows = inspect.get_pixels(name, 0, 0, _FW, _FH, frame=frame, layer=layer)["pixels"]
    return {(x, y): px.lower() for y, row in enumerate(rows) for x, px in enumerate(row)
            if not px.lower().endswith("00")}


def _flip_fixture(name):
    """Two layers, two frames, one cel moved off the origin, no pixel on an axis of
    symmetry and no two in mirrored places."""
    sprite.create_sprite(name, _FW, _FH, "rgb", overwrite=True)
    base = inspect.get_sprite_info(name)["layers"][0]["name"]
    layers.add_layer(name, "top")
    frames.add_frame(name)
    drawing.draw_pixels(name, [{"x": 1, "y": 0, "color": "#ff0000"},
                               {"x": 5, "y": 3, "color": "#00ff00"}], layer=base, frame=1)
    drawing.draw_pixels(name, [{"x": 0, "y": 4, "color": "#0000ff"}], layer=base, frame=2)
    drawing.draw_pixels(name, [{"x": 2, "y": 1, "color": "#ffff00"}], layer="top", frame=1)
    drawing.draw_pixels(name, [{"x": 4, "y": 2, "color": "#ff00ff"}], layer="top", frame=2)
    # The top layer's frame-1 cel is moved one right and one down, so its pixel is drawn at
    # (3, 2): a flip that mirrored the cel's image but not its position would miss it.
    at = cels.get_cel(name, "top", 1)["position"]
    cels.set_cel_position(name, "top", 1, at["x"] + 1, at["y"] + 1)
    expected = {
        (base, 1): {(1, 0): "#ff0000ff", (5, 3): "#00ff00ff"},
        (base, 2): {(0, 4): "#0000ffff"},
        ("top", 1): {(3, 2): "#ffff00ff"},
        ("top", 2): {(4, 2): "#ff00ffff"},
    }
    for (layer, frame), want in expected.items():
        assert _opaque(name, layer, frame) == want, (layer, frame)
    return expected


@pytest.mark.parametrize("direction, mirror", [
    ("horizontal", lambda x, y: (_FW - 1 - x, y)),
    ("vertical", lambda x, y: (x, _FH - 1 - y)),
    ("VERTICAL", lambda x, y: (x, _FH - 1 - y)),
])
def test_flip_sprite_moves_every_pixel_to_its_mirror(direction, mirror):
    name = f"t/flip_{direction}.aseprite"
    expected = _flip_fixture(name)
    info = transform.flip_sprite(name, direction)
    assert (info["width"], info["height"]) == (_FW, _FH)
    for (layer, frame), before in expected.items():
        after = _opaque(name, layer, frame)
        assert after == {mirror(x, y): px for (x, y), px in before.items()}, (layer, frame)


def test_flipping_twice_puts_every_pixel_back():
    name = "t/flip_twice.aseprite"
    expected = _flip_fixture(name)
    for direction in ("horizontal", "vertical", "vertical", "horizontal"):
        transform.flip_sprite(name, direction)
    for (layer, frame), before in expected.items():
        assert _opaque(name, layer, frame) == before, (layer, frame)


def test_export(tmp_path):
    sprite.create_sprite("t/exp.aseprite", 8, 8, "rgb", "#123456")
    frames.add_frame("t/exp.aseprite", 100)
    out_png = str(tmp_path / "exp.png")
    out_gif = str(tmp_path / "exp.gif")
    out_sheet = str(tmp_path / "sheet.png")
    export.export_png("t/exp.aseprite", out_png, 1, 2)
    export.export_gif("t/exp.aseprite", out_gif, 1)
    export.export_spritesheet("t/exp.aseprite", out_sheet, "horizontal", 1)
    import os
    assert os.path.getsize(out_png) > 0
    assert os.path.getsize(out_gif) > 0
    assert os.path.getsize(out_sheet) > 0


def test_render_preview_returns_png():
    sprite.create_sprite("t/prev.aseprite", 8, 8, "rgb", "#abcdef")
    img = inspect.render_preview("t/prev.aseprite", 1, 4)
    assert img.data[:8] == b"\x89PNG\r\n\x1a\n"  # PNG magic number
