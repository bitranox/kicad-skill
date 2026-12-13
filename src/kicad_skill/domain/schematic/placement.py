"""Rule-based placement on a sheet: name parts and anchors, and the grid positions follow from the readability rules.

A :class:`Layout` wraps one :class:`~kicad_skill.domain.schematic.sheet.Sheet` and draws through
it. Its helpers apply the rules of ``references/schematic-readability.md`` so a drawing script
names roles instead of coordinates:

* :meth:`Layout.chain` - series parts left to right on one line (signal flow), with columns of
  parts hanging from the line down to a ground bus, power symbols on the rails made inside the
  block, labels on the nets that leave it.
* :meth:`Layout.rail` and :meth:`Layout.shunt` - a horizontal wire of one net, and an upright
  part (or a series of them) between two such wires.
* :meth:`Layout.decouple` - capacitors beside a supply pin, the smallest nearest, each to ground.
* :meth:`Layout.pull` - a pull-up above, or a pull-down below, the line it pulls.
* :meth:`Layout.part`, :meth:`Layout.pins` and :meth:`Layout.edge_label` - an anchor part turned
  so named pins face named sides, its pins by side, and a label on a short stub at a block edge.
* :meth:`Layout.power_pin` - a pin on a power net to its power symbol on a stub.
* :meth:`Layout.frame` - a frame around everything the layout drew.

The netlist decides which pin of a part faces where (the pin on the incoming net faces the
source), so polarity follows the board: a diode's cathode and an electrolytic's + end up on the
net the netlist puts them on. Every helper refuses a point off the grid and a part whose body
or text would overlap something it placed earlier (:class:`OverlapError`), and returns what it
placed so the caller can continue from it.

The layout keeps its own record of what it placed, in the coordinates of the moment; call
``sheet.position_on_page()`` last, after the layout is done.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING, Literal

from kicad_skill.domain.schematic.geometry import GRID, Orientation, Point, key, on_grid, to_sheet
from kicad_skill.domain.schematic.lint import LabelView, label_box
from kicad_skill.domain.schematic.placement_nets import Hang, Link, Step, hang, plan_chain, plan_column, step_down
from kicad_skill.domain.schematic.placement_shapes import (
    CHAR_WIDTH,
    TEXT_HEIGHT,
    Box,
    Facing,
    choose_orientation,
    field_boxes,
    fields_for,
    outline,
    pin_facings,
    snap_up,
    text_box,
)
from kicad_skill.domain.schematic.sheet import field_room
from kicad_skill.domain.schematic.values import capacitance
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kicad_skill.domain.schematic.netlist import Part
    from kicad_skill.domain.schematic.sheet import Placed, Sheet
    from kicad_skill.domain.schematic.sheet_symbol import LabelShape
    from kicad_skill.domain.schematic.symbols import LibSymbol

__all__ = ["ByPin", "Facing", "Fit", "Hang", "Layout", "Line", "OverlapError", "Rail", "hang"]

_STEP = {"left": (-1.0, 0.0), "right": (1.0, 0.0), "up": (0.0, -1.0), "down": (0.0, 1.0)}
_LABEL_ROTATION = {"right": 0, "up": 90, "left": 180, "down": 270}
_POWER_FLAG = "power:PWR_FLAG"
_POWER_KINDS = frozenset({"power_in", "power_out"})
_CAPACITOR = re.compile(r"C\d")  # reference prefix of a capacitor
# A pin's electrical type -> the shape of the hierarchical label that carries its net off the sheet.
_SHAPE_OF_KIND: dict[str, LabelShape] = {
    "input": "input",
    "output": "output",
    "power_out": "output",
    "bidirectional": "bidirectional",
    "tri_state": "tri_state",
}
_FRAME_TITLE_ROOM = 3 * GRID  # the frame title sits 3 font heights below the frame's top edge
_TITLE_CHAR = 2.0  # width per character of the frame title (2 mm bold)
_TWO_PINS = 2
_SEARCH_STEPS = 200  # grid steps a helper looks along for a free place before it gives up


class OverlapError(ValueError):
    """A part, its text or a symbol would cover something the layout placed earlier."""


@dataclass(frozen=True)
class Rail:
    """A horizontal wire of net ``net`` at ``y`` from ``x0`` to ``x1``; parts hang from it."""

    net: str
    y: float
    x0: float
    x1: float


@dataclass(frozen=True)
class ByPin:
    """Where to place a part by one of its pins: pin ``pin`` (number or unique name) ends at ``at``.

    Examples:
        >>> ByPin("K", (10.16, 20.32)).pin
        'K'
    """

    pin: str
    at: Point


@dataclass(frozen=True)
class Fit:
    """Where a :meth:`Layout.chain` must meet the block around it; ``None`` lets the chain decide.

    Attributes:
        ground_y: the y of the ground symbol, to stand level with the ground symbols of a group
            beside the chain; the bus runs one ``gap`` above it. By default the bus runs one
            ``gap`` below the lowest part and the symbol one ``gap`` below the bus.
        end_x: the x of the last series part's pin on the line, to stand it in a column of the
            block (a connector at the block's edge, above a part of the row below); the line
            stretches to it and the parts before keep their places. By default one ``gap`` past
            the part or column before it.
        names: how a net with pins outside the chain is named. ``"label"`` puts a label on the
            line itself, which joins it to labels of the same name. ``"annotation"``,
            for a net the block around the chain continues by wire on this sheet, puts its name
            as text just above the line, with no stub and no connection.

    Examples:
        >>> Fit(end_x=60.96).ground_y is None
        True
    """

    ground_y: float | None = None
    end_x: float | None = None
    names: Literal["label", "annotation"] = "label"


@dataclass(frozen=True)
class Line:
    """What :meth:`Layout.chain` drew.

    Attributes:
        parts: every part it placed by reference, the hanging columns included.
        rails: each net drawn along the line by name, and the ground bus under its name.
        ground: the ground bus, if anything dropped to ground.
        flags: where each ``PWR_FLAG``'s wire leaves the line (with ``flags=True``), in the order drawn;
            the flag stands one ``gap`` off that point, at the free end of its wire.
        ground_symbol: where the bus's ground symbol sits, on its own wire one ``gap`` below the
            bus's last corner; ``None`` when nothing dropped to ground.
    """

    parts: Mapping[str, Placed]
    rails: Mapping[str, Rail]
    ground: Rail | None
    flags: tuple[Point, ...] = ()
    ground_symbol: Point | None = None


@dataclass(frozen=True)
class _Spot:
    placed: Placed
    box: Box  # body and pins
    room: Box  # body, pins and text
    facings: Mapping[str, Facing]


def _require_grid(*points: Point) -> None:
    for p in points:
        if not on_grid(p):
            raise ValueError(f"point ({number(p[0])}, {number(p[1])}) is off the 1.27 mm connection grid")


def _step(p: Point, side: Facing, length: float) -> Point:
    dx, dy = _STEP[side]
    return key((p[0] + dx * length, p[1] + dy * length))


def _snap_down(value: float) -> float:
    return -snap_up(-value)


def _union(boxes: Sequence[Box]) -> Box:
    room = boxes[0]
    for box in boxes[1:]:
        room = room.union(box)
    return room


def _reading(side: Facing) -> Facing:
    """The way a label's text runs at the end of a stub toward ``side``: level, so up and down read right."""
    return side if side in ("left", "right") else "right"


def _label_box(at: Point, side: Facing, width: float, *, local: str | None = None) -> Box:
    """The rough box of a label's text running from ``at`` toward ``side``.

    ``local`` names a local label: its text stands off the wire by the label offset ratio the
    builder writes, so a level one also claims the height KiCad's ink reaches (lint's
    :func:`label_box`, checked against KiCad's rendering).
    """
    far = _step(at, side, width)
    xs, ys = sorted((at[0], far[0])), sorted((at[1], far[1]))
    if side in ("up", "down"):
        return Box(xs[0] - TEXT_HEIGHT, ys[0], xs[1] + TEXT_HEIGHT, ys[1])
    box = Box(xs[0], ys[0] - TEXT_HEIGHT, xs[1], ys[1] + TEXT_HEIGHT)
    if local is None:
        return box
    ink = label_box(LabelView(local, at, _LABEL_ROTATION[side], hierarchical=False))
    return Box(box.x0, min(box.y0, ink[1]), box.x1, max(box.y1, ink[3]))


@dataclass
class _Run:
    """The state of a chain being drawn left to right."""

    y: float
    cursor: float  # right edge of everything placed so far
    pending: list[Point] = field(default_factory=lambda: [])  # line points of the net being drawn
    net: str | None = None
    drops: list[Point] = field(default_factory=lambda: [])  # where wires leave for the ground bus
    bottom: float = 0.0  # the lowest edge of anything in the block
    flags: bool = False  # put a PWR_FLAG on each net that needs one
    flagged: list[Point] = field(default_factory=lambda: [])  # where flags went
    names: str = "label"  # how a net leaving the chain is named: a label on the line, or an annotation
    label: Point | None = None  # where the label of the net being drawn sits on its line


class Layout:
    """Places parts on ``sheet`` by rule; remembers what it placed so it can refuse overlaps.

    Args:
        sheet: the sheet to draw on; the layout draws only through its public calls.
        gap: the clearance between neighbouring items and the length of a stub wire, in mm.
    """

    def __init__(self, sheet: Sheet, *, gap: float = 2 * GRID) -> None:
        if not on_grid((gap, 0.0)) or gap <= 0:
            raise ValueError(f"gap {number(gap)} is not a positive multiple of the 1.27 mm grid")
        self.sheet = sheet
        self.gap = gap
        self._spots: dict[tuple[str, int], _Spot] = {}
        self._taken: list[tuple[str, Box]] = []
        self._extent: Box | None = None
        self._power: dict[str, LibSymbol | None] = {}
        self._tagged: dict[Point, str] = {}  # where a label or power symbol ends its own wire

    # ---- bookkeeping -------------------------------------------------------------------------

    def _part(self, ref: str) -> Part:
        if ref not in self.sheet.netlist.parts:
            raise KeyError(f"{ref} is not in the netlist")
        return self.sheet.netlist.parts[ref]

    def _symbol(self, ref: str) -> LibSymbol:
        return self.sheet.library.load(self._part(ref).lib_id)

    def _grow(self, box: Box) -> None:
        self._extent = box if self._extent is None else self._extent.union(box)

    def _claim(self, owner: str, boxes: Sequence[Box]) -> None:
        for box in boxes:
            for other, taken in self._taken:
                if box.overlaps(taken):
                    raise OverlapError(
                        f"{owner} would overlap {other} near ({number(taken.x0)}, {number(taken.y0)}); "
                        "move one of them or leave more room"
                    )
        self._taken += [(owner, b) for b in boxes]
        for box in boxes:
            self._grow(box)

    def _wire(self, *points: Point) -> None:
        for p in points:
            if key(p) in self._tagged:
                raise ValueError(
                    f"{self._tagged[key(p)]} sits at ({number(p[0])}, {number(p[1])}) at the end of its own wire; "
                    "join the line beside it, so the label or symbol stays clear of the junction"
                )
        self.sheet.wire(*points)
        for a, b in pairwise(points):
            self._grow(Box(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])))

    def power_symbol(self, net: str) -> LibSymbol | None:
        """The ``power:`` library symbol named ``net``, or ``None`` when the library has none."""
        if net not in self._power:
            try:
                self._power[net] = self.sheet.library.load(f"power:{net}")
            except LookupError:
                self._power[net] = None
        return self._power[net]

    def _hangs_down(self, net: str) -> bool:
        symbol = self.power_symbol(net)
        return symbol is not None and symbol.body[3] <= 0  # library y is up: a ground symbol lies below its pin

    # ---- measuring and placing ---------------------------------------------------------------

    def _shapes(
        self, ref: str, orient: Orientation, at: Point, fields: str | None, unit: int = 1
    ) -> tuple[Box, list[Box], str]:
        symbol = self._symbol(ref)
        box = outline(symbol, at, orient, unit)
        sides: list[Facing] = [side for _, side in pin_facings(symbol, unit, at, orient).values()]
        chosen = fields or fields_for(sides, box)
        room = field_room(symbol, unit, at, orient)
        return box, field_boxes(room, chosen, reference=ref, value=self._part(ref).value), chosen

    def _origin(self, ref: str, orient: Orientation, pin: str, target: Point, unit: int = 1) -> Point:
        local = pin_facings(self._symbol(ref), unit, (0.0, 0.0), orient)[pin][0]
        return key((target[0] - local[0], target[1] - local[1]))

    def _room(self, ref: str, orient: Orientation, pin: str, target: Point) -> Box:
        """Body, pins and text of ``ref`` with ``pin`` at ``target``, without placing it."""
        box, texts, _ = self._shapes(ref, orient, self._origin(ref, orient, pin, target), None)
        return _union([box, *texts])

    def _place(self, ref: str, at: Point, orient: Orientation, *, unit: int = 1, fields: str | None = None) -> _Spot:
        _require_grid(at)
        box, texts, chosen = self._shapes(ref, orient, at, fields, unit)
        self._claim(ref, [box, *texts])
        placed = self.sheet.place(ref, at, orient=orient, unit=unit, fields=chosen)
        facings = pin_facings(self._symbol(ref), unit, at, orient)
        spot = _Spot(placed, box, _union([box, *texts]), {n: side for n, (_, side) in facings.items()})
        self._spots[(ref, unit)] = spot
        return spot

    def _tag(self, net: str, at: Point, side: Facing, *, label: Literal["local", "hierarchical"] = "local") -> None:
        """End ``net`` at ``at``: its power symbol (rotation 0), or a label whose text runs toward ``side``."""
        symbol = self.power_symbol(net)
        self._tagged[key(at)] = f"{'power symbol' if symbol is not None else 'label'} {net}"
        if symbol is not None:
            self.sheet.power(net, at)
            value = to_sheet(at, 0, symbol.fields.get("Value", (0.0, 0.0)))
            self._claim(f"power symbol {net}", [outline(symbol, at, Orientation()), text_box(value, "", net)])
            return
        side = _reading(side)
        rotation = _LABEL_ROTATION[side]
        extra = 2 * GRID if label == "hierarchical" else GRID
        if label == "hierarchical":
            self.sheet.hierarchical_label(net, at, rotation=rotation)
        else:
            self.sheet.label(net, at, rotation=rotation)
        local = None if label == "hierarchical" else net
        self._claim(f"label {net}", [_label_box(at, side, len(net) * CHAR_WIDTH + extra, local=local)])

    def _power_end(self, net: str, at: Point, side: Facing, *, level: tuple[str, float | None] = ("", None)) -> Point:
        """A stub from ``at`` to ``net``'s power symbol (supplies up, grounds down) or to a label toward ``side``.

        ``level`` names the pin and the symbol's y, when the stub is to run on to a set height.
        """
        if self.power_symbol(net) is not None:
            side = "down" if self._hangs_down(net) else "up"
        end = _step(at, side, self.gap)
        who, y = level
        if y is not None:
            _require_grid((end[0], y))
            if (y < end[1]) if side == "down" else (y > end[1]):
                raise ValueError(
                    f"{who}: {net} symbol at y {number(y)} would sit nearer the pin than "
                    f"the stub's end at {number(end[1])}"
                )
            end = (end[0], y)
        self._wire(at, end)
        self._tag(net, end, side)
        return end

    # ---- anchors -----------------------------------------------------------------------------

    def part(
        self,
        ref: str,
        at: Point | ByPin,
        *,
        facing: Mapping[str, Facing] | None = None,
        unit: int = 1,
        fields: str | None = None,
    ) -> Placed:
        """Place ``ref`` with its origin (or a pin, :class:`ByPin`) at ``at``, each pin of ``facing`` toward its side.

        Pins on a ground net are kept low when several orientations satisfy ``facing``; without
        ``facing`` the part keeps its library orientation. With
        ``fields`` left out, reference and value go to a side the part's pins do not use.

        Args:
            ref: the part.
            at: the symbol origin, on the grid; or ``ByPin(pin, point)`` to place the part by
                where that pin ends (a cathode on a line, an input on a wire end).
            facing: pin number or unique pin name -> ``"left"``, ``"right"``, ``"up"`` or ``"down"``.
            unit: the unit to place.
            fields: ``"auto"``, ``"right"``, ``"left"``, ``"above"``, ``"below"`` or ``"corner"``.

        Returns:
            The placed unit; ``placed["VCC"]`` is that pin's sheet position.

        Raises:
            KeyError: ``ref``, a pin of ``facing`` or the pin of ``at`` does not exist.
            ValueError: ``at`` is off the grid, or no orientation satisfies ``facing``.
            OverlapError: the part or its text would cover something placed earlier.
        """
        point = at.at if isinstance(at, ByPin) else at
        _require_grid(point)
        symbol = self._symbol(ref)
        asked: Mapping[str, Facing] = facing or {}
        want: dict[str, Facing] = {self._number(symbol, unit, pin): side for pin, side in asked.items()}
        low = [n for n, net in self._part(ref).pins.items() if self._hangs_down(net)]
        orient = choose_orientation(symbol, unit, want, low=[n for n in low if n in self._unit_pins(symbol, unit)])
        if isinstance(at, ByPin):
            point = self._origin(ref, orient, self._number(symbol, unit, at.pin), point, unit)
        return self._place(ref, point, orient, unit=unit, fields=fields).placed

    def wire(self, *points: Point) -> None:
        """A wire through ``points`` (each on the grid), counted in the room :meth:`frame` draws around.

        Use it, rather than the sheet's own ``wire``, for the connections a block draws by hand
        between what the layout placed (a branch to a pin, a bend into a connector).

        Raises:
            ValueError: a point is off the grid.
        """
        _require_grid(*points)
        self._wire(*points)

    @staticmethod
    def _unit_pins(symbol: LibSymbol, unit: int) -> set[str]:
        return {p.number for p in symbol.unit_pins(unit)}

    @staticmethod
    def _number(symbol: LibSymbol, unit: int, pin: str) -> str:
        pins = symbol.unit_pins(unit)
        if any(p.number == pin for p in pins):
            return pin
        named = [p.number for p in pins if p.name == pin]
        if len(named) != 1:
            raise KeyError(f"{symbol.lib_id} unit {unit} has {len(named)} pins named {pin!r}; use the pin number")
        return named[0]

    def _spot(self, ref: str, pin: str) -> tuple[_Spot, str]:
        """The unit of ``ref`` placed through this layout that holds ``pin``, and the pin's number."""
        symbol = self._symbol(ref)
        for (placed_ref, unit), spot in self._spots.items():
            if placed_ref == ref and pin in {*spot.facings, *(p.name for p in symbol.unit_pins(unit))}:
                return spot, self._number(symbol, unit, pin)
        raise KeyError(f"{ref} pin {pin!r} is not on a unit placed through this layout; place it with part() first")

    def pins(self, ref: str, side: Facing, *, unit: int = 1) -> list[str]:
        """The pin numbers of a unit placed through this layout that face ``side``, top to bottom or left to right.

        Raises:
            KeyError: that unit was not placed through this layout.
        """
        if (ref, unit) not in self._spots:
            raise KeyError(f"{ref} unit {unit} was not placed through this layout")
        spot = self._spots[(ref, unit)]
        axis = 1 if side in ("left", "right") else 0
        return sorted((n for n, s in spot.facings.items() if s == side), key=lambda n: spot.placed.pins[n][axis])

    def line_label(self, net: str, at: Point) -> None:
        """A local label for ``net`` on a line at ``at``, its text running right above the line.

        For the name of a line drawn between parts that also joins labels of the same name
        elsewhere on the sheet (an ISP header's pins): the label sits on the middle of the
        horizontal wire, with no stub, which would read as a branch to a part. Draw the wire
        through ``at`` as one piece; a point where two wires meet reads as a junction.

        Raises:
            ValueError: ``at`` is off the grid.
            OverlapError: the text would cover something this layout placed.
        """
        _require_grid(at)
        self._claim(f"label {net}", [_label_box(at, "right", len(net) * CHAR_WIDTH + GRID, local=net)])
        self.sheet.label(net, at)

    def annotate(self, value: str, at: Point) -> None:
        """Free text from ``at`` to the right, sitting on that point; it names, it never connects.

        Use it for a net's name inside a block, where a wire already carries the connection.

        Raises:
            ValueError: ``at`` is off the grid.
            OverlapError: the text would cover something this layout placed.
        """
        _require_grid(at)
        box = Box(at[0], at[1] - TEXT_HEIGHT, at[0] + len(value) * CHAR_WIDTH, at[1])
        self._claim(f"annotation {value}", [box])
        self.sheet.annotate(value, at)

    def edge_label(
        self,
        net: str,
        at: Point,
        side: Facing | None = None,
        *,
        hierarchical: bool = True,
        shape: LabelShape | None = None,
    ) -> Point:
        """A short stub from ``at`` toward ``side`` ending in a label for ``net``: where a net leaves the block.

        The label reads level: on a stub running up or down its text runs right.

        Args:
            net: the net; when ``at`` is a pin of a part placed through this layout, it must be that pin's net.
            at: where the stub starts: a pin or a wire end.
            side: the way the stub runs; by default the way the pin at ``at`` faces.
            hierarchical: a hierarchical label (the net leaves the sheet) or a local one.
            shape: the hierarchical label's shape, which decides the sheet pin's edge on the root;
                by default the pin's electrical type (input, output, bidirectional, tri-state,
                else passive), and passive for a point that is no pin.

        Returns:
            The label's point, the stub's far end.

        Raises:
            ValueError: ``at`` is off the grid, ``side`` is missing for a point that is no known
                pin, or ``net`` is not the net of the pin at ``at``.
        """
        _require_grid(at)
        pin = self._pin_at(at)
        if pin is not None and self._part(pin[0]).pins.get(pin[1]) != net:
            raise ValueError(f"{pin[0]} pin {pin[1]} is on net {self._part(pin[0]).pins.get(pin[1])}, not {net}")
        if side is None:
            if pin is None:
                raise ValueError(f"({number(at[0])}, {number(at[1])}) is no pin placed here; say which side")
            side = pin[2]
        end = _step(at, side, self.gap)
        self._wire(at, end)
        self._tagged[key(end)] = f"label {net}"
        if hierarchical:
            shape = shape or (self._shape(pin[0], pin[1]) if pin is not None else "passive")
            self.sheet.hierarchical_label(net, end, shape=shape, rotation=_LABEL_ROTATION[_reading(side)])
        else:
            self.sheet.label(net, end, rotation=_LABEL_ROTATION[_reading(side)])
        width = len(net) * CHAR_WIDTH + 2 * GRID
        self._claim(f"label {net}", [_label_box(end, _reading(side), width, local=None if hierarchical else net)])
        return end

    def _shape(self, ref: str, number_: str) -> LabelShape:
        """The hierarchical label shape matching the electrical type of pin ``number_`` of ``ref``."""
        return _SHAPE_OF_KIND.get(self._kind(ref, number_), "passive")

    def _kind(self, ref: str, number_: str) -> str:
        """The electrical type of pin ``number_`` of ``ref`` (passive when the symbol lacks the pin)."""
        return next((p.kind for p in self._symbol(ref).pins if p.number == number_), "passive")

    def _pin_at(self, at: Point) -> tuple[str, str, Facing] | None:
        for (ref, _), spot in self._spots.items():
            for n, p in spot.placed.pins.items():
                if key(p) == key(at):
                    return ref, n, spot.facings[n]
        return None

    def power_pin(
        self, ref: str, pin: str, *, around: Literal["left", "right"] | None = None, level: float | None = None
    ) -> Point:
        """Pin ``pin`` of ``ref`` to its net's power symbol on a stub: a ground symbol below, a supply above.

        From a pin facing left or right the stub first runs one ``gap`` outward, clear of the part's
        other pins, then turns to the symbol. A pin facing away from its symbol (a gate's enable
        tied low on top of the gate, a spare gate's enable tied high below it) is refused unless
        ``around`` names a side: the wire then leaves the pin one ``gap``, runs past the part's
        body and pins on that side, and the symbol stands there the right way up.

        ``level`` sets the symbol's y, so it stands level with the symbols of a group beside it:
        the stub runs on to that height. ``None`` keeps it one ``gap`` from where the stub turns.

        ``ref`` must have been placed with :meth:`part`.

        Returns:
            Where the power symbol sits.

        Raises:
            KeyError: ``ref`` holds no placed unit with ``pin``.
            ValueError: the pin's net has no symbol in the ``power`` library, or the pin faces away
                from its symbol and ``around`` is not given: the stub would run back over the
                pin into the part; or ``level`` is off the grid or nearer the pin than the stub's end.
            OverlapError: the symbol would cover something placed earlier.
        """
        spot, number_ = self._spot(ref, pin)
        net = self._part(ref).pins.get(number_, "")
        if self.power_symbol(net) is None:
            raise ValueError(f"{ref} pin {pin} is on net {net or '(none)'}, which has no power symbol")
        at, facing = spot.placed.pins[number_], spot.facings[number_]
        if facing == ("up" if self._hangs_down(net) else "down"):
            if around is None:
                raise ValueError(
                    f"{ref} pin {pin} on {net} faces {facing}; turn the part so it faces "
                    f"{'down' if facing == 'up' else 'up'} (part(..., facing={{{pin!r}: ...}})), "
                    "or pass around='left' or 'right'"
                )
            # past the part's text too: a field at the corner the wire turns around would sit on it
            room = spot.room
            bend = -snap_up(-(room.y0 - self.gap)) if facing == "up" else snap_up(room.y1 + self.gap)
            side = snap_up(room.x1 + self.gap) if around == "right" else -snap_up(-(room.x0 - self.gap))
            out = (at[0], bend)
            self._wire(at, out, (side, out[1]))
            return self._power_end(net, (side, out[1]), around, level=(f"{ref} pin {pin}", level))
        if facing in ("left", "right"):
            # straight up or down from the tip would run along the part's other pin tips (a
            # connector's neighbours) and could land on one; step out first, as decouple does
            out = _step(at, facing, self.gap)
            self._wire(at, out)
            at = out
        return self._power_end(net, at, facing, level=(f"{ref} pin {pin}", level))

    # ---- rails and shunts --------------------------------------------------------------------

    def rail(
        self,
        net: str,
        start: Point,
        end: Point,
        *,
        tag: Literal["left", "right"] | None = "right",
        hierarchical: bool = False,
    ) -> Rail:
        """A horizontal wire of ``net`` from ``start`` to ``end``, ending in its power symbol or a label.

        A net the KiCad ``power`` library has a symbol for ends in that symbol at the ``tag``
        end of the wire (a supply points up, a ground down); any other net ends in a label
        there, a hierarchical one when ``hierarchical`` is set. ``tag=None`` leaves both ends bare.

        Raises:
            ValueError: an end is off the grid, or ``start`` is not left of ``end`` at the same height.
        """
        _require_grid(start, end)
        a, b = key(start), key(end)
        if a[1] != b[1] or a[0] >= b[0]:
            raise ValueError(f"rail {net}: start {a} must be left of end {b} at the same height")
        self._wire(a, b)
        if tag is not None:
            self._tag(net, b if tag == "right" else a, tag, label="hierarchical" if hierarchical else "local")
        return Rail(net, a[1], a[0], b[0])

    def shunt(self, refs: str | Sequence[str], *, x: float, top: Rail, bottom: Rail) -> list[Placed]:
        """Upright parts in series between rail ``top`` and rail ``bottom`` at ``x``, wired to both.

        Each part is turned so the pin on the net above it faces up: a TVS diode's cathode and an
        electrolytic's + face the supply when the netlist connects them so.

        Raises:
            ValueError: ``x`` is off the grid or outside a rail, the rails are too close for the
                parts, or the parts do not lead from ``top.net`` to ``bottom.net``.
            OverlapError: a part or its text would cover something placed earlier.
        """
        _require_grid((x, top.y), (x, bottom.y))
        for rail in (top, bottom):
            if not rail.x0 <= x <= rail.x1:
                raise ValueError(f"x {number(x)} is outside rail {rail.net} ({number(rail.x0)} to {number(rail.x1)})")
        steps = plan_column(
            self.sheet.netlist, (refs,) if isinstance(refs, str) else refs, top_net=top.net, bottom_net=bottom.net
        )
        height = self._column_height(steps)
        if top.y + 2 * self.gap + height > bottom.y:
            raise ValueError(
                f"rails {top.net} and {bottom.net} are {number(bottom.y - top.y)} mm apart; the parts need "
                f"{number(height + 2 * self.gap)} mm"
            )
        placed, first, last = self._column(steps, x, key((x, top.y + self.gap))[1])
        self._wire((x, top.y), first)
        self._wire(last, (x, bottom.y))
        return placed

    def _column_orients(self, steps: Sequence[Step]) -> list[Orientation]:
        return [choose_orientation(self._symbol(s.ref), 1, {s.top: "up", s.bottom: "down"}) for s in steps]

    def _column_height(self, steps: Sequence[Step]) -> float:
        lengths: list[float] = []
        for step, orient in zip(steps, self._column_orients(steps), strict=True):
            facings = pin_facings(self._symbol(step.ref), 1, (0.0, 0.0), orient)
            lengths.append(facings[step.bottom][0][1] - facings[step.top][0][1])
        return sum(lengths) + self.gap * (len(lengths) - 1)

    def _column_room(self, steps: Sequence[Step], top_y: float) -> Box:
        """Body, pins and text of a column at x 0 whose first top pin is at ``top_y``."""
        boxes: list[Box] = []
        y = top_y
        for step, orient in zip(steps, self._column_orients(steps), strict=True):
            boxes.append(self._room(step.ref, orient, step.top, (0.0, y)))
            facings = pin_facings(self._symbol(step.ref), 1, (0.0, 0.0), orient)
            y += facings[step.bottom][0][1] - facings[step.top][0][1] + self.gap
        return _union(boxes)

    def _column(self, steps: Sequence[Step], x: float, top_y: float) -> tuple[list[Placed], Point, Point]:
        """Place a column with its first top pin at ``(x, top_y)``; returns the parts, first top and last bottom pin."""
        placed: list[Placed] = []
        target: Point = (x, top_y)
        for step, orient in zip(steps, self._column_orients(steps), strict=True):
            spot = self._place(step.ref, self._origin(step.ref, orient, step.top, target), orient)
            if placed:
                self._wire(placed[-1].pins[steps[len(placed) - 1].bottom], spot.placed.pins[step.top])
            placed.append(spot.placed)
            target = _step(spot.placed.pins[step.bottom], "down", self.gap)
        return placed, placed[0].pins[steps[0].top], placed[-1].pins[steps[-1].bottom]

    # ---- chains ------------------------------------------------------------------------------

    def chain(
        self,
        items: Sequence[str | Hang],
        *,
        start: Point,
        ground: str = "GND",
        flags: bool = False,
        fit: Fit | None = None,
    ) -> Line:
        """Series parts left to right on one line, with columns hanging from it down to a ground bus.

        Each part is turned so its pin on the incoming net faces left and its pin on the
        outgoing net faces right, both on the line; its ground pins drop to the ground bus drawn
        below the whole block. After a part, a :func:`hang` group puts upright columns on the
        net leaving it, left to right. A net of the line that the ``power`` library has a symbol
        for gets that symbol on a stub just after the part that drives it; any other net with
        pins outside this chain gets a label on the line there. The ground symbol hangs under the
        bus's last column. Every distance follows from the parts' sizes and ``gap``.

        Args:
            items: references of the series parts, each optionally followed by a ``hang(...)``.
            start: where the line starts: the first part's input pin, or its output pin when it
                has no input (a connector).
            ground: the ground net.
            flags: put a ``PWR_FLAG`` on each net of the line, and on the ground bus, that holds a
                power input (a pin, or the power symbol drawn for it) and no power output, so ERC
                finds it driven: on the line at the first column whose tee leaves room above it,
                on the ground bus at its left end pointing down. Use it on the one sheet where such
                a net enters the design (through a connector); a net driven on another sheet needs
                no flag here.
            fit: the ground bus's height, the last part's column and how the nets leaving the
                chain are named: where the chain must meet the block around it (:class:`Fit`).

        Returns:
            The parts placed, the line's nets, the ground bus and where the flags went.

        Raises:
            KeyError: a reference is not in the netlist.
            ValueError: ``start`` is off the grid, the chain does not follow the netlist (see
                :func:`~kicad_skill.domain.schematic.placement_nets.plan_chain`), a ground pin faces up,
                ``fit.ground_y`` is off the grid or above the lowest place the bus can go, or
                ``fit.end_x`` is off the grid, given for a chain of one series part, or left of where
                the last part can go.
            OverlapError: something would cover a part placed earlier.
        """
        fit = fit or Fit()
        if fit.names not in ("label", "annotation"):
            raise ValueError(f"names {fit.names!r} is not one of 'label', 'annotation'")
        ground_level, end_x = fit.ground_y, fit.end_x
        _require_grid(start, (start[0], start[1] if ground_level is None else ground_level))
        if end_x is not None:
            _require_grid((end_x, start[1]))
        links = plan_chain(self.sheet.netlist, items, ground=ground)
        if end_x is not None and len(links) == 1:
            raise ValueError(f"end_x places the last of several series parts; {links[0].ref} is the only one")
        block = {link.ref for link in links} | {s.ref for link in links for c in link.columns for s in c}
        run = _Run(y=start[1], cursor=start[0], bottom=start[1], flags=flags, names=fit.names)
        parts: dict[str, Placed] = {}
        rails: dict[str, Rail] = {}
        for i, link in enumerate(links):
            at_x = end_x if i == len(links) - 1 else None
            spot = self._chain_part(link, run, start if i == 0 else None, rails, at_x=at_x)
            parts[link.ref] = spot.placed
            self._chain_grounds(link, spot, run)
            if link.out_pin is not None and link.out_net is not None:
                run.pending, run.net = [spot.placed.pins[link.out_pin]], link.out_net
                self._chain_tag(run, block)
                for steps in self._column_order(link, links[i + 1] if i + 1 < len(links) else None):
                    parts.update(self._chain_column(steps, run))
                if run.flags and self._needs_flag(link.out_net):
                    # each column added its tee as the line's latest point
                    self._chain_flag(run, run.pending[len(run.pending) - len(link.columns) :])
        self._close(run, rails)
        bus, symbol = self._bus(run, ground, ground_level) if run.drops else (None, None)
        if bus is not None:
            rails[ground] = bus
        return Line(parts, rails, bus, tuple(run.flagged), symbol)

    def _column_order(self, link: Link, after: Link | None) -> tuple[tuple[Step, ...], ...]:
        """``link``'s columns with its single capacitors reordered so the smallest sits nearest the part they serve.

        They serve the part driving the net when its pin there is a power pin (a regulator's
        output), else the next part when its pin is (a regulator's input); otherwise, and with
        ``keep_order``, the columns stay as given. Other columns keep their places; capacitors
        whose value cannot be read go farthest out.
        """
        columns = link.columns
        side = self._served(link, after)
        slots = [i for i, column in enumerate(columns) if len(column) == 1 and _CAPACITOR.match(column[0].ref)]
        if link.keep_order or side is None or len(slots) < _TWO_PINS:
            return columns
        nearest_first = sorted((columns[i] for i in slots), key=lambda column: self._size_order(column[0].ref))
        caps = nearest_first if side == "driver" else nearest_first[::-1]
        ordered = list(columns)
        for slot, column in zip(slots, caps, strict=True):
            ordered[slot] = column
        return tuple(ordered)

    def _served(self, link: Link, after: Link | None) -> Literal["driver", "consumer"] | None:
        """Which neighbour of ``link``'s output net its decoupling capacitors serve, if either."""
        if link.out_pin is not None and self._kind(link.ref, link.out_pin) in _POWER_KINDS:
            return "driver"
        if after is not None and after.in_pin is not None and self._kind(after.ref, after.in_pin) in _POWER_KINDS:
            return "consumer"
        return None

    def _next_x(self, run: _Run, left: float) -> float:
        """The first grid x for an item reaching ``-left`` mm left of its x, clear of everything before it."""
        last = run.pending[-1][0] if run.pending else run.cursor
        return snap_up(max(run.cursor + self.gap - left, last + self.gap))

    def _chain_part(
        self, link: Link, run: _Run, start: Point | None, rails: dict[str, Rail], *, at_x: float | None = None
    ) -> _Spot:
        """Place ``link``'s part on the line: at ``start``, at ``at_x``, or one gap past what came before."""
        want: dict[str, Facing] = {}
        if link.in_pin is not None:
            want[link.in_pin] = "left"
        if link.out_pin is not None:
            want[link.out_pin] = "right"
        anchor = link.in_pin or link.out_pin
        if anchor is None:
            raise ValueError(f"{link.ref} has no pin on the chain's line")
        orient = choose_orientation(self._symbol(link.ref), 1, want, level=list(want), low=link.ground_pins)
        if start is None:
            room = self._room(link.ref, orient, anchor, (0.0, run.y))
            start = (self._next_x(run, room.x0), run.y)
            if at_x is not None and at_x < start[0]:
                where = f"{number(at_x)} lies left of where {link.ref} can go ({number(start[0])})"
                raise ValueError(f"{link.ref}: end_x {where}")
            if at_x is not None:
                start = (at_x, run.y)
        spot = self._place(link.ref, self._origin(link.ref, orient, anchor, start), orient)
        if link.in_pin is not None and run.pending:
            run.pending.append(spot.placed.pins[link.in_pin])
            self._close(run, rails)
        run.cursor = max(run.cursor, spot.room.x1)
        run.bottom = max(run.bottom, spot.room.y1)
        return spot

    def _close(self, run: _Run, rails: dict[str, Rail]) -> None:
        """Draw the line of the net in progress through its points."""
        points = list(run.pending)
        if run.label is not None and points and run.label[0] > points[-1][0]:
            points.append(run.label)  # nothing on the line past the label: the line ends there
        if run.net is not None and len(points) > 1:
            self._wire(*points)
            rails[run.net] = Rail(run.net, run.y, points[0][0], points[-1][0])
        run.pending, run.net, run.label = [], None, None

    def _needs_flag(self, net: str) -> bool:
        """True when ERC would find ``net`` undriven: a power input (pin or power symbol) and no power output."""
        kinds = {self._kind(ref, pin) for ref, pin in self.sheet.netlist.nets.get(net, ())}
        return ("power_in" in kinds or self.power_symbol(net) is not None) and "power_out" not in kinds

    def _flag(self, net: str, at: Point, rotation: int) -> bool:
        """A ``PWR_FLAG`` on a wire one ``gap`` long off ``at``, if wire, flag and text cover nothing; whether it went.

        The flag stands at the wire's free end, as a power symbol stands at the end of its stub, so ``at`` (a tee,
        a bend, the middle of the line) shows a junction dot and the flag sits on none of them.
        """
        symbol = self.sheet.library.load(_POWER_FLAG)
        end = to_sheet(at, rotation, (0.0, self.gap))  # library y up: toward the flag's graphic
        value = to_sheet(end, rotation, symbol.fields.get("Value", (0.0, 0.0)))
        stub = Box(min(at[0], end[0]), min(at[1], end[1]), max(at[0], end[0]), max(at[1], end[1]))
        try:
            self._claim(
                f"power flag on {net}",
                [stub, outline(symbol, end, Orientation(rotation)), text_box(value, "", "PWR_FLAG")],
            )
        except OverlapError:
            return False
        self.sheet.power_flag(at, rotation=rotation, stub=self.gap)
        self._tagged[key(end)] = "power flag"
        self._grow(stub)
        return True

    def _chain_flag(self, run: _Run, taps: Sequence[Point]) -> None:
        """The line's ``PWR_FLAG``: on the first column tee with room above it, else on its own spot on the line."""
        net = run.net or ""
        spot = next((at for at in taps if self._flag(net, at, 0)), None)
        if spot is None:
            body = self.sheet.library.load(_POWER_FLAG).body
            half = (body[2] - body[0]) / 2
            spot = (self._next_x(run, -half), run.y)
            run.pending.append(spot)
            if not self._flag(net, spot, 0):
                raise OverlapError(f"no room for a PWR_FLAG on {net}; place it with Sheet.power_flag")
            run.cursor = max(run.cursor, spot[0] + max(half, len("PWR_FLAG") * CHAR_WIDTH / 2))
        run.flagged.append(spot)

    def _chain_grounds(self, link: Link, spot: _Spot, run: _Run) -> None:
        for pin in link.ground_pins:
            point, side = spot.placed.pins[pin], spot.facings[pin]
            if side == "up":
                raise ValueError(f"{link.ref} pin {pin} on the ground net faces up; place that part with part()")
            if side != "down":
                end = _step(point, side, self.gap)
                self._wire(point, end)
                point = end
                run.cursor = max(run.cursor, point[0])
            run.drops.append(point)

    def _chain_tag(self, run: _Run, block: set[str]) -> None:
        """A power symbol on a stub, or a label, right after the part that drives the line's net."""
        net = run.net or ""
        symbol = self.power_symbol(net)
        if symbol is not None:
            half = max(symbol.body[2] - symbol.body[0], len(net) * CHAR_WIDTH) / 2
            point = (self._next_x(run, -half), run.y)
            run.pending.append(point)
            self._power_end(net, point, "up")
            run.cursor = max(run.cursor, point[0] + half)
        elif any(ref not in block for ref, _ in self.sheet.netlist.nets.get(net, ())) and run.names == "annotation":
            # a name only: text a grid step above the line, no tee for it
            point = (self._next_x(run, 0.0), run.y - GRID)
            self.annotate(net, point)
            run.cursor = max(run.cursor, point[0] + len(net) * CHAR_WIDTH + GRID)
        elif any(ref not in block for ref, _ in self.sheet.netlist.nets.get(net, ())):
            # the label sits on the line itself, its text above it; a stub would read as a branch
            point = (self._next_x(run, 0.0), run.y)
            self.line_label(net, point)
            run.label = point
            run.cursor = max(run.cursor, point[0] + len(net) * CHAR_WIDTH + GRID)

    def _chain_column(self, steps: Sequence[Step], run: _Run) -> dict[str, Placed]:
        top_y = key((0.0, run.y + self.gap))[1]
        room = self._column_room(steps, top_y)
        x = self._next_x(run, room.x0)
        point = (x, run.y)
        run.pending.append(point)
        placed, first, last = self._column(steps, x, top_y)
        self._wire(point, first)
        run.drops.append(last)
        run.cursor = max(run.cursor, x + room.x1)
        run.bottom = max(run.bottom, room.y1)
        return {step.ref: p for step, p in zip(steps, placed, strict=True)}

    def _bus(self, run: _Run, ground: str, level: float | None) -> tuple[Rail, Point]:
        """The ground bus under the block: every drop wired down to it, the ground symbol under its last drop.

        The symbol hangs straight below the rightmost column, so a reader sees which part it
        grounds; a stub past that column would set it beside the parts instead. It hangs on a
        wire of its own one ``gap`` below the bus, so the corner where the last drop meets the
        bus is a junction on wires and the symbol stays clear of it. ``level`` is the symbol's y.

        Returns:
            The bus, and where its ground symbol sits.
        """
        xs = sorted(p[0] for p in run.drops)
        if len(set(xs)) != len(xs):
            raise ValueError(f"two wires would drop to {ground} at the same x; give the parts more room")
        y = snap_up(max(run.bottom, *(p[1] for p in run.drops)) + self.gap)
        if level is not None:
            if level - self.gap < y:
                raise ValueError(
                    f"{ground} symbol at y {number(level)} would put the bus above the chain's parts "
                    f"(lowest the symbol can go: {number(y + self.gap)})"
                )
            y = key((0.0, level - self.gap))[1]
        for p in run.drops:
            self._wire(p, (p[0], y))
        end = key((xs[-1], y))
        if len(xs) > 1:
            self._wire(*[(x, y) for x in xs])
        symbol = key(self._power_end(ground, end, "down"))
        if run.flags and self._needs_flag(ground):
            if not self._flag(ground, (xs[0], y), 180):
                raise OverlapError(f"no room for a PWR_FLAG under the {ground} bus; place it with Sheet.power_flag")
            run.flagged.append((xs[0], y))
        return Rail(ground, y, xs[0], end[0]), symbol

    # ---- decoupling and pulls ----------------------------------------------------------------

    def decouple(
        self,
        ref: str,
        pin: str,
        caps: Sequence[str],
        *,
        side: Literal["left", "right"] = "right",
        ground_level: float | None = None,
    ) -> list[Placed]:
        """Capacitors beside supply pin ``pin`` of ``ref``, wired pin -> capacitor -> ground symbol.

        The smallest capacitance goes nearest the pin (the 100 nF first, then the bulk
        capacitor); values that cannot be read keep their order after the others. A pin facing
        up gets a stub up, its supply symbol there and the capacitors in a row toward ``side``,
        beyond the part's outline; a pin facing left or right gets a stub out, the supply
        symbol on a stub up from there, and the capacitors further out. Each capacitor takes
        the nearest grid place where it, its text and its ground symbol cover nothing. ``ref`` must have been
        placed with :meth:`part` (any unit; the one holding ``pin`` is used). ``ground_level`` sets the
        y of every capacitor's ground symbol, to stand level with the symbols beside it; the
        capacitors stay at the pin, only their ground wires run on down.

        Returns:
            The capacitors, nearest first.

        Raises:
            KeyError: ``ref`` holds no placed unit with ``pin``, or a capacitor is not in the netlist.
            ValueError: ``pin`` is on no net or faces down, a capacitor is not a two-pin part on its net, or
                ``ground_level`` is off the grid or nearer a capacitor than its own stub would end.
            OverlapError: something would cover a part placed earlier.
        """
        spot, pin_number = self._spot(ref, pin)
        net = self._part(ref).pins.get(pin_number)
        facing = spot.facings[pin_number]
        if net is None or facing == "down":
            raise ValueError(f"{ref} pin {pin}: decoupling needs a pin on a net that faces up, left or right")
        toward: Literal["left", "right"] = side if facing == "up" else ("left" if facing == "left" else "right")
        corner = _step(spot.placed.pins[pin_number], facing, self.gap)
        self._wire(spot.placed.pins[pin_number], corner)
        # the supply symbol on a stub of its own above the corner, where the capacitors' wire leaves
        self._power_end(net, corner, "up")
        edge = spot.box.x1 if toward == "right" else spot.box.x0
        nearest = max(edge, corner[0]) if toward == "right" else min(edge, corner[0])
        placed, points = self._cap_row(sorted(caps, key=self._size_order), net, corner, toward, (nearest, ground_level))
        self._wire(corner, *points)
        return placed

    def _clear_x(self, rooms: Sequence[Box], x: float, direction: int) -> float:
        """The first grid x from ``x`` on, stepping ``direction``, where ``rooms`` moved there cover nothing.

        Raises:
            OverlapError: no such x within the search range.
        """
        for step in range(_SEARCH_STEPS):
            candidate = key((x + direction * step * GRID, 0.0))[0]
            moved = [room.moved(candidate, 0.0) for room in rooms]
            if not any(m.overlaps(taken) for m in moved for _, taken in self._taken):
                return candidate
        raise OverlapError(f"no free place within {number(_SEARCH_STEPS * GRID)} mm of x {number(x)}")

    def _end_room(self, net: str, y: float) -> Box:
        """Room at x 0 for the stub down from ``y`` and the symbol or label ending ``net`` there."""
        symbol = self.power_symbol(net)
        width = max(symbol.body[2] - symbol.body[0], len(net) * CHAR_WIDTH) if symbol else 2 * TEXT_HEIGHT
        depth = self.gap + (symbol.body[3] - symbol.body[1] + 2 * TEXT_HEIGHT if symbol else len(net) * CHAR_WIDTH)
        return Box(-width / 2, y, width / 2, y + depth)

    def _size_order(self, ref: str) -> tuple[bool, float]:
        farads = capacitance(self._part(ref).value)
        return farads is None, farads or 0.0

    def _cap_row(
        self,
        caps: Sequence[str],
        net: str,
        corner: Point,
        toward: Literal["left", "right"],
        start: tuple[float, float | None],
    ) -> tuple[list[Placed], list[Point]]:
        """``start`` is the x the row starts from and the ground symbols' y (``None``: one gap below each cap)."""
        cursor, ground_level = start
        placed: list[Placed] = []
        points: list[Point] = []
        top_y = key((0.0, corner[1] + self.gap))[1]
        for cap in caps:
            step = step_down(self.sheet.netlist, cap, net)
            room = self._column_room((step,), top_y)
            ground = self._end_room(self._part(cap).pins[step.bottom], room.y1)
            x = snap_up(cursor + self.gap - room.x0) if toward == "right" else _snap_down(cursor - self.gap - room.x1)
            x = self._clear_x([room, ground], x, 1 if toward == "right" else -1)
            parts, first, last = self._column((step,), x, top_y)
            points.append((x, corner[1]))
            self._wire(points[-1], first)
            self._power_end(self._part(cap).pins[step.bottom], last, "down", level=(cap, ground_level))
            cursor = x + room.x1 if toward == "right" else x + room.x0
            placed += parts
        return placed, points

    def pull(self, ref: str, at: Point) -> Placed:
        """Resistor ``ref`` pulling the line at ``at``: above it to a supply, below it to a ground.

        The pin on a net of the ``power`` library is the rail side; whether that symbol is a
        supply or a ground decides above or below. ``at`` is a point of the pulled line (a wire
        end, a point on a wire, or a pin); a stub runs from it to the resistor, and the rail pin
        gets its power symbol on a stub. From a pin facing left or right, of a part placed through
        this layout, the stub first runs one ``gap`` outward, clear of that part.

        Raises:
            KeyError: ``ref`` is not in the netlist.
            ValueError: ``at`` is off the grid, or ``ref`` does not have two connected pins with
                exactly one on a power net.
            OverlapError: the resistor or its text would cover something placed earlier.
        """
        _require_grid(at)
        part = self._part(ref)
        pin = self._pin_at(at)
        if pin is not None and pin[2] in ("left", "right"):
            out = _step(at, pin[2], self.gap)  # clear of the part the pin belongs to
            self._wire(at, out)
            at = out
        rail_pins = [n for n, net in part.pins.items() if self.power_symbol(net) is not None]
        if len(part.pins) != _TWO_PINS or len(rail_pins) != 1:
            raise ValueError(f"{ref}: a pull needs two connected pins, exactly one on a power net")
        rail_pin = rail_pins[0]
        line_pin = next(n for n in part.pins if n != rail_pin)
        down = self._hangs_down(part.pins[rail_pin])
        want: dict[str, Facing] = {line_pin: "up", rail_pin: "down"} if down else {rail_pin: "up", line_pin: "down"}
        orient = choose_orientation(self._symbol(ref), 1, want)
        target = _step(at, "down" if down else "up", self.gap)
        spot = self._place(ref, self._origin(ref, orient, line_pin, target), orient)
        self._wire(at, spot.placed.pins[line_pin])
        self._power_end(part.pins[rail_pin], spot.placed.pins[rail_pin], "down" if down else "up")
        return spot.placed

    # ---- framing -----------------------------------------------------------------------------

    def frame(self, title: str) -> Box:
        """A dashed frame titled ``title`` around everything this layout drew, on the grid.

        Raises:
            ValueError: the layout has drawn nothing yet.
        """
        if self._extent is None:
            raise ValueError("the layout has drawn nothing to frame yet")
        e = self._extent
        left = _snap_down(e.x0 - self.gap)
        top = _snap_down(e.y0 - self.gap - _FRAME_TITLE_ROOM)
        right = snap_up(max(e.x1 + self.gap, left + len(title) * _TITLE_CHAR + 2 * GRID))
        bottom = snap_up(e.y1 + self.gap)
        self.sheet.frame((left, top), (right, bottom), title)
        return Box(left, top, right, bottom)
