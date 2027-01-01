"""The ordered route all, what it refuses before the router is built (the real router runs in the e2e tests)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from krt_fixtures import fake_build
from role_fixtures import board, pad, part

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.route_order import route_board_ordered
from kicad_skill.adapters.operations.routing import run_failure
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.cooling import cooling_layout, cooling_zones
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path


def _two_grounds(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "b.kicad_pcb"
    text = board(
        part("R1", 10, 10, pad("1", -1, 0, "GNDA"), pad("2", 1, 0, "A")),
        part("R2", 30, 10, pad("1", -1, 0, "GNDD"), pad("2", 1, 0, "A")),
    )
    path.write_text(text, encoding="utf-8")
    return path


def test_two_ground_nets_without_a_zone_are_refused_before_the_router_is_built(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    with pytest.raises(InputError, match="GNDA, GNDD have no zone"):
        route_board_ordered(
            _two_grounds(tmp_path / "p"), order=OrderRequest(), settings=KrtSettings(cache_dir=str(cache))
        )
    assert not cache.exists()


def test_cooling_copper_an_earlier_run_laid_on_a_ground_is_not_its_zone(tmp_path: Path) -> None:
    path = _two_grounds(tmp_path / "p")
    tab = path.read_text(encoding="utf-8").replace(pad("1", -1, 0, "GNDA"), pad("1", -1, 0, "GNDA", w=1.2))
    (cooling,) = cooling_layout(read_board(tab), ("R1",))
    assert cooling.net == "GNDA"
    path.write_text(insert_items(tab, cooling_zones([cooling])), encoding="utf-8")
    order = OrderRequest(given=GivenRoles(heat_sources=frozenset({"R1"})))
    with pytest.raises(InputError, match="GNDA, GNDD have no zone"):
        route_board_ordered(path, order=order, settings=KrtSettings(cache_dir=str(tmp_path / "cache")))


def test_a_board_open_in_kicad_is_refused_before_anything_else(tmp_path: Path) -> None:
    path = _two_grounds(tmp_path / "p")
    (path.parent / "~b.kicad_pcb.lck").write_text('{"hostname":"lab","username":"ann"}', encoding="utf-8")
    outcome = route_board_ordered(path, order=OrderRequest(), settings=KrtSettings(cache_dir=str(tmp_path / "c")))
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict is Verdict.REFUSE_LOCKED


@pytest.mark.os_posix
def test_a_router_run_that_dies_inside_its_write_is_reported_as_that_run_not_as_a_broken_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "b.kicad_pcb"
    text = board(
        part("R1", 10, 10, pad("1", -1, 0, "GND"), pad("2", 1, 0, "A")),
        part("R2", 30, 10, pad("1", -1, 0, "GND"), pad("2", 1, 0, "A")),
    )
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("FAKE_KRT_CUT", "--nets")
    outcome = route_board_ordered(path, order=OrderRequest(), settings=fake_build(tmp_path / "cache"))
    assert outcome.answer is Answer.NO
    data = outcome.data
    assert isinstance(data, RouteData)
    assert (data.write, data.drc) == (None, None)
    assert [run.returncode for run in data.runs] == [1]
    failure = run_failure(data)
    assert "exited 1" in failure
    assert failure.endswith("OSError: [Errno 28] No space left on device")
    assert path.read_text(encoding="utf-8") == text
