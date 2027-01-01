"""Parts that share a reference, or have none: every one gets its own label placed, and the answers tell them apart.

KiCad saves and loads such boards, so no command refuses them. The boards are small hand-written texts; what KiCad
loads is in ``test_labels_of_twins_kicad.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kicad_skill.adapters.operations.board_labels import LabelsData, NameNearOther, names_left, place_board_labels
from kicad_skill.adapters.operations.board_moves import place_moved_labels
from kicad_skill.adapters.operations.place_auto import label_run
from kicad_skill.adapters.operations.placement_review import JudgedCalls, labelled_board
from kicad_skill.adapters.operations.proposal import ChangeCall
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import labels_to_place
from kicad_skill.domain.pcb.silk import SilkLimits, place_references

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.polygon import Point


def _part(ref: str, x: float, y: float, *, name_dx: float = 0.0) -> str:
    """A 4 x 2 mm part at (x, y), its name ``name_dx`` mm to the right of its middle."""
    return (
        f'  (footprint "C" (layer "F.Cu") (at {x} {y})\n'
        f'    (property "Reference" "{ref}" (at {name_dx} 0 0) (layer "F.SilkS"))\n'
        '    (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")))\n'
    )


def _text(edge: tuple[float, float], *parts: str) -> str:
    outline = f'(gr_rect (start 0 0) (end {edge[0]} {edge[1]}) (layer "Edge.Cuts"))'
    return f"(kicad_pcb {outline}\n{''.join(parts)})\n"


def _label_spots(text: str) -> list[Point]:
    """The middle of each part's label relative to its part, in file order."""
    found: list[Point] = []
    for fp in read_board(text).footprints:
        assert fp.reference_text is not None
        middle = fp.reference_text.outline.box.centre
        found.append(type(middle)(round(middle.x - fp.position.x, 3), round(middle.y - fp.position.y, 3)))
    return found


PLACES = ((8, 5), (22, 5), (8, 15), (22, 15))


@pytest.mark.parametrize("names", [("C1", "C1"), ("C1", "R1", "C1", "C1"), ("REF**",) * 4], ids=" ".join)
def test_every_part_of_one_reference_gets_its_own_label_placed(names: tuple[str, ...]) -> None:
    shared = _text((30, 20), *(_part(ref, x, y) for ref, (x, y) in zip(names, PLACES, strict=False)))
    run = label_run(shared, limits=SilkLimits())
    assert run.labels is not None
    assert (run.labels.placed, run.labels.total, run.labels.unchanged) == (len(names), len(names), [])
    # Far apart, a label goes where it goes on a board of its own: the middle above its part.
    spots = _label_spots(run.text)
    assert len(spots) == len(names)
    assert all(abs(spot.x) < 0.05 and spot.y < -1 for spot in spots)


def test_close_twins_get_the_places_parts_with_names_of_their_own_get() -> None:
    # Above the lower part its label would stand nearer the upper one, a twin or not; so it goes to the left.
    places = ((5, 8), (7, 4))
    twins, others = (
        _label_spots(place_references(_text((10, 10), *(_part(ref, *at) for ref, at in named))).text)
        for named in (zip(("C1", "C1"), places, strict=True), zip(("C1", "C2"), places, strict=True))
    )
    assert twins == others
    assert twins[0].x < -2


def test_parts_without_a_name_are_placed_like_any_other() -> None:
    run = label_run(_text((30, 20), _part("", 8, 5), _part("", 22, 5), _part("C1", 8, 15)), limits=SilkLimits())
    assert run.labels is not None
    assert (run.labels.placed, run.labels.total) == (3, 3)
    assert len(read_board(run.text).footprints) == 3


def test_a_label_stands_at_its_own_part_and_not_at_the_twin() -> None:
    # The two stand side by side in a slot that has room only right of the second; that spot is the second one's.
    text = _text((12.0, 2.2), _part("C1", 2.1, 1.1), _part("C1", 6.2, 1.1))
    run = place_references(text)
    assert run.moved == ("C1 at (6.2, 1.1)",)
    first, second = _label_spots(run.text)
    assert (first.x, second.x > 2) == (0.0, True)


def test_a_label_left_behind_is_named_with_the_place_of_its_part(tmp_path: Path) -> None:
    text = _text((12.0, 2.2), _part("C1", 2.1, 1.1, name_dx=4.1), _part("C1", 6.2, 1.1))
    run = place_references(text)
    (finding,) = run.findings
    assert finding.items == ("C1",)
    assert finding.message.startswith("C1 at (2.1, 1.1)'s reference found no free spot")
    path = tmp_path / "p.kicad_pcb"
    path.write_text(text, encoding="utf-8")
    data = place_board_labels(path).data
    assert isinstance(data, LabelsData)
    assert (data.placed, data.total, data.unchanged) == (1, 2, ["C1 at (2.1, 1.1)"])
    assert data.nearer_other == [NameNearOther(name="C1 at (2.1, 1.1)", nearer_to="C1 at (6.2, 1.1)")]


def test_a_twin_whose_label_found_a_place_is_not_told_as_left_near_another(tmp_path: Path) -> None:
    # Only the first is boxed in, its name on its own body; the second has its name placed.
    path = tmp_path / "p.kicad_pcb"
    path.write_text(_text((12.0, 2.2), _part("C1", 2.1, 1.1), _part("C1", 6.2, 1.1)), encoding="utf-8")
    data = place_board_labels(path).data
    assert isinstance(data, LabelsData)
    assert (data.unchanged, data.nearer_other) == (["C1 at (2.1, 1.1)"], [])


def test_names_left_counts_each_twin_that_finds_no_place() -> None:
    both = _text((8.3, 2.2), _part("C1", 2.1, 1.1), _part("C1", 6.2, 1.1))
    assert names_left(both, SilkLimits()) == ("C1 at (2.1, 1.1)", "C1 at (6.2, 1.1)")
    one = _text((12.0, 2.2), _part("C1", 2.1, 1.1), _part("C1", 6.2, 1.1))
    assert names_left(one, SilkLimits()) == ("C1 at (2.1, 1.1)",)


def test_a_part_without_a_name_is_told_by_its_place() -> None:
    lonely = _text((4.2, 2.2), _part("", 2.1, 1.1))
    assert names_left(lonely, SilkLimits()) == ("part without a name at (2.1, 1.1)",)


def test_twins_on_one_spot_are_told_apart_by_a_number() -> None:
    stacked = _text((4.2, 2.2), *(_part("C1", 2.1, 1.1) for _ in range(3)))
    assert names_left(stacked, SilkLimits()) == ("C1 at (2.1, 1.1)", "C1 at (2.1, 1.1) #2", "C1 at (2.1, 1.1) #3")


def test_a_name_asked_for_places_every_part_that_has_it() -> None:
    text = _text((30, 20), _part("C1", 8, 5), _part("R1", 22, 5), _part("C1", 8, 15))
    run = place_references(text, refs=("C1",))
    assert run.moved == ("C1 at (8, 5)", "C1 at (8, 15)")
    assert _label_spots(run.text)[1] == _label_spots(text)[1]


@pytest.mark.parametrize("covered_first", [True, False])
def test_a_covered_label_is_placed_again_whichever_twin_it_belongs_to(covered_first: bool) -> None:
    # R1 has moved over the name of one C1, which stands beside its own part.
    covered, free = _part("C1", 8, 5, name_dx=6), _part("C1", 25, 15)
    twins = (covered, free) if covered_first else (free, covered)
    text = _text((30, 20), *twins, _part("R1", 14.5, 5, name_dx=4))
    assert labels_to_place(text, ("R1",)) == ("R1", "C1 at (8, 5)")
    run = place_references(text, refs=labels_to_place(text, ("R1",)))
    assert run.moved == ("C1 at (8, 5)", "R1")


def test_moves_and_reviews_place_the_labels_of_a_board_with_twins() -> None:
    # The label R1 covers is one C1's; the other C1's label stays where it is.
    text = _text((30, 20), _part("C1", 8, 5, name_dx=6), _part("C1", 25, 15), _part("R1", 14.5, 5, name_dx=4))
    moved = place_moved_labels(text, ("R1",), limits=SilkLimits())
    reviewed = labelled_board(
        JudgedCalls(
            calls=(ChangeCall(moves=(PartMoveInput(reference="R1", shift=(1, 0)),)),), moved=("R1",), text=text
        ),
        routed=False,
        limits=SilkLimits(),
    )
    assert moved == reviewed
    assert moved.labels is not None
    assert (moved.labels.placed, moved.labels.unchanged) == (2, [])
    assert _label_spots(moved.text)[1] == _label_spots(text)[1]


def test_one_of_several_parts_can_be_asked_for_by_the_name_the_answer_gave_it(tmp_path: Path) -> None:
    path = tmp_path / "p.kicad_pcb"
    path.write_text(_text((30, 20), _part("C1", 8, 5), _part("C1", 8, 15)), encoding="utf-8")
    data = place_board_labels(path, refs=("C1 at (8, 15)",)).data
    assert isinstance(data, LabelsData)
    assert (data.placed, data.total) == (1, 1)
    first, second = _label_spots(path.read_text(encoding="utf-8"))
    assert abs(first.y) < 0.1 and second.y < -1
