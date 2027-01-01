"""Claude Code run headless: the command line it gets, the event stream read back, and the process it runs as.

The stand-in for ``claude`` is a Python script started through this interpreter, so the run is real (a child
process, its working folder, its environment, stdin, a timeout) on every operating system the suite runs on.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
from time_limits import HANG_GUARD

from kicad_skill.adapters.claude_code.headless import (
    AgentCall,
    AgentRequest,
    agent_argv,
    parse_stream,
    run_agent,
)
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError


def _event(**fields: object) -> str:
    return json.dumps(fields)


def _use(tool_id: str, name: str, **arguments: object) -> str:
    content = [{"type": "tool_use", "id": tool_id, "name": name, "input": arguments}]
    return _event(type="assistant", message={"content": content})


def _result(tool_id: str, *, error: bool, output: object = "...") -> str:
    content = [{"type": "tool_result", "tool_use_id": tool_id, "is_error": error, "content": output}]
    return _event(type="user", message={"content": content})


STREAM = "\n".join(
    [
        _event(type="system", subtype="init", tools=["Bash", "Read", "Write"]),
        _use("t1", "Bash", command="kicad-skill board problems b.kicad_pcb --json"),
        _result("t1", error=False, output='{"answer": "no"}'),
        "not json: a stray line the tool printed",
        _use("t2", "Write", file_path="/w/moves.json", content="[]"),
        _result("t2", error=False, output=[{"type": "text", "text": "File created"}, {"type": "image"}]),
        _use("t3", "Bash", command="ls /"),
        _result("t3", error=True),
        _event(
            type="result",
            subtype="success",
            result="done",
            num_turns=4,
            total_cost_usd=0.25,
            permission_denials=[{"tool_name": "Bash", "tool_input": {"command": "ls /"}}],
        ),
    ]
)


def test_the_stream_gives_every_call_in_order_with_its_outcome_and_the_run_totals() -> None:
    parsed = parse_stream(STREAM)
    assert parsed.calls == (
        AgentCall(
            tool="Bash", target="kicad-skill board problems b.kicad_pcb --json", failed=False, output='{"answer": "no"}'
        ),
        AgentCall(tool="Write", target="/w/moves.json", failed=False, output="File created"),
        AgentCall(tool="Bash", target="ls /", failed=True, output="..."),
    )
    assert (parsed.finished, parsed.result, parsed.turns, parsed.cost_usd) == (True, "done", 4, 0.25)
    assert parsed.denials == ("Bash: ls /",)


def test_the_result_events_subtype_and_error_flag_are_kept_raw() -> None:
    parsed = parse_stream(STREAM)
    assert (parsed.subtype, parsed.is_error) == ("success", False)


def test_a_result_of_the_error_kind_gives_its_subtype_and_its_errors_as_the_answer() -> None:
    """The documented error arm of the result message has no ``result``; its ``errors`` say what went wrong."""
    stopped = _event(
        type="result",
        subtype="error_max_budget_usd",
        is_error=True,
        num_turns=9,
        total_cost_usd=10.02,
        errors=["budget reached", "stopped"],
    )
    parsed = parse_stream(stopped)
    assert (parsed.finished, parsed.subtype, parsed.is_error) == (True, "error_max_budget_usd", True)
    assert (parsed.result, parsed.turns, parsed.cost_usd) == ("budget reached\nstopped", 9, 10.02)


def test_a_stream_cut_off_before_its_result_is_not_finished_and_has_no_totals() -> None:
    parsed = parse_stream("\n".join(STREAM.splitlines()[:3]))
    assert (parsed.finished, parsed.cost_usd, parsed.turns) == (False, None, None)
    assert (parsed.subtype, parsed.is_error) == (None, False)
    command = "kicad-skill board problems b.kicad_pcb --json"
    first = AgentCall(tool="Bash", target=command, failed=False, output='{"answer": "no"}')
    assert parsed.calls == (first,)


def _request(tmp_path: Path, *, max_usd: float | None = None, timeout: float = HANG_GUARD) -> AgentRequest:
    return AgentRequest(
        prompt="repair it",
        workdir=tmp_path,
        allowed=("Bash(kicad-skill board problems *)", "Edit(./**)"),
        model="opus",
        max_usd=max_usd,
        timeout=timeout,
        path_dirs=(tmp_path / "bin",),
    )


def test_the_command_line_shuts_out_the_users_setup_and_fences_the_tools(tmp_path: Path) -> None:
    argv = agent_argv(("claude",), _request(tmp_path, max_usd=2.5))
    assert argv[:3] == ["claude", "-p", "repair it"]
    joined = " ".join(argv)
    for part in (
        "--setting-sources project",
        "--strict-mcp-config",
        "--permission-mode dontAsk",
        "--no-session-persistence",
        "--output-format stream-json --verbose",
        "--tools Bash,Read,Write",
        "--model opus",
        "--max-budget-usd 2.5",
    ):
        assert part in joined, part
    at = argv.index("--allowedTools")
    assert argv[at + 1 : at + 3] == ["Bash(kicad-skill board problems *)", "Edit(./**)"]


def test_without_a_cost_cap_the_command_line_names_none(tmp_path: Path) -> None:
    assert "--max-budget-usd" not in agent_argv(("claude",), _request(tmp_path))


_STAND_IN = """
import json, os, sys, time
seen = {"argv": sys.argv[1:], "cwd": os.getcwd(), "path": os.environ["PATH"], "stdin": sys.stdin.read()}
with open("seen.json", "w", encoding="utf-8") as out:
    json.dump(seen, out)
print(json.dumps({"type": "result", "subtype": "success", "result": "ok", "num_turns": 1, "total_cost_usd": 0.01}))
"""


def _stand_in(tmp_path: Path, body: str) -> tuple[str, ...]:
    script = tmp_path / "claude_stand_in.py"
    script.write_text(body, encoding="utf-8")
    return (sys.executable, str(script))


def _with_stdin(data: bytes) -> int:
    """Put a pipe holding ``data`` on this process's fd 0, as a caller piping into place-auto would; the old fd."""
    read, write = os.pipe()
    os.write(write, data)
    os.close(write)
    saved = os.dup(0)
    os.dup2(read, 0)
    os.close(read)
    return saved


def test_the_agent_runs_in_its_folder_with_the_tools_on_its_path_and_nothing_on_stdin(tmp_path: Path) -> None:
    saved = _with_stdin(b"what the caller piped")
    try:
        run = run_agent(_request(tmp_path), command=_stand_in(tmp_path, _STAND_IN))
    finally:
        os.dup2(saved, 0)
        os.close(saved)
    assert (run.returncode, run.finished, run.result, run.cost_usd) == (0, True, "ok", 0.01)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert Path(seen["cwd"]).samefile(tmp_path)
    assert seen["path"].split(os.pathsep)[0] == str(tmp_path / "bin")
    assert seen["stdin"] == ""
    assert seen["argv"][:2] == ["-p", "repair it"]


_HANGS = """
import json, subprocess, sys, time
# the stream so far: one call made and answered, as a run cut off mid-work has
use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "kicad-skill board problems b"}}
print(json.dumps({"type": "assistant", "message": {"content": [use]}}), flush=True)
# a grandchild that beats a heartbeat into a file, as a tool the agent started would keep running
subprocess.Popen([sys.executable, "-c",
    "import time\\nwhile True:\\n    open('beat.txt', 'a').write('.')\\n    time.sleep(0.1)"])
time.sleep(600)
"""


def test_a_run_past_its_timeout_is_stopped_with_every_process_it_started_and_returns_what_it_reached(
    tmp_path: Path,
) -> None:
    started = time.monotonic()
    run = run_agent(_request(tmp_path, timeout=2.0), command=_stand_in(tmp_path, _HANGS))
    assert time.monotonic() - started < 30
    assert (run.timed_out, run.finished) == (True, False)
    assert [call.target for call in run.calls] == ["kicad-skill board problems b"]
    beat = tmp_path / "beat.txt"
    assert beat.is_file(), "the fixture's premise: the grandchild was running"
    size = beat.stat().st_size
    time.sleep(1.0)
    assert beat.stat().st_size == size, "the grandchild still runs after the timeout"


def test_without_claude_on_the_path_the_run_is_refused_naming_how_to_get_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ToolMissingError, match="claude"):
        run_agent(_request(tmp_path))
