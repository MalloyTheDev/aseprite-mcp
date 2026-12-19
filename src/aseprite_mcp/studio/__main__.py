"""`aseprite-studio`, or `python -m aseprite_mcp.studio`: start the studio and show it."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import traceback
import webbrowser
from pathlib import Path

from .. import __version__, config
from ..core.errors import WorkspaceError
from . import checkpoints, history, launch, window
from .agent import (
    DEFAULT_EFFORT,
    DEFAULT_MODEL,
    DEFAULT_SPEND_CAP,
    EFFORTS,
    MAX_SPEND_CAP,
    OPENAI_WORKSPACE_ONLY,
    OpenAISession,
    Session,
)
from .keys import API_URL, KeyStore, quiet_the_logs
from .openai_keys import OpenAIKeyStore
from .openai_provider import OpenAIProvider, OpenAIProviderError
from .project import (
    FOLDER,
    Conversations,
    ConversationsRefused,
    WorkspaceRefused,
    claim_workspace,
    make_shortcut,
)
from .web import make_server, url_for

_INSTALL = (
    "The studio needs the Claude SDK, which is an optional extra. From your clone of "
    "aseprite-mcp, install it with:\n\n"
    "    uv sync --locked --extra studio\n\n"
    "then start the studio again. docs/STUDIO.md has the full steps.\n"
)
# In the packaged app the SDK, the window and the keychain are all inside it, so a
# missing one means the copy is broken, and there is nothing to install.
_DAMAGED = (
    "This copy of Aseprite Studio is incomplete or damaged: {part} is missing from it. "
    "Download Aseprite Studio again and replace this copy's folder with the new one. "
    "Your sprites and conversation are in the workspace, not in that folder, so they "
    "are not affected."
)
_NO_WINDOW = ("The app window needs pywebview, which is not installed here. "
              "`uv sync --locked --extra studio` installs it.")


def _missing_sdk() -> str:
    return _DAMAGED.format(part="the Claude SDK") if launch.packaged() else _INSTALL


def _missing_window() -> str:
    return _DAMAGED.format(part="the app window") if launch.packaged() else _NO_WINDOW


def _client_factory(keys: KeyStore):
    def build():
        import anthropic

        key = keys.for_client()
        if key:
            return anthropic.Anthropic(api_key=key, base_url=API_URL)
        return anthropic.Anthropic()

    return build


class _StartupOpenAIKeys(OpenAIKeyStore):
    """Keep the startup key in this process without passing it to UI child processes."""

    def __init__(self, startup_key: str | None) -> None:
        super().__init__()
        self._startup_key = startup_key

    def _from_environment(self) -> str | None:
        return self._startup_key


def _capture_provider_environment(provider: str) -> str | None:
    key = None
    # This is a one-time startup operation, before Studio starts UI or worker threads.
    # The default Claude run does not need any OpenAI settings or keys either.
    for name in tuple(os.environ):
        upper = name.upper()
        if upper.startswith("OPENAI_") or (provider == "openai" and upper.startswith("ANTHROPIC_")):
            value = os.environ.pop(name, None)
            if provider == "openai" and upper == "OPENAI_API_KEY":
                key = value
    return key


def _openai_client_factory(keys: OpenAIKeyStore):
    def build():
        key = keys.for_client()
        if not key:
            raise OpenAIProviderError("Add an OpenAI API key in Studio before sending a message.")
        return OpenAIProvider(key)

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
    """Start the studio. Without a console, what it says goes to a log, and a reason
    for stopping is shown in a message box as well, so a start from an icon that fails
    does not fail in silence. With a console nothing changes: the message is printed
    and the exit code is the same."""
    console = launch.has_console()
    log = None if console else launch.to_log()
    try:
        _run(argv)
    except SystemExit as exc:
        if console or exc.code in (None, 0):
            raise
        launch.tell(exc.code if isinstance(exc.code, str) else
                    "Aseprite Studio stopped before it could open. The log says why.")
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        if console:
            raise
        traceback.print_exc(file=sys.stderr)
        launch.tell(f"Aseprite Studio stopped because of an unexpected error "
                    f"({type(exc).__name__}: {exc}).")
        raise SystemExit(1) from None
    finally:
        if log is not None:
            # Back to how they were, so nothing writes to a closed file afterwards.
            if sys.stdout is log:
                sys.stdout = None
            if sys.stderr is log:
                sys.stderr = None
            log.close()


def _run(argv: list[str] | None) -> None:
    parser = argparse.ArgumentParser(
        prog="aseprite-studio",
        description="Aseprite Studio (beta): draw with a model and by hand beside a live preview. "
                    "Uses your own API key.",
    )
    parser.add_argument("--provider", choices=("anthropic", "openai"), default="anthropic",
                        help="API provider (default anthropic; OpenAI is experimental)")
    parser.add_argument("--model", default=None,
                        help=f"provider model id (Claude default {DEFAULT_MODEL}, or ASEPRITE_STUDIO_MODEL)")
    parser.add_argument("--effort", default=None, choices=EFFORTS,
                        help=f"how hard the model works per step (default {DEFAULT_EFFORT}, "
                             "or ASEPRITE_STUDIO_EFFORT); higher costs more")
    parser.add_argument("--max-spend", type=_spend, default=None, metavar="DOLLARS",
                        help=f"stop asking Claude for more once a session's estimated cost "
                             f"reaches this (default {DEFAULT_SPEND_CAP:.0f}, or "
                             "ASEPRITE_STUDIO_MAX_SPEND)")
    parser.add_argument("--fresh", action="store_true",
                        help="start a new conversation instead of picking up the last one "
                             "(the others are kept)")
    parser.add_argument("--shortcut", action="store_true",
                        help="put an Aseprite Studio shortcut on the desktop (Windows) and exit")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--browser", action="store_true",
                     help="open in the default browser instead of the app window")
    how.add_argument("--no-open", action="store_true",
                     help="open nothing; print the link and serve until Ctrl+C")
    args = parser.parse_args(argv)

    if args.provider == "openai" and config.allow_absolute():
        parser.error(OPENAI_WORKSPACE_ONLY)
    if args.provider == "openai" and (args.shortcut or args.effort is not None or args.max_spend is not None):
        parser.error("--shortcut, --effort and --max-spend are not supported with --provider openai.")

    if args.shortcut:
        try:
            print(f"Created {make_shortcut()}")
        except OSError as exc:
            raise SystemExit(str(exc)) from None
        return

    if args.no_open and not launch.has_console():
        # The link would have to go to the log, and the log never holds the ticket.
        raise SystemExit("--no-open prints a link to open by hand, and this start has no "
                         "console to print it to. Start the studio from a terminal to use it.")

    if args.browser and not launch.has_console():
        # Closing the browser tab does not stop the studio, and with no console and no
        # window of its own nothing on screen could.
        raise SystemExit("--browser leaves the studio running with no window to close, and "
                         "this start has no console to stop it from. Start the studio from "
                         "a terminal to use it.")

    startup_key = _capture_provider_environment(args.provider)
    if args.provider == "openai":
        args._openai_keys = _StartupOpenAIKeys(startup_key)
    else:
        try:
            import anthropic  # noqa: F401
        except ImportError:
            raise SystemExit(_missing_sdk()) from None
        quiet_the_logs()

    cap = args.max_spend
    if args.provider == "anthropic" and cap is None and os.environ.get("ASEPRITE_STUDIO_MAX_SPEND"):
        try:
            cap = _spend(os.environ["ASEPRITE_STUDIO_MAX_SPEND"])
        except argparse.ArgumentTypeError as exc:
            raise SystemExit(f"ASEPRITE_STUDIO_MAX_SPEND {exc}.") from None

    in_window = not (args.browser or args.no_open)
    if in_window and not window.available():
        if not launch.has_console():
            # Opened in a browser instead, a studio with no console and no window would
            # keep running with nothing on screen that can stop it.
            raise SystemExit(f"{_missing_window()} Or start the studio from a terminal with "
                             "--browser to use it in your browser.")
        print(f"{_missing_window()} For now the studio is opening in the browser instead.")
        in_window, args.browser = False, True

    try:
        workspace = config.workspace()
    except WorkspaceError as exc:
        raise SystemExit(str(exc)) from None
    try:
        claim = claim_workspace(workspace)
    except WorkspaceRefused as exc:
        raise SystemExit(str(exc)) from None
    try:
        _serve(args, cap, in_window, workspace, claimed=claim is not None)
    finally:
        if claim is not None:
            claim.release()


def _serve(args: argparse.Namespace, cap: float | None, in_window: bool, workspace: Path,
           claimed: bool = True) -> None:
    # Before this run's own folder exists, so it cannot be mistaken for a leftover.
    checkpoints.sweep()
    provider = getattr(args, "provider", "anthropic")
    keys = args._openai_keys if provider == "openai" else KeyStore()
    conversations = Conversations(workspace / FOLDER, provider=provider)
    try:
        conversation_note = conversations.start()
    except ConversationsRefused as exc:
        raise SystemExit(str(exc)) from None
    except OSError as exc:
        raise SystemExit(f"The studio could not set up its conversations folder in the "
                         f"workspace ({exc}).") from None
    try:
        # The undo history kept in the workspace, covered by the claim on it; without a
        # claim, or with one that cannot be trusted, the temporary folder as before.
        undo, undo_note = history.open_history(workspace, claimed)
    except ValueError as exc:
        raise SystemExit(f"The studio cannot start: {exc}") from None
    try:
        common = {"model": args.model, "conversations": conversations,
                  "checkpoints": undo, "history_note": undo_note}
        if provider == "openai":
            session = OpenAISession(_openai_client_factory(keys), **common)
        else:
            session = Session(_client_factory(keys), effort=args.effort,
                              spend_cap=DEFAULT_SPEND_CAP if cap is None else cap, **common)
    except ValueError as exc:
        undo.close()
        raise SystemExit(f"The studio cannot start: {exc} Fix or unset "
                         "ASEPRITE_STUDIO_EFFORT or ASEPRITE_STUDIO_TOOLS, and start it again.") from None
    session.conversation_note = conversation_note
    if conversation_note:
        print(f"aseprite-studio: {conversation_note}", file=sys.stderr)
    if undo_note:
        print(f"aseprite-studio: {undo_note}", file=sys.stderr)
    if args.fresh:
        # A new conversation; the others stay in the list, and undo is not cleared.
        try:
            session.reset()
        except ValueError as exc:
            raise SystemExit(f"--fresh could not start a new conversation: {exc}") from None
    try:
        try:
            server = make_server(session, keys=keys)
        except OSError as exc:
            raise SystemExit(f"The studio could not open its local port ({exc}). Something on "
                             "this machine is blocking connections to 127.0.0.1; check a "
                             "firewall or security program, then start the studio again.") from None
        try:
            _show(args, in_window, session, server, keys)
        finally:
            server.server_close()
    finally:
        session.close()


def _show(args: argparse.Namespace, in_window: bool, session: Session, server, keys) -> None:
    restored = session.restore()

    url = url_for(server)
    launch.hide(server.studio_ticket)
    print("Aseprite Studio (beta)")
    print(f"  version      {__version__}{' (packaged)' if launch.packaged() else ''}")
    print(f"  workspace    {config.workspace()}")
    if session.provider == "openai":
        print(f"  model        {session.model} (OpenAI API, experimental)")
        print("  spend limit  not estimated here; use your API account settings")
    else:
        print(f"  model        {session.model} (effort {session.effort})")
        print(f"  spend limit  ${session.spend_cap:.2f} for this session")
    try:
        print(f"  aseprite     {config.find_aseprite()}")
    except Exception as exc:
        print(f"  aseprite     NOT FOUND: {exc}")
    print(f"  api key      {keys.source() or 'not set yet; the studio will ask for it'}")
    if restored != "none":
        print("  conversation picked up where it was left" if restored == "all"
              else f"  conversation shown from last time; {session.replay_notice}")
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


if __name__ == "__main__":
    main()
