"""The text lines of ``board align-parts`` (``--json`` prints the data itself).

What the user has to act on is always told, a zero as well: the names without a place beside the count the board had,
the new silk overlaps, and what to do about printed texts, which stay where they were while the parts moved.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from kicad_skill.adapters.operations.align_report import AlignPartsData

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pydantic import BaseModel

    from kicad_skill.adapters.operations.align_finish import SilkOverlap
    from kicad_skill.adapters.operations.align_report import FiguresData, FinishedData, PlugData
    from kicad_skill.adapters.operations.results import WriteData
    from kicad_skill.domain.pcb.edge_gaps import EdgeGap

__all__ = ["align_lines"]


def align_lines(data: BaseModel, *, write_lines: Callable[[WriteData], list[str]]) -> list[str] | None:
    """The text lines of an ``align-parts`` result (its write rendered by ``write_lines``), else ``None``."""
    if not isinstance(data, AlignPartsData):
        return None
    lines = [*_standing_lines(data), *_search_lines(data)]
    if data.after is not None:
        lines += [*_placement_lines(data), *_left_lines(data)]
    whole = any(one.report.failed is None for one in data.finished)
    lines += [_finished_line(one, why=whole) for one in data.finished]
    if data.write is not None:
        lines += write_lines(data.write)
    if data.not_written and (data.write is None or data.write.written):  # a refused write says why itself
        lines.append(f"not written: {data.not_written}")
    return [*lines, f"{data.seconds:g} s"]


def _standing_lines(data: AlignPartsData) -> list[str]:
    reasons: dict[str, list[str]] = defaultdict(list)
    for part in data.standing:
        reasons[part.reason.value].append(part.reference)
    return [f"{len(stay)} part(s) stay ({reason}): {', '.join(stay)}" for reason, stay in reasons.items()]


def _search_lines(data: AlignPartsData) -> list[str]:
    if data.before is None:
        return []
    passed = sum(one.passed for one in data.seeds)
    return [f"{len(data.seeds)} seed(s), {passed} within all conditions, {data.candidates} different placement(s)"]


def _placement_lines(data: AlignPartsData) -> list[str]:
    """The figures before and after, and what stands in rows now."""
    if data.before is None or data.after is None:
        return []
    kind = "written" if data.write is not None and data.write.written else "the best one"
    lines = [f"seed {data.seed}, {kind}: {len(data.moves)} part(s) moved", *_figure_lines(data.before, data.after)]
    lines += [f"  worth it: {data.worth.value}"] if data.worth is not None else []
    lines += [f"  row: {' '.join(row)}" for row in data.rows]
    lines += [f"  in no row: {one.reference}, {one.reason.value}" for one in data.standing_alone]
    lines.append(_room_line(data))
    lines += [_plug_line(pair, "move one by hand") for pair in data.plug_room]
    lines += [_plug_line(pair, "both parts stay") for pair in data.plug_room_standing]
    lines += [
        f"  {reference} lies {abs(by):g} mm {'further from' if by > 0 else 'nearer to'} the pin it serves"
        for reference, by in data.bulk_growth.items()
        if by
    ]
    return lines


def _figure_lines(before: FiguresData, after: FiguresData) -> list[str]:
    return [
        f"  figure {before.figure} -> {after.figure} (lower is calmer): {before.lines} -> {after.lines} lines, "
        f"{len(before.turned)} -> {len(after.turned)} turned, {len(before.uneven)} -> {len(after.uneven)} uneven",
        f"  airwires {before.airwires:g} -> {after.airwires:g} mm, {before.crossings} -> {after.crossings} crossings; "
        f"largest empty area {before.empty:g} -> {after.empty:g} mm2",
    ]


def _room_line(data: AlignPartsData) -> str:
    """Which rule held for the room at the plugs: the one number asked for, or the table."""
    if data.plug_room_asked is None:
        return "  plug room: by the type of each connector"
    return f"  plug room: {data.plug_room_asked:g} mm at every connector and switch, as asked"


def _plug_line(pair: PlugData, way: str) -> str:
    return (
        f"  {pair.missing:g} mm of plug room missing between {pair.first} and {pair.second}: {way}. "
        f"{pair.plug} ({pair.family}) wants {pair.wanted:g} mm there"
    )


def _left_lines(data: AlignPartsData) -> list[str]:
    """What the user has to look at: names, silk, printed texts, findings that stay, and how the tracks look."""
    if data.before is None or data.after is None:
        return []
    left = data.after.names_left
    named = f": {', '.join(left)}" if left else ""
    lines = [f"names without a place: {len(left)}, before {len(data.before.names_left)}{named}"]
    if data.new_silk_overlaps is not None:
        lines += [f"new silk overlaps: {len(data.new_silk_overlaps)}", *_overlap_lines(data.new_silk_overlaps)]
    if data.edge_gap is not None:
        lines.append(_edge_line(data.edge_gap))
    if data.texts_note:
        lines.append(f"printed texts: {data.texts_note}")
    lines += [f"[{one.severity}] {one.rule}, as before: {one.message}" for one in data.kept_findings]
    if data.look_after is not None:
        was = data.look_before
        vias, length = (f"{was.signal_vias} -> ", f"{was.length:g} -> ") if was is not None else ("", "")
        lines.append(f"tracks: {vias}{data.look_after.signal_vias} signal vias, {length}{data.look_after.length:g} mm")
    if data.taken_off:
        gone = sum(one.tracks for one in data.taken_off), sum(one.vias for one in data.taken_off)
        lines.append(f"old routing gone: {gone[0]} track(s) and {gone[1]} via(s) of {len(data.taken_off)} net(s)")
    return lines


def _overlap_lines(overlaps: Iterable[SilkOverlap]) -> list[str]:
    """Each pair once: two lines of one drawing that touch the same text are two overlaps."""
    return [f"  {first} with {second}" for first, second in dict.fromkeys((one.first, one.second) for one in overlaps)]


def _edge_line(gap: EdgeGap) -> str:
    (x, y), (to_x, to_y) = gap.start, gap.end
    return (
        f"ground vias along the edge: {gap.after:g} mm without one from ({x:g}, {y:g}) to ({to_x:g}, {to_y:g}), "
        f"{gap.before:g} mm at the start"
    )


def _finished_line(one: FinishedData, *, why: bool) -> str:
    """How one placement ended. Without ``why`` its reason is left out: ``not_written`` has each when none is whole."""
    steps = ", ".join(f"{step.step.value} {step.seconds:g} s" for step in one.report.steps)
    failed = one.report.failed
    reason = f": {failed.reason}" if failed is not None and why else ""
    end = "whole" if failed is None else f"ended at {failed.step.value}{reason}"
    return f"seed {one.seed}, figure {one.figure}: {end} ({steps})"
