"""A symbol library that reads KiCad's installed ``.kicad_sym`` files.

Where those files are is :func:`kicad_skill.adapters.kicad_files.library_dirs.default_symbol_dirs`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.library_dirs import default_symbol_dirs
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.domain.schematic import symbols

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

__all__ = ["SymbolDirs", "SymbolLibrary"]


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
