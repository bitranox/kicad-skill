"""Old ground vias in a new track's way, judged by the real KiCad; the router is stood in for.

The board is the ring board with a ``GND`` pour on the back. The router lays ``A`` as one straight track from R1's pad
2 to R2's pad 1, through stitching vias.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, FakeRouter, ident
from board_fixtures import needs_cli_and_footprints, ring_board
from role_fixtures import netlist_file

from kicad_skill.adapters.operations.block_route import BlockTools
from kicad_skill.adapters.operations.route_blocks import RouteBlocksData, route_blocks
from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.check.report import DrcReport

pytestmark = needs_cli_and_footprints

_NETS = {
    ("R1", "1"): "GND",
    ("R1", "2"): "A",
    ("R2", "1"): "A",
    ("R2", "2"): "L1",
    ("R3", "1"): "L2",
    ("R3", "2"): "B",
    ("R4", "1"): "B",
    ("R4", "2"): "GND",
}
_POUR = (
    f'\t(zone (net "GND") (layer "B.Cu") (uuid "{ident("pour")}") (name "pour GND") (hatch edge 0.5)\n'
    "\t\t(connect_pads (clearance 0.3)) (min_thickness 0.25) (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5))\n"
    "\t\t(polygon (pts (xy 1 1) (xy 59 1) (xy 59 49) (xy 1 49))))\n"
)
#: Where A's track runs.
_FROM, _TO = (20.16, 10.0), (25.0, 22.0)


def _beside(along: float, off: float) -> tuple[float, float]:
    """The spot ``along`` mm down the track and ``off`` mm beside it."""
    (x0, y0), (x1, y1) = _FROM, _TO
    length = math.hypot(x1 - x0, y1 - y0)
    dx, dy = (x1 - x0) / length, (y1 - y0) / length
    return round(x0 + along * dx - off * dy, 4), round(y0 + along * dy + off * dx, 4)


def _via(name: str, along: float, off: float, size: float = 0.6) -> str:
    x, y = _beside(along, off)
    return f'\t(via (at {x} {y}) (size {size}) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") (uuid "{ident(name)}"))\n'


@dataclass
class _Straight(FakeRouter):
    """A router that joins A's two pads by one track."""

    def _track(self, net: str) -> str:
        track = super()._track(net)
        where = f"(start {_FROM[0]} {_FROM[1]}) (end {_TO[0]} {_TO[1]})"
        return track.replace("(start 1 1) (end 2 1)", where) if net == "A" else track


@dataclass
class _Counted:
    """The refill and DRC a run uses, counted."""

    real: BlockTools = field(default_factory=lambda: BlockTools(router=_Straight()))
    count: int = 0

    def __call__(self, staged: Path) -> DrcReport:
        self.count += 1
        return self.real.refill(staged)


def _run(folder: Path, *items: str) -> tuple[RouteBlocksData, dict[str, str], int]:
    """The result of routing ``left``, the net of each item on the written board by UUID, and the board checks."""
    pcb = ring_board(folder / "b.kicad_pcb", nets=_NETS)
    pcb.write_text(insert_items(pcb.read_text(encoding="utf-8"), [_POUR, *items]), encoding="utf-8")
    checks = _Counted()
    request = RouteBlocksInput(netlist=str(netlist_file(folder / "b.net", BLOCKS)), blocks=("left",))
    outcome = route_blocks(pcb, request, tools=lambda: BlockTools(router=_Straight(), refill=checks))
    assert isinstance(outcome.data, RouteBlocksData)
    nets = {item.uuid: item.net for item in copper_items(pcb.read_text(encoding="utf-8"))}
    return outcome.data, nets, checks.count


def test_the_vias_that_touch_the_track_or_lie_too_close_go_and_what_hangs_on_them_stays(tmp_path: Path) -> None:
    """KiCad gives ``wide`` the net of the track it touches, and through the ground track ``end`` as well."""
    (x0, y0), (x1, y1) = _beside(9, 0.7), _beside(9, 4)
    track = (
        f'\t(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.2) (layer "F.Cu") (net "GND")'
        f' (uuid "{ident("track")}"))\n'
    )
    vias = (
        _via("on", 3, 0),
        _via("graze", 5, 0.35),
        _via("near", 7, 0.45),
        _via("far", 7, -1.0),
        _via("wide", 9, 0.7, size=1.2),
        _via("end", 9, 4),
    )
    data, nets, _ = _run(tmp_path, *vias, track)
    assert [(block.name, block.faults, block.written) for block in data.blocks] == [("left", [], True)]
    assert [(net.net, net.tracks, net.vias) for net in data.deleted_ground] == [("GND", 0, 4)]
    assert nets == {ident("A"): "A", ident("far"): "GND", ident("track"): "GND", ident("end"): "GND"}


@pytest.mark.parametrize("off", [0.45, 0.0])
def test_twelve_vias_in_the_way_cost_as_many_board_checks_as_one(tmp_path: Path, off: float) -> None:
    few, _, checks_for_one = _run(tmp_path / "few", _via("v0", 2, off))
    many, nets, checks_for_twelve = _run(tmp_path / "many", *(_via(f"v{i}", 2 + i * 0.8, off) for i in range(12)))
    assert [net.vias for data in (few, many) for net in data.deleted_ground] == [1, 12]
    assert nets == {ident("A"): "A"}
    assert checks_for_twelve == checks_for_one
