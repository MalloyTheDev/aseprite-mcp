"""scripts/verify_showcase.py, the parts that need no editor (pure tier).

Its table of generators and published files is the one thing a regeneration run cannot
check about itself: a generator or an image missing from it is never compared, and the
run reports a pass. So the table is held to the scripts that exist, the images that are
committed, and the README that documents both.

Generator scripts and images are counted the same way: every file git tracks or would add
(untracked and not ignored). A check that read tracked files only passed on a tree where a
new script or image was still untracked and failed the moment it was committed, so the
answer before and after a commit is now the same. A file that is ignored is never
committed, so it is not counted; that also is the same answer before and after.

Outside a repository of its own (an unpacked sdist, or one unpacked inside some other
repository that ignores it) there is no index to ask, and every file on disk counts.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "verify_showcase.py"
README = REPO / "scripts" / "showcase" / "README.md"


# Git sets these for the hooks it runs, and they point every git command at the repository
# being committed to. A hook that runs this suite would otherwise have the temporary
# repository below staged into the contributor's own index.
_REPOSITORY_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                         "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                         "GIT_NAMESPACE", "GIT_PREFIX")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    """Run git on the repository that holds `root`, whatever git itself was told."""
    env = {k: v for k, v in os.environ.items() if k not in _REPOSITORY_VARIABLES}
    return subprocess.run(["git", *args], cwd=root, env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)


def _own_repository(root: Path) -> bool:
    """Whether `root` is the top of a git work tree. A tree unpacked inside another
    repository is not: that repository may ignore it, and asking it would count nothing."""
    if shutil.which("git") is None:
        return False
    proc = _git(root, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return False
    top = proc.stdout.strip()
    return os.path.normcase(str(Path(top).resolve())) == os.path.normcase(str(root.resolve()))


def _present(root: Path, directory: str, pattern: str = "*") -> set[Path]:
    """The files directly inside `directory` matching `pattern` that git tracks or would
    add (untracked and not ignored). Outside a repository of its own, or with no git on
    PATH, every file on disk."""
    on_disk = {p for p in (root / directory).glob(pattern) if p.is_file()}
    if not _own_repository(root):
        return on_disk
    proc = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                "--", directory)
    if proc.returncode != 0:
        return on_disk
    return on_disk & {root / name for name in proc.stdout.split("\0") if name}


@pytest.fixture(scope="module")
def verify():
    spec = importlib.util.spec_from_file_location("verify_showcase", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_generator_script_is_run(verify):
    scripts = {p.stem for p in _present(REPO, "scripts/showcase", "*.py")}
    unlisted = scripts - set(verify.GENERATORS) - set(verify.HELPERS)
    assert not unlisted, (
        f"scripts/showcase has generators verify_showcase.py does not run: {sorted(unlisted)}."
        " Add them to GENERATORS (with the files they publish) or to HELPERS.")
    gone = (set(verify.GENERATORS) | set(verify.HELPERS)) - scripts
    assert not gone, f"verify_showcase.py lists scripts that do not exist: {sorted(gone)}"


def test_every_published_file_is_committed_and_compared(verify):
    published = [dest for outs in verify.PUBLISHED.values() for _, dest in outs]
    assert len(published) == len(set(published)), "a committed path is listed twice"
    absent = [p for p in [*published, *verify.HAND_MADE] if not (REPO / p).is_file()]
    assert not absent, f"listed as published but not in the repository: {absent}"
    present = {f"docs/assets/showcase/{p.name}" for p in _present(REPO, "docs/assets/showcase")}
    uncompared = sorted(present - set(published) - set(verify.HAND_MADE))
    assert not uncompared, (
        f"showcase images no generator in verify_showcase.py accounts for: {uncompared}")


@pytest.fixture
def copy_of_the_showcase(verify, tmp_path, monkeypatch):
    """A repository holding exactly what the table lists, tracked, for the table tests to
    be pointed at. Returns its root and a function that stages a path in it."""
    if shutil.which("git") is None:
        pytest.skip("needs git on PATH to build a repository to look at")
    scripts = tmp_path / "scripts" / "showcase"
    scripts.mkdir(parents=True)
    for name in (*verify.GENERATORS, *verify.HELPERS):
        (scripts / f"{name}.py").write_text("", encoding="utf-8")
    for dest in [*(d for outs in verify.PUBLISHED.values() for _, d in outs), *verify.HAND_MADE]:
        (tmp_path / dest).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / dest).write_bytes(b"")

    def git(*args: str) -> None:
        proc = _git(tmp_path, *args)
        assert proc.returncode == 0, proc.stderr

    git("init", "-q")
    git("add", "--", ".")
    monkeypatch.setattr(sys.modules[__name__], "REPO", tmp_path)
    return tmp_path, git


def test_a_generator_not_yet_added_is_held_to_the_table_all_the_same(verify, copy_of_the_showcase):
    """Issue 322: a new generator passed until `git add` and failed after. It is now held
    to the table before it is added, the same answer as after."""
    root, _ = copy_of_the_showcase
    test_every_generator_script_is_run(verify)                         # clean to begin with
    (root / "scripts" / "showcase" / "drawing_it_now.py").write_text("", encoding="utf-8")

    with pytest.raises(AssertionError, match="drawing_it_now"):
        test_every_generator_script_is_run(verify)


def test_an_ignored_file_in_the_showcase_folders_is_not_counted(verify, copy_of_the_showcase):
    """Ignored files are never committed: not counted before a commit, nor after."""
    root, _ = copy_of_the_showcase
    (root / ".gitignore").write_text("*.tmp.png\nscratch_*.py\n", encoding="utf-8")
    (root / "docs" / "assets" / "showcase" / "editor_backup.tmp.png").write_bytes(b"")
    (root / "scripts" / "showcase" / "scratch_idea.py").write_text("", encoding="utf-8")

    test_every_published_file_is_committed_and_compared(verify)
    test_every_generator_script_is_run(verify)


def test_an_image_not_yet_added_is_reported_all_the_same(verify, copy_of_the_showcase):
    """The blind spot this closes: the check read only tracked files, so an image that
    nothing accounted for passed until it was committed and failed after."""
    root, _ = copy_of_the_showcase
    test_every_published_file_is_committed_and_compared(verify)       # clean to begin with
    (root / "docs" / "assets" / "showcase" / "drawing_it_now.png").write_bytes(b"")

    with pytest.raises(AssertionError, match=r"drawing_it_now\.png"):
        test_every_published_file_is_committed_and_compared(verify)


def test_the_hand_made_list_holds_exactly_the_screenshot_with_a_reason(verify):
    """Nothing else can hide in it: it is pinned here, so adding an image means changing
    this test as well, and an image a generator publishes cannot also be declared hand-made."""
    assert set(verify.HAND_MADE) == {"docs/assets/showcase/studio.png"}
    generated = {dest for outs in verify.PUBLISHED.values() for _, dest in outs}
    assert not generated & set(verify.HAND_MADE)
    for path, (pinned, reason) in verify.HAND_MADE.items():
        assert (REPO / path).is_file(), path
        assert len(reason) > 40 and "cannot be rebuilt" in reason, path
        assert re.fullmatch(r"[0-9a-f]{64}", pinned), path


def test_the_screenshot_on_disk_is_the_pinned_one(verify):
    """Issue 322: the hand-made screenshot was compared with nothing."""
    import hashlib

    for path, (pinned, _reason) in verify.HAND_MADE.items():
        assert hashlib.sha256((REPO / path).read_bytes()).hexdigest() == pinned, (
            f"{path} changed; if that is meant, change its SHA-256 in HAND_MADE with it")


def test_the_studio_group_runs_replay_and_names_the_nine_pieces(verify, tmp_path):
    command = verify._command("studio", tmp_path)
    assert command[1].replace("\\", "/").endswith("scripts/showcase/studio/replay.py")
    assert "--all" in command and str(tmp_path / "studio-images") in command
    written = [w for w, _ in verify.STUDIO]
    assert len(written) == 9 and all(w.startswith("studio_") for w in written)
    data = {p.stem for p in (SCRIPT.parent / "showcase" / "studio" / "data").glob("*.json")}
    assert {w[len("studio_"):].rsplit(".", 1)[0] for w in written} == data


def test_the_mcp_group_replays_its_own_data_and_names_the_nine_pieces(verify, tmp_path):
    command = verify._command("mcp", tmp_path)
    assert command[1].replace("\\", "/").endswith("scripts/showcase/studio/replay.py")
    assert "--all" in command and str(tmp_path / "mcp-images") in command
    data_dir = Path(command[command.index("--data") + 1])
    assert data_dir == SCRIPT.parent / "showcase" / "mcp" / "data"
    assert command[command.index("--prefix") + 1] == "mcp_"
    written = [w for w, _ in verify.MCP]
    assert len(written) == 9 and all(w.startswith("mcp_") for w in written)
    data = {p.stem for p in data_dir.glob("*.json")}
    assert {w[len("mcp_"):].rsplit(".", 1)[0] for w in written} == data
    # the same nine prompts, one image kind per piece as the studio set has
    assert [w[len("mcp_"):] for w in written] == [w[len("studio_"):] for w, _ in verify.STUDIO]


def test_once_added_a_generator_and_its_image_must_be_listed(verify, copy_of_the_showcase):
    """The other half: `git add` is the point at which the table has to account for it."""
    root, git = copy_of_the_showcase
    (root / "scripts" / "showcase" / "just_added.py").write_text("", encoding="utf-8")
    (root / "docs" / "assets" / "showcase" / "just_added.png").write_bytes(b"")
    git("add", "--", "scripts/showcase/just_added.py", "docs/assets/showcase/just_added.png")

    with pytest.raises(AssertionError, match="just_added"):
        test_every_generator_script_is_run(verify)
    with pytest.raises(AssertionError, match=r"just_added\.png"):
        test_every_published_file_is_committed_and_compared(verify)


def test_git_is_asked_about_this_tree_even_inside_a_hook(copy_of_the_showcase, tmp_path_factory,
                                                         monkeypatch):
    """Git exports GIT_DIR and GIT_INDEX_FILE to hooks. Left in place they would aim the
    question, and the `git add` above, at the repository being committed to."""
    root, git = copy_of_the_showcase
    elsewhere = tmp_path_factory.mktemp("another-repository")
    assert _git(elsewhere, "init", "-q").returncode == 0
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(elsewhere / ".git" / "index"))

    (root / "scripts" / "showcase" / "added_in_a_hook.py").write_text("", encoding="utf-8")
    git("add", "--", "scripts/showcase/added_in_a_hook.py")
    names = {p.name for p in _present(root, "scripts/showcase", "*.py")}

    assert "added_in_a_hook.py" in names and len(names) > 1
    assert _git(elsewhere, "ls-files").stdout == "", "the other repository's index was written"


def test_outside_a_checkout_every_file_on_disk_counts(tmp_path, monkeypatch):
    """An unpacked sdist has no index to ask, and silence there would hide a real gap."""
    (tmp_path / "showcase").mkdir()
    (tmp_path / "showcase" / "one.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    assert {p.name for p in _present(tmp_path, "showcase", "*.py")} == {"one.py"}


def test_with_no_git_on_path_every_file_on_disk_counts(tmp_path, monkeypatch):
    (tmp_path / "showcase").mkdir()
    (tmp_path / "showcase" / "one.png").write_bytes(b"")
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("git was run"))

    assert {p.name for p in _present(tmp_path, "showcase")} == {"one.png"}


def test_a_tree_unpacked_inside_a_repository_that_ignores_it_counts_every_file(tmp_path):
    """Issue 322: asked from inside, the outer repository lists nothing (it ignores the
    tree), and the images check passed with nothing counted."""
    if shutil.which("git") is None:
        pytest.skip("needs git on PATH to build the outer repository")
    assert _git(tmp_path, "init", "-q").returncode == 0
    (tmp_path / ".gitignore").write_text("unpacked/\n", encoding="utf-8")
    inner = tmp_path / "unpacked"
    (inner / "showcase").mkdir(parents=True)
    (inner / "showcase" / "image.png").write_bytes(b"")

    assert not _own_repository(inner)
    assert {p.name for p in _present(inner, "showcase")} == {"image.png"}


def test_the_table_matches_the_showcase_readme(verify):
    """Loose on purpose: each generator, each name it writes and each name it is
    committed under has to appear in the README, so a rename on either side fails here
    without pinning the README's layout."""
    text = README.read_text(encoding="utf-8")
    absent = []
    for name, outs in verify.PUBLISHED.items():
        absent += ([f"{name}.py"] if f"{name}.py" not in text and name not in ("studio", "mcp")
                   else [])
        for written, dest in outs:
            absent += [w for w in (written, Path(dest).name) if w not in text]
            if Path(dest).parent.as_posix() + "/" not in text:
                absent.append(dest)
    assert not absent, f"in verify_showcase.py but not in scripts/showcase/README.md: {absent}"


def test_it_refuses_without_an_editor(tmp_path):
    env = dict(os.environ, ASEPRITE_PATH=str(tmp_path / "nowhere" / "aseprite"))
    proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=REPO, env=env,
                          capture_output=True, text=True, timeout=120)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 2, out
    assert "Aseprite was not found" in out and "nothing was compared" in out, out
    assert "identical" not in out.lower() and "PASS" not in out, out


# --- main()'s comparison loop, with a fake editor and fake generators ---------------------


def _fake_run(verify, wrong=()):
    """A subprocess.run that stands in for every group: it writes each file the group
    publishes into the workspace, with the bytes the repository holds unless `wrong`."""
    def run(command, cwd=None, env=None, **_kwargs):
        workspace = Path(env["ASEPRITE_MCP_WORKSPACE"])
        if command[1].replace("\\", "/").endswith("studio/replay.py"):
            name = "mcp" if "--data" in command else "studio"
            out = Path(command[command.index("--out") + 1])
        else:
            name, out = Path(command[1]).stem, workspace
        out.mkdir(parents=True, exist_ok=True)
        for written, dest in verify.PUBLISHED[name]:
            (out / written).write_bytes(b"other" if dest in wrong else dest.encode())
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


@pytest.fixture
def faked(verify, tmp_path, monkeypatch):
    """main() pointed at a repository whose every image holds its own path as bytes, both
    in the working tree and at HEAD, and the screenshot its pinned hash's preimage."""
    root = tmp_path / "repo"
    committed: dict[str, bytes] = {}
    for outs in verify.PUBLISHED.values():
        for _written, dest in outs:
            (root / dest).parent.mkdir(parents=True, exist_ok=True)
            (root / dest).write_bytes(dest.encode())
            committed[dest] = dest.encode()
    screenshot = b"a screenshot"
    for path in verify.HAND_MADE:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(screenshot)
        committed[path] = screenshot
    import hashlib
    monkeypatch.setattr(verify, "HAND_MADE", {
        path: (hashlib.sha256(screenshot).hexdigest(), reason)
        for path, (_pin, reason) in verify.HAND_MADE.items()})
    monkeypatch.setattr(verify, "PROJECT_ROOT", root)
    monkeypatch.setattr(verify, "_committed", lambda path: committed.get(path))
    monkeypatch.setattr(verify, "_editor", lambda: ("aseprite", "Aseprite 0"))
    monkeypatch.setattr(verify.subprocess, "run", _fake_run(verify))
    return root, committed


_SUMMARY = re.compile(r"(\d+) identical, (\d+) different, (\d+) missing of (\d+) published")


def _summary(out: str) -> tuple[int, ...]:
    return tuple(int(n) for n in _SUMMARY.search(out).groups())


def test_a_full_run_compares_every_published_file_the_studio_group_included(verify, faked, capsys):
    """Issue 322: dropping a group from the loop must not still print a pass. The total is
    every file the table publishes plus the hand-made ones."""
    published = sum(len(outs) for outs in verify.PUBLISHED.values())
    assert verify.main([]) == 0
    out = capsys.readouterr().out
    assert _summary(out) == (published + len(verify.HAND_MADE), 0, 0,
                             published + len(verify.HAND_MADE))
    assert out.count("IDENTICAL  docs/assets/showcase/studio_") == len(verify.STUDIO)
    assert out.count("IDENTICAL  docs/assets/showcase/mcp_") == len(verify.MCP)
    assert "PASS" in out


def test_only_studio_runs_the_studio_group_alone(verify, faked, capsys):
    assert verify.main(["--only", "studio"]) == 0
    out = capsys.readouterr().out
    assert _summary(out) == (len(verify.STUDIO), 0, 0, len(verify.STUDIO))
    assert "[studio] ok" in out and "[orb]" not in out and "hand-made" not in out


def test_only_mcp_runs_the_mcp_group_alone(verify, faked, capsys):
    assert verify.main(["--only", "mcp"]) == 0
    out = capsys.readouterr().out
    assert _summary(out) == (len(verify.MCP), 0, 0, len(verify.MCP))
    assert "[mcp] ok" in out and "[studio]" not in out and "hand-made" not in out


def test_a_working_tree_image_that_differs_from_the_run_fails(verify, faked, capsys):
    """Issue 322, measured before the fix: an image edited in the working tree passed,
    because only the HEAD blob was compared."""
    root, _ = faked
    (root / "docs/assets/showcase/orb.png").write_bytes(b"edited, not committed")
    assert verify.main(["--only", "orb"]) == 1
    out = capsys.readouterr().out
    assert "DIFFERENT  docs/assets/showcase/orb.png (the working-tree copy" in out


def test_a_regenerated_image_not_yet_committed_fails_until_it_is(verify, faked, capsys, monkeypatch):
    root, committed = faked
    monkeypatch.setattr(verify.subprocess, "run", _fake_run(verify, {"docs/assets/showcase/orb.png"}))
    (root / "docs/assets/showcase/orb.png").write_bytes(b"other")
    assert verify.main(["--only", "orb"]) == 1
    assert "the copy committed at HEAD" in capsys.readouterr().out
    committed["docs/assets/showcase/orb.png"] = b"other"
    assert verify.main(["--only", "orb"]) == 0


def test_a_new_image_gives_the_same_answer_before_and_after_it_is_committed(verify, faked, capsys):
    _root, committed = faked
    del committed["docs/assets/showcase/orb.png"]
    assert verify.main(["--only", "orb"]) == 0
    assert "IDENTICAL  docs/assets/showcase/orb.png (not committed yet)" in capsys.readouterr().out
    committed["docs/assets/showcase/orb.png"] = b"docs/assets/showcase/orb.png"
    assert verify.main(["--only", "orb"]) == 0


def test_a_changed_screenshot_fails_against_its_pin(verify, faked, capsys):
    root, _ = faked
    (root / "docs/assets/showcase/studio.png").write_bytes(b"retaken")
    assert verify.main([]) == 1
    assert "hand-made; the working-tree copy is not the pinned one" in capsys.readouterr().out


def test_an_image_the_run_did_not_write_is_missing(verify, faked, capsys, monkeypatch):
    def run(command, cwd=None, env=None, **_kwargs):
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(verify.subprocess, "run", run)
    assert verify.main(["--only", "items"]) == 1
    assert _summary(capsys.readouterr().out) == (0, 0, 1, 1)


def test_a_non_empty_workspace_is_refused(verify, tmp_path, monkeypatch):
    """A leftover image could stand in for one a generator failed to write."""
    (tmp_path / "items.png").write_bytes(b"stale")
    monkeypatch.setattr(verify, "_editor", lambda: ("aseprite", "Aseprite 0"))
    monkeypatch.setattr(verify.subprocess, "run",
                        lambda *a, **k: pytest.fail("a generator ran"))
    assert verify.main(["--workspace", str(tmp_path)]) == 2


def test_the_screenshot_committed_at_head_is_checked_against_its_pin_too(verify, faked, capsys):
    _, committed = faked
    committed["docs/assets/showcase/studio.png"] = b"an older screenshot"
    assert verify.main([]) == 1
    assert "hand-made; the copy committed at HEAD is not the pinned one" in capsys.readouterr().out


def test_an_image_gone_from_the_working_tree_is_missing_even_when_the_run_made_it(verify, faked, capsys):
    root, _ = faked
    (root / "docs/assets/showcase/orb.png").unlink()
    assert verify.main(["--only", "orb"]) == 1
    assert "MISSING    docs/assets/showcase/orb.png (not in the working tree)" in capsys.readouterr().out


PNG_SIGNATURE = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])


# --- git that cannot answer is not git saying "no such file" (round 13) ------------------


def _answers(*codes):
    """A subprocess.run for git that exits with each code in turn."""
    left = list(codes)

    def run(command, **_kwargs):
        assert command[0] == "git"
        code = left.pop(0)
        out = (str(REPO) + "\n").encode() if command[1] == "rev-parse" else b""
        return subprocess.CompletedProcess(command, code, out, b"")
    return run


def _answers_listing(*codes):
    """As `_answers`, with `ls-tree` naming the file, so HEAD holds it."""
    left = list(codes)

    def run(command, **_kwargs):
        code = left.pop(0)
        out = ((str(REPO) + "\n").encode() if command[1] == "rev-parse"
               else b"100644 blob 0\tx" if command[1] == "ls-tree" else b"")
        return subprocess.CompletedProcess(command, code, out, b"")
    return run


def test_a_git_that_fails_is_not_read_as_a_file_never_committed(verify, monkeypatch):
    monkeypatch.setattr(verify, "PROJECT_ROOT", REPO)
    monkeypatch.setattr(verify.subprocess, "run", _answers(128))
    with pytest.raises(verify.GitCannotAnswer, match="not a git repository"):
        verify._committed("docs/assets/showcase/orb.png")
    monkeypatch.setattr(verify.subprocess, "run", _answers(0, 128))
    with pytest.raises(verify.GitCannotAnswer, match="could not list HEAD"):
        verify._committed("docs/assets/showcase/orb.png")
    monkeypatch.setattr(verify.subprocess, "run", _answers(0, 0))
    assert verify._committed("docs/assets/showcase/new.png") is None, "listed nothing: no blob"
    monkeypatch.setattr(verify.subprocess, "run", _answers_listing(0, 0, 128))
    with pytest.raises(verify.GitCannotAnswer, match="could not read"):
        verify._committed("docs/assets/showcase/orb.png")


def test_a_tree_inside_another_repository_cannot_answer_for_head(verify, monkeypatch, tmp_path):
    monkeypatch.setattr(verify, "PROJECT_ROOT", tmp_path)       # git names REPO as the top
    monkeypatch.setattr(verify.subprocess, "run", _answers(0, 0, 0))
    with pytest.raises(verify.GitCannotAnswer, match="inside another repository"):
        verify._committed("docs/assets/showcase/orb.png")


def test_no_git_at_all_cannot_answer(verify, monkeypatch):
    def missing(*_a, **_k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(verify.subprocess, "run", missing)
    with pytest.raises(verify.GitCannotAnswer, match="could not be run"):
        verify._committed("docs/assets/showcase/orb.png")


def test_git_is_asked_about_this_repository_whatever_a_hook_exported(verify, monkeypatch, tmp_path):
    if shutil.which("git") is None:
        pytest.skip("needs git on PATH")
    monkeypatch.setattr(verify, "PROJECT_ROOT", REPO)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "not-a-repository"))
    blob = verify._committed("docs/assets/showcase/orb.png")
    assert blob is not None and blob.startswith(PNG_SIGNATURE), "read from this repository"


def test_when_git_cannot_answer_the_run_says_so_and_compares_the_working_tree(
        verify, faked, capsys, monkeypatch):
    def cannot(_path):
        raise verify.GitCannotAnswer("this tree is inside another repository, not one of its own")

    monkeypatch.setattr(verify, "_committed", cannot)
    assert verify.main(["--only", "orb"]) == 0
    out = capsys.readouterr().out
    assert "(working tree only: git could not say what HEAD holds)" in out
    assert "note: this tree is inside another repository" in out and "PASS" in out


def test_the_old_per_tool_examples_live_in_the_techniques_page_not_the_readme():
    """The README's gallery is the studio and MCP sets; the worked examples of single tools
    moved to docs/TECHNIQUES.md, where each says which tools it demonstrates."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    page = (REPO / "docs" / "TECHNIQUES.md").read_text(encoding="utf-8")
    assert "docs/TECHNIQUES.md" in readme
    for old in ("shading_stages.png", "throw.gif", "zorder_pair.png", "quantize_stages.png",
                "lava.gif", "attack_sheet.png", "smear_stages.png", "item_sheet.png"):
        assert old not in readme and f"assets/showcase/{old}" in page, old
    sections = page.count("\n## ")
    assert sections == page.count("*Tools demonstrated:") == 9
    assert page.count("verify_showcase.py") >= sections
