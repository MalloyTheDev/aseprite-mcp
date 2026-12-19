# Security Policy

## Supported versions

Security fixes target the latest released `0.10.x` line and `main`. Older tags are not
patched; upgrade to the newest release. This line is part of the policy rather than a
changelog entry, so it moves with each minor release: it still said `0.9.x` after
v0.10.0 shipped, which left a reader unable to tell which line was actually patched.

`main` is ahead of the latest release (v0.10.0 has 152 tools and `main` has 165), and a
fix lands on `main` first. To have a fix before the next release, run `main`; to stay on
the release, pin it. [README: Release versus main](README.md#release-versus-main)

## Threat model

`aseprite-mcp` hands an AI agent (or any MCP client) two capabilities:

1. a **file capability**: it reads and writes image/sprite files, and
2. the ability to **run a local Aseprite binary** with generated Lua scripts.

The agent's instructions are treated as **untrusted input**. The design goal is that a
misbehaving or prompt-injected agent cannot escape the workspace, clobber arbitrary files,
inject code into the Aseprite process, or exhaust the host with a single oversized call.
It explicitly does **not** sandbox the Aseprite binary itself or the contents you place in
the workspace; see *Out of scope* below.

One consequence is worth stating outright rather than leaving to be assembled from those
two exclusions: **image parsing happens in Aseprite, not here.** Opening, importing or
stamping a file hands it to Aseprite's own decoders. The size and dimension guards below
bound how much work a file can cause, not whether a decoder handles it correctly, and the
header check made before an outside image is opened (to stamp it, import it, slice it into
frames or lay it in as a reference) reads dimensions with Pillow only for formats Pillow
recognizes, so for Aseprite's native `.aseprite`/`.ase` it makes no claim at all. A malformed or hostile
image is therefore parsed by Aseprite with whatever robustness Aseprite has. Treat putting
a file you do not trust into the workspace as handing it to that parser.

## Protections in place

- **Workspace sandbox.** Relative paths resolve under `ASEPRITE_MCP_WORKSPACE`, and under
  it only: they are joined to the workspace on both the default and the
  `ASEPRITE_MCP_ALLOW_ABSOLUTE=1` branch, never to the process working directory. Absolute
  paths, `..` escapes, and symlinks that point outside the workspace are **rejected**
  (`config.resolve` calls `.resolve()` before checking containment, and now does so on the
  permissive branch too, so a returned path never still contains `..`). Opt out only with
  `ASEPRITE_MCP_ALLOW_ABSOLUTE=1`.
  - **Names inside the sprite (placeholders).** Aseprite fills filename placeholders from
    the sprite's content after the path has been checked, so a name taken from a layer or
    tag could move a file, or replace one without `overwrite=True`. The server therefore
    never hands Aseprite a name with a brace. `export_frames`, `export_layers` and
    `export_tags` expand their pattern in Python (`core.exportplan`) into the full list
    of literal paths; each goes through the sandbox and the no-clobber check, at most
    10,000 are allowed, two items that would share a path are refused, one script writes
    exactly that list into a private folder (see *Pattern exports are staged*), and the
    files created are compared with it before any is put in place. `lua_path` and
    every single-file output refuse any `{` or `}`, so a sprite whose own filename has a
    brace cannot be opened by the script tools. `run_cli` refuses a brace in every argument
    except a layer or tag name given directly to a name flag (`--layer`, `--tag`,
    `--ignore-layer`, `--frame-tag`, `--import-layer`), which Aseprite matches as written
    and never expands. On Windows, `"<>|?*` and control characters are refused up front in
    patterns, names and paths, naming their source. Nothing is created before the checks
    pass, and empty folders made by a failed export are removed. If the render fails,
    nothing is put in place and the destination is as it was. If placement fails part-way,
    without `overwrite` the files already placed are removed again and the error names any
    that could not be; with `overwrite=True` the error lists the files written and those
    missing (only files still at their paths count as written). A layer, tag or group name
    is refused when it would be part of a name and contains a path separator, a brace or
    a NUL, or is `.` or `..`. A pattern accepts only `{frame}` and `{tagframe}` (optional
    digits), `{duration}`, `{layer}`, `{group}`, `{tag}`, `{innertag}`, `{outertag}`,
    `{title}`, `{name}` and `{extension}`; anything else is refused, including `{slice}`,
    offsets, `{path}`, `{fullname}`, unknown words and unbalanced braces.
  - **The studio's own folder.** `config.reserve_folder()` closes a top-level workspace
    folder to every path `config.resolve` returns, whether it is named directly (in any
    capitals, with trailing dots or spaces dropped, a rule applied the same on every
    platform) or reached through a link that resolves into it. `list_sprites` and the
    no-clobber check skip it too, so neither names a file inside it. The studio's `Session`
    switches it on for `.studio`, so neither the model's tool calls nor the page's routes
    can read or write its conversations and undo history. The MCP server alone reserves
    nothing and behaves as before. The reserved-folder comparison takes a Windows
    `\\?\`, `\\.\` or `\\?\UNC\` prefix off first, and also recognises the folder by
    file identity, so other names for it (`\\localhost\C$\...`, `\\?\UNC\...`) are
    refused as the plain one is (under `ASEPRITE_MCP_ALLOW_ABSOLUTE=1`; this predates the
    staging change). The path and each folder above it are compared with the reserved
    folder. If the reserved folder is a link to the workspace or to a folder above it,
    every path is refused, with a message saying so, until the link is removed.
  - **Untrusted JSON in the studio.** JSON the studio reads but did not write in this run
    (request bodies, the undo index, conversation files and their index, `opened.json`) is
    refused past 64 levels of nesting, decided by counting brackets before parsing so it
    does not depend on the interpreter's stack, with a fixed message. It is one pass over the
    text (about 3.4 seconds for 64 MB).
  - **Key marks.** The studio tells API keys apart by a mark held in memory only: scrypt of
    the key with a random salt made per run, so a mark means nothing outside the process.
  - **Junctions, and directory listings (v0.8.0).** An NTFS junction is not a symlink to
    Python (`Path.is_symlink()` is False), so through v0.7.0 `list_sprites` walked through
    one and reported filenames and byte sizes from outside the workspace. It now re-checks
    every directory and every file with `os.path.realpath` before including it, which also
    stops a junction aimed at a drive root from walking the drive. Opening those paths was
    always refused, so the exposure was names and sizes, not content.
  - **No directory creation on reads (v0.8.0).** `config.resolve` no longer creates the
    parent directory; only the output helpers (`core/paths.py`) do, via
    `create_parent=True`. Through v0.7.0 a read of `a/b/c/d/e/absent.png` left five
    directories behind, so a caller could build arbitrary trees inside the workspace out of
    nothing but failing calls.
  - **Windows-hostile path components (v0.8.0).** On Windows, each component of a caller
    path is rejected if it is a reserved device name (`NUL`, `CON`, `COM1`, `LPT1`, ...,
    checked on the stem so `NUL.png` is refused too), contains `:` (an NTFS alternate data
    stream, which is invisible to every listing and export tool here), or ends with a space
    or a dot (Windows strips those, so the path reported back would not be the path on
    disk). On every platform, input that names no file (empty, `.`, `a/..`) is rejected
    instead of silently resolving to the workspace directory. A write to `NUL` previously
    succeeded, wrote nothing, and reported the path as created.
  - **Null bytes (v0.8.0).** A filename containing `\x00` is rejected explicitly, on every
    platform, before anything touches it. Through Python 3.12 an embedded NUL made
    `Path.resolve()` raise and the sandbox failed closed as a side effect; 3.13 resolves
    such a path without complaint, so on the newest interpreter the project supports the
    guard had already stopped holding. It is now a check of its own rather than a
    standard-library implementation detail.
  - **What containment cannot see: hard links.** The check canonicalises with
    `.resolve()` and then tests containment, which is what catches a symlink or a
    junction aimed out of the workspace. A **hard link** is not that kind of indirection:
    it is a second name for the same file, with no link target to resolve, so a hard link
    placed inside the workspace pointing at a file elsewhere on the same volume reads and
    writes that file and no path-based check can tell. This is stated rather than fixed
    because it cannot be fixed at the path layer, and because placing one there already
    requires write access to the workspace, which *Out of scope* below treats as trusted.
    It is worth naming so that "nothing outside the workspace" is not read as a stronger
    claim than it is. Measured: `os.link` into the workspace needs no privilege on NTFS,
    and `config.resolve` accepts the resulting name as contained, which it is.
- **Pattern exports are staged (issues 317 and 316).** A check of a path and the write to
  it are two steps, and for a pattern export (`export_frames`, `export_layers`,
  `export_tags`) the gap between them used to last as long as the render. Aseprite now
  renders into a private folder made for the one call in the system's temporary folder,
  outside the workspace, and the server copies each file to its destination itself.
  - **The staging folder.** Created by `tempfile.mkdtemp`. Measured on Windows: a protected
    ACL for SYSTEM, Administrators and the owner only, nothing inherited. On POSIX it is
    mode 0700, which a test asserts but only CI runs. The temporary folder may be reached
    through a link, a junction or a short name; the staging path is resolved once, when
    the folder is made. After the render the folder must be the same plain directory that
    was made (same identity, not a link, junction or other reparse point) and hold exactly
    the expected files, each an ordinary file with one name, or the export is refused and
    nothing is placed. The folder is held from the identity check until its listing is
    done (a descriptor on POSIX; on Windows a handle that stops it and the folders above
    it being renamed or deleted). If it was replaced, the error says Aseprite may have
    written the rendered files wherever the replacement led, and that the server neither
    placed nor removed anything there. On Linux and macOS the folder is held open from the
    moment it is checked and the rendered files are read through that descriptor, so a swap
    of its path afterwards cannot change what is placed. It is removed without following a link on every
    way out of the call, and at exit. A hard kill leaves it in the user's temporary
    folder; nothing sweeps it.
  - **The temporary folder must be outside the workspace.** A pattern export is refused,
    with nothing exported, if the system temporary folder (`TMP` and `TEMP`, or `TMPDIR`
    on macOS and Linux) is inside the workspace, however it is reached (link, junction,
    short name, a share's alias), because anything writing in the workspace could then
    swap the staging folder. A workspace that is a drive root or a home folder contains
    the usual temporary folder, so exports are refused there until `TMP` and `TEMP`
    (`TMPDIR` on macOS and Linux) are set outside the workspace. A workspace inside the
    temporary folder is fine.
  - **No-clobber (`overwrite=False`).** Each name is created exclusively and never through
    a link: `O_CREAT | O_EXCL | O_NOFOLLOW` relative to the folder's descriptor on POSIX,
    and on Windows `CreateFile` with `CREATE_NEW` and `FILE_FLAG_OPEN_REPARSE_POINT`,
    because `os.open` with `O_EXCL` was measured there to follow a dangling symlink and
    create the file it points to. A file or link another process put at a destination while
    the export ran is refused, not replaced. On Windows a handle that only reads
    attributes is kept on each placed file until the call ends, so other programs can
    still open and read the files already placed, but the destination folder and the
    folders above it cannot be renamed or deleted until the export finishes. A placed file
    that another program deletes, moves or replaces before the export finishes fails the
    export, naming it.
  - **`overwrite=True`.** On Linux and macOS a destination that is a symbolic link (to a
    file or a folder) is replaced itself and the link's target is never written to; on
    Windows a junction is not replaced and the export reports it. The copy is written to an exclusive temporary name
    (`.asemcp-<12 hex>.tmp`) in the destination folder and `os.replace`d onto the target,
    with bounded retries, so a link at the name is replaced and nothing is written through
    it. A destination that is a hard link is replaced, not written through; its other
    names keep their old contents. The temporary name is removed on every error, but a
    killed process can leave one, safe to delete. The copies are not fsynced: a crash
    part-way can leave what an Aseprite save could.
  - **The destination folder** is compared with where it was planned to be (by
    `realpath`) before and after every file. On Linux and macOS the folder is opened once
    without following a link and every operation is made relative to it, so a swap after a
    check cannot move where a file goes; a file found in that folder after it was moved
    away from its path is removed through it, except with `overwrite=True`, where a file
    already renamed onto its name there has replaced the old file and is left in place,
    and the failure says so. Windows has no such descriptor; there the file's own handle is
    asked where the file really is and a file that landed elsewhere is deleted through that
    handle. A file found outside its folder is removed again and the failure says where it
    was.
  - **Failure.** A render that fails or times out places nothing. If placement fails,
    `overwrite=False` removes every file this call placed and says "Nothing was exported"
    only when that is verified, naming any file it could not remove; `overwrite=True`
    stops and lists the files written, any changed by another program and left as they are,
    and the files missing (a file no longer at its path is not counted as written). Known
    limit: after an `overwrite=True` failure, files already written into a destination
    folder that was then moved away are listed as missing at their paths, and the message
    does not say where they are.
  - **Which file is which.** A placed or staged file is recognised by its file ID on
    Windows, and by its inode, inode change time and size on Linux and macOS, because those
    systems reuse a deleted file's inode at once (measured on ext4: the same inode 200
    times in 200). A file another program puts in the place of this server's file is not
    mistaken for it and not removed by it. A placed file whose inode is unchanged but whose
    change time moved (another program's chmod, hard link, utime, extended attribute or
    rewrite, or a new file the volume gave the same inode; the two cannot be told apart)
    fails the export, is left in place in both modes, and is named as changed by another
    program. On a volume with coarse change times, a new file of the same size made within
    one tick on the same inode is not told apart. Without overwrite, if any placed file is deleted
    or replaced before the export finishes, every file placed is removed again and the
    error names the cause.
  - **One file on two names (issue 316).** Two output names that are one file on the
    volume (a case difference or an 8.3 short name the name check did not know about) are
    caught by file identity, not by knowing the volume's rules: the second is refused,
    naming both items. A volume that reports no file identity (inode 0) is compared by
    normalised path instead, which cannot see that case but never refuses falsely.
  - **What this considers.** A second writer in the workspace. It does not defend against
    a process running as the same user with access to the temporary folder, which can
    reach the staging folder as the server can; that is outside what this considers.
  - **Not covered.** Every other output (single-file exports such as `export_png` and
    `export_gif`, `save_sprite_as`, and the editing tools that save in place) still hands
    Aseprite the final path after the check, so between the server's check and Aseprite's
    write (one launch, typically a fraction of a second) another process with write
    access to the workspace can still create the target or redirect its folder. That needs
    a second writer in the workspace, which *Out of scope* below treats as trusted. It is
    tracked as issue 348.
  - **What was verified where.** The placement rules are tested in the pure tier against
    real files and were measured on Windows (symlinks, junctions, exclusive create, the
    staging folder's ACL, sharing and rename behaviour of the held handles). The Linux
    paths (folder descriptors, inode reuse, symbolic-link replacement, a folder swapped
    between checks) were run in the pure tier on ext4 under WSL with Python 3.12, not in
    the editor tier; they also run in the Ubuntu CI job, and the automated suite runs on
    Ubuntu and Windows only. macOS is untested (including case and NFC/NFD name behaviour
    on APFS), and so are kernels with coarser change times. Temporary paths in 8.3 short-name form were not run. Volumes that
    report no file identity are covered by simulation only.
- **Workspace default (v0.8.0).** With `ASEPRITE_MCP_WORKSPACE` unset, the default is a
  sibling `workspace/` directory *only* when the package runs from a source checkout.
  Installed (`uvx --from git+https://github.com/MalloyTheDev/aseprite-mcp aseprite-mcp`;
  the bare `uvx aseprite-mcp` would fetch an unrelated project of the same name from PyPI),
  it is a per-user data directory
  (`%LOCALAPPDATA%`, `~/Library/Application Support`, `$XDG_DATA_HOME`); through v0.7.0 the
  same path arithmetic aimed it inside the Python installation. An unusable workspace
  raises `WorkspaceError` naming `ASEPRITE_MCP_WORKSPACE`, never a raw `PermissionError`.
- **No-clobber output (v0.6.1+, completed in v0.8.0).** Every output-writing tool refuses
  to overwrite an existing file unless `overwrite=True`; multi-file exports validate every
  target before writing any of them. Pattern exports (`frames/walk_{frame}.png`) are
  expanded by the server, so every file they would write is checked, and a target that
  appears while the export runs is refused too (see *Pattern exports are staged*).
  `export_minecraft_texture` was the last exception to the "validate every target
  first" half: it wrote the PNG and only then checked the `.png.mcmeta` sidecar, leaving
  half a texture behind when the sidecar was the conflict. (Through v0.7.0, six tools
  bypassed this and wrote silently: `export_layer`,
  `export_layers`, `export_tags`, `export_frames`, `export_onion_skin`, `import_image`.)
- **No shell, no Lua injection.** Aseprite is invoked with list-form arguments (never a
  shell string). Every user value is passed into generated Lua through an **escaped `ARG`
  table**: user input is never concatenated into Lua source. The `to_lua` escaping is
  covered by Hypothesis property tests asserting strings can't break out of their literal.
- **Size limits (DoS guard, v0.7.0+).** Batch op-lists and pixel/tile/colour lists are
  capped (`core/limits.py`); exceeding a cap raises `ValidationFailed` before any work
  begins, with a message explaining how to split the request. Since v0.8.0 the same module
  also bounds **canvas geometry** (16384px per axis *and* 16,777,216 pixels of area, so a
  pair of individually-legal axes can't add up to gigabytes), **inline base64 images**
  (32 MB **and** their declared raster dimensions, so a compressed decompression bomb
  cannot slip past a byte cap), **text rasterization** (budgeted while rendering, not
  after), **aggregate cel area** when scaling a sprite, and Aseprite's output, which is
  drained into a bounded buffer as it is read rather than captured whole and trimmed
  afterwards.
  - **Drawing extents.** A shape's cost is the extent it was given, not the canvas it
    lands on: the prelude's `img_set` discards an off-canvas write, but only after the
    loop has already run, so the canvas caps above do not bound it. The shared drawing
    primitives in `core/luagen.py` (`draw_rect_img`, `ellipse_offsets`,
    `bresenham_points`, `draw_line_img`, and both anti-aliased variants) therefore refuse
    an extent past `MAX_DRAW_EXTENT_PIXELS` before the first pixel. The bound lives in
    the primitives rather than at each tool's entry so that a tool reaching one of them
    inherits it. Before this, `draw_rectangle(width=1000000, height=1000000,
    filled=True)` was accepted and asked Lua for 1e12 writes, which spent the whole
    invocation timeout, and `draw_ellipse(radius_x=1000000, radius_y=1000000,
    filled=True)` asked for ~3.1e12 point tables, which is an out-of-memory rather than
    a slow call.
  - **Every outside image, not only stamped ones (unreleased).** The declared-dimension
    check ran before stamping alone (`stamp_file`, `draw_image_base64`). `import_image`,
    `stamp_pattern`, `add_reference_layer`, `import_reference_sequence` and
    `import_spritesheet` opened their images without it, so a few-kilobyte PNG declaring
    16384x16384 reached Aseprite through any of them. Each now refuses before anything is
    launched or created, every image of a reference sequence included.
  - **Rendered output (unreleased).** No export bounded `scale`: a 16x16 sprite at scale
    50000 asked Aseprite for an 800,000-pixel-square image. Every export now refuses a
    scaled image past the canvas caps before launch, with a sprite sheet bounded by all its
    frames together, reading the size from the `.aseprite` header. A sheet's `padding` is
    held to 64, `render_preview` fits its image to 2048 px on the longer side (a 1920x1080
    scene used to come back 15360x8640), `import_spritesheet` makes at most 4,096 frames,
    and `export_motion_trail` composites at most 512.
- **Timeouts.** Every Aseprite invocation runs under `ASEPRITE_MCP_TIMEOUT` (default 90s,
  clamped to 1-3600s so a hostile or fat-fingered value can't disable the guard). On
  expiry the child is killed, not abandoned, and the generated script is removed.
- **Error-message hygiene.** The generated Lua lives in a temp file, so an error the
  interpreter prefixes with its own location names an absolute host path, with the
  account name in it. `core/errors.strip_script_location` removes those, and it is
  applied on **every** path that carries interpreter output to the caller: the caught-Lua
  branch, the no-sentinel branch a Lua *compile* error takes, and both CLI failure
  branches. The compile-error branch was the gap: it handed back
  `C:\Users\<user>\AppData\Local\Temp\asemcp_<rand>.lua:12: ...` verbatim.
- **Generated scripts are removed on every path.** The temp script is unlinked in a
  `finally`, including on timeout and on an unexpected error. A removal that *fails*
  (on Windows, unlinking a file a process still holds raises) is now retried by the next
  run instead of being suppressed and forgotten; a hard kill of the server is the one
  case nothing in-process can collect.
- **Bring your own Aseprite.** The server only executes the Aseprite binary you point it
  at via `ASEPRITE_PATH` / PATH.
- **Least-privilege CI.** Both GitHub Actions workflows declare `permissions: contents: read`
  at the top level and pin every action to a commit SHA. CodeQL (`security-extended`) scans
  `main`, every PR, and weekly on a schedule; its analysis job is the only thing granted a
  write scope, `security-events: write`, which is what uploading the SARIF results needs.
  Neither workflow pushes, so both check out with `persist-credentials: false`: otherwise
  the job's token sits in `.git/config` for every later step to read, and the steps after
  checkout run third-party code (`uv sync` executes the build backends the lock resolves
  to). Dependencies are installed with `uv sync --locked`, so the committed `uv.lock` is
  what gets tested and a stale lock fails CI rather than being silently re-resolved.

- **Which error text reaches a client (unreleased).** A refusal's message is sent to the
  client so a caller can correct itself: this server's own `AsepriteMCPError`, and the
  `ValueError` with which `core` refuses a value (a colour that does not parse, an easing
  that does not exist). Any other exception is a crash, which the MCP SDK masks to
  `Error executing tool <name>`, sending the text only to the server log. The disclosed
  messages describe the caller's own input and resolved workspace paths, which every
  successful result already returns, so over the HTTP transports this reveals nothing a
  client lacks. It does mean an accidental `ValueError`'s text is disclosed along with the
  deliberate ones, and nothing distinguishes the two.

## Out of scope (your responsibility)

- **Contents of the workspace.** Anything already in `ASEPRITE_MCP_WORKSPACE` is fair game
  for the agent to read, modify (with `overwrite=True`), or use as an import source.
- **`ASEPRITE_MCP_ALLOW_ABSOLUTE=1`.** Setting this **disables the path sandbox** by design.
  Only enable it when you trust the caller.
- **The Aseprite binary and any custom Lua/extensions** you install into it.
- **Transport/host security** of however you run the MCP server (stdio/socket, the machine,
  and the client connecting to it).

## Reporting a vulnerability

Please report security issues **privately**, not via a public issue:

- Use GitHub's **“Report a vulnerability”** button on the repository’s **Security** tab
  (Security → Advisories → Report a vulnerability), which opens a private advisory.

Include a description, affected version/commit, and a minimal reproduction if possible.
We aim to acknowledge within a few days and will coordinate a fix and disclosure timeline
with you.
