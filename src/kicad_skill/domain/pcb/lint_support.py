"""What the board lint's two rule sets share: the limits, how a part is recognised, how a finding names things.

:mod:`kicad_skill.domain.pcb.lint` (the geometry rules) and :mod:`kicad_skill.domain.pcb.role_lint`
(the rules that need :class:`~kicad_skill.domain.pcb.roles.Roles`) both import from here, so neither
imports the other's rules.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import FootprintView, PadView, Side
from kicad_skill.domain.pcb.polygon import polygon_inside, polygons_overlap

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.polygon import Point, Polygon

__all__ = [
    "BULK_DECOUPLING_WARNING",
    "CONNECTOR_EDGE_DISTANCE",
    "DECOUPLING_ERROR",
    "DECOUPLING_MISSING",
    "DECOUPLING_WARNING",
    "GROUP_SPREAD",
    "HOLE_KEEPOUT",
    "PAD_EDGE_DISTANCE",
    "THERMAL_DISTANCE",
    "THERMAL_VIA_REACH",
    "BoardLintLimits",
    "at",
    "courtyards_overlap",
    "hole_centres",
    "is_hole",
    "is_net_tie",
    "names",
    "natural",
    "on_board",
    "pad_sides",
    "part_fits",
    "part_names",
    "pin_numbers",
    "polarised_kind",
    "pos",
]

#: Closest a part's pad copper may come to the board edge, mm (rule 22).
PAD_EDGE_DISTANCE = 1.5
#: Farthest a connector's courtyard may keep from the nearest edge, mm (rule 21).
CONNECTOR_EDGE_DISTANCE = 3.0
#: Closest a courtyard may come to a mounting hole's centre, mm: an M3 washer's 7 mm plus room (rule 23).
HOLE_KEEPOUT = 4.5
#: A decoupling capacitor's supply pad farther than this from its pin is a warning, mm (rule 11).
DECOUPLING_WARNING = 5.0
#: ... and farther than this an error, mm (rule 11).
DECOUPLING_ERROR = 8.0
#: A supply pin with no small capacitor this near has no decoupling, mm (rule 11).
DECOUPLING_MISSING = 10.0
#: A bulk capacitor's supply pad farther than this from its pin is a warning, mm (rule 13): "no more than one
#: inch away from the power pin" (Porley, Electronic Design); ADI MT-101 allows 2 in. from the chip.
BULK_DECOUPLING_WARNING = 25.0
#: Closest a precision analog part or an electrolytic may come to a hot part, courtyard to courtyard, mm (rule 18).
#: An estimate: the capacitor makers (Nichicon, Chemi-Con, Cornell Dubilier) say only "away from" heat sources.
THERMAL_DISTANCE = 10.0
#: A via whose centre lies this near a hot part's tab pad counts as one of its thermal vias, mm (rule 17).
THERMAL_VIA_REACH = 1.0
#: A block whose parts' hull covers more than this many times their courtyards' area is spread out.
GROUP_SPREAD = 3.0

_HOLE_NAME = "MountingHole"
_HOLE_REFERENCE = re.compile(r"M?H\d+")
_DIODE = re.compile(r"(D|LED)\d+")
_CAPACITOR = re.compile(r"C\d+")
_POLARISED_CAP = re.compile(r"CP_|Elec|Tantal|Polari[sz]ed", re.IGNORECASE)
_SHOWN_IN_MESSAGE = 6  # names listed before "and N more"


@dataclass(frozen=True)
class BoardLintLimits:
    """The distances and ratios the board lint measures against (defaults from the placement page)."""

    pad_edge_distance: float = PAD_EDGE_DISTANCE
    connector_edge_distance: float = CONNECTOR_EDGE_DISTANCE
    hole_keepout: float = HOLE_KEEPOUT
    decoupling_warning: float = DECOUPLING_WARNING
    decoupling_error: float = DECOUPLING_ERROR
    decoupling_missing: float = DECOUPLING_MISSING
    bulk_decoupling_warning: float = BULK_DECOUPLING_WARNING
    thermal_distance: float = THERMAL_DISTANCE
    thermal_via_reach: float = THERMAL_VIA_REACH
    group_spread: float = GROUP_SPREAD


def pos(point: Point) -> str:
    """A point as a finding message writes it: ``(12.50, 3.00)``."""
    return f"({point.x:.2f}, {point.y:.2f})"


def at(point: Point) -> tuple[float, float]:
    """A point as a finding's ``at``."""
    return (point.x, point.y)


def part_names(board: BoardGeometry) -> tuple[str, ...]:
    """A name for each part of the board that no other part has, in the board's order.

    The reference, where one part alone has it. KiCad allows several parts of one reference (``REF**``) and parts
    without one: these are told by their place too, and by a number where even that is the same.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> part = '(footprint "C" (layer "F.Cu") (at {x} 5) (property "Reference" "{ref}"))'
        >>> parts = [part.format(ref=ref, x=x) for ref, x in (("C1", 2), ("C1", 6.5), ("R1", 9), ("", 12))]
        >>> part_names(read_board(f"(kicad_pcb {' '.join(parts)})"))
        ('C1 at (2, 5)', 'C1 at (6.5, 5)', 'R1', 'part without a name at (12, 5)')
    """
    parts = Counter(fp.reference for fp in board.footprints)
    given = {ref for ref, count in parts.items() if count == 1 and ref}
    names: list[str] = []
    for fp in board.footprints:
        name = fp.reference
        if name not in given:
            place = f"({_plain(fp.position.x)}, {_plain(fp.position.y)})"
            name = _untaken(f"{name or 'part without a name'} at {place}", given)
            given.add(name)
        names.append(name)
    return tuple(names)


def _plain(value: float) -> str:
    return f"{round(value, 6) + 0.0:.6f}".rstrip("0").rstrip(".")


def _untaken(name: str, given: Collection[str]) -> str:
    """``name``, or it with the first number from 2 on that nothing ``given`` has."""
    return next(one for one in (name, *(f"{name} #{n}" for n in range(2, len(given) + 3))) if one not in given)


def natural(name: str) -> tuple[str, int]:
    """R2 before R10: the name without its trailing number, then the number."""
    prefix = name.rstrip("0123456789")
    digits = name[len(prefix) :]
    return (prefix, int(digits) if digits else -1)


def names(listed: Iterable[str]) -> str:
    """Names in natural order, comma-separated, the tail past six shortened to ``and N more``."""
    ordered = sorted(set(listed), key=natural)
    shown = ", ".join(ordered[:_SHOWN_IN_MESSAGE])
    rest = len(ordered) - _SHOWN_IN_MESSAGE
    return f"{shown} and {rest} more" if rest > 0 else shown


def is_hole(fp: FootprintView) -> bool:
    """A mounting hole: reference ``H`` or ``MH`` and a number, or a ``MountingHole`` footprint.

    A connector or a module names the holes it brings along the same way (``DSUB-9_..._MountingHolesOffset11.32mm``).
    So the word tells by itself only where the footprint's name begins with it. Further on, or in the library's name,
    it tells of a hole when the pads and vias all carry one number, or none.
    """
    if _HOLE_REFERENCE.fullmatch(fp.reference):
        return True
    if fp.fp_id.rpartition(":")[2].startswith(_HOLE_NAME):
        return True
    return _HOLE_NAME in fp.fp_id and len(pin_numbers(fp)) <= 1


def is_net_tie(fp: FootprintView) -> bool:
    """A net tie, copper that joins two nets: a footprint whose library id names a ``NetTie``."""
    return "NetTie" in fp.fp_id


def pin_numbers(fp: FootprintView) -> frozenset[str]:
    """The numbers its pads carry: pads of one number are one pin, and one without a number is none."""
    return frozenset(pad.number for pad in fp.pads if pad.number)


def hole_centres(fp: FootprintView) -> list[Point]:
    """Where a mounting hole's screw goes: each drilled pad's centre, else the footprint's origin (a hole drawn
    without a pad)."""
    drilled = [pad.centre for pad in fp.pads if pad.drill is not None]
    return drilled or [fp.position]


def pad_sides(pad: PadView) -> frozenset[Side]:
    """The outer copper sides the pad has copper on (inner layers left out)."""
    sides: set[Side] = set()
    for name in pad.layers:
        if name in {"*.Cu", "F&B.Cu"}:
            sides |= {Side.FRONT, Side.BACK}
        elif name == "F.Cu":
            sides.add(Side.FRONT)
        elif name == "B.Cu":
            sides.add(Side.BACK)
    return frozenset(sides)


def polarised_kind(fp: FootprintView) -> str | None:
    """``diode`` for a diode or LED, ``polarised capacitor`` for an electrolytic or tantalum, else ``None``."""
    if _DIODE.fullmatch(fp.reference):
        return "diode"
    if _CAPACITOR.fullmatch(fp.reference) and _POLARISED_CAP.search(fp.fp_id):
        return "polarised capacitor"
    return None


def on_board(polygon: Polygon, board: BoardGeometry) -> bool:
    """Wholly inside the outline and sharing no area with a cut-out (never, without an outline)."""
    if board.outline is None or not polygon_inside(polygon, board.outline):
        return False
    return not any(polygons_overlap(polygon, cutout) for cutout in board.cutouts)


def courtyards_overlap(first: FootprintView, second: FootprintView) -> bool:
    """Whether two parts on the same side share courtyard area (rule 26)."""
    if first.side is not second.side or not first.courtyard_box.overlaps(second.courtyard_box):
        return False
    return any(polygons_overlap(a, b) for a in first.courtyards for b in second.courtyards)


def part_fits(board: BoardGeometry, reference: str, *, overhang: Collection[str] = ()) -> bool:
    """Whether ``reference``'s courtyard lies wholly on the board and clear of every other part on its side.

    A part in ``overhang`` (meant to stick out past the edge: the roles' overhang) need not lie wholly on the board,
    as ``courtyard-outside-board`` exempts it, but its courtyard must still share area with the outline: sticking out
    is not leaving the board. It must still stand clear of the others. ``False`` for a part the board lacks or one
    with no courtyard to judge.
    """
    footprint = next((fp for fp in board.footprints if fp.reference == reference), None)
    if footprint is None or not footprint.courtyards:
        return False
    if reference in overhang:
        if not any(_overlaps_board(piece, board) for piece in footprint.courtyards):
            return False
    elif not all(on_board(piece, board) for piece in footprint.courtyards):
        return False
    return not any(courtyards_overlap(footprint, other) for other in board.footprints if other is not footprint)


def _overlaps_board(polygon: Polygon, board: BoardGeometry) -> bool:
    """Shares area with the outline (never, without an outline)."""
    return board.outline is not None and polygons_overlap(polygon, board.outline)
