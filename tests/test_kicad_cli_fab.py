"""kicad-cli writes the board house's files; layers come from the board, stale files do not linger."""

from __future__ import annotations

import re
import zipfile
from typing import TYPE_CHECKING

import pytest
from board_fixtures import (
    HAVE_PWM,
    HAVE_STOCK_AXIAL,
    PWM_STEM,
    PWM_THT,
    Placed,
    copy_pwm_board,
    move_pin,
    write_board,
)
from kicad_fixtures import HAVE_KICAD_CLI

from kicad_skill.fab import (
    FabExportError,
    FabOptions,
    RenderQuality,
    bom_rows,
    export_fab,
    export_gerbers,
    export_jlc_assembly,
    export_positions,
)
from kicad_skill.schematic import read_netlist

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.kicad, pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")]
small_board = pytest.mark.skipif(not HAVE_STOCK_AXIAL, reason="the stock footprint libraries are missing")
pwm_board = pytest.mark.skipif(
    not HAVE_PWM, reason=f"the board-project THT board is missing (looked in {PWM_THT}; set KICAD_SKILL_REAL_THT_BOARD)"
)
FAST = FabOptions(positions=True, render_quality=RenderQuality.BASIC, render_size=(320, 240))
PNG = b"\x89PNG\r\n\x1a\n"


def _names(paths: tuple[Path, ...]) -> list[str]:
    return [p.name for p in paths]


@small_board
def test_a_four_layer_board_gets_a_gerber_for_each_inner_layer(tmp_path: Path) -> None:
    board = write_board(tmp_path / "four.kicad_pcb", [Placed("R1", 20, 20)], inner_layers=2)
    names = _names(export_gerbers(board, tmp_path / "gerbers"))
    copper = sorted(n for n in names if re.fullmatch(r"four-(F|B|In\d+)_Cu\.g\w+", n))
    assert copper == ["four-B_Cu.gbl", "four-F_Cu.gtl", "four-In1_Cu.g1", "four-In2_Cu.g2"]
    assert {"four-Edge_Cuts.gm1", "four-PTH.drl", "four-job.gbrjob"} <= set(names)


@small_board
def test_a_two_layer_board_gets_no_inner_layer(tmp_path: Path) -> None:
    board = write_board(tmp_path / "two.kicad_pcb", [Placed("R1", 20, 20)])
    names = _names(export_gerbers(board, tmp_path / "gerbers"))
    assert not [n for n in names if "In" in n]
    assert len([n for n in names if n.endswith(("gtl", "gbl"))]) == 2


@small_board
def test_files_a_previous_export_left_are_replaced_and_foreign_files_kept(tmp_path: Path) -> None:
    board = write_board(tmp_path / "two.kicad_pcb", [Placed("R1", 20, 20)])
    gerbers = tmp_path / "gerbers"
    gerbers.mkdir()
    (gerbers / "two-In1_Cu.g1").write_text("left over from four layers", encoding="utf-8")
    (gerbers / "README.txt").write_text("keep me", encoding="utf-8")
    (gerbers / "two-notes").mkdir()
    names = _names(export_gerbers(board, gerbers))
    assert "two-In1_Cu.g1" not in names
    assert not (gerbers / "two-In1_Cu.g1").exists()
    assert (gerbers / "README.txt").read_text(encoding="utf-8") == "keep me"
    assert (gerbers / "two-notes").is_dir()
    assert "README.txt" not in names
    assert "two-notes" not in names


@small_board
def test_a_board_without_schematic_or_netlist_gets_gerbers_and_no_bom(tmp_path: Path) -> None:
    board = write_board(tmp_path / "bare.kicad_pcb", [Placed("R1", 20, 20)])
    done = export_fab(board, options=FabOptions(renders=False))
    assert done.folder == tmp_path / "fab"
    assert (done.bom, done.schematic_pdf, done.positions, done.renders) == (None, None, None, ())
    with zipfile.ZipFile(done.gerber_zip) as archive:
        assert sorted(archive.namelist()) == _names(done.gerbers)


SMALL_NET = """(export (version "E")
  (components (comp (ref "R1") (value "10k") (footprint "Resistor_THT:R_Axial")))
  (nets (net (code "1") (name "A") (node (ref "R1") (pin "1")))))
"""


@small_board
def test_a_board_with_a_netlist_and_no_schematic_takes_its_bom_from_the_netlist(tmp_path: Path) -> None:
    board = write_board(tmp_path / "net.kicad_pcb", [Placed("R1", 20, 20)])
    (tmp_path / "net.net").write_text(SMALL_NET, encoding="utf-8")
    done = export_fab(board, netlist=tmp_path / "net.net", options=FabOptions(renders=False, positions=True))
    assert (done.bom_rows, done.schematic_pdf) == (1, None)
    assert done.positions is not None
    assert "R1" not in done.positions.read_text(encoding="utf-8")  # through-hole: not machine-placed


@small_board
def test_positions_can_include_through_hole_parts(tmp_path: Path) -> None:
    board = write_board(tmp_path / "tht.kicad_pcb", [Placed("R1", 20, 20)])
    out = export_positions(board, tmp_path / "pos.csv", include_through_hole=True)
    assert out.read_text(encoding="utf-8").splitlines()[1].startswith('"R1"')


@pwm_board
def test_a_real_board_gets_every_file_and_the_bom_from_its_netlist(tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path)
    netlist = tmp_path / f"{PWM_STEM}.net"
    done = export_fab(board, netlist=netlist, folder=tmp_path / "out", options=FAST)
    assert done.bom_rows == len(bom_rows(read_netlist(netlist).parts.values()))
    assert done.bom is not None
    assert done.bom.read_text(encoding="utf-8").startswith("Qty,References,Value,Footprint")
    assert done.schematic_pdf is not None
    assert done.schematic_pdf.read_bytes().startswith(b"%PDF")
    assert done.positions is not None
    assert done.positions.read_text(encoding="utf-8").startswith("Ref,Val,Package,PosX,PosY,Rot,Side")
    assert _names(done.renders) == ["render_top.png", "render_bottom.png", "render_iso.png"]
    assert all(p.read_bytes().startswith(PNG) for p in done.renders)
    with zipfile.ZipFile(done.gerber_zip) as archive:
        assert sorted(archive.namelist()) == _names(done.gerbers)


@pwm_board
def test_without_a_netlist_the_bom_comes_from_the_schematic(tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path)
    done = export_fab(board, options=FabOptions(renders=False))
    assert done.bom_rows == len(bom_rows(read_netlist(tmp_path / f"{PWM_STEM}.net").parts.values()))


@pwm_board
def test_a_netlist_the_schematic_does_not_match_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path)
    netlist = tmp_path / f"{PWM_STEM}.net"
    text = netlist.read_text(encoding="utf-8")
    joined = next(m for m in read_netlist(netlist).nets.values() if len(m) > 1)
    ref, pin = sorted(joined)[0]
    netlist.write_text(move_pin(text, ref, pin), encoding="utf-8")
    with pytest.raises(FabExportError, match="does not match"):
        export_fab(board, netlist=netlist, options=FabOptions(renders=False))
    assert not (tmp_path / "fab").exists()


def _mark_dnp(folder: Path, ref: str) -> None:
    """Set "do not populate" on the placed symbol ``ref``: its ``(dnp no)`` is the last one before its reference."""
    anchor = f'(property "Reference" "{ref}"'
    sheets = [p for p in folder.glob("*.kicad_sch") if anchor in p.read_text(encoding="utf-8")]
    assert len(sheets) == 1, f"{ref} is placed on {len(sheets)} sheets"
    text = sheets[0].read_text(encoding="utf-8")
    assert text.count(anchor) == 1
    head, tail = text.split(anchor)
    flag = head.rfind("(dnp no)")
    assert flag >= 0, f"no (dnp no) before {ref}"
    assert "(symbol" not in head[flag:], "the flag found belongs to the symbol before"
    sheets[0].write_text(f"{head[:flag]}(dnp yes){head[flag + len('(dnp no)') :]}{anchor}{tail}", encoding="utf-8")


@pwm_board
def test_jlc_files_leave_out_a_part_marked_do_not_populate(tmp_path: Path) -> None:
    board = copy_pwm_board(tmp_path)
    before = export_jlc_assembly(board, folder=tmp_path / "before").assembly
    target = before.placements[0].designator
    _mark_dnp(tmp_path, target)
    done = export_jlc_assembly(board, folder=tmp_path / "after")
    after = done.assembly
    dropped = {r for line in before.bom for r in line.designators} - {r for line in after.bom for r in line.designators}
    assert dropped == {target}
    assert target in after.not_assembled
    assert after.parts == before.parts - 1
    assert len(after.placements) == len(before.placements) - 1
    lines = done.cpl.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "Designator,Mid X,Mid Y,Layer,Rotation"
    assert len(lines) == len(after.placements) + 1
    assert done.bom.read_text(encoding="utf-8").startswith("Comment,Designator,Footprint,LCSC Part #,Quantity")
