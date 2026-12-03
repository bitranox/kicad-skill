"""Copper layers and footprint references read from the board text, without KiCad."""

from __future__ import annotations

import pytest

from kicad_skill.check import BoardFileError, copper_layers, footprint_references
from kicad_skill.domain.board import fab_layers

FOUR_LAYERS = """(kicad_pcb (version 20260206)
	(layers
		(0 "F.Cu" signal)
		(2 "B.Cu" signal)
		(6 "In2.Cu" power "GND plane")
		(4 "In1.Cu" mixed)
		(5 "F.SilkS" user "F.Silkscreen")
		(25 "Edge.Cuts" user)
	)
)"""


def test_copper_layers_run_top_to_bottom_with_inner_layers_in_number_order() -> None:
    assert copper_layers(FOUR_LAYERS) == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def test_ten_inner_layers_sort_as_numbers() -> None:
    inner = "".join(f'({4 + 2 * i} "In{i + 1}.Cu" signal)' for i in range(10))
    layers = copper_layers(f'(kicad_pcb (layers (0 "F.Cu" signal) (2 "B.Cu" signal) {inner}))')
    assert layers[-3:] == ("In9.Cu", "In10.Cu", "B.Cu")


def test_fab_layers_add_mask_silk_paste_and_outline_after_the_copper() -> None:
    layers = fab_layers(copper_layers(FOUR_LAYERS))
    assert layers[:4] == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    assert set(layers[4:]) == {"F.Mask", "B.Mask", "F.SilkS", "B.SilkS", "F.Paste", "B.Paste", "Edge.Cuts"}


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (FOUR_LAYERS[:-10], "does not parse whole"),
        ('(kicad_sch (layers (0 "F.Cu" signal)))', "not a KiCad board"),
        ('(kicad_pcb (layers (25 "Edge.Cuts" user)))', "no copper layer"),
    ],
)
def test_a_cut_off_file_another_file_kind_or_a_board_without_copper_is_refused(text: str, reason: str) -> None:
    with pytest.raises(BoardFileError, match=reason):
        copper_layers(text)


def test_footprints_are_named_by_uuid_in_kicad_10_and_by_tstamp_in_old_boards() -> None:
    board = """(kicad_pcb
		(footprint "Device:R" (layer "F.Cu") (uuid "aaa") (property "Value" "10k") (property "Reference" "R1"))
		(footprint "Device:C" (layer "F.Cu") (tstamp "bbb") (fp_text reference "C1" (at 0 0)))
		(footprint "Device:X" (layer "F.Cu") (uuid "ccc"))
		(footprint "Device:Y" (layer "F.Cu") (property "Reference" "Y1"))
	)"""
    assert footprint_references(board) == {"aaa": "R1", "bbb": "C1", "ccc": ""}


def test_a_quoted_reference_keyword_elsewhere_is_not_a_reference() -> None:
    board = '(kicad_pcb (footprint "X" (uuid "u") (property "Description" "Reference") (property "Reference" "U7")))'
    assert footprint_references(board) == {"u": "U7"}
