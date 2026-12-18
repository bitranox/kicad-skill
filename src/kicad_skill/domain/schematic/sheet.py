"""A schematic sheet drawn by code: place parts, run wires, render a .kicad_sch.

Every part comes from the board netlist (value, footprint, symbol), so the sheet can
only show what the board has. ``problems()`` compares what the wires connect with that
netlist, and ``text()`` refuses to render a sheet that disagrees.
"""

from __future__ import annotations

import copy
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from enum import Enum
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal

from kicad_skill.domain.schematic.connectivity import Drawing, NameTag, PinAt, Port, Wire, check, connect
from kicad_skill.domain.schematic.geometry import GRID, Orientation, Point, key, on_grid, on_wire, to_sheet
from kicad_skill.domain.schematic.lint import (
    DECOUPLING_DISTANCE,
    Box,
    FieldName,
    FieldView,
    Finding,
    LabelView,
    PartView,
    PinLine,
    PinView,
    PortView,
    PowerView,
    SheetBoxView,
    SheetGeometry,
    cuts,
    field_box,
    lint_design,
    lint_sheet,
)
from kicad_skill.domain.schematic.sheet_symbol import SHAPES, LabelShape, SheetSymbol
from kicad_skill.domain.sexpr import Symbol, dumps, number

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from kicad_skill.domain.schematic.netlist import Netlist, Part, PinRef
    from kicad_skill.domain.schematic.sheet_symbol import SheetPin
    from kicad_skill.domain.schematic.symbols import LibSymbol, SymbolLibrary

__all__ = [
    "FLAG_STUB",
    "PAPER",
    "Corner",
    "FieldRoom",
    "FieldShifts",
    "FieldSpots",
    "Placed",
    "Sheet",
    "SheetError",
    "SheetScope",
    "SheetWriter",
    "field_room",
    "field_spots",
    "flag_end",
    "free_area",
    "notes_area",
    "place_fields",
    "stored_field",
]

# The KiCad 9 schematic format, which is the form the writer below produces. KiCad 10.0.8 writes
# 20260306 and adds fields this writer does not emit (body_style and in_pos_files on each symbol);
# it reads a 20250114 sheet and upgrades it when the sheet is saved there.
FILE_VERSION = 20250114
# The header's (generator ...) and (generator_version ...). KiCad reads neither and writes its own on save. The
# version is a number of this writer's layout, not the package's: tying it to releases would rewrite the header of
# every committed sheet in every project at each release. Raise it only when the written layout changes.
_GENERATOR = "kicad_skill"
_GENERATOR_VERSION = "1"
# The name string the sheet UUIDs are derived from. It names the tool that wrote the first sheets and must never
# change: board footprints refer to their symbols by these UUIDs, so a new string would cut every link.
_UUID_NAMESPACE = "kicad-schematic-builder"
FONT = 1.27
_POWER_FLAG = "power:PWR_FLAG"
#: How far a ``PWR_FLAG`` stands off the line it marks, on a wire of its own: two grid steps.
FLAG_STUB = 2 * GRID
# The fields the writer sets itself; every other field of a netlist part is written hidden, so
# a BOM taken from the sheet keeps it (LCSC, MPN, ...).
_WRITTEN_FIELDS = frozenset({"Reference", "Value", "Footprint", "Datasheet"})
_EDGE = 1e-6  # graphics ending this close to the connection point count as ending on it
_UPRIGHT = Orientation()


def flag_end(at: Point, rotation: int, length: float) -> Point:
    """Where a wire ``length`` mm long leaving ``at`` toward a ``PWR_FLAG``'s graphic at ``rotation`` ends.

    Up at rotation 0, left at 90, down at 180, right at 270: the flag's graphic stands at library y up from its
    pin, so the drawer, the placer and a review's move all put the flag at this point.
    """
    return to_sheet(at, rotation, (0.0, length))


class SheetError(ValueError):
    """The drawing disagrees with the netlist; ``problems`` lists every disagreement."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


class Placed:
    """One placed unit of a part; ``placed["IN"]`` or ``placed["1"]`` is that pin's sheet position."""

    def __init__(self, ref: str, pins: Mapping[str, Point], names: Mapping[str, str]) -> None:
        self.ref = ref
        self.pins = dict(pins)  # pin number -> sheet point
        self.names = dict(names)  # pin number -> pin name

    def __getitem__(self, pin: str) -> Point:
        if pin in self.pins:
            return self.pins[pin]
        numbers = [n for n, name in self.names.items() if name == pin and n in self.pins]
        if len(numbers) == 1:
            return self.pins[numbers[0]]
        if numbers:
            raise KeyError(f"{self.ref}: pin name {pin!r} is on pins {numbers}; use the number")
        listing = ", ".join(f"{n} {self.names[n]}".strip() for n in sorted(self.pins))
        raise KeyError(f"{self.ref} has no pin {pin!r}; it has: {listing}")


class Corner(str, Enum):
    """Which of its spots a text set beside the body stands at (:func:`place_fields`)."""

    CENTRE = "centre"  # centred over or under the body ("above", "below")
    RIGHT = "right"  # from the body's right edge, running right
    LEFT = "left"  # from the body's left edge, running left
    OUTSIDE = "outside"  # field_spots' spot on the box with the pins


@dataclass(frozen=True)
class FieldShifts:
    """How far a review moved a unit's reference and its value off their spots, mm, each by name, and the corner each
    moved text stood at when it was moved.

    A moved text keeps that corner (None: the text was never moved, and the drawer picks the corner clear of the pin
    lines): a pin line a later change puts into it is then reported over the text rather than sending the text, shift
    and all, to the other corner.
    """

    reference: Point = (0.0, 0.0)
    value: Point = (0.0, 0.0)
    reference_corner: Corner | None = None
    value_corner: Corner | None = None

    def plus(self, name: FieldName, dx: float, dy: float, *, corner: Corner) -> FieldShifts:
        """These shifts with the text ``name`` moved ``dx``, ``dy`` further; the other text as it was.

        ``corner`` is where the text stands before this move; a text moved before keeps the corner it had then.
        """
        if name == FieldName.REFERENCE:
            at = key((self.reference[0] + dx, self.reference[1] + dy))
            return replace(self, reference=at, reference_corner=self.reference_corner or corner)
        at = key((self.value[0] + dx, self.value[1] + dy))
        return replace(self, value=at, value_corner=self.value_corner or corner)

    def corner(self, name: FieldName) -> Corner | None:
        """The corner the text ``name`` keeps, None when it was never moved."""
        return self.reference_corner if name == FieldName.REFERENCE else self.value_corner


@dataclass(frozen=True)
class _Unit:
    part: Part
    unit: int
    at: Point
    rotation: int
    mirror: bool
    symbol: LibSymbol
    placed: Placed
    fields: str
    # The reference's and the value's shift off the spots ``fields`` gives them, mm: a review's text moves. They
    # go along when the symbol moves or turns, as the spots do.
    shifts: FieldShifts = FieldShifts()


@dataclass(frozen=True)
class _Instance:
    """What a written symbol instance needs: a part's unit or a power symbol."""

    lib: LibSymbol
    at: Point
    rotation: int
    unit: int
    ref: str
    mirror: bool = False


@dataclass(frozen=True)
class _Tag:
    name: str
    at: Point
    rotation: int
    is_power: bool
    shape: LabelShape | None = None  # set for a hierarchical label


@dataclass
class _Content:
    units: list[_Unit] = field(default_factory=lambda: [])
    wires: list[tuple[Point, Point]] = field(default_factory=lambda: [])
    tags: list[_Tag] = field(default_factory=lambda: [])
    frames: list[tuple[Point, Point, str]] = field(default_factory=lambda: [])
    notes: tuple[str, list[str]] | None = None
    texts: list[tuple[str, Point]] = field(default_factory=lambda: [])  # free text: value, where its baseline starts
    no_connects: list[Point] = field(default_factory=lambda: [])
    flags: list[tuple[Point, int]] = field(default_factory=lambda: [])  # power flag point, rotation
    sheets: list[SheetSymbol] = field(default_factory=lambda: [])  # child sheets drawn on this (root) sheet


# KiCad's landscape page sizes in mm.
PAPER = {"A5": (210.0, 148.0), "A4": (297.0, 210.0), "A3": (420.0, 297.0), "A2": (594.0, 420.0), "A1": (841.0, 594.0)}


# KiCad's default drawing sheet, measured from kicad-cli's SVG (tests/test_kicad_oracle.py):
# the inner border runs 12 mm inside the page edge, and the title block is 108 mm wide and
# its top edge lies 44 mm above the bottom page edge, whatever the paper size.
_BORDER = 12.0
_TITLE_WIDTH = 108.0
_TITLE_TOP_FROM_BOTTOM = 44.0
_GAP_ABOVE = 5 / 11  # share of the free height above the frames: gaps above : below = 5 : 6
_CHAR_WIDTH = FONT  # a generous estimate for KiCad's stroke font at 1.27 mm
_LINE_PITCH = 2.2  # mm from one note line to the next
_NOTE_PAD = 2.54
# Where KiCad puts a sheet symbol's name above its box and its file name below it, in mm.
_SHEET_NAME_RISE = 0.7116
_SHEET_FILE_DROP = 0.5842


def _paper(paper: str) -> tuple[float, float]:
    if paper not in PAPER:
        raise ValueError(f"paper {paper!r} is not one of {', '.join(PAPER)}")
    return PAPER[paper]


def free_area(paper: str) -> tuple[float, float, float, float]:
    """left, top, right, bottom of the drawing space: inside the border, above the title block."""
    width, height = _paper(paper)
    return _BORDER, _BORDER, width - _BORDER, height - _TITLE_TOP_FROM_BOTTOM


def notes_area(paper: str) -> tuple[float, float, float, float]:
    """left, top, right, bottom of the space left of the title block, below the drawing space."""
    width, height = _paper(paper)
    return _BORDER, height - _TITLE_TOP_FROM_BOTTOM, width - _BORDER - _TITLE_WIDTH, height - _BORDER


def _snap(value: float) -> float:
    return round(value / GRID) * GRID


def _move(p: Point, shift: Point) -> Point:
    return key((p[0] + shift[0], p[1] + shift[1]))


def _shifted(content: _Content, shift: Point) -> _Content:
    for u in content.units:
        u.placed.pins = {n: _move(at, shift) for n, at in u.placed.pins.items()}
    for s in content.sheets:
        s.move(shift)  # in place, so a SheetSymbol the caller holds follows
    return _Content(
        units=[replace(u, at=_move(u.at, shift)) for u in content.units],
        wires=[(_move(a, shift), _move(b, shift)) for a, b in content.wires],
        tags=[replace(t, at=_move(t.at, shift)) for t in content.tags],
        frames=[(_move(a, shift), _move(b, shift), title) for a, b, title in content.frames],
        notes=content.notes,  # notes keep their place beside the title block
        texts=[(value, _move(at, shift)) for value, at in content.texts],
        no_connects=[_move(p, shift) for p in content.no_connects],
        flags=[(_move(p, shift), rotation) for p, rotation in content.flags],
        sheets=content.sheets,
    )


def _pos(p: Point) -> str:
    return f"({number(p[0])}, {number(p[1])})"


def _require_grid(*points: Point) -> None:
    for p in points:
        if not on_grid(p):
            raise ValueError(f"point {_pos(p)} is off the 1.27 mm connection grid")


def _segments(points: tuple[Point, ...], first: Literal["h", "v"]) -> list[tuple[Point, Point]]:
    segments: list[tuple[Point, Point]] = []
    for a, b in pairwise(map(key, points)):
        if a[0] != b[0] and a[1] != b[1]:
            corner = (b[0], a[1]) if first == "h" else (a[0], b[1])
            segments += [(a, corner), (corner, b)]
        elif a != b:
            segments.append((a, b))
    return segments


class Sheet:
    """One schematic sheet for the parts of ``netlist``."""

    def __init__(
        self,
        netlist: Netlist,
        library: SymbolLibrary,
        *,
        project: str = "schematic",
        title: str = "",
        paper: str = "A4",
    ) -> None:
        self.netlist = netlist
        self.library = library
        self.project, self.title, self.paper = project, title, paper
        self.content = _Content()
        self.offset: Point = (0.0, 0.0)  # how far position_on_page moved the drawing

    def place(
        self, ref: str, at: Point, *, orient: Orientation = _UPRIGHT, unit: int = 1, fields: str = "auto"
    ) -> Placed:
        """Put unit ``unit`` of part ``ref`` with its symbol origin at ``at``, oriented by ``orient``.

        ``fields`` says where its reference and value go (see ``field_spots``).

        Raises:
            KeyError: ``ref`` is not in the netlist.
            ValueError: ``at`` is off the grid or the unit does not exist.
        """
        if ref not in self.netlist.parts:
            raise KeyError(f"{ref} is not in the netlist")
        _require_grid(at)
        part = self.netlist.parts[ref]
        symbol = self.library.load(part.lib_id)
        if not 1 <= unit <= symbol.units:
            raise ValueError(f"{ref} ({part.lib_id}) has units 1..{symbol.units}, not {unit}")
        pins = {p.number: to_sheet(at, orient.rotation, p.at, mirror=orient.mirror) for p in symbol.unit_pins(unit)}
        placed = Placed(ref, pins, {p.number: p.name for p in symbol.unit_pins(unit)})
        field_spots((0.0, 0.0, 0.0, 0.0), fields)  # refuse an unknown side now, not at write time
        self.content.units.append(_Unit(part, unit, key(at), orient.rotation, orient.mirror, symbol, placed, fields))
        return placed

    def wire(self, *points: Point, first: Literal["h", "v"] = "h") -> None:
        """Run a wire through ``points``; between two points not in line, one corner is added.

        Args:
            points: two or more grid points, pins included (``placed["1"]``).
            first: for a corner, go horizontally first (``"h"``) or vertically first (``"v"``).
        """
        _require_grid(*points)
        self.content.wires += _segments(points, first)

    def wire_points(self) -> list[tuple[Point, Point]]:
        """Every wire segment drawn so far, in drawing order."""
        return list(self.content.wires)

    def label(self, name: str, at: Point, *, rotation: int = 0) -> None:
        """A net label at ``at``; its text runs right (0), up (90), left (180) or down (270)."""
        _require_grid(at)
        self.content.tags.append(_Tag(name, key(at), rotation, is_power=False))

    def annotate(self, value: str, at: Point) -> None:
        """Free text whose baseline starts at ``at`` and runs right: it names, it never connects.

        For a net's name inside a block, where a wire already makes the connection: a label
        there would be a second connection point, and a label on a stub of its own reads as a
        branch to nothing.

        Raises:
            ValueError: ``at`` is off the grid.
        """
        _require_grid(at)
        self.content.texts.append((value, key(at)))

    def annotations(self) -> list[tuple[str, Point]]:
        """Every free text drawn so far as ``(value, at)``, in drawing order."""
        return list(self.content.texts)

    def hierarchical_label(self, name: str, at: Point, *, shape: LabelShape = "input", rotation: int = 0) -> None:
        """A hierarchical label at ``at``: the net there leaves this sheet through the sheet pin ``name``.

        It connects on this sheet like a label (labels of the same name are one net), and its
        sheet symbol on the root gets a sheet pin ``name`` of this ``shape``. Like a label, it
        must name the net it sits on. Its text runs right (0), up (90), left (180) or down (270).

        Raises:
            ValueError: ``at`` is off the grid or ``shape`` is not one of :data:`SHAPES`.
        """
        _require_grid(at)
        if shape not in SHAPES:
            raise ValueError(f"shape {shape!r} is not one of {', '.join(SHAPES)}")
        self.content.tags.append(_Tag(name, key(at), rotation, is_power=False, shape=shape))

    def hierarchical_labels(self) -> dict[str, LabelShape]:
        """Each hierarchical label's name with its shape, in drawing order; a repeated name keeps its first shape."""
        labels: dict[str, LabelShape] = {}
        for tag in self.content.tags:
            if tag.shape is not None:
                labels.setdefault(tag.name, tag.shape)
        return labels

    def power(self, name: str, at: Point, *, rotation: int = 0) -> None:
        """The power symbol ``power:<name>`` with its connection point at ``at``."""
        _require_grid(at)
        self.library.load(f"power:{name}")
        self.content.tags.append(_Tag(name, key(at), rotation, is_power=True))

    def power_flag(self, at: Point, *, rotation: int = 0, stub: float = FLAG_STUB) -> Point:
        """KiCad's ``power:PWR_FLAG`` on a wire of its own off ``at``: the net there is powered from off the sheet.

        ERC reports a power input pin no power output drives (``power_pin_not_driven``); a net fed
        through a connector or another sheet has no such output here, and the flag tells ERC it is
        driven. The flag names no net. It stands at the free end of a wire ``stub`` mm long that
        leaves ``at`` toward the flag's graphic (up at rotation 0, left at 90, down at 180, right at
        270), so the flag never sits on a bend, a pin or a junction itself, and where the stub meets
        a line (a bend, the middle of a wire) the sheet draws a junction dot. ``at`` is a point of
        the rail: on a wire or a pin. ``stub=0`` puts the flag on ``at`` itself, for a generator
        that drew the flag's wire: ``at`` is then that wire's free end.

        A label, hierarchical label or power symbol standing at ``at`` refuses the flag: its wire
        would leave it where two or more wires meet, and a label never joins at a junction; flag the
        line beside it. The wire may not run through a part's body, over a pin's line or along a wire
        through ``at`` (the line it marks); such a flag is refused, the message naming the rotation
        that clears it.
        That check draws each part's outline and pins once per rotation it tries: once for a clear flag, up to four
        times for a refused one, whose message names the first other rotation that clears it.

        Returns:
            Where the flag stands: the free end of its wire (``at`` itself with ``stub=0``).

        Raises:
            ValueError: ``at`` is off the grid, ``stub`` is negative or off the grid, ``rotation`` is
                not 0, 90, 180 or 270, a label or power symbol stands at ``at`` (with a ``stub``), or the wire
                would run through a body, over a pin or along the line.
        """
        _require_grid(at)
        if stub < 0 or not on_grid((stub, 0.0)):
            raise ValueError(f"stub {number(stub)} is not 0 or a positive multiple of the 1.27 mm grid")
        self.library.load(_POWER_FLAG)
        end = flag_end(key(at), rotation, stub)
        if stub:
            tag = next((t for t in self.content.tags if t.at == key(at)), None)
            if tag is not None:
                there = f"power flag at {_pos(key(at))}: {_tag_kind(tag)} {tag.name} stands there"
                meet = "the flag's wire would leave it where two or more wires meet; put the flag on the line beside it"
                raise ValueError(f"{there}, and {meet}")
            blocked = self._flag_wire_blocked(key(at), rotation, stub)
            if blocked is not None:
                raise ValueError(self._flag_refusal(key(at), rotation, stub, blocked))
            self.content.wires.append((key(at), end))
        self.content.flags.append((end, rotation))
        return end

    def _flag_wire_blocked(self, at: Point, rotation: int, stub: float) -> str | None:
        """What a flag's wire ``stub`` mm long off ``at`` at ``rotation`` would run through or along; None if clear.

        Its grid points past ``at`` may not lie on a wire through ``at`` (it would run along the line it marks) or
        on a pin's line, and the wire may not enter a part's body.
        """
        steps = [flag_end(at, rotation, GRID * k) for k in range(1, round(stub / GRID) + 1)]
        along = self._along_line(at, steps[0])
        if along is not None:
            return along
        return next((found for u in self.content.units if (found := self._unit_blocks(u, at, steps)) is not None), None)

    def _along_line(self, at: Point, first_step: Point) -> str | None:
        """The wire through ``at`` that a flag's wire leaving ``at`` by ``first_step`` would run along; None if none."""
        for a, b in self.content.wires:
            ka, kb = key(a), key(b)
            if on_wire(at, ka, kb) and on_wire(first_step, ka, kb):
                return f"along the wire {_pos(ka)}-{_pos(kb)}"
        return None

    def _unit_blocks(self, u: _Unit, at: Point, steps: list[Point]) -> str | None:
        """What of unit ``u`` a flag's wire from ``at`` over ``steps`` would cross: its body first, then a pin."""
        outline = _unit_outline(u)
        if outline is not None and cuts(at, steps[-1], outline):
            return f"through the body of {u.part.ref}"
        for pin in _pin_views(u):
            line = pin.line
            if line.drawn and any(on_wire(p, line.tip, line.base) for p in steps):
                return f"over pin {u.part.ref}.{pin.number}"
        return None

    def _flag_refusal(self, at: Point, rotation: int, stub: float, blocked: str) -> str:
        """The refusal of a flag whose wire is ``blocked``, naming the first other rotation that clears it."""
        refused = f"power flag at {_pos(at)} at rotation {rotation}: its wire would run {blocked}"
        for turn in (180, 90, 270):
            other = (rotation + turn) % 360
            if self._flag_wire_blocked(at, other, stub) is None:
                return f"{refused}; turn it (rotation={other})"
        return f"{refused}, and at every other rotation too; draw its wire yourself and pass stub=0"

    def no_connect(self, at: Point) -> None:
        """A no-connect flag on the pin at ``at``: that pin stays unconnected on purpose.

        ERC then no longer reports the pin as unconnected. The pin must be one the netlist leaves
        open (in no net, or alone in its net); ``problems()`` reports a flag anywhere else.
        """
        _require_grid(at)
        self.content.no_connects.append(key(at))

    def frame(self, top_left: Point, bottom_right: Point, title: str) -> None:
        """A dashed box around a functional block, with ``title`` inside its top-left corner."""
        self.content.frames.append((key(top_left), key(bottom_right), title))

    def position_on_page(self) -> None:
        """Move the whole drawing into the space above the title block, on the grid.

        Horizontally the frames are centred between the page borders. Vertically the gap
        above them and the gap below them (down to the title block) are in the ratio 5 : 6,
        which sets the block a little above the middle: at the exact middle it looks low.
        Call it after drawing: pins already handed out by ``place`` move along, and
        ``offset`` records the shift.

        Raises:
            ValueError: no frame is drawn, the paper size is unknown, or the frames do not
                fit above the title block.
        """
        frames = self.content.frames
        if not frames:
            raise ValueError("position_on_page needs a frame around the drawing; draw one with frame()")
        left, top, right, bottom = free_area(self.paper)
        x0 = min(f[0][0] for f in frames)
        y0 = min(f[0][1] for f in frames)
        x1 = max(f[1][0] for f in frames)
        y1 = max(f[1][1] for f in frames)
        free_x, free_y = (right - left) - (x1 - x0), (bottom - top) - (y1 - y0)
        if free_x < 2 * GRID or free_y < 2 * GRID:
            raise ValueError(
                f"the frames ({number(x1 - x0)} x {number(y1 - y0)} mm) do not fit inside the border and above "
                f"the title block of {self.paper} ({number(right - left)} x {number(bottom - top)} mm); "
                "split the drawing over more sheets of the same size, or draw it smaller"
            )
        shift = (_snap(left + free_x / 2 - x0), _snap(top + free_y * _GAP_ABOVE - y0))
        self.content = _shifted(self.content, shift)
        self.offset = key((self.offset[0] + shift[0], self.offset[1] + shift[1]))

    def notes(self, title: str, lines: list[str]) -> None:
        """Explanatory text in the space left of the title block, below the drawing.

        Raises:
            ValueError: the paper size is unknown, or the text does not fit there.
        """
        left, top, right, bottom = notes_area(self.paper)
        rows = [title, *lines]
        width = max(len(r) for r in rows) * _CHAR_WIDTH
        height = _NOTE_PAD + len(rows) * _LINE_PITCH
        room_x, room_y = right - left - 2 * _NOTE_PAD, bottom - top
        if width > room_x or height > room_y:
            raise ValueError(
                f"notes need about {number(width)} x {number(height)} mm; the space left of the title block "
                f"is {number(room_x)} x {number(room_y)} mm"
            )
        self.content.notes = (title, list(lines))

    def placed_units(self) -> list[tuple[str, int]]:
        """Each placed unit as ``(reference, unit)``, in placing order."""
        return [(u.part.ref, u.unit) for u in self.content.units]

    def _pins(self) -> list[PinAt]:
        return [PinAt(at, (u.part.ref, n)) for u in self.content.units for n, at in u.placed.pins.items()]

    def drawing(self) -> Drawing:
        """What the wires connect: the groups of pins, labels, power symbols and sheet pins."""
        wires = [Wire(a, b) for a, b in self.content.wires]
        tags = [NameTag(t.at, t.name, t.is_power, t.shape is not None) for t in self.content.tags]
        flags = [at for at, _ in self.content.flags]
        ports = [Port(p.at, s.name, p.name) for s in self.content.sheets for p in s.pins]
        return connect(wires, self._pins(), tags, flags=flags, ports=ports)

    def problems(self) -> list[str]:
        """Every way the drawing disagrees with the netlist; empty when it matches."""
        placed = Counter((u.part.ref, u.unit) for u in self.content.units)
        found = [f"{ref} is placed twice (unit {unit})" for (ref, unit), n in sorted(placed.items()) if n > 1]
        pins = self._pins()
        sheet_pins: dict[PinRef, str | None] = {p.pin: self.netlist.parts[p.pin[0]].pins.get(p.pin[1]) for p in pins}
        return found + check(self.drawing(), sheet_pins, self.netlist) + self._no_connect_problems(pins)

    def _no_connect_problems(self, pins: list[PinAt]) -> list[str]:
        at_pin = {p.at: p.pin for p in pins}
        problems: list[str] = []
        for at in self.content.no_connects:
            if at not in at_pin:
                problems.append(f"no-connect flag at ({number(at[0])}, {number(at[1])}) is on no pin")
                continue
            ref, number_ = at_pin[at]
            net = self.netlist.parts[ref].pins.get(number_)
            if net is not None and len(self.netlist.nets.get(net, ())) > 1:
                problems.append(f"no-connect flag on {ref}.{number_}, which is on net {net}")
        return problems

    def field_corner(self, index: int, name: FieldName) -> Corner:
        """The corner the text ``name`` of the unit at ``index`` of :attr:`content` stands at as drawn now."""
        lines = _drawn_lines(_pin_views(u) for u in self.content.units)
        u = self.content.units[index]
        return _unit_placed(u, _unit_outline(u), lines).of(name).corner

    def geometry(self) -> SheetGeometry:
        """The sheet as it will appear on the page: outlines, pins, wires, labels, power symbols, shown text."""
        units = self.content.units
        pins = [_pin_views(u) for u in units]
        lines = _drawn_lines(pins)
        return SheetGeometry(
            parts=tuple(_part_view(u, unit_pins, lines) for u, unit_pins in zip(units, pins, strict=True)),
            wires=tuple(self.content.wires),
            labels=tuple(
                LabelView(t.name, t.at, t.rotation, t.shape is not None) for t in self.content.tags if not t.is_power
            ),
            powers=tuple(self._power_views()),
            ports=tuple(PortView(p.name, p.at) for s in self.content.sheets for p in s.pins),
            sheets=tuple(
                SheetBoxView(s.name, (s.at[0], s.at[1], s.at[0] + s.size[0], s.at[1] + s.size[1]))
                for s in self.content.sheets
            ),
            frames=tuple((a[0], a[1], b[0], b[1]) for a, b, _ in self.content.frames),
            page=free_area(self.paper) if self.paper in PAPER else None,
        )

    def _power_views(self) -> list[PowerView]:
        views = [self._power_view(t.name, f"power:{t.name}", t.at, t.rotation) for t in self.content.tags if t.is_power]
        views += [
            self._power_view("PWR_FLAG", _POWER_FLAG, at, rotation, flag=True) for at, rotation in self.content.flags
        ]
        return views

    def _power_view(self, name: str, lib_id: str, at: Point, rotation: int, *, flag: bool = False) -> PowerView:
        lib = self.library.load(lib_id)
        upright = lib.unit_outline(1)
        value = FieldView(name, to_sheet(at, rotation, lib.fields.get("Value", (0.0, 0.0))), "")
        points_down = upright is not None and upright[3] <= _EDGE  # library y up: all graphics below the pin
        return PowerView(name, at, rotation, _outline(lib, 1, at, rotation), value, points_down, flag)

    def lint(self, *, decoupling_distance: float = DECOUPLING_DISTANCE) -> list[Finding]:
        """Every readability finding of this sheet (see :mod:`kicad_skill.domain.schematic.lint`).

        The sheet stands for a whole design here, so the names rules run on it too. Findings
        never block ``text()`` or ``write()``; ``problems()`` does.

        Args:
            decoupling_distance: how far, in mm, a decoupling capacitor not wired to the pin it
                serves (an IC supply pin or a power output on its net) may sit from it.
        """
        layout = self.geometry()
        return lint_sheet(layout, decoupling_distance=decoupling_distance) + lint_design(self.netlist, [layout])

    def text(self) -> str:
        """The sheet as the text of a ``.kicad_sch`` file.

        Raises:
            SheetError: ``problems()`` is not empty.
        """
        problems = self.problems()
        if problems:
            raise SheetError(problems)
        return dumps(SheetWriter(self).tree()) + "\n"


def _effects(*, hide: bool = False, justify: str = "") -> list[Any]:
    effects: list[Any] = [Symbol("effects"), [Symbol("font"), [Symbol("size"), FONT, FONT]]]
    if justify:
        effects.append([Symbol("justify"), *map(Symbol, justify.split())])
    if hide:
        effects.append([Symbol("hide"), Symbol("yes")])
    return effects


def _prop(name: str, value: str, at: Point, *, angle: int = 0, **effects: Any) -> list[Any]:
    return [Symbol("property"), name, value, [Symbol("at"), at[0], at[1], angle], _effects(**effects)]


_FLIP = {"left": "right", "right": "left", "": ""}


def stored_field(rotation: int, *, mirror: bool, justify: str) -> tuple[int, str]:
    """The angle and justify to store so a field reads level and runs to the ``justify`` side.

    KiCad stores a symbol field's angle and justify in the symbol's own frame and turns and
    mirrors them with the symbol (measured with kicad-cli, tests/test_kicad_oracle.py): a
    field stored at 90 degrees reads level on a symbol turned 90 or 270, and the stored
    left/right is swapped on the sheet when ``mirror`` differs from "turned 90 or 180".
    """
    turned = rotation % 360
    angle = 90 if turned in (90, 270) else 0
    swapped = mirror != (turned in (90, 180))
    return angle, _FLIP[justify] if swapped else justify


def _level(rotation: int, *, mirror: bool, justify: str) -> dict[str, Any]:
    angle, stored = stored_field(rotation, mirror=mirror, justify=justify)
    return {"angle": angle, "justify": stored}


def _yes_no(*, flag: bool) -> Symbol:
    return Symbol("yes" if flag else "no")


def _uuid(project: str, *parts: object) -> Symbol:
    name = ":".join(map(str, (_UUID_NAMESPACE, project, *parts)))
    return Symbol(str(uuid.uuid5(uuid.NAMESPACE_URL, name)))


@dataclass(frozen=True)
class SheetScope:
    """Where a written sheet sits in its design.

    Attributes:
        name: the sheet's name in the design; empty for the root sheet or a sheet on its own.
        power_start: the number of power symbols written on earlier sheets; this sheet's
            ``#PWR`` references continue after it, so none repeats in the design.
        flag_start: the same for power flags (``#FLG``).
    """

    name: str = ""
    power_start: int = 0
    flag_start: int = 0


class SheetWriter:
    """Renders a sheet as the s-expression tree of a ``.kicad_sch`` file; nothing is checked here.

    Every UUID is derived from the project name and what the item is, so writing the same
    drawing again gives the same file. A sheet below the root takes its UUIDs from a space of
    its own, and its symbols' instance paths run through the root and its sheet symbol there.
    """

    def __init__(self, sheet: Sheet, scope: SheetScope | None = None) -> None:
        self.sheet = sheet
        self.scope = scope or SheetScope()
        self.root = _uuid(sheet.project, "root")
        self.prefix: tuple[str, ...] = ("in", self.scope.name) if self.scope.name else ()
        self.file = self.uid("file") if self.scope.name else self.root
        self.path = (
            f"/{self.root}/{_uuid(sheet.project, 'sheet', self.scope.name)}" if self.scope.name else f"/{self.root}"
        )
        self.power_count = self.scope.power_start

    def uid(self, *parts: object) -> Symbol:
        return _uuid(self.sheet.project, *self.prefix, *parts)

    def instances(self, ref: str, unit: int) -> list[Any]:
        path = [Symbol("path"), self.path, [Symbol("reference"), ref], [Symbol("unit"), unit]]
        return [Symbol("instances"), [Symbol("project"), self.sheet.project, path]]

    def symbol(self, inst: _Instance, props: list[Any]) -> list[Any]:
        is_power = inst.lib.is_power
        node: list[Any] = [
            Symbol("symbol"),
            [Symbol("lib_id"), inst.lib.lib_id],
            [Symbol("at"), inst.at[0], inst.at[1], inst.rotation],
            *([[Symbol("mirror"), Symbol("y")]] if inst.mirror else []),
            [Symbol("unit"), inst.unit],
            [Symbol("exclude_from_sim"), _yes_no(flag=is_power)],
            [Symbol("in_bom"), _yes_no(flag=not is_power)],
            [Symbol("on_board"), Symbol("yes")],
            [Symbol("dnp"), Symbol("no")],
            [Symbol("uuid"), self.uid("symbol", inst.ref, inst.unit)],
            *props,
        ]
        node += [
            [Symbol("pin"), p.number, [Symbol("uuid"), self.uid("pin", inst.ref, inst.unit, p.number)]]
            for p in inst.lib.unit_pins(inst.unit)
        ]
        node.append(self.instances(inst.ref, inst.unit))
        return node

    def part(self, u: _Unit, lines: tuple[PinLine, ...]) -> list[Any]:
        """``u``'s symbol instance, its text kept off ``lines``, every placed part's pin lines."""
        spots = _unit_spots(u, _unit_outline(u), lines)
        (ref_at, ref_justify), (value_at, value_justify) = spots.reference, spots.value
        props = [
            _prop("Reference", u.part.ref, ref_at, **_level(u.rotation, mirror=u.mirror, justify=ref_justify)),
            _prop("Value", u.part.value, value_at, **_level(u.rotation, mirror=u.mirror, justify=value_justify)),
            _prop("Footprint", u.part.footprint, u.at, hide=True),
            _prop("Datasheet", u.part.fields.get("Datasheet") or "~", u.at, hide=True),
        ]
        props += [
            _prop(name, value, u.at, hide=True) for name, value in u.part.fields.items() if name not in _WRITTEN_FIELDS
        ]
        return self.symbol(_Instance(u.symbol, u.at, u.rotation, u.unit, u.part.ref, u.mirror), props)

    def power(self, tag: _Tag) -> list[Any]:
        self.power_count += 1
        return self.power_symbol(f"power:{tag.name}", f"#PWR{self.power_count:02d}", tag.at, tag.rotation)

    def power_symbol(self, lib_id: str, ref: str, at: Point, rotation: int) -> list[Any]:
        lib = self.sheet.library.load(lib_id)
        value_at = to_sheet(at, rotation, lib.fields.get("Value", (0.0, 0.0)))
        props = [
            _prop("Reference", ref, at, hide=True),
            _prop("Value", lib_id.split(":", 1)[1], value_at, **_level(rotation, mirror=False, justify="")),
            _prop("Footprint", "", at, hide=True),
            _prop("Datasheet", "", at, hide=True),
        ]
        return self.symbol(_Instance(lib, at, rotation, 1, ref), props)

    def no_connect(self, at: Point) -> list[Any]:
        return [Symbol("no_connect"), [Symbol("at"), at[0], at[1]], [Symbol("uuid"), self.uid("no_connect", at)]]

    def label(self, tag: _Tag, index: int) -> list[Any]:
        if tag.shape is not None:
            return self.hierarchical_label(tag, tag.shape, index)
        justify = "left bottom" if tag.rotation in (0, 90) else "right bottom"
        return [
            Symbol("label"),
            tag.name,
            [Symbol("at"), tag.at[0], tag.at[1], tag.rotation],
            _effects(justify=justify),
            [Symbol("uuid"), self.uid("label", index)],
        ]

    def hierarchical_label(self, tag: _Tag, shape: LabelShape, index: int) -> list[Any]:
        return [
            Symbol("hierarchical_label"),
            tag.name,
            [Symbol("shape"), Symbol(shape)],
            [Symbol("at"), tag.at[0], tag.at[1], tag.rotation],
            _effects(justify="left" if tag.rotation in (0, 90) else "right"),
            [Symbol("uuid"), self.uid("hierarchical_label", index)],
        ]

    def sheet_pin(self, symbol: SheetSymbol, pin: SheetPin) -> list[Any]:
        left = pin.side == "left"  # KiCad reads a pin's edge from its angle: 180 left, 0 right
        return [
            Symbol("pin"),
            pin.name,
            Symbol(pin.shape),
            [Symbol("at"), pin.at[0], pin.at[1], 180 if left else 0],
            [Symbol("uuid"), self.uid("sheet-pin", symbol.name, pin.name)],
            _effects(justify="left" if left else "right"),
        ]

    def sheet_symbol(self, symbol: SheetSymbol, page: int) -> list[Any]:
        (x, y), (width, height) = symbol.at, symbol.size
        return [
            Symbol("sheet"),
            [Symbol("at"), x, y],
            [Symbol("size"), width, height],
            [Symbol("exclude_from_sim"), Symbol("no")],
            [Symbol("in_bom"), Symbol("yes")],
            [Symbol("on_board"), Symbol("yes")],
            [Symbol("dnp"), Symbol("no")],
            [Symbol("stroke"), [Symbol("width"), 0.1524], [Symbol("type"), Symbol("solid")]],
            [Symbol("fill"), [Symbol("color"), 0, 0, 0, 0]],
            [Symbol("uuid"), _uuid(self.sheet.project, "sheet", symbol.name)],
            _prop("Sheetname", symbol.name, (x, y - _SHEET_NAME_RISE), justify="left bottom"),
            _prop("Sheetfile", symbol.file, (x, y + height + _SHEET_FILE_DROP), justify="left top"),
            *(self.sheet_pin(symbol, pin) for pin in symbol.pins),
            [
                Symbol("instances"),
                [
                    Symbol("project"),
                    self.sheet.project,
                    [Symbol("path"), self.path, [Symbol("page"), str(page)]],
                ],
            ],
        ]

    def wire(self, a: Point, b: Point, index: int) -> list[Any]:
        return [
            Symbol("wire"),
            [Symbol("pts"), [Symbol("xy"), a[0], a[1]], [Symbol("xy"), b[0], b[1]]],
            [Symbol("stroke"), [Symbol("width"), 0], [Symbol("type"), Symbol("default")]],
            [Symbol("uuid"), self.uid("wire", index)],
        ]

    def frame(self, top_left: Point, bottom_right: Point, title: str, index: int) -> list[list[Any]]:
        rect = [
            Symbol("rectangle"),
            [Symbol("start"), top_left[0], top_left[1]],
            [Symbol("end"), bottom_right[0], bottom_right[1]],
            [Symbol("stroke"), [Symbol("width"), 0], [Symbol("type"), Symbol("dash")]],
            [Symbol("fill"), [Symbol("type"), Symbol("none")]],
            [Symbol("uuid"), self.uid("frame", index)],
        ]
        text = [
            Symbol("text"),
            title,
            [Symbol("exclude_from_sim"), Symbol("no")],
            [Symbol("at"), top_left[0] + FONT, top_left[1] + 3 * FONT, 0],
            [
                Symbol("effects"),
                [Symbol("font"), [Symbol("size"), 2, 2], [Symbol("bold"), Symbol("yes")]],
                [Symbol("justify"), Symbol("left"), Symbol("bottom")],
            ],
            [Symbol("uuid"), self.uid("frame-title", index)],
        ]
        return [rect, text]

    def notes(self, title: str, lines: list[str]) -> list[list[Any]]:
        left, top, _, _ = notes_area(self.sheet.paper)
        x, y = left + _NOTE_PAD, top + _NOTE_PAD
        heading = self.text(title, (x, y), size=1.524, bold=True, uid="notes-title")
        body = self.text("\n".join(lines), (x, y + 2 * _LINE_PITCH), size=FONT, bold=False, uid="notes-body")
        return [heading, body]

    def text(self, value: str, at: Point, *, size: float, bold: bool, uid: str) -> list[Any]:
        """A text block hanging below ``at`` (its top left corner there): notes and frame titles."""
        font: list[Any] = [Symbol("font"), [Symbol("size"), size, size]]
        if bold:
            font.append([Symbol("bold"), Symbol("yes")])
        return self._text(value, at, font, "top", uid)

    def annotation(self, value: str, at: Point, index: int) -> list[Any]:
        """Free text sitting on ``at`` (its bottom left corner there), as a label's text sits on its wire."""
        return self._text(value, at, [Symbol("font"), [Symbol("size"), FONT, FONT]], "bottom", f"text-{index}")

    def _text(self, value: str, at: Point, font: list[Any], vertical: str, uid: str) -> list[Any]:
        return [
            Symbol("text"),
            value,
            [Symbol("exclude_from_sim"), Symbol("no")],
            [Symbol("at"), at[0], at[1], 0],
            [Symbol("effects"), font, [Symbol("justify"), Symbol("left"), Symbol(vertical)]],
            [Symbol("uuid"), self.uid(uid)],
        ]

    def junction(self, p: Point) -> list[Any]:
        return [
            Symbol("junction"),
            [Symbol("at"), p[0], p[1]],
            [Symbol("diameter"), 0],
            [Symbol("color"), 0, 0, 0, 0],
            [Symbol("uuid"), self.uid("junction", p)],
        ]

    def tree(self) -> list[Any]:
        content = self.sheet.content
        libs = {u.symbol.lib_id: u.symbol for u in content.units}
        for tag in content.tags:
            if tag.is_power:
                libs[f"power:{tag.name}"] = self.sheet.library.load(f"power:{tag.name}")
        if content.flags:
            libs[_POWER_FLAG] = self.sheet.library.load(_POWER_FLAG)
        junctions = self.sheet.drawing().junctions
        tree: list[Any] = [
            Symbol("kicad_sch"),
            [Symbol("version"), FILE_VERSION],
            [Symbol("generator"), _GENERATOR],
            [Symbol("generator_version"), _GENERATOR_VERSION],
            [Symbol("uuid"), self.file],
            [Symbol("paper"), self.sheet.paper],
            [Symbol("title_block"), [Symbol("title"), self.sheet.title]],
            [Symbol("lib_symbols"), *(copy.deepcopy(libs[k].definition) for k in sorted(libs))],
        ]
        for i, (top_left, bottom_right, title) in enumerate(content.frames):
            tree += self.frame(top_left, bottom_right, title, i)
        if content.notes is not None:
            tree += self.notes(*content.notes)
        tree += [self.annotation(value, at, i) for i, (value, at) in enumerate(content.texts)]
        tree += [self.junction(p) for p in junctions]
        tree += [self.no_connect(p) for p in content.no_connects]
        tree += [self.wire(a, b, i) for i, (a, b) in enumerate(content.wires)]
        tree += [self.label(t, i) for i, t in enumerate(content.tags) if not t.is_power]
        lines = _drawn_lines(_pin_views(u) for u in content.units)
        tree += [self.part(u, lines) for u in content.units]
        tree += [self.power(t) for t in content.tags if t.is_power]
        tree += [
            self.power_symbol(_POWER_FLAG, f"#FLG{i:02d}", at, rotation)
            for i, (at, rotation) in enumerate(content.flags, start=self.scope.flag_start + 1)
        ]
        tree += [self.sheet_symbol(s, page) for page, s in enumerate(content.sheets, start=2)]  # the root is page 1
        if not self.scope.name:  # only the root file lists the pages; a sheet's page sits on its symbol
            tree.append([Symbol("sheet_instances"), [Symbol("path"), "/", [Symbol("page"), "1"]]])
        tree.append([Symbol("embedded_fonts"), Symbol("no")])
        return tree


def _tag_kind(tag: _Tag) -> str:
    """What ``tag`` is, as a message names it: the label, the hierarchical label or the power symbol."""
    if tag.is_power:
        return "the power symbol"
    return "the label" if tag.shape is None else "the hierarchical label"


def _placed(u: _Unit, local: Point) -> Point:
    return to_sheet(u.at, u.rotation, local, mirror=u.mirror)


def _pin_views(u: _Unit) -> tuple[PinView, ...]:
    """``u``'s pins as placed: connection point, inner end, type and net."""
    nets = u.part.pins
    return tuple(
        PinView(u.part.ref, p.number, u.placed.pins[p.number], _placed(u, p.end or p.at), p.kind, nets.get(p.number))
        for p in u.symbol.unit_pins(u.unit)
    )


def _unit_outline(u: _Unit) -> Box | None:
    """``u``'s body on the sheet, pins left out; None when it draws no graphics."""
    return _outline(u.symbol, u.unit, u.at, u.rotation, mirror=u.mirror)


def _drawn_lines(pin_sets: Iterable[tuple[PinView, ...]]) -> tuple[PinLine, ...]:
    """The lines of every pin in ``pin_sets`` that has one (:attr:`~.lint.PinLine.drawn`)."""
    return tuple(line for pins in pin_sets for pin in pins if (line := pin.line).drawn)


def _part_view(u: _Unit, pins: tuple[PinView, ...], lines: tuple[PinLine, ...]) -> PartView:
    """``u`` with its ``pins`` as the lint sees it, its text set beside its body and off every pin line in ``lines``.

    ``lines`` holds every placed part's pin lines, so a part's text never lies over another part's pin either.
    """
    outline = _unit_outline(u)
    spots = _unit_spots(u, outline, lines)
    (ref_at, ref_justify), (value_at, value_justify) = spots.reference, spots.value
    fields = (
        FieldView(u.part.ref, key(ref_at), ref_justify),
        FieldView(u.part.value, key(value_at), value_justify),
    )
    return PartView(u.part.ref, u.unit, outline, pins, fields, u.part.value)


def _outline(
    lib: LibSymbol, unit: int, at: Point, rotation: int, *, mirror: bool = False
) -> tuple[float, float, float, float] | None:
    """The sheet box of ``unit``'s graphics (pins left out) for a symbol placed at ``at``; None: it draws none."""
    box = lib.unit_outline(unit)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    corners = [to_sheet(at, rotation, c, mirror=mirror) for c in ((x0, y0), (x1, y1))]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return min(xs), min(ys), max(xs), max(ys)


@dataclass(frozen=True)
class FieldRoom:
    """What a placed unit's reference and value are set beside.

    Attributes:
        box: x0, y0, x1, y1 of the unit with its pins (sheet coordinates).
        body: x0, y0, x1, y1 of its graphics alone, pins left out; None when it draws none.
        pins: the pin lines its text must keep off: the unit's own (:func:`field_room`), and on a sheet every
            placed part's.
    """

    box: Box
    body: Box | None = None
    pins: tuple[PinLine, ...] = ()


def field_room(symbol: LibSymbol, unit: int, at: Point, orient: Orientation) -> FieldRoom:
    """The room around unit ``unit`` of ``symbol`` with its origin at ``at``: box, body and pin lines on the sheet."""
    pins = tuple(
        PinLine(
            to_sheet(at, orient.rotation, p.at, mirror=orient.mirror),
            to_sheet(at, orient.rotation, p.end or p.at, mirror=orient.mirror),
        )
        for p in symbol.unit_pins(unit)
    )
    body = _outline(symbol, unit, at, orient.rotation, mirror=orient.mirror)
    return FieldRoom(_unit_box(symbol, unit, at, orient), body, pins)


def _unit_box(symbol: LibSymbol, unit: int, at: Point, orient: Orientation) -> Box:
    """x0, y0, x1, y1 of unit ``unit`` of ``symbol`` with its pins, origin at ``at`` (sheet coordinates)."""
    x0, y0, x1, y1 = symbol.unit_body(unit)
    corners = [to_sheet(at, orient.rotation, c, mirror=orient.mirror) for c in ((x0, y0), (x1, y1))]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return min(xs), min(ys), max(xs), max(ys)


def _unit_spots(u: _Unit, body: Box | None, pins: tuple[PinLine, ...]) -> FieldSpots:
    """Where ``u``'s reference and value go beside its ``body`` and ``pins``, each shifted by its own move.

    The caller passes the outline and pin lines it has already drawn, so they are not drawn twice.
    """
    placed = _unit_placed(u, body, pins)
    return FieldSpots(
        reference=_shifted_spot(placed.reference.spot, u.shifts.reference),
        value=_shifted_spot(placed.value.spot, u.shifts.value),
    )


def _unit_placed(u: _Unit, body: Box | None, pins: tuple[PinLine, ...]) -> _Placed:
    """Where ``u``'s reference and value stand before their shifts, and at which corner; a moved text at its own."""
    room = FieldRoom(_unit_box(u.symbol, u.unit, u.at, Orientation(u.rotation, u.mirror)), body, pins)
    return _placed_fields(room, u.fields, reference=u.part.ref, value=u.part.value, kept=u.shifts)


def _shifted_spot(spot: Spot, shift: Point) -> Spot:
    (x, y), justify = spot
    return key((x + shift[0], y + shift[1])), justify


Spot = tuple[Point, str]  # text position, KiCad justify ("" = centred)


@dataclass(frozen=True)
class FieldSpots:
    """Where a unit's reference and value go, each by name, so neither can take the other's place.

    Attributes:
        reference: the reference's text position and KiCad justify.
        value: the value's.
    """

    reference: Spot
    value: Spot


_TEXT_GAP = FONT  # between a part's outline and its reference / value text
_HALF_LINE = FONT * 1.5  # from the outline to the centre of a text line above or below it


def field_spots(box: tuple[float, float, float, float], side: str) -> tuple[Spot, Spot]:
    """Where a part's reference and value go, given its outline ``box`` (sheet coordinates).

    Args:
        box: x0, y0, x1, y1 of the part outline, pins included.
        side: ``"right"``, ``"left"``, ``"above"`` (both above), ``"below"`` (both below),
            ``"corner"`` (reference above the top-right corner, value below the bottom-right one,
            both starting at the right edge: for a part with pins on every side; :func:`place_fields`
            sets them beside the body instead, where the pins leave room), or ``"auto"``:
            beside an upright part, reference above and value below a lying one.
    """
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if side == "auto":
        side = "right" if (y1 - y0) > (x1 - x0) else "split"
    if side in ("right", "left"):
        x, justify = (x1 + _TEXT_GAP, "left") if side == "right" else (x0 - _TEXT_GAP, "right")
        return (((x, cy - FONT), justify), ((x, cy + FONT), justify))
    if side == "split":
        return (((cx, y0 - _HALF_LINE), ""), ((cx, y1 + _HALF_LINE), ""))
    if side == "above":
        return (((cx, y0 - _HALF_LINE - 2 * FONT), ""), ((cx, y0 - _HALF_LINE), ""))
    if side == "below":
        return (((cx, y1 + _HALF_LINE), ""), ((cx, y1 + _HALF_LINE + 2 * FONT), ""))
    if side == "corner":
        return (((x1, y0 - _HALF_LINE), "left"), ((x1, y1 + _HALF_LINE), "left"))
    raise ValueError(f"fields side {side!r} is not auto, right, left, above, below or corner")


def place_fields(room: FieldRoom, side: str, *, reference: str, value: str) -> FieldSpots:
    """Where a unit's reference and value go: :func:`field_spots` on its box, except ``"corner"``, ``"above"`` and
    ``"below"``, which stand beside its body.

    ``"corner"`` (a part with pins on every side) sets the reference above a top corner of the body and the value
    below a bottom corner, pins left out of the box, so the text stands next to the part rather than past the ends
    of its pins: the right corners first (text running right from the body's right edge), then the left ones
    (running left from its left edge), each text by itself. ``"above"`` and ``"below"`` stack both lines off the
    body's top or bottom edge the same way, both at one spot: centred first, then from the right edge, then from the
    left, so a pin leaving that side pushes the stack aside rather than its outer line past
    :data:`~.lint.FIELD_DISTANCE`. A text whose box (KiCad's stroke font, :func:`~.lint.field_box`) would lie over
    a pin line of the room (:attr:`FieldRoom.pins`) at every spot, and a unit that draws no graphics, keep
    :func:`field_spots`'s spot on the box with the pins.

    Args:
        room: the unit's box, body and pin lines (:func:`field_room`).
        side: as :func:`field_spots` takes it.
        reference: the reference's text, whose width decides whether a top corner is clear.
        value: the value's text, whose width decides whether a bottom corner is clear.

    Raises:
        ValueError: ``side`` is not one of :func:`field_spots`'s sides.
    """
    placed = _placed_fields(room, side, reference=reference, value=value, kept=FieldShifts())
    return FieldSpots(reference=placed.reference.spot, value=placed.value.spot)


@dataclass(frozen=True)
class _CornerSpot:
    """Where a text stands before its shift, and the corner that is."""

    spot: Spot
    corner: Corner


@dataclass(frozen=True)
class _Placed:
    """A unit's reference and value as :func:`_placed_fields` sets them, each by name."""

    reference: _CornerSpot
    value: _CornerSpot

    def of(self, name: FieldName) -> _CornerSpot:
        """The text ``name``'s spot and corner."""
        return self.reference if name == FieldName.REFERENCE else self.value


#: The sides whose text stands beside the body, with the spots each tries in order; every other side keeps
#: field_spots' spots on the box.
_BESIDE_BODY: Mapping[str, tuple[Corner, ...]] = {
    "corner": (Corner.RIGHT, Corner.LEFT),
    "above": (Corner.CENTRE, Corner.RIGHT, Corner.LEFT),
    "below": (Corner.CENTRE, Corner.RIGHT, Corner.LEFT),
}


def _placed_fields(room: FieldRoom, side: str, *, reference: str, value: str, kept: FieldShifts) -> _Placed:
    """:func:`place_fields`'s spots with the corner each takes; a text ``kept`` names a corner for stands there."""
    box_reference, box_value = field_spots(room.box, side)
    order = _BESIDE_BODY.get(side)
    if order is None or room.body is None:
        return _Placed(_CornerSpot(box_reference, Corner.OUTSIDE), _CornerSpot(box_value, Corner.OUTSIDE))
    rows = _rows(room.body, side)
    texts = (
        _Text(reference, kept.corner(FieldName.REFERENCE), _beside(room.body, order, rows.reference), box_reference),
        _Text(value, kept.corner(FieldName.VALUE), _beside(room.body, order, rows.value), box_value),
    )
    # a corner text finds its corner alone; a stacked pair shares one spot, so its two lines stay one above the other
    groups = [texts[:1], texts[1:]] if side == "corner" else [texts]
    placed = [spot for group in groups for spot in _settle(group, room.pins)]
    return _Placed(reference=placed[0], value=placed[1])


@dataclass(frozen=True)
class _Rows:
    """The y of the reference's line and of the value's line beside a body."""

    reference: float
    value: float


def _rows(body: Box, side: str) -> _Rows:
    """The two text lines beside ``body`` for ``side``: one line off the edge, a stacked second one 2.54 mm on."""
    _, y0, _, y1 = body
    if side == "above":
        return _Rows(reference=y0 - _HALF_LINE - 2 * FONT, value=y0 - _HALF_LINE)
    if side == "below":
        return _Rows(reference=y1 + _HALF_LINE, value=y1 + _HALF_LINE + 2 * FONT)
    return _Rows(reference=y0 - _HALF_LINE, value=y1 + _HALF_LINE)


def _beside(body: Box, order: tuple[Corner, ...], y: float) -> dict[Corner, Spot]:
    """The spots on line ``y`` beside ``body``, in ``order``: centred, or from its right or left edge running out."""
    x0, _, x1, _ = body
    spots: dict[Corner, Spot] = {Corner.CENTRE: (((x0 + x1) / 2, y), ""), Corner.RIGHT: ((x1, y), "left")}
    spots[Corner.LEFT] = ((x0, y), "right")
    return {corner: spots[corner] for corner in order}


@dataclass(frozen=True)
class _Text:
    """A text to set beside the body: its spots there in the order they are tried, its spot on the box, and the
    corner a review's move keeps it at (None: never moved)."""

    text: str
    kept: Corner | None
    beside: Mapping[Corner, Spot]
    outside: Spot

    def at(self, corner: Corner) -> _CornerSpot:
        """The text at ``corner``."""
        return _CornerSpot(self.outside if corner is Corner.OUTSIDE else self.beside[corner], corner)

    def clear_at(self, corner: Corner, pins: tuple[PinLine, ...]) -> bool:
        """Whether the text at ``corner`` lies over none of ``pins``."""
        at, justify = self.beside[corner]
        box = field_box(FieldView(self.text, key(at), justify))
        return not any(line.under(box) for line in pins)


def _settle(texts: Sequence[_Text], pins: tuple[PinLine, ...]) -> list[_CornerSpot]:
    """Where each of ``texts`` stands: at the corner it keeps, else at the first spot where every text not kept
    lies over no pin line, else on the box."""
    free = [t for t in texts if t.kept is None]
    corner = next((c for c in texts[0].beside if all(t.clear_at(c, pins) for t in free)), Corner.OUTSIDE)
    return [t.at(t.kept or corner) for t in texts]
