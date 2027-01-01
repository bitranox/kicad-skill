"""The route operation: guard first, router on a copy, the result written through the guard, DRC after.

The router is the stand-in ``fake_krt_route.py`` laid out as a finished build (``krt_fixtures``),
so these tests need no Rust toolchain; the real router runs in ``test_krt_route_e2e.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from board_fixtures import Placed, board_text
from krt_fixtures import fake_build

from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.routing import route_board, route_setup, settings_from_config
from kicad_skill.adapters.operations.routing_results import KrtBuildData, RouteData
from kicad_skill.domain.routing.krt import DEFAULT_COMMIT, DRAW_PATCH, ROWS_PATCH, KrtSourceError, LeftOutCause
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteRules, RouteScope, ScopeKind
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path

_SEGMENT = '\t(segment (start 5 {y}) (end 9 {y}) (width 0.25) (layer "F.Cu") (net "{net}") (uuid "{net}-uuid"))\n'
SEGMENTS = _SEGMENT.format(y=5, net="A") + _SEGMENT.format(y=9, net="B")
REROUTE_A = RouteRequest(
    action=RouteAction.REROUTE, scope=RouteScope(kind=ScopeKind.NETS, names=("A",)), rules=RouteRules(track_width=0.5)
)


def routed_board_file(folder: Path, *, with_parts: bool = False) -> Path:
    """A board with one routed segment on net A and one on net B; with ``with_parts`` also a stock resistor."""
    folder.mkdir(parents=True, exist_ok=True)
    body = board_text([Placed("R1", 20, 20)]) if with_parts else "(kicad_pcb\n\t(version 20260206)\n)\n"
    board = folder / "b.kicad_pcb"
    board.write_text(body.rstrip()[:-1] + SEGMENTS + ")\n", encoding="utf-8")
    return board


def test_a_board_open_in_kicad_is_refused_before_the_router_is_built(tmp_path: Path) -> None:
    board = routed_board_file(tmp_path / "p")
    (board.parent / "~b.kicad_pcb.lck").write_text('{"hostname":"lab","username":"ann"}', encoding="utf-8")
    cache = tmp_path / "cache"
    outcome = route_board(board, request=REROUTE_A, settings=KrtSettings(cache_dir=str(cache)), force=True)
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict is Verdict.REFUSE_LOCKED
    assert not cache.exists()


def test_a_route_is_named_route_and_the_other_actions_by_their_verb(tmp_path: Path) -> None:
    board = routed_board_file(tmp_path / "p")
    (board.parent / "~b.kicad_pcb.lck").write_text("{}", encoding="utf-8")
    names: list[str] = []
    for action in RouteAction:
        request = RouteRequest(action=action, scope=RouteScope(kind=ScopeKind.NETS, names=("A",)))
        names.append(route_board(board, request=request, settings=KrtSettings(cache_dir=str(tmp_path / "c"))).command)
    assert names == ["route", "route undo", "route reroute"]


@pytest.mark.os_posix
def test_a_failing_run_writes_nothing_and_says_which_run_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = routed_board_file(tmp_path / "p")
    before = board.read_bytes()
    monkeypatch.setenv("FAKE_KRT_FAIL", "--undo")
    outcome = route_board(board, request=REROUTE_A, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, RouteData)
    assert outcome.answer is Answer.NO
    assert [run.returncode for run in data.runs] == [3]
    assert (data.write, data.drc, data.changed_nets) == (None, None, [])
    assert board.read_bytes() == before
    assert sorted(p.name for p in board.parent.iterdir()) == ["b.kicad_pcb"]


@pytest.mark.os_posix
def test_setup_reports_the_build_it_found(tmp_path: Path) -> None:
    outcome = route_setup(settings=fake_build(tmp_path / "cache"))
    assert outcome.answer is Answer.YES
    assert isinstance(outcome.data, KrtBuildData)
    assert (outcome.data.commit, outcome.data.reused) == (DEFAULT_COMMIT, True)
    assert (outcome.data.patches, outcome.data.left_out) == ([DRAW_PATCH, ROWS_PATCH], [])


@pytest.mark.os_posix
def test_setup_reports_a_patch_the_build_is_without(tmp_path: Path) -> None:
    cause = LeftOutCause.DOES_NOT_COMPILE
    data = route_setup(settings=fake_build(tmp_path / "cache", left_out="no such type", cause=cause)).data
    assert isinstance(data, KrtBuildData)
    assert data.patches == []
    assert [(left.name, left.cause, left.reason) for left in data.left_out] == [
        (patch, cause, "no such type") for patch in (DRAW_PATCH, ROWS_PATCH)
    ]
    assert data.model_dump(mode="json")["left_out"][0]["cause"] == "does_not_compile"


def test_the_configuration_section_becomes_settings() -> None:
    assert settings_from_config(None) == KrtSettings()
    assert settings_from_config({"commit": "1" * 40}).commit == "1" * 40
    with pytest.raises(KrtSourceError, match=r"\[krt\] must be a table"):
        settings_from_config("ecf659c")
