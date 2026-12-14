"""Count what each plain-MCP piece took, and write scripts/showcase/mcp/stats.json.

Every number but the minutes is counted from the records in `records/`: one line per tool
call the agent made through `mcpdraw.py`, with whether the server refused it, and the prompt
the piece answers. The data files in `data/` are what `mcpdraw.py extract` keeps of those
records, and `--check` holds them to that too. The minutes are the one thing not counted:
they are the artists' own clock notes, written down by the agent that drew the piece, and
are marked as self-reported (`approximate` where the note said "about").

    # regenerate the file from the records in the repository (or another .record folder)
    uv run --no-sync python scripts/showcase/mcp/stats.py --write [--records DIR]

    # recount everything and compare it with the file and the data files
    uv run --no-sync python scripts/showcase/mcp/stats.py --check

    # the README's table of tools used per piece, generated from the records
    uv run --no-sync python scripts/showcase/mcp/stats.py --tool-table

Per piece: `calls` is every call recorded (reads, previews and exports included), `refused`
how many of those the server refused, `drawing_calls` the write calls the data file keeps
and the replay runs, `refused_kept` the refused ones the data file keeps, marked, and the
replay skips, and `tools` each tool the server accepted a call to, with how many, most used
first.
"""

from __future__ import annotations

import argparse
import collections
import functools
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "data"
RECORDS = HERE / "records"
STATS = HERE / "stats.json"

# piece -> (model, self-reported minutes, whether the note said "about")
SELF_REPORTED: dict[str, tuple[str, float, bool]] = {
    "chest": ("Opus 5.5", 5.7, False),
    "potion": ("Opus 5.5", 2.5, False),
    "campfire": ("Opus 5.5", 2.8, False),
    "knight": ("Opus 5.5", 4.2, False),
    "dungeon": ("Opus 5.5", 2.9, False),
    "mage_opus": ("Opus 5.5", 9.1, False),
    "potion_fable": ("Fable 5.2", 2.0, True),
    "mage_fable": ("Fable 5.2", 6.0, True),
    "potion_sonnet": ("Sonnet 5.5", 2.0, True),
}

NOTE = ("calls, refused, drawing_calls, refused_kept and tools are counted from the records "
        "in records/ (tools: the calls the server accepted, per tool); drawing_calls is the "
        "number of write calls the replay runs; minutes are the artist's own clock notes, "
        "self-reported and not measured (approximate: the note said 'about')")


@functools.cache
def mcpdraw():
    """mcpdraw.py, for the one rule of what `extract` keeps."""
    spec = importlib.util.spec_from_file_location("mcpdraw_for_stats", HERE / "mcpdraw.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.cache
def read_only() -> frozenset[str]:
    """The server's read-only tools, from its own annotations (no editor needed)."""
    from aseprite_mcp.studio import toolbox

    return toolbox.read_only_names()


def record(piece: str, records: pathlib.Path | None = None) -> list[dict]:
    text = ((records or RECORDS) / f"{piece}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


def kept(piece: str, records: pathlib.Path | None = None) -> list[dict]:
    """The calls `extract` writes to the data file from this record, in order."""
    target = f"heroes/{piece}.aseprite"
    items = (mcpdraw().keep(call, read_only(), target) for call in record(piece, records))
    return [item for item in items if item is not None]


def count(piece: str, records: pathlib.Path | None = None) -> dict:
    rows = record(piece, records)
    calls = kept(piece, records)
    refused_kept = sum(1 for c in calls if c.get("refused"))
    used = collections.Counter(row["name"] for row in rows if not row["is_error"])
    return {"calls": len(rows), "refused": sum(1 for row in rows if row["is_error"]),
            "drawing_calls": len(calls) - refused_kept, "refused_kept": refused_kept,
            "tools": dict(sorted(used.items(), key=lambda item: (-item[1], item[0])))}


def build(records: pathlib.Path | None = None) -> dict:
    pieces = {}
    for piece, (model, minutes, approximate) in SELF_REPORTED.items():
        pieces[piece] = {"model": model, **count(piece, records), "minutes": minutes,
                         "approximate": approximate}
    return {"note": NOTE, "pieces": pieces}


def check() -> list[str]:
    """Everything in the stats file and the data files that a recount disagrees with."""
    problems = []
    for folder, pattern in ((RECORDS, "*.jsonl"), (RECORDS, "*.prompt.txt"), (DATA, "*.json")):
        found = sorted(p.name.split(".")[0] for p in folder.glob(pattern))
        if found != sorted(SELF_REPORTED):
            problems.append(f"{folder.name}/{pattern} is {found}, not the pieces in SELF_REPORTED")
    if problems:
        return problems
    stats = json.loads(STATS.read_text(encoding="utf-8"))
    want = build()
    if stats.get("note") != want["note"]:
        problems.append("note: stats.json has another note")
    if list(stats.get("pieces", {})) != list(want["pieces"]):
        problems.append(f"the pieces in stats.json are {list(stats.get('pieces', {}))}, "
                        f"expected {list(want['pieces'])}")
    for piece, row in want["pieces"].items():
        have = stats.get("pieces", {}).get(piece, {})
        problems += [f"{piece}.{key}: stats.json has {have.get(key)!r}, expected {value!r}"
                     for key, value in row.items() if have.get(key) != value]
        problems += [f"{piece}.{key}: stats.json has a key the recount does not make"
                     for key in have if key not in row]
        data = json.loads((DATA / f"{piece}.json").read_text(encoding="utf-8"))
        if data.get("calls") != kept(piece):
            problems.append(f"{piece}: data/{piece}.json is not the calls extract keeps from "
                            f"records/{piece}.jsonl")
        prompt = (RECORDS / f"{piece}.prompt.txt").read_text(encoding="utf-8").strip()
        if data.get("prompt") != prompt:
            problems.append(f"{piece}: data/{piece}.json has another prompt than "
                            f"records/{piece}.prompt.txt")
    return problems


def tool_table(stats: dict | None = None) -> str:
    """The README's table of the tools each piece used, from stats.json."""
    stats = stats or json.loads(STATS.read_text(encoding="utf-8"))
    lines = ["| Piece | Model | Calls | Refused | Tools the server accepted (calls) |",
             "|---|---|---:|---:|---|"]
    for piece, row in stats["pieces"].items():
        tools = ", ".join(f"`{name}` {n}" for name, n in row["tools"].items())
        lines.append(f"| {piece} | {row['model']} | {row['calls']} | {row['refused']} | {tools} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="write stats.json from the records")
    mode.add_argument("--check", action="store_true",
                      help="recount and compare with stats.json and the data files")
    mode.add_argument("--tool-table", action="store_true",
                      help="print the README's tools-per-piece table")
    ap.add_argument("--records", type=pathlib.Path,
                    help="the record folder to count (default: records/ here)")
    args = ap.parse_args(argv)
    if args.check:
        problems = check()
        for line in problems:
            print(line, file=sys.stderr)
        print("stats.json: " + ("DIFFERENT" if problems else "matches a recount of the records"))
        return 1 if problems else 0
    if args.tool_table:
        sys.stdout.write(tool_table())
        return 0
    STATS.write_text(json.dumps(build(args.records), indent=1) + "\n", encoding="utf-8",
                     newline="\n")
    print(f"wrote {STATS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
