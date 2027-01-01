"""The blocks a move tore, each routed on its cut-out of the board the moves left (:func:`route_blocks_again`).

The two-block board of :mod:`routed_block_fixtures`. The router and KiCad are stand-ins.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, FakeKicad, FakeRouter, grouped_part, ident, is_cut_out, open_link
from role_fixtures import pad
from routed_block_fixtures import LEFT, group, routed_blocks_board, track

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.block_route import BlockTools, FaultKind
from kicad_skill.adapters.operations.blocks_again import route_blocks_again
from kicad_skill.domain.check.report import DrcReport
from kicad_skill.domain.pcb.block_moves import MoveRules, move_on_board
from kicad_skill.domain.pcb.board_groups import block_groups
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.blocks_again import RoutedAgain
    from kicad_skill.domain.pcb.block_moves import MovedBoard

pytestmark = pytest.mark.os_agnostic

_R2 = PartMove("R2", shift=(0, 2))
_R4 = PartMove("R4", shift=(0, 2))


@dataclass
class _Run:
    """A board file after ``moves``, and what the stand-ins were asked when its torn blocks were routed again."""

    folder: Path
    router: FakeRouter = field(default_factory=FakeRouter)
    kicad: FakeKicad = field(default_factory=FakeKicad)
    order: OrderRequest = field(default_factory=lambda: OrderRequest(given=GivenRoles(blocks=BLOCKS)))
    project: str = "{}"

    def __call__(self, text: str, *moves: PartMove) -> tuple[MovedBoard, RoutedAgain]:
        pcb = self.folder / "b.kicad_pcb"
        pcb.write_text(text, encoding="utf-8")
        pcb.with_suffix(".kicad_pro").write_text(self.project, encoding="utf-8")
        moved = move_on_board(text, moves, MoveRules({}, BLOCKS, (), ("GND",), via_gap=0.2))
        roles = self.order.roles(read_board(text))
        tools = BlockTools(router=self.router, refill=self.kicad)
        return moved, route_blocks_again(pcb, moved, roles, order=self.order, tools=tools)

    def nets(self) -> list[list[str]]:
        """The nets of each router run, in order."""
        return [nets for nets, _, _ in self.router.seen]


@pytest.fixture
def run(tmp_path: Path) -> _Run:
    return _Run(tmp_path)


def _uuids(text: str) -> set[str]:
    return {item.uuid for item in copper_items(text)}


def test_a_torn_block_gets_new_locked_copper_in_a_group_of_its_name_and_the_other_block_stays(run: _Run) -> None:
    board = routed_blocks_board()
    moved, again = run(board, _R2)
    assert set(moved.again) == {"left"}, "the premise"
    assert run.nets() == [["A"]], "the block's own net on its cut-out, and no other run"
    assert is_cut_out(run.router.seen[0][2])
    (data,) = again.blocks
    assert (data.name, data.nets, data.tracks, data.faults, data.written) == ("left", ["A"], 1, [], False)
    left, right = sorted(block_groups(again.text, BLOCKS).blocks, key=lambda block: block.block)
    assert (left.block, set(left.footprints), left.copper) == ("left", {"R1", "R2"}, (ident("A"),))
    assert (right.block, right.copper) == ("right", (ident("b"),))
    assert {item.uuid for item in copper_items(again.text) if item.locked} == {ident("A"), ident("b")}
    assert not _uuids(again.text) & set(LEFT)
    for name in ("R3", "R4", "b", "group-right"):
        old, new = ([line for line in text.splitlines() if ident(name) in line] for text in (board, again.text))
        assert old and new == old, "byte for byte"
    assert (again.failed, again.faulty) == ("", "")


def test_without_a_torn_block_the_board_is_as_the_moves_left_it_and_kicad_is_not_asked(run: _Run) -> None:
    moved, again = run(routed_blocks_board(grouped_part("R5", 25, 30)), PartMove("R5", shift=(1, 0)))
    assert (moved.again, again.text, again.blocks) == ({}, moved.text, ())
    assert (run.router.seen, run.kicad.checked) == ([], [])


def test_the_cut_out_has_no_loose_copper_of_the_blocks_net_but_what_the_user_locked(run: _Run) -> None:
    loose, kept = track("loose", "A", (9, 11), (9, 12)), track("kept", "A", (9.5, 11), (9.5, 12), locked=True)
    moved, _ = run(routed_blocks_board(loose, kept), _R2)
    cut = run.router.seen[0][2]
    assert ident("loose") not in cut
    (obstacle,) = [item for item in copper_items(cut) if item.uuid == ident("kept")]
    assert (obstacle.net, obstacle.locked) == ("", True), "an obstacle on no net"
    assert moved.left == ("A",)


def test_two_torn_blocks_are_routed_by_name_the_second_beside_the_copper_of_the_first(run: _Run) -> None:
    text = routed_blocks_board()
    left, right = group("left", *LEFT), group("right", ident("b"))
    text = text.replace(left, "@").replace(right, left).replace("@", right)
    moved, again = run(text, _R2, _R4)
    assert list(moved.again) == ["right", "left"], "the premise: the file has them the other way round"
    assert run.nets() == [["A"], ["B"]]
    assert [data.name for data in again.blocks] == ["left", "right"]
    assert _uuids(again.text) == {ident("A"), ident("B")}
    assert [block.block for block in block_groups(again.text, BLOCKS).blocks] == ["left", "right"]


def test_the_requests_rules_the_projects_margin_and_the_heat_parts_cooling_reach_the_cut_out(tmp_path: Path) -> None:
    plain, given = _Run(tmp_path), _Run(tmp_path)
    given.project = '{"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 2.0}}}}'
    given.order = OrderRequest(
        rules=RouteRules(track_width=0.41), given=GivenRoles(blocks=BLOCKS, heat_sources=frozenset({"R1"}))
    )
    (small,) = plain(routed_blocks_board(), _R2)[1].blocks
    (wide,) = given(routed_blocks_board(), _R2)[1].blocks
    assert small.area_mm2 is not None and wide.area_mm2 is not None and wide.area_mm2 > small.area_mm2 + 10
    assert "0.41" in given.router.runs[0] and "0.41" not in plain.router.runs[0]
    assert "kicad_skill:cooling" in given.router.seen[0][2] and "cooling" not in plain.router.seen[0][2]


def test_two_grounds_without_a_zone_are_refused_as_route_blocks_refuses_them(run: _Run) -> None:
    ground = grouped_part("R5", 25, 30, pad("1", -1, 0, "AGND"), pad("2", 1, 0, "AGND"))
    with pytest.raises(InputError, match="ground nets AGND, GND have no zone"):
        run(routed_blocks_board(ground), _R2)
    assert run.router.seen == []


def test_a_block_the_router_gives_nothing_for_is_told_and_the_next_one_is_routed(run: _Run) -> None:
    run.router = FakeRouter(fails=frozenset({"A"}))
    _, again = run(routed_blocks_board(), _R2, _R4)
    left, right = again.blocks
    assert ([fault.kind for fault in left.faults], right.faults) == ([FaultKind.ROUTER_FAILED], [])
    assert again.failed == f"block left could not be routed again: {left.faults[0].message}"
    assert again.faulty == ""
    assert [block.block for block in block_groups(again.text, BLOCKS).blocks] == ["right"]


def _open_on_the_cut_outs(text: str) -> DrcReport:
    return DrcReport(unconnected_items=(open_link("A"), open_link("B")) if is_cut_out(text) else ())


def test_a_block_with_another_fault_is_on_the_board_and_each_such_block_is_told(run: _Run) -> None:
    run.kicad = FakeKicad(judge=_open_on_the_cut_outs)
    _, again = run(routed_blocks_board(), _R2, _R4)
    assert again.failed == ""
    assert again.faulty == (
        "block left was routed again with a fault: not connected inside the block: A; "
        "block right was routed again with a fault: not connected inside the block: B"
    )
    assert _uuids(again.text) == {ident("A"), ident("B")}


def test_a_torn_block_with_no_net_to_route_has_failed_and_its_name_stays_on_one_line(run: _Run) -> None:
    text = routed_blocks_board().replace('(net "A")', '(net "A1")', 1)
    text = text.replace('"block:left"', '"block:le\\nft"')
    moved, again = run(text, _R2)
    assert set(moved.again) == {"le\nft"}, "the premise"
    (data,) = again.blocks
    assert ([fault.kind for fault in data.faults], run.router.seen) == ([FaultKind.NOT_GROUPED], [])
    assert again.failed == "block le\\nft could not be routed again: no net has two pads inside it"
