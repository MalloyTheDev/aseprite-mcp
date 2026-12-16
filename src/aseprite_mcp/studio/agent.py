"""The conversation loop: one user message in, tool calls until Claude is done.

The loop is written out by hand, and not handed to the SDK tool runner, for three
things the studio needs between steps: each event goes to the page as it happens, a
turn can be stopped part way, and a file is copied aside before a tool writes to it.

The Claude SDK is not imported at module level. The client arrives through a factory,
so the loop can be tested against a scripted client on a machine with no SDK and no key.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .. import config
from ..app import ART_HEADING, ART_NOTES, INTRO, WORKFLOW_NOTES
from ..core import asefile
from ..core import config as core_config
from ..tools.common import resolve_path
from . import openai_keys, openai_provider
from . import toolbox as default_toolbox
from .checkpoints import Checkpoints, named_files
from .keys import NO_CREDIT_PHRASE, error_shape, redact, redacting_logger
from .project import (
    CONVERSATION_ID,
    FOLDER,
    MAX_KNOWN_FILES,
    MAX_TITLE,
    file_hash,
    fingerprint,
    relative_name,
    without_thinking,
    wording,
    workspace_file,
)

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "low"
# The default before it became low. A saved conversation that recorded no effort was made
# at this one, so it is reopened at it rather than at today's default: a conversation keeps
# what it was made with. (The effort is not part of the history fingerprint, so the
# history itself replays either way.)
UNRECORDED_EFFORT = "medium"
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
[studio] Review pass {number} for {where}. The person asked for: "{asked}"

Above is each frame you drew, newest first, as it stands now: in colour, in value, as a \
silhouette and at the size a player sees it. Its measurements follow, and for a small \
frame its pixel map. The measurements can find faults but they cannot tell you the art is \
good, so trust the picture over the numbers.

{frames}

Look at it the way someone meeting it in a game would. Does the silhouette read on its \
own? Do the forms survive in grey? Does the light come from one side? Is anything muddy, \
lumpy, or unlike what was asked for? Before you change anything, name up to three faults, \
most serious first, each with where it is (the frame, and the part or the rows and \
columns). Then fix those. If it holds up, say so in one sentence and stop; do not change \
things for the sake of it.\
"""
# A review pass is a look and a few fixes, not a second turn: it stops after this many
# model steps. Six covers a look, a fix or two and a look back; the recorded passes that
# ran longer were redrawing, which is a turn of its own and should be asked for as one.
REVIEW_STEPS = 6
# Frames looked at in one pass, newest first.
REVIEW_FRAMES = 3
# A frame this size or smaller goes to the review with its pixel map as text too.
REVIEW_MAP_SIDE = 64
# Each preview panel's long edge is brought to at least this many pixels (and, for a
# sprite of 8 px or more, at most twice that), within render_preview's own scale limit.
REVIEW_PANEL = 256
# The part of the person's request a review quotes.
MAX_ASKED = 2000

# Streamed, so a large ceiling costs nothing unless it is used, and a pixel map for a
# big sprite is a long argument.
MAX_TOKENS = 64000
# A turn that has not finished after this many model steps is not converging.
MAX_STEPS = 80

FALLBACK_BETA = "server-side-fallback-2026-07-01"
COMPACTION_BETA = "compact-2026-01-12"
# When the prompt reaches this many input tokens, the API summarises the older part of
# the conversation into a `compaction` block. Without it every rendered preview stays in
# the history for good, so a long session costs more per request, nears the API's
# limit on images in one request, and grows the saved conversation towards its cap.
#
# The line is per model. Every model in the picker has a 1M-token context window, and
# only Claude Haiku 5.5 has a long-prompt price (over 100,000 prompt tokens it charges
# five times as much for the whole request), so Haiku keeps 80,000: under that step,
# with room for a reply and its tool results. The others charge the same per token at
# any length, and a compaction there is pure cost: one more request to write the
# summary, and the art seen before it has to be rendered again. 300,000 leaves them
# far inside the window. The API's floor is 50,000; its own default is 150,000.
#
# Haiku's line cannot be set so that one step never crosses its price step (issue 321).
# The trigger is checked against a request's input, and the next request's input is that
# input plus the whole reply (up to MAX_TOKENS, 64,000) plus the tool results it asked
# for, which have no cap here (a pixel map grows with the sprite). Even the API's floor
# fails: 50,000 + 64,000 = 114,000, over the 100,000 step before any tool result. Only a
# lower MAX_TOKENS for Haiku could close the gap, and that would cut the long pixel-map
# arguments it exists for. So the line is a margin, not a guarantee: 20,000 under the
# step covers an ordinary step (a few thousand tokens of reply and a preview or two),
# and an unusually large step may still pay the long-prompt price for one request
# before the compaction it triggers brings the prompt back down.
# tests/test_studio.py pins this arithmetic, so a change to MAX_TOKENS revisits it.
COMPACT_AT = 80_000
COMPACT_AT_LONG = 300_000
COMPACT_FLOOR = 50_000


def compact_at(model: str) -> int:
    """The prompt size at which `model`'s conversation is summarised."""
    if model in LONG_PROMPT_PRICES:
        line, _rates = LONG_PROMPT_PRICES[model]
        return max(COMPACT_FLOOR, min(COMPACT_AT, line - 20_000))
    if model in PRICES:
        return COMPACT_AT_LONG
    # A model the studio has no prices for may have a long-prompt price it does not know
    # of, so it gets the cautious line.
    return COMPACT_AT
# Custom instructions replace the API's own summary prompt entirely, so this has to ask
# for everything the next request needs. The summary is all the model keeps of what came
# before it: thinking, pictures and tool results from before the block are gone.
_COMPACTION = """\
Write a summary of the conversation so far, inside <summary></summary> tags, for \
yourself to carry on from in a fresh context where the messages above are no longer \
available. You are the artist in Aseprite Studio, working with a person on sprite files \
in their workspace. Keep:
- every sprite or image file that was created, changed or looked at, by its exact \
filename, with its size, its frames, its layers by name and the palette or colour ramps \
in use;
- what the person asked for, in their own words where they matter, and any house style \
notes or preferences they gave;
- what is done, what is unfinished, and what you were about to do next;
- the names of the tools you found with the tool search tool, because those search \
results will be gone and a tool you need again has to be searched for again.
Say plainly in the summary that the preview images from before it are no longer \
visible, so a sprite must be rendered again with render_preview before you judge how it \
looks. Do not call any tools while writing this summary; respond with text only.\
"""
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
# Models whose prices go up for a long prompt. A request whose prompt (fresh input,
# cache reads and cache writes together) is over the line pays these rates for all of
# its tokens, not only the part over the line.
LONG_PROMPT_PRICES: dict[str, tuple[int, tuple[float, float, float]]] = {
    "claude-haiku-5-5": (100_000, (0.50, 2.50, 0.05)),
}
# A cache write costs more than fresh input: 1.25 times for the five-minute lifetime and
# twice for the hour. The system block is written for the hour (see `_request`), because
# the tools and system text are the same on every request of every conversation and a
# person who pauses longer than five minutes between turns otherwise pays for the whole
# prefix again; one hour write costs 2x once where five-minute rewrites cost 1.25x each.
_CACHE_WRITE_MULTIPLIER = 1.25
_CACHE_WRITE_MULTIPLIER_1H = 2.0


def relative_price(model: str) -> str:
    """How `model`'s price compares with the default model's, for the model picker:
    "1x", "2x", "1/2", "1/40". From the input and output rates in `PRICES` (they keep
    the same ratio for every listed model); "" for a model that is not listed."""
    if model not in PRICES or DEFAULT_MODEL not in PRICES:
        return ""
    ratio = PRICES[model][1] / PRICES[DEFAULT_MODEL][1]
    if ratio >= 1:
        return f"{ratio:g}x"
    return f"1/{round(1 / ratio)}"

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
  * Leave no helper files in the workspace: you cannot delete a file, so make none only
    to look at. To see an animation, `render_preview` with `frames=[1, 2, 3, 4]` shows
    the frames side by side and writes nothing; measure the loop with `validate_loop`.
    Do not export a sheet to look at it.
  * In a map written with `draw_pixel_map`, every row must be exactly the map's width:
    count each row before sending. `.` and "transparent" leave a pixel as it is; they do
    not erase it. To erase pixels in the same write, give a character the colour
    "#00000000".
  * Working at the grid. Up to 64 px a side, read the whole layer as a map and write
    whole rows back, so every change is seen in its place. Larger, take one region of
    at most 64x64 at a time. Keep one legend per sprite, passed back to `get_pixels` as
    `legend`, so a symbol keeps its colour. Render once after the block-in, before
    detailing, while a shape is cheap to change. Do not send coordinate lists worked
    out by arithmetic: they come out smooth and generic. Work the rows out in the map
    itself rather than planning them at length beforehand.
  * A message may say what is on the person's screen: the file, frame and layer they
    have open, and a selected box. "This", "here" and "the arm" mean that.
"""

# The studio's own "Pick the route" bullet, in place of the server's. The studio has no
# pixel-art converter, so it must not be told to use one.
_ART_ROUTE = """\
  * Pick the route by subject. Icons, props and sprites up to about 32 px draw well by
    hand, as below. A full character or a scene is the weak case for hand-placed
    pixels: say so to the person in one sentence. Then work from a reference they
    attached, if there is one (`import_image`, then `quantize_palette`, then clean it
    up by hand); otherwise build it in parts, one part to a layer. There is no
    pixel-art converter in the studio.
"""

_FIND_THE_REST = """\
  * Only the everyday tools are loaded. Many more exist, including everything named
    above that you cannot see: palettes, tilemaps, animation timing, imports, engine
    exports. Look for one with the tool search tool before deciding a thing cannot be
    done, and before doing by hand what a tool would do in one call.
"""

# The server's own instructions, with the studio's route bullet in place of the one that
# recommends a converter, so the studio and an MCP client are told the same things about
# the tools. Joined, not interpolated: every part is a constant, and the prompt has to be
# byte-identical on every request to stay in the cache.
SYSTEM = _ROLE + INTRO + WORKFLOW_NOTES + ART_HEADING + _ART_ROUTE + ART_NOTES + _IN_THE_STUDIO

Emit = Callable[[dict[str, Any]], None]

# How many file names the line about files changed elsewhere may carry.
MAX_STALE_NAMES = 20


def _stale_line(changed: list[str], gone: list[str]) -> str:
    """The `[studio]` line naming files that moved on since this conversation saw them."""
    shown_changed = changed[:MAX_STALE_NAMES]
    shown_gone = gone[:max(0, MAX_STALE_NAMES - len(shown_changed))]
    more = len(changed) + len(gone) - len(shown_changed) - len(shown_gone)
    parts = []
    if shown_changed:
        parts.append("these files were changed since this conversation last worked on them "
                     "(in another conversation, in Aseprite, or by an undo), so look at them "
                     "again before building on what you remember: " + ", ".join(shown_changed))
    if shown_gone:
        parts.append("these files are gone: " + ", ".join(shown_gone))
    line = "[studio] " + "; ".join(parts) + "."
    if more:
        line += f" ({more} more not named.)"
    return line[0:9] + line[9].upper() + line[10:]


class Busy(RuntimeError):
    """A turn is already running; the studio runs one at a time."""


def _price(model: str, prompt: int = 0) -> tuple[tuple[float, float, float], bool]:
    """The rates for `model` on a request of `prompt` prompt tokens, and whether they
    are its own. A model with no listed price is charged at the dearest listed one, so
    it is capped early and never late."""
    if model in LONG_PROMPT_PRICES:
        line, rates = LONG_PROMPT_PRICES[model]
        if prompt > line:
            return rates, True
    if model in PRICES:
        return PRICES[model], True
    return max(PRICES.values(), key=lambda rates: rates[1]), False


@dataclass
class Usage:
    """What a session has used. Each request is priced when it arrives, at the model that
    answered it, and added to a running total: pricing the whole pool at whatever model
    is selected now would let a switch to a cheap model wipe out what a dear one spent."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    requests: int = 0
    cost: float = 0.0
    # True once any request was priced at rates that are not its model's own, or was
    # answered by a fallback model, so the figure is a ceiling or a floor.
    rough: bool = False

    def _charge(self, counts: Any, model: str) -> None:
        def count(name: str) -> int:
            return int(getattr(counts, name, 0) or 0)

        fresh, out = count("input_tokens"), count("output_tokens")
        read, written = count("cache_read_input_tokens"), count("cache_creation_input_tokens")
        # The split by lifetime, when the response gives one. Anything it does not
        # account for is priced as a five-minute write.
        split = getattr(counts, "cache_creation", None)
        hour = int(getattr(split, "ephemeral_1h_input_tokens", 0) or 0) if split is not None else 0
        hour = min(max(hour, 0), written)
        (per_input, per_output, per_read), listed = _price(model, fresh + read + written)
        self.input_tokens += fresh
        self.output_tokens += out
        self.cache_read_tokens += read
        self.cache_write_tokens += written
        self.cost += (fresh * per_input
                      + (written - hour) * per_input * _CACHE_WRITE_MULTIPLIER
                      + hour * per_input * _CACHE_WRITE_MULTIPLIER_1H
                      + read * per_read + out * per_output) / 1_000_000
        if not listed:
            self.rough = True

    def add(self, usage: Any, model: str, requested: str | None = None) -> None:
        """Count one response. `model` answered it; `requested` is the model asked for.

        The top-level counts are the reply. With compaction on, `iterations` lists each
        sampling step of the request: the `message` and `fallback_message` entries are
        already in the top-level counts, but a `compaction` entry is not, so it is
        charged on top, at the rates of the model the request named, which is the one
        that writes the summary.

        A `fallback_message` entry means a fallback model served the reply. The
        top-level counts then describe only that attempt, and the model that declined
        is a `message` entry of its own, billed at its own rates if it produced any
        output. It is charged here in full. An attempt that declined before producing
        anything is billed only for some refusal categories, which these counts do not
        tell apart, so the figure may run a little high; `rough` says so. Running high
        is the right way round for a figure the spending limit reads.
        """
        self.requests += 1
        self._charge(usage, model)
        attempts = getattr(usage, "iterations", None)
        attempts = attempts if isinstance(attempts, list) else []
        fell_back = any(getattr(attempt, "type", None) == "fallback_message" for attempt in attempts)
        for attempt in attempts:
            kind = getattr(attempt, "type", None)
            if kind == "compaction":
                self._charge(attempt, requested or model)
            elif kind == "message" and fell_back:
                self._charge(attempt, getattr(attempt, "model", None) or requested or model)
        if fell_back:
            self.rough = True

    def as_event(self) -> dict[str, Any]:
        return {"type": "usage", **asdict(self), "estimated_cost": self.cost}

    @classmethod
    def from_saved(cls, saved: Any) -> Usage:
        """A usage record as a conversation file kept it; anything malformed counts as 0."""
        usage = cls()
        if not isinstance(saved, dict):
            return usage
        for name in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                     "requests"):
            value = saved.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                setattr(usage, name, value)
        cost = saved.get("cost")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost < 1e9:
            usage.cost = float(cost)
        usage.rough = saved.get("rough") is True
        return usage


def describe_api_error(exc: BaseException) -> str | None:
    """A sentence for the page when `exc` is an API failure, or None when it is not.

    Fixed sentences only: nothing the API said is passed on (its text is free and could
    quote anything sent to it). What the error was is logged in the API's fixed
    vocabulary (status, type, code) so the real shape of a new case is on record."""
    try:
        import anthropic
    except ImportError:
        return None
    if isinstance(exc, anthropic.APIStatusError):
        _api_log.warning("API error %s", error_shape(exc))
    if isinstance(exc, anthropic.AuthenticationError):
        return ("Claude did not accept the API key. Replace it in the studio (Forget key, "
                "then add the right one), or fix ANTHROPIC_API_KEY if it is set there.")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return ("This API key is not allowed to do that. Check the key's workspace and role "
                "in the Claude Console.")
    if isinstance(exc, anthropic.NotFoundError):
        return "Claude does not know that model or endpoint. Choose another model and try again."
    payment = getattr(anthropic, "PaymentRequiredError", None)
    if (payment is not None and isinstance(exc, payment)) or getattr(exc, "status_code", None) == 402:
        return _NO_CREDIT
    if isinstance(exc, anthropic.RateLimitError):
        # The tier's monthly cap is a 429 too, but waiting a minute does not end it.
        capped = getattr(anthropic, "EnforcedSpendLimitReachedError", None)
        by_code = getattr(exc, "error_code", None) == "enforced_spend_limit_reached"
        if (capped is not None and isinstance(exc, capped)) or by_code:
            return ("This account has reached the monthly spending cap of its API tier. "
                    "Raise the tier or the cap in the Claude Console, or wait for the next "
                    "month; sending again will not help until then.")
        return "Claude is rate limiting this key. Wait a minute and send the message again."
    if isinstance(exc, anthropic.BadRequestError):
        said = str(getattr(exc, "message", "") or "").lower()
        if "usage limits" in said or "spend limit" in said:
            # Not a malformed request: the limit the person set in the console.
            return ("This API key has reached the spending limit set in the Anthropic "
                    "console. Raise the limit there, or wait for its next period.")
        if NO_CREDIT_PHRASE in said:
            return _NO_CREDIT
        shape = error_shape(exc)
        named = ", ".join(str(shape[k]) for k in ("status", "type", "code") if k in shape)
        return f"Claude refused the request as invalid ({named or 400})."
    if isinstance(exc, anthropic.APIStatusError):
        return f"Claude returned an error ({exc.status_code}). Try again shortly."
    if isinstance(exc, anthropic.APIConnectionError):
        return "Could not reach Claude. Check the network connection and try again."
    return None


class _Arriving:
    """What part of a reply is arriving, for the page's working line, from stream events
    the studio already receives: a block starting (thinking, text, or a tool call and its
    tool) and how much of a tool call's input has come so far. A long first request can
    stream for minutes before anything else shows, and this is how the page shows it is
    alive. Input sizes are sent at most once per `_STEP` characters, so a large pixel map
    costs a few dozen small events, not one per fragment."""

    _STEP = 512
    _NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")

    def __init__(self, emit: Emit):
        self._emit = emit
        self._size = 0
        self._told = 0
        self._name: str | None = None

    def see(self, event: Any) -> None:
        kind = getattr(event, "type", None)
        if kind == "content_block_start":
            block = getattr(event, "content_block", None)
            what = getattr(block, "type", None)
            self._size = self._told = 0
            if what in ("tool_use", "server_tool_use"):
                name = getattr(block, "name", None)
                # Only a plain tool name is passed on; anything else is "a tool".
                self._name = name if isinstance(name, str) and self._NAME.fullmatch(name) else None
                self._emit({"type": "arriving", "what": "tool", "name": self._name, "size": 0})
            elif what in ("thinking", "redacted_thinking"):
                self._emit({"type": "arriving", "what": "thinking"})
            elif what == "text":
                self._emit({"type": "arriving", "what": "text"})
        elif kind == "input_json":
            part = getattr(event, "partial_json", "")
            self._size += len(part) if isinstance(part, str) else 0
            if self._size - self._told >= self._STEP:
                self._told = self._size
                self._emit({"type": "arriving", "what": "tool", "name": self._name, "size": self._size})


_NO_CREDIT = ("This account has no credit left for the Claude API. Add credit in the Claude "
              "Console under Plans and Billing, then send the message again.")
_api_log = redacting_logger("aseprite_mcp.studio.api")


# Tools that write to a sprite file without changing what it looks like. A turn that
# only exported, retimed or renamed has nothing new to review, and a review that edits
# the art after an export leaves the export stale.
_NOT_DRAWING = frozenset({
    "set_frame_duration", "set_all_frame_durations", "add_tag", "set_tag", "remove_tag",
    "rename_layer", "save_sprite_as", "set_properties", "add_slice", "set_slice", "remove_slice",
    "write_texture_mcmeta", "write_pack_mcmeta",
})


# Tools that change the pixels of one existing layer on one existing frame and nothing
# else: no layer, frame, size or palette change. They all go through the shared draw
# path in tools/drawing.py, which refuses a layer or frame that is not already there.
# The page redraws the stage after one of these without asking again for the layers
# and palette, which is two Aseprite launches saved per call. A tool not listed here is
# assumed to change anything, which costs time but never shows a stale sprite.
_PIXELS_ONLY = frozenset({
    "draw_pixels", "draw_pixel_map", "draw_line", "draw_polyline", "draw_curve",
    "draw_rectangle", "draw_ellipse", "draw_ellipse_in_box", "fill_area", "fill_layer",
    "clear_layer",
})


def _label_for(tool: str | None, said: str = "") -> str:
    """What the Undo button says a step was: a hand change by tool, or Claude's turn by
    the first words of the message that started it."""
    if tool is not None:
        return "You: " + tool.replace("_", " ")
    words = " ".join(said.split())
    return "Claude: " + (words[:57] + "..." if len(words) > 60 else words)


def _log_turn(calls: dict[str, int], searches: list[str]) -> None:
    """One line in the studio's log: the tools a turn called and how often, and what it
    searched the tool list for. Names, counts and search words only. Never raises."""
    if not calls and not searches:
        return
    used = ", ".join(f"{name} x{count}" for name, count in sorted(calls.items())) or "none"
    line = f"aseprite-studio: tools this turn: {used}"
    if searches:
        # Search words are short and chosen by the model; cut and made printable anyway.
        shown = ["".join(c if c.isprintable() else " " for c in query)[:80] for query in searches]
        line += f"; tool searches ({len(searches)}): " + "; ".join(repr(q) for q in shown[:20])
    with contextlib.suppress(Exception):
        print(line, file=sys.stderr)


def _sprite_size(filename: str) -> tuple[int, int] | None:
    """A sprite's width and height from its file header, or None when it cannot be read."""
    try:
        head = asefile.read_header(resolve_path(filename))
    except Exception:
        return None
    return None if head is None else (head.width, head.height)


def _review_scale(longest: int) -> int:
    """The render_preview scale that brings a panel's long edge to REVIEW_PANEL pixels
    or a little more (under twice that), within the scale limit of 1 to 32."""
    return max(1, min(32, -(-REVIEW_PANEL // max(1, longest))))


def _draws(tool: str) -> bool:
    return not tool.startswith(("export_", "validate_")) and tool not in _NOT_DRAWING


def _replayable(content: list[Any], *, cut_off: bool) -> tuple[list[Any], list[Any]]:
    """What of a reply goes back into the history, and which tool calls in it to run.

    Two things the API sends that cannot simply be echoed. After a fallback to another
    model, blocks from before the last `fallback` marker follow the API's own table:
    text and the marker stay, thinking and client tool calls from the model that
    stepped aside are dropped, and a server tool call stays only with its result.
    And a reply cut off at the output limit can end in thinking that was never
    signed, which is dropped from the end.
    """
    kinds = [getattr(block, "type", None) for block in content]
    last = max((i for i, kind in enumerate(kinds) if kind == "fallback"), default=-1)
    answered = {getattr(block, "tool_use_id", None) for block in content}
    kept: list[Any] = []
    for index, (block, kind) in enumerate(zip(content, kinds, strict=True)):
        if index < last:
            if kind in ("thinking", "redacted_thinking", "connector_text", "tool_use"):
                continue
            if kind == "server_tool_use" and getattr(block, "id", None) not in answered:
                continue
        kept.append(block)
    if cut_off:
        while kept and getattr(kept[-1], "type", None) in ("thinking", "redacted_thinking"):
            kept.pop()
    return kept, [block for block in kept if getattr(block, "type", None) == "tool_use"]


def _tool_result(tool_use_id: str, content: Any, *, is_error: bool = False) -> dict[str, Any]:
    block: dict[str, Any] = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block


class Session:
    """One conversation, its spend, and the undo history of the files it touched."""

    provider = "anthropic"
    replay_notice = (
        "This conversation was saved under a different model or a different version of "
        "the studio, so Claude does not remember it and starts fresh. The conversation "
        "is still shown, and your files are as you left them."
    )

    def usage_event(self, usage: Usage | None = None) -> dict[str, Any]:
        return (usage if usage is not None else self.usage).as_event()

    def _saved_messages(self) -> list[dict[str, Any]]:
        return self.messages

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
        needs_key: bool = True,
        conversations: Any = None,
        history_note: str | None = None,
    ) -> None:
        # The one place the studio's folder is closed to every tool: the model's calls and
        # every page route (edits, previews, pixels, exports) reach files through
        # `config.resolve`, which from here on refuses any path inside `.studio`.
        core_config.reserve_folder(FOLDER)
        self._client_factory = client_factory
        self._client: Any = None
        self.model = model or os.environ.get("ASEPRITE_STUDIO_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.environ.get("ASEPRITE_STUDIO_EFFORT") or DEFAULT_EFFORT
        # A model or effort named at launch (argument or environment) is what this run
        # uses; otherwise the open conversation's own choice comes back with it.
        self._launch_choice = {
            "model": bool(model or os.environ.get("ASEPRITE_STUDIO_MODEL")),
            "effort": bool(effort or os.environ.get("ASEPRITE_STUDIO_EFFORT")),
        }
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
        # False when the client is not one that takes a key: the demo's scripted stand-in.
        # The page holds Send back while a key is needed and none is known, and must not
        # hold it back for a session that was never going to use one.
        self.needs_key = needs_key
        # Notes the person keeps for the whole project, given to the model once at the
        # start of each conversation.
        self.style = ""
        self._styled = False
        # Reference images waiting to go with the next message.
        self._attached: list[dict[str, Any]] = []
        self._queue = threading.Lock()      # guards the attachments, which requests add to
        self._wrote: list[tuple[str, int]] = []
        # What the last review pass cost, to skip one the spending limit has no room for.
        self._review_cost = 0.0
        # For the studio's log at the end of a turn: tools called, by name and count,
        # and what the model searched the tool list for. Never arguments or results.
        self._calls: dict[str, int] = {}
        self._searches: list[str] = []
        self._last_said = ""
        self._save_warned = False
        self._view = ""
        # Where the conversation is kept between runs, if anywhere.
        self._store = store
        # What the person did by hand since the model last looked, told to it once at
        # the start of its next turn so it does not build on a picture that has moved.
        self._since: list[str] = []
        # The conversations kept in the workspace (`project.Conversations`), when there
        # are several; then `_store` is not used. The one open is `conversation_id`.
        self._conversations = conversations
        self.conversation_id: str | None = None
        self.title = ""
        self._created = 0.0
        # What this conversation has cost, across runs; `usage` is this run's, which the
        # spending limit reads.
        self.conversation_usage = Usage()
        # The files this conversation worked on, workspace-relative, and the SHA-256 of
        # each as its last turn left it. Compared at the start of the next turn, so a
        # change made in another conversation or outside the studio is said once.
        self._files: dict[str, str] = {}
        self._known: set[Any] = set()
        # Said on the page when the undo history is not the one kept in the workspace.
        self.history_note = history_note
        # Said on the page when an older conversation.json was left alone.
        self.conversation_note: str | None = None
        self._busy = threading.Lock()
        self._cancel = threading.Event()

    # -- state the page reads ----------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._busy.locked()

    def stop(self) -> None:
        """Ask the running turn to end at the next safe point."""
        self._cancel.set()

    def close(self, wait: float = 5.0) -> None:
        """At exit: end the running turn, then tidy away the undo folder. Never raises.

        The folder is only touched once no turn, undo or stroke is running, since one
        could be copying into it or moving a file aside. One that does not stop within
        `wait` seconds leaves the folder where it is; the next start removes it once
        this process has gone. The session is not released afterwards: nothing more is
        to be written through it.
        """
        self.stop()
        if not self._busy.acquire(timeout=wait):
            return
        # Tidying up is never a reason not to exit; a stand-in history in a test, or a
        # surprise, ends here.
        with contextlib.suppress(Exception):
            self.checkpoints.close()

    def reset(self) -> None:
        """Start a new conversation. Spend and undo history carry over.

        With several conversations kept, the one open is saved and stays in the list:
        New chat deletes nothing. Raises ValueError at the cap on conversations.
        """
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            if self._conversations is not None:
                self.save()
                ident = self._conversations.create(self.model, self.effort)
                self._adopt({}, ident)
                return
            self.messages.clear()
            self.events.clear()
            self._styled = False
            self._answered = False
            if self._store is not None:
                self._store.forget()
        finally:
            self._busy.release()

    # -- several conversations --------------------------------------------------------

    def _adopt(self, saved: dict[str, Any], ident: str | None) -> str:
        """Make `saved` the conversation open. Returns `none`, `all` or `transcript`."""
        self.messages.clear()
        self.events.clear()
        self._styled = self._answered = False
        self._since.clear()
        self._known.clear()
        self.conversation_id = ident
        self.title = saved.get("title") or ""
        self._created = saved.get("created") if isinstance(saved.get("created"), (int, float)) \
            else time.time()
        self.conversation_usage = Usage.from_saved(saved.get("usage"))
        self._files = dict(saved.get("files") or {})
        if not saved.get("events"):
            return "none"
        self.events[:] = saved["events"]
        if self._replay(saved):
            return "all"
        self._record({"type": "notice", "text": self.replay_notice})
        return "transcript"

    def _replay(self, saved: dict[str, Any]) -> bool:
        """Take a saved history back if it can be sent again; see `project.fingerprint`."""
        request = self._request()
        if saved.get("fingerprint") != fingerprint(request):
            return False
        messages = saved["messages"]
        if saved.get("wording") != wording(request):
            messages = without_thinking(messages)
        self.messages[:] = messages
        self._answered = bool(self.messages)
        # Notes edited between runs go out again; notes that are as they were do not.
        self._styled = bool(self.messages) and saved.get("style") == self.style
        return True

    def _take_choices(self, saved: dict[str, Any], *, keep_launch: bool = False) -> bool:
        """Use the model and effort `saved` was last set to. Returns True when the model
        changed. With `keep_launch`, a choice named at launch is kept instead."""
        changed = False
        model, effort = saved.get("model"), saved.get("effort")
        if effort is None and saved.get("id"):      # a saved conversation, with no effort kept
            effort = UNRECORDED_EFFORT
        if not (keep_launch and self._launch_choice["model"]) and isinstance(model, str) \
                and _MODEL_ID.fullmatch(model) and model != self.model:
            self.model, changed = model, True
        if not (keep_launch and self._launch_choice["effort"]) and effort in EFFORTS:
            self.effort = effort
        return changed

    def conversations(self) -> dict[str, Any] | None:
        """The list the page shows, or None when only one conversation is kept."""
        if self._conversations is None:
            return None
        return self._conversations.listing()

    def open_conversation(self, ident: Any) -> dict[str, Any]:
        """Switch to another saved conversation. Raises ValueError for a bad id."""
        if self._conversations is None:
            raise ValueError("This studio keeps one conversation.")
        if not isinstance(ident, str) or not CONVERSATION_ID.fullmatch(ident):
            raise ValueError("That is not a conversation id.")
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            if ident == self.conversation_id:
                return {"restored": "same", "model": self.model, "adopted": False}
            saved = self._conversations.load(ident)
            if saved is None:
                raise ValueError("There is no such conversation, or its file could not be read.")
            self.save()
            # Its history was made with that model, and is only replayed to that model;
            # the effort is the one it was last set to.
            adopted = self._take_choices(saved)
            restored = self._adopt(saved, ident)
            if adopted:
                self._record({"type": "notice", "text": (
                    f"This conversation was made with {self.model}, so the studio switched "
                    "to it. Change the model in Settings if you want another.")})
            # The active id is written last: a crash before here leaves the old one open.
            self._conversations.set_active(ident)
            return {"restored": restored, "model": self.model, "adopted": adopted}
        finally:
            self._busy.release()

    def rename_conversation(self, ident: Any, title: Any) -> None:
        if self._conversations is None:
            raise ValueError("This studio keeps one conversation.")
        if not isinstance(ident, str) or not CONVERSATION_ID.fullmatch(ident):
            raise ValueError("That is not a conversation id.")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_TITLE \
                or any(ord(c) < 32 for c in title):
            raise ValueError(f"A title is one line of up to {MAX_TITLE} characters.")
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            if ident == self.conversation_id:
                self.title = title.strip()
                self.save()
            else:
                self._conversations.rename(ident, title.strip())
        finally:
            self._busy.release()

    def delete_conversation(self, ident: Any) -> None:
        """Delete a saved conversation. Deleting the open one opens a new one first."""
        if self._conversations is None:
            raise ValueError("This studio keeps one conversation.")
        if not isinstance(ident, str) or not CONVERSATION_ID.fullmatch(ident):
            raise ValueError("That is not a conversation id.")
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            if ident == self.conversation_id:
                self.save()
                fresh = self._conversations.create(self.model, self.effort)
                self._adopt({}, fresh)
            self._conversations.delete(ident)
        finally:
            self._busy.release()

    def _stale(self) -> str | None:
        """The line about files that moved on since this conversation's last turn."""
        changed, gone = [], []
        workspace = config.workspace()
        for rel, sha in list(self._files.items()):
            path = workspace_file(rel, workspace)
            if path is None:
                continue
            try:
                now = file_hash(path)
            except OSError:
                continue
            if now is None:
                gone.append(rel)
            elif now != sha:
                changed.append(rel)
        return _stale_line(changed, gone) if changed or gone else None

    def _remember_files(self, paths: Any = None) -> None:
        """Take the hashes of the files this conversation knows, as they are now.

        With `paths`, only those of them it already knows (after a change of the
        person's own, which `_since` tells it about). Never raises.
        """
        if self._conversations is None:
            return
        workspace = config.workspace()
        wanted = set(self._known) if paths is None else set(paths)
        if paths is None:
            wanted |= {path for rel in self._files if (path := workspace_file(rel, workspace))}
        for path in wanted:
            rel = relative_name(path, workspace)
            if rel is None or (paths is not None and rel not in self._files):
                continue
            try:
                sha = file_hash(path)
            except OSError:
                continue
            self._files.pop(rel, None)
            if sha is not None:
                self._files[rel] = sha          # newest last, so the cap drops the oldest
        while len(self._files) > MAX_KNOWN_FILES:
            self._files.pop(next(iter(self._files)))
        if paths is None:
            self._known.clear()

    def save(self) -> None:
        """Keep the conversation as it stands. Called after every round of a turn."""
        if self._conversations is not None:
            if self.conversation_id is None:
                return
            kept = self._conversations.save(self.conversation_id, {
                "title": self.title, "created": self._created, "updated": time.time(),
                "model": self.model, "effort": self.effort,
                "usage": asdict(self.conversation_usage), "files": self._files,
                "fingerprint": fingerprint(self._request()), "wording": wording(self._request()),
                "style": self.style if self._styled else None,
                "messages": self._saved_messages(), "events": self.events})
        elif self._store is None:
            return
        else:
            kept = self._store.save(fingerprint=fingerprint(self._request()), messages=self._saved_messages(),
                                    events=self.events, style=self.style if self._styled else None,
                                    wording=wording(self._request()))
        if not kept and not self._save_warned:
            self._save_warned = True
            self._record({"type": "error", "text": (
                "This conversation has grown too large to keep saving, so closing the studio "
                "now would lose what was said since the last save. Your sprite files are safe. "
                "Start a new chat to carry on with saving."
            )})

    def restore(self) -> str:
        """Bring back the saved conversation. Returns `none`, `all` or `transcript`.

        The transcript always comes back. The history Claude is sent comes back only
        when it was produced under this exact model, prompt and tool list; see
        `project.py` for why.
        """
        if self._conversations is not None:
            ident = self._conversations.active
            saved = self._conversations.load(ident) if ident else None
            if saved is None:
                ident = self._conversations.create(self.model, self.effort)
                saved = {}
            # The conversation's own model and effort come back with it, unless this run
            # was started with one named, which then wins: a different model only means
            # the history is not replayed.
            self._take_choices(saved, keep_launch=True)
            return self._adopt(saved, ident)
        saved = self._store.load() if self._store is not None else None
        if not saved or not saved["events"]:
            return "none"
        self.events[:] = saved["events"]
        if self._replay(saved):
            return "all"
        self._record({"type": "notice", "text": self.replay_notice})
        return "transcript"

    def forget_client(self) -> None:
        """Drop the client so the next turn builds one with whatever key is current."""
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            self._client = None
        finally:
            self._busy.release()

    def undo(self, force: bool = False,
             after: Callable[[dict[str, list[str]]], None] | None = None) -> dict[str, list[str]]:
        """Raises `history.OutsideChange` when a file was changed outside the studio
        since the step and `force` is not given. `after` gets what moved, still under the
        lock (the web page takes the files' stamps there)."""
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            moved = self.checkpoints.undo(force=True) if force else self.checkpoints.undo()
            self._remember_files([*map(Path, moved["restored"]), *map(Path, moved["removed"])])
            if moved["restored"] or moved["removed"]:
                # The model's history still describes the files as it left them, and it
                # would otherwise build on work that is no longer there.
                self._since.append(
                    "I undid the last change. These files are back as they were before it: "
                    f"{', '.join(moved['restored']) or 'none'}. These files it created are "
                    f"gone: {', '.join(moved['removed']) or 'none'}."
                )
                self._record({"type": "notice", "text": "Undid the last change."})
            if after is not None:
                after(moved)
            return moved
        finally:
            self._busy.release()

    def redo(self, force: bool = False,
             after: Callable[[dict[str, list[str]]], None] | None = None) -> dict[str, list[str]]:
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            moved = self.checkpoints.redo(force=True) if force else self.checkpoints.redo()
            self._remember_files([*map(Path, moved["restored"]), *map(Path, moved["removed"])])
            if moved["restored"] or moved["removed"]:
                # Told for the same reason as an undo: the model last heard that this
                # work was gone, and would otherwise draw it again or work around it.
                self._since.append(
                    "I redid the change I had undone. These files are back as that change "
                    f"left them: {', '.join(moved['restored']) or 'none'}. These files are "
                    f"gone again: {', '.join(moved['removed']) or 'none'}."
                )
                self._record({"type": "notice", "text": "Redid the change."})
            if after is not None:
                after(moved)
            return moved
        finally:
            self._busy.release()

    @property
    def attached(self) -> list[dict[str, Any]]:
        """What is waiting to go with the next message, without the image data."""
        return [{"name": a["name"], "path": a["path"]} for a in self._attached]

    def attach(self, attachment: dict[str, Any]) -> None:
        """Queue a reference image: name, workspace path, size, media type and data."""
        with self._queue:
            if len(self._attached) >= MAX_ATTACHMENTS:
                raise ValueError(f"A message can carry up to {MAX_ATTACHMENTS} reference images.")
            self._attached.append(attachment)

    def detach(self, path: str) -> None:
        with self._queue:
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
            if model and model != self.model and self.messages:
                # The thinking in a history is bound to the model that produced it, so
                # the history is not replayed to another one: the same rule a restart
                # applies. The transcript stays on screen.
                self.messages.clear()
                self._styled = self._answered = False
                self._record({"type": "notice", "text": (
                    f"Switched to {model}. Claude starts fresh from here and does not "
                    "remember the conversation above. Your files are as they were."
                )})
            self.model = model or self.model
            self.effort = effort or self.effort
            if spend_cap is not None:
                self.spend_cap = float(spend_cap)
            if review_passes is not None:
                self.review_passes = review_passes
            if (model or effort) and self._conversations is not None:
                # Kept with the conversation now, not at its next turn, so switching
                # away and back, or restarting, finds the choice as it was left.
                self.save()
        finally:
            self._busy.release()

    def manual(self, name: str, arguments: dict[str, Any], note: str = "",
               check: Callable[[], None] | None = None,
               after: Callable[[], None] | None = None) -> Any:
        """Run one tool for the person, not the model: a stroke, a new frame, an export.

        It goes through the same toolbox, so the same validation applies, and a call
        that writes is its own undo step. `note` is what the model is told about it.
        `check` runs first, holding the lock, and may raise to refuse the call before
        anything is touched (the web page's stamp comparison, issue 303); `after` runs
        once the tool has run, still holding it, whether the tool succeeded or not.
        """
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            if check is not None:
                check()
            if self._read_only is None:
                self._read_only = self._tools.read_only_names()
            writes = name not in self._read_only
            if writes:
                self.checkpoints.begin_turn(label=_label_for(name),
                                            conversation=self.conversation_id)
                try:
                    self.checkpoints.before_write(arguments)
                except OSError as exc:
                    self.checkpoints.discard_turn()
                    return default_toolbox.Outcome(
                        content=[], is_error=True,
                        text=f"Not done: the studio could not copy a file aside for undo ({exc}).")
            outcome = self._tools.call(name, arguments)
            if writes and outcome.is_error:
                # Nothing was written, so there is nothing for Undo to take back.
                self.checkpoints.discard_turn()
            elif writes:
                self.checkpoints.end_turn()
                self._remember_files(named_files(arguments))
            if writes and note and not outcome.is_error:
                self._noted(note)
            if after is not None:
                after()
            return outcome
        finally:
            self._busy.release()

    def manual_steps(self, steps: Callable[[Callable[[str, dict[str, Any]], Any]], Any],
                     note: str = "", label: str = "You: a change",
                     check: Callable[[], None] | None = None,
                     after: Callable[[], None] | None = None) -> Any:
        """Several tool calls for the person as one undo step, such as a new tile and its
        pixels. `steps` gets a `run(name, arguments)` and returns the outcome to report.

        Each call is checked by the same toolbox as `manual`. The turn is dropped only when
        no call succeeded; once one has, Undo takes back all of it, so a later call that
        fails cannot leave half a change that Undo does not know about. For the same
        reason `note` is recorded whenever a call succeeded, saying so when a later one
        failed.
        """
        if not self._busy.acquire(blocking=False):
            raise Busy("a turn is running")
        try:
            if check is not None:
                check()
            self.checkpoints.begin_turn(label=label, conversation=self.conversation_id)
            wrote = False
            touched: list[Any] = []

            def run(name: str, arguments: dict[str, Any]) -> Any:
                nonlocal wrote
                touched.extend(named_files(arguments))
                try:
                    self.checkpoints.before_write(arguments)
                except OSError as exc:
                    return default_toolbox.Outcome(
                        content=[], is_error=True,
                        text=f"Not done: the studio could not copy a file aside for undo ({exc}).")
                outcome = self._tools.call(name, arguments)
                wrote = wrote or not outcome.is_error
                return outcome

            outcome = steps(run)
            if not wrote:
                self.checkpoints.discard_turn()
            else:
                self.checkpoints.end_turn()
                self._remember_files(touched)
            if wrote and note:
                # The model hears of anything that was written, finished or not, or its
                # picture of the file would miss a change Undo can take back.
                self._noted(note if not outcome.is_error else
                            f"{note} It stopped part way, so only some of it was done.")
            if after is not None:
                after()
            return outcome
        finally:
            self._busy.release()

    def _noted(self, note: str) -> None:
        """Tell the model, on its next turn, what the person changed by hand."""
        if note not in self._since:
            self._since.append(note)
        last = self.events[-1] if self.events else None
        if not (last and last.get("type") == "manual" and last.get("text") == note):
            self._record({"type": "manual", "text": note})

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
            # A breakpoint of its own, so that a compaction, which rewrites everything
            # after the system prompt, does not also make the tools and the system
            # prompt be written to the cache again.
            # Written for an hour: the tools and this text are the same on every request,
            # so a pause between turns longer than five minutes does not write them again.
            # The hour marker comes first, as a longer lifetime must; the conversation's
            # own marker below stays at five minutes.
            "system": [{"type": "text", "text": SYSTEM + _FIND_THE_REST if searching else SYSTEM,
                        "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
            "tools": self._definitions,
            "messages": self.messages,
            # Caches up to the last block of each request, so the tool list (the bulk of
            # every request) and the conversation so far are read back at a fraction of
            # the price on the next step.
            "cache_control": {"type": "ephemeral"},
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": self.effort},
            # On every request, a restored conversation's included: a history that holds
            # a compaction block is only understood with the beta on.
            "context_management": {"edits": [{
                "type": "compact_20260112",
                "trigger": {"type": "input_tokens", "value": compact_at(self.model)},
                "instructions": _COMPACTION,
            }]},
            "betas": [COMPACTION_BETA],
        }
        if self.model in FALLBACK_MODELS:
            request["betas"] = [FALLBACK_BETA, COMPACTION_BETA]
            request["fallbacks"] = "default"
        return request

    def run_turn(self, text: str, listener: Emit | None = None, view: str = "") -> str:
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
                event = {**event, "text": openai_keys.redact(redact(event["text"]))}
            if event["type"] != "arriving":     # only for the working line, never replayed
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
            self._view = view
            self._calls, self._searches = {}, []
            reason = self._turn(text, emit)
            emit({"type": "done", "reason": reason})
            return reason
        finally:
            _log_turn(self._calls, self._searches)
            try:
                self.checkpoints.end_turn()
                self._remember_files()
                self.save()
            finally:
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

        if not self.title and text.strip():
            self.title = text.strip().splitlines()[0][:60]
        self.checkpoints.begin_turn(label=_label_for(None, text), conversation=self.conversation_id)
        self._wrote = []
        content, put_back = self._opening(text)
        self.messages.append({"role": "user", "content": content})
        reason = self._steps(emit, len(self.messages) - 1, put_back)

        # The critic's look. Only after a turn that finished and drew something, and
        # each pass only if the one before it changed the drawing again. The request,
        # the effort and the tools stay exactly as for the turn, and earlier pictures
        # stay in the history: changing any of them would throw the prompt cache away.
        done = 0
        while reason == "end" and self._wrote and done < self.review_passes:
            if self._cancel.is_set() or self._last_said.endswith("?"):
                break       # stopped, or Claude asked something: the person answers first
            if self.spend_cap is not None and self.usage.cost >= self.spend_cap:
                break
            if self.spend_cap is not None and self.spend_cap - self.usage.cost < self._review_cost:
                emit({"type": "notice", "text": (
                    f"The review pass was skipped: the last one cost about "
                    f"${self._review_cost:.2f}, more than is left under the spending limit."
                )})
                break
            done += 1
            frames: list[tuple[str, int]] = []
            for drawn in reversed(self._wrote):
                if drawn not in frames:
                    frames.append(drawn)
            review = self._review(frames[:REVIEW_FRAMES], done, text, emit)
            if review is None:
                break
            # Its own undo step, so Undo takes back the review alone and keeps the turn.
            self.checkpoints.end_turn()
            self.checkpoints.begin_turn(label="Claude: review pass", conversation=self.conversation_id)
            self._wrote = []
            self.messages.append({"role": "user", "content": review})
            before = self.usage.cost
            reason = self._steps(emit, len(self.messages) - 1, limit=REVIEW_STEPS)
            self._review_cost = max(0.0, self.usage.cost - before)
            # Kept on the pass's own event in the transcript, and told to the page.
            for event in reversed(self.events):
                if event.get("type") == "review":
                    event["cost"] = round(self._review_cost, 4)
                    break
            emit({"type": "review_cost", "number": done, "cost": round(self._review_cost, 4),
                  "rough": self.usage.rough})
        return reason

    @property
    def last_review_cost(self) -> float | None:
        """What the last review pass cost, for the page to show beside the review switch;
        None before one has run."""
        return round(self._review_cost, 4) if self._review_cost > 0 else None

    def _opening(self, text: str) -> tuple[Any, Callable[[], None]]:
        """What the model is sent for this message, and how to take that back.

        Besides the person's words it carries what they did by hand since the last
        turn, the project's style notes once per conversation, and any reference images.
        If the request fails before anything is answered, all three are put back so the
        next attempt carries them again.
        """
        with self._queue:
            since, attached = list(self._since), list(self._attached)
            self._attached.clear()
        styled = bool(self.style) and not self._styled
        parts: list[str] = []
        blocks: list[dict[str, Any]] = []
        stale = self._stale()
        if stale:
            parts.append(stale)
        if since:
            parts.append("[studio] Since your last turn: " + " ".join(since))
        if self._view:
            parts.append("[studio] On my screen right now: " + self._view)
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

    def _review(self, frames: list[tuple[str, int]], number: int, asked: str,
                emit: Emit) -> list[dict[str, Any]] | None:
        """The frames as they stand, their measurements and, for a small frame, its
        pixel map, as a message asking for a critique. None when nothing could be shown."""
        content: list[dict[str, Any]] = []
        images: list[dict[str, Any]] = []
        sections: list[str] = []
        names: list[str] = []
        for filename, frame in frames:
            where = filename if frame == 1 else f"{filename}, frame {frame}"
            size = _sprite_size(filename)
            scale = 8 if size is None else _review_scale(max(size))
            picture = self._tools.call("render_preview", {
                "filename": filename, "frame": frame, "scale": scale,
                "views": ["color", "value", "silhouette", "actual"]})
            if picture.is_error:
                continue
            content.extend(picture.content)
            images.extend(picture.images)
            names.append(where)
            measured = self._tools.call("assess_sprite", {"filename": filename, "frame": frame})
            section = f"{where}:\n" + (("The measurements could not be taken: " + measured.text)
                                       if measured.is_error else measured.text)
            if size is not None and max(size) <= REVIEW_MAP_SIDE:
                drawn = self._tools.call("get_pixels", {"filename": filename, "frame": frame,
                                                        "format": "map"})
                if not drawn.is_error:
                    section += "\n\nIts pixel map:\n" + drawn.text
            sections.append(section)
        if not names:
            return None
        where = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        emit({"type": "review", "text": f"Review pass {number}: Claude is looking over {where}.",
              "images": images})
        quoted = " ".join(asked.split())
        if len(quoted) > MAX_ASKED:
            quoted = quoted[:MAX_ASKED] + "..."
        words = _REVIEW.format(number=number, where=where, asked=quoted,
                               frames="\n\n".join(sections))
        return [*content, {"type": "text", "text": words}]

    def _steps(self, emit: Emit, opened_at: int, put_back: Callable[[], None] | None = None,
               limit: int = MAX_STEPS) -> str:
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

        for _ in range(limit):
            if self._cancel.is_set():
                emit({"type": "notice", "text": "Stopped."})
                return abandon("stopped")
            if self.spend_cap is not None and self.usage.cost >= self.spend_cap:
                emit({"type": "notice", "urgent": True, "text": (
                    f"This session has reached its spending limit of ${self.spend_cap:.2f}, so "
                    "the studio did not ask Claude for more. Raise the limit from the cost "
                    "meter at the top if you want to go on."
                )})
                return abandon("spend_cap")

            response = None
            live: Any = None
            try:
                with self._client.beta.messages.stream(**self._request()) as stream:
                    live = stream
                    arriving = _Arriving(emit)
                    for event in stream:
                        if self._cancel.is_set():
                            break
                        if event.type == "text":
                            emit({"type": "text", "text": event.text})
                        elif event.type == "thinking":
                            emit({"type": "thinking", "text": event.thinking})
                        else:
                            arriving.see(event)
                    else:
                        response = stream.get_final_message()
            except UnicodeError:
                # Raised while the request was being encoded, before anything was sent.
                # It is a ValueError too, and must not be taken for a bad tool call.
                emit({"type": "error", "text": (
                    "That message has a character in it that cannot be sent. Retype it "
                    "without pasted symbols or emoji fragments and send it again."
                )})
                return abandon("error")
            except ValueError as exc:
                # A tool input the SDK could not parse at all. It raised before the
                # tool_use block completed, so there is no call to answer: ask again.
                self._count_unfinished(live, emit)
                json_retries += 1
                if json_retries > 2:
                    emit({"type": "error", "text": f"Claude kept sending a malformed tool call: {exc}"})
                    return abandon("error")
                continue
            except Exception as exc:
                self._count_unfinished(live, emit)
                if self._falls_back_to_all_tools(exc):
                    emit({"type": "notice", "text": (
                        "Claude did not accept the short tool list, so the studio is sending "
                        "every tool instead. Each step of this conversation will cost "
                        "noticeably more."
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
                self._count_unfinished(live, emit)
                emit({"type": "notice", "text": "Stopped."})
                return abandon("stopped")

            answered_by = getattr(response, "model", None) or self.model
            for block in response.content:
                # What the model searched the tool list for, for the studio's log.
                if getattr(block, "type", None) == "server_tool_use":
                    query = getattr(block, "input", None)
                    query = query.get("query") if isinstance(query, dict) else None
                    if isinstance(query, str):
                        self._searches.append(query)
            self.usage.add(response.usage, answered_by, self.model)
            self.conversation_usage.add(response.usage, answered_by, self.model)
            emit(self.usage.as_event())
            if response.stop_reason is None:
                # The stream ended without the message being closed. What arrived may
                # stop in the middle of a tool call or a thinking block, and a history
                # holding half of either is one the API will not take again.
                emit({"type": "error", "text": (
                    "Claude's reply was cut off before it finished, so none of it was kept. "
                    "Send the message again."
                )})
                return abandon("error")
            self._answered = True

            if response.stop_reason == "refusal":
                if any(getattr(block, "type", None) == "compaction"
                       and getattr(block, "content", None) is None for block in response.content):
                    # The docs describe this for a summary that safeguards blocked: the
                    # block comes back empty and the request is refused. The person asked
                    # for nothing wrong, and every later message would meet the same
                    # wall, so say what happened and what gets past it. (Not yet seen
                    # against the live API.)
                    emit({"type": "notice", "urgent": True, "text": (
                        "This conversation has grown too long to carry on, and it could "
                        "not be summarised. Start a new chat; your files are as they are."
                    )})
                    return abandon("refusal")
                details = getattr(response, "stop_details", None)
                why = getattr(details, "explanation", None) or "no reason was given"
                emit({"type": "notice", "text": f"Claude declined this request: {why}"})
                return abandon("refusal")

            truncated = response.stop_reason == "max_tokens"
            content, tool_uses = _replayable(response.content, cut_off=truncated)
            if not content:
                # An empty reply is a real thing the API sends, most often right after
                # tool results. An assistant message with nothing in it cannot be sent
                # back, so it is not kept; the turn is simply over.
                return abandon("end") if len(self.messages) - 1 == opened_at else "end"
            self.messages.append({"role": "assistant", "content": content})
            if self._compacted():
                # The style notes went out in a message that has just been summarised
                # away. The summary is asked to keep them, but nothing makes it, so
                # they go out again with the next message.
                self._styled = False
                # The opening message was summarised away with the rest, so there is no
                # message of this turn left to take back: an abandon from here on must
                # leave the history as it is.
                opened_at = -1
                emit({"type": "notice", "text": (
                    "The conversation had grown long, so Claude summarised the older part "
                    "of it to carry on. All of it is still shown here."
                )})
            if response.stop_reason == "pause_turn":
                continue
            self._last_said = " ".join(
                block.text for block in content if getattr(block, "type", None) == "text").strip()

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
            f"Stopped after {limit} steps without finishing. Say what to do next."
        )})
        return "max_steps"

    def _compacted(self) -> bool:
        """Drop what the newest reply's compaction block summarised. True if it did.

        The API ignores everything before a compaction block, so keeping it would only
        make each request larger to send and the saved conversation larger to write.
        The block, and the reply holding it, stay exactly as they came: from the block
        on, the API checks the history against what it sent, and an edited or moved
        block is refused. A block whose `content` is None is a summary that failed,
        which the API treats as nothing, so then nothing is dropped.

        The tools found by tool search before the block are gone from the model's
        context too. Nothing here can put them back; the summary instructions ask the
        model to note their names so it can search for them again.
        """
        reply = self.messages[-1]["content"]
        if isinstance(reply, str) or not any(
                getattr(block, "type", None) == "compaction"
                and getattr(block, "content", None) is not None for block in reply):
            return False
        del self.messages[:-1]
        return True

    def _count_unfinished(self, stream: Any, emit: Emit) -> None:
        """Count a request that was stopped or failed part way: it was billed all the same."""
        try:
            partial = stream.current_message_snapshot
        except Exception:
            return      # nothing had arrived, or this is not a stream that keeps one
        usage = getattr(partial, "usage", None)
        if usage is None:
            return
        answered_by = getattr(partial, "model", None) or self.model
        self.usage.add(usage, answered_by, self.model)
        self.conversation_usage.add(usage, answered_by, self.model)
        self.usage.rough = self.conversation_usage.rough = True
        emit(self.usage.as_event())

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
        said = str(exc).lower()
        if not isinstance(exc, anthropic.BadRequestError) or not (
                "defer_loading" in said or "tool_search" in said):
            # Only a refusal of the short list itself, the search tool or a deferred
            # definition. Any other malformed request (an image too large, an effort this
            # model does not take, a context_management setting, a tool reference) would
            # be refused again with every tool loaded, at four times the price.
            return False
        self.tool_loading = "all"
        self._definitions = None
        return True

    def _begin_dispatch(self, *, writing: bool = False) -> bool:
        return True

    def _run_tool(self, block: Any, emit: Emit) -> dict[str, Any]:
        arguments = block.input

        def stopped() -> dict[str, Any]:
            message = "Not run: stopped."
            emit({"type": "tool_result", "id": block.id, "is_error": True, "text": message, "images": []})
            return _tool_result(block.id, message, is_error=True)

        emit({"type": "tool_call", "id": block.id, "name": block.name, "input": arguments})
        if self.provider == "openai" and self._cancel.is_set():
            return stopped()
        # What this conversation has worked on, read or written, for `_stale`.
        self._known.update(named_files(arguments))
        writes = block.name not in (self._read_only or ())
        keep = self.checkpoints.checkpoint_paths() if writes and self.provider == "openai" else None

        def discard_prepared_paths() -> None:
            if keep is not None:
                try:
                    self.checkpoints.discard_prepared_paths(keep)
                except OSError:
                    # The in-memory rollback already happened. end_turn will retry
                    # writing the index; never start the skipped tool to match it.
                    emit({"type": "error", "text": "Studio could not save the undo checkpoint rollback."})

        if writes:
            try:
                self.checkpoints.before_write(arguments)
            except OSError as exc:
                discard_prepared_paths()
                message = (f"Not run: the studio could not copy a file aside for undo ({exc}), "
                           "and it does not write without one.")
                emit({"type": "tool_result", "id": block.id, "is_error": True,
                      "text": message, "images": []})
                return _tool_result(block.id, message, is_error=True)

        # Stop can arrive while the checkpoint is copied. Recheck at the last
        # possible point so a completed copy cannot cause an unstarted write.
        if not self._begin_dispatch(writing=writes):
            discard_prepared_paths()
            return stopped()
        self._calls[block.name] = self._calls.get(block.name, 0) + 1
        outcome = self._tools.call(block.name, arguments)
        emit({"type": "tool_result", "id": block.id, "is_error": outcome.is_error,
              "text": outcome.text, "images": outcome.images})
        if writes:
            filename = arguments.get("filename") if isinstance(arguments, dict) else None
            if isinstance(filename, str) and not outcome.is_error and _draws(block.name) \
                    and filename.lower().endswith((".aseprite", ".ase")):
                frame = arguments.get("frame")
                self._wrote.append((filename, frame if isinstance(frame, int) and frame > 0 else 1))
            frame = arguments.get("frame") if isinstance(arguments, dict) else None
            emit({"type": "files", "filename": filename if isinstance(filename, str) else None,
                  "pixels_only": block.name in _PIXELS_ONLY,
                  "frame": frame if isinstance(frame, int) and not isinstance(frame, bool)
                  and frame > 0 else 1})
        return _tool_result(block.id, outcome.content, is_error=outcome.is_error)


OPENAI_MODELS = ("gpt-4.1-mini",)
OPENAI_WORKSPACE_ONLY = (
    "OpenAI Studio requires workspace-only paths. Unset ASEPRITE_MCP_ALLOW_ABSOLUTE and start it again."
)
_OPENAI_STEPS = 10
_OPENAI_OUTPUT_TOKENS = 4096
_OPENAI_CONTEXT_BYTES = 8 * 1024 * 1024


class OpenAISession(Session):
    """Opt-in, one model and the same local editing/undo guard as the default session."""

    provider = "openai"
    replay_notice = (
        "The prior transcript is visible, but OpenAI starts with fresh context after reopening. "
        "Earlier messages and references are not sent. Reattach any image you want it to see."
    )

    def __init__(self, client_factory: Callable[[], Any], *, model: str | None = None, **kwargs: Any) -> None:
        if core_config.allow_absolute():
            raise ValueError(OPENAI_WORKSPACE_ONLY)
        model = model if model is not None else OPENAI_MODELS[0]
        if model not in OPENAI_MODELS:
            raise ValueError("Select the OpenAI Studio model shown in Settings.")
        super().__init__(client_factory, model=model, effort=DEFAULT_EFFORT, tool_loading="all",
                         review_passes=0, spend_cap=None, **kwargs)
        self._dispatch = threading.Lock()
        self._writes_committed = False

    def stop(self) -> None:
        with self._dispatch:
            super().stop()

    def _begin_dispatch(self, *, writing: bool = False) -> bool:
        # This is the start commitment: Stop wins if it acquires the lock first.
        # Do not hold the lock while the API/editor runs; Stop must remain responsive.
        with self._dispatch:
            if self._cancel.is_set():
                return False
            self._writes_committed |= writing
            return True

    def usage_event(self, usage: Usage | None = None) -> dict[str, Any]:
        event = super().usage_event(usage)
        event["estimated_cost"] = None
        return event

    def _saved_messages(self) -> list[dict[str, Any]]:
        # Replay lives in memory; a conversation file cannot inject native provider items.
        return []

    def _replay(self, saved: dict[str, Any]) -> bool:
        return False

    def _take_choices(self, saved: dict[str, Any], *, keep_launch: bool = False) -> bool:
        # Saved records cannot change the sole model this preview ships.
        return False

    def _adopt(self, saved: dict[str, Any], ident: str | None) -> str:
        with self._queue:
            self._attached.clear()
        return super()._adopt(saved, ident)

    def _request(self) -> dict[str, Any]:
        if self._definitions is None:
            self._definitions = [
                spec for spec in self._tools.definitions(search=False)
                if spec.get("name") in default_toolbox.EVERYDAY
            ]
        return {"model": self.model, "system": SYSTEM, "tools": self._definitions}

    def configure(self, *, model: Any = None, effort: Any = None, spend_cap: Any = None,
                  review_passes: Any = None) -> None:
        if any(value is not None for value in (effort, spend_cap, review_passes)):
            raise ValueError("Effort, spending estimates and automatic review are unavailable for OpenAI.")
        if model is not None and model not in OPENAI_MODELS:
            raise ValueError("Select the OpenAI Studio model shown in Settings.")
        if self.busy:
            raise Busy("a turn is running")

    def _turn(self, text: str, emit: Emit) -> str:
        if openai_keys.looks_like_key(text) or openai_keys.redact(redact(text)) != text:
            emit({"type": "error", "text": "That looks like an API key. Use the key box instead."})
            return "error"
        shown: dict[str, Any] = {"type": "user", "text": text}
        if self._attached:
            shown["images"] = [{"media_type": a["media_type"], "data": a["data"]} for a in self._attached]
        emit(shown)
        if self._cancel.is_set():
            return "stopped"
        if self._client is None:
            try:
                self._client = self._client_factory()
            except (ValueError, openai_provider.OpenAIProviderError) as exc:
                emit({"type": "error", "text": str(exc)})
                return "error"
        if self._read_only is None:
            self._read_only = self._tools.read_only_names()
        if not self.title and text.strip():
            self.title = text.strip().splitlines()[0][:60]
        self.checkpoints.begin_turn(label=_label_for(None, text), conversation=self.conversation_id)
        self._wrote = []
        content, put_back = self._opening(text)
        self._writes_committed = False
        try:
            return self._openai_turn(content, emit, put_back)
        finally:
            if not self._writes_committed:
                # A copied checkpoint by itself is not a new undoable edit.
                self.checkpoints.discard_turn()

    def _openai_turn(self, content: Any, emit: Emit, put_back: Callable[[], None]) -> str:
        request = self._request()
        tools = openai_provider.translate_tools(request["tools"])
        allowed = {tool["name"] for tool in tools}
        dispatched = False
        try:
            items = [*self.messages, openai_provider.user_message(content)]
            for _ in range(_OPENAI_STEPS):
                if self._cancel.is_set():
                    return "stopped"
                # JSON's ASCII encoding makes this count the actual replay bytes. Leave
                # the user's art and prior transcript alone when the cap is reached.
                if len(json.dumps(items)) > _OPENAI_CONTEXT_BYTES:
                    emit({"type": "notice", "text": "OpenAI context is full. Start a new chat to continue."})
                    return "max_steps"
                if not self._begin_dispatch():
                    return "stopped"
                # Once handed to transport, an attachment may have reached the API
                # already. Never re-arm it automatically after a failure or Stop.
                dispatched = True
                turn = self._client.complete(
                    model=self.model, instructions=request["system"], input_items=items,
                    tools=tools, max_output_tokens=_OPENAI_OUTPUT_TOKENS,
                )
                for usage in (self.usage, self.conversation_usage):
                    usage.requests += 1
                    usage.input_tokens += turn.input_tokens - turn.cached_input_tokens
                    usage.cache_read_tokens += turn.cached_input_tokens
                    usage.output_tokens += turn.output_tokens
                emit(self.usage_event())
                if self._cancel.is_set():
                    return "stopped"
                if turn.text:
                    emit({"type": "text", "text": turn.text})
                if self._cancel.is_set():
                    return "stopped"
                if not turn.tool_calls:
                    next_items = [*items, *turn.output_items]
                else:
                    if len(turn.tool_calls) != 1 or turn.tool_calls[0].name not in allowed:
                        raise openai_provider.OpenAIProviderError(
                            "OpenAI requested an unavailable local tool."
                        )
                    call = turn.tool_calls[0]
                    if self._cancel.is_set():
                        return "stopped"
                    outcome = self._run_tool(
                        SimpleNamespace(id=call.call_id, name=call.name, input=call.arguments), emit,
                    )
                    next_items = [
                        *items, *turn.output_items,
                        openai_provider.tool_result(call.call_id, outcome["content"],
                                                    is_error=bool(outcome.get("is_error"))),
                    ]
                if len(json.dumps(next_items)) > _OPENAI_CONTEXT_BYTES:
                    emit({"type": "notice", "text": "OpenAI context is full. Start a new chat to continue."})
                    return "max_steps"
                items = next_items
                self.messages[:] = items  # no unmatched pending tool call is kept
                if not turn.tool_calls:
                    return "end"
        except openai_provider.OpenAIProviderError as exc:
            emit({"type": "error", "text": str(exc)})
            return "error"
        finally:
            if not dispatched:
                with self._queue:
                    put_back()
        emit({"type": "notice", "text": "The OpenAI step limit was reached. Send a message to continue."})
        return "max_steps"
