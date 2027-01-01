"""Cooling copper laid on a board that has tracks and vias already: it never touches what stays, and KiCad agrees."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from board_fixtures import HAVE_KICAD_CLI
from cooled_board_fixtures import OUTSIDE, Q1, R1, cooled_board
from krt_fixtures import fake_build
from role_fixtures import board, track

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.operations.board_steer import steer_board_routes
from kicad_skill.adapters.operations.kept_cooling import cooling_shortfalls
from kicad_skill.adapters.operations.route_order import route_board_ordered
from kicad_skill.adapters.operations.routing_inputs import SteerInput
from kicad_skill.domain.pcb.cooling import (
    cooling_layout,
    cooling_zones,
    keepout_items,
    keepout_layers,
    via_items,
)
from kicad_skill.domain.pcb.cooling_room import crossed_layers, with_open_keepouts, with_room
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_clearances import NetClearances, net_clearances
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.cooling import Cooling

#: The track on the front ends on the pad of R1: KiCad gives a track that reaches no pad the net of what it touches.
#: The via lies between four thermal vias and touches none: KiCad would give one that does their net without a word.
#: Q1's tab pad reaches from 19.5 to 24.5 mm both ways, its thermal vias stand 1.2 mm apart from (22, 20).
_ARC = '\t(arc (start 24 12) (mid 27 20) (end 24 28) (width 0.25) (layer "B.Cu") (net "A"))'
_VIA = '\t(via (at 26.2 20.6) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "A"))'
_FOREIGN = {
    "front": (track("A", (26, 2), (26, 38)) + "\n" + track("A", (26, 38), (39, 35)), ("F.Cu",)),
    "back": (track("A", (22.5, 2), (22.5, 38), layer="B.Cu"), ("B.Cu",)),
    "arc": (_ARC, ("B.Cu",)),
    "via": (_VIA, ()),
    "own net": (track("GND", (26, 2), (26, 38)), ("F.Cu",)),
}
_CLASSES = [
    {"name": "Default", "clearance": 0.2},
    {"name": "Wide", "clearance": 0.6, "priority": 0},
    {"name": "Slim", "clearance": 0.1, "priority": 1},
]
_HOLE = '{"board": {"design_settings": {"rules": {"min_hole_clearance": 0.6}}}}'
_WIDE = json.dumps(
    {"net_settings": {"classes": _CLASSES, "netclass_patterns": [{"netclass": "Wide", "pattern": "A"}]}, "board": {}}
)


def _layout(text: str) -> Cooling:
    (cooling,) = cooling_layout(read_board(text), ["Q1"])
    return cooling


def _laid(text: str, project: str | None) -> str:
    """The board with the cooling copper of Q1 that has room on it."""
    cooling = _layout(text)
    given = with_room(read_board(text), [cooling], net_clearances(project))
    laid = insert_items(text, [*keepout_items([cooling]), *via_items(given), *cooling_zones([cooling])])
    return with_open_keepouts(laid, [cooling])


def _errors(folder: Path, text: str, project: str | None) -> list[str]:
    """The kinds of DRC errors on the board that come from copper meeting other copper or a keep-out."""
    pcb = folder / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    if project is not None:
        pcb.with_suffix(".kicad_pro").write_text(project, encoding="utf-8")
    kinds = {"clearance", "shorting_items", "items_not_allowed", "hole_clearance", "tracks_crossing"}
    return [found.type for found in refill_and_check(pcb).violations if found.type in kinds]


@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
@pytest.mark.parametrize("project", [None, _WIDE, _HOLE], ids=["default", "wide class", "hole"])
@pytest.mark.parametrize("kind", _FOREIGN)
def test_kicad_finds_nothing_wrong_with_cooling_copper_beside_copper_that_stays(
    tmp_path: Path, kind: str, project: str | None
) -> None:
    text = board(Q1, R1, OUTSIDE, _FOREIGN[kind][0])
    laid = _laid(text, project)
    assert _errors(tmp_path, laid, project) == []


@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
@pytest.mark.parametrize("kind", _FOREIGN)
def test_the_whole_cooling_copper_on_the_same_board_is_a_fault_to_kicad(tmp_path: Path, kind: str) -> None:
    """The control of the test above: the same board with every via and the whole keep-out."""
    text = board(Q1, R1, OUTSIDE, _FOREIGN[kind][0])
    cooling = _layout(text)
    laid = insert_items(text, [*keepout_items([cooling]), *via_items([cooling]), *cooling_zones([cooling])])
    assert _errors(tmp_path, laid, None)


@pytest.mark.parametrize("kind", _FOREIGN)
def test_the_keep_out_comes_off_the_layers_a_track_lies_in_it_on_and_no_other(kind: str) -> None:
    item, crossed = _FOREIGN[kind]
    text = board(Q1, R1, OUTSIDE, item)
    laid, cooling = _laid(text, None), _layout(text)
    assert crossed_layers(read_board(text), cooling) == crossed
    assert keepout_layers(laid, cooling) == tuple(layer for layer in ("F.Cu", "B.Cu") if layer not in crossed)
    assert laid.count('"kicad_skill:cooling Q1"') == 2


def test_a_keep_out_with_a_track_on_both_layers_goes_whole() -> None:
    text = board(Q1, R1, OUTSIDE, _FOREIGN["front"][0], _FOREIGN["back"][0])
    assert "cooling-keepout" not in _laid(text, None)


def test_only_the_vias_too_close_to_copper_of_another_net_are_left_out() -> None:
    """A 0.25 mm track at x = 26 takes the columns nearer than 0.625 mm: that of 25.6 and no other."""
    text = board(Q1, R1, OUTSIDE, _FOREIGN["front"][0])
    cooling = _layout(text)
    (room,) = with_room(read_board(text), [cooling], NetClearances())
    gone = set(cooling.vias) - set(room.vias)
    assert gone
    assert gone == {at for at in cooling.vias if abs(at.x - 26) < 0.625}


def test_a_via_at_exactly_the_clearance_stands_and_one_a_hair_nearer_does_not() -> None:
    near = board(Q1, R1, track("A", (26.225, 2), (26.225, 38)))
    nearer = board(Q1, R1, track("A", (26.224, 2), (26.224, 38)))
    counts = [len(with_room(read_board(text), [_layout(text)], NetClearances())[0].vias) for text in (near, nearer)]
    beside = [round(abs(at.x - 26.225), 4) for at in _layout(near).vias]
    assert 0.625 in beside, "the premise: a column at exactly the clearance"
    assert counts[0] == len(beside) - sum(apart < 0.625 for apart in beside)
    assert counts[1] < counts[0]


def test_own_copper_takes_no_via_away() -> None:
    text = board(Q1, R1, _FOREIGN["own net"][0])
    cooling = _layout(text)
    assert with_room(read_board(text), [cooling], NetClearances()) == (cooling,)


def test_what_is_left_out_is_named_with_its_number_and_the_layer() -> None:
    text = board(Q1, R1, OUTSIDE, _FOREIGN["front"][0])
    cooling, laid = _layout(text), _laid(text, None)
    planned, crowded = len(cooling.vias), sum(abs(at.x - 26) < 0.625 for at in cooling.vias)
    (entry,) = cooling_shortfalls(laid, [cooling], NetClearances())
    assert (entry.what, entry.reason) == (
        "cooling Q1",
        f"{planned - crowded} of the {planned} thermal vias laid out for it are on the board; {crowded} had no room"
        " beside tracks or vias that stay; its keep-out is left off F.Cu, where a track lies in it",
    )


@pytest.mark.parametrize(
    ("project", "gap"),
    [
        (None, 0.2),
        ("no json", 0.2),
        ('{"net_settings": {"classes": [{"name": "Default", "clearance": 0.3}]}}', 0.3),
        (_WIDE, 0.6),
        (_WIDE.replace('"pattern": "A"', '"pattern": "a"'), 0.2),
        (_WIDE.replace('"pattern": "A"', '"pattern": "[AB]"'), 0.6),
        (_WIDE.replace('"pattern": "A"', '"pattern": "(A"'), 0.2),
        (_WIDE.replace('"netclass_patterns"', '"netclass_assignments": {"A": ["Slim", "Wide"]}, "x"'), 0.6),
        (_WIDE.replace('"netclass_patterns"', '"netclass_assignments": {"A": "Wide"}, "x"'), 0.6),
        (_WIDE.replace('"netclass_patterns"', '"netclass_assignments": {"A": ["Slim"]}, "x"'), 0.2),
        (_WIDE.replace('"netclass_patterns"', '"netclass_assignments": {"A": ["Slim"], "GND": ["Slim"]}, "x"'), 0.1),
        ('{"board": {"design_settings": {"rules": {"min_clearance": 0.35}}}}', 0.35),
    ],
)
def test_the_clearance_between_two_nets_is_the_one_kicad_applies(project: str | None, gap: float) -> None:
    """Each row as KiCad 10.0.8 judged it on a board with the two nets."""
    found = net_clearances(project)
    assert found.between("A", "GND") == found.between("GND", "A") == gap


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_route_all_leaves_out_the_thermal_vias_on_a_track_that_stays_and_names_them(tmp_path: Path) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    text = board(Q1, R1, OUTSIDE, _FOREIGN["front"][0])
    pcb.write_text(text, encoding="utf-8")
    order = OrderRequest(given=GivenRoles(heat_sources=frozenset({"Q1"})))
    outcome = route_board_ordered(pcb, order=order, settings=fake_build(tmp_path / "cache"), keep_partial=True)
    written = pcb.read_text(encoding="utf-8")
    cooling = _layout(text)
    crowded = sum(abs(at.x - 26) < 0.625 for at in cooling.vias)
    (reason,) = [entry.reason for entry in outcome.skipped if entry.what == "cooling Q1"]
    assert f"; {crowded} had no room beside tracks or vias that stay; " in reason
    assert keepout_layers(written, cooling) == ("B.Cu",)
    assert {via.net for via in read_board(written).vias} == {"GND"}
    assert _errors(tmp_path, written, None) == []


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_steer_routes_names_a_thermal_via_a_run_took_and_routed_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = cooled_board()
    at = max(_layout(text).vias, key=lambda via: (via.y, via.x))
    taken = f'(via (at {at.x:g} {at.y:g}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))'
    assert taken in text
    monkeypatch.setenv("FAKE_KRT_SWAP", json.dumps([taken, track("A", (at.x, at.y), (39, 35))]))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(text, encoding="utf-8")
    args = SteerInput.model_validate({"passes": [{"nets": ["IN"]}], "keep": "always"})
    outcome = steer_board_routes(pcb, args, settings=fake_build(tmp_path / "cache"))
    reasons = [entry.reason for entry in outcome.skipped if entry.what == "cooling Q1"]
    assert len(reasons) == 1 and " had no room beside tracks or vias that stay" in reasons[0]
