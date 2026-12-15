"""A refusal must reach the MCP client with its message, not as a masked crash.

A refusal from this server names the way out in its message. The 2.x SDK forwards the
message of its own ToolError into the is_error result and treats every other exception
as a crash, masking it to `Error executing tool <name>` while the text goes to the
server log (mcp.server.mcpserver.exceptions). Measured on the live server before the
fix: a ragged draw_pixel_map grid cost two blind retries, because the row count that
named the defect never arrived.

`StrictMCPServer.call_tool` therefore translates AsepriteMCPError, and the ValueError
with which `core` refuses a value, into ToolError with the message intact and the
original chained as __cause__, and leaves anything else masked exactly as the SDK
intends for a crash. These tests run at that boundary on the real registered server,
the same place test_strict_args.py runs. The step after it, a raised ToolError's text
landing verbatim in the is_error result, is the SDK's own documented contract, not ours
to re-test.
"""

from __future__ import annotations

import asyncio

import pytest
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

import aseprite_mcp.server  # noqa: F401  -- importing registers the real tools
from aseprite_mcp.app import StrictMCPServer, mcp
from aseprite_mcp.core.errors import ValidationFailed


def call(name, arguments, server=mcp):
    return asyncio.run(server.call_tool(name, arguments))


def test_a_tools_own_refusal_arrives_with_its_text():
    """export_motion_trail refuses a tag and a frame list together before any launch."""
    with pytest.raises(ToolError) as excinfo:
        call("export_motion_trail",
             {"filename": "refusals/x.aseprite", "output": "refusals/x.png",
              "tag": "walk", "frames": [1, 2]})
    message = str(excinfo.value)
    assert "ValidationFailed" in message and "not both" in message
    assert "Error executing tool" not in message


def test_the_typed_refusal_rides_along_as_the_cause():
    with pytest.raises(ToolError) as excinfo:
        call("export_motion_trail",
             {"filename": "refusals/x.aseprite", "output": "refusals/x.png",
              "tag": "walk", "frames": [1, 2]})
    assert isinstance(excinfo.value.__cause__, ValidationFailed)


def test_an_unknown_argument_is_anticipated_not_a_crash():
    with pytest.raises(ToolError) as excinfo:
        call("create_sprite",
             {"filename": "refusals/x.aseprite", "width": 16, "height": 16,
              "colour_mode": "indexed"})
    message = str(excinfo.value)
    assert "UnknownArgumentError" in message
    assert "colour_mode" in message and "color_mode" in message


def test_a_crash_stays_masked():
    """Only anticipated refusals are unmasked; an arbitrary bug keeps the SDK's cover."""
    server = StrictMCPServer("crashes")

    @server.tool()
    def implodes() -> dict:
        raise RuntimeError("the private detail")

    with pytest.raises(UnexpectedToolError) as excinfo:
        call("implodes", {}, server=server)
    assert "private detail" not in str(excinfo.value)


def test_a_refusal_buried_under_a_crash_is_still_surfaced():
    """Tool code that re-raises around a refusal keeps the refusal's text reachable."""
    server = StrictMCPServer("wrapped")

    @server.tool()
    def wraps_its_refusal() -> dict:
        try:
            raise ValidationFailed("scale is 0; minimum is 1")
        except ValidationFailed as exc:
            raise RuntimeError("while finishing up") from exc

    with pytest.raises(ToolError) as excinfo:
        call("wraps_its_refusal", {}, server=server)
    assert "minimum is 1" in str(excinfo.value)


def test_a_colour_that_does_not_parse_arrives_with_the_accepted_forms(monkeypatch):
    """`core` refuses a bad value with ValueError by design. It is a refusal, not a crash,
    and a mistyped colour is the commonest mistake a caller makes."""
    from aseprite_mcp.tools import drawing

    def refuse(*_args, **_kwargs):
        raise AssertionError("Aseprite was launched for a colour that cannot parse")
    monkeypatch.setattr(drawing, "run_lua", refuse)

    with pytest.raises(ToolError) as excinfo:
        call("draw_rectangle", {"filename": "refusals/x.aseprite", "x": 0, "y": 0,
                                "width": 2, "height": 2, "color": "nope"})
    message = str(excinfo.value)
    assert "ValueError" in message and "'nope'" in message and "#RRGGBB" in message


# ---- #261: each refusal of generate_ramp and shade_region_by_light says what was wrong ----
_RAMP4 = ["#202020", "#606060", "#a0a0a0", "#e0e0e0"]


def _no_launch(monkeypatch):
    """Every case below is refused, or accepted, before Aseprite would be launched."""
    from aseprite_mcp.tools import palette, shading

    launched = []

    def launch(*_args, **_kwargs):
        launched.append(True)
        return {}
    monkeypatch.setattr(palette, "run_lua", launch)
    monkeypatch.setattr(shading, "run_ramp_lua", launch)
    return launched


@pytest.mark.parametrize("tool, arguments, said", [
    ("generate_ramp", {"sat_curve": "ease_out"}, ["'ease_out'", '"linear"', '"peak"']),
    ("generate_ramp", {"easing": "ease"}, ["'ease'", '"linear"', '"perceptual"']),
    ("ramp_between", {"easing": "smooth"}, ["'smooth'", '"linear"', '"perceptual"']),
    ("generate_ramp", {"apply": "merge", "filename": "r/a.aseprite"},
     ["'merge'", '"none"', '"append"', '"replace"']),
    ("generate_ramp", {"base_color": "#12"}, ["'#12'", "#RRGGBB", "#RGB"]),
    ("generate_ramp", {"shadow_hue": "1,2"}, ["'1,2'", "'r,g,b'"]),
    ("generate_ramp", {"light_hue": "1,x,3"}, ["'1,x,3'", "0 to 255"]),
    ("shade_region_by_light", {"ramp": _RAMP4[:2]}, ["2 colour", "at least 3"]),
    ("shade_region_by_light", {"ambient": 1.5}, ["ambient is 1.5", "between 0 and 1"]),
    ("shade_region_by_light", {"rim": -1}, ["rim is -1", "between 0 and 1"]),
    ("shade_region_by_light", {"light_z": 2}, ["light_z is 2", "between 0 and 1"]),
    ("shade_region_by_light", {"bulge": 0}, ["bulge is 0", "greater than 0"]),
    ("shade_region_by_light", {"tolerance": -1.5}, ["tolerance is -1.5", "0 or more"]),
])
def test_each_ramp_and_shading_refusal_names_the_value_and_what_is_accepted(
        monkeypatch, tool, arguments, said):
    launched = _no_launch(monkeypatch)
    base = {"generate_ramp": {"base_color": "#4a4a5e"},
            "ramp_between": {"shadow_color": "#101020", "light_color": "#f0e0c0"},
            }.get(tool, {"filename": "r/x.aseprite", "ramp": _RAMP4})
    with pytest.raises(ToolError) as excinfo:
        call(tool, {**base, **arguments})
    message = str(excinfo.value)
    assert all(part in message for part in said), message
    assert not launched


def test_the_generate_ramp_call_from_261_without_the_bad_curve_succeeds(monkeypatch):
    _no_launch(monkeypatch)
    call_args = {"base_color": "#4a4a5e", "steps": 6, "shadow_hue": "#2a1f3a",
                 "light_hue": "#9aa0a8", "light_range": 0.72}
    for curve in ("linear", "peak"):
        assert "colors" in str(call("generate_ramp", {**call_args, "sat_curve": curve}))


@pytest.mark.parametrize("tolerance", [24.0, 24, 0.5, "24.0", "24"])
def test_shade_region_by_light_takes_a_float_tolerance_and_a_numeric_string(monkeypatch, tolerance):
    """The server accepts both; a client that answers 'expected number, received string'
    refused the call itself, against the published schema, which says "number"."""
    from aseprite_mcp.app import mcp as server

    launched = _no_launch(monkeypatch)
    try:
        call("shade_region_by_light", {"filename": "r/x.aseprite", "ramp": _RAMP4,
                                       "base_color": "#606060", "tolerance": tolerance})
    except ToolError as exc:          # the stub answers nothing a real launch would
        assert "tolerance" not in str(exc), str(exc)
    assert launched, "the call got past argument checking to the launch"
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    schema = tools["shade_region_by_light"].input_schema["properties"]["tolerance"]
    assert schema.get("type") == "number"


_HUGE = "q" * 200_000


@pytest.mark.parametrize("tool, arguments, accepted", [
    ("generate_ramp", {"base_color": "#4a4a5e", "sat_curve": _HUGE}, '"peak"'),
    ("generate_ramp", {"base_color": "#4a4a5e", "easing": _HUGE}, '"perceptual"'),
    ("generate_ramp", {"base_color": "#4a4a5e", "apply": _HUGE, "filename": "r/a.aseprite"},
     '"replace"'),
    ("ramp_between", {"shadow_color": "#101020", "light_color": "#f0e0c0", "easing": _HUGE},
     '"perceptual"'),
    ("generate_ramp", {"base_color": "#" + _HUGE}, "#RRGGBB"),
    ("generate_ramp", {"base_color": _HUGE}, "#RRGGBB"),
    ("generate_ramp", {"base_color": "1,2," + _HUGE}, "'r,g,b'"),
])
def test_a_huge_value_is_not_echoed_whole_into_the_refusal(monkeypatch, tool, arguments,
                                                           accepted):
    _no_launch(monkeypatch)
    with pytest.raises(ToolError) as excinfo:
        call(tool, arguments)
    message = str(excinfo.value)
    assert len(message) < 600, len(message)
    assert "characters in all" in message and accepted in message, message[:400]
