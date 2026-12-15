"""Rebuild a piece Claude made in Aseprite Studio, and write its README image.

Each file in `data/` is the write calls of one recorded studio conversation, in order, with
the prompt the person typed. Replaying them through the server's own tools (the same
`toolbox.call` the studio uses) rebuilds the sprite with no model and no API key.

    export ASEPRITE_MCP_WORKSPACE=/tmp/studio-showcase
    uv run --no-sync python scripts/showcase/studio/replay.py chest
    uv run --no-sync python scripts/showcase/studio/replay.py --all --out docs/assets/showcase

    # prove it is the recorded sprite, frame by frame (needs the recorded .aseprite files)
    uv run --no-sync python scripts/showcase/studio/replay.py --all --compare RECORDED_DIR

    # the pieces drawn through the plain MCP server, from their own data folder
    uv run --no-sync python scripts/showcase/studio/replay.py --all \
        --data scripts/showcase/mcp/data --prefix mcp_ --out docs/assets/showcase

The image is `studio_<piece>.png` (one frame) or `studio_<piece>.gif` (more than one),
scaled by a whole number, nearest neighbour, to a height near DISPLAY_HEIGHT so every piece
shows at about the same size. The calls run in a workspace of their own under the one you
name (or a temporary one), never in your sprites folder.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
DISPLAY_HEIGHT = 192
# The studio pieces, and where their data is. `--data DIR` and `--prefix P` replay another
# set the same way (the pieces drawn through the plain MCP server, in ../mcp/data): its
# pieces are the data files in DIR, and its images are named <prefix><piece>.
STUDIO_PIECES = ("chest", "potion", "potion_sonnet", "potion_fable", "campfire", "knight",
                 "dungeon", "mage_opus", "mage_fable")
PIECES: tuple[str, ...] = STUDIO_PIECES
DATA = HERE / "data"
PREFIX = "studio_"


def load(piece: str) -> dict:
    return json.loads((DATA / f"{piece}.json").read_text(encoding="utf-8"))


def replay(piece: str) -> list[str]:
    """Run the recorded write calls, except the ones the recording shows as refused: those
    changed nothing then, and a later version of a tool may accept them. Returns a note for
    each one skipped."""
    from aseprite_mcp.studio import toolbox

    refused = []
    for number, call in enumerate(load(piece)["calls"], 1):
        if call.get("refused"):
            refused.append(f"call {number} {call['name']}: refused in the recording, skipped")
            continue
        outcome = toolbox.call(call["name"], call["input"])
        if outcome.is_error:
            raise SystemExit(f"{piece}: call {number} {call['name']} was kept in the recording "
                             f"but is refused now: {outcome.text[:200]!r}")
    return refused


def info(name: str) -> dict:
    from aseprite_mcp.tools import inspect

    return inspect.get_sprite_info(name)


def frame_png(name: str, frame: int, out: str) -> pathlib.Path:
    from aseprite_mcp.core import config
    from aseprite_mcp.tools import export

    export.export_png(name, out, frame=frame, scale=1, overwrite=True)
    return config.resolve(out)


def same(piece: str, rebuilt: str, recorded: str) -> tuple[bool, str]:
    """Whether two sprites are the same picture on every frame, with the same frame count,
    size, color mode, palette size, tags, layer names and frame durations."""
    from PIL import Image

    a, b = info(rebuilt), info(recorded)
    for key in ("width", "height", "frameCount", "layerCount", "colorMode", "paletteSize", "tags"):
        if a.get(key) != b.get(key):
            return False, f"{key}: replayed {a.get(key)} recorded {b.get(key)}"
    if [layer.get("name") for layer in a["layers"]] != [layer.get("name") for layer in b["layers"]]:
        return False, "layer names differ"
    if a.get("frames") != b.get("frames"):
        return False, "frame durations differ"
    for frame in range(1, a["frameCount"] + 1):
        x = Image.open(frame_png(rebuilt, frame, f"compare/{piece}_new_{frame}.png")).convert("RGBA")
        y = Image.open(frame_png(recorded, frame, f"compare/{piece}_old_{frame}.png")).convert("RGBA")
        if x.tobytes() != y.tobytes():
            differing = sum(1 for p, q in zip(x.getdata(), y.getdata(), strict=True) if p != q)
            return False, f"frame {frame}: {differing} pixels differ"
    return True, f"{a['frameCount']} frame(s) of {a['width']}x{a['height']} identical"


def write_image(piece: str, out: pathlib.Path) -> pathlib.Path:
    from aseprite_mcp.core import config
    from aseprite_mcp.tools import export

    name = f"heroes/{piece}.aseprite"
    data = info(name)
    scale = max(1, round(DISPLAY_HEIGHT / data["height"]))
    if data["frameCount"] > 1:
        made, ext = f"made/{PREFIX}{piece}.gif", ".gif"
        export.export_gif(name, made, scale=scale, overwrite=True)
    else:
        made, ext = f"made/{PREFIX}{piece}.png", ".png"
        export.export_png(name, made, scale=scale, overwrite=True)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{PREFIX}{piece}{ext}"
    shutil.copyfile(config.resolve(made), target)
    return target


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("pieces", nargs="*", metavar="PIECE")
    ap.add_argument("--all", action="store_true", help="every piece")
    ap.add_argument("--out", type=pathlib.Path, help="where the images go (default: the workspace)")
    ap.add_argument("--compare", type=pathlib.Path,
                    help="a folder of the recorded .aseprite files: check each piece is identical")
    ap.add_argument("--data", type=pathlib.Path,
                    help="folder of piece data files to replay instead of the studio's own")
    ap.add_argument("--prefix", help="image name prefix (default studio_)")
    args = ap.parse_args()
    global DATA, PREFIX, PIECES
    if args.data:
        DATA = args.data.resolve()
        PIECES = tuple(sorted(p.stem for p in DATA.glob("*.json")))
    if args.prefix is not None:
        PREFIX = args.prefix
    chosen = list(PIECES) if args.all else args.pieces
    if not chosen or any(p not in PIECES for p in chosen):
        ap.error("name pieces from: " + ", ".join(PIECES) + " (or --all)")

    # A data file is replayed with relative paths only, whatever the caller has set: a call
    # in it that names a path outside the piece's workspace is refused, not written.
    os.environ.pop("ASEPRITE_MCP_ALLOW_ABSOLUTE", None)
    given = os.environ.get("ASEPRITE_MCP_WORKSPACE")
    base = pathlib.Path(given) if given else pathlib.Path(tempfile.mkdtemp(prefix="studio-showcase-"))
    base.mkdir(parents=True, exist_ok=True)
    failed = 0
    for piece in chosen:
        work = base / f"replay-{piece}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        os.environ["ASEPRITE_MCP_WORKSPACE"] = str(work)
        refused = replay(piece)
        line = f"{piece}: replayed {len(load(piece)['calls'])} calls, {len(refused)} skipped as refused"
        if args.compare:
            shutil.copyfile(args.compare / f"{piece}.aseprite", work / "recorded.aseprite")
            ok, why = same(piece, f"heroes/{piece}.aseprite", "recorded.aseprite")
            line += f"; {'IDENTICAL' if ok else 'DIFFERENT'}: {why}"
            failed += not ok
        target = write_image(piece, args.out or work)
        print(line, f"-> {target}")
        for message in refused:
            print("   ", message)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
