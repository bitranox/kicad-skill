"""The shared runner of the LLM steps: one fenced agent run in a staged folder, its verdicts from the journal."""

from __future__ import annotations

import json
import os
import shutil
import sys
import sysconfig
import tempfile
import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.operations.llm_runner import (
    MAX_CALLS,
    PROPOSALS,
    RESULT_CHARS,
    TARGET_CHARS,
    AgentCallData,
    AgentRunData,
    AgentSettings,
    agent_ready,
    agent_workspace,
    ended_normally,
    read_journal,
    review_with_llm,
)
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE, Answer

if TYPE_CHECKING:
    from collections.abc import Mapping

ENVELOPE = {"ok": True, "command": "board area", "answer": "yes"}
RULE = "Bash(kicad-skill board area *)"
AREA = ("board area",)


def _call_events() -> list[str]:
    """A stream reporting two Bash calls: one that ran, one that failed, and a Write whose result never came."""
    uses = [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "kicad-skill board area b.kicad_pcb"}},
        {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "kicad-skill board drc b.kicad_pcb"}},
        {"type": "tool_use", "id": "t3", "name": "Write", "input": {"file_path": "proposals/m.json"}},
    ]
    results = [
        {"type": "tool_result", "tool_use_id": "t1", "is_error": False, "content": "{}"},
        {"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": "denied"},
    ]
    return [
        json.dumps({"type": "assistant", "message": {"content": uses}}),
        json.dumps({"type": "user", "message": {"content": results}}),
    ]


def _agent(
    tmp_path: Path,
    *,
    hang: int = 0,
    answer: str = "done",
    final: Mapping[str, object] | None = None,
    events: list[str] | None = None,
) -> tuple[str, ...]:
    """A stand-in agent: records where it ran, its argv and PATH, appends one envelope to the journal, answers.

    ``final`` replaces its result event, ``events`` the calls its stream reports.
    """
    seen = tmp_path / "seen.json"
    record = "{'cwd': os.getcwd(), 'argv': sys.argv[1:], 'path': os.environ['PATH']}"
    result = dict(final) if final else {"type": "result", "result": answer, "num_turns": 3, "total_cost_usd": 0.25}
    lines = [
        "import json, os, pathlib, sys, time",
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps({record}))",
        f"pathlib.Path(os.environ[{JOURNAL_VARIABLE!r}]).write_text({json.dumps(ENVELOPE)!r} + '\\n')",
        *(f"print({event!r})" for event in (_call_events() if events is None else events)),
        f"time.sleep({hang})",
        f"print({json.dumps(result)!r})",
    ]
    script = tmp_path / "agent.py"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (sys.executable, str(script))


def _journal(tmp_path: Path, lines: list[str]) -> Path:
    journal = tmp_path / "journal.jsonl"
    journal.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return journal


def test_the_journal_yields_each_envelope_line_of_the_commands_asked_for_in_order_and_skips_the_rest(
    tmp_path: Path,
) -> None:
    lines = ['{"command": "a"}', "not json", "[1, 2]", '{"answer": "yes"}', "", '{"command": "c", "answer": "yes"}']
    journal = _journal(tmp_path, [*lines, '{"command": "b", "answer": "no"}'])
    assert [(e.command, e.answer) for e in read_journal(journal, commands=("a", "b"))] == [
        ("a", None),
        ("b", Answer.NO),
    ]
    assert read_journal(journal, commands=()) == []


def test_an_envelope_whose_answer_is_neither_yes_nor_no_is_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    lines = [
        '{"command": "a", "answer": "maybe"}',
        '{"command": "a", "answer": "yes"}',
        '{"command": "a", "answer": 1}',
    ]
    journal = _journal(tmp_path, lines)
    assert [e.answer for e in read_journal(journal, commands=("a",))] == [Answer.YES]


def test_a_journal_line_cut_mid_character_is_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    journal = tmp_path / "journal.jsonl"
    journal.write_bytes(json.dumps(ENVELOPE).encode() + b'\n{"command": "board area", "answer": "\xc3')
    assert [e.command for e in read_journal(journal, commands=AREA)] == ["board area"]
    assert read_journal(tmp_path / "missing.jsonl", commands=AREA) == []


def test_an_envelope_holding_a_unicode_line_separator_is_read_back_whole(tmp_path: Path) -> None:
    # The writer leaves U+2028, U+2029 and U+0085 unescaped inside strings; only its newline ends an envelope.
    net = "N" + chr(0x2028) + "E" + chr(0x2029) + "T" + chr(0x0085)
    line = json.dumps({"command": "board area", "answer": "yes", "data": {"net": net}}, ensure_ascii=False)
    journal = tmp_path / "journal.jsonl"
    with journal.open("w", encoding="utf-8", newline="") as stream:
        stream.write(line + "\n" + json.dumps({"command": "board drc"}) + "\r\n" + line + "\r\n")
    envelopes = read_journal(journal, commands=("board area", "board drc"))
    assert [e.command for e in envelopes] == ["board area", "board drc", "board area"]
    assert envelopes[0].data == envelopes[2].data == {"net": net}


def _filler_journal(path: Path, *, fillers: int) -> Path:
    """``fillers`` envelopes of a command not asked for, each with 1 KB of data, and one asked for at each end."""
    filler = json.dumps({"command": "board area", "answer": "yes", "data": {"render": "x" * 1000}})
    kept = json.dumps({"command": "board apply-moves", "answer": "no", "data": {"kept": False}})
    with path.open("w", encoding="utf-8") as stream:
        stream.write(kept + "\n")
        for _ in range(fillers):
            stream.write(filler + "\n")
        stream.write(kept + "\n")
    return path


def _peak_bytes(journal: Path) -> int:
    tracemalloc.start()
    try:
        envelopes = read_journal(journal, commands=("board apply-moves",))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(envelopes) == 2
    return peak


def test_reading_the_journal_holds_the_envelopes_kept_not_the_file(tmp_path: Path) -> None:
    small = _peak_bytes(_filler_journal(tmp_path / "small.jsonl", fillers=500))
    large = _peak_bytes(_filler_journal(tmp_path / "large.jsonl", fillers=5000))
    # 500 and 5000 fillers are about 0.5 and 5 MB of journal; read whole, the peak grows tenfold with them.
    assert large < 2 * small, (small, large)
    assert large < 500_000, large


def _scripts_folder_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An interpreter whose folder holds no ``kicad-skill``, and a scripts folder that does: CI's Windows layout."""
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (tmp_path / "interpreter").mkdir()
    command = scripts / ("kicad-skill.exe" if os.name == "nt" else "kicad-skill")
    command.write_text("", encoding="utf-8")
    command.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "interpreter" / "python"))

    def scripts_path(*_args: object, **_kwargs: object) -> str:
        return str(scripts)

    monkeypatch.setattr(sysconfig, "get_path", scripts_path)
    return command


def test_the_kicad_skill_command_is_found_in_the_scripts_folder_when_not_beside_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = _scripts_folder_only(tmp_path, monkeypatch)
    agent_ready(AgentSettings(agent=("x",)))
    command.unlink()
    with pytest.raises(ToolMissingError, match="kicad-skill"):
        agent_ready(AgentSettings(agent=("x",)))


def test_the_agent_runs_in_the_workspace_with_the_kicad_skill_folder_first_on_path_and_its_journal_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "elsewhere")
    settings = AgentSettings(model="m1", agent=_agent(tmp_path))
    with agent_workspace() as workspace:
        expected = workspace.folder.resolve()
        assert (workspace.folder / PROPOSALS).is_dir()
        run = review_with_llm(workspace, prompt="look", allowed=(RULE,), settings=settings, commands=AREA)
        folders = (workspace.folder, workspace.journal.parent)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert Path(seen["cwd"]).resolve() == expected
    first, *rest = seen["path"].split(os.pathsep)
    assert shutil.which("kicad-skill", path=first) is not None
    assert rest == ["elsewhere"]
    assert "look" in seen["argv"]
    assert "m1" in seen["argv"]
    assert any(RULE in arg for arg in seen["argv"])
    assert [(e.command, e.answer) for e in run.envelopes] == [("board area", Answer.YES)]
    assert any("Edit(./proposals/**)" in arg for arg in seen["argv"])
    data = run.data
    assert (data.finished, data.timed_out, data.cost_usd, data.turns, data.result) == (True, False, 0.25, 3, "done")
    assert data.calls == [
        AgentCallData(tool="Bash", target="kicad-skill board area b.kicad_pcb", failed=False),
        AgentCallData(tool="Bash", target="kicad-skill board drc b.kicad_pcb", failed=True),
        AgentCallData(tool="Write", target="proposals/m.json", failed=None),
    ]
    assert not any(folder.exists() for folder in folders)


def test_the_run_keeps_only_the_envelopes_of_the_commands_the_step_asked_for(tmp_path: Path) -> None:
    settings = AgentSettings(agent=_agent(tmp_path))
    with agent_workspace() as workspace:
        run = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=("board drc",))
    assert run.envelopes == []
    assert len(run.data.calls) == 3


def test_the_agent_path_starts_with_the_scripts_folder_when_the_interpreter_folder_has_no_kicad_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AgentSettings(agent=_agent(tmp_path))
    command = _scripts_folder_only(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", os.pathsep.join(("first", "second")))
    with agent_workspace() as workspace:
        review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert seen["path"].split(os.pathsep) == [str(command.parent), "first", "second"]


def test_only_the_end_of_a_long_final_answer_is_kept(tmp_path: Path) -> None:
    answer = "a" * 500 + "b" * RESULT_CHARS
    settings = AgentSettings(agent=_agent(tmp_path, answer=answer))
    with agent_workspace() as workspace:
        run = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA)
    assert run.data.result == "b" * RESULT_CHARS


def _capped(tmp_path: Path, subtype: str) -> AgentRunData:
    """The run data of an agent whose result event has ``subtype``, run under a cap of 2.5 USD."""
    final = {"type": "result", "subtype": subtype, "is_error": True, "num_turns": 9, "total_cost_usd": 2.6}
    settings = AgentSettings(max_usd=2.5, agent=_agent(tmp_path, final=final))
    with agent_workspace() as workspace:
        return review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA).data


def test_a_run_stopped_at_its_cost_cap_says_so_with_the_cap_and_the_raw_subtype(tmp_path: Path) -> None:
    data = _capped(tmp_path, "error_max_budget_usd")
    assert (data.subtype, data.is_error, data.stopped_at_cap, data.max_usd) == ("error_max_budget_usd", True, True, 2.5)


def test_only_the_documented_budget_subtype_counts_as_a_stop_at_the_cap(tmp_path: Path) -> None:
    data = _capped(tmp_path, "error_max_turns")
    assert (data.subtype, data.stopped_at_cap, data.max_usd) == ("error_max_turns", False, 2.5)


def test_a_finished_run_records_its_cap_and_was_not_stopped_at_it(tmp_path: Path) -> None:
    settings = AgentSettings(max_usd=None, agent=_agent(tmp_path))
    with agent_workspace() as workspace:
        data = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA).data
    assert (data.subtype, data.is_error, data.stopped_at_cap, data.max_usd) == (None, False, False, None)


@pytest.mark.parametrize(
    ("subtype", "normal"),
    [(None, True), ("success", True), ("error_max_turns", False), ("error_during_execution", False)],
)
def test_a_finished_run_with_exit_code_0_ended_normally_only_with_no_subtype_or_success(
    subtype: str | None, *, normal: bool
) -> None:
    """Claude Code can write a result with an error subtype and no ``is_error``; only success counts as normal."""
    data = AgentRunData(
        finished=True,
        timed_out=False,
        returncode=0,
        cost_usd=0.1,
        turns=1,
        subtype=subtype,
        is_error=False,
        stopped_at_cap=False,
        max_usd=None,
        calls=[],
        calls_cut=0,
        denials=[],
        denials_cut=0,
        result="",
        log="",
    )
    assert ended_normally(data) is normal


def _many_calls(count: int, target: str) -> list[str]:
    """A stream of ``count`` Bash calls, each naming ``target`` and denied."""
    uses = [{"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": target}} for i in range(count)]
    return [json.dumps({"type": "assistant", "message": {"content": uses}})]


def test_the_calls_and_denials_kept_are_bounded_in_number_and_length_and_the_cut_ones_counted(tmp_path: Path) -> None:
    """However long a run, what is kept of it fits a report that can be read back (MAX_REPORT_BYTES)."""
    target = "k" * (TARGET_CHARS + 500)
    denials = [{"tool_name": "Bash", "tool_input": {"command": target}}] * (MAX_CALLS + 7)
    final = {"type": "result", "result": "x", "num_turns": 1, "total_cost_usd": 0.1, "permission_denials": denials}
    settings = AgentSettings(agent=_agent(tmp_path, final=final, events=_many_calls(MAX_CALLS + 7, target)))
    with agent_workspace() as workspace:
        data = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA).data
    assert (len(data.calls), data.calls_cut, len(data.denials), data.denials_cut) == (MAX_CALLS, 7, MAX_CALLS, 7)
    assert {len(call.target) for call in data.calls} == {TARGET_CHARS}
    assert {len(denial) for denial in data.denials} == {TARGET_CHARS}


def test_a_run_past_its_timeout_is_stopped_and_reported_as_timed_out(tmp_path: Path) -> None:
    settings = AgentSettings(timeout=2.0, agent=_agent(tmp_path, hang=30))
    with agent_workspace() as workspace:
        run = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA)
    assert run.data.timed_out
    assert not run.data.finished


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="chmod 0o500 on the temp folder does not stop removing what it holds on Windows or for root",
)
def test_a_workspace_folder_that_cannot_be_removed_stays_behind_and_leaving_the_block_raises_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Stands in for a Windows process the killed agent left holding its folder: the folders cannot be removed.
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    try:
        with agent_workspace() as workspace:
            (workspace.folder / "board.kicad_pcb").write_text("board", encoding="utf-8")
            workspace.journal.write_text(json.dumps(ENVELOPE) + "\n", encoding="utf-8")
            temp_root.chmod(0o500)
        left = sorted(entry.name for entry in temp_root.iterdir())
        assert left == sorted((workspace.folder.name, workspace.journal.parent.name))
    finally:
        temp_root.chmod(0o700)


def test_without_claude_on_path_a_run_is_refused_before_it_starts_unless_another_agent_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "elsewhere")
    with pytest.raises(ToolMissingError, match="claude"):
        agent_ready(AgentSettings())
    agent_ready(AgentSettings(agent=(sys.executable,)))
