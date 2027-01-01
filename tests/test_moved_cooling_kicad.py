"""The cooling copper of a moved heat part as ``reroute_part`` lays it: refilled by KiCad, the router a stand-in."""

from __future__ import annotations

import json
import math
from itertools import combinations
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from cooled_board_fixtures import RULES, overlapping, via_where_the_next_ones_go
from krt_fixtures import fake_build

from kicad_skill.adapters.operations.route_order import PartReroute, reroute_part
from kicad_skill.domain.pcb.block_moves import move_on_board
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.os_posix, *needs_cli_and_footprints]


def test_the_reroute_of_a_moved_heat_part_drills_no_thermal_via_into_a_standing_one(tmp_path: Path) -> None:
    moved = move_on_board(via_where_the_next_ones_go(), [PartMove("Q1", shift=(0, 9))], RULES)
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(moved.text, encoding="utf-8")
    part = PartReroute("Q1", OrderRequest(), force=True, keep_partial=True, cooled=moved.cooled)
    reroute_part(pcb, part, settings=fake_build(tmp_path / "cache"))
    text = pcb.read_text(encoding="utf-8")
    assert "kicad_skill:cooling Q1" in text
    assert len(read_board(text).vias) > len(read_board(moved.text).vias)
    assert overlapping(text) == []


def test_the_thermal_vias_of_a_moved_heat_part_keep_the_projects_hole_distance_to_standing_vias(tmp_path: Path) -> None:
    moved = move_on_board(via_where_the_next_ones_go(), [PartMove("Q1", shift=(0, 9))], RULES)
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(moved.text, encoding="utf-8")
    rules = {"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.7}}}}
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
    part = PartReroute("Q1", OrderRequest(), force=True, keep_partial=True, cooled=moved.cooled)
    reroute_part(pcb, part, settings=fake_build(tmp_path / "cache"))
    vias = read_board(pcb.read_text(encoding="utf-8")).vias
    assert len(vias) > len(read_board(moved.text).vias)
    walls = [
        math.dist((a.position.x, a.position.y), (b.position.x, b.position.y)) - (a.drill + b.drill) / 2
        for a, b in combinations(vias, 2)
    ]
    assert min(walls) >= 0.7 - 1e-6
