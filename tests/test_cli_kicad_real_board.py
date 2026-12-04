"""The schematic, BOM, fab, JLC and jobset commands on a copy of a real two-layer THT board."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from board_fixtures import REAL_BOARD_STEM, copy_real_board, needs_real_board
from cli_helpers import cli_json, kicad_report, violation_keys

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

pytestmark = needs_real_board


def test_erc_data_equals_a_direct_kicad_cli_run(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    schematic = copy_real_board(tmp_path / "real").with_suffix(".kicad_sch")
    direct = kicad_report(tmp_path, "sch", "erc", str(schematic))
    code, envelope = cli_json(capsys, "erc", str(schematic))
    ours = [v for sheet in envelope["data"]["report"]["sheets"] for v in sheet["violations"]]
    theirs = [v for sheet in direct["sheets"] for v in sheet["violations"]]
    assert violation_keys(ours) == violation_keys(theirs)
    assert code == (1 if envelope["data"]["failing"] else 0)


def test_schematic_check_compares_with_the_netlist_and_the_board(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    schematic = copy_real_board(tmp_path / "real").with_suffix(".kicad_sch")
    _, envelope = cli_json(capsys, "schematic", "check", str(schematic))
    data = envelope["data"]
    assert data["netlist"]["same"] is True
    assert data["board"]["same"] is True
    assert envelope["skipped"] == []


def test_netlist_export_writes_the_schematics_netlist(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    schematic = copy_real_board(tmp_path / "real").with_suffix(".kicad_sch")
    out = tmp_path / "exported.net"
    code, envelope = cli_json(capsys, "netlist", "export", str(schematic), "-o", str(out))
    assert code == 0
    assert envelope["data"]["write"]["created"] is True
    code, envelope = cli_json(capsys, "netlist", "same", str(out), str(schematic.with_suffix(".net")))
    assert code == 0


def test_fab_export_writes_the_gerber_zip(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    board = copy_real_board(tmp_path / "real")
    code, envelope = cli_json(capsys, "fab", "export", str(board), "--no-renders")
    assert code == 0
    assert (board.parent / "fab" / f"{REAL_BOARD_STEM}_gerbers.zip").is_file()
    assert envelope["data"]["renders"] == []
    assert envelope["data"]["bom_rows"] > 0


def test_jlc_names_the_parts_without_an_lcsc_number(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    board = copy_real_board(tmp_path / "real")
    code, envelope = cli_json(capsys, "jlc", str(board))
    data = envelope["data"]
    assert code == (1 if data["no_lcsc"] or data["missing_position"] else 0)
    assert (board.parent / "fab" / f"{REAL_BOARD_STEM}_CPL_JLC.csv").is_file()


def test_a_jobset_runs_its_jobs_into_its_outputs(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    board = copy_real_board(tmp_path / "real")
    jobset = board.parent / "pos.kicad_jobset"
    job = {"id": "11111111-1111-1111-1111-111111111111", "type": "pcb_export_pos", "settings": {"format": "csv"}}
    output = {"id": "22222222-2222-2222-2222-222222222222", "type": "folder", "settings": {"output_path": "out"}}
    jobset.write_text(json.dumps({"jobs": [job], "outputs": [output], "meta": {"version": 1}}), encoding="utf-8")
    code, envelope = cli_json(capsys, "jobset", "run", str(board.with_suffix(".kicad_pro")), "-f", str(jobset))
    assert code == 0
    assert envelope["data"]["job_types"] == ["pcb_export_pos"]
    assert envelope["data"]["board_write"] is None
    assert any((board.parent / "out").glob("*pos*.csv"))
