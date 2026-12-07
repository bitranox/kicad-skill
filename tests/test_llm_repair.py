"""place-auto's LLM repair step: the brief, the agent's fence, and its writing calls read back.

What the step keeps or refuses on a real board is in ``test_llm_repair_kicad.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from toml_files import read_toml

from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_repair import (
    LlmSettings,
    agent_rules,
    journal_writes,
    llm_settings,
    repair_brief,
)


def test_the_brief_names_the_copy_the_roles_the_rules_the_budget_and_where_proposals_go() -> None:
    brief = repair_brief("b.kicad_pcb", roles="roles.toml", rules="pcb-placement.md")
    for part in (
        "`b.kicad_pcb`",
        "--roles roles.toml",
        "`pcb-placement.md`",
        "at most 6",
        "`proposals/`",
        "current folder",
    ):
        assert part in brief, part
    assert "kicad-skill board problems b.kicad_pcb --roles roles.toml --json" in brief


def test_without_a_roles_file_the_brief_names_none() -> None:
    brief = repair_brief("b.kicad_pcb", roles=None, rules="pcb-placement.md")
    assert "--roles" not in brief
    assert "ROLES" not in brief
    assert "kicad-skill board problems b.kicad_pcb --json" in brief


def test_the_agent_may_run_only_the_six_board_commands_and_write_only_proposals() -> None:
    assert agent_rules() == (
        "Bash(kicad-skill board problems *)",
        "Bash(kicad-skill board area *)",
        "Bash(kicad-skill board nearest-fit *)",
        "Bash(kicad-skill board apply-moves *)",
        "Bash(kicad-skill board draw-routes *)",
        "Bash(kicad-skill board steer-routes *)",
        "Bash(kicad-skill --help)",
        "Bash(kicad-skill board --help)",
        "Edit(./proposals/**)",
    )


def _score(unconnected: int, cost: float) -> dict[str, object]:
    return {"unconnected": unconnected, "drc_errors": 0, "ground_necked": [], "cost": cost}


def _envelope(command: str, *, kept: bool, after: dict[str, object] | None) -> dict[str, object]:
    data = {"before": _score(2, 100.0), "after": after, "kept": kept}
    return {"ok": True, "command": command, "answer": "yes" if kept else "no", "data": data, "skipped": []}


def test_each_writing_command_is_read_from_the_journal_with_its_verdict_and_reading_commands_are_not() -> None:
    error = {"type": "InputError", "message": "steer file s.json does not exist"}
    refused: dict[str, object] = {"ok": False, "command": "board steer-routes", "answer": None, "error": error}
    lines: list[dict[str, object]] = [
        {"ok": True, "command": "board problems", "answer": "no", "data": {"errors": 1}, "skipped": []},
        _envelope("board apply-moves", kept=True, after=_score(1, 104.0)),
        refused,
        _envelope("board draw-routes", kept=False, after=None),
    ]
    journal = "\n".join(json.dumps(line) for line in lines) + "\nnot json\n"
    writes = journal_writes(journal)
    assert [(w.command, w.answer, w.kept) for w in writes] == [
        ("board apply-moves", "yes", True),
        ("board steer-routes", None, False),
        ("board draw-routes", "no", False),
    ]
    assert writes[0].before is not None
    assert writes[0].after is not None
    assert (writes[0].before.unconnected, writes[0].after.unconnected) == (2, 1)
    assert writes[1].error == "InputError: steer file s.json does not exist"
    assert (writes[1].before, writes[1].after, writes[2].after, writes[0].error) == (None, None, None, "")


def test_the_brief_says_the_rules_page_is_in_the_agents_own_folder_not_in_a_plugin_to_look_for() -> None:
    brief = repair_brief("b.kicad_pcb", roles=None, rules="pcb-placement.md")
    assert "plugin" not in brief, "a real agent went looking for the page in its plugin folders and was denied"
    assert "blocked" in brief


def test_the_llm_repair_settings_take_their_defaults_and_refuse_unknown_keys_and_bad_caps() -> None:
    assert llm_settings(None) == LlmSettings() == llm_settings({})
    assert llm_settings({"max_usd": 2}).max_usd == 2.0
    for section, problem in (
        ({"max_usd": 0}, r"llm_repair\.max_usd: Input should be greater than 0"),
        ({"max_usd": 1001}, r"llm_repair\.max_usd"),
        ({"maxusd": 3}, r"llm_repair\.maxusd: Extra inputs are not permitted"),
        ("10", r"llm_repair: expected a table"),
    ):
        with pytest.raises(InputError, match=problem):
            llm_settings(section)


def test_the_shipped_llm_repair_section_holds_the_settings_defaults() -> None:
    shipped = Path(__file__).parents[1] / "src/kicad_skill/adapters/config/defaultconfig.d/55-llm-repair.toml"
    assert llm_settings(read_toml(shipped)["llm_repair"]) == LlmSettings()
    assert LlmSettings().max_usd == 10.0
