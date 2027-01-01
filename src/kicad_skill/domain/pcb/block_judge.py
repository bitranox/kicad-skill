"""What decides whether a routed block may stay on the board, read from KiCad's reports and the board text.

``route-blocks`` routes a block on its cut-out and copies the copper back
(:mod:`~kicad_skill.domain.pcb.block_copper`). The block may stay when

* no cut-out DRC error names a track, arc or via the block routed (:func:`errors_naming`): the cut edge runs through
  other parts' copper, so the cut-out always has errors that say nothing about the block;
* none of its nets is left open on the cut-out (:func:`open_nets`);
* the full board's DRC gains no error by the copy (:func:`gained_errors`), ground faults left out
  (:func:`without_ground_faults`);
* the nets that leave it (:func:`leaving_nets`) still get connected in a trial route;
* no ground pad of its parts has a new fault (:func:`ground_faults`) once that trial has repaired the grounds: a pad
  cut off its pour, or joined by too few relief spokes. Which pad has one is compared by where the pad lies, never
  by how many there are, so a pad that was cut off before hides no other. The pour may lie on any copper layer. An
  open ground whose zones hold no copper leaves nothing to judge a pad against (:func:`unfilled_grounds`);
* no other net that has a pour loses a connection it had (:func:`opened_links`), once that trial is done;
* no ground copper of the board ends up on another net (:func:`renetted_grounds`).

Old ground vias in the way of a block's copper speak against no block: they give way, and which ones lie too close is
KiCad's to say (:func:`named_vias`).

Every report and text judged here must come from a board whose zones KiCad has just refilled. On an old fill the new
copper lies in poured ground and KiCad reports each crossing as a clearance error, and the ground pads are judged
against copper that is no longer there.

Example:
    >>> before = DrcReport(violations=(Violation(type="clearance", severity=Severity.ERROR),))
    >>> after = DrcReport(violations=(*before.violations, Violation(type="starved_thermal", severity=Severity.ERROR)))
    >>> gained_errors(before, after), gained_errors(after, before)
    ({'starved_thermal': 1}, {})
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.check.report import DrcReport, Severity, Violation
from kicad_skill.domain.pcb.block_copper import loose_ground_vias
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_islands import BoardPad, cut_off_places, joined_pads
from kicad_skill.domain.pcb.roles import is_ground_net
from kicad_skill.domain.pcb.zones import net_fills
from kicad_skill.domain.routing.order import item_nets

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping

    from kicad_skill.domain.check.report import ReportItem
    from kicad_skill.domain.pcb.block_copper import LooseVia
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.polygon import Point

__all__ = [
    "GroundCopper",
    "GroundFault",
    "GroundFaultKind",
    "NetJoints",
    "errors_naming",
    "gained_errors",
    "ground_faults",
    "leaving_nets",
    "named_vias",
    "names_pad",
    "net_joints",
    "open_nets",
    "opened_links",
    "renetted_grounds",
    "starved_pads",
    "starved_places",
    "unfilled_grounds",
    "without_ground_faults",
]

_AT = 0.005  # mm: a DRC item's position names the pad whose centre lies this close


class GroundFaultKind(str, Enum):
    """What is wrong with a ground pad's joint to its pour; a starved one is named as KiCad's DRC names it."""

    CUT_OFF = "cut_off"
    STARVED = "starved_thermal"


@dataclass(frozen=True)
class GroundFault:
    """A ground pad that its pour does not join, or joins with fewer relief spokes than the zone asks for."""

    kind: GroundFaultKind
    pad: BoardPad


def _errors(report: DrcReport) -> list[Violation]:
    return [violation for violation in report.violations if violation.severity is Severity.ERROR]


def _place(violation: Violation) -> tuple[object, ...]:
    """What makes two errors the same one: the type and where its items sit.

    By position and not by UUID: KiCad draws a fresh UUID at every load for an item whose own is not valid.
    """
    spots = sorted((item.pos.x, item.pos.y) if item.pos else (0.0, 0.0) for item in violation.items)
    return (violation.type, *spots)


def errors_naming(report: DrcReport, items: Collection[str]) -> dict[str, int]:
    """How many errors of each type name one of ``items`` (UUIDs), sorted by type."""
    named = [v.type for v in _errors(report) if any(item.uuid in items for item in v.items)]
    return dict(sorted(Counter(named).items()))


def gained_errors(before: DrcReport, after: DrcReport) -> dict[str, int]:
    """How many errors of each type ``after`` has that ``before`` lacks, sorted by type.

    An error that only took another's place counts: two reports with as many errors can still differ in one.
    """
    gained = Counter(map(_place, _errors(after))) - Counter(map(_place, _errors(before)))
    counts: Counter[str] = Counter()
    for (kind, *_), count in gained.items():
        counts[str(kind)] += count
    return dict(sorted(counts.items()))


def open_nets(report: DrcReport, nets: Iterable[str]) -> tuple[str, ...]:
    """Those of ``nets`` an unconnected item names, in the order given.

    KiCad writes the net in brackets into each item's description (``Pad 4 [GNDD] of U2``). The words follow its
    language, the bracketed name does not (:func:`~kicad_skill.domain.routing.order.item_nets`).
    """
    said = item_nets(item.description for link in report.unconnected_items for item in link.items)
    return tuple(net for net in nets if net in said)


def leaving_nets(board: BoardGeometry, members: Collection[str], grounds: Collection[str]) -> tuple[str, ...]:
    """The nets with a pad among the parts ``members`` and one on another part, ``grounds`` left out; sorted."""
    inside = {pad.net for fp in board.footprints if fp.reference in members for pad in fp.pads if pad.net}
    outside = {pad.net for fp in board.footprints if fp.reference not in members for pad in fp.pads if pad.net}
    return tuple(sorted((inside & outside) - set(grounds)))


def _ground_pads(board: BoardGeometry, grounds: Collection[str]) -> tuple[BoardPad, ...]:
    return tuple(
        BoardPad(fp.reference, p.number, p.centre) for fp in board.footprints for p in fp.pads if p.net in grounds
    )


def names_pad(item: ReportItem, centre: Point) -> bool:
    """Whether the DRC item ``item`` is the pad with its centre there: a report names a pad by its position alone."""
    return item.pos is not None and abs(centre.x - item.pos.x) < _AT and abs(centre.y - item.pos.y) < _AT


def _starved(violation: Violation, pads: Iterable[BoardPad]) -> tuple[BoardPad, ...]:
    """Those of ``pads`` a ``starved_thermal`` error names; none for any other finding."""
    if violation.type != GroundFaultKind.STARVED.value or violation.severity is not Severity.ERROR:
        return ()
    return tuple(pad for pad in pads if any(names_pad(item, pad.at) for item in violation.items))


def starved_places(report: DrcReport, board: BoardGeometry) -> tuple[BoardPad, ...]:
    """The pads KiCad's DRC names in a ``starved_thermal`` finding, of any severity, found by their position."""
    pads = [BoardPad(fp.reference, pad.number, pad.centre) for fp in board.footprints for pad in fp.pads]
    items = [item for violation in report.of_type(GroundFaultKind.STARVED.value) for item in violation.items]
    named = (next((pad for pad in pads if names_pad(item, pad.at)), None) for item in items)
    return tuple(dict.fromkeys(pad for pad in named if pad is not None))


def starved_pads(report: DrcReport, board: BoardGeometry) -> tuple[tuple[str, str], ...]:
    """The pads of :func:`starved_places` by reference and number."""
    return tuple(dict.fromkeys((pad.reference, pad.number) for pad in starved_places(report, board)))


def named_vias(text: str, copper: Collection[str], report: DrcReport) -> tuple[LooseVia, ...]:
    """The loose ground vias of the board ``text`` that its DRC ``report`` names together with one of ``copper``.

    A finding of any severity counts: the board's own rules decide what is too close, and they may rate a hole beside
    a hole as a warning. A via is known by its UUID, or by its place when the report's UUID names nothing on the
    board: KiCad draws a fresh one at every load for an item whose own is not valid.

    Args:
        text: the board the report is of.
        copper: the UUIDs of a block's tracks, arcs and vias.
        report: KiCad's DRC of it.
    """
    pairs = [violation.items for violation in report.violations if any(item.uuid in copper for item in violation.items)]
    beside = [item for items in pairs for item in items if item.uuid not in copper]
    known = {item.uuid for item in copper_items(text)} - {""}
    named = {item.uuid for item in beside} & known
    placed = [item for item in beside if item.uuid not in known]
    return tuple(
        via
        for via in loose_ground_vias(text)
        if via.uuid in named or any(names_pad(item, via.view.position) for item in placed)
    )


@dataclass(frozen=True)
class GroundCopper:
    """A ground track, arc or via: its net, and where it starts or is."""

    net: str
    at: Point


def _copper_places(text: str) -> Iterator[tuple[str, tuple[object, ...], Point]]:
    """The net of each track, arc and via of the board ``text``, what tells it from every other, and its place."""
    board = read_board(text)
    for track in board.tracks:
        yield track.net, (track.start, track.mid, track.end, track.layer), track.start
    for via in board.vias:
        yield via.net, (via.position, via.layers), via.position


def renetted_grounds(text: str, saved: str) -> frozenset[GroundCopper]:
    """The ground copper of the board ``text`` that KiCad put on another net in ``saved``, its own save of the board.

    KiCad gives a track or via the net of the copper it touches when it loads a board, without a finding. Items are
    matched by place and not by UUID, which KiCad replaces when it is not valid.
    """
    nets: dict[tuple[object, ...], set[str]] = {}
    for net, place, _ in _copper_places(saved):
        nets.setdefault(place, set()).add(net)
    return frozenset(
        GroundCopper(net, at)
        for net, place, at in _copper_places(text)
        if is_ground_net(net) and net not in nets.get(place, {net})
    )


def ground_faults(report: DrcReport, filled: str, grounds: Collection[str]) -> frozenset[GroundFault]:
    """The faults of the ground pads of the board ``filled``, its zones filled, whose DRC is ``report``.

    A pad is cut off only when KiCad finds its net open. :func:`cut_off_places` takes the largest joined fill for the
    main copper, and that can be a pour on the far layer that no pad needs: every pad then lies outside it, and yet
    all of them are joined.
    """
    pads = _ground_pads(read_board(filled), grounds)
    starved = {pad for violation in report.violations for pad in _starved(violation, pads)}
    cut_off = {pad for net in open_nets(report, grounds) for pad in cut_off_places(filled, net)}
    return frozenset(
        {GroundFault(GroundFaultKind.STARVED, pad) for pad in starved}
        | {GroundFault(GroundFaultKind.CUT_OFF, pad) for pad in cut_off}
    )


@dataclass(frozen=True)
class NetJoints:
    """Which pads the copper of a filled board joins, for each net asked about that KiCad finds open.

    A net asked about that is not in ``groups`` is joined whole.

    Attributes:
        groups: for each open net the group each of its pads is in; pads in one group are joined.
    """

    groups: Mapping[str, Mapping[BoardPad, int]] = field(default_factory=dict[str, dict[BoardPad, int]])


def net_joints(report: DrcReport, filled: str, nets: Iterable[str]) -> NetJoints:
    """How the board ``filled``, its zones filled, whose DRC is ``report``, joins the pads of each of ``nets``."""
    return NetJoints(joined_pads(filled, open_nets(report, nets)))


def opened_links(
    before: NetJoints, after: NetJoints, *, without: NetJoints | None = None
) -> dict[str, tuple[str, ...]]:
    """The connections of the board ``before`` that the board ``after`` lacks, by net.

    Pads are compared, not how many links are open: a net open before in one place can lose another. Where KiCad finds
    a net open that was joined whole, though its copper reads as joined here, its word counts and no pad is named.

    Args:
        before: the board that had the connections.
        after: the board that may have lost some.
        without: the same as ``after`` without the copper in question; what it lacks too is left out.

    Returns:
        For each net that lost one the pads (``J1.1``) apart from the largest part of what was joined, sorted.
    """
    still = (without or NetJoints()).groups
    found: dict[str, tuple[str, ...]] = {}
    for net, now in after.groups.items():
        had, kept = before.groups.get(net), still.get(net)
        joined: dict[tuple[int | None, int | None], dict[int, list[str]]] = {}
        for pad, group in now.items():
            together = (had.get(pad) if had else None, kept.get(pad) if kept else None)
            joined.setdefault(together, {}).setdefault(group, []).append(pad.name)
        apart = [name for parts in joined.values() for part in _all_but_largest(parts) for name in part]
        if apart or (had is None and kept is None):
            found[net] = tuple(sorted(set(apart)))
    return found


def _all_but_largest(parts: Mapping[int, list[str]]) -> list[list[str]]:
    return sorted(parts.values(), key=len, reverse=True)[1:]


def unfilled_grounds(report: DrcReport, filled: str, grounds: Iterable[str]) -> tuple[str, ...]:
    """Those of ``grounds`` KiCad finds open on the board ``filled`` and no zone gives any copper there."""
    return tuple(net for net in open_nets(report, grounds) if not net_fills(filled, net))


def without_ground_faults(report: DrcReport, board: BoardGeometry, grounds: Collection[str]) -> DrcReport:
    """``report`` without the errors :func:`ground_faults` reads from it, so each is judged in one place only."""
    pads = _ground_pads(board, grounds)
    return report.model_copy(update={"violations": tuple(v for v in report.violations if not _starved(v, pads))})
