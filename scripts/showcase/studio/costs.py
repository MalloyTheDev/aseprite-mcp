"""The measured costs of the recorded studio runs, worked out from the conversation files.

    uv run --no-sync python scripts/showcase/studio/costs.py \\
        WORKSPACE/.studio/conversations --sprites WORKSPACE/heroes
    uv run --no-sync python scripts/showcase/studio/costs.py ... --check docs/STUDIO_COSTS.md

Prints the tables that `docs/STUDIO_COSTS.md` shows. `--check FILE` instead fails unless
every table printed here appears in FILE exactly, so the document cannot drift from the
recordings. Everything comes from what the studio saved with each conversation: the
usage it counted request by request, the review pass's own cost, and every tool call and
result. Size and frame count are read from the header of the finished `.aseprite` file.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import struct
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from extract import PIECES  # noqa: E402

ORDER = ["chest", "potion", "campfire", "knight", "dungeon",
         "potion_sonnet", "potion_fable", "mage_opus", "mage_fable"]
MODELS = {"claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5",
          "claude-fable-5-2": "Fable 5.2"}
RESUMED = "saved under a different model or a different version"


def header(path: pathlib.Path) -> tuple[int, int, int]:
    """(width, height, frames) from an .aseprite file's 128 byte header."""
    raw = path.read_bytes()[:128]
    _size, magic, frames, width, height = struct.unpack("<IHHHH", raw[:12])
    if magic != 0xA5E0:
        raise SystemExit(f"{path}: not an Aseprite file")
    return width, height, frames


def clock(seconds: float) -> str:
    seconds = round(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def load(directory: pathlib.Path, sprites: pathlib.Path) -> dict[str, dict]:
    runs = {}
    for path in sorted(directory.glob("c-*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        title = saved.get("title", "")
        piece = next((n for prefix, n in PIECES.items() if title.startswith(prefix)), None)
        if piece is None:
            continue
        events = saved["events"]
        calls = [e for e in events if e["type"] == "tool_call"]
        results = [e for e in events if e["type"] == "tool_result"]
        resumed = any(e["type"] == "notice" and RESUMED in e["text"] for e in events)
        width, height, frames = header(sprites / f"{piece}.aseprite")
        usage = saved["usage"]
        runs[piece] = {
            "model": saved["model"], "effort": saved["effort"], "size": f"{width}x{height}",
            "frames": frames, "requests": usage["requests"], "input": usage["input_tokens"],
            "output": usage["output_tokens"], "read": usage["cache_read_tokens"],
            "write": usage["cache_write_tokens"], "cost": usage["cost"],
            "review": sum(e["cost"] for e in events if e["type"] == "review_cost"),
            "calls": len(calls), "errors": sum(1 for e in results if e.get("is_error")),
            "compactions": sum(1 for e in events if e["type"] == "notice"
                               and "summarised" in e["text"]),
            "seconds": None if resumed else saved["updated"] - saved["created"],
            "chars": {
                "thinking": sum(len(e["text"]) for e in events if e["type"] == "thinking"),
                "reply": sum(len(e["text"]) for e in events if e["type"] == "text"),
                "calls": sum(len(json.dumps(e["input"])) for e in calls),
            },
        }
    return runs


def prices() -> dict[str, tuple[float, float, float]]:
    from aseprite_mcp.studio.agent import _CACHE_WRITE_MULTIPLIER, PRICES

    return {m: (i, o, r, i * _CACHE_WRITE_MULTIPLIER) for m, (i, o, r) in PRICES.items()}


def recompute(run: dict, table: dict) -> float:
    inp, out, read, write = table[run["model"]]
    return (run["input"] * inp + run["output"] * out + run["read"] * read
            + run["write"] * write) / 1e6


def money(value: float) -> str:
    return f"${value:.2f}"


def rate(value: float) -> str:
    return f"${value:.2f}" if round(value * 100) == value * 100 else f"${value:.3f}"


def tokens(value: int) -> str:
    return f"{value:,}"


def runs_table(runs: dict[str, dict]) -> str:
    head = ("| Piece | Model | Effort | Size | Frames | Requests | Input | Output | Cache read | "
            "Cache write | Wall time | Cost | Review pass | Tool calls | Tool errors | Compactions |")
    lines = [head, "|" + " --- |" * 16]
    for piece in ORDER:
        r = runs[piece]
        wall = clock(r["seconds"]) if r["seconds"] is not None else "n/a (resumed)"
        lines.append(
            f"| {piece} | {MODELS[r['model']]} | {r['effort']} | {r['size']} | {r['frames']} | "
            f"{r['requests']} | {tokens(r['input'])} | {tokens(r['output'])} | "
            f"{tokens(r['read'])} | {tokens(r['write'])} | {wall} | {money(r['cost'])} | "
            f"{money(r['review'])} | {r['calls']} | {r['errors']} | {r['compactions']} |")
    total = sum(r["cost"] for r in runs.values())
    lines.append(f"| **All nine** | | | | | {sum(r['requests'] for r in runs.values())} | "
                 f"{tokens(sum(r['input'] for r in runs.values()))} | "
                 f"{tokens(sum(r['output'] for r in runs.values()))} | "
                 f"{tokens(sum(r['read'] for r in runs.values()))} | "
                 f"{tokens(sum(r['write'] for r in runs.values()))} | | **{money(total)}** | "
                 f"{money(sum(r['review'] for r in runs.values()))} | "
                 f"{sum(r['calls'] for r in runs.values())} | "
                 f"{sum(r['errors'] for r in runs.values())} | "
                 f"{sum(r['compactions'] for r in runs.values())} |")
    return "\n".join(lines)


def same_prompt_table(runs: dict[str, dict]) -> str:
    lines = ["| Prompt | Model | Requests | Output tokens | Tool calls | Cost | Review pass |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for label, group in (("Health potion, 32x32", ["potion_sonnet", "potion", "potion_fable"]),
                         ("Fire mage, 48x48, 10 frames", ["mage_opus", "mage_fable"])):
        for piece in group:
            r = runs[piece]
            lines.append(f"| {label} | {MODELS[r['model']]} | {r['requests']} | "
                         f"{tokens(r['output'])} | {r['calls']} | {money(r['cost'])} | "
                         f"{money(r['review'])} |")
    return "\n".join(lines)


def price_table(table: dict) -> str:
    lines = ["| Model | Input | Output | Cache write (1.25x input) | Cache read |",
             "| --- | --- | --- | --- | --- |"]
    for model, (inp, out, read, write) in table.items():
        name = {"claude-haiku-5-5": "Haiku 5.5 (prompts up to 100,000 tokens)", **MODELS}.get(model, model)
        lines.append(f"| {name} | {rate(inp)} | {rate(out)} | {rate(write)} | {rate(read)} "
                     f"({read / inp:g}x input) |")
    return "\n".join(lines)


def split(runs: dict[str, dict], table: dict, pieces: list[str]) -> dict[str, float]:
    parts = dict.fromkeys(("output", "cache writes", "cache reads", "fresh input"), 0.0)
    for piece in pieces:
        r = runs[piece]
        inp, out, read, write = table[r["model"]]
        parts["output"] += r["output"] * out / 1e6
        parts["cache writes"] += r["write"] * write / 1e6
        parts["cache reads"] += r["read"] * read / 1e6
        parts["fresh input"] += r["input"] * inp / 1e6
    return parts


def split_table(runs: dict[str, dict], table: dict) -> str:
    opus = [p for p in ORDER if runs[p]["model"] == "claude-opus-5-5"]
    parts = split(runs, table, opus)
    total = sum(parts.values())
    lines = [f"| Where the money goes ({len(opus)} Opus 5.5 runs, {money(total)}) | Cost | Share |",
             "| --- | --- | --- |"]
    for name, value in parts.items():
        lines.append(f"| {name} | {money(value)} | {value / total:.0%} |")
    return "\n".join(lines)


def text_split(runs: dict[str, dict]) -> str:
    opus = [p for p in ORDER if runs[p]["model"] == "claude-opus-5-5"]
    chars = {k: sum(runs[p]["chars"][k] for p in opus) for k in ("thinking", "reply", "calls")}
    total = sum(chars.values())
    lines = [f"| What the model wrote (characters saved, {len(opus)} Opus 5.5 runs) | Characters | Share |",
             "| --- | --- | --- |"]
    for name, key in (("Thinking (as saved)", "thinking"), ("Tool-call arguments", "calls"),
                      ("Replies", "reply")):
        lines.append(f"| {name} | {tokens(chars[key])} | {chars[key] / total:.0%} |")
    return "\n".join(lines)


def tables(directory: pathlib.Path, sprites: pathlib.Path) -> dict[str, str]:
    runs = load(directory, sprites)
    missing = [p for p in ORDER if p not in runs]
    if missing:
        raise SystemExit(f"no recorded conversation for: {', '.join(missing)}")
    table = prices()
    worst = max(abs(recompute(r, table) - r["cost"]) for r in runs.values())
    print(f"(recomputed from tokens at PRICES: largest difference from the recorded cost "
          f"{worst:.6f} dollars)", file=sys.stderr)
    return {"runs": runs_table(runs), "same prompt": same_prompt_table(runs),
            "prices": price_table(table), "split": split_table(runs, table),
            "text": text_split(runs)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("conversations", type=pathlib.Path)
    ap.add_argument("--sprites", type=pathlib.Path, required=True,
                    help="the folder holding the finished .aseprite files")
    ap.add_argument("--check", type=pathlib.Path, help="a document that must contain every table")
    args = ap.parse_args()
    built = tables(args.conversations, args.sprites)
    if args.check:
        doc = re.sub(r"\r\n", "\n", args.check.read_text(encoding="utf-8"))
        bad = [name for name, text in built.items() if text not in doc]
        for name in bad:
            print(f"costs: the '{name}' table in {args.check} does not match the recordings")
        print("costs: PASS" if not bad else "costs: FAIL")
        return 1 if bad else 0
    for name, text in built.items():
        print(f"<!-- {name} -->\n{text}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
