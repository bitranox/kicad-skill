"""The window picture against KiCad: a board place lands on the pixel it should, read back from the PNG itself.

The ring board's R4 pad 1 is a round THT pad (1.6 mm, drill 0.8 mm) at (40, 40). A window of radius 5 is 800 px
wide, so 80 px per mm: a window centred 1 mm right of the pad shows its white drill hole 80 px left of the centre,
one centred 1 mm below it 80 px above. The pixels are read from the PNG itself (``png_pixels``), so the test reads
what a viewer would show, not the SVG that produced it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board
from png_pixels import PIXEL_BYTES, RGBA, pixel, png_rows

from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.operations.board_area import AreaData, report_board_area

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

HOLE: RGBA = (255, 255, 255, 255)
CROSS: RGBA = (255, 0, 255, 255)
BACKGROUND: RGBA = (16, 16, 16, 255)
BACK_COPPER: RGBA = (77, 127, 196, 255)


@pytest.mark.parametrize(
    ("centre", "hole"),
    [((41.0, 40.0), (320, 400)), ((40.0, 41.0), (400, 320)), ((39.0, 39.0), (480, 480))],
    ids=["pad-left", "pad-above", "pad-below-right"],
)
def test_the_window_shows_a_board_place_on_its_own_pixel(
    tmp_path: Path, centre: tuple[float, float], hole: tuple[int, int]
) -> None:
    board = ring_board(tmp_path / "p.kicad_pcb")
    outcome = report_board_area(board, centre, radius=5.0, render=tmp_path / "w.png")
    assert isinstance(outcome.data, AreaData)
    assert outcome.data.render == str(tmp_path / "w.png")
    rows = png_rows((tmp_path / "w.png").read_bytes())
    assert (len(rows), len(rows[0]) // PIXEL_BYTES) == (800, 800)
    assert pixel(rows, *hole) == HOLE
    assert pixel(rows, 400, 400) == CROSS
    assert pixel(rows, 0, 0) == BACKGROUND


def test_the_colours_are_kicads_own_whatever_theme_the_users_editor_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user theme with green copper, planted in a config folder kicad-cli reads, does not reach the picture."""
    version = run_kicad_cli(["version"]).checked().stdout.strip()
    config = tmp_path / "config" / ".".join(version.split(".")[:2])
    (config / "colors").mkdir(parents=True)
    editor = {"appearance": {"color_theme": "planted"}}
    green = {
        "meta": {"name": "planted", "version": 5},
        "board": {"copper": {"f": "rgb(0, 255, 0)", "b": "rgb(0, 200, 0)"}},
    }
    (config / "pcbnew.json").write_text(json.dumps(editor), encoding="utf-8")
    (config / "colors" / "planted.json").write_text(json.dumps(green), encoding="utf-8")
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "config"))
    board = ring_board(tmp_path / "p.kicad_pcb")
    report_board_area(board, (39.0, 39.0), radius=5.0, render=tmp_path / "w.png")
    rows = png_rows((tmp_path / "w.png").read_bytes())
    assert pixel(rows, 480 + 48, 480) == BACK_COPPER
