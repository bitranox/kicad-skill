"""The proposal's PDFs drawn by kicad-cli: every sheet of a design, one page a sheet, nothing written beside it.

The one-sheet drawing is test_schematic_judge's stand-in's; the three-sheet design is test_schematic_hierarchy's
divider (regulator and divider sheets under a root), drawn with KiCad's symbol libraries, which ``needs_kicad_cli``
requires as well. Pages are counted in the PDF's own page objects.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import needs_kicad_cli
from test_schematic_hierarchy import draw_design
from test_schematic_judge import TOP, attempt
from test_schematic_proposal import PROJECT, Drawn, draw, written

from kicad_skill.adapters.kicad_cli.render import schematic_pdf
from kicad_skill.adapters.kicad_cli.runner import KicadCliError
from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT
from kicad_skill.adapters.operations.schematic_proposal import JUDGED_FOLDER, PDF_AFTER, PDF_BEFORE
from kicad_skill.schematic import Schematic

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.schematic import Netlist, SymbolLibrary

pytestmark = needs_kicad_cli

_PAGE = re.compile(rb"/Type\s*/Page\b")


@pytest.fixture(scope="module")
def drawn(tmp_path_factory: pytest.TempPathFactory) -> Drawn:
    """test_schematic_proposal's drawings, once per module."""
    return draw(tmp_path_factory.mktemp("drawn"))


def _pages(pdf: bytes) -> int:
    return len(_PAGE.findall(pdf))


def test_a_drawing_is_plotted_into_a_pdf_and_nothing_is_written_beside_its_root(drawn: Drawn, tmp_path: Path) -> None:
    root = drawn.after.run.root
    beside = sorted(p.name for p in root.parent.iterdir())
    out = schematic_pdf(root, tmp_path / "after.pdf")
    assert out == tmp_path / "after.pdf"
    pdf = out.read_bytes()
    assert pdf.startswith(b"%PDF")
    assert _pages(pdf) == 1
    assert sorted(p.name for p in root.parent.iterdir()) == beside, "kicad-cli's .kicad_prl went to the copy"


def test_every_sheet_of_a_design_is_a_page(divider: Netlist, library: SymbolLibrary, tmp_path: Path) -> None:
    design = Schematic(divider, library, project="pages")
    draw_design(design)
    root = design.write(tmp_path / "design" / "top.kicad_sch")[0]
    pdf = schematic_pdf(root, tmp_path / "design.pdf").read_bytes()
    assert _pages(pdf) == 3
    # kicad-cli draws a child sheet it cannot find as an empty page, so the page count alone cannot tell; each
    # part's property pop-up carries its reference as text, and R1 and R2 are drawn on the divider sheet only.
    assert b"R1" in pdf and b"R2" in pdf, "the child sheets were plotted with the root"


def test_a_root_that_is_not_there_is_a_kicad_cli_error(tmp_path: Path) -> None:
    outcome = attempt(lambda: schematic_pdf(tmp_path / TOP, tmp_path / "missing.pdf"))
    assert isinstance(outcome, KicadCliError), outcome
    assert not (tmp_path / "missing.pdf").exists()


def test_a_written_proposal_holds_both_drawings_as_pdfs_and_its_stored_files_alone(
    drawn: Drawn, tmp_path: Path
) -> None:
    folder = written(tmp_path, drawn, render=schematic_pdf).folder
    for name in (PDF_BEFORE, PDF_AFTER):
        pdf = (folder / name).read_bytes()
        assert (pdf[:4], _pages(pdf)) == (b"%PDF", 1)
    assert sorted(p.name for p in (folder / JUDGED_FOLDER).iterdir()) == sorted([TOP, PROJECT, RECEIPT])
