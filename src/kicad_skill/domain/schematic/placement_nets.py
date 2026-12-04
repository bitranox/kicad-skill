"""Which pin of a part leads where: the netlist side of the placement helpers.

A chain of series parts and the columns hanging off it are given by reference only; the
netlist decides which pin of each part faces the signal source, so a diode or an electrolytic
capacitor is turned the way the board connects it, and a drawing can never contradict the
netlist's polarity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.schematic.netlist import Netlist, Part

__all__ = ["Hang", "Link", "Step", "hang", "pin_on", "plan_chain", "plan_column", "step_down"]


@dataclass(frozen=True)
class Hang:
    """Columns hanging below a chain's line, from the net after the part before them down to ground.

    Each column is a series of two-pin parts drawn upright, top to bottom (``("R1", "D3")``: a
    resistor and an LED in series); build one with :func:`hang`. ``keep_order`` keeps the
    columns as given instead of letting the chain put the smallest decoupling capacitor
    nearest the part it serves.
    """

    columns: tuple[tuple[str, ...], ...]
    keep_order: bool = False


def hang(*columns: str | Sequence[str], keep_order: bool = False) -> Hang:
    """Columns for a chain: each argument a reference, or a sequence of references in series.

    Args:
        columns: the columns, left to right.
        keep_order: draw them exactly in this order; by default the chain reorders the single
            capacitors among them so the smallest sits nearest the part they decouple.

    Examples:
        >>> hang("C1", ("R1", "D3")).columns
        (('C1',), ('R1', 'D3'))
    """
    return Hang(tuple((c,) if isinstance(c, str) else tuple(c) for c in columns), keep_order)


@dataclass(frozen=True)
class Step:
    """One upright part of a column: its reference, the pin facing up and the pin facing down."""

    ref: str
    top: str
    bottom: str


@dataclass(frozen=True)
class Link:
    """One series part of a chain and the columns hanging off its output.

    Attributes:
        ref: the part.
        in_pin: the pin facing left toward the signal source, if any.
        out_pin: the pin facing right toward the next part, if any.
        out_net: the net of ``out_pin``.
        ground_pins: the pins on the ground net, which drop to the ground bus.
        columns: the columns hanging off ``out_net``, left to right, as the caller gave them.
        keep_order: the caller asked for exactly this column order.
    """

    ref: str
    in_pin: str | None
    out_pin: str | None
    out_net: str | None
    ground_pins: tuple[str, ...]
    columns: tuple[tuple[Step, ...], ...]
    keep_order: bool = False


def _part(netlist: Netlist, ref: str) -> Part:
    if ref not in netlist.parts:
        raise KeyError(f"{ref} is not in the netlist")
    return netlist.parts[ref]


def pin_on(part: Part, net: str) -> str:
    """The one pin of ``part`` on ``net``.

    Raises:
        ValueError: no pin or more than one pin of ``part`` is on ``net``.
    """
    pins = sorted(number for number, name in part.pins.items() if name == net)
    if len(pins) != 1:
        found = f"pins {', '.join(pins)}" if pins else "no pin"
        raise ValueError(f"{part.ref} has {found} on net {net}; a helper needs exactly one")
    return pins[0]


def step_down(netlist: Netlist, ref: str, net: str) -> Step:
    """Two-pin part ``ref`` standing upright under ``net``: its pin on ``net`` up, the other pin down.

    Raises:
        KeyError: ``ref`` is not in the netlist.
        ValueError: ``ref`` has no pin on ``net`` or has other than two connected pins.
    """
    part = _part(netlist, ref)
    top = pin_on(part, net)
    others = sorted(n for n in part.pins if n != top)
    if len(others) != 1:
        raise ValueError(f"{ref} has {len(others) + 1} connected pins; an upright helper takes two-pin parts only")
    return Step(ref, top, others[0])


def plan_column(netlist: Netlist, refs: Sequence[str], *, top_net: str, bottom_net: str) -> tuple[Step, ...]:
    """The steps of a column of two-pin parts in series from ``top_net`` down to ``bottom_net``.

    Raises:
        KeyError: a reference is not in the netlist.
        ValueError: a part is not on the net above it, has other than two connected pins, or
            the column does not end on ``bottom_net``.
    """
    steps: list[Step] = []
    net = top_net
    for ref in refs:
        steps.append(step_down(netlist, ref, net))
        net = netlist.parts[ref].pins[steps[-1].bottom]
    if net != bottom_net:
        raise ValueError(f"column {' - '.join(refs)} ends on net {net}, not on {bottom_net}")
    return tuple(steps)


def _split(items: Sequence[str | Hang]) -> list[tuple[str, tuple[tuple[str, ...], ...], bool]]:
    """Each series part with the columns hung after it and whether any of their groups keeps its order."""
    series: list[tuple[str, tuple[tuple[str, ...], ...], bool]] = []
    for item in items:
        if isinstance(item, str):
            series.append((item, (), False))
        elif not series:
            raise ValueError("a chain starts with a part, not with hanging columns")
        else:
            ref, columns, keep = series[-1]
            series[-1] = (ref, columns + item.columns, keep or item.keep_order)
    if not series:
        raise ValueError("a chain needs at least one part")
    return series


def _out_net(
    netlist: Netlist, ref: str, after: str | None, columns: tuple[tuple[str, ...], ...], *, used: tuple[str, ...]
) -> str | None:
    """The net leaving ``ref`` to the right: shared with the next part, or with the first column below.

    ``used`` holds the nets that cannot be the output: the input net and the ground net.
    """
    own = set(_part(netlist, ref).pins.values()) - set(used)
    if after is not None:
        candidates = own & set(_part(netlist, after).pins.values())
        what = f"{ref} and {after} share"
    elif columns:
        candidates = own & set(_part(netlist, columns[0][0]).pins.values())
        what = f"{ref} and {columns[0][0]} share"
    else:
        return next(iter(own)) if len(own) == 1 else None
    if len(candidates) != 1:
        nets = ", ".join(sorted(candidates)) or "no net"
        raise ValueError(f"{what} {nets} besides {', '.join(used)}; a chain needs exactly one")
    return candidates.pop()


def _in_pin(part: Part, in_net: str | None, out_net: str | None, ground: str) -> str | None:
    if in_net is not None:
        return pin_on(part, in_net)
    rest = [n for n, net in part.pins.items() if net not in (out_net, ground)]
    return rest[0] if len(rest) == 1 else None


def plan_chain(netlist: Netlist, items: Sequence[str | Hang], *, ground: str) -> list[Link]:
    """Resolve a chain given by reference into pins: which pin of each part faces in, out and down.

    Consecutive parts must share exactly one net besides ``ground``; that net is the wire
    between them. A first part with one free pin besides its output gets that pin as its input.

    Raises:
        KeyError: a reference is not in the netlist.
        ValueError: the chain is empty or starts with columns, two neighbours do not share
            exactly one net, or a column does not fit its net (see :func:`plan_column`).
    """
    series = _split(items)
    links: list[Link] = []
    in_net: str | None = None
    for i, (ref, columns, keep) in enumerate(series):
        part = _part(netlist, ref)
        after = series[i + 1][0] if i + 1 < len(series) else None
        out_net = _out_net(netlist, ref, after, columns, used=(ground,) if in_net is None else (in_net, ground))
        in_pin = _in_pin(part, in_net, out_net, ground)
        out_pin = pin_on(part, out_net) if out_net is not None else None
        grounds = tuple(sorted(n for n, net in part.pins.items() if net == ground))
        steps = tuple(plan_column(netlist, c, top_net=out_net or "", bottom_net=ground) for c in columns)
        links.append(Link(ref, in_pin, out_pin, out_net, grounds, steps, keep))
        in_net = out_net
    return links
