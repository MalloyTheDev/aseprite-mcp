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
