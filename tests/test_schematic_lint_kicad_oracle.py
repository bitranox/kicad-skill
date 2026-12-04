"""KiCad itself agrees with the lint's model of a sheet.

The text boxes the lint checks for overlaps are estimates of KiCad's stroke font; kicad-cli's SVG
export draws every shown text as stroked paths grouped under a ``<desc>`` holding the text, so the
rendered ink of each field and label can be measured and compared with the estimate. A label that
touches nothing is a connectivity problem because KiCad's ERC reports it as one.
"""

from __future__ import annotations

import html
import json
import re
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import kicad_cli, make_netlist, needs_kicad_cli

from kicad_skill.domain.schematic.lint import field_box, label_box
from kicad_skill.domain.schematic.project_settings import project_text
from kicad_skill.domain.schematic.sheet import SheetScope, SheetWriter
from kicad_skill.domain.sexpr import dumps
from kicad_skill.schematic import LABEL_OFFSET_RATIO, Orientation, Schematic, Sheet, SymbolLibrary

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kicad_skill.domain.schematic.lint import Box

pytestmark = needs_kicad_cli

_PEN = 0.1524  # the pen KiCad strokes 1.27 mm schematic text with: ink reaches half of it past each path
_MAX_SLACK = 0.9  # mm an estimate may reach past the ink on any side
# a hierarchical label's box also covers its arrow and the gap behind it, ahead of the text; the gap
# is the label offset ratio times the text size, 0.15 of it at KiCad's default, where 2.0 mm held
_ARROW_SLACK = 2.0 + (LABEL_OFFSET_RATIO - 0.15) * 1.27
_GROUP = re.compile(r'<g class="stroked-text"><desc>([^<]*)</desc>(.*?)</g>', re.S)
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _write_unchecked(sheet: Sheet, path: Path) -> Path:
    """Write the sheet as it is drawn, problems or not, so KiCad can be asked about it.

    The project file beside it carries the label offset the builder writes with every sheet,
    since KiCad draws label text that much clear of the wire and of a hierarchical label's flag.
    """
    path.write_text(dumps(SheetWriter(sheet).tree()) + "\n", encoding="utf-8")
    pro = path.with_suffix(".kicad_pro")
    pro.write_text(project_text(None, name=pro.name), encoding="utf-8")
    return path


def _ink(svg: str) -> dict[str, list[Box]]:
    """Each stroked text's ink box, by its text: path extents widened by half the pen."""
    found: dict[str, list[Box]] = {}
    for text, body in _GROUP.findall(svg):
        numbers = [float(v) for path in re.findall(r'd="([^"]*)"', body) for v in _NUMBER.findall(path)]
        xs, ys = numbers[0::2], numbers[1::2]
        if xs:
            half = _PEN / 2
            box = (min(xs) - half, min(ys) - half, max(xs) + half, max(ys) + half)
            found.setdefault(html.unescape(text), []).append(box)
    return found


_VALUES = ["10k", "4k7", "100n/50V", "WWMM@m", "iiil.,", "Rg(q)", "ATtiny45-20SU", "~{RESET}", "+24V_IN", "{x}$_"]
_SIDES = ["right", "left", "above", "below", "auto"]


def _sample(library: SymbolLibrary) -> Sheet:
    """Fields on every side of parts turned every way, labels of both kinds at every rotation, power symbols."""
    values = [*_VALUES, chr(0x03A9) + chr(0x00B5)]
    parts = {f"R{i}": ("Device:R", v) for i, v in enumerate(values)} | {"U1": ("Regulator_Linear:L7805", "L7805")}
    sheet = Sheet(make_netlist(parts, {}), library, project="ink")
    for i in range(len(values)):
        at = (38.1 + 30.48 * (i % 7), 38.1 + 30.48 * (i // 7))
        sheet.place(f"R{i}", at, orient=Orientation((0, 90, 180, 270)[i % 4], i % 3 == 0), fields=_SIDES[i % 5])
    sheet.place("U1", (50.8, 127.0))
    for i, rotation in enumerate((0, 90, 180, 270)):
        sheet.label(f"NET_{rotation}_Lg", (127.0 + 25.4 * i, 101.6), rotation=rotation)
        sheet.hierarchical_label(f"HIER_{rotation}_Wq", (127.0 + 25.4 * i, 139.7), rotation=rotation)
    sheet.power("GND", (101.6, 165.1))
    sheet.power("+3V3", (127.0, 165.1))
    sheet.power("+24V", (152.4, 165.1), rotation=90)
    return sheet


def _estimates(sheet: Sheet) -> list[tuple[str, Box, bool]]:
    """Each shown text with the lint's box for it, and whether it is a hierarchical label."""
    layout = sheet.geometry()
    boxes = [(f.text, field_box(f), False) for part in layout.parts for f in part.fields]
    boxes += [(lab.name, label_box(lab), lab.hierarchical) for lab in layout.labels]
    return boxes + [(p.name, field_box(p.value), False) for p in layout.powers]


def _slack(estimate: Box, ink: Box) -> tuple[float, float, float, float]:
    """How far the estimate reaches past the ink on the left, top, right and bottom (negative: it falls short)."""
    return ink[0] - estimate[0], ink[1] - estimate[1], estimate[2] - ink[2], estimate[3] - ink[3]


def test_every_text_box_contains_kicads_rendered_glyphs_and_overshoots_them_little(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = _sample(library)
    sch = _write_unchecked(sheet, tmp_path / "ink.kicad_sch")
    kicad_cli("sch", "export", "svg", "-o", str(tmp_path), str(sch))
    ink = _ink((tmp_path / "ink.svg").read_text(encoding="utf-8"))
    estimates = _estimates(sheet)
    assert len(estimates) == 2 * 12 + 8 + 3  # every text of the sample was estimated
    off: list[tuple[str, tuple[float, ...]]] = []
    for text, estimate, hierarchical in estimates:
        nearest = min(ink[text], key=lambda box: abs(box[0] - estimate[0]) + abs(box[1] - estimate[1]))
        slack = _slack(estimate, nearest)
        widest = max(slack) if not hierarchical else sorted(slack)[-2]  # the arrow side may reach further
        if min(slack) < 0 or widest > _MAX_SLACK or max(slack) > _ARROW_SLACK:
            off.append((text, tuple(round(s, 3) for s in slack)))
    assert off == []


def test_a_narrower_estimate_would_miss_the_ink(library: SymbolLibrary, tmp_path: Path) -> None:
    """The containment check can fail: shrinking each box by a quarter of the font misses KiCad's glyphs."""
    sheet = _sample(library)
    sch = _write_unchecked(sheet, tmp_path / "narrow.kicad_sch")
    kicad_cli("sch", "export", "svg", "-o", str(tmp_path), str(sch))
    ink = _ink((tmp_path / "narrow.svg").read_text(encoding="utf-8"))
    shrink = 1.27 / 4
    missed = 0
    for text, (x0, y0, x1, y1), _ in _estimates(sheet):
        narrow = (x0 + shrink, y0 + shrink, x1 - shrink, y1 - shrink)
        nearest = min(ink[text], key=lambda box: abs(box[0] - x0) + abs(box[1] - y0))
        missed += min(_slack(narrow, nearest)) < 0
    assert missed == len(_estimates(sheet))


def _erc_types(sch: Path) -> list[str]:
    report = sch.with_suffix(".erc.json")
    kicad_cli("sch", "erc", "--format", "json", "--severity-all", "-o", str(report), str(sch))
    data = json.loads(report.read_text(encoding="utf-8"))
    return sorted(v["type"] for s in data["sheets"] for v in s["violations"])


def _dangling(problems: list[str]) -> int:
    return sum(p.endswith(("reaches no pin", "connects to nothing")) for p in problems)


_PAIR = make_netlist({"R1": ("Device:R", "1k"), "R2": ("Device:R", "1k")}, {"A": {("R1", "1"), ("R2", "1")}})


def _lone(sheet: Sheet) -> None:
    sheet.label("A", (50.8, 50.8))


def _pinless_wire(sheet: Sheet) -> None:
    sheet.wire((50.8, 50.8), (63.5, 50.8))
    sheet.label("A", (50.8, 50.8))
    sheet.label("A", (63.5, 50.8))


def _mid_pinless_wire(sheet: Sheet) -> None:
    sheet.wire((50.8, 50.8), (76.2, 50.8))
    sheet.label("A", (63.5, 50.8))


def _on_pin(sheet: Sheet) -> None:
    sheet.label("A", sheet.place("R1", (25.4, 25.4))["1"])


def _wire_to_pin(sheet: Sheet) -> None:
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.wire(r1["1"], (25.4, 12.7), (38.1, 12.7))
    sheet.label("A", (31.75, 12.7))


def _name_elsewhere(sheet: Sheet) -> None:
    _on_pin(sheet)
    _pinless_wire(sheet)


_CASES = [_lone, _pinless_wire, _mid_pinless_wire, _on_pin, _wire_to_pin, _name_elsewhere]


@pytest.mark.parametrize("draw", _CASES, ids=[c.__name__.strip("_") for c in _CASES])
def test_labels_problems_calls_dangling_are_the_ones_kicads_erc_calls_dangling(
    library: SymbolLibrary, tmp_path: Path, draw: Callable[[Sheet], None]
) -> None:
    name = draw.__name__.strip("_")
    sheet = Sheet(_PAIR, library, project=name)
    draw(sheet)
    types = _erc_types(_write_unchecked(sheet, tmp_path / f"{name}.kicad_sch"))
    assert _dangling(sheet.problems()) == types.count("label_dangling")


def test_the_dangling_cases_hold_both_verdicts(library: SymbolLibrary) -> None:
    """The comparison above can fail: some cases are dangling in the model and some are not."""
    verdicts: set[bool] = set()
    for draw in _CASES:
        sheet = Sheet(_PAIR, library)
        draw(sheet)
        verdicts.add(_dangling(sheet.problems()) > 0)
    assert verdicts == {True, False}


def test_a_hierarchical_label_on_a_pinless_wire_is_not_dangling_but_a_local_one_beside_it_is(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    design = Schematic(_PAIR, library, project="hierdangling")
    child = design.new_sheet()
    child.wire((50.8, 50.8), (63.5, 50.8))
    child.hierarchical_label("A", (50.8, 50.8))
    child.label("LOC", (63.5, 50.8))
    box = design.add_sheet(child, name="child", file="child.kicad_sch", at=(76.2, 76.2))
    r1, r2 = design.root.place("R1", (25.4, 25.4)), design.root.place("R2", (38.1, 25.4))
    design.root.wire(r1["1"], (25.4, 12.7), (38.1, 12.7), r2["1"])
    design.root.wire((38.1, 12.7), (63.5, 12.7), (63.5, box["A"][1]), box["A"])
    root = _write_unchecked(design.root, tmp_path / "root.kicad_sch")
    (tmp_path / "child.kicad_sch").write_text(
        dumps(SheetWriter(child, SheetScope(name="child")).tree()) + "\n", encoding="utf-8"
    )
    assert [p for p in design.problems() if _dangling([p])] == ["sheet child: label LOC at (63.5, 50.8) reaches no pin"]
    assert _erc_types(root).count("label_dangling") == 1
