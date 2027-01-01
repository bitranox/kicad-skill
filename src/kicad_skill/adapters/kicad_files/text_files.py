"""Read a generated file's text, and write it through the write guard only when it changes.

An unchanged file keeps its bytes and mtime without asking the guard, so tools that rebuild on a
newer file (KiCad's library cache, make) see no change, and an unchanged file open in KiCad is no
refusal.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.guarded_write import guarded_write

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["decoded_text", "project_text", "read_text", "write_if_changed"]


def read_text(path: Path) -> str:
    """The text of ``path``, read as UTF-8."""
    return path.read_text(encoding="utf-8")


def project_text(board: Path) -> str | None:
    """The text of the ``.kicad_pro`` beside ``board``, ``None`` without one; bytes that are no UTF-8 are replaced.

    For a reader of the rules in it, which takes an unreadable project for one that sets nothing.
    """
    project = board.with_suffix(".kicad_pro")
    return project.read_text(encoding="utf-8", errors="replace") if project.is_file() else None


def decoded_text(data: bytes) -> str:
    r"""The text :func:`read_text` gives for a file holding ``data``: UTF-8, every line end read as ``\n``.

    For a caller that also needs the bytes themselves, to tell later whether the file still holds them.

    Example:
        >>> decoded_text(b"(kicad_pcb\r\n)\r\n")
        '(kicad_pcb\n)\n'
    """
    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") as stream:
        return stream.read()


def write_if_changed(path: Path, text: str, *, force: bool = False) -> Path:
    """Write ``text`` (UTF-8) to ``path`` through the write guard unless the file already holds it; returns ``path``.

    Args:
        path: the file to write.
        text: its new content.
        force: overwrite a tracked file with uncommitted changes (a ``.bak`` keeps them). A KiCad
            lock refuses the write whatever ``force`` says.

    Raises:
        WriteRefusedError: the guard refused (KiCad has the file or its project open, or the file
            has uncommitted changes and ``force`` is not set); nothing was written.
    """
    data = text.encode("utf-8")
    if path.is_file() and path.read_bytes() == data:
        return path
    guarded_write(path, data, force=force)
    return path
