"""What ``route all`` puts on a board before it routes, and how it repairs the grounds after, with stand-ins for the
router and KiCad."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from block_fixtures import FakeKicad, FakeRouter, open_link, two_blocks
from role_fixtures import board, filled, pad, part, via

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.ground_repair import (
    GroundRepair,
    board_coolings,
    ground_pours,
    repair_grounds,
    with_cooling_areas,
)
from kicad_skill.adapters.operations.staged_run import StagedRun
from kicad_skill.domain.check.report import DrcReport, Position, ReportItem, Severity, Violation
from kicad_skill.domain.pcb.cooling import CoolingRules, cooling_layout, cooling_zones, without_standing_vias
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import PourRules, ZoneShape, cut_items, insert_items, zone_item
from kicad_skill.domain.routing.kept_widths import StoodWidths
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import RouteRules
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic

_LEFT = Box(0, 0, 20, 40)
_RIGHT = Box(30, 0, 50, 40)
_SOLID = "(zone_connect 2)"


def _zone(net: str, box: Box) -> str:
    """An unfilled zone of ``net`` over ``box``, as a board's designer draws it."""
    return zone_item(net, "F.Cu", ZoneShape(box.polygon()), name=f"drawn {net}")


def _two_grounds() -> str:
    """GNDA's zone over the left of the board, GNDD's over the right, a part with a pad of each in its own."""
    return board(
        part("R1", 10, 10, pad("1", -1, 0, "GNDA"), pad("2", 1, 0, "A")),
        part("R2", 40, 10, pad("1", -1, 0, "GNDD"), pad("2", 1, 0, "A")),
        _zone("GNDA", _LEFT),
        _zone("GNDD", _RIGHT),
    )


def _starved(x: float, y: float) -> Violation:
    """KiCad's finding on the pad centred at ``(x, y)``: too few relief spokes."""
    at = Position(x=x, y=y)
    return Violation(
        type="starved_thermal", severity=Severity.ERROR, items=(ReportItem(uuid="z"), ReportItem(uuid="p", pos=at))
    )


def _open(*nets: str) -> DrcReport:
    return DrcReport(unconnected_items=tuple(open_link(net) for net in nets))


def _always(report: DrcReport) -> Callable[[str], DrcReport]:
    def judge(text: str) -> DrcReport:
        del text
        return report

    return judge


def _repaired(
    folder: Path, text: str, router: FakeRouter, kicad: FakeKicad, order: OrderRequest | None = None
) -> tuple[StagedRun, GroundRepair]:
    """The repair of every ground of ``text`` on a staged copy in ``folder``."""
    copy = folder / "b.kicad_pcb"
    copy.write_text(text, encoding="utf-8")
    run = StagedRun(router, copy)
    grounds = sorted({p.net for fp in read_board(text).footprints for p in fp.pads if p.net.startswith("GND")})
    pours = ground_pours(read_board(text), grounds)
    return run, repair_grounds(run, pours, order or OrderRequest(), refill=kicad)


def test_the_repair_checks_the_board_only_through_the_refill_it_is_given(tmp_path: Path) -> None:
    # every board text a check sees is one the repair itself or this refill wrote: a kicad-cli run of the repair's
    # own would save the copy its own way in between, or leave a check out of the list
    router = FakeRouter()
    kicad = FakeKicad(
        judge=lambda text: _open("GND") if not router.runs else DrcReport(violations=(_starved(10, 10.5),))
    )
    text = two_blocks()
    run, _ = _repaired(tmp_path, text, router, kicad)
    before, routed, solid = kicad.checked
    assert before == text
    assert "(segment" in routed
    assert _SOLID not in routed
    assert _SOLID in solid
    assert run.text == solid


def test_grounds_the_pours_join_whole_are_checked_and_left_alone(tmp_path: Path) -> None:
    router, kicad = FakeRouter(), FakeKicad()
    run, repair = _repaired(tmp_path, two_blocks(), router, kicad)
    assert run.text == two_blocks()
    assert router.runs == []
    assert (repair.ok, repair.passes, repair.open_after, repair.stitched) == (True, (), {}, {})
    assert (repair.necked, repair.solid) == ((), ())
    assert repair.left is not None
    assert (repair.left.report, repair.left.open, repair.left.starved) == (DrcReport(), {}, ())


def test_each_open_ground_is_routed_alone_with_the_other_grounds_zone_fenced_off(tmp_path: Path) -> None:
    router = FakeRouter()
    kicad = FakeKicad(judge=lambda _text: DrcReport() if router.runs else _open("GNDD", "GNDA", "GNDA", "A"))
    run, repair = _repaired(tmp_path, _two_grounds(), router, kicad)
    assert repair.open_after == {"GNDA": 2, "GNDD": 1}
    assert [(done.name, done.nets) for done in repair.passes] == [
        ("ground GNDA", ["GNDA"]),
        ("ground GNDD", ["GNDD"]),
    ]
    (first, _, during_first), (second, _, during_second) = router.seen
    assert (first, second) == (["GNDA"], ["GNDD"])
    assert ("fence GNDD 0" in during_first, "fence GNDA 0" in during_first) == (True, False)
    assert ("fence GNDA 0" in during_second, "fence GNDD 0" in during_second) == (True, False)
    assert "fence" not in run.text


def test_a_ground_pass_runs_at_the_orders_supply_width(tmp_path: Path) -> None:
    router = FakeRouter()
    _repaired(tmp_path, two_blocks(), router, FakeKicad(judge=_always(_open("GND"))), OrderRequest(supply_width=0.9))
    (args,) = router.runs
    assert "0.9" in args


@pytest.mark.parametrize("fits", [True, False])
def test_a_ground_whose_old_width_does_not_pass_is_routed_again_at_the_orders_own(tmp_path: Path, fits: bool) -> None:
    router = FakeRouter()
    kicad = FakeKicad(judge=lambda _text: DrcReport() if fits and router.runs else _open("GND"))
    order = OrderRequest(supply_width=0.6, stood=StoodWidths({"GND": 1.1}))
    run, repair = _repaired(tmp_path, two_blocks(), router, kicad, order)
    widths = [args[args.index("--power-nets-widths") + 1] for args in router.runs]
    assert widths == (["1.1"] if fits else ["1.1", "0.6"])
    assert [done.nets for done in repair.passes] == [["GND"]] * len(widths)
    assert run.narrower == (set() if fits else {"GND"})


def test_an_island_of_the_pour_gets_a_stitch_via_of_the_orders_size_before_any_track(tmp_path: Path) -> None:
    front = filled("F.Cu", (0, 0, 40, 20))
    back = filled("B.Cu", (0, 0, 15, 20), (25, 0, 40, 20))
    text = board(part("R1", 45, 30, pad("1", 0, 0, "GND")), front, back, via(5, 10, "GND"))
    kicad = FakeKicad(judge=lambda seen: _open("GND") if len(read_board(seen).vias) == 1 else DrcReport())
    router = FakeRouter()
    order = OrderRequest(rules=RouteRules(via_size=0.8, via_drill=0.4))
    run, repair = _repaired(tmp_path, text, router, kicad, order)
    assert repair.stitched == {"GND": 1}
    added = read_board(run.text).vias[-1]
    assert (added.net, added.size, added.drill) == ("GND", 0.8, 0.4)
    assert repair.open_after == {"GND": 1}
    assert router.runs == []


@pytest.mark.parametrize("neck", [False, True])
def test_a_ground_its_pass_leaves_open_is_narrowed_only_when_the_order_allows_it(tmp_path: Path, neck: bool) -> None:
    router = FakeRouter()
    kicad = FakeKicad(judge=_always(_open("GND")))
    _, repair = _repaired(tmp_path, two_blocks(), router, kicad, OrderRequest(ground_neck=neck))
    assert [done.name for done in repair.passes] == ["ground GND", *(["ground GND neck"] if neck else [])]
    assert repair.necked == (("GND",) if neck else ())
    assert [args[args.index("--escalation") + 1] for args in router.runs[1:]] == (["board"] if neck else [])
    assert repair.left is not None
    assert repair.left.open == {"GND": 1}


def test_only_a_starved_pad_is_joined_solidly_and_one_that_stays_starved_is_named_as_left(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        other = _starved(36, 10).model_copy(update={"type": "clearance"})
        still = (_starved(11, 14), other)
        return DrcReport(violations=still if _SOLID in text else (_starved(10, 10.5), _starved(10, 10.5), *still))

    run, repair = _repaired(tmp_path, two_blocks(), FakeRouter(), FakeKicad(judge=judge))
    assert repair.solid == (("R1", "3"), ("R2", "2"))
    assert run.text.count(_SOLID) == 2
    assert repair.left is not None
    assert repair.left.starved == (("R2", "2"),)
    assert repair.left.report == judge(run.text)


def test_a_failed_ground_pass_ends_the_passes_takes_the_fence_away_and_still_says_what_is_left(tmp_path: Path) -> None:
    router = FakeRouter(fails=frozenset({"GNDA"}))
    kicad = FakeKicad(judge=_always(_open("GNDA", "GNDD")))
    run, repair = _repaired(tmp_path, _two_grounds(), router, kicad, OrderRequest(ground_neck=True))
    assert not repair.ok
    assert [done.name for done in repair.passes] == ["ground GNDA"]
    assert repair.necked == ()
    assert "fence" not in run.text
    assert repair.left is not None
    assert repair.left.open == {"GNDA": 1, "GNDD": 1}


def test_the_one_ground_without_a_zone_pours_over_the_rest_on_both_layers() -> None:
    text = _two_grounds().replace(_zone("GNDD", _RIGHT), "")
    pours = ground_pours(read_board(text), ("GNDA", "GNDD"))
    assert pours.rest == "GNDD"
    drawn = [zone for zone in read_board(insert_items(text, pours.items(PourRules()))).zones if zone.net == "GNDD"]
    assert [(zone.net, zone.layers) for zone in drawn] == [("GNDD", ("F.Cu",)), ("GNDD", ("B.Cu",))]
    outline, hole = drawn[0].polygons
    assert outline.box == Box(0, 0, 50, 40)
    assert hole.box.x1 == pytest.approx(_LEFT.x1 + PourRules().split_gap)


def test_grounds_that_all_have_a_zone_get_no_pour() -> None:
    pours = ground_pours(read_board(_two_grounds()), ("GNDA", "GNDD"))
    assert (pours.rest, pours.items(PourRules())) == (None, [])


def test_two_grounds_without_a_zone_are_refused_by_name() -> None:
    bare = read_board(_two_grounds().replace(_zone("GNDA", _LEFT), "").replace(_zone("GNDD", _RIGHT), ""))
    with pytest.raises(InputError, match="GNDA, GNDD have no zone"):
        ground_pours(bare, ("GNDA", "GNDD"))


def test_a_pour_on_a_board_without_an_outline_is_refused() -> None:
    with pytest.raises(InputError, match="no outline to pour the ground over"):
        ground_pours(replace(read_board(two_blocks()), outline=None), ("GND",))


def test_a_cooling_area_is_a_keep_out_thermal_vias_and_a_solid_tab_pad_without_any_pour() -> None:
    text = board(part("U1", 25, 20, pad("2", 0, -2, "VOUT", w=6, h=6), pad("1", 0, 3.5, "GND")))
    coolings = cooling_layout(read_board(text), ("U1",))
    cooled = with_cooling_areas(text, coolings, NetClearances())
    read = read_board(cooled)
    assert [(zone.is_keepout, zone.net) for zone in read.zones] == [(True, "")]
    assert read.vias
    assert {found.net for found in read.vias} == {"VOUT"}
    assert len(read.vias) == len(coolings[0].vias)
    assert cooled.count(_SOLID) == 1


def _regulators(*refs: str) -> str:
    """Parts with a large tab on ``VOUT`` in a row."""
    tab, pin = pad("2", 0, -2, "VOUT", w=6, h=6), pad("1", 0, 3.5, "GND")
    return board(*(part(ref, 13 + 24 * at, 20, tab, pin) for at, ref in enumerate(refs)))


def _laid(text: str, *refs: str) -> str:
    """``text`` as ``route all`` leaves it on the heat parts ``refs``."""
    coolings = cooling_layout(read_board(text), refs)
    return insert_items(with_cooling_areas(text, coolings, NetClearances()), cooling_zones(coolings))


def _zone_names(text: str) -> list[str]:
    return sorted(re.findall(r'\(name "([^"]*)"\)', text))


def test_cooling_copper_laid_again_takes_the_place_of_what_an_earlier_run_laid() -> None:
    text = _regulators("U1")
    once = _laid(text, "U1")
    twice = _laid(once, "U1")
    assert _zone_names(twice) == _zone_names(once)
    assert len(_zone_names(once)) == 3
    assert read_board(twice).vias == read_board(once).vias, "no via is drilled where one stands"


def test_an_earlier_cooling_via_that_was_deleted_is_laid_again() -> None:
    once = _laid(_regulators("U1"), "U1")
    first = next(item for item in spans(once).items if item.head == "via")
    again = _laid(cut_items(once, [first]), "U1")
    assert {via.position for via in read_board(again).vias} == {via.position for via in read_board(once).vias}
    assert len(read_board(again).vias) == len(read_board(once).vias)


def test_only_a_standing_via_of_the_tabs_net_that_would_overlap_takes_a_thermal_vias_place() -> None:
    text = _regulators("U1")
    coolings = cooling_layout(read_board(text), ("U1",))
    first, second, third = coolings[0].vias[:3]
    size = 0.6
    near = via(first.x + size - 0.01, first.y, "VOUT")  # overlaps the first by a hair
    foreign = via(second.x, second.y, "GND")
    standing = read_board(insert_items(text, [near, foreign])).vias
    assert {found.size for found in standing} == {size}
    (kept,) = without_standing_vias(coolings, standing)
    assert first not in kept.vias
    assert second in kept.vias, "room beside other nets is with_room's to judge"
    apart = read_board(insert_items(text, [via(third.x, third.y - size - 0.01, "VOUT")])).vias
    assert third in without_standing_vias(coolings, apart)[0].vias


@pytest.mark.parametrize("net", ["VOUT", "GND"])
def test_a_standing_via_nearer_than_the_boards_hole_rule_takes_a_thermal_vias_place(net: str) -> None:
    """KiCad measures between holes whatever their nets; copper that does not overlap leaves no crossing to show."""
    text = _regulators("U1")
    for gap, stays in ((0.3, True), (0.5, False)):
        coolings = cooling_layout(read_board(text), ("U1",), CoolingRules(hole_to_hole=gap))
        point = next(v for v in coolings[0].vias if v.y == min(w.y for w in coolings[0].vias))
        standing = read_board(insert_items(text, [via(point.x, point.y - 0.65, net)])).vias
        (kept,) = without_standing_vias(coolings, standing)
        assert (point in kept.vias) is stays
        assert len(kept.vias) >= len(coolings[0].vias) - 1


def test_a_small_vias_hole_is_measured_by_its_own_drill() -> None:
    text = _regulators("U1")
    coolings = cooling_layout(read_board(text), ("U1",), CoolingRules(hole_to_hole=0.5))
    point = min(coolings[0].vias, key=lambda v: (v.y, v.x))
    wide = via(point.x, point.y - 0.95, "VOUT").replace("(size 0.6) (drill 0.3)", "(size 0.9) (drill 0.7)")
    (kept,) = without_standing_vias(coolings, read_board(insert_items(text, [wide])).vias)
    assert point not in kept.vias


def test_zones_of_the_user_and_of_another_part_stay_when_cooling_copper_is_laid() -> None:
    own = [
        zone_item("VOUT", "F.Cu", ZoneShape(Box(1, 30, 9, 39).polygon()), name="drawn").replace("kicad_skill:", ""),
        zone_item("GND", "B.Cu", ZoneShape(Box(1, 1, 49, 39).polygon()), name="pour GND"),
    ]
    text = insert_items(_laid(_regulators("U1", "U10"), "U1", "U10"), own)
    laid = _laid(text, "U1")
    assert _zone_names(laid) == _zone_names(text), "U10's zones are not U1's"


def test_a_board_without_earlier_cooling_zones_gets_no_via_where_one_stands() -> None:
    text = _regulators("U1")
    coolings = cooling_layout(read_board(text), ("U1",))
    point = coolings[0].vias[0]
    standing = insert_items(text, [via(point.x, point.y, "VOUT")])
    laid = read_board(with_cooling_areas(standing, coolings, NetClearances())).vias
    assert len(laid) == len(coolings[0].vias)
    assert len({found.position for found in laid}) == len(laid)


def test_the_cooling_copper_keeps_the_hole_rule_of_the_project_beside_the_board(tmp_path: Path) -> None:
    pcb, read = tmp_path / "b.kicad_pcb", read_board(_regulators("U1"))
    assert board_coolings(pcb, read, ("U1",))[0].rules == CoolingRules()
    rules = '{"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.7}}}}'
    pcb.with_suffix(".kicad_pro").write_text(rules, encoding="utf-8")
    (cooling,) = board_coolings(pcb, read, ("U1",))
    assert cooling.rules == CoolingRules(hole_to_hole=0.7)
    assert cooling == cooling_layout(read, ("U1",), CoolingRules(hole_to_hole=0.7))[0]


def test_an_island_of_a_ground_the_file_escapes_is_stitched_on_the_net_the_file_holds(tmp_path: Path) -> None:
    held = "PWR{slash}GND"
    front = filled("F.Cu", (0, 0, 40, 20), net=held)
    back = filled("B.Cu", (0, 0, 15, 20), (25, 0, 40, 20), net=held)
    text = board(part("R1", 45, 30, pad("1", 0, 0, held)), front, back, via(5, 10, held))
    kicad = FakeKicad(judge=lambda seen: _open("PWR/GND") if len(read_board(seen).vias) == 1 else DrcReport())
    copy = tmp_path / "b.kicad_pcb"
    copy.write_text(text, encoding="utf-8")
    run = StagedRun(FakeRouter(), copy)
    repair = repair_grounds(run, ground_pours(read_board(text), ["PWR/GND"]), OrderRequest(), refill=kicad)
    assert repair.stitched == {"PWR/GND": 1}
    assert [item.net for item in copper_items(run.text)] == [held, held]
