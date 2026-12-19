"""Export & import: PNG, animated GIF, sprite sheets, per-frame images, import.

These use the Aseprite CLI directly (rich export flags). Output paths follow the
same workspace rules as everything else.
"""

from __future__ import annotations

import contextlib
import math
import os
import re

from ..app import mcp
from ..core import asefile, config, exportplan, gifmeta, placement
from ..core.errors import ExportError, ValidationFailed, WorkspaceError
from ..core.limits import (
    MAX_CANVAS_DIMENSION,
    MAX_CANVAS_PIXELS,
    MAX_MOTION_FRAMES,
    MAX_SHEET_PADDING,
    MAX_SPRITE_TOTAL_PIXELS,
    check_count,
    check_list_length,
)
from ..core.models import FRAME_GUARD_LUA, FrameRef
from ..core.paths import (
    discard_selection_sidecar,
    ensure_output_path,
    staging,
    verify_staging,
)
from ..core.runner import CliName, run_cli, run_lua
from .common import lua_path, resolve_path
from .image import check_image_dimensions

_SHEET_TYPES = {"horizontal", "vertical", "rows", "columns", "packed"}

_READ_LUA = """
local spr = open_sprite(ARG.src)
local layers = {}
local function walk(list, parent)
  for _, layer in ipairs(list) do
    layers[#layers + 1] = { name = layer.name, parent = parent, visible = layer.isVisible }
    if layer.isGroup then walk(layer.layers, #layers) end
  end
end
walk(spr.layers, 0)
local tags, durations = {}, {}
for _, tag in ipairs(spr.tags) do
  tags[#tags + 1] = { name = tag.name, from = tag.fromFrame.frameNumber, to = tag.toFrame.frameNumber }
end
for _, frame in ipairs(spr.frames) do durations[#durations + 1] = math.floor(frame.duration * 1000 + 0.5) end
RESULT = { layers = layers, tags = tags, durations = durations }
"""

# Draws exactly the listed files and nothing else. Layers are walked in the order the
# reader walked them, so an index means the same layer to both. For a layer, it and the
# groups it is in are shown and every other layer hidden; what is inside a group keeps its
# own visibility unless every layer is to be drawn (include_hidden). The sprite is scaled
# in memory, as --scale does, and never saved. Each path passed `lua_path` (no brace) and
# the sandbox before this ran; the script builds no filename of its own.
_WRITE_LUA = """
local spr = open_sprite(ARG.src)
local list, parent = {}, {}
local function walk(layers, p)
  for _, layer in ipairs(layers) do
    list[#list + 1] = layer
    parent[#list] = p
    if layer.isGroup then walk(layer.layers, #list) end
  end
end
walk(spr.layers, 0)
local original = {}
for i, layer in ipairs(list) do original[i] = layer.isVisible end
if ARG.scale > 1 then spr:resize(spr.width * ARG.scale, spr.height * ARG.scale) end
local function within(i, root)
  while i ~= 0 do
    if i == root then return true end
    i = parent[i]
  end
  return false
end
local function show(root)
  for i, layer in ipairs(list) do
    local on
    if root == 0 then on = original[i] or ARG.all
    elseif i == root or within(root, i) then on = true
    elseif within(i, root) then on = original[i] or ARG.all
    else on = false end
    layer.isVisible = on
  end
end
local current = -1
for _, item in ipairs(ARG.items) do
  if item.layer ~= current then show(item.layer); current = item.layer end
  local image = Image(spr.spec)
  image:drawSprite(spr, item.frame)
  image:saveAs{ filename = item.path, palette = spr.palettes[1] }
end
RESULT = { written = #ARG.items }
"""


def _lua_list(found) -> list:
    """A Lua list as JSON: an empty one arrives as an object."""
    return found if isinstance(found, list) else []


def _read_sprite(src) -> exportplan.Sprite:
    found = run_lua(_READ_LUA, {"src": lua_path(src)})
    return exportplan.Sprite(
        layers=[exportplan.Layer(str(r["name"]), int(r["parent"]) - 1, bool(r["visible"]))
                for r in _lua_list(found.get("layers"))],
        tags=[(str(r["name"]), int(r["from"]), int(r["to"])) for r in _lua_list(found.get("tags"))],
        durations=[int(d) for d in _lua_list(found.get("durations"))] or [100],
    )


def _export_pattern(filename: str, output_pattern: str, scale: int, overwrite: bool, *,
                    split_layers: bool = False, split_tags: bool = False,
                    include_hidden: bool = False) -> dict:
    """The one way a pattern export runs: expand in Python, check every literal path,
    write exactly those from one script, then confirm nothing else appeared.

    1. Read the sprite's layers, tags and frame durations (one launch).
    2. `exportplan.plan` lists every file by the documented rule.
    3. Each path goes through `config.resolve` (the workspace, links resolved for real,
       the reserved folder, Windows' names); two items on one path are refused naming
       both; an existing file is refused unless `overwrite`.
    4. One script draws each item into a private staging folder outside the workspace
       (`paths.staging`), under a numbered name with the target's extension. The folder
       must then be the one made and hold exactly those files, each an ordinary file
       with one name (`paths.verify_staging`), or nothing is placed.
    5. `placement.place` copies each file to its target, exclusively unless `overwrite`,
       checking the folder each lands in (issue 317). A render that fails places
       nothing, so the destination is as it was.
    """
    src = resolve_path(filename)
    scaled = _require_scale(scale, src)
    exportplan.words(str(output_pattern).replace("\\", "/"))   # refused before any launch
    sprite = _read_sprite(src)
    items = exportplan.plan(output_pattern, sprite, source_name=src.name,
                            split_layers=split_layers, split_tags=split_tags,
                            include_hidden=include_hidden)
    if not items:
        raise ExportError("That export has nothing to write: no layer or frame matched.")

    targets: list = []
    seen: dict[str, exportplan.Item] = {}
    existing: list[str] = []
    for item in items:
        try:
            path = config.resolve(item.path)
        except WorkspaceError as exc:
            raise WorkspaceError(f"For {item.said}, the pattern makes {item.path!r}, which is "
                                 f"refused: {exc} Nothing was exported.") from None
        key = os.path.normcase(str(path))
        if os.name == "nt":
            key = key.rstrip(". ")
        if key in seen:
            raise ExportError(
                f"{seen[key].said} and {item.said} would both be written to {item.path!r}, "
                "one replacing the other. Nothing was exported. Rename one of them, or add "
                "a placeholder that tells them apart.")
        seen[key] = item
        if path.exists() and not overwrite:
            existing.append(path.name)
        targets.append(path)
    if existing:
        more = "" if len(existing) <= 5 else f" (and {len(existing) - 5} more)"
        raise ExportError(
            f"The export would overwrite existing files: {', '.join(existing[:5])}{more}. "
            "Pass overwrite=True to replace them, or export to a new directory.")

    # Every check has passed; only now is anything made on disk. The folders this call
    # creates are remembered so they can be removed again if nothing ends up in them.
    made = _missing_folders(targets)
    try:
        for item in items:
            config.resolve(item.path, create_parent=True)
    except Exception:
        _remove_empty(made)
        raise
    timeout = config.timeout() + 0.1 * len(items) if len(items) > 200 else None
    try:
        with staging() as stage:
            staged = [stage.path / f"{i:05d}{path.suffix}" for i, path in enumerate(targets)]
            try:
                run_lua(_WRITE_LUA, {
                    "src": lua_path(src), "scale": scaled, "all": bool(include_hidden),
                    "items": [{"layer": item.layer + 1, "frame": item.frame,
                               "path": lua_path(path)}
                              for item, path in zip(items, staged, strict=True)],
                }, timeout=timeout)
            except Exception as exc:
                raise ExportError(
                    f"The export stopped part-way: {exc} Nothing was put in place, so the "
                    "destination is as it was.") from exc
            missing, extra, seen = verify_staging(stage, [p.name for p in staged])
            if missing or extra:
                gone = [str(targets[i]) for i in missing]
                raise ExportError(
                    "The export did not write exactly the files it listed, so nothing was "
                    "put in place. "
                    + (f"Missing ({len(gone)}): {_some(gone)}. " if gone else "")
                    + (f"Not on the list: {_some(extra)}. " if extra else ""))
            moves = [placement.Move(s, t, item.said, seen[s.name], stage.fd)
                     for s, t, item in zip(staged, targets, items, strict=True)]
            try:
                placement.place(moves, overwrite=overwrite)
            except placement.PlacementFailed as exc:
                raise ExportError(_placement_message(exc, targets)) from exc.cause
    finally:
        _remove_empty(made)
    return {"ok": True, "output_pattern": str(output_pattern), "count": len(targets),
            "files": [str(p) for p in targets], "scale": int(scaled)}


def _placement_message(failed, targets) -> str:
    """What a failed placement says: with no-clobber, that nothing was exported (what had
    been placed is gone again); with overwrite, which files were written and which not."""
    head = f"The export stopped part-way: {failed.move.target} could not be put in place: " \
           f"{failed.reason}. "
    changed = [str(p) for p in failed.changed]
    # Files another program changed after they were placed (POSIX): this export's or a new
    # file in the same place, which cannot be told apart, so they are left as they are.
    kept = (f"{len(changed)} that another program changed after they were placed "
            f"{'were' if len(changed) != 1 else 'was'} left as "
            f"{'they are' if len(changed) != 1 else 'it is'}: {_some(changed)}")
    if failed.rolled_back and not failed.left and not changed:
        return head + "Nothing was exported."
    if failed.rolled_back:
        left = [str(p) for p in failed.left]
        said = head + "The files it had already written were removed again"
        if left:
            said += f", except {len(left)} that could not be: {_some(left)}"
        return said + (f"; {kept}." if changed else ".")
    written = [str(p) for p in failed.placed]
    done = {os.path.normcase(p) for p in written + changed}
    missing = [str(p) for p in targets if os.path.normcase(str(p)) not in done]
    return (head + f"Written ({len(written)} of {len(targets)}): {_some(written)}. "
            + (f"Changed by another program and left as they are ({len(changed)}): "
               f"{_some(changed)}. " if changed else "")
            + f"Missing ({len(missing)}): {_some(missing)}. ")


def _some(paths: list[str], shown: int = 5) -> str:
    if not paths:
        return "none"
    more = "" if len(paths) <= shown else f" (and {len(paths) - shown} more)"
    return ", ".join(paths[:shown]) + more


def _missing_folders(targets) -> list:
    """The folders that do not exist yet and writing `targets` would create, deepest first."""
    missing = set()
    for path in targets:
        folder = path.parent
        while not folder.exists() and folder != folder.parent:
            missing.add(folder)
            folder = folder.parent
    return sorted(missing, key=lambda f: len(f.parts), reverse=True)


def _remove_empty(folders) -> None:
    """Remove each folder this call created that is still empty, deepest first."""
    for folder in folders:
        with contextlib.suppress(OSError):
            folder.rmdir()   # only succeeds on an empty folder


# The two data formats `ExportSpriteSheet` writes. Validated here because the command does
# not: `dataFormat = "no-such-format"` was accepted without a word and wrote a file in its
# default format, so a misspelling would have produced a sheet whose metadata was in the
# other shape than the one asked for.
_DATA_FORMATS = {"json-array", "json-hash"}


def _packed_sheet_notes(sheet_type: str, merge_duplicates: bool) -> list[str]:
    """What is worth saying about a sheet-type and flag combination.

    One combination misreports itself. A packed sheet merges identical frames whether or
    not `merge_duplicates` is set: measured on a three-frame sprite whose first two
    frames were identical, `sheet_type="packed"` with the flag off produced a two-cell
    sheet and a data file in which frames 0 and 1 share one rectangle, while the same
    sprite exported as rows put all three side by side. A caller comparing a packed sheet
    with and without the flag therefore sees no difference and concludes the flag does
    nothing.
    """
    if sheet_type == "packed" and not merge_duplicates:
        return [
            "A packed sheet merges identical frames whether or not merge_duplicates is "
            "set, because the packer reuses a rectangle it has already placed. This "
            "sheet is deduplicated; the flag only changes anything for the row and "
            "column layouts."
        ]
    return []



def _sprite_facts(src) -> dict:
    """Frame count, tag names and layer names, so an export can be checked before it runs."""
    body = """
    local spr = open_sprite(ARG.src)
    RESULT = sprite_info(spr)
    """
    return run_lua(body, {"src": lua_path(src)})


def _frame_count(src) -> int:
    """From the file's header when it is an .aseprite, which costs a read rather than the
    launch `_sprite_facts` is; from that launch for anything else."""
    head = asefile.read_header(src)
    if head is not None:
        return head.frames
    return len(_sprite_facts(src).get("frames") or [])


def _require_frame(src, frame: int) -> int:
    """Aseprite silently exports a DIFFERENT frame when asked for one out of range.

    The old code clamped with max(0, frame-1) and then reported the requested number back,
    so export_png(frame=99) on a one-frame sprite wrote frame 1 and answered {"frame": 99}.
    """
    count = _frame_count(src)
    if not 1 <= int(frame) <= count:
        raise ExportError(
            f"frame {frame} does not exist; the sprite has {count} frame(s), numbered 1-{count}."
        )
    return int(frame)


def _canvas_of(src) -> tuple[int, int, int] | None:
    """(width, height, frames), from the header of an .aseprite and from Pillow for an
    image (which also runs the decompression-bomb guard), or None when neither can say."""
    head = asefile.read_header(src)
    if head is not None:
        return head.width, head.height, head.frames
    size = check_image_dimensions(str(src))
    return (size[0], size[1], 1) if size is not None else None


def largest_fitting_scale(width: int, height: int, count: int = 1) -> int:
    """The largest scale at which `count` frames of `width` x `height` stay inside the
    canvas caps, 0 when none does.

    Computed, not searched for: counting down from the scale asked for ran a trillion
    times for scale=10**12, a hang inside the guard against exactly that request. Each cap
    bounds the scale on its own, and the integer square root of an area cap over the area
    of one scale unit is exact.
    """
    return min(MAX_CANVAS_DIMENSION // width, MAX_CANVAS_DIMENSION // height,
               math.isqrt(MAX_CANVAS_PIXELS // (width * height)),
               math.isqrt(MAX_SPRITE_TOTAL_PIXELS // (count * width * height)))


def _require_scale(scale: int, src=None, *, every_frame: bool = False) -> int:
    """A scale of at least 1, whose scaled image the canvas caps would allow.

    Nothing bounded the top: every export passed `scale` straight to Aseprite, so a 16x16
    sprite at scale 50000 asked for an 800,000-pixel-square image. Checked from the file's
    header before anything is launched, with the largest scale that fits named. A sheet
    holds `every_frame` at once, so its total is bounded as one sprite's storage is.
    """
    value = int(scale)
    if value < 1:
        raise ExportError(f"scale must be at least 1 (got {scale}).")
    canvas = _canvas_of(src) if src is not None else None
    if canvas is None:
        return value
    w, h, frames = canvas
    if w < 1 or h < 1:
        return value
    ow, oh = w * value, h * value
    count = max(1, frames) if every_frame else 1
    if (ow > MAX_CANVAS_DIMENSION or oh > MAX_CANVAS_DIMENSION
            or ow * oh > MAX_CANVAS_PIXELS or count * ow * oh > MAX_SPRITE_TOTAL_PIXELS):
        fit = largest_fitting_scale(w, h, count)
        what = f"{count} frames of {ow}x{oh}" if count > 1 else f"a {ow}x{oh} image"
        remedy = (f"The largest scale that fits is {fit}." if fit
                  else "No scale fits; export a smaller sprite or fewer frames.")
        raise ExportError(
            f"a {w}x{h} sprite at scale {value} is {what}, past the caps "
            f"({MAX_CANVAS_DIMENSION} px per axis, {MAX_CANVAS_PIXELS} px per image, "
            f"{MAX_SPRITE_TOTAL_PIXELS} px in all). {remedy}"
        )
    return value


def _require_padding(padding: int) -> int:
    """Sheet padding from 0 to MAX_SHEET_PADDING. `export_spritesheet` passed it to Aseprite
    unchecked in both directions; the packed export refused a negative one only."""
    return check_count(
        "padding", padding, MAX_SHEET_PADDING, minimum=0,
        remedy="Engines need 1 to 4 px to stop frames bleeding; extrude covers the frame's edge.",
    )


def _require_tag(src, tag: str) -> str:
    """An unknown --tag makes Aseprite export EVERY frame, and still exit 0."""
    names = [t.get("name") for t in (_sprite_facts(src).get("tags") or [])]
    if tag not in names:
        known = ", ".join(repr(n) for n in names) if names else "none"
        raise ExportError(f"no tag named {tag!r}; the sprite has: {known}.")
    return tag


def _unhonoured_tag_directions(src, only: str | None = None) -> list[str]:
    """Tag directions the exported file cannot represent.

    Aseprite stores a tag's direction in the .aseprite file, but GIF and sprite-sheet
    output are flat frame sequences with no notion of playback order, so a ping-pong
    tag exports as a plain forward run. A 4-frame ping-pong is 6 frames of playback and
    exports as 4. Saying nothing made the tool claim a loop it had not produced, so the
    exporters report this instead of leaving the caller to discover it in-engine.
    """
    notes = []
    for t in _sprite_facts(src).get("tags") or []:
        direction = (t.get("aniDir") or "forward").lower()
        if direction in ("forward", ""):
            continue
        name = t.get("name")
        if only is not None and name != only:
            continue
        notes.append(
            f"tag {name!r} is {direction}, which this format cannot express; "
            "the frames were written in forward order"
        )
    return notes


def _flat_layer_names(layers, out=None):
    out = [] if out is None else out
    for layer in layers or []:
        name = layer.get("name")
        if name:
            out.append(name)
        _flat_layer_names(layer.get("layers"), out)
    return out


def _require_layer(src, layer: str) -> str:
    """An unknown --layer exports the whole sprite instead, and still exits 0."""
    names = _flat_layer_names(_sprite_facts(src).get("layers"))
    if layer not in names:
        known = ", ".join(repr(n) for n in names) if names else "none"
        # The drawing tools also take an address such as `#2`; this export hands the
        # name to Aseprite's command line, which selects layers by name only.
        hint = (" Layer addresses such as '#2' are not supported by this export; pass the "
                "layer's name." if layer.startswith("#") else "")
        raise ExportError(f"no layer named {layer!r}; the sprite has: {known}.{hint}")
    count = names.count(layer)
    if count > 1:
        # Aseprite's --layer matches by name, so it cannot be told which of them is meant
        # (#305). Refused rather than exporting whichever the command line picks.
        raise ExportError(
            f"{count} layers are named {layer!r}, and this export selects a layer by name "
            "only, so it cannot tell them apart. Layer addresses such as '#2' are not "
            "supported by this export: rename_layer one of them first.")
    return layer


def _verify_written(out, what: str = "export") -> int:
    """run_cli only raises on a non-zero exit, and Aseprite exits 0 for work it skipped."""
    if not out.exists():
        raise ExportError(f"{what} reported success but wrote nothing to {out}.")
    size = out.stat().st_size
    if size == 0:
        raise ExportError(f"{what} wrote an empty file to {out}.")
    return size


@mcp.tool()
def export_png(
    filename: str, output: str, frame: int = 1, scale: int = 1, overwrite: bool = False
) -> dict:
    """Export one frame as a flattened PNG.

    Args:
        output: Destination .png path.
        frame: Frame to export, 1-based (default 1).
        scale: Integer upscaling factor (default 1).
        overwrite: Replace `output` if it already exists (default False = no-clobber).
    """
    src = resolve_path(filename)
    out = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    scale = _require_scale(scale, src)
    frame = _require_frame(src, frame)
    f0 = frame - 1
    run_cli([
        str(src),
        "--frame-range", f"{f0},{f0}",
        "--scale", str(scale),
        "--save-as", str(out),
    ])
    return {"ok": True, "output": str(out), "frame": frame, "scale": scale,
            "bytes": _verify_written(out, "export_png")}


@mcp.tool()
def export_gif(filename: str, output: str, scale: int = 1, overwrite: bool = False,
               loop: bool = True) -> dict:
    """Export the full animation as an animated GIF (honours frame durations).

    Tag *ranges* are honoured, but a tag's playback direction is not: a GIF is a flat
    frame sequence. A ping-pong tag exports forward, and the result says so in
    `warnings` rather than letting the caller find out in-engine.

    Args:
        overwrite: Replace `output` if it already exists (default False = no-clobber).
        loop: True (the default) repeats forever, which is what Aseprite writes and what
            a cycle wants. False plays the animation once and stops.

    `loop=False` is the one a one-shot needs, and there was no way to ask for it. An attack
    or a death is not a cycle: built from tags at `repeats=1`, with `validate_loop`
    confirming it does not close, it still exported as an endless loop that snapped from
    the recovery pose back to the wind-up. Set this and the result reports `loops`.
    """
    src = resolve_path(filename)
    out = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    scale = _require_scale(scale, src)
    run_cli([str(src), "--scale", str(scale), "--save-as", str(out)])
    if not loop:
        # After the CLI has written it, because Aseprite has no flag for this and always
        # writes "repeat forever". Metadata only: every frame and delay is untouched.
        out.write_bytes(gifmeta.strip_loop(out.read_bytes()))
    result = {"ok": True, "output": str(out), "scale": scale, "loops": bool(loop),
              "bytes": _verify_written(out, "export_gif")}
    warnings = _unhonoured_tag_directions(src)
    if warnings:
        result["warnings"] = warnings
    return result


@mcp.tool()
def export_tag_gif(
    filename: str, tag: str, output: str, scale: int = 1, overwrite: bool = False
) -> dict:
    """Export only the frames of a named animation tag as an animated GIF.

    overwrite: Replace `output` if it already exists (default False = no-clobber).
    """
    src = resolve_path(filename)
    out = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    tag = _require_tag(src, tag)
    scale = _require_scale(scale, src)
    run_cli([
        str(src),
        "--tag", CliName(tag),
        "--scale", str(scale),
        "--save-as", str(out),
    ])
    result = {"ok": True, "output": str(out), "tag": tag, "scale": scale,
              "bytes": _verify_written(out, "export_tag_gif")}
    warnings = _unhonoured_tag_directions(src, only=tag)
    if warnings:
        result["warnings"] = warnings
    return result


@mcp.tool()
def export_spritesheet(
    filename: str,
    output: str,
    sheet_type: str = "packed",
    scale: int = 1,
    data_output: str | None = None,
    padding: int = 0,
    layer: str | None = None,
    ignore_layer: str | None = None,
    split_layers: bool = False,
    split_tags: bool = False,
    overwrite: bool = False,
) -> dict:
    """Export frames into a single sprite-sheet image.

    Args:
        output: Destination sheet image (.png).
        sheet_type: one of horizontal, vertical, rows, columns, packed.
        scale: Integer upscaling factor.
        data_output: Optional .json path to also write frame/tag/slice metadata
            (JSON-array format) describing each frame's rectangle in the sheet.
        padding: Pixels of padding around/between frames.
        layer: Only include this layer.
        ignore_layer: Exclude this layer (e.g. a "reference" layer).
        split_layers: Lay out each layer as separate cels in the sheet.
        split_tags: Treat each tag as a separate set in the sheet.
        overwrite: Replace existing output(s) (default False = no-clobber). When
            data_output is given, both files are checked before anything is written.
    """
    if sheet_type not in _SHEET_TYPES:
        raise ValidationFailed(f"sheet_type must be one of {sorted(_SHEET_TYPES)}")
    src = resolve_path(filename)
    # Validate every target up front so a multi-file export fails before writing any file.
    out = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    data_path = (
        ensure_output_path(data_output, overwrite=overwrite, error_type=ExportError)
        if data_output
        else None
    )
    cli = [
        str(src),
        "--sheet", str(out),
        "--sheet-type", sheet_type,
        "--scale", str(_require_scale(scale, src, every_frame=True)),
    ]
    padding = _require_padding(padding)
    if padding:
        cli += ["--shape-padding", str(padding), "--border-padding", str(padding)]
    if layer:
        cli += ["--layer", CliName(_require_layer(src, layer))]
    if ignore_layer:
        cli += ["--ignore-layer", CliName(_require_layer(src, ignore_layer))]
    if split_layers:
        cli.append("--split-layers")
    if split_tags:
        cli.append("--split-tags")
    result = {"ok": True, "output": str(out), "sheet_type": sheet_type}
    if data_path is not None:
        cli += ["--data", str(data_path), "--format", "json-array", "--list-tags", "--list-slices"]
        result["data_output"] = str(data_path)
    run_cli(cli)
    result["bytes"] = _verify_written(out, "export_spritesheet")
    return result


@mcp.tool()
def export_spritesheet_packed(
    filename: str,
    output: str,
    sheet_type: str = "packed",
    trim: bool = False,
    extrude: bool = False,
    merge_duplicates: bool = False,
    padding: int = 0,
    data_output: str | None = None,
    data_format: str | None = None,
    overwrite: bool = False,
) -> dict:
    """Export a sprite sheet with the controls a game engine needs: extrude, dedupe, trim.

    The sibling of `export_spritesheet`, which goes through the Aseprite CLI. This one
    drives the editor's own export command, which the CLI flags do not fully reach, and
    adds three things that matter when the sheet is going into an engine rather than into
    a preview:

    Args:
        output: Destination sheet image (.png).
        sheet_type: one of horizontal, vertical, rows, columns, packed (the default).
        trim: Trim each frame to its drawn pixels before packing, so empty margins cost
            no sheet space. The frame rectangles in the data file say where each frame
            went and how much was trimmed, so an engine can still place it correctly.
        extrude: Duplicate each frame's edge pixels one pixel outwards around its cell.
            This is the fix for the thin seam or transparent line that appears between
            tiles in Unity, Godot or a shader at non-integer zoom: the sampler reads
            half a texel past the frame's edge, and without extrude that is whatever the
            neighbouring frame or empty space holds. The frame rectangle in the data file
            still names the frame itself, not the border.
        merge_duplicates: Give identical frames one rectangle in the sheet instead of a
            copy each, which is what shrinks a sheet full of held poses. Identical by
            pixels, so it catches both a duplicated frame and a linked cel. A packed
            sheet does this anyway and the result says so.
        padding: Pixels of padding around and between frames, as `export_spritesheet`.
            Padding separates frames; extrude fills the gap at the frame's own edge.
            They solve different halves of the same bleeding problem and compose.
        data_output: Optional .json path for the sheet metadata, which also carries the
            layer, tag and slice lists.
        data_format: "json-array" (the default when `data_output` is given) or
            "json-hash". The array form lists frames in order, which an engine indexing
            by frame number wants; the hash form keys them by name, which a loader
            looking frames up by name wants. The tag section is called `frameTags` in
            both.
        overwrite: Replace existing output(s) (default False = no-clobber). When
            `data_output` is given, both files are checked before anything is written.

    The source sprite is not modified: verified, the file's bytes and frame count are the
    same afterwards, including with trim and extrude set.
    """
    if sheet_type not in _SHEET_TYPES:
        raise ValidationFailed(f"sheet_type must be one of {sorted(_SHEET_TYPES)}")
    if data_format is not None and data_format not in _DATA_FORMATS:
        raise ValidationFailed(f"data_format must be one of {sorted(_DATA_FORMATS)}")
    if data_format is not None and not data_output:
        raise ValidationFailed(
            "data_format only applies to data_output, and no data_output was given, so "
            "nothing would be written in that format."
        )
    padding = _require_padding(padding)

    src = resolve_path(filename)
    # Every target is validated before anything runs, so a two-file export cannot fail
    # halfway and leave one of them behind.
    out = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    data_path = (
        ensure_output_path(data_output, overwrite=overwrite, error_type=ExportError)
        if data_output
        else None
    )
    args = {
        "src": lua_path(src),
        "output": lua_path(out),
        "sheet_type": sheet_type,
        "trim": bool(trim),
        "extrude": bool(extrude),
        "merge_duplicates": bool(merge_duplicates),
        "padding": int(padding),
        "data_output": lua_path(data_path) if data_path is not None else None,
        "data_format": (data_format or "json-array") if data_path is not None else None,
    }
    body = """
    -- Mapped to the editor's own enums rather than passed through as strings. The command
    -- accepts `type = "no-such-type"` without a word and exports in its default layout,
    -- so a typo anywhere on this path would otherwise produce a sheet in a layout nobody
    -- asked for and report success. Python has already checked the name; this is the half
    -- of the check that cannot drift from the enum.
    local SHEET_TYPES = {
      horizontal = SpriteSheetType.HORIZONTAL,
      vertical = SpriteSheetType.VERTICAL,
      rows = SpriteSheetType.ROWS,
      columns = SpriteSheetType.COLUMNS,
      packed = SpriteSheetType.PACKED,
    }
    local DATA_FORMATS = {
      ["json-array"] = SpriteSheetDataFormat.JSON_ARRAY,
      ["json-hash"] = SpriteSheetDataFormat.JSON_HASH,
    }
    local kind = SHEET_TYPES[ARG.sheet_type]
    if kind == nil then error("unknown sheet_type '" .. tostring(ARG.sheet_type) .. "'", 0) end

    local spr = open_sprite(ARG.src)
    local params = {
      ui = false,
      type = kind,
      textureFilename = ARG.output,
      trim = ARG.trim,
      extrude = ARG.extrude,
      mergeDuplicates = ARG.merge_duplicates,
    }
    if ARG.padding > 0 then
      params.shapePadding = ARG.padding
      params.borderPadding = ARG.padding
    end
    if ARG.data_output ~= nil then
      local fmt = DATA_FORMATS[ARG.data_format]
      if fmt == nil then
        error("unknown data_format '" .. tostring(ARG.data_format) .. "'", 0)
      end
      params.dataFilename = ARG.data_output
      params.dataFormat = fmt
      -- The three sections that make the data file worth writing: without them it
      -- describes rectangles and nothing about what is in them.
      params.listLayers = true
      params.listTags = true
      params.listSlices = true
    end
    app.command.ExportSpriteSheet(params)

    -- Measured off the written file rather than computed from the layout: the sheet's
    -- size is the one fact a caller cannot work out for themselves, and it is how the
    -- effect of trim, padding and extrude becomes visible at all. Deliberately no
    -- save_sprite: the export does not modify the sprite and saving it would rewrite a
    -- file the caller did not ask to have touched.
    RESULT = { ok = true, frames = #spr.frames }
    if app.fs.isFile(ARG.output) then
      local sheet = app.open(ARG.output)
      RESULT.sheet_size = { width = sheet.width, height = sheet.height }
    end
    """
    result = run_lua(body, args)
    result.update({
        "output": str(out),
        "sheet_type": sheet_type,
        "trim": bool(trim),
        "extrude": bool(extrude),
        "merge_duplicates": bool(merge_duplicates),
        # run_cli is not involved here, so the "exited 0 having done nothing" check that
        # `run_cli` makes has to be made again: the command returns before the file is
        # verified and would report success for a sheet it never wrote.
        "bytes": _verify_written(out, "export_spritesheet_packed"),
    })
    if data_path is not None:
        result["data_output"] = str(data_path)
        result["data_format"] = data_format or "json-array"
        result["data_bytes"] = _verify_written(data_path, "export_spritesheet_packed data")
    notes = _packed_sheet_notes(sheet_type, bool(merge_duplicates))
    if notes:
        result["warnings"] = notes
    return result


@mcp.tool()
def export_layer(
    filename: str,
    layer: str,
    output: str,
    frame: int = 1,
    scale: int = 1,
    overwrite: bool = False,
) -> dict:
    """Export a single layer of one frame as a PNG (others excluded).

    overwrite: Replace `output` if it already exists (default False = no-clobber).
    """
    src = resolve_path(filename)
    # Both halves are needed: no-clobber on the destination, and validation of the
    # arguments. Clamping was the old behaviour on this path (max(0, frame - 1) and
    # max(1, scale)), which let export_layer(frame=99) on a one-frame sprite report
    # {"ok": true, "frame": 99} while writing frame 1. The _require_* helpers raise
    # instead, so the returned values are the ones actually used.
    out = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    layer = _require_layer(src, layer)
    scale = _require_scale(scale, src)
    frame = _require_frame(src, frame)
    run_cli([
        str(src), "--layer", CliName(layer),
        "--frame-range", f"{frame - 1},{frame - 1}",
        "--scale", str(scale),
        "--save-as", str(out),
    ])
    return {"ok": True, "output": str(out), "layer": layer, "frame": frame, "scale": scale,
            "bytes": _verify_written(out, "export_layer")}


@mcp.tool()
def export_layers(
    filename: str,
    output_pattern: str,
    scale: int = 1,
    include_hidden: bool = False,
    overwrite: bool = False,
) -> dict:
    """Export each layer to its own image file.

    output_pattern must contain "{layer}" (e.g. "layers/{layer}.png"); add "{frame}" too
    for animations, or each layer's frames are numbered from 1 before the extension
    ("body1.png", "body2.png"). A group layer is exported too, as its layers drawn
    together; "{group}" is the group a layer is in, empty at the top. include_hidden also
    exports hidden layers, each drawn as if every layer were visible.

    The server works out every filename itself, checks each one, and returns them in
    "files". A layer whose name has a path separator is refused, as are two layers that
    would make the same file.

    overwrite: Replace files the export would write that already exist (default False =
    no-clobber: any one existing refuses the whole export).
    """
    if "{layer}" not in output_pattern:
        raise ValidationFailed('output_pattern must contain "{layer}".')
    return _export_pattern(filename, output_pattern, scale, overwrite, split_layers=True,
                           include_hidden=include_hidden)


@mcp.tool()
def export_tags(
    filename: str, output_pattern: str, scale: int = 1, overwrite: bool = False
) -> dict:
    """Export each animation tag's frames to their own files.

    output_pattern must contain "{tag}" (and usually "{frame}"), e.g.
    "anim/{tag}_{frame}.png". "{frame}" counts each tag's frames from 0; with no frame
    placeholder they are numbered from 1 before the extension. A sprite with no tags is
    refused, and so are two tags of the same name.

    overwrite: Replace files the export would write that already exist (default False =
    no-clobber).
    """
    if "{tag}" not in output_pattern:
        raise ValidationFailed('output_pattern must contain "{tag}".')
    return _export_pattern(filename, output_pattern, scale, overwrite, split_tags=True)


@mcp.tool()
def export_onion_skin(
    filename: str,
    frame: int,
    output: str,
    previous: int = 2,
    next: int = 0,
    ghost_opacity: int = 80,
    scale: int = 4,
    overwrite: bool = False,
) -> dict:
    """Export a frame with neighbouring frames ghosted behind it (onion skin).

    Args:
        frame: The in-focus frame (drawn fully opaque), 1-based.
        previous, next: How many earlier/later frames to ghost.
        ghost_opacity: Max opacity (0-255) of the nearest ghost; further frames fade.
        scale: Integer upscaling factor for the output PNG.
        overwrite: Replace `output` if it already exists (default False = no-clobber).
    """
    src = resolve_path(filename)
    scale = _require_scale(scale, src)
    out_path = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    args = {
        "src": lua_path(src),
        "output": lua_path(out_path),
        "frame": int(frame),
        "previous": max(0, int(previous)),
        "next": max(0, int(next)),
        "ghost_opacity": max(0, min(255, int(ghost_opacity))),
        "scale": scale,
    }
    body = FRAME_GUARD_LUA + """
    local spr = open_sprite(ARG.src)
    local cur = require_frame(spr, ARG.frame, "frame")
    local W, H = spr.width, spr.height
    local out = Image(ImageSpec{ width = W, height = H, colorMode = ColorMode.RGB })
    out:clear()
    local function ghost(f, op)
      if f < 1 or f > #spr.frames or op <= 0 then return end
      local g = Image(ImageSpec{ width = W, height = H, colorMode = ColorMode.RGB })
      g:clear(); g:drawSprite(spr, f)
      out:drawImage(g, Point(0, 0), op, BlendMode.NORMAL)
    end
    for k = ARG.previous, 1, -1 do
      ghost(cur - k, math.floor(ARG.ghost_opacity * (ARG.previous - k + 1) / (ARG.previous + 1)))
    end
    for k = 1, ARG.next do
      ghost(cur + k, math.floor(ARG.ghost_opacity * (ARG.next - k + 1) / (ARG.next + 1)))
    end
    local c = Image(ImageSpec{ width = W, height = H, colorMode = ColorMode.RGB })
    c:clear(); c:drawSprite(spr, cur)
    out:drawImage(c, Point(0, 0), 255, BlendMode.NORMAL)

    local osp = Sprite(W, H, ColorMode.RGB)
    osp.cels[1].image = out
    app.sprite = osp
    if ARG.scale > 1 then
      app.command.SpriteSize{ ui = false, width = W * ARG.scale, height = H * ARG.scale, method = "nearest" }
    end
    osp:saveAs(ARG.output)
    RESULT = { ok = true, output = ARG.output, frame = cur }
    """
    return run_lua(body, args)


@mcp.tool()
def export_motion_trail(
    filename: str,
    output: str,
    tag: str | None = None,
    frames: list[int] | None = None,
    scale: int = 6,
    overwrite: bool = False,
) -> dict:
    """Export every frame of a motion composited into one image, the oldest faintest.

    The way to judge whether a whole motion reads: arc shape, spacing and squash are all
    visible at once in a still image that can be studied, where a GIF moves on before a
    defect can be seen, and `export_onion_skin` shows only a few frames either side of one.

    Args:
        filename: The sprite.
        output: The image to write. Use .png: the fades are alpha, which a GIF cannot keep.
        tag: Composite this tag's frames.
        frames: Or these frames (1-based), in the order given. Pass neither for every
            frame of the sprite, and not both.
        scale: Integer upscaling of the output (default 6). The scaled image is held to
            the same caps as any canvas.
        overwrite: Replace `output` if it already exists (default False = no-clobber).

    Frame i of n is drawn at opacity 255 * i / n, so the last is fully opaque and on top.
    An opaque Background layer would bury every frame under the next, so when there is one
    it is drawn once, as of the last frame, and the frames contribute their other layers.

    Returns the frames used, the opacity each was drawn at, and whether a Background was
    laid underneath.
    """
    if tag is not None and frames is not None:
        raise ValidationFailed("pass tag or frames, not both: they name the same thing twice.")
    frame_list = None
    if frames is not None:
        if not frames:
            raise ValidationFailed("frames is empty; pass at least one frame, or omit it "
                                   "for every frame of the sprite.")
        check_list_length("frames", frames, MAX_MOTION_FRAMES,
                          remedy="Composite a shorter stretch, or a tag.")
        frame_list = [FrameRef.arg(f"frames[{i}]", f) for i, f in enumerate(frames, 1)]
    scale = check_count("scale", scale, MAX_CANVAS_DIMENSION, minimum=1)
    src = resolve_path(filename)
    # From the header, before the launch; the Lua check below is the backstop for a
    # source whose header cannot be read.
    scale = _require_scale(scale, src)
    out_path = ensure_output_path(output, overwrite=overwrite, error_type=ExportError)
    args = {
        "src": lua_path(src),
        "output": lua_path(out_path),
        "tag": tag,
        "frames": frame_list,
        "scale": scale,
        "max_dimension": MAX_CANVAS_DIMENSION,
        "max_pixels": MAX_CANVAS_PIXELS,
        "max_frames": MAX_MOTION_FRAMES,
    }
    body = FRAME_GUARD_LUA + """
    local spr = open_sprite(ARG.src)
    local list = {}
    if ARG.tag ~= nil then
      local found, names = nil, {}
      for _, t in ipairs(spr.tags) do
        names[#names + 1] = t.name
        if t.name == ARG.tag then found = t end
      end
      if found == nil then
        error("the sprite has no tag named '" .. ARG.tag .. "'; its tags are: " ..
              (#names > 0 and table.concat(names, ", ") or "none") .. ".", 0)
      end
      for f = found.fromFrame.frameNumber, found.toFrame.frameNumber do list[#list + 1] = f end
    elseif ARG.frames ~= nil then
      for i, f in ipairs(ARG.frames) do list[i] = require_frame(spr, f, "frames[" .. i .. "]") end
    else
      for f = 1, #spr.frames do list[f] = f end
    end
    -- The same cap as an explicit list, for a tag or the whole sprite: each frame is a
    -- full-canvas composite, and only here is the count of either known.
    if #list > ARG.max_frames then
      error(string.format("that is %d frames; a motion trail composites at most %d. " ..
            "Pass a tag or a shorter frames list.", #list, ARG.max_frames), 0)
    end

    local W, H = spr.width, spr.height
    local OW, OH = W * ARG.scale, H * ARG.scale
    if OW > ARG.max_dimension or OH > ARG.max_dimension or OW * OH > ARG.max_pixels then
      error(string.format("a %dx%d sprite at scale %d is a %dx%d image, past the canvas " ..
            "caps (%d px per axis, %d px in all). Use a smaller scale.",
            W, H, ARG.scale, OW, OH, ARG.max_dimension, ARG.max_pixels), 0)
    end

    -- The Background, if a visible one exists, is laid once underneath and kept out of the
    -- frames: every frame of an opaque sprite is opaque, so the last one, drawn at full
    -- opacity, would otherwise cover the whole trail. Its visibility is changed in memory
    -- only; this sprite is never saved.
    local bg = nil
    for _, lyr in ipairs(spr.layers) do
      if lyr.isBackground and lyr.isVisible then bg = lyr end
    end
    local out = Image(W, H, ColorMode.RGB)
    out:clear()
    if bg ~= nil then
      local shown = {}
      for _, lyr in ipairs(spr.layers) do
        if not lyr.isBackground and lyr.isVisible then
          lyr.isVisible = false
          shown[#shown + 1] = lyr
        end
      end
      local base = Image(W, H, ColorMode.RGB)
      base:clear()
      base:drawSprite(spr, list[#list])
      out:drawImage(base, Point(0, 0), 255, BlendMode.NORMAL)
      for _, lyr in ipairs(shown) do lyr.isVisible = true end
      bg.isVisible = false
    end

    local opacities = {}
    for i, f in ipairs(list) do
      local op = math.floor(255 * i / #list + 0.5)
      local img = Image(W, H, ColorMode.RGB)
      img:clear()
      img:drawSprite(spr, f)
      out:drawImage(img, Point(0, 0), op, BlendMode.NORMAL)
      opacities[i] = op
    end
    if bg ~= nil then bg.isVisible = true end

    local osp = Sprite(W, H, ColorMode.RGB)
    osp.cels[1].image = out
    app.sprite = osp
    if ARG.scale > 1 then
      app.command.SpriteSize{ ui = false, width = OW, height = OH, method = "nearest" }
    end
    osp:saveAs(ARG.output)
    RESULT = { ok = true, output = ARG.output, frames = list, opacities = opacities,
               background = (bg ~= nil), width = OW, height = OH }
    """
    return run_lua(body, args)


@mcp.tool()
def export_frames(
    filename: str, output_pattern: str, scale: int = 1, overwrite: bool = False
) -> dict:
    """Export each frame to its own image file.

    output_pattern must contain a frame number: "{frame}" (from 0), "{frame1}" (from 1)
    or "{frame001}" (from 1, three digits), e.g. "frames/walk_{frame}.png". "{layer}" in
    it exports each visible layer's frames separately; "{tag}" exports each tag's frames
    (numbered within the tag) and skips frames outside every tag. The server works out
    every filename itself and returns them in "files".

    overwrite: Replace files the export would write that already exist (default False =
    no-clobber).
    """
    if not re.search(r"\{(?:frame|tagframe)\d*\}", output_pattern):
        raise ValidationFailed('output_pattern must contain "{frame}" (or "{frame1}", '
                               '"{frame001}"), e.g. "out_{frame}.png".')
    return _export_pattern(filename, output_pattern, scale, overwrite)


@mcp.tool()
def import_image(input_image: str, output: str, overwrite: bool = False) -> dict:
    """Create an editable .aseprite sprite from a flat image (.png/.bmp/.jpg/...).

    Args:
        input_image: Source raster image.
        output: Destination .aseprite path.
        overwrite: Replace `output` if it already exists (default False = no-clobber).
    """
    src = resolve_path(input_image)
    # The decompression-bomb guard the stamping tools run, before anything is launched or
    # created: a solid-colour PNG a few kilobytes on disk can declare 16384x16384, which
    # Aseprite allocates the moment it opens the file.
    check_image_dimensions(str(src))
    dst = ensure_output_path(output, overwrite=overwrite)
    # This writes a sprite, so unlike every other tool in this module it has to forget any
    # selection sitting beside that path. None of the exports may: `with_suffix` maps
    # `hero.png` and `hero.aseprite` onto the same `hero.msk`, so an export doing this
    # would throw away the selection of the sprite it was exporting.
    discard_selection_sidecar(dst)
    args = {
        "src": lua_path(src),
        "dst": lua_path(dst),
    }
    body = """
    local spr = open_sprite(ARG.src)
    spr:saveAs(ARG.dst)
    RESULT = sprite_info(spr)
    """
    info = run_lua(body, args)
    info["path"] = str(dst)
    return info
