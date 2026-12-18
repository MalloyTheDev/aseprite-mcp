# Tool notes

Tools whose arguments or terms are easy to misread from the tool description alone, and
how Aseprite is found.
What is written here was read from the implementation and run against it: the tool
descriptions in [`TOOLS.md`](TOOLS.md) say what each argument is called, and this page says
what it does.

- [Outline: three senses, and the ordering rule](#outline-three-senses-and-the-ordering-rule)
- [`generate_ramp`: `sat_curve` and `easing`](#generate_ramp-sat_curve-and-easing)
- [`validate_sprite_for_game_export`: each criterion](#validate_sprite_for_game_export-each-criterion)
- [`surface_emission`: a source that matches the ramp](#surface_emission-a-source-that-matches-the-ramp)
- [Effect layers: where they go](#effect-layers-where-they-go)
- [Finding Aseprite: the locations checked](#finding-aseprite-the-locations-checked)

## Outline: three senses, and the ordering rule

The word "outline" is used for three different operations. They sit at different points in
a drawing, and most of the confusion about "outline before shading" or "outline after
shading" is two people meaning different ones.

1. **The form boundary.** The edge of the silhouette: the pixels where the shape stops and
   transparency (or the next part) begins. It is made while the shape is blocked in, by
   `draw_ellipse_in_box`, `draw_rectangle`, `draw_pixel_map` and the like, and it has to
   exist before shading, because `shade_region_by_light` reads depth from it: the distance
   from each pixel to the edge decides where the form turns away from the light. There is
   no tool that adds this one afterwards; it is the shape.
2. **The keyline.** A separate, usually darker line drawn round the finished shape for
   contrast and separation: `add_outline` (one colour, a chosen width, optionally weighted by
   `light_angle`) or `outline_smart` (colours taken from the shape's own ramp). It is drawn
   outside the silhouette, into transparency, so it never eats into the art. It is normally
   the last step of the drawing, and the server's own instructions put `outline_smart`
   after `shade_region_by_light` and `specular_highlight`. `assess_sprite` measures it as
   `keyline_integrity`: whether the darkest colour in the sprite lies along the border.
3. **A cleanup pass on the edge.** `normalize_edge_runs` evens the run lengths along the
   silhouette's diagonals, by adding single pixels in colours the boundary already holds.
   It changes no colour and cannot move the silhouette's extent. It is a repair to sense 1
   or 2 and is run after either, not a third kind of line. (`modify_selection` with an
   outline operation is a fourth thing again: it works on the selection, not on pixels.)

**The ordering rule, stated so it holds in all three senses.** Sense 1 is drawn before
shading, and sense 2 after it. Because a keyline added early is still on the canvas when a
later shading pass runs, the operative rule is: **every shading pass that runs after a
keyline must be scoped**, with `base_color` and a tight `tolerance` (or a selection made
first), so that it reaches only the material it was meant for. An unscoped
`shade_region_by_light` treats every opaque pixel as the region, and the keyline is shaded
along with the fill.

Measured, on a 32x32 filled disc outlined with a dark keyline and then shaded with a
five-step ramp:

| Shading pass after the keyline | Pixels shaded | Keyline pixels left | Region bounds |
| --- | --- | --- | --- |
| Unscoped | 944 (812 fill + 132 keyline) | 0 | 34x34, one pixel past the disc on each side |
| `base_color` = the fill, `tolerance=1.0` | 812 | 132 | 32x32, the disc |

The unscoped pass consumed the keyline, and the region it reported grew to include it. A
keyline that stays out of the way of shading needs no scope; one that is already there does.

**A keyline that is not on the ramp costs `palette_conformance`.** `assess_sprite` with a
`ramp` reports the fraction of opaque pixels whose colour is exactly on it. Shading with
`shade_region_by_light` scores 1.0, since every output pixel comes from the ramp. On the
same disc, adding a `add_outline` keyline in a colour that is not in the ramp took it from
1.0 to 0.86 (the keyline is 14 percent of the opaque pixels); passing the ramp with the
keyline colour added as its first entry scored 1.0 again. So declare the keyline as part
of the ramp when you assess, or draw it with `outline_smart`, whose pixels come from the
ramp.

**What the showcase does.** Eight scripts in
[`scripts/showcase`](../scripts/showcase) (`bounce`, `dungeon`, `golem`, `items`, `orb`,
`skeleton`, `walk`, `zorder`) call an outlining tool after a shading tool. That is sense 2,
last, which is what the server's instructions recommend, and it is consistent with the rule
above. The one script that shades again after an outline, `dungeon.py` (the sconce, after the
room's first outline), scopes the pass with `base_color`, `tolerance=1.0` and a layer of its
own. Nothing in the showcase
contradicts the rule, and no showcase script needed changing. No page of this project
states "outline before shading" as a rule; where that wording turns up, it means sense 1.

## `generate_ramp`: `sat_curve` and `easing`

`generate_ramp(base_color, steps=5, ...)` returns `steps` colours, darkest first, built
round `base_color`: lightness is spread across `light_range` (default 0.6 of the full
range) centred on the base, and each of `sat_curve`, `easing` and the hue arguments changes
one part of how. Both are validated; any other value is refused. The defaults are
`sat_curve="linear"` and `easing="linear"`.

### `easing`: how lightness is spread over the steps

| Value | What it does to the ramp | Use it when |
| --- | --- | --- |
| `linear` (default) | Equal steps in HLS lightness: step `i` of `n` sits at `i / (n - 1)` of the way through `light_range`. | You want an even ramp, or need the same colours an earlier call gave. |
| `perceptual` | The position along the ramp is raised to the power 1.5 before it is used, so the dark steps bunch together and the light steps spread: every step between the two ends moves darker, and the ends stay where they were. The base colour is then no longer the middle step. | The shadow end looks muddy: equal steps in HLS lightness are not equal steps to the eye, and the dark steps of a linear ramp read as further apart than the light ones. |

This `easing` is a lightness curve, nothing more. It is not the Oklab blend that
`ramp_between` does with the same argument name: `ramp_between` takes two end colours and
its `perceptual` setting walks the straight line between them in Oklab. The two tools
share a word and have different arithmetic.

### `sat_curve`: how saturation moves across the ramp

`saturation_shift` is a percentage, and `sat_curve` decides where it bites.

| Value | What it does to the ramp | Use it when |
| --- | --- | --- |
| `linear` (default) | Saturation changes steadily from the dark end to the light end: the dark end is scaled by `1 - shift/200` and the light end by `1 + shift/200`. A positive `saturation_shift` makes the highlight the most saturated step; a negative one makes the shadow the most saturated. | A one-sided drift is wanted, such as a ramp that goes greyer toward the light (`saturation_shift` negative). |
| `peak` | Saturation is full at the midtone and falls toward both ends, by `shift/100` at either end. A positive `saturation_shift` is what desaturates the ends; a negative one pushes them above the base. | You want what a hand-built ramp does: the highlight washes out toward the light and the deepest shadow toward ambient, with the middle holding the colour. |

The `sat_floor` and `grey_steps` that `generate_ramp` reports cover the ramp's interior and
not its two end steps (when it is long enough to have an interior), so a `peak` ramp whose
ends wash out is not reported as grey for that: what cannot be grey is the middle, where
most of a sprite's pixels live.

### A small example

The same base (`#c0504d`), five steps, `saturation_shift` set as shown. These colours are
what the tool returned:

| Call | Colours, darkest first |
| --- | --- |
| defaults | `#56201e` `#8e3532` `#c0504d` `#d48886` `#e8bfbe` |
| `easing="perceptual"` | `#56201e` `#722a28` `#a63d3b` `#cc716f` `#e8bfbe` |
| `saturation_shift=60` | `#4d2827` `#873b39` `#c0504d` `#da8280` `#eeb9b8` |
| `saturation_shift=60, sat_curve="peak"` | `#45302f` `#873b39` `#c0504d` `#ce8d8b` `#dbcbcb` |

In the `linear` rows the middle step is the base. With `perceptual` the three middle steps
are all darker than before and the base is not among them, while the two ends stay put.
With `peak` the two ends move toward grey (`#dbcbcb` is close to neutral) while the middle
step stays the base, which is the classic highlight wash-out.

A value that is not one of these is refused with the value received and what is accepted,
for example `easing is 'x'; it must be "linear" (equal steps of lightness) or "perceptual"
(closer steps at the dark end).` `ramp_between` refuses a bad `easing` the same way, and
`shade_region_by_light` names the value it received for `ambient`, `rim`, `light_z`, `bulge`
and `tolerance`, and the number of colours in a `ramp` that is too short. Colour strings
that cannot be parsed say what a hex, `r,g,b` or `r,g,b,a` colour looks like. A value is
echoed in at most 80 characters: a longer one is cut there and its full length is given.


Neither option creates saturation: both only scale what the base colour has. A base picked
for its value (a grey stone) has almost none, and `chroma` is the argument that sets it
(HLS saturation, 0 to 1).

## `validate_sprite_for_game_export`: each criterion

`validate_sprite_for_game_export(filename, ...)` checks a sprite against the criteria you
pass. **Every criterion is optional, and one that is not passed is not enforced**:
`None` means unset. An empty list sets no restrictions. The result is a
`workflow_manifest.v1` manifest of kind `validation`, whose `validation` section holds
`passed`, `checks[]`, `errors[]` and `warnings[]`. `validation.passed` is the verdict, and
it is true when no error-level check failed; the top-level `ok` only says the check ran.
Each entry in `checks` has a `name`, `ok`, a `level` (`error` or `warning`) and, when it
failed, a `detail`. Filenames, including `expected_exports` and `spritesheet_data`, are
relative to the workspace, like every other path.

Two checks always run. A file that does not exist fails `file_exists`, and one Aseprite
cannot open fails `opens`; both are errors, and no other check is made.

| Argument | Check name | What is checked | Fails when | To fix it |
| --- | --- | --- | --- | --- |
| `expected_width` | `width` | The canvas width, in pixels, equals it. | The width is anything else. | `resize_canvas` or `scale_sprite`, or correct the value. |
| `expected_height` | `height` | The canvas height equals it. | Likewise. | As above. |
| `tile_multiple` | `tile_multiple` | The width and the height are each a whole multiple of it. | Either is not (a 30x20 canvas fails 16 and passes 10). Zero and negative values are refused. | Choose a positive multiple or resize the canvas. |
| `allowed_color_modes` | `color_mode` | The sprite's colour mode is in the list: `rgb`, `gray`, `indexed` or `tilemap`. Names ignore case and surrounding spaces. `grey`, `grayscale` and `greyscale` all match `gray`, as in `set_color_mode`. | The mode is not in the list. Unknown names are refused. | `set_color_mode`, or add the mode to the list. |
| `min_frames` | `min_frames` | The frame count is at least this. | There are fewer frames. | `add_frame` or `duplicate_frame`. |
| `max_frames` | `max_frames` | The frame count is at most this. | There are more. | `remove_frame`. |
| `required_tags` | `required_tags` | Every name in the list is the name of an animation tag. Case matters. | One or more are missing; the detail lists them. | `add_tag` with that name. |
| `max_palette_size` | `max_palette_size` | The palette has at most this many entries. This counts entries in the palette, not colours the art uses. | The palette is larger. Not checked when the sprite reports no palette size. | `resize_palette`, `quantize_palette`. |
| `require_transparent_background` | `transparent_background` | The pixel at each of the four canvas corners, in frame 1 as composited, has alpha 0. | Any corner is opaque: an error. A corner that cannot be read raises, as any failed pixel read does, and is not reported as a failed check. | Clear the background (`clear_layer`, `convert_background_to_layer`), or leave the argument unset. |
| `expected_exports` | `expected_exports` | Each path in the list exists. Only existence is checked: not that it is a valid image, or newer than the sprite. | One or more are missing; the detail lists them. An empty list passes. | Export them (`export_png` and the others), or correct the path. |
| `spritesheet_data` | `spritesheet_metadata` | The path exists and parses as UTF-8 JSON. The contents are not inspected. | The file is missing, cannot be read, is not UTF-8, or is not valid JSON. | Export the sheet with its JSON data, or correct the path. |

Three soft checks run without being asked for. They are warnings and never change `passed`:

| Check name | Warns when |
| --- | --- |
| `canvas_size` | The width or the height is over 1024 pixels. |
| `animation_tags` | The sprite has more than one frame and no animation tag at all. |
| `layer_names` | A layer's name is blank or is Aseprite's default, `Layer 1`, `Layer 2` and so on. |

A passing report lists its checks with `ok: true` and an empty `detail`; a failing one
puts the failure in `errors` (or `warnings`) as well, and the manifest's
`suggested_next_actions` turn each error into a "Fix:" line.

## `surface_emission`: a source that matches the ramp

`surface_emission(filename, ramp, source_color, ...)` lifts the surface around a glowing
source up the surface's own ramp. A pixel counts as the source when it is within
`source_tolerance` of `source_color`, by the same weighted RGB distance used to match the
ramp. If `source_color` is close to a ramp step, pixels of that step are source as well as
surface, and the light spreads from all of them across the region instead of from the gem.
What the tool does about it depends on whether you set `source_tolerance`:

| `source_tolerance` | `source_color` against the ramp | What happens |
| --- | --- | --- |
| Left at its default (it follows `tolerance`) | Not within it of any ramp step | The call runs as before. |
| Left at its default | Within it of a step, but not equal to one | It is tightened to just under half the distance to the nearest such step, so only pixels closer to the source than to the ramp count as source (a pixel exactly halfway is surface), and the result's `warnings` say what it was set to. |
| Left at its default | Equal to a ramp step (distance 0) | Refused before anything is written, naming the step. |
| Given | Within it of a step | Proceeds, and the result carries a warning naming the overlapping steps. |
| Either side given as `index:N` | Not measurable | An index has no colour until the file is open, so none of the rows above can apply: the call proceeds, and the result's `warnings` say the check was not made and how to tell if the two share colours (`source_pixels` far larger than the source you drew). Give colours to have it checked. |

Passing `source_tolerance` is also how the legitimate case is kept: a white-hot core drawn
in the ramp's top colour, with the surface lower down the ramp, is refused by the default
and runs with `source_tolerance=0`, which matches the source colour exactly (the warning
still appears, since the overlap is still there). In a test on a green disc with a
top-step source, the refusal read: `source_color #a1ccac cannot be told apart from the
ramp ... Nothing was changed.`, and a source 5.4 away from the top step ran with
`source_tolerance` set to 2.7. None of the showcase scripts call this tool.

## Effect layers: where they go

`cast_shadow`, `glow` and `add_drop_shadow` each put their effect on a layer of its own.
That layer goes **directly below its subject, inside the subject's group when the subject
has one**, so hiding or moving the group takes the effect with it. On a subject at `#2/1`
(the first layer of the second top-level group) the effect lands at `#2/1` and the subject
moves up to `#2/2`. A subject at the top level gets an effect at the top level, as before.
Before this was fixed (issue 331) the effect layer for a subject inside a group was put at
the top level, outside the group.

`cast_shadow` and `glow` reuse their layer on later frames: calling them again on frame 2
with the same `new_layer` writes a second cel into the same layer. `add_drop_shadow` makes
a new layer on every call, so a second frame gets a second layer, named after the subject
with " shadow" on the end.

A layer that already holds the effect but is no longer directly below its subject is
**refused, not moved**: its cels on other frames were composited where it sits now, so
moving it would change frames the call was not asked about, and one the caller moved on
purpose would be dragged back. The refusal gives both addresses and the way forward:

- In the same group: `move_layer` the effect layer to the index named in the message (the
  subject's own index when the effect is above it, one less when it is below), or pass
  `new_layer` with a different name.
- In a different group: `move_layer` only reorders within a group, so pass `new_layer`
  with a different name, or `remove_layer` the misplaced one and apply the effect again on
  each frame it held.

For example, with the effect layer moved to the end of the group:
`The layer named 'shadow' (at '#2/3') is not directly below 'body' (at '#2/1'), so an effect
written into it would not sit where this tool places one. move_layer it to index 1, or pass
new_layer with a different name.` A file made before the fix can hold a misplaced effect
layer; it is refused in the same way. The cross-group message is written from the code and
was not reproduced here.

## Finding Aseprite: the locations checked

When `ASEPRITE_PATH` is unset or empty, the server looks for `aseprite` and `Aseprite` on
`PATH`, then in these install locations, **for the platform it is running on and no
other** (`_CANDIDATES` in [`core/config.py`](../src/aseprite_mcp/core/config.py); `~` is the
home directory). A set `ASEPRITE_PATH` is used alone and never falls back.

| Platform | Locations checked | Source |
| --- | --- | --- |
| Windows | `C:\Program Files (x86)\Steam\steamapps\common\Aseprite\Aseprite.exe`, `C:\Program Files\Aseprite\Aseprite.exe`, `C:\Program Files (x86)\Aseprite\Aseprite.exe` | Documented by Aseprite (its CLI page names the standalone and Steam paths). |
| Windows | `C:\Program Files\Steam\steamapps\common\Aseprite\Aseprite.exe` | Convention (Steam under `Program Files`). |
| macOS | `/Applications/Aseprite.app/Contents/MacOS/aseprite`, `~/Library/Application Support/Steam/steamapps/common/Aseprite/Aseprite.app/Contents/MacOS/aseprite` | Documented by Aseprite. |
| macOS | `~/Applications/Aseprite.app/Contents/MacOS/aseprite`, `/usr/local/bin/aseprite` | Convention (a per-user install; a build from source or a package manager). |
| Linux | `~/.steam/debian-installation/steamapps/common/Aseprite/aseprite` | Documented by Aseprite (Steam on Ubuntu). |
| Linux | `~/.steam/steam/steamapps/common/Aseprite/aseprite`, `~/.local/share/Steam/steamapps/common/Aseprite/aseprite`, `/usr/bin/aseprite`, `/usr/local/bin/aseprite` | Convention (the other Steam roots; a package or a build from source). |

The "Could not locate Aseprite" error lists the names searched on `PATH`, each location
checked for the running platform, whether `ASEPRITE_PATH` was unset or set but empty, and an
example path for that platform. The split between documented and convention is the one the code comment in `config.py`
states, and it matches Aseprite's CLI documentation (aseprite.org/docs/cli). Convention
paths are not in that documentation.
