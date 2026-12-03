"""The routing operations the CLI and the MCP server share: build the router, route, undo, re-route.

Every operation that changes a board asks the write guard first, before the router is even
built, so a board open in KiCad or holding uncommitted work is refused at once. The router runs
on a copy (:func:`kicad_skill.adapters.krt.router.route_copy`); only a complete result replaces
the board, through the guard. The outcome says which nets' copper changed, and KiCad's DRC of
the written board (zones refilled for the check only) says whether everything is connected.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import route_copy
from kicad_skill.adapters.krt.settings import SECTION, krt_settings
from kicad_skill.adapters.operations.inputs import existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, write_data
from kicad_skill.adapters.operations.routing_results import (
    DrcSummary,
    KrtBuildData,
    KrtRunData,
    NetChange,
    PowerNetData,
    RouteData,
    RouteRulesData,
)
from kicad_skill.domain.check.report import Severity
from kicad_skill.domain.routing.copper import NetCopper, changed_nets, net_copper
from kicad_skill.domain.routing.krt import KrtSourceError
from kicad_skill.domain.routing.rules import RouteAction

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.provision import ProvisionResult
    from kicad_skill.adapters.krt.router import RoutedBoard
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import WriteData
    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.routing.rules import RouteRequest, RouteRules

__all__ = ["build_data", "drc_summary", "route_board", "route_setup", "settings_from_config"]


def settings_from_config(config_section: object) -> KrtSettings:
    """The router settings in a configuration's ``[krt]`` section (``None`` or absent: the defaults).

    Raises:
        KrtSourceError: the section is not a table, or a key in it is unknown or mistyped.
    """
    if config_section is None:
        return krt_settings({})
    if not isinstance(config_section, Mapping):
        raise KrtSourceError(f"[{SECTION}] must be a table, got {type(config_section).__name__}")
    # A configuration table is read from TOML, JSON or the environment: its keys are strings.
    table = cast("Mapping[object, object]", config_section)
    return krt_settings({str(key): value for key, value in table.items()})


def build_data(result: ProvisionResult) -> KrtBuildData:
    """The router build of ``result`` as reported data."""
    manifest = result.installation.manifest
    return KrtBuildData(
        root=str(result.installation.root),
        repository=manifest.repository,
        commit=manifest.commit,
        patches=[patch.name for patch in manifest.patches],
        python_version=manifest.python_version,
        module_version=manifest.module.version,
        module_sha256=manifest.module.sha256,
        reused=result.reused,
        seconds=result.seconds,
        rebuilt_because=result.rebuilt_because,
    )


def route_setup(*, settings: KrtSettings, env: Mapping[str, str] = os.environ) -> Outcome:
    """Build the router the settings pin, or find the build already made; the answer is always yes.

    Raises:
        KrtSourceError: a setting is invalid.
        ToolMissingError: git, uv, cargo or rustc is missing.
        KrtBuildError: a build step failed.
    """
    return Outcome(command="route setup", answer=Answer.YES, data=build_data(provision(settings, env=env)))


def _rules_data(rules: RouteRules) -> RouteRulesData:
    return RouteRulesData(
        track_width=rules.track_width,
        clearance=rules.clearance,
        via_size=rules.via_size,
        via_drill=rules.via_drill,
        power_nets=[PowerNetData(pattern=p.pattern, width=p.width) for p in rules.power_nets],
        escalation=rules.escalation,
        rip_existing=list(rules.rip_existing),
    )


def drc_summary(report: DrcReport) -> DrcSummary:
    """The counts a routing result needs from KiCad's DRC report."""
    rated = [v for v in report.violations if v.severity in (Severity.ERROR, Severity.WARNING)]
    by_type: dict[str, int] = {}
    for violation in rated:
        if violation.severity is Severity.ERROR:
            by_type[violation.type] = by_type.get(violation.type, 0) + 1
    return DrcSummary(
        unconnected=len(report.unconnected_items),
        errors=sum(by_type.values()),
        warnings=sum(1 for v in rated if v.severity is Severity.WARNING),
        errors_by_type=dict(sorted(by_type.items())),
    )


def _change(net: str, old: NetCopper, new: NetCopper) -> NetChange:
    return NetChange(
        net=net,
        tracks_before=old.tracks,
        tracks_after=new.tracks,
        vias_before=old.vias,
        vias_after=new.vias,
        widths_before=list(old.widths),
        widths_after=list(new.widths),
        length_before_mm=round(old.length_mm, 4),
        length_after_mm=round(new.length_mm, 4),
    )


def _changes(before: Mapping[str, NetCopper], after: Mapping[str, NetCopper]) -> list[NetChange]:
    return [
        _change(net, before.get(net, NetCopper()), after.get(net, NetCopper())) for net in changed_nets(before, after)
    ]


def _command(action: RouteAction) -> str:
    """``route`` for a route, ``route undo`` and ``route reroute`` for the others."""
    return "route" if action is RouteAction.ROUTE else f"route {action.value}"


@dataclass(frozen=True)
class _Routing:
    """One request and what came of it: the router build, the runs, and the board's copper before."""

    request: RouteRequest
    built: ProvisionResult
    routed: RoutedBoard
    before: Mapping[str, NetCopper]

    @property
    def command(self) -> str:
        return _command(self.request.action)


def _answer(routing: _Routing, summary: DrcSummary | None) -> Answer:
    if not routing.routed.ok:
        return Answer.NO
    if routing.request.action is RouteAction.UNDO:
        return Answer.YES
    clean = summary is not None and summary.unconnected == 0 and summary.errors == 0
    return Answer.YES if clean else Answer.NO


def route_board(
    board: str | Path,
    *,
    request: RouteRequest,
    settings: KrtSettings,
    force: bool = False,
) -> Outcome:
    """Carry out ``request`` (route, undo or re-route its scope) on ``board`` and write the result through the guard.

    The answer is ``yes`` when every run succeeded and, for a route or re-route, the written
    board has no unconnected item and no DRC error; an undo answers ``yes`` once its run succeeded.
    A failed run writes nothing.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: the DRC after the write could not run or be read.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_command(request.action), answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    built = provision(settings)
    before = net_copper(read_text(pcb))
    routed = route_copy(built.installation, pcb, request.runs())
    routing = _Routing(request=request, built=built, routed=routed, before=before)
    return _finish(pcb, routing, force=force)


def _finish(pcb: Path, routing: _Routing, *, force: bool) -> Outcome:
    write, after, summary = None, routing.before, None
    if routing.routed.board is not None:
        try:
            done = guarded_write(pcb, routing.routed.board, force=force)
        except WriteRefusedError as refused:  # the board changed state while the router ran
            return Outcome(
                command=routing.command, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision))
            )
        write = write_data(done.decision, done.summary)
        after = net_copper(routing.routed.board.decode("utf-8"))
        summary = drc_summary(drc(pcb, schematic_parity=False, refill_zones=True))
    return Outcome(
        command=routing.command, answer=_answer(routing, summary), data=_route_data(pcb, routing, after, write, summary)
    )


def _route_data(
    pcb: Path, routing: _Routing, after: Mapping[str, NetCopper], write: WriteData | None, summary: DrcSummary | None
) -> RouteData:
    changes = _changes(routing.before, after)
    changed = {change.net for change in changes}
    return RouteData(
        board=str(pcb),
        action=routing.request.action,
        scope=routing.request.scope.kind,
        names=list(routing.request.scope.names),
        rules=_rules_data(routing.request.rules),
        krt=build_data(routing.built),
        runs=[KrtRunData(args=list(r.args), returncode=r.returncode, log=r.log) for r in routing.routed.runs],
        changed_nets=changes,
        unchanged_nets=sum(1 for net in after if net and net not in changed),
        drc=summary,
        write=write,
        seconds=routing.routed.seconds,
    )
