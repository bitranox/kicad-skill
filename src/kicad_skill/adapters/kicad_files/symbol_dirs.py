"""KiCad's installed symbol libraries: where they are, and a symbol library that reads them."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.domain.schematic import symbols

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = ["SymbolDirs", "SymbolLibrary", "default_symbol_dirs"]

_SYSTEM_DIRS = (
    Path("/usr/share/kicad/symbols"),
    Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols"),
    Path("C:/Program Files/KiCad/10.0/share/kicad/symbols"),
)
_ENV_VARS = ("KICAD10_SYMBOL_DIR", "KICAD9_SYMBOL_DIR", "KICAD_SYMBOL_DIR")


def default_symbol_dirs(env: Mapping[str, str] = os.environ) -> list[Path]:
    """Where KiCad's symbol libraries are: the first ``KICAD*_SYMBOL_DIR`` set, else the install dir."""
    for var in _ENV_VARS:
        if env.get(var):
            return [Path(env[var])]
    return [d for d in _SYSTEM_DIRS if d.is_dir()][:1]


class SymbolDirs:
    """A :class:`~kicad_skill.domain.schematic.symbols.SymbolSource` reading ``<dir>/<Library>.kicad_sym``.

    The first directory holding the file wins.
    """

    def __init__(self, dirs: Sequence[Path]) -> None:
        self.dirs = list(dirs)

    def library_text(self, library: str) -> str:
        """The text of ``<dir>/<library>.kicad_sym``.

        Raises:
            LookupError: no directory holds that file.
        """
        name = f"{library}.kicad_sym"
        path = next((d / name for d in self.dirs if (d / name).is_file()), None)
        if path is None:
            raise LookupError(f"symbol library {library!r} not found in {[str(d) for d in self.dirs]}")
        return read_text(path)


class SymbolLibrary(symbols.SymbolLibrary):
    """Loads symbols by ``Library:Name`` from ``<dir>/<Library>.kicad_sym``, parsing each file once.

    Args:
        dirs: the library directories; by default :func:`default_symbol_dirs`.
    """

    def __init__(self, dirs: Sequence[Path] | None = None) -> None:
        self.dirs = list(dirs) if dirs is not None else default_symbol_dirs()
        super().__init__(SymbolDirs(self.dirs))
