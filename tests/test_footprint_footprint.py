"""The footprint model: read pads, pick one, swap outlines, write reproducible text."""

from __future__ import annotations

import pytest
from kicad_fixtures import SMALL

from kicad_skill.footprint import Box, Footprint, FootprintError, PadSpec


def test_pads_are_read_with_number_kind_position_and_drill(small: Footprint) -> None:
    got = [(p.number, p.kind, p.at, p.drill) for p in small.pads()]
    assert got == [
        ("", "np_thru_hole", (1.0, -8.0), 3.0),
        ("1", "thru_hole", (0.0, 0.0), 0.8),
        ("2", "thru_hole", (2.0, 0.0), 0.8),
    ]


def test_a_pad_is_picked_by_number_and_kind(small: Footprint) -> None:
    assert small.pad("", kind="np_thru_hole").at == (1.0, -8.0)
    assert small.pad("2").drill == 0.8


def test_picking_a_missing_or_ambiguous_pad_is_refused_by_name(small: Footprint) -> None:
    with pytest.raises(FootprintError, match="Small_TabDown has no pad '7'"):
        small.pad("7")
    small.add_pad(PadSpec("2", kind="thru_hole", shape="circle", at=(5.0, 5.0), size=(0.6, 0.6), drill=0.3))
    with pytest.raises(FootprintError, match="Small_TabDown has 2 pads '2'"):
        small.pad("2")
    assert small.pad("2", drill=0.3).at == (5.0, 5.0)


def test_removing_a_layer_s_graphics_leaves_the_other_layers(small: Footprint) -> None:
    assert small.remove_graphics({"F.SilkS", "F.CrtYd"}) == 2
    assert [g.layer for g in small.graphics()] == ["F.Fab"]


def test_an_added_rectangle_is_read_back(small: Footprint) -> None:
    small.add_rect(Box(-3.0, -11.0, 5.0, 1.0), layer="F.CrtYd", width=0.05)
    rect = next(g for g in small.graphics() if g.layer == "F.CrtYd" and g.kind == "fp_rect")
    assert (rect.kind, rect.start, rect.end) == ("fp_rect", (-3.0, -11.0), (5.0, 1.0))


def test_rename_sets_the_name_the_value_text_and_the_description(small: Footprint) -> None:
    small.rename("Small_Heatsink", description="with a heatsink pad")
    again = Footprint.parse(small.text())
    assert again.name == "Small_Heatsink"
    assert again.property("Value") == "Small_Heatsink"
    assert again.description == "with a heatsink pad"


def test_a_property_is_moved(small: Footprint) -> None:
    small.move_property("Reference", (1.0, 3.0))
    assert Footprint.parse(small.text()).property_at("Reference") == (1.0, 3.0)


def test_the_text_is_reproducible_and_its_uuids_follow_the_name(small: Footprint) -> None:
    small.add_rect(Box(0.0, 0.0, 1.0, 1.0), layer="F.SilkS", width=0.12)
    first, second = small.text(), small.text()
    assert first == second
    other = Footprint.parse(first)
    other.rename("Another_Name")
    assert other.text().count("uuid") == first.count("uuid")
    assert set(_uuids(other.text())).isdisjoint(_uuids(first))


def test_text_round_trips_through_the_parser(small: Footprint) -> None:
    again = Footprint.parse(small.text())
    assert [(p.number, p.at) for p in again.pads()] == [(p.number, p.at) for p in small.pads()]
    assert again.text() == small.text()


def test_a_box_knows_its_size_and_centre() -> None:
    box = Box(-2.0, -10.0, 4.0, -2.0)
    assert (box.width, box.height, box.centre) == (6.0, 8.0, (1.0, -6.0))
    assert box.contains((1.0, -8.0)) and not box.contains((5.0, 0.0))
    assert box.grown(1.0) == Box(-3.0, -11.0, 5.0, -1.0)


def test_a_box_given_corners_in_the_wrong_order_is_refused() -> None:
    with pytest.raises(ValueError, match="x0 must be below x1"):
        Box(4.0, 0.0, 1.0, 1.0)


def test_text_that_is_not_a_footprint_is_refused() -> None:
    with pytest.raises(FootprintError, match="not a KiCad footprint"):
        Footprint.parse("(kicad_symbol_lib (version 1))")


def _uuids(text: str) -> list[str]:
    return [part.split('"')[1] for part in text.split("(uuid ")[1:]]


def test_merging_adds_the_other_footprint_s_pads_and_drawings_shifted_by_the_offset(small: Footprint) -> None:
    other = Footprint.parse(SMALL)
    pads_before, shapes_before = len(small.pads()), len(small.graphics())
    small.merge(other, offset=(10.0, 20.0))
    added = small.pads()[pads_before:]
    assert [(p.number, p.at) for p in added] == [("", (11.0, 12.0)), ("1", (10.0, 20.0)), ("2", (12.0, 20.0))]
    shapes = small.graphics()[shapes_before:]
    assert [(g.layer, g.start, g.end) for g in shapes] == [
        ("F.SilkS", (8.0, 10.0), (14.0, 10.0)),
        ("F.CrtYd", (7.8, 9.8), (14.2, 9.8)),
        ("F.Fab", (8.0, 10.0), (14.0, 18.0)),
    ]
    assert small.property("Reference") == "REF**"  # properties are not copied
    assert len(Footprint.parse(small.text()).pads()) == len(small.pads())


def test_merging_moves_a_pad_but_keeps_its_drill_offset_relative_to_it(small: Footprint) -> None:
    other = Footprint.parse(SMALL)
    other.replace_pad(
        other.pad("", kind="np_thru_hole"),
        PadSpec(
            number="9", kind="thru_hole", shape="rect", at=(1.0, -8.0), size=(4.0, 4.0), drill=3.0, offset=(0.5, 1.5)
        ),
    )
    small.merge(other, offset=(10.0, 20.0))
    moved = small.pad("9")
    assert (moved.at, moved.offset) == ((11.0, 12.0), (0.5, 1.5))
