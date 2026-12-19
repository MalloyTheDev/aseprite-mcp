# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/), and this project adheres to
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **Studio: `GET /api/split`, the frame split around one layer (issue 310).** Read-only: it
  takes `file`, `layer`, `frame` and, like a write, the file's `expect` stamp, and returns
  the frame as pictures (the layers below, the lifted layer alone at full strength, and each
  visible layer above that has anything on the frame, up to 8) as deflated raw RGBA in
  base64, with the opacity the frame draws the layer at and `format: "rgba-deflate"`, or
  `exact: false` and the reason when the stack cannot be reproduced. It is exact only when
  the pictures put back together equal the stage's own render, taken from the preview cache
  when it has it. It is behind the same sign-in check as the other routes, writes nothing to
  the workspace, answers 409 with the new stamp if the file changed, and costs one Aseprite
  launch per lift (a second when the stage's render is not cached). The size is bounded
  before any launch, from the file's header for every file type: over 65,536 pixels answers
  `too large`, an unreadable size `size unknown`, and the answer is bounded at 4 MiB. See
  [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md#working-on-the-studio).

- **`layer` accepts a stack-path address (issue 305).** `#N` or `#N/N/...`, such as `#2` or
  `#3/1`: the numbers are stack indices counted from 1 at the bottom, as `get_sprite_info`
  reports them, each step going into a group. `get_sprite_info` gives every layer an
  `address` field. A name is matched before an address; with no layer, the top layer is still
  used, and a number is still a top-level index. The numbers have no leading zero, so `#02`
  is only ever a name. An address that leads nowhere says why: the parent has so many
  layers, or the step goes into a layer that is not a group. Within one `apply_operations`,
  an address in `layer`, `to_layer` or `group` after an `add_layer` or `remove_layer` is
  refused before anything runs (dry runs included), because the stack has moved; use the
  name, or split the batch. See
  [The `layer` argument](README.md#the-layer-argument).

- **Studio: layers are tracked by address (issue 305).** Two layers with one name, a
  duplicate or one in each of two groups, are two rows, and each can be drawn on, as can a
  layer with an empty name. Duplicate selects the copy; reordering and deleting keep the
  selection on the layer being drawn on; deleting the layer drawn on moves drawing to the top
  layer, with a notice. After a change made outside the page, the selection is kept only when
  the chain of group and layer names at its address is unchanged and, for a name another
  layer shares, the whole stack is unchanged; otherwise the top layer is taken, with a notice.
  A tilemap layer with an empty name is accepted. A note names a layer as
  `the layer 'body' ('#2')`. A layer that no other layer shares a chain of names with is
  followed to its new place after the layers are reordered (by Claude, say), with no notice;
  one whose name is shared is kept only while the whole stack is as the page expects. Two
  same-named layers that swap places with nothing else changed cannot be told apart.
  `add_layer` (the tool, and inside `apply_operations`) resolves `group` against the stack as
  the caller saw it, before the new layer exists, so a `#` address names the group it was
  written for.

- **The same nine prompts through the plain MCP server, replayable.** Nine more showcase
  pieces (`docs/assets/showcase/mcp_<piece>.png` or `.gif`) answer the studio prompts,
  drawn by Opus 5.5 (six), Fable 5.2 (two) and Sonnet 5.5 (one) in an MCP client on a
  subscription. `scripts/showcase/mcp/mcpdraw.py` is the recording client (it takes a
  scratch workspace with `--workspace` and refuses the server's default one), `extract`
  writes `scripts/showcase/mcp/data/<piece>.json`, and `studio/replay.py` rebuilds them with
  the new `--data` and `--prefix` options (the studio set is unchanged and byte-identical).
  `scripts/verify_showcase.py` has a new group `mcp`, so a full run is 33 files (see Removed). The
  README shows the nine beside the studio set with their tool-call counts and the minutes the
  artists noted, which are self-reported; `scripts/showcase/mcp/stats.json` is written by
  `stats.py` from the records and checked against the data by a test, and
  `docs/STUDIO_COSTS.md` compares them with the studio runs. Tests: `tests/test_mcpdraw.py`
  (pure) and `tests/test_mcpdraw_live.py` (editor tier).

- **Studio: a file changed outside the studio is noticed (issue 303).** A pixel write
  carries the stamp (modification time and size) the studio last read for the file, and the
  server refuses it with `stale: true` (HTTP 409) when the file has changed since, writing
  nothing; the page then reads the sprite again with a message, and a stroke worked out from
  the old pixels is not drawn. The same check runs on returning to the window when nothing
  is under way. `GET /api/stamp` answers a file's stamp, a sprite and a layer read carry
  `stamp`, a write takes an optional `expect`, and undo and redo answer `stamps` for the
  files they put back. Limits: a save landing between the check and the write is not
  caught, and after a late answer, a turn of Claude's or an undo the check is skipped until the next read.
  (Layer, frame, tag, palette, colour and transform changes made in the studio are stamped
  too: see issue 328 below.) The
  stamp is a modification time and a size, so an outside save of the same size within one
  tick of the file system's clock (2 s on FAT, 10 ms on exFAT, a second on some network
  shares) is not noticed. A failed write's answer carries the file's stamp, and the page
  forgets its stamp on any failed or late write; on returning to the window with no stamp
  held it reads the sprite again. A stroke, tile stamp or new tile made while that read is
  pending is refused with "being read again".

- **Showcase verifier: the studio pieces, the working tree and a pinned screenshot.**
  `scripts/verify_showcase.py` rebuilds the nine studio pieces through
  `scripts/showcase/studio/replay.py` as one more group and compares every published image
  with two copies, the working tree and the blob at `HEAD`: a regenerated image fails until
  it is committed, and a new image is compared with the working tree, so it answers the same
  before and after it is committed. The hand-made `studio.png` is pinned by SHA-256 in
  `HAND_MADE` (a retaken screenshot needs the pin updated). Untracked generator scripts and
  images are held to the table as well. Where git cannot say what `HEAD` holds it prints
  "working tree only" and a note; `check_docs.py` prints a note in the same case. A full run counts 33 files: the 32 regenerated
  images (the studio and MCP groups included) and the pinned screenshot (33 identical of 33);
  `--only` leaves the screenshot out.

- **Docs check: links and paths must be tracked.** `scripts/check_docs.py` requires a
  relative link, or a backticked repository path, to point at a file git tracks when the
  tree is a git checkout of its own and git is available; in an unpacked tarball, or with no
  git, it checks the disk alone.

- **Troubleshooting: a brace in `TMP` or `TEMP`.** Files handed to Aseprite (previews,
  stamps from base64, the health check) use a temporary folder without a brace in its
  path, since Aseprite reads braces as placeholders. A brace in the usual one falls back to
  a private `asemcp_scratch_*` folder made inside the first standard temporary folder that
  has none and can be written to; if there is none, the error names the temporary folder as
  the cause and says to set `TMP` and `TEMP` (`TMPDIR` on macOS and Linux).

- **`render_preview(frames=[...])`: several frames side by side.** Up to 16 frames, in the
  order given, each labelled with its number, in one image and one Aseprite launch; with
  `views`, each view is a row. It replaces `frame`, writes no file, and refuses an empty
  list, a frame below 1, a list over 16 and a frame the sprite does not have, each by name,
  and a strip that would pass the preview size cap even at 1x, before anything is drawn. A
  list of one frame behaves as `frame=`. This is how an animation is looked at without exporting a sheet (issue 314).

- **`paint_tile_pixels` takes a character map.** `rows` and `legend`, exactly as
  `draw_pixel_map` takes them, in place of `pixels`; give one form or the other: `color` with a map, or `legend` with `pixels`, is refused.
  The result
  adds `pixels_written` (and `pixels_clipped` for any outside the tile) and, for a map, its
  `map_width`, `map_height` and `pixels_transparent`.

- **`apply_operations` accepts an operation written flat.** `{"op": "draw_line", "x1": 0,
  ...}` is read as the tool's own arguments, as `args` was. Both at once is refused, naming
  the extra keys, and a missing required argument on an operation with no arguments now says
  to put them under `args`.

- **Studio: what a piece costs, and what was done about it.** [What a studio
  piece costs](docs/STUDIO_COSTS.md) gives nine recorded runs with their tokens and prices,
  and the arithmetic is checked against the recordings. The model picker shows each model's
  price against the default's. The model and effort are saved with each conversation and
  come back with it; a model or effort named at launch wins for that run. What the last
  review pass cost shows beside the review switch. A conversation is summarised at 300,000
  tokens for every model but `claude-haiku-5-5`, which keeps 80,000 (its long-prompt price
  starts at 100,000). The system block is cached for an hour and the meter counts that write
  at twice the input rate. Tool results are kept in the conversation without the schema tag
  and the suggested next steps, with workspace paths relative and on one line; the activity
  log is unchanged. These are implemented and not yet measured; the default model and
  effort are unchanged.

- **Studio: replies in Markdown, a working line, and plain answers to billing errors.**
  Claude's replies show bold, italic, inline code, fenced code, numbered and bulleted lists
  and paragraphs, built from text only: headings, links, images, tables and HTML stay as
  the characters they were, no link is clickable and nothing is loaded from a reply, and
  while a reply is arriving only its finished blocks are drawn as Markdown. Beside Stop, a
  line shows the time the turn has run and what is arriving (thinking, writing a reply,
  writing a call to a named tool with its size so far, running a tool); it is not kept in
  the transcript. A key whose account has no credit is saved with a note saying so, and
  the errors for no credit (402), the spending limit set in the console, the monthly cap
  of the API tier and the reported "credit balance" refusal each get a fixed sentence:
  nothing the API wrote reaches the page, and the log keeps only the status, type and
  code. The studio's guidance to Claude says to leave no helper files and to view an
  animation with `render_preview(frames=[...])` and `validate_loop`. Markdown in replies is read
  in linear time, and a reply that is arriving draws only what is new. JSON the studio reads
  but did not write in this run (request bodies, the undo index, conversation files and
  index, `opened.json`) is refused past 64 levels of nesting, by rule and the same on every
  platform, with a fixed message; the check is one pass over the text (about 3.4 seconds
  for 64 MB). A reply is drawn whole on every way a turn ends. Keys are told apart by an in-memory scrypt mark with a
  per-run random salt.

- **`core.config.reserve_folder()`: a workspace folder closed to every tool.** After it is
  called, `config.resolve` refuses any path inside the named top-level folder, in any
  spelling (case, trailing dots and spaces) and through links that lead into it. The
  studio's `Session` reserves `.studio`, so neither the model nor the page can read or
  write its conversations and undo history; the MCP server alone reserves nothing and is
  unchanged.

- **Studio: what is happening to a stroke is shown.** A running pixel count in the status
  bar says how many pixels the stroke or shape under way will change, and turns red over
  the 20,000 one write can carry. **Saving** shows in the status bar while writes are on their
  way to the file, and **Not saved** when the server refused one, until the frame is next
  read. A frame that cannot be read leaves the last picture on the stage with a note and a
  **Retry** button. New keys: 1 to 6 zoom to 100 to 3200% about the pointer, K turns the
  picker's **This layer** mode on and off, and Esc takes back the stroke under way.

- **Aseprite Studio: drawing tools.** A second colour, drawn with by the right button (the
  pencil, line, shapes and fill; Shade steps lighter; the gradient runs backwards; the
  picker picks into it), swapped with the drawing colour by X, which now does that instead of
  going back to the previous colour. A square or round brush of 1 to 16 pixels (it was 1 to
  8), changed by `[`, `]` and U, whose outline follows the pointer over the stage and writes
  nothing. Symmetry left and right, top and bottom or both, about axes you can drag on the
  rulers to an edge or the middle of a pixel, which M now goes round (it was a left and right
  switch) and Shift+M puts back in the middle. Shift, Alt and Ctrl while dragging a line or
  shape: 0, 45, 90 degrees and 2:1 slopes or a square or circle, from the centre, filled;
  they act at once when pressed or let go with the pointer still. Dither patterns of a
  checker, 25% and 75% for the pencil, line, shapes and fill, which T now goes round (it
  was an on and off switch). Fill and wand options: contiguous, tolerance from 0 to 255, 8-way
  and all layers, on A, 8, Y, `{` and `}`. A mirrored copy is drawn even with the pointer off
  the canvas, and a filled shape, ellipse or gradient over a selection is limited by the
  selection, not the box dragged. On a tilemap layer the right button stamps the empty
  tile with the pencil or eraser, the picker picks with either button, and any other tool
  does nothing and says why. A filled rectangle too large to put down is refused as it is
  dragged, and any other shape too large is shown as its box, so dragging over a very large
  sprite stays quick.

- **Aseprite Studio: magic wand and gradient.** The wand (W) selects what a fill would cover
  from the pixel clicked (refused, with no mask built, when its box would span over 65,536
  pixels), as a free-form selection that every selection action already
  works on; Shift adds, Alt subtracts, both intersect, or choose a mode. It writes nothing,
  and Delete then erases exactly its pixels in one write. The gradient (Shift+G) runs from the
  drawing colour to the second over the selection or the whole canvas, in 2 to 16 flat bands
  of whole colours with no dither or an ordered Bayer 2 by 2, 4 by 4 or 8 by 8 pattern (N);
  the preview is what is saved, only selected pixels are written, a gradient over 20,000
  pixels does not start, and on an indexed sprite the bands are palette colours.

- **Aseprite Studio: view aids.** A **View** panel (the backtick key) holds a custom grid and
  the zoom from which the pixel grid shows, rulers with guides dragged out of them (Esc
  puts one back), a tiled preview (both ways, across or down), onion skin with up to 3
  frames each side, a tint and an option for the chosen tag's frames only, a small preview
  of the animation (Pause returns it to the stage's frame), and a reference image. The reference is a PNG, JPEG, GIF, WebP or BMP
  of at most 8 MB and 4096 pixels a side, whose size is read from its header
  and refused before the browser decodes it when it is over, or cannot be read; it is kept
  in the page: it is never sent to the studio, to Claude or anywhere else, and never
  written into the sprite. None
  of these writes to a file or reads a layer. A sprite's axes, guides and custom grid are
  kept until the page reloads; nothing is stored. Esc on a control in the panel closes it and
  keeps the selection. New keys: ' and ` and Shift with T, R, O,
  P, I, K and J, listed in the studio's documentation.

- **Aseprite Studio: transform a selection on the canvas.** With Select or Lasso, handles
  round the selection scale it (a corner or a side; Shift keeps the proportions, Alt scales
  about the centre, dragging past the opposite side mirrors) and a round handle turns it
  (Shift in 15 degree steps, angles in whole tenths). Inside a floating box a drag moves it,
  the arrow keys nudge the pixels by 1 and Shift+arrow keys by 8, and X, Y, W, H and Deg
  fields in the options bar set the transform by number (Enter in a field applies the value
  and keeps the transform, a second Enter applies it), with **Apply** and **Cancel**. The
  selected pixels are read once when lifted and float over the stage: nothing is written,
  and nothing read again, until Enter, Apply, a tool change or a press outside the box
  writes it as one change (a press outside also starts a new selection there). Esc,
  **Cancel**, another file, frame or layer, the sprite being read again and Claude's turn
  starting cancel it with nothing written, and Delete cancels it and erases the selection
  as it was. Ctrl+Z and Redo with a transform up cancel only the transform, and the next
  press does the undo or redo; Play is refused until it is applied or cancelled. A
  transform that cannot be applied (wholly off the canvas, over what a selection holds,
  over the 20,000 pixels one write carries) is refused with a message and stays, so it
  can be changed; partly off the canvas is allowed, marked, and cut with the selection when
  it is written. After Enter it stays drawn, without handles, until the write is answered,
  and anything new on it says that the last transform is still being written. Copy takes
  what is shown, cut to the canvas as applying cuts it (wholly off copies nothing and
  says so), a flip of a scaled box is the mirror of what is shown, and only the selected
  pixels of a lasso are compared at the write. While a scale or turn handle is dragged
  nothing is worked out: the lifted pixels are drawn scaled or turned by the canvas, and
  the exact result (RotSprite for a turn) is worked out once when it is let go. A size
  over what a selection can hold is refused as it is asked for, and the transform keeps
  the last size that fitted. A transform applied while its pixels are still being read
  ends in one write or one message, whatever drops it. A write the server refuses says
  what was asked (stroke, transform, change to the selection, erase, paste). A tilemap layer has no
  handles. The flip and rotate buttons and Shift+H and Shift+V change a floating
  transform instead of writing at once.

- **Aseprite Studio: snapping.** **Snap** in the bar above the stage and Shift+S turn it
  on and off; Ctrl held while dragging turns it the other way (on a rectangle or ellipse
  Ctrl still fills). A dragged selection, a scale handle, the end of a line, rectangle or
  ellipse, and a guide or symmetry axis dragged from a ruler snap within 6 screen pixels
  to the canvas's edges and middle, guides, the custom grid, the symmetry axes and the
  selection's own edges, and a dashed line shows the target.

- **Aseprite Studio: undo and redo survive closing the studio.** The history is kept in
  `<workspace>/.studio/undo`, an index plus one copy of each earlier state of a file named
  by the hash of its bytes, so a file that did not change between steps is stored once.
  It holds at most 200 steps and a size budget set by `ASEPRITE_STUDIO_UNDO_MB` (256
  megabytes by default, a whole number from 16 to 65536), dropping the oldest first. A
  file changed outside the studio since a step, a file that has vanished, and a step the
  studio never finished are not overwritten without a confirmation: Undo asks, what is
  there is kept, and Redo brings it back. An undo or redo that stopped part way (the studio
  closed, or a file could not be written) finishes on the next press without asking, unless
  a file now holds neither picture, when it asks as for any outside change. The index is read as untrusted input, since
  a workspace can come from someone else: a path outside the workspace, a copy that does
  not match its name, a missing copy, a link where a folder should be, or a malformed or
  oversized index is not used and nothing is deleted. The studio then falls back to the
  old undo in a temporary folder for that run and says so, as it does when the workspace
  cannot be locked. Files outside the workspace are undone for the run only. New chat and
  `--fresh` do not clear the history. The workspace now keeps copies of earlier pictures
  under `.studio`; see the Security section of the studio's documentation.

- **Aseprite Studio: several conversations in one workspace.** A Chats dialog switches
  between them, starts, renames and deletes, with each one's estimated cost and size. They
  are kept one file each in `.studio/conversations`, at most 50; a conversation.json from
  an earlier studio is imported once and renamed `conversation.json.migrated` (or
  `.migrated.1` to `.migrated.99` when that name is taken; if it cannot be renamed it stays,
  is not imported again, and the window says so at each start). Switching
  is refused while a turn is running, and one shared undo history is kept, whose Undo and
  Redo buttons say when a step belongs to another conversation. Each conversation
  remembers which files it has seen, and at the start of a turn Claude is told which have
  changed since (in another conversation, in Aseprite, or by an undo), naming up to 20.
  The studio keeps the total spend of conversations that were deleted.

- **Aseprite Studio: drawing guidance and a log of which tools were used.** The prompt no
  longer points at a pixel-art converter the studio does not have; it says to work from an
  attached reference with `import_image`, `quantize_palette` and a hand clean-up, or to
  build a detailed subject in parts. A short block on working at the grid tells Claude to
  read up to 64 by 64 as a map, write whole rows, keep one legend per sprite and render
  once after the block-in. `import_image`, `quantize_palette` and `normalize_edge_runs`
  are now loaded up front (31 everyday tools). Each turn writes one line to the studio's
  log with the tools called and how many times, and the words searched for in the tool
  list (cut to 80 characters, at most 20 a turn); never arguments or results.

- **Aseprite Studio: tilemap editing.** When the layer chosen in Inspect is a tilemap,
  the stage draws its tile grid and switches the pixel tools off, each with a reason in
  its tooltip. A tileset strip in Inspect shows the tiles with their numbers (tile 0,
  the empty tile, as a crossed box) and a click or the arrow keys choose one. The pencil
  stamps the chosen tile by click or drag, and a whole drag is one request and one undo
  step; the eraser or the right button places the empty tile; Alt-click picks a cell's
  tile and flips; the brush can be mirrored with Flip X and Flip Y and turned a quarter
  clockwise with Turn (not for a tile that is not square). **Make a tile** turns a
  selected box the size of a tilemap layer's tiles into a new tile. The grid is assumed
  to start at the canvas's top left corner, and editing a tile's pixels in place or
  resizing the grid still needs Aseprite.

- **`get_tileset(filename, layer)` shows the tiles of a tilemap layer.** It returns one
  PNG strip in index order at 1x, tile 0 (the empty tile) first, with `tileWidth`,
  `tileHeight` and `tileCount`. It is read-only and writes no file; a strip wider than
  16384 px or larger than 262144 px is refused. That makes 166 tools.

- **`get_pixels` takes a `legend` with `format="map"`.** Pass the legend an earlier read
  returned and each colour in it keeps its symbol, so two reads of different regions can
  be compared character for character; first-seen order alone gave the same colour
  different symbols. A legend that gives one colour two symbols, uses a symbol the map
  does not, or names a transparent colour is refused. When more than 62 colours force
  the rows shape, the result now carries a `note` saying why.

- **Layer info says which layers are tilemaps.** A tilemap layer's entry has
  `isTilemap`, `tileWidth`, `tileHeight` and `tileCount`; other layers read exactly as
  before. A pixel tool aimed at a tilemap layer fails, and nothing in the info said which
  layers those were.

- **Aseprite Studio: free-form selection, scaling and turning by any angle.** A lasso
  tool (Q) selects the pixels inside an outline you draw: a pixel counts when the outline
  passes through it or its centre is inside by the even-odd rule, and a click selects
  nothing. Move, flip, quarter turn, delete, copy, paste, fill and the limit the other
  tools draw within all follow the lasso's pixels, not the box round them, and Crop to
  selection crops to that box. **Scale** in Inspect opens a dialog for a new width and
  height (nearest neighbour, from the top left corner), and **Rotate by an angle** turns
  the selected pixels by any angle about their centre, by RotSprite: the pixels are
  enlarged eight times with Scale2x, turned at that size, and each new pixel takes the
  colour at the centre of its 8 by 8 block, so no colour appears that the selection did
  not hold and a quarter turn stays an exact rearrangement. Each is one write and one undo
  step, and is refused with a message when the result would leave the canvas. A change
  over 65,536 pixels, the most one read of the layer returns, is refused in the page
  instead of failing at the server.

- **Aseprite Studio (beta): the tools as a desktop app.** `aseprite-studio` opens a
  window where you draw with Claude and by hand on the same sprite. It talks to Claude
  with the caller's own Anthropic API key, so no MCP client is needed. The MCP server is
  unchanged and stays the way to use the tools from Claude Desktop, Claude Code or any
  other client.

  Every tool call is shown as it runs, with its arguments and its result; a refused call
  shows the refusal, which is also what the model reads to correct itself. The stage is
  a pixel editor: pencil with a pixel-perfect mode, eraser, fill, line, rectangle and
  ellipse (outlined or filled), dithering, mirroring, a shade tool that steps a pixel
  along the colours the sprite already uses, box selection with move, copy and paste,
  layer and frame management, colour replacement, zoom, grid, onion skin and playback.
  A stroke is saved to the file through the same
  `draw_pixels` tool the model uses, so the file on disk is always the drawing. Undo
  takes back a stroke or a whole turn by restoring the files it changed and moving aside
  the ones it created, deleting nothing; redo puts it back; and the model is told what
  changed by hand before its next turn. While the model draws, the page refreshes at
  most one sprite at a time instead of once per tool call, and on the next start the
  stage reopens the sprite and frame that were on it.

  The Inspect tab also edits the sprite's palette and its animation tags. A palette entry
  can be chosen to draw with, changed, removed, or the whole palette sorted or rebuilt
  from the art; on an indexed sprite a changed entry recolours the art and removal and
  rebuilding are not offered, and on an RGB sprite a changed entry leaves drawn pixels
  alone. A frame can be moved one place earlier or later. A tag can be added over a range
  of frames with a direction, renamed and removed, and Play can loop one tag's frames in
  its direction (until paused; the tag's repeat count is ignored). Send stays disabled,
  with the reason shown, until Aseprite is found and a key is set. The layer, palette and
  tag lists work from the keyboard.

  Three things are there to make the drawings better. A picture can be attached,
  pasted or dropped as a reference: it is decoded and written out again as a PNG, shown
  to the model and saved under `references/`. After a turn that drew a sprite, the
  studio shows the model its own work in colour, in value and as a silhouette, with its
  measurements, and asks for a critic's look, once by default and up to three times,
  with a further pass only if the last one changed the drawing. And style notes kept in
  `studio-style.txt` are given to the model at the start of each conversation.

  The conversation is saved in the workspace after every round of a turn and picked up
  on the next start, so closing the window or a crash does not end it. The history the
  model is sent is restored only when the model, the prompt and the tool list are
  exactly what they were; otherwise the transcript is shown and the model starts fresh.
  `aseprite-studio --shortcut` puts a desktop shortcut on Windows that starts the studio
  without a terminal.

  Started without a terminal, the studio no longer fails in silence: a reason for
  stopping is shown in a message box, and its output goes to a small log with the API
  key and the window's one-time link taken out. A second studio on a workspace that
  already has one open is refused, by a lock the system drops when its holder ends, so
  a crash leaves nothing locked. The lock file is never opened through a symbolic
  link, a junction or a hard link, and a `.studio` folder that is a link stops the
  start, so a workspace obtained from someone else cannot aim the studio's writes at a
  file outside it. The undo folder is removed at exit unless an undo or a redo was
  taken, in which case it is kept with a note, and folders left by a crashed studio
  are removed at the next start. `scripts/build_studio.py` builds a folder that runs
  without Python (PyInstaller, one folder, unsigned), checks what went into it, starts
  it, and compares the page it serves with the source; a manually started workflow does
  the same on a Windows runner. No build is published. The build also starts the real
  windowed executable as a second studio on a held workspace, reads the message box it
  shows and its log, closes the box, and fails unless both say why it stopped.

  The whole sprite can be flipped, rotated by quarter turns, scaled up by a whole
  number, given a new canvas size at any of nine anchors, cropped to the selection and
  trimmed, and a selection can be flipped and turned a quarter turn; each is one undo
  step. The ellipse tool no longer draws a square in a 3 by 3 box, and matches
  Aseprite's own for every box up to 5 by 5. A key found in the environment or the
  keychain is checked once per run in the background, and the window shows the result.
  The console's own spending limit is reported as that, not as a malformed request.

  Each message tells the model which file, frame, layer and selected box are on the
  stage. The loop handles what the live API sends that a stand-in does not: a reply cut
  off before it closed is not kept or run, an empty reply ends the turn without entering
  the history, after a fallback only the calls made after it are run and replayed, and
  changing the model starts a fresh history. Spend is priced per request at the model
  that answered, and a request stopped part way is still counted.

  The studio calls the tools through the same door an MCP client uses, so an unknown
  argument or a wrong type is refused by name and never run. To keep a session cheap,
  28 everyday tools are loaded and the other 137 are found with the tool search tool,
  which takes the definitions sent with each request from about 62 thousand tokens to
  about 16 thousand; what is sent is prompt cached; and a session stops asking for more
  at a spending limit, 5 dollars unless changed. A long conversation is summarised by the
  API once what is sent passes about 80 thousand tokens: the studio keeps the summary in
  place of the older part, tells the person, and still shows everything said, so the cost
  of a request stops growing. Claude keeps the facts but not the earlier preview images,
  and may render a sprite again. The spend meter counts the summary's cost and the higher
  prices of Claude Haiku 5.5 for a prompt over 100 thousand tokens.

  The key is asked for once, checked with Anthropic when it is saved, and handed to the
  system keychain. A key Anthropic rejects is not stored and the studio says why (wrong
  key, no permission, or not tied to one workspace); when the check cannot be made, for
  example offline, the key is stored and the studio says it could not be checked. A key
  from `ANTHROPIC_API_KEY` is not checked. A key pasted into the
  conversation is refused, anything shaped like a key is removed from errors and logs
  before they are shown, and the key is sent only to `api.anthropic.com`. The docs say
  plainly what a keychain does not protect against (programs running as the same person)
  and recommend a key made for the studio with a low monthly limit.

  The window shows a page served on `127.0.0.1` only, on a random port held exclusively.
  The link that opens it works once, every API request needs the session token it is
  traded for, and the page is served with a Content-Security-Policy that allows only its
  own script. The Claude SDK, the window and the keychain library are an optional extra
  (`uv sync --locked --extra studio`); the MCP server imports none of them. There is no
  installer yet. See `docs/STUDIO.md`.

  For working on the studio itself, `scripts/studio_demo.py` runs the real app against a
  scripted stand-in for the model, with no API key and nothing sent anywhere, in a
  throwaway workspace.

### Changed

- **A misplaced effect layer is refused with both addresses and the way forward (issue
  331).** `cast_shadow` and `glow` already refused to write into a layer that was not
  directly below its subject; the message now gives the layer's address and the subject's,
  and says what to do. In the same group it names the exact `move_layer` index; across
  groups, where `move_layer` cannot help, it says to pass a different `new_layer` name, or
  to `remove_layer` the layer and apply the effect again on each frame it held. Compatibility
  note: a file made before the fix can hold an effect layer outside its subject's group. It
  is refused, not moved, because moving it would change frames that were already drawn.
  See [Effect layers](docs/TOOL_NOTES.md#effect-layers-where-they-go).

- **The three things called an outline are named apart** (#258). The filled silhouette
  has to exist before `shade_region_by_light`. The keyline (`outline_smart`, or
  `add_outline`) comes after shading, and a later shade still has to be scoped or it
  repaints that keyline. A keyline off the ramp fails palette conformance;
  `outline_smart` takes its colours from the ramp. `normalize_edge_runs` only tidies an
  edge that is already there. The server instructions and the shading showcase say the
  same order. No tool's behaviour changed.

- **`validate_sprite_for_game_export` describes each criterion** (#286). Every argument
  is named in the tool description, including the lowercase colour-mode strings
  (`rgb`, `gray`, `indexed`, `tilemap`), what a path is relative to, and what leaving
  a criterion unset means (that check is not enforced). The checks themselves are
  unchanged, and `validation.passed` is still the verdict.

- **`generate_ramp` names its curve options** (#279). The description now says what
  `sat_curve` does (`linear` scales saturation from end to end, `peak` holds it in the
  midtone) and what `easing` does (`linear` steps HLS lightness evenly, `perceptual`
  bunches the dark steps). An unrecognised value was already refused by name; the
  colours a valid call returns are unchanged.

- **`draw_pixel_map` and the `shade_facets` ramp route send the map as strings (issue
  254).** The map used to be expanded in Python into one table entry per pixel, 62 to 73
  bytes of script for each map character, which was most of the cost of a large map. The rows
  are now sent as strings and decoded inside Aseprite. Measured on one machine, median of
  3: a 256x256 map's script went from 4,256,977 bytes to 130,450 and from 1.249 s to
  0.269 s, and a 128x128 map's from 1,099,029 bytes to 80,786 and from 0.462 s to 0.223 s.
  The pixels written, the counters, the order, the selection clipping and the refusals are
  unchanged. A map still costs one character per pixel in the call, so the README and the
  tool description now give the practical ceiling, about 128x128 (one call draws at most
  65,536 pixels), and the routes for larger art: `scale_sprite` with `method="nearest"`,
  the tile tools, `mirror_layer` and `draw_symmetric_pixels`.

- **`assess_sprite` and the bundle gate take `subject="tile"` and `"icon"` (issue 253,
  continued).** `"icon"` is judged as a prop: one object, no limbs, so the limb and keyline
  readings are withheld. `"tile"` is judged as a prop and also withholds the three readings
  about where the art sits on the canvas (how much it fills, whether it is centred, whether
  it touches the border), because a tile fills its canvas edge to edge on purpose; and in
  `assess_sprite` only, it turns on the wrap-seam measure (`check_tiling`). `assess_frames`
  and the `export_game_asset_bundle` gate only withhold: neither turns the measure on, and
  neither gains a reading, so neither can refuse what the default would have passed. With
  the default subject nothing in the output changes except one sentence: the "masses have
  fused" reading now ends by saying it assumes a figure with limbs and naming
  `subject="prop"`. `portrait` is not added, and the readings other than these that carry a
  subject assumption are not changed, so #253 stays open for those. The 0.11.0 entry that
  added `"prop"` left it open for these values. See the
  [README](README.md#tool-catalogue) rows for `assess_sprite` and `export_game_asset_bundle`.

- **Compatibility, studio conversations (issues 254, 253, 262).** The descriptions of
  `draw_pixel_map`, `assess_sprite`, `export_game_asset_bundle` and `surface_emission`
  changed. No tool's name or input schema did: `subject` was and remains a plain string
  argument, and the new values are only listed in its description (compared across all 166
  tools against the previous commit; the history fingerprint, which covers the model and
  each tool's name and schema, is identical). So a saved studio conversation is not reset:
  it keeps what was said, drawn and called, but not its earlier thinking, which is tied to
  the wording it was written under, and its first request writes the prompt cache again,
  once.

- **"Could not locate Aseprite" says where it looked, for the platform it is on (issue 289,
  pull request 335).** The message names the two names searched on `PATH`, lists each install
  location checked, says whether `ASEPRITE_PATH` was unset or set but empty, and gives an
  example path for the running platform. macOS and Linux locations were added (a per-user
  `~/Applications` and Steam on macOS; the three Steam roots under the home
  directory on Linux). Compatibility note: only the running platform's install locations are checked
  now. Before, one list was tried everywhere: the four Windows paths, the macOS
  `/Applications` path, `/usr/bin/aseprite` and `/usr/local/bin/aseprite`. Windows no longer
  looks in the macOS path, `/usr/bin` or `/usr/local/bin`; macOS no longer looks in the
  Windows paths or `/usr/bin` (it still checks `/usr/local/bin`); Linux no longer looks in
  the Windows paths or the macOS `/Applications` path. A set
  `ASEPRITE_PATH` still wins and never falls back. Pull request 335 added the list of
  searched locations and the per-platform example; the per-platform lists build on it. See
  [Finding Aseprite](docs/TOOL_NOTES.md#finding-aseprite-the-locations-checked).

- **`surface_emission` refuses or tightens a source that matches the ramp (issue 262).**
  Compatibility note. With `source_tolerance` left at its default, a `source_color` equal to
  a ramp step is refused before anything is written, and one that is only near a step sets
  `source_tolerance` to just under half the distance to the nearest step (a pixel exactly
  halfway is surface) and says so in `warnings`. A source or ramp entry given as `index:N`
  is not checked, because an index has no colour until the file is open; the result says
  so.
  Both used to proceed with a warning, and the first spread the light from every pixel of
  the surface (an armoured torso turned orange, with no undo). Passing `source_tolerance`
  still proceeds, with a warning, which keeps a white-hot core on the ramp's top step
  working. See
  [`surface_emission`](docs/TOOL_NOTES.md#surface_emission-a-source-that-matches-the-ramp).

- **Refusals from `generate_ramp`, `ramp_between`, `shade_region_by_light` and colour
  parsing state the value received and what is accepted (issue 261).** `sat_curve` and
  `easing` name the value given and both choices with what each does; `ambient`, `rim`,
  `light_z`, `bulge` and `tolerance` name the value and the range; a value is echoed in at
  most 80 characters, then cut with its full length given; a ramp that is too short
  says how many colours it had; an unparseable hex or `r,g,b` colour says what the format
  is. The checks and the values accepted are unchanged.

- **The studio's default effort is low (issue 320).** Medium and high remain selectable.
  Conversations keep the effort they were made with, and their history still replays; one
  saved before the effort was recorded reopens at medium, the default it was made at.
  Measured runs of the same prompts at each setting, and what they do not show, are in
  [What a studio piece costs](docs/STUDIO_COSTS.md#effort-and-model-measured-issue-320).

- **A layer name shared by several layers is refused, not guessed (issue 305). Compatibility
  note.** Until now a `layer` that was a name two or more layers share (a duplicated layer,
  or one in each of two groups) quietly took the bottom-most match, which was not
  necessarily the layer meant. It is now refused with the address of each candidate, for
  example `2 layers are named 'body'. Pass one of these as layer instead: '#1', '#3/1'
  (inside group 'Group').` A string that is one layer's name and another layer's address is
  refused as ambiguous, and the message says which address to pass. A name only one layer has
  behaves exactly as before, as do no layer and a number. Calls that relied on the silent
  choice need the address, or a rename first. The same rule applies to the name of an
  effect layer: the effect tools refuse one that several layers share. The exports (`export_spritesheet`'s
  `layer` and `ignore_layer`, and `export_layer`) select by name only, so a shared name is refused there and an address
  is not supported; rename one of the layers first.

- **The per-tool showcase moved out of the README into `docs/TECHNIQUES.md`.** The nine
  worked examples (shading along a ramp, the timing of a throw, per-cel ordering, palette
  reduction, a lit room, palette cycling, a scaffolded one-shot, smears, scaffolded assets)
  are worked technique examples rather than hero art, and each now says which tools it
  demonstrates and which script in `scripts/showcase` builds it. The README's gallery is the
  studio set and the MCP set, with one paragraph linking to the new page. The generators,
  their images, their rows in `scripts/verify_showcase.py` and the tests that read them are
  unchanged.

- **`paint_tile_pixels` refuses tile 0.** The empty tile is never drawn, so paint written
  there would not show; the refusal says to add a tile with `add_tile` and paint that one.

- **`apply_operations` refuses unknown keys.** An operation with unknown keys beside
  `op` and `args` is refused, naming them; it used to ignore them.

- **Studio: a review pass is at most 6 model steps, not 12.** A pass is a look, a fix or two
  and a look back; one that would redraw is a turn of its own.

- **Studio: a saved conversation is matched by the model and the tools, not the wording.**
  A history is replayed when it was made with the same model and the same tool names and
  argument schemas. A change only in the wording of the system prompt or of the tool
  descriptions keeps the history, without its thinking blocks, which are tied to the
  wording they were written under; a change of the tools starts fresh, as before. Every
  conversation saved before this version resets once, as a transcript only.

- **Tool descriptions are shorter.** `remove_stray_pixels`, among others, keeps its
  behaviour and its arguments with a shorter docstring; `docs/TOOLS.md` is regenerated.

- **Pattern exports: what they accept and write.** `export_frames`, `export_layers` and
  `export_tags` take only `{frame}` and `{tagframe}` (with digits), `{duration}`, `{layer}`,
  `{group}`, `{tag}`, `{innertag}`, `{outertag}`, `{title}`, `{name}` and `{extension}`.
  `{slice}`, offsets such as `{frame+1}`, `{path}`, `{fullname}`, unknown words, other
  letter case and unbalanced braces are refused. One call writes at most 10,000 files, each
  is checked for an existing file on its own (`overwrite=True` replaces them), two items
  that would share a path are refused naming both, and the result lists `files` and
  `count`.

- **`{group}` in a layer export is the group the layer is in.** For a group layer it was
  the group's own name; it is now the group that holds it, empty at the top level.

- **`export_layers(include_hidden=True)` now exports hidden layers.** It left them out.

- **`export_tags` on a sprite with no tags is refused**, with a message to add a tag,
  instead of exporting every frame under an empty name.

- **`draw_pixel_map`: the description and the refusal of a ragged map.** The description
  now says first that a `.` or a legend value of `transparent` leaves the pixel alone, that
  `#00000000` in the legend erases it, and that every row must be as long as the others. A
  ragged map is still refused, never padded, but the message now names every bad row (at
  most 12, then a count of the rest) with its length and whether it is long or short, and
  measures them against the width most rows have, not the first row's. When widths tie, the
  first row with one of the tied widths decides and the message says so; empty rows are
  reported first, count and place, and never set the width, and a map of only empty rows
  is refused.

- **Studio: the stage is painted as whole-pixel fills.** The sprite, tiled copies, onion
  skins and the reference image are each one pattern fill on whole device pixels instead of
  a scaled image, which removes a faint diagonal seam seen where the browser drew the
  image as two triangles. The page's own `open` and `close` are now `openFile` and
  `closeFile`, so they no longer hide the browser's.

- **Studio: the tool strip, the options bar and the status bar.** The tools sit in groups,
  with the shape tools and the selecting tools each sharing one place that shows the one
  used last and opens the others from a corner button. The tool options are one row at
  one height whichever tool is chosen, and what does not fit goes into a **More**
  popover. The status bar gains the zoom, the selection's size, and the layer and frame
  being drawn on, each in a place of its own, so showing or hiding one (the stroke's
  pixel count, **Saving**) moves none of the others. Esc closes the innermost open flyout,
  **More** popover or View panel, one at a time, before it does anything else.

- **Studio zoom and wheel.** The zoom now runs from 12.5% to 6400% (it used to start at
  100%), so a large sheet can be seen whole. The wheel adds small turns up before it
  steps a level, at most one level an event, and a pause or a change of direction starts
  the count again: a mouse notch is a level and a trackpad swipe a level or two, where a
  swipe used to run to either end of the range. Every zoom keeps the pixel under the
  pointer where it was, the pan cannot take the sprite out of sight, and a step passes
  over levels that would look the same on the screen (at 400% display scaling, 25% and 50%).

- **Studio: `opened.json` is bounded and must be a plain file.** The note of what was
  open is ignored when it is over 4096 bytes or is a link, like the studio's other records,
  and the studio opens nothing from it then. `ASEPRITE_STUDIO_UNDO_MB` accepts ASCII
  digits only; a value written in other digits is refused like any other bad value.

- **Studio review passes look harder.** A pass is its own undo step, so Undo takes back
  the review and keeps the turn, and it stops after 12 model steps. It shows each frame in
  colour, in value, as a silhouette and at the size a player sees it, attaches the pixel
  map for a frame up to 64 by 64, quotes the request, looks at up to three frames, and
  asks Claude to name up to three faults, most serious first, before editing. It is
  skipped, with a notice, when what is left under the spending limit is less than the last
  pass cost.

- **Studio `--fresh` starts a new conversation and keeps the others.** It used to
  discard the saved one. Because the prompt and the tool list changed, a conversation
  saved by an earlier studio comes back as a transcript only, once: it is shown, Claude
  starts fresh, and the window says so.

- **Studio undo no longer lives in a temporary folder by default.** The temporary folder
  is now the fallback for when the workspace history cannot be used or locked.

- **Aseprite is started without API credentials in its environment.** Any variable whose
  name begins with `ANTHROPIC_` is left out of the editor's environment. Aseprite has no
  use for one, and its extensions run in batch mode too.

- **Godot SpriteFrames exports preserve tag playback** (#291). Reverse and ping-pong
  directions now determine frame order, without duplicated ping-pong endpoints. Returning
  frames retain their durations and share atlas textures. Finite repeat counts disable
  looping; counts above one warn that the animation plays only once. On re-export,
  non-forward tags and finite repeats therefore produce different frame lists or loop
  flags. Untagged sprites and tags without finite repeats still respect `default_loop`.

### Removed

- **Four showcase GIFs nothing showed.** `docs/assets/showcase/zorder.gif`, `dungeon.gif`,
  `attack.gif` and `smear.gif` were committed and byte-compared by `verify_showcase.py` but
  linked from no page and read by no test. They are no longer committed or compared (a full
  run is 33 files, 32 regenerated and the pinned screenshot); `zorder.py`, `dungeon.py`,
  `attack.py` and `smear.py` still write them into their workspace. The other generator
  pieces stay for now: each README section they illustrate documents a tool with no
  counterpart in the studio or MCP sets, and `orb.png`, `dungeon.png`, `golem.png`,
  `item_sheet.png`, `assets/skeleton.png` and `lava.gif` are reference data for tests in
  `tests/test_figure.py`, `tests/test_ramp_lint.py` and `tests/test_gif_loop.py`.

### Security

- **File names built from a sprite's content could leave the workspace or replace files.**
  Aseprite filled placeholders such as `{layer}` and `{tag}` into the names of files it
  saved, after the server had checked the path, so a layer, tag or slice name could carry
  an export out of the folder named, out of the workspace, or into the studio's folder,
  and offset forms such as `{frame+1}` replaced existing files without `overwrite=True`.
  Affected: `export_layers`, `export_tags`, `export_frames`, `export_png`, `export_gif`,
  `export_tag_gif` and `save_sprite_as`, all present in v0.11.0, so the released versions
  that have them are affected. Fixed by never giving Aseprite a name with a brace. The
  server expands a pattern itself into the full list of literal paths, each goes through
  the sandbox and the no-clobber check, one script writes exactly those files (into a
  private folder, see the next entry), and the files that appear are compared with the
  list. `lua_path` and every single-file
  output refuse any `{` or `}`, and `run_cli` refuses one in every argument except a layer
  or tag name given directly to a name flag (`--layer`, `--tag`, `--ignore-layer`,
  `--frame-tag`, `--import-layer`), which Aseprite matches as written. So layer and tag
  names that contain braces work with `export_layer`, `export_tag_gif` and
  `export_spritesheet`. On Windows, `"<>|?*` and control characters are refused up front in
  patterns, names and paths, naming where they came from. Nothing is created before the
  checks pass, and empty folders made by an export that fails are removed. An export that
  fails part way raises `ExportError` listing the files written and the files missing, and
  a Lua error raised as a table now reads as text. **Behaviour change:** a sprite whose own
  filename has a brace (such as `{tag}.aseprite`) can no longer be opened by the script
  tools; rename the file. A layer, tag or group name that contains a path separator, a
  brace or a NUL, or is `.` or `..`, is refused when it would be part of a name.
  `list_sprites` and the no-clobber check also skip a reserved folder, so neither names a
  file inside `.studio`.

- **Pattern exports no longer leave a gap between the path check and the write (issues 317
  and 316).** `export_frames`, `export_layers` and `export_tags` checked every planned path
  and then had one Aseprite script write them, which for a long export left another process
  time to create a target the check had found free, or to swap a destination folder for a
  link out of the workspace. Aseprite now renders into a private folder made for the call
  in the system's temporary folder, outside the workspace, and the server copies each file
  into place itself. After the render the folder must still be the one that was made and
  hold exactly the expected ordinary files (no link, junction or second name), or nothing
  is placed. With `overwrite=False` each name is created exclusively and never through a
  link, so a file or link that appeared while the export ran is refused and not replaced;
  with `overwrite=True` the copy is written to a temporary name in the destination folder
  and moved onto the target (the temporary name is removed on every error, but a killed
  process can leave one named `.asemcp-<hex>.tmp`, which is safe to delete), so a link at
  the name is replaced and never written through, and a destination that is a hard link is
  replaced while its other names keep their old contents.
  Each destination folder is checked against where it was planned to be before and after
  every file, and held open without following a link where the platform allows it (Linux
  and macOS, the latter untested); a file found outside its folder is deleted again and the failure says where
  it was. Two output names that are one file on disk (a case or 8.3 short-name difference
  the name check did not know about) are refused, naming both items (issue 316). Behaviour
  changes: a pattern export whose render fails or times out now leaves the destination
  untouched, where the files written before the failure used to stay; on a placement
  failure `overwrite=False` removes what it placed and says "Nothing was exported" only
  when that is verified, naming any file it could not remove, and `overwrite=True` stops
  and lists the files written, any that another program changed after they were placed (left
  as they are), and the files missing. A destination path over 260
  characters now works where Windows long paths are enabled (measured with
  `LongPathsEnabled=1` only). Pattern exports cost about 0.6 to 3 ms more per file (1 to 6 s
  more for 2000 frames, measured on one Windows machine); the larger figure applies when
  the workspace and the temporary folder are on the same fast drive. A pattern export is
  refused when the temporary folder is inside the workspace, however it is reached: for
  example when `TMP`, `TEMP` or `TMPDIR` is set to a folder in it, or when the workspace is
  a drive root or a home folder, which holds the usual temporary folder. Set them outside
  the workspace.
  Without `overwrite` an export is all or nothing: if another program deletes or replaces
  any file the export has placed before it finishes, every file it placed is removed again
  and the error names the cause. With `overwrite=True` on Linux and macOS, a destination
  that is a symbolic link (to a file or a folder) is replaced itself and the link's target
  is never written to; Windows refuses to replace a junction and the export reports it. While an export runs other programs can read the files already
  placed, but on Windows the destination folder and those above it cannot be renamed or
  deleted, and a placed file another program deletes, moves or replaces before the export
  finishes fails the export, naming it. The copies are not flushed to disk before the
  export returns, as Aseprite's own saves were not. Single-file exports and saves still write straight to the final path
  (issue 348). See [`SECURITY.md`](SECURITY.md) and
  [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

- **A `\\?\` or `\\.\` path could reach a reserved folder under
  `ASEPRITE_MCP_ALLOW_ABSOLUTE=1`.** The prefixes (and `\\?\UNC\`) are now taken off for the
  comparison with the reserved folder, so a path in that spelling into the studio's folder
  is refused as the plain spelling is. The path returned is unchanged. The reserved folder is also
  recognised by file identity (the folder itself and each folder above the path are
  compared with it), so other names for it (`\\localhost\C$\...`,
  `\\?\UNC\...`) are refused under that setting. The bug predates the pattern export
  change.

### Fixed

- **Studio: a floating transform hid the layers under the place it came from, and drew
  over layers that should cover it (issue 310).** The stage is the server's render of every
  layer, so the lifted area could only be shown as the checker and the float was drawn over
  everything. Once the lift is read the page now asks for the frame split around the layer
  and shows the layers below through the lifted area, the layers above over the float, and
  the layer with the moved pixels as the write will put them (each pixel with any alpha
  replaces what the layer had, a fully transparent one leaves it) at the layer's opacity.
  The page blends with a port of Aseprite's integer normal blend, so the floating
  picture and the held result equal the stage after the write; during a handle drag, partly
  transparent pixels of the sketch can be one level off until release. The studio checks
  every split against the stage's own render, and anything that does not match exactly keeps
  the checker: a hidden lifted layer, a tilemap or reference layer, a blend mode other than
  normal on it or a visible layer above it, a cel z-index, more than 8 visible layers above
  with anything on the frame, an indexed sprite with a visible layer or cel below full
  opacity, a sprite over 65,536 pixels or of unreadable size, or an answer over 4 MiB.
  Layers inside groups, a Background, a reference or tilemap layer elsewhere, cel opacity
  above, and grayscale with translucency split exactly. The
  pictures never hold up the move. See [Transforming a selection](docs/STUDIO.md#transforming-a-selection).

- **`cast_shadow`, `glow` and `add_drop_shadow` on a layer inside a group (issue 331).** The
  effect layer was put at the top level, outside the group, and a later frame was then
  refused because that layer was not directly below its subject. It now goes inside the
  group, directly below the subject, so hiding the group hides the effect, and
  `cast_shadow` and `glow` reuse it on later frames. Checked by running the three tools on a
  layer in a group, on two frames. Subjects at the top level behave as before, and no
  showcase script uses a group.

- **Tests for `flip_sprite` (issue 288).** `flip_sprite` had no test that a pixel moved,
  and `"vertical"` was never exercised. A test now flips a sprite with two layers and two
  frames, odd and unequal in size so an off-by-one or swapped axes shows, and checks every
  pixel against its mirror for both directions, and that flipping twice restores it. No
  behaviour change.

- **`cast_shadow` with a ground layer and a subject that share a name (issue 305).** The two
  were compared by name, so a ground layer and a subject with one name were refused as the
  same layer. They are compared as layers now, and only the same layer is refused.

- **Studio: layer, frame, tag, palette, colour and transform changes are stamped (issue 328).**
  Every manual route but an export and a new sprite now sends the file's stamp, as a stroke
  does. If the file was changed outside the studio meanwhile, the change is refused, nothing
  is applied, and the file is read again with the outside-change notice, instead of landing
  on whatever layer now sits at the address it named. Changes are not sent while a read
  again is under way.

- **Studio: a failed file open no longer leaves the canvas refusing strokes (issue 328).**
  When opening another file failed over one whose read-again it had superseded, the first
  file stayed on the stage still marked as being read again, and every stroke on it was
  refused until it was opened by hand. It is read again now.

- **The private scratch folder is removed at exit (issue 328).** When `TMP` or `TEMP` holds
  a brace, the server keeps its scratch files in a private folder it makes; each start that
  did so used to leave one behind. The folder and what is in it are removed when the process
  exits.

- **Studio: a write the server never answers held every write behind it (issue 304).** A call
  now gives up after a little more than twice the time Aseprite is allowed for one run, and
  counts as failed. One message says "The studio did not answer in time, so it may or may not have
  been kept.", the line moves on, the frame is read from the file again when nothing else
  is waiting and the write was to the frame on the stage, and an answer that comes in later
  is ignored.

- **Studio: a stroke drawn on top of a refused write was sent anyway (issue 306).** A stroke
  worked out from pixels a waiting write was going to put there carries that write; if it is
  refused, the stroke is not sent and the person is told to draw it again.

- **Studio: the stage stood in for the layer of a sprite whose cels were not fully opaque
  (issue 307).** For a large one-layer sprite the page now takes that shortcut only when the
  server says, from the file, that every cel is at full opacity; anything else reads the
  layer.

- **Studio: a thin ellipse lost its top or bottom row.** The ellipse tool decided each
  pixel by the position of its centre, so a box such as 2 wide by 8 tall had an empty top
  row and the outline stopped short of the box. Every row now keeps at least its centre
  pixel and the ellipse touches all four sides of its box.

- **Studio: dragging a large shape listed every pixel of its box on every move.** On a
  sprite of thousands of pixels a side this made the drag slow and used a great deal of
  memory. The points worked out are now bounded, and a shape too large to put down is shown
  as its box.

- **Studio: a freehand stroke that filled up kept different pixels when it was drawn
  fast.** A long move with a large brush is worked out a row at a time, and when the stroke
  reached the 20,000 pixels one write can carry, it kept the first rows of the whole move
  instead of the pixels the brush reaches first along its path, which is what a slower
  stroke keeps. It now keeps those, however fast the stroke was drawn.

- **Studio: a stroke fetched the frame twice.** After a write the stage read the frame
  back and the frame strip then asked the server for the same picture for its thumbnail;
  the strip now uses the stage's read.

- **Studio: Shade wrote a colour worked out from another layer.** It read the colour
  under the pointer from the picture of every layer, so on a pixel that only a lower layer
  showed it stepped that layer's colour and wrote the result onto the layer being drawn on.
  Shade, the fill's area, the eraser and the picker's **This layer** mode now work from the
  pixels of the layer being drawn on.
  - For a sprite of up to 65,536 pixels the layer is always read, a one-layer sprite
    included, since the opacity of a cel can make the picture differ from it. The read is
    made in the write line, so it finds the file as the earlier writes left it, and the
    page's own writes are added in the order they were saved. Shade, the eraser and fill
    wait for the read.
  - Undo, Redo, a layer action, a transform, a palette change, a turn of Claude's, a
    write that was refused or failed, and a write to another frame of the layer (the two
    may share a cel) let the layer go as they start, and while any such change waits in the
    line no tool works from it. After one, the stage's picture is older than the file until
    the frame is read again, so it is shown and not drawn on; drawing on it reads the frame
    again and says "The file changed, so the frame is being read again."
  - On an indexed or grayscale sprite the file keeps the nearest palette colour or grey to
    the one sent, so every write lets the layer go and the next tool use reads it again.
    The same goes for a sprite whose colour mode is not known. On RGB a write is kept as
    sent.
  - No layer is read while the animation plays; after stepping through frames it is read
    about 300 ms after the stage stops, or at once when a tool needs it.
  - Shade is off, with the reason shown, on a sprite of more than 65,536 pixels with
    several layers, and on a tilemap layer. On a larger sprite of one layer, Shade and the
    picker work from the picture on the stage (on an indexed or grayscale sprite only once
    it has been read again from the file since the last stroke), which is wrong when the
    cel's opacity is under 255, a known limit.

- **Studio: the eraser made undo steps that changed nothing.** It wrote every pixel its
  stroke crossed, so a stroke over pixels the layer did not have was still written, and
  the server kept it as a step. It now erases only what the layer has. On a sprite over
  65,536 pixels with more than one layer it reads the box the stroke covers first (a box
  over 65,536 pixels, or a read that failed, erases as drawn), and the picker's **This
  layer** mode picks nothing there and says to turn the mode off.

- **Studio: a second touch lost a stroke.** A second finger, or a pen or another mouse
  button during a stroke, replaced the stroke under way: the part drawn so far was painted
  on the stage but never sent. Only the pointer that began a stroke is heard until it
  ends, and the stroke also ends, and is saved, when the browser takes the pointer or the
  window loses focus.

- **Studio: a frame that failed to read blanked the canvas.** The picture was set to
  nothing, after which nothing could be drawn until the file was opened again. The last
  picture stays, with a note and **Retry**.

- **Studio: pixels were blurred at display scalings such as 125%.** The sprite was
  placed on fractions of a screen pixel. It is now placed on whole device pixels at every
  scaling.

- **Studio: a shape too large to save was drawn first and refused after.** A shape over
  20,000 pixels was painted on the stage and then refused when it was written. The pixels
  are counted as it is dragged, and one that is too large is refused whole when it is let
  go, with nothing drawn. A freehand stroke stops at the limit with a notice.

- **Studio: a shape's preview was not the shape that was saved** with a brush larger
  than one pixel or with mirroring on. The preview is now worked out the same way as the
  pixels that are written.

- **Studio: a paste queued on a selection that was then replaced** still went ahead where
  the old selection had been, and took the selection from the one the person had drawn
  since. It is now dropped, like any other change asked about a selection that has been
  replaced, and a paste asked with no selection still lands where the copy came from.

- **`set_tiles` reported cells it had not placed.** `placed` was the length of the list
  it was given, so an entry off the grid or naming a tile that does not exist was skipped
  and still counted. `placed` is now the cells actually written and `skipped` the entries
  left out, so a caller can tell a partial write from a whole one.

- **Studio: a request whose numbers were not whole numbers in range** answered with
  Python's own message; it now names the number and the range. `/api/tilemap` takes
  `column` and `row` and returns the one cell, so picking a tile no longer reads the
  whole map. A tile whose pixels failed after the tile was added now refreshes the page
  state, as a success does, and a brush swapped on a square-tiled layer loses the swap on
  a layer whose tiles are not square.

- **Studio: changes to a selection could act on pixels a change before them had not yet
  written, and the selection moved even when its write was refused.** A move, flip, turn,
  scale, Delete, paste or copy read the layer first and queued its write afterwards, so a
  second one begun in between (a held key repeating, or Delete or Ctrl+V pressed while a
  turn was still reading) worked from stale pixels, and an earlier change could overwrite
  a later one. Each now reads and writes as one job in the page's single write line, so
  they are applied in order and nothing can come between the read and the write. A copy
  or a drag begun during a turn is no longer refused; it takes its turn. The selection,
  and the pixels of a pasted area, follow the write only once the server has accepted it,
  so a write the server refuses (a 409 while Claude is drawing, say) or one over 20,000
  pixels leaves the selection and the picture as they were.

- **`rotate_sprite` with 270 now rotates.** The angle was passed to Aseprite's Rotate
  command as given, and the command ignores 270 without an error, so the call reported
  success and changed nothing. Three quarter turns are now sent as one quarter turn
  back, which is what the command takes.

- **Tile flips survive reading and writing a tilemap** (#260). A tilemap cell can draw its
  tile mirrored or turned, but `get_tilemap` read only the tile index and `set_tile` /
  `set_tiles` wrote only the index, so writing back what was read un-flipped every
  flipped tile and changed the art while both calls reported success. `get_tilemap` now
  adds a `flips` list of the flipped cells, and `set_tile` and each `set_tiles` entry take
  `flip_x`, `flip_y` and `flip_d`. `tiles` is still a grid of plain indices, a tilemap
  with no flipped cell reads exactly as before, and a write without flips still leaves
  the tile unflipped. A `set_tiles` entry whose flip is neither a boolean nor null is
  refused before Aseprite is launched.

### Docs

- **Why the server does not use `app.useTool` (issue 259, closed as not planned).**
  `docs/HEADLESS.md` records the measurements on Aseprite 1.3.18.6 in batch mode: the tools
  and the selection work, the default ink blends where a direct write stores the exact
  value, `Ink.SHADING` ends the process with a segmentation fault, symmetry set through
  preferences was not shown to work, the cel is trimmed to what was drawn, and 4,096 calls
  took 0.056 s against 0.001 s. It states why direct writes stay (one shared selection mask,
  `masked_out`; pinned stored values and cel geometry; shading, dithering and gradients
  hand-written regardless) and what would reopen it (pixel-perfect freehand).

- **Tool notes (issues 258, 279, 286).** A new page, [`docs/TOOL_NOTES.md`](docs/TOOL_NOTES.md),
  written from the implementation and checked by running the tools. It names the three
  senses of "outline" (the form boundary, the keyline, the edge cleanup), gives the rule
  that a shading pass after a keyline must be scoped with `base_color` and a tight
  `tolerance`, with the measured cost of an unscoped one (the keyline is shaded away) and
  of an off-ramp keyline (`palette_conformance` 1.0 to 0.86), and records that the showcase
  scripts follow it. It lists the accepted values of `generate_ramp`'s `sat_curve` and
  `easing`, what each does, with an example. And it describes each criterion of
  `validate_sprite_for_game_export`: what is checked, when it fails and how to fix it, the
  exact colour-mode names, and the three soft warnings. Linked from the README's contents,
  tool tables and the shading example in the technique examples. No behaviour change.

- **Every release gate step has a time limit.** A test once waited on a server that never
  stopped and the editor step sat at 93% for eighteen hours without failing, because a hang
  looks like progress. `scripts/release_gate.py` now stops a step that runs past its limit
  (an hour for the editor tier, 20 minutes for the pure tier, 10 for the build, 30 for the
  showcase, 5 for the rest), kills the step's whole process tree, reports it as failed with
  the last lines of its output, and exits 124. `--step-timeout SECONDS` and
  `--timeout-scale FACTOR` change the limits and neither can switch them off. The editor
  step also has pytest print the stack of any test that runs over five minutes. A new
  test, `tests/test_studio_live.py`, drives the studio over HTTP against a real Aseprite.

## [0.11.0] - 2026-11-26

Thirteen tools since 0.10.0, 165 in all, and the server now says more about what it
measured and what it refused. The new tools are `apply_color_curve`, `cycle_palette`,
`draw_pixel_map`, `export_motion_trail`, `import_spritesheet`, `list_palette_usage`,
`normalize_edge_runs`, `scaffold_cycle`, `seam_occlusion`, `shade_facets`,
`squash_stretch_pass`, `surface_emission` and `validate_asset_against_spec`. `assess_sprite`
grew fields that say which findings are defects and how a drawing was made, and
`render_preview` can return the value and silhouette views beside the colour one.

Three changes alter what an existing caller sees, which is why this is a minor release and
not a patch. A refusal now reaches an MCP client with its message, where it used to arrive
as a bare "Error executing tool". `export_game_asset_bundle` assesses the art first and
refuses a sprite with a measured defect. `health_check` reports the real version: its
`version` field read 0.9.0 through the whole of 0.10.0, and the server version in the MCP
handshake was empty; both now follow `pyproject.toml`, and a test holds them to it.

The rest is fixes found by using the tools: indexed sprites with a Background layer,
grayscale colour conversion, export sizes with no bound on them, and reports that named the
wrong frame or stayed silent about what a pass skipped.

### Added

- **`assess_sprite` says which findings are defects, and can be told the subject is a
  prop** (#256, #257, #255; #253 in part). The server already split its readings into
  defects (the ones that scored as faults against sprites known to be good and bad) and
  observations (everything else), because `export_game_asset_bundle` refuses a bundle on
  the first kind and only lists the second. `assess_sprite` computed that split and
  returned a flat `readings` list, so anyone gating on it had to treat every observation
  as a failure. It now also returns `defects` and `observations`, each a list of strings.
  Together they hold every entry of `readings` exactly once (the indexed-palette, ramp,
  colour-vision and seam notes included), each in its `readings` order, and `readings`
  itself is unchanged, so a caller that reads it keeps working.

  `assess_sprite` and `export_game_asset_bundle` take a new `subject` argument:
  `"character"` (the default, and what an omitted argument means) or `"prop"`. The
  "masses have fused" reading and the keyline readings assume a figure with limbs and an
  outline to be missing, and a vase, a lantern or a bottle has neither: its narrow neck
  counted as a waist, so it was told to "separate the limbs". For a `"prop"` that reading
  and all three keyline readings (too thin, which is the defect, too heavy, and too
  little contrast) are withheld; the general findings, such as art touching the canvas
  border or pixels off a declared ramp, are not about the subject and still apply. Any
  other value is refused before Aseprite is launched or anything is written, and the
  refusal names both accepted values. A successful `assess_sprite` response carries `ok`,
  `frame`, `layer`, `width`, `height`, `metrics`, `readings`, `defects` and
  `observations`, and has no `subject` field; the bundle manifest's `assessment` section
  keeps its existing shape. With the default subject nothing else moves: the metrics, the
  order of the findings and every gate decision are as before.

  **Only `"prop"` is added, so #253 is addressed in part and stays open.** It asked for a
  hint with `tile`, `icon` and `portrait` as well, and for the other readings that carry a
  subject assumption to follow it; none of that is done here.

  Two reading sentences are reworded, and the numbers in them are unchanged. The
  isolated-pixel reading now says the metric looks only above, below and to either side,
  so a diagonal dither counts as isolated, and that `remove_stray_pixels` leaves it alone
  because it replaces a pixel only when none of its eight neighbours shares its colour,
  which is why running the tool after that reading can replace nothing (#255). The
  jagged-edge reading now says `normalize_edge_runs` only merges a lone one-pixel run
  between longer ones and declines consecutive one-pixel runs, a sawtooth included, so it
  may have nothing to change.

  `scripts/assess_prop_example.py` draws an outline-free vase and prints the `defects` and
  `observations` of both subjects side by side; it is a reproducible example, not a
  showcase generator. `tests/test_stdio_refusals.py` checks the refusal from the far side
  of the wire, through the real stdio client, and runs without Aseprite.

- **`squash_stretch_pass`: the contact edge stays where it is** (#90). Scaling a shape
  about its centre shortens it from both ends, so the thing lifts off the surface at the
  moment it should be pressed into it. Measured on a hand-built squash before this
  existed, the contact row rose from 56 to 54: the ball went *up* two pixels on impact.
  This pins the named edge ("bottom" by default, or "top", "left", "right") and preserves
  volume, so a squash widens by what it loses in height and a negative amount stretches
  instead.

  It deforms **each frame's own drawing**, which is what separates it from `tween_cels`:
  that one takes the first listed frame's drawing and resamples it across the rest, which
  is how an inbetween is made, where this is how an animation that already exists gets
  its weight. Resizing is nearest neighbour and the tool does not offer bilinear at all:
  measured on a 5-colour sprite, bilinear returned 50 colours and 40 semi-transparent
  pixels, so one pass would cost a sprite its palette and fringe its silhouette. A frame
  with nothing drawn on it is reported as skipped rather than failing the pass, and
  because widening is exactly what pushes a shape off the canvas and `drawImage` drops
  what falls outside without a word, the rows and columns lost are counted and reported.

- **`apply_color_curve`: remap every tone through a curve** (#92). The tonal control
  `adjust_brightness_contrast` lacks: brightness moves every tone by the same amount and
  contrast pivots them all around the middle, where a curve says what each input tone
  becomes, so the shadows lift while the highlights stay pinned, or one channel warms on
  its own. Points are `[[input, output], ...]`; between them the curve runs straight, and
  outside the first and last it holds their values.

  **A curve cannot add a colour.** It maps each input tone to exactly one output, so a
  sprite drawn in five colours comes out in five or fewer and no pixel becomes part
  transparent. That is what decided the other half of the issue, which asked for
  Aseprite's 36 convolution kernels as well: measured on the showcase orb, `blur-3x3`
  turned 5 colours into 89 and fringed the silhouette with 208 semi-transparent pixels,
  `blur-5x5` into 179, and `sharpen-3x3` into 101. Those destroy the palette discipline
  that makes pixel art pixel art, so the kernels are deliberately not exposed and the
  issue records the numbers.

  The curve is built in Python, so the arithmetic is tested without an editor, and the
  pass runs through the shared drawing path, so it is clipped to the selection, counted
  in `pixels_written` and resolved against an indexed palette like any other write.
  Aseprite's own `ColorCurve` was measured rather than assumed (linear between corners,
  truncating, holding the ends) and five tests hold the tool to the command's own output
  on a real sprite.

- **`render_preview(views=...)` shows the checks a pixel artist makes by eye.** An agent
  judging its own work can only make the checks it is shown, and it was shown colour
  alone. `views` lays the frame out side by side, labelled, from the same single
  launch: `color`; `value`, greys at each colour's own relative luminance (the WCAG
  measure `assess_sprite` uses, not HLS lightness, which calls pure yellow and pure blue
  equally light); `silhouette`, every drawn pixel black on white; and `actual`, the
  frame at 1x. On the death knight the silhouette is a black bell with ears and the
  cape is the same grey as the plate, which is what the assessment's fused-masses and
  1.2:1 keyline readings say in numbers. Transparency shows as a checkerboard, the
  panels share a scale fitted to 2048 px, and a sheet that cannot fit at 1x is refused
  rather than shrunk below the pixels. The server's instructions now ask for the views
  after every pass.

- **`export_motion_trail`: every frame of a motion composited into one image, the oldest
  faintest** (#77). The way to judge whether a whole motion reads: arc shape, spacing and
  squash are visible at once in a still that can be studied, where a GIF moves on before a
  defect can be seen and `export_onion_skin` shows only a few frames either side of one.
  Frame i of n is drawn at opacity 255 * i / n, so the last is opaque and on top; frames
  come from a tag, an explicit list in the order given, or the whole sprite. An opaque
  Background would bury every frame under the next, the last at full opacity covering the
  lot, so when there is one it is laid once underneath and the frames contribute their
  other layers. The scaled image is held to the canvas caps before anything is scaled.
  (163 tools.)

- **`import_spritesheet`: a sheet image becomes a sprite with one frame per cell** (#93).
  The inbound seam for art made elsewhere, a PixelPrep strip or a downloaded sheet, and the
  reverse of `export_spritesheet`. Aseprite's own Import Sprite Sheet does the slicing;
  `layout` is `horizontal` (one row), `vertical` (one column) or `grid` (rows, read left to
  right and top to bottom). A cell size that does not divide the sheet is refused, never
  cropped or padded, and the refusal happens in Python from the image header before
  Aseprite is launched, naming the sizes that would divide; an `.aseprite` sheet, which has
  no header Pillow reads, gets the same refusal once it is open. A cell that holds nothing
  still becomes a frame, and `empty_frames` lists them, so a grid's spare cells at the end
  are visible as such. A sheet with frames of its own (a GIF) is refused rather than sliced
  from its first frame. At most 4,096 frames: measured, 16,384 frames of 2x2 import in
  0.6s, so the cap is not about time but about a cell-size mistake on a large sheet asking
  for millions of frames.

  **An opaque indexed sheet keeps its Background, and with it the colour at the transparent
  palette index.** Measured while building this: the importer renders the cells onto a new,
  transparent layer, where that index means "no pixel", so on a PNG with no transparency
  whatever was drawn in palette entry 0 vanished (a whole frame of the test sheet). The
  layer is made a Background again with the fill set to that same index, which rewrites
  those pixels with the value they already hold. Restoring the Background with Aseprite's
  default fill instead painted them with an entry the palette did not have. (162 tools.)

- **`validate_asset_against_spec`: whether the sprite that got built matches the spec it
  was built from.** `validate_asset_spec` asks whether a document is well formed and
  `plan_asset_spec` what it would do; neither asked whether the artifact and the
  declaration agree, and that gap is where this project's worst bugs have lived. A figure
  shipped with no keyline because `add_outline` was pointed at a layer that had just been
  created and was empty, and every count in the result reported success.

  Structure only, like `build_asset_from_spec`: canvas, layer names including those nested
  in groups, frame count, tag names, slice names and palette capacity. The spec layer
  declares no pixels, so this verifies none; `assess_sprite` is where the drawing is
  judged. `verifiable` is returned separately from `ok`, so a spec that declares nothing
  checkable comes back ok and unverifiable rather than simply ok: "nothing was wrong" and
  "nothing was checked" must not read the same. The comparison itself is the pure
  `core.asset_spec.compare_to_built`, testable without launching Aseprite. 161 tools.

- **`assess_sprite` reports how a drawing was made**, as `metrics.craft` from the new
  `core.craft`: the size distribution of single-colour regions, which says whether colour
  was placed or painted; the run lengths down the silhouette's edges, which say whether it
  was drawn or ruled; how luminance distributes; and whether the darkest colour is the one
  bounding the drawing. None of the existing measures could say that three of the four
  reference pieces this project was being compared against are not pixel art: 85 to 96
  percent of their colour clusters are single pixels, and they carry 3,000 to 145,000
  colours.

  **It produces no readings, on purpose.** Three thresholds were written for these
  measures and the ranking gate over `tests/corpus` discarded all three the same day:
  singleton share AUC 0.619 with 132 discordant pairs, share in clusters of eight AUC
  0.674 with 116, edge variety AUC 0.168 with 277. Good art here runs 0 to 68 percent
  singleton regions and bad art 36 to 47, so the ranges overlap and the good side is the
  wider one; edge variety inverts outright, because a sprite sheet's panels have perfectly
  straight edges and are perfectly good art. The numbers describe a drawing and do not
  judge one, and a test pins that verdict so the idea is not tried again blind.

- **`black_floor` in `assess_sprite`'s ramp lints: how close a ramp's darkest step comes
  to pure black.** A ramp built with a wide `light_range` around a dark base can clip its
  first step to `#000000`, darker than any usable keyline, at which point the keyline
  stops being measurable; `ramp_chroma` cannot see it, because a step at pure black has no
  hue and so is not a grey step. It catches the three ramps that actually failed this way,
  which a test rebuilds.

  Reported, not judged. Asked to judge alone it fired on two of the eleven known-good
  showcase ramps, WOOD at `#060402` and RIBBON at `#000000`, and both are right: that art
  uses black as its own darkest value and has no outline to lose. A step at pure black is
  only a fault relative to a keyline, which a ramp does not know; where the keyline is
  known, `craft.ramp_floor_clears` makes the comparison.

- **`scaffold_cycle`: one named cycle, at the frame count the craft actually uses**
  (#91 item 2). `walk|run|idle|attack|hurt|death` at 8, 6, 4, 5, 2 and 6 frames, one tag
  per phase (`walk_contactL`, `walk_downL`, ...) rather than numbered poses, and
  durations shaped by `apply_timing_curve` instead of left uniform: walk comes out
  `[250, 100, 100, 100, 250, 100, 100, 100]`, attack `[240, 24, 200, 80, 80]`.

  Loop versus one-shot is the part that is easy to get wrong and was verified by reading
  the saved sprite back rather than by trusting the call: attack, hurt and death carry
  `repeats = 1` on **every** tag including the per-phase ones, because a per-phase tag
  left at 0 says "hold this pose forever". `validate_loop` is the independent check, and
  it behaves accordingly: it reports the wrap on `walk` and says nothing about `death`,
  because `tag_loops` is derived from `repeats == 0`.

  Added **alongside** `make_4_frame_idle_animation` and `make_8_direction_walk_template`
  rather than replacing them as #91 proposed. Removing a registered tool is a breaking
  change for every caller and belongs in a release decision of its own; what to do about
  the overlap is recorded on the issue.

- **`cycle_palette` and `list_palette_usage`: palette cycling, and the measurement that
  says what is worth cycling** (#128). `list_palette_usage` reports which palette indices
  the art actually draws with, as runs of consecutive entries, so the run worth cycling is
  visible before anything is animated. `cycle_palette` rotates such a run across new
  frames.

  **Aseprite's Lua API exposes no per-frame palette**, and that was established by probing
  the editor (1.3.18.6) rather than assumed. `#spr.palettes` stays 1 on a fresh indexed
  sprite; `Palette(4).frame` is nil and assigning to it raises on `__setters`; the
  `palettes` collection is read-only to assignment, `table.insert` and `length`;
  `Sprite:newPalette` and `Sprite:deletePalette` do not exist; `Palette{frame = 2}`
  returns a plain Lua table that `setPalette` rejects as `PaletteObj expected, got
  table`; and both `spr:setPalette` and `app.command.LoadPalette` replace palette 1
  whatever frame is current, with the reopened file holding one palette.

  So the rotation is applied to the pixels' own indices, and the result says which
  mechanism ran (`method: "pixel_remap"`) rather than implying the other. On an indexed
  sprite the two are the same picture, the move is exact because it never resolves a
  colour through `nearest_index`, and the palette comes back byte for byte.

### Changed

- **The server's instructions teach the method that produces better art.** They ended
  with "`create_sprite`, then draw, then preview", and every client reads them before its
  first call. They now say what this project's own output showed: pick the route by
  subject (detailed subjects are where hand-placed output has been weakest, so convert a
  source image when one exists; icons, props and small sprites draw well by hand), plan
  the ramps first, block in with shapes, finish as placed pixels through
  `get_pixels(format="map")` and `draw_pixel_map`, shade one material at a time, look at
  `render_preview` after every pass, and treat a clean `assess_sprite` as the absence of
  measured faults rather than a verdict. A test holds every tool and argument the
  instructions name to the registered set, so a rename cannot leave them teaching a call
  that fails.

- **`export_game_asset_bundle` judges the art before it writes anything.** Every frame
  is assessed the way `assess_sprite` judges one, all of them in a single launch with
  identical frames scored once (`inspect.assess_frames`), and the result is the
  manifest's new `assessment` section. A *defect* refuses the bundle, naming the frames
  and the fix: an absent keyline on a figure of several masses, or, with the new `ramp`
  argument, a drawn pixel off it. `allow_defects=True` bundles anyway and records them
  as `warnings`. The ramp is refused before anything is launched, like every tool's, and
  on an indexed sprite whose palette cannot hold it exactly the harness's reading of what
  it became goes in `assessment.palette` and in a refusal for pixels off it, since the
  palette may be why they are off it. Every other reading is an observation, listed and never blocking,
  because observations do not separate good art from poor: calibrated on 22 pieces from
  this repository (showcase and probe sprites, the death knight and warden judged poor,
  two potions drawn for a comparison, three template placeholders), the item sheet, the
  best art here, drew three observations and the death knight five, while the
  featureless walk-cycle blob drew none. The defect tier fired once, on a head whose
  keyline is 5% of the drawing, and not on the death knight or the warden, so this gate
  stops the measured faults and makes no claim to judge whether art is good. Past
  `MAX_ASSESS_PIXELS` in total an even sample including the first and last frame is
  judged; a frame past it alone is not judged, and the manifest says so. Calibration
  timing: under 1.3 s for 1 to 12 frames, under 5 s for 24 frames of 96x64.

- **The documentation describes what merged with #231 to #235.** The README gains a
  "Bring art in from elsewhere" workflow (`import_image`, `import_spritesheet`, palette
  limiting, `export_motion_trail`), and its `render_preview` row, smear section (written
  while #226 was open), security bounds and notes on indexed Backgrounds and fills are
  brought up to date. `SECURITY.md` records the image check on every tool that opens an
  outside image and the new bounds on rendered output. `docs/HEADLESS.md` gains a section
  of measured answers that are not what they look like (`Sprite:newFrame` returning the
  original, an indexed Background drawn over its transparent index's colour,
  `ImportSpriteSheet` rendering onto a transparent layer) and the colour-bar measurement
  that justifies the prelude setting it, beside the section warning against writing
  preferences. `docs/CLIENTS.md` counts twenty-one read-only tools, and the server's
  instructions say how outside art comes in.

### Fixed

- **The server reported the wrong version, or none.** `__version__` still said 0.9.0 in
  the 0.10.0 release, so `health_check` and the release gate header named a version the
  package was not, and the server version in the MCP handshake was an empty string. All
  three now give the version in `pyproject.toml`, and a test fails when `__version__` and
  `pyproject.toml` differ. **`health_check` returns a different `version` value** (the key
  and its type are unchanged); the old value was wrong.

- **A colour drawn on a grayscale sprite was not the grey Aseprite converts it to.** Both
  grayscale paths in the prelude averaged the channels, so the same art came out
  differently depending on the route: drawn onto a grayscale sprite, or drawn in RGB and
  converted with `set_color_mode("gray")`. An average also cannot tell apart colours whose
  channels sum alike, which is the part that loses work rather than merely shifting it:
  pure red, green and blue each sum to 255, so all three landed on 85 and became one tone,
  as did yellow and cyan on 170. A shading ramp of distinct hues could therefore arrive
  with fewer steps than it was given. Both paths now use Rec.709 luma as integers over
  10000, which reproduces Aseprite's conversion exactly on all 40 colours it was checked
  against: the integer form is what makes white 255 rather than 254, and the truncation is
  where yellow's 236 comes from. `desaturate` used Rec.601 (0.299/0.587/0.114), a third
  formula, and now shares the same one, so desaturating all the way and converting the
  sprite land on the same tone; a pure green desaturates to 182 where it used to give 150.
  Grayscale had no tests at all, which is how this went unnoticed; it has twelve now, and
  the two that pin the fix fail on the previous code.

- **Tools that read the layer they draw on treated an indexed Background's transparent
  index as empty.** The writes were fixed earlier; the reads were not, so the same scene
  behaved differently as an RGB and as an indexed Background. Measured on a 14x14 night
  sky with four lone stars: `fill_gradient` with `respect_alpha` wrote 9 of 196 pixels on
  the indexed one, skipping the whole sky as if it were transparent; `replace_color`
  could not find the background's own colour, so recolouring a converted scene's sky did
  nothing; `invert_colors` and the other filters skipped it; `remove_stray_pixels` left
  3 of 4 stars that it recoloured on RGB. A new prelude reader, `img_rgba`, returns a
  pixel of the image a tool draws into as Aseprite shows it (the transparent index as its
  colour, a translucent entry blended over it, reproducing a measured render), and
  `img_solid`, `replace_color`, the filters, the shading masks and the silhouette reader
  behind `normalize_edge_runs` read through it. It is held to the draw target by
  identity, so a tool that also reads another layer still sees that layer's
  transparency, and a test proves an ordinary layer above an indexed Background keeps
  it. `add_outline` now refuses a Background of either kind: on an indexed one it had
  laid 20 pixels of the background's own colour over itself and reported them written,
  and on an RGB one it returned ok having written nothing. Each fix's test fails on the
  previous code.

- **`quality.readings` ignored its tier on an empty frame.** The early return for a
  frame with nothing drawn handed back every reading whichever tier was asked for, so a
  caller asking for defects alone was told an empty frame was one. It now answers the
  tier asked: the empty-frame line is an observation, as it was always filed. Found by
  the bundle gate below, whose calibration run reported an empty frame as a defect.

- **Refusals now reach MCP clients.** Every refusal this server writes is an
  `AsepriteMCPError` whose message names the way out, and none of it arrived: the 2.x
  SDK forwards only its own `ToolError` into the `is_error` result and masks every
  other exception to `Error executing tool <name>`, with the text going to the server
  log. Measured on the live server, a ragged `draw_pixel_map` grid cost two blind
  retries because the row count that named the defect never arrived. `call_tool` now
  translates `AsepriteMCPError`, and the `ValueError` with which `core` refuses a value,
  into `ToolError` with the message intact and the original chained as `__cause__`, for
  refusals raised inside a tool and for the unknown-argument check alike; any other
  exception stays masked as the SDK intends for a crash. The `ValueError` half matters
  most: a mistyped colour, the commonest mistake a caller makes, used to arrive as
  `Error executing tool draw_rectangle` and now lists the accepted forms. Verified
  through a real stdio client session, not only at the boundary. `SECURITY.md` records
  what this discloses.

- **`assess_sprite` crashed on a ramp named the way every drawing tool takes colours.**
  `ramp=["red"]` or `"10,20,30"` passed the colour check, launched Aseprite, and then
  crashed in the metrics, which parse hex only; a three-digit `#abc` was silently
  misread. The ramp is now normalised to hex before anything is measured, and a palette
  index in a ramp is refused by name, since a ramp is measured against drawn colours.

- **`validate_asset_against_spec` did not carry `readOnlyHint`**, so a client that
  auto-approves read-only tools prompted before every check of a built sprite against its
  spec. It validates the spec document, reads the sprite through `get_sprite_info` and
  compares the two in Python, and saves nothing. It shipped without the entry in
  `READ_ONLY_TOOLS`, the same miss the set's own comment records for three earlier tools,
  and a test now names it as it names them.

- **No export bounded `scale`, and `render_preview` ignored the sprite's size.** Every
  export handed `scale` straight to Aseprite, so a 16x16 sprite at scale 50000 asked for
  an 800,000-pixel-square image. They now refuse a scaled image past the canvas caps
  before anything is launched, naming the largest scale that fits; a sprite sheet is
  bounded by all its frames at once. `render_preview` clamped its scale to 32 whatever the
  sprite, so a 1920x1080 scene previewed at the default 8 came back 15360x8640, 132 Mpx
  in six seconds, which Pillow's own decompression-bomb check warned about; it now lowers
  the scale so the image is at most 2048 px on its longer side (a sprite already longer
  is shown at 1x). It also rendered frame 1 for a frame the sprite did not have, the
  silent swap every export already refuses; it now refuses too. All of it is read from
  the `.aseprite` header (`core/asefile.py`), which also saves each `export_png` and
  `export_layer` the launch it spent counting frames.

- **Sprite sheet padding was unbounded.** `export_spritesheet` passed `padding` to
  Aseprite unchecked in both directions, and the sheet grows by it around every cell;
  `export_spritesheet_packed` refused a negative value only. Both now take 0 to 64
  (`MAX_SHEET_PADDING`): an engine needs 1 to 4 px to stop frames bleeding, and extrude
  covers a frame's own edge.

- **On an indexed sprite's Background, the transparent index's own colour could not be
  drawn.** A colour resolves to the nearest palette entry, and the transparent index is
  left out of the search because on an ordinary layer it is invisible (#138). On a
  Background Aseprite draws it, so a request for that exact colour was painted in the
  nearest *other* entry and reported ok: a Background whose index 0 is `#0a141e` came out
  red when filled with `#0a141e`. That is the state an opaque PNG is in after
  `import_image` and `set_color_mode("indexed")`, whose dominant colour lands on index 0,
  so repainting with the background's own colour failed on exactly the art that route
  produces. A tool now names the layer it is about to write (`draw_target`), and on an
  indexed Background the search includes the transparent index. The drawing tools, the
  batch operations (named per operation, so one cannot leak into the next) and the
  shading tools do; a tool that names no target behaves exactly as before. Not covered:
  tools that read their own surface before writing it, such as `add_outline` and the
  shading tools' masks, still read the transparent index on a Background as empty.

- **A Background's fill came from the editor's colour bar, so the same call gave a
  different file on every machine.** `convert_layer_to_background`, and `resize_canvas`
  and `crop_sprite` where they grow a Background, filled new pixels with whatever the
  editor last had as its background colour, user state a headless run inherits: on the
  machine this was found on, a purple at alpha 186, and on an indexed sprite palette entry
  4 of a 3-entry palette. Every script now starts from Aseprite's factory colours, a black
  background and a white foreground. Measured, a headless run never saves the colour bar
  back, so the editor's own colours are untouched. On an indexed sprite the fill is the
  transparent index, which a Background shows as that entry's colour, so no index changes
  and converting the layer back restores the transparency.

- **An indexed sprite's Background was read as transparent wherever it held the
  transparent palette index**, which Aseprite draws as a colour there. On an ordinary layer
  that index means "no pixel", and every reader decoded it that way on a Background too.
  `get_pixels` returned a whole dark background as `#00000000`; `assess_sprite` measured an
  opaque scene as mostly empty canvas; `diff_sprites` saw a changed background pixel as an
  added one; `extract_palette` left the background colour out; `trim_sprite` cropped margins
  that happened to be that colour; and `list_palette_usage` reported the background's pixels
  as transparent.

  The visible failure was a refusal. An opaque PNG imports as a Background, and
  palette-limiting it with `set_color_mode("indexed")` put its dark background on index 0:
  the conversion guard counted those pixels as lost and refused with "would lose 60 of 64
  drawn pixels", when nothing was lost, and the remedy it offered was already the default.
  Bringing outside art in and limiting its palette, the PixelPrep route, could not be done.

  Measured, and stranger than "index 0 is opaque": Aseprite draws an indexed Background
  over its transparent index's colour, so a palette entry that is itself transparent shows
  that colour there, and a half-transparent one blends with it (`#0000c8` at 50% over
  `#0a141e` is `#050a73`). Rather than re-implement that, the readers now take Aseprite's own
  RGB render in exactly that case, an indexed sprite with a visible Background, through two
  prelude helpers, `readable_composite` and `readable_layer`; every other sprite is read
  exactly as before. A Background read alone is rendered with the other layers hidden, in
  memory, and they are put back. Every test is held to that render rather than to a colour
  the test computes.

  Writing has the same blind spot and is not fixed here: on a Background, a colour that is
  the transparent index's still resolves to the nearest other entry, so
  `fill_layer("#000000")` painted a black-at-index-0 Background red and reported `ok`.

- **Four tools opened an outside image without the size guard.** `check_image_dimensions`
  refuses an image whose header declares more than the canvas caps, because a
  solid-colour PNG a few kilobytes on disk can declare 16384x16384 and Aseprite allocates
  all of it on open. Only the two stamping tools ran it; `import_image`, `stamp_pattern`,
  `add_reference_layer` and `import_reference_sequence` opened their images unchecked.
  All four now refuse before anything is launched or created, every image of a
  reference sequence included, and a test over all five entry points pins that the
  refusal comes before the launch.

- **`add_frame(copy_from=N)` and `duplicate_frame(N)` named the original as the new
  frame, and `add_frame` gave it the duration meant for the copy** (#222). Both returned
  `newFrame: N`. Aseprite's `spr:newFrame(n)` inserts the copy at n + 1 and returns frame
  n, and the two frames are pixel-identical, so every check that read colours back
  passed, including the issue's own measurement. A linked cel tells them apart: with
  frame 2 linked to frame 4, copying frame 2 leaves frame 2 still linked and frame 3 not,
  and drawing on the reported `newFrame` changed the linked frame too. Four
  `add_frame(500, copy_from=1)` calls on a 100ms frame left durations 500, 500, 500, 500,
  100.

  `newFrame` is now the copy (`copy_from + 1`), the duration goes on it, and the result
  says when frames moved: `inserted`, and `renumbered_from`, the first old number now one
  higher. Copying the last frame moves nothing and says so. The batch ops report the same
  facts, through one shared Lua helper. Tags follow their frames, and one that covered the
  copied frame grows to take in the copy. Where a copy lands did not change, so no
  template's output moves; making a copy append, the issue's other option, is a behaviour
  change of its own and was not taken. `scaffold_cycle`'s warning, which said its copies
  go in "at frame 1", now names where the drawn frames ended up.

- **The batch `add_tag` op could not set `repeats`**, so a one-shot tag could not be made
  inside a batch at all while a direct call made one fine (#223). The tool's validator
  moved into `core/limits.py` as `tag_repeat_count`, so the op refuses exactly what the
  tool refuses, with the same sentence; that matters because Aseprite stores a negative
  count as 0, "play forever", the opposite of the one-shot asked for. `scaffold_cycle`
  now writes its frames and every tag in one batch: five Aseprite launches for any frame
  count, down from fourteen (about 3.4s) for an 8-frame walk.

- **`smear_frame`'s trail reading blamed the palette for a ramp clamp** (#226). On a
  shaded sphere with the whole eleven-step ramp on its palette, a stretch smear collided
  at shifts 5 through 10, and the reading said the palette held 10 of the 10 colours and,
  in the same breath, that it did not; every remedy it offered was unusable. The cause:
  `ramp_headroom` measures only the subject's lightest colour, while its darker pixels
  sit nearer the bottom of the ramp and clamp there first. Each collision group is now
  classified on its own, one wanted colour being a clamp and several a short palette, and
  each gets its own sentence and remedy. The palette sentence is byte-identical to before.
  The smear showcase's "crushed palette" case turned out never to have exercised the
  palette path at all: measured, its collisions are all clamps.

- **`add_outline` on a layer with nothing drawn on it reported success.** It found no
  seed, wrote nothing, and returned ok with no `pixels_written` at all, so neither
  checking `ok` nor comparing the count caught it. That is how a figure built in this
  repository shipped with no keyline: the outline was aimed at a freshly created, empty
  layer, and the tool outlines the art already on the layer it is given, onto that same
  layer. It now refuses, naming the layer and frame and saying what to point it at, as
  `link_cels` already refuses a frame with no cel. Nothing with art changes: the six
  showcase generators that call it reproduce all nine of their images byte for byte.

- **`smear_frame` was the one ramp-taking tool that never said what its ramp becomes on
  an indexed palette** (#173, the other half of #145). #145's mechanism is the Lua
  harness, which fires on `ARG.ramp`; `smear_frame` resolves its ramp in Python into a
  colour-to-colour table and passes `ARG.lut`, so there was nothing for the harness to
  measure. The snap still happened: those table targets go through `rgba_to_px` like any
  other colour, so two shift levels could resolve to one palette entry and draw two trail
  copies of identical colour, reported nowhere.

  Measured on a 64x40 indexed sprite built explicitly rather than converted: with the
  palette holding ramp steps 0, 2 and 4, an `echo` smear planned targets `#e07a5f`,
  `#6b2d4a` and `#2c1b2e`, of which the last two both resolve to palette entry 1. Frame 3
  contained no `#6b2d4a` at all, `warnings` was empty and there was no `ramp_on_palette`
  key.

  The reading is a sibling judgement rather than a reuse of `ramp_readings`, because the
  question is genuinely different: what matters here is which of the **table's targets**
  share an entry, not which declared ramp steps the palette can hold. Measuring the
  declared ramp answers a question the tool does not ask, and on the same fixture it
  reports a collision between two steps no plot reaches. The measurement itself is the
  prelude's existing `ramp_palette_state`, called with the table's targets; no second
  `nearest_index` was written and `core/luagen.py` was not touched.

- **`get_pixels` enforced its read cap in Lua, so a call that could not succeed still
  launched Aseprite** (#220). The bound was a bare `4096` inside the Lua body, invisible
  to `core/limits.py`, so an over-cap read opened the sprite and came back as an untyped
  Lua error instead of the typed refusal every other over-cap argument produces. It is now
  `MAX_READ_REGION_PIXELS` in `core/limits.py`, injected into the prelude through
  `_LIMITS_LUA` so there is one definition rather than two copies, and checked in Python
  before launch.

  The Lua check **stays** as the backstop, and the two are not redundant: the body bounds
  the *derived* extent (`ARG.width or (spr.width - x0)`), which is only knowable once the
  sprite is open, so it still refuses an unset extent with a far-away origin. Python
  bounds what the caller stated.

  **Behaviour change.** `get_pixels` now shares `check_region_size` with the fill family,
  so a zero or negative axis is refused (`region size must be at least 1x1, got 0x4`)
  where it previously reached Lua and returned an empty grid. An empty read is a silent
  no-op, which this project treats as worse than an error.

- **Thirty tools returned a sprite description with nothing in it that could say the call
  did nothing** (#221). `sprite_info` had no `ok` key while forty-one other tools set
  `ok = true` in a table of their own, so a caller could not write one check: `add_layer`
  and `fill_layer` sit in the same module and disagreed about whether the key exists. One
  line now adds it to the table `sprite_info` returns and all thirty inherit it.

  Checked rather than assumed, because an inherited key is only safe if nothing embeds the
  table where it would read as something else's verdict. Of 33 call sites, 31 return it
  whole; `core/oplib.py` nests it under `sprite`, where `core/manifest.py::sprite_summary`
  copies eight named fields and not this one, and `tools/slices.py` keeps only `slices`.
  Both are now pinned, so a third nested use has to be justified. The census in the issue
  needed one correction: `merge_layer_down` already set its own `ok`, and `save_sprite_as`
  was missed because it reads `sprite_info(copy)`.

- **`apply_operations` honoured an active selection and its manifest said nothing about
  it** (#201). After #199 the batch clipped correctly and the Lua result carried the
  harness's counters, then `workflow_manifest` dropped all three: a run under a selection
  reported `status: applied` per op while the mask had refused every pixel of one of them.
  Measured: `pixels_written 64`, `pixels_outside_selection 64`, `selection_applied True`
  in the raw result, all three absent from the manifest.

  The issue left open where a manifest should report counts, and the decision is **top
  level**, written down next to `SCHEMA_VERSION` with the reasoning. The manifest's
  sections describe the *product* (`sprite`, `exports`, `palette`); the harness's counters
  are a verdict on the *call*, which is why `ok` and `dry_run` are already top-level. The
  deciding evidence was in the tree: `tools/common.py` already names this exact field set
  and already has `carry_harness_keys`, whose whole job is to put them at the top level of
  a result the Python side rebuilt, so a `pixels` section would have made one tool of 155
  the place that helper's answer lands in the wrong spot. Counts sum, `selection_applied`
  is any, and absent stays absent rather than becoming zero.

  Applied across the manifest-returning tools that write pixels, and the six that do not
  carry a one-line note saying so, each established by measurement rather than by
  reading: `draw_ellipse` reports 221 written, `add_outline` 72, `draw_rectangle` 36,
  while `create_sprite`, `set_palette`, `add_frame`, `set_cel_position`,
  `set_all_frame_durations`, `add_tag` and the two tilemap calls report nothing at all.

- **A value nested past the parser's limit was refused differently on each platform, and
  not at all when it arrived already parsed** (#215). `MAX_PROPERTY_DEPTH` is enforced by
  `_check_tree`, which runs after `json.loads`, and `json` walks the nesting in C: how
  much of that walk fits before the interpreter gives up is a property of the platform
  rather than of the value, so the same 5,000-deep text was caught by the cap on the CI
  runners and by a `RecursionError` on Windows. Two guards, two sentences. Both now lead
  with the same clause, so a caller reads one cap either way.

  The pre-parsed route was unguarded rather than merely worded differently. Some clients
  parse a JSON-looking argument before the server sees it, so a hitbox sent as
  `{"x": 8}` arrives as a dict and is encoded on the way in, and that `json.dumps` sat
  outside the try: the value died as an untyped `RecursionError` with no remedy in it.
  `_check_tree` stops descending at nine levels and so cannot recurse away itself, which
  is why it now runs first, and both halves go through one `encode_property_value`.
  `_coerce_slice_data` held the same unguarded encode one layer earlier, in a
  `BeforeValidator`, where it failed ahead of any cap. Depth 8 still stores and depth 9
  still raises the existing message.

- **Three tools took a region with no bound on it, and a negative origin defeated the
  bound on every tool that had one** (#212). `shift_along_ramp` was the filed case;
  sweeping the family behaviourally found `gradient_map` with the identical
  `for yy = ry, ry + rh - 1` loop and `select_region` with something worse. A selection's
  stored mask is one bit per pixel of the region *as asked for*, not of the canvas it is
  applied to: measured on a 16x16 sprite, a 100000x4 region writes a 50,070-byte sidecar
  and a 100000x100 one writes 1,250,070, so the 1e6 x 1e6 region that reached Aseprite
  was asking it for 125 GB.

  `check_region_size` said that an omitted axis "is already bounded" because the canvas
  supplies it. What the canvas supplies is `spr.width - rx`, bounded by the canvas *and
  the origin*, and it is computed at run time, after the check: `x=-1000000` with `width`
  unset is the same 1e6-wide loop by another route, and it reached Lua on every tool in
  the family including the three that already called the check with their extent. The
  origin is now bounded by the same distance, and a region may still overhang the canvas,
  which is why the check is on a distance rather than on being on-canvas.

  `assess_sprite` was the one route to a palette taking a `ramp` without the
  `check_list_length` its seven siblings apply. The cost there is linear rather than
  quadratic, so this is consistency and not a weakness: a cap that holds for seven of
  eight call sites is a cap nobody can rely on.

  Both families are now asserted registry-wide, because neither gap was introduced by
  editing a tool. They arrived with new ones, so a new tool that takes a `ramp` or a
  region fails the suite until it is given the cap or exempted with the reason it needs
  none.

### Docs

- **Contributor docs by audience, a hands-on walkthrough, and a documentation checker.**
  The README opens with a three-way route (install, try a real workflow, contribute).
  `CONTRIBUTING.md` is three short routes: test a workflow and report it without code, make a
  first Python change that is checked locally without Aseprite, and go deeper. The detail
  moved to `docs/DEVELOPMENT.md`, which now lists what each kind of tool call launches and
  how the result sentinel is framed. `docs/WALKTHROUGH.md` is new: it calls `ramp_between`
  (no Aseprite) and `flip_sprite` (a real editor run) by hand and names the command that
  proves each. `scripts/check_docs.py` is new: it checks relative links, anchors,
  reference-style link definitions and a few claims that went stale, with no network, and
  `tests/test_check_docs.py` covers it.
- **Claims corrected.** Not every operation opens, edits and saves a sprite: some never start
  Aseprite, some only read, the exports write other files. The sentinels the runner frames
  with carry a per-run nonce (`@@ASEMCP:<nonce>@@`), and the un-nonced names are legacy.
  Lua errors come back with the script location removed, not verbatim. The HTTP transports
  have no host or port setting and listen on `127.0.0.1` port 8000. The install is `main`,
  which is ahead of the latest release; the README says which tools are only on `main`.
  `uvx aseprite-mcp` without `--from` runs an unrelated PyPI project of the same name, not
  this server. Contributor commands use `--locked`. The Aseprite search order replaces a
  note about one machine. The client guide's Cline CLI path, Windsurf (now Devin) path and
  Continue file format follow each client's current documentation, and redirected links are
  updated. Aseprite is described as developed and tested on 1.3.18.6, not as "1.3+".
- **The test tiers and the release gate say what ran.** `pytest --run-aseprite` with no
  Aseprite found is now an error rather than a run that skips every editor test and exits 0.
  A test file that declares no tier fails at setup with the list to add it to, instead of
  being skipped in silence, and a `pure` test that launches the editor fails locally as it
  does on CI. `scripts/release_gate.py` checks for the editor before it starts, prints the
  Aseprite version and each tier's passed and skipped counts, runs from the lock, and fails
  the editor step if tests were skipped for want of an editor; `--showcase` adds
  `scripts/verify_showcase.py`, which regenerates the showcase and compares it with the
  committed images. CI prints its summary line and runs `scripts/check_docs.py`, and so
  does the gate, so a gate that passes covers every check CI makes.
  `gen_tool_docs.py --check` names the tool whose entry is out of date.
- **The bug report form** asks for the release tag or commit rather than the version
  `health_check` reports, which still says 0.9.0, and has a field for what the reporter
  asked for and what came back.

## [0.10.0] - 2026-10-02

The release where the results started saying what the calls actually did. Six tools grew a
field for something a caller previously had to find out by looking at the art:
`region_components` and `region_bounds`, because `base_color` scopes a pass by colour
*distance* and two materials' ramps are routinely closer than the default tolerance;
`distinct` on `generate_ramp`, because lightness clamps at both ends and nine steps in can
be eight colours out; `from_color` and `to_color` on `dither_band`, whose steps count from
1 beside a ramp that counts from 0; and `pixels_outside_selection` on a write a mask
refused entirely, which the result harness had been withholding in exactly the case where
that number is the whole answer. None of these is a new capability. Each is the server
answering a question it used to leave to guesswork, and every one was found by drawing with
the tools rather than by reading them.

Nine write paths were ignoring the active selection and reporting `selection_applied: true`
anyway, which is the same failure from the other side: not a missing number but a false
one. `img_set` was the only write that consulted the mask, and the anti-aliased coverage
write, the flood fill, every per-pixel effect pass, `mirror_layer` and the batch runner's
replace op all went around it. The rule lives in one function now, and six writes that
must not use it say why in a comment, because a selection is in canvas space and a tileset
tile, a grid of tile indices and a palette reindex are not.

The showcase was rewritten and then reviewed at native scale, which found ten defects in
art that looked finished at the size the README shows it. Nine of the ten were invisible in
a thumbnail, and every one of them had passed the checks the generators already carried.
That is the lesson of this release, and it is recorded in both READMEs: an assertion covers
the failure it was written for and no other.

Five new tools, 147 to 152: `set_cel_z_index`, `set_properties`, `get_properties`,
`export_spritesheet_packed` and `quantize_palette`. Nothing was removed.

Minor rather than patch, for three reasons a caller can observe: `glow` and `cast_shadow`
now reuse their own effect layer across frames where they used to refuse any existing name,
`create_sprite(overwrite=True)` discards a selection sidecar it would previously have
handed to the new sprite, and the nine write paths above now clip where they did not. No
signature changed incompatibly.

### Added

- **`shade_region_by_light` and `specular_highlight` say where the region landed**
  (#183). `base_color` scopes a pass by colour *distance*, which is not the same as
  scoping it by material: art whose fills came from `generate_ramp` puts two materials
  closer together than the default `tolerance` of 24, because every step of a gold ramp
  is within 24 of a step of a brass one. Measured on two separated 12x12 squares,
  `#f2b632` and `#e0a33c` are 18 apart, so a pass scoped to the brass reshaded the gold
  as well and `region_pixels` could not say so: a count cannot tell one region from four.

  Both tools now return `region_components` and `region_bounds`. That same call comes
  back with 2 components and a box 44 pixels wide on a 48-pixel canvas; at
  `tolerance=1.0` it comes back with 1 component and the 12x12 square it was aimed at. It
  costs one flood fill over a mask that had already been built, written with an explicit
  stack rather than recursively because a region can be the whole canvas and Lua's C
  stack is not that deep. Worth reading on the specular in particular: its normals come
  from the *whole* region, so a glint scoped to a compound object lands wherever that
  object's mass bulges, which is how the showcase longsword got its only highlight on its
  leather grip and none on its blade.

- **`generate_ramp` always returns `distinct`, and warns when it clipped** (#184).
  Lightness is clamped at both ends, so a base near white or near black spends its
  outermost steps on one colour: `generate_ramp("#c2cde0", steps=9, hue_shift=-22,
  saturation_shift=-28, light_range=0.68)` returns nine entries whose top two are both
  `#ffffff`, and the old result carried `steps` and `colors` and no way to find that out.
  The ramp is still returned, because clamping is the honest result of those inputs and a
  caller may not care, but `warnings` now names which end collapsed and the nearest
  `light_range` that would not. A test takes the suggested value and checks it really
  does return nine distinct colours, because the suggestion is the actionable half and
  has to be true rather than plausible.

  Silence was expensive because the cost landed two tools later. `specular_highlight`
  needs the ramp's top step brighter than what `shade_region_by_light` spread over the
  lit side, so a ramp whose top two entries are both white makes the glint refuse with a
  message about the shading pass, several calls from the cause. `core/ramps.py` gains
  `clipped_ends`, `nearest_unclipped` and `clip_warning`, and the warning mentions
  speculars only when the *top* collapsed, since a ramp that lost steps to black or to
  rounding in the middle has a different problem. `nearest_unclipped` scans a grid rather
  than bisecting: distinctness is not monotonic in `light_range`, because too wide clamps
  the ends onto each other and too narrow rounds neighbours onto the same hex, so the
  answer can lie either side of what was asked for. Asking the question at all meant
  wrapping the ramp loop in a function of `light_range`, which had to leave the
  arithmetic byte for byte identical since the committed showcase art is generated from
  it; 18,150 input combinations were compared against the pre-patch code and every one
  matched.

- **`dither_band` reports `from_color` and `to_color`** (#186). `from_step` and `to_step`
  are 1-based, while the `ramp` passed beside them is a list indexed from 0, so the pair
  that dithers `ramp[3]` against `ramp[4]` is `from_step=4, to_step=5` and the two
  conventions sit one line apart in a script. All the tool validates is that the pair is
  adjacent, and an off-by-one still names an adjacent pair, so the call succeeded and
  dithered the wrong boundary with nothing in the result to catch it. The two colours are
  resolved in Python rather than in Lua, which is handed two colours already and cannot
  tell a deliberate pair from a mistake, and the docstring spells the collision out where
  it happens.

- **Per-object metadata and a packed sheet exporter**, four capabilities the editor has
  had since 1.3 (#95, #94).

  `set_cel_z_index` reorders one cel against its layer's neighbours, which is the answer
  to a limb that is in front of the body on one frame and behind it on the next without
  restructuring the layer stack. `z` is an offset on the layer's own stack position and
  ties go to the larger value; the result reports the frame's competing cels back to
  front, because a number alone does not tell a caller that the arm moved. It is refused
  outside -32768 to 32767: the editor accepts a larger number in memory and then stores
  it in a 16-bit field, so saving and reopening turned 32768 into -32768 and 100000 into
  -31072. `get_cel` now reports `z_index` too.

  `set_properties` and `get_properties` reach the custom-property store that a sprite,
  layer, cel, tag, slice or tile carries inside the .aseprite file, with namespaces. Game
  metadata (a hitbox on a slice, an anchor on a layer, the damage frames of a tag) now
  travels with the art instead of in a sidecar the next edit desynchronises. Values keep
  their type. A selector the chosen target does not use is refused rather than ignored,
  since the write would otherwise land on a different object than the one named.
  Measured, and pinned both ways: a property lives on the record linked cels share, so a
  write to a held pose reaches every frame of it, while a z-index does not.

  `quantize_palette` derives a palette from the art and reduces it to a budget, the step
  between a picture and pixel art that `extract_palette` and `set_color_mode` leave open.
  `max_colors` is a ceiling with a cliff in it: four colours at `max_colors=4` come back
  as one averaged grey while `max_colors=5` returns all four, so the result reports what
  the art holds against what the palette can draw and warns when they disagree. It
  refuses an indexed sprite, where replacing the palette changes what every pixel means
  without touching one; measured, that corrupted the art and could leave pixels pointing
  past the end of the palette.

  `export_spritesheet_packed` exports through the editor's own command, a sibling of the
  proven CLI-based `export_spritesheet` rather than a replacement. It adds extrude (the
  one-pixel border duplication that fixes texture bleeding in a game engine),
  merge-duplicates, trim, padding, and a data file carrying the layer, tag and slice
  sections. A packed sheet merges duplicates whether or not the flag is set, and the
  result says so. An output extension the editor cannot encode writes nothing, raises
  nothing and returns success, so the written file is verified afterwards.

- **`docs/HEADLESS.md`**, a reference for designing a tool against `aseprite -b --script`,
  organised so an idea can be ruled out in one pass (#96). It covers the two `app.useTool`
  calls that take the process down, the calls that return success and do nothing, what is
  absent under `-b`, `app.preferences` and why nothing may write to it, and the region
  transforms reachable only as manual pixel work. Each constraint points at the code it
  forced, so the file explains why ramp shading is palette index arithmetic, why gradients
  are projected per pixel, and why `app.useTool` is never called anywhere in this server.

  Claims re-checked against Aseprite 1.3.18.6 are marked as such, and two were wrong:
  `Dialog` is not absent but a constructor that evaluates to `nil`, which a truthiness
  guard will not catch, and `app.site` is present and populated with only `app.site.editor`
  missing. The crashes and anything needing an `app.preferences` write were deliberately
  not reproduced, and the file says which claims those are and why.

- **`remove_stray_pixels` takes `erase_isolated`**, which erases a stray with no opaque
  neighbour instead of skipping it (#139). That stray is the dirt an effects pass leaves
  outside the art, which had no colour to take and so was the one kind of mess the tool
  could not clean, while `diff_sprites` was already reading it as scattered noise and
  naming this tool. Reported as `erased` and `erased_clusters`, apart from `replaced`,
  because erasing changes the silhouette, which is the one thing the tool otherwise never
  does; opt-in for the same reason, since a spark or a floating highlight is an isolated
  pixel that is meant to be there. `min_cluster` extends it to the two-pixel speck, where
  neither pixel is isolated because each has the other for company. Erasure is defined
  over clusters joined to each other and to nothing else, so it cannot reach the artwork
  at any setting.

- **The shading tools now say when an indexed palette cannot hold the ramp they were
  given.** An indexed pixel is an offset into a palette, so a shading tool cannot write a
  colour the palette does not hold: `rgba_to_px` sends it through `nearest_index` and it
  lands on the nearest entry that can draw. That is what indexed mode means, and refusing
  it would make these tools unusable on exactly the sprites that most want a fixed
  palette, so this is a measurement and not a refusal.

  It needed saying because two of its consequences were invisible. A shade between two
  ramp steps that resolve to the same palette entry does nothing at all: measured on a
  sprite drawn in step 1 of a five step ramp against a palette holding three of those
  colours, `shift_along_ramp(steps=1)` reported 144 pixels written and left the picture
  byte for byte identical. And `palette_conformance` does not catch it, because the
  colour the pixel snapped to is still a colour on the declared ramp, so the one metric
  that separates shading from filtering read 1.0 for a no-op.

  Every tool that takes a `ramp` now returns `ramp_on_palette` on an indexed sprite: how
  many steps were declared, how many distinct palette entries they resolved to, how many
  were in the palette exactly, and the resolution of each step. Where steps merged, the
  `warnings` name which ones and which colour they merged into. `assess_sprite(ramp=...)`
  says it too, in its readings beside the conformance number it qualifies. Costs one
  `nearest_index` call per ramp entry rather than per pixel, so it is free at any sprite
  size, and it is measured through the sprite's own resolver so it cannot drift from
  where the pixels actually go.

  Attached by the Lua harness rather than by each of the nine tools, the way the pixel
  counts and the linked-cel report already are, with the judgement itself pure in
  `core.indexed.ramp_readings`. A meta-test pins every ramp-taking tool to the wrapper,
  because a tool that quietly used plain `run_lua` would be a tool whose shading bands on
  indexed art with nothing said. `smear_frame` is deliberately not covered: it resolves
  its ramp in Python into a colour-to-colour lookup table and passes no ramp to Lua, so
  the question for it is what that table's *targets* resolve to, which is a different
  measurement.

  Nothing is reported on RGB or grayscale sprites, where a pixel carries its own colour
  and there is no palette to snap to, and nothing is reported when the palette holds the
  ramp exactly, which is the normal case for a palette built with `generate_ramp` and
  `set_palette`.

  The indexed path through the shading layer was also completely untested: every test in
  `test_shading.py`, `test_lighting.py` and `test_effects_light.py` built an RGB sprite.
  It now has coverage, including the no-op above pinned as a test that would fail if the
  reading were ever dropped on the theory that conformance would catch it.

### Changed

- **`glow` and `cast_shadow` reuse their own effect layer across frames** (#185). The
  guarantee worth keeping is about a *cel*: two effects composited into one cel are a
  picture neither call describes. It was enforced on the *layer*, and a layer spans every
  frame, so the showcase's four-frame torch flicker needed `glow 1` through `glow 4`,
  each holding a single cel and empty on the other three, and a ten-frame effect would
  have needed ten. The layer stack then said nothing about the animation it belonged to.

  Both tools now write into a layer of the given name when they created it themselves and
  the target frame has no cel on it yet, which is how one layer carries a per-frame
  effect across a whole animation. The same layer *and* frame is still refused, as is a
  layer of that name holding artwork somebody else drew, and one that has since been
  moved out from under its subject, since `new_layer` is documented as sitting directly
  below `layer`. The mark identifying a layer as the tool's own goes in namespaced plugin
  data under `aseprite-mcp` rather than in `layer.data`: `data` is the User Data field
  the editor shows, and `set_properties` already treats the unnamed group as the
  caller's. The dungeon scene is 8 layers rather than 11 as a result, with one `halo`
  layer holding four cels, and its composite is byte for byte what it was, because the
  empty cels the old shape left on three layers per frame contributed nothing.

- **The showcase is a five-piece equipment sheet, a torch-lit room, and two pictures for
  capabilities that had none** (#180). The item sheet was four versions of one exercise,
  a heart, a coin, a potion and a sword, and nothing in the gallery showed the tools
  working together. `items.py` now draws a longsword, a kite shield, a great helm, a
  bronze key and a spell scroll: a long thin blade, a big flat painted face, a round
  shell, a part made of nothing but thin parts, and a matte non-metal. A showcase of one
  material shaded one way proves much less than it looks like it does. The silhouettes
  are typed out row by row, because the draft that derived them from curves produced a
  lumpy heart and an emboss that read as noise.

  `dungeon.py` is new, and is about what the tools do together rather than about one
  tool: 112 by 72 pixels, five ramps, four frames. Thirty-five wall blocks take their
  form from a single `shade_region_by_light` call, because the mortar joints make the
  mask thirty-five components and a distance field describes each one on its own. The
  light falls off in zones stepped down the surface's own ramp with `shift_along_ramp`, a
  rectangle per course so that every cut lands on a joint. The chest casts onto the floor
  layer and is clipped to it. The torch flickers over four frames with four durations,
  four leans and four silhouettes.

  `zorder.py` and `quantize.py` give `set_cel_z_index` and `quantize_palette` a picture
  each. The first swings a blade past a round shield, behind it on the approach and in
  front on the follow-through, with two layers that are never reordered, and it asserts
  the composited pixel at (45,20) is the shield's oak on one frame and the blade's steel
  on the next, because a z-index that round-trips through the file while changing nothing
  about the render would look identical. The second renders a dusk scene in 117 colours
  and then in 13 and in 5; its first draft produced three identical panels, because
  `quantize_palette` derives a palette and touches no pixel, exactly as its own warning
  says, and the `set_color_mode` that follows is what reduces the art.

  Nine generators now reproduce all twelve committed images byte for byte.
  `item_sheet.png` was recommitted along the way: three source pixels, two in the heart
  and one in the potion, moved from a shared cool grey to their own item's ramp colour
  because of the #177 stray-pixel fix, which is exactly the drift these scripts exist to
  catch.

- **Ten defects in that new art, found by reviewing it at 12x rather than at thumbnail
  size** (#187 to #196, all fixed). Nine of the ten were invisible at the size the README
  shows these images at and obvious at native scale on a checkerboard, and every one of
  them had passed the checks the generators already carried: the cell-colour census
  proved no colour crossed a cell and said nothing about whether the glint inside it was
  on the right object, and the falloff probe went on passing while the far wall was one
  tile repeated. An assertion covers the failure it was written for and no other.

  Three of them turned on the same realisation, that the answer was to stop handing a
  shape to a tool which describes a different kind of shape. The sword's blade is a prism
  and is painted as seven columns (a lit edge, a lit bevel, a dark groove, a shadowed
  bevel and a rim light), because `shade_region_by_light` gave it a soft gradient with no
  edge anywhere in it (#190). The scroll's sheet is flat paper in four column bands,
  because the pinched silhouette split the distance field into two lobes and put a blotch
  across the lower right that read as a water stain (#191). The torchlight is the masonry
  lifted up its own ramp, one `get_pixels` over the pool and one `draw_pixels` back,
  which the recorded run reports as 1,503 wall pixels lifted and none off-ramp; three
  drafts with `glow` all read as a sticker, because `glow` grows its rings from the
  subject's silhouette and paints at full opacity, so a tall flame gives a hard-edged egg
  and inside it the mortar joints disappear (#195). `glow` stays at `radius=3` for the
  heat right at the flame, which is the job it is good at.

  The rest, each with the measurement that caught it. Two of the four glints were on the
  wrong part, the sword's on its leather grip and the key's on the shadow side of its
  bow, both from scoping the highlight to a whole 40px cell; each is scoped to a
  rectangle holding one part now, and the key's hole is punched after the glint rather
  than before, because it had been taking the bow's own edge out of the eligible interior
  (#187). The generator's `hand_lit` helper takes a part's global top and bottom row,
  which is right for a slab and useless for anything that wraps: on the shield's rim it
  lit two pixels and left ninety at the flat fill colour, so the rim and the pommel gem
  use a new `edge_lit` that lights by the direction each pixel's edge faces, taken as the
  vector from the part's centre (#188). One set of finishing parameters was applied to
  five different surfaces, so `dither_band` on steel put a four-pixel checkerboard across
  the helm's 23px face and read as damage; it runs on the shield's paint alone now
  (#189). The five items shared no palette family and no optical weight, so the one-off
  mint pommel gem is gone, the ribbon's pink is a deep red used twice, and their centre
  lines agree within one row where the helm used to sit two rows high (#192). Uniform
  17px blocks gave identical distance fields, and three steps of falloff down a nine-step
  ramp clamped the darks together, leaving 8 of 24 sampled blocks pixel for pixel
  identical at 6 tones; widths cycle through (17, 11, 23, 14, 20) with a per-course phase
  and the ramps are thirteen steps, for 31 distinct patterns from 35 blocks with none
  under 4 tones (#193). The chest's lid seam survived on 10 of its 27 pixels because the
  straps and the lock were drawn over it, and `contact_shadow` had been handed an
  occluder colour that a later pass repainted, so it matched 3 pixels on the whole chest;
  the seam is 18 of 27 and the contact shadow darkens 102 wood pixels, both asserted
  (#194). The floor's courses grow taller and its stones wider down the frame, because
  four flat full-width rows read as a second wall lying down (#196).

  Both READMEs now point at the issues, and the paragraph claiming thirty-five domed
  blocks from one shading call is rewritten around what that claim cost.

- **The Aseprite invocation lock is per sprite path rather than process-wide** (#66).
  Calls on different sprites run in parallel; calls on one sprite stay serialized, as do
  all CLI exports. Six parallel edits to six sprites measured 1.44s before and 0.44s
  after, with six parallel edits to one sprite still serialized.

  Paths are learned at `tools/common.lua_path`, the one seam every path headed for Lua
  passes through, rather than by reading argument names: ten different names are in use
  for paths, and a runner that sniffed them would claim nothing for a tool whose name it
  did not know, which looks exactly like a run that is correctly parallel. Anything the
  runner cannot account for still claims the whole editor, so the narrowing can only ever
  over-lock.

  Both spellings of a path separator count as unaccountable, not just the forward slash.
  Testing for "/" alone made the argument circular, since a path reaching Lua is
  forward-slashed only because it came through `lua_path`: a tool passing a raw
  `str(resolved_path)` would hand over a backslash string that was neither recorded nor
  path-shaped, and the claim would narrow around a file it was about to write. Nothing
  does that today, and an audit over a full integration run logged no narrowed claim that
  omitted a path-shaped value of either spelling, so the check costs nothing measurable
  and the property is enforced rather than conventional.

- **`trim_sprite` shares one measurement with `diff_sprites`** instead of scanning every
  pixel with `getPixel` (#172). Its answer is identical, pinned on the sprite from the
  issue before the change, and the scan is 5.2x cheaper over a 1024x1024 frame.

- **The tween's anchor and sample cap live where CI can test them** (#149). Both are
  arithmetic over the source cel's drawn bounds and both existed only in Lua, so a
  regression in either kept CI green and would have surfaced only in a `--run-aseprite`
  run, the tier CI does not run. The bounds are the editor's to measure and `tween_cels`
  is one Aseprite launch by design, so the authority now lives in `core/inbetween.py`
  with pure tests, the Lua carries a transcription, and a test holds the two together: a
  one-pixel error planted in the Lua anchor fails both of them.

- **The README tool catalogue is tested** (#155). Every name in a catalogue or workflow
  row is a registered tool, every registered tool has exactly one row, no row names
  nothing, and every tool count in the prose matches the registry; failures name the
  offending tool and the README line. The catalogue was already in sync, so this is a
  regression guard for the structural drift that a previous pass had to fix with a
  throwaway script. It replaces two weaker checks, one of which accepted a tool name
  anywhere in the document including prose, the other of which verified only the headline
  count and not the contents map that carries the same number.

- **The em dash check looks at files nobody has staged yet.** It listed tracked files
  only, so a new document carrying the character passed locally and would have failed
  only on CI, which is the one situation the check exists for.

- **Removed every em dash from tracked content, and added the test that keeps it that
  way.** The project does not use U+2014, new work had respected that for a long time,
  and the tree still carried 121 of them across 43 files. That is not a cosmetic
  inconsistency: it is what made the rule unenforceable. A `git grep` over a dirty
  baseline reports the same hits on every run, so there was no way to tell a new
  violation from an old one, and the convention could only ever be upheld by whoever
  happened to remember it.

  Each occurrence was replaced with the punctuation that fits rather than with one
  substitute, because the character was doing three different jobs: separating a label
  from its description (now a colon, which is most of the CHANGELOG's feature rows),
  joining two independent clauses (a semicolon), and marking an appositive or an aside
  (a comma). Six sites needed rewording instead, where no single mark read properly.
  Released CHANGELOG sections are included: the punctuation changes, the record does not.

  `tests/test_style.py` now fails on any tracked file containing the character, naming
  every offender as `file:line` with its text, and it builds the character from its code
  point so the test is not itself the thing it forbids. `docs/TOOLS.md` is generated from
  docstrings, so the fix there was upstream in the docstrings; the test asserts that file
  is still tracked, because if it stopped being tracked a regression could land through
  the generator with nothing failing.

- **`set_color_mode` no longer risks turning a large conversion into a timeout.** The
  tool counts every drawn pixel before and after a conversion to indexed, so it can
  refuse one that would make art disappear, and nothing bounded that scan but the
  invocation timeout. On the sprites this server is used on it is free; on a 4096x4096
  sheet of several frames it is tens of millions of pixels counted twice, and the only
  backstop was `ASEPRITE_MCP_TIMEOUT` turning a working conversion into a timeout with
  nothing useful in it.

  Past `MAX_VERIFY_PIXELS` (33,554,432, the canvas area times the frame count) the
  conversion now runs and reports `verified: false` with a reason naming the measurement
  and pointing at `diff_sprites`, instead of being refused. Refusing would have traded a
  rare slow call for a permanent gap in a capability, which is worse than the problem.
  Indexed targets now always carry `verified`, so the caller branches on a field rather
  than on whether `drawn_pixels` happens to be present.

  The count itself moved into the Lua prelude, where `diff_sprites` and `set_color_mode`
  share one implementation instead of carrying a loop each. The shared version reads
  alpha at a fixed byte stride out of `Image.bytes` rather than calling `getPixel` per
  pixel, measured at 0.088us per pixel against 0.58us, so the scan is about 6.6 times
  cheaper as well as bounded. Two implementations of one number were two chances to be
  wrong about indexed transparency, which has already shipped here once.

- **The pixel-loss refusal no longer guesses which palette was at fault.** It used to
  pick one of two remedies based on `palette_source`, and the `from_art` branch said
  "Unexpected with palette_source='from_art'" because no case reaching it was ever
  found: quantizing from the art is what stops pixels being lost. A message that has
  never run cannot be relied on to be right when it finally does, so both remedies are
  now offered and neither route is blamed.

### Fixed

- **Nine write paths ignored the active selection and reported `selection_applied`
  anyway** (#199). A caller who scoped an edit to a character's armour and ran
  `adjust_brightness_contrast` recoloured the whole character and was told the selection
  had been applied. This is the inverse of #181, and the worse half of it: a missing count
  can be noticed, a false claim cannot.

  `img_set` in the prelude was the only write that consulted the mask. The anti-aliased
  coverage write, the flood fill behind `fill_area`, `_pixel_pass` (so `invert_colors`,
  `desaturate`, `adjust_brightness_contrast` and `adjust_hue_saturation`),
  `replace_color` in both `effects.py` and the batch runner, `add_outline`'s marks and
  `mirror_layer`'s two axes all called `Image:drawPixel` directly, so they skipped the
  check and the `pixels_outside_selection` counter together, while the harness stamped
  `selection_applied` from `_sel ~= nil` and had no way to know the body had not honoured
  it. The correct behaviour sat one line away: hard-edged `draw_line` not only clipped, it
  reported `pixels_outside_selection: 8` on the same canvas where the others reported
  nothing.

  The rule now lives in one function, `masked_out`, which `img_set` and the three prelude
  paths all use, because having it in two places is how this happened. The flood fill
  treats a masked pixel as a wall rather than a hole: not painting it is only half the
  answer, since spreading *through* it leaks the fill around the selection and paints the
  far side of the region the mask was there to protect. It counts each refused pixel once,
  because a masked pixel is never painted, so it keeps matching the fill's target and can
  be reached again from each of its four neighbours.

  Six writes deliberately keep using `Image:drawPixel`, each with a comment saying why,
  because **a selection is in canvas space** and these are not: `paint_tile_pixels` writes
  a tileset tile's own image in tile-local coordinates, three tilemap writes address a grid
  of tile *indices* by column and row, and `sort_palette`'s reindex rewrites every pixel's
  palette index after the palette is reordered, so clipping it would leave the unselected
  pixels pointing at the old entries and visibly corrupt the sprite. Sweeping every
  `drawPixel` would have broken three tools.

  `tests/test_selection_scoping.py` holds one case per write path and asserts the pixels
  outside the mask rather than a count, since a count can be satisfied by a tool that wrote
  the right number of pixels in the wrong places. Each case is arranged so it fails without
  the fix, which was checked by reverting it, and the no-selection half is pinned too, on a
  canvas that is deliberately not uniform: on a flat one, mirroring copies red onto red and
  three of the four cases could not have told a working tool from one that wrote nothing.

  This closes #80, which asked for the effects tools to gain selection scoping, by a
  different route than it proposed: its premise was that "the `app.command.*` filters
  honour the active mask", and `effects.py` contains no `app.command` calls at all.

- **A write whose selection masked out every pixel reported no counts at all** (#181).
  The result harness attaches the pixel counters under one gate, and `_px_masked` was
  read inside that gate without being part of it. A write that drew nothing left the
  other three counters at zero, so the whole block was skipped and
  `pixels_outside_selection` went with it: the call came back `ok: true` with
  `selection_applied: true` and no number anywhere, in the one case where the number is
  the entire answer. A mask that ate ten pixels is not an absence of pixels. One term
  added to the gate. The other half is pinned as well, that a write made with no
  selection still grows neither field, because not reporting a zero is the reason the
  gate is there at all.

- **The `.msk` selection sidecar outlived the sprite it belonged to** (#182). A selection
  is not stored in the .aseprite file, so it lives in a sidecar beside the sprite and is
  reloaded whenever that sprite is opened. `create_sprite(overwrite=True)` wrote a brand
  new sprite over an old one and left the old one's sidecar sitting beside it, so the new
  sprite opened carrying a selection from a sprite that no longer existed and every edit
  outside that rectangle was dropped. What eventually surfaced was "Nothing to shade: no
  pixel matched" from a later call, several steps from the cause and clean on a fresh
  workspace, which reads as nondeterminism rather than as a leftover file.
  `save_sprite_as` and `import_image` had the same hole.

  The suffix and the two helpers now live in `core/paths.py` with the rest of the path
  policy, because the selection tools that write the sidecar and the sprite tools that
  have to discard it need the same answer, and two modules guessing at the same suffix is
  how that stops being true. `create_sprite` reports `discarded_selection` when there was
  one to discard and says nothing when there was not. Deliberately not done by the
  exports: `with_suffix` maps `hero.png` and `hero.aseprite` onto one `hero.msk`, so an
  export doing this would throw away the selection of the sprite it was exporting. A
  sidecar that exists and cannot be removed raises rather than being swallowed, because
  handing back a new sprite still carrying an old one's selection is the failure, not the
  error about it. The test that matters is not the missing file but the next edit, which
  now writes all 256 pixels of a 16x16 fill.

- **A tween pivoted on a box measured by a different definition of empty than the count
  beside it** (#176). `Image:shrinkBounds` honours the sprite's transparent index only, so
  a pixel held in a palette entry that is itself transparent counted as content to it.
  Measured on an indexed sprite with art on rows 2 to 5 and one such pixel on row 13,
  `tween_cels` reported `source_bounds` of height 12 and put a bottom anchor at y=13,
  while `source_pixels` correctly said 16: a squash meant to keep a character's feet on
  the floor pivoted eight rows beneath them. `tween_cels` and both passes of
  `smear_frame` now measure with `visible_extent`, which is the definition the counts use.
  The two remaining `shrinkBounds` calls in that module are left alone on purpose, with
  the reasoning written where they are: one trims a cel being written, where a pixel in a
  transparent entry is real data that cropping would discard, and the other reports a
  single generous number rather than two that conflict.

- **`remove_stray_pixels` traded a two-colour speck instead of cleaning it** (#177). Each
  pixel of the speck is a stray whose only opaque neighbour is the other one, so the rule
  had each take the other's colour: `#ff00ff #00ff00` became `#00ff00 #ff00ff`, the pass
  reported two replacements having cleaned nothing, and a second pass traded them back, so
  the tool was not idempotent on its own output. A stray may now only take a colour from a
  pixel that is staying, so a speck with no staying neighbour is left exactly as it was and
  the count says zero. `erase_isolated` with `min_cluster=2` is the route that cleans it.
  A stray touching the artwork is unaffected, which a control test pins.

- **`diff_sprites` measured `drawn_pixels` and `content` by two different definitions of
  indexed transparency** (#172). The count treated both the sprite's transparent index and
  any palette entry whose own alpha is 0 as empty; the content box came from
  `Image:shrinkBounds`, which honours the transparent index only. On an 8x8 indexed sprite
  holding one pixel in a transparent palette entry that read `drawn_pixels: 4` beside a
  5x5 box whose corner nothing in the sprite could draw. Both now come from one prelude
  measurement, so they cannot disagree rather than merely agreeing today. RGB and
  grayscale results are unchanged.

- **`cast_shadow` on a background subject drew a confident wrong shadow.** A background is
  opaque and fills the canvas, so the measured subject box was the canvas itself. The issue
  reported this as a confusing `light_height` error, and that is the better case: measured
  on a 40x40 sprite with defaults the tool *succeeded*, casting an ellipse from the
  canvas's own outline and reporting `ok: true`. It is now refused with the reason a
  background cannot cast a shadow, naming `convert_background_to_layer` (#146).

- **`cast_shadow` says what the floor it clipped to actually is** (#146). A `ground_layer`
  is still consulted for its drawn pixels alone, which is the right question for a clip, so
  a hidden floor or one at a tenth opacity still catches a shadow; what is new is that the
  result carries `ground_layer`, `ground_layer_visible`, `ground_layer_opacity` and
  `ground_layer_hidden`, and `warnings` names whatever is switched off. Aseprite's
  visibility is per layer, so a floor inside a hidden group reported itself visible while
  nothing of it reached the picture; the check walks the enclosing groups for that reason.

- **A smear tapered against its subject's bounding box rather than its own width** (#150).
  The rule measured distance from the box's centre line, so a part of the shape far from
  the middle of the box lost its trail however wide it was. Measured on an L of a 4px bar
  and a 16px foot, moved down, the trail depth per column went from `0 1 2 2 | 3 4 5 6 6 5
  4 3 2 2 1 0` to `2 6 6 2 | 3 4 5 6 6 5 4 3 2 2 1 0`: one lens centred on the box before,
  two lenses after, each centred on its own part. The foot is identical in both, which is
  the sign the change is targeted rather than sweeping. A line's span is its lowest and
  highest opaque pixel, so a ring's trail still draws through its own hole, which is
  measured as unchanged rather than claimed.


- **Sorting a palette corrupted an indexed sprite that had linked cels.** `sort_palette`
  remaps every pixel through the same table it reorders the palette with, so the image
  looks identical afterwards. It did that by looping over `spr.cels` and assigning
  `cel.image`, and linked cels share one `CelData`: the shared image was therefore
  remapped once per linked frame. A four frame hold came back remapped four times, so
  index 1 became 2, then 0, then 3, then 1 again, and art drawn in the darkest colour of
  a four colour palette read back mid grey while the tool reported success and promised
  the picture was unchanged. The corruption scaled with the size of the link group, which
  is why a two frame hold looked almost right. Each distinct image is now collected
  before anything is written and remapped exactly once; the links are preserved, because
  every frame in a group shows the same drawing and all of them want the same remap.
  Found while looking into the linked-cel reporting below.
- **An edit to a linked cel said nothing about the frames it also changed.** Linked cels
  share one image, so `draw_pixels(..., frame=2)` on four linked frames changes all four.
  That is correct and is the point of linking: `link_cels` says "editing any of them
  edits all of them", and Aseprite itself paints every frame sharing a cel. What was
  wrong is that the result said `frame: 2, pixels_written: 1` and stopped there, so the
  only way to know four frames had moved was to have called `get_cel` first and thought
  about it. The frames an edit also reached are now reported as
  `linked_frames_also_changed`, attached by the same harness that reports the pixel
  counts, so all thirteen tools that commit an image say it without each one having to
  remember to.

  The first attempt at this broke the frame out of the group instead, on the reasoning
  that a call naming a frame means that frame. Two existing tests caught it, and they
  were right: one of them exists precisely to notice if linking ever quietly becomes
  copying. Propagation is the feature, silence was the defect, and only the silence is
  fixed.
- **A palette could hold a colour that can never be drawn, and said nothing.** An
  indexed pixel is an offset, and one offset means "no pixel here", so an opaque colour
  sitting at the sprite's transparent index is in the palette, is returned by
  `get_palette`, and resolves to its nearest *drawable* neighbour when anything asks for
  it. A ramp written darkest-first, which is the natural order, puts its darkest colour
  at index 0 and loses it: the shading comes out banded and every tool reports success.
  The six tools that write a palette (`set_palette`, `set_palette_color`,
  `add_palette_color`, `resize_palette`, `load_palette`, `sort_palette`) now report it,
  naming the entry, the index and `set_transparent_color`.

  A warning rather than a refusal, because an opaque entry at index 0 is perfectly
  reasonable for a sprite that never draws that colour. Nothing is said about RGB or
  grayscale sprites, where a pixel carries its own alpha and the transparent index means
  nothing, so the reading cannot be noise on the common case. And the transparent index
  is deliberately **not** moved to a transparent entry: that would reinterpret every
  existing index-0 pixel in the sprite as opaque, which is a worse and quieter kind of
  damage than the one being reported.

## [0.9.0] - 2026-10-01

The release that gave the server a way to check its own work. `diff_sprites` answers the
question the measuring tools could not, which is not "is this any good" but "did my last
call do what I meant": it compares two frames and splits the difference into pixels that
entered or left the silhouette, pixels repainted inside it, and pixels that changed only
their alpha, because those are three different bugs. Indexed colour mode became usable at
all, having previously accepted every draw and silently discarded it. The shading layer
reached the top of the ramp with `specular_highlight`, `cast_shadow` and `glow`, all built
from ramp steps rather than from alpha. And the animation layer learned to make the frames
between two poses, with `tween_cels` and `smear_frame`.

Tool count goes from 134 to 147.

**Three behaviour changes to know about**, which is why this is 0.9.0 and not 0.8.2.
`set_color_mode(..., "indexed")` now builds the palette from the art by default rather
than mapping onto whatever palette the file was carrying, and **refuses** a conversion
that would make drawn pixels disappear; the old mapping is still available as
`palette_source="keep"`. `create_sprite(color_mode="indexed")` now produces a usable
33-colour palette instead of 256 identical blacks. And `color_mode="rgba"`, an
undocumented alias that used to be accepted as RGB, is now refused, which matches what
`set_color_mode` already did.

### Fixed
- **Indexed colour mode was unusable from either end.** An indexed pixel is an offset into
  a palette, and one offset, `transparentColor`, means "no pixel here" rather than a
  colour. Both the tool that created a palette and the tool that converted onto one were
  willing to answer a colour question with that offset, and neither said so.

  A sprite from `create_sprite(color_mode="indexed")` had a palette of 256 entries that
  were all opaque black. Every entry was therefore equidistant from every request, the
  first index won by being first, and index 0 is the transparent one: red, white and
  everything else resolved to "nothing is here", so every draw landed invisibly and
  reported the pixels it had written. A new indexed sprite now gets a 33-colour palette,
  a transparent entry at index 0 followed by the 32 colours Aseprite ships as its
  default, and a `background` colour the palette does not already hold is added to it so
  the background is the colour that was asked for rather than the nearest one available
  (#138).

  `set_color_mode(..., "indexed")` mapped the art against whatever palette the sprite was
  carrying, and a saved RGB sprite carries a single transparent entry. The art did not
  survive: every pixel pointed at that entry, the sprite read back empty, and the call
  returned ok. The conversion now quantizes the sprite's own colours into a palette first,
  across every frame, which is what the editor does; `palette_source="keep"` asks for the
  old behaviour, for a palette that was loaded or built on purpose (#137).

  `nearest_index` in the shared Lua prelude, which every drawing tool resolves colours
  through, no longer considers the transparent index or an entry whose own alpha is zero:
  neither can hold a visible pixel, so neither is an answer to "which colour is nearest",
  however near it is. It refuses outright, naming `add_palette_color` and `set_palette`,
  when the palette has nothing drawable at all. Tools that mean to write transparency are
  unaffected, since a request with zero alpha is answered with the transparent index
  before any nearest-match runs.

  `set_color_mode` now also **refuses** a conversion to indexed that would make drawn
  pixels disappear, names how many were at stake, and leaves the file on disk untouched.
  Losing colour accuracy is what indexed mode is for and still proceeds; losing pixels
  cannot be undone and was the whole of #137.

- **`set_color_mode` accepted any `dithering` string.** Aseprite takes
  `dithering = "no-such-dither"` without a word and converts with its default, so a
  misspelled algorithm reported success having done something other than what was asked.
  `dithering`, `palette_source` and `create_sprite`'s `color_mode` are now checked in
  Python, before a process is launched. `color_mode="rgba"` is refused rather than read as
  `"rgb"`: an RGB sprite here always has an alpha channel, so "rgba" is a guess about
  which of the three modes was meant, and `set_color_mode` already refused it.

- **A slice's user-data could be written but not read back.** `add_slice` and `set_slice`
  store `Slice.data`, and the whole point of sending it as `{"type": "hitbox", "id":
  "body"}` is that an engine reads a slice's type and id from it. Nothing reported it:
  `sprite_info` built each slice as `{name, bounds, center?, pivot?}` and dropped both
  `data` and `color`, and `list_slices` returns those entries, so it showed the same thing
  for a slice carrying structured data and a slice carrying nothing. The only way to see
  what a slice held was to write an export file and parse it, which is also why confirming
  the earlier slice-data fix was inconclusive the first time.

  `sprite_info` now reports `color` and, when it is not empty, `data` exactly as Aseprite
  stores it, so the string round-trips through `set_slice` unedited. `list_slices` adds
  `data_parsed` when that string is valid JSON, which is the shape worth sending; a slice
  with no user-data has neither field, so "set and forgot" and "never set" are
  distinguishable at last. Whether a string is a document is guessed in exactly one place,
  `core.slice_metadata.parse_user_data`, because an export and a readback describing the
  same slice differently is the failure worth preventing.

  That also removes a second slice reader. `export_slice_metadata` had a private Lua copy
  which was the only thing reporting a slice's colour and user-data, and it launched
  Aseprite a second time to use it, on top of the launch it already made for the sprite
  summary. Both now come from the shared serializer in one launch. Two copies of one
  reader drifting apart is exactly the bug fixed in the indexed-transparency decode a
  release ago.

- **`health_check` reported a workspace no other tool would ever return.** Paths are
  canonicalised before the containment check, which is what stops a junction from reaching
  outside the workspace, and it means every tool hands back a resolved path. `health_check`
  reported the configured value instead. On a machine where `Documents` is relocated behind
  a junction, which is a common way to move it off the system drive, the two differed by
  drive letter: `health_check` said `C:\Users\x\Documents\aseprite-mcp` while
  `create_sprite` said `F:\Users\x\Documents\aseprite-mcp`. They are one directory reached
  two ways, but two paths on different drives is also exactly what a sandbox escape looks
  like, and it cost real investigation time to rule that out, including checking whether a
  file had been written outside the workspace.

  `workspace` is now the resolved path, because that is where files land and what the other
  tools report, and the configured value appears beside it as `workspace_configured` with a
  note saying the two are the same place, only when they differ. The canonicalisation is
  stated in the tool's own description too, since that is where a caller looks first.
  `config.resolved_workspace` is now the single definition of where the workspace is, so
  the report and the containment check cannot drift apart about it.

  Fixed in passing: `health_check` read the workspace while building its result, so a
  workspace that could not be created raised out of the tool instead of being reported. The
  one tool whose job is to say what is wrong said nothing at all, and took every other check
  down with it. An unusable workspace is now a `workspace_error` field with `ok` false, and
  the rest of the self-test is still reported.

- **Transparent pixels counted as drawn on indexed sprites.** The Lua prelude resolves an
  indexed pixel through `spr.transparentColor` before the palette, and `tools/inspect.py`
  had two local copies of that decode, neither of which did. On a sprite whose transparent
  index points at a palette entry that is itself opaque, every transparent pixel read back
  as that colour: `assess_sprite` reported an 8x8 sprite with nine drawn pixels as having
  all sixty-four, along with the canvas usage, bounding box, colour count and silhouette
  that follow from it, and `get_pixels` returned opaque colours for pixels that were not
  there, including in the `map` format whose whole purpose is to be readable at a glance.
  Both copies are gone; there is one decode now, the prelude's, which is what everything
  else already used. Found while designing `diff_sprites`, which has to pick one
  definition of transparent and would otherwise have disagreed with `assess_sprite`.

### Added
- **Python 3.14 is supported and tested.** `requires-python = ">=3.10"` has no upper
  bound, so it already admitted 3.14 while CI stopped at 3.13: the package told pip it
  worked on an interpreter the suite had never run on. 3.14 is now in the CI matrix,
  having been run against locally first, and the per-minor classifiers PyPI's sidebar and
  search filters read are present for the first time (they were absent entirely, leaving
  only `Programming Language :: Python :: 3`). A test ties the classifiers, the
  `requires-python` floor and the CI matrix together, because the defect was the two
  drifting apart rather than either value being wrong.
- **`tween_cels`: the three things an inbetween does that nothing here could do.**
  `offset_cels` moves a cel along a path, and that is one of four. The other three, a
  scale, a turn and a fade, had no tool: a ten-frame fade was ten `set_cel_opacity` calls,
  and a spinning coin was one `rotate_sprite` per frame on a scratch file, four Aseprite
  launches a frame. This writes every listed frame in one launch.

  It interpolates a **transform, not pixels**. Blending two drawings gives a double
  exposure, two silhouettes at half strength, which reads as a mistake rather than as
  motion, so there is one source drawing and every frame is that drawing resampled by its
  share of the change. Each frame samples the pristine original rather than the frame
  before it, so the rounding never compounds: reaching 40 degrees in eight frames and in
  two gives the same final cel, which is a test.

  Three decisions worth stating. The **anchor** is the point the transform holds still and
  it is read from the cel's own drawn bounds, so `anchor="bottom"` squashes onto the
  ground instead of near it, and `validate_loop`'s contact-edge check confirms the contact
  row did not move (it measures 0 drift). The vertical scale can be given separately, so a
  squash is wider as it is shorter, which is what makes a bouncing ball read as weight
  rather than as a zoom. And the fade sets the cel's own **opacity** rather than baking
  alpha, because a baked fade invents colours that are not on the palette, so a pure
  opacity tween leaves every frame's pixels byte-identical.

  Sampling is nearest-neighbour and copies the source pixel whole, so no colour appears
  that the drawing did not already contain and `palette_conformance` is unchanged across a
  quarter turn. The quarter turns are exact on purpose: `cos(radians(90))` is 6.1e-17, and
  sampling through that loses a row for no reason the caller could see. Rotation lands on
  whole degrees, and a frame sitting within 15 degrees of a quarter turn is reported in
  `warnings`, because nearest-neighbour sampling that shallow shuffles the edge pixels
  rather than turning the shape.

  What it refuses, rather than approximating: a from and to identical on every channel
  (each frame would be rewritten with the drawing the source already holds), a scale of
  zero, a group or tilemap layer, a source frame with no cel or nothing drawn on it, a
  frame whose transform lands entirely off the canvas, and **any frame that shares its
  image with another frame**. That last one is the sharp edge and it was measured rather
  than assumed: linked cels share one `CelData`, so the image, the position *and* the
  opacity are shared, and assigning to one of four linked cels changed all four. The
  refusal names the frames and points at `unlink_cels`. The generated cels are written
  through `newCel` and trimmed to their own content, so a cel's position stays a fact that
  `offset_cels` and `smear_frame` can read.

- **`smear_frame`: the piece of animation craft this server could not do at all.** Between
  two frames of a fast movement the eye expects a smear: one frame where the subject is
  drawn along its path, so the motion reads as speed rather than as teleportation.
  `stretch` elongates the subject back along the movement and thins it to a single pixel
  at the tip; `echo` draws it several times, each copy a step further down the ramp.

  **A smear made with alpha is a smear made of colours that are not in the palette.** Pass
  `ramp=` and every trail pixel is the nearest ramp entry to the subject's own colour
  there, stepped toward the dark end and clamped rather than wrapped, so
  `palette_conformance` stays at 1.0, which is the property every shading tool here holds
  to. Opacity remains the fallback when no ramp is given, and the result says in
  `warnings` that the fallback leaves the palette rather than letting that be discovered.

  The movement vector is **taken from the sprite** rather than restated by the caller: it
  is the shift between the centres of the drawn content on the two frames. The content
  box, not `cel.position`, because every tool here that writes a whole canvas back leaves
  the position at (0, 0) on every frame, and a position diff would read zero while the
  drawing plainly moved.

  A frame with no movement to smear is refused with both content boxes, rather than
  producing a blur of nothing, and so is a movement too short to smear at the given
  strength (it names the pixels and the length that would result). The subject is drawn
  last and comes back untouched, so the change is pixels entering the silhouette and
  nothing repainted inside it; only the named frame is written, which is why a linked cel
  is refused here too. `steps` is refused with `mode="stretch"` rather than silently
  ignored.

  The ramp matching lives in pure Python: the read pass returns the subject's distinct
  colours, Python matches them and builds a lookup table, and the generated Lua looks
  colours up without making a colour judgement. So there is one matcher with tests rather
  than a second one in Lua that nearly agrees with `shading.py`'s. (147 tools.)

- **The top end of the ramp: `specular_highlight`, and a second light for
  `shade_region_by_light`.** `shade_region_by_light` describes a form under one light and
  spreads the ramp's top step over the whole lit side, which is what a matte surface does
  and is why its output reads as plastic. Two things were missing above it.

  `specular_highlight` places the glint: a two or three pixel blob on the part of the form
  whose normal faces the *half-vector* between the light and the viewer, not the light
  itself. That offset toward the viewer is the whole difference between a specular and a
  brighter patch of diffuse, and it is why this is a tool rather than a larger `bias`.
  `size` is a pixel count rather than a radius, because a specular is two or three pixels
  and the point of the tool is that it stays that small; the pixels are grown outward from
  the brightest one so the result is one glint rather than dots scattered over every part
  of the form that happens to face the light. `tightness` is a threshold on that
  alignment, not an exponent: raising something to a power does not change the ranking, so
  an exponent would have been a parameter that did nothing.

  It will not touch an edge pixel. A glint on the silhouette's border reads as a hole
  punched in the form, so only pixels with all eight neighbours inside the region are
  candidates, and a region with no such pixel is refused with the same message
  `shade_region_by_light` already gives for a form too thin to shade. The two share their
  region mask, distance field and normals rather than computing them twice, because a
  specular derived from a slightly different normal field lands beside the highlight it is
  meant to sit inside.

  Two refusals are worth naming. A light that reflects nowhere on the form is refused with
  the best alignment the form actually offers, so the number to lower `tightness` to is in
  the error rather than a guess. And a glint painted in the colour that is already there
  is refused outright: shading with the full ramp leaves nothing above its top step, so
  the default workflow is to shade with the ramp minus its last entry and reserve that
  step, which the error says. Writing three pixels the colour they already were and
  reporting success would have been the no-op-that-looks-fine this project keeps finding.

  Its colour is the ramp's top step, so `palette_conformance` stays at 1.0. Metal is the
  one material whose specular is genuinely brighter than its own ramp, and
  `highlight_color` is the flag for it; the result reports `highlight_on_ramp` so a colour
  off the ramp is a stated trade rather than a silent conformance drop.

  `shade_region_by_light` also takes `fill_angle` and `fill_strength` now: a second,
  weaker light, which is how a shadow side stays readable instead of going flat at
  `ambient`. The two are summed and clamped rather than averaged, because averaging scales
  the key down as the fill comes up, so adding a fill light would have darkened the sprite
  overall and quietly cost it the ramp's top step. `fill_strength` is capped below 1: a
  fill matching the key puts the two terminators on opposite sides of one shape and adds
  up to the flat fill the shading was meant to replace. `per_step` in the result counts
  pixels per ramp entry, so "the fill lightened the shadow side" is a number rather than
  an impression. Omitting `fill_angle` leaves the output bit-identical to before.

- **`cast_shadow` and `glow`, both made of ramp steps rather than of alpha.**
  `add_drop_shadow` offsets a copy of the art and tints it, which is a sticker of the
  subject floating beside it, and `add_outline` gives one flat ring, which reads as a
  sticker too. Neither of the two effects every sprite eventually needs could be assembled
  from what was here.

  `cast_shadow` puts a shadow on a *surface*: away from the light, foreshortened by the
  light's height, an ellipse under the subject rather than a second silhouette. The
  direction is the opposite of `light_angle` and the length is the real cotangent of the
  light's elevation, so an overhead light casts straight down and a low one throws the
  shadow far to one side; the light's height moves the length and not the depth, since the
  depth is the floor's foreshortening and has nothing to do with the light. `ground_y`
  defaults to the subject's own contact row, the same measurement `validate_loop` reports
  as `contact_rows`, and `ground_layer` answers the other half of the geometry question:
  the shadow is clipped to that layer's pixels, so it cannot run off the edge of a
  platform and hang in the air, and a surface with nothing where the shadow falls is
  refused rather than drawn onto nothing. The core is the ramp's darkest step and each
  pixel of `softness` around it is one step lighter, so the penumbra is ramp entries
  arranged in space; `opacity` is the layer's, and the docstring says plainly that
  lowering it blends the shadow with the ground and takes the composite off the ramp.

  `glow` is several rings, each a step further down a ramp, hottest against the artwork.
  `falloff` chooses whether the steps are evenly spaced or drop away faster, which is the
  difference between a coloured border and something that reads as a light source, and
  `dither_edge` thins the outermost ring with an ordered pattern so the halo ends softly.
  That fade is in the coverage rather than in an alpha value, so every pixel it draws is
  still exactly a ramp entry and `palette_conformance` stays at 1.0. `base_color` scopes
  it, so a gem glows and the hand holding it does not; distance is measured out from those
  pixels but the glow is never painted over any part of the subject, so a body blocks its
  own gem's halo. The ring distances come from one chamfer pass over the inverted
  silhouette, which costs the same whatever the radius, where a neighbourhood scan per
  pixel would have been quadratic in it.

  Both write to their own layer below the subject, so the subject's cel is untouched and
  deleting one layer removes the effect, and both refuse a layer name that is already
  taken: `find_layer` resolves by name, so two layers called "glow" make every later call
  that names one ambiguous.

  `cast_shadow` also refuses a shadow it cannot rasterise. `ellipse_offsets` emits one
  Lua table per pixel of a filled ellipse's *area* and builds the whole list before
  anything is drawn, so that count is an allocation rather than a running time, and it is
  quadratic in radii that grow with both the subject's size and how low the light sits.
  On the widest canvas the geometry cap allows, a near-full-width subject under a low
  light asks for about 94 million points: an out-of-memory with nothing drawn, from
  arguments that are each individually valid, and invisible to any per-axis check for the
  same reason a dimension limit cannot see a 17 GB canvas. The count is now checked
  against `MAX_SHADOW_ELLIPSE_POINTS` before the rasteriser is called, the refusal names
  both radii and the remedy, and an accepted shadow reports `ellipse_points` so a caller
  can see how close it came. A penumbra longer than the ramp can express is refused the
  same way rather than stacking its outer rings onto the last entry and calling a flat
  band a soft edge.

  The shadow's geometry lives in `core/lighting.py` as pure arithmetic, where it is tested
  at four light angles with no editor, and is transcribed into Lua for drawing because
  only the editor knows the subject's drawn box. An integration test asserts the two
  agree on a real sprite, which is the only thing that keeps a formula in two places
  honest; the rounding in both is floor(v + 0.5) rather than Python's banker's rounding,
  which would otherwise have disagreed at a half pixel on even-width subjects. (145 tools.)

- **`diff_sprites`: compare two frames and say what changed.** An agent cannot look at
  its own sprite, and the gap that leaves is not "is this good" (`assess_sprite` answers
  that) but "did my last call do what I meant". Nothing here could answer it: the only way
  to tell an edit that landed from one that quietly went nowhere was to read both frames
  back as pixels and compare them by hand, 4096 at a time.

  The report is four counts that add up to the total, because "changed" on its own means
  several different things and they are different bugs. Pixels that *entered or left the
  silhouette* move the shape itself, and with it the collision box, the outline and the
  trimmed export box; pixels *repainted inside* it changed colour; pixels that changed
  *alpha alone* are an opacity or anti-aliasing change rather than a repaint. The issue
  asking for this proposed a single changed-pixel count, which would have reported a
  shading pass that ate the outline and a shading pass that worked as the same number.

  Nothing changed is the loudest result rather than the quietest, because an edit that
  went to the wrong layer, or was scoped by a selection nobody cleared, or was clipped off
  the canvas, looks exactly like an edit that was not needed. That case names the three
  usual causes in the order they are worth checking.

  A difference is never reported as a fault, since different is not wrong: pass `expect=`
  ("identical", "silhouette", "interior", "coverage", "mixed") and the measurement becomes
  a check with a pass or a fail, the way `ramp=` turns `assess_sprite` into a palette check.
  `layer=` compares one layer instead of the composite, which is the distinction that makes
  the tool useful at all, since every drawing tool writes to one layer and a composite can
  look unchanged while the layer under it was repainted. `other=` defaults to the sprite
  itself, so a frame-to-frame diff of one animation is the same call.

  It reads both frames in one Aseprite launch and never writes: the frames are rendered
  into scratch images, and a selection sidecar is deliberately not loaded, because a diff
  is a question about the whole frame. Different colour modes compare fine, so an indexed
  sprite can be checked against its RGB export. Finding the differences takes three
  narrowing passes rather than one scan, since almost no pixel in a frame changes: a native
  whole-frame comparison first, then one string comparison per row of the raw buffer, and
  only then per-pixel work on the rows that actually hold a difference. The per-pixel pass
  is the authority on what counts as changed, which matters because the cheaper tests
  disagree about pixels that are transparent in both frames, and a tool that trusted them
  would report "identical" and "47 pixels differ" in the same breath. (142 tools.)

- **A tag can say how many times it plays, and frames can be reordered.** Three gaps in
  the frame and tag layer, each of which forced a workaround that damaged the sprite.
  `add_tag` and `set_tag` now take `repeats`, which Aseprite has always stored and nothing
  here could write: 0 means forever, which is how a cycle is marked in the file, and 1 is
  a one-shot such as an attack or a death. `get_sprite_info` reports it, and `validate_loop`
  already read it, so a sprite now answers for itself whether its frames wrap instead of
  having to be told. A negative count is refused rather than passed on, because Aseprite
  stores -1 as 0, which means the opposite of the one-shot that was asked for; and a range
  edit no longer turns a one-shot into a loop, which it did because changing a tag's range
  recreates it and a new tag starts at 0.
- **`reverse_frames` and `move_frame`.** Reversing a walk to get its mirror, or fixing an
  ordering mistake, previously meant re-authoring the frames. Aseprite has no command that
  moves a frame, so a move is expressed as two reversals of the block between the two
  positions: nothing is copied, which means cels on every layer, frame durations and cel
  links all travel with the frame. A gapped frame list is refused, because Aseprite
  reverses everything between the first and the last frame of a selection and would
  silently take in the frames nobody named. Both tools report which tags overlapped the
  frames they touched: tags mark positions rather than pictures, so a tag over reordered
  frames now covers different drawings, and naming them is more use than either quietly
  re-pointing them or refusing the edit. (141 tools.)
- **`ramp_between` and `ramp_from_art`.** Every shading tool takes a `ramp`, and the only
  way to get one was `generate_ramp`, which grows a ramp outward from a single base
  colour: reaching a particular shadow and a particular highlight meant guessing at
  `hue_shift` until the ends landed near what was wanted. `ramp_between` takes the ends
  directly and returns them exactly as given. The middle is interpolated in Oklab, because
  interpolating hue between distant colours is what turns a blue-to-cream ramp magenta in
  the middle: at that distance both ways round the wheel are equally short and neither is
  a blend. `ramp_from_art` recovers the ramp a sprite is already painted with, which
  `extract_palette` could not do because a set of colours is not a ramp: the colours are
  grouped by luminance, each band is represented by the colour most of its pixels use, and
  `coverage` says what share of the art each step carries. It says when the art is not a
  ramp at all, by looking for colours of the same brightness with very different hues,
  which is two materials sharing a sprite; spread *along* a ramp is not a signal, since a
  cool shadow to a warm highlight legitimately crosses half the wheel. (139 tools.)
- **`gradient_map`** - the tool that brings art onto a ramp at all. Every other shading
  tool starts from art that is already on one: `shift_along_ramp` moves pixels between
  steps they belong to, and `shade_region_by_light` shades a region painted in one of the
  ramp's colours. Nothing handled the common starting point, which is an imported image,
  a photo traced over, or a gradient fill with more colours than the palette wants. Each
  pixel's luminance now picks its step, darkest to lightest, so a 64-colour gradient comes
  out as exactly the five colours it was given and `assess_sprite` reports a palette
  conformance of 1.0. `contrast` stretches the mapping around mid-grey and `bias` shifts
  it, because the useful control is not which colours are used but how much of the art
  each step takes; `dither` resolves the fraction between two steps with an ordered
  pattern, which reads as a gradient without adding a colour. Alpha is carried through, so
  anti-aliased edges keep their coverage and the silhouette does not move. (137 tools.)
- **`remove_stray_pixels`** - the noise `assess_sprite` counts, with something to do
  about it. A stray is a pixel with no neighbour of its own colour in any of the eight
  directions, which is what a shading pass leaves at a band boundary and what reads as
  dirt at sprite scale. Each one takes the most common colour among its opaque
  neighbours, so no colour that was not already there can appear, ramped art stays on its
  ramp, and the silhouette cannot move. A pixel whose only same-colour neighbour is
  diagonal is part of a dither and is left alone; `protect` names colours to keep, since
  a one-pixel specular is a stray by the definition and is meant to be there. This is not
  Aseprite's own Despeckle, a median filter which on a measured test added a colour, took
  the art off its ramp, and left *more* strays than it found. (136 tools.)
- **`assess_sprite`** - the quality metrics existed and nothing could reach them.
  `core/quality.py` has measured twelve things about a sprite since the hardening work,
  is unit-tested, and is how the shading tools prove they keep art on the palette; the
  only way to run it was a script. An agent could ask what a sprite *contains* and never
  whether it was any good. It now reports colours and ramps in use, painted pixels, noise
  (pixels with no neighbour of their own colour), jagged diagonals, the drawn box and how
  much of the canvas it fills, centring, silhouette asymmetry, palette conformance against
  a declared ramp, and optionally the tile seam per axis. Each measurement worth acting on
  comes back as a sentence naming the fault and the tool that fixes it, and clean art
  comes back with nothing to say, because a report that comments on every sprite is one
  nobody reads. The thresholds are relative to the art's own size: a raster circle is made
  of steps and is not told off for being round. (135 tools.)

### Changed
- **`assess_sprite`, `diff_sprites` and `get_selection` now advertise `readOnlyHint`.**
  All three write nothing, and none of them said so, which cost an approval prompt on
  exactly the tools an agent calls after every pass; approval fatigue is how a user ends
  up approving everything. `get_selection` was the sharper case: it matches the `get_*`
  prefix a client keyed on names rather than on annotations would auto-approve, so the
  gap is what made prefix matching look reasonable. A test now pins the direction that
  would actually hurt, a tool on that list which saves the caller's sprite, and it found
  `health_check` on its first run: that one does call `saveAs`, to a private temporary
  file it deletes again, so the exemption is written down with its reason and the test
  holds it to that reason.
- **The showcase art is cleaned and the creature redrawn.** `assess_sprite` was pointed at
  every showcase image as its first real job and found stray pixels in all of them, so the
  generators now clear them: the item sheet went from 60 to 39, the creature from 13 to 6
  per frame, the skeleton from 27 to 8, and the tile scene from 2,912 to 978 by picking
  its colour variation per 2x2 block rather than per pixel, which is texture instead of
  static. The creature also grew its stalk in every facing rather than only when facing
  away, where it looked like something growing out of the back of its head, and lost the
  pale belly patch that sat under its eyes and read as a full mouth; it has a small mouth
  now instead.

## [0.8.1] - 2026-09-30

### Changed
- **The showcase art is redrawn and now reproducible.** The item sheet and the
  eight-direction sheet were from the earliest version of the server: the sword was a
  clipped diagonal, and the eight facings were green blobs with a red line for a nose.
  Both are redrawn with the current tools, along with the tilemap scene and the skeleton,
  each item carrying its own ramp so a potion's glass, liquid and cork shade independently.
  The generators live in `scripts/showcase/` and reproduce every committed image
  byte-for-byte, so the pictures that advertise a tool change when the tool does.

## [0.8.0] - 2026-09-30

The release that made the server usable by any MCP client and gave it an opinion about
pixel art. It moves to the mcp 2.x SDK, closes two defects that silently corrupted files,
adds four new domains (shading, selections, animation, Minecraft resource packs) and takes
the tool count from 96 to 134.

Two behaviour changes to know about: a filled ellipse is now the same shape as its own
outline, so every filled ellipse has different pixels, and concurrent calls to one sprite
are now serialized rather than racing.

### Added
- **`link_cels` / `unlink_cels`, and `get_cel` now reports links.** A linked cel is one
  image appearing on several frames: editing any of them edits all of them, and the file
  stores the image once instead of once per frame. It is in every Aseprite file and how a
  held pose is actually drawn, and none of it was reachable from here. `get_cel` answers
  with `linked` and `linked_with`, so a held pose is visible as what it is rather than as
  frames that happen to look alike; the frames are reported rather than Aseprite's image
  ids, which are assigned per open and would look like state a caller could keep.
  `link_cels` keeps the first listed frame's image and drops what the others were showing,
  which is what linking means, so it is marked destructive and says so in its own
  description. (134 tools.)
- **`draw_ellipse_in_box`** - there was no way to draw an even-diameter circle. Every
  ellipse came from a centre and radii, so it was always an odd 2*radius+1 across: a disc
  could not be centred on a 32x32 canvas, and a circle could not line up with an
  even-width rectangle. The new tool takes the same bounding box as `draw_rectangle` and
  fills it exactly. An even side is drawn the way it is by hand, as the odd ellipse one
  pixel smaller with its middle row or column repeated, and an odd box gives pixel for
  pixel what `draw_ellipse` gives, because the ellipse geometry is now one function that
  both forms place differently rather than two rasterisers that nearly agree. The shared
  geometry note every drawing tool carries used to document the gap; it now names the way
  round it. (132 tools.)
- **`apply_timing_curve`** - uniform frame durations are the placeholder every animation
  starts with, and `validate_loop` has been warning about them with nothing to point at.
  Now there is: `hold_extremes` holds the ends of a cycle two and a half times as long as
  the poses it passes through, `attack` lays out anticipation, a strike snapped through in
  20 to 40ms, a held impact and a recovery, `ease_in` and `ease_out` start or end slow, and
  `flat` puts everything back. Individual poses can be named in `hold_frames` and
  `snap_frames`. Every frame comes back with the role it was given, so the result explains
  itself. A hold is always a longer duration and never a duplicated frame, which would cost
  a frame, shift every tag index, and hide the repeat from the very check that looks for
  repeated frames; the returned `frames_added` is there to be asserted on. Because easing
  the durations on top of eased spacing is the same curve twice, the cels are measured on
  the way through and the call warns rather than quietly reading as slow motion.
  (131 tools.)
- **`offset_cels`** - move a drawn cel along a path across frames in one Aseprite launch,
  instead of one call and one launch per frame with every intermediate position worked out
  by the caller. Give it the frames and the whole movement; the cel on the first frame
  stays where it is and the last lands exactly on target. `ease` shapes the spacing
  (`linear`, `ease_in`, `ease_out`, `ease_in_out`, or `gravity`, which keeps horizontal
  speed even while the vertical accelerates), and `arc_height` bends the path into a jump.
  Because cel positions are whole pixels, it is the running position that is rounded and
  not each step, so the leftover carries forward: a 43px slide over nine steps comes out
  5, 5, 4, 5, 5, 5, 4, 5, 5 rather than the alternating 5, 4, 5, 5, 4 that reads as a limp,
  and no frame lands as much as a pixel from the ideal curve. The returned `deltas` are
  the spacing a viewer sees, which `validate_loop` can then measure in the file.
  (130 tools.)
- **`validate_loop`** - an animation can now be checked instead of eyeballed. It renders
  every frame once, in a single Aseprite launch, and reports per-frame hashes, content
  bounding boxes, centroids, the bottom row of the drawn content, the spacing series and
  the durations, then names the faults a still frame hides: a last frame identical to the
  first (the loop shows one image twice at the wrap), identical adjacent frames (a pose
  held by repeating a frame instead of lengthening one), uniform placeholder timing,
  spacing that wobbles rather than eases, a contact edge that moves, and frames with
  nothing drawn on them. Scope it to a tag or to one layer, so a character can be measured
  without the background it stands on. The verdict fails only on faults that are wrong
  whatever the animation is doing; a bouncing ball is meant to leave the ground, so that
  is reported and not failed. (129 tools.)
- **Minecraft resource-pack domain** (4 tools): `export_minecraft_texture`,
  `validate_minecraft_texture`, `write_pack_mcmeta`, `write_texture_mcmeta`, plus a
  matching asset-spec kind and seam validation in `core/minecraft.py`. (117 tools.)
- **Undeclared arguments are rejected**, at both the tool and the batch-op level. The
  schema layer validates the parameters a tool declares and silently drops the rest, so
  `create_sprite(colour_mode="indexed")`, when the parameter is `color_mode`, returned ok
  and an RGB sprite: a confidently wrong asset with no signal to correct against.
  Accepted names come from each function's own signature, so the check cannot drift.
- `ASEPRITE_MCP_TRANSPORT` selects `stdio` (default), `streamable-http`, or `sse`, so
  agents that cannot spawn a local process can reach the server. Read the warning in the
  README first: file access here is scoped by a workspace directory, not by an identity.
- `python -m aseprite_mcp` works, which several clients document in preference to the
  console script, and which avoids holding `Scripts/aseprite-mcp.exe` open (that lock
  blocks `uv sync` on Windows while the server is running).
- **Declarative asset spec** (`aseprite_mcp.asset_spec.v1`): describe an asset in one
  document instead of orchestrating dozens of calls. Three tools: `validate_asset_spec`
  (is the spec valid?), `plan_asset_spec` (pure dry-run: the ordered steps a build would
  run, no Aseprite launched), and `build_asset_from_spec` (executes the plan via existing
  workflow/batch/export tools). Build is **structure only**: canvas, layers, frames, tags,
  slices, palette, and exports; it never draws pixels and hands the art back to the agent.
  Kinds: character, enemy, item_sheet, icon_set, tileset, walk_8dir. Pure schema/planner in
  `core/asset_spec.py`. (113 tools.)

### Fixed
- **A filled ellipse was a different shape from its own outline.** The same radii gave a
  disc that came to a one-pixel point at the pole and an outline with a five-pixel flat
  top, because the fill had its own per-row half-width formula while the outline was a
  midpoint ellipse. A filled circle therefore looked like a lemon, and `add_outline`
  around a filled disc did not reproduce `filled=False`. The fill is now the span between
  the edges the midpoint pass itself found, so the two are one shape rendered two ways,
  and `draw_ellipse_in_box` inherits it. **This changes the pixels of every filled
  ellipse**, including the placeholder in `create_character_sprite`: discs are rounder and
  slightly larger in area. Nothing in the suite depended on the old silhouette except one
  pixel count, which now counts the disc instead of remembering it.
- **One Aseprite integration test was running on CI, where there is no Aseprite.** The
  allowlist that decides which tests never need Aseprite was matched as a substring of the
  whole test id, so any test *function* whose name contained a listed module's name joined
  the always-run set: `test_animation.py::test_timing_never_touches_a_pixel` matched the
  entry for `tests/test_timing.py`. The match is on the module's own name now, which is
  what the list always meant.
- **The README's own tool catalogue was missing the same three domains the generated
  reference was.** Shading, selections and Minecraft resource packs had never been added
  to it by hand, so the front page listed 115 of 130 tools while claiming to be a
  catalogue. All four missing sections are there now (including the animation checks),
  and a test asserts every registered tool is named in `README.md`, the way one already
  asserts it for `docs/TOOLS.md`. The project layout in the README was two refactors
  behind and now describes `core/` and every tool module.
- **15 tools were missing from the tool reference.** `docs/TOOLS.md` is generated from
  the live registry and CI checks it is in sync, which looked like enough. It was not:
  only modules named in the generator's `GROUPS` list got a section and the rest were
  dropped in silence, so the header counted 128 tools while the file described 113, and
  `--check` compared that file against the same lossy output and passed. Shading,
  selections and the whole Minecraft domain were absent from the document an agent reads
  to find out what this server can do. All three are documented now; generation fails
  loudly when a tool module has no `GROUPS` entry; and tests assert the artifact itself
  covers every registered tool, so a missing entry cannot pass as up to date again. The
  README's tool count, which had drifted 11 behind, is now checked the same way.
- **Slice user-data could not carry structure.** `export_slice_metadata` derives a
  slice's `type` and `id` by parsing its `data`, so `{"type": "hitbox", "id": "body"}` is
  the shape worth sending, and it could not be sent: `add_slice` / `set_slice` declared
  `data: str`, while a client either sends structured user-data as an object or has a
  JSON-looking string parsed into one before the tool is reached. The value arrived as a
  dict and was refused by validation, or dropped before the call, leaving a slice with no
  data that exported as `type: "custom"` with a null `id`. A dict or list is now
  JSON-encoded before validation, so both forms work. The parameter still advertises a
  plain `string`, which keeps it usable by clients that require a concrete type.
- **Concurrent edits destroyed sprite files.** An Aseprite run is a read-modify-write
  over a whole sprite and nothing serialized those runs; all but one tool is sync, so
  FastMCP dispatches them through worker threads and a client that batches calls is
  enough to overlap them. Eight trials of two concurrent layer additions to one sprite:
  three kept only one edit, five left a file that no longer decoded, and all eight
  reported success. Invocations now hold a process-wide lock; the same trials keep both
  edits 8 of 8.
- **Caller text could forge the stdout result protocol.** Sentinels were a fixed prefix
  matched by line position, and the Lua escaper's `%c` class is byte-wise, so the UTF-8
  encodings of U+0085, U+2028 and U+2029 passed through raw while Python's `splitlines()`
  treats all three as line breaks. A layer name could therefore start a stdout line and
  claim to be a result or an error; the forged error was raised as the server's own, and
  since the name was saved first, the sprite stayed poisoned on every later call. The
  same trick forged a success. Sentinels are now per-run, framed with a nonce generated
  after the arguments are serialized, so a payload cannot name the token it would have to
  guess. Duplicate sentinels are refused rather than resolved by last-one-wins.
- **`run_cli` reported refused work as success.** Aseprite's CLI exits 0 for arguments it
  rejected, so a bogus flag or a missing input file raised nothing. Non-empty stderr now
  fails the call.
- **Exports no longer claim work they did not do.** The return dict echoed the requested
  value after the code had clamped it: `export_png(frame=99)` on a one-frame sprite
  returned `{"ok": true, "frame": 99}` having written frame 1, and `scale=0` returned
  scale 0 having used 1.
- A non-object Lua result is refused rather than handed to callers that index into it,
  and output truncation no longer keeps the partial first line, which could both hide a
  real sentinel and, at a computable offset, expose caller text as one.
- A non-executable `ASEPRITE_PATH` raises `AsepriteNotFoundError` instead of a bare
  `OSError`, and the Aseprite child gets `stdin=DEVNULL` so it cannot inherit the
  client's JSON-RPC stream.
- README no longer advertises a stale tool count.
- **No-clobber policy was not actually universal.** Six output-writing tools
  (`export_layer`, `export_layers`, `export_tags`, `export_frames`, `export_onion_skin`,
  `import_image`) resolved their destination with `resolve_path()` instead of
  `ensure_output_path()`, so they silently overwrote existing files while `SECURITY.md`
  and the README documented the opposite. All six now honour the policy and accept
  `overwrite=True`.
- **Server instructions described the pre-sandbox behaviour.** The `INSTRUCTIONS` string
  the agent reads still said absolute paths were "honoured as-is"; it now describes the
  sandbox and the no-clobber default.

### Security
- **Pattern exports are no-clobber too.** Aseprite expands `{frame}`/`{layer}`/`{tag}`
  patterns itself, so the concrete filenames aren't known up front. `ensure_output_pattern`
  refuses when anything the pattern could expand into already exists (literal text is
  glob-escaped, so a `[` in a filename can't cause a false conflict).
- **Canvas geometry is bounded.** `create_sprite` allowed 65535x65535 (~17 GB of pixels)
  and `resize_canvas` / `crop_sprite` / `scale_sprite` had no size validation at all.
  All four now go through `check_canvas_size`: 16384px per axis **and** 16,777,216 pixels
  of area, because two individually-legal axes can still be gigabytes. The `scale_sprite`
  `factor` path is checked inside Aseprite, where the source size is known, and rejects
  non-finite/non-positive factors up front.
- **Inline payloads are bounded.** `draw_image_base64` capped at 32 MB decoded (checked
  against the encoded length first, so an oversized payload is rejected without
  allocating the decode).
- **Text rasterization is budgeted while it renders.** `draw_text`'s 200,000-pixel cap
  previously fired *after* the coordinate list was fully materialized. With each source
  pixel becoming `scale**2` entries, the memory was already spent by the time the guard
  ran. The budget is now enforced during rasterization, and `scale`/`font_size` are
  capped at 64/512.
- **Timeouts can't be disabled.** `ASEPRITE_MCP_TIMEOUT` is clamped to 1-3600s; a
  negative, zero, NaN, or infinite value falls back to the default instead of making
  every call fail instantly or hang forever.
- **Executable resolution.** The `ASEPRITE_PATH` cache is keyed on the env var, so a
  change to it is no longer served a stale binary, and a path pointing at a *directory*
  is rejected with a message that says so.
- **Bounded process output, while it is read.** Aseprite's stdout/stderr are now drained
  into a bounded tail buffer (8M characters) by a reader thread per stream, replacing
  `subprocess.run(capture_output=True)`. Truncating after the fact could not prevent
  memory exhaustion, because `capture_output` accumulates the whole stream before it
  returns. The tail is what is kept, since the RESULT/ERROR sentinels are printed last.
- **Inline and source images are checked for declared dimensions.** A byte cap does not
  bound the raster: a solid-colour PNG compresses to a few hundred KB while declaring
  20000x20000, so it passes a 32 MB limit and then makes Aseprite allocate gigabytes.
  `stamp_file` and `draw_image_base64` now read the header with Pillow (no pixel decode)
  and enforce the canvas limits, converting Pillow's own bomb error into a typed one.
  Formats Pillow cannot identify, notably `.aseprite`, are passed through unchecked.
- **Sprite scaling accounts for every cel.** `SpriteSize` rescales each cel, so a legal
  target canvas still multiplies by the cel count: 100 full-frame cels of a 16x16 sprite
  scaled to 4096x4096 is ~1.7 Gpx, several GB of RGBA. The predicted aggregate is now
  bounded (`MAX_SPRITE_TOTAL_PIXELS`) before any of it is allocated.
- **The text budget counts plotted pixels, not the bounding box.** Folding `scale**2`
  into the glyph-box pre-check rejected a 7x7 box at scale 64 (200,704 > 200,000) even
  for a line of spaces that plots nothing. The bitmap allocation and the plotted-pixel
  budget are now separate limits.
- **Supply-chain hardening of CI**: GitHub Actions are now pinned to commit SHAs
  (`actions/checkout`, `astral-sh/setup-uv`) instead of mutable tags, and a
  `.github/dependabot.yml` keeps actions and Python deps (uv ecosystem) current via
  reviewed PRs (with version annotations). Future bumps are Dependabot PRs, not a manual
  floating-tag chore.
- **CodeQL** (`security-extended`) now scans `main`, every PR, and weekly on a schedule.

*The seven entries below were backfilled on 2026-10-01. They shipped in this release, in
PR #67, and were missing from the changelog entirely, which left `SECURITY.md` as their
only record: four of them sat labelled "(unreleased)" there through two releases and
others were dated to a `v0.7.1` that was never published. The changelog is where a
version claim is supposed to be settled, so the omission is the root cause rather than a
cosmetic gap.*

- **A junction could disclose names from outside the workspace.** `list_sprites` walked
  the workspace with `rglob`, and an NTFS junction is not a symlink as far as Python is
  concerned: `is_symlink()` is False for one, so the walk went straight through it and
  reported filenames and byte sizes from wherever it pointed. Every directory is now
  re-checked with `realpath` before the walk descends into it, which also stops a
  junction aimed at `C:\` from enumerating the whole drive, and every file is re-checked
  too, because `is_file()` and `stat()` follow a file symlink pointing outside.
- **A failing read built directory trees.** `resolve()` created the parent directory of
  whatever it was handed, so reading `a/b/c/d/e/absent.png` left five directories behind
  whether or not the call then succeeded. A caller could build an arbitrary tree inside
  the workspace out of nothing but calls that failed. Creating the parent is now opt-in
  (`create_parent=True`), which the output helpers in `core.paths` pass and a read does
  not.
- **Windows path components that are not files.** Three spellings pass a containment
  check and then do not behave like the file the caller named, so each is now refused
  with a message saying why. A component ending in a space or a dot has it stripped by
  Windows, so the path reported back would not be the path on disk. A component
  containing `:` names an NTFS alternate data stream, which is invisible to every
  listing and export tool here. A reserved device name (`CON`, `PRN`, `AUX`, `NUL`,
  `CONIN$`, `CONOUT$`, `COM0`-`COM9`, `LPT0`-`LPT9`) talks to the device instead of
  creating a file: a write to `NUL` is discarded and reported as a success, which is
  silent data loss with a positive result. The check is on the component's *stem*,
  because whether `NUL.png` is device-mapped varies by Windows build. All three are
  gated on Windows, since each is a legal POSIX filename and refusing it there would
  decline work for no reason.
- **The default workspace could land inside the Python installation.** The default was
  `<repo>/workspace`, derived from `parents[3]` of `core/config.py`, which is the repo
  root only in a `src/` checkout. `pyproject.toml` ships an `aseprite-mcp` console
  script, so `uvx aseprite-mcp` is the normal setup for anyone who has not cloned the
  repository, and there the same arithmetic pointed at `<venv>/Lib/workspace` on Windows
  or `/usr/lib/python3.12/workspace` on POSIX. Sprites written there are invisible to
  the user at best and a bare `PermissionError` at worst. The sibling default is now used
  only when the layout is genuinely a checkout, and otherwise a per-user data directory
  is used (`%LOCALAPPDATA%`, `~/Library/Application Support`, or `$XDG_DATA_HOME`).
- **A null byte in a filename was rejected only by accident.** Through Python 3.12 an
  embedded NUL made `Path.resolve()` raise `ValueError`, so the sandbox failed closed as
  a side effect of the standard library. Python 3.13 resolves such a path without
  complaint, and the sandbox then returned it as accepted. A guard that holds only
  because of an implementation detail is not a guard, and this one had already stopped
  holding on the newest interpreter the project supports, so the byte is now rejected
  explicitly.
- **`ASEPRITE_MCP_ALLOW_ABSOLUTE` skipped canonicalisation.** The permissive branch
  returned the path without `.resolve()`, so a path still containing `..` segments was
  handed back and landed verbatim in manifests and in the directory creation below it.
  Opting out of the containment check is not the same as opting out of knowing where the
  file is; both branches canonicalise now.
- **An unusable workspace is a typed error.** A workspace directory that cannot be
  created raised a bare `PermissionError` with no remedy in it, which is how sprites
  ended up aimed at `site-packages` in the first place. It is a `WorkspaceError` naming
  the directory and `ASEPRITE_MCP_WORKSPACE`.

### Changed
- **Requires `mcp[cli]>=2.0.0`.** The 2.x SDK removed `mcp.server.fastmcp`: `FastMCP` is
  now `MCPServer`, `Image` moved to `mcp.server.mcpserver`, `Tool.inputSchema` became
  `input_schema`, and `call_tool` gained a `context` parameter and returns a
  `CallToolResult`. This is a breaking dependency change: an environment pinned to
  mcp 1.x will not import this version. Verified against mcp 2.2.0 with the full suite,
  including the real-Aseprite tier.
- **Ruff lint in CI.** The project had no linter; `ruff check` now runs on `src`, `tests`,
  and `scripts` across the whole Python matrix. The 89 findings from the first run are
  fixed, including three `raise ... from` chains that were swallowing the original
  exception and a `zip()` whose equal-length invariant is now explicit (`strict=True`).
  The formatter is deliberately **not** wired up: it would rewrite 49 files and bury
  behavioural changes in noise.
- **CI runs are cancelled when superseded** on pull requests (never on `main`), and the
  workflow can be dispatched manually.
- **`py.typed`** ships in the wheel, so the annotations are visible to consumers.

## [0.7.0] - 2026-06-13

First engine-ready export layer: take a sprite all the way to game-engine resources.

### Added
- **Godot 4 export preset**: `export_godot_spriteframes` exports a sprite as a Godot 4
  `SpriteFrames` resource (.tres) plus a packed sheet (+ JSON rects): one Godot animation
  per Aseprite tag (or a single `default` animation when untagged), each frame an
  `AtlasTexture` region, with per-frame timing derived from Aseprite frame durations. The
  pure builder lives in `core/engines/godot.py`. v1 is SpriteFrames only: no
  pivot/origin/hitbox/9-slice; tag direction isn't mapped (Godot animations only loop).
- **Slice metadata export**: `export_slice_metadata` writes engine-agnostic
  `<sprite>_slices.json` (schema `aseprite_mcp.slice_metadata.v1`): every slice as
  `{name, type, id, bounds, pivot, nine_slice, color, data, raw_data}`. Type comes from a
  slice's JSON `data` field (`{"type":...}`) or the `<type>:<id>` name convention (hitbox,
  hurtbox, collision, interact, pivot, origin, attach, spawn, nine_slice; unknown → `custom`,
  never an error). 9-slice center and pivot are emitted whenever present. Pure builder in
  `core/slice_metadata.py`. (Now 110 tools.)
- **Hypothesis property tests** for the security-critical pure boundaries: `to_lua`
  (no break-out of Lua string literals), colour parsing (valid normalize, arbitrary text
  never crashes, channels stay 0–255), and the path sandbox (relative paths never escape;
  absolutes rejected). `hypothesis` added as a dev-only dependency.
- `scripts/release_gate.py`: one command runs the whole local gate (lint → pure tests →
  integration → docs-sync → build), fail-fast, with `--skip-aseprite` to mirror CI.

### Security
- **Collection size limits (DoS guard).** Batch op-lists and explicit pixel/point/tile/
  colour lists are now capped; exceeding a cap raises `ValidationFailed` before any work
  begins, with a message saying how to split the request. Caps: 500 batch operations,
  65,536 pixels/points, 65,536 tiles, 256 palette colours (`core/limits.py`). No env
  override yet.
- Added `SECURITY.md` documenting the threat model, protections, and how to report issues.

### Changed
- **CI** now builds the wheel + sdist and tests on Python 3.10/3.11/3.12/3.13.
- Fixed post-core-split file paths in `README.md` / `CONTRIBUTING.md` (the `core/` layout).

## [0.6.1] - 2026-06-13

Safety hardening patch release. The default output behaviour is now no-clobber.

### Security
- **No-clobber output policy**: output-writing tools (`create_sprite`, `save_sprite_as`,
  `export_png`, `export_gif`, `export_spritesheet`, `export_game_asset_bundle`) now refuse
  to overwrite an existing file by default. Pass `overwrite=True` to replace one
  intentionally. Multi-file exports (sprite sheet + JSON, asset bundle) validate **every**
  planned output up front, so they fail before writing anything if any target already exists.
  Sprite saves raise `WorkspaceError` on conflict; exports raise `ExportError`.
- **CI least privilege**: the GitHub Actions workflow now runs with
  `permissions: contents: read`.

### Added
- Regression coverage for workspace **symlink-escape** (pure-Python `tests/test_output_paths.py`,
  always run; symlink cases skip where the OS can't create symlinks) and `--run-aseprite`
  overwrite tests (`tests/test_overwrite.py`).

## [0.6.0] - 2026-06-12

### Added
- **Atomic batch operations**: `apply_operations(filename, operations, dry_run)` applies a
  curated set of 21 mutating ops (layers, frames, tags, drawing, slices, `replace_color`) to
  one sprite in a **single Aseprite process**, inside one `app.transaction`: open once → run
  all ops → save only if every op succeeds. `dry_run=True` validates the op list with **zero**
  Aseprite launches. Any failure rolls back, saves nothing, and names the failing op index.
  Returns a `workflow_manifest.v1` (kind `batch`).

### Changed
- **Internal hardening (since v0.5.0):**
  - Typed error hierarchy: `AsepriteMCPError` base with `ConfigError`/`AsepriteNotFoundError`/
    `WorkspaceError`/`AsepriteTimeoutError`/`LuaToolError`/`AsepriteCLIError`/`ExportError`/
    `ValidationFailed`. `AsepriteError` kept as a backwards-compatible alias.
  - Typed value models (`Point`/`Size`/`Rect`/`Pixel`/`ColorSpec`/`LayerRef`/`FrameRef`/
    `FrameRange`/`SpritePath`) at the validation boundary; `parse_color` delegates to `ColorSpec`.
  - `core/` vs MCP-tool split: reusable logic now lives in `aseprite_mcp.core` (importable
    without the FastMCP app); backwards-compatible top-level import shims are preserved.

## [0.5.0] - 2026-06-12

### Added
- **Workflow pack 2**: three more high-level generators, each returning a
  `workflow_manifest.v1` that suggests a follow-up `validate_sprite_for_game_export` call:
  `create_icon_set` and `create_rpg_item_sheet` (grid sheets with a placeholder + a named
  slice per cell) and `make_8_direction_walk_template` (frames + one animation tag per
  direction). `sprite_summary` now reports `slices`.
- **Top-of-README showcase**: a three-tier gallery (Easy / Medium / Hard) demonstrating
  the create → animate → validate → export pipeline, with media generated entirely via the
  MCP tools (`docs/assets/showcase/`).

## [0.4.0] - 2026-06-12

### Added
- **`validate_sprite_for_game_export`**: a game-readiness validation workflow. Checks
  optional criteria (dimensions / tile multiples, colour mode, frame counts, required
  animation tags, transparent-background expectations, palette budget, expected export
  files, sprite-sheet metadata) and returns a `workflow_manifest.v1` (kind `validation`)
  with `{passed, checks, errors, warnings}`. The pipeline is now create → animate →
  validate → export. Pure decision logic lives in `tools/validation.py` (unit-tested in CI).

## [0.3.0] - 2026-06-12

### Added
- **High-level workflow tools** that scaffold whole assets in one call and return a
  structured manifest (files, paths, frames, tags, dimensions, suggested next actions):
  `create_character_sprite`, `make_4_frame_idle_animation`, `create_tileset_project`,
  and `export_game_asset_bundle`. They compose the existing low-level tools: deterministic
  scaffolding, no AI/model generation.
- A `--run-aseprite` pytest flag gating the integration & golden suites; pure-Python unit
  tests always run. Golden-output tests assert exact dimensions, pixel colours, frame/layer
  counts, tag metadata, and exported geometry. `scripts/gen_tool_docs.py --check` verifies
  the tool docs are in sync (now enforced in CI).

## [0.2.0] - 2026-06-12

### Added
- `health_check` self-test tool: reports whether Aseprite is found, its version, the
  workspace, the registered tool count, and a real create-sprite + export-PNG round-trip.
- Pure-Python unit tests (`parse_color`, `to_lua`, path sandbox) that run in CI **without**
  an Aseprite install, giving real coverage even where the integration suite skips.

### Changed
- **Security: file access is now sandboxed to the workspace by default.** Relative paths
  only; absolute paths and paths that escape the workspace via `..` are rejected unless
  `ASEPRITE_MCP_ALLOW_ABSOLUTE=1` is set. (Previously absolute paths were always honoured.)

### Docs
- Promoted the slime animation + sprite to the README hero; added a Security section.

## [0.1.0] - 2026-06-12

Initial release. **98 tools** driving Aseprite 1.3+ headlessly via batch Lua scripting
and the Aseprite CLI.

### Added

- **Core engine**: Python→Lua serialization, a shared Lua prelude (JSON encoder,
  colour/pixel helpers, deterministic drawing primitives, `sprite_info`), and a runner
  that parses sentinel JSON / errors from `aseprite -b`.
- **Sprite lifecycle**: create, save-as, colour-mode conversion, resize canvas, crop,
  scale, flatten, trim-to-content, background ↔ layer conversion.
- **Inspection**: structured `get_sprite_info`, `render_preview` (returns a PNG image),
  `get_pixels`, `list_sprites`.
- **Layers**: add, group, remove, rename, properties, reorder, duplicate, merge-down.
- **Frames & tags**: add/duplicate/remove frames, per-frame & uniform durations,
  animation tags (forward/reverse/pingpong).
- **Cels**: inspect, reposition, opacity, copy between frames, delete.
- **Drawing**: pixels, lines (with pixel-perfect & anti-aliased modes), polylines,
  Bézier curves, rectangles, ellipses (with anti-aliased fill), flood fill, fill/clear.
- **Brushes & symmetry**: custom ASCII-mask brushes, pattern tiling, layer mirroring,
  symmetric pixel plotting.
- **Effects**: linear/radial gradients (with dithering), checkerboard, outline,
  drop shadow, colour replace, invert, brightness/contrast, hue/saturation, desaturate.
- **Text**: render text with a built-in bitmap font or any TrueType font.
- **Tilemaps**: create tilemap layers, define/paint tiles, place/read the tile grid.
- **Palette**: get/set, edit/add/resize entries, load files, transparency, extract
  unique colours, sort (with indexed remap), generate hue-shifted ramps.
- **Slices**: named regions with optional 9-patch center, pivot, colour, and data.
- **Image stamping**: composite files or inline base64 images onto a layer.
- **Transforms**: flip and rotate the whole sprite.
- **Export**: PNG, animated GIF, per-tag GIF, sprite sheets (+ JSON metadata, layer/tag
  filters & splits), per-frame, per-layer, per-tag files, and onion-skin composites.
- **Reference / rotoscope**: dimmed locked reference layers and per-frame reference
  sequences.
- **GUI companion mode**: `open_in_editor` opens a sprite in the live Aseprite window
  (non-blocking) so headless edits can be watched via Aseprite's reload-on-change.

[Unreleased]: https://github.com/MalloyTheDev/aseprite-mcp/compare/v0.11.0...main
[0.11.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.11.0
[0.10.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.10.0
[0.9.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.9.0
[0.8.1]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.8.1
[0.8.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.8.0
[0.7.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.7.0
[0.6.1]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.6.1
[0.6.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.6.0
[0.5.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.5.0
[0.4.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.4.0
[0.3.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.3.0
[0.2.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.2.0
[0.1.0]: https://github.com/MalloyTheDev/aseprite-mcp/releases/tag/v0.1.0
