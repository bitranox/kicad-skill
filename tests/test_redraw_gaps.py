"""Which clearance counts where a board's net classes ask for different ones: each net's own, never the largest.

``S`` is a net of the class Supply, which asks for 0.6 mm; every other net has the 0.2 mm of Default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from test_pcb_redraw_problem import (
    FRONT,
    A,
    board,
    drawn,
    pour,
    project,
    screw,
    smd,
    tht,
    track,
    track_room,
    via,
    via_room,
)

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.net_gaps import NetGaps, net_gaps
from kicad_skill.domain.pcb.net_islands import BoardPad
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.redraw_asks import pour_room
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.redraw_necks import widen_copper
from kicad_skill.domain.pcb.redraw_problem import (
    RedrawProblem,
    RedrawRequest,
    RedrawRules,
    drawn_copper,
    redraw_problem,
    with_ways,
)
from kicad_skill.domain.pcb.redraw_refusal import barred_pads, unfinished
from kicad_skill.domain.pcb.round_bends import round_bends

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from kicad_skill.domain.pcb.keep_clear import CopperGaps
    from kicad_skill.domain.pcb.redraw_problem import Way

NARROW, WIDE = 0.2, 0.6
DEFAULT: dict[str, object] = {"name": "Default", "clearance": NARROW, "priority": 2147483647}
SUPPLY: dict[str, object] = {"name": "Supply", "clearance": WIDE, "priority": 1}
PRO = project(DEFAULT, SUPPLY, patterns={"S": "Supply"})
#: Two pads of S far from everything.
S = (smd("S", 2, 9), smd("S", 18, 9))
#: Another one in a corner: every board that asks how near two narrow nets may come has a net of the wide class too.
FAR = smd("S", 18, 1)


def problem(*items: str, pro: str = PRO, nets: Sequence[str] | None = None) -> RedrawProblem:
    request = RedrawRequest() if nets is None else RedrawRequest(nets=tuple(nets))
    return redraw_problem(board(*items), pro, RedrawRules(), request)


def gaps(pro: str | None, *nets: str) -> NetGaps:
    return net_gaps(pro, {net.replace("{slash}", "/"): net for net in nets})


# --- which clearance a net has


def test_a_class_nobody_is_in_changes_no_gap() -> None:
    nobody = project(DEFAULT, SUPPLY)
    assert gaps(nobody, "A", "S").between("A", "S") == NARROW
    assert track_room(problem(*A, smd("S", 10, 5), pro=nobody).engine_input, (10, 6.5), FRONT) == pytest.approx(0.8)


@pytest.mark.parametrize(("first", "second", "clearance"), [(1, 2, 0.6), (2, 1, 0.4)])
def test_a_net_in_two_classes_has_the_clearance_of_the_one_with_the_smaller_priority_number(
    first: int, second: int, clearance: float
) -> None:
    other: dict[str, object] = {"name": "Other", "clearance": 0.4, "priority": second}
    pro = project(DEFAULT, SUPPLY | {"priority": first}, other, patterns={"S": "Supply", "S*": "Other"})
    assert gaps(pro, "S").of("S").clearance == clearance


def test_a_net_s_class_is_found_by_the_name_the_file_has() -> None:
    pro = project(DEFAULT, SUPPLY, patterns={"V{slash}IN": "Supply"})
    assert gaps(pro, "V{slash}IN", "A").of("V/IN").clearance == WIDE
    standing = problem(*A, smd("V{slash}IN", 10, 5), pro=pro)
    assert track_room(standing.engine_input, (10, 6.5), FRONT) == pytest.approx(1 - WIDE)


def test_a_class_that_sets_no_clearance_leaves_that_of_default() -> None:
    pro = project(DEFAULT | {"clearance": 0.3}, {"name": "Supply", "track_width": 1.0}, patterns={"S": "Supply"})
    assert gaps(pro, "S").of("S") == (0.3, "the net class Default")


def test_copper_of_no_net_has_the_clearance_of_default_whatever_a_pattern_says() -> None:
    pro = project(DEFAULT, SUPPLY, patterns={"*": "Supply"})
    asked = gaps(pro, "A")
    assert (asked.of("").clearance, asked.of("A").clearance) == (NARROW, WIDE)
    narrow = project(DEFAULT, SUPPLY, patterns={"S": "Supply"})
    assert track_room(problem(*A, smd("", 10, 5), pro=narrow).engine_input, (10, 6.5), FRONT) == pytest.approx(0.8)


def test_the_board_s_least_clearance_counts_where_a_class_asks_for_less() -> None:
    pro = project(DEFAULT, SUPPLY, rules={"min_clearance": 0.35}, patterns={"S": "Supply"})
    asked = gaps(pro, "A", "S")
    assert asked.of("A") == (0.35, "the board's least clearance")
    assert asked.of("S") == (WIDE, "the net class Supply")
    assert asked.least == 0.35


def test_a_clearance_of_nothing_is_read_as_not_set() -> None:
    """KiCad would let the nets touch then."""
    pro = project(DEFAULT | {"clearance": 0.0}, SUPPLY, patterns={"S": "Supply"})
    assert [gaps(pro, "A", "S").of(net).clearance for net in ("A", "S", "")] == [0.2, WIDE, 0.2]
    assert gaps(None, "A").of("A").clearance == 0.2


# --- what the engine is asked


@pytest.mark.parametrize("at", [(10, 6.5), (6.5, 5)], ids=["beside a pad", "beside the other pad"])
def test_a_narrow_net_keeps_the_wide_clearance_to_standing_copper_of_the_wide_net_alone(
    at: tuple[float, float],
) -> None:
    given = problem(*A, smd("S", 10, 5), smd("B", 5, 5)).engine_input
    assert track_room(given, at, FRONT) == pytest.approx(1 - (WIDE if at[0] == 10 else NARROW))


def test_a_wide_net_keeps_its_clearance_to_standing_copper_of_every_other_net() -> None:
    given = problem(*S, smd("B", 10, 5), smd("", 5, 5), track("C", (13, 5), (15, 5)), via("C", 18, 5)).engine_input
    for at, edge_at in (((10, 6.5), 0.5), ((5, 6.5), 0.5), ((14, 6.5), 0.125), ((18, 6.5), 0.3)):
        assert track_room(given, at, FRONT) == pytest.approx(1.5 - edge_at - WIDE)
        assert via_room(given, at) == pytest.approx(1.5 - edge_at - WIDE)


def test_the_edge_and_a_hole_ask_the_same_of_every_net() -> None:
    given = problem(*A, *S, tht("B", 10, 5, drill="1.5", size=(1.5, 1.5)), screw(14, 2)).engine_input
    assert [track_room(given, (5, 0.8), FRONT, net) for net in (0, 1)] == pytest.approx([0.25, 0.25])
    holes = [row for row in given.shapes if row[5] is None]
    assert {row[2] for row in holes} == {"both", "tracks", "holes"}


def test_the_bare_copper_round_a_screw_hole_is_of_no_net() -> None:
    given = problem(*A, *S, screw(10, 5)).engine_input
    rooms = [track_room(given, (14, 5), FRONT, net) for net in (0, 1)]
    assert rooms == pytest.approx([4 - 3.2 - NARROW, 4 - 3.2 - WIDE])


# --- what the answer is held against

HIGH = 3.0
#: A pad, a track and a via of a net that stands, each with its upper side at y = 3.
STANDS: dict[str, Callable[[str], str]] = {
    "pad": lambda net: smd(net, 10, 2.5),
    "track": lambda net: track(net, (8, 2.75), (12, 2.75), width=0.5),
    "via": lambda net: via(net, 10, 2.7),
}


def level(y: float) -> Way:
    return drawn([(6, y), (14, y)])


def one_via(y: float) -> Way:
    return drawn([(10, y)], vias=((10, y),))


@pytest.mark.parametrize("kind", STANDS)
@pytest.mark.parametrize(
    ("net", "stands", "gap"),
    [("A", "S", WIDE), ("S", "B", WIDE), ("S", "", WIDE), ("A", "B", NARROW), ("A", "", NARROW)],
    ids=["narrow at wide", "wide at narrow", "wide at no net", "narrow at narrow", "narrow at no net"],
)
def test_an_answer_is_written_down_to_the_larger_clearance_of_the_two_nets(
    kind: str, net: str, stands: str, gap: float
) -> None:
    text = board(FAR, smd(net, 2, 8), smd(net, 18, 8), STANDS[kind](stands))
    before = redraw_problem(text, PRO, RedrawRules(), RedrawRequest(widths={net: 0.4}, nets=(net,)))
    for half, way in ((0.2, level), (0.3, one_via)):
        assert with_ways(text, before, [way(HIGH + gap + half)])
        with pytest.raises(RedrawError) as error:
            with_ways(text, before, [way(HIGH + gap + half - 0.01)])
        assert error.value.reason is RedrawReason.TOO_NEAR


@pytest.mark.parametrize(("other", "gap"), [("S", WIDE), ("B", NARROW)])
@pytest.mark.parametrize("turned", [False, True], ids=["narrow first", "narrow last"])
def test_two_new_nets_keep_the_larger_clearance_of_the_two(other: str, gap: float, turned: bool) -> None:
    text = board(FAR, *A, smd(other, 2, 9), smd(other, 18, 9))
    before = redraw_problem(text, PRO, RedrawRules(), RedrawRequest(widths={"A": 0.4, other: 0.4}))
    lines = (level, one_via)
    for a, b, halves in ((0, 0, 0.4), (0, 1, 0.5), (1, 0, 0.5), (1, 1, 0.6)):
        for more, fits in ((0.0, True), (-0.01, False)):
            ys = (5.0, 5.0 + halves + gap + more)
            ways = [lines[a](ys[turned]), lines[b](ys[not turned])]
            if fits:
                assert with_ways(text, before, ways)
            else:
                with pytest.raises(RedrawError, match=f"net {other}"):
                    with_ways(text, before, ways)


@pytest.mark.parametrize(("net", "stands", "room"), [("A", "B", 0.65), ("A", "S", 0.9), ("S", "B", 0.9)])
def test_the_hole_of_a_via_asks_for_its_own_where_that_is_more_than_the_copper_s(
    net: str, stands: str, room: float
) -> None:
    """A via of 0.6 / 0.3 with 0.5 mm asked of its hole: 0.65 from its middle, unless its copper keeps 0.6."""
    pro = project(DEFAULT, SUPPLY, rules={"min_hole_clearance": 0.5}, patterns={"S": "Supply"})
    text = board(FAR, smd(net, 2, 8), smd(net, 18, 8), smd(stands, 10, 2.5))
    before = redraw_problem(text, pro, RedrawRules(), RedrawRequest(nets=(net,)))
    assert with_ways(text, before, [drawn([(2, 8)], vias=((10, HIGH + room),))])
    with pytest.raises(RedrawError):
        with_ways(text, before, [drawn([(2, 8)], vias=((10, HIGH + room - 0.01),))])


# --- widths, rooms and bends


@pytest.mark.parametrize(("stands", "width"), [("B", 1.6), ("S", 0.8)])
def test_a_new_track_is_widened_up_to_the_clearance_of_what_it_passes(stands: str, width: float) -> None:
    beside = track(stands, (8, 3.86), (12, 3.86), width=0.25)
    pads = [smd(stands, x, 3.86, size=(0.25, 0.25)) for x in (8, 12)]
    for standing in (True, False):
        nets = ("A",) if standing else ("A", stands)
        text = board(FAR, *A, *pads, *([beside] if standing else []))
        at = redraw_problem(text, PRO, RedrawRules(), RedrawRequest(widths={"A": 0.3}, nets=nets))
        straight = {"A": drawn([(2, 5), (18, 5)]), stands: drawn([(8, 3.86), (12, 3.86)])}
        copper = {one.net.name: one for one in drawn_copper(at, [straight[net.name] for net in at.nets])}
        others = [one for name, one in copper.items() if name != "A"]
        assert len(others) == (0 if standing else 1)
        done = widen_copper(at, copper["A"], others, wanted=3.0)
        assert min(neck.width for neck in done.necks) == pytest.approx(width, abs=0.06)  # the grid of widths is 0.05


def test_the_room_a_pour_needs_beside_a_pad_is_counted_from_its_own_net_s_clearance() -> None:
    fill = " (connect_pads (clearance 0.3)) (min_thickness 0.2) (fill yes (thermal_gap 0.4) (thermal_bridge_width 0.3))"
    text = board(smd("GND", 5, 5), smd("S", 9, 5), pour("GND", extra=fill), pour("S", extra=fill))
    ground, supply = (BoardPad(f"R{x}_5", "1", Point(float(x), 5.0)) for x in (5, 9))
    asked = gaps(PRO, "GND", "S")
    room = pour_room(text, read_board(text), [ground, supply], clearance=lambda net: asked.of(net).clearance)
    # 0.4 and 0.2 of the pour, and what its clearance of 0.3 is more than the one kept already
    assert room == {ground: pytest.approx(0.7), supply: pytest.approx(0.6)}


def test_a_bend_is_rounded_as_far_as_the_clearance_of_what_stands_in_its_corner_allows() -> None:
    corner = (track("A", (5, 3), (10, 3), width=0.4), track("A", (10, 3), (10, 8), width=0.4))

    def arc_start(stands: str, gaps: CopperGaps) -> float:
        done = round_bends(board(FAR, *corner, smd(stands, 8.92, 4.08, size=(0.5, 0.5))), gaps=gaps)
        (arc,) = [one for one in read_board(done.text).tracks if one.is_arc]
        return round(min(arc.start.x, arc.end.x), 3)

    asked = gaps(PRO, "A", "B", "S")
    # three widths of radius beside a narrow net, and less where the arc would come nearer than 0.6 mm
    assert arc_start("B", asked) == 10 - 1.2
    assert arc_start("S", asked) == arc_start("B", TrackGaps(copper=WIDE)) > 10 - 0.8


# --- what a refusal says


def test_a_net_without_a_way_is_told_with_its_own_wide_clearance_and_the_class() -> None:
    told = unfinished(problem(*A, *S), ["A", "S"], [])
    assert told == (
        "no way was found for A (other copper keeps 0.6 mm (the net class Supply)), "
        "S (it keeps 0.6 mm (the net class Supply))"
    )


def test_a_pad_in_the_wide_clearance_of_another_net_is_told_with_that_and_the_class() -> None:
    near = problem(*A, smd("S", 3.2, 5))
    said = "pad R2_5.1 lies in pad R3.2_5.1 (S), which keeps 0.6 mm (the net class Supply)"
    assert barred_pads(near, "A") == (said,)
    assert unfinished(near, ["A"], []) == f"no way was found for A ({said})"
    assert barred_pads(problem(*A, smd("B", 3.2, 5)), "A") == ()


def test_a_wide_net_s_pad_is_barred_by_its_own_clearance() -> None:
    near = problem(*S, smd("B", 3.2, 9))
    assert unfinished(near, ["S"], []) == (
        "no way was found for S (it keeps 0.6 mm (the net class Supply); pad R2_9.1 lies in pad R3.2_9.1 (B))"
    )


def test_two_nets_that_still_touch_are_told_with_the_clearance_between_them() -> None:
    asked = problem(*A, *S, smd("B", 2, 2), smd("B", 18, 2))
    assert unfinished(asked, [], [("A", "B"), ("A", "S")]) == (
        "the tracks of A and B still touch; "
        "the tracks of A and S still touch (0.6 mm (the net class Supply) between them)"
    )


def test_a_board_of_one_clearance_is_told_as_before() -> None:
    same = project(DEFAULT, SUPPLY | {"clearance": NARROW}, patterns={"S": "Supply"})
    asked = problem(*A, *S, pro=same)
    assert unfinished(asked, ["A"], [("A", "S")]) == "no way was found for A; the tracks of A and S still touch"
