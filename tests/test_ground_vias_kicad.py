"""``board ground-vias`` against KiCad: which vias go, stay and come, and that the board stays as good as it was."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from kicad_fixtures import needs_kicad_cli
from mcp_helpers import ToolCall, mcp_session
from test_pcb_ground_lattice import BOARD, drawn, rect, zone
from test_pcb_ground_lattice import pad as part_pad
from test_pcb_ground_lattice_kicad import board_file
from test_pcb_screw_rings import hole_pad, screw, segment, via

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.operations.ground_vias import GroundViasData, GroundViasInput, place_ground_vias
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.board_groups import BoardGroup, board_groups, render_group
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.frame import child, xy
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import LatticeRules, lattice_points
from kicad_skill.domain.pcb.ground_vias import StayReason, ViaReason, old_ground_vias
from kicad_skill.domain.pcb.screw_rings import RING_PREFIX, RingReason, cleared_rings
from kicad_skill.domain.pcb.track_ways import FAR
from kicad_skill.domain.pcb.unrouted import without_routing
from kicad_skill.domain.placement import FootprintMove
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.geometry import ViaView
    from kicad_skill.domain.pcb.polygon import Point

pytestmark = needs_kicad_cli

XY = tuple[float, float]
IDS = {
    name: f"00000000-0000-4000-8000-0000000000{n:02}"
    for n, name in enumerate(("free", "lock", "heat", "end", "block"), 10)
}
NO_VIAS = "(tracks allowed) (vias not_allowed) (pads allowed) (copperpour allowed) (footprints allowed)"
#: Joins the pours of both sides whatever happens to the vias.
JOINT = part_pad(5, 20, 1.5, 1.5, net="GND", more="thru_hole circle")
COOLING = zone("GND", rect(34, 24, 40, 30), layers='"F.Cu"', priority=1).replace(
    "(zone ", '(zone (name "kicad_skill:cooling U1") ', 1
)


def cage(net: str, x: float, y: float, w: float, h: float) -> tuple[str, ...]:
    """A closed track round ``x``, ``y`` that cuts the pour of the front side off."""
    corners = rect(x - w, y - h, x + w, y + h)
    return tuple(segment(net, a, b, "") for a, b in zip(corners, corners[1:] + corners[:1], strict=True))


def drawn_plain(*items: str) -> str:
    """The board with the empty ids of :func:`cage` left out: KiCad gives such tracks one."""
    return drawn(*items).replace('(uuid "")', "")


def stays() -> tuple[str, ...]:
    """A free ground via, a locked one, one in a cooling zone, one a ground track ends on, one of a block."""
    return (
        via((11.3, 11.7), "GND", IDS["free"]),
        via((15.3, 11.7), "GND", IDS["lock"], "(locked yes)"),
        via((36.3, 26.7), "GND", IDS["heat"]),
        via((21.3, 11.7), "GND", IDS["end"]),
        segment("GND", (21.3, 11.7), (21.3, 14), "00000000-0000-4000-8000-000000000020"),
        COOLING,
        via((28.3, 11.7), "GND", IDS["block"]),
        render_group(BoardGroup("block:mcu", "00000000-0000-4000-8000-000000000021", (IDS["block"],))),
    )


def run(pcb: Path, **request: object) -> tuple[str, GroundViasData]:
    outcome = place_ground_vias(pcb, GroundViasInput.model_validate(request))
    assert isinstance(outcome.data, GroundViasData)
    return outcome.answer.value, outcome.data


def ground(pcb: Path) -> list[Point]:
    return [v.position for v in read_board(pcb.read_text(encoding="utf-8")).vias if v.net == "GND"]


def placed(data: GroundViasData) -> dict[ViaReason, int]:
    return {one.reason: one.vias for one in data.placed}


def spots(pcb: Path) -> set[XY]:
    return {(p.x, p.y) for p in ground(pcb)}


def test_loose_vias_go_the_needed_ones_stay_and_the_new_ones_give_kicad_nothing_to_say(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(screw("H1", (44, 34)), JOINT, *stays()))
    answer, data = run(pcb)
    assert (answer, data.not_written, data.write is not None) == ("yes", "", True)
    assert [(one.net, one.vias) for one in data.removed] == [("GND", 1)]
    assert {one.reason: one.vias for one in data.standing} == {
        StayReason.LOCKED: 1,
        StayReason.BLOCK: 1,
        StayReason.HEAT_ZONE: 1,
        StayReason.TRACK_END: 1,
    }
    text = pcb.read_text(encoding="utf-8")
    assert {name for name, uuid in IDS.items() if uuid in text} == {"lock", "heat", "end", "block"}
    assert placed(data)[ViaReason.RING] == 12
    assert [(ring.hole.part, ring.vias, ring.lost) for ring in data.rings] == [("H1", 12, 0)]
    assert placed(data)[ViaReason.EDGE] > 50
    assert placed(data)[ViaReason.GRID] > 100
    assert sum(placed(data).values()) + 4 == len(ground(pcb))
    assert (data.after.drc.errors, data.after.drc.unconnected, data.after.pour_splits) == (0, 0, {"GND": 0})
    assert drc(pcb, schematic_parity=False).of_type("hole_to_hole") == ()


def test_no_new_via_is_one_that_the_next_run_would_let_stand(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(screw("H1", (44, 34)), JOINT, *stays()))
    _, data = run(pcb)
    # a run takes the rings off before it looks at the vias
    old = old_ground_vias(cleared_rings(pcb.read_text(encoding="utf-8")).text, ("GND",))
    assert Counter(one.reason for one in old.stays) == {one.reason: one.vias for one in data.standing}
    lattice = sum(count for reason, count in placed(data).items() if reason is not ViaReason.RING)
    assert len(old.free) >= lattice


@pytest.mark.parametrize("request_", [{}, {"spacing": 12.0}], ids=["usual", "wide"])
def test_a_second_run_and_a_run_after_remove_find_the_same_places(tmp_path: Path, request_: dict[str, float]) -> None:
    text = drawn(screw("H1", (44, 34)), JOINT, segment("SIG", (8, 30), (30, 30), ""), *stays())
    pcb = board_file(tmp_path, text.replace('(uuid "")', ""))
    run(pcb, **request_)
    first, held = pcb.read_bytes(), spots(pcb)
    answer, again = run(pcb, **request_)
    assert (answer, again.write, again.not_written) == ("yes", None, "every ground via stands where it belongs already")
    assert pcb.read_bytes() == first
    answer, bare = run(pcb, remove=True)
    assert (answer, bare.placed, bare.rings) == ("yes", [], [])
    assert len(ground(pcb)) == 4
    run(pcb, **request_)
    assert spots(pcb) == held


def test_a_screw_hole_moved_onto_the_lattice_clears_it_and_gets_its_ring_there(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(JOINT, screw("H1", (44, 34))))
    run(pcb)
    new = (20.0, 15.0)
    done = move_board_footprint(pcb, move=FootprintMove("H1", to=new), force=True)
    assert [one.what for one in done.skipped][:1] == ["group kicad_skill:ring H1"]
    assert "of net GND" in done.skipped[1].what
    answer, data = run(pcb)
    assert (answer, data.standing, [ring.vias for ring in data.rings]) == ("yes", [], [12])
    assert min(math.dist(new, at) for at in spots(pcb)) == pytest.approx(3.2 / 2 + 1.1, abs=0.01)
    assert (data.after.drc.errors, data.after.hole_to_hole) == (0, 0)
    assert run(pcb)[1].write is None, "a second run changes nothing"


def test_a_via_in_a_ground_pad_goes_where_the_project_wants_the_two_holes_further_apart(tmp_path: Path) -> None:
    """0.25 mm lies between the holes; the project asks for 0.5."""
    plate = part_pad(20, 15, 6, 6, net="GND", more="thru_hole circle")
    pcb = board_file(tmp_path, drawn(JOINT, plate, via((21.9, 15), "GND", IDS["free"])))
    _, data = run(pcb)
    assert (data.standing, [(one.net, one.vias) for one in data.removed]) == ([], [("GND", 1)])
    assert (21.9, 15) not in spots(pcb)


def test_a_via_moved_by_hand_goes_back_though_it_kept_its_id(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(JOINT, screw("H1", (44, 34))))
    run(pcb, spacing=8.0)
    held, text = spots(pcb), pcb.read_text(encoding="utf-8")
    x, y = next((x, y) for x, y in sorted(held) if 10 < x < 30 and 10 < y < 30)
    assert text.count(f"(at {x:g} {y:g})") == 1
    pcb.write_text(text.replace(f"(at {x:g} {y:g})", f"(at {x + 0.5:g} {y:g})"), encoding="utf-8")
    answer, data = run(pcb, spacing=8.0)
    assert (answer, data.not_written, spots(pcb)) == ("yes", "", held)


def test_a_ring_asked_for_by_name_stays_on_the_next_run_and_goes_with_no_rings(tmp_path: Path) -> None:
    small = screw("H1", (44, 34), hole_pad(drill="2.2", size=2.2))
    pcb = board_file(tmp_path, drawn(JOINT, small))
    _, plain = run(pcb, spacing=8.0)
    assert ([one.part for one in plain.other_holes], plain.rings) == (["H1"], [])
    _, asked = run(pcb, spacing=8.0, holes=("H1",))
    assert ([ring.hole.part for ring in asked.rings], asked.other_holes) == (["H1"], [])
    held = spots(pcb)
    answer, again = run(pcb, spacing=8.0)
    assert (answer, [ring.hole.part for ring in again.rings]) == ("yes", ["H1"])
    assert (again.other_holes, again.write) == ([], None)
    assert spots(pcb) == held
    assert run(pcb, spacing=8.0, rings=False)[1].rings == []
    _, bare = run(pcb, spacing=8.0)
    assert ([one.part for one in bare.other_holes], bare.rings) == (["H1"], []), "no ring is left to go by"


def test_a_ring_group_of_a_part_that_is_gone_is_no_name_that_was_asked_for(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(JOINT, screw("H1", (44, 34)), screw("H2", (8, 8))))
    run(pcb, spacing=8.0)
    text = pcb.read_text(encoding="utf-8")
    part = next(
        item for item in spans(text).items if item.head == "footprint" and '"H2"' in text[item.start : item.end]
    )
    pcb.write_text(text[: part.start] + text[part.end :], encoding="utf-8")
    answer, data = run(pcb, spacing=8.0)
    assert (answer, [ring.hole.part for ring in data.rings]) == ("yes", ["H1"])


def test_a_ring_changed_by_hand_is_drawn_again_though_it_kept_its_id(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(JOINT, screw("H1", (44, 34))))
    run(pcb, spacing=8.0)
    text = pcb.read_text(encoding="utf-8")
    circle = re.search(r"\(gr_circle\s+\(center 44 34\)\s+\(end ([-0-9.]+) ([-0-9.]+)\)", text)
    assert circle is not None
    smaller = circle[0].replace(f"(end {circle[1]} {circle[2]})", "(end 45 34)")
    pcb.write_text(text.replace(circle[0], smaller, 1), encoding="utf-8")
    answer, data = run(pcb, spacing=8.0)
    assert (answer, data.not_written) == ("yes", "")
    assert circle[0] in pcb.read_text(encoding="utf-8")


def test_a_piece_of_the_pour_no_place_of_the_lattice_reaches_is_joined_again(tmp_path: Path) -> None:
    inside = (24.5, 19.0)
    text = drawn_plain(
        JOINT,
        *cage("SIG", *inside, 1.0, 1.4),
        part_pad(24.5, 18.35, 0.5, 0.5, net="GND"),
        via((24.5, 19.4), "GND", IDS["free"]),
    )
    # near and solid, so that the small piece has copper round its pad and its via
    rules = "(connect_pads yes (clearance 0.2)) (min_thickness 0.2)"
    close = f"{rules} (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3))"
    pcb = board_file(tmp_path, text.replace("(fill yes)", close))
    _, data = run(pcb)
    assert (data.before.drc.unconnected, data.after.drc.unconnected) == (0, 0)
    assert placed(data)[ViaReason.JOIN] == 1
    (joint,) = [at for at in ground(pcb) if math.dist((at.x, at.y), inside) < 1]
    held = spots(pcb)
    assert run(pcb)[1].write is None
    _, bare = run(pcb, remove=True)
    assert (placed(bare), bare.after.drc.unconnected) == ({ViaReason.JOIN: 1}, 0)
    assert (joint.x, joint.y) in spots(pcb)
    run(pcb)
    assert spots(pcb) == held


# --- far points of signal tracks


def test_a_far_point_with_room_gets_a_via_and_one_without_is_named(tmp_path: Path) -> None:
    walled = zone("", rect(28, 4, 48, 24), keepout=NO_VIAS)
    text = drawn_plain(JOINT, segment("A", (10, 30), (30, 30), ""), segment("B", (36, 14), (40, 14), ""), walled)
    pcb = board_file(tmp_path, text)
    answer, data = run(pcb, spacing=12.0)
    assert answer == "yes"
    assert placed(data).get(ViaReason.TRACK, 0) >= 1
    assert data.way_after is not None
    assert (data.way_after.net, data.way_after.far_mm, data.way_after.far_from) == ("B", 4.0, FAR)
    assert 36 < data.way_after.x < 40
    assert data.way_after.worst > FAR
    assert data.after.drc.errors == 0


def test_a_via_beside_a_track_brings_a_piece_of_the_pour_back_that_nothing_joined(tmp_path: Path) -> None:
    middle, half = (28.0, 20.0), 2.6
    text = drawn_plain(JOINT, *cage("WALL", *middle, half, half), segment("A", (27.6, 20), (28.4, 20), ""))

    def inside(places: list[Point]) -> list[Point]:
        return [at for at in places if max(abs(at.x - middle[0]), abs(at.y - middle[1])) < half]

    lattice = lattice_points(read_board(text), ("GND",), LatticeRules(step=12.0), ())
    assert inside([place.at for place in lattice]) == [], "KiCad leaves the front without copper there"
    pcb = board_file(tmp_path, text)
    _, data = run(pcb, spacing=12.0)
    assert inside(ground(pcb))
    assert (data.dropped, data.after.drc.errors) == ([], 0)
    assert data.way_after is not None
    assert (data.way_after.worst <= FAR, data.way_after.far_mm) == (True, 0.0)


def test_a_project_that_is_no_utf_8_sets_nothing_as_for_a_move(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(JOINT))
    pcb.with_suffix(".kicad_pro").write_bytes(b"\xff\xfe{")
    answer, data = run(pcb, spacing=8.0)
    assert (answer, bool(data.placed)) == ("yes", True)


# --- what is not written


def test_a_board_that_would_get_worse_is_left_as_it_is_and_says_why(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(JOINT))
    rule = "(version 1)\n(rule big_drill (constraint hole_size (min 0.4mm)) (condition \"A.Type == 'Via'\"))\n"
    pcb.with_suffix(".kicad_dru").write_text(rule, encoding="utf-8")
    before = pcb.read_bytes()
    answer, data = run(pcb)
    assert (answer, data.write) == ("no", None)
    assert data.not_written.startswith("the new vias leave ")
    assert re.search(r"\d+ drill_out_of_range errors, the board had 0", data.not_written)
    assert len(data.new_errors) == data.after.drc.errors > 0
    assert pcb.read_bytes() == before


def test_vias_that_break_a_rule_as_often_as_the_old_ones_are_written_and_named(tmp_path: Path) -> None:
    loose = [via((x + 0.3, y + 0.7), "GND", "") for x in range(12, 40, 2) for y in range(8, 32, 2)]
    pcb = board_file(tmp_path, drawn_plain(JOINT, *loose))
    rule = "(version 1)\n(rule big_drill (constraint hole_size (min 0.4mm)) (condition \"A.Type == 'Via'\"))\n"
    pcb.with_suffix(".kicad_dru").write_text(rule, encoding="utf-8")
    answer, data = run(pcb, spacing=12.0)
    assert (answer, data.not_written) == ("yes", "")
    assert data.before.drc.errors > data.after.drc.errors > 0
    assert len(data.new_errors) == data.after.drc.errors
    assert all("[GND]" in one and "drill_out_of_range" in one for one in data.new_errors)


def test_a_board_kicad_would_save_without_a_blocks_via_is_not_written_and_the_report_stays(tmp_path: Path) -> None:
    # KiCad gives an item whose id is no UUID a new one, and the group then lists it no longer
    group = render_group(BoardGroup("block:mcu", "00000000-0000-4000-8000-000000000021", ("not-a-uuid",)))
    pcb = board_file(tmp_path, drawn(JOINT, via((28.3, 11.7), "GND", "not-a-uuid"), group))
    before = pcb.read_bytes()
    answer, data = run(pcb, spacing=8.0)
    assert (answer, data.write, pcb.read_bytes()) == ("no", None, before)
    assert data.not_written.startswith("a routed block would not stay whole: block mcu: ")
    assert data.placed


def test_two_grounds_each_get_their_vias_and_the_notes_name_the_joint_at_the_screws(tmp_path: Path) -> None:
    left, right = rect(0, 0, 25, 40), rect(25, 0, 50, 40)
    text = drawn(
        zone("GND", left),
        zone("GNDA", right),
        JOINT,
        part_pad(45, 20, 1.5, 1.5, net="GNDA", more="thru_hole circle"),
        screw("H1", (8, 8)),
        screw("H2", (42, 8)),
        pour=False,
    )
    pcb = board_file(tmp_path, text)
    _, data = run(pcb)
    assert data.grounds == ["GND", "GNDA"]
    assert {(one.net, one.reason) for one in data.placed} >= {("GND", ViaReason.RING), ("GNDA", ViaReason.RING)}
    assert any("a metal case" in note for note in data.notes)
    assert any("holes per square metre" in note for note in data.notes) is (data.holes_per_m2 > 150_000)
    _, only = run(board_file(tmp_path, text), nets=("GNDA",), rings=False)
    assert {one.net for one in only.placed} == {"GNDA"}


# --- one ground out of several


def two_grounds(tmp_path: Path, *more: str) -> Path:
    """GND poured on the left with H1, GNDA on the right with H2, both rings drawn by a run for every ground."""
    text = drawn(
        zone("GND", rect(0, 0, 25, 40)),
        zone("GNDA", rect(25, 0, 50, 40)),
        JOINT,
        part_pad(45, 20, 1.5, 1.5, net="GNDA", more="thru_hole circle"),
        screw("H1", (8, 8)),
        screw("H2", (42, 8)),
        *more,
        pour=False,
    )
    pcb = board_file(tmp_path, text)
    _, data = run(pcb)
    assert {ring.net for ring in data.rings} == {"GND", "GNDA"}
    return pcb


def from_h1(one: ViaView) -> float:
    return math.dist((8, 8), (one.position.x, one.position.y))


def opening(text: str) -> float:
    """How far the opening of the mask round H1 reaches."""
    circles = (item for item in spans(text).items if item.is_list and item.head == "gr_circle")
    ends = ([xy(child(item, name)) or (0.0, 0.0) for name in ("center", "end")] for item in circles)
    return max(math.dist(centre, end) for centre, end in ends if centre == (8, 8))


def ring_text(pcb: Path, ref: str) -> set[str]:
    """The group of the ring of ``ref`` and each of its items, as the file has them."""
    text = pcb.read_text(encoding="utf-8")
    (group,) = [one for one in board_groups(text) if one.name == f"{RING_PREFIX}{ref}"]
    ids = {group.uuid, *group.members}
    items = [item for item in spans(text).items if item.is_list and item_id(item) in ids]
    assert len(items) == len(ids) == 12 + 2 + 1 + 1
    # the filling is KiCad's, and a keep-out has none
    return {text[item.start : item.end] for item in items}


@pytest.mark.parametrize("asked", [{}, {"remove": True}, {"rings": False}], ids=["rings", "remove", "no rings"])
def test_the_ring_of_a_ground_nobody_asked_for_stays_byte_for_byte(tmp_path: Path, asked: dict[str, bool]) -> None:
    pcb = two_grounds(tmp_path)
    ring, vias = ring_text(pcb, "H1"), ground(pcb)
    before = Counter(via.net for via in read_board(pcb.read_text(encoding="utf-8")).vias)
    # another spacing, so the run has something to write
    answer, data = run(pcb, nets=("GNDA",), **asked, **({} if "remove" in asked else {"spacing": 4}))
    assert (answer, data.not_written) == ("yes", "")
    assert ring_text(pcb, "H1") == ring
    assert ground(pcb) == vias
    assert [(one.net, one.vias) for one in data.removed] == [("GNDA", before["GNDA"])]
    holes = [(one.hole.part, one.reason, one.cause) for one in data.rings_left_out]
    assert holes == ([] if asked else [("H1", RingReason.OTHER_GROUND, "ring on GND at 8, 8")])
    assert [ring.hole.part for ring in data.rings] == ([] if asked else ["H2"])
    assert any("the rings on GND stay as they are" in note for note in data.notes) is bool(asked)
    assert any("a metal case" in note for note in data.notes) is (not asked)


def test_a_ring_on_a_net_without_a_pour_stays_when_another_is_asked_for_and_goes_when_all_are(tmp_path: Path) -> None:
    """The user deleted the pour of GND; the ring at H1 has its vias still."""
    pcb = two_grounds(tmp_path)
    text = pcb.read_text(encoding="utf-8")
    pours = zip((item for item in spans(text).items if item.head == "zone"), read_board(text).zones, strict=True)
    ((start, end),) = [(item.start, item.end) for item, area in pours if area.net == "GND"]
    pcb.write_text(text[:start] + text[end:], encoding="utf-8")
    vias = ground(pcb)
    _, data = run(pcb, nets=("GNDA",), spacing=4)
    assert ground(pcb) == vias
    assert [one.cause for one in data.rings_left_out] == ["ring on GND at 8, 8"]
    _, data = run(pcb, spacing=5)
    assert data.grounds == ["GNDA"]
    assert {one.net: one.vias for one in data.removed}["GND"] == len(vias) - len(ground(pcb)) == 12
    assert [(one.hole.part, one.reason) for one in data.rings_left_out] == [("H1", RingReason.OFF_POUR)]


def test_no_new_via_comes_into_the_ring_of_another_ground_whose_keep_out_is_gone(tmp_path: Path) -> None:
    """Of GND the user left the ring alone, without its keep-out, and poured the other ground round it."""
    pcb = two_grounds(tmp_path)
    text = pcb.read_text(encoding="utf-8")
    board, items = read_board(text), spans(text).items
    zones = zip((item for item in items if item.head == "zone"), board.zones, strict=True)
    vias = zip((item for item in items if item.head == "via"), board.vias, strict=True)
    gone = [item for item, area in zones if area.net == "GND" or area.is_keepout]
    gone += [item for item, one in vias if one.net == "GND" and from_h1(one) > 3]
    for item in sorted(gone, key=lambda item: item.start, reverse=True):
        text = text[: item.start] + text[item.end :]
    pcb.write_text(text.rstrip().removesuffix(")") + zone("GNDA", rect(0, 0, 25, 40)) + ")", encoding="utf-8")
    ring = ground(pcb)
    answer, _ = run(pcb, nets=("GNDA",), spacing=2)
    laid = [one for one in read_board(pcb.read_text(encoding="utf-8")).vias if one.net == "GNDA"]
    assert (answer, len(ring), ground(pcb)) == ("yes", 12, ring)
    assert opening(text) < min(from_h1(one) - one.size / 2 for one in laid) < opening(text) + 0.1


def test_a_hole_in_the_pour_of_a_ground_nobody_asked_for_is_told_as_that_grounds(tmp_path: Path) -> None:
    """It has no ring yet, and "off-pour" would be untrue: a pour is round it, of another ground."""
    text = drawn(zone("GND", rect(0, 0, 25, 40)), zone("GNDA", rect(25, 0, 50, 40)), screw("H1", (8, 8)), pour=False)
    _, data = run(board_file(tmp_path, text), nets=("GNDA",))
    told = [(one.hole.part, one.reason, one.cause) for one in data.rings_left_out]
    assert told == [("H1", RingReason.OTHER_GROUND, "pour on GND at 8, 8")]


def test_the_shell_of_a_ring_without_its_vias_is_drawn_again_for_the_ground_poured_there(tmp_path: Path) -> None:
    """What a board with its routing taken off hands over, every ground named: no ring is left out."""
    pcb = two_grounds(tmp_path)
    text = pcb.read_text(encoding="utf-8")
    bare = without_routing(text, ()).text
    assert not read_board(bare).vias
    pcb.write_text(bare, encoding="utf-8")
    _, data = run(pcb, nets=("GND", "GNDA"))
    assert [(ring.hole.part, ring.net, ring.vias) for ring in data.rings] == [("H1", "GND", 12), ("H2", "GNDA", 12)]
    assert data.rings_left_out == []


def test_the_shell_of_a_ring_without_its_vias_stays_for_the_ground_poured_there_when_another_is_asked_for(
    tmp_path: Path,
) -> None:
    pcb = two_grounds(tmp_path)
    bare = without_routing(pcb.read_text(encoding="utf-8"), ()).text
    pcb.write_text(bare, encoding="utf-8")
    _, data = run(pcb, nets=("GNDA",))
    assert [(one.hole.part, one.cause) for one in data.rings_left_out] == [("H1", "ring on GND at 8, 8")]
    assert opening(pcb.read_text(encoding="utf-8")) == opening(bare)


def test_a_larger_minimum_via_is_used_and_told(tmp_path: Path) -> None:
    pcb = board_file(tmp_path, drawn(JOINT, outline=BOARD))
    project = pcb.with_suffix(".kicad_pro")
    raised = project.read_text(encoding="utf-8").replace('"rules": {', '"rules": {"min_via_diameter": 0.8, ', 1)
    project.write_text(raised, encoding="utf-8")
    _, data = run(pcb, spacing=5.0)
    assert (data.via, data.after.drc.errors) == ("0.8/0.3", 0)
    assert any("the smallest the board's rules allow" in note for note in data.notes)


# --- the CLI and the MCP tool


def test_the_cli_and_the_mcp_tool_give_the_same_data(tmp_path: Path) -> None:
    text = drawn(screw("H1", (44, 34)), JOINT, *stays())
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    first, second = board_file(tmp_path / "a", text), board_file(tmp_path / "b", text)
    options = ["--net", "GND", "--spacing", "4", "--via", "0.7/0.3", "--hole", "H1"]
    result = CliRunner().invoke(cli, ["board", "ground-vias", str(first), *options, "--json"], obj=build_testing)
    assert result.exit_code == 0, result.output
    request = {"nets": ["GND"], "spacing": 4, "via": "0.7/0.3", "holes": ["H1"]}
    call = ToolCall("board_ground_vias", {"board": str(second), "request": request})
    _, (reply,) = mcp_session([call], errlog=tmp_path / "server.log")
    assert not reply.is_error, reply.text
    said, told = json.loads(result.stdout), reply.envelope
    for envelope in (said, told):
        assert (envelope["ok"], envelope["command"], envelope["answer"]) == (True, "board ground-vias", "yes")
        assert (envelope["data"]["via"], len(envelope["data"]["rings"])) == ("0.7/0.3", 1)
        for own in ("board", "seconds", "write", "next_step"):
            envelope["data"].pop(own, None)
    assert said == told
    assert spots(first) == spots(second)
