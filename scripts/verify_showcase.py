"""Regenerate the showcase images and compare them byte for byte with the repository's.

Runs every generator in scripts/showcase/ into one fresh, empty workspace, then compares
the SHA-256 of each published output with two copies of the image: the file in the working
tree, which is what the next commit holds, and the blob committed at HEAD, when there is
one. Both must match. The working tree alone would let an image copied over from a run
hide a change that was never looked at; HEAD alone passed an image edited or corrupted in
the working tree, and called a new image missing until it was committed. A new image (no
HEAD blob yet) is compared with the working tree only, so it gives the same answer before
and after it is committed. An image regenerated on purpose fails until it is committed:
recommitting it is the decision this run exists to make visible.

The hand-made images in HAND_MADE are not rebuilt; each is pinned by SHA-256, and its
working-tree copy and HEAD blob must both carry that hash.

See scripts/showcase/README.md for why the images must reproduce and what to do when one
does not.

Usage:
    uv run --locked python scripts/verify_showcase.py
    uv run --locked python scripts/verify_showcase.py --only items walk
    uv run --locked python scripts/verify_showcase.py --workspace /tmp/showcase

Needs a real Aseprite and takes a few minutes. With no editor it refuses rather than
reporting anything. Exits 0 only when every generator ran and every published image is
identical; 1 on any difference, missing output or generator failure; 2 when it could not
start (no editor, or a workspace that is not empty).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHOWCASE_DIR = PROJECT_ROOT / "scripts" / "showcase"

# Generator -> ((name it writes in the workspace, path the repository commits it at), ...)
# in scripts/showcase/README.md's order. tests/test_verify_showcase.py holds this to that
# README and to the files actually committed. `tiles` publishes nothing but still runs, so
# a generator that stopped working is caught even when no image depends on it.
GENERATORS: dict[str, tuple[tuple[str, str], ...]] = {
    "orb": (("shading_stages.png", "docs/assets/showcase/shading_stages.png"),
            ("orb_3_full.png", "docs/assets/showcase/orb.png")),
    "bounce": (("throw.gif", "docs/assets/showcase/throw.gif"),),
    "items": (("items.png", "docs/assets/showcase/item_sheet.png"),),
    "walk": (("walk8_sheet.png", "docs/assets/showcase/walk8_sheet.png"),
             ("walk8.gif", "docs/assets/showcase/walk8.gif")),
    "skeleton": (("skeleton.png", "assets/skeleton.png"),),
    "zorder": (("zorder.gif", "docs/assets/showcase/zorder.gif"),
               ("zorder_pair.png", "docs/assets/showcase/zorder_pair.png")),
    "quantize": (("quantize_stages.png", "docs/assets/showcase/quantize_stages.png"),),
    "dungeon": (("dungeon.png", "docs/assets/showcase/dungeon.png"),
                ("dungeon.gif", "docs/assets/showcase/dungeon.gif")),
    "lava": (("lava.gif", "docs/assets/showcase/lava.gif"),),
    "attack": (("attack_sheet.png", "docs/assets/showcase/attack_sheet.png"),
               ("attack.gif", "docs/assets/showcase/attack.gif")),
    "smear": (("smear_stages.png", "docs/assets/showcase/smear_stages.png"),
              ("smear.gif", "docs/assets/showcase/smear.gif")),
    "golem": (("golem.png", "docs/assets/showcase/golem.png"),),
    "tiles": (),
}

# Modules in scripts/showcase/ that other generators import and that publish nothing.
HELPERS = ("golem_figure",)

# The nine pieces Claude made in Aseprite Studio. They are rebuilt from recorded tool calls
# by scripts/showcase/studio/replay.py (no model, no API key), which writes one image per
# piece, a PNG for one frame and a GIF for an animation. They are run as one group named
# "studio", and compared like every other image.
STUDIO_PIECES = (("chest", "png"), ("potion", "png"), ("potion_sonnet", "png"),
                 ("potion_fable", "png"), ("campfire", "gif"), ("knight", "gif"),
                 ("dungeon", "png"), ("mage_opus", "gif"), ("mage_fable", "gif"))
STUDIO = tuple((f"studio_{piece}.{ext}", f"docs/assets/showcase/studio_{piece}.{ext}")
               for piece, ext in STUDIO_PIECES)

# The same nine prompts drawn through the plain MCP server (scripts/showcase/mcp). They are
# rebuilt by the same replay.py from the data in scripts/showcase/mcp/data, as the group "mcp".
MCP_PIECES = STUDIO_PIECES
MCP = tuple((f"mcp_{piece}.{ext}", f"docs/assets/showcase/mcp_{piece}.{ext}")
            for piece, ext in MCP_PIECES)

# Everything a run publishes: the generators above, the studio group and the mcp group.
PUBLISHED: dict[str, tuple[tuple[str, str], ...]] = {**GENERATORS, "studio": STUDIO, "mcp": MCP}

# Images in docs/assets/showcase that no script can rebuild: (SHA-256, reason). They are
# checked against the pinned hash instead of a regenerated copy, so a changed screenshot
# fails until the pin is changed with it. tests/test_verify_showcase.py pins this list to
# exactly these files, so adding one means changing that test too, on purpose.
HAND_MADE: dict[str, tuple[str, str]] = {
    "docs/assets/showcase/studio.png": (
        "f3264b34f6e073ee62d12fcca2173ee5701815a1928fbe0b3c0e995da9bf488a",
        "A screenshot of the running studio, taken by hand; the workspace path in its "
        "status bar was painted over afterwards. It has no generator and cannot be rebuilt."),
}


def _command(name: str, workspace: Path) -> list[str]:
    """How a group is run. The studio and mcp groups go through replay.py, which writes its
    images into one folder of the workspace; the others are scripts of their own."""
    replay = str(SHOWCASE_DIR / "studio" / "replay.py")
    if name == "studio":
        return [sys.executable, replay, "--all", "--out", str(workspace / "studio-images")]
    if name == "mcp":
        return [sys.executable, replay, "--all", "--data", str(SHOWCASE_DIR / "mcp" / "data"),
                "--prefix", "mcp_", "--out", str(workspace / "mcp-images")]
    return [sys.executable, str(SHOWCASE_DIR / f"{name}.py")]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class GitCannotAnswer(Exception):
    """Git is missing, failed, or the project is not the top of a repository of its own
    (an unpacked tarball, maybe inside another repository): what HEAD holds is unknown,
    which is not the same as HEAD holding no such file."""


# Git exports these to the hooks it runs, and they would aim every question below at the
# repository being committed to rather than this one.
_REPOSITORY_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                         "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                         "GIT_NAMESPACE", "GIT_PREFIX")
# Set when git could not answer during this run, so main() can say so once.
_GIT_NOTE: dict[str, str] = {}


def _git(*args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _REPOSITORY_VARIABLES}
    try:
        return subprocess.run(["git", *args], cwd=PROJECT_ROOT, env=env, capture_output=True,
                              timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitCannotAnswer(f"git could not be run ({type(exc).__name__})") from exc


def _committed(path: str) -> bytes | None:
    """The blob committed at HEAD, or None when HEAD has no such file (a new image).
    Raises GitCannotAnswer when that cannot be found out."""
    top = _git("rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise GitCannotAnswer("this is not a git repository")
    here = os.path.normcase(str(PROJECT_ROOT.resolve()))
    if os.path.normcase(str(Path(top.stdout.decode("utf-8", "replace").strip()).resolve())) != here:
        raise GitCannotAnswer("this tree is inside another repository, not one of its own")
    listed = _git("ls-tree", "-z", "HEAD", "--", path)
    if listed.returncode != 0:
        raise GitCannotAnswer("git could not list HEAD")
    if not listed.stdout:
        return None
    blob = _git("cat-file", "blob", f"HEAD:{path}")
    if blob.returncode != 0:
        raise GitCannotAnswer(f"git could not read {path} at HEAD")
    return blob.stdout


def _head(path: str) -> tuple[bytes | None, bool]:
    """(the HEAD blob or None, whether git could answer at all)."""
    try:
        return _committed(path), True
    except GitCannotAnswer as exc:
        _GIT_NOTE.setdefault("why", str(exc))
        return None, False


def _working(path: str) -> bytes | None:
    """The copy in the working tree, which is what the next commit holds."""
    try:
        return (PROJECT_ROOT / path).read_bytes()
    except OSError:
        return None


def _compare(produced: bytes | None, path: str, written: str) -> tuple[str, str]:
    """('identical' | 'different' | 'missing', the line to print) for one published file."""
    if produced is None:
        return "missing", f"  MISSING    {path} ({written} not produced by the run)"
    working = _working(path)
    if working is None:
        return "missing", f"  MISSING    {path} (not in the working tree)"
    expected = _sha256(produced)
    if _sha256(working) != expected:
        return "different", f"  DIFFERENT  {path} (the working-tree copy, from {written})"
    blob, answered = _head(path)
    if blob is not None and _sha256(blob) != expected:
        return "different", (f"  DIFFERENT  {path} (the copy committed at HEAD, from {written}; "
                             "the working tree matches the run, so commit it if the change "
                             "is meant)")
    note = ("" if blob is not None else " (not committed yet)" if answered
            else " (working tree only: git could not say what HEAD holds)")
    return "identical", f"  IDENTICAL  {path}{note}"


def _hand_made(path: str, pinned: str) -> tuple[str, str]:
    """A hand-made image against its pinned hash, in the working tree and at HEAD."""
    working = _working(path)
    if working is None:
        return "missing", f"  MISSING    {path} (hand-made; not in the working tree)"
    blob, _answered = _head(path)
    for copy, where in ((working, "working-tree copy"), (blob, "copy committed at HEAD")):
        if copy is not None and _sha256(copy) != pinned:
            return "different", f"  DIFFERENT  {path} (hand-made; the {where} is not the pinned one)"
    return "identical", f"  IDENTICAL  {path} (hand-made, pinned)"


def _editor() -> tuple[str | None, str]:
    """(executable, version) or (None, why not)."""
    from aseprite_mcp.core.config import find_aseprite

    try:
        exe = find_aseprite()
    except FileNotFoundError as exc:
        return None, str(exc)
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60)
        version = (out.stdout or out.stderr).strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError) as exc:
        version = f"version unknown ({exc})"
    return exe, version


def _find_output(workspace: Path, name: str) -> Path | None:
    direct = workspace / name
    if direct.is_file():
        return direct
    return next((p for p in sorted(workspace.rglob(name)) if p.is_file()), None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Regenerate the showcase images and compare them with the committed "
                    "ones by SHA-256.")
    parser.add_argument("--only", nargs="+", choices=list(PUBLISHED), metavar="GENERATOR",
                        help="Run only these generators and compare only their images "
                             f"(choices: {', '.join(PUBLISHED)}).")
    parser.add_argument("--workspace", type=Path,
                        help="Generate into this directory (created if absent, must be "
                             "empty) and keep it. Default: a temporary directory, removed "
                             "afterwards.")
    args = parser.parse_args(argv)

    exe, version = _editor()
    if exe is None:
        print(f"verify-showcase: Aseprite was not found: {version}\n"
              "verify-showcase: the showcase generators drive a real Aseprite, so nothing "
              "was compared. Set ASEPRITE_PATH to the Aseprite executable and retry.",
              file=sys.stderr)
        return 2
    print(f"verify-showcase: aseprite {exe} ({version})")

    if args.workspace:
        workspace = args.workspace.resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        if any(workspace.iterdir()):
            print(f"verify-showcase: {workspace} is not empty; a leftover file could "
                  "stand in for one a generator failed to write.", file=sys.stderr)
            return 2
    else:
        workspace = Path(tempfile.mkdtemp(prefix="aseprite-showcase-"))
    print(f"verify-showcase: workspace {workspace}")

    selected = args.only or list(PUBLISHED)
    env = dict(os.environ, ASEPRITE_MCP_WORKSPACE=str(workspace))
    failed: list[str] = []
    try:
        for name in selected:
            start = time.perf_counter()
            proc = subprocess.run(_command(name, workspace), cwd=PROJECT_ROOT, env=env,
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace")
            status = "ok" if proc.returncode == 0 else f"FAILED (exit {proc.returncode})"
            print(f"  [{name}] {status} ({time.perf_counter() - start:.0f}s)")
            if proc.returncode != 0:
                failed.append(name)
                print(proc.stdout[-2000:] + proc.stderr[-3000:])

        results: dict[str, list[str]] = {"identical": [], "different": [], "missing": []}
        _GIT_NOTE.clear()
        for name in selected:
            for written, committed in PUBLISHED[name]:
                found = _find_output(workspace, written)
                outcome, line = _compare(found.read_bytes() if found else None, committed, written)
                results[outcome].append(committed)
                print(line)
        if not args.only:
            for path, (pinned, _reason) in HAND_MADE.items():
                outcome, line = _hand_made(path, pinned)
                results[outcome].append(path)
                print(line)
        identical, different, missing = (results["identical"], results["different"],
                                         results["missing"])
    finally:
        if not args.workspace:
            shutil.rmtree(workspace, ignore_errors=True)

    total = len(identical) + len(different) + len(missing)
    print(f"\nverify-showcase: {len(identical)} identical, {len(different)} different, "
          f"{len(missing)} missing of {total} published files; "
          f"{len(failed)} generator(s) failed{': ' + ', '.join(failed) if failed else ''}. "
          f"Aseprite: {version}")
    if _GIT_NOTE:
        print(f"verify-showcase: note: {_GIT_NOTE['why']}, so what HEAD holds is unknown and "
              "each image was compared with the working tree only.")
    ok = not (failed or different or missing)
    print(f"verify-showcase: {'PASS' if ok else 'FAIL'}")
    if not ok:
        print("verify-showcase: a tool's output has changed. Find out which tool and why "
              "before recommitting an image (scripts/showcase/README.md).")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
