"""``board redraw-tracks`` with a stand-in for the engine: how often it draws, what it writes and what keeps it from it.

KiCad is the real one; what the engine answers is written by each test (:mod:`redraw_fixtures`).
"""

from __future__ import annotations

import json
import shlex
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import KICAD_CLI, needs_kicad_cli
from krt_fixtures import fake_build
from pydantic import ValidationError
from redraw_fixtures import StandIn, part, track, with_supply_class, written
from test_pcb_ground_lattice import pad as part_pad
from test_pcb_ground_lattice import rect, zone

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.kicad_cli.runner import ToolError
from kicad_skill.adapters.krt.provision import KrtBuildError
from kicad_skill.adapters.operations.redraw_run import MOST_DRAWINGS
from kicad_skill.adapters.operations.redraw_tracks import KnownOfBoard, RedrawData, RedrawInput, redraw_board_tracks
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.redraw_keep import KeepReason
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.user_groups import GroupLeft
from kicad_skill.domain.routing.kept_widths import StoodWidths

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.geometry import TrackView

pytestmark = [*needs_kicad_cli, pytest.mark.os_posix]

#: Joins the pours of both sides whatever happens to the vias.
JOINT = part("J9", "GND", (5, 20), size=(1.6, 1.6), plated=True)
#: Two nets, each with a pad at either end of the board, routed with a detour.
A = (part("R1", "A", (10, 10)), part("R2", "A", (40, 10)), track("A", (10, 10), (10, 14), (40, 14), (40, 10)))
B = (part("R3", "B", (10, 30)), part("R4", "B", (40, 30)), track("B", (10, 30), (10, 26), (40, 26), (40, 30)))


def run(
    pcb: Path, engine: StandIn, request: dict[str, object] | None = None, *, force: bool = False
) -> tuple[str, RedrawData]:
    outcome = redraw_board_tracks(pcb, RedrawInput.model_validate(request or {}), settings=engine.settings, force=force)
    assert isinstance(outcome.data, RedrawData)
    return outcome.answer.value, outcome.data


def tracks(pcb: Path, net: str) -> list[TrackView]:
    return [one for one in read_board(pcb.read_text(encoding="utf-8")).tracks if one.net == net]


def lines(pcb: Path) -> set[tuple[object, ...]]:
    """Every track of the board, whichever of its ends is written first."""
    board = read_board(pcb.read_text(encoding="utf-8"))
    return {(one.net, one.layer, one.width, frozenset((one.start, one.end))) for one in board.tracks}


def refused(pcb: Path, engine: StandIn) -> RedrawData:
    """The data of a run that must answer ``no`` and leave the board alone."""
    before = pcb.read_bytes()
    answer, data = run(pcb, engine)
    assert (answer, data.write) == ("no", None)
    assert pcb.read_bytes() == before
    return data


def test_the_tracks_are_drawn_anew_and_the_figures_told_before_and_after(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A, *B)
    engine = StandIn(tmp_path, pcb)
    answer, data = run(pcb, engine)
    assert (answer, data.not_written, data.drawings) == ("yes", "", 1)
    assert data.write is not None
    assert data.write.written
    assert [(one.start.y, one.end.y, one.width) for one in tracks(pcb, "A")] == [(10.0, 10.0, 0.4)]
    assert data.nets == ["A", "B"]
    assert (data.removed.tracks, data.added.tracks, data.removed.vias, data.added.vias) == (6, 2, 0, 0)
    assert data.after is not None
    assert (data.before.length, data.after.length) == (76.0, 60.0)
    assert set(data.after.pour_areas) == {"GND"}
    assert drc(pcb, schematic_parity=False).errors == 0
    assert len(engine.drawings) == 1


def test_a_board_drawn_as_it_should_be_once_more_gets_the_same_tracks(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A, *B)
    run(pcb, StandIn(tmp_path / "one", pcb))
    first = lines(pcb)
    answer, _ = run(pcb, StandIn(tmp_path / "two", pcb), force=True)
    assert answer == "yes"
    assert lines(pcb) == first


# --- one ground pour that shrinks

#: Two grounds, each in one piece on both sides, and a short net over the smaller one.
TWO_GROUNDS = (
    zone("GND", rect(0, 0, 40, 40)),
    zone("GNDA", rect(41, 0, 50, 40)),
    JOINT,
    part("J8", "GNDA", (49, 38), plated=True),
    part("R1", "A", (43, 5)),
    part("R2", "A", (47, 5)),
    track("A", (43, 5), (47, 5)),
)
#: Draws the net down the smaller ground and up again, so that it cuts copper there and parts nothing.
LONG_WAY = """
def draw(nets, number):
    (ax, ay), (bx, by) = groups(nets[0])
    return [way((0, [(ax, ay), (ax, ay + {down}), (bx, by + {down}), (bx, by)]))], []
"""


def test_one_ground_pour_that_lost_more_than_its_share_is_named_and_the_board_written(tmp_path: Path) -> None:
    pcb = written(tmp_path, *TWO_GROUNDS, pour=False)
    answer, data = run(pcb, StandIn(tmp_path, pcb, LONG_WAY.format(down=28)))
    assert (answer, data.not_written) == ("yes", "")
    assert data.after is not None
    was, now = data.before.pour_areas, data.after.pour_areas
    assert sum(now.values()) >= 0.95 * sum(was.values()), "the premise: all together they keep enough"
    (told,) = data.shrunk_pours
    assert (told.net, told.before, told.after) == ("GNDA", was["GNDA"], now["GNDA"])
    assert 100 * now["GNDA"] / was["GNDA"] - 0.1 <= told.percent <= 100 * now["GNDA"] / was["GNDA"] < 95


def test_a_ground_pour_that_keeps_its_share_is_not_named(tmp_path: Path) -> None:
    pcb = written(tmp_path, *TWO_GROUNDS, pour=False)
    answer, data = run(pcb, StandIn(tmp_path, pcb, LONG_WAY.format(down=2)))
    assert data.after is not None
    assert data.after.pour_areas["GNDA"] < data.before.pour_areas["GNDA"], "the premise"
    assert (answer, data.shrunk_pours) == ("yes", [])


# --- widths

SUPPLY = (
    part("U1", "+5V", (10, 10), supply=True),
    part("U2", "+5V", (40, 10), supply=True),
    track("+5V", (10, 10), (10, 14), (40, 14), (40, 10)),
)


#: The same supply net lower down, clear of A and B.
SUPPLY_BELOW = (
    part("U1", "+5V", (10, 20), supply=True),
    part("U2", "+5V", (40, 20), supply=True),
    track("+5V", (10, 20), (40, 20)),
)


def test_a_net_is_drawn_as_wide_as_its_tightest_passage_and_widened_where_there_is_room(tmp_path: Path) -> None:
    """The passage: two pads 1.6 mm apart in the middle of the way, a track between them 1.0 mm wide at most."""
    gate = (part("R5", "B", (25, 8.7)), part("R6", "B", (25, 11.3)))
    pcb = written(tmp_path, JOINT, *A, *gate, track("B", (25, 8.7), (28, 8.7), (28, 11.3), (25, 11.3)))
    engine = StandIn(
        tmp_path,
        pcb,
        """
        def widest(nets, number):
            return [1.1, 0.4]

        def draw(nets, number):
            (ax, ay), (bx, by) = groups(nets[1])
            round_it = [(ax, ay), (ax, ay - 3), (ax + 18, ay - 3), (ax + 18, by + 3), (bx, by + 3), (bx, by)]
            return [straight(nets[0]), way((0, round_it))], []
        """,
    )
    _, data = run(pcb, engine, {"widths": {"A": 2.0}})
    (told,) = [one for one in data.widths if one.net == "A"]
    assert (told.wanted, told.drawn, told.reached, told.given_back) == (2.0, 1.0, 2.0, "")
    (neck,) = told.necks
    assert (neck.layer, neck.width) == ("F.Cu", 1.1)
    assert neck.obstacle in {"pad R5.1 (B)", "pad R6.1 (B)"}
    assert neck.x < 25 < neck.end_x
    assert engine.drawings[0][0][0] == 1.0
    assert (data.arcs, data.angular) == (4, 0)


def test_nets_that_fail_together_are_drawn_again_with_narrow_supply_tracks(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *SUPPLY, *B)
    engine = StandIn(
        tmp_path,
        pcb,
        """
        def draw(nets, number):
            return [straight(net) for net in nets], [(0, 1)] if nets[0][0] > 0.5 else []
        """,
    )
    answer, data = run(pcb, engine)
    assert (answer, data.drawings, data.touching) == ("yes", 2, [])
    assert [drawing[0][0] for drawing in engine.drawings] == [0.6, 0.4]
    assert [(one.net, one.wanted, one.drawn, one.reached) for one in data.widths] == [("+5V", 0.6, 0.4, 0.6)]


def test_without_a_narrower_supply_net_a_failed_drawing_is_not_made_twice(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A, *B)
    data = refused(
        pcb, StandIn(tmp_path, pcb, "def draw(nets, number):\n    return [straight(n) for n in nets], [(0, 1)]")
    )
    assert (data.drawings, data.touching, data.after) == (1, [("A", "B")], None)
    assert data.not_written == "the tracks of A and B still touch"


def test_a_net_that_would_take_too_much_of_the_pours_goes_back(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    engine = StandIn(tmp_path, pcb, "def widest(nets, number):\n    return [0.6]")
    _, data = run(pcb, engine, {"widths": {"A": 10.0}})
    (told,) = data.widths
    assert (told.wanted, told.drawn, told.reached) == (10.0, 0.5, 0.5)
    assert "95% is the least" in told.given_back


def test_a_signal_drawn_narrower_than_it_was_is_told_and_widened_again(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    _, data = run(pcb, StandIn(tmp_path, pcb, "def widest(nets, number):\n    return [0.41]"))
    assert [(one.net, one.wanted, one.drawn, one.reached) for one in data.widths] == [("A", 0.4, 0.3, 0.4)]


def redrawn(pcb: Path, engine: StandIn, known: KnownOfBoard) -> RedrawData:
    outcome = redraw_board_tracks(pcb, settings=engine.settings, known=known)
    assert isinstance(outcome.data, RedrawData)
    assert outcome.answer.value == "yes", outcome.data.not_written
    return outcome.data


def test_a_net_that_stood_wider_is_drawn_as_wide_again_and_the_others_as_they_are(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A, *B, *SUPPLY_BELOW)
    engine = StandIn(tmp_path, pcb)
    redrawn(pcb, engine, KnownOfBoard(stood=StoodWidths({"A": 1.2, "B": 0.2, "+5V": 2.0, "GONE": 3.0})))
    assert {net: {one.width for one in tracks(pcb, net)} for net in ("A", "B", "+5V")} == {
        "A": {1.2},
        "B": {0.4},
        "+5V": {2.0},
    }


def test_a_supply_net_that_stood_narrower_than_it_should_be_is_drawn_as_wide_as_it_should(tmp_path: Path) -> None:
    """Wider than it is routed, narrower than a supply net gets: how it stood takes nothing from it."""
    pcb = written(tmp_path, JOINT, *A, *SUPPLY_BELOW)
    redrawn(pcb, StandIn(tmp_path, pcb), KnownOfBoard(stood=StoodWidths({"+5V": 0.5})))
    assert {one.width for one in tracks(pcb, "+5V")} == {0.6}


def test_nets_that_do_not_fit_as_wide_as_they_stood_are_drawn_as_without(tmp_path: Path) -> None:
    """The signal goes back to the width it is routed at, the supply net to its class's."""
    pcb = written(tmp_path, JOINT, *A, *SUPPLY_BELOW)
    body = """
    def widest(nets, number):
        return [9.0 if net[0] > 0.6 else net[0] + 0.1 for net in nets]

    def draw(nets, number):
        return [straight(net) for net in nets], [(0, 1)] if nets[1][0] > 0.5 else []
    """
    engine = StandIn(tmp_path, pcb, body)
    data = redrawn(pcb, engine, KnownOfBoard(stood=StoodWidths({"A": 1.2, "+5V": 2.0})))
    assert data.drawings == 2
    assert [[width for width, _ in drawing] for drawing in engine.drawings] == [[2.0, 1.2], [0.4, 0.4]]


def test_the_roles_of_the_caller_tell_what_feeds_the_board(tmp_path: Path) -> None:
    """A pin header is no edge connector by itself; as one, the net it feeds is part of the entry chain."""
    header = part("J5", "RAW", (10, 30)).replace("Lib:P", "Connector_PinHeader_2.54mm:PinHeader_1x01")
    fuse = part("F1", "RAW", (20, 30))[:-1] + ' (pad "2" smd rect (at 3 0) (size 1 1) (layers "F.Cu") (net "V")))'
    load = part("U3", "V", (40, 30), supply=True)
    routed = (track("RAW", (10, 30), (20, 30)), track("V", (23, 30), (40, 30)))
    given = GivenRoles(edge_connectors=frozenset({"J5"}))
    found: list[dict[str, float]] = []
    for name, roles in (("without", None), ("with", given)):
        folder = tmp_path / name
        folder.mkdir()
        pcb = written(folder, JOINT, header, fuse, load, *routed)
        data = redrawn(pcb, StandIn(folder, pcb), KnownOfBoard(roles=roles))
        found.append({one.net: one.wanted for one in data.widths})
    assert found == [{"V": 0.6}, {"RAW": 1.2, "V": 1.0}]


def narrow_supply(tmp_path: Path, answer: str) -> tuple[Path, StandIn]:
    """A supply net routed at 0.2 mm on a board that allows 0.25 mm, its widest way 0.3 mm: 0.2 less a grid step."""
    pads = (part("U1", "+5V", (10, 10), supply=True), part("U2", "+5V", (40, 10), supply=True))
    old = track("+5V", (10, 10), (10, 14), (40, 14), (40, 10), width=0.2)
    gate = (part("R5", "B", (25, 9.12)), part("R6", "B", (25, 10.88)))
    joined = track("B", (25, 9.12), (28, 9.12), (28, 10.88), (25, 10.88))
    pcb = written(tmp_path, JOINT, *pads, old, *gate, joined, rules={"min_track_width": 0.25})
    body = f"def widest(nets, number):\n    return [0.3, 0.6]\n\ndef draw(nets, number):\n    {answer}"
    return pcb, StandIn(tmp_path, pcb, body)


def test_nothing_is_drawn_or_necked_below_the_board_s_least_track_width(tmp_path: Path) -> None:
    pcb, engine = narrow_supply(
        tmp_path,
        """(ax, ay), (bx, by) = groups(nets[1])
    round_it = [(ax, ay), (ax, ay - 3), (ax + 18, ay - 3), (ax + 18, by + 3), (bx, by + 3), (bx, by)]
    return [straight(nets[0]), way((0, round_it))], []""",
    )
    _, data = run(pcb, engine)
    (told,) = [one for one in data.widths if one.net == "+5V"]
    assert (engine.drawings[0][0][0], told.drawn) == (0.25, 0.25)
    assert [neck.width for neck in told.necks] == [0.25]
    assert data.after is not None
    assert data.after.state.drc.errors <= data.before.state.drc.errors


def test_a_net_without_a_way_at_the_least_width_is_named_and_not_drawn_thinner(tmp_path: Path) -> None:
    pcb, engine = narrow_supply(tmp_path, "return [straight(n) if n[0] != 0.25 else NONE for n in nets], []")
    data = refused(pcb, engine)
    assert (data.without_way, [drawing[0][0] for drawing in engine.drawings]) == (["+5V"], [0.25])
    assert data.not_written.startswith("no way was found for +5V")


def test_the_width_a_supply_net_should_have_is_not_told_below_the_board_s_least(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *SUPPLY, *B, rules={"min_track_width": 0.7})
    _, data = run(pcb, StandIn(tmp_path, pcb))
    assert [(one.net, one.wanted, one.drawn) for one in data.widths if one.net == "+5V"] == [("+5V", 0.7, 0.7)]


def test_a_supply_net_narrow_at_the_least_width_already_is_not_drawn_twice(tmp_path: Path) -> None:
    """Its class asks for less than the board allows: a second drawing at that would be the first one again."""
    pcb = written(tmp_path, JOINT, *SUPPLY, *B, rules={"min_track_width": 0.7})
    engine = StandIn(tmp_path, pcb, "def draw(nets, number):\n    return [straight(n) for n in nets], [(0, 1)]")
    data = refused(pcb, engine)
    assert data.drawings == 1
    assert [drawing[0][0] for drawing in engine.drawings] == [0.7]


def test_a_branch_that_starts_near_the_end_of_a_straight_leaves_no_loose_end(tmp_path: Path) -> None:
    """The straight ends nearer to the far end of the branch's first arc than to its start: KiCad counts it for the
    far end and calls the start loose."""
    pads = (part("R1", "A", (10, 10)), part("R2", "A", (20, 11.27), size=(1.6, 1.6)), part("R3", "A", (40, 9.72)))
    old = track("A", (10, 10), (10, 20), (20, 20), (20, 11.27), (40, 11.27), (40, 9.72), width=0.6)
    pcb = written(tmp_path, JOINT, *pads, old)
    engine = StandIn(
        tmp_path,
        pcb,
        """
        def draw(nets, number):
            branch = [(18.65, 10), (18.93, 9.72), (40, 9.72)]
            return [way((0, [(10, 10), (20, 10), (20, 11.27)]), (0, branch))], []
        """,
    )
    assert drc(pcb).of_type("track_dangling") == ()
    answer, data = run(pcb, engine)
    assert (answer, data.arcs) == ("yes", 2)
    assert drc(pcb).of_type("track_dangling") == ()
    assert sum(one.is_arc for one in tracks(pcb, "A")) == 2


# --- what keeps the board from being written


def test_a_net_without_a_way_is_named_and_nothing_written(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A, *B)
    data = refused(pcb, StandIn(tmp_path, pcb, "def draw(nets, number):\n    return [straight(nets[0]), NONE], []"))
    assert (data.without_way, data.not_written, data.after) == (["B"], "no way was found for B", None)


def test_a_net_the_engine_leaves_open_is_found_by_kicad(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A, *B)
    data = refused(pcb, StandIn(tmp_path, pcb, "def draw(nets, number):\n    return [straight(nets[0]), way()], []"))
    assert data.not_written == "the new tracks leave 1 unconnected items, the board had 0"


def test_more_drc_errors_than_before_keep_the_board(tmp_path: Path) -> None:
    rule = """(rule "front only" (constraint disallow track) (condition "A.Layer == 'B.Cu'"))"""
    pcb = written(tmp_path, JOINT, *A, rule=rule)
    engine = StandIn(
        tmp_path,
        pcb,
        """
        def draw(nets, number):
            (ax, ay), (bx, by) = groups(nets[0])
            one, other = (ax + 10, ay), (ax + 15, ay)
            return [way((0, [(ax, ay), one]), (1, [one, other]), (0, [other, (bx, by)]), vias=[one, other])], []
        """,
    )
    assert refused(pcb, engine).not_written == "the new tracks leave 1 items_not_allowed errors, the board had 0"


def test_tracks_that_break_a_rule_as_often_as_the_old_ones_are_written_and_named(tmp_path: Path) -> None:
    rule = """(rule "thin" (constraint track_width (max 0.1mm)) (condition "A.Type == 'Track'"))"""
    pcb = written(tmp_path, JOINT, *A, rule=rule)
    answer, data = run(pcb, StandIn(tmp_path, pcb))
    assert (answer, data.not_written) == ("yes", "")
    assert data.after is not None
    assert (data.before.state.drc.errors, data.after.state.drc.errors) == (3, 1)
    assert len(data.new_errors) == 1
    said = data.new_errors[0]
    assert "[A]" in said and said.endswith("(track_width)")


def test_holes_too_near_each_other_keep_the_board_though_they_are_a_warning(tmp_path: Path) -> None:
    rule = '(rule "holes" (constraint hole_to_hole (min 3mm)))'
    pcb = written(tmp_path, JOINT, *A, rule=rule, rule_severities={"hole_to_hole": "warning"})
    engine = StandIn(
        tmp_path,
        pcb,
        """
        def draw(nets, number):
            (ax, ay), (bx, by) = groups(nets[0])
            one, other = (ax + 10, ay), (ax + 12, ay)
            return [way((0, [(ax, ay), one]), (1, [one, other]), (0, [other, (bx, by)]), vias=[one, other])], []
        """,
    )
    assert refused(pcb, engine).not_written == "the new tracks leave 1 holes too near each other, the board had 0"


#: Ground on the front only, a pad of it in the middle, and what an engine answers that closes a ring round that pad.
FRONT_ONLY = (zone("GND", rect(0, 0, 50, 40), layers='"F.Cu"'), part("U5", "GND", (25, 20)))
RING = """
def ring(x, y, r=3):
    return (0, [(x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r), (x - r, y - r)])

def draw(nets, number):
    (ax, ay), (bx, by) = groups(nets[0])
    signal = way((0, [(ax, ay), (bx, by)]), (0, [(22, ay), (22, 17)]), ring(25, 20))
    if len(nets) < 2:
        return [signal], []
    under = [(25, 18.5), (25, 15)]
    return [signal, way((0, [(25, 20), under[0]]), (1, under), (0, [under[1], (25, 14)]), vias=under)], []
"""


#: The ground way of RING gets into the way of the signal when it is wider than 0.5 mm.
TOUCHES_WHEN_WIDE = """
free = draw

def draw(nets, number):
    ways, touching = free(nets, number)
    return ways, [(0, 1)] if len(nets) > 1 and nets[1][0] > 0.5 else touching
"""


def test_a_pour_in_more_pieces_keeps_the_board_though_a_ground_way_joins_them(tmp_path: Path) -> None:
    pcb = written(tmp_path, *FRONT_ONLY, part("U6", "GND", (45, 35)), *A, pour=False)
    data = refused(pcb, StandIn(tmp_path, pcb, RING))
    assert data.after is not None
    assert (data.after.state.drc.unconnected, data.ground_ways, data.one_sided) == (0, ["GND"], ["GND"])
    assert data.not_written == "the new tracks leave 1 splits in the pour of GND, the board had 0"


#: Takes the track named out of every board it is given that the engine has drawn: the old track of A is gone there.
LOSES = """
import pathlib, re, sys

for name in sys.argv[1:]:
    if name.endswith(".kicad_pcb"):
        path = pathlib.Path(name)
        text = path.read_text(encoding="utf-8")
        if "(end 40 14)" not in text:
            items = re.split(r"(?=\\n\\t\\()", text)
            path.write_text("".join(one for one in items if '(uuid "{held}")' not in one), encoding="utf-8")
"""


def lost_in_group(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, StandIn]:
    """A board whose group ``name`` loses its track, to a kicad-cli that saves every drawn board without it."""
    held, foot = "00000000-0000-4000-8000-000000000031", "00000000-0000-4000-8000-000000000032"
    block = part("U7", "C", (20, 35)).replace('(layer "F.Cu") (at', f'(layer "F.Cu") (uuid "{foot}") (at', 1)
    group = f'(group "{name}" (uuid "00000000-0000-4000-8000-000000000033") (members "{held}" "{foot}"))'
    copper = track("C", (20, 35), (24, 35), more=f' (uuid "{held}")')
    pcb = written(tmp_path, JOINT, *A, block, copper, group)
    engine = StandIn(tmp_path, pcb)
    script = tmp_path / "bin" / "kicad-cli"
    script.parent.mkdir()
    lose = LOSES.format(held=held)
    (tmp_path / "bin" / "lose.py").write_text(lose, encoding="utf-8")
    real, helper = shlex.quote(KICAD_CLI), shlex.quote(str(tmp_path / "bin" / "lose.py"))
    script.write_text(f'#!/bin/sh\n{real} "$@"; rc=$?\npython3 {helper} "$@"\nexit $rc\n', encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("KICAD_CLI", str(script))
    return pcb, engine


def test_a_routed_block_that_lost_copper_keeps_the_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pcb, engine = lost_in_group("block:x", tmp_path, monkeypatch)
    assert "a routed block would not stay whole" in refused(pcb, engine).not_written


def test_what_a_group_of_the_users_lost_is_told_with_the_board_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcb, engine = lost_in_group("mine", tmp_path, monkeypatch)
    answer, data = run(pcb, engine)
    assert answer == "yes"
    assert [(one.name, one.left, one.tracks, one.vias, one.others) for one in data.groups_lost] == [
        ("mine", GroupLeft.WITH_MEMBERS, 1, 0, 0)
    ]


def test_a_project_that_is_no_utf_8_sets_nothing_as_for_a_move(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    pcb.with_suffix(".kicad_pro").write_bytes(b"\xff\xfe{")
    answer, data = run(pcb, StandIn(tmp_path, pcb))
    assert (answer, data.not_written) == ("yes", "")


def test_a_board_that_changed_during_the_run_is_not_written_with_force_either(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    body = """
    def draw(nets, number):
        BOARD.write_bytes(BOARD.read_bytes() + b"\\n")
        return [straight(net) for net in nets], []
    """
    before = pcb.read_bytes()
    answer, data = run(pcb, StandIn(tmp_path, pcb, body), force=True)
    assert answer == "no"
    assert data.write is not None
    assert not data.write.written
    assert data.not_written == data.write.reason != ""
    assert pcb.read_bytes() == before + b"\n"


def test_an_engine_that_dies_ends_the_run_with_its_last_words(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    before = pcb.read_bytes()
    with pytest.raises(ToolError, match="out of cells"):
        run(pcb, StandIn(tmp_path, pcb, "def draw(nets, number):\n    raise MemoryError('out of cells')"))
    assert pcb.read_bytes() == before


# --- the grounds, and how often a run draws


def test_a_ground_pad_the_pours_leave_apart_gets_a_way_in_the_next_drawing(tmp_path: Path) -> None:
    pcb = written(tmp_path, *FRONT_ONLY, part("U6", "GND", (45, 35)), *A, pour=False)
    engine = StandIn(tmp_path, pcb, RING)
    run(pcb, engine)
    # the nets by name: A, then GND in its two pieces; asked the same again the drawing would be the same
    assert [[groups for _, groups in drawing] for drawing in engine.drawings] == [[2], [2, 2]]
    assert engine.drawings[1][1][0] == 0.4  # the width of its class


@pytest.mark.parametrize("fits", [True, False])
def test_a_ground_way_is_as_wide_as_the_tracks_of_the_ground_stood_where_that_fits(tmp_path: Path, fits: bool) -> None:
    pcb = written(tmp_path, *FRONT_ONLY, part("U6", "GND", (45, 35)), *A, pour=False)
    engine = StandIn(tmp_path, pcb, RING if fits else RING + TOUCHES_WHEN_WIDE)
    redraw_board_tracks(pcb, settings=engine.settings, known=KnownOfBoard(stood=StoodWidths({"GND": 0.8})))
    assert [drawing[1][0] for drawing in engine.drawings if len(drawing) > 1] == ([0.8] if fits else [0.8, 0.4])


def test_a_ground_way_that_is_not_found_is_no_failure_by_itself(tmp_path: Path) -> None:
    """The second drawing joins B, which the first left open, but has no way for the ground: it is the better one."""
    pcb = written(tmp_path, *FRONT_ONLY, part("U6", "GND", (45, 35)), *A, *B, pour=False)
    body = """
    def draw(nets, number):
        (ax, ay), (bx, by) = groups(nets[0])
        ring = [(22, 17), (28, 17), (28, 23), (22, 23), (22, 17)]
        signal = way((0, [(ax, ay), (bx, by)]), (0, [(22, ay), (22, 17)]), (0, ring))
        return ([signal, way()] if len(nets) < 3 else [signal, straight(nets[1]), NONE]), []
    """
    data = refused(pcb, StandIn(tmp_path, pcb, body))
    assert (data.without_way, data.drawings, data.ground_ways) == ([], 2, ["GND"])
    assert data.not_written.startswith("the new tracks leave 1 unconnected items, the board had 0")


def test_a_pad_the_tracks_leave_too_few_spokes_gets_more_room_in_the_next_drawing(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, part("U5", "GND", (25, 20)), *A)
    body = """
    def calm_draw(grid, shapes, pads, nets, starts, options):
        with CALLS.open("a") as told:
            print(json.dumps([]), file=told)
        number = len(CALLS.read_text().splitlines())
        rooms = CALLS.with_name(f"shapes{number}.json")
        rooms.write_text(json.dumps(shapes))
        (ax, ay), (bx, by) = groups(nets[0])
        round_it = [(ax, ay), (24, ay), (24, 21), (26, 21), (26, ay), (bx, by)]
        return ([way((0, round_it)) if number == 1 else straight(nets[0])], [], 1, [])
    """
    answer, data = run(pcb, StandIn(tmp_path, pcb, body))
    assert (answer, data.drawings, data.roomy_pads, data.ground_ways) == ("yes", 2, ["U5.1"], [])
    first, second = (json.loads((tmp_path / f"shapes{n}.json").read_text(encoding="utf-8")) for n in (1, 2))
    changed = [(old, new) for old, new in zip(first, second, strict=True) if old != new]
    # off the pad by a spoke's width more, whichever net passes it
    assert [[round(new[at] - old[at], 6) for at in (3, 4, 5)] for old, new in changed] == [[0.0, 0.5, 0.5]]


#: An engine whose first drawing passes the pad in the middle too near on every side for a pour to come through.
WALL = """
def calm_draw(grid, shapes, pads, nets, starts, options):
    with CALLS.open("a") as told:
        print(json.dumps([]), file=told)
    number = len(CALLS.read_text().splitlines())
    CALLS.with_name(f"shapes{number}.json").write_text(json.dumps(shapes))
    (ax, ay), (bx, by) = groups(nets[0])
    low, high = 25 - 1.3, 25 + 1.3
    round_it = [(low, ay), (low, 18.7), (high, 18.7), (high, 21.3), (low, 21.3), (low, 18.7)]
    near = way((0, [(ax, ay), (bx, by)]), (0, round_it))
    return ([near if number == 1 else straight(nets[0]), *(NONE for net in nets[1:])], [], 1, [])
"""


@pytest.mark.parametrize("supply", ["", "A"], ids=["one class", "beside a net of a wide class"])
def test_a_pad_the_tracks_wall_in_from_a_one_sided_pour_gets_room_for_the_pour_to_pass(
    tmp_path: Path, supply: str
) -> None:
    """The first drawing passes the pad so near on every side that the pour does not reach it. A ground way alone
    would not do, a pour being judged without its tracks."""
    pcb = written(tmp_path, *FRONT_ONLY, part("U6", "GND", (45, 35)), *A, pour=False)
    if supply:
        with_supply_class(pcb, pattern=supply)
    answer, data = run(pcb, StandIn(tmp_path, pcb, WALL))
    assert (answer, data.drawings, data.roomy_pads, data.one_sided) == ("yes", 2, ["U5.1"], ["GND"])
    assert data.ground_ways == []  # the pour joins the pad then, and a way would be a ground track for nothing
    first, second = (json.loads((tmp_path / f"shapes{n}.json").read_text(encoding="utf-8")) for n in (1, 2))
    grown = {round(new[4] - old[4], 6) for old, new in zip(first, second, strict=False)} - {0.0}
    # the zone's relief gap, least width and clearance, less the 0.25 mm its own class keeps already
    assert grown == {0.5 + 0.25 + 0.5 - 0.25}


def test_a_pad_walled_in_between_pours_on_both_sides_is_asked_a_way_and_no_room(tmp_path: Path) -> None:
    both = (zone("GND", rect(0, 0, 50, 40)), part("U5", "GND", (25, 20)))
    pcb = written(tmp_path, *both, part("U6", "GND", (45, 35)), *A, pour=False)
    _, data = run(pcb, StandIn(tmp_path, pcb, WALL))
    assert (data.drawings, data.roomy_pads, data.one_sided) == (2, [], [])


def test_a_pad_the_pour_did_not_reach_before_asks_for_no_room(tmp_path: Path) -> None:
    """U6 stands beside the pour, a track of its own joins it: no drawing took the pour from it."""
    beside = (zone("GND", rect(0, 0, 40, 40), layers='"F.Cu"'), part("U5", "GND", (25, 20)))
    joined = track("GND", (45, 35), (35, 35))
    pcb = written(tmp_path, *beside, part("U6", "GND", (45, 35)), joined, *A, pour=False)
    _, data = run(pcb, StandIn(tmp_path, pcb))
    assert (data.drawings, data.roomy_pads, data.one_sided) == (1, [], ["GND"])


#: Six pads of the ground on the front; a ring round pad N in drawing N parts another one every time.
PADS = tuple(part(f"U{n}", "GND", (5 + 7 * n, 25)) for n in range(1, 7))
EVERY_TIME = """
def draw(nets, number):
    (ax, ay), (bx, by) = groups(nets[0])
    x = 5 + 7 * (number - {free})
    signal = [(0, [(ax, ay), (bx, by)])]
    if number > {free}:
        square = [(x - 2, 23), (x + 2, 23), (x + 2, 27), (x - 2, 27), (x - 2, 23)]
        signal += [(0, [(x - 2, ay), (x - 2, 23)]), (0, square)]
    others = [straight(net) if net[0] < 0.35 else NONE for net in nets[1:]]
    return [way(*signal), *(NONE for net in nets[1:])], [{touching}] if number == 1 and {free} else []
"""


@pytest.mark.parametrize(("free", "most"), [(0, 4), (1, MOST_DRAWINGS)], ids=["whole at once", "after a narrow one"])
def test_a_run_draws_at_most_three_times_more_for_its_grounds(tmp_path: Path, free: int, most: int) -> None:
    first = SUPPLY if free else A
    pcb = written(tmp_path, zone("GND", rect(0, 0, 50, 40), layers='"F.Cu"'), *PADS, *first, pour=False)
    engine = StandIn(tmp_path, pcb, EVERY_TIME.format(free=free, touching="(0, 0)"))
    data = refused(pcb, engine)
    assert data.drawings == len(engine.drawings) == most
    assert MOST_DRAWINGS == 5


def test_the_best_board_of_a_run_is_kept_and_not_the_last(tmp_path: Path) -> None:
    """The second drawing, with the ground way, leaves a signal open that the first one joined."""
    pcb = written(tmp_path, *FRONT_ONLY, part("U6", "GND", (45, 35)), *A, *B, pour=False)
    body = """
    def draw(nets, number):
        if len(nets) > 2:
            return [NONE, straight(nets[1]), NONE], []
        (ax, ay), (bx, by) = groups(nets[0])
        ring = [(22, 17), (28, 17), (28, 23), (22, 23), (22, 17)]
        return [way((0, [(ax, ay), (bx, by)]), (0, [(22, ay), (22, 17)]), (0, ring)), straight(nets[1])], []
    """
    data = refused(pcb, StandIn(tmp_path, pcb, body))
    assert (data.drawings, data.without_way, data.ground_ways) == (2, [], [])
    assert data.after is not None


def test_only_the_nets_named_are_drawn_and_every_ground_via_stays(tmp_path: Path) -> None:
    loose = [f'(via (at {x} 35) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))' for x in range(8, 40, 3)]
    ground = (part("U6", "GND", (45, 35)), track("GND", (45, 35), (45, 32)))
    pcb = written(tmp_path, JOINT, *A, *B, *loose, *ground)
    before = read_board(pcb.read_text(encoding="utf-8"))
    engine = StandIn(tmp_path, pcb)
    answer, data = run(pcb, engine, {"nets": ["B"]})
    after = read_board(pcb.read_text(encoding="utf-8"))
    assert (answer, data.nets, len(engine.drawings[0])) == ("yes", ["B"], 1)
    assert {one.position for one in after.vias} == {one.position for one in before.vias}
    assert len(tracks(pcb, "GND")) == 1
    assert len(tracks(pcb, "A")) == 3
    assert {(one.net, one.reason, one.tracks, one.vias) for one in data.kept} == {
        ("A", KeepReason.OTHER_NET, 3, 0),
        ("GND", KeepReason.OTHER_NET, 1, 11),
    }


def test_a_ground_via_too_near_a_hole_by_the_projects_rules_goes_from_its_pad(tmp_path: Path) -> None:
    """0.25 mm lies between the two holes; the project asks for 0.5."""
    plate = part_pad(25, 20, 6, 6, net="GND", more="thru_hole circle")
    near = '(via (at 26.9 20) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))'
    pcb = written(tmp_path, JOINT, *A, *B, plate, near)
    answer, data = run(pcb, StandIn(tmp_path, pcb))
    assert (answer, data.kept, data.removed.vias) == ("yes", [], 1)
    assert read_board(pcb.read_text(encoding="utf-8")).vias == ()


def test_locked_copper_keeps_its_width_and_is_named_with_it(tmp_path: Path) -> None:
    held = track("A", (10, 10), (15, 10), width=0.3, more=" (locked yes)")
    pcb = written(tmp_path, JOINT, *A[:2], held, track("A", (15, 10), (15, 14), (40, 14), (40, 10)))
    answer, data = run(pcb, StandIn(tmp_path, pcb), {"widths": {"A": 1.0}})
    assert answer == "yes"
    assert [(one.net, one.reason, one.widths) for one in data.kept] == [("A", KeepReason.LOCKED, [0.3])]
    assert sorted({one.width for one in tracks(pcb, "A")}) == [0.3, 1.0]


# --- what is refused before anything runs


def test_a_width_below_the_boards_least_is_refused_with_both(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A, rules={"min_track_width": 0.2})
    engine = StandIn(tmp_path, pcb)
    with pytest.raises(InputError, match=r"the width 0\.15 for A is below the board's least track width, 0\.2 mm"):
        run(pcb, engine, {"widths": {"A": 0.15}})
    assert engine.drawings == []


@pytest.mark.parametrize(
    "request_",
    [{"widths": {"A": width}} for width in (0, -1, 10.1, float("nan"), float("inf"))]
    + [{"via_price": price} for price in (-1, 1001, float("nan"), float("inf"))],
    ids=str,
)
def test_a_width_or_a_price_out_of_range_is_no_request(request_: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RedrawInput.model_validate(request_)


def test_a_net_the_board_does_not_have_is_refused(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    engine = StandIn(tmp_path, pcb)
    requests: tuple[dict[str, object], ...] = ({"nets": ["NOPE"]}, {"widths": {"NOPE": 1.0}})
    for request in requests:
        with pytest.raises(RedrawError, match="NOPE") as refusal:
            run(pcb, engine, request)
        assert refusal.value.reason is RedrawReason.UNKNOWN_NET


def test_the_via_price_reaches_the_engine(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    body = """
    _draw = calm_draw

    def calm_draw(grid, shapes, pads, nets, starts, options):
        CALLS.with_name("options.json").write_text(json.dumps(options))
        return _draw(grid, shapes, pads, nets, starts, options)
    """
    assert run(pcb, StandIn(tmp_path, pcb, body), {"via_price": 77.0})[0] == "yes"
    assert json.loads((tmp_path / "options.json").read_text(encoding="utf-8"))["via"] == 77.0


def test_a_router_built_without_the_engine_is_refused_with_the_reason(tmp_path: Path) -> None:
    pcb = written(tmp_path, JOINT, *A)
    settings = fake_build(tmp_path / "krt", left_out="hunk 2 does not fit")
    with pytest.raises(KrtBuildError, match=r"cannot draw a board's tracks anew: .*hunk 2 does not fit"):
        redraw_board_tracks(pcb, settings=settings)
