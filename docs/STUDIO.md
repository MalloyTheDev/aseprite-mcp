# Aseprite Studio (beta)

Aseprite Studio is this project as a desktop app: a window where you draw with Claude
and by hand on the same sprite. It is the same 165 tools as the MCP server with their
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
| `--effort LEVEL` | `low`, `medium`, `high`, `xhigh` or `max`. Also `ASEPRITE_STUDIO_EFFORT`, and the picker. | `medium` |
| `--max-spend DOLLARS` | The session's spending limit. Also `ASEPRITE_STUDIO_MAX_SPEND`, and the cost meter. | `5` |
| `--fresh` | Start a new conversation instead of picking up the saved one. | off |
| `--shortcut` | Put an Aseprite Studio shortcut on the desktop (Windows) and exit. | off |
| `--browser` | Open in your default browser, not the app window. | off |
| `--no-open` | Open nothing; print the link and serve until Ctrl+C. | off |

`ASEPRITE_STUDIO_TOOLS=all` sends every tool definition with every request instead of
loading most of them on demand; see [What it costs](#what-it-costs).

The studio reads the same variables as the server
([Configuration](../README.md#configuration)), so `ASEPRITE_MCP_WORKSPACE` chooses the
folder it works in and `ASEPRITE_PATH` chooses the Aseprite it drives.

The window needs a system web view (WebView2 on Windows, which Windows 11 includes).
Where the window library is not installed, the studio opens in the browser and says so.

## The window

- **Tools**, down the left edge: pencil, eraser, fill, line, rectangle, ellipse, shade,
  select, colour picker and hand; then the drawing colour, the brush size, and switches
  for mirroring, filled shapes, dithering and the pixel-perfect pencil.
- **Workspace**: the sprite and image files in the workspace folder, with thumbnails and
  a search box. **New** makes a blank sprite.
- **Stage**, in the middle: the sprite, drawn pixel for pixel. Scroll to zoom, hold Space
  to move it. Under it are the colours used in the frame, and the frames of the animation
  with a play button.
- **Conversation**, on the right: what you asked, what Claude said, and every tool call
  as it runs. A call opens to show its arguments and its result. A refused call is
  marked red and shows the refusal, which is also what Claude reads to correct itself.
  A picture in the conversation is one Claude rendered to look at.
- **Inspect**, beside the conversation: the sprite's size and frames; its layers, which
  you can add, hide, reorder, rename, duplicate, clear and delete (click one to draw on
  it); replacing one colour with another; export to PNG, GIF or a sprite sheet, at
  actual size or scaled up; and **Measure this frame**, which runs the same assessment
  Claude uses on its own work.
- **The top bar**: the model, the effort, the cost meter and its limit.

### Drawing by hand

Draw straight onto the stage. Each stroke is saved to the file when you lift the pointer,
through the same `draw_pixels` tool Claude uses, so there is nothing to export and
nothing to sync: open the file in Aseprite and it is already there.

- A stroke goes on the layer selected in **Inspect**, on the frame shown.
- **Shade** steps a pixel to the next darker colour the sprite already uses in the same
  family of hues, or the next lighter one with Shift held. It never invents a colour, so
  shading by hand keeps the palette as tight as it was.
- **Select** drags a box. Drag inside it to move what the active layer holds there,
  Ctrl+C and Ctrl+V to copy and paste it, Delete to erase it, Esc to let go. While a box
  is selected, the other tools only draw inside it.
- The **pixel-perfect pencil** takes out the doubled pixel a freehand line leaves at each
  corner. **Dither** draws every other pixel in a checker, for blending two colours.
- Frames can be added, duplicated, deleted and retimed under the stage.
- **Undo** (or Ctrl+Z) takes back the last change, whether it was a stroke of yours or a
  whole turn of Claude's, and **Redo** (Ctrl+Shift+Z or Ctrl+Y) puts it back. As in any
  editor, making a new change ends what can be redone.
- Claude is told what you changed by hand at the start of its next turn, so it does not
  draw over a picture that has moved.
- While Claude is drawing, the stage is read-only. Stop the turn to take over.

| Key | Does |
| --- | --- |
| B, E, G, L, R, C | Pencil, eraser, fill, line, rectangle, ellipse |
| D, S, I, H | Shade (Shift for lighter), select, picker, hand |
| F, T, P | Filled shapes, dither, pixel-perfect pencil |
| Ctrl+C, Ctrl+V | Copy the selection, paste it (they copy text as usual when text is selected) |
| Delete or Backspace, Esc | Erase the selection, let go of it |
| Alt | Hold to pick a colour with any tool |
| Space | Hold to move the view |
| `[` and `]` | Smaller or larger brush |
| X | Swap to the previous colour |
| M | Mirror strokes left to right |
| `+`, `-`, 0 | Zoom in, zoom out, fit |
| `,` and `.` | Previous frame, next frame |
| Enter | Play or pause the animation |
| `#`, O, V | Pixel grid, onion skin, check views |
| Ctrl+Z | Undo the last change |
| Ctrl+Shift+Z or Ctrl+Y | Redo what was undone |
| `?` | Show the shortcuts |

**Check views** shows the frame in colour, in value and as a silhouette side by side:
the same sheet Claude is told to check its own work with.

The editor covers drawing, shading and arranging a small sprite. It has no free-form or
magic-wand selection, no rotation or scaling, no tilemaps and no tag editing; Aseprite is
still the editor for those, and it opens the same files.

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
  frame it last drew, in colour, in value and as a silhouette, with its measurements,
  and asks it to look again as a critic and fix what is wrong. The picker under the
  message box sets how many times: once by default, up to three, or not at all. A
  further pass only happens if the last one drew again. There is no review after a turn
  that only exported, retimed or renamed, or when Claude ended by asking you a question.
  Each pass is a further round, which can be several requests, so it costs more and
  usually draws better.
- **House style.** **Style** opens notes that Claude is given at the start of every
  conversation in the workspace: palette, outline, light, mood. Four presets are there
  to start from. The notes are kept in `studio-style.txt` beside your sprites, so they
  travel with the project.

### Stop, undo, new chat

**Stop** ends a turn at the next safe point: a tool that has started is allowed to
finish, and anything Claude asked for after it is not run.

**Undo** puts back every file the last change touched and takes away the files it
created, and **Redo** reverses that. Nothing is deleted: a file that is taken away is moved to a temporary folder,
where it stays until your system clears its temporary files. Undo does not cover files written under a name the request did not spell out,
which is how the multi-file exports name their frames. Those are always new files.

**New chat** starts a fresh conversation. Files stay as they are.

### Closing and coming back

The conversation is saved in the workspace, in `.studio/conversation.json`, after every
round of a turn. Open the studio again and it is where you left it, and a crash costs at
most the round that was in flight.

Claude picks up its side of the conversation only when the model, and the studio's own
instructions and tool list, are exactly what they were. After you update the studio, or
change the model (between runs or in the middle of one), the conversation is still
shown, but Claude starts fresh, and the window says so.

Long conversations are summarised as they go (see [What it costs](#what-it-costs)), which
keeps what Claude carries small. It does not shrink what the window shows and saves: the
whole transcript, pictures included, is still written to the file, and the file has a size
limit. Reaching it is now much less likely, but a very long conversation can still become
too large to keep saving. The window says when that happens, and **New chat** starts a
conversation that saves again. Your sprite files are not affected either way.

The file is plain text in your workspace: it holds what was said and drawn, and never
the API key. The undo history is not kept between runs.

The studio also remembers which sprite and frame were on the stage, in
`.studio/opened.json`, and opens there next time.

## What it costs

You pay Anthropic for the tokens, at the API rates for the model you chose. The studio
adds nothing and there is no other charge.

Four things keep that down:

- **Most tools are loaded on demand.** The definitions of all 165 tools come to roughly
  62 thousand tokens. The studio sends the 28 everyday ones, about 16 thousand tokens,
  and lets Claude search for the rest when a request needs one. Every tool is still
  available.
- **What is sent is cached.** The tool list and the conversation so far are paid in full
  once and read back at the cache rate on the requests after it, for as long as you keep
  working (the cache lasts five minutes between requests). One instruction is usually
  several requests, because each round of tool calls is one.
- **Long conversations are summarised.** Every picture Claude renders stays in what it is
  sent, so without this each request would cost more than the last. Once what is sent
  passes about 80 thousand tokens, the Anthropic API writes a summary of the older part
  and the studio keeps the summary in place of it. The conversation shows a notice when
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

The limit is a guard in the app, worked out from a price table in the code, and it
starts again when the studio does. Your Anthropic console is the record, and the monthly
limit on the key is the one that cannot be bypassed.

To spend less, pick `claude-sonnet-5-5` in the model picker, or lower the effort.

## Your API key

The studio hands your key to the operating system keychain (Windows Credential Manager,
the macOS Keychain, or the Secret Service on Linux) and writes it to no file of its own.
It never shows the key again, no part of the app can read it back to the screen, and
**Forget key** removes it.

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
- hand editing on the stage: drawing, shapes, shading, selections, layers and frames;
- reference images, review passes and house style notes;
- conversations saved in the workspace and picked up on the next start;
- key entry, checked with Anthropic when saved and stored in the system keychain;
- the conversation loop, with streaming, stopping, and one turn at a time;
- all 165 tools, called through the same validation an MCP client goes through, so an
  unknown argument or a wrong type is refused by name and never run;
- undo and redo for a turn or a stroke;
- on-demand tool loading, caching, token counting and the spending limit;
- summarising of long conversations, so the cost of a request stops growing.

Not built yet:

- **An installer.** The studio starts from a clone, with a desktop shortcut if you ask
  for one. A download that needs no Python or uv to set up is the next step.
- **Undo across runs.** The undo history ends when the studio closes. The sprite files
  and the conversation stay.
- **The rest of an editor.** Free-form selection, rotating and scaling, tilemaps, tags.
- **More than one conversation at once.** One studio, one conversation, one person.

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

The tools keep their own sandbox: paths are resolved inside the workspace, and creating a
file never replaces an existing one unless the call says `overwrite`. See
[Security](../README.md#security) for those rules.

Report a security problem the way [SECURITY.md](../SECURITY.md) describes.
