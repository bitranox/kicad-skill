"""A moved heat part beside copper that stays: its cooling copper touches none of it, and what is left out is named.

A router run that fails after the move costs the board none of it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from heat_part_moves import COMMANDS, FOREIGN, heat_bench, layout, move_q1

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.operations.routing import route_board
from kicad_skill.domain.pcb.cooling import keepout_layers
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.thermal_vias import standing_vias
from kicad_skill.domain.pcb.zones import filled_areas
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteRules, RouteScope, ScopeKind

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]


def _cooling_said(outcome: Outcome) -> list[str]:
    return [entry.reason for entry in outcome.skipped if entry.what == "cooling Q1"]


@pytest.mark.parametrize("command", COMMANDS)
def test_a_moved_heat_part_gets_no_cooling_copper_on_a_track_that_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    bench = heat_bench(tmp_path, monkeypatch, FOREIGN)
    outcome = move_q1(bench, command)
    (said,) = _cooling_said(outcome)
    assert "had no room beside tracks or vias that stay; its keep-out is left off F.Cu" in said
    if command == "apply-review":
        return
    written = bench.written
    cooling = layout(written)
    assert sorted((at.start.x, at.end.x) for at in read_board(written).tracks if at.net == "A") == [(36, 36), (36, 39)]
    assert "A" not in {via.net for via in read_board(written).vias}
    assert said.startswith(f"{standing_vias(cooling, read_board(written).vias)} of the {len(cooling.vias)} ")
    assert keepout_layers(written, cooling) == ("B.Cu",)
    found = {violation.type for violation in refill_and_check(bench.pcb).violations}
    assert not found & {"shorting_items", "items_not_allowed", "clearance", "hole_clearance"}


@pytest.mark.parametrize("command", COMMANDS)
def test_a_moved_heat_part_beside_nothing_keeps_every_thermal_via(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    bench = heat_bench(tmp_path, monkeypatch)
    outcome = move_q1(bench, command)
    assert _cooling_said(outcome) == []
    if command != "apply-review":
        cooling = layout(bench.written)
        assert standing_vias(cooling, read_board(bench.written).vias) == len(cooling.vias)
        assert keepout_layers(bench.written, cooling) == ("F.Cu", "B.Cu")


@pytest.mark.parametrize("command", ["apply-moves", "board move"])
@pytest.mark.parametrize("foreign", [(), (FOREIGN,)], ids=["free", "beside a track"])
def test_a_failed_run_costs_a_written_board_no_cooling_copper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, foreign: tuple[str, ...]
) -> None:
    bench = heat_bench(tmp_path, monkeypatch, *foreign)
    monkeypatch.setenv("FAKE_KRT_FAIL", "--undo")
    outcome = move_q1(bench, command)
    said = {entry.what: entry.reason for entry in outcome.skipped}
    assert "routing of the moved parts" in said, "the premise: the run failed and the board was written"
    written = bench.written
    cooling = layout(written)
    stand = standing_vias(cooling, read_board(written).vias)
    assert written.count('"kicad_skill:cooling Q1"') == 2
    assert filled_areas(written, "cooling Q1")
    assert keepout_layers(written, cooling) == (("B.Cu",) if foreign else ("F.Cu", "B.Cu"))
    if foreign:
        assert said["cooling Q1"].startswith(f"{stand} of the {len(cooling.vias)} ")
    else:
        assert (stand, "cooling Q1" in said) == (len(cooling.vias), False)


def test_the_reroute_of_the_part_after_a_failed_run_brings_the_missing_vias_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user takes the track away that was in the way, then routes the part again as documented."""
    bench = heat_bench(tmp_path, monkeypatch, FOREIGN)
    monkeypatch.setenv("FAKE_KRT_FAIL", "--undo")
    move_q1(bench, "apply-moves")
    monkeypatch.delenv("FAKE_KRT_FAIL")
    cleared = "".join(
        item for item in re.split(r"(?=\n\t\()", bench.written) if '(net "A")' not in item or "(segment" not in item
    )
    assert not [at for at in read_board(cleared).tracks if at.net == "A"]
    bench.pcb.write_text(cleared, encoding="utf-8")
    request = RouteRequest(
        action=RouteAction.REROUTE, scope=RouteScope(kind=ScopeKind.COMPONENTS, names=("Q1",)), rules=RouteRules()
    )
    outcome = route_board(bench.pcb, request=request, settings=bench.settings, keep_partial=True)
    cooling = layout(bench.written)
    assert _cooling_said(outcome) == []
    assert standing_vias(cooling, read_board(bench.written).vias) == len(cooling.vias)
    assert keepout_layers(bench.written, cooling) == ("F.Cu", "B.Cu")


def test_a_failed_run_of_a_review_stores_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = heat_bench(tmp_path, monkeypatch)
    before = bench.written
    monkeypatch.setenv("FAKE_KRT_FAIL", "--undo")
    move_q1(bench, "apply-review")
    (folder,) = [path for path in tmp_path.iterdir() if (path / "changes.json").exists()]
    monkeypatch.delenv("FAKE_KRT_FAIL")
    assert bench.written == before and not (folder / "rejudged").exists()
