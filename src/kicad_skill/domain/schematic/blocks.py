"""Blocks on a finished sheet: which units a block entry names, and which wires move with them as one piece.

A block entry (:class:`~kicad_skill.domain.schematic.changes.BlockChange`) moves or turns several units as one: the
units on its sheet whose part the netlist puts in the named block (the part's sheet path, normalised as the board
side reads it: :func:`~kicad_skill.domain.pcb.roles.normalise_block`), or the units of the parts it lists. It
turns about the centre of the members' joint body box (their symbol outlines), snapped to the 1.27 mm grid so
turned pins stay on it (:func:`block_centre`); the entry's ``from`` is that centre where the generator draws the block.

What moves with the members is decided by the wiring (:func:`grouping`): a connected piece of wire whose pins are
all members' pins belongs to the block and moves rigidly, with whatever sits on it; a piece that also reaches
another part's pin or a sheet pin crosses the block's boundary, and its member ends are dragged for a move, ripped
up and routed again for a turn. A frame that holds every member and no other unit is the block's own frame
(:func:`own_frames`) and moves with it.

Time: :func:`grouping` splits each wire at the points on it and joins the pieces with a union-find, so it is
quadratic in one sheet's wires and points at worst; the rest is linear in the sheet. Memory: the pieces of one
sheet.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.roles import normalise_block
from kicad_skill.domain.schematic.geometry import GRID, Point, inside, key

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    from kicad_skill.domain.schematic.drag import Box, Segment
    from kicad_skill.domain.schematic.netlist import Netlist

__all__ = ["Grouping", "block_centre", "block_names", "grouping", "joint_box", "own_frames"]


def block_names(netlist: Netlist) -> dict[str, str]:
    """Each part's block, by reference, as the board side names it; ``""`` for a part on the root sheet.

    Example:
        >>> from kicad_skill.domain.schematic.netlist import Netlist, Part
        >>> part = Part("R1", "1k", "", "Device:R", {}, {}, "/mcu1/")
        >>> block_names(Netlist({"R1": part}, {}, "SKiDL (3.0.0)"))
        {'R1': 'mcu'}
    """
    paths = [p.sheetpath for p in netlist.parts.values()]
    skidl = netlist.tool.startswith("SKiDL")
    return {ref: normalise_block(p.sheetpath, skidl=skidl, siblings=paths) for ref, p in netlist.parts.items()}


def joint_box(boxes: Iterable[Box]) -> Box:
    """The smallest box holding every one of ``boxes``.

    Raises:
        ValueError: ``boxes`` is empty.
    """
    listed = list(boxes)
    if not listed:
        raise ValueError("a joint box needs at least one box")
    return min(b[0] for b in listed), min(b[1] for b in listed), max(b[2] for b in listed), max(b[3] for b in listed)


def block_centre(box: Box) -> Point:
    """The centre of ``box`` snapped to the 1.27 mm grid, so a quarter turn about it keeps grid points on the grid.

    Example:
        >>> block_centre((0.0, 0.0, 10.0, 5.0))
        (5.08, 2.54)
    """
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return key((round(cx / GRID) * GRID, round(cy / GRID) * GRID))


def _holds(outer: Box, inner: Box) -> bool:
    eps = 1e-6
    return (
        outer[0] - eps <= inner[0]
        and outer[1] - eps <= inner[1]
        and inner[2] <= outer[2] + eps
        and inner[3] <= outer[3] + eps
    )


def own_frames(frames: Sequence[Box], members: Sequence[Box], others: Sequence[Box]) -> list[int]:
    """The indices of the ``frames`` that hold every member box and no other unit's box: the block's own frames.

    Example:
        >>> small, large = (0.0, 0.0, 10.0, 10.0), (0.0, 0.0, 30.0, 30.0)
        >>> own_frames([small, large], [(1.0, 1.0, 2.0, 2.0)], [(20.0, 20.0, 21.0, 21.0)])
        [0]
    """
    if not members:
        return []
    return [
        i
        for i, frame in enumerate(frames)
        if all(_holds(frame, m) for m in members) and not any(_holds(frame, o) for o in others)
    ]


@dataclass(frozen=True)
class Grouping:
    """Which wires and points of a sheet move rigidly with a block.

    Attributes:
        wires: the block's own wires (each as its two end points, rounded): every piece they form touches member
            pins and no other pin.
        points: every point on those wires (their ends and the points on their middles), where labels, flags and
            no-connect flags go along with the block.
        boundary_pins: the member pin points a piece reaching another pin touches, in the order the members' pins
            were given.
    """

    wires: frozenset[Segment]
    points: frozenset[Point]
    boundary_pins: tuple[Point, ...]


class _Union:
    """Union-find over wire indices."""

    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, i: int, j: int) -> None:
        self.parent[self.find(i)] = self.find(j)


def _pieces(keyed: Sequence[Segment], points: Collection[Point]) -> tuple[_Union, dict[Point, list[int]]]:
    """Join the wires that share a point; each point with the wires on it (as an end or on the middle)."""
    union = _Union(len(keyed))
    at: dict[Point, list[int]] = defaultdict(list)
    for index, (a, b) in enumerate(keyed):
        for p in {a, b} | {p for p in points if inside(p, a, b)}:
            at[p].append(index)
    for indices in at.values():
        for other in indices[1:]:
            union.join(indices[0], other)
    return union, at


def grouping(
    wires: Sequence[Segment],
    *,
    member_pins: Sequence[Point],
    other_pins: Collection[Point],
    items: Collection[Point] = (),
) -> Grouping:
    """Group ``wires`` into connected pieces and pick the ones that belong to the block.

    Two wires are one piece where an end of one lies on the other (KiCad joins a wire end on another wire, never
    two crossing middles). A piece belongs to the block when it touches a member pin and no point of
    ``other_pins``; a piece touching neither (a stub between two labels) stays where it is.

    Args:
        wires: the sheet's wires.
        member_pins: the members' pin points.
        other_pins: every other point a wire may join a part or another sheet at.
        items: the points labels, power symbols and flags sit at; one on a block's wire, its middle included, is
            one of the block's points (a label naming a wired line sits on the line).

    Returns:
        The block's wires and points, and the member pins on pieces that cross its boundary.
    """
    keyed = [(key(a), key(b)) for a, b in wires]
    members, others = {key(p) for p in member_pins}, {key(p) for p in other_pins}
    union, at = _pieces(keyed, {p for w in keyed for p in w} | members | others | {key(p) for p in items})
    touches: dict[int, set[bool]] = defaultdict(set)
    for p, indices in at.items():
        if p in members or p in others:
            touches[union.find(indices[0])].add(p in members)
    mine = {i for i in range(len(keyed)) if touches[union.find(i)] == {True}}
    crossing = {union.find(i) for i in range(len(keyed)) if touches[union.find(i)] == {True, False}}
    edge = [p for p in dict.fromkeys(map(key, member_pins)) if any(union.find(i) in crossing for i in at.get(p, []))]
    points = frozenset(p for p, indices in at.items() if not mine.isdisjoint(indices))
    return Grouping(frozenset(keyed[i] for i in mine), points, tuple(edge))
