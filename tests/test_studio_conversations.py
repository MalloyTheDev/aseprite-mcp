"""Aseprite Studio: several conversations in one workspace, switched between.

No Aseprite and no network. Claude is the scripted client from `test_studio`, and each
test has a workspace of its own under its own temporary folder.
"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from aseprite_mcp.studio import agent, checkpoints, launch, project
from aseprite_mcp.studio.agent import Busy, Session
from aseprite_mcp.studio.checkpoints import Checkpoints
from aseprite_mcp.studio.project import ConversationFile, Conversations
from test_studio import _Claude, _http, _reply, _serve, _text, _Tools, _use

pytestmark = pytest.mark.pure

_BAD_IDS = ["..\\x", "../x", "c-0123456789ab/../x", "c-0123456789AB", "c-123", "", None, 5,
            ["c-0123456789ab"], "C:\\x", "c-0123456789ab.json"]


@pytest.fixture(autouse=True)
def desktop(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    workspace = tmp_path / "ws"
    (workspace / ".studio").mkdir(parents=True)
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(workspace))
    monkeypatch.setattr(checkpoints, "scratch_parent", lambda: scratch)
    monkeypatch.setattr(launch, "log_path", lambda: tmp_path / "logs" / "studio.log")
    monkeypatch.setattr(launch, "show_message", lambda text, title=launch.TITLE: None)
    return NS(scratch=scratch, workspace=workspace.resolve(), studio=workspace / ".studio")


def _store(desktop):
    store = Conversations(desktop.studio)
    note = store.start()
    return store, note


class _Painter(_Tools):
    """`paint` writes the next of `pictures` into p.aseprite, as a real tool would."""

    def __init__(self, desktop, pictures):
        super().__init__(on_call=self._paint)
        self._path = desktop.workspace / "p.aseprite"
        self._pictures = list(pictures)

    def _paint(self, name):
        if name == "paint":
            self._path.write_bytes(self._pictures.pop(0))


def _session(desktop, *replies, tools=None):
    store, _ = _store(desktop)
    claude = _Claude(*replies)
    session = Session(lambda: claude, tools=tools or _Tools(), conversations=store,
                      checkpoints=Checkpoints(desktop.scratch / "undo"), review_passes=0)
    session.restore()
    return session, claude, store


def _paints(text="Painting."):
    return [_reply(_text(text), _use("a", "paint", filename="p.aseprite"), stop="tool_use"),
            _reply(_text("Done."))]


# --- the store and the migration -------------------------------------------------------


def test_an_old_conversation_file_becomes_one_conversation_with_its_transcript(desktop):
    events = [{"type": "user", "text": "Draw a sword\nwith a gem"}, {"type": "text", "text": "ok"}]
    messages = [{"role": "user", "content": "Draw a sword"}]
    ConversationFile(desktop.studio / "conversation.json").save(
        fingerprint="f", messages=messages, events=events, style=None)

    store, note = _store(desktop)

    assert note is None
    ident, = store.ids()
    saved = store.load(ident)
    assert saved["events"] == events and saved["messages"] == messages
    assert saved["title"] == "Draw a sword" and store.active == ident
    assert not (desktop.studio / "conversation.json").exists()
    assert (desktop.studio / "conversation.json.migrated").exists()

    again, _ = _store(desktop)
    assert again.ids() == [ident], "starting again imports nothing twice"


def test_a_crash_after_the_copy_and_before_the_rename_finishes_the_rename(desktop, monkeypatch):
    ConversationFile(desktop.studio / "conversation.json").save(
        fingerprint="f", messages=[], events=[{"type": "user", "text": "hi"}])
    with monkeypatch.context() as patched:
        patched.setattr(Conversations, "_retire_legacy", lambda self: None)
        first, _ = _store(desktop)
    ident, = first.ids()
    assert (desktop.studio / "conversation.json").exists(), "the crash left the old file"

    again, note = _store(desktop)
    assert again.ids() == [ident] and note is None
    assert not (desktop.studio / "conversation.json").exists()
    assert (desktop.studio / "conversation.json.migrated").exists()


def test_a_crash_before_the_index_is_written_still_imports_once(desktop, monkeypatch):
    ConversationFile(desktop.studio / "conversation.json").save(
        fingerprint="f", messages=[], events=[{"type": "user", "text": "hi"}])
    with monkeypatch.context() as patched:
        def crash(self):
            raise KeyboardInterrupt("killed")
        patched.setattr(Conversations, "_write_index", crash)
        with pytest.raises(KeyboardInterrupt):
            _store(desktop)

    again, _ = _store(desktop)
    assert len(again.ids()) == 1, "the copy is found by its file, and not made again"
    assert (desktop.studio / "conversation.json.migrated").exists()


def test_an_unreadable_old_file_is_left_in_place_and_reported(desktop):
    legacy = desktop.studio / "conversation.json"
    legacy.write_text("{not json", encoding="utf-8")

    store, note = _store(desktop)

    assert "could not be read" in note and legacy.read_text(encoding="utf-8") == "{not json"
    assert store.ids() == []


def test_a_damaged_index_is_rebuilt_from_the_files(desktop):
    store, _ = _store(desktop)
    one = store.create("claude-x-1", "high")
    two = store.create("claude-x-1", "high")
    (desktop.studio / "conversations" / "index.json").write_text("garbage", encoding="utf-8")

    again, _ = _store(desktop)
    listed = [c["id"] for c in again.listing()["conversations"]]
    assert sorted(listed) == sorted([one, two]) and again.active in (one, two)


def test_files_that_are_not_conversations_are_ignored(desktop):
    store, _ = _store(desktop)
    folder = desktop.studio / "conversations"
    (folder / "..x.json").write_text("{}", encoding="utf-8")
    (folder / "c-0123456789ab.json").write_text('{"version": 2, "id": "c-other"}', encoding="utf-8")
    assert store.load("c-0123456789ab") is None
    assert "..x" not in store.ids()


@pytest.mark.parametrize("ident", _BAD_IDS)
def test_every_store_operation_refuses_an_id_it_did_not_make(desktop, ident):
    store, _ = _store(desktop)
    for call in (store.load, store.set_active, store.delete, lambda i: store.rename(i, "t"),
                 lambda i: store.save(i, {})):
        try:
            outcome = call(ident)
        except ValueError:
            continue
        assert outcome in (None, False)
    assert list((desktop.studio / "conversations").iterdir()) == \
        [desktop.studio / "conversations" / "index.json"]


def test_the_count_is_capped(desktop, monkeypatch):
    monkeypatch.setattr(project, "MAX_CONVERSATIONS", 2)
    store, _ = _store(desktop)
    store.create(None, None)
    store.create(None, None)
    with pytest.raises(ValueError, match="most the studio keeps"):
        store.create(None, None)


def test_a_linked_conversations_folder_is_refused(desktop, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    try:
        (desktop.studio / "conversations").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("this machine cannot make symbolic links without elevation")
    with pytest.raises(project.ConversationsRefused):
        Conversations(desktop.studio).start()
    assert list(elsewhere.iterdir()) == []


# --- the session -----------------------------------------------------------------------


def test_new_chat_keeps_the_old_conversation(desktop):
    session, _, store = _session(desktop, *_paints())
    session.run_turn("draw a sword", lambda _e: None)
    first = session.conversation_id

    session.reset()

    assert session.conversation_id != first and session.messages == []
    assert len(store.ids()) == 2 and store.load(first)["events"]
    assert store.active == session.conversation_id


def test_switching_away_and_back_returns_identical_messages(desktop):
    session, _, _ = _session(desktop, *_paints(), *_paints("Again."))
    session.run_turn("draw a sword", lambda _e: None)
    a, a_messages, a_events = session.conversation_id, json.dumps(
        project.plain(session.messages)), list(session.events)
    session.reset()
    b = session.conversation_id
    session.run_turn("draw a shield", lambda _e: None)

    assert session.open_conversation(a)["restored"] == "all"
    assert json.dumps(project.plain(session.messages)) == a_messages and session.events == a_events
    session.open_conversation(b)
    assert session.open_conversation(a)["restored"] == "all"
    assert json.dumps(project.plain(session.messages)) == a_messages


def test_switching_while_a_turn_runs_is_refused(desktop):
    session, _, store = _session(desktop)
    other = store.create(None, None)
    session._busy.acquire()
    try:
        with pytest.raises(Busy):
            session.open_conversation(other)
        with pytest.raises(Busy):
            session.delete_conversation(other)
        with pytest.raises(Busy):
            session.rename_conversation(other, "x")
    finally:
        session._busy.release()


@pytest.mark.parametrize("ident", _BAD_IDS)
def test_every_session_operation_refuses_a_bad_id(desktop, ident):
    session, _, _ = _session(desktop)
    for call in (session.open_conversation, session.delete_conversation,
                 lambda i: session.rename_conversation(i, "t")):
        with pytest.raises(ValueError):
            call(ident)


def test_a_turn_in_b_that_changes_a_file_a_knew_is_said_in_a_s_next_request(desktop):
    tools = _Painter(desktop, [b"from A", b"from B", b"A again"])
    session, claude, _ = _session(desktop, *_paints(), *_paints(), *_paints(), tools=tools)
    session.run_turn("draw it", lambda _e: None)
    a = session.conversation_id
    session.reset()
    session.run_turn("change it", lambda _e: None)
    session.open_conversation(a)

    session.run_turn("carry on", lambda _e: None)

    said = claude.requests[-2]["messages"][-1]["content"]
    assert "[studio] These files were changed since this conversation last worked on them" in said
    assert "p.aseprite" in said and said.endswith("carry on")
    first_b = claude.requests[2]["messages"][-1]["content"]
    assert "[studio]" not in first_b, "B never knew the file, so it is told nothing"


def test_the_stale_line_is_said_once_and_names_vanished_files(desktop):
    tools = _Painter(desktop, [b"one", b"two"])
    session, claude, _ = _session(desktop, *_paints(), _reply(_text("ok")), _reply(_text("ok")),
                                  tools=tools)
    session.run_turn("draw it", lambda _e: None)
    (desktop.workspace / "p.aseprite").unlink()
    session.run_turn("look", lambda _e: None)
    session.run_turn("and again", lambda _e: None)

    assert "these files are gone: p.aseprite" in claude.requests[2]["messages"][-1]["content"].lower()
    assert "[studio]" not in claude.requests[3]["messages"][-1]["content"]


def test_the_stale_line_names_at_most_twenty_files():
    from aseprite_mcp.studio.agent import _stale_line

    line = _stale_line([f"f{n}.png" for n in range(25)], ["gone.png"])
    assert "f19.png" in line and "f20.png" not in line and "gone.png" not in line
    assert line.endswith("(6 more not named.)")


def test_the_known_files_survive_a_restart(desktop):
    tools = _Painter(desktop, [b"one"])
    session, _, _ = _session(desktop, *_paints(), tools=tools)
    session.run_turn("draw it", lambda _e: None)
    (desktop.workspace / "p.aseprite").write_bytes(b"edited elsewhere")

    later, claude, _ = _session(desktop, _reply(_text("ok")))
    later.run_turn("go on", lambda _e: None)
    assert "p.aseprite" in claude.requests[0]["messages"][-1]["content"]


def test_per_conversation_usage_sums_to_the_run_total(desktop):
    session, _, store = _session(desktop, *_paints(), *_paints())
    session.run_turn("one", lambda _e: None)
    a = session.conversation_id
    session.reset()
    session.run_turn("two", lambda _e: None)
    session.save()

    listed = {c["id"]: c["usage"] for c in store.listing()["conversations"]}
    total = sum(entry["cost"] for entry in listed.values())
    assert total == pytest.approx(session.usage.cost)
    assert sum(entry["requests"] for entry in listed.values()) == session.usage.requests == 4

    session.delete_conversation(a)
    retired = store.listing()["retired"]
    assert retired["cost"] == pytest.approx(listed[a]["cost"]) and retired["requests"] == 2


def test_deleting_the_open_conversation_opens_a_new_one(desktop):
    session, _, store = _session(desktop)
    first = session.conversation_id
    session.delete_conversation(first)
    assert session.conversation_id != first and store.ids() == [session.conversation_id]


def test_a_conversation_made_with_another_model_switches_to_it_and_says_so(desktop):
    session, _, store = _session(desktop)
    other = store.create("claude-other-model-1", "high")
    outcome = session.open_conversation(other)
    assert outcome["adopted"] and session.model == "claude-other-model-1"
    assert "switched to it" in session.events[-1]["text"]


def test_each_conversation_keeps_its_own_model_and_effort(desktop, monkeypatch):
    """A choice is saved when it is made, comes back when the conversation is opened
    again, and comes back after a restart unless the restart named one at launch."""
    monkeypatch.delenv("ASEPRITE_STUDIO_MODEL", raising=False)
    monkeypatch.delenv("ASEPRITE_STUDIO_EFFORT", raising=False)
    session, _, store = _session(desktop)
    first = session.conversation_id
    session.configure(model="claude-sonnet-5-5", effort="low")
    assert store.load(first)["model"] == "claude-sonnet-5-5" and store.load(first)["effort"] == "low"

    other = store.create("claude-opus-5-5", "high")
    session.open_conversation(other)
    assert (session.model, session.effort) == ("claude-opus-5-5", "high")
    session.open_conversation(first)
    assert (session.model, session.effort) == ("claude-sonnet-5-5", "low")

    again = Session(lambda: None, tools=_Tools(), conversations=Conversations(desktop.studio),
                    checkpoints=Checkpoints(desktop.scratch / "undo2"))
    again._conversations.start()
    again.restore()
    assert (again.model, again.effort) == ("claude-sonnet-5-5", "low")

    named = Session(lambda: None, tools=_Tools(), model="claude-fable-5-2", effort="max",
                    conversations=Conversations(desktop.studio),
                    checkpoints=Checkpoints(desktop.scratch / "undo3"))
    named._conversations.start()
    named.restore()
    assert (named.model, named.effort) == ("claude-fable-5-2", "max"), "named at launch wins"


def test_a_saved_choice_that_is_not_valid_is_not_taken(desktop):
    session, _, store = _session(desktop)
    model, effort = session.model, session.effort
    bad = store.create("not a model id!", "turbo")
    session.open_conversation(bad)
    assert (session.model, session.effort) == (model, effort)


def test_a_rename_is_kept_and_checked(desktop):
    session, _, store = _session(desktop)
    session.rename_conversation(session.conversation_id, "  Sword  ")
    assert store.load(session.conversation_id)["title"] == "Sword"
    for bad in ["", "   ", "a\nb", "x" * 121, 5]:
        with pytest.raises(ValueError):
            session.rename_conversation(session.conversation_id, bad)


def test_restoring_under_a_new_prompt_keeps_the_transcript_and_says_so(desktop):
    store, _ = _store(desktop)
    ident = store.create(None, None)
    store.save(ident, {"title": "", "fingerprint": "from an older version", "messages": [
        {"role": "user", "content": "x"}], "events": [{"type": "user", "text": "x"}]})
    session = Session(lambda: None, tools=_Tools(), conversations=store,
                      checkpoints=Checkpoints(desktop.scratch / "undo"))

    assert session.restore() == "transcript"
    assert session.messages == [] and session.events[0] == {"type": "user", "text": "x"}
    assert "Claude does not remember it and starts fresh" in session.events[-1]["text"]


def _saved_under(desktop, request, messages, *, reworded: bool):
    store, _ = _store(desktop)
    ident = store.create(None, None)
    store.save(ident, {"title": "", "fingerprint": project.fingerprint(request),
                       "wording": "old wording" if reworded else project.wording(request),
                       "messages": messages, "events": [{"type": "user", "text": "draw"}]})
    return store


_THOUGHT = [
    {"role": "user", "content": "draw"},
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "s"},
                                      {"type": "text", "text": "Drawn."}]},
    {"role": "assistant", "content": [{"type": "redacted_thinking", "data": "d"}]},
]


def test_a_reworded_prompt_keeps_the_history_without_its_thinking(desktop):
    """Wording is not what a history needs; a thinking block is bound to the exact request,
    so those alone are left out, and an assistant turn that was only thinking goes too."""
    probe = Session(lambda: None, tools=_Tools())
    store = _saved_under(desktop, probe._request(), _THOUGHT, reworded=True)
    session = Session(lambda: None, tools=_Tools(), conversations=store,
                      checkpoints=Checkpoints(desktop.scratch / "undo"))

    assert session.restore() == "all"
    assert session.messages == [{"role": "user", "content": "draw"},
                                {"role": "assistant", "content": [{"type": "text", "text": "Drawn."}]}]
    assert not any(e.get("type") == "notice" for e in session.events)


def test_the_same_wording_keeps_the_thinking_too(desktop):
    probe = Session(lambda: None, tools=_Tools())
    store = _saved_under(desktop, probe._request(), _THOUGHT, reworded=False)
    session = Session(lambda: None, tools=_Tools(), conversations=store,
                      checkpoints=Checkpoints(desktop.scratch / "undo"))

    assert session.restore() == "all" and session.messages == _THOUGHT


def test_what_the_fingerprint_covers():
    """The model, the tools' names and schemas, and the history version change it; the
    wording of the system prompt and of the descriptions does not."""
    request = {"model": "m", "system": [{"type": "text", "text": "a"}],
               "tools": [{"name": "t", "description": "d", "input_schema": {"type": "object"}}]}
    same = project.fingerprint(request)
    reworded = {**request, "system": [{"type": "text", "text": "b"}],
                "tools": [{**request["tools"][0], "description": "e"}]}
    assert project.fingerprint(reworded) == same
    assert project.wording(reworded) != project.wording(request)
    for changed in ({**request, "model": "n"},
                    {**request, "tools": [{**request["tools"][0], "name": "u"}]},
                    {**request, "tools": [{**request["tools"][0],
                                           "input_schema": {"type": "object", "properties": {}}}]},
                    {**request, "tools": [*request["tools"], {"name": "v", "input_schema": {}}]}):
        assert project.fingerprint(changed) != same
    assert project.HISTORY_VERSION == 2
    deferred = {**request, "tools": [{**request["tools"][0], "defer_loading": True}]}
    assert project.fingerprint(deferred) != same, "a tool moved out of the loaded set"


def test_the_fingerprint_changes_with_the_history_version(monkeypatch):
    request = {"model": "m", "system": [], "tools": [{"name": "t", "input_schema": {}}]}
    same = project.fingerprint(request)
    monkeypatch.setattr(project, "HISTORY_VERSION", project.HISTORY_VERSION + 1)
    assert project.fingerprint(request) != same


def test_the_single_file_store_keeps_the_wording_so_a_restart_keeps_the_thinking(desktop):
    """Without the wording saved, every restart would look reworded and strip thinking."""
    path = desktop.studio / "conversation.json"
    first = Session(lambda: None, tools=_Tools(), store=ConversationFile(path))
    first.messages[:] = _THOUGHT
    first.events[:] = [{"type": "user", "text": "draw"}]
    first.save()
    saved = ConversationFile(path).load()
    assert saved["wording"] == project.wording(first._request())

    again = Session(lambda: None, tools=_Tools(), store=ConversationFile(path))
    assert again.restore() == "all" and again.messages == _THOUGHT


# --- the routes ------------------------------------------------------------------------


@pytest.fixture
def served(desktop):
    session, _, store = _session(desktop)
    server = _serve(session)
    yield session, server, store
    server.shutdown()
    server.server_close()


def test_the_routes_list_open_rename_and_delete(served):
    session, server, store = served
    status, body, _ = _http(server, "/api/conversations")
    listed = json.loads(body)
    assert status == 200 and listed["active"] == session.conversation_id
    assert listed["most"] == 50 and listed["retired"]["cost"] == 0

    status, body, _ = _http(server, "/api/conversation/new", body={})
    assert status == 200 and len(json.loads(body)["conversations"]) == 2
    first = next(c["id"] for c in json.loads(body)["conversations"]
                 if c["id"] != session.conversation_id)

    status, body, _ = _http(server, "/api/conversation/open", body={"id": first})
    assert status == 200 and json.loads(body)["restored"] in ("none", "all")
    status, _, _ = _http(server, "/api/conversation/rename", body={"id": first, "title": "Mine"})
    assert status == 200 and store.load(first)["title"] == "Mine"

    state = json.loads(_http(server, "/api/state")[1])
    assert state["conversation"]["id"] == first and state["conversation"]["title"] == "Mine"


@pytest.mark.parametrize("action", ["open", "rename", "delete"])
@pytest.mark.parametrize("ident", _BAD_IDS)
def test_every_route_refuses_a_bad_id(served, action, ident):
    _, server, _ = served
    status, body, _ = _http(server, f"/api/conversation/{action}", body={"id": ident, "title": "t"})
    assert status == 400 and b"error" in body


def test_a_route_refuses_while_a_turn_runs(served):
    session, server, store = served
    other = store.create(None, None)
    session._busy.acquire()
    try:
        for action in ("open", "rename", "delete", "new"):
            status, _, _ = _http(server, f"/api/conversation/{action}", body={"id": other, "title": "t"})
            assert status == 409, action
    finally:
        session._busy.release()


def test_an_unknown_conversation_action_is_not_found(served):
    _, server, _ = served
    assert _http(server, "/api/conversation/explode", body={})[0] == 404


def test_new_chat_at_the_cap_is_refused_plainly(served, monkeypatch):
    monkeypatch.setattr(project, "MAX_CONVERSATIONS", 1)
    _, server, _ = served
    status, body, _ = _http(server, "/api/reset", body={})
    assert status == 400 and b"Delete one you no longer need" in body


# --- review findings: hostile files and the import -------------------------------------


_DEEP = "[" * 100_000 + "]" * 100_000


@pytest.mark.parametrize("where", ["conversations/c-0123456789ab.json", "conversations/index.json",
                                   "conversation.json", "opened.json"])
def test_a_deeply_nested_file_is_treated_as_damaged_not_a_crash(desktop, where):
    (desktop.studio / "conversations").mkdir()
    (desktop.studio / where).write_text(_DEEP, encoding="utf-8")

    store, note = _store(desktop)

    assert store.load("c-0123456789ab") is None
    if where == "conversation.json":
        assert "could not be read" in note
    assert project.LastOpened(desktop.studio / "opened.json").load() is None
    assert project.ConversationFile(desktop.studio / "conversation.json").load() is None


def test_a_deeply_nested_request_body_is_refused_plainly(served):
    _, server, _ = served
    status, body, _ = _http(server, "/api/conversation/open", body=_DEEP.encode())
    assert status == 400 and b"nests more than 64 levels deep" in body


@pytest.mark.parametrize("body, nested", [
    ('{"a": ' + "[" * 63 + "]" * 63 + "}", False),                 # 64 levels: accepted as JSON
    ('{"a": ' + "[" * 64 + "]" * 64 + "}", True),                  # 65: refused by the rule
    ('{"a": "' + "[" * 500 + '"}', False),                          # brackets inside a string
    ('{"a": "\\" ' + "[" * 2 + '", "b": "\\"' + "[" * 500 + '"}', False),  # escaped quotes
])
def test_request_nesting_is_bounded_by_rule_not_by_the_stack(served, body, nested):
    _, server, _ = served
    status, said, _ = _http(server, "/api/conversation/open", body=body.encode())
    assert (b"nests more than 64 levels deep" in said) is nested, said
    assert status == 400 or not nested


def test_an_old_file_is_renamed_beside_a_migrated_name_already_taken(desktop):
    ConversationFile(desktop.studio / "conversation.json").save(
        fingerprint="f", messages=[], events=[{"type": "user", "text": "hello"}])
    (desktop.studio / "conversation.json.migrated").write_text("someone else's", encoding="utf-8")

    store, note = _store(desktop)

    assert note is None and len(store.ids()) == 1
    assert (desktop.studio / "conversation.json.migrated").read_text(encoding="utf-8") == "someone else's"
    assert (desktop.studio / "conversation.json.migrated.1").exists()
    assert not (desktop.studio / "conversation.json").exists()


def test_an_old_file_left_in_place_is_not_imported_again_after_every_conversation_is_deleted(
        desktop, monkeypatch):
    ConversationFile(desktop.studio / "conversation.json").save(
        fingerprint="f", messages=[], events=[{"type": "user", "text": "hello"}])
    with monkeypatch.context() as patched:
        def locked(*_args):
            raise PermissionError("in use")
        patched.setattr(project.os, "rename", locked)
        store, note = _store(desktop)
    assert "could not be renamed" in note and "will not be brought in again" in note
    imported, = store.ids()
    other = store.create(None, None)
    store.delete(imported)
    (desktop.studio / "conversations" / f"{other}.json").unlink()

    again, note = _store(desktop)

    assert again.ids() == [] and again.imported and note is None
    # The rename that failed went through this time; the original is kept either way.
    assert (desktop.studio / "conversation.json.migrated").exists()


# ---- the default effort became low; a conversation keeps what it was made with ----------


def test_a_fresh_workspace_starts_at_low_and_a_saved_choice_wins_after_a_restart(desktop, monkeypatch):
    monkeypatch.delenv("ASEPRITE_STUDIO_EFFORT", raising=False)
    session, _, store = _session(desktop)
    assert session.effort == "low" and store.load(session.conversation_id)["effort"] == "low"
    session.configure(effort="medium")
    again = Session(lambda: None, tools=_Tools(), conversations=Conversations(desktop.studio),
                    checkpoints=Checkpoints(desktop.scratch / "undo2"))
    again._conversations.start()
    again.restore()
    assert again.effort == "medium", "the person's choice, kept with the conversation, wins"


def test_a_conversation_saved_with_no_effort_reopens_at_medium_the_default_it_was_made_at(
        desktop, monkeypatch):
    """Saved before the effort was kept: it was made at the old default, medium, and keeps
    that, at a restart and when opened from the list, rather than flipping to low. Its
    history replays: the effort is not part of the fingerprint."""
    monkeypatch.delenv("ASEPRITE_STUDIO_EFFORT", raising=False)
    session, _, store = _session(desktop)
    old = store.create("claude-opus-5-5", None)
    assert store.load(old)["effort"] is None
    session.open_conversation(old)
    assert session.effort == "medium"
    session.save()
    assert store.load(old)["effort"] == "medium", "recorded from now on"

    older = store.create("claude-opus-5-5", None)
    store.set_active(older)
    restarted = Session(lambda: None, tools=_Tools(), conversations=Conversations(desktop.studio),
                        checkpoints=Checkpoints(desktop.scratch / "undo3"))
    restarted._conversations.start()
    restarted.restore()
    assert restarted.conversation_id == older and restarted.effort == "medium"
    # New chat carries the effort in use, as any other choice does, and records it.
    restarted.reset()
    assert store.load(restarted.conversation_id)["effort"] == "medium"
    assert agent.DEFAULT_EFFORT == "low"


def test_the_effort_is_not_part_of_the_history_fingerprint():
    request = {"model": "claude-opus-5-5", "tools": [{"name": "t", "input_schema": {}}],
               "system": "s", "output_config": {"effort": "medium"}}
    assert project.fingerprint(request) == project.fingerprint(
        dict(request, output_config={"effort": "low"}))
