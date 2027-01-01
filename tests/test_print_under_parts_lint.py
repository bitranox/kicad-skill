"""The lint names print a part hides once it is fitted: the board's own texts and the reference labels.

Boards are 50 x 40 mm; what counts as under a part is tested in ``test_print_outside_parts.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, part
from text_fixtures import row, tht

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.placement_key import placement_key

if TYPE_CHECKING:
    from kicad_skill.domain.finding import Finding

#: A body on the fabrication layer that reaches 6 mm past the courtyard of ``J1``, to y 10.
BODY = '(fp_rect (start -5 -10) (end 5 3) (layer "F.Fab"))'


def _under(text: str) -> list[Finding]:
    return [f for f in lint_board(read_board(text)) if f.rule in {"text-under-part", "reference-over-courtyard"}]


def _word(x: float, y: float, says: str = "+12V", layer: str = "F.SilkS") -> str:
    return (
        f'\t(gr_text "{says}" (at {x} {y} 0) (layer "{layer}") (uuid "t-{x}-{y}")'
        " (effects (font (size 1 1) (thickness 0.15))))"
    )


def test_the_lint_names_a_board_text_a_part_hides() -> None:
    (found,) = _under(board(part("R1", 25, 20), _word(25, 20)))
    assert (found.rule, found.severity, found.at, found.items) == ("text-under-part", "warning", (25, 20), ("R1",))
    assert '"+12V"' in found.message and "R1" in found.message


@pytest.mark.parametrize(
    "word",
    [
        _word(25, 26),  # beside it
        _word(25, 20, layer="B.SilkS"),
        _word(25, 20, layer="F.Fab"),
        _word(25, 20, says="JLCJLCJLCJLC"),  # where the fab prints its order number, under a part on purpose
    ],
)
def test_the_lint_leaves_other_texts_alone(word: str) -> None:
    assert _under(board(part("R1", 25, 20), word)) == []


def test_the_lint_sees_every_line_of_a_text() -> None:
    # Its middle is above R1's courtyard, which starts at y 19; its last line is on it.
    found = _under(board(part("R1", 25, 20), _word(25, 17.5, says="A\\nB\\nC")))
    assert [f.items for f in found] == [("R1",)]


def test_the_lint_measures_labels_and_texts_against_the_body_too() -> None:
    label = tht("R1", 40, 5, row(1, 0), (4, 2)).replace("(at 0 0 0) (layer", "(at -15 7 0) (layer")
    found = _under(
        board(label, tht("J1", 25, 20, [*row(2, 5), BODY], (12, 8)).replace("F.SilkS", "F.Fab"), _word(25, 14))
    )
    assert sorted((f.rule, f.severity, f.items) for f in found) == [
        ("reference-over-courtyard", "warning", ("R1", "J1")),
        ("text-under-part", "warning", ("J1",)),
    ]


def test_a_text_under_a_part_does_not_count_against_a_placement() -> None:
    # The texts are printed again after a part moved, so they say nothing about where it stands.
    clean, hidden = board(part("R1", 25, 20)), board(part("R1", 25, 20), _word(25, 20))
    assert _under(hidden)
    assert placement_key(read_board(clean), overhang=(), roles=None) == placement_key(
        read_board(hidden), overhang=(), roles=None
    )
