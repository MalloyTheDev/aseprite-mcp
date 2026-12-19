"""`core.placement`: each rule for putting a staged file in place, on real files.

The pattern exports' end-to-end races are in `test_export_placeholders.py`; these pin
the rules one at a time, including the moments between the checks around a file, which
the export tests cannot reach. Every file is placed by copying, so these exercise the
only path there is, on real files.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from aseprite_mcp.core import placement
from aseprite_mcp.core.paths import file_stamp
from aseprite_mcp.core.placement import Move, PlacementFailed, place

pytestmark = pytest.mark.pure


@pytest.fixture
def area(tmp_path):
    """A staging folder with three files, a destination folder, and one outside."""
    stage, dest, outside = tmp_path / "stage", tmp_path / "dest", tmp_path / "outside"
    for folder in (stage, dest, outside):
        folder.mkdir()
    moves = []
    for n in range(3):
        staged = stage / f"{n:05d}.png"
        staged.write_bytes(f"new{n}".encode())
        status = os.lstat(staged)
        moves.append(Move(staged, (dest / f"f{n}.png").resolve(), f"frame {n + 1}",
                          file_stamp(status)))
    return stage, dest.resolve(), outside, moves


def _folder_link(link: Path, target: Path) -> None:
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("cannot make a folder link here")


def _swap_to(dest: Path, outside: Path) -> None:
    """Move the destination aside and put a link to `outside` in its place."""
    dest.rename(dest.with_name("dest_moved"))
    _folder_link(dest, outside)


def _swap_back(dest: Path) -> None:
    os.rmdir(dest) if os.name == "nt" else os.unlink(dest)
    dest.with_name("dest_moved").rename(dest)


def _replace_file(path: Path, data: bytes) -> None:
    """Delete `path` and write a new file there that is surely another file: the old one
    is held open meanwhile, so a POSIX volume cannot give the new one its inode (ext4
    does at once otherwise; that case is `_compare`'s "changed"). Windows will not delete
    a file Python holds open, and NTFS never reuses a file ID anyway."""
    if os.name == "nt":
        os.unlink(path)
        path.write_bytes(data)
        return
    with open(path, "rb"):
        os.unlink(path)
        path.write_bytes(data)


@pytest.mark.parametrize("overwrite", [False, True])
def test_every_file_is_copied_and_the_staged_files_are_left_alone(area, overwrite):
    stage, dest, _outside, moves = area
    assert place(moves, overwrite=overwrite) == [m.target for m in moves]
    assert [(dest / f"f{n}.png").read_bytes() for n in range(3)] == [b"new0", b"new1", b"new2"]
    assert sorted(os.listdir(stage)) == ["00000.png", "00001.png", "00002.png"]
    assert sorted(os.listdir(dest)) == ["f0.png", "f1.png", "f2.png"], "no temporary name"
    for n in range(3):
        assert not os.path.samefile(stage / f"{n:05d}.png", dest / f"f{n}.png")


def test_no_clobber_refuses_a_name_that_exists_and_rolls_back(area):
    _stage, dest, _outside, moves = area
    (dest / "f2.png").write_bytes(b"theirs")
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    failed = caught.value
    assert failed.move is moves[2] and failed.rolled_back and failed.left == []
    assert "a file appeared there" in failed.reason
    assert isinstance(failed.cause, FileExistsError)
    assert sorted(os.listdir(dest)) == ["f2.png"]
    assert (dest / "f2.png").read_bytes() == b"theirs"


def test_the_rollback_names_what_it_could_not_remove(area, monkeypatch):
    """Never "nothing was exported" unless that was so: a file the rollback could not
    remove is named in `left`."""
    _stage, dest, _outside, moves = area
    (dest / "f2.png").write_bytes(b"theirs")
    monkeypatch.setattr(placement._Handle, "delete", lambda self: False)
    real_unlink = placement._Folder.unlink

    def refuse_f0(self, name):
        if name == "f0.png":
            raise PermissionError(errno.EACCES, "Access is denied")
        return real_unlink(self, name)
    monkeypatch.setattr(placement._Folder, "unlink", refuse_f0)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    assert caught.value.left == [moves[0].target]
    assert sorted(os.listdir(dest)) == ["f0.png", "f2.png"]


def test_the_rollback_by_name_leaves_a_file_someone_else_put_in_its_place(area, monkeypatch):
    """Without a handle to delete through, only a name still holding the very file this
    call placed is removed, and one that does not is reported, not removed."""
    _stage, dest, _outside, moves = area
    monkeypatch.setattr(placement._Handle, "delete", lambda self: False)
    monkeypatch.setattr(placement._Handle, "deleted", lambda self: False)
    real = placement._place_one

    def then_swap(folder, move, **kwargs):
        got = real(folder, move, **kwargs)
        if move is moves[1]:
            got[1].close()                      # let the name go so it can be replaced
            _replace_file(dest / "f0.png", b"someone else's")
            (dest / "f2.png").write_bytes(b"theirs")
        return got
    monkeypatch.setattr(placement, "_place_one", then_swap)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    assert caught.value.left == [moves[0].target]
    assert sorted(os.listdir(dest)) == ["f0.png", "f2.png"]
    assert (dest / "f0.png").read_bytes() == b"someone else's"


@pytest.mark.skipif(os.name != "nt", reason="the handle-held rollback is Windows'")
def test_the_folder_cannot_be_swapped_while_this_calls_files_are_held(area, monkeypatch):
    """The reviewer's flapping folder: with no-clobber, each placed file stays open until
    the call ends, and Windows will not rename a folder with a file open in it, so the
    swap is refused once a file is in place. The rollback then removes every file through
    its handle, and the folder outside is not touched."""
    _stage, dest, outside, moves = area
    (outside / "f0.png").write_bytes(b"outside")
    real = placement._place_one
    refused = []

    def swap_before_the_last(folder, move, **kwargs):
        if move is moves[2]:
            try:
                _swap_to(dest, outside)
            except PermissionError:
                refused.append(True)
                raise
        return real(folder, move, **kwargs)
    monkeypatch.setattr(placement, "_place_one", swap_before_the_last)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    assert refused and caught.value.left == []
    assert os.listdir(dest) == []
    assert sorted(os.listdir(outside)) == ["f0.png"]
    assert (outside / "f0.png").read_bytes() == b"outside"


def test_overwrite_replaces_and_keeps_what_was_placed_on_failure(area, monkeypatch):
    _stage, dest, _outside, moves = area
    (dest / "f0.png").write_bytes(b"old0")
    (dest / "f2.png").write_bytes(b"old2")
    real = os.replace

    def failing(src, dst, **kwargs):
        if str(dst).endswith("f1.png"):
            raise OSError(errno.EIO, "Input/output error")
        return real(src, dst, **kwargs)
    monkeypatch.setattr(os, "replace", failing)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=True)
    assert caught.value.placed == [moves[0].target] and not caught.value.rolled_back
    assert (dest / "f0.png").read_bytes() == b"new0"
    assert (dest / "f2.png").read_bytes() == b"old2", "the rest were not touched"
    assert sorted(os.listdir(dest)) == ["f0.png", "f2.png"], "the temporary file is gone"


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_copy_that_fails_part_way_leaves_no_partial_file(area, monkeypatch, overwrite):
    _stage, dest, _outside, moves = area
    if overwrite:
        (dest / "f0.png").write_bytes(b"old")

    def disk_full(fd, data):
        os.write(fd, bytes(data[:2]))
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(placement, "_write_all", disk_full)
    with pytest.raises(PlacementFailed, match="No space left"):
        place(moves, overwrite=overwrite)
    assert os.listdir(dest) == (["f0.png"] if overwrite else [])
    if overwrite:
        assert (dest / "f0.png").read_bytes() == b"old"


def test_a_staged_file_changed_after_the_check_is_not_placed(area):
    stage, dest, _outside, moves = area
    os.unlink(stage / "00001.png")
    (stage / "00001.png").write_bytes(b"swapped")       # same name, another file
    with pytest.raises(PlacementFailed, match="changed after it was checked"):
        place(moves, overwrite=False)
    assert os.listdir(dest) == []


def test_a_staged_file_with_a_second_name_is_not_placed(area, tmp_path):
    stage, dest, _outside, moves = area
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    os.unlink(stage / "00000.png")
    os.link(secret, stage / "00000.png")
    moves[0].source = None                              # whatever the check saw
    with pytest.raises(PlacementFailed, match="changed after it was checked"):
        place(moves, overwrite=False)
    assert os.listdir(dest) == [] and secret.read_bytes() == b"secret"


def test_a_folder_swapped_after_the_first_check_is_caught_and_the_file_removed(area, monkeypatch):
    """The swap lands between the check before a file and its creation: the file goes
    through the link, outside. It is found where it is and removed, and the failure
    says so; the folder outside keeps what it had."""
    _stage, dest, outside, moves = area
    (outside / "keep.png").write_bytes(b"outside")
    if placement._dir_fds():
        pytest.skip("with a folder descriptor the file lands in the folder held open")
    real = placement._Folder.create

    def swap_then_create(self, name, data, **kwargs):
        _swap_to(dest, outside)
        return real(self, name, data, **kwargs)
    monkeypatch.setattr(placement._Folder, "create", swap_then_create)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    reason = caught.value.reason
    assert "written outside its folder" in reason and "it was removed again" in reason
    assert caught.value.move is moves[0]
    assert os.listdir(outside) == ["keep.png"]


def test_a_folder_flapped_out_and_back_while_a_file_is_written_is_caught(area, monkeypatch):
    """Swapped for a junction just before the file is made and swapped back before the
    check after it: the folder looks right again, but the file's handle says where it
    really is, and it is removed from there."""
    _stage, dest, outside, moves = area
    if os.name != "nt":
        pytest.skip("POSIX writes through the folder held open, so the file cannot leave")
    real = placement._Folder.create

    def flap(self, name, data, **kwargs):
        _swap_to(dest, outside)
        try:
            return real(self, name, data, **kwargs)
        finally:
            _swap_back(dest)
    monkeypatch.setattr(placement._Folder, "create", flap)
    for overwrite in (False, True):
        with pytest.raises(PlacementFailed, match="it was removed again"):
            place(moves, overwrite=overwrite)
        assert os.listdir(outside) == [] and os.listdir(dest) == []


@pytest.mark.skipif(os.name == "nt", reason="no directory descriptors (Windows)")
def test_with_a_folder_descriptor_a_swap_cannot_move_where_the_file_goes(area, monkeypatch):
    _stage, dest, outside, moves = area
    assert placement._dir_fds(), "a POSIX platform without the *at calls"
    real = placement._Folder.create

    def swap_then_create(self, name, data, **kwargs):
        _swap_to(dest, outside)
        return real(self, name, data, **kwargs)
    monkeypatch.setattr(placement._Folder, "create", swap_then_create)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    assert "it was removed again" in caught.value.reason
    assert os.listdir(outside) == []
    assert os.listdir(dest.with_name("dest_moved")) == []


def test_a_folder_that_leads_elsewhere_before_placement_is_refused(area):
    _stage, dest, outside, moves = area
    dest.rmdir()
    _folder_link(dest, outside)
    with pytest.raises(PlacementFailed, match="now leads to"):
        place(moves, overwrite=True)
    assert os.listdir(outside) == []


def test_a_folder_that_is_gone_is_refused(area):
    _stage, dest, _outside, moves = area
    dest.rmdir()
    with pytest.raises(PlacementFailed, match="is gone"):
        place(moves, overwrite=False)


def test_a_folder_replaced_by_a_file_is_refused(area):
    _stage, dest, _outside, moves = area
    dest.rmdir()
    dest.write_bytes(b"a file now")
    with pytest.raises(PlacementFailed, match="is not a folder now"):
        place(moves, overwrite=True)


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_name_swapped_for_a_link_as_it_is_placed_is_reported(area, monkeypatch, overwrite):
    """The folder is fine but the name now leads elsewhere: the file was replaced with a
    link after it was placed. The failure says so, and the link (not this call's) stays."""
    _stage, dest, outside, moves = area
    (outside / "elsewhere.png").write_bytes(b"theirs")

    def swap_name():
        os.unlink(dest / "f0.png")
        try:
            (dest / "f0.png").symlink_to(outside / "elsewhere.png")
        except OSError:
            pytest.skip("cannot make a file symlink here")
    if overwrite:
        real = placement._replace

        def replace_then_swap(folder, temp, name):
            real(folder, temp, name)
            swap_name()
        monkeypatch.setattr(placement, "_replace", replace_then_swap)
    else:
        real_create = placement._Folder.create

        def create_then_swap(self, name, data, **kwargs):
            got = real_create(self, name, data, **kwargs)
            swap_name()
            return got
        monkeypatch.setattr(placement._Folder, "create", create_then_swap)
    with pytest.raises(PlacementFailed, match=r"was replaced by a link to .*elsewhere"):
        place(moves, overwrite=overwrite)
    assert (outside / "elsewhere.png").read_bytes() == b"theirs"
    assert (dest / "f0.png").is_symlink()


@pytest.mark.parametrize("overwrite", [False, True])
def test_one_file_under_two_planned_names_is_refused_naming_both(area, monkeypatch, overwrite):
    _stage, dest, _outside, moves = area
    real = placement._Folder.lstat
    monkeypatch.setattr(placement._Folder, "lstat",
                        lambda self, name: real(self, "f0.png" if name == "f1.png" else name))
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=overwrite)
    assert caught.value.move is moves[1]
    assert caught.value.reason.startswith("frame 1 and frame 2 name one file on this volume")
    assert (dest / "f0.png").exists() is overwrite


def test_a_name_holding_an_unrelated_file_is_not_a_clash(area):
    _stage, dest, _outside, moves = area
    (dest / "f1.png").write_bytes(b"old")
    place(moves, overwrite=True)
    assert (dest / "f1.png").read_bytes() == b"new1"


class _NoInode:
    """A stat result from a volume that reports no file identity."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return 0 if name == "st_ino" else getattr(self._real, name)


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_volume_without_inodes_places_without_a_false_clash(area, monkeypatch, overwrite):
    """Inode 0 everywhere: identity is unknown, so it is not compared (every file would
    look like one), and the rollback falls back to the path."""
    _stage, dest, _outside, moves = area
    if overwrite:
        for n in range(3):
            (dest / f"f{n}.png").write_bytes(b"old")
    real_stat, real_fstat = os.stat, os.fstat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    monkeypatch.setattr(os, "fstat", lambda *a, **k: _NoInode(real_fstat(*a, **k)))
    moves = [Move(m.staged, m.target, m.said, None) for m in moves]
    place(moves, overwrite=overwrite)
    assert [(dest / f"f{n}.png").read_bytes() for n in range(3)] == [b"new0", b"new1", b"new2"]


def test_a_volume_without_inodes_still_rolls_back_by_path(area, monkeypatch):
    _stage, dest, _outside, moves = area
    (dest / "f2.png").write_bytes(b"theirs")
    monkeypatch.setattr(placement._Handle, "delete", lambda self: False)
    real_stat, real_fstat = os.stat, os.fstat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    monkeypatch.setattr(os, "fstat", lambda *a, **k: _NoInode(real_fstat(*a, **k)))
    moves = [Move(m.staged, m.target, m.said, None) for m in moves]
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    assert caught.value.left == []
    assert sorted(os.listdir(dest)) == ["f2.png"]


@pytest.mark.parametrize("failures, ok", [(0, True), (1, True), (3, True), (4, False)])
def test_permission_errors_from_replace_are_retried_three_times(area, monkeypatch, failures, ok):
    _stage, dest, _outside, moves = area
    (dest / "f0.png").write_bytes(b"old")
    real = os.replace
    left = [failures]
    paused = []

    def locked(src, dst, **kwargs):
        if left[0]:
            left[0] -= 1
            raise PermissionError(errno.EACCES, "Access is denied")
        return real(src, dst, **kwargs)
    monkeypatch.setattr(os, "replace", locked)
    monkeypatch.setattr(placement, "_sleep", paused.append)
    if ok:
        place(moves[:1], overwrite=True)
        assert (dest / "f0.png").read_bytes() == b"new0"
    else:
        with pytest.raises(PlacementFailed, match=r"f0\.png could not be put in place: permission"):
            place(moves[:1], overwrite=True)
        assert (dest / "f0.png").read_bytes() == b"old"
    assert paused == list(placement.REPLACE_RETRIES[:failures])
    assert sorted(os.listdir(dest)) == ["f0.png"], "no temporary file is left"


def test_a_replace_error_that_is_not_a_lock_is_not_retried(area, monkeypatch):
    _stage, dest, _outside, moves = area
    paused = []

    def broken(*_a, **_k):
        raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(os, "replace", broken)
    monkeypatch.setattr(placement, "_sleep", paused.append)
    with pytest.raises(PlacementFailed, match="Input/output error"):
        place(moves[:1], overwrite=True)
    assert paused == [] and os.listdir(dest) == []


def test_a_symlink_at_the_name_is_replaced_not_followed(area):
    _stage, dest, outside, moves = area
    (outside / "secret.png").write_bytes(b"secret")
    try:
        (dest / "f0.png").symlink_to(outside / "secret.png")
    except OSError:
        pytest.skip("cannot make a file symlink here")
    place(moves[:1], overwrite=True)
    assert (outside / "secret.png").read_bytes() == b"secret"
    assert not (dest / "f0.png").is_symlink()


@pytest.mark.parametrize("dangling", [False, True])
def test_a_symlink_at_the_name_is_refused_without_overwrite(area, dangling):
    """A dangling link too: on Windows `os.open(O_EXCL)` would follow it and create the
    file it points to, outside."""
    _stage, dest, outside, moves = area
    if not dangling:
        (outside / "there.png").write_bytes(b"there")
    try:
        (dest / "f0.png").symlink_to(outside / ("missing.png" if dangling else "there.png"))
    except OSError:
        pytest.skip("cannot make a file symlink here")
    with pytest.raises(PlacementFailed, match="a file appeared"):
        place(moves[:1], overwrite=False)
    assert os.listdir(outside) == ([] if dangling else ["there.png"])


def test_a_folder_link_at_the_name_is_never_followed(area):
    """A junction (Windows) or a symlink to a folder (POSIX) at the name. Without
    overwrite it is refused everywhere. With overwrite, Windows refuses to rename a file
    onto a junction; POSIX `rename(2)` replaces the link itself, as it does a symlink to a
    file or a hard link (review round 33): the link is gone, the file is at the name, and
    the folder it led to is untouched. Nothing is written through the link either way."""
    _stage, dest, outside, moves = area
    (outside / "keep.png").write_bytes(b"keep")
    _folder_link(dest / "f0.png", outside)
    with pytest.raises(PlacementFailed):
        place(moves[:1], overwrite=False)
    assert os.path.islink(dest / "f0.png") or os.path.isdir(dest / "f0.png")
    if os.name == "nt":
        with pytest.raises(PlacementFailed):
            place(moves[:1], overwrite=True)
        assert os.path.isdir(dest / "f0.png")
    else:
        assert place(moves[:1], overwrite=True) == [moves[0].target]
        assert not os.path.islink(dest / "f0.png")
        assert (dest / "f0.png").read_bytes() == b"new0"
    assert sorted(os.listdir(outside)) == ["keep.png"]
    assert (outside / "keep.png").read_bytes() == b"keep"
    assert not [n for n in os.listdir(dest) if n.startswith(".asemcp-")]


def test_a_hard_link_at_the_name_to_a_file_outside_is_swapped_not_written_through(area):
    """Pinned (review round 32, LOW 8): overwrite=True onto a hard-linked target replaces
    the name; the file's other name keeps the old bytes and is no longer linked to it.
    Aseprite's own save, the old route, wrote through the link instead."""
    _stage, dest, outside, moves = area
    (outside / "shared.png").write_bytes(b"shared")
    os.link(outside / "shared.png", dest / "f0.png")
    place(moves[:1], overwrite=True)
    assert (outside / "shared.png").read_bytes() == b"shared"
    assert (dest / "f0.png").read_bytes() == b"new0"
    assert os.stat(outside / "shared.png").st_nlink == 1
    assert os.stat(dest / "f0.png").st_nlink == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows device prefixes")
def test_paths_are_compared_without_their_device_prefix():
    assert placement._same_path("\\\\?\\C:\\Work\\a.png", "c:\\work\\A.png")
    assert placement._same_path("\\\\?\\UNC\\srv\\share\\a.png", "\\\\srv\\share\\a.png")
    assert placement._same_path("\\\\.\\C:\\a.png", "C:\\a.png")
    assert not placement._same_path("\\\\?\\C:\\a.png", "C:\\b.png")


def test_folder_descriptors_are_used_on_posix_and_not_on_windows(tmp_path):
    """Review round 34, HIGH 1: the gate once asked for `os.replace` in
    `os.supports_dir_fd`, which CPython never lists, so it was False on Linux and macOS
    and no placement went through the folder held open. Pinned per platform, and the
    call `os.rename` stands in for is shown to work with descriptors."""
    from aseprite_mcp.core import paths

    assert paths._platform_has_folder_descriptors() is placement._dir_fds()
    if os.name == "nt":
        assert not placement._dir_fds()
        return
    assert os.rename in os.supports_dir_fd and placement._dir_fds()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        (tmp_path / "a").write_bytes(b"a")
        os.replace("a", "b", src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        os.close(fd)
    assert os.listdir(tmp_path) == ["b"]


def test_a_placed_file_renamed_away_is_still_rolled_back_or_reported(area, monkeypatch):
    """Someone renames a file this call placed before the rollback. Through its handle
    (Windows) it is deleted under its new name; without one it is reported as left, never
    assumed gone because its name is."""
    _stage, dest, _outside, moves = area
    real = placement._place_one

    def rename_then_intrude(folder, move, **kwargs):
        if move is moves[2]:
            os.rename(dest / "f0.png", dest / "moved.png")
            (dest / "f2.png").write_bytes(b"theirs")
        return real(folder, move, **kwargs)
    monkeypatch.setattr(placement, "_place_one", rename_then_intrude)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=False)
    if os.name == "nt":
        assert caught.value.left == []
        assert sorted(os.listdir(dest)) == ["f2.png"]
    else:
        assert caught.value.left == [moves[0].target]


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_placed_name_holding_another_file_is_reported(area, monkeypatch, overwrite):
    """The name is a plain file, in the right folder, but not the one this call wrote."""
    _stage, dest, _outside, moves = area

    def swap_file():
        os.unlink(dest / "f0.png")
        (dest / "f0.png").write_bytes(b"another")
    if overwrite:
        real = placement._replace

        def replace_then_swap(folder, temp, name):
            real(folder, temp, name)
            swap_file()
        monkeypatch.setattr(placement, "_replace", replace_then_swap)
    else:
        real_create = placement._Folder.create

        def create_then_swap(self, name, data, **kwargs):
            got = real_create(self, name, data, **kwargs)
            swap_file()
            return got
        monkeypatch.setattr(placement._Folder, "create", create_then_swap)
    with pytest.raises(PlacementFailed, match="was replaced by another file"):
        place(moves, overwrite=overwrite)
    assert (dest / "f0.png").read_bytes() == b"another"


def test_two_moves_to_one_path_on_a_volume_without_inodes_are_a_clash(area, monkeypatch):
    """Without identity the clash falls back to the normalised path."""
    _stage, _dest, _outside, moves = area
    real_stat, real_fstat = os.stat, os.fstat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    monkeypatch.setattr(os, "fstat", lambda *a, **k: _NoInode(real_fstat(*a, **k)))
    twice = [Move(moves[0].staged, moves[0].target, "frame 1"),
             Move(moves[1].staged, moves[0].target, "frame 2")]
    with pytest.raises(PlacementFailed, match="frame 1 and frame 2 name one file"):
        place(twice, overwrite=True)


# ---------------------------------------------------------------- review round 32
def _hook_before(monkeypatch, moves, index, action):
    """Run `action` just before `moves[index]` is placed."""
    real = placement._place_one

    def hooked(folder, move, **kwargs):
        if move is moves[index]:
            action()
        return real(folder, move, **kwargs)
    monkeypatch.setattr(placement, "_place_one", hooked)


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing modes")
def test_a_placed_file_can_be_read_by_others_while_the_call_holds_it(area, monkeypatch):
    """LOW 1: the handle kept on each placed file shuts no reader out (measured before the
    change: Python's open got Errno 13 and a share-read CreateFile WinError 32), and the
    folder still cannot be renamed while it is held."""
    import _winapi

    _stage, dest, _outside, moves = area
    seen = {}

    def read_it():
        seen["python"] = (dest / "f0.png").read_bytes()
        # GENERIC_READ, share read only, OPEN_EXISTING: the strictest ordinary reader.
        handle = _winapi.CreateFile(str(dest / "f0.png"), 0x80000000, 0x1, 0, 3, 0x80, 0)
        _winapi.CloseHandle(handle)
        seen["share_read"] = True
        try:
            dest.rename(dest.with_name("dest_moved"))
            seen["renamed"] = True
        except PermissionError:
            seen["renamed"] = False
    _hook_before(monkeypatch, moves, 2, read_it)
    place(moves, overwrite=False)
    assert seen == {"python": b"new0", "share_read": True, "renamed": False}


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_placed_file_deleted_by_someone_else_fails_the_call_naming_it(area, monkeypatch,
                                                                        overwrite):
    """LOW 1: it used to be counted as written. Without overwrite the rest is rolled back;
    with overwrite the others stay and are what `placed` lists."""
    _stage, dest, _outside, moves = area
    _hook_before(monkeypatch, moves, 2, lambda: os.unlink(dest / "f0.png"))
    with pytest.raises(PlacementFailed, match="something else removed or replaced it") as caught:
        place(moves, overwrite=overwrite)
    failed = caught.value
    assert failed.move is moves[0]
    assert not (dest / "f0.png").exists()
    if overwrite:
        assert failed.placed == [moves[1].target, moves[2].target]
        assert sorted(os.listdir(dest)) == ["f1.png", "f2.png"]
    else:
        assert failed.rolled_back and os.listdir(dest) == []
        # Windows deletes through the handle on whatever is left of it; elsewhere the name
        # is gone and nothing proves the file is, so it is reported.
        assert failed.left == ([] if os.name == "nt" else [moves[0].target])


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_placed_file_replaced_by_someone_else_fails_the_call_and_theirs_stays(area, monkeypatch,
                                                                               overwrite):
    _stage, dest, _outside, moves = area

    def replace_it():
        _replace_file(dest / "f1.png", b"theirs")
    _hook_before(monkeypatch, moves, 2, replace_it)
    with pytest.raises(PlacementFailed, match="something else removed or replaced it") as caught:
        place(moves, overwrite=overwrite)
    assert caught.value.move is moves[1]
    assert (dest / "f1.png").read_bytes() == b"theirs"
    if overwrite:
        assert caught.value.placed == [moves[0].target, moves[2].target]
    else:
        assert sorted(os.listdir(dest)) == ["f1.png"]


def test_two_placed_files_gone_are_both_counted(area, monkeypatch):
    _stage, dest, _outside, moves = area

    def both():
        os.unlink(dest / "f0.png")
        os.unlink(dest / "f1.png")
    _hook_before(monkeypatch, moves, 2, both)
    with pytest.raises(PlacementFailed, match=r"and so were 1 more") as caught:
        place(moves, overwrite=True)
    assert caught.value.placed == [moves[2].target]


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing modes")
def test_a_rollback_blocked_by_a_reader_reports_the_file_left(area, monkeypatch):
    """A reader that does not share delete (Python's open) keeps the file from being
    deleted; the rollback says so rather than claiming nothing was exported."""
    _stage, dest, _outside, moves = area
    readers = []

    def hold_then_intrude():
        readers.append(open(dest / "f0.png", "rb"))   # noqa: SIM115
        (dest / "f2.png").write_bytes(b"theirs")
    _hook_before(monkeypatch, moves, 2, hold_then_intrude)
    try:
        with pytest.raises(PlacementFailed) as caught:
            place(moves, overwrite=False)
    finally:
        for reader in readers:
            reader.close()
    assert caught.value.left == [moves[0].target]
    assert sorted(os.listdir(dest)) == ["f0.png", "f2.png"]


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError,
                                   lambda: OSError(errno.EIO, "I/O error")])
def test_the_temporary_name_is_removed_on_every_way_out_before_the_replace(area, monkeypatch,
                                                                          error):
    """LOW 4: only a killed process can leave `.asemcp-*.tmp` in the destination."""
    _stage, dest, _outside, moves = area

    def fail(*_a, **_k):
        raise error()
    monkeypatch.setattr(placement, "_replace", fail)
    with pytest.raises((KeyboardInterrupt, RuntimeError, OSError, PlacementFailed)):
        place(moves, overwrite=True)
    assert os.listdir(dest) == []


def test_the_temporary_name_is_removed_when_its_own_check_fails(area, monkeypatch):
    _stage, dest, _outside, moves = area
    real = placement._landed

    def refuse_the_temp(folder, move, handle, ident, **kwargs):
        if move.target.name.startswith(".asemcp-"):
            raise KeyboardInterrupt
        return real(folder, move, handle, ident, **kwargs)
    monkeypatch.setattr(placement, "_landed", refuse_the_temp)
    with pytest.raises(KeyboardInterrupt):
        place(moves, overwrite=True)
    assert os.listdir(dest) == []


def test_on_a_volume_without_inodes_a_placed_file_turned_into_a_folder_is_caught(area,
                                                                                 monkeypatch):
    _stage, dest, _outside, moves = area
    real_stat, real_fstat, real_lstat = os.stat, os.fstat, os.lstat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    monkeypatch.setattr(os, "fstat", lambda *a, **k: _NoInode(real_fstat(*a, **k)))
    monkeypatch.setattr(os, "lstat", lambda *a, **k: _NoInode(real_lstat(*a, **k)))

    def to_folder():
        os.unlink(dest / "f0.png")
        os.mkdir(dest / "f0.png")
    _hook_before(monkeypatch, moves, 2, to_folder)
    with pytest.raises(PlacementFailed, match="something else removed or replaced it") as caught:
        place(moves, overwrite=True)
    assert caught.value.move is moves[0]


def test_on_a_volume_without_inodes_a_folder_swapped_after_placing_is_caught(area, monkeypatch):
    """The name still holds a plain file, but the folder now leads elsewhere: by path."""
    _stage, dest, outside, moves = area
    for n in range(3):
        (outside / f"f{n}.png").write_bytes(b"outside")
    real_stat, real_fstat, real_lstat = os.stat, os.fstat, os.lstat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    monkeypatch.setattr(os, "fstat", lambda *a, **k: _NoInode(real_fstat(*a, **k)))
    monkeypatch.setattr(os, "lstat", lambda *a, **k: _NoInode(real_lstat(*a, **k)))
    real_check = placement._not_ours

    def swap_then_check(done):
        _swap_to(dest, outside)
        return real_check(done)
    monkeypatch.setattr(placement, "_not_ours", swap_then_check)
    try:
        with pytest.raises(PlacementFailed, match="something else removed or replaced it"):
            place(moves, overwrite=True)
    finally:
        _swap_back(dest)
    assert all((outside / f"f{n}.png").read_bytes() == b"outside" for n in range(3))



def test_with_overwrite_files_whose_folder_was_swapped_away_are_not_reported_written(area,
                                                                                    monkeypatch):
    """Review round 32 probe (ow_window): the destination renamed aside part-way and a link
    put in its place. The files already placed are in the renamed folder, not at their
    paths, so they are not listed as written."""
    _stage, dest, outside, moves = area
    _hook_before(monkeypatch, moves, 2, lambda: _swap_to(dest, outside))
    try:
        with pytest.raises(PlacementFailed) as caught:
            place(moves, overwrite=True)
    finally:
        _swap_back(dest)
    assert caught.value.placed == []
    assert sorted(os.listdir(dest)) == ["f0.png", "f1.png"]
    assert os.listdir(outside) == []


# ---------------------------------------------------------------- review round 33
@pytest.mark.skipif(os.name == "nt", reason="directory descriptors are POSIX'")
def test_staged_files_are_read_through_the_folder_the_check_held(area):
    """MEDIUM 1b: with the staging folder held open, the files are read from it even
    after its path is swapped for another folder; the swap neither feeds other bytes in
    nor turns into a FileNotFoundError."""
    stage, dest, _outside, moves = area
    fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        stage.rename(stage.with_name("stage_aside"))
        stage.mkdir()
        for n in range(3):
            (stage / f"{n:05d}.png").write_bytes(b"swapped")
        held = [Move(m.staged, m.target, m.said, m.source, fd) for m in moves]
        assert place(held, overwrite=False) == [m.target for m in moves]
    finally:
        os.close(fd)
    assert [(dest / f"f{n}.png").read_bytes() for n in range(3)] == [b"new0", b"new1", b"new2"]


@pytest.mark.parametrize("held", [False, True])
def test_a_staged_file_gone_before_it_is_read_is_reported_as_changed(area, held):
    stage, _dest, _outside, moves = area
    if held and os.name == "nt":
        pytest.skip("directory descriptors are POSIX'")
    fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY) if held else None
    try:
        os.unlink(moves[1].staged)
        use = [Move(m.staged, m.target, m.said, m.source, fd) for m in moves]
        with pytest.raises(PlacementFailed, match="changed after it was checked"):
            place(use, overwrite=False)
    finally:
        if fd is not None:
            os.close(fd)


def test_a_file_stamp_tells_a_recreated_file_apart(tmp_path):
    """The stamp: (device, file ID) on Windows, where NTFS's sequence number keeps a new
    file's ID different; (device, inode, change time) on POSIX, where the inode is reused
    at once (measured on ext4)."""
    path = tmp_path / "a.png"
    path.write_bytes(b"x")
    first = file_stamp(os.lstat(path))
    path.unlink()
    path.write_bytes(b"y")
    second = file_stamp(os.lstat(path))
    assert first != second
    assert len(first) == (2 if os.name == "nt" else 4)
    assert file_stamp(_NoInode(os.lstat(path))) is None


@pytest.mark.skipif(os.name == "nt", reason="the change time and size are POSIX' stamp")
def test_a_file_stamp_tells_apart_a_new_size_within_one_clock_tick(tmp_path, monkeypatch):
    """LOW 3: with the change time frozen (a coarse clock), a new file of another size on
    the same inode still differs; one of the same size does not, the documented limit."""
    path = tmp_path / "a.png"
    path.write_bytes(b"x")
    real = os.lstat(path)

    class Frozen:
        def __init__(self, size):
            self.size = size

        def __getattr__(self, name):
            return self.size if name == "st_size" else getattr(real, name)
    assert file_stamp(Frozen(2)) != file_stamp(Frozen(1))
    assert file_stamp(Frozen(1)) == file_stamp(real)


def test_on_a_volume_without_inodes_a_temporary_name_taken_over_is_not_removed(area,
                                                                               monkeypatch):
    """With no identity to check, a name is never removed on the strength of one: here
    the temporary name now holds someone else's file when the replace fails, and it is
    left alone (only this call's handle, on Windows, could remove this call's file)."""
    _stage, dest, _outside, moves = area
    real_stat, real_fstat, real_lstat = os.stat, os.fstat, os.lstat
    monkeypatch.setattr(os, "stat", lambda *a, **k: _NoInode(real_stat(*a, **k)))
    monkeypatch.setattr(os, "fstat", lambda *a, **k: _NoInode(real_fstat(*a, **k)))
    monkeypatch.setattr(os, "lstat", lambda *a, **k: _NoInode(real_lstat(*a, **k)))
    monkeypatch.setattr(placement._Handle, "delete", lambda self: False)
    taken = []

    def take_over_then_fail(folder, temp, name):
        os.rename(dest / temp, dest / "ours_moved.png")
        (dest / temp).write_bytes(b"theirs")
        taken.append(temp)
        raise OSError(errno.EIO, "I/O error")
    monkeypatch.setattr(placement, "_replace", take_over_then_fail)
    with pytest.raises(PlacementFailed):
        place(moves[:1], overwrite=True)
    assert (dest / taken[0]).read_bytes() == b"theirs"


# ---------------------------------------------------------------- review round 34
def _swap_on_check(monkeypatch, dest, outside, at, back_at=None):
    """Swap the destination for a link to `outside` right after the `at`-th folder check
    passes (1: opening the folder; then, per file, the check before it and the one after
    it is written), and, with `back_at`, swap it back just before that later check."""
    real = placement._Folder.check
    calls = [0]

    def check(self):
        calls[0] += 1
        if calls[0] == back_at:
            _swap_back(dest)
        real(self)
        if calls[0] == at:
            _swap_to(dest, outside)
    monkeypatch.setattr(placement._Folder, "check", check)


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses to move a folder with a held file")
@pytest.mark.parametrize("overwrite", [False, True])
def test_a_folder_swapped_just_after_the_check_that_follows_the_write_is_caught(
        area, monkeypatch, overwrite):
    """LOW 1: the swap lands after the check that follows the write, so the name leads
    through the link. That used to be read as the name replaced by a link: nothing was
    removed or reported, and the file sat in the moved folder while the export said
    nothing was exported. It is removed through the folder held open and the failure
    says where it was."""
    _stage, dest, outside, moves = area
    (outside / "keep.png").write_bytes(b"outside")
    if overwrite:
        for n in range(3):
            (dest / f"f{n}.png").write_bytes(b"old")
    _swap_on_check(monkeypatch, dest, outside, at=3)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=overwrite)
    failed = caught.value
    assert "in the folder that was at" in failed.reason and "it was removed again" in failed.reason
    assert failed.left == [] and failed.placed == []
    moved = dest.with_name("dest_moved")
    assert sorted(os.listdir(moved)) == (["f0.png", "f1.png", "f2.png"] if overwrite else [])
    assert all((moved / n).read_bytes() == b"old" for n in os.listdir(moved))
    assert os.listdir(outside) == ["keep.png"]


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses to move a folder with a held file")
def test_a_folder_swapped_out_and_back_between_the_checks_leaves_the_file_in_place(area,
                                                                                    monkeypatch):
    """The name led through a link for a moment, but by the second look the folder is the
    one held open again and holds this call's file at the name: it is in place."""
    _stage, dest, outside, moves = area
    _swap_on_check(monkeypatch, dest, outside, at=3, back_at=4)
    assert place(moves, overwrite=False) == [m.target for m in moves]
    assert [(dest / f"f{n}.png").read_bytes() for n in range(3)] == [b"new0", b"new1", b"new2"]
    assert os.listdir(outside) == []


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_placed_file_changed_in_place_by_another_program_is_left_and_named(area, monkeypatch,
                                                                            overwrite):
    """LOW 2: on POSIX a change to a placed file's metadata (here utime; chmod, a hard
    link or setxattr alike) moves its change time, and it can no longer be told from a
    new file given the same inode. The export still fails, but says the file was changed
    by another program and leaves it where it is in both modes, never removing it. On
    Windows the stamp is the file ID alone, so the same change is no change."""
    _stage, dest, _outside, moves = area
    _hook_before(monkeypatch, moves, 2, lambda: os.utime(dest / "f0.png", (1, 1)))
    if os.name == "nt":
        assert place(moves, overwrite=overwrite) == [m.target for m in moves]
        return
    with pytest.raises(PlacementFailed, match="another program changed it") as caught:
        place(moves, overwrite=overwrite)
    failed = caught.value
    assert failed.move is moves[0] and failed.changed == [moves[0].target]
    assert "the two cannot be told apart" in failed.reason and "left as it is" in failed.reason
    assert (dest / "f0.png").read_bytes() == b"new0", "left in place"
    if overwrite:
        assert failed.placed == [moves[1].target, moves[2].target]
    else:
        assert failed.left == [] and sorted(os.listdir(dest)) == ["f0.png"]


def test_a_placed_file_changed_in_place_is_left_by_a_rollback_for_another_reason(area,
                                                                               monkeypatch):
    """The rollback after a later failure leaves a changed file too, and says so."""
    _stage, dest, _outside, moves = area

    def change_then_intrude():
        os.utime(dest / "f0.png", (1, 1))
        (dest / "f2.png").write_bytes(b"theirs")
    _hook_before(monkeypatch, moves, 2, change_then_intrude)
    with pytest.raises(PlacementFailed, match="a file appeared") as caught:
        place(moves, overwrite=False)
    if os.name == "nt":
        assert caught.value.changed == [] and sorted(os.listdir(dest)) == ["f2.png"]
    else:
        assert caught.value.changed == [moves[0].target] and caught.value.left == []
        assert sorted(os.listdir(dest)) == ["f0.png", "f2.png"]


@pytest.mark.skipif(os.name == "nt", reason="directory descriptors are POSIX'")
def test_a_staged_name_that_is_a_link_is_not_followed(area, tmp_path):
    """LOW 7: the staged file is opened through the held folder with O_NOFOLLOW, so a
    link at its name is refused (ELOOP) rather than read, even with nothing to compare
    its identity against."""
    stage, dest, _outside, moves = area
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"secret")
    os.unlink(stage / "00000.png")
    (stage / "00000.png").symlink_to(secret)
    fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY)
    try:
        move = Move(moves[0].staged, moves[0].target, moves[0].said, None, fd)
        with pytest.raises(placement._Changed, match="changed after it was checked") as caught:
            placement._read_staged(move)
    finally:
        os.close(fd)
    assert isinstance(caught.value.__cause__, OSError)
    assert caught.value.__cause__.errno == errno.ELOOP
    assert os.listdir(dest) == []


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses to move a folder with a held file")
def test_with_overwrite_a_file_already_renamed_onto_its_name_in_a_moved_folder_is_kept(
        area, monkeypatch):
    """The folder is swapped just after the check that follows the rename: the new file
    has already replaced the old one in the real folder (moved away). Removing it would
    leave neither, so it stays there and the failure says so; nothing goes outside."""
    _stage, dest, outside, moves = area
    for n in range(3):
        (dest / f"f{n}.png").write_bytes(b"old")
    _swap_on_check(monkeypatch, dest, outside, at=4)
    with pytest.raises(PlacementFailed) as caught:
        place(moves, overwrite=True)
    reason = caught.value.reason
    assert "the file replaced f0.png in the folder that was at" in reason
    assert reason.endswith("it was left there") and caught.value.placed == []
    moved = dest.with_name("dest_moved")
    assert sorted(os.listdir(moved)) == ["f0.png", "f1.png", "f2.png"]
    assert [(moved / f"f{n}.png").read_bytes() for n in range(3)] == [b"new0", b"old", b"old"]
    assert os.listdir(outside) == []
