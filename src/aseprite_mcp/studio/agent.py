"""The conversation loop: one user message in, tool calls until Claude is done.

The loop is written out by hand, and not handed to the SDK tool runner, for three
things the studio needs between steps: each event goes to the page as it happens, a
turn can be stopped part way, and a file is copied aside before a tool writes to it.

The Claude SDK is not imported at module level. The client arrives through a factory,
so the loop can be tested against a scripted client on a machine with no SDK and no key.
"""

from __future__ import annotations

import os
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from ..app import INSTRUCTIONS
from . import toolbox as default_toolbox
from .checkpoints import Checkpoints

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "medium"
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# Streamed, so a large ceiling costs nothing unless it is used, and a pixel map for a
# big sprite is a long argument.
MAX_TOKENS = 64000
# A turn that has not finished after this many model steps is not converging.
MAX_STEPS = 80

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models on which a declined request can be re-run server side on another model.
FALLBACK_MODELS = frozenset({
    "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
    "claude-fable-5-2", "claude-fable-5-1",
})

# USD per million tokens: input, output, cache read. Only used for the estimate in the
# status bar, which says it is an estimate; a model that is not listed shows tokens only.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-fable-5-2": (8.0, 40.0, 0.20),
}
_CACHE_WRITE_MULTIPLIER = 1.25

_ROLE = """\
You are the artist in Aseprite Studio, a pixel-art app running on this machine. The
person you are working with sees a live preview of the current sprite beside this
conversation, and each tool call you make is shown to them as it runs. You work on real
files in their workspace.

"""

_IN_THE_STUDIO = """\
In the studio:
  * The preview panel shows the person the sprite, but you only see what you render:
    look at your work with `render_preview` before you call it finished.
  * They can undo your whole last turn, so when a request is clear, act on it. Ask first
    only when it could be read two ways that would give different art.
  * A new drawing gets a new filename. Change an existing file only when they asked for
    that file to change.
  * Keep replies short: what you made, the filename, and anything you are unsure of.
"""

# The server's own instructions go in whole, so the studio and an MCP client are told
# the same things about the tools. Joined, not interpolated: every part is a constant,
# and the prompt has to be byte-identical on every request to stay in the cache.
SYSTEM = _ROLE + INSTRUCTIONS + _IN_THE_STUDIO

Emit = Callable[[dict[str, Any]], None]


class Busy(RuntimeError):
    """A turn is already running; the studio runs one at a time."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    requests: int = 0

    def add(self, usage: Any) -> None:
        self.requests += 1
        self.input_tokens += int(getattr(usage, "input_tokens", 0) or 0)
        self.output_tokens += int(getattr(usage, "output_tokens", 0) or 0)
        self.cache_read_tokens += int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        self.cache_write_tokens += int(getattr(usage, "cache_creation_input_tokens", 0) or 0)

    def estimated_cost(self, model: str) -> float | None:
        price = PRICES.get(model)
        if price is None:
            return None
        per_input, per_output, per_cache_read = price
        total = (
            self.input_tokens * per_input
            + self.cache_write_tokens * per_input * _CACHE_WRITE_MULTIPLIER
            + self.cache_read_tokens * per_cache_read
            + self.output_tokens * per_output
        )
        return total / 1_000_000

    def as_event(self, model: str) -> dict[str, Any]:
        return {"type": "usage", **asdict(self), "estimated_cost": self.estimated_cost(model)}


def describe_api_error(exc: BaseException) -> str | None:
    """A sentence for the page when `exc` is an API failure, or None when it is not."""
    try:
        import anthropic
    except ImportError:
        return None
    if isinstance(exc, anthropic.AuthenticationError):
        return ("Claude did not accept the API key. Replace it in the studio (Forget key, "
                "then add the right one), or fix ANTHROPIC_API_KEY if it is set there.")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return f"This API key is not allowed to do that: {exc.message}"
    if isinstance(exc, anthropic.NotFoundError):
        return f"Claude does not know that model or endpoint: {exc.message}"
    if isinstance(exc, anthropic.RateLimitError):
        return "Claude is rate limiting this key. Wait a minute and send the message again."
    if isinstance(exc, anthropic.BadRequestError):
        return f"Claude refused the request as malformed: {exc.message}"
    if isinstance(exc, anthropic.APIStatusError):
        return f"Claude returned an error ({exc.status_code}). Try again shortly."
    if isinstance(exc, anthropic.APIConnectionError):
        return "Could not reach Claude. Check the network connection and try again."
    return None


def _tool_result(tool_use_id: str, content: Any, *, is_error: bool = False) -> dict[str, Any]:
    block: dict[str, Any] = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block


class Session:
    """One conversation, its spend, and the undo history of the files it touched."""

    def __init__(
        self,
        client_factory: Callable[[], Any],
        *,
        model: str | None = None,
        effort: str | None = None,
        tools: Any = None,
        checkpoints: Checkpoints | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._client: Any = None
        self.model = model or os.environ.get("ASEPRITE_STUDIO_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.environ.get("ASEPRITE_STUDIO_EFFORT") or DEFAULT_EFFORT
        if self.effort not in EFFORTS:
            raise ValueError(f"effort is {self.effort!r}; it is one of {', '.join(EFFORTS)}.")
        self._tools = tools if tools is not None else default_toolbox
        self._definitions: list[dict[str, Any]] | None = None
        self._read_only: frozenset[str] | None = None
        self.messages: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.usage = Usage()
        self.checkpoints = checkpoints or Checkpoints()
        self._busy = threading.Lock()
        self._cancel = threading.Event()

    # -- state the page reads ----------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._busy.locked()

    def stop(self) -> None:
        """Ask the running turn to end at the next safe point."""
        self._cancel.set()

    def reset(self) -> None:
        """Start a new conversation. Spend and undo history carry over."""
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            self.messages.clear()
            self.events.clear()
        finally:
            self._busy.release()

    def forget_client(self) -> None:
        """Drop the client so the next turn builds one with whatever key is current."""
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            self._client = None
        finally:
            self._busy.release()

    def undo(self) -> dict[str, list[str]]:
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            moved = self.checkpoints.undo()
            if moved["restored"] or moved["removed"]:
                # The model's history still describes the files as it left them, and it
                # would otherwise build on work that is no longer there.
                self.messages.append({
                    "role": "user",
                    "content": (
                        "[studio] I undid your last turn. These files are back as they were "
                        f"before it: {', '.join(moved['restored']) or 'none'}. These files it "
                        f"created are gone: {', '.join(moved['removed']) or 'none'}."
                    ),
                })
                self._record({"type": "notice", "text": "Undid the last turn."})
            return moved
        finally:
            self._busy.release()

    # -- the loop ----------------------------------------------------------------------

    def _record(self, event: dict[str, Any]) -> None:
        """Keep the transcript the page replays on reload, with deltas joined up."""
        last = self.events[-1] if self.events else None
        if last and event["type"] in ("text", "thinking") and last["type"] == event["type"]:
            last["text"] += event["text"]
        else:
            self.events.append(dict(event))

    def _request(self) -> dict[str, Any]:
        if self._definitions is None:
            self._definitions = self._tools.definitions()
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": SYSTEM,
            "tools": self._definitions,
            "messages": self.messages,
            # Caches up to the last block of each request, so the tool list (the bulk of
            # every request) and the conversation so far are read back at a fraction of
            # the price on the next step.
            "cache_control": {"type": "ephemeral"},
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": self.effort},
        }
        if self.model in FALLBACK_MODELS:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
        return request

    def run_turn(self, text: str, listener: Emit | None = None) -> str:
        """Run one user message to completion. Returns why the turn ended.

        Raises Busy when a turn is already running. Everything else, an API failure
        included, is reported through the events and ends the turn.
        """
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        self._cancel.clear()
        heard = [listener]

        def emit(event: dict[str, Any]) -> None:
            self._record(event)
            if heard[0] is None:
                return
            try:
                heard[0](event)
            except Exception:
                # The page went away. Nobody is watching, so stop spending.
                heard[0] = None
                self._cancel.set()

        try:
            reason = self._turn(text, emit)
            emit({"type": "done", "reason": reason})
            return reason
        finally:
            self._busy.release()

    def _turn(self, text: str, emit: Emit) -> str:
        emit({"type": "user", "text": text})
        if self._client is None:
            try:
                self._client = self._client_factory()
            except Exception as exc:
                emit({"type": "error", "text": (
                    f"Could not set up the Claude client: {exc} Add your Anthropic API key "
                    "in the studio, or set ANTHROPIC_API_KEY before starting it."
                )})
                return "error"
        if self._read_only is None:
            self._read_only = self._tools.read_only_names()

        self.checkpoints.begin_turn()
        self.messages.append({"role": "user", "content": text})
        opened_at = len(self.messages) - 1
        json_retries = 0

        def abandon(reason: str) -> str:
            # Nothing came back for this message, so it is taken out again: sending it a
            # second time should not leave the history holding it twice.
            if len(self.messages) - 1 == opened_at:
                self.messages.pop()
            return reason

        for _ in range(MAX_STEPS):
            if self._cancel.is_set():
                emit({"type": "notice", "text": "Stopped."})
                return abandon("stopped")

            response = None
            try:
                with self._client.beta.messages.stream(**self._request()) as stream:
                    for event in stream:
                        if self._cancel.is_set():
                            break
                        if event.type == "text":
                            emit({"type": "text", "text": event.text})
                        elif event.type == "thinking":
                            emit({"type": "thinking", "text": event.thinking})
                    else:
                        response = stream.get_final_message()
            except ValueError as exc:
                # A tool input the SDK could not parse at all. It raised before the
                # tool_use block completed, so there is no call to answer: ask again.
                json_retries += 1
                if json_retries > 2:
                    emit({"type": "error", "text": f"Claude kept sending a malformed tool call: {exc}"})
                    return abandon("error")
                continue
            except Exception as exc:
                described = describe_api_error(exc)
                if described is None:
                    traceback.print_exc(file=sys.stderr)
                    described = f"{type(exc).__name__}: {exc}"
                emit({"type": "error", "text": described})
                return abandon("error")
            json_retries = 0

            if response is None:
                emit({"type": "notice", "text": "Stopped."})
                return abandon("stopped")

            self.usage.add(response.usage)
            emit(self.usage.as_event(self.model))

            if response.stop_reason == "refusal":
                details = getattr(response, "stop_details", None)
                why = getattr(details, "explanation", None) or "no reason was given"
                emit({"type": "notice", "text": f"Claude declined this request: {why}"})
                return abandon("refusal")

            self.messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue

            tool_uses = [block for block in response.content if block.type == "tool_use"]
            truncated = response.stop_reason == "max_tokens"
            if not tool_uses:
                if truncated:
                    emit({"type": "notice", "text": "The reply was cut off at the output limit."})
                    return "max_tokens"
                return "end"

            results: list[dict[str, Any]] = []
            stopped = False
            for block in tool_uses:
                if stopped or self._cancel.is_set():
                    stopped = True
                    results.append(_tool_result(
                        block.id, "Not run: the person stopped the turn.", is_error=True))
                    continue
                if truncated:
                    # The input ended where the output limit fell, and what parses of it
                    # is a shorter call than the one that was meant.
                    results.append(_tool_result(
                        block.id,
                        "Not run: this call was cut off at the output limit, so its arguments "
                        "are incomplete. Send it again in smaller pieces.",
                        is_error=True))
                    continue
                results.append(self._run_tool(block, emit))

            # Every result goes back in one message: splitting them teaches the model to
            # stop asking for several things at once.
            self.messages.append({"role": "user", "content": results})
            if stopped:
                emit({"type": "notice", "text": "Stopped."})
                return "stopped"

        emit({"type": "notice", "text": (
            f"Stopped after {MAX_STEPS} steps without finishing. Say what to do next."
        )})
        return "max_steps"

    def _run_tool(self, block: Any, emit: Emit) -> dict[str, Any]:
        arguments = block.input
        emit({"type": "tool_call", "id": block.id, "name": block.name, "input": arguments})
        writes = block.name not in (self._read_only or ())
        if writes:
            try:
                self.checkpoints.before_write(arguments)
            except OSError as exc:
                message = (f"Not run: the studio could not copy a file aside for undo ({exc}), "
                           "and it does not write without one.")
                emit({"type": "tool_result", "id": block.id, "is_error": True,
                      "text": message, "images": []})
                return _tool_result(block.id, message, is_error=True)

        outcome = self._tools.call(block.name, arguments)
        emit({"type": "tool_result", "id": block.id, "is_error": outcome.is_error,
              "text": outcome.text, "images": outcome.images})
        if writes:
            filename = arguments.get("filename") if isinstance(arguments, dict) else None
            emit({"type": "files", "filename": filename if isinstance(filename, str) else None})
        return _tool_result(block.id, outcome.content, is_error=outcome.is_error)
