"""KICAD_SKILL_JOURNAL: every CLI command appends the envelope it answers with, so a caller that cannot read the
command's own output (place-auto's LLM step, whose agent may pipe or cut it) still learns each verdict."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from click.testing import CliRunner
from role_fixtures import board, part

from kicad_skill.adapters.cli.output import JOURNAL_VARIABLE
from kicad_skill.adapters.cli.root import cli
from kicad_skill.composition import build_testing

if TYPE_CHECKING:
    from pathlib import Path


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_a_command_appends_its_envelope_in_any_output_mode_and_an_error_appends_its_own(tmp_path: Path) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(board(part("R1", 10, 10)), encoding="utf-8")
    journal = tmp_path / "journal.jsonl"
    env = {JOURNAL_VARIABLE: str(journal)}
    fit = ["board", "nearest-fit", str(pcb), "R1", "--x", "30", "--y", "20"]
    CliRunner().invoke(cli, fit, obj=build_testing, env=env)
    CliRunner().invoke(cli, [*fit, "--json"], obj=build_testing, env=env)
    moves = ["board", "apply-moves", "missing.kicad_pcb", "--moves", "m.json"]
    CliRunner().invoke(cli, moves, obj=build_testing, env=env)
    first, second, error = _lines(journal)
    assert (first["command"], first["answer"]) == ("board nearest-fit", "yes")
    assert first == second, "the journal holds the envelope whatever the command printed"
    detail = error["error"]
    assert isinstance(detail, dict)
    assert (error["command"], error["ok"], detail["type"]) == ("board apply-moves", False, "InputError")


def test_without_the_variable_nothing_is_written(tmp_path: Path) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(board(part("R1", 10, 10)), encoding="utf-8")
    fit = ["board", "nearest-fit", str(pcb), "R1", "--x", "30", "--y", "20"]
    result = CliRunner().invoke(cli, fit, obj=build_testing)
    assert result.exit_code == 0
    assert list(tmp_path.iterdir()) == [pcb]
