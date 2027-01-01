"""What the moves of ``apply-moves``, ``judge-moves`` and ``apply-review`` leave on a board, before any routing."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from block_fixtures import ground_via
from cooled_board_fixtures import cooled_board
from role_fixtures import board, pad, part
from routed_block_fixtures import routed_blocks_board

from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesRequest, applied_moves
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import track_gaps
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

_HEAT = GivenRoles(heat_sources=frozenset({"Q1"}))
_DOWN = PartMove("Q1", shift=(0, 3))
_CLASS = '{"net_settings": {"classes": [{"name": "Default", "clearance": 0.6}]}}'


def _unrouted() -> str:
    """The cooled board without its vias: the zones and the keep-out alone make no board routed."""
    return "\n".join(line for line in cooled_board().splitlines() if not line.startswith("\t(via")) + "\n"


def test_a_moved_heat_part_loses_its_cooling_copper_on_a_routed_board_only() -> None:
    for text, cooled in ((cooled_board(), ("Q1",)), (_unrouted(), ())):
        moved = applied_moves(text, [_DOWN], derive_roles(read_board(text), given=_HEAT), project=None)
        assert moved.cooled == cooled
        assert ("kicad_skill:cooling Q1" in moved.text) is not bool(cooled)


def test_an_unrouted_copy_is_judged_with_the_cooling_zones_it_has(tmp_path: Path) -> None:
    copy = tmp_path / "c.kicad_pcb"
    over_r1 = part("R2", 40, 35, pad("1", 0, 0, "C"))
    text = insert_items(_unrouted(), [over_r1 + "\n"])
    copy.write_text(text, encoding="utf-8")
    request = MovesRequest(moves=(PartMove("R2", shift=(0, -10)), _DOWN), order=OrderRequest(given=_HEAT))
    data = judge_board_moves(copy, request, settings=KrtSettings(repository="")).data
    assert isinstance(data, JudgeData) and (data.routed, data.kept) == (False, True)
    assert copy.read_text(encoding="utf-8").count("cooling Q1") == text.count("cooling Q1") > 0


@pytest.mark.parametrize(("project", "gone"), [(None, 0), (_CLASS, 1)], ids=["no project", "0.6 mm"])
def test_a_ground_via_keeps_the_clearance_the_project_asks_for(project: str | None, gone: int) -> None:
    """The via stands 0.48 mm beside the block's track where it comes to lie."""
    text = routed_blocks_board(ground_via(14.9, 23.5, "near"))
    moves = [BlockMove(parts=("R1", "R2"), shift=(5, 12))]
    assert len(applied_moves(text, moves, derive_roles(read_board(text)), project=project).vias) == gone


@pytest.mark.parametrize(
    ("content", "gap"),
    [(None, None), (b"\xff\xfe{", None), (b"[]", None), (b'{"net_settings": {"classes": [{"clearance": 0.4}]}}', 0.4)],
    ids=["missing", "no UTF-8", "no object", "a class"],
)
def test_a_project_nobody_can_read_sets_no_gap(tmp_path: Path, content: bytes | None, gap: float | None) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(board(), encoding="utf-8")
    if content is not None:
        pcb.with_suffix(".kicad_pro").write_bytes(content)
    text = project_text(pcb)
    assert (text is None) is (content is None)
    assert track_gaps(text).copper == (gap or track_gaps(None).copper)
