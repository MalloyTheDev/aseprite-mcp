# Development guide

For the path from choosing an issue to opening a pull request, see [Contributing](../CONTRIBUTING.md).
For a hands-on first look at how one tool runs, see the [walkthrough](WALKTHROUGH.md).

## Where changes go

| Area | What it owns |
| --- | --- |
| [`tools/`](../src/aseprite_mcp/tools/) | MCP tool signatures, docstrings, and adapters that call the core or the editor |
| [`core/`](../src/aseprite_mcp/core/) | Pixel-art algorithms, animation, validation, workspace paths, Lua generation, and Aseprite process execution |
| [`app.py`](../src/aseprite_mcp/app.py) and [`server.py`](../src/aseprite_mcp/server.py) | MCP registration, portable schemas, error handling, and the server entry point |
| [`tests/`](../tests/) | Python tests, editor-backed integration tests, and golden outputs |
| [`gen_tool_docs.py`](../scripts/gen_tool_docs.py) | The script that generates [`TOOLS.md`](TOOLS.md) from registered tools |
| [`check_docs.py`](../scripts/check_docs.py) | The check that the Markdown docs have no broken links, anchors or stale claims |

Tool modules may import `core/`. Keep the core independent of the tool modules and
the MCP SDK. That lets Python tests exercise the algorithms directly. The import test
checks every core module in a clean interpreter, including its indirect imports.
[Core import test](../tests/test_imports.py)

For Lua-backed tools, `run_lua()` passes the tool's arguments into the Lua `ARG`
table. `assemble_script()` adds the shared prelude and the runner reads the tagged
result from the Aseprite process. Native CLI exports use `run_cli()`. A tool may run
entirely in Python, invoke Aseprite once, or use separate calls to read and write a
sprite. [Lua generator](../src/aseprite_mcp/core/luagen.py) and [runner](../src/aseprite_mcp/core/runner.py)

### What a tool call launches

A tool call does not always start Aseprite, and when it does it does not always save the
sprite. Classified over the registered tools on `main` by following each one to the runner,
they fall into these classes (a tool that is refused by a check before it reaches the
editor launches nothing, whatever its class):

| Class | Tools | Launches | Writes |
| --- | --- | --- | --- |
| Never launch Aseprite | `deselect`, `gui_available`, `list_sprites`, `plan_asset_spec`, `validate_asset_spec`, `write_pack_mcmeta`, `write_texture_mcmeta` | none | their own files, or nothing |
| Launch read-only | `assess_sprite`, `diff_sprites`, `get_cel`, `get_palette`, `get_pixels`, `get_properties`, `get_selection`, `get_sprite_info`, `get_tilemap`, `health_check`, `list_palette_usage`, `list_slices`, `render_preview`, `validate_asset_against_spec`, `validate_loop`, `validate_minecraft_texture`, `validate_sprite_for_game_export` | at least one | nothing the caller owns |
| Exports | every `export_*` tool: `export_frames`, `export_game_asset_bundle`, `export_gif`, `export_godot_spriteframes`, `export_layer`, `export_layers`, `export_minecraft_texture`, `export_motion_trail`, `export_onion_skin`, `export_png`, `export_slice_metadata`, `export_spritesheet`, `export_spritesheet_packed`, `export_tag_gif`, `export_tags` | at least one | other files; the source sprite is untouched |
| Selection | `select_by_color`, `select_region`, `modify_selection`, `invert_selection` | at least one | only the `.msk` sidecar beside the sprite |
| Editor window | `open_in_editor` | starts the GUI and does not wait for it | nothing |
| Everything else | the remaining tools, which is most of them | at least one | open the sprite, edit it, and save it in place |

Three tools change class with their arguments. `generate_ramp` and `ramp_between` launch
Aseprite only when `apply` is not `"none"`. `apply_operations(dry_run=True)` launches
nothing. To check a tool yourself, wrap `aseprite_mcp.core.runner._run_bounded` with a
counter, as the [walkthrough](WALKTHROUGH.md#part-2-a-tool-that-edits-a-sprite-flip_sprite)
does. The classes are not asserted by a test, so a new tool needs a line here only if it
does not fit one of them.

### The result protocol

A Lua-backed tool body sets a global `RESULT` table. The harness that `assemble_script()`
wraps around it runs the body inside `pcall` and prints exactly one line to stdout:

```text
@@ASEMCP:<16 hex digits>@@<json>
@@ASEMCP_ERR:<16 hex digits>@@<json-encoded message>
```

The first is a result and the second a failure. The 16 hex digits are a fresh nonce made
by `new_nonce()` for each run ([`core/luagen.py`](../src/aseprite_mcp/core/luagen.py),
`result_prefix` and `error_prefix`). The nonce exists so that user-supplied text that
reaches stdout, such as a layer name, cannot pass for the protocol: the payload is
serialised before the nonce is chosen and never appears in the script's input.

The runner ([`core/runner.py`](../src/aseprite_mcp/core/runner.py), `_parse_result`) reads
stdout like this:

- It looks only for lines that begin with this run's own prefixes. More than one result
  line, more than one error line, or one of each is refused with a `LuaToolError` rather
  than guessing which to trust.
- An error line is decoded as JSON and raised as a `LuaToolError`. The temporary script's
  path and line number are stripped from the message (`strip_script_location`), because
  they name a file that no longer exists and leak the host's temp directory.
- With no sentinel at all (a Lua compile error, for example, where the harness never
  ran), the error is whatever Aseprite wrote to stderr, or to stdout if stderr is empty,
  again with the script location stripped.
- A result that is not a JSON object is refused. An empty Lua table, which JSON cannot
  tell from an empty list, is normalised to `{}`.
- Native CLI exports go through `run_cli()` instead and have no sentinel. It treats any
  text on stderr as a failure even when the exit code is 0, because Aseprite exits 0 for
  arguments it rejected.

The older names `@@ASEMCP@@` and `@@ASEMCP_ERR@@` are legacy constants in `luagen.py`,
kept so that code importing them still works. They no longer frame real output.

## Adding or changing a tool

1. Start with the existing module for the operation under `src/aseprite_mcp/tools/`.
   Put reusable geometry, colour, timing, and validation logic in the core.
2. Add or update the `@mcp.tool()` function. Its docstring goes into the tool
   description, so explain the arguments, defaults, result, and any important limits.
   Import new tool modules in [`server.py`](../src/aseprite_mcp/server.py) to register them.
   Two groups register differently, so edit the source, not the registered text:
   nine drawing tools (`draw_pixels`, `draw_pixel_map`, `draw_line`, `draw_polyline`,
   `draw_curve`, `draw_rectangle`, `draw_ellipse`, `draw_ellipse_in_box`, `fill_area`) are
   decorated with `_geometry_tool`, which appends the shared coordinate note to the
   docstring at import ([`tools/drawing.py`](../src/aseprite_mcp/tools/drawing.py), `_geometry_tool`),
   and `apply_operations` has the list of operations appended to its docstring when
   [`tools/batch.py`](../src/aseprite_mcp/tools/batch.py) is imported. What a client sees
   for those is the composed text.
3. For editor changes, check the capabilities of the scripting API in batch mode.
   Reuse the shared prelude and existing drawing helpers, including the `_OPEN`/`_CLOSE`
   harness where appropriate. [Headless API notes](HEADLESS.md) and [drawing tools](../src/aseprite_mcp/tools/drawing.py)
4. Add a focused test. Put arithmetic and input validation in tests that run without
   Aseprite. Use the editor-backed suite for behaviour that depends on a real sprite,
   including the exact pixels, frame or layer metadata, and exported files.
5. When a tool description, signature, or registry entry changes, regenerate the reference
   with the command below and include the diff of `docs/TOOLS.md`. When the file is stale,
   the check form names the tool whose text drifted (here `draw_line`), then prints a
   diff of up to 40 lines and the command to run:

   ```text
   docs/TOOLS.md is OUT OF DATE.
     changed (1): draw_line
   Regenerate it with: uv run --locked python scripts/gen_tool_docs.py
   ```

```bash
uv run --locked python scripts/gen_tool_docs.py
uv run --locked python scripts/gen_tool_docs.py --check
```

### Tool conventions

- Frame numbers are 1-based. Palette indices are 0-based.
- A `layer` argument is nothing (the top layer), a number (a top-level index), a name or a
  stack-path address such as `#2` or `#3/1`, all resolved by `find_layer` in
  [`luagen.py`](../src/aseprite_mcp/core/luagen.py); see
  [The `layer` argument](../README.md#the-layer-argument). A name several layers share is
  refused with their addresses, so never take "the first match" of a name in a new tool.
  The exports hand a name to Aseprite's command line and select by name only.
- Use `parse_color` for colour strings, `resolve_path` for workspace-relative
  filenames, and `lua_path` for paths passed to Lua. [Shared tool helpers](../src/aseprite_mcp/tools/common.py)
- Keep each MCP argument's advertised wire type concrete. Optional arguments still
  need one wire type. When a tool can accept a second input shape, the existing
  Pydantic `BeforeValidator` pattern can normalize it before validation.
  [Schema tests](../tests/test_schema_portability.py)
- Use the typed exceptions at tool boundaries. Use `ValidationFailed` for
  rejected input and the existing workspace, Lua, CLI, export, and timeout errors
  for their respective failures. These inherit from `AsepriteMCPError`, also
  available as `AsepriteError`. [Error types](../src/aseprite_mcp/core/errors.py)
- A pattern export (`export_frames`, `export_layers`, `export_tags`) does not let Aseprite
  write the final paths. `paths.staging()` in
  [`core/paths.py`](../src/aseprite_mcp/core/paths.py) makes a private folder for the call
  with `tempfile.mkdtemp` in `paths.scratch_folder()`, outside the workspace; the script
  renders there under numbered names; `paths.verify_staging()` checks afterwards that the
  folder is the one made and holds exactly the expected ordinary single-name files; and
  [`core/placement.py`](../src/aseprite_mcp/core/placement.py) copies each file to its
  target: an exclusive create that does not follow links for `overwrite=False`, a copy to
  an exclusive temporary name in the destination folder and `os.replace` for
  `overwrite=True`, with the destination folder checked by `realpath` before and after each
  file and, where `os.open` takes a directory descriptor (Linux, macOS), held open so the
  operations are relative to it. It also catches two names that are one file by
  `paths.file_stamp` (below) and removes what a no-clobber call placed when a later file fails.
  `paths.file_stamp()` is what tells one file from another that took its place: the file ID
  on Windows, and (device, inode, inode change time, size) on POSIX, because a freed inode is
  reused at once (measured on ext4: the same inode 200 times in 200, and a different change
  time 200 times in 200). The stamp is taken after this call's last change to the file,
  since a rename moves the change time. Descriptors are used where `paths.folder_descriptors()` is true (Linux and macOS), decided
  once at import from CPython's `supports_dir_fd`, `supports_fd` and
  `supports_follow_symlinks`, with `os.rename` standing for `os.replace`, which CPython never
  lists. On POSIX the staging folder is held open after
  `verify_staging` and the staged files are read through it. Nothing is fsynced. `placement.py` uses no Aseprite, so
  [`tests/test_placement.py`](../tests/test_placement.py) runs in the pure tier, with the
  directory-descriptor cases running only where the platform has them. The export tests
  redirect staging by monkeypatching `paths.scratch_folder` to a folder under `tmp_path`;
  the tests for a temporary folder that is a link or lies inside the workspace go through
  the real `tempfile` lookup (`TMP`, `TEMP`, `TMPDIR`).
  [`tests/data/pattern_export_sha256.json`](../tests/data/pattern_export_sha256.json) pins
  the SHA-256 of every file a fixture set of exports writes, measured before the exports
  were staged, and `test_staged_exports_write_the_bytes_the_unstaged_path_wrote` (editor
  tier) compares against it. The bytes are Aseprite's, so the test is skipped under any
  Aseprite version other than the one the file names (`aseprite`: 1.3.18.7); re-measure
  and re-pin when the supported version changes.
- Workflow tools return `workflow_manifest.v1`. Use `workflow_manifest` and the
  existing file, export, and sprite helpers for that result. [Manifest helpers](../src/aseprite_mcp/core/manifest.py)

## Local editor setup

The editor-backed suite was developed and tested on Aseprite 1.3.18.6. Other versions are
not tested. If detection misses your installation, set `ASEPRITE_PATH` to the full
executable path in the shell you test from. Detection order is `ASEPRITE_PATH` (a wrong
value is an error, with no fallback; an empty one counts as unset), then `aseprite` and
`Aseprite` on `PATH`, then the install locations for the running platform only. When none is
found the error lists what was searched and gives an example path for the platform.
[`core/config.py`](../src/aseprite_mcp/core/config.py)

Example for a Windows Steam install in PowerShell.

```powershell
$env:ASEPRITE_PATH = "C:\Program Files (x86)\Steam\steamapps\common\Aseprite\Aseprite.exe"
```

Example for a macOS application in `/Applications`.

```bash
export ASEPRITE_PATH="/Applications/Aseprite.app/Contents/MacOS/aseprite"
```

On Linux, use the same `export` syntax with the path to your installed binary. To
test from an MCP client, point it at your working checkout and use a scratch workspace.
Verify the connection with `health_check`. [Client setup](CLIENTS.md#4-verify-it-works)

If Windows reports that `.venv\Scripts\aseprite-mcp.exe` is in use, or `uv` fails with
"os error 32", a client is running the server from that checkout. Stop the client, or run
with `uv run --no-sync ...`, or launch the server from the client as
`python -m aseprite_mcp`. [Windows client troubleshooting](CLIENTS.md#5-troubleshooting)

## Running the tests

```bash
uv run --locked pytest
uv run --locked pytest --run-aseprite -rs
```

The first command runs the pure tier, which needs no Aseprite and is what CI runs. The
second adds the editor tier: the integration and golden tests that drive a real Aseprite.
`-rs` prints the reason for every skip. With `--run-aseprite` and no editor found, pytest
stops with an error instead of skipping the editor tests, so a green run means the editor
tests ran. GitHub CI runs the pure tier on Python 3.10 through 3.14 and prints its summary
line.

A second CI job, `windows pure tests (3.12)` (job id `test-windows`), runs the same pure
tier on `windows-latest`, because the studio's workspace lock uses `msvcrt.locking` on
Windows and `flock` elsewhere and the Linux job never takes the Windows path. It has been
written but has not yet run on GitHub, so treat its first result as unverified. Its check
name is not one of the `test (3.x)` names, so it is not a required check unless branch
protection is changed to require it.

With `--run-aseprite` and no editor, the run stops with exit code 4 and prints:

```text
ERROR: --run-aseprite was given but Aseprite was not found: ASEPRITE_PATH is set to '<path>' but no file exists there.
The editor tier needs a real Aseprite. Set ASEPRITE_PATH to the Aseprite executable (or put `aseprite` on PATH), or leave out --run-aseprite to run the pure tier only.
```

The words after the first colon are the search's own message and vary with the cause. CI
runs `uv run --python <version> pytest`, whose log ends in a single summary line with the
passed and skipped counts, and then a step "Check documentation links" that runs
`uv run --python <version> python scripts/check_docs.py`.

To run one editor test, give its file and name.

```bash
uv run --locked pytest --run-aseprite -rs tests/test_expansion.py::test_tilemap_roundtrip
```

### Registering a test in a tier

Every `tests/test_*.py` has to say which tier it is in. A file that says nothing fails at
setup with an instruction instead of being skipped. There are three ways to say it:

1. Add the filename stem to `PURE_PYTHON_TESTS` in [`tests/conftest.py`](../tests/conftest.py)
   when every test in the file is pure. Add it to `EDITOR_ONLY_TESTS` there when none is.
2. Decorate individual tests with `@pytest.mark.pure` in a file that mixes both kinds.
3. Put `pytestmark = pytest.mark.pure` at the top of the module when every test in it is
   pure and you would rather not touch `conftest.py`. This is what `tests/test_check_docs.py` does.

An undeclared file errors at setup, even in a targeted run, with a message such as:

```text
tests/test_brand_new.py does not say whether it needs Aseprite, so it would be skipped in silence. In tests/conftest.py, add 'test_brand_new' to PURE_PYTHON_TESTS if none of its tests launch the editor, or to EDITOR_ONLY_TESTS if all of them do. If it mixes the two, mark the editor-free tests @pytest.mark.pure instead (or the whole module, with `pytestmark = pytest.mark.pure`).
```

A marker counts whether it is a decorator or `pytestmark = pytest.mark.pure` at module or
class level (the list form included). A file that declares its tier more than once fails
with "declares its tier more than once", so keep exactly one way.

The rule has a second half. Without `--run-aseprite`, the suite points `ASEPRITE_PATH` for
the whole session at a path that does not exist (under the temporary directory, in a folder
named `editor-disabled-without--run-aseprite`), so a test marked pure that launches Aseprite
fails at once on your machine, the way it would on CI:

```text
AsepriteNotFoundError: ASEPRITE_PATH is set to '...editor-disabled-without--run-aseprite\aseprite' but no file exists there.
```

Before this was enforced, such a test passed locally on any machine with an editor
installed and failed only on CI. If a test marked pure fails like this, it needs the
editor, so unmark it.

On a machine without the editor, run a single test to check that it was executed and
not skipped:

```bash
uv run --locked pytest -rs tests/test_ramp_tools.py
```

On Windows, a temporary-directory cleanup message can appear after pytest finishes. The
summary line is what says how many passed, failed or skipped.

## Working on the studio

Aseprite Studio is the desktop app in [`src/aseprite_mcp/studio/`](../src/aseprite_mcp/studio/).
Its user guide is [STUDIO.md](STUDIO.md); this section is for changing it. The MCP server
never imports it, and the Claude SDK it needs is an optional extra:

```bash
uv sync --locked --extra studio
```

### Working on it for free

`scripts/studio_demo.py` starts the real server, page, `Session` and tools against a
scripted stand-in for Claude. It needs no API key and no network, and nothing is sent to
Anthropic, so you can build the interface without spending anything. It does need a real
Aseprite, because the tools drive it, and it exits with a message if there is none.

```bash
uv run --locked --extra studio python scripts/studio_demo.py
uv run --no-sync python scripts/studio_demo.py --browser --port 8765
```

It opens the app window (or the browser, if `pywebview` is missing or you pass
`--browser`); `--no-open` prints the one-time link instead. The scripted model writes some
text, makes one tool call that works and one that the server refuses (an argument the tool
does not have), asks for a preview, says it is done, and starts over for the next message.
The script is the `SCRIPT` list at the top of [`studio_demo.py`](../scripts/studio_demo.py);
change it to show the page something else. The demo uses a throwaway workspace seeded with
two small sprites and deletes it on exit. `--workspace PATH` uses a folder of your own, and
refuses to draw its samples into a folder that already has files in it unless you also pass
`--seed`. Its key store reports no keychain, so it never reads or writes a real one.

### Where things live

| Module | What it owns |
| --- | --- |
| [`agent.py`](../src/aseprite_mcp/studio/agent.py) | `Session`: the hand-written conversation loop, spend cap and its price table, summarising of long conversations (`COMPACT_AT`), events for the page, and `manual`, the door for edits made by hand |
| [`toolbox.py`](../src/aseprite_mcp/studio/toolbox.py) | The registered MCP tools offered to the Messages API and run in this process through `mcp.call_tool`, so validation and refusals are the server's own |
| [`checkpoints.py`](../src/aseprite_mcp/studio/checkpoints.py) | Undo and redo: a file is copied aside once per turn before a tool writes to it, and what undo puts back can be redone; nothing is deleted |
| [`project.py`](../src/aseprite_mcp/studio/project.py) | The saved conversation in `.studio/conversation.json`, the remembered sprite and frame in `.studio/opened.json`, and the desktop shortcut |
| [`keys.py`](../src/aseprite_mcp/studio/keys.py) | Where the API key comes from, the only place it is written (the keychain), the check of a key with Anthropic when it is saved (`check_key`), and the redaction of key-shaped text |
| [`web.py`](../src/aseprite_mcp/studio/web.py) | The page and its HTTP API on loopback only, with the Host check, one-time launch ticket and session token |
| [`split.py`](../src/aseprite_mcp/studio/split.py) | The frame split around one layer, made for `GET /api/split`, which the page asks for while a transform floats (issue 310): the layers below as one picture, the lifted layer alone at full strength (the frame draws it at `opacity`), and each visible layer above that has anything on the frame, up to 8. One read-only Aseprite launch: the other layers are hidden in memory and nothing is saved; the pictures go through a scratch folder that is always deleted. The pictures travel as straight RGBA bytes, deflated, in base64 (`format: "rgba-deflate"`), not PNG, because a PNG decoded into a canvas is premultiplied and would change a partly transparent pixel. The answer is `{exact, opacity, width, height, format, below, own, above: [...], stamp}`, or `{exact: false, why, stamp}` with no pictures; a changed file answers 409 with the new stamp. "Exact" means the pictures put back together with Aseprite's integer normal blend equal the stage's own `/api/preview` render at scale 1, taken from the studio's preview cache when it has it and otherwise rendered in a second launch. Two bounds apply before any launch: the canvas size is read from the file header (`asefile` for `.aseprite` and `.ase`, PIL for png, gif, bmp, jpg, jpeg and tga) and over 65,536 pixels answers `too large`, and an unreadable size answers `size unknown`. A third applies after the render: an answer over 4 MiB is refused. It sits behind the same sign-in check as every other route, writes nothing to the workspace, and goes through the same workspace path rules. The blend the page uses is held to Aseprite three ways against one fixture, [`tests/data/aseprite_normal_blend.json`](../tests/data/aseprite_normal_blend.json): the page's blend in the pure tier (`test_studio_js.py`), a Python port in `test_studio_split.py`, and the installed Aseprite in the editor tier. |
| [`window.py`](../src/aseprite_mcp/studio/window.py) | The app window, the system web view pointed at the same loopback page |
| [`__main__.py`](../src/aseprite_mcp/studio/__main__.py) | The `aseprite-studio` command and its options |
| [`static/`](../src/aseprite_mcp/studio/static/) | The page: `index.html`, `studio.css` and `studio.js` |

### Testing it

```bash
uv run --locked pytest tests/test_studio.py tests/test_studio_demo.py -q
```

Both files are in the pure tier: Claude is scripted, the keychain is a dict and there is
no display, so they need no Aseprite, key or network. Add the file for a new studio test
module to `PURE_PYTHON_TESTS` in [`conftest.py`](../tests/conftest.py), or mark its tests
`pure`, as the three below do.

Three more files cover the studio's workspace state and its prompt, each marked pure for
the whole module, each with a workspace of its own under a temporary folder and no
Aseprite or network:

- [`test_studio_history.py`](../tests/test_studio_history.py): the undo history kept in
  `.studio/undo`. It closes and reopens the history and undoes across the gap, checks that
  a file changed outside the studio, a vanished file and a step that never ended are
  confirmed before an undo or redo, that the 200 step cap and the
  `ASEPRITE_STUDIO_UNDO_MB` budget drop the oldest first, and that an index naming a path
  outside the workspace, a blob that does not match its name, a missing blob, a link or a
  malformed, deeply nested or oversized index is refused, as is any other spelling of
  `.studio`, a link swapped in after load and a hard link, with nothing deleted or created
  and the temporary-folder history used instead. It also covers an interrupted undo or redo
  finishing on the next press.
- [`test_studio_conversations.py`](../tests/test_studio_conversations.py): several
  conversations in one workspace: importing the old `conversation.json` once and
  surviving a crash part way, rebuilding a damaged index, the cap of 50, new chat, switching
  and getting identical messages back, refusing a switch while a turn runs, refusing an
  id the store did not make, the line naming files changed since a conversation saw them
  (at most 20), per-conversation spend, and the routes.
- [`test_studio_prompt.py`](../tests/test_studio_prompt.py): what the model is told. It
  pins the MCP server's instructions byte for byte across the split that lets the studio
  swap one bullet, that the studio's prompt recommends nothing it lacks, that every tool
  the prompt names is loaded or a deliberate exception, a size budget for the prompt and
  the loaded definitions, that the prompt is identical on every request of a run, and the
  review pass (frames and maps, its own undo step, its step cap, the skip when there is no
  room, and the per-turn log line that carries tool names, counts and search words but no
  arguments).

[`test_studio_js.py`](../tests/test_studio_js.py) runs the page's own JavaScript, so a test
can call a real function from `studio.js` and watch what it does. It loads the whole script
fresh in a node `vm` context with a small fake of the browser (document, `fetch`, timers,
`sessionStorage`), scripts the server's replies, and records every request and pending
timer; an element or class the page starts using that the fake lacks is stubbed, not an
error. Use it for behaviour that source-text checks cannot pin, such as which requests a
sequence of events makes. Listeners on `window` (keys, blur) are kept like an element's,
so a test can press a key or blur the window, and a scenario can swap in its own
`requestAnimationFrame` to count paints. The canvas tests use a fake canvas that keeps its
pixels, so they check what the stage shows and what was written, not only how many
requests were made. A control the page clicks (`$("solid").click()`) runs the `onclick`
the page gave it, so a key that works through a button can be pressed; a scenario that
loads a reference image gives `createImageBitmap` and a plain object for the file itself.
The drawing-tool tests press keys with their modifiers and send pointer events with a
button or a modifier held (`_TOOLS` in the test file). The transform and snapping tests
(`_XFORM`) put a pointer at a fractional sprite position, so a handle can be grabbed and
dragged by real pointer events, and paint with a recording context (`paint(spy({}))`) to
see which handles are drawn; a test types into an options field by setting
`document.activeElement` to it first, as a browser's focus does (`typeInto`). Page
toasts are collected in `said`, so a test can require that a refusal says so. An element's
`hidden` and class list are real (`hidden` starts as the page's own markup has it), so a
popover that is open reads as open.

The fake draws as a browser does. `requestAnimationFrame` queues its callback, and the
queue runs each time a scenario settles (and once more when it ends), so every scenario
that asks for a draw also paints; `cancelAnimationFrame` removes one. A callback that
throws is kept and fails the scenario at that settle, so a painting error is never
swallowed. A scenario can run the queue itself with `T.frame()` and count what waits with
`T.frames()`. The page's global object is strict where it can be: `window.name`,
`globalThis.name` and `document.name` throw unless the page declares the name, the
harness gives it, or it is a browser name the page really uses (the lists
`BROWSER_WINDOW` and `BROWSER_DOCUMENT` in the harness; add a name there when the page
starts using a new one), and only the browser classes a vm context lacks (`Path2D`,
`ResizeObserver`, `FileReader`, `TextDecoder`) are stubbed. The vm context itself cannot
be a Proxy, because its builtins (`Math`, `Array`) are looked up through it and would come
back undefined; a bare unknown name is a ReferenceError as it is. A function declared
twice at the top level of `studio.js` is also refused when the page loads, since a script
accepts it and the second silently replaces the first. One test paints the stage at
every zoom step and device pixel ratio of 1, 1.25, 1.5 and 2, with each view aid on,
for a selection, a lasso, a float and a float mid-drag, on a stage of a real size.

The conversation tests (`_CHAT`) replace the stub elements with a small recording DOM:
`document.createElement` and `createTextNode` return real nodes with children, and every
tag made, every property given to a node and every `setAttribute` call is recorded. A test
can then say what a reply may be built from (a fixed list of tags, no attribute, no `href`
or `src`, no `innerHTML`) and compare the text and structure of a reply with the source
it was made from, whole or one character at a time. The working-line tests (`_WORKING`)
fix `Date.now`, make the page's one-second timer countable (`ticking()`), and feed `send`
a scripted stream that can be held open, cut off, or refused, so a turn can be ended in
each way. The paint sweep adds a recording context that keeps each pattern fill with its
transform and rectangle, so the sprite, tiled copies and reference can be checked to lie
on whole device pixels at every zoom and ratio, partly off the stage and panned by a
fraction. A scan of the page's top-level names refuses any that a browser also gives its
window (`open` and `close` once hid the browser's own).

The tests are in the pure tier but need `node` on the PATH, and skip
without it. Set `STUDIO_JS_UNDER_TEST` to the path of another copy of `studio.js` to run
the same tests against it, which is how to show a test fails when the behaviour it guards
is broken: break a copy, never the real file.

The page's whole path through a real Aseprite is covered separately, in the editor tier:

```bash
uv run --locked pytest tests/test_studio_live.py --run-aseprite
```

[`test_studio_live.py`](../tests/test_studio_live.py) starts the real server in the test
process on a free loopback port, with a real `Session`, the scripted client from
`scripts/studio_demo.py` and a key store that finds no keychain. It signs in through
`/api/session` with the launch ticket and then uses HTTP only, as the page does: a new
sprite, a stroke read back as a pixel, undo and redo, a layer, a duplicated frame, an
export opened with Pillow, a preview, and one whole chat turn read to its `done` event. It
takes about fifteen seconds. Every request has a timeout and the chat stream is read
against a deadline, so a studio that stops answering fails the test and does not hold the
run. Each test makes sprites under names of its own in the suite's workspace and removes
them. Without `--run-aseprite` it is skipped.

A test that starts a server must not assume there is no editor. In the pure tier
`ASEPRITE_PATH` points at nothing, so a server that finds no Aseprite stops; in the
editor tier it finds one and serves until something stops it. Give such a test a
timeout, and shut its server down in a fixture teardown.

### Three rules

- The page builds every node with `textContent` and loads nothing from the network. It
  shows model output and file names, so markup injection is the risk, and the
  Content-Security-Policy allows only the page's own script and style. A test in
  [`test_studio.py`](../tests/test_studio.py)
  (`test_the_page_loads_nothing_from_the_network_and_writes_no_markup`) pins this; do not
  add a CDN script, a web font or an `innerHTML`.
- The API key never enters a conversation or a log. It goes from the page to the keychain
  and no route returns it. Anything shown to the page or saved passes through `redact` in
  [`keys.py`](../src/aseprite_mcp/studio/keys.py), and a new log line or route must not
  carry it.
- Every write is an undo step. A change to a sprite goes through `Session.manual` (by
  hand) or the tool loop (by Claude), both of which take the checkpoint before the tool
  runs. Do not call a drawing function directly from a route.

### Building the packaged app

For people without Python, the studio can be frozen into a folder of its own: a
[PyInstaller](https://pyinstaller.org/) one-folder build with the interpreter and every
dependency inside. It is **Windows only for now**; the script refuses to run anywhere else
and says so. Nothing is published yet, so [STUDIO.md](STUDIO.md) still tells people to run
the studio from a source checkout.

```bash
uv sync --locked --extra studio --group package
uv run --no-sync python scripts/build_studio.py
```

The `package` dependency group holds PyInstaller, pinned to one exact version in
[`pyproject.toml`](../pyproject.toml) and recorded in `uv.lock`. It is not a default
group, so a plain `uv sync` and CI's tests never install it, and the build never fetches
an unpinned copy. The script refuses to start if the installed PyInstaller is not the
pinned one, or if the studio extra is missing. The build takes about a minute.

What `scripts/build_studio.py` does, stopping at the first step that fails:

1. Builds from [`studio.spec`](../packaging/studio.spec) and
   [`studio_launcher.py`](../packaging/studio_launcher.py) into `build/studio` and
   `dist/studio/AsepriteStudio`. Both folders are git-ignored. UPX is not used (it raises
   antivirus false positives) and there is no icon yet.
2. Scans the folder. Both executables and the page must be there, and nothing from
   outside the dependencies: no `aseprite` executable or library, no `.env` or key file,
   no `workspace/`, `tests/` or `.git`.
3. Starts the built console executable with `--no-open` against a throwaway workspace,
   with no API key in its environment and the keychain turned off. It reads the link the
   executable prints, requests `/`, and requires the page to be byte for byte what
   `aseprite_mcp.studio.web.page()` returns from source, with the same
   Content-Security-Policy. It then stops the executable and everything it started. This
   step opens no window.
4. Starts the windowed executable, the one a person double-clicks, where it is certain to
   stop before its window opens: as a second studio on a workspace that the console
   executable is holding. It has no console, so what it says is a message box and a log
   file. The check gives it its own `ASEPRITE_MCP_WORKSPACE`, `TEMP` and `LOCALAPPDATA`
   (which decides where the log goes), no keychain and no Anthropic or studio settings,
   finds the box with `user32` from the standard library (no one has to click it), reads
   its title and text, closes it, and requires: the title `Aseprite Studio`; the reason
   ("already open on this workspace") and "The log is at" a path under the throwaway
   folder; exit code 1; a log there that holds the reason and no launch ticket or key; the
   real per-user log untouched; no process left running. Every wait has a time limit, and
   the box and both processes are stopped whatever fails. It runs on Windows only and
   says so when it is skipped.
5. Writes `dist/aseprite-studio-<version>-windows-x64.zip` and a `.sha256` file beside
   it, and prints the folder size, the zip size, the file count, the hash and the time.

`--skip-build` checks and zips the folder already in `dist/studio`, and `--keep` keeps
the throwaway folders for a look. `--skip-windowed` leaves out step 4, for a machine with
no desktop session to show a message box on (a service or a remote shell); nothing else
can be skipped. The folder
holds two executables that share every library: `Aseprite Studio.exe`, with no console,
which is what a person starts, and `aseprite-studio.exe`, with one, which shows a
traceback and takes `--help`, `--no-open` and `--browser`. The second costs about 15 MB and
is also what step 3 starts, since the first has nowhere to print. The pure-tier tests in
[`test_build_studio.py`](../tests/test_build_studio.py) cover the scan, the zip and its
hash, the platform refusal, the options, and what step 4 decides and how it cleans up,
without running PyInstaller or opening anything. A source install
also gets `aseprite-studio-app`, the same entry point as a windowless launcher.

The workflow [`studio-build.yml`](../.github/workflows/studio-build.yml) runs the same
script on a Windows runner and keeps the zip and its hash as a workflow artifact. It
starts only when a maintainer runs it by hand, has read-only permissions, and creates no
release: publishing the binary is a separate decision.

What the checks do not prove: that the window itself opens. Step 4 stops before any
window, so a failure of WebView2 or pywebview to open one on a given machine is not seen
here, and neither is how SmartScreen or Smart App Control treat the unsigned file; both
need a person on a real machine. Step 4 also covers one reason for stopping (a second
studio on a held workspace), through the shared path every other reason takes (`launch.tell`).

Two things to know before anyone downloads the result:

- **It is unsigned.** Windows SmartScreen will warn that it is an unrecognised app, and
  the person has to choose "More info" and then "Run anyway". Smart App Control, which
  some Windows 11 machines run in enforcement mode, blocks unsigned programs outright
  with no way to continue. Code signing is a decision that has not been made, and until it
  is, the published hash is how someone checks what they downloaded.
- **Aseprite is never bundled.** It is paid software that people install themselves, and
  the packaged studio finds it the way the source install does (`ASEPRITE_PATH`, the
  usual install folders). The scan fails the build if anything named for the editor is in
  the folder.

## Local release gate

Use this for the full local check on a machine with Aseprite installed.

```bash
uv run --locked python scripts/release_gate.py
```

Before it runs anything the gate prints the interpreter, the package tree it will test,
and the Aseprite path and version it found. It stops at the first failure, and it prints
each tier's passed, skipped and failed counts. It runs Ruff with the CI rules, the pure
tier, the editor tier, the tool reference check, and a wheel and source build. Without
`--skip-aseprite`, a machine with no editor fails at the start instead of reporting an
editor tier that never ran.

The header looks like this (paths shortened):

```text
release-gate: 6 steps (cwd=...)
release-gate: python 3.12.13 | <package version> | ...\src\aseprite_mcp
release-gate: aseprite C:\Program Files (x86)\Steam\steamapps\common\Aseprite\Aseprite.exe (Aseprite 1.3.18.6-x64)
```

Each step prints a line such as `ok (48.4s): <passed> passed, <skipped> skipped`, with the
counts for your OS and Python version, and the closing summary has one row per step:

```text
  PASS  pure tests (pytest) (48.4s): <passed> passed, <skipped> skipped
```

The editor step also fails if any test was skipped for want of an editor, or if nothing
passed. With no editor and no `--skip-aseprite` the gate exits 1 before any step:

```text
release-gate: aseprite NOT FOUND: ASEPRITE_PATH is set to 'C:\nowhere\Aseprite.exe' but no file exists there.
release-gate: FAILED before any step: the integration step needs a real Aseprite and none was found. Set ASEPRITE_PATH to the Aseprite executable, or pass --skip-aseprite to run only what CI runs.
```

Every step has a time limit, because a step that hangs looks the same as one that is
making progress: an editor test once waited on a server that never stopped, and the gate
sat at 93% for eighteen hours. A step that runs past its limit has its whole process tree
killed (`taskkill /T /F` on Windows, the step's process group on macOS and Linux), is
reported as failed, and the gate exits 124. The defaults leave room over a slow machine:

| Step | Limit | Takes |
| --- | --- | --- |
| Editor tier (`pytest --run-aseprite`) | 60 minutes | about 23 minutes |
| Pure tier (`pytest`) | 20 minutes | about a minute |
| Build (`uv build`) | 10 minutes | seconds |
| Showcase (`--showcase`) | 30 minutes | minutes |
| Lint and the two docs checks | 5 minutes | seconds |

`--step-timeout SECONDS` gives every step the same limit, and `--timeout-scale FACTOR`
multiplies each step's own (use `--timeout-scale 2` on a slow machine). Neither can
switch the limit off: a value under a second or over 24 hours, or one that is not a
number, is refused before anything runs. Each step's header shows its limit
(`limit: 3600s`). The editor step also passes `-o faulthandler_timeout=300`, so pytest
prints the stack of any single test that runs longer than five minutes; that names the
hanging test, and the step limit is what stops it.

A timeout is reported in the output and again in the summary (a `FAIL` row, then the
same notes). This is the shape of the message, with placeholders where the run fills in
values:

```text
release-gate: FAILED at '<step name>': TIMED OUT after <limit> seconds (exit 124).
release-gate: stopped after <limit> seconds: the step ran past its limit and its process tree was killed (--step-timeout or --timeout-scale changes the limit)
release-gate: tests in the stack dump: <file>:<line> in <test function>
release-gate: last output:
release-gate:   | <the last lines the step printed>
```

Flags: `--skip-aseprite` runs everything that CI runs and nothing that needs the editor. The
summary then carries `SKIP  integration (pytest --run-aseprite): NOT RUN (--skip-aseprite);
nothing was tested against Aseprite`, and a passing run ends with
`all run steps passed; the editor tier was NOT run (--skip-aseprite).`
`--no-sync` runs with the environment as it is instead of syncing it from `uv.lock`, for
when a client holds the console script (on Windows, launch it as
`uv run --no-sync python scripts/release_gate.py --no-sync`). `--showcase` adds a step that
runs `scripts/verify_showcase.py`; it cannot be combined with `--skip-aseprite`. Steps run
under `uv run --locked`, or `uv run --no-sync` when you pass `--no-sync`.
[Release gate script](../scripts/release_gate.py)

The gate runs the documentation check as a step, as CI does. It also runs on its own in a
second:

```bash
python scripts/check_docs.py
```

It needs no environment and no network. It checks relative links, in-page and cross-file
anchors using GitHub's rules, reference-style link definitions, and a few claims that went
stale once: the documented result sentinels against `core/luagen.py`, contributor
commands using `--locked` or `--no-sync`, and repository paths named in backticks. In a git
checkout, a link or a backticked path must point at a tracked file, since an untracked or
ignored one is not there once pushed; with no git, or in an unpacked tarball, the check is
on disk alone.
External links are not fetched; `--external` lists them.

## Cutting a release

1. Run the full gate on the release branch with a working Aseprite install. Record
   the test counts in the pull request.
2. Regenerate the published [showcase outputs](../scripts/showcase/README.md) and
   compare them with the tracked files by running
   [`scripts/verify_showcase.py`](../scripts/verify_showcase.py)
   (`uv run --locked python scripts/verify_showcase.py`).
   It takes about 4 minutes, needs a real Aseprite, and runs the 13 generators, the nine
   studio pieces and the nine MCP pieces into a temporary workspace that is deleted afterwards,
   then compares the SHA-256 of each of the 32 regenerated images with its copy in the working tree and its blob
   at `HEAD`, both of which must match (so a regenerated image fails until it is committed,
   and a new image is compared with the working tree). The hand-made studio screenshot is
   pinned by SHA-256 in `HAND_MADE` instead of rebuilt, and counted as the 33rd file in a full
   run (not with `--only`); a retaken one needs the pin updated.
   Untracked generator scripts and images are held to the table too. When git cannot say
   what `HEAD` holds, it prints "working tree only" beside each image and a note at the end,
   and compares with the working tree alone. If you regenerated an image on purpose,
   commit it, then run the verifier again: until then it fails by design. It exits 0 when all are identical, 1 on
   any difference, missing output or generator failure, and 2 when no editor is found or
   the workspace is not empty. A match ends with:

   ```text
   verify-showcase: 33 identical, 0 different, 0 missing of 33 published files; 0 generator(s) failed. Aseprite: Aseprite 1.3.18.6-x64
   verify-showcase: PASS
   ```

   Use `--only GENERATOR ...` to run some generators, and `--workspace DIR` to keep the
   output in an empty directory you name.
   Record the reason for any intentional output change in the changelog.
3. Consolidate `[Unreleased]` in [`CHANGELOG.md`](../CHANGELOG.md) into a dated version
   section with one heading per change type. Leave a fresh `[Unreleased]` section, and add
   a link definition at the bottom of the file for the new version.
4. Update the version in [`pyproject.toml`](../pyproject.toml). Explain the version
   bump in the changelog with the observable changes that justify it. `__version__` in
   [`src/aseprite_mcp/__init__.py`](../src/aseprite_mcp/__init__.py) is what `health_check`,
   the release gate header and the MCP handshake report. It is a separate edit, and a test
   fails until it matches. Run `uv lock` afterwards so the lock records the new version.
5. Merge the pull request and create an annotated tag on the merge commit. Describe
   the release and include the gate results in the tag message.
6. Create the GitHub release from the tag. Attach the wheel and source distribution
   from `uv build` so people can install the pinned release.
