"""Rip-up and re-route on hand-written wires and grids: what is deleted, where routes go, when the router gives up.

No KiCad library is needed: the wires are written by hand, and the router runs on a field with nothing on it
(``Field.open``) and the obstacles each test marks. Grid points are written in grid steps and turned into mm by
``at``.
"""

from __future__ import annotations

import time
import tracemalloc
from typing import TYPE_CHECKING, ClassVar

import pytest

from kicad_skill.domain.schematic.changes import LintKey, lint_lower
from kicad_skill.domain.schematic.geometry import GRID, Point, key
from kicad_skill.domain.schematic.reroute import (
    FAILED_FIRST_RETRIES,
    TURN_MAX_ATTEMPTS,
    Field,
    Lead,
    PinExit,
    Routed,
    RouteJob,
    SearchBudget,
    SearchSpent,
    Unrouted,
    merge_straight,
    parallel_run,
    rip_up,
    route_jobs,
    turned,
    wire_length,
    wired_points,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def at(x: int, y: int) -> Point:
    """The grid point ``x``, ``y`` grid steps from the origin, in mm."""
    return key((x * GRID, y * GRID))


@pytest.mark.parametrize(
    ("angle", "expected"), [(90, at(0, -2)), (180, at(-2, 0)), (270, at(0, 2))], ids=["90", "180", "270"]
)
def test_a_point_turns_counterclockwise_on_the_sheet(angle: int, expected: Point) -> None:
    """y runs down on a sheet, so a point right of the centre turned by 90 degrees lands above it."""
    assert turned(at(2, 0), at(0, 0), angle) == expected
    assert turned(at(7, 5), at(5, 5), angle) == key((expected[0] + 5 * GRID, expected[1] + 5 * GRID))


def test_a_turn_that_is_not_a_quarter_turn_is_refused() -> None:
    with pytest.raises(ValueError, match="angle 45 is not 90, 180 or 270"):
        turned(at(2, 0), at(0, 0), 45)


def test_a_run_is_deleted_around_its_corners_up_to_the_label_it_ends_at() -> None:
    wires = [(at(0, 0), at(4, 0)), (at(4, 0), at(4, 4)), (at(9, 9), at(12, 9))]
    ripped = rip_up(wires, starts=[at(0, 0)], stops=[at(4, 4)])
    assert ripped.leads == (Lead(at(0, 0), at(4, 4)),)
    assert ripped.kept == ((at(9, 9), at(12, 9)),)
    assert ripped.removed == pytest.approx(8 * GRID)


def test_a_run_stops_where_three_pieces_meet_and_the_branches_stay() -> None:
    wires = [(at(0, 0), at(4, 0)), (at(4, 0), at(4, 4)), (at(4, 0), at(4, -4))]
    ripped = rip_up(wires, starts=[at(0, 0)], stops=[])
    assert ripped.leads == (Lead(at(0, 0), at(4, 0)),)
    assert ripped.kept == ((at(4, 0), at(4, 4)), (at(4, 0), at(4, -4)))


def test_a_wire_through_a_stop_is_cut_there_and_its_far_part_kept() -> None:
    ripped = rip_up([(at(0, 0), at(8, 0))], starts=[at(0, 0)], stops=[at(4, 0)])
    assert ripped.leads == (Lead(at(0, 0), at(4, 0)),)
    assert ripped.kept == ((at(4, 0), at(8, 0)),)
    assert ripped.removed == pytest.approx(4 * GRID)


def test_a_run_through_a_start_is_two_runs_from_it() -> None:
    ripped = rip_up([(at(-3, 0), at(5, 0))], starts=[at(0, 0)], stops=[at(-3, 0), at(5, 0)])
    assert set(ripped.leads) == {Lead(at(0, 0), at(-3, 0)), Lead(at(0, 0), at(5, 0))}
    assert ripped.kept == ()


def test_a_run_between_two_starts_is_one_lead_and_a_loose_end_stops_a_run() -> None:
    wires = [(at(0, 0), at(5, 0)), (at(0, 3), at(2, 3))]
    ripped = rip_up(wires, starts=[at(0, 0), at(5, 0), at(0, 3)], stops=[])
    assert ripped.leads == (Lead(at(0, 0), at(5, 0)), Lead(at(0, 3), at(2, 3)))


def test_a_run_that_loops_back_to_its_own_start_is_deleted_and_makes_no_lead() -> None:
    loop = [(at(0, 0), at(4, 0)), (at(4, 0), at(4, 4)), (at(4, 4), at(0, 4)), (at(0, 4), at(0, 0))]
    ripped = rip_up(loop, starts=[at(0, 0)], stops=[])
    assert (ripped.leads, ripped.kept) == ((), ())
    assert ripped.removed == pytest.approx(16 * GRID)


def test_wires_no_start_reaches_are_kept_as_drawn_in_their_order() -> None:
    wires = [(at(9, 9), at(12, 9)), (at(0, 0), at(3, 0)), (at(20, 0), at(20, 7))]
    assert rip_up(wires, starts=[at(0, 0)], stops=[]).kept == ((at(9, 9), at(12, 9)), (at(20, 0), at(20, 7)))


def test_wired_points_are_the_points_a_wire_ends_on_or_runs_through() -> None:
    wires = [(at(0, 0), at(6, 0))]
    assert wired_points(wires, [at(0, 0), at(3, 0), at(3, 1), at(7, 0)]) == [at(0, 0), at(3, 0)]


def test_a_route_on_an_empty_field_is_one_straight_wire() -> None:
    routed = route_jobs(Field.open((0, 0, 10, 10)), [RouteJob(at(1, 5), at(8, 5))], wires=[])
    assert isinstance(routed, Routed)
    assert routed.wires == ((at(1, 5), at(8, 5)),)
    assert routed.length == pytest.approx(7 * GRID)
    assert routed.attempts == 1


def test_a_route_goes_around_a_taken_point_and_never_through_it() -> None:
    field = Field.open((0, 0, 10, 10))
    field.taken |= {(4, 4), (4, 5), (4, 6)}
    routed = route_jobs(field, [RouteJob(at(1, 5), at(8, 5))], wires=[])
    assert isinstance(routed, Routed)
    assert len(routed.wires) >= 3, routed.wires  # around the wall: two bends at least
    cells = {key((x * GRID, y * GRID)) for x in range(11) for y in range(11)}
    on_route = {p for p in cells if any(p in w or _between(p, w) for w in routed.wires)}
    assert not on_route & {at(4, 4), at(4, 5), at(4, 6)}
    assert routed.wires[0][0] == at(1, 5)
    assert routed.wires[-1][1] == at(8, 5)


def _between(p: Point, w: tuple[Point, Point]) -> bool:
    (ax, ay), (bx, by) = w
    return min(ax, bx) <= p[0] <= max(ax, bx) and min(ay, by) <= p[1] <= max(ay, by)


def test_a_route_with_two_equal_paths_takes_the_one_with_fewer_bends() -> None:
    field = Field.open((0, 0, 10, 10))
    routed = route_jobs(field, [RouteJob(at(1, 1), at(6, 4))], wires=[])
    assert isinstance(routed, Routed)
    assert len(routed.wires) == 2  # one bend, never a staircase


def test_the_spacing_cost_keeps_a_route_a_step_off_a_wire_when_two_bends_pay_for_it() -> None:
    """Straight along the wire costs 1 + NEAR_COST per step; one row further out costs two bends."""
    field = Field.open((0, -1, 10, 4))
    wire = {(x, 0) for x in range(11)}
    field.taken |= wire | {(0, 1), (10, 1)}
    field.near |= {(x, y) for x in range(11) for y in (-1, 1)}
    routed = route_jobs(field, [RouteJob(at(0, 1), at(10, 1))], wires=[])
    assert isinstance(routed, Routed)
    assert parallel_run([(at(0, 0), at(10, 0))], [(at(0, 0), at(10, 0)), *routed.wires]) is None, routed.wires


def test_a_route_pays_to_keep_out_of_a_part_s_text() -> None:
    field = Field.open((0, 0, 10, 4))
    field.text |= {e for x in range(1, 9) for e in (((x, 2), (x + 1, 2)), ((x + 1, 2), (x, 2)))}
    routed = route_jobs(field, [RouteJob(at(0, 2), at(10, 2))], wires=[])
    assert isinstance(routed, Routed)
    assert len(routed.wires) == 3, routed.wires  # out of the text's row and back: cheaper than eight steps in it


def test_an_early_route_keeps_clear_of_a_later_route_s_end() -> None:
    """The short job's cheapest path passes the one point next to the long job's end; it pays to go round."""
    field = Field.open((0, 0, 8, 6))
    field.taken |= {(8, 3), (8, 5), (5, 2)}
    field.taken |= {(0, 0), (8, 4), (4, 4), (7, 2)}  # the ends, as a pin's point is
    routed = route_jobs(field, [RouteJob(at(0, 0), at(8, 4)), RouteJob(at(4, 4), at(7, 2))], wires=[])
    assert isinstance(routed, Routed)
    assert routed.attempts == 1


def _wall(field: Field, x: int, ys: range, owner: str) -> None:
    """Block both directions of the edges crossing the line between columns ``x`` and ``x + 1`` at rows ``ys``."""
    for y in ys:
        for edge in (((x, y), (x + 1, y)), ((x + 1, y), (x, y))):
            field.blocked.add(edge)
            field.owners.setdefault(edge, set()).add(owner)


def test_a_route_never_crosses_a_blocked_edge() -> None:
    field = Field.open((0, 0, 6, 6))
    _wall(field, 2, range(5), "")
    routed = route_jobs(field, [RouteJob(at(0, 2), at(6, 2))], wires=[])
    assert isinstance(routed, Routed)
    assert ((0.0, 6.35), (7.62, 6.35)) in routed.wires, routed.wires  # round the wall at row 5, the first open row


def test_a_pin_s_lead_passes_its_own_part_s_body_and_no_other() -> None:
    """Straight out of R1's pin the route may cross R1's own outline; R9's outline stays closed to it."""
    routed = {}
    for owner in ("R1", "R9"):
        field = Field.open((0, 0, 6, 6))
        field.pins[(0, 2)] = PinExit("R1", (1, 0))
        _wall(field, 2, range(5), owner)
        routed[owner] = route_jobs(field, [RouteJob(at(0, 2), at(6, 2))], wires=[])
    assert isinstance(routed["R1"], Routed)
    assert routed["R1"].wires == (((0.0, 2.54), (7.62, 2.54)),)
    assert isinstance(routed["R9"], Routed)
    assert len(routed["R9"].wires) > 1, routed["R9"].wires


def test_a_route_ending_at_a_pin_arrives_along_the_pin_s_line() -> None:
    """Left-then-down is cheaper by the spacing cost at (3, 3), but it arrives across the pin's line."""
    field = Field.open((0, 0, 8, 8))
    field.pins[(0, 5)] = PinExit("R1", (1, 0))
    field.near.add((3, 3))
    routed = route_jobs(field, [RouteJob(at(3, 0), at(0, 5))], wires=[])
    assert isinstance(routed, Routed)
    assert routed.wires[-1:] == (((3.81, 6.35), (0.0, 6.35)),), routed.wires


def _beside_a_line_end(*, corner: bool) -> Routed | Unrouted | SearchSpent:
    """A route from (5, 0) to (2, 5), where a kept wire from (0, 5) ends; with ``corner`` a second wire ends there.

    Left-then-down costs 12 and turns a corner at the line's end, which reads as a junction (12 more, three times
    a pin's 4). Arriving along the line costs 18 at best (right one step, down, left: columns 3 to 5 pay the
    spacing cost), so only the line end's price makes it win.
    """
    field = Field.open((0, 0, 8, 8))
    field.near |= {(x, y) for x in (3, 4, 5) for y in (1, 2, 3)}
    kept = [(at(0, 5), at(2, 5))] + ([(at(2, 5), at(2, 8))] if corner else [])
    return route_jobs(field, [RouteJob(at(5, 0), at(2, 5))], wires=kept)


def test_a_route_to_a_line_s_end_continues_the_line_straight() -> None:
    routed = _beside_a_line_end(corner=False)
    assert isinstance(routed, Routed)
    assert routed.wires, routed
    (x0, y0), end = routed.wires[-1]
    assert (end, y0) == ((2.54, 6.35), 6.35), routed.wires
    assert x0 > 2.54, routed.wires  # from the right: on, not back over, the line from (0, 5)


def test_a_route_to_a_corner_has_no_line_to_continue() -> None:
    routed = _beside_a_line_end(corner=True)
    assert isinstance(routed, Routed)
    assert routed.wires[-1:] == (((2.54, 0.0), (2.54, 6.35)),), routed.wires


def test_a_walled_in_goal_stops_after_the_first_attempt() -> None:
    """Drawn first, with nothing else on the field yet, it found no path: no other order can give it one."""
    field = Field.open((0, 0, 10, 10))
    field.taken |= {(7, 5), (9, 5), (8, 4), (8, 6)}
    routed = route_jobs(field, [RouteJob(at(1, 5), at(8, 5))], wires=[])
    assert isinstance(routed, Unrouted)
    assert routed.attempts == 1
    assert routed.detail() == "no route from (1.27, 6.35) to (10.16, 6.35) (attempts: 1)"


def _bottleneck() -> tuple[Field, list[RouteJob]]:
    """The short job's cheapest path takes the one cell the long job must pass; it has a longer way round."""
    field = Field.open((0, -2, 6, 4))
    field.taken |= {(3, 0), (3, 1), (3, 3), (3, 4), (0, 1), (1, 1), (0, 3), (1, 3), (2, 3)}
    field.taken |= {(0, 2), (6, 2), (2, 1), (4, 1)}  # the ends, as a pin's point is
    return field, [RouteJob(at(0, 2), at(6, 2)), RouteJob(at(2, 1), at(4, 1))]


def test_a_job_that_found_no_path_is_drawn_first_in_the_next_attempt() -> None:
    field, jobs = _bottleneck()
    routed = route_jobs(field, jobs, wires=[])
    assert isinstance(routed, Routed)
    assert routed.attempts == 2
    assert routed.wires[0] == (at(0, 2), at(6, 2))  # the long job, drawn first this time, runs straight


def test_the_shortest_job_is_drawn_first() -> None:
    field, jobs = _bottleneck()
    routed = route_jobs(field, jobs, wires=[], max_attempts=1)
    assert isinstance(routed, Unrouted)
    assert routed.job == jobs[0]  # the short one went first and took the long one's only way through


def _crossing_pairs() -> tuple[Field, list[RouteJob]]:
    """Two jobs across one box: whichever is drawn first cuts the other off, in every order."""
    field = Field.open((0, 0, 4, 4))
    field.taken |= {(0, 2), (4, 2), (2, 0), (2, 4)}
    return field, [RouteJob(at(0, 2), at(4, 2)), RouteJob(at(2, 0), at(2, 4))]


class _CountingField(Field):
    """A field that counts the attempts drawn on it (each attempt draws on its own copy)."""

    copies = 0

    def copy(self) -> Field:
        _CountingField.copies += 1
        return super().copy()


def test_the_router_stops_at_the_attempt_cap_and_reports_every_attempt() -> None:
    field, jobs = _crossing_pairs()
    counting = _CountingField(field.bounds, field.taken)
    _CountingField.copies = 0
    started = time.perf_counter()
    routed = route_jobs(counting, jobs, wires=[])
    elapsed = time.perf_counter() - started
    assert isinstance(routed, Unrouted)
    assert routed.attempts == TURN_MAX_ATTEMPTS
    assert _CountingField.copies == TURN_MAX_ATTEMPTS
    assert elapsed < 5.0, elapsed  # measured about 0.05 s: 64 attempts of two searches on 25 points


class _RecordingField(Field):
    """A field that logs, per attempt, the start of each job drawn on it before the first that failed."""

    log: ClassVar[list[list[Point]]] = []  # one log shared by every copy, reset by the test

    def copy(self) -> Field:
        _RecordingField.log.append([])
        return _RecordingField(self.bounds, set(self.taken), self.blocked, self.owners, self.text, set(self.near))

    def add(self, path: Sequence[tuple[int, int]]) -> None:
        _RecordingField.log[-1].append(at(*path[0]))
        super().add(path)


def test_failed_first_retries_come_first_then_fixed_orders_of_the_shortest_first_list() -> None:
    """H and V cut each other off; C, behind a wall, always routes. Shortest first: C, H, V."""
    field, (h, v) = _crossing_pairs()
    field.bounds = (0, 0, 8, 4)
    _wall(field, 4, range(5), "")
    c = RouteJob(at(5, 0), at(6, 0))
    recording = _RecordingField(field.bounds, field.taken, field.blocked, field.owners)
    _RecordingField.log = []
    routed = route_jobs(recording, [h, v, c], wires=[], max_attempts=11)
    assert isinstance(routed, Unrouted)
    hs, vs, cs = h.start, v.start, c.start
    failed_first = [[cs, hs], [vs, cs], [hs], [vs], [hs], [vs], [hs]]  # attempts 1-7: the failed job moved first
    fixed = [[vs, cs], [hs, cs], [vs], [cs, hs]]  # attempts 8-11: place (i + 1) * m + r modulo 5, m = 2, 3, 4, 1
    assert _RecordingField.log == failed_first + fixed


def test_a_smaller_cap_is_kept_and_a_cap_below_one_is_refused() -> None:
    field, jobs = _crossing_pairs()
    routed = route_jobs(field, jobs, wires=[], max_attempts=FAILED_FIRST_RETRIES + 3)
    assert isinstance(routed, Unrouted)
    assert routed.attempts == FAILED_FIRST_RETRIES + 3
    with pytest.raises(ValueError, match="max_attempts 0 is below 1"):
        route_jobs(field, jobs, wires=[], max_attempts=0)


def test_no_jobs_route_at_once() -> None:
    assert route_jobs(Field.open((0, 0, 1, 1)), [], wires=[]) == Routed((), 0.0, 1)


def test_a_budget_holding_the_steps_a_route_takes_routes_it_and_one_step_less_does_not() -> None:
    """Every state a search takes off its queue is one step of the budget; the route's own count is the boundary."""
    job = RouteJob(at(1, 5), at(8, 5))
    counted = SearchBudget(10_000)
    assert isinstance(route_jobs(Field.open((0, 0, 10, 10)), [job], wires=[], budget=counted), Routed)
    needed = counted.used
    assert needed > 0
    exact = SearchBudget(needed)
    assert isinstance(route_jobs(Field.open((0, 0, 10, 10)), [job], wires=[], budget=exact), Routed)
    assert exact.used == needed
    short = SearchBudget(needed - 1)
    assert route_jobs(Field.open((0, 0, 10, 10)), [job], wires=[], budget=short) == SearchSpent(job, 1)
    assert short.used == needed - 1


def test_one_budget_shared_by_two_routings_refuses_the_second_when_the_first_used_it_up() -> None:
    job = RouteJob(at(1, 5), at(8, 5))
    counted = SearchBudget(10_000)
    route_jobs(Field.open((0, 0, 10, 10)), [job], wires=[], budget=counted)
    shared = SearchBudget(2 * counted.used - 1)
    assert isinstance(route_jobs(Field.open((0, 0, 10, 10)), [job], wires=[], budget=shared), Routed)
    assert route_jobs(Field.open((0, 0, 10, 10)), [job], wires=[], budget=shared) == SearchSpent(job, 1)
    assert shared.used == shared.steps


def test_a_spent_budget_still_routes_no_jobs_and_a_budget_below_zero_is_refused() -> None:
    assert route_jobs(Field.open((0, 0, 1, 1)), [], wires=[], budget=SearchBudget(0)) == Routed((), 0.0, 1)
    with pytest.raises(ValueError, match="search steps -1 is below 0"):
        SearchBudget(-1)


@pytest.mark.parametrize(
    ("after", "before", "lower"),
    [
        (LintKey(0, 1, 0), LintKey(0, 3, 0), True),
        (LintKey(0, 3, 0), LintKey(0, 3, 0), False),
        (LintKey(0, 0, 1), LintKey(0, 0, 2), True),
        (LintKey(1, 5, 0), LintKey(2, 0, 0), True),
        (LintKey(0, 2, 0), LintKey(0, 1, 5), False),
        (LintKey(1, 0, 0), LintKey(0, 9, 9), False),
    ],
    ids=[
        "fewer warnings",
        "the same",
        "fewer crossings, the rest the same",
        "an error fewer outweighs more warnings",
        "a warning more outweighs fewer crossings",
        "an error more outweighs everything else",
    ],
)
def test_the_lint_is_lower_by_errors_then_warnings_then_crossings(
    after: LintKey, before: LintKey, *, lower: bool
) -> None:
    assert lint_lower(after, before) is lower


def test_a_new_wire_meeting_another_in_line_is_joined_unless_something_sits_there() -> None:
    old, new = (at(0, 0), at(3, 0)), (at(3, 0), at(6, 0))
    assert merge_straight([old, new], [new], held=[]) == [(at(0, 0), at(6, 0))]
    assert merge_straight([old, new], [new], held=[at(3, 0)]) == [old, new]
    assert merge_straight([old, new], [], held=[]) == [old, new]  # two old wires stay as drawn
    corner = (at(3, 0), at(3, 4))
    assert merge_straight([old, corner], [corner], held=[]) == [old, corner]


def test_a_new_run_beside_a_wire_is_reported_and_one_drawn_before_is_not() -> None:
    wire, beside, far = (at(0, 0), at(6, 0)), (at(0, 1), at(6, 1)), (at(0, 2), at(6, 2))
    assert parallel_run([wire], [wire, beside]) == "wires run 1.27 mm apart side by side at (0, 0) and (0, 1.27)"
    assert parallel_run([wire, beside], [wire, beside]) is None
    assert parallel_run([wire], [wire, far]) is None
    up, up_beside = (at(0, 0), at(0, 6)), (at(1, 0), at(1, 6))
    assert parallel_run([up], [up, up_beside]) is not None


def test_wire_length_adds_the_lengths() -> None:
    assert wire_length([(at(0, 0), at(4, 0)), (at(4, 0), at(4, -3))]) == pytest.approx(7 * GRID)


def _peak(size: int) -> int:
    """Peak traced bytes of a route across an empty square field ``size`` grid steps wide."""
    field = Field.open((0, 0, size, size))
    tracemalloc.start()
    try:
        routed = route_jobs(field, [RouteJob(at(0, 0), at(size, size))], wires=[])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert isinstance(routed, Routed)
    return peak


def test_a_route_holds_memory_bounded_by_the_field_not_by_anything_else() -> None:
    """The search keeps at most four states per grid point of its bounds; a field four times as large may cost at
    most about four times as much (measured: 1.3 to 1.7 KB per grid point from 10 to 80 steps wide)."""
    small, large = _peak(20), _peak(40)
    assert large < 6 * small, (small, large)
    assert large < 41 * 41 * 2048, large
