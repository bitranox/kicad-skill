"""A stand-in for the ``claude`` agent of a placement review: a Python script that runs real board commands.

It does what a real agent's commands would: it writes move lists under ``proposals/`` and runs the real
``kicad-skill board judge-moves`` on its copy (with the roles file and the netlist, when staged), which journals each
call where the review reads it, and it ends with the result event Claude Code prints.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

#: A list of part moves as the agent writes it to a proposals file.
Moves = list[dict[str, object]]

RESULT = {"type": "result", "result": "done", "num_turns": 2, "total_cost_usd": 0.5}

PRELUDE = [
    "import json, os, pathlib, shutil, subprocess, sys, time",
    "roles = ['--roles', 'roles.toml'] if pathlib.Path('roles.toml').exists() else []",
    "roles += ['--netlist', 'board.net'] if pathlib.Path('board.net').exists() else []",
    "def judge(board, moves, name):",
    "    pathlib.Path('proposals', name).write_text(json.dumps(moves))",
    "    args = ['kicad-skill', 'board', 'judge-moves', board, '--moves', f'proposals/{name}', *roles, '--json']",
    "    subprocess.run(args, check=False, capture_output=True)",
]


def judge_line(moves: Moves, name: str, *, board: str = "p.kicad_pcb") -> str:
    """The agent's line judging ``moves`` (written to ``proposals/<name>``) on ``board``."""
    return f"judge({board!r}, {moves!r}, {name!r})"


def stand_in(tmp_path: Path, lines: list[str]) -> tuple[str, ...]:
    """An agent that marks that it started, runs ``lines`` in its folder, and ends with a result event."""
    marker = f"pathlib.Path({str(tmp_path / 'started')!r}).write_text('yes')"
    body = [*PRELUDE, marker, *lines, f"print(json.dumps({RESULT!r}))"]
    script = tmp_path / "agent.py"
    script.write_text("\n".join(body) + "\n", encoding="utf-8")
    return (sys.executable, str(script))
