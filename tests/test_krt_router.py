"""route.py runs on a copy of the board, in order, and only a complete set of runs yields a board.

The router is the stand-in ``fake_krt_route.py``; what is under test is the staging, the
argument list, the order of runs and what a failing run leaves behind.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from krt_fixtures import fake_installation

from kicad_skill.adapters.krt.router import route_copy, run_on_copy

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

BOARD = '(kicad_pcb\n\t(version 20260206)\n\t(segment (start 0 0) (end 1 0) (width 0.25) (layer "F.Cu") (net "A"))\n)\n'


def _project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    board = folder / "b.kicad_pcb"
    board.write_text(BOARD, encoding="utf-8")
    (folder / "b.kicad_pro").write_text("{}", encoding="utf-8")
    (folder / "b.kicad_dru").write_text("(version 1)", encoding="utf-8")
    (folder / "b.kicad_sch").write_text("(kicad_sch)", encoding="utf-8")
    return board


def _calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_the_runs_edit_one_copy_in_order_and_the_board_stays_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _project(tmp_path)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    undo = ("--nets", "A", "--undo")
    route = ("--nets", "A", "--track-width", "0.5")
    routed = route_copy(fake_installation(tmp_path), board, [undo, route])
    assert routed.ok
    assert board.read_text(encoding="utf-8") == BOARD
    assert routed.board is not None
    text = routed.board.decode("utf-8")
    assert "(width 0.25)" not in text  # the undo ran first, on the same copy
    assert '(width 0.5) (layer "F.Cu") (net "A")' in text
    calls = _calls(log)
    assert [call["argv"][2:] for call in calls] == [list(undo), list(route)]
    first = calls[0]
    assert first["argv"][1] == "--overwrite"
    assert first["siblings"] == ["b.kicad_dru", "b.kicad_pcb", "b.kicad_pro"]
    assert first["cwd"] != str(board.parent)
    assert [run.returncode for run in routed.runs] == [0, 0]


def test_a_failing_run_stops_the_request_and_yields_no_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    board = _project(tmp_path)
    monkeypatch.setenv("FAKE_KRT_FAIL", "--undo")
    routed = route_copy(
        fake_installation(tmp_path),
        board,
        [
            ("--nets", "A", "--undo"),
            (
                "--nets",
                "A",
            ),
        ],
    )
    assert not routed.ok
    assert routed.board is None
    assert [run.returncode for run in routed.runs] == [3]
    assert "refusing as asked" in routed.runs[0].log


def test_a_run_that_dies_inside_its_write_leaves_the_copy_as_it_was_before_that_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = _project(tmp_path)
    installation = fake_installation(tmp_path)
    assert run_on_copy(installation, copy, ("--nets", "B")).returncode == 0
    before = copy.read_bytes()
    monkeypatch.setenv("FAKE_KRT_CUT", "--undo")
    run = run_on_copy(installation, copy, ("--nets", "A", "--undo"))
    assert run.returncode == 1
    assert "No space left" in run.log
    assert copy.read_bytes() == before


def test_the_routers_python_does_not_see_this_processs_virtualenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _project(tmp_path)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "foreign"))
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "foreign"))
    assert route_copy(fake_installation(tmp_path), board, [("--nets", "A")]).ok
    (call,) = _calls(log)
    assert call["foreign"] == {}


def test_the_router_never_grants_itself_rip_authority_over_nets_the_request_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # KRT's reconciliation rips a boxed-in net's blockers unless this is 0; the caller's own setting does not count
    board = _project(tmp_path)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    monkeypatch.setenv("KICAD_RECONCILE_RIP_ESCALATION", "1")
    assert route_copy(fake_installation(tmp_path), board, [("--nets", "A")]).ok
    (call,) = _calls(log)
    assert call["rip_escalation"] == "0"


def test_a_net_the_file_holds_escaped_reaches_the_router_as_written_and_the_run_names_it_as_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _project(tmp_path)
    board.write_text(BOARD.replace('"A"', '"/PB0{slash}MOSI"'), encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    routed = route_copy(fake_installation(tmp_path), board, [("--nets", "/PB0/MOSI")])
    (call,) = _calls(log)
    assert call["argv"][2:] == ["--nets", "/PB0{slash}MOSI"]
    assert [run.args for run in routed.runs] == [("--nets", "/PB0/MOSI")]
