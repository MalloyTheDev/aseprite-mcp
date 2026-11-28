"""The registered MCP tools, offered to the Messages API and run in this process.

The studio calls the tools through `mcp.call_tool`, the same door an MCP client uses,
and not through the Python functions underneath. That is deliberate: the door is where
an argument is validated against its schema, where an undeclared argument is refused by
name, and where a refusal is told apart from a crash. A second way in would have to
repeat all three and would drift from the first.
"""

from __future__ import annotations

import asyncio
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


def definitions() -> list[dict[str, Any]]:
    """Every tool as a Messages API tool definition, in registration order.

    The order is the order the modules are imported in, so it is the same on every
    launch: a tool list that reshuffled would miss the prompt cache on each request.

    `eager_input_streaming` lets a long argument (a pixel map is one string per row)
    stream as it is written. It also means the API no longer checks the input, which is
    safe here only because `call` hands every input to the server's own validation.
    """
    tools = asyncio.run(_server().list_tools())
    return [
        {
            "name": tool.name,
            "description": tool.description or "",
            "input_schema": tool.input_schema,
            "eager_input_streaming": True,
        }
        for tool in tools
    ]


def read_only_names() -> frozenset[str]:
    """The tools that write nothing the caller owns, from the server's annotations."""
    tools = asyncio.run(_server().list_tools())
    return frozenset(
        tool.name for tool in tools
        if tool.annotations is not None and tool.annotations.read_only_hint
    )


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
            content.append({"type": "text", "text": block.text})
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
