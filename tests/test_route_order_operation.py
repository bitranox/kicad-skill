"""The ordered route all, what it refuses before the router is built (the real router runs in the e2e tests)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad, part

from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.route_order import route_board_ordered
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


def test_a_board_open_in_kicad_is_refused_before_anything_else(tmp_path: Path) -> None:
    path = _two_grounds(tmp_path / "p")
    (path.parent / "~b.kicad_pcb.lck").write_text('{"hostname":"lab","username":"ann"}', encoding="utf-8")
    outcome = route_board_ordered(path, order=OrderRequest(), settings=KrtSettings(cache_dir=str(tmp_path / "c")))
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict is Verdict.REFUSE_LOCKED
