"""The conversation loop: one user message in, tool calls until Claude is done.

The loop is written out by hand, and not handed to the SDK tool runner, for three
things the studio needs between steps: each event goes to the page as it happens, a
turn can be stopped part way, and a file is copied aside before a tool writes to it.

The Claude SDK is not imported at module level. The client arrives through a factory,
so the loop can be tested against a scripted client on a machine with no SDK and no key.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from ..app import INSTRUCTIONS
from . import toolbox as default_toolbox
from .checkpoints import Checkpoints
from .keys import redact
from .project import fingerprint

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "medium"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# What the model picker offers. `--model` still takes any id.
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2")
_MODEL_ID = re.compile(r"claude-[a-z0-9.-]{3,60}")

# What one session may spend before the studio stops asking for more, in US dollars.
# It is a guard against a runaway turn and a leaked launch link, not a bill: the figure
# is this module's own estimate, and it starts again when the studio does. The limit
# that cannot be got around is the one set on the key in the Anthropic console.
DEFAULT_SPEND_CAP = 5.0
MAX_SPEND_CAP = 500.0

# After a turn that drew something, the studio shows the model its own sprite and asks
# for a critic's look, this many times. A drawing made in one pass and never looked at
# again is where the weakest output came from; the cost is one more round per pass.
DEFAULT_REVIEW_PASSES = 1
MAX_REVIEW_PASSES = 3
MAX_STYLE_CHARS = 4000
MAX_ATTACHMENTS = 4

_REVIEW = """\
[studio] Review pass {number} of {total} for {filename}. Above is the sprite as it stands \
now, in colour, in value and as a silhouette. Its measurements follow. They can find \
faults but they cannot tell you the art is good, so trust the picture over the numbers.

{measurements}

Look at it the way someone meeting it in a game would. Does the silhouette read on its \
own? Do the forms survive in grey? Does the light come from one side? Is anything muddy, \
lumpy, or unlike what was asked for? If something is wrong, fix it now with the tools. If \
it holds up, say so in a sentence and stop; do not change things for the sake of it.\
"""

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

_FIND_THE_REST = """\
  * Only the everyday tools are loaded. Many more exist, including everything named
    above that you cannot see: palettes, tilemaps, animation timing, imports, engine
    exports. Look for one with the tool search tool before deciding a thing cannot be
    done, and before doing by hand what a tool would do in one call.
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

    def cost_for_the_cap(self, model: str) -> float:
        """The estimate, or for a model with no listed price the dearest one's, so an
        unlisted model is capped early instead of never."""
        known = self.estimated_cost(model)
        if known is not None:
            return known
        return max(self.estimated_cost(listed) or 0.0 for listed in PRICES)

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
        spend_cap: float | None = DEFAULT_SPEND_CAP,
        tool_loading: str | None = None,
        review_passes: int = DEFAULT_REVIEW_PASSES,
        store: Any = None,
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
        self.spend_cap = spend_cap
        # "search" sends the everyday tools and lets the model look the rest up, which
        # is most of what a request costs; "all" sends every definition every time.
        self.tool_loading = tool_loading or os.environ.get("ASEPRITE_STUDIO_TOOLS") or "search"
        if self.tool_loading not in ("search", "all"):
            raise ValueError(f"tool loading is {self.tool_loading!r}; it is search or all.")
        self._answered = False
        self.review_passes = review_passes
        # Notes the person keeps for the whole project, given to the model once at the
        # start of each conversation.
        self.style = ""
        self._styled = False
        # Reference images waiting to go with the next message.
        self._attached: list[dict[str, Any]] = []
        self._wrote: list[str] = []
        # Where the conversation is kept between runs, if anywhere.
        self._store = store
        # What the person did by hand since the model last looked, told to it once at
        # the start of its next turn so it does not build on a picture that has moved.
        self._since: list[str] = []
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
            self._styled = False
            self._answered = False
            if self._store is not None:
                self._store.forget()
        finally:
            self._busy.release()

    def save(self) -> None:
        """Keep the conversation as it stands. Called after every round of a turn."""
        if self._store is not None:
            self._store.save(fingerprint=fingerprint(self._request()), messages=self.messages,
                             events=self.events)

    def restore(self) -> str:
        """Bring back the saved conversation. Returns `none`, `all` or `transcript`.

        The transcript always comes back. The history Claude is sent comes back only
        when it was produced under this exact model, prompt and tool list; see
        `project.py` for why.
        """
        saved = self._store.load() if self._store is not None else None
        if not saved or not saved["events"]:
            return "none"
        self.events[:] = saved["events"]
        if saved.get("fingerprint") == fingerprint(self._request()):
            self.messages[:] = saved["messages"]
            self._answered = self._styled = bool(self.messages)
            return "all"
        self._record({"type": "notice", "text": (
            "This conversation was saved under a different model or a different version of "
            "the studio, so Claude does not remember it and starts fresh. Your files are as "
            "you left them."
        )})
        return "transcript"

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
                self._since.append(
                    "I undid the last change. These files are back as they were before it: "
                    f"{', '.join(moved['restored']) or 'none'}. These files it created are "
                    f"gone: {', '.join(moved['removed']) or 'none'}."
                )
                self._record({"type": "notice", "text": "Undid the last change."})
            return moved
        finally:
            self._busy.release()

    @property
    def attached(self) -> list[dict[str, Any]]:
        """What is waiting to go with the next message, without the image data."""
        return [{"name": a["name"], "path": a["path"]} for a in self._attached]

    def attach(self, attachment: dict[str, Any]) -> None:
        """Queue a reference image: name, workspace path, size, media type and data."""
        if len(self._attached) >= MAX_ATTACHMENTS:
            raise ValueError(f"A message can carry up to {MAX_ATTACHMENTS} reference images.")
        self._attached.append(attachment)

    def detach(self, path: str) -> None:
        self._attached[:] = [a for a in self._attached if a["path"] != path]

    def set_style(self, text: str) -> None:
        if len(text) > MAX_STYLE_CHARS:
            raise ValueError(f"Style notes can be up to {MAX_STYLE_CHARS} characters.")
        if text.strip() != self.style:
            # Changed notes go out with the next message, whatever this conversation
            # was told before.
            self._styled = False
        self.style = text.strip()

    def configure(self, *, model: Any = None, effort: Any = None, spend_cap: Any = None,
                  review_passes: Any = None) -> None:
        """Change the model, the effort, the spending limit or the review passes."""
        if review_passes is not None and (isinstance(review_passes, bool)
                                          or not isinstance(review_passes, int)
                                          or not 0 <= review_passes <= MAX_REVIEW_PASSES):
            raise ValueError(f"Review passes run from 0 to {MAX_REVIEW_PASSES}.")
        if model is not None and (not isinstance(model, str) or not _MODEL_ID.fullmatch(model)):
            raise ValueError("That is not a Claude model id.")
        if effort is not None and effort not in EFFORTS:
            raise ValueError(f"effort is one of {', '.join(EFFORTS)}.")
        if spend_cap is not None:
            if isinstance(spend_cap, bool) or not isinstance(spend_cap, (int, float)):
                raise ValueError("The spending limit has to be a number of dollars.")
            if not 0.25 <= spend_cap <= MAX_SPEND_CAP:
                raise ValueError(f"The spending limit runs from $0.25 to ${MAX_SPEND_CAP:.0f}.")
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            self.model = model or self.model
            self.effort = effort or self.effort
            if spend_cap is not None:
                self.spend_cap = float(spend_cap)
            if review_passes is not None:
                self.review_passes = review_passes
        finally:
            self._busy.release()

    def manual(self, name: str, arguments: dict[str, Any], note: str = "") -> Any:
        """Run one tool for the person, not the model: a stroke, a new frame, an export.

        It goes through the same toolbox, so the same validation applies, and a call
        that writes is its own undo step. `note` is what the model is told about it.
        """
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            if self._read_only is None:
                self._read_only = self._tools.read_only_names()
            writes = name not in self._read_only
            if writes:
                self.checkpoints.begin_turn()
                self.checkpoints.before_write(arguments)
            outcome = self._tools.call(name, arguments)
            if writes and note and not outcome.is_error:
                if note not in self._since:
                    self._since.append(note)
                last = self.events[-1] if self.events else None
                if not (last and last.get("type") == "manual" and last.get("text") == note):
                    self._record({"type": "manual", "text": note})
            return outcome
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
        searching = self.tool_loading == "search"
        if self._definitions is None:
            self._definitions = self._tools.definitions(search=searching)
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": SYSTEM + _FIND_THE_REST if searching else SYSTEM,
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
            # The last place text passes before it reaches the page and the transcript.
            if isinstance(event.get("text"), str) and event["type"] != "user":
                event = {**event, "text": redact(event["text"])}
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
            self.save()
            self._busy.release()

    def _turn(self, text: str, emit: Emit) -> str:
        shown: dict[str, Any] = {"type": "user", "text": text}
        if self._attached:
            shown["images"] = [{"media_type": a["media_type"], "data": a["data"]} for a in self._attached]
        emit(shown)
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
        self._wrote = []
        content, put_back = self._opening(text)
        self.messages.append({"role": "user", "content": content})
        reason = self._steps(emit, len(self.messages) - 1, put_back)

        # The critic's look. Only after a turn that finished and drew something, and
        # each pass only if the one before it changed the drawing again.
        done = 0
        while reason == "end" and self._wrote and done < self.review_passes:
            done += 1
            filename = self._wrote[-1]
            review = self._review(filename, done, emit)
            if review is None:
                break
            self._wrote = []
            self.messages.append({"role": "user", "content": review})
            reason = self._steps(emit, len(self.messages) - 1)
        return reason

    def _opening(self, text: str) -> tuple[Any, Callable[[], None]]:
        """What the model is sent for this message, and how to take that back.

        Besides the person's words it carries what they did by hand since the last
        turn, the project's style notes once per conversation, and any reference images.
        If the request fails before anything is answered, all three are put back so the
        next attempt carries them again.
        """
        since, attached = list(self._since), list(self._attached)
        styled = bool(self.style) and not self._styled
        parts: list[str] = []
        blocks: list[dict[str, Any]] = []
        if since:
            parts.append("[studio] Since your last turn: " + " ".join(since))
        if styled:
            parts.append("[studio] House style for this project. Follow it unless I say "
                         "otherwise:\n" + self.style)
        for item in attached:
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": item["media_type"], "data": item["data"]}})
            parts.append(
                f"[studio] I attached a reference image, shown above. It is also saved in the "
                f"workspace as {item['path']} ({item['width']} x {item['height']} px), so "
                "`import_image` or `add_reference_layer` can use it. Treat it as a guide to "
                "shape, colour and mood, not as something to copy pixel for pixel, unless I ask."
            )
        self._since.clear()
        self._attached.clear()
        self._styled = self._styled or styled

        def put_back() -> None:
            self._since[:0] = since
            self._attached[:0] = attached
            if styled:
                self._styled = False

        said = "\n\n".join([*parts, text])
        if not blocks:
            return said, put_back
        return [*blocks, {"type": "text", "text": said}], put_back

    def _review(self, filename: str, number: int, emit: Emit) -> list[dict[str, Any]] | None:
        """The sprite as it stands and its measurements, as a message asking for a critique."""
        picture = self._tools.call("render_preview", {
            "filename": filename, "views": ["color", "value", "silhouette"]})
        if picture.is_error:
            return None
        measured = self._tools.call("assess_sprite", {"filename": filename})
        measurements = ("The measurements could not be taken: " + measured.text) if measured.is_error \
            else measured.text
        emit({"type": "review", "text": f"Review pass {number}: Claude is looking over {filename}.",
              "images": picture.images})
        words = _REVIEW.format(number=number, total=self.review_passes, filename=filename,
                               measurements=measurements)
        return [*picture.content, {"type": "text", "text": words}]

    def _steps(self, emit: Emit, opened_at: int, put_back: Callable[[], None] | None = None) -> str:
        """Ask, run the tools asked for, and ask again, until the model has nothing to run."""
        json_retries = 0

        def abandon(reason: str) -> str:
            # Nothing came back for this message, so it is taken out again: sending it a
            # second time should not leave the history holding it twice.
            if len(self.messages) - 1 == opened_at:
                self.messages.pop()
                if put_back is not None:
                    put_back()
            return reason

        for _ in range(MAX_STEPS):
            if self._cancel.is_set():
                emit({"type": "notice", "text": "Stopped."})
                return abandon("stopped")
            if self.spend_cap is not None and self.usage.cost_for_the_cap(self.model) >= self.spend_cap:
                emit({"type": "notice", "text": (
                    f"This session has reached its spending limit of ${self.spend_cap:.2f}, so "
                    "the studio did not ask Claude for more. Raise the limit from the cost "
                    "meter at the top if you want to go on."
                )})
                return abandon("spend_cap")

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
                if self._falls_back_to_all_tools(exc):
                    emit({"type": "notice", "text": (
                        "Claude did not accept the short tool list, so the studio is sending "
                        "every tool instead. This conversation will cost more per step."
                    )})
                    continue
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

            self._answered = True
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
            # The history is whole again here, so this is the point a crash can lose
            # nothing before.
            self.save()
            if stopped:
                emit({"type": "notice", "text": "Stopped."})
                return "stopped"

        emit({"type": "notice", "text": (
            f"Stopped after {MAX_STEPS} steps without finishing. Say what to do next."
        )})
        return "max_steps"

    def _falls_back_to_all_tools(self, exc: BaseException) -> bool:
        """Whether a rejected request should be sent again with every tool loaded.

        Only before anything has been answered: the tool list is the front of every
        request, and changing it later would throw away the cache and, on the models
        that check it, the thinking already in the history.
        """
        if self.tool_loading != "search" or self._answered:
            return False
        try:
            import anthropic
        except ImportError:
            return False
        if not isinstance(exc, anthropic.BadRequestError):
            return False
        self.tool_loading = "all"
        self._definitions = None
        return True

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
            if isinstance(filename, str) and not outcome.is_error \
                    and filename.lower().endswith((".aseprite", ".ase")):
                self._wrote.append(filename)
            emit({"type": "files", "filename": filename if isinstance(filename, str) else None})
        return _tool_result(block.id, outcome.content, is_error=outcome.is_error)
