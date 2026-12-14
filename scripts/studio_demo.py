#!/usr/bin/env python3
"""Run Aseprite Studio against a scripted stand-in for Claude, for working on the interface.

    uv run --locked --extra studio python scripts/studio_demo.py

The real studio server, the real page, the real `Session` and the real tools all run.
Only the Claude client is fake: it replays a short script (some text, a tool call that
works, one the server refuses, a preview, a closing sentence) and then starts over for the
next message. No API key is read, nothing goes over the network, and nothing is sent to
Anthropic, so a contributor can build and test the page for free.

It still needs a real Aseprite, because the tools drive it.

By default it works in a throwaway workspace that holds two small sample sprites and is
deleted when the demo exits. `--workspace PATH` uses a folder of your choosing instead; it
will not seed into a folder that already has files in it unless you also pass `--seed`,
so it cannot draw over anybody's work by accident.

The demo never touches the keychain: its key store reports that there is none.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

from aseprite_mcp.studio import window
from aseprite_mcp.studio.agent import Session
from aseprite_mcp.studio.keys import KeyStore
from aseprite_mcp.studio.web import make_server, url_for

SAMPLE = "items/potion.aseprite"
SAMPLE_COIN = "items/coin.aseprite"

# Token counts the scripted replies report, so the cost meter has something to show.
USAGE = {"input_tokens": 400, "output_tokens": 900,
         "cache_read_input_tokens": 62000, "cache_creation_input_tokens": 0}

# What the scripted model does. Each step is (words, tool calls, stop reason). A tool call
# is (name, arguments). The script loops, so a second message replays it.
SCRIPT: list[tuple[str, list[tuple[str, dict[str, Any]]], str]] = [
    # Text, then one call that works and one the server refuses: `fill` is not an argument
    # of draw_rectangle (it is `filled`), so the page shows what a refusal looks like.
    ("Adding a highlight to the flask in `items/potion.aseprite`.",
     [("draw_pixels", {"filename": SAMPLE, "color": "#ffe0e6",
                       "pixels": [{"x": 9, "y": 12}, {"x": 8, "y": 13}]}),
      ("draw_rectangle", {"filename": SAMPLE, "x": 4, "y": 4, "width": 2, "height": 2,
                          "color": "#c03040", "fill": True})],
     "tool_use"),
    # A preview, so an image appears in the activity log.
    ("",
     [("render_preview", {"filename": SAMPLE, "views": ["color", "value", "silhouette"]})],
     "tool_use"),
    # The closing sentence ends the turn.
    ("Done. The highlight sits on the upper left of the flask, where the light comes from.",
     [], "end_turn"),
]


class NoKeychain(KeyStore):
    """A key store that finds no keychain, so nothing is read from or written to one."""

    def _keyring(self):
        return None


class _Stream:
    """What `client.beta.messages.stream(...)` returns: a context manager of events."""

    def __init__(self, reply: Any) -> None:
        self._reply = reply

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def __iter__(self) -> Iterator[Any]:
        for block in self._reply.content:
            if block.type == "text":
                yield NS(type="text", text=block.text)

    def get_final_message(self) -> Any:
        return self._reply


class ScriptedClaude:
    """A Claude client that follows `script` and then starts again from the top."""

    def __init__(self, script=SCRIPT) -> None:
        self._script = list(script)
        self._step = 0
        self._calls = 0
        self.requests: list[dict[str, Any]] = []
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **request: Any) -> _Stream:
        self.requests.append({**request, "messages": list(request.get("messages", []))})
        words, calls, stop = self._script[self._step % len(self._script)]
        self._step += 1
        blocks: list[Any] = []
        if words:
            blocks.append(NS(type="text", text=words))
        for name, arguments in calls:
            self._calls += 1
            blocks.append(NS(type="tool_use", id=f"demo_{self._calls}", name=name,
                             input=dict(arguments)))
        return _Stream(NS(content=blocks, stop_reason=stop, usage=NS(**USAGE)))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="studio_demo.py",
        description="Aseprite Studio against a scripted model: no API key, no network.",
    )
    parser.add_argument("--port", type=int, default=0, metavar="N",
                        help="port to listen on (default: any free port)")
    parser.add_argument("--workspace", type=Path, default=None, metavar="PATH",
                        help="use this folder instead of a throwaway one")
    parser.add_argument("--seed", action="store_true",
                        help="draw the sample sprites even if the --workspace folder already "
                             "has files in it (they are written under items/)")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--browser", action="store_true",
                     help="open in the default browser instead of the app window")
    how.add_argument("--no-open", action="store_true",
                     help="open nothing; print the link and serve until Ctrl+C")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port is a number from 0 to 65535")
    return args


def check_can_seed(folder: Path, seed: bool) -> None:
    """Raise SystemExit when seeding would put sample sprites into somebody else's files."""
    if seed or not folder.exists():
        return
    if not folder.is_dir():
        raise SystemExit(f"{folder} is not a folder.")
    if any(folder.iterdir()):
        raise SystemExit(
            f"{folder} already has files in it, and the demo draws sample sprites "
            f"({SAMPLE}, {SAMPLE_COIN}) that its script edits. Use an empty folder, or pass "
            "--seed to draw them there anyway."
        )


def seed_workspace() -> None:
    """Draw the sample sprites into the current workspace with the project's own tools.

    Never over a file that is already there. `--seed` allows seeding a folder that has
    other things in it; it does not allow replacing a sprite that happens to share a
    sample's name, which in a real workspace would be somebody's work.
    """
    from aseprite_mcp import config
    from aseprite_mcp.tools import drawing, frames, sprite

    taken = [name for name in (SAMPLE, SAMPLE_COIN) if (config.workspace() / name).exists()]
    if taken:
        raise SystemExit(
            f"{', '.join(taken)} already exist(s) in {config.workspace()}, and the demo will not "
            "draw over a sprite. Use an empty folder, or move those files first."
        )
    name = SAMPLE
    sprite.create_sprite(name, 24, 24)
    drawing.draw_ellipse(name, 12, 15, 7, 6, "#7a1f3d", filled=True)
    drawing.draw_ellipse(name, 12, 15, 6, 5, "#c8324e", filled=True)
    drawing.draw_ellipse(name, 10, 13, 2, 1, "#ff8fa0", filled=True)
    drawing.draw_rectangle(name, 10, 5, 4, 5, "#9fd8e8", filled=True)
    drawing.draw_rectangle(name, 9, 4, 6, 2, "#a8743c", filled=True)
    drawing.draw_ellipse(name, 12, 15, 7, 6, "#2a1030")
    for _ in range(3):
        frames.duplicate_frame(name, 1)
    drawing.draw_pixels(name, [{"x": 15, "y": 12, "color": "#ffffff"}], frame=2)
    drawing.draw_pixels(name, [{"x": 16, "y": 14, "color": "#ffffff"}], frame=3)
    sprite.create_sprite(SAMPLE_COIN, 16, 16)
    drawing.draw_ellipse(SAMPLE_COIN, 8, 8, 6, 6, "#e8b23a", filled=True)
    drawing.draw_ellipse(SAMPLE_COIN, 8, 8, 6, 6, "#7a4a10")


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    # The real app only reports a missing editor; here it is fatal, because the tools need it.
    from aseprite_mcp import config

    try:
        config.find_aseprite()
    except Exception as exc:
        raise SystemExit(f"Aseprite was not found, and the demo's tools need it: {exc}") from None

    with contextlib.ExitStack() as cleanup:
        if args.workspace is None:
            folder = Path(cleanup.enter_context(tempfile.TemporaryDirectory(
                prefix="aseprite_studio_demo_", ignore_cleanup_errors=True)))
        else:
            folder = args.workspace.expanduser().resolve()
            check_can_seed(folder, args.seed)
            folder.mkdir(parents=True, exist_ok=True)
        # Before anything resolves the workspace (the sandbox reads this at call time).
        os.environ["ASEPRITE_MCP_WORKSPACE"] = str(folder)
        seed_workspace()

        in_window = not (args.browser or args.no_open)
        if in_window and not window.available():
            print("The app window needs pywebview, which is not installed here; opening in "
                  "the browser instead. `uv sync --locked --extra studio` installs it.")
            in_window, args.browser = False, True

        client = ScriptedClaude()
        # No review passes: they would ask the script for steps of their own, and each
        # message should be exactly one run of it.
        session = Session(lambda: client, review_passes=0, needs_key=False)
        server = make_server(session, port=args.port, keys=NoKeychain())
        url = url_for(server)
        print("Demo: Claude is a scripted stand-in, and nothing is sent to Anthropic.")
        if args.no_open:
            print(f"\n  {url}\n")
            print("The link works once, for the first page that opens it. Ctrl+C stops the demo.")
        if sys.stdout is not None:
            sys.stdout.flush()

        try:
            if in_window:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                window.run(url)
                server.shutdown()
            else:
                if args.browser:
                    webbrowser.open(url)
                server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopping.")
        finally:
            session.stop()
            server.server_close()


if __name__ == "__main__":
    main()
