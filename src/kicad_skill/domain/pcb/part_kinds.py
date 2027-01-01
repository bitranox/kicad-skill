"""What a part is when parts are put into rows: its kind, its polarity, whether it stands.

Everything is read off one footprint (:func:`part_kind`, :func:`polarity`) or off the board and
its roles (:func:`standing`). A part goes by its reference, so two footprints of one reference
stand together: a move could not say which of them it means. No answer follows the order of the footprints in the file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum, IntEnum
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.connectors import leading_letters
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.lint_support import is_hole, is_net_tie, names, on_board, pin_numbers, polarised_kind
from kicad_skill.domain.pcb.plug_families import is_plugged_or_set
from kicad_skill.domain.pcb.polygon import Point, polygon_inside
from kicad_skill.domain.pcb.roles import is_ic

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, ZoneView
    from kicad_skill.domain.pcb.pads import PadView
    from kicad_skill.domain.pcb.roles import Roles

__all__ = [
    "PIN_HEADERS",
    "NetFace",
    "PartKind",
    "Polarity",
    "Quarter",
    "StandReason",
    "has_two_ends",
    "last_pad",
    "like_no_other",
    "net_faces",
    "part_kind",
    "part_order",
    "polarity",
    "quarter_towards",
    "standing",
]

_IC_PINS = 4  # an IC with fewer (a regulator, a reference) may join a row
_TWO_PINS = 2
_QUARTER = 90.0  # degrees
_ANGLE_SLACK = 0.01  # degrees: a turn written rounded is still a quarter

_HEADER_NAME = re.compile(r"Pin_?Header|Jumper", re.IGNORECASE)
_JUMPER = "JP"


class StandReason(str, Enum):
    """Why a part stays where it is. Of several reasons the one listed first here is told."""

    LOCKED = "locked"
    FIXED = "fixed by the caller"
    HOLE = "hole"
    EDGE_CONNECTOR = "edge connector"
    OVER_EDGE = "over the edge"
    HOT = "hot"
    IC = "IC"
    NET_TIE = "net tie"
    BACK_SIDE = "back side"
    ODD_ANGLE = "odd angle"
    OWN_KEEPOUT = "own keep-out"


class Quarter(IntEnum):
    """One of the four ways something looks on the board, counted counter-clockwise on screen."""

    RIGHT = 0
    UP = 1
    LEFT = 2
    DOWN = 3


@dataclass(frozen=True, order=True)
class PartKind:
    """Parts of one kind belong into one row.

    Attributes:
        letters: the letters its reference begins with.
        footprint: its footprint's name without the library.
        bulk: it is a bulk capacitor.
    """

    letters: str
    footprint: str
    bulk: bool


#: The one kind of all pin headers and jumpers, whatever their letters and pin count.
PIN_HEADERS = PartKind(letters="", footprint="", bulk=False)


@dataclass(frozen=True)
class Polarity:
    """Which way a polar part looks.

    Attributes:
        letters: the letters its reference begins with; only parts of equal letters are to look one way.
        quarter: where its pad 1 lies, seen from its other pad.
    """

    letters: str
    quarter: Quarter


@dataclass(frozen=True)
class NetFace:
    """A pad of a two-pad part: its net and the way it lies, seen from the other pad."""

    net: str
    quarter: Quarter


# --- one footprint -------------------------------------------------------------------------------


def part_kind(footprint: FootprintView, bulk: Collection[str]) -> PartKind | None:
    """The kind of a part; ``None`` for a mounting hole and for a part whose reference begins with no letter.

    A solder jumper is copper, not a part to plug, and keeps a kind of its own.

    Args:
        footprint: the part.
        bulk: the references of the bulk capacitors.
    """
    letters = leading_letters(footprint)
    if not letters or is_hole(footprint):
        return None
    name = _name(footprint)
    if is_plugged_or_set(footprint) and (letters == _JUMPER or _HEADER_NAME.match(name)):
        return PIN_HEADERS
    return PartKind(letters, name, bulk=footprint.reference in bulk)


def polarity(footprint: FootprintView) -> Polarity | None:
    """Which way a diode, an LED or a polarised capacitor looks.

    ``None`` for every other part, and for one that has not two pins with a pad 1 among them: with pads ``A`` and ``K``
    nothing says which of them stands for pad 1.
    """
    pins = pin_numbers(footprint)
    if polarised_kind(footprint) is None or len(pins) != _TWO_PINS or "1" not in pins:
        return None
    (other,) = pins - {"1"}
    quarter = quarter_towards(_middle(footprint, other), _middle(footprint, "1"))
    return None if quarter is None else Polarity(leading_letters(footprint), quarter)


def has_two_ends(footprint: FootprintView) -> bool:
    """A half turn makes a difference to it: something is plugged into it, or it is polarised."""
    return is_plugged_or_set(footprint) or polarised_kind(footprint) is not None


def last_pad(footprint: FootprintView, number: str) -> PadView:
    """The last of the pads of one number, the one the lint's decoupling rule takes."""
    return {pad.number: pad for pad in footprint.pads}[number]


def net_faces(footprint: FootprintView) -> tuple[NetFace, ...]:
    """The two joined pads of a part of two pins, in the file's order; empty for every other part."""
    joined = [pad for pad in footprint.pads if pad.number and pad.net]
    if len(joined) != _TWO_PINS or len(pin_numbers(footprint)) != _TWO_PINS:
        return ()
    one, two = joined
    away, back = quarter_towards(two.centre, one.centre), quarter_towards(one.centre, two.centre)
    if away is None or back is None:
        return ()
    return (NetFace(one.net, away), NetFace(two.net, back))


def part_order(footprint: FootprintView) -> tuple[object, ...]:
    """A sort key that does not follow the file: the reference, then the place and what else tells two parts apart."""
    box = footprint.courtyard_box
    place = (box.x0, box.y0, box.x1, box.y1)
    return (footprint.reference, place, footprint.angle, footprint.side.value, footprint.fp_id, footprint.uuid)


def quarter_towards(start: Point, end: Point) -> Quarter | None:
    """The way from ``start`` to ``end`` along the nearer axis; up or down halfway between, ``None`` for no way at all.

    Example:
        >>> quarter_towards(Point(0, 0), Point(3, 1)).name, quarter_towards(Point(0, 0), Point(1, -3)).name
        ('RIGHT', 'UP')
    """
    x, y = end.x - start.x, end.y - start.y
    if x == 0 and y == 0:
        return None
    if abs(x) > abs(y):
        return Quarter.RIGHT if x > 0 else Quarter.LEFT
    return Quarter.DOWN if y > 0 else Quarter.UP


def _name(footprint: FootprintView) -> str:
    return footprint.fp_id.rpartition(":")[2]


def _middle(footprint: FootprintView, number: str) -> Point:
    centres = [pad.centre for pad in footprint.pads if pad.number == number]
    return Point(sum(p.x for p in centres) / len(centres), sum(p.y for p in centres) / len(centres))


# --- who stands ----------------------------------------------------------------------------------


def standing(
    board: BoardGeometry, roles: Roles, hot: Collection[str], fixed: Collection[str]
) -> dict[str, StandReason]:
    """The parts that stay where they are, by reference and in its order, each with its reason.

    Args:
        board: the board. A part whose courtyard reaches past its outline or into a cut-out stands: only the user knows
            whether it is meant so, as a pot's shaft is, and a placement that moved it would undo that.
        roles: its roles. A part they name as overhanging stands also where its courtyard lies inside the board: what
            sticks out, such as a shaft, need not be in the courtyard.
        hot: the hot parts, as :func:`~kicad_skill.domain.pcb.laid_cooling.heat_parts` tells them; the roles alone
            miss a part that only its cooling copper tells.
        fixed: the parts the caller wants to stay.

    Raises:
        ValueError: ``fixed`` names a part the board does not have (a typo would change nothing).
    """
    unknown = set(fixed) - {footprint.reference for footprint in board.footprints}
    if unknown:
        raise ValueError(f"fixed names parts the board does not have: {names(unknown)}")
    reasons = list(StandReason)
    found: dict[str, StandReason] = {}
    for footprint in board.footprints:
        reason = _stand_reason(footprint, roles, hot, fixed, over_edge=_is_over_edge(footprint, board))
        if reason is None:
            continue
        told = found.get(footprint.reference, reason)
        found[footprint.reference] = min(told, reason, key=reasons.index)
    return dict(sorted(found.items()))


def like_no_other(board: BoardGeometry, roles: Roles, hot: Collection[str]) -> frozenset[str]:
    """The parts that stand for what they are, and so belong to no kind: a hole, a hot part, a big IC.

    One that stands only because it is locked, or because the caller wants it, still shows the others of its kind how
    to lie, and a lock must not hide what else a part is. A net tie is an ordinary two-pad part here.

    Args:
        board: the board.
        roles: its roles.
        hot: the hot parts, as for :func:`standing`.
    """
    unlocked = replace(board, footprints=tuple(replace(footprint, locked=False) for footprint in board.footprints))
    reasons = standing(unlocked, roles, hot, fixed=())
    return frozenset(ref for ref, reason in reasons.items() if reason is not StandReason.NET_TIE)


def _stand_reason(
    footprint: FootprintView, roles: Roles, hot: Collection[str], fixed: Collection[str], *, over_edge: bool
) -> StandReason | None:
    ref = footprint.reference
    holds = {
        StandReason.LOCKED: footprint.locked,
        StandReason.FIXED: ref in fixed,
        StandReason.HOLE: is_hole(footprint),
        StandReason.EDGE_CONNECTOR: ref in roles.edge_connectors,
        StandReason.OVER_EDGE: over_edge or ref in roles.overhang,
        StandReason.HOT: ref in hot,
        StandReason.IC: is_ic(ref) and len(pin_numbers(footprint)) >= _IC_PINS,
        StandReason.NET_TIE: is_net_tie(footprint),
        StandReason.BACK_SIDE: footprint.side is Side.BACK,
        StandReason.ODD_ANGLE: _is_odd(footprint.angle),
        StandReason.OWN_KEEPOUT: any(_reaches_out(zone, footprint) for zone in footprint.zones),
    }
    return next((reason for reason in StandReason if holds[reason]), None)


def _is_over_edge(footprint: FootprintView, board: BoardGeometry) -> bool:
    """As the lint's ``courtyard-outside-board`` tells it, so that a part it names is held.

    Without a closed outline there is no edge, though the lint's own test then calls every part outside.
    """
    return board.outline is not None and not all(on_board(piece, board) for piece in footprint.courtyards)


def _is_odd(angle: float) -> bool:
    return abs(angle - round(angle / _QUARTER) * _QUARTER) > _ANGLE_SLACK


def _reaches_out(zone: ZoneView, footprint: FootprintView) -> bool:
    """Whether ``zone`` bars parts from room outside the courtyard, which the courtyard alone would not keep free."""
    if not {"footprints", "pads"} & set(zone.keepout) or not zone.polygons:
        return False
    return not any(polygon_inside(zone.polygons[0], piece) for piece in footprint.courtyards)


# --- plug room -----------------------------------------------------------------------------------
