"""How far apart KiCad's DRC wants copper of two nets, read from the net classes of a ``.kicad_pro``.

Measured on KiCad 10.0.8: the gap between two pieces of copper is the larger clearance of their nets, and at least the
board's minimum. A net takes the clearance of its class with the lowest priority number that sets one, else that of
Default, and its track width likewise. Which classes it has is
:mod:`~kicad_skill.domain.pcb.net_classes`' to say. The rules of a ``.kicad_dru`` are not read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.json_values import json_at, json_items, json_number, json_objects
from kicad_skill.domain.pcb.keep_clear import TrackGaps, board_minimums
from kicad_skill.domain.pcb.net_classes import assigned_classes, pattern_matches

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["ClassClearance", "NetClearances", "net_clearances"]

_DEFAULT = "Default"
_LAST = float("inf")


class ClassClearance(NamedTuple):
    """A net class and the clearance it asks for, mm."""

    name: str
    clearance: float


@dataclass(frozen=True)
class NetClearances:
    """The clearances of a project, mm; made without arguments, what KiCad asks for when the project says nothing.

    Attributes:
        default: that of the class Default.
        minimum: the board's own, which no class goes below.
        hole: what copper keeps from the hole of another net.
        classes: the clearance of each other class that sets one, the class that wins over the next first.
        patterns: the class and the pattern of each netclass pattern.
        assigned: the classes given to a net by its name.
        widths: the track width of each class that sets one, Default last, else in the order of ``classes``.
    """

    default: float = TrackGaps().copper
    minimum: float = 0.0
    hole: float = TrackGaps().hole
    classes: tuple[tuple[str, float], ...] = ()
    patterns: tuple[tuple[str, str], ...] = ()
    assigned: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    widths: tuple[tuple[str, float], ...] = ()

    def of(self, net: str) -> float:
        """The clearance of ``net``."""
        return self.asked_for(net).clearance

    def asked_for(self, net: str) -> ClassClearance:
        """The clearance of ``net`` and the class it comes from."""
        own = self._classes_of(net)
        return next((ClassClearance(*one) for one in self.classes if one[0] in own), self.of_default)

    @property
    def of_default(self) -> ClassClearance:
        """The clearance of the class Default, which copper of no net has too."""
        return ClassClearance(_DEFAULT, self.default)

    def track_width(self, net: str) -> float | None:
        """The track width of the class of ``net``; ``None`` when neither its class nor Default sets one."""
        own = self._classes_of(net) | {_DEFAULT}
        return next((width for name, width in self.widths if name in own), None)

    def _classes_of(self, net: str) -> set[str]:
        return {name for name, pattern in self.patterns if pattern_matches(pattern, net)} | set(
            self.assigned.get(net, ())
        )

    def between(self, one: str, other: str) -> float:
        """The gap copper of the net ``one`` keeps to copper of ``other``."""
        return max(self.of(one), self.of(other), self.minimum)


def net_clearances(project: str | None) -> NetClearances:
    """The clearances a ``.kicad_pro`` text sets; KiCad's own for what it does not, or for no readable text.

    Example:
        >>> classes = '[{"name": "Default", "clearance": 0.15}, {"name": "Supply", "clearance": 0.4, "priority": 0}]'
        >>> patterns = '[{"netclass": "Supply", "pattern": "V*"}]'
        >>> found = net_clearances(f'{{"net_settings": {{"classes": {classes}, "netclass_patterns": {patterns}}}}}')
        >>> found.between("A", "B"), found.between("A", "VCC")
        (0.15, 0.4)
    """
    usual = NetClearances()
    minimums = board_minimums(project)
    sizes, widths = _by_priority(project, "clearance"), _by_priority(project, "track_width")
    patterns = json_objects(json_at(project, "net_settings", "netclass_patterns"))
    named = [(entry.get("netclass"), entry.get("pattern")) for entry in patterns]
    assigned = json_items(json_at(project, "net_settings", "netclass_assignments"))
    return NetClearances(
        default=next((clearance for name, clearance in sizes if name == _DEFAULT), usual.default),
        minimum=minimums.get("min_clearance", usual.minimum),
        hole=minimums.get("min_hole_clearance", usual.hole),
        classes=tuple(size for size in sizes if size[0] != _DEFAULT),
        patterns=tuple(
            (name, pattern) for name, pattern in named if isinstance(name, str) and isinstance(pattern, str)
        ),
        assigned={net: assigned_classes(value) for net, value in assigned.items()},
        widths=tuple(sorted(widths, key=lambda size: size[0] == _DEFAULT)),
    )


def _by_priority(project: str | None, key: str) -> list[tuple[str, float]]:
    """The size ``key`` of each net class of the project that sets it, the class that wins over the next first."""
    found: list[tuple[float, str, float]] = []
    for entry in json_objects(json_at(project, "net_settings", "classes")):
        size = json_number(entry.get(key))
        if size is not None:
            priority = json_number(entry.get("priority"))
            found.append((_LAST if priority is None else priority, str(entry.get("name")), size))
    return [(name, size) for _, name, size in sorted(found)]
