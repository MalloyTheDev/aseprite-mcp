# Aseprite MCP

[![CI](https://github.com/MalloyTheDev/aseprite-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/MalloyTheDev/aseprite-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/Model_Context_Protocol-server-purple.svg)](https://modelcontextprotocol.io)

**Want to help?** Pick a [good first issue](https://github.com/MalloyTheDev/aseprite-mcp/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) or see [how to contribute](#contributing).

<p align="center">
  <img src="docs/assets/showcase/studio.png" width="720" alt="Aseprite Studio: a sprite on the stage, the file list on the left, and the conversation with Claude and its tool calls on the right">
</p>

<p align="center"><strong>Aseprite Studio (beta)</strong>: draw pixel art with Claude, and by hand on the same sprite.</p>

<table align="center">
  <tr>
    <td align="center"><img src="docs/assets/showcase/studio_chest.png" height="160" alt="A closed treasure chest with iron bands and a brass lock"><br><sub>Opus 5.5, $1.09</sub></td>
    <td align="center"><img src="docs/assets/showcase/studio_campfire.gif" height="160" alt="A campfire with a flickering flame, six frames"><br><sub>Opus 5.5, $1.50</sub></td>
    <td align="center"><img src="docs/assets/showcase/studio_knight.gif" height="160" alt="A knight in plate armour, four frames"><br><sub>Opus 5.5, $1.36</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/showcase/studio_dungeon.png" height="160" alt="A dungeon wall and floor tileset"><br><sub>Opus 5.5, $2.33</sub></td>
    <td align="center"><img src="docs/assets/showcase/studio_mage_opus.gif" height="160" alt="A hooded fire mage with a flaming staff, ten frames, drawn by Opus 5.5"><br><sub>Opus 5.5, $3.35</sub></td>
    <td align="center"><img src="docs/assets/showcase/studio_mage_fable.gif" height="160" alt="The same fire mage prompt drawn by Fable 5.2, ten frames"><br><sub>Fable 5.2, $5.57</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/showcase/studio_potion_sonnet.png" height="160" alt="A health potion drawn by Sonnet 5.5"><br><sub>Sonnet 5.5, $0.25</sub></td>
    <td align="center"><img src="docs/assets/showcase/studio_potion.png" height="160" alt="The same health potion prompt drawn by Opus 5.5"><br><sub>Opus 5.5, $0.27</sub></td>
    <td align="center"><img src="docs/assets/showcase/studio_potion_fable.png" height="160" alt="The same health potion prompt drawn by Fable 5.2"><br><sub>Fable 5.2, $0.83</sub></td>
  </tr>
</table>

<p align="center">
  <sub>Every piece above was drawn by Claude through the studio, one run each at medium effort (the studio's default is now low; see
  [what it costs](docs/STUDIO_COSTS.md)).
  The label is the model and what that run cost. The three potions are the same prompt, and so
  are the two mages.</sub>
</p>

Aseprite Studio is a desktop app that talks to Claude through **your own Anthropic API key**,
which Anthropic bills per use. It is separate from the Claude Desktop route below, which
still works through the MCP server with no API key. A piece like these cost between 25 cents
and about 5.60 dollars; every run, with its tokens and the prices, is in
[`docs/STUDIO_COSTS.md`](docs/STUDIO_COSTS.md). It is a beta. Issue
[#313](https://github.com/MalloyTheDev/aseprite-mcp/issues/313) lists what has not been
checked outside the tests, and help is wanted there and on the other
[open issues](https://github.com/MalloyTheDev/aseprite-mcp/issues). The pieces are rebuilt
from the recorded tool calls by [scripts](scripts/showcase/README.md#studio-pieces) that need
no API key; the screenshot is a real one of the studio, with the workspace path painted out.

## The same prompts through the MCP server

The nine prompts above were also drawn through the plain MCP server, by the model named
under each picture, in an MCP client on a subscription. There is no per-piece API price to
show: the subscription covers it. Each label gives the model, the tool calls it made (every
call, reads and previews included, counted from the recording) and the minutes it noted on
its own clock. The minutes are self-reported, not measured, and "about" marks a note that
said so. One run each, in different sessions from the studio set, so the two sets are not a
controlled comparison.

<table align="center">
  <tr>
    <td align="center"><img src="docs/assets/showcase/mcp_chest.png" height="160" alt="A closed treasure chest with iron bands and a brass lock, drawn through the MCP server"><br><sub>Opus 5.5, 31 calls, 5.7 min</sub></td>
    <td align="center"><img src="docs/assets/showcase/mcp_campfire.gif" height="160" alt="A campfire with a flickering flame, six frames, drawn through the MCP server"><br><sub>Opus 5.5, 29 calls, 2.8 min</sub></td>
    <td align="center"><img src="docs/assets/showcase/mcp_knight.gif" height="160" alt="A knight in plate armour, four frames, drawn through the MCP server"><br><sub>Opus 5.5, 44 calls, 4.2 min</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/showcase/mcp_dungeon.png" height="160" alt="A dungeon wall and floor tileset, drawn through the MCP server"><br><sub>Opus 5.5, 31 calls, 2.9 min</sub></td>
    <td align="center"><img src="docs/assets/showcase/mcp_mage_opus.gif" height="160" alt="A hooded fire mage with a flaming staff, ten frames, drawn by Opus 5.5 through the MCP server"><br><sub>Opus 5.5, 108 calls, 9.1 min</sub></td>
    <td align="center"><img src="docs/assets/showcase/mcp_mage_fable.gif" height="160" alt="The same fire mage prompt drawn by Fable 5.2 through the MCP server, ten frames"><br><sub>Fable 5.2, 75 calls, about 6 min</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/showcase/mcp_potion_sonnet.png" height="160" alt="A health potion drawn by Sonnet 5.5 through the MCP server"><br><sub>Sonnet 5.5, 14 calls, about 2 min</sub></td>
    <td align="center"><img src="docs/assets/showcase/mcp_potion.png" height="160" alt="The same health potion prompt drawn by Opus 5.5 through the MCP server"><br><sub>Opus 5.5, 22 calls, 2.5 min</sub></td>
    <td align="center"><img src="docs/assets/showcase/mcp_potion_fable.png" height="160" alt="The same health potion prompt drawn by Fable 5.2 through the MCP server"><br><sub>Fable 5.2, 9 calls, about 2 min</sub></td>
  </tr>
</table>

How the pixels were made: every pixel reached the sprite through the server's tools, and
every one of those calls is in the recording. An agent in an MCP client can also run code,
and all three models wrote small helper scripts to compute some or all of the pixel maps they
then sent; the studio's agent has no code execution and only calls the tools. The helper
scripts are not in the repository, only the calls they produced. Which tools each piece used is
below, counted from the recorded calls in
[`scripts/showcase/mcp/records/`](scripts/showcase/mcp/records) and generated by
`scripts/showcase/mcp/stats.py --tool-table`, which a test checks against this page. A
tool is listed only when the server accepted the call: a refused call is counted under
Refused and is not in the list, so the potion's `specular_highlight` call, which the server
refused, does not appear.

| Piece | Model | Calls | Refused | Tools the server accepted (calls) |
|---|---|---:|---:|---|
| chest | Opus 5.5 | 31 | 4 | `render_preview` 8, `draw_pixel_map` 6, `generate_ramp` 3, `shade_region_by_light` 3, `get_pixels` 2, `clear_layer` 1, `create_sprite` 1, `export_png` 1, `outline_smart` 1, `specular_highlight` 1 |
| potion | Opus 5.5 | 22 | 1 | `generate_ramp` 6, `draw_pixel_map` 4, `render_preview` 4, `shade_region_by_light` 3, `create_sprite` 1, `export_png` 1, `get_pixels` 1, `outline_smart` 1 |
| campfire | Opus 5.5 | 29 | 0 | `draw_pixel_map` 8, `add_frame` 5, `generate_ramp` 4, `render_preview` 3, `add_layer` 1, `clear_layer` 1, `create_sprite` 1, `export_gif` 1, `link_cels` 1, `outline_smart` 1, `rename_layer` 1, `set_all_frame_durations` 1, `validate_loop` 1 |
| knight | Opus 5.5 | 44 | 0 | `draw_pixel_map` 9, `render_preview` 6, `generate_ramp` 4, `offset_cels` 4, `add_frame` 3, `outline_smart` 3, `shade_region_by_light` 3, `add_layer` 2, `select_region` 2, `validate_loop` 2, `create_sprite` 1, `deselect` 1, `export_gif` 1, `link_cels` 1, `rename_layer` 1, `set_all_frame_durations` 1 |
| dungeon | Opus 5.5 | 31 | 0 | `paint_tile_pixels` 14, `add_tile` 7, `generate_ramp` 3, `render_preview` 2, `create_sprite` 1, `create_tilemap_layer` 1, `export_png` 1, `remove_layer` 1, `set_tiles` 1 |
| mage_opus | Opus 5.5 | 108 | 0 | `draw_pixel_map` 37, `outline_smart` 22, `set_frame_duration` 10, `shade_region_by_light` 10, `add_frame` 9, `render_preview` 6, `generate_ramp` 4, `add_layer` 2, `add_tag` 2, `validate_loop` 2, `create_sprite` 1, `export_gif` 1, `get_sprite_info` 1, `rename_layer` 1 |
| potion_fable | Fable 5.2 | 9 | 0 | `draw_pixel_map` 3, `render_preview` 3, `assess_sprite` 1, `create_sprite` 1, `export_png` 1 |
| mage_fable | Fable 5.2 | 75 | 0 | `draw_pixel_map` 38, `set_frame_duration` 10, `add_frame` 9, `render_preview` 5, `add_layer` 2, `add_tag` 2, `validate_loop` 2, `assess_sprite` 1, `create_sprite` 1, `export_gif` 1, `extract_palette` 1, `get_sprite_info` 1, `rename_layer` 1, `set_palette` 1 |
| potion_sonnet | Sonnet 5.5 | 14 | 0 | `draw_pixel_map` 7, `render_preview` 4, `assess_sprite` 1, `create_sprite` 1, `export_png` 1 |

None of this says one route is better. What differs is what you pay and where: the studio
bills your own API key per use (see [`docs/STUDIO_COSTS.md`](docs/STUDIO_COSTS.md)), the MCP
route runs inside a subscription you already have. The studio adds its own editor, for
drawing by hand on the same sprite, and a review pass where the model looks at the finished
frames and may redraw; the MCP pieces have neither unless the client's agent does it.

Each image is rebuilt from its recorded calls by the same verifier as the studio set (no model, no
API key; see [MCP pieces](scripts/showcase/README.md#mcp-pieces)), and the numbers are in
[`scripts/showcase/mcp/stats.json`](scripts/showcase/mcp/stats.json), generated from the
records.

**Two ways to use it**

- **The MCP server, with Claude Desktop, Claude Code or any MCP client.** No API key from
  this project: the client you already use talks to Claude, and this server gives it the
  Aseprite tools. Start at [Install](#install).
- **Aseprite Studio.** A window of its own, using your own Anthropic API key and billed per
  use. See [Aseprite Studio (beta)](#aseprite-studio-beta) and [`docs/STUDIO.md`](docs/STUDIO.md).

**Where to start**

| I want to | Start here |
| --- | --- |
| **Install it** and connect an MCP client | [Install](#install), then [Register with an MCP client](#register-with-an-mcp-client) |
| **Try a real workflow** | [Example agent workflow](#example-agent-workflow) for a whole run, or the [hands-on walkthrough](docs/WALKTHROUGH.md), where you call two tools yourself and check the result |
| **Contribute** with no code, a first fix, or work on the engine | [Contributing](#contributing) |

An extensive [Model Context Protocol](https://modelcontextprotocol.io) server that lets an
AI agent (Claude Code, Claude Desktop, or any MCP client) **create and edit
[Aseprite](https://www.aseprite.org/) sprites**: draw pixel art, build animations,
manage layers/frames/tags/palettes, and export to PNG/GIF/sprite sheets, all headlessly.

📖 **Full tool reference:** [`docs/TOOLS.md`](docs/TOOLS.md): every tool with its parameters.

It works by generating **Lua scripts** and running them through Aseprite's batch mode
(`aseprite -b --script ...`), plus the Aseprite CLI for exports.

Most tools open a real `.aseprite` file, edit it and save it in place, so your files stay
fully editable in the Aseprite GUI. A few only read a sprite, the exports write other files
and leave the source alone, and a handful never start Aseprite at all. See
[what a tool call launches](docs/DEVELOPMENT.md#what-a-tool-call-launches) for which is
which.

- **166 tools** across every part of a sprite: drawing (pixel-perfect and anti-aliased),
  custom brushes and symmetry, ramp-aware shading, selections that scope later edits,
  palettes, layers, frames, cels, animation tags, slices and 9-patch, effects, text,
  tilemaps, transforms, and export (per-layer, per-tag, sprite sheets, GIF, onion-skin,
  Godot, Minecraft). See the [tool catalogue](#tool-catalogue) or the full
  [reference](docs/TOOLS.md).
- **Whole assets in one call** - **workflow** tools scaffold and validate a character, an
  icon set, a tileset or an eight-direction walk template, and a **batch op-runner**
  applies hundreds of edits atomically in a single Aseprite process.
- **Shading that stays on the palette** - `shade_region_by_light` turns a flat region
  into a lit form from a ramp and a light direction (with an optional second, weaker fill
  light so the shadow side stays readable), `gradient_map` brings imported or
  filtered art onto a ramp in the first place, and `specular_highlight`, `contact_shadow`,
  `cast_shadow`, `glow`, `outline_smart` and
  `dither_band` finish it. A brightness filter moves every pixel off
  the palette; these move pixels *along the ramp*, so the art still uses exactly the
  colours it was given. A glow of blended alpha or a shadow of multiplied alpha would
  break that, which is why both are built of ramp steps arranged in space instead.
- **Indexed mode that draws** - `create_sprite` gives an indexed sprite a real 33-entry
  palette (a transparent entry at index 0, then Aseprite's 32 defaults) rather than the
  256 identical blacks that made every colour equidistant, so every draw resolved to
  index 0 and vanished while reporting success. `set_color_mode` quantizes the palette
  from the art instead of mapping onto whatever the file happened to carry, and refuses a
  conversion that would make drawn pixels disappear.
- **Work you can check** - `assess_sprite` measures the drawing itself: pixels with no
  neighbour of their own colour, jagged diagonals, how much of the canvas the art fills,
  whether it is centred, and what fraction of it sits exactly on a declared ramp. An agent
  cannot look at its own sprite, so every fault comes back as a line saying what it is and
  which tool puts it right, and `remove_stray_pixels` is the one that answers for noise.
  The findings also come back split into `defects` (the faults that score as faults) and
  `observations` (everything else), and `subject` says what is being judged: `"prop"` withholds the "masses have fused"
  and keyline findings, which assume a character, for a vase or a lantern, `"icon"` is judged
  the same way, and `"tile"` also withholds the fill, centring and canvas-border findings and
  measures the wrap seam.
- **Edits you can check** - `diff_sprites` compares two frames and says what changed, in
  buckets that mean different things: pixels that entered or left the *silhouette*, pixels
  repainted inside it, and pixels that changed only their alpha. An edit that silently went
  nowhere, to the wrong layer, inside a stale selection, off the canvas, looks exactly like
  an edit that was not needed, so "nothing changed" is reported loudly rather than quietly.
  Pass `expect=` to turn the measurement into a check.
- **Animation you can check** - `offset_cels` moves a cel along a line or an arc across
  any number of frames in one launch, with the spacing distributed so it reads as speed
  rather than as a limp; `tween_cels` does the other three things an inbetween does,
  scaling, turning and fading one drawn cel across frames, with the anchor on the contact
  edge so a squash lands on the ground; `smear_frame` draws one frame's subject along its
  own movement, stepping down a declared ramp so the trail stays on the palette;
  `apply_timing_curve` gives the cycle a shape in time by setting durations, never by
  duplicating a frame; and `validate_loop` measures the result and names the faults a
  still frame hides: a wrap frame repeating the first, a pose held by duplication,
  placeholder timing, a contact edge that drifts.
- **Calls you can check** - the three bullets above measure the artwork; this one measures
  the call. A tool that did something other than what it was asked for is the failure this
  server keeps finding, and it is always quiet, so the result says *what* happened rather
  than that it happened. A write whose selection excluded every pixel reports
  `pixels_outside_selection` rather than a bare `ok`. `shade_region_by_light` and
  `specular_highlight` report `region_components` and `region_bounds`, because `base_color`
  scopes by colour *distance* and two materials' ramps are routinely closer than the
  default tolerance: every step of a gold ramp is within it of a step of a brass one, so a
  pass can land somewhere its caller never looked. `generate_ramp` reports `distinct` and,
  when lightness clamping has collapsed two steps onto one colour, the `light_range` that
  would not have. `dither_band` names the two colours its 1-based steps resolved to.
  Every one of those exists because its absence cost a debugging session, and the
  [showcase generators](scripts/showcase/README.md) are where they were spent.
  Pixel art is authored, not rendered, and the server now takes it that way:
  `draw_pixel_map` accepts the same character grid `get_pixels(format="map")` emits, so
  per-pixel intent can be written down and read back (a map suits art up to about 128x128; larger work is authored small and enlarged with `scale_sprite`, `method="nearest"`). A caller handed only a
  thousand-entry coordinate list does not write a thousand considered pixels, it writes a
  formula that emits them, and a formula produces the smooth monotone surfaces that make
  generated pixel art look generated.
  The shape is uniform rather than nearly uniform: **every result that describes a
  sprite carries `ok`**, which thirty of them did not until the key moved into the one
  function they all return through, and a workflow manifest reports the same pixel
  counters at its top level as a bare call does, so one check reads both.
- **Sandboxed file access**: by default the file capability is scoped to the workspace
  (relative paths only; absolute/`..` paths rejected unless you opt in).
- **No-clobber by default**: output-writing tools refuse to overwrite an existing file;
  pass `overwrite=True` to replace it intentionally.
- **Structured results**: every editing tool returns JSON describing the updated sprite,
  and every pixel-writing one returns how many pixels it wrote, clipped, skipped, or lost
  to an active selection.
- **`render_preview`** returns a PNG so the agent can *see* its work and self-correct.
- **Deterministic and stateless**: each call that uses Aseprite is its own headless run,
  so nothing carries over between calls except the files on disk.

**Worked examples of individual tools.** The galleries above are finished pieces. For the
tools one at a time (shading along a ramp, per-cel ordering, palette reduction and cycling,
timing, smears, scaffolded assets), with the numbers behind each, see
[`docs/TECHNIQUES.md`](docs/TECHNIQUES.md).

---

## Contents

| | |
| --- | --- |
| [Tool notes](docs/TOOL_NOTES.md) | What some arguments and terms do: the senses of "outline" and shading order, `generate_ramp`'s curves, each `validate_sprite_for_game_export` criterion, `surface_emission`'s source rule, where Aseprite is looked for |
| [Worked technique examples](docs/TECHNIQUES.md) | Individual tools on a picture, with the numbers behind it: a lit scene, an equipment sheet, per-cel ordering, palette reduction |
| [Requirements](#requirements) · [Install](#install) · [Configuration](#configuration) | Getting it running, and which version you are getting |
| [Register with an MCP client](#register-with-an-mcp-client) | Claude Code, Claude Desktop, Cursor, Codex, Continue, Zed, Goose ([full guide](docs/CLIENTS.md)) |
| [Aseprite Studio (beta)](#aseprite-studio-beta) | The same tools as a desktop app: draw with Claude and by hand, no MCP client needed ([guide](docs/STUDIO.md)) |
| [High-level workflows](#high-level-workflows) · [Batch operations](#batch-operations) | Whole assets in one call; many edits in one process |
| [Tool catalogue](#tool-catalogue) | Tools by domain, apart from the whole-asset workflows above ([every tool, with parameters](docs/TOOLS.md)) |
| [Live viewing](#live-viewing-gui-companion-mode) · [Example agent workflow](#example-agent-workflow) | Watching edits land; an end-to-end run |
| [How it works](#how-it-works) · [Security](#security) | Architecture, the sandbox, and what is enforced |
| [Notes & limitations](#notes--limitations) · [Troubleshooting](#troubleshooting) | Honest edges, and what to do when something breaks |
| [Contributing](#contributing) | Starter issues, testing and pull requests |

---

## Requirements

- **Aseprite**, with its scripting API. Developed and tested on 1.3.18.6, on the Steam and
  standalone builds; other versions are not tested. Tilemaps and reference layers need a
  1.3-series build.
- **Python 3.10+**
- **[uv](https://docs.astral.sh/uv/)** (recommended), or any PEP 517 installer.

## Install

```bash
git clone https://github.com/MalloyTheDev/aseprite-mcp.git
cd aseprite-mcp
uv sync --locked
```

That creates a virtual environment and installs the `aseprite-mcp` package and its
dependencies exactly as `uv.lock` pins them. The test suite comes in two tiers: the
pure-Python tests always run, and the ones that drive a real Aseprite are opt-in behind
`--run-aseprite`. With that flag, a missing Aseprite is an error that names where it
looked, not a quiet skip:

```bash
uv run --locked pytest                  # pure-Python tests; no Aseprite needed
uv run --locked pytest --run-aseprite   # plus the integration and golden-output tests
```

The run then exits with code 4 and prints:

```text
ERROR: --run-aseprite was given but Aseprite was not found: ASEPRITE_PATH is set to '<path>' but no file exists there.
The editor tier needs a real Aseprite. Set ASEPRITE_PATH to the Aseprite executable (or put `aseprite` on PATH), or leave out --run-aseprite to run the pure tier only.
```

(The words after the first colon are the search's own message and change with the cause.)

If a client is running the server from this checkout on Windows, `uv sync` and `uv run`
can fail with "os error 32"; see [the Windows note in CONTRIBUTING.md](CONTRIBUTING.md#windows-a-client-is-running-the-server-from-your-checkout).

### Release versus main

The clone above is `main`, which can be ahead of the latest release, v0.11.0. If you want
the release, pin it:

```bash
git clone --branch v0.11.0 https://github.com/MalloyTheDev/aseprite-mcp.git
cd aseprite-mcp && uv sync --locked
# or, with no clone (uv fetches and caches that tag):
uvx --from git+https://github.com/MalloyTheDev/aseprite-mcp@v0.11.0 aseprite-mcp
```

Always give `--from`. The bare name `aseprite-mcp` on PyPI is a different, unrelated project,
so `uvx aseprite-mcp` would run someone else's code, not this server.

To tell which release a running server is, ask for `health_check` and read `version` and
`tools_registered`: v0.11.0 reports 0.11.0 and a tool count of 165. v0.10.0 registers 152
and reports its version as 0.9.0, which was a bug in that release. A checkout of `main` keeps
reporting the latest release's version until the next one is cut, so quote the commit as
well when you report a problem from `main`.

## Configuration

Everything is configurable via environment variables (all optional):

| Variable | Purpose | Default |
| --- | --- | --- |
| `ASEPRITE_PATH` | Full path to `Aseprite.exe` / `aseprite`. | Searched for; see below. |
| `ASEPRITE_MCP_WORKSPACE` | Folder where **relative** sprite paths are resolved. | `<repo>/workspace` from a source checkout, otherwise a per-user data directory. |
| `ASEPRITE_MCP_TIMEOUT` | Per-operation timeout in seconds (clamped to 1-3600). | `90` |
| `ASEPRITE_MCP_ALLOW_ABSOLUTE` | Allow absolute / workspace-escaping paths (`1`/`true` to enable). | off (sandboxed) |
| `ASEPRITE_MCP_TRANSPORT` | `stdio`, `streamable-http`, or `sse`. See the warning below before using an HTTP transport. | `stdio` |

`stdio` is the right default: it is what desktop MCP clients launch, and it keeps the
server reachable only by the process that started it. The HTTP transports exist for
agents that cannot spawn a local process. Treat them as a deliberate exposure decision:
this server's file access is scoped by a workspace directory, not by an identity, so
binding it to a reachable port gives every caller that can reach it the same filesystem
access the local user has. There is no host or port setting: the HTTP transports always
listen on `127.0.0.1` port 8000, so they are reachable from the same machine only, and stay
that way unless you forward the port or put a proxy in front of it. If you do, put
authentication in front of it too.

**How Aseprite is found.** If `ASEPRITE_PATH` is set it is used, and nothing else is tried:
a value that is a directory or does not exist is an error, not a reason to fall back. If it
is unset (or set to an empty string), the server looks for `aseprite` and `Aseprite` on
`PATH`, then in the install locations for the platform it is running on, and only that
platform's: Steam and standalone folders on Windows, `/Applications/Aseprite.app` (and the
per-user `~/Applications` and Steam folders) on macOS, and the Steam folders under the home
directory plus `/usr/bin` and `/usr/local/bin` on Linux (and `/usr/local/bin` on macOS). Setting `ASEPRITE_PATH` explicitly is still the
only way to be sure which install the server drives. `health_check` reports which one it
found.

---

## Register with an MCP client

**Using something other than Claude?** [`docs/CLIENTS.md`](docs/CLIENTS.md) has a
copy-paste config block per client format (Codex CLI's TOML, Continue's `config.yaml`,
Zed's `context_servers`, Goose's `extensions`, and the `mcpServers` JSON that Claude
Desktop, Cursor, Cline, Roo Code, Windsurf and LM Studio share), the config file path for
each one, the launch form that avoids the Windows venv lock, and the strict-mode notes for
OpenAI or Grok style function-calling bridges. The two quick starts below cover the common
case.

Replace `/ABSOLUTE/PATH/TO/aseprite-mcp` below with the absolute path to your clone.

### Claude Code (CLI)

```bash
claude mcp add aseprite -- uv --directory /ABSOLUTE/PATH/TO/aseprite-mcp run aseprite-mcp
```

To set the Aseprite path explicitly (recommended if auto-detection fails):

```bash
claude mcp add aseprite \
  --env ASEPRITE_PATH="/path/to/Aseprite.exe" \
  -- uv --directory /ABSOLUTE/PATH/TO/aseprite-mcp run aseprite-mcp
```

### Claude Desktop / generic MCP client (JSON)

Add this to your client's MCP server config (e.g. `claude_desktop_config.json`). A
ready-to-copy template lives in [`mcp-config.example.json`](mcp-config.example.json)
(Windows-style paths shown; adjust for your OS):

```json
{
  "mcpServers": {
    "aseprite": {
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\aseprite-mcp", "run", "aseprite-mcp"],
      "env": {
        "ASEPRITE_PATH": "C:\\Program Files (x86)\\Steam\\steamapps\\common\\Aseprite\\Aseprite.exe",
        "ASEPRITE_MCP_WORKSPACE": "C:\\path\\to\\aseprite-mcp\\workspace"
      }
    }
  }
}
```

Restart the client; the `aseprite` server and its full tool set will be available (the
current count is at the top of [`docs/TOOLS.md`](docs/TOOLS.md)). Ask the agent to run
`health_check` to confirm Aseprite is wired up correctly, and see
[`docs/CLIENTS.md`](docs/CLIENTS.md#4-verify-it-works) for what the answer should look
like.

---

## Aseprite Studio (beta)

The server above is a toolbox that an MCP client borrows, and it stays the way to use
this project from Claude Desktop or Claude Code. The studio is the same tools as a
desktop app of their own: a window where you draw with Claude and by hand on the same
sprite, talking to Claude with your own Anthropic API key.

```bash
uv sync --locked --extra studio
uv run --no-sync aseprite-studio
```

Ask for a sprite and watch every tool call as it runs, then pick up the pencil and fix a
pixel yourself: a stroke is saved to the file through the same tool Claude uses. Undo
takes back a stroke or a whole turn. The key is asked for once and kept in your system
keychain, and a session stops at a spending limit you set.

It is a beta, and the key is billed per token by Anthropic, separately from a Claude
subscription. [`docs/STUDIO.md`](docs/STUDIO.md) covers the editor, what it costs, what
the keychain does and does not protect, and what is not built yet.

---

## High-level workflows

Beyond the low-level tools, a few **workflow tools** scaffold a whole asset in one call
and return a manifest (created files, paths, frames, tags, dimensions, and suggested next
steps) so an agent can keep going. They compose the low-level tools:
deterministic scaffolding, no AI generation.

| Tool | Description |
| --- | --- |
| `create_character_sprite` | Transparent canvas + body/details layers + a generated shading ramp + an outlined placeholder. |
| `make_4_frame_idle_animation` | Turn a 1-frame sprite into a 4-frame idle "bob" loop with a tag. |
| `scaffold_cycle` | Scaffold a named cycle (`walk`, `run`, `idle`, `attack`, `hurt`, `death`) at its conventional frame count, one tag per phase (`walk_contactL`, `walk_downL`, ...), durations shaped by a timing curve rather than uniform, and loop or one-shot set correctly: attack, hurt and death are one-shots. |
| `create_tileset_project` | Canvas + tilemap layer + a starter tileset (grass/dirt/water/stone, or your own). |
| `create_icon_set` | Grid sheet of icon cells, each a placeholder inside a named slice (`icon_0`, …). |
| `create_rpg_item_sheet` | Grid sheet with a named slice per item (sword/shield/potion/…). |
| `make_8_direction_walk_template` | 8-direction walk template: frames + one tag per direction (N/NE/E/…). |
| `export_game_asset_bundle` | PNG + animated GIF + sprite sheet (+ JSON) + per-tag GIFs + `manifest.json`. Assesses every frame first and refuses on a measured defect (an absent keyline, or with `ramp`, a pixel off it) unless `allow_defects=True`; every other reading is listed in the manifest's `assessment`. `subject` is `"character"` (default), `"prop"`, `"icon"` or `"tile"`: a prop or an icon withholds both the limb-separation ("masses have fused") finding and the character keyline findings, and a tile also withholds the fill, off-centre and canvas-border findings. The bundle gate, like `assess_frames`, only withholds readings; it does not turn on the wrap-seam measure, which only `assess_sprite` does. |
| `export_godot_spriteframes` | Godot 4 `SpriteFrames` resource (.tres) + packed sheet; one animation per tag, timed from frame durations. |
| `export_slice_metadata` | Engine-agnostic `<sprite>_slices.json`: hitbox/hurtbox/collision/attach/9-slice/pivot from slice names or JSON data. |
| `validate_sprite_for_game_export` | Check a sprite is game-ready (dimensions/tile multiple, colour mode, frames, required tags, transparency, palette budget, exports exist) → pass/fail report; [each criterion](docs/TOOL_NOTES.md#validate_sprite_for_game_export-each-criterion). |
| `validate_asset_spec` / `plan_asset_spec` / `build_asset_from_spec` | Describe an asset once (`aseprite_mcp.asset_spec.v1`), then validate it, dry-run the plan, or build it (structure only, canvas/layers/frames/tags/slices/palette + exports; you draw the art). |
| `validate_asset_against_spec` | Closes the loop: does the sprite that got built actually match the spec it was built from. Canvas, layer names, frame count, tags, slices, palette capacity. Reports what it checked as well as what failed, so "nothing was wrong" and "nothing was checked" cannot be confused. |

> "Make me an idle-animated hero and a game-ready bundle."

1. `create_character_sprite("hero", 32, 32, base_color="#3878c8")` builds layers, palette and a placeholder.
2. Draw the character on the `body` / `details` layers (low-level tools).
3. `make_4_frame_idle_animation("hero.aseprite")` makes a 4-frame loop tagged `idle`.
4. `validate_sprite_for_game_export("hero.aseprite", expected_width=32, required_tags=["idle"])` confirms it is game-ready.
5. `export_game_asset_bundle("hero.aseprite", scale=8)` judges every frame, then writes PNG/GIF/sheet+JSON/manifest into `hero_bundle/`. A defect refuses the bundle with the frames and the fix named; the manifest's `assessment` lists the readings worth a look that do not block it.

### Bring art in from elsewhere

Art made outside the server (a PixelPrep conversion, a downloaded sheet, a screenshot)
comes in through two tools, and the rest of the toolset then works on it as on anything
drawn here.

1. `import_image("scene.png", "scene.aseprite")` for one picture. A PNG with an alpha
   channel, which is what PixelPrep writes, arrives as an ordinary layer; an opaque one
   without alpha, or an opaque indexed PNG, arrives as a **Background**, which Aseprite
   draws opaque everywhere.
2. `import_spritesheet("walk.aseprite", "walk_strip.png", 32, 48)` for a strip, a column
   (`layout="vertical"`) or a grid (`layout="grid"`) of frames. A cell size that does not
   divide the sheet is refused before anything is launched, and spare grid cells come back
   as `empty_frames`.
3. `set_color_mode("scene.aseprite", "indexed")` to limit the palette. An opaque scene keeps
   every pixel: one of its colours can land on the transparent index (in both scenes tried
   while building this it was the darkest), which a Background shows as a colour, and the
   readers and drawing tools treat it as one.
4. `assess_sprite` and `render_preview` to look at it (a large scene previews at a scale that
   keeps the image within 2048 px), then edit it like any other sprite.
5. For animation, `export_motion_trail` shows every frame of a motion in one image, so arcs
   and spacing can be judged before anything is exported.

### Workflow manifest contract

Every workflow tool returns a standardized **`workflow_manifest.v1`** object (defined in
[`core/manifest.py`](src/aseprite_mcp/core/manifest.py)) so the asset layer stays
consistent as it grows. Always present: `ok`, `schema_version`, `kind`, `created_files[]`,
`suggested_next_actions[]`, `warnings[]`. Included when relevant: `sprite{}`, `exports[]`,
`palette{}`, `animation{}`, `tilemap{}`, `tiling{}`, `validation{}`, `operations[]`,
`plan[]` and `dry_run`. File/export entries are `{role, path, format, metadata_path?}`.

**A manifest also reports what it wrote**, at the top level beside `ok`:
`pixels_written`, `pixels_clipped`, `pixels_skipped`, `pixels_outside_selection`,
`selection_applied` and `linked_frames_also_changed`. Top level rather than in a `pixels`
section of their own, because the sections above each describe the *product* while these
are a verdict on the *call*, and because every other result in this server reports them
there: one rule reads them across all 166 tools. They are **absent rather than zero**, so a
key that is present at all means there is something to read, and a tool that writes no
pixels grows no `0` that reads as a claim about pixels. `apply_operations` used to drop
them, which let a batch report `status: applied` for an op whose every pixel an active
selection had refused.

```json
{
  "ok": true,
  "schema_version": "workflow_manifest.v1",
  "kind": "character_sprite",
  "sprite": { "path": "...", "width": 32, "height": 32, "color_mode": "rgb",
              "frames": 1, "layers": ["body", "details"], "tags": [] },
  "created_files": [ { "role": "source_sprite", "path": "...", "format": "aseprite" } ],
  "palette": { "colors": ["#1b1f2a", "..."], "count": 5 },
  "pixels_written": 437,
  "suggested_next_actions": ["Draw the character on the 'body' layer", "..."],
  "warnings": []
}
```

---

## Batch operations

`apply_operations` applies a list of edits to one sprite in a **single Aseprite process**,
**atomically**: open once → run every op inside one transaction → save only if all
succeed. This collapses multi-launch agent flows (add layer → draw → add frame → tag)
into one fast, all-or-nothing call. Pass `dry_run=true` to validate the op list **without
launching Aseprite**.

```jsonc
apply_operations("hero.aseprite", [
  {"op": "add_layer",      "args": {"name": "fg"}},
  {"op": "fill_layer",     "args": {"layer": "fg", "color": "#1d2b53"}},
  {"op": "draw_rectangle", "args": {"layer": "fg", "x": 2, "y": 2, "width": 12, "height": 8, "color": "#ff004d"}},
  {"op": "add_frame",      "args": {"copy_from": 1, "duration_ms": 120}},
  {"op": "add_tag",        "args": {"name": "idle", "from": 1, "to": 2}}
])
```

If any op fails, the whole batch rolls back and the error names the failing op index.
v1 ops: layer add/rename/visible/opacity/remove ·
frame add/duplicate/remove/duration/all-durations ·
cel position/opacity/copy/delete · tag add/remove ·
draw set_pixel/pixels/line/rectangle/fill_rectangle/ellipse/fill_ellipse/fill_layer/clear_layer ·
slice add/remove · replace_color.

---

## Tool catalogue

Relative filenames resolve inside the workspace (absolute paths require
`ASEPRITE_MCP_ALLOW_ABSOLUTE=1`; see [Security](#security)).
Frames and palette-aware operations are **1-based** for frames, **0-based** for palette
indices. Colours accept `#RRGGBB`, `#RRGGBBAA`, `r,g,b`, `r,g,b,a`, `index:N`, or a name
(`black`, `white`, `red`, `green`, `blue`, `yellow`, `cyan`, `magenta`, `transparent`, …).

### The `layer` argument

A tool that acts on one layer takes `layer` as one of these:

- **Nothing**: the top layer of the sprite.
- **A number**: a top-level stack index, counted from 1 at the bottom.
- **A name**: searched through groups.
- **An address**, `#N` or `#N/N/...`, such as `#2` or `#3/1`: the stack path from the sprite
  down through its groups. Each number is a stack index counted from 1 at the bottom, as
  `get_sprite_info` reports it, and every layer there has an `address` field holding it.
  `#3/1` is the lowest layer inside the group at `#3`. An address is unique where a name
  need not be, so it is how to reach one of two layers called `body`. The numbers have no
  leading zero: `#02` and `#0` are not addresses, so a string like that is only ever a name.

A name is matched before an address. A name only one layer has works as it always did, and
the same goes for no layer and for a number.

**Compatibility note.** A name shared by two or more layers used to take the bottom-most
match without saying so. It is now refused, with the address of each candidate:

```text
2 layers are named 'body'. Pass one of these as layer instead: '#1', '#3/1' (inside group 'Group').
```

A string that is one layer's name and another layer's address (a layer called `#2`) is
refused too, and the message gives the address to pass for the layer with that name. An
address that leads nowhere says why: `Layer address '#5' leads nowhere: the sprite has 3
layer(s), numbered from 1 at the bottom, and no layer 5.` (or that the step goes into a
layer that is not a group). A string that is neither a name nor an address is still "No
layer named ...".

**In a batch.** Within one `apply_operations`, once an `add_layer` or `remove_layer` has run,
a later operation cannot name a layer by a `#` address (in `layer`, `to_layer` or `group`):
the address names a place in the stack, and the stack has moved since the batch was written.
The whole batch is refused before anything runs, a dry run included, with a message such as:

```text
op 2 (set_pixel): layer '#2' is a layer address, and op 0 (remove_layer) changed the layer stack earlier in this batch, so the address may no longer lead to the layer it was written for. Name the layer by its name instead, or split the batch after op 0. Nothing was applied.
```

A name follows its layer, so use the name, or split the batch in two. The one exception to
"the stack has moved" is `add_layer` itself: its `group` is resolved against the stack as
the caller saw it, before the new layer exists, so `group="#3"` means the group that was at
`#3` when the call was made (the same holds for the standalone tool).

The exports are the exception. `export_spritesheet` (`layer` and `ignore_layer`) and
`export_layer` hand the name to Aseprite's command line, which selects layers by name only:
a name two layers share is refused, an address is not supported (the error says so), and
renaming one of the layers first is the way round it. The effect tools that write into an
effect layer (`cast_shadow` and `glow`) refuse an effect-layer name that several layers
share, listing their addresses. `cast_shadow` now
accepts a `ground_layer` and a subject that share a name: it compares the layers
themselves, not their names, and still refuses when the two arguments are the same layer.

### Sprite lifecycle
| Tool | Description |
| --- | --- |
| `create_sprite` | Create & save a new sprite (`rgb`/`indexed`/`gray`, optional background; `indexed` starts with a usable palette). |
| `save_sprite_as` | Save a copy under a new path (optionally flattened). |
| `set_color_mode` | Convert between `rgb` / `indexed` / `gray` (with dithering); builds the palette from the art and refuses to drop pixels. |
| `resize_canvas` | Change canvas size without scaling art (`top_left` / `center`). |
| `crop_sprite` | Crop the canvas to a rectangle. |
| `scale_sprite` | Scale the whole sprite (by factor or to dimensions; `nearest`/`bilinear`). |
| `flatten_sprite` | Flatten all layers into one. |
| `trim_sprite` | Auto-crop the canvas to non-transparent content. |
| `convert_layer_to_background` · `convert_background_to_layer` | Toggle the opaque Background layer. |

### Inspection & preview
| Tool | Description |
| --- | --- |
| `get_sprite_info` | Full structured state: size, mode, frames, layer tree, tags, palette. |
| `render_preview` | Render a frame to a PNG image you can view, scaled up for small sprites; a large one is fitted to 2048 px on its longer side. A frame the sprite does not have is refused. `views` shows it several ways side by side from the same render: `color`, `value` (greys of each colour's own lightness, for whether the forms read without hue), `silhouette` (black on white, for whether the shape reads and its parts have air between them) and `actual` (1x). |
| `get_pixels` | Read the pixel colours of a region, composited or from one named layer, as rows or as a compact symbol map (≤ 64×64 per call). |
| `assess_sprite` | Measure the drawing: colours and ramps, noise, jagged diagonals, how much of the canvas is used, centring, symmetry, palette conformance against a declared ramp, and tile seams. Each measurement worth acting on comes back with a line saying why, in `readings` and again split into `defects` and `observations`. `subject` is `"character"` (default), `"prop"`, `"icon"` or `"tile"`. `"prop"` withholds the "masses have fused" reading and the keyline readings, which assume a character; `"icon"` is judged as a prop; `"tile"` is judged as a prop and also withholds the fill, off-centre and canvas-border readings, and in this tool turns on the wrap-seam measure (`check_tiling`). The "masses have fused" reading says it assumes a figure with limbs and names `subject="prop"`. |
| `diff_sprites` | Compare two frames pixel for pixel: pixels added to or removed from the silhouette, repainted inside it, or changed in alpha alone, plus the colours involved and the box they sit in. Says so loudly when nothing changed, and takes `expect=` to turn the measurement into a pass or a fail. |
| `list_sprites` | List sprite/image files in the workspace. |

### Layers
| Tool | Description |
| --- | --- |
| `add_layer` | Add a layer (optional group, opacity, blend mode, visibility). |
| `add_group_layer` | Add a group layer. |
| `remove_layer` · `rename_layer` | Delete / rename a layer. |
| `set_layer_properties` | Update opacity, blend mode, visibility, editability, name. |
| `move_layer` | Reorder a layer (1-based stack index, 1 = bottom). |
| `duplicate_layer` · `merge_layer_down` | Duplicate / merge a layer down. |

### Frames (animation)
| Tool | Description |
| --- | --- |
| `add_frame` | Add a frame: empty at the end, or a copy right after the frame it copies. |
| `duplicate_frame` · `remove_frame` | Duplicate / delete a frame. |
| `set_frame_duration` · `set_all_frame_durations` | Set per-frame / uniform durations (ms). |
| `reverse_frames` · `move_frame` | Turn a run of frames round, or move one frame to another position. Cels on every layer, durations and cel links all travel with the frame. |

### Cels (a layer's image at a frame)
| Tool | Description |
| --- | --- |
| `get_cel` | Inspect a cel (exists, position, bounds, opacity). |
| `set_properties` · `get_properties` | Read / write custom properties on a sprite, layer, cel, tag, slice or tile, stored inside the `.aseprite` file so game metadata travels with the art instead of in a sidecar. |
| `set_cel_position` · `set_cel_opacity` | Move / fade a cel. |
| `copy_cel` · `delete_cel` | Copy a cel between frames / delete it. |
| `link_cels` · `unlink_cels` | Share one image across frames (a held pose: editing any of them edits all, and the file stores it once) / give a frame its own copy back. |
| `set_cel_z_index` | Reorder one cel against its layer's neighbours, for a limb that is in front on one frame and behind on the next, without restructuring the layer stack. |

### Animation tags
| Tool | Description |
| --- | --- |
| `add_tag` | Tag a frame range with a name, direction, colour, and a repeat count (0 means forever, which is how a cycle is marked). |
| `set_tag` · `remove_tag` | Edit / delete a tag. |

### Animation (motion, timing, checks)
| Tool | Description |
| --- | --- |
| `offset_cels` | Move a drawn cel along a line or an arc across frames in one launch, spacing distributed so it reads as speed rather than as a limp. |
| `tween_cels` | Scale, turn and fade one drawn cel across frames in one launch: squash and stretch (the two axes go opposite ways), whole-degree rotation sampled nearest-neighbour so no colour is invented, and a fade that sets cel opacity rather than baking alpha. `anchor="bottom"` squashes onto the ground, which `validate_loop`'s contact check then confirms. |
| `smear_frame` | Draw one frame's subject along its own movement, so fast motion reads as speed rather than as teleportation. `stretch` elongates it and thins to a point; `echo` draws it several times. The vector comes from the cels themselves, and with a `ramp` every trail pixel is a colour the sprite already had. |
| `squash_stretch_pass` | Squash or stretch the drawing on each frame while the edge it rests on stays put, preserving volume (what the anchored axis loses, the other gains). Where `tween_cels` resamples one drawing across frames, this deforms every frame's own art, which is how an animation that already exists gets its weight. Nearest neighbour only, and it reports what ran off the canvas. |
| `apply_timing_curve` | Give a cycle a shape in time (`hold_extremes`, `attack`, `ease_in`, `ease_out`, `flat`), or hold and snap named poses. Sets durations and never duplicates a frame. |
| `validate_loop` | Measure a cycle instead of playing it: per-frame hashes, spacing, contact rows, durations, and the faults a still frame hides (a wrap frame repeating the first, duplicated poses, placeholder timing, a drifting contact edge). |

Easing belongs in one of these at a time. Eased spacing plus an eased duration curve is the
same curve applied twice, and reads as slow motion; `apply_timing_curve` measures the cels
and says so rather than doing it quietly.

### Drawing
| Tool | Description |
| --- | --- |
| `draw_pixels` | Plot individual pixels (per-pixel or shared colour). |
| `draw_pixel_map` | Draw from a **character grid**, one character per pixel, with a legend of symbol to colour. The write side of `get_pixels(format="map")` and the same shape it returns, so a read, an edit and a write round-trip. A ragged map is refused rather than padded, and a character the legend does not define is refused rather than skipped: a typo in a grid would otherwise paint nothing and report success. It costs one character per pixel in the call, so it suits art up to about 128x128, and one call draws at most 65,536 pixels. For larger work, author small and enlarge with `scale_sprite(method="nearest")`, build repeating ground from the tile tools, or draw half and copy it across with `mirror_layer` or `draw_symmetric_pixels`. |
| `draw_line` · `draw_polyline` | Line / connected segments; `pixel_perfect` & `antialias` options. |
| `draw_curve` | Quadratic Bézier curve. |
| `draw_rectangle` · `draw_ellipse` | Outline or filled rectangle / ellipse; ellipse has `antialias`. |
| `draw_ellipse_in_box` | An ellipse filling the same bounding box `draw_rectangle` takes, so an even diameter is possible and a circle can line up with a rectangle. |
| `fill_area` | Flood fill (paint bucket) from a point. |
| `fill_layer` · `clear_layer` | Fill the whole cel / erase it to transparent. |

### Brushes & symmetry
| Tool | Description |
| --- | --- |
| `draw_brush` | Stamp a custom brush shape (ASCII mask) at many points. |
| `stamp_pattern` | Tile an image/sprite across a region (with spacing, opacity, blend). |
| `mirror_layer` | Reflect one half of a layer onto the other (build symmetric art). |
| `draw_symmetric_pixels` | Plot pixels with horizontal/vertical/4-way mirroring. |

### Shading & light
| Tool | Description |
| --- | --- |
| `shade_region_by_light` | Shade a flat region as a lit form, from a ramp and a light direction. After a keyline, scope it with `base_color` ([why](docs/TOOL_NOTES.md#outline-three-senses-and-the-ordering-rule)). |
| `shade_facets` | Shade a form built from flat planes, one tone per plane, from a map whose legend names directions instead of colours. For anything hard: a crate, a helm, cut stone. `shade_region_by_light` reads its normals from the silhouette's distance field, so it rounds a form over and a block comes out a pillow. |
| `gradient_map` | Put every pixel on a ramp by its brightness, whatever it started as: the tool that brings imported or filtered art onto a palette at all. Optional ordered dithering. |
| `shift_along_ramp` | Move pixels along a colour ramp, keeping every one of them on the palette. |
| `specular_highlight` | Place a small glint where the light reflects at the viewer, never on an edge pixel. The ramp's top step, or a brighter colour for metal. |
| `contact_shadow` | Darken the pixels where one form meets another, along its ramp. |
| `seam_occlusion` | Darken the seam where two masses of the **same** material overlap, from a character map whose legend names the masses and says which is nearer the viewer. `contact_shadow` finds its occluder by colour, so it cannot see an arm against a torso cut from one stone. Falls off with distance, so the contact does not read as drawn brickwork. |
| `surface_emission` | Light an interior source onto the surface around it, up that surface's own ramp by distance. `glow` builds its halo on a layer below the art, so a core inside a silhouette gets nothing; this warms the stone instead, and two tones at one distance move together so the form survives. With `source_tolerance` at its default, a source equal to a ramp step is refused; a near one tightens `source_tolerance`; an `index:N` colour on either side is not checked, and the result says so ([rule](docs/TOOL_NOTES.md#surface_emission-a-source-that-matches-the-ramp)). |
| `outline_smart` | Outline a shape in colours taken from its own ramp, not one flat colour. "Outline" has [three senses](docs/TOOL_NOTES.md#outline-three-senses-and-the-ordering-rule); this is the keyline, drawn last. |
| `dither_band` | Dither the boundary between two adjacent ramp steps, widening the transition. |

### Selections
| Tool | Description |
| --- | --- |
| `select_region` | Select a rectangle, ellipse, or polygon (`replace`/`add`/`subtract`/`intersect`). |
| `select_by_color` | Magic wand: select every pixel matching a colour. |
| `modify_selection` | Grow, shrink, or outline the current selection. |
| `invert_selection` · `deselect` | Swap selected for unselected / clear it. |
| `get_selection` | Report whether there is a selection and what it covers. |

A selection is not stored in the `.aseprite` file, and every call here is its own Aseprite
process, so it is kept in a `.msk` sidecar beside the sprite and loaded again on the next
call. It scopes every later edit until `deselect`, which is how an image editor behaves,
and every result that touched pixels reports `selection_applied`.

"Scopes every later edit" is now enforced rather than asserted. The mask is consulted in
one function that every write goes through, and a test holds each write path to it
separately, asserting the pixels outside the selection rather than a count. That is there
because nine of them used to bypass it: the anti-aliased coverage write, the flood fill,
every per-pixel effect pass, `mirror_layer` and the batch runner's replace op all edited
the whole layer while the result still said `selection_applied: true`. A count can be
satisfied by a tool that wrote the right number of pixels in the wrong places.

### Slices (named regions / 9-patch)
| Tool | Description |
| --- | --- |
| `add_slice` · `set_slice` · `remove_slice` · `list_slices` | Manage slices with optional 9-patch center, pivot, colour, and data. |

### Effects & colour adjustments
| Tool | Description |
| --- | --- |
| `fill_gradient` | Linear/radial gradient, multi-stop, optional Bayer dithering. |
| `fill_checkerboard` | Two-colour checkerboard pattern. |
| `add_outline` | Pixel outline around art (outside/inside, 4/8-connectivity, thickness). With a light angle the weight **tapers** across the terminator, 2 then 1 then 0 over a band of edge, instead of switching per pixel and breaking the keyline into scraps. |
| `add_drop_shadow` | Hard drop shadow on a new layer beneath the art, inside the art's group when it has one ([where effect layers go](docs/TOOL_NOTES.md#effect-layers-where-they-go)). |
| `cast_shadow` | A shadow on the ground, away from the light and foreshortened by its height, built of ramp steps and clipped to the surface it falls on. The effect layer goes directly below its subject, inside the subject's group when it has one, so hiding the group hides the effect ([where effect layers go](docs/TOOL_NOTES.md#effect-layers-where-they-go)). A later frame reuses the layer; one that has been moved away is refused with the fix named. |
| `glow` | A halo of several rings, each a step further down a ramp, optionally dithered at the outer edge. Its own layer, so deleting it removes the effect, and one cel a frame, so one layer carries an animated one. The effect layer goes directly below its subject, inside the subject's group when it has one, so hiding the group hides the effect ([where effect layers go](docs/TOOL_NOTES.md#effect-layers-where-they-go)); a misplaced one is refused with the fix named. |
| `replace_color` | Swap a colour (with per-channel tolerance). |
| `remove_stray_pixels` | Replace pixels with no neighbour of their own colour in any of the eight directions by the colour around them: the dirt a shading pass leaves, without touching a dither or introducing a colour. |
| `normalize_edge_runs` | Even out the run lengths along a silhouette's diagonals, which is the wander that reads as programmer art. Merges a stray one-row run into its neighbour and reports the jagged-corner count before and after; it only ever adds a pixel, so the extent cannot move, and it declines a 1:1 diagonal, a spike, a notch or a hairline by name. |
| `invert_colors` | Invert RGB (alpha preserved). |
| `adjust_brightness_contrast` · `adjust_hue_saturation` · `desaturate` | Colour grading. |
| `apply_color_curve` | Remap every tone through a curve, all three channels or one. Brightness moves every tone alike and contrast pivots them around the middle; a curve lifts the shadows while the highlights stay put. It cannot add a colour or any transparency, so it is safe on finished art. |

### Text
| Tool | Description |
| --- | --- |
| `draw_text` | Render text (built-in bitmap font or a TrueType file) as crisp pixels. |

### Tilemaps
| Tool | Description |
| --- | --- |
| `create_tilemap_layer` | Create a tilemap layer with a tile size + empty grid. |
| `add_tile` · `fill_tile` · `paint_tile_pixels` | Define/draw the tileset artwork. |
| `set_tile` · `set_tiles` · `fill_tilemap` | Place tiles on the grid. |
| `get_tilemap` | Read the grid of tile indices. |
| `get_tileset` | See the tiles as one PNG strip in index order, with tile size and count. |

### Image stamping
| Tool | Description |
| --- | --- |
| `stamp_file` | Composite another image/sprite file onto a layer (opacity, blend mode). |
| `draw_image_base64` | Composite an inline base64 image onto a layer. |

### Palette
| Tool | Description |
| --- | --- |
| `get_palette` · `set_palette` | Read / replace the whole palette. |
| `set_palette_color` · `add_palette_color` · `resize_palette` | Edit individual entries / size. |
| `load_palette` | Load a palette from `.gpl`/`.pal`/`.png`/`.aseprite`. |
| `set_transparent_color` | Set the transparent index (indexed sprites). |
| `extract_palette` | Collect the unique colours used in a sprite/image. |
| `sort_palette` | Sort by hue/luminance/saturation/value (remaps indexed pixels). |
| `quantize_palette` | Derive a palette from the artwork itself, reduced to at most N colours. |
| `list_palette_usage` | Which palette indices the art actually draws with, as runs of consecutive entries, so the run worth cycling is visible before you cycle it. Indexed sprites only, because an RGB pixel carries no index. |
| `cycle_palette` | Animate an indexed sprite by rotating a run of palette indices across new frames, the classic palette-cycling effect for water, fire and glows. Aseprite's Lua API exposes no per-frame palette, so the rotation is applied to the pixels' own indices and the result says so (`method: "pixel_remap"`). |
| `generate_ramp` | Build a hue-shifted shading ramp from a base colour. Says how many steps came back distinct, since lightness clamps at both ends. `sat_curve` and `easing` are explained [in the tool notes](docs/TOOL_NOTES.md#generate_ramp-sat_curve-and-easing). |
| `ramp_between` | Build a ramp from its two ends, the cool shadow and the warm highlight, interpolated in Oklab so the middle is a blend rather than a hue rotation. |
| `ramp_from_art` | Recover the ramp a sprite is already painted with, ordered dark to light, with the share of the art each step covers. |

Palette cycling is the one animation technique here that moves no pixels: rotate a run of
indices and water flows, lava creeps, a portal turns. `list_palette_usage` is the step
before it, because the run worth cycling is a property of the art rather than of the
palette: an index the drawing never uses contributes nothing, and a run of two is a flicker
rather than a flow. One measured limitation shapes the tool: **Aseprite's Lua API exposes
no per-frame palette**, so the rotation is applied to the pixels' own indices instead and
the result says which it did (`method: "pixel_remap"`). On an indexed sprite the two are
the same picture, and the move is exact because it never resolves a colour to a nearest
entry.

### Transform & export
| Tool | Description |
| --- | --- |
| `flip_sprite` · `rotate_sprite` | Flip (h/v) / rotate (90/180/270) the whole sprite. |
| `export_png` | Export one frame as a flattened PNG (scaled). |
| `export_gif` | Export the animation as an animated GIF. |
| `export_tag_gif` | Export only a named tag's frames as a GIF. |
| `export_spritesheet` | Pack frames into a sheet (+ JSON metadata; layer/tag filters & splits). |
| `export_spritesheet_packed` | Pack frames with extrude (the one-pixel border that stops texture bleeding in a game engine), merged duplicates and trim. |
| `export_frames` | Export each frame to its own file (`{frame}` pattern). |
| `export_layer` · `export_layers` | Export one layer / each layer to separate files. |
| `export_tags` | Export each animation tag's frames to separate files. |
| `export_onion_skin` | Render a frame with neighbouring frames ghosted behind it. |
| `export_motion_trail` | Every frame of a motion in one image, oldest faintest, so arcs and spacing can be judged at a glance. |
| `import_image` | Build an editable `.aseprite` from a flat image. |
| `import_spritesheet` | Slice a sprite sheet image into frames, one per cell: a strip, a column or a grid. |

#### Export patterns

`export_frames`, `export_layers` and `export_tags` take a pattern such as
`anim/{tag}_{frame}.png`. The server expands it itself into the full list of file names
before anything is written, checks every one against the workspace and the no-clobber rule
(`overwrite=True` replaces existing files), has Aseprite render exactly those files into a
private folder, puts each one in place itself, and returns them as `files` with a `count`. At most 10,000 files are written per call, and two items that would
share a file are refused, naming both. Only these placeholders are accepted; anything else,
including `{slice}`, offsets such as `{frame+1}`, `{path}` and `{fullname}`, is refused.

- `{frame}`: The frame number from 0. `{frame1}` counts from 1 and `{frame001}` from 1 padded to three digits: the digits are the first number and their count the width. In an export split by tag it is the frame's place in the tag.
- `{tagframe}`: The frame's place in its tag, with the same digits rule. Splits the export by tag.
- `{duration}`: The frame's duration in milliseconds.
- `{layer}`: The layer's name. Splits the export by layer: every visible layer, groups included; `include_hidden=True` on `export_layers` also exports hidden ones.
- `{group}`: The group the layer is in, empty at the top level (for a group layer, the group it is in, not its own name).
- `{tag}`, `{innertag}`, `{outertag}`: The tag being exported. Splits the export by tag; a frame outside every tag is not exported, and a split by tag on a sprite with no tags is refused.
- `{title}`, `{name}`, `{extension}`: The source file's name without extension, its full name, and its extension.

With no frame placeholder, an item of more than one frame gets its number, counted from 1,
before the extension: `{layer}.png` on four frames is `body1.png` to `body4.png`. A layer,
tag or group name that contains a path separator, a brace or a NUL, or is `.` or `..`, is
refused when it would be part of a name; on Windows so is a pattern or name holding one of
`"<>|?*` or a control character. Nothing is created on disk until every check has passed.
If the render fails or times out, nothing is put in place and the destination is as it was.
A target that appears while the export runs is refused, not replaced. If putting the files
in place fails, `overwrite=False` removes what it had placed (and names any file it could
not remove) and `overwrite=True` stops and lists the files written and the files missing.
Folders the call created that are still empty are removed. Two names that are one file on
disk (a case or short-name difference) are refused, naming both. The files are rendered in
a private folder in the system's temporary folder, outside the workspace; an export is
refused if that temporary folder (`TMP` and `TEMP`, or `TMPDIR` on macOS and Linux) is
inside the workspace, however it is reached (for example `TMP`, `TEMP` or `TMPDIR` set to a
folder in it), so set it outside; a workspace that is a drive root or a home folder
contains the usual temporary folder and is refused until it is set. A workspace inside the
temporary folder is fine. Without `overwrite` an export is all or nothing: if another
program deletes or replaces any file it has placed before it finishes, every file placed is
removed again and the error names the cause. If the studio's reserved folder is a link to
the workspace or a folder above it, every path is refused until the link is removed. While an export runs other programs can still read the files
already placed; on Windows the destination folder and the folders above it cannot be
renamed or deleted until it finishes, and a placed file that another program deletes,
moves or replaces before then fails the export, naming it.

### Minecraft resource packs
| Tool | Description |
| --- | --- |
| `export_minecraft_texture` | Export a sprite into a resource pack at its correct texture path. |
| `validate_minecraft_texture` | Check a sprite against Minecraft's texture rules before it ships. |
| `write_pack_mcmeta` | Write `pack.mcmeta`, the file that makes a directory a resource pack. |
| `write_texture_mcmeta` | Write the `<texture>.png.mcmeta` sidecar for an animated texture. |

### Reference / rotoscope
| Tool | Description |
| --- | --- |
| `add_reference_layer` | Add a dimmed, locked layer holding a reference image to trace over. |
| `import_reference_sequence` | Import a sequence of images as per-frame references (rotoscoping). |

### Batch operations
| Tool | Description |
| --- | --- |
| `apply_operations` | Apply many edits to one sprite atomically in a single process (`dry_run` to validate only). See [Batch operations](#batch-operations). |

### GUI companion mode
| Tool | Description |
| --- | --- |
| `open_in_editor` | Open a sprite in the live Aseprite GUI window (non-blocking) to watch edits. |
| `gui_available` | Report whether the Aseprite GUI can be launched. |

### Health & self-test
| Tool | Description |
| --- | --- |
| `health_check` | Self-test: Aseprite found?, version, workspace, tool count, and a real create+export round-trip. |

---

## Live viewing (GUI companion mode)

The server edits files **headlessly**, but you can watch the work in the real Aseprite
window. Call `open_in_editor("sprite.aseprite")` and Aseprite opens it in a normal,
non-blocking window. As the agent keeps saving edits with the other tools, Aseprite
detects the on-disk change and offers to reload (or reloads automatically, depending on
your Aseprite preferences), so edits appear without re-opening.

**What this is and isn't:** Aseprite's Lua scripting sandbox has no networking or timers,
so the server can't *stream* a live canvas into the GUI frame-by-frame. The companion view
above (open once → headless edits → Aseprite reloads) is the robust, supported workflow.
The agent's own "eyes" remain `render_preview`, which returns a PNG it can inspect directly.

---

## Example agent workflow

> "Make me a 32×32 walking-slime animation."

1. `create_sprite("slime.aseprite", 32, 32, "rgb")`
2. `fill_layer` the background, `add_layer("slime.aseprite", "slime")`, draw the body
   with `draw_ellipse`/`fill_area`/`draw_pixels`.
3. `add_frame("slime.aseprite", copy_from=1)` a couple of times; nudge the body with
   `set_cel_position` to create a bounce.
4. `set_all_frame_durations("slime.aseprite", 120)` and
   `add_tag("slime.aseprite", "walk", 1, 3, "pingpong")`.
5. `render_preview` to check it, iterate, then
   `export_gif("slime.aseprite", "walk.gif", scale=8)`. Pass `loop=False` for a
   one-shot: an attack or a death is not a cycle, and a GIF declares that in its own
   metadata rather than in a caption.

---

## How it works

```
client (any MCP client) ──MCP──> aseprite-mcp (MCPServer, Python)
                              │  builds a Lua body + ARG table
                              ▼
                         luagen.assemble_script  ──>  temp .lua
                              │   (prelude: JSON encoder, colour/pixel
                              │    helpers, drawing primitives, info)
                              ▼
                  Aseprite.exe -b --script temp.lua
                              │  prints  @@ASEMCP:<nonce>@@<json>  (or @@ASEMCP_ERR:<nonce>@@...)
                              ▼
                         runner parses the sentinel  ──>  dict back to the client
```

Drawing primitives (line, rectangle, ellipse, flood fill) are implemented deterministically
in Lua and operate on a full-canvas copy of the target cel, so coordinates are always in
sprite space and results are identical across runs. Exports use the Aseprite CLI's native
flags (`--sheet`, `--scale`, `--data`, …).

Each run gets a fresh random token (the `<nonce>` above, 16 hex digits), so a layer name or
filename that looks like a result line cannot pass as one. The runner accepts exactly one
result line carrying that token and refuses a run that printed more. If Aseprite printed
none, it reports what Aseprite wrote to stderr instead. Lua errors come back with the
temporary script's path and line number removed. The legacy names `@@ASEMCP@@` and `@@ASEMCP_ERR@@`
in `core/luagen.py` are kept for imports and no longer frame real output.
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md#the-result-protocol) has the details.

### Project layout

```
src/aseprite_mcp/
  app.py          MCPServer instance, tool classification, portable schemas
  server.py       imports every tool module, picks the transport, main()
  core/           config (locate Aseprite, workspace, path sandbox), paths (output
                  paths + the no-clobber check), limits, errors, models, luagen
                  (Python->Lua + the shared PRELUDE), runner (run_lua / run_cli,
                  sentinel parsing), oplib (the batch op registry), manifest,
                  validation, asset_spec, minecraft, engines/ and slice_metadata
                  (engine export formats), ramps, indexed and lighting (colour
                  and light arithmetic), quality and spritediff (the measurements),
                  loopcheck, timing, frameops, motion and inbetween (animation maths)
  tools/          one module per domain: sprite, inspect, layers, frames, tags,
                  cels, animation, drawing, brushes, shading, selection, effects,
                  text, tilemap, image, palette, slices, transform, export,
                  export_presets, minecraft, reference, workflow, asset_spec,
                  batch, gui, health (+ common.py)
  studio/         Aseprite Studio (beta), the desktop app: toolbox (the tools, for
                  the Messages API), agent (the conversation loop), checkpoints
                  (undo), keys (the keychain), project (the saved conversation),
                  web (the loopback server), window (the app window) and static/
                  (the page and its pixel editor)
docs/TOOLS.md     full auto-generated tool reference, every registered tool
docs/STUDIO.md    running the studio, what it costs, and how it is secured
docs/CLIENTS.md   per-client setup, transports, and what to do when a client
                  mangles arguments
scripts/          gen_tool_docs.py (regenerates docs/TOOLS.md), quality_report.py,
                  release_gate.py, showcase/ (regenerates the images above)
tests/            pytest suite: the pure tests always run, the rest need
                  --run-aseprite
```

## Security

This server hands an AI agent a **file capability**, so access is scoped by default:

- **Workspace-sandboxed paths.** Relative filenames resolve under
  `ASEPRITE_MCP_WORKSPACE`, which defaults to `<repo>/workspace` from a source checkout
  and to a per-user data directory from an installed package, never to a path inside the
  Python installation. Absolute paths and paths that escape the workspace via `..` (or a
  symlink that points outside it) are **rejected** unless you set
  `ASEPRITE_MCP_ALLOW_ABSOLUTE=1`.
- **No-clobber by default.** Every output-writing tool (`create_sprite`, `save_sprite_as`,
  `import_image`, `import_spritesheet`, all `export_*`, `export_game_asset_bundle`) refuses to overwrite an
  existing file; pass `overwrite=True` to replace it on purpose. Multi-file exports
  validate every target up front, so they fail before writing anything if any target
  already exists. Pattern exports (`frames/walk_{frame}.png`) are expanded by the server,
  rendered into a private folder and put in place file by file, so a target that appears
  while they run is refused too.
- **Bounded work per call.** A single call cannot exhaust the host: batch op-lists and
  pixel/tile/colour lists are capped, canvases are capped at 16384px per axis **and**
  16,777,216 pixels of area (so two individually-legal axes can't add up to gigabytes),
  inline base64 images at 32 MB, and text rasterization is budgeted while it renders.
  An outside image whose header declares more than the canvas caps is refused before it
  is opened, an export's `scale` and a sheet's `padding` are held so the rendered image
  stays inside them, and `render_preview` fits a large sprite to 2048 px.
  `ASEPRITE_MCP_TIMEOUT` is clamped to 1-3600s so it can't be set to something that
  disables the timeout.
- **No shell, no injection.** Aseprite is invoked with list-form arguments (never a
  shell), and every user value is passed into generated Lua through an escaped `ARG`
  table: user input is never concatenated into Lua source.
- **Bring your own Aseprite.** The server only runs the Aseprite binary you point it at.

Run `health_check` to confirm the configuration (Aseprite path, workspace, sandbox state).

## Notes & limitations

- **Each call is its own process.** A tool call that uses Aseprite is an independent
  headless run, so in-memory state (undo history, the "active" sprite) does **not** carry over, and
  operations take explicit coordinates rather than relying on what was open. The one piece
  of editor state that does survive is the selection: the selection tools keep it in a
  `.msk` sidecar beside the sprite and reload it on the next call, so it scopes later edits
  and `deselect` is a real step rather than a formality. A future **live-GUI mode** can
  layer on top of this without changing the tool API.
  [`docs/HEADLESS.md`](docs/HEADLESS.md) records what else batch mode takes away, which
  parts of the Aseprite API are unusable or unsafe under it, and why several tools are
  shaped the way they are.
- Use a `.aseprite`/`.ase` extension to keep layers, frames, and tags editable. Saving to
  `.png`/`.gif` flattens.
- `get_pixels` is capped at 4096 px (e.g. 64×64) per call; read in tiles for larger areas.
- Anti-aliasing (`antialias=True`) only applies to RGB sprites; it's ignored on
  indexed/gray. Tilemaps and reference layers need a 1.3-series Aseprite (tested on 1.3.18.6).
- **Grayscale sprites.** A colour drawn on one becomes the grey Aseprite's own
  `set_color_mode("gray")` would give it, so drawing and converting agree, and
  `desaturate` reaches the same grey. Green carries most of the light and blue almost
  none, so a colour's grey is not the average of its channels: pure red, green and blue
  are three different tones, not one.
- **Indexed sprites and the Background.** On an ordinary layer the transparent palette
  index means "no pixel". On a Background Aseprite draws it as a colour, and so do
  `get_pixels`, `assess_sprite`, `diff_sprites`, the palette tools, `trim_sprite`,
  `set_color_mode`'s conversion check, the drawing tools, and every effect and shading
  tool that reads the layer it is about to write (`replace_color`, the filters, the
  shading masks, `remove_stray_pixels`, `normalize_edge_runs`, `fill_gradient` with
  `respect_alpha`). The same scene behaves the same as an RGB or an indexed Background.
  `add_outline` refuses a Background of either kind, since nothing on one is empty.
- **Fills start from Aseprite's factory colours.** Where a Background gains pixels
  (`convert_layer_to_background`, or growing its canvas with `resize_canvas` or
  `crop_sprite`) they are black, or the transparent index on an indexed sprite, whatever
  the editor's colour bar holds. A headless run used to inherit that colour bar.

## Troubleshooting

- **"Could not locate Aseprite."** Set `ASEPRITE_PATH` to the full executable path. The
  message lists what was searched: `aseprite` and `Aseprite` on `PATH`, then each install
  location checked for the platform you are running on (and no other platform's), and an
  example path for that platform. It says whether `ASEPRITE_PATH` was unset or set but
  empty. Install Aseprite in one of the listed places, or set the variable to where it is.
  The locations, and which Aseprite documents, are in
  [the tool notes](docs/TOOL_NOTES.md#finding-aseprite-the-locations-checked).
- **Nothing happens / permission denied on save.** Ensure the workspace path is writable.
  Relative filenames go under `ASEPRITE_MCP_WORKSPACE`; `health_check` reports the
  directory files are actually landing in.
- **Timeouts** on big operations: raise `ASEPRITE_MCP_TIMEOUT` (seconds).
- **A brace in the temporary folder.** Aseprite reads braces as placeholders, so a `TMP` or
  `TEMP` such as `C:\{work}\tmp` cannot hold the files handed to it (previews, stamps,
  the health check). The server makes a private folder named `asemcp_scratch_` and some
  letters inside the first standard temporary folder that has no brace and can be written
  to (`%LOCALAPPDATA%\Temp`, the Windows folder's `Temp`, `C:\Temp`; `/tmp`, `/var/tmp`
  elsewhere) and keeps its scratch files there, removing the folder and what is in it when
  the server exits (issue 328: each start that fell back used to leave one behind). If there is none, the error names the
  temporary folder and says to set `TMP` and `TEMP` (`TMPDIR` on macOS and Linux) to a path
  without a brace.
- **A tool errors with a Lua message.** The message comes from Aseprite, with the temporary
  script's path and line number removed; it usually names the bad argument (e.g. a missing layer/frame).
- **Editor tests will not run.** The Aseprite-driving tests are opt-in: run
  `uv run --locked pytest --run-aseprite`. If no Aseprite is found, that command stops with
  an error instead of skipping, so set `ASEPRITE_PATH` and run it again.
  The message begins `ERROR: --run-aseprite was given but Aseprite was not found:` and
  then says why, for example that `ASEPRITE_PATH` points at a file that does not exist.
  The exit code is 4.

Client-side problems (sprites landing in a venv directory, a text-only model that cannot
see `render_preview`, the Windows lock on `.venv\Scripts\aseprite-mcp.exe` that blocks
`uv sync`, a server that never appears) are covered in
[`docs/CLIENTS.md`](docs/CLIENTS.md#5-troubleshooting).

## Development

```bash
uv run --locked pytest                              # pure-Python tests (no Aseprite needed)
uv run --locked pytest --run-aseprite               # plus the integration and golden tests
uv run --locked aseprite-mcp                        # run the server over stdio (manual debugging)
uv run --locked python scripts/gen_tool_docs.py     # regenerate docs/TOOLS.md
python scripts/check_docs.py                        # links, anchors and drift in these docs
```

See [CONTRIBUTING.md](CONTRIBUTING.md) to make a first change, and
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for the architecture and how to add a tool.
[CHANGELOG.md](CHANGELOG.md) has the release notes.

## Contributing

There are three ways in, and the first needs no code. This is a volunteer project with no
budget: there are no bounties or paid tasks, and
[CONTRIBUTING.md](CONTRIBUTING.md#this-is-a-volunteer-project) says so in full.

- **You use Aseprite.** Try the server on a sprite from your own work. If a tool gives the
  wrong result or setup gets stuck, file a
  [bug report](https://github.com/MalloyTheDev/aseprite-mcp/issues/new?template=bug_report.yml)
  with what you asked for, what came out and a preview image. The
  [walkthrough](docs/WALKTHROUGH.md) shows how to check a tool for yourself.
- **You write Python.** A first change can be checked on your own machine without Aseprite.
  [CONTRIBUTING.md](CONTRIBUTING.md) takes you from a fork to a pull request, and the
  [good first issue](https://github.com/MalloyTheDev/aseprite-mcp/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
  and [help wanted](https://github.com/MalloyTheDev/aseprite-mcp/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22)
  labels mark places to start.
- **You want to work on the engine, the tooling or the client integrations.** Start with the
  [development guide](docs/DEVELOPMENT.md) and [headless Aseprite notes](docs/HEADLESS.md).

## License

[MIT](LICENSE) © Brendan Malloy.

## Disclaimer

This is an independent, unofficial project and is **not affiliated with or endorsed by**
Aseprite or Igara Studio S.A. "Aseprite" is a trademark of its respective owner. You need
your own licensed copy of Aseprite for this server to function.
