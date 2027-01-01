"""Names that stand at the wrong part, or find no place: what ``board place-labels`` and :func:`names_left` say.

The parts are 4 x 2 mm on small hand-written boards; placing labels reads only the text, so no KiCad is needed.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from board_fixtures import FROZEN_BOARD_DIR
from click.testing import CliRunner

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.operations.board_labels import LabelsData, NameNearOther, names_left, place_board_labels
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import labels_nearer_others, lint_board
from kicad_skill.domain.pcb.silk import SilkLimits

if TYPE_CHECKING:
    from pathlib import Path

#: A row of three without room for any name: the outline hugs the courtyards.
FULL = (12.4, 2.2)
ROW = {"C1": 2.1, "C2": 6.2, "C3": 10.3}


def _part(ref: str, x: float, y: float, *, name_dx: float = 0.0, layer: str = "F.SilkS", hidden: bool = False) -> str:
    """A 4 x 2 mm part at (x, y), its name ``name_dx`` mm to the right of its middle."""
    hide = " (hide yes)" if hidden else ""
    return (
        f'  (footprint "C" (layer "F.Cu") (at {x} {y})\n'
        f'    (property "Reference" "{ref}" (at {name_dx} 0 0) (layer "{layer}"){hide})\n'
        '    (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")))\n'
    )


def _text(edge: tuple[float, float], *parts: str) -> str:
    outline = f'(gr_rect (start 0 0) (end {edge[0]} {edge[1]}) (layer "Edge.Cuts"))'
    return f"(kicad_pcb {outline}\n{''.join(parts)})\n"


def _row(*, first_name: str = "", hidden: bool = False, layer: str = "F.SilkS") -> str:
    """The full row, C1's name on C2; ``first_name`` renames C1."""
    first = _part(first_name or "C1", ROW["C1"], 1.1, name_dx=4.1, layer=layer, hidden=hidden)
    return _text(FULL, first, _part("C2", ROW["C2"], 1.1), _part("C3", ROW["C3"], 1.1))


def _boxed_in() -> str:
    """R2 sits in the corner, boxed in by R3 above and R4 to its left; the others have room."""
    parts = (("R1", 8, 10), ("R2", 27.9, 18.9), ("R3", 27.9, 16.8), ("R4", 23.8, 18.9))
    return _text((30, 20), *(_part(ref, x, y) for ref, x, y in parts))


def _placed(path: Path, text: str, *, refs: tuple[str, ...] = ()) -> LabelsData:
    path.write_text(text, encoding="utf-8")
    data = place_board_labels(path, refs=refs).data
    assert isinstance(data, LabelsData)
    return data


def test_a_name_at_the_wrong_capacitor_of_a_row_is_measured_as_the_lint_rule_says() -> None:
    board = read_board(_row())
    (found,) = labels_nearer_others(board)
    assert (found.reference, found.other, found.gap, round(found.own, 6)) == ("C1", "C2", 0.0, 2.1)
    (rule,) = [f for f in lint_board(board) if f.rule == "reference-nearer-other"]
    assert (rule.severity, rule.items, rule.at) == ("info", ("C1", "C2"), (6.2, 1.1))
    assert "stands 0.00 mm from C2 and 2.10 mm from C1, so it reads as C2's" in rule.message


def test_the_nearest_of_several_other_parts_is_named() -> None:
    # 9.05: past C2 and over C3's courtyard, so C3 is the nearest
    far = _part("C1", ROW["C1"], 1.1, name_dx=9.05 - ROW["C1"])
    board = read_board(_text(FULL, far, _part("C2", ROW["C2"], 1.1), _part("C3", ROW["C3"], 1.1)))
    assert [(one.reference, one.other) for one in labels_nearer_others(board)] == [("C1", "C3")]


def test_place_labels_names_the_part_a_name_left_behind_reads_as(tmp_path: Path) -> None:
    data = _placed(tmp_path / "p.kicad_pcb", _row())
    assert data.unchanged == ["C1", "C2", "C3"]
    assert data.nearer_other == [NameNearOther(name="C1", nearer_to="C2")]


def test_a_name_that_was_not_asked_for_is_not_told(tmp_path: Path) -> None:
    data = _placed(tmp_path / "p.kicad_pcb", _row(), refs=("C2",))
    assert (data.unchanged, data.nearer_other) == (["C2"], [])


def test_a_name_that_found_its_place_is_not_told(tmp_path: Path) -> None:
    text = _text((40, 20), _part("C1", 8, 10, name_dx=12), _part("C2", 20, 10))
    assert [one.reference for one in labels_nearer_others(read_board(text))] == ["C1"]
    data = _placed(tmp_path / "p.kicad_pcb", text)
    assert (data.unchanged, data.nearer_other) == ([], [])


def test_names_left_names_the_name_place_labels_leaves(tmp_path: Path) -> None:
    text = _boxed_in()
    assert names_left(text, SilkLimits()) == ("R2",)
    assert _placed(tmp_path / "p.kicad_pcb", text).unchanged == ["R2"]


def test_names_left_is_sorted_and_empty_when_every_name_has_room() -> None:
    row = _text(FULL, _part("C3", 2.1, 1.1), _part("C10", 6.2, 1.1), _part("C2", 10.3, 1.1))
    assert names_left(row, SilkLimits()) == ("C10", "C2", "C3")
    assert names_left(_text((30, 20), _part("C1", 15, 10)), SilkLimits()) == ()


def test_names_left_goes_by_the_limits_it_is_given() -> None:
    small = _text((8, 6), _part("C1", 4, 3))
    assert names_left(small, SilkLimits()) == ()
    assert names_left(small, SilkLimits(edge=3.0)) == ("C1",)


def test_names_left_says_of_the_tht_board_what_place_labels_says(tmp_path: Path) -> None:
    fixture = FROZEN_BOARD_DIR / "pwm_attiny_tht.kicad_pcb"
    text = fixture.read_text(encoding="utf-8")
    limits = board_silk_limits(fixture)
    board = tmp_path / fixture.name
    board.with_suffix(".kicad_pro").write_bytes(fixture.with_suffix(".kicad_pro").read_bytes())
    assert names_left(text, limits) == tuple(sorted(_placed(board, text).unchanged))


def test_a_hidden_name_and_one_on_the_copper_are_no_names_to_place() -> None:
    for text in (_row(hidden=True), _row(layer="F.Cu")):
        assert labels_nearer_others(read_board(text)) == ()
        assert names_left(text, SilkLimits()) == ("C2", "C3")


def test_the_cli_prints_the_names_near_others_and_an_empty_list_without_one(tmp_path: Path) -> None:
    for text, told in ((_row(), [{"name": "C1", "nearer_to": "C2"}]), (_text((30, 20), _part("C1", 15, 10)), [])):
        board = tmp_path / "p.kicad_pcb"
        board.write_text(text, encoding="utf-8")
        result = CliRunner().invoke(cli, ["board", "place-labels", str(board), "--json-bare"], obj=build_testing)
        assert json.loads(result.stdout)["nearer_other"] == told
