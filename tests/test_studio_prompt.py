"""Aseprite Studio: what the model is told, and the review pass, checked offline.

No Aseprite and no network. Claude is the scripted client from `test_studio`, and the
requests it was sent are what is inspected.
"""

from __future__ import annotations

import hashlib
import json
import re
from types import SimpleNamespace as NS

import pytest

from aseprite_mcp import app
from aseprite_mcp.studio import agent, checkpoints, launch, toolbox
from aseprite_mcp.studio.agent import Session
from aseprite_mcp.studio.checkpoints import Checkpoints
from aseprite_mcp.studio.toolbox import Outcome
from test_studio import _Claude, _reply, _text, _Tools, _use

pytestmark = pytest.mark.pure

# The MCP server's instructions as they were before the studio reused them in parts.
# An MCP client must keep being sent exactly this.
_INSTRUCTIONS_SHA256 = "e4c76c8ffb512e3ce9008c95a87663d0d0d7e43b12d6b076d0dd4abbe132a93d"
# Loaded tool definitions plus the system prompt, in characters. A pinned ceiling, so a
# change that makes every request dearer is a decision and not an accident. Measured at
# 77,9xx when set.
_SIZE_BUDGET = 80_000
# Tools the prompt names that are deliberately left deferred: each is for a step most
# turns never reach, and the prompt tells the model to search for what it cannot see.
_DEFERRED_ON_PURPOSE = {"export_game_asset_bundle", "import_spritesheet", "export_motion_trail"}


@pytest.fixture(autouse=True)
def desktop(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setattr(checkpoints, "scratch_parent", lambda: scratch)
    monkeypatch.setattr(launch, "log_path", lambda: tmp_path / "logs" / "studio.log")
    return NS(scratch=scratch, workspace=tmp_path / "ws")


def _session(desktop, *replies, tools=None, **options):
    claude = _Claude(*replies)
    session = Session(lambda: claude, tools=tools or _Tools(),
                      checkpoints=Checkpoints(desktop.scratch / "undo"), **options)
    return session, claude


def _registered() -> set[str]:
    return {tool["name"] for tool in toolbox.definitions()}


# --- the prompt ------------------------------------------------------------------------


def test_the_mcp_server_instructions_are_byte_identical_to_before_the_split():
    assert hashlib.sha256(app.INSTRUCTIONS.encode("utf-8")).hexdigest() == _INSTRUCTIONS_SHA256
    assert app.INSTRUCTIONS == (app.INTRO + app.WORKFLOW_NOTES + app.ART_HEADING + app.ART_ROUTE
                                + app.ART_NOTES)
    assert app.mcp.instructions == app.INSTRUCTIONS


def test_the_studio_swaps_only_the_route_bullet():
    assert app.ART_ROUTE not in agent.SYSTEM and agent._ART_ROUTE in agent.SYSTEM
    for part in (app.INTRO, app.WORKFLOW_NOTES, app.ART_HEADING, app.ART_NOTES):
        assert part in agent.SYSTEM


def test_the_studio_prompt_recommends_nothing_it_says_is_unavailable():
    said = agent.SYSTEM + agent._FIND_THE_REST
    assert "PixelPrep" not in said
    sentences = re.split(r"(?<=[.:;])\s+", " ".join(said.split()))
    for sentence in sentences:
        if "converter" in sentence:
            assert sentence.startswith("There is no pixel-art converter"), sentence


def test_the_route_bullet_says_what_draws_well_and_the_weak_case():
    route = " ".join(agent._ART_ROUTE.split())
    for needed in ("about 32 px", "full character or a scene", "one sentence", "`import_image`",
                   "`quantize_palette`", "clean it up by hand", "in parts"):
        assert needed in route, needed


def test_the_grid_block_is_short_and_gives_its_reasons():
    block = agent._IN_THE_STUDIO.split("Working at the grid")[1].split("  * A message")[0]
    words = len(block.split())
    assert 60 <= words <= 100, words
    for needed in ("64 px", "64x64", "legend", "`get_pixels`", "block-in", "arithmetic"):
        assert needed in block, needed


def test_every_tool_the_prompt_names_is_loaded_or_a_deliberate_exception():
    said = agent.SYSTEM + agent._FIND_THE_REST
    named = {name for name in re.findall(r"`([a-z_]+)", said) if name in _registered()}
    assert named, "the pattern finds the tool names"
    deferred = named - toolbox.EVERYDAY
    assert deferred == _DEFERRED_ON_PURPOSE


def test_the_everyday_list_holds_the_reference_route_and_removed_nothing():
    for name in ("import_image", "quantize_palette", "normalize_edge_runs", "draw_pixel_map",
                 "get_pixels", "render_preview", "apply_operations", "validate_loop"):
        assert name in toolbox.EVERYDAY
    assert len(toolbox.EVERYDAY) == 32 and _registered() >= toolbox.EVERYDAY


def test_the_loaded_definitions_and_the_prompt_stay_under_the_size_budget():
    loaded = [tool for tool in toolbox.definitions(search=True) if not tool.get("defer_loading")]
    size = len(json.dumps(loaded)) + len(agent.SYSTEM + agent._FIND_THE_REST)
    assert size < _SIZE_BUDGET, size


def test_the_system_prompt_is_byte_identical_on_every_request_of_a_run(desktop):
    session, claude = _session(
        desktop,
        _reply(_use("a", "paint", filename="hero.aseprite"), stop="tool_use"),
        _reply(_text("Drawn.")),
        _reply(_text("It holds up.")),
        _reply(_text("Hello again.")),
        review_passes=1,
    )
    session.run_turn("draw a hero", lambda _e: None)
    session.run_turn("thanks", lambda _e: None)

    assert len(claude.requests) == 4
    first = claude.requests[0]
    for request in claude.requests[1:]:
        assert request["system"] == first["system"]
        assert request["tools"] == first["tools"], "a review does not change the tool list"
        for key in ("thinking", "output_config", "model", "max_tokens"):
            assert request.get(key) == first.get(key), key


# --- the review pass -------------------------------------------------------------------


class _Drawn(_Tools):
    """Answers like the real tools for a sprite of `size`, and records every call."""

    def __init__(self, desktop, size=(16, 16)):
        super().__init__()
        self._desktop = desktop
        self._size = size

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "render_preview":
            image = {"media_type": "image/png", "data": "QUJD"}
            return Outcome(content=[{"type": "image", "source": {"type": "base64", **image}}],
                           text="", images=[image])
        if name == "get_pixels":
            return Outcome(content=[], text='{"legend": {".": "#00000000"}, "rows": ["...."]}')
        return Outcome(content=[{"type": "text", "text": f"{name} ok"}], text=f"{name} ok")


def _drawing(desktop, *frames, size=(16, 16)):
    """A turn that paints each of `frames` ((file, frame) pairs) and then stops."""
    from aseprite_mcp.core import asefile

    def header(path):
        return NS(width=size[0], height=size[1], frames=9)

    calls = [_use(f"t{n}", "paint", filename=f, frame=fr) for n, (f, fr) in enumerate(frames)]
    return [_reply(*calls, stop="tool_use"), _reply(_text("Drawn."))], header, asefile


def test_the_review_shows_up_to_three_distinct_frames_newest_first_with_maps(desktop, monkeypatch):
    replies, header, asefile = _drawing(desktop, ("a.aseprite", 1), ("a.aseprite", 2),
                                        ("a.aseprite", 1), ("b.aseprite", 1), ("c.aseprite", 4))
    monkeypatch.setattr(asefile, "read_header", header)
    tools = _Drawn(desktop)
    session, claude = _session(desktop, *replies, _reply(_text("It holds up.")), tools=tools,
                               review_passes=1)
    session.run_turn("Draw a red apple\nwith a leaf", lambda _e: None)

    previews = [args for name, args in tools.calls if name == "render_preview"]
    assert [(a["filename"], a["frame"]) for a in previews] == [
        ("c.aseprite", 4), ("b.aseprite", 1), ("a.aseprite", 1)]
    assert all(a["views"] == ["color", "value", "silhouette", "actual"] for a in previews)
    assert all(256 <= 16 * a["scale"] <= 512 for a in previews)
    maps = [args for name, args in tools.calls if name == "get_pixels"]
    assert len(maps) == 3 and all(a["format"] == "map" for a in maps)

    review = claude.requests[2]["messages"][-1]["content"]
    assert sum(1 for block in review if block["type"] == "image") == 3
    words = review[-1]["text"]
    assert 'The person asked for: "Draw a red apple with a leaf"' in words
    assert "name up to three faults" in words and "where it is" in words
    assert "Its pixel map:" in words
    assert "one sentence" in words


def test_a_large_frame_goes_without_its_map_at_a_smaller_scale(desktop, monkeypatch):
    replies, header, asefile = _drawing(desktop, ("big.aseprite", 1), size=(200, 120))
    monkeypatch.setattr(asefile, "read_header", header)
    tools = _Drawn(desktop)
    session, _ = _session(desktop, *replies, _reply(_text("Fine.")), tools=tools, review_passes=1)
    session.run_turn("draw", lambda _e: None)

    preview, = [args for name, args in tools.calls if name == "render_preview"]
    assert preview["scale"] == 2 and 256 <= 200 * 2 <= 512
    assert not [name for name, _ in tools.calls if name == "get_pixels"]


@pytest.mark.parametrize(("longest", "scale"), [(1, 32), (8, 32), (16, 16), (32, 8), (64, 4),
                                                (100, 3), (256, 1), (300, 1), (5000, 1)])
def test_the_review_scale_puts_a_panel_between_256_and_512_where_it_can(longest, scale):
    assert agent._review_scale(longest) == scale
    if 8 <= longest <= 256:
        assert 256 <= longest * scale < 512


def test_the_review_pass_is_its_own_undo_step(desktop):
    session, _ = _session(
        desktop,
        _reply(_use("a", "paint", filename="hero.aseprite"), stop="tool_use"),
        _reply(_text("Drawn.")),
        _reply(_use("b", "paint", filename="hero.aseprite"), stop="tool_use"),
        _reply(_text("Fixed the arm.")),
        review_passes=1,
    )
    session.run_turn("draw", lambda _e: None)

    assert session.checkpoints.next_undo()["label"] == "Claude: review pass"
    session.undo()
    assert session.checkpoints.next_undo()["label"] == "Claude: draw"


def test_the_review_stops_after_its_own_step_cap(desktop):
    looping = [_reply(_use(f"r{n}", "look", filename="hero.aseprite"), stop="tool_use")
               for n in range(agent.REVIEW_STEPS)]
    session, claude = _session(
        desktop,
        _reply(_use("a", "paint", filename="hero.aseprite"), stop="tool_use"),
        _reply(_text("Drawn.")),
        *looping,
        review_passes=1,
    )
    reason = session.run_turn("draw", lambda _e: None)

    assert reason == "max_steps" and len(claude.requests) == 2 + agent.REVIEW_STEPS
    assert agent.REVIEW_STEPS == 6 and agent.MAX_STEPS == 80


def test_each_pass_s_cost_is_kept_on_its_event_and_a_pass_without_room_is_skipped(desktop):
    session, claude = _session(
        desktop,
        _reply(_use("a", "paint", filename="hero.aseprite"), stop="tool_use"),
        _reply(_text("Drawn.")),
        _reply(_use("b", "paint", filename="hero.aseprite"), stop="tool_use"),
        _reply(_text("Fixed.")),
        _reply(_use("c", "paint", filename="hero.aseprite"), stop="tool_use"),
        _reply(_text("Drawn again.")),
        review_passes=1,
    )
    events = []
    session.run_turn("draw", events.append)
    cost = [e for e in events if e["type"] == "review_cost"]
    assert len(cost) == 1 and cost[0]["cost"] > 0
    review = next(e for e in session.events if e["type"] == "review")
    assert review["cost"] == cost[0]["cost"]
    assert session.last_review_cost == cost[0]["cost"], "the page shows it beside the switch"

    # Every scripted request costs the same, so the next turn's own two requests cost
    # what the pass did. After them, leave half that: the next pass is skipped, and said.
    session.spend_cap = session.usage.cost + cost[0]["cost"] * 1.5
    later = []
    session.run_turn("again", later.append)
    assert not [e for e in later if e["type"] == "review"]
    assert any("review pass was skipped" in e.get("text", "") for e in later)
    assert len(claude.requests) == 6


def test_the_default_is_one_review_pass():
    assert Session(lambda: None, tools=_Tools()).review_passes == 1
    assert Session(lambda: None, tools=_Tools()).last_review_cost is None


def test_a_turn_logs_tool_names_counts_and_searches_but_no_arguments(desktop, capsys):
    search = NS(type="server_tool_use", id="s1", name="tool_search_tool_bm25",
                input={"query": "palette swap"})
    session, _ = _session(
        desktop,
        _reply(search, _use("a", "paint", filename="secret_name.aseprite"),
               _use("b", "paint", filename="secret_name.aseprite"), stop="tool_use"),
        _reply(_text("Done.")),
        review_passes=0,
    )
    session.run_turn("draw", lambda _e: None)

    logged = capsys.readouterr().err
    line, = [entry for entry in logged.splitlines() if "tools this turn" in entry]
    assert "paint x2" in line and "'palette swap'" in line
    assert "secret_name" not in logged
