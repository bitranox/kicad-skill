"""What counts as a mounting hole, and what the commands do with a connector that brings mounting holes along."""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part

from kicad_skill.adapters.operations.place_auto import PlaceRequest, placer_options
from kicad_skill.domain.pcb.floorplan import plan_blocks
from kicad_skill.domain.pcb.geometry import FootprintView, read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.lint_support import is_hole
from kicad_skill.domain.pcb.placer import Placer
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.routing.order import OrderRequest

_DSUB = "Connector_Dsub:DSUB-9_Pins_Horizontal_P2.77x2.84mm_EdgePinOffset9.90mm_Housed_MountingHolesOffset11.32mm"
_MODULE = "Module:Adafruit_Feather_WithMountingHoles"
_SCREW = '(pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu" "*.Mask"))'


def _drilled(number: str, x: float, net: str = "") -> str:
    on = f' (net "{net}")' if net else ""
    return f'(pad "{number}" thru_hole circle (at {x} 0) (size 1 1) (drill 0.6) (layers "*.Cu" "*.Mask"){on})'


def _with_holes(ref: str, x: float, y: float, fp_id: str = _DSUB) -> str:
    """A part with two pins and, unnumbered, the plated hole of its screw."""
    return part(ref, x, y, _drilled("1", -1, "A"), _drilled("2", 1, "B"), _drilled("", 0), fp_id=fp_id)


def _view(ref: str, fp_id: str, *pads: str) -> FootprintView:
    return read_board(board(part(ref, 10, 10, *pads, fp_id=fp_id))).footprints[0]


@pytest.mark.parametrize(
    ("ref", "fp_id", "pads"),
    [
        ("H1", "Lib:Anything", (_drilled("1", -1), _drilled("2", 1))),
        ("MH2", "Lib:Anything", ()),
        ("REF**", "MountingHole:MountingHole_3.2mm_M3", (_SCREW,)),
        ("REF**", "MountingHole_3.2mm_M3", (_SCREW,)),
        ("X1", "MountingHole:M3", (_SCREW,)),
        ("X1", "MyLib:M3_MountingHole_Pad_Via", (_drilled("1", 0), _drilled("1", 1))),
        ("X1", "MyLib:Case_MountingHoles", (_SCREW,)),
        ("X1", "MyLib:MountingHole_M3_Ring", (_drilled("1", -2), _drilled("2", 2), _SCREW)),
        ("X1", "MyLib:Slot_MountingHole", (_drilled("1", 1), _SCREW)),
        ("X1", "MyLib:MountingHole_Outline", ()),
    ],
    ids=[
        "reference H",
        "reference MH",
        "stock",
        "no library",
        "named by its library",
        "pad and vias",
        "plural",
        "ring of numbered pads",
        "pad beside a bare hole",
        "bare",
    ],
)
def test_a_mounting_hole_of_the_library_or_of_the_users_own_is_one(ref: str, fp_id: str, pads: tuple[str, ...]) -> None:
    assert is_hole(_view(ref, fp_id, *pads))


@pytest.mark.parametrize("fp_id", [_DSUB, _MODULE, "MyLib:Plug_MountingHole", "Lib:R"])
def test_a_part_with_pins_is_no_mounting_hole_whatever_its_name_says(fp_id: str) -> None:
    pins = (_drilled("1", -1, "A"), _drilled("2", 1, "B"), _drilled("", 0))
    assert not is_hole(_view("J1", fp_id, *pins))


def _rule(text: str, rule: str) -> list[tuple[str, ...]]:
    return [finding.items for finding in lint_board(read_board(text)) if finding.rule == rule]


def test_the_lint_keeps_no_washer_clear_at_the_pins_of_a_connector() -> None:
    near = part("R1", 25, 24, pad("1", -1, 0, "A"), pad("2", 1, 0, "C"))  # 3 mm from the pins, courtyard to centre
    assert _rule(board(_with_holes("J1", 25, 20), near), "hole-keepout") == []


def test_the_lint_keeps_a_connector_clear_of_a_real_hole() -> None:
    hole = part("H1", 25, 24, _SCREW)
    assert _rule(board(_with_holes("J1", 25, 20), hole), "hole-keepout") == [("J1", "H1")]


def test_the_lint_judges_the_edge_distance_of_a_module_with_holes() -> None:
    module = _with_holes("U1", 25, 1.5, _MODULE)  # pads reach to 1.0 mm from the edge
    assert _rule(board(module), "pad-edge-distance") == [("U1", "U1.1")]


def test_the_block_plan_places_a_connector_with_holes() -> None:
    geo = read_board(board(_with_holes("J1", 25, 20), part("R1", 10, 10, pad("1", -1, 0, "A"), pad("2", 1, 0, "C"))))
    assert plan_blocks(geo, derive_roles(geo)).fixed == frozenset()


def test_untangling_may_turn_a_module_with_holes() -> None:
    other = part("R2", 20, 14, pad("1", -1, 0, "B"), pad("2", 1, 0, "A")).replace(
        '(layer "F.Cu") (at', '(layer "F.Cu") (locked yes) (at'
    )
    assert Placer(board(_with_holes("A1", 10, 10, _MODULE), other)).untangle().turned == ("A1",)


def test_the_placer_packs_a_part_beside_a_connector_with_holes() -> None:
    text = board(_with_holes("J1", 10, 10), part("R1", 40, 30, pad("1", -1, 0, "A"), pad("2", 1, 0, "C")))
    placer = Placer(text)
    placer.pack(Box(7, 11, 13, 15), ["R1"])  # within 4.5 mm of every pin
    assert read_board(placer.text()).footprint("R1").position.y < 15


def test_place_auto_asks_for_no_keep_out_at_the_pins_of_a_connector() -> None:
    geo = read_board(board(_with_holes("J1", 25, 20), part("H1", 5, 5, _SCREW)))
    options = placer_options(PlaceRequest(order=OrderRequest()), (), board=geo, roles=derive_roles(geo))
    assert [hole.reference for hole in options.holes] == ["H1"]
