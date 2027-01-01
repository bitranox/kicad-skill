"""KiCad loads the board after its labels were placed, whatever references its parts have."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import FROZEN_BOARD_DIR
from kicad_fixtures import kicad_cli, needs_kicad_cli

from kicad_skill.adapters.operations.board_labels import LabelsData, place_board_labels
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli

RENAMED = {
    "two of one reference": {"C9": "C10"},
    "three of one reference": {"C9": "C10", "C3": "C10"},
    "two without a reference": {"R1": "", "R2": ""},
    "five REF**": dict.fromkeys(("H1", "H2", "H3", "H4", "R4"), "REF**"),
}


@pytest.mark.parametrize("names", RENAMED.values(), ids=RENAMED.keys())
def test_kicad_loads_a_board_of_twins_whose_labels_were_placed(names: dict[str, str], tmp_path: Path) -> None:
    source = FROZEN_BOARD_DIR / "pwm_attiny_tht.kicad_pcb"
    text = source.read_text(encoding="utf-8")
    for name, shared in names.items():
        assert text.count(f'"Reference" "{name}"') == 1
        text = text.replace(f'"Reference" "{name}"', f'"Reference" "{shared}"')
    board = tmp_path / source.name
    board.write_text(text, encoding="utf-8")
    board.with_suffix(".kicad_pro").write_bytes(source.with_suffix(".kicad_pro").read_bytes())
    data = place_board_labels(board).data
    assert isinstance(data, LabelsData)
    assert data.write is not None
    assert data.total == data.placed + len(data.unchanged) == 46
    kicad_cli("pcb", "export", "pos", "-o", str(tmp_path / "parts.pos"), str(board))
    parts = read_board(board.read_text(encoding="utf-8")).footprints
    listed = (tmp_path / "parts.pos").read_text(encoding="utf-8")
    assert len(parts) == len(read_board(text).footprints)
    assert "## End" in listed
