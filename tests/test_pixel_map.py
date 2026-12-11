"""A sprite written as a character grid, and read back as the same one.

`get_pixels(format="map")` could always hand a caller a legend plus one string per row;
nothing could hand a map back. The server could show per-pixel intent and could not
receive it, so authoring a figure meant a list of `{"x", "y", "color"}` dictionaries, one
per pixel, and a caller facing a thousand-entry list writes a formula rather than a
thousand considered pixels.

Two groups here. The pure ones hold `core.pixelmap.expand` to refusing every way a
hand-written grid goes wrong, because the whole value of the notation is that a mistake in
it is visible and reported rather than silently painted. The editor-tier ones hold the
tool to the claim its docstring makes: that a map goes through the same write path as
`draw_pixels`, so it inherits the selection mask and the clipping counters instead of
growing a second one.
"""
from __future__ import annotations

import pytest

from aseprite_mcp.core import pixelmap
from aseprite_mcp.core.errors import ValidationFailed
from aseprite_mcp.core.limits import MAX_PIXEL_LIST_LENGTH
from aseprite_mcp.tools import drawing, inspect, selection, sprite

FACE = [
    "....aaaa....",
    "..aabbbbaa..",
    ".abbbccbbba.",
    ".abbccccbba.",
    ".abbbccbbba.",
    "..aabbbbaa..",
    "....aaaa....",
    "............",
]
LEGEND = {"a": "#1b2b4a", "b": "#4a7ab0", "c": "#dff2ff"}


# ----------------------------------------------------------------- the pure expansion
@pytest.mark.pure
def test_a_map_expands_to_the_pixels_it_describes():
    plan = pixelmap.expand(FACE, LEGEND)
    assert plan["width"] == 12
    assert plan["height"] == 8
    # 96 cells, 42 of them deliberately left alone.
    assert len(plan["pixels"]) + plan["transparent"] == 96
    assert plan["transparent"] == 42
    assert set(plan["colors_used"]) == set(LEGEND.values())
    assert plan["pixels"][0] == {"x": 4, "y": 0, "color": "#1b2b4a"}


@pytest.mark.pure
def test_the_origin_moves_the_whole_map():
    plan = pixelmap.expand(FACE, LEGEND, 10, 7)
    assert plan["pixels"][0] == {"x": 14, "y": 7, "color": "#1b2b4a"}
    assert min(p["x"] for p in plan["pixels"]) == 11
    assert min(p["y"] for p in plan["pixels"]) == 7


@pytest.mark.pure
def test_a_ragged_map_is_refused_and_says_which_row():
    """Padding a short row would shift every pixel after it, which is the one failure a
    hand-written grid actually makes and the one it must not be forgiven."""
    rows = ["aaa", "aa", "aaa"]
    said = r"must be 3 characters.*rows\[1\] is 2 \(short by 1\)"
    with pytest.raises(ValidationFailed, match=said):
        pixelmap.expand(rows, {"a": "red"})


@pytest.mark.pure
def test_a_ragged_map_names_every_bad_row_and_which_way_it_is_wrong():
    """The live case: one row a character too long. Every bad row is named with its length
    and direction, so fixing it costs those rows and not a recount of the whole map."""
    rows = ["a" * 48] * 7 + ["a" * 49] + ["a" * 48] * 3 + ["a" * 46]
    with pytest.raises(ValidationFailed) as caught:
        pixelmap.expand(rows, {"a": "red"})
    message = str(caught.value)
    assert "must be 48 characters" in message
    assert "2 of 12 rows" in message
    assert "rows[7] is 49 (long by 1)" in message and "rows[11] is 46 (short by 2)" in message


@pytest.mark.pure
def test_a_miscounted_first_row_does_not_make_every_other_row_wrong():
    rows = ["aaaa", "aaa", "aaa", "aaa"]
    with pytest.raises(ValidationFailed) as caught:
        pixelmap.expand(rows, {"a": "red"})
    message = str(caught.value)
    assert "must be 3 characters" in message and "rows[0] is 4 (long by 1)" in message
    assert "1 of 4 rows" in message


def _refusal(rows) -> str:
    with pytest.raises(ValidationFailed) as caught:
        pixelmap.expand(rows, {"a": "red", "b": "blue", "c": "green"})
    return str(caught.value)


@pytest.mark.pure
def test_empty_rows_are_named_as_empty_and_never_set_the_width():
    """["abc", "", ""] once said "rows[0] is empty": the empty rows outnumbered the real
    one and set the width to 0. An empty row is a row missing its pixels, not a width."""
    message = _refusal(["abc", "", ""])
    assert message.startswith("2 of 3 rows are empty: rows[1], rows[2]."), "empty rows lead"
    assert "must be 3 characters, the width of every row that is not empty" in message
    assert "rows[0]" not in message and "1 of 3" not in message
    assert "most rows" not in message, "one row of three is not most"
    mixed = _refusal(["abc", "", "ab", "abc"])
    assert mixed.startswith("1 of 4 rows is empty: rows[1].")
    assert "1 of 4 rows is not: rows[2] is 2 (short by 1)" in mixed


@pytest.mark.pure
def test_a_map_of_only_empty_rows_says_so():
    message = _refusal(["", "", ""])
    assert message.startswith("Every row of the map is empty (3 rows)")


@pytest.mark.pure
@pytest.mark.parametrize("rows, width, chosen", [
    (["aaa", "aaa", "aa"], 3, "the width most rows have"),
    (["aaa", "aaa", "aa", "a", "aaaa"], 3, "the width more rows have than any other (2 of 5)"),
    # A tie: two widths shared by two rows each. The first row with either decides,
    # whichever of the tied widths it has, and the message says that is how.
    (["aa", "aaa", "aaa", "aa"], 2, "the width of rows[0]: 2 widths are each shared by 2 rows"),
    (["aaa", "aa", "aa", "aaa"], 3, "the width of rows[0]: 2 widths are each shared by 2 rows"),
    (["", "aa", "aaa"], 2, "the width of rows[1]: 2 widths are each shared by 1 row,"),
])
def test_the_width_is_chosen_by_a_stated_rule_and_worded_truthfully(rows, width, chosen):
    message = _refusal(rows)
    assert f"must be {width} characters, {chosen}" in message, message


@pytest.mark.pure
def test_a_very_ragged_map_names_a_bounded_number_of_rows():
    rows = ["aa"] * 30 + ["a"] * 20 + ["aa"] * 5
    with pytest.raises(ValidationFailed) as caught:
        pixelmap.expand(rows, {"a": "red"})
    message = str(caught.value)
    assert message.count("short by 1") == 12 and "and 8 more rows" in message
    assert len(message) < 800


@pytest.mark.pure
def test_a_character_the_legend_does_not_define_is_refused_not_skipped():
    """The whole point of the notation is that a typo is reported. Skipping an unknown
    character would paint nothing there and still return success, which is the failure
    this project treats as worse than an error."""
    rows = ["aaa", "abq", "aaa"]
    with pytest.raises(ValidationFailed) as caught:
        pixelmap.expand(rows, {"a": "red", "b": "blue"})
    message = str(caught.value)
    assert "rows[1][2] is 'q'" in message, message
    assert "'ab'" in message, message


@pytest.mark.pure
def test_a_dot_means_leave_it_alone_without_being_declared():
    plan = pixelmap.expand(["a.a"], {"a": "red"})
    assert [p["x"] for p in plan["pixels"]] == [0, 2]
    assert plan["transparent"] == 1


@pytest.mark.pure
def test_the_word_transparent_says_the_same_for_any_character():
    """Which is what `get_pixels(format="map")` emits in its legend, so its output is
    valid input here."""
    plan = pixelmap.expand(["axa"], {"a": "red", "x": "transparent"})
    assert plan["transparent"] == 1
    assert len(plan["pixels"]) == 2


@pytest.mark.pure
def test_a_map_that_would_draw_nothing_is_refused():
    with pytest.raises(ValidationFailed, match=r"every one of its 6 cells is transparent"):
        pixelmap.expand(["...", "..."], {"a": "red"})


@pytest.mark.pure
def test_a_legend_key_has_to_be_one_character():
    with pytest.raises(ValidationFailed, match=r"is not a single character"):
        pixelmap.expand(["ab"], {"ab": "red"})


@pytest.mark.pure
@pytest.mark.parametrize("rows", [[], "aaa", [123], ["a", 7]])
def test_rows_has_to_be_a_list_of_strings(rows):
    with pytest.raises(ValidationFailed):
        pixelmap.expand(rows, {"a": "red"})


@pytest.mark.pure
def test_a_map_past_the_pixel_cap_is_refused_before_anything_is_drawn():
    side = 300  # 90,000 cells, past the 65,536 per-call cap
    rows = ["a" * side] * side
    with pytest.raises(ValidationFailed, match=rf"maximum per call is {MAX_PIXEL_LIST_LENGTH}"):
        pixelmap.expand(rows, {"a": "red"})


# ------------------------------------------------------------------- the editor tier
@pytest.fixture
def canvas(request):
    name = f"map_{request.node.name.replace('[', '_').replace(']', '')}.aseprite"
    sprite.create_sprite(name, 12, 8, overwrite=True)
    return name


def test_a_map_draws_what_it_says(canvas):
    result = drawing.draw_pixel_map(canvas, FACE, LEGEND)
    assert result["pixels_written"] == 54
    assert result["pixels_transparent"] == 42
    assert result["map_width"] == 12 and result["map_height"] == 8
    back = inspect.get_pixels(canvas, 0, 0, 12, 8)["pixels"]
    for y, row in enumerate(FACE):
        for x, symbol in enumerate(row):
            got = back[y][x]
            if symbol == ".":
                assert got[7:9] == "00", f"({x},{y}) should be untouched, got {got}"
            else:
                assert got[:7].lower() == LEGEND[symbol].lower(), f"({x},{y}) is {got}"


def test_a_map_read_back_is_the_same_map(canvas):
    """The round trip, which is the reason the input shape matches the output shape.

    The read side assigns its symbols in first-seen order, so a map whose own symbols are
    already in that order comes back character for character. That is what makes a read,
    an edit and a write a usable loop rather than a format conversion.
    """
    drawing.draw_pixel_map(canvas, FACE, LEGEND)
    out = inspect.get_pixels(canvas, 0, 0, 12, 8, format="map")
    assert out["rows"] == FACE, "\n".join(out["rows"])
    assert out["legend"]["."] == "transparent"
    assert {s: c[:7] for s, c in out["legend"].items() if s != "."} == LEGEND


def test_a_map_honours_an_active_selection(canvas):
    """The claim the docstring makes, tested rather than asserted: a map goes through the
    same `img_set` as `draw_pixels`, so the mask is consulted and the refusal is counted.
    A second write path would have had to reimplement that and would have forgotten."""
    selection.select_region(canvas, "rect", x=0, y=0, width=6, height=8)
    result = drawing.draw_pixel_map(canvas, FACE, LEGEND)
    assert result["selection_applied"] is True, result
    assert result["pixels_outside_selection"] > 0, result
    right = inspect.get_pixels(canvas, 6, 0, 6, 8)["pixels"]
    painted = [px for row in right for px in row if px[7:9] != "00"]
    assert not painted, f"the mask was ignored on the right half: {painted[:4]}"


def test_transparent_cells_leave_what_was_there(canvas):
    """So a map can be stamped over existing art, which is the common case."""
    drawing.draw_rectangle(canvas, 0, 0, 12, 8, "#102030", filled=True)
    drawing.draw_pixel_map(canvas, ["..a..", "..a.."], {"a": "#ff0000"}, x=3, y=3)
    back = inspect.get_pixels(canvas, 0, 0, 12, 8)["pixels"]
    assert back[3][5][:7].lower() == "#ff0000"
    assert back[3][3][:7].lower() == "#102030", "a transparent cell erased the art under it"


def test_a_zero_alpha_colour_in_the_legend_erases(canvas):
    """The way to erase in a map: "transparent" leaves a pixel alone, "#00000000" sets it
    to transparent, in the same write as the colours around it."""
    drawing.draw_rectangle(canvas, 0, 0, 12, 8, "#102030", filled=True)
    legend = {"a": "#ff0000", "x": "#00000000", "t": "transparent"}
    drawing.draw_pixel_map(canvas, ["axt"], legend, x=2, y=2)
    back = inspect.get_pixels(canvas, 0, 0, 12, 8)["pixels"]
    assert back[2][2][:7].lower() == "#ff0000"
    assert back[2][3][7:9] == "00", "the zero-alpha cell should be erased"
    assert back[2][4][:7].lower() == "#102030", "a transparent cell is left alone"


@pytest.mark.pure
def test_a_zero_alpha_colour_is_a_pixel_to_write_not_one_to_skip():
    plan = pixelmap.expand(["ax."], {"a": "red", "x": "#00000000"})
    assert [p["color"] for p in plan["pixels"]] == ["red", "#00000000"] and plan["transparent"] == 1


@pytest.mark.pure
def test_the_description_opens_by_asking_for_rows_of_one_width():
    opening = " ".join(drawing.draw_pixel_map.__doc__.split("\n\n")[0].split())
    assert "Every row must be exactly as long as the others" in opening
    assert "count each row's characters before sending" in opening


@pytest.mark.pure
def test_the_description_says_how_to_erase_before_anything_else():
    first = drawing.draw_pixel_map.__doc__.split("Args:")[0]
    assert "left alone, not erased" in " ".join(first.split())
    assert "#00000000" in first and "clear_layer" in first


def test_a_map_hanging_off_the_canvas_clips_and_counts(canvas):
    """`img_set` does the clipping, so the counter is the one every other write reports."""
    result = drawing.draw_pixel_map(canvas, ["aaaa", "aaaa"], {"a": "#00ff00"}, x=10, y=6)
    assert result["pixels_clipped"] > 0, result
    assert result["pixels_written"] < 8, result


# ---------------------------------------------------- a legend kept between two reads
RED, BLUE, GREEN = "#ff0000ff", "#0000ffff", "#00ff00ff"


def _read(*rows: list[str]) -> dict:
    return {"x": 0, "y": 0, "width": len(rows[0]), "height": len(rows), "frame": 1,
            "pixels": [list(r) for r in rows]}


@pytest.mark.pure
def test_without_a_legend_the_map_is_what_it_always_was():
    """Pinned to the exact shape and key order, since callers diff these results."""
    result = _read([RED, "#00000000", BLUE], [BLUE, RED, RED])
    out = inspect._as_map(dict(result))
    assert out == {"x": 0, "y": 0, "width": 3, "height": 2, "frame": 1,
                   "legend": {"a": RED, "b": BLUE, ".": "transparent"},
                   "rows": ["a.b", "baa"]}
    assert list(out) == ["x", "y", "width", "height", "frame", "legend", "rows"]
    assert inspect._as_map(dict(result), {}) == out


@pytest.mark.pure
def test_a_given_legend_keeps_its_symbols_and_new_colours_take_unused_ones():
    kept = inspect._given_legend({"a": "#0000FF", "b": "#ff0000ff", ".": "transparent"})
    out = inspect._as_map(_read([GREEN, RED, BLUE]), kept)
    assert out["rows"] == ["cba"]
    assert out["legend"] == {"a": BLUE, "b": RED, "c": GREEN, ".": "transparent"}


@pytest.mark.pure
def test_a_symbol_the_legend_took_out_of_order_is_not_handed_out_again():
    kept = inspect._given_legend({"a": BLUE, "c": RED})
    out = inspect._as_map(_read([GREEN, "#123456ff"]), kept)
    assert out["rows"] == ["bd"]


@pytest.mark.pure
def test_two_reads_with_the_returned_legend_agree_on_every_colour():
    first = inspect._as_map(_read([RED, BLUE]))
    second = inspect._as_map(_read([BLUE, GREEN, RED]), inspect._given_legend(first["legend"]))
    assert second["rows"] == ["bca"]
    assert {c: s for s, c in second["legend"].items()}[RED] == "a"


@pytest.mark.pure
def test_more_colours_than_symbols_falls_back_to_rows_and_says_why():
    colours = [f"#{i:06x}ff" for i in range(63)]
    result = _read(colours)
    out = inspect._as_map(dict(result))
    assert out["pixels"] == result["pixels"] and "rows" not in out
    assert "62 symbols" in out["note"]
    full = {s: f"#{i + 100:06x}" for i, s in enumerate(inspect._MAP_SYMBOLS)}
    out = inspect._as_map(_read([RED]), inspect._given_legend(full))
    assert "note" in out and out["pixels"] == [[RED]]


@pytest.mark.pure
@pytest.mark.parametrize(("legend", "says"), [
    ("abc", "an object"),
    ({"ab": RED}, "single"),
    ({"%": RED}, "single"),
    ({".": RED}, "single"),
    ({"a": "red"}, "#RRGGBB"),
    ({"a": 5}, "#RRGGBB"),
    ({"a": "#ff000000"}, "transparent"),
    ({"a": RED, "b": "#FF0000"}, "two symbols"),
])
def test_a_legend_that_would_make_the_map_ambiguous_is_refused(legend, says):
    with pytest.raises(ValidationFailed, match=says):
        inspect._given_legend(legend)
    with pytest.raises(ValidationFailed, match=says):
        inspect.get_pixels("never-opened.aseprite", format="map", legend=legend)


@pytest.mark.pure
def test_a_legend_is_refused_with_rows():
    with pytest.raises(ValidationFailed, match="only with format"):
        inspect.get_pixels("never-opened.aseprite", legend={"a": RED})


def test_a_legend_carried_between_two_regions_keeps_each_colour_s_symbol(canvas):
    drawing.draw_pixel_map(canvas, ["rb", "gr"], {"r": RED, "b": BLUE, "g": GREEN})
    first = inspect.get_pixels(canvas, 0, 0, 2, 1, format="map")
    assert first["rows"] == ["ab"]
    second = inspect.get_pixels(canvas, 0, 1, 2, 1, format="map", legend=first["legend"])
    assert second["rows"] == ["ca"]
    assert second["legend"] == {"a": RED, "b": BLUE, "c": GREEN, ".": "transparent"}
