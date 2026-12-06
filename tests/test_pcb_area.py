"""What surrounds one place on a board: the parts, nets, free floor and findings an LLM reads before moving a part.

The window is the square of side ``2 * radius`` around the place. A part is in it when its courtyard reaches into
it; the free floor counts only board area, on a 0.25 mm grid.
"""

from __future__ import annotations

from role_fixtures import board, cap, filled, ic, part, track, via

from kicad_skill.domain.finding import Finding
from kicad_skill.domain.pcb.area import board_area
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles

#: U1 courtyard 18..22 x 9..11; C1 14..18 x 9..11 (it decouples U1.8); R1 far away.
TEXT = board(
    ic("U1", 20, 10),
    cap("C1", 16, 10, "100n"),
    part("R1", 40, 30),
    track("SIG", (20, 10.5), (30, 10.5)),
    via(24, 12, "GND"),
    via(40, 35, "GND"),
    filled("B.Cu", (0, 0, 50, 40)),
)
GEO = read_board(TEXT)


def test_the_parts_whose_courtyard_reaches_the_window_are_listed_with_their_place_and_roles() -> None:
    area = board_area(GEO, (20, 10), 5, roles=derive_roles(GEO))
    assert [(p.reference, p.centre, p.box, p.locked) for p in area.parts] == [
        ("C1", (16.0, 10.0), (14.0, 9.0, 18.0, 11.0), False),
        ("U1", (20.0, 10.0), (18.0, 9.0, 22.0, 11.0), False),
    ]
    assert {p.reference: p.roles for p in area.parts} == {"C1": ("decoupling for U1.8",), "U1": ("decoupled by C1",)}


def test_each_net_in_the_window_names_its_pads_and_counts_its_tracks_vias_and_zone() -> None:
    area = board_area(GEO, (20, 10), 5)
    assert [(n.name, n.pads, n.tracks, n.vias, n.zone) for n in area.nets] == [
        ("+5V", ("C1.1", "U1.8"), 0, 0, False),
        ("GND", ("C1.2", "U1.4"), 0, 1, True),
        ("SIG", ("U1.1",), 1, 0, False),
    ]


def test_the_free_floor_is_the_board_area_in_the_window_less_the_courtyards() -> None:
    area = board_area(GEO, (20, 10), 5)
    assert (area.box, area.board_mm2, area.free_mm2) == ((15.0, 5.0, 25.0, 15.0), 100.0, 86.0)
    assert all(type(v) is float for v in area.box)


def test_a_window_over_the_board_edge_counts_only_the_board() -> None:
    area = board_area(GEO, (2, 2), 5)
    assert (area.parts, area.board_mm2, area.free_mm2) == ((), 49.0, 49.0)


def test_only_the_findings_placed_in_the_window_are_kept() -> None:
    near = Finding("decoupling-distance", "warning", "C1 far", at=(21.0, 10.0), items=("C1",))
    far = Finding("pad-edge-distance", "warning", "R1 near edge", at=(40.0, 30.0), items=("R1",))
    nowhere = Finding("airwire-crossings", "info", "3 crossings")
    assert board_area(GEO, (20, 10), 5, findings=(near, far, nowhere)).findings == (near,)


def test_a_track_crossing_the_window_with_both_ends_outside_counts() -> None:
    crossing = read_board(board(track("X", (10, 10), (30, 10))))
    (net,) = board_area(crossing, (20, 10), 2).nets
    assert (net.name, net.tracks) == ("X", 1)
    assert board_area(crossing, (20, 20), 2).nets == ()


def test_the_roles_the_caller_gives_tag_each_part_and_name_its_block() -> None:
    given = GivenRoles(
        heat_sources=frozenset({"U1"}),
        precision_analog=frozenset({"C1"}),
        power_entry=("C1", "U1"),
        blocks={"U1": "mcu"},
    )
    area = board_area(GEO, (20, 10), 5, roles=derive_roles(GEO, given=given))
    assert {p.reference: (p.block, p.roles) for p in area.parts} == {
        "C1": ("", ("precision analog", "power entry 1 of 2", "decoupling for U1.8")),
        "U1": ("mcu", ("heat source", "power entry 2 of 2", "decoupled by C1")),
    }


def test_a_cut_out_in_the_window_is_not_board() -> None:
    holed = read_board(board('\t(gr_rect (start 20 8) (end 24 12) (layer "Edge.Cuts"))'))
    area = board_area(holed, (20, 10), 5)
    assert (area.board_mm2, area.free_mm2) == (84.0, 84.0)


def test_a_bulk_capacitor_is_tagged_bulk() -> None:
    bulk = read_board(board(ic("U1", 20, 10), cap("C2", 16, 10, "47u")))
    tags = {p.reference: p.roles for p in board_area(bulk, (20, 10), 5, roles=derive_roles(bulk)).parts}
    assert tags["C2"] == ("bulk for U1.8",)
