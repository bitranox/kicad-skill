"""Which pins a drawing connects, and whether that matches the netlist.

The rules follow KiCad's: wires connect where an end meets another wire's end or
middle (a tee, drawn with a junction dot); crossing wires do not connect; a pin
connects to a wire end on it; a label connects to the wire it sits on; labels and
power symbols with the same name are one net. A pin lying on the middle of a wire is
refused, because a reader cannot tell whether it is meant to connect. A power flag
(KiCad's PWR_FLAG) is a one-pin symbol that names no net: it must sit where something
connects (a wire end, a pin, a label or power symbol), never on the middle of a wire. A
hierarchical label connects like a label. A sheet pin (a :class:`Port`, on the parent sheet)
connects like a pin, at its point only, and is never joined to another sheet pin by name: it
leads into its sheet, so it is this sheet's link to a net continuing there.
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

__all__ = ["DisjointSets", "Drawing", "Group", "NameTag", "PinAt", "Port", "Wire", "check", "connect"]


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
    """A net label, hierarchical label or power symbol: everything carrying the same name is one net."""

    at: Point
    name: str
    is_power: bool = False
    hierarchical: bool = False


@dataclass(frozen=True)
class Port:
    """A sheet pin on the parent sheet: the pin ``name`` of the sheet symbol for sheet ``sheet``."""

    at: Point
    sheet: str
    name: str


@dataclass(frozen=True)
class Group:
    """Everything one net of a drawing connects.

    Attributes:
        pins: the part pins.
        names: the labels, hierarchical labels and power symbols, by name.
        wired: holds a wire, label, power symbol or sheet pin, not only bare pins.
        ports: the sheet pins, as ``(sheet, pin name)``.
        power: the names in ``names`` that come from power symbols, which are global.
    """

    pins: frozenset[PinRef]
    names: frozenset[str]
    wired: bool
    ports: frozenset[tuple[str, str]] = frozenset()
    power: frozenset[str] = frozenset()


@dataclass
class Drawing:
    groups: list[Group] = field(default_factory=lambda: [])
    junctions: list[Point] = field(default_factory=lambda: [])
    problems: list[str] = field(default_factory=lambda: [])


def _pos(p: Point) -> str:
    return f"({number(p[0])}, {number(p[1])})"


def _pin(p: PinRef) -> str:
    return f"{p[0]}.{p[1]}"


_TEE = 3  # three or more connections (wire ends, wires passing, pins) at one point get a junction dot


class DisjointSets:
    """Union-find over the indices ``0 .. size - 1``: ``join`` merges two sets, ``find`` names one."""

    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, i: int) -> int:
        """The representative of the set holding ``i``."""
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, i: int, j: int) -> None:
        """Merge the sets holding ``i`` and ``j``."""
        self.parent[self.find(i)] = self.find(j)


class _Builder:
    def __init__(
        self,
        wires: Sequence[Wire],
        pins: Sequence[PinAt],
        tags: Sequence[NameTag],
        flags: Sequence[Point],
        ports: Sequence[Port],
    ) -> None:
        self.wires, self.pins, self.tags, self.flags, self.ports = wires, pins, tags, flags, ports
        self.sets = DisjointSets(len(wires) + len(pins) + len(tags) + len(ports))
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

    def port_index(self, i: int) -> int:
        return len(self.wires) + len(self.pins) + len(self.tags) + i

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

    def mark_pin_joins(self) -> None:
        """A dot where wire ends and pins, a power symbol's included, make three or more connections.

        Two wires meeting a pin (a ground symbol under a bus's last drop) are one node, but with
        no third wire end the wire pass leaves them undotted. Labels do not count: a label on a
        corner names the wire, it does not branch it.
        """
        held: Counter[Point] = Counter(key(pin.at) for pin in self.pins)
        held.update(key(tag.at) for tag in self.tags if tag.is_power)
        for p, n in held.items():
            if len(self.ends.get(p, [])) + n >= _TEE and p not in self.drawing.junctions:
                self.drawing.junctions.append(p)

    def join_ports(self) -> None:
        """A sheet pin connects to what is at its point; one that meets nothing is not wired."""
        at_point: dict[Point, list[int]] = defaultdict(list)
        for i, pin in enumerate(self.pins):
            at_point[key(pin.at)].append(self.pin_index(i))
        for i, tag in enumerate(self.tags):
            at_point[key(tag.at)].append(self.tag_index(i))
        for i, port in enumerate(self.ports):
            at_point[key(port.at)].append(self.port_index(i))
        for i, port in enumerate(self.ports):
            p, node = key(port.at), self.port_index(i)
            self.touches[p] += 1
            for other in at_point[p] + self.ends.get(p, []):
                self.sets.join(node, other)
            if self.wires_through(p):
                self.drawing.problems.append(
                    f"sheet pin {port.sheet}/{port.name} at {_pos(p)} lies on the middle of a wire"
                )
            elif len(at_point[p]) == 1 and p not in self.ends:
                self.drawing.problems.append(f"sheet pin {port.sheet}/{port.name} at {_pos(p)} is not wired")

    def join_flags(self) -> None:
        """A power flag connects like a pin, but joins nothing to a net and names none."""
        points = [pin.at for pin in self.pins] + [tag.at for tag in self.tags] + [port.at for port in self.ports]
        targets = set(map(key, points)) | set(self.ends)
        for at in self.flags:
            p = key(at)
            self.touches[p] += 1
            if self.wires_through(p):
                self.drawing.problems.append(f"power flag at {_pos(p)} lies on the middle of a wire")
            elif p not in targets:
                self.drawing.problems.append(f"power flag at {_pos(p)} connects to nothing")

    def report_dangling_labels(self) -> None:
        """Labels KiCad's ERC calls dangling (``label_dangling``), measured on KiCad 10.0.8.

        A label is dangling when its net on this sheet (what it touches, and the labels of the same
        name with what they touch) holds no part pin and no sheet pin. A hierarchical label is
        dangling only when it touches nothing at all, since its net continues through its sheet pin.
        """
        reach = {self.sets.find(self.pin_index(i)) for i in range(len(self.pins))}
        reach |= {self.sets.find(self.port_index(i)) for i in range(len(self.ports))}
        occupied = Counter([*self.ends, *(key(item.at) for item in [*self.tags, *self.pins, *self.ports])])
        for i, tag in enumerate(self.tags):
            p = key(tag.at)
            if tag.is_power:
                continue
            if tag.hierarchical and occupied[p] == 1 and not self.wires_through(p):
                self.drawing.problems.append(f"hierarchical label {tag.name} at {_pos(p)} connects to nothing")
            elif not tag.hierarchical and self.sets.find(self.tag_index(i)) not in reach:
                self.drawing.problems.append(f"label {tag.name} at {_pos(p)} reaches no pin")

    def report_loose_ends(self) -> None:
        """A wire end touching nothing; named by the power flag at the wire's other end when the wire is the flag's own.

        The flag's own wire is the only thing its point holds besides the flag, so the flag then reaches nothing
        either; a flag on a bend or a pin reaches its line, and the loose end is the bare wire's.
        """
        flags = {f for f in map(key, self.flags) if len(self.ends[f]) == 1 and self.touches[f] == 1}
        for p, members in self.ends.items():
            if len(members) == 1 and not self.touches[p] and not self.wires_through(p):
                wire = self.wires[members[0]]
                far = key(wire.b) if key(wire.a) == p else key(wire.a)
                if far in flags:
                    message = f"power flag at {_pos(far)} connects to nothing: its wire ends loose at {_pos(p)}"
                else:
                    message = f"wire end at {_pos(p)} is connected to nothing"
                self.drawing.problems.append(message)

    def groups(self) -> list[Group]:
        pins: dict[int, set[PinRef]] = defaultdict(set)
        names: dict[int, set[str]] = defaultdict(set)
        power: dict[int, set[str]] = defaultdict(set)
        ports: dict[int, set[tuple[str, str]]] = defaultdict(set)
        wired: set[int] = {self.sets.find(i) for i in range(len(self.wires))}
        for i, pin in enumerate(self.pins):
            pins[self.sets.find(self.pin_index(i))].add(pin.pin)
        for i, tag in enumerate(self.tags):
            root = self.sets.find(self.tag_index(i))
            names[root].add(tag.name)
            if tag.is_power:
                power[root].add(tag.name)
        for i, port in enumerate(self.ports):
            ports[self.sets.find(self.port_index(i))].add((port.sheet, port.name))
        wired |= set(names) | set(ports)
        roots = set(pins) | set(names) | set(ports)
        return [
            Group(frozenset(pins[r]), frozenset(names[r]), r in wired, frozenset(ports[r]), frozenset(power[r]))
            for r in sorted(roots)
        ]


def connect(
    wires: Sequence[Wire],
    pins: Sequence[PinAt],
    tags: Sequence[NameTag],
    *,
    flags: Sequence[Point] = (),
    ports: Sequence[Port] = (),
) -> Drawing:
    """Group the pins, labels, power symbols and sheet pins that the wires connect.

    ``flags`` are the connection points of power flags: each must meet a wire end, a pin, a
    label or a sheet pin, and keeps the wire end it sits on from counting as loose. ``ports``
    are the sheet pins of the sheet symbols drawn on this sheet.
    """
    builder = _Builder(wires, pins, tags, flags, ports)
    builder.join_wires()
    builder.join_pins()
    builder.join_tags()
    builder.mark_pin_joins()
    builder.join_ports()
    builder.join_flags()
    builder.report_dangling_labels()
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
    problems += [
        f"sheet pin {sheet}/{name} sits on net {net} ({pins})"
        for sheet, name in sorted(group.ports)
        if net and name != net
    ]
    if group.pins and not group.names and not group.ports and net and len(group.pins) < len(netlist.nets.get(net, ())):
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
