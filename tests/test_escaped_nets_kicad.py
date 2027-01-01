"""``route-blocks`` on nets whose label holds a slash, judged by the real KiCad; the router is stood in for.

KiCad shows the net ``PWR/GND`` and writes it ``PWR{slash}GND``. Every test runs on a plain name too, the control: the
verdict does not depend on the spelling. All parts are 1206 resistors, their pads on the front copper.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from block_fixtures import FakeRouter, ident
from board_fixtures import Placed, board_text, needs_cli_and_footprints, with_nets
from role_fixtures import Rect, netlist_file

from kicad_skill.adapters.krt.router import KrtRun
from kicad_skill.adapters.operations.block_route import BlockTools
from kicad_skill.adapters.operations.ground_repair import ground_pours, repair_grounds
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.route_blocks import RouteBlocksData, route_blocks
from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
from kicad_skill.adapters.operations.staged_run import StagedRun
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import PourRules, insert_items
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.routing.raw_names import with_raw_nets
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.pads import PadView

pytestmark = needs_cli_and_footprints

_R1206 = "Resistor_SMD:R_1206_3216Metric"
_Pin = tuple[str, str]
_Spot = tuple[float, float]


def _placed(*parts: tuple[str, float, float]) -> list[Placed]:
    return [Placed(ref, x, y, _R1206) for ref, x, y in parts]


def _zone(net: str, layer: str, box: Rect) -> str:
    x0, y0, x1, y1 = box
    return (
        f'\t(zone (net "{net}") (layer "{layer}") (uuid "{ident(layer)}") (name "drawn {layer}") (hatch edge 0.5)\n'
        "\t\t(connect_pads (clearance 0.3)) (min_thickness 0.25)\n"
        "\t\t(fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5))\n"
        f"\t\t(polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))\n"
    )


def _path(net: str, spots: Sequence[_Spot]) -> list[str]:
    """Tracks of ``net`` from spot to spot on the front."""
    return [
        f"\t(segment (start {x0:.4f} {y0:.4f}) (end {x1:.4f} {y1:.4f}) (width 0.25) (layer "
        f'"F.Cu") (net "{net}") (uuid "{ident(f"{net}{i}")}"))\n'
        for i, ((x0, y0), (x1, y1)) in enumerate(pairwise(spots))
    ]


def _pad(text: str, ref: str, number: str) -> PadView:
    return next(pad for pad in read_board(text).footprint(ref).pads if pad.number == number)


@dataclass
class _Walls(FakeRouter):
    """A router that joins R1's pad 2 to R2's pad 1 by ``A`` once around the pad ``ringed``, 0.45 mm off its copper."""

    ringed: _Pin = ("R1", "1")

    def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
        if "A" in args:
            text = copy.read_text(encoding="utf-8")
            pad, a, b = _pad(text, *self.ringed), _pad(text, "R1", "2").centre, _pad(text, "R2", "1").centre
            half_w, half_h = pad.size[0] / 2 + 0.45, pad.size[1] / 2 + 0.45
            left, right = pad.centre.x - half_w, pad.centre.x + half_w
            top, low, middle = pad.centre.y - half_h, pad.centre.y + half_h, (a.y + b.y) / 2
            ring = [(right, low), (left, low), (left, top), (right, top)]
            across = [(a.x, top), (a.x, a.y), (a.x, middle), (b.x, middle), (b.x, b.y)]
            track = _path("A", [(right, top), *ring, *across])
            copy.write_text(insert_items(text, track), encoding="utf-8")
        return KrtRun(args=tuple(args), returncode=0, log="")


def _walled(folder: Path, text: str, ringed: _Pin, margin: float) -> tuple[Outcome, list[str]]:
    """The result of routing the block of R1 and R2 on the board ``text``, and what speaks against it."""
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    netlist = netlist_file(folder / "b.net", {"R1": "left", "R2": "left"})
    request = RouteBlocksInput(netlist=str(netlist), margin=margin)
    outcome = route_blocks(pcb, request, tools=lambda: BlockTools(router=_Walls(ringed=ringed)))
    assert isinstance(outcome.data, RouteBlocksData)
    return outcome, [fault.message for block in outcome.data.blocks for fault in block.faults]


@pytest.mark.parametrize("held", ["GND", "PWR{slash}GND", "/a/PWR{slash}GND"])
def test_a_ground_pad_a_block_walls_off_its_pour_is_refused(tmp_path: Path, held: str) -> None:
    pads = {("R1", "1"): held, ("R1", "2"): "A", ("R2", "1"): "A", ("R3", "1"): held, ("R3", "2"): held}
    text = with_nets(board_text(_placed(("R1", 15, 15), ("R2", 15, 22), ("R3", 40, 15))), pads)
    outcome, faults = _walled(tmp_path, insert_items(text, [_zone(held, "F.Cu", (1, 1, 59, 49))]), ("R1", "1"), 3)
    assert (outcome.answer, faults) == (Answer.NO, ["cut off their pour after the trial ground repair: R1.1"])
    assert outcome.skipped == ()


@pytest.mark.parametrize("held", ["+5V", "+5V{slash}USB"])
def test_a_supply_pad_a_block_walls_off_a_pour_that_had_an_open_pad_already_is_refused(
    tmp_path: Path, held: str
) -> None:
    """J3 lies outside the pour: the net is open before and after, so only its joined pads tell that J1 was lost."""
    parts = _placed(("R1", 25, 15), ("R2", 25, 22), ("J1", 20, 18), ("J2", 40, 19), ("J3", 55, 45))
    pads = {("R1", "2"): "A", ("R2", "1"): "A", **{(ref, "1"): held for ref in ("J1", "J2", "J3")}}
    text = insert_items(with_nets(board_text(parts), pads), [_zone(held, "F.Cu", (5, 5, 50, 40))])
    outcome, faults = _walled(tmp_path, text, ("J1", "1"), 11)
    lost = f"{unescape_string(held)} (J1.1)"
    assert (outcome.answer, faults) == (
        Answer.NO,
        [f"opens connections the board had, and the trial does not join them again: {lost}"],
    )


def _repaired(folder: Path, text: str, net: str) -> tuple[str, dict[str, int]]:
    """The board after the ground repair with the real KiCad, which saves it, and the vias; no pass may run."""
    copy = folder / "b.kicad_pcb"
    copy.write_text(text, encoding="utf-8")
    router = FakeRouter()
    run = StagedRun(router, copy)
    pours = ground_pours(read_board(text), [net])
    repair = repair_grounds(run, pours, OrderRequest(), refill=BlockTools(router).refill)
    assert router.runs == []
    assert repair.left is not None
    assert (repair.left.report.errors, repair.left.report.unconnected_items) == (0, ())
    return run.text, repair.stitched


@pytest.mark.parametrize("held", ["GND", "PWR{slash}GND", "/a/PWR{slash}GND", "/a/GND"])
def test_the_ground_repair_joins_an_island_by_a_via_on_the_net_of_the_pour(tmp_path: Path, held: str) -> None:
    """A closed ring of ``A`` cuts R1 off the front pour; the back pour runs under it. KiCad saved the via's net."""
    pads = {(ref, number): held for ref in ("R1", "R3") for number in ("1", "2")}
    text = with_nets(board_text(_placed(("R1", 15, 15), ("R3", 40, 15))), pads)
    ring = _path("A", [(9, 9), (21, 9), (21, 21), (9, 21), (9, 9)])
    down = f'\t(via (at 30 30) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{held}") (uuid "{ident("down")}"))\n'
    zones = [_zone(held, layer, (1, 1, 59, 49)) for layer in ("F.Cu", "B.Cu")]
    net = unescape_string(held)
    saved, stitched = _repaired(tmp_path, insert_items(text, [*zones, *ring, down]), net)
    assert stitched == {net: 1}
    assert sorted(item.net for item in copper_items(saved) if item.kind.value == "via") == [held, held]


@pytest.mark.parametrize("held", ["GND", "PWR{slash}GND", "/a/GND"])
def test_the_pour_a_ground_lacks_joins_its_pads(tmp_path: Path, held: str) -> None:
    pads = {(ref, number): held for ref in ("R1", "R3") for number in ("1", "2")}
    text = with_nets(board_text(_placed(("R1", 15, 15), ("R3", 40, 15))), pads)
    net = unescape_string(held)
    pours = ground_pours(read_board(text), [net])
    assert pours.rest == net
    drawn = insert_items(text, with_raw_nets(pours.items(PourRules()), text))
    saved, _ = _repaired(tmp_path, drawn, net)
    assert {zone.net for zone in read_board(saved).zones} == {net}
