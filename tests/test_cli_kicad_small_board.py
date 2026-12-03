"""The DRC commands on a small board built from stock footprints, against a direct kicad-cli run."""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import Placed, needs_cli_and_footprints, write_board
from cli_helpers import cli_json, kicad_report, violation_kinds
from kicad_fixtures import kicad_cli

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

pytestmark = needs_cli_and_footprints


def test_version_reports_kicad_clis_own_version(capsys: pytest.CaptureFixture[str]) -> None:
    code, envelope = cli_json(capsys, "version")
    assert code == 0
    assert envelope["data"]["version"] == kicad_cli("version").stdout.strip()


def test_drc_data_equals_a_direct_kicad_cli_run(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10), Placed("R2", 10, 11)])
    direct = kicad_report(tmp_path, "pcb", "drc", str(board))
    code, envelope = cli_json(capsys, "drc", str(board), "--no-parity")
    report = envelope["data"]["report"]
    # The stock pads carry no UUIDs, so KiCad draws fresh ones on every load: compare kinds, not items.
    assert violation_kinds(report["violations"]) == violation_kinds(direct["violations"])
    assert violation_kinds(report["unconnected_items"]) == violation_kinds(direct["unconnected_items"])
    assert ("courtyards_overlap", "error") in {(v["type"], v["severity"]) for v in report["violations"]}
    assert code == 1
    assert envelope["data"]["failing"] == envelope["data"]["counts"]["error"] > 0


def test_a_clean_board_is_exit_0_and_says_parity_was_skipped(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10)])
    code, envelope = cli_json(capsys, "drc", str(board))
    assert envelope["data"]["failing"] == 0
    assert code == 0
    assert envelope["data"]["parity"] == "no_schematic"
    assert [item["what"] for item in envelope["skipped"]] == ["schematic parity"]


def test_drc_refill_outside_git_saves_the_board_with_a_backup(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10)])
    before = board.read_bytes()
    code, envelope = cli_json(capsys, "drc", str(board), "--refill-zones", "--save-board")
    refill = envelope["data"]["refill"]
    assert code == 0
    assert envelope["command"] == "drc refill"
    assert refill["verdict"] == "allow_with_backup"
    assert (tmp_path / "p.kicad_pcb.bak").read_bytes() == before
    assert refill["bytes_after"] == len(board.read_bytes())
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".p.kicad_pcb")) == []
