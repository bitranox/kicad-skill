"""Which jobs of a KiCad jobset write the board or run commands, read before it runs."""

from __future__ import annotations

import json

import pytest

from kicad_skill.domain.jobset import JobsetError, jobset_effects


def _jobset(*jobs: dict[str, object]) -> str:
    return json.dumps({"jobs": list(jobs), "outputs": [], "meta": {"version": 1}})


def test_a_drc_job_that_saves_the_board_is_found() -> None:
    effects = jobset_effects(_jobset({"type": "pcb_drc", "settings": {"refill_zones": True, "save_board": True}}))
    assert effects.saves_board
    assert not effects.runs_commands


@pytest.mark.parametrize("settings", [{}, {"save_board": False}, {"save_board": "true"}, {"save_board": 1}])
def test_a_drc_job_that_does_not_say_save_board_true_saves_nothing(settings: dict[str, object]) -> None:
    assert not jobset_effects(_jobset({"type": "pcb_drc", "settings": settings})).saves_board


def test_save_board_on_another_job_type_saves_nothing() -> None:
    assert not jobset_effects(_jobset({"type": "pcb_export_gerbers", "settings": {"save_board": True}})).saves_board


def test_a_command_job_is_reported_and_job_types_keep_their_order() -> None:
    effects = jobset_effects(_jobset({"type": "pcb_export_pos"}, {"type": "special_execute", "settings": {}}))
    assert effects.runs_commands
    assert effects.job_types == ("pcb_export_pos", "special_execute")


@pytest.mark.parametrize("text", ["", "[]", '{"jobs": {}}', '{"jobs": [{"settings": {}}]}'])
def test_text_that_is_not_a_jobset_is_refused(text: str) -> None:
    with pytest.raises(JobsetError, match="not a KiCad jobset"):
        jobset_effects(text)
