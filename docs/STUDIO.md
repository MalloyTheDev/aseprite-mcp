# Aseprite Studio (beta)

Aseprite Studio is this project as a desktop app: a window with a conversation on one
side and a live preview of the sprite on the other. It is the same 165 tools as the MCP
server with their own front end, and it needs no MCP client. It talks to Claude
directly, with your own Anthropic API key.

Which one do you want?

| | MCP server | Aseprite Studio |
| --- | --- | --- |
| Runs inside | Claude Desktop, Claude Code, or another MCP client | Its own window |
| Paid for by | Whatever plan your client is on | An Anthropic API key, per token |
| Live preview, undo, tool log | Up to the client | Built in |

Both drive the same Aseprite with the same tools, and installing one does not get in the
way of the other. The studio is a beta; [What is and is not built](#what-is-and-is-not-built)
says where the edges are.

## Start it

You need what the server needs (Aseprite and Python 3.10+, see the
[README](../README.md#requirements)) and an Anthropic API key from the Anthropic console.
A Claude subscription does not include API usage; the key is billed separately.

```bash
git clone https://github.com/MalloyTheDev/aseprite-mcp.git
cd aseprite-mcp
uv sync --locked --extra studio
uv run --no-sync aseprite-studio
```

The studio opens in its own window. The first time, it asks for your API key and keeps
it in your operating system keychain (Windows Credential Manager, the macOS Keychain, or
the Secret Service on Linux). It is never written to a file and never shown again.
**Forget key**, at the top of the window, removes it.

If `ANTHROPIC_API_KEY` is already set in the terminal you start the studio from, that key
is used and the studio does not ask.

`python -m aseprite_mcp.studio` is the same command, for an environment where the
console script is not on the path.

| Option | What it does | Default |
| --- | --- | --- |
| `--model ID` | Claude model id. Also `ASEPRITE_STUDIO_MODEL`. | `claude-opus-5-5` |
| `--effort LEVEL` | `low`, `medium`, `high`, `xhigh` or `max`. Also `ASEPRITE_STUDIO_EFFORT`. | `medium` |
| `--browser` | Open in your default browser, not the app window. | off |
| `--no-open` | Open nothing; print the URL and serve until Ctrl+C. | off |
| `--port N` | Loopback port to serve on. | any free port for the window, `8765` otherwise |

With `--browser` or `--no-open` the studio prints a URL that carries a token made for
that run. Treat it like a password: anyone who has it, on your machine, can drive the
studio until you stop it. The window needs a system web view (WebView2 on Windows, which
Windows 11 includes); where there is none, the studio falls back to the browser and says
so.

The studio reads the same variables as the server
([Configuration](../README.md#configuration)), so `ASEPRITE_MCP_WORKSPACE` chooses the
folder it works in and `ASEPRITE_PATH` chooses the Aseprite it drives.

## What you see

- **Workspace**, on the left: the sprite and image files in the workspace folder. Click
  one to preview it.
- **Preview**, in the middle: the selected sprite, redrawn every time a tool writes to a
  file. Step through frames, or switch the view to colour, value and silhouette side by
  side, which is the same sheet the model is told to check its own work with.
- **Conversation**, on the right: what you asked, what Claude said, and every tool call
  as it runs. A call opens to show its arguments and its result. A refused call is
  marked red and shows the refusal, which is also what Claude reads to correct itself.
  A picture in the conversation is one Claude rendered to look at.

**Stop** ends a turn at the next safe point: a tool that has started is allowed to
finish, and anything Claude asked for after it is not run.

**Undo last turn** puts back every file the last turn changed and takes away the files it
created. Nothing is deleted: a file that is taken away is moved to a folder kept for the
session, and Claude is told what was undone so it does not build on work that is gone.
Undo does not cover files written under a name the request did not spell out, which is
how the multi-file exports name their frames. Those are always new files.

**New chat** starts a fresh conversation. Files stay as they are.

## What it costs

You pay Anthropic for the tokens, at the API rates for the model you chose. The studio
adds nothing and there is no other charge.

Every request carries the definitions of all 165 tools, which is roughly 60 thousand
tokens. The studio asks for that prefix to be cached, so it is paid in full on the first
request and read back at the cache rate on the ones after it, for as long as you keep
working (the cache lasts five minutes between requests). One instruction is usually
several requests, because each round of tool calls is one.

The line under the message box counts the tokens this session has used and shows an
estimate in dollars for the models it has a price for. It is an estimate, worked out from
a table in the code; your Anthropic console is the record.

To spend less, start with `--model claude-sonnet-5-5`, or lower `--effort`.

## What is and is not built

Built and tested:

- the app window, with a browser fallback;
- key entry, stored in the system keychain;
- the conversation loop, with streaming, stopping, and one turn at a time;
- all 165 tools, called through the same validation an MCP client goes through, so an
  unknown argument or a wrong type is refused by name and never run;
- the live preview, frame stepping and the three-view sheet;
- undo for a turn, as described above;
- token counting and the cost estimate.

Not built yet:

- **An installer.** The studio starts from a clone with one command. A download that
  installs it with an icon, with no Python or uv to set up, is the next step.
- **Keeping a conversation.** It lives in memory. Closing the studio ends it, and so
  does the undo history. The sprite files are on disk and stay.
- **Choosing which tools are offered.** Sending all 165 is simple and cached; loading
  them on demand would cut the size of every request.
- **Attaching a reference image** from the window. Put it in the workspace and name it.
- **More than one conversation at once.** One studio, one conversation, one person.

How it was tested matters for a beta. The loop, the server, the key store and undo are
covered by tests that replay scripted model responses, and the whole path was run that
way against a real Aseprite. The window was opened on Windows 11 and what it rendered
was read back. The request the studio sends is checked against the Claude SDK it is
locked to. Treat its behaviour against the live API as beta, and
[open an issue](https://github.com/MalloyTheDev/aseprite-mcp/issues) when it surprises
you.

## Security

The studio can write files in the workspace and spend your API key. The window shows a
page served from your own machine, so the same rules protect it whether it is in the
window or a browser:

- it listens on `127.0.0.1` only, and there is no option to change that;
- it refuses a request whose `Host` header is not that address, which is what stops a
  web page elsewhere from reaching it by pointing a hostname at your machine;
- it refuses every request that does not carry the token made for that run;
- it accepts a `POST` only as JSON, which a form on another site cannot send;
- the page loads nothing from the network and builds its content as text, never as
  markup, because what it displays is model output and file names.

The API key moves in one direction. The studio takes it from the key box and hands it to
the keychain; no route returns it, it is not logged, and it is not written to disk by the
studio. The window keeps no cookies or storage between runs.

The tools keep their own sandbox: paths are resolved inside the workspace, and creating a
file never replaces an existing one unless the call says `overwrite`. See
[Security](../README.md#security) for those rules.

Report a security problem the way [SECURITY.md](../SECURITY.md) describes.
