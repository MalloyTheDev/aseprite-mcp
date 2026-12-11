"""Pull the write calls out of recorded Aseprite Studio conversations.

Each studio conversation is saved as `.studio/conversations/c-*.json`: the user's message,
the model's text and thinking, and every tool call with its arguments and result. This
keeps only what is needed to rebuild a sprite: the prompt the person typed and the tool
calls that write, in the order they were made. Nothing the model said is kept, and no
result text (results hold absolute paths of the machine that made them), only whether
each call was refused.

    uv run --no-sync python scripts/showcase/studio/extract.py WORKSPACE/.studio/conversations

A call is dropped when it only reads (the server's own read-only annotation decides) or
when it writes a file other than the piece (the sprite sheet a model exported to look at
its own animation and imported again). Every other write is kept, and a call the
server refused is marked `"refused": true` from its recorded result: `replay.py` skips
those, so the piece is what the run made and not what today's tools would make of a call
that was refused then. `replay.py --compare` is what proves the result is the same sprite.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent

# conversation title prefix -> piece name. The prompts are the person's own words.
PIECES = {
    "Draw a 48x48 treasure chest": "chest",
    "Draw a 32x32 health potion icon as heroes/potion.aseprite": "potion",
    "Draw a 32x32 health potion icon as heroes/potion_sonnet": "potion_sonnet",
    "Draw a 32x32 health potion icon as heroes/potion_fable": "potion_fable",
    "Draw a 32x32 campfire": "campfire",
    "Draw a 32x32 knight": "knight",
    "Draw a 16x16 dungeon tileset": "dungeon",
    "Make an animated fire mage as heroes/mage_opus": "mage_opus",
    "Make an animated fire mage as heroes/mage_fable": "mage_fable",
}
# Writes to some other file than the piece: a sprite sheet exported and imported again to
# look at an animation. They cannot change the piece, and the comparison proves it.
SIDE_FILES = {"export_spritesheet", "import_image"}


def read_only_names() -> frozenset[str]:
    from aseprite_mcp.studio import toolbox

    return toolbox.read_only_names()


def extract(path: pathlib.Path, read_only: frozenset[str]) -> tuple[str, dict] | None:
    saved = json.loads(path.read_text(encoding="utf-8"))
    title = saved.get("title", "")
    piece = next((name for prefix, name in PIECES.items() if title.startswith(prefix)), None)
    if piece is None:
        return None
    events = saved["events"]
    prompt = next(e["text"] for e in events if e["type"] == "user")
    # Whether the server refused each call, from its recorded result (the text is not kept).
    refused = {e["id"] for e in events if e["type"] == "tool_result" and e.get("is_error")}
    calls = []
    for e in events:
        if e["type"] != "tool_call" or e["name"] in read_only or e["name"] in SIDE_FILES:
            continue
        call = {"name": e["name"], "input": e["input"]}
        if e["id"] in refused:
            call["refused"] = True
        calls.append(call)
    target = f"heroes/{piece}.aseprite"
    blob = json.dumps(calls)
    if re.search(r"[A-Za-z]:\\|/Users/|/home/", blob):
        raise SystemExit(f"{piece}: an absolute path in the recorded calls")
    return piece, {"piece": piece, "file": target, "prompt": prompt, "calls": calls}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("conversations", type=pathlib.Path)
    args = ap.parse_args()
    read_only = read_only_names()
    (HERE / "data").mkdir(exist_ok=True)
    for path in sorted(args.conversations.glob("c-*.json")):
        found = extract(path, read_only)
        if found is None:
            continue
        piece, data = found
        out = HERE / "data" / f"{piece}.json"
        out.write_text(json.dumps(data, indent=1, ensure_ascii=True) + "\n", encoding="utf-8",
                       newline="\n")
        print(f"{piece}: {len(data['calls'])} write calls -> {out.relative_to(HERE.parents[2])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
