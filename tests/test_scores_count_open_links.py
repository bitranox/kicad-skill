"""Every command that compares two boards counts their open links, whatever the board's project says of them.

KiCad leaves ``unconnected_items`` out of its report where the project ignores them. Compared by such a report, a
result that opens a link is as good as the board it came from.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from moves_bench import moves_bench
from redraw_fixtures import StandIn, part, written
from redraw_fixtures import track as _wire
from ring_block_fixtures import held_ring
from routed_block_fixtures import ground_pours, outlined_blocks_board, track
from test_pcb_screw_rings import via

from kicad_skill.adapters.operations.board_draw import DrawData, draw_board_routes
from kicad_skill.adapters.operations.board_finish import FinishData, finish_board_tracks
from kicad_skill.adapters.operations.board_round import RoundData, round_board_bends
from kicad_skill.adapters.operations.board_steer import SteerData, steer_board_routes
from kicad_skill.adapters.operations.ground_vias import GroundViasData, GroundViasInput, place_ground_vias
from kicad_skill.adapters.operations.redraw_tracks import RedrawData, RedrawInput, redraw_board_tracks
from kicad_skill.adapters.operations.routing_inputs import DrawInput, Keep, SteerInput
from kicad_skill.domain.pcb.moves import BlockMove

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

#: Tracks for the stand-in router that leave links open once the block ``left`` went down by 1 mm.
_SHORT = {"A": [(9, 11, 9, 14)], "B": [(36, 10, 36, 14)], "LINK": [(11, 10, 34, 10)]}
_SEVERITIES = pytest.mark.parametrize("severity", ["error", "ignore"])


def _project(pcb: Path, severity: str) -> bytes:
    """The project beside ``pcb``, rating open links ``severity``; returns what the file holds."""
    settings = {"board": {"design_settings": {"rule_severities": {"unconnected_items": severity}}}}
    project = pcb.with_suffix(".kicad_pro")
    project.write_text(json.dumps(settings), encoding="utf-8")
    return project.read_bytes()


@pytest.mark.os_posix
@_SEVERITIES
def test_a_move_that_opens_links_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, severity: str) -> None:
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps(_SHORT))
    bench = moves_bench(tmp_path, monkeypatch)
    loose = (track("detour", "LINK", (11, 10), (11, 3)), track("to-via", "A", (8, 12), (9, 12)))
    bench.pcb.write_text(outlined_blocks_board(*ground_pours(), *loose), encoding="utf-8")
    board, project = bench.written, _project(bench.pcb, severity)
    _, data = bench.apply(BlockMove(block="left", shift=(0, 1)), keep=Keep.BETTER)
    assert data.after is not None
    assert (data.before.unconnected, data.after.unconnected) == (0, 2)
    assert (data.kept, bench.written) == (False, board)
    assert bench.pcb.with_suffix(".kicad_pro").read_bytes() == project


@_SEVERITIES
def test_a_drawn_track_that_closes_a_link_is_better(tmp_path: Path, severity: str) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    project = _project(board, severity)
    legs = [{"layer": "F.Cu", "points": [(35.16, 22.0), (40.0, 22.0), (40.0, 40.0)]}]
    request = DrawInput.model_validate({"routes": [{"net": "S", "width": 0.3, "legs": legs}]})
    data = draw_board_routes(board, request).data
    assert isinstance(data, DrawData)
    assert data.before.unconnected == data.after.unconnected + 1
    assert (data.not_written, board.with_suffix(".kicad_pro").read_bytes()) == ("", project)


@pytest.mark.os_posix
@_SEVERITIES
def test_a_steered_board_is_scored_with_its_open_links(tmp_path: Path, severity: str) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    _project(board, severity)
    request = SteerInput.model_validate({"passes": [{"nets": ["S"], "reroute": True}]})
    data = steer_board_routes(board, request, settings=fake_build(tmp_path / "cache")).data
    assert isinstance(data, SteerData) and data.after is not None
    assert data.before.unconnected > 0
    assert data.after.unconnected > 0


@_SEVERITIES
def test_rounded_bends_are_compared_with_their_open_links(tmp_path: Path, severity: str) -> None:
    corner = (track("s1", "S", (35.16, 22), (40, 22)), track("s2", "S", (40, 22), (40, 40)))
    board = held_ring(tmp_path / "p.kicad_pcb", *corner)
    _project(board, severity)
    data = round_board_bends(board).data
    assert isinstance(data, RoundData) and data.after is not None
    assert data.before.unconnected == data.after.unconnected > 0


@_SEVERITIES
def test_finished_tracks_are_compared_with_their_open_links(tmp_path: Path, severity: str) -> None:
    board = held_ring(tmp_path / "p.kicad_pcb")
    _project(board, severity)
    data = finish_board_tracks(board).data
    assert isinstance(data, FinishData)
    assert data.before is not None and data.before.unconnected > 0


#: A net without a pour whose two pads nothing joins; neither command draws or lays anything for it.
_OPEN = (part("K1", "AGND", (30, 34)), part("K2", "AGND", (44, 34)))
_JOINT = part("J9", "GND", (5, 20), size=(1.6, 1.6), plated=True)


@pytest.mark.os_posix
@_SEVERITIES
def test_a_redrawn_board_with_a_net_left_open_is_not_written(tmp_path: Path, severity: str) -> None:
    signal = (part("R1", "A", (10, 10)), part("R2", "A", (40, 10)), _wire("A", (10, 10), (10, 14), (40, 14), (40, 10)))
    pcb = written(tmp_path, _JOINT, *signal, rule_severities={"unconnected_items": severity})
    kept = pcb.read_bytes(), pcb.with_suffix(".kicad_pro").read_bytes()
    engine = StandIn(tmp_path, pcb, "def draw(nets, number):\n    return [way((0, [(10, 10), (20, 10)]))], []\n")
    data = redraw_board_tracks(pcb, RedrawInput(), settings=engine.settings).data
    assert isinstance(data, RedrawData) and data.after is not None
    assert (data.before.state.drc.unconnected, data.after.state.drc.unconnected) == (0, 1)
    assert "unconnected" in data.not_written
    assert (pcb.read_bytes(), pcb.with_suffix(".kicad_pro").read_bytes()) == kept


@pytest.mark.os_posix
@_SEVERITIES
def test_a_redrawn_board_whose_ground_vias_were_laid_again_is_compared_with_its_open_links(
    tmp_path: Path, severity: str
) -> None:
    lattice = [via((x, y), "GND", "") for x in range(12, 45, 4) for y in (20, 24, 28)]
    signal = (part("R1", "A", (10, 10)), part("R2", "A", (40, 10)), _wire("A", (10, 10), (10, 14), (40, 14), (40, 10)))
    items = [item.replace('(uuid "")', "") for item in (_JOINT, *signal, *_OPEN, *lattice)]
    pcb = written(tmp_path, *items, rule_severities={"unconnected_items": severity})
    project = pcb.with_suffix(".kicad_pro").read_bytes()
    data = redraw_board_tracks(pcb, RedrawInput(nets=["A", "GND"]), settings=StandIn(tmp_path, pcb).settings).data
    assert isinstance(data, RedrawData) and data.after is not None
    assert data.ground_vias, "the premise: the vias were laid again"
    assert (data.before.state.drc.unconnected, data.after.state.drc.unconnected) == (1, 1)
    assert pcb.with_suffix(".kicad_pro").read_bytes() == project


@_SEVERITIES
def test_new_ground_vias_are_compared_with_the_open_links_and_the_pieces_of_the_pour(
    tmp_path: Path, severity: str
) -> None:
    ring = _wire("RING", (15, 12), (35, 12), (35, 28), (15, 28), (15, 12))  # the pour in it is joined by nothing
    inside = part("U5", "GND", (25, 20))
    pcb = written(tmp_path, _JOINT, ring, inside, *_OPEN, rule_severities={"unconnected_items": severity})
    project = pcb.with_suffix(".kicad_pro").read_bytes()
    data = place_ground_vias(pcb, GroundViasInput(spacing=8.0)).data
    assert isinstance(data, GroundViasData) and data.after is not None
    assert (data.before.drc.unconnected, data.after.drc.unconnected) == (2, 1)
    assert (data.before.pour_splits, data.after.pour_splits) == ({"GND": 1}, {"GND": 0})
    assert pcb.with_suffix(".kicad_pro").read_bytes() == project
