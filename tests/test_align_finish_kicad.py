"""Finishing a tidied placement with the real KiCad and the real router, on a small board from start to end."""

from __future__ import annotations

import errno
import json
import sys
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, NoReturn

import pytest
from kicad_fixtures import needs_kicad_cli
from krt_fixtures import cargo_missing
from redraw_fixtures import part, track, written
from test_align_parts import Bench, two_layers
from test_align_search import ONE_PAIR, STAIR, TWO_PAIRS, searched
from test_pcb_screw_rings import screw

from kicad_skill.adapters.kicad_cli.checks import drc, refill_and_check
from kicad_skill.adapters.kicad_cli.runner import KicadCliError, ToolError
from kicad_skill.adapters.operations.align_finish import (
    FinishedBoard,
    FinishStep,
    FinishSteps,
    StartBoard,
    finished,
    machine_works,
    measured_start,
)
from kicad_skill.adapters.operations.align_parts import AlignSteps, align_board_parts
from kicad_skill.adapters.operations.align_report import AlignPartsData
from kicad_skill.adapters.operations.ground_vias import place_ground_vias
from kicad_skill.adapters.operations.pour_check import check_pours
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.routing_inputs import AlignPartsInput
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.unrouted import without_routing

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.routing.order import OrderRequest

pytestmark = [
    *needs_kicad_cli,
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

R2_AT, R2_MOVED = "(at 40 14)", "(at 38 18)"
WIDE = 0.8


def named(ref: str, net: str, at: tuple[float, float]) -> str:
    """A part whose reference is printed."""
    return part(ref, net, at).replace("(at 0 0) (layer", "(at 0 -2) (layer", 1).replace('"F.Fab"', '"F.SilkS"', 1)


PARTS = (
    screw("H1", (8, 8)),
    part("J9", "GND", (5, 20), size=(1.6, 1.6), plated=True),
    part("J8", "GND", (45, 30), size=(1.6, 1.6), plated=True),
    named("R1", "A", (14, 14)),
    named("R2", "A", (40, 14)),
    named("R3", "B", (14, 28)),
    named("R4", "B", (38, 24)),
)


@pytest.fixture
def pcb(tmp_path: Path) -> Path:
    """The user's board: routed, B wide, with a screw ring and an edge row; a rule and a project beside it."""
    folder = tmp_path / "users"
    folder.mkdir()
    tracks = (track("A", (14, 14), (40, 14)), track("B", (14, 28), (14, 24), (38, 24), width=WIDE))
    board = written(folder, *PARTS, *tracks, rule="(rule own (constraint clearance (min 0.2mm)))")
    assert place_ground_vias(board).answer is Answer.YES
    for left in folder.glob("*.bak"):
        left.unlink()
    return board


def moved(start: StartBoard) -> str:
    """The user's board as the search hands it over: no routing, one part elsewhere."""
    text = without_routing(start.pcb.read_text(encoding="utf-8"), ()).text
    assert text.count(R2_AT) == 1
    return text.replace(R2_AT, R2_MOVED)


def listed(folder: Path) -> dict[str, tuple[bytes, int]]:
    return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in folder.iterdir()}


def start_of(pcb: Path) -> StartBoard:
    return measured_start(pcb.read_text(encoding="utf-8"), pcb=pcb, hot=())


def test_a_moved_board_is_finished_whole_and_the_users_folder_is_not_touched(
    pcb: Path, krt: KrtSettings, tmp_path: Path
) -> None:
    before = listed(pcb.parent)
    start = start_of(pcb)
    assert (start.state.open_links, start.state.splits) == (0, {"GND": 0})
    assert [ring.part for ring in start.state.rings] == ["H1"]
    assert start.state.edge_row > 0.9

    made = finished(moved(start), start=start, roles=None, settings=krt)

    assert made.report.failed is None, made.report
    assert [done.step for done in made.report.steps] == list(FinishStep)
    assert made.report.skipped == ()
    assert made.report.names is not None
    assert made.report.names.total == 4
    assert made.report.look is not None
    assert made.report.look.signal_vias == 0
    assert listed(pcb.parent) == before

    assert made.text is not None
    assert {one.width for one in read_board(made.text).tracks if one.net == "B"} == {WIDE}
    result = tmp_path / "result" / pcb.name
    result.parent.mkdir()
    result.write_text(made.text, encoding="utf-8")
    for suffix in (".kicad_pro", ".kicad_dru"):
        result.with_suffix(suffix).write_bytes(pcb.with_suffix(suffix).read_bytes())
    report = drc(result, schematic_parity=False)
    assert report.unconnected_items == ()
    assert check_pours(result).answer is Answer.YES
    assert {(p.x, p.y) for p in [read_board(made.text).footprint("R2").position]} == {(38, 18)}


def test_a_failure_late_in_the_chain_leaves_the_users_folder_alone(pcb: Path, krt: KrtSettings) -> None:
    boards: list[Path] = []

    def check(board: Path) -> DrcReport:
        boards.append(board)
        if len(boards) == 1:  # the print, asked for before the route
            return refill_and_check(board)
        raise KicadCliError(f"no report of {board.name}")

    start = start_of(pcb)
    before = listed(pcb.parent)
    steps = replace(FinishSteps(), check=check)
    made = finished(moved(start), start=start, roles=None, settings=krt, steps=steps)
    assert made.text is None
    assert made.report.failed is not None
    assert made.report.failed.step is FinishStep.CHECK
    assert listed(pcb.parent) == before


def test_an_interrupt_goes_on_up_and_leaves_nothing_behind(pcb: Path, krt: KrtSettings) -> None:
    folders: list[Path] = []

    def check(board: Path) -> DrcReport:
        folders.append(board.parent)
        if len(folders) == 1:  # the print, asked for before the route
            return refill_and_check(board)
        raise KeyboardInterrupt

    start = start_of(pcb)
    before = listed(pcb.parent)
    with pytest.raises(KeyboardInterrupt):
        finished(moved(start), start=start, roles=None, settings=krt, steps=replace(FinishSteps(), check=check))
    assert listed(pcb.parent) == before
    assert len(folders) == 2
    assert not any(folder.exists() for folder in folders)


def test_print_on_a_neighbours_pad_ends_a_placement_before_its_route(pcb: Path, krt: KrtSettings) -> None:
    """The letter of R2 reaches 6 mm down: beside the parts at the start, on the pad of R4 where R2 was moved to."""
    letter = (
        '(fp_text user "K" (at 0 6) (layer "F.SilkS") (uuid "aaaaaaaa-0000-4000-8000-000000000001")'
        " (effects (font (size 1 1) (thickness 0.15))))"
    )
    text = pcb.read_text(encoding="utf-8")
    here = text.index(R2_AT) + len(R2_AT)
    pcb.write_text(f"{text[:here]} {letter}{text[here:]}", encoding="utf-8")

    def called(rated: str) -> tuple[FinishedBoard, StartBoard]:
        project = pcb.with_suffix(".kicad_pro")
        data = json.loads(project.read_text(encoding="utf-8"))
        settings = data.setdefault("board", {}).setdefault("design_settings", {})
        settings.setdefault("rule_severities", {})["silk_over_copper"] = rated
        project.write_text(json.dumps(data), encoding="utf-8")
        start = start_of(pcb)
        steps = replace(FinishSteps(), route=never)
        return finished(moved(start), start=start, roles=None, settings=krt, steps=steps), start

    def never(board: Path, order: OrderRequest, settings: KrtSettings) -> Outcome:
        raise AssertionError("the route was reached")

    made, start = called("error")
    assert start.state.errors == {}
    assert made.report.failed is not None
    assert made.report.failed.step is FinishStep.PRINT, made.report.failed
    assert 'text "K" of R2 and pad 1 of R4 (silk_over_copper)' in made.report.failed.reason
    made, _ = called("warning")
    assert made.report.failed is not None
    assert made.report.failed.step is FinishStep.ROUTE, "rated as a warning it ends nothing"


def test_a_machine_that_works_says_nothing_and_one_without_kicad_raises(
    pcb: Path, krt: KrtSettings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    machine_works(pcb, krt)
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-kicad-cli"))
    with pytest.raises(KicadCliError):
        machine_works(pcb, krt)


def test_a_board_that_cannot_be_copied_is_the_machines_fault(pcb: Path, krt: KrtSettings) -> None:
    pcb.unlink()
    with pytest.raises(OSError) as caught:
        machine_works(pcb, krt)
    assert caught.value.errno == errno.ENOENT


# --- a candidate that fails, seen from the whole command: the search and the route are stand-ins, the rest is real


def _run_with(
    route: Callable[[], Outcome], folder: Path, krt: KrtSettings, *, filler: str = "", at_most: int = 2
) -> tuple[Outcome, int]:
    """``board align-parts`` on a stair of parts with two calmer placements; how often it routed one."""
    pcb = folder / "users.kicad_pcb"
    pcb.write_text(two_layers(*STAIR) + filler, encoding="utf-8")
    bench, routed = Bench(pcb, {0: ONE_PAIR, 1: TWO_PAIRS}), 0

    def counted(board: Path, order: OrderRequest, settings: KrtSettings) -> Outcome:
        nonlocal routed
        routed += 1
        return route()

    finish = partial(finished, steps=FinishSteps(route=counted))
    request = AlignPartsInput(seeds=2, jobs=1, finish_at_most=at_most)
    steps = AlignSteps(measure=bench.measure, engine=bench.engine, search=searched, finish=finish)
    return align_board_parts(pcb, request, settings=krt, steps=steps), routed


def _stopped() -> NoReturn:
    raise ToolError("the router stopped after 600 s")


def _kept_back() -> Outcome:
    data = RouteData.model_construct(runs=[], not_written="a router run failed", write=None)
    return Outcome(command="route all", answer=Answer.NO, data=data)


@pytest.mark.parametrize(
    ("route", "says"),
    [(_stopped, "the router stopped after 600 s"), (_kept_back, "a router run failed")],
    ids=["raises", "writes nothing"],
)
def test_a_candidate_the_router_fails_is_told_and_the_next_one_is_tried(
    tmp_path: Path, krt: KrtSettings, route: Callable[[], Outcome], says: str
) -> None:
    outcome, routed = _run_with(route, tmp_path, krt)
    data = outcome.data
    assert isinstance(data, AlignPartsData)
    assert (outcome.answer, routed) == (Answer.NO, 2)
    failed = [one.report.failed for one in data.finished]
    assert [(one.step, one.reason) for one in failed if one is not None] == [(FinishStep.ROUTE, says)] * 2
    assert "none of the 2 placements tried could be finished" in data.not_written


def test_a_disk_that_takes_no_copy_of_the_board_ends_the_run(tmp_path: Path, krt: KrtSettings) -> None:
    # not a mark: the type checker reads this for Windows as well, where the module has none of these names
    if sys.platform == "win32":
        pytest.skip("Windows has no limit on the size of a file a process writes")
    import resource

    was = resource.getrlimit(resource.RLIMIT_FSIZE)
    fill = partial(resource.setrlimit, resource.RLIMIT_FSIZE, (200_000, was[1]))

    def full() -> NoReturn:
        fill()
        raise ToolError("the router stopped")

    try:
        with pytest.raises(OSError) as caught:
            # one placement alone: writing the next one would run into the same limit and prove nothing
            _run_with(full, tmp_path, krt, filler=" " * 400_000, at_most=1)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, was)
    assert caught.value.errno == errno.EFBIG
