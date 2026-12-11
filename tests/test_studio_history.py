"""Aseprite Studio: the undo history kept in the workspace, in `.studio/undo`.

No Aseprite and no network. Each test has its own workspace under its own temporary
folder, and the temporary-folder history it falls back to is pointed there too, so no
test reads or writes the real workspace or the system's temporary folder.
"""

from __future__ import annotations

import hashlib
import json
import os
from types import SimpleNamespace as NS

import pytest

from aseprite_mcp.studio import checkpoints, history, launch, locks
from aseprite_mcp.studio.checkpoints import Checkpoints
from aseprite_mcp.studio.history import DurableCheckpoints, OutsideChange, Untrusted, open_history

pytestmark = pytest.mark.pure


@pytest.fixture(autouse=True)
def desktop(tmp_path, monkeypatch):
    """A workspace of the test's own, and the fallback's folders under the test too."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    workspace = tmp_path / "ws"
    (workspace / ".studio").mkdir(parents=True)
    monkeypatch.setenv("ASEPRITE_MCP_WORKSPACE", str(workspace))
    monkeypatch.delenv("ASEPRITE_STUDIO_UNDO_MB", raising=False)
    monkeypatch.setattr(checkpoints, "scratch_parent", lambda: scratch)
    monkeypatch.setattr(launch, "log_path", lambda: tmp_path / "logs" / "studio.log")
    return NS(scratch=scratch, workspace=workspace.resolve(), outside=tmp_path / "outside")


def _write(history, name, data, label="step"):
    """One step that writes `data` to `name`, recorded the way the session records it."""
    history.begin_turn(label=label, conversation=None)
    history.before_write({"filename": name})
    path = history._workspace / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    history.end_turn()
    return path


def _index(desktop):
    return json.loads((desktop.workspace / ".studio" / "undo" / "index.json").read_text("utf-8"))


def _nothing_outside(desktop):
    assert not desktop.outside.exists(), "nothing was written outside the workspace"


# --- across a restart ------------------------------------------------------------------


def test_undo_works_after_the_studio_closes_and_opens_again(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    path = _write(first, "hero.aseprite", b"one")
    _write(first, "hero.aseprite", b"two")

    again = DurableCheckpoints.open(desktop.workspace)
    assert again.can_undo() and again.next_undo()["label"] == "step"
    assert again.undo()["restored"] == [str(path)] and path.read_bytes() == b"one"
    assert again.undo()["removed"] == [str(path)] and not path.exists()

    third = DurableCheckpoints.open(desktop.workspace)
    assert third.can_redo() and not third.can_undo()
    third.redo()
    assert path.read_bytes() == b"one"
    third.redo()
    assert path.read_bytes() == b"two"


def test_a_new_write_after_reopening_clears_redo_and_that_is_kept(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    _write(first, "a.aseprite", b"one")
    _write(first, "a.aseprite", b"two")
    first.undo()

    again = DurableCheckpoints.open(desktop.workspace)
    assert again.can_redo()
    _write(again, "a.aseprite", b"three")
    assert not again.can_redo()
    assert _index(desktop)["redo"] == []
    assert not DurableCheckpoints.open(desktop.workspace).can_redo()


def test_the_index_names_paths_relative_to_the_workspace_with_forward_slashes(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    _write(first, "sub/hero.aseprite", b"x", label="You: draw pixels")

    step, = _index(desktop)["undo"]
    assert step["label"] == "You: draw pixels" and step["conversation"] is None
    assert step["ended"] is True and step["id"].startswith("s-")
    assert step["files"] == [{"path": "sub/hero.aseprite", "before": None,
                              "after": hashlib.sha256(b"x").hexdigest()}]
    blobs = desktop.workspace / ".studio" / "undo" / "blobs"
    assert [p.name for p in blobs.iterdir()] == [hashlib.sha256(b"x").hexdigest()]


def test_a_step_that_wrote_nothing_is_forgotten_and_hands_back_redo(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    _write(first, "a.aseprite", b"one")
    first.undo()
    first.begin_turn(label="refused")
    first.before_write({"filename": "a.aseprite"})
    first.discard_turn()

    assert first.can_redo(), "a refused stroke does not end the redo list"
    assert DurableCheckpoints.open(desktop.workspace).can_redo()


# --- changes made outside the studio ---------------------------------------------------


def test_a_file_changed_outside_is_not_overwritten_without_force(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    path = _write(first, "a.aseprite", b"one")
    _write(first, "a.aseprite", b"two")
    path.write_bytes(b"edited in Aseprite")

    again = DurableCheckpoints.open(desktop.workspace)
    with pytest.raises(OutsideChange) as raised:
        again.undo()
    assert str(raised.value) == (
        "a.aseprite was changed outside the studio since this step. Undo puts back the older "
        "picture; what is there now is kept and Redo brings it back.")
    assert path.read_bytes() == b"edited in Aseprite", "nothing moved"

    again.undo(force=True)
    assert path.read_bytes() == b"one"
    again.redo()
    assert path.read_bytes() == b"edited in Aseprite", "the outside edit came back"


def test_a_vanished_file_counts_as_changed_outside(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    path = _write(first, "a.aseprite", b"one")
    _write(first, "a.aseprite", b"two")
    path.unlink()

    with pytest.raises(OutsideChange):
        first.undo()
    first.undo(force=True)
    assert path.read_bytes() == b"one"
    first.redo()
    assert not path.exists(), "redo puts back what was there: nothing"


def test_redo_asks_when_the_file_moved_on_after_the_undo(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    path = _write(first, "a.aseprite", b"one")
    _write(first, "a.aseprite", b"two")
    first.undo()
    path.write_bytes(b"outside")

    with pytest.raises(OutsideChange) as raised:
        first.redo()
    assert "since the undo" in str(raised.value)
    first.redo(force=True)
    assert path.read_bytes() == b"two"
    first.undo()
    assert path.read_bytes() == b"outside", "the outside edit is what undo brings back now"


def test_several_changed_files_are_named_together(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    first.begin_turn()
    first.before_write({"a": "a.aseprite", "b": "b.aseprite"})
    for name in ("a.aseprite", "b.aseprite"):
        (desktop.workspace / name).write_bytes(b"x")
    first.end_turn()
    for name in ("a.aseprite", "b.aseprite"):
        (desktop.workspace / name).write_bytes(b"y")

    with pytest.raises(OutsideChange) as raised:
        first.undo()
    assert str(raised.value).startswith("a.aseprite and b.aseprite were changed outside")


def test_a_step_the_studio_never_ended_is_confirmed_first(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    first.begin_turn()
    first.before_write({"filename": "a.aseprite"})
    (desktop.workspace / "a.aseprite").write_bytes(b"half")
    # The studio stopped here: no end_turn.

    again = DurableCheckpoints.open(desktop.workspace)
    with pytest.raises(OutsideChange):
        again.undo()
    again.undo(force=True)
    assert not (desktop.workspace / "a.aseprite").exists()


def test_undo_replaces_a_link_at_the_target_and_never_writes_through_it(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    path = _write(first, "a.aseprite", b"one")
    _write(first, "a.aseprite", b"two")
    desktop.outside.mkdir()
    victim = desktop.outside / "victim.txt"
    victim.write_bytes(b"precious")
    path.unlink()
    try:
        path.symlink_to(victim)
    except OSError:
        pytest.skip("this machine cannot make symbolic links without elevation")

    first.undo(force=True)
    assert not locks.is_link(path) and path.read_bytes() == b"one"
    assert victim.read_bytes() == b"precious"


# --- a crash between writes ------------------------------------------------------------


def test_a_crash_between_blob_and_index_leaves_a_loadable_index(desktop, monkeypatch):
    first = DurableCheckpoints.open(desktop.workspace)
    _write(first, "a.aseprite", b"one")
    before = _index(desktop)

    def crash(_path, _data):
        raise KeyboardInterrupt("the process was killed")

    first.begin_turn()
    with monkeypatch.context() as patched, pytest.raises(KeyboardInterrupt):
        patched.setattr(history, "_replace_with", crash)
        first.before_write({"filename": "a.aseprite"})

    assert _index(desktop) == before, "the index is the one before the step"
    again = DurableCheckpoints.open(desktop.workspace)
    assert again.can_undo()
    blobs = desktop.workspace / ".studio" / "undo" / "blobs"
    assert len(list(blobs.iterdir())) == 1, "the copy nobody names was tidied away"


# --- caps ------------------------------------------------------------------------------


def test_the_step_cap_evicts_the_oldest_first(desktop, monkeypatch):
    monkeypatch.setattr(history, "MAX_STEPS", 3)
    first = DurableCheckpoints.open(desktop.workspace)
    for n in range(5):
        _write(first, "a.aseprite", str(n).encode(), label=f"step {n}")

    labels = [step["label"] for step in _index(desktop)["undo"]]
    assert labels == ["step 2", "step 3", "step 4"]
    blobs = desktop.workspace / ".studio" / "undo" / "blobs"
    kept = {p.name for p in blobs.iterdir()}
    assert kept == {hashlib.sha256(str(n).encode()).hexdigest() for n in (1, 2, 3, 4)}


def test_the_byte_budget_evicts_the_oldest_first(desktop):
    first = DurableCheckpoints.open(desktop.workspace, budget=2500)
    for n in range(4):
        _write(first, "a.aseprite", bytes([n]) * 1000, label=f"step {n}")

    labels = [step["label"] for step in _index(desktop)["undo"]]
    # Each step names two 1000-byte copies and neighbours share one, so two steps
    # need 3000 bytes: only the newest fits, and the newest is always kept.
    assert labels == ["step 3"]
    blobs = desktop.workspace / ".studio" / "undo" / "blobs"
    assert sum(p.stat().st_size for p in blobs.iterdir()) == 2000


@pytest.mark.parametrize("value", ["lots", "0", "15", "65537", "-5", "1.5",
                                   "\uff16\uff14", "\u0664\u0666", " 64", "64 ", "+64"])
def test_an_undo_budget_that_is_not_a_size_stops_the_start(monkeypatch, value):
    monkeypatch.setenv("ASEPRITE_STUDIO_UNDO_MB", value)
    with pytest.raises(ValueError, match="ASEPRITE_STUDIO_UNDO_MB"):
        history.budget_from_environment()


def test_the_undo_budget_is_read_in_megabytes(monkeypatch):
    monkeypatch.setenv("ASEPRITE_STUDIO_UNDO_MB", "64")
    assert history.budget_from_environment() == 64_000_000
    monkeypatch.delenv("ASEPRITE_STUDIO_UNDO_MB")
    assert history.budget_from_environment() == 256_000_000


def test_tidying_deletes_only_hash_named_regular_files_in_blobs(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    blobs = desktop.workspace / ".studio" / "undo" / "blobs"
    (blobs / "notes.txt").write_bytes(b"keep me")
    (blobs / ("f" * 64)).mkdir()
    orphan = blobs / ("e" * 64)
    orphan.write_bytes(b"nobody names this")
    first._tidy()

    assert (blobs / "notes.txt").exists() and (blobs / ("f" * 64)).is_dir()
    assert not orphan.exists()


# --- an index that is not to be trusted ------------------------------------------------


def _plant(desktop, files):
    undo = desktop.workspace / ".studio" / "undo"
    (undo / "blobs").mkdir(parents=True, exist_ok=True)
    step = {"id": "s-0123456789ab", "time": 1.0, "label": "x", "conversation": None,
            "ended": True, "files": files}
    (undo / "index.json").write_text(json.dumps({"version": 1, "undo": [step], "redo": []}),
                                     encoding="utf-8")
    return undo


@pytest.mark.parametrize("path", ["../x.aseprite", "..\\x.aseprite", "a/../../x.aseprite",
                                  "C:/x.aseprite", "C:x.aseprite", "/etc/x.aseprite",
                                  "\\\\server\\share\\x.aseprite", ".studio/undo/index.json",
                                  "~/x.aseprite", "", 5])
def test_an_index_naming_a_path_outside_falls_back_to_the_temporary_folder(desktop, path):
    undo = _plant(desktop, [{"path": path, "before": None, "after": None}])
    planted = sorted(p.name for p in undo.rglob("*"))

    chosen, note = open_history(desktop.workspace, claimed=True)

    assert isinstance(chosen, Checkpoints) and "was not used" in note
    assert sorted(p.name for p in undo.rglob("*")) == planted, "nothing was changed or deleted"
    _nothing_outside(desktop)
    chosen.close()


def test_a_blob_that_does_not_match_its_name_falls_back(desktop):
    sha = hashlib.sha256(b"real").hexdigest()
    undo = _plant(desktop, [{"path": "a.aseprite", "before": sha, "after": None}])
    (undo / "blobs" / sha).write_bytes(b"swapped")

    chosen, note = open_history(desktop.workspace, claimed=True)
    assert isinstance(chosen, Checkpoints) and "does not match" in note
    assert (undo / "blobs" / sha).read_bytes() == b"swapped"
    chosen.close()


def test_a_missing_blob_falls_back(desktop):
    _plant(desktop, [{"path": "a.aseprite", "before": "a" * 64, "after": None}])
    chosen, note = open_history(desktop.workspace, claimed=True)
    assert isinstance(chosen, Checkpoints) and "missing" in note
    chosen.close()


@pytest.mark.parametrize("which", ["undo", "blobs"])
def test_a_linked_folder_falls_back_and_nothing_is_deleted_through_it(desktop, which):
    desktop.outside.mkdir()
    bait = desktop.outside / ("e" * 64)
    bait.write_bytes(b"not ours")
    undo = desktop.workspace / ".studio" / "undo"
    if which == "blobs":
        undo.mkdir()
    link = undo if which == "undo" else undo / "blobs"
    try:
        link.symlink_to(desktop.outside, target_is_directory=True)
    except OSError:
        pytest.skip("this machine cannot make symbolic links without elevation")

    chosen, note = open_history(desktop.workspace, claimed=True)

    assert isinstance(chosen, Checkpoints) and "link" in note
    assert bait.read_bytes() == b"not ours"
    chosen.close()


@pytest.mark.parametrize("saved", [
    "not json", "[]", '{"version": 2, "undo": [], "redo": []}', '{"version": 1}',
    '{"version": 1, "undo": [1], "redo": []}',
    '{"version": 1, "undo": [{"id": "../x", "time": 1, "label": "", "conversation": null, '
    '"ended": true, "files": []}], "redo": []}',
    '{"version": 1, "undo": [{"id": "s-0123456789ab", "time": 1, "label": "", '
    '"conversation": "..\\\\x", "ended": true, "files": []}], "redo": []}',
])
def test_a_malformed_index_falls_back(desktop, saved):
    undo = desktop.workspace / ".studio" / "undo"
    (undo / "blobs").mkdir(parents=True)
    (undo / "index.json").write_text(saved, encoding="utf-8")

    chosen, note = open_history(desktop.workspace, claimed=True)
    assert isinstance(chosen, Checkpoints) and note
    assert (undo / "index.json").read_text(encoding="utf-8") == saved
    chosen.close()


def test_an_index_too_large_or_too_long_is_not_read(desktop, monkeypatch):
    undo = _plant(desktop, [])
    with monkeypatch.context() as patched, pytest.raises(Untrusted, match="larger"):
        patched.setattr(history, "MAX_INDEX_BYTES", 10)
        DurableCheckpoints.open(desktop.workspace)
    many = [{"id": f"s-{n:012x}", "time": 1, "label": "", "conversation": None, "ended": True,
             "files": []} for n in range(201)]
    (undo / "index.json").write_text(json.dumps({"version": 1, "undo": many, "redo": []}),
                                     encoding="utf-8")
    with pytest.raises(Untrusted, match="200 steps"):
        DurableCheckpoints.open(desktop.workspace)


def test_without_a_claim_the_temporary_folder_is_used_and_said(desktop):
    chosen, note = open_history(desktop.workspace, claimed=False)
    assert isinstance(chosen, Checkpoints) and not chosen.durable
    assert "cannot be locked" in note
    assert not (desktop.workspace / ".studio" / "undo").exists()
    chosen.close()


def test_with_a_claim_the_workspace_history_is_used(desktop):
    chosen, note = open_history(desktop.workspace, claimed=True)
    assert isinstance(chosen, DurableCheckpoints) and chosen.durable and note is None
    assert chosen.close() is False and (desktop.workspace / ".studio" / "undo").is_dir()


def test_nothing_in_the_undo_folder_is_listed_as_a_sprite(desktop):
    from aseprite_mcp.tools.inspect import list_sprites

    first = DurableCheckpoints.open(desktop.workspace)
    _write(first, "hero.aseprite", b"one")
    _write(first, "hero.aseprite", b"two")

    assert [entry["name"] for entry in list_sprites()["files"]] == ["hero.aseprite"]


def test_a_path_outside_the_workspace_is_undone_in_this_run_but_not_written_down(
        desktop, tmp_path):
    first = DurableCheckpoints.open(desktop.workspace)
    outside = tmp_path / "elsewhere" / "x.aseprite"
    outside.parent.mkdir()
    outside.write_bytes(b"one")
    first.begin_turn()
    first.before_write({"filename": str(outside)})
    outside.write_bytes(b"two")
    first.end_turn()

    assert _index(desktop)["undo"][0]["files"] == []
    first.undo()
    assert outside.read_bytes() == b"one"


def test_temporary_folder_undo_takes_force_and_says_whose_step_it_is(desktop):
    temp = Checkpoints()
    temp.begin_turn(label="You: fill", conversation="c-0123456789ab")
    temp.before_write({"filename": "a.aseprite"})
    (desktop.workspace / "a.aseprite").write_bytes(b"x")
    temp.end_turn()

    assert temp.next_undo() == {"label": "You: fill", "conversation": "c-0123456789ab"}
    temp.undo(force=True)
    assert temp.next_redo()["label"] == "You: fill" and temp.next_undo() is None
    temp.close()


def test_the_index_survives_on_disk_as_a_whole_file(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    _write(first, "a.aseprite", b"one")
    names = os.listdir(desktop.workspace / ".studio" / "undo")
    assert sorted(names) == ["blobs", "index.json"], "no temporary file is left beside it"


# --- review findings: an interrupted undo or redo, eviction, hostile files -------------


def _two_files(desktop):
    """A step that changed a.aseprite and b.aseprite from A0, B0 to A1, B1."""
    for name, data in (("a.aseprite", b"A0"), ("b.aseprite", b"B0")):
        (desktop.workspace / name).write_bytes(data)
    first = DurableCheckpoints.open(desktop.workspace)
    first.begin_turn(label="draw")
    first.before_write({"filename": "a.aseprite", "output": "b.aseprite"})
    for name, data in (("a.aseprite", b"A1"), ("b.aseprite", b"B1")):
        (desktop.workspace / name).write_bytes(data)
    first.end_turn()
    return first


def _on_disk(desktop):
    return tuple((desktop.workspace / name).read_bytes() for name in ("a.aseprite", "b.aseprite"))


def _dies_on_second_file(monkeypatch, crash=PermissionError):
    real, count = history._replace_with, {"n": 0}

    def dying(path, data):
        if path.name in ("a.aseprite", "b.aseprite"):
            count["n"] += 1
            if count["n"] == 2:
                raise crash("the second file is locked, or the power went")
        return real(path, data)

    monkeypatch.setattr(history, "_replace_with", dying)


@pytest.mark.parametrize("crash", [PermissionError, KeyboardInterrupt])
def test_an_undo_stopped_between_two_files_finishes_and_loses_no_picture(desktop, monkeypatch, crash):
    first = _two_files(desktop)
    with monkeypatch.context() as patched:
        _dies_on_second_file(patched, crash)
        with pytest.raises(crash):
            first.undo()
    assert _on_disk(desktop) == (b"A0", b"B1"), "half undone"

    again = DurableCheckpoints.open(desktop.workspace)   # every referenced blob is there
    again.undo()                                          # finished without asking
    assert _on_disk(desktop) == (b"A0", b"B0")
    again.redo()
    assert _on_disk(desktop) == (b"A1", b"B1"), "the picture before the undo is still reachable"
    DurableCheckpoints.open(desktop.workspace).undo()
    assert _on_disk(desktop) == (b"A0", b"B0")


def test_a_redo_stopped_between_two_files_finishes_and_loses_no_picture(desktop, monkeypatch):
    first = _two_files(desktop)
    first.undo()
    with monkeypatch.context() as patched:
        _dies_on_second_file(patched)
        with pytest.raises(PermissionError):
            first.redo()
    assert _on_disk(desktop) == (b"A1", b"B0"), "half redone"

    again = DurableCheckpoints.open(desktop.workspace)
    again.redo()                                          # finished without asking
    assert _on_disk(desktop) == (b"A1", b"B1")
    again.undo()
    assert _on_disk(desktop) == (b"A0", b"B0"), "the picture before the redo is still reachable"
    DurableCheckpoints.open(desktop.workspace).redo()
    assert _on_disk(desktop) == (b"A1", b"B1")


def test_an_interrupted_undo_still_asks_about_a_file_changed_outside_since(desktop, monkeypatch):
    first = _two_files(desktop)
    with monkeypatch.context() as patched:
        _dies_on_second_file(patched)
        with pytest.raises(PermissionError):
            first.undo()
    (desktop.workspace / "b.aseprite").write_bytes(b"edited")
    with pytest.raises(OutsideChange) as raised:
        first.undo()
    assert raised.value.names == ["b.aseprite"]
    first.undo(force=True)
    assert _on_disk(desktop) == (b"A0", b"B0")
    first.redo()
    assert _on_disk(desktop) == (b"A1", b"edited")


def test_an_unfinished_old_step_does_not_stop_eviction(desktop, monkeypatch):
    monkeypatch.setattr(history, "MAX_STEPS", 5)
    (desktop.workspace / "a.aseprite").write_bytes(b"0")
    first = DurableCheckpoints.open(desktop.workspace)
    first.begin_turn("crashed")
    first.before_write({"filename": "a.aseprite"})
    (desktop.workspace / "a.aseprite").write_bytes(b"crash")
    # The studio stopped here: no end_turn.

    again = DurableCheckpoints.open(desktop.workspace)
    for n in range(8):
        _write(again, "a.aseprite", b"v%d" % n, label=f"s{n}")

    labels = [step["label"] for step in _index(desktop)["undo"]]
    assert labels == ["s3", "s4", "s5", "s6", "s7"]
    chosen, note = open_history(desktop.workspace, claimed=True)
    assert isinstance(chosen, DurableCheckpoints) and note is None


_DEEP = "[" * 100_000 + "]" * 100_000


def test_a_deeply_nested_index_falls_back_instead_of_crashing(desktop):
    undo = desktop.workspace / ".studio" / "undo"
    undo.mkdir()
    (undo / "index.json").write_text(_DEEP, encoding="utf-8")
    chosen, note = open_history(desktop.workspace, claimed=True)
    assert isinstance(chosen, Checkpoints) and "nests more than 64 levels deep" in note
    chosen.close()


@pytest.mark.parametrize("depth, refused", [(64, False), (65, True), (100_000, True)])
def test_an_index_is_refused_for_its_depth_by_rule_at_any_depth(desktop, depth, refused):
    import time

    undo = desktop.workspace / ".studio" / "undo"
    undo.mkdir()
    (undo / "index.json").write_text("[" * depth + "]" * depth, encoding="utf-8")
    started = time.perf_counter()
    chosen, note = open_history(desktop.workspace, claimed=True)
    assert time.perf_counter() - started < 5
    assert ("nests more than 64 levels deep" in note) is refused, note
    if not refused:
        assert "not one this studio writes" in note
    chosen.close()


@pytest.mark.parametrize("path", [".STUDIO/conversations/c-0123456789ab.json",
                                  ".Studio/undo/index.json", ".studio./x", ".studio /x"])
def test_an_index_naming_the_studio_folder_in_any_spelling_falls_back(desktop, path):
    conversations = desktop.workspace / ".studio" / "conversations"
    conversations.mkdir()
    (conversations / "c-0123456789ab.json").write_bytes(b"USER CONVERSATION")
    _plant(desktop, [{"path": path, "before": None, "after": None}])

    chosen, note = open_history(desktop.workspace, claimed=True)

    assert isinstance(chosen, Checkpoints) and "was not used" in note
    assert (conversations / "c-0123456789ab.json").read_bytes() == b"USER CONVERSATION"
    chosen.close()


def test_the_studio_folder_by_its_short_name_is_refused_too(desktop):
    import ctypes
    import sys

    if sys.platform != "win32":
        pytest.skip("8.3 short names are a Windows thing")
    studio = str(desktop.workspace / ".studio")
    buffer = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetShortPathNameW(studio, buffer, 1024):
        pytest.skip("this volume gives no short names")
    short = os.path.basename(buffer.value)
    if short.lower() == ".studio":
        pytest.skip("this volume gives no short names")
    from aseprite_mcp.studio.project import relative_name, workspace_file

    assert workspace_file(f"{short}/undo/index.json", desktop.workspace) is None
    assert relative_name(desktop.workspace / short / "x.json", desktop.workspace) is None


def test_the_studio_folder_spelled_in_capitals_is_refused_before_it_exists(desktop):
    """With no .studio folder on disk, nothing resolves the name to its real spelling. The
    studio refuses the spelling by rule on every platform (`names_studio_folder`); whether
    the file system also folds the two names is only what `inside` reports."""
    import shutil

    from aseprite_mcp.studio.project import FOLDER, inside, relative_name, workspace_file

    shutil.rmtree(desktop.workspace / ".studio")
    capitals = desktop.workspace / ".STUDIO" / "x.json"
    folds = os.path.normcase("A") == os.path.normcase("a")

    assert not (desktop.workspace / ".studio").exists()
    # What the file system says depends on it; what the studio decides by rule does not.
    assert inside(capitals, desktop.workspace / FOLDER) is folds
    assert workspace_file(".STUDIO/x.json", desktop.workspace) is None
    assert relative_name(capitals, desktop.workspace) is None
    assert workspace_file(".studio/x.json", desktop.workspace) is None


# The three places that apply the spelling rule, each tested with the file system's own
# checks made to say "not inside the studio folder", as they do on a case-sensitive volume.
# Then only the rule is left to refuse, whatever platform the test runs on, and removing the
# rule from the one place under test makes that test fail.
_SPELLINGS = [".STUDIO", ".Studio", ".studio.", ".studio ", ".STUDIO. ."]


def _fs_says_outside_studio(monkeypatch, module, workspace):
    """`module.inside` as a case-sensitive file system would answer it: inside the
    workspace, never inside a differently spelled folder under it."""
    real = module.inside

    def inside(path, folder):
        return real(path, folder) if os.path.normpath(str(folder)) == str(workspace) else False

    monkeypatch.setattr(module, "inside", inside)


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_workspace_file_refuses_the_studio_folders_spellings_by_rule_alone(desktop, monkeypatch, spelling):
    from aseprite_mcp.studio import project

    # relative_name is the other place the rule lives: say it finds nothing wrong, so that
    # only the rule in workspace_file stands between the name and the path.
    monkeypatch.setattr(project, "relative_name", lambda path, workspace: "x/y.json")

    assert project.workspace_file(f"{spelling}/x.json", desktop.workspace) is None
    assert project.workspace_file(f"{spelling}/undo/index.json", desktop.workspace) is None
    assert project.workspace_file("art/x.json", desktop.workspace) is not None
    assert project.workspace_file("a.studio/x.json", desktop.workspace) is not None


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_relative_name_refuses_the_studio_folders_spellings_by_rule_alone(desktop, monkeypatch, spelling):
    from aseprite_mcp.studio import project

    _fs_says_outside_studio(monkeypatch, project, desktop.workspace)
    ws = desktop.workspace

    assert project.relative_name(ws / spelling / "x.json", ws) is None
    assert project.relative_name(ws / spelling / "undo" / "index.json", ws) is None
    assert project.relative_name(ws / "art" / "x.json", ws) == "art/x.json"
    assert project.relative_name(ws / "art" / ".studio" / "x.json", ws) == "art/.studio/x.json"


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_a_write_target_named_like_the_studio_folder_is_refused_by_rule_alone(
    desktop, monkeypatch, spelling,
):
    ws = desktop.workspace
    first = DurableCheckpoints.open(ws)
    # The file system's checks say the path is fine; the rule for a file at the top of the
    # workspace is the only thing that can refuse it.
    monkeypatch.setattr(history, "inside", lambda path, folder: os.path.normpath(str(folder)) == str(ws))

    with pytest.raises(OSError):
        first._safe_parent(ws / spelling, make=False)
    first._safe_parent(ws / "a.aseprite", make=False)


def test_a_folder_swapped_for_a_link_after_loading_is_not_written_through(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    sub = desktop.workspace / "sub"
    sub.mkdir()
    _write(first, "sub/b.aseprite", b"B0")
    _write(first, "sub/b.aseprite", b"B1")
    desktop.outside.mkdir()
    (desktop.outside / "b.aseprite").write_bytes(b"B1")
    (sub / "b.aseprite").unlink()
    sub.rmdir()
    try:
        sub.symlink_to(desktop.outside, target_is_directory=True)
    except OSError:
        pytest.skip("this machine cannot make directory links without elevation")

    with pytest.raises(OSError, match="is a link or not a folder now"):
        first.undo()
    assert (desktop.outside / "b.aseprite").read_bytes() == b"B1"


def test_a_history_that_is_not_used_is_left_exactly_as_found(desktop):
    undo = desktop.workspace / ".studio" / "undo"
    undo.mkdir()
    (undo / "index.json").write_text("{not json", encoding="utf-8")
    before = sorted(p.name for p in desktop.workspace.rglob("*"))

    chosen, note = open_history(desktop.workspace, claimed=True)

    assert isinstance(chosen, Checkpoints) and "Nothing in it was changed" in note
    assert sorted(p.name for p in desktop.workspace.rglob("*")) == before, "no blobs folder made"
    chosen.close()


def test_a_hard_linked_blob_falls_back(desktop):
    desktop.outside.mkdir()
    victim = desktop.outside / "victim.txt"
    victim.write_bytes(b"VICTIM")
    sha = hashlib.sha256(b"VICTIM").hexdigest()
    undo = _plant(desktop, [{"path": "a.aseprite", "before": sha, "after": None}])
    try:
        os.link(victim, undo / "blobs" / sha)
    except OSError:
        pytest.skip("this file system cannot make hard links")

    chosen, note = open_history(desktop.workspace, claimed=True)
    assert isinstance(chosen, Checkpoints) and "not an ordinary file" in note
    assert victim.read_bytes() == b"VICTIM"
    chosen.close()


def test_a_hard_linked_restore_target_is_replaced_not_written_through(desktop):
    first = DurableCheckpoints.open(desktop.workspace)
    path = _write(first, "a.aseprite", b"OLD")
    _write(first, "a.aseprite", b"VICTIM")
    desktop.outside.mkdir()
    victim = desktop.outside / "victim.txt"
    victim.write_bytes(b"VICTIM")
    path.unlink()
    try:
        os.link(victim, path)
    except OSError:
        pytest.skip("this file system cannot make hard links")

    first.undo()                       # same bytes as the step left, so no question
    assert path.read_bytes() == b"OLD" and victim.read_bytes() == b"VICTIM"
    assert os.stat(path).st_nlink == 1
