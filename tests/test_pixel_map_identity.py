"""`draw_pixel_map` decodes the map in Lua instead of expanding it per pixel (#254).

The old write path turned every map character into a Lua table entry, 62 to 73 bytes of
script each: a 256x256 map was a 4.26 MB script and 1.25 s, most of it spent building and
parsing that literal. The rows now travel as strings, re-encoded server-side so the Lua side
only ever reads single bytes, and are decoded with `string.byte`. Each pixel still goes
through `img_set` in the same order, so nothing a caller can observe was meant to change.

These tests hold it to that. The pure group checks that `pixelmap.encode` refuses and counts
exactly as `pixelmap.expand` does and that its rows decode back to the same pixel list, and
measures the script. The editor group draws a corpus of maps twice, once through the old
per-pixel path (rebuilt here from `pixelmap.expand` and the `draw_pixels` Lua it used, and
available to this test only) and once through the tool, and compares the raw cel contents
(palette indices on an indexed sprite, not colours), the cel bounds and every counter.
"""
from __future__ import annotations

import random

import pytest

from aseprite_mcp.core import pixelmap, runner
from aseprite_mcp.core.errors import ValidationFailed
from aseprite_mcp.core.limits import MAX_PIXEL_LIST_LENGTH
from aseprite_mcp.core.runner import run_lua
from aseprite_mcp.tools import drawing, palette, selection, sprite
from aseprite_mcp.tools.common import lua_path, parse_color, resolve_path, run_ramp_lua

BS = chr(92)
# Legend keys that are awkward to carry into a Lua string: a quote, a backslash, the two
# halves of a long-bracket close, a NUL, a newline, a non-ASCII letter and a character
# outside the Basic Multilingual Plane (four bytes in UTF-8).
AWKWARD = ['"', BS, "]", "[", "\x00", "\n", "\u00e9", "\U0001F525"]


def _decode(plan: dict) -> list[dict]:
    """What the Lua side does with an encoded plan, in Python: the pixel list it draws."""
    digit = {ch: i for i, ch in enumerate(pixelmap.CODE_ALPHABET)}
    base, cell = len(pixelmap.CODE_ALPHABET), plan["cell"]
    out = []
    for y, row in enumerate(plan["rows"]):
        for col, i in enumerate(range(0, len(row), cell)):
            code = row[i:i + cell]
            key = ord(code) if cell == 1 else 0
            if cell > 1:
                for ch in code:
                    key = key * base + digit[ch]
            if key in plan["palette"]:
                out.append({"x": col, "y": y, "color": plan["palette"][key]})
    return out


def _random_map(seed: int, symbols: list[str], width: int, height: int):
    rng = random.Random(seed)
    colours = ["#1b2b4a", "red", "#00000000", "transparent", "10,20,30", "#ff000080", None,
               "1,2,3,4", "#abc"]
    legend = {s: rng.choice(colours) for s in symbols}
    legend[symbols[0]] = "#123456"            # at least one cell draws
    rows = ["".join(rng.choice([*symbols, "."]) for _ in range(width)) for _ in range(height)]
    return rows, legend


# ------------------------------------------------------------------------- pure checks
@pytest.mark.pure
@pytest.mark.parametrize("seed", range(40))
def test_encode_describes_exactly_the_pixels_expand_does(seed):
    rng = random.Random(seed)
    pool = list("abcdefghijklmnopqrstuvwxyz0123456789#") + AWKWARD
    if seed % 5 == 0:                          # past 93 symbols: two-character codes
        pool += [chr(0x4E00 + i) for i in range(120)]
    symbols = rng.sample(pool, rng.randint(1, min(len(pool), 140)))
    rows, legend = _random_map(seed, symbols, rng.randint(1, 30), rng.randint(1, 12))
    try:
        expanded = pixelmap.expand(rows, legend)
    except ValidationFailed as refused:
        with pytest.raises(ValidationFailed) as again:
            pixelmap.encode(rows, legend)
        assert str(again.value) == str(refused)
        return
    plan = pixelmap.encode(rows, legend)
    assert _decode(plan) == expanded["pixels"]
    for key in ("width", "height", "transparent", "colors_used"):
        assert plan[key] == expanded[key], key
    assert plan["cell"] == (1 if len(set("".join(rows))) <= 93 else 2)
    assert all(ch in pixelmap.CODE_ALPHABET for row in plan["rows"] for ch in row)


@pytest.mark.pure
@pytest.mark.parametrize("rows, legend", [
    (["ab", "a"], {"a": "red", "b": "blue"}),                 # ragged
    (["a?"], {"a": "red"}),                                    # undefined character
    (["ab", "cz"], {"a": "red", "b": "red", "c": "red"}),      # undefined, second row
    ([".."], {}),                                              # draws nothing
    (["aa"], {"aa": "red"}),                                   # key not one character
    (["a"], "not a legend"),
    ([], {"a": "red"}),
    (["a" * 257] * 256, {"a": "red"}),                         # over the pixel cap
])
def test_encode_refuses_what_expand_refuses_with_the_same_words(rows, legend):
    with pytest.raises(ValidationFailed) as old:
        pixelmap.expand(rows, legend)
    with pytest.raises(ValidationFailed) as new:
        pixelmap.encode(rows, legend)
    assert str(new.value) == str(old.value)


@pytest.mark.pure
@pytest.mark.parametrize("distinct, cell", [(1, 1), (93, 1), (94, 2), (8649, 2), (8650, 3)])
def test_a_code_is_as_short_as_the_number_of_distinct_characters_allows(distinct, cell):
    symbols = [chr(0x4E00 + i) for i in range(distinct)]
    legend = dict.fromkeys(symbols, "#102030")
    width = min(distinct, 128)
    rows = ["".join(symbols[(y * width + x) % distinct] for x in range(width))
            for y in range(-(-distinct // width))]
    plan = pixelmap.encode(rows, legend)
    assert plan["cell"] == cell
    assert _decode(plan) == pixelmap.expand(rows, legend)["pixels"]


@pytest.mark.pure
def test_the_code_alphabet_needs_no_escape_in_a_lua_string():
    from aseprite_mcp.core.luagen import to_lua

    assert len(pixelmap.CODE_ALPHABET) == 93
    assert to_lua(pixelmap.CODE_ALPHABET) == '"' + pixelmap.CODE_ALPHABET + '"'


@pytest.mark.pure
def test_a_256_square_map_is_about_one_byte_of_script_per_character(monkeypatch):
    """Was 62 to 73 bytes per character (4.26 MB for this map)."""
    seen = {}

    def capture(body, args, timeout=None):
        seen["script"] = runner.assemble_script(body, args, nonce="0" * 16)
        return {"ok": True}
    monkeypatch.setattr(drawing, "run_lua", capture)
    keys = "abcdefg."
    rows = ["".join(keys[(x * 7 + y * 3 + (x * y) % 5) % 8] for x in range(256))
            for y in range(256)]
    legend = dict(zip("abcdefg", ["#1b2b4a", "#2e4a6b", "#4f7a8c", "#8fb3a6", "#d9d0a3",
                                  "#f0e8c8", "#00000000"], strict=True))
    drawing.draw_pixel_map("x.aseprite", rows, legend)
    big = len(seen["script"].encode("utf-8"))
    drawing.draw_pixel_map("x.aseprite", ["a"], legend)
    small = len(seen["script"].encode("utf-8"))
    per_char = (big - small) / (256 * 256 - 1)
    assert per_char < 1.1, per_char


# --------------------------------------------------------------- the editor identity
def _old_write(filename, rows, legend, *, x=0, y=0, layer=None, frame=1, ramp=None):
    """The write path before #254, rebuilt for this comparison and nowhere else."""
    plan = pixelmap.expand(rows, legend, int(x), int(y))
    args = {
        "src": lua_path(resolve_path(filename)), "layer": layer, "frame": int(frame),
        "color": None,
        "pixels": [{"x": p["x"], "y": p["y"], "c": parse_color(p["color"])}
                   for p in plan["pixels"]],
    }
    if ramp is None:
        result = drawing._draw(args, drawing._PIXEL_WRITE_LUA)
    else:
        args["ramp"] = [parse_color(entry) for entry in ramp]
        result = run_ramp_lua(drawing._OPEN + drawing._PIXEL_WRITE_LUA + drawing._CLOSE, args)
    result["map_width"] = plan["width"]
    result["map_height"] = plan["height"]
    result["pixels_transparent"] = plan["transparent"]
    result["colors_used"] = len(plan["colors_used"])
    return result


_RAW = """
local spr = open_sprite(ARG.src)
local cels = {}
for _, cel in ipairs(spr.cels) do
  local img = cel.image
  local h, opaque = 0, 0
  for y = 0, img.height - 1 do
    for x = 0, img.width - 1 do
      local v = img:getPixel(x, y)
      h = (h * 31 + v + 1) % 2147483647
      if v ~= 0 then opaque = opaque + 1 end
    end
  end
  cels[#cels + 1] = { layer = cel.layer.name, frame = cel.frameNumber,
                      x = cel.position.x, y = cel.position.y,
                      w = img.width, h = img.height, hash = h, nonzero = opaque }
end
RESULT = { mode = tostring(spr.colorMode), cels = cels }
"""


def _raw(name):
    """Every cel's raw contents (indices on an indexed sprite), bounds and a hash."""
    return run_lua(_RAW, {"src": lua_path(resolve_path(name))})


def _setup_rgb(name, size=(24, 16)):
    sprite.create_sprite(name, *size, overwrite=True)
    # Existing art, so a cell left alone and a cell erased differ from each other.
    drawing.draw_rectangle(name, 0, 0, size[0], size[1], "#406080", filled=True)


def _setup_indexed(name, size=(24, 16)):
    sprite.create_sprite(name, *size, color_mode="indexed", overwrite=True)
    palette.set_palette(name, ["#000000", "#ff0000", "#00ff00", "#0000ff", "#808080",
                               "#ffffff", "#123456"])
    drawing.draw_rectangle(name, 0, 0, size[0], size[1], "index:4", filled=True)


def _select(name):
    selection.select_region(name, "rect", 3, 2, 9, 7)


_LEGEND_FORMS = {"a": "#1b2b4a", "b": "#ff000080", "c": "10,200,30", "d": "10,20,30,40",
                 "e": "red", "f": "#abc", "g": "#00000000", "h": "transparent", "i": "none",
                 "j": "", "k": None, "l": "#ABCDEF", "m": "  Blue  "}
_AWKWARD_LEGEND = dict(zip(AWKWARD, ["#ff0000", "#00ff00", "#0000ff", "#ffff00", "#00ffff",
                                     "#ff00ff", "#00000000", "#ffffff"], strict=True))


def _rows(symbols, width, height, seed=0):
    rng = random.Random(seed)
    return ["".join(rng.choice(symbols) for _ in range(width)) for _ in range(height)]


CASES = {
    "legend_forms": (_setup_rgb, _rows([*_LEGEND_FORMS, "."], 20, 12), _LEGEND_FORMS, {}),
    "awkward_keys": (_setup_rgb, _rows([*AWKWARD, "."], 18, 10, 1), _AWKWARD_LEGEND, {}),
    "transparent_and_erase": (_setup_rgb, ["a.g.", "hgha", ".ag."],
                              {"a": "#ffffff", "g": "#00000000", "h": "transparent"},
                              {"x": 5, "y": 4}),
    "clips_negative_origin": (_setup_rgb, _rows(["a", "b", "."], 30, 20, 2),
                              {"a": "#ff0000", "b": "#00ff00"}, {"x": -4, "y": -3}),
    "clips_far_edge": (_setup_rgb, _rows(["a", "b"], 10, 10, 3),
                       {"a": "#ff0000", "b": "#00ff00"}, {"x": 19, "y": 11}),
    "indexed": (_setup_indexed, _rows(list("abcdeg."), 20, 14, 4),
                {"a": "index:1", "b": "#fe0101", "c": "#7f7f7f", "d": "0,0,250",
                 "e": "index:6", "g": "#00000000"}, {}),
    "selection": (lambda n: (_setup_rgb(n), _select(n)), _rows(["a", "b", "."], 24, 16, 5),
                  {"a": "#ff0000", "b": "#00000000"}, {}),
    "indexed_selection": (lambda n: (_setup_indexed(n), _select(n)),
                          _rows(["a", "b"], 24, 16, 6), {"a": "index:2", "b": "#0000ff"}, {}),
    "two_char_codes": (_setup_rgb, _rows([chr(0x4E00 + i) for i in range(120)] + ["."], 24, 16, 7),
                       {chr(0x4E00 + i): f"#{i * 2:02x}{255 - i:02x}{i:02x}" for i in range(120)},
                       {"x": -1}),
}


def _compare(request, setup, rows, legend, place, *, ramp=None):
    old, new = (f"pmid/{request.node.name}_{side}.aseprite" for side in ("old", "new"))
    for name in (old, new):
        setup(name)
    want = _old_write(old, rows, legend, ramp=ramp, **place)
    got = drawing._write_map(new, rows, legend, ramp=ramp, layer=None, frame=1,
                             x=place.get("x", 0), y=place.get("y", 0))
    for result in (want, got):
        result.pop("filename", None)
    assert got == want
    assert _raw(new) == _raw(old)
    return got


@pytest.mark.parametrize("case", list(CASES))
def test_the_decoded_map_draws_exactly_what_the_per_pixel_list_drew(request, case):
    setup, rows, legend, place = CASES[case]
    result = _compare(request, setup, rows, legend, place)
    if "selection" in case:
        assert result.get("pixels_outside_selection", 0) > 0, result
    if case.startswith("clips"):
        assert result.get("pixels_clipped", 0) > 0, result


def test_a_map_through_the_ramp_route_is_identical(request):
    ramp = palette.generate_ramp("#6b6477", steps=5, chroma=0.2)["colors"]
    legend = dict(zip("abcde", ramp, strict=True))
    _compare(request, _setup_indexed, _rows(list("abcde."), 20, 12, 8), legend, {},
             ramp=ramp)


def test_a_map_at_the_pixel_cap_is_identical(request):
    side = int(MAX_PIXEL_LIST_LENGTH ** 0.5)
    assert side * side == MAX_PIXEL_LIST_LENGTH
    rows = _rows(list("abcd"), side, side, 9)
    legend = {"a": "#102030", "b": "#405060", "c": "#708090", "d": "#a0b0c0"}
    result = _compare(request, lambda n: sprite.create_sprite(n, side, side, overwrite=True),
                      rows, legend, {})
    assert result["pixels_written"] == MAX_PIXEL_LIST_LENGTH


@pytest.mark.pure
def test_a_huge_legend_is_named_by_its_first_keys_and_its_count():
    keys = [chr(0x4E00 + i) for i in range(5_000)]
    legend = dict.fromkeys(keys, "#102030")
    for reader in (pixelmap.expand, pixelmap.encode):
        with pytest.raises(ValidationFailed) as excinfo:
            reader(["?"], legend)
        message = str(excinfo.value)
        assert len(message) < 700, len(message)
        assert "(5,000 keys in all)" in message and keys[0] in message and keys[-1] not in message


@pytest.mark.pure
def test_an_ordinary_legend_is_named_in_full_as_before():
    with pytest.raises(ValidationFailed) as excinfo:
        pixelmap.encode(["ab?"], {"a": "red", "b": "blue"})
    assert str(excinfo.value) == (
        "rows[0][2] is '?', which the legend does not define. The legend has 'ab' plus "
        "'.' for a pixel to leave alone. A character with no colour is refused rather than "
        "skipped, because a typo in a grid would otherwise paint nothing and report success.")
