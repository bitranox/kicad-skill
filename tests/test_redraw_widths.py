"""How wide a net of a redrawn board should be, and how wide its tightest passage lets it be drawn."""

from __future__ import annotations

import json

import pytest
from role_fixtures import board, ic, pad, part, track

from kicad_skill.domain.pcb.redraw_problem import RedrawRequest, RedrawRules, redraw_problem
from kicad_skill.domain.pcb.redraw_widths import SupplyWidth, drawn_widths, supply_widths
from kicad_skill.domain.pcb.widen_tracks import WidthCaps

LAYERS = '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'

#: A connector, a fuse and a diode before the regulator U1, whose other side feeds U2; SIG joins two pins.
PARTS = (
    part("J1", 5, 10, pad("1", 0, 0, "VIN_RAW", "passive"), pad("2", 0, 2, "GND", "passive")),
    part("F1", 12, 10, pad("1", -1, 0, "VIN_RAW"), pad("2", 1, 0, "VIN_FUSED")),
    part("D1", 20, 10, pad("1", -1, 0, "VIN_FUSED"), pad("2", 1, 0, "VIN")),
    part("U1", 28, 10, pad("1", -1, 0, "VIN", "power_in"), pad("2", 0, 0, "GND", "power_in"),
         pad("3", 1, 0, "+5V", "power_out")),
    ic("U2", 40, 10),
    part("R1", 40, 20, pad("1", -1, 0, "SIG"), pad("2", 1, 0, "GND")),
)  # fmt: skip


def project(**classes: float) -> str:
    """One net class for each named net, with its track width."""
    named = [{"name": f"C{place}", "track_width": width} for place, width in enumerate(classes.values())]
    patterns = [{"netclass": f"C{place}", "pattern": net} for place, net in enumerate(classes)]
    return json.dumps({"net_settings": {"classes": named, "netclass_patterns": patterns}})


def widths(*items: str, pro: str | None = None, caps: WidthCaps | None = None) -> dict[str, SupplyWidth]:
    return supply_widths(board(*PARTS, *items), pro, caps=caps or WidthCaps())


def wide(net: str, width: float) -> str:
    return track(net, (5, 30), (9, 30)).replace("(width 0.25)", f"(width {width})")


def test_each_supply_net_has_the_width_of_its_role_and_no_other_net_is_one() -> None:
    assert {net: one.wanted for net, one in widths().items()} == {
        "VIN_RAW": 1.2,
        "VIN_FUSED": 1.2,
        "VIN": 1.0,
        "+5V": 0.6,
    }


def test_a_wider_class_or_a_wider_piece_today_is_what_a_net_should_have() -> None:
    found = widths(wide("+5V", 2.0), wide("+5V", 0.4), wide("VIN", 0.3), pro=project(VIN_RAW=1.5, VIN_FUSED=0.8))
    assert {net: one.wanted for net, one in found.items()} == {
        "VIN_RAW": 1.5,
        "VIN_FUSED": 1.2,
        "VIN": 1.0,
        "+5V": 2.0,
    }


def test_no_net_should_be_wider_than_its_cap() -> None:
    found = widths(wide("+5V", 2.5), caps=WidthCaps(default=1.1, patterns=(("+5V", 0.5),)))
    assert (found["+5V"].wanted, found["VIN_RAW"].wanted, found["VIN"].wanted) == (0.5, 1.1, 1.0)


def test_a_net_is_narrow_at_its_class_width_and_never_wider_than_wanted() -> None:
    found = widths(pro=project(VIN_RAW=0.5, VIN=2.0), caps=WidthCaps(default=1.5))
    assert found["VIN_RAW"] == SupplyWidth(1.2, 0.5)
    assert found["VIN"] == SupplyWidth(1.5, 1.5)
    assert found["+5V"] == SupplyWidth(0.6, 0.6)  # without a class nothing says how narrow it may be


@pytest.mark.parametrize(
    ("widest", "drawn"),
    [(4.0, 1.2), (1.3, 1.2), (1.29, 1.15), (0.755, 0.65), (0.1, 1.2), (0.0, 1.2)],
    ids=["room", "just enough", "a little less", "tight", "nothing left", "no way"],
)
def test_a_net_is_drawn_as_wide_as_its_tightest_passage_less_a_grid_step(widest: float, drawn: float) -> None:
    problem = redraw_problem(
        board(LAYERS, *PARTS), None, RedrawRules(), RedrawRequest(nets=("VIN_RAW", "SIG"), widths={"VIN_RAW": 1.2})
    )
    assert [net.name for net in problem.nets] == ["SIG", "VIN_RAW"]
    assert drawn_widths(problem, [4.0, widest]) == {"SIG": 0.3, "VIN_RAW": drawn}
