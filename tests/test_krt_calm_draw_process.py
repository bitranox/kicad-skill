"""The process that asks the drawing engine: its real child, run by this Python, with a stand-in for the engine.

The stand-in is a ``grid_router.py`` where a build has its compiled module, so the request, the reply and the way a
process ends are the real ones; only the drawing is not. The real engine is asked in ``test_krt_calm_draw.py``.
"""

from __future__ import annotations

import inspect
import json
import textwrap
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from krt_fixtures import fake_installation

from kicad_skill.adapters.kicad_cli.runner import ToolError
from kicad_skill.adapters.krt.calm_draw import calm_draw, widest_ways
from kicad_skill.domain.pcb.redraw_problem import EngineInput, Way

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.provision import KrtInstallation

SQUARE = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0))
EDGES = ((0.0, 0.0, 1.0, 0.0), (1.0, 0.0, 1.0, 1.0))
GIVEN = EngineInput(
    grid=(11, 21, 0.1),
    shapes=((0, 0, "both", 0.0, 0.2, 0.0, EDGES, SQUARE), (None, 1, "vias", 0.0, 0.1, None, EDGES, ())),
    pads=((0, 0, 0.005, EDGES, SQUARE),),
    nets=(
        (0.4, 0.8, 0.4, ((1.0, 2.0, True, False, 3), (4.0, 0.1 + 0.2, True, True, 4)), 0.2),
        (0.25, 0.6, 0.3, (), 0.6),
    ),
    starts=(7.0, 18.0),
    options={"slant": 2.5, "rounds": 40},
)
#: A whole answer to ``GIVEN``: net 0 drawn, net 1 without a way.
ANSWER = "([(True, 12.5, [(0, [(1.0, 2.0), (4.0, 2.0)])], [(4.0, 2.0)]), (False, 0.0, [], [])], [(0, 1)], 9, ['7: 12'])"


def engine(folder: Path, body: str) -> KrtInstallation:
    """An installation whose engine is ``body``: Python that sees the call's name and arguments."""
    module = folder / "src" / "rust_router" / "grid_router.py"
    module.parent.mkdir(parents=True)
    head = "import json, os, sys, time\n\n\ndef _answer(name, arguments):\n"
    calls = "".join(f"\n\ndef {name}(*a):\n    return _answer('{name}', a)\n" for name in ("calm_draw", "widest_ways"))
    module.write_text(head + textwrap.indent(textwrap.dedent(body).strip(), "    ") + calls, encoding="utf-8")
    return fake_installation(folder)


def test_a_drawing_comes_back_as_the_engine_told_it(tmp_path: Path) -> None:
    drawing = calm_draw(engine(tmp_path, f"return {ANSWER}"), GIVEN)
    assert drawing.ways == (
        Way(True, 12.5, ((0, ((1.0, 2.0), (4.0, 2.0))),), ((4.0, 2.0),)),
        Way(False, 0.0, (), ()),
    )
    assert (drawing.touching, drawing.searches, drawing.log) == (((0, 1),), 9, ("7: 12",))


def test_the_engine_gets_every_row_as_it_was_given(tmp_path: Path) -> None:
    """Tuples, whole numbers and every digit: the engine refuses a list for a row and ``40.0`` for a count."""
    seen = tmp_path / "seen.txt"
    calm_draw(engine(tmp_path, f"open({str(seen)!r}, 'w').write(repr((name, arguments))); return {ANSWER}"), GIVEN)
    assert seen.read_text() == repr(("calm_draw", tuple(GIVEN)))


def test_the_widest_ways_are_asked_with_the_nets_what_stands_and_the_options(tmp_path: Path) -> None:
    seen = tmp_path / "seen.txt"
    body = f"open({str(seen)!r}, 'w').write(repr((name, arguments))); return [1.75, 0.0]"
    assert widest_ways(engine(tmp_path, body), GIVEN) == (1.75, 0.0)
    assert seen.read_text() == repr(("widest_ways", (GIVEN.grid, GIVEN.shapes, GIVEN.nets, GIVEN.options)))


def test_a_process_that_dies_is_told_with_its_last_lines(tmp_path: Path) -> None:
    body = "print('first', file=sys.stderr); raise ValueError('pad 3 lies off the grid')"
    with pytest.raises(ToolError, match=r"(?s)^calm_draw: .* exited 1:.*ValueError: pad 3 lies off the grid$"):
        calm_draw(engine(tmp_path, body), GIVEN)


def test_a_process_that_ends_without_a_reply_is_told(tmp_path: Path) -> None:
    body = "print('out of memory', file=sys.stderr, flush=True); os._exit(0)"
    with pytest.raises(ToolError, match=r"(?s)^calm_draw: no usable reply: .*\nout of memory$"):
        calm_draw(engine(tmp_path, body), GIVEN)


def test_a_process_past_its_time_is_stopped_and_told_with_what_it_was_doing(tmp_path: Path) -> None:
    started = time.monotonic()
    with pytest.raises(ToolError) as caught:
        calm_draw(engine(tmp_path, "time.sleep(60)"), GIVEN, timeout=5)
    assert time.monotonic() - started < 30
    first, last = str(caught.value).splitlines()
    assert "did not finish within 5 s" in first
    assert last == "calm_draw: 2 nets, 2 shapes"


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        pytest.param("([], [], 1, [])", "0 ways for 2 nets", id="too few ways"),
        pytest.param(ANSWER.replace("(0, 1)]", "(0, 2)]"), "touching nets", id="a net that is none"),
        pytest.param(ANSWER.replace("[(0, [", "[(2, [", 1), "ways.0.2.0.0: ", id="a third layer"),
        pytest.param(ANSWER.replace("12.5", "float('nan')"), "ways.0.1: ", id="a price that is no number"),
        pytest.param("([], [], 1)", "log: Field required", id="a part missing"),
    ],
)
def test_a_reply_that_does_not_fit_is_refused_with_the_place(tmp_path: Path, answer: str, problem: str) -> None:
    with pytest.raises(ToolError) as caught:
        calm_draw(engine(tmp_path, f"return {answer}"), GIVEN)
    assert str(caught.value).startswith("calm_draw: ")
    assert problem in str(caught.value)
    assert "pydantic" not in str(caught.value)


@pytest.mark.parametrize("answer", ["[1.0]", "[1.0, -0.5]"], ids=["too few", "below nothing"])
def test_widths_that_do_not_fit_are_refused(tmp_path: Path, answer: str) -> None:
    with pytest.raises(ToolError, match=r"^widest_ways: "):
        widest_ways(engine(tmp_path, f"return {answer}"), GIVEN)


def test_only_the_engines_own_folders_are_on_its_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither the caller's ``PYTHONPATH`` nor this package's folder, whose modules could hide the router's."""
    other = tmp_path / "other"
    monkeypatch.setenv("PYTHONPATH", str(other))
    seen = tmp_path / "seen.json"
    body = f"open({str(seen)!r}, 'w').write(json.dumps(sys.path)); return [1.0, 2.0]"
    widest_ways(engine(tmp_path, body), GIVEN)
    path = json.loads(seen.read_text())
    assert path[0] == str(tmp_path / "src" / "rust_router")
    assert not {str(other), str(Path(inspect.getfile(calm_draw)).parent)} & set(path)
