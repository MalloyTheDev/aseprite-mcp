# Showcase generators

Every image in [`docs/TECHNIQUES.md`](../../docs/TECHNIQUES.md) (the worked examples of
individual tools) is produced by one of these scripts, through the server's own tools, and
so are the studio and MCP pieces in the README's two galleries (by the replay, from recorded
calls). They are here so the art can be regenerated rather than inherited: when a
drawing or shading tool changes, the pictures that advertise it should change with it, and
a script is the only way to know they still match.

There used to be two exceptions, `assets/slime.gif` and `assets/ramp.png`, which predated
the generators and had none. They are gone. An asset nobody can regenerate cannot be held
to the tools it exists to advertise: both were measured during a gallery review and both
turned out to be wrong in ways a generator would have caught, the slime gaining 17 percent
of its own mass between its squash and its stretch and repeating two of its four frames
verbatim. The rule now has no exceptions, which is the point of writing it down.

Each script writes into the MCP workspace, so point that at a scratch directory and copy
the results out. The scripts write the names on the left; the repository commits them
under the names on the right:

```bash
export ASEPRITE_MCP_WORKSPACE=/tmp/showcase
uv run --no-sync python scripts/showcase/orb.py        # shading_stages.png -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/bounce.py     # throw.gif          -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/items.py      # items.png          -> docs/assets/showcase/item_sheet.png
uv run --no-sync python scripts/showcase/walk.py       # walk8_sheet.png, walk8.gif -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/skeleton.py   # skeleton.png       -> assets/skeleton.png
uv run --no-sync python scripts/showcase/zorder.py     # zorder_pair.png      -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/quantize.py   # quantize_stages.png -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/dungeon.py    # dungeon.png               -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/lava.py       # lava.gif                  -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/attack.py     # attack_sheet.png          -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/smear.py      # smear_stages.png          -> docs/assets/showcase/
uv run --no-sync python scripts/showcase/golem.py      # golem.png             -> docs/assets/showcase/
```

`zorder.py`, `dungeon.py`, `attack.py` and `smear.py` also write a GIF (`zorder.gif`,
`dungeon.gif`, `attack.gif`, `smear.gif`) into the workspace. Nothing showed those four, so
they are no longer committed or compared; the scripts still make them, and the assertions
that read the frames still run.

**Before you run them.** `uv run --no-sync` installs nothing, so build the environment once
first with `uv sync --locked` from the repository root. The scripts need a real Aseprite
(set `ASEPRITE_PATH` if it is not found). The `export` line above is for bash and zsh. In
Windows PowerShell, set the workspace like this and run the same `uv run --no-sync python
scripts/showcase/<name>.py` lines:

```powershell
$env:ASEPRITE_MCP_WORKSPACE = "$env:TEMP\showcase"
```

`golem_figure.py` is not a generator. It holds the golem's figure, hand-placed one
character per pixel, and `golem.py` imports it; run `golem.py` to produce the image.

To check that every committed image still reproduces, run
[`scripts/verify_showcase.py`](../verify_showcase.py). It runs the generators into an empty
workspace and compares each published file with the committed one, instead of making you
hash them by hand.

```bash
uv run --locked python scripts/verify_showcase.py
uv run --locked python scripts/verify_showcase.py --only items walk
```

It takes about 4 minutes and runs all 13 generators, the nine studio pieces (see
[Studio pieces](#studio-pieces)) as one more group named `studio`, and the nine MCP pieces
(see [MCP pieces](#mcp-pieces)) as another named `mcp`, into a temporary workspace that is
deleted afterwards (`--workspace DIR` keeps the output in an empty directory you name,
`--only` limits the run to the generators you list). It compares the SHA-256 of each of the
32 regenerated images with two copies: the file in the working tree and the blob at `HEAD`.
Both must match the run, so a regenerated image fails until it is committed, and an image
edited in the working tree fails too. A new image, with no blob at `HEAD` yet, is compared
with the working tree only, so it gives the same answer before and after it is committed.
Where git cannot say what `HEAD` holds, each image is marked "working tree only" and a note
says so at the end. After regenerating an image on purpose, commit it and run the verifier
again: until then it fails by design. It exits 0 when all are identical, 1 on any
difference, missing output or generator failure, and 2 when no editor is found or the
workspace is not empty. A match ends with:

```text
verify-showcase: 33 identical, 0 different, 0 missing of 33 published files; 0 generator(s) failed. Aseprite: Aseprite 1.3.18.6-x64
verify-showcase: PASS
```

Note that two of them are renamed on the way in, and that `skeleton.py` lands in
`assets/` at the repository root rather than in `docs/assets/showcase/`. `tiles.py`
publishes nothing: its scene was four tiles with no transition pieces, which makes the
tilemap tools look incapable of the one thing they are for, so it is kept as runnable
example code until a proper autotile scene replaces it. `orb.py`
also leaves its three stage PNGs behind (`orb_1_flat.png`, `orb_2_lit.png`,
`orb_3_full.png`); the committed `docs/assets/showcase/orb.png` is `orb_3_full.png`, and
nothing currently links to it.

**They reproduce the committed images byte for byte**, and the one time that stopped being
true it earned its keep. Running all of them into an empty workspace against Aseprite
1.3.18.6 and comparing SHA-256: seven of the eight original files matched, and
`item_sheet.png` did not.

Three source pixels had changed, two in the heart and one in the potion, from a cool grey
to their own item's ramp colour. The cause was the fix for #177: `remove_stray_pixels`
used to let a stray take a colour from a neighbour that was itself a stray, so a pair with
no settled neighbour traded colours instead of being cleaned. `items.py` calls that tool,
so three of its pixels moved. The image was recommitted and the reason recorded here,
which is exactly the procedure below.

(That heart, coin, potion and sword have since been replaced. `items.py` now draws a
longsword, a kite shield, a great helm, a bronze key and a spell scroll, for the reason
given under *What these scripts assert* below.)

If a run stops matching, a tool's output has changed. Find out which tool and why before
recommitting, because the alternative is a showcase that quietly drifts away from what the
tools actually do.

A deliberate redraw is the other reason an image changes, and it is worth distinguishing
from that one because the procedure is different: nothing is wrong, so there is nothing to
find out. `assets/skeleton.png` was redrawn after a review at native scale. The old figure
was symmetrical, both arms were the same two-pixel rectangle at the same angle, the legs ran
off the bottom of the canvas with no feet, and there was no pelvis for them to attach to: it
read as programmer art. It has joints, one raised arm, a ribcage with air in it, a pelvis
and feet now.

One thing that redraw taught, which the next person to touch a thirty-two pixel skull will
want: the features have to stay *separate* dark masses with lit bone between them. The first
attempt put a jaw line one row under the eye sockets and a nose between them, and all three
merged into a single shape that read as one enormous eye. Sockets high, a clear lit row
under them, the jaw line below that, and no nose at all.

They need a real Aseprite, like the `--run-aseprite` tests do. `orb.py`, `zorder.py` and
`quantize.py` compose their panels into one strip with Pillow; the rest export directly.
`dungeon.py` is the slowest by a distance, because its light falloff is one
`shift_along_ramp` call per run of masonry and each call is its own Aseprite launch.

## Studio pieces

The pictures at the top of the README were drawn by Claude through Aseprite Studio, not by
a generator in this directory. They are still rebuilt by script, with no model and no API
key: [`studio/data/`](studio/data) holds the write calls of each recorded conversation, in
order, with the prompt the person typed (no model text and no results, which hold the
recording machine's paths), and [`studio/replay.py`](studio/replay.py) runs them through the
same `toolbox.call` the studio uses, in a workspace of its own, and writes the image.

```bash
export ASEPRITE_MCP_WORKSPACE=/tmp/studio-showcase
uv run --no-sync python scripts/showcase/studio/replay.py --all --out docs/assets/showcase
uv run --no-sync python scripts/showcase/studio/replay.py chest knight
```

The images are `studio_<piece>.png` for one frame and `studio_<piece>.gif` for an animation,
scaled by a whole number, nearest neighbour, to about 192 pixels high (the dungeon is wider
and shown 224 high). The recorded calls include the ones the server refused (a map with a
ragged row, an operation with a missing argument): they wrote nothing, and are marked in
the data files and skipped by the replay.

Read-only calls are dropped, and so are the two writes in the campfire run that made a
helper sprite sheet. To check that this changes nothing, give `--compare` the folder of the
recorded `.aseprite` files: every piece is then compared with its recording, frame by
frame (size, colour mode, palette size, tags, layer names, frame durations and the pixels
of each frame), and the run exits 1 if any differ. All nine are identical. The data files mark each call the recording shows as refused, and
the replay skips those as a rule: the piece is what the run made, not what today's tools
would make of a call that was refused then (`potion_sonnet`'s flat `replace_color` calls,
which the tool now accepts, are the case that showed it).

`studio/extract.py` rebuilds the data files from a studio workspace's saved conversations,
and `studio/costs.py` computes the tables in [`docs/STUDIO_COSTS.md`](../../docs/STUDIO_COSTS.md)
from the same files and can check that page against them.

`scripts/verify_showcase.py` rebuilds the nine pieces through `studio/replay.py` (the group
`studio`: `studio_chest.png`, `studio_potion.png`, `studio_potion_sonnet.png`,
`studio_potion_fable.png`, `studio_campfire.gif`, `studio_knight.gif`, `studio_dungeon.png`,
`studio_mage_opus.gif` and `studio_mage_fable.gif`) and compares each byte for byte with the
committed image, like every other generator, and under the same rule: it needs a real
Aseprite. The recorded `.aseprite` files that `--compare` uses are not in the repository, so
that frame by frame check is run by hand; the byte comparison of the images is what the
verifier repeats.

One image cannot be rebuilt: `docs/assets/showcase/studio.png` is a real screenshot of the
studio, with the workspace path in its status bar painted over. It is declared in
`HAND_MADE` in `scripts/verify_showcase.py`, with that reason, and is not rebuilt: it is
pinned by its SHA-256, and the working-tree copy and the blob at `HEAD` must both carry that
hash. A full run counts it as the 33rd file; `--only` leaves it out. Retaking the screenshot
therefore needs the pin changed with it. `tests/test_verify_showcase.py`
pins that list to exactly this file, so no other image can be added to it without changing
the test. Every other file in `docs/assets/showcase`, and every script in `scripts/showcase`,
tracked or not yet added to git (ignored files excepted), must be accounted for in the
verifier's table, or the test fails.

## MCP pieces

The same nine prompts as the studio pieces were drawn again through the plain MCP server, by
an agent in an MCP client calling the tools one at a time, on a subscription rather than an
API key. They are in the README under "The same prompts through the MCP server", and they
are rebuilt by script like the studio ones, with no model and no key.

A small MCP client, [`mcp/mcpdraw.py`](mcp/mcpdraw.py), made each call over stdio (it starts
`python -m aseprite_mcp`, so the tools are the ones a client sees) and recorded it: the tool,
its arguments, and whether the server refused it. `extract` turns the record into a data
file in [`mcp/data/`](mcp/data), the same shape as the studio's: the prompt and the write
calls in order, the refused ones marked. Read-only calls, exports, and calls that name
another file are dropped, and `extract` refuses to write a file that holds an absolute path
or the user's name. The client refuses to start without a scratch workspace named with
`--workspace` (or `MCPDRAW_WS`), and refuses one that is, lies inside or contains either
default workspace of the server (the checkout's and the per-user one), the caller's own
`ASEPRITE_MCP_WORKSPACE`, a drive root or the home folder (or any ancestor of them). It
always runs the server with relative paths only, and refuses Windows device names (`con`,
`nul`, `com1` and the like) as piece names. The same [`studio/replay.py`](studio/replay.py) rebuilds a piece, with
`--data` for the folder and `--prefix` for the image name; with neither it replays the
studio set as before. It ignores `ASEPRITE_MCP_ALLOW_ABSOLUTE`: it removes the variable from
its environment, so a replay cannot write outside its own workspace.

```bash
export ASEPRITE_MCP_WORKSPACE=/tmp/mcp-showcase
uv run --no-sync python scripts/showcase/studio/replay.py --all \
    --data scripts/showcase/mcp/data --prefix mcp_ --out docs/assets/showcase

# drawing a new piece: name a scratch workspace; there is no default (see below for what
# is refused)
uv run --no-sync python scripts/showcase/mcp/mcpdraw.py --workspace /tmp/draw list
uv run --no-sync python scripts/showcase/mcp/mcpdraw.py --workspace /tmp/draw prompt chest "Draw a 48x48 treasure chest ..."
uv run --no-sync python scripts/showcase/mcp/mcpdraw.py --workspace /tmp/draw call chest create_sprite --args-file args.json
uv run --no-sync python scripts/showcase/mcp/mcpdraw.py --workspace /tmp/draw extract chest --out scripts/showcase/mcp/data/chest.json
```

The images are `mcp_<piece>.png` or `.gif` at the same scales as the studio ones:
`mcp_chest.png`, `mcp_potion.png`, `mcp_potion_sonnet.png`, `mcp_potion_fable.png`,
`mcp_campfire.gif`, `mcp_knight.gif`, `mcp_dungeon.png`, `mcp_mage_opus.gif` and
`mcp_mage_fable.gif`, in `docs/assets/showcase`. Replayed
into a fresh folder and compared frame by frame with the recorded `.aseprite` files (size,
colour mode, palette size, tags, layers, durations and every pixel), all nine are identical,
and a second replay writes the same bytes. The recordings are not in the repository, so that
comparison is run by hand; what the verifier repeats is the byte comparison of the images
(group `mcp`). The chest and the Opus potion each have one refused call in the data file,
marked and skipped on replay as in the studio set.

[`mcp/stats.json`](mcp/stats.json) holds the numbers the README shows. The records of every
call each agent made (the tool, its arguments, whether the server refused it) are committed
in [`mcp/records/`](mcp/records), and [`mcp/stats.py`](mcp/stats.py) counts from them, per
piece: `calls` (every call recorded, reads and previews included), `refused`,
`drawing_calls` (the write calls the replay runs) and the tools the server accepted, with
how many calls to each. `stats.py --write` regenerates `stats.json`, and `--tool-table`
prints the table of tools per piece that the README carries, verbatim.

`stats.py --check` recounts calls, refused, drawing calls and tools from the committed
records and compares them with `stats.json`, the data files and the numbers typed in the
README and `docs/STUDIO_COSTS.md`; a test runs the same check. The minutes and the model
names are not counted: they are the artists' own notes, self-reported, and nothing checks
them (`approximate` marks the minutes that said "about"). The helper scripts the models ran
to compute pixel maps are not in the repository: only the calls they produced are.

## What these scripts assert

`zorder.py`, `quantize.py`, `items.py` and `dungeon.py` are shaped differently from the
rest: each one **asserts the thing its picture claims**, rather than leaving a reader to
take the image on trust. Every one of those assertions exists because the thing it checks
went wrong first.

- `zorder.py` reads the composited pixel where the blade crosses the shield and fails if
  the two middle frames do not disagree about which ramp owns it. A z-index that
  round-trips through the file while changing nothing about the render would produce an
  identical-looking strip.
- `quantize.py` prints the colour count at each stage, so the banding in the picture is
  backed by 117 colours becoming 13 and then 5. Its first draft produced three identical
  panels, because `quantize_palette` derives a palette and does not touch a pixel.
- `items.py` counts the colours in each cell and fails if any of them came from another
  item's material. `base_color` scopes a shading pass by colour *distance*, and at the
  default tolerance of 24 every step of a gold ramp is within reach of a step of a brass
  one, so the pass meant for one cell reshaded art in another. Nothing looked wrong. Three
  rounds went into redrawing the wrong thing before the colours were counted, which is
  now [issue #183](https://github.com/MalloyTheDev/aseprite-mcp/issues/183).
- `items.py` also asserts **where each glint landed**, because the colour census did not.
  It proved no colour crossed a cell and said nothing about whether the glint inside that
  cell was on the right object, and two of the four were not: the sword's was on its
  leather grip and the key's was on the shadow side of its bow. Each glint is now scoped to
  a rectangle holding one part, and the script checks its pixels are inside that part's own
  point set ([#187](https://github.com/MalloyTheDev/aseprite-mcp/issues/187)).
- `dungeon.py` asserts the chest's lid seam is at least 18 of its 27 pixels, and that
  `contact_shadow` darkened something. The seam was 10 pixels in four dashes, because the
  straps and the lock were drawn over it, and the contact shadow was a no-op because the
  occluder colour it was given no longer existed by the time it ran
  ([#194](https://github.com/MalloyTheDev/aseprite-mcp/issues/194)).
- `dungeon.py` probes two points on the same flagstone course and fails if the far one is
  not darker, and it checks that all four flame frames have different silhouettes. At one
  ramp step a zone the first of those still passed while the room still looked evenly lit,
  which is a measurement satisfied by something no reader can see.
- `dungeon.py` also measures the **variety** of its masonry, which is the clearest example
  in this directory of an assertion covering only the failure it was written for. The
  falloff probe above went on passing while the far wall was a single tile repeated, because
  nothing was looking at whether the blocks differed. It normalises value away, so two
  blocks count as the same when their pixels rank the same whatever their brightness, and
  fails if fewer than three quarters of them are unique or if any block is down to under
  four tones. Both halves of that were failing
  ([#193](https://github.com/MalloyTheDev/aseprite-mcp/issues/193)): uniform 17px blocks
  meant identical distance fields, and three steps of falloff down a nine-step ramp clamped
  the darks together. Widths cycle now, and the ramps are thirteen steps.

- `dungeon.py` asserts its floor's courses grow taller down the frame, which is the one
  thing that stops a floor reading as a second wall lying down
  ([#196](https://github.com/MalloyTheDev/aseprite-mcp/issues/196)).
- `items.py` asserts the sword is at least 65% blade and that the five items' centre lines
  agree within two rows. A draft was 54% blade at a 1 to 2.3 aspect, which is a spearhead,
  and 54% is not something anybody notices as a number
  ([#190](https://github.com/MalloyTheDev/aseprite-mcp/issues/190),
  [#192](https://github.com/MalloyTheDev/aseprite-mcp/issues/192)).

## What these scripts are drawn like

Every one of them went through a draft that demonstrated a mechanic and looked like a test
fixture: two featureless ellipses crossing, three plain discs, a heart that came out lumpy
because it was derived from a curve rather than written out row by row. They are drawn
properly now, because a showcase that does not look like the work the tool is for is not
showing the tool off.

The standard the rest follow is `items.py`: silhouettes typed out one row at a time, form
from `shade_region_by_light` per part, thin parts lit by hand because the shading tool
refuses to invent a form it cannot see, and one dark outline over everything. Where a shape
genuinely is derived, the script says why. `dungeon.py` computes its flame from a profile
and a lean, on the grounds that a heart has a notch a formula gets wrong and a flame has no
feature at all a reader could catch being a pixel off.

Three parts of this art are now **deliberately not** shaded by `shade_region_by_light`, and
each of them says so where it is drawn. The tool describes a rounded form, and these are not
rounded forms:

- the sword's blade is a prism, shaded as seven columns: a bright lit edge, a lit bevel, a
  dark groove, a shadowed bevel and a rim light on the far edge. Given to the tool it came
  out as a soft left-to-right gradient with no edge anywhere in it.
- the scroll's sheet is flat paper, shaded as four column bands. Given to the tool, the
  pinched silhouette split the distance field into two lobes and the sheet came out with a
  blotch across its lower right that read as a water stain.
- the scroll's roll is a cylinder, banded by row with its brightest band a third of the way
  down, which is where light hits a cylinder and never at its top edge.

`edge_lit` is the fourth of these and the most reusable: for a part that wraps, like a rim
or a ring, the vector from the part's centre out to a pixel is near enough that pixel's
surface normal, and dotting it against the key direction gives a ramp step. That is what a
rim wants, and it is what `hand_lit` cannot give it.

## Issues these scripts turned up

Drawing with the tools is the best test the tools get, and reviewing the drawing at 12x is
the best test the drawing gets. Sixteen issues came out of this round, ten of them from
zooming in on art that looked finished at thumbnail size.

Against the tools, six, all fixed, and four of them give these scripts something they can
now check rather than guess at:

| | | |
| --- | --- | --- |
| [#181](https://github.com/MalloyTheDev/aseprite-mcp/issues/181) | a fully masked write reported no counts | `pixels_outside_selection` on a write that drew nothing |
| [#182](https://github.com/MalloyTheDev/aseprite-mcp/issues/182) | the `.msk` sidecar outlived its sprite | the defensive `deselect` after `create_sprite` in these scripts is no longer load-bearing |
| [#183](https://github.com/MalloyTheDev/aseprite-mcp/issues/183) | `base_color` tolerance merged two materials | `region_components` and `region_bounds`, which is what the cell-colour census was standing in for |
| [#184](https://github.com/MalloyTheDev/aseprite-mcp/issues/184) | `generate_ramp` clipped silently | `distinct`, and a warning naming the nearest `light_range` that works, which is what the `ramp()` helper in these scripts asserts by hand |
| [#185](https://github.com/MalloyTheDev/aseprite-mcp/issues/185) | `glow` needed one layer per frame | `dungeon.py` has one `halo` layer with four cels, where it used to have `glow 1` through `glow 4` |
| [#186](https://github.com/MalloyTheDev/aseprite-mcp/issues/186) | `dither_band` counted from 1 beside a list counting from 0 | `from_color` and `to_color` in the result |

Two of those replace a check written here with one the tool does itself, which is the right
direction: a measurement a generator had to invent is a measurement the tool owed its
callers. The hand-written ones stay for now, because a script asserting what it needs is
cheaper to read than a script trusting that someone else asserted it.

Against the art in this directory, all ten are now fixed:
[#187](https://github.com/MalloyTheDev/aseprite-mcp/issues/187) glints on the wrong part,
[#188](https://github.com/MalloyTheDev/aseprite-mcp/issues/188) rims lit flat,
[#189](https://github.com/MalloyTheDev/aseprite-mcp/issues/189) one parameter set over five
surfaces, [#190](https://github.com/MalloyTheDev/aseprite-mcp/issues/190) the sword half
hilt, [#191](https://github.com/MalloyTheDev/aseprite-mcp/issues/191) the scroll a
rectangle, [#192](https://github.com/MalloyTheDev/aseprite-mcp/issues/192) no shared weight
or palette, [#193](https://github.com/MalloyTheDev/aseprite-mcp/issues/193) the far wall a
repeating tile, [#194](https://github.com/MalloyTheDev/aseprite-mcp/issues/194) the chest a
solid box, [#195](https://github.com/MalloyTheDev/aseprite-mcp/issues/195) the torchlight a
sticker, [#196](https://github.com/MalloyTheDev/aseprite-mcp/issues/196) the horizon a
letterbox bar.

Nine of the ten were invisible at the size the README shows these images at and obvious at
12x. That is the review worth repeating: **render a crop at native scale on a checkerboard
and look at it**, rather than judging a 40px sprite from a thumbnail of a 40px sprite.

