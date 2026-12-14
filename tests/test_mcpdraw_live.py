"""scripts/showcase/mcp against the real server and a real Aseprite (editor tier).

One piece is drawn through `mcpdraw.py` over stdio (the server as a subprocess, the way an
MCP client starts it), extracted to a data file, and rebuilt by `replay.py --data --prefix`
in a workspace of its own. The rebuilt sprite has to be the drawn one, pixel for pixel, and
a call the server refuses has to be recorded as refused and skipped on replay.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MCPDRAW = REPO / "scripts" / "showcase" / "mcp" / "mcpdraw.py"
REPLAY = REPO / "scripts" / "showcase" / "studio" / "replay.py"


def _load(path: Path):
    spec = importlib.util.spec_from_file_location("mcpdraw_live", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_piece_drawn_over_stdio_is_rebuilt_by_the_replay(tmp_path, capsys):
    mcpdraw = _load(MCPDRAW)
    ws = tmp_path / "scratch"
    target = "heroes/tiny.aseprite"

    def call(tool: str, **arguments) -> int:
        file = tmp_path / "args.json"
        file.write_text(json.dumps(arguments), encoding="utf-8")
        return mcpdraw.main(["--workspace", str(ws), "call", "tiny", tool, "--args-file", str(file)])

    assert call("create_sprite", filename=target, width=4, height=4) == 0
    rows = ["aabb", "aabb", "ccdd", "ccdd"]
    legend = {"a": "#aa2222", "b": "#22aa22", "c": "#2222aa", "d": "#dddd22"}
    assert call("draw_pixel_map", filename=target, rows=rows, legend=legend) == 0
    assert call("draw_pixel_map", filename=target, rows=["aab", "aa"], legend=legend) == 1  # ragged
    assert call("get_sprite_info", filename=target) == 0
    capsys.readouterr()

    assert mcpdraw.main(["--workspace", str(ws), "prompt", "tiny", "Draw four colours."]) == 0
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    assert mcpdraw.main(["--workspace", str(ws), "extract", "tiny",
                         "--out", str(data_dir / "tiny.json")]) == 0
    data = json.loads((data_dir / "tiny.json").read_text(encoding="utf-8"))
    assert [c["name"] for c in data["calls"]] == ["create_sprite", "draw_pixel_map",
                                                  "draw_pixel_map"]
    assert [c.get("refused", False) for c in data["calls"]] == [False, False, True]

    env = dict(os.environ, ASEPRITE_MCP_WORKSPACE=str(tmp_path / "replay"))
    recorded = ws / "heroes"
    proc = subprocess.run(
        [sys.executable, str(REPLAY), "--all", "--data", str(data_dir), "--prefix", "mcp_",
         "--compare", str(recorded), "--out", str(tmp_path / "images")],
        env=env, capture_output=True, text=True, timeout=300, cwd=REPO)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "IDENTICAL" in proc.stdout and "1 skipped as refused" in proc.stdout
    assert (tmp_path / "images" / "mcp_tiny.png").is_file()
