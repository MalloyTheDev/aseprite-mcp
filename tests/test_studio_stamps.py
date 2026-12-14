"""Issue 303: a write worked out from what the page read is refused when the file has been
changed outside the studio since, and the studio's own writes never trip that check.

The server is the real one, over HTTP. The toolbox is a fake that really changes the file
(each write appends a byte), so the file's stamp moves exactly as it would with Aseprite.
"""

from __future__ import annotations

import json
import os

import pytest

from aseprite_mcp import config
from aseprite_mcp.studio import web
from aseprite_mcp.studio.toolbox import Outcome
from test_studio import _http, _reply, _serve, _session, _text, _use

pytestmark = pytest.mark.pure

NAME = "stamped.aseprite"


class _Writer:
    """`look` reads; every other tool appends one byte to the file it names, except one
    named in `failing`, which writes nothing and fails. `add_tile` answers with index 1."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.failing: set[str] = set()

    def definitions(self, *, search=False):
        schema = {"type": "object", "properties": {"filename": {"type": "string"}}}
        return [{"name": name, "description": "", "input_schema": schema} for name in ("look", "paint")]

    def read_only_names(self):
        return frozenset({"look"})

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name in self.failing:
            return Outcome(content=[{"type": "text", "text": f"{name} refused"}], is_error=True,
                           text=f"{name} refused")
        if name == "add_tile":
            with (config.workspace() / arguments["filename"]).open("ab") as handle:
                handle.write(b"t")
            return Outcome(content=[{"type": "text", "text": '{"index": 1}'}], text='{"index": 1}')
        if name != "look":
            with (config.workspace() / arguments["filename"]).open("ab") as handle:
                handle.write(b"w")
        return Outcome(content=[{"type": "text", "text": f"{name} ok"}], text=f"{name} ok")


@pytest.fixture
def served(tmp_path):
    target = config.workspace() / NAME
    target.write_bytes(b"start")
    session, _ = _session(
        tmp_path,
        _reply(_text("Painting."), _use("a", "paint", filename=NAME), stop="tool_use"),
        _reply(_text("Done.")),
        tools=_Writer(),
    )
    server = _serve(session)
    yield session, server, target
    server.shutdown()
    server.server_close()
    target.unlink(missing_ok=True)


def _stamp(server, name=NAME):
    status, body, _ = _http(server, "/api/stamp?file=" + name)
    assert status == 200, body
    return json.loads(body)["stamp"]


def _stroke(server, expect=None, x=0):
    body = {"file": NAME, "frame": 1, "pixels": [{"x": x, "y": 0, "color": "#ff0000"}]}
    if expect is not None:
        body["expect"] = expect
    status, reply, _ = _http(server, "/api/edit", body=body)
    return status, json.loads(reply)


def test_the_stamp_is_the_files_modification_time_and_size(served):
    _, server, target = served
    info = target.stat()
    assert _stamp(server) == f"{info.st_mtime_ns}-{info.st_size}"


def test_a_write_from_before_an_outside_change_is_refused_and_writes_nothing(served):
    """The issue's case: Aseprite (here, a plain write) saved the file behind the studio."""
    session, server, target = served
    old = _stamp(server)
    target.write_bytes(b"saved from Aseprite")
    before = target.read_bytes()

    status, reply = _stroke(server, expect=old)

    assert status == 409 and reply["stale"] is True
    assert reply["error"] == web.STALE
    assert reply["stamp"] == _stamp(server), "the page is told what the file is now"
    assert target.read_bytes() == before, "not a byte changed"
    assert session._tools.calls == [] and not session.checkpoints.can_undo()

    status, reply = _stroke(server, expect=_stamp(server))
    assert status == 200 and target.read_bytes() == before + b"w"


def test_a_chain_of_the_pages_own_writes_each_passes_with_the_stamp_the_last_one_gave(served):
    _, server, target = served
    stamp = _stamp(server)
    for x in range(3):
        status, reply = _stroke(server, expect=stamp, x=x)
        assert status == 200, reply
        assert reply["stamp"] != stamp
        stamp = reply["stamp"]
    assert target.read_bytes() == b"startwww"
    assert stamp == _stamp(server)


def test_a_write_without_expect_is_not_compared(served):
    """Other clients, and a page holding no stamp, keep today's behaviour."""
    _, server, target = served
    target.write_bytes(b"changed by someone else")
    status, _ = _stroke(server)
    assert status == 200


def test_after_a_turn_of_claudes_the_next_stroke_with_the_fresh_stamp_passes(served):
    _, server, target = served
    old = _stamp(server)
    status, _, _ = _http(server, "/api/chat", body={"text": "paint it"})
    assert status == 200 and target.read_bytes() == b"startw", "the turn wrote"

    assert _stroke(server, expect=old)[0] == 409, "the stamp from before the turn is out of date"
    status, _ = _stroke(server, expect=_stamp(server))
    assert status == 200


def test_undo_answers_with_the_stamps_of_what_it_put_back_and_the_next_stroke_passes(served):
    _, server, target = served
    status, reply = _stroke(server, expect=_stamp(server))
    assert status == 200

    status, body, _ = _http(server, "/api/undo", body={})
    moved = json.loads(body)
    assert status == 200 and target.read_bytes() == b"start"
    assert moved["stamps"] == {NAME: _stamp(server)}
    assert moved["stamps"][NAME] != reply["stamp"]

    status, _ = _stroke(server, expect=moved["stamps"][NAME])
    assert status == 200


def test_an_exports_answer_carries_the_sprites_stamp_not_the_exported_files(served):
    _, server, _ = served
    status, body, _ = _http(server, "/api/export", body={"file": NAME, "kind": "png", "frame": 1})
    answer = json.loads(body)
    assert status == 200 and answer["file"] != NAME, "it names the file it wrote"
    assert answer["stamp"] == _stamp(server)


# One action of each kind the page makes by hand, with what the route needs.
_MANUAL = {
    "layer": ("/api/layer", {"action": "add", "name": "New"}),
    "frame": ("/api/frame", {"action": "add"}),
    "palette": ("/api/palette", {"action": "add", "color": "#123456"}),
    "tag": ("/api/tag", {"action": "add", "name": "walk", "from": 1, "to": 1}),
}


@pytest.mark.parametrize("kind", list(_MANUAL))
def test_a_stroke_right_after_a_manual_action_with_its_answers_stamp_is_accepted(served, kind, monkeypatch):
    """The answer's stamp is the file as the action left it, so the next stroke passes."""
    monkeypatch.setattr(web, "_tag_names", lambda _filename: [])
    _, server, target = served
    path, body = _MANUAL[kind]
    status, reply, _ = _http(server, path, body={"file": NAME, **body})
    answer = json.loads(reply)
    assert status == 200, answer
    assert answer["stamp"] == _stamp(server) and target.read_bytes() == b"startw"
    assert _stroke(server, expect=answer["stamp"])[0] == 200


def test_a_new_tile_answers_with_the_stamp_both_its_calls_left(served):
    _, server, target = served
    status, reply, _ = _http(server, "/api/tile/new", body={
        "file": NAME, "frame": 1, "layer": "Tiles", "rows": [["#ff0000"]], "expect": _stamp(server)})
    answer = json.loads(reply)
    assert status == 200, answer
    assert target.read_bytes() == b"starttw", "added, then painted"
    assert answer["stamp"] == _stamp(server)


def test_a_new_tile_whose_pixels_failed_still_answers_with_the_stamp_the_add_left(served):
    """Low (1): the tile was added and its pixels refused, so the file changed: the error
    answer says what it is now, and the page forgets the stamp it held."""
    session, server, target = served
    session._tools.failing = {"paint_tile_pixels"}
    old = _stamp(server)
    status, reply, _ = _http(server, "/api/tile/new", body={
        "file": NAME, "frame": 1, "layer": "Tiles", "rows": [["#ff0000"]], "expect": old})
    answer = json.loads(reply)
    assert status == 400 and "paint_tile_pixels refused" in answer["error"]
    assert target.read_bytes() == b"startt"
    assert answer["stamp"] == _stamp(server) != old


def _no_step_begun(session, monkeypatch):
    begun = []
    real = session.checkpoints.begin_turn
    monkeypatch.setattr(session.checkpoints, "begin_turn", lambda *a, **k: (begun.append(1), real(*a, **k)))
    return begun


@pytest.mark.parametrize("path, body", [
    ("/api/tile/new", {"layer": "Tiles", "rows": [["#ff0000"]]}),
    ("/api/tiles", {"layer": "Tiles", "cells": [{"column": 0, "row": 0, "index": 1}]}),
], ids=["new tile", "placed tiles"])
def test_the_tile_routes_refuse_a_stale_expect_before_any_undo_step_begins(served, monkeypatch, path, body):
    session, server, target = served
    old = _stamp(server)
    target.write_bytes(b"saved from Aseprite")
    begun = _no_step_begun(session, monkeypatch)

    status, reply, _ = _http(server, path, body={"file": NAME, "frame": 1, "expect": old, **body})

    assert status == 409 and json.loads(reply)["stale"] is True
    assert target.read_bytes() == b"saved from Aseprite" and session._tools.calls == []
    assert begun == [], "refused before the undo step began"
    assert not session.checkpoints.can_undo()


def test_the_sprite_and_a_layer_read_carry_the_files_stamp(served, monkeypatch):
    monkeypatch.setattr(web, "_sprite", lambda _filename: {"width": 1, "height": 1})
    monkeypatch.setattr(web, "_layer_pixels", lambda _query: {"rows": [["#00000000"]]})
    _, server, _ = served
    status, body, _ = _http(server, "/api/sprite?file=" + NAME)
    assert status == 200 and json.loads(body)["stamp"] == _stamp(server)
    status, body, _ = _http(server, f"/api/pixels?file={NAME}&layer=L&x=0&y=0&w=1&h=1")
    assert status == 200 and json.loads(body)["stamp"] == _stamp(server)


def test_a_file_dated_before_1970_has_a_stamp_its_own_check_accepts(served):
    """Low (2): the modification time is negative there, and the server's own stamp has
    to pass its own `expect` check."""
    _, server, target = served
    assert web._STAMP.fullmatch("-5000000000-12")
    try:
        os.utime(target, ns=(-5_000_000_000, -5_000_000_000))
    except (OSError, ValueError, OverflowError):
        pytest.skip("this file system will not date a file before 1970")
    if target.stat().st_mtime_ns >= 0:
        pytest.skip("this file system kept a date after 1970")
    stamp = _stamp(server)
    assert stamp.startswith("-")
    status, reply = _stroke(server, expect=stamp)
    assert status == 200, reply


def test_any_route_that_writes_refuses_a_stale_expect(served):
    _, server, target = served
    old = _stamp(server)
    target.write_bytes(b"changed")
    status, body, _ = _http(server, "/api/frame", body={"file": NAME, "action": "add", "expect": old})
    assert status == 409 and json.loads(body)["stale"] is True
    assert target.read_bytes() == b"changed"


@pytest.mark.parametrize("expect", [12, "", "abc", "1-2-3", "1" * 30 + "-1"])
def test_a_malformed_expect_is_refused_plainly(served, expect):
    _, server, _ = served
    status, body, _ = _http(server, "/api/edit", body={
        "file": NAME, "frame": 1, "pixels": [{"x": 0, "y": 0, "color": "#ff0000"}], "expect": expect})
    assert status == 400 and "expect is the stamp" in json.loads(body)["error"]


@pytest.mark.parametrize("name", ["missing.aseprite", "../outside13.aseprite", "OUTSIDE",
                                  ".studio/conversation.json", ""])
def test_the_stamp_route_answers_only_for_files_in_the_workspace(served, name, monkeypatch):
    """With the default rules (the test suite allows absolute paths, so that is undone
    here), and with the file outside really there, so the refusal is the rule's."""
    monkeypatch.delenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", raising=False)
    _, server, _ = served
    outside = config.workspace().resolve().parent / "outside13.aseprite"
    outside.write_bytes(b"not the workspace's")
    try:
        (config.workspace() / ".studio").mkdir(exist_ok=True)
        (config.workspace() / ".studio" / "conversation.json").write_text("{}", encoding="utf-8")
        wanted = outside.as_posix() if name == "OUTSIDE" else name
        status, body, _ = _http(server, "/api/stamp?file=" + wanted)
        assert status == 400 and json.loads(body)["error"]
    finally:
        outside.unlink()


def test_with_absolute_paths_allowed_the_same_file_has_a_stamp(served, monkeypatch):
    """The other side of the test above: the file is readable, so only the rule refused it."""
    monkeypatch.setenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", "1")
    _, server, _ = served
    outside = config.workspace().resolve().parent / "outside13.aseprite"
    outside.write_bytes(b"not the workspace's")
    try:
        status, body, _ = _http(server, "/api/stamp?file=" + outside.as_posix())
        assert status == 200 and json.loads(body)["stamp"]
    finally:
        outside.unlink()


# ---- issue 305: the layer the page names reaches the tool as it was sent -----------------


def test_an_empty_layer_name_reaches_the_tool_through_edit_and_pixels(served, monkeypatch):
    """A layer may have an empty name. The studio used to read `layer=""` as no layer and
    draw on the top one, which is another layer; absent is still the top layer."""
    from aseprite_mcp.tools import inspect as inspect_tools

    session, server, _ = served
    asked = []

    def get_pixels(filename, x, y, w, h, frame=1, layer=None):
        asked.append(layer)
        return {"pixels": [["#00000000"] * w for _ in range(h)]}

    monkeypatch.setattr(inspect_tools, "get_pixels", get_pixels)
    for query in ("&layer=", "", "&layer=%232", "&layer=%233%2F1"):
        status, body, _ = _http(server, f"/api/pixels?file={NAME}{query}&x=0&y=0&w=1&h=1")
        assert status == 200, body
    assert asked == ["", None, "#2", "#3/1"]

    tools = session._tools
    for layer in ("", "#2", None):
        body = {"file": NAME, "frame": 1, "pixels": [{"x": 0, "y": 0, "color": "#ff0000"}],
                "expect": _stamp(server)}
        if layer is not None:
            body["layer"] = layer
        status, reply = _http(server, "/api/edit", body=body)[:2]
        assert status == 200, reply
    drawn = [arguments for name, arguments in tools.calls if name == "draw_pixels"]
    assert [a.get("layer", "absent") for a in drawn] == ["", "#2", "absent"]


def test_a_layer_on_more_than_one_line_is_refused():
    for bad in ("a\nb", "a\rb", "x" * 261, 3, ["#1"]):
        with pytest.raises(web.Refused, match="layer"):
            web._edit_call({"file": NAME, "frame": 1, "layer": bad,
                            "pixels": [{"x": 0, "y": 0, "color": "#ff0000"}]})


def test_the_notes_name_the_layer_by_its_name_and_its_address():
    view = {"file": NAME, "layer": "#2", "layer_name": "body"}
    assert web._on_screen(view) == f"the file {NAME}, the layer 'body' ('#2')."
    assert web._on_screen({"file": NAME, "layer": "#2"}) == f"the file {NAME}, the layer named '#2'."
    # A display name the page cannot vouch for (too long, on two lines) is left out.
    for name in ("x" * 101, "a\nb", 7):
        assert web._on_screen(dict(view, layer_name=name)) == f"the file {NAME}, the layer named '#2'."
    tool, arguments, note = web._layer_call({"file": NAME, "action": "remove", "layer": "#2",
                                             "layer_name": "body"})
    assert (tool, arguments) == ("remove_layer", {"filename": NAME, "layer": "#2"})
    assert note == f"I deleted the layer 'body' ('#2') from {NAME}."
    tool, arguments, note = web._layer_call({"file": NAME, "action": "rename", "layer": "",
                                             "name": "ink"})
    assert arguments == {"filename": NAME, "layer": "", "new_name": "ink"}
    assert note == f"I renamed the layer named '' to ink in {NAME}."
    with pytest.raises(web.Refused, match="layer is missing"):
        web._layer_call({"file": NAME, "action": "remove"})
    # A layer a tool would be sent is one a note can name: the two bounds agree (L2).
    long = "#1" + "/1" * 120
    tool, arguments, note = web._layer_call({"file": NAME, "action": "remove", "layer": long})
    assert arguments["layer"] == long and note == f"I deleted the layer named {long!r} from {NAME}."
    with pytest.raises(web.Refused, match="layer has to be"):
        web._layer_call({"file": NAME, "action": "remove", "layer": long + "/1" * 10})


def test_tile_calls_take_the_layer_as_every_other_call_does():
    """An empty name is a layer like any other; a missing or two-line one is refused."""
    cells = [{"column": 0, "row": 0, "index": 1}]
    for call in (web._tiles_call, web._new_tile_steps):
        with pytest.raises(web.Refused, match="layer is missing"):
            call({"file": NAME, "cells": cells})
        with pytest.raises(web.Refused, match="layer has to be"):
            call({"file": NAME, "layer": "a\nb", "cells": cells})


# ---- round 18: every route that changes the file checks the stamp (issue 328) -----------

_MANUAL_ROUTES = [
    ("/api/layer", {"action": "remove", "layer": "#1", "layer_name": "body"}),
    ("/api/layer", {"action": "rename", "layer": "#1", "name": "ink"}),
    ("/api/layer", {"action": "move", "layer": "#1", "value": 2}),
    ("/api/layer", {"action": "visible", "layer": "#1", "value": False}),
    ("/api/layer", {"action": "duplicate", "layer": "#2"}),
    ("/api/layer", {"action": "clear", "layer": "#1", "frame": 1}),
    ("/api/layer", {"action": "add", "name": "new"}),
    ("/api/frame", {"action": "add", "frame": 1}),
    ("/api/frame", {"action": "remove", "frame": 1}),
    ("/api/tag", {"action": "remove", "tag": "walk"}),
    ("/api/colour", {"action": "replace", "from": "#ff0000", "to": "#00ff00", "frame": 1}),
    ("/api/palette", {"action": "add", "color": "#ff0000"}),
    ("/api/transform", {"action": "flip", "direction": "horizontal"}),
]


@pytest.mark.parametrize("path, body", _MANUAL_ROUTES,
                         ids=[f"{p} {b['action']}" for p, b in _MANUAL_ROUTES])
def test_a_manual_change_from_before_an_outside_change_is_refused_and_changes_nothing(
        served, path, body):
    session, server, target = served
    old = _stamp(server)
    target.write_bytes(b"saved from Aseprite")
    before = target.read_bytes()
    status, reply, _ = _http(server, path, body=dict(body, file=NAME, expect=old))
    reply = json.loads(reply)
    assert status == 409 and reply["stale"] is True, reply
    assert target.read_bytes() == before and session._tools.calls == []
    assert not session.checkpoints.can_undo()
