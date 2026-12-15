# Worked technique examples

These are worked examples of individual tools, not hero art: each one picks a tool or a
small group of tools, shows what it does on a picture, and gives the numbers and the traps
behind it. The pictures are made by scripts in [`scripts/showcase`](../scripts/showcase)
that call the server's tools, and `scripts/verify_showcase.py` rebuilds every one and
compares it byte for byte with the file committed here (see
[`scripts/showcase/README.md`](../scripts/showcase/README.md)). For finished pieces drawn by
Claude, see the two galleries at the top of the [README](../README.md): the studio's and the
plain MCP server's.

Every number under a picture is real output from the run that made it.

## Shade a form, not a filter

*Tools demonstrated: `generate_ramp`, `draw_ellipse_in_box`, `shade_region_by_light`, `dither_band`, `outline_smart`. Built by [`orb.py`](../scripts/showcase/orb.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<p align="center">
  <img src="assets/showcase/shading_stages.png" alt="One disc shown three times: flat colour, then shaded by light direction, then outlined">
</p>
<p align="center">
  <sub>Flat fill, then <code>shade_region_by_light</code>, then <code>outline_smart</code>.
  The <code>dither_band</code> call below runs and changes almost nothing here: on a 24px
  disc with a five-step ramp the chosen pair has no terminator wide enough for a two-pixel
  Bayer cell to sit in, so the third panel differs from the second by its outline and five
  pixels. This caption used to credit it anyway.</sub>
</p>

```python
create_sprite("orb.aseprite", 32, 32)
ramp = generate_ramp("#5a7fd4", steps=5, hue_shift=-40, saturation_shift=-18)["colors"]
draw_ellipse_in_box("orb.aseprite", 4, 4, 24, 24, ramp[2], filled=True)
shade_region_by_light("orb.aseprite", ramp, light_angle=125, light_z=0.55, rim=0.25)
dither_band("orb.aseprite", ramp, from_step=1, to_step=2, pattern="bayer4", width=2)
outline_smart("orb.aseprite", ramp, darken_steps=2, light_angle=125)
```

The order matters: the keyline goes last, and a shading pass run after one must be
scoped. [Tool notes](TOOL_NOTES.md#outline-three-senses-and-the-ordering-rule) has the
three senses of "outline" and the measurements.

A brightness filter would have moved every pixel off the palette. These tools move pixels
*along the ramp*, so the result still uses exactly the five colours it was given: the
shading is made of the palette rather than applied on top of it.

## Animate it, then measure the animation

*Tools demonstrated: `offset_cels`, `apply_timing_curve`, `validate_loop`. Built by [`bounce.py`](../scripts/showcase/bounce.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<p align="center">
  <img src="assets/showcase/throw.gif" width="420" alt="A shaded ball thrown along an arc with its shadow tracking along the ground">
</p>
<p align="center">
  <sub>One <code>offset_cels</code> call for the arc, one for the shadow, one
  <code>apply_timing_curve</code> for the timing, then <code>validate_loop</code> to check it.</sub>
</p>

```python
frames = list(range(1, 13))
offset_cels("throw.aseprite", "ball",   frames, dx=46, arc_height=20)   # the arc
offset_cels("throw.aseprite", "shadow", frames, dx=46)                  # straight along the ground
apply_timing_curve("throw.aseprite", curve="hold_extremes", base_ms=70)
validate_loop("throw.aseprite", layer="ball", loops=False)
```

```text
spacing      8.06  6.4  6.4  5.0  4.03  4.0  4.03  5.0  6.4  6.4  8.06
contact_row    32   25   20   16    13   12    12   13   16   20   25   32
durations     175   70   70   70    70   70   175   70   70   70   70   70
passed: true
```

An agent cannot watch a GIF play. It can read that the spacing is symmetric about the
apex, that the ball slows as it rises and speeds as it falls, and that the extremes are
held two and a half times as long as the passing frames.

## Reorder one cel, not the layer stack

*Tools demonstrated: `set_cel_z_index`. Built by [`zorder.py`](../scripts/showcase/zorder.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<p align="center">
  <img src="assets/showcase/zorder_pair.png" width="500" alt="Two frames of the same sprite: the shield interrupts the blade, then the blade runs across the shield">
</p>
<p align="center">
  <sub>The same two layers in the same order, on two frames. Only the cel's z-index differs.</sub>
</p>

```python
set_cel_z_index("swing.aseprite", "sword", frame=2, z=0)   # blade behind the shield
set_cel_z_index("swing.aseprite", "sword", frame=3, z=2)   # blade in front, same layer
```

A blade that crosses a shield is behind it on the approach and in front of it on the
follow-through, and a layer stack cannot say that: a layer's position applies to every
frame at once. Moving the layer changes the other frames; duplicating the sword onto a
second layer means hiding one of the two per frame and keeping two drawings in step
forever.

`z` is an offset on the layer's own stack position, so `0` means "wherever this layer
sits" and a cel one layer down needs only `z=1` to draw in front of the one above it. The
result reports the frame's competing cels back to front, because a number alone does not
tell you the arm moved:

```
frame 2  z=0  renders: sword then shield   pixel (45,20) is #5c7a3a, the shield's oak
frame 3  z=2  renders: shield then sword   pixel (45,20) is #eef1f5, the blade's steel
```

That pixel is the whole claim, and [the generator asserts
it](../scripts/showcase/zorder.py): a z-index that round-tripped through the file while
changing nothing about the render would produce an identical-looking strip. The blade is
drawn long enough to show its tip on the far side, because "behind" only reads as
occlusion when you can see both ends of the thing being occluded. Note also that
`z` is refused outside -32768 to 32767, because the editor accepts a larger number in
memory and then stores it in a 16-bit field, so saving and reopening turned 32768 into
-32768.

## Turn a blend into pixel art

*Tools demonstrated: `quantize_palette`, `extract_palette`, `set_color_mode`. Built by [`quantize.py`](../scripts/showcase/quantize.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<p align="center">
  <img src="assets/showcase/quantize_stages.png" width="620" alt="A dusk scene three times: smoothly rendered, then reduced to thirteen colours, then to five">
</p>
<p align="center">
  <sub>117 colours, then 13, then 5. The banding is the palette doing its work, not a filter over the top.</sub>
</p>

```python
quantize_palette("dusk.aseprite", max_colors=14)            # derive a palette from the art
set_color_mode("dusk.aseprite", "indexed", palette_source="keep")   # then map the art onto it
```

`extract_palette` reports the colours an image already uses and `set_color_mode` maps art
onto a palette that exists; `quantize_palette` is the step in between, deriving a small
palette *from* the artwork.

It is two calls on purpose, and the first one touches no pixels. Quantizing derives the
palette and says so:

```
max_colors=14   palette holds 14, art has 117, 8 of them exactly
    warning: 109 of the 117 colours in the art are not in the derived palette and will be
             approximated by their nearest entry when the sprite is converted to indexed.
converted to indexed   3888 drawn pixels, verified=True, now 13 colours
```

`verified=True` is the conversion confirming it did not lose a single drawn pixel, which
is the one thing a mode change must never do quietly. `max_colors` is also a ceiling with
a cliff in it: a budget equal to the number of colours in the art is where the reduction
collapses, and four colours at `max_colors=4` come back as one averaged grey while
`max_colors=5` returns all four. The result says which happened rather than reporting a
clean reduction either way.

## Light a room, not a sprite

*Tools demonstrated: `shade_region_by_light`, `shift_along_ramp`, `cast_shadow`, `contact_shadow`, `glow`, `get_pixels`, `draw_pixels`, `set_all_frame_durations`. Built by [`dungeon.py`](../scripts/showcase/dungeon.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<p align="center">
  <img src="assets/showcase/dungeon.png" width="620" alt="A torch-lit dungeon: a sconce on a stone wall, a bound chest on the flagstones throwing a shadow away from the flame, and the far side of the room in shadow">
</p>
<p align="center">
  <sub>112 by 72 pixels, five ramps, four frames. Every pixel is a ramp entry: nothing here
  is alpha, a blur, or a blend.</sub>
</p>

Three things in that picture are worth more than the picture.

**Thirty-five blocks, one shading call.** `shade_region_by_light` builds a distance field
over everything matching one base colour, and a field over a mask with thirty-five
disconnected parts describes each part on its own. The mortar joints are what make the mask
thirty-five components instead of one slab, so the whole wall takes its form from a single
call:

```python
shade_region_by_light("dungeon.aseprite", STONE, base_color=STONE[8],
                      light_angle=155, bulge=0.75, tolerance=1.0, layer="wall")
```

An earlier version of this section claimed that and left out what it cost. The claim is only
worth anything if the blocks come out *different*, and with every block 17 pixels wide they
did not: a distance field over two components of the same size is the same field twice, so
same-sized blocks are shaded identically and differ only in how far the falloff pushed them.
Measured by normalising value away, so two blocks count as the same when their pixels rank
the same whatever their brightness, 8 of 24 sampled blocks came back **pixel for pixel
identical at 6 tones**, all in the dim zone where `shift_along_ramp` had clamped their darks
together. The far wall was one tile repeated.

Two changes fixed it, and the generator now asserts both. Block widths cycle through
`(17, 11, 23, 14, 20)` with a per-course phase, so the fields differ; and the ramps are
thirteen steps rather than nine, so a darkened block still has somewhere to go:

```
wall: 35 blocks, 31 distinct shading patterns, 28 of them unique, every block at 4 tones or more
```

**The falloff is zones down a ramp.** No tool here lights a scene from a point, and faking
one by blending would land every pixel between palette entries. `shift_along_ramp` moves a
rectangle one or two steps down the surface's own ramp instead, which is how a pixel artist
builds a falloff. The trick is hiding the seams, and that is why it is a rectangle per
course rather than one band across the room: the only cut that does not show is one along a
joint, and because the courses are staggered no single column is a joint on all of them.

```
falloff (one rectangle per course per zone)
  wall   45 blocks, 12 runs darkened, 6 blocks off-value
  floor  22 blocks,  8 runs darkened, 4 blocks off-value

floor row 56: step 8 at x=20, step 3 at x=95
```

That last line is [asserted by the generator](../scripts/showcase/dungeon.py), because a
falloff nobody measured is a falloff you have to take on trust. At one step a zone the
assertion still passed and the room still looked evenly lit, which is a measurement being
satisfied by something no reader can see. The reverse cost more: that same assertion went
on passing while the far wall was a repeating tile, because nothing was measuring *that*.
An assertion covers the failure it was written for and no other, which is why there are now
three of them on this one picture.

**The flicker is four frames with four durations.** `set_all_frame_durations` would give an
even pulse, and an even pulse reads as a machine rather than as fire. The flame also leans a
different way and stands a different height on each frame, and the generator asserts all
four silhouettes differ:

```
flame     rows  lean   ms  halo
  frame 1   14  +0.00   90  115 pixels in 3 rings
  frame 2   12  +0.18   70  103 pixels in 3 rings
  frame 3   15  -0.14  110  122 pixels in 3 rings
  frame 4   12  +0.10   80  116 pixels in 3 rings
```

**The torchlight is the wall, brightened.** This is the part that took the longest to get
right, and the answer turned out not to be a tool. Three drafts used `glow`, whose rings are
ramp steps rather than alpha, and all three read as a sticker. `glow` grows its rings
outward from the *subject's silhouette*, so a tall narrow flame gives a tall narrow egg with
a hard elliptical boundary, and it paints at full opacity, so inside it the mortar joints
and the block shading vanish into a smooth oval. Light brightens a surface. It does not
erase it.

So the pool is the masonry moved **up its own ramp**, by however many steps the distance
from the flame allows:

```python
lift = round(POOL_GAIN * (1.0 - reach / POOL_RADIUS) ** 2)
target = min(step + lift, len(STONE) - 1)
```

Every pixel on that wall is already an exact ramp entry, so finding its step is a table
lookup and lifting it is arithmetic on an integer. One `get_pixels` over the pool's bounding
box, one `draw_pixels` back:

```
light pool: lifted 1503 wall pixels up their own ramp, 0 off-ramp and left alone
```

The joints lift too, which is exactly why the masonry survives inside the light. `glow` is
still there, at `radius=3`, for the heat right at the flame, which is the job it is good at.

The sconce casts onto the wall it is bolted to, with `light_angle=90` and a high
`light_height` so the shadow falls straight down and short. It had none for three drafts,
which is the single commonest reason a lit object reads as pasted on.

**The floor recedes.** Its courses grow taller and its stones grow wider down the frame,
because flat equal courses read as a second wall lying down:

```
floor: course heights [5, 6, 7, 8], stone widths [17, 21, 26, 31], down the frame
```

Where it meets the wall there is a shorter, darker skirting course and then three rows of
flagstone stepped down their own ramp, rather than the four flat full-width rows an earlier
version put there. That did stop two surfaces of grey blocks reading as one wall, the way a
letterbox bar stops a bad crop.

The chest's shadow is `cast_shadow` with `ground_layer="floor"`, which clips it to the
flagstones so it cannot run off the floor and hang in the air, and it uses the floor's ramp
rather than the chest's, because a shadow is a darkening of what it lies on. The chest's own
contact shadow had to move: `contact_shadow` takes the occluder's colour, and run after the
brass pass that had already repainted the straps, only 3 pixels of the chest were still the
colour it was given. It runs before that pass now and reports 102 darkened wood pixels,
which the generator asserts is not zero.

## Animate a palette, not the pixels

*Tools demonstrated: `cycle_palette`, `ramp_between`. Built by [`lava.py`](../scripts/showcase/lava.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<img src="assets/showcase/lava.gif" width="384" alt="A lava cavern: a cataract falls
into a molten pool while the stone stays still" align="right">

Every other animation here moves something. This one moves nothing: there is **one drawn
frame**, and the lava flows because its *indices* rotate. `cycle_palette` generates the
timeline from that single frame, and the twenty-four frames of the loop contain no new
drawing at all.

The technique constrains the art rather than the other way round, and
[`lava.py`](../scripts/showcase/lava.py) records the three drafts it took to learn how. A
rotation can only translate a pattern that is **monotone in index space**, so the lava has
to be painted as a sawtooth of consecutive indices laid across the direction of travel; a
triangle would reflect instead of flowing. The run has to **close**, because a one-way dark
to white ramp puts a bright-to-black seam at every wrap, which reads as a moving staircase.
And it has to be **long and weighted**: with eight entries the bright one recurs every eight
pixels, which is a bright line every eight pixels however the brightnesses are arranged, so
the fall came out as a drill thread. This run is twenty-four entries of which twelve are
crust that barely differ, built by three `ramp_between` calls joined at shared ends, and
what travels is the crack.

**The direction is a sign, and not the one you would reason to.** `step=1` puts frame two's
row *y* where frame one's row *y - 1* was, so the pattern travels down and the cataract
falls. The first draft had it running uphill.

The cataract and the pool drift differently, and **both come out of the same call**: the
fall is banded by row and the pool across the flow, so one rotation moves one down and the
other sideways. Nothing in the generator says "move this down and that right".

The stone is the control, and the generator holds it to that: it reads the same rock window
on all twenty-four frames and requires it unchanged, which is what separates "the colours
rotated" from "the picture was redrawn". It also checks the flow by comparing two frames
through a *shifted* window, which is how the backwards `step` was caught. Aseprite's Lua API
exposes no per-frame palette (measured on 1.3.18.6 and written down in `cycle_palette`'s own
docstring), so the rotation is applied to the pixels' own indices and the result says which
mechanism ran: `method: "pixel_remap"`. On an indexed sprite the two are the same picture,
and the move never routes a colour through a nearest-entry match, so the palette comes back
byte for byte.

## Scaffold a one-shot, and let the timing do the hitting

*Tools demonstrated: `scaffold_cycle`, `validate_loop`. Built by [`attack.py`](../scripts/showcase/attack.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<img src="assets/showcase/attack_sheet.png" width="400" alt="Five frames of a sword
attack: anticipation, swing, impact, recoil, recover">

A one-shot is where a scaffolded animation goes wrong in three ways at once: the frame count
is a guess, the frames are numbered instead of named, and the whole thing is tagged as a loop
with uniform timing. `scaffold_cycle(kind="attack")` settles all three before a pixel is
drawn, and [`attack.py`](../scripts/showcase/attack.py) is the drawing laid over what it built.

**The timing is the part worth looking at, and it is not the timing you would guess.** The
curve puts the 24-millisecond frame on the **swing**, not on the impact:

| phase | duration | why |
| --- | --- | --- |
| anticipation | 240 ms | the wind-up, held long enough to read as intent |
| swing | **24 ms** | one frame you barely see, which is what makes it a snap |
| impact | 200 ms | **held**, because the hit has to land rather than flash past |
| recoil | 80 ms | |
| recover | 80 ms | |

That ordering is the craft: the fast frame is the blur *between* poses, and the pose that has
to be understood is the one that holds. Uniform timing at 80 ms would run the same five
drawings in the same order and read as a shove. The generator pins the snap to frame two for
exactly that reason, because "the shortest frame is the impact" is the plausible wrong answer
and a test that only checked for non-uniformity would accept it.

Each phase gets a tag named for the pose (`attack_anticipation` through `attack_recover`,
plus `attack` over the whole cycle), and **every one is written with `repeats=1`** rather than
left at 0, which means "play forever" in the file format. That field is what `validate_loop`
reads, so a one-shot tagged as a loop makes the checker report a duplicated seam frame on an
animation that has no seam. The per-phase tags matter as much as the whole-cycle one, since a
single-frame tag left looping says "hold this pose forever".

`validate_loop` also found an art bug here, which is the kind of thing this server is for: it
reported the drawn content's bottom row moving 4px across the phases, because the recover
blade was swinging clean through the floor. Fixing the arc did not end it either, since the
centreline then cleared the ground and the blade's own *thickness* still did not. The
generator checks that directly now, because a background was added and the contact
measurement stopped being able to say so.

## Make fast movement read as speed, in colours the sprite already had

*Tools demonstrated: `smear_frame`, `specular_highlight`. Built by [`smear.py`](../scripts/showcase/smear.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<img src="assets/showcase/smear_stages.png" width="300" alt="Three stages: no smear,
a stretch smear, an echo smear" align="right">

Two frames of something moving quickly are two frames of it being in two places, which the
eye reads as teleportation. A **smear** is the frame an animator draws to fix that, and
`smear_frame` takes the movement vector from the cels themselves, so there is nothing to
keep in sync with the drawing. Top to bottom: the movement as it arrives, the `stretch`
smear that elongates the subject back along its path, and the `echo` smear that draws it
several times.

**The trail is made of colours the sprite already had.** Each pixel of it is the nearest
ramp entry to the subject's own colour there, stepped toward the dark end and clamped, so
the smear never invents a colour and `palette_conformance` stays at 1.0.
[`smear.py`](../scripts/showcase/smear.py) asserts that directly: every colour in the trail is
on the ramp it was given, the trail lies between the two positions, and the subject's own
pixels are untouched because the trail goes behind it.

This piece is **indexed** on purpose, because `smear_frame` was the one ramp-taking tool
with no reading of what its ramp becomes on a palette: it resolves the ramp in Python into a
lookup table and never passes a ramp to Lua, so the harness that measures that had nothing
to see. The reading exists now, and building this piece immediately taught three things the
docstring does not say.

A stretch trail asks for **one shift level per ramp entry**, so it is as long as the ramp,
and it measures its room by where the *subject's lightest* colour sits. Two drafts went into
lengthening the ramp and shortening the movement before the message was read properly: what
fixed it was giving the sphere a **specular highlight**, so a pixel finally sat on the
ramp's top step. A highlight turned out to be load-bearing.

And on a *shaded* subject the reading then fires anyway, in both modes, because the darker
pixels run out of ramp before the trail ends and clamp at the dark entry. That is not
avoidable by drawing better: the only subject that cannot clamp is one painted in a single
colour. The reading used to blame the palette for it and suggest adding colours, while its
own numbers said the palette held every target exactly
([#226](https://github.com/MalloyTheDev/aseprite-mcp/issues/226)). It now tells the two
apart, a clamp being copies that wanted one colour and a short palette copies that wanted
several, and gives each its own remedy: for a stretch, `mode='echo'`. The generator asserts
on the sentence as well as on `trail_on_palette`'s counts, and the "crushed palette" case it
builds turned out to be clamps too: the two colours there that share a palette entry belong
to different parts of the subject, so no copy merges because of the palette.

## Scaffold a whole asset in one call

*Tools demonstrated: `create_rpg_item_sheet`, `make_8_direction_walk_template`, `validate_sprite_for_game_export`, `export_game_asset_bundle`, `shade_region_by_light`, `specular_highlight`. Built by [`items.py`](../scripts/showcase/items.py), [`walk.py`](../scripts/showcase/walk.py) and [`skeleton.py`](../scripts/showcase/skeleton.py) in `scripts/showcase`, and rebuilt and compared byte for byte by `scripts/verify_showcase.py`.*

<p align="center">
  <img src="assets/showcase/item_sheet.png" width="620" alt="Pixel-art equipment sheet: a longsword, a kite shield, a great helm, a bronze key and a spell scroll, each shaded on its own ramps">
</p>
<p align="center">
  <img src="assets/showcase/walk8_sheet.png" width="640" alt="Eight-direction sheet: one creature facing each compass point, one frame and animation tag per direction">
</p>
<p align="center">
  <sub><code>create_rpg_item_sheet</code> lays out a named slice per item and
  <code>make_8_direction_walk_template</code> generates the frames <strong>and one
  animation tag per direction</strong>; both are then drawn into with the drawing and
  shading tools. Each part carries its own ramp, so the sword's steel, brass, leather and
  gem are shaded independently, and the generator
  <a href="../scripts/showcase/items.py">asserts per cell</a> that no colour from one item
  reached another.</sub>
</p>

```text
validate_sprite_for_game_export -> passed  (width, height, color_mode, min_frames, required_tags)
export_game_asset_bundle        -> hero.png, hero.gif, hero_sheet.png (+JSON), hero_idle.gif, manifest.json

sword   17 colours, from 4 ramps and nothing else
shield  19 colours, from 3 ramps and nothing else
helm    12 colours, from 2 ramps and nothing else
key      9 colours, from 1 ramp and nothing else
scroll  14 colours, from 3 ramps and nothing else

sword: blade is rows 0 to 26, 68% of its height
centres: sword=19.5  shield=19.0  helm=19.0  key=19.5  scroll=18.5   spread 1.0
```

Those checks earn their keep, and each of them was added after the thing it checks had
already gone wrong.

The colour census: `base_color` scopes a shading pass by colour *distance*, and at the
default tolerance of 24 every step of a gold ramp is within reach of a step of a brass one,
so a pass meant for one item also matched art in a different cell and reshaded it. Nothing
looked wrong, and three rounds went into redrawing the wrong thing before the colours were
counted. That was [#183](https://github.com/MalloyTheDev/aseprite-mcp/issues/183), and it
is fixed: both tools report `region_components` and `region_bounds` now, so a pass scoped to
a 27px coin that comes back with a box spanning 200 pixels of canvas says so in its own
result. The census here stays, because a script asserting what it needs is cheaper to read
than one trusting that someone else asserted it.

The blade's share: a draft of this sword was 54% blade at a 1 to 2.3 aspect, which is a
spearhead, and at inventory size it read as a crystal shard on a stick. 54% is not something
anybody notices as a number, which is the whole reason for printing it.

The centre line: five items at five different heights read as five sprites from five games.

A fourth check, not shown here, asserts each glint's pixels are inside the part named for
it. Two of the four used to be wrong: scoped to a whole 40px cell, `specular_highlight`
built its normals from the entire compound object, and the sword's glint landed on its
leather grip while the blade had none. It is worth knowing that check has a hole in it
too, because the key passed it while still being wrong: it proves a glint is on the right
part, not on the right *side* of it.

<details>
<summary>More examples</summary>

<p align="center">
  <img src="assets/showcase/walk8.gif" width="128" alt="Animated sprite cycling through eight facing directions">
  &nbsp;
  <img src="../assets/skeleton.png" width="128" alt="Pixel-art skeleton">
</p>
<p align="center">
  <sub>The eight-direction template playing through, and a skeleton. Both are shown at
  four times their native 32x32, because a pixel grid resampled by a fraction is a blurred
  one: every width here is a whole multiple of the sprite's own size.</sub>
</p>

</details>
