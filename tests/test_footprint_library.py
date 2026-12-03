"""Writing a project footprint library and the table KiCad finds it through."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

from kicad_skill.domain.sexpr import loads
from kicad_skill.footprint import Footprint, fp_lib_table, write_footprint, write_fp_lib_table

if TYPE_CHECKING:
    from pathlib import Path


def test_a_footprint_is_written_into_the_library_under_its_name(small: Footprint, tmp_path: Path) -> None:
    path = write_footprint(small, tmp_path / "proj.pretty")
    assert path == tmp_path / "proj.pretty" / "Small_TabDown.kicad_mod"
    assert Footprint.load(path).name == "Small_TabDown"


def test_writing_an_unchanged_footprint_again_leaves_the_file_byte_identical(small: Footprint, tmp_path: Path) -> None:
    path = write_footprint(small, tmp_path / "proj.pretty")
    before = path.read_bytes()
    write_footprint(Footprint.parse(small.text()), tmp_path / "proj.pretty")
    assert path.read_bytes() == before


def test_a_library_folder_without_the_pretty_suffix_is_refused(small: Footprint, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"must end in \.pretty"):
        write_footprint(small, tmp_path / "proj")


def test_the_table_names_each_library_with_its_folder() -> None:
    table: Any = loads(fp_lib_table({"my_parts": "${KIPRJMOD}/../../blocks/my_parts.pretty"}))
    assert str(table[0]) == "fp_lib_table"
    lib = {str(item[0]): item[1] for item in table[2][1:]}
    assert lib == {
        "name": "my_parts",
        "type": "KiCad",
        "uri": "${KIPRJMOD}/../../blocks/my_parts.pretty",
        "options": "",
        "descr": "",
    }


def test_the_table_is_written_and_an_unchanged_table_left_untouched(tmp_path: Path) -> None:
    libraries = {"my_parts": "${KIPRJMOD}/blocks/my_parts.pretty"}
    path = write_fp_lib_table(libraries, tmp_path / "fp-lib-table")
    assert path.read_text(encoding="utf-8") == fp_lib_table(libraries)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    write_fp_lib_table(libraries, path)
    assert path.stat().st_mtime_ns == 1_000_000_000
    write_fp_lib_table({"other": "${KIPRJMOD}/other.pretty"}, path)
    assert path.stat().st_mtime_ns != 1_000_000_000
