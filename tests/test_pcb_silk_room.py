"""What a board draws and leaves open, and the room it leaves for silkscreen text."""

from __future__ import annotations

import pytest
from role_fixtures import board, via

from kicad_skill.domain.pcb.board_ink import board_ink
from kicad_skill.domain.pcb.dimension_ink import dimension_lines
from kicad_skill.domain.pcb.frame import FrameError
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.silk_room import Grid, SilkRoom, apart, read_room
from kicad_skill.domain.sexpr import spans

SILK = '(layer "F.SilkS")'


def _room(*items: str) -> SilkRoom:
    text = board(*items)
    return read_room(read_board(text), spans(text), clearance=0.15, edge=0.3)


def _not_read(*items: str) -> tuple[str, ...]:
    text = board(*items)
    return board_ink(spans(text)).not_read


def test_the_grid_finds_what_looking_at_every_item_finds() -> None:
    boxes = [Box(x, y, x + n % 10, y + n % 7) for n, (x, y) in enumerate(_scattered(300))]
    boxes += [Box(-500, 10, 500, 11), Box(20, -500, 21, 500)]
    grid: Grid[int] = Grid()
    for number, box in enumerate(boxes):
        grid.add(box, number)
    for x, y in _scattered(200, start=1000):
        asked = Box(x, y, x + 3, y + 1.15)
        assert set(grid.near(asked)) == {n for n, box in enumerate(boxes) if not apart(asked, box)}


def _scattered(count: int, start: int = 0) -> list[tuple[float, float]]:
    """Points all over -60 to 60 mm, the same ones every time."""
    return [(n * 37.31 % 120 - 60, n * 71.77 % 120 - 60) for n in range(start, start + count)]


class _CountedBox(Box):
    """A box that counts how often it is compared with another."""

    looked_at = 0

    def __getattribute__(self, name: str) -> object:
        if name == "x0":
            _CountedBox.looked_at += 1
        return super().__getattribute__(name)


def test_the_grid_looks_only_at_what_is_near() -> None:
    grid: Grid[int] = Grid()
    for number in range(10_000):
        x, y = number % 100 * 3.0, number // 100 * 3.0
        grid.add(_CountedBox(x, y, x + 0.6, y + 0.6), number)
    _CountedBox.looked_at = 0
    assert list(grid.near(Box(100, 98, 103, 101))) == [3334]
    assert 0 < _CountedBox.looked_at < 20


@pytest.mark.parametrize("far", [float("inf"), float("nan")])
def test_a_box_that_is_not_finite_does_not_stop_the_grid(far: float) -> None:
    grid: Grid[str] = Grid()
    grid.add(Box(far, far, far, far), "nowhere")
    grid.add(Box(0, 0, 1, 1), "here")
    assert "here" in set(grid.near(Box(0, 0, 1, 1)))
    assert "here" not in set(grid.near(Box(40, 40, 41, 41)))


@pytest.mark.parametrize("far", ["1e9", "1e300"])
def test_a_line_drawn_to_nowhere_costs_no_more_than_any_other(far: str) -> None:
    room = _room(f"(gr_line (start 5 5) (end {far} {far}) (stroke (width 0.15)) {SILK})")
    assert room.clear(Box(5, 30, 8, 31), Side.FRONT)
    assert not room.clear(Box(4, 4, 6, 6), Side.FRONT)


@pytest.mark.parametrize("far", ["inf", "nan", "1e400"])
def test_a_line_drawn_to_no_number_is_refused(far: str) -> None:
    with pytest.raises(FrameError, match=r"\(end \.\.\.\) holds a number that is not finite"):
        _room(f"(gr_line (start 5 5) (end {far} {far}) (stroke (width 0.15)) {SILK})")


def test_a_covered_via_leaves_room_and_is_told_apart() -> None:
    room, over, beside = _room(via(20, 20, "A")), Box(19, 19.5, 21, 20.5), Box(20.31, 19.5, 22, 20.5)
    assert (room.free(over, Side.FRONT), room.over_via(over, Side.FRONT)) == (True, True)
    assert not room.over_via(beside, Side.FRONT)


@pytest.mark.parametrize(("gap", "clear"), [(0.149, False), (0.15, True)])
def test_text_keeps_the_clearance_from_an_open_via(gap: float, *, clear: bool) -> None:
    room = _room(via(20, 20, "A").replace("(net", "(tenting (front no) (back no)) (net"))
    assert room.clear(Box(20.3 + gap, 19.5, 22, 20.5), Side.FRONT) is clear


def test_a_part_opening_the_mask_blocks_on_that_side_alone() -> None:
    part = (
        '(footprint "L:X" (layer "F.Cu") (at 20 20 90) (property "Reference" "TP1" (at 0 0 0) (layer "F.Fab"))'
        ' (fp_rect (start 2 -1) (end 6 1) (stroke (width 0)) (fill yes) (layer "F.Mask")))'
    )
    room, turned = _room(part), Box(19.5, 15, 20.5, 16)
    assert (room.clear(turned, Side.FRONT), room.clear(turned, Side.BACK)) == (False, True)
    assert room.clear(Box(23, 19.5, 24, 20.5), Side.FRONT)


def test_the_mask_margin_an_item_names_widens_its_opening() -> None:
    drawn = '(gr_line (start 10 20) (end 30 20) (stroke (width 0.2)) (layers "F.Cu" "F.Mask"){})'
    ink = Box(15, 20.4, 18, 21.4)
    assert _room(drawn.format("")).clear(ink, Side.FRONT)
    assert not _room(drawn.format(" (solder_mask_margin 0.2)")).clear(ink, Side.FRONT)


def test_a_rounded_rectangle_leaves_its_corner_free() -> None:
    drawn = f"(gr_rect (start 10 10) (end 30 30) {{}}(stroke (width 0.15)) (fill no) {SILK})"
    corner = Box(10, 10, 11, 11)
    assert not _room(drawn.format("")).clear(corner, Side.FRONT)
    assert _room(drawn.format("(radius 5) ")).clear(corner, Side.FRONT)


def test_a_stored_text_outline_is_read_instead_of_the_stroke_font() -> None:
    font = '(effects (font (face "DejaVu Sans") (size 1 1) (thickness 0.15)))'
    cache = '(render_cache "A" 0 (polygon (pts (xy 20 20) (xy 30 20) (xy 30 21) (xy 20 21))))'
    words = f'(gr_text "A" (at 20 20 0) {SILK} {font} {{}})'
    assert not _room(words.format(cache)).clear(Box(27, 20, 29, 21), Side.FRONT)
    assert _not_read(words.format(cache)) == ()
    assert _not_read(words.format("")) == ("1 x text in a font of the computer on F.SilkS",)


@pytest.mark.parametrize(
    ("item", "named"),
    [
        (f'(gr_text "${{REV}}" (at 20 20 0) {SILK})', "1 x text with a variable on F.SilkS"),
        (f"(gr_rect (start 1 1) {SILK})", "1 x gr_rect on F.SilkS"),
        (f"(gr_text_box {SILK})", "1 x gr_text_box on F.SilkS"),
        (f"(table (cells) {SILK})", "1 x table on F.SilkS"),
        (f"(dimension (type spiral) (pts (xy 1 1) (xy 2 2)) {SILK})", "1 x dimension on F.SilkS"),
        ('(zone (layer "B.Mask"))', "1 x zone on B.Mask"),
    ],
)
def test_what_cannot_be_read_is_named(item: str, named: str) -> None:
    assert _not_read(item) == (named,)


#: The lines kicad-cli 10.0.8 draws for a dimension from (-4, 3), without its text (SVG export), rounded to 0.01 mm.
STYLE = (
    "(style (thickness 0.1) (arrow_length 1.27) (arrow_direction {}) (extension_height 0.58642) (extension_offset 0.5))"
)
MEASURED = {
    "aligned": (
        f"(type aligned) (pts (xy -4 3) (xy 4 0)) (height 2) {STYLE.format('outward')}",
        "-3.82 3.47 -3.09 5.42, 4.18 0.47 4.91 2.42, -3.3 4.87 4.7 1.87, -3.3 4.87 -2.45 3.93, -3.3 4.87 -2.04 5.03,"
        " 4.7 1.87 3.85 2.82, 4.7 1.87 3.44 1.72",
    ),
    "aligned, arrows inward": (
        f"(type aligned) (pts (xy -4 3) (xy 4 3)) (height -3) {STYLE.format('inward')}",
        "-4 2.5 -4 -0.59, 4 2.5 4 -0.59, -4 0 4 0, -4 0 -6.54 0, -4 0 -5.13 0.59, -4 0 -5.13 -0.59, 4 0 6.54 0,"
        " 4 0 5.13 -0.59, 4 0 5.13 0.59",
    ),
    "orthogonal, upright": (
        f"(type orthogonal) (pts (xy -4 3) (xy 4 1)) (height -3) (orientation 1) {STYLE.format('outward')}",
        "-4.5 3 -7.59 3, 3.5 1 -7.59 1, -7 3 -7 1, -7 3 -7.59 1.87, -7 3 -6.41 1.87, -7 1 -6.41 2.13, -7 1 -7.59 2.13",
    ),
    "leader": (
        f"(type leader) (pts (xy -4 3) (xy 0 0)) {STYLE.format('outward')}",
        "-3.6 2.7 0 0, -3.6 2.7 -3.05 1.55, -3.6 2.7 -2.35 2.49",
    ),
    "radial": (
        f"(type radial) (pts (xy -4 3) (xy -2 1.5)) (leader_length 3) {STYLE.format('outward')}",
        "-4 1.73 -4 4.27, -5.27 3 -2.73 3, -2 1.5 0.4 -0.3, -2 1.5 -1.45 0.35, -2 1.5 -0.75 1.29",
    ),
    "center": (
        f"(type center) (pts (xy 0 0) (xy 3 1)) {STYLE.format('outward')}",
        "-3 -1 3 1, 1 -3 -1 3",
    ),
}


@pytest.mark.parametrize("kind", MEASURED)
def test_the_lines_of_a_dimension_are_those_kicad_draws(kind: str) -> None:
    written, drawn = MEASURED[kind]
    lines = dimension_lines(spans(f"(dimension {written})"))
    assert lines is not None
    unread = [[float(v) for v in line.split()] for line in drawn.split(",")]
    for a, b in lines:
        ends = ([a.x, a.y, b.x, b.y], [b.x, b.y, a.x, a.y])
        (found,) = [line for line in unread if any(line == pytest.approx(e, abs=0.011) for e in ends)]
        unread.remove(found)
    assert unread == []


def test_text_added_to_the_room_is_in_the_way_on_its_side_from_then_on() -> None:
    text = '(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts")))'
    room = read_room(read_board(text), spans(text), clearance=0.15, edge=0.3)
    beside = Box(12.1, 5, 13, 6)
    assert room.free(beside, Side.FRONT)
    room.add(Box(10, 5, 12, 6), Side.FRONT)
    assert not room.free(beside, Side.FRONT), "0.1 mm off it is nearer than the clearance"
    assert room.free(Box(12.16, 5, 13, 6), Side.FRONT)
    assert room.free(beside, Side.BACK)


def test_the_parts_that_cover_a_place_are_named() -> None:
    courtyard = '(fp_rect (start -2 -2) (end 2 2) (layer "F.CrtYd"))'
    text = f"""(kicad_pcb (footprint "R" (layer "F.Cu") (at 10 10) (property "Reference" "R1") {courtyard})
        (footprint "R" (layer "F.Cu") (at 20 10) (property "Reference" "R2") {courtyard}))"""
    room = read_room(read_board(text), spans(text), clearance=0.15, edge=0.3)
    in_r1, across, beside = Box(9, 9, 11, 11), Box(11, 9, 19, 11), Box(13, 9, 17, 11)
    assert [room.off_parts(ink, Side.FRONT) for ink in (in_r1, across, beside)] == [False, False, True]
    assert [room.parts_over(ink, Side.FRONT) for ink in (in_r1, across, beside)] == [("R1",), ("R1", "R2"), ()]
    assert room.off_parts(in_r1, Side.BACK) and room.parts_over(in_r1, Side.BACK) == ()
