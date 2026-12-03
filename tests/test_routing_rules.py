"""Which KiCadRoutingTools runs a route request becomes: scope, per-run rules and their arguments, without KRT."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kicad_skill.domain.routing.rules import (
    Escalation,
    PowerNet,
    RouteAction,
    RouteRequestError,
    RouteRules,
    RouteScope,
    ScopeKind,
    krt_runs,
)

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


def test_undoing_or_rerouting_everything_must_be_asked_for_by_scope() -> None:
    assert krt_runs(RouteAction.UNDO, RouteScope(kind=ScopeKind.ALL), RouteRules()) == (("--undo",),)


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
