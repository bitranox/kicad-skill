"""The route operation on a board KiCad's DRC checks afterwards; the router is the stand-in ``fake_krt_route.py``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from test_route_operation import REROUTE_A, routed_board_file

from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [*needs_cli_and_footprints, pytest.mark.os_posix]


def test_a_reroute_changes_only_the_named_net_and_reports_the_drc(tmp_path: Path) -> None:
    board = routed_board_file(tmp_path / "p", with_parts=True)
    outcome = route_board(board, request=REROUTE_A, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, RouteData)
    assert data.runs[0].args[-1] == "--undo"
    assert [change.net for change in data.changed_nets] == ["A"]
    change = data.changed_nets[0]
    assert (change.widths_before, change.widths_after) == ([0.25], [0.5])
    assert data.unchanged_nets == 1
    assert data.write is not None
    assert data.write.verdict is Verdict.ALLOW_WITH_BACKUP  # outside git
    assert (board.parent / "b.kicad_pcb.bak").is_file()
    assert data.drc is not None
    assert '(net "B") (uuid "B-uuid' in board.read_text(encoding="utf-8")
