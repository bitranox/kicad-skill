"""Paths a caller passes, checked before anything runs: resolved, present, and of the expected kind.

The CLI and the MCP server both take paths from outside (a shell, an MCP client), so neither may
hand kicad-cli a file that is not the KiCad file the operation expects.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["InputError", "existing_file", "output_file"]


class InputError(ValueError):
    """A path the caller passed is missing or not the kind of file the operation needs."""


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def existing_file(path: str | Path, *, suffixes: tuple[str, ...], role: str) -> Path:
    """``path`` resolved, refused unless it ends in one of ``suffixes`` and is an existing file.

    Args:
        path: what the caller passed.
        suffixes: the accepted file kinds, such as ``(".kicad_sch",)``.
        role: what the file is for, used in the refusal (``schematic``, ``board``).

    Raises:
        InputError: the suffix is not one of ``suffixes``, or no such file exists.

    Example:
        >>> existing_file("notes.txt", suffixes=(".kicad_pcb",), role="board")
        Traceback (most recent call last):
        ...
        kicad_skill.adapters.operations.inputs.InputError: board must be a .kicad_pcb file, got notes.txt
    """
    resolved = _resolved(path)
    if resolved.suffix not in suffixes:
        raise InputError(f"{role} must be a {' or '.join(suffixes)} file, got {resolved.name}")
    if not resolved.is_file():
        raise InputError(f"{role} {resolved} does not exist")
    return resolved


def output_file(path: str | Path, *, role: str) -> Path:
    """``path`` resolved as a file to write; its folder must exist and it must not be a folder.

    Raises:
        InputError: the folder does not exist, or the path is a folder.
    """
    resolved = _resolved(path)
    if resolved.is_dir():
        raise InputError(f"{role} {resolved} is a folder, not a file")
    if not resolved.parent.is_dir():
        raise InputError(f"{role} {resolved}: folder {resolved.parent} does not exist")
    return resolved
