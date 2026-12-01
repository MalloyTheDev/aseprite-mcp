"""The flip flags a tilemap cell carries beside its tile index.

A tilemap cell is one 32-bit value: the tile index in the low 29 bits and three flips in
the top three. Aseprite defines them in `src/doc/tile.h` (`tile_f_xflip`, `tile_f_yflip`,
`tile_f_dflip`) and exposes them to scripts as `app.pixelColor.TILE_XFLIP` and friends,
which the published API reference does not list. When drawing a cell, Aseprite swaps the
tile's x and y axes for `flip_d` and then mirrors it for `flip_x` and `flip_y`, so the
three give the tile's eight orientations: `flip_x` with `flip_d` is a quarter turn
clockwise, `flip_y` with `flip_d` a quarter turn anticlockwise.
"""

from __future__ import annotations

from collections.abc import Mapping

from .errors import ValidationFailed

FLIP_BITS = {"flip_x": 0x80000000, "flip_y": 0x40000000, "flip_d": 0x20000000}


def encode_flips(flips: Mapping[str, object]) -> int:
    """The flag bits for the `flip_x` / `flip_y` / `flip_d` keys of `flips` that are true.

    A missing or null key means no flip. Any other value that is not a boolean is refused
    rather than read for its truthiness, since the string "false" would flip the tile.
    """
    bits = 0
    for name, bit in FLIP_BITS.items():
        value = flips.get(name)
        if value is not None and not isinstance(value, bool):
            raise ValidationFailed(f"{name} must be true or false, not {value!r}.")
        if value:
            bits |= bit
    return bits


def decode_flips(bits: int) -> dict[str, bool]:
    """Which of the three flips the flag bits of a cell value set."""
    return {name: bool(bits & bit) for name, bit in FLIP_BITS.items()}
