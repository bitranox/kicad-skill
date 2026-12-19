"""Airwires and half turns that untangle them: the ratsnest against brute force, Placer.untangle's rules."""

from __future__ import annotations

from itertools import combinations, product
from math import hypot
from typing import TYPE_CHECKING

from role_fixtures import board, cap, ic, pad, part, wall

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.placer import Placer
from kicad_skill.domain.pcb.polygon import Crossing, Point, segment_crossing
from kicad_skill.domain.pcb.ratsnest import Airwire, airwires, count_crossings, ratsnest

if TYPE_CHECKING:
    from collections.abc import Iterator


def _numbers(seed: int) -> Iterator[float]:
    """A fixed stream of numbers in 0..1 (a linear congruential generator): the same test data every run."""
    state = seed
    while True:
        state = (1103515245 * state + 12345) % 2**31
        yield state / 2**31


def _two(ref: str, x: float, y: float, left: str, right: str, **extra: str) -> str:
    """A two-pad part: ``left`` net at x - 1, ``right`` net at x + 1."""
    return part(ref, x, y, pad("1", -1, 0, left), pad("2", 1, 0, right), **extra)


def _crossed() -> tuple[str, str]:
    """R1 at (10, 10) A-B, R2 at (20, 14) B-A: the A and B airwires cross once."""
    return _two("R1", 10, 10, "A", "B"), _two("R2", 20, 14, "B", "A")


# --- the ratsnest --------------------------------------------------------------------------------


def _prufer_trees(n: int) -> list[list[tuple[int, int]]]:
    """Every labelled tree on ``n`` nodes, from its Pruefer sequence."""
    trees: list[list[tuple[int, int]]] = []
    for seq in product(range(n), repeat=n - 2):
        degree = [1] * n
        for node in seq:
            degree[node] += 1
        edges: list[tuple[int, int]] = []
        for node in seq:
            leaf = min(i for i in range(n) if degree[i] == 1)
            edges.append((leaf, node))
            degree[leaf] -= 1
            degree[node] -= 1
        u, v = (i for i in range(n) if degree[i] == 1)
        edges.append((u, v))
        trees.append(edges)
    return trees


def test_the_tree_per_net_is_as_short_as_the_shortest_spanning_tree_found_by_brute_force() -> None:
    stream = _numbers(5)
    trees = _prufer_trees(5)
    for _ in range(40):
        points = [Point(30 * next(stream), 30 * next(stream)) for _ in range(5)]
        shortest = min(sum(hypot(points[a].x - points[b].x, points[a].y - points[b].y) for a, b in t) for t in trees)
        wires = airwires({"N": points})
        assert len(wires) == 4
        assert abs(sum(w.length for w in wires) - shortest) < 1e-9


def test_crossings_match_a_brute_force_count_of_proper_intersections_between_nets() -> None:
    stream = _numbers(7)
    for _ in range(30):
        wires = [
            Airwire(
                "ABC"[int(3 * next(stream))],
                Point(20 * next(stream), 20 * next(stream)),
                Point(20 * next(stream), 20 * next(stream)),
            )
            for _ in range(12)
        ]
        brute = sum(
            1
            for a, b in combinations(wires, 2)
            if a.net != b.net and segment_crossing(a.start, a.end, b.start, b.end) is Crossing.PROPER
        )
        assert count_crossings(wires) == brute


def test_wires_meeting_at_a_pad_or_lying_on_one_line_do_not_cross() -> None:
    meet = [Airwire("A", Point(0, 0), Point(2, 2)), Airwire("B", Point(2, 2), Point(4, 0))]
    along = [Airwire("A", Point(0, 0), Point(4, 0)), Airwire("B", Point(1, 0), Point(3, 0))]
    assert count_crossings(meet) == count_crossings(along) == 0


def test_ratsnest_of_a_board_counts_the_crossing_and_leaves_out_excluded_nets() -> None:
    geometry = read_board(board(*_crossed()))
    assert ratsnest(geometry).crossings == 1
    assert ratsnest(geometry, exclude={"A"}).crossings == 0


def test_lint_reports_the_crossing_count_as_info() -> None:
    (finding,) = [f for f in lint_board(read_board(board(*_crossed()))) if f.rule == "airwire-crossings"]
    assert finding.severity == "info"
    assert finding.message.startswith("1 pair ")


def test_lint_leaves_ground_nets_out_of_the_crossing_count() -> None:
    grounded = (_two("R1", 10, 10, "GND", "B"), _two("R2", 20, 14, "B", "GND"))
    assert [f for f in lint_board(read_board(board(*grounded))) if f.rule == "airwire-crossings"] == []


# --- untangle ------------------------------------------------------------------------------------


def test_one_half_turn_removes_the_crossing_of_two_resistors() -> None:
    placer = Placer(board(*_crossed()))
    result = placer.untangle()
    assert (result.crossings_before, result.crossings_after) == (1, 0)
    assert result.turned == ("R1",)
    turned = read_board(placer.text()).footprint("R1")
    assert turned.angle in {180.0, -180.0}
    assert turned.courtyard_box == read_board(board(*_crossed())).footprint("R1").courtyard_box
    assert ratsnest(read_board(placer.text())).crossings == 0


def test_a_turn_that_ties_on_crossings_is_kept_only_when_the_airwires_get_shorter() -> None:
    # No crossing either way; turning R1 brings A's pad nearer PA and B's nearer PB.
    parts = (
        _two("R1", 10, 10, "A", "B"),
        part("PA", 30, 10, pad("1", 0, 0, "A")),
        part("PB", 2, 10, pad("1", 0, 0, "B")),
    )
    result = Placer(board(*parts)).untangle()
    assert result.turned == ("R1",)
    assert result.crossings_before == result.crossings_after == 0
    assert result.length_after < result.length_before


def test_a_turn_that_ties_on_both_is_never_kept() -> None:
    lone = (_two("R1", 10, 10, "X", "Y"), _two("R2", 30, 10, "P", "Q"))
    result = Placer(board(*lone)).untangle()
    assert result.turned == ()
    assert result.passes == 1


def test_locked_parts_edge_connectors_holes_and_fixed_parts_never_turn() -> None:
    r1, r2 = _crossed()
    locked = r1.replace('(layer "F.Cu") (at', '(layer "F.Cu") (locked yes) (at')
    assert Placer(board(locked, r2)).untangle().turned == ("R2",)
    terminal = _two("J1", 10, 10, "A", "B", fp_id="TerminalBlock:TB_1x02")
    assert Placer(board(terminal, r2)).untangle().turned == ("R2",)
    assert Placer(board(r1, r2)).untangle(fixed=("R1",)).turned == ("R2",)
    assert Placer(board(locked, r2)).untangle(fixed=("R2",)).turned == ()
    hole = _two("H1", 10, 10, "A", "B")
    assert Placer(board(hole, r2)).untangle().turned == ("R2",)


def test_ground_nets_are_left_out_unless_asked_for() -> None:
    parts = (_two("R1", 10, 10, "GND", "B"), _two("R2", 20, 14, "B", "GND"))
    left_out = Placer(board(*parts)).untangle()
    assert (left_out.crossings_before, left_out.turned) == (0, ())
    assert "GND" in left_out.excluded_nets
    counted = Placer(board(*parts)).untangle(include_ground=True)
    assert (counted.crossings_before, counted.crossings_after, counted.turned) == (1, 0, ("R1",))
    assert Placer(board(*parts)).untangle(exclude_nets=("B", "GND")).turned == ()


def test_a_turn_that_would_stop_a_decoupling_cap_facing_its_pin_is_undone() -> None:
    # C1's supply pad (x 21) faces U1's pin 8 (x 23.5). The +5V airwire from P5 runs down to it and
    # crosses S1-S2; turning C1 would clear that crossing, but its ground pad would face the pin. U1 is held:
    # turned with C1 along it would clear the crossing too, keeping C1 facing.
    parts = (
        ic("U1", 25, 20),
        cap("C1", 20, 20, "100n", flip=True),
        part("P5", 21, 26, pad("1", 0, 0, "+5V")),
        part("S1", 20.5, 23, pad("1", 0, 0, "S")),
        part("S2", 21.5, 23, pad("1", 0, 0, "S")),
    )
    result = Placer(board(*parts)).untangle(fixed=("U1",))
    assert result.crossings_before == 1
    assert "C1" in result.undone
    assert "C1" not in result.turned


def test_a_bulk_capacitor_is_not_held_to_facing_its_pin() -> None:
    # The same board with a 47 uF bulk capacitor: rule 12 binds the small capacitor only, so the turn stays.
    parts = (
        ic("U1", 25, 20),
        cap("C1", 20, 20, "47u", flip=True),
        part("P5", 21, 26, pad("1", 0, 0, "+5V")),
        part("S1", 20.5, 23, pad("1", 0, 0, "S")),
        part("S2", 21.5, 23, pad("1", 0, 0, "S")),
    )
    result = Placer(board(*parts)).untangle()
    assert "C1" in result.turned
    assert result.undone == ()


def test_turned_ics_and_polarised_parts_are_listed_for_review() -> None:
    r1, r2 = _crossed()
    diode = r1.replace('"R1"', '"D1"').replace('"Lib:X"', '"Diode:D"')
    result = Placer(board(diode, r2)).untangle()
    assert result.turned == ("D1",)
    assert result.review_polarised == ("D1",)
    chip = r1.replace('"R1"', '"U1"')
    assert Placer(board(chip, r2.replace('"R2"', '"W2"'))).untangle().review_ics == ("U1",)


def test_the_same_board_untangles_the_same_way_every_time_and_the_text_matches_the_plan() -> None:
    stream = _numbers(1)
    nets = "ABCD"
    parts = [
        _two(
            f"R{i}",
            5 + 40 * next(stream),
            5 + 30 * next(stream),
            nets[int(4 * next(stream))],
            nets[int(4 * next(stream))],
        )
        for i in range(1, 13)
    ]
    first, second = Placer(board(*parts)), Placer(board(*parts))
    result = first.untangle()
    assert result == second.untangle()
    assert first.text() == second.text()
    assert len(result.turned) >= 2 and result.passes >= 2
    after = ratsnest(read_board(first.text()))
    assert (after.crossings, round(after.length, 6)) == (result.crossings_after, result.length_after)


def test_a_board_without_airwires_reports_its_length_as_the_float_zero() -> None:
    result = Placer(board(part("R1", 10, 10))).untangle()
    assert repr((result.length_before, result.length_after)) == "(0.0, 0.0)"


# --- caps turn with their part ([22]) ------------------------------------------------------------


def _decoupled_ic(*extra: str, x: float = 25) -> tuple[str, ...]:
    """U1 at (x, 20) with C1 (100n, facing pin 8) and C2 (47u bulk) 5 mm to its left, P5 (+5V) 10 mm right.

    The +5V airwire from the caps to P5 runs along y 20 and crosses the SIG airwire from U1 pin 1 down to S1;
    turning U1 half a turn puts pin 8 on the right and clears the crossing.
    """
    return (
        ic("U1", x, 20),
        cap("C1", x - 5, 20, "100n", flip=True),
        cap("C2", x - 5, 23, "47u"),
        part("P5", x + 10, 20, pad("1", 0, 0, "+5V")),
        part("S1", x, 15, pad("1", 0, 0, "SIG")),
        *extra,
    )


def _pin_gap(geometry_text: str, cap_ref: str, cap_pad: str) -> float:
    geometry = read_board(geometry_text)
    pin = next(p.centre for p in geometry.footprint("U1").pads if p.number == "8")
    supply = next(p.centre for p in geometry.footprint(cap_ref).pads if p.number == cap_pad)
    return hypot(supply.x - pin.x, supply.y - pin.y)


def test_an_ic_turned_half_a_turn_takes_its_decoupling_and_bulk_caps_along() -> None:
    parts = _decoupled_ic()
    before = board(*parts)
    placer = Placer(before)
    result = placer.untangle()
    assert "U1" in result.turned
    assert {"C1", "C2"} <= set(result.turned)
    assert result.caps_along == ("C1", "C2")
    assert result.crossings_after < result.crossings_before
    after = placer.text()
    for cap_ref, supply_pad in (("C1", "1"), ("C2", "1")):
        assert abs(_pin_gap(after, cap_ref, supply_pad) - _pin_gap(before, cap_ref, supply_pad)) < 1e-6
    assert _pin_gap(after, "C1", "1") < 3.0
    # The plan scored the board the text now holds, caps moved.
    measured = ratsnest(read_board(after), exclude=set(result.excluded_nets))
    assert (measured.crossings, round(measured.length, 6)) == (result.crossings_after, result.length_after)
    assert [f for f in lint_board(read_board(after)) if f.rule.startswith("courtyard")] == []


def test_a_turn_whose_caps_would_land_on_another_part_is_not_made() -> None:
    # W1 stands where C1 would go after U1's half turn.
    result = Placer(board(*_decoupled_ic(wall("W1", 28, 18.5, 32, 21.5)))).untangle()
    assert "U1" not in result.turned
    assert "U1" in result.no_room


def test_a_turn_whose_caps_would_land_off_the_board_is_not_made() -> None:
    # U1 at x 44: its caps would go to x 49, their courtyards past the edge at x 50.
    result = Placer(board(*_decoupled_ic(x=44))).untangle()
    assert result.crossings_before == 1
    assert "U1" not in result.turned
    assert "U1" in result.no_room


def test_a_locked_cap_keeps_its_ic_from_turning() -> None:
    parts = list(_decoupled_ic())
    parts[1] = parts[1].replace('(layer "F.Cu") (at', '(layer "F.Cu") (locked yes) (at')
    locked = Placer(board(*parts)).untangle()
    assert "U1" not in locked.turned
    assert "U1" in locked.no_room


def test_a_fixed_cap_keeps_its_ic_from_turning() -> None:
    fixed = Placer(board(*_decoupled_ic())).untangle(fixed=("C1",))
    assert "U1" not in fixed.turned
    assert "U1" in fixed.no_room


def test_a_part_on_the_other_side_does_not_block_the_caps() -> None:
    bottom = wall("W1", 28, 18.5, 32, 21.5).replace('(layer "F.Cu")', '(layer "B.Cu")', 1).replace("F.CrtYd", "B.CrtYd")
    result = Placer(board(*_decoupled_ic(bottom))).untangle()
    assert "U1" in result.turned
    assert result.no_room == ()
