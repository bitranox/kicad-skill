"""``board place-texts`` and ``board place-labels`` on one board: no print on another, whose a text reads as, and holes.

Everything is judged on the written board, from the ink and the strokes of what stands there.
"""

from __future__ import annotations

import json
import math
from itertools import combinations, product
from typing import TYPE_CHECKING, NamedTuple

import pytest
from role_fixtures import board, via
from text_fixtures import pin, row, silk_all_but, tht

from kicad_skill.adapters.operations.board_labels import LabelsData, place_board_labels
from kicad_skill.adapters.operations.board_texts import TextsData, TextsInput, place_board_texts
from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point, point_segment_distance
from kicad_skill.domain.pcb.silk_room import apart
from kicad_skill.domain.pcb.stroke_font import text_strokes
from kicad_skill.domain.pcb.texts import ink_box

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from kicad_skill.adapters.operations.board_texts import PrintedTextData
    from kicad_skill.adapters.operations.results import Outcome

SIZE, PEN = (1.0, 1.0), 0.15
#: What reads as a gap between a label and a text beside it, mm at a height of 1 mm.
GAP = 0.6


class Texts(NamedTuple):
    """What one run of ``board place-texts`` answered."""

    data: TextsData
    outcome: Outcome


def _pcb(folder: Path, *items: str) -> Path:
    pcb = folder / "p.kicad_pcb"
    pcb.write_text(board(*items), encoding="utf-8")
    return pcb


def _texts(pcb: Path, **request: object) -> Texts:
    outcome = place_board_texts(pcb, TextsInput.model_validate(request))
    assert isinstance(outcome.data, TextsData), outcome.data
    return Texts(outcome.data, outcome)


def _labels(pcb: Path) -> LabelsData:
    outcome = place_board_labels(pcb)
    assert isinstance(outcome.data, LabelsData), outcome.data
    return outcome.data


def _pin(pad: str, text: str, side: str = "front") -> dict[str, str]:
    return {"pad": pad, "text": text, "side": side}


def _part(ref: str, text: str, side: str = "front") -> dict[str, str]:
    return {"ref": ref, "text": text, "side": side}


def _ink(text: PrintedTextData) -> Box:
    ink = ink_box(text.text, SIZE, PEN, () if text.side.value == "front" else ("mirror",))
    corners = (turn((p.x, p.y), text.angle) for p in ink.polygon().points)
    return Box.around(Point(text.at[0] + x, text.at[1] + y) for x, y in corners)


def _label(pcb: Path, ref: str) -> Box:
    label = read_board(pcb.read_text(encoding="utf-8")).footprint(ref).reference_text
    assert label is not None
    return label.ink.box


def _between(first: Box, second: Box) -> tuple[float, float]:
    """The free width and height between two boxes; below 0 where they overlap."""
    return max(second.x0 - first.x1, first.x0 - second.x1), max(second.y0 - first.y1, first.y0 - second.y1)


def _hit(text: PrintedTextData, holes: Iterable[tuple[float, float]], radius: float) -> int:
    """How many of ``holes`` reach a stroke of ``text``."""
    strokes = text_strokes(text.text, SIZE, PEN, () if text.side.value == "front" else ("mirror",))
    assert strokes is not None
    lines = [[Point(*turn((end.x, end.y), text.angle)) for end in (stroke.a, stroke.b)] for stroke in strokes]
    return sum(
        any(point_segment_distance(Point(x - text.at[0], y - text.at[1]), a, b) < radius + PEN / 2 for a, b in lines)
        for x, y in holes
    )


def _labelled(ref: str, x: float, y: float, up: float, courtyard: tuple[float, float] = (4, 2)) -> str:
    """A part of one pad whose reference label stands ``up`` above it."""
    return tht(ref, x, y, row(1, 0), courtyard).replace("(at 0 0 0) (layer", f"(at 0 {-up} 0) (layer")


# --- a label and a text ---


def test_a_label_in_the_way_of_a_text_goes_to_another_spot_at_its_part(tmp_path: Path) -> None:
    # The text has the ground above R1 only, where the label stands; the label finds room below as well.
    pcb = _pcb(tmp_path, _labelled("R1", 10, 30, 2), *silk_all_but((5, 26.8, 15, 28.8), (8.5, 31.2, 11.5, 33)))
    before = _label(pcb, "R1")
    data, outcome = _texts(pcb, parts=[_part("R1", "FILTER")])
    (text,) = data.texts
    assert (outcome.answer.value, data.moved_labels, outcome.skipped) == ("yes", ["R1"], ())
    assert not apart(before, _ink(text)), "the text stands where the label stood"
    assert _label(pcb, "R1").y0 > 31


def test_a_label_clear_of_the_texts_is_left_alone(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, _labelled("R1", 10, 30, -2), *silk_all_but((5, 26.8, 15, 28.8), (8.5, 31.2, 11.5, 33)))
    before = _label(pcb, "R1")
    data, _ = _texts(pcb, parts=[_part("R1", "FILTER")])
    assert (len(data.texts), data.moved_labels, _label(pcb, "R1")) == (1, [], before)


def test_a_text_gives_way_to_a_label_with_no_other_spot(tmp_path: Path) -> None:
    # Above R1 there is room for one of the two; only the text reaches the second place, 5 mm below.
    pcb = _pcb(tmp_path, _labelled("R1", 10, 30, 2), *silk_all_but((8.5, 27, 11.5, 28.8), (5, 36, 15, 38)))
    before = _label(pcb, "R1")
    data, outcome = _texts(pcb, parts=[_part("R1", "IN")])
    (text,) = data.texts
    assert (outcome.answer.value, data.moved_labels, outcome.skipped) == ("yes", [], ())
    assert _ink(text).y0 > 36
    assert _label(pcb, "R1") == before


def test_a_text_that_only_fits_on_a_label_stays_off_and_both_are_named(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, _labelled("R1", 10, 30, 2), *silk_all_but((8.5, 27, 11.5, 28.8)))
    before = pcb.read_bytes()
    data, outcome = _texts(pcb, parts=[_part("R1", "IN")])
    assert (outcome.answer.value, data.texts, pcb.read_bytes() == before) == ("no", [], True)
    assert [(one.of, one.labels) for one in data.not_placed] == [("R1", ["R1"])]
    assert [(one.what, one.reason) for one in outcome.skipped] == [("R1: IN (front)", "label R1 in the way")]
    shown, _ = _texts(pcb, parts=[_part("R1", "IN")], hide=["R1"])
    assert [text.text for text in shown.texts] == ["IN"], "the hidden label is no obstacle"


def test_the_label_of_a_connector_is_hidden_only_when_no_other_makes_the_room(tmp_path: Path) -> None:
    # The pin's name has room below J1, where only CN1's label fits, and above it, further off, where only R1's does.
    parts = (_labelled("R1", 20, 18, -2), _labelled("CN1", 20, 30, 2))
    ground = silk_all_but((18.4, 19, 21.6, 21), (18.4, 27, 21.6, 29))
    pcb = _pcb(tmp_path, tht("J1", 20, 24, row(1, 0), (4, 5.8)), *parts, *ground)
    data, _ = _texts(pcb, pins=[_pin("J1.1", "IN")])
    hidden = [one.label for one in data.labels_hidden_for_names]
    assert ([text.text for text in data.texts], hidden) == (["IN"], ["R1"])


def test_a_label_that_has_no_spot_at_all_is_not_printed_over(tmp_path: Path) -> None:
    # R1's label stands far off its part, where no label may go, on the ground the text would take first.
    pcb = _pcb(tmp_path, _labelled("R1", 10, 30, 5), *silk_all_but((5, 24, 15, 26.2), (5, 36, 15, 38)))
    data, _ = _texts(pcb, parts=[_part("R1", "FILTER")])
    (text,) = data.texts
    assert (data.moved_labels, _ink(text).y0 > 36) == ([], True)


def test_two_parts_of_one_name_both_keep_their_labels_clear(tmp_path: Path) -> None:
    # Fresh footprints from KiCad's library are all called REF**.
    twins = (_labelled("REF**", 10, 30, 1.8), _labelled("REF**", 30, 30, 1.8))
    pcb = _pcb(tmp_path, tht("J1", 20, 30, row(1, 0), (4, 2)), *twins)
    data, outcome = _texts(pcb, parts=[_part("J1", "INPUT SIGNAL")], hide=["J1"])
    (text,) = data.texts
    assert outcome.answer.value == "yes"
    labels = [part.reference_text for part in read_board(pcb.read_text(encoding="utf-8")).footprints]
    shown = [label.ink.box for label in labels if label is not None and not label.hidden]
    assert (len(shown), all(apart(_ink(text), box) for box in shown)) == (2, True)


def test_a_label_of_a_shared_name_is_not_printed_over(tmp_path: Path) -> None:
    # The nearest ground for J1's text holds the label of one of two parts called REF**.
    twins = (_labelled("REF**", 30, 18, -8.6), _labelled("REF**", 5, 5, 1.8))
    ground = silk_all_but((23, 25.8, 37, 27.4), (23, 34.6, 37, 36.6))
    pcb = _pcb(tmp_path, tht("J1", 30, 31, row(1, 0), (4, 6)), *twins, *ground)
    data, _ = _texts(pcb, parts=[_part("J1", "SIGNAL")], hide=["J1"])
    (text,) = data.texts
    assert _ink(text).y0 > 34


def test_a_label_that_moves_onto_another_one_moves_that_one_too(tmp_path: Path) -> None:
    # R2's label stands far from R2, on the only spot R1's label has left.
    parts = (
        _labelled("R1", 10, 30, 2),
        _labelled("R2", 30, 30, 0).replace("(at 0 0 0) (layer", "(at -20 2.1 0) (layer"),
    )
    ground = silk_all_but((5, 26.8, 15, 28.8), (8.5, 31.2, 11.5, 33), (28.5, 27, 31.5, 28.8))
    pcb = _pcb(tmp_path, *parts, *ground)
    data, _ = _texts(pcb, parts=[_part("R1", "FILTER")])
    assert (len(data.texts), data.moved_labels) == (1, ["R1", "R2"])
    assert apart(_label(pcb, "R1"), _label(pcb, "R2"))


def test_two_labels_with_one_spot_left_between_them_do_not_both_count_on_it(tmp_path: Path) -> None:
    # Each label has the ground above its part, which its part's text wants, and the one spot between the parts.
    parts = (_labelled("R1", 10, 30, 2), _labelled("R2", 18, 30, 2))
    above = ((5.5, 27, 12.5, 28.8), (15.5, 27, 22.5, 28.8))
    pcb = _pcb(tmp_path, *parts, *silk_all_but(*above, (12, 29.1, 16, 30.9), (3, 35, 12.5, 37), (15.5, 35, 25, 37)))
    data, _ = _texts(pcb, parts=[_part("R1", "SIGNAL"), _part("R2", "SIGNAL")])
    assert data.moved_labels == ["R1"]
    prints = [*(_ink(text) for text in data.texts), _label(pcb, "R1"), _label(pcb, "R2")]
    assert len(prints) == 4
    assert all(apart(first, second) for first, second in combinations(prints, 2))


ORDERS = [("texts", "labels"), ("labels", "texts"), ("texts", "labels") * 2, ("labels", "texts") * 2]


@pytest.mark.parametrize("order", ORDERS, ids="-".join)
def test_no_print_touches_another_whatever_runs_first(tmp_path: Path, order: tuple[str, ...]) -> None:
    pcb = _pcb(
        tmp_path,
        tht("J1", 25, 10, row(3, 5), (16, 9)),
        *(_labelled(f"R{n}", 7 + 6 * n, 20, 1.7, (4, 2)) for n in range(1, 6)),
        *(_labelled(f"C{n}", 7 + 6 * n, 25, 1.7, (4, 2)) for n in range(1, 6)),
    )
    request = {
        "pins": [_pin("J1.1", "+12-24V", "both"), _pin("J1.2", "GND", "both"), _pin("J1.3", "0-10V", "both")],
        "parts": [_part("J1", "SUPPLY"), _part("R2", "GAIN"), _part("R4", "OFFSET"), _part("C3", "FILTER")],
        "table": {"side": "front", "groups": [{"name": "JP1", "rows": [["1-2", "POT"], ["3-4", "0-10V"]]}]},
    }
    seen = TextsData.model_construct()
    for command in order:
        if command == "texts":
            seen, outcome = _texts(pcb, **request)
            assert outcome.answer.value == "yes"
        else:
            assert _labels(pcb).across == []
    parts = read_board(pcb.read_text(encoding="utf-8")).footprints
    labels = {part.reference: _label(pcb, part.reference) for part in parts}
    texts = [text for text in seen.texts if text.side.value == "front"]
    assert (len(texts), len(labels), seen.table is not None) == (7, 11, True)
    for ref, label in labels.items():
        for text in texts:
            across, down = _between(label, _ink(text))
            assert across >= GAP or down >= (GAP if text.angle else 1 / 3) or down >= GAP, (ref, text.text)
        assert seen.table is not None and apart(label, Box(*seen.table.box)), ref
    for first, second in combinations(labels.values(), 2):
        assert apart(first, second)


@pytest.mark.parametrize("asked", [None, 0.8], ids=["no-rule", "clearance-0.8"])
def test_a_label_keeps_a_readable_gap_from_a_text_beside_it(tmp_path: Path, asked: float | None) -> None:
    # The text above the part ends at one x on both boards; the label's nearest spots begin right of that.
    word = (
        '\t(gr_text "SPEED" (at {x} 17.4 0) (layer "F.SilkS") (uuid "w") (effects (font (size 1 1) (thickness 0.15))))'
    )
    group = '\t(group "kicad_skill:texts" (uuid "g") (members "w"))'
    rv1 = _labelled("RV1", 28, 20, 0, (14, 3))
    gaps: dict[str, list[float]] = {"own": [], "printed": []}
    for (kind, held), step in product(gaps.items(), range(8 if asked is None else 4)):
        if kind == "own" and asked is not None:
            continue  # the text itself would be nearer to its walls than the rule allows
        x = round(23.8 + step * 0.1, 1)
        folder = tmp_path / f"{kind}{step}"
        folder.mkdir()
        if asked is not None:
            rules = {"board": {"design_settings": {"rules": {"min_silk_clearance": asked}}}}
            (folder / "p.kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
        items = (rv1, word.format(x=x), *((group,) if kind == "printed" else ()))
        pcb = _pcb(folder, *items, *silk_all_but((19, 15.6, 42, 19.3)))
        assert _labels(pcb).placed == 1
        held.append(_label(pcb, "RV1").x0 - x - ink_box("SPEED", SIZE, PEN).x1)
    least = GAP if asked is None else asked
    assert min(gaps["printed"]) >= least
    assert asked is not None or min(gaps["own"]) < GAP, "a text of the user's own keeps only the silk clearance"


def test_a_label_does_not_stand_in_an_empty_cell_of_the_table(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, _labelled("R1", 25, 34, 14))
    rows = [["1-2", "THE LONGEST TEXT", "A"], ["3-4", "B", "C"], ["5-6", "D", "E"], ["7-8", "F", "G"]]
    data, _ = _texts(pcb, table={"side": "front", "groups": [{"name": "JP1", "rows": rows}]})
    assert data.table is not None
    assert (data.moved_labels, apart(_label(pcb, "R1"), Box(*data.table.box))) == (["R1"], True)


def test_the_texts_make_room_for_the_table_when_all_of_them_fit_round_it(tmp_path: Path) -> None:
    # The nearest place of the name cuts the only ground the table fits on in two; there is another further off.
    pcb = _pcb(tmp_path, tht("J1", 25, 26.5, row(1, 0), (2, 2)), *silk_all_but((10, 14, 40, 24), (20, 30, 30, 34)))
    rows = [["1-2", "THE LONGEST TEXT OF ALL"]] * 5
    request: dict[str, object] = {"pins": [_pin("J1.1", "IN")]}
    alone, _ = _texts(pcb, **request)
    data, outcome = _texts(pcb, **request, table={"side": "front", "groups": [{"name": "J", "rows": rows}]})
    assert (outcome.answer.value, len(alone.texts), len(data.texts)) == ("yes", 1, 1)
    assert data.table is not None and data.table.box[3] < 24
    assert _ink(alone.texts[0]).y1 < 24 < _ink(data.texts[0]).y0


def test_labels_made_smaller_by_the_first_run_do_not_change_the_second(tmp_path: Path) -> None:
    # Labels 1.8 mm high, shrunk to fit between the parts, contend for these spots with each other and with the texts.
    large = [_labelled(f"R{n}", 10 + 8 * n, 30, 2).replace("(size 1 1)", "(size 1.8 1.8)") for n in range(3)]
    above = [(6.45 + 8 * n, 26.7, 13.55 + 8 * n, 28.8) for n in range(3)]
    below = [(6.45 + 8 * n, 35.0, 13.55 + 8 * n, 37.0) for n in range(3)]
    pcb = _pcb(tmp_path, *large, *silk_all_but(*above, (12, 29.1, 16, 30.9), (20, 29.2, 24, 30.8), *below))
    request = [_part("R0", "SIGNAL"), _part("R1", "SIGNAL"), _part("R2", "GAIN")]
    first, _ = _texts(pcb, parts=request)
    _labels(pcb)
    once = pcb.read_bytes()
    second, _ = _texts(pcb, parts=request)
    assert len(first.moved_labels) > 0
    assert (second.moved_labels, second.texts, pcb.read_bytes() == once) == ([], first.texts, True)


# --- whose text it is ---


def _nearest(pcb: Path, text: PrintedTextData) -> str:
    """The part of the front whose body is nearest to the ink of ``text``."""
    parts = read_board(pcb.read_text(encoding="utf-8")).footprints
    off = {
        part.reference: math.hypot(*(max(gap, 0) for gap in _between(part.courtyard_box, _ink(text)))) for part in parts
    }
    return min(off, key=lambda ref: off[ref])


@pytest.mark.parametrize("ref", ["D4", "H1"])
@pytest.mark.parametrize("beside", [True, False], ids=["beside", "alone"])
def test_a_text_is_not_put_where_it_reads_as_a_part_s_without_texts(tmp_path: Path, ref: str, *, beside: bool) -> None:
    # The ground nearest to J2 lies right at the other part, whose name is not in the request.
    other = tht(ref, 25, 14, [pin("1", 0, 0)], (6, 2)) if beside else tht(ref, 45, 38, [pin("1", 0, 0)], (2, 2))
    ground = silk_all_but((15, 15.1, 35, 16.7), (15, 30, 35, 32))
    pcb = _pcb(tmp_path, tht("J2", 25, 22, row(1, 0), (6, 8)), other, *ground)
    data, _ = _texts(pcb, pins=[_pin("J2.1", "0-10V")], parts=[_part("J2", "IN")], hide=[ref, "J2"])
    assert {_nearest(pcb, text) for text in data.texts} == {"J2"}
    assert min(_ink(text).y0 for text in data.texts) > (17 if beside else 15)


def test_the_way_to_the_own_part_counts_from_its_body(tmp_path: Path) -> None:
    # The only ground is 0.4 mm from J2's body, 4.4 mm from its pad and 2 mm from D4.
    other = tht("D4", 25, 13.4, [pin("1", 0, 0)], (6, 2))
    pcb = _pcb(tmp_path, tht("J2", 25, 22, row(1, 0), (6, 8)), other, *silk_all_but((15, 16.1, 35, 17.8)))
    data, _ = _texts(pcb, pins=[_pin("J2.1", "IN")], hide=["D4", "J2"])
    assert [text.of for text in data.texts] == ["J2.1"]


def test_the_way_to_the_own_part_counts_from_a_pad_outside_its_body_too(tmp_path: Path) -> None:
    # J2's courtyard ends 7 mm above its pad 1; the ground is right at the pad and 3 mm from D4.
    other = tht("D4", 25, 34, [pin("1", 0, 0)], (6, 2))
    pcb = _pcb(tmp_path, tht("J2", 25, 17, [pin("1", 0, 10)], (6, 6)), other, *silk_all_but((15, 28, 35, 29.6)))
    data, _ = _texts(pcb, pins=[_pin("J2.1", "IN")], hide=["D4", "J2"])
    assert [text.of for text in data.texts] == ["J2.1"]


def test_a_name_that_would_read_as_another_part_s_goes_to_the_back_or_is_named(tmp_path: Path) -> None:
    other = tht("D4", 25, 14, [pin("1", 0, 0)], (6, 2))
    pcb = _pcb(tmp_path, tht("J2", 25, 22, row(1, 0), (6, 8)), other, *silk_all_but((15, 15.1, 35, 16.7)))
    hide = ["D4", "J2"]
    either, _ = _texts(pcb, pins=[_pin("J2.1", "0-10V", "any")], hide=hide)
    assert [text.side.value for text in either.texts] == ["back"]
    front, outcome = _texts(pcb, pins=[_pin("J2.1", "0-10V")], hide=hide)
    assert (outcome.answer.value, [(n.of, n.other_side_has_room) for n in front.not_placed]) == ("no", [("J2.1", True)])


# --- holes ---


def _lattice(step: float, *, x: float = 0.0, y: float = 0.0, off: float = 3.0) -> list[tuple[float, float]]:
    """Points ``step`` apart all over the board, ``off`` clear of the pad at (25, 20)."""
    steps = range(1, int(50 / step))
    points = ((round(x + n * step, 4), round(y + m * step, 4)) for n in steps for m in steps)
    return [
        (px, py) for px, py in points if px < 49 and py < 39 and not (abs(px - 25) < off + 1 and abs(py - 20) < off)
    ]


def _vias(points: Iterable[tuple[float, float]]) -> list[str]:
    return [via(x, y, "GND") for x, y in points]


@pytest.mark.parametrize("word", ["+12-24V", "0/4-20mA", "GND"])
@pytest.mark.parametrize("ask", [_pin, _part], ids=["pin", "part"])
@pytest.mark.parametrize("side", ["front", "back"])
def test_a_text_steps_aside_for_the_holes_of_a_lattice(
    tmp_path: Path, ask: Callable[[str, str, str], dict[str, str]], word: str, side: str
) -> None:
    # Rows this near leave no strip as high as a text clear of the vias, but one clear of their holes.
    holes = _lattice(1.6, x=0.4, y=0.1, off=1.0)
    pcb = _pcb(tmp_path, tht("J1", 25, 20, row(1, 0), (6, 4)), *_vias(holes))
    key, of = ("pins", "J1.1") if ask is _pin else ("parts", "J1")
    data, _ = _texts(pcb, **{key: [ask(of, word, side)]}, hide=["J1"])
    (text,) = data.texts
    assert (_hit(text, holes, 0.15), text.holes, text.cut_sign, data.cut_signs) == (0, 0, False, [])


def test_without_holes_a_text_stands_at_its_nearest_place(tmp_path: Path) -> None:
    pcb = _pcb(tmp_path, tht("J1", 25, 20, row(1, 0), (6, 4)))
    data, _ = _texts(pcb, pins=[_pin("J1.1", "+12-24V")], hide=["J1"])
    (text,) = data.texts
    assert (_ink(text).centre.x, round(_ink(text).y1, 2)) == (pytest.approx(25, abs=0.01), 17.75)


def test_a_hole_of_a_pad_counts_like_that_of_a_via(tmp_path: Path) -> None:
    # A test point of another part on the back: a hole and no copper on the front to keep clear of.
    drilled = '(pad "1" thru_hole circle (at {x} 0) (size 0.4 0.4) (drill 0.35) (layers "B.Cu"))'
    points = [round(-9.8 + 2 * n, 2) for n in range(10)]
    holes = tht("X1", 25, 17.2, [drilled.format(x=x) for x in points], (20, 1)).replace(
        '(layer "F.Cu")', '(layer "B.Cu")'
    )
    pcb = _pcb(tmp_path, tht("J1", 25, 20, row(1, 0), (6, 4)), holes.replace("F.CrtYd", "B.CrtYd"))
    data, _ = _texts(pcb, pins=[_pin("J1.1", "HMHMHM")], hide=["J1", "X1"])
    (text,) = data.texts
    assert (text.holes, _hit(text, [(25 + x, 17.2) for x in points], 0.175)) == (0, 0)


def test_a_sign_no_place_spares_is_printed_and_named(tmp_path: Path) -> None:
    # Free ground above the pad only, with a hole every 0.4 mm.
    vias = _vias((20 + 0.4 * n, 15 + 0.4 * m) for n in range(26) for m in range(6))
    pcb = _pcb(tmp_path, tht("J1", 25, 20, row(1, 0), (6, 4)), *vias, *silk_all_but((20, 15, 30, 17.5)))
    data, _ = _texts(pcb, pins=[_pin("J1.1", "0-10V")], hide=["J1"])
    (text,) = data.texts
    assert (text.cut_sign, text.holes > 0, data.cut_signs) == (True, True, ["J1.1: 0-10V (front)"])


def _slot(x: float, y: float) -> tuple[float, float, float, float]:
    """The ground a text ``0-1`` with the middle of its ink at (x, y) needs, and no more."""
    ink = ink_box("0-1", SIZE, PEN)
    wide, high = (ink.x1 - ink.x0) / 2 + 0.3, (ink.y1 - ink.y0) / 2 + 0.3
    return x - wide, y - high, x + wide, y + high


def test_a_whole_sign_goes_before_fewer_holes(tmp_path: Path) -> None:
    # Above the part one hole, in the minus; below it two, in the digits.
    ink = ink_box("0-1", SIZE, PEN).centre
    strokes = text_strokes("0-1", SIZE, PEN)
    assert strokes is not None
    middles = sorted(((s.a.x + s.b.x) / 2 - ink.x, (s.a.y + s.b.y) / 2 - ink.y) for s in strokes)
    minus = min(middles, key=lambda at: abs(at[0]))
    above, below = (25.0, 16.0), (25.0, 28.0)
    vias = _vias([(above[0] + minus[0], above[1] + minus[1])])
    vias += _vias((below[0] + x, below[1] + y) for x, y in (middles[0], middles[-1]))
    for step, held in (("whole", vias), ("bare", [])):
        folder = tmp_path / step
        folder.mkdir()
        pcb = _pcb(folder, tht("J1", 25, 22, row(1, 0), (6, 8)), *held, *silk_all_but(_slot(*above), _slot(*below)))
        data, _ = _texts(pcb, parts=[_part("J1", "0-1")], hide=["J1"])
        (text,) = data.texts
        assert (text.cut_sign, _ink(text).centre.y > 22) == (False, step == "whole"), step


@pytest.mark.parametrize(("side", "steps_aside"), [("front", True), ("back", False)])
def test_a_blind_via_counts_on_the_side_it_opens_on(tmp_path: Path, side: str, *, steps_aside: bool) -> None:
    holes = [(22 + 0.4 * n, y) for n in range(16) for y in (17.2, 18.4)]
    vias = [item.replace('"B.Cu"', '"In1.Cu"').replace("(via (", "(via blind (") for item in _vias(holes)]
    places: list[tuple[float, float]] = []
    for name, held in (("with", vias), ("without", [])):
        folder = tmp_path / name
        folder.mkdir()
        pcb = _pcb(folder, tht("J1", 25, 20, row(1, 0), (6, 4)), *held)
        data, _ = _texts(pcb, parts=[_part("J1", "GND", side)], hide=["J1"])
        (text,) = data.texts
        assert text.holes == 0
        places.append(text.at)
    assert (places[0] != places[1]) == steps_aside


def test_names_leave_a_line_with_holes_for_places_without(tmp_path: Path) -> None:
    # All three names fit in a line above, but over holes at the middle pin, whose name has clear ground below.
    vias = _vias((22.6 + 0.4 * n, 15.4 + 0.4 * m) for n in range(13) for m in range(4))
    ground = silk_all_but((12, 15, 38, 17.5), (22.5, 22.5, 27.5, 25))
    pcb = _pcb(tmp_path, tht("J1", 25, 20, row(3, 6), (16, 4)), *vias, *ground)
    data, _ = _texts(pcb, pins=[_pin(f"J1.{n}", "GND") for n in (1, 2, 3)], hide=["J1"])
    assert {text.of: (text.holes, text.at[1] > 20) for text in data.texts} == {
        "J1.1": (0, False),
        "J1.2": (0, True),
        "J1.3": (0, False),
    }


def test_a_text_does_not_stand_in_a_cut_out(tmp_path: Path) -> None:
    hole = '\t(gr_rect (start 18 8) (end 32 15) (stroke (width 0.05) (type solid)) (fill no) (layer "Edge.Cuts"))'
    pcb = _pcb(tmp_path, tht("J1", 25, 20, row(1, 0), (6, 4)), hole, *silk_all_but((18, 8, 32, 15)))
    data, _ = _texts(pcb, parts=[_part("J1", "IN")], hide=["J1"])
    assert (data.texts, [one.of for one in data.not_placed]) == ([], ["J1"])


def test_the_table_moves_as_a_whole_off_the_holes(tmp_path: Path) -> None:
    holes = _lattice(2.9, x=0.3, y=0.2)
    pcb = _pcb(tmp_path, *_vias(holes))
    table = {"side": "back", "groups": [{"name": "J1", "rows": [["1-2", "POT"], ["3-4", "0-10V"]]}]}
    data, _ = _texts(pcb, table=table)
    bare = tmp_path / "bare"
    bare.mkdir()
    free, _ = _texts(_pcb(bare), table=table)
    assert data.table is not None and free.table is not None
    assert (data.table.holes, data.cut_signs) == (0, [])
    assert data.table.box != free.table.box, "at its nearest place holes lie under it"
    assert [b - a for a, b in zip(data.table.box[:2], data.table.box[2:], strict=True)] == pytest.approx(
        [b - a for a, b in zip(free.table.box[:2], free.table.box[2:], strict=True)]
    )


def test_the_table_goes_past_ground_full_of_holes(tmp_path: Path) -> None:
    band = [(2 + 0.6 * n, 16 + 0.6 * m) for n in range(77) for m in range(14)]
    pcb = _pcb(tmp_path, *_vias(band))
    table = {"side": "front", "groups": [{"name": "J1", "rows": [["1-2", "POT"], ["3-4", "0-10V"]]}]}
    data, _ = _texts(pcb, table=table)
    assert data.table is not None
    assert (data.table.holes, data.table.box[3] < 17 or data.table.box[1] > 23) == (0, True)
