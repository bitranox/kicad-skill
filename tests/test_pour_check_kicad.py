"""The pour check against KiCad: a ground whose pours only a track joins is split; overlapping pours are one piece."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.pour_check import PourCheckData, check_pours
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import ZoneShape, insert_items, zone_item

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

#: R1 (10, 10), R2 (25, 22), R3 (10, 34), R4 (40, 40); pad 2 sits 10.16 mm right of pad 1.
NETS = {
    ("R1", "1"): "GND",
    ("R1", "2"): "A",
    ("R2", "1"): "B",
    ("R2", "2"): "C",
    ("R3", "1"): "GND",
    ("R3", "2"): "D",
    ("R4", "1"): "E",
    ("R4", "2"): "GND",
}


def _track(start: tuple[float, float], end: tuple[float, float], layer: str, uuid: str) -> str:
    return (
        f'(segment (start {start[0]} {start[1]}) (end {end[0]} {end[1]}) (width 0.4) (layer "{layer}") '
        f'(net "GND") (uuid "{uuid}"))'
    )


#: R1.1 to R4.2: B.Cu to a via, F.Cu on to R4.2; R3.1 to R1.1 on B.Cu, outside both pours.
TRACKS = [
    _track((10, 10), (10, 4), "B.Cu", "t1"),
    _track((10, 4), (30, 4), "B.Cu", "t2"),
    '(via (at 30 4) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "GND") (uuid "v1"))',
    _track((30, 4), (55, 4), "F.Cu", "t3"),
    _track((55, 4), (55, 40), "F.Cu", "t4"),
    _track((55, 40), (50.16, 40), "F.Cu", "t5"),
    _track((10, 34), (4, 34), "B.Cu", "t6"),
    _track((4, 34), (4, 10), "B.Cu", "t7"),
    _track((4, 10), (10, 10), "B.Cu", "t8"),
]


def _board(tmp_path: Path, first: Box, second: Box) -> Path:
    board = ring_board(tmp_path / "pours.kicad_pcb", nets=NETS)
    zones = [
        zone_item("GND", "F.Cu", ZoneShape(first.polygon()), name="pour one"),
        zone_item("GND", "F.Cu", ZoneShape(second.polygon()), name="pour two"),
    ]
    text = insert_items(board.read_text(encoding="utf-8"), zones)
    board.write_text(text.rstrip().removesuffix(")") + "\n" + "\n".join(TRACKS) + "\n)\n", encoding="utf-8")
    return board


@pytest.fixture
def split(tmp_path: Path) -> Path:
    return _board(tmp_path, Box(3, 3, 16, 16), Box(45, 34, 57, 46))


@pytest.fixture
def joined(tmp_path: Path) -> Path:
    return _board(tmp_path, Box(3, 3, 47, 16), Box(45, 3, 57, 46))


def test_the_fixture_is_connected_with_its_tracks(split: Path, joined: Path) -> None:
    for board in (split, joined):
        assert drc(board, schematic_parity=False, refill_zones=True).unconnected_items == ()


def test_two_pours_only_a_track_joins_are_a_split_and_a_pad_reached_by_track_is_listed_apart(split: Path) -> None:
    before = split.read_bytes()
    outcome = check_pours(split)
    data = outcome.data
    assert isinstance(data, PourCheckData)
    assert outcome.answer is Answer.NO
    assert (len(data.splits), data.dangling_vias_removed, data.tracks_removed) == (1, 1, len(TRACKS) - 1)
    assert [n.net for n in data.nets] == ["GND"]
    assert data.nets[0].outside_pour == ["R3.1"]
    assert split.read_bytes() == before  # read-only: the check works on a copy


def test_overlapping_pours_are_one_piece(joined: Path) -> None:
    outcome = check_pours(joined)
    data = outcome.data
    assert isinstance(data, PourCheckData)
    assert outcome.answer is Answer.YES
    assert data.splits == []
    assert data.nets[0].outside_pour == ["R3.1"]
