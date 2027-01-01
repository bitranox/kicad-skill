"""The unrouted placement key on hand-written boards: what each field counts, what it leaves out, how keys compare.

Every board is role_fixtures' 50 x 40 mm rectangle; each part has a 4 x 2 mm courtyard. Each test that relies on
a lint finding asserts the finding first, so a fixture that stops producing it fails as a fixture, not as the key.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from role_fixtures import board, filled, ic, pad, part, track, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.placement_key import PlacementKey, is_routed, placement_key
from kicad_skill.domain.pcb.roles import derive_roles


def _labelled(ref: str, x: float, y: float, *, label_y: float) -> str:
    """A part with one pad on net A at its centre and its reference shown on the silkscreen ``label_y`` mm below."""
    return (
        f'\t(footprint "Lib:X" (layer "F.Cu") (at {x} {y})'
        f' (property "Reference" "{ref}" (at 0 {label_y}) (layer "F.SilkS")'
        " (effects (font (size 1 1) (thickness 0.15))))"
        f' (attr smd) (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) {pad("1", 0, 0, "A")})'
    )


def _crossing(net: str) -> tuple[str, ...]:
    """Net A from (10, 10) to (30, 30) and ``net`` from (10, 30) to (30, 10): the two airwires cross."""
    return (
        part("R1", 10, 10, pad("1", 0, 0, "A")),
        part("R2", 30, 30, pad("1", 0, 0, "A")),
        part("R3", 10, 30, pad("1", 0, 0, net)),
        part("R4", 30, 10, pad("1", 0, 0, net)),
    )


def _wire(end_x: float) -> tuple[str, ...]:
    """Net A along y = 20 from x = 10 to ``end_x``."""
    return part("R1", 10, 20, pad("1", 0, 0, "A")), part("R2", end_x, 20, pad("1", 0, 0, "A"))


def test_a_part_off_the_board_and_an_overlap_are_refused_and_not_counted_again_among_the_errors() -> None:
    geo = read_board(board(part("R1", 49, 20), part("R2", 20, 30), part("R3", 23, 30), ic("U1", 30, 10)))
    roles = derive_roles(geo)
    found = sorted(f.rule for f in lint_board(geo, roles=roles) if f.severity == "error")
    assert found == ["courtyard-outside-board", "courtyard-overlap", "decoupling-missing"]
    key = placement_key(geo, roles=roles)
    assert (key.refused, key.lint_errors) == (2, 1)


def test_the_role_rules_count_only_when_roles_are_given() -> None:
    geo = read_board(board(ic("U1", 30, 10)))
    assert placement_key(geo).lint_errors == 0
    assert placement_key(geo, roles=derive_roles(geo)).lint_errors == 1


def test_a_part_named_as_overhanging_is_not_refused() -> None:
    geo = read_board(board(part("R1", 49, 20)))
    assert (placement_key(geo).refused, placement_key(geo, overhang={"R1"}).refused) == (1, 0)


def test_the_label_warnings_are_left_out_and_every_other_warning_counts() -> None:
    geo = read_board(
        board(
            _labelled("R1", 25, 20, label_y=0),
            _labelled("R2", 25, 10, label_y=30),
            part("R3", 2.5, 30, pad("1", -1, 0, "B")),
        )
    )
    warned = sorted(f.rule for f in lint_board(geo) if f.severity == "warning")
    assert warned == [
        "pad-edge-distance",
        "reference-outside-board",
        "reference-over-courtyard",
        "reference-over-pad",
    ]
    assert placement_key(geo).lint_warnings == 1


def test_crossing_signal_nets_count_one_crossing_both_lengths_and_no_warning() -> None:
    geo = read_board(board(*_crossing("SIG")))
    assert [(f.rule, f.severity) for f in lint_board(geo)] == [("airwire-crossings", "info")]
    key = placement_key(geo)
    assert (key.crossings, key.airwire_mm, key.lint_warnings) == (1, 56.57, 0)


@pytest.mark.parametrize("ground", ["GND", "/power/AGND", "VSS"])
def test_a_net_named_as_ground_is_left_out_of_the_crossings_and_the_length(ground: str) -> None:
    key = placement_key(read_board(board(*_crossing(ground))))
    assert (key.crossings, key.airwire_mm) == (0, 28.28)


def test_a_net_the_roles_name_as_ground_is_left_out_though_its_name_says_nothing() -> None:
    geo = read_board(board(*_crossing("SIG")))
    roles = replace(derive_roles(geo), grounds=frozenset({"SIG"}))
    key = placement_key(geo, roles=roles)
    assert (key.crossings, key.airwire_mm) == (0, 28.28)


def test_lengths_less_than_0_005_mm_apart_compare_equal_and_0_02_mm_apart_do_not() -> None:
    keys = {end: placement_key(read_board(board(*_wire(end)))).key() for end in (30.0, 30.001, 30.004, 30.02)}
    assert keys[30.0] == keys[30.001] == keys[30.004]
    assert keys[30.02] > keys[30.0]


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        (PlacementKey(0, 9, 9, 9, 999.0), PlacementKey(1, 0, 0, 0, 0.0)),
        (PlacementKey(0, 0, 9, 9, 999.0), PlacementKey(0, 1, 0, 0, 0.0)),
        (PlacementKey(0, 0, 0, 9, 999.0), PlacementKey(0, 0, 1, 0, 0.0)),
        (PlacementKey(0, 0, 0, 0, 999.0), PlacementKey(0, 0, 0, 1, 0.0)),
        (PlacementKey(0, 0, 0, 0, 1.0), PlacementKey(0, 0, 0, 0, 1.01)),
    ],
)
def test_each_field_of_the_key_outweighs_every_field_after_it(better: PlacementKey, worse: PlacementKey) -> None:
    assert better.key() < worse.key()


@pytest.mark.parametrize(
    ("item", "routed"),
    [
        (part("R1", 10, 10, pad("1", 0, 0, "A")), False),
        (track("A", (10, 10), (20, 10)), True),
        (via(20, 20, "A"), True),
        (filled("F.Cu", (0, 0, 50, 40)), False),
    ],
    ids=["part", "track", "via", "pour"],
)
def test_a_board_is_routed_when_it_holds_a_track_or_a_via_and_a_pour_alone_does_not_count(
    item: str, routed: bool
) -> None:
    assert is_routed(read_board(board(item))) is routed
