"""scripts/build_studio.py: what it can be tested for without building anything.

The build itself (PyInstaller, about a minute, needs the `package` dependency group) is
not run here. These pin the parts that decide whether a package is fit to ship: the scan
for what must never be in it (Aseprite above all), the zip and its hash, the refusal on a
platform it does not support, the options, and that the spec and launcher the build reads
exist and name the right entry point. None of it needs Aseprite or PyInstaller installed.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import re
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def build():
    spec = importlib.util.spec_from_file_location("build_studio",
                                                  REPO / "scripts" / "build_studio.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def _make_tree(root: Path, extra: tuple[str, ...] = ()) -> Path:
    """A folder shaped like a good build, plus any extra files given."""
    folder = root / "AsepriteStudio"
    for name in ("Aseprite Studio.exe", "aseprite-studio.exe",
                 "_internal/aseprite_mcp/studio/static/index.html",
                 "_internal/aseprite_mcp/__init__.pyc",
                 "_internal/aseprite_mcp-0.11.0.dist-info/METADATA",
                 "_internal/python312.dll", "_internal/PIL/_imaging.pyd", *extra):
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
    return folder


# -- the scan --------------------------------------------------------------------------------


def test_a_good_build_passes_the_scan(build, tmp_path):
    assert build.scan_folder(_make_tree(tmp_path)) == []


@pytest.mark.parametrize("name", [
    "aseprite.exe", "Aseprite.exe", "_internal/aseprite.exe", "_internal/ASEPRITE.EXE",
    "aseprite", "_internal/aseprite.dll", "_internal/libaseprite.dll", "_internal/libaseprite.so.1",
    "_internal/aseprite/data/strings/en.ini", "tools/Aseprite/readme.txt",
])
def test_anything_that_looks_like_aseprite_itself_fails_the_scan(build, tmp_path, name):
    problems = build.scan_folder(_make_tree(tmp_path, (name,)))
    assert problems, f"{name} got through the scan"
    assert "Aseprite" in problems[0] or "aseprite" in problems[0]


@pytest.mark.parametrize("name", [
    ".env", "_internal/.env", ".env.local", "_internal/key.pem", "id_rsa", "secrets.json",
    "workspace/sprite.png", "_internal/workspace/a.txt", "tests/test_x.py",
    "_internal/tests/test_x.py", ".git/config", ".github/workflows/ci.yml",
    ".studio/conversation.json", ".venv/pyvenv.cfg", "art.aseprite", "uv.lock",
])
def test_files_from_outside_the_dependencies_fail_the_scan(build, tmp_path, name):
    problems = build.scan_folder(_make_tree(tmp_path, (name,)))
    assert problems, f"{name} got through the scan"
    assert any(name.split("/")[-1] in p or name.split("/")[0] in p for p in problems)


@pytest.mark.parametrize("name", [
    "Aseprite Studio.exe", "aseprite-studio.exe", "aseprite_mcp.pyd",
    "_internal/aseprite_mcp/studio/web.pyc", "_internal/aseprite_mcp/core/luagen.pyc",
    "_internal/certifi/cacert.pem.txt", "_internal/pywebview/js/api.js",
])
def test_the_studios_own_files_are_not_mistaken_for_aseprite(build, name):
    assert build.forbidden_reason(name) is None


def test_the_scan_reports_a_missing_executable_and_an_empty_one(build, tmp_path):
    folder = _make_tree(tmp_path)
    (folder / "aseprite-studio.exe").unlink()
    (folder / "Aseprite Studio.exe").write_bytes(b"")
    problems = build.scan_folder(folder)
    assert any("aseprite-studio.exe" in p and "missing" in p for p in problems)
    assert any("Aseprite Studio.exe" in p and "empty" in p for p in problems)


def test_the_scan_reports_a_missing_page(build, tmp_path):
    folder = _make_tree(tmp_path)
    (folder / build.PAGE_FILE).unlink()
    assert any("index.html" in p for p in build.scan_folder(folder))


def test_the_scan_of_a_folder_that_was_never_built_says_so(build, tmp_path):
    problems = build.scan_folder(tmp_path / "nothing")
    assert len(problems) == 1 and "nothing was built" in problems[0]


# -- the zip and its hash --------------------------------------------------------------------


def test_zip_names_carry_the_version_and_platform(build):
    assert build.zip_name("0.11.0", "windows-x64") == "aseprite-studio-0.11.0-windows-x64.zip"


def test_the_zip_holds_every_file_under_one_folder_and_its_hash_is_written(build, tmp_path):
    folder = _make_tree(tmp_path)
    target = tmp_path / "out" / "aseprite-studio-0.11.0-windows-x64.zip"
    digest = build.make_zip(folder, target)

    assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
    expected = sorted(f"AsepriteStudio/{p.relative_to(folder).as_posix()}"
                      for p in folder.rglob("*") if p.is_file())
    assert sorted(names) == expected
    assert all(n.startswith("AsepriteStudio/") for n in names)

    sidecar = target.with_name(target.name + ".sha256")
    raw = sidecar.read_bytes()
    assert raw == f"{digest} *{target.name}\n".encode("ascii"), "one line, LF, sha256sum format"


def test_a_second_zip_replaces_the_first_and_its_hash_follows(build, tmp_path):
    folder = _make_tree(tmp_path)
    target = tmp_path / "a.zip"
    first = build.make_zip(folder, target)
    (folder / "_internal" / "new.dll").write_bytes(b"more")
    second = build.make_zip(folder, target)
    assert first != second
    assert second == build.sha256_of(target)
    assert target.with_name("a.zip.sha256").read_text("ascii").startswith(second)


def test_sha256_of_reads_in_blocks_and_matches_hashlib(build, tmp_path):
    path = tmp_path / "big.bin"
    path.write_bytes(b"ab" * (1 << 20) + b"tail")
    assert build.sha256_of(path) == hashlib.sha256(path.read_bytes()).hexdigest()


def test_human_sizes(build):
    assert build.human(0) == "0 B"
    assert build.human(1536) == "1.5 KB"
    assert build.human(5 * 1024 * 1024) == "5.0 MB"
    assert build.human(3 * 1024**3) == "3.0 GB"


def test_the_launch_ticket_is_hidden_in_what_is_printed(build):
    shown = build._redact("  http://127.0.0.1:5000/?t=abc-DEF_123\n")
    assert "abc" not in shown and "<redacted>" in shown


# -- the platform ----------------------------------------------------------------------------


@pytest.mark.parametrize(("machine", "tag"), [("AMD64", "windows-x64"), ("x86_64", "windows-x64"),
                                              ("ARM64", "windows-arm64")])
def test_windows_gets_a_platform_tag(build, machine, tag):
    assert build.platform_tag("Windows", machine) == tag


@pytest.mark.parametrize("system", ["Linux", "Darwin", ""])
def test_other_platforms_are_refused_with_a_clear_message(build, system):
    with pytest.raises(build.BuildError) as raised:
        build.platform_tag(system, "x86_64")
    assert "Windows only" in str(raised.value)


def test_a_32_bit_windows_is_refused(build):
    with pytest.raises(build.BuildError, match="64-bit"):
        build.platform_tag("Windows", "x86")


def test_main_refuses_on_another_platform_before_doing_anything(build, monkeypatch, capsys):
    monkeypatch.setattr(build.platform, "system", lambda: "Linux")

    def boom(*args, **kwargs):
        raise AssertionError("ran a subprocess on an unsupported platform")

    monkeypatch.setattr(build.subprocess, "run", boom)
    monkeypatch.setattr(build.subprocess, "Popen", boom)
    assert build.main([]) == 1
    err = capsys.readouterr().err
    assert "FAILED" in err and "Windows only" in err


# -- options and version ---------------------------------------------------------------------


def test_options(build):
    parser = build.build_parser()
    defaults = parser.parse_args([])
    assert (defaults.skip_build, defaults.keep) == (False, False)
    both = parser.parse_args(["--skip-build", "--keep"])
    assert (both.skip_build, both.keep) == (True, True)
    with pytest.raises(SystemExit) as raised:
        parser.parse_args(["--no-such-option"])
    assert raised.value.code == 2


def test_there_is_no_way_to_skip_the_checks(build):
    flags = {a.dest for a in build.build_parser()._actions}
    assert not {f for f in flags if "smoke" in f or "scan" in f or "verify" in f}


def test_the_version_is_the_packages(build):
    from aseprite_mcp import __version__

    assert build.package_version() == __version__


def test_the_pinned_pyinstaller_is_the_one_the_lock_holds(build):
    pin = build.pinned_pyinstaller()
    lock = (REPO / "uv.lock").read_text(encoding="utf-8")
    locked = re.search(r'name = "pyinstaller"\nversion = "([^"]+)"', lock)
    assert locked, "uv.lock does not lock pyinstaller; run `uv lock`"
    assert locked.group(1) == pin


def test_pyinstaller_is_in_its_own_group_and_not_a_default_one():
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^package = \["pyinstaller==[^"]+"\]', pyproject, re.M)
    dev = re.search(r"^dev = \[(.*?)^\]", pyproject, re.M | re.S).group(1)
    assert "pyinstaller" not in dev.lower()
    assert "default-groups" not in pyproject, "a default group would put it in every `uv sync`"


# -- the spec and launcher ---------------------------------------------------------------------


def test_the_launcher_calls_the_studios_main_and_nothing_else():
    source = (REPO / "packaging" / "studio_launcher.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert any(n.module == "aseprite_mcp.studio.__main__" and n.names[0].name == "main"
               for n in imports)
    # Output redirection and error dialogs belong to main(), not to the launcher.
    assert "sys.stdout" not in source and "sys.stderr" not in source
    assert "ctypes" not in source and "open(" not in source


def test_the_console_script_and_the_windowless_one_share_an_entry_point():
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    entry = "aseprite_mcp.studio.__main__:main"
    assert re.search(rf'^\[project\.scripts\]\n(?:.*\n)*?aseprite-studio = "{entry}"', pyproject, re.M)
    assert re.search(rf'^\[project\.gui-scripts\]\naseprite-studio-app = "{entry}"', pyproject, re.M)


def test_the_spec_builds_the_launcher_with_both_executables_and_no_upx(build):
    spec = (REPO / "packaging" / "studio.spec").read_text(encoding="utf-8")
    assert "studio_launcher.py" in spec
    assert 'collect_data_files("aseprite_mcp")' in spec, "the page is read from package data"
    assert "upx=True" not in spec and "icon=" not in spec
    assert re.search(r'name="Aseprite Studio",\s*console=False', spec)
    assert re.search(r'name="aseprite-studio",\s*console=True', spec)
    assert f'name="{build.APP_NAME}"' in spec, "the folder the build script checks"
    assert build.GUI_EXE == "Aseprite Studio.exe" and build.CLI_EXE == "aseprite-studio.exe"
    assert 'StringStruct("ProductName", "Aseprite Studio")' in spec
    # Aseprite is never collected, by name or by path.
    assert not re.search(r"collect_\w+\(\s*[\"']aseprite[\"']", spec)


def test_the_build_output_is_not_tracked():
    ignored = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "build/" in ignored and "dist/" in ignored


# -- the check of the windowed executable ----------------------------------------------------
#
# The check itself needs Windows, the built folder and a message box, so it is run by the
# build, not here. These pin what it decides, and that it cleans up whatever fails; the
# process and window functions are replaced, and no window is ever opened.


def _box(build, base, text=None, title="Aseprite Studio"):
    log = build.expected_log(base / "localappdata")
    text = text if text is not None else (
        f"Aseprite Studio is already open on this workspace (process 7): {base}. Switch.\n\n"
        f"The log is at {log}")
    return build.MessageBox(1, title, text), log


def test_the_windowed_option_is_off_by_default_and_can_be_set(build):
    parser = build.build_parser()
    assert parser.parse_args([]).skip_windowed is False
    assert parser.parse_args(["--skip-windowed"]).skip_windowed is True


def test_the_child_environment_is_its_own(build, tmp_path):
    env = build.isolated_env(tmp_path / "w", tmp_path / "t", tmp_path / "l", {
        "ANTHROPIC_API_KEY": "k", "anthropic_base_url": "u", "ASEPRITE_STUDIO_MODEL": "m",
        "ASEPRITE_MCP_WORKSPACE": "elsewhere", "LOCALAPPDATA": "elsewhere", "TEMP": "elsewhere",
        "PATH": "kept", "SystemRoot": "kept"})
    assert not [k for k in env if k.upper().startswith(("ANTHROPIC", "ASEPRITE_STUDIO"))]
    assert env["ASEPRITE_MCP_WORKSPACE"] == str(tmp_path / "w")
    assert env["LOCALAPPDATA"] == str(tmp_path / "l")
    assert env["TEMP"] == env["TMP"] == str(tmp_path / "t")
    assert env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"
    assert env["PATH"] == "kept" and env["SystemRoot"] == "kept"


def test_the_environment_is_built_from_a_copy(build, tmp_path):
    given = {"ANTHROPIC_API_KEY": "k", "PATH": "p"}
    build.isolated_env(tmp_path, tmp_path, tmp_path, given)
    assert given == {"ANTHROPIC_API_KEY": "k", "PATH": "p"}


def test_the_log_the_check_expects_is_where_the_app_puts_it(build, tmp_path):
    from aseprite_mcp.studio import launch

    assert build.expected_log(tmp_path).parts[-3:] == launch.log_path().parts[-3:]
    assert build.expected_log(tmp_path) == tmp_path / "aseprite-mcp" / "logs" / "studio.log"
    assert launch.TITLE == build.BOX_TITLE
    assert build.REFUSAL in Path(REPO / "src/aseprite_mcp/studio/project.py").read_text("utf-8")


def test_a_refusal_that_behaved_has_no_problems(build, tmp_path):
    box, log = _box(build, tmp_path)
    assert build.outcome_problems(box, 1, log, "\nAseprite Studio is already open on this "
                                  "workspace (process 7).\n", tmp_path) == []


@pytest.mark.parametrize("what, expect", [
    ("title", "titled"),
    ("reason", "does not say 'already open"),
    ("nolog", "does not say 'The log is at'"),
    ("emptylog", "names no log path"),
    ("elsewhere", "outside the throwaway folder"),
    ("wrongfile", "not the log under LOCALAPPDATA"),
    ("code", "exited with code 0"),
    ("nofile", "no log was written"),
    ("logreason", "log does not hold"),
    ("ticket", "launch ticket"),
    ("key", "API key"),
])
def test_each_departure_from_the_promise_is_named(build, tmp_path, what, expect):
    box, log = _box(build, tmp_path)
    code, text = 1, "already open on this workspace\n"
    if what == "title":
        box = box._replace(title="Python")
    elif what == "reason":
        box = box._replace(text=f"Something else. The log is at {log}")
    elif what == "nolog":
        box = box._replace(text="already open on this workspace")
    elif what == "emptylog":
        box = box._replace(text="already open on this workspace. The log is at   ")
    elif what == "elsewhere":
        box = box._replace(text="already open on this workspace. The log is at "
                                + str(tmp_path.parent / "other" / "studio.log"))
    elif what == "wrongfile":
        box = box._replace(text="already open on this workspace. The log is at "
                                + str(tmp_path / "localappdata" / "other.log"))
    elif what == "code":
        code = 0
    elif what == "nofile":
        text = None
    elif what == "logreason":
        text = "something unrelated"
    elif what == "ticket":
        text += "http://127.0.0.1:5000/?t=abc123"
    elif what == "key":
        text += "sk-ant-abcdefgh12345"
    problems = build.outcome_problems(box, code, log, text, tmp_path)
    assert len(problems) == 1 and expect in problems[0], problems


class _Proc:
    """A stand-in for a Popen: still running until `exit_code` is set."""

    def __init__(self, exit_code=None, pid=4242, wait_raises=False):
        self.pid, self.exit_code, self.wait_raises = pid, exit_code, wait_raises

    def poll(self):
        return self.exit_code

    def wait(self, timeout=None):
        if self.wait_raises:
            import subprocess

            raise subprocess.TimeoutExpired("x", timeout)
        return self.exit_code


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_waiting_for_the_box_returns_the_first_one_found(build):
    clock, answers = _Clock(), [[], [], ["first", "second"]]
    got = build.wait_for_box(_Proc(), find=lambda pid: answers.pop(0), limit=10,
                             clock=clock, sleep=clock.sleep)
    assert got == "first" and not answers


def test_waiting_for_the_box_gives_up_when_none_comes(build):
    clock = _Clock()
    with pytest.raises(build.BuildError, match="no message box within 5 seconds"):
        build.wait_for_box(_Proc(), find=lambda pid: [], limit=5, clock=clock, sleep=clock.sleep)
    assert clock.now >= 5


def test_waiting_for_the_box_reports_an_exit_without_one(build):
    clock = _Clock()
    with pytest.raises(build.BuildError, match=r"exited \(code 1\) without showing"):
        build.wait_for_box(_Proc(exit_code=1), find=lambda pid: [], limit=5,
                           clock=clock, sleep=clock.sleep)
    assert clock.now == 0


def test_the_windowed_check_is_skipped_with_a_note_off_windows(build, tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("nothing may be started off Windows")

    monkeypatch.setattr(build.subprocess, "Popen", refuse)
    monkeypatch.setattr(build.tempfile, "mkdtemp", refuse)
    lines = build.windowed_check(tmp_path, system="Linux")
    assert len(lines) == 1 and lines[0].startswith("skipped") and "Windows" in lines[0]


class _Rig:
    """Everything the windowed check starts, replaced, with a record of what it did."""

    def __init__(self, build, monkeypatch, tmp_path):
        self.build, self.killed, self.closed, self.running = build, [], [], set()
        self.holder, self.child = _Proc(pid=1), _Proc(exit_code=1, pid=2)
        self.box = self.log_text = None
        self.make_box = True
        monkeypatch.setattr(build.tempfile, "tempdir", str(tmp_path))
        monkeypatch.setattr(build, "_start_console_holder", self.start_holder)
        monkeypatch.setattr(build.subprocess, "Popen", self.popen)
        monkeypatch.setattr(build, "wait_for_box", self.wait)
        monkeypatch.setattr(build, "close_message_box", self.closed.append)
        monkeypatch.setattr(build, "kill_tree", self.killed.append)
        monkeypatch.setattr(build, "pids_of", lambda image: set(self.running))
        monkeypatch.setattr(build, "real_log", lambda environ=None: tmp_path / "real" / "s.log")

    def start_holder(self, exe, workspace, env):
        self.base = workspace.parent
        return self.holder

    def popen(self, cmd, cwd, env, **kw):
        assert "stdout" not in kw and "stderr" not in kw, "a handle would make it a console start"
        self.env = env
        return self.child

    def wait(self, proc):
        box, log = _box(self.build, self.base)
        if self.log_text is not None:
            log.parent.mkdir(parents=True)
            log.write_text(self.log_text, encoding="utf-8")
        return self.box or box


def test_a_windowed_check_that_passes_closes_the_box_and_removes_everything(
        build, monkeypatch, tmp_path):
    rig = _Rig(build, monkeypatch, tmp_path)
    rig.log_text = "Aseprite Studio is already open on this workspace\n"
    lines = build.windowed_check(tmp_path, system="Windows")
    assert len(lines) == 3 and rig.closed == [1]
    assert rig.killed == [rig.child, rig.holder]
    assert not rig.base.exists()
    assert "LOCALAPPDATA" in rig.env and rig.env["LOCALAPPDATA"].startswith(str(rig.base))


def test_a_windowed_check_that_fails_still_stops_both_and_removes_everything(
        build, monkeypatch, tmp_path):
    rig = _Rig(build, monkeypatch, tmp_path)
    rig.log_text = None           # no log: a failure after the box was read and closed
    with pytest.raises(build.BuildError, match="no log was written") as raised:
        build.windowed_check(tmp_path, system="Windows")
    assert "already open on this workspace" in str(raised.value)     # what was seen
    assert rig.killed == [rig.child, rig.holder] and not rig.base.exists()


def test_a_windowed_check_that_never_sees_a_box_stops_both(build, monkeypatch, tmp_path):
    rig = _Rig(build, monkeypatch, tmp_path)

    def none(proc):
        raise build.BuildError("showed no message box within 90 seconds")

    monkeypatch.setattr(build, "wait_for_box", none)
    with pytest.raises(build.BuildError, match="no message box"):
        build.windowed_check(tmp_path, system="Windows")
    assert rig.killed == [rig.child, rig.holder] and not rig.base.exists()
    assert rig.closed == []


def test_a_windowed_check_whose_process_will_not_exit_after_the_box_fails(
        build, monkeypatch, tmp_path):
    rig = _Rig(build, monkeypatch, tmp_path)
    rig.child = _Proc(wait_raises=True)
    with pytest.raises(build.BuildError, match="did not exit within"):
        build.windowed_check(tmp_path, system="Windows")
    assert rig.closed == [1] and rig.child in rig.killed and not rig.base.exists()


def test_a_windowed_check_fails_on_a_leaked_process_and_a_changed_real_log(
        build, monkeypatch, tmp_path):
    rig = _Rig(build, monkeypatch, tmp_path)
    rig.log_text = "already open on this workspace"
    states = iter([None, (1, 2)])           # the real log appears while the check runs
    monkeypatch.setattr(build, "file_state", lambda path: next(states))
    with pytest.raises(build.BuildError, match="real per-user log changed"):
        build.windowed_check(tmp_path, system="Windows")
    rig = _Rig(build, monkeypatch, tmp_path)
    rig.log_text = "already open on this workspace"
    monkeypatch.setattr(build, "file_state", lambda path: None)
    calls = iter([set(), set(), {99}, {99}])        # before: none; after: one left behind
    monkeypatch.setattr(build, "pids_of", lambda image: next(calls))
    with pytest.raises(build.BuildError, match=r"left processes running: \[99\]"):
        build.windowed_check(tmp_path, system="Windows")
    assert not rig.base.exists()
