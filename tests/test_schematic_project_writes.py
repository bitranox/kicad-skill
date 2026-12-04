"""Writing a sheet or a design also writes the label offset ratio into the project file beside it."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from kicad_fixtures import divider_netlist, needs_library
from test_schematic_hierarchy import draw_design
from test_schematic_sheet import draw_divider

from kicad_skill.schematic import Schematic, Sheet

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.schematic import SymbolLibrary

pytestmark = needs_library


def _ratio(text: str) -> object:
    return json.loads(text)["schematic"]["drawing"]["text_offset_ratio"]


def test_writing_a_sheet_writes_its_project_beside_it(library: SymbolLibrary, tmp_path: Path) -> None:
    sheet = Sheet(divider_netlist(), library)
    draw_divider(sheet)
    assert sheet.write(tmp_path / "demo.kicad_sch") == tmp_path / "demo.kicad_sch"
    assert _ratio((tmp_path / "demo.kicad_pro").read_text(encoding="utf-8")) == 0.5


def test_writing_a_design_sets_the_ratio_in_the_board_s_project_and_keeps_the_rest(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    pro = tmp_path / "top.kicad_pro"
    pro.write_text(json.dumps({"board": {"layers": 2}}, indent=2) + "\n", encoding="utf-8")
    design = Schematic(divider_netlist(), library, project="top")
    draw_design(design)
    paths = design.write(tmp_path / "top.kicad_sch")
    assert pro not in paths  # the returned files are the design's sheets
    data = json.loads(pro.read_text(encoding="utf-8"))
    assert data["board"] == {"layers": 2}
    assert data["schematic"]["drawing"]["text_offset_ratio"] == 0.5


def test_a_project_already_at_the_ratio_is_left_untouched(library: SymbolLibrary, tmp_path: Path) -> None:
    sheet = Sheet(divider_netlist(), library)
    draw_divider(sheet)
    sheet.write(tmp_path / "same.kicad_sch")
    pro = tmp_path / "same.kicad_pro"
    os.utime(pro, ns=(1_000_000_000, 1_000_000_000))
    sheet.write(tmp_path / "same.kicad_sch")
    assert pro.stat().st_mtime_ns == 1_000_000_000
    assert not (tmp_path / "same.kicad_pro.bak").exists()
