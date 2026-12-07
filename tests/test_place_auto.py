"""What board place-auto refuses before it builds or runs the placer."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from role_fixtures import pad, part

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.place_auto import place_board_auto, place_request
from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput, RepairSearch
from kicad_skill.composition import build_testing

if TYPE_CHECKING:
    from pathlib import Path

OUTLINE = '\t(gr_rect (start 0 0) (end 40 20) (layer "Edge.Cuts"))'


def _board(folder: Path) -> Path:
    items = (OUTLINE, part("R1", 10, 10, pad("1", -1, 0, "A"), pad("2", 1, 0, "B")), part("R2", 30, 10))
    board = folder / "b.kicad_pcb"
    board.write_text("(kicad_pcb (version 20260206)\n" + "\n".join(items) + "\n)\n", encoding="utf-8")
    return board


def _roles(folder: Path, blocks: str) -> str:
    path = folder / "roles.toml"
    path.write_text(f"[blocks]\n{blocks}\n", encoding="utf-8")
    return str(path)


def test_a_board_with_no_part_in_a_block_is_refused_before_the_placer_is_built(tmp_path: Path) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(InputError, match="--netlist"):
        place_board_auto(board, request=place_request(PlaceAutoInput()), settings=settings)
    assert board.read_bytes() == before
    assert not (tmp_path / "cache").exists()


def test_a_board_whose_block_parts_are_all_fixed_is_refused(tmp_path: Path) -> None:
    board = _board(tmp_path)
    args = PlaceAutoInput(roles=_roles(tmp_path, 'R1 = "left"\nR2 = "left"'), fixed=("R1", "R2"))
    with pytest.raises(InputError, match="nothing to place"):
        place_board_auto(board, request=place_request(args), settings=KrtSettings(cache_dir=str(tmp_path / "c")))


def test_the_repair_search_reaches_the_request_and_defaults_to_the_first_clean_repair() -> None:
    assert place_request(PlaceAutoInput()).repair_search is RepairSearch.FIRST_CLEAN
    assert place_request(PlaceAutoInput(repair_search=RepairSearch.ALL)).repair_search is RepairSearch.ALL


def test_the_cli_offers_every_repair_search_and_refuses_another() -> None:
    shown = CliRunner().invoke(cli, ["board", "place-auto", "--help"], obj=build_testing)
    assert "first-clean" in shown.output and "all" in shown.output and "none" in shown.output
    refused = CliRunner().invoke(
        cli, ["board", "place-auto", "b.kicad_pcb", "--repair-search", "best"], obj=build_testing
    )
    assert refused.exit_code == 2
