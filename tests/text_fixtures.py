"""Hand-written parts with through pads and silkscreen drawings, for the tests of the texts a board gets."""

from __future__ import annotations

from itertools import pairwise


def pin(number: str, x: float, y: float, net: str = "") -> str:
    """A round 1.6 mm pad with a hole, ``x`` and ``y`` from its part."""
    named = f' (net "{net}")' if net else ""
    return (
        f'(pad "{number}" thru_hole circle (at {x} {y}) (size 1.6 1.6) (drill 1) (layers "*.Cu" "*.Mask"){named}'
        f' (uuid "pad-{number}-{x}-{y}"))'
    )


def row(count: int, pitch: float, *, y: float = 0.0) -> list[str]:
    """``count`` pads along x about the part's origin, numbered from 1, on the nets ``N1``, ``N2`` and so on."""
    return [pin(str(n + 1), round((n - (count - 1) / 2) * pitch, 4), y, f"N{n + 1}") for n in range(count)]


def header() -> list[str]:
    """The pads of a 2 x 3 header, 2.54 mm apart: 1 and 2 above, 3 and 4 in the middle, 5 and 6 below."""
    return [pin(str(n + 1), (n % 2 - 0.5) * 2.54, (n // 2 - 1) * 2.54, f"N{n + 1}") for n in range(6)]


def tht(ref: str, x: float, y: float, pads: list[str], courtyard: tuple[float, float], *, angle: float = 0) -> str:
    """A part on the front whose courtyard is ``courtyard`` wide and high about its origin; its reference shows."""
    w, h = courtyard[0] / 2, courtyard[1] / 2
    placed = "".join(pad.replace(") (size", f" {angle}) (size", 1) if angle else pad for pad in pads)
    return (
        f'\t(footprint "Lib:{ref}" (layer "F.Cu") (uuid "part-{ref}") (at {x} {y} {angle})'
        f' (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS") (uuid "ref-{ref}")'
        " (effects (font (size 1 1) (thickness 0.15))))"
        f' (fp_rect (start {-w} {-h}) (end {w} {h}) (layer "F.CrtYd")) {placed})'
    )


def with_printed_texts(text: str) -> str:
    """The board ``text`` with one text in the group ``board place-texts`` leaves."""
    word = (
        '\t(gr_text "IN" (at 1 1 0) (layer "F.SilkS") (uuid "11111111-1111-4111-8111-111111111111")'
        " (effects (font (size 1 1) (thickness 0.15))))\n"
    )
    group = (
        '\t(group "kicad_skill:texts" (uuid "22222222-2222-4222-8222-222222222222")'
        ' (members "11111111-1111-4111-8111-111111111111"))\n'
    )
    return text.rstrip().removesuffix(")") + word + group + ")\n"


def silk_line(x0: float, y0: float, x1: float, y1: float, side: str = "F") -> str:
    """A 0.15 mm line of the board itself on its silkscreen."""
    return f'\t(gr_line (start {x0} {y0}) (end {x1} {y1}) (stroke (width 0.15) (type solid)) (layer "{side}.SilkS"))'


def silk_block(x0: float, y0: float, x1: float, y1: float, side: str = "F") -> str:
    """A filled rectangle on the silkscreen: no text stands on it."""
    return (
        f"\t(gr_rect (start {x0} {y0}) (end {x1} {y1}) (stroke (width 0) (type solid)) (fill yes)"
        f' (layer "{side}.SilkS"))'
    )


def silk_all_but(*free: tuple[float, float, float, float]) -> list[str]:
    """Silkscreen all over the front of a 50 x 40 mm board but on the boxes ``free``, in strips."""
    xs = sorted({0.0, 50.0, *(x for box in free for x in (box[0], box[2]))})
    ys = sorted({0.0, 40.0, *(y for box in free for y in (box[1], box[3]))})
    cells = ((x0, y0, x1, y1) for x0, x1 in pairwise(xs) for y0, y1 in pairwise(ys))
    return [
        silk_block(*cell)
        for cell in cells
        if not any(b[0] <= cell[0] and cell[2] <= b[2] and b[1] <= cell[1] and cell[3] <= b[3] for b in free)
    ]
