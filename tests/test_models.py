"""Pure-Python tests for the typed value models: no Aseprite (always run)."""

import shutil
import subprocess
from functools import partial

import pytest

from aseprite_mcp.core.errors import ValidationFailed
from aseprite_mcp.core.models import (
    FRAME_GUARD_LUA,
    ColorSpec,
    FrameRange,
    FrameRef,
    LayerRef,
    Pixel,
    Point,
    Rect,
    Size,
    SpritePath,
)
from aseprite_mcp.tools.common import parse_color


# ---------------------------------------------------------------- geometry
def test_point_and_size():
    assert Point.of("3", 4) == Point(3, 4)
    assert Size.of(16, 16) == Size(16, 16)
    with pytest.raises(ValueError):
        Size.of(0, 5)


def test_rect():
    r = Rect.of(2, 3, 10, 6)
    assert (r.x, r.y, r.width, r.height) == (2, 3, 10, 6)
    assert r.right == 12 and r.bottom == 9 and r.area == 60


# ---------------------------------------------------------------- colour
def test_colorspec_parse_forms():
    assert ColorSpec.parse("#ff0000").as_dict() == {"r": 255, "g": 0, "b": 0, "a": 255}
    assert ColorSpec.parse("#ff000080").as_dict()["a"] == 128
    assert ColorSpec.parse("#f00").as_dict() == {"r": 255, "g": 0, "b": 0, "a": 255}
    assert ColorSpec.parse("255,0,0").as_dict() == {"r": 255, "g": 0, "b": 0, "a": 255}
    assert ColorSpec.parse("red").as_dict()["r"] == 255
    assert ColorSpec.parse("transparent").as_dict()["a"] == 0
    assert ColorSpec.parse("index:5").as_dict() == {"index": 5}


def test_colorspec_invalid():
    for bad in ("notacolor", "#zz", "1,2", None):
        with pytest.raises(ValueError):
            ColorSpec.parse(bad)


def test_parse_color_delegates_to_colorspec():
    # The long-standing common.parse_color must behave identically via ColorSpec.
    for spec in ("#ff0000", "#1d2b53ff", "10,20,30,40", "blue", "index:7", "#abc"):
        assert parse_color(spec) == ColorSpec.parse(spec).as_dict()


# ---------------------------------------------------------------- references
def test_layer_ref():
    assert LayerRef.of("body").value == "body"
    assert LayerRef.of(2).value == 2
    assert LayerRef.of(None).value is None


def test_frame_ref_and_range():
    assert FrameRef.of(3).number == 3
    with pytest.raises(ValueError):
        FrameRef.of(0)
    fr = FrameRange.of(4, 1)  # normalizes start <= end
    assert (fr.start, fr.end, fr.count) == (1, 4, 4)


def test_pixel():
    assert Pixel.of(1, 2).as_dict() == {"x": 1, "y": 2}  # colour optional
    p = Pixel.of(3, 4, "#ff0000")
    assert p.as_dict() == {"x": 3, "y": 4, "c": {"r": 255, "g": 0, "b": 0, "a": 255}}
    assert Pixel.of(0, 0, ColorSpec.parse("index:2")).as_dict()["c"] == {"index": 2}


def test_sprite_path_lua():
    assert SpritePath("C:\\a\\b.aseprite").lua() == "C:/a/b.aseprite"
    assert SpritePath("rel/x.png").lua() == "rel/x.png"


# ------------------------------------------------- frame arguments (issue #61)
def test_frame_arg_returns_the_int():
    assert FrameRef.arg("frame", 3) == 3
    assert FrameRef.arg("frame", "4") == 4  # the Lua/JSON boundary hands over strings


def test_frame_arg_rejects_below_one_with_a_typed_error():
    # Tools reach this directly from caller arguments, so it must land inside the
    # typed hierarchy (issue #60) rather than raising a bare ValueError.
    for bad in (0, -5):
        with pytest.raises(ValidationFailed, match="1-based frame number"):
            FrameRef.arg("frame", bad)


def test_frame_arg_names_the_argument_it_rejected():
    with pytest.raises(ValidationFailed, match="from_frame"):
        FrameRef.arg("from_frame", 0)


def test_frame_arg_rejects_a_non_number():
    with pytest.raises(ValidationFailed):
        FrameRef.arg("frame", "last")


def test_frame_guard_lua_defines_require_frame_and_names_the_range():
    # The upper bound needs the open sprite, so it is enforced in Lua; the Python half
    # only covers `< 1`. Keep the two halves in the same file and assert the contract.
    assert "local function require_frame(spr, n, what)" in FRAME_GUARD_LUA
    assert "does not exist; the sprite has" in FRAME_GUARD_LUA
    # level 0 => no script position, so the temp script path never reaches the caller.
    assert FRAME_GUARD_LUA.count("#spr.frames .. \".\", 0)") == 1


def _run_lua(tmp_path, script: str) -> str:
    """Run a Lua chunk with the standalone interpreter and return its stdout."""
    if shutil.which("lua") is None:
        pytest.skip("needs a `lua` binary on PATH to run the generated guard")
    chunk = tmp_path / "guard.lua"
    chunk.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["lua", str(chunk)], capture_output=True, text=True, timeout=30, check=False
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _run_body(tmp_path, prelude: str, arg_lua: str, body: str, report: str) -> str:
    """Run a generated tool body inside pcall, after the frame guard and `prelude`.

    `report` is a Lua expression, joined to the outcome with `|`, that says what the
    body left behind (for example how many writes it made).
    """
    script = (
        FRAME_GUARD_LUA + prelude + "\nARG = " + arg_lua
        + "\nlocal ok, err = pcall(function()\n" + body + "\nend)\n"
        + "print(tostring(ok) .. '|' .. tostring(err) .. '|' .. " + report + ")\n"
    )
    return _run_lua(tmp_path, script)


# Stand-ins for the Aseprite API, enough to run a tool body up to its frame guard and,
# for stamp_file, through to the commit. `writes` records every change to the sprite.
_STAMP_STUBS = """
writes = { frame_sets = 0, commits = 0, saves = 0, mask_calls = 0 }
spr = { frames = { {}, {} }, colorMode = 0, selection = { isEmpty = true } }
src = { width = 4, height = 4, frames = { {}, {} } }
function open_sprite(_) return spr end
function find_layer(_, _) return { name = "L", isGroup = false } end
function get_draw_image(_, _, _) return { drawImage = function() end } end
function commit_image(_, _, _, _) writes.commits = writes.commits + 1 end
function save_sprite(_) writes.saves = writes.saves + 1 end
app = { open = function(_) return src end, command = {
  MaskByColor = function(_) writes.mask_calls = writes.mask_calls + 1 end } }
Image = function(_) return { clear = function() end, drawSprite = function() end } end
ImageSpec = function(t) return t end
Point = function(x, y) return { x = x, y = y } end
blendmode_from = function(_) return 0 end
"""
STAMP_ARG = (
    "{ src = 'x', source = 's', layer = nil, frame = 1, source_frame = %d, "
    "x = 0, y = 0, opacity = 255, blend_mode = 'normal' }"
)


def test_select_by_color_and_stamp_file_refuse_a_missing_frame(monkeypatch, tmp_path):
    """select_by_color and stamp_file used to clamp an out-of-range frame into range and
    report ok, so a selection could be taken from the wrong frame and then scope every
    later edit. Both must refuse instead, with the same guard the other tools use.
    """
    from aseprite_mcp.tools import image, selection

    def captured(module, call):
        seen = {}

        def fake_run_lua(body, args):
            seen["body"] = body
            return {"ok": True}

        monkeypatch.setattr(module, "run_lua", fake_run_lua)
        call()
        return seen["body"]

    # Static contract first: the generated Lua must call the guard, not the old clamp.
    body = captured(
        selection,
        lambda: selection.select_by_color("r/sel_frame.aseprite", "#ff0000", frame=99),
    )
    assert "require_frame(spr, ARG.frame" in body, (
        "select_by_color clamps an out-of-range frame into range instead of refusing it"
    )
    assert "math.min(#spr.frames" not in body

    body = captured(
        image,
        lambda: image.stamp_file(
            "r/stamp_frame.aseprite", "r/stamp_src.png", 0, 0, source_frame=99
        ),
    )
    assert "require_frame(source, ARG.source_frame" in body, (
        "stamp_file clamps an out-of-range source_frame into range instead of refusing it"
    )
    assert "if sframe > #source.frames" not in body

    # Behaviour: run the generated guard in Lua. Frames below 1 and above the count are
    # refused with the export_png message, and the sprite is not written to.
    # Each source kind is passed as the file the tool opens; the guard itself does not
    # depend on the format. Real .aseprite/.png/.gif opens need Aseprite (editor tier).
    select_prelude = """
spr = { frames = { {}, {} }, selection = { isEmpty = true } }
function open_sprite(_) return spr end
app = { command = { MaskByColor = function() end } }
"""
    select_report = (
        'tostring(app.frame) .. "|" .. tostring(app.layer) .. "|" '
        '.. tostring(spr.selection.isEmpty)'
    )
    for kind in ("a.aseprite", "b.png", "c.gif"):
        for bad in (0, -3, 99):
            body = captured(
                selection,
                partial(selection.select_by_color, f"r/{kind}", "#ff0000", frame=bad),
            )
            out = _run_body(tmp_path, select_prelude, f"{{ src = 'x', frame = {bad} }}",
                            body, select_report)
            ok, msg, frame_set, layer_set, sel = out.split("|")
            assert ok == "false", out
            assert f"frame {bad} does not exist; the sprite has 2 frame(s), numbered 1-2." in msg
            assert (frame_set, layer_set, sel) == ("nil", "nil", "true"), (
                "select_by_color touched the sprite or selection on a refused frame"
            )

            body = captured(
                image,
                partial(image.stamp_file, f"r/{kind}", f"r/stamp_{kind}", 0, 0,
                        source_frame=bad),
            )
            out = _run_body(tmp_path, _STAMP_STUBS, STAMP_ARG % bad, body,
                            'writes.commits .. "|" .. writes.saves')
            ok, msg, commits, saves = out.split("|")
            assert ok == "false", out
            assert f"frame {bad} does not exist; the sprite has 2 frame(s), numbered 1-2." in msg
            assert (commits, saves) == ("0", "0"), (
                "stamp_file wrote to the sprite on a refused source frame"
            )

    # Positive control: a frame that exists is accepted, so the harness really runs the
    # body and the refusals above are not an artefact of a broken stub.
    body = captured(
        image,
        partial(image.stamp_file, "r/ok.aseprite", "r/ok.png", 0, 0, source_frame=2),
    )
    out = _run_body(tmp_path, _STAMP_STUBS, STAMP_ARG % 2, body,
                    'writes.commits .. "|" .. writes.saves')
    assert out == "true|nil|1|1", out
