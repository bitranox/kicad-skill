"""Which pins a drawing connects, and whether that matches the netlist.

The rules follow KiCad's: wires connect where an end meets another wire's end or
middle (a tee, drawn with a junction dot); crossing wires do not connect; a pin
connects to a wire end on it; a label connects to the wire it sits on; labels and
power symbols with the same name are one net. A pin lying on the middle of a wire is
refused, because a reader cannot tell whether it is meant to connect. A power flag
(KiCad's PWR_FLAG) is a one-pin symbol that names no net: it must sit where something
connects (a wire end, a pin, a label or power symbol), never on the middle of a wire.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kicad_skill.domain.schematic.geometry import Point, inside, key
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kicad_skill.domain.schematic.netlist import Netlist, PinRef

__all__ = ["Drawing", "Group", "NameTag", "PinAt", "Wire", "check", "connect"]


@dataclass(frozen=True)
class Wire:
    a: Point
    b: Point


@dataclass(frozen=True)
class PinAt:
    at: Point
    pin: PinRef


@dataclass(frozen=True)
class NameTag:
    """A net label or a power symbol: everything carrying the same name is one net."""

    at: Point
    name: str
    is_power: bool = False


@dataclass(frozen=True)
class Group:
    pins: frozenset[PinRef]
    names: frozenset[str]
    wired: bool  # holds a wire, label or power symbol, not only bare pins


@dataclass
class Drawing:
    groups: list[Group] = field(default_factory=lambda: [])
    junctions: list[Point] = field(default_factory=lambda: [])
    problems: list[str] = field(default_factory=lambda: [])


def _pos(p: Point) -> str:
    return f"({number(p[0])}, {number(p[1])})"


def _pin(p: PinRef) -> str:
    return f"{p[0]}.{p[1]}"


_TEE = 3  # three or more wire ends meeting at one point get a junction dot


class _Sets:
    """Union-find over item indices."""

    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, i: int, j: int) -> None:
        self.parent[self.find(i)] = self.find(j)


class _Builder:
    def __init__(
        self, wires: Sequence[Wire], pins: Sequence[PinAt], tags: Sequence[NameTag], flags: Sequence[Point]
    ) -> None:
        self.wires, self.pins, self.tags, self.flags = wires, pins, tags, flags
        self.sets = _Sets(len(wires) + len(pins) + len(tags))
        self.ends: dict[Point, list[int]] = defaultdict(list)
        for i, w in enumerate(wires):
            self.ends[key(w.a)].append(i)
            self.ends[key(w.b)].append(i)
        self.drawing = Drawing()
        self.touches: Counter[Point] = Counter()  # extra connections met at each wire end

    def pin_index(self, i: int) -> int:
        return len(self.wires) + i

    def tag_index(self, i: int) -> int:
        return len(self.wires) + len(self.pins) + i

    def wires_through(self, p: Point) -> list[int]:
        return [i for i, w in enumerate(self.wires) if inside(p, w.a, w.b)]

    def join_wires(self) -> None:
        for p, members in self.ends.items():
            for i in members[1:]:
                self.sets.join(members[0], i)
            through = self.wires_through(p)
            for i in through:
                self.sets.join(members[0], i)
            if through or len(members) >= _TEE:
                self.drawing.junctions.append(p)

    def join_pins(self) -> None:
        at_point: dict[Point, list[int]] = defaultdict(list)
        for i, pin in enumerate(self.pins):
            p, node = key(pin.at), self.pin_index(i)
            at_point[p].append(node)
            for w in self.ends.get(p, []):
                self.sets.join(node, w)
            self.touches[p] += 1
            if self.wires_through(p):
                self.drawing.problems.append(f"pin {_pin(pin.pin)} at {_pos(p)} lies on the middle of a wire")
        for nodes in at_point.values():
            for n in nodes[1:]:
                self.sets.join(nodes[0], n)

    def join_tags(self) -> None:
        by_name: dict[str, int] = {}
        pin_nodes = {key(pin.at): self.pin_index(i) for i, pin in enumerate(self.pins)}
        for i, tag in enumerate(self.tags):
            p, node = key(tag.at), self.tag_index(i)
            self.touches[p] += 1
            for w in self.ends.get(p, []) + ([] if tag.is_power else self.wires_through(p)):
                self.sets.join(node, w)
            if p in pin_nodes:
                self.sets.join(node, pin_nodes[p])
            self.sets.join(node, by_name.setdefault(tag.name, node))

    def join_flags(self) -> None:
        """A power flag connects like a pin, but joins nothing to a net and names none."""
        targets = {key(pin.at) for pin in self.pins} | {key(tag.at) for tag in self.tags} | set(self.ends)
        for at in self.flags:
            p = key(at)
            self.touches[p] += 1
            if self.wires_through(p):
                self.drawing.problems.append(f"power flag at {_pos(p)} lies on the middle of a wire")
            elif p not in targets:
                self.drawing.problems.append(f"power flag at {_pos(p)} connects to nothing")

    def report_loose_ends(self) -> None:
        for p, members in self.ends.items():
            if len(members) == 1 and not self.touches[p] and not self.wires_through(p):
                self.drawing.problems.append(f"wire end at {_pos(p)} is connected to nothing")

    def groups(self) -> list[Group]:
        pins: dict[int, set[PinRef]] = defaultdict(set)
        names: dict[int, set[str]] = defaultdict(set)
        wired: set[int] = {self.sets.find(i) for i in range(len(self.wires))}
        for i, pin in enumerate(self.pins):
            pins[self.sets.find(self.pin_index(i))].add(pin.pin)
        for i, tag in enumerate(self.tags):
            root = self.sets.find(self.tag_index(i))
            names[root].add(tag.name)
            wired.add(root)
        roots = set(pins) | set(names)
        return [Group(frozenset(pins[r]), frozenset(names[r]), r in wired) for r in sorted(roots)]


def connect(
    wires: Sequence[Wire], pins: Sequence[PinAt], tags: Sequence[NameTag], *, flags: Sequence[Point] = ()
) -> Drawing:
    """Group the pins, labels and power symbols that the wires connect.

    ``flags`` are the connection points of power flags: each must meet a wire end, a pin or a
    label, and keeps the wire end it sits on from counting as loose.
    """
    builder = _Builder(wires, pins, tags, flags)
    builder.join_wires()
    builder.join_pins()
    builder.join_tags()
    builder.join_flags()
    builder.report_loose_ends()
    builder.drawing.groups = builder.groups()
    builder.drawing.junctions.sort()
    return builder.drawing


def _group_problems(group: Group, nets: Mapping[PinRef, str | None], netlist: Netlist) -> list[str]:
    problems: list[str] = []
    group_nets = sorted({n for p in group.pins if (n := nets.get(p)) is not None})
    pins = ", ".join(sorted(map(_pin, group.pins)))
    if len(group_nets) > 1:
        problems.append(f"a wire joins nets {' and '.join(group_nets)}: {pins}")
    net = group_nets[0] if len(group_nets) == 1 else None
    problems += [f"label {name} sits on net {net} ({pins})" for name in sorted(group.names) if net and name != net]
    if group.pins and not group.names and net and len(group.pins) < len(netlist.nets.get(net, ())):
        problems += _missing_here(group, net, nets, netlist)
    return problems


def _missing_here(group: Group, net: str, nets: Mapping[PinRef, str | None], netlist: Netlist) -> list[str]:
    on_sheet = {p for p, n in nets.items() if n == net}
    if netlist.nets[net] <= on_sheet:
        return []  # split pieces are reported per net
    if not group.wired and len(group.pins) == 1:
        return [f"pin {_pin(next(iter(group.pins)))} (net {net}) is not connected"]
    return [f"net {net} continues off this sheet but carries no label here"]


def check(drawing: Drawing, sheet_pins: Mapping[PinRef, str | None], netlist: Netlist) -> list[str]:
    """Every way the drawing disagrees with the netlist, one line each; empty when it matches.

    Args:
        drawing: the result of ``connect``.
        sheet_pins: every pin of the units drawn on this sheet, with its net (None: unconnected).
        netlist: the board netlist the drawing must match.
    """
    problems = list(drawing.problems)
    for group in drawing.groups:
        problems += _group_problems(group, sheet_pins, netlist)
    pieces: dict[str, list[Group]] = defaultdict(list)
    for group in drawing.groups:
        for net in {n for p in group.pins if (n := sheet_pins.get(p)) is not None}:
            pieces[net].append(group)
    for net, groups in sorted(pieces.items()):
        if len(groups) > 1 and netlist.nets[net] <= set(sheet_pins):
            parts = " | ".join(", ".join(sorted(map(_pin, g.pins))) for g in groups)
            problems.append(f"net {net} is drawn in {len(groups)} pieces: {parts}")
    return problems
