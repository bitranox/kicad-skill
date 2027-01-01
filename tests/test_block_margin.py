"""How far ``board route-blocks`` grows a block's courtyards when the project beside the board cannot be read."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kicad_skill.adapters.operations.block_route import block_margin

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("project", [b"\xff\xfe{", b"{}"], ids=["no UTF-8", "nothing set"])
def test_a_project_that_says_nothing_gives_the_usual_margin(tmp_path: Path, project: bytes) -> None:
    pcb = tmp_path / "p.kicad_pcb"
    usual = block_margin(pcb, None)
    pcb.with_suffix(".kicad_pro").write_bytes(project)
    assert block_margin(pcb, None) == usual
