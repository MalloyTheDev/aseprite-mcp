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


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """A sandboxed workspace inside tmp_path, so tmp_path itself is outside it, with
    absolute paths refused and the studio's folder reserved."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(workspace))
    monkeypatch.delenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", raising=False)
    config.reserve_folder(".studio")
    return workspace


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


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
             "fail_after": None}
    monkeypatch.setattr(export, "_read_sprite", lambda src: state["sprite"])

    def write(_body, args, **_kwargs):
        state["writes"] += 1
        for n, item in enumerate(args["items"][1 if state["skip"] else 0:]):
            if state["fail_after"] is not None and n >= state["fail_after"]:
                raise LuaToolError("the script stopped: disk full")
            Path(item["path"]).write_bytes(b"png")
        if state["extra"]:
            (ws / state["extra"]).write_bytes(b"stray")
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
def test_a_file_the_writer_made_off_the_list_is_an_error_naming_it(piped):
    ws, export, state = piped
    state["extra"] = "o/stray.png"
    (ws / "o").mkdir()
    with pytest.raises(ExportError, match=r"Not on the list: .*stray\.png"):
        export.export_frames("s.aseprite", "o/f{frame}.png")


@pytest.mark.pure
def test_a_listed_file_the_writer_did_not_make_is_an_error_naming_it(piped):
    _ws, export, state = piped
    state["skip"] = True
    with pytest.raises(ExportError, match=r"Missing \(1\): .*f0\.png"):
        export.export_frames("s.aseprite", "o/f{frame}.png")


@pytest.mark.pure
def test_a_missing_file_is_reported_with_the_files_that_were_written(piped):
    _ws, export, state = piped
    state["skip"] = True
    with pytest.raises(ExportError, match=r"Written \(1 of 2\): .*f1\.png\. Missing \(1\): .*f0\.png"):
        export.export_frames("s.aseprite", "o/f{frame}.png")


@pytest.mark.pure
def test_a_script_that_raises_part_way_still_reports_what_it_wrote(piped):
    """The script's own error is kept, and the folder is still compared, so the caller
    learns which files exist now and which do not."""
    ws, export, state = piped
    state["fail_after"] = 1
    with pytest.raises(ExportError) as caught:
        export.export_frames("s.aseprite", "o/f{frame}.png")
    said = str(caught.value)
    assert "stopped part-way" in said and "disk full" in said
    assert re.search(r"Written \(1 of 2\): .*f0\.png\. Missing \(1\): .*f1\.png", said), said
    assert isinstance(caught.value.__cause__, LuaToolError)
    assert _files(ws) == {"s.aseprite", "o/f0.png"}


@pytest.mark.pure
def test_folders_made_for_an_export_that_wrote_nothing_are_removed(piped):
    ws, export, state = piped
    (ws / "kept").mkdir()
    state["fail_after"] = 0
    with pytest.raises(ExportError, match=r"Written \(0 of 2\): none"):
        export.export_frames("s.aseprite", "kept/new/deeper/f{frame}.png")
    assert (ws / "kept").is_dir(), "a folder that was there before is left alone"
    assert not (ws / "kept" / "new").exists(), "the folders this call made are gone"


@pytest.mark.pure
def test_folders_holding_a_written_file_are_kept(piped):
    ws, export, state = piped
    state["sprite"] = _sprite([("a", -1, True), ("b", -1, True)])
    state["fail_after"] = 1
    with pytest.raises(ExportError, match="stopped part-way"):
        export.export_layers("s.aseprite", "out/{layer}/f.png")
    assert _files(ws) == {"s.aseprite", "out/a/f.png"}
    assert not (ws / "out" / "b").exists()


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
