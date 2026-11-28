"""`aseprite-studio`, or `python -m aseprite_mcp.studio`: start the studio and open it."""

from __future__ import annotations

import argparse
import sys
import webbrowser

from .. import config
from .agent import DEFAULT_EFFORT, DEFAULT_MODEL, EFFORTS, Session
from .web import DEFAULT_PORT, make_server, url_for

_INSTALL = (
    "The studio needs the Claude SDK, which is an optional extra. From your clone of "
    "aseprite-mcp, install it with:\n\n"
    "    uv sync --locked --extra studio\n\n"
    "then start the studio again. docs/STUDIO.md has the full steps.\n"
)


def _client():
    import anthropic

    return anthropic.Anthropic()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="aseprite-studio",
        description="Aseprite Studio (beta): chat with Claude beside a live sprite preview. "
                    "Uses your own API key, read from ANTHROPIC_API_KEY.",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"loopback port to serve on (default {DEFAULT_PORT}; 0 picks a free one)")
    parser.add_argument("--model", default=None,
                        help=f"Claude model id (default {DEFAULT_MODEL}, or ASEPRITE_STUDIO_MODEL)")
    parser.add_argument("--effort", default=None, choices=EFFORTS,
                        help=f"how hard the model works per step (default {DEFAULT_EFFORT}, "
                             "or ASEPRITE_STUDIO_EFFORT); higher costs more")
    parser.add_argument("--no-browser", action="store_true",
                        help="print the URL and do not open a browser")
    args = parser.parse_args(argv)

    try:
        import anthropic  # noqa: F401
    except ImportError:
        raise SystemExit(_INSTALL) from None

    session = Session(_client, model=args.model, effort=args.effort)
    try:
        server = make_server(session, port=args.port)
    except OSError as exc:
        raise SystemExit(
            f"Could not listen on port {args.port} ({exc}). Another studio may be running; "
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
    print(f"\n  {url}\n")
    print("The URL carries a token for this run; treat it like a password. Ctrl+C stops the studio.")
    sys.stdout.flush()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        session.stop()
        server.server_close()


if __name__ == "__main__":
    main()
