"""What an Aseprite file says about itself in its first fourteen bytes.

The header gives the canvas and the frame count without launching Aseprite. That lets a
tool which hands a file to the command line refuse an impossible request before the
launch, and answer a question it used to launch Aseprite to ask: an export learned a
sprite's frame count by running a script, then ran the export.

Layout (Aseprite's file-format spec, and checked against files this server wrote): a
DWORD file size, the WORD magic number 0xA5E0, then the frame count, width and height as
WORDs, all little-endian.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import NamedTuple

_MAGIC = 0xA5E0
_HEAD = struct.Struct("<IHHHH")


class AseHeader(NamedTuple):
    width: int
    height: int
    frames: int


def read_header(path: str | Path) -> AseHeader | None:
    """The canvas and frame count of an .aseprite / .ase file.

    None when `path` cannot be read or is not one (a PNG, a truncated file), in which
    case no claim is made and the caller falls back to whatever it did before.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(_HEAD.size)
    except OSError:
        return None
    if len(head) < _HEAD.size:
        return None
    _size, magic, frames, width, height = _HEAD.unpack(head)
    if magic != _MAGIC:
        return None
    return AseHeader(width=width, height=height, frames=frames)


# After the 128-byte header, each frame is a 16-byte frame header (DWORD size, WORD magic
# 0xF1FA, WORD old chunk count, WORD duration, two reserved bytes, DWORD chunk count, the
# old count standing when it is 0) followed by its chunks, each a DWORD size (its own six
# header bytes included) and a WORD type. A cel chunk (0x2005) starts with its layer
# index, x and y as WORDs, then its opacity as a BYTE.
_FILE_HEADER = 128
_FRAME = struct.Struct("<IHHHHI")
_FRAME_MAGIC = 0xF1FA
_CHUNK = struct.Struct("<IH")
_CEL = 0x2005
_CEL_OPACITY_AT = 6


def lowest_cel_opacity(path: str | Path) -> int | None:
    """The lowest opacity of any cel in the file, 255 when it has no cel.

    None when the file cannot be read, is shorter than its header says, or does not walk
    as the layout says: the answer backs a claim that the flattened picture equals the
    cels' own pixels, so a file that does not walk cleanly makes no claim. Reads only
    frame and chunk headers.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(_HEAD.size)
            if len(head) < _HEAD.size:
                return None
            size, magic, frames, _width, _height = _HEAD.unpack(head)
            if magic != _MAGIC or fh.seek(0, 2) < size:
                return None
            lowest = 255
            at = _FILE_HEADER
            for _ in range(frames):
                fh.seek(at)
                raw = fh.read(_FRAME.size)
                if len(raw) < _FRAME.size:
                    return None
                length, fmagic, old_count, _ms, _pad, count = _FRAME.unpack(raw)
                if fmagic != _FRAME_MAGIC or length < _FRAME.size or at + length > size:
                    return None
                chunk_at, end = at + _FRAME.size, at + length
                for _ in range(count or old_count):
                    fh.seek(chunk_at)
                    # The chunk header and, for a cel, the bytes up to its opacity.
                    opacity_at = _CHUNK.size + _CEL_OPACITY_AT
                    raw = fh.read(opacity_at + 1)
                    if len(raw) < _CHUNK.size:
                        return None
                    chunk_size, kind = _CHUNK.unpack_from(raw)
                    if chunk_size < _CHUNK.size or chunk_at + chunk_size > end:
                        return None
                    if kind == _CEL:
                        if chunk_size <= opacity_at or len(raw) <= opacity_at:
                            return None
                        lowest = min(lowest, raw[opacity_at])
                    chunk_at += chunk_size
                at = end
            return lowest
    except OSError:
        return None
