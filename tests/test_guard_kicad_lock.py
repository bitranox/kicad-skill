"""With the board really open in KiCad's PCB editor, the guard refuses to write it.

pcbnew runs under ``xvfb-run`` (a virtual display) in a thread, so the test can wait for the lock
KiCad writes, ask the guard, and then stop pcbnew itself.
"""

from __future__ import annotations

import os
import shutil
import signal
import threading
import time
from pathlib import Path

import pytest
from board_fixtures import HAVE_STOCK_AXIAL, Placed, write_board
from kicad_fixtures import run_tool
from time_limits import HANG_GUARD

from kicad_skill.guard import Verdict, WriteRefusedError, check_write, guarded_write

XVFB_RUN = shutil.which("xvfb-run") or ""
PCBNEW = shutil.which("pcbnew") or ""
TIMEOUT = shutil.which("timeout") or ""

# The suite points XDG_CONFIG_HOME at tmp_path, where KiCad would find no settings and stop at its
# first-run dialog before opening the board. Read at import, before that redirect, and handed to
# pcbnew as KICAD_CONFIG_HOME, which KiCad reads before XDG_CONFIG_HOME.
KICAD_CONFIG_HOME = os.environ.get("KICAD_CONFIG_HOME") or str(
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kicad"
)

pytestmark = [
    pytest.mark.kicad,
    pytest.mark.skipif(not XVFB_RUN, reason="xvfb-run missing: cannot open KiCad's editor without a display"),
    pytest.mark.skipif(not (PCBNEW and TIMEOUT), reason="pcbnew or timeout missing"),
    pytest.mark.skipif(not HAVE_STOCK_AXIAL, reason="the stock footprint libraries are missing"),
]


def _pcbnew_pids(board: Path) -> list[int]:
    """The pcbnew processes that have ``board`` on their command line, read from /proc."""
    pids: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if argv and Path(os.fsdecode(argv[0])).name == "pcbnew" and os.fsencode(board) in argv:
            pids.append(int(entry.name))
    return pids


def _wait_for(path: Path, *, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.is_file():
            return True
        time.sleep(0.25)
    return False


def test_a_board_open_in_pcbnew_is_refused_even_with_force(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KICAD_CONFIG_HOME", KICAD_CONFIG_HOME)
    board = write_board(tmp_path / "open.kicad_pcb", [Placed("R1", 10, 10)])
    before = board.read_bytes()
    argv = [TIMEOUT, "90", XVFB_RUN, "-a", PCBNEW, str(board)]
    editor = threading.Thread(target=run_tool, args=(argv,), kwargs={"timeout": 120}, daemon=True)
    editor.start()
    try:
        assert _wait_for(tmp_path / "~open.kicad_pcb.lck", seconds=60), "pcbnew wrote no lock within 60 s"
        decision = check_write(board, force=True)
        assert decision.verdict is Verdict.REFUSE_LOCKED
        assert any(lock.owner is not None for lock in decision.locks)
        with pytest.raises(WriteRefusedError):
            guarded_write(board, b"(kicad_pcb)\n", force=True)
        assert board.read_bytes() == before
    finally:
        for pid in _pcbnew_pids(board):
            os.kill(pid, signal.SIGTERM)
        editor.join(timeout=HANG_GUARD)
    assert not editor.is_alive()
