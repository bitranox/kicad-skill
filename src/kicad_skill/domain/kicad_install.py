"""Where a KiCad 10 install keeps its symbol and footprint libraries, by platform.

The one place that knows the install layout and KiCad's variables;
:mod:`kicad_skill.adapters.kicad_files.library_dirs` picks the folder on the machine. Everything
here is pure: the environment and the platform are passed in, so every platform's answer is
testable on any machine.

KiCad's own variables (``KICAD10_SYMBOL_DIR``, ``KICAD10_FOOTPRINT_DIR`` and their KiCad 9 and
unversioned forms) win when set and non-empty. Otherwise the candidates are the platform's
installs: the distribution package on Linux (``/usr/share/kicad``, where the KiCad PPA puts it
too), the app bundle on macOS, and on Windows the per-user winget install under
``%LOCALAPPDATA%`` before the machine-wide one under ``%ProgramFiles%``, so no user name is
written into the code.
"""

from __future__ import annotations

from enum import Enum
from pathlib import PurePath, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["KICAD_MAJOR", "LibraryKind", "configured_library_dir", "install_library_dirs"]

KICAD_MAJOR = "10.0"


class LibraryKind(str, Enum):
    """Which libraries: the value is the folder name inside KiCad's ``share/kicad``."""

    SYMBOLS = "symbols"
    FOOTPRINTS = "footprints"


_ENV_VARS = {
    LibraryKind.SYMBOLS: ("KICAD10_SYMBOL_DIR", "KICAD9_SYMBOL_DIR", "KICAD_SYMBOL_DIR"),
    LibraryKind.FOOTPRINTS: ("KICAD10_FOOTPRINT_DIR", "KICAD9_FOOTPRINT_DIR", "KICAD_FOOTPRINT_DIR"),
}


def _share_dirs(env: Mapping[str, str], platform: str) -> list[PurePath]:
    if platform == "win32":
        shares: list[PurePath] = []
        for base, programs in ((env.get("LOCALAPPDATA"), "Programs"), (env.get("ProgramFiles"), None)):
            if base:
                root = PureWindowsPath(base, programs) if programs else PureWindowsPath(base)
                shares.append(root / "KiCad" / KICAD_MAJOR / "share" / "kicad")
        shares.append(PureWindowsPath("C:/Program Files/KiCad", KICAD_MAJOR, "share", "kicad"))
        return list(dict.fromkeys(shares))
    if platform == "darwin":
        return [PurePosixPath("/Applications/KiCad/KiCad.app/Contents/SharedSupport")]
    return [PurePosixPath("/usr/share/kicad"), PurePosixPath("/usr/local/share/kicad")]


def configured_library_dir(kind: LibraryKind, env: Mapping[str, str], platform: str) -> PurePath | None:
    """The folder the first set, non-empty KiCad variable for ``kind`` names, else ``None``.

    Example:
        >>> configured_library_dir(LibraryKind.SYMBOLS, {"KICAD10_SYMBOL_DIR": "/opt/sym"}, "linux")
        PurePosixPath('/opt/sym')
        >>> configured_library_dir(LibraryKind.SYMBOLS, {"KICAD10_SYMBOL_DIR": ""}, "linux") is None
        True
    """
    for var in _ENV_VARS[kind]:
        if env.get(var):
            return PureWindowsPath(env[var]) if platform == "win32" else PurePosixPath(env[var])
    return None


def install_library_dirs(kind: LibraryKind, env: Mapping[str, str], platform: str) -> list[PurePath]:
    """Where a KiCad 10 install on ``platform`` keeps ``kind`` libraries, most likely first.

    Args:
        kind: symbol or footprint libraries.
        env: the environment (on Windows ``LOCALAPPDATA`` and ``ProgramFiles`` are read).
        platform: ``sys.platform`` of the machine asked about.

    Example:
        >>> [d.as_posix() for d in install_library_dirs(LibraryKind.FOOTPRINTS, {}, "linux")]
        ['/usr/share/kicad/footprints', '/usr/local/share/kicad/footprints']
    """
    return [share / kind.value for share in _share_dirs(env, platform)]
