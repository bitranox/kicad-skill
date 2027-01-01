"""Reading KiCad's answer to "is each ground's copper one piece without its tracks": item names and gap kinds."""

from __future__ import annotations

from kicad_skill.domain.check.report import ReportItem, Severity, Violation
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.pour_check import (
    CopperItem,
    CopperKind,
    copper_items,
    dangling_vias,
    outside_pads,
    pad_uuids,
    pour_gaps,
)

BOARD = """(kicad_pcb (version 20260206)
	(footprint "R" (layer "F.Cu") (at 10 10) (uuid "f1")
		(property "Reference" "R1" (at 0 0 0) (layer "F.SilkS"))
		(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "GND") (uuid "p1"))
		(pad "2" smd rect (at 5 0) (size 1 1) (layers "F.Cu") (net "A") (uuid "p2")))
	(footprint "R" (layer "F.Cu") (at 40 10) (uuid "f2")
		(property "Reference" "R2" (at 0 0 0) (layer "F.SilkS"))
		(pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu") (net "GND") (uuid "p3")))
	(via (at 25 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") (uuid "v1"))
	(via (at 25 20) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A") (uuid "v2"))
	(zone (net "GND") (net_name "GND") (layer "F.Cu") (uuid "z1") (name "pour GND")
		(polygon (pts (xy 5 5) (xy 15 5) (xy 15 15) (xy 5 15))))
)"""


def _item(uuid: str, x: float = 0, y: float = 0) -> ReportItem:
    return ReportItem.model_validate({"uuid": uuid, "description": "localised text", "pos": {"x": x, "y": y}})


def _pair(first: str, second: str) -> Violation:
    return Violation(type="unconnected_items", severity=Severity.ERROR, items=(_item(first), _item(second)))


def test_each_uuid_names_its_zone_pad_or_via_and_its_net() -> None:
    items = copper_items(BOARD)
    assert items["z1"] == CopperItem(CopperKind.ZONE, "pour GND", "GND")
    assert items["p1"] == CopperItem(CopperKind.PAD, "R1.1", "GND")
    assert items["p3"] == CopperItem(CopperKind.PAD, "R2.1", "GND")
    assert items["v2"] == CopperItem(CopperKind.VIA, "", "A")
    assert "f1" not in items


def test_a_kicad_9_zone_names_its_net_through_the_net_table() -> None:
    old = BOARD.replace("(version 20260206)", '(version 20241229) (net 0 "") (net 1 "GND")')
    old = old.replace('(zone (net "GND") (net_name "GND")', '(zone (net 1) (net_name "GND")')
    assert copper_items(old)["z1"].net == "GND"


def test_a_pad_outside_every_pour_outline_of_its_net_is_listed() -> None:
    assert outside_pads(read_board(BOARD), "GND") == frozenset({"R2.1"})
    assert outside_pads(read_board(BOARD), "A") == frozenset({"R1.2"})


def test_a_pad_under_a_pour_of_its_net_on_the_other_layer_is_outside() -> None:
    back = BOARD.replace(
        "\t(via (at 25 10)",
        '\t(footprint "R" (layer "B.Cu") (at 12 12) (uuid "f3")\n'
        '\t\t(property "Reference" "R3" (at 0 0 0) (layer "B.SilkS"))\n'
        '\t\t(pad "1" smd rect (at 0 0) (size 1 1) (layers "B.Cu") (net "GND") (uuid "p5")))\n'
        "\t(via (at 25 10)",
        1,
    )
    assert outside_pads(read_board(back), "GND") == frozenset({"R2.1", "R3.1"})


def test_a_dangling_via_of_a_checked_net_is_taken_and_one_of_another_net_is_not() -> None:
    items = copper_items(BOARD)
    report = [
        Violation(type="via_dangling", severity=Severity.WARNING, items=(_item("v1"),)),
        Violation(type="via_dangling", severity=Severity.WARNING, items=(_item("v2"),)),
        Violation(type="track_dangling", severity=Severity.WARNING, items=(_item("p1"),)),
    ]
    assert dangling_vias(report, items, {"GND"}) == frozenset({"v1"})


def test_the_gaps_on_the_checked_nets_name_their_ends() -> None:
    gaps = pour_gaps(
        [_pair("z1", "p3"), _pair("z1", "v1"), _pair("p2", "v2"), _pair("zz", "p1")], copper_items(BOARD), {"GND"}
    )
    assert [(g.net, [e.name for e in g.ends]) for g in gaps] == [
        ("GND", ["pour GND", "R2.1"]),
        ("GND", ["pour GND", ""]),
        ("GND", ["", "R1.1"]),
    ]
    assert [e.kind for e in gaps[1].ends] == [CopperKind.ZONE, CopperKind.VIA]
    assert gaps[2].ends[0].kind is CopperKind.OTHER  # a UUID the board does not hold


def test_pads_are_found_by_name_on_their_net_every_pad_of_a_repeated_number_included() -> None:
    twice = BOARD.replace(
        '(uuid "p3")))',
        '(uuid "p3"))\n\t\t(pad "1" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net "GND") (uuid "p4")))',
    )
    items = copper_items(twice)
    assert pad_uuids(items, "GND", {"R2.1"}) == frozenset({"p3", "p4"})
    assert pad_uuids(items, "A", {"R2.1"}) == frozenset()


def test_an_items_net_is_the_name_kicad_shows() -> None:
    board = (
        '(kicad_pcb (via (net "PWR{slash}GND") (uuid "v")) (segment (net "PWR{slash}GND") (uuid "s"))'
        ' (zone (net "PWR{slash}GND") (name "z") (uuid "z"))'
        ' (footprint "x" (property "Reference" "R1") (pad "1" smd rect (net "PWR{slash}GND") (uuid "p"))))'
    )
    assert {uuid: item.net for uuid, item in copper_items(board).items()} == dict.fromkeys("vszp", "PWR/GND")
