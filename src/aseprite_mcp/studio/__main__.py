"""`aseprite-studio`, or `python -m aseprite_mcp.studio`: start the studio and show it."""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser

from .. import config
from . import window
from .agent import DEFAULT_EFFORT, DEFAULT_MODEL, EFFORTS, Session
from .keys import KeyStore
from .web import DEFAULT_PORT, make_server, url_for

_INSTALL = (
    "The studio needs the Claude SDK, which is an optional extra. From your clone of "
    "aseprite-mcp, install it with:\n\n"
    "    uv sync --locked --extra studio\n\n"
    "then start the studio again. docs/STUDIO.md has the full steps.\n"
)


def _client_factory(keys: KeyStore):
    def build():
        import anthropic

        key = keys.for_client()
        return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()

    return build


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="aseprite-studio",
        description="Aseprite Studio (beta): chat with Claude beside a live sprite preview, "
                    "in its own window. Uses your own Anthropic API key.",
    )
    parser.add_argument("--port", type=int, default=0,
                        help=f"loopback port to serve on (default: any free port; the browser "
                             f"modes use {DEFAULT_PORT} unless told otherwise)")
    parser.add_argument("--model", default=None,
                        help=f"Claude model id (default {DEFAULT_MODEL}, or ASEPRITE_STUDIO_MODEL)")
    parser.add_argument("--effort", default=None, choices=EFFORTS,
                        help=f"how hard the model works per step (default {DEFAULT_EFFORT}, "
                             "or ASEPRITE_STUDIO_EFFORT); higher costs more")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--browser", action="store_true",
                     help="open in the default browser instead of the app window")
    how.add_argument("--no-open", action="store_true",
                     help="open nothing; print the URL and serve until Ctrl+C")
    args = parser.parse_args(argv)

    try:
        import anthropic  # noqa: F401
    except ImportError:
        raise SystemExit(_INSTALL) from None

    in_window = not (args.browser or args.no_open)
    if in_window and not window.available():
        print("The app window needs pywebview, which is not installed here; opening in the "
              "browser instead. `uv sync --locked --extra studio` installs it.")
        in_window, args.browser = False, True
    port = args.port or (0 if in_window else DEFAULT_PORT)

    keys = KeyStore()
    session = Session(_client_factory(keys), model=args.model, effort=args.effort)
    try:
        server = make_server(session, port=port, keys=keys)
    except OSError as exc:
        raise SystemExit(
            f"Could not listen on port {port} ({exc}). Another studio may be running; "
            "pass --port with a different number, or --port 0 for any free one."
        ) from None

    url = url_for(server)
    print("Aseprite Studio (beta)")
    print(f"  workspace  {config.workspace()}")
    print(f"  model      {session.model} (effort {session.effort})")
    try:
        print(f"  aseprite   {config.find_aseprite()}")
    except Exception as exc:
        print(f"  aseprite   NOT FOUND: {exc}")
    print(f"  api key    {keys.source() or 'not set yet; the studio will ask for it'}")
    if not in_window:
        print(f"\n  {url}\n")
        print("The URL carries a token for this run; treat it like a password. "
              "Ctrl+C stops the studio.")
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
