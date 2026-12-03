"""KiCad's installed symbol and footprint library folders on this machine.

Which variables and install folders count is decided in :mod:`kicad_skill.domain.kicad_install`;
here a folder a KiCad variable names is taken as set, an install folder only when it exists.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from kicad_skill.domain.kicad_install import LibraryKind, configured_library_dir, install_library_dirs

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["default_footprint_dirs", "default_symbol_dirs", "library_dirs"]


def library_dirs(kind: LibraryKind, env: Mapping[str, str] = os.environ, platform: str = sys.platform) -> list[Path]:
    """The folder ``kind`` libraries are in: a set KiCad variable, else the first install folder that exists.

    Returns:
        One folder, or none when no variable is set and no install folder exists.
    """
    configured = configured_library_dir(kind, env, platform)
    if configured is not None:
        return [Path(configured)]
    return [Path(d) for d in install_library_dirs(kind, env, platform) if Path(d).is_dir()][:1]


def default_symbol_dirs(env: Mapping[str, str] = os.environ) -> list[Path]:
    """Where KiCad's symbol libraries are: the first ``KICAD*_SYMBOL_DIR`` set, else the install's folder."""
    return library_dirs(LibraryKind.SYMBOLS, env)


def default_footprint_dirs(env: Mapping[str, str] = os.environ) -> list[Path]:
    """Where KiCad's footprint libraries are: the first ``KICAD*_FOOTPRINT_DIR`` set, else the install's folder."""
    return library_dirs(LibraryKind.FOOTPRINTS, env)
