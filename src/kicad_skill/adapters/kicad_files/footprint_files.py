"""Footprint files: read a ``.kicad_mod``, write one into a ``.pretty`` library, write the ``fp-lib-table``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.text_files import read_text, write_if_changed
from kicad_skill.domain.footprint import footprint
from kicad_skill.domain.footprint.library import fp_lib_table

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

__all__ = ["Footprint", "write_footprint", "write_fp_lib_table"]


class Footprint(footprint.Footprint):
    """One footprint, edited in place; :meth:`load` reads it from a ``.kicad_mod`` file."""

    @classmethod
    def load(cls, path: Path) -> Footprint:
        """The footprint in the ``.kicad_mod`` file ``path``.

        Raises:
            FootprintError: the file does not hold a footprint.
        """
        return cls.parse(read_text(path))


def write_footprint(fp: footprint.Footprint, library: Path) -> Path:
    """Write ``fp`` as ``<library>/<name>.kicad_mod``; an unchanged file is left untouched (its mtime too).

    Raises:
        ValueError: ``library`` does not end in ``.pretty``.
    """
    if library.suffix != ".pretty":
        raise ValueError(f"a KiCad footprint library folder must end in .pretty: {library}")
    library.mkdir(parents=True, exist_ok=True)
    return write_if_changed(library / f"{fp.name}.kicad_mod", fp.text())


def write_fp_lib_table(libraries: Mapping[str, str], path: Path) -> Path:
    """Write a project ``fp-lib-table`` naming each library (nickname -> folder) to ``path``.

    An unchanged file is left untouched.
    """
    return write_if_changed(path, fp_lib_table(libraries))
