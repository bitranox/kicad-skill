"""``board ground-vias``: what is refused before anything runs, and which result must not replace the board."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from test_pcb_ground_lattice import BOARD, drawn, zone
from test_pcb_ground_lattice import pad as part_pad
from test_pcb_ground_lattice_kicad import board_file

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import KicadCliError
from kicad_skill.adapters.operations.ground_vias import (
    GroundViasInput,
    GroundViasState,
    place_ground_vias,
    worse,
)
from kicad_skill.adapters.operations.results import RefusedData
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def no_kicad(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """KiCad cannot be started: a run that gets as far as asking it ends in another error than a refusal."""
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-kicad-cli"))


GROUND = drawn(part_pad(5, 20, 1.5, 1.5, net="GND"))
FRONT_ONLY = drawn(zone("GND", BOARD, layers='"F.Cu"'), pour=False)


def teardrop(net: str, layer: str) -> str:
    """A zone KiCad draws round the end of a track."""
    return zone(net, BOARD, layers=f'"{layer}"').replace("(zone ", "(zone (attr (teardrop (type padvia))) ", 1)


def refusal(tmp_path: Path, text: str, **request: Any) -> str:
    pcb = board_file(tmp_path, text)
    before = pcb.read_bytes()
    with pytest.raises(InputError) as caught:
        place_ground_vias(pcb, GroundViasInput.model_validate(request))
    assert pcb.read_bytes() == before
    return str(caught.value)


@pytest.mark.parametrize(
    ("text", "request_", "says"),
    [
        (GROUND.replace('"Edge.Cuts"', '"Dwgs.User"'), {}, "no closed outline"),
        (drawn(pour=False), {}, "no ground net with a pour"),
        (FRONT_ONLY, {}, "there is none of GND on B.Cu"),
        (drawn(zone("GND", BOARD, layers='"F.Cu"'), teardrop("GND", "B.Cu"), pour=False), {}, "none of GND on B.Cu"),
        (drawn(teardrop("GND", "F.Cu"), pour=False), {}, "no ground net with a pour"),
        (GROUND, {"nets": ["GNDX"]}, "the board has no net GNDX"),
        (drawn(part_pad(5, 5, 1, 1, net="GNDA")), {"nets": ["GND", "GNDA"]}, "GNDA on F.Cu, GNDA on B.Cu"),
        (GROUND, {"holes": ["H9"]}, "no part with a hole for a screw (2 mm or more): H9"),
        (GROUND, {"spacing": 1.0}, "the spacing is at least 1.1 mm"),
        (GROUND, {"via": "0.6"}, "the via is SIZE/DRILL in mm"),
        (GROUND, {"via": "0.3/0.6"}, "drill"),
        (GROUND, {"remove": True, "spacing": 3.0}, "leave out spacing"),
        (GROUND, {"remove": True, "rings": False, "holes": ["H1"]}, "leave out no rings, hole"),
        (GROUND, {"rings": False, "holes": ["H1"]}, "no rings are asked for"),
    ],
    ids=[
        *(
            "outline",
            "no pour",
            "one side",
            "teardrop for a side",
            "teardrop alone",
            "unknown net",
            "ground without pour",
            "unknown hole",
            "spacing",
        ),
        *("via form", "via drill", "remove spacing", "remove rings", "hole without rings"),
    ],
)
def test_what_cannot_be_done_is_refused_before_kicad_runs(
    tmp_path: Path, text: str, request_: dict[str, Any], says: str
) -> None:
    assert says in refusal(tmp_path, text, **request_)


def test_a_board_with_a_broken_block_group_is_refused_before_kicad_runs(tmp_path: Path) -> None:
    block = render_group(BoardGroup("block:mcu", "00000000-0000-4000-8000-000000000021", ("gone",)))
    assert "broken block groups: " in refusal(tmp_path, drawn(part_pad(5, 20, 1.5, 1.5, net="GND"), block))


def test_a_ground_with_a_teardrop_and_no_pour_does_not_stop_the_others(tmp_path: Path) -> None:
    text = drawn(part_pad(5, 20, 1.5, 1.5, net="GND"), teardrop("GNDA", "F.Cu"))
    with pytest.raises(KicadCliError):  # it gets as far as KiCad
        place_ground_vias(board_file(tmp_path, text), GroundViasInput(spacing=1.1, via="0.6/0.3"))


def test_a_via_below_the_boards_minimum_is_refused_with_the_rule(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, GROUND)
    project = pcb.with_suffix(".kicad_pro")
    held = json.loads(project.read_text(encoding="utf-8"))
    held["board"]["design_settings"]["rules"]["min_via_diameter"] = 0.5
    project.write_text(json.dumps(held), encoding="utf-8")
    with pytest.raises(InputError, match=r"the via 0\.4/0\.2 is smaller than the board's rules allow"):
        place_ground_vias(pcb, GroundViasInput(via="0.4/0.2"))


def test_control_a_board_nothing_is_wrong_with_gets_as_far_as_kicad(tmp_path: Path) -> None:
    with pytest.raises(KicadCliError):
        place_ground_vias(board_file(tmp_path, GROUND), GroundViasInput(spacing=1.1, via="0.6/0.3"))


def test_a_board_open_in_kicad_is_refused_before_kicad_runs(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, GROUND)
    (tmp_path / f"~{pcb.name}.lck").write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    outcome = place_ground_vias(pcb, force=True)
    assert outcome.answer.value == "no"
    assert isinstance(outcome.data, RefusedData)


@pytest.mark.parametrize("held", [{"spacing": float("nan")}, {"spacing": 0}, {"nets": [""]}, {"step": 1}])
def test_a_request_outside_its_model_is_refused(held: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        GroundViasInput.model_validate(held)


# --- the judgement


def state(
    *, unconnected: int = 0, errors: int = 0, near: int = 0, starved: tuple[str, ...] = (), splits: int = 0
) -> GroundViasState:
    summary = DrcSummary(unconnected=unconnected, errors=errors, warnings=0, errors_by_type={"clearance": errors})
    return GroundViasState(drc=summary, hole_to_hole=near, starved=list(starved), pour_splits={"GND": splits})


@pytest.mark.parametrize(
    ("after", "says"),
    [
        (state(unconnected=3, errors=2, near=2, splits=2), "3 unconnected items, the board had 2"),
        (state(unconnected=2, errors=3, near=2, splits=2), "3 clearance errors, the board had 2"),
        (state(unconnected=2, errors=2, near=3, splits=2), "3 holes too near each other, the board had 2"),
        (state(unconnected=2, errors=2, near=2, splits=3), "3 splits in the pour of GND, the board had 2"),
    ],
    ids=["unconnected", "errors", "holes", "pour"],
)
def test_one_thing_worse_is_enough_and_is_named_alone(after: GroundViasState, says: str) -> None:
    assert worse(state(unconnected=2, errors=2, near=2, splits=2), after) == f"the new vias leave {says}"


def rated(**errors: int) -> GroundViasState:
    """A board with these errors, its holes too near each other counted as KiCad reports them."""
    summary = DrcSummary(unconnected=0, errors=sum(errors.values()), warnings=0, errors_by_type=errors)
    return GroundViasState(drc=summary, hole_to_hole=errors.get("hole_to_hole", 0), starved=[], pour_splits={})


def test_fewer_errors_of_one_type_make_up_for_none_of_another() -> None:
    says = "the new vias leave 1 shorting_items errors, the board had 0"
    assert worse(rated(clearance=5), rated(clearance=1, shorting_items=1)) == says
    assert worse(rated(clearance=5, shorting_items=1), rated(clearance=1, shorting_items=1)) == ""


def test_holes_too_near_each_other_rated_as_errors_are_told_once() -> None:
    says = "the new vias leave 2 holes too near each other, the board had 0"
    assert worse(rated(), rated(hole_to_hole=2)) == says


def test_a_board_as_good_or_better_may_be_written_and_a_thinner_relief_alone_is_no_reason() -> None:
    before = state(unconnected=2, errors=2, near=2, splits=2)
    assert worse(before, before) == ""
    assert worse(before, state(starved=("U1.1",))) == ""


# --- the command line


def test_the_command_line_hands_every_option_on(tmp_path: Path) -> None:
    pcb = str(board_file(tmp_path, GROUND))

    def said(*options: str) -> str:
        result = CliRunner().invoke(cli, ["board", "ground-vias", pcb, *options, "--json-bare"], obj=build_testing)
        assert result.exit_code == 2
        return json.loads(result.stdout)["message"]

    assert "no net GNDX, GNDY" in said("--net", "GNDX", "--net", "GNDY")
    assert "at least 1.1 mm" in said("--spacing", "1")
    assert "SIZE/DRILL" in said("--via", "0.6")
    assert "H8, H9" in said("--hole", "H8", "--hole", "H9")
    assert "no rings are asked for" in said("--no-rings", "--hole", "H9")
    assert "leave out spacing" in said("--remove", "--spacing", "3")


def test_a_number_the_request_does_not_take_is_an_input_error_on_the_command_line(tmp_path: Path) -> None:
    args = ["board", "ground-vias", str(board_file(tmp_path, GROUND)), "--spacing", "-1", "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["type"] == "InputError"
