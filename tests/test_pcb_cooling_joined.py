"""The copper of a heat part's tab net joined to its tab, and the cooling report that reads it."""

from __future__ import annotations

from kicad_skill.adapters.operations.route_order import cooling_data
from kicad_skill.domain.pcb.cooling import Cooling, thermal_resistance
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon
from kicad_skill.domain.pcb.zones import ZoneShape, joined_fill_areas, zone_item

_TO252 = "Package_TO_SOT_SMD:TO-252-2"


def _zone(name: str, net: str, *fills: tuple[str, Box]) -> str:
    """A zone of ``net`` whose fill is the given (layer, box) pieces."""
    pieces = " ".join(
        f'(filled_polygon (layer "{layer}") (pts {" ".join(f"(xy {p.x} {p.y})" for p in box.polygon().points)}))'
        for layer, box in fills
    )
    return zone_item(net, fills[0][0], ZoneShape(Box(0, 0, 60, 40).polygon()), name=name).replace(
        "(polygon", pieces + " (polygon", 1
    )


def _board(*zones: str) -> str:
    return "(kicad_pcb (version 20250114)\n" + "\n".join(zones) + "\n)\n"


def test_a_pour_abutting_the_cooling_zone_is_joined_and_counted_per_layer() -> None:
    text = _board(
        _zone("cooling U1", "GNDD", ("F.Cu", Box(0, 0, 4, 4))),
        _zone("pour GNDD", "GNDD", ("F.Cu", Box(4, 0, 20, 10))),
        _zone("cooling U1 b", "GNDD", ("B.Cu", Box(0, 0, 4, 4))),
    )
    assert joined_fill_areas(text, "GNDD", Point(2, 2)) == {"F.Cu": 16.0 + 160.0, "B.Cu": 16.0}


def test_copper_apart_on_another_net_or_another_layer_is_not_joined() -> None:
    text = _board(
        _zone("cooling U1", "GNDD", ("F.Cu", Box(0, 0, 4, 4))),
        _zone("pour GNDD", "GNDD", ("F.Cu", Box(4.5, 0, 20, 10)), ("F.Cu", Box(4, 20, 8, 24))),
        _zone("pour GNDA", "GNDA", ("F.Cu", Box(-10, 0, 0, 4))),
        _zone("pour GNDD b", "GNDD", ("B.Cu", Box(4, 0, 20, 10))),
    )
    assert joined_fill_areas(text, "GNDD", Point(2, 2)) == {"F.Cu": 16.0}


def test_a_chain_of_abutting_zones_is_joined_through_its_middle_one() -> None:
    text = _board(
        _zone("cooling U1", "GNDD", ("F.Cu", Box(0, 0, 4, 4))),
        _zone("pour GNDD", "GNDD", ("F.Cu", Box(4, 0, 8, 4))),
        _zone("island GNDD", "GNDD", ("F.Cu", Box(8, 0, 10, 4))),
    )
    assert joined_fill_areas(text, "GNDD", Point(2, 2)) == {"F.Cu": 16.0 + 16.0 + 8.0}


def test_nothing_holds_the_point_so_nothing_is_joined() -> None:
    text = _board(_zone("pour GNDD", "GNDD", ("F.Cu", Box(4, 0, 20, 10))))
    assert joined_fill_areas(text, "GNDD", Point(2, 2)) == {}


def test_the_cooling_report_estimates_from_the_joined_copper_not_the_cooling_zones_alone() -> None:
    text = _board(
        _zone("cooling U1", "GNDD", ("F.Cu", Box(0, 0, 10, 10))),
        _zone("pour GNDD", "GNDD", ("F.Cu", Box(10, 0, 40, 20))),
    )
    cooling = Cooling("U1", _TO252, "2", "GNDD", Box(0, 0, 10, 10), (), Point(5, 5))
    (data,) = cooling_data(text, [cooling])
    assert (data.area_mm2, data.joined_mm2) == (100.0, 700.0)
    assert data.rth_c_per_w == round(thermal_resistance(_TO252, 700.0) or 0, 1)
    assert data.rth_c_per_w != round(thermal_resistance(_TO252, 100.0) or 0, 1)


def test_fills_a_rounding_step_apart_still_abut() -> None:
    text = _board(
        _zone("cooling U1", "GNDD", ("F.Cu", Box(0, 0, 4, 4))),
        _zone("pour GNDD", "GNDD", ("F.Cu", Box(4.005, 0, 20, 10))),
    )
    assert joined_fill_areas(text, "GNDD", Point(2, 2)) == {"F.Cu": 16.0 + 15.995 * 10}


def test_a_piece_whose_box_overlaps_but_whose_copper_stays_apart_is_not_joined() -> None:
    l_shape = Polygon((Point(4.5, 0), Point(20, 0), Point(20, 10), Point(0, 10), Point(0, 4.5), Point(4.5, 4.5)))
    pour = _zone("pour GNDD", "GNDD", ("F.Cu", Box(0, 0, 1, 1))).replace(
        "(pts (xy 0 0) (xy 1 0) (xy 1 1) (xy 0 1))",
        "(pts " + " ".join(f"(xy {q.x} {q.y})" for q in l_shape.points) + ")",
        1,
    )
    text = _board(_zone("cooling U1", "GNDD", ("F.Cu", Box(0, 0, 4, 4))), pour)
    assert joined_fill_areas(text, "GNDD", Point(2, 2)) == {"F.Cu": 16.0}


def test_two_pieces_of_one_zone_are_never_joined_to_each_other() -> None:
    text = _board(_zone("pour GNDD", "GNDD", ("F.Cu", Box(0, 0, 4, 4)), ("F.Cu", Box(4, 0, 8, 4))))
    assert joined_fill_areas(text, "GNDD", Point(2, 2)) == {"F.Cu": 16.0}
