"""Ask the engine that puts parts into rows, which lives in the router's own Python, for the rows one seed finds.

The engine is the patch ``20-part-rows.patch`` to the pinned router, compiled into its ``grid_router`` module. One seed
is one process (:mod:`~kicad_skill.adapters.krt.engine_call`), so several run side by side, each asked by
:mod:`~kicad_skill.adapters.krt.part_rows_child`. The caller hands in the runner and can stop them all through it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, Field

from kicad_skill.adapters.krt.engine_call import EngineQuestion, engine_reply, require_fit
from kicad_skill.adapters.krt.provision import KrtBuildError
from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.row_problem import PartRole, RowProblem

if TYPE_CHECKING:
    from collections.abc import Iterator

    from kicad_skill.adapters.kicad_cli.runner import ToolRunner
    from kicad_skill.adapters.krt.provision import KrtInstallation

__all__ = ["ROWS_TIMEOUT", "RowAnswer", "RowSearch", "part_rows"]

#: Seconds one seed may take: four times the longest time estimated, that of a board of 384 parts. The passes bound a
#: run; this only guards against a hang.
ROWS_TIMEOUT = 7200.0

_NAME = "part_rows"
_CHILD = Path(__file__).with_name("part_rows_child.py")
_PLACES = 4  # decimals of a shift, mm: the engine works in steps far above, the dust of its sums lies far below

_Quarters = Annotated[int, Field(ge=0, le=3)]
_MoveRow = tuple[int, float, float, _Quarters]
_RowRow = tuple[bool, float, float, tuple[int, ...]]


@dataclass(frozen=True, kw_only=True)
class RowSearch:
    """How one seed searches.

    Attributes:
        seed: the seed; the same one gives the same answer on every system.
        row_gap: the least gap of two courtyards in a row, mm.
        start: what a mm away from the start costs, in mm of link.
        passes: how long it searches.
    """

    seed: int
    row_gap: float = 0.5
    start: float = 0.6
    passes: int = 5_000_000


@dataclass(frozen=True)
class RowAnswer:
    """What one seed found.

    Attributes:
        legal: it breaks none of the engine's rules. The caller's own rules are not asked here.
        broken: by how much it breaks them, in the engine's measure; for what is not legal, where the search ended.
        moves: the parts that move, in the order of the problem. The caps of a part are in the list by themselves, so
            no move takes them along.
        rows: the parts of each row, in their order along it.
    """

    legal: bool
    broken: float
    moves: tuple[PartMove, ...]
    rows: tuple[tuple[str, ...], ...]


# A number that is none goes over as it is: the engine refuses it by its own words, where null would be a wrong type.
class _Options(BaseModel, frozen=True, extra="forbid", ser_json_inf_nan="constants"):
    passes: int
    #: The room a plug needs is in use: it is no part of an empty rectangle.
    plug_fills: bool = True
    start: float
    row_gap: float


class _Request(BaseModel, frozen=True, extra="forbid"):
    problem: RowProblem
    options: _Options
    seed: int


class _Reply(BaseModel, frozen=True, extra="forbid", strict=True, allow_inf_nan=False):
    legal: bool
    broken: float
    link: float
    crossings: int
    empty: float
    moves: tuple[_MoveRow, ...]
    rows: tuple[_RowRow, ...]


def part_rows(
    installation: KrtInstallation,
    problem: RowProblem,
    search: RowSearch,
    *,
    runner: ToolRunner,
    timeout: float = ROWS_TIMEOUT,
) -> RowAnswer:
    """The rows one seed of the engine finds for ``problem``.

    Args:
        installation: the router's build.
        problem: the board.
        search: the seed and how it searches.
        runner: runs the process; stopping it from another thread ends this call.
        timeout: seconds before the process is ended.

    Raises:
        KrtBuildError: the build has no such engine; no process was started.
        ToolStoppedError: ``runner`` was stopped before or during the run.
        ToolTimeoutError: the process ran past ``timeout``.
        ToolError: the process could not start, the engine refused the problem or the search, or the reply does not
            fit ``problem``.
    """
    if installation.rows_problem is not None:
        raise KrtBuildError(f"this router cannot put a board's parts into rows: {installation.rows_problem}")
    question = EngineQuestion(_NAME, _CHILD, _request(problem, search), _Reply)
    reply = engine_reply(installation, question, run=runner.run, timeout=timeout)
    _check(reply, problem)
    names = problem.references
    rows = tuple(tuple(names[part] for part in parts) for *_, parts in reply.rows)
    return RowAnswer(reply.legal, reply.broken, tuple(_moves(reply, problem)), rows)


def _request(problem: RowProblem, search: RowSearch) -> str:
    options = _Options(passes=search.passes, start=search.start, row_gap=search.row_gap)
    request = _Request(problem=problem, options=options, seed=search.seed)
    return request.model_dump_json(exclude={"problem": {"references", "turning_offsets", "plug_room"}})


def _check(reply: _Reply, problem: RowProblem) -> None:
    """The engine tells of every part that may move once, whether it does or not, and puts none in two rows."""
    moving = [number for number, part in enumerate(problem.parts) if part.role is not PartRole.STANDS]
    told = sorted(part for part, *_ in reply.moves)
    require_fit(told == moving, _NAME, f"it moves the parts {told}, those that may move are {moving}")
    rowed = [part for *_, parts in reply.rows for part in parts]
    sound = len({*rowed}) == len(rowed) and {*rowed} <= {*moving}
    require_fit(sound, _NAME, "a row holds a part that may not move, is unknown or is in two rows")


def _moves(reply: _Reply, problem: RowProblem) -> Iterator[PartMove]:
    for part, x, y, quarters in reply.moves:
        angle = 90.0 * quarters
        # The engine's turn leaves the part's middle where it is; the move's own takes it round the point it turns
        # about. The shift puts it back, or a round part would lie beside the place that was searched and judged.
        offset = problem.turning_offsets[part]
        carried = turn(offset, angle)
        beside = (offset[0] - carried[0], offset[1] - carried[1])
        # + 0.0 makes -0.0 a plain 0
        shift = (round(x + beside[0], _PLACES) + 0.0, round(y + beside[1], _PLACES) + 0.0)
        if quarters or shift != (0, 0):
            yield PartMove(problem.references[part], shift=shift, rotate=angle, caps_along=False)
