"""The thermal vias of a heat part, counted on the finished board of every command that runs the router over them.

The real router ends each run by deleting copper of any net that no pad and no zone ties down, and an undo deletes the
vias of its nets, so a stand-in router shows none of this. U1's tab is on the ground net or on a net of its own: a
ground tab is never undone, the other one is.
"""

from __future__ import annotations

from collections import Counter
from math import hypot
from typing import TYPE_CHECKING, NamedTuple

import pytest
from board_fixtures import Placed, board_text, needs_cli_and_footprints, with_nets
from cooled_board_fixtures import overlapping
from krt_fixtures import cargo_missing
from proposal_fixtures import proposal_of
from role_fixtures import netlist_file

from kicad_skill.adapters.kicad_cli.checks import drc, refill_and_check
from kicad_skill.adapters.operations.block_route import router_tools
from kicad_skill.adapters.operations.board_moves import MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.board_steer import steer_board_routes
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.route_blocks import route_blocks
from kicad_skill.adapters.operations.route_order import route_board_ordered
from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput, RouteBlocksInput, SteerInput
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.cooling import cooling_layout
from kicad_skill.domain.pcb.copper_lock import copper_items, lock_copper
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

_PARTS = [
    Placed("U1", 20, 20, "Package_TO_SOT_SMD:SOT-223"),
    Placed("R1", 30, 20),
    Placed("R2", 12, 38),
    Placed("R3", 42, 26),
    Placed("R4", 27, 38),
]
_SHARED = {
    ("U1", "3"): "SIG",
    ("R1", "2"): "X",
    ("R2", "1"): "GND",
    ("R2", "2"): "SIG",
    ("R3", "1"): "SIG",
    ("R3", "2"): "X",
    ("R4", "1"): "Y",
    ("R4", "2"): "GND",
}
#: The tab on a net the router undoes and routes, R1 on it too.
_OWN_TAB = _SHARED | {("U1", "1"): "Y", ("U1", "4"): "VOUT", ("R1", "1"): "VOUT"}
_GROUND_TAB = _SHARED | {("U1", "1"): "VIN", ("U1", "4"): "GND", ("R1", "1"): "VIN"}
_TABS = pytest.mark.parametrize("nets", [_OWN_TAB, _GROUND_TAB], ids=["own-net", "ground"])

_POUR = (
    '\t(zone (net "GND") (layer "B.Cu") (uuid "00000000-0000-4000-8000-000000000001") (name "mine") (hatch edge 0.5)\n'
    "\t\t(connect_pads (clearance 0.3)) (min_thickness 0.25) (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5))\n"
    "\t\t(polygon (pts (xy 1 1) (xy 59 1) (xy 59 49) (xy 1 49))))\n"
)
_LOCKED = "00000000-0000-4000-8000-000000000002"
_USERS_VIA = f'\t(via (at 55 45) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") (uuid "{_LOCKED}"))\n'


class _Thermal(NamedTuple):
    """The thermal vias U1's layout asks for that stand on the board, in the tab pad and around it, and its total."""

    inside: int
    around: int
    planned: int


class _Board:
    """U1 with its neighbours in a folder of its own, a ground via the user locked, and the commands of the tests."""

    def __init__(self, folder: Path, krt: KrtSettings, nets: dict[tuple[str, str], str], *, pour: bool = True) -> None:
        self.krt, self.folder = krt, folder
        self.pcb = folder / "b.kicad_pcb"
        items = [_POUR, _USERS_VIA] if pour else [_USERS_VIA]
        text = insert_items(with_nets(board_text(_PARTS), nets), items)
        self.pcb.write_text(lock_copper(text, [_LOCKED]), encoding="utf-8")
        self.order = OrderRequest(given=GivenRoles(heat_sources=frozenset({"U1"})))

    @property
    def text(self) -> str:
        return self.pcb.read_text(encoding="utf-8")

    def route_all(self) -> Outcome:
        return route_board_ordered(self.pcb, order=self.order, settings=self.krt)

    def move(self, move: PartMove) -> Outcome:
        request = MovesRequest(moves=(move,), order=self.order, keep=Keep.ALWAYS)
        return apply_board_moves(self.pcb, request, settings=self.krt)

    def reroute(self, *names: str) -> Outcome:
        scope = RouteScope(kind=ScopeKind.COMPONENTS, names=names)
        return route_board(self.pcb, request=RouteRequest(action=RouteAction.REROUTE, scope=scope), settings=self.krt)

    def thermal(self) -> _Thermal:
        geo = read_board(self.text)
        (cooling,) = cooling_layout(geo, ["U1"])
        tab = next(pad for pad in geo.footprint("U1").pads if pad.number == cooling.tab_pad)
        at = [via.position for via in geo.vias if via.net == cooling.net]
        stand = [p for p in cooling.vias if any(hypot(p.x - q.x, p.y - q.y) < 0.01 for q in at)]
        inside = sum(Box.around(tab.outline.points).contains(p) for p in stand)
        return _Thermal(inside, len(stand) - inside, len(cooling.vias))

    def check(self) -> None:
        """Every thermal via stands, none overlaps another via, only the user's via is locked, KiCad finds no fault."""
        found = self.thermal()
        assert found.inside + found.around == found.planned
        assert min(found.inside, found.around) > 0, "the layout has vias in the pad and around it"
        assert overlapping(self.text) == []
        assert [item.uuid for item in copper_items(self.text) if item.locked] == [_LOCKED]
        report = drc(self.pcb, schematic_parity=False, refill_zones=True)
        assert (len(report.unconnected_items), report.errors) == (0, 0)


def _reported(outcome: Outcome) -> int:
    assert isinstance(outcome.data, RouteData) and outcome.data.order is not None
    (cooling,) = outcome.data.order.cooling
    return cooling.vias


@_TABS
@pytest.mark.parametrize("pour", ["none", "unfilled", "filled"])
def test_route_all_keeps_every_thermal_via(
    krt: KrtSettings, tmp_path: Path, nets: dict[tuple[str, str], str], pour: str
) -> None:
    board = _Board(tmp_path, krt, nets, pour=pour != "none")
    if pour == "filled":
        refill_and_check(board.pcb)
        assert "filled_polygon" in board.text
    outcome = board.route_all()
    assert (outcome.answer, outcome.skipped) == (Answer.YES, ())
    board.check()
    assert _reported(outcome) == board.thermal().planned


def test_route_all_after_route_blocks_keeps_every_thermal_via(krt: KrtSettings, tmp_path: Path) -> None:
    board = _Board(tmp_path, krt, _OWN_TAB)
    netlist = str(netlist_file(tmp_path / "b.net", {part.ref: "power" for part in _PARTS}))
    roles = tmp_path / "roles.toml"
    roles.write_text('heat_sources = ["U1"]\n', encoding="utf-8")
    args = RouteBlocksInput(netlist=netlist, roles=str(roles))
    assert route_blocks(board.pcb, args, tools=lambda: router_tools(krt)).answer is Answer.YES
    held = Counter(item.uuid for item in copper_items(board.text) if item.locked)
    outcome = board.route_all()
    found = board.thermal()
    assert (outcome.answer, found.inside + found.around) == (Answer.YES, found.planned)
    assert _reported(outcome) == found.planned
    assert Counter(item.uuid for item in copper_items(board.text) if item.locked) == held


@_TABS
@pytest.mark.parametrize("move", [PartMove("U1", shift=(0, 2)), PartMove("R1", shift=(2, 0))], ids=["U1", "R1"])
def test_a_move_keeps_every_thermal_via_of_the_heat_part(
    krt: KrtSettings, tmp_path: Path, nets: dict[tuple[str, str], str], move: PartMove
) -> None:
    board = _Board(tmp_path, krt, nets, pour=False)
    assert board.route_all().answer is Answer.YES
    outcome = board.move(move)
    assert (outcome.answer, outcome.skipped) == (Answer.YES, ())
    board.check()


@_TABS
def test_an_applied_review_that_moves_the_heat_part_keeps_every_thermal_via(
    krt: KrtSettings, tmp_path: Path, nets: dict[tuple[str, str], str]
) -> None:
    """The list is edited, so it is judged again with the router, and what that stored is written then.

    The move makes the board better, or nothing is stored.
    """
    board = _Board(tmp_path, krt, nets, pour=False)
    assert board.route_all().answer is Answer.YES
    roles = tmp_path / "roles.toml"
    roles.write_text('heat_sources = ["U1"]\n', encoding="utf-8")
    proposal = proposal_of(
        board.pcb, [ChangeCall(moves=(PartMoveInput(reference="R4", shift=(0.0, 1.0)),))], roles=roles
    )
    edited = ChangeCall(moves=(PartMoveInput(reference="U1", shift=(2.0, 0.0)),))
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes([edited]))
    before = read_board(board.text).footprint("U1").position
    for accept, step in ((False, ApplyStep.REJUDGED), (True, ApplyStep.WRITTEN)):
        data = apply_review(proposal.folder, settings=krt, accept=accept).data
        assert isinstance(data, ApplyReviewData) and data.step is step
    after = read_board(board.text).footprint("U1").position
    assert (after.x - before.x, after.y - before.y) == pytest.approx((2, 0))
    board.check()


@_TABS
@pytest.mark.parametrize("moved", [False, True], ids=["stays", "moved"])
def test_a_reroute_of_the_heat_part_keeps_every_thermal_via(
    krt: KrtSettings, tmp_path: Path, nets: dict[tuple[str, str], str], *, moved: bool
) -> None:
    board = _Board(tmp_path, krt, nets)
    assert board.route_all().answer is Answer.YES
    if moved:
        at = read_board(board.text).footprint("U1").position
        move = FootprintMove("U1", to=(at.x, at.y + 2))
        assert move_board_footprint(board.pcb, move=move).answer is Answer.YES
    outcome = board.reroute("U1")
    assert (outcome.answer, outcome.skipped) == (Answer.YES, ())
    board.check()


def test_a_steered_reroute_of_the_tabs_net_keeps_every_thermal_via(krt: KrtSettings, tmp_path: Path) -> None:
    board = _Board(tmp_path, krt, _OWN_TAB)
    assert board.route_all().answer is Answer.YES
    args = SteerInput.model_validate({"passes": [{"nets": ["VOUT"], "reroute": True}], "keep": "always"})
    assert steer_board_routes(board.pcb, args, settings=krt).answer is Answer.YES
    board.check()
