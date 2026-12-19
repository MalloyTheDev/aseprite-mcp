# Aseprite Studio (beta)

Aseprite Studio is this project as a desktop app: a window where you draw with Claude
and by hand on the same sprite. It is the same 166 tools as the MCP server with their
own front end, and it needs no MCP client. It talks to Claude directly, with your own
Anthropic API key.

Which one do you want?

| | MCP server | Aseprite Studio |
| --- | --- | --- |
| Runs inside | Claude Desktop, Claude Code, or another MCP client | Its own window |
| Paid for by | Whatever plan your client is on | An Anthropic API key, per token |
| Live preview, hand editing, undo | Up to the client | Built in |

Both drive the same Aseprite with the same tools, and installing one does not get in the
way of the other. The studio is a beta; [What is and is not built](#what-is-and-is-not-built)
says where the edges are.

## Start it

You need what the server needs (Aseprite and Python 3.10+, see the
[README](../README.md#requirements)) and an Anthropic API key from the Anthropic console.
A Claude subscription does not include API usage; the key is billed separately.

**Make a key just for the studio, and give it a low monthly spend limit in the console.**
That one step bounds what a leaked key can cost, whatever else goes wrong, and nothing
the studio does can replace it. [Your API key](#your-api-key) explains why.

```bash
git clone https://github.com/MalloyTheDev/aseprite-mcp.git
cd aseprite-mcp
uv sync --locked --extra studio
uv run --no-sync aseprite-studio
```

The studio opens in its own window and asks for the key the first time, and checks it
with Anthropic when you save it ([Your API key](#your-api-key) has what the check says).
If `ANTHROPIC_API_KEY` is already set in the terminal you start it from, that key is used,
the studio does not ask, and it does not check that key.

`python -m aseprite_mcp.studio` is the same command, for an environment where the
console script is not on the path.

To start it from an icon afterwards, run `uv run --no-sync aseprite-studio --shortcut`
once. It puts a shortcut on your desktop that opens the studio with no terminal window.
The shortcut points at this clone, so it works for as long as the clone stays where it is.

| Option | What it does | Default |
| --- | --- | --- |
| `--model ID` | Claude model id. Also `ASEPRITE_STUDIO_MODEL`, and the picker in the window. | `claude-opus-5-5` |
| `--effort LEVEL` | `low`, `medium`, `high`, `xhigh` or `max`. Also `ASEPRITE_STUDIO_EFFORT`, and the picker. | `low` |
| `--max-spend DOLLARS` | The session's spending limit. Also `ASEPRITE_STUDIO_MAX_SPEND`, and the cost meter. | `5` |
| `--fresh` | Start a new conversation instead of picking up the last one. The others are kept, and so is the undo history. | off |
| `--shortcut` | Put an Aseprite Studio shortcut on the desktop (Windows) and exit. | off |
| `--browser` | Open in your default browser, not the app window. | off |
| `--no-open` | Open nothing; print the link and serve until Ctrl+C. | off |

`ASEPRITE_STUDIO_TOOLS=all` sends every tool definition with every request instead of
loading most of them on demand; see [What it costs](#what-it-costs).

`ASEPRITE_STUDIO_UNDO_MB` sets how much disk the undo history may use in the workspace,
as a whole number of megabytes from 16 to 65536 (256 if unset). A value outside that
range, or one that is not a whole number, stops the studio at start with a message that
says so. See [Stop, undo, new chat](#stop-undo-new-chat).

The studio reads the same variables as the server
([Configuration](../README.md#configuration)), so `ASEPRITE_MCP_WORKSPACE` chooses the
folder it works in and `ASEPRITE_PATH` chooses the Aseprite it drives.

The window needs a system web view (WebView2 on Windows, which Windows 11 includes).
Where the window library is not installed, the studio opens in the browser and says so.

### Started from an icon

Started from the shortcut there is no terminal, so nothing the studio prints can be
seen. Two things stand in for it:

- **A message box** says why, whenever the studio stops before its window opens:
  Aseprite's workspace cannot be used, the studio is already open there, the local
  port is blocked, a setting cannot be read. It is the same sentence a terminal would
  have shown.
- **A log** holds everything else. On Windows it is
  `%LOCALAPPDATA%\aseprite-mcp\logs\studio.log`, and the message box gives the path.
  It is kept to two small files, about a megabyte in all, and your API key and the
  window's one-time link are taken out of every line before it is written.

`--no-open` and `--browser` need a terminal: the first prints a link there, and the
second leaves the studio running with nothing but Ctrl+C to stop it. From an icon both
are refused, with a message box saying so.

### One studio per workspace

A second studio started on a workspace that already has one open is refused, and the
message names the one that is running. Two would overwrite each other's conversations and
undo history.
The check ends with the studio that made it, however it ends, so a crash never leaves
a workspace locked. To run two at once, give the second a different workspace with
`ASEPRITE_MCP_WORKSPACE`.

If the workspace's `.studio` folder is a link to another folder, the studio stops and
says so, because it would otherwise save the conversations and undo history wherever the
link leads. The same goes for the `.studio/conversations` and `.studio/undo` folders and
what is inside them: a link where a folder or a file should be is not followed.
That matters for a workspace you were sent or cloned: delete the link and start again.

## The window

- **Tools**, down the left edge, in groups: pencil, eraser, shade, fill and gradient; then
  the shape tools, then the selecting tools; then the colour picker and the hand; then the
  drawing colour and the second colour (the right button's). The shape tools (line,
  rectangle, ellipse) share one place in the strip, and so do the selecting tools (select,
  lasso, magic wand): the place shows the one you used last, and the small button at its
  corner opens the others beside it. Choosing one of them or pressing Esc closes the
  group, and opening one closes the other. Every tool keeps its key (see the table
  below).
- **The bar above the stage** has Undo and Redo, then **View** (the grids, rulers and the
  like; see [Looking around the sprite](#looking-around-the-sprite)), **Snap** (see
  [Snapping](#snapping)), the pixel grid, onion skin, check views and the zoom.
- **Options**, in one row under that bar: the options of the tool in use (brush, mirror,
  dither, filled shapes, the pixel-perfect pencil, what the fill and the wand match, the
  gradient's steps, the symmetry axes, the fields of a
  [transform](#transforming-a-selection)) and the recent colours. The row is one line at
  one height whichever tool is chosen. Options that do not fit move, last first and in
  order, into a **More** popover at the right end of the row, and come back when there
  is room; Esc closes the popover.
- **Status bar**, along the bottom: the zoom, the pixel under the pointer and its colour,
  the selection's size (**Sel** 4 x 4; the box of a transform that is floating), the layer
  and frame being drawn on, the tool in use, the pixel count of a stroke under way,
  **Saving** or **Not saved**, the tokens used, and the workspace. Each has its own place
  and none moves another: **Saving** comes and goes in a space kept for it.
- **Workspace**: the sprite and image files in the workspace folder, with thumbnails and
  a search box. **New** makes a blank sprite.
- **Stage**, in the middle: the sprite, drawn pixel for pixel. Scroll to zoom (see
  [Zoom and the stage](#zoom-and-the-stage)), hold Space to move it. Under it are the colours used in the frame, and the frames of the animation
  with a play button.
- **Conversation**, on the right: what you asked, what Claude said, and every tool call
  as it runs. A call opens to show its arguments and its result. A refused call is
  marked red and shows the refusal, which is also what Claude reads to correct itself.
  A picture in the conversation is one Claude rendered to look at. Claude's replies show
  a small, safe part of Markdown: **bold**, *italic*, `inline code`, fenced code blocks,
  numbered and bulleted lists, and paragraphs. Anything else stays as the characters it
  was written in: headings, links, images, tables and HTML are shown as plain text, a
  link is not clickable and no picture is loaded from an address in a reply. A marker
  that is never closed stays as written. While a reply is still arriving, only the
  blocks that are finished (up to the last blank line outside a code block) are shown as
  Markdown, and the rest shows as plain text until its block is done, so nothing is drawn
  and then taken back. Whichever way a turn ends (finished, stopped, an error, a cut
  connection), every reply is then drawn whole. A reply is read in time proportional to its length, and as it
  arrives only what is new is read and drawn, so a very long reply does not slow the page
  down piece by piece.
- **Inspect**, beside the conversation: the sprite's size and frames; its layers, which
  you can add, hide, reorder, rename, duplicate, clear and delete (choose one to draw on
  it); its [palette](#the-palette); its [animation tags](#frames-and-tags); replacing one
  colour with another; export to PNG, GIF or a sprite sheet, at actual size or scaled up;
  and **Measure this frame**, which runs the same assessment Claude uses on its own work.
- **The top bar**: the model, the effort, the cost meter and its limit. Each model in the
  picker shows its price against the default model's (for example "2x price" or "1/2
  price"; the label is one of 1x, 2x, 1/2 or 1/40), from the same price table as the meter; a model that table does not list shows
  its name alone. The model and the effort belong to the conversation: switch to another
  in the Chats list and its own choice comes back with it. A model or effort named when the
  studio was started (`--model`, `--effort` or the environment) wins over what a
  conversation was left with, for that run. A conversation saved before the studio
  recorded each conversation's effort reopens at `medium`, the default it was made at.
  Conversations keep the effort they were made with, and a new chat carries the effort in
  use. `--effort` or `ASEPRITE_STUDIO_EFFORT` at launch wins over both.

### Drawing by hand

Draw straight onto the stage. Each stroke is saved to the file when you lift the pointer,
through the same `draw_pixels` tool Claude uses, so there is nothing to export and
nothing to sync: open the file in Aseprite and it is already there.

- A stroke goes on the layer selected in **Inspect**, on the frame shown.
- **Layers are tracked by address**, not by name (`#2`, or `#3/1` for the first layer in
  the group at `#3`; see [The `layer` argument](../README.md#the-layer-argument)), so two
  layers with one name, a duplicate or one in each of two groups, are two rows and each can
  be drawn on. A layer with an empty name can be chosen and drawn on too. The row being
  drawn on is the only one marked, and the status line shows its name.
- **Duplicate** selects the copy, which sits directly above the original in the same
  group. Reordering a layer, and deleting another one, keep the selection on the layer you
  were drawing on. Deleting the layer being drawn on moves drawing to the top layer, and a
  notice says so.
- **Which layer stays selected.** The page keeps the stack it expects the file to hold: as
  it last read it, with its own layer changes (add, duplicate, rename, move, delete) applied.
  After a change made outside the page (an undo, a turn of Claude's, a save from another
  program) the sprite is read again and the layer being drawn on is looked for in it:
  - when its chain of names (its groups' names, then its own) belongs to no other layer,
    before or after the change, the page follows the layer to its new place, with no notice
    (Claude reordered the layers, say);
  - when the chain is shared with another layer, or is not yet known (the copy Duplicate
    just made), the layer is kept only while the whole stack is as the page expects it,
    counting its own changes;
  - otherwise, or when the layer is gone or was deleted, drawing goes to the top layer and a
    notice says "The layer being drawn on is not where it was, so drawing is on" and the
    layer's name, followed by "now."
  The limit: two layers with one name that swap places, with nothing else changed, cannot be
  told apart by their names, so the page cannot know which one it was drawing on. The notes
  Claude reads about what you did name a layer by its name and address, such as "the layer
  'body' ('#2')".
- One pointer at a time: while a stroke is under way, a second finger, a pen laid down
  with the mouse button held, or another mouse button is ignored and the first stroke
  carries on, so a touch screen or a pen draws as the mouse does. A stroke also ends,
  and is saved, if the browser takes the pointer away or the window loses focus.
  **Esc** takes back the stroke or shape being drawn (or a selection being dragged, or a
  guide or symmetry axis being dragged): the stage goes back as it was and nothing is sent. The browser's own right-click menu never
  opens over the stage.
- In the status bar, a running count shows how many pixels the stroke or shape under way
  would change. One write carries at most 20,000 pixels: a freehand stroke stops growing
  at that many, says so, and what it has is saved when you let go, while a shape that
  would be larger is refused whole when you let go (the count turns red while you drag)
  and nothing is drawn. Draw it smaller or in parts. A freehand stroke that fills up
  keeps the pixels the brush reaches first along its path, however fast it was drawn.
  A filled rectangle that would be
  too large is refused as soon as it is dragged, before any of its pixels are worked out
  (when there is a selection, only the part of the shape inside it counts toward the
  limit, so a big filled rectangle over a small selection draws just that part),
  and any other shape too large is shown as its box instead of its pixels, so dragging
  one over a very large sprite stays quick.
- **Shade** steps a pixel to the next darker colour the sprite already uses in the same
  family of hues, or the next lighter one with Shift held. It never invents a colour, so
  shading by hand keeps the palette as tight as it was. It works out the new colour from
  the pixel of the layer being drawn on, not from the picture of every layer, so a pixel
  that only another layer shows is left alone. Shade is turned off, with the reason on its
  button, on a tilemap layer, and on a sprite of more than 65,536 pixels with more than
  one layer, whose layers the studio does not read one at a time.
- **Fill** covers the connected area of the layer being drawn on that has the colour of
  the pixel you clicked (empty included), whatever the other layers show over it.
  **Eraser** erases only pixels the layer holds, and sends nothing for a stroke over empty
  ones, so it makes no undo step. **Picker** takes the colour as the sprite shows it; the
  **This layer** button beside it (K) makes it read the layer being drawn on instead, and
  say so when the layer has nothing at that pixel.
- **How the layer's pixels are known.** For a sprite of up to 65,536 pixels the studio
  reads the layer being drawn on, always, a sprite of one layer included, since the
  opacity of a cel can make the picture differ from the layer. Shade, fill and the eraser
  wait for that read (the first press says it is still reading, and draws nothing), then
  work from it. The read is made in the same line as the writes, so it finds the file as
  your earlier strokes left it, and your strokes after it are added in the order they were
  saved: on an RGB sprite strokes cost no further reading. On an indexed or grayscale
  sprite the file keeps the nearest palette colour or grey to the one sent, which the studio
  does not work out, so the layer is read again after each stroke, when a tool next needs
  it. Nothing is read while the animation plays or while you step through frames quickly:
  the layer is read about 300 ms after the stage stops on a frame, or at once when a tool
  needs it. Anything the studio cannot follow pixel by pixel
  lets the layer go the moment it starts, and the next tool use reads it again: Undo,
  Redo, a layer action, a transform, a palette change, a turn of Claude's, and a write the
  server refused or that failed. A write to another frame of the layer does too, since the
  two frames may share a cel. After such a change the stage's picture is older than the
  file until the frame is read again; drawing then reads the frame again and says "The file
  changed, so the frame is being read again. Draw in a moment."
- **Larger sprites.** Over 65,536 pixels the layers are not read one at a time. Shade is
  off for a sprite with several layers, as above. On a sprite of one layer, Shade and the
  picker work from the picture the stage shows, which is the layer only when its cel's
  opacity is 255: if it is lower the colours they work from are the faded ones, a known
  limit. On an indexed or grayscale sprite the picture stands in only once it has been read
  again from the file since the last stroke, so the first press after a stroke makes the
  stage read it and asks you to try again. Fill works out its area from the picture as
  shown. The picker's **This layer** mode picks nothing on such a sprite, and says to turn
  the mode off to pick from the picture. On a sprite with several layers the
  eraser reads the box its stroke covers, just before writing, and erases only what the
  layer has there, sending nothing over empty pixels; a box of more than 65,536 pixels, or
  one whose read failed, is erased as drawn.
- **The second colour.** Beside the drawing colour is a second one. The left button draws
  with the drawing colour and the right button with the second, with the pencil, line,
  rectangle, ellipse and fill; with Shade the right button steps lighter, as Shift does; the
  eraser erases with either; with the gradient the right button runs it from the second
  colour to the drawing colour. With the picker the right button picks into the second
  colour and leaves the drawing colour alone. The selecting tools and the wand take the
  left button only. **X** swaps the two. Holding **Alt** with any tool but the line,
  rectangle, ellipse and wand (where Alt means something else) picks a colour as the picker
  does.
- **Brush.** The pencil, eraser, shade, line, rectangle and ellipse draw with a brush from 1
  to 16 pixels across, square or round (the **Brush** and **Size** options; `[` and `]` change
  the size, U the shape). A round brush is a disc: a pixel is in it when its centre is
  inside the circle, and from three across up the box's four corners are left out, so it is
  the same shape left to right and top to bottom. An even size is centred on the pixel
  just left of and above the middle. The brush's outline follows the pointer over the
  stage; for the fill, wand, gradient and picker it is the one pixel they will act on. The
  outline is drawn over the picture and is no part of it: moving the pointer sends
  nothing and reads nothing.
- **Symmetry** (M, or the **Symmetry** option) mirrors what the pencil, eraser, shade,
  line, rectangle and ellipse put down: M goes round off, left and right, top and bottom,
  both. The axes start in the middle of the canvas. An axis at a whole number is an edge
  between two pixels; at a half it runs through the middle of a pixel, which is then its own
  mirror image. Drag an axis along the ruler (the top ruler for the vertical axis, the left
  one for the horizontal) and it lands on the nearest edge or pixel middle, or type it in
  the **Axis x** and **Axis y** boxes; **Centre**, or Shift+M, puts both back in the middle.
  A mirrored copy is drawn even when the pointer itself is off the canvas, so a stroke
  or shape dragged past the edge puts its other half on it. The fill, wand and gradient
  are not mirrored. The axes belong to the sprite and last
  until the page is reloaded; they are never written into it.
- **Shapes and their keys.** While dragging a line, rectangle or ellipse, **Shift** makes
  the line run at whichever of 0, 45 and 90 degrees and the slopes 2:1 and 1:2 is nearest
  to where the pointer is (a 2:1 line steps one pixel across for exactly every two along),
  and makes a rectangle a square and an ellipse a circle (both sides take the longer one,
  toward the pointer); **Alt** draws from the centre, the pixel pressed being the middle,
  so a rectangle or ellipse is an odd number of pixels across; **Ctrl** fills a rectangle
  or ellipse (the **Filled** switch, F, does it always). Pressing or letting go of a key
  while the pointer rests changes the shape at once. What is shown while dragging and what
  is saved come from the same working out, so they are the same pixels.
- **Dither** (T, or the **Dither** option) draws only some of the pixels a pencil, line,
  shape or fill covers: off, a checker, 25% (one pixel in each 2 by 2 block) or 75% (three).
  The pattern is worked out from the sprite's own x and y, not from where the stroke began,
  so separate strokes line up. The eraser and shade ignore it.
- **Fill and wand options.** **Contiguous** (A) is on: only pixels joined to the one clicked
  match; off, every matching pixel of the layer does. **Tolerance** (0 to 255, `{` and `}`
  by 8) is how far each of red, green, blue and alpha may differ from the clicked pixel's
  and still match; 0 means exactly the same. **8-way** (8) joins pixels corner to corner as
  well as side by side. **All layers** (Y) matches against the picture of every layer
  shown instead of the layer drawn on; the fill still goes on that layer only.
- **Magic wand** (W) selects what a fill would cover from the pixel clicked, with the same
  options, from the layer being drawn on (or the picture, with **All layers**). The result
  is an ordinary free-form selection, like a lasso's, so moving, flipping, turning, copying,
  pasting, Delete and the limit on the other tools all work on exactly those pixels. The
  wand itself writes nothing. It waits for the layer to be read, as the fill does. **Shift**
  adds the new area to the selection, **Alt** takes it away, **Shift** and **Alt** together
  keep only what is in both; with none of them the **Mode** option applies (Replace to
  begin with). A selection whose box would span more than 65,536 pixels is refused with a
  message and nothing is selected, whether it is the area clicked or the area put together
  with the one there was; no mask is built for it.
- **Gradient** (Shift+G) is dragged from where the drawing colour should be to where the
  second colour should be. It covers the selection (only the selected pixels, free-form
  ones included) or, with none, the whole canvas, and is one write and one step for Undo.
  The colours are **Steps** (2 to 16) whole colours evenly from one to the other, as flat
  bands: no pixel is a blend. **Dither** sets what happens where two bands meet: None gives
  flat stripes, and Bayer 2 by 2, 4 by 4 or 8 by 8 (N cycles them) mixes the two bands
  there with an ordered pattern lined up with the sprite's own grid, not with the drag.
  What is shown while dragging is exactly what is saved. On an indexed sprite each band is
  the nearest opaque colour of the palette, and bands that come out the same are one, so
  only palette colours are sent. A gradient that would cover more than 20,000 pixels does
  not start, and says to select the part to fill first.
- **Select** drags a box. Drag inside it to move what the active layer holds there
  (written when you let go), Ctrl+C and Ctrl+V to copy and paste it, Delete to erase it,
  Esc to let go. The handles round the box scale and turn what it holds, and the arrow
  keys nudge it; see [Transforming a selection](#transforming-a-selection). While a box
  is selected, the other tools only draw inside it. The selected pixels can also be
  flipped (Shift+H, Shift+V, or the buttons in **Inspect**) and turned a quarter turn
  either way. A box that is not square turns about its centre, so its width and height
  swap; a turn that would carry it off the canvas is refused and nothing is written.
- **Lasso** (Q) selects what you draw round. Drag an outline; letting go closes it with a
  straight line back to where it began. A pixel is selected if the outline passes through
  it, or if its centre is inside the outline by the even-odd rule (a line from the centre
  out to the right crosses the outline an odd number of times). A click selects nothing.
  Moving, flipping, turning a quarter, Delete, copy, paste and the other tools' limit to
  the selection all work on the lasso's pixels only, not on the box round them, and a
  paste keeps the shape. An outline that would cover more than 65,536 pixels is refused
  with a message; so is any change that needs a selection larger than that.
- **Scale**, in the selection buttons in **Inspect**, opens a dialog for a new width and
  height in pixels. The selected pixels are resized by nearest neighbour, nothing is
  blended, from the selection's top left corner. A whole-number enlargement makes exact
  blocks. **Rotate by an angle** turns the selected pixels by any number of degrees
  clockwise (a negative number turns the other way) about the selection's centre, by
  RotSprite: the pixels are enlarged eight times with Scale2x (three doublings), turned at
  that size, and each new pixel takes the colour at the centre of its 8 by 8 block. It
  makes no colour the selection did not already hold, and a turn of 90, 180 or 270 degrees
  is the exact rearrangement the quarter-turn buttons make. Both are
  one write and one step for Undo, as a flip is, and both are refused, with nothing
  written, if the result would not fit on the canvas. If the selection or the stage
  changed while the dialog was open (a turn of Claude's can do that), the dialog changes
  nothing and says so.
- Changes to the selection are applied in order, one at a time. A move, flip, turn, scale
  or copy reads the layer and makes its write as one job when its turn comes, and a
  Delete or paste takes its turn in the same line, so a key that repeats, or a Delete or Ctrl+V pressed while a turn is still on its
  way, acts on what the change before it left, and a later change is never overwritten by
  an earlier one still in flight. A drag started during a turn is not refused; it is
  applied after the turn. The selection follows its pixels only once the server has
  accepted the write: a change the server refuses, or one refused for its size (over 20,000
  pixels in one write), leaves the selection, and the picture, where they were, and a paste
  that is refused does not select the area it would have filled.
- **Tilemap layers** hold a grid of tile numbers, not pixels, and the stage treats them
  that way. When the layer chosen in **Inspect** is a tilemap, a tile grid is drawn over
  the stage, and the fill, line, shape, shade and selection tools are switched off, each
  saying why in its tooltip. **Tiles** in **Inspect** shows the layer's tileset as a
  strip with each tile's number under it; tile 0, the empty tile, is drawn as a crossed
  box. Click a tile, or press the left and right arrow keys on the strip, to choose it.
  The pencil then stamps the chosen tile into the cell under the pointer, by click or by
  dragging across several cells. A whole drag is one request to the server and one step for
  Undo, however many cells it crossed. The eraser places the empty tile with no flips, and
  so does the right mouse button with the pencil or the eraser, as it draws with the second
  colour on pixels. The picker picks with either button; every other tool does nothing on a
  tilemap layer and says why. **Alt**-click, or the picker, takes the tile and flips of the
  cell under the pointer as the brush (the page asks the server for that one cell, not the
  whole map). **Flip X** and **Flip Y** mirror the brush and
  **Turn clockwise** turns it a quarter; four turns come back to where they began. Turn is
  off for a tile that is not square, and a brush whose axes were swapped on a square-tiled
  layer loses the swap when you move to a layer whose tiles are not square. The cells a stamp could not place (outside the grid)
  are counted in a message. **Make a tile**, among the selection buttons, turns a selected
  box on a pixel layer into a new tile on the tilemap layer whose tiles are exactly that
  size. Two limits: the grid is assumed to start at the canvas's top left corner, which is
  where `create_tilemap_layer` puts it, and editing the pixels of a tile in place, or
  resizing the grid, still needs Aseprite.
- **Transform the sprite**, in **Inspect**, changes the whole sprite, every frame and
  every layer: flip, rotate by quarter turns, scale up by a whole number with no
  blurring, change the canvas size while keeping the art at any of nine anchors, crop
  to the selected box (for a lasso, the box round it), or trim the empty border. Each is one step for Undo. The canvas
  stops at 16384 pixels a side.
- The **pixel-perfect pencil** (P) takes out the doubled pixel a freehand line leaves at each
  corner. It applies to a one-pixel brush with symmetry and dither off; with any of those on,
  the stroke is drawn as it was moved.
- Frames can be added, duplicated, moved earlier or later, retimed and deleted under the
  stage, and a range of them can be named as an animation tag; see
  [Frames and tags](#frames-and-tags).
- **Undo** (or Ctrl+Z) takes back the last change, whether it was a stroke of yours or a
  whole turn of Claude's, and **Redo** (Ctrl+Shift+Z or Ctrl+Y) puts it back. As in any
  editor, making a new change ends what can be redone. Both outlast the studio: closing it
  and opening it again keeps the history (see [Stop, undo, new chat](#stop-undo-new-chat)).
- Claude is told what you changed by hand at the start of its next turn, so it does not
  draw over a picture that has moved.
- While Claude is drawing, the stage is read-only. Stop the turn to take over.

| Key | Does |
| --- | --- |
| B, E, G, L, R, C | Pencil, eraser, fill, line, rectangle, ellipse |
| D, S, Q, W, I, H | Shade (Shift for lighter), select, lasso, magic wand, picker, hand |
| Shift+G | Gradient |
| Shift while dragging | Line: 0, 45, 90 degrees and 2:1 slopes. Rectangle, ellipse: square, circle. Wand: add |
| Alt while dragging | Line, rectangle, ellipse: from the centre. Wand: subtract (Shift+Alt intersects). Any other tool: pick a colour |
| Ctrl while dragging | A filled rectangle or ellipse. Anywhere else it turns snapping the other way for the drag (see [Snapping](#snapping)) |
| Right button | Draw with the second colour; the picker picks into it |
| X | Swap the drawing colour and the second colour |
| `[` and `]`, U | Smaller or larger brush (1 to 16), square or round brush |
| M | Symmetry: off, left and right, top and bottom, both |
| Shift+M | Put the symmetry axes in the middle |
| F, T, P | Filled shapes, dither pattern (off, checker, 25%, 75%), pixel-perfect pencil |
| A, 8, Y | Fill and wand: contiguous, 8-way, all layers |
| `{` and `}` | Less or more tolerance (steps of 8, 0 to 255) |
| N | Gradient dither: none, Bayer 2 by 2, 4 by 4, 8 by 8 |
| K | Picker takes colours from this layer, or from every layer shown |
| Ctrl+C, Ctrl+V | Copy the selection (a floating transform as it is shown), paste it (they copy text as usual when text is selected) |
| Delete or Backspace, Esc | Erase the selection, let go of it. Esc first closes whichever is open of a tool group's flyout, the **More** popover and the View panel, the innermost one for each press, and does nothing else then. With a transform floating, Esc cancels it and Delete cancels it and erases the selection as it was |
| Esc while drawing | Take back the stroke or shape under way, or the guide or axis being dragged, or the whole transform when a handle is being dragged; nothing is saved |
| Shift+H, Shift+V | Flip the selection horizontally, vertically (a floating transform is flipped instead) |
| Arrow keys, Shift+arrow keys | With a selection and the select or lasso tool: nudge the selected pixels by 1, or by 8. They float as a transform until it is applied |
| Enter | With a transform floating: apply it as one change (in one of its fields, apply the value; Enter again applies the transform). Otherwise play or pause the animation |
| Shift+S | Snapping on or off |
| Space | Hold to move the view |
| `+`, `-`, 0 | Zoom in, zoom out, fit |
| 1 to 6 | Zoom to 100, 200, 400, 800, 1600 or 3200%, about the pointer |
| `,` and `.` | Previous frame, next frame |
| Arrow keys, Home, End | In the palette: move between entries (up and down move a row of 16) |
| `#`, `'`, O, V | Pixel grid, custom grid, onion skin, check views |
| `` ` `` | Open or close the View panel |
| Shift+T, Shift+R | Tiled preview (both ways, across, down, off), rulers and guides |
| Shift+O, Shift+P | Onion skin within the chosen tag only, the small preview |
| Shift+I, Shift+K, Shift+J | Reference image: show, lock, over or under the sprite |
| Ctrl+Z | Undo the last change. With a transform floating it only cancels the transform; the next press undoes |
| Ctrl+Shift+Z or Ctrl+Y | Redo what was undone (with a transform floating, only cancels it, as Ctrl+Z does) |
| `?` | Show the shortcuts |

**Check views** shows the frame in colour, in value and as a silhouette side by side:
the same sheet Claude is told to check its own work with.

The layer, palette and tag lists in **Inspect** are made of buttons, so Tab reaches each
of them and Space or Enter presses it, with no mouse. The palette is a single Tab stop:
Tab enters it at the chosen entry (or the first), and the arrow keys, Home and End move
within it. Choosing an entry with Space or Enter makes it the drawing colour. The frame,
tag and palette buttons have no shortcuts of their own beyond the ones in the table.

The editor covers drawing, shading and arranging a small sprite, and placing tiles on a
tilemap. It cannot edit the pixels of a tile in place and cannot resize a tilemap's grid;
Aseprite is still the editor for those, and it opens the same files.

### Transforming a selection

With **Select** or **Lasso** chosen and something selected on a layer of pixels, handles
appear round the selection's box: a square at each corner and at the middle of each side,
and a round one on a short stalk beyond the top right corner. They are not there for the
wand, on a tilemap layer, or while Space is held to move the view.

Dragging a handle lifts the selected pixels. They are read from the layer once, and from
then on they float over the stage as a picture; the place they came from shows as the
empty checker. Nothing is written, and nothing is read again, until the transform is
applied, and the picture of the layer on the stage is never touched, so cancelling leaves
everything exactly as it was. Every preview is worked out from the pixels as they were
lifted, never from the last preview, so scaling down and back up loses nothing.

**The layers around it.** A moment after the lift the studio asks the server for the frame
split around the layer, and, when it comes, draws the frame itself: the layers below show
through the place the pixels left, the layer is drawn with the moved pixels put into it at
the layer's opacity, and each visible layer above draws over the float. The moved pixels are
shown in their layer exactly as applying the transform will write them. Each moved pixel with
any alpha, a partly transparent one included, replaces what the layer had at that spot, and
a fully transparent one leaves the layer as it is. The page blends with the same integer
arithmetic as Aseprite's own normal blend, so the floating picture, and the result held on
the stage after the write, equal what the stage shows once the frame is read again. The one
exception is the sketch drawn while a handle is being dragged: a partly transparent pixel
of it can be one level off until the handle is let go.

The pictures appear when they are ready and never hold up the move: until they arrive the
place the pixels left shows as the checker, and if they never arrive it stays so. Any
write to the frame makes them stale, and they are not used after one. Once the transform is
applied, its result is shown from the same pictures until the frame is read again.

The studio checks every split against what the stage shows: the pictures put back together
must equal the stage's own render of the frame, pixel for pixel, and anything that does not
match exactly keeps the checker. That also covers cases the studio does not name, so the
list below is what is refused before any picture is made, plus one case the check catches:

- the lifted layer is hidden, or is inside a hidden group (it is kept visible so you can
  see what you are moving);
- it is a tilemap layer or a reference layer;
- it, or a visible layer above it, has a blend mode other than normal;
- a cel on the frame uses a z-index;
- more than 8 visible layers above it have anything on the frame;
- the sprite is over 65,536 pixels (256 by 256), or its size cannot be read from the file's
  header without opening it in Aseprite, or the pictures together would be over 4 MiB;
- an indexed sprite with a visible layer or cel below full opacity: Aseprite's indexed
  render does not apply that opacity, so the pictures do not equal the stage (the check
  catches it).

Layers inside groups, a Background (lifted or below), a reference or tilemap layer
elsewhere in the stack, the opacity of a cel on a layer above, and a grayscale sprite with
translucent pixels are not reasons for the checker: they were measured to split exactly.
A group's own opacity or blend mode is not measured (the tools here cannot set either on
a group); if one changed the stage, the check would see the difference and keep the checker.

| Drag | Does |
| --- | --- |
| A corner | Scales both ways; the opposite corner stays where it is |
| The middle of a side | Scales one way; the opposite side stays where it is |
| Either, with Shift | Keeps the proportions (a side handle then scales the other way about the middle too) |
| Either, with Alt | Scales about the centre of the box |
| Either, past the opposite side | Mirrors the pixels |
| The round handle | Turns about the centre, to a tenth of a degree; with Shift, to the nearest 15 degrees |
| Inside a floating box | Moves it |

A box that has been turned scales along its own sides. Scaling is by nearest neighbour,
nothing blended. While a scale or the round handle is being dragged
nothing is worked out: the preview is the lifted pixels, drawn scaled or turned by the
canvas itself (nearest neighbour), so it keeps up at any size. When you let go the exact
result is worked out once, by RotSprite for a turn, as **Rotate by an angle** does, and
that is what is written. The arrow keys nudge the pixels by one,
or by eight with Shift, and start a transform too. A plain drag inside a selection that is
not floating is not a transform: it moves the selection and writes at once, as it always
did.

In the options bar, with a selecting tool, **X** and **Y** are the box's top left corner,
**W** and **H** the size the pixels are scaled to and **Deg** the clockwise turn about the
centre. With nothing floating they show the selection's box. Typing in one starts a
transform or changes the one under way (whole pixels, except Deg, which takes a tenth of a
degree); **Apply** and **Cancel** are beside them, with a note that says why a transform
cannot be applied. On a tilemap layer the fields are off and say why. The flip and rotate
buttons in **Inspect** and Shift+H and Shift+V change a floating transform instead of
writing at once.

**What applies it.** Applying writes the transform as one change, one step for Undo, from
a fresh read of the selection that must still be what was lifted (if a selected pixel has
changed since, nothing is written and a message says so; a pixel inside a lasso's box but
outside the lasso does not count). Four things apply it: Enter, **Apply**, choosing
another tool, and a press on the canvas outside the box. That press does two things at
once: it applies the transform and starts a new selection at that point, so a plain click
leaves nothing selected. The one exception is a press outside before the selection's
pixels have been read: the transform is cancelled, with a message, because the selection
changed first. Ctrl+V applies it too, and the paste lands after it. A transform that ends
where it began writes nothing.

**What cancels it.** Nothing is written when any of these happens: Esc (also in the
middle of dragging a handle), **Cancel**, Ctrl+Z, Redo, another file, frame or layer, the
sprite being read again, Claude's turn starting, and the selection being replaced. The
last two, a tool change that could not apply it, and Ctrl+Z or Redo ("Transform cancelled")
say so in a message; the others are your own doing. Delete cancels it and then
erases the selection where it was before the transform.

- **Ctrl+Z and Redo** with a transform floating cancel only the transform ("Transform
  cancelled"). The next press of Ctrl+Z does what it always does and undoes the last
  change; the same goes for Redo.
- **Play** is refused with a message while a transform is floating: apply or cancel it
  first.
- **Enter in a field** applies the value typed and leaves the transform floating, to be
  looked at; pressing Enter again with nothing new typed applies the transform.
- **Copy** with a transform floating copies what the stage shows, where it shows it:
  scaled, turned, flipped and moved, and cut to the canvas as applying cuts it, so a paste
  puts back exactly the pixels that were shown. A transform wholly off the canvas copies
  nothing and says so.
- **A flip** of a scaled transform is the mirror image of what is shown.

**When it cannot be applied, it stays.** A transform that cannot be applied is not lost:
Enter (or **Apply**, or a click outside) says why in a message and the transform stays
floating, so it can be changed. These are refused that way: wholly off the canvas (the
note reads "Off the canvas: move it back in to apply") and more pixels than one write
carries. A size over what a selection can hold is different: it is refused as you ask for
it, with "Too large: a selection holds up to 65,536 pixels" in the note, and the
transform keeps the last size that fitted, so Enter applies that. (Applied while the
pixels are still being read, it applies as soon as they are in; if something drops it
first, a message says that it was not applied and why, so it ends in one write or one
message.) Choosing another tool while it cannot be applied cancels it, and says so. A
transform that is partly off the canvas is allowed: the note reads "Part is off the
canvas and will be cut", and applying it writes what is on the canvas, with the selection
cut to match.

**While it is being written.** After Enter the transform stays drawn where it lands, without
handles, until the server has answered. During that time a nudge, Enter, a field, a
handle or a press inside the box is refused with "The last transform is still being
written. Try again once it lands." and nothing is lost or written twice. A press outside
starts a new selection, and the write still completes. If Claude's turn starts or a
selected pixel changes before the write goes out, nothing is written and a message
says why.

**Limits.** A selection's box holds at most 65,536 pixels, scaled or turned included. A
handle dragged past that stops at the last size that fitted and the note says so, and a
size typed past it is refused and the transform stays as it was. A selection over that size is refused before anything is
read. One write carries at most 20,000 pixels: the count is made when the handle is let
go (not while it moves), and a transform that would change more shows its box in red,
with the count, and applying it is refused with nothing written.

### Snapping

**Snap** in the bar above the stage, or Shift+S, turns snapping on or off; it starts on.
Things being dragged snap to the nearest target within 6 screen pixels, however far the
view is zoomed, and a line across the stage shows the target while it holds.

- The targets are the canvas's edges and its middle (across and down), the guides, the
  lines of the custom grid while it is on, the symmetry axes while symmetry is on, and the
  selection's own edges (where it was when the drag began).
- A floating selection being moved snaps its left, right and middle (and its top, bottom
  and middle), whichever is nearest, on each axis separately (the plain drag of a
  selection that is not floating does not snap). A scale handle snaps the
  side it drags, on a box that has not been turned. The end of a line, rectangle or
  ellipse snaps to the pixel that touches the target on the pointer's side. Guides and
  symmetry axes dragged from the rulers snap too; the reference image does not.
- **Ctrl** held while dragging turns snapping the other way for that drag: off when it
  is on, on when it is off. The exception is the rectangle and the ellipse, where Ctrl
  already means filled: there only **Snap** decides.

### Zoom and the stage

The zoom runs from 12.5% (1/8x) to 6400% (64x), in fixed levels: 12.5, 25, 50, 100, 200,
300, 400, 600, 800, 1200, 1600, 2400, 3200, 4800 and 6400%, so a sheet too large to see
whole can be shrunk to fit. The `+` and `-` keys and buttons step through them, passing
over levels that would look the same on this screen (at 400% display scaling 25% and 50%
both draw a sprite pixel one screen pixel wide). **Fit**
(0) takes the largest that shows the whole sprite, and the keys 1 to 6 jump to 100, 200,
400, 800, 1600 and 3200%. Every zoom keeps the pixel under the pointer where it is.

The wheel adds up before it zooms. A mouse notch is one level; a trackpad swipe, which
arrives as many small turns, adds up to about one level for every 100 pixels it travels
and no more than one level for each event, so a swipe of 200 pixels is two levels and
does not run to the end of the range. Turning back the other way, or stopping for a
moment, starts the count again. A pinch (a wheel with Ctrl held) counts five times over.
The sprite is placed on whole screen pixels at every display scaling (125% and 150%
included), so its pixels stay sharp, and the hand tool and Space cannot drag it out of
sight: at least 32 pixels of it stay on the stage.

In the status bar, **Saving** shows while writes are on their way to the file, and **Not
saved** shows when the server refused one, until the frame is next read from the file,
which shows what it holds. A write the server takes and never answers is not waited on for
ever: after a little more than twice the time Aseprite is allowed for one run (210 seconds
with the default 90, the limit the studio reports) it counts as failed, one message says
"The studio did not answer in time, so it may or may not have been kept." (it says nothing
more), and the writes behind it go ahead. When nothing else is waiting and the write was to
the frame on the stage, the frame is read from the file again rather than trusted either
way. An answer that arrives after that is ignored. A stroke that was worked out on
top of a write still waiting, which is then refused, is not sent, since its colours rest
on pixels the file never had: a message says it was worked out from a change that was not
saved and to draw it again. The message names what was asked: "That stroke", "That
transform", "That change to the selection", "That erase" or "That paste was not saved",
with the reason.

The studio notices when the open file is changed outside it, in Aseprite or by an MCP
client. Each pixel write (a stroke, a tile stamp or a new tile) and each layer, frame, tag,
palette, colour and transform change made in the studio carries the stamp the studio last
read for the file, its modification time and size, and the server compares it with the file
before it writes. Exports and new sprites are not stamped. If they differ, nothing is
written or applied, the message says the file was changed outside the studio, and the
sprite is read again with the notice "This file was changed outside the studio, so it has
been read again." (which cancels a transform under way). A layer change is stamped because
it names its layer by address, and would otherwise land on whatever layer now sits there. A stroke drawn from the old pixels is therefore not
put on the new file. The same check runs when you return to the window, if nothing is under
way: a stroke, a waiting write or a turn of Claude's. The limits:

- The stamp is a modification time and a size. An outside save that leaves the size the
  same and lands within one tick of the file system's clock after the stamp was taken is
  not noticed: a tick is 2 seconds on FAT, 10 ms on exFAT and a second on some network
  shares (on NTFS and APFS it is far shorter than an Aseprite launch).
- A save that lands in the instant between the server's check and its write cannot be
  caught. Writes made through the studio are checked and written as one step, so it is
  another program's save in that gap that gets through.
- After a write that failed or was given up on (see above), after a turn of Claude's and
  after an undo or redo, the studio holds no stamp for the file, and a write with no stamp
  is not compared. A refusal carries the file's current stamp, but the studio still forgets
  the one it held. When you return to the window with no stamp held, it does not trust
  the picture it has: it reads the sprite again, quietly.

While the sprite is being read again after an outside change, a stroke, a tile stamp, a
new tile or any other stamped change is not sent: the page refuses it with "The file
changed outside the studio and is being read again. Draw it again once it shows." and
nothing is written, since the page could not otherwise tell the server what it drew on.

When a frame cannot be read, for instance because Aseprite did
not answer, the stage keeps the last picture it had and shows a note with **Retry**; it
is never left blank. A picture is drawn on only while it is the frame being drawn on, as
the file holds it. One of another frame or size, or one older than the file (after Undo,
a layer action, a transform or a turn of Claude's), is shown but not drawn on, since a
stroke would land somewhere other than where it was seen: drawing on one older than the
file reads the frame again first and says so; that press draws nothing, so draw again
once the frame is back.

### Looking around the sprite

The **View** button (or the backtick key) opens a panel of aids to seeing. None of them is ever
written into the sprite: changing one sends nothing to the studio's server to write and
reads no layer. They keep nothing in the file or in the browser either: what belongs to a
sprite (its symmetry axes, its guides, its custom grid and the zoom from which the pixel grid
shows) is kept for each sprite for as long as the page stays open, and the rest (the tiled
preview, the rulers, the onion skin, the small preview, the reference image and its
settings) is the page's own. Reload the page and all of it is back to its start.
Esc on a control in the panel closes the panel and nothing else; a key the studio answers is
not also given to the browser (Firefox would open its quick find on `'`).

- **Grids.** The **pixel grid** (`#`) draws a line between pixels from a zoom you choose
  (600% to begin with). The **custom grid** (`'`) draws lines every so many pixels, a width
  and a height of 1 to 1024, from an offset, in a colour and an opacity of your choosing.
- **Rulers and guides** (Shift+R). Drag from the top ruler to make a horizontal guide, or from
  the left ruler for a vertical one; it lands on the nearest pixel edge. Take hold of its
  mark on the ruler to move it, and drag it back onto the ruler to remove it. Esc while
  dragging puts it back where it was. Guides can also be added by number, and all removed at
  once, in the panel. The symmetry axes are dragged on the same rulers, as above.
- **Tiled preview** (Shift+T goes round both ways, across, down, off). The sprite is
  drawn repeated around itself, so a pattern's seams show. The copies are for looking at:
  pixels outside the sprite are never drawn, and over a copy the status bar names the
  sprite pixel it shows and says it is a copy.
- **Onion skin** (O) shows the frames around this one faintly: 0 to 3 before and 0 to 3
  after (one before to begin with), at an opacity of 5 to 100%, optionally tinted red before
  and blue after, and (Shift+O) only the frames of the chosen tag. Each change reads the
  frames round the current one again as the file has them.
- **Small preview** (Shift+P) shows the frame at actual size (or 2x) beside the stage, with
  its own Play button that plays the animation there without moving the stage; Pause
  puts it back on the frame the stage shows.
- **Reference image.** **Load a picture** takes a PNG, JPEG, GIF, WebP or BMP file of at most
  8 MB and at most 4096 pixels a side. The file (8 MB at most) is read in the page, and only
  its header is examined to find the size, before the browser decodes anything: the fixed
  header bytes of a PNG, GIF, BMP or WebP, and a JPEG up to its first frame header. A small
  file that claims to be enormous, or one whose size cannot be read, is refused with a
  message and never decoded; a picture that
  turns out larger than its header said is let go after decoding. The browser reads it from your disk into the page: it is never sent to the
  studio, to Claude or anywhere else, and never written into the sprite, so it is in no
  export either. It is fitted to the sprite at the top left corner to begin with and drawn
  at 50% opacity under the sprite (or over it, Shift+J). Show or hide it (Shift+I); lock it
  (Shift+K, locked to begin with) or, unlocked, move it with the hand tool; set its x and y
  (whole pixels, -16384 to 16384), its scale (0.05 to 64) and its opacity (5 to 100%) in the
  panel; **Remove the reference** lets it go. One picture at a time.

### The palette

**Inspect** shows the sprite's palette as a grid of its entries, up to 256. Click an
entry, or move to it with the arrow keys and press Space, to choose it; that also makes
it the drawing colour (an entry that is see-through can be chosen to change it, but is
not a colour to draw with). The buttons under the grid then act on it:

- **Add drawing colour** puts the current drawing colour on the end of the palette and
  chooses it.
- **Change colour** asks for a new colour for the chosen entry.
- **Remove** takes the chosen entry out, after asking. The studio only does it if that
  entry still holds the colour the page showed: if Claude changed the palette in the
  meantime, nothing is removed and the window says to look again. A palette keeps at
  least one colour.
- **Sort** puts the palette in order by lightness, hue, saturation or brightness.
- **Rebuild from the art** replaces the palette with at most the number of colours you
  give (2 to 256), chosen from the colours the art uses. The pixels are not changed.

What a change does to the drawing depends on the sprite's colour mode, and the panel says
which applies:

- On an **RGB sprite**, a pixel holds its colour itself, so changing a palette entry
  changes the palette only: pixels already drawn in the old colour keep it. **Replace a
  colour** is the control that changes pixels.
- On an **indexed sprite**, a pixel holds a position in the palette, so changing an
  entry recolours everything drawn with it, on every frame and layer. Sorting keeps the
  art looking the same. **Remove** and **Rebuild from the art** are not offered there,
  because removing an entry would shift every entry after it and a new palette would
  change what the pixels show.

Every palette change is an undo step, like any other change you make by hand.

### Frames and tags

Under the stage, **Move earlier** and **Move later** shift the frame on the stage one
place, next to Add frame, Duplicate, Timing and Delete. The frame stays on the stage at
its new number. They are not offered at the first and last positions. A tag keeps its
frame numbers, not its drawings, so when a move changes what a tag covers, the studio
names the tags it affects.

An **animation tag** names a range of frames and says which way it plays. **Inspect** lists
the sprite's tags with their range and direction. **Add tag** asks for a name (one line,
up to 100 characters), a first and last frame, and a direction: forward, reverse,
ping-pong, or ping-pong starting from the end. Choose a tag in the list to **Rename** or
**Delete** it; deleting a tag leaves its frames as they are.

The picker beside **Play** chooses what plays: all the frames, or one tag's frames, which
is also what choosing a tag in the list does. A tag plays in its own direction, and a
ping-pong turns at each end without showing the end frame twice. Play loops until you
pause it, and it ignores the tag's repeat count.

### When Send is unavailable

**Send** is disabled, with a line above the message box saying why, until the studio has
what it needs. There are two reasons, and both are given if both apply: Aseprite was not
found (set `ASEPRITE_PATH` to the Aseprite program and start the studio again), and there
is no API key (add one in the key box, or, where this computer has no keychain the studio
can use, set `ANTHROPIC_API_KEY` and start it again). The message box stays open, so
what you type before the key is saved is still there afterwards.

### When a request fails

The page says what went wrong in a sentence of its own. Nothing the API wrote is shown
(its text is free and could quote anything that was sent), and the studio's log keeps only
the error's status, type and code.

| What happened | What the window says |
| --- | --- |
| The key was not accepted (401) | Replace the key: Forget key, then add the right one. |
| The key may not do that (403) | Check the key's workspace and role in the Claude Console. |
| The account has no credit left (402, or the reported "credit balance" 400) | Add credit in the Console under Plans and Billing, then send again. |
| The key reached the spending limit set in the Console | Raise the limit there, or wait for its next period. |
| The account reached its API tier's monthly cap | Raise the tier or the cap, or wait for the next month; sending again will not help. |
| Rate limited (429) | Wait a minute and send again. |
| Any other refused request (400) | "Claude refused the request as invalid", with the status, type and code. |
| Anthropic could not be reached | Check the network connection and try again. |

### Getting better drawings from Claude

- **Attach a reference.** Use **Attach image**, or paste or drop a picture on the message
  box. Claude sees it with your next message, and a clean copy is saved in the
  workspace under `references/`, so it can also be imported or traced. The picture is
  decoded and written out again as a PNG before it is saved or sent, so nothing but the
  picture goes anywhere.
- **Claude knows what you are looking at.** Each message carries the file, frame and
  layer on the stage, and the selected box if there is one, so "fix this arm" works:
  select the arm and ask.
- **Review passes.** After a turn that drew on a sprite, the studio shows Claude the
  frames it last drew (up to three, newest first), each in colour, in value, as a
  silhouette and at the size a player sees it, with its measurements, and, for a frame up
  to 64 by 64, its pixel map as text. It quotes your request and asks Claude to look
  again as a critic: name up to three faults, most serious first, each with where it is,
  and then fix those; if the drawing holds up, say so and stop. The picker under the
  message box sets how many times: once by default, up to three, or not at all. A
  further pass only happens if the last one drew again. There is no review after a turn
  that only exported, retimed or renamed, or when Claude ended by asking you a question.
  A pass is at most 6 model steps (a look, a fix or two and a look back; a pass that would
  redraw is a turn of its own), and it is its own step for Undo, so Undo takes back the
  review and keeps the turn. Each pass is a further round, which can be several requests,
  so it costs more and usually draws better. What the last pass cost is shown beside the
  picker ("last pass ~$0.12", an estimate), so the price of turning it up is in view where
  it is chosen. If what is left under the spending limit is less than the last pass cost,
  the next pass is skipped and a notice says so.
- **Where Claude is guided.** The studio tells Claude to leave no helper files in the
  workspace (it cannot delete one), and to look at an animation with `render_preview` and
  its `frames` list (up to 16 frames side by side, nothing written) and to measure the
  loop with `validate_loop`, not by exporting a sheet and importing it back.
- **House style.** **Style** opens notes that Claude is given at the start of every
  conversation in the workspace: palette, outline, light, mood. Four presets are there
  to start from. The notes are kept in `studio-style.txt` beside your sprites, so they
  travel with the project.

### Stop, undo, new chat

**Stop** ends a turn at the next safe point: a tool that has started is allowed to
finish, and anything Claude asked for after it is not run.

While a turn runs, a line beside Stop says how long it has run and what is arriving:
**Working 1:05, thinking** (with how many characters so far), **writing a reply**,
**writing a call to** a named tool (with the size of the call so far, which is how a large
pixel map shows it is on its way), **running** a tool, or **waiting for Claude**. The time
is counted by the page each second and the line goes when the turn ends, however it ends.
It is a sign of life, not a measurement: it is not kept in the conversation, and opening a
conversation again does not show it.

**Undo** puts back every file the last change touched and takes away the files it
created, and **Redo** reverses that. Nothing is deleted: a file that is taken away is
kept, and Redo brings it back. Undo does not cover files written under a name the request
did not spell out, which is how the multi-file exports name their frames. Those are
always new files.

The history is kept in the workspace, in `.studio/undo`, so it survives closing the
studio: open it again and Undo still takes back what you did last time. It is an index
and one copy of each earlier state of a file, named by a hash of its contents, so a file
that did not change between steps is kept once. It holds at most 200 steps and as much
disk as `ASEPRITE_STUDIO_UNDO_MB` allows (256 megabytes unless you set it); past either,
the oldest steps are dropped first. New chat and `--fresh` do not clear it, because the
files are the same whichever conversation changed them. There is one history for the
workspace, and the Undo and Redo buttons say when the step they would act on belongs to a
different conversation than the open one.

If a file was changed outside the studio since a step (in Aseprite, say), Undo asks
before putting the older picture back. If you say yes, what is there now is kept and Redo
brings it back; if you say no, nothing changes. A step the studio never finished, because
it stopped part way through a turn, is treated the same way. An undo or redo that stopped
part way (the studio closed, or a file could not be written) finishes on the next press
without asking, unless a file now holds neither picture, in which case Undo asks as for
any outside change. Files outside the workspace,
which `ASEPRITE_MCP_ALLOW_ABSOLUTE` allows Claude to write, can be undone for the run
only and are not remembered after the studio closes.

If the undo folder cannot be trusted (an index that does not make sense, a copy that does
not match its name, a link where a folder should be), or the workspace cannot be locked,
the studio does not use it. It falls back to undo that lasts for the run, with its copies
in a folder in your temporary folder (see below), says so in the window, and changes and
deletes nothing in `.studio/undo`.

**New chat** starts a new conversation and keeps the others. Files stay as they are.
**Chats**, beside **New chat** above the conversation, lists the conversations in this workspace,
newest first, with when each was last used, its estimated cost and its size. From there
you can open one, rename it or delete it (after a confirmation), and a new chat is added
to the list. The studio keeps at most 50, and refuses to start another until you delete
one. Switching is refused while a turn is running. A conversation made by a studio before
there were several is imported once, and its file is renamed
`conversation.json.migrated`, or `.migrated.1` up to `.migrated.99` when that name is
taken. If it cannot be renamed it stays where it is and is not imported again, and the
window says so at each start until you delete it.

Each conversation keeps its own record of which files it has seen. At the start of a turn
Claude is told which of them changed since that conversation last worked on them (in
another conversation, in Aseprite, or by an undo), naming up to 20, so it looks at them
again before building on what it remembers.

### Closing and coming back

Each conversation is saved in the workspace, in its own file in `.studio/conversations`,
after every round of a turn. Open the studio again and the last one you used is where you
left it, and a crash costs at most the round that was in flight.
Claude picks up its side of the conversation only when it was made with the same model and
the same tools, the same names and the same argument schemas. After you update the
studio in a way that changes those, or change the model (between runs or in the middle of
one), the conversation is still shown, but Claude starts fresh, and the window says so.
A change only in the wording, of the studio's instructions or of the tool descriptions,
does not cost you the conversation: Claude keeps what was said, drawn and called, but not
its earlier thinking, which is tied to the exact wording it was written under, and the
first request after it writes the prompt cache again, once. The model and the effort are
saved with the conversation and come back with it.

Long conversations are summarised as they go (see [What it costs](#what-it-costs)), which
keeps what Claude carries small. It does not shrink what the window shows and saves: the
whole transcript, pictures included, is still written to the file, and the file has a size
limit. Reaching it is now much less likely, but a very long conversation can still become
too large to keep saving. The window says when that happens, and **New chat** starts a
conversation that saves again. Your sprite files are not affected either way.

The files are plain text in your workspace: they hold what was said and drawn, and never
the API key. The undo history is kept too (see above).

The way a saved conversation is matched changed in this version, so every conversation
saved before it comes back as a transcript only, once. It is still shown and your files
are as they were, but Claude starts fresh, and the window says so.

When the undo history cannot be kept in the workspace, undo works from copies in a folder
of the studio's own, named `aseprite_studio_` and some letters, in your temporary folder.
When the studio closes, that folder is removed if nothing was undone or redone in the
session. If something was, the folder is kept, with a `KEPT-README.txt` inside saying why:
it may hold the only copy of a file that an undo took away. Delete the whole folder when
you are sure you need nothing in it. A folder left by a studio that crashed is removed at
the next start, unless it is one of those.

The studio also remembers which sprite and frame were on the stage, in
`.studio/opened.json`, and opens there next time.

## What it costs

You pay Anthropic for the tokens, at the API rates for the model you chose. The studio
adds nothing and there is no other charge. What nine real pieces cost, run by run, with the
tokens and the prices behind them, is in [What a studio piece costs](STUDIO_COSTS.md):
between 25 cents for a potion and about 5.60 dollars for an animated mage.

Four things keep that down:

- **Most tools are loaded on demand.** The definitions of all 166 tools come to roughly
  62 thousand tokens. The studio sends the 31 everyday ones (these include `import_image`,
  `quantize_palette` and `normalize_edge_runs`, which the drawing guidance names) and
  lets Claude search for the rest when a request needs one. Every tool is still
  available.
- **What is sent is cached.** The tool list and the conversation so far are paid in full
  once and read back at the cache rate on the requests after it, for as long as you keep
  working (the cache on the conversation lasts five minutes between requests). The system
  block, which is the same on every request, is written for an hour, so a pause longer than
  five minutes between turns does not pay for it again; that write costs twice the input
  rate where a five-minute one costs 1.25 times, and the meter counts it at twice. One instruction is usually
  several requests, because each round of tool calls is one.
- **Long conversations are summarised.** Every picture Claude renders stays in what it is
  sent, so without this each request would cost more than the last. Once what is sent
  passes a line, the Anthropic API writes a summary of the older part and the studio keeps
  the summary in place of it. The line is 80 thousand tokens for `claude-haiku-5-5`, which
  charges more for the whole of a request over 100 thousand, and 300 thousand for the
  other models, which charge the same per token at any length and for which a summary is
  only an extra request. The conversation shows a notice when
  this happens, and everything said stays on screen. Claude keeps the facts: which files
  it made or changed, what you asked for, what is done and what is left. It no longer
  sees the earlier preview pictures, so it may render the sprite again before it judges
  it, and it may have to search for a tool it had found before. Summarising is itself a
  request and is paid for; after it, requests stay about the same size instead of
  growing.
- **A session has a spending limit.** The meter at the top shows the session's estimated
  cost against a limit, 5 dollars unless you change it. Each request is priced when it
  arrives, at the model that answered it, and a request you stopped part way is counted
  too. The limit is checked before each request, so the request that crosses it is not
  cut short, and after it the studio stops asking Claude for more until you raise it. The
meter counts the cost of summarising, and prices `claude-haiku-5-5` at its higher rates
for a request whose prompt is over 100 thousand tokens, which summarising is set to avoid.

The Chats list also shows an estimate for each conversation, and the studio keeps the
total of conversations you have deleted, so the figures still add up. They are estimates
from the same price table.

The limit is a guard in the app, worked out from a price table in the code, and it
starts again when the studio does. Your Anthropic console is the record, and the monthly
limit on the key is the one that cannot be bypassed.

Tool results are kept in the conversation without what Claude has no use for: the schema
tag and the list of suggested next steps are left out, paths inside the workspace are
written relative to it and the JSON is on one line. This is only in what is sent; the
activity log shows a result as it was.

The default effort is low, which cost the least of the Opus settings on average when
measured; medium and high stay in the picker for a piece that needs more. Sonnet 5.5 at
medium effort cost slightly more than Opus 5.5 at low in those runs, so a cheaper model
is not a saving by itself. The picker shows how each model's price compares with the
default's. The measurements are in
[What a studio piece costs](STUDIO_COSTS.md#effort-and-model-measured-issue-320).

## Your API key

The studio hands your key to the operating system keychain (Windows Credential Manager,
the macOS Keychain, or the Secret Service on Linux) and writes it to no file of its own.
It never shows the key again, no part of the app can read it back to the screen, and
**Forget key** removes it.

A key the studio finds already in place, in `ANTHROPIC_API_KEY` or in the keychain from
an earlier run, is checked once per run in the background, the same way, and the result
is shown beside **Forget key**. Start-up does not wait for it, and without a network the
line says the key could not be checked and the studio carries on.

When you save a key, the studio first asks Anthropic whether it works, with a request
that lists one model and uses no tokens. It tries once and waits ten seconds at most.
What happens next depends on the answer:

- A key Anthropic rejects is **not stored**, and the window says why: it was not accepted
  (copy it again, or make a new one); it is not allowed to use the API (check its
  workspace and role in the console); or it is not tied to a single workspace, so every
  request would have to name one, which the studio does not do. Make a key for one
  workspace and paste that.
- When the check cannot be made, because you are offline or Anthropic did not give a
  clear answer, the key **is stored**, and the window says it could not be checked. If
  your first message then fails, replace the key.
- A key that works but whose account has **no credit left** is **stored**, and the window
  says so ("Key accepted, but its account has no credit"): replacing the key would not
  help, adding credit in the Claude Console does.
- If this machine has no usable keychain, the window says so before anything is sent
  anywhere.

A key from `ANTHROPIC_API_KEY` is not checked; a wrong one shows up as an error on the
first message.

What that protects, exactly:

| From | Protected? |
| --- | --- |
| Web pages, including one open in your browser while the studio runs | Yes |
| Other accounts on the same computer | Yes |
| Claude itself, and anything it reads in your files | Yes: the key is never in the conversation |
| Programs you run under your own account | **No** |
| Someone using your unlocked computer | **No** |

The last two rows are true of every app that stores a secret on your machine. A keychain
keeps one account's secrets from another account; it does not keep one of your programs
from asking for what another one stored. That is why the advice at the top matters more
than anything in this section: a key made for the studio, with a low monthly limit, can
only ever cost you that limit. If you think a key has leaked, revoke it in the console.

The studio also does the following, so the key does not leak by accident:

- a key pasted into the conversation is refused and not sent;
- anything shaped like a key is removed from error messages, the conversation and the
  logs of the Claude SDK before it is shown or printed;
- space and line endings around a key are trimmed, and a key with a space, a line
  ending or a control character inside it is refused when it is read, so it cannot end
  up quoted in a network error;
- Aseprite is started without any `ANTHROPIC_` variable in its environment;
- a key the studio holds, from the key box or `ANTHROPIC_API_KEY`, is only ever sent to
  `api.anthropic.com`, whatever `ANTHROPIC_BASE_URL` says, and that includes the check
  when you save it;
- an Admin key is refused, and so is a "keychain" that is really a plain file.

## What is and is not built

Built and tested:

- the app window, with a browser fallback;
- hand editing on the stage: drawing, shapes, shading, selections, layers, frames, the
  palette and animation tags;
- reference images, review passes and house style notes;
- several conversations saved in the workspace, and the last one picked up on the next
  start;
- key entry, checked with Anthropic when saved and stored in the system keychain;
- the conversation loop, with streaming, stopping, and one turn at a time;
- all 166 tools, called through the same validation an MCP client goes through, so an
  unknown argument or a wrong type is refused by name and never run;
- undo and redo for a turn or a stroke, kept across runs;
- on-demand tool loading, caching, token counting and the spending limit;
- summarising of long conversations, so the cost of a request stops growing.

Not built yet:

- **An installer.** The studio starts from a clone, with a desktop shortcut if you ask
  for one. A folder that runs without Python or uv can be built from a clone
  (`scripts/build_studio.py`, described in [DEVELOPMENT.md](DEVELOPMENT.md)), but none
  is published yet, and one built that way is unsigned, so Windows warns before
  running it.
- **The rest of an editor.** Editing a tile's pixels in place, resizing a tilemap's grid
  (and a grid that does not start at the canvas's top left corner), and a magic-wand
  selection.
- **More than one conversation running at once.** You can keep many and switch between
  them, but one is open at a time and only one turn runs at a time, in one studio, for one
  person. The undo history is one per workspace.

How it was tested matters for a beta. The loop, the server, the key store and undo are
covered by tests that replay scripted model responses, and the whole path, hand editing
included, was run that way against a real Aseprite. The window was opened on Windows 11
and what it rendered was read back. The request the studio sends is checked against the
Claude SDK it is locked to. If the first request is refused over its tool list, the
studio sends the full list and says so. Treat its behaviour against the live API as beta, and
[open an issue](https://github.com/MalloyTheDev/aseprite-mcp/issues) when it surprises
you.

## Security

The studio can write files in the workspace and spend your API key. The window shows a
page served from your own machine, so the same rules protect it whether it is in the
window or a browser:

- it listens on `127.0.0.1` only, on a port picked at random for each launch and held
  exclusively, and there is no option to change that;
- it refuses a request whose `Host` header is not exactly that address and port, which is
  what stops a web page elsewhere from reaching it by pointing a hostname at your machine;
- the link that opens it works once. The page trades it for a session token it keeps in
  memory and in that tab's own session storage, so a link left in browser history or a
  terminal opens nothing;
- every request to the API needs that session token, and a `POST` is accepted only as
  JSON, which a form on another site cannot send;
- the page loads nothing from the network, builds its content as text and never as
  markup, and is served with a Content-Security-Policy that allows only its own script;
- the window keeps no cookies or storage after it is closed.

With `--browser` the same page runs in your everyday browser, where extensions can see
it and the browser may offer to save the key as a password. Decline that. The app window
has neither problem.

What the studio keeps in the workspace, under `.studio`:

- `.studio/conversations` holds each conversation as a plain-text file: your messages,
  Claude's replies, every tool call with its arguments and result, and the pictures it
  rendered. It never holds the API key (a key pasted into a message is refused before
  anything is saved).
- `.studio/undo` holds an index and a copy of each earlier state of the files the studio
  changed. Anything you could see in a sprite, an export or another file Claude wrote is
  in there as it was, including a file you later deleted or replaced. The workspace
  therefore keeps copies of earlier pictures and of whole transcripts: if you share or
  publish the workspace folder, share it without `.studio` unless you mean to include
  them. Delete `.studio/undo` (with the studio closed) to forget the history.

The studio's own folder is closed to every tool. Once the studio is running, the model's
tool calls and every route the page uses (edits, previews, pixels, splits, exports) refuse any
path inside `.studio`, whatever its spelling (other capitals, trailing dots or spaces) and
whether it is named directly or through a link elsewhere in the workspace that leads into
it. The file list and the check for a file in the way skip it as well. That keeps Claude, and anything it reads, from reading or rewriting your conversations
and undo history. The refusal says the folder is kept by the studio and to use a path
elsewhere. The MCP server on its own has no such folder and is not affected.

JSON that the studio reads but did not write in this run (a request from the page, the
undo index, the conversation files and their index, `.studio/opened.json`) may nest at
most 64 levels deep. That is decided by counting, before it is parsed, so it is the same on
every platform and Python version. A request that nests deeper is answered with a fixed
sentence naming the limit; a conversation file or `opened.json` that does is ignored, and
an undo index that does is refused as not one to trust, like any other it cannot read.
Real files nest about eight levels.

These files are read as untrusted input, because a workspace can come from someone else:
an index that is too large, names a path outside the workspace, or points at a copy that
does not match its name is not used, and a link where a folder or file should be is not
followed. A copy is checked against its hash before it is restored.

What the studio logs. Each turn writes one line to the studio's log (the terminal, or
`studio.log` when started from an icon) with the names of the tools it called and how
many times, and the words Claude searched the tool list for, each cut to 80 characters
and at most 20 a turn. It never writes arguments, results, your messages or its replies.
The search words are chosen by Claude, so they can echo your request ("a rusty sword
icon"); the log is a file on your machine, kept to about a megabyte, but treat it as
something that can show what you worked on if you send it to anyone.

The tools keep their own sandbox: paths are resolved inside the workspace, and creating a
file never replaces an existing one unless the call says `overwrite`. See
[Security](../README.md#security) for those rules.

Report a security problem the way [SECURITY.md](../SECURITY.md) describes.
