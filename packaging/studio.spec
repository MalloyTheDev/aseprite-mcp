# PyInstaller spec for the packaged Aseprite Studio (Windows, one folder).
#
# Build it with `scripts/build_studio.py`, which also checks the result; running
# PyInstaller on this file directly works but verifies nothing.
#
# One folder, not one file: a one-file build unpacks about 50 MB into the temp directory
# on every start, leaves it behind if the process is killed, and is flagged by antivirus
# scanners more often.
#
# Two executables share the folder, and so share every library in it:
#   "Aseprite Studio.exe"   windowed, no console: what a person starts
#   "aseprite-studio.exe"   console: --help, --no-open and --browser, a visible
#                           traceback when something is wrong, and what
#                           scripts/build_studio.py starts to verify the build
# The second costs about 15 MB (each embeds the Python archive), which is worth paying
# for a build that can be checked and a failure that can be read.
#
# Aseprite itself is never collected. It is paid software that people install
# separately; the studio finds it the way the MCP server does.
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct,
    VSVersionInfo,
)

ROOT = Path(SPECPATH).resolve().parent  # SPECPATH is this file's folder, set by PyInstaller
SRC = ROOT / "src"

# The version is read from the source, not imported, so the spec never depends on which
# copy of the package happens to be installed.
VERSION = re.search(
    r'__version__\s*=\s*"([^"]+)"', (SRC / "aseprite_mcp" / "__init__.py").read_text("utf-8")
).group(1)
_numbers = [int(n) for n in re.findall(r"\d+", VERSION)[:4]]
VERSION_TUPLE = tuple(_numbers + [0] * (4 - len(_numbers)))


def version_info(description, original_name):
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=VERSION_TUPLE, prodvers=VERSION_TUPLE),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "Brendan Malloy"),
                StringStruct("FileDescription", description),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", "aseprite-studio"),
                StringStruct("LegalCopyright", "MIT License"),
                StringStruct("OriginalFilename", original_name),
                StringStruct("ProductName", "Aseprite Studio"),
                StringStruct("ProductVersion", VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )


# `pathex` puts the checkout's src/ first, so the frozen app is the tree being built and
# not whichever installed copy comes first. The static page (studio/static/) is found
# at run time through importlib.resources, so its files have to travel as data.
datas = collect_data_files("aseprite_mcp")
hidden = collect_submodules("aseprite_mcp")

a = Analysis(
    [str(ROOT / "packaging" / "studio_launcher.py")],
    pathex=[str(SRC)],
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "hypothesis"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# No UPX anywhere: compressing the executables raises antivirus false positives. No
# icon: the repository has no artwork for one yet.
gui = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="Aseprite Studio",
    console=False, upx=False,
    version=version_info("Aseprite Studio", "Aseprite Studio.exe"),
)
cli = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="aseprite-studio",
    console=True, upx=False,
    version=version_info("Aseprite Studio (console)", "aseprite-studio.exe"),
)
coll = COLLECT(gui, cli, a.binaries, a.datas, upx=False, name="AsepriteStudio")
