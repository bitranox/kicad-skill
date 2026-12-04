"""A child sheet as drawn on the root: a box with one sheet pin per hierarchical label of the child.

KiCad connects a sheet pin to the hierarchical label of the same name on the sheet it leads
into. The pins are laid out here: inputs (and passive pins) on the left edge, outputs,
bidirectional and tri-state pins on the right edge, each edge from the top down, one pin per
2.54 mm, so every pin lies on the 1.27 mm connection grid when the box does.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal, get_args

from kicad_skill.domain.schematic.geometry import GRID, Point, key, on_grid
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["SHAPES", "LabelShape", "SheetLayout", "SheetPin", "SheetSymbol", "Side", "lay_out_pins", "name_problems"]

LabelShape = Literal["input", "output", "bidirectional", "tri_state", "passive"]
Side = Literal["left", "right"]
SHAPES: tuple[LabelShape, ...] = get_args(LabelShape)

_PITCH = 2 * GRID  # between neighbouring sheet pins, and from the top edge to the first one
_MIN_WIDTH = 25.4
_MIN_HEIGHT = 10.16
_LEFT_SHAPES: frozenset[str] = frozenset({"input", "passive"})


@dataclass(frozen=True)
class SheetPin:
    """One pin of a sheet symbol: its name, its hierarchical label's shape, its edge and its point."""

    name: str
    shape: LabelShape
    side: Side
    at: Point


@dataclass(frozen=True)
class SheetLayout:
    """How a sheet symbol's box is laid out when the defaults do not suit.

    Attributes:
        size: the box's width and height on the grid; by default 25.4 mm wide and just tall
            enough for its pins.
        sides: moves the named sheet pins to the ``"left"`` or ``"right"`` edge; by default
            inputs and passive pins go left, outputs, bidirectional and tri-state pins right.
    """

    size: Point | None = None
    sides: Mapping[str, Side] = field(default_factory=lambda: {})


class SheetSymbol:
    """A child sheet's box on the root; ``symbol["VIN"]`` is the point of its sheet pin ``VIN``.

    Attributes:
        name: the sheet's name, shown above the box; KiCad prefixes the sheet's local nets with it.
        file: the ``.kicad_sch`` file of the sheet, beside the root file.
        at: the box's top-left corner.
        size: the box's width and height.
        pins: the sheet pins in the order of the child's hierarchical labels.
    """

    def __init__(self, *, name: str, file: str, at: Point, size: Point, pins: list[SheetPin]) -> None:
        self.name, self.file = name, file
        self.at, self.size = key(at), key(size)
        self.pins = list(pins)

    def __getitem__(self, pin: str) -> Point:
        for p in self.pins:
            if p.name == pin:
                return p.at
        listing = ", ".join(p.name for p in self.pins)
        raise KeyError(f"{self.name} has no sheet pin {pin!r}; it has: {listing}")

    def move(self, shift: Point) -> None:
        """Move the box and its pins by ``shift``."""
        self.at = key((self.at[0] + shift[0], self.at[1] + shift[1]))
        self.pins = [replace(p, at=key((p.at[0] + shift[0], p.at[1] + shift[1]))) for p in self.pins]


def _sides(labels: Mapping[str, LabelShape], sides: Mapping[str, Side]) -> dict[str, Side]:
    unknown = sorted(set(sides) - set(labels))
    if unknown:
        raise ValueError(f"sides name {', '.join(unknown)}, which the sheet has no hierarchical label for")
    return {name: sides.get(name, "left" if shape in _LEFT_SHAPES else "right") for name, shape in labels.items()}


def _size(placed: dict[str, Side], size: Point | None) -> Point:
    rows = max([list(placed.values()).count(side) for side in ("left", "right")])
    height = (rows + 1) * _PITCH
    if size is None:
        return (_MIN_WIDTH, max(_MIN_HEIGHT, height))
    if not on_grid(size):
        raise ValueError(f"size ({number(size[0])}, {number(size[1])}) is off the 1.27 mm connection grid")
    if size[1] < height - 1e-9:
        raise ValueError(f"the sheet symbol needs at least {number(height)} mm of height for {rows} pins on one side")
    return size


def lay_out_pins(
    labels: Mapping[str, LabelShape], *, at: Point, layout: SheetLayout | None = None
) -> tuple[Point, list[SheetPin]]:
    """The box size and the sheet pins for a sheet whose hierarchical labels are ``labels``.

    Args:
        labels: each hierarchical label's name and shape; each edge takes its pins in this order.
        at: the box's top-left corner, on the grid.
        layout: a size or pin sides other than the defaults.

    Raises:
        ValueError: ``at`` or the size is off the grid, the size is too low for the pins, or
            the sides name a pin the sheet has no hierarchical label for.
    """
    if not on_grid(at):
        raise ValueError(f"sheet symbol at ({number(at[0])}, {number(at[1])}) is off the 1.27 mm connection grid")
    layout = layout or SheetLayout()
    placed = _sides(labels, layout.sides)
    width, height = _size(placed, layout.size)
    rows = {"left": 0, "right": 0}
    pins: list[SheetPin] = []
    for name, side in placed.items():
        rows[side] += 1
        x = at[0] if side == "left" else at[0] + width
        pins.append(SheetPin(name, labels[name], side, key((x, at[1] + rows[side] * _PITCH))))
    return key((width, height)), pins


def name_problems(sheet: str, pins: list[SheetPin], labels: Mapping[str, LabelShape]) -> list[str]:
    """Every hierarchical label of ``sheet`` with no sheet pin, and every sheet pin with no label.

    Args:
        sheet: the sheet's name.
        pins: the pins of its sheet symbol on the root.
        labels: its hierarchical labels by name.
    """
    names = {p.name for p in pins}
    problems = [f"sheet {sheet}: hierarchical label {n} has no sheet pin on the root" for n in labels if n not in names]
    problems += [
        f"root sheet: sheet pin {sheet}/{p.name} has no hierarchical label on sheet {sheet}"
        for p in pins
        if p.name not in labels
    ]
    return problems
