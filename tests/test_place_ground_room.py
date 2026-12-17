"""The repair of a seed whose routing leaves a ground pad cut off: turns first, then room, then a narrow track.

By default the first clean turn stands; with :attr:`RepairSearch.ALL` every repair is tried and the best kept, and
either way each seed records every repair it tried, so the methods can be compared across boards.

The router and the re-placement are stand-ins that hand back scripted results and record what they were asked;
finding the cut-off pad (:func:`cut_off_pads`), the room beside it and the parts held stay the real code.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from role_fixtures import board, filled, pad, part, via

from kicad_skill.adapters.krt.placer import PlacedSeed
from kicad_skill.adapters.operations.board_score import MoveScore, PlacementKeyData
from kicad_skill.adapters.operations.place_auto import (
    TURNS,
    PlaceRequest,
    PlaceSeedData,
    RepairMethod,
    RepairSearch,
    Turn,
    ground_room,
    judged_seeds,
    seed_rank,
    turned_board,
)
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import decoupling_of
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.thermal_window import CoolResult
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from kicad_skill.domain.pcb.ground_reach import ReachArea

#: J1's GND pad at a corner of its courtyard, on a front pour piece nothing joins to the rest.
J1 = part("J1", 32, 10, pad("1", -1.5, -0.5, "GND"), pad("2", 1.5, 0.5, "SIG"))
ROUTED = board(
    filled("F.Cu", (0, 0, 20, 20), (25, 0, 40, 20)), filled("B.Cu", (0, 0, 20, 20)), via(5, 10, "GND"), J1
).encode()
PLACED = CoolResult(board(J1), (), ())
#: The same J1 with a supply pin and C1 decoupling it: a turn of J1 takes C1 along.
J1_SUPPLIED = part(
    "J1", 32, 10, pad("1", -1.5, -0.5, "GND"), pad("2", 1.5, 0.5, "SIG"), pad("3", 0, 0.5, "VCC", "power_in")
)
C1 = part("C1", 32, 14, pad("1", -0.5, 0, "VCC"), pad("2", 0.5, 0, "GND"), value="100n")
PLACED_WITH_CAP = CoolResult(board(J1_SUPPLIED, C1), (), ())
ROOMY = CoolResult(board(J1) + " ", (), ())

Result = tuple[PlaceSeedData, bytes | None]


def _seed(
    unconnected: int,
    errors: int = 0,
    *,
    cost: float = 100.0,
    necked: tuple[str, ...] = (),
    outside: tuple[str, ...] = (),
    split: bool = False,
    floorplan: int | None = 0,
) -> PlaceSeedData:
    return PlaceSeedData(
        seed=1,
        unconnected=unconnected,
        drc_errors=errors,
        track_mm=cost,
        signal_vias=0,
        cost=cost,
        seconds=0.0,
        outside_pour=list(outside),
        pour_strips=0,
        pour_split=split,
        illegal=[],
        moved_to_window=[],
        outside_window=[],
        ground_turned="",
        ground_reserved=[],
        ground_necked=list(necked),
        ground_repairs=[],
        krt_floorplan_errors=floorplan,
    )


@dataclass
class _Router:
    first: Result
    turns: dict[tuple[str, int], Result | None] = field(default_factory=dict[tuple[str, int], Result | None])
    necked: Result = (_seed(1), b"necked")
    grounds: frozenset[str] = frozenset({"GND"})
    turned_asked: list[tuple[str, int]] = field(default_factory=list[tuple[str, int]])
    turns_given: list[Turn] = field(default_factory=list[Turn])
    routed_asked: list[tuple[CoolResult, bool]] = field(default_factory=list[tuple[CoolResult, bool]])

    def route(self, seed: int, placed: CoolResult, *, neck: bool = False) -> Result:
        self.routed_asked.append((placed, neck))
        return self.necked if neck else self.first

    def turned(self, seed: int, routed: str, placed: CoolResult, turn: Turn) -> Result | None:
        self.turns_given.append(turn)
        self.turned_asked.append((turn.reference, turn.angle))
        found = self.turns.get((turn.reference, turn.angle))
        if found is None:
            return None
        return found[0].model_copy(update={"ground_turned": turn.target}), found[1]


@dataclass
class _Places:
    roomy: CoolResult | None = ROOMY
    fixed: tuple[str, ...] = ()
    request: PlaceRequest = field(default_factory=lambda: PlaceRequest(order=OrderRequest()))
    asked: list[list[str]] = field(default_factory=list[list[str]])

    def reserving(self, seed: int, placed: CoolResult, areas: list[ReachArea]) -> CoolResult | None:
        self.asked.append([area.name for area in areas])
        return self.roomy


def test_a_seed_that_routes_whole_is_kept_as_it_is() -> None:
    router = _Router(first=(_seed(0), ROUTED))
    result, _ = ground_room(router, _Places(), 1, PLACED)
    assert result.unconnected == 0
    assert router.turned_asked == []
    assert len(router.routed_asked) == 1


def test_the_half_turn_is_tried_first_and_a_clean_one_stands_at_once() -> None:
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 180): (_seed(0), b"turned")})
    places = _Places()
    result, routed = ground_room(router, places, 1, PLACED)
    assert (result.ground_turned, routed) == ("J1 180", b"turned")
    assert router.turned_asked == [("J1", 180)]
    assert places.asked == []
    assert TURNS[0] == 180


def test_a_turn_that_does_not_fit_is_passed_over_for_the_next_angle() -> None:
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 90): (_seed(0), b"quarter")})
    result, _ = ground_room(router, _Places(), 1, PLACED)
    assert result.ground_turned == "J1 90"
    assert router.turned_asked == [("J1", 180), ("J1", 90)]


def test_with_no_clean_turn_the_seed_is_placed_again_with_room_and_routed_with_the_neck() -> None:
    router = _Router(first=(_seed(2), ROUTED), turns={("J1", 270): (_seed(1), b"turned")}, necked=(_seed(0), b"room"))
    places = _Places()
    result, routed = ground_room(router, places, 1, PLACED)
    assert router.turned_asked == [("J1", angle) for angle in TURNS]
    assert places.asked == [["reach J1.1 left", "reach J1.1 up"]]
    assert router.routed_asked[-1] == (ROOMY, True)
    assert (routed, result.ground_reserved, result.ground_turned) == (b"room", ["J1.1"], "")


def test_when_the_placement_with_room_fails_the_seed_as_it_was_is_routed_with_the_neck() -> None:
    router = _Router(first=(_seed(1), ROUTED), necked=(_seed(0, necked=("GND",)), b"necked"))
    result, _ = ground_room(router, _Places(roomy=None), 1, PLACED)
    assert router.routed_asked[-1] == (PLACED, True)
    assert (result.ground_reserved, result.ground_necked) == ([], ["GND"])


def test_a_part_held_where_it_is_is_never_turned() -> None:
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 180): (_seed(0), b"turned")})
    ground_room(router, _Places(fixed=("J1",)), 1, PLACED)
    assert router.turned_asked == []


def test_a_full_width_ground_beats_a_narrowed_one_with_the_same_connections_though_it_is_longer() -> None:
    turned = (_seed(0, 1, cost=300.0), b"turned")
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 180): turned}, necked=(_seed(0, 1, necked=("GND",)), b"n"))
    _, routed = ground_room(router, _Places(), 1, PLACED)
    assert routed == b"turned"


def test_a_worse_repair_leaves_the_first_routing_standing() -> None:
    router = _Router(first=(_seed(1), ROUTED), necked=(_seed(3), b"worse"))
    _, routed = ground_room(router, _Places(), 1, PLACED)
    assert routed == ROUTED


def _all() -> _Places:
    return _Places(request=PlaceRequest(order=OrderRequest(), repair_search=RepairSearch.ALL))


def _tried(result: PlaceSeedData) -> list[tuple[str, str, bool, int | None, bool]]:
    return [(r.method.value, r.target, r.fits, r.unconnected, r.kept) for r in result.ground_repairs]


def test_trying_all_goes_on_past_a_clean_turn_and_keeps_the_best() -> None:
    router = _Router(
        first=(_seed(1), ROUTED),
        turns={("J1", 180): (_seed(0, cost=300.0), b"half"), ("J1", 90): (_seed(0, cost=150.0), b"quarter")},
        necked=(_seed(0, cost=100.0, necked=("GND",)), b"room"),
    )
    places = _all()
    result, routed = ground_room(router, places, 1, PLACED)
    assert router.turned_asked == [("J1", angle) for angle in TURNS]
    assert len(places.asked) == 1
    assert (routed, result.ground_turned) == (b"quarter", "J1 90")


def test_every_repair_tried_is_recorded_with_its_outcome_and_the_kept_one_marked() -> None:
    router = _Router(
        first=(_seed(1), ROUTED),
        turns={("J1", 180): (_seed(0, cost=300.0), b"half"), ("J1", 90): (_seed(0, cost=150.0), b"quarter")},
        necked=(_seed(0, cost=100.0, necked=("GND",)), b"room"),
    )
    result, _ = ground_room(router, _all(), 1, PLACED)
    assert _tried(result) == [
        ("turn", "J1 180", True, 0, False),
        ("turn", "J1 90", True, 0, True),
        ("turn", "J1 270", False, None, False),
        ("room", "J1.1", True, 0, False),
    ]
    assert result.ground_repairs[3].ground_necked == ["GND"]


def test_stopping_at_the_first_clean_turn_records_only_what_was_tried() -> None:
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 180): (_seed(0), b"turned")})
    result, _ = ground_room(router, _Places(), 1, PLACED)
    assert _tried(result) == [("turn", "J1 180", True, 0, True)]


def test_when_the_placement_with_room_fails_the_neck_on_the_seed_as_it_was_is_recorded_as_such() -> None:
    router = _Router(first=(_seed(1), ROUTED), necked=(_seed(0, necked=("GND",)), b"necked"))
    result, _ = ground_room(router, _Places(roomy=None), 1, PLACED)
    assert [r.method for r in result.ground_repairs][-1] is RepairMethod.NECK
    assert result.ground_repairs[-1].kept


def test_a_repair_that_only_ties_the_first_routing_leaves_the_first_one_standing() -> None:
    router = _Router(first=(_seed(1), ROUTED), necked=(_seed(1), b"tie"))
    _, routed = ground_room(router, _Places(), 1, PLACED)
    assert routed == ROUTED


def test_a_part_with_a_decoupling_cap_is_turned_with_the_cap_along() -> None:
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 180): (_seed(0), b"turned")})
    result, _ = ground_room(router, _Places(), 1, PLACED_WITH_CAP)
    assert router.turns_given == [Turn("J1", 180, along=("C1",))]
    assert result.ground_turned == "J1+C1 180"
    assert [(r.target, r.kept) for r in result.ground_repairs] == [("J1+C1 180", True)]


def test_a_part_without_decoupling_caps_turns_alone() -> None:
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 180): (_seed(0), b"turned")})
    ground_room(router, _Places(), 1, PLACED)
    assert router.turns_given == [Turn("J1", 180)]


def test_a_part_whose_cap_is_held_is_not_turned_and_the_refusal_is_recorded() -> None:
    router = _Router(first=(_seed(1), ROUTED), turns={("J1", 180): (_seed(0), b"turned")})
    result, _ = ground_room(router, _Places(fixed=("C1",)), 1, PLACED_WITH_CAP)
    assert router.turns_given == []
    turns = [(r.target, r.fits) for r in result.ground_repairs if r.method is RepairMethod.TURN]
    assert turns == [(f"J1+C1 {angle}", False) for angle in TURNS]


def test_a_cap_whose_own_pin_is_typed_as_a_supply_never_turns_along_with_itself() -> None:
    """A feedthrough-cap symbol can type its pin power_in; the cap is then the nearest supply pin to itself."""
    feedthrough = part("C2", 36, 14, pad("1", -0.5, 0, "VCC", "power_in"), pad("2", 0.5, 0, "GND"), value="100n")
    roles = derive_roles(read_board(board(J1_SUPPLIED, C1, feedthrough)))
    assert ("C2", "C2") in {(cap.capacitor, cap.serves.reference) for cap in roles.decoupling}
    assert "C2" not in decoupling_of(roles)


def test_a_turned_group_stands_only_when_every_part_of_it_still_fits() -> None:
    """J1 at (32, 10) turned 180 degrees swings C1 from 4 mm below it to 4 mm above: inside the board at y 6."""
    assert turned_board(board(J1_SUPPLIED, C1), Turn("J1", 180, along=("C1",))) is not None
    low = part("C1", 32, 19.5, pad("1", -0.5, 0, "VCC"), pad("2", 0.5, 0, "GND"), value="100n")
    assert turned_board(board(J1_SUPPLIED, low), Turn("J1", 180)) is not None
    # C1 at y 19.5 lands at y 0.5: its 2 mm courtyard crosses the board edge
    assert turned_board(board(J1_SUPPLIED, low), Turn("J1", 180, along=("C1",))) is None


def test_no_repair_search_returns_the_first_routing_untouched_with_nothing_tried() -> None:
    """The raw seed an LLM repairs from: a cut-off ground pad stays as the router left it."""
    router = _Router(
        first=(_seed(1), ROUTED),
        turns={("J1", 180): (_seed(0), b"turned")},
        necked=(_seed(0, necked=("GND",)), b"room"),
    )
    places = _Places(request=PlaceRequest(order=OrderRequest(), repair_search=RepairSearch.NONE))
    result, routed = ground_room(router, places, 1, PLACED)
    assert (routed, result.ground_repairs, result.unconnected) == (ROUTED, [], 1)
    assert (router.turned_asked, places.asked) == ([], [])


def test_each_repair_tried_leaves_a_progress_line_naming_the_seed_the_repair_and_its_outcome(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A search of many turns runs for minutes per seed; without a line per try a long run looks hung."""
    router = _Router(
        first=(_seed(1), ROUTED),
        turns={("J1", 180): (_seed(2), b"half")},
        necked=(_seed(0, necked=("GND",)), b"room"),
    )
    with caplog.at_level(logging.INFO, logger="kicad_skill.adapters.operations.place_auto"):
        ground_room(router, _Places(), 7, PLACED)
    lines = [r.getMessage() for r in caplog.records]
    assert any("seed 7" in m and "routed" in m and "1 unconnected" in m for m in lines), lines
    assert any("seed 7" in m and "turn J1 180" in m and "2 unconnected" in m for m in lines), lines
    assert any("seed 7" in m and "turn J1 90" in m and "does not fit" in m for m in lines), lines
    assert any("seed 7" in m and "room J1.1" in m and "0 unconnected" in m for m in lines), lines


def test_a_repair_that_leaves_parts_outside_their_ground_pour_loses_to_one_that_keeps_them_in_though_longer() -> None:
    """A clean routing whose analog parts lost their pour is not as good as a longer one that kept them poured."""
    router = _Router(
        first=(_seed(1), ROUTED),
        turns={("J1", 180): (_seed(0, cost=300.0), b"poured")},
        necked=(_seed(0, cost=100.0, outside=("C5", "U4")), b"unpoured"),
    )
    _, routed = ground_room(router, _all(), 1, PLACED)
    assert routed == b"poured"


def _keyed(*, warnings: int, outside: tuple[str, ...], split: bool = False, floorplan: int | None = 0) -> PlaceSeedData:
    """A place-only seed: no routing, judged by its placement key."""
    key = PlacementKeyData(
        refused=0,
        lint_errors=0,
        lint_warnings=warnings,
        crossings=10,
        airwire_mm=300.0,
        key=[0, 0, warnings, 10, 300.0],
    )
    return _seed(0, outside=outside, split=split, floorplan=floorplan).model_copy(update={"key": key})


def test_a_place_only_seed_with_parts_outside_their_ground_pour_ranks_below_one_without() -> None:
    """Measured on pwm's 29 mm board: the placement key alone chose a seed with nine analog parts off their pour."""
    unpoured = _keyed(warnings=14, outside=("C5", "C6", "D5", "U4"))
    poured = _keyed(warnings=20, outside=())
    assert seed_rank(poured) < seed_rank(unpoured)


def test_a_place_only_seed_with_a_lint_error_still_ranks_below_one_with_parts_outside_their_pour() -> None:
    erring = _keyed(warnings=0, outside=()).model_copy(
        update={
            "key": PlacementKeyData(
                refused=0, lint_errors=1, lint_warnings=0, crossings=0, airwire_mm=1.0, key=[0, 1, 0, 0, 1.0]
            )
        }
    )
    assert seed_rank(_keyed(warnings=30, outside=("C5",))) < seed_rank(erring)


def test_a_place_only_seed_whose_pour_cuts_the_other_ground_in_two_ranks_below_parts_off_the_pour() -> None:
    """The user's order (2026-12-10): pour split (none first), then parts outside the pour. Measured on pwm's 29 mm
    board: the placement key chose a seed whose analog pour cut the digital pour in two over seeds that did not."""
    split = _keyed(warnings=14, outside=(), split=True)
    unpoured = _keyed(warnings=20, outside=("C5", "C6"))
    assert seed_rank(unpoured) < seed_rank(split)


def test_a_routed_seed_whose_pour_cuts_the_other_ground_in_two_ranks_below_parts_off_the_pour() -> None:
    assert seed_rank(_seed(0, outside=("C5",), cost=500.0)) < seed_rank(_seed(0, split=True, cost=10.0))


def test_a_split_pour_still_ranks_above_a_drc_error() -> None:
    assert seed_rank(_seed(0, split=True)) < seed_rank(_seed(0, 1))
    erring = _keyed(warnings=0, outside=()).model_copy(
        update={
            "key": PlacementKeyData(
                refused=0, lint_errors=1, lint_warnings=0, crossings=0, airwire_mm=1.0, key=[0, 1, 0, 0, 1.0]
            )
        }
    )
    assert seed_rank(_keyed(warnings=30, outside=(), split=True)) < seed_rank(erring)


def test_a_place_only_seed_with_parts_off_their_pour_ranks_below_one_krt_graded_with_floorplan_errors() -> None:
    """Measured on pwm's 73 x 33 mm board: with KRT's errors counted first, a seed with nine analog parts off the
    analog pour and no error was written over one with a single part off it and a single error."""
    off_pour = _keyed(warnings=8, outside=("J3", "C5", "C6", "D4", "D5", "NT1", "R4", "RV1", "U4"), floorplan=0)
    far_cap = _keyed(warnings=6, outside=("RV1",), floorplan=1)
    assert seed_rank(far_cap) < seed_rank(off_pour)
    assert seed_rank(_keyed(warnings=40, outside=(), floorplan=6)) < seed_rank(
        _keyed(warnings=0, outside=(), split=True, floorplan=0)
    )


def test_a_place_only_seed_krt_graded_with_floorplan_errors_ranks_below_one_as_well_poured_with_fewer() -> None:
    """KRT's floorplan errors (unmet proximity claims, decap distance) rank before the rest of the placement key: on
    pwm's 31 mm board a seed that broke six of KRT's claims (U1 40 mm from the chain it was held to) was written over
    one that broke one."""
    broken = _keyed(warnings=10, outside=("C5",), floorplan=6)
    assert seed_rank(_keyed(warnings=40, outside=("C5",), floorplan=1)) < seed_rank(broken)
    erring = _keyed(warnings=0, outside=(), floorplan=0).model_copy(
        update={
            "key": PlacementKeyData(
                refused=0, lint_errors=1, lint_warnings=0, crossings=0, airwire_mm=1.0, key=[0, 1, 0, 0, 1.0]
            )
        }
    )
    assert seed_rank(broken) < seed_rank(erring)


def test_a_routed_seed_krt_graded_with_floorplan_errors_ranks_after_the_pour_and_before_cost() -> None:
    assert seed_rank(_seed(0, floorplan=2, cost=900.0)) < seed_rank(_seed(0, outside=("C5",), cost=10.0))
    assert seed_rank(_seed(0, floorplan=2, cost=900.0)) < seed_rank(_seed(0, split=True, cost=10.0))
    assert seed_rank(_seed(0, floorplan=1, cost=900.0)) < seed_rank(_seed(0, floorplan=2, cost=10.0))
    assert seed_rank(_seed(0, floorplan=9)) < seed_rank(_seed(0, 1))


def test_a_seed_krt_could_not_grade_ranks_after_every_graded_seed_as_well_poured() -> None:
    assert seed_rank(_seed(0, floorplan=50)) < seed_rank(_seed(0, floorplan=None))
    assert seed_rank(_keyed(warnings=0, outside=(), floorplan=50)) < seed_rank(
        _keyed(warnings=0, outside=(), floorplan=None)
    )


@dataclass
class _Grader:
    """Judges every seed alike, so only KRT's grade can tell the records apart."""

    def judged(self, seed: PlacedSeed) -> tuple[PlaceSeedData, bytes | None]:
        return _seed(0).model_copy(update={"seed": seed.seed, "krt_floorplan_errors": None}), b"board"


def test_each_judged_seed_carries_krts_floorplan_grade_and_the_best_is_the_one_krt_graded_cleanest(
    tmp_path: Path,
) -> None:
    seeds = [
        PlacedSeed(1, tmp_path / "s1.kicad_pcb", {"floorplan": {"errors": 3, "rules": ["proximity"]}}),
        PlacedSeed(2, tmp_path / "s2.kicad_pcb", {"floorplan": {"errors": 0, "rules": []}}),
        PlacedSeed(3, tmp_path / "s3.kicad_pcb", {}),
    ]
    judged, best = judged_seeds(seeds, _Grader())
    assert [(r.seed, r.krt_floorplan_errors, r.krt_floorplan_rules) for r in judged] == [
        (1, 3, ["proximity"]),
        (2, 0, []),
        (3, None, []),
    ]
    assert best is not None
    assert best.seed == 2


def _score(*, errors: int = 0, outside: tuple[str, ...] = (), necked: int = 0, cost: float = 10.0) -> MoveScore:
    return MoveScore(
        unconnected=0, drc_errors=errors, outside_pour=list(outside), ground_necked=["G"] * necked, cost=cost
    )


def test_a_moved_board_ranks_parts_off_their_pour_after_errors_and_before_narrowed_grounds_and_cost() -> None:
    """board apply-moves keeps a move only when its key is lower; a move that pushes a part off its pour is worse."""
    off_pour, necked, long_, erring = (
        _score(outside=("C5",), cost=1.0),
        _score(necked=1),
        _score(cost=50.0),
        _score(errors=1),
    )
    assert sorted([erring, off_pour, necked, long_], key=MoveScore.key) == [long_, necked, off_pour, erring]


def test_a_score_reported_before_the_count_existed_reads_as_no_part_off_its_pour() -> None:
    old: dict[str, object] = {"unconnected": 0, "drc_errors": 0, "ground_necked": [], "cost": 1.0}
    assert MoveScore.model_validate(old).outside_pour == []


def test_a_clean_turn_that_leaves_more_parts_off_their_pour_than_the_first_routing_does_not_stop_the_search() -> None:
    """Measured on pwm's 29 mm board: a clean routing kept the ADC front end off the analog pour."""
    router = _Router(
        first=(_seed(1, outside=("RV1",)), ROUTED),
        turns={
            ("J1", 180): (_seed(0, outside=("RV1", "C5", "U4")), b"unpoured"),
            ("J1", 90): (_seed(0, cost=300.0, outside=("RV1",)), b"poured"),
        },
    )
    result, routed = ground_room(router, _Places(), 1, PLACED)
    assert routed == b"poured"
    assert _tried(result) == [("turn", "J1 180", True, 0, False), ("turn", "J1 90", True, 0, True)]


def test_a_clean_turn_with_the_first_routings_parts_off_their_pour_still_stands_at_once() -> None:
    router = _Router(
        first=(_seed(1, outside=("RV1",)), ROUTED), turns={("J1", 180): (_seed(0, outside=("RV1",)), b"t")}
    )
    result, _ = ground_room(router, _Places(), 1, PLACED)
    assert _tried(result) == [("turn", "J1 180", True, 0, True)]
