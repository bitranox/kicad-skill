"""Write a generated file only when its text changes, so an unchanged file keeps its bytes and mtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["read_text", "write_if_changed"]


def read_text(path: Path) -> str:
    """The text of ``path``, read as UTF-8."""
    return path.read_text(encoding="utf-8")


def write_if_changed(path: Path, text: str) -> Path:
    """Write ``text`` to ``path`` unless the file already holds exactly that text; returns ``path``.

    Leaving an unchanged file alone keeps its mtime, so tools that rebuild on a newer file
    (KiCad's library cache, make) see no change.
    """
    if not (path.is_file() and read_text(path) == text):
        path.write_text(text, encoding="utf-8")
    return path
