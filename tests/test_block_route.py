"""One block routed on its cut-out, judged there and on the full board, with the router and KiCad stood in for."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from block_fixtures import (
    BLOCKS,
    FakeKicad,
    FakeRouter,
    error,
    ground_via,
    grouped_part,
    ident,
    is_cut_out,
    open_link,
    segment,
    two_blocks,
)
from role_fixtures import board, filled, pad

from kicad_skill.adapters.kicad_cli.runner import KicadCliError
from kicad_skill.adapters.operations.block_route import (
    BlockPlan,
    BlockTools,
    FaultKind,
    check_board,
    route_block,
    trial_route,
)
from kicad_skill.adapters.operations.ground_repair import ground_pours
from kicad_skill.domain.check.report import DrcReport, Severity
from kicad_skill.domain.pcb.block_judge import GroundFaultKind
from kicad_skill.domain.pcb.board_groups import block_groups
from kicad_skill.domain.pcb.cooling import cooling_layout
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.polygon import point_segment_distance
from kicad_skill.domain.routing.order import NetGroups, OrderRequest

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic

_NETS = NetGroups(supply=("A",), signal=("B", "LINK"), ground=("GND",))
_PARTS = {"left": ("R1", "R2"), "right": ("R3", "R4")}


def _plan(
    tmp_path: Path,
    text: str,
    router: FakeRouter,
    kicad: FakeKicad,
    parts: dict[str, tuple[str, ...]] | None = None,
) -> BlockPlan:
    tmp_path.mkdir(exist_ok=True)
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    pcb.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    pcb.with_suffix(".kicad_dru").write_text("(version 1)\n", encoding="utf-8")
    temp = tmp_path / "temp"
    temp.mkdir()
    tools = BlockTools(router=router, refill=kicad, temp_root=temp)
    geo = read_board(text)
    return BlockPlan(
        pcb=pcb,
        board=geo,
        parts=parts or _PARTS,
        nets=_NETS,
        margin=0.7,
        tools=tools,
        pours=ground_pours(geo, _NETS.ground),
        coolings=(),
    )


def test_a_block_is_routed_on_its_cut_out_beside_both_project_files_and_copied_back_locked(tmp_path: Path) -> None:
    router, kicad = FakeRouter(vias=frozenset({"A"})), FakeKicad()
    plan = _plan(tmp_path, two_blocks(), router, kicad)
    result = route_block(plan, "left", check_board(plan, two_blocks()))
    ((nets, files, routed_on),) = router.seen
    assert nets == ["A"]
    assert files == ["b.kicad_dru", "b.kicad_pcb", "b.kicad_pro"]
    assert is_cut_out(routed_on)
    data = result.data
    assert (data.nets, data.tracks, data.vias, data.faults, data.pieces) == (["A"], 1, 1, [], 1)
    assert data.drc is not None and data.area_mm2 is not None and data.area_mm2 > 16
    assert result.board is not None
    assert not is_cut_out(result.board.text)
    assert {item.uuid for item in copper_items(result.board.text) if item.locked} == {ident("A"), ident("Av")}
    groups = block_groups(result.board.text, BLOCKS)
    assert ([group.block for group in groups.blocks], groups.findings) == (["left"], ())
    assert list((tmp_path / "temp").iterdir()) == []


def test_a_supply_net_is_routed_at_the_orders_width_and_no_pass_takes_a_ground(tmp_path: Path) -> None:
    router = FakeRouter()
    plan = replace(_plan(tmp_path, two_blocks(), router, FakeKicad()), order=OrderRequest(supply_width=0.9))
    assert plan.passes({"A", "B", "GND"}) == NetGroups(supply=("A",), signal=("B",), ground=())
    full = check_board(plan, two_blocks())
    route_block(plan, "left", full)
    route_block(plan, "right", full)
    assert ["0.9" in args for args in router.runs] == [True, False]


def test_cut_edge_errors_say_nothing_and_an_error_on_the_own_track_does(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        if not is_cut_out(text):
            return DrcReport()
        return DrcReport(violations=(error("copper_edge_clearance", "R1"), error("clearance", "edge", "A")))

    plan = _plan(tmp_path, two_blocks(), FakeRouter(), FakeKicad(judge))
    data = route_block(plan, "left", check_board(plan, two_blocks())).data
    assert [(fault.kind, fault.message) for fault in data.faults] == [
        (FaultKind.CUT_OUT_ERROR, "DRC errors on its own copper: clearance 1")
    ]
    assert data.drc is not None and data.drc.errors == 2


def test_a_tab_net_is_judged_with_the_cooling_copper_that_joins_it(tmp_path: Path) -> None:
    """The keep-out over the area leaves the router no way to the tab; the solid zone that comes after joins it."""

    def judge(text: str) -> DrcReport:
        joined = '"kicad_skill:cooling R1"' in text
        return DrcReport(unconnected_items=(open_link("A"),) if is_cut_out(text) and not joined else ())

    router, text = FakeRouter(), two_blocks().replace(pad("1", -1, 0, "A"), pad("1", -1, 0, "A", w=1.2), 1)
    plan = _plan(tmp_path, text, router, FakeKicad(judge))
    cooled = replace(plan, coolings=cooling_layout(plan.board, ["R1"]))
    assert [cooling.net for cooling in cooled.coolings] == ["A"]
    result = route_block(cooled, "left", check_board(cooled, text))
    assert result.data.faults == []
    assert '"kicad_skill:cooling R1"' not in router.seen[0][2]
    assert result.board is not None and "cooling" not in result.board.text


def test_the_thermal_vias_join_the_layers_of_the_cooling_copper_a_tab_net_is_judged_with(tmp_path: Path) -> None:
    """The router has them as obstacles on no net; KiCad then has to see them on the tab's net, or they cut the
    cooling copper up. One beyond the edge distance of the cut-out has no copper to stand in there and goes."""
    kicad, router = FakeKicad(), FakeRouter()
    text = two_blocks().replace(pad("1", -1, 0, "A"), pad("1", -1, 0, "A", w=1.2), 1)
    text = text.replace(pad("3", 0, 0.5, "GND"), pad("3", 1.2, 0.5, "GND"))  # room for the copper to grow
    plan = _plan(tmp_path, text, router, kicad)
    cooled = replace(plan, coolings=cooling_layout(plan.board, ["R1"]))
    route_block(cooled, "left", check_board(plan, text))
    routed_on = read_board(router.seen[0][2]).vias
    assert routed_on and {found.net for found in routed_on} == {""}
    (judged,) = (seen for seen in kicad.checked if is_cut_out(seen) and '"kicad_skill:cooling R1"' in seen)
    stood, outline = read_board(judged).vias, read_board(judged).outline
    assert stood and {found.net for found in stood} == {"A"}
    assert {found.position for found in stood} < {found.position for found in routed_on}
    assert outline is not None
    room = [min(point_segment_distance(found.position, a, b) for a, b in outline.edges()) for found in stood]
    assert all(outline.contains(found.position) for found in stood)
    assert min(room) >= 0.3 + TrackGaps().edge - 1e-6


def test_a_net_left_open_on_the_cut_out_is_a_fault_and_anothers_is_not(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        return DrcReport(unconnected_items=(open_link("A"), open_link("GND")) if is_cut_out(text) else ())

    plan = _plan(tmp_path, two_blocks(), FakeRouter(), FakeKicad(judge))
    data = route_block(plan, "left", check_board(plan, two_blocks())).data
    assert [(fault.kind, fault.message) for fault in data.faults] == [
        (FaultKind.OPEN_NET, "not connected inside the block: A")
    ]


def test_an_error_the_full_board_had_before_is_not_the_blocks_and_a_new_one_is(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        old = (error("hole_size", "R4", x=3),)
        gained = (error("clearance", "R1"),) if ident("A") in text and not is_cut_out(text) else ()
        return DrcReport(violations=(*old, *gained))

    plan = _plan(tmp_path, two_blocks(), FakeRouter(), FakeKicad(judge))
    result = route_block(plan, "left", check_board(plan, two_blocks()))
    assert [(fault.kind, fault.message) for fault in result.data.faults] == [
        (FaultKind.BOARD_ERROR, "the full board gains DRC errors: clearance 1")
    ]
    assert result.board is not None


def _split_by(track: str, whole: str, split: str) -> FakeKicad:
    """A KiCad that fills the pour ``whole`` as ``split``, and finds the ground open, once the board holds ``track``."""

    def fill(given: str) -> str:
        return given.replace(whole.strip(), split.strip()) if ident(track) in given else given

    def judge(given: str) -> DrcReport:
        return DrcReport(unconnected_items=(open_link("GND"),) if ident(track) in given else ())

    return FakeKicad(judge, fill)


def test_a_ground_pad_is_no_fault_of_the_block_alone_and_is_read_from_the_refilled_copper(tmp_path: Path) -> None:
    whole, split = filled("F.Cu", (0, 0, 50, 40)), filled("F.Cu", (0, 0, 50, 12), (0, 12.5, 50, 40))
    text = two_blocks(whole)
    plan = _plan(tmp_path, text, FakeRouter(), _split_by("A", whole, split))
    result = route_block(plan, "left", check_board(plan, text))
    assert result.data.faults == []
    assert result.board is not None
    assert {fault.pad.name for fault in result.board.grounds} == {"R1.3"}


def test_the_trial_names_the_ground_pads_its_repair_leaves_cut_off(tmp_path: Path) -> None:
    whole, split = filled("F.Cu", (0, 0, 50, 40)), filled("F.Cu", (0, 0, 50, 12), (0, 12.5, 50, 40))
    text = two_blocks(whole, segment("A", "A"))
    trial = trial_route(_plan(tmp_path, text, FakeRouter(), _split_by("A", whole, split)), text, ())
    assert {(fault.kind, fault.pad.name) for fault in trial.left} == {(GroundFaultKind.CUT_OFF, "R1.3")}


@pytest.mark.parametrize(
    ("router", "kind", "says"),
    [
        (FakeRouter(fails=frozenset({"A"})), FaultKind.ROUTER_FAILED, "exited 3: no path"),
        (FakeRouter(hangs=frozenset({"A"})), FaultKind.ROUTER_FAILED, "did not finish in 1800 s"),
        (FakeRouter(bare=frozenset({"A"})), FaultKind.ROUTER_FAILED, "no UUID"),
    ],
)
def test_a_router_run_that_gives_no_usable_copper_is_the_blocks_fault(
    tmp_path: Path, router: FakeRouter, kind: FaultKind, says: str
) -> None:
    plan = _plan(tmp_path, two_blocks(), router, FakeKicad())
    result = route_block(plan, "left", check_board(plan, two_blocks()))
    assert [fault.kind for fault in result.data.faults] == [kind]
    assert says in result.data.faults[0].message
    assert result.board is None and result.data.drc is None


def test_a_block_that_cannot_be_cut_out_never_reaches_the_router(tmp_path: Path) -> None:
    router = FakeRouter()
    plan = _plan(tmp_path, two_blocks(), router, FakeKicad(), {"left": ("R1", "R9")})
    result = route_block(plan, "left", check_board(plan, two_blocks()))
    assert [fault.kind for fault in result.data.faults] == [FaultKind.NOT_CUT_OUT]
    assert "R9" in result.data.faults[0].message
    assert (router.seen, result.board) == ([], None)


def test_a_part_another_group_holds_leaves_the_block_ungrouped(tmp_path: Path) -> None:
    text = two_blocks(f'\t(group "mine" (uuid "{ident("mine")}") (members "{ident("R2")}"))')
    plan = _plan(tmp_path, text, FakeRouter(), FakeKicad())
    result = route_block(plan, "left", check_board(plan, text))
    assert [fault.kind for fault in result.data.faults] == [FaultKind.NOT_GROUPED]
    assert result.board is None and result.data.tracks == 1


def test_a_block_with_no_net_of_its_own_has_no_fault_and_no_board(tmp_path: Path) -> None:
    text = board(grouped_part("R1", 10, 10, pad("1", -1, 0, "LINK"), pad("2", 1, 0, "GND")))
    router = FakeRouter()
    plan = _plan(tmp_path, text, router, FakeKicad(), {"left": ("R1",)})
    result = route_block(plan, "left", check_board(plan, text))
    assert (result.data.nets, result.data.faults, result.board, router.seen) == ([], [], None, [])


def test_a_missing_kicad_cli_is_no_blocks_fault(tmp_path: Path) -> None:
    def gone(text: str) -> DrcReport:
        if is_cut_out(text):
            raise KicadCliError("kicad-cli not found")
        return DrcReport()

    plan = _plan(tmp_path, two_blocks(), FakeRouter(), FakeKicad(gone))
    full = check_board(plan, two_blocks())
    with pytest.raises(KicadCliError, match="not found"):
        route_block(plan, "left", full)


def test_the_trial_routes_the_given_nets_on_the_full_board_and_names_those_left_open(tmp_path: Path) -> None:
    router = FakeRouter()
    kicad = FakeKicad(lambda _: DrcReport(unconnected_items=(open_link("LINK"), open_link("GND"))))
    plan = _plan(tmp_path, two_blocks(), router, kicad)
    trial = trial_route(plan, two_blocks(segment("A", "A")), {"LINK"})
    (nets, _, text), (repaired, _, _) = router.seen
    assert repaired == ["GND"]
    assert nets == ["LINK"] and not is_cut_out(text) and ident("A") in text
    assert (trial.open, trial.failure) == (("LINK",), "")


@pytest.mark.parametrize("router", [FakeRouter(fails=frozenset({"LINK"})), FakeRouter(hangs=frozenset({"LINK"}))])
def test_a_trial_that_did_not_finish_says_why_and_names_no_net(tmp_path: Path, router: FakeRouter) -> None:
    plan = _plan(tmp_path, two_blocks(), router, FakeKicad())
    trial = trial_route(plan, two_blocks(), {"LINK"})
    assert trial.open == () and ("no path" in trial.failure or "did not finish" in trial.failure)


def test_an_open_net_of_a_block_in_pieces_says_so(tmp_path: Path) -> None:
    # a slot from edge to edge between R1 and R2: no outline on the board can join them
    slot = '\t(gr_rect (start 9 11.4) (end 11 12.6) (layer "Edge.Cuts"))'
    wide = slot.replace("(start 9 ", "(start 1 ").replace("(end 11 ", "(end 49 ")
    kicad = FakeKicad(lambda text: DrcReport(unconnected_items=(open_link("A"),) if is_cut_out(text) else ()))
    text = two_blocks(wide)
    plan = _plan(tmp_path, text, FakeRouter(), kicad)
    data = route_block(plan, "left", check_board(plan, text)).data
    assert data.pieces == 2
    assert [fault.message for fault in data.faults] == [
        "not connected inside the block (its area falls in 2 pieces): A"
    ]


def test_a_temporary_folder_that_cannot_be_made_is_an_error(tmp_path: Path) -> None:
    plan = _plan(tmp_path, two_blocks(), FakeRouter(), FakeKicad())
    (tmp_path / "temp").rmdir()
    with pytest.raises(FileNotFoundError):
        check_board(plan, two_blocks())


# --- the project's severity for open links does not decide what is judged ---


class _ByProject:
    """A KiCad that lists every open link, unless the project beside the board tells it to ignore them."""

    def __init__(self) -> None:
        self.rules: list[str] = []

    def __call__(self, staged: Path) -> DrcReport:
        """The DRC of ``staged`` by the severities beside it."""
        project = json.loads(staged.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
        severity = project.get("board", {}).get("design_settings", {}).get("rule_severities", {})
        self.rules.append(severity.get("unconnected_items", "error"))
        links = () if self.rules[-1] == "ignore" else (open_link("A"), open_link("LINK"))
        return DrcReport(unconnected_items=links)


def test_open_links_are_judged_though_the_project_ignores_them(tmp_path: Path) -> None:
    """On the cut-out, on the full board and in the trial; the user's project file stays as it is."""
    plan = _plan(tmp_path, two_blocks(), FakeRouter(), FakeKicad())
    project = plan.pcb.with_suffix(".kicad_pro")
    ignoring = '{"board": {"design_settings": {"rule_severities": {"unconnected_items": "ignore"}}}}'
    project.write_text(ignoring, encoding="utf-8")
    kicad = _ByProject()
    plan = replace(plan, tools=replace(plan.tools, refill=kicad))
    full = check_board(plan, two_blocks())
    result = route_block(plan, "left", full)
    trial = trial_route(plan, two_blocks(), ["LINK"])
    assert len(full.report.unconnected_items) == 2
    assert [fault.kind for fault in result.data.faults] == [FaultKind.OPEN_NET]
    assert trial.open == ("LINK",)
    assert set(kicad.rules) == {"error"}
    assert project.read_text(encoding="utf-8") == ignoring


# --- old ground vias --------------------------------------------------------------------------

#: The tracks a run lays: A's from (8, 12) to (9, 12), between the parts of ``left``.
_THROUGH = {"A": (8.0, 12.0)}


def _names(text: str) -> set[str]:
    """The names of the :func:`ident` UUIDs of the ground vias, tracks and arcs of a board text."""
    names = ("on", "near", "far", "locked", "track", "arc", "held", *(f"near{i}" for i in range(20)))
    items = {item.uuid for item in copper_items(text) if item.net == "GND"}
    return {name for name in names if ident(name) in items}


def _too_near(names: Collection[str], severity: Severity = Severity.ERROR) -> FakeKicad:
    """A KiCad that finds each via of ``names`` too close to A's track, as long as both are on the full board."""

    def judge(text: str) -> DrcReport:
        there = [name for name in names if ident(name) in text and ident("A") in text and not is_cut_out(text)]
        found = (error("clearance", "A", name).model_copy(update={"severity": severity}) for name in there)
        return DrcReport(violations=tuple(found))

    return FakeKicad(judge)


def test_loose_ground_vias_are_no_obstacle_on_the_cut_out_and_all_other_ground_copper_is(tmp_path: Path) -> None:
    group = f'\t(group "block:right" (uuid "{ident("g")}") (members "{ident("held")}"))'
    arc = '\t(arc (start 9 11) (mid 9.5 11.5) (end 10 11) (width 0.25) (layer "F.Cu") (net "GND")'
    arc += f' (uuid "{ident("arc")}"))'
    track = segment("GND", "track").replace("(start 1 1) (end 2 1)", "(start 9 13) (end 10 13)")
    text = two_blocks(
        ground_via(9, 12, "on"),
        ground_via(10, 12, "locked", locked=True),
        ground_via(11, 12, "held"),
        arc,
        track,
        group,
    )
    router = FakeRouter()
    plan = _plan(tmp_path, text, router, FakeKicad())
    route_block(plan, "left", check_board(plan, text))
    ((_, _, routed_on),) = router.seen
    assert _names(routed_on) == {"locked", "held", "arc", "track"}


def test_the_thermal_vias_of_a_ground_tab_stay_obstacles_on_the_cut_out(tmp_path: Path) -> None:
    """They are drawn for the run and have neither a lock nor a UUID, as an old ground via may have."""
    text, router = (
        two_blocks(ground_via(9, 12, "on")).replace(pad("2", 1, 0, "GND"), pad("2", 1, 0, "GND", w=1.2)),
        FakeRouter(),
    )
    plan = _plan(tmp_path, text, router, FakeKicad())
    cooled = replace(plan, coolings=cooling_layout(plan.board, ["R2"]))
    route_block(cooled, "left", check_board(plan, text))
    ((_, _, routed_on),) = router.seen
    assert "GND" in {via.net for via in read_board(routed_on).vias}
    assert _names(routed_on) == set()


@pytest.mark.parametrize("severity", [Severity.ERROR, Severity.WARNING])
def test_only_the_vias_in_the_way_go_and_every_other_byte_of_the_board_stays(
    tmp_path: Path, severity: Severity
) -> None:
    kept = (ground_via(8, 13, "far"), ground_via(8.5, 12, "locked", locked=True), segment("GND", "track"))
    text = two_blocks(ground_via(8.2, 12.1, "on"), kept[0], ground_via(9, 12.5, "near"), *kept[1:])
    plan = _plan(tmp_path, text, FakeRouter(starts=_THROUGH), _too_near(["near"], severity))
    result = route_block(plan, "left", check_board(plan, text))
    bare = _plan(tmp_path / "bare", two_blocks(*kept), FakeRouter(starts=_THROUGH), FakeKicad())
    assert result.data.faults == [] and result.board is not None
    expected = route_block(bare, "left", check_board(bare, two_blocks(*kept))).board
    assert expected is not None and result.board.text == expected.text
    assert _names(result.board.text) == {"far", "locked", "track"}


def test_a_locked_via_too_close_to_the_new_track_is_the_blocks_fault_and_stays(tmp_path: Path) -> None:
    text = two_blocks(ground_via(9, 12.5, "locked", locked=True))
    plan = _plan(tmp_path, text, FakeRouter(starts=_THROUGH), _too_near(["locked"]))
    result = route_block(plan, "left", check_board(plan, text))
    assert [fault.message for fault in result.data.faults] == ["the full board gains DRC errors: clearance 1"]
    assert result.board is not None and _names(result.board.text) == {"locked"}


@pytest.mark.parametrize("count", [1, 20])
def test_the_board_is_checked_as_often_for_one_via_in_the_way_as_for_twenty(tmp_path: Path, count: int) -> None:
    names = [f"near{i}" for i in range(count)]
    text = two_blocks(*(ground_via(9 + i, 25, name) for i, name in enumerate(names)))
    kicad = _too_near(names)
    plan = _plan(tmp_path, text, FakeRouter(starts=_THROUGH), kicad)
    result = route_block(plan, "left", check_board(plan, text))
    assert result.board is not None and _names(result.board.text) == set()
    on_the_board = [text for text in kicad.checked if not is_cut_out(text)]
    assert [len(_names(text)) for text in on_the_board] == [count, count, 0]


def test_ground_copper_kicad_puts_on_the_net_of_the_new_track_is_the_blocks_fault(tmp_path: Path) -> None:
    """A ground track is an obstacle, so this is a router's slip; KiCad's DRC says nothing of it."""
    track = segment("GND", "track")

    def fill(text: str) -> str:
        return text.replace(track, track.replace('"GND"', '"A"')) if ident("A") in text else text

    plan = _plan(tmp_path, two_blocks(track), FakeRouter(starts=_THROUGH), FakeKicad(fill=fill))
    data = route_block(plan, "left", check_board(plan, two_blocks(track))).data
    assert [(fault.kind, fault.message) for fault in data.faults] == [
        (FaultKind.BOARD_ERROR, "KiCad puts ground copper on the net of the copper it touches: GND at (1, 1)")
    ]


def test_ground_copper_on_another_net_before_the_block_is_not_its_fault(tmp_path: Path) -> None:
    track = segment("GND", "track")
    kicad = FakeKicad(fill=lambda text: text.replace(track, track.replace('"GND"', '"LINK"')))
    plan = _plan(tmp_path, two_blocks(track), FakeRouter(starts=_THROUGH), kicad)
    assert route_block(plan, "left", check_board(plan, two_blocks(track))).data.faults == []
