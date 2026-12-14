"""The files a pattern export writes, worked out here, never by Aseprite.

`export_frames`, `export_layers` and `export_tags` take a pattern such as
``anim/{tag}_{frame}.png``. Aseprite can expand such a pattern itself, but its expansion
differs from any model of it in ways that are easy to miss: an empty {tag} on a sprite
with no tags, a group's own name in {group}, a frame folder that is a link. Each such
difference can let a file land outside the workspace. So no filename holding a brace is ever
handed to Aseprite. This module expands the pattern into the complete list of literal
paths, by the rule below, before anything runs; each path then goes through the sandbox
and the ordinary no-clobber check, and one script renders exactly those files.

The rule. A pattern is literal text and these placeholders, written exactly so:

* ``{frame}``: the frame number, counted from 0. ``{frame1}`` counts from 1, and
  ``{frame001}`` from 1 padded to three digits: the digits are the first number and their
  count the width. Under a split by tag (``export_tags``, or any {tag} placeholder) it is
  the frame's place in the tag, counted from the tag's first frame, as Aseprite numbers it.
* ``{tagframe}``: the frame's place in its tag, with the same digits rule. Like {tag}, it
  splits the export by tag.
* ``{duration}``: the frame's duration in milliseconds.
* ``{layer}``: the layer's name. Present in a pattern, it splits the export by layer.
* ``{group}``: the name of the group the layer is in, empty for a layer at the top. For a
  group layer, the group *it* is in, never its own name (Aseprite uses its own name).
* ``{tag}``, ``{innertag}``, ``{outertag}``: the tag being exported. Present in a pattern,
  any of them splits the export by tag; a frame outside every tag is then not exported
  (as Aseprite does), and ``export_tags`` on a sprite with no tags is refused rather than
  exporting every frame under an empty name.
* ``{title}``, ``{name}``, ``{extension}``: the source file's stem, name and extension.

A split by layer exports every visible layer, groups included (a group as its visible
children drawn together); ``include_hidden`` exports every layer, drawn as if all were
visible. With no frame placeholder, an item of more than one frame gets its number,
counted from 1, before the extension: ``{layer}.png`` on four frames is ``body1.png`` to
``body4.png``, as Aseprite names them. Anything else in braces is refused.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from .errors import WorkspaceError

# More files than this from one call is refused before anything is written.
MAX_EXPORT_FILES = 10_000

_TOKEN = re.compile(r"\{([^{}]*)\}")
_NUMBERED = re.compile(r"(frame|tagframe)(\d*)")
_LAYER_WORDS = {"layer", "group"}
_TAG_WORDS = {"tag", "innertag", "outertag", "tagframe"}
_FILE_WORDS = {"title", "name", "extension"}
ACCEPTED = ("{frame} (or {frame1}, {frame001}: the digits are the first number and the "
            "width), {tagframe} (the same), {duration}, {layer}, {group}, {tag}, {innertag}, "
            "{outertag}, {title}, {name} and {extension}")


@dataclass
class Layer:
    name: str
    parent: int          # index into the layer list, -1 at the top
    visible: bool        # its own flag; a hidden group hides what is in it


@dataclass
class Sprite:
    layers: list[Layer] = field(default_factory=list)
    tags: list[tuple[str, int, int]] = field(default_factory=list)   # name, first, last (1-based)
    durations: list[int] = field(default_factory=lambda: [100])      # ms, one per frame


@dataclass(frozen=True)
class Item:
    path: str            # relative or absolute, brace-free, as the pattern spells it
    layer: int           # index into the layer list, or -1 for the whole sprite
    frame: int           # 1-based
    said: str            # what it is, for messages: "layer 'arm', frame 3"


# Characters Windows does not allow in a file name. Aseprite fails on them with an error
# that says nothing useful, so they are refused before anything runs, naming the pattern,
# layer or tag they came from. ":" is left to the sandbox, which explains streams.
WINDOWS_FORBIDDEN = '"<>|?*' + "".join(chr(c) for c in range(1, 32))


def _forbidden(text: str) -> str | None:
    if os.name != "nt":
        return None
    for ch in text:
        if ch in WINDOWS_FORBIDDEN:
            return ch
    return None


def words(pattern: str) -> list[str]:
    """The placeholders of `pattern`, refusing anything that is not on the list."""
    rest = _TOKEN.sub("", pattern)
    bad = _forbidden(rest)
    if bad is not None:
        raise WorkspaceError(
            f"The pattern '{pattern}' contains {bad!r}, which Windows does not allow in a "
            "file name. Nothing was exported.")
    if "{" in rest or "}" in rest:
        raise WorkspaceError(
            f"The pattern '{pattern}' has a brace that does not open or close a "
            f"placeholder. The placeholders are {ACCEPTED}.")
    found = _TOKEN.findall(pattern)
    for word in found:
        if not (word in _LAYER_WORDS or word in _TAG_WORDS or word in _FILE_WORDS
                or word == "duration" or _NUMBERED.fullmatch(word)):
            raise WorkspaceError(
                f"An output pattern may not use {{{word}}}. The placeholders are {ACCEPTED}, "
                "written exactly so.")
    return found


def unsafe_name(name: str) -> str | None:
    """Why a layer or tag name cannot be part of a filename, or None if it can.

    A name may not make or leave a folder (a separator, or a name that is "." or ".."
    after Windows drops trailing dots and spaces) and may not hold a brace or a NUL. It is
    refused outright, even when the file would land inside the workspace: a name in a
    sprite is a label, and a label must never create folders. On Windows the characters
    Windows forbids in a file name are refused too. Everything else is judged where the
    file lands, by the sandbox."""
    if "/" in name or "\\" in name:
        return "it contains a path separator"
    if any(ch in name for ch in "{}\x00"):
        return "it contains a brace or a null character"
    bad = _forbidden(name)
    if bad is not None:
        return f"it contains {bad!r}, which Windows does not allow in a file name"
    folded = name.rstrip(". ") if os.name == "nt" else name
    if name and folded in ("", ".", ".."):
        return f"it is {name!r}, which names a folder, not a file"
    return None


def _shown(layers: list[Layer], index: int) -> bool:
    while index >= 0:
        if not layers[index].visible:
            return False
        index = layers[index].parent
    return True


def _number(word: str, value: int) -> str:
    digits = _NUMBERED.fullmatch(word).group(2)
    start, width = (int(digits), len(digits)) if digits else (0, 1)
    return str(start + value).zfill(width)


def _numbered(path: str, number: int) -> str:
    """`number` before the extension of the last component, as Aseprite adds it."""
    head, sep, last = path.rpartition("/")
    stem, dot, ext = last.rpartition(".")
    last = f"{stem}{number}.{ext}" if dot and stem else f"{last}{number}"
    return f"{head}{sep}{last}"


def plan(pattern: str, sprite: Sprite, *, source_name: str, split_layers: bool = False,
         split_tags: bool = False, include_hidden: bool = False) -> list[Item]:
    """Every file the export writes, by the rule in this module's docstring, in order.

    Refuses: a placeholder off the list, a layer or tag name that cannot name a file,
    a split by tag on a sprite with no tags, more than
    MAX_EXPORT_FILES files, and two items that would be written to the same path (named).
    The paths are not checked against the sandbox here; the caller does that, for each."""
    pattern = str(pattern).replace("\\", "/")
    found = words(pattern)
    split_layers = split_layers or any(w in _LAYER_WORDS for w in found)
    split_tags = split_tags or any(w in _TAG_WORDS for w in found)
    numbered = any(_NUMBERED.fullmatch(w) for w in found)

    layers = list(enumerate(sprite.layers)) if split_layers else [(-1, None)]
    if split_layers:
        layers = [(i, lay) for i, lay in layers if include_hidden or _shown(sprite.layers, i)]
        used = [w for w in found if w in _LAYER_WORDS]
        for _, lay in layers:
            why = unsafe_name(lay.name)
            if why and "layer" in used:
                raise WorkspaceError(f"The layer {lay.name!r} cannot name a file, because {why}. "
                                     "Nothing was exported. Rename the layer.")
        for _, lay in layers:
            parent = sprite.layers[lay.parent].name if lay.parent >= 0 else ""
            why = unsafe_name(parent)
            if why and "group" in used:
                raise WorkspaceError(f"The group {parent!r} cannot name a file, because {why}. "
                                     "Nothing was exported. Rename the group.")
    frames = len(sprite.durations)
    if split_tags:
        if not sprite.tags:
            raise WorkspaceError("The sprite has no tags, so there is nothing to export by tag. "
                                 "Add a tag (add_tag), or use export_frames without {tag}.")
        for name, _, _ in sprite.tags:
            why = unsafe_name(name)
            if why:
                raise WorkspaceError(f"The tag {name!r} cannot name a file, because {why}. "
                                     "Nothing was exported. Rename the tag (set_tag).")
        spans = [(name, list(range(max(1, a), min(frames, b) + 1))) for name, a, b in sprite.tags]
    else:
        spans = [(None, list(range(1, frames + 1)))]

    total = len(layers) * sum(len(f) for _, f in spans)
    if total > MAX_EXPORT_FILES:
        raise WorkspaceError(f"That export would write {total} files; the most one call may "
                             f"write is {MAX_EXPORT_FILES}. Export fewer layers, tags or frames.")
    file_values = {"title": source_name.rsplit(".", 1)[0] if "." in source_name else source_name,
                   "name": source_name,
                   "extension": source_name.rsplit(".", 1)[1] if "." in source_name else ""}

    items: list[Item] = []
    for index, lay in layers:
        for tag, span in spans:
            for place, frame in enumerate(span):
                values = dict(file_values)
                values["duration"] = str(sprite.durations[frame - 1])
                if lay is not None:
                    values["layer"] = lay.name
                    values["group"] = sprite.layers[lay.parent].name if lay.parent >= 0 else ""
                if tag is not None:
                    values.update(tag=tag, innertag=tag, outertag=tag)

                def fill(match, values=values, place=place, frame=frame, tag=tag):
                    word = match.group(1)
                    if _NUMBERED.fullmatch(word):
                        counted = place if tag is not None else frame - 1
                        return _number(word, counted)
                    return values[word]

                path = _TOKEN.sub(fill, pattern)
                if not numbered and len(span) > 1:
                    path = _numbered(path, place + 1)
                said = ", ".join(x for x in (
                    f"layer {lay.name!r}" if lay is not None else "",
                    f"tag {tag!r}" if tag is not None else "", f"frame {frame}") if x)
                items.append(Item(path, index, frame, said))
    return items
