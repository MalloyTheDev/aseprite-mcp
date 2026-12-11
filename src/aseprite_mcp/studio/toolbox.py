"""The registered MCP tools, offered to the Messages API and run in this process.

The studio calls the tools through `mcp.call_tool`, the same door an MCP client uses,
and not through the Python functions underneath. That is deliberate: the door is where
an argument is validated against its schema, where an undeclared argument is refused by
name, and where a refusal is told apart from a crash. A second way in would have to
repeat all three and would drift from the first.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import traceback
from dataclasses import dataclass, field
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError


def _server():
    # Importing the server module is what registers every tool on `mcp`.
    from .. import server  # noqa: F401
    from ..app import mcp

    return mcp


@dataclass
class Outcome:
    """What one tool call produced, already in the shape a `tool_result` block takes."""

    content: list[dict[str, Any]]
    is_error: bool = False
    # The text a person reads in the activity log; the model reads `content`.
    text: str = ""
    images: list[dict[str, str]] = field(default_factory=list)


# The tools loaded into every request. Everything a small sprite needs from blank canvas
# to a checked, exported file is here; the other 140 or so (tilemaps, palette surgery,
# timing curves, engine exports) are declared too, but deferred, and the model finds
# them with the tool search tool when a request calls for one. Estimated at four
# characters to a token, that takes the definitions sent with each request from about
# 62 thousand tokens to about 15 thousand. The estimate is low: current models count
# about 30 percent more tokens for the same text, and the real figure has not been
# measured, which the token counting endpoint can do without a charge.
EVERYDAY = frozenset({
    "create_sprite", "list_sprites", "get_sprite_info", "get_pixels", "render_preview",
    "assess_sprite", "draw_pixel_map", "draw_pixels", "draw_rectangle", "draw_ellipse",
    "draw_ellipse_in_box", "draw_line", "fill_area", "generate_ramp", "shade_region_by_light",
    "specular_highlight", "outline_smart", "remove_stray_pixels", "add_layer", "add_frame",
    "duplicate_frame", "set_frame_duration", "add_tag", "export_png", "export_gif",
    "export_spritesheet", "offset_cels", "apply_operations",
    # How an animation is checked: the studio's guidance names it with render_preview's
    # frames strip, and a search for it first was a round trip in most animation turns.
    "validate_loop",
    # The route for a detailed subject from a reference, which the prompt names.
    "import_image", "quantize_palette", "normalize_edge_runs",
})

SEARCH_TOOL = {"type": "tool_search_tool_bm25_20251119", "name": "tool_search_tool_bm25"}


def definitions(*, search: bool = False) -> list[dict[str, Any]]:
    """Every tool as a Messages API tool definition, in registration order.

    With `search`, the list starts with the tool search tool and every tool outside
    EVERYDAY carries `defer_loading`, so it costs nothing until it is searched for.

    The order is the order the modules are imported in, so it is the same on every
    launch: a tool list that reshuffled would miss the prompt cache on each request.

    `eager_input_streaming` lets a long argument (a pixel map is one string per row)
    stream as it is written. It also means the API no longer checks the input, which is
    safe here only because `call` hands every input to the server's own validation.
    """
    tools = asyncio.run(_server().list_tools())
    listed: list[dict[str, Any]] = [dict(SEARCH_TOOL)] if search else []
    for tool in tools:
        entry = {
            "name": tool.name,
            "description": tool.description or "",
            "input_schema": tool.input_schema,
            "eager_input_streaming": True,
        }
        if search and tool.name not in EVERYDAY:
            entry["defer_loading"] = True
        listed.append(entry)
    return listed


def read_only_names() -> frozenset[str]:
    """The tools that write nothing the caller owns, from the server's annotations."""
    tools = asyncio.run(_server().list_tools())
    return frozenset(
        tool.name for tool in tools
        if tool.annotations is not None and tool.annotations.read_only_hint
    )


# Keys a tool result carries for an MCP client that the studio's model has no use for, and
# which every later request would otherwise pay for again: the manifest's schema tag and
# its list of next steps, which the studio's own guidance covers.
_NOT_FOR_HISTORY = ("schema_version", "suggested_next_actions")


def _workspace_relative(value: Any, workspace: str) -> Any:
    """`value` with every absolute path inside the workspace written relative to it."""
    if isinstance(value, dict):
        return {key: _workspace_relative(item, workspace) for key, item in value.items()}
    if isinstance(value, list):
        return [_workspace_relative(item, workspace) for item in value]
    if isinstance(value, str) and os.path.isabs(value):
        try:
            rel = os.path.relpath(value, workspace)
        except ValueError:          # another drive
            return value
        if rel != ".." and not rel.startswith(".." + os.sep):
            return rel.replace(os.sep, "/")
    return value


def for_history(text: str) -> str:
    """A tool's JSON result as the studio keeps it in the conversation: workspace-relative
    names and none of the keys in `_NOT_FOR_HISTORY`. Anything that is not a JSON object
    is kept as it is. The person's activity log shows the result unchanged.

    Never raises: `call` promises not to, and a trimming that fails (a result nested past
    the recursion limit, a workspace that cannot be named) keeps the text as it was."""
    try:
        found = json.loads(text)
        if not isinstance(found, dict):
            return text
        from ..core import config

        found = {key: value for key, value in found.items() if key not in _NOT_FOR_HISTORY}
        found = _workspace_relative(found, str(config.workspace()))
        # One line: the indentation the MCP text carries is paid for on every later request.
        return json.dumps(found, ensure_ascii=False, separators=(", ", ": "))
    except Exception:
        return text


def _error(message: str) -> Outcome:
    return Outcome(content=[{"type": "text", "text": message}], is_error=True, text=message)


def call(name: str, arguments: Any) -> Outcome:
    """Run one tool and return its result, never raising for anything the tool did.

    A refusal comes back with its message, because the message is how the model
    corrects itself. A crash comes back as a crash and its traceback goes to stderr,
    which is the split the MCP server makes for its own clients.
    """
    if not isinstance(arguments, dict):
        return _error(
            f"{name} was called with {type(arguments).__name__} arguments; a tool takes "
            "an object of named arguments."
        )
    try:
        result = asyncio.run(_server().call_tool(name, arguments))
    except ToolError as exc:
        return _error(str(exc))
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        return _error(f"{name} crashed ({type(exc).__name__}); the details are in the studio log.")

    content: list[dict[str, Any]] = []
    texts: list[str] = []
    images: list[dict[str, str]] = []
    for block in getattr(result, "content", None) or []:
        kind = getattr(block, "type", None)
        if kind == "text":
            content.append({"type": "text", "text": for_history(block.text)})
            texts.append(block.text)
        elif kind == "image":
            source = {"type": "base64", "media_type": block.mime_type, "data": block.data}
            content.append({"type": "image", "source": source})
            images.append({"media_type": block.mime_type, "data": block.data})
        else:
            note = f"[{kind or type(block).__name__} content, which the studio does not pass on]"
            content.append({"type": "text", "text": note})
            texts.append(note)
    if not content:
        content.append({"type": "text", "text": "ok"})
        texts.append("ok")
    return Outcome(
        content=content,
        is_error=bool(getattr(result, "is_error", False)),
        text="\n".join(texts),
        images=images,
    )
