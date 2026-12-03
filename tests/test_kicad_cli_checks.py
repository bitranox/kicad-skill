"""kicad-cli runs the checks on real files and the results arrive typed.

The small board is built from stock footprints; the pwm board is a copy of a real two-layer board
in tmp_path. Counts on the pwm board change with that project, so only shapes are asserted there.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from board_fixtures import (
    HAVE_PWM,
    HAVE_STOCK_AXIAL,
    PWM_STEM,
    PWM_THT,
    Placed,
    copy_pwm_board,
    footprint_uuid,
    move_pin,
    write_board,
)
from kicad_fixtures import HAVE_KICAD_CLI

from kicad_skill.check import (
    KicadCliError,
    ParityStatus,
    RefPair,
    courtyard_overlaps,
    drc,
    erc,
    netlist_equivalence,
    run_kicad_cli,
)
from kicad_skill.schematic import parse_netlist

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.kicad, pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")]
small_board = pytest.mark.skipif(not HAVE_STOCK_AXIAL, reason="the stock footprint libraries are missing")
pwm_board = pytest.mark.skipif(
    not HAVE_PWM, reason=f"the board-project THT board is missing (looked in {PWM_THT}; set KICAD_SKILL_REAL_THT_BOARD)"
)


@small_board
def test_kicad_finds_the_overlapping_courtyards_and_not_the_clear_one(tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10), Placed("R2", 10, 11), Placed("R3", 10, 30)])
    report = courtyard_overlaps(board)
    assert report.pairs == (RefPair("R1", "R2"),)
    assert report.unresolved == ()
    assert footprint_uuid("R1") in board.read_text(encoding="utf-8")


@small_board
def test_parts_far_apart_have_clear_courtyards(tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10), Placed("R2", 10, 30)])
    assert courtyard_overlaps(board).clear


@small_board
def test_a_drc_without_a_schematic_says_so_instead_of_reporting_parity_clean(tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10)])
    report = drc(board)
    assert report.parity is ParityStatus.NO_SCHEMATIC
    assert report.schematic_parity == ()
    assert drc(board, schematic_parity=False).parity is ParityStatus.NOT_REQUESTED
    assert report.kicad_version.startswith("10.")


def test_a_missing_file_is_a_kicad_cli_error(tmp_path: Path) -> None:
    with pytest.raises(KicadCliError, match="exited"):
        erc(tmp_path / "nope.kicad_sch")
    with pytest.raises(KicadCliError, match="exited"):
        drc(tmp_path / "nope.kicad_pcb", schematic_parity=False)


@pwm_board
def test_erc_on_a_real_hierarchy_reports_every_sheet_with_typed_violations(tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path)
    report = erc(board.with_suffix(".kicad_sch"))
    assert report.source == f"{PWM_STEM}.kicad_sch"
    assert report.sheets[0].path == "/"
    assert len(report.sheets) == len(list(tmp_path.glob("*.kicad_sch")))
    assert sum(report.counts().values()) == len(report.all_violations())
    assert all(re.fullmatch(r"[a-z_0-9]+", v.type) for v in report.all_violations())


@pwm_board
def test_drc_on_a_real_board_compares_it_with_the_schematic_beside_it(tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path)
    report = drc(board)
    assert report.parity is ParityStatus.CHECKED
    assert report.source == f"{PWM_STEM}.kicad_pcb"
    assert all(item.uuid for v in report.all_violations() for item in v.items)


def _export_netlist(schematic: Path, out: Path) -> str:
    run_kicad_cli(["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(schematic)]).checked()
    return out.read_text(encoding="utf-8")


@pwm_board
def test_netlist_equivalence_ignores_net_names_and_catches_a_moved_pin(tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path / "board")
    schematic = board.with_suffix(".kicad_sch")
    text = _export_netlist(schematic, tmp_path / "own.net")
    assert netlist_equivalence(schematic, tmp_path / "own.net").matches

    renamed = tmp_path / "renamed.net"
    renamed.write_text(re.sub(r'\(name "([^"]*)"\)', r'(name "X_\1")', text), encoding="utf-8")
    assert netlist_equivalence(schematic, renamed).matches

    joined = next(members for members in parse_netlist(text).nets.values() if len(members) > 1)
    ref, pin = sorted(joined)[0]
    moved = tmp_path / "moved.net"
    moved.write_text(move_pin(text, ref, pin), encoding="utf-8")
    diff = netlist_equivalence(schematic, moved)
    assert not diff.matches
    assert any((ref, pin) in group for group in diff.only_in_b)
