"""Pure-Python tests for the export-validation logic: no Aseprite (always run)."""

import pytest

from aseprite_mcp.core import validation
from aseprite_mcp.core.errors import ValidationFailed


def _info(**over):
    base = {
        "width": 32, "height": 32, "colorMode": "rgb", "frameCount": 1,
        "layers": [{"name": "body"}], "tags": [], "paletteSize": 8,
    }
    base.update(over)
    return base


def test_clean_sprite_passes():
    r = validation.evaluate(_info(), expected_width=32, expected_height=32,
                            allowed_color_modes=["rgb"], min_frames=1)
    assert r["passed"] is True and r["errors"] == []


def test_dimension_and_tile_multiple_errors():
    r = validation.evaluate(_info(width=30), expected_width=32)
    assert r["passed"] is False and any("width" in e for e in r["errors"])
    r2 = validation.evaluate(_info(width=30, height=32), tile_multiple=16)
    assert r2["passed"] is False and any("multiple" in e for e in r2["errors"])


def test_color_mode_and_palette_errors():
    r = validation.evaluate(_info(colorMode="rgb"), allowed_color_modes=["indexed"])
    assert r["passed"] is False
    r2 = validation.evaluate(_info(paletteSize=64), max_palette_size=16)
    assert r2["passed"] is False and any("palette" in e for e in r2["errors"])


def test_frames_and_required_tags():
    r = validation.evaluate(_info(frameCount=1), min_frames=4)
    assert r["passed"] is False
    info = _info(frameCount=4, tags=[{"name": "idle", "from": 1, "to": 4}])
    r2 = validation.evaluate(info, required_tags=["idle", "walk"])
    assert r2["passed"] is False and any("walk" in e for e in r2["errors"])
    r3 = validation.evaluate(info, required_tags=["idle"])
    assert r3["passed"] is True


def test_transparent_background():
    opaque = validation.evaluate(_info(), require_transparent_background=True,
                                 transparent_corners=[True, True, False, True])
    assert opaque["passed"] is False
    clear = validation.evaluate(_info(), require_transparent_background=True,
                                transparent_corners=[True, True, True, True])
    assert clear["passed"] is True
    unknown = validation.evaluate(_info(), require_transparent_background=True,
                                  transparent_corners=None)
    assert unknown["passed"] is True  # only a warning when corners can't be read
    assert unknown["warnings"]


def test_exports_and_metadata_errors():
    r = validation.evaluate(_info(), missing_exports=["a.png", "b.gif"])
    assert r["passed"] is False and any("missing export" in e for e in r["errors"])
    ok = validation.evaluate(_info(), missing_exports=[])
    assert ok["passed"] is True
    bad = validation.evaluate(_info(), unreadable_metadata="sheet.json")
    assert bad["passed"] is False


def test_soft_warnings_do_not_fail():
    info = _info(width=2048, height=64, frameCount=3, layers=[{"name": "Layer 1"}])
    r = validation.evaluate(info)
    assert r["passed"] is True  # warnings only
    joined = " ".join(r["warnings"])
    assert "large canvas" in joined
    assert "no animation tags" in joined
    assert "Layer 1" in joined


def test_validate_sprite_for_game_export_names_every_criterion():
    """The tool description is the only schema a client reads for these names."""
    import inspect

    from aseprite_mcp.tools.workflow import validate_sprite_for_game_export

    doc = validate_sprite_for_game_export.__doc__
    assert doc is not None
    for name in inspect.signature(validate_sprite_for_game_export).parameters:
        assert name in doc, name
    assert "validation.passed" in doc
    assert "`ok` just means the check ran" in doc
    for mode in ("rgb", "gray", "indexed", "tilemap"):
        assert f'"{mode}"' in doc


@pytest.mark.parametrize(("actual", "allowed"), [
    ("rgb", " RGB "),
    ("gray", "grayscale"),
    ("gray", "GreyScale"),
    ("indexed", "Indexed"),
    ("tilemap", "TileMap"),
])
def test_export_accepts_normalised_color_modes(actual, allowed):
    report = validation.evaluate(_info(colorMode=actual), allowed_color_modes=[allowed])
    assert report["passed"] is True
    assert any(check["name"] == "color_mode" and check["ok"] for check in report["checks"])


def test_export_refuses_an_unknown_mode_even_alongside_a_valid_mode():
    with pytest.raises(ValidationFailed, match=r"allowed_color_modes.*gray.*indexed.*rgb.*tilemap"):
        validation.evaluate(_info(), allowed_color_modes=["rgb", "rgba"])


def test_export_refuses_a_non_string_color_mode():
    with pytest.raises(ValidationFailed, match="allowed_color_modes"):
        validation.evaluate(_info(), allowed_color_modes=[None])


def test_export_skips_an_empty_color_mode_list():
    report = validation.evaluate(_info(colorMode="tilemap"), allowed_color_modes=[])
    assert report["passed"] is True
    assert all(check["name"] != "color_mode" for check in report["checks"])


@pytest.mark.parametrize("value", [0, -16])
def test_export_refuses_nonpositive_tile_multiple(value):
    with pytest.raises(ValidationFailed, match=r"tile_multiple.*positive"):
        validation.evaluate(_info(), tile_multiple=value)


@pytest.mark.parametrize(("criterion", "value"), [
    ("tile_multiple", 0),
    ("tile_multiple", -16),
    ("allowed_color_modes", ["rgb", "rgba"]),
    ("allowed_color_modes", [None]),
])
def test_invalid_export_criteria_refuse_before_editor_calls(tmp_path, monkeypatch, criterion, value):
    from aseprite_mcp.tools import workflow

    def unexpected_editor_call(*args, **kwargs):
        pytest.fail("Invalid criteria launched a sprite inspection")

    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(workflow.inspect, "get_sprite_info", unexpected_editor_call)
    monkeypatch.setattr(workflow.inspect, "get_pixels", unexpected_editor_call)
    (tmp_path / "sprite.aseprite").touch()
    with pytest.raises(ValidationFailed, match=criterion):
        workflow.validate_sprite_for_game_export("sprite.aseprite", **{criterion: value})


def test_undecodable_spritesheet_metadata_fails_the_criterion(tmp_path, monkeypatch):
    from aseprite_mcp.tools import workflow

    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(workflow.inspect, "get_sprite_info", lambda _: _info())
    (tmp_path / "sprite.aseprite").touch()
    (tmp_path / "sheet.json").write_bytes(bytes([0xff]))

    result = workflow.validate_sprite_for_game_export("sprite.aseprite", spritesheet_data="sheet.json")

    assert result["ok"] is True
    assert result["validation"]["passed"] is False
    check = next(c for c in result["validation"]["checks"] if c["name"] == "spritesheet_metadata")
    assert check["ok"] is False
    assert check["level"] == "error"
    assert "sheet.json" in check["detail"]
    assert "UTF-8" in check["detail"]
