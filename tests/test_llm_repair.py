"""place-auto's LLM repair step: the brief, the agent's fence, and its writing calls read back.

What the step keeps or refuses on a real board is in ``test_llm_repair_kicad.py``.
"""

from __future__ import annotations

import json

from kicad_skill.adapters.claude_code.headless import AgentCall
from kicad_skill.adapters.operations.llm_repair import agent_rules, repair_brief, writing_calls


def test_the_brief_names_the_copy_the_roles_the_rules_the_budget_and_where_proposals_go() -> None:
    brief = repair_brief("b.kicad_pcb", roles="roles.toml", rules="pcb-placement.md")
    for part in ("`b.kicad_pcb`", "--roles roles.toml", "`pcb-placement.md`", "at most 6", "`proposals/`"):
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
        "Edit(./proposals/**)",
    )


def _score(unconnected: int, cost: float) -> dict[str, object]:
    return {"unconnected": unconnected, "drc_errors": 0, "ground_necked": [], "cost": cost}


def _envelope(*, kept: bool, after: dict[str, object] | None) -> str:
    data = {"before": _score(2, 100.0), "after": after, "kept": kept}
    return json.dumps({"ok": True, "command": "board apply-moves", "answer": "yes" if kept else "no", "data": data})


def test_every_writing_call_is_read_back_with_its_verdict_and_reading_calls_are_not() -> None:
    calls = (
        AgentCall("Bash", "kicad-skill board problems b.kicad_pcb --json", failed=False, output="{}"),
        AgentCall("Write", "/w/proposals/m.json", failed=False, output="File created"),
        AgentCall(
            "Bash",
            "kicad-skill board apply-moves b.kicad_pcb --moves proposals/m.json --json",
            failed=False,
            output=_envelope(kept=True, after=_score(1, 104.0)),
        ),
        AgentCall(
            "Bash",
            "kicad-skill board steer-routes b.kicad_pcb --steer proposals/s.json --json",
            failed=True,
            output="Error: no such option",
        ),
        AgentCall(
            "Bash",
            "kicad-skill board draw-routes b.kicad_pcb --routes proposals/r.json --json",
            failed=False,
            output=_envelope(kept=False, after=None),
        ),
    )
    writes = writing_calls(calls)
    assert [(w.command.split()[2], w.answer, w.kept) for w in writes] == [
        ("apply-moves", "yes", True),
        ("steer-routes", None, False),
        ("draw-routes", "no", False),
    ]
    assert writes[0].before is not None
    assert writes[0].after is not None
    assert (writes[0].before.unconnected, writes[0].after.unconnected) == (2, 1)
    assert (writes[1].before, writes[1].after, writes[2].after) == (None, None, None)
