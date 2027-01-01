"""A move on a board ``board redraw-tracks`` drew, and that command and ``ground-vias`` on a board after a move.

Each alone is tested in its own file. Here one reads what the other wrote: arcs, widened tracks with a neck in them,
and a routed block that a move carried or had routed again.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident
from kicad_fixtures import needs_kicad_cli
from krt_fixtures import fake_build
from moves_bench import MovesBench, members, moves_bench
from redraw_fixtures import StandIn, part, track, written
from routed_block_fixtures import LEFT, group, outlined_blocks_board, via
from test_pcb_ground_lattice import rect, zone

from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.ground_vias import GroundViasData, GroundViasInput, place_ground_vias
from kicad_skill.adapters.operations.redraw_tracks import RedrawData, RedrawInput, redraw_board_tracks
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.redraw_keep import KeepReason
from kicad_skill.domain.routing.kept_widths import stood_widths
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [*needs_kicad_cli, pytest.mark.os_posix]

# --- a move on a redrawn board

#: Ground pads that join the pours, a net A across the board, and two pads of B that A has to pass between.
_JOINT = part("J9", "GND", (5, 20), size=(1.6, 1.6), plated=True)
_NETS = (
    part("R1", "A", (10, 10)),
    part("R2", "A", (40, 10)),
    track("A", (10, 10), (10, 14), (40, 14), (40, 10)),
    part("R5", "B", (25, 8.7)),
    part("R6", "B", (25, 11.3)),
    track("B", (25, 8.7), (28, 8.7), (28, 11.3), (25, 11.3)),
    part("R7", "C", (10, 30)),
    part("R8", "C", (40, 30)),
    track("C", (10, 30), (40, 30)),
)
#: A straight through the gap of 1.6 mm between them, B round its end; the bends of B are rounded afterwards.
_ENGINE = """
def widest(nets, number):
    return [1.1, 0.4, 0.4]

def draw(nets, number):
    (ax, ay), (bx, by) = groups(nets[1])
    round_it = [(ax, ay), (ax, ay - 3), (ax + 18, ay - 3), (ax + 18, by + 3), (bx, by + 3), (bx, by)]
    return [straight(nets[0]), way((0, round_it)), straight(nets[2])], []
"""


def _redrawn(folder: Path) -> Path:
    """A board the command drew: A 2 mm wide with a neck of 1.1 mm in it, B with four arcs."""
    pcb = written(folder, _JOINT, *_NETS)
    data = redraw_board_tracks(
        pcb, RedrawInput(widths={"A": 2.0}), settings=StandIn(folder / "engine", pcb, _ENGINE).settings
    ).data
    assert isinstance(data, RedrawData) and data.write is not None, "the premise: written"
    (told,) = [one for one in data.widths if one.net == "A"]
    assert (told.reached, [neck.width for neck in told.necks], data.arcs) == (2.0, [1.1], 4), "the premise"
    return pcb


def _moved(pcb: Path, folder: Path, *moves: PartMove) -> tuple[Outcome, MovesData]:
    request = MovesRequest(moves=moves, order=OrderRequest(), keep=Keep.ALWAYS)
    outcome = apply_board_moves(pcb, request, settings=fake_build(folder / "router"), force=True)
    assert isinstance(outcome.data, MovesData), outcome.data
    return outcome, outcome.data


def _widths_told(outcome: Outcome) -> list[str]:
    return [f"{one.what}: {one.reason}" for one in outcome.skipped if one.what.startswith("width of net ")]


def test_a_net_with_a_neck_or_with_arcs_counts_as_wide_as_it_was_drawn(tmp_path: Path) -> None:
    board = read_board(_redrawn(tmp_path).read_text(encoding="utf-8"))
    arcs = tuple(one for one in board.tracks if one.net == "B" and one.mid is not None)
    assert stood_widths(replace(board, tracks=arcs), NetClearances()).tracks == {"B": 0.4}
    widths = {one.width for one in board.tracks if one.net == "A"}
    assert min(widths) == 1.1 and max(widths) == 2.0
    assert dict(stood_widths(board, NetClearances()).tracks) == {"A": 2.0, "B": 0.4, "C": 0.4}


def test_a_part_moved_on_a_redrawn_board_has_its_net_routed_as_wide_and_the_others_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcb = _redrawn(tmp_path)
    before = read_board(pcb.read_text(encoding="utf-8")).tracks
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"A": [(10, 12, 20, 14), (20, 14, 40, 10)]}))
    outcome, data = _moved(pcb, tmp_path, PartMove("R1", shift=(0, 2)))
    after = read_board(pcb.read_text(encoding="utf-8")).tracks
    assert data.kept, data.not_written
    # the stand-in router deletes no track KiCad wrote over several lines, so only the new ones are looked at
    assert {one.width for one in after if one.net == "A" and one.start.y == 12} == {2.0}
    assert _widths_told(outcome) == []
    for net in ("B", "C"):
        assert {(o.start, o.mid, o.end, o.width) for o in after if o.net == net} == {
            (o.start, o.mid, o.end, o.width) for o in before if o.net == net
        }


def test_a_net_of_a_redrawn_board_that_comes_out_narrower_is_named_with_the_width_it_was_drawn_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcb = _redrawn(tmp_path)
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"A": [(10, 12, 20, 14), (20, 14, 40, 10)]}))
    monkeypatch.setenv("FAKE_KRT_TIGHT", json.dumps({"A": 1.0}))
    (told,) = _widths_told(_moved(pcb, tmp_path, PartMove("R1", shift=(0, 2)))[0])
    assert told.startswith("width of net A: ")
    assert told.endswith("its tracks were 2 mm wide before")


# --- a board after a move


@pytest.fixture(params=[BlockMove(block="left", shift=(0, 12)), PartMove("R2", shift=(0, 2))], ids=["carried", "again"])
def moved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> MovesBench:
    """The two-block board with a pour of ground on each side, after a move of ``left`` that was written."""
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"A": [(9, 10, 9, 16)], "LINK": [(11, 10, 34, 10)]}))
    bench = moves_bench(tmp_path, monkeypatch)
    pour = zone("GND", rect(0, 0, 50, 40))
    joint = part("J9", "GND", (25, 34), size=(1.6, 1.6), plated=True)
    # a ground via of the block that stays; the move locks it with the rest of that block's copper
    text = outlined_blocks_board(pour, joint, via("g-held", "GND", 40, 20))
    text = text.replace(group("right", ident("b")), group("right", ident("b"), ident("g-held")))
    bench.pcb.write_text(text, encoding="utf-8")
    data = bench.apply(request.param)[1]
    assert data.kept, data.not_written
    held = members(bench.written, "left")
    assert (set(LEFT) <= held) is (request.param == BlockMove(block="left", shift=(0, 12))), "the premise"
    assert held > {ident("R1"), ident("R2")}
    assert ident("g-held") in members(bench.written, "right")
    return bench


def _blocks(text: str) -> dict[str, set[str]]:
    return {name: members(text, name) for name in ("left", "right")}


def _block_copper(text: str) -> dict[str, str]:
    """Each track, arc and via the two groups hold, by its id: the whole item, blanks aside."""
    held = set[str]().union(*_blocks(text).values())
    copper = [item for item in spans(text).items if item.head in ("segment", "arc", "via") and item_id(item) in held]
    return {item_id(item): " ".join(text[item.start : item.end].split()) for item in copper}


def test_ground_vias_after_a_move_leave_the_blocks_as_the_move_left_them(moved: MovesBench) -> None:
    before = moved.written
    data = place_ground_vias(moved.pcb, GroundViasInput(spacing=5.0), force=True).data
    assert isinstance(data, GroundViasData)
    assert data.write is not None and data.placed, data.not_written
    assert _blocks(moved.written) == _blocks(before)
    assert _block_copper(moved.written) == _block_copper(before)


def test_a_redraw_after_a_move_leaves_the_blocks_as_the_move_left_them(moved: MovesBench) -> None:
    before = moved.written
    engine = StandIn(moved.folder / "engine", moved.pcb)
    data = redraw_board_tracks(moved.pcb, RedrawInput(), settings=engine.settings, force=True).data
    assert isinstance(data, RedrawData)
    assert data.write is not None, data.not_written
    assert _blocks(moved.written) == _blocks(before)
    assert _block_copper(moved.written) == _block_copper(before)
    assert {one.net for one in data.kept if one.reason is KeepReason.BLOCK} == {"A", "B", "GND"}
