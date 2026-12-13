"""The judge's KiCad stages: the netlist kicad-cli exports from the judged sheets, their ERC, and the command itself.

The generator is test_schematic_judge's stand-in; the board's netlist is the one kicad-cli exports from the
stand-in's own drawing, so the chain joins its pins and the chain with R3 drawn as well does not.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

from click.testing import CliRunner
from kicad_fixtures import kicad_cli, needs_kicad_cli
from test_schematic_judge import CLEAN, CROWDED, TOP, change_list, move, workspace

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.checks import erc
from kicad_skill.adapters.operations.checks import failing_count
from kicad_skill.adapters.operations.llm_runner import PROPOSALS, read_journal
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE
from kicad_skill.adapters.operations.schematic_judge import (
    BEST_CHANGES,
    COMMAND,
    KICAD_CHECKS,
    SchematicJudgeData,
    judge_calls,
    judge_sheet_changes,
)
from kicad_skill.composition import build_testing
from kicad_skill.domain.check.report import Severity

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from test_schematic_judge import Workspace

pytestmark = needs_kicad_cli


def _with_netlist(ws: Workspace, tmp_path: Path) -> Workspace:
    """``ws`` with the board netlist kicad-cli exports from the honest stand-in's drawing."""
    out = tmp_path / "netlist-out"
    out.mkdir()
    env = {**os.environ, "KICAD_SKILL_DESIGN_OUT": str(out)}
    honest = (sys.executable, ws.setup.argv[1], str(ws.root))
    subprocess.run(honest, env=env, check=True, capture_output=True)  # noqa: S603 - this Python and the stand-in
    kicad_cli("sch", "export", "netlist", "-o", ws.setup.netlist, str(out / TOP))
    return ws


def test_the_judged_sheets_join_the_board_netlist_and_their_erc_errors_are_kicad_s(tmp_path: Path) -> None:
    ws = _with_netlist(workspace(tmp_path), tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    judged = judge_sheet_changes(ws.setup, change_list(tmp_path / "list.json", move(12)), out=out)
    assert judged.netlist_same
    assert judged.erc_errors == failing_count(erc(out / TOP), Severity.ERROR)
    assert judged.key == CROWDED.model_copy(update={"erc_errors": judged.erc_errors})


def test_sheets_joining_other_pins_than_the_board_count_one_refusal(tmp_path: Path) -> None:
    ws = _with_netlist(workspace(tmp_path, "extra-part"), tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    judged = judge_sheet_changes(ws.setup, change_list(tmp_path / "list.json"), out=out, checks=KICAD_CHECKS)
    assert (judged.netlist_same, judged.key.refused) == (False, 1)


def test_the_command_judges_in_its_working_folder_and_journals_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _with_netlist(workspace(tmp_path, approved=(move(12),)), tmp_path)
    journal = tmp_path / "journal.jsonl"
    monkeypatch.chdir(ws.folder)
    change_list(ws.folder / "candidate.json", move(2))
    args = ["schematic", "judge-changes", "--changes", "candidate.json", "--json"]
    result = CliRunner().invoke(cli, args, obj=build_testing, env={JOURNAL_VARIABLE: str(journal)})
    assert result.exit_code == 0, result.output
    data = SchematicJudgeData.model_validate(json.loads(result.stdout)["data"])
    assert (data.before.lint_errors, data.after, data.kept) == (3, CLEAN, True)
    assert (ws.folder / PROPOSALS / BEST_CHANGES).is_file()
    calls = judge_calls(read_journal(journal, commands=(COMMAND,)), ws.folder.resolve())
    assert (calls.judged, [[e.model_dump(mode="json") for e in held.changes] for held in calls.kept]) == (
        1,
        [[move(2)]],
    )
