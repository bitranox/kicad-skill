"""What the next drawing is asked for: ground ways that stay asked for, and room at starved pads."""

from __future__ import annotations

from test_pcb_redraw_problem import board, pour, smd

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_islands import BoardPad
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.redraw_asks import DrawingAsks, pour_room, relief_room

A, B, C, D = (BoardPad("U1", number, Point(float(number), 0.0)) for number in "1234")


def groups(asks: DrawingAsks, net: str = "GND") -> set[frozenset[BoardPad]]:
    found: dict[int, set[BoardPad]] = {}
    for pad, group in asks.links[net].items():
        found.setdefault(group, set()).add(pad)
    return {frozenset(pads) for pads in found.values()}


def test_a_ground_in_one_piece_is_asked_nothing_for() -> None:
    assert DrawingAsks().after({"GND": {A: 4, B: 4}, "GNDA": {C: 1}}, {}) == DrawingAsks()


def test_a_ground_whose_pads_fall_apart_is_asked_for_between_its_groups() -> None:
    asks = DrawingAsks().after({"GND": {A: 4, B: 4, C: 9}, "GNDA": {D: 1}}, {})
    assert set(asks.links) == {"GND"}
    assert groups(asks) == {frozenset({A, B}), frozenset({C})}


def test_a_way_once_asked_for_stays_so_when_the_next_board_has_it() -> None:
    first = DrawingAsks().after({"GND": {A: 1, B: 1, C: 2}}, {})
    assert first.after({"GND": {A: 7, B: 7, C: 7}}, {}) == first


def test_what_falls_apart_later_comes_on_top_of_what_was_asked_for() -> None:
    first = DrawingAsks().after({"GND": {A: 1, B: 1, C: 2, D: 2}}, {})
    second = first.after({"GND": {A: 1, B: 2, C: 1, D: 1}}, {})
    assert groups(second) == {frozenset({A}), frozenset({B}), frozenset({C, D})}


def test_the_numbers_of_the_groups_say_nothing() -> None:
    first = DrawingAsks().after({"GND": {A: 1, B: 1, C: 2}}, {})
    assert DrawingAsks().after({"GND": {A: 30, B: 30, C: 5}}, {}) == first


def test_room_once_given_stays_given() -> None:
    first = DrawingAsks().after({}, {A: 0.5})
    assert first.room == {A: 0.5}
    assert first.after({}, {B: 0.35}).room == {A: 0.5, B: 0.35}
    assert first.after({}, {}) == first
    assert first.after({}, {A: 0.35}).room == {A: 0.5}
    assert first.after({}, {A: 0.7}).room == {A: 0.7}


def test_the_room_is_the_width_of_the_spokes_and_never_less_than_was_measured() -> None:
    def zone(net: str, width: float) -> str:
        return pour(net, extra=f" (fill yes (thermal_gap 0.5) (thermal_bridge_width {width}))")

    text = board(smd("GND", 5, 5), smd("GNDA", 9, 5), smd("X", 12, 5), zone("GND", 0.6), zone("GNDA", 0.2))
    wide, narrow, bare = (BoardPad(f"R{x}_5", "1", Point(float(x), 5.0)) for x in (5, 9, 12))
    assert relief_room(text, read_board(text), [wide, narrow, bare]) == {wide: 0.6, narrow: 0.35, bare: 0.35}


def test_a_pad_only_room_can_join_is_no_reason_for_a_way_by_itself() -> None:
    walled = DrawingAsks().after({"GND": {A: 0, B: 0, C: 1}}, {C: 0.8}, only_room={C})
    assert (walled.links, walled.room) == ({}, {C: 0.8})
    # B on a piece of its own needs a way still, and the drawing knows every pad of the net
    both = DrawingAsks().after({"GND": {A: 0, B: 1, C: 2}}, {C: 0.8}, only_room={C})
    assert both.links == {"GND": {A: 0, B: 1, C: 2}}


def test_a_pad_its_pour_does_not_reach_gets_the_room_the_pour_needs_to_pass_a_track() -> None:
    def zone(net: str, clearance: float, spokes: float = 0.5) -> str:
        fill = f"(fill yes (thermal_gap 0.4) (thermal_bridge_width {spokes}))"
        return pour(net, extra=f" (connect_pads (clearance {clearance})) (min_thickness 0.2) {fill}")

    zones = (zone("GND", 0.5), zone("GNDA", 0.1), zone("GNDD", 0.5, spokes=1.2))
    text = board(smd("GND", 5, 5), smd("GNDA", 9, 5), smd("GNDD", 12, 5), smd("X", 15, 5), *zones)
    own, less, spokes, bare = (BoardPad(f"R{x}_5", "1", Point(float(x), 5.0)) for x in (5, 9, 12, 15))
    room = pour_room(text, read_board(text), iter([own, less, spokes, bare]), clearance=lambda net: 0.3)
    # the pour's own clearance to the track, the board's where that is larger, the spokes where they need more
    assert {pad: round(value, 6) for pad, value in room.items()} == {own: 0.8, less: 0.6, spokes: 1.2, bare: 0.35}
