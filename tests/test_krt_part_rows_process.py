"""One run of the row engine in a process of its own: its real child, run by this Python, and a stand-in for the engine.

The stand-in is a ``grid_router.py`` where a build has its compiled module, so the request, the reply and the way a
process ends are the real ones. The last tests ask the real engine; its rules are the subject of
``test_krt_part_rows.py``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from krt_fixtures import cargo_missing, fake_installation, fake_manifest
from pydantic import TypeAdapter
from time_limits import HANG_GUARD
from waiting_children import Switchboard

from kicad_skill.adapters.kicad_cli.runner import ToolError, ToolRunner, ToolStoppedError, ToolTimeoutError
from kicad_skill.adapters.krt.part_rows import RowSearch, part_rows
from kicad_skill.adapters.krt.provision import KrtBuildError, KrtInstallation, provision
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.row_problem import RowProblem

if TYPE_CHECKING:
    from collections.abc import Iterator

    from kicad_skill.adapters.krt.settings import KrtSettings

STORED = Path(__file__).with_name("data") / "part_rows"
STORED_PASSES = 100_000  # what the stored answers were made with


def problem_of(record: dict[str, Any]) -> RowProblem:
    """A record of the engine as the problem it is written from, with invented references; each part turns about its
    middle."""
    references = ["" if part["keep_out"] else f"P{i}" for i, part in enumerate(record["parts"])]
    offsets = [(0.0, 0.0)] * len(references)
    return TypeAdapter(RowProblem).validate_python({**record, "references": references, "turning_offsets": offsets})


def stored(name: str) -> RowProblem:
    return problem_of(json.loads((STORED / f"{name}.json").read_text(encoding="utf-8")))


def _part(role: str, at: tuple[float, float], **given: object) -> dict[str, Any]:
    made: dict[str, Any] = {"role": role, "kind": 0, "polar": False, "long": "level", "turn": 1, "at": at}
    made |= {
        "size": (4.0, 2.0),
        "header": False,
        "plug": None,
        "low": False,
        "mark": (0, 3),
        "hole": False,
        "keep_out": False,
    }
    made |= {
        "overhang": False,
        "courtyard": [(-2.0, -1.0, 2.0, 1.0)],
        "covers": [(-2.0, -1.0, 2.0, 1.0)],
        "outlines": [],
        "pads": [(1, 0.1 + 0.2, 0.0)],
        "copper": [],
    }
    return made | {"faces": [(1, 2)], "pad_box": None} | given


#: One part that stands, an area that keeps parts out, and three that move: the numbers 2, 3 and 4.
GIVEN = problem_of(
    {
        "board": (0.0, 0.0, 40.0, 30.0),
        "parts": [
            _part("stands", (5.0, 5.0), mark=None, plug=((12.0, 1.0), (1.5, 1.0))),
            _part("stands", (30.0, 25.0), kind=None, keep_out=True),
            *(_part(role, (10.0, y)) for role, y in (("free", 10.0), ("free", 15.0), ("alone", 20.0))),
        ],
        "caps": [
            {"part": 4, "serves": 0, "limit": 1.5, "bulk": False, "round": 0.0}
            | {"pad": (0.0, 0.0, 1.0, 1.0), "pin": (0.0, 0.0, 1.0, 1.0)}
        ],
        "heats": [(2, 0, 10.0)],
        "entry": [0, 2],
        "holes": [(3.0, 3.0)],
        "vias": [(7.0, 7.0, 0.5)],
        "blocks": [None, None, 0, 0, None],
        "borders": [(4, 0)],
        "rows": [[2, 3]],
    }
)
MOVES = "[(2, 1.5, -2.0, 0), (3, 0.0, 0.0, 3), (4, 0.0, 0.0, 0)]"
ROWS = "[(False, 10.0, 0.5, [3, 2])]"
SEARCH = RowSearch(seed=7)


def reply(*, legal: str = "True", broken: str = "0.0", moves: str = MOVES, rows: str = ROWS) -> str:
    return f"({legal}, {broken}, 12.5, 3, 40.0, {moves}, {rows})"


def engine(folder: Path, body: str) -> KrtInstallation:
    """An installation whose engine is ``body``: Python that sees ``given``, ``options`` and ``seed``."""
    module = folder / "src" / "rust_router" / "grid_router.py"
    module.parent.mkdir(parents=True)
    head = "import os, sys, time\n\n\ndef part_rows(given, options, seed):\n"
    module.write_text(head + textwrap.indent(textwrap.dedent(body).strip(), "    ") + "\n", encoding="utf-8")
    return fake_installation(folder)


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


def test_an_answer_names_parts_by_reference_and_leaves_out_what_does_not_move(tmp_path: Path) -> None:
    answer = part_rows(engine(tmp_path, f"return {reply()}"), GIVEN, SEARCH, runner=ToolRunner())
    assert (answer.legal, answer.broken) == (True, 0.0)
    assert answer.moves == (
        PartMove("P2", shift=(1.5, -2.0), caps_along=False),
        PartMove("P3", rotate=270.0, caps_along=False),
    )
    assert answer.rows == (("P3", "P2"),)


def test_the_dust_of_the_engine_s_sums_is_no_move(tmp_path: Path) -> None:
    moves = "[(2, 1.5000000000000002, -1.9999999999999996, 0), (3, -7e-15, 7e-15, 0), (4, 0.0, -7e-15, 2)]"
    answer = part_rows(engine(tmp_path, f"return {reply(moves=moves)}"), GIVEN, SEARCH, runner=ToolRunner())
    assert repr(answer.moves) == repr(
        (
            PartMove("P2", shift=(1.5, -2.0), caps_along=False),
            PartMove("P4", rotate=180.0, caps_along=False),
        )
    )


def test_an_answer_that_breaks_rules_is_an_answer(tmp_path: Path) -> None:
    said = reply(legal="False", broken="3.25")
    answer = part_rows(engine(tmp_path, f"return {said}"), GIVEN, SEARCH, runner=ToolRunner())
    assert (answer.legal, answer.broken, len(answer.moves)) == (False, 3.25, 2)


def test_the_engine_gets_every_field_and_every_list_as_a_tuple(tmp_path: Path) -> None:
    """It takes neither a list for a row nor ``5000000.0`` for a count, and the names of the parts stay here."""
    seen = tmp_path / "seen.txt"
    body = f"open({str(seen)!r}, 'w').write(repr((given, options, seed))); return {reply()}"
    search = RowSearch(seed=7, row_gap=0.75, start=0.5, passes=9)
    part_rows(engine(tmp_path, body), GIVEN, search, runner=ToolRunner())
    given = dataclasses.asdict(GIVEN)
    del given["references"], given["turning_offsets"], given["plug_room"]
    for record in given["parts"]:
        record["role"], record["long"] = record["role"].value, record["long"].value
    plain = cast("object", _plain(given))
    options = {"passes": 9, "plug_fills": True, "start": 0.5, "row_gap": 0.75}
    assert eval(seen.read_text()) == (plain, options, 7)  # noqa: S307 - the stand-in's own repr


def _plain(value: Any) -> Any:
    """``value`` with its named tuples as plain ones."""
    if isinstance(value, dict):
        return {name: _plain(one) for name, one in cast("dict[str, Any]", value).items()}
    return tuple(map(_plain, cast("tuple[Any, ...]", value))) if isinstance(value, tuple) else value


def test_a_search_left_to_its_defaults_is_the_plan_s() -> None:
    assert RowSearch(seed=0) == RowSearch(seed=0, row_gap=0.5, start=0.6, passes=5_000_000)


def test_a_build_without_the_engine_is_refused_before_any_process(tmp_path: Path) -> None:
    """No :class:`ToolError`: a search must not count it as one seed that failed."""
    marker = tmp_path / "ran"
    whole = engine(tmp_path, f"open({str(marker)!r}, 'w').close(); return {reply()}")
    without = dataclasses.replace(whole, manifest=fake_manifest(left_out="error: patch does not apply"))
    with pytest.raises(KrtBuildError, match=r"parts into rows: 20-part-rows\.patch .*patch does not apply"):
        part_rows(without, GIVEN, SEARCH, runner=ToolRunner())
    assert not marker.exists()


@pytest.mark.parametrize("kind", ["ValueError", "TypeError"])
def test_a_refusal_of_the_engine_is_told_with_its_text(tmp_path: Path, kind: str) -> None:
    body = f"raise {kind}('part 3 has no usable geometry')"
    with pytest.raises(ToolError, match=rf"(?s)^part_rows: .* exited 1:.*{kind}: part 3 has no usable geometry$"):
        part_rows(engine(tmp_path, body), GIVEN, SEARCH, runner=ToolRunner())


def test_a_process_that_ends_without_a_reply_is_told(tmp_path: Path) -> None:
    body = "print('out of memory', file=sys.stderr, flush=True); os._exit(0)"
    with pytest.raises(ToolError, match=r"(?s)^part_rows: no usable reply: .*\nout of memory$"):
        part_rows(engine(tmp_path, body), GIVEN, SEARCH, runner=ToolRunner())


def test_a_process_past_its_time_is_told_as_that_with_what_it_was_doing(
    tmp_path: Path, temporary: Path, switchboard: Switchboard
) -> None:
    built = engine(tmp_path, f"{switchboard.calling}; time.sleep({2 * HANG_GUARD})")
    with pytest.raises(ToolTimeoutError) as caught:
        part_rows(built, GIVEN, SEARCH, runner=ToolRunner(start=switchboard.start), timeout=0.5)
    switchboard.await_ends()
    first, last = str(caught.value).splitlines()
    assert "did not finish within 0.5 s" in first
    assert last == "part_rows: 5 parts, seed 7, 5000000 passes"
    assert list(temporary.iterdir()) == []


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        pytest.param(reply(moves=MOVES.replace("(4,", "(5,")), "moves", id="a part that is none"),
        pytest.param(reply(moves=MOVES.replace("(4,", "(-1,")), "moves", id="a part below none"),
        pytest.param(reply(moves=MOVES.replace("(4,", "(0,")), "moves", id="a part that stands"),
        pytest.param(reply(moves=MOVES.replace("(4,", "(1,")), "moves", id="an area that is no part"),
        pytest.param(reply(moves=MOVES.replace("(4,", "(3,")), "moves", id="a part twice, another not"),
        pytest.param(reply(moves=MOVES.replace("[", "[(4, 1.0, 1.0, 0), ")), "moves", id="a part twice"),
        pytest.param(reply(moves=MOVES.replace(", (4, 0.0, 0.0, 0)", "")), "moves", id="a part left out"),
        pytest.param(reply(rows="[(True, 1.0, 0.5, [2, 5])]"), "row", id="a row with a part that is none"),
        pytest.param(reply(rows="[(True, 1.0, 0.5, [2, 0])]"), "row", id="a row with a part that stands"),
        pytest.param(reply(rows="[(True, 1.0, 0.5, [2, 3]), (True, 9.0, 0.5, [3, 4])]"), "row", id="in two rows"),
        pytest.param(reply(moves=MOVES.replace("0, 3)", "0, 4)")), "moves.1.3: ", id="five quarters"),
        pytest.param(reply(moves=MOVES.replace("0, 3)", "0, -1)")), "moves.1.3: ", id="a quarter less than none"),
        pytest.param(reply(moves=MOVES.replace("0, 3)", "0, 1.0)")), "moves.1.3: ", id="a turn that is no count"),
        pytest.param(reply(moves=MOVES.replace("1.5", "float('nan')")), "moves.0.1: ", id="no number"),
        pytest.param(reply(moves=MOVES.replace("-2.0", "float('inf')")), "moves.0.2: ", id="without end"),
        pytest.param(reply(legal="1"), "legal: ", id="legal as a number"),
        pytest.param(reply(broken="float('nan')"), "broken: ", id="broken by no number"),
        pytest.param("(True, 0.0, 12.5, 3, 40.0, [])", "shorter than", id="a part of the answer missing"),
        pytest.param(f"{reply()} + (1,)", "longer than", id="more than the answer"),
    ],
)
def test_a_reply_that_does_not_fit_is_refused(tmp_path: Path, answer: str, problem: str) -> None:
    with pytest.raises(ToolError) as caught:
        part_rows(engine(tmp_path, f"return {answer}"), GIVEN, SEARCH, runner=ToolRunner())
    assert str(caught.value).startswith("part_rows: ")
    assert problem in str(caught.value)
    assert "pydantic" not in str(caught.value)


def test_a_stop_ends_the_seeds_that_run_and_leaves_nothing_behind(
    tmp_path: Path, temporary: Path, switchboard: Switchboard
) -> None:
    built = engine(tmp_path, f"{switchboard.calling}; time.sleep({2 * HANG_GUARD})")
    with ThreadPoolExecutor(2) as pool:
        runner = ToolRunner()
        seeds = [pool.submit(part_rows, built, GIVEN, RowSearch(seed=n), runner=runner) for n in range(2)]
        switchboard.await_calls(2)
        assert len(list(temporary.iterdir())) == 2
        runner.stop()
        switchboard.await_ends()
        for seed in seeds:
            with pytest.raises(ToolStoppedError):
                seed.result(HANG_GUARD)
    assert list(temporary.iterdir()) == []
    with pytest.raises(ToolStoppedError):
        part_rows(built, GIVEN, SEARCH, runner=runner)
    assert switchboard.nobody_called()


#: A program that asks for a run; its arguments are the build's folder, its Python and the problem.
ASKING = """
import pathlib, sys
from pydantic import TypeAdapter
from krt_fixtures import fake_installation
from kicad_skill.adapters.kicad_cli.runner import ToolRunner
from kicad_skill.adapters.krt.part_rows import RowSearch, part_rows
from kicad_skill.domain.pcb.row_problem import RowProblem
import dataclasses
build = dataclasses.replace(fake_installation(pathlib.Path(sys.argv[1])), python=pathlib.Path(sys.argv[2]))
problem = TypeAdapter(RowProblem).validate_json(sys.stdin.readline())
part_rows(build, problem, RowSearch(seed=0), runner=ToolRunner())
"""


def test_a_child_ends_when_the_process_that_asked_is_killed(
    tmp_path: Path, temporary: Path, switchboard: Switchboard
) -> None:
    """Its temporary folder stays: nobody is left to remove it."""
    built = engine(tmp_path, f"{switchboard.calling}; time.sleep({2 * HANG_GUARD})")
    script = tmp_path / "asking.py"
    script.write_text(f"import sys; sys.path[:0] = {sys.path!r}\n{ASKING}", encoding="utf-8")
    command = [sys.executable, str(script), str(built.root), str(built.python)]
    env = {**os.environ, **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temporary))}
    with subprocess.Popen(command, stdin=subprocess.PIPE, env=env) as asking:  # noqa: S603 - this Python with the text above
        assert asking.stdin is not None
        try:
            asking.stdin.write(TypeAdapter(RowProblem).dump_json(GIVEN) + b"\n")
            asking.stdin.flush()
            switchboard.await_calls(1)
        finally:
            asking.kill()
        switchboard.await_ends()
    assert len(list(temporary.iterdir())) == 1


@pytest.fixture(scope="module")
def router(krt: KrtSettings) -> KrtInstallation:
    return provision(krt).installation


real = [
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]


class TestTheRealEngine:
    pytestmark = real

    @pytest.mark.parametrize("name", ["invented_80_by_45", "invented_130_by_90"])
    def test_a_stored_answer_comes_back_through_a_process(self, router: KrtInstallation, name: str) -> None:
        given = stored(name)
        answer = part_rows(router, given, RowSearch(seed=0, passes=STORED_PASSES), runner=ToolRunner())
        legal, broken, _, _, _, moves, rows = json.loads((STORED / f"{name}.answer.json").read_text(encoding="utf-8"))
        assert (answer.legal, answer.broken) == (legal, broken)
        assert [move.reference for move in answer.moves] == [f"P{part}" for part, *_ in moves]
        for move, (_, x, y, turn) in zip(answer.moves, moves):  # noqa: B905 - as many, by the line above
            assert move.shift == pytest.approx((x, y), abs=1e-9)
            assert move.rotate == 90 * turn
        assert answer.rows == tuple(tuple(f"P{part}" for part in parts) for *_, parts in rows)

    @pytest.mark.parametrize(
        ("search", "why"),
        [
            pytest.param(RowSearch(seed=0, passes=0), "ValueError: the passes", id="no pass"),
            pytest.param(RowSearch(seed=0, row_gap=float("nan")), "ValueError: the passes", id="a gap that is none"),
        ],
    )
    def test_what_it_refuses_is_told_with_its_text(self, router: KrtInstallation, search: RowSearch, why: str) -> None:
        with pytest.raises(ToolError) as caught:
            part_rows(router, stored("invented_80_by_45"), search, runner=ToolRunner())
        assert why in str(caught.value)
