"""The routing order's net groups and router runs: supply first and wide, then signals, ground left to the pour."""

from __future__ import annotations

from typing import TYPE_CHECKING

from role_fixtures import board, cap, ic, netlist_file, pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.routing.order import NetGroups, OrderRequest, ground_run, item_nets, net_groups, order_runs
from kicad_skill.domain.routing.rules import PowerNet, RouteRules
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from pathlib import Path


def _board() -> str:
    """A connector and fuse into VIN, a bulk and a small cap on +5V at an IC, a signal pair, a one-pad net."""
    return board(
        part("J1", 5, 5, pad("1", -1, 0, "VIN_RAW"), pad("2", 1, 0, "GND")),
        part("F1", 12, 5, pad("1", -1, 0, "VIN_RAW"), pad("2", 1, 0, "VIN")),
        part("U1", 20, 5, pad("1", -1, 0, "VIN"), pad("2", 1, 0, "GND"), pad("3", 0, 0.5, "+5V")),
        ic("U2", 30, 20),
        cap("C1", 30, 25, "47u"),
        cap("C2", 27, 17, "100n"),
        part("R1", 10, 30, pad("1", -1, 0, "SIG"), pad("2", 1, 0, "LONE")),
        part("R2", 20, 30, pad("1", -1, 0, "SIG"), pad("2", 1, 0, "GNDA")),
    )


def _groups() -> NetGroups:
    geo = read_board(_board())
    return net_groups(geo, derive_roles(geo, given=GivenRoles(power_entry=("J1", "F1", "U1"))))


def test_supply_is_the_chains_nets_and_the_bulk_caps_net_without_ground() -> None:
    assert _groups().supply == ("+5V", "VIN", "VIN_RAW")


def test_ground_is_every_net_named_as_ground() -> None:
    assert _groups().ground == ("GND", "GNDA")


def test_signal_is_the_rest_with_two_pads_or_more() -> None:
    assert _groups().signal == ("SIG",)


def test_a_small_cap_alone_makes_no_supply_net() -> None:
    geo = read_board(board(ic("U2", 30, 20), cap("C2", 27, 17, "100n"), part("R1", 10, 10, pad("1", 0, 0, "+5V"))))
    assert net_groups(geo, derive_roles(geo)).supply == ()


def test_the_supply_pass_comes_first_and_wide_then_the_signals() -> None:
    supply, signal = order_runs(_groups(), RouteRules(), supply_width=0.8)
    assert supply[:4] == ("--nets", "+5V", "VIN", "VIN_RAW")
    widths = supply[supply.index("--power-nets") + 1 : supply.index("--power-nets-widths")]
    assert widths == ("+5V", "VIN", "VIN_RAW")
    assert supply[supply.index("--power-nets-widths") + 1 : supply.index("--power-nets-widths") + 4] == (
        "0.8",
        "0.8",
        "0.8",
    )
    assert signal[:2] == ("--nets", "SIG")
    assert "--power-nets" not in signal


def test_a_power_net_pattern_keeps_its_own_width_in_the_supply_pass() -> None:
    rules = RouteRules(power_nets=(PowerNet("VIN*", 1.2),))
    (supply, _) = order_runs(_groups(), rules, supply_width=0.6)
    names = supply[supply.index("--power-nets") + 1 : supply.index("--power-nets-widths")]
    assert names == ("VIN*", "+5V")


def test_a_pass_with_no_nets_is_left_out() -> None:
    runs = order_runs(NetGroups(supply=(), signal=("A",), ground=("GND",)), RouteRules())
    assert [run[:2] for run in runs] == [("--nets", "A")]
    assert order_runs(NetGroups(supply=(), signal=(), ground=("GND",)), RouteRules()) == ()


def test_a_ground_pass_routes_that_net_alone_at_the_supply_width() -> None:
    run = ground_run("GNDD", OrderRequest(supply_width=0.7))
    assert run[:2] == ("--nets", "GNDD")
    assert run[run.index("--power-nets") + 1 : run.index("--power-nets") + 4] == ("GNDD", "--power-nets-widths", "0.7")


def test_a_ground_pass_keeps_the_sizes_exact_unless_a_neck_is_allowed() -> None:
    exact = ground_run("GNDD", OrderRequest(supply_width=0.7))
    necked = ground_run("GNDD", OrderRequest(supply_width=0.7), neck=True)
    assert exact[exact.index("--escalation") + 1] == "off"
    assert necked[necked.index("--escalation") + 1] == "board"
    assert necked[: necked.index("--escalation")] == exact[: exact.index("--escalation")]


def test_item_nets_reads_the_bracketed_net_whatever_the_language() -> None:
    assert item_nets(["Pad 4 [GNDD] of U2 on F.Cu", "Zone [GNDA] auf B.Cu", "Track on F.Cu"]) == {"GNDD", "GNDA"}


def test_item_nets_reads_a_name_with_brackets_of_its_own_whole() -> None:
    assert item_nets(["Pad 1 [GND[1]] of U2, Track [A]", "Pad 2 [GND]"]) == {"GND[1]", "A", "GND"}


def test_the_block_groups_are_judged_by_what_the_caller_named_and_by_nothing_without_it(tmp_path: Path) -> None:
    geo = read_board(_board())
    assert OrderRequest().block_reading(geo) is None
    told = OrderRequest(given=GivenRoles(blocks={"R1": "in"})).block_reading(geo)
    assert told is not None
    assert (told.blocks["R1"], told.from_netlist) == ("in", False)
    netlist = parse_netlist(netlist_file(tmp_path / "b.net", {"R1": "in"}).read_text(encoding="utf-8"))
    listed = OrderRequest(netlist=netlist).block_reading(geo)
    assert listed is not None and listed.from_netlist
