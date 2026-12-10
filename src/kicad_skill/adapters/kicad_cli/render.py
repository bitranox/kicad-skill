"""Draw one window of a board as a PNG: kicad-cli plots the board as an SVG, resvg turns the cropped page into pixels.

kicad-cli writes no 2D picture of a board other than SVG (``pcb render`` is the 3D view), and an LLM reads PNG, not
SVG, so the SVG is rasterised here with resvg (:mod:`resvg_py`). The page is plotted with KiCad's built-in colours
(``_builtin_default``), never the user's editor theme, so a picture looks the same on every machine: front copper red,
back copper blue, silkscreen yellow, courtyards magenta, holes white, on a near-black background.

A design's sheets are drawn as kicad-cli draws them for print, one PDF page a sheet (:func:`schematic_pdf`).
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import resvg_py

from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.domain.pcb.render import RenderError, crop_svg

__all__ = ["RENDER_LAYERS", "RENDER_PIXELS", "render_window", "schematic_pdf"]

#: The layers drawn, those a placement or routing decision reads: copper, the front silkscreen with the references,
#: the courtyards and the outline. kicad-cli stacks them in its own order, whatever the order here.
RENDER_LAYERS = ("F.Cu", "B.Cu", "F.Silkscreen", "B.Silkscreen", "F.Courtyard", "B.Courtyard", "Edge.Cuts")

#: The picture's width, pixels: large enough to read a 0.2 mm gap in a 16 mm window, small enough to look at whole.
RENDER_PIXELS = 800

#: KiCad's built-in colour theme. Without ``--theme`` kicad-cli plots in the user's PCB editor theme. (On 10.0.8 a
#: name it does not know also gave the built-in colours, although it says it falls back to the editor's theme.)
_THEME = "_builtin_default"

_BACKGROUND = "#101010"


def render_window(
    board: Path,
    box: tuple[float, float, float, float],
    out: Path,
    *,
    pixels: int = RENDER_PIXELS,
    mark_centre: bool = True,
) -> Path:
    """Write the part of ``board`` inside ``box`` (``x0, y0, x1, y1``, mm) to the PNG ``out``, a cross at its centre.

    ``mark_centre=False`` leaves the cross out, for a picture of a whole board, which asks about no one place.

    Raises:
        KicadCliError: kicad-cli is missing or failed.
        RenderError: the plotted page is not in board millimetres, or resvg could not draw it.
    """
    with tempfile.TemporaryDirectory(prefix="kicad_skill_render_") as tmp:
        page = Path(tmp) / "board.svg"
        args = ["pcb", "export", "svg", "--mode-single", "--exclude-drawing-sheet", "--page-size-mode", "0"]
        run_kicad_cli(
            [*args, "--theme", _THEME, "--layers", ",".join(RENDER_LAYERS), "-o", str(page), str(board)]
        ).checked()
        svg = crop_svg(read_text(page), box, pixels=pixels, mark_centre=mark_centre)
    try:
        png = resvg_py.svg_to_bytes(svg_string=svg, background=_BACKGROUND, skip_system_fonts=True)
    except ValueError as error:
        raise RenderError(f"resvg could not draw the board: {error}") from error
    out.write_bytes(png)
    return out


def schematic_pdf(root: Path, out: Path) -> Path:
    """Write every sheet of the design whose root sheet is ``root`` to the PDF ``out``, one page a sheet.

    kicad-cli writes the project's local settings (``<stem>.kicad_prl``) beside the schematic it plots (measured on
    10.0.8), so it plots a copy: the sheets (``*.kicad_sch``) and the root's ``.kicad_pro`` beside ``root`` are
    copied into a temporary folder first, and nothing is written beside ``root``.

    Raises:
        KicadCliError: kicad-cli is missing or failed, a missing ``root`` among the reasons.
        OSError: the root's folder cannot be listed, or a sheet cannot be copied.
    """
    project = root.with_suffix(".kicad_pro")
    with tempfile.TemporaryDirectory(prefix="kicad_skill_sheets_") as tmp:
        staged = Path(tmp)
        for source in root.parent.iterdir():
            if (source.suffix == ".kicad_sch" or source == project) and source.is_file():
                shutil.copyfile(source, staged / source.name)
        run_kicad_cli(["sch", "export", "pdf", "-o", str(out), str(staged / root.name)]).checked()
    return out
