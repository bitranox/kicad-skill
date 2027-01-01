"""place-auto's LLM repair step: the brief, the agent's fence, and its writing calls read back.

What the step keeps or refuses on a real board is in ``test_llm_repair_kicad.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from brief_helpers import board_arguments

from kicad_skill.adapters.operations.llm_repair import (
    WRITING_COMMANDS,
    LlmRepairRequest,
    LlmWriteData,
    agent_rules,
    repair_brief,
)
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT, AgentSettings, read_journal
from kicad_skill.adapters.operations.results import Answer


def test_the_brief_names_the_copy_the_roles_the_rules_the_budget_and_where_proposals_go() -> None:
    brief = repair_brief("b.kicad_pcb", roles="roles.toml", netlist=None, rules="pcb-placement.md")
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


@pytest.mark.parametrize("name", ["my board.kicad_pcb", "it's; rm x.kicad_pcb", "-x.kicad_pcb"])
def test_each_command_of_the_brief_gives_the_boards_file_name_back_as_one_argument(name: str) -> None:
    brief = repair_brief(name, roles=None, netlist=None, rules="r.md")
    assert board_arguments(brief) == {verb: Path(name) for verb in ("problems", "area")}


def test_without_a_roles_file_the_brief_names_none() -> None:
    brief = repair_brief("b.kicad_pcb", roles=None, netlist=None, rules="pcb-placement.md")
    assert "--roles" not in brief
    assert "ROLES" not in brief
    assert "kicad-skill board problems b.kicad_pcb --json" in brief


def test_the_netlist_goes_to_every_board_command_that_reads_one_and_to_no_other() -> None:
    """problems, area and apply-moves derive roles and take --netlist; draw-routes and steer-routes would refuse it."""
    brief = repair_brief("b.kicad_pcb", roles="roles.toml", netlist="board.net", rules="pcb-placement.md")
    both = "--roles roles.toml --netlist board.net"
    assert "its roles file `roles.toml` and its netlist `board.net`" in brief
    assert f"kicad-skill board problems b.kicad_pcb {both} --json" in brief
    assert f"kicad-skill board area b.kicad_pcb --x X --y Y {both} --render PNG --json" in brief
    assert f"`kicad-skill board apply-moves` (with {both} --json)" in brief
    assert (
        "`kicad-skill board draw-routes` or `kicad-skill board steer-routes` (each with --roles roles.toml --json)"
        in brief
    )
    assert brief.count("--netlist") == 3


def test_the_agent_may_run_only_the_six_board_commands_and_write_only_proposals() -> None:
    assert agent_rules() == (
        "Bash(kicad-skill board problems *)",
        "Bash(kicad-skill board area *)",
        "Bash(kicad-skill board nearest-fit *)",
        "Bash(kicad-skill board apply-moves *)",
        "Bash(kicad-skill board draw-routes *)",
        "Bash(kicad-skill board steer-routes *)",
        "Bash(kicad-skill board --help)",
        "Bash(kicad-skill --help)",
        "Edit(./proposals/**)",
    )


def _score(unconnected: int, cost: float) -> dict[str, object]:
    return {"unconnected": unconnected, "drc_errors": 0, "ground_necked": [], "cost": cost}


def _envelope(command: str, *, kept: bool, after: dict[str, object] | None) -> dict[str, object]:
    data = {"before": _score(2, 100.0), "after": after, "kept": kept}
    return {"ok": True, "command": command, "answer": "yes" if kept else "no", "data": data, "skipped": []}


def test_each_writing_command_is_read_from_the_journal_with_its_verdict_and_reading_commands_are_not(
    tmp_path: Path,
) -> None:
    error = {"type": "InputError", "message": "steer file s.json does not exist"}
    refused: dict[str, object] = {"ok": False, "command": "board steer-routes", "answer": None, "error": error}
    lines: list[dict[str, object]] = [
        {"ok": True, "command": "board problems", "answer": "no", "data": {"errors": 1}, "skipped": []},
        _envelope("board apply-moves", kept=True, after=_score(1, 104.0)),
        refused,
        _envelope("board draw-routes", kept=False, after=None),
    ]
    journal = tmp_path / "journal.jsonl"
    journal.write_text("\n".join(json.dumps(line) for line in lines) + "\nnot json\n", encoding="utf-8")
    writes = [LlmWriteData.from_envelope(e) for e in read_journal(journal, commands=WRITING_COMMANDS)]
    assert [(w.command, w.answer, w.kept) for w in writes] == [
        ("board apply-moves", Answer.YES, True),
        ("board steer-routes", None, False),
        ("board draw-routes", Answer.NO, False),
    ]
    assert writes[0].before is not None
    assert writes[0].after is not None
    assert (writes[0].before.unconnected, writes[0].after.unconnected) == (2, 1)
    assert writes[1].error == "InputError: steer file s.json does not exist"
    assert (writes[1].before, writes[1].after, writes[2].after, writes[0].error) == (None, None, None, "")


def test_the_brief_says_the_rules_page_is_in_the_agents_own_folder_not_in_a_plugin_to_look_for() -> None:
    brief = repair_brief("b.kicad_pcb", roles=None, netlist=None, rules="pcb-placement.md")
    assert "plugin" not in brief, "a real agent went looking for the page in its plugin folders and was denied"
    assert "blocked" in brief


def test_a_repair_request_carries_the_runners_settings_with_their_defaults() -> None:
    request = LlmRepairRequest(roles_file=None)
    assert request.settings == AgentSettings()
    assert (request.settings.model, request.settings.max_usd, request.settings.timeout) == ("opus", 10.0, AGENT_TIMEOUT)
