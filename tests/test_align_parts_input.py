"""What ``board align-parts`` takes: the range of each number, told with its option and its field."""

from __future__ import annotations

import math
import os

import pytest

from kicad_skill.adapters.input_files import InputError, validated
from kicad_skill.adapters.operations.place_guard import refuse_block_groups
from kicad_skill.adapters.operations.redraw_tracks import RedrawInput
from kicad_skill.adapters.operations.routing_inputs import AlignPartsInput, usual_jobs

_CORES = os.cpu_count() or 1
_BLOCK = (
    '(kicad_pcb (version 20260206) (footprint "L:R" (layer "F.Cu") (uuid "f1") (at 5 5)'
    ' (property "Reference" "R1" (at 0 0))) (group "block:mcu" (uuid "g1") (members "f1")))'
)


def _refused(**asked: object) -> str:
    with pytest.raises(InputError) as caught:
        validated(AlignPartsInput, asked, source="the options")
    return str(caught.value)


def test_the_defaults_are_the_settled_ones() -> None:
    asked = AlignPartsInput()
    assert (asked.plug_room, asked.row_gap, asked.keep_start) == (None, 0.5, 0.6)
    assert (asked.seeds, asked.finish_at_most, asked.place_only) == (12, 4, False)
    assert asked.jobs == min(4, _CORES)


@pytest.mark.parametrize(("cores", "jobs"), [(None, 1), (1, 1), (2, 2), (4, 4), (32, 4)])
def test_the_usual_jobs_are_four_or_as_many_as_there_are_cores(cores: int | None, jobs: int) -> None:
    assert usual_jobs(cores) == jobs


@pytest.mark.parametrize(
    ("field", "least", "most", "option"),
    [
        ("seeds", 1, 64, "--seeds (MCP request.seeds)"),
        ("jobs", 1, _CORES, "--jobs (MCP request.jobs)"),
        ("finish_at_most", 1, 12, "--finish-at-most (MCP request.finish_at_most)"),
        ("plug_room", 0, 10, "--plug-room (MCP request.plug_room)"),
        ("row_gap", 0, 10, "--row-gap (MCP request.row_gap)"),
        ("keep_start", 0, 100, "--keep-start (MCP request.keep_start)"),
    ],
)
class TestEachNumber:
    def test_takes_both_ends_of_its_range(self, field: str, least: int, most: int, option: str) -> None:
        for value in (least, most):
            assert getattr(AlignPartsInput.model_validate({field: value}), field) == value, option

    @pytest.mark.parametrize("beyond", [-1, 1])
    def test_refuses_what_is_past_an_end_and_names_the_range(
        self, field: str, least: int, most: int, option: str, beyond: int
    ) -> None:
        told = _refused(**{field: least - 1 if beyond < 0 else most + 1})
        assert f"{option} takes" in told
        assert f"from {least} to {most}" in told

    @pytest.mark.parametrize("wrong", [math.nan, math.inf, "many"])
    def test_refuses_what_is_no_number(self, field: str, least: int, most: int, option: str, wrong: object) -> None:
        assert f"{option} takes" in _refused(**{field: wrong}), (least, most)


@pytest.mark.parametrize(
    ("field", "option"),
    [
        ("seeds", "--seeds"),
        ("jobs", "--jobs"),
        ("finish_at_most", "--finish-at-most"),
        ("row_gap", "--row-gap"),
        ("keep_start", "--keep-start"),
    ],
)
def test_no_number_at_all_is_refused_where_nothing_else_would_hold(field: str, option: str) -> None:
    assert f"{option} (MCP request.{field}) takes" in _refused(**{field: None})


def test_no_plug_room_means_the_room_of_each_type_said_or_left_out() -> None:
    said, left_out = AlignPartsInput.model_validate({"plug_room": None}), AlignPartsInput.model_validate({})
    assert (said.plug_room, left_out.plug_room) == (None, None)


def test_a_reference_may_not_be_empty_and_a_row_takes_no_more_than_may_move() -> None:
    assert "fixed.0" in _refused(fixed=("",))
    assert "rows.0" in _refused(rows=(tuple(f"R{n}" for n in range(257)),))


def test_a_field_nobody_reads_is_refused() -> None:
    assert "seed" in _refused(seed=3)


def test_the_redraws_messages_stay_as_they_were() -> None:
    with pytest.raises(InputError, match=r"--via-price \(MCP request.via_price\) takes a number of mm from 0 to 1000"):
        validated(RedrawInput, {"via_price": -1}, source="the options")


class TestTheGuardAgainstRoutedBlocks:
    def test_says_what_place_auto_does_unless_told_otherwise(self) -> None:
        with pytest.raises(InputError, match="place-auto places every part anew, and a block's tracks would stay"):
            refuse_block_groups(_BLOCK)

    def test_says_what_another_command_does(self) -> None:
        with pytest.raises(InputError) as caught:
            refuse_block_groups(_BLOCK, does="align-parts moves the parts")
        told = str(caught.value)
        assert "routed blocks mcu; align-parts moves the parts: route-blocks --remove mcu" in told
        assert "place-auto" not in told


@pytest.mark.parametrize(
    ("row", "wrong"),
    [
        (("R1", "", "R2"), "number 2 has no name"),
        (("R1", " "), "number 2 has no name"),
        (("",), "it names no part"),
        ((), "it names no part"),
        (("R1",), "it names one part only"),
    ],
)
def test_a_row_that_is_none_is_refused_with_the_option_and_what_is_wrong(row: tuple[str, ...], wrong: str) -> None:
    told = _refused(rows=(("R3", "R4"), row))
    assert f"--row (MCP request.rows) takes two parts or more, as R1,R2,R3: {wrong}" in told
