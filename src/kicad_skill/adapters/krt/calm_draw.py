"""Ask the track drawing engine, which lives in the router's own Python, for a drawing or for the widest ways.

The engine is the patch ``10-calm-draw.patch`` to the pinned router, compiled into its ``grid_router`` module. One
question is one process (:mod:`~kicad_skill.adapters.krt.engine_call`): the request goes to
:mod:`~kicad_skill.adapters.krt.calm_draw_child` and the reply comes back, each checked against its model here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, TypeVar

from pydantic import BaseModel, Field

from kicad_skill.adapters.kicad_cli.runner import run_tool
from kicad_skill.adapters.krt.engine_call import EngineQuestion, engine_reply, require_fit
from kicad_skill.adapters.krt.router import ROUTE_TIMEOUT
from kicad_skill.domain.pcb.redraw_problem import Way

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.domain.pcb.redraw_problem import EngineInput

__all__ = ["Drawing", "calm_draw", "widest_ways"]

_CHILD = Path(__file__).with_name("calm_draw_child.py")

_Layer = Annotated[int, Field(ge=0, le=1)]
_XY = tuple[float, float]
_Line = tuple[float, float, float, float]
_ShapeRow = tuple[int | None, int, str, float, float, float | None, tuple[_Line, ...], tuple[_XY, ...]]
_PadRow = tuple[int, int, float, tuple[_Line, ...], tuple[_XY, ...]]
_TerminalRow = tuple[float, float, bool, bool, int]
_NetRow = tuple[float, float, float, tuple[_TerminalRow, ...], float]
_WayRow = tuple[bool, float, tuple[tuple[_Layer, tuple[_XY, ...]], ...], tuple[_XY, ...]]


class _Function(str, Enum):
    """The engine's functions, by their names in its module."""

    CALM_DRAW = "calm_draw"
    WIDEST_WAYS = "widest_ways"


class _Request(BaseModel, frozen=True, extra="forbid", allow_inf_nan=False):
    """One question to the engine; its fields are the function's arguments by name."""

    function: _Function
    grid: tuple[int, int, float]
    shapes: tuple[_ShapeRow, ...]
    pads: tuple[_PadRow, ...]
    nets: tuple[_NetRow, ...]
    starts: tuple[float, ...]
    #: Counts stay whole numbers: the engine takes no ``40.0`` for one.
    options: dict[str, int | float]


class _DrawingReply(BaseModel, frozen=True, extra="forbid", allow_inf_nan=False):
    ways: tuple[_WayRow, ...]
    touching: tuple[tuple[int, int], ...]
    searches: int
    log: tuple[str, ...]


class _WidthsReply(BaseModel, frozen=True, extra="forbid", allow_inf_nan=False):
    widths: tuple[Annotated[float, Field(ge=0)], ...]


_Reply = TypeVar("_Reply", _DrawingReply, _WidthsReply)


@dataclass(frozen=True)
class Drawing:
    """The engine's drawing of a board.

    Attributes:
        ways: one for each net asked for, in that order.
        touching: the pairs of nets, by their places, whose ways still touch.
        searches: how many ways it looked for.
        log: what it says of each start, for people.
    """

    ways: tuple[Way, ...]
    touching: tuple[tuple[int, int], ...]
    searches: int
    log: tuple[str, ...]


def calm_draw(installation: KrtInstallation, given: EngineInput, *, timeout: float = ROUTE_TIMEOUT) -> Drawing:
    """The tracks the engine draws for ``given``.

    Args:
        installation: a build whose :attr:`~kicad_skill.adapters.krt.provision.KrtInstallation.drawing_problem` is
            ``None``.
        given: the nets and what they stay clear of.
        timeout: seconds before the process is stopped. It guards against a hang; the engine's own limits end a run.

    Raises:
        ToolError: the process could not start, died, ran past ``timeout`` or gave no reply that fits ``given``.
    """
    reply = engine_reply(
        installation, _question(_Function.CALM_DRAW, given, _DrawingReply), run=run_tool, timeout=timeout
    )
    nets = len(given.nets)
    require_fit(len(reply.ways) == nets, _Function.CALM_DRAW.value, f"{len(reply.ways)} ways for {nets} nets")
    known = all(0 <= net < nets for pair in reply.touching for net in pair)
    require_fit(known, _Function.CALM_DRAW.value, "a pair of touching nets names a net it was not asked for")
    return Drawing(tuple(Way(*row) for row in reply.ways), reply.touching, reply.searches, reply.log)


def widest_ways(
    installation: KrtInstallation, given: EngineInput, *, timeout: float = ROUTE_TIMEOUT
) -> tuple[float, ...]:
    """The widest track, mm, the standing copper leaves each net of ``given`` a way for; 0 where there is no way.

    The other nets that are drawn do not count, so the widths need not fit beside each other. The arguments and the
    errors are those of :func:`calm_draw`.
    """
    reply = engine_reply(
        installation, _question(_Function.WIDEST_WAYS, given, _WidthsReply), run=run_tool, timeout=timeout
    )
    count, nets = len(reply.widths), len(given.nets)
    require_fit(count == nets, _Function.WIDEST_WAYS.value, f"{count} widths for {nets} nets")
    return reply.widths


def _question(function: _Function, given: EngineInput, reply: type[_Reply]) -> EngineQuestion[_Reply]:
    request = _Request.model_validate({"function": function, **given._asdict()})
    return EngineQuestion(function.value, _CHILD, request.model_dump_json(), reply)
