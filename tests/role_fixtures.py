"""Hand-written KiCad 10 parts for the role and role-lint tests: pads with nets and pin types, capacitors, ICs.

Pad positions are relative to the part, as the file writes them; every part has a 4 x 2 mm courtyard.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

OUTLINE = '\t(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))'


def board(*items: str) -> str:
    """A KiCad 10 board text: the 50 x 40 mm outline and the given items."""
    return "(kicad_pcb (version 20260206)\n" + "\n".join((OUTLINE, *items)) + "\n)\n"


Rect = tuple[float, float, float, float]


def pts(box: Rect) -> str:
    """The ``(pts ...)`` of a box's four corners."""
    x0, y0, x1, y1 = box
    return f"(pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))"


def filled(layer: str, *pieces: Rect, net: str = "GND", name: str = "pour GND") -> str:
    """A zone of ``net`` on ``layer`` over the whole board, as KiCad saves it filled: one piece per box."""
    fills = " ".join(f'(filled_polygon (layer "{layer}") {pts(piece)})' for piece in pieces)
    return (
        f'\t(zone (net "{net}") (net_name "{net}") (layer "{layer}") (name "kicad_skill:{name}")'
        f" (polygon {pts((0, 0, 50, 40))}) {fills})"
    )


def track(net: str, start: tuple[float, float], end: tuple[float, float], *, layer: str = "F.Cu") -> str:
    """A 0.25 mm track of ``net`` from ``start`` to ``end``."""
    return (
        f"\t(segment (start {start[0]} {start[1]}) (end {end[0]} {end[1]}) (width 0.25)"
        f' (layer "{layer}") (net "{net}"))'
    )


def pad(number: str, x: float, y: float, net: str, pintype: str = "", *, w: float = 1.0, h: float = 1.0) -> str:
    """One SMD pad on F.Cu, its pin type written only when given."""
    typed = f' (pintype "{pintype}")' if pintype else ""
    return f'(pad "{number}" smd rect (at {x} {y}) (size {w} {h}) (layers "F.Cu") (net "{net}"){typed})'


def part(ref: str, x: float, y: float, *pads: str, fp_id: str = "Lib:X", value: str = "", sheet: str = "") -> str:
    """A footprint with a 4 x 2 mm courtyard, its value and sheet name written only when given."""
    extra = f' (property "Value" "{value}" (at 0 2) (layer "F.Fab"))' if value else ""
    extra += f' (sheetname "{sheet}") (sheetfile "{sheet}.kicad_sch")' if sheet else ""
    return (
        f'\t(footprint "{fp_id}" (layer "F.Cu") (at {x} {y})'
        f' (property "Reference" "{ref}" (at 0 -2.5) (layer "F.Fab")){extra}'
        f' (attr smd) (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) {" ".join(pads)})'
    )


def cap(
    ref: str,
    x: float,
    y: float,
    value: str,
    *,
    supply: str = "+5V",
    ground: str = "GND",
    flip: bool = False,
    fp_id: str = "Lib:C",
) -> str:
    """A two-pad capacitor: pad 1 on ``supply`` at the left, pad 2 on ``ground`` at the right; ``flip`` swaps them."""
    side = -1 if flip else 1
    return part(ref, x, y, pad("1", -side, 0, supply), pad("2", side, 0, ground), value=value, fp_id=fp_id)


def ic(ref: str, x: float, y: float, *, typed: bool = True, supply: str = "+5V") -> str:
    """An IC with its supply pin 8 at the left, ground pin 4 at the right and a signal pin 1."""
    kind = "power_in" if typed else ""
    return part(ref, x, y, pad("8", -1.5, 0, supply, kind), pad("4", 1.5, 0, "GND", kind), pad("1", 0, 0.5, "SIG"))


def via(x: float, y: float, net: str) -> str:
    """A through via on ``net``."""
    return f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}"))'


def wall(ref: str, x0: float, y0: float, x1: float, y1: float) -> str:
    """A part whose courtyard covers the box from ``(x0, y0)`` to ``(x1, y1)``, with one pad on a net of its own."""
    cx, cy, w, h = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    return (
        f'\t(footprint "Lib:Wall" (layer "F.Cu") (at {cx} {cy}) (property "Reference" "{ref}" (at 0 0) (layer "F.Fab"))'
        f' (attr smd) (fp_rect (start {-w} {-h}) (end {w} {h}) (layer "F.CrtYd")) {pad("1", 0, 0, ref)})'
    )


#: Four walls covering every spot of the 50 x 40 mm board 10 mm or more from a 4 x 2 mm part at (25, 20).
WALLS = (
    wall("W1", 0, 0, 50, 9.5),
    wall("W2", 0, 30.5, 50, 40),
    wall("W3", 0, 9.5, 12.5, 30.5),
    wall("W4", 37.5, 9.5, 50, 30.5),
)


def walled_grounds_board() -> str:
    """GNDB parts stacked edge to edge at x 25 wall GNDA's two parts apart, so GNDB's outline leaves one out.

    GNDA has the most ground pads (12 against 9), so with no power entry named it pours over the rest and GNDB is
    traced.
    """
    walled = [
        part(f"R{k + 1}", 25, y, pad("1", -1, 0, f"R{k + 1}_A"), pad("2", 1, 0, "GNDB"))
        for k, y in enumerate((1, 6, 11, 16, 21, 26, 31, 34, 39))
    ]
    digital = [
        part(f"D{k}", x, 20, pad("1", -1, 0, f"D{k}_A"), *(pad(str(n + 2), 1, n - 2.5, "GNDA") for n in range(6)))
        for k, x in ((1, 8), (2, 42))
    ]
    return board(*walled, *digital)


def netlist_file(path: Path, blocks: dict[str, str]) -> Path:
    """A SKiDL netlist at ``path`` putting each reference on the sheet path ``/<block>1/`` (block ``<block>``)."""
    comps = "".join(
        f'(comp (ref "{ref}") (value "x") (sheetpath (names "/{block}1/")))' for ref, block in blocks.items()
    )
    path.write_text(
        f'(export (version E) (design (tool "SKiDL (3.0.0)")) (components {comps}) (nets))\n', encoding="utf-8"
    )
    return path
