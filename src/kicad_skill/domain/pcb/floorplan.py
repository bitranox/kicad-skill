"""Floorplan a board by its schematic blocks: one region per block, in signal order, and what goes where inside.

:func:`plan_blocks` turns a board and its :class:`~kicad_skill.domain.pcb.roles.Roles` into a
:class:`~kicad_skill.domain.pcb.placer.PlacementSpec` for :meth:`Placer.apply
<kicad_skill.domain.pcb.placer.Placer.apply>`. It keeps to a few plain steps, each deterministic:

1. **Fixed parts** stay where they are: the caller's, every locked part and every mounting hole.
   Everything else moves.
2. **Strips.** The board is cut across its longer side into one strip per block, side by side. A
   strip's width is chosen so its free area (the board inside ``edge_margin`` of the edge, less the
   fixed parts' courtyards grown by the part gap and the mounting holes' keep-out squares) is in
   proportion to what the block needs: the sum, over its moving parts and its decoupling, of each
   courtyard box grown by the part gap. Proportional cutting hands every block the same share of the
   board's spare room, which is the margin; :attr:`BlockPlan.room` says how much that came to. No
   strip is narrower than its widest part as that part lies now, plus a part gap each side: the room
   comes from the other strips, in proportion. Only when the board cannot give every strip that much
   is the strip furthest short of it sized for its widest part turned a quarter instead.
3. **Order** (rule 1). Blocks are laid out by where their fixed parts sit along the strip axis: the
   connectors the case fixes are already in signal order along the edge. A block with no fixed part
   takes the place its signal nets pull it to: the mean position of the blocks it shares signal nets
   with, weighted by how many, found by repeating that mean until it settles. A caller's ``order``
   wins.
4. **Inside a block** parts go in rule 4's order: the power entry chain (its regulator first, then the
   rest in netlist order), then the ICs, most signal nets first, then the rest, most signal nets
   first. Each takes the free spot of its strip nearest the parts it shares a signal net with (:attr:`Fill.NETS
   <kicad_skill.domain.pcb.placer.Fill.NETS>`), so a part with nets into a neighbouring block (an MCU,
   a front-end resistor) settles at the strip boundary on that block's side. Supply and ground nets
   are left out of that pull: they join everything.
5. **Cells.** Each small decoupling capacitor follows its IC to the pin it serves (rules 11, 12);
   a net tie goes to the IC pin on one of its nets (rule 8); the power entry chain keeps its order
   from the input connector (rule 16); electrolytics and precision analog parts keep
   :data:`~kicad_skill.domain.pcb.lint_support.THERMAL_DISTANCE` from a heat source where a free spot
   allows (rule 18).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.pcb.lint_support import (
    HOLE_KEEPOUT,
    PAD_EDGE_DISTANCE,
    THERMAL_DISTANCE,
    hole_centres,
    is_hole,
    is_net_tie,
    natural,
    polarised_kind,
)
from kicad_skill.domain.pcb.placer import (
    DECOUPLE_GAP,
    GRID,
    PART_GAP,
    Away,
    Decouple,
    Fill,
    PlacementSpec,
    Region,
    chain_rank,
)
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import is_ic

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.roles import Roles

__all__ = [
    "NET_TIE_GAP",
    "NET_TIE_HOLD",
    "POWER_CHAIN_HOLD",
    "BlockPlan",
    "FloorplanError",
    "NetTiePin",
    "net_tie_anchor",
    "plan_blocks",
]

#: A net tie's pad to the IC pin it serves, edge to edge, mm: as close as the courtyards allow.
NET_TIE_GAP = 0.5
#: The farthest a placer that anneals may let a net tie's pad drift from that pin, edge to edge, mm: rule 8 says
#: "right at" the pin, read as the distance rule 11 aims a decoupling capacitor at.
NET_TIE_HOLD = 2.0
#: The farthest a placer that anneals may let a power entry part's pad drift from the pad of the chain part before it,
#: on the net the two share, edge to edge, mm. Rule 16 gives no number, only "short, direct and wide", and a group
#: alone keeps no order: on pwm-pump-controller's SMD board at 71.5 x 31 mm the TVS stood 28 mm from the connector.
#: Measured there (2026-12-15, 12 seeds each, seeds ranked by KRT's floorplan errors): at 3 mm no seed met every
#: claim (1 to 6 errors each); at 10 mm the chain came in order but the blocks scattered (20 group intrusions, five
#: parts off their pour); at 6 mm the written seed met every claim with the chain beside its connector and two
#: intrusions.
POWER_CHAIN_HOLD = 6.0

_SETTLE_ROUNDS = 50
_SPREAD = 2  # connectors that show a direction


class FloorplanError(ValueError):
    """A board the floorplan cannot cut into strips: no outline, or no free area left."""


@dataclass(frozen=True)
class BlockPlan:
    """The spec :meth:`Placer.apply` places, and how the blocks were laid out.

    Attributes:
        spec: what to place.
        order: the blocks in the order their strips run (left to right, or top to bottom).
        regions: each block's strip.
        need: each block's need, mm2 (courtyard boxes grown by the part gap).
        room: each strip's free area over its block's need: 1.5 means half again as much room.
        fixed: the parts that stay where they are.
    """

    spec: PlacementSpec
    order: tuple[str, ...]
    regions: Mapping[str, Box]
    need: Mapping[str, float]
    room: Mapping[str, float]
    fixed: frozenset[str]


@dataclass(frozen=True)
class _Board:
    """The board as the floorplan sees it: usable box, strip axis, and what the fixed parts block."""

    usable: Box
    across_x: bool  # strips run side by side along x
    blocked: tuple[Box, ...]

    def along(self, box: Box) -> tuple[float, float]:
        """The box's extent along the strip axis."""
        return (box.x0, box.x1) if self.across_x else (box.y0, box.y1)


@dataclass(frozen=True)
class _Context:
    """What the block order is derived from."""

    board: BoardGeometry
    roles: Roles
    stay: frozenset[str]
    layout: _Board
    quiet: frozenset[str]


def _box(fp: FootprintView) -> Box:
    return fp.courtyard_box


def _grown(box: Box, by: float) -> Box:
    return Box(box.x0 - by, box.y0 - by, box.x1 + by, box.y1 + by)


def _area(box: Box, gap: float) -> float:
    return (box.width + gap) * (box.height + gap)


def _blocked(board: BoardGeometry, fixed: frozenset[str], gap: float, keepout: float) -> tuple[Box, ...]:
    found: list[Box] = []
    for fp in board.footprints:
        if fp.reference not in fixed:
            continue
        found.extend(_grown(Box.around(piece.points), gap) for piece in fp.courtyards)
        if is_hole(fp):
            found.extend(Box(c.x - keepout, c.y - keepout, c.x + keepout, c.y + keepout) for c in hole_centres(fp))
    return tuple(found)


def _free_length(board: _Board, at: float, within: Box | None = None) -> float:
    """How much of the cross line at ``at`` along the strip axis no fixed part blocks, mm (inside ``within``)."""
    area = within or board.usable
    if board.across_x:
        low, high = area.y0, area.y1
        spans = [(b.y0, b.y1) for b in board.blocked if b.x0 <= at <= b.x1]
    else:
        low, high = area.x0, area.x1
        spans = [(b.x0, b.x1) for b in board.blocked if b.y0 <= at <= b.y1]
    covered, reach = 0.0, low
    for start, end in sorted((max(s, low), min(e, high)) for s, e in spans if e > low and s < high):
        if end > reach:
            covered += end - max(start, reach)
            reach = end
    return high - low - covered


def _cuts(board: _Board, shares: Sequence[float]) -> list[float]:
    """Strip boundaries along the axis so each strip's free area follows ``shares``."""
    low, high = (board.usable.x0, board.usable.x1) if board.across_x else (board.usable.y0, board.usable.y1)
    steps = max(int((high - low) / GRID), 1)
    width = (high - low) / steps
    profile = [_free_length(board, low + (i + 0.5) * width) * width for i in range(steps)]
    total = sum(profile)
    if total <= 0:
        raise FloorplanError("the fixed parts leave no free area on the board")
    cuts, running, goal, share_index = [low], 0.0, shares[0] * total, 0
    for i, piece in enumerate(profile):
        running += piece
        while share_index < len(shares) - 1 and running >= goal:
            cuts.append(round(low + (i + 1) * width, 6))
            share_index += 1
            goal += shares[share_index] * total
    cuts.extend([high] * (len(shares) + 1 - len(cuts)))
    return cuts


def _free_area(board: _Board, box: Box) -> float:
    """The area of ``box`` no fixed part blocks, mm2."""
    start, end = board.along(box)
    steps = max(int((end - start) / GRID), 1)
    width = (end - start) / steps
    return sum(_free_length(board, start + (i + 0.5) * width, box) * width for i in range(steps))


# --- which parts, which blocks ---------------------------------------------------------------


def _nets(fp: FootprintView) -> frozenset[str]:
    return frozenset(pad.net for pad in fp.pads if pad.net)


def _quiet(roles: Roles) -> frozenset[str]:
    return roles.grounds | {pin.net for pin in roles.supply_pins}


class NetTiePin(NamedTuple):
    """The IC pin a net tie goes to: the IC's reference, the number of its pad and the net the two share."""

    reference: str
    number: str
    net: str


def net_tie_anchor(fp: FootprintView, board: BoardGeometry, roles: Roles) -> NetTiePin | None:
    """The IC pin a net tie goes to (rule 8); ``None`` for no net tie or no such pin.

    It is the IC pin of the net tie's own schematic block on one of its nets, lowest reference and pad first: the
    mixed-signal part's ground pin, where the two grounds meet.

    Args:
        fp: the part; only a footprint whose library id names a ``NetTie`` is one.
        board: the board it is on.
        roles: the board's roles, for the blocks.

    Returns:
        The pin, or ``None``.
    """
    if not is_net_tie(fp):
        return None
    block = roles.blocks.get(fp.reference, "")
    nets = _nets(fp)
    pins = sorted(
        # from the footprints themselves: two may share a reference, and a look-up by it finds the first only
        (
            NetTiePin(other.reference, pad.number, pad.net)
            for other in board.footprints
            if is_ic(other.reference) and roles.blocks.get(other.reference, "") == block
            for pad in other.pads
            if pad.net in nets
        ),
        key=lambda pin: (natural(pin.reference), pin.number),
    )
    return pins[0] if pins else None


def _cells(board: BoardGeometry, roles: Roles, movable: frozenset[str]) -> dict[str, tuple[str, float]]:
    """Each capacitor or net tie that goes to a pin: its pin and its gap."""
    cells = {
        dec.capacitor: (dec.serves.name, DECOUPLE_GAP)
        for dec in roles.decoupling
        if not dec.bulk and dec.capacitor in movable
    }
    for fp in board.footprints:
        if fp.reference in movable and (anchor := net_tie_anchor(fp, board, roles)):
            cells[fp.reference] = (f"{anchor.reference}.{anchor.number}", NET_TIE_GAP)
    return cells


def _order_key(fp: FootprintView, chain: Sequence[str], quiet: frozenset[str]) -> tuple[int, int, int, str, int]:
    degree = len(_nets(fp) - quiet)
    if fp.reference in chain:
        return (0, chain_rank(chain, fp.reference), 0, *natural(fp.reference))
    return (1 if is_ic(fp.reference) else 2, 0, -degree, *natural(fp.reference))


# --- block order -----------------------------------------------------------------------------


def _anchors(context: _Context) -> dict[str, float]:
    """Each block's mean position along the strip axis of its fixed edge connectors and overhang parts."""
    roles, edge = context.roles, context.roles.edge_connectors | context.roles.overhang
    found: dict[str, list[float]] = {}
    for fp in context.board.footprints:
        block = roles.blocks.get(fp.reference, "")
        if fp.reference in context.stay & edge and block:
            low, high = context.layout.along(fp.courtyard_box)
            found.setdefault(block, []).append((low + high) / 2)
    return {block: sum(values) / len(values) for block, values in found.items()}


def _links(board: BoardGeometry, roles: Roles, quiet: frozenset[str]) -> dict[tuple[str, str], int]:
    """How many signal nets each pair of blocks shares."""
    members: dict[str, set[str]] = {}
    for fp in board.footprints:
        block = roles.blocks.get(fp.reference, "")
        for net in _nets(fp) - quiet:
            members.setdefault(net, set()).add(block)
    links: dict[tuple[str, str], int] = {}
    for blocks in members.values():
        for a in blocks:
            for b in blocks:
                if a != b:
                    links[(a, b)] = links.get((a, b), 0) + 1
    return links


def _order(
    blocks: Iterable[str], anchors: Mapping[str, float], links: Mapping[tuple[str, str], int], middle: float
) -> tuple[str, ...]:
    names = sorted(blocks)
    where = {block: anchors.get(block, middle) for block in names}
    for _ in range(_SETTLE_ROUNDS):
        for block in names:
            if block in anchors:
                continue
            pulls = [(links[(block, other)], where[other]) for other in names if (block, other) in links]
            total = sum(weight for weight, _ in pulls)
            if total:
                where[block] = sum(weight * at for weight, at in pulls) / total
    return tuple(sorted(names, key=lambda block: (round(where[block], 6), block)))


# --- the plan --------------------------------------------------------------------------------


def _fixed(board: BoardGeometry, fixed: Collection[str]) -> frozenset[str]:
    unknown = set(fixed) - {fp.reference for fp in board.footprints}
    if unknown:
        raise ValueError(f"fixed names parts the board does not have: {', '.join(sorted(unknown))}")
    return frozenset(set(fixed) | {fp.reference for fp in board.footprints if fp.locked or is_hole(fp)})


def _across_x(board: BoardGeometry, roles: Roles, fixed: frozenset[str], usable: Box) -> bool:
    """Strips run side by side along x when the fixed edge connectors spread more along x than along y.

    Connectors in a row along one edge put their blocks side by side along that edge; with fewer than
    two such connectors the board's longer side decides.
    """
    centres = [fp.courtyard_box.centre for fp in board.footprints if fp.reference in fixed & roles.edge_connectors]
    if len(centres) < _SPREAD:
        return usable.width >= usable.height
    xs, ys = [c.x for c in centres], [c.y for c in centres]
    return max(xs) - min(xs) >= max(ys) - min(ys)


def _layout(board: BoardGeometry, roles: Roles, fixed: frozenset[str], gap: float) -> _Board:
    if board.outline is None:
        raise FloorplanError("the board has no closed outline to floorplan")
    edge, margin = board.outline.box, PAD_EDGE_DISTANCE
    usable = Box(edge.x0 + margin, edge.y0 + margin, edge.x1 - margin, edge.y1 - margin)
    return _Board(usable, _across_x(board, roles, fixed, usable), _blocked(board, fixed, gap, HOLE_KEEPOUT))


def plan_blocks(
    board: BoardGeometry,
    roles: Roles,
    *,
    fixed: Collection[str] = (),
    order: Sequence[str] | None = None,
    regions: Mapping[str, Box] | None = None,
) -> BlockPlan:
    """A spec that re-places every part not fixed, block by block (see the module text).

    Args:
        board: the board as read.
        roles: its parts' roles (:func:`~kicad_skill.domain.pcb.roles.derive_roles`).
        fixed: parts that stay where they are, besides locked parts and mounting holes.
        order: the blocks in strip order; derived from the fixed parts and the nets when not given.
        regions: a box per block, used instead of the strips; every block with parts to place needs one.

    Raises:
        ValueError: ``fixed``, ``order`` or ``regions`` names a part the board lacks or leaves out a block.
        FloorplanError: the board has no outline, or the fixed parts leave no free area.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> from kicad_skill.domain.pcb.roles import derive_roles
        >>> board = read_board('''(kicad_pcb
        ...   (gr_rect (start 0 0) (end 40 20) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 5 5) (property "Reference" "R1")
        ...     (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd"))))''')
        >>> plan = plan_blocks(board, derive_roles(board))
        >>> plan.order, plan.spec.regions[0].refs
        (('',), ('R1',))
    """
    stay = _fixed(board, fixed)
    layout = _layout(board, roles, stay, PART_GAP)
    movable = frozenset(fp.reference for fp in board.footprints) - stay
    quiet = _quiet(roles)
    members = _members(board, roles, movable)
    need = {block: sum(_area(_box(fp), PART_GAP) for fp in parts) for block, parts in members.items()}
    context = _Context(board, roles, stay, layout, quiet)
    names = _block_order(context, members, order)
    boxes = _regions(layout, names, members, need) if regions is None else _given_regions(regions, names)
    room = {block: _free_area(layout, boxes[block]) / need[block] for block in names}
    spec = _spec(context, members, names, boxes)
    return BlockPlan(spec, names, boxes, need, room, stay)


def _members(board: BoardGeometry, roles: Roles, movable: frozenset[str]) -> dict[str, list[FootprintView]]:
    members: dict[str, list[FootprintView]] = {}
    for fp in board.footprints:
        if fp.reference in movable:
            members.setdefault(roles.blocks.get(fp.reference, ""), []).append(fp)
    return members


def _regions(
    layout: _Board, names: Sequence[str], members: Mapping[str, list[FootprintView]], need: Mapping[str, float]
) -> dict[str, Box]:
    """Strips, each wide enough for its widest part as it is turned now, plus a part gap each side.

    The room comes from the neighbours (:func:`_widen`). When the board cannot give every strip that
    much, the strips furthest short of it (their proportional width against that floor) are sized for
    their widest part turned a quarter instead, one at a time until the floors fit, and the placer
    turns only the parts that do not fit as they are. A board whose parts all stay has no strips.
    """
    if not names:
        return {}
    low, high = layout.along(layout.usable)

    def floors(extent: Callable[[Box], float]) -> dict[str, float]:
        return {block: max(extent(_box(fp)) for fp in members[block]) + 2 * PART_GAP for block in names}

    chosen = floors(lambda box: layout.along(box)[1] - layout.along(box)[0])
    turned = floors(lambda box: min(box.width, box.height))
    total = sum(need[block] for block in names)
    share = {block: need[block] / total * (high - low) for block in names}
    for block in sorted(names, key=lambda b: (share[b] - chosen[b], b)):
        if sum(chosen.values()) <= high - low:
            break
        chosen[block] = turned[block]
    return _strips(layout, names, need, chosen)


def _given_regions(regions: Mapping[str, Box], names: Sequence[str]) -> dict[str, Box]:
    missing = [block or "(no block)" for block in names if block not in regions]
    if missing:
        raise ValueError(f"regions leaves out blocks with parts to place: {', '.join(missing)}")
    return {block: regions[block] for block in names}


def _spec(
    context: _Context, members: Mapping[str, list[FootprintView]], names: Sequence[str], boxes: Mapping[str, Box]
) -> PlacementSpec:
    board, roles, quiet, overflow = context.board, context.roles, context.quiet, context.layout.usable
    movable = frozenset(fp.reference for parts in members.values() for fp in parts)
    cells = _cells(board, roles, movable)

    def ordered(block: str) -> tuple[str, ...]:
        parts = sorted(members[block], key=lambda fp: _order_key(fp, roles.power_entry, quiet))
        return tuple(fp.reference for fp in parts if fp.reference not in cells)

    return PlacementSpec(
        regions=tuple(Region(boxes[block], ordered(block), Fill.NETS, PART_GAP, overflow) for block in names),
        decouple=tuple(
            Decouple(ref, pin, gap, boxes[roles.blocks.get(ref, "")])
            for ref, (pin, gap) in sorted(cells.items(), key=lambda item: natural(item[0]))
        ),
        near={dec.capacitor: dec.serves.name for dec in roles.decoupling if dec.bulk and dec.capacitor in movable},
        chain=roles.power_entry,
        away=_away(board, roles, movable),
        quiet_nets=quiet,
    )


def _block_order(context: _Context, blocks: Collection[str], order: Sequence[str] | None) -> tuple[str, ...]:
    if order is not None:
        missing = set(blocks) - set(order)
        if missing:
            raise ValueError(f"order leaves out blocks with parts to place: {', '.join(sorted(missing))}")
        return tuple(block for block in order if block in blocks)
    low, high = context.layout.along(context.layout.usable)
    links = _links(context.board, context.roles, context.quiet)
    return _order(blocks, _anchors(context), links, (low + high) / 2)


def _widen(cuts: list[float], floors: Sequence[float]) -> list[float]:
    """Strip boundaries with every strip at least its floor wide, the rest shared in proportion.

    Each strip gets ``max(floor, scale * width)`` with one ``scale`` for all, found so the widths
    still fill the board: the strips a floor props up take their room evenly from all the others,
    which keep their proportions to each other (and so the same room for their need).
    """
    widths = [b - a for a, b in pairwise(cuts)]
    total = cuts[-1] - cuts[0]
    if all(w >= f for w, f in zip(widths, floors, strict=True)) or sum(floors) >= total:
        return cuts
    low, high = 0.0, 1.0
    for _ in range(60):
        scale = (low + high) / 2
        if sum(max(f, scale * w) for w, f in zip(widths, floors, strict=True)) > total:
            high = scale
        else:
            low = scale
    fitted = [max(f, low * w) for w, f in zip(widths, floors, strict=True)]
    fitted[-1] += total - sum(fitted)
    edges = [cuts[0]]
    for width in fitted:
        edges.append(round(edges[-1] + width, 6))
    edges[-1] = cuts[-1]
    return edges


def _strips(
    layout: _Board, names: Sequence[str], need: Mapping[str, float], floors: Mapping[str, float]
) -> dict[str, Box]:
    total = sum(need[block] for block in names)
    cuts = _widen(_cuts(layout, [need[block] / total for block in names]), [floors[block] for block in names])
    u = layout.usable
    if layout.across_x:
        return {block: Box(cuts[i], u.y0, cuts[i + 1], u.y1) for i, block in enumerate(names)}
    return {block: Box(u.x0, cuts[i], u.x1, cuts[i + 1]) for i, block in enumerate(names)}


def _away(board: BoardGeometry, roles: Roles, movable: frozenset[str]) -> tuple[Away, ...]:
    electrolytic = {fp.reference for fp in board.footprints if polarised_kind(fp) == "polarised capacitor"}
    keep = sorted((roles.precision_analog | electrolytic) & movable, key=natural)
    return tuple(
        Away(ref, hot, THERMAL_DISTANCE)
        for hot in sorted(roles.heat_sources, key=natural)
        for ref in keep
        if ref != hot
    )
