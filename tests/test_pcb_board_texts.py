"""Where pin names, part texts and the table go: read from hand-written boards of 50 x 40 mm."""

from __future__ import annotations

import math
import sys
from itertools import combinations
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, part, via
from text_fixtures import header, pin, row, silk_block, silk_line, tht

from kicad_skill.domain.pcb.board_texts import REACH, PlacedText, TextPlan, place_texts
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.silk import SilkLimits
from kicad_skill.domain.pcb.silk_label import SilkLabel, crowded
from kicad_skill.domain.pcb.text_request import (
    PartText,
    PinText,
    TableGroup,
    TextsError,
    TextSide,
    TextsRequest,
    TextTable,
)
from kicad_skill.domain.pcb.text_table import drawn_table
from kicad_skill.domain.pcb.texts import ink_box
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from types import FrameType

    from kicad_skill.domain.pcb.pads import PadView

LIMITS = SilkLimits()
FRONT, BACK, BOTH, ANY = TextSide.FRONT, TextSide.BACK, TextSide.BOTH, TextSide.ANY
GROUPS = (
    TableGroup("JP1", (("1-2", "POT"), ("3-4", "0-10V"))),
    TableGroup("JP2", (("ON", "4-20mA"), ("OFF", "0-10V"))),
)


def _plan(text: str, request: TextsRequest, limits: SilkLimits = LIMITS) -> TextPlan:
    return place_texts(read_board(text), spans(text), request, limits)


def _named(ref: str, texts: Iterable[str], side: TextSide = FRONT) -> tuple[PinText, ...]:
    return tuple(PinText(f"{ref}.{n}", text, side) for n, text in enumerate(texts, 1))


def _pad(text: str, address: str) -> Point:
    ref, _, number = address.partition(".")
    return next(p.centre for p in read_board(text).footprint(ref).pads if p.number == number)


def _gap(point: Point, box: Box) -> float:
    dx = max(box.x0 - point.x, 0.0, point.x - box.x1)
    dy = max(box.y0 - point.y, 0.0, point.y - box.y1)
    return math.hypot(dx, dy)


def _assert_own_pad_is_nearest(text: str, placed: PlacedText) -> None:
    ref, _, number = placed.of.partition(".")
    middle = placed.ink.centre
    off = {p.number: math.dist((p.centre.x, p.centre.y), (middle.x, middle.y)) for p in _pads(text, ref)}
    assert min(off, key=lambda n: off[n]) == number, (placed.of, off)
    assert _gap(_pad(text, placed.of), placed.ink) <= REACH


def _pads(text: str, ref: str) -> Sequence[PadView]:
    return read_board(text).footprint(ref).pads


def _assert_told_apart(texts: Iterable[PlacedText]) -> None:
    labels = [SilkLabel(t.ink, LIMITS.min_height, t.angle == 0, t.side) for t in texts]
    assert not [pair for pair in combinations(labels, 2) if crowded(*pair, clearance=LIMITS.clearance)]


def _problems(text: str, request: TextsRequest) -> tuple[str, ...]:
    with pytest.raises(TextsError) as refused:
        _plan(text, request)
    return refused.value.problems


# --- pins ---


def test_the_names_of_a_connector_stand_in_one_line_each_beside_its_own_pad() -> None:
    text = board(tht("J1", 25, 20, row(3, 5), (16, 8)))
    plan = _plan(text, TextsRequest(pins=_named("J1", ["+5V", "POT", "GND"])))
    assert [(t.of, t.text, t.side) for t in plan.texts] == [
        ("J1.1", "+5V", Side.FRONT),
        ("J1.2", "POT", Side.FRONT),
        ("J1.3", "GND", Side.FRONT),
    ]
    assert plan.not_placed == ()
    assert len({t.angle for t in plan.texts}) == 1
    # above the part its courtyard is nearest: one line, 0.25 mm off it
    assert {round(t.ink.y1, 3) for t in plan.texts} == {15.75}
    for placed in plan.texts:
        _assert_own_pad_is_nearest(text, placed)
    _assert_told_apart(plan.texts)


def test_every_text_has_the_smallest_size_the_rules_allow() -> None:
    text = board(tht("J1", 25, 20, row(2, 5), (12, 8)))
    small, large = (
        _plan(text, TextsRequest(pins=_named("J1", ["IN"])), limits).texts[0].ink
        for limits in (LIMITS, SilkLimits(min_height=2.0, min_pen=0.3))
    )
    assert (small.height, large.height) == pytest.approx((1.15, 2.3))


@pytest.mark.parametrize("angle", [90, 180, -90])
def test_a_turned_connector_carries_its_names_along(angle: float) -> None:
    text = board(tht("J1", 25, 20, row(3, 5), (16, 8), angle=angle))
    plan = _plan(text, TextsRequest(pins=_named("J1", ["+5V", "POT", "GND"])))
    assert len(plan.texts) == 3
    for placed in plan.texts:
        _assert_own_pad_is_nearest(text, placed)
    across = {round(t.ink.x1, 3) for t in plan.texts}, {round(t.ink.x0, 3) for t in plan.texts}
    level = {round(t.ink.y1, 3) for t in plan.texts}, {round(t.ink.y0, 3) for t in plan.texts}
    assert 1 in {len(edges) for edges in (across if angle % 180 else level)}, "one line"


def test_long_names_on_a_narrow_pitch_are_turned_together() -> None:
    names = ["SENSOR A", "SENSOR B", "SUPPLY 5V", "GROUND", "ENABLE", "RESET"]
    text = board(tht("J1", 25, 20, row(6, 2.0), (14, 4)))
    plan = _plan(text, TextsRequest(pins=_named("J1", names)))
    assert plan.not_placed == ()
    assert {t.angle for t in plan.texts} == {90.0}
    assert {round(t.ink.y1, 3) for t in plan.texts} == {17.75}
    _assert_told_apart(plan.texts)
    for placed in plan.texts:
        _assert_own_pad_is_nearest(text, placed)


def test_names_too_wide_for_the_pitch_slide_along_their_line_and_still_reach_their_pads() -> None:
    # 5 mm apart, 5.95 mm needed: upright they fit once the two move half a millimetre apart
    text = board(tht("J1", 25, 20, row(2, 5), (12, 8)))
    plan = _plan(text, TextsRequest(pins=_named("J1", ["+12-24V", "GND"])))
    left, right = plan.texts
    assert (left.angle, right.angle) == (0, 0)
    assert left.ink.y1 == right.ink.y1
    assert left.ink.centre.x < 22.5 and right.ink.centre.x > 27.5
    for placed in plan.texts:
        assert placed.ink.x0 <= _pad(text, placed.of).x <= placed.ink.x1
    _assert_told_apart(plan.texts)


@pytest.mark.parametrize("angle", [0, 90, 180, -90])
def test_names_in_a_line_stand_on_one_baseline(angle: float) -> None:
    # a slash and a bracket reach further down than a capital
    text = board(tht("J1", 25, 20, row(3, 7.5), (21, 6), angle=angle))
    plan = _plan(text, TextsRequest(pins=_named("J1", ["+5V", "0/4", "(NC)"])))
    along = [t for t in plan.texts if t.angle == (90 if angle % 180 else 0)]
    if along:
        assert len({t.anchor.x if angle % 180 else t.anchor.y for t in along}) == 1
    assert len(along) in {0, 3}


def test_a_name_slides_no_further_than_half_a_millimetre_off_a_covered_via() -> None:
    # Only the ground above the pad is free, and clear of the via the name would stand 0.75 mm beside its pad. The via's
    # copper reaches under the name, its hole does not: a hole under a letter is worth a longer way.
    walls = [silk_block(*b) for b in ((0, 18, 22.9, 40), (27.1, 18, 50, 40), (0, 22.1, 50, 40), (0, 0, 50, 15.5))]
    text = board(tht("J1", 25, 20, row(1, 5), (4, 4)), via(24.75, 16.35, "A"), *walls)
    (name,) = _plan(text, TextsRequest(pins=_named("J1", ["IN"]))).texts
    assert (name.over_via, name.ink.y1 < 18) == (True, True)
    assert abs(name.ink.centre.x - 25) <= 0.5


def test_a_name_stands_nearer_its_own_part_than_any_other_with_or_without_names() -> None:
    # Only the ground right above J2 is free: J1.1's name would read as J2's there.
    walls = [silk_block(*b) for b in ((0, 0, 50, 13.5), (0, 16.5, 50, 40), (0, 13, 21, 17), (28, 13, 50, 17))]
    parts = (tht("J1", 17, 20, row(1, 5), (4, 4)), tht("J2", 24.5, 20, row(1, 5), (4, 4)))
    by_itself = _plan(board(parts[0], *walls), TextsRequest(pins=_named("J1", ["IN"])))
    beside = _plan(board(*parts, *walls), TextsRequest(pins=_named("J1", ["IN"])))
    both = _plan(board(*parts, *walls), TextsRequest(pins=(*_named("J1", ["IN"]), *_named("J2", ["OUT"]))))
    assert [t.of for t in by_itself.texts] == ["J1.1"]
    assert beside.texts == ()
    assert [t.of for t in both.texts] == ["J2.1"]


@pytest.mark.parametrize("side", [FRONT, BACK])
def test_every_pad_of_a_two_by_three_header_gets_its_name_the_middle_ones_too(side: TextSide) -> None:
    names = ["MISO", "+5V", "SCK", "MOSI", "RST", "GND"]
    text = board(tht("J5", 25, 20, header(), (6, 8.6)))
    plan = _plan(text, TextsRequest(pins=_named("J5", names, side)))
    assert (len(plan.texts), plan.not_placed) == (6, ())
    assert len({t.angle for t in plan.texts}) == 1, "one angle for the names of one part"
    for placed in plan.texts:
        _assert_own_pad_is_nearest(text, placed)
    _assert_told_apart(plan.texts)


def test_a_name_goes_off_the_courtyards_of_other_parts() -> None:
    near = tht("J1", 25, 20, row(2, 5), (12, 8))
    other = part("R1", 25, 14.5)  # its courtyard reaches from y 13.5 to 15.5 above J1's, which ends at y 16
    alone, both = (
        _plan(text, TextsRequest(pins=_named("J1", ["INPUT", "GND"]))) for text in (board(near), board(near, other))
    )
    assert alone.texts[0].ink.overlaps(Box(23, 13.5, 27, 15.5))
    assert len(both.texts) == 2
    assert not any(t.ink.overlaps(Box(23, 13.5, 27, 15.5)) for t in both.texts)


def test_a_name_that_finds_no_place_within_reach_is_named_and_the_others_are_placed() -> None:
    blocked = silk_block(0, 0, 25.5, 40)
    text = board(tht("J1", 25, 20, row(2, 10), (14, 6)), blocked)
    plan = _plan(text, TextsRequest(pins=_named("J1", ["LEFT", "RIGHT"])))
    assert [t.of for t in plan.texts] == ["J1.2"]
    (missing,) = plan.not_placed
    assert (missing.of, missing.text, missing.side, missing.other_side_has_room) == ("J1.1", "LEFT", FRONT, True)
    assert "J1.1" in missing.reason and "front" in missing.reason


def test_whether_the_other_side_has_room_is_told_after_everything_else_is_placed() -> None:
    walls = (silk_block(0, 0, 50, 40), silk_block(0, 0, 50, 40, "B"))
    text = board(tht("J1", 25, 20, row(1, 5), (4, 4)), *walls)
    (missing,) = _plan(text, TextsRequest(pins=_named("J1", ["IN"]))).not_placed
    assert not missing.other_side_has_room


def test_any_takes_the_front_and_the_back_only_when_the_front_is_full() -> None:
    connector = tht("J1", 25, 20, row(2, 5), (12, 8))
    request = TextsRequest(pins=_named("J1", ["IN", "GND"], ANY), parts=(PartText("J1", "SUPPLY", ANY),))
    free = _plan(board(connector), request)
    full = _plan(board(connector, silk_block(0, 0, 50, 40)), request)
    assert [t.side for t in free.texts] == [Side.FRONT] * 3
    assert [t.side for t in full.texts] == [Side.BACK] * 3
    assert free.not_placed == full.not_placed == ()


def test_both_puts_the_name_on_each_side() -> None:
    text = board(tht("J1", 25, 20, row(2, 5), (12, 8)))
    plan = _plan(text, TextsRequest(pins=_named("J1", ["IN", "GND"], BOTH)))
    assert sorted((t.of, t.side.value) for t in plan.texts) == [
        ("J1.1", "B"),
        ("J1.1", "F"),
        ("J1.2", "B"),
        ("J1.2", "F"),
    ]
    back = [t for t in plan.texts if t.side is Side.BACK]
    assert max(_gap(_pad(text, t.of), t.ink) for t in back) < 2, "no courtyard on the back keeps them off"


def test_a_position_tells_two_pads_of_one_number_apart() -> None:
    pads = [pin("1", -6, 0, "A"), pin("2", 0, 0, "B"), pin("1", 6, 0, "A")]
    text = board(tht("RV1", 25, 20, pads, (16, 6)))
    asked = PinText("RV1.1", "CCW", FRONT, at=Point(30, 21))
    (name,) = _plan(text, TextsRequest(pins=(asked,))).texts
    assert name.ink.centre.x == pytest.approx(31, abs=0.1)


@pytest.mark.parametrize("copper", ["open", "covered"])
def test_a_name_goes_over_a_covered_via_only_when_no_place_is_as_near(copper: str) -> None:
    # A via at the middle of the nearest place, straight above the pad; the line of one name can go left or right.
    text = board(tht("J1", 25, 20, row(1, 5), (4, 4)), via(25, 17.2, "A"))
    if copper == "open":
        text = text.replace("(version 20260206)", "(version 20260206) (setup (tenting (front no) (back no)))")
    (name,) = _plan(text, TextsRequest(pins=_named("J1", ["IN"]))).texts
    assert not name.over_via
    assert not name.ink.overlaps(Box(24.7, 16.9, 25.3, 17.5))


def test_with_a_covered_via_everywhere_a_name_still_goes_over_one() -> None:
    vias = [via(x, y, "A") for x in range(10, 41) for y in range(5, 36) if abs(x - 25) > 2 or abs(y - 20) > 2]
    text = board(tht("J1", 25, 20, row(1, 5), (4, 4)), *vias)
    (name,) = _plan(text, TextsRequest(pins=_named("J1", ["IN"]))).texts
    assert name.over_via


# --- parts ---


def test_a_part_s_text_stands_beside_it_outside_its_pin_names() -> None:
    text = board(tht("J1", 25, 20, row(3, 5), (16, 8)))
    request = TextsRequest(pins=_named("J1", ["+5V", "POT", "GND"]), parts=(PartText("J1", "PANEL", FRONT),))
    *names, own = _plan(text, request).texts
    ring = Box(17, min(n.ink.y0 for n in names), 33, 24)
    assert own.text == "PANEL"
    assert not own.ink.overlaps(ring), "outside the box round the part and its names"
    assert _gap(own.ink.centre, Box(17, 16, 33, 24)) < 2
    _assert_told_apart((*names, own))


def test_a_part_s_text_is_nearer_its_part_than_any_other() -> None:
    # R2 stands right above R1: the text above R1 would be R2's.
    text = board(part("R1", 25, 20), part("R2", 25, 16))
    (own,) = _plan(text, TextsRequest(parts=(PartText("R1", "GAIN", FRONT),))).texts
    middle = own.ink.centre
    assert _gap(middle, Box(23, 19, 27, 21)) < _gap(middle, Box(23, 15, 27, 17))


def test_on_the_back_a_part_counts_with_its_through_pads_only() -> None:
    # R1 is on the front with pads on the front alone: on the back it is not there, though it stands above J1.
    text = board(tht("J1", 25, 20, row(3, 5), (16, 8)), part("R1", 25, 17))
    (own,) = _plan(text, TextsRequest(parts=(PartText("J1", "SUPPLY", BACK),))).texts
    assert own.side is Side.BACK
    assert _gap(own.ink.centre, Box(19.2, 19.2, 30.8, 20.8)) < 1.5, "beside the pads, not the courtyard"


def test_a_part_s_text_out_of_reach_is_not_placed() -> None:
    text = board(part("R1", 25, 20), silk_block(5, 0, 45, 40))
    plan = _plan(text, TextsRequest(parts=(PartText("R1", "GAIN", FRONT),)))
    assert plan.texts == ()
    assert [(n.of, n.other_side_has_room) for n in plan.not_placed] == [("R1", True)]


# --- the table ---


def _table(side: TextSide = FRONT) -> TextsRequest:
    return TextsRequest(table=TextTable(GROUPS, side))


def test_the_table_stands_in_the_middle_of_an_empty_board() -> None:
    table = _plan(board(), _table()).table
    assert table is not None
    middle = table.box.centre
    assert math.dist((middle.x, middle.y), (25, 20)) < 0.5
    assert [t.text for t in table.texts] == ["JP1", "1-2", "POT", "3-4", "0-10V", "JP2", "ON", "4-20mA", "OFF", "0-10V"]


def test_the_table_takes_the_free_rectangle_nearest_the_middle_that_it_fits() -> None:
    # A gap 3 mm high in the middle is nearer but too low; above it there is room, below it a little further off.
    text = board(silk_block(0, 13, 50, 18.5), silk_block(0, 21.5, 50, 29))
    plan = _plan(text, _table())
    table = plan.table
    assert table is not None
    assert table.box.y0 >= 29 or table.box.y1 <= 13
    above, below = 20 - (13 - table.box.height / 2), 29 + table.box.height / 2 - 20
    assert (table.box.centre.y < 20) is (above < below)
    assert abs(table.box.centre.x - 25) < 0.5


@pytest.mark.parametrize("side", [FRONT, BACK])
def test_the_table_s_ink_keeps_the_clearance_from_ink(side: TextSide) -> None:
    limits = SilkLimits(clearance=0.3)
    table = _plan(board(), _table(side), limits).table
    assert table is not None
    half = limits.min_pen / 2
    lines = [
        Box(min(a.x, b.x) - half, min(a.y, b.y) - half, max(a.x, b.x) + half, max(a.y, b.y) + half)
        for a, b in table.lines
    ]
    inks = [t.ink for t in table.texts]
    grown = [Box(i.x0 - 0.3, i.y0 - 0.3, i.x1 + 0.3, i.y1 + 0.3) for i in inks]
    assert not [(g, line) for g in grown for line in lines if g.overlaps(line)]
    assert not [(i, j) for i, j in combinations(range(len(inks)), 2) if grown[i].overlaps(inks[j])]
    drawn = Box.around(p for box in lines for p in box.polygon().points)
    written, told = ((b.x0, b.y0, b.x1, b.y1) for b in (drawn, table.box))
    assert written == pytest.approx(told, abs=2e-4)


def test_the_table_has_a_line_between_columns_and_between_groups_and_none_between_rows() -> None:
    drawing = drawn_table(GROUPS, LIMITS, Side.FRONT)
    upright = [line for line in drawing.lines if line[0].x == line[1].x]
    level = [line for line in drawing.lines if line[0].y == line[1].y]
    assert (len(upright), len(level)) == (4, 3)


def test_a_row_is_as_high_as_its_own_glyphs() -> None:
    # A bracket reaches further up and down than a capital: it does not spread the rows without one.
    plain = drawn_table((TableGroup("A", (("X",), ("X",), ("X",))),), LIMITS, Side.FRONT)
    one = drawn_table((TableGroup("A", (("X",), ("(X)",), ("X",))),), LIMITS, Side.FRONT)
    more = ink_box("(X)", (1.0, 1.0), 0.15).height - ink_box("X", (1.0, 1.0), 0.15).height
    assert one.height - plain.height == pytest.approx(more)


def test_the_table_on_the_back_reads_from_right_to_left_on_the_board() -> None:
    front, back = (drawn_table(GROUPS, LIMITS, side) for side in Side)
    assert (front.width, front.height) == (back.width, back.height)
    assert [round(front.width - t.anchor.x, 6) for t in front.texts] == [round(t.anchor.x, 6) for t in back.texts]
    assert front.texts[0].anchor.x < front.texts[1].anchor.x
    (group, cell, *_) = _placed_table(BACK)
    assert group.ink.x0 > cell.ink.x1


def _placed_table(side: TextSide) -> tuple[PlacedText, ...]:
    table = _plan(board(), _table(side)).table
    assert table is not None
    return table.texts


def test_a_table_with_no_free_rectangle_is_named_with_its_size() -> None:
    lines = [silk_line(x, 1, x, 39) for x in range(5, 50, 5)]
    plan = _plan(board(*lines), _table())
    assert plan.table is None
    (missing,) = plan.not_placed
    assert (missing.of, missing.other_side_has_room) == ("table", True)
    drawing = drawn_table(GROUPS, LIMITS, Side.FRONT)
    assert f"{drawing.width:.1f} x {drawing.height:.1f} mm" in missing.reason


def test_the_table_goes_to_the_back_when_the_front_is_full_and_it_may() -> None:
    table = _plan(board(silk_block(0, 0, 50, 40)), _table(ANY)).table
    assert table is not None
    assert table.side is Side.BACK


def test_the_table_keeps_off_the_texts_placed_before_it() -> None:
    connector = tht("J1", 25, 20, row(3, 5), (16, 3))
    request = TextsRequest(
        pins=_named("J1", ["+5V", "POT", "GND"], BACK), parts=(PartText("J1", "X", BACK),), table=_table(BACK).table
    )
    plan = _plan(board(connector), request)
    assert plan.table is not None and len(plan.texts) == 4
    assert not [t for t in plan.texts if t.ink.overlaps(plan.table.box)]


def test_a_board_too_large_for_the_table_s_grid_is_refused() -> None:
    text = board().replace("(end 50 40)", "(end 5000 4000)")
    (problem,) = _problems(text, _table())
    assert "5000 x 4000 mm" in problem


def test_a_board_without_an_outline_has_no_middle_for_a_table() -> None:
    plan = _plan("(kicad_pcb (version 20260206))", _table())
    assert plan.table is None
    assert "outline" in plan.not_placed[0].reason


# --- the whole plan ---


def test_the_reference_labels_are_no_obstacle() -> None:
    text = board(tht("J1", 25, 20, row(1, 5), (4, 4)))
    bare = _plan(text, TextsRequest(pins=_named("J1", ["IN"]))).texts[0]
    label = text.replace('"J1" (at 0 0 0)', f'"J1" (at {bare.anchor.x - 25} {bare.anchor.y - 20} 0)')
    assert _plan(label, TextsRequest(pins=_named("J1", ["IN"]))).texts == (bare,)


def test_every_other_silkscreen_is() -> None:
    text = board(tht("J1", 25, 20, row(1, 5), (4, 4)))
    bare = _plan(text, TextsRequest(pins=_named("J1", ["IN"]))).texts[0]
    ink = bare.ink
    user = f'(gr_text "MINE" (at {ink.centre.x} {ink.centre.y} 0) (layer "F.SilkS"))'
    (moved,) = _plan(board(tht("J1", 25, 20, row(1, 5), (4, 4)), user), TextsRequest(pins=_named("J1", ["IN"]))).texts
    assert not moved.ink.overlaps(ink)


def test_two_runs_find_the_same_places() -> None:
    text = board(tht("J1", 15, 20, row(3, 5), (16, 8)), tht("J5", 35, 20, header(), (6, 8.6)))
    request = TextsRequest(
        pins=(*_named("J1", ["+5V", "POT", "GND"], BOTH), *_named("J5", ["A", "B", "C", "D", "E", "F"], ANY)),
        parts=(PartText("J1", "SUPPLY", ANY),),
        table=TextTable(GROUPS, ANY),
    )
    assert _plan(text, request) == _plan(text, request)


def test_no_text_looks_at_every_part_of_the_board() -> None:
    """Twice the far-off parts cost a text no more looks: what is near is found through the grids."""
    asked = TextsRequest(pins=_named("J1", ["IN"]), parts=(PartText("J1", "SUPPLY", FRONT),))
    looks = [_distances_measured(count, asked) for count in (100, 200)]
    assert looks[0] == looks[1] > 0


def _distances_measured(count: int, asked: TextsRequest) -> int:
    """How often two boxes are compared while ``asked`` is placed beside ``count`` far-off parts."""
    far = [part(f"R{n}", 20 + n % 10 * 3, 12 + n // 10) for n in range(count)]
    text = board(tht("J1", 5, 5, row(1, 5), (4, 4)), *far)
    geometry, root, seen = read_board(text), spans(text), 0

    def count_call(frame: FrameType, event: str, _arg: object) -> None:
        nonlocal seen
        seen += event == "call" and frame.f_code.co_name == "box_gap"

    before = sys.getprofile()
    sys.setprofile(count_call)
    try:
        place_texts(geometry, root, asked, LIMITS)
    finally:
        sys.setprofile(before)
    return seen


# --- refusals ---


def test_everything_wrong_with_a_request_is_named_at_once() -> None:
    pads = [pin("1", -6, 0, "A"), pin("2", 0, 0, "B"), pin("1", 6, 0, "A")]
    text = board(tht("RV1", 25, 20, pads, (16, 6)))
    request = TextsRequest(
        pins=(
            PinText("J9.1", "A", FRONT),
            PinText("RV1.7", "B", FRONT),
            PinText("RV1.1", "C", FRONT),
            PinText("RV1.2", "D", BOTH),
            PinText("RV1.2", "E", BACK),
            PinText("RV1.1", " ", FRONT, at=Point(19, 20)),
            PinText("RV1.1", "a\nb", FRONT, at=Point(31, 20)),
        ),
        parts=(PartText("J8", "F", FRONT), PartText("RV1", "${VALUE}", FRONT)),
        table=TextTable((TableGroup("G", (("a", "b"), ("c",))), TableGroup("H", (("", "@{1+1}"),))), FRONT),
        hide=("H7",),
    )
    problems = _problems(text, request)
    for said in (
        "J9.1: no part J9",
        "RV1.7: RV1 has no pad 7",
        "RV1.1: 2 pads have this name, at (19, 20) and (31, 20)",
        "RV1.2: named twice on the back",
        "RV1.1: the text is empty",
        "control character",
        "J8: no part J8",
        "${VALUE}",
        "@{1+1}",
        "table: ",
        "H7: no part H7",
    ):
        assert any(said in problem for problem in problems), (said, problems)
    assert len(problems) == len(set(problems)) == 12


@pytest.mark.parametrize("text", ["A{slash}B", "\u202eABC", "\ud800", "A\u2028B", "\x7f"])
def test_a_text_kicad_prints_differently_is_refused(text: str) -> None:
    request = TextsRequest(parts=(PartText("R1", text, FRONT),))
    assert len(_problems(board(part("R1", 25, 20)), request)) == 1


@pytest.mark.parametrize("text", ["~{RST}", "0/4-20mA", 'a "b" \\ c', "\u00dcber 5\u03a9", "x^{2}", "{x}"])
def test_a_text_kicad_prints_as_it_is_is_taken(text: str) -> None:
    (own,) = _plan(board(part("R1", 25, 20)), TextsRequest(parts=(PartText("R1", text, FRONT),))).texts
    assert own.text == text


def test_the_many_pads_of_a_tab_are_not_all_listed() -> None:
    pads = [pin("2", x, y, "GND") for x in range(-5, 6) for y in range(-5, 6)]
    text = board(tht("U1", 25, 20, pads, (12, 12)))
    (problem,) = _problems(text, TextsRequest(pins=(PinText("U1.2", "GND", FRONT),)))
    assert "121 pads have this name" in problem and "more" in problem
    assert problem.count("(") < 10


def test_any_and_one_of_its_sides_are_one_pad_named_twice() -> None:
    text = board(tht("J1", 25, 20, row(2, 5), (12, 8)))
    twice = TextsRequest(pins=(PinText("J1.1", "A", ANY), PinText("J1.1", "B", BACK)))
    apart = TextsRequest(pins=(PinText("J1.1", "A", FRONT), PinText("J1.1", "B", BACK)))
    assert "J1.1: named twice on the back" in _problems(text, twice)[0]
    assert len(_plan(text, apart).texts) == 2


def test_the_reading_order_of_a_back_text_is_mirrored_in_its_ink() -> None:
    text = board(part("R1", 25, 20))
    (own,) = _plan(text, TextsRequest(parts=(PartText("R1", "J", BACK),))).texts
    ink = ink_box("J", (1.0, 1.0), 0.15, {"mirror"})
    assert own.ink.x0 - own.anchor.x == pytest.approx(ink.x0, abs=1e-6)
