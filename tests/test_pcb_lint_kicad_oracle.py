"""The board lint against KiCad's own DRC on the same board files.

Three rules have a DRC check that answers the same question, and each is compared item by item,
matched by UUID (DRC descriptions are in the user's language and never parsed):

* ``courtyard-overlap`` against ``courtyards_overlap``, on a dense board of stock footprints, some
  turned, plus a part whose courtyard is drawn as two closed pieces (a pot's body and shaft) with
  one small part in the notch between the pieces and one over the shaft: KiCad keeps the pieces
  apart too, so only the second overlaps;
* ``pad-edge-distance`` against ``copper_edge_clearance`` with a project rule setting the edge
  clearance of pads to 1.5 mm. kicad-cli drops a whole ``.kicad_dru`` silently when one rule fails to
  parse, so a planted rule that must fire proves the file was loaded;
* ``reference-over-pad`` against ``silk_over_copper``, with reference texts over, beside and clear of
  pads, a bottom-side part among them.

On the real board the reference rules are compared too: ``reference-over-pad`` against the
reference texts ``silk_over_copper`` names and ``reference-outside-board`` against those
``silk_edge_clearance`` names. There KiCad names only the text (the copper it meets is a mask
opening), so a text is recognised by its position; the courtyard pairs must agree as well.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from board_fixtures import (
    AXIAL,
    HAVE_REAL_BOARD,
    REAL_BOARD_SKIP_REASON,
    Placed,
    board_text,
    copy_real_board,
    needs_cli_and_footprints,
)

from kicad_skill.adapters.kicad_cli.checks import courtyard_overlaps, drc
from kicad_skill.domain.check.courtyard import RefPair
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.placement import Pivot, move_footprint

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

SMD = "Resistor_SMD:R_0805_2012Metric"
SOIC = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
POT = "Potentiometer_THT:Potentiometer_Alps_RK09K_Single_Horizontal"
GOLDEN = 0.6180339887  # the steps of the position sequence along x and y
PLASTIC = 0.7548776662
PAD_EDGE_RULE = "(rule pad_edge (condition \"A.Type == 'Pad'\") (constraint edge_clearance (min 1.5mm)))\n"
# Any two courtyards closer than 30 mm break it: on these boards it fires on every pair.
PLANTED_RULE = "(rule planted (constraint courtyard_clearance (min 30mm)))\n"

HEADER = (
    '(kicad_pcb (version 20260206) (generator "kicad_skill_tests") (generator_version "10.0")'
    ' (general (thickness 1.6)) (paper "A4")\n'
    ' (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (13 "F.Paste" user) (15 "B.Paste" user)'
    ' (5 "F.SilkS" user "F.Silkscreen") (7 "B.SilkS" user "B.Silkscreen") (1 "F.Mask" user) (3 "B.Mask" user)'
    ' (25 "Edge.Cuts" user) (31 "F.CrtYd" user "F.Courtyard") (29 "B.CrtYd" user "B.Courtyard")'
    ' (35 "F.Fab" user) (33 "B.Fab" user))\n (setup)\n'
    ' (gr_rect (start 0 0) (end 50 40) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts")'
    f' (uuid "{uuid.uuid5(uuid.NAMESPACE_URL, "kicad_skill-test/lint-outline")}"))\n'
)


def _uuid(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"kicad_skill-test/lint/{name}"))


BOX_COURTYARD = '(fp_rect (start -2 -1) (end 2 1) (stroke (width 0.05) (type default)) (layer "{side}.CrtYd"))'


def _part(
    ref: str,
    x: float,
    y: float,
    *,
    text: tuple[float, float] = (0.0, -2.5),
    side: str = "F",
    courtyard: str = BOX_COURTYARD,
) -> str:
    """A two-pad 1 x 1.5 mm SMD part: pad copper spans x -1.5..1.5 and y -0.75..0.75 about its origin."""
    pads = "".join(
        f' (pad "{n}" smd rect (at {dx} 0) (size 1 1.5) (layers "{side}.Cu" "{side}.Mask") (net "{net}")'
        f' (uuid "{_uuid(f"pad-{ref}-{n}")}"))'
        for n, dx, net in (("1", -1, "A"), ("2", 1, "B"))
    )
    return (
        f' (footprint "Lib:R" (layer "{side}.Cu") (uuid "{_uuid(f"fp-{ref}")}") (at {x} {y})'
        f' (property "Reference" "{ref}" (at {text[0]} {text[1]}) (layer "{side}.SilkS")'
        f' (uuid "{_uuid(f"ref-{ref}")}") (effects (font (size 1 1) (thickness 0.15))))'
        f" (attr smd) {courtyard.format(side=side)}"
        f"{pads})\n"
    )


def _write(path: Path, parts: list[str]) -> Path:
    path.write_text(HEADER + "".join(parts) + ")\n", encoding="utf-8")
    return path


def _names() -> dict[str, str]:
    """Every UUID the hand-written parts use, mapped to what it names (``R1``, ``R1.2``)."""
    refs = [f"R{n}" for n in range(1, 40)]
    names = {_uuid(f"ref-{ref}"): ref for ref in refs}
    names |= {_uuid(f"pad-{ref}-{n}"): f"{ref}.{n}" for ref in refs for n in ("1", "2")}
    return names


def _dense_board(tmp_path: Path) -> Path:
    """Twenty-four stock parts spread over 40 x 30 mm, a third of them turned, and a two-piece courtyard.

    The positions step by irrational fractions (a low-discrepancy sequence): spread like random
    ones, but the same on every run.

    RV2's body spans 46..54 x 41..47 and its shaft 55..57 x 41..44; C9 (54.6..56.4 x 44.9..46.1) sits
    in the notch, inside the pieces' hull but on neither piece, and C10 sits on the shaft.
    """
    kinds = [AXIAL, SMD, SOIC, SMD]
    parts = [Placed("RV1", 25, 20, POT)]
    parts += [
        Placed(f"U{n}", round(5 + 40 * (n * GOLDEN % 1), 2), round(5 + 30 * (n * PLASTIC % 1), 2), kinds[n % 4])
        for n in range(1, 24)
    ]
    text = board_text(parts)
    for n, part in enumerate(parts[1::3]):
        text = move_footprint(text, part.ref, rotate=(30.0, 45.0, 90.0)[n % 3], about=Pivot.ORIGIN).text
    board = tmp_path / "dense.kicad_pcb"
    pieces = (
        '(fp_rect (start -4 -3) (end 4 3) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))'
        ' (fp_rect (start 5 -3) (end 7 0) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))'
    )
    small = '(fp_rect (start -0.9 -0.6) (end 0.9 0.6) (stroke (width 0.05) (type default)) (layer "F.CrtYd"))'
    extra = (
        _part("RV2", 50, 44, courtyard=pieces, text=(0, 0))
        + _part("C9", 55.5, 45.5, courtyard=small, text=(0, 3))
        + _part("C10", 56, 42, courtyard=small, text=(3, 0))
    )
    assert text.count("\t(gr_rect") == 1
    board.write_text(text.replace("\t(gr_rect", extra + "\t(gr_rect", 1), encoding="utf-8")
    return board


def test_courtyard_overlap_names_the_same_pairs_as_kicads_drc(tmp_path: Path) -> None:
    board = _dense_board(tmp_path)
    ours = {
        RefPair(*sorted(f.items))
        for f in lint_board(read_board(board.read_text(encoding="utf-8")))
        if f.rule == "courtyard-overlap"
    }
    kicad = courtyard_overlaps(board)
    assert kicad.unresolved == ()
    assert len(kicad.pairs) >= 10, "the board should be dense enough to collide often"
    assert ours == set(kicad.pairs)
    assert RefPair("C10", "RV2") in ours and RefPair("C9", "RV2") not in ours


def test_pad_edge_distance_flags_the_same_pads_as_drc_at_one_and_a_half_mm(tmp_path: Path) -> None:
    # Pad 1's copper starts 1.5 mm left of the part's origin, so its gap to the left edge is x - 1.5.
    gaps = [0.5, 1.0, 1.4, 1.49, 1.51, 1.6, 2.5]
    board = _write(tmp_path / "edge.kicad_pcb", [_part(f"R{n}", 1.5 + gap, 5 * n) for n, gap in enumerate(gaps, 1)])
    rules = tmp_path / "edge.kicad_dru"
    rules.write_text("(version 1)\n" + PAD_EDGE_RULE + PLANTED_RULE, encoding="utf-8")
    assert any(v.type == "courtyards_overlap" for v in drc(board, schematic_parity=False).violations), (
        "the planted rule did not fire: kicad-cli did not load the rules file"
    )
    rules.write_text("(version 1)\n" + PAD_EDGE_RULE, encoding="utf-8")
    names = _names()
    kicad = {
        names[item.uuid].split(".")[0]
        for v in drc(board, schematic_parity=False).violations
        if v.type == "copper_edge_clearance"
        for item in v.items
        if item.uuid in names
    }
    ours = {
        f.items[0] for f in lint_board(read_board(board.read_text(encoding="utf-8"))) if f.rule == "pad-edge-distance"
    }
    assert kicad == {"R1", "R2", "R3", "R4"}
    assert ours == kicad


def test_reference_over_pad_flags_the_same_texts_and_pads_as_drc(tmp_path: Path) -> None:
    parts = [
        _part("R1", 10, 10, text=(0, 0)),  # over both its pads
        _part("R2", 20, 10, text=(0, -1.0)),  # its lower edge over the pads' tops
        _part("R3", 30, 10, text=(0, -1.9)),  # clear above
        _part("R4", 40, 10, text=(3.2, 0)),  # clear to the right
        _part("R5", 10, 25, text=(0, 5)),  # over R6's pads
        _part("R6", 10, 30, text=(0, 3)),
        _part("R7", 25, 25, text=(0, 5)),  # over R8's place, but R8 is on the bottom
        _part("R8", 25, 30, side="B", text=(0, 3)),
        _part("R9", 40, 25, text=(0, -2.5)),
    ]
    board = _write(tmp_path / "silk.kicad_pcb", parts)
    names = _names()
    kicad = {
        tuple(sorted(names[item.uuid] for item in v.items))
        for v in drc(board, schematic_parity=False).violations
        if v.type == "silk_over_copper"
    }
    ours = {
        tuple(sorted((f.items[0], pad)))
        for f in lint_board(read_board(board.read_text(encoding="utf-8")))
        if f.rule == "reference-over-pad"
        for pad in f.items[1:]
    }
    assert kicad == {("R1", "R1.1"), ("R1", "R1.2"), ("R2", "R2.1"), ("R2", "R2.2"), ("R5", "R6.1"), ("R5", "R6.2")}
    assert ours == kicad


def _drc_texts(board: Path, kind: str, texts: dict[tuple[float, float], str]) -> set[str]:
    """The parts whose reference text a DRC violation of ``kind`` names, recognised by the text's position."""
    found: set[str] = set()
    for violation in drc(board, schematic_parity=False).violations:
        if violation.type != kind:
            continue
        for item in violation.items:
            if item.pos is not None and (where := (round(item.pos.x, 3), round(item.pos.y, 3))) in texts:
                found.add(texts[where])
    return found


@pytest.mark.skipif(not HAVE_REAL_BOARD, reason=REAL_BOARD_SKIP_REASON)
def test_a_real_boards_reference_and_courtyard_findings_match_drc(tmp_path: Path) -> None:
    board = copy_real_board(tmp_path / "real")
    geometry = read_board(board.read_text(encoding="utf-8"))
    texts = {
        (round(fp.reference_text.position.x, 3), round(fp.reference_text.position.y, 3)): fp.reference
        for fp in geometry.footprints
        if fp.reference_text is not None
    }
    findings = lint_board(geometry)
    over_pad = {f.items[0] for f in findings if f.rule == "reference-over-pad"}
    outside = {f.items[0] for f in findings if f.rule == "reference-outside-board"}
    overlaps = {RefPair(*sorted(f.items)) for f in findings if f.rule == "courtyard-overlap"}
    assert over_pad and outside, "the real board should have both kinds of reference finding"
    assert over_pad == _drc_texts(board, "silk_over_copper", texts)
    assert outside == _drc_texts(board, "silk_edge_clearance", texts)
    assert overlaps == set(courtyard_overlaps(board).pairs)
