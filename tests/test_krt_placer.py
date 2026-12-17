"""The decap limits the placer chain writes into KRT's emitted intent file: the pin limit, the caps it leaves
out, and the bulk caps held near their pins."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from role_fixtures import WALLS, board, cap, ic, netlist_file, pad, part

from kicad_skill.adapters.krt.placer import (
    HoleKeepout,
    NearPin,
    PlacedSeed,
    PlacerOptions,
    ReservedArea,
    edge_floor_project,
    hold_near,
    keep_off_holes,
    limit_decaps,
    reserve_areas,
    step_finished,
)
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.place_auto import (
    PlaceRequest,
    cool_seed,
    locked_around,
    net_tie_ties,
    placed_only_seed,
    placer_options,
    power_chain_ties,
    unrouted_seed,
    with_ground_outlines,
)
from kicad_skill.domain.pcb.cooling import COOLING_PRIORITY
from kicad_skill.domain.pcb.floorplan import NET_TIE_HOLD, POWER_CHAIN_HOLD
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint_support import (
    BULK_DECOUPLING_WARNING,
    DECOUPLING_WARNING,
    HOLE_KEEPOUT,
    PAD_EDGE_DISTANCE,
)
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.thermal_window import CoolResult
from kicad_skill.domain.pcb.zones import TRACED_POUR_PRIORITY
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from pathlib import Path


def test_the_limit_is_added_beside_the_intents_own_keys(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({"version": 8, "decaps": {"exempt": ["C9"]}, "keepouts": []}), encoding="utf-8")
    limit_decaps(intent, 4.5)
    assert json.loads(intent.read_text(encoding="utf-8")) == {
        "version": 8,
        "decaps": {"exempt": ["C9"], "max_pin_distance_mm": 4.5},
        "keepouts": [],
    }


def test_an_intent_without_decaps_gets_them(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text("{}", encoding="utf-8")
    limit_decaps(intent, 5.0)
    assert json.loads(intent.read_text(encoding="utf-8")) == {"decaps": {"max_pin_distance_mm": 5.0}}


@pytest.mark.parametrize("text", ["[]", '{"decaps": [1]}'])
def test_an_intent_of_another_shape_is_refused(tmp_path: Path, text: str) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"intent\.json"):
        limit_decaps(intent, 5.0)


def test_the_default_limit_is_rule_elevens_warning_distance() -> None:
    assert PlacerOptions(fixed=()).decap_pin_mm == DECOUPLING_WARNING


def test_exempt_caps_are_added_after_the_ones_the_intent_names_without_repeats(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({"decaps": {"exempt": ["C9", "C1"]}}), encoding="utf-8")
    limit_decaps(intent, 5.0, exempt=("C1", "C3"))
    assert json.loads(intent.read_text(encoding="utf-8"))["decaps"] == {
        "exempt": ["C9", "C1", "C3"],
        "max_pin_distance_mm": 5.0,
    }


def test_no_exempt_caps_leave_the_intents_exempt_key_out(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text("{}", encoding="utf-8")
    limit_decaps(intent, 5.0, exempt=())
    assert "exempt" not in json.loads(intent.read_text(encoding="utf-8"))["decaps"]


def test_the_placer_exempts_exactly_the_bulk_caps_so_each_pin_needs_a_small_one() -> None:
    geo = read_board(
        board(ic("U1", 20, 20), cap("C1", 15, 20, "100n"), cap("C2", 25, 20, "47u"), cap("C3", 10, 20, "10u"))
    )
    options = placer_options(
        PlaceRequest(order=OrderRequest(), seeds="0-3", jobs=2), ("H1",), board=geo, roles=derive_roles(geo)
    )
    assert (options.decap_exempt, options.fixed, options.seeds, options.jobs) == (("C2", "C3"), ("H1",), "0-3", 2)
    assert options.near == (
        NearPin("C2", "1", "U1", "8", BULK_DECOUPLING_WARNING),
        NearPin("C3", "1", "U1", "8", BULK_DECOUPLING_WARNING),
    )


def test_each_bulk_cap_becomes_a_pad_edge_claim_to_the_pin_it_serves(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({"version": 8}), encoding="utf-8")
    hold_near(intent, [NearPin("C3", "1", "U1", "3", 12.0)])
    assert json.loads(intent.read_text(encoding="utf-8")) == {
        "version": 8,
        "proximity": [
            {"ref": "C3", "near": "U1", "max_mm": 12.0, "basis": "pad_edge", "pads": {"C3": ["1"], "U1": ["3"]}}
        ],
    }


def test_a_pair_the_intent_already_claims_is_not_claimed_twice(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    own = {"ref": "C3", "near": "U1", "max_mm": 3.0}
    intent.write_text(json.dumps({"proximity": [own]}), encoding="utf-8")
    hold_near(intent, [NearPin("C3", "1", "U1", "3", 12.0), NearPin("C1", "1", "U1", "1", 12.0)])
    rows = json.loads(intent.read_text(encoding="utf-8"))["proximity"]
    assert [(r["ref"], r["near"], r["max_mm"]) for r in rows] == [("C3", "U1", 3.0), ("C1", "U1", 12.0)]


@pytest.mark.parametrize("text", ["[]", '{"proximity": {}}'])
def test_an_intent_whose_proximity_is_no_list_is_refused(tmp_path: Path, text: str) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"intent\.json"):
        hold_near(intent, [NearPin("C3", "1", "U1", "3", 12.0)])


def test_a_reserved_area_becomes_a_keep_out_only_its_allowed_parts_may_stand_in(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    own = {"name": "mounting", "circle": [3, 3, 2]}
    intent.write_text(json.dumps({"version": 8, "keepouts": [own]}), encoding="utf-8")
    reserve_areas(intent, [ReservedArea("ground reach J5.6", (70.0, 9.0, 73.0, 12.5), allow=("J5",))])
    assert json.loads(intent.read_text(encoding="utf-8")) == {
        "version": 8,
        "keepouts": [own, {"name": "ground reach J5.6", "rect": [70.0, 9.0, 73.0, 12.5], "allow": ["J5"]}],
    }


@pytest.mark.parametrize("text", ["[]", '{"keepouts": {}}'])
def test_an_intent_whose_keepouts_is_no_list_is_refused(tmp_path: Path, text: str) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"intent\.json"):
        reserve_areas(intent, [ReservedArea("r", (0.0, 0.0, 1.0, 1.0))])


@pytest.mark.parametrize("box", [(1.0, 0.0, 1.0, 1.0), (0.0, 2.0, 1.0, 1.0)])
def test_a_reserved_area_with_no_room_is_refused(box: tuple[float, float, float, float]) -> None:
    with pytest.raises(ValueError, match="reserved area"):
        ReservedArea("r", box)


_TIE = "NetTie:NetTie-2_SMD_Pad0.5mm"


def _tie(ref: str = "NT1", *, sheet: str = "", fp_id: str = _TIE) -> str:
    """A net tie with its GNDA pad first, so the pad held at the pin is not merely the first one."""
    return part(ref, 30, 30, pad("1", -0.5, 0, "GNDA"), pad("2", 0.5, 0, "GND"), fp_id=fp_id, sheet=sheet)


def _mcu(sheet: str = "") -> str:
    return part("U1", 20, 20, pad("8", -1.5, 0, "+5V"), pad("4", 1.5, 0, "GND"), sheet=sheet)


def test_a_net_tie_is_held_with_its_pad_on_the_pins_net_at_the_ic_ground_pin() -> None:
    geo = read_board(board(_mcu(), _tie()))
    assert net_tie_ties(geo, derive_roles(geo)) == (NearPin("NT1", "2", "U1", "4", NET_TIE_HOLD),)


def test_a_fixed_net_tie_a_tie_in_another_block_and_a_two_ground_part_that_is_no_tie_get_no_claim() -> None:
    geo = read_board(board(_mcu(), _tie()))
    assert net_tie_ties(geo, derive_roles(geo), fixed=("NT1",)) == ()
    apart = read_board(board(_mcu(sheet="mcu"), _tie(sheet="power")))
    assert net_tie_ties(apart, derive_roles(apart)) == ()
    plain = read_board(board(_mcu(), _tie(fp_id="Lib:R")))
    assert net_tie_ties(plain, derive_roles(plain)) == ()


def test_the_placer_holds_net_ties_after_the_bulk_caps() -> None:
    geo = read_board(board(_mcu(), cap("C2", 25, 20, "47u"), _tie()))
    options = placer_options(PlaceRequest(order=OrderRequest()), (), board=geo, roles=derive_roles(geo))
    assert [(claim.ref, claim.max_mm) for claim in options.near] == [
        ("C2", BULK_DECOUPLING_WARNING),
        ("NT1", NET_TIE_HOLD),
    ]


def _entry(*, bulk: bool = False) -> tuple[str, GivenRoles]:
    """J1 -> F1 -> D1 -> (C1 bulk) -> U1: a series chain, each part on the net the one before it hands on.

    Every part's chain pad is its SECOND pad, so a claim naming the first pad picked it by position, not by net.
    """
    items = [
        part("J1", 5, 35, pad("2", 1, 0, "GND"), pad("1", -1, 0, "VIN_RAW"), fp_id="TerminalBlock:TB_1x02"),
        part("F1", 10, 30, pad("2", 1, 0, "VIN_F"), pad("1", -1, 0, "VIN_RAW")),
        part("D1", 15, 30, pad("2", 1, 0, "VIN"), pad("1", -1, 0, "VIN_F")),
        part(
            "U1", 30, 20, pad("3", 1, 0, "+5V"), pad("1", -1, 0, "VIN", "power_in"), pad("2", 0, 1, "GND", "power_in")
        ),
    ]
    chain = ("J1", "F1", "D1", "U1")
    if bulk:
        items.append(cap("C1", 22, 25, "47u", supply="VIN"))
        chain = ("J1", "F1", "D1", "C1", "U1")
    return board(*items), GivenRoles(power_entry=chain)


def test_each_power_entry_part_is_held_at_the_part_before_it_on_the_net_they_share() -> None:
    """Rule 16: the chain runs in netlist order from the input connector, each part next to the one before it."""
    text, given = _entry()
    geo = read_board(text)
    assert power_chain_ties(geo, derive_roles(geo, given=given)) == (
        NearPin("D1", "1", "F1", "2", POWER_CHAIN_HOLD),
        NearPin("F1", "1", "J1", "1", POWER_CHAIN_HOLD),
        NearPin("U1", "1", "D1", "2", POWER_CHAIN_HOLD),
    )


def test_a_bulk_cap_in_the_chain_keeps_its_own_claim_and_the_part_after_it_holds_to_the_part_before_it() -> None:
    """A chain claim between a bulk electrolytic and the hot regulator would pull them together (rule 18); the cap is
    held by rule 13's claim to its pin instead, and the regulator to the last chain part before the cap."""
    text, given = _entry(bulk=True)
    geo = read_board(text)
    ties = power_chain_ties(geo, derive_roles(geo, given=given))
    assert [(tie.ref, tie.near) for tie in ties] == [("D1", "F1"), ("F1", "J1"), ("U1", "D1")]


def test_a_fixed_chain_part_gets_no_claim_but_still_holds_the_next_one() -> None:
    text, given = _entry()
    geo = read_board(text)
    ties = power_chain_ties(geo, derive_roles(geo, given=given), fixed=("J1", "F1"))
    assert [(tie.ref, tie.near) for tie in ties] == [("D1", "F1"), ("U1", "D1")]


def test_chain_neighbours_that_share_no_net_but_ground_get_no_claim() -> None:
    geo = read_board(
        board(
            part("J1", 5, 35, pad("1", -1, 0, "A"), pad("2", 1, 0, "GND"), fp_id="TerminalBlock:TB_1x02"),
            part("F1", 10, 30, pad("1", -1, 0, "B"), pad("2", 1, 0, "GND")),
        )
    )
    assert power_chain_ties(geo, derive_roles(geo, given=GivenRoles(power_entry=("J1", "F1")))) == ()


def test_the_placer_holds_the_power_entry_chain_after_the_net_ties() -> None:
    text, given = _entry(bulk=True)
    geo = read_board(text)
    options = placer_options(PlaceRequest(order=OrderRequest()), (), board=geo, roles=derive_roles(geo, given=given))
    assert [(claim.ref, claim.max_mm) for claim in options.near] == [
        ("C1", BULK_DECOUPLING_WARNING),
        ("D1", POWER_CHAIN_HOLD),
        ("F1", POWER_CHAIN_HOLD),
        ("U1", POWER_CHAIN_HOLD),
    ]


@pytest.mark.parametrize(
    ("tool", "returncode", "finished"),
    [
        ("place_simple.py", 0, True),
        ("place_simple.py", 4, True),
        ("place_simple.py", 2, False),
        ("check_groups.py", 4, False),
        ("check_floorplan.py", 0, True),
    ],
)
def test_only_the_placers_exit_4_lets_the_chain_go_on(tool: str, returncode: int, *, finished: bool) -> None:
    assert step_finished(tool, returncode) is finished


def test_a_seed_reads_krts_floorplan_grade_and_none_when_krt_could_not_grade_it(tmp_path: Path) -> None:
    """KRT's report shape (place_simple.py): a count and the rules, or ``errors: null`` with a reason."""
    board = tmp_path / "s3.kicad_pcb"
    graded = PlacedSeed(3, board, {"floorplan": {"errors": 4, "rules": ["decap_pin_distance", "proximity"]}})
    assert (graded.floorplan_errors, graded.floorplan_rules) == (4, ("decap_pin_distance", "proximity"))
    clean = PlacedSeed(3, board, {"floorplan": {"errors": 0, "rules": []}})
    assert (clean.floorplan_errors, clean.floorplan_rules) == (0, ())
    ungraded = PlacedSeed(3, board, {"floorplan": {"errors": None, "reason": "no intent"}})
    assert (ungraded.floorplan_errors, ungraded.floorplan_rules) == (None, ())
    assert PlacedSeed(3, board, {}).floorplan_errors is None


def test_a_seed_names_the_parts_its_report_lists_as_illegal_and_none_without_a_list(tmp_path: Path) -> None:
    board = tmp_path / "s10.kicad_pcb"
    assert PlacedSeed(10, board, {"illegal": ["U1", "RV1"]}).illegal == ("U1", "RV1")
    assert PlacedSeed(10, board, {"illegal": []}).illegal == ()
    assert PlacedSeed(10, board, {}).illegal == ()
    assert PlacedSeed(10, board, {"illegal": "U1"}).illegal == ()


def test_a_seed_with_illegal_parts_is_recorded_unrouted_and_a_legal_one_goes_on_to_routing(tmp_path: Path) -> None:
    board = tmp_path / "s10.kicad_pcb"
    record = unrouted_seed(PlacedSeed(10, board, {"illegal": ["U1"]}))
    assert record is not None
    assert (record.seed, record.illegal, record.unconnected, record.drc_errors) == (10, ["U1"], None, None)
    assert unrouted_seed(PlacedSeed(3, board, {"illegal": []})) is None


def test_a_seed_record_left_unrouted_holds_no_measure_only_routing_makes(tmp_path: Path) -> None:
    """A zero would read as a routed result (no track, no via, nothing left out of a pour): absent is null."""
    record = unrouted_seed(PlacedSeed(10, tmp_path / "s10.kicad_pcb", {"illegal": ["U1"]}))
    assert record is not None
    assert (record.track_mm, record.signal_vias, record.cost) == (None, None, None)
    assert (record.outside_pour, record.pour_strips, record.pour_split, record.key) == (None, None, None, None)
    dumped = record.model_dump(mode="json")
    assert (dumped["track_mm"], dumped["cost"], dumped["pour_strips"]) == (None, None, None)


def test_a_seed_record_left_unrouted_names_no_part_moved_into_its_window(tmp_path: Path) -> None:
    record = unrouted_seed(PlacedSeed(10, tmp_path / "s10.kicad_pcb", {"illegal": ["U1"]}))
    assert record is not None
    assert (record.moved_to_window, record.outside_window) == ([], [])


def test_each_seed_has_its_electrolytics_moved_out_of_a_hot_parts_way_before_routing() -> None:
    elec = "Capacitor_SMD:CP_Elec_6.3x7.7"
    text = board(ic("U1", 25, 20), cap("C1", 30, 20, "47u", fp_id=elec, flip=True))
    hot = PlaceRequest(order=OrderRequest(given=GivenRoles(heat_sources=frozenset({"U1"}))))
    cooled = cool_seed(text, hot, fixed=())
    assert cooled.moved == ("C1",)
    assert cooled.text != text
    assert cool_seed(text, hot, fixed=("C1",)).text == text


def test_a_seed_pass_ignores_the_movable_parts_so_a_packed_seed_still_gets_its_window() -> None:
    elec = "Capacitor_SMD:CP_Elec_6.3x7.7"
    text = board(ic("U1", 25, 20), cap("C1", 31, 20, "47u", fp_id=elec, flip=True), *WALLS)
    hot = PlaceRequest(order=OrderRequest(given=GivenRoles(heat_sources=frozenset({"U1"}))))
    assert cool_seed(text, hot, fixed=()).moved == ("C1",)  # the walls move in the second placement
    assert cool_seed(text, hot, fixed=("W1", "W2", "W3", "W4")).stuck == ("C1",)  # fixed walls block it


def test_the_second_placement_locks_the_heat_parts_every_electrolytic_and_the_fixed_parts() -> None:
    elec = "Capacitor_SMD:CP_Elec_6.3x7.7"
    text = board(
        ic("U1", 25, 20),
        cap("C1", 30, 20, "47u", fp_id=elec, flip=True),
        cap("C3", 45, 35, "47u", fp_id=elec, flip=True),
        cap("C2", 25, 24, "100n", flip=True),
        part("J1", 3, 3),
    )
    geo = read_board(text)
    roles = derive_roles(geo, given=GivenRoles(heat_sources=frozenset({"U1"})))
    assert locked_around(geo, roles, fixed=("J1",)) == ("C1", "C3", "J1", "U1")


def _gnda(ref: str, x: float, y: float) -> str:
    return part(ref, x, y, pad("1", -1, 0, f"{ref}_IN"), pad("2", 1, 0, "GNDA"))


def _gndd(ref: str, x: float, y: float) -> str:
    return part(ref, x, y, pad("1", -1, 0, f"{ref}_IN"), pad("2", 1, 0, "GNDD"))


def _gnda_zones(text: str) -> list[tuple[tuple[str, ...], int]]:
    return [(zone.layers, len(zone.polygons)) for zone in read_board(text).zones if zone.net == "GNDA"]


def test_a_seeds_traced_ground_is_poured_in_one_piece_joined_by_a_strip() -> None:
    text = board(_gnda("R1", 10, 20), _gnda("R2", 40, 20), _gndd("R3", 25, 5))
    poured, summary = with_ground_outlines(text, ("GNDA",), frozenset({"GNDA", "GNDD"}))
    assert _gnda_zones(poured) == [(("F.Cu",), 1), (("B.Cu",), 1)]
    assert (summary.joined, summary.left_out, summary.split) == (1, (), False)


def test_a_traced_pour_lies_above_the_rest_pour_and_below_the_cooling_zones() -> None:
    # At equal priority the copper where the two grounds' pours meet went to one or the other by zone id, so the
    # fill changed with each regenerated set of ids (pwm SMD: about 4 mm2 between GNDA and GNDD).
    text = board(_gnda("R1", 10, 20), _gnda("R2", 40, 20), _gndd("R3", 25, 5))
    poured, _ = with_ground_outlines(text, ("GNDA",), frozenset({"GNDA", "GNDD"}))
    zones = [line for line in poured.splitlines() if '"kicad_skill:place GNDA"' in line]
    assert len(zones) == 2
    assert all(f"(priority {TRACED_POUR_PRIORITY})" in zone for zone in zones)
    assert 0 < TRACED_POUR_PRIORITY < COOLING_PRIORITY


def test_a_place_only_seed_carries_its_traced_pour_and_the_key_judge_moves_reports_for_it_as_written() -> None:
    signal = part("R4", 30, 30, pad("1", 0, 0, "R1_IN"))
    text = board(_gnda("R1", 10, 20), _gnda("R2", 40, 20), _gndd("R3", 25, 5), signal)
    placed = CoolResult(text, ("R1",), ("R2",))
    record, written = placed_only_seed(
        4, placed, traced=("GNDA",), grounds=frozenset({"GNDA", "GNDD"}), order=OrderRequest()
    )
    poured = written.decode("utf-8")
    assert _gnda_zones(poured) == [(("F.Cu",), 1), (("B.Cu",), 1)], "the outline route all pours through"
    assert (record.outside_pour, record.pour_strips, record.pour_split) == ([], 1, False)
    geo = read_board(poured)
    assert record.key is not None
    assert record.key == PlacementKeyData.of(placement_key(geo, roles=derive_roles(geo)))
    assert record.key.airwire_mm > 0, "the premise: a key with something in it"
    assert (record.seed, record.unconnected, record.drc_errors) == (4, None, None)
    assert (record.track_mm, record.signal_vias, record.cost) == (None, None, None)
    assert (record.moved_to_window, record.outside_window, record.illegal, record.ground_repairs) == (
        ["R1"],
        ["R2"],
        [],
        [],
    )


def test_a_place_only_seed_is_keyed_with_the_callers_roles() -> None:
    """U1 named a heat part puts the electrolytic beside it in the key, as board judge-moves would count it."""
    text = board(ic("U1", 25, 20), cap("C1", 30, 20, "47u", fp_id="Capacitor_SMD:CP_Elec_6.3x7.7", flip=True))
    placed = CoolResult(text, (), ())
    given = GivenRoles(heat_sources=frozenset({"U1"}))
    plain, _ = placed_only_seed(0, placed, traced=(), grounds=frozenset({"GND"}), order=OrderRequest())
    hot, written = placed_only_seed(0, placed, traced=(), grounds=frozenset({"GND"}), order=OrderRequest(given=given))
    assert written.decode("utf-8") == text, "no ground traced, nothing added"
    assert plain.key is not None and hot.key is not None
    assert hot.key.lint_warnings == plain.key.lint_warnings + 1


def test_a_place_only_seed_is_keyed_with_the_netlists_blocks(tmp_path: Path) -> None:
    """The netlist puts R1 and R4 in one block across the board: its warnings are in the key, as in judge-moves'."""
    text = board(*(part(ref, x, 5, pad("1", 0, 0, f"{ref}_IN")) for ref, x in (("R1", 5), ("R2", 15), ("R4", 45))))
    net = netlist_file(tmp_path / "b.net", {"R1": "far", "R4": "far", "R2": "near"})
    netlist = parse_netlist(net.read_text(encoding="utf-8"))
    record, written = placed_only_seed(
        0, CoolResult(text, (), ()), traced=(), grounds=frozenset(), order=OrderRequest(netlist=netlist)
    )
    geo = read_board(written.decode("utf-8"))
    assert record.key is not None
    assert record.key == PlacementKeyData.of(placement_key(geo, roles=derive_roles(geo, netlist=netlist)))
    assert record.key.lint_warnings > placement_key(geo, roles=derive_roles(geo)).lint_warnings == 0


def test_a_part_no_strip_may_join_is_left_outside_the_pour_and_reported() -> None:
    # a strip from the top pair down to R3 would wall R4 off from R5
    parts = (_gnda("R1", 20, 2), _gnda("R2", 25, 2), _gnda("R3", 25, 38), _gndd("R4", 5, 20), _gndd("R5", 45, 20))
    poured, summary = with_ground_outlines(board(*parts), ("GNDA",), frozenset({"GNDA", "GNDD"}))
    assert (summary.joined, summary.left_out) == (0, ("R3",))
    zones = [zone for zone in read_board(poured).zones if zone.net == "GNDA"]
    assert len(zones) == 2
    assert not any(polygon.contains(Point(26, 38)) for zone in zones for polygon in zone.polygons)


def _edge_rule(text: str) -> object:
    return json.loads(text)["board"]["design_settings"]["rules"]["min_copper_edge_clearance"]


@pytest.mark.parametrize(("declared", "held"), [(0.3, PAD_EDGE_DISTANCE), (0, PAD_EDGE_DISTANCE), (3.0, 3.0)])
def test_the_placers_project_holds_pads_at_least_rule_22s_distance_off_the_edge(declared: float, held: float) -> None:
    project = {
        "board": {"design_settings": {"rules": {"min_copper_edge_clearance": declared, "min_clearance": 0.2}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]},
    }
    raised = json.loads(edge_floor_project(json.dumps(project), PAD_EDGE_DISTANCE))
    assert _edge_rule(json.dumps(raised)) == held
    raised["board"]["design_settings"]["rules"]["min_copper_edge_clearance"] = declared
    assert raised == project, "nothing but the edge rule changes"


def test_a_project_without_the_rule_gains_it_and_keeps_the_rest() -> None:
    project = {"board": {"layers": 2}, "meta": {"version": 3}}
    raised = json.loads(edge_floor_project(json.dumps(project), PAD_EDGE_DISTANCE))
    assert raised == {
        "board": {"layers": 2, "design_settings": {"rules": {"min_copper_edge_clearance": PAD_EDGE_DISTANCE}}},
        "meta": {"version": 3},
    }


def test_a_board_without_a_project_gets_one_holding_only_the_edge_rule() -> None:
    assert json.loads(edge_floor_project(None, PAD_EDGE_DISTANCE)) == {
        "board": {"design_settings": {"rules": {"min_copper_edge_clearance": PAD_EDGE_DISTANCE}}}
    }


@pytest.mark.parametrize("text", ["[]", '{"board": []}', '{"board": {"design_settings": {"rules": 3}}}'])
def test_a_project_of_another_shape_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="kicad_pro"):
        edge_floor_project(text, PAD_EDGE_DISTANCE)


_DRILLED = '(pad "1" thru_hole circle (at 1 0) (size 6 6) (drill 3.2) (layers "*.Cu") (net "GND"))'


def test_the_placer_keeps_every_part_off_each_mounting_holes_keep_out() -> None:
    geo = read_board(board(part("H1", 5, 5), part("H2", 40, 30, _DRILLED), cap("C1", 20, 20, "100n")))
    options = placer_options(PlaceRequest(order=OrderRequest()), ("H1", "H2"), board=geo, roles=derive_roles(geo))
    # a hole with no drilled pad is its footprint's origin; a drilled one is its drill
    assert options.holes == (HoleKeepout("H1", (5.0, 5.0), HOLE_KEEPOUT), HoleKeepout("H2", (41.0, 30.0), HOLE_KEEPOUT))


def test_a_board_without_mounting_holes_keeps_no_part_off_anything() -> None:
    geo = read_board(board(cap("C1", 20, 20, "100n")))
    assert placer_options(PlaceRequest(order=OrderRequest()), (), board=geo, roles=derive_roles(geo)).holes == ()


def test_each_hole_keep_out_becomes_a_circle_only_its_own_hole_may_stand_in(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    own = {"name": "fence", "rect": [0, 0, 1, 1]}
    intent.write_text(json.dumps({"version": 8, "keepouts": [own]}), encoding="utf-8")
    keep_off_holes(intent, [HoleKeepout("H1", (5.0, 6.0), 4.5)])
    assert json.loads(intent.read_text(encoding="utf-8")) == {
        "version": 8,
        "keepouts": [own, {"name": "H1 screw and tool (rule 23)", "circle": [5.0, 6.0, 4.5], "allow": ["H1"]}],
    }


@pytest.mark.parametrize("text", ["[]", '{"keepouts": {}}'])
def test_an_intent_whose_keepouts_is_no_list_takes_no_hole(tmp_path: Path, text: str) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"intent\.json"):
        keep_off_holes(intent, [HoleKeepout("H1", (5.0, 6.0), 4.5)])
