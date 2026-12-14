"""scripts/studio_demo.py, the parts that need no editor (pure tier).

The demo is the studio with a scripted stand-in for Claude, so a contributor can work on
the page for free. What can be pinned without launching Aseprite is the stand-in itself
(its replies have the shape the real loop consumes, and it starts over for a second
message), the arguments, the refusal to draw into a folder that has files in it, the
missing-editor exit, and that its key store never finds a keychain.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from aseprite_mcp.studio import toolbox
from aseprite_mcp.studio.agent import Session
from aseprite_mcp.studio.checkpoints import Checkpoints
from aseprite_mcp.studio.toolbox import Outcome

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "studio_demo.py"


@pytest.fixture(scope="module")
def demo():
    spec = importlib.util.spec_from_file_location("studio_demo", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Tools:
    """A toolbox that answers like the real one would to the demo's script.

    It refuses an argument the tool does not declare, which is how the real door treats
    `fill` on draw_rectangle, and it hands back an image for a preview.
    """

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def definitions(self, *, search=False):
        schema = {"type": "object", "properties": {"filename": {"type": "string"}}}
        names = ("draw_pixels", "draw_rectangle", "render_preview")
        listed = [{"name": n, "description": "", "input_schema": schema} for n in names]
        return [dict(toolbox.SEARCH_TOOL), *listed] if search else listed

    def read_only_names(self):
        return frozenset({"render_preview"})

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "draw_rectangle" and "fill" in arguments:
            text = "Refused: draw_rectangle has no argument named 'fill'."
            return Outcome(content=[{"type": "text", "text": text}], is_error=True, text=text)
        images = [{"media_type": "image/png", "data": "iVBORw0KGgo="}] if name == "render_preview" else []
        return Outcome(content=[{"type": "text", "text": f"{name} ok"}], text=f"{name} ok",
                       images=images)


def _session(demo, tmp_path):
    claude = demo.ScriptedClaude()
    tools = _Tools()
    session = Session(lambda: claude, tools=tools, checkpoints=Checkpoints(tmp_path / "undo"),
                      review_passes=0)
    return session, claude, tools


def _turn(session, text="draw it"):
    events: list[dict] = []
    reason = session.run_turn(text, events.append)
    return reason, events


def test_a_scripted_turn_runs_its_tools_and_ends_cleanly(demo, tmp_path):
    session, claude, tools = _session(demo, tmp_path)

    reason, events = _turn(session)

    assert reason == "end"
    assert [name for name, _ in tools.calls] == ["draw_pixels", "draw_rectangle", "render_preview"]
    assert events[-1] == {"type": "done", "reason": "end"}
    assert len(claude.requests) == len(demo.SCRIPT)
    assert any("Done." in e.get("text", "") for e in events if e["type"] == "text")


def test_the_refused_call_comes_back_to_the_model_as_an_error_result(demo, tmp_path):
    session, _claude, _tools = _session(demo, tmp_path)

    _turn(session)

    results = [block for message in session.messages if message["role"] == "user"
               and isinstance(message["content"], list)
               for block in message["content"] if isinstance(block, dict)
               and block.get("type") == "tool_result"]
    assert [bool(r.get("is_error")) for r in results] == [False, True, False]


def test_every_tool_use_in_the_history_is_answered_by_the_next_message(demo, tmp_path):
    session, _claude, _tools = _session(demo, tmp_path)

    _turn(session)

    for index, message in enumerate(session.messages):
        if message["role"] != "assistant":
            continue
        wanted = [b.id for b in message["content"] if b.type == "tool_use"]
        if wanted:
            answered = [b["tool_use_id"] for b in session.messages[index + 1]["content"]]
            assert answered == wanted


def test_the_script_starts_over_so_a_second_message_works_too(demo, tmp_path):
    session, claude, tools = _session(demo, tmp_path)

    first, _ = _turn(session, "first")
    second, events = _turn(session, "second")

    assert (first, second) == ("end", "end")
    assert len(claude.requests) == 2 * len(demo.SCRIPT)
    assert len(tools.calls) == 6
    assert events[-1]["reason"] == "end"


def test_tool_use_ids_are_never_reused_across_turns(demo, tmp_path):
    session, _claude, _tools = _session(demo, tmp_path)

    _turn(session)
    _turn(session)

    ids = [b.id for m in session.messages if m["role"] == "assistant"
           for b in m["content"] if b.type == "tool_use"]
    assert len(ids) == 6
    assert len(set(ids)) == len(ids)


def test_each_reply_reports_token_counts_so_the_cost_meter_moves(demo, tmp_path):
    session, _claude, _tools = _session(demo, tmp_path)

    _turn(session)

    assert session.usage.cost > 0


def test_the_script_shows_a_refusal_a_preview_and_a_closing_sentence(demo):
    calls = [(name, args) for _words, tools, _stop in demo.SCRIPT for name, args in tools]
    names = [name for name, _ in calls]

    assert "render_preview" in names
    assert any(name == "draw_rectangle" and "fill" in args for name, args in calls)
    assert demo.SCRIPT[-1][1] == [] and demo.SCRIPT[-1][0]
    assert demo.SCRIPT[-1][2] == "end_turn"


def test_a_fake_client_never_needs_a_key_or_the_network(demo):
    claude = demo.ScriptedClaude()

    with claude.beta.messages.stream(model="m", messages=[]) as stream:
        events = list(stream)
        final = stream.get_final_message()

    assert [e.type for e in events] == ["text"]
    assert final.stop_reason == "tool_use"
    assert [b.type for b in final.content] == ["text", "tool_use", "tool_use"]


def test_the_arguments_default_to_any_free_port_and_the_app_window(demo):
    args = demo.parse_args([])

    assert args.port == 0
    assert args.workspace is None
    assert not (args.seed or args.browser or args.no_open)


def test_the_arguments_accept_a_port_a_workspace_and_a_way_to_open(demo, tmp_path):
    args = demo.parse_args(["--port", "8123", "--workspace", str(tmp_path), "--seed", "--no-open"])

    assert (args.port, args.workspace, args.seed, args.no_open) == (8123, tmp_path, True, True)
    assert demo.parse_args(["--browser"]).browser


def test_browser_and_no_open_cannot_be_given_together(demo):
    with pytest.raises(SystemExit) as stopped:
        demo.parse_args(["--browser", "--no-open"])

    assert stopped.value.code != 0


def test_a_port_out_of_range_is_refused(demo):
    with pytest.raises(SystemExit) as stopped:
        demo.parse_args(["--port", "70000"])

    assert stopped.value.code != 0


def test_it_will_not_seed_into_a_folder_that_already_has_files(demo, tmp_path):
    (tmp_path / "mine.aseprite").write_bytes(b"x")

    with pytest.raises(SystemExit) as stopped:
        demo.check_can_seed(tmp_path, seed=False)

    assert "--seed" in str(stopped.value)
    assert (tmp_path / "mine.aseprite").read_bytes() == b"x"


def test_a_folder_with_only_a_subfolder_in_it_counts_as_having_files(demo, tmp_path):
    (tmp_path / "items").mkdir()

    with pytest.raises(SystemExit):
        demo.check_can_seed(tmp_path, seed=False)


def test_an_empty_or_new_folder_may_be_seeded(demo, tmp_path):
    demo.check_can_seed(tmp_path, seed=False)
    demo.check_can_seed(tmp_path / "not-there-yet", seed=False)


def test_passing_seed_allows_a_folder_that_has_files(demo, tmp_path):
    (tmp_path / "mine.aseprite").write_bytes(b"x")

    demo.check_can_seed(tmp_path, seed=True)


def test_a_path_that_is_a_file_is_not_a_workspace(demo, tmp_path):
    target = tmp_path / "a-file"
    target.write_text("x", encoding="ascii")

    with pytest.raises(SystemExit):
        demo.check_can_seed(target, seed=False)


def test_without_aseprite_it_says_so_and_exits_non_zero_before_touching_anything(demo, tmp_path,
                                                                                 monkeypatch):
    # Said here, not left to the tier: this file also runs with a real Aseprite, and then
    # the demo would find it, start for real, and serve until somebody stopped it.
    monkeypatch.setenv("ASEPRITE_PATH", str(tmp_path / "there-is-no-aseprite-here"))
    target = tmp_path / "ws"

    with pytest.raises(SystemExit) as stopped:
        demo.main(["--workspace", str(target), "--no-open"])

    assert "Aseprite was not found" in str(stopped.value)
    assert not target.exists()


def test_the_demo_key_store_never_reports_a_usable_keychain(demo, monkeypatch):
    # Even with a keyring module that would happily answer, the demo asks it nothing.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "")
    store = demo.NoKeychain()

    assert store._keyring() is None
    assert store.can_store() is False
    assert store.stored() is None
    assert store.source() is None
