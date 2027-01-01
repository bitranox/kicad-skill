"""KiCadRoutingTools for real: built from its pinned commit once per session, then routing real boards.

The build goes into a cache that is fresh for each test run, so it proves the whole provisioning
path (fetch, uv environment, cargo build, manifest) every run. The board scenario is the user's: route a board,
turn a part, delete its nets' copper, route them again at a wider track, and check that only those
nets changed. Skipped, saying so, only when cargo is missing; a missing git or uv fails.
"""

from __future__ import annotations

import itertools
import json
import math
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from block_fixtures import ident
from board_fixtures import (
    HAVE_REAL_BOARD,
    REAL_BOARD_SKIP_REASON,
    RING_NETS,
    Placed,
    board_text,
    copy_real_board,
    needs_cli_and_footprints,
    ring_board,
)
from cli_helpers import cli
from kicad_fixtures import kicad_cli
from krt_fixtures import cargo_missing
from review_agent import judge_line, stand_in
from ring_block_fixtures import ring_track
from role_fixtures import netlist_file
from test_board_draw_kicad import NETS
from text_fixtures import with_printed_texts

from kicad_skill.adapters.kicad_cli.runner import run_tool
from kicad_skill.adapters.krt.placer import NearPin, PlacerOptions, groups_document, placed_seeds
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.board_score import MoveScore
from kicad_skill.adapters.operations.board_steer import SteerData, steer_board_routes
from kicad_skill.adapters.operations.clear_loose import clear_loose
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.llm_repair import LlmRepairRequest
from kicad_skill.adapters.operations.llm_runner import AgentSettings
from kicad_skill.adapters.operations.place_auto import (
    LabelData,
    PlaceData,
    PlaceRequest,
    label_run,
    place_board_auto,
    place_request,
    placer_options,
)
from kicad_skill.adapters.operations.place_guard import tracks_in_the_way
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.placement_review import ReviewData, ReviewRequest, review_placement
from kicad_skill.adapters.operations.proposal import ChangeCall, encode_changes
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.route_order import PartReroute, reroute_part, route_board_ordered
from kicad_skill.adapters.operations.routing import route_board, route_setup
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput, PlaceAutoInput, SteerInput
from kicad_skill.adapters.operations.routing_results import KrtBuildData, RouteData
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.groups import PlacementGroup
from kicad_skill.domain.pcb.lint_support import HOLE_KEEPOUT, PAD_EDGE_DISTANCE
from kicad_skill.domain.pcb.moves import PartMove, apply_moves, labels_to_place, nearest_fit
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.pcb.polygon import Box, Point, point_polygon_distance
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.silk import SilkLimits
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.placement import FootprintMove, move_footprint
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import PowerNet, RouteAction, RouteRequest, RouteRules, RouteScope, ScopeKind
from kicad_skill.domain.routing.steer import KeepOut
from kicad_skill.domain.schematic.netlist import parse_netlist
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.geometry import TrackView
    from kicad_skill.domain.sexpr import Span


pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]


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


SMD_R = "Resistor_SMD:R_1206_3216Metric"

#: Four SMD resistors, each with one pad on GND, joined in pairs by the signals A and B.
POUR_NETS: dict[tuple[str, str], str] = {
    ("R1", "1"): "GND",
    ("R1", "2"): "A",
    ("R2", "1"): "A",
    ("R2", "2"): "GND",
    ("R3", "1"): "GND",
    ("R3", "2"): "B",
    ("R4", "1"): "B",
    ("R4", "2"): "GND",
}

#: R3 at (15, 35): a closed ring of B tracks on F.Cu round its GND pad 1 (at x 13.5375), through its pad 2.
RING = ((10.5, 32.0), (16.4625, 32.0), (16.4625, 38.0), (10.5, 38.0))


#: Over the ring, on B.Cu: no pour, so the island the ring cuts out of the front pour has no copper under it.
NO_BACK_POUR = (
    '\t(zone (layers "B.Cu") (name "no pour under the ring") (keepout (tracks allowed) (vias allowed) (pads allowed)'
    " (copperpour not_allowed) (footprints allowed))"
    " (polygon (pts (xy 9.5 31) (xy 17.5 31) (xy 17.5 39) (xy 9.5 39))))\n"
)


def _pour_board(path: Path, *, ring: bool, back_pour: bool = True) -> Path:
    parts = [
        Placed("R1", 15, 15, SMD_R),
        Placed("R2", 40, 15, SMD_R),
        Placed("R3", 15, 35, SMD_R),
        Placed("R4", 40, 35, SMD_R),
    ]
    text = board_text(parts)
    footprints = [item for item in spans(text).items if item.head == "footprint"]
    inserts = [
        (pad.end - 1, f' (net "{POUR_NETS[_ref_of(footprint), pad.items[1].text]}")')
        for footprint in footprints
        for pad in footprint.items
        if pad.head == "pad"
    ]
    for at, insert in sorted(inserts, reverse=True):
        text = text[:at] + insert + text[at:]
    if ring:
        tracks = [
            f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.25) (layer "F.Cu") (net "B"))\n'
            for a, b in zip(RING, (*RING[1:], RING[0]), strict=True)
        ]
        text = insert_items(text, tracks)
    if not back_pour:
        text = insert_items(text, [NO_BACK_POUR])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _ref_of(footprint: Span) -> str:
    return next(i.items[2].text for i in footprint.items if i.head == "property" and i.items[1].text == "Reference")


def _ordered(board: Path, settings: KrtSettings) -> RouteData:
    outcome = route_board_ordered(board, order=OrderRequest(), settings=settings)
    assert isinstance(outcome.data, RouteData)
    assert all(run.returncode == 0 for run in outcome.data.runs), [run.log for run in outcome.data.runs]
    return outcome.data


def test_ground_the_pour_reaches_everywhere_is_routed_with_no_track(krt: KrtSettings, tmp_path: Path) -> None:
    board = _pour_board(tmp_path / "pour" / "pour.kicad_pcb", ring=False)
    data = _ordered(board, krt)
    assert data.order is not None
    assert [p.name for p in data.order.passes] == ["signal"]
    assert data.order.pours == ["GND"]
    assert data.order.ground_open_after_fill == {}
    assert data.order.stitch_vias == {}
    assert data.order.ground_tracks == 0
    assert data.drc is not None
    assert (data.drc.unconnected, data.drc.errors) == (0, 0)
    assert data.write is not None


def test_an_island_over_the_back_pour_is_joined_by_one_via_and_no_track(krt: KrtSettings, tmp_path: Path) -> None:
    board = _pour_board(tmp_path / "stitch" / "stitch.kicad_pcb", ring=True)
    data = _ordered(board, krt)
    assert data.order is not None
    assert [p.name for p in data.order.passes] == ["signal"]
    assert data.order.ground_open_after_fill == {"GND": 1}
    # two vias: the back pour touches no pad or via of GND on this all-SMD board, so one joins it to the front
    # pour and one joins the island to it
    assert data.order.stitch_vias == {"GND": 2}
    assert data.order.ground_tracks == 0
    assert data.drc is not None
    assert (data.drc.unconnected, data.drc.errors) == (0, 0)
    geo = read_board(board.read_text(encoding="utf-8"))
    stitches = [v.position for v in geo.vias if v.net == "GND"]
    assert len(stitches) == 2
    assert sum(Box(10.5, 32.0, 16.4625, 38.0).contains(p) for p in stitches) == 1


def test_a_ground_pad_the_pour_cannot_reach_is_the_only_ground_routed(krt: KrtSettings, tmp_path: Path) -> None:
    board = _pour_board(tmp_path / "island" / "island.kicad_pcb", ring=True, back_pour=False)
    data = _ordered(board, krt)
    assert data.order is not None
    assert [p.name for p in data.order.passes] == ["signal", "ground GND"]
    assert data.order.ground_open_after_fill == {"GND": 1}
    assert data.order.stitch_vias == {"GND": 1}  # the floating back pour, joined to the front one
    assert data.drc is not None
    assert (data.drc.unconnected, data.drc.errors) == (0, 0)
    geo = read_board(board.read_text(encoding="utf-8"))
    inside = Box(10.5, 32.0, 16.4625, 38.0)
    # the ground pass leaves the ring on B.Cu and comes back up just past it; the one stitch via lies elsewhere
    reach = Box(9.5, 31.0, 17.5, 39.0)
    vias = [v.position for v in geo.vias if v.net == "GND"]
    points = [p for t in geo.tracks if t.net == "GND" for p in (t.start, t.end)]
    points += [v for v in vias if reach.contains(v)]
    pads = [pad.outline.box for fp in geo.footprints for pad in fp.pads if pad.net == "GND"]
    assert any(inside.contains(p) for p in points), "the island-cut pad was not routed"
    assert all(reach.contains(p) or any(box.contains(p) for box in pads) for p in points), points
    assert len(vias) - sum(reach.contains(v) for v in vias) == data.order.stitch_vias["GND"]


def test_a_turned_part_is_routed_again_with_the_pour_drawn_anew_and_the_rest_left_alone(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = _pour_board(tmp_path / "turn" / "turn.kicad_pcb", ring=False)
    _ordered(board, krt)
    routed = board.read_text(encoding="utf-8")
    board.write_text(move_footprint(routed, "R1", rotate=180).text, encoding="utf-8")
    outcome = reroute_part(board, PartReroute("R1", OrderRequest()), settings=krt)
    data = outcome.data
    assert isinstance(data, RouteData), data
    assert all(run.returncode == 0 for run in data.runs), [run.log for run in data.runs]
    assert data.drc is not None
    assert (data.drc.unconnected, data.drc.errors) == (0, 0)
    assert data.order is not None
    assert data.order.pours == ["GND"]
    assert {change.net for change in data.changed_nets} <= {"A", "GND"}
    final = board.read_text(encoding="utf-8")
    assert final.count('"kicad_skill:pour GND"') == 2  # one per copper layer, the old ones gone
    before, after = read_board(routed), read_board(final)
    assert [t for t in after.tracks if t.net == "B"] == [t for t in before.tracks if t.net == "B"]


def test_the_pour_and_the_vias_of_a_ground_the_file_escapes_join_it_in_route_all_and_after_a_move(
    krt: KrtSettings, tmp_path: Path
) -> None:
    """The board of the island test, its ground shown ``PWR/GND``: every item stays on the net the file holds."""
    board = _pour_board(tmp_path / "escaped" / "escaped.kicad_pcb", ring=True)
    board.write_text(board.read_text(encoding="utf-8").replace('"GND"', '"PWR{slash}GND"'), encoding="utf-8")
    routed = _ordered(board, krt)
    assert routed.order is not None and routed.drc is not None
    assert (routed.order.stitch_vias, routed.drc.unconnected, routed.drc.errors) == ({"PWR/GND": 2}, 0, 0)

    board.write_text(move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text, encoding="utf-8")
    again = reroute_part(board, PartReroute("R1", OrderRequest()), settings=krt).data
    assert isinstance(again, RouteData), again
    assert again.order is not None and again.drc is not None
    assert (again.order.pours, again.drc.unconnected, again.drc.errors) == (["PWR/GND"], 0, 0)
    final = board.read_text(encoding="utf-8")
    assert '"kicad_skill:pour PWR/GND"' in final
    assert '(net "PWR/GND")' not in final


def test_the_parts_moved_along_with_a_part_are_routed_again_with_it(krt: KrtSettings, tmp_path: Path) -> None:
    """R3 (on net B) is turned too and named as moved along: without that, B would stay open."""
    board = _pour_board(tmp_path / "along" / "along.kicad_pcb", ring=False)
    _ordered(board, krt)
    turned = move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text
    board.write_text(move_footprint(turned, "R3", rotate=180).text, encoding="utf-8")
    outcome = reroute_part(board, PartReroute("R1", OrderRequest(), along=("R3",)), settings=krt)
    data = outcome.data
    assert isinstance(data, RouteData), data
    assert data.drc is not None
    assert (data.drc.unconnected, data.drc.errors) == (0, 0)
    changed = {change.net for change in data.changed_nets}
    assert {"A", "B"} <= changed <= {"A", "B", "GND"}


def _moves(board: Path, krt: KrtSettings, *moves: PartMove, keep: Keep = Keep.BETTER) -> tuple[str, MovesData]:
    outcome = apply_board_moves(board, MovesRequest(moves=moves, order=OrderRequest(), keep=keep), settings=krt)
    assert isinstance(outcome.data, MovesData), outcome.data
    return outcome.answer.value, outcome.data


def test_moves_that_repair_a_board_are_routed_and_written(krt: KrtSettings, tmp_path: Path) -> None:
    """R1 turned after routing leaves its tracks off its pads; turning it back and routing it again joins them."""
    board = _pour_board(tmp_path / "repair" / "repair.kicad_pcb", ring=False)
    _ordered(board, krt)
    board.write_text(move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text, encoding="utf-8")
    answer, data = _moves(board, krt, PartMove("R1", rotate=180))
    assert data.before.unconnected > 0
    assert data.after is not None
    assert (data.after.unconnected, data.after.drc_errors) == (0, 0)
    assert (answer, data.kept, data.moved) == ("yes", True, ["R1"])
    assert data.write is not None


def test_judge_moves_routes_a_routed_copy_again_and_keeps_the_repair(krt: KrtSettings, tmp_path: Path) -> None:
    """The repair above through ``board judge-moves``: a routed copy goes to apply-moves, its result nested."""
    board = _pour_board(tmp_path / "judge" / "judge.kicad_pcb", ring=False)
    _ordered(board, krt)
    board.write_text(move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text, encoding="utf-8")
    request = MovesRequest(moves=(PartMove("R1", rotate=180),), order=OrderRequest())
    outcome = judge_board_moves(board, request, settings=krt)
    data = outcome.data
    assert isinstance(data, JudgeData), data
    assert data.moves is not None
    assert data.moves.after is not None
    assert data.moves.before.unconnected > 0
    assert (data.moves.after.unconnected, data.moves.after.drc_errors) == (0, 0)
    assert (outcome.answer.value, data.routed, data.kept, data.moved) == ("yes", True, True, ["R1"])


def _review_broken(board: Path, krt: KrtSettings, tmp_path: Path, at: datetime) -> Path:
    """Review ``board`` with a stand-in agent that judges R1 turned back; the proposal folder it wrote."""
    tmp_path.mkdir()
    agent = stand_in(tmp_path, [judge_line([{"reference": "R1", "rotate": 180}], "a.json")])
    request = ReviewRequest(roles_file=None, settings=AgentSettings(agent=agent, timeout=3600.0))
    outcome = review_placement(board, request, settings=krt, now=lambda: at)
    data = outcome.data
    assert isinstance(data, ReviewData), data
    assert (outcome.answer.value, data.routed, data.kept, data.proposed) == ("yes", True, 1, 1)
    assert data.after is not None
    assert isinstance(data.after, MoveScore)
    assert (data.after.unconnected, data.after.drc_errors) == (0, 0)
    assert data.proposal is not None
    return Path(data.proposal)


def test_a_routed_review_is_applied_untrimmed_and_trimmed_then_accepted(
    krt: KrtSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1 turned 180 degrees after routing leaves its nets open; the agent's judge-moves call turns it back.

    The agent's ``kicad-skill board judge-moves`` runs in a subprocess, which reads the router build from the
    configuration: the environment names this run's build.
    """
    monkeypatch.setenv("KICAD_SKILL___KRT__CACHE_DIR", str(krt.cache_dir))
    board = _pour_board(tmp_path / "review" / "p.kicad_pcb", ring=False)
    _ordered(board, krt)
    board.write_text(move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text, encoding="utf-8")
    broken = board.read_bytes()

    first = _review_broken(board, krt, tmp_path / "first", datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone.utc))
    written = apply_review(first, settings=krt).data
    assert isinstance(written, ApplyReviewData), written
    assert (written.step, written.routed) == (ApplyStep.WRITTEN, True)
    assert board.read_bytes() == (first / board.name).read_bytes()

    board.write_bytes(broken)
    second = _review_broken(board, krt, tmp_path / "second", datetime(2026, 12, 9, 11, 0, 0, tzinfo=timezone.utc))
    turned_back = ChangeCall(moves=(PartMoveInput(reference="R1", rotate=-180.0),))
    (second / PROPOSAL_CHANGES).write_bytes(encode_changes([turned_back]))
    rejudged = apply_review(second, settings=krt).data
    assert isinstance(rejudged, ApplyReviewData), rejudged
    assert isinstance(rejudged.after, MoveScore)
    assert (rejudged.step, rejudged.after.unconnected, rejudged.after.drc_errors) == (ApplyStep.REJUDGED, 0, 0)
    assert board.read_bytes() == broken, "the trimmed list is stored, not written"
    accepted = apply_review(second, settings=krt, accept=True).data
    assert isinstance(accepted, ApplyReviewData), accepted
    assert accepted.step is ApplyStep.WRITTEN
    assert (
        read_board(board.read_text(encoding="utf-8")).footprint("R1").angle
        != read_board(broken.decode("utf-8")).footprint("R1").angle
    )


def test_a_trimmed_routed_list_is_moved_whole_then_routed_once_so_a_passing_overlap_does_not_stop_it(
    krt: KrtSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1 turned 180 degrees after routing leaves its nets open. The trimmed list first shifts R1 onto R2, then turns
    it back and shifts it home: only the end result is routed and judged, so the overlap between the calls stops
    nothing, and the repaired board is stored, then written with --accept."""
    monkeypatch.setenv("KICAD_SKILL___KRT__CACHE_DIR", str(krt.cache_dir))
    board = _pour_board(tmp_path / "whole" / "p.kicad_pcb", ring=False)
    _ordered(board, krt)
    angle = read_board(board.read_text(encoding="utf-8")).footprint("R1").angle
    board.write_text(move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text, encoding="utf-8")
    broken = board.read_bytes()
    proposal = _review_broken(board, krt, tmp_path / "review", datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc))
    onto_r2 = ChangeCall(moves=(PartMoveInput(reference="R1", shift=(25.0, 0.0)),))
    home = ChangeCall(moves=(PartMoveInput(reference="R1", rotate=-180.0, shift=(-25.0, 0.0)),))
    (proposal / PROPOSAL_CHANGES).write_bytes(encode_changes([onto_r2, home]))
    rejudged = apply_review(proposal, settings=krt).data
    assert isinstance(rejudged, ApplyReviewData), rejudged
    assert rejudged.step is ApplyStep.REJUDGED, rejudged.step
    assert isinstance(rejudged.before, MoveScore)
    assert isinstance(rejudged.after, MoveScore)
    assert rejudged.before.unconnected > 0, "the premise: the board as given has R1's nets open"
    assert (rejudged.after.unconnected, rejudged.after.drc_errors) == (0, 0)
    assert rejudged.cumulative == [rejudged.after], "one key: the list is routed once, after its last call"
    assert rejudged.labels is not None, "the moved part's labels were placed again after routing, the run reported"
    assert rejudged.labels.total > 0
    assert board.read_bytes() == broken, "the trimmed list is stored, not written"
    accepted = apply_review(proposal, settings=krt, accept=True).data
    assert isinstance(accepted, ApplyReviewData), accepted
    assert accepted.step is ApplyStep.WRITTEN
    assert read_board(board.read_text(encoding="utf-8")).footprint("R1").angle == angle


def _label(text: str, reference: str) -> tuple[Point, float]:
    found = next(fp.reference_text for fp in read_board(text).footprints if fp.reference == reference)
    assert found is not None
    return found.position, found.angle


def test_a_move_places_again_the_label_it_buries_and_leaves_the_others(krt: KrtSettings, tmp_path: Path) -> None:
    """R4 moved onto R2's silkscreen reference: R2's label is placed clear of R4, R1's and R3's stay as they were."""
    board = _pour_board(tmp_path / "labels" / "labels.kicad_pcb", ring=False)
    _ordered(board, krt)
    text = board.read_text(encoding="utf-8")
    move = nearest_fit(text, "R4", (_label(text, "R2")[0].x, _label(text, "R2")[0].y))
    assert move is not None
    moved = apply_moves(text, [move], caps={}).text
    assert labels_to_place(moved, ["R4"]) == ("R4", "R2"), "the fixture's premise: the move buries R2's label"
    answer, data = _moves(board, krt, move, keep=Keep.ALWAYS)
    assert (answer, data.kept, data.misfits) == ("yes", True, [])
    assert data.labels is not None
    assert data.labels.unchanged == []
    written = board.read_text(encoding="utf-8")
    assert labels_to_place(written, ["R4"]) == ("R4",)
    assert [_label(written, ref) for ref in ("R1", "R3")] == [_label(text, ref) for ref in ("R1", "R3")]


def test_every_part_a_proposal_moves_is_routed_again(krt: KrtSettings, tmp_path: Path) -> None:
    """R1 turned back alone would meet its old tracks; R3 shifted 4 mm meets none, so it must be routed too.

    Turning a part back to its routed angle puts its pads on its old tracks again, so only a part moved to a new
    spot shows whether the moves after the first are routed.
    """
    board = _pour_board(tmp_path / "two" / "two.kicad_pcb", ring=False)
    _ordered(board, krt)
    board.write_text(move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text, encoding="utf-8")
    answer, data = _moves(board, krt, PartMove("R1", rotate=180), PartMove("R3", shift=(0, -4)))
    assert data.after is not None
    assert (answer, data.moved, data.after.unconnected, data.after.drc_errors) == ("yes", ["R1", "R3"], 0, 0)


def test_moves_that_make_the_board_worse_are_not_written(krt: KrtSettings, tmp_path: Path) -> None:
    """R3 shifted 10 mm away from R4, the other end of its net B, only lengthens the copper."""
    board = _pour_board(tmp_path / "worse" / "worse.kicad_pcb", ring=False)
    _ordered(board, krt)
    routed = board.read_bytes()
    answer, data = _moves(board, krt, PartMove("R3", shift=(-10, 0)))
    assert data.after is not None
    assert data.after.key() >= data.before.key()
    assert (answer, data.kept, data.write) == ("no", False, None)
    assert board.read_bytes() == routed


def test_keep_always_writes_a_result_that_is_not_better(krt: KrtSettings, tmp_path: Path) -> None:
    board = _pour_board(tmp_path / "always" / "always.kicad_pcb", ring=False)
    _ordered(board, krt)
    routed = board.read_bytes()
    answer, data = _moves(board, krt, PartMove("R3", shift=(-10, 0)), keep=Keep.ALWAYS)
    assert (answer, data.kept) == ("yes", True)
    assert board.read_bytes() != routed


def test_moves_that_leave_a_part_not_fitting_are_refused_unrouted(krt: KrtSettings, tmp_path: Path) -> None:
    board = _pour_board(tmp_path / "misfit" / "misfit.kicad_pcb", ring=False)
    _ordered(board, krt)
    routed = board.read_bytes()
    answer, data = _moves(board, krt, PartMove("R1", shift=(25, 0)))
    assert (answer, data.misfits, data.after, data.kept) == ("no", ["R1"], None, False)
    assert board.read_bytes() == routed


#: Round R3's GND pad 1 on both layers: rule areas forbidding tracks, vias and pour, open only at a slot on the
#: left 0.5 mm wide that the pour may not enter, so the pad lies in an island a 0.6 mm track cannot leave.
_SLOT = (34.75, 35.25)
_WALLS = (
    (11.5, 33.0, 15.4, 33.9),
    (11.5, 36.1, 15.4, 37.0),
    (14.6, 33.9, 15.4, 36.1),
    (11.5, 33.9, 12.4, _SLOT[0]),
    (11.5, _SLOT[1], 12.4, 36.1),
)


def _rule_area(name: str, box: tuple[float, float, float, float], *, tracks: bool) -> str:
    x0, y0, x1, y1 = box
    allowed = "allowed" if tracks else "not_allowed"
    return (
        f'\t(zone (layers "F.Cu" "B.Cu") (name "{name}") (keepout (tracks {allowed}) (vias {allowed}) (pads allowed)'
        " (copperpour not_allowed) (footprints allowed))"
        f" (polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))\n"
    )


def _walled_board(path: Path) -> Path:
    board = _pour_board(path, ring=False)
    walls = [_rule_area(f"wall {i}", box, tracks=False) for i, box in enumerate(_WALLS)]
    slot = _rule_area("slot", (11.5, _SLOT[0], 12.4, _SLOT[1]), tracks=True)
    board.write_text(insert_items(board.read_text(encoding="utf-8"), [*walls, slot]), encoding="utf-8")
    return board


def test_a_ground_pad_only_a_neck_reaches_stays_open_at_the_exact_width(krt: KrtSettings, tmp_path: Path) -> None:
    board = _walled_board(tmp_path / "walled" / "walled.kicad_pcb")
    outcome = route_board_ordered(board, order=OrderRequest(), settings=krt, keep_partial=True)
    assert isinstance(outcome.data, RouteData)
    assert outcome.data.order is not None
    assert [p.name for p in outcome.data.order.passes] == ["signal", "ground GND"]
    assert outcome.data.order.ground_necked == []
    assert outcome.data.drc is not None
    assert outcome.data.drc.unconnected == 1


def test_a_ground_pad_only_a_neck_reaches_is_routed_narrow_where_the_neck_is_allowed(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = _walled_board(tmp_path / "necked" / "necked.kicad_pcb")
    outcome = route_board_ordered(board, order=OrderRequest(ground_neck=True), settings=krt)
    assert isinstance(outcome.data, RouteData)
    data = outcome.data
    assert data.order is not None
    assert [p.name for p in data.order.passes] == ["signal", "ground GND", "ground GND neck"]
    assert data.order.ground_necked == ["GND"]
    assert data.drc is not None
    assert (data.drc.unconnected, data.drc.errors) == (0, 0)
    tracks = [t for t in read_board(board.read_text(encoding="utf-8")).tracks if t.net == "GND"]
    slot = Box(11.5, _SLOT[0], 12.4, _SLOT[1])
    along = [
        Point(t.start.x + (t.end.x - t.start.x) * k / 20, t.start.y + (t.end.y - t.start.y) * k / 20)
        for t in tracks
        for k in range(21)
    ]
    assert any(slot.contains(p) for p in along), "no ground track through the slot"
    assert max(t.width for t in tracks) == pytest.approx(0.6), "the neck is only where the wide track cannot pass"


_PAIRS = (
    PlacementGroup("left", ("R1", "R2"), "R1", ("right",), ()),
    PlacementGroup("right", ("R3", "R4"), "R3", ("left",), ()),
)


def test_krt_places_every_seed_inside_the_board_and_keeps_the_locked_part(krt: KrtSettings, tmp_path: Path) -> None:
    board = ring_board(tmp_path / "place" / "ring.kicad_pcb")
    before = {fp.reference: fp.position for fp in read_board(board.read_text(encoding="utf-8")).footprints}
    installation = provision(krt).installation
    groups = groups_document(_PAIRS, board.name)
    with placed_seeds(installation, board, groups, PlacerOptions(fixed=("R4",), jobs=2, seeds="0-1")) as run:
        assert run.ok, [(s.tool, s.returncode, s.log) for s in run.steps]
        assert [s.seed for s in run.seeds] == [0, 1]
        for seed in run.seeds:
            geo = read_board(seed.board.read_text(encoding="utf-8"))
            assert geo.outline is not None
            edge = geo.outline.box
            for fp in geo.footprints:
                box = fp.courtyard_box
                assert edge.x0 <= box.x0 and box.x1 <= edge.x1 and edge.y0 <= box.y0 and box.y1 <= edge.y1, fp.reference
            assert {fp.reference: fp.position for fp in geo.footprints}["R4"] == before["R4"]
    assert not run.seeds[0].board.exists(), "the seed boards outlive the with block"
    assert board.read_text(encoding="utf-8") == ring_board(tmp_path / "again" / "ring.kicad_pcb").read_text(
        encoding="utf-8"
    )


def test_the_decap_limit_exemptions_and_claims_reach_the_intent_krt_places_by(krt: KrtSettings, tmp_path: Path) -> None:
    board = ring_board(tmp_path / "intent" / "ring.kicad_pcb")
    groups = groups_document(_PAIRS, board.name)
    options = PlacerOptions(
        fixed=("R4",),
        jobs=1,
        seeds="0",
        decap_pin_mm=4.5,
        decap_exempt=("R2",),
        near=(NearPin("R1", "1", "R3", "2", 9.0),),
    )
    with placed_seeds(provision(krt).installation, board, groups, options) as run:
        assert run.ok, [(s.tool, s.returncode, s.log) for s in run.steps]
        # the intent is KRT's JSON; a missing key reads as {} or None so the assertion, not a KeyError, fails
        decaps = cast("dict[str, object]", run.intent.get("decaps", {}))
        assert (decaps.get("max_pin_distance_mm"), decaps.get("exempt")) == (4.5, ["R2"])
        assert run.intent.get("proximity") == [
            {"ref": "R1", "near": "R3", "max_mm": 9.0, "basis": "pad_edge", "pads": {"R1": ["1"], "R3": ["2"]}}
        ]


@pytest.mark.parametrize(("declared", "held"), [(None, PAD_EDGE_DISTANCE), (0.2, PAD_EDGE_DISTANCE), (3.0, 3.0)])
def test_krt_places_with_pads_at_least_rule_22s_distance_off_the_edge(
    krt: KrtSettings, tmp_path: Path, declared: float | None, held: float
) -> None:
    board = ring_board(tmp_path / "edge" / "ring.kicad_pcb")
    project = board.with_suffix(".kicad_pro")
    if declared is not None:
        project.write_text(
            json.dumps({"board": {"design_settings": {"rules": {"min_copper_edge_clearance": declared}}}})
        )
    before = project.read_bytes() if declared is not None else None
    installation = provision(krt).installation
    groups = groups_document(_PAIRS, board.name)
    with placed_seeds(installation, board, groups, PlacerOptions(fixed=("R4",), jobs=1, seeds="0")) as run:
        assert run.ok, [(s.tool, s.returncode, s.log) for s in run.steps]
        # the board place_simple reads; KRT's own resolver, the one it seats parts with, answers for it
        unplaced = run.seeds[0].board.parent.parent / "unplaced.kicad_pcb"
        code = (
            "import json, sys; sys.path.insert(0, 'py_router'); from list_nets import board_floor_knobs; "
            "print(json.dumps(board_floor_knobs(sys.argv[1])[2]['board_edge_clearance']))"
        )
        done = run_tool([str(installation.python), "-c", code, str(unplaced)], cwd=installation.root / "src", env=None)
        assert done.returncode == 0, done.stderr
        assert json.loads(done.stdout) == {"value": held, "source": "board constraint"}
    assert (project.read_bytes() if project.exists() else None) == before, "the board's own project is left alone"


def test_krt_keeps_every_part_off_a_mounting_holes_keep_out(krt: KrtSettings, tmp_path: Path) -> None:
    # beside the fixed R4, where its group partner R3 lands within 4.5 mm on seeds 0 and 1 without the keep-out
    hole = Placed("H1", 33, 40, "MountingHole:MountingHole_3.2mm_M3")
    board = ring_board(tmp_path / "hole" / "ring.kicad_pcb", extra=(hole,))
    geo = read_board(board.read_text(encoding="utf-8"))
    request = PlaceRequest(order=OrderRequest(), seeds="0-1", jobs=2)
    options = placer_options(request, ("R4", "H1"), board=geo, roles=derive_roles(geo))
    with placed_seeds(provision(krt).installation, board, groups_document(_PAIRS, board.name), options) as run:
        assert run.ok, [(s.tool, s.returncode, s.log) for s in run.steps]
        for seed in run.seeds:
            placed = read_board(seed.board.read_text(encoding="utf-8"))
            centre = Point(33.0, 40.0)
            gaps = {
                fp.reference: min(point_polygon_distance(centre, piece) for piece in fp.courtyards)
                for fp in placed.footprints
                if fp.reference != "H1"
            }
            assert min(gaps.values()) >= HOLE_KEEPOUT - 0.01, (seed.seed, gaps)


def test_a_groups_file_naming_a_part_the_board_lacks_is_refused_before_placing(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = ring_board(tmp_path / "refused" / "ring.kicad_pcb")
    groups = groups_document((*_PAIRS, PlacementGroup("ghost", ("R9",), "R9", (), ())), board.name)
    with placed_seeds(provision(krt).installation, board, groups, PlacerOptions(fixed=(), jobs=1, seeds="0")) as run:
        assert not run.ok
        assert (run.steps[-1].tool, run.steps[-1].returncode) == ("check_groups.py", 4), run.steps[-1].log


def test_place_auto_routes_every_seed_and_writes_the_best(krt: KrtSettings, tmp_path: Path) -> None:
    board = ring_board(tmp_path / "auto" / "ring.kicad_pcb")
    before = read_board(board.read_text(encoding="utf-8"))
    given = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    request = PlaceRequest(order=OrderRequest(given=given), fixed=("R4",), seeds="0-1", jobs=2)
    outcome = place_board_auto(board, request=request, settings=krt)
    data = outcome.data
    assert isinstance(data, PlaceData)
    assert [step.returncode for step in data.steps] == [0] * len(data.steps)
    assert sorted(s.seed for s in data.seeds) == [0, 1]
    assert data.chosen == data.seeds[0].seed
    assert data.seeds[0].unconnected == 0
    assert data.seeds[0].drc_errors == 0
    assert outcome.answer.value == "yes"
    assert data.write is not None
    after = read_board(board.read_text(encoding="utf-8"))
    assert {fp.reference: fp.position for fp in after.footprints}["R4"] == {
        fp.reference: fp.position for fp in before.footprints
    }["R4"]
    assert after.tracks, "the written board is the routed seed"
    assert data.labels is not None
    assert (data.labels.placed, data.labels.unchanged) == (4, [])


def test_a_board_with_tracks_is_placed_after_the_way_out_place_auto_names(krt: KrtSettings, tmp_path: Path) -> None:
    """The placer takes no board with a track, ground tracks included, which --clear-loose keeps."""
    board = ring_board(tmp_path / "tracks" / "ring.kicad_pcb", nets=NETS)
    tracks = [ring_track(ident(net), y, net=net, locked=False) for net, y in (("A", 45), ("GND", 47))]
    board.write_text(insert_items(board.read_text(encoding="utf-8"), tracks), encoding="utf-8")
    given = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    request = PlaceRequest(order=OrderRequest(given=given), fixed=(), seeds="0", jobs=1, place_only=True)

    def placed() -> PlaceData:
        data = place_board_auto(board, request=request, settings=krt).data
        assert isinstance(data, PlaceData)
        return data

    refused = placed()
    assert (refused.steps[-1].returncode, refused.write) == (3, None)
    assert "--clear-loose" in refused.not_placed and "route undo BOARD GND" in refused.not_placed
    assert clear_loose(board, command="board route-blocks").answer.value == "yes"
    ground_left = placed()
    assert ground_left.steps[-1].returncode == 3, "the premise: the placer refuses ground tracks too"
    assert "--clear-loose" not in ground_left.not_placed and "route undo BOARD GND" in ground_left.not_placed
    undo = RouteRequest(scope=RouteScope(kind=ScopeKind.NETS, names=("GND",)), action=RouteAction.UNDO)
    assert route_board(board, request=undo, settings=krt).answer.value == "yes"
    done = placed()
    assert (done.write is not None, done.not_placed) == (True, "")


def test_the_printed_undo_deletes_the_ground_tracks_and_no_others(
    krt: KrtSettings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The nets of ``route undo`` are patterns and its arguments may be options; a net's name can read as either."""
    renamed = {"GND": "GND*", "A": "GND/SIG", "B": "-GND"}
    nets = {pin: renamed.get(net, net) for pin, net in NETS.items()}
    board = ring_board(tmp_path / "names" / "ring.kicad_pcb", nets=nets)
    tracks = [
        ring_track(ident(net), y, net=net, locked=False) for net, y in (("GND*", 45), ("GND/SIG", 47), ("-GND", 49))
    ]
    board.write_text(insert_items(board.read_text(encoding="utf-8"), tracks), encoding="utf-8")
    printed = tracks_in_the_way(board.read_text(encoding="utf-8")).partition("route undo BOARD ")[2]
    names = shlex.split(printed.partition(" deletes")[0])
    code, out, err = cli(capsys, "--set", f"krt.cache_dir={krt.cache_dir}", "route", "undo", str(board), *names)
    assert code == 0, out + err
    assert {track.net for track in read_board(board.read_text(encoding="utf-8")).tracks} == {"GND/SIG"}


def test_place_only_places_every_seed_routes_none_and_writes_the_one_with_the_best_placement_key(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = ring_board(tmp_path / "only" / "ring.kicad_pcb")
    given = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    request = PlaceRequest(order=OrderRequest(given=given), fixed=("R4",), seeds="0-3", jobs=2, place_only=True)
    outcome = place_board_auto(board, request=request, settings=krt)
    data = outcome.data
    assert isinstance(data, PlaceData)
    assert [step.returncode for step in data.steps] == [0] * len(data.steps)
    legal = [seed for seed in data.seeds if not seed.illegal]
    keys = [tuple(seed.key.key) for seed in legal if seed.key is not None]
    assert len(keys) == len(legal) >= 2
    assert len(set(keys)) > 1, "the premise: the seeds differ by key, so the pick is a choice"
    assert keys == sorted(keys), "best first"
    assert data.chosen == legal[0].seed
    for seed in data.seeds:
        assert (seed.unconnected, seed.drc_errors, seed.track_mm, seed.signal_vias, seed.cost) == (None,) * 5
    written = read_board(board.read_text(encoding="utf-8"))
    assert not written.tracks and not written.vias, "nothing was routed"
    chosen = legal[0].key
    assert chosen is not None
    assert placement_key(written, roles=derive_roles(written, given=given)).key() == tuple(chosen.key)
    assert data.llm is None
    assert data.write is not None
    assert data.labels is not None
    assert data.labels.unchanged == []
    assert outcome.answer.value == ("yes" if (chosen.refused, chosen.lint_errors) == (0, 0) else "no")


def test_place_auto_says_that_the_printed_texts_need_another_run(krt: KrtSettings, tmp_path: Path) -> None:
    board = ring_board(tmp_path / "printed" / "ring.kicad_pcb")
    board.write_text(with_printed_texts(board.read_text(encoding="utf-8")), encoding="utf-8")
    given = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    request = PlaceRequest(order=OrderRequest(given=given), fixed=("R4",), seeds="0", jobs=1, place_only=True)
    data = place_board_auto(board, request=request, settings=krt).data
    assert isinstance(data, PlaceData)
    assert data.write is not None
    assert "board place-texts" in data.texts_note
    assert "kicad_skill:texts" in board.read_text(encoding="utf-8"), "the placer keeps the group"


def _screw_hole(uid: str, x: float, y: float, *, layer: str) -> str:
    """KiCad's M3 hole, never annotated, with its reference on ``layer``."""
    return (
        f'(footprint "MountingHole:MountingHole_3.2mm_M3" (layer "F.Cu") (uuid "{uid}") (at {x} {y})'
        f' (property "Reference" "REF**" (at 0 0) (layer "{layer}") (uuid "{uid[:-1]}a"))'
        f' (fp_circle (center 0 0) (end 3.45 0) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd")'
        f' (uuid "{uid[:-1]}b"))'
        ' (pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu" "*.Mask")'
        f' (uuid "{uid[:-1]}c")))'
    )


@pytest.mark.parametrize("layer", ["F.Fab", "F.SilkS"])
def test_place_auto_moves_no_hole_of_those_that_share_a_reference(krt: KrtSettings, tmp_path: Path, layer: str) -> None:
    """The label run places a reference on the silkscreen, where KiCad's own hole has it, but none on the fab layer."""
    board = ring_board(tmp_path / "holes" / "ring.kicad_pcb")
    text = board.read_text(encoding="utf-8")
    edges = read_board(text).outline
    assert edges is not None
    box = edges.box
    # on the board: beside it no label finds a spot, and none is written
    spots = [(box.x0 + 6, box.y0 + 6), (box.x1 - 6, box.y0 + 6), (box.x1 - 6, box.y1 - 6)]
    holes = [
        _screw_hole(f"aaaaaaaa-0000-4000-8000-0000000000{k}0", *spot, layer=layer) for k, spot in enumerate(spots, 1)
    ]
    board.write_text(insert_items(text, holes), encoding="utf-8")
    given = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    request = PlaceRequest(order=OrderRequest(given=given), fixed=("R4",), seeds="0", jobs=1, place_only=True)
    data = place_board_auto(board, request=request, settings=krt).data
    assert isinstance(data, PlaceData)
    assert data.chosen == 0, [step.log for step in data.steps]
    written = read_board(board.read_text(encoding="utf-8"))
    stand = [(fp.position.x, fp.position.y) for fp in written.footprints if fp.reference == "REF**"]
    assert stand == [pytest.approx(spot) for spot in spots]
    kicad_cli("pcb", "export", "pos", "-o", str(tmp_path / "parts.pos"), str(board))
    assert "## End" in (tmp_path / "parts.pos").read_text(encoding="utf-8"), "KiCad loads what was written"


def test_place_only_keys_its_seeds_with_the_netlist_as_judge_moves_does(krt: KrtSettings, tmp_path: Path) -> None:
    """The blocks come from the netlist alone; the key place-only reports is judge-moves --netlist's for the board.

    R1 and R4, both fixed in opposite corners, form one block: it spreads over the board whatever the seeds do, so
    only a key judged with the netlist carries that block's warning.
    """
    board = ring_board(tmp_path / "net" / "ring.kicad_pcb")
    net = netlist_file(board.with_suffix(".net"), {"R1": "far", "R4": "far", "R2": "near", "R3": "near"})
    args = PlaceAutoInput(netlist=str(net), fixed=("R1", "R4"), seeds="0-1", jobs=2, place_only=True)
    outcome = place_board_auto(board, request=place_request(args, llm=LlmSettings()), settings=krt)
    data = outcome.data
    assert isinstance(data, PlaceData)
    chosen = next(seed.key for seed in data.seeds if seed.seed == data.chosen)
    assert chosen is not None
    written = read_board(board.read_text(encoding="utf-8"))
    netlist = parse_netlist(net.read_text(encoding="utf-8"))
    judged = placement_key(written, roles=derive_roles(written, netlist=netlist)).key()
    assert judged != placement_key(written, roles=derive_roles(written)).key(), "the premise: the netlist counts"
    assert tuple(chosen.key) == judged


def test_place_auto_asked_for_the_llm_repair_reports_it_and_starts_no_agent_on_a_clean_board(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = ring_board(tmp_path / "llm" / "ring.kicad_pcb")
    given = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    marker = tmp_path / "agent-started"
    agent = (sys.executable, "-c", f"open({str(marker)!r}, 'w').close()")
    llm = LlmRepairRequest(roles_file=None, settings=AgentSettings(agent=agent))
    request = PlaceRequest(order=OrderRequest(given=given), fixed=("R4",), seeds="0", jobs=1, llm=llm)
    outcome = place_board_auto(board, request=request, settings=krt)
    assert isinstance(outcome.data, PlaceData)
    assert outcome.answer.value == "yes", "the premise: seed 0 of the ring board routes clean"
    assert outcome.data.llm is not None
    assert (outcome.data.llm.ran, outcome.data.llm.errors_before) == (False, 0)
    assert not marker.exists()


def _without_references(text: str) -> str:
    """``text`` with every footprint's Reference property cut out, the rest as written."""
    cuts = [
        item
        for footprint in spans(text).items
        if footprint.head == "footprint"
        for item in footprint.items
        if item.head == "property" and item.items[1].text == "Reference"
    ]
    kept: list[str] = []
    at = 0
    for cut in sorted(cuts, key=lambda span: span.start):
        kept.append(text[at : cut.start])
        at = cut.end
    return "".join(kept) + text[at:]


def test_the_label_step_moves_reference_text_only(tmp_path: Path) -> None:
    text = ring_board(tmp_path / "labels" / "ring.kicad_pcb").read_text(encoding="utf-8")
    # R2's label put on its own pad 1, where the fab would clip it
    shifted = text.replace('"R2"\n\t\t\t(at 5.08 -2.37 0)', '"R2"\n\t\t\t(at 0 0 0)', 1)
    assert shifted != text, "the fixture's R2 label was not found"
    run = label_run(shifted, limits=SilkLimits())
    assert run.labels == LabelData(placed=4, total=4, unchanged=[])
    assert _without_references(run.text) == _without_references(shifted)
    assert run.text != shifted


def test_place_auto_refuses_to_fix_a_part_the_board_lacks(krt: KrtSettings, tmp_path: Path) -> None:
    board = ring_board(tmp_path / "unknown" / "ring.kicad_pcb")
    request = PlaceRequest(order=OrderRequest(), fixed=("R9",), seeds="0", jobs=1)
    with pytest.raises(ValueError, match="R9"):
        place_board_auto(board, request=request, settings=krt)


#: The ring with one signal net S from R2 pad 2 (upper left) to R4 pad 1 (lower right); the other pads are A, B, D
#: and ground, so S is the only net the steering tests route.
STEER_NETS = {
    ("R1", "1"): "GND",
    ("R1", "2"): "A",
    ("R2", "1"): "B",
    ("R2", "2"): "S",
    ("R3", "1"): "GND",
    ("R3", "2"): "D",
    ("R4", "1"): "S",
    ("R4", "2"): "GND",
}

#: An area across S's direct path, measured: routed freely, S runs straight through it.
STEER_BOX = KeepOut(28.0, 27.0, 47.0, 33.0)


def _steer(board: Path, spec: dict[str, object], settings: KrtSettings) -> SteerData:
    outcome = steer_board_routes(board, SteerInput.model_validate(spec), settings=settings)
    assert isinstance(outcome.data, SteerData)
    return outcome.data


def _clearance(track: TrackView, box: KeepOut) -> float:
    """How far the track's copper stays from ``box``, sampled every 0.02 mm along its centre line."""
    gaps: list[float] = []
    for a, b in itertools.pairwise(track.points):
        steps = max(1, int(math.hypot(b.x - a.x, b.y - a.y) / 0.02))
        for i in range(steps + 1):
            x, y = a.x + (b.x - a.x) * i / steps, a.y + (b.y - a.y) * i / steps
            dx = max(box.x0 - x, 0.0, x - box.x1)
            dy = max(box.y0 - y, 0.0, y - box.y1)
            gaps.append(math.hypot(dx, dy) - track.width / 2)
    return min(gaps)


def test_a_keepout_steers_a_net_around_an_area_the_free_route_crosses(krt: KrtSettings, tmp_path: Path) -> None:
    free = ring_board(tmp_path / "free" / "ring.kicad_pcb", nets=STEER_NETS)
    _steer(free, {"passes": [{"nets": ["S"]}]}, krt)
    crossing = [t for t in read_board(free.read_text(encoding="utf-8")).tracks if t.net == "S"]
    assert min(_clearance(t, STEER_BOX) for t in crossing) < 0, "control: S no longer crosses the box"
    board = ring_board(tmp_path / "steered" / "ring.kicad_pcb", nets=STEER_NETS)
    box = {"x0": STEER_BOX.x0, "y0": STEER_BOX.y0, "x1": STEER_BOX.x1, "y1": STEER_BOX.y1}
    data = _steer(board, {"passes": [{"nets": ["S"]}], "keepouts": [box]}, krt)
    assert (data.kept, data.entered, data.keepout_layer) == (True, [], "User.1")
    assert data.after is not None and data.after.unconnected < data.before.unconnected
    text = board.read_text(encoding="utf-8")
    routed = [t for t in read_board(text).tracks if t.net == "S"]
    assert routed
    assert min(_clearance(t, STEER_BOX) for t in routed) > 0
    assert '(layer "User.1")' not in text


def test_a_pass_on_one_layer_routes_its_net_only_there(krt: KrtSettings, tmp_path: Path) -> None:
    free = ring_board(tmp_path / "free" / "ring.kicad_pcb", nets=STEER_NETS)
    _steer(free, {"passes": [{"nets": ["S"]}]}, krt)
    assert "F.Cu" in {t.layer for t in read_board(free.read_text(encoding="utf-8")).tracks if t.net == "S"}, (
        "control: S left F.Cu"
    )
    board = ring_board(tmp_path / "back" / "ring.kicad_pcb", nets=STEER_NETS)
    data = _steer(board, {"passes": [{"nets": ["S"], "layers": ["B.Cu"], "width": 0.5}]}, krt)
    assert data.kept
    routed = [t for t in read_board(board.read_text(encoding="utf-8")).tracks if t.net == "S"]
    assert routed
    assert {(t.layer, t.width) for t in routed} == {("B.Cu", 0.5)}


def test_steering_that_changes_nothing_is_not_written(krt: KrtSettings, tmp_path: Path) -> None:
    board = ring_board(tmp_path / "again" / "ring.kicad_pcb", nets=STEER_NETS)
    assert _steer(board, {"passes": [{"nets": ["S"]}]}, krt).kept
    routed = board.read_bytes()
    data = _steer(board, {"passes": [{"nets": ["S"]}]}, krt)
    assert [run.args[-1] == "--undo" for run in data.runs] == [True, False]
    assert data.after is not None
    assert (data.kept, data.after.key()) == (False, data.before.key())
    assert board.read_bytes() == routed
