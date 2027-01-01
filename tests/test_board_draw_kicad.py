"""Hand-drawn routes against KiCad: a route that closes an open net is written, one that only adds copper is not.

Net S joins R2.2 (35.16, 22) to R4.1 (40, 40) with no track; KiCad's DRC reports it unconnected. The L-shaped route
along x = 40 joins them with an arc at its corner; a stub that reaches nothing only adds copper and cost.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.board_draw import DrawData, draw_board_routes
from kicad_skill.adapters.operations.routing_inputs import DrawInput, DrawLegInput, DrawRouteInput, Keep
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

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


def _draw(points: tuple[tuple[float, float], ...]) -> DrawInput:
    return DrawInput(routes=(DrawRouteInput(net="S", width=0.3, legs=(DrawLegInput(layer="F.Cu", points=points),)),))


def test_a_route_that_closes_the_open_net_is_written_with_its_arc(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    outcome = draw_board_routes(board, _draw(((35.16, 22), (40, 22), (40, 40))))
    assert isinstance(outcome.data, DrawData)
    assert outcome.data.after.unconnected < outcome.data.before.unconnected
    assert (outcome.answer.value, outcome.data.kept, outcome.data.items) == ("yes", True, 3)
    tracks = [t for t in read_board(board.read_text(encoding="utf-8")).tracks if t.net == "S"]
    assert sum(t.mid is not None for t in tracks) == 1


def test_a_stub_that_reaches_nothing_is_not_written(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    before = board.read_bytes()
    outcome = draw_board_routes(board, _draw(((35.16, 22), (35.16, 30))))
    assert isinstance(outcome.data, DrawData)
    assert (outcome.answer.value, outcome.data.kept) == ("no", False)
    assert outcome.data.after.key() >= outcome.data.before.key()
    assert board.read_bytes() == before


def test_a_route_on_a_net_the_board_lacks_is_refused(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    with pytest.raises(InputError, match="net NOPE"):
        draw_board_routes(
            board,
            DrawInput(
                routes=(
                    DrawRouteInput(net="NOPE", width=0.3, legs=(DrawLegInput(layer="F.Cu", points=((0, 0), (1, 0))),)),
                )
            ),
        )


def test_a_shorter_route_replacing_the_net_is_kept_and_the_old_tracks_are_gone(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p.kicad_pcb", nets=NETS)
    detour = ((35.16, 22), (30, 22), (30, 30), (40, 30), (40, 40))
    assert draw_board_routes(board, _draw(detour)).answer.value == "yes"
    leg = DrawLegInput(layer="F.Cu", points=((35.16, 22), (40, 22), (40, 40)))
    shorter = DrawInput(routes=(DrawRouteInput(net="S", width=0.3, legs=(leg,), replace=True),))
    outcome = draw_board_routes(board, shorter)
    assert isinstance(outcome.data, DrawData)
    assert (outcome.answer.value, outcome.data.replaced) == ("yes", ["S"])
    assert outcome.data.after.cost < outcome.data.before.cost
    tracks = [t for t in read_board(board.read_text(encoding="utf-8")).tracks if t.net == "S"]
    assert not [t for t in tracks if abs(t.start.x - 30) < 1e-6 or abs(t.end.x - 30) < 1e-6]


#: The nets of :data:`NETS` with S as KiCad saves a label that holds a slash.
_SLASHED = {pin: "/x/S{slash}1" if net == "S" else net for pin, net in NETS.items()}


def _on(net: str, points: tuple[tuple[float, float], ...], *, replace: bool = False) -> DrawInput:
    legs = (DrawLegInput(layer="F.Cu", points=points),)
    return DrawInput(routes=(DrawRouteInput(net=net, width=0.3, legs=legs, replace=replace),), keep=Keep.ALWAYS)


def _s_tracks(board: Path) -> list[str]:
    """The net of each track on neither A, B nor D, as KiCad saved it."""
    return [item.net for item in copper_items(board.read_text(encoding="utf-8")) if item.net not in "ABD"]


def test_a_track_on_a_net_with_a_slash_is_on_the_net_the_board_holds(tmp_path: Path) -> None:
    """The track touches no pad: KiCad puts copper that does on the pad's net, whatever name it was written with."""
    board = ring_board(tmp_path / "p.kicad_pcb", nets=_SLASHED)
    outcome = draw_board_routes(board, _on("/x/S/1", ((50, 45), (55, 45))))
    assert outcome.answer.value == "yes"
    assert _s_tracks(board) == ["/x/S{slash}1"]


def test_replacing_a_net_with_a_slash_takes_its_old_tracks_off(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p.kicad_pcb", nets=_SLASHED)
    old = '\t(segment (start 50 46) (end 55 46) (width 0.3) (layer "F.Cu") (net "/x/S{slash}1"))\n'
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [old, old.replace("46", "47")]), encoding="utf-8")
    draw_board_routes(board, _on("/x/S/1", ((50, 45), (55, 45)), replace=True))
    assert _s_tracks(board) == ["/x/S{slash}1"]
