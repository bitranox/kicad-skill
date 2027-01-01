"""The silkscreen limits of a board: the fab's, or its project file's where those are larger."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_labels import LabelsData, place_board_labels
from kicad_skill.adapters.operations.board_moves import apply_board_moves, moves_request, place_moved_labels
from kicad_skill.adapters.operations.place_auto import PlaceRequest, place_board_auto
from kicad_skill.adapters.operations.placement_review import (
    JudgedCalls,
    ReviewRequest,
    labelled_board,
    read_inputs,
    review_placement,
)
from kicad_skill.adapters.operations.proposal import ChangeCall
from kicad_skill.adapters.operations.routing_inputs import MovesInput, PartMoveInput
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.silk import SilkLimits
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

FAB = SilkLimits()


def _project(tmp_path: Path, content: str | bytes) -> Path:
    """A board path whose project file holds ``content``."""
    raw = content.encode("utf-8") if isinstance(content, str) else content
    (tmp_path / "b.kicad_pro").write_bytes(raw)
    return tmp_path / "b.kicad_pcb"


def _rules(tmp_path: Path, rules: str) -> Path:
    return _project(tmp_path, f'{{"board": {{"design_settings": {{"rules": {rules}}}}}, "meta": {{"version": 3}}}}')


def test_a_board_without_a_project_file_keeps_the_fab_limits(tmp_path: Path) -> None:
    (tmp_path / "other.kicad_pro").write_text("not JSON", encoding="utf-8")
    assert board_silk_limits(tmp_path / "b.kicad_pcb") == FAB


def test_a_project_asking_for_more_than_the_fab_raises_each_limit(tmp_path: Path) -> None:
    rules = {"min_text_height": 1.2, "min_text_thickness": 0.2, "min_silk_clearance": 0.25, "min_clearance": 9}
    limits = board_silk_limits(_rules(tmp_path, json.dumps(rules)))
    assert limits == SilkLimits(min_height=1.2, min_pen=0.2, clearance=0.25)  # the edge asks for 0.3 already


def test_a_silk_clearance_wider_than_the_edge_distance_holds_at_the_edge_too(tmp_path: Path) -> None:
    # KiCad checks silk_edge_clearance by the same constraint.
    assert board_silk_limits(_rules(tmp_path, '{"min_silk_clearance": 0.4}')) == SilkLimits(clearance=0.4, edge=0.4)


def test_a_project_asking_for_less_leaves_the_fab_limits(tmp_path: Path) -> None:
    rules = {"min_text_height": 0.8, "min_text_thickness": 0.08, "min_silk_clearance": 0.1}
    assert board_silk_limits(_rules(tmp_path, json.dumps(rules))) == FAB


def test_only_the_limit_the_project_raises_changes(tmp_path: Path) -> None:
    # What KiCad writes when nobody set a silk clearance: 0.0, which is no wish for touching silk.
    rules = '{"min_text_height": 2, "min_text_thickness": 0.0, "min_silk_clearance": 0.0}'
    assert board_silk_limits(_rules(tmp_path, rules)) == SilkLimits(min_height=2.0)


@pytest.mark.parametrize("content", ["{}", '{"board": {}}', '{"board": {"design_settings": {}}}'])
def test_a_project_that_sets_no_rules_keeps_the_fab_limits(tmp_path: Path, content: str) -> None:
    assert board_silk_limits(_project(tmp_path, content)) == FAB


@pytest.mark.parametrize("content", ["", "{", "min_text_height = 1.2", b'{"board": "\xe4"}', b"\x00\x01"])
def test_a_project_file_that_is_no_json_is_refused_by_name(tmp_path: Path, content: str | bytes) -> None:
    with pytest.raises(InputError, match=r"b\.kicad_pro is not JSON"):
        board_silk_limits(_project(tmp_path, content))


@pytest.mark.parametrize("key", ["min_text_height", "min_text_thickness", "min_silk_clearance"])
@pytest.mark.parametrize("value", ['"1.2"', "true", "null", "-1", "NaN", "Infinity", "[1.2]", "{}"])
def test_a_rule_that_is_no_number_of_zero_or_more_is_refused_naming_file_and_key(
    tmp_path: Path, key: str, value: str
) -> None:
    with pytest.raises(InputError, match=rf"b\.kicad_pro: board\.design_settings\.rules\.{key}: "):
        board_silk_limits(_rules(tmp_path, f'{{"{key}": {value}}}'))


@pytest.mark.parametrize(
    ("content", "key"),
    [
        ('{"board": 3}', "board"),
        ('{"board": {"design_settings": null}}', r"board\.design_settings"),
        ('{"board": {"design_settings": {"rules": []}}}', r"board\.design_settings\.rules"),
    ],
)
def test_a_level_that_is_no_object_is_refused_naming_file_and_key(tmp_path: Path, content: str, key: str) -> None:
    with pytest.raises(InputError, match=rf"b\.kicad_pro: {key}: "):
        board_silk_limits(_project(tmp_path, content))


def test_a_project_file_larger_than_the_cap_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="larger than"):
        board_silk_limits(_project(tmp_path, b" " * ((4 << 20) + 1)))


# The commands that place labels.

NO_ROUTER = KrtSettings(repository="")
R1_TURNED = MovesInput(moves=(PartMoveInput(reference="R1", rotate=90),))
COMMANDS: dict[str, Callable[[Path], object]] = {
    "place-labels": place_board_labels,
    "place-auto": lambda pcb: place_board_auto(
        pcb, request=PlaceRequest(order=OrderRequest(), fixed=(), seeds="0", jobs=1), settings=NO_ROUTER
    ),
    "apply-moves": lambda pcb: apply_board_moves(pcb, moves_request(R1_TURNED), settings=NO_ROUTER),
    "review-placement": lambda pcb: review_placement(pcb, ReviewRequest(roles_file=None), settings=NO_ROUTER),
    "apply-review": read_inputs,  # what `board apply-review` reads before it judges a trimmed list again
}


def _tight(tmp_path: Path, rules: str) -> Path:
    """One part whose outline leaves its label, 1.6 mm high, room for a height of 1.1 mm and not for 1.2 mm.

    That room is 1.66 mm all round: 0.1 mm to the courtyard (the relaxed limits; the strict ones leave no height the
    fab prints), the height and its 0.15 mm pen, and 0.3 mm to the edge.
    """
    pcb = _rules(tmp_path, rules)
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "kicad_skill_tests")\n'
        '  (gr_rect (start 0 0) (end 7.32 7.32) (layer "Edge.Cuts"))\n'
        '  (footprint "Lib:X" (layer "F.Cu") (at 3.66 3.66) (property "Reference" "R1" (at 0 0 0) (layer "F.SilkS")\n'
        "    (effects (font (size 1.6 1.6) (thickness 0.15))))\n"
        '    (attr smd) (fp_rect (start -2 -2) (end 2 2) (layer "F.CrtYd")))\n)\n',
        encoding="utf-8",
    )
    return pcb


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_that_places_labels_refuses_a_broken_rule_before_it_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))  # a refusal that comes too late starts no agent
    pcb = _tight(tmp_path, '{"min_text_height": "1.2"}')
    before = pcb.read_bytes()
    with pytest.raises(InputError, match=r"b\.kicad_pro: board\.design_settings\.rules\.min_text_height: "):
        COMMANDS[command](pcb)
    assert pcb.read_bytes() == before


def _shrunk_to(pcb: Path) -> float:
    label = read_board(pcb.read_text(encoding="utf-8")).footprints[0].reference_text
    assert label is not None
    return label.size[0]


def test_a_label_shrinks_to_the_height_the_project_allows_and_no_further(tmp_path: Path) -> None:
    fab = _tight(tmp_path, '{"min_text_height": 0.8}')
    assert place_board_labels(fab).answer.value == "yes"
    assert _shrunk_to(fab) == pytest.approx(1.1)
    asking = _tight(tmp_path, '{"min_text_height": 1.2}')
    outcome = place_board_labels(asking)
    assert isinstance(outcome.data, LabelsData)
    assert (outcome.answer.value, outcome.data.unchanged, _shrunk_to(asking)) == ("no", ["R1"], 1.6)


def test_the_labels_placed_after_moves_and_reviews_take_the_limits_they_are_given(tmp_path: Path) -> None:
    text = _tight(tmp_path, "{}").read_text(encoding="utf-8")
    judged = JudgedCalls(calls=(ChangeCall(moves=R1_TURNED.moves),), moved=("R1",), text=text)
    for limits, unchanged in ((FAB, []), (SilkLimits(min_height=1.2), ["R1"])):
        moved = place_moved_labels(text, ("R1",), limits=limits)
        reviewed = labelled_board(judged, routed=False, limits=limits)
        assert moved.labels is not None and reviewed.labels is not None
        assert (moved.labels.unchanged, reviewed.labels.unchanged) == (unchanged, unchanged)


def test_a_review_reads_the_limits_with_its_board(tmp_path: Path) -> None:
    assert read_inputs(_tight(tmp_path, '{"min_text_height": 1.2}')).silk == SilkLimits(min_height=1.2)
