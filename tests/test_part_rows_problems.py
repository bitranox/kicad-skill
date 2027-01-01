"""The committed problems for the row engine are the generator's, on every system and Python version."""

from __future__ import annotations

import pytest
from make_part_rows_problems import BOARDS, FOLDER, problem


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", BOARDS)
def test_a_committed_problem_is_what_the_generator_gives(name: str) -> None:
    assert (FOLDER / f"{name}.json").read_text(encoding="utf-8") == problem(name)


@pytest.mark.os_agnostic
def test_the_folder_holds_the_invented_problems_and_their_answers_only() -> None:
    assert {file.name for file in FOLDER.iterdir()} == {
        f"{name}{end}" for name in BOARDS for end in (".json", ".answer.json")
    }
