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
from board_fixtures import (
    HAVE_REAL_BOARD,
    REAL_BOARD_SKIP_REASON,
    RING_NETS,
    copy_real_board,
    needs_cli_and_footprints,
    ring_board,
)

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.krt.provision import find_build_tools
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.routing import route_board, route_setup
from kicad_skill.adapters.operations.routing_results import KrtBuildData, RouteData
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.rules import PowerNet, RouteAction, RouteRequest, RouteRules, RouteScope, ScopeKind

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


@pytest.mark.skipif(not HAVE_REAL_BOARD, reason=REAL_BOARD_SKIP_REASON)
def test_turning_r8_on_the_real_board_and_rerouting_it_changes_only_its_nets(krt: KrtSettings, tmp_path: Path) -> None:
    board = copy_real_board(tmp_path / "real")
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


#: The ring with net D named GND, a net KRT leaves out of a component scope unless it is named.
GND_RING = {pad: "GND" if net == "D" else net for pad, net in RING_NETS.items()}


def test_a_component_reroute_takes_the_power_nets_its_power_net_patterns_match(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = ring_board(tmp_path / "gnd" / "ring.kicad_pcb", nets=GND_RING)
    _route(board, RouteRequest(action=RouteAction.ROUTE, scope=RouteScope(kind=ScopeKind.ALL)), krt)
    r1 = RouteScope(kind=ScopeKind.COMPONENTS, names=("R1",))
    rules = RouteRules(track_width=0.5, power_nets=(PowerNet(pattern="GND", width=0.6),))
    rerouted = _route(board, RouteRequest(action=RouteAction.REROUTE, scope=r1, rules=rules), krt)
    assert {c.net: c.widths_after for c in rerouted.changed_nets} == {"A": [0.5], "GND": [0.6]}
    assert rerouted.write is not None

    with_gnd = RouteScope(kind=ScopeKind.COMPONENTS, names=("R1",), power_nets=("GND",))
    undone = _route(board, RouteRequest(action=RouteAction.UNDO, scope=with_gnd), krt)
    assert [(c.net, c.tracks_after) for c in undone.changed_nets] == [("A", 0), ("GND", 0)]
