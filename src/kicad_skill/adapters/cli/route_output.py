"""The text lines of the routing and footprint-move results (``--json`` prints the data itself)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.operations.placement import BlockPartMoveData
from kicad_skill.adapters.operations.routing_results import KrtBuildData, MoveData, RouteData
from kicad_skill.domain.routing.krt import DRAW_PATCH, ROWS_PATCH

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

    from kicad_skill.adapters.operations.results import WriteData
    from kicad_skill.adapters.operations.routing_results import NetChange, PlacementData

__all__ = ["routing_lines"]


def _place(placed: PlacementData) -> str:
    return f"({placed.x:g}, {placed.y:g}, {placed.angle:g})"


def _went(data: MoveData | BlockPartMoveData) -> str:
    pivot = ", ".join(f"{v:g}" for v in data.pivot)
    return f"{data.reference}: {_place(data.before)} -> {_place(data.after)}, turned about {data.about} ({pivot})"


def _note_lines(texts_note: str) -> list[str]:
    """What to do about printed texts, which stay where they were when a part moves."""
    return [f"printed texts: {texts_note}"] if texts_note else []


def _block_part_lines(data: BlockPartMoveData, *, write_lines: Callable[[WriteData], list[str]]) -> list[str]:
    """Whether the part went or stays, the scores it was judged by, and the write or why there was none."""
    moves = data.moves
    scores = [("before", moves.before), ("after", moves.after), ("without the move", moves.unmoved)]
    told = [f"{name}: {score.told()}" for name, score in scores if score is not None]
    if data.write is not None and data.write.written:
        return [_went(data), *told, *write_lines(data.write), *_note_lines(moves.texts_note)]
    stays = f"{data.reference} stays at {_place(data.before)}, asked for {_place(data.after)}"
    return [stays, *told, f"not written: {data.not_written}"]


#: What a build without one of the package's own patches cannot do.
_LOST = {DRAW_PATCH: "drawing a board's tracks anew", ROWS_PATCH: "putting a board's parts into rows"}


def _build_lines(build: KrtBuildData) -> list[str]:
    origin = "reused" if build.reused else f"built in {build.seconds:g} s"
    patches = f", patches {', '.join(build.patches)}" if build.patches else ""
    return [
        f"KiCadRoutingTools {build.module_version} at {build.commit[:12]} ({origin}{patches}): {build.root}",
        *(
            f"left out: {left.name} {left.cause.words} this source ({left.reason}). Routing works; {_LOST[left.name]}"
            " does not. For that, use the default krt.repository and krt.commit."
            for left in build.left_out
        ),
    ]


def _widths(widths: list[float]) -> str:
    return "/".join(f"{w:g}" for w in widths) or "none"


def _net_line(change: NetChange) -> str:
    tracks = f"tracks {change.tracks_before}->{change.tracks_after}, vias {change.vias_before}->{change.vias_after}"
    widths = f"width {_widths(change.widths_before)}->{_widths(change.widths_after)} mm"
    return f"  {change.net}: {tracks}, {widths}, {change.length_before_mm:g}->{change.length_after_mm:g} mm"


def _route_lines(data: RouteData) -> list[str]:
    lines = _build_lines(data.krt)
    lines += [f"run {' '.join(run.args)}: exit {run.returncode}" for run in data.runs]
    failed = [run for run in data.runs if run.returncode != 0]
    lines += [line for run in failed for line in run.log.splitlines()]
    lines.append(f"{len(data.changed_nets)} net(s) changed, {data.unchanged_nets} unchanged in {data.seconds:g} s")
    lines += [_net_line(change) for change in data.changed_nets]
    if data.drc is not None:
        by_type = ", ".join(f"{kind} {count}" for kind, count in data.drc.errors_by_type.items())
        lines.append(
            f"DRC: {data.drc.unconnected} unconnected, {data.drc.errors} error(s){f' ({by_type})' if by_type else ''}"
        )
    if data.not_written and data.write is None:  # a refused write says why itself
        lines.append(data.not_written)
    return lines


def routing_lines(data: BaseModel, *, write_lines: Callable[[WriteData], list[str]]) -> list[str] | None:
    """The text lines of a routing or move result (its write rendered by ``write_lines``), else ``None``."""
    if isinstance(data, RouteData):
        return _route_lines(data) + (write_lines(data.write) if data.write is not None else [])
    if isinstance(data, KrtBuildData):
        return _build_lines(data)
    if isinstance(data, MoveData):
        return [_went(data), *write_lines(data.write), *_note_lines(data.texts_note)]
    if isinstance(data, BlockPartMoveData):
        return _block_part_lines(data, write_lines=write_lines)
    return None
