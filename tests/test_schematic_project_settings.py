"""The label offset KiCad draws a design with: written into the design's ``.kicad_pro`` beside its sheets.

KiCad keeps a hierarchical label's text 0.15 of the text size clear of its flag by default, so
``AIN_SEL`` behind its flag reads as ``DAIN_SEL``. That gap is the project's label offset ratio,
which also lifts a local label's text off its wire; the builder writes 0.5 for every design.
"""

from __future__ import annotations

import json

import pytest

from kicad_skill.domain.schematic.project_settings import project_text
from kicad_skill.schematic import LABEL_OFFSET_RATIO

# --- the project text -----------------------------------------------------------------------------


def test_the_ratio_is_half_the_text_size() -> None:
    assert LABEL_OFFSET_RATIO == 0.5


def test_a_missing_project_becomes_a_minimal_one_kicad_reads() -> None:
    data = json.loads(project_text(None, name="board.kicad_pro"))
    assert data == {
        "meta": {"filename": "board.kicad_pro", "version": 3},
        "schematic": {"drawing": {"text_offset_ratio": 0.5}},
    }


def test_an_existing_project_keeps_every_other_setting_and_its_layout() -> None:
    kicad_written = json.dumps({"board": {"design_settings": {"min_clearance": 0.2}}, "schematic": {}}, indent=2)
    data = json.loads(project_text(kicad_written + "\n", name="board.kicad_pro"))
    assert data["board"] == {"design_settings": {"min_clearance": 0.2}}
    assert data["schematic"]["drawing"] == {"text_offset_ratio": 0.5}


def test_a_project_kicad_wrote_round_trips_byte_for_byte_apart_from_the_ratio() -> None:
    # KiCad writes two-space JSON with a final newline and raw UTF-8: the round trip adds no noise
    before = {
        "meta": {"filename": "b.kicad_pro", "version": 3},
        "text": chr(0x03A9) + chr(0x00B5),
        "schematic": {"drawing": {"x": 1.0}},
    }
    text = json.dumps(before, indent=2, ensure_ascii=False) + "\n"
    after = project_text(text, name="b.kicad_pro")
    expected = dict(before, schematic={"drawing": {"x": 1.0, "text_offset_ratio": 0.5}})
    assert after == json.dumps(expected, indent=2, ensure_ascii=False) + "\n"


def test_a_project_already_at_the_ratio_is_returned_unchanged_whatever_its_layout() -> None:
    hand_formatted = '{"schematic": {"drawing": {"text_offset_ratio": 0.5}}}'
    assert project_text(hand_formatted, name="b.kicad_pro") == hand_formatted


@pytest.mark.parametrize("text", ["not json", "[1, 2]", '{"schematic": [1]}', '{"schematic": {"drawing": 3}}'])
def test_a_project_that_is_not_kicad_s_shape_is_refused_not_overwritten(text: str) -> None:
    with pytest.raises(ValueError, match=r"b\.kicad_pro"):
        project_text(text, name="b.kicad_pro")
