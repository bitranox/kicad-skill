"""Which KiCadRoutingTools runs a route request becomes: scope, per-run rules and their arguments, without KRT."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kicad_skill.domain.routing.rules import (
    Escalation,
    PowerNet,
    RouteAction,
    RouteRequest,
    RouteRequestError,
    RouteRules,
    RouteScope,
    ScopeKind,
    component_power_nets,
    krt_runs,
    power_net_pattern,
)
from kicad_skill.domain.schematic.netlist import Netlist, Part

if TYPE_CHECKING:
    from collections.abc import Callable

NETS = RouteScope(kind=ScopeKind.NETS, names=("LED_MOSI", "N$2"))


def test_routing_every_net_names_no_scope_keeps_sizes_exact_and_rips_nothing() -> None:
    runs = krt_runs(RouteAction.ROUTE, RouteScope(kind=ScopeKind.ALL), RouteRules())
    assert runs == (("--max-ripup", "0", "--escalation", "off", "--no-fix-drc-settings"),)


def test_only_named_nets_may_be_ripped() -> None:
    # KRT rips up to 3 blocking nets by default, outside the scope too, and may not restore them
    # (measured: a re-route of LED_MOSI and N$2 broke RESET). Without rip_existing nothing is ripped.
    (run,) = krt_runs(RouteAction.ROUTE, NETS, RouteRules())
    assert run[run.index("--max-ripup") + 1] == "0"
    (ripping,) = krt_runs(RouteAction.ROUTE, NETS, RouteRules(rip_existing=("SIG*",)))
    assert "--max-ripup" not in ripping


def test_routing_nets_passes_them_after_one_nets_flag() -> None:
    (run,) = krt_runs(RouteAction.ROUTE, NETS, RouteRules())
    assert run[:3] == ("--nets", "LED_MOSI", "N$2")


def test_a_components_nets_are_routed_with_the_component_flag() -> None:
    (run,) = krt_runs(RouteAction.ROUTE, RouteScope(kind=ScopeKind.COMPONENTS, names=("R8", "U*")), RouteRules())
    assert run[:3] == ("--component", "R8", "U*")


def test_every_rule_becomes_its_flag() -> None:
    rules = RouteRules(
        track_width=0.5,
        clearance=0.3,
        via_size=0.8,
        via_drill=0.4,
        power_nets=(PowerNet(pattern="GND", width=0.8), PowerNet(pattern="+5V", width=0.6)),
        escalation=Escalation.BOARD,
        rip_existing=("SIG*",),
    )
    (run,) = krt_runs(RouteAction.ROUTE, NETS, rules)
    args = run[3:]
    assert args == (
        "--track-width", "0.5",
        "--clearance", "0.3",
        "--via-size", "0.8",
        "--via-drill", "0.4",
        "--power-nets", "GND", "+5V",
        "--power-nets-widths", "0.8", "0.6",
        "--rip-existing-nets", "SIG*",
        "--escalation", "board",
        "--no-fix-drc-settings",
    )  # fmt: skip


def test_undo_removes_the_scopes_copper_and_takes_no_rules() -> None:
    assert krt_runs(RouteAction.UNDO, NETS, RouteRules(track_width=0.5)) == (("--nets", "LED_MOSI", "N$2", "--undo"),)


def test_a_reroute_is_an_undo_then_a_route_of_the_same_scope() -> None:
    undo, route = krt_runs(RouteAction.REROUTE, NETS, RouteRules(track_width=0.5))
    assert undo == ("--nets", "LED_MOSI", "N$2", "--undo")
    assert route[:5] == ("--nets", "LED_MOSI", "N$2", "--track-width", "0.5")


def test_undoing_everything_names_every_net_since_the_router_undoes_no_scope_it_was_not_given() -> None:
    everything = RouteScope(kind=ScopeKind.ALL)
    undo = ("--nets", "*", "--undo")
    assert krt_runs(RouteAction.UNDO, everything, RouteRules()) == (undo,)
    route = krt_runs(RouteAction.ROUTE, everything, RouteRules())
    assert "--nets" not in route[0]
    assert krt_runs(RouteAction.REROUTE, everything, RouteRules()) == (undo, *route)


def test_a_net_name_starting_with_a_dash_is_passed_as_a_pattern_argparse_cannot_mistake_for_a_flag() -> None:
    (run,) = krt_runs(RouteAction.ROUTE, RouteScope(kind=ScopeKind.NETS, names=("-12V",)), RouteRules())
    assert run[:2] == ("--nets", "[-]12V")


@pytest.mark.parametrize(
    ("scope", "message"),
    [
        (lambda: RouteScope(kind=ScopeKind.NETS), "names at least one net"),
        (lambda: RouteScope(kind=ScopeKind.COMPONENTS, names=("",)), "empty name"),
        (lambda: RouteScope(kind=ScopeKind.ALL, names=("GND",)), "takes no names"),
    ],
)
def test_a_scope_without_names_or_with_empty_ones_is_refused(scope: Callable[[], object], message: str) -> None:
    with pytest.raises(RouteRequestError, match=message):
        scope()


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        (lambda: RouteRules(track_width=0), "track_width must be above 0"),
        (lambda: RouteRules(clearance=-0.1), "clearance must be above 0"),
        (lambda: RouteRules(via_size=0.4, via_drill=0.4), "via_drill .* smaller than via_size"),
        (lambda: PowerNet(pattern="GND", width=0), "width of power net GND must be above 0"),
        (lambda: PowerNet(pattern="", width=0.5), "power net pattern is empty"),
    ],
)
def test_impossible_rules_are_refused(rules: Callable[[], object], message: str) -> None:
    with pytest.raises(RouteRequestError, match=message):
        rules()


GND_PART = Part(ref="R1", value="10k", footprint="R:R", lib_id="", pins={"1": "GND", "2": "A"})
BOARD_NETLIST = Netlist(
    parts={"R1": GND_PART, "R10": Part(ref="R10", value="1k", footprint="R:R", lib_id="", pins={"1": "VCC"})},
    nets={},
)


def test_a_power_pattern_adds_the_components_matching_nets_in_runs_of_their_own() -> None:
    scope = RouteScope(kind=ScopeKind.COMPONENTS, names=("R1",))
    rules = RouteRules(track_width=0.5, power_nets=(PowerNet(pattern="GND", width=0.8),))
    undo, undo_power, route, route_power = krt_runs(RouteAction.REROUTE, scope, rules, power_nets=("GND",))
    assert undo == ("--component", "R1", "--undo")
    assert undo_power == ("--component", "R1", "--nets", "GND", "--undo")
    assert route[:4] == ("--component", "R1", "--track-width", "0.5")
    assert route_power[:6] == ("--component", "R1", "--nets", "GND", "--track-width", "0.5")


def test_without_a_matching_power_net_a_component_scope_keeps_its_single_run() -> None:
    scope = RouteScope(kind=ScopeKind.COMPONENTS, names=("R1",))
    assert krt_runs(RouteAction.UNDO, scope, RouteRules(), power_nets=()) == (("--component", "R1", "--undo"),)


def test_the_power_nets_a_component_scope_adds_are_its_nets_matching_a_pattern() -> None:
    # References match as KiCadRoutingTools matches them: a bare one exactly (R1 is not R10), any
    # case, globs through fnmatch; net patterns match as its power-net widths do (case-sensitive).
    assert component_power_nets(BOARD_NETLIST, ("r1",), ("GND", "VCC")) == ("GND",)
    assert component_power_nets(BOARD_NETLIST, ("R1*",), ("GND", "VCC")) == ("GND", "VCC")
    assert component_power_nets(BOARD_NETLIST, ("R1",), ("gnd", "+5V")) == ()


def test_a_request_takes_its_power_patterns_from_the_rules_and_the_scope_only_for_components() -> None:
    rules = RouteRules(power_nets=(PowerNet(pattern="GND", width=0.8),))
    parts = RouteScope(kind=ScopeKind.COMPONENTS, names=("R1",), power_nets=("VCC*",))
    assert RouteRequest(action=RouteAction.ROUTE, scope=parts, rules=rules).power_patterns == ("VCC*", "GND")
    nets = RouteScope(kind=ScopeKind.NETS, names=("A",))
    assert RouteRequest(action=RouteAction.ROUTE, scope=nets, rules=rules).power_patterns == ()
    with pytest.raises(RouteRequestError, match=r"power nets .* components scope"):
        RouteScope(kind=ScopeKind.NETS, names=("A",), power_nets=("GND",))


def test_an_undo_power_net_may_carry_the_width_the_reroute_uses() -> None:
    assert power_net_pattern("GND=0.6") == "GND"
    assert power_net_pattern("VCC*") == "VCC*"
    assert power_net_pattern("A=B") == "A=B"
