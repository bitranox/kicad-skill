"""The thermal vias of a heat part that ``board move`` moved: every command that lays new ones takes the old ones off.

``board move`` leaves the cooling copper where it lay, so the zones tell the old place and the part does not.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

import pytest
from board_fixtures import HAVE_KICAD_CLI
from cooled_board_fixtures import OUTSIDE, R1, RULES
from krt_fixtures import fake_build
from role_fixtures import board, pad, part

from kicad_skill.adapters.operations.ground_repair import with_cooling_areas
from kicad_skill.adapters.operations.kept_cooling import rerouted_cooling
from kicad_skill.adapters.operations.route_order import route_board_ordered
from kicad_skill.domain.pcb.block_moves import move_on_board, unmoved_board
from kicad_skill.domain.pcb.cooling import CoolingRules, cooling_layout, cooling_zones, keepout_items, via_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import without_laid_cooling
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

_TABS = pytest.mark.parametrize("tab", ["GND", "OUT"])


def _q1(tab: str, y: float) -> str:
    return part("Q1", 20, y, pad("1", -4, 0, "IN"), pad("2", 2, 0, tab, w=5, h=5))


class _Moved(NamedTuple):
    """A board whose heat part Q1 was moved 12 mm down after its cooling copper was laid."""

    text: str
    box: Box
    vias: tuple[Point, ...]

    def old(self, text: str) -> set[Point]:
        """Which of the old thermal vias are on the board ``text``."""
        return {via.position for via in read_board(text).vias} & set(self.vias)


def _via(at: Point, net: str, ident: str, *, lock: str = "") -> str:
    layers = f'(layers "F.Cu" "B.Cu"){lock}'
    return f'\t(via (at {at.x:g} {at.y:g}) (size 0.6) (drill 0.3) {layers} (net "{net}") (uuid "{ident}"))\n'


def _moved(tab: str, *extra: str) -> _Moved:
    text = board(_q1(tab, 20), R1, OUTSIDE)
    (laid,) = cooling_layout(read_board(text), ["Q1"])
    assert len(laid.vias) > 3
    cooled = insert_items(text, [*keepout_items([laid]), *via_items([laid]), *cooling_zones([laid]), *extra])
    moved = cooled.replace(_q1(tab, 20).strip(), _q1(tab, 32).strip())
    assert moved != cooled
    return _Moved(moved, laid.box, laid.vias)


def _standing(text: str) -> set[Point]:
    return {via.position for via in read_board(text).vias}


@_TABS
def test_a_move_takes_the_old_thermal_vias_off_and_leaves_the_via_outside_the_old_box(tab: str) -> None:
    given = _moved(tab)
    moved = move_on_board(given.text, [PartMove("Q1", shift=(1, 0))], RULES)
    assert (given.old(moved.text), moved.cooled, moved.left) == (set(), ("Q1",), ())
    assert _standing(moved.text) == {Point(45, 5)}


@_TABS
def test_the_board_without_the_move_loses_the_same_vias(tab: str) -> None:
    given = _moved(tab)
    moved = move_on_board(given.text, [PartMove("Q1", shift=(1, 0))], RULES)
    assert _standing(unmoved_board(given.text, moved, RULES.grounds).text) == {Point(45, 5)}


@_TABS
def test_a_reroute_of_the_moved_part_takes_its_old_thermal_vias_off(tab: str) -> None:
    given = _moved(tab)
    (new,) = cooling_layout(read_board(given.text), ["Q1"])
    cooling = rerouted_cooling(given.text, ("Q1",), NetClearances(), CoolingRules())
    assert _standing(cooling.text) == {Point(45, 5), *new.vias}


@_TABS
def test_cooling_areas_laid_again_take_the_old_thermal_vias_off(tab: str) -> None:
    given = _moved(tab)
    layout = cooling_layout(read_board(given.text), ["Q1"])
    assert _standing(with_cooling_areas(given.text, layout, NetClearances())) == {Point(45, 5), *layout[0].vias}


def test_a_locked_via_at_the_old_place_stays_and_its_net_is_told() -> None:
    at = Point(20, 14)
    given = _moved("GND", _via(at, "GND", "mine", lock=" (locked yes)"))
    assert given.box.contains(at)
    moved = move_on_board(given.text, [PartMove("Q1", shift=(1, 0))], RULES)
    assert (_standing(moved.text), moved.left) == ({Point(45, 5), at}, ("GND",))
    cooling = rerouted_cooling(given.text, ("Q1",), NetClearances(), CoolingRules())
    assert at in _standing(cooling.text)
    assert cooling.left == ("GND",)


def test_a_via_of_a_block_group_at_the_old_place_stays() -> None:
    at = Point(20, 14)
    given = _moved("GND", _via(at, "GND", "held"), '\t(group "block:a" (uuid "g1") (members "held"))\n')
    layout = cooling_layout(read_board(given.text), ["Q1"])
    bare = without_laid_cooling(given.text, layout)
    assert (_standing(bare.text), bare.locked) == ({Point(45, 5), at}, ())


def test_a_signal_via_a_track_ends_on_is_no_thermal_via() -> None:
    at = Point(20, 14)
    track = '\t(segment (start 20 14) (end 5 14) (width 0.25) (layer "F.Cu") (net "OUT") (uuid "t1"))\n'
    given = _moved("OUT", _via(at, "OUT", "mine"), track)
    layout = cooling_layout(read_board(given.text), ["Q1"])
    assert _standing(without_laid_cooling(given.text, layout).text) == {Point(45, 5), at}


def test_the_keep_out_alone_still_tells_the_old_place() -> None:
    given = _moved("GND")
    text = "".join(line for line in given.text.splitlines(keepends=True) if '"kicad_skill:cooling Q1"' not in line)
    assert text != given.text
    layout = cooling_layout(read_board(text), ["Q1"])
    assert _standing(without_laid_cooling(text, layout).text) == {Point(45, 5)}


def test_without_zones_and_keep_out_nothing_tells_the_old_place() -> None:
    given = _moved("GND")
    text = "".join(line for line in given.text.splitlines(keepends=True) if "kicad_skill:cooling" not in line)
    layout = cooling_layout(read_board(text), ["Q1"])
    assert without_laid_cooling(text, layout).text == text


def _routed_all(folder: Path, text: str, tab: str) -> tuple[str, Outcome]:
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    order = OrderRequest(given=GivenRoles(heat_sources=frozenset({"Q1"})))
    outcome = route_board_ordered(pcb, order=order, settings=fake_build(folder / "cache"), keep_partial=True)
    written = pcb.read_text(encoding="utf-8")
    assert f'"{tab}"' in written and re.search("kicad_skill:cooling Q1", written)
    return written, outcome


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_route_all_drills_no_thermal_via_a_second_time(tmp_path: Path) -> None:
    folders = tmp_path / "once", tmp_path / "twice"
    for folder in folders:
        folder.mkdir()
    once, _ = _routed_all(folders[0], _moved("GND").text, "GND")
    twice, _ = _routed_all(folders[1], once, "GND")
    assert len(read_board(twice).vias) == len(read_board(once).vias)


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
@_TABS
def test_route_all_takes_the_old_thermal_vias_off_and_names_a_locked_one(tmp_path: Path, tab: str) -> None:
    at = Point(20, 14)
    given = _moved(tab, _via(at, tab, "00000000-0000-4000-8000-00000000000a", lock=" (locked yes)"))
    written, outcome = _routed_all(tmp_path, given.text, tab)
    (new,) = cooling_layout(read_board(given.text), ["Q1"])
    assert given.old(written) - set(new.vias) == set()
    assert {at, Point(45, 5), *new.vias} <= _standing(written)
    told = [(entry.what, entry.reason) for entry in outcome.skipped]
    assert (f"net {tab}", "a track or via of it is locked and stays at the old place") in told
