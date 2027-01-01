"""A board text with a coordinate that is no finite number: refused where it is read, and no search hangs on one.

Each case runs in a process of its own with a time limit, so a search that never ends fails its test alone.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.pcb.frame import FrameError
from kicad_skill.domain.pcb.widen_tracks import pour_state
from kicad_skill.domain.routing.copper import net_copper

_LIMIT = 60.0  # seconds; each takes about one


def said(code: str) -> str:
    """What the Python lines ``code`` print.

    Raises:
        subprocess.TimeoutExpired: they had not ended by the limit.
        subprocess.CalledProcessError: they failed.
    """
    done = subprocess.run(  # noqa: S603 - this Python with code of this file
        [sys.executable, "-c", code],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=_LIMIT,
        check=True,
    )
    return done.stdout.strip()


@pytest.mark.parametrize("odd", ["nan", "inf", "-inf", "1e300"])
def test_the_search_for_a_lattice_ends_and_finds_it_beside_a_via_that_is_nowhere(odd: str) -> None:
    code = f"""
from kicad_skill.domain.pcb.found_lattice import found_lattice
from kicad_skill.domain.pcb.geometry import ViaView
from kicad_skill.domain.pcb.polygon import Point
places = [Point(5.0 * i, 5.0 * j) for i in range(6) for j in range(6)] + [Point(float("{odd}"), 0.0)]
print(found_lattice([ViaView(at, 0.6, 0.3, ("F.Cu", "B.Cu"), "GND") for at in places]).step)
"""
    assert said(code) == "7.05"


@pytest.mark.parametrize("word", ["nan", "inf", "-inf", "1e999", "NaN"])
@pytest.mark.parametrize(
    ("item", "head"),
    [
        ('(via (at ODD 0) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "GND"))', "at"),
        ('(segment (start 0 0) (end 1 ODD) (width 0.2) (layer "F.Cu") (net "GND"))', "end"),
        ('(footprint "P" (at 1 1) (pad "1" thru_hole oval (at 0 0) (size 2 2) (drill oval 1 ODD)))', "drill"),
    ],
    ids=["via", "track", "drill"],
)
def test_a_board_with_a_number_that_is_not_finite_is_refused_where_it_is_read(item: str, head: str, word: str) -> None:
    code = f"""
from kicad_skill.domain.pcb.geometry import BoardGeometryError, read_board
try:
    read_board({"(kicad_pcb " + item.replace("ODD", word) + ")"!r})
except BoardGeometryError as error:
    print(error)
"""
    assert said(code) == f"({head} ...) holds a number that is not finite"


def test_a_filled_pour_with_a_corner_that_is_not_finite_is_refused() -> None:
    fill = '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 5 0) (xy 5 nan)))'
    with pytest.raises(FrameError, match="not finite"):
        pour_state(f'(kicad_pcb (zone (net "GND") (layer "F.Cu") {fill}))', "GND")


def test_a_track_that_is_not_finite_is_refused_where_the_routed_copper_is_read() -> None:
    board = '(kicad_pcb (segment (start 0 0) (end inf 0) (width 0.2) (layer "F.Cu") (net "A")))'
    with pytest.raises(BoardFileError, match="'inf' where a number belongs"):
        net_copper(board)
