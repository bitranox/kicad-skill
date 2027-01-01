"""How wide a net's tracks stand, and what the order asks of the router so that a move makes no net narrower."""

from __future__ import annotations

import json

import pytest

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_clearances import NetClearances, net_clearances
from kicad_skill.domain.routing.kept_widths import NarrowedNet, StoodWidths, drawn_narrower, narrowed, stood_widths
from kicad_skill.domain.routing.order import NetGroups, OrderRequest, ground_run, order_runs, raised_nets
from kicad_skill.domain.routing.rules import PowerNet, RouteRules

pytestmark = pytest.mark.os_agnostic


def _tracks(*made: tuple[float, float], net: str = "VIN") -> str:
    """A board with one track of ``net`` for each (length, width)."""
    items = (
        f'(segment (start 0 {at}) (end {length} {at}) (width {width}) (layer "F.Cu") (net "{net}"))'
        for at, (length, width) in enumerate(made)
    )
    return f"(kicad_pcb {' '.join(items)})"


def _stood(*made: tuple[float, float]) -> float:
    return stood_widths(read_board(_tracks(*made)), NetClearances()).tracks["VIN"]


@pytest.mark.parametrize(
    ("made", "width"),
    [
        ([(10, 0.6)], 0.6),
        ([(10, 0.6), (2, 0.2)], 0.6),  # a neck at a pad
        ([(10, 0.4), (2, 2.0)], 0.4),  # a short wide piece
        ([(5, 0.6), (5, 0.4)], 0.6),
        ([(4, 1.0), (3, 0.6), (5, 0.4)], 0.6),
    ],
)
def test_a_nets_width_is_what_half_its_length_has(made: list[tuple[float, float]], width: float) -> None:
    assert _stood(*made) == width


def _widths(run: tuple[str, ...]) -> dict[str, float]:
    """The width of each power-net pattern, the first of two equal ones, which is the one the router takes."""
    if "--power-nets" not in run:
        return {}
    names = run[run.index("--power-nets") + 1 : run.index("--power-nets-widths")]
    sizes = run[run.index("--power-nets-widths") + 1 :][: len(names)]
    return {name: float(size) for name, size in reversed(list(zip(names, sizes, strict=True)))}


@pytest.mark.parametrize(
    ("stood", "supply", "rules", "wanted"),
    [
        (0.9, 0.6, RouteRules(), 0.9),
        (0.4, 0.6, RouteRules(), 0.6),
        (0.9, 0.6, RouteRules(power_nets=(PowerNet("V*", 0.5),)), 0.9),
        (0.4, 0.6, RouteRules(power_nets=(PowerNet("VIN", 0.5),)), 0.5),
    ],
)
def test_a_supply_net_gets_the_wider_of_what_it_had_and_what_the_order_gives(
    stood: float, supply: float, rules: RouteRules, wanted: float
) -> None:
    nets = NetGroups(supply=("VIN",), signal=(), ground=())
    (run,) = order_runs(nets, rules, supply_width=supply, stood=StoodWidths({"VIN": stood}))
    widths = _widths(run)
    assert next(iter(widths[name] for name in ("VIN", "V*") if name in widths)) == wanted


def test_a_signal_is_named_only_where_its_class_or_the_rules_would_draw_it_narrower() -> None:
    classes = [{"name": "Default", "track_width": 0.4}, {"name": "Wide", "track_width": 1.0, "priority": 0}]
    settings = {"classes": classes, "netclass_patterns": [{"netclass": "Wide", "pattern": "W*"}]}
    board = "(kicad_pcb " + " ".join(_tracks((9, 0.6), net=net)[11:-1] for net in ("A", "W")) + ")"
    stood = stood_widths(read_board(board), net_clearances(json.dumps({"net_settings": settings})))
    assert (stood.classes, stood.tracks) == ({"A": 0.4, "W": 1.0}, {"A": 0.6, "W": 0.6})
    nets = NetGroups(supply=(), signal=("A", "W", "NEW"), ground=())
    assert _widths(order_runs(nets, RouteRules(), stood=stood)[0]) == {"A": 0.6}
    assert _widths(order_runs(nets, RouteRules(track_width=0.5), stood=stood)[0]) == {"A": 0.6, "W": 0.6}
    assert _widths(order_runs(nets, RouteRules(track_width=0.8), stood=stood)[0]) == {}


def test_a_net_with_a_pattern_in_its_name_is_named_alone() -> None:
    nets = NetGroups(supply=(), signal=("D[0]", "D0"), ground=())
    (run,) = order_runs(nets, RouteRules(), stood=StoodWidths({"D[0]": 0.6}))
    assert _widths(run) == {"D[[]0]": 0.6}


def test_a_ground_pass_is_as_wide_as_the_ground_tracks_were() -> None:
    order = OrderRequest(stood=StoodWidths({"GND": 1.0}))
    assert _widths(ground_run("GND", order))["GND"] == 1.0
    assert raised_nets(NetGroups(supply=(), signal=(), ground=("GND",)), order) == {"GND"}
    assert raised_nets(NetGroups(supply=(), signal=(), ground=("GND",)), OrderRequest(supply_width=1.0)) == frozenset()


@pytest.mark.parametrize(
    ("rules", "raised"),
    [
        (RouteRules(), {"VIN", "A"}),
        (RouteRules(track_width=0.8), {"VIN"}),
        (RouteRules(track_width=1.0), set[str]()),  # the router raises a power net's width to this one too
        (RouteRules(power_nets=(PowerNet("*", 1.2),)), set[str]()),
    ],
)
def test_only_nets_the_order_would_draw_narrower_are_raised(rules: RouteRules, raised: set[str]) -> None:
    order = OrderRequest(rules=rules, supply_width=0.6, stood=StoodWidths({"VIN": 0.9, "A": 0.5, "B": 0.3}))
    assert raised_nets(NetGroups(supply=("VIN",), signal=("A", "B", "NEW"), ground=()), order) == raised


@pytest.mark.parametrize(
    ("before", "after", "found"),
    [
        ([(20, 0.6)], [(22, 0.6)], ()),
        ([(20, 0.6)], [(22, 0.8)], ()),
        ([(20, 0.6)], [(18, 0.6), (3, 0.3)], ()),  # a neck
        ([(20, 0.6)], [(20, 0.4)], (NarrowedNet("VIN", 0.6, (0.4,), 20.0),)),
        ([(20, 0.6)], [(14, 0.6), (6, 0.4)], (NarrowedNet("VIN", 0.6, (0.4,), 6.0),)),
        ([(3, 0.6)], [(3, 0.4)], (NarrowedNet("VIN", 0.6, (0.4,), 3.0),)),
        ([(20, 0.6), (15, 0.4)], [(20, 0.6), (15, 0.4)], ()),  # as mixed as it was
        ([(20, 0.6), (15, 0.4)], [(5, 0.6), (15, 0.4)], ()),  # it lost wide track, and has some still
        # nothing wide is left of it
        ([(1.2, 0.6), (0.8, 0.5)], [(0.8, 0.5)], (NarrowedNet("VIN", 0.6, (0.5,), 0.8),)),
        ([(20, 0.6), (10, 0.3)], [(9, 0.3)], (NarrowedNet("VIN", 0.6, (0.3,), 9.0),)),
    ],
)
def test_a_net_is_narrower_when_more_than_a_neck_of_it_is_or_nothing_wide_is_left(
    before: list[tuple[float, float]], after: list[tuple[float, float]], found: tuple[NarrowedNet, ...]
) -> None:
    assert narrowed(read_board(_tracks(*before)), read_board(_tracks(*after))) == found


@pytest.mark.parametrize(
    ("after", "found"),
    [
        ([(16, 0.6), (4.1, 0.25)], (NarrowedNet("VIN", 0.6, (0.25,), 4.1),)),
        ([(19, 0.6), (0.2, 0.25)], (NarrowedNet("VIN", 0.6, (0.25,), 0.2),)),
        ([(16, 0.6), (3, 0.4), (1, 0.25)], (NarrowedNet("VIN", 0.6, (0.25, 0.4), 4.0),)),
        ([(19, 0.6)], ()),  # what was drawn narrower is not on the board
    ],
)
def test_a_net_known_to_be_drawn_narrower_is_named_however_short_it_is(
    after: list[tuple[float, float]], found: tuple[NarrowedNet, ...]
) -> None:
    before, now = read_board(_tracks((20, 0.6))), read_board(_tracks(*after))
    assert narrowed(before, now, drawn=frozenset({"VIN"})) == found
    assert narrowed(before, now, drawn=frozenset({"A"})) == (), "the premise: as a neck it does not count"


@pytest.mark.parametrize(
    ("before", "after", "found"),
    [
        ([(9, 0.6)], [(9, 0.6), (1, 0.3)], {"VIN"}),
        ([], [(1, 0.3)], {"VIN"}),
        ([(3, 0.3)], [(3, 0.3), (9, 0.6)], set[str]()),  # the narrow track stood before
        ([(3, 0.3)], [(3, 0.3)], set[str]()),  # nothing was drawn
    ],
)
def test_a_run_drew_a_net_narrower_when_it_added_track_below_its_width(
    before: list[tuple[float, float]], after: list[tuple[float, float]], found: set[str]
) -> None:
    boards = read_board(_tracks(*before)), read_board(_tracks(*after))
    assert drawn_narrower(*boards, {"VIN": 0.6}) == found
    assert drawn_narrower(*boards, {"A": 0.6}) == set()
