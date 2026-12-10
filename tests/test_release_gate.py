"""scripts/release_gate.py has to say what it tested (pure tier, no Aseprite).

It exited 0 and printed "PASS integration" on a machine with no editor, where every
editor test had been skipped; it ran `pytest -q` on top of pyproject's `-q`, which drops
the "N passed, M skipped" line; and its unlocked `uv run` rewrote a stale uv.lock in
place. These pin the step construction and the editor preflight without running a gate.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("release_gate",
                                                  REPO / "scripts" / "release_gate.py")
    module = importlib.util.module_from_spec(spec)
    # Registered first: @dataclass looks its own module up in sys.modules.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def _uv_steps(steps):
    return [cmd for _, cmd in steps if cmd[:2] == ["uv", "run"]]


@pytest.mark.parametrize("skip_aseprite", [False, True])
def test_no_step_stacks_a_q_on_the_configured_one(gate, skip_aseprite):
    for name, cmd in gate._steps(skip_aseprite):
        assert "-q" not in cmd and "-qq" not in cmd, (
            f"{name}: pyproject's addopts already has -q, and -qq hides the summary line")


def test_the_gate_runs_every_script_ci_runs(gate):
    """`--skip-aseprite` is documented as everything CI runs. A check CI has and the gate
    lacks means a gate that passes and a pull request that fails."""
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    in_ci = set(re.findall(r"scripts/\w+\.py", workflow))
    assert in_ci, "CI runs no script, so this test is reading the wrong file"
    in_gate = {arg for _, cmd in gate._steps(skip_aseprite=True) for arg in cmd}
    assert in_ci <= in_gate, f"CI runs these and the gate does not: {sorted(in_ci - in_gate)}"


def test_synced_steps_run_from_the_committed_lock(gate):
    steps = _uv_steps(gate._steps(skip_aseprite=False))
    assert steps, "no `uv run` steps were found"
    for cmd in steps:
        assert cmd[2] == "--locked", f"unlocked `uv run` can rewrite uv.lock: {cmd}"


def test_no_sync_still_skips_the_sync(gate):
    for cmd in _uv_steps(gate._steps(skip_aseprite=False, no_sync=True)):
        assert cmd[2] == "--no-sync" and "--locked" not in cmd, cmd


def test_the_editor_step_runs_the_editor_tier_and_lists_skips(gate):
    with_editor = dict(gate._steps(skip_aseprite=False))
    assert with_editor[gate.INTEGRATION][-2:] == ["--run-aseprite", "-rs"]
    without = dict(gate._steps(skip_aseprite=True))
    assert gate.INTEGRATION not in without
    assert not any("--run-aseprite" in cmd for cmd in without.values())


def test_the_showcase_check_is_opt_in(gate):
    assert not any("verify_showcase.py" in " ".join(c) for _, c in gate._steps(False))
    assert any("scripts/verify_showcase.py" in c for _, c in gate._steps(False, showcase=True))


@pytest.mark.parametrize(("line", "counts"), [
    ("1731 passed, 837 skipped in 45.11s", "1731 passed, 837 skipped"),
    ("2566 passed, 2 skipped in 1156.87s (0:19:16)", "2566 passed, 2 skipped"),
    ("===== 2 failed, 1760 passed, 837 skipped in 48.33s =====",
     "2 failed, 1760 passed, 837 skipped"),
    ("1 error in 0.68s", "1 error"),
])
def test_the_pytest_summary_is_read_back(gate, line, counts):
    assert gate._pytest_summary(["....  [100%]", line]) == counts


def test_editor_skips_are_counted_from_the_skip_report(gate):
    lines = [
        "SKIPPED [1] tests\\test_figure.py:770: workspace/ is untracked",
        "SKIPPED [3] tests\\test_tools.py:12: needs --run-aseprite (Aseprite integration test)",
        "SKIPPED [2] tests\\test_golden.py:9: --run-aseprite was given but Aseprite was not "
        "found: no file",
    ]
    assert gate._editor_skips(lines) == 5


def test_an_editor_tier_that_skipped_for_want_of_an_editor_fails(gate, monkeypatch):
    output = ["s" * 40, "SKIPPED [837] tests\\test_tools.py:1: needs --run-aseprite "
              "(Aseprite integration test)", "1731 passed, 837 skipped in 43.50s"]
    monkeypatch.setattr(gate, "_run", lambda cmd, timeout=None: (0, output))
    code, result = gate._run_step(gate.INTEGRATION, ["uv", "run", "pytest"])
    assert code == 0 and not result.ok
    assert result.counts == "1731 passed, 837 skipped"
    assert "837 editor test(s) were skipped" in result.notes[0]


def _probe_with(gate, aseprite_path: str) -> dict:
    env = dict(os.environ, ASEPRITE_PATH=aseprite_path)
    out = subprocess.run([sys.executable, "-c", gate._PROBE], env=env, capture_output=True,
                         text=True, timeout=120, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_preflight_reports_a_missing_editor(gate, tmp_path):
    missing = str(tmp_path / "nowhere" / "aseprite")
    info = _probe_with(gate, missing)
    assert "editor" not in info and missing in info["editor_error"]
    assert gate._editor_line(info).startswith("aseprite NOT FOUND: ")


def test_no_step_runs_when_the_editor_is_missing(gate, tmp_path, monkeypatch, capsys):
    info = _probe_with(gate, str(tmp_path / "nowhere" / "aseprite"))
    ran = []
    monkeypatch.setattr(gate.shutil, "which", lambda name: "uv")
    monkeypatch.setattr(gate, "_probe_target", lambda no_sync: info)
    monkeypatch.setattr(gate, "_run_step", lambda name, cmd, timeout=None: ran.append(name))
    assert gate.main(["--no-sync"]) == 1
    out = capsys.readouterr().out
    assert not ran, f"steps ran with no editor: {ran}"
    assert "aseprite NOT FOUND" in out and "--skip-aseprite" in out
    assert "FAIL  editor preflight" in out


def test_a_failed_probe_is_not_reported_as_a_missing_editor(gate, monkeypatch, capsys):
    """The lock on the console script is an environment problem; telling the reader to
    set ASEPRITE_PATH would send them after the wrong thing."""
    ran = []
    monkeypatch.setattr(gate.shutil, "which", lambda name: "uv")
    monkeypatch.setattr(gate, "_probe_target", lambda no_sync: {"probe_error": "os error 32"})
    monkeypatch.setattr(gate, "_run_step", lambda name, cmd, timeout=None: ran.append(name))
    assert gate.main([]) == 1
    out = capsys.readouterr().out
    assert not ran
    assert "os error 32" in out and "Re-run with --no-sync" in out
    assert "none was found" not in out
    assert "FAIL  environment probe" in out


def test_skip_aseprite_says_the_editor_tier_was_not_run(gate, monkeypatch, capsys):
    def fake_run_step(name, cmd, timeout=None):
        return 0, gate.StepResult(name, True, 0.0, counts="1 passed" if "pytest" in cmd else "")

    monkeypatch.setattr(gate.shutil, "which", lambda name: "uv")
    monkeypatch.setattr(gate, "_probe_target", lambda no_sync: {
        "python": "3.12", "package": "0", "tree": "src", "editor_error": "absent"})
    monkeypatch.setattr(gate, "_run_step", fake_run_step)
    assert gate.main(["--skip-aseprite", "--no-sync"]) == 0
    out = capsys.readouterr().out
    assert "editor tier was NOT run" in out
    assert "NOT RUN (--skip-aseprite)" in out.split("--- summary ---")[1]


# -- the step time limit -------------------------------------------------------------------
#
# The editor tier once sat at 93% for eighteen hours because a test never returned, and
# nothing in the gate could tell a hang from progress. These run real child processes
# with short limits, since a test of the kill that only mocked the kill would prove nothing.

_SLEEPS = "import time; time.sleep(600)"


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True, timeout=60).stdout
        return re.search(rf"\b{pid}\b", out) is not None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _force_kill(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       timeout=60)
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, 9)


def test_a_step_that_finishes_is_unaffected_by_its_limit(gate):
    code, lines = gate._run([sys.executable, "-c", "print('one'); print('two')"], 60)
    assert (code, lines) == (0, ["one", "two"])
    code, lines = gate._run([sys.executable, "-c", "import sys; sys.exit(3)"], 60)
    assert code == 3


def test_a_step_without_a_limit_still_runs_to_the_end(gate):
    assert gate._run([sys.executable, "-c", "print('x')"]) == (0, ["x"])


def test_a_step_past_its_limit_is_killed_and_reported_failed_with_its_last_output(gate):
    code_text = ("import sys, time\n"
                 "for i in range(40):\n"
                 "    print('line', i, flush=True)\n"
                 "time.sleep(600)\n")
    begin = time.monotonic()
    code, result = gate._run_step("hangs", [sys.executable, "-c", code_text], 3)
    assert time.monotonic() - begin < 60, "the limit did not stop the step"
    assert code == gate.TIMEOUT_EXIT != 0
    assert not result.ok and result.timed_out
    assert result.notes[0].startswith("stopped after 3 seconds")
    shown = "\n".join(result.notes)
    assert "line 39" in shown and "line 25" in shown
    assert "line 24" not in shown, "only the last lines are reported"


def test_a_step_that_printed_nothing_says_so(gate):
    _, result = gate._run_step("silent", [sys.executable, "-c", _SLEEPS], 2)
    assert result.timed_out and "it printed nothing" in result.notes


def test_a_killed_step_takes_its_child_processes_with_it(gate):
    """A killed `uv run` used to leave python and pytest running. The step starts a child
    that starts a grandchild which would sleep for ten minutes."""
    child = ("import subprocess, sys, time\n"
             f"p = subprocess.Popen([sys.executable, '-c', {_SLEEPS!r}])\n"
             "print('grandchild pid', p.pid, flush=True)\n"
             "time.sleep(600)\n")
    pid = None
    try:
        with pytest.raises(gate.StepTimedOut) as stopped:
            gate._run([sys.executable, "-c", child], 6)
        found = [ln for ln in stopped.value.lines if ln.startswith("grandchild pid ")]
        assert found, f"the child never reported its grandchild: {stopped.value.lines}"
        pid = int(found[0].split()[-1])
        for _ in range(100):
            if not _alive(pid):
                break
            time.sleep(0.1)
        assert not _alive(pid), f"grandchild {pid} survived the kill of its step"
    finally:
        if pid is not None and _alive(pid):
            _force_kill(pid)


def test_a_timeout_that_could_not_reach_what_it_left_running_does_not_claim_a_kill(gate, monkeypatch,
                                                                                    capsys):
    """On Windows a leftover whose parent has already exited cannot be found from the
    step's pid. Saying its process tree was killed would be false, and would send
    someone looking in the wrong place for what still holds the editor."""
    def run(_cmd, timeout=None):
        raise gate.StepTimedOut(["last line"], orphaned=True)

    monkeypatch.setattr(gate, "_run", run)

    code, result = gate._run_step("a step", ["anything"], timeout=3)

    notes = " ".join(result.notes)
    assert code != 0 and result.timed_out and not result.ok
    assert "may still be running" in notes and "process tree was killed" not in notes


def test_a_step_that_exits_but_leaves_a_child_holding_its_output_is_still_stopped(gate):
    """The parent returns at once; the child keeps the pipe open. That is a step that has
    not finished, and the old read loop would have waited on it forever."""
    child = ("import subprocess, sys\n"
             f"p = subprocess.Popen([sys.executable, '-c', {_SLEEPS!r}])\n"
             "print('grandchild pid', p.pid, flush=True)\n")
    pid = None
    try:
        with pytest.raises(gate.StepTimedOut) as stopped:
            gate._run([sys.executable, "-c", child], 4)
        pid = int(next(ln for ln in stopped.value.lines
                       if ln.startswith("grandchild pid ")).split()[-1])
        # The parent had already exited here, so on Windows there is no parent link left
        # for `taskkill /T` to follow; POSIX signals the whole group.
        if os.name != "nt":
            for _ in range(100):
                if not _alive(pid):
                    break
                time.sleep(0.1)
            assert not _alive(pid)
    finally:
        if pid is not None and _alive(pid):
            _force_kill(pid)


def test_the_default_limits_leave_headroom_over_what_each_step_takes(gate):
    limits = {name: gate._step_limit(name, cmd) for name, cmd
              in gate._steps(skip_aseprite=False, showcase=True)}
    editor_minutes_measured = 23
    assert limits[gate.INTEGRATION] >= 2 * editor_minutes_measured * 60
    assert limits[gate.INTEGRATION] <= 2 * 3600, "a limit that long is not a limit"
    assert limits["pure tests (pytest)"] < limits[gate.INTEGRATION]
    assert limits["lint (ruff, CI's rule set)"] == gate.STEP_LIMITS["quick"]
    assert limits["build (uv build)"] == gate.STEP_LIMITS["build"]
    assert limits["showcase (verify_showcase)"] == gate.STEP_LIMITS["showcase"]
    assert all(gate.MIN_LIMIT <= v <= gate.MAX_LIMIT for v in limits.values())


def test_the_editor_step_asks_pytest_to_dump_the_stack_of_a_slow_test(gate):
    cmd = dict(gate._steps(skip_aseprite=False))[gate.INTEGRATION]
    assert "faulthandler_timeout=300" in cmd and cmd[cmd.index("-o") - 1] == "pytest"
    assert not any("faulthandler" in a for n, c in gate._steps(skip_aseprite=True)
                   if n != gate.INTEGRATION for a in c)


def test_faulthandler_timeout_makes_pytest_name_a_test_that_runs_long(gate, tmp_path):
    """The option the gate passes exists in this pytest, dumps the stack, and does not
    kill the test (which is why the step limit is still needed)."""
    folder = tmp_path / "tests"
    folder.mkdir()
    (folder / "test_slow.py").write_text(
        "import time\n\ndef test_slow():\n    time.sleep(3)\n", encoding="utf-8")
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "faulthandler_timeout=1", "-o", "addopts=",
         "-p", "no:cacheprovider", "--rootdir", str(tmp_path), str(folder / "test_slow.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=120)
    text = out.stdout + out.stderr
    assert "Timeout (0:00:01)" in text and "1 passed" in text, text
    assert any("test_slow.py" in f and "in test_slow" in f
               for f in gate._test_frames(text.splitlines())), text


def test_the_test_that_hung_is_named_from_a_stack_dump(gate):
    dump = [
        "Timeout (0:05:00)!",
        "Current thread 0x00001d4c (most recent call first):",
        '  File "C:\\x\\tests\\test_studio.py", line 88 in _serve_forever',
        '  File "C:\\x\\tests\\test_studio.py", line 120 in test_the_demo',
        '  File "C:\\x\\.venv\\Lib\\site-packages\\_pytest\\python.py", line 1 in pytest_pyfunc_call',
        '  File "/home/me/tests/test_other.py", line 7, in test_other',
        '  File "C:\\x\\tests\\test_studio.py", line 88 in _serve_forever',
    ]
    assert gate._test_frames(dump) == [
        "test_studio.py:120 in test_the_demo", "test_other.py:7 in test_other",
        "test_studio.py:88 in _serve_forever"]


def _gate_main_with_steps(gate, monkeypatch, steps, argv):
    monkeypatch.setattr(gate.shutil, "which", lambda name: "uv")
    monkeypatch.setattr(gate, "_probe_target", lambda no_sync: {
        "python": "3.12", "package": "0", "tree": "src", "editor_error": "absent"})
    monkeypatch.setattr(gate, "_steps", lambda *a, **k: steps)
    return gate.main(["--skip-aseprite", *argv])


def test_the_limit_can_be_set_from_the_command_line(gate, monkeypatch):
    seen: dict[str, float] = {}

    def fake_run_step(name, cmd, timeout=None):
        seen[name] = timeout
        return 0, gate.StepResult(name, True, 0.0)

    monkeypatch.setattr(gate, "_run_step", fake_run_step)
    steps = [("lint", ["ruff"]), ("pure", ["uv", "run", "pytest"]), ("build", ["uv", "build"])]

    assert _gate_main_with_steps(gate, monkeypatch, steps, []) == 0
    assert seen == {"lint": 300, "pure": 1200, "build": 600}
    assert _gate_main_with_steps(gate, monkeypatch, steps, ["--step-timeout", "45"]) == 0
    assert seen == {"lint": 45, "pure": 45, "build": 45}
    assert _gate_main_with_steps(gate, monkeypatch, steps, ["--timeout-scale", "2"]) == 0
    assert seen == {"lint": 600, "pure": 2400, "build": 1200}
    assert _gate_main_with_steps(gate, monkeypatch, steps, ["--timeout-scale", "0.01"]) == 0
    assert seen == {"lint": 3, "pure": 12, "build": 6}


@pytest.mark.parametrize("option, value", [
    ("--step-timeout", v) for v in ("0", "-5", "0.5", "nan", "inf", "1e999", "86401", "soon", "")
] + [("--timeout-scale", v) for v in ("0", "-1", "nan", "inf", "101", "fast")])
def test_a_nonsense_limit_is_refused_and_nothing_runs(gate, monkeypatch, capsys, option, value):
    ran = []
    monkeypatch.setattr(gate, "_run_step", lambda name, cmd, timeout=None: ran.append(name))
    monkeypatch.setattr(gate, "_probe_target", lambda no_sync: ran.append("probe") or {})
    with pytest.raises(SystemExit) as exit_:
        gate.main([option, value])
    assert exit_.value.code == 2 and not ran
    assert option in capsys.readouterr().err


def test_the_two_limit_options_cannot_be_combined(gate, capsys):
    with pytest.raises(SystemExit) as exit_:
        gate.main(["--step-timeout", "10", "--timeout-scale", "2"])
    assert exit_.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_help_documents_the_limits(gate, capsys):
    with pytest.raises(SystemExit):
        gate.main(["--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "--step-timeout SECONDS" in text and "--timeout-scale FACTOR" in text
    assert "cannot be switched off" in text
    assert "--step-timeout" in " ".join(gate.__doc__.split())


def test_a_hung_step_fails_the_gate_and_the_summary_shows_where(gate, monkeypatch, capsys):
    hang = ("import time\nprint('collected 3 items', flush=True)\n"
            "print('tests/test_hangs.py ..', flush=True)\ntime.sleep(600)\n")
    steps = [("quick step", [sys.executable, "-c", "print('fine')"]),
             ("hanging step", [sys.executable, "-c", hang]),
             ("never reached", [sys.executable, "-c", "print('no')"])]
    code = _gate_main_with_steps(gate, monkeypatch, steps, ["--step-timeout", "4"])
    out = capsys.readouterr().out
    assert code == gate.TIMEOUT_EXIT
    assert "FAILED at 'hanging step': TIMED OUT after 4 seconds" in out
    summary = out.split("--- summary ---")[1]
    assert "PASS  quick step" in summary and "FAIL  hanging step" in summary
    assert "stopped after 4 seconds" in summary and "tests/test_hangs.py .." in summary
    assert "1 step(s) not reached" in summary
    assert "no" not in [ln.strip() for ln in out.splitlines()]


def test_a_stack_dump_path_is_split_the_same_on_every_host(gate):
    """Windows and POSIX paths in one dump both give the bare file name, by a rule that
    does not depend on the host's own path flavour."""
    from pathlib import PurePosixPath, PureWindowsPath

    windows, posix = PureWindowsPath(r"D:\w\tests\test_a.py"), PurePosixPath("/srv/w/tests/test_b.py")
    dump = [f'  File "{windows}", line 3 in test_a', f'  File "{posix}", line 4 in test_b']
    assert gate._test_frames(dump) == ["test_a.py:3 in test_a", "test_b.py:4 in test_b"]
