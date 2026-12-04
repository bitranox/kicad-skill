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


def write_footprint(fp: footprint.Footprint, library: Path, *, force: bool = False) -> Path:
    """Write ``fp`` as ``<library>/<name>.kicad_mod`` through the write guard; an unchanged file is left untouched.

    Args:
        fp: the footprint.
        library: the ``.pretty`` folder, made when missing.
        force: overwrite a tracked file with uncommitted changes (a ``.bak`` keeps them); a KiCad
            lock refuses the write whatever ``force`` says. Outside git a ``.bak`` is written first.

    Raises:
        ValueError: ``library`` does not end in ``.pretty``.
        WriteRefusedError: the guard refused; nothing was written.
    """
    if library.suffix != ".pretty":
        raise ValueError(f"a KiCad footprint library folder must end in .pretty: {library}")
    library.mkdir(parents=True, exist_ok=True)
    return write_if_changed(library / f"{fp.name}.kicad_mod", fp.text(), force=force)


def write_fp_lib_table(libraries: Mapping[str, str], path: Path, *, force: bool = False) -> Path:
    """Write a project ``fp-lib-table`` naming each library (nickname -> folder) to ``path``, through the write guard.

    An unchanged file is left untouched. The project's KiCad lock refuses the write; ``force``
    overwrites a tracked table with uncommitted changes (a ``.bak`` keeps them).

    Raises:
        WriteRefusedError: the guard refused; nothing was written.
    """
    return write_if_changed(path, fp_lib_table(libraries), force=force)
