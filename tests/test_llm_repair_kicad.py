"""place-auto's LLM repair step on real KiCad DRC: what is kept, what is refused, when the agent starts at all.

The agent is a stand-in script started through this interpreter: it does to the board copy what a real agent's
kicad-skill calls would (or what the fence keeps a real agent from doing), so the step's judging is the real one.
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, ring_board

from kicad_skill.adapters.operations.llm_repair import GivenBoard, LlmRepairRequest, agent_rules, repair_with_llm
from kicad_skill.adapters.operations.llm_runner import AgentCallData, AgentRunError, AgentSettings
from kicad_skill.adapters.operations.place_auto import llm_step, repair_failure
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.llm_repair import LlmRepairData

pytestmark = needs_cli_and_footprints

# R1 (10, 10), R2 (25, 22), R3 (10, 34), R4 (40, 40); pad 2 sits 10.16 mm right of pad 1. Net S joins R2.2 to R4.1
# and has no track, so DRC lists one unconnected item; every other net has one pad.
NETS = {
    ("R1", "1"): "A",
    ("R1", "2"): "B",
    ("R2", "1"): "C",
    ("R2", "2"): "S",
    ("R3", "1"): "D",
    ("R3", "2"): "E",
    ("R4", "1"): "S",
    ("R4", "2"): "F",
}
TRACK = '\t(segment (start 35.16 22) (end 40 40) (width 0.25) (layer "F.Cu") (net "S"))\n'


def _with_track(text: str) -> str:
    """``text`` with net S routed: one straight track from R2.2 to R4.1."""
    head, tail = text.rsplit(")", 1)
    return f"{head}{TRACK}){tail}"


def _stand_in(tmp_path: Path, *, writes: str | None, hang: bool = False) -> tuple[str, ...]:
    """An agent that records its argv, then puts ``writes`` (a file's text) over the board copy, when given.

    With ``writes`` it also reports one ``apply-moves`` call in its stream, and that call's kept verdict (its board
    has GNDA narrowed) in the journal the step names, where the real command writes it; its stream carries a
    different, unparsable output for that call, as a real agent's piped or cut one does.
    """
    script = tmp_path / "agent.py"
    body = [
        "import json, os, pathlib, sys",
        f"pathlib.Path({str(tmp_path / 'argv.json')!r}).write_text(json.dumps(sys.argv[1:]))",
    ]
    if writes is not None:
        body.append(f"pathlib.Path('p.kicad_pcb').write_text(pathlib.Path({writes!r}).read_text())")
        body += [f"print({event!r})" for event in _move_call_events()]
        body.append(f"pathlib.Path(os.environ[{JOURNAL_VARIABLE!r}]).write_text({_kept_move_envelope()!r} + '\\n')")
    if hang:
        body.append("import time; time.sleep(600)")
    body.append("print(json.dumps({'type': 'result', 'result': 'done', 'num_turns': 2, 'total_cost_usd': 0.5}))")
    script.write_text("\n".join(body) + "\n", encoding="utf-8")
    return (sys.executable, str(script))


def _kept_move_envelope() -> str:
    score = {"unconnected": 0, "drc_errors": 0, "ground_necked": ["GNDA"], "cost": 20.0}
    data = {"kept": True, "before": {**score, "unconnected": 1, "ground_necked": []}, "after": score}
    return json.dumps({"ok": True, "command": "board apply-moves", "answer": "yes", "data": data, "skipped": []})


def _move_call_events() -> list[str]:
    use = {
        "type": "tool_use",
        "id": "t1",
        "name": "Bash",
        "input": {"command": "kicad-skill board apply-moves p.kicad_pcb"},
    }
    result = {"type": "tool_result", "tool_use_id": "t1", "is_error": False, "content": '  "kept": true,'}
    return [
        json.dumps({"type": "assistant", "message": {"content": [use]}}),
        json.dumps({"type": "user", "message": {"content": [result]}}),
    ]


def _run(tmp_path: Path, board: Path, *, writes: str | None) -> tuple[LlmRepairData, str | None]:
    return repair_with_llm(board, _given(board), request=_request(tmp_path, writes=writes))


def _request(tmp_path: Path, *, writes: str | None, hang: bool = False) -> LlmRepairRequest:
    agent = _stand_in(tmp_path, writes=writes, hang=hang)
    settings = AgentSettings(model="opus", max_usd=1.0, timeout=5.0 if hang else 120.0, agent=agent)
    return LlmRepairRequest(roles_file=None, settings=settings)


def _given(board: Path) -> GivenBoard:
    return GivenBoard(board.read_text(encoding="utf-8"), frozenset(), [])


def test_a_better_board_from_the_agent_is_kept_and_returned(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    better = tmp_path / "better.kicad_pcb"
    better.write_text(_with_track(board.read_text(encoding="utf-8")), encoding="utf-8")
    data, text = _run(tmp_path, board, writes=str(better))
    assert text == better.read_text(encoding="utf-8")
    assert data.ran
    assert data.kept
    assert data.run is not None
    assert (data.errors_before, data.run.cost_usd, data.run.turns) == (1, 0.5, 2)
    assert data.before is not None
    assert data.after is not None
    assert (data.before.unconnected, data.after.unconnected) == (1, 0)
    assert [(w.answer, w.kept) for w in data.writes] == [("yes", True)]
    assert data.run.calls == [
        AgentCallData(tool="Bash", target="kicad-skill board apply-moves p.kicad_pcb", failed=False)
    ]
    assert data.after.ground_necked == ["GNDA"], "the narrowed grounds of the last board a call kept"
    argv = json.loads((tmp_path / "argv.json").read_text(encoding="utf-8"))
    assert "`p.kicad_pcb`" in argv[1]
    assert argv[argv.index("--allowedTools") + 1 :] == list(agent_rules())


def test_a_board_the_agent_left_as_it_was_is_not_kept(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    data, text = _run(tmp_path, board, writes=None)
    assert text is None
    assert data.ran
    assert not data.kept
    assert data.after is None


def test_a_board_whose_pad_nets_changed_is_refused_even_when_it_scores_better(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    rewired = ring_board(tmp_path / "rewired" / "p.kicad_pcb", nets={**NETS, ("R4", "1"): "G"})
    data, text = _run(tmp_path, board, writes=str(rewired))
    assert text is None
    assert not data.kept
    assert "R4.1" in data.refused


def test_with_no_error_listed_the_agent_is_not_started(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets={**NETS, ("R4", "1"): "G"})
    data, text = _run(tmp_path, board, writes=None)
    assert text is None
    assert (data.ran, data.errors_before, data.run) == (False, 0, None)
    assert not (tmp_path / "argv.json").exists()


#: A netlist typing R2.1 (net C) as a supply input: with it, board problems lists that pin's missing capacitor.
TYPED_R2 = (
    '(export (version E) (components (comp (ref "R2") (value "x"))) (nets (net (code "1") (name "C")'
    ' (node (ref "R2") (pin "1") (pintype "power_in")))))\n'
)


def test_the_netlist_is_staged_counted_and_passed_to_the_agents_commands(tmp_path: Path) -> None:
    """The board alone lists no error; the netlist's supply pin does, so the agent starts, the netlist beside it."""
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets={**NETS, ("R4", "1"): "G"})
    net = board.with_suffix(".net")
    net.write_text(TYPED_R2, encoding="utf-8")
    seen = tmp_path / "seen.net"
    script = tmp_path / "agent.py"
    script.write_text(
        "import json, pathlib, shutil, sys\n"
        f"pathlib.Path({str(tmp_path / 'argv.json')!r}).write_text(json.dumps(sys.argv[1:]))\n"
        f"shutil.copyfile('board.net', {str(seen)!r})\n"
        "print(json.dumps({'type': 'result', 'result': 'done', 'num_turns': 1, 'total_cost_usd': 0.1}))\n",
        encoding="utf-8",
    )
    settings = AgentSettings(model="opus", max_usd=1.0, timeout=120.0, agent=(sys.executable, str(script)))
    request = LlmRepairRequest(roles_file=None, settings=settings, netlist_file=str(net))
    data, _ = repair_with_llm(board, _given(board), request=request)
    assert (data.ran, data.errors_before) == (True, 1)
    assert seen.read_bytes() == net.read_bytes()
    prompt = json.loads((tmp_path / "argv.json").read_text(encoding="utf-8"))[1]
    assert "kicad-skill board problems p.kicad_pcb --netlist board.net --json" in prompt


def test_place_auto_goes_on_with_the_agents_board_and_judges_it_clean_from_its_score(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    better = tmp_path / "better.kicad_pcb"
    better.write_text(_with_track(board.read_text(encoding="utf-8")), encoding="utf-8")
    data, text, clean = llm_step(board, _given(board), request=_request(tmp_path, writes=str(better)), clean=False)
    assert data.kept
    assert (text, clean) == (better.read_text(encoding="utf-8"), True)


def test_place_auto_keeps_its_own_board_and_verdict_when_the_agent_changed_nothing(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    data, text, clean = llm_step(board, _given(board), request=_request(tmp_path, writes=None), clean=False)
    assert not data.kept
    assert (text, clean) == (board.read_text(encoding="utf-8"), False)


def test_a_better_board_left_by_an_agent_stopped_at_its_timeout_is_judged_and_kept(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    better = tmp_path / "better.kicad_pcb"
    better.write_text(_with_track(board.read_text(encoding="utf-8")), encoding="utf-8")
    data, text = repair_with_llm(board, _given(board), request=_request(tmp_path, writes=str(better), hang=True))
    assert data.run is not None
    assert (data.run.timed_out, data.run.finished) == (True, False)
    assert data.kept
    assert text == better.read_text(encoding="utf-8")


def _failing(tmp_path: Path) -> LlmRepairRequest:
    """A request whose agent says it is not logged in, prints that as its result, and exits 1."""
    script = tmp_path / "failing.py"
    result = {"type": "result", "subtype": "success", "is_error": True, "result": "Invalid API key"}
    script.write_text(
        f"import json, sys\nsys.stderr.write('Not logged in')\nprint(json.dumps({result!r}))\nsys.exit(1)\n",
        encoding="utf-8",
    )
    settings = AgentSettings(agent=(sys.executable, str(script)))
    return LlmRepairRequest(roles_file=None, settings=settings)


def test_an_agent_that_never_worked_is_reported_as_failed_and_its_board_not_taken(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    data, text, clean = llm_step(board, _given(board), request=_failing(tmp_path), clean=False)
    assert (text, clean, data.kept) == (board.read_text(encoding="utf-8"), False, False)
    assert "exit code 1" in data.failed and "Not logged in" in data.failed


def test_a_failed_repair_is_an_error_naming_the_seed_written_without_it(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "board" / "p.kicad_pcb", nets=NETS)
    data, _, _ = llm_step(board, _given(board), request=_failing(tmp_path), clean=False)
    error = repair_failure(data, seed=3, pcb=board)
    assert isinstance(error, AgentRunError)
    assert f"seed 3 was written to {board}" in str(error) and "Not logged in" in str(error)
    worked, _, _ = llm_step(board, _given(board), request=_request(tmp_path, writes=None), clean=False)
    assert (repair_failure(worked, seed=3, pcb=board), repair_failure(None, seed=3, pcb=board)) == (None, None)
