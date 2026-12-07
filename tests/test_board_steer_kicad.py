"""Steering judged by KiCad, with the stand-in router: a failed run stops everything, and copper in a keep-out.

The stand-in ``route.py`` adds one segment per routed net from (1, 10) to (2, 10). On a board whose two pads of net S
sit exactly there, that segment joins them, so KiCad's DRC sees one unconnected item fewer: a better board. A
keep-out drawn over the pads is then entered by that copper, which the real router would have avoided; this is the
case the tool must report and not keep.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from role_fixtures import board, pad, part

from kicad_skill.adapters.operations.board_steer import KeepOutEntry, SteerData, steer_board_routes
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing_inputs import SteerInput

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

#: Covers both S pads and the stand-in's segment between them.
_OVER_THE_PADS = {"x0": 0.5, "y0": 9.5, "x1": 2.5, "y1": 10.5}


def _board(tmp_path: Path) -> Path:
    path = tmp_path / "b.kicad_pcb"
    pads = (pad("1", -0.5, 0, "S", w=0.4, h=0.4), pad("2", 0.5, 0, "S", w=0.4, h=0.4))
    path.write_text(board(part("R1", 1.5, 10, *pads)), encoding="utf-8")
    return path


def _steer(pcb: Path, tmp_path: Path, spec: dict[str, object]) -> tuple[Answer, SteerData]:
    outcome = steer_board_routes(pcb, SteerInput.model_validate(spec), settings=fake_build(tmp_path / "cache"))
    assert isinstance(outcome.data, SteerData)
    return outcome.answer, outcome.data


def test_the_stand_in_closes_the_net_and_the_board_gets_better(tmp_path: Path) -> None:
    """The fixture's premise: without a keep-out the result is better and written."""
    pcb = _board(tmp_path)
    answer, data = _steer(pcb, tmp_path, {"passes": [{"nets": ["S"]}]})
    assert data.after is not None
    assert data.after.unconnected < data.before.unconnected
    assert (answer, data.kept, data.entered) == (Answer.YES, True, [])


def test_copper_inside_a_keepout_is_reported_and_not_kept_though_better(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    before = pcb.read_bytes()
    answer, data = _steer(pcb, tmp_path, {"passes": [{"nets": ["S"]}], "keepouts": [_OVER_THE_PADS]})
    assert data.after is not None
    assert data.after.unconnected < data.before.unconnected
    assert (answer, data.kept, data.entered) == (Answer.NO, False, [KeepOutEntry(keepout=0, nets=["S"])])
    assert pcb.read_bytes() == before


def test_keep_always_writes_a_result_that_entered_a_keepout(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    spec: dict[str, object] = {"passes": [{"nets": ["S"]}], "keepouts": [_OVER_THE_PADS], "keep": "always"}
    answer, data = _steer(pcb, tmp_path, spec)
    assert (answer, data.kept, [e.nets for e in data.entered]) == (Answer.YES, True, [["S"]])
    assert data.keepout_layer is not None
    assert f'(layer "{data.keepout_layer}")' not in pcb.read_text(encoding="utf-8")


def test_a_failed_router_run_stops_the_passes_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcb = _board(tmp_path)
    _steer(pcb, tmp_path / "first", {"passes": [{"nets": ["S"]}]})
    routed = pcb.read_bytes()
    monkeypatch.setenv("FAKE_KRT_FAIL", "--undo")
    answer, data = _steer(pcb, tmp_path, {"passes": [{"nets": ["S"]}, {"nets": ["S"], "reroute": False}]})
    assert [(run.args[-1], run.returncode) for run in data.runs] == [("--undo", 3)]
    assert (answer, data.after, data.kept) == (Answer.NO, None, False)
    assert pcb.read_bytes() == routed
