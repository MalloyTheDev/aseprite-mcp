"""render_preview's views: the frame in colour, in value, as a silhouette and at 1x.

An agent judging its own pixel art can only make the checks it is shown. Shown the
colour image alone, the death knight read as detailed armour; its silhouette is a black
bell with ears, its cape the same grey as its plate, which is what assess_sprite's
"fused masses" and "1.2:1 keyline" readings were saying in numbers. The views show
that at a glance, from the same single launch.

The sheet is assembled in Python from one 1x render, so everything but the end-to-end
check is `pure`: these tests build the render with Pillow and read the sheet back.
"""

from __future__ import annotations

import io
import pathlib

import pytest
from PIL import Image as PILImage

from aseprite_mcp.core import quality
from aseprite_mcp.core.errors import ValidationFailed
from aseprite_mcp.core.limits import MAX_PREVIEW_EDGE
from aseprite_mcp.tools import drawing, inspect, sprite

YELLOW, BLUE, RED_HALF = (255, 255, 0, 255), (0, 0, 255, 255), (255, 0, 0, 128)
SCALE, SIZE = 4, 16
# Where the panels start, from the module's own layout constants: with a 16 px frame
# at 4x every scaled panel is 64 px, wider than its label, so the columns are uniform.
GAP, TOP = inspect._SHEET_GAP, inspect._SHEET_GAP + inspect._LABEL_H
ORIGIN = {"color": GAP, "value": GAP + 64 + GAP, "silhouette": GAP + 2 * (64 + GAP),
          "actual": GAP + 3 * (64 + GAP)}


def _png(size: tuple[int, int] = (SIZE, SIZE), pixels: dict | None = None) -> bytes:
    img = PILImage.new("RGBA", size, (0, 0, 0, 0))
    for (x, y), colour in (pixels or {}).items():
        img.putpixel((x, y), colour)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _sheet(views=("color", "value", "silhouette", "actual")) -> PILImage.Image:
    png = _png(pixels={(0, 0): YELLOW, (1, 0): BLUE, (3, 0): RED_HALF})
    return PILImage.open(io.BytesIO(inspect._views_sheet(png, list(views), SCALE))).convert("RGB")


def _at(sheet: PILImage.Image, view: str, x: int, y: int) -> tuple[int, int, int]:
    k = 1 if view == "actual" else SCALE
    return sheet.getpixel((ORIGIN[view] + x * k + k // 2, TOP + y * k + k // 2))


@pytest.fixture
def no_launch(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("Aseprite was launched for views that are refused")
    monkeypatch.setattr(inspect, "run_cli", refuse)


@pytest.mark.pure
@pytest.mark.parametrize("views, match", [
    ([], "views is empty"),
    (["colour"], r"views has \['colour'\]"),
    (["value", "value"], "names a view twice"),
])
def test_bad_views_are_refused_before_launch(no_launch, views, match):
    with pytest.raises(ValidationFailed, match=match):
        inspect.render_preview("pv/x.aseprite", views=views)


@pytest.mark.pure
def test_each_panel_shows_what_it_says():
    sheet = _sheet()
    assert _at(sheet, "color", 0, 0) == YELLOW[:3]
    assert _at(sheet, "silhouette", 0, 0) == (0, 0, 0)
    assert _at(sheet, "silhouette", 3, 0) == (0, 0, 0), "a translucent pixel is drawn"
    assert _at(sheet, "silhouette", 2, 0) == (255, 255, 255)
    assert _at(sheet, "actual", 0, 0) == YELLOW[:3]
    assert _at(sheet, "actual", 1, 0) == BLUE[:3]


@pytest.mark.pure
def test_value_is_luminance_not_hls_lightness():
    """HLS lightness calls pure yellow and pure blue equally light (both 0.5); their
    relative luminances are 0.93 and 0.07. A value view built on HLS would show them as
    one grey, which is the error the view exists to catch."""
    sheet = _sheet()
    yellow, blue = _at(sheet, "value", 0, 0), _at(sheet, "value", 1, 0)
    assert len(set(yellow)) == 1 and len(set(blue)) == 1, "value panels are grey"
    assert yellow[0] == inspect._grey(quality.luminance(YELLOW))
    assert yellow[0] - blue[0] > 150


@pytest.mark.pure
def test_transparency_shows_as_a_checkerboard_not_as_grey():
    sheet = _sheet()
    assert _at(sheet, "color", 2, 0) in {c[:3] for c in inspect._CHECKER}
    assert _at(sheet, "value", 2, 0) in {c[:3] for c in inspect._CHECKER}


@pytest.mark.pure
def test_a_large_frame_is_shown_at_a_scale_that_fits():
    png = _png((600, 600), {(0, 0): YELLOW})
    sheet = PILImage.open(io.BytesIO(
        inspect._views_sheet(png, ["color", "value", "silhouette"], 8)))
    assert max(sheet.size) <= MAX_PREVIEW_EDGE


@pytest.mark.pure
def test_a_sheet_that_cannot_fit_at_1x_is_refused_not_shrunk():
    png = _png((900, 900), {(0, 0): YELLOW})
    with pytest.raises(ValidationFailed, match="Ask for fewer views"):
        inspect._views_sheet(png, ["color", "value", "silhouette"], 8)


def test_render_preview_returns_the_sheet_from_one_render():
    name = "pv/square.aseprite"
    sprite.create_sprite(name, SIZE, SIZE, overwrite=True)
    drawing.draw_rectangle(name, 4, 4, 8, 8, "#4060c0", filled=True)
    plain = PILImage.open(io.BytesIO(inspect.render_preview(name, scale=SCALE).data))
    sheet = PILImage.open(io.BytesIO(
        inspect.render_preview(name, scale=SCALE, views=["color", "silhouette"]).data))
    assert plain.size == (SIZE * SCALE, SIZE * SCALE), "no views is the colour image alone"
    assert sheet.size == (3 * GAP + 2 * SIZE * SCALE, TOP + GAP + SIZE * SCALE)
    second_panel = GAP + SIZE * SCALE + GAP
    assert sheet.convert("RGB").getpixel((second_panel + 30, TOP + 30)) == (0, 0, 0)
    assert sheet.convert("RGB").getpixel((second_panel + 2, TOP + 2)) == (255, 255, 255)


# ---------------------------------------------------------------- several frames, one image
@pytest.mark.pure
@pytest.mark.parametrize("frames, match", [
    ([], "frames is empty"),
    (list(range(1, 18)), "at most 16"),
    ([0, 1], "whole frame numbers from 1"),
    ([1, True], "whole frame numbers from 1"),
])
def test_bad_frame_lists_are_refused_before_launch(monkeypatch, frames, match):
    monkeypatch.setattr(inspect, "run_lua", lambda *a, **k: pytest.fail("Aseprite was launched"))
    with pytest.raises(ValidationFailed, match=match):
        inspect.render_preview("pv/x.aseprite", frames=frames)


@pytest.mark.pure
def test_frames_are_columns_and_views_are_rows():
    frame = PILImage.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    frame.putpixel((0, 0), YELLOW)
    other = PILImage.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    other.putpixel((1, 0), BLUE)
    sheet = PILImage.open(io.BytesIO(inspect._grid_sheet(
        [1, 3], [frame, other], ["color", "silhouette"], SCALE))).convert("RGB")
    cell = SIZE * SCALE
    column = (sheet.width - 3 * GAP) // 2      # at least the panel, wider for a long label
    assert column >= cell and sheet.height == 3 * GAP + 2 * (inspect._LABEL_H + cell)
    assert sheet.getpixel((GAP + 1, TOP + 1)) == YELLOW[:3]
    assert sheet.getpixel((2 * GAP + column + SCALE + 1, TOP + 1)) == BLUE[:3]
    second_row = TOP + cell + GAP + inspect._LABEL_H
    assert sheet.getpixel((GAP + 1, second_row + 1)) == (0, 0, 0)


@pytest.mark.pure
def test_a_strip_too_large_even_at_1x_is_refused_from_the_header_before_launch(monkeypatch, tmp_path):
    """16 frames of a 4096 px sprite were all rendered (about a gigabyte) before the sheet
    was found too large; the header says so first."""
    from aseprite_mcp.core import asefile

    monkeypatch.setattr(inspect, "resolve_path", lambda _name: tmp_path / "big.aseprite")
    (tmp_path / "big.aseprite").write_bytes(b"")
    monkeypatch.setattr(asefile, "read_header",
                        lambda _p: asefile.AseHeader(width=4096, height=4096, frames=16))
    monkeypatch.setattr(inspect, "run_lua", lambda *a, **k: pytest.fail("Aseprite was launched"))
    monkeypatch.setattr(inspect, "run_cli", lambda *a, **k: pytest.fail("Aseprite was launched"))
    with pytest.raises(ValidationFailed, match="even at 1x"):
        inspect.render_preview("big.aseprite", frames=list(range(1, 17)))
    monkeypatch.setattr(asefile, "read_header",
                        lambda _p: asefile.AseHeader(width=1200, height=40, frames=2))
    with pytest.raises(ValidationFailed, match="2 frames of 1200x40"):
        inspect.render_preview("big.aseprite", frames=[1, 2])


@pytest.mark.pure
def test_one_frame_in_frames_takes_the_single_frame_route(monkeypatch, tmp_path):
    """A list of one frame is shown as `frame=` shows it, so an oversized frame comes
    back at 1x as it does there instead of being refused as a strip."""
    from aseprite_mcp.core import asefile

    monkeypatch.setattr(inspect, "resolve_path", lambda _name: tmp_path / "big.aseprite")
    (tmp_path / "big.aseprite").write_bytes(b"")
    monkeypatch.setattr(asefile, "read_header",
                        lambda _p: asefile.AseHeader(width=4096, height=4096, frames=3))
    monkeypatch.setattr(inspect, "run_lua", lambda *a, **k: pytest.fail("not a strip"))
    seen = []

    def cli(args):
        seen.append(args)
        out = args[args.index("--save-as") + 1]
        PILImage.new("RGBA", (2, 2)).save(out)

    monkeypatch.setattr(inspect, "run_cli", cli)
    inspect.render_preview("big.aseprite", frames=[2], scale=8)
    assert seen[0][seen[0].index("--frame-range") + 1] == "1,1"
    assert seen[0][seen[0].index("--scale") + 1] == "1"
    with pytest.raises(ValidationFailed, match="frame 4 does not exist"):
        inspect.render_preview("big.aseprite", frames=[4])


def test_several_frames_come_back_in_one_image_and_no_file_is_written(tmp_path, monkeypatch):
    from aseprite_mcp.tools import frames as frame_tools

    name = "pv/cycle.aseprite"
    sprite.create_sprite(name, SIZE, SIZE, overwrite=True)
    frame_tools.add_frame(name)
    frame_tools.add_frame(name)
    drawing.draw_rectangle(name, 0, 0, 4, 4, "#ff0000", filled=True, frame=1)
    drawing.draw_rectangle(name, 8, 8, 4, 4, "#0000ff", filled=True, frame=3)
    import tempfile

    from aseprite_mcp.core import config
    scratch = tmp_path / "temp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = sorted(p.name for p in config.workspace().rglob("*"))
    image = PILImage.open(io.BytesIO(
        inspect.render_preview(name, frames=[3, 1], scale=SCALE).data)).convert("RGB")
    assert sorted(p.name for p in config.workspace().rglob("*")) == before
    assert list(scratch.iterdir()) == [], "the frames' temporary files and folder are gone"
    cell = SIZE * SCALE
    assert image.size == (3 * GAP + 2 * cell, 2 * GAP + inspect._LABEL_H + cell)
    assert image.getpixel((GAP + 8 * SCALE + 2, TOP + 8 * SCALE + 2)) == (0, 0, 255), "frame 3 first"
    assert image.getpixel((2 * GAP + cell + 2, TOP + 2)) == (255, 0, 0), "then frame 1"
    with pytest.raises(ValidationFailed, match=r"frame\(s\) \[4\] do not exist"):
        inspect.render_preview(name, frames=[1, 4])


# ------------------------------------------------- a brace in the temporary folder (321)
@pytest.mark.pure
def test_a_brace_in_the_temporary_folder_falls_back_to_a_private_folder_without(tmp_path, monkeypatch):
    """The fallbacks are shared folders, so the files go in a private folder made inside
    the first one that has no brace and takes one, made once and reused."""
    import tempfile

    from aseprite_mcp.core import paths

    monkeypatch.setattr(paths, "_SCRATCH", {})
    braced = tmp_path / "a{b}"
    braced.mkdir()
    also_braced = tmp_path / "x{y}"          # exists, and is still passed over
    also_braced.mkdir()
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(braced))
    chosen = paths.scratch_folder([str(also_braced), str(tmp_path / "absent"), str(plain)])

    assert pathlib.Path(chosen).parent == plain, "inside the shared folder, not the folder itself"
    assert pathlib.Path(chosen).name.startswith("asemcp_scratch_") and pathlib.Path(chosen).is_dir()
    assert list(also_braced.iterdir()) == []
    assert paths.scratch_folder([str(plain)]) == chosen, "made once, then reused"

    monkeypatch.setattr(tempfile, "tempdir", str(plain))
    assert paths.scratch_folder([]) == str(plain), "a folder without a brace is used as it is"


@pytest.mark.pure
def test_a_fallback_this_user_cannot_write_to_is_passed_over(tmp_path, monkeypatch):
    import tempfile

    from aseprite_mcp.core import paths

    monkeypatch.setattr(paths, "_SCRATCH", {})
    braced = tmp_path / "a{b}"
    braced.mkdir()
    locked, open_ = tmp_path / "locked", tmp_path / "open"
    locked.mkdir()
    open_.mkdir()
    real = tempfile.mkdtemp

    def mkdtemp(*args, dir=None, **kwargs):
        if dir == str(locked):
            raise PermissionError("not this user's")
        return real(*args, dir=dir, **kwargs)

    monkeypatch.setattr(tempfile, "tempdir", str(braced))
    monkeypatch.setattr(tempfile, "mkdtemp", mkdtemp)
    assert pathlib.Path(paths.scratch_folder([str(locked), str(open_)])).parent == open_


@pytest.mark.pure
def test_with_no_folder_to_fall_back_on_the_refusal_names_the_temporary_folder(tmp_path, monkeypatch):
    import tempfile

    from aseprite_mcp.core import paths
    from aseprite_mcp.core.errors import WorkspaceError

    braced = tmp_path / "a{b}"
    braced.mkdir()
    monkeypatch.setattr(paths, "_SCRATCH", {})
    monkeypatch.setattr(tempfile, "tempdir", str(braced))
    with pytest.raises(WorkspaceError, match=r"temporary folder .*a\{b\}.* brace.*Set TMP and TEMP"):
        paths.scratch_folder([str(tmp_path / "absent")])


@pytest.mark.pure
def test_the_private_scratch_folder_is_removed_when_the_process_exits(tmp_path):
    """Issue 328: each server start that fell back left one empty folder behind. A real
    process makes the folder and exits; the folder is gone after."""
    import subprocess
    import sys

    braced = tmp_path / "a{b}"
    braced.mkdir()
    plain = tmp_path / "plain"
    plain.mkdir()
    script = ("import tempfile, sys\n"
              f"tempfile.tempdir = {str(braced)!r}\n"
              "from aseprite_mcp.core import paths\n"
              f"made = paths.scratch_folder([{str(plain)!r}])\n"
              "open(made + '/held.png', 'wb').write(b'x')\n"
              "print(made)\n")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr
    made = pathlib.Path(done.stdout.strip())
    assert made.parent == plain and made.name.startswith("asemcp_scratch_")
    assert not made.exists() and list(plain.iterdir()) == []


@pytest.mark.pure
def test_removing_the_scratch_folder_is_a_no_op_when_none_was_made(tmp_path, monkeypatch):
    from aseprite_mcp.core import paths

    monkeypatch.setattr(paths, "_SCRATCH", {})
    paths.remove_scratch_folder()                    # nothing made: nothing to do
    made = tmp_path / "asemcp_scratch_x"
    made.mkdir()
    (made / "f").write_bytes(b"x")
    monkeypatch.setattr(paths, "_SCRATCH", {"folder": str(made)})
    paths.remove_scratch_folder()
    assert not made.exists() and paths._SCRATCH == {}
    paths.remove_scratch_folder()                    # twice is harmless
    # A folder that cannot be removed (gone already, here) is no error at exit.
    monkeypatch.setattr(paths, "_SCRATCH", {"folder": str(tmp_path / "gone")})
    paths.remove_scratch_folder()


def test_previews_work_with_a_brace_in_the_temporary_folder(tmp_path, monkeypatch):
    """Issue 321: both routes failed with a refusal that blamed the file's name."""
    import tempfile

    from aseprite_mcp.tools import frames as frame_tools

    name = "pv/braced.aseprite"
    sprite.create_sprite(name, SIZE, SIZE, overwrite=True)
    frame_tools.add_frame(name)
    braced = tmp_path / "t{x}"
    braced.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(braced))
    one = PILImage.open(io.BytesIO(inspect.render_preview(name, scale=SCALE).data))
    strip = PILImage.open(io.BytesIO(inspect.render_preview(name, frames=[1, 2], scale=SCALE).data))
    assert one.size == (SIZE * SCALE, SIZE * SCALE) and strip.width > one.width
    assert list(braced.iterdir()) == [], "nothing was put in the braced folder"


def test_a_pasted_image_and_the_health_check_work_with_a_brace_in_the_temporary_folder(tmp_path, monkeypatch):
    """Issue 321: the other two callers that hand Aseprite a temporary file."""
    import asyncio
    import base64
    import tempfile

    from aseprite_mcp.tools import health, image

    name = "pv/braced_paste.aseprite"
    sprite.create_sprite(name, SIZE, SIZE, overwrite=True)
    braced = tmp_path / "t{x}"
    braced.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(braced))

    pasted = image.draw_image_base64(name, base64.b64encode(_png((2, 2))).decode(), 1, 1)
    checked = asyncio.run(health.health_check())

    assert pasted.get("ok", True) is not False
    assert checked["can_run_lua"] is True and checked["can_export_png"] is True, checked
    assert list(braced.iterdir()) == [], "nothing was put in the braced folder"
