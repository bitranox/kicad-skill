"""KiCad 11 removes the pcbnew Python module, so nothing the package ships may name it."""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def files_naming_pcbnew(root: Path) -> tuple[int, list[str]]:
    """How many files under ``root`` were read, and which of them contain the word, in any case."""
    files = [path for path in root.rglob("*") if path.is_file() and "__pycache__" not in path.parts]
    hits = [path.relative_to(root).as_posix() for path in files if b"pcbnew" in path.read_bytes().lower()]
    return len(files), sorted(hits)


def test_no_file_under_src_names_pcbnew() -> None:
    scanned, hits = files_naming_pcbnew(SRC)
    assert scanned > 0, f"nothing found under {SRC}"
    assert hits == []


def test_the_scan_finds_the_word_where_it_is(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "clean.py").write_text("import os\n", encoding="utf-8")
    (tmp_path / "pkg" / "uses.py").write_text("import PcbNew\n", encoding="utf-8")
    assert files_naming_pcbnew(tmp_path) == (2, ["pkg/uses.py"])
