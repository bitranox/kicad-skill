"""``board route-blocks`` with the real router and the real KiCad on a two-block board.

Block ``left`` is R1 and R2 joined by ``A``, block ``right`` R3 and R4 joined by ``B``; ``LINK`` runs between the
blocks, and one test lets ``A`` leave its block too. Each block has a pad on the ``GND`` pour of the back layer.

The heat part has a board of its own: a SOT-223 whose tab is on ``VOUT``, all parts in one block.

``board apply-moves`` moves ``left`` on the finished two-block board, whole and in part.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from itertools import combinations
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ground_via, ident
from board_fixtures import Placed, board_text, footprint_uuid, needs_cli_and_footprints, resaved, ring_board, with_nets
from krt_fixtures import cargo_missing
from mcp_helpers import ToolCall, mcp_session
from role_fixtures import netlist_file
from routed_block_fixtures import places

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.block_route import router_tools
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.clear_loose import ClearLooseData
from kicad_skill.adapters.operations.placement import BlockPartMoveData, move_board_footprint
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.route_blocks import RouteBlocksData, route_blocks
from kicad_skill.adapters.operations.route_order import PartReroute, order_request, reroute_part, route_board_ordered
from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.adapters.operations.routing_inputs import Keep, RouteAgainInput, RouteBlocksInput
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.board_groups import block_groups
from kicad_skill.domain.pcb.copper_lock import copper_items, lock_copper
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.polygon import Box, regular_polygon, segment_distance
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, insert_items, keepout_item
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.routing.order import OrderRequest, item_nets
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteRules, RouteScope, ScopeKind

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.router import KrtRun
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.pads import PadView

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

_NETS = {
    ("R1", "1"): "GND",
    ("R1", "2"): "A",
    ("R2", "1"): "A",
    ("R2", "2"): "LINK",
    ("R3", "1"): "LINK",
    ("R3", "2"): "B",
    ("R4", "1"): "B",
    ("R4", "2"): "GND",
}
_POUR = (
    f'\t(zone (net "GND") (layer "B.Cu") (uuid "{ident("pour")}") (name "pour GND") (hatch edge 0.5)\n'
    "\t\t(connect_pads (clearance 0.3)) (min_thickness 0.25) (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5))\n"
    "\t\t(polygon (pts (xy 1 1) (xy 59 1) (xy 59 49) (xy 1 49))))\n"
)


class _Board:
    """The two-block board in a folder of its own, and the commands the tests give it."""

    def __init__(
        self, folder: Path, krt: KrtSettings, nets: dict[tuple[str, str], str], extra: Sequence[Placed] = ()
    ) -> None:
        self.pcb = ring_board(folder / "b.kicad_pcb", nets=nets, extra=extra)
        self.pcb.write_text(insert_items(self.pcb.read_text(encoding="utf-8"), [_POUR]), encoding="utf-8")
        self.netlist = str(netlist_file(folder / "b.net", BLOCKS))
        self.krt = krt

    def blocks(self) -> Outcome:
        return self._run(RouteBlocksInput(netlist=self.netlist))

    def remove(self, *names: str) -> Outcome:
        return self._run(RouteBlocksInput(remove=names))

    def clear_loose(self) -> Outcome:
        return self._run(RouteBlocksInput(clear_loose=True))

    def _run(self, args: RouteBlocksInput) -> Outcome:
        return route_blocks(self.pcb, args, tools=lambda: router_tools(self.krt))

    def rewrite(self, old: str, new: str) -> None:
        """An edit in KiCad: the one place ``old`` stands at becomes ``new``, and KiCad saves the board."""
        text = self.pcb.read_text(encoding="utf-8")
        assert text.count(old) == 1
        self.pcb.write_text(text.replace(old, new), encoding="utf-8")
        self.pcb.write_bytes(resaved(self.pcb).read_bytes())

    def items(self) -> list[str]:
        """The board's text of each top-level item."""
        return re.findall(r"\n\t\([^\n]*(?:\n\t\t[^\n]*)*(?:\n\t\))?", self.pcb.read_text(encoding="utf-8"))

    def item(self, holding: str) -> str:
        """The board's text of the one top-level item that holds ``holding``."""
        (found,) = [item for item in self.items() if holding in item]
        return found

    def ground_vias(self) -> set[str]:
        """The board's text of each via of ``GND``."""
        return {item for item in self.items() if item.startswith("\n\t(via") and '(net "GND")' in item}

    def held_by(self, block: str) -> dict[str, str]:
        """The text of each track and via of ``block``, by UUID."""
        groups = block_groups(self.pcb.read_text(encoding="utf-8"), BLOCKS).blocks
        (copper,) = [group.copper for group in groups if group.block == block]
        return {uuid: self.item(f'(uuid "{uuid}")') for uuid in copper}

    def route_all(self) -> Outcome:
        return route_board_ordered(self.pcb, order=OrderRequest(), settings=self.krt)

    def undo(self, net: str) -> Outcome:
        scope = RouteScope(kind=ScopeKind.NETS, names=(net,))
        return route_board(self.pcb, request=RouteRequest(action=RouteAction.UNDO, scope=scope), settings=self.krt)

    def copper(self, *, locked: bool) -> dict[str, str]:
        """The net of each track and via that is locked, or that is not, by UUID."""
        items = copper_items(self.pcb.read_text(encoding="utf-8"))
        return {item.uuid: item.net for item in items if item.locked is locked}


def test_two_blocks_are_routed_grouped_and_kept_by_route_all(krt: KrtSettings, tmp_path: Path) -> None:
    board = _Board(tmp_path, krt, _NETS)
    outcome = board.blocks()
    assert isinstance(outcome.data, RouteBlocksData)
    assert [(block.name, block.nets, block.faults, block.written) for block in outcome.data.blocks] == [
        ("left", ["A"], [], True),
        ("right", ["B"], [], True),
    ]
    assert (outcome.answer, outcome.data.leaving, outcome.skipped) == (Answer.YES, ["LINK"], ())
    held = board.copper(locked=True)
    assert (set(held.values()), board.copper(locked=False)) == ({"A", "B"}, {})

    text = resaved(board.pcb).read_text(encoding="utf-8")
    groups = block_groups(text, BLOCKS)
    assert groups.findings == ()
    # by name: KiCad saves the groups in the order of their UUIDs, which are new on every run
    assert {group.block: set(group.group.members) for group in groups.blocks} == {
        "left": {uuid for uuid, net in held.items() if net == "A"} | {footprint_uuid("R1"), footprint_uuid("R2")},
        "right": {uuid for uuid, net in held.items() if net == "B"} | {footprint_uuid("R3"), footprint_uuid("R4")},
    }

    report = drc(board.pcb, schematic_parity=False)
    open_nets = [set(item_nets(item.description for item in link.items)) for link in report.unconnected_items]
    assert (open_nets, outcome.data.drc.errors) == ([{"LINK"}], 0)

    assert board.route_all().answer is Answer.YES
    assert board.copper(locked=True) == held
    assert set(board.copper(locked=False).values()) == {"LINK"}


def test_an_undo_of_everything_takes_only_what_lies_between_the_blocks_and_it_is_routed_again(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = _Board(tmp_path, krt, _NETS)
    assert board.blocks().answer is Answer.YES
    held = board.copper(locked=True)
    assert board.route_all().answer is Answer.YES
    undone = board.undo("*")
    assert undone.answer is Answer.YES
    assert [entry.what for entry in undone.skipped] == ["block groups", "net A", "net B"]
    assert (board.copper(locked=True), board.copper(locked=False)) == (held, {})
    assert board.route_all().answer is Answer.YES
    assert board.copper(locked=True) == held
    assert set(board.copper(locked=False).values()) == {"LINK"}


class _WithR5(_Board):
    """The two-block board with R5 outside both blocks, on ``A`` and ``LINK``, everything routed."""

    def __init__(self, folder: Path, krt: KrtSettings) -> None:
        super().__init__(folder, krt, _NETS | {("R5", "1"): "A", ("R5", "2"): "LINK"}, [Placed("R5", 45, 10)])
        assert self.blocks().answer is Answer.YES
        assert self.route_all().answer is Answer.YES

    def move(self, x: float, y: float) -> None:
        assert move_board_footprint(self.pcb, move=FootprintMove("R5", to=(x, y))).answer is Answer.YES

    def reroute(self, scope: RouteScope) -> Outcome:
        return route_board(self.pcb, request=RouteRequest(action=RouteAction.REROUTE, scope=scope), settings=self.krt)


@pytest.mark.parametrize(
    "scope",
    [
        RouteScope(kind=ScopeKind.COMPONENTS, names=("R5",)),
        RouteScope(kind=ScopeKind.NETS, names=("*",)),
    ],
    ids=["component", "every-net"],
)
def test_a_part_outside_the_blocks_is_moved_and_its_reroute_joins_the_net_a_block_holds(
    krt: KrtSettings, tmp_path: Path, scope: RouteScope
) -> None:
    board = _WithR5(tmp_path, krt)
    held = {block: board.held_by(block) for block in ("left", "right")}
    board.move(38, 14)
    outcome = board.reroute(scope)
    assert isinstance(outcome.data, RouteData) and outcome.data.drc is not None
    assert (outcome.answer, outcome.data.drc.unconnected, outcome.data.drc.errors) == (Answer.YES, 0, 0)
    assert {block: board.held_by(block) for block in held} == held
    text = resaved(board.pcb).read_text(encoding="utf-8")
    assert block_groups(text, BLOCKS).findings == ()
    assert "net A" in [entry.what for entry in outcome.skipped]


def test_a_reroute_of_the_one_net_a_block_holds_joins_it(krt: KrtSettings, tmp_path: Path) -> None:
    board = _WithR5(tmp_path, krt)
    held = board.held_by("left")
    board.move(38, 14)
    outcome = board.reroute(RouteScope(kind=ScopeKind.NETS, names=("A",)))
    assert isinstance(outcome.data, RouteData)
    assert [change.net for change in outcome.data.changed_nets] == ["A"]
    assert outcome.data.drc is not None and outcome.data.drc.unconnected == 1, "LINK was not asked for"
    assert board.held_by("left") == held


@pytest.mark.parametrize(
    ("to", "locked", "left"),
    [
        pytest.param((30, 18), False, False, id="joined-elsewhere"),
        pytest.param((30, 18), True, True, id="joined-elsewhere-old-track-locked"),
        pytest.param((70, 20), False, True, id="off-the-board"),
    ],
)
def test_the_track_a_moved_part_left_on_a_held_net_is_trimmed_by_the_router_or_named(
    krt: KrtSettings, tmp_path: Path, to: tuple[float, float], locked: bool, left: bool
) -> None:
    """The router trims loose ends of a net it finished, but no locked track; off the board nothing can be joined."""
    board = _WithR5(tmp_path, krt)
    held = board.held_by("left")
    old = {uuid for uuid, net in board.copper(locked=False).items() if net == "A"}
    if locked:
        board.pcb.write_text(lock_copper(board.pcb.read_text(encoding="utf-8"), old), encoding="utf-8")
    board.move(*to)
    outcome = board.reroute(RouteScope(kind=ScopeKind.COMPONENTS, names=("R5",)))
    assert outcome.answer is (Answer.YES if to == (30, 18) else Answer.NO)
    loose = [entry.reason for entry in outcome.skipped if entry.what == "loose copper of net A"]
    assert ["track at (29.8, 10)" in reason for reason in loose] == [True] * left
    assert old
    assert (old <= {*board.copper(locked=False), *board.copper(locked=True)}) is left
    assert board.held_by("left") == held


def _stitches(pcb: Path) -> list[str]:
    """A grid of ground vias over the block ``left``, one of them locked.

    The grid is tighter than a track with its clearance, so no way from R1 to R2 leaves every via alone. The vias near
    a part's pads are left out, and the locked one is off the parts.
    """
    pads = [pad for part in read_board(pcb.read_text(encoding="utf-8")).footprints for pad in part.pads]
    spots = [(x / 10, y / 10) for x in range(140, 320, 9) for y in range(60, 270, 9)]
    clear = [(x, y) for x, y in spots if all(math.hypot(x - pad.centre.x, y - pad.centre.y) > 1.6 for pad in pads)]
    locked = min(clear, key=lambda at: math.dist(at, (22.5, 16)))
    return [ground_via(x, y, f"stitch{x}_{y}", locked=(x, y) == locked) for x, y in clear]


def test_a_block_goes_through_the_old_stitching_vias_and_leaves_the_others_and_the_locked_one(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = _Board(tmp_path, krt, _NETS)
    vias = _stitches(board.pcb)
    board.pcb.write_text(insert_items(board.pcb.read_text(encoding="utf-8"), vias), encoding="utf-8")
    board.pcb.write_bytes(resaved(board.pcb).read_bytes())
    before = board.ground_vias()
    (locked,) = board.copper(locked=True)
    assert len(before) == len(vias)
    outcome = board.blocks()
    assert isinstance(outcome.data, RouteBlocksData)
    assert [(block.name, block.faults, block.written) for block in outcome.data.blocks] == [
        ("left", [], True),
        ("right", [], True),
    ]
    after = board.ground_vias()
    gone = before - after
    assert after <= before, "the vias that stay are as they were, to the byte"
    assert [(net.net, net.tracks, net.vias) for net in outcome.data.deleted_ground] == [("GND", 0, len(gone))]
    assert 0 < len(gone) < len(before) / 2
    assert board.item(locked) in after
    assert outcome.data.drc.errors == 0

    assert board.remove("left").answer is Answer.YES
    again = board.blocks()
    assert (again.answer, [one.what for one in again.skipped]) == (Answer.YES, ["block right"])
    assert board.route_all().answer is Answer.YES
    report = drc(board.pcb, schematic_parity=False)
    assert (report.errors, report.unconnected_items) == (0, ())


def test_a_net_whose_label_holds_a_slash_is_routed_by_the_blocks_and_by_route_all(
    krt: KrtSettings, tmp_path: Path
) -> None:
    """KiCad saves the label ``PB0/MOSI`` as ``PB0{slash}MOSI``. ``A`` is the global label, whose namesake on a sheet
    leaves the block; ``LINK`` is one more, which only ``route all`` routes."""
    escaped = {"A": "PB0{slash}MOSI", "B": "/S/PB0{slash}MOSI", "LINK": "/PB1{slash}SCK"}
    board = _Board(tmp_path, krt, {pin: escaped.get(net, net) for pin, net in _NETS.items()})
    outcome = board.blocks()
    assert isinstance(outcome.data, RouteBlocksData)
    assert [(block.nets, block.faults, block.written) for block in outcome.data.blocks] == [
        (["PB0/MOSI"], [], True),
        (["/S/PB0/MOSI"], [], True),
    ]
    assert (outcome.answer, outcome.data.leaving) == (Answer.YES, ["/PB1/SCK"])
    assert board.route_all().answer is Answer.YES
    report = drc(board.pcb, schematic_parity=False)
    assert (report.errors, report.unconnected_items) == (0, ())


def _deleted(outcome: Outcome) -> dict[str, int]:
    assert isinstance(outcome.data, ClearLooseData)
    return {net.net: net.tracks + net.vias for net in outcome.data.deleted}


def test_one_of_two_blocks_that_share_a_leaving_net_is_redone_and_the_other_stays_untouched(
    krt: KrtSettings, tmp_path: Path
) -> None:
    """``A`` is routed inside both blocks and between them, so once the board is routed it has locked and loose
    copper: the router would delete none of it, so an undo of it is refused."""
    shared = {("R2", "2"): "A", ("R3", "1"): "A", ("R3", "2"): "A", ("R1", "1"): "B"}
    board = _Board(tmp_path, krt, _NETS | shared)
    assert board.blocks().answer is Answer.YES
    assert board.route_all().answer is Answer.YES
    loose, right = board.copper(locked=False), board.held_by("right")
    assert set(loose.values()) == {"A", "B"} and right
    with pytest.raises(InputError, match=r"by net: A .*, B .* --clear-loose deletes them; .* route undo"):
        board.blocks()
    with pytest.raises(InputError, match=r"net A is held by the routed blocks left, right, .* --clear-loose"):
        board.undo("A")
    assert board.copper(locked=False) == loose

    assert board.remove("left").answer is Answer.YES
    cleared = board.clear_loose()
    assert (cleared.answer, sum(_deleted(cleared).values())) == (Answer.YES, len(loose))
    assert set(board.copper(locked=True)) == set(right) and board.copper(locked=False) == {}
    again = board.blocks()
    assert (again.answer, [one.what for one in again.skipped]) == (Answer.YES, ["block right"])
    assert board.route_all().answer is Answer.YES
    assert board.held_by("right") == right
    assert set(board.held_by("left")) | set(right) == set(board.copper(locked=True))
    report = drc(board.pcb, schematic_parity=False)
    assert (report.errors, report.unconnected_items) == (0, ())


@pytest.mark.parametrize("nameless", [False, True])
def test_a_block_ungrouped_in_kicad_is_cleared_and_routed_again(
    krt: KrtSettings, tmp_path: Path, nameless: bool
) -> None:
    """With ``nameless`` the group is first renamed to the bare prefix, whose refusal says to ungroup it."""
    board = _Board(tmp_path, krt, _NETS)
    assert board.blocks().answer is Answer.YES
    right = set(board.held_by("right"))
    if nameless:
        board.rewrite('(group "block:left"', '(group "block:"')
        with pytest.raises(InputError, match="names no block; ungroup it in KiCad"):
            board.blocks()
    board.rewrite(board.item('(group "block:"' if nameless else '(group "block:left"'), "")
    with pytest.raises(InputError, match=r"by net: A \(\d+\); .* --clear-loose"):
        board.blocks()

    assert set(_deleted(board.clear_loose())) == {"A"}
    assert set(board.copper(locked=True)) == right
    assert board.blocks().answer is Answer.YES
    assert set(board.copper(locked=True).values()) == {"A", "B"}
    assert board.route_all().answer is Answer.YES


def test_the_mcp_tool_writes_a_block_and_takes_it_away(krt: KrtSettings, tmp_path: Path) -> None:
    board = _Board(tmp_path, krt, _NETS)

    def call(**request: object) -> ToolCall:
        return ToolCall("board_route_blocks", {"board": str(board.pcb), "request": request})

    calls = [call(netlist=board.netlist, blocks=["left"]), call(clear_loose=True), call(remove=["left"])]
    env = {"KICAD_SKILL___KRT__CACHE_DIR": str(krt.cache_dir)}
    _, replies = mcp_session(calls, errlog=tmp_path / "server.err", extra_env=env)
    assert [reply.is_error for reply in replies] == [False] * 3, [reply.text for reply in replies]
    routed, cleared, removed = (reply.envelope for reply in replies)
    assert (routed["answer"], routed["data"]["write"]["verdict"]) == ("yes", "allow_with_backup")
    (block,) = routed["data"]["blocks"]
    assert (block["name"], block["written"], block["faults"], block["tracks"] > 0) == ("left", True, [], True)
    assert (cleared["answer"], cleared["data"]["deleted"]) == ("yes", [])
    (taken,) = removed["data"]["removed"]
    assert (removed["answer"], taken["name"], taken["tracks"]) == ("yes", "left", block["tracks"])
    assert board.copper(locked=True) == {}


def _ring(pad: PadView, net: str) -> list[str]:
    """Tracks of ``net`` round an SMD pad on both layers, joined by a via: no fill, track or via gets in."""
    (x, y), (w, h) = (pad.centre.x, pad.centre.y), (pad.size[0] / 2 + 0.45, pad.size[1] / 2 + 0.45)
    corners = [(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)]
    sides = [
        (layer, a, b) for layer in ("F.Cu", "B.Cu") for a, b in zip(corners, [*corners[1:], corners[0]], strict=True)
    ]
    ends = [*sides, ("F.Cu", (x + w, y), (x + w + 1.9, y))]  # the last one joins the part's other pad, on ``net``
    tracks = [
        f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.25) (layer "{layer}") (net "{net}")'
        f' (uuid "{ident(f"ring{i}")}"))\n'
        for i, (layer, a, b) in enumerate(ends)
    ]
    via = f'\t(via (at {x - w} {y - h}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}")'
    return [*tracks, f'{via} (uuid "{ident("ringvia")}"))\n']


def test_a_project_that_ignores_open_links_gets_the_faults_one_with_the_defaults_gets(
    krt: KrtSettings, tmp_path: Path
) -> None:
    """R1's pad on ``A`` stands in a keep-out, so the block's net cannot be joined."""

    def verdict(severity: str) -> dict[str, list[str]]:
        board = _Board(tmp_path / severity, krt, _NETS)
        text = board.pcb.read_text(encoding="utf-8")
        (pad,) = [pad for pad in read_board(text).footprint("R1").pads if pad.net == "A"]
        fence = keepout_item(regular_polygon(pad.centre, 1.5, 8), COPPER_LAYERS, name="fence")
        board.pcb.write_text(insert_items(text, [fence]), encoding="utf-8")
        rules = {"board": {"design_settings": {"rule_severities": {"unconnected_items": severity}}}}
        project = board.pcb.with_suffix(".kicad_pro")
        project.write_text(json.dumps(rules), encoding="utf-8")
        outcome = board.blocks()
        assert isinstance(outcome.data, RouteBlocksData)
        assert json.loads(project.read_text(encoding="utf-8")) == rules
        return {block.name: [fault.message for fault in block.faults] for block in outcome.data.blocks}

    ignored = verdict("ignore")
    assert "not connected inside the block: A" in ignored["left"]
    assert ignored == verdict("error")


def test_a_block_is_routed_round_the_slot_a_part_beside_it_draws(krt: KrtSettings, tmp_path: Path) -> None:
    """The slot lies across the straight way from R1 to R2. The part is in no block."""
    slot = (
        f'\t(footprint "Lib:SLOT" (layer "F.Cu") (uuid "{ident("J1")}") (at 17 15.8)\n'
        '\t\t(property "Reference" "J1" (at 0 -4) (layer "F.Fab"))\n'
        '\t\t(fp_rect (start -1 -3) (end 1 3) (layer "F.CrtYd") (stroke (width 0.05) (type solid)) (fill no))\n'
        '\t\t(fp_rect (start -0.5 -2.5) (end 0.5 2.5) (layer "Edge.Cuts") (stroke (width 0.05) (type solid))))\n'
    )
    board = _Board(tmp_path, krt, _NETS)
    board.pcb.write_text(insert_items(board.pcb.read_text(encoding="utf-8"), [slot]), encoding="utf-8")
    outcome = board.blocks()
    assert isinstance(outcome.data, RouteBlocksData)
    assert [(block.name, block.faults, block.written) for block in outcome.data.blocks] == [
        ("left", [], True),
        ("right", [], True),
    ]
    assert outcome.data.drc.errors == 0
    assert '(layer "Edge.Cuts")' in board.item('"Lib:SLOT"')
    hole = Box(16.5, 13.3, 17.5, 18.3).polygon()
    tracks = [track for track in read_board(board.pcb.read_text(encoding="utf-8")).tracks if track.net == "A"]
    gaps = [segment_distance(t.start, t.end, a, b) for t in tracks for a, b in hole.edges()]
    assert tracks
    assert min(gaps) > 0.5


@pytest.mark.parametrize("walled", [True, False])
def test_a_ground_pad_a_block_walls_in_is_its_fault_though_no_pour_joined_the_pad_before(
    krt: KrtSettings, tmp_path: Path, walled: bool
) -> None:
    """Without a ground zone every ground pad is open before the run. The run without the wall is the control."""
    size = "Resistor_SMD:R_1206_3216Metric"
    parts = [Placed(ref, x, y, size) for ref, x, y in (("R1", 15, 15), ("R2", 15, 22), ("R3", 40, 15), ("R4", 40, 22))]
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(with_nets(board_text(parts), _NETS), encoding="utf-8")
    (pad,) = (pad for pad in read_board(pcb.read_text(encoding="utf-8")).footprint("R1").pads if pad.number == "1")
    real = router_tools(krt)

    def router(copy: Path, args: Sequence[str], /) -> KrtRun:
        run = real.router(copy, args)
        if walled and "A" in args:
            copy.write_text(insert_items(copy.read_text(encoding="utf-8"), _ring(pad, "A")), encoding="utf-8")
        return run

    request = RouteBlocksInput(netlist=str(netlist_file(tmp_path / "b.net", BLOCKS)), margin=2.0)
    outcome = route_blocks(pcb, request, tools=lambda: replace(real, router=router))
    assert isinstance(outcome.data, RouteBlocksData)
    said = {block.name: [fault.message for fault in block.faults] for block in outcome.data.blocks}
    cut_off = ["cut off their pour after the trial ground repair: R1.1"] if walled else []
    assert said == {"left": cut_off, "right": []}
    assert [block.written for block in outcome.data.blocks] == [not walled, True]
    assert route_board_ordered(pcb, order=OrderRequest(), settings=krt).answer is Answer.YES


def _supply_board(pcb: Path, jack: float, box: tuple[int, int, int, int]) -> None:
    """R1 and R2 are the block, joined by ``A``; ``+5V`` joins J1, whose x is ``jack``, and J2 by a pour in ``box``."""
    size = "Resistor_SMD:R_1206_3216Metric"
    spots = (("R1", 25, 15), ("R2", 25, 24), ("J1", jack, 19.5), ("J2", 45, 19.5))
    ends = {"R1": ("GND", "A"), "R2": ("GND", "A"), "J1": ("+5V", "GND"), "J2": ("+5V", "GND")}
    nets = {(ref, number): net for ref, pair in ends.items() for number, net in zip("12", pair, strict=True)}
    x0, y0, x1, y1 = box
    supply = (
        f'\t(zone (net "+5V") (layer "F.Cu") (uuid "{ident("supply")}") (name "pour +5V") (hatch edge 0.5) (priority 3)'
        "\n\t\t(connect_pads (clearance 0.3)) (min_thickness 0.25)"
        " (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5))\n"
        f"\t\t(polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))\n"
    )
    text = board_text([Placed(ref, x, y, size) for ref, x, y in spots])
    pcb.write_text(insert_items(with_nets(text, nets), [_POUR, supply]), encoding="utf-8")


def _open_nets(pcb: Path) -> frozenset[str]:
    report = drc(pcb, schematic_parity=False, refill_zones=True)
    return item_nets(item.description for link in report.unconnected_items for item in link.items)


def test_a_supply_pour_a_block_cuts_is_named_and_route_all_joins_it_again(krt: KrtSettings, tmp_path: Path) -> None:
    """The pour is a strip across the only straight way from R1 to R2; J1 and J2 are in no block."""
    pcb = tmp_path / "b.kicad_pcb"
    _supply_board(pcb, 6, (5, 18, 46, 21))
    assert "+5V" not in _open_nets(pcb)
    request = RouteBlocksInput(netlist=str(netlist_file(tmp_path / "b.net", {"R1": "left", "R2": "left"})))
    outcome = route_blocks(pcb, request, tools=lambda: router_tools(krt))
    assert isinstance(outcome.data, RouteBlocksData)
    assert "+5V" in _open_nets(pcb), "the block's track must cut the pour, or this shows nothing"
    assert (outcome.answer, outcome.data.nets_left_for_route_all) == (Answer.YES, ["+5V"])
    assert route_board_ordered(pcb, order=OrderRequest(), settings=krt).answer is Answer.YES
    assert _open_nets(pcb) == frozenset()


def test_a_supply_pad_a_block_walls_in_is_its_fault(krt: KrtSettings, tmp_path: Path) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    _supply_board(pcb, 21, (5, 5, 50, 45))
    parts = read_board(pcb.read_text(encoding="utf-8"))
    (pad,) = (pad for pad in parts.footprint("J1").pads if pad.net == "+5V")
    (own,) = (pad for pad in parts.footprint("R1").pads if pad.net == "A")
    # the ring's last track would end on J1's other pad: it is joined to R1 by the back layer instead
    wall = [item for item in _ring(pad, "A") if ident("ring8") not in item]
    x, y, corner = own.centre.x, own.centre.y, (pad.centre.x + pad.size[0] / 2, pad.centre.y - pad.size[1] / 2 - 0.45)
    wall += [
        f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.25) (layer "B.Cu") (net "A")'
        f' (uuid "{ident(name)}"))\n'
        for name, a, b in (("way1", corner, (x, corner[1])), ("way2", (x, corner[1]), (x, y)))
    ]
    wall.append(
        f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A") (uuid "{ident("wayvia")}"))\n'
    )
    real = router_tools(krt)

    def router(copy: Path, args: Sequence[str], /) -> KrtRun:
        run = real.router(copy, args)
        if "A" in args:
            copy.write_text(insert_items(copy.read_text(encoding="utf-8"), wall), encoding="utf-8")
        return run

    before = pcb.read_bytes()
    netlist = str(netlist_file(tmp_path / "b.net", {"R1": "left", "R2": "left"}))
    tools = replace(real, router=router)
    outcome = route_blocks(pcb, RouteBlocksInput(netlist=netlist, margin=7.0), tools=lambda: tools)
    assert isinstance(outcome.data, RouteBlocksData)
    (block,) = outcome.data.blocks
    says = "opens connections the board had, and the trial does not join them again: +5V (J1.1)"
    assert [fault.message for fault in block.faults] == [says]
    assert (outcome.answer, pcb.read_bytes()) == (Answer.NO, before)
    assert route_board_ordered(pcb, order=OrderRequest(), settings=krt).answer is Answer.YES


_HEAT_PARTS = [
    Placed("U1", 20, 20, "Package_TO_SOT_SMD:SOT-223"),
    Placed("R1", 30, 20),
    Placed("R2", 12, 38),
    Placed("R3", 42, 26),
    Placed("R4", 27, 38),
]
#: ``SIG`` runs from one side of the tab's cooling area to the other, ``VOUT`` from the tab to a pad inside it.
_HEAT_NETS = {
    ("U1", "1"): "GND",
    ("U1", "3"): "SIG",
    ("U1", "4"): "VOUT",
    ("R1", "1"): "VOUT",
    ("R1", "2"): "X",
    ("R2", "1"): "GND",
    ("R2", "2"): "SIG",
    ("R3", "1"): "SIG",
    ("R3", "2"): "X",
    ("R4", "1"): "Y",
    ("R4", "2"): "GND",
}


@pytest.mark.parametrize("blocks_first", [False, True])
def test_a_block_keeps_out_of_the_cooling_area_route_all_gives_its_heat_part(
    krt: KrtSettings, tmp_path: Path, blocks_first: bool
) -> None:
    """The run without blocks is the control: what ``route all`` leaves then is not the block's doing."""
    pcb, roles = tmp_path / "b.kicad_pcb", tmp_path / "roles.toml"
    text = insert_items(with_nets(board_text(_HEAT_PARTS), _HEAT_NETS), [_POUR])
    pcb.write_text(text, encoding="utf-8")
    roles.write_text('heat_sources = ["U1"]\n', encoding="utf-8")
    if blocks_first:
        netlist = netlist_file(tmp_path / "b.net", {part.ref: "power" for part in _HEAT_PARTS})
        args = RouteBlocksInput(netlist=str(netlist), roles=str(roles))
        outcome = route_blocks(pcb, args, tools=lambda: router_tools(krt))
        assert isinstance(outcome.data, RouteBlocksData)
        (block,) = outcome.data.blocks
        assert (outcome.answer, block.nets, block.faults) == (Answer.YES, ["SIG", "VOUT", "X"], [])
        assert "cooling" not in pcb.read_text(encoding="utf-8")
        report = drc(pcb, schematic_parity=False)
        still_open = item_nets(item.description for link in report.unconnected_items for item in link.items)
        assert outcome.data.nets_left_for_route_all == sorted(still_open - {"GND"})
    routed = route_board_ordered(pcb, order=order_request(RouteRules(), roles_file=str(roles)), settings=krt)
    assert routed.answer is Answer.YES
    report = drc(pcb, schematic_parity=False)
    assert (report.errors, report.unconnected_items) == (0, ())


def test_cooling_copper_of_an_earlier_route_all_is_replaced_and_does_not_stop_the_next_one(
    krt: KrtSettings, tmp_path: Path
) -> None:
    """``route all``, the way back to blocks, and ``route all`` twice more, each written without an error."""
    pcb, roles = tmp_path / "b.kicad_pcb", tmp_path / "roles.toml"
    pcb.write_text(insert_items(with_nets(board_text(_HEAT_PARTS), _HEAT_NETS), [_POUR]), encoding="utf-8")
    roles.write_text('heat_sources = ["U1"]\n', encoding="utf-8")
    netlist = str(netlist_file(tmp_path / "b.net", {part.ref: "power" for part in _HEAT_PARTS}))

    def blocks(**args: object) -> Answer:
        return route_blocks(pcb, RouteBlocksInput.model_validate(args), tools=lambda: router_tools(krt)).answer

    def route_all() -> tuple[Answer, int, int, list[str], int]:
        routed = route_board_ordered(pcb, order=order_request(RouteRules(), roles_file=str(roles)), settings=krt)
        report = drc(pcb, schematic_parity=False)
        text = pcb.read_text(encoding="utf-8")
        names = sorted(re.findall(r'\(name "kicad_skill:([^"]*)"\)', text))
        vias = sum(item.net == "VOUT" and item.kind == "via" for item in copper_items(text))
        return routed.answer, report.errors, len(report.unconnected_items), names, vias

    assert blocks(netlist=netlist, roles=str(roles)) is Answer.YES
    clean = (Answer.YES, 0, 0, ["cooling U1", "cooling U1", "cooling-keepout U1"])
    assert route_all()[:4] == clean
    assert blocks(remove=["power"]) is Answer.YES
    assert blocks(clear_loose=True) is Answer.YES
    assert blocks(netlist=netlist, roles=str(roles)) is Answer.YES
    again = route_all()
    assert again[:4] == clean
    assert route_all() == again, "no zone and no thermal via is laid a second time"


def _thermal_vias(outcome: Outcome) -> list[int]:
    assert isinstance(outcome.data, RouteData), outcome.data
    assert outcome.data.order is not None
    return [cooling.vias for cooling in outcome.data.order.cooling]


def test_route_all_lays_thermal_vias_no_nearer_than_the_boards_hole_rule(krt: KrtSettings, tmp_path: Path) -> None:
    """More of them stand beside the tab where the rule leaves room; KiCad finds no hole too near in either case."""
    roles = tmp_path / "roles.toml"
    roles.write_text('heat_sources = ["U1"]\n', encoding="utf-8")

    def laid(gap: float) -> tuple[int, float]:
        pcb = tmp_path / f"b{gap:g}".replace(".", "_") / "b.kicad_pcb"
        pcb.parent.mkdir()
        pcb.write_text(insert_items(with_nets(board_text(_HEAT_PARTS), _HEAT_NETS), [_POUR]), encoding="utf-8")
        rules = {"board": {"design_settings": {"rules": {"min_hole_to_hole": gap}}}}
        pcb.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
        order = order_request(RouteRules(), roles_file=str(roles))
        routed = route_board_ordered(pcb, order=order, settings=krt)
        report = drc(pcb, schematic_parity=False)
        assert (routed.answer, report.errors) == (Answer.YES, 0)
        again = reroute_part(pcb, PartReroute("R3", order, keep_partial=True), settings=krt)
        assert _thermal_vias(again) == _thermal_vias(routed)
        assert not [found for found in report.violations if found.type == "hole_to_hole"]
        places = [via.position for via in read_board(pcb.read_text(encoding="utf-8")).vias if via.net == "VOUT"]
        return len(places), min(math.dist((a.x, a.y), (b.x, b.y)) for a, b in combinations(places, 2))

    (many, near), (few, far) = laid(0.5), laid(0.7)
    assert near == pytest.approx(0.6 * 2**0.5, abs=1e-3)
    assert far >= 1.0 - 1e-6
    assert many > few


def test_blocks_on_a_ground_without_a_zone_pass_and_get_no_pour(krt: KrtSettings, tmp_path: Path) -> None:
    """``route all`` draws the pour itself; the blocks pass here, and no pour is on the board they are written to."""
    board = _Board(tmp_path, krt, _NETS)
    board.pcb.write_text(board.pcb.read_text(encoding="utf-8").replace(_POUR, ""), encoding="utf-8")
    outcome = board.blocks()
    assert (outcome.answer, outcome.skipped) == (Answer.YES, ())
    assert "(zone" not in board.pcb.read_text(encoding="utf-8")
    assert board.route_all().answer is Answer.YES


def _finished(folder: Path, krt: KrtSettings) -> _Board:
    """The two-block board with both blocks and ``LINK`` between them routed, clean."""
    board = _Board(folder, krt, _NETS)
    assert board.blocks().answer is Answer.YES
    assert board.route_all().answer is Answer.YES
    assert _faults(board.pcb) == (0, 0)
    return board


def _faults(pcb: Path) -> tuple[int, int]:
    """The open links and the errors of KiCad's DRC, the pours filled anew."""
    report = drc(pcb, schematic_parity=False, refill_zones=True)
    return len(report.unconnected_items), report.errors


def _apply(board: _Board, move: BlockMove | PartMove) -> MovesData:
    order = OrderRequest(given=GivenRoles(blocks=BLOCKS))
    outcome = apply_board_moves(board.pcb, MovesRequest((move,), order, keep=Keep.ALWAYS), settings=board.krt)
    assert isinstance(outcome.data, MovesData)
    assert outcome.answer is Answer.YES, outcome.data.not_written
    return outcome.data


def _left_pads(board: _Board) -> list[tuple[float, float]]:
    read = read_board(board.pcb.read_text(encoding="utf-8"))
    return [(pad.centre.x, pad.centre.y) for ref in ("R1", "R2") for pad in read.footprint(ref).pads]


def test_a_block_turned_and_shifted_takes_its_tracks_along_and_leaves_a_clean_board(
    krt: KrtSettings, tmp_path: Path
) -> None:
    """Where the copper belongs is read off the block's pads, which the footprints place, not off the move."""
    board = _finished(tmp_path, krt)
    pads, copper, left, right = (
        _left_pads(board),
        places(board.pcb.read_text(encoding="utf-8")),
        board.held_by("left"),
        board.held_by("right"),
    )
    data = _apply(board, BlockMove(block="left", shift=(4, 1.5), rotate=90))
    assert (sorted(data.moved), data.blocks) == (["R1", "R2"], [])

    now = _left_pads(board)
    # a quarter turn on KiCad's downward y axis takes (x, y) to (y, -x); the first pad gives the rest of the motion
    dx, dy = now[0][0] - pads[0][1], now[0][1] + pads[0][0]

    def carried(x: float, y: float) -> tuple[float, float]:
        return y + dx, dy - x

    assert [carried(*pad) for pad in pads] == [pytest.approx(pad, abs=1e-4) for pad in now]
    moved = places(board.pcb.read_text(encoding="utf-8"))
    assert left and set(board.held_by("left")) == set(left)
    for uuid in left:
        assert [carried(*point) for point in copper[uuid]] == [pytest.approx(point, abs=1e-4) for point in moved[uuid]]
    assert board.held_by("right") == right
    assert _faults(board.pcb) == (0, 0)

    text = board.pcb.read_text(encoding="utf-8")
    for uuid, now_at in board.held_by("left").items():
        assert text.count(now_at) == 1
        text = text.replace(now_at, left[uuid])
    board.pcb.write_text(text, encoding="utf-8")
    assert _faults(board.pcb) != (0, 0), "the control: the same board with the tracks where they were"


def test_a_part_of_a_block_moved_alone_has_its_block_routed_again_and_leaves_a_clean_board(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = _finished(tmp_path, krt)
    left, right = board.held_by("left"), board.held_by("right")
    data = _apply(board, PartMove("R2", shift=(3, 2)))
    assert [(block.name, block.nets, block.faults, block.written) for block in data.blocks] == [
        ("left", ["A"], [], True)
    ]
    again = board.held_by("left")
    assert again and not set(again) & set(left)
    assert {net for uuid, net in board.copper(locked=True).items() if uuid in again} == {"A"}
    assert board.held_by("right") == right
    assert block_groups(board.pcb.read_text(encoding="utf-8"), BLOCKS).findings == ()
    assert _faults(board.pcb) == (0, 0)


@pytest.mark.parametrize(("dy", "written"), [(-3.0, False), (3.0, True)], ids=["away", "nearer"])
def test_a_move_straight_after_route_blocks_is_judged_by_what_the_move_gains(
    krt: KrtSettings, tmp_path: Path, dy: float, *, written: bool
) -> None:
    """``LINK`` between the blocks is open still. Either move has it routed, which is no gain of the move."""
    board = _Board(tmp_path, krt, _NETS)
    assert board.blocks().answer is Answer.YES
    before = board.pcb.read_bytes()
    order = OrderRequest(given=GivenRoles(blocks=BLOCKS))
    request = MovesRequest((BlockMove(block="left", shift=(0, dy)),), order, keep=Keep.BETTER)
    outcome = apply_board_moves(board.pcb, request, settings=board.krt)
    data = outcome.data
    assert isinstance(data, MovesData) and data.after is not None
    assert (data.before.unconnected, data.after.unconnected) == (1, 0), "the premise: the move closes LINK"
    assert (outcome.answer is Answer.YES, board.pcb.read_bytes() != before) == (written, written), data.not_written
    assert data.unmoved is not None and data.unmoved.unconnected == 0
    assert (data.after.cost < data.unmoved.cost) is written


def test_board_move_of_a_part_of_a_block_is_judged_as_apply_moves_judges_it_and_kept_on_request(
    krt: KrtSettings, tmp_path: Path
) -> None:
    """R1 turned round has its pad on ``A`` on the far side, so the net gets longer. ``LINK`` is open before."""
    board = _Board(tmp_path, krt, _NETS)
    assert board.blocks().answer is Answer.YES
    before = board.pcb.read_bytes()
    order = order_request(RouteRules(), netlist_file=board.netlist)
    turned = (PartMove("R1", rotate=180, caps_along=False),)
    listed = apply_board_moves(board.pcb, MovesRequest(turned, order, keep=Keep.BETTER), settings=board.krt).data
    assert isinstance(listed, MovesData) and listed.after is not None and not listed.kept

    def move(keep: Keep) -> BlockPartMoveData:
        again = RouteAgainInput(netlist=board.netlist, keep=keep)
        turn = FootprintMove("R1", rotate=180)
        data = move_board_footprint(board.pcb, move=turn, again=again, settings=lambda: board.krt).data
        assert isinstance(data, BlockPartMoveData)
        return data

    refused = move(Keep.BETTER)
    assert (refused.kept, board.pcb.read_bytes()) == (False, before), refused.not_written
    scores = (refused.moves.before, refused.moves.after, refused.moves.unmoved)
    assert scores == (listed.before, listed.after, listed.unmoved)
    assert refused.not_written == listed.not_written
    assert listed.not_written.endswith("; keep always (--keep always) writes it all the same")

    kept = move(Keep.ALWAYS)
    assert (kept.kept, kept.moves.after, [block.faults for block in kept.moves.blocks]) == (True, listed.after, [[]])
    assert read_board(board.pcb.read_text(encoding="utf-8")).footprint("R1").angle == 180
    assert block_groups(board.pcb.read_text(encoding="utf-8"), BLOCKS).findings == ()
