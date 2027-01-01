"""The routing operations the CLI and the MCP server share: build the router, route, undo, re-route.

Every operation that changes a board asks the write guard first, before the router is even
built, so a board open in KiCad or holding uncommitted work is refused at once. The router runs
on a copy (:func:`kicad_skill.adapters.krt.router.route_copy`), and KiCad's DRC checks that copy
beside the board's own project and rules (zones refilled for the check only). Only a complete
result replaces the board, through the guard: a route or re-route is written when every run
exited 0 and the DRC shows no unconnected item and no error. An incomplete result is written
only when the caller asks for it (``keep_partial``); an undo, which leaves its nets unconnected
by design, is written once its run succeeded. The outcome says which nets' copper changed, or
would have changed when nothing was written.

Routed blocks stay whole: a broken block group is refused before the router is built, the copy the
router gets has all of a block's copper locked, no undo takes in a net a block holds, not a re-route's either, which
then routes that net with the others (:mod:`kicad_skill.adapters.operations.held_nets`), and no result that lost any of
a block is written, ``keep_partial`` or not.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_cli.checks import drc, refill_and_check
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import PROJECT_SUFFIXES, route_copy
from kicad_skill.adapters.krt.settings import SECTION, krt_settings
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.held_nets import left_nets, loose_ends, undo_plan
from kicad_skill.adapters.operations.kept_cooling import ReroutedCooling, rerouted_cooling
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, write_data
from kicad_skill.adapters.operations.routing_results import (
    DrcSummary,
    KrtBuildData,
    KrtRunData,
    LeftOutData,
    NetChange,
    OrderData,
    PowerNetData,
    RouteData,
    RouteRulesData,
)
from kicad_skill.domain.board import board_netlist
from kicad_skill.domain.check.report import Severity
from kicad_skill.domain.check.severities import with_open_links_reported
from kicad_skill.domain.pcb.block_copper import with_locked_blocks
from kicad_skill.domain.pcb.cooling import cooling_rules
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.zones import without_fills
from kicad_skill.domain.routing.copper import NetCopper, changed_nets, net_copper
from kicad_skill.domain.routing.krt import KrtSourceError
from kicad_skill.domain.routing.rules import RouteAction, ScopeKind, component_power_nets

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.provision import ProvisionResult
    from kicad_skill.adapters.krt.router import RoutedBoard
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Skipped, WriteData
    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.routing.rules import RouteRequest, RouteRules

__all__ = [
    "KEEP_PARTIAL_HINT",
    "RouteRun",
    "build_data",
    "drc_summary",
    "filled_anew",
    "finish_route",
    "route_board",
    "route_setup",
    "routed_drc",
    "run_failure",
    "settings_from_config",
    "stage_board",
    "stage_to_compare",
]

#: How a caller asks for an incomplete route to be written anyway, on the CLI and over MCP.
KEEP_PARTIAL_HINT = "pass --keep-partial (MCP: keep_partial=true) to write it anyway"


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
        patches=[patch.name for patch in manifest.applied],
        left_out=[
            LeftOutData(name=left.patch.name, cause=left.cause, reason=left.reason) for left in manifest.left_out
        ],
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
class RouteRun:
    """One request and what came of it: the router build, the runs, and the board's copper before.

    Attributes:
        request: what was asked for.
        built: the router build.
        routed: the runs, and the board they made.
        before: each net's copper on the board as it was.
        text: the board as it was, whose routed blocks have to be whole on the new one; ``""`` checks none.
        skipped: what the outcome names as left out, whatever comes of the run.
        joined: the nets a re-route routes without an undo, as KiCad shows their names; what the outcome then names as
            their loose copper is on ``text`` too.
    """

    request: RouteRequest
    built: ProvisionResult
    routed: RoutedBoard
    before: Mapping[str, NetCopper]
    text: str = ""
    skipped: tuple[Skipped, ...] = ()
    joined: frozenset[str] = frozenset()

    @property
    def command(self) -> str:
        return _command(self.request.action)


def _clean(summary: DrcSummary) -> bool:
    return summary.unconnected == 0 and summary.errors == 0


def _answer(routing: RouteRun, summary: DrcSummary | None) -> Answer:
    if not routing.routed.ok or summary is None:
        return Answer.NO
    if routing.request.action is RouteAction.UNDO:
        return Answer.YES
    return Answer.YES if _clean(summary) else Answer.NO


def _held_back(action: RouteAction, summary: DrcSummary, *, keep_partial: bool) -> str:
    """Why a finished result is not written, or ``""`` when it is.

    An undo leaves its nets unconnected by design, so the DRC does not hold it back.
    """
    if action is RouteAction.UNDO or keep_partial or _clean(summary):
        return ""
    return f"not written: {summary.unconnected} unconnected, {summary.errors} errors; {KEEP_PARTIAL_HINT}"


def _failed_run(routed: RoutedBoard) -> str:
    failed = next(run for run in routed.runs if run.returncode != 0)
    return f"not written: route.py run {len(routed.runs)} ({' '.join(failed.args)}) exited {failed.returncode}"


def run_failure(data: RouteData) -> str:
    """Why a routing has no DRC to judge: which router run failed, and the last line that run printed."""
    last = next((line for run in data.runs if run.returncode != 0 for line in reversed(run.log.splitlines())), "")
    return f"{data.not_written}: {last}" if last else data.not_written


def stage_board(pcb: Path, folder: Path, text: str) -> Path:
    """``text`` as ``pcb`` under the board's own name in ``folder``, beside copies of its project files."""
    for suffix in PROJECT_SUFFIXES:
        source = pcb.with_suffix(suffix)
        if suffix != pcb.suffix and source.is_file():
            shutil.copyfile(source, folder / source.name)
    staged = folder / pcb.name
    staged.write_text(text, encoding="utf-8")
    return staged


def stage_to_compare(pcb: Path, folder: Path, text: str) -> Path:
    """:func:`stage_board`, with open links reported even where the project of ``pcb`` ignores them.

    For every check that tells whether one board is better than another, or whether copper connects: KiCad leaves out
    what a project ignores, and a result that opens links would then count as good as the board it came from. Only the
    staged project says otherwise; the user's stays, and a board file holds no severity.
    """
    staged = stage_board(pcb, folder, text)
    given = project_text(staged)
    if given is not None and (reported := with_open_links_reported(given)) != given:
        staged.with_suffix(".kicad_pro").write_text(reported, encoding="utf-8")
    return staged


def _routed_report(pcb: Path, content: bytes) -> DrcReport:
    """KiCad's DRC of ``content`` as ``pcb`` would hold it: beside a copy of the board's own project and rules."""
    with tempfile.TemporaryDirectory(prefix="kicad_skill_routed_") as tmp:
        folder = Path(tmp)
        for suffix in PROJECT_SUFFIXES:
            source = pcb.with_suffix(suffix)
            if suffix != pcb.suffix and source.is_file():
                shutil.copyfile(source, folder / source.name)
        staged = folder / pcb.name
        staged.write_bytes(content)
        return drc(staged, schematic_parity=False, refill_zones=True)


def filled_anew(pcb: Path, content: bytes) -> bytes:
    """``content`` as ``pcb`` would hold it with every zone filled by KiCad: cooling copper laid anew is unfilled, and
    the old fills would give its vias their net when the board is opened."""
    with tempfile.TemporaryDirectory(prefix="kicad_skill_filled_") as tmp:
        staged = stage_board(pcb, Path(tmp), without_fills(content.decode("utf-8")))
        refill_and_check(staged)
        return staged.read_bytes()


def routed_drc(pcb: Path, content: bytes) -> DrcSummary:
    """The counts of KiCad's DRC of ``content`` as ``pcb`` would hold it, to compare boards by.

    It runs beside a copy of the board's own project and rules, with open links reported (:func:`stage_to_compare`).
    """
    with tempfile.TemporaryDirectory(prefix="kicad_skill_scored_") as tmp:
        staged = stage_to_compare(pcb, Path(tmp), content.decode("utf-8"))
        return drc_summary(drc(staged, schematic_parity=False, refill_zones=True))


def _power_nets(board_text: str, request: RouteRequest) -> tuple[str, ...]:
    """The nets of a components scope's parts that its power-net patterns add (none for another scope)."""
    patterns = request.power_patterns
    if not patterns:
        return ()
    return component_power_nets(board_netlist(board_text), request.scope.names, patterns)


def route_board(
    board: str | Path,
    *,
    request: RouteRequest,
    settings: KrtSettings,
    force: bool = False,
    keep_partial: bool = False,
) -> Outcome:
    """Carry out ``request`` (route, undo or re-route its scope) on ``board`` and write the result through the guard.

    A route or re-route is written only when every run succeeded and KiCad's DRC of the routed
    copy shows no unconnected item and no error; otherwise the board stays as it was, the
    answer is ``no`` and ``data.not_written`` says why, while ``data.changed_nets`` and
    ``data.drc`` describe the result that was held back. ``keep_partial`` writes such a result
    anyway, through the guard, and the answer stays ``no``. An undo is written once its run
    succeeded and answers ``yes``. A failed run writes nothing.

    An undo leaves the nets a routed block holds as they are and names them in ``skipped``, as it does a net the user
    locked. A re-route undoes none of their copper either, names them the same way and routes them with the others;
    ``skipped`` then names what copper of them, outside the blocks, ends on nothing. A result on which a routed block is
    not whole is never written.

    A re-route keeps the thermal vias of every heat part. With a components scope it lays the cooling copper of a heat
    part named there anew when that no longer fits the place the part stands at
    (:func:`~kicad_skill.adapters.operations.kept_cooling.rerouted_cooling`), and KiCad then fills the zones of the
    written board.

    With a components scope, each of the parts' nets that a power-net pattern matches (the
    request's :attr:`~kicad_skill.domain.routing.rules.RouteRequest.power_patterns`) is undone and
    routed too, the whole net: KiCadRoutingTools leaves GND/VCC/VDD-like nets out of a component
    scope otherwise.

    Args:
        board: the ``.kicad_pcb``.
        request: what to do, to which nets, under which rules.
        settings: the router build to use.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).
        keep_partial: write a route or re-route that left nets unconnected or DRC errors.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, a block group of it is broken, or routed blocks hold
            every net of an undo.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: the DRC after the write could not run or be read.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_command(request.action), answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    text = read.text
    unchecked = require_intact_groups(text, None)
    plan = undo_plan(text, request, _power_nets(text, request))
    reroute = request.action is RouteAction.REROUTE
    names = request.scope.names if request.scope.kind is ScopeKind.COMPONENTS else ()
    project = project_text(pcb)
    clearances = net_clearances(project)
    cooling = ReroutedCooling(text, clearances)
    if reroute:
        cooling = rerouted_cooling(text, names, clearances, cooling_rules(project))
    locked = with_locked_blocks(cooling.text)
    staged = read.content if locked == text else locked.encode("utf-8")
    built = provision(settings)
    before = net_copper(text)
    routed = route_copy(built.installation, pcb, plan.runs, content=staged, after_run=cooling.after_run)
    if cooling.moved and routed.board is not None:
        finished = cooling.finished(routed.board.decode("utf-8"))
        routed = replace(routed, board=filled_anew(pcb, finished.encode("utf-8")))
    short = cooling.shortfalls(routed.board.decode("utf-8")) if routed.board is not None else ()
    skipped = (*unchecked, *plan.skipped, *left_nets(cooling.left), *short)
    routing = RouteRun(
        request=request, built=built, routed=routed, before=before, text=text, skipped=skipped, joined=plan.joined
    )
    return finish_route(read, routing, force=force, keep_partial=keep_partial)


@dataclass(frozen=True)
class _Result:
    """What came of a request on the board: the copper after, the DRC, the write, or why there was none."""

    after: Mapping[str, NetCopper]
    drc: DrcSummary | None = None
    write: WriteData | None = None  # a refused one too
    not_written: str = ""
    order: OrderData | None = None


def finish_route(
    read: BoardAsRead, routing: RouteRun, *, force: bool, keep_partial: bool, order: OrderData | None = None
) -> Outcome:
    """Check the routed copy with KiCad's DRC and write it through the guard when it may be written (module text).

    Args:
        read: the board as it was read, which the routing started from.
        routing: the request, the router build, the runs and the board they produced.
        force: overwrite a board with uncommitted changes.
        keep_partial: write a result that left items unconnected or DRC errors.
        order: what an ordered ``route all`` adds to the report.
    """
    pcb = read.path
    routed = routing.routed.board
    if routed is None:
        result = _Result(after=routing.before, not_written=_failed_run(routing.routed), order=order)
        data = _route_data(pcb, routing, result)
        return Outcome(command=routing.command, answer=Answer.NO, data=data, skipped=routing.skipped)
    report = _routed_report(pcb, routed)
    summary = drc_summary(report)
    skipped = (*routing.skipped, *loose_ends(report, routing.text, routing.joined))
    after = routed.decode("utf-8")
    result = _Result(
        after=net_copper(after),
        drc=summary,
        # the blocks first: keep_partial, which the other reason names as the way on, does not lift this one
        not_written=blocks_not_whole(routing.text, after)
        or _held_back(routing.request.action, summary, keep_partial=keep_partial),
        order=order,
    )
    if not result.not_written:
        done = write_board(read, routed, force=force)  # refused when the board changed state while the router ran
        skipped = (*skipped, *done.skipped)
        result = replace(result, write=done.data, not_written=done.not_written)
    answer = _answer(routing, summary) if result.write is not None and result.write.written else Answer.NO
    data = _route_data(pcb, routing, result)
    return Outcome(command=routing.command, answer=answer, data=data, skipped=skipped)


def _route_data(pcb: Path, routing: RouteRun, result: _Result) -> RouteData:
    after = result.after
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
        drc=result.drc,
        write=result.write,
        not_written=result.not_written,
        seconds=routing.routed.seconds,
        order=result.order,
    )
