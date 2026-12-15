"""A sprite written as a character grid, which is how a pixel artist thinks about one.

`get_pixels(format="map")` has always been able to hand a caller a legend and one string
per row, on the stated grounds that a 16x16 of three colours is about 3,400 characters as
rows of hex and about 350 as a map, and that "defects like a one-pixel offset are visible
in it at a glance". Nothing could hand a map back. The server could show per-pixel intent
and could not receive it, so the only way to author a figure was a list of
`{"x", "y", "color"}` dictionaries, one per pixel.

That asymmetry had a cost in the art. A caller reaching for a thousand-entry dictionary
list does not write a thousand considered pixels; it writes a formula that emits them, and
a formula produces smooth monotone surfaces. Hand-placed pixel art is the opposite: a
highlight nudged two pixels off the geometric centre, an outline that thickens on the
shadow side, three pixels clustered to imply a chip in the stone. A grid is the notation
those decisions can actually be written in.

This module is the expansion, and it is pure: no Aseprite, no MCP, no Lua. It turns a
legend and rows into the same pixel list `draw_pixels` already takes, so a map inherits
every guarantee that write path has rather than growing a second one: the selection mask
is consulted, off-canvas writes are clipped and counted, and the result says how many
pixels landed.

The shape it accepts is deliberately the shape `get_pixels(format="map")` returns, so a
read, an edit and a write round-trip. That is the point of matching it exactly rather than
inventing a tidier format.
"""
from __future__ import annotations

from .errors import SHOWN_VALUE_LIMIT, ValidationFailed
from .limits import MAX_CANVAS_DIMENSION, MAX_PIXEL_LIST_LENGTH

# The character the read side emits for a pixel with zero alpha, and the one a caller can
# rely on meaning "leave this alone" without declaring it.
TRANSPARENT_CHAR = "."
# What the read side puts in the legend against that character.
TRANSPARENT_VALUE = "transparent"


def _check_legend(legend: dict) -> dict[str, str | None]:
    """The legend as {character: colour or None}, with None meaning leave the pixel alone."""
    if not isinstance(legend, dict):
        raise ValidationFailed(
            f"legend must be a mapping of one-character symbols to colours; got "
            f"{type(legend).__name__}."
        )
    resolved: dict[str, str | None] = {TRANSPARENT_CHAR: None}
    for symbol, value in legend.items():
        if not isinstance(symbol, str) or len(symbol) != 1:
            raise ValidationFailed(
                f"legend key {symbol!r} is not a single character. A map is read one "
                "character per pixel, so every key has to be exactly one."
            )
        if value is None or (isinstance(value, str) and value.strip().lower() in
                             (TRANSPARENT_VALUE, "none", "")):
            resolved[symbol] = None
            continue
        if not isinstance(value, str):
            raise ValidationFailed(
                f"legend[{symbol!r}] is {value!r}; a legend value has to be a colour "
                f'string or "{TRANSPARENT_VALUE}".'
            )
        resolved[symbol] = value
    return resolved


# How many bad rows a refusal names one by one; past that it says how many more.
_ROWS_NAMED = 12


def _expected_width(lines: list[str]) -> tuple[int, str]:
    """The width a ragged map was meant to have, and how it was chosen, in words.

    The length most rows share. Not the sprite's width, because a map may be narrower than
    the sprite or hang off its edge on purpose; and not simply rows[0]'s, because when the
    first row is the one miscounted that would name every other row as wrong. An empty
    row never sets the width (a map has no width of 0); when two or more widths are
    shared by equally many rows, the first row in the map with one of them decides.
    Returns (0, "") when every row is empty."""
    counts: dict[int, int] = {}
    for line in lines:
        if line:
            counts[len(line)] = counts.get(len(line), 0) + 1
    if not counts:
        return 0, ""
    if len(counts) == 1:
        return next(iter(counts)), "the width of every row that is not empty"
    top = max(counts.values())
    tied = [length for length, count in counts.items() if count == top]   # in row order
    width = tied[0]
    if len(tied) > 1:
        first = next(index for index, line in enumerate(lines) if len(line) == width)
        return width, (f"the width of rows[{first}]: {len(tied)} widths are each shared by "
                       f"{top} row{'s' if top > 1 else ''}, and it is the first row with one")
    if top * 2 > len(lines):
        return width, "the width most rows have"
    return width, f"the width more rows have than any other ({top} of {len(lines)})"


def read_rows(rows) -> tuple[list[str], int, int]:
    """A character grid checked for being a grid, as `(lines, width, height)`.

    Separated from `expand` so that a second reader of this notation inherits these
    refusals rather than writing its own: `core.occlusion` reads the same shape of map but
    its legend names masses rather than colours, and the ragged-row message below is the
    one a hand-written grid actually earns. Two copies of it would be two messages, and the
    one that drifts is the one nobody is reading.
    """
    if not isinstance(rows, (list, tuple)) or not rows:
        raise ValidationFailed(
            "rows must be a non-empty list of strings, one per row of the map."
        )
    lines = []
    for index, row in enumerate(rows):
        if not isinstance(row, str):
            raise ValidationFailed(
                f"rows[{index}] is {type(row).__name__}, not a string. A map is one "
                "string per row, one character per pixel."
            )
        lines.append(row)

    width, chosen = _expected_width(lines)
    if width == 0:
        raise ValidationFailed(
            f"Every row of the map is empty ({len(lines)} row{'s' if len(lines) > 1 else ''}), "
            "so it has no width. Send one character per pixel.")
    off = [(index, len(row)) for index, row in enumerate(lines) if len(row) != width]
    if off:
        # Refused, never padded or cut: a ragged map that was silently fixed would shift
        # every pixel after the bad row. Every bad row is named with its length and which
        # way it is wrong, so the caller can fix those rows rather than recount the map.
        # Empty rows lead: a row with no pixels is a different mistake from a miscount
        # (a stray line break, a row left out), and it is the one to see first.
        empty = [index for index, length in off if not length]
        wrong = [(index, length) for index, length in off if length]
        said = []
        if empty:
            shown = ", ".join(f"rows[{i}]" for i in empty[:_ROWS_NAMED])
            extra = f" and {len(empty) - _ROWS_NAMED} more" if len(empty) > _ROWS_NAMED else ""
            said.append(f"{len(empty)} of {len(lines)} rows {'is' if len(empty) == 1 else 'are'} "
                        f"empty: {shown}{extra}.")
        said.append(f"Every row of a map must be {width} characters, {chosen}.")
        if wrong:
            named = "; ".join(
                f"rows[{index}] is {length} ({'long' if length > width else 'short'} by "
                f"{abs(length - width)})" for index, length in wrong[:_ROWS_NAMED])
            more = f"; and {len(wrong) - _ROWS_NAMED} more rows" if len(wrong) > _ROWS_NAMED else ""
            said.append(f"{len(wrong)} of {len(lines)} rows {'is' if len(wrong) == 1 else 'are'} "
                        f"not: {named}{more}.")
        raise ValidationFailed(" ".join(said) + " Fix those rows and send the map again.")

    height = len(lines)
    if width > MAX_CANVAS_DIMENSION or height > MAX_CANVAS_DIMENSION:
        raise ValidationFailed(
            f"map is {width}x{height}; the maximum is {MAX_CANVAS_DIMENSION} per axis."
        )
    return lines, width, height


def expand(rows, legend, origin_x: int = 0, origin_y: int = 0) -> dict:
    """The pixel list a character grid describes, plus what it says about itself.

    Returns `pixels` in the shape `draw_pixels` takes, with `width`, `height`, the count
    of cells deliberately left alone, and the colours actually used. Colours are passed
    through as written: parsing them is the tool layer's job, so this module stays free of
    anything that knows what a colour is.
    """
    lines, width, height = read_rows(rows)
    resolved = _check_legend(legend)
    pixels: list[dict] = []
    transparent = 0
    used: dict[str, int] = {}
    for row_index, row in enumerate(lines):
        for col_index, symbol in enumerate(row):
            if symbol not in resolved:
                raise _undefined(row_index, col_index, symbol, resolved)
            colour = resolved[symbol]
            if colour is None:
                transparent += 1
                continue
            pixels.append({"x": origin_x + col_index, "y": origin_y + row_index,
                           "color": colour})
            used[colour] = used.get(colour, 0) + 1

    _check_drawn(len(pixels), width, height, transparent)
    return {
        "pixels": pixels,
        "width": width,
        "height": height,
        "transparent": transparent,
        "colors_used": used,
    }


def _undefined(row_index: int, col_index: int, symbol: str, resolved: dict) -> ValidationFailed:
    """The refusal for a cell whose character the legend does not define."""
    known = "".join(sorted(k for k in resolved if k != TRANSPARENT_CHAR))
    return ValidationFailed(
        f"rows[{row_index}][{col_index}] is {symbol!r}, which the legend does "
        f"not define. The legend has {_keys_shown(known)} plus "
        f"{TRANSPARENT_CHAR!r} for a pixel to leave alone. A character with "
        "no colour is refused rather than skipped, because a typo in a grid "
        "would otherwise paint nothing and report success."
    )


def _keys_shown(known: str) -> str:
    """The legend's keys for a refusal: all of them as before when they fit in
    `SHOWN_VALUE_LIMIT`, otherwise the first ones that fit and how many there are."""
    text = repr(known)
    if len(text) <= SHOWN_VALUE_LIMIT:
        return text
    head = known[:SHOWN_VALUE_LIMIT]
    while len(repr(head)) > SHOWN_VALUE_LIMIT:
        head = head[:-1]
    return f"{head!r} and {len(known) - len(head):,} more ({len(known):,} keys in all)"


def _check_drawn(drawn: int, width: int, height: int, transparent: int) -> None:
    """Refuse a map that draws nothing, or more pixels than one call may."""
    if not drawn:
        raise ValidationFailed(
            f"the map is {width}x{height} and every one of its {transparent} cells is "
            "transparent, so it would draw nothing. Give it at least one colour, or do "
            "not call this."
        )
    if drawn > MAX_PIXEL_LIST_LENGTH:
        raise ValidationFailed(
            f"the map describes {drawn} pixels to draw; the maximum per call is "
            f"{MAX_PIXEL_LIST_LENGTH}. Split it into bands and draw them with an origin "
            "each."
        )


# The characters a map is re-encoded in for the Lua side: printable ASCII without the two
# that `core.luagen` escapes inside a string literal (the double quote and the backslash),
# so an encoded row costs exactly one byte per code character in the script and is read
# back with `string.byte` with no escape sequence in the way. Re-encoding is what lets a
# legend use any character at all (a quote, a backslash, a NUL, "]]", a multi-byte
# symbol such as an emoji) while the Lua side only ever sees single bytes.
CODE_ALPHABET = "".join(chr(o) for o in range(32, 127) if chr(o) not in ('"', "\\"))
_BASE = len(CODE_ALPHABET)


def encode(rows, legend) -> dict:
    """A character grid re-encoded for decoding in Lua, without one entry per pixel.

    Takes exactly what `expand` takes, refuses exactly what it refuses with the same
    message and in the same order, and reports the same counts; what differs is the
    output. Each distinct character of the map gets a code of `cell` characters from
    `CODE_ALPHABET` (one for up to 93 distinct characters, two for up to 8,649, and so on),
    and `rows` is the map rewritten in those codes. `palette` is {code value: colour}
    for the codes that draw, in the order each colour is first met reading the map row by
    row, which is the order the old per-pixel list parsed them in; a code absent from it
    is a cell left alone. For a one-character code the value is the code's byte, so the
    Lua side can index the palette with `string.byte` directly.
    """
    lines, width, height = read_rows(rows)
    resolved = _check_legend(legend)
    for row_index, row in enumerate(lines):
        if not resolved.keys() >= set(row):
            col_index, symbol = next((i, ch) for i, ch in enumerate(row) if ch not in resolved)
            raise _undefined(row_index, col_index, symbol, resolved)

    joined = "".join(lines)
    order = list(dict.fromkeys(joined))          # each character, first met first
    counts = {symbol: joined.count(symbol) for symbol in order}
    transparent = sum(counts[symbol] for symbol in order if resolved[symbol] is None)
    used: dict[str, int] = {}
    for symbol in order:
        if resolved[symbol] is not None:
            used[resolved[symbol]] = used.get(resolved[symbol], 0) + counts[symbol]
    _check_drawn(len(joined) - transparent, width, height, transparent)

    cell = 1
    while _BASE ** cell < len(order):
        cell += 1
    table: dict[int, str] = {}
    palette: dict[int, str] = {}
    for number, symbol in enumerate(order):
        digits, rest = [], number
        for _ in range(cell):
            rest, digit = divmod(rest, _BASE)
            digits.append(CODE_ALPHABET[digit])
        code = "".join(reversed(digits))
        table[ord(symbol)] = code
        if resolved[symbol] is not None:
            palette[ord(code) if cell == 1 else number] = resolved[symbol]
    return {
        "rows": [line.translate(table) for line in lines],
        "cell": cell,
        "palette": palette,
        "width": width,
        "height": height,
        "transparent": transparent,
        "colors_used": used,
    }
