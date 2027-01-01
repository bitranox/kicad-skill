"""What is said of a net without a way: what bars its pads, the bare copper round a screw hole above all."""

from __future__ import annotations

from test_pcb_redraw_problem import board, keepout, screw, smd, tht

from kicad_skill.domain.pcb.redraw_problem import RedrawProblem, RedrawRules, redraw_problem
from kicad_skill.domain.pcb.redraw_refusal import barred_pads, unfinished


def problem(*items: str) -> RedrawProblem:
    return redraw_problem(board(*items), None, RedrawRules())


def test_a_pad_in_the_bare_copper_of_a_screw_hole_is_named_with_the_hole() -> None:
    near = problem(screw(10, 5), smd("A", 12.6, 5), smd("A", 2, 5))
    assert barred_pads(near, "A") == ("pad R12.6_5.1 lies in the bare copper round the screw hole H1",)


def test_a_pad_is_only_barred_when_every_layer_it_is_on_is() -> None:
    on_both = tht("A", 10, 5)
    assert barred_pads(problem(on_both, smd("A", 2, 5), keepout("tracks", layers='"F.Cu"')), "A") == ()
    assert barred_pads(problem(on_both, smd("A", 2, 5), keepout("tracks")), "A") == ("pad J1.1 lies in a keep-out",)


def test_a_keep_out_for_vias_and_a_pad_with_room_bar_nothing() -> None:
    assert barred_pads(problem(smd("A", 10, 5), smd("A", 2, 5), keepout("vias")), "A") == ()


def test_the_reason_names_the_nets_what_bars_them_and_the_pairs() -> None:
    near = problem(screw(10, 5), smd("A", 12.6, 5), smd("A", 2, 5), smd("B", 2, 2), smd("B", 18, 2))
    assert unfinished(near, [], []) == ""
    assert unfinished(near, ["B"], []) == "no way was found for B"
    assert unfinished(near, ["A", "B"], [("B", "C")]) == (
        "no way was found for A (pad R12.6_5.1 lies in the bare copper round the screw hole H1), B; "
        "the tracks of B and C still touch"
    )
