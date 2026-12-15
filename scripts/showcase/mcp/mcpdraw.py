"""Draw through the plain MCP server, and keep a record that can be replayed.

This is how the nine pieces in scripts/showcase/mcp/data were drawn: each call an agent made
is recorded, and `extract` turns the record into a data file that
scripts/showcase/studio/replay.py rebuilds with no model (see scripts/showcase/README.md).

A small MCP client: it starts `python -m aseprite_mcp` over stdio with a scratch workspace,
makes one call, records it, and exits. Every tool call of the server is its own Aseprite
process and all state is on disk in the workspace (the sprite, and a selection sidecar), so
one server process per call loses nothing.

    mcpdraw.py --workspace DIR list
    mcpdraw.py --workspace DIR schema TOOL
    mcpdraw.py --workspace DIR call PIECE TOOL '{"json": "args"}'
    mcpdraw.py --workspace DIR call PIECE TOOL --args-file args.json   (or - for stdin)
    mcpdraw.py --workspace DIR prompt PIECE "the request the piece answers"
    mcpdraw.py --workspace DIR extract PIECE [--out FILE]
    mcpdraw.py --workspace DIR where

The workspace is a scratch folder you name, with `--workspace` or MCPDRAW_WS. There is no
default, and a run with no workspace is refused. So is a folder that is, lies inside or
contains a place a real session keeps its files: the server's default workspace (the
checkout's and the per-user one) and your own ASEPRITE_MCP_WORKSPACE; and so are a drive
root and your home folder. Pieces are written to `heroes/<piece>.aseprite` in it, and the
calls are recorded in `.record/`. The server always runs with relative paths only
(ASEPRITE_MCP_ALLOW_ABSOLUTE is removed from its environment).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import json
import os
import pathlib
import re
import sys

PIECE = re.compile(r"[a-z][a-z0-9_]{0,40}")
# Names Windows gives to devices: `con.jsonl` opens the console, not a file.
DEVICES = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)),
                     *(f"lpt{n}" for n in range(1, 10))})


def _full(path: str | pathlib.Path) -> pathlib.Path:
    """A path as the file system sees it: `~` and variables expanded, made absolute, links
    followed. Every comparison the guard makes is between paths in this form, so a relative
    or differently spelled name for a protected folder is still that folder."""
    return pathlib.Path(os.path.expandvars(os.path.expanduser(str(path)))).resolve()


def protected() -> list[tuple[pathlib.Path, str]]:
    """The folders a scratch workspace may not be, lie inside or contain, with why."""
    from aseprite_mcp.core import config

    folders = []
    root = config._source_checkout_root()
    if root is not None:
        folders.append((root / "workspace", "the server's default workspace (the checkout's)"))
    folders.append((config._per_user_workspace(),
                    "the server's default workspace (the per-user one)"))
    live = os.environ.get("ASEPRITE_MCP_WORKSPACE", "").strip()
    if live:
        folders.append((live, "your own ASEPRITE_MCP_WORKSPACE"))
    return [(_full(folder), why) for folder, why in folders]


def workspace(given: str | None = None) -> pathlib.Path:
    """The scratch workspace, which must be named: with --workspace or MCPDRAW_WS.

    Refused when none is named; when it is, lies inside or contains either folder the server
    uses when ASEPRITE_MCP_WORKSPACE is unset (the checkout's and the per-user one) or the
    caller's own ASEPRITE_MCP_WORKSPACE; and when it is a drive root, the home folder or a
    folder above home. A drawing session then cannot write into, or over, the place a real
    one keeps its files.
    """
    named = given or os.environ.get("MCPDRAW_WS")
    if not named:
        raise SystemExit("mcpdraw: name a scratch workspace with --workspace DIR (or MCPDRAW_WS); "
                         "there is no default.")
    ws = _full(named)
    for folder, why in protected():
        if ws == folder or folder in ws.parents or ws in folder.parents:
            raise SystemExit(f"mcpdraw: {ws} is, is inside or contains {why} ({folder}); name "
                             "a scratch folder instead.")
    home = _full(pathlib.Path.home())
    if ws.parent == ws or ws == home or ws in home.parents:
        raise SystemExit(f"mcpdraw: {ws} is a drive root, your home folder or a folder above "
                         "it; name a scratch folder instead.")
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def piece_name(name: str) -> str:
    if not PIECE.fullmatch(name):
        raise SystemExit(f"mcpdraw: a piece name is lowercase letters, digits and _ ({name!r}).")
    if name in DEVICES:
        raise SystemExit(f"mcpdraw: {name!r} is a Windows device name; pick another piece name.")
    return name


def record_path(ws: pathlib.Path, piece: str) -> pathlib.Path:
    (ws / ".record").mkdir(exist_ok=True)
    return ws / ".record" / f"{piece}.jsonl"


def server_env(ws: pathlib.Path) -> dict[str, str]:
    """The server's environment: ours, with the scratch workspace, and relative paths only
    whatever the caller has set."""
    env = dict(os.environ, ASEPRITE_MCP_WORKSPACE=str(ws))
    env.pop("ASEPRITE_MCP_ALLOW_ABSOLUTE", None)        # relative paths only, always
    return env


class Server:
    """One MCP session with the server, over stdio."""

    def __init__(self, ws: pathlib.Path) -> None:
        self.ws = ws

    async def __aenter__(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=sys.executable, args=["-m", "aseprite_mcp"],
                                       env=server_env(self.ws))
        # The server's own log goes to our stderr when that is a real stream; a captured
        # one (a test runner's) has no file descriptor to hand to a child process.
        try:
            sys.stderr.fileno()
            self._log = None
            errlog = sys.stderr
        except (AttributeError, OSError, ValueError):
            self._log = errlog = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
        self._stdio = stdio_client(params, errlog=errlog)
        read, write = await self._stdio.__aenter__()
        self._session = ClientSession(read, write)
        await self._session.__aenter__()
        await self._session.initialize()
        return self._session

    async def __aexit__(self, *exc):
        try:
            await self._session.__aexit__(*exc)
            return await self._stdio.__aexit__(*exc)
        finally:
            if self._log is not None:
                self._log.close()


def field(obj, snake: str, camel: str):
    """An SDK field by either spelling: the 2.x client is snake_case, the 1.x one camelCase."""
    return getattr(obj, snake) if hasattr(obj, snake) else getattr(obj, camel, None)


def one_line(text: str | None) -> str:
    return " ".join((text or "").split("\n\n")[0].split())[:160]


async def cmd_list(args, ws) -> int:
    async with Server(ws) as session:
        tools = (await session.list_tools()).tools
    for tool in sorted(tools, key=lambda t: t.name):
        print(f"{tool.name}: {one_line(tool.description)}")
    print(f"\n{len(tools)} tools", file=sys.stderr)
    return 0


async def cmd_schema(args, ws) -> int:
    async with Server(ws) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
    tool = tools.get(args.tool)
    if tool is None:
        close = [n for n in tools if args.tool in n][:10]
        raise SystemExit(f"mcpdraw: no tool {args.tool!r}. Similar: {close}")
    print(tool.description or "")
    print("\ninput schema:")
    print(json.dumps(field(tool, 'input_schema', 'inputSchema'), indent=1))
    return 0


def load_args(args) -> dict:
    if args.args_file:
        text = (sys.stdin.read() if args.args_file == "-"
                else pathlib.Path(args.args_file).read_text(encoding="utf-8"))
    else:
        text = args.json or "{}"
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise SystemExit(f"mcpdraw: the arguments are not JSON: {exc}. On Windows use --args-file.") from exc
    if not isinstance(value, dict):
        raise SystemExit("mcpdraw: the arguments must be a JSON object.")
    return value


async def cmd_call(args, ws) -> int:
    piece = piece_name(args.piece)
    arguments = load_args(args)
    async with Server(ws) as session:
        result = await session.call_tool(args.tool, arguments)
    texts, images = [], []
    for block in result.content:
        if block.type == "text":
            texts.append(block.text)
        elif block.type == "image":
            images.append(block)
    (ws / ".views").mkdir(exist_ok=True)
    taken = sum(1 for _ in (ws / ".views").glob(f"{piece}-*.png"))
    saved = []
    for offset, block in enumerate(images, 1):
        path = ws / ".views" / f"{piece}-{taken + offset}.png"
        path.write_bytes(base64.b64decode(block.data))
        saved.append(path)
    is_error = bool(field(result, 'is_error', 'isError'))
    with record_path(ws, piece).open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"name": args.tool, "input": arguments, "is_error": is_error},
                            ensure_ascii=True) + "\n")
    print("\n".join(texts) if texts else "(no text)")
    for path in saved:
        print(f"VIEW {path}")
    if is_error:
        print("ERROR: the server refused this call; it is recorded as refused.", file=sys.stderr)
    return 1 if is_error else 0


async def cmd_prompt(args, ws) -> int:
    piece = piece_name(args.piece)
    (ws / ".record").mkdir(exist_ok=True)
    (ws / ".record" / f"{piece}.prompt.txt").write_text(args.text, encoding="utf-8", newline="\n")
    print("prompt saved")
    return 0


# A machine's path, in the JSON text of a data file (where one backslash is written as two):
# a drive letter (a lone letter, so not the `https:` of a URL), a home folder, a UNC share
# (`\\server` or `//server`, but not the `//` of `https://`), `~/` or `~\`, and a Windows
# %VARIABLE% such as %USERPROFILE%.
ABSOLUTE = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]|/Users/|/home/|\\\\|(?<![:/])//\w|~[\\/]|%[A-Za-z_]\w*%")


def clean(blob: str, piece: str) -> None:
    """Refuse a data file that carries a machine's path or a user name."""
    if ABSOLUTE.search(blob):
        raise SystemExit(f"{piece}: an absolute path in the recorded calls; redo them with relative paths.")
    for name in {getpass.getuser(), os.environ.get("USERNAME", ""), os.environ.get("USER", "")}:
        if len(name) >= 3 and name.lower() in blob.lower():
            raise SystemExit(f"{piece}: the user name {name!r} is in the recorded calls.")


def keep(call: dict, read_only: frozenset[str] | set[str], target: str) -> dict | None:
    """What `extract` writes for one recorded call, or None when it drops the call.

    Dropped: a read-only tool, an export, and a call that does not name the piece's own file
    (another sprite, or none). A refused call is kept and marked, so the replay can skip it
    and the data file still shows it was made.
    """
    strings = [v for v in json.dumps(call["input"]).split('"') if v]
    names_piece = target in strings
    read_only_tool = call["name"] in read_only
    if read_only_tool or call["name"].startswith("export_") or not names_piece:
        return None
    item = {"name": call["name"], "input": call["input"]}
    if call["is_error"]:
        item["refused"] = True
    return item


async def cmd_extract(args, ws) -> int:
    piece = piece_name(args.piece)
    path = record_path(ws, piece)
    if not path.is_file():
        raise SystemExit(f"{piece}: nothing recorded ({path}).")
    prompt_file = ws / ".record" / f"{piece}.prompt.txt"
    prompt = args.prompt or (prompt_file.read_text(encoding="utf-8").strip() if prompt_file.is_file() else "")
    if not prompt:
        raise SystemExit(f"{piece}: no prompt; run `prompt {piece} \"...\"` or pass --prompt.")
    async with Server(ws) as session:
        tools = (await session.list_tools()).tools
    read_only = {t.name for t in tools
                 if t.annotations and field(t.annotations, 'read_only_hint', 'readOnlyHint')}
    target = f"heroes/{piece}.aseprite"
    calls, dropped = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        call = json.loads(line)
        item = keep(call, read_only, target)
        if item is None:
            dropped.append(call["name"])
        else:
            calls.append(item)
    data = {"piece": piece, "file": target, "prompt": prompt, "calls": calls}
    blob = json.dumps(data, indent=1, ensure_ascii=True) + "\n"
    clean(blob, piece)
    out = pathlib.Path(args.out) if args.out else ws / ".record" / f"{piece}.json"
    out.write_text(blob, encoding="utf-8", newline="\n")
    print(f"{piece}: {len(calls)} write calls kept ({sum(1 for c in calls if c.get('refused'))} refused), "
          f"{len(dropped)} dropped (read-only, exports, other files) -> {out}")
    return 0


async def cmd_where(args, ws) -> int:
    import aseprite_mcp
    print(f"workspace: {ws}\nserver package: {pathlib.Path(aseprite_mcp.__file__).parent}\n"
          f"python: {sys.executable}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--workspace", help="the scratch folder to draw in (or set MCPDRAW_WS)")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    sub.add_parser("schema").add_argument("tool")
    p = sub.add_parser("call")
    p.add_argument("piece")
    p.add_argument("tool")
    p.add_argument("json", nargs="?")
    p.add_argument("--args-file")
    p = sub.add_parser("prompt")
    p.add_argument("piece")
    p.add_argument("text")
    p = sub.add_parser("extract")
    p.add_argument("piece")
    p.add_argument("--out")
    p.add_argument("--prompt")
    sub.add_parser("where")
    args = ap.parse_args(argv)
    ws = workspace(args.workspace)
    handler = {"list": cmd_list, "schema": cmd_schema, "call": cmd_call, "prompt": cmd_prompt,
               "extract": cmd_extract, "where": cmd_where}[args.command]
    return asyncio.run(handler(args, ws))


if __name__ == "__main__":
    sys.exit(main())
