"""The shared runner of the LLM steps: one fenced agent run in a staged folder, its verdicts from the journal."""

from __future__ import annotations

import json
import os
import shutil
import sys
import sysconfig
import tempfile
from pathlib import Path

import pytest

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.operations.llm_runner import (
    PROPOSALS,
    RESULT_CHARS,
    AgentSettings,
    agent_ready,
    agent_workspace,
    journal_envelopes,
    read_journal,
    review_with_llm,
)
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE

ENVELOPE = {"ok": True, "command": "board area", "answer": "yes"}
RULE = "Bash(kicad-skill board area *)"


def _agent(tmp_path: Path, *, hang: int = 0, answer: str = "done") -> tuple[str, ...]:
    """A stand-in agent: records where it ran, its argv and PATH, appends one envelope to the journal, answers."""
    seen = tmp_path / "seen.json"
    record = "{'cwd': os.getcwd(), 'argv': sys.argv[1:], 'path': os.environ['PATH']}"
    result = {"type": "result", "result": answer, "num_turns": 3, "total_cost_usd": 0.25}
    lines = [
        "import json, os, pathlib, sys, time",
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps({record}))",
        f"pathlib.Path(os.environ[{JOURNAL_VARIABLE!r}]).write_text({json.dumps(ENVELOPE)!r} + '\\n')",
        f"time.sleep({hang})",
        f"print({json.dumps(result)!r})",
    ]
    script = tmp_path / "agent.py"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (sys.executable, str(script))


def test_the_journal_yields_each_envelope_line_in_order_and_skips_the_rest() -> None:
    text = '{"command": "a"}\nnot json\n[1, 2]\n{"answer": "yes"}\n\n{"command": "b", "answer": "no"}\n'
    assert [(e.command, e.answer) for e in journal_envelopes(text)] == [("a", None), ("b", "no")]


def test_a_journal_line_cut_mid_character_is_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    journal = tmp_path / "journal.jsonl"
    journal.write_bytes(json.dumps(ENVELOPE).encode() + b'\n{"command": "board area", "answer": "\xc3')
    assert [e.command for e in read_journal(journal)] == ["board area"]
    assert read_journal(tmp_path / "missing.jsonl") == []


def test_an_envelope_holding_a_unicode_line_separator_is_read_back_whole(tmp_path: Path) -> None:
    # The writer leaves U+2028, U+2029 and U+0085 unescaped inside strings; only its newline ends an envelope.
    net = "N" + chr(0x2028) + "E" + chr(0x2029) + "T" + chr(0x0085)
    line = json.dumps({"command": "board area", "answer": "yes", "data": {"net": net}}, ensure_ascii=False)
    journal = tmp_path / "journal.jsonl"
    with journal.open("w", encoding="utf-8") as stream:
        stream.write(line + "\n" + json.dumps({"command": "board drc"}) + "\n")
    envelopes = read_journal(journal)
    assert [e.command for e in envelopes] == ["board area", "board drc"]
    assert envelopes[0].data == {"net": net}
    assert [e.command for e in journal_envelopes(line + "\r\n" + line)] == ["board area", "board area"]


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
        run, envelopes = review_with_llm(workspace, prompt="look", allowed=(RULE,), settings=settings)
        folders = (workspace.folder, workspace.journal.parent)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert Path(seen["cwd"]).resolve() == expected
    first, *rest = seen["path"].split(os.pathsep)
    assert shutil.which("kicad-skill", path=first) is not None
    assert rest == ["elsewhere"]
    assert "look" in seen["argv"]
    assert "m1" in seen["argv"]
    assert any(RULE in arg for arg in seen["argv"])
    assert [(e.command, e.answer) for e in envelopes] == [("board area", "yes")]
    assert any("Edit(./proposals/**)" in arg for arg in seen["argv"])
    assert (run.finished, run.timed_out, run.cost_usd, run.turns, run.result) == (True, False, 0.25, 3, "done")
    assert not any(folder.exists() for folder in folders)


def test_the_agent_path_starts_with_the_scripts_folder_when_the_interpreter_folder_has_no_kicad_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AgentSettings(agent=_agent(tmp_path))
    command = _scripts_folder_only(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", os.pathsep.join(("first", "second")))
    with agent_workspace() as workspace:
        review_with_llm(workspace, prompt="look", allowed=(), settings=settings)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert seen["path"].split(os.pathsep) == [str(command.parent), "first", "second"]


def test_only_the_end_of_a_long_final_answer_is_kept(tmp_path: Path) -> None:
    answer = "a" * 500 + "b" * RESULT_CHARS
    settings = AgentSettings(agent=_agent(tmp_path, answer=answer))
    with agent_workspace() as workspace:
        run, _ = review_with_llm(workspace, prompt="look", allowed=(), settings=settings)
    assert run.result == "b" * RESULT_CHARS


def test_a_run_past_its_timeout_is_stopped_and_reported_as_timed_out(tmp_path: Path) -> None:
    settings = AgentSettings(timeout=2.0, agent=_agent(tmp_path, hang=30))
    with agent_workspace() as workspace:
        run, _ = review_with_llm(workspace, prompt="look", allowed=(), settings=settings)
    assert run.timed_out
    assert not run.finished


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
