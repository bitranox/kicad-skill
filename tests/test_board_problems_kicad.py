"""The problem list against KiCad: ground pads the real fill cannot reach, and a signal with no track, named by place.

R1's ground pad sits in the only pour; R3's and R4's ground pads have none, and net S joins R2.2 to R4.1 with no
track. KiCad's own DRC reports the ground gaps as unconnected items too; the list names each gap once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, ring_board
from role_fixtures import board, netlist_file, pad, part

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.board_problems import ProblemsData, list_board_problems
from kicad_skill.adapters.operations.place_auto import with_ground_outlines
from kicad_skill.adapters.operations.routing_inputs import RoleFilesInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.zones import ZoneShape, insert_items, zone_item
from kicad_skill.domain.routing.judge import traced_grounds

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

#: R1 (10, 10), R2 (25, 22), R3 (10, 34), R4 (40, 40); pad 2 sits 10.16 mm right of pad 1.
NETS = {
    ("R1", "1"): "GND",
    ("R1", "2"): "A",
    ("R2", "1"): "B",
    ("R2", "2"): "S",
    ("R3", "1"): "GND",
    ("R3", "2"): "D",
    ("R4", "1"): "S",
    ("R4", "2"): "GND",
}


def _board(tmp_path: Path) -> Path:
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    pour = zone_item("GND", "F.Cu", ZoneShape(Box(3, 3, 16, 16).polygon()), name="pour")
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [pour]), encoding="utf-8")
    return board


def test_every_gap_is_named_once_at_its_place_and_the_board_is_not_written(tmp_path: Path) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    outcome = list_board_problems(board)
    assert isinstance(outcome.data, ProblemsData)
    found = [(p.source, p.kind, p.at, p.items) for p in outcome.data.problems if p.severity == "error"]
    assert sorted(found) == [
        ("drc", "unconnected", (35.16, 22.0), ["R2", "R2.2", "R4", "R4.1"]),
        ("ground", "cut-off-ground-pad", (10.0, 34.0), ["R3", "R3.1"]),
        ("ground", "cut-off-ground-pad", (50.16, 40.0), ["R4", "R4.2"]),
    ]
    assert (outcome.answer.value, outcome.data.errors) == ("no", 3)
    assert board.read_bytes() == before
    assert len(drc(board, schematic_parity=False, refill_zones=True).unconnected_items) > 1, (
        "KiCad must report the ground gaps as unconnected items too, or the folding was never exercised"
    )


def test_the_netlist_puts_parts_in_its_blocks_for_the_lint(tmp_path: Path) -> None:
    """Its sheet paths put all four parts in one block, which the lint warns is spread over the board."""
    board = _board(tmp_path)
    net = netlist_file(tmp_path / "p.net", dict.fromkeys(("R1", "R2", "R3", "R4"), "ring"))
    plain, given = (
        list_board_problems(board).data,
        list_board_problems(board, files=RoleFilesInput(netlist=str(net))).data,
    )
    assert isinstance(plain, ProblemsData)
    assert isinstance(given, ProblemsData)
    assert given.warnings == plain.warnings + 1


def _wall_board() -> str:
    """GNDB parts stacked edge to edge at x 25 wall GNDA's two parts apart, so GNDB's outline leaves one out.

    GNDA has the most ground pads (12 against 9), so with no power entry named it pours over the rest and GNDB is
    traced.
    """
    wall = [
        part(f"R{k + 1}", 25, y, pad("1", -1, 0, f"R{k + 1}_A"), pad("2", 1, 0, "GNDB"))
        for k, y in enumerate((1, 6, 11, 16, 21, 26, 31, 34, 39))
    ]
    digital = [
        part(f"D{k}", x, 20, pad("1", -1, 0, f"D{k}_A"), *(pad(str(n + 2), 1, n - 2.5, "GNDA") for n in range(6)))
        for k, x in ((1, 8), (2, 42))
    ]
    return board(*wall, *digital)


def _outside(tmp_path: Path, text: str) -> list[tuple[str, ...]]:
    tmp_path.mkdir()
    path = tmp_path / "w.kicad_pcb"
    path.write_text(text, encoding="utf-8")
    outcome = list_board_problems(path)
    assert isinstance(outcome.data, ProblemsData)
    return [tuple(p.items) for p in outcome.data.problems if p.kind == "outside-pour"]


def test_a_part_outside_its_pour_is_named_also_when_the_board_carries_its_traced_outline(tmp_path: Path) -> None:
    """place-auto draws the traced ground as `place` zones; the check traces it again rather than taking them."""
    text = _wall_board()
    geo = read_board(text)
    roles = derive_roles(geo)
    assert traced_grounds(geo, roles) == ("GNDB",)  # the fixture's premise
    bare = _outside(tmp_path / "bare", text)
    assert bare  # the wall leaves a part out
    placed, _ = with_ground_outlines(text, ("GNDB",), frozenset(roles.grounds))
    assert placed.count('"kicad_skill:place GNDB"') >= 2
    assert _outside(tmp_path / "placed", placed) == bare
