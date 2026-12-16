"""Stateless OpenAI Responses transport for Studio's local function-tool loop."""

from __future__ import annotations

import json
import math
import os
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import keys, openai_keys

_ENDPOINT = "https://api.openai.com/v1/responses"
_TIMEOUT_SECONDS = 60
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_REQUEST_BYTES = 48 * 1024 * 1024
_IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


class OpenAIProviderError(RuntimeError):
    """Safe to show in Studio; never contains keys, headers or raw API error bodies."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The credential must never be sent to a different origin.
        return None


@dataclass(frozen=True)
class OpenAIToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class OpenAITurn:
    text: str
    output_items: list[dict[str, Any]]
    tool_calls: list[OpenAIToolCall]
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int


def translate_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Match the existing MCP argument schema without making optional fields required."""
    return [
        {
            "type": "function",
            "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": tool["input_schema"],
            "strict": False,
        }
        for tool in tools
    ]


def _input_blocks(content: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}]
    blocks = []
    for block in content:
        if not isinstance(block, dict):
            raise OpenAIProviderError("Studio cannot send this content type to OpenAI.")
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            blocks.append({"type": "input_text", "text": block["text"]})
        elif block.get("type") == "image":
            source = block.get("source")
            if (not isinstance(source, dict) or source.get("type") != "base64"
                    or not isinstance(source.get("media_type"), str)
                    or source["media_type"] not in _IMAGE_MIME_TYPES
                    or not isinstance(source.get("data"), str) or not source["data"]):
                raise OpenAIProviderError("Studio cannot send this image format to OpenAI.")
            blocks.append({
                "type": "input_image",
                "image_url": f"data:{source['media_type']};base64,{source['data']}",
                "detail": "auto",
            })
        else:
            raise OpenAIProviderError("Studio cannot send this content type to OpenAI.")
    return blocks


def user_message(content: str | list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "message", "role": "user", "content": _input_blocks(content)}


def tool_result(
    call_id: str, content: str | list[dict[str, Any]], *, is_error: bool = False,
) -> dict[str, Any]:
    blocks = _input_blocks(content)
    if is_error:
        blocks.insert(0, {"type": "input_text", "text": "Local tool failed."})
    if not blocks:
        blocks.append({"type": "input_text", "text": "Local tool returned no content."})
    return {"type": "function_call_output", "call_id": call_id, "output": blocks}


def _unexpected_response() -> OpenAIProviderError:
    return OpenAIProviderError("OpenAI returned an unexpected response. No local tool was run for it.")


def _token_count(source: dict, name: str, *, default: int | None = None) -> int:
    count = source.get(name, default)
    if type(count) is not int or count < 0:
        raise _unexpected_response()
    return count


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate keys")
        obj[key] = value
    return obj


def _invalid_constant(_: str) -> None:
    raise ValueError("invalid JSON constant")


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _decode(raw: bytes | str) -> Any:
    return json.loads(raw, object_pairs_hook=_unique_object, parse_float=_finite_float,
                      parse_constant=_invalid_constant)


def _reasoning_ids(items: list[Any]) -> set[int]:
    return {id(item) for item in items if isinstance(item, dict) and item.get("type") == "reasoning"}


def _refuse_credential_echo(value: Any, api_key: str, opaque: set[int] | None = None) -> None:
    # Exact secrets get checked even in known opaque provider fields.
    known = [api_key]
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        secret = os.environ.get(name, "").strip()
        if len(secret) >= 12:
            known.append(secret)
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if (any(secret in item for secret in known) or openai_keys.looks_like_key(item)
                    or keys.looks_like_key(item)):
                raise OpenAIProviderError("Studio blocked data containing an API credential.")
        elif isinstance(item, dict):
            pending.extend(item)
            for field, nested in item.items():
                if opaque and id(item) in opaque and field == "encrypted_content" and isinstance(nested, str):
                    # Ciphertext can accidentally match a key-shaped pattern.
                    if any(secret in nested for secret in known):
                        raise OpenAIProviderError("Studio blocked data containing an API credential.")
                else:
                    pending.append(nested)
        elif isinstance(item, (list, tuple)):
            pending.extend(item)


def _validate_reasoning(item: dict) -> None:
    summary, encrypted = item.get("summary"), item.get("encrypted_content")
    if (not isinstance(item.get("id"), str) or not item["id"]
            or not isinstance(encrypted, str) or not encrypted or not isinstance(summary, list)):
        raise _unexpected_response()
    for field, block_type in (("summary", "summary_text"), ("content", "reasoning_text")):
        blocks = item.get(field)
        if field == "content" and blocks is None:
            continue
        if not isinstance(blocks, list) or any(
            not isinstance(block, dict) or block.get("type") != block_type
            or not isinstance(block.get("text"), str) for block in blocks
        ):
            raise _unexpected_response()


def _parse_response(
    payload: Any, allowed_names: set[str], previous_call_ids: set[str], api_key: str,
) -> OpenAITurn:
    if not isinstance(payload, dict):
        raise _unexpected_response()
    if (payload.get("status") != "completed" or payload.get("error") is not None
            or payload.get("incomplete_details") is not None):
        raise OpenAIProviderError("OpenAI did not complete the response. No local tool was run for it.")
    items = payload.get("output")
    if not isinstance(items, list):
        raise _unexpected_response()
    _refuse_credential_echo(payload, api_key, _reasoning_ids(items))

    text = []
    calls = []
    refused = False
    seen = previous_call_ids.copy()
    for item in items:
        if not isinstance(item, dict) or item.get("status") not in (None, "completed"):
            raise _unexpected_response()
        kind = item.get("type")
        if kind == "reasoning":
            # Encrypted content is opaque, but its envelope must be replayable.
            _validate_reasoning(item)
            continue
        if kind == "message":
            blocks = item.get("content")
            if (item.get("role") != "assistant" or item.get("status") != "completed"
                    or not isinstance(item.get("id"), str) or not item["id"] or not isinstance(blocks, list)):
                raise _unexpected_response()
            for block in blocks:
                if not isinstance(block, dict):
                    raise _unexpected_response()
                if block.get("type") == "refusal":
                    field = "refusal"
                    refused = True
                elif block.get("type") == "output_text":
                    annotations = block.get("annotations")
                    if not isinstance(annotations, list) or any(not isinstance(a, dict) for a in annotations):
                        raise _unexpected_response()
                    field = "text"
                else:
                    raise _unexpected_response()
                if not isinstance(block.get(field), str):
                    raise _unexpected_response()
                text.append(block[field])
            continue
        if kind != "function_call":
            raise _unexpected_response()
        if item.get("id") is not None and (not isinstance(item["id"], str) or not item["id"]):
            raise _unexpected_response()
        caller, scope, asynchronous = item.get("caller"), item.get("namespace"), item.get("async")
        if (caller is not None and caller != {"type": "direct"}) or scope not in (None, ""):
            raise _unexpected_response()
        if asynchronous is not None and asynchronous is not False:
            raise _unexpected_response()
        call_id, name, raw = item.get("call_id"), item.get("name"), item.get("arguments")
        if (not isinstance(call_id, str) or not call_id or len(call_id) > 64
                or not call_id.isascii() or not call_id.isprintable() or any(c.isspace() for c in call_id)
                or call_id in seen or not isinstance(name, str) or name not in allowed_names
                or not isinstance(raw, str)):
            raise _unexpected_response()
        try:
            arguments = _decode(raw)
        except (ValueError, RecursionError):
            raise _unexpected_response() from None
        if not isinstance(arguments, dict):
            raise _unexpected_response()
        _refuse_credential_echo(arguments, api_key)
        calls.append(OpenAIToolCall(call_id, name, arguments))
        seen.add(call_id)

    # Parallel calls are disabled in the request. Do not act on a response that ignores it.
    if len(calls) > 1 or (refused and calls):
        raise _unexpected_response()
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        raise _unexpected_response()
    details = usage.get("input_tokens_details")
    if details is None:
        details = {}
    if not isinstance(details, dict):
        raise _unexpected_response()
    input_tokens = _token_count(usage, "input_tokens")
    cached_tokens = _token_count(details, "cached_tokens", default=0)
    if cached_tokens > input_tokens:
        raise _unexpected_response()
    return OpenAITurn("".join(text), items, calls, input_tokens,
                      _token_count(usage, "output_tokens"), cached_tokens)


class OpenAIProvider:
    """Send one non-streaming, non-retried Responses request.

    The socket timeout is not a whole-turn deadline. The caller must check cancellation
    after this call and before any local write or another request.
    """

    def __init__(self, api_key: str, *, opener=None) -> None:
        try:
            self._api_key = openai_keys.check_shape(api_key)
        except ValueError as error:
            raise OpenAIProviderError(str(error)) from None
        self._open = (build_opener(ProxyHandler({}), _NoRedirect()).open
                      if opener is None else opener)

    def complete(
        self, *, model: str, instructions: str, input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]], max_output_tokens: int,
    ) -> OpenAITurn:
        """Request a turn using translated tools and an explicit, in-memory replay."""
        _refuse_credential_echo((instructions, input_items, tools, model),
                                self._api_key, _reasoning_ids(input_items))
        try:
            data = json.dumps({
                "model": model,
                "instructions": instructions,
                "input": input_items,
                "tools": tools,
                "store": False,
                "stream": False,
                "parallel_tool_calls": False,
                "include": ["reasoning.encrypted_content"],
                "max_output_tokens": max_output_tokens,
            }, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            raise OpenAIProviderError("Studio could not serialize the OpenAI request.") from None
        if len(data) > _MAX_REQUEST_BYTES:
            raise OpenAIProviderError(
                "The OpenAI request is too large. Start a new session or use smaller images."
            )
        request = Request(_ENDPOINT, data=data, method="POST", headers={
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with self._open(request, timeout=_TIMEOUT_SECONDS) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            with suppress(OSError):
                error.close()
            message = {
                400: "OpenAI rejected the request. Check the selected model and input.",
                401: "OpenAI rejected the API key.",
                403: "The OpenAI API key does not have permission for this request.",
                429: "OpenAI rejected the request because of an API rate or usage limit.",
            }.get(error.code, "The OpenAI API request failed.")
            raise OpenAIProviderError(message) from None
        except (OSError, HTTPException) as error:
            timed_out = isinstance(error, TimeoutError) or (
                isinstance(error, URLError) and isinstance(error.reason, TimeoutError)
            )
            message = ("The OpenAI request timed out." if timed_out
                       else "Studio could not reach the OpenAI API.")
            raise OpenAIProviderError(message) from None
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise OpenAIProviderError("OpenAI returned more data than Studio can accept.")
        try:
            payload = _decode(raw)
        except (ValueError, RecursionError):
            raise _unexpected_response() from None
        previous_call_ids = {
            item["call_id"] for item in input_items
            if item.get("type") == "function_call" and isinstance(item.get("call_id"), str)
        }
        return _parse_response(payload, {tool["name"] for tool in tools}, previous_call_ids, self._api_key)
