"""Aseprite Studio: the tool bridge, the conversation loop, undo, and the local server.

None of this needs Aseprite or a network. Claude is a scripted client that replays
canned responses, which is what lets the loop's rules be pinned exactly: what goes back
to the model, in what shape, and what is never run.
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from importlib import resources
from types import SimpleNamespace as NS

import pytest

from aseprite_mcp import config
from aseprite_mcp.studio import agent, toolbox
from aseprite_mcp.studio.agent import Busy, Session, Usage
from aseprite_mcp.studio.checkpoints import Checkpoints, named_files
from aseprite_mcp.studio.keys import ACCOUNT, SERVICE, KeyStore
from aseprite_mcp.studio.toolbox import Outcome
from aseprite_mcp.studio.web import make_server, url_for

# --- a scripted Claude ----------------------------------------------------------------


def _text(text):
    return NS(type="text", text=text)


def _use(ident, name, **arguments):
    return NS(type="tool_use", id=ident, name=name, input=arguments)


def _reply(*blocks, stop="end_turn", **extra):
    usage = NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=100,
               cache_creation_input_tokens=20)
    return NS(content=list(blocks), stop_reason=stop, usage=usage, **extra)


class _Stream:
    def __init__(self, reply):
        self._reply = reply

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __iter__(self):
        if isinstance(self._reply, BaseException):
            raise self._reply
        for block in self._reply.content:
            if block.type == "text":
                yield NS(type="text", text=block.text)

    def get_final_message(self):
        return self._reply


class _Claude:
    """Replays `replies` in order and keeps every request it was sent."""

    def __init__(self, *replies):
        self._replies = list(replies)
        self.requests: list[dict] = []
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **request):
        # The history is one list that keeps growing; keep what it held at this step.
        self.requests.append({**request, "messages": list(request["messages"])})
        return _Stream(self._replies.pop(0))


class _Tools:
    """A two-tool toolbox: `look` reads, `paint` writes."""

    def __init__(self, on_call=None):
        self.calls: list[tuple[str, dict]] = []
        self._on_call = on_call

    def definitions(self):
        schema = {"type": "object", "properties": {"filename": {"type": "string"}}}
        return [{"name": name, "description": "", "input_schema": schema} for name in ("look", "paint")]

    def read_only_names(self):
        return frozenset({"look"})

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        if self._on_call:
            self._on_call(name)
        return Outcome(content=[{"type": "text", "text": f"{name} ok"}], text=f"{name} ok")


class _Recorder(Checkpoints):
    def __init__(self, tmp_path):
        super().__init__(tmp_path / "undo")
        self.seen: list[dict] = []

    def before_write(self, arguments):
        self.seen.append(arguments)
        super().before_write(arguments)


def _session(tmp_path, *replies, tools=None):
    claude = _Claude(*replies)
    session = Session(lambda: claude, tools=tools or _Tools(), checkpoints=_Recorder(tmp_path))
    return session, claude


def _run(session, text="draw it"):
    events: list[dict] = []
    reason = session.run_turn(text, events.append)
    return reason, events


def _answered(messages) -> bool:
    """Every tool_use in the history is answered by a tool_result in the next message,
    which is the shape the API requires before it accepts another request."""
    for index, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        wanted = [b.id for b in message["content"] if b.type == "tool_use"]
        if not wanted:
            continue
        following = messages[index + 1]["content"]
        if [b["tool_use_id"] for b in following] != wanted:
            return False
    return True


# --- the tool bridge ------------------------------------------------------------------


def test_every_registered_tool_is_offered_once():
    from aseprite_mcp.app import mcp

    offered = toolbox.definitions()
    registered = [tool.name for tool in toolbox.asyncio.run(mcp.list_tools())]
    assert [tool["name"] for tool in offered] == registered
    assert len(set(registered)) == len(registered)
    for tool in offered:
        assert tool["input_schema"]["type"] == "object"
        assert tool["eager_input_streaming"] is True


def test_the_tool_list_is_the_same_on_every_request():
    """A list that reshuffled would miss the prompt cache, and the tool list is most of
    what each request costs."""
    assert toolbox.definitions() == toolbox.definitions()


def test_a_refusal_reaches_the_model_with_its_message():
    outcome = toolbox.call("get_sprite_info", {"filename": "x.aseprite", "bogus": 1})

    assert outcome.is_error
    assert "does not accept 'bogus'" in outcome.text
    assert outcome.content == [{"type": "text", "text": outcome.text}]


def test_an_input_the_schema_rejects_is_refused_and_not_run():
    """Eager streaming means the API no longer checks an input, so this is the check."""
    outcome = toolbox.call("get_sprite_info", {"filename": 5})

    assert outcome.is_error and "valid string" in outcome.text


@pytest.mark.parametrize("arguments", [None, [], "create_sprite"])
def test_arguments_that_are_not_an_object_are_refused(arguments):
    outcome = toolbox.call("create_sprite", arguments)

    assert outcome.is_error and "named arguments" in outcome.text


def test_an_image_result_goes_back_as_an_image_the_model_can_see(monkeypatch):
    picture = NS(type="image", mime_type="image/png", data="QUJD")

    async def call_tool(_name, _arguments):
        return NS(content=[picture], is_error=False)

    monkeypatch.setattr(toolbox, "_server", lambda: NS(call_tool=call_tool))
    outcome = toolbox.call("render_preview", {"filename": "x.aseprite"})

    source = {"type": "base64", "media_type": "image/png", "data": "QUJD"}
    assert outcome.content == [{"type": "image", "source": source}]
    assert outcome.images == [{"media_type": "image/png", "data": "QUJD"}]


def test_a_crash_is_reported_without_its_details(monkeypatch, capsys):
    async def call_tool(_name, _arguments):
        raise RuntimeError("secret internal state")

    monkeypatch.setattr(toolbox, "_server", lambda: NS(call_tool=call_tool))
    outcome = toolbox.call("paint", {})

    assert outcome.is_error and "crashed (RuntimeError)" in outcome.text
    assert "secret internal state" not in outcome.text
    assert "secret internal state" in capsys.readouterr().err


# --- the request ----------------------------------------------------------------------


def test_the_request_only_uses_arguments_the_sdk_accepts():
    """The loop is tested against a stand-in, so this is what ties it to the real SDK:
    an argument renamed or removed upstream fails here and not in front of a user."""
    import anthropic

    session = Session(lambda: None, tools=_Tools())
    accepted = inspect.signature(anthropic.Anthropic(api_key="unused").beta.messages.stream).parameters

    assert set(session._request()) <= set(accepted)


def test_the_request_caches_and_asks_for_a_fallback():
    request = Session(lambda: None, tools=_Tools())._request()

    assert request["model"] == agent.DEFAULT_MODEL
    assert request["cache_control"] == {"type": "ephemeral"}
    assert request["output_config"] == {"effort": agent.DEFAULT_EFFORT}
    assert request["betas"] == [agent.FALLBACK_BETA] and request["fallbacks"] == "default"


def test_a_model_without_server_side_fallback_is_not_sent_the_parameter():
    request = Session(lambda: None, model="claude-haiku-5-5", tools=_Tools())._request()

    assert "fallbacks" not in request and "betas" not in request


def test_an_unknown_effort_is_refused_at_start():
    with pytest.raises(ValueError, match="it is one of low, medium"):
        Session(lambda: None, effort="extreme", tools=_Tools())


# --- the loop -------------------------------------------------------------------------


def test_tool_results_go_back_together_in_the_order_they_were_asked_for(tmp_path):
    session, claude = _session(
        tmp_path,
        _reply(_text("On it."), _use("a", "paint", filename="p.aseprite"), _use("b", "look"),
               stop="tool_use"),
        _reply(_text("Done.")),
    )

    reason, events = _run(session)

    assert reason == "end"
    assert session._tools.calls == [("paint", {"filename": "p.aseprite"}), ("look", {})]
    answer = claude.requests[1]["messages"][2]
    assert answer["role"] == "user"
    assert [block["tool_use_id"] for block in answer["content"]] == ["a", "b"]
    assert [e["type"] for e in events][-1] == "done"
    assert _answered(session.messages)


def test_only_a_tool_that_writes_is_checkpointed_and_announced(tmp_path):
    session, _ = _session(
        tmp_path,
        _reply(_use("a", "look", filename="p.aseprite"), _use("b", "paint", filename="p.aseprite"),
               stop="tool_use"),
        _reply(_text("Done.")),
    )

    _, events = _run(session)

    assert session.checkpoints.seen == [{"filename": "p.aseprite"}]
    assert [e for e in events if e["type"] == "files"] == [{"type": "files", "filename": "p.aseprite"}]


def test_a_refused_request_runs_nothing_and_leaves_no_trace_in_the_history(tmp_path):
    session, _ = _session(
        tmp_path,
        _reply(_use("a", "paint", filename="p.aseprite"), stop="refusal",
               stop_details=NS(explanation="not this")),
    )

    reason, events = _run(session)

    assert reason == "refusal"
    assert session._tools.calls == []
    assert session.messages == []
    assert any(e["type"] == "notice" and "not this" in e["text"] for e in events)


def test_a_call_cut_off_at_the_output_limit_is_answered_but_not_run(tmp_path):
    """Its arguments are whatever parsed before the limit: a shorter call than was meant."""
    session, claude = _session(
        tmp_path,
        _reply(_use("a", "paint", filename="p.asepr"), stop="max_tokens"),
        _reply(_text("Sending it again in pieces.")),
    )

    reason, _ = _run(session)

    assert reason == "end"
    assert session._tools.calls == []
    result = claude.requests[1]["messages"][2]["content"][0]
    assert result["is_error"] and "cut off at the output limit" in result["content"]


def test_stopping_part_way_leaves_a_history_the_api_will_still_accept(tmp_path):
    session = None

    def stop_after_first(_name):
        session.stop()

    session, _ = _session(
        tmp_path,
        _reply(_use("a", "paint", filename="p.aseprite"), _use("b", "paint", filename="q.aseprite"),
               stop="tool_use"),
        tools=_Tools(on_call=stop_after_first),
    )

    reason, _ = _run(session)

    assert reason == "stopped"
    assert [name for name, _ in session._tools.calls] == ["paint"]
    results = session.messages[-1]["content"]
    assert [r.get("is_error", False) for r in results] == [False, True]
    assert "stopped the turn" in results[1]["content"]
    assert _answered(session.messages)


def test_a_failed_request_is_reported_and_the_message_is_taken_back(tmp_path):
    session, _ = _session(tmp_path, ConnectionError("no route"), _reply(_text("Hello.")))

    reason, events = _run(session, "first try")

    assert reason == "error"
    assert session.messages == []
    assert any(e["type"] == "error" and "no route" in e["text"] for e in events)
    assert not session.busy, "a failed turn must not leave the studio locked"
    assert _run(session, "second try")[0] == "end"
    assert [m["content"] for m in session.messages if m["role"] == "user"] == ["second try"]


def test_an_api_failure_is_put_in_words_a_person_can_act_on():
    import anthropic
    import httpx2

    response = httpx2.Response(401, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    error = anthropic.AuthenticationError("invalid x-api-key", response=response, body=None)

    assert "ANTHROPIC_API_KEY" in agent.describe_api_error(error)
    assert agent.describe_api_error(RuntimeError("anything else")) is None


def test_a_client_that_cannot_be_built_says_how_to_fix_it(tmp_path):
    def no_key():
        raise RuntimeError("no credentials found.")

    session = Session(no_key, tools=_Tools(), checkpoints=_Recorder(tmp_path))
    reason, events = _run(session)

    assert reason == "error"
    assert any("ANTHROPIC_API_KEY" in e["text"] for e in events if e["type"] == "error")


def test_a_malformed_tool_call_is_asked_for_again_a_bounded_number_of_times(tmp_path):
    session, claude = _session(tmp_path, ValueError("bad json"), ValueError("bad json"),
                               ValueError("bad json"), _reply(_text("never reached")))

    reason, _ = _run(session)

    assert reason == "error" and len(claude.requests) == 3


def test_only_one_turn_runs_at_a_time(tmp_path):
    session = None
    seen: list[type] = []

    def reenter(_name):
        try:
            session.run_turn("a second message")
        except Busy as exc:
            seen.append(type(exc))
        with pytest.raises(Busy):
            session.undo()

    session, _ = _session(
        tmp_path,
        _reply(_use("a", "paint", filename="p.aseprite"), stop="tool_use"),
        _reply(_text("Done.")),
        tools=_Tools(on_call=reenter),
    )
    _run(session)

    assert seen == [Busy]


def test_a_page_that_went_away_stops_the_turn(tmp_path):
    """Nobody is watching, so the loop should not keep spending the key."""
    session, claude = _session(
        tmp_path,
        _reply(_use("a", "paint", filename="p.aseprite"), stop="tool_use"),
        _reply(_text("never reached")),
    )

    def gone(_event):
        raise BrokenPipeError

    assert session.run_turn("draw it", gone) == "stopped"
    assert len(claude.requests) <= 1


def test_the_transcript_joins_streamed_text_into_one_entry(tmp_path):
    session, _ = _session(tmp_path, _reply(_text("One. "), _text("Two.")))

    _run(session)

    assert [e["text"] for e in session.events if e["type"] == "text"] == ["One. Two."]


def test_spend_is_counted_per_request_and_priced_by_kind():
    usage = Usage()
    usage.add(NS(input_tokens=1_000_000, output_tokens=1_000_000,
                 cache_read_input_tokens=1_000_000, cache_creation_input_tokens=1_000_000))

    assert usage.requests == 1
    assert usage.estimated_cost("claude-opus-5-5") == pytest.approx(4.0 + 20.0 + 0.20 + 5.0)
    assert usage.estimated_cost("a-model-with-no-listed-price") is None


# --- undo -----------------------------------------------------------------------------


def test_only_strings_that_name_a_file_count_as_files(monkeypatch):
    # The suite allows absolute paths so tests can export into tmp_path; this is about
    # the default, where a path that leaves the workspace is one no tool would accept.
    monkeypatch.delenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", raising=False)
    arguments = {
        "filename": "hero.aseprite", "color": "#ff0000", "layer": "Outline", "frame": 2,
        "operations": [{"op": "export", "output": "out/hero.png"}],
        "escape": "../../outside.aseprite",
    }

    found = [path.relative_to(config.workspace()).as_posix() for path in named_files(arguments)]

    assert found == ["hero.aseprite", "out/hero.png"]


def test_undo_restores_what_a_turn_changed_and_takes_away_what_it_made(tmp_path):
    workspace = config.workspace()
    edited = workspace / "undo_edited.aseprite"
    created = workspace / "undo_created.aseprite"
    edited.write_bytes(b"before")
    created.unlink(missing_ok=True)

    points = Checkpoints(tmp_path / "undo")
    points.begin_turn()
    points.before_write({"filename": edited.name})
    points.before_write({"filename": created.name})
    edited.write_bytes(b"after the first write")
    points.before_write({"filename": edited.name})
    edited.write_bytes(b"after the second write")
    created.write_bytes(b"new")

    moved = points.undo()

    assert edited.read_bytes() == b"before", "the copy is the state before the turn, not mid-turn"
    assert not created.exists()
    assert moved == {"restored": [str(edited)], "removed": [str(created)]}
    kept = [p.read_bytes() for p in (tmp_path / "undo").iterdir()]
    assert b"new" in kept, "a file undo takes away is moved aside, never deleted"
    assert not points.can_undo()
    edited.unlink()


def test_undo_skips_a_turn_that_touched_nothing(tmp_path):
    workspace = config.workspace()
    target = workspace / "undo_skip.aseprite"
    target.write_bytes(b"one")
    points = Checkpoints(tmp_path / "undo")

    points.begin_turn()
    points.before_write({"filename": target.name})
    target.write_bytes(b"two")
    points.begin_turn()  # a turn that only talked

    assert points.undo()["restored"] == [str(target)]
    assert target.read_bytes() == b"one"
    target.unlink()


def test_the_model_is_told_when_its_work_was_undone(tmp_path):
    workspace = config.workspace()
    target = workspace / "undo_told.aseprite"
    target.write_bytes(b"one")
    session, _ = _session(tmp_path, _reply(_text("unused")))
    session.checkpoints.begin_turn()
    session.checkpoints.before_write({"filename": target.name})

    session.undo()

    assert session.messages[-1]["role"] == "user"
    assert "undid your last turn" in session.messages[-1]["content"]
    target.unlink()


# --- the API key ----------------------------------------------------------------------

_A_KEY = "sk-ant-test-0123456789abcdef"


class _Keys(KeyStore):
    """A KeyStore over a dict, so no test reads or writes the real keychain."""

    def __init__(self, *, usable=True):
        self.vault: dict[tuple[str, str], str] = {}
        self._usable = usable

    def _keyring(self):
        if not self._usable:
            return None
        vault = self.vault
        return NS(
            get_keyring=lambda: NS(priority=5),
            get_password=lambda service, account: vault.get((service, account)),
            set_password=lambda service, account, key: vault.__setitem__((service, account), key),
            delete_password=lambda service, account: vault.pop((service, account)),
        )


@pytest.fixture
def no_key_in_environment(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)


def test_a_saved_key_goes_to_the_keychain_and_is_handed_to_the_client(no_key_in_environment):
    keys = _Keys()
    assert keys.source() is None and keys.for_client() is None

    keys.save(f"  {_A_KEY}\n")

    assert keys.vault == {(SERVICE, ACCOUNT): _A_KEY}
    assert keys.source() == "keychain" and keys.for_client() == _A_KEY


def test_a_key_in_the_environment_wins_and_the_stored_one_is_left_alone(monkeypatch):
    keys = _Keys()
    keys.save(_A_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-the-terminal-000000")

    assert keys.source() == "environment"
    assert keys.for_client() is None, "the SDK reads the environment itself"
    assert keys.stored() == _A_KEY


def test_forgetting_removes_the_key_and_is_safe_to_repeat(no_key_in_environment):
    keys = _Keys()
    keys.save(_A_KEY)

    keys.forget()
    keys.forget()

    assert keys.vault == {} and keys.source() is None


@pytest.mark.parametrize("key", ["", "short", "sk-ant has a space in it 0123456789", None, 12345])
def test_something_that_is_not_a_key_is_refused_and_not_stored(key):
    keys = _Keys()

    with pytest.raises(ValueError):
        keys.save(key)
    assert keys.vault == {}


def test_without_a_keychain_the_studio_says_to_use_the_environment(no_key_in_environment):
    keys = _Keys(usable=False)

    assert not keys.can_store() and keys.source() is None
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        keys.save(_A_KEY)


# --- the local server -----------------------------------------------------------------


@pytest.fixture
def studio(tmp_path):
    session, _ = _session(
        tmp_path,
        _reply(_text("Painting."), _use("a", "paint", filename="p.aseprite"), stop="tool_use"),
        _reply(_text("Done.")),
    )
    server = make_server(session, port=0, keys=_Keys())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield session, server
    server.shutdown()
    server.server_close()


def _http(server, path, *, token=None, host=None, body=None, content_type="application/json"):
    headers = {"X-Studio-Token": server.studio_token if token is None else token}
    if host:
        headers["Host"] = host
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = content_type
    request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}",
                                     data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_the_server_listens_on_loopback_only(studio):
    _, server = studio

    assert server.server_address[0] == "127.0.0.1"
    assert url_for(server).startswith("http://127.0.0.1:")


@pytest.mark.parametrize("path", ["/", "/api/state", "/api/sprites", "/api/transcript"])
def test_nothing_is_served_without_the_launch_token(studio, path):
    _, server = studio

    assert _http(server, path, token="")[0] == 403
    assert _http(server, path, token="a-guess")[0] == 403


def test_a_request_addressed_to_another_host_is_refused(studio):
    """What a DNS-rebinding page would send: the right port, somebody else's name."""
    _, server = studio

    assert _http(server, "/api/state", host="attacker.example")[0] == 403


def test_a_post_has_to_be_json(studio):
    """A cross-site form can post text/plain without a preflight; it cannot post this."""
    session, server = studio

    assert _http(server, "/api/chat", body={"text": "hi"}, content_type="text/plain")[0] == 415
    assert session.messages == []


def test_the_token_can_ride_in_the_url_that_opens_the_page(studio):
    _, server = studio

    status, page = _http(server, f"/?t={server.studio_token}", token="")
    assert status == 200 and b"Aseprite Studio" in page


def test_a_chat_turn_streams_its_events_and_ends_with_done(studio):
    _, server = studio

    status, raw = _http(server, "/api/chat", body={"text": "paint it"})
    events = [json.loads(chunk[6:]) for chunk in raw.decode().split("\n\n") if chunk.startswith("data: ")]

    assert status == 200
    assert events[0] == {"type": "user", "text": "paint it"}
    assert events[-1] == {"type": "done", "reason": "end"}
    assert [e["name"] for e in events if e["type"] == "tool_call"] == ["paint"]
    transcript = json.loads(_http(server, "/api/transcript")[1])["events"]
    assert [e["type"] for e in transcript][-1] == "done"
    state = json.loads(_http(server, "/api/state")[1])
    assert state["busy"] is False and state["usage"]["requests"] == 2


def test_an_empty_message_is_refused_before_it_costs_anything(studio):
    session, server = studio

    assert _http(server, "/api/chat", body={"text": "   "})[0] == 400
    assert session.usage.requests == 0


def test_a_preview_that_cannot_be_rendered_says_why(studio):
    _, server = studio

    status, body = _http(server, "/api/preview?file=no_such_sprite.aseprite")

    assert status == 400 and "No such sprite" in json.loads(body)["error"]


def test_a_key_given_to_the_page_is_stored_and_never_sent_back(studio, no_key_in_environment):
    session, server = studio
    session._client = object()

    status, body = _http(server, "/api/key", body={"key": _A_KEY})

    assert status == 200 and json.loads(body) == {"source": "keychain"}
    assert session._client is None, "the next turn has to build a client with the new key"
    for path in ("/api/state", "/api/transcript", "/api/sprites", f"/?t={server.studio_token}"):
        assert _A_KEY.encode() not in _http(server, path)[1], path
    state = json.loads(_http(server, "/api/state")[1])
    assert state["key"] == {"source": "keychain", "can_store": True}

    assert json.loads(_http(server, "/api/key/forget", body={})[1]) == {"source": None}


def test_a_bad_key_is_refused_with_a_reason(studio, no_key_in_environment):
    _, server = studio

    status, body = _http(server, "/api/key", body={"key": "nope"})

    assert status == 400 and "does not look like an API key" in json.loads(body)["error"]


def test_a_new_chat_clears_the_conversation_and_keeps_the_spend(studio):
    session, server = studio
    _http(server, "/api/chat", body={"text": "paint it"})

    assert _http(server, "/api/reset", body={})[0] == 200
    assert session.messages == [] and session.events == []
    assert session.usage.requests == 2


# --- what ships -----------------------------------------------------------------------


def test_the_page_loads_nothing_from_the_network_and_writes_no_markup():
    """It shows model output and file names, so it builds every node with textContent;
    and a local tool that phoned a CDN would leak that it is running."""
    page = resources.files("aseprite_mcp.studio").joinpath("static", "index.html").read_text("utf-8")

    assert page.isascii()
    assert "http://" not in page and "https://" not in page and 'src="//' not in page
    assert "innerHTML" not in page and "insertAdjacentHTML" not in page and "document.write" not in page


def test_the_mcp_server_never_imports_the_studio_or_the_sdk():
    code = (
        "import sys, aseprite_mcp.server\n"
        "bad = [m for m in sys.modules if m == 'anthropic' or m.startswith('aseprite_mcp.studio')]\n"
        "sys.exit(repr(bad) if bad else 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr


def test_the_studio_modules_import_without_the_sdk():
    """The SDK is an optional extra, so `aseprite-studio` has to get as far as saying so."""
    code = (
        "import sys\n"
        "sys.modules['anthropic'] = None\n"
        "import aseprite_mcp.studio.agent, aseprite_mcp.studio.web, aseprite_mcp.studio.__main__ as m\n"
        "try:\n"
        "    m.main(['--no-open', '--port', '0'])\n"
        "except SystemExit as exc:\n"
        "    sys.exit(0 if '--extra studio' in str(exc) else 'wrong message: ' + str(exc))\n"
        "sys.exit('started without the SDK')\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)

    assert done.returncode == 0, done.stderr


# --- the app window -------------------------------------------------------------------


def test_the_window_shows_the_studio_url_and_keeps_nothing_between_runs(monkeypatch):
    from aseprite_mcp.studio import window

    made, started = [], []
    fake = NS(create_window=lambda *a, **k: made.append((a, k)), start=lambda **k: started.append(k))
    monkeypatch.setitem(sys.modules, "webview", fake)

    assert window.available()
    window.run("http://127.0.0.1:1/?t=x")

    (args, options), = made
    assert args == (window.TITLE, "http://127.0.0.1:1/?t=x")
    assert options["text_select"] is True
    assert started == [{"private_mode": True}]


def test_without_a_web_view_the_window_reports_itself_unavailable(monkeypatch):
    from aseprite_mcp.studio import window

    monkeypatch.setitem(sys.modules, "webview", None)

    assert not window.available()


def test_the_app_serves_while_its_window_is_open_and_stops_when_it_closes(monkeypatch, capsys):
    from aseprite_mcp.studio import __main__ as app

    seen = {}

    def window_run(url):
        # The window is open: the page has to be reachable now, on a port of its own.
        with urllib.request.urlopen(url, timeout=30) as reply:
            seen["status"], seen["url"] = reply.status, url

    monkeypatch.setattr(app, "KeyStore", _Keys)
    monkeypatch.setattr(app.window, "available", lambda: True)
    monkeypatch.setattr(app.window, "run", window_run)

    app.main([])

    assert seen["status"] == 200
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(seen["url"], timeout=5)
    printed = capsys.readouterr().out
    assert "?t=" not in printed, "the token is only printed when someone has to open the URL by hand"


def test_the_app_falls_back_to_the_browser_when_there_is_no_window(monkeypatch, capsys):
    from aseprite_mcp.studio import __main__ as app

    opened = []
    monkeypatch.setattr(app, "KeyStore", _Keys)
    monkeypatch.setattr(app.window, "available", lambda: False)
    monkeypatch.setattr(app.webbrowser, "open", opened.append)
    monkeypatch.setattr(app, "make_server", lambda *a, **k: NS(
        server_address=("127.0.0.1", 1), studio_token="tok",
        serve_forever=lambda: None, shutdown=lambda: None, server_close=lambda: None))

    app.main([])

    assert opened == ["http://127.0.0.1:1/?t=tok"]
    assert "opening in the browser instead" in capsys.readouterr().out
