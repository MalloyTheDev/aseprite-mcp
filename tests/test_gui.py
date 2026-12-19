"""Tests for the GUI companion tools, without launching an editor window."""

from types import SimpleNamespace

import pytest

from aseprite_mcp.runner import AsepriteError
from aseprite_mcp.tools import gui


def test_gui_available():
    out = gui.gui_available()
    assert out["available"] is True
    assert out["executable"]


@pytest.mark.pure
def test_open_in_editor_missing_file_errors():
    with pytest.raises(AsepriteError, match="No such sprite"):
        gui.open_in_editor("gui/does_not_exist.aseprite")


@pytest.mark.pure
def test_open_in_editor_detaches_without_provider_environment(tmp_path, monkeypatch):
    sprite = tmp_path / "test.aseprite"
    sprite.touch()
    monkeypatch.setattr(gui, "resolve_path", lambda name: sprite)
    monkeypatch.setattr(gui.config, "find_aseprite", lambda: "fake-editor")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    monkeypatch.setenv("anthropic_api_key", "synthetic")
    monkeypatch.setenv("STUDIO_TEST_CHILD", "preserved")
    started = {}

    def popen(argv, **options):
        started.update({"argv": argv, **options})
        return SimpleNamespace(pid=123)

    monkeypatch.setattr(gui.subprocess, "Popen", popen)
    assert gui.open_in_editor("test.aseprite")["pid"] == 123
    assert started["argv"] == ["fake-editor", str(sprite)]
    assert started["close_fds"] is True
    if gui.os.name == "nt":
        assert started["creationflags"] == (
            gui.subprocess.DETACHED_PROCESS | gui.subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        assert started["start_new_session"] is True
    assert not any(key.upper().startswith(("OPENAI_", "ANTHROPIC_")) for key in started["env"])
    assert started["env"]["STUDIO_TEST_CHILD"] == "preserved"
