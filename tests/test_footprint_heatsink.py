"""A screw hole turned into a plated heatsink pad with a grid of thermal vias."""

from __future__ import annotations

import itertools
import math

import pytest

from kicad_skill.footprint import Box, Footprint, FootprintError, Heatsink, ViaGrid, heatsink_pad

COPPER = Box(-3.0, -11.0, 5.0, -2.0)  # around the screw hole at (1, -8)
GRID = ViaGrid(drill=0.3, pad=0.6, pitch=1.5, keep_clear=2.0)


def test_the_screw_hole_becomes_a_plated_pad_covering_the_copper_box(small: Footprint) -> None:
    heatsink_pad(
        small, hole=small.pad("", kind="np_thru_hole"), heatsink=Heatsink(number="2", copper=COPPER, vias=GRID)
    )
    pad = small.pad("2", drill=3.0)
    assert (pad.kind, pad.shape, pad.at, pad.size) == ("thru_hole", "rect", (1.0, -8.0), (8.0, 9.0))
    assert pad.offset == (0.0, 1.5)  # copper centre (1, -6.5) minus hole (1, -8)
    assert pad.zone_connect == 2
    assert pad.layers == ("*.Cu", "*.Mask")


def test_vias_fill_the_copper_box_clear_of_its_edge_and_the_screw(small: Footprint) -> None:
    added = heatsink_pad(
        small, hole=small.pad("", kind="np_thru_hole"), heatsink=Heatsink(number="2", copper=COPPER, vias=GRID)
    )
    vias = [p for p in small.pads() if p.drill == 0.3]
    assert len(vias) == added > 0
    inner = Box(COPPER.x0 + 0.3, COPPER.y0 + 0.3, COPPER.x1 - 0.3, COPPER.y1 - 0.3)
    assert all(inner.contains(v.at) for v in vias)
    assert all(math.dist(v.at, (1.0, -8.0)) > 2.0 for v in vias)
    assert {(v.number, v.kind, v.shape, v.size, v.zone_connect) for v in vias} == {
        ("2", "thru_hole", "circle", (0.6, 0.6), 2)
    }


def test_the_via_grid_is_centred_and_spaced_at_its_pitch(small: Footprint) -> None:
    heatsink_pad(
        small,
        hole=small.pad("", kind="np_thru_hole"),
        heatsink=Heatsink(number="2", copper=COPPER, vias=ViaGrid(drill=0.3, pad=0.6, pitch=1.5, keep_clear=0.0)),
    )
    xs = sorted({v.at[0] for v in small.pads() if v.drill == 0.3})
    ys = sorted({v.at[1] for v in small.pads() if v.drill == 0.3})
    assert [round(b - a, 6) for a, b in itertools.pairwise(xs)] == [1.5] * (len(xs) - 1)
    assert round((xs[0] + xs[-1]) / 2, 6) == COPPER.centre[0]
    assert round((ys[0] + ys[-1]) / 2, 6) == COPPER.centre[1]
    assert len(xs) * len(ys) == len([p for p in small.pads() if p.drill == 0.3])


def test_a_copper_box_that_misses_the_hole_is_refused(small: Footprint) -> None:
    with pytest.raises(FootprintError, match="does not contain the hole"):
        heatsink_pad(
            small,
            hole=small.pad("", kind="np_thru_hole"),
            heatsink=Heatsink(number="2", copper=Box(10.0, 10.0, 12.0, 12.0), vias=GRID),
        )


def test_vias_bigger_than_their_pitch_are_refused() -> None:
    with pytest.raises(ValueError, match=r"pad 2 is not smaller than the pitch 1\.5"):
        ViaGrid(drill=0.3, pad=2.0, pitch=1.5, keep_clear=2.0)


def test_a_heatsink_exposed_on_top_only_masks_its_bottom_so_a_wave_cannot_fill_the_vias(small: Footprint) -> None:
    heatsink_pad(
        small,
        hole=small.pad("", kind="np_thru_hole"),
        heatsink=Heatsink(number="2", copper=COPPER, vias=GRID, mask=("F.Mask",)),
    )
    plated = [p for p in small.pads() if p.drill in (3.0, 0.3)]  # the heatsink pad and its vias, not lead 2
    assert len(plated) > 1
    assert {p.layers for p in plated} == {("*.Cu", "F.Mask")}
    assert Footprint.parse(small.text()).pad("2", drill=3.0).layers == ("*.Cu", "F.Mask")
