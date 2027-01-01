"""The room for silkscreen text against KiCad's DRC: what the room calls free, KiCad does not report."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from kicad_fixtures import needs_kicad_cli

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.board_labels import LabelsData, place_board_labels
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.silk import SilkLimits
from kicad_skill.domain.pcb.silk_room import SilkRoom, read_room
from kicad_skill.domain.pcb.texts import ink_box
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

pytestmark = needs_kicad_cli

LIMITS = SilkLimits()
CHECKS = {"silk_overlap", "silk_over_copper"}
LAYERS = (
    '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (7 "B.SilkS" user) (1 "F.Mask" user)'
    ' (3 "B.Mask" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user))'
)
STROKE = "(stroke (width 0.15) (type solid))"
FONT = "(effects (font (size 1 1) (thickness 0.15)))"
PITCH, COLUMNS = 30.0, 9


def _uuid(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def _board(path: Path, items: Iterable[str], size: tuple[float, float]) -> Path:
    edge = f"(gr_rect (start 0 0) (end {size[0]} {size[1]}) (stroke (width 0.05) (type solid)) (fill no)"
    path.write_text(
        '(kicad_pcb (version 20260206) (generator "kicad_skill_tests") (general (thickness 1.6)) (paper "A1")\n'
        + "\n".join((LAYERS, "(setup)", f'{edge} (layer "Edge.Cuts"))', *items, ")\n")),
        encoding="utf-8",
    )
    rules = {"board": {"design_settings": {"rules": {"min_silk_clearance": LIMITS.clearance}}}}
    path.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
    return path


def _reported(board: Path) -> set[str]:
    found = [v for v in drc(board, schematic_parity=False).violations if v.type in CHECKS]
    return {item.uuid for violation in found for item in violation.items}


def _dimension(kind: str, points: str, rest: str, text: str, *, arrows: str = "outward") -> str:
    """A dimension whose ``text`` stands where KiCad puts it: it moves the text there again when it loads a board."""
    head = f'(dimension (type {kind}) (layer "F.SilkS") (pts {points}) {rest}'
    form = '(format (prefix "") (suffix "") (units 0) (units_format 0) (precision 4) (override_value "8"))'
    rise = "" if kind in {"leader", "radial"} else f"(arrow_direction {arrows}) (extension_height 0.58642)"
    frame = "(text_frame 2)" if kind == "leader" else ""
    style = f"(style (thickness 0.1) (arrow_length 1.27) (text_position_mode 0) {rise} {frame} (extension_offset 0.5)"
    return f'{head} {form} {style} (keep_text_aligned yes)) (gr_text "8" (at {text}) (layer "F.SilkS") {FONT}))'


def _drawings(x: float, y: float) -> dict[str, str]:
    """Every kind of drawing the room reads, one at a time about ``(x, y)``."""

    def pts(*corners: tuple[float, float]) -> str:
        return " ".join(f"(xy {x + dx} {y + dy})" for dx, dy in corners)

    square = pts((-3, -3), (3, -3), (3, 3), (-3, 3))
    silk, mask = '(layer "F.SilkS")', '(layer "F.Mask")'
    cell = f'(table_cell "A" (start {x - 3} {y - 2}) (end {x + 3} {y + 2}) (margins 1 1 1 1) (span 1 1) {silk} {FONT})'
    border = f"(border (external yes) (header yes) {STROKE}) (separators (rows yes) (cols yes) {STROKE})"
    zone = "(hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.1) (fill yes (thermal_gap 0.5)"
    poured = f'{zone} (thermal_bridge_width 0.5)) (polygon (pts {square})) (filled_polygon (layer "F.Mask")'
    flat = pts((-4, 3), (4, 3))
    return {
        "text": f'(gr_text "(gjy)" (at {x} {y} 0) {silk} {FONT})',
        "text of three lines": f'(gr_text "AB\\nC\\nDgy" (at {x} {y} 0) {silk} {FONT})',
        "turned text": f'(gr_text "RELAY" (at {x} {y} 30) {silk} {FONT})',
        "knocked-out text": f'(gr_text "RELAY" (at {x} {y} 0) (layer "F.SilkS" knockout) {FONT})',
        "italic text": f'(gr_text "HALH" (at {x} {y} 0) {silk}'
        " (effects (font (size 2 2) (thickness 0.3) (italic yes))))",
        "line": f"(gr_line (start {x - 3} {y - 2}) (end {x + 3} {y + 2}) {STROKE} {silk})",
        "rectangle": f"(gr_rect (start {x - 3} {y - 3}) (end {x + 3} {y + 3}) {STROKE} (fill no) {silk})",
        "rounded rectangle": f"(gr_rect (start {x - 3} {y - 3}) (end {x + 3} {y + 3}) (radius 2) {STROKE}"
        f" (fill no) {silk})",
        "circle": f"(gr_circle (center {x} {y}) (end {x + 3} {y}) {STROKE} (fill no) {silk})",
        "arc": f"(gr_arc (start {x - 3} {y}) (mid {x} {y - 3}) (end {x + 3} {y}) {STROKE} {silk})",
        "polygon": f"(gr_poly (pts {square}) {STROKE} (fill yes) {silk})",
        "curve": f"(gr_curve (pts {pts((-3, 0), (-3, -4), (3, -4), (3, 0))}) {STROKE} {silk})",
        "text box": f'(gr_text_box "A" (start {x - 3} {y - 3}) (end {x + 3} {y + 3}) (margins 1 1 1 1) {silk} {FONT}'
        f" (border yes) {STROKE})",
        "table": f"(table (column_count 1) {silk} {border} (column_widths 6) (row_heights 4) (cells {cell}))",
        "aligned": _dimension("aligned", pts((-4, 3), (4, 0)), "(height 2)", f"{x + 0.285} {y + 2.255} 20.556"),
        "aligned, arrows inward": _dimension("aligned", flat, "(height -3)", f"{x} {y - 1.2} 0", arrows="inward"),
        "orthogonal": _dimension("orthogonal", flat, "(height -3) (orientation 0)", f"{x} {y - 1.2} 0"),
        "leader": _dimension("leader", pts((-4, 3), (0, 0)), "", f"{x + 3} {y - 3} 0"),
        "radial": _dimension("radial", pts((-4, 3), (-2, 1.5)), "(leader_length 3)", f"{x + 3} {y - 3} 46.08"),
        "center": f"(dimension (type center) {silk} (pts {pts((0, 0), (3, 1))}) (style (thickness 0.1)"
        " (arrow_length 1.27) (text_position_mode 0) (extension_offset 0.5) (keep_text_aligned yes)))",
        "mask circle": f"(gr_circle (center {x} {y}) (end {x + 2} {y}) {STROKE} (fill yes) {mask})",
        "mask zone": f'(zone (net "") (net_name "") {mask} {poured} (pts {square})))',
        "track with its mask": f"(segment (start {x - 3} {y}) (end {x + 3} {y - 2}) (width 0.5)"
        ' (layers "F.Cu" "F.Mask") (net ""))',
    }


def _nearest_free(room: SilkRoom, middle: tuple[float, float], way: tuple[float, float]) -> tuple[float, float]:
    """The last place free on the way in from 12 mm off through ``middle``, in steps of 0.01 mm."""
    ink = ink_box("H", (1.0, 1.0), 0.15)
    last = None
    for step in range(2400):
        x, y = (round(m + w * (12 - step / 100), 6) for m, w in zip(middle, way, strict=True))
        if not room.clear(Box(ink.x0 + x, ink.y0 + y, ink.x1 + x, ink.y1 + y), Side.FRONT):
            assert last is not None, "nothing is drawn 12 mm off"
            return last
        last = (x, y)
    raise AssertionError("nothing was in the way")


def test_text_as_near_every_kind_of_drawing_as_the_room_allows_passes_drc(tmp_path: Path) -> None:
    kinds = list(_drawings(0, 0))
    middles = {kind: (PITCH * (n % COLUMNS + 0.5), PITCH * (n // COLUMNS + 0.5)) for n, kind in enumerate(kinds)}
    drawn = [_drawings(*middle)[kind] for kind, middle in middles.items()]
    size = (PITCH * COLUMNS, PITCH * (len(kinds) // COLUMNS + 1))
    text = _board(tmp_path / "drawn.kicad_pcb", drawn, size).read_text(encoding="utf-8")
    room = read_room(read_board(text), spans(text), clearance=LIMITS.clearance, edge=LIMITS.edge)
    assert room.not_read == ()

    probes: list[str] = []
    beside: dict[str, str] = {}
    nearer: dict[str, str] = {}
    for kind, middle in middles.items():
        for way in (
            (1.0, 0.0),
            (-1.0, 0.0),
            (0.0, 1.0),
            (0.0, -1.0),
            (0.6, 0.8),
            (-0.8, 0.6),
            (0.8, -0.6),
            (-0.6, -0.8),
        ):
            at = _nearest_free(room, middle, way)
            # The control stands 0.6 mm further in, where the drawing's ink or its clearance is.
            for told, where in ((beside, at), (nearer, tuple(a - 0.6 * w for a, w in zip(at, way, strict=True)))):
                uuid = _uuid(len(probes))
                told[uuid] = f"{kind} from {way}"
                probes.append(
                    f'(gr_text "H" (at {where[0]:.6f} {where[1]:.6f} 0) (layer "F.SilkS") (uuid "{uuid}") {FONT})'
                )
    # Probes of one drawing would report each other, so each way gets a board of its own.
    clean, controls = set[str](), set[str]()
    for way in range(8):
        picked = [p for n, p in enumerate(probes) if n // 2 % 8 == way]
        for shift, seen in ((0, clean), (1, controls)):
            board = _board(tmp_path / f"probe{way}{shift}.kicad_pcb", (*drawn, *picked[shift::2]), size)
            seen.update(_reported(board))
    assert sorted(name for uuid, name in beside.items() if uuid in clean) == []
    assert {name.partition(" from ")[0] for uuid, name in nearer.items() if uuid in controls} == set(kinds)


def test_labels_placed_among_texts_lines_openings_and_vias_bring_no_new_silk_warning(tmp_path: Path) -> None:
    def part(ref: str, x: float, y: float, number: int) -> str:
        return (
            f'(footprint "Lib:X" (layer "F.Cu") (at {x} {y}) (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS")'
            f' (uuid "{_uuid(number)}") {FONT}) (attr smd) (fp_rect (start -2 -1) (end 2 1) (stroke (width 0.05)'
            ' (type solid)) (layer "F.CrtYd")))'
        )

    def via(x: float, y: float, tenting: str) -> str:
        return f'(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") {tenting} (net ""))'

    opened = "(tenting (front no) (back no))"
    items = [
        *(part(f"R{n}", 10 + 12 * (n - 1), 10, n) for n in range(1, 5)),
        f'(gr_text "GND" (at 10 7.2 0) (layer "F.SilkS") {FONT})',
        f'(gr_line (start 17 8.2) (end 27 7) {STROKE} (layer "F.SilkS"))',
        f'(gr_circle (center 34 7.2) (end 34.8 7.2) {STROKE} (fill yes) (layer "F.Mask"))',
        *(via(46 + dx, 8, opened) for dx in (-1, 0, 1)),
        # Covered vias below every part and beside R4: no spot of R4 is free of a via, so it must tell them apart.
        *(via(x, y, "") for x, y in ((10, 11.8), (22, 11.8), (34, 11.8), (46, 11.8), (43.1, 10), (48.9, 10))),
    ]
    board = _board(tmp_path / "labels.kicad_pcb", items, (56, 20))
    data = place_board_labels(board).data
    assert isinstance(data, LabelsData)
    assert (data.placed, data.unchanged) == (4, [])
    assert _reported(board) == set()
