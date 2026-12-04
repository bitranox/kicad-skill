"""The route operation on a board KiCad's DRC checks; the router is the stand-in ``fake_krt_route.py``.

The stand-in lays one short track per routed net and joins nothing, so on the ring board, whose
pads sit on four nets, every route leaves unconnected items: the case where a route must not
replace the board unless the caller asks for the partial result.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board
from krt_fixtures import fake_build
from test_route_operation import REROUTE_A, routed_board_file

from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [*needs_cli_and_footprints, pytest.mark.os_posix]


def test_a_reroute_changes_only_the_named_net_and_reports_the_drc(tmp_path: Path) -> None:
    board = routed_board_file(tmp_path / "p", with_parts=True)
    outcome = route_board(board, request=REROUTE_A, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, RouteData)
    assert outcome.answer is Answer.YES
    assert data.runs[0].args[-1] == "--undo"
    assert [change.net for change in data.changed_nets] == ["A"]
    change = data.changed_nets[0]
    assert (change.widths_before, change.widths_after) == ([0.25], [0.5])
    assert data.unchanged_nets == 1
    assert data.write is not None
    assert data.write.verdict is Verdict.ALLOW_WITH_BACKUP  # outside git
    assert (board.parent / "b.kicad_pcb.bak").is_file()
    assert data.drc is not None
    assert (data.drc.unconnected, data.drc.errors) == (0, 0)
    assert data.not_written == ""
    assert '(net "B") (uuid "B-uuid' in board.read_text(encoding="utf-8")


def test_a_route_that_leaves_nets_unconnected_keeps_the_board_and_says_why(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p" / "ring.kicad_pcb")
    before = board.read_bytes()
    outcome = route_board(board, request=REROUTE_A, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, RouteData)
    assert outcome.answer is Answer.NO
    assert board.read_bytes() == before
    assert sorted(p.name for p in board.parent.iterdir()) == ["ring.kicad_pcb"]  # no .bak either
    assert data.write is None
    assert data.drc is not None
    assert data.drc.unconnected >= 4  # every net of the ring is open
    assert [(c.net, c.widths_after) for c in data.changed_nets] == [("A", [0.5])]  # as it would have been
    assert data.not_written == (
        f"not written: {data.drc.unconnected} unconnected, {data.drc.errors} errors; "
        "pass --keep-partial (MCP: keep_partial=true) to write it anyway"
    )


def test_keep_partial_writes_an_incomplete_route_through_the_guard_and_still_answers_no(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p" / "ring.kicad_pcb")
    before = board.read_bytes()
    outcome = route_board(board, request=REROUTE_A, settings=fake_build(tmp_path / "cache"), keep_partial=True)
    data = outcome.data
    assert isinstance(data, RouteData)
    assert outcome.answer is Answer.NO
    assert data.write is not None
    assert data.write.verdict is Verdict.ALLOW_WITH_BACKUP
    assert (board.parent / "ring.kicad_pcb.bak").read_bytes() == before
    assert '(net "A"))' in board.read_text(encoding="utf-8")
    assert data.drc is not None
    assert data.drc.unconnected >= 4  # every net of the ring is open
    assert data.not_written == ""


def test_an_undo_is_written_although_it_leaves_nets_unconnected(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "p" / "ring.kicad_pcb")
    undo = RouteRequest(action=RouteAction.UNDO, scope=REROUTE_A.scope)
    outcome = route_board(board, request=undo, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, RouteData)
    assert outcome.answer is Answer.YES
    assert data.write is not None
    assert data.not_written == ""
