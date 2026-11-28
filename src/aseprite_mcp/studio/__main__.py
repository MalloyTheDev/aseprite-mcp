"""`aseprite-studio`, or `python -m aseprite_mcp.studio`: start the studio and show it."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser

from .. import config
from . import window
from .agent import DEFAULT_EFFORT, DEFAULT_MODEL, DEFAULT_SPEND_CAP, EFFORTS, MAX_SPEND_CAP, Session
from .keys import KeyStore, quiet_the_logs
from .project import FOLDER, NAME, ConversationFile, make_shortcut
from .web import make_server, url_for

_INSTALL = (
    "The studio needs the Claude SDK, which is an optional extra. From your clone of "
    "aseprite-mcp, install it with:\n\n"
    "    uv sync --locked --extra studio\n\n"
    "then start the studio again. docs/STUDIO.md has the full steps.\n"
)

# Where the key is sent. Given to the client outright, so a stray ANTHROPIC_BASE_URL in
# the environment cannot redirect a stored key to some other server.
API = "https://api.anthropic.com"


def _client_factory(keys: KeyStore):
    def build():
        import anthropic

        key = keys.for_client()
        if key:
            return anthropic.Anthropic(api_key=key, base_url=API)
        return anthropic.Anthropic()

    return build


def _spend(value: str) -> float:
    try:
        amount = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("give a number of dollars, such as 5") from None
    if not 0.25 <= amount <= MAX_SPEND_CAP:
        raise argparse.ArgumentTypeError(f"runs from 0.25 to {MAX_SPEND_CAP:.0f}")
    return amount


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="aseprite-studio",
        description="Aseprite Studio (beta): draw with Claude and by hand, beside a live "
                    "preview, in its own window. Uses your own Anthropic API key.",
    )
    parser.add_argument("--model", default=None,
                        help=f"Claude model id (default {DEFAULT_MODEL}, or ASEPRITE_STUDIO_MODEL)")
    parser.add_argument("--effort", default=None, choices=EFFORTS,
                        help=f"how hard the model works per step (default {DEFAULT_EFFORT}, "
                             "or ASEPRITE_STUDIO_EFFORT); higher costs more")
    parser.add_argument("--max-spend", type=_spend, default=None, metavar="DOLLARS",
                        help=f"stop asking Claude for more once a session's estimated cost "
                             f"reaches this (default {DEFAULT_SPEND_CAP:.0f}, or "
                             "ASEPRITE_STUDIO_MAX_SPEND)")
    parser.add_argument("--fresh", action="store_true",
                        help="start a new conversation instead of picking up the saved one")
    parser.add_argument("--shortcut", action="store_true",
                        help="put an Aseprite Studio shortcut on the desktop (Windows) and exit")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--browser", action="store_true",
                     help="open in the default browser instead of the app window")
    how.add_argument("--no-open", action="store_true",
                     help="open nothing; print the link and serve until Ctrl+C")
    args = parser.parse_args(argv)

    if args.shortcut:
        try:
            print(f"Created {make_shortcut()}")
        except OSError as exc:
            raise SystemExit(str(exc)) from None
        return

    try:
        import anthropic  # noqa: F401
    except ImportError:
        raise SystemExit(_INSTALL) from None
    quiet_the_logs()

    cap = args.max_spend
    if cap is None and os.environ.get("ASEPRITE_STUDIO_MAX_SPEND"):
        try:
            cap = _spend(os.environ["ASEPRITE_STUDIO_MAX_SPEND"])
        except argparse.ArgumentTypeError as exc:
            raise SystemExit(f"ASEPRITE_STUDIO_MAX_SPEND {exc}.") from None

    in_window = not (args.browser or args.no_open)
    if in_window and not window.available():
        print("The app window needs pywebview, which is not installed here; opening in the "
              "browser instead. `uv sync --locked --extra studio` installs it.")
        in_window, args.browser = False, True

    keys = KeyStore()
    store = ConversationFile(config.workspace() / FOLDER / NAME)
    if args.fresh:
        store.forget()
    session = Session(_client_factory(keys), model=args.model, effort=args.effort,
                      spend_cap=DEFAULT_SPEND_CAP if cap is None else cap, store=store)
    server = make_server(session, keys=keys)
    restored = session.restore()

    url = url_for(server)
    print("Aseprite Studio (beta)")
    print(f"  workspace    {config.workspace()}")
    print(f"  model        {session.model} (effort {session.effort})")
    print(f"  spend limit  ${session.spend_cap:.2f} for this session")
    try:
        print(f"  aseprite     {config.find_aseprite()}")
    except Exception as exc:
        print(f"  aseprite     NOT FOUND: {exc}")
    print(f"  api key      {keys.source() or 'not set yet; the studio will ask for it'}")
    if restored != "none":
        print("  conversation picked up where it was left" if restored == "all"
              else "  conversation shown from last time; Claude starts fresh (different model or version)")
    if args.no_open:
        print(f"\n  {url}\n")
        print("The link works once, for the first page that opens it. Ctrl+C stops the studio.")
    if sys.stdout is not None:      # there is none when started from the shortcut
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
