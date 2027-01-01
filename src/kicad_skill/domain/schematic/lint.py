"""Readability checks for a drawn sheet: what a reader trips over, not what KiCad refuses.

``problems()`` (in :mod:`.connectivity`) says whether a drawing matches the netlist; the checks
here say whether a person can read it. Each finding names its rule with a stable id, so a caller
can filter, count or waive by rule. Nothing here blocks writing a sheet.

The checks read a :class:`SheetGeometry`: the geometry of one sheet as it will appear on the page
(part outlines, pins, wires, labels, power symbols, the text of every shown field). The sheet
builds it (``Sheet.geometry()``), so these checks never see the builder's own types.

Text sizes come from KiCad's stroke font at 1.27 mm: each character advances a whole number of
1/21ths of the font size (measured with ``kicad-cli sch export svg`` on KiCad 10.0.8, see
tests/test_schematic_lint_kicad_oracle.py), and a text box spans the glyphs' ink plus the stroke.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import Enum
from itertools import combinations, pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.finding import Finding, Severity
from kicad_skill.domain.ground_names import is_ground_net
from kicad_skill.domain.schematic.geometry import Point, inside, key
from kicad_skill.domain.schematic.project_settings import LABEL_OFFSET_RATIO
from kicad_skill.domain.schematic.values import capacitance
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from kicad_skill.domain.schematic.netlist import Netlist

__all__ = [
    "DECOUPLING_DISTANCE",
    "FIELD_DISTANCE",
    "FRAME_MARGIN",
    "LABEL_LINE_SPACING",
    "POWER_CLEARANCE",
    "RULES",
    "Box",
    "FieldName",
    "FieldView",
    "Finding",
    "LabelView",
    "PartView",
    "PinLine",
    "PinView",
    "PortView",
    "PowerView",
    "Severity",
    "SheetBoxView",
    "SheetGeometry",
    "Stray",
    "box_gap",
    "cuts",
    "drawn_text",
    "field_box",
    "field_strays",
    "label_box",
    "lint_design",
    "lint_sheet",
    "near_bodies",
    "text_clash",
    "text_width",
]

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 on the sheet (y down)

# The rule ids, in the order findings are reported.
RULES = (
    "crowded-junction",
    "pin-needs-wire",
    "label-needs-wire",
    "label-on-stub",
    "label-spacing",
    "wire-through-body",
    "text-overlap",
    "field-distance",
    "power-orientation",
    "power-near-body",
    "text-not-level",
    "label-anchor",
    "decoupling-distance",
    "decoupling-order",
    "crossings",
    "flow-direction",
    "frame-margin",
    "net-name-case",
    "hierarchical-label-once",
)

# mm from a decoupling capacitor not wired to the pin it serves to that pin (10 grid steps)
DECOUPLING_DISTANCE = 12.7
# Lines a local label's text needs between its own line and the next one above: the text stands
# half its size off its wire (LABEL_OFFSET_RATIO), so on lines 2.54 mm apart it sits nearer the
# line above than its own and reads as that line's name.
LABEL_LINE_SPACING = 5.08
# mm a part's reference or value may stand from its own body (graphics, pins left out): four grid steps. The text
# Sheet sets beside a body stands at most 3.49 mm off it on pwm's sheets; past the pins of a part with pins on all
# four sides it stood 8.7 mm off.
FIELD_DISTANCE = 5.08
# mm a power symbol's or PWR_FLAG's graphic keeps from another part's body: two grid steps, equal to Layout's
# DEFAULT gap. A fixed reading rule: a Layout given a wider gap leaves more room, and the lint still asks this much.
POWER_CLEARANCE = 2.54
# mm the block frames keep from the page border above them and from the title block below them (readability rule
# 34): five grid steps. Measured on pwm-pump-controller's A4 pages (2026-12-14): the user rejected a page whose frame
# stood 0.7 mm below the border and 2.17 mm above the title block, and approved every page at 7.05 mm or more.
FRAME_MARGIN = 6.35

_FONT = 1.27
_UNIT = _FONT / 21  # KiCad's stroke font: every advance is a whole number of these
_STROKE = 0.1524  # the pen KiCad draws 1.27 mm schematic text with (kicad-cli SVG, round caps)
_EPS = 0.01  # touching is not overlapping
# Advance per character in font units, measured: kicad-cli SVG of "I" + c * 10 + "I" for every printable c.
_ADVANCE_UNITS = {
    8: "`",
    10: "!,.:;Iij'",
    11: "l",
    12: "ft^",
    13: "r",
    14: "()[\\]{}",
    15: "~",
    16: ' "*JTvy_',
    17: "Lksxz",
    18: "?AFVYce",
    19: "Eabdghnopqu",
    20: "0123456789SXZ|$",
    21: "#BCDGKPR",
    22: "/HNOQUw",
    24: "%MW",
    26: "&+-<=>",
    27: "@",
    28: "m",
}
_ADVANCE = {c: units for units, chars in _ADVANCE_UNITS.items() for c in chars}
_WIDEST = max(_ADVANCE.values())  # for a character not measured (non-ASCII: measured ones run up to 24)
_MARKUP = re.compile(r"[~^_]\{([^}]*)\}")  # overbar, superscript, subscript: only the inner text is drawn
_OVERBAR = "~{"
# Glyph ink around the baseline, measured: "$" reaches 0.19 mm above the cap height, "{" 0.49 mm below
# the baseline, and an overbar 0.36 mm above the cap height.
_ABOVE_BASELINE = _FONT + 0.19 + _STROKE / 2
_BELOW_BASELINE = 0.49 + _STROKE / 2
_OVERBAR_RISE = 0.17  # how much higher an overbar reaches than the tallest glyph
_SIDE = _STROKE / 2 + 0.12  # beyond the advance at either end: a closing "_" overhangs its advance by 0.11
_CENTRED_BASELINE = 0.58  # a vertically centred line's baseline lies this far below its anchor
# Label text stands off its anchor by the project's label offset ratio times the text size: at
# KiCad's default ratio 0.15 a local label's baseline was measured 0.513 mm above its wire and a
# hierarchical label's text 1.6 mm past its anchor; every sheet the builder writes carries
# LABEL_OFFSET_RATIO in its project file, which moves both by the difference.
_KICAD_DEFAULT_OFFSET = 0.15
_OFFSET_SHIFT = (LABEL_OFFSET_RATIO - _KICAD_DEFAULT_OFFSET) * _FONT
_LABEL_RISE = 0.513 + _OFFSET_SHIFT  # a local label's baseline sits this far above its anchor (the wire)
_LABEL_INSET = 0.25  # its text starts this far from the anchor
_HIER_INSET = 1.6 + _OFFSET_SHIFT  # a hierarchical label's text starts after its arrow shape and the gap
_MAX_ARMS = 4  # wires and pins one point may join: a cross with its dot still reads, a fifth does not
_TWO_PINS = 2
_TWO_WIRES = 2  # under a label or power symbol, which connects too, two wires make a junction
_IC = re.compile(r"U\d")  # reference prefix of an integrated circuit
_CAPACITOR = re.compile(r"C\d")


@dataclass(frozen=True)
class PinLine:
    """A pin's line on the sheet, from its connection point to where it meets the body, both on the grid.

    A pin of length 0 has no line, only its connection point: it is not :attr:`drawn`, and nothing lies over it.
    The drawer, a review's text and flag moves and the lint all judge a pin's line through this one record.

    Attributes:
        tip: the connection point, where a wire ends.
        base: the inner end, where the line meets the body.
    """

    tip: Point
    base: Point

    @property
    def drawn(self) -> bool:
        """True when the pin has a line: its two ends differ."""
        return self.tip != self.base

    def under(self, box: Box) -> bool:
        """True when the pin's line runs into ``box`` (along its edge does not); never for a pin of length 0."""
        return self.drawn and cuts(self.tip, self.base, box)


@dataclass(frozen=True)
class PinView:
    """A placed pin: connection point, inner end of its line, electrical type and netlist net."""

    ref: str
    number: str
    at: Point
    end: Point
    kind: str
    net: str | None

    @property
    def line(self) -> PinLine:
        """The pin's line, its ends on the grid."""
        return PinLine(key(self.at), key(self.end))


@dataclass(frozen=True)
class FieldView:
    """A shown text field: its text, anchor and horizontal justify (``left``, ``right`` or ``""`` centred).

    The text reads level and is centred vertically on the anchor, as ``Sheet`` writes every field.
    """

    text: str
    at: Point
    justify: str


class FieldName(str, Enum):
    """Which of a part's shown texts: its reference or its value."""

    REFERENCE = "reference"
    VALUE = "value"


@dataclass(frozen=True)
class PartView:
    """One placed unit: its body outline (pins left out), its pins and its shown fields.

    Attributes:
        fields: the shown texts, the reference first and the value second; :meth:`field` reads one by name.
    """

    ref: str
    unit: int
    outline: Box | None
    pins: tuple[PinView, ...]
    fields: tuple[FieldView, ...]
    value: str = ""

    def field(self, name: FieldName) -> FieldView:
        """The shown text ``name`` names."""
        return self.fields[0] if name == FieldName.REFERENCE else self.fields[1]


@dataclass(frozen=True)
class LabelView:
    """A local or hierarchical label: name, anchor and rotation (text runs right, up, left, down)."""

    name: str
    at: Point
    rotation: int
    hierarchical: bool


@dataclass(frozen=True)
class PowerView:
    """A power symbol or power flag: name, connection point, rotation, graphic outline and value text.

    Attributes:
        points_down: its graphic lies below its connection point at rotation 0 (a ground symbol).
        flag: a ``PWR_FLAG``, which names no net and may sit at any rotation.
    """

    name: str
    at: Point
    rotation: int
    outline: Box | None
    value: FieldView
    points_down: bool
    flag: bool = False


@dataclass(frozen=True)
class PortView:
    """A sheet pin of a sheet symbol drawn on this sheet."""

    name: str
    at: Point


@dataclass(frozen=True)
class SheetBoxView:
    """The box of a sheet symbol drawn on this sheet."""

    name: str
    box: Box


@dataclass(frozen=True)
class SheetGeometry:
    """One sheet as it will appear on the page."""

    parts: tuple[PartView, ...] = ()
    wires: tuple[tuple[Point, Point], ...] = ()
    labels: tuple[LabelView, ...] = ()
    powers: tuple[PowerView, ...] = ()
    ports: tuple[PortView, ...] = ()
    sheets: tuple[SheetBoxView, ...] = ()
    frames: tuple[Box, ...] = ()
    page: Box | None = None


def _pos(p: Point) -> str:
    return f"({number(p[0])}, {number(p[1])})"


# --- text extents ---------------------------------------------------------------------------


def drawn_text(text: str) -> str:
    """The characters KiCad draws for ``text``: the markup of an overbar, superscript or subscript taken off.

    Example:
        >>> drawn_text("~{RST}_{2}")
        'RST2'
    """
    return _MARKUP.sub(r"\1", text)


def text_width(text: str) -> float:
    """The advance width in mm of ``text`` in KiCad's stroke font at 1.27 mm (markup braces not drawn).

    Example:
        >>> round(text_width("10k"), 4)
        3.4471
    """
    return sum(_ADVANCE.get(c, _WIDEST) for c in drawn_text(text)) * _UNIT


def _span(start: float, width: float) -> tuple[float, float]:
    return start - _SIDE, start + width + _SIDE


def field_box(field: FieldView) -> Box:
    """The box a level field's glyphs fill, centred vertically on its anchor.

    Example:
        >>> [round(v, 2) for v in field_box(FieldView("R1", (10.0, 10.0), "left"))]
        [9.8, 9.04, 12.68, 11.15]
    """
    width = text_width(field.text)
    start = {"left": field.at[0], "right": field.at[0] - width}.get(field.justify, field.at[0] - width / 2)
    x0, x1 = _span(start, width)
    baseline = field.at[1] + _CENTRED_BASELINE
    return x0, baseline - _above(field.text), x1, baseline + _BELOW_BASELINE


def _above(text: str) -> float:
    return _ABOVE_BASELINE + (_OVERBAR_RISE if _OVERBAR in text else 0.0)


def label_box(label: LabelView) -> Box:
    """The box a label's text (and a hierarchical label's arrow) fills, whatever its rotation.

    A local label's text sits above its wire (left of it when vertical); a hierarchical label's
    text is centred on its anchor line and starts after the arrow.
    """
    length = (_HIER_INSET if label.hierarchical else _LABEL_INSET) + text_width(label.name) + _SIDE
    baseline = _CENTRED_BASELINE if label.hierarchical else -_LABEL_RISE
    across = (baseline - _above(label.name), baseline + _BELOW_BASELINE)  # offsets across the reading direction
    return _turned(label.at, label.rotation, length, across)


def _turned(at: Point, rotation: int, length: float, across: tuple[float, float]) -> Box:
    """A box running ``length`` from ``at`` in the reading direction, ``across`` offsets beside it."""
    x, y = at
    lo, hi = across
    boxes = {
        0: (x, y + lo, x + length, y + hi),
        90: (x + lo, y - length, x + hi, y),
        180: (x - length, y + lo, x, y + hi),
        270: (x + lo, y, x + hi, y + length),
    }
    return boxes[rotation % 360]


# --- geometry -------------------------------------------------------------------------------


def _overlap(a: Box, b: Box) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > _EPS and min(a[3], b[3]) - max(a[1], b[1]) > _EPS


def _segment_box(a: Point, b: Point) -> Box:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])


def cuts(a: Point, b: Point, box: Box) -> bool:
    """True when the straight segment a-b enters the inside of ``box`` (running along its edge does not)."""
    x0, y0, x1, y1 = _segment_box(a, b)
    bx0, by0, bx1, by1 = box
    if x0 == x1:
        return bx0 + _EPS < x0 < bx1 - _EPS and min(y1, by1) - max(y0, by0) > _EPS
    if y0 == y1:
        return by0 + _EPS < y0 < by1 - _EPS and min(x1, bx1) - max(x0, bx0) > _EPS
    return _overlap((x0, y0, x1, y1), box)


def _crossing(w: tuple[Point, Point], v: tuple[Point, Point]) -> Point | None:
    """Where a horizontal and a vertical segment cross with the point inside both; None otherwise."""
    (a, b), (c, d) = w, v
    if a[1] == b[1] and c[0] == d[0]:
        p = key((c[0], a[1]))
    elif a[0] == b[0] and c[1] == d[1]:
        p = key((a[0], c[1]))
    else:
        return None
    return p if inside(p, a, b) and inside(p, c, d) else None


def _meets(wire: tuple[Point, Point], a: Point, b: Point) -> Point | None:
    """A point the segment ``a``-``b`` shares with ``wire``, other than at ``a``; None when none."""
    lo, hi = _segment_box(a, b)[:2], _segment_box(a, b)[2:]
    wlo, whi = _segment_box(*wire)[:2], _segment_box(*wire)[2:]
    x0, x1 = max(lo[0], wlo[0]), min(hi[0], whi[0])
    y0, y1 = max(lo[1], wlo[1]), min(hi[1], whi[1])
    if x0 > x1 + 1e-9 or y0 > y1 + 1e-9:
        return None
    shared = [key((x0, y0)), key((x1, y1))]
    others = [p for p in shared if p != key(a)]
    return others[0] if others else None


# --- sheet rules ----------------------------------------------------------------------------


def _all_pins(layout: SheetGeometry) -> Iterator[PinView]:
    return (pin for part in layout.parts for pin in part.pins)


def _wire_arms(layout: SheetGeometry, points: Iterable[Point]) -> Counter[Point]:
    """How many wire arms meet at each of ``points``: one per wire end there, two per wire passing through."""
    ends = Counter(key(p) for wire in layout.wires for p in wire)
    return Counter({key(p): ends[key(p)] + 2 * sum(inside(key(p), a, b) for a, b in layout.wires) for p in points})


def _symbols(layout: SheetGeometry) -> list[PowerView]:
    """The power symbols that name a net; a ``PWR_FLAG`` names none and is no part of the drawing's flow."""
    return [power for power in layout.powers if not power.flag]


def _crowded(layout: SheetGeometry) -> list[Finding]:
    """More than four connections at one point: a reader cannot tell which line goes where."""
    points = {key(p) for wire in layout.wires for p in wire}
    connections = _wire_arms(layout, points)
    for item in (*_all_pins(layout), *_symbols(layout)):
        if key(item.at) in connections:
            connections[key(item.at)] += 1
    return [
        Finding(
            "crowded-junction",
            "error",
            f"{n} wires and pins meet at {_pos(p)}; at most four meet at one point, so split it into two junctions",
            p,
        )
        for p, n in sorted(connections.items())
        if n > _MAX_ARMS
    ]


def _pin_needs_wire(layout: SheetGeometry) -> list[Finding]:
    """A pin on another part's pin, or a pin two or more wires leave: the branch belongs on a wire."""
    by_point: defaultdict[Point, list[PinView]] = defaultdict(list)
    for pin in _all_pins(layout):
        by_point[key(pin.at)].append(pin)
    ends = Counter(key(p) for wire in layout.wires for p in wire)
    found: list[Finding] = []
    for p, pins in sorted(by_point.items()):
        names = ", ".join(sorted({f"{pin.ref}.{pin.number}" for pin in pins}))
        if len({pin.ref for pin in pins}) > 1:
            message = f"pins {names} touch at {_pos(p)}; lead a wire out of each and join them on the wire"
            found.append(Finding("pin-needs-wire", "warning", message, p))
        elif ends[p] > 1:
            message = f"{ends[p]} wires leave pin {names} at {_pos(p)}; lead one wire out and branch on it, with a dot"
            found.append(Finding("pin-needs-wire", "warning", message, p))
    return found


def _label_needs_wire(layout: SheetGeometry) -> list[Finding]:
    """A label or power symbol on a pin or where two or more wires meet, not at the free end of its own wire.

    A label or power symbol is a connection of its own (to the rest of its net), so where two
    wires meet under it the reader sees a junction: on a bend, on a tee, or on a line between parts.
    """
    pins = {key(pin.at) for pin in _all_pins(layout)}
    items = [(f"label {lab.name}", lab.at) for lab in layout.labels]
    items += [(f"power symbol {power.name}", power.at) for power in _symbols(layout)]
    items += [("power flag", power.at) for power in layout.powers if power.flag]
    arms = _wire_arms(layout, (at for _, at in items))
    ends = Counter(key(p) for wire in layout.wires for p in wire)
    found: list[Finding] = []
    for name, at in items:
        p = key(at)
        if p not in pins and ends[p] == 0:
            continue  # on the middle of a wire, or on nothing: label-anchor and problems() say so
        if p in pins:
            where = "on a pin"
        elif arms[p] >= _TWO_WIRES:
            where = f"where {arms[p]} wires meet"
        else:
            continue
        message = f"{name} at {_pos(p)} sits {where}; put it at the free end of its own wire"
        found.append(Finding("label-needs-wire", "warning", message, p))
    return found


def _label_on_stub(layout: SheetGeometry) -> list[Finding]:
    """A local label at the free end of a stub whose other end joins a line: the name belongs on the line.

    The stub reads as a branch to a part that is not there. A stub from a pin (a header pin
    joined only by its name) and a hierarchical label's stub are not reported.
    """
    pins = {key(pin.at) for pin in _all_pins(layout)}
    ends = Counter(key(p) for wire in layout.wires for p in wire)
    found: list[Finding] = []
    for lab in layout.labels:
        p = key(lab.at)
        if lab.hierarchical or p in pins or ends[p] != 1:
            continue
        a, b = next(w for w in layout.wires if p in (key(w[0]), key(w[1])))
        other = key(b) if key(a) == p else key(a)
        if other in pins or _wire_arms(layout, [other])[other] < _TWO_WIRES + 1:
            continue
        message = (
            f"label {lab.name} at {_pos(p)} stands on a stub off a line; put it on the line itself, "
            "on the middle of a horizontal wire, and drop the stub"
        )
        found.append(Finding("label-on-stub", "warning", message, p))
    return found


def _level_lines(layout: SheetGeometry) -> list[tuple[float, float, float, str]]:
    """Every horizontal line a reader sees: level wires and level labels, as (y, x0, x1, what)."""
    lines = [(a[1], min(a[0], b[0]), max(a[0], b[0]), "a wire") for a, b in layout.wires if a[1] == b[1]]
    for lab in layout.labels:
        if lab.rotation % 180 == 0:
            x0, _, x1, _ = label_box(lab)
            lines.append((lab.at[1], x0, x1, f"label {lab.name}"))
    return lines


def _label_spacing(layout: SheetGeometry) -> list[Finding]:
    """A local label with another line less than :data:`LABEL_LINE_SPACING` above its own, over its text.

    Its text rises toward that line and reads as its name: stacked header pins 2.54 mm apart,
    each joined only by its label, are the common case. A line below the label, beside its
    text, or its own line is not reported.
    """
    lines = _level_lines(layout)
    found: list[Finding] = []
    for lab in layout.labels:
        if lab.hierarchical or lab.rotation % 180:
            continue
        x0, _, x1, _ = label_box(lab)
        y = lab.at[1]
        above = sorted(
            (y - ly, what)
            for ly, lx0, lx1, what in lines
            if _EPS < y - ly < LABEL_LINE_SPACING - _EPS and min(x1, lx1) - max(x0, lx0) > _EPS
        )
        if not above:
            continue
        gap, what = above[0]
        message = (
            f"label {lab.name} at {_pos(lab.at)}: {what} runs {number(gap)} mm above its line, over its text, "
            f"so the name reads as that line's; keep stacked lines at least {number(LABEL_LINE_SPACING)} mm apart "
            "(lead header pins out to lines that far apart)"
        )
        found.append(Finding("label-spacing", "warning", message, lab.at))
    return found


def _leads_out(part: PartView, a: Point, b: Point) -> bool:
    """True when the wire a-b starts at a pin of ``part`` and runs straight on, away from the pin's line.

    The outline is the box around all of a symbol's graphics, so graphics beside a pin (an LED's
    light arrows) can reach past the pin's end; the wire continuing that pin runs beside them,
    not through the body.
    """
    for pin in part.pins:
        for start, far in ((a, b), (b, a)):
            if key(start) != key(pin.at) or key(pin.end) == key(pin.at):
                continue
            out = (pin.at[0] - pin.end[0], pin.at[1] - pin.end[1])
            run = (far[0] - start[0], far[1] - start[1])
            if out[0] * run[1] == out[1] * run[0] and out[0] * run[0] + out[1] * run[1] > 0:
                return True
    return False


def _through_body(layout: SheetGeometry) -> list[Finding]:
    found: list[Finding] = []
    for part in layout.parts:
        for a, b in layout.wires:
            if part.outline is not None and cuts(a, b, part.outline) and not _leads_out(part, a, b):
                where = key(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
                message = f"the wire {_pos(a)}-{_pos(b)} runs through the body of {part.ref}"
                found.append(Finding("wire-through-body", "error", message, where))
        found += _over_pins(part, layout.wires)
    for sheet in layout.sheets:
        for a, b in layout.wires:
            if cuts(a, b, sheet.box):
                where = key(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
                message = f"the wire {_pos(a)}-{_pos(b)} runs through the sheet symbol {sheet.name}"
                found.append(Finding("wire-through-body", "error", message, where))
    return found


def _over_pins(part: PartView, wires: Sequence[tuple[Point, Point]]) -> list[Finding]:
    """A wire that touches a pin's line anywhere but its connection point runs over the pin."""
    found: list[Finding] = []
    for pin in part.pins:
        if not pin.line.drawn:
            continue
        for wire in wires:
            p = _meets(wire, pin.at, pin.end)
            if p is not None:
                message = f"the wire {_pos(wire[0])}-{_pos(wire[1])} runs over pin {pin.ref}.{pin.number}"
                found.append(Finding("wire-through-body", "error", message, p))
    return found


@dataclass(frozen=True)
class _Text:
    owner: str  # the part or power symbol the text belongs to, so its own body is not an obstacle
    what: str
    box: Box
    at: Point


def _power_owner(power: PowerView) -> str:
    return f"{power.name}@{_pos(power.at)}"


def _texts(layout: SheetGeometry) -> list[_Text]:
    texts = [
        _Text(part.ref, f"{part.ref} {f.text!r}", field_box(f), f.at) for part in layout.parts for f in part.fields
    ]
    texts += [_Text(_power_owner(p), f"{p.name} symbol text", field_box(p.value), p.value.at) for p in layout.powers]
    return texts


def _boxes(layout: SheetGeometry) -> list[tuple[str, str, Box]]:
    """Every body, power symbol and label a field must keep clear of: (owner, description, box).

    A part's body has no owner, so its own reference and value must keep clear of it too; a power symbol's value
    belongs beside its own graphic.
    """
    boxes = [("", f"the body of {part.ref}", part.outline) for part in layout.parts if part.outline is not None]
    boxes += [(_power_owner(p), f"the {p.name} symbol", p.outline) for p in layout.powers if p.outline is not None]
    boxes += [("", f"label {lab.name}", label_box(lab)) for lab in layout.labels]
    return boxes


def _text_overlap(layout: SheetGeometry) -> list[Finding]:
    texts = _texts(layout)
    found = [
        Finding("text-overlap", "warning", f"{t.what} overlaps {u.what}", t.at)
        for t, u in combinations(texts, 2)
        if _overlap(t.box, u.box)
    ]
    boxes = _boxes(layout)
    for t in texts:
        found += [
            Finding("text-overlap", "warning", f"{t.what} overlaps {what}", t.at)
            for owner, what, box in boxes
            if owner != t.owner and _overlap(t.box, box)
        ]
        found += [
            Finding("text-overlap", "warning", f"{t.what} overlaps the wire {_pos(a)}-{_pos(b)}", t.at)
            for a, b in layout.wires
            if cuts(a, b, t.box)
        ]
    return found + _wires_through_labels(layout)


def _mm(distance: float) -> str:
    """A measured distance as a message shows it: to 0.01 mm."""
    return number(round(distance, 2))


def box_gap(a: Box, b: Box) -> float:
    """The shortest distance between two boxes; 0 when they touch or overlap."""
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


@dataclass(frozen=True)
class Stray:
    """A shown field standing away from its part: the field, the sentence saying how, and the parts it names."""

    field: FieldView
    message: str
    items: tuple[str, ...]


def field_strays(part: PartView, others: Iterable[PartView]) -> list[Stray]:
    """How each of ``part``'s shown fields strays from its body, one per field that does.

    A field strays when its text stands more than :data:`FIELD_DISTANCE` from the part's own body, or nearer
    another part's body than its own: either way a reader matches it to the wrong part, or looks for
    it. A part drawing no graphics (``outline`` ``None``) has no body to measure from and gives none.
    """
    if part.outline is None:
        return []
    bodies = [(other.ref, other.outline) for other in others if other.ref != part.ref and other.outline is not None]
    strays: list[Stray] = []
    for field in part.fields:
        box = field_box(field)
        own = box_gap(box, part.outline)
        near = min(((box_gap(box, body), ref) for ref, body in bodies), default=None)
        text = f"{part.ref} text {field.text!r} at {_pos(field.at)}"
        if near is not None and near[0] < own - _EPS:
            message = (
                f"{text} stands nearer the body of {near[1]} ({_mm(near[0])} mm) than its own "
                f"({_mm(own)} mm); move it next to {part.ref}"
            )
            strays.append(Stray(field, message, (part.ref, near[1])))
        elif own > FIELD_DISTANCE + _EPS:
            keep = f"keep it within {number(FIELD_DISTANCE)} mm, beside the body"
            message = f"{text} stands {_mm(own)} mm from its body; {keep}"
            strays.append(Stray(field, message, (part.ref,)))
    return strays


def _field_distance(layout: SheetGeometry) -> list[Finding]:
    """A reference or value far from its own part, or nearer another part's body than its own."""
    return [
        Finding("field-distance", "warning", stray.message, stray.field.at, stray.items)
        for part in layout.parts
        for stray in field_strays(part, layout.parts)
    ]


def near_bodies(power: PowerView, parts: Iterable[PartView]) -> list[Finding]:
    """Each part body ``power``'s graphic stands closer than :data:`POWER_CLEARANCE` to, as a finding.

    A symbol sitting on a pin of a part is not counted against that part's body: ``label-needs-wire`` reports it
    already (a symbol on a pin, not on a wire of its own), so one defect weighs once in the lint's count.
    """
    if power.outline is None:
        return []
    name = "power flag" if power.flag else f"power symbol {power.name}"
    at = key(power.at)
    found: list[Finding] = []
    for part in parts:
        if part.outline is None or any(key(pin.at) == at for pin in part.pins):
            continue
        gap = box_gap(power.outline, part.outline)
        if gap < POWER_CLEARANCE - _EPS:
            message = (
                f"{name} at {_pos(power.at)} stands {_mm(gap)} mm from the body of {part.ref}; "
                f"keep {number(POWER_CLEARANCE)} mm clear, so it does not read as that part's"
            )
            found.append(Finding("power-near-body", "warning", message, power.at, (part.ref,)))
    return found


def _power_near_body(layout: SheetGeometry) -> list[Finding]:
    """A power symbol or ``PWR_FLAG`` whose graphic stands closer than :data:`POWER_CLEARANCE` to a part's body."""
    return [finding for power in layout.powers for finding in near_bodies(power, layout.parts)]


def text_clash(layout: SheetGeometry, owner: str, field: FieldView) -> str | None:
    """What the shown text ``field`` of part ``owner`` lies over, as ``text-overlap`` says it; None when it is clear.

    The same obstacles the lint looks at: other text, a part's body (``owner``'s own too: a body has no owner, so
    its own reference and value keep clear of it), a power symbol, a label and a wire.
    """
    box = field_box(field)
    what = f"{owner} {field.text!r}"
    for text in _texts(layout):
        if (text.owner, text.at, text.what) != (owner, field.at, what) and _overlap(box, text.box):
            return f"{what} overlaps {text.what}"
    for other, description, obstacle in _boxes(layout):
        if other != owner and _overlap(box, obstacle):
            return f"{what} overlaps {description}"
    for a, b in layout.wires:
        if cuts(a, b, box):
            return f"{what} overlaps the wire {_pos(a)}-{_pos(b)}"
    return None


def _wires_through_labels(layout: SheetGeometry) -> list[Finding]:
    """A wire running through a label's text, other than the label's own line.

    A wire through a name reads as one of its letters, or splits a column of header labels
    into fragments. The label's own line (the wire it names, collinear with its anchor in the
    reading direction) runs under or beside its text by design and is not reported; a stub
    that ends at the anchor touches only the box's edge.
    """
    found: list[Finding] = []
    for lab in layout.labels:
        box = label_box(lab)
        found += [
            Finding("text-overlap", "warning", f"label {lab.name} overlaps the wire {_pos(a)}-{_pos(b)}", lab.at)
            for a, b in layout.wires
            if not _own_line(lab, a, b) and cuts(a, b, box)
        ]
    return found


def _own_line(label: LabelView, a: Point, b: Point) -> bool:
    """True when the segment a-b lies on the line through the label's anchor in its reading direction."""
    axis = 1 if label.rotation % 180 == 0 else 0  # level text: same y; upright text: same x
    return abs(a[axis] - label.at[axis]) < _EPS and abs(b[axis] - label.at[axis]) < _EPS


def _power_orientation(layout: SheetGeometry) -> list[Finding]:
    found: list[Finding] = []
    for power in layout.powers:
        if power.flag or power.rotation % 360 == 0:
            continue
        ground = power.points_down or is_ground_net(power.name)
        kind, way = ("ground", "down") if ground else ("supply", "up")
        message = (
            f"{kind} symbol {power.name} at {_pos(power.at)} is turned {power.rotation}; "
            f"draw it at rotation 0, pointing {way}"
        )
        found.append(Finding("power-orientation", "warning", message, power.at))
    return found


def _text_level(layout: SheetGeometry) -> list[Finding]:
    return [
        Finding(
            "text-not-level",
            "warning",
            f"{'hierarchical ' if lab.hierarchical else ''}label {lab.name} at {_pos(lab.at)} reads vertically "
            f"(rotation {lab.rotation}); turn it to 0 or 180",
            lab.at,
        )
        for lab in layout.labels
        if lab.rotation % 180 != 0
    ]


def _on_horizontal_run(layout: SheetGeometry, p: Point) -> bool:
    """True when ``p`` lies inside a horizontal wire, away from its ends."""
    return any(key(a)[1] == key(b)[1] == p[1] and inside(p, a, b) for a, b in layout.wires)


def _label_anchor(layout: SheetGeometry) -> list[Finding]:
    """A label on the middle of a wire where a reader looks for it at a wire end or a pin.

    A local label on the middle of a horizontal wire is the name of that line and reads like
    one, its text above the line: it is not reported. A hierarchical label's flag, and level
    text from a vertical wire, read as a branch there.
    """
    ends = {key(p) for wire in layout.wires for p in wire}
    ends |= {key(pin.at) for pin in _all_pins(layout)} | {key(port.at) for port in layout.ports}
    found: list[Finding] = []
    for lab in layout.labels:
        p = key(lab.at)
        if not lab.hierarchical and _on_horizontal_run(layout, p):
            continue
        if p not in ends and any(inside(p, a, b) for a, b in layout.wires):
            message = f"label {lab.name} at {_pos(p)} sits on the middle of a wire; put it on a wire end"
            found.append(Finding("label-anchor", "warning", message, p))
    return found


def _supply_pins(layout: SheetGeometry) -> dict[str, list[PinView]]:
    """The pins a decoupling capacitor serves on this sheet, by net.

    The supply pins of the ICs (references ``U<n>``), and every power output: a regulator's
    output capacitors serve its OUT pin.
    """
    pins: dict[str, list[PinView]] = defaultdict(list)
    for pin in _all_pins(layout):
        if pin.net is None or is_ground_net(pin.net):
            continue
        if (_IC.match(pin.ref) and pin.kind == "power_in") or pin.kind == "power_out":
            pins[pin.net].append(pin)
    return pins


def _wire_links(layout: SheetGeometry) -> dict[Point, set[Point]]:
    """Which points the wires join directly: wire ends and pin connection points, along each wire."""
    points = {key(p) for wire in layout.wires for p in wire} | {key(pin.at) for pin in _all_pins(layout)}
    links: dict[Point, set[Point]] = defaultdict(set)
    for a, b in layout.wires:
        stops = sorted({key(a), key(b), *(p for p in points if inside(p, a, b))})
        for p, q in pairwise(stops):
            links[p].add(q)
            links[q].add(p)
    return links


def _wired(links: dict[Point, set[Point]], start: Point, targets: set[Point]) -> bool:
    """True when the wires lead from ``start`` to one of ``targets``."""
    seen, todo = {key(start)}, [key(start)]
    while todo:
        p = todo.pop()
        if p in targets:
            return True
        fresh = links.get(p, set()) - seen
        seen |= fresh
        todo += fresh
    return False


def _decoupling_side(part: PartView) -> PinView | None:
    """The supply-side pin of a capacitor with one pin on a ground net and the other on another net."""
    if not _CAPACITOR.match(part.ref) or len(part.pins) != _TWO_PINS:
        return None
    nets = [pin.net for pin in part.pins]
    if None in nets or sum(is_ground_net(n or "") for n in nets) != 1:
        return None
    return next(pin for pin in part.pins if not is_ground_net(pin.net or ""))


def _decoupling(layout: SheetGeometry, limit: float) -> list[Finding]:
    """A capacitor neither wired to a pin it serves nor within ``limit`` of one; info when none is on the sheet.

    Wired, the reader follows the wire to the pin whatever its length (a row of capacitors beside
    the pin, or capacitors hung on a regulator's input line); only a capacitor reached through a
    label or a power symbol is judged by its distance.
    """
    supplies = _supply_pins(layout)
    links = _wire_links(layout)
    rails = {p.name for p in layout.powers if not p.flag}
    found: list[Finding] = []
    for part in layout.parts:
        pin = _decoupling_side(part)
        if pin is None or pin.net is None:
            continue
        if pin.net in supplies:
            if not _wired(links, pin.at, {key(s.at) for s in supplies[pin.net]}):
                found += _too_far(part.ref, pin, supplies[pin.net], limit)
        elif pin.net in rails or pin.net.startswith("+"):
            message = (
                f"{part.ref} sits between {pin.net} and ground, but no IC supply pin or power output on "
                f"{pin.net} is on this sheet"
            )
            found.append(Finding("decoupling-distance", "info", message, pin.at))
    return found


def _too_far(ref: str, pin: PinView, supplies: list[PinView], limit: float) -> list[Finding]:
    """A finding when the capacitor pin ``pin`` sits farther than ``limit`` from every supply pin of its net."""
    at = pin.at
    nearest = min(supplies, key=lambda s: math.dist(s.at, at))
    distance = math.dist(nearest.at, at)
    if distance <= limit + _EPS:
        return []
    message = (
        f"{ref} decouples {pin.net} {number(round(distance, 2))} mm from the nearest supply pin "
        f"{nearest.ref}.{nearest.number}; wire it to the pin or keep it within {number(limit)} mm"
    )
    return [Finding("decoupling-distance", "warning", message, at)]


def _decoupling_order(layout: SheetGeometry) -> list[Finding]:
    """A capacitor nearer the pin it serves than a smaller one serving the same pin.

    The smallest capacitor filters the highest frequencies and needs the shortest connection,
    so the drawing puts it nearest the pin; a bulk capacitor in that place tells the layout the
    wrong thing. Each capacitor serves the supply pin or power output on its net nearest to it.
    """
    supplies = _supply_pins(layout)
    served: dict[PinView, list[tuple[float, PartView, PinView]]] = defaultdict(list)
    for part in layout.parts:
        pin = _decoupling_side(part)
        if pin is None or pin.net not in supplies:
            continue
        at = pin.at
        nearest = min(supplies[pin.net], key=lambda s: math.dist(s.at, at))
        served[nearest].append((math.dist(nearest.at, at), part, pin))
    found: list[Finding] = []
    for target, caps in served.items():
        found += _out_of_order(target, sorted(caps, key=lambda c: c[0]))
    return found


def _out_of_order(target: PinView, caps: list[tuple[float, PartView, PinView]]) -> list[Finding]:
    """For each capacitor, the smallest one farther out than it, if that one is smaller."""
    found: list[Finding] = []
    for i, (_, part, pin) in enumerate(caps):
        size = capacitance(part.value)
        farther = [(capacitance(p.value), p) for _, p, _ in caps[i + 1 :]]
        smaller = [(f, p) for f, p in farther if f is not None and size is not None and f < size]
        if not smaller:
            continue
        _, small = min(smaller, key=lambda s: s[0])
        message = (
            f"{part.ref} ({part.value}) sits nearer {target.ref}.{target.number} than {small.ref} ({small.value}); "
            "draw the smallest capacitor nearest the pin it serves"
        )
        found.append(Finding("decoupling-order", "warning", message, pin.at))
    return found


def _crossings(layout: SheetGeometry) -> list[Finding]:
    points = sorted({p for w, v in combinations(layout.wires, 2) if (p := _crossing(w, v)) is not None})
    return [
        Finding("crossings", "info", f"wires cross at {_pos(p)} (crossing {i} of {len(points)} on this sheet)", p)
        for i, p in enumerate(points, start=1)
    ]


def _flow(layout: SheetGeometry) -> list[Finding]:
    by_net: dict[str, list[PinView]] = defaultdict(list)
    for pin in _all_pins(layout):
        if pin.net is not None and pin.kind in ("input", "output"):
            by_net[pin.net].append(pin)
    found: list[Finding] = []
    for net, pins in sorted(by_net.items()):
        for out in (p for p in pins if p.kind == "output"):
            found += [
                Finding(
                    "flow-direction",
                    "info",
                    f"{out.ref}.{out.number} (output) drives {sink.ref}.{sink.number} (input) on {net} from its right",
                    out.at,
                )
                for sink in pins
                if sink.kind == "input" and sink.ref != out.ref and out.at[0] > sink.at[0] + _EPS
            ]
    return found


def _frame_margin(layout: SheetGeometry) -> list[Finding]:
    """The block frames' margin above (to the page border) and below (to the title block), when under the rule's."""
    if not layout.frames or layout.page is None:
        return []
    left, top, right, bottom = layout.page
    x = (left + right) / 2
    y0 = min(f[1] for f in layout.frames)
    y1 = max(f[3] for f in layout.frames)
    sides = (
        (y0 - top, "above the frames, to the page border", (x, y0)),
        (bottom - y1, "below the frames, to the title block", (x, y1)),
    )
    return [
        Finding(
            "frame-margin",
            "warning",
            f"{number(round(gap, 2))} mm {where}, under {number(FRAME_MARGIN)} mm: the block reads as squeezed onto"
            " the page; close the gaps inside the block, or move part of it to a sheet of its own",
            at,
        )
        for gap, where, at in sides
        if gap < FRAME_MARGIN - _EPS
    ]


def lint_sheet(layout: SheetGeometry, *, decoupling_distance: float = DECOUPLING_DISTANCE) -> list[Finding]:
    """Every readability finding of one sheet, by rule in the order of :data:`RULES`.

    The names rules (``net-name-case``, and a hierarchical label used once) look at the whole
    design; :func:`lint_design` runs them.

    Args:
        layout: the sheet as it will appear on the page (``Sheet.geometry()``).
        decoupling_distance: how far, in mm, a decoupling capacitor not wired to the pin it
            serves (an IC supply pin or a power output on its net on this sheet) may sit from it.
    """
    return [
        *_crowded(layout),
        *_pin_needs_wire(layout),
        *_label_needs_wire(layout),
        *_label_on_stub(layout),
        *_label_spacing(layout),
        *_through_body(layout),
        *_text_overlap(layout),
        *_field_distance(layout),
        *_power_orientation(layout),
        *_power_near_body(layout),
        *_text_level(layout),
        *_label_anchor(layout),
        *_decoupling(layout, decoupling_distance),
        *_decoupling_order(layout),
        *_crossings(layout),
        *_flow(layout),
        *_frame_margin(layout),
    ]


# --- design rules ---------------------------------------------------------------------------


def _names(netlist: Netlist, layouts: Iterable[SheetGeometry]) -> set[str]:
    names = set(netlist.nets)
    for layout in layouts:
        names |= {lab.name for lab in layout.labels} | {p.name for p in layout.powers if not p.flag}
    return names


def _case_clashes(names: set[str]) -> list[Finding]:
    folded: dict[str, set[str]] = defaultdict(set)
    for name in names:
        folded[name.casefold()].add(name)
    return [
        Finding("net-name-case", "error", f"net names {' and '.join(sorted(group))} differ only by case")
        for _, group in sorted(folded.items())
        if len(group) > 1
    ]


def _used_once(layouts: Sequence[SheetGeometry]) -> list[Finding]:
    uses: Counter[str] = Counter()
    for layout in layouts:
        uses.update(lab.name for lab in layout.labels)
        uses.update(port.name for port in layout.ports)
    return [
        Finding(
            "hierarchical-label-once",
            "warning",
            f"hierarchical label {lab.name} at {_pos(lab.at)} is the only use of its name in the design; "
            "it leads to no sheet pin and no other label",
            lab.at,
        )
        for layout in layouts
        for lab in layout.labels
        if lab.hierarchical and uses[lab.name] == 1
    ]


def lint_design(netlist: Netlist, layouts: Sequence[SheetGeometry]) -> list[Finding]:
    """The findings about names across a whole design (one sheet, or a root and its sheets).

    ``net-name-case``: two names among the netlist's nets, the labels and the power symbols that
    differ only by case (an error: KiCad treats them as two nets, a reader as one).
    ``hierarchical-label-once``: a hierarchical label whose name nothing else in the design
    carries (a warning: no sheet pin and no other label leads to it).
    """
    return _case_clashes(_names(netlist, layouts)) + _used_once(layouts)
