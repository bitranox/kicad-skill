"""Steer KiCadRoutingTools: which nets it routes, in which order, on which layers, at which width, and around what.

When the router found no good way, an LLM (or a person) may know one: route this net first, keep that one on the
back, give this one more width, stay out of this area, keep these nets apart from those. A steered routing is a
list of passes, routed in order, each a ``route.py`` run of its own (``--nets``, ``--layers``, ``--track-width``),
by default after undoing the copper its nets already have; plus keep-outs and keep-away rules every pass obeys.

Keep-outs are rectangles. ``route.py --keepout`` reads closed polygons drawn on a User layer and keeps the routed
track's centre line out of them (measured on the pinned build: a 0.3 mm track ran exactly on a keep-out's edge), so
each rectangle is drawn grown by :func:`keepout_margin` (half the widest track plus the clearance): what the caller
names is the area no copper reaches. They are drawn on a User layer the board leaves empty
(:func:`free_user_layer`) and taken off again (:func:`without_layer_graphics`) before the result is judged, so the
board gains nothing but copper. Keep-away rules are ``route.py --keep-away`` as they are: a soft cost for running
closer than a gap to the other group's copper, not a wall.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.json_values import json_at, json_number, json_objects
from kicad_skill.domain.pcb.net_classes import assigned_classes, pattern_matches
from kicad_skill.domain.pcb.polygon import (
    Box,
    Crossing,
    Point,
    Polygon,
    point_polygon_distance,
    point_segment_distance,
    segment_crossing,
)
from kicad_skill.domain.pcb.zones import cut_items
from kicad_skill.domain.routing.rules import ROUTER_WIDTH, RouteRules, krt_name, krt_rule_args
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "KeepAway",
    "KeepOut",
    "NetSizes",
    "SteerError",
    "SteerPass",
    "class_sizes",
    "default_class_width",
    "entered_nets",
    "free_user_layer",
    "keep_away_arg",
    "keepout_items",
    "keepout_margin",
    "net_class_sizes",
    "steer_runs",
    "without_layer_graphics",
]

#: The User layers a board may declare, in the order one is picked for keep-outs.
_USER_LAYERS = tuple(f"User.{n}" for n in range(1, 10))

#: A User layer's declaration in ``(layers ...)``: its number, then its name.
_DECLARED_USER = re.compile(r'\(\s*\d+\s+"(User\.[1-9])"')

#: What KiCadRoutingTools routes with when the project names no Default class clearance (its own fallback), mm.
_ROUTER_CLEARANCE = 0.2

#: Characters ``--keep-away`` uses to separate names and sides; a net holding one cannot be named there.
_KEEP_AWAY_SEPARATORS = ",:"

#: The class every net has, after all its others.
_DEFAULT = "Default"

#: How far copper may reach into a keep-out before it counts as inside: the file's rounding, mm.
_ROUNDING = 1e-3


class SteerError(ValueError):
    """A steered routing cannot be given to the router: a net ``--keep-away`` cannot name, or no free User layer."""


@dataclass(frozen=True)
class SteerPass:
    """One router run.

    Attributes:
        nets: the nets routed, exact names.
        layers: the copper layers it may use; empty for all of the board's.
        width: the track width, mm; ``None`` for the board's net classes.
        reroute: undo the copper the nets already have first.
    """

    nets: tuple[str, ...]
    layers: tuple[str, ...] = ()
    width: float | None = None
    reroute: bool = True


@dataclass(frozen=True)
class KeepOut:
    """An area no routed copper may reach: the rectangle ``(x0, y0)`` to ``(x1, y1)``, mm, y down."""

    x0: float
    y0: float
    x1: float
    y1: float

    def grown(self, margin: float) -> KeepOut:
        """The rectangle grown by ``margin`` on every side, corners put in order."""
        left, right = sorted((self.x0, self.x1))
        top, bottom = sorted((self.y0, self.y1))
        return KeepOut(left - margin, top - margin, right + margin, bottom + margin)


@dataclass(frozen=True)
class KeepAway:
    """Keep the nets ``first`` and ``second`` at least ``gap`` mm apart, where the router can (a cost, not a wall)."""

    first: tuple[str, ...]
    second: tuple[str, ...]
    gap: float


def keep_away_arg(rule: KeepAway) -> str:
    """The ``--keep-away`` value of ``rule``: ``A,B:C:0.5``, a space in a name written ``?`` as KRT asks.

    Raises:
        SteerError: a net name holds ``,`` or ``:``, which the value cannot carry.

    Example:
        >>> keep_away_arg(KeepAway(first=("CLK", "MOSI"), second=("AIN 1",), gap=0.5))
        'CLK,MOSI:AIN?1:0.5'
    """
    for name in (*rule.first, *rule.second):
        if any(c in name for c in _KEEP_AWAY_SEPARATORS):
            raise SteerError(f"net {name} holds a , or :, which a keep-away rule cannot name")

    def side(names: Sequence[str]) -> str:
        return ",".join(krt_name(name).replace(" ", "?") for name in names)

    return f"{side(rule.first)}:{side(rule.second)}:{float(rule.gap)!r}"


def steer_runs(
    passes: Sequence[SteerPass],
    *,
    rules: RouteRules,
    copper: Collection[str],
    keepout_layer: str | None = None,
    keep_away: Sequence[KeepAway] = (),
) -> tuple[tuple[str, ...], ...]:
    """The ``route.py`` argument lists, after the board and ``--overwrite``, that carry out ``passes`` in order.

    A pass that reroutes first undoes those of its nets that have copper now (``copper``): KRT has nothing to undo
    on the others. Every routing run carries the keep-outs and keep-away rules.

    Raises:
        SteerError: a keep-away rule names a net its value cannot carry.

    Example:
        >>> runs = steer_runs([SteerPass(("S",), layers=("B.Cu",))], rules=RouteRules(), copper={"S"})
        >>> runs[0], runs[1][:4]
        (('--nets', 'S', '--undo'), ('--nets', 'S', '--layers', 'B.Cu'))
    """
    shared: tuple[str, ...] = ()
    if keepout_layer is not None:
        shared += ("--keepout", "--keepout-layer", keepout_layer)
    if keep_away:
        shared += ("--keep-away", *(keep_away_arg(rule) for rule in keep_away))
    runs: list[tuple[str, ...]] = []
    for one in passes:
        undone = tuple(krt_name(net) for net in one.nets if net in copper)
        if one.reroute and undone:
            runs.append(("--nets", *undone, "--undo"))
        own = rules if one.width is None else replace(rules, track_width=one.width)
        layers = ("--layers", *one.layers) if one.layers else ()
        runs.append(("--nets", *(krt_name(net) for net in one.nets), *layers, *krt_rule_args(own), *shared))
    return tuple(runs)


def keepout_margin(project: str | None, passes: Sequence[SteerPass], rules: RouteRules) -> float:
    """How far a keep-out is grown: half the widest track any net may get, plus the widest clearance, mm.

    The widths and clearances are every net class's in ``project`` (the ``.kicad_pro`` text; ``None`` when the
    board has none), the passes' own widths and ``rules``; with none of them, the router's own fallback.

    Example:
        >>> pro = '{"net_settings": {"classes": [{"name": "Default", "track_width": 0.4, "clearance": 0.25}]}}'
        >>> keepout_margin(pro, [SteerPass(("S",), width=1.0)], RouteRules())
        0.75
    """
    widths, clearances = class_sizes(project)
    widths += [one.width for one in passes if one.width is not None]
    widths += [rules.track_width] if rules.track_width is not None else []
    clearances += [rules.clearance] if rules.clearance is not None else []
    return max(widths, default=ROUTER_WIDTH) / 2 + max(clearances, default=_ROUTER_CLEARANCE)


def class_sizes(project: str | None) -> tuple[list[float], list[float]]:
    """Every net class's track width and clearance in a ``.kicad_pro`` text; none for no or unreadable text."""
    classes = _classes(project)
    return _sizes(classes, "track_width"), _sizes(classes, "clearance")


def default_class_width(project: str | None) -> float | None:
    """The track width of the net class named Default in a ``.kicad_pro`` text; ``None`` where none is set.

    Example:
        >>> default_class_width('{"net_settings": {"classes": [{"name": "Default", "track_width": 0.4}]}}')
        0.4
    """
    named = [entry for entry in _classes(project) if entry.get("name") == "Default"]
    return next(iter(_sizes(named, "track_width")), None)


@dataclass(frozen=True)
class NetSizes:
    """What the net classes give a net, mm: its track width, its via's diameter and drill; ``None`` for not set."""

    track: float | None = None
    via: float | None = None
    drill: float | None = None


def net_class_sizes(project: str | None, net: str) -> NetSizes:
    """What the net classes of ``net`` in a ``.kicad_pro`` text give it, each size from the first class that sets it.

    A net has the classes it is assigned to and those a pattern gives it, the one with the lowest priority number
    first, and Default last. A pattern matches the whole name as a wildcard or as a regular expression.

    Args:
        project: the ``.kicad_pro`` text.
        net: the net's name as the board file holds it (``PB0{slash}MOSI``), the name KiCad matches.

    Example:
        >>> classes = '{"name": "Default", "track_width": 0.4}, {"name": "Power", "priority": 0, "track_width": 1.0}'
        >>> pattern = '{"netclass": "Power", "pattern": "V*"}'
        >>> pro = f'{{"net_settings": {{"classes": [{classes}], "netclass_patterns": [{pattern}]}}}}'
        >>> net_class_sizes(pro, "VIN").track, net_class_sizes(pro, "A").track
        (1.0, 0.4)
    """
    names = _class_names(project, net)
    own = [entry for entry in _classes(project) if entry.get("name") in names]
    own.sort(key=lambda entry: (entry.get("name") == _DEFAULT, _priority(entry)))
    track, via, drill = (
        next((size for size in _sizes(own, key) if size > 0), None)
        for key in ("track_width", "via_diameter", "via_drill")
    )
    return NetSizes(track, via, drill)


def _class_names(project: str | None, net: str) -> set[object]:
    assigned = json_at(project, "net_settings", "netclass_assignments", net)
    patterns = json_objects(json_at(project, "net_settings", "netclass_patterns"))
    matching = [one.get("netclass") for one in patterns if pattern_matches(one.get("pattern"), net)]
    return {_DEFAULT, *assigned_classes(assigned), *(name for name in matching if isinstance(name, str))}


def _priority(entry: dict[str, object]) -> float:
    found = json_number(entry.get("priority"))
    return math.inf if found is None else found


def _classes(project: str | None) -> list[dict[str, object]]:
    """The net classes of a ``.kicad_pro`` text; none for no or unreadable text."""
    return json_objects(json_at(project, "net_settings", "classes"))


def _sizes(classes: list[dict[str, object]], key: str) -> list[float]:
    """The ``key`` number of every class that has one (a JSON true or false is no size)."""
    found = (json_number(entry.get(key)) for entry in classes)
    return [size for size in found if size is not None]


def free_user_layer(text: str) -> str | None:
    """The first User layer nothing on the board uses, ``None`` when all nine are in use.

    A layer counts as used when its quoted name appears anywhere but its declaration in ``(layers ...)`` (a graphic,
    a zone, a footprint's item), so drawing keep-outs there and taking every graphic off it afterwards touches
    nothing else. The layer need not be declared: KiCadRoutingTools reads the drawing by its name, and the drawing
    is taken off before KiCad loads the board.

    Example:
        >>> board = '(kicad_pcb (layers (39 "User.1" user)) (gr_line (layer "User.1")))'
        >>> free_user_layer(board)
        'User.2'
    """
    declared = set(_DECLARED_USER.findall(text))
    for layer in _USER_LAYERS:
        if text.count(f'"{layer}"') == (1 if layer in declared else 0):
            return layer
    return None


def keepout_items(keepouts: Sequence[KeepOut], layer: str, margin: float) -> list[str]:
    """The board graphic lines that draw ``keepouts`` grown by ``margin`` as closed polygons on ``layer``."""
    items: list[str] = []
    for area in keepouts:
        box = area.grown(margin)
        corners = ((box.x0, box.y0), (box.x1, box.y0), (box.x1, box.y1), (box.x0, box.y1))
        points = " ".join(f"(xy {x:g} {y:g})" for x, y in corners)
        items.append(f'\t(gr_poly (pts {points}) (stroke (width 0.05) (type solid)) (fill no) (layer "{layer}"))\n')
    return items


def without_layer_graphics(text: str, layer: str) -> str:
    """The board text without its board-level graphics (``gr_*`` items) on ``layer``.

    Example:
        >>> board = '(kicad_pcb\\n\\t(gr_poly (layer "User.2"))\\n\\t(gr_line (layer "F.SilkS"))\\n)\\n'
        >>> without_layer_graphics(board, "User.2")
        '(kicad_pcb\\n\\t(gr_line (layer "F.SilkS"))\\n)\\n'
    """
    doomed = [item for item in spans(text).items if item.head.startswith("gr_") and _layer(item) == layer]
    return cut_items(text, doomed)


def _layer(item: Span) -> str | None:
    for child in item.items:
        if child.head == "layer" and len(child.items) > 1:
            return child.items[1].text
    return None


def entered_nets(geometry: BoardGeometry, keepout: KeepOut, nets: Collection[str]) -> list[str]:
    """The nets among ``nets`` whose tracks or vias put copper inside ``keepout``, sorted.

    Copper is inside when a track's centre line comes closer than half its width (a via's centre closer than
    half its size) to the rectangle, by more than a rounding step.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('(kicad_pcb (segment (start 0 0) (end 10 0) (width 0.4) (layer "F.Cu") (net "S")))')
        >>> entered_nets(board, KeepOut(2, 0.1, 4, 3), {"S"}), entered_nets(board, KeepOut(2, 0.3, 4, 3), {"S"})
        (['S'], [])
    """
    box = keepout.grown(0.0)
    area = Box(box.x0, box.y0, box.x1, box.y1).polygon()
    found = {
        track.net
        for track in geometry.tracks
        if track.net in nets and any(_gap(a, b, area) < track.width / 2 - _ROUNDING for a, b in pairwise(track.points))
    }
    found |= {
        via.net
        for via in geometry.vias
        if via.net in nets and point_polygon_distance(via.position, area) < via.size / 2 - _ROUNDING
    }
    return sorted(found)


def _gap(a: Point, b: Point, area: Polygon) -> float:
    """How far segment a-b stays from the convex ``area``; 0 when it touches or enters it."""
    if area.contains(a) or any(segment_crossing(a, b, c, d) is not Crossing.NONE for c, d in area.edges()):
        return 0.0
    return min(
        point_polygon_distance(a, area),
        point_polygon_distance(b, area),
        *(point_segment_distance(corner, a, b) for corner in area.points),
    )
