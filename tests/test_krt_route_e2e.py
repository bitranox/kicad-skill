"""KiCadRoutingTools for real: built from its pinned commit once per session, then routing real boards.

The build goes into a session temp cache, so it proves the whole provisioning path (fetch, uv
environment, cargo build, manifest) every run. The board scenario is the user's: route a board,
turn a part, delete its nets' copper, route them again at a wider track, and check that only those
nets changed. Skipped, saying so, only when cargo is missing; a missing git or uv fails.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from board_fixtures import HAVE_PWM, Placed, board_text, copy_pwm_board, needs_cli_and_footprints

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.krt.provision import find_build_tools
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.routing import route_board, route_setup
from kicad_skill.adapters.operations.routing_results import KrtBuildData, RouteData
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteRules, RouteScope, ScopeKind
from kicad_skill.domain.sexpr import Span, spans

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome


def _cargo_missing() -> str:
    try:
        find_build_tools(os.environ)
    except ToolMissingError as missing:
        return str(missing) if missing.tool in ("cargo", "rustc") else ""
    return ""


pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.krt,
    pytest.mark.skipif(bool(_cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {_cargo_missing()}"),
]

#: A ring of four nets over four axial resistors: R1.2-R2.1 is A, R2.2-R3.1 B, R3.2-R4.1 C, R4.2-R1.1 D.
NETS = {
    ("R1", "2"): "A",
    ("R2", "1"): "A",
    ("R2", "2"): "B",
    ("R3", "1"): "B",
    ("R3", "2"): "C",
    ("R4", "1"): "C",
    ("R4", "2"): "D",
    ("R1", "1"): "D",
}
#: board_text writes KiCad 9's net table entry; a KiCad 10 board names nets on the pads only, and
#: with the table left in, KRT reads the pads' nets wrong and routes shorts.
NET_TABLE = '\t(net 0 "")\n'


def _reference(footprint: Span) -> str:
    return next(i.items[2].text for i in footprint.items if i.head == "property" and i.items[1].text == "Reference")


def ring_board(path: Path) -> Path:
    """Four stock resistors on a 60 x 50 mm board, their pads joined in a ring of four nets."""
    text = board_text([Placed("R1", 10, 10), Placed("R2", 25, 22), Placed("R3", 10, 34), Placed("R4", 40, 40)])
    assert text.count(NET_TABLE) == 1
    text = text.replace(NET_TABLE, "")
    footprints = [item for item in spans(text).items if item.head == "footprint"]
    inserts = [
        (pad.end - 1, f' (net "{NETS[_reference(footprint), pad.items[1].text]}")')
        for footprint in footprints
        for pad in footprint.items
        if pad.head == "pad"
    ]
    for at, insert in sorted(inserts, reverse=True):
        text = text[:at] + insert + text[at:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(scope="session")
def krt(tmp_path_factory: pytest.TempPathFactory) -> KrtSettings:
    """The default pinned commit, built into a fresh session cache."""
    settings = KrtSettings(cache_dir=str(tmp_path_factory.mktemp("krt-cache")))
    outcome = route_setup(settings=settings)
    assert isinstance(outcome.data, KrtBuildData)
    assert outcome.data.reused is False
    return settings


def _route(board: Path, request: RouteRequest, settings: KrtSettings) -> RouteData:
    outcome: Outcome = route_board(board, request=request, settings=settings)
    assert isinstance(outcome.data, RouteData)
    assert all(run.returncode == 0 for run in outcome.data.runs), [run.log for run in outcome.data.runs]
    return outcome.data


def test_a_second_setup_reuses_the_build(krt: KrtSettings) -> None:
    again = route_setup(settings=krt).data
    assert isinstance(again, KrtBuildData)
    assert again.reused is True


def test_route_turn_undo_and_reroute_wider_changes_only_that_parts_nets(krt: KrtSettings, tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring" / "ring.kicad_pcb")
    routed = _route(board, RouteRequest(action=RouteAction.ROUTE, scope=RouteScope(kind=ScopeKind.ALL)), krt)
    assert [change.net for change in routed.changed_nets] == ["A", "B", "C", "D"]
    assert routed.drc is not None
    assert (routed.drc.unconnected, routed.drc.errors) == (0, 0)

    assert move_board_footprint(board, move=FootprintMove("R2", rotate=90)).answer.value == "yes"
    r2 = RouteScope(kind=ScopeKind.COMPONENTS, names=("R2",))
    undone = _route(board, RouteRequest(action=RouteAction.UNDO, scope=r2), krt)
    assert [(c.net, c.tracks_after, c.vias_after) for c in undone.changed_nets] == [("A", 0, 0), ("B", 0, 0)]

    wider = RouteRequest(
        action=RouteAction.ROUTE,
        scope=RouteScope(kind=ScopeKind.NETS, names=("A", "B")),
        rules=RouteRules(track_width=0.5),
    )
    rerouted = _route(board, wider, krt)
    assert [(c.net, c.widths_after) for c in rerouted.changed_nets] == [("A", [0.5]), ("B", [0.5])]
    assert rerouted.unchanged_nets == 2
    assert rerouted.drc is not None
    assert (rerouted.drc.unconnected, rerouted.drc.errors) == (0, 0)


@pytest.mark.skipif(not HAVE_PWM, reason="the board-project THT board is not available")
def test_turning_r8_on_the_pwm_board_and_rerouting_it_changes_only_its_nets(krt: KrtSettings, tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path / "pwm")
    move_board_footprint(board, move=FootprintMove("R8", rotate=180))
    request = RouteRequest(
        action=RouteAction.REROUTE,
        scope=RouteScope(kind=ScopeKind.COMPONENTS, names=("R8",)),
        rules=RouteRules(track_width=0.5),
    )
    data = _route(board, request, krt)
    changed = {change.net: change for change in data.changed_nets}
    assert set(changed) <= {"LED_MOSI", "N$2"}
    assert changed, "the re-route changed nothing"
    for change in changed.values():
        assert set(change.widths_after) <= {0.5}, change
