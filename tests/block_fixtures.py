"""A two-block board and stand-ins for the router and KiCad, as ``route-blocks`` reaches them.

The board is 50 x 40 mm. Block ``left`` holds R1 and R2, block ``right`` R3 and R4; ``A`` joins the left pair, ``B``
the right pair, and ``LINK`` leaves both. Every part has a ``GND`` pad.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from role_fixtures import board, pad, part

from kicad_skill.adapters.kicad_cli.runner import ToolError
from kicad_skill.adapters.krt.router import KrtRun
from kicad_skill.domain.check.report import DrcReport, Position, ReportItem, Severity, Violation
from kicad_skill.domain.routing.raw_names import with_raw_nets

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

#: Each part's block.
BLOCKS = {"R1": "left", "R2": "left", "R3": "right", "R4": "right"}


def ident(name: str) -> str:
    """A UUID that is the same for the same ``name``."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"kicad_skill-test/{name}"))


def grouped_part(ref: str, x: float, y: float, *pads: str) -> str:
    """A part as :func:`role_fixtures.part` writes it, with the UUID a group names it by."""
    return part(ref, x, y, *pads).replace('(layer "F.Cu")', f'(layer "F.Cu") (uuid "{ident(ref)}")', 1)


def two_blocks(*extra: str) -> str:
    """The board text of the module text, with the ``extra`` items."""
    return board(
        grouped_part("R1", 10, 10, pad("1", -1, 0, "A"), pad("2", 1, 0, "LINK"), pad("3", 0, 0.5, "GND")),
        grouped_part("R2", 10, 14, pad("1", -1, 0, "A"), pad("2", 1, 0, "GND")),
        grouped_part("R3", 35, 10, pad("1", -1, 0, "LINK"), pad("2", 1, 0, "B")),
        grouped_part("R4", 35, 14, pad("1", -1, 0, "GND"), pad("2", 1, 0, "B")),
        *extra,
    )


def segment(net: str, name: str) -> str:
    """A track of ``net`` with the UUID :func:`ident` gives ``name``."""
    return f'\t(segment (start 1 1) (end 2 1) (width 0.25) (layer "F.Cu") (net "{net}") (uuid "{ident(name)}"))'


def ground_via(x: float, y: float, name: str, *, locked: bool = False) -> str:
    """A 0.6 mm through via of ``GND`` with the UUID :func:`ident` gives ``name``."""
    lock = " (locked yes)" if locked else ""
    return (
        f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu"){lock} (net "GND") (uuid "{ident(name)}"))'
    )


def named_nets(args: Sequence[str]) -> list[str]:
    """The nets a router run was given."""
    rest = list(args[args.index("--nets") + 1 :])
    return rest[: next((i for i, word in enumerate(rest) if word.startswith("--")), len(rest))]


@dataclass
class FakeRouter:
    """A router that adds one track per net, and what it was asked.

    Attributes:
        fails: nets whose run exits 3 having printed ``no path``.
        hangs: nets whose run passes the timeout.
        bare: nets whose track gets no UUID.
        vias: nets that also get a via.
        starts: where the 1 mm track of a net starts, for a net whose track is not at (1, 1).
        seen: the nets, the folder's files and the board text of each run, in order.
        runs: the arguments of each run, in order.
    """

    fails: frozenset[str] = frozenset()
    hangs: frozenset[str] = frozenset()
    bare: frozenset[str] = frozenset()
    vias: frozenset[str] = frozenset()
    starts: Mapping[str, tuple[float, float]] = field(default_factory=dict[str, tuple[float, float]])
    seen: list[tuple[list[str], list[str], str]] = field(default_factory=list[tuple[list[str], list[str], str]])
    runs: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])

    def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
        """One run on ``copy``."""
        nets = named_nets(args)
        text = copy.read_text(encoding="utf-8")
        self.runs.append(tuple(args))
        self.seen.append((nets, sorted(path.name for path in copy.parent.iterdir()), text))
        if self.hangs & set(nets):
            raise ToolError("route.py did not finish in 1800 s")
        if self.fails & set(nets):
            return KrtRun(args=tuple(args), returncode=3, log="loading\nno path")
        added = [self._track(net) for net in nets]
        added += [
            f'\t(via (at 2 1) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}") (uuid "{ident(net + "v")}"))'
            for net in nets
            if net in self.vias
        ]
        added = with_raw_nets(added, text)  # as the real router: on the net the file holds
        copy.write_text(text.rstrip()[:-1] + "\n".join(added) + "\n)\n", encoding="utf-8")
        return KrtRun(args=tuple(args), returncode=0, log="")

    def _track(self, net: str) -> str:
        x, y = self.starts.get(net, (1, 1))
        track = segment(net, net).replace("(start 1 1) (end 2 1)", f"(start {x} {y}) (end {x + 1} {y})")
        return track.replace(f' (uuid "{ident(net)}")', "") if net in self.bare else track


def clean(text: str) -> DrcReport:
    """KiCad finds nothing on any board."""
    del text
    return DrcReport()


def error(kind: str, *items: str, x: float = 0.0) -> Violation:
    """A DRC error of ``kind`` at ``(x, 0)`` naming ``items`` by :func:`ident`."""
    at = Position(x=x, y=0.0)
    return Violation(type=kind, severity=Severity.ERROR, items=tuple(ReportItem(uuid=ident(i), pos=at) for i in items))


def open_link(net: str) -> Violation:
    """KiCad's unconnected item for ``net``."""
    item = ReportItem(uuid=ident("pad"), description=f"Pad 1 [{net}] of R1")
    return Violation(type="unconnected_items", severity=Severity.ERROR, items=(item, item))


@dataclass
class FakeKicad:
    """A refill and DRC whose report ``judge`` makes from the board text, after ``fill`` changed it.

    Attributes:
        judge: the report of a board text.
        fill: what the refill makes of a board text.
        checked: every board text it was given.
    """

    judge: Callable[[str], DrcReport] = clean
    fill: Callable[[str], str] = str
    checked: list[str] = field(default_factory=list[str])

    def __call__(self, staged: Path) -> DrcReport:
        """Refill and check the board ``staged``."""
        text = staged.read_text(encoding="utf-8")
        self.checked.append(text)
        staged.write_text(self.fill(text), encoding="utf-8")
        return self.judge(text)


def is_cut_out(text: str) -> bool:
    """Whether a board text is a cut-out: the block outline replaced the board's rectangle."""
    return '(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))' not in text
