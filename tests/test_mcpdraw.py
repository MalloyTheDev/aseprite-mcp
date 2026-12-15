"""scripts/showcase/mcp, the parts that need no editor (pure tier).

`mcpdraw.py` is a small MCP client that records the calls an agent makes so a piece can be
replayed later; `replay.py` rebuilds a piece from the data file it extracts, and `stats.py`
counts what each piece took. Here the client is run against an in-process stand-in for the
server (no subprocess, no Aseprite), which is enough to pin the workspace guard, what is
recorded, what `extract` keeps and what it refuses to write down. The same calls against the
real server are in tests/test_mcpdraw_live.py.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MCP_DIR = REPO / "scripts" / "showcase" / "mcp"
REPLAY = REPO / "scripts" / "showcase" / "studio" / "replay.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mcpdraw():
    return _load("mcpdraw_under_test", MCP_DIR / "mcpdraw.py")


class FakeSession:
    """What `Server` hands back: list_tools and call_tool, answering from a table."""

    def __init__(self, calls, error=False, images=()):
        self.calls, self.error, self.images = calls, error, images

    async def list_tools(self):
        def tool(name, read_only):
            annotations = types.SimpleNamespace(read_only_hint=read_only)
            return types.SimpleNamespace(name=name, description=f"{name} does a thing.\n\nMore.",
                                         annotations=annotations,
                                         input_schema={"type": "object"})
        return types.SimpleNamespace(tools=[tool("create_sprite", False),
                                            tool("draw_line", False),
                                            tool("get_sprite_info", True),
                                            tool("export_png", False)])

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        content = [types.SimpleNamespace(type="text", text=f"{name} ok")]
        content += [types.SimpleNamespace(type="image", data=image) for image in self.images]
        return types.SimpleNamespace(content=content, is_error=self.error)


def _fake_server(mcpdraw, monkeypatch, **kwargs):
    calls: list = []

    class Fake:
        def __init__(self, ws):
            self.ws = ws

        async def __aenter__(self):
            return FakeSession(calls, **kwargs)

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(mcpdraw, "Server", Fake)
    return calls


# --- the workspace guard ------------------------------------------------------------------


def test_no_workspace_is_refused(mcpdraw, monkeypatch):
    monkeypatch.delenv("MCPDRAW_WS", raising=False)
    with pytest.raises(SystemExit, match="name a scratch workspace"):
        mcpdraw.workspace(None)


@pytest.fixture
def guarded(mcpdraw, tmp_path, monkeypatch):
    """The guard with every protected place moved under tmp_path: a home folder, a per-user
    default workspace beside it, no checkout and no ASEPRITE_MCP_WORKSPACE of the caller's.
    Each test then adds back the one place it is about."""
    from aseprite_mcp.core import config

    home = tmp_path / "users" / "me"
    per_user = tmp_path / "appdata" / "aseprite-mcp" / "workspace"
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(config, "_per_user_workspace", lambda: per_user)
    monkeypatch.setattr(config, "_source_checkout_root", lambda *a: None)
    monkeypatch.delenv("ASEPRITE_MCP_WORKSPACE", raising=False)
    monkeypatch.delenv("MCPDRAW_WS", raising=False)
    return types.SimpleNamespace(home=home, per_user=per_user, scratch=tmp_path / "scratch")


def _refused(mcpdraw, named, match="name a scratch folder"):
    with pytest.raises(SystemExit, match=match):
        mcpdraw.workspace(str(named))


def test_the_checkouts_default_workspace_its_insides_and_ancestors_are_refused(
        mcpdraw, guarded, tmp_path, monkeypatch):
    from aseprite_mcp.core import config

    root = tmp_path / "checkout"
    monkeypatch.setattr(config, "_source_checkout_root", lambda *a: root)
    for named in (root / "workspace", root / "workspace" / "heroes", root, tmp_path):
        _refused(mcpdraw, named, "default workspace \\(the checkout's\\)")
    assert not (root / "workspace").exists()
    assert mcpdraw.workspace(str(root / "elsewhere")) == (root / "elsewhere").resolve()


def test_the_real_checkouts_default_workspace_is_refused(mcpdraw):
    """Not the stand-in: the folder this checkout's server would really use."""
    from aseprite_mcp.core import config

    root = config._source_checkout_root()
    assert root is not None                          # the tests run from a checkout
    for named in (root / "workspace", root / "workspace" / "heroes", root):
        _refused(mcpdraw, named, "default workspace")


def test_the_per_user_default_workspace_its_insides_and_ancestors_are_refused(
        mcpdraw, guarded):
    pu = guarded.per_user
    for named in (pu, pu / "heroes", pu.parent, pu.parent.parent):
        _refused(mcpdraw, named, "default workspace \\(the per-user one\\)")
    assert not pu.exists()


def test_your_own_aseprite_mcp_workspace_is_refused_with_its_insides_and_ancestors(
        mcpdraw, guarded, tmp_path, monkeypatch):
    live = tmp_path / "live" / "ws"
    assert mcpdraw.workspace(str(live)) == live.resolve()        # not protected while unset
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(live))
    for named in (live, live / "heroes", live.parent):
        _refused(mcpdraw, named, "your own ASEPRITE_MCP_WORKSPACE")
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", "   ")            # blank is unset,
    (tmp_path / "cwd").mkdir()                                   # not the current folder
    monkeypatch.chdir(tmp_path / "cwd")
    assert mcpdraw.workspace(str(live)) == live.resolve()
    assert mcpdraw.workspace(str(tmp_path / "cwd")) == (tmp_path / "cwd").resolve()


def test_the_home_folder_and_the_folders_above_it_are_refused(mcpdraw, guarded):
    for named in (guarded.home, guarded.home.parent, "~", "$HOME"):
        _refused(mcpdraw, named, "home folder")
    assert mcpdraw.workspace(str(guarded.home / "scratch")) == (guarded.home / "scratch").resolve()


def test_a_drive_root_is_refused(mcpdraw, guarded, tmp_path):
    _refused(mcpdraw, tmp_path.anchor)
    if sys.platform == "win32":
        # A drive with nothing protected on it: only the root rule can refuse its root.
        _refused(mcpdraw, "Q:\\", "drive root")


def test_relative_names_are_resolved_before_the_guard(mcpdraw, guarded, tmp_path, monkeypatch):
    guarded.per_user.mkdir(parents=True)
    monkeypatch.chdir(guarded.per_user.parent)
    for named in ("workspace", "workspace/heroes", ".", "workspace/../workspace"):
        _refused(mcpdraw, named, "default workspace")
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    ws = mcpdraw.workspace("rel")
    assert ws.is_absolute() and ws == (tmp_path / "cwd" / "rel").resolve() and ws.is_dir()


def test_a_named_scratch_workspace_is_created_and_used(mcpdraw, tmp_path, monkeypatch):
    monkeypatch.delenv("MCPDRAW_WS", raising=False)
    assert mcpdraw.workspace(str(tmp_path / "scratch")) == (tmp_path / "scratch").resolve()
    assert (tmp_path / "scratch").is_dir()
    monkeypatch.setenv("MCPDRAW_WS", str(tmp_path / "from-env"))
    assert mcpdraw.workspace(None) == (tmp_path / "from-env").resolve()


def test_main_refuses_to_start_without_a_workspace(mcpdraw, monkeypatch):
    monkeypatch.delenv("MCPDRAW_WS", raising=False)
    monkeypatch.setattr(mcpdraw, "Server", lambda ws: pytest.fail("the server was started"))
    with pytest.raises(SystemExit, match="scratch workspace"):
        mcpdraw.main(["list"])


def test_the_server_runs_in_the_scratch_workspace_with_relative_paths_only(
        mcpdraw, tmp_path, monkeypatch):
    import mcp

    monkeypatch.setenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", "1")
    env = mcpdraw.server_env(tmp_path)
    assert env["ASEPRITE_MCP_WORKSPACE"] == str(tmp_path)
    assert "ASEPRITE_MCP_ALLOW_ABSOLUTE" not in env
    assert os.environ["ASEPRITE_MCP_ALLOW_ABSOLUTE"] == "1"      # ours is left alone

    seen = {}

    class Started(Exception):
        pass

    def params(**kwargs):
        seen.update(kwargs)
        raise Started

    monkeypatch.setattr(mcp, "StdioServerParameters", params)
    with pytest.raises(Started):
        asyncio.run(mcpdraw.Server(tmp_path).__aenter__())
    assert seen["args"] == ["-m", "aseprite_mcp"]
    assert seen["env"]["ASEPRITE_MCP_WORKSPACE"] == str(tmp_path)
    assert "ASEPRITE_MCP_ALLOW_ABSOLUTE" not in seen["env"]


def test_a_piece_name_is_a_plain_word(mcpdraw):
    assert mcpdraw.piece_name("mage_opus") == "mage_opus"
    for good in ("com", "comic", "con_x", "nul0", "lpt10"):
        assert mcpdraw.piece_name(good) == good
    for bad in ("../x", "a/../b", "a/b", "a.b", "x.", "Chest", "a b", "", "x" * 60,
                "con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt9"):
        with pytest.raises(SystemExit):
            mcpdraw.piece_name(bad)


def test_call_and_prompt_refuse_a_bad_piece_name_before_anything_runs(
        mcpdraw, tmp_path, monkeypatch):
    calls = _fake_server(mcpdraw, monkeypatch)
    ws = tmp_path / "ws"
    for bad in ("../x", "a.b", "nul"):
        with pytest.raises(SystemExit, match=r"piece name|device name"):
            mcpdraw.main(["--workspace", str(ws), "call", bad, "draw_line", "{}"])
        with pytest.raises(SystemExit, match=r"piece name|device name"):
            mcpdraw.main(["--workspace", str(ws), "prompt", bad, "Draw."])
    assert calls == [] and not (ws / ".record").exists() and not (tmp_path / "x.jsonl").exists()


# --- call, --args-file and the record -----------------------------------------------------


def test_a_call_is_recorded_with_its_arguments_and_whether_it_was_refused(
        mcpdraw, tmp_path, monkeypatch, capsys):
    calls = _fake_server(mcpdraw, monkeypatch)
    ws = str(tmp_path / "ws")
    args = '{"filename": "heroes/chest.aseprite", "width": 8, "height": 8}'
    assert mcpdraw.main(["--workspace", ws, "call", "chest", "create_sprite", args]) == 0
    assert calls == [("create_sprite", json.loads(args))]
    assert "create_sprite ok" in capsys.readouterr().out
    line = (tmp_path / "ws" / ".record" / "chest.jsonl").read_text(encoding="utf-8")
    assert json.loads(line) == {"name": "create_sprite", "input": json.loads(args),
                                "is_error": False}


def test_a_refused_call_is_recorded_as_refused_and_exits_1(
        mcpdraw, tmp_path, monkeypatch, capsys):
    _fake_server(mcpdraw, monkeypatch, error=True)
    ws = str(tmp_path / "ws")
    assert mcpdraw.main(["--workspace", ws, "call", "chest", "draw_line", "{}"]) == 1
    assert "recorded as refused" in capsys.readouterr().err
    record = json.loads((tmp_path / "ws" / ".record" / "chest.jsonl").read_text("utf-8"))
    assert record["is_error"] is True


def test_args_file_is_read_from_a_file_and_from_stdin(mcpdraw, tmp_path, monkeypatch):
    calls = _fake_server(mcpdraw, monkeypatch)
    ws = str(tmp_path / "ws")
    args_file = tmp_path / "args.json"
    args_file.write_text(json.dumps({"filename": "heroes/a.aseprite", "x": 1}), encoding="utf-8")
    assert mcpdraw.main(["--workspace", ws, "call", "a", "draw_line",
                         "--args-file", str(args_file)]) == 0
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(read=lambda: '{"y": 2}'))
    assert mcpdraw.main(["--workspace", ws, "call", "a", "draw_line", "--args-file", "-"]) == 0
    assert calls == [("draw_line", {"filename": "heroes/a.aseprite", "x": 1}),
                     ("draw_line", {"y": 2})]


def test_arguments_that_are_not_a_json_object_are_refused_before_any_call(
        mcpdraw, tmp_path, monkeypatch):
    calls = _fake_server(mcpdraw, monkeypatch)
    ws = str(tmp_path / "ws")
    for bad in ("not json", "[1, 2]"):
        with pytest.raises(SystemExit, match="mcpdraw"):
            mcpdraw.main(["--workspace", ws, "call", "a", "draw_line", bad])
    assert calls == [] and not (tmp_path / "ws" / ".record").exists()


def test_an_image_in_the_result_is_saved_and_named(mcpdraw, tmp_path, monkeypatch, capsys):
    import base64

    png = base64.b64encode(b"\x89PNG not really").decode()
    _fake_server(mcpdraw, monkeypatch, images=(png, png))
    ws = tmp_path / "ws"
    assert mcpdraw.main(["--workspace", str(ws), "call", "a", "draw_line", "{}"]) == 0
    assert (ws / ".views" / "a-1.png").read_bytes() == b"\x89PNG not really"
    assert (ws / ".views" / "a-2.png").is_file()
    assert capsys.readouterr().out.count("VIEW ") == 2


def test_views_are_numbered_on_from_the_last_call_and_per_piece(
        mcpdraw, tmp_path, monkeypatch, capsys):
    import base64

    ws = tmp_path / "ws"
    for n, piece in enumerate(("a", "a", "b"), 1):
        _fake_server(mcpdraw, monkeypatch, images=(base64.b64encode(f"view {n}".encode()).decode(),))
        assert mcpdraw.main(["--workspace", str(ws), "call", piece, "draw_line", "{}"]) == 0
    views = ws / ".views"
    assert (views / "a-1.png").read_bytes() == b"view 1"        # not overwritten by call 2
    assert (views / "a-2.png").read_bytes() == b"view 2"
    assert (views / "b-1.png").read_bytes() == b"view 3"
    assert f"VIEW {views / 'b-1.png'}" in capsys.readouterr().out


def test_list_and_schema_read_the_tool_table(mcpdraw, tmp_path, monkeypatch, capsys):
    _fake_server(mcpdraw, monkeypatch)
    ws = str(tmp_path / "ws")
    assert mcpdraw.main(["--workspace", ws, "list"]) == 0
    assert "draw_line: draw_line does a thing." in capsys.readouterr().out
    assert mcpdraw.main(["--workspace", ws, "schema", "draw_line"]) == 0
    assert '"type": "object"' in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no tool"):
        mcpdraw.main(["--workspace", ws, "schema", "draw_lines"])


def test_a_field_is_read_by_either_spelling(mcpdraw):
    snake = types.SimpleNamespace(is_error=True)
    camel = types.SimpleNamespace(isError=True)
    assert mcpdraw.field(snake, "is_error", "isError") is True
    assert mcpdraw.field(camel, "is_error", "isError") is True
    assert mcpdraw.field(types.SimpleNamespace(), "is_error", "isError") is None


# --- extract ------------------------------------------------------------------------------


def _record(ws: Path, piece: str, rows: list[dict], prompt: str | None = "Draw a thing.") -> None:
    (ws / ".record").mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r) + "\n" for r in rows)
    (ws / ".record" / f"{piece}.jsonl").write_text(text, encoding="utf-8")
    if prompt is not None:
        (ws / ".record" / f"{piece}.prompt.txt").write_text(prompt, encoding="utf-8")


def _row(name, filename="heroes/chest.aseprite", error=False, **more):
    return {"name": name, "input": {"filename": filename, **more}, "is_error": error}


def test_extract_keeps_the_writes_to_the_piece_and_marks_the_refused(
        mcpdraw, tmp_path, monkeypatch):
    _fake_server(mcpdraw, monkeypatch)
    ws = tmp_path / "ws"
    _record(ws, "chest", [
        _row("create_sprite", width=8, height=8),
        _row("get_sprite_info"),                                   # read-only: dropped
        _row("draw_line", error=True, x1=0),                       # refused: kept, marked
        _row("export_png", out="x.png"),                           # an export: dropped
        _row("draw_line", filename="heroes/other.aseprite"),       # another file: dropped
        {"name": "draw_line", "input": {"color": "#fff"}, "is_error": False},   # no file
        _row("draw_line", x1=1),
    ])
    out = tmp_path / "chest.json"
    assert mcpdraw.main(["--workspace", str(ws), "extract", "chest", "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["piece"] == "chest" and data["file"] == "heroes/chest.aseprite"
    assert data["prompt"] == "Draw a thing."
    assert [c["name"] for c in data["calls"]] == ["create_sprite", "draw_line", "draw_line"]
    assert [c.get("refused", False) for c in data["calls"]] == [False, True, False]
    assert all(set(c) <= {"name", "input", "refused"} for c in data["calls"])
    assert "\r" not in out.read_text(encoding="utf-8")


def test_extract_refuses_a_machines_path_in_the_calls(mcpdraw, tmp_path, monkeypatch):
    _fake_server(mcpdraw, monkeypatch)
    ws = tmp_path / "ws"
    for path in ("C:\\Users\\someone\\x.png", "/home/someone/x.png", "/Users/someone/x.png",
                 "\\\\server\\share", "D:/art/x.png", "d:/x", "~/x.png", "~\\x.png",
                 "//server/share/x.png", "%USERPROFILE%\\x.png", "%APPDATA%/x"):
        _record(ws, "chest", [_row("create_sprite", note=path)])
        with pytest.raises(SystemExit, match="absolute path"):
            mcpdraw.main(["--workspace", str(ws), "extract", "chest"])
    assert not (ws / ".record" / "chest.json").exists()


def test_clean_lets_relative_paths_and_urls_through(mcpdraw):
    for text in ("heroes/chest.aseprite", "out/a.png", "see https://example.org/a",
                 "50% of 20%", "a~b", "ratio 3:4"):
        mcpdraw.clean(json.dumps({"note": text}), "chest")


def test_extract_refuses_the_user_name(mcpdraw, tmp_path, monkeypatch):
    _fake_server(mcpdraw, monkeypatch)
    monkeypatch.setenv("USERNAME", "zebediah")
    monkeypatch.setattr(mcpdraw.getpass, "getuser", lambda: "zebediah")
    ws = tmp_path / "ws"
    _record(ws, "chest", [_row("create_sprite", note="made by Zebediah")])
    with pytest.raises(SystemExit, match="user name"):
        mcpdraw.main(["--workspace", str(ws), "extract", "chest"])


def test_extract_needs_a_record_and_a_prompt(mcpdraw, tmp_path, monkeypatch):
    _fake_server(mcpdraw, monkeypatch)
    ws = tmp_path / "ws"
    with pytest.raises(SystemExit, match="nothing recorded"):
        mcpdraw.main(["--workspace", str(ws), "extract", "chest"])
    _record(ws, "chest", [_row("create_sprite")], prompt=None)
    with pytest.raises(SystemExit, match="no prompt"):
        mcpdraw.main(["--workspace", str(ws), "extract", "chest"])
    assert mcpdraw.main(["--workspace", str(ws), "extract", "chest", "--prompt", "Draw."]) == 0
    assert json.loads((ws / ".record" / "chest.json").read_text("utf-8"))["prompt"] == "Draw."


def test_prompt_is_saved_for_extract(mcpdraw, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    args = types.SimpleNamespace(piece="chest", text="Hello.")
    assert asyncio.run(mcpdraw.cmd_prompt(args, ws)) == 0
    assert (ws / ".record" / "chest.prompt.txt").read_text(encoding="utf-8") == "Hello."


# --- the data and the stats that ship ------------------------------------------------------


def test_the_shipped_data_is_clean_and_in_the_replay_shape():
    mcpdraw = _load("mcpdraw_for_data", MCP_DIR / "mcpdraw.py")
    files = sorted((MCP_DIR / "data").glob("*.json"))
    assert len(files) == 9
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "\r" not in text and "\u2014" not in text, path.name
        mcpdraw.clean(text, path.name)                  # no machine path, no user name
        data = json.loads(text)
        assert data["piece"] == path.stem and data["file"] == f"heroes/{path.stem}.aseprite"
        assert data["prompt"].strip() and data["calls"]
        assert data["calls"][0]["name"] == "create_sprite"
        for call in data["calls"]:
            assert set(call) <= {"name", "input", "refused"}
            assert call["input"]["filename"] == data["file"]


@pytest.fixture(scope="module")
def stats():
    return _load("mcp_stats_under_test", MCP_DIR / "stats.py")


def test_the_stats_file_is_a_recount_of_the_records(stats):
    assert stats.check() == []
    assert stats.main(["--check"]) == 0
    rows = json.loads(stats.STATS.read_text(encoding="utf-8"))["pieces"]
    assert list(rows) == list(stats.SELF_REPORTED)
    for piece, row in rows.items():
        record = stats.record(piece)
        assert row["calls"] == len(record) and row["refused"] == sum(r["is_error"] for r in record)
        assert sum(row["tools"].values()) == row["calls"] - row["refused"]


def test_each_data_file_is_the_ordered_subsequence_of_its_record_that_extract_keeps(stats):
    """The data file is what `extract` writes from the record: the same calls, in the same
    order, with the same arguments, the refused ones marked; and nothing that is not in the
    record."""
    for piece in stats.SELF_REPORTED:
        data = json.loads((MCP_DIR / "data" / f"{piece}.json").read_text(encoding="utf-8"))
        assert data["calls"] == stats.kept(piece), piece
        rows = iter(stats.record(piece))
        for call in data["calls"]:                          # a subsequence, in order
            row = next((r for r in rows if r["name"] == call["name"]
                        and r["input"] == call["input"]), None)
            assert row is not None, (piece, call["name"])
            assert row["is_error"] is call.get("refused", False), (piece, call["name"])
        prompt = (MCP_DIR / "records" / f"{piece}.prompt.txt").read_text(encoding="utf-8")
        assert data["prompt"] == prompt.strip(), piece


def test_the_shipped_records_are_clean(stats):
    mcpdraw = _load("mcpdraw_for_records", MCP_DIR / "mcpdraw.py")
    files = sorted((MCP_DIR / "records").iterdir())
    assert sorted(p.name for p in files) == sorted(
        [f"{p}.jsonl" for p in stats.SELF_REPORTED] + [f"{p}.prompt.txt" for p in stats.SELF_REPORTED])
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert text.isascii() and "\r" not in text, path.name
        mcpdraw.clean(json.dumps(text), path.name)
        if path.suffix == ".jsonl":
            for line in text.splitlines():
                assert set(json.loads(line)) == {"name", "input", "is_error"}, path.name


def _stats_with(stats, tmp_path, monkeypatch, change):
    data = json.loads(stats.STATS.read_text(encoding="utf-8"))
    change(data["pieces"])
    changed = tmp_path / "stats.json"
    changed.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(stats, "STATS", changed)
    return stats.check()


@pytest.mark.parametrize(("change", "expected"), [
    (lambda p: p["chest"].update(calls=p["chest"]["calls"] + 1), "chest.calls"),
    (lambda p: p["chest"].update(refused=3), "chest.refused"),
    (lambda p: p["knight"].update(drawing_calls=30), "knight.drawing_calls"),
    (lambda p: p["potion"].update(refused_kept=0), "potion.refused_kept"),
    (lambda p: p["dungeon"]["tools"].update(add_tile=8), "dungeon.tools"),
    (lambda p: p["dungeon"]["tools"].update(shade_region_by_light=1), "dungeon.tools"),
    (lambda p: p["chest"]["tools"].pop("specular_highlight"), "chest.tools"),
    (lambda p: p["potion_fable"].update(model="Opus 5.5"), "potion_fable.model"),
    (lambda p: p["potion"].update(minutes=9.9), "potion.minutes"),
    (lambda p: p["mage_fable"].update(approximate=False), "mage_fable.approximate"),
    (lambda p: p["chest"].update(extra=1), "chest.extra"),
    (lambda p: p.pop("potion_sonnet"), "the pieces in stats.json"),
    (lambda p: p.update(extra_piece=dict(p["chest"])), "the pieces in stats.json"),
    (lambda p: p.update({"chest": p.pop("chest")}), "the pieces in stats.json"),   # order
])
def test_the_stats_check_notices_each_kind_of_change(stats, tmp_path, monkeypatch, change,
                                                     expected):
    problems = _stats_with(stats, tmp_path, monkeypatch, change)
    assert any(p.startswith(expected) for p in problems), problems
    assert stats.main(["--check"]) == 1


def test_the_stats_check_notices_a_changed_note(stats, tmp_path, monkeypatch):
    data = json.loads(stats.STATS.read_text(encoding="utf-8"))
    data["note"] = "typed by hand"
    (tmp_path / "stats.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(stats, "STATS", tmp_path / "stats.json")
    assert stats.check() == ["note: stats.json has another note"]


def _data_copy(stats, tmp_path, monkeypatch, piece, change):
    import shutil

    shutil.copytree(stats.DATA, tmp_path / "data")
    path = tmp_path / "data" / f"{piece}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(stats, "DATA", tmp_path / "data")
    return stats.check()


@pytest.mark.parametrize("change", [
    lambda d: d["calls"].pop(3),                                           # a call dropped
    lambda d: d["calls"].insert(4, d["calls"][3]),                         # one added
    lambda d: d["calls"].insert(2, d["calls"].pop(3)),                     # two swapped
    lambda d: d["calls"][3]["input"].update(x=99),                         # an argument
    lambda d: next(c for c in d["calls"] if c.get("refused")).pop("refused"),  # unmarked
], ids=["dropped", "added", "reordered", "argument", "unmarked"])
def test_the_stats_check_notices_a_data_file_that_is_not_its_record(
        stats, tmp_path, monkeypatch, change):
    problems = _data_copy(stats, tmp_path, monkeypatch, "chest", change)
    assert problems == ["chest: data/chest.json is not the calls extract keeps from "
                        "records/chest.jsonl"]


def test_the_stats_check_notices_a_changed_prompt(stats, tmp_path, monkeypatch):
    problems = _data_copy(stats, tmp_path, monkeypatch, "potion",
                          lambda d: d.update(prompt=d["prompt"] + " Also a hat."))
    assert problems == ["potion: data/potion.json has another prompt than "
                        "records/potion.prompt.txt"]


def test_the_stats_check_notices_a_missing_record(stats, tmp_path, monkeypatch):
    import shutil

    shutil.copytree(stats.RECORDS, tmp_path / "records")
    (tmp_path / "records" / "knight.jsonl").unlink()
    monkeypatch.setattr(stats, "RECORDS", tmp_path / "records")
    problems = stats.check()
    assert problems and problems[0].startswith("records/*.jsonl is ")


def test_the_stats_are_built_from_a_record_folder(stats, tmp_path, monkeypatch):
    for piece in stats.SELF_REPORTED:
        target = f"heroes/{piece}.aseprite"
        lines = [{"name": "create_sprite", "input": {"filename": target}, "is_error": False},
                 {"name": "get_sprite_info", "input": {"filename": target}, "is_error": False},
                 {"name": "draw_line", "input": {"filename": target}, "is_error": True},
                 {"name": "draw_line", "input": {"filename": "heroes/x.aseprite"},
                  "is_error": False},
                 {"name": "export_png", "input": {"filename": target}, "is_error": False}]
        (tmp_path / f"{piece}.jsonl").write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    built = stats.build(tmp_path)
    chest = built["pieces"]["chest"]
    assert (chest["calls"], chest["refused"], chest["drawing_calls"], chest["refused_kept"]) \
        == (5, 1, 1, 1)
    assert chest["tools"] == {"create_sprite": 1, "draw_line": 1, "export_png": 1,
                              "get_sprite_info": 1}
    assert list(chest) == ["model", "calls", "refused", "drawing_calls", "refused_kept", "tools",
                           "minutes", "approximate"]
    assert chest["minutes"] == 5.7 and built["pieces"]["potion_sonnet"]["approximate"] is True
    monkeypatch.setattr(stats, "STATS", tmp_path / "out.json")
    assert stats.main(["--write", "--records", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "out.json").read_text("utf-8")) == built


def test_tools_are_listed_most_used_first_then_by_name(stats, tmp_path):
    rows = [("b", False), ("a", False), ("b", False), ("c", True), ("c", True), ("a", False),
            ("d", False)]
    (tmp_path / "chest.jsonl").write_text("".join(
        json.dumps({"name": n, "input": {}, "is_error": e}) + "\n" for n, e in rows),
        encoding="utf-8")
    assert list(stats.count("chest", tmp_path)["tools"].items()) == [("a", 2), ("b", 2), ("d", 1)]


def test_the_tool_table_is_generated_from_the_stats_file(stats, capsys):
    table = stats.tool_table()
    lines = table.splitlines()
    assert lines[0].startswith("| Piece | Model | Calls | Refused |")
    assert lines[2] == ("| chest | Opus 5.5 | 31 | 4 | `render_preview` 8, `draw_pixel_map` 6, "
                        "`generate_ramp` 3, `shade_region_by_light` 3, `get_pixels` 2, "
                        "`clear_layer` 1, `create_sprite` 1, `export_png` 1, "
                        "`outline_smart` 1, `specular_highlight` 1 |")
    assert len(lines) == 2 + len(stats.SELF_REPORTED)
    assert stats.main(["--tool-table"]) == 0
    assert capsys.readouterr().out == table


def test_the_readme_carries_the_generated_tool_table(stats):
    """The README's statement of which tools each piece used is the generated table, pasted
    from `stats.py --tool-table`, not typed."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert stats.tool_table() in readme


# --- replay.py --data and --prefix --------------------------------------------------------


def test_replay_defaults_are_the_studios(monkeypatch):
    replay = _load("replay_defaults", REPLAY)
    assert REPLAY.parent / "data" == replay.DATA and replay.PREFIX == "studio_"
    assert replay.PIECES == replay.STUDIO_PIECES and len(replay.PIECES) == 9
    assert {p.stem for p in replay.DATA.glob("*.json")} == set(replay.PIECES)


def _stub_replay(replay, monkeypatch, tmp_path, seen):
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path / "base"))
    # replay.main removes this from the process environment; put it back after the test.
    monkeypatch.setenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", os.environ.get("ASEPRITE_MCP_ALLOW_ABSOLUTE", ""))
    monkeypatch.setattr(replay, "replay", lambda piece: seen.setdefault("replayed", []).append(piece)
                        or [])

    def write_image(piece, out):
        seen.setdefault("images", []).append(f"{replay.PREFIX}{piece}")
        return out / f"{replay.PREFIX}{piece}.png"

    monkeypatch.setattr(replay, "write_image", write_image)


def test_replay_takes_another_data_folder_and_prefix(monkeypatch, tmp_path):
    replay = _load("replay_other", REPLAY)
    data = tmp_path / "data"
    data.mkdir()
    for piece in ("alpha", "beta"):
        (data / f"{piece}.json").write_text(
            json.dumps({"piece": piece, "calls": [], "prompt": "p"}), encoding="utf-8")
    seen: dict = {}
    _stub_replay(replay, monkeypatch, tmp_path, seen)
    monkeypatch.setattr(sys, "argv", ["replay.py", "--all", "--data", str(data),
                                      "--prefix", "mcp_", "--out", str(tmp_path / "out")])
    assert replay.main() == 0
    assert seen["replayed"] == ["alpha", "beta"] and seen["images"] == ["mcp_alpha", "mcp_beta"]
    assert data.resolve() == replay.DATA


def test_replay_without_the_options_still_replays_the_studio_set(monkeypatch, tmp_path):
    replay = _load("replay_studio", REPLAY)
    data_files = {p.stem for p in (REPLAY.parent / "data").glob("*.json")}
    seen: dict = {}
    _stub_replay(replay, monkeypatch, tmp_path, seen)
    monkeypatch.setattr(replay, "load", lambda piece: {"calls": []})
    monkeypatch.setattr(sys, "argv", ["replay.py", "--all", "--out", str(tmp_path / "out")])
    assert replay.main() == 0
    assert set(seen["replayed"]) == data_files
    assert all(name.startswith("studio_") for name in seen["images"])


def test_replay_names_only_the_pieces_of_the_data_folder(monkeypatch, tmp_path, capsys):
    replay = _load("replay_unknown", REPLAY)
    data = tmp_path / "data"
    data.mkdir()
    (data / "alpha.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["replay.py", "chest", "--data", str(data)])
    with pytest.raises(SystemExit) as stop:
        replay.main()
    assert stop.value.code == 2
    assert "alpha" in capsys.readouterr().err


def test_the_readme_and_the_costs_page_show_the_numbers_in_the_stats_file():
    """The labels under the README's pictures and the costs page's rows are typed text; the
    numbers in them are the stats file's, which a test holds to the data files."""
    stats = json.loads((MCP_DIR / "stats.json").read_text(encoding="utf-8"))["pieces"]
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    costs = (REPO / "docs" / "STUDIO_COSTS.md").read_text(encoding="utf-8")
    for piece, row in stats.items():
        minutes = f"{row['minutes']:g} min"
        minutes = f"about {minutes}" if row["approximate"] else minutes
        assert f"<sub>{row['model']}, {row['calls']} calls, {minutes}</sub>" in readme, piece
        assert f"| {piece} | {row['model']} |" in costs, piece
        assert f"| {row['calls']} | {minutes} |" in costs, piece
        assert f"docs/assets/showcase/mcp_{piece}." in readme, piece


def test_replay_names_the_image_with_the_prefix(monkeypatch, tmp_path):
    """write_image itself, with the sprite read and the export stood in for: the image the
    README shows is <prefix><piece>, a PNG for one frame and a GIF for more."""
    from aseprite_mcp.core import config
    from aseprite_mcp.tools import export

    replay = _load("replay_image", REPLAY)
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setattr(replay, "PREFIX", "mcp_")
    frames = {"alpha": 1, "beta": 4}
    monkeypatch.setattr(replay, "info", lambda name: {"height": 32,
                                                      "frameCount": frames[Path(name).stem]})

    def made(name, out, **kwargs):
        config.resolve(out).parent.mkdir(parents=True, exist_ok=True)
        config.resolve(out).write_bytes(f"{name} {kwargs['scale']}".encode())

    monkeypatch.setattr(export, "export_png", made)
    monkeypatch.setattr(export, "export_gif", made)
    out = tmp_path / "out"
    assert replay.write_image("alpha", out) == out / "mcp_alpha.png"
    assert replay.write_image("beta", out) == out / "mcp_beta.gif"
    assert (out / "mcp_alpha.png").read_bytes() == b"heroes/alpha.aseprite 6"
    assert sorted(p.name for p in out.iterdir()) == ["mcp_alpha.png", "mcp_beta.gif"]


def test_replay_refuses_a_path_outside_its_workspace_even_when_absolute_paths_are_allowed(
        monkeypatch, tmp_path):
    """A data file is replayed with relative paths only: ASEPRITE_MCP_ALLOW_ABSOLUTE in the
    caller's environment does not let a call in it write outside the piece's workspace."""
    replay = _load("replay_escape", REPLAY)
    data = tmp_path / "data"
    data.mkdir()
    call = {"name": "save_sprite_as",
            "input": {"filename": "heroes/evil.aseprite", "new_filename": "../../x.aseprite"}}
    (data / "evil.json").write_text(json.dumps({"piece": "evil", "calls": [call]}),
                                    encoding="utf-8")
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path / "base"))
    monkeypatch.setenv("ASEPRITE_MCP_ALLOW_ABSOLUTE", "1")
    monkeypatch.setattr(sys, "argv", ["replay.py", "--all", "--data", str(data)])
    with pytest.raises(SystemExit, match="escapes the workspace"):
        replay.main()
    assert "ASEPRITE_MCP_ALLOW_ABSOLUTE" not in os.environ
    assert not (tmp_path / "x.aseprite").exists()
