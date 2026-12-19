"""Pattern exports, and the rule that no filename holding a brace ever reaches Aseprite.

Aseprite fills `{layer}`, `{group}`, `{tag}` and any word starting with "frame" into any
filename it saves to. A difference between a model of that expansion and the real one
can escape the workspace (a layer called "../../escaped"; a sprite with no tags and
"..{tag}/"; a group's own name in {group}; a frame folder that is a junction). So the
server expands patterns itself (`core.exportplan`), checks every literal path like a
single output, writes exactly those from one script, and confirms nothing else appeared.
`lua_path` refuses a brace outright, and `run_cli` refuses one anywhere but in a layer or
tag name given to a name flag.

The pure tests pin the rule and the pipeline with the sprite reader and the writer
replaced; the editor tests drive real Aseprite through each tool and each of those
escapes, with planted files outside the workspace and in the studio's folder.
"""

from __future__ import annotations

import os
import random
import re
import tempfile
from pathlib import Path

import pytest

from aseprite_mcp.core import config, exportplan
from aseprite_mcp.core.errors import (
    AsepriteCLIError,
    AsepriteMCPError,
    ExportError,
    LuaToolError,
    ValidationFailed,
    WorkspaceError,
)
from aseprite_mcp.core.exportplan import Layer, Sprite, plan, unsafe_name
from aseprite_mcp.core.paths import ensure_output_path
from aseprite_mcp.core.paths import scratch_folder as _real_scratch_folder


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """A sandboxed workspace inside tmp_path, so tmp_path itself is outside it, with
    absolute paths refused and the studio's folder reserved. The temporary folder the
    exports stage in is `tmp_path/temp`, so a test can see that nothing is left there."""
    from aseprite_mcp.core import paths

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (tmp_path / "temp").mkdir()
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(workspace))
    monkeypatch.delenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", raising=False)
    monkeypatch.setattr(paths, "scratch_folder", lambda *_a: str(tmp_path / "temp"))
    config.reserve_folder(".studio")
    return workspace


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _staging_gone(ws: Path) -> bool:
    """No staging folder is left in the temporary folder, and none was ever made in the
    workspace."""
    return not os.listdir(ws.parent / "temp") and not any(
        e.name.startswith("asemcp") or e.name.startswith(".asemcp") for e in os.scandir(ws))


def _folder_link(link: Path, target: Path) -> None:
    """A link to a folder that needs no privilege: a junction on Windows, a symlink
    elsewhere. Skips the test when neither can be made."""
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("cannot make a folder link here")


def _file_link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("cannot make a file symlink here (Windows without the privilege)")


# ---------------------------------------------------------------- the rule, no editor
def _names(items) -> list[str]:
    return [item.path for item in items]


def _sprite(layers=(("a", -1, True),), tags=(), frames=1) -> Sprite:
    return Sprite(layers=[Layer(*row) for row in layers], tags=list(tags),
                  durations=[100 + 10 * i for i in range(frames)])


@pytest.mark.pure
@pytest.mark.parametrize("name, refused", [
    ("Layer 1", False), ("body.front", False), ("a.b.c", False), ("", False),
    ("Loading...", False), ("a..b", False), (".hidden", False),
    ("../../escaped", True), (".STUDIO/undo/planted", True), ("a\\b", True),
    ("..", True), (".", True), ("{tag}", True), ("x}", True), ("nul\x00", True),
])
def test_a_name_that_would_make_or_leave_a_folder_is_refused(name, refused):
    assert (unsafe_name(name) is not None) is refused


@pytest.mark.pure
@pytest.mark.parametrize("pattern, expected", [
    ("f{frame}.png", ["f0.png", "f1.png", "f2.png"]),
    ("f{frame1}.png", ["f1.png", "f2.png", "f3.png"]),
    ("f{frame001}.png", ["f001.png", "f002.png", "f003.png"]),
    ("f{frame00}.png", ["f00.png", "f01.png", "f02.png"]),
    ("d{duration}_{frame}.png", ["d100_0.png", "d110_1.png", "d120_2.png"]),
    ("{title}.{extension}/{name}_{frame}.png",
     ["s.aseprite/s.aseprite_0.png", "s.aseprite/s.aseprite_1.png", "s.aseprite/s.aseprite_2.png"]),
])
def test_frame_numbers_follow_the_documented_rule(pattern, expected):
    assert _names(plan(pattern, _sprite(frames=3), source_name="s.aseprite")) == expected


@pytest.mark.pure
def test_with_no_frame_placeholder_each_item_is_numbered_from_one():
    layers = [("body", -1, True), ("arm", -1, True)]
    assert _names(plan("{layer}.png", _sprite(layers, frames=2), source_name="s.aseprite",
                       split_layers=True)) == ["body1.png", "body2.png", "arm1.png", "arm2.png"]
    assert _names(plan("{layer}.png", _sprite(layers, frames=1), source_name="s.aseprite",
                       split_layers=True)) == ["body.png", "arm.png"]


@pytest.mark.pure
def test_a_tag_split_numbers_frames_within_the_tag_and_skips_untagged_frames():
    sprite = _sprite(tags=[("walk", 2, 3), ("run", 3, 4)], frames=5)
    assert _names(plan("{tag}_{frame}_{tagframe1}_{innertag}_{outertag}.png", sprite,
                       source_name="s.aseprite")) == [
        "walk_0_1_walk_walk.png", "walk_1_2_walk_walk.png",
        "run_0_1_run_run.png", "run_1_2_run_run.png"]
    items = plan("{tag}/{frame}.png", sprite, source_name="s.aseprite")
    assert sorted({i.frame for i in items}) == [2, 3, 4], "frames 1 and 5 are in no tag"


@pytest.mark.pure
def test_a_tag_split_on_a_sprite_with_no_tags_is_refused():
    """Aseprite exported every frame with an empty {tag}: "..{tag}/f{frame}.png" climbed
    out of the workspace."""
    for kwargs in ({"split_tags": True}, {}):
        with pytest.raises(WorkspaceError, match="no tags"):
            plan("..{tag}/f{frame}.png", _sprite(frames=2), source_name="s.aseprite", **kwargs)


@pytest.mark.pure
def test_group_is_the_group_a_layer_is_in_never_its_own_name():
    """Aseprite fills {group} for a group layer with the group's own name; with a nested
    group of an empty name, "..{group}{layer}/" wrote above the workspace."""
    layers = [("G", -1, True), ("A", 0, True), ("inner", 0, True), ("B", 2, True)]
    items = plan("{group}_{layer}.png", _sprite(layers), source_name="s.aseprite",
                 split_layers=True)
    assert _names(items) == ["_G.png", "G_A.png", "G_inner.png", "inner_B.png"]


@pytest.mark.pure
def test_hidden_layers_are_left_out_unless_asked_for():
    layers = [("shown", -1, True), ("hidden", -1, False), ("HG", -1, False), ("inside", 2, True)]
    sprite = _sprite(layers)
    assert _names(plan("{layer}.png", sprite, source_name="s", split_layers=True)) == ["shown.png"]
    assert _names(plan("{layer}.png", sprite, source_name="s", split_layers=True,
                       include_hidden=True)) == ["shown.png", "hidden.png", "HG.png", "inside.png"]


@pytest.mark.pure
@pytest.mark.parametrize("pattern", [
    "x{frame+1}.png", "x{frame-1}.png", "x{frame +1}.png", "x{frame+}.png", "x{framex}.png",
    "x{frame+01}.png", "x{frame001+1}.png", "x{tagframe+1}.png", "x{bogus}_{frame}.png",
    "x{LAYER}_{frame}.png", "x{slice}_{frame}.png", "x{path}_{frame}.png",
    "x{fullname}_{frame}.png", "x{frame}{.png", "x{frame}}.png", "x}{frame}.png", "x{{frame}}.png",
])
def test_a_pattern_takes_only_the_exact_placeholders(pattern):
    with pytest.raises(WorkspaceError, match=r"may not use|does not open or close"):
        plan(pattern, _sprite(), source_name="s.aseprite")


@pytest.mark.pure
def test_tagframe_splits_by_tag_like_tag_does():
    with pytest.raises(WorkspaceError, match="no tags"):
        plan("x{tagframe}.png", _sprite(frames=2), source_name="s")
    assert _names(plan("x{tagframe}.png", _sprite(tags=[("t", 2, 3)], frames=3),
                       source_name="s")) == ["x0.png", "x1.png"]


@pytest.mark.pure
def test_more_files_than_the_cap_is_refused_before_anything_is_written():
    layers = [(f"l{i}", -1, True) for i in range(101)]
    sprite = _sprite(layers, frames=100)
    with pytest.raises(WorkspaceError, match=f"10100 files.*{exportplan.MAX_EXPORT_FILES}"):
        plan("{layer}_{frame}.png", sprite, source_name="s", split_layers=True)
    assert len(plan("{layer}_{frame}.png", _sprite(layers[:100], frames=100), source_name="s",
                    split_layers=True)) == exportplan.MAX_EXPORT_FILES


@pytest.mark.pure
@pytest.mark.parametrize("layers, pattern, where", [
    ([("G", -1, True), ("../x", 0, True)], "{group}_{layer}.png", "layer '../x'"),
    ([("a/b", -1, True), ("A", 0, True)], "{group}_{frame}.png", "group 'a/b'"),
])
def test_names_inside_groups_are_checked(layers, pattern, where):
    with pytest.raises(WorkspaceError, match=re.escape(where)):
        plan(pattern, _sprite(layers), source_name="s", split_layers=True)


@pytest.mark.pure
def test_tag_names_are_checked_whatever_the_tool():
    sprite = _sprite(tags=[(".studio/undo/t", 1, 1)])
    for kwargs in ({"split_tags": True}, {}):
        with pytest.raises(WorkspaceError, match=r"tag '.studio/undo/t'"):
            plan("{tag}_{frame}.png", sprite, source_name="s", **kwargs)


# ---------------------------------------------------------------- the pipeline, no editor
@pytest.fixture
def piped(ws, monkeypatch):
    """`_export_pattern` with the sprite reader replaced and a writer that writes exactly
    the listed paths, so the checks around Aseprite are pinned in the pure tier."""
    import struct

    from aseprite_mcp.tools import export
    (ws / "s.aseprite").write_bytes(struct.pack("<IHHHHH", 128, 0xA5E0, 2, 4, 4, 32) + b"\0" * 114)
    state = {"sprite": _sprite(frames=2), "writes": 0, "extra": None, "skip": False,
             "fail_after": None, "during": None, "paths": []}
    monkeypatch.setattr(export, "_read_sprite", lambda src: state["sprite"])

    def write(_body, args, **_kwargs):
        # Writes where it is told (the staging folder), then does whatever `during` says:
        # the window between the render and placement is exactly the inside of this call.
        state["writes"] += 1
        state["paths"] = [item["path"] for item in args["items"]]
        for n, item in enumerate(args["items"][1 if state["skip"] else 0:]):
            if state["fail_after"] is not None and n >= state["fail_after"]:
                raise LuaToolError("the script stopped: disk full")
            Path(item["path"]).write_bytes(b"png" + str(n).encode())
        if state["extra"]:
            (Path(args["items"][0]["path"]).parent / state["extra"]).write_bytes(b"stray")
        if state["during"]:
            state["during"]()
        return {"written": len(args["items"])}
    monkeypatch.setattr(export, "run_lua", write)
    return ws, export, state


@pytest.mark.pure
def test_two_layers_on_one_file_are_refused_naming_both(piped):
    _ws, export, state = piped
    state["sprite"] = _sprite([("arm", -1, True), ("arm", -1, True)])
    with pytest.raises(ExportError, match=r"layer 'arm', frame 1 and layer 'arm', frame 1"):
        export.export_layers("s.aseprite", "o/{layer}_{frame}.png")
    assert state["writes"] == 0


@pytest.mark.pure
def test_a_hidden_namesake_clashes_only_when_hidden_layers_are_exported(piped):
    _ws, export, state = piped
    state["sprite"] = _sprite([("arm", -1, True), ("arm", -1, False)])
    assert export.export_layers("s.aseprite", "o/{layer}_{frame}.png")["count"] == 1
    with pytest.raises(ExportError, match="would both be written"):
        export.export_layers("s.aseprite", "p/{layer}_{frame}.png", include_hidden=True)


@pytest.mark.pure
@pytest.mark.skipif(os.name != "nt", reason="case-insensitive names: Windows")
def test_names_differing_only_in_case_are_one_file_on_windows(piped):
    _ws, export, state = piped
    state["sprite"] = _sprite([("Arm", -1, True), ("arm", -1, True)])
    with pytest.raises(ExportError, match="would both be written"):
        export.export_layers("s.aseprite", "o/{layer}_{frame}.png")


@pytest.mark.pure
def test_a_pattern_into_the_reserved_folder_is_refused(piped):
    _ws, export, state = piped
    state["sprite"] = _sprite([(".STUDIO", -1, True)])
    for pattern in (".studio/{layer}_{frame}.png", "{layer}/x{frame}.png"):
        with pytest.raises(WorkspaceError, match="keeps for itself"):
            export.export_layers("s.aseprite", pattern)
    assert state["writes"] == 0


@pytest.mark.pure
def test_a_link_out_of_the_workspace_is_refused_for_the_file_that_uses_it(piped, tmp_path):
    """With a junction `ws/1` leading outside, "{frame}/a.png" must not write frame 2
    outside: every literal folder is resolved, not only the first."""
    ws, export, state = piped
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(ws / "1"))
        else:
            (ws / "1").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("cannot make a link here")
    with pytest.raises(WorkspaceError, match=r"frame 2.*escapes the workspace"):
        export.export_frames("s.aseprite", "{frame}/a.png")
    assert state["writes"] == 0 and not any(outside.iterdir())


@pytest.mark.pure
@pytest.mark.parametrize("extra", ["stray.png", "00000.png.tmp"])
def test_a_file_the_writer_made_off_the_list_is_an_error_naming_it(piped, extra):
    """Checked in the staging folder, before anything is placed: nothing reaches the
    destination, and the folder this call made is gone again."""
    ws, export, state = piped
    state["extra"] = extra
    with pytest.raises(ExportError, match=rf"nothing was put in place.*Not on the list: {re.escape(extra)}"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite"} and _staging_gone(ws)
    assert not (ws / "o").exists()


@pytest.mark.pure
def test_a_listed_file_the_writer_did_not_make_is_an_error_naming_it(piped):
    ws, export, state = piped
    state["skip"] = True
    with pytest.raises(ExportError, match=r"Missing \(1\): .*f0\.png"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite"} and _staging_gone(ws)


@pytest.mark.pure
def test_a_staged_name_that_is_not_a_plain_file_is_not_placed(piped):
    """A folder (or a link) where a staged file should be is not a rendered file."""
    ws, export, state = piped

    def swap():
        first = Path(state["paths"][0])
        first.unlink()
        first.mkdir()
    state["during"] = swap
    with pytest.raises(ExportError, match=r"Missing \(1\): .*f0\.png.*Not on the list: 00000\.png"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite"} and _staging_gone(ws)


@pytest.mark.pure
@pytest.mark.parametrize("overwrite", [False, True])
def test_a_script_that_raises_part_way_places_nothing(piped, overwrite):
    """The script's own error is kept as the cause, and nothing it wrote is placed, so
    the destination is as it was: an existing file keeps its bytes even with overwrite."""
    ws, export, state = piped
    (ws / "o").mkdir()
    if overwrite:
        (ws / "o" / "f1.png").write_bytes(b"old")
    state["fail_after"] = 1
    with pytest.raises(ExportError) as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=overwrite)
    said = str(caught.value)
    assert "stopped part-way" in said and "disk full" in said and "Nothing was put in place" in said
    assert isinstance(caught.value.__cause__, LuaToolError)
    assert _files(ws) == {"s.aseprite"} | ({"o/f1.png"} if overwrite else set())
    if overwrite:
        assert (ws / "o" / "f1.png").read_bytes() == b"old"
    assert _staging_gone(ws)


@pytest.mark.pure
def test_a_timeout_is_an_export_error_with_the_timeout_as_its_cause(piped, monkeypatch):
    from aseprite_mcp.core.errors import AsepriteTimeoutError

    ws, export, _state = piped

    def slow(_body, args, **_kwargs):
        Path(args["items"][0]["path"]).write_bytes(b"half")
        raise AsepriteTimeoutError("Aseprite did not finish in 90 s")
    monkeypatch.setattr(export, "run_lua", slow)
    with pytest.raises(ExportError, match="did not finish") as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert isinstance(caught.value.__cause__, AsepriteTimeoutError)
    assert _files(ws) == {"s.aseprite"} and _staging_gone(ws)


@pytest.mark.pure
def test_folders_made_for_an_export_that_wrote_nothing_are_removed(piped):
    ws, export, state = piped
    (ws / "kept").mkdir()
    state["fail_after"] = 0
    with pytest.raises(ExportError, match=r"stopped part-way"):
        export.export_frames("s.aseprite", "kept/new/deeper/f{frame}.png")
    assert (ws / "kept").is_dir(), "a folder that was there before is left alone"
    assert not (ws / "kept" / "new").exists(), "the folders this call made are gone"


@pytest.mark.pure
def test_a_render_that_fails_after_some_files_leaves_no_folder_behind(piped):
    ws, export, state = piped
    state["sprite"] = _sprite([("a", -1, True), ("b", -1, True)])
    state["fail_after"] = 1
    with pytest.raises(ExportError, match="stopped part-way"):
        export.export_layers("s.aseprite", "out/{layer}/f.png")
    assert _files(ws) == {"s.aseprite"}
    assert not (ws / "out").exists() and _staging_gone(ws)


@pytest.mark.pure
def test_a_refused_export_makes_no_folder(piped):
    ws, export, state = piped
    state["sprite"] = _sprite([("arm", -1, True), ("arm", -1, True)])
    with pytest.raises(ExportError, match="would both be written"):
        export.export_layers("s.aseprite", "fresh/sub/{layer}_{frame}.png")
    (ws / "taken").mkdir()
    (ws / "taken" / "f0.png").write_bytes(b"user")
    with pytest.raises(ExportError, match="would overwrite"):
        export.export_frames("s.aseprite", "taken/f{frame}.png")
    with pytest.raises(WorkspaceError):
        export.export_frames("s.aseprite", "fresh/../../f{frame}.png")
    assert not (ws / "fresh").exists() and state["writes"] == 0


@pytest.mark.pure
@pytest.mark.skipif(os.name != "nt", reason="Windows' forbidden file name characters")
@pytest.mark.parametrize("bad", ['"', "<", ">", "|", "?", "*", "\t"])
def test_characters_windows_forbids_are_refused_naming_where_they_came_from(piped, bad):
    ws, export, state = piped
    with pytest.raises(WorkspaceError, match=r"The pattern .* contains .*Windows does not allow"):
        export.export_frames("s.aseprite", f"o/a{bad}{{frame}}.png")
    state["sprite"] = _sprite([(f"arm{bad}", -1, True)])
    with pytest.raises(WorkspaceError, match=r"The layer 'arm.*' cannot name a file.*Windows does not allow"):
        export.export_layers("s.aseprite", "o/{layer}_{frame}.png")
    state["sprite"] = _sprite(tags=[(f"run{bad}", 1, 2)], frames=2)
    with pytest.raises(WorkspaceError, match=r"The tag 'run.*' cannot name a file"):
        export.export_tags("s.aseprite", "o/{tag}_{frame}.png")
    with pytest.raises(WorkspaceError, match="Windows does not allow"):
        config.resolve(f"single{bad}.png")
    assert state["writes"] == 0 and not (ws / "o").exists()


@pytest.mark.pure
def test_the_returned_list_is_what_was_written(piped):
    ws, export, _state = piped
    result = export.export_frames("s.aseprite", "o/f{frame001}.png")
    assert [Path(f).name for f in result["files"]] == ["f001.png", "f002.png"]
    assert _files(ws) == {"s.aseprite", "o/f001.png", "o/f002.png"}


# ---------------------------------------------------------------- races during the render (issue 317)
# Each hostile act is done by the fake writer, after it has written the staged files and
# before it returns: exactly the window between the server's checks and placement.
@pytest.fixture
def placing(piped):
    return piped


@pytest.mark.pure
def test_a_target_that_appears_during_the_render_is_not_replaced(placing):
    ws, export, state = placing
    state["sprite"] = _sprite(frames=3)
    (ws / "o").mkdir()
    state["during"] = lambda: (ws / "o" / "f1.png").write_bytes(b"intruder")
    with pytest.raises(ExportError, match=r"o.f1\.png could not be put in place: a file appeared"
                                          r".*Nothing was exported\.") as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert isinstance(caught.value.__cause__, FileExistsError)
    assert (ws / "o" / "f1.png").read_bytes() == b"intruder"
    assert _files(ws) == {"s.aseprite", "o/f1.png"}, "f0 was placed, then removed again"
    assert _staging_gone(ws)


@pytest.mark.pure
def test_with_overwrite_a_target_that_appears_during_the_render_is_replaced(placing):
    ws, export, state = placing
    (ws / "o").mkdir()
    state["during"] = lambda: (ws / "o" / "f1.png").write_bytes(b"intruder")
    result = export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=True)
    assert result["count"] == 2
    assert (ws / "o" / "f0.png").read_bytes() == b"png0"
    assert (ws / "o" / "f1.png").read_bytes() == b"png1"
    assert _files(ws) == {"s.aseprite", "o/f0.png", "o/f1.png"} and _staging_gone(ws)


@pytest.mark.pure
@pytest.mark.parametrize("overwrite", [False, True])
def test_a_folder_swapped_for_a_link_out_during_the_render_gets_nothing(placing, tmp_path, overwrite):
    """The planned folder is renamed away and a junction (a symlink elsewhere) to a folder
    outside the workspace put in its place: nothing lands outside, and nothing is left in
    the folder that was moved aside either."""
    ws, export, state = placing
    outside = tmp_path / "outside"
    outside.mkdir()
    (ws / "o").mkdir()

    def swap():
        (ws / "o").rename(ws / "o_moved")
        _folder_link(ws / "o", outside)
    state["during"] = swap
    with pytest.raises(ExportError, match=r"could not be put in place: the folder .*o now leads to"):
        export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=overwrite)
    assert not any(outside.iterdir())
    assert not any((ws / "o_moved").iterdir())
    assert _staging_gone(ws)


@pytest.mark.pure
def test_a_symlink_put_at_a_target_during_the_render_is_refused(placing, tmp_path):
    ws, export, state = placing
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"outside")
    (ws / "o").mkdir()
    state["during"] = lambda: _file_link(ws / "o" / "f0.png", outside)
    with pytest.raises(ExportError, match=r"f0\.png could not be put in place: a file appeared"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert outside.read_bytes() == b"outside"
    assert (ws / "o" / "f0.png").is_symlink() and not (ws / "o" / "f1.png").exists()
    assert _staging_gone(ws)


@pytest.mark.pure
def test_with_overwrite_a_symlink_at_a_target_is_replaced_not_followed(placing, tmp_path):
    ws, export, state = placing
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"outside")
    (ws / "o").mkdir()
    state["during"] = lambda: _file_link(ws / "o" / "f0.png", outside)
    export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=True)
    assert outside.read_bytes() == b"outside"
    assert not (ws / "o" / "f0.png").is_symlink()
    assert (ws / "o" / "f0.png").read_bytes() == b"png0"


@pytest.mark.pure
def test_a_failure_part_way_through_placement_rolls_back_without_overwrite(placing):
    ws, export, state = placing
    state["sprite"] = _sprite(frames=4)
    (ws / "o").mkdir()
    (ws / "keep.png").write_bytes(b"mine")
    state["during"] = lambda: (ws / "o" / "f2.png").write_bytes(b"intruder")
    with pytest.raises(ExportError, match=r"f2\.png could not be put in place.*Nothing was exported"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite", "keep.png", "o/f2.png"}


@pytest.mark.pure
def test_a_failure_part_way_through_placement_lists_what_was_written_with_overwrite(piped, monkeypatch):
    import errno

    ws, export, state = piped
    state["sprite"] = _sprite(frames=3)
    real = os.replace
    calls = []

    def flaky(src, dst, **kwargs):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError(errno.EIO, "Input/output error")
        return real(src, dst, **kwargs)
    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(ExportError) as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=True)
    said = str(caught.value)
    assert re.search(r"stopped part-way: .*f1\.png could not be put in place: OSError: "
                     r"Input/output error\. Written \(1 of 3\): .*f0\.png\. "
                     r"Missing \(2\): .*f1\.png, .*f2\.png\.", said), said
    assert isinstance(caught.value.__cause__, OSError)
    assert _files(ws) == {"s.aseprite", "o/f0.png"} and _staging_gone(ws)


@pytest.mark.pure
@pytest.mark.parametrize("overwrite", [False, True])
def test_two_targets_that_are_one_file_on_the_volume_are_refused_naming_both(piped, monkeypatch,
                                                                            overwrite):
    """Issue 316: a volume that takes two planned names for one file (case folding or a
    short name the name key does not model). Modelled here by making the volume answer
    for "B.png" with the file at "a.png"."""
    from aseprite_mcp.core import placement

    ws, export, state = piped
    state["sprite"] = _sprite([("a", -1, True), ("B", -1, True)])
    real = placement._Folder.lstat
    monkeypatch.setattr(placement._Folder, "lstat",
                        lambda self, name: real(self, "a.png" if name == "B.png" else name))
    with pytest.raises(ExportError, match=r"layer 'a', frame 1 and layer 'B', frame 1 name one "
                                          r"file on this volume"):
        export.export_layers("s.aseprite", "o/{layer}.png", overwrite=overwrite)
    assert (_files(ws) == {"s.aseprite", "o/a.png"}) is overwrite
    assert (ws / "o" / "a.png").exists() is overwrite
    assert _staging_gone(ws)


@pytest.mark.pure
@pytest.mark.parametrize("failures, ok", [(2, True), (3, True), (4, False)])
def test_a_locked_target_is_retried_then_named(piped, monkeypatch, failures, ok):
    from aseprite_mcp.core import placement

    ws, export, state = piped
    state["sprite"] = _sprite(frames=1)
    real = os.replace
    left = [failures]
    paused = []

    def locked(src, dst, **kwargs):
        if left[0]:
            left[0] -= 1
            raise PermissionError(13, "Access is denied")
        return real(src, dst, **kwargs)
    monkeypatch.setattr(os, "replace", locked)
    monkeypatch.setattr(placement, "_sleep", paused.append)
    if ok:
        assert export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=True)["ok"]
        assert (ws / "o" / "f0.png").read_bytes() == b"png0"
    else:
        with pytest.raises(ExportError, match=r"f0\.png could not be put in place: permission "
                                              r"was refused"):
            export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=True)
        assert not (ws / "o").exists()
    assert len(paused) == min(failures, 3) and sum(paused) <= 1.5
    assert _staging_gone(ws)


# ---------------------------------------------------------------- the staging folder
# Outside the workspace, private, and checked after the render all the same. Each of
# these is a scenario from the review probes, done by the fake writer at the moment the
# probe's attacker acted.
def _junction_or_link(link: Path, target: Path) -> None:
    _folder_link(link, target)


@pytest.mark.pure
def test_the_renderer_is_handed_only_paths_in_a_private_folder_outside_the_workspace(piped):
    ws, export, state = piped
    export.export_frames("s.aseprite", "o/f{frame}.png")
    stage = {os.path.normcase(str(Path(p).parent)) for p in state["paths"]}
    assert len(stage) == 1
    folder = Path(stage.pop())
    assert folder.parent == Path(os.path.normcase(str(ws.parent / "temp")))
    assert folder.name.startswith("asemcp_exp_")
    assert [Path(p).name for p in state["paths"]] == ["00000.png", "00001.png"]
    assert _staging_gone(ws)
    assert sorted(os.listdir(ws)) == ["o", "s.aseprite"], "nothing else in the workspace"


@pytest.mark.pure
def test_the_staging_folder_is_private(ws):
    """Measured, not assumed: mode 0700 on POSIX; on Windows a protected ACL that grants
    nobody but SYSTEM, Administrators and the owner."""
    import subprocess

    from aseprite_mcp.core import paths

    with paths.staging() as stage:
        if os.name != "nt":
            assert os.stat(stage.path).st_mode & 0o777 == 0o700
            return
        acl = subprocess.run(["icacls", str(stage.path)], capture_output=True, text=True,
                             check=True).stdout
    rows = [line.replace(str(stage.path), "").strip() for line in acl.splitlines()
            if "(" in line]
    assert rows and all(row.split(":")[0] in ("NT AUTHORITY\\SYSTEM", "BUILTIN\\Administrators",
                                              "OWNER RIGHTS") for row in rows), rows
    assert not any("(I)" in row for row in rows), "nothing inherited from the temp folder"


@pytest.mark.pure
@pytest.mark.parametrize("overwrite", [False, True])
def test_a_staging_folder_swapped_for_a_junction_after_the_render_places_nothing(piped, tmp_path,
                                                                                overwrite):
    """Review round 31, HIGH 1: the staging folder renamed aside and a junction to a
    folder outside put in its place. Nothing outside is read, linked or deleted, and
    nothing is placed."""
    ws, export, state = piped
    outside = tmp_path / "outside"
    outside.mkdir()
    for n in range(2):
        (outside / f"{n:05d}.png").write_bytes(b"VICTIM")
    (ws / "o").mkdir()
    if overwrite:
        (ws / "o" / "f0.png").write_bytes(b"OLD")

    def swap():
        stage = Path(state["paths"][0]).parent
        stage.rename(stage.with_name(stage.name + "_aside"))
        _junction_or_link(stage, outside)
    state["during"] = swap
    with pytest.raises(WorkspaceError, match="was replaced while Aseprite ran") as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=overwrite)
    # Review round 32, LOW 2: the message does not claim nothing was written anywhere.
    said = str(caught.value)
    assert "the path now leads to" in said and "outside" in said
    assert "may have written the rendered files wherever the replacement led" in said
    assert sorted(os.listdir(outside)) == ["00000.png", "00001.png"]
    assert all((outside / n).read_bytes() == b"VICTIM" for n in os.listdir(outside))
    assert _files(ws / "o") == ({"f0.png"} if overwrite else set())
    if overwrite:
        assert (ws / "o" / "f0.png").read_bytes() == b"OLD"
    # The junction is removed as a link; the folder moved aside is the attacker's now.
    assert [n for n in os.listdir(ws.parent / "temp") if not n.endswith("_aside")] == []


@pytest.mark.pure
def test_a_staged_file_replaced_by_a_hard_link_to_a_secret_is_not_placed(piped, tmp_path):
    """Review round 31, LOW 1: a staged file swapped for a hard link to a file elsewhere.
    The file has two names, so it is not a rendered file; nothing is placed, and the
    secret is neither copied into the workspace nor touched."""
    ws, export, state = piped
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"SECRET")

    def plant():
        staged = Path(state["paths"][0])
        staged.unlink()
        os.link(secret, staged)
    state["during"] = plant
    with pytest.raises(ExportError, match=r"nothing was put in place.*Missing \(1\): .*f0\.png"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert secret.read_bytes() == b"SECRET" and os.stat(secret).st_nlink == 1
    assert _files(ws) == {"s.aseprite"} and _staging_gone(ws)


@pytest.mark.pure
def test_a_staged_file_replaced_by_a_symlink_is_not_placed(piped, tmp_path):
    ws, export, state = piped
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"SECRET")

    def plant():
        staged = Path(state["paths"][1])
        staged.unlink()
        try:
            staged.symlink_to(secret)
        except OSError:
            pytest.skip("cannot make a file symlink here")
    state["during"] = plant
    with pytest.raises(ExportError, match=r"Missing \(1\): .*f1\.png"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert secret.read_bytes() == b"SECRET" and _files(ws) == {"s.aseprite"}
    assert _staging_gone(ws)


@pytest.mark.pure
def test_a_file_planted_in_the_staging_folder_places_nothing(piped):
    ws, export, state = piped
    state["during"] = lambda: (Path(state["paths"][0]).parent / "zz_planted.txt").write_bytes(b"x")
    with pytest.raises(ExportError, match=r"Not on the list: zz_planted\.txt"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite"} and _staging_gone(ws)


@pytest.mark.pure
def test_a_staging_folder_replaced_by_a_fresh_folder_with_the_same_files_places_nothing(piped):
    """Same name, same contents, plain folder, but not the folder this call made."""
    import shutil

    ws, export, state = piped

    def replace():
        stage = Path(state["paths"][0]).parent
        aside = stage.with_name(stage.name + "_aside")
        stage.rename(aside)
        shutil.copytree(aside, stage)
    state["during"] = replace
    with pytest.raises(WorkspaceError, match="was replaced while Aseprite ran"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite"}


@pytest.mark.pure
def test_a_staging_folder_reached_through_a_link_now_places_nothing(piped, tmp_path):
    """The folder is the one made, but its parent was moved and linked back: the path no
    longer leads where it did, which the check by path sees."""
    ws, export, state = piped
    temp = tmp_path / "temp"

    def relink():
        temp.rename(tmp_path / "temp_moved")
        _junction_or_link(temp, tmp_path / "temp_moved")
    state["during"] = relink
    with pytest.raises(WorkspaceError, match="was replaced while Aseprite ran"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite"}
    _swap = temp
    os.rmdir(_swap) if os.name == "nt" else os.unlink(_swap)
    (tmp_path / "temp_moved").rename(temp)


@pytest.mark.pure
def test_a_staged_file_swapped_after_the_check_is_not_placed(piped, monkeypatch):
    from aseprite_mcp.core import placement

    ws, export, _state = piped
    real = placement.place

    def swap_then_place(moves, **kwargs):
        moves[1].staged.unlink()
        moves[1].staged.write_bytes(b"swapped")
        return real(moves, **kwargs)
    monkeypatch.setattr(placement, "place", swap_then_place)
    with pytest.raises(ExportError, match=r"changed after it was checked.*Nothing was exported"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _files(ws) == {"s.aseprite"} and _staging_gone(ws)


@pytest.mark.pure
def test_a_rollback_that_could_not_remove_a_file_says_so(piped, monkeypatch):
    """Never "Nothing was exported." unless that was verified."""
    from aseprite_mcp.core import placement

    ws, export, state = piped
    state["sprite"] = _sprite(frames=3)
    (ws / "o").mkdir()
    state["during"] = lambda: (ws / "o" / "f2.png").write_bytes(b"intruder")
    monkeypatch.setattr(placement._Handle, "delete", lambda self: False)
    real_unlink = placement._Folder.unlink

    def refuse_f0(self, name):
        if name == "f0.png":
            raise PermissionError(13, "Access is denied")
        return real_unlink(self, name)
    monkeypatch.setattr(placement._Folder, "unlink", refuse_f0)
    with pytest.raises(ExportError) as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png")
    said = str(caught.value)
    assert "Nothing was exported" not in said
    assert re.search(r"removed again, except 1 that could not be: .*f0\.png\.", said), said
    assert _files(ws) == {"s.aseprite", "o/f0.png", "o/f2.png"}


@pytest.mark.pure
def test_removing_the_staging_folder_never_follows_a_link(tmp_path):
    from aseprite_mcp.core import paths

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.png").write_bytes(b"keep")
    real = tmp_path / "stage"
    real.mkdir()
    status = os.lstat(real)
    ident = (status.st_dev, status.st_ino)
    real.rename(tmp_path / "aside")
    _junction_or_link(real, outside)
    paths.remove_staging(real, ident)
    assert not os.path.lexists(real), "the link is gone"
    assert (outside / "keep.png").read_bytes() == b"keep", "what it led to is not"
    # A link inside the folder is removed as a link too.
    inner = tmp_path / "stage2"
    inner.mkdir()
    _junction_or_link(inner / "in", outside)
    status = os.lstat(inner)
    paths.remove_staging(inner, (status.st_dev, status.st_ino))
    assert not os.path.lexists(inner) and (outside / "keep.png").exists()


@pytest.mark.pure
def test_a_folder_that_is_not_the_one_made_is_not_emptied(tmp_path):
    from aseprite_mcp.core import paths

    other = tmp_path / "stage"
    other.mkdir()
    (other / "theirs.png").write_bytes(b"x")
    paths.remove_staging(other, (1, 2))
    assert (other / "theirs.png").exists()


@pytest.mark.pure
def test_an_exception_during_placement_still_removes_the_staging_folder(piped, monkeypatch):
    from aseprite_mcp.core import placement

    ws, export, _state = piped

    def boom(*_a, **_k):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(placement, "place", boom)
    with pytest.raises(RuntimeError, match="unexpected"):
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert _staging_gone(ws) and not (ws / "o").exists()


@pytest.mark.pure
def test_the_folders_still_in_use_at_exit_are_removed(ws):
    from aseprite_mcp.core import paths

    with paths.staging() as stage:
        (stage.path / "00000.png").write_bytes(b"png")
        paths.remove_live_staging()
        assert not stage.path.exists()
    assert _staging_gone(ws)


@pytest.mark.pure
def test_two_exports_at_once_each_have_their_own_folder(piped):
    ws, export, state = piped
    seen = []

    def nested():
        if not seen:
            seen.append(Path(state["paths"][0]).parent)
            state["during"] = None
            export.export_frames("s.aseprite", "inner/f{frame}.png")
            seen.append(Path(state["paths"][0]).parent)
    state["during"] = nested
    export.export_frames("s.aseprite", "outer/f{frame}.png")
    assert len(seen) == 2 and seen[0] != seen[1]
    assert _files(ws) == {"s.aseprite", "outer/f0.png", "outer/f1.png", "inner/f0.png",
                          "inner/f1.png"}
    assert _staging_gone(ws)


# ---------------------------------------------------------------- device prefixes (review 31, LOW 2)
@pytest.mark.pure
@pytest.mark.skipif(os.name != "nt", reason="Windows device prefixes")
def test_a_device_prefixed_path_into_a_reserved_folder_is_refused(ws, monkeypatch):
    monkeypatch.setenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", "1")
    real = str(config.resolved_workspace())
    (ws / ".studio").mkdir()
    for spelling in ("\\\\?\\" + real + "\\.studio\\x.png",
                     "//?/" + real.replace("\\", "/") + "/.studio/x.png",
                     "\\\\.\\" + real + "\\.STUDIO\\x.png"):
        with pytest.raises(WorkspaceError, match="keeps for itself"):
            config.resolve(spelling)
    # Nothing else is narrowed: the same spellings elsewhere are still allowed.
    assert config.resolve("\\\\?\\" + real + "\\art\\x.png").name == "x.png"
    assert config.resolve(real + "\\art\\x.png").name == "x.png"


@pytest.mark.pure
@pytest.mark.skipif(os.name != "nt", reason="Windows device prefixes")
def test_a_device_prefix_is_taken_off_only_for_the_comparison():
    from aseprite_mcp.core.config import _without_device_prefix

    assert str(_without_device_prefix(Path("\\\\?\\C:\\a\\b"))) == "C:\\a\\b"
    assert str(_without_device_prefix(Path("\\\\.\\C:\\a"))) == "C:\\a"
    assert str(_without_device_prefix(Path("\\\\?\\UNC\\srv\\sh\\a"))) == "\\\\srv\\sh\\a"
    assert str(_without_device_prefix(Path("C:\\a"))) == "C:\\a"


# ---------------------------------------------------------------- no brace reaches Aseprite
@pytest.mark.pure
@pytest.mark.parametrize("arg", ["out_{frame}.png", "x{.png", "y}.png", "{layer}"])
def test_the_cli_is_never_run_with_a_brace(arg, monkeypatch):
    from aseprite_mcp.core import runner

    monkeypatch.setattr(runner, "_run_bounded", lambda *a, **k: pytest.fail("Aseprite was run"))
    with pytest.raises(AsepriteCLIError, match="brace"):
        runner.run_cli(["s.aseprite", "--save-as", arg])


@pytest.mark.pure
@pytest.mark.parametrize("flag", ["--layer", "--tag", "--ignore-layer", "--frame-tag", "--import-layer"])
def test_a_name_flag_may_carry_a_brace_when_it_is_marked_a_name(flag, monkeypatch):
    from aseprite_mcp.core import runner

    seen = []
    monkeypatch.setattr(runner, "_run_bounded", lambda cmd, *a, **k: seen.append(cmd) or _Done())
    monkeypatch.setattr(runner.config, "find_aseprite", lambda: "aseprite")
    runner.run_cli(["s.aseprite", flag, runner.CliName("{wip}"), "--save-as", "out.png"])
    assert seen and "{wip}" in seen[0]


@pytest.mark.pure
@pytest.mark.parametrize("args", [
    ["s.aseprite", "--layer", "{wip}", "--save-as", "out.png"],            # not marked
    ["s.aseprite", "--save-as", "CLINAME"],                                 # a name as a filename
    ["s.aseprite", "--layer", "a", "--save-as", "CLINAME"],
    ["CLINAME", "--layer", "a"],                                            # a name as the source
    ["s.aseprite", "--scale", "CLINAME"],
])
def test_a_brace_anywhere_but_a_marked_name_flag_is_refused(args, monkeypatch):
    from aseprite_mcp.core import runner

    monkeypatch.setattr(runner, "_run_bounded", lambda *a, **k: pytest.fail("Aseprite was run"))
    args = [runner.CliName("o_{frame}.png") if a == "CLINAME" else a for a in args]
    with pytest.raises(AsepriteCLIError, match=r"brace|not the value of a name flag"):
        runner.run_cli(args)


class _Done:
    returncode = 0
    stdout = ""
    stderr = ""


@pytest.mark.pure
def test_a_script_is_never_handed_a_path_with_a_brace(ws):
    from aseprite_mcp.tools.common import lua_path

    for name in ("{tag}.aseprite", "c{frame+1}.png", "x{.png"):
        with pytest.raises(WorkspaceError, match="contains a brace"):
            lua_path(ws / name)


@pytest.mark.pure
def test_every_script_save_uses_a_path_it_was_handed():
    """A script that built a filename itself could put a brace in it. Every save in every
    tool's Lua saves to a path from ARG (which passed `lua_path`), the sprite's own file
    (which did), or an item path or a listed output from ARG."""
    root = Path(__file__).resolve().parents[1] / "src" / "aseprite_mcp"
    saves = []
    for source in root.rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        for match in re.finditer(r"\w+:(?:saveAs|saveCopyAs)\s*(\([^)]*\)|\{[^}]*\})", text):
            saves.append((source.name, match.group(1)[1:-1].strip()))
    assert len(saves) > 5, "found the saves"
    allowed = re.compile(r"ARG\.\w+|spr\.filename"
                         r"|filename = (?:item\.path|ARG\.out\[i\]), palette = spr\.palettes\[1\]")
    assert [s for s in saves if not allowed.fullmatch(s[1])] == []


@pytest.mark.pure
@pytest.mark.parametrize("path", ["x_{tag}.png", "{layer}/a.png", "a_{frame}.png", "{slice}.json",
                                  "{title}.gif", "{group}.png", "p{frame+1}.png", "notes_{draft}.png",
                                  "a{b.png", "a}b.png"])
def test_a_single_output_may_not_hold_a_brace(ws, path):
    with pytest.raises(WorkspaceError, match="contains a brace"):
        ensure_output_path(path)


# ---------------------------------------------------------------- real Aseprite
@pytest.fixture
def hostile(ws):
    """A two-frame sprite with hostile names: a layer and a tag that would write outside
    the workspace and into the studio's folder."""
    from aseprite_mcp.tools import frames, layers, sprite, tags

    sprite.create_sprite("t.aseprite", 4, 4)
    frames.add_frame("t.aseprite")
    return ws, layers, tags


def _assert_contained(ws: Path, before: set[str]):
    outside = _files(ws.parent) - {f"ws/{f}" for f in _files(ws)}
    assert outside == set(), outside
    assert not (ws / ".studio").exists()
    assert _files(ws) == before


@pytest.mark.parametrize("layer, pattern", [
    ("../../escaped", "out/{layer}.png"),
    (".STUDIO/undo/planted", "{layer}.png"),
])
def test_export_layers_refuses_a_layer_that_names_a_path(hostile, layer, pattern):
    ws, layers, _ = hostile
    from aseprite_mcp.tools import export

    layers.add_layer("t.aseprite", layer)
    before = _files(ws)
    with pytest.raises(AsepriteMCPError) as said:
        export.export_layers("t.aseprite", pattern)
    assert repr(layer) in str(said.value)
    _assert_contained(ws, before)


def test_export_tags_refuses_a_tag_that_names_a_path(hostile):
    ws, _, tags = hostile
    from aseprite_mcp.tools import export

    tags.add_tag("t.aseprite", ".studio/undo/tagged", 1, 1)
    before = _files(ws)
    with pytest.raises(AsepriteMCPError) as said:
        export.export_tags("t.aseprite", "{tag}_{frame}.png")
    assert "'.studio/undo/tagged'" in str(said.value)
    _assert_contained(ws, before)


@pytest.mark.parametrize("pattern", ["f/{layer}_{frame}.png", "f/{tag}_{frame}.png"])
def test_export_frames_refuses_a_name_that_names_a_path(hostile, pattern):
    ws, layers, tags = hostile
    from aseprite_mcp.tools import export

    layers.add_layer("t.aseprite", "../../escaped")
    tags.add_tag("t.aseprite", "../../tagged", 1, 2)
    before = _files(ws)
    with pytest.raises(AsepriteMCPError) as said:
        export.export_frames("t.aseprite", pattern)
    assert "'../../escaped'" in str(said.value) or "'../../tagged'" in str(said.value)
    _assert_contained(ws, before)


@pytest.mark.parametrize("call", [
    lambda e: e.export_png("t.aseprite", "b/{tag}.png"),
    lambda e: e.export_gif("t.aseprite", "c/{layer}.gif"),
    lambda e: e.export_spritesheet("t.aseprite", "d/{layer}.png"),
    lambda e: e.export_tag_gif("t.aseprite", "../T_esc", "e/{tag}.gif"),
])
def test_a_single_file_export_refuses_an_output_with_a_placeholder(hostile, call):
    ws, layers, tags = hostile
    from aseprite_mcp.tools import export

    layers.rename_layer("t.aseprite", "Layer 1", "../L_esc")
    tags.add_tag("t.aseprite", "../T_esc", 1, 2)
    before = _files(ws)
    with pytest.raises(WorkspaceError, match="contains a brace"):
        call(export)
    _assert_contained(ws, before)


def test_save_sprite_as_refuses_a_name_with_a_placeholder(hostile):
    ws, _, tags = hostile
    from aseprite_mcp.tools import sprite

    tags.add_tag("t.aseprite", "../T_esc", 1, 2)
    before = _files(ws)
    with pytest.raises(WorkspaceError, match="contains a brace"):
        sprite.save_sprite_as("t.aseprite", "f/{tag}.aseprite")
    _assert_contained(ws, before)


def test_the_game_asset_bundle_refuses_a_tag_that_names_a_path(hostile):
    ws, _, tags = hostile
    from aseprite_mcp.tools import workflow

    tags.add_tag("t.aseprite", ".studio/undo/tagged", 1, 2)
    before = _files(ws)
    with pytest.raises(AsepriteMCPError) as said:
        workflow.export_game_asset_bundle("t.aseprite", allow_defects=True)
    assert "'.studio/undo/tagged'" in str(said.value)
    _assert_contained(ws, before)


def test_safe_names_still_export_one_file_each(hostile):
    ws, layers, _ = hostile
    from aseprite_mcp.tools import export

    layers.add_layer("t.aseprite", "arm.left")
    export.export_layers("t.aseprite", "good/{layer}.png")
    # Two frames, so Aseprite numbers each layer's files: arm.left1.png, arm.left2.png.
    made = sorted(p.name for p in (ws / "good").iterdir())
    assert [n for n in made if n.startswith("arm.left")] == ["arm.left1.png", "arm.left2.png"], made


@pytest.mark.skipif(os.name != "nt", reason="reserved device names are refused on Windows only")
def test_a_layer_named_for_a_device_is_refused_on_windows(hostile):
    _, layers, _ = hostile
    from aseprite_mcp.tools import export

    layers.add_layer("t.aseprite", "CON")
    with pytest.raises(AsepriteMCPError, match="layer 'CON'"):
        export.export_layers("t.aseprite", "out/{layer}.{frame}.png")   # CON.0.png: the stem is CON


# Every brace word Aseprite 1.3.18 fills as a number although no pattern rule names it.
_FRAME_FORMS = ["{frame+1}", "{frame-1}", "{frame +1}", "{frame+}", "{framex}", "{frame+01}",
                "{frame001+1}", "{tagframe+1}"]


def _plant(ws: Path, stem: str, suffix: str) -> dict[str, bytes]:
    """Files any of those forms could be filled into, each holding the user's bytes."""
    planted = {}
    for digits in ("", "0", "1", "2", "00", "01", "02", "000", "001", "002", "-1"):
        name = f"{stem}{digits}{suffix}"
        (ws / name).write_bytes(b"USER FILE " + name.encode())
        planted[name] = (ws / name).read_bytes()
    return planted


def _untouched(ws: Path, planted: dict[str, bytes], before: set[str]):
    assert {n: (ws / n).read_bytes() for n in planted} == planted
    assert _files(ws) == before, _files(ws) ^ before
    assert _files(ws.parent) == {f"ws/{f}" for f in before}


@pytest.mark.parametrize("form", _FRAME_FORMS)
@pytest.mark.parametrize("tool", ["export_png", "save_sprite_as", "export_gif"])
def test_a_frame_form_in_a_single_output_is_refused_and_nothing_is_replaced(hostile, form, tool):
    ws, _, tags = hostile
    from aseprite_mcp.tools import export, sprite

    tags.add_tag("t.aseprite", "walk", 1, 2)
    suffix = ".gif" if tool == "export_gif" else ".png"
    planted = _plant(ws, "p", suffix)
    before = _files(ws)
    call = {
        "export_png": lambda: export.export_png("t.aseprite", f"p{form}.png", frame=1),
        "save_sprite_as": lambda: sprite.save_sprite_as("t.aseprite", f"p{form}.png"),
        "export_gif": lambda: export.export_gif("t.aseprite", f"p{form}.gif"),
    }[tool]
    with pytest.raises(WorkspaceError, match="contains a brace"):
        call()
    _untouched(ws, planted, before)


@pytest.mark.parametrize("form", _FRAME_FORMS)
@pytest.mark.parametrize("tool", ["export_frames", "export_layers", "export_tags"])
def test_a_frame_form_in_a_pattern_is_refused_and_nothing_is_replaced(hostile, form, tool):
    ws, _, tags = hostile
    from aseprite_mcp.tools import export

    tags.add_tag("t.aseprite", "walk", 1, 2)
    planted = _plant(ws, "q", ".png")
    before = _files(ws)
    call = {
        "export_frames": lambda: export.export_frames("t.aseprite", f"q{{frame}}{form}.png"),
        "export_layers": lambda: export.export_layers("t.aseprite", f"q{{layer}}{form}.png"),
        "export_tags": lambda: export.export_tags("t.aseprite", f"q{{tag}}{form}.png"),
    }[tool]
    with pytest.raises(WorkspaceError, match="may not use") as said:
        call()
    assert "{frame}" in str(said.value), "the refusal says which forms are accepted"
    _untouched(ws, planted, before)


def test_same_named_layers_are_refused_before_one_replaces_the_other(hostile):
    ws, layers, _ = hostile
    from aseprite_mcp.tools import export

    layers.add_layer("t.aseprite", "dup")
    layers.add_layer("t.aseprite", "dup")
    before = _files(ws)
    with pytest.raises(ExportError, match=r"layer 'dup', frame 1 and layer 'dup', frame 1 would both"):
        export.export_layers("t.aseprite", "L/{layer}.png")
    _assert_contained(ws, before)


def test_a_name_with_dots_inside_still_exports(hostile):
    ws, layers, _ = hostile
    from aseprite_mcp.tools import export

    layers.add_layer("t.aseprite", "Loading...")
    export.export_layers("t.aseprite", "L/{layer}_{frame}.png")
    assert any(p.name.startswith("Loading..._") for p in (ws / "L").iterdir())


def test_joined_placeholders_export_and_check_for_clobber(hostile):
    ws, _, _ = hostile
    from aseprite_mcp.tools import export

    export.export_layers("t.aseprite", "M/{group}{layer}.png")
    made = sorted(p.name for p in (ws / "M").iterdir())
    assert made, "it exported"
    with pytest.raises(AsepriteMCPError, match="would overwrite"):
        export.export_layers("t.aseprite", "M/{group}{layer}.png")


# ---------------------------------------------------------------- built sprites, real Aseprite
# A sprite of any shape, built by one script: layers are (name, parent index or 0, is a
# group, visible), 1-based parents, each plain layer with a pixel on every frame.
_BUILD = """
local spr = Sprite(4, 4)
for i = 2, ARG.frames do spr:newEmptyFrame() end
local first = spr.layers[1]
local made = {}
for i, d in ipairs(ARG.layers) do
  local layer = d.group and spr:newGroup() or spr:newLayer()
  layer.name = d.name
  if d.parent > 0 then layer.parent = made[d.parent] end
  made[i] = layer
end
if #made > 0 then spr:deleteLayer(first) end
for i, d in ipairs(ARG.layers) do
  if not d.group then
    for f = 1, ARG.frames do
      local cel = spr:newCel(made[i], f)
      cel.image:putPixel(i % 4, f % 4, app.pixelColor.rgba(40 * i % 256, 200, 50, 255))
    end
  end
end
for i, d in ipairs(ARG.layers) do made[i].isVisible = d.visible end
for _, t in ipairs(ARG.tags) do
  local tag = spr:newTag(t.from, t.to)
  tag.name = t.name
end
spr:saveAs(ARG.out)
RESULT = { ok = true }
"""


def _build(ws: Path, name: str, layers=(), tags=(), frames: int = 1) -> str:
    from aseprite_mcp.core.runner import run_lua
    from aseprite_mcp.tools.common import lua_path

    run_lua(_BUILD, {"out": lua_path(ws / name), "frames": frames,
                     "layers": [{"name": n, "parent": p, "group": g, "visible": v}
                                for n, p, g, v in layers],
                     "tags": [{"name": n, "from": a, "to": b} for n, a, b in tags]})
    return name


@pytest.fixture
def guarded(ws, tmp_path):
    """Targets an escape would write: files beside the workspace, above it, and in the
    studio's folder, each holding the user's bytes."""
    (ws / ".studio" / "undo").mkdir(parents=True)
    planted = {}
    for path in (tmp_path / "f.png", tmp_path / "f0.png", tmp_path / "g0.png",
                 tmp_path.parent / "f.png", ws / ".studio" / "undo" / "f0.png",
                 ws / ".studio" / "f.png"):
        path.write_bytes(b"USER " + path.name.encode())
        planted[path] = path.read_bytes()
    return ws, planted


def _everything(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _held(ws: Path, planted: dict, before: set[str]):
    assert {p: p.read_bytes() for p in planted} == planted, "a planted file was touched"
    assert _everything(ws.parent) == before, _everything(ws.parent) ^ before


def test_export_tags_on_a_sprite_with_no_tags_is_refused(guarded):
    """Aseprite exports every frame with {tag} empty on a sprite with no tags, so
    "..{tag}/" would climb out of the workspace; the server refuses the split instead."""
    ws, planted = guarded
    from aseprite_mcp.tools import export

    _build(ws, "plain.aseprite", [("a", 0, False, True)], frames=2)
    before = _everything(ws.parent)
    for pattern in ("..{tag}/f{frame}.png", "..{tag}/..{tag}/f{frame}.png"):
        with pytest.raises(WorkspaceError, match="no tags"):
            export.export_tags("plain.aseprite", pattern)
    with pytest.raises(WorkspaceError, match="no tags"):
        export.export_frames("plain.aseprite", "..{tag}/g{frame}.png")
    _held(ws, planted, before)


@pytest.mark.parametrize("call", [
    lambda e: e.export_layers("nest.aseprite", "..{group}{layer}/f.png"),
    lambda e: e.export_frames("nest.aseprite", "..{group}{layer}/g{frame}.png"),
    lambda e: e.export_layers("nest.aseprite", "..{group}{layer}/f.png", include_hidden=True),
])
def test_a_nested_group_with_an_empty_name_cannot_climb_out(guarded, call):
    """Aseprite fills {group} for a group layer with its own (empty) name, so
    "..{group}{layer}/" would become "../". Here every expansion is a literal path the
    sandbox refuses, and nothing is written."""
    ws, planted = guarded
    from aseprite_mcp.tools import export

    _build(ws, "nest.aseprite", [("", 0, True, True), ("", 1, True, True), ("", 2, False, True)])
    before = _everything(ws.parent)
    with pytest.raises(WorkspaceError, match="escapes the workspace"):
        call(export)
    _held(ws, planted, before)


def test_a_frame_folder_that_is_a_junction_out_is_refused(guarded, tmp_path):
    """A junction at `ws/1` must not carry frame 2 outside: every frame folder is
    resolved, not only folder "0"."""
    ws, planted = guarded
    from aseprite_mcp.tools import export

    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(ws / "1"))
        else:
            (ws / "1").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("cannot make a link here")
    _build(ws, "two.aseprite", [("a", 0, False, True)], frames=2)
    before = _everything(ws.parent)
    with pytest.raises(WorkspaceError, match="escapes the workspace"):
        export.export_frames("two.aseprite", "{frame}/a.png")
    _held(ws, planted, before)
    assert not any(outside.iterdir())


@pytest.mark.parametrize("layer, pattern", [
    ("../../f", "{layer}.png"), ("..", "{layer}/f.png"), (".studio", "{layer}/f.png"),
    (".STUDIO", "{layer}/undo/f{frame}.png"),
])
def test_hostile_layer_names_and_patterns_stay_inside(guarded, layer, pattern):
    ws, planted = guarded
    from aseprite_mcp.tools import export

    _build(ws, "old.aseprite", [(layer, 0, False, True)])
    before = _everything(ws.parent)
    with pytest.raises(AsepriteMCPError):
        export.export_layers("old.aseprite", pattern)
    _held(ws, planted, before)


def test_include_hidden_really_exports_hidden_layers(ws):
    """`--all-layers` after the source file did nothing, so include_hidden never worked."""
    from aseprite_mcp.tools import export

    _build(ws, "h.aseprite", [("top", 0, False, True), ("H", 0, False, False),
                              ("HG", 0, True, False), ("C", 3, False, True)])
    shown = export.export_layers("h.aseprite", "a/{layer}.png")
    every = export.export_layers("h.aseprite", "b/{layer}.png", include_hidden=True)
    assert sorted(Path(f).name for f in shown["files"]) == ["top.png"]
    assert sorted(Path(f).name for f in every["files"]) == ["C.png", "H.png", "HG.png", "top.png"]
    from PIL import Image
    assert Image.open(ws / "b" / "H.png").convert("RGBA").getbbox(), "the hidden layer is drawn"


# The names Aseprite 1.3.18 wrote for these patterns on this sprite (layers "top",
# group "G" holding "A", hidden "H" and hidden group "HG" holding "C"; four frames; tags
# T1 on frames 1-2 and T2 on 1-3), measured with --split-layers / --split-tags / --save-as.
# The server writes the same names, except where noted in docs/TOOLS.md: {group} of a group.
_COMPAT = [
    ("export_layers", "{layer}.png", [f"{n}{i}.png" for n in ("A", "G", "top") for i in range(1, 5)]),
    ("export_frames", "{layer}_{frame}.png", [f"{n}_{i}.png" for n in ("A", "G", "top") for i in range(4)]),
    ("export_tags", "{tag}_{frame}.png", ["T1_0.png", "T1_1.png", "T2_0.png", "T2_1.png", "T2_2.png"]),
    ("export_tags", "{tag}_{tagframe}.png", ["T1_0.png", "T1_1.png", "T2_0.png", "T2_1.png", "T2_2.png"]),
    ("export_tags", "{tag}.png", ["T11.png", "T12.png", "T21.png", "T22.png", "T23.png"]),
    ("export_tags", "{tag}_{innertag}_{outertag}_{frame}.png",
     ["T1_T1_T1_0.png", "T1_T1_T1_1.png", "T2_T2_T2_0.png", "T2_T2_T2_1.png", "T2_T2_T2_2.png"]),
    ("export_frames", "{tag}_{innertag}_{outertag}_{frame}.png",
     ["T1_T1_T1_0.png", "T1_T1_T1_1.png", "T2_T2_T2_0.png", "T2_T2_T2_1.png", "T2_T2_T2_2.png"]),
    ("export_frames", "d{duration}_{frame}.png", [f"d100_{i}.png" for i in range(4)]),
    ("export_frames", "f{frame1}.png", [f"f{i}.png" for i in range(1, 5)]),
    ("export_frames", "f{frame001}.png", [f"f00{i}.png" for i in range(1, 5)]),
    ("export_frames", "f{frame00}.png", [f"f0{i}.png" for i in range(4)]),
    ("export_frames", "walk_{frame}.png", [f"walk_{i}.png" for i in range(4)]),
]


@pytest.mark.parametrize("tool, pattern, names", _COMPAT)
def test_output_names_match_what_aseprite_wrote(ws, tool, pattern, names):
    from aseprite_mcp.tools import export

    _build(ws, "s.aseprite", [("top", 0, False, True), ("G", 0, True, True), ("A", 2, False, True),
                              ("H", 0, False, False), ("HG", 0, True, False), ("C", 5, False, True)],
           tags=[("T1", 1, 2), ("T2", 1, 3)], frames=4)
    result = getattr(export, tool)("s.aseprite", "out/" + pattern)
    assert sorted(Path(f).name for f in result["files"]) == sorted(names)
    assert sorted(p.name for p in (ws / "out").iterdir()) == sorted(names)


def test_group_names_a_group_layer_by_the_group_it_is_in(ws):
    """The one name that differs from Aseprite: it filled {group} of group "G" with "G"."""
    from aseprite_mcp.tools import export

    _build(ws, "s.aseprite", [("top", 0, False, True), ("G", 0, True, True), ("A", 2, False, True)])
    result = export.export_layers("s.aseprite", "out/{group}_{layer}.png")
    assert sorted(Path(f).name for f in result["files"]) == ["G_A.png", "_G.png", "_top.png"]


_NAMES = ["a", "b", "", ".", "..", "x.y", "Loading...", "a b", "dup", "dup", ".studio",
          "../up", "g/h", "{tag}", "CON", "T"]
_PATTERNS = {
    "export_frames": ["p/{layer}_{frame}.png", "p/{group}{layer}{frame}.png",
                      "..{group}{layer}/f{frame}.png", "{tag}/{frame}.png", "p/{tag}_{frame001}.png",
                      "{layer}/x{frame1}.png", "p/{title}_{duration}_{frame}.png", "..{tag}/f{frame}.png"],
    "export_layers": ["p/{layer}.png", "q/{group}_{layer}_{frame}.png", "{layer}/f.png",
                      "..{group}{layer}/f.png", "p/{layer}_{tag}.png"],
    "export_tags": ["p/{tag}.png", "{tag}/{frame}.png", "p/{tag}_{tagframe001}.png",
                    "..{tag}/f{frame}.png", "p/{outertag}_{layer}_{frame}.png"],
}


@pytest.mark.parametrize("seed", range(20))
def test_random_sprites_and_patterns_write_exactly_the_returned_files(guarded, seed):
    """Whatever the structure and the pattern, an export either is refused and writes
    nothing, or writes exactly the files it returns, all inside the workspace and none in
    the studio's folder."""
    ws, planted = guarded
    from aseprite_mcp.tools import export

    rng = random.Random(seed)
    layers = []
    for _ in range(rng.randint(1, 6)):
        groups = [i + 1 for i, row in enumerate(layers) if row[2]]
        parent = rng.choice([0, *groups]) if groups and rng.random() < 0.6 else 0
        layers.append((rng.choice(_NAMES), parent, rng.random() < 0.3, rng.random() < 0.8))
    if all(row[2] for row in layers):
        layers.append(("base", 0, False, True))
    frames = rng.randint(1, 4)
    tags = []
    for _ in range(rng.randint(0, 3)):
        a = rng.randint(1, frames)
        tags.append((rng.choice(_NAMES[:12]), a, rng.randint(a, frames)))
    _build(ws, "r.aseprite", layers, tags, frames)
    tool = rng.choice(sorted(_PATTERNS))
    pattern = rng.choice(_PATTERNS[tool])
    hidden = {"include_hidden": rng.random() < 0.5} if tool == "export_layers" else {}
    before = _everything(ws.parent)
    try:
        result = getattr(export, tool)("r.aseprite", pattern, **hidden)
    except (WorkspaceError, ExportError, ValidationFailed):
        _held(ws, planted, before)
        return
    made = _everything(ws.parent) - before
    listed = {Path(f).resolve().relative_to(ws.parent.resolve()).as_posix() for f in result["files"]}
    assert made == listed, (layers, tags, tool, pattern)
    assert all(m.startswith("ws/") and not m.lower().startswith("ws/.studio") for m in made)
    assert {p: p.read_bytes() for p in planted} == planted


# ---------------------------------------------------------------- pixels against Aseprite's CLI
# The pattern exports draw each file from a script, so each file is compared, pixel for
# pixel, with what Aseprite's own CLI writes for the same layer, frame and scale. The CLI is
# run once per file with a literal output name (no brace), selecting the layer with --layer
# and the frame with --frame-range, which is how the CLI exports one layer: a group with
# the layers inside it, a layer inside a group as its groups allow, a hidden layer with
# --all-layers. The sprite has a background, a layer at half opacity with a cel opacity,
# a multiply layer, a group at reduced opacity holding a screen layer, and a hidden layer.
_FIDELITY = """
local spr = Sprite(6, 6)
spr:newEmptyFrame()
local bg = spr.layers[1]; bg.name = "bg"
local function px(l, f, x, y, c) local cel = spr:newCel(l, f); cel.image:putPixel(x, y, c); return cel end
for f = 1, 2 do spr:newCel(bg, f).image:clear(app.pixelColor.rgba(20, 40, 200, 255)) end
local half = spr:newLayer(); half.name = "half"; half.opacity = 128
local mul = spr:newLayer(); mul.name = "mul"; mul.blendMode = BlendMode.MULTIPLY
local g = spr:newGroup(); g.name = "G"; g.opacity = 160
local a = spr:newLayer(); a.name = "A"; a.parent = g; a.blendMode = BlendMode.SCREEN
local h = spr:newLayer(); h.name = "H"; h.isVisible = false
for f = 1, 2 do
  px(half, f, f, 1, app.pixelColor.rgba(250, 200, 0, 255)).opacity = 200
  px(mul, f, 2, f, app.pixelColor.rgba(120, 250, 120, 255))
  px(a, f, 3, 3, app.pixelColor.rgba(200, 30, 30, 180))
  px(h, f, 4, 4, app.pixelColor.rgba(255, 255, 255, 255))
end
spr:saveAs(ARG.out)
RESULT = { ok = true }
"""


@pytest.fixture(params=["rgb", "indexed"])
def fidelity(ws, request):
    from aseprite_mcp.core.runner import run_lua
    from aseprite_mcp.tools import sprite
    from aseprite_mcp.tools.common import lua_path

    run_lua(_FIDELITY, {"out": lua_path(ws / "fid.aseprite")})
    if request.param == "indexed":
        sprite.set_color_mode("fid.aseprite", "indexed")
    return ws


def _cli_reference(ws: Path, layer: str | None, frame: int, scale: int, hidden: bool) -> Path:
    from aseprite_mcp.core.runner import CliName, run_cli

    out = ws / "cli" / f"{layer or 'all'}_{frame}_{scale}.png"
    out.parent.mkdir(exist_ok=True)
    run_cli([*(["--all-layers"] if hidden else []), str(ws / "fid.aseprite"),
             *(["--layer", CliName(layer)] if layer else []),
             "--frame-range", f"{frame - 1},{frame - 1}", "--scale", str(scale),
             "--save-as", str(out)])
    return out


def _pixels_differ(ours: Path, theirs: Path) -> list:
    from PIL import Image

    a, b = Image.open(ours).convert("RGBA"), Image.open(theirs).convert("RGBA")
    assert a.size == b.size, (ours.name, a.size, b.size)
    return [(x, y, a.getpixel((x, y)), b.getpixel((x, y)))
            for y in range(a.size[1]) for x in range(a.size[0])
            if a.getpixel((x, y)) != b.getpixel((x, y))
            and not (a.getpixel((x, y))[3] == 0 == b.getpixel((x, y))[3])]


@pytest.mark.parametrize(("scale", "hidden"), [(1, False), (1, True), (3, True)])
def test_each_layer_file_matches_the_cli_pixel_for_pixel(fidelity, scale, hidden):
    from PIL import Image

    from aseprite_mcp.tools import export

    ws = fidelity
    result = export.export_layers("fid.aseprite", "ours/{layer}_{frame1}.png", scale=scale,
                                  include_hidden=hidden)
    names = sorted(Path(f).stem for f in result["files"])
    expected = ["A", "G", "bg", "half", "mul", *(["H"] if hidden else [])]
    assert names == sorted(f"{n}_{f}" for n in expected for f in (1, 2))
    for path in map(Path, result["files"]):
        layer, frame = path.stem.rsplit("_", 1)
        theirs = _cli_reference(ws, layer, int(frame), scale, hidden)
        assert Image.open(theirs).getbbox(), f"the CLI drew {layer} frame {frame}"
        assert Image.open(path).size == (6 * scale, 6 * scale)
        assert _pixels_differ(path, theirs) == [], (layer, frame)


@pytest.mark.parametrize("scale", [1, 3])
def test_each_frame_file_matches_the_cli_pixel_for_pixel(fidelity, scale):
    """The whole sprite, so blend modes and layer, cel and group opacity are composited."""
    from aseprite_mcp.tools import export

    ws = fidelity
    result = export.export_frames("fid.aseprite", "ours/f{frame1}.png", scale=scale)
    assert [Path(f).name for f in result["files"]] == ["f1.png", "f2.png"]
    for frame, path in enumerate(map(Path, result["files"]), 1):
        assert _pixels_differ(path, _cli_reference(ws, None, frame, scale, False)) == []


def test_duration_names_each_frame_by_its_own_duration(ws):
    from aseprite_mcp.tools import export, frames

    _build(ws, "d.aseprite", [("a", 0, False, True)], frames=3)
    for frame, ms in ((1, 40), (2, 250), (3, 1000)):
        frames.set_frame_duration("d.aseprite", frame, ms)
    result = export.export_frames("d.aseprite", "d/{frame}_{duration}.png")
    assert [Path(f).name for f in result["files"]] == ["0_40.png", "1_250.png", "2_1000.png"]


# ---------------------------------------------------------------- names with braces, real Aseprite
def test_a_layer_or_tag_named_with_braces_exports_by_that_name(ws):
    """Aseprite matches --layer and --tag as written: a layer and a tag called "{wip}" are
    found and exported to the literal output, and nothing else is written."""
    from PIL import Image

    from aseprite_mcp.tools import export

    _build(ws, "w.aseprite", [("{wip}", 0, False, True), ("other", 0, False, True)],
           tags=[("{wip}", 1, 2)], frames=2)
    before = _files(ws)
    export.export_layer("w.aseprite", "{wip}", "one.png")
    export.export_tag_gif("w.aseprite", "{wip}", "tag.gif")
    export.export_spritesheet("w.aseprite", "sheet.png", sheet_type="horizontal", layer="{wip}")
    assert _files(ws) - before == {"one.png", "tag.gif", "sheet.png"}
    # The {wip} layer's pixel is at (1, 1) on frame 1; the other layer's at (2, 1).
    image = Image.open(ws / "one.png").convert("RGBA")
    assert image.getpixel((1, 1))[3] == 255 and image.getpixel((2, 1))[3] == 0


def test_an_error_raised_as_a_table_reads_as_text(ws):
    from aseprite_mcp.core.runner import run_lua

    with pytest.raises(LuaToolError, match="disk is full") as caught:
        run_lua('error({ message = "the disk is full" })', {})
    assert "table: " not in str(caught.value)
    with pytest.raises(LuaToolError, match='"code":3') as caught:
        run_lua("error({ code = 3 })", {})
    with pytest.raises(LuaToolError, match="carried no message"):
        run_lua("error({})", {})


# ---------------------------------------------------------------- staged exports, real Aseprite (issue 317)
# The fixture sprite of the pinned hashes: the fidelity sprite with a third frame and two
# tags, so all three tools have something to split.
_PINNED_SPRITE = _FIDELITY.replace(
    "spr:newEmptyFrame()\n", "spr:newEmptyFrame()\nspr:newEmptyFrame()\n", 1
).replace("for f = 1, 2 do", "for f = 1, 3 do").replace(
    "spr:saveAs(ARG.out)",
    'local t1 = spr:newTag(1, 2); t1.name = "walk"\n'
    'local t2 = spr:newTag(2, 3); t2.name = "run"\nspr:saveAs(ARG.out)')
_PINS = Path(__file__).parent / "data" / "pattern_export_sha256.json"


def test_staged_exports_write_the_bytes_the_unstaged_path_wrote(ws):
    """Every file of a fixture set, byte for byte, against what the exports wrote before
    they rendered into a staging folder (measured at 99502eb, the same Lua drawing to the
    final paths). Bytes are Aseprite's, so the pins hold for the version they name."""
    import hashlib
    import json

    from aseprite_mcp.core.runner import run_lua
    from aseprite_mcp.tools import export, sprite
    from aseprite_mcp.tools.common import lua_path

    pins = json.loads(_PINS.read_text(encoding="utf-8"))
    version = run_lua("RESULT = { version = tostring(app.version) }", {})["version"]
    if version != pins["aseprite"]:
        pytest.skip(f"pinned with Aseprite {pins['aseprite']}, this is {version}")
    for name, mode in (("rgb.aseprite", None), ("idx.aseprite", "indexed")):
        run_lua(_PINNED_SPRITE, {"out": lua_path(ws / name)})
        if mode:
            sprite.set_color_mode(name, mode)
        stem = name.split(".")[0]
        export.export_layers(name, f"{stem}/layers/{{layer}}_{{frame}}.png")
        export.export_layers(name, f"{stem}/layers_all/{{group}}_{{layer}}_{{frame}}.png",
                             include_hidden=True)
        export.export_layers(name, f"{stem}/layers_x2/{{layer}}_{{frame}}.png", scale=2)
        export.export_frames(name, f"{stem}/frames/f{{frame001}}.png")
        export.export_frames(name, f"{stem}/frames_x3/f{{frame}}.png", scale=3)
        export.export_frames(name, f"{stem}/frames_gif/f{{frame}}.gif")
        export.export_tags(name, f"{stem}/tags/{{tag}}_{{tagframe}}.png")
        export.export_tags(name, f"{stem}/tags_x2/{{tag}}/{{frame}}.png", scale=2)
        export.export_frames(name, f"{stem}/frames_ow/f{{frame}}.png")
        export.export_frames(name, f"{stem}/frames_ow/f{{frame}}.png", overwrite=True)
    got = {p.relative_to(ws).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
           for p in ws.rglob("*") if p.is_file() and p.suffix != ".aseprite"}
    assert got == pins["files"]
    assert _staging_gone(ws)


_TOOLS = {
    "export_frames": ("frames/f{frame}.png", {}),
    "export_layers": ("frames/{layer}.png", {}),
    "export_tags": ("frames/{tag}_{tagframe}.png", {}),
}


@pytest.fixture
def live(ws, monkeypatch):
    """The real exports, with a hostile act done after Aseprite has rendered and before
    the server places anything: the render really ran, into the staging folder."""
    from aseprite_mcp.core.runner import run_lua as real
    from aseprite_mcp.tools import export

    _build(ws, "s.aseprite", [("a", 0, False, True), ("b", 0, False, True)],
           tags=[("t", 1, 2)], frames=2)
    acts = []

    def render_then_act(body, args, **kwargs):
        result = real(body, args, **kwargs)
        if "items" in args:
            for act in acts:
                act()
        return result
    monkeypatch.setattr(export, "run_lua", render_then_act)
    return ws, export, acts


def _first_target(export, tool, ws):
    """Where the tool's first file goes, learned from a dry export elsewhere."""
    pattern, _ = _TOOLS[tool]
    result = getattr(export, tool)("s.aseprite", "dry/" + pattern)
    return ws / Path(result["files"][0]).relative_to((ws / "dry").resolve())


@pytest.mark.parametrize("tool", sorted(_TOOLS))
def test_live_a_target_that_appears_during_the_render_is_refused(live, tool):
    ws, export, acts = live
    target = _first_target(export, tool, ws)
    target.parent.mkdir(parents=True, exist_ok=True)
    acts.append(lambda: target.write_bytes(b"intruder"))
    with pytest.raises(ExportError, match=r"a file appeared there.*Nothing was exported"):
        getattr(export, tool)("s.aseprite", _TOOLS[tool][0])
    assert target.read_bytes() == b"intruder"
    assert [p for p in (ws / "frames").rglob("*") if p.is_file()] == [target]
    assert _staging_gone(ws)


@pytest.mark.parametrize("tool", sorted(_TOOLS))
def test_live_with_overwrite_a_target_that_appears_is_replaced(live, tool):
    from PIL import Image

    ws, export, acts = live
    target = _first_target(export, tool, ws)
    target.parent.mkdir(parents=True, exist_ok=True)
    acts.append(lambda: target.write_bytes(b"intruder"))
    result = getattr(export, tool)("s.aseprite", _TOOLS[tool][0], overwrite=True)
    assert Image.open(target).size == (4, 4)
    dry = sorted(p.name for p in (ws / "dry").rglob("*") if p.is_file())
    assert sorted(Path(f).name for f in result["files"]) == dry
    assert _staging_gone(ws)


@pytest.mark.parametrize("tool", sorted(_TOOLS))
def test_live_a_folder_swapped_for_a_junction_out_gets_nothing(live, tool, tmp_path):
    ws, export, acts = live
    outside = tmp_path / "outside"
    outside.mkdir()
    (ws / "frames").mkdir()

    def swap():
        (ws / "frames").rename(ws / "moved")
        _folder_link(ws / "frames", outside)
    acts.append(swap)
    with pytest.raises(ExportError, match="now leads to"):
        getattr(export, tool)("s.aseprite", _TOOLS[tool][0])
    assert not any(outside.iterdir()) and not any((ws / "moved").iterdir())
    assert _staging_gone(ws)


def test_a_destination_longer_than_260_characters_exports(ws):
    """Aseprite is handed only the short staging names, so a destination past Windows'
    old 260 character limit is written by Python, which can reach it where the system
    allows long paths. Before staging, Aseprite wrote nothing there and the export failed
    with every file missing (measured, Aseprite 1.3.18.7)."""
    from PIL import Image

    from aseprite_mcp.tools import export, sprite

    deep = "/".join(["d" * 60] * 4)
    try:
        (ws / deep).mkdir(parents=True)
        (ws / deep).rmdir()
    except OSError:
        pytest.skip("this system does not allow paths that long")
    sprite.create_sprite("s.aseprite", 8, 8)
    result = export.export_frames("s.aseprite", deep + "/f{frame}.png")
    path = Path(result["files"][0])
    assert len(str(path)) > 260
    assert Image.open(path).size == (8, 8)
    assert _staging_gone(ws)


# ---------------------------------------------------------------- review round 32
def _temp_through(monkeypatch, root: Path) -> None:
    """Point the real temporary folder lookup (TMP, TEMP, TMPDIR, `tempfile`) at `root`,
    undoing the `ws` fixture's stand-in, so staging goes through the real route."""
    from aseprite_mcp.core import paths

    monkeypatch.setattr(paths, "scratch_folder", _real_scratch_folder)
    for var in ("TMP", "TEMP", "TMPDIR"):
        monkeypatch.setenv(var, str(root))
    monkeypatch.setattr(tempfile, "tempdir", None)


def _linked_temp(tmp_path: Path, kind: str) -> tuple[Path, Path]:
    """A real temporary folder and a link to it of the given kind; skips where that kind
    of link cannot be made."""
    real = tmp_path / "real_temp"
    real.mkdir()
    link = tmp_path / "temp_link"
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junctions are Windows'")
        import _winapi
        _winapi.CreateJunction(str(real), str(link))
    elif kind == "symlink":
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            pytest.skip("cannot make a directory symlink here (Windows without the privilege)")
    else:                                   # an 8.3 short name for a long one
        if os.name != "nt":
            pytest.skip("8.3 short names are Windows'")
        import ctypes
        long = tmp_path / "a temporary folder with a long name"
        long.mkdir()
        buf = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetShortPathNameW(str(long), buf, 1024)
        if not buf.value or os.path.basename(buf.value) == long.name:
            pytest.skip("8.3 short names are off on this volume")
        return long, Path(buf.value)
    return real, link


@pytest.mark.pure
@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize("kind", ["symlink", "junction", "short"])
def test_a_temporary_folder_reached_through_a_link_still_exports(piped, monkeypatch, tmp_path,
                                                                 kind, overwrite):
    """HIGH 1: a temporary folder reached through a link (macOS's /var -> /private/var,
    a TMP that is a junction or a symlink, an 8.3 short name) refused every pattern export
    as "replaced". The staging folder's path is resolved once when it is made."""
    ws, export, state = piped
    real, link = _linked_temp(tmp_path, kind)
    _temp_through(monkeypatch, link)
    if overwrite:
        (ws / "o").mkdir()
        (ws / "o" / "f0.png").write_bytes(b"OLD")
    result = export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=overwrite)
    assert result["count"] == 2
    assert [(ws / "o" / f"f{n}.png").read_bytes() for n in range(2)] == [b"png0", b"png1"]
    stage = Path(state["paths"][0]).parent
    assert os.path.samefile(stage.parent, real)
    assert os.path.normcase(str(stage)) == os.path.normcase(os.path.realpath(stage))
    assert os.listdir(real) == []


@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize("kind", ["symlink", "junction"])
def test_live_a_temporary_folder_reached_through_a_link_still_exports(ws, monkeypatch, tmp_path,
                                                                      kind, overwrite):
    from PIL import Image

    from aseprite_mcp.tools import export, sprite

    real, link = _linked_temp(tmp_path, kind)
    _temp_through(monkeypatch, link)
    sprite.create_sprite("s.aseprite", 8, 8)
    result = export.export_frames("s.aseprite", "o/f{frame}.png", overwrite=overwrite)
    assert Image.open(result["files"][0]).size == (8, 8)
    assert os.listdir(real) == []


@pytest.mark.pure
@pytest.mark.parametrize("through_a_link", [False, True])
def test_a_temporary_folder_inside_the_workspace_is_refused(piped, monkeypatch, tmp_path,
                                                            through_a_link):
    """LOW 3: staging inside the workspace would let anything writing there swap it, the
    hole staging outside closes. Refused before anything is rendered, naming the folder.
    Seen through a link too: the check is by identity."""
    ws, export, state = piped
    inside = ws / "tmp"
    inside.mkdir()
    root = inside
    if through_a_link:
        root = tmp_path / "temp_link"
        _folder_link(root, inside)
    _temp_through(monkeypatch, root)
    with pytest.raises(WorkspaceError, match=r"inside the workspace.*Set TMP and TEMP") as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png")
    assert os.path.realpath(inside) in str(caught.value)
    assert state["writes"] == 0 and os.listdir(inside) == []
    assert _files(ws) == {"s.aseprite"}


@pytest.mark.pure
def test_a_workspace_inside_the_temporary_folder_is_fine(piped, monkeypatch, tmp_path):
    """Only the other way round is refused: the staging folder is then beside the
    workspace, not in it."""
    _ws, export, _state = piped
    _temp_through(monkeypatch, tmp_path)
    assert export.export_frames("s.aseprite", "o/f{frame}.png")["count"] == 2
    assert not [n for n in os.listdir(tmp_path) if n.startswith("asemcp_exp_")]


@pytest.mark.pure
def test_the_identity_check_comes_before_the_listing(piped, monkeypatch):
    """LOW 9: a staging folder swapped between the identity check and the listing was read
    as missing and unlisted files. The folder is now held from before the check until the
    listing is done: on Windows the swap is refused; on POSIX the listing, and then the
    reading of each staged file (review round 33), is made through the descriptor of the
    folder checked, so the export places exactly the files that were checked. Either way
    it is never reported as files missing from a good folder."""
    import shutil

    ws, export, state = piped
    real_listdir = os.listdir
    tried = []

    def swap_then_list(path=None):
        if not tried and (isinstance(path, int) or "asemcp_exp_" in str(path)):
            stage = Path(state["paths"][0]).parent
            try:
                stage.rename(stage.with_name(stage.name + "_aside"))
                os.mkdir(stage)
                tried.append("swapped")
            except OSError:
                tried.append("refused")
        return real_listdir(path)
    monkeypatch.setattr(os, "listdir", swap_then_list)
    try:
        export.export_frames("s.aseprite", "o/f{frame}.png")
        outcome = "exported"
    except (ExportError, WorkspaceError) as exc:
        outcome = str(exc)
    finally:
        monkeypatch.setattr(os, "listdir", real_listdir)
    assert tried == (["refused"] if os.name == "nt" else ["swapped"])
    assert outcome == "exported", outcome
    assert [(ws / "o" / f"f{n}.png").read_bytes() for n in range(2)] == [b"png0", b"png1"]
    for aside in (ws.parent / "temp").glob("*_aside"):
        shutil.rmtree(aside)
    assert _staging_gone(ws)


# ---------------------------------------------------------------- reserved folders by identity
@pytest.mark.pure
@pytest.mark.skipif(os.name != "nt", reason="Windows administrative shares")
def test_a_loopback_share_path_into_a_reserved_folder_is_refused(ws, monkeypatch):
    monkeypatch.setenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", "1")
    real = str(config.resolved_workspace())
    (ws / ".studio").mkdir()
    (ws / "art").mkdir()
    share = "\\\\localhost\\" + real[0] + "$" + real[2:]
    try:
        os.stat(share)
    except OSError:
        pytest.skip("the administrative share is not reachable here")
    for spelling in (share + "\\.studio\\x.png",
                     "\\\\?\\UNC\\localhost\\" + real[0] + "$" + real[2:] + "\\.studio\\x.png",
                     "\\\\127.0.0.1\\" + real[0] + "$" + real[2:] + "\\.STUDIO\\x.png",
                     share + "\\.studio"):
        with pytest.raises(WorkspaceError, match="keeps for itself"):
            config.resolve(spelling)
    # Nothing else is narrowed: the same share elsewhere in the workspace is allowed.
    assert config.resolve(share + "\\art\\x.png").name == "x.png"


@pytest.mark.pure
def test_a_reserved_folder_is_found_by_identity_not_spelling(ws, monkeypatch, tmp_path):
    """Any other name for the folder (here a link from outside the workspace, allowed
    only under ASEPRITE_MCP_ALLOW_ABSOLUTE) is refused as the folder is."""
    monkeypatch.setenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", "1")
    (ws / ".studio").mkdir()
    alias = tmp_path / "alias"
    _folder_link(alias, ws / ".studio")
    with pytest.raises(WorkspaceError, match="keeps for itself"):
        config.resolve(str(alias / "x.png"))
    assert config.resolve(str(tmp_path / "elsewhere.png")).name == "elsewhere.png"


@pytest.mark.pure
def test_a_volume_without_identities_falls_back_to_paths(monkeypatch, tmp_path):
    from aseprite_mcp.core import paths

    class _NoInode:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return 0 if name == "st_ino" else getattr(self._real, name)
    real_stat = os.stat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    (tmp_path / "ws" / "tmp").mkdir(parents=True)
    assert paths._inside(str(tmp_path / "ws" / "tmp"), str(tmp_path / "ws"))
    assert paths._inside(str(tmp_path / "ws"), str(tmp_path / "ws"))
    assert not paths._inside(str(tmp_path / "wsx"), str(tmp_path / "ws"))
    assert not paths._inside(str(tmp_path), str(tmp_path / "ws"))



@pytest.mark.pure
def test_a_volume_without_identities_does_not_make_every_path_reserved(ws, monkeypatch):
    """Inode 0 on both sides would compare equal; such a folder has no identity to use."""
    from aseprite_mcp.core import paths  # noqa: F401  (the same os module is patched)

    (ws / ".studio").mkdir()
    (ws / "art").mkdir()

    class _NoInode:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return 0 if name == "st_ino" else getattr(self._real, name)
    real_stat = os.stat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    assert config.resolve("art/x.png").name == "x.png"
    with pytest.raises(WorkspaceError, match="keeps for itself"):
        config.resolve(".studio/x.png")


@pytest.mark.pure
def test_a_staging_folder_that_resolves_somewhere_else_as_it_is_made_is_refused(ws, monkeypatch,
                                                                                tmp_path):
    from aseprite_mcp.core import paths

    decoy = tmp_path / "decoy"
    decoy.mkdir()
    (decoy / "keep.png").write_bytes(b"keep")
    real_realpath = os.path.realpath

    def elsewhere(path, *a, **k):
        if "asemcp_exp_" in str(path):
            return str(decoy)
        return real_realpath(path, *a, **k)
    monkeypatch.setattr(os.path, "realpath", elsewhere)
    with pytest.raises(WorkspaceError, match="changed as it was made"), paths.staging():
        pass
    monkeypatch.setattr(os.path, "realpath", real_realpath)
    assert (decoy / "keep.png").read_bytes() == b"keep"
    assert _staging_gone(ws)


@pytest.mark.pure
def test_a_reserved_folder_that_links_above_the_workspace_refuses_everything_saying_why(
        ws, tmp_path):
    """Review round 33, LOW 1: `.studio` made a link to a folder above the workspace.
    Every path then lies inside what it leads to, so every path is refused (failing
    safe), and the message names the link as the cause rather than the path."""
    _folder_link(ws / ".studio", tmp_path)
    with pytest.raises(WorkspaceError, match=r"is a link to the workspace or to a folder "
                                             r"above it.*Remove that link") as caught:
        config.resolve("art/x.png")
    assert "is inside a folder the studio keeps" not in str(caught.value)
    with pytest.raises(WorkspaceError):     # leads out of the workspace: refused as such
        config.resolve(".studio/x.png")


@pytest.mark.pure
def test_the_reserved_check_does_not_list_the_workspace(ws, monkeypatch):
    """Review round 33, MEDIUM 2: the reserved folders are stat'ed by their own paths; a
    listing of the workspace on every resolve made big workspaces slow."""
    (ws / ".studio").mkdir()

    def no_listing(*_a, **_k):
        raise AssertionError("the workspace was listed")
    monkeypatch.setattr(os, "listdir", no_listing)
    monkeypatch.setattr(os, "scandir", no_listing)
    assert config.resolve("art/x.png").name == "x.png"
    with pytest.raises(WorkspaceError, match="keeps for itself"):
        config.resolve(".studio/x.png")


@pytest.mark.pure
def test_a_workspace_that_holds_the_usual_temporary_folder_is_told_what_to_do(
        tmp_path, monkeypatch):
    """Review round 33, LOW 2: a workspace at a home folder (or a drive root) holds the
    default temporary folder; the refusal says so and says what to set. Review round 34,
    LOW 4: as one possible cause, beside TMP set inside an ordinary workspace."""
    home = tmp_path / "home"
    temp = home / "AppData" / "Local" / "Temp"
    temp.mkdir(parents=True)
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(home))
    _temp_through(monkeypatch, temp)
    from aseprite_mcp.core import paths

    with pytest.raises(WorkspaceError) as caught, paths.staging():
        pass
    said = str(caught.value)
    assert os.path.realpath(temp) in said and str(config.resolved_workspace()) in said
    assert "may be set to a folder in the workspace, or the workspace may hold the usual " \
        "temporary folder, as a drive root or a home folder does" in said
    assert "This happens when" not in said
    assert "Set TMP and TEMP (TMPDIR on macOS and Linux) to a folder outside" in said
    assert os.listdir(temp) == []


@pytest.mark.pure
def test_the_staging_folder_is_held_after_the_check_and_let_go_at_the_end(ws):
    """Review round 33, MEDIUM 1b: on POSIX the descriptor the check held is kept for
    reading the staged files and closed when the export ends; Windows holds nothing."""
    from aseprite_mcp.core import paths

    with paths.staging() as stage:
        (stage.path / "00000.png").write_bytes(b"png")
        missing, extra, seen = paths.verify_staging(stage, ["00000.png"])
        assert (missing, extra) == ([], []) and seen["00000.png"] is not None
        fd = stage.fd
        if os.name == "nt":
            assert fd is None
        else:
            assert os.path.samestat(os.fstat(fd), os.stat(stage.path))
    assert stage.fd is None
    if fd is not None:
        with pytest.raises(OSError):
            os.fstat(fd)
    assert _staging_gone(ws)


@pytest.mark.pure
def test_files_another_program_changed_are_named_as_left_not_written_or_missing():
    """Review round 34, LOW 2: a placed file another program changed (POSIX: same inode,
    newer change time) is left where it is, and the message says so in both modes rather
    than "Nothing was exported" or listing it as missing."""
    from aseprite_mcp.core.placement import Move, PlacementFailed
    from aseprite_mcp.tools import export

    t = [Path("w", f"f{n}.png") for n in range(3)]
    move = Move(Path("s.png"), t[0], "frame 1")
    rolled = PlacementFailed(move, "why", [], rolled_back=True, changed=[t[0]])
    said = export._placement_message(rolled, t)
    assert "Nothing was exported" not in said
    assert said.endswith("The files it had already written were removed again; 1 that "
                         f"another program changed after they were placed was left as it "
                         f"is: {t[0]}.")
    both = PlacementFailed(move, "why", [], rolled_back=True, left=[t[1]], changed=[t[0], t[2]])
    assert export._placement_message(both, t).endswith(
        f"removed again, except 1 that could not be: {t[1]}; 2 that another program changed "
        f"after they were placed were left as they are: {t[0]}, {t[2]}.")
    kept = PlacementFailed(move, "why", [t[1]], changed=[t[0]])
    said = export._placement_message(kept, t)
    assert f"Written (1 of 3): {t[1]}. " in said
    assert f"Changed by another program and left as they are (1): {t[0]}. " in said
    assert said.endswith(f"Missing (1): {t[2]}. ")
