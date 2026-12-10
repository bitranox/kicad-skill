"""What a block entry takes along: its members' names, their joint box and centre, own frames and own wires.

Hand-written wires, boxes and netlists only; no KiCad library is needed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from kicad_skill.domain.schematic.blocks import block_centre, block_names, grouping, joint_box, own_frames
from kicad_skill.domain.schematic.changes import BlockChange
from kicad_skill.domain.schematic.geometry import GRID, Point
from kicad_skill.domain.schematic.netlist import Netlist, Part

if TYPE_CHECKING:
    from kicad_skill.domain.schematic.changes import BlockAngle

TOP = "top.kicad_sch"


def at(x: int, y: int) -> Point:
    """The grid point ``x`` steps right and ``y`` steps down."""
    return round(x * GRID, 3) + 0.0, round(y * GRID, 3) + 0.0


def _netlist(paths: dict[str, str], tool: str = "SKiDL (3.0.0)") -> Netlist:
    return Netlist({ref: Part(ref, "1k", "", "Device:R", {}, {}, path) for ref, path in paths.items()}, {}, tool)


def test_block_names_drop_skidl_s_counter_unless_a_second_instance_needs_it() -> None:
    names = block_names(_netlist({"R1": "/mcu1/", "R2": "/ch1/", "R3": "/ch2/", "R4": "/power_input1/sense1/"}))
    assert names == {"R1": "mcu", "R2": "ch1", "R3": "ch2", "R4": "power_input/sense"}


def test_block_names_keep_a_kicad_sheet_path_as_written_and_root_parts_have_none() -> None:
    names = block_names(_netlist({"R1": "/Power/", "R2": "/", "R3": ""}, tool="Eeschema 10.0.8"))
    assert names == {"R1": "Power", "R2": "", "R3": ""}


def test_a_joint_box_holds_every_box_and_needs_one() -> None:
    assert joint_box([(1.0, 5.0, 2.0, 6.0), (0.0, 7.0, 3.0, 8.0)]) == (0.0, 5.0, 3.0, 8.0)
    with pytest.raises(ValueError, match="at least one box"):
        joint_box([])


@pytest.mark.parametrize(
    ("box", "centre"),
    [
        ((0.0, 0.0, 10.16, 5.08), (5.08, 2.54)),
        ((0.0, 0.0, 1.0, 1.0), (0.0, 0.0)),  # 0.5 mm from the grid point at 0, 0.77 from the one at 1.27
        ((0.0, 0.0, 2.0, 2.0), (1.27, 1.27)),
        ((-10.0, -4.0, -2.0, 0.0), (-6.35, -2.54)),
    ],
)
def test_a_block_s_centre_is_its_box_s_centre_on_the_nearest_grid_point(box: tuple[float, ...], centre: Point) -> None:
    assert block_centre((box[0], box[1], box[2], box[3])) == centre


def test_an_own_frame_holds_every_member_and_no_other_unit() -> None:
    members = [(10.0, 10.0, 12.0, 14.0), (20.0, 10.0, 22.0, 14.0)]
    other = [(40.0, 10.0, 42.0, 14.0)]
    frames = [(5.0, 5.0, 30.0, 20.0), (5.0, 5.0, 15.0, 20.0), (0.0, 0.0, 50.0, 50.0), (6.0, 6.0, 29.0, 19.0)]
    assert own_frames(frames, members, other) == [0, 3]
    assert own_frames(frames, [], other) == []


def test_an_own_frame_flush_with_a_member_holds_it_through_float_noise() -> None:
    member = (0.0, 0.0, 0.1 + 0.2, 10.0)  # 0.30000000000000004: a sum of grid steps rarely lands exactly
    assert own_frames([(0.0, 0.0, 0.3, 10.0)], [member], []) == [0]


def test_a_piece_joining_only_member_pins_is_the_block_s_and_a_piece_reaching_another_pin_is_its_boundary() -> None:
    inner = [(at(0, 0), at(0, 4)), (at(0, 4), at(4, 4))]  # member pin at (0, 0) to member pin at (4, 4)
    crossing = [(at(4, 0), at(10, 0))]  # member pin at (4, 0) to another part's pin at (10, 0)
    stub = [(at(0, 8), at(3, 8))]  # between two labels: no pin at all
    found = grouping(
        [*inner, *crossing, *stub], member_pins=[at(0, 0), at(4, 4), at(4, 0), at(6, 6)], other_pins=[at(10, 0)]
    )
    assert found.wires == frozenset(inner)
    assert found.points == frozenset({at(0, 0), at(0, 4), at(4, 4)})
    assert found.boundary_pins == (at(4, 0),)


def test_a_wire_ending_on_another_s_middle_joins_it_and_two_crossing_middles_do_not() -> None:
    bus = (at(0, 0), at(8, 0))  # member pin at (0, 0) to member pin at (8, 0)
    tee = (at(4, 0), at(4, 4))  # ends on the bus's middle; another part's pin at (4, 4)
    across = (at(2, -2), at(2, 2))  # crosses the bus; another part's pin at (2, 2)
    found = grouping([bus, tee, across], member_pins=[at(0, 0), at(8, 0)], other_pins=[at(4, 4), at(2, 2)])
    assert found.wires == frozenset()  # the tee makes the bus a boundary piece
    assert found.boundary_pins == (at(0, 0), at(8, 0))
    alone = grouping([bus, across], member_pins=[at(0, 0), at(8, 0)], other_pins=[at(2, 2)])
    assert alone.wires == frozenset({bus})  # the crossing wire is a piece of its own
    assert at(2, 0) not in alone.points


@pytest.mark.parametrize("order", [(0, 1, 2), (0, 2, 1), (1, 0, 2), (2, 1, 0)])
def test_wires_joined_at_both_ends_of_one_are_one_piece_whatever_their_order(order: tuple[int, int, int]) -> None:
    """A middle wire with a wire at each end: a member pin on one, another part's pin on the other."""
    middle, left, right = (at(0, 0), at(4, 0)), (at(0, 0), at(0, 4)), (at(4, 0), at(4, 4))
    wires = [(middle, left, right)[i] for i in order]
    found = grouping(wires, member_pins=[at(0, 4)], other_pins=[at(4, 4)])
    assert (found.wires, found.boundary_pins) == (frozenset(), (at(0, 4),))


def test_a_pin_on_a_wire_s_middle_belongs_to_that_wire_s_piece() -> None:
    wire = (at(0, 0), at(8, 0))
    found = grouping([wire], member_pins=[at(0, 0)], other_pins=[at(4, 0)])
    assert (found.wires, found.boundary_pins) == (frozenset(), (at(0, 0),))


def test_a_label_on_the_middle_of_a_block_s_wire_is_one_of_its_points_and_one_elsewhere_is_not() -> None:
    wire = (at(0, 0), at(8, 0))
    found = grouping([wire], member_pins=[at(0, 0), at(8, 0)], other_pins=[], items=[at(4, 0), at(4, 4)])
    assert found.points == frozenset({at(0, 0), at(4, 0), at(8, 0)})


def test_boundary_pins_keep_the_members_order_and_appear_once() -> None:
    wires = [(at(0, 0), at(0, 4)), (at(2, 0), at(2, 4))]
    found = grouping(wires, member_pins=[at(2, 0), at(0, 0), at(2, 0)], other_pins=[at(0, 4), at(2, 4)])
    assert found.boundary_pins == (at(2, 0), at(0, 0))


def test_a_block_entry_names_a_block_or_lists_parts_never_both_and_never_neither() -> None:
    assert BlockChange(TOP, "mcu", (), (0.0, 0.0), 0.0, 0.0).name == "mcu"
    assert BlockChange(TOP, None, ("R7", "D7"), (0.0, 0.0), GRID, 0.0, 180).name == "R7+D7"
    with pytest.raises(ValueError, match="exactly one of the two"):
        BlockChange(TOP, "mcu", ("R7",), (0.0, 0.0), 0.0, 0.0)
    with pytest.raises(ValueError, match="exactly one of the two"):
        BlockChange(TOP, None, (), (0.0, 0.0), 0.0, 0.0)
    with pytest.raises(ValueError, match="block name is empty"):
        BlockChange(TOP, "", (), (0.0, 0.0), 0.0, 0.0)
    with pytest.raises(ValueError, match="lists a part twice: R7, R7"):
        BlockChange(TOP, None, ("R7", "R7"), (0.0, 0.0), 0.0, 0.0)


@pytest.mark.parametrize(
    ("at_", "dx", "angle", "message"),
    [
        ((0.0, 0.0), 0.0, 45, "angle 45 is not 0, 90, 180 or 270"),
        ((0.5, 0.0), 0.0, 0, "must lie on the 1.27 mm grid"),
        ((0.0, 0.0), 1.0, 90, "must lie on the 1.27 mm grid"),
    ],
)
def test_a_block_entry_off_the_grid_or_turned_by_other_than_a_quarter_is_refused(
    at_: Point, dx: float, angle: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        BlockChange(TOP, "mcu", (), at_, dx, 0.0, cast("BlockAngle", angle))  # an angle the type rules out, on purpose
