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
