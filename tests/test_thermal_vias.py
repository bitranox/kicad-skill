"""Which thermal vias stand, what is laid again after a router run, and what the result says when some are missing."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from board_fixtures import HAVE_KICAD_CLI
from cooled_board_fixtures import OUTSIDE, Q1, R1, cooled_board, overlapping
from krt_fixtures import fake_build
from role_fixtures import board, pad, part

from kicad_skill.adapters.krt.router import KrtRun
from kicad_skill.adapters.operations.ground_repair import ground_pours, with_pours
from kicad_skill.adapters.operations.kept_cooling import cooling_shortfalls, rerouted_cooling
from kicad_skill.adapters.operations.route_order import (
    PartReroute,
    cooling_data,
    reroute_part,
    route_board_ordered,
)
from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.adapters.operations.staged_run import StagedRun
from kicad_skill.domain.pcb.cooling import CoolingRules, cooling_layout, laid_places
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import standing_cooling
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.thermal_vias import (
    loose_vias_of,
    standing_vias,
    with_thermal_vias,
    with_vias_of,
)
from kicad_skill.domain.pcb.zones import PourRules, filled_areas
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteRules, RouteScope, ScopeKind

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.cooling import Cooling

_ORDER = OrderRequest(given=GivenRoles(heat_sources=frozenset({"Q1"})))


def _layout(text: str) -> Cooling:
    (cooling,) = cooling_layout(read_board(text), ["Q1"])
    return cooling


def _all_stand(cooling: Cooling, text: str) -> bool:
    return standing_vias(cooling, read_board(text).vias) == len(cooling.vias)


def _without(text: str, points: Sequence[Point]) -> str:
    """The board text without the vias at ``points``, each on a line of its own."""
    lines = text.splitlines(keepends=True)
    gone = [f"(via (at {p.x:g} {p.y:g}) " for p in points]
    kept = [line for line in lines if not any(start in line for start in gone)]
    assert len(lines) - len(kept) == len(points)
    return "".join(kept)


def test_only_the_thermal_vias_that_stand_are_counted_and_the_part_is_named_with_both_numbers() -> None:
    text = cooled_board()
    cooling = _layout(text)
    lost = _without(text, cooling.vias[:3])
    planned = len(cooling.vias)
    assert [cooling_data(board, [cooling])[0].vias for board in (text, lost)] == [planned, planned - 3]
    assert cooling_shortfalls(text, [cooling], NetClearances()) == ()
    (entry,) = cooling_shortfalls(lost, [cooling], NetClearances())
    says = f"{planned - 3} of the {planned} thermal vias laid out for it are on the board"
    assert (entry.what, entry.reason) == ("cooling Q1", says)


def test_a_via_of_another_net_at_its_place_is_no_thermal_via() -> None:
    text = cooled_board()
    cooling = replace(_layout(text), net="OTHER")
    assert standing_vias(cooling, read_board(text).vias) == 0


def test_the_lost_thermal_vias_are_laid_again_and_no_standing_one_twice() -> None:
    text = cooled_board()
    cooling = _layout(text)
    again = with_thermal_vias(_without(text, cooling.vias[2:5]), [cooling], NetClearances())
    assert standing_vias(cooling, read_board(again).vias) == len(cooling.vias)
    assert (len(read_board(again).vias), overlapping(again)) == (len(read_board(text).vias), [])
    assert with_thermal_vias(text, [cooling], NetClearances()) == text


def test_a_thermal_via_the_user_deleted_is_not_asked_for() -> None:
    text = cooled_board()
    cooling = _layout(text)
    (stand,) = standing_cooling(_without(text, cooling.vias[:1]), [cooling])
    assert stand.vias == cooling.vias[1:]


def test_a_ground_via_a_run_took_comes_back_as_it_was() -> None:
    text = cooled_board()
    vias = loose_vias_of(text, ["GND"])
    assert len(vias) == len(read_board(text).vias)
    bare = _without(text, [Point(45, 5)])
    back = with_vias_of(bare, vias)
    assert OUTSIDE in back
    assert len(read_board(back).vias) == len(read_board(text).vias)
    assert (with_vias_of(text, vias), loose_vias_of(text, []), loose_vias_of(text, ["A"])) == (text, (), ())


@pytest.mark.parametrize(("returncode", "text"), [(0, "routed, kept"), (1, "routed")])
def test_what_follows_a_run_is_done_after_one_that_succeeded_only(tmp_path: Path, returncode: int, text: str) -> None:
    copy = tmp_path / "b.kicad_pcb"

    def router(copy: Path, args: Sequence[str], /) -> KrtRun:
        copy.write_text("routed", encoding="utf-8")
        return KrtRun(args=tuple(args), returncode=returncode, log="")

    run = StagedRun(router, copy)
    run.after_run = lambda routed: f"{routed}, kept"
    assert run.route(["--nets", "A"]) is (returncode == 0)
    assert run.text == text


def test_a_board_that_gets_cooling_zones_loses_its_old_fills_and_no_other_one_does() -> None:
    text = cooled_board()
    filled = text.replace('(name "kicad_skill:cooling Q1")', '(name "x") (filled_polygon (layer "F.Cu") (pts))')
    pours = ground_pours(read_board(filled), ["GND"])
    assert "filled_polygon" not in with_pours(filled, pours, [_layout(text)], PourRules())
    assert with_pours(filled, pours, [], PourRules()) == filled


def test_a_reroute_leaves_a_board_without_cooling_copper_as_it_is() -> None:
    text = board(Q1, R1, OUTSIDE)
    cooling = rerouted_cooling(text, ("Q1",), NetClearances(), CoolingRules())
    assert (cooling.text, cooling.coolings, cooling.moved, cooling.after_run(text)) == (text, (), False, text)


@pytest.mark.parametrize("parts", [("Q1",), ("R1",), ()])
def test_a_reroute_keeps_the_cooling_copper_that_lies_right(parts: tuple[str, ...]) -> None:
    text = cooled_board()
    cooling = rerouted_cooling(text, parts, NetClearances(), CoolingRules())
    lost = _without(text, _layout(text).vias[:4])
    assert (cooling.text, cooling.moved) == (text, False)
    assert _all_stand(_layout(text), cooling.after_run(lost))


def _shifted(text: str) -> str:
    """The board with Q1 12 mm further down, as ``board move`` leaves it: its cooling copper where it was."""
    moved = text.replace(Q1.strip(), part("Q1", 20, 32, pad("1", -4, 0, "IN"), pad("2", 2, 0, "GND", w=5, h=5)).strip())
    assert moved != text
    return moved


def test_a_reroute_of_a_moved_heat_part_lays_its_cooling_copper_where_it_stands() -> None:
    old, moved = _layout(cooled_board()), _shifted(cooled_board())
    cooling = rerouted_cooling(moved, ("Q1",), NetClearances(), CoolingRules())
    new = _layout(moved)
    vias = read_board(cooling.text).vias
    assert (cooling.moved, standing_vias(new, vias)) == (True, len(new.vias))
    assert [v for v in vias if old.box.contains(v.position) and not new.box.contains(v.position)] == []
    assert cooling.text.count("kicad_skill:cooling Q1") == 2
    assert overlapping(cooling.text) == []


def test_a_reroute_of_another_part_leaves_the_cooling_copper_of_a_moved_heat_part() -> None:
    moved = _shifted(cooled_board())
    cooling = rerouted_cooling(moved, ("R1",), NetClearances(), CoolingRules())
    assert (cooling.text, cooling.moved) == (moved, False)


def test_a_heat_part_short_of_vias_in_the_same_box_gets_them_when_it_is_routed_again() -> None:
    text = cooled_board()
    cooling = rerouted_cooling(_without(text, _layout(text).vias[:5]), ("Q1",), NetClearances(), CoolingRules())
    assert cooling.moved and _all_stand(_layout(text), cooling.text)


#: A ground pad where no pour may go: its net stays open after the fill, so the router gets a ground pass.
_CUT_OFF = (
    part("R9", 10, 35, pad("1", -1, 0, "GND"), pad("2", 1, 0, "A")),
    '\t(zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (hatch edge 0.5) (connect_pads (clearance 0))'
    " (min_thickness 0.25) (keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour not_allowed)"
    " (footprints allowed)) (fill (thermal_gap 0.5) (thermal_bridge_width 0.5))"
    " (polygon (pts (xy 7 33) (xy 13 33) (xy 13 37) (xy 7 37))))",
)


@pytest.fixture
def swap(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, str], None]:
    """Have the stand-in router write the second text for the first one in every run."""
    return lambda old, new: monkeypatch.setenv("FAKE_KRT_SWAP", json.dumps([old, new]))


def _routed(folder: Path, text: str, command: str) -> tuple[str, Outcome]:
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    build = fake_build(folder / "cache")
    if command == "route all":
        outcome = route_board_ordered(pcb, order=_ORDER, settings=build, keep_partial=True)
    else:
        outcome = reroute_part(pcb, PartReroute("R1", _ORDER, keep_partial=True), settings=build)
    return pcb.read_text(encoding="utf-8"), outcome


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
@pytest.mark.parametrize("command", ["route all", "reroute"])
def test_a_thermal_via_lost_after_the_passes_is_missing_in_the_count_and_named(
    tmp_path: Path, swap: Callable[[str, str], None], command: str
) -> None:
    text = cooled_board().rstrip()[:-1] + "\n".join(_CUT_OFF) + "\n)\n"
    cooling = _layout(text)
    at = cooling.vias[0]
    # as KiCad writes a via, so only in the ground pass, which follows its first fill
    swap(f"(at {at.x:g} {at.y:g})\n\t\t(size 0.6)", "(at 48 38)\n\t\t(size 0.6)")
    written, outcome = _routed(tmp_path, text, command)
    planned = len(cooling.vias)
    assert standing_vias(cooling, read_board(written).vias) == planned - 1
    assert isinstance(outcome.data, RouteData) and outcome.data.order is not None
    assert [data.vias for data in outcome.data.order.cooling] == [planned - 1]
    says = f"{planned - 1} of the {planned} thermal vias laid out for it are on the board"
    assert [entry.reason for entry in outcome.skipped if entry.what == "cooling Q1"] == [says]


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_ground_via_the_router_takes_while_the_pour_is_off_the_board_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: Callable[[str, str], None]
) -> None:
    saved = tmp_path / "given"
    saved.mkdir()
    monkeypatch.setenv("FAKE_KRT_SAVE", str(saved))
    swap("(at 45 5) (size 0.6)", "(at 48 38) (size 0.6)")
    partner = part("R2", 40, 30, pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))  # gives R1 two nets to route
    written, _ = _routed(tmp_path, cooled_board().rstrip()[:-1] + partner + "\n)\n", "reroute")
    assert "(at 48 38) (size 0.6)" in (saved / "1.kicad_pcb").read_text(encoding="utf-8"), "a run took the via away"
    assert Point(45, 5) in [via.position for via in read_board(written).vias]


def test_a_heat_part_moved_by_less_than_a_via_gets_its_cooling_copper_anew() -> None:
    """Every via still overlaps the place it is laid out for, so only the box tells of the move."""
    text = cooled_board()
    moved = text.replace("(at 20 20)", "(at 20.1 20)", 1)
    new = _layout(moved)
    assert standing_vias(new, read_board(moved).vias) == len(new.vias)
    cooling = rerouted_cooling(moved, ("Q1",), NetClearances(), CoolingRules())
    assert cooling.moved and _all_stand(new, cooling.text)


def _component_request(action: RouteAction) -> RouteRequest:
    return RouteRequest(action=action, scope=RouteScope(kind=ScopeKind.COMPONENTS, names=("Q1",)), rules=RouteRules())


def _component_routed(folder: Path, text: str, action: RouteAction) -> tuple[str, Outcome]:
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    build = fake_build(folder / "cache")
    outcome = route_board(pcb, request=_component_request(action), settings=build, keep_partial=True)
    return pcb.read_text(encoding="utf-8"), outcome


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_plain_route_leaves_the_cooling_copper_of_a_moved_heat_part_where_it_is(tmp_path: Path) -> None:
    """A reroute of the same board is the control: it lays that copper anew."""
    moved = _shifted(cooled_board())
    for name, action, follows in (("route", RouteAction.ROUTE, False), ("again", RouteAction.REROUTE, True)):
        folder = tmp_path / name
        folder.mkdir()
        written, _ = _component_routed(folder, moved, action)
        assert (laid_places(written) == laid_places(moved)) is not follows
        assert not follows or filled_areas(written, "cooling Q1"), "what is laid anew comes back filled"


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_thermal_via_the_fill_after_a_component_reroute_loses_is_named(
    tmp_path: Path, swap: Callable[[str, str], None]
) -> None:
    """The router's track of ``IN`` runs over a thermal via, which KiCad then puts on ``IN``."""
    moved = _shifted(cooled_board())
    cooling = _layout(moved)
    at = min(cooling.vias, key=lambda via: via.x)
    track = f'(segment (start 16 32) (end {at.x:g} {at.y:g}) (width 0.25) (layer "F.Cu") (net "IN"))'
    swap(OUTSIDE, f"{OUTSIDE}\n\t{track}")
    written, outcome = _component_routed(tmp_path, moved, RouteAction.REROUTE)
    stand, planned = standing_vias(cooling, read_board(written).vias), len(cooling.vias)
    assert stand == planned - 1
    says = (
        f"{stand} of the {planned} thermal vias laid out for it are on the board; 1 had no room beside tracks or vias"
        " that stay; its keep-out is left off F.Cu, where a track lies in it"
    )
    assert [entry.reason for entry in outcome.skipped if entry.what == "cooling Q1"] == [says]
