"""The search over several seeds: how they run, what becomes of each, and the order of what passes.

A stand-in for the engine answers for each seed with moves the test wrote; its boards are judged by the real judge.
Where the end of processes is asked, the real call of the engine starts real ones.
"""

from __future__ import annotations

import _thread
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING

import pytest
from cooled_board_fixtures import cooled_board
from krt_fixtures import cargo_missing
from role_fixtures import board, pad, part, via, wall
from test_krt_part_rows_process import engine
from time_limits import HANG_GUARD
from waiting_children import Switchboard

from kicad_skill.adapters.kicad_cli.runner import ToolError, ToolStoppedError, ToolTimeoutError
from kicad_skill.adapters.krt.part_rows import RowAnswer, RowSearch, part_rows
from kicad_skill.adapters.krt.provision import KrtBuildError, provision
from kicad_skill.adapters.operations.align_search import (
    NothingToMoveError,
    SearchPlan,
    SearchResult,
    SearchStart,
    SeedsFailedError,
    searched,
)
from kicad_skill.domain.pcb.copper_fit import StandingVia
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove, apply_moves
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.part_kinds import standing
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.row_judge import Gate, RowTerms
from kicad_skill.domain.pcb.row_problem import RowProblem, RowRequest, row_problem

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from kicad_skill.adapters.kicad_cli.runner import ToolRunner
    from kicad_skill.adapters.krt.settings import KrtSettings


def _resistor(number: int, x: float, y: float) -> str:
    return part(f"R{number}", x, y, pad("1", -1, 0, f"N{number}"), pad("2", 1, 0, "OUT"), fp_id="Lib:R", value="10k")


#: Five resistors down a stair: none stands in a row, and each keeps 3 mm from the next in height.
STAIR = tuple(_resistor(n, 2 + 8 * n, 7 + 3 * n) for n in range(1, 6))


def _start(text: str, *, hot: tuple[str, ...] = (), fixed: tuple[str, ...] = ()) -> tuple[RowProblem, SearchStart]:
    geometry = read_board(text)
    roles = derive_roles(geometry)
    problem = row_problem(geometry, roles, RowRequest(hot=frozenset(hot), fixed=frozenset(fixed)))
    terms = RowTerms(roles, standing(geometry, roles, hot, fixed=fixed), hot, None)
    return problem, SearchStart(text, terms, (), NetClearances())


def _found(*shifts: tuple[str, float, float], legal: bool = True) -> RowAnswer:
    moves = tuple(PartMove(reference, shift=(x, y), caps_along=False) for reference, x, y in shifts)
    return RowAnswer(legal, 0.0 if legal else 2.5, moves, (tuple(move.reference for move in moves),))


#: Two pairs side by side, one pair, another pair, and no pair at all.
TWO_PAIRS = _found(("R1", 0, 3), ("R4", 0, 3))
ONE_PAIR = _found(("R2", 0, -3))
OTHER_PAIR = _found(("R4", 0, 3))
NO_PAIR = _found(("R1", 1, 0))


@dataclass
class Engine:
    """Answers for each seed what ``says`` holds, or raises it; ``before`` is called first, in the seed's thread."""

    says: dict[int, RowAnswer | Exception]
    before: Callable[[int], None] = lambda seed: None  # what waits for nothing
    asked: list[RowSearch] = field(default_factory=list[RowSearch])

    def __call__(self, problem: RowProblem, search: RowSearch, /, *, runner: ToolRunner) -> RowAnswer:
        self.asked.append(search)
        self.before(search.seed)
        said = self.says[search.seed]
        if isinstance(said, Exception):
            raise said
        return said

    @property
    def seeds(self) -> list[int]:
        return sorted(search.seed for search in self.asked)


def _no_names(text: str, /) -> tuple[str, ...]:
    return ()


def _search(run: Engine, *, jobs: int = 4, names: Callable[[str], tuple[str, ...]] = _no_names) -> SearchResult:
    problem, start = _start(board(*STAIR))
    return searched(problem, start, SearchPlan(tuple(run.says), jobs), run=run, names=names)


@pytest.fixture
def switchboard() -> Iterator[Switchboard]:
    with Switchboard() as made:
        yield made


@pytest.fixture
def temporary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder temporary folders are made in, empty."""
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


class TestWhatComesOut:
    def test_the_best_comes_first_and_every_seed_is_told_of(self) -> None:
        result = _search(Engine({3: NO_PAIR, 0: ONE_PAIR, 2: TWO_PAIRS}))
        assert [(one.seed, one.figures.alignment.total) for one in result.candidates] == [(2, 5), (0, 7)]
        assert [(one.seed, one.passed, [miss.gate for miss in one.missed]) for one in result.seeds] == [
            (0, True, []),
            (2, True, []),
            (3, False, [Gate.CALMER]),
        ]
        assert result.start.alignment.total == 9

    def test_a_candidate_is_the_board_as_its_moves_leave_it(self) -> None:
        (best,) = _search(Engine({0: TWO_PAIRS})).candidates
        assert best.text == apply_moves(board(*STAIR), TWO_PAIRS.moves, caps={}).text
        assert (best.moves, best.rows) == (TWO_PAIRS.moves, TWO_PAIRS.rows)

    def test_the_order_the_seeds_end_in_changes_nothing(self) -> None:
        ended = {seed: threading.Event() for seed in range(5)}
        says: dict[int, RowAnswer | Exception] = {
            0: ONE_PAIR, 1: OTHER_PAIR, 2: ToolError("died"), 3: TWO_PAIRS, 4: ONE_PAIR
        }  # fmt: skip

        def last_first(seed: int) -> None:
            if seed < 4:
                assert ended[seed + 1].wait(HANG_GUARD)
            ended[seed].set()

        in_order = _search(Engine(says), jobs=1)
        assert [one.seed for one in in_order.candidates] == [3, 0, 1]
        assert _search(Engine(says, before=last_first), jobs=5) == in_order

    def test_equal_moves_are_one_candidate_of_the_lowest_seed(self) -> None:
        result = _search(Engine({7: ONE_PAIR, 4: ONE_PAIR, 9: OTHER_PAIR}))
        assert [one.seed for one in result.candidates] == [4, 9]
        assert [(one.seed, one.passed, one.same_as) for one in result.seeds] == [
            (4, True, None),
            (7, True, 4),
            (9, True, None),
        ]

    def test_a_search_that_did_not_end_legal_is_no_candidate_though_its_board_is_calmer(self) -> None:
        result = _search(Engine({0: replace(TWO_PAIRS, legal=False, broken=2.5)}))
        assert result.candidates == ()
        assert [miss.gate for miss in result.seeds[0].missed] == [Gate.LEGAL]

    def test_names_are_asked_of_the_start_and_of_what_passes(self) -> None:
        asked: list[str] = []

        def names(text: str) -> tuple[str, ...]:
            asked.append(text)
            return ("R1",) if text == moved else ("R1", "R2")

        moved = apply_moves(board(*STAIR), ONE_PAIR.moves, caps={}).text
        result = _search(Engine({0: OTHER_PAIR, 1: ONE_PAIR, 2: NO_PAIR}), jobs=1, names=names)
        assert asked == [board(*STAIR), apply_moves(board(*STAIR), OTHER_PAIR.moves, caps={}).text, moved]
        assert [one.names_left for one in result.seeds] == [("R1", "R2"), ("R1",), None]
        assert [(one.seed, one.figures.names_left) for one in result.candidates] == [(1, ("R1",)), (0, ("R1", "R2"))]
        assert result.start.names_left == ("R1", "R2")

    def test_a_part_put_past_the_edge_is_told(self) -> None:
        result = _search(Engine({0: _found(("R2", 0, -3), ("R5", 0, 30))}))
        assert Gate.MISFIT in [miss.gate for miss in result.seeds[0].missed]

    def test_a_part_put_on_a_via_that_stays_is_told(self) -> None:
        text = board(*STAIR, via(17, 10, "GND"))
        problem, start = _start(text)
        start = replace(start, vias=(StandingVia(read_board(text).vias[0]),))
        result = searched(problem, start, SearchPlan((0,)), run=Engine({0: ONE_PAIR}), names=_no_names)
        assert [(miss.gate, miss.what) for miss in result.seeds[0].missed] == [(Gate.BESIDE_VIA, "R2.1")]

    def test_a_part_put_near_a_hot_one_takes_cooling_copper_from_it(self) -> None:
        problem, start = _start(cooled_board(), hot=("Q1",))
        plan, run = SearchPlan((0,)), Engine({0: _found(("R1", -12, -15))})
        (one,) = searched(problem, start, plan, run=run, names=_no_names).seeds
        assert (Gate.COOLING, "Q1") in [(miss.gate, miss.what) for miss in one.missed]


class TestHowTheSeedsRun:
    def test_as_many_run_at_once_as_asked_and_no_more(self) -> None:
        together, lock = threading.Barrier(3), threading.Lock()
        running, most = 0, 0

        def count(seed: int) -> None:
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            together.wait(HANG_GUARD)
            with lock:
                running -= 1

        run = Engine(dict.fromkeys(range(9), ONE_PAIR), before=count)
        _search(run, jobs=3)
        assert (most, run.seeds) == (3, list(range(9)))

    def test_the_next_seed_starts_before_the_last_one_is_judged(self) -> None:
        started = threading.Event()

        def names(text: str) -> tuple[str, ...]:
            assert text == board(*STAIR) or started.wait(HANG_GUARD)
            return ()

        run = Engine({0: ONE_PAIR, 1: OTHER_PAIR}, before=lambda seed: started.set() if seed else None)
        assert len(_search(run, jobs=1, names=names).candidates) == 2

    def test_more_jobs_than_seeds(self) -> None:
        assert [one.seed for one in _search(Engine({5: ONE_PAIR}), jobs=64).candidates] == [5]

    def test_a_seed_named_twice_runs_once(self) -> None:
        problem, start = _start(board(*STAIR))
        run = Engine({2: ONE_PAIR, 8: OTHER_PAIR})
        result = searched(problem, start, SearchPlan((8, 2, 8)), run=run, names=_no_names)
        assert (run.seeds, [one.seed for one in result.seeds]) == ([2, 8], [2, 8])

    def test_each_seed_searches_as_the_plan_says(self) -> None:
        problem, start = _start(board(*STAIR))
        run, how = Engine({4: ONE_PAIR}), RowSearch(seed=0, row_gap=0.75, passes=9)
        searched(problem, start, SearchPlan((4,), search=how), run=run, names=_no_names)
        assert run.asked == [replace(how, seed=4)]

    @pytest.mark.parametrize(
        ("seeds", "jobs", "why"),
        [((), 1, "no seed"), ((3, -1), 1, "not -1"), ((2**64,), 1, "whole number"), ((0,), 0, "at a time, not 0")],
    )
    def test_a_plan_that_is_none_is_refused(self, seeds: tuple[int, ...], jobs: int, why: str) -> None:
        with pytest.raises(ValueError, match=why):
            SearchPlan(seeds, jobs)

    def test_a_search_by_another_plug_room_than_the_judge_s_is_refused(self) -> None:
        problem, start = _start(board(*STAIR))
        run = Engine({0: ONE_PAIR})
        with pytest.raises(ValueError, match=r"2\.0 mm at each plug, .* by the room of its type"):
            searched(replace(problem, plug_room=2.0), start, SearchPlan((0,)), run=run, names=_no_names)
        assert run.asked == []

    def test_a_board_whose_parts_all_stand_is_told_before_any_run(self) -> None:
        problem, start = _start(board(*STAIR), fixed=tuple(f"R{n}" for n in range(1, 6)))
        run = Engine({0: ONE_PAIR})
        with pytest.raises(NothingToMoveError, match="no part can move"):
            searched(problem, start, SearchPlan((0,)), run=run, names=_no_names)
        assert run.asked == []


class TestSeedsThatFail:
    def test_one_that_fails_is_told_and_the_others_go_on(self) -> None:
        says: dict[int, RowAnswer | Exception] = {0: ToolError("part_rows: exited 1:\nwhy"), 1: ONE_PAIR}
        result = _search(Engine({**says, 2: ToolTimeoutError("part_rows: late"), 3: TWO_PAIRS}), jobs=1)
        assert [(one.seed, one.failure) for one in result.seeds if one.figures is None] == [
            (0, "part_rows: exited 1:\nwhy"),
            (2, "part_rows: late"),
        ]
        assert not result.seeds[0].passed
        assert [one.seed for one in result.candidates] == [3, 1]

    @pytest.mark.parametrize(("jobs", "ran"), [(1, 2), (3, 3), (64, 12)])
    def test_when_the_first_all_fail_alike_no_other_starts(self, jobs: int, ran: int) -> None:
        run = Engine(dict.fromkeys(range(12), ToolError("part_rows: exited 1:\nwhy")))
        with pytest.raises(SeedsFailedError) as caught:
            _search(run, jobs=jobs)
        assert run.seeds == list(range(ran))
        assert str(caught.value).count("why") == 1
        assert ("not started" in str(caught.value)) == (ran < 12)
        assert [one.seed for one in caught.value.failed] == list(range(ran))

    def test_timeouts_are_alike_whatever_they_tell(self) -> None:
        """Their text names the temporary folder and the seed."""
        run = Engine({seed: ToolTimeoutError(f"/tmp/{seed} late") for seed in range(5)})
        with pytest.raises(SeedsFailedError, match="/tmp/0 late"):
            _search(run, jobs=1)
        assert run.seeds == [0, 1]

    def test_the_reason_told_is_that_of_the_lowest_seed(self) -> None:
        other = threading.Event()

        def last_first(seed: int) -> None:
            assert seed or other.wait(HANG_GUARD)

        class SlowError(ToolTimeoutError):
            def __str__(self) -> str:
                other.set()
                return "late: seed 1"

        run = Engine({0: ToolTimeoutError("late: seed 0"), 1: SlowError()}, before=last_first)
        with pytest.raises(SeedsFailedError) as caught:
            _search(run, jobs=2)
        assert str(caught.value).splitlines() == ["no placement came from 2 seeds", "seeds 0, 1: late: seed 0"]

    def test_the_only_seed_fails(self) -> None:
        with pytest.raises(SeedsFailedError, match=r"^no placement came from 1 seed\nseed 3: died$"):
            _search(Engine({3: ToolError("died")}))

    def test_different_failures_do_not_stop_the_search(self) -> None:
        run = Engine({0: ToolError("one"), 1: ToolError("other"), 2: ToolError("one"), 3: ONE_PAIR})
        assert [one.seed for one in _search(run, jobs=1).candidates] == [3]

    def test_an_answer_among_the_first_keeps_the_search_going(self) -> None:
        died = ToolError("died")
        run = Engine({0: died, 1: ONE_PAIR, 2: died, 3: died, 4: died})
        assert len(_search(run, jobs=1).seeds) == 5

    def test_when_every_seed_failed_each_reason_is_told_once(self) -> None:
        run = Engine({0: ToolError("one"), 1: ToolError("other"), 2: ToolError("one")})
        with pytest.raises(SeedsFailedError) as caught:
            _search(run, jobs=1)
        assert str(caught.value).splitlines() == [
            "no placement came from 3 seeds",
            "seeds 0, 2: one",
            "seed 1: other",
        ]

    @pytest.mark.parametrize("body", ["raise ValueError('no such rule')", None], ids=["refuses", "cannot start"])
    def test_a_real_engine_that_always_fails_is_told_once(self, tmp_path: Path, body: str | None) -> None:
        built = engine(tmp_path, body or "pass")
        built = built if body else replace(built, python=tmp_path / "no python")
        problem, start = _start(board(*STAIR))
        with pytest.raises(SeedsFailedError) as caught:
            searched(problem, start, SearchPlan(jobs=2), run=partial(part_rows, built), names=_no_names)
        assert [one.seed for one in caught.value.failed] == [0, 1]
        assert str(caught.value).count("\nseed") == str(caught.value).count("part_rows: ") == 1
        assert ("no such rule" if body else "no python") in str(caught.value)

    @pytest.mark.parametrize("error", [KrtBuildError("no engine"), ToolStoppedError("stopped"), RuntimeError("bug")])
    def test_what_is_no_failed_seed_goes_up_as_it_is(self, error: Exception) -> None:
        run = Engine(dict.fromkeys(range(12), error))
        with pytest.raises(type(error), match=str(error)):
            _search(run, jobs=1)
        assert run.seeds == [0]


class TestTheLog:
    def test_the_start_each_seed_and_what_is_left(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO)
        run = Engine({0: ONE_PAIR, 1: NO_PAIR, 2: ToolError("part_rows: exited 1:\na trace\nwhy")})
        _search(run, jobs=1)
        first, *lines = [one.getMessage() for one in caplog.records]
        assert first.startswith("putting 5 of 5 parts into rows with 3 seeds, 1 at a time: about ")
        assert lines == [
            "seed 0: started",
            "seed 1: started",
            "seed 0: 0 s, passed, figure 7 from 9; 2 seeds left",
            "seed 2: started",
            "seed 1: 0 s, missed: calmer; 1 seed left",
            "seed 2: 0 s, failed: part_rows: exited 1: why; 0 seeds left",
        ]

    @pytest.mark.parametrize(
        ("seeds", "jobs", "passes", "told"),
        [
            pytest.param(4, 4, 5_000_000, "about 1 s to 4 s", id="all at once"),
            pytest.param(13, 4, 5_000_000, "about 5 s to 16 s", id="the last round for one seed"),
            pytest.param(4, 4, 500_000_000, "about 2 min to 7 min", id="more passes"),
            pytest.param(4, 4, 5, "about 1 s", id="hardly any"),
        ],
    )
    def test_the_time_to_expect(
        self, caplog: pytest.LogCaptureFixture, seeds: int, jobs: int, passes: int, told: str
    ) -> None:
        caplog.set_level(logging.INFO)
        problem, start = _start(board(*STAIR))
        plan = SearchPlan(tuple(range(seeds)), jobs, RowSearch(seed=0, passes=passes))
        searched(problem, start, plan, run=Engine(dict.fromkeys(plan.seeds, ONE_PAIR)), names=_no_names)
        assert caplog.records[0].getMessage().endswith(f"{jobs} at a time: {told}")

    def test_a_failure_like_an_earlier_one_is_not_told_again(self, caplog: pytest.LogCaptureFixture) -> None:
        with pytest.raises(SeedsFailedError):
            _search(Engine(dict.fromkeys(range(3), ToolError("why"))), jobs=1)
        assert [one.getMessage() for one in caplog.records if one.levelno == logging.WARNING] == [
            "seed 0: 0 s, failed: why; 2 seeds left",
            "seed 1: 0 s, failed as seed 0 did; 1 seed left",
        ]


def _send_the_signal() -> None:
    os.kill(os.getpid(), signal.SIGINT)


@pytest.fixture
def interrupts() -> Iterator[None]:
    """An interrupt raises here, also where the tests run in the background of a shell, which turns that off."""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


#: The search as a program: the folder of the build is its argument.
SEARCHING = """
import pathlib, signal
from functools import partial
from krt_fixtures import fake_installation
from kicad_skill.adapters.krt.part_rows import part_rows
from kicad_skill.adapters.operations.align_search import SearchPlan, searched
from test_align_search import STAIR, _no_names, _start, board
signal.signal(signal.SIGINT, signal.default_int_handler)
problem, start = _start(board(*STAIR))
run = partial(part_rows, fake_installation(pathlib.Path(sys.argv[1])))
try:
    searched(problem, start, SearchPlan(tuple(range(6)), 2), run=run, names=_no_names)
except KeyboardInterrupt:
    sys.exit(7)
"""


class TestAnInterrupt:
    @pytest.mark.parametrize(
        "interrupt",
        [
            pytest.param(_thread.interrupt_main, id="as Python tells it"),
            pytest.param(_send_the_signal, id="as a signal", marks=pytest.mark.os_posix),
        ],
    )
    @pytest.mark.usefixtures("interrupts")
    def test_no_process_and_no_folder_is_left(
        self, tmp_path: Path, temporary: Path, switchboard: Switchboard, interrupt: Callable[[], None]
    ) -> None:
        if os.name != "posix" and interrupt is _send_the_signal:
            pytest.skip("Windows ends a process that is sent SIGINT this way")
        run = partial(part_rows, engine(tmp_path, f"{switchboard.calling}; time.sleep({2 * HANG_GUARD})"))
        problem, start = _start(board(*STAIR))

        def once_two_run() -> None:
            switchboard.await_calls(2)
            interrupt()

        teller = threading.Thread(target=once_two_run)
        teller.start()
        with pytest.raises(KeyboardInterrupt):
            searched(problem, start, SearchPlan(tuple(range(6)), 2), run=run, names=_no_names)
        assert list(temporary.iterdir()) == []
        teller.join(HANG_GUARD)
        switchboard.await_ends()
        assert switchboard.nobody_called()

    @pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
    def test_it_is_the_same_while_a_seed_is_judged(
        self, tmp_path: Path, temporary: Path, switchboard: Switchboard, error: type[BaseException]
    ) -> None:
        """A command turns an interrupt into an error of its own, so the search asks for no kind."""
        waits = partial(part_rows, engine(tmp_path, f"{switchboard.calling}; time.sleep({2 * HANG_GUARD})"))

        def run(problem: RowProblem, search: RowSearch, /, *, runner: ToolRunner) -> RowAnswer:
            return waits(problem, search, runner=runner) if search.seed else ONE_PAIR

        def names(text: str, /) -> tuple[str, ...]:
            if text != board(*STAIR):
                switchboard.await_calls(1)
                raise error
            return ()

        problem, start = _start(board(*STAIR))
        with pytest.raises(error):
            searched(problem, start, SearchPlan((0, 1), 1), run=run, names=names)
        assert list(temporary.iterdir()) == []
        switchboard.await_ends()

    @pytest.mark.os_posix
    @pytest.mark.skipif(os.name != "posix", reason="Windows sends no SIGINT to one process")
    def test_a_program_that_is_interrupted_ends_with_all_it_started(
        self, tmp_path: Path, temporary: Path, switchboard: Switchboard
    ) -> None:
        built = engine(tmp_path, f"{switchboard.calling}; time.sleep({2 * HANG_GUARD})")
        script = tmp_path / "searching.py"
        script.write_text(f"import sys; sys.path[:0] = {sys.path!r}\n{SEARCHING}", encoding="utf-8")
        env = {**os.environ, "TMPDIR": str(temporary)}
        with subprocess.Popen([sys.executable, str(script), str(built.root)], env=env) as program:  # noqa: S603 - this Python with the text above
            try:
                switchboard.await_calls(2)
                program.send_signal(signal.SIGINT)
                assert program.wait(HANG_GUARD) == 7
            finally:
                program.kill()
        switchboard.await_ends()
        assert list(temporary.iterdir()) == []


@pytest.mark.krt
@pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}")
def test_the_real_engine_gives_the_same_twice(krt: KrtSettings) -> None:
    run = partial(part_rows, provision(krt).installation)
    problem, start = _start(board(*STAIR, wall("W1", 0, 34, 50, 40)))
    plan = SearchPlan((0, 1, 2), 3, RowSearch(seed=0, passes=2_000))
    first, second = (searched(problem, start, plan, run=run, names=_no_names) for _ in range(2))
    assert first == second
    assert [one.failure for one in first.seeds] == ["", "", ""]
    assert first.candidates
    assert first.candidates[0].figures.alignment.total < first.start.alignment.total
