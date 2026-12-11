"""Entry point for the packaged Aseprite Studio.

`aseprite_mcp/studio/__main__.py` uses relative imports, so a freezer cannot start it
as a script: it would run as a top-level `__main__` with no package around it. This file
imports the package and calls the same `main` that the `aseprite-studio` command does.

It deliberately does nothing else. Running with no console (an icon, no terminal) is
`main()`'s own concern: it opens the log file and shows the message box.
"""

import multiprocessing

if __name__ == "__main__":
    # A no-op unless something in the app spawns a process; then it stops the frozen
    # executable from starting a second copy of the whole app instead of the worker.
    multiprocessing.freeze_support()

    from aseprite_mcp.studio.__main__ import main

    main()
