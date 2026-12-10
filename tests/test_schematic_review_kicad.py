"""``schematic review`` end to end with KiCad: the stand-in agent runs the real judge, the review kicad-cli's checks.

The design is test_schematic_review's (the stand-in generator's chain, the approved list moving R2 twelve grid steps
right), with the board's netlist kicad-cli exports from the generator's own drawing, so the drawing as approved and
every list judged join the board's pins. The agent is test_schematic_review's stand-in script: here it runs the real
``kicad-skill schematic judge-changes`` in its folder, which journals each call where the review reads it, and the
real ``kicad-skill schematic check`` on the staged drawing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from kicad_fixtures import kicad_cli, needs_kicad_cli
from test_placement_review_kicad import claude_on_path
from test_schematic_judge import CLEAN, CROWDED, STAND_IN, TOP, move
from test_schematic_review import FOLDER, NOW, Design, design, review_data, stand_in

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.operations.llm_runner import AgentSettings
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.schematic_proposal import (
    PDF_AFTER,
    PDF_BEFORE,
    changed_schematic_inputs,
    read_schematic_proposal,
)
from kicad_skill.adapters.operations.schematic_review import SchematicReviewRequest, review_schematic
from kicad_skill.composition import build_testing

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.schematic_judge import SchematicKey

pytestmark = needs_kicad_cli


def reviewed_design(tmp_path: Path) -> Design:
    """test_schematic_review's design with the generator's own drawing as its root and kicad-cli's netlist of it."""
    found = design(tmp_path)
    out = tmp_path / "honest"
    out.mkdir()
    env = {**os.environ, "KICAD_SKILL_DESIGN_OUT": str(out)}
    honest = (sys.executable, str(STAND_IN), str(found.root))
    subprocess.run(honest, env=env, check=True, capture_output=True)  # noqa: S603 - this Python and the stand-in
    shutil.copyfile(out / TOP, found.root)
    kicad_cli("sch", "export", "netlist", "-o", str(found.netlist), str(out / TOP))
    return found


def _with_erc(key: SchematicKey, erc_errors: int) -> SchematicKey:
    """``key`` with KiCad's ERC error count, which the stand-in's sheets may raise."""
    return key.model_copy(update={"erc_errors": erc_errors})


def test_the_real_judge_s_kept_list_is_judged_again_and_proposed_with_kicad_s_pdfs(tmp_path: Path) -> None:
    found = reviewed_design(tmp_path)
    check = tmp_path / "check.json"
    lines = [
        f"judge([{move(20)!r}], 'refused.json')",
        f"judge([{move(2)!r}], 'clean.json')",
        "done = subprocess.run(['kicad-skill', 'schematic', 'check', 'drawing/top.kicad_sch', '--json'], "
        "capture_output=True, text=True)",
        f"pathlib.Path({str(check)!r}).write_text(json.dumps([done.returncode, done.stdout]))",
    ]
    settings = AgentSettings(agent=stand_in(tmp_path, lines), timeout=600.0)
    request = SchematicReviewRequest(generator=(sys.executable, str(STAND_IN), str(found.root)), settings=settings)
    outcome = review_schematic(found.root, request, workdir=tmp_path, now=lambda: NOW)
    data = review_data(outcome)
    assert (outcome.answer, data.judged, data.kept, data.entries) == (Answer.YES, 2, 1, 1)
    assert data.before == _with_erc(CROWDED, data.before.erc_errors)
    assert data.after == _with_erc(CLEAN, data.before.erc_errors)
    folder = found.root.parent / FOLDER
    for pdf in (PDF_BEFORE, PDF_AFTER):
        assert (folder / pdf).read_bytes()[:5] == b"%PDF-"
    proposal = read_schematic_proposal(folder)
    assert (proposal.report.after, changed_schematic_inputs(proposal)) == (data.after, [])
    code, stdout = json.loads(check.read_text(encoding="utf-8"))
    assert code in (0, 1), stdout
    assert json.loads(stdout)["command"] == "schematic check", "the agent's check ran on the read-only drawing"


@pytest.mark.os_posix  # the stand-in claude on PATH is a script run by its shebang line
def test_the_cli_answers_no_with_the_drawing_s_key_when_the_agent_finds_nothing_better(tmp_path: Path) -> None:
    found = reviewed_design(tmp_path)
    env = {"PATH": claude_on_path(tmp_path / "bin")}
    args = ["schematic", "review", str(found.root), "--json", "--", sys.executable, str(STAND_IN), str(found.root)]
    result = CliRunner(env=env).invoke(cli, args, obj=build_testing)
    assert result.exit_code == 1, result.output
    envelope = json.loads(result.stdout)
    assert (envelope["command"], envelope["answer"], envelope["data"]["proposal"]) == ("schematic review", "no", None)
    assert (envelope["data"]["before"]["lint_errors"], envelope["data"]["judged"]) == (3, 0)
    assert not (found.root.parent / FOLDER).exists()
