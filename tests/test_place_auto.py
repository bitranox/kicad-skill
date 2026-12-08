"""What board place-auto refuses before it builds or runs the placer."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from role_fixtures import pad, part

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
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
        place_board_auto(board, request=place_request(PlaceAutoInput(), llm=LlmSettings()), settings=settings)
    assert board.read_bytes() == before
    assert not (tmp_path / "cache").exists()


def test_a_board_whose_block_parts_are_all_fixed_is_refused(tmp_path: Path) -> None:
    board = _board(tmp_path)
    args = PlaceAutoInput(roles=_roles(tmp_path, 'R1 = "left"\nR2 = "left"'), fixed=("R1", "R2"))
    with pytest.raises(InputError, match="nothing to place"):
        place_board_auto(
            board, request=place_request(args, llm=LlmSettings()), settings=KrtSettings(cache_dir=str(tmp_path / "c"))
        )


def test_the_repair_search_reaches_the_request_and_defaults_to_the_first_clean_repair() -> None:
    assert place_request(PlaceAutoInput(), llm=LlmSettings()).repair_search is RepairSearch.FIRST_CLEAN
    assert (
        place_request(PlaceAutoInput(repair_search=RepairSearch.ALL), llm=LlmSettings()).repair_search
        is RepairSearch.ALL
    )


def test_the_cli_offers_every_repair_search_and_refuses_another() -> None:
    shown = CliRunner().invoke(cli, ["board", "place-auto", "--help"], obj=build_testing)
    assert "first-clean" in shown.output and "all" in shown.output and "none" in shown.output
    refused = CliRunner().invoke(
        cli, ["board", "place-auto", "b.kicad_pcb", "--repair-search", "best"], obj=build_testing
    )
    assert refused.exit_code == 2


def test_the_llm_repair_reaches_the_request_only_when_asked_with_its_model_cap_and_roles(tmp_path: Path) -> None:
    assert place_request(PlaceAutoInput(), llm=LlmSettings()).llm is None
    roles = _roles(tmp_path, 'R1 = "left"')
    args = PlaceAutoInput(roles=roles, repair_llm=True, llm_model="claude-opus-5-5[1m]", llm_max_usd=2.5)
    llm = place_request(args, llm=LlmSettings()).llm
    assert llm is not None
    settings = llm.settings
    assert (llm.roles_file, settings.model, settings.max_usd) == (roles, "claude-opus-5-5[1m]", 2.5)
    assert (settings.timeout, settings.agent) == (AGENT_TIMEOUT, None)


def test_a_model_name_the_agent_would_read_as_an_option_is_refused() -> None:
    refused = CliRunner().invoke(
        cli,
        ["board", "place-auto", "b.kicad_pcb", "--repair-llm", "--llm-model", "--bare", "--json-bare"],
        obj=build_testing,
    )
    assert refused.exit_code == 2
    assert "llm_model" in refused.stdout


def test_with_the_llm_repair_asked_and_no_claude_command_the_run_is_refused_before_anything_is_placed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _board(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    args = PlaceAutoInput(roles=_roles(tmp_path, 'R1 = "left"\nR2 = "right"'), repair_llm=True)
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(ToolMissingError, match="claude"):
        place_board_auto(board, request=place_request(args, llm=LlmSettings()), settings=settings)
    assert not (tmp_path / "cache").exists(), "the router was built before the refusal"


def test_without_a_cap_of_its_own_the_run_takes_the_configured_one_and_its_own_cap_wins() -> None:
    configured = LlmSettings(max_usd=3.0)
    asked = place_request(PlaceAutoInput(repair_llm=True), llm=configured).llm
    capped = place_request(PlaceAutoInput(repair_llm=True, llm_max_usd=1.5), llm=configured).llm
    assert asked is not None
    assert capped is not None
    assert (asked.settings.max_usd, capped.settings.max_usd) == (3.0, 1.5)


def test_the_cli_reads_the_cap_from_the_configuration_and_refuses_a_bad_one_before_placing(tmp_path: Path) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    args = ["--set", "llm.max_usd=0", "board", "place-auto", str(board), "--repair-llm", "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2
    assert "llm.max_usd" in result.stdout
    assert board.read_bytes() == before
