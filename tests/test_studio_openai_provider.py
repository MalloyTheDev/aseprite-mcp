"""Test the Responses wire contract without a real key, socket or Aseprite."""

from __future__ import annotations

import io
import json
from urllib.error import HTTPError, URLError

import pytest

from aseprite_mcp.studio import openai_provider as provider

pytestmark = pytest.mark.pure

_KEY = "sk-proj-test-never-sent"
_TOOL = {
    "name": "render_preview",
    "description": "Render a sprite preview.",
    "input_schema": {
        "type": "object",
        "properties": {"filename": {"type": "string"}, "scale": {"type": "integer"}},
        "required": ["filename"],
    },
    "eager_input_streaming": True,
}
_IMAGE_BLOCK = {
    "type": "image",
    "source": {"type": "base64", "media_type": "image/png", "data": "c3ByaXRl"},
}


def _response(*items: dict, status: str = "completed") -> dict:
    return {
        "status": status,
        "output": list(items),
        "usage": {
            "input_tokens": 40,
            "output_tokens": 8,
            "input_tokens_details": {"cached_tokens": 12},
        },
    }


def _call(
    call_id: str = "call_draw", name: str = "render_preview",
    arguments: str = '{"filename":"sprite.aseprite"}',
) -> dict:
    return {
        "type": "function_call", "id": "fc_item", "call_id": call_id,
        "name": name, "arguments": arguments, "status": "completed",
    }


def _message(block: dict) -> dict:
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [block]}


class _MockOpener:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.captured = []

    def __call__(self, request, *, timeout):
        self.captured.append((request, timeout))
        body = next(self.responses)
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())


def _complete(opener, *, input_items=()):
    return provider.OpenAIProvider(_KEY, opener=opener).complete(
        model="test-model", instructions="Use local tools.",
        input_items=list(input_items), tools=provider.translate_tools([_TOOL]), max_output_tokens=512,
    )


def test_stateless_tool_round_trip_and_image_result():
    thought = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"}
    call = _call()
    opener = _MockOpener(
        _response(thought, call),
        _response(_message({"type": "output_text", "text": "Preview inspected.", "annotations": []})),
    )
    first_input = [provider.user_message([{"type": "text", "text": "Inspect it."}, _IMAGE_BLOCK])]
    turn = _complete(opener, input_items=first_input)
    assert turn.output_items == [thought, call]
    assert turn.tool_calls == [
        provider.OpenAIToolCall("call_draw", "render_preview", {"filename": "sprite.aseprite"})
    ]
    assert (turn.input_tokens, turn.cached_input_tokens, turn.output_tokens) == (40, 12, 8)
    output = provider.tool_result(turn.tool_calls[0].call_id, [
        {"type": "text", "text": "Preview."}, _IMAGE_BLOCK,
    ])
    final = _complete(opener, input_items=[*first_input, *turn.output_items, output])
    assert final.text == "Preview inspected." and final.tool_calls == []

    first_request, timeout = opener.captured[0]
    sent = json.loads(first_request.data)
    assert first_request.full_url == "https://api.openai.com/v1/responses"
    assert first_request.get_method() == "POST"
    assert first_request.get_header("Authorization") == f"Bearer {_KEY}"
    assert 0 < timeout <= 60
    assert sent["store"] is sent["stream"] is sent["parallel_tool_calls"] is False
    assert sent["include"] == ["reasoning.encrypted_content"]
    assert sent["model"] == "test-model" and sent["max_output_tokens"] == 512
    assert "previous_response_id" not in sent
    assert sent["tools"] == [{
        "type": "function", "name": "render_preview", "description": _TOOL["description"],
        "parameters": _TOOL["input_schema"], "strict": False,
    }]
    second = json.loads(opener.captured[1][0].data)["input"]
    assert second == [first_input[0], thought, call, output]
    assert second[0]["content"][1] == second[3]["output"][1] == {
        "type": "input_image", "image_url": "data:image/png;base64,c3ByaXRl", "detail": "auto",
    }
    assert second[3]["type"] == "function_call_output" and second[3]["call_id"] == "call_draw"


@pytest.mark.parametrize("payload", [
    _response(_call(), status="incomplete"),
    _response(_call(), status="failed"),
    _response(_call(name="unoffered")),
    _response({**_call(), "id": []}),
    _response({**_call(), "namespace": "other"}),
    _response({**_call(), "caller": {"type": "program", "caller_id": "pc_1"}}),
    _response({**_call(), "async": True}),
    {**_response(_call()), "usage": {}},
    _response(_call(call_id="")),
    _response(_call(call_id="not a token")),
    _response(_call(call_id="a" * 65)),
    _response(_call(arguments="[]")),
    _response(_call(arguments='{"x":')),
    _response(_call(arguments='{"x":NaN}')),
    _response(_call(arguments='{"scale":1e999}')),
    _response(_call(arguments='{"x":1,"x":2}')),
    _response(_call(), _call()),
    _response(_call(), _call(call_id="call_two")),
    _response(_call(), _message({"type": "refusal", "refusal": "No."})),
    _response(_message({"type": []})),
    _response(_call(), {**_message({"type": "refusal", "refusal": "No."}), "id": []}),
    _response(_call(), {**_message({"type": "refusal", "refusal": "No."}), "status": None}),
    _response(_call(), _message({"type": "output_text", "text": "x", "annotations": {}})),
    _response(_call(), _message({"type": "output_text", "text": "x"})),
    _response({"type": "web_search_call", "status": "completed"}),
    _response(_call(), {"type": "reasoning", "id": "rs_one", "summary": {}, "encrypted_content": "opaque"}),
    _response(_call(), {"type": "reasoning", "id": "rs_one", "summary": []}),
    {**_response(_call()), "incomplete_details": {"reason": "max_output_tokens"}},
    b'{"status":"completed","output":[],"usage":{"input_tokens":1e999}}',
    b'{"status":"completed","status":"failed"}',
    b"\xff",
])
def test_invalid_or_incomplete_responses_never_return_a_local_call(payload):
    with pytest.raises(provider.OpenAIProviderError, match="No local tool was run"):
        _complete(_MockOpener(payload))


@pytest.mark.parametrize("payload", [
    _response(_message({"type": "output_text", "text": _KEY, "annotations": []})),
    _response(_call(arguments=json.dumps({"filename": _KEY}))),
    _response(_call(arguments=r'{"filename":"\u0073k-proj-other-credential-here"}')),
    _response(_call(), {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": _KEY}),
    _response(_call(arguments=r'{"nested":{"type":"reasoning","encrypted_content":"\u0073k-ant-not-a-real-key"}}')),
])
def test_credentials_in_a_successful_response_are_not_surfaced(payload):
    with pytest.raises(provider.OpenAIProviderError, match="blocked data containing an API credential"):
        _complete(_MockOpener(payload))


def test_ciphertext_with_keylike_substring_can_be_replayed():
    opaque = {"type": "reasoning", "id": "rs_1", "summary": [],
              "encrypted_content": "gAA-sk-ant-accidental-ciphertext-match"}
    turn = _complete(_MockOpener(_response(opaque)))
    assert turn.output_items == [opaque]
    assert _complete(_MockOpener(_response()), input_items=turn.output_items).tool_calls == []


def test_does_not_send_a_key_in_the_prompt():
    opener = _MockOpener()
    with pytest.raises(provider.OpenAIProviderError, match="blocked data containing an API credential"):
        _complete(opener, input_items=[provider.user_message(_KEY)])
    assert opener.captured == []


def test_key_shape_refuses_cross_provider_and_admin_keys():
    for key in ("sk-ant-not-a-real-key-value", "sk-admin-not-a-real-key-value"):
        with pytest.raises(provider.OpenAIProviderError) as exc:
            provider.OpenAIProvider(key)
        assert key not in str(exc.value)


def test_rejects_repeated_call_id_from_a_prior_round():
    with pytest.raises(provider.OpenAIProviderError, match="No local tool was run"):
        _complete(_MockOpener(_response(_call())), input_items=[_call()])


def test_safely_renders_a_provider_refusal_as_text():
    turn = _complete(_MockOpener(_response(_message({"type": "refusal", "refusal": "Can't help."}))))
    assert turn.text == "Can't help."
    assert turn.tool_calls == []


@pytest.mark.parametrize(("failure", "hint"), [
    (HTTPError("https://api.openai.com", 401, _KEY, {}, io.BytesIO(_KEY.encode())), "API key"),
    (HTTPError("https://api.openai.com", 429, _KEY, {}, io.BytesIO(_KEY.encode())), "usage limit"),
    (URLError(TimeoutError(_KEY)), "timed out"),
    (URLError(_KEY), "could not reach"),
])
def test_external_errors_do_not_expose_keys_or_retry(failure, hint):
    opener = _MockOpener(failure)
    with pytest.raises(provider.OpenAIProviderError, match=hint) as exc:
        _complete(opener)
    assert _KEY not in str(exc.value)
    assert len(opener.captured) == 1


def test_http_error_stays_sanitized_when_close_fails():
    class CannotClose(HTTPError):
        def close(self):
            raise OSError(_KEY)

    with pytest.raises(provider.OpenAIProviderError, match="API key") as exc:
        _complete(_MockOpener(CannotClose("https://api.openai.com", 401, _KEY, {}, None)))
    assert _KEY not in str(exc.value)


def test_response_limit_is_applied_before_json_parse(monkeypatch):
    monkeypatch.setattr(provider, "_MAX_RESPONSE_BYTES", 3)
    with pytest.raises(provider.OpenAIProviderError, match="more data"):
        _complete(_MockOpener(b"not json"))


def test_request_limit_refuses_before_network(monkeypatch):
    monkeypatch.setattr(provider, "_MAX_REQUEST_BYTES", 1)
    opener = _MockOpener()
    with pytest.raises(provider.OpenAIProviderError, match="too large"):
        _complete(opener)
    assert opener.captured == []


def test_error_tool_result_stays_a_function_output():
    item = provider.tool_result("call_draw", "Not a sprite.", is_error=True)
    assert item["call_id"] == "call_draw"
    assert all(block["type"] == "input_text" for block in item["output"])
    assert "failed" in item["output"][0]["text"]
    assert item["output"][1]["text"] == "Not a sprite."


def test_rejects_remote_image_source():
    with pytest.raises(provider.OpenAIProviderError, match="image format"):
        provider.user_message([{"type": "image", "source": {"type": "url", "url": "https://other.invalid"}}])


def test_default_opener_disables_environment_proxies_and_all_redirects(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted.invalid:9999")
    seen = []

    class MockOpener:
        def open(self, *args, **kwargs):
            pytest.fail("Constructing the client must not make a request")

    def capture(*handlers):
        seen.extend(handlers)
        return MockOpener()

    monkeypatch.setattr(provider, "build_opener", capture)
    provider.OpenAIProvider(_KEY)
    assert seen[0].proxies == {}
    assert seen[1].redirect_request(None, None, 307, "", {}, "https://other.invalid") is None
