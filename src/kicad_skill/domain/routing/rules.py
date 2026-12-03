"""What a route request asks KiCadRoutingTools to do: which nets, which rules, and the runs that does it.

A request is an action (route, undo, re-route), a scope (every net, named nets, the nets of named
components) and the rules for this run (track width, clearance, via size, power-net widths, how
far a failing net may be narrowed, which existing nets may be ripped up). :func:`krt_runs` turns it
into the argument lists of ``route.py`` runs; the adapter adds the board and runs them.

Defaults that differ from KiCadRoutingTools' own:

* ``--escalation off``: a net that cannot complete at the requested sizes fails and is reported,
  instead of being retried narrower (KRT's default ``fab`` narrows it to the fab floor).
* ``--no-fix-drc-settings``: the project's design rules stay the user's; KRT would otherwise loosen
  the written ``.kicad_pro`` to the routed sizes.

A re-route is an undo of the scope followed by a route of the same scope, on the same copy of the
board: the measured way to delete and re-lay a few nets after a part was moved or turned.

Example:
    >>> scope = RouteScope(kind=ScopeKind.NETS, names=("LED_MOSI",))
    >>> krt_runs(RouteAction.REROUTE, scope, RouteRules(track_width=0.5))[1][:4]
    ('--nets', 'LED_MOSI', '--track-width', '0.5')
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "Escalation",
    "PowerNet",
    "RouteAction",
    "RouteRequest",
    "RouteRequestError",
    "RouteRules",
    "RouteScope",
    "ScopeKind",
    "krt_runs",
    "parse_power_net",
]


class RouteRequestError(ValueError):
    """A route request that cannot be run: an empty scope, a size that is not positive."""


class RouteAction(str, Enum):
    """What to do with the scope's copper."""

    ROUTE = "route"
    UNDO = "undo"
    REROUTE = "reroute"


class ScopeKind(str, Enum):
    """Which nets a request acts on."""

    ALL = "all"
    NETS = "nets"
    COMPONENTS = "components"


class Escalation(str, Enum):
    """How far below a requested size KRT may retry a failing net (its ``--escalation``)."""

    OFF = "off"
    BOARD = "board"
    FAB = "fab"


@dataclass(frozen=True)
class RouteScope:
    """The nets a request acts on.

    ``names`` are net names or fnmatch patterns for :attr:`ScopeKind.NETS`, and references or
    patterns for :attr:`ScopeKind.COMPONENTS` (KRT then acts on every net touching those parts,
    except GND/VCC/VDD-like power nets, which it leaves out of a component scope).

    Raises:
        RouteRequestError: a named scope without names, an empty name, or names for every net.
    """

    kind: ScopeKind
    names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind is ScopeKind.ALL and self.names:
            raise RouteRequestError("a scope of every net takes no names")
        if self.kind is not ScopeKind.ALL and not self.names:
            what = "net" if self.kind is ScopeKind.NETS else "component"
            raise RouteRequestError(f"a {self.kind.value} scope names at least one {what}")
        if any(not name.strip() for name in self.names):
            raise RouteRequestError(f"the {self.kind.value} scope holds an empty name")


def _positive(name: str, value: float | None) -> None:
    if value is not None and not value > 0:
        raise RouteRequestError(f"{name} must be above 0 mm, got {value:g}")


@dataclass(frozen=True)
class PowerNet:
    """A power-net pattern and the track width (mm) KRT routes the nets it matches at.

    Raises:
        RouteRequestError: the pattern is empty or the width is not above 0.
    """

    pattern: str
    width: float

    def __post_init__(self) -> None:
        if not self.pattern.strip():
            raise RouteRequestError("a power net pattern is empty")
        if not self.width > 0:
            raise RouteRequestError(f"the width of power net {self.pattern} must be above 0 mm, got {self.width:g}")


def parse_power_net(text: str) -> PowerNet:
    """A power net written ``PATTERN=WIDTH`` (the last ``=`` splits, so a pattern may hold one).

    Raises:
        RouteRequestError: the text is not ``PATTERN=WIDTH`` with a width above 0.

    Example:
        >>> parse_power_net("VCC*=0.8")
        PowerNet(pattern='VCC*', width=0.8)
    """
    pattern, _, width = text.rpartition("=")
    try:
        return PowerNet(pattern=pattern, width=float(width))
    except (ValueError, RouteRequestError):
        raise RouteRequestError(f"a power net is written PATTERN=WIDTH in mm, such as VCC*=0.8; got {text!r}") from None


@dataclass(frozen=True)
class RouteRules:
    """The rules of one routing run, in mm; ``None`` keeps the board's Default net class value.

    Attributes:
        track_width: track width.
        clearance: copper clearance of the Default class.
        via_size: via outer diameter.
        via_drill: via drill.
        power_nets: power-net patterns, each routed at its own width.
        escalation: how far a failing net may be narrowed; :attr:`Escalation.OFF` keeps sizes exact.
        rip_existing: patterns of already routed nets KRT may rip up and re-route when they block;
            with none, KRT rips no net at all (``--max-ripup 0``), so only the scope's copper changes.

    Raises:
        RouteRequestError: a size is not above 0, or the drill is not smaller than the via.
    """

    track_width: float | None = None
    clearance: float | None = None
    via_size: float | None = None
    via_drill: float | None = None
    power_nets: tuple[PowerNet, ...] = ()
    escalation: Escalation = Escalation.OFF
    rip_existing: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("track_width", "clearance", "via_size", "via_drill"):
            _positive(name, getattr(self, name))
        if self.via_size is not None and self.via_drill is not None and not self.via_drill < self.via_size:
            raise RouteRequestError(
                f"via_drill {self.via_drill:g} mm must be smaller than via_size {self.via_size:g} mm"
            )


def _name(name: str) -> str:
    """``name`` as KRT's command line takes it: a leading ``-`` would read as a flag, ``[-]`` matches it."""
    return f"[-]{name[1:]}" if name.startswith("-") else name


def _scope_args(scope: RouteScope) -> tuple[str, ...]:
    if scope.kind is ScopeKind.ALL:
        return ()
    flag = "--nets" if scope.kind is ScopeKind.NETS else "--component"
    return (flag, *(_name(name) for name in scope.names))


def _mm(value: float) -> str:
    """A size as an argument: ``repr`` keeps every digit, where ``:g`` would round to six."""
    return repr(float(value))


def _size(flag: str, value: float | None) -> tuple[str, ...]:
    return () if value is None else (flag, _mm(value))


def _rule_args(rules: RouteRules) -> tuple[str, ...]:
    args = (
        *_size("--track-width", rules.track_width),
        *_size("--clearance", rules.clearance),
        *_size("--via-size", rules.via_size),
        *_size("--via-drill", rules.via_drill),
    )
    if rules.power_nets:
        patterns = tuple(_name(p.pattern) for p in rules.power_nets)
        args += ("--power-nets", *patterns, "--power-nets-widths", *(_mm(p.width) for p in rules.power_nets))
    if rules.rip_existing:
        args += ("--rip-existing-nets", *(_name(p) for p in rules.rip_existing))
    else:
        # KRT rips up to 3 blocking nets by default, outside the scope too, and does not always put
        # them back (measured: re-routing two nets broke a third). Only nets the caller names may go.
        args += ("--max-ripup", "0")
    return (*args, "--escalation", rules.escalation.value, "--no-fix-drc-settings")


def krt_runs(action: RouteAction, scope: RouteScope, rules: RouteRules) -> tuple[tuple[str, ...], ...]:
    """The ``route.py`` argument lists, after the board and ``--overwrite``, that carry out the request.

    Example:
        >>> krt_runs(RouteAction.UNDO, RouteScope(kind=ScopeKind.COMPONENTS, names=("R8",)), RouteRules())
        (('--component', 'R8', '--undo'),)
    """
    undo = (*_scope_args(scope), "--undo")
    route = (*_scope_args(scope), *_rule_args(rules))
    if action is RouteAction.UNDO:
        return (undo,)
    if action is RouteAction.REROUTE:
        return (undo, route)
    return (route,)


@dataclass(frozen=True)
class RouteRequest:
    """One request: what to do, to which nets, under which rules (an undo ignores the rules)."""

    action: RouteAction
    scope: RouteScope
    rules: RouteRules = RouteRules()

    def runs(self) -> tuple[tuple[str, ...], ...]:
        """The ``route.py`` runs that carry it out (see :func:`krt_runs`)."""
        return krt_runs(self.action, self.scope, self.rules)
