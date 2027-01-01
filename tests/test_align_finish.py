"""Finishing a tidied placement: the order of the steps, what ends a candidate, and what ends the run.

The commands are stand-ins that write a scripted board and record their call; the judging and the staging are real.
"""

from __future__ import annotations

import errno
import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from test_pcb_ground_lattice import BOARD, drawn, zone
from test_pcb_screw_rings import screw, segment, via

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import KicadCliError, ToolError, ToolMissingError, ToolStoppedError
from kicad_skill.adapters.krt.provision import KrtBuildError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.align_finish import (
    FinishedBoard,
    FinishStep,
    FinishSteps,
    StartBoard,
    cannot_finish,
    finished,
    measured_start,
)
from kicad_skill.adapters.operations.ground_vias import (
    GroundViasData,
    GroundViasInput,
    RingData,
    RingLeftOut,
    ScrewHoleData,
)
from kicad_skill.adapters.operations.place_auto import LabelData, LabelledBoard
from kicad_skill.adapters.operations.pour_check import PourCheckData, PourNetData
from kicad_skill.adapters.operations.redraw_tracks import KnownOfBoard, RedrawData
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, Skipped, WriteData
from kicad_skill.adapters.operations.routing_results import KrtRunData, RouteData
from kicad_skill.domain.check.report import DrcReport, ReportItem, Severity, Violation
from kicad_skill.domain.pcb.edge_gaps import EdgeGap
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.screw_rings import RingReason
from kicad_skill.domain.routing.krt import KrtSourceError
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.routing.order import OrderRequest

SETTINGS = KrtSettings()
HOLE = (8.0, 8.0)
WRITTEN = WriteData(path="b.kicad_pcb", verdict=Verdict.ALLOW, reason="")
REFUSED = WriteData(path="b.kicad_pcb", verdict=Verdict.REFUSE_LOCKED, reason="open in KiCad")


def circle(at: tuple[float, float] = HOLE) -> str:
    return (
        f"(gr_circle (center {at[0]} {at[1]}) (end {at[0] + 3.2} {at[1]}) (stroke (width 0) (type solid)) (fill yes)"
        ' (layer "F.Mask") (uuid "mask-1"))'
    )


def ring(count: int = 12, at: tuple[float, float] = HOLE) -> list[str]:
    turns = [math.tau * k / 12 for k in range(count)]
    return [
        via((round(at[0] + 2.7 * math.cos(t), 3), round(at[1] + 2.7 * math.sin(t), 3)), "GND", f"r{k}")
        for k, t in enumerate(turns)
    ]


def edge_row(*, bottom_only: bool = False) -> list[str]:
    xs = [0.9 + 2.5 * k for k in range(20)]
    ys = [0.9 + 2.5 * k for k in range(16)]
    spots = [(x, 39.1) for x in xs]
    if not bottom_only:
        spots += [(x, 0.9) for x in xs] + [(0.9, y) for y in ys] + [(49.1, y) for y in ys]
    return [via(spot, "GND", f"e{k}") for k, spot in enumerate(spots)]


def silk_part(ref: str, at: tuple[float, float], text: str, *, tag: str = "") -> str:
    """A part with a rectangle and a letter on the silkscreen; ``tag`` goes into the UUIDs of its items."""
    return (
        f'(footprint "Lib:P" (layer "F.Cu") (uuid "part-{ref}") (at {at[0]} {at[1]})'
        f' (property "Reference" "{ref}" (at 0 -2) (layer "F.SilkS") (uuid "name-{ref}{tag}"))'
        f' (fp_rect (start -1 -1) (end 1 1) (stroke (width 0.1) (type solid)) (layer "F.SilkS")'
        f' (uuid "box-{ref}{tag}"))'
        f' (fp_text user "{text}" (at 1 1) (layer "F.SilkS") (uuid "text-{ref}{tag}"))'
        f' (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "SIG") (uuid "pad-{ref}")))'
    )


PARTS = (screw("H1", HOLE), silk_part("Q7", (20, 20), "E"), silk_part("R9", (30, 20), "x"))
TRACK = segment("SIG", (20, 20), (30, 20))
#: The user's board: routed, a ring round its screw hole and a row of ground vias along its edge.
START = drawn(*PARTS, TRACK, circle(), *ring(), *edge_row())
#: The candidate as the search hands it over: the circle of the ring is still there, its vias are not.
TEXT = drawn(*PARTS, circle())
ROUTED = drawn(*PARTS, TRACK, circle())


def drc(*errors: str, open_links: int = 0, silk: Sequence[tuple[str, str]] = ()) -> DrcReport:
    found = [Violation(type=kind, severity=Severity.ERROR) for kind in errors]
    found += [
        Violation(
            type="silk_overlap", severity=Severity.WARNING, items=(ReportItem(uuid=first), ReportItem(uuid=second))
        )
        for first, second in silk
    ]
    links = tuple(Violation(type="unconnected_items", severity=Severity.ERROR) for _ in range(open_links))
    return DrcReport(violations=tuple(found), unconnected_items=links)


def reported(kind: str, items: Sequence[str]) -> DrcReport:
    """A report with one error of ``kind`` that names the items of these UUIDs."""
    named = tuple(ReportItem(uuid=one) for one in items)
    return DrcReport(violations=(Violation(type=kind, severity=Severity.ERROR, items=named),))


def answered(data: RouteData | RedrawData | GroundViasData | RefusedData, answer: Answer = Answer.YES) -> Outcome:
    return Outcome(command="the route step", answer=answer, data=data)


def route_data(write: WriteData | None = WRITTEN, *, runs: Sequence[KrtRunData] = (), why: str = "") -> RouteData:
    return RouteData.model_construct(runs=list(runs), not_written=why, write=write)


def hole_data(ref: str = "H1") -> ScrewHoleData:
    return ScrewHoleData(part=ref, number="", net="", x=HOLE[0], y=HOLE[1], diameter=3.2)


def ring_data(lost: int = 0) -> RingData:
    return RingData(hole=hole_data(), net="GND", vias=12 - lost, lost=lost, standing=0, tracks_removed=0, openings=[])


def vias_data(*rings: RingData, left_out: Sequence[RingLeftOut] = (), not_written: str = "") -> GroundViasData:
    return GroundViasData.model_construct(rings=list(rings), rings_left_out=list(left_out), not_written=not_written)


def poured(splits: int = 0, *, nets: Sequence[str] = ("GND",)) -> Outcome:
    data = PourCheckData.model_construct(nets=[PourNetData(net=net, splits=splits, outside_pour=[]) for net in nets])
    skipped = () if nets else (Skipped(what="pour check", reason="the board has no ground pour"),)
    return Outcome(command="board pour-check", answer=Answer.NO if splits else Answer.YES, data=data, skipped=skipped)


@dataclass
class Bench:
    """Stand-ins for the commands: each writes its board, answers as scripted and notes that it was called.

    The names and the check run twice for a candidate. The first time they ask for the print alone, on a second copy:
    that is noted once, as the step it is, and answered with ``printed``.
    """

    routed: str = ROUTED
    laid: str = START
    route: Outcome = field(default_factory=lambda: answered(route_data()))
    redraw: Outcome = field(default_factory=lambda: answered(RedrawData.model_construct(not_written="")))
    vias: Outcome = field(default_factory=lambda: answered(vias_data(ring_data())))
    unnamed: list[str] = field(default_factory=list[str])
    labelled: Callable[[str], str] = str
    printed: DrcReport = field(default_factory=drc)
    printed_board: str | None = None
    report: DrcReport = field(default_factory=drc)
    pours: Outcome = field(default_factory=poured)
    raises: dict[FinishStep, BaseException] = field(default_factory=dict[FinishStep, BaseException])
    broken: Exception | None = None
    calls: list[str] = field(default_factory=list[str])
    orders: list[OrderRequest] = field(default_factory=list["OrderRequest"])
    requests: list[GroundViasInput] = field(default_factory=list[GroundViasInput])
    known: list[KnownOfBoard] = field(default_factory=list["KnownOfBoard"])
    boards: list[Path] = field(default_factory=list[Path])
    named: list[str] = field(default_factory=list[str])

    def _called(self, step: FinishStep, board: Path | None = None, text: str | None = None) -> None:
        self.calls.append(step.value)
        if board is not None:
            self.boards.append(board)
            assert board.with_suffix(".kicad_pro").is_file()
            assert board.with_suffix(".kicad_dru").is_file()
        if step in self.raises:
            raise self.raises[step]
        if board is not None and text is not None:
            board.write_text(text, encoding="utf-8")

    def _print_checked(self, board: Path) -> DrcReport:
        self.boards.append(board)
        self.named.append(board.read_text(encoding="utf-8"))
        if self.printed_board is not None:
            board.write_text(self.printed_board, encoding="utf-8")
        return self.printed

    def steps(self) -> FinishSteps:
        def route(board: Path, order: OrderRequest, settings: KrtSettings) -> Outcome:
            assert settings is SETTINGS
            self.orders.append(order)
            self._called(FinishStep.ROUTE, board, self.routed)
            return self.route

        def redraw(board: Path, known: KnownOfBoard, settings: KrtSettings) -> Outcome:
            assert settings is SETTINGS
            self.known.append(known)
            self._called(FinishStep.REDRAW, board)
            return self.redraw

        def vias(board: Path, request: GroundViasInput) -> Outcome:
            self.requests.append(request)
            self._called(FinishStep.VIAS, board, self.laid)
            return self.vias

        def names(text: str, limits: SilkLimits) -> LabelledBoard:
            assert limits.clearance > 0
            self._called(FinishStep.NAMES if FinishStep.ROUTE.value in self.calls else FinishStep.PRINT)
            return LabelledBoard(LabelData(placed=2, total=3, unchanged=self.unnamed), self.labelled(text))

        def check(board: Path) -> DrcReport:
            if self.calls[-1:] == [FinishStep.PRINT.value]:
                return self._print_checked(board)
            self._called(FinishStep.CHECK, board)
            return self.report

        def pours(board: Path) -> Outcome:
            self._called(FinishStep.POURS, board)
            return self.pours

        def works(board: Path, settings: KrtSettings) -> None:
            assert board.is_file()
            assert settings is SETTINGS
            self.calls.append("works")
            if self.broken is not None:
                raise self.broken

        return FinishSteps(route, redraw, vias, names, check, pours, works)


@pytest.fixture
def pcb(tmp_path: Path) -> Path:
    """The user's board in its folder, with a project and rules."""
    folder = tmp_path / "users"
    folder.mkdir()
    board = folder / "b.kicad_pcb"
    board.write_text(START, encoding="utf-8")
    board.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    board.with_suffix(".kicad_dru").write_text("(version 1)\n", encoding="utf-8")
    return board


def start_of(pcb: Path, text: str = START, *, hot: Sequence[str] = (), **bench: object) -> StartBoard:
    return measured_start(text, pcb=pcb, hot=hot, steps=Bench(**bench).steps())  # pyright: ignore[reportArgumentType] - the fields of Bench by name


def run(
    pcb: Path, bench: Bench, *, start: StartBoard | None = None, text: str = TEXT, roles: GivenRoles | None = None
) -> FinishedBoard:
    return finished(text, start=start or start_of(pcb), roles=roles, settings=SETTINGS, steps=bench.steps())


def failure(made: FinishedBoard) -> tuple[FinishStep, str]:
    assert made.text is None, "a candidate that failed hands over no board"
    assert made.report.failed is not None
    return made.report.failed.step, made.report.failed.reason


# --- a whole candidate


def test_the_steps_run_in_order_and_the_board_comes_back(pcb: Path) -> None:
    bench = Bench()
    made = run(pcb, bench)
    order = ["silk print", "route all", "redraw tracks", "ground vias", "place labels", "drc", "pour check"]
    assert bench.calls == order
    assert made.report.failed is None
    assert made.text == START
    assert [(done.step.value, done.answer) for done in made.report.steps] == [(name, Answer.YES) for name in order]
    assert all(done.seconds >= 0 for done in made.report.steps)
    assert made.report.skipped == ()
    assert made.report.new_silk_overlaps == ()


def test_the_steps_get_a_copy_under_the_boards_name_and_the_users_folder_stays(pcb: Path) -> None:
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in pcb.parent.iterdir()}
    bench = Bench()
    run(pcb, bench)
    assert {board.name for board in bench.boards} == {"b.kicad_pcb"}
    assert all(board.parent != pcb.parent for board in bench.boards)
    assert not any(board.parent.exists() for board in bench.boards), "the copy is deleted"
    assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in pcb.parent.iterdir()} == before


def test_the_look_of_the_result_stands_beside_the_look_of_the_start(pcb: Path) -> None:
    longer = START.replace(TRACK, segment("SIG", (20, 20), (20, 24), "s1") + segment("SIG", (20, 24), (30, 24), "s2"))
    report = run(pcb, Bench(laid=longer)).report
    assert report.look_before is not None
    assert report.look is not None
    assert (report.look_before.length, report.look_before.angular) == (10, 0)
    assert (report.look.length, report.look.angular) == (14, 1)
    assert report.look.signal_vias == 0


#: A quarter of a circle of 4 mm round (26, 24), from (26, 20) running right to (30, 24) running down.
ARC = (
    f"(arc (start 26 20) (mid {26 + 4 * math.sqrt(0.5):.6f} {24 - 4 * math.sqrt(0.5):.6f}) (end 30 24) (width 0.4)"
    ' (layer "F.Cu") (net "SIG") (uuid "arc"))'
)


@pytest.mark.parametrize(
    ("tracks", "bends"),
    [
        ((segment("SIG", (20, 20), (26, 20), "a"), ARC, segment("SIG", (30, 24), (30, 30), "b")), 0),
        ((segment("SIG", (20, 20), (26, 20), "a"), ARC, segment("SIG", (30, 24), (36, 24), "b")), 1),
        ((segment("SIG", (24, 26), (30, 26), "a"), segment("SIG", (30, 26), (30, 30), "b")), 1),
        ((segment("SIG", (24, 26), (30, 26), "a"), segment("SIG", (30, 26), (30, 30), "b", layer="B.Cu")), 0),
        ((segment("SIG", (15, 20), (20, 20), "a"), segment("SIG", (20, 20), (20, 26), "b")), 0),
        ((TRACK, segment("GND", (24, 26), (30, 26), "a"), segment("GND", (30, 26), (30, 30), "b")), 0),
    ],
    ids=["round", "beside an arc", "angular", "on two layers", "on a pad", "of a ground"],
)
def test_a_bend_without_an_arc_is_counted_beside_an_arc_too(pcb: Path, tracks: tuple[str, ...], bends: int) -> None:
    look = start_of(pcb, drawn(*PARTS, *tracks)).state.look
    assert look is not None
    assert look.angular == bends


def test_a_start_without_tracks_has_no_look(pcb: Path) -> None:
    unrouted = drawn(*PARTS, circle(), *ring(), *edge_row())
    report = run(pcb, Bench(), start=start_of(pcb, unrouted)).report
    assert report.look_before is None
    assert report.look is not None


def test_the_hot_parts_join_the_roles_of_the_caller(pcb: Path) -> None:
    bench = Bench()
    roles = GivenRoles(heat_sources=frozenset({"R9"}), power_entry=("Q7",))
    run(pcb, bench, start=start_of(pcb, hot=["U1"]), roles=roles)
    joined = roles.model_copy(update={"heat_sources": frozenset({"R9", "U1"})})
    assert (bench.orders[0].given, bench.known[0].roles) == (joined, joined)


def test_without_roles_and_hot_parts_the_route_is_given_none(pcb: Path) -> None:
    bench = Bench()
    run(pcb, bench)
    assert bench.orders[0].given is None


# --- what decides nothing


# --- how wide the tracks stood

WIDE = TRACK.replace("(width 0.4)", "(width 1.2)")


def test_the_redraw_is_told_how_wide_the_tracks_stood_on_the_board_as_read(pcb: Path) -> None:
    pcb.write_text(START.replace(TRACK, WIDE), encoding="utf-8")
    project = '{"net_settings": {"classes": [{"name": "Default", "track_width": 0.25}]}}'
    pcb.with_suffix(".kicad_pro").write_text(project, encoding="utf-8")
    bench = Bench()
    run(pcb, bench, start=start_of(pcb, START.replace(TRACK, WIDE)))
    assert (bench.known[0].stood.tracks["SIG"], bench.known[0].stood.classes["SIG"]) == (1.2, 0.25)


def test_a_net_that_came_out_narrower_is_named_with_both_widths_and_ends_nothing(pcb: Path) -> None:
    made = run(pcb, Bench(), start=start_of(pcb, START.replace(TRACK, WIDE)))
    assert made.report.failed is None
    (told,) = [one for one in made.report.skipped if one.what.startswith("width")]
    assert told.what == "width of net SIG"
    assert "mm of it is 0.4 mm wide now; its tracks were 1.2 mm wide before" in told.reason


def test_the_width_is_judged_on_the_board_to_write_and_not_on_the_routed_one(pcb: Path) -> None:
    """The route draws 0.4 mm; the step before the last leaves 1.2 mm."""
    made = run(pcb, Bench(laid=START.replace(TRACK, WIDE)), start=start_of(pcb, START.replace(TRACK, WIDE)))
    assert [one for one in made.report.skipped if one.what.startswith("width")] == []


def test_a_net_that_is_narrow_only_where_it_leaves_its_pad_is_not_named(pcb: Path) -> None:
    neck, rest = segment("SIG", (20, 20), (20.5, 20)), segment("SIG", (20.5, 20), (30, 20), "rest")
    laid = START.replace(TRACK, f"{neck}\n{rest.replace('(width 0.4)', '(width 1.2)')}")
    made = run(pcb, Bench(laid=laid), start=start_of(pcb, START.replace(TRACK, WIDE)))
    assert made.report.skipped == ()


def test_a_ground_whose_tracks_the_pour_took_over_is_not_named(pcb: Path) -> None:
    ground = segment("GND", (20, 24), (30, 24), "gnd").replace("(width 0.4)", "(width 2)")
    made = run(pcb, Bench(), start=start_of(pcb, START.replace(TRACK, f"{TRACK}\n{ground}")))
    assert made.report.skipped == ()


def test_a_board_without_tracks_asks_for_no_width_and_names_no_net(pcb: Path) -> None:
    bench = Bench()
    made = run(pcb, bench, start=start_of(pcb, START.replace(TRACK, "")))
    assert (dict(bench.known[0].stood.tracks), made.report.skipped) == ({}, ())


def test_the_answer_of_the_route_decides_nothing(pcb: Path) -> None:
    made = run(pcb, Bench(route=answered(route_data(), Answer.NO)))
    assert made.report.failed is None
    assert {done.step: done.answer for done in made.report.steps}[FinishStep.ROUTE] is Answer.NO


def test_a_name_without_a_spot_ends_nothing_and_is_told(pcb: Path) -> None:
    made = run(pcb, Bench(unnamed=["R9"]))
    assert made.report.failed is None
    assert made.report.names is not None
    assert made.report.names.unchanged == ["R9"]
    assert {done.step: done.answer for done in made.report.steps}[FinishStep.NAMES] is Answer.NO


def test_a_ring_short_of_vias_is_told_and_ends_nothing(pcb: Path) -> None:
    made = run(pcb, Bench(vias=answered(vias_data(ring_data(lost=3)))))
    assert made.report.failed is None
    assert [(one.hole.part, one.lost) for one in made.report.short_rings] == [("H1", 3)]


# --- what ends a candidate


def test_a_router_run_that_failed_ends_the_candidate(pcb: Path) -> None:
    log = KrtRunData(args=[], returncode=1, log="reading\nno room for the pads of U1\n")
    bench = Bench(route=answered(route_data(None, runs=[log], why="a router run failed"), Answer.NO))
    assert failure(run(pcb, bench)) == (FinishStep.ROUTE, "a router run failed: no room for the pads of U1")
    assert bench.calls == ["silk print", "route all", "works"]


@pytest.mark.parametrize(("write", "says"), [(None, "the route step says no"), (REFUSED, "open in KiCad")])
def test_a_board_the_route_did_not_write_ends_the_candidate(pcb: Path, write: WriteData | None, says: str) -> None:
    said = "" if write is None else write.reason
    bench = Bench(route=answered(route_data(write, why=said), Answer.NO))
    assert failure(run(pcb, bench)) == (FinishStep.ROUTE, says)


def test_a_redraw_not_accepted_ends_the_candidate(pcb: Path) -> None:
    refused = answered(RedrawData.model_construct(not_written="2 nets found no way"), Answer.NO)
    bench = Bench(redraw=refused)
    assert failure(run(pcb, bench)) == (FinishStep.REDRAW, "2 nets found no way")
    assert bench.calls == ["silk print", "route all", "redraw tracks"]


def test_a_no_of_the_vias_ends_the_candidate(pcb: Path) -> None:
    bench = Bench(vias=answered(vias_data(not_written="the pour of GND is in more pieces"), Answer.NO))
    assert failure(run(pcb, bench)) == (FinishStep.VIAS, "the pour of GND is in more pieces")


def test_a_refused_write_ends_the_candidate_with_the_guards_reason(pcb: Path) -> None:
    bench = Bench(vias=answered(RefusedData(write=REFUSED), Answer.NO))
    assert failure(run(pcb, bench)) == (FinishStep.VIAS, "open in KiCad")


def test_a_ring_the_start_had_and_the_result_lacks_ends_the_candidate(pcb: Path) -> None:
    left_out = RingLeftOut(hole=hole_data(), reason=RingReason.FOREIGN_COPPER, cause="track on SIG at 9, 9")
    bench = Bench(laid=drawn(*PARTS, TRACK, *edge_row()), vias=answered(vias_data(left_out=[left_out])))
    step, reason = failure(run(pcb, bench))
    assert step is FinishStep.VIAS
    assert reason == "the screw ring of H1 is gone: foreign-copper, track on SIG at 9, 9"


def test_the_circle_of_a_ring_without_its_vias_is_no_ring(pcb: Path) -> None:
    step, reason = failure(run(pcb, Bench(laid=drawn(*PARTS, TRACK, circle(), *edge_row()))))
    assert (step, reason) == (FinishStep.VIAS, "the screw ring of H1 is gone")


def test_a_ring_the_start_had_not_ends_nothing(pcb: Path) -> None:
    left_out = RingLeftOut(hole=hole_data(), reason=RingReason.OFF_POUR, cause="")
    bare = drawn(*PARTS, TRACK, *edge_row())
    made = run(pcb, Bench(laid=bare, vias=answered(vias_data(left_out=[left_out]))), start=start_of(pcb, bare))
    assert made.report.failed is None


def test_two_holes_of_one_reference_are_two_rings(pcb: Path) -> None:
    twin = screw("H1", (42, 8)).replace("part-H1", "part-other")
    second = (42.0, 8.0)
    twice = drawn(*PARTS, twin, TRACK, circle(), circle(second), *ring(), *ring(at=second), *edge_row())
    once = drawn(*PARTS, twin, TRACK, circle(), *ring(), *edge_row())
    assert run(pcb, Bench(laid=twice), start=start_of(pcb, twice)).report.failed is None
    assert failure(run(pcb, Bench(laid=once), start=start_of(pcb, twice)))[0] is FinishStep.VIAS


def test_an_edge_row_the_start_had_and_the_result_lacks_ends_the_candidate(pcb: Path) -> None:
    step, reason = failure(run(pcb, Bench(laid=drawn(*PARTS, TRACK, circle(), *ring()))))
    assert step is FinishStep.VIAS
    assert reason == "the row of ground vias along the edge is gone: along 0% of the outline, 100% at the start"


def _row_without(*spots: tuple[float, float]) -> list[str]:
    """The edge row without the vias at ``spots``."""
    return [one for one in edge_row() if not any(f"(at {x:g} {y:g})" in one for x, y in spots)]


_TOP = ((15.9, 0.9), (18.4, 0.9), (20.9, 0.9))
_LEFT = ((0.9, 10.9), (0.9, 13.4), (0.9, 15.9), (0.9, 18.4))


def _laid(row: list[str]) -> str:
    return drawn(*PARTS, TRACK, circle(), *ring(), *row)


def test_a_gap_the_edge_row_got_is_told_and_ends_nothing(pcb: Path) -> None:
    made = run(pcb, Bench(laid=_laid(_row_without(*_TOP))))
    assert made.report.failed is None
    assert made.report.edge_gap == EdgeGap(before=2.5, after=10, start=(13.4, 0.9), end=(23.4, 0.9))


def test_a_longer_gap_the_start_had_elsewhere_hides_no_new_one(pcb: Path) -> None:
    start = start_of(pcb, _laid(_row_without(*_LEFT)))
    made = run(pcb, Bench(laid=_laid(_row_without(*_LEFT, *_TOP))), start=start)
    assert made.report.edge_gap == EdgeGap(before=2.5, after=10, start=(13.4, 0.9), end=(23.4, 0.9))


@pytest.mark.parametrize(
    ("had", "has"), [((), ()), ((), _TOP[:1]), (_LEFT, _LEFT), (_LEFT, ())],
    ids=["whole", "one via went", "as at the start", "closed"],
)  # fmt: skip
def test_an_edge_row_without_a_new_gap_tells_none(
    pcb: Path, had: tuple[tuple[float, float], ...], has: tuple[tuple[float, float], ...]
) -> None:
    made = run(pcb, Bench(laid=_laid(_row_without(*has))), start=start_of(pcb, _laid(_row_without(*had))))
    assert made.report.failed is None
    assert made.report.edge_gap is None


def test_a_start_without_an_edge_row_has_no_gap_to_compare(pcb: Path) -> None:
    few = start_of(pcb, _laid(edge_row(bottom_only=True)))
    made = run(pcb, Bench(laid=_laid(_row_without((15.9, 39.1), (18.4, 39.1), (20.9, 39.1)))), start=few)
    assert made.report.failed is None
    assert made.report.edge_gap is None


def test_a_few_vias_along_the_edge_are_no_row_to_lose(pcb: Path) -> None:
    few = drawn(*PARTS, TRACK, circle(), *ring(), *edge_row(bottom_only=True))
    made = run(pcb, Bench(laid=drawn(*PARTS, TRACK, circle(), *ring())), start=start_of(pcb, few))
    assert made.report.failed is None


def test_a_ring_round_a_hole_that_must_be_named_is_asked_for(pcb: Path) -> None:
    plated = screw("P1", HOLE, '(pad "1" thru_hole circle (at 0 0) (size 5 5) (drill 3.2) (layers "*.Cu") (net "GND"))')
    text = drawn(plated, *PARTS[1:], TRACK, circle(), *ring(), *edge_row())
    bench = Bench(laid=text)
    assert run(pcb, bench, start=start_of(pcb, text)).report.failed is None
    assert bench.requests == [GroundViasInput(nets=("GND",), holes=("P1",))]


def test_an_open_link_ends_the_candidate_even_if_the_start_had_it(pcb: Path) -> None:
    start = start_of(pcb, report=drc(open_links=2))
    assert start.state.open_links == 2
    bench = Bench(report=drc(open_links=1))
    assert failure(run(pcb, bench, start=start)) == (FinishStep.CHECK, "1 link stays open")


# --- the errors of the last check

NOT_BEFORE = "the DRC finds errors the start's parts, print and outline had not: "


@pytest.mark.parametrize("kind", ["clearance", "shorting_items", "courtyards_overlap", "hole_clearance"])
def test_as_many_errors_of_one_type_between_other_items_end_the_candidate(pcb: Path, kind: str) -> None:
    start = start_of(pcb, report=printed(("pad-R9", "pad-H1"), kind=kind))
    step, reason = failure(run(pcb, Bench(report=printed(("pad-R9", "pad-Q7"), kind=kind)), start=start))
    assert (step, reason) == (FinishStep.CHECK, f"{NOT_BEFORE}pad 1 of R9 and pad 1 of Q7 ({kind})")


@pytest.mark.parametrize(
    ("before", "now"),
    [
        (("pad-R9", "pad-Q7"), ("pad-Q7-new", "pad-R9-new")),
        (("part-R9", "part-Q7"), ("part-Q7-new", "part-R9-new")),
        (("part-R9", "area"), ("area-new", "part-R9-new")),
        (("name-R9", "box-Q7"), ("name-R9-new", "box-Q7-new")),
        (("text-R9",), ("text-R9-new",)),
    ],
    ids=["pads", "parts", "a rule area", "a name", "one item"],
)
def test_an_error_between_the_same_two_items_ends_nothing(
    pcb: Path, before: tuple[str, ...], now: tuple[str, ...]
) -> None:
    """KiCad gives an item without a UUID a new one at every save and names the two in any order; the parts moved."""
    first = drawn(*PARTS, TRACK, circle(), *ring(), *edge_row(), named_zone("area"))
    laid = re.sub(r'\(uuid "([^"]+-(?:Q7|R9)|area)"\)', r'(uuid "\1-new")', first.replace("(at 20 20)", "(at 22 21)"))
    start = start_of(pcb, first, report=reported("clearance", before))
    made = run(pcb, Bench(laid=laid, report=reported("clearance", now)), start=start)
    assert made.report.failed is None


def test_another_type_of_error_between_the_same_two_items_is_another_error(pcb: Path) -> None:
    pair = ("pad-R9", "pad-Q7")
    start = start_of(pcb, report=reported("clearance", pair))
    step, reason = failure(run(pcb, Bench(report=reported("shorting_items", pair)), start=start))
    assert (step, reason) == (FinishStep.CHECK, f"{NOT_BEFORE}pad 1 of R9 and pad 1 of Q7 (shorting_items)")


@pytest.mark.parametrize("copper", ["s-track", "r0", "zone-GND", "mask-1", "nowhere"])
def test_the_routing_of_the_start_excuses_no_error_of_the_new_one(pcb: Path, copper: str) -> None:
    """The same via, track, pour or ring opening would be there again under the same UUID: each is laid anew."""
    pour = zone("GND", BOARD, layers='"B.Cu"').replace("(zone", '(zone (uuid "zone-GND")', 1)
    ringed = '(group "kicad_skill:ring H1" (uuid "grp") (members "mask-1" "r0"))'
    text = drawn(*PARTS, segment("SIG", (20, 20), (30, 20), "s-track"), circle(), *ring(), *edge_row(), pour, ringed)
    report = reported("clearance", (copper, "pad-Q7"))
    step, reason = failure(run(pcb, Bench(laid=text, report=report), start=start_of(pcb, text, report=report)))
    assert step is FinishStep.CHECK
    assert reason.startswith(NOT_BEFORE)
    assert reason.endswith("and pad 1 of Q7 (clearance)")


def test_an_error_kicad_names_no_item_for_is_told_by_its_type(pcb: Path) -> None:
    start = start_of(pcb, report=drc("invalid_outline"))
    assert failure(run(pcb, Bench(report=drc("invalid_outline")), start=start))[1] == f"{NOT_BEFORE}invalid_outline"


def test_an_error_there_more_often_than_at_the_start_is_another_one(pcb: Path) -> None:
    once, twice = reported("clearance", ("pad-R9", "pad-Q7")), printed(*[("pad-R9", "pad-Q7")] * 2, kind="clearance")
    assert run(pcb, Bench(report=twice), start=start_of(pcb, report=twice)).report.failed is None
    assert failure(run(pcb, Bench(report=twice), start=start_of(pcb, report=once)))[0] is FinishStep.CHECK


def test_two_parts_of_one_reference_are_told_apart(pcb: Path) -> None:
    twin = silk_part("R9", (40, 30), "x").replace('-R9"', '-twin"')
    text = drawn(*PARTS, twin, TRACK, circle(), *ring(), *edge_row())
    start = start_of(pcb, text, report=reported("clearance", ("pad-R9", "pad-Q7")))
    same, other = (Bench(laid=text, report=reported("clearance", (pad, "pad-Q7"))) for pad in ("pad-R9", "pad-twin"))
    assert run(pcb, same, start=start).report.failed is None
    assert failure(run(pcb, other, start=start))[0] is FinishStep.CHECK


def test_an_error_rated_a_warning_ends_nothing(pcb: Path) -> None:
    rated = printed(("pad-R9", "pad-Q7"), kind="clearance", severity=Severity.WARNING)
    assert run(pcb, Bench(report=rated)).report.failed is None


def test_a_track_is_told_in_kicads_words(pcb: Path) -> None:
    said = ReportItem(uuid="s1", description="Track [SIG] on F.Cu, length 10 mm")
    text = START.replace(TRACK, segment("SIG", (20, 20), (30, 20), "s1"))
    report = DrcReport(violations=(Violation(type="track_width", severity=Severity.ERROR, items=(said,)),))
    _, reason = failure(run(pcb, Bench(laid=text, report=report)))
    assert reason == f"{NOT_BEFORE}Track [SIG] on F.Cu, length 10 mm (track_width)"


def test_a_pour_in_more_pieces_ends_the_candidate(pcb: Path) -> None:
    start = start_of(pcb, pours=poured(1))
    assert run(pcb, Bench(pours=poured(1)), start=start).report.failed is None
    step, reason = failure(run(pcb, Bench(pours=poured(2)), start=start))
    assert step is FinishStep.POURS
    assert reason == "a ground pour is in more pieces without its tracks than at the start: GND 2 splits instead of 1"


# --- what is left out


def test_a_board_without_a_ground_pour_leaves_out_the_vias_and_the_pour_check(pcb: Path) -> None:
    text = drawn(*PARTS, TRACK, pour=False)
    start = start_of(pcb, text, pours=poured(nets=()))
    bench = Bench(routed=text, pours=poured(nets=()))
    made = run(pcb, bench, start=start)
    assert made.report.failed is None
    assert "ground vias" not in bench.calls
    assert [one.what for one in made.report.skipped] == ["ground vias", "pour check"]
    assert {done.step: done.answer for done in made.report.steps if done.answer is None} == {
        FinishStep.VIAS: None,
        FinishStep.POURS: None,
    }


#: What the message says of a ground's name.
NAMED = "is not known as a ground by its name (GND in it, VSS at its start, or 0V)"


def test_a_ring_on_a_net_not_known_as_a_ground_cannot_be_laid_again(pcb: Path) -> None:
    called = START.replace('"GND"', '"MASSE"')
    assert cannot_finish(start_of(pcb, called)) == (
        f"the screw ring of H1 lies on MASSE, which {NAMED}, so it cannot be laid again after the routing; "
        "--place-only (MCP request.place_only) routes nothing, and board ground-vias --net lays the ring on that net"
    )


@pytest.mark.parametrize("name", ["GND", "0V"])
def test_control_a_ring_on_a_ground_and_a_board_without_one_can_be_finished(pcb: Path, name: str) -> None:
    called = START.replace('"GND"', f'"{name}"')
    assert [ring.net for ring in start_of(pcb, called).state.rings] == [name]
    assert cannot_finish(start_of(pcb, called)) == ""
    assert cannot_finish(start_of(pcb, ROUTED)) == ""


def loose(count: int, net: str = "MASSE") -> list[str]:
    return [via((14 + 2.5 * (k % 10), 28 + 2.5 * (k // 10)), net, f"l{k}") for k in range(count)]


MASSE = zone("MASSE", BOARD, priority=1)


def test_the_vias_of_a_net_not_known_as_a_ground_are_named_when_they_are_gone(pcb: Path) -> None:
    start = start_of(pcb, drawn(*PARTS, TRACK, MASSE, *loose(20)))
    made = run(pcb, Bench(laid=drawn(*PARTS, TRACK, MASSE, *loose(3))), start=start)
    assert made.report.failed is None
    assert [(one.what, one.reason) for one in made.report.skipped] == [
        (
            "vias of MASSE",
            f"3 of 20 are left: the net {NAMED}, so its vias are not laid again; where it is one, "
            "board ground-vias --net lays them",
        )
    ]


@pytest.mark.parametrize(("before", "after"), [(9, 0), (20, 10)], ids=["few vias", "half of them left"])
def test_control_a_net_that_lost_no_lattice_is_not_named(pcb: Path, before: int, after: int) -> None:
    start = start_of(pcb, drawn(*PARTS, TRACK, MASSE, *loose(before)))
    made = run(pcb, Bench(laid=drawn(*PARTS, TRACK, MASSE, *loose(after))), start=start)
    assert made.report.skipped == ()


def test_a_board_without_a_known_ground_is_told_so_and_not_that_a_side_lacks_its_pour(pcb: Path) -> None:
    text = drawn(*PARTS, TRACK, MASSE, pour=False)
    made = run(pcb, Bench(routed=text, laid=text), start=start_of(pcb, text))
    assert [(one.what, one.reason) for one in made.report.skipped] == [
        ("ground vias", "no net with a pour is known as a ground by its name (GND in it, VSS at its start, or 0V)")
    ]


def test_a_ground_poured_on_one_side_gets_no_vias_and_the_other_ground_does(pcb: Path) -> None:
    pours = (zone("GND", BOARD), zone("AGND", BOARD, layers='"F.Cu"', priority=1))
    text = drawn(*PARTS, TRACK, circle(), *pours, pour=False)
    bench = Bench(routed=text, laid=drawn(*PARTS, TRACK, circle(), *ring(), *edge_row(), *pours, pour=False))
    made = run(pcb, bench)
    assert made.report.failed is None
    assert [request.nets for request in bench.requests] == [("GND",)]
    assert [(one.what, one.reason) for one in made.report.skipped] == [
        ("ground vias of AGND", "a ground via needs the pour of its net on both outer layers")
    ]


# --- the silkscreen


def test_a_new_silk_overlap_is_told_by_its_two_items(pcb: Path) -> None:
    made = run(pcb, Bench(report=drc(silk=[("box-R9", "text-Q7")])))
    assert made.report.failed is None
    assert [(one.first, one.second) for one in made.report.new_silk_overlaps] == [("rectangle of R9", 'text "E" of Q7')]


def test_an_overlap_of_the_start_is_known_again_under_new_uuids_and_the_other_way_round(pcb: Path) -> None:
    parts = (screw("H1", HOLE), silk_part("Q7", (22, 21), "E", tag="-new"), silk_part("R9", (30, 20), "x", tag="-new"))
    moved = drawn(*parts, TRACK, circle(), *ring(), *edge_row())
    start = start_of(pcb, report=drc(silk=[("box-R9", "text-Q7")]))
    bench = Bench(laid=moved, report=drc(silk=[("text-Q7-new", "box-R9-new")]))
    assert run(pcb, bench, start=start).report.new_silk_overlaps == ()


def test_as_many_overlaps_as_before_can_still_be_new_ones(pcb: Path) -> None:
    start = start_of(pcb, report=drc(silk=[("box-R9", "text-Q7")]))
    made = run(pcb, Bench(report=drc(silk=[("name-R9", "text-Q7")])), start=start)
    assert [(one.first, one.second) for one in made.report.new_silk_overlaps] == [("name of R9", 'text "E" of Q7')]


# --- errors of the print


def printed(
    *pairs: tuple[str, str], kind: str = "silk_overlap", severity: Severity = Severity.ERROR, also: Sequence[str] = ()
) -> DrcReport:
    """A report with one violation of ``kind`` for each pair of UUIDs, and an error of each type in ``also``."""
    found = [
        Violation(type=kind, severity=severity, items=(ReportItem(uuid=first), ReportItem(uuid=second)))
        for first, second in pairs
    ]
    return DrcReport(violations=(*found, *(Violation(type=one, severity=Severity.ERROR) for one in also)))


#: The letter of Q7 on the frame of R9: neither moves after the placement.
STANDS = ("text-Q7", "box-R9")
#: The name of Q7 on the same frame: the last step but two places it again.
NAME = ("name-Q7", "box-R9")


def test_an_error_of_the_print_ends_the_candidate_before_the_route(pcb: Path) -> None:
    bench = Bench(printed=printed(STANDS))
    made = run(pcb, bench)
    step, reason = failure(made)
    assert step is FinishStep.PRINT
    assert reason == (
        "the print breaks a rule of the project where the start did not: "
        'text "E" of Q7 and rectangle of R9 (silk_overlap); no later step moves it. '
        "Move the text or drawing, or rate silk_overlap as a warning in the project"
    )
    assert bench.calls == ["silk print"]
    assert [(done.step, done.answer) for done in made.report.steps] == [(FinishStep.PRINT, Answer.NO)]
    assert made.report.names is None


@pytest.mark.parametrize("kind", ["silk_overlap", "silk_over_copper", "silk_edge_clearance"])
def test_every_type_the_print_alone_causes_is_asked_for(pcb: Path, kind: str) -> None:
    step, reason = failure(run(pcb, Bench(printed=printed(STANDS, kind=kind))))
    assert step is FinishStep.PRINT
    assert f"({kind})" in reason
    assert f"rate {kind} as a warning" in reason


def test_what_the_print_does_not_cause_waits_for_the_last_check(pcb: Path) -> None:
    also = ("clearance", "text_height", "courtyards_overlap")
    bench = Bench(printed=printed(also=also), report=drc(*also))
    assert failure(run(pcb, bench))[0] is FinishStep.CHECK


def test_print_the_project_rates_as_a_warning_ends_nothing(pcb: Path) -> None:
    rated = printed(STANDS, severity=Severity.WARNING)
    made = run(pcb, Bench(printed=rated, report=rated))
    assert made.report.failed is None
    assert made.report.steps[0].answer is Answer.YES
    assert [one.second for one in made.report.new_silk_overlaps] == ["rectangle of R9"]


@pytest.mark.parametrize(
    "other", ["name-R9", "track", "r0", "zone-GND", "mask-1", "nowhere"], ids=lambda other: f"{other}"
)
def test_an_error_a_later_step_may_solve_or_makes_ends_nothing_early(pcb: Path, other: str) -> None:
    """A name is placed again, copper and the rings are drawn anew, and what the board does not hold is not known."""
    text = drawn(*PARTS, segment("SIG", (20, 20), (30, 20), "track"), circle(), *ring(), named_zone("zone-GND"))
    made = run(pcb, Bench(printed=printed(("text-Q7", other), kind="silk_over_copper")), text=text)
    assert made.report.failed is None


def named_zone(uid: str) -> str:
    """A keep-out drawn as a zone, with a UUID to be named by."""
    keepout = zone("", BOARD, layers='"F.Cu"', keepout="(tracks not_allowed)")
    return keepout.replace("(zone", f'(zone (uuid "{uid}")', 1)


def test_a_name_still_in_error_at_the_last_check_ends_the_candidate_there(pcb: Path) -> None:
    bench = Bench(printed=printed(NAME), report=printed(NAME))
    assert failure(run(pcb, bench)) == (
        FinishStep.CHECK,
        f"{NOT_BEFORE}name of Q7 and rectangle of R9 (silk_overlap)",
    )


def test_print_that_went_wrong_after_the_first_look_ends_the_candidate_by_the_same_rule(pcb: Path) -> None:
    start = start_of(pcb, report=printed(NAME, ("name-R9", "text-Q7")))
    step, reason = failure(run(pcb, Bench(report=printed(STANDS)), start=start))
    assert step is FinishStep.CHECK, "one error in place of two: the count alone would let it through"
    assert reason.startswith("the print breaks a rule of the project where the start did not: text")
    assert NOT_BEFORE not in reason, "told once"


def test_the_names_of_the_start_hide_no_error_of_the_print(pcb: Path) -> None:
    start = start_of(pcb, report=printed(NAME, ("name-R9", "text-Q7"), ("name-R9", "box-Q7")))
    assert failure(run(pcb, Bench(printed=printed(STANDS)), start=start))[0] is FinishStep.PRINT


def test_an_error_of_the_start_is_known_again_and_ends_nothing(pcb: Path) -> None:
    start = start_of(pcb, report=printed(STANDS))
    again = drawn(
        screw("H1", HOLE), silk_part("Q7", (22, 21), "E", tag="-new"), silk_part("R9", (30, 20), "x", tag="-new")
    )
    report = printed(("box-R9-new", "text-Q7-new"))
    bench = Bench(printed=report, printed_board=again)
    assert run(pcb, bench, start=start).report.failed is None


def test_as_many_errors_of_other_parts_are_new_ones(pcb: Path) -> None:
    start = start_of(pcb, report=printed(("text-R9", "box-Q7")))
    step, reason = failure(run(pcb, Bench(printed=printed(STANDS)), start=start))
    assert step is FinishStep.PRINT
    assert 'text "E" of Q7' in reason
    assert 'text "x" of R9' not in reason


def turned_part(ref: str, at: tuple[float, float], turn: int, net: str = "SIG") -> str:
    """A part with two pads of one number and a letter, as KiCad writes it turned: the angle of a pad is the board's."""
    pads = "".join(
        f' (pad "1" smd rect (at {x} 0 {turn}) (size 1 1) (layers "F.Cu") (net "{net}") (uuid "pad{k}-{ref}"))'
        for k, x in enumerate((-1, 1))
    )
    return (
        f'(footprint "Lib:D" (layer "F.Cu") (uuid "part-{ref}") (at {at[0]} {at[1]} {turn})'
        f' (property "Reference" "{ref}" (at 0 -2 {turn}) (layer "F.SilkS") (uuid "name-{ref}"))'
        f' (fp_text user "K" (at 1 1 {turn}) (layer "F.SilkS") (uuid "text-{ref}")){pads})'
    )


def test_a_letter_on_its_own_parts_pad_is_known_again_when_the_part_is_turned(pcb: Path) -> None:
    text = drawn(*PARTS, turned_part("D4", (30, 30), 0), circle())
    start = start_of(pcb, text, report=printed(("text-D4", "pad1-D4"), kind="silk_over_copper"))
    now = drawn(*PARTS, turned_part("D4", (34, 28), 90), circle())
    same = Bench(printed=printed(("text-D4", "pad1-D4"), kind="silk_over_copper"))
    assert run(pcb, same, start=start, text=now).report.failed is None
    other = Bench(printed=printed(("text-D4", "pad0-D4"), kind="silk_over_copper"))
    step, reason = failure(run(pcb, other, start=start, text=now))
    assert step is FinishStep.PRINT, "the other pad of that number"
    assert 'text "K" of D4 and pad 1 of D4 (silk_over_copper)' in reason


def test_a_value_printed_on_the_silkscreen_is_print_that_stands(pcb: Path) -> None:
    value = '(property "Value" "47u" (at 0 3) (layer "F.SilkS") (uuid "value-R9")) (fp_text user "x"'
    text = drawn(*PARTS, circle()).replace('(fp_text user "x"', value)
    step, reason = failure(run(pcb, Bench(printed=printed(("value-R9", "text-Q7"))), text=text))
    assert step is FinishStep.PRINT
    assert 'text "47u" of R9 and text "E" of Q7 (silk_overlap)' in reason


def test_the_items_are_looked_up_in_the_board_the_check_saved(pcb: Path) -> None:
    """KiCad may give an item a UUID of its own when it saves; the report names that one."""
    saved = drawn(
        screw("H1", HOLE), silk_part("Q7", (20, 20), "E", tag="-new"), silk_part("R9", (30, 20), "x", tag="-new")
    )
    bench = Bench(printed=printed(("text-Q7-new", "box-R9-new")), printed_board=saved)
    assert failure(run(pcb, bench))[0] is FinishStep.PRINT


def test_the_reason_names_each_pair_once_and_counts_what_it_leaves_out(pcb: Path) -> None:
    letters = [silk_part(f"D{k}", (5 + 4 * k, 30), "K") for k in range(1, 8)]
    text = drawn(*PARTS, *letters, circle())
    pairs = [(f"text-D{k}", "box-R9") for k in range(1, 8)]
    lines = Violation(
        type="silk_overlap", severity=Severity.ERROR, items=(ReportItem(uuid="text-D1"), ReportItem(uuid="line-R9"))
    )
    more = printed(("text-D1", "pad-R9"), kind="silk_over_copper")
    report = DrcReport(violations=(*printed(*pairs, pairs[0]).violations, *more.violations, lines))
    text = text.replace(
        ' (fp_text user "x"',
        ' (fp_rect (start -2 -2) (end 2 2) (stroke (width 0.1) (type solid)) (layer "F.SilkS") (uuid "line-R9"))'
        ' (fp_text user "x"',
    )
    _, reason = failure(run(pcb, Bench(printed=report), text=text))
    assert reason.count('text "K" of D1 and rectangle of R9') == 1, "two rectangles of one part read alike"
    assert reason.count("rectangle of R9") == 5
    assert "D5 and rectangle of R9 (silk_overlap) and 3 more;" in reason
    assert "rate silk_over_copper and silk_overlap as warnings in the project" in reason


def test_the_edge_of_the_board_is_called_so(pcb: Path) -> None:
    edge = '(gr_line (start 0 0) (end 50 0) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts") (uuid "edge-1"))'
    text = drawn(*PARTS, circle(), edge)
    report = printed(("edge-1", "text-Q7"), kind="silk_edge_clearance")
    _, reason = failure(run(pcb, Bench(printed=report), text=text))
    assert 'the edge of the board and text "E" of Q7 (silk_edge_clearance)' in reason


def test_the_print_is_asked_for_on_a_copy_with_its_names_placed(pcb: Path) -> None:
    routed: list[str] = []

    def label(text: str) -> str:
        return text.replace('"Q7" (at 0 -2)', '"Q7" (at 0 -3)')

    bench = Bench(labelled=label)
    steps = bench.steps()

    def route(board: Path, order: OrderRequest, settings: KrtSettings) -> Outcome:
        routed.append(board.read_text(encoding="utf-8"))
        return steps.route(board, order, settings)

    made = finished(TEXT, start=start_of(pcb), roles=None, settings=SETTINGS, steps=replace(steps, route=route))
    assert made.report.failed is None
    assert bench.named == [label(TEXT)]
    assert routed == [TEXT]


# --- exceptions


@pytest.mark.parametrize(
    ("step", "error", "says"),
    [
        (FinishStep.PRINT, KeyError("X1"), "KeyError: 'X1'"),
        (FinishStep.ROUTE, ToolError("the router stopped after 600 s"), "the router stopped after 600 s"),
        (FinishStep.REDRAW, RedrawError(RedrawReason.NOT_DRAWN, "SIG has no way"), "SIG has no way"),
        (FinishStep.VIAS, InputError("the board has no closed outline"), "the board has no closed outline"),
        (FinishStep.NAMES, KeyError("X1"), "KeyError: 'X1'"),
        (FinishStep.CHECK, KicadCliError("kicad-cli could not load the board"), "kicad-cli could not load the board"),
        (FinishStep.POURS, ZeroDivisionError(), "ZeroDivisionError"),
    ],
)
def test_an_exception_ends_the_candidate_at_its_step(pcb: Path, step: FinishStep, error: Exception, says: str) -> None:
    bench = Bench(raises={step: error})
    made = run(pcb, bench)
    assert failure(made) == (step, says)
    assert bench.calls[-2:] == [step.value, "works"], "the machine is tried before the candidate is blamed"
    assert made.report.steps[-1].step is step
    assert made.report.steps[-1].answer is None


def test_labels_that_break_the_board_end_the_candidate_at_the_names(pcb: Path) -> None:
    bench = Bench(labelled=lambda text: text[:-20] if TRACK in text else text)
    assert failure(run(pcb, bench))[0] is FinishStep.NAMES
    assert "drc" not in bench.calls


def test_labels_that_break_the_board_from_the_start_end_it_before_the_route(pcb: Path) -> None:
    bench = Bench(labelled=lambda text: text[:-20])
    assert failure(run(pcb, bench))[0] is FinishStep.PRINT
    assert bench.calls == ["silk print", "works"]


def test_a_machine_that_does_not_work_ends_the_run_and_not_the_candidate(pcb: Path) -> None:
    bench = Bench(raises={FinishStep.CHECK: KicadCliError("exit 1")}, broken=OSError(errno.ENOSPC, "disk full"))
    with pytest.raises(OSError, match="disk full"):
        run(pcb, bench)


@pytest.mark.parametrize("step", list(FinishStep))
@pytest.mark.parametrize(
    "error",
    [
        ToolMissingError("cargo", "install it"),
        ToolStoppedError("stopped"),
        KrtBuildError("no compiler"),
        KrtSourceError("no such commit"),
        OSError(errno.ENOSPC, "disk full"),
        MemoryError(),
        KeyboardInterrupt(),
    ],
    ids=lambda error: type(error).__name__,
)
def test_what_every_candidate_would_meet_goes_on_up(pcb: Path, step: FinishStep, error: BaseException) -> None:
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in pcb.parent.iterdir()}
    bench = Bench(raises={step: error})
    with pytest.raises(type(error)) as caught:
        run(pcb, bench)
    assert caught.value is error
    assert bench.calls[-1] == step.value
    assert not any(board.parent.exists() for board in bench.boards)
    assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in pcb.parent.iterdir()} == before


# --- the start


def test_the_start_is_measured_from_the_text_and_not_the_file(pcb: Path) -> None:
    pcb.write_text(drawn(), encoding="utf-8")
    bench = Bench(report=drc("clearance", "clearance", open_links=1, silk=[("box-R9", "text-Q7")]), pours=poured(2))
    start = measured_start(START, pcb=pcb, hot=["U1", "Q2"], steps=bench.steps())
    assert bench.calls == ["drc", "pour check"]
    assert (start.pcb, start.hot) == (pcb, frozenset({"U1", "Q2"}))
    state = start.state
    assert (state.open_links, state.errors, state.splits) == (1, {}, {"GND": 2}), "no item is named"
    assert [(one.part, one.vias) for one in state.rings] == [("H1", 12)]
    assert state.edge_row == 1
    assert len(state.silk_overlaps) == 1
    assert state.look is not None


def test_an_error_while_the_start_is_measured_is_no_candidates(pcb: Path) -> None:
    bench = Bench(raises={FinishStep.CHECK: KicadCliError("exit 1")})
    with pytest.raises(KicadCliError, match="exit 1"):
        measured_start(START, pcb=pcb, hot=(), steps=bench.steps())


def test_a_board_without_an_outline_has_no_edge_row(pcb: Path) -> None:
    assert start_of(pcb, START.replace('"Edge.Cuts"', '"Dwgs.User"')).state.edge_row == 0


def test_a_corner_drawn_in_many_short_pieces_weighs_by_its_length(pcb: Path) -> None:
    corner = [(2 * math.sin(t * math.pi / 800), 2 - 2 * math.cos(t * math.pi / 800)) for t in range(401)]
    outline = [(50.0, 0.0), (50.0, 40.0), (0.0, 40.0), *((2 - x, y) for x, y in reversed(corner))]
    far = [
        one for one in edge_row() if "(at 0.9 " not in one and "(at 3.4 0.9)" not in one and "(at 5.9 0.9)" not in one
    ]
    state = start_of(pcb, drawn(*PARTS, TRACK, *far, outline=outline)).state
    assert 0.7 < state.edge_row < 0.85, "the left edge and its corner, a quarter of the way round, have no vias"
    whole = start_of(pcb, drawn(*PARTS, TRACK, *edge_row(), outline=outline)).state
    assert whole.edge_row == pytest.approx(1)


def test_an_item_the_board_does_not_hold_is_told_in_kicads_words(pcb: Path) -> None:
    odd = Violation(
        type="silk_overlap",
        severity=Severity.WARNING,
        items=(ReportItem(uuid="", description="Segment on F.Silkscreen"), ReportItem(uuid="box-R9")),
    )
    made = run(pcb, Bench(report=DrcReport(violations=(odd,))))
    told = made.report.new_silk_overlaps
    assert [(one.first, one.second) for one in told] == [("Segment on F.Silkscreen", "rectangle of R9")]
