"""Room for reference labels while the placer packs: every label then finds a spot (rule 30)."""

from __future__ import annotations

from dataclasses import replace

from role_fixtures import board, pad

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.label_room import Label, label_clear, label_gap
from kicad_skill.domain.pcb.placer import Fill, PlacementSpec, Placer, Region, Spot
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.silk import SilkLimits


def labelled(ref: str, x: float, y: float, *, net: str = "A") -> str:
    """A 4 x 2 mm part with two pads and its reference shown on the front silkscreen at 1 mm."""
    return (
        f'\t(footprint "Lib:X" (layer "F.Cu") (at {x} {y})'
        f' (property "Reference" "{ref}" (at 0 -2.5 0) (layer "F.SilkS")'
        " (effects (font (size 1 1) (thickness 0.15))))"
        f' (attr smd) (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) {pad("1", -1, 0, net)} {pad("2", 1, 0, net)})'
    )


ROW = tuple(f"R{i}" for i in range(1, 16))


def _packed(*, label_room: bool) -> list[str]:
    """Fifteen labelled parts packed into a 30 x 20 mm region, then their references placed: the no-spot refs."""
    text = board(*(labelled(ref, 45, 35) for ref in ROW))
    placer = Placer(text)
    spec = PlacementSpec(regions=(Region(Box(5, 5, 35, 25), ROW, Fill.ROWS),), label_room=label_room)
    placer.apply(spec)
    placed = placer.place_references()
    return sorted(ref for f in placed.findings if f.rule == "reference-no-spot" for ref in f.items[:1])


def test_packed_parts_leave_every_reference_a_spot() -> None:
    assert _packed(label_room=True) == []


def test_without_label_room_the_same_packing_strands_references() -> None:
    assert _packed(label_room=False) != []


def test_a_part_keeps_off_the_label_spot_of_a_part_already_placed() -> None:
    text = board(labelled("R1", 20, 20), labelled("R2", 45, 35))
    placer = Placer(text)
    placer.apply(PlacementSpec(fixed={"R1": Spot(20, 20)}))
    placer.pack(Box(16, 15, 24, 25), ["R2"])
    r1 = read_board(placer.text()).footprint("R1").courtyard_box
    r2 = read_board(placer.text()).footprint("R2").courtyard_box
    label_above_r1 = Box(r1.x0, r1.y0 - 0.25 - 1.3, r1.x1, r1.y0 - 0.25)
    assert r2.y1 + label_gap() <= label_above_r1.y0 + 1e-6 or r2.y0 >= r1.y1


def test_a_part_on_the_top_edge_takes_its_label_below() -> None:
    text = board(labelled("R1", 45, 35))
    placer = Placer(text)
    placer.pack(Box(1.5, 1.5, 20, 10), ["R1"])
    assert placer.centre("R1").y == 2.5
    placed = placer.place_references()
    assert placed.findings == ()
    fp = read_board(placed.text).footprint("R1")
    assert fp.reference_text is not None
    assert fp.reference_text.position.y > fp.courtyard_box.y1


def test_the_label_gap_is_the_first_offset_plus_the_own_margin() -> None:
    assert label_gap(SilkLimits(offsets=(0.4, 1.0), own_margin=0.6)) == 1.0


def test_labels_keep_a_text_height_apart_and_the_gap_from_courtyards() -> None:
    label = Label(Box(0, 0, 2, 1), 1.0)
    beside = Label(Box(2.9, 0, 4.9, 1), 1.0)
    assert not label_clear(label, courtyards=(), labels=(beside,), gap=0.75)
    assert label_clear(label, courtyards=(), labels=(replace(beside, box=Box(3.0, 0, 5.0, 1)),), gap=0.75)
    assert not label_clear(label, courtyards=(Box(0, 1.7, 2, 3),), labels=(), gap=0.75)
    assert label_clear(label, courtyards=(Box(0, 1.75, 2, 3),), labels=(), gap=0.75)
