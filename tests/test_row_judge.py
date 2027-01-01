"""Whether a placement put into rows is better than its start: what is measured, each gate, each place in the rank."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from cooled_board_fixtures import cooled_board, tht_board
from role_fixtures import board, cap, ic, pad, part

from kicad_skill.domain.finding import Finding
from kicad_skill.domain.pcb.alignment import AlignmentFigure
from kicad_skill.domain.pcb.cooling import cooling_layout
from kicad_skill.domain.pcb.copper_fit import CopperMisfit, StandingVia, misfits_beside_vias
from kicad_skill.domain.pcb.empty_rectangle import EmptyRectangle
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.part_kinds import standing
from kicad_skill.domain.pcb.plug_room import PlugLack, PlugShortfall, PlugShortfalls, plug_shortfalls
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.row_judge import (
    CapacitorGap,
    Gate,
    PlacementFigures,
    Pose,
    RowTerms,
    SearchEnd,
    Worth,
    bulk_growth,
    kept_findings,
    missed,
    placement_figures,
    rank,
    worth_writing,
)
from kicad_skill.domain.placement import move_footprint

_HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
_FINE = SearchEnd(legal=True, broken=0.0, misfits=(), beside_vias=())


def _calm(figure: int) -> AlignmentFigure:
    alone = tuple(f"R{n}" for n in range(figure))
    return AlignmentFigure(rows=(), alone=alone, more_lines=0, turned=(), uneven=(), opposed=(), looks_away=())


def _plugs(*missing: float) -> PlugShortfalls:
    pairs = tuple(PlugShortfall(f"J{n}", f"R{n}", gap, 1.5, f"J{n}", "") for n, gap in enumerate(missing, 1))
    lacks = tuple(PlugLack(f"J{n}", "pin header", gap) for n, gap in enumerate(missing, 1) if gap)
    return PlugShortfalls(movable=pairs, standing=(PlugShortfall("J8", "J9", 1.0, 1.5, "J8", ""),), lacks=lacks)


def _empty(area: float) -> EmptyRectangle:
    return EmptyRectangle(Box(0, 0, 10, area / 10))


def _finding(rule: str, *items: str) -> Finding:
    return Finding(rule, "warning", f"{' and '.join(items)}: 3.2 mm", None, items)


_INFO = replace(_finding("decoupling-orientation", "C1"), severity="info")
_SMALL = CapacitorGap("C1", "U1.8", bulk=False, gap=2.0)
_BULK = CapacitorGap("C2", "U1.8", bulk=True, gap=4.0)
_START = PlacementFigures(
    alignment=_calm(30),
    empty=_empty(100),
    crossings=5,
    links=200.0,
    gaps=(_SMALL, _BULK),
    plugs=_plugs(0.2),
    names_left=("R7",),
    findings=(_finding("thermal-distance", "R1", "Q1"), _finding("group-intrusion", "R2")),
    cooling={"Q1": 100.0, "Q2": 50.0},
    stands={"H1": (Pose(5, 5, 0, Side.FRONT),)},
)
#: A candidate that passes; each test below changes one thing in it.
_BETTER = replace(_START, alignment=_calm(29))


def _missed(
    after: PlacementFigures, end: SearchEnd = _FINE, *, before: PlacementFigures = _START
) -> list[tuple[Gate, str, float | None]]:
    found = missed(before, after, end)
    assert all(miss.message for miss in found)
    return [(miss.gate, miss.what, None if miss.by is None else round(miss.by, 6)) for miss in found]


# --- the gates -----------------------------------------------------------------------------------


def test_the_start_itself_misses_only_that_it_is_no_calmer() -> None:
    assert _missed(_START) == [(Gate.CALMER, "", 0)]
    assert _missed(_BETTER) == []


def test_a_search_that_did_not_end_legal() -> None:
    assert _missed(_BETTER, replace(_FINE, legal=False, broken=0.75)) == [(Gate.LEGAL, "", 0.75)]


def test_a_part_that_does_not_fit_and_one_beside_a_via_that_stays() -> None:
    near = CopperMisfit("pad 1 of R4", "a thermal via of Q1", 0.2)
    end = replace(_FINE, misfits=("R3",), beside_vias=(near,))
    assert _missed(_BETTER, end) == [(Gate.MISFIT, "R3", None), (Gate.BESIDE_VIA, "pad 1 of R4", None)]
    assert missed(_START, _BETTER, end)[1].message == "pad 1 of R4 lies nearer than 0.2 mm to a thermal via of Q1"


@pytest.mark.parametrize(("gap", "misses"), [(0.1, [Gate.BESIDE_VIA]), (0.3, [])], ids=["beside", "clear"])
def test_a_part_put_beside_a_thermal_via_is_told_by_what_judges_the_moved_board(gap: float, misses: list[Gate]) -> None:
    text = cooled_board()
    via = min(read_board(text).vias, key=lambda via: (via.position.x, via.position.y))
    # R1's pad 2 reaches 1.5 mm to the right of its middle; the via's copper begins at its radius.
    spot = (via.position.x - via.size / 2 - gap - 1.5, via.position.y)
    moved = move_footprint(text, "R1", to=spot).text
    beside = misfits_beside_vias(moved, (), [StandingVia(via, "Q1")], parts=("R1",), clearances=NetClearances())
    found = missed(_START, _BETTER, replace(_FINE, beside_vias=beside))
    assert [miss.gate for miss in found] == misses
    assert all("R1" in miss.what and "a thermal via of Q1" in miss.message for miss in found)


@pytest.mark.parametrize(
    ("poses", "by"),
    [
        ((Pose(5.3, 5.4, 0, Side.FRONT),), 0.5),
        ((Pose(5, 5, 90, Side.FRONT),), 0.0),
        ((Pose(5, 5, 0, Side.BACK),), 0.0),
        ((), None),
    ],
    ids=["shifted", "turned", "flipped", "gone"],
)
def test_a_standing_part_that_moved(poses: tuple[Pose, ...], by: float | None) -> None:
    assert _missed(replace(_BETTER, stands={"H1": poses})) == [(Gate.STANDING, "H1", by)]


def test_a_part_refused_that_was_not() -> None:
    lying = _finding("courtyard-overlap", "R3", "R4")
    after = replace(_BETTER, findings=(*_START.findings, lying))
    assert _missed(after) == [(Gate.REFUSED, "courtyard-overlap R3 R4", None)]
    assert missed(_START, after, _FINE)[0].message == "R3 and R4: 3.2 mm"


def test_a_new_finding_whatever_its_severity() -> None:
    after = replace(_BETTER, findings=(*_START.findings, _INFO))
    assert _missed(after) == [(Gate.FINDING, "decoupling-orientation C1", None)]


def test_a_finding_that_was_there_is_not_new_though_its_figures_changed() -> None:
    warmer = replace(_START.findings[0], message="R1 and Q1: 2.9 mm", at=(1, 1))
    assert _missed(replace(_BETTER, findings=(warmer,))) == []
    assert _missed(replace(_BETTER, findings=(warmer, warmer))) == [(Gate.FINDING, "thermal-distance R1 Q1", None)]
    worse = replace(warmer, severity="error")
    assert _missed(replace(_BETTER, findings=(worse,))) == [(Gate.FINDING, "thermal-distance R1 Q1", None)]


def test_the_findings_that_stay_are_told_in_their_new_words_and_as_often_as_they_were_there() -> None:
    warmer = replace(_START.findings[0], message="R1 and Q1: 2.9 mm", at=(1, 1))
    assert kept_findings(_START.findings, (warmer, _INFO, warmer)) == (warmer,)
    assert kept_findings(_START.findings, (replace(warmer, severity="error"),)) == ()
    assert kept_findings(_START.findings, ()) == ()


def test_parts_in_other_blocks_are_counted_not_named_one_by_one() -> None:
    other, third = _finding("group-intrusion", "R5"), _finding("group-intrusion", "R6")
    assert _missed(replace(_BETTER, findings=(other,))) == []
    assert _missed(replace(_BETTER, findings=(other, third))) == [(Gate.INTRUSION, "R5, R6", 1)]
    twice = replace(_BETTER, findings=(_START.findings[1], _START.findings[1]))
    assert _missed(twice) == [(Gate.INTRUSION, "R2", 1)]


def test_a_small_capacitor_further_from_its_pin() -> None:
    assert _missed(replace(_BETTER, gaps=(replace(_SMALL, gap=2.005), _BULK))) == []
    assert _missed(replace(_BETTER, gaps=(replace(_SMALL, gap=2.006), _BULK))) == [(Gate.CAPACITOR, "C1", 0.006)]


def test_a_bulk_capacitor_may_go_ten_millimetres_away_or_stay_as_far_as_it_was() -> None:
    assert _missed(replace(_BETTER, gaps=(_SMALL, replace(_BULK, gap=10.0)))) == []
    assert _missed(replace(_BETTER, gaps=(_SMALL, replace(_BULK, gap=10.5)))) == [(Gate.BULK, "C2", 0.5)]
    far = replace(_START, gaps=(_SMALL, replace(_BULK, gap=14.0)))
    assert missed(far, replace(far, alignment=_calm(29)), _FINE) == ()
    further = replace(far, alignment=_calm(29), gaps=(_SMALL, replace(_BULK, gap=14.5)))
    assert [(miss.gate, miss.by) for miss in missed(far, further, _FINE)] == [(Gate.BULK, 0.5)]


def test_airwires_more_than_a_twentieth_longer() -> None:
    assert _missed(replace(_BETTER, links=210.0)) == []
    assert _missed(replace(_BETTER, links=210.5)) == [(Gate.LINKS, "", 0.5)]


def test_a_larger_empty_rectangle() -> None:
    assert _missed(replace(_BETTER, empty=_empty(99))) == []
    assert _missed(replace(_BETTER, empty=_empty(100.01))) == [
        (Gate.EMPTY, "from (0.00, 0.00) to (10.00, 10.00)", 0.01)
    ]


def test_each_plug_that_lacks_more_than_it_did_is_named_with_both_figures() -> None:
    assert _missed(replace(_BETTER, plugs=_plugs(0.2))) == []
    assert _missed(replace(_BETTER, plugs=_plugs())) == []
    # What one plug gains makes up for no other's loss, and each that loses is named.
    assert _missed(replace(_BETTER, plugs=_plugs(0.0, 0.1))) == [(Gate.PLUG, "J2", 0.1)]
    after = replace(_BETTER, plugs=_plugs(0.203, 0.3))
    assert _missed(after) == [(Gate.PLUG, "J1", 0.003), (Gate.PLUG, "J2", 0.3)]
    assert [miss.message for miss in missed(_START, after, _FINE)] == [
        "J1 (pin header) lacks 0.203 mm of plug room, 0.200 before",
        "J2 (pin header) lacks 0.300 mm of plug room, 0.000 before",
    ]


@pytest.mark.parametrize("had", [0.0, 0.2, 0.2004999])
def test_what_the_last_written_digit_of_a_shift_takes_from_a_plug_is_no_loss(had: float) -> None:
    before = replace(_START, plugs=_plugs(had))
    for dust in (0.000023, 0.0002, 0.0009):
        assert _missed(replace(_BETTER, plugs=_plugs(had + dust)), before=before) == []
    assert _missed(replace(_BETTER, plugs=_plugs(had + 0.005)), before=before) == [(Gate.PLUG, "J1", 0.005)]


def test_a_plug_that_is_refused_shows_two_different_figures() -> None:
    for step in range(1, 60):
        had, lacks = 0.2, 0.2 + step / 10_000
        for miss in missed(replace(_START, plugs=_plugs(had)), replace(_BETTER, plugs=_plugs(lacks)), _FINE):
            shown = re.findall(r"\d+\.\d{3}", miss.message)
            assert len(shown) == 2
            assert shown[0] != shown[1], miss.message


def test_another_part_may_take_the_place_of_the_one_a_plug_lacked_room_beside() -> None:
    def beside(other: str, missing: float) -> PlugShortfalls:
        pair = PlugShortfall("J1", other, missing, 1.5, "J1", "pin header")
        return PlugShortfalls(movable=(pair,), standing=(), lacks=(PlugLack("J1", "pin header", missing),))

    before = replace(_START, plugs=beside("R1", 0.2))
    assert missed(before, replace(_BETTER, plugs=beside("R2", 0.2)), _FINE) == ()
    assert [miss.what for miss in missed(before, replace(_BETTER, plugs=beside("R2", 0.21)), _FINE)] == ["J1"]


@pytest.mark.parametrize(
    ("figure", "missing", "candidate"),
    [(29, 0.2, True), (33, 0.0, False), (34, 0.2, False), (30, 0.1, True), (30, 0.2, False)],
)
def test_only_a_calmer_placement_is_a_candidate(figure: int, missing: float, candidate: bool) -> None:
    after = replace(_START, alignment=_calm(figure), plugs=_plugs(missing))
    assert _missed(after) == ([] if candidate else [(Gate.CALMER, "", figure - 30)])


@pytest.mark.parametrize(
    ("before", "after", "worth"),
    [
        ((40, 0.0), (38, 0.0), None),
        ((40, 0.0), (37, 0.0), None),
        ((21, 0.0), (19, 0.0), None),
        ((40, 0.0), (35, 0.0), Worth.CALMER),
        ((30, 0.0), (27, 0.0), Worth.CALMER),
        ((9, 0.0), (8, 0.0), Worth.CALMER),
        ((30, 5.0), (27, 4.0), Worth.CALMER),
        ((30, 0.1), (30, 0.0), Worth.PLUG_ROOM),
        ((30, 5.0), (29, 0.09), Worth.PLUG_ROOM),
        ((30, 0.09), (30, 0.0), None),
        ((30, 5.0), (29, 0.1), None),
        ((30, 5.0), (31, 0.0), None),
        ((0, 0.0), (0, 0.0), None),
    ],
)
def test_a_placement_is_worth_writing_a_tenth_calmer_or_for_the_plug_room_it_gives(
    before: tuple[int, float], after: tuple[int, float], worth: Worth | None
) -> None:
    was, now = (replace(_START, alignment=_calm(figure), plugs=_plugs(gap)) for figure, gap in (before, after))
    assert worth_writing(was, now) is worth


def test_less_cooling_copper_under_one_hot_part_though_another_has_more() -> None:
    assert _missed(replace(_BETTER, cooling={"Q1": 99.995, "Q2": 50.0})) == []
    assert _missed(replace(_BETTER, cooling={"Q1": 200.0, "Q2": 49.0})) == [(Gate.COOLING, "Q2", 1)]
    assert _missed(replace(_BETTER, cooling={"Q1": 100.0})) == [(Gate.COOLING, "Q2", 50)]


def test_every_gate_missed_is_named() -> None:
    worst = replace(_START, alignment=_calm(31), links=300.0, empty=_empty(200), plugs=_plugs(1.0), cooling={})
    found = _missed(worst, SearchEnd(legal=False, broken=1.0, misfits=("R1",), beside_vias=()))
    assert [gate for gate, _, _ in found] == [
        Gate.LEGAL,
        Gate.MISFIT,
        Gate.LINKS,
        Gate.EMPTY,
        Gate.PLUG,
        Gate.CALMER,
        Gate.COOLING,
        Gate.COOLING,
    ]


# --- the rank ------------------------------------------------------------------------------------


def test_the_rank_asks_plug_room_then_names_then_figure_then_empty_area_then_seed() -> None:
    best = replace(_START, plugs=_plugs(), names_left=(), alignment=_calm(20), empty=_empty(50))
    order = [
        rank(best, 3),
        rank(best, 4),
        rank(replace(best, empty=_empty(60)), 0),
        rank(replace(best, alignment=_calm(21), empty=_empty(10)), 0),
        rank(replace(best, names_left=("R1",), alignment=_calm(5)), 0),
        rank(replace(best, plugs=_plugs(0.11), alignment=_calm(5)), 0),
    ]
    assert order == sorted(order)
    assert len(set(order)) == len(order)


def test_less_than_a_tenth_of_plug_room_missing_in_all_counts_as_none() -> None:
    assert rank(replace(_START, plugs=_plugs(0.05, 0.049)), 0).plug_room == 0
    assert rank(replace(_START, plugs=_plugs(0.05, 0.051)), 0).plug_room == 0.1


# --- what a placement measures -------------------------------------------------------------------

_PARTS = (
    ic("U1", 20, 20),
    cap("C1", 14, 20, "100n"),
    cap("C2", 8, 20, "47u"),
    part("R1", 40, 30, pad("1", 0, 0, "SIG")),
)


def _terms(text: str, hot: tuple[str, ...] = ()) -> RowTerms:
    geometry = read_board(text)
    roles = derive_roles(geometry)
    return RowTerms(roles, standing(geometry, roles, hot, fixed=()), hot, plug_room=1.5)


def _figures(text: str, terms: RowTerms, names_left: tuple[str, ...] = ()) -> PlacementFigures:
    geometry = read_board(text)
    return placement_figures(geometry, terms, coolings=cooling_layout(geometry, terms.hot), names_left=names_left)


def test_the_figures_of_a_small_board() -> None:
    text = board(*_PARTS, part("J1", 40, 27.5, pad("1", 0, 0, "X"), fp_id=_HEADER))
    figures = _figures(text, _terms(text), names_left=("R1",))
    # C1's supply pad ends at 13.5, C2's at 7.5; U1's supply pin begins at 18.
    assert [(gap.capacitor, gap.pin, gap.bulk, round(gap.gap, 6)) for gap in figures.gaps] == [
        ("C1", "U1.8", False, 4.5),
        ("C2", "U1.8", True, 10.5),
    ]
    assert figures.alignment.rows == (("C2", "C1", "U1"), ("J1", "R1"))
    assert [(pair.first, pair.second, pair.missing) for pair in figures.plugs.movable] == [("J1", "R1", 1.0)]
    assert (figures.names_left, figures.crossings, dict(figures.cooling), dict(figures.stands)) == (("R1",), 0, {}, {})
    assert figures.links == pytest.approx(6 + 5.5 + (20**2 + 9.5**2) ** 0.5)
    assert figures.empty.area > 0


def test_a_capacitor_is_held_to_the_pin_it_served_at_the_start() -> None:
    start = board(*_PARTS, ic("U2", 40, 10))
    moved = start.replace("(at 14 20)", "(at 34 10)")
    terms = _terms(start)
    before, after = _figures(start, terms), _figures(moved, terms)
    assert [gap.pin for gap in after.gaps] == ["U1.8", "U1.8"]
    assert Gate.CAPACITOR in [miss.gate for miss in missed(before, after, _FINE)]


def test_the_growth_of_a_bulk_capacitors_gap() -> None:
    start = board(*_PARTS)
    terms = _terms(start)
    after = _figures(start.replace("(at 8 20)", "(at 6 20)").replace("(at 14 20)", "(at 13 20)"), terms)
    assert bulk_growth(_figures(start, terms), after) == {"C2": pytest.approx(2.0)}


def test_a_part_put_on_cooling_copper_takes_area_from_it() -> None:
    # At the left edge of U1's tab the box can only give up its strip there: it holds no more on any other side.
    start = tht_board()
    geometry = read_board(start)
    roles = derive_roles(geometry)
    terms = RowTerms(roles, standing(geometry, roles, ("U1",), fixed=()), ("U1",), plug_room=1.5)
    before = _figures(start, terms)
    after = _figures(move_footprint(start, "C4", to=(28, 20)).text, terms)
    assert before.cooling["U1"] > after.cooling["U1"] + 20
    found = {miss.gate: miss for miss in missed(before, after, _FINE)}
    assert found[Gate.COOLING].what == "U1"
    assert "courtyard-overlap" in found[Gate.REFUSED].what


def test_label_findings_are_left_out() -> None:
    text = board(*_PARTS).replace('(at 0 -2.5) (layer "F.Fab")', '(at 0 0) (layer "F.SilkS")')
    figures = _figures(text, _terms(text))
    assert figures.findings
    assert not [finding for finding in figures.findings if finding.rule.startswith("reference-")]


@pytest.mark.parametrize("parts", [(), (_PARTS[3],)], ids=["no part", "one part"])
def test_a_board_with_little_on_it_has_figures(parts: tuple[str, ...]) -> None:
    text = board(*parts)
    figures = _figures(text, _terms(text))
    assert (figures.alignment.total, figures.links, figures.gaps, figures.plugs.missing) == (len(parts), 0.0, (), 0.0)
    assert [miss.gate for miss in missed(figures, figures, _FINE)] == [Gate.CALMER]


def test_where_no_part_can_move_the_start_has_figures_and_is_no_candidate() -> None:
    text = board(*(item.replace("(attr smd)", "(locked yes) (attr smd)") for item in _PARTS))
    terms = _terms(text)
    figures = _figures(text, terms)
    assert set(figures.stands) == {"U1", "C1", "C2", "R1"} == set(terms.standing)
    assert figures.alignment.total > 0
    assert [miss.gate for miss in missed(figures, figures, _FINE)] == [Gate.CALMER]


def test_a_part_on_the_back_stands_and_fills_the_board() -> None:
    back = _PARTS[3].replace('(layer "F.Cu") (at', '(layer "B.Cu") (at').replace("F.CrtYd", "B.CrtYd")
    front, behind = board(*_PARTS), board(*_PARTS[:3], back)
    before, after = _figures(front, _terms(front)), _figures(behind, _terms(behind))
    assert after.stands["R1"][0].side is Side.BACK
    assert "R1" not in before.stands
    assert after.empty == before.empty


def test_a_button_loses_its_room_though_the_board_lacks_less_in_all() -> None:
    """A capacitor gives a ribbon header 5 mm at its end, another part takes 2.5 mm from a button."""

    def sized(ref: str, at: tuple[float, float], size: tuple[float, float], fp_id: str) -> str:
        w, h = size
        square = f"(start {-w / 2} {-h / 2}) (end {w / 2} {h / 2})"
        return part(ref, *at, pad("1", 0, 0, ref), fp_id=fp_id).replace("(start -2 -1) (end 2 1)", square)

    def placed(capacitor: float, transistor: float) -> str:
        return board(
            sized("J1", (20, 20), (20, 9), "Own:IDC-Header_2x05_P2.54mm_Latch_Vertical"),
            sized("SW1", (20, 60), (6, 6), "Button_Switch_THT:SW_PUSH_6mm"),
            sized("C1", (capacitor, 20), (5, 5), "Lib:CP"),
            sized("Q1", (transistor, 60), (4, 4), "Lib:TO"),
        )

    before, after = (
        replace(figures, plugs=plug_shortfalls(read_board(text), (), None))
        for figures, text in ((_START, placed(33.5, 31)), (_BETTER, placed(38.5, 25.5)))
    )
    assert after.plugs.missing < before.plugs.missing - 1
    assert [(miss.gate, miss.what) for miss in missed(before, after, _FINE)] == [(Gate.PLUG, "SW1")]


def test_twins_that_stand_are_watched_each() -> None:
    twins = [part("J1", x, 10, pad("1", 0, 0, "A"), fp_id="Connector:Conn_01x02") for x in (10, 20)]
    locked = [twin.replace("(attr smd)", "(locked yes) (attr smd)") for twin in twins]
    text = board(*locked, _PARTS[3])
    terms = _terms(text)
    before, after = _figures(text, terms), _figures(text.replace("(at 10 10)", "(at 12 10)"), terms)
    assert [(miss.what, miss.by) for miss in missed(before, after, _FINE) if miss.gate is Gate.STANDING] == [("J1", 2)]
