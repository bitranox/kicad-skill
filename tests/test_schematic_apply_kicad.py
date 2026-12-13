"""``schematic apply-review`` judging a trimmed list with kicad-cli's netlist and ERC, through the command line.

The design is test_schematic_apply's; the board's netlist is the one kicad-cli exports from the stand-in's own
drawing, so every list that moves parts without changing a connection joins its pins.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from kicad_fixtures import kicad_cli, needs_kicad_cli
from test_schematic_apply import IN_LEFT, PROJECT, Runs, judge_runs, proposal, real_design, trim
from test_schematic_judge import CLEAN, CROWDED, TOP, move

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.checks import erc
from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT
from kicad_skill.adapters.kicad_files.sheet_changes import SHEET_CHANGES
from kicad_skill.adapters.operations.checks import failing_count
from kicad_skill.adapters.operations.proposal_files import REJUDGED_FOLDER
from kicad_skill.composition import build_testing
from kicad_skill.domain.check.report import Severity

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.schematic_judge import GeneratorSetup

pytestmark = needs_kicad_cli


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Runs:
    """test_schematic_apply's drawings, once per module."""
    return judge_runs(tmp_path_factory.mktemp("runs"))


def _with_netlist(setup: GeneratorSetup, tmp_path: Path, *, other_part: bool = False) -> GeneratorSetup:
    """``setup``'s netlist replaced by the one kicad-cli exports from the stand-in's own drawing; with
    ``other_part``, R1 renamed R7 in it, so no drawing of the stand-in joins its pins."""
    out = tmp_path / "netlist-out"
    out.mkdir()
    env = {**os.environ, "KICAD_SKILL_DESIGN_OUT": str(out), "KICAD_SKILL_SHEET_CHANGES": str(tmp_path / "none.json")}
    (tmp_path / "none.json").write_text('{"changes": []}', encoding="utf-8")
    honest = (sys.executable, setup.argv[1], setup.root)
    subprocess.run(honest, env=env, check=True, capture_output=True)  # noqa: S603 - this Python and the stand-in
    netlist = tmp_path / "board.net"
    kicad_cli("sch", "export", "netlist", "-o", str(netlist), str(out / TOP))
    if other_part:
        text = netlist.read_text(encoding="utf-8")
        assert '(ref "R1")' in text
        netlist.write_text(text.replace('(ref "R1")', '(ref "R7")'), encoding="utf-8")
    return setup


def _cli(folder: Path, setup: GeneratorSetup, *options: str) -> tuple[int, dict[str, Any]]:
    """``schematic apply-review`` of ``folder``, the review's generator named again as its trailing words."""
    args = ["schematic", "apply-review", "--json-bare", *options, str(folder), "--", *setup.argv]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    reply: dict[str, Any] = json.loads(result.stdout)
    return result.exit_code, reply


@pytest.fixture
def in_review_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``tmp_path`` as the working folder: real_design's review ran there, so apply-review runs from there too."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_a_trimmed_list_is_judged_again_by_kicad_cli_then_accepted_and_written(
    in_review_folder: Path, runs: Runs
) -> None:
    tmp_path = in_review_folder
    setup = real_design(tmp_path, runs)
    read = proposal(_with_netlist(setup, tmp_path), runs)
    trim(read.folder, move(4), IN_LEFT)
    code, reply = _cli(read.folder, setup)
    assert (code, reply["step"], reply["netlist_same"]) == (1, "rejudged", True)
    assert (reply["before"], reply["after"]) == (CROWDED.model_dump(), CLEAN.model_dump())
    stored = read.folder / REJUDGED_FOLDER / TOP
    assert failing_count(erc(stored), Severity.ERROR) == reply["after"]["erc_errors"] == 0
    code, reply = _cli(read.folder, setup, "--accept")
    assert (code, reply["step"]) == (0, "written")
    real = tmp_path / "real"
    for name in (TOP, PROJECT, RECEIPT):
        assert (real / name).read_bytes() == (read.folder / REJUDGED_FOLDER / name).read_bytes(), name
    assert json.loads((real / SHEET_CHANGES).read_text(encoding="utf-8"))["changes"][0]["dx"] == 5.08


def test_a_re_judge_whose_sheets_join_other_pins_than_kicad_s_netlist_stores_nothing(
    in_review_folder: Path, runs: Runs
) -> None:
    tmp_path = in_review_folder
    setup = real_design(tmp_path, runs)
    read = proposal(_with_netlist(setup, tmp_path, other_part=True), runs)
    trim(read.folder, move(4), IN_LEFT)
    code, reply = _cli(read.folder, setup)
    after: dict[str, Any] = reply["after"] or {}
    assert (code, reply["step"], reply["netlist_same"], after.get("refused")) == (1, "refused", False, 1)
    assert not (read.folder / REJUDGED_FOLDER).exists()
