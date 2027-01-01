"""A board with two routed blocks in a folder of its own, and the stand-in router ``board apply-moves`` runs on it."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from block_fixtures import BLOCKS
from krt_fixtures import fake_build
from routed_block_fixtures import routed_blocks_board

from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.moves import BlockMove, PartMove


def is_cut_out(text: str) -> bool:
    """Whether the outline of :func:`outlined_blocks_board` is not on it, as the stand-in or KiCad wrote it."""
    return re.search(r"\(start 0 0\)\s*\(end 50 40\)", text) is None


def _nets(run: list[str]) -> list[str]:
    rest = run[run.index("--nets") + 1 :]
    return rest[: next((at for at, word in enumerate(rest) if word.startswith("--")), len(rest))]


@dataclass
class MovesBench:
    """A board file, and what the stand-in router was asked and given."""

    folder: Path
    settings: KrtSettings

    @property
    def pcb(self) -> Path:
        return self.folder / "b.kicad_pcb"

    @property
    def written(self) -> str:
        return self.pcb.read_text(encoding="utf-8")

    def given(self, run: int = 0) -> str:
        """The board that run of the router was given, the first one by default."""
        return (self.folder / "given" / f"{run}.kicad_pcb").read_text(encoding="utf-8")

    def runs(self) -> list[list[str]]:
        log = self.folder / "krt.log"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [json.loads(line)["argv"][2:] for line in lines]

    def cut_outs(self) -> list[list[str]]:
        """The nets of each run on a cut-out, in order."""
        return [_nets(run) for at, run in enumerate(self.runs()) if is_cut_out(self.given(at))]

    def request(self, *moves: PartMove | BlockMove, keep: Keep = Keep.ALWAYS) -> MovesRequest:
        return MovesRequest(moves=moves, order=OrderRequest(given=GivenRoles(blocks=BLOCKS)), keep=keep)

    def apply(self, *moves: PartMove | BlockMove, keep: Keep = Keep.ALWAYS) -> tuple[Outcome, MovesData]:
        request = self.request(*moves, keep=keep)
        outcome = apply_board_moves(self.pcb, request, settings=self.settings)
        assert isinstance(outcome.data, MovesData), outcome.data
        return outcome, outcome.data


def moves_bench(folder: Path, monkeypatch: pytest.MonkeyPatch) -> MovesBench:
    """The bench in ``folder`` with the board of :mod:`routed_block_fixtures`; each run's board is saved."""
    (folder / "given").mkdir()
    monkeypatch.setenv("FAKE_KRT_SAVE", str(folder / "given"))
    monkeypatch.setenv("FAKE_KRT_LOG", str(folder / "krt.log"))
    made = MovesBench(folder, fake_build(folder / "cache"))
    made.pcb.write_text(routed_blocks_board(), encoding="utf-8")
    return made


def members(text: str, block: str) -> set[str]:
    """What the one group of ``block`` on the board ``text`` holds."""
    (group,) = [group for group in board_groups(text) if group.name == f"block:{block}"]
    return set(group.members)
