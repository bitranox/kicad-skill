"""The zone writer against KiCad: the pours and fences it writes load, fill and pass KiCad's DRC."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import Placed, board_text, needs_cli_and_footprints

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.domain.check.report import Severity
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import (
    COPPER_LAYERS,
    filled_areas,
    insert_items,
    keepout_item,
    pour_shapes,
    zone_item,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

GNDA = Box(35, 20, 60, 50)  # reaches past the 60 x 50 board's corner: the rest pour's hole is clipped


def _poured(tmp_path: Path) -> Path:
    text = board_text([Placed("R1", 10, 10), Placed("R2", 45, 35)])
    geo = read_board(text)
    assert geo.outline is not None
    shapes = pour_shapes({"GNDA": GNDA.polygon(), "GNDD": None}, geo.outline, split_gap=0.5)
    items = [
        zone_item(net, layer, shape, name=f"pour {net}") for net, shape in shapes.items() for layer in COPPER_LAYERS
    ]
    items.append(keepout_item(Box(2, 40, 8, 46).polygon(), COPPER_LAYERS, name="fence test"))
    board = tmp_path / "poured.kicad_pcb"
    board.write_text(insert_items(text, items), encoding="utf-8")
    return board


def test_written_pours_fill_on_both_layers_and_pass_kicads_drc(tmp_path: Path) -> None:
    board = _poured(tmp_path)
    report = refill_and_check(board)
    errors = [v.type for v in report.violations if v.severity is Severity.ERROR]
    assert errors == []
    text = board.read_text(encoding="utf-8")
    gnda, gndd = filled_areas(text, "pour GNDA"), filled_areas(text, "pour GNDD")
    assert set(gnda) == set(gndd) == set(COPPER_LAYERS)
    hole = (60 - 34.5) * (50 - 19.5)
    for layer in COPPER_LAYERS:
        assert 0 < gnda[layer] <= GNDA.width * 30 + 1e-6  # inside the board part of its outline
        assert 0 < gndd[layer] <= 60 * 50 - hole + 1e-6  # never into the hole


def test_the_fence_reads_back_as_a_keep_out_after_kicad_saved_the_board(tmp_path: Path) -> None:
    board = _poured(tmp_path)
    refill_and_check(board)
    fences = [z for z in read_board(board.read_text(encoding="utf-8")).zones if z.is_keepout]
    assert [f.keepout for f in fences] == [("tracks", "vias")]


@pytest.mark.parametrize("layer", COPPER_LAYERS)
def test_the_rest_pour_keeps_the_split_gap_from_the_given_outline(tmp_path: Path, layer: str) -> None:
    board = _poured(tmp_path)
    refill_and_check(board)
    text = board.read_text(encoding="utf-8")
    zone = next(z for z in read_board(text).zones if z.net == "GNDD" and z.layers == (layer,))
    assert [p.box for p in zone.polygons[1:]] == [Box(34.5, 19.5, 60, 50)]
