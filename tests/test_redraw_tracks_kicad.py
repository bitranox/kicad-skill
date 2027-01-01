"""``board redraw-tracks`` with the real engine and the real KiCad, on small boards with two pours."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import needs_kicad_cli
from krt_fixtures import cargo_missing
from redraw_fixtures import part, track, with_supply_class, written
from test_pcb_ground_lattice import rect, zone
from test_pcb_screw_rings import screw

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.pour_check import check_pours
from kicad_skill.adapters.operations.redraw_tracks import RedrawData, RedrawInput, redraw_board_tracks
from kicad_skill.domain.pcb.board_groups import board_groups
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.redraw_keep import KeepReason

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.geometry import BoardGeometry, ViaView

pytestmark = [
    *needs_kicad_cli,
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

LOCKED = " (locked yes)"
JOINT = part("J9", "GND", (5, 20), size=(1.6, 1.6), plated=True)
#: A pad of the ground in a closed locked track: the pour of the front does not reach it.
CAGED = (
    part("U5", "GND", (25, 20)),
    track("SIG", (22, 17), (28, 17), (28, 23), (22, 23), (22, 17), more=LOCKED),
)
#: A routed block: a part, its track and the group that holds both.
HELD, FOOT = "00000000-0000-4000-8000-000000000031", "00000000-0000-4000-8000-000000000032"
BLOCK = (
    part("U7", "C", (20, 34)).replace('(layer "F.Cu") (at', f'(layer "F.Cu") (uuid "{FOOT}") (at', 1),
    track("C", (20, 34), (24, 34), more=f' (uuid "{HELD}")'),
    f'(group "block:x" (uuid "00000000-0000-4000-8000-000000000033") (members "{HELD}" "{FOOT}"))',
)
#: Two signals and a supply net, each routed with a detour; a piece of A is locked and narrower than the rest.
NETS = (
    part("R1", "A", (10, 10)),
    part("R2", "A", (40, 10)),
    track("A", (10, 10), (13, 10), width=0.3, more=LOCKED),
    track("A", (13, 10), (13, 14), (40, 14), (40, 10)),
    part("R3", "B", (10, 30)),
    part("R4", "B", (40, 30)),
    track("B", (10, 30), (10, 26), (40, 26), (40, 30)),
    part("U1", "+5V", (10, 5), supply=True),
    part("U2", "+5V", (40, 5), supply=True),
    track("+5V", (10, 5), (10, 7), (40, 7), (40, 5)),
)


def lattice(step: float) -> list[str]:
    """Ground vias in a square lattice over the board, none within 1.5 mm of the parts and tracks above."""
    found: list[str] = []
    for i in range(int(48 / step)):
        for j in range(int(38 / step)):
            x, y = round(2 + i * step, 3), round(2 + j * step, 3)
            in_a_row = any(abs(y - row) < 1.6 for row in (5, 7, 10, 14, 26, 30, 34)) and 8 < x < 42
            in_a_column = any(abs(x - column) < 1.6 for column in (10, 13, 40)) and 3 < y < 32
            taken = in_a_row or in_a_column or math.dist((x, y), (25, 20)) < 6.5 or math.dist((x, y), (44, 34)) < 5
            if not taken and math.dist((x, y), (5, 20)) > 2.5:
                found.append(f'(via (at {x} {y}) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "GND"))')
    return found


def run(pcb: Path, krt: KrtSettings, **request: object) -> tuple[str, RedrawData]:
    outcome = redraw_board_tracks(pcb, RedrawInput.model_validate(request), settings=krt, force=True)
    assert isinstance(outcome.data, RedrawData)
    return outcome.answer.value, outcome.data


def board(pcb: Path) -> BoardGeometry:
    return read_board(pcb.read_text(encoding="utf-8"))


def copper(pcb: Path) -> set[tuple[object, ...]]:
    """Every track and via of the board, whichever end of a track is written first."""
    now = board(pcb)
    tracks: set[tuple[object, ...]] = {
        (one.net, one.layer, one.width, frozenset((one.start, one.end))) for one in now.tracks
    }
    return tracks | {(one.net, one.position, one.size, one.drill) for one in now.vias}


def ground_vias(pcb: Path) -> list[ViaView]:
    return [one for one in board(pcb).vias if one.net == "GND"]


def test_a_board_with_two_pours_is_drawn_anew_and_keeps_what_the_user_fixed(tmp_path: Path, krt: KrtSettings) -> None:
    pcb = written(tmp_path, JOINT, *CAGED, *BLOCK, *NETS, *lattice(3.0), screw("H1", (44.0, 34.0)))
    was = board(pcb)
    answer, data = run(pcb, krt)
    now = board(pcb)
    assert (answer, data.not_written, data.drawings) == ("yes", "", 1)
    assert data.after is not None
    assert (data.after.state.drc.errors, data.after.state.drc.unconnected) == (0, 0)
    assert drc(pcb, schematic_parity=False).errors == 0
    assert check_pours(pcb).answer.value == "yes"

    kept = {(one.net, one.reason, one.tracks, tuple(one.widths)) for one in data.kept}
    assert kept == {
        ("A", KeepReason.LOCKED, 1, (0.3,)),
        ("SIG", KeepReason.LOCKED, 4, (0.4,)),
        ("C", KeepReason.BLOCK, 1, (0.4,)),
    }
    for net in ("SIG", "C"):
        assert {one for one in now.tracks if one.net == net} == {one for one in was.tracks if one.net == net}
    assert [group.name for group in board_groups(pcb.read_text(encoding="utf-8"))] == ["block:x"]

    # the caged pad is joined through a via of its own, and the lattice stands as far apart as it did
    assert data.ground_ways == []
    assert data.ground_lattice == pytest.approx(3.0 * math.sqrt(2), abs=0.01)
    assert {(one.size, one.drill) for one in ground_vias(pcb)} == {(0.8, 0.4)}
    assert any(max(abs(one.position.x - 25), abs(one.position.y - 20)) < 3 for one in ground_vias(pcb))
    assert "gr_circle" not in pcb.read_text(encoding="utf-8")

    (supply,) = [one for one in data.widths if one.net == "+5V"]
    assert (supply.wanted, supply.reached, supply.necks) == (0.6, 0.6, [])
    assert data.after.length < data.before.length
    assert data.after.signal_vias == 0

    first = copper(pcb)
    answer, again = run(pcb, krt)
    assert (answer, again.widths) == ("yes", data.widths)
    assert copper(pcb) == first


def edge_rows(count: int) -> list[str]:
    """Ground vias in two rows along the long edges, ``count`` in all: no lattice."""
    places = [(2 + 3 * k, y) for y in (1, 39) for k in range(16)]
    return [f'(via (at {x} {y}) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net "GND"))' for x, y in places[:count]]


@pytest.mark.parametrize(("count", "named"), [(32, True), (9, False)], ids=["two rows", "a few vias"])
def test_ground_vias_that_are_no_lattice_are_named_when_most_do_not_come_back(
    tmp_path: Path, krt: KrtSettings, count: int, named: bool
) -> None:
    pcb = written(tmp_path, JOINT, *CAGED, *NETS, *edge_rows(count))
    outcome = redraw_board_tracks(pcb, settings=krt, force=True)
    assert isinstance(outcome.data, RedrawData)
    assert (outcome.answer.value, outcome.data.ground_lattice) == ("yes", None)
    now = len(ground_vias(pcb))
    assert now < count / 2
    told = [(one.what, one.reason) for one in outcome.skipped]
    reason = (
        f"{now} laid for {count} taken away: only a lattice that is recognised is laid again (data.ground_lattice); "
        "board ground-vias --spacing MM lays one"
    )
    assert told == ([("ground vias of GND", reason)] if named else [])


def test_a_ground_poured_on_one_side_keeps_its_vias_and_gets_a_way_to_the_pad_it_leaves_apart(
    tmp_path: Path, krt: KrtSettings
) -> None:
    ground = zone("GND", rect(0, 0, 50, 40), layers='"F.Cu"')
    pcb = written(tmp_path, ground, JOINT, *CAGED, *NETS, *lattice(3.0), pour=False)
    vias = {one.position for one in ground_vias(pcb)}
    answer, data = run(pcb, krt)
    assert (answer, data.one_sided, data.ground_ways, data.ground_vias) == ("yes", ["GND"], ["GND"], [])
    assert data.after is not None
    assert (data.before.state.drc.unconnected > 0, data.after.state.drc.unconnected) == (True, 0)
    assert vias < {one.position for one in ground_vias(pcb)}
    assert {one.width for one in board(pcb).tracks if one.net == "GND"} == {0.4}


def test_only_the_net_named_is_drawn_and_every_other_track_and_via_stays(tmp_path: Path, krt: KrtSettings) -> None:
    pcb = written(tmp_path, JOINT, *NETS, *lattice(3.0))
    before = copper(pcb)
    answer, data = run(pcb, krt, nets=["B"])
    after = copper(pcb)
    assert (answer, data.nets, data.ground_vias) == ("yes", ["B"], [])
    assert {one for one in after if one[0] != "B"} == {one for one in before if one[0] != "B"}
    assert {one for one in after if one[0] == "B"} != {one for one in before if one[0] == "B"}


#: A signal whose pad is the middle one of a row with 0.3 mm between the pads, as at an IC of a fine pitch.
FINE = (
    *(part(f"U9{i}", net, (25, 18 + i), size=(1.5, 0.7)) for i, net in enumerate(("P", "F", "Q"))),
    part("R9", "F", (40, 22)),
)


def test_a_supply_net_with_a_wide_clearance_does_not_keep_a_signal_off_its_fine_pads(
    tmp_path: Path, krt: KrtSettings
) -> None:
    pcb = written(tmp_path, *NETS, *FINE)
    with_supply_class(pcb, pattern="+5V")
    was = pcb.read_text(encoding="utf-8")
    answer, data = run(pcb, krt)
    assert (answer, data.not_written, data.without_way) == ("yes", "", [])
    assert set(data.nets) == {"A", "B", "F", "+5V"}
    # KiCad holds the supply net to its 0.6 mm and every other to 0.25 mm
    assert drc(pcb, schematic_parity=False).errors == 0

    pcb.write_text(was, encoding="utf-8")
    with_supply_class(pcb, pattern="F")
    answer, data = run(pcb, krt, nets=("F",))
    assert (answer, data.without_way) == ("no", ["F"])
    assert "F (it keeps 0.6 mm (the net class Supply); pad U91.1 lies in pad U90.1 (P))" in data.not_written
    assert pcb.read_text(encoding="utf-8") == was
