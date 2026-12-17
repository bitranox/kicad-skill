"""The MCP server: the CLI's KiCad operations as MCP tools over stdin/stdout.

Every tool calls the same operation the CLI command of that name runs
(:mod:`kicad_skill.adapters.operations`) and returns the same envelope the CLI prints under
``--json``: ``{ok, command, answer, data, skipped}``. An operation that could not run (a bad
path, kicad-cli missing or failing) is a tool error whose text names the error's type
(``Error executing tool erc: InputError: ...``; the SDK writes the part before the type).

Writes are on (design decision D4) and go through the write guard: a file open in KiCad is
refused whatever ``force`` says, a tracked file with uncommitted changes is refused unless
``force`` is true, and outside git a ``.bak`` is written first. A refusal is not an error: the
envelope answers ``no`` and its data names the refused write and why.

Built on the official MCP Python SDK; in mcp 2.x its ``FastMCP`` is called ``MCPServer``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from kicad_skill import __init__conf__
from kicad_skill.adapters.krt.router import ROUTE_TIMEOUT
from kicad_skill.adapters.operations import (
    check_netlist_same,
    check_schematic,
    export_bom,
    export_fab_files,
    export_jlc,
    export_netlist,
    fab_options,
    kicad_version,
    refill_zones,
    run_drc,
    run_erc,
    run_jobset,
)
from kicad_skill.adapters.operations.board_area import report_board_area
from kicad_skill.adapters.operations.board_draw import draw_board_routes
from kicad_skill.adapters.operations.board_finish import finish_board_tracks
from kicad_skill.adapters.operations.board_labels import place_board_labels
from kicad_skill.adapters.operations.board_moves import apply_board_moves, moves_request, nearest_board_fit
from kicad_skill.adapters.operations.board_problems import list_board_problems
from kicad_skill.adapters.operations.board_round import round_board_bends
from kicad_skill.adapters.operations.board_steer import steer_board_routes
from kicad_skill.adapters.operations.llm_config import llm_settings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
from kicad_skill.adapters.operations.net_rename import rename_board_net
from kicad_skill.adapters.operations.place_auto import place_board_auto, place_request
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.placement_review import review_placement, review_request
from kicad_skill.adapters.operations.pour_check import check_pours
from kicad_skill.adapters.operations.proposal import MAX_CHANGE_CALLS
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
from kicad_skill.adapters.operations.routing import route_board, route_setup, settings_from_config
from kicad_skill.adapters.operations.routing_inputs import (
    DrawInput,
    FootprintMoveInput,
    MovesInput,
    PlaceAutoInput,
    ReviewPlacementInput,
    RoleFilesInput,
    RouteRequestInput,
    SteerInput,
)
from kicad_skill.adapters.operations.schematic_apply import apply_schematic_review
from kicad_skill.adapters.operations.schematic_review import (
    GENERATOR_FILE,
    ReviewSchematicToolInput,
    project_generator,
    project_review,
    review_schematic,
)
from kicad_skill.domain.check.report import Severity
from kicad_skill.domain.pcb.widen_tracks import DEFAULT_KEEP, parse_cap
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.adapters.operations import Outcome

__all__ = ["READ_TOOLS", "WRITE_TOOLS", "build_server", "serve"]

#: Tools that only read: they never write a file the caller has.
READ_TOOLS = (
    "version",
    "erc",
    "drc",
    "netlist_same",
    "schematic_check",
    "board_pour_check",
    "board_problems",
    "board_nearest_fit",
    "board_area",
)

#: Tools that write files, every design-file write through the write guard.
WRITE_TOOLS = (
    "netlist_export",
    "board_area_render",
    "bom",
    "fab_export",
    "jlc",
    "jobset_run",
    "drc_refill",
    "route_setup",
    "route",
    "route_undo",
    "footprint_move",
    "net_rename",
    "board_place_auto",
    "board_review_placement",
    "board_apply_review",
    "schematic_apply_review",
    "board_apply_moves",
    "board_draw_routes",
    "board_finish_tracks",
    "board_round_bends",
    "board_place_labels",
    "board_steer_routes",
    "schematic_review",
)

INSTRUCTIONS = """KiCad 10 tools through kicad-cli: ERC, DRC, netlist comparison, fab files, BOM, JLC files, jobsets;
routing with KiCadRoutingTools (route_setup builds it once; route, route_undo), footprint_move and net_rename;
board_place_auto places a whole board with KRT's placer, routes every seed and writes the best (place_only:
routes none and writes the seed with the best placement key, for board_review_placement before routing);
board_review_placement lets Claude Code propose part moves in a folder beside the board, never writing the board;
board_apply_review writes what such a folder proposes (trimmed: judged again first, then accept=true writes it);
schematic_check runs ERC and compares a schematic's pins with the netlist and the board;
schematic_review lets Claude Code propose moves and turns of a generated schematic's symbols, labels and blocks, and
moves of part texts and power flags, in a folder beside its root sheet, never writing the sheets; it runs the
generator named in schematic-generator.json beside the root; schematic_apply_review merges such a folder's list into
the sheet-changes.json beside the root and writes the drawing (edited: judged again first, then accept=true writes
it), running only that same generator, which must be the one the review ran;
board_problems, board_area (board_area_render draws it) and board_nearest_fit read a routed board for repair;
board_pour_check checks that each ground net is one piece of copper without its tracks;
board_apply_moves (part and block moves), board_draw_routes (hand-drawn tracks) and board_steer_routes (router passes,
layers, widths, keep-outs) change it and keep the result only when it is better;
board_finish_tracks centres tracks in gaps no pour can fill, then widens the supply tracks into free room while every
ground pour stays whole and keeps 95% of its area; board_round_bends, the last step after routing, makes every 45 and
90 degree bend an arc; board_place_labels places the reference labels of a whole board (or of named parts)
beside their own parts.
To improve part of a board: footprint_move the part, then route with scope "components", its reference
and reroute=true; data.changed_nets names every net whose copper changed and data.drc the result.
Every tool returns {ok, command, answer, data, skipped}; answer is "yes" (clean, same, written) or "no"
(violations, differences, a refused write). skipped names checks that applied but could not run.
Writes go through a guard: a file open in KiCad is always refused; a tracked file with uncommitted changes
is refused unless force=true; outside git a .bak is kept. Paths must exist and be the expected KiCad file."""

_READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)
_WRITE_OUTPUTS = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True)
_WRITE_DESIGN = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)
_WRITE_NEW = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False)
# schematic_review and schematic_apply_review run a program of the project's (its generator file names it) with the
# user's rights: what that program does is not the tool's to bound, so a client is told it may destroy and reaches
# outside the server.
_RUNS_PROJECT_PROGRAM = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
)

#: board_review_placement's text, its bounds formatted from the constants that set them.
_REVIEW_PLACEMENT_TEXT = (
    "Let Claude Code (the claude command, logged in) review a board's placement on a copy and propose part moves: "
    "each list it judges with board judge-moves and keeps is judged again on a fresh copy, and when they make the "
    "placement better a folder <name>.review-<YYYYmmdd-HHMMSS> is written beside the board with changes.json (one "
    "list of moves per judged call), report.json, the judged board and before/after pictures. The board is never "
    "written; data.proposal names the folder (answer yes), or no move made it better (answer no, nothing written). "
    "review.roles names a roles.toml and review.netlist the board's .net, which the agent's board problems, board area "
    "and board judge-moves read (board nearest-fit takes none); the run spends at most review.llm_max_usd (default: "
    "[llm] max_usd in the configuration). The agent stops "
    f"at its timeout ({AGENT_TIMEOUT:.0f} s) or at that cap and proposes what it reached; one that ends with an error "
    "before any judged call is an error, as is a review whose every judged call ended in an error (data.errored and "
    "data.first_error report them otherwise). On a routed board the re-judge routes each kept call's moved parts "
    f"again: up to {MAX_CHANGE_CALLS} kept calls, each router run up to {ROUTE_TIMEOUT:.0f} s."
)

#: schematic_review's text, its bound and file name formatted from the constants that set them.
_SCHEMATIC_REVIEW_TEXT = (
    "Let Claude Code (the claude command, logged in) review how readable a generated schematic is and propose moves "
    "and turns of its symbols, labels and blocks, and moves of part texts and power flags. root is the root .kicad_sch "
    "the generator writes. The tool runs a "
    f"program with the user's rights: only the project's own generator, which {GENERATOR_FILE} beside root names "
    '({"argv": ["python", "attiny/schematic.py", "smd"], "workdir": "../.."}: the program and its arguments, run '
    'without a shell, in workdir relative to that file\'s folder, default "."); without that file the tool refuses. '
    "review.netlist is the board's .net the judged sheets must join the pins of (default: <root>.net beside root); "
    "a relative root or netlist is read against the server's working folder. The generator runs first with the "
    "change list approved so far (sheet-changes.json beside root), whose drawing is the one to beat (a drawing whose "
    "sheets join other pins than the netlist is refused before the agent starts); the agent judges each list it "
    "makes with schematic judge-changes, the list its judge kept last is judged again here, and when it makes the "
    "drawing better and joins the netlist's pins a folder <name>.review-<YYYYmmdd-HHMMSS> is written beside root "
    "with changes.json, report.json, the judged sheets and before/after PDFs. The sheets are never written; "
    "data.proposal names the folder (answer yes), or no list made the drawing better (answer no, nothing written). "
    "The run spends at most review.llm_max_usd (default: [llm] max_usd in the configuration) and "
    f"stops at its timeout ({AGENT_TIMEOUT:.0f} s) or that cap, proposing what it reached; one that ends with an "
    "error before any judged list is an error, as is a review whose every judged list ended in an error."
)

FailOn = Literal["error", "warning"]

# The SDK reads each tool's annotations at run time to build its input schema, so the argument
# models are bound here, at run time, rather than imported for type checking only.
RouteArgs = RouteRequestInput
MoveArgs = FootprintMoveInput
PlaceArgs = PlaceAutoInput
ReviewArgs = ReviewPlacementInput
SchematicReviewArgs = ReviewSchematicToolInput
RoleFilesArgs = RoleFilesInput
MovesArgs = MovesInput
DrawArgs = DrawInput
SteerArgs = SteerInput


def _envelope(action: Callable[[], Outcome]) -> dict[str, Any]:
    """Run ``action`` and return its envelope; a failure becomes a tool error naming its type."""
    try:
        outcome = action()
    except Exception as error:  # the MCP boundary: any failure is reported to the client as a typed tool error
        raise ToolError(f"{type(error).__name__}: {error}") from error
    return outcome.envelope()


def _register_read_tools(server: MCPServer[Any]) -> None:
    @server.tool(annotations=_READ)
    def version() -> dict[str, Any]:
        """Which kicad-cli runs and the KiCad version it reports."""
        return _envelope(kicad_version)

    @server.tool(annotations=_READ)
    def erc(*, schematic: str, fail_on: FailOn = "error") -> dict[str, Any]:
        """KiCad's electrical rules check on a root .kicad_sch; answer no when violations reach fail_on."""
        return _envelope(lambda: run_erc(schematic, fail_on=Severity(fail_on)))

    @server.tool(annotations=_READ)
    def drc(*, board: str, schematic_parity: bool = True, fail_on: FailOn = "error") -> dict[str, Any]:
        """KiCad's design rules check on a .kicad_pcb, compared with <board>.kicad_sch when present; never writes."""
        return _envelope(lambda: run_drc(board, schematic_parity=schematic_parity, fail_on=Severity(fail_on)))

    @server.tool(annotations=_READ)
    def netlist_same(*, first: str, second: str) -> dict[str, Any]:
        """Whether two of .net/.kicad_sch/.kicad_pcb join the same pins, net names ignored."""
        return _envelope(lambda: check_netlist_same(first, second))

    @server.tool(annotations=_READ)
    def schematic_check(*, schematic: str, netlist: str | None = None, fail_on: FailOn = "error") -> dict[str, Any]:
        """ERC, then the schematic's pins against a netlist (default <name>.net) and <name>.kicad_pcb beside it."""
        return _envelope(lambda: check_schematic(schematic, netlist=netlist, fail_on=Severity(fail_on)))

    @server.tool(annotations=_READ)
    def board_pour_check(*, board: str, nets: list[str] | None = None) -> dict[str, Any]:
        """Whether each ground net of a .kicad_pcb is one piece of copper without its tracks (rule 6), judged by
        KiCad's fill and DRC on a copy; never writes. nets: the nets to check, by default every ground net with a
        pour. Answer no when a net's pour pieces only tracks join (data.splits); pads outside every pour of their
        net are listed per net (outside_pour), never a split."""
        return _envelope(lambda: check_pours(board, nets=tuple(nets or ())))

    @server.tool(annotations=_READ)
    def board_problems(*, board: str, files: RoleFilesArgs | None = None) -> dict[str, Any]:
        """Every open problem of a routed .kicad_pcb, errors first; never writes. KiCad refills and checks a copy;
        the list joins its DRC (violations, unconnected items), the placement lint, ground pads the fill leaves cut
        off and parts outside their ground's pour. Each of data.problems has source, kind, severity, message, at
        (mm) and items (parts and pads, U1 and U1.4). files.roles: a roles.toml; files.netlist: the board's .net,
        whose sheet paths name each part's block. Answer yes when no error is open; read it before proposing moves
        for board_apply_moves."""
        return _envelope(lambda: list_board_problems(board, files=files or RoleFilesInput()))

    @server.tool(annotations=_READ)
    def board_nearest_fit(*, board: str, reference: str, x: float, y: float) -> dict[str, Any]:
        """The move that puts a part on the free spot of a .kicad_pcb nearest (x, y) mm (its courtyard centre, y
        down); never writes. The part keeps its side and tries its own angle and a quarter turn. data.move is a move
        for board_apply_moves, which judges the part with its caps again; answer no when no spot is free."""
        return _envelope(lambda: nearest_board_fit(board, reference, (x, y)))

    @server.tool(annotations=_READ)
    def board_area(
        *, board: str, x: float, y: float, radius: float = 8.0, files: RoleFilesArgs | None = None
    ) -> dict[str, Any]:
        """What surrounds (x, y) mm on a .kicad_pcb, in the square of side 2 x radius (at most 50); never writes.
        data.parts: each part whose courtyard reaches in (courtyard centre and box, angle, locked, block, roles such
        as heat source or decoupling for U1.8); data.nets: pads there and counts of tracks, vias and zones; free_mm2:
        the board area no courtyard covers; findings: lint findings there. files.roles: a roles.toml; files.netlist:
        the board's .net, whose sheet paths name each part's block. Read it before proposing moves at a problem's
        place; answer no when the window lies off the board."""
        given = files or RoleFilesInput()
        return _envelope(lambda: report_board_area(board, (x, y), radius=radius, files=given))


def _register_output_tools(server: MCPServer[Any]) -> None:
    @server.tool(annotations=_WRITE_OUTPUTS)
    def netlist_export(*, schematic: str, output: str, force: bool = False) -> dict[str, Any]:
        """Write the netlist kicad-cli exports from a schematic (whole hierarchy) to output."""
        return _envelope(lambda: export_netlist(schematic, output=output, force=force))

    @server.tool(annotations=_WRITE_OUTPUTS)
    def bom(*, source: str, output: str | None = None, force: bool = False) -> dict[str, Any]:
        """Write the BOM of a .kicad_sch or .net as CSV (default fab/<name>_bom.csv beside it)."""
        return _envelope(lambda: export_bom(source, output=output, force=force))

    @server.tool(annotations=_WRITE_OUTPUTS)
    def fab_export(
        *,
        board: str,
        folder: str | None = None,
        netlist: str | None = None,
        positions: bool = False,
        render: Literal["none", "basic", "high"] = "high",
    ) -> dict[str, Any]:
        """Write Gerbers, drill files and their zip, the BOM, the schematic PDF, optional positions, and 3D renders.

        render picks the 3D renders: "high" (ray-traced, minutes on a large board), "basic", or "none"."""
        quality = "basic" if render == "none" else render
        options = fab_options(positions=positions, renders=render != "none", render_quality=quality)
        return _envelope(lambda: export_fab_files(board, folder=folder, netlist=netlist, options=options))

    @server.tool(annotations=_WRITE_OUTPUTS)
    def jlc(
        *, board: str, schematic: str | None = None, folder: str | None = None, lcsc_field: str = "LCSC"
    ) -> dict[str, Any]:
        """Write JLCPCB's BOM and CPL; answer no while parts lack an LCSC number or a position."""
        return _envelope(lambda: export_jlc(board, schematic=schematic, folder=folder, lcsc_field=lcsc_field))

    @server.tool(annotations=_WRITE_OUTPUTS)
    def board_area_render(*, board: str, x: float, y: float, output: str, radius: float = 8.0) -> dict[str, Any]:
        """board_area, and the window drawn as a PNG into output (a .png in an existing folder, overwritten): front
        copper red, back copper blue, silkscreen yellow, courtyards magenta, holes white, a magenta cross at (x, y).
        data.render is the PNG's path; look at it before proposing moves or drawing tracks there."""
        return _envelope(lambda: report_board_area(board, (x, y), radius=radius, render=output))


def _register_design_tools(server: MCPServer[Any]) -> None:
    @server.tool(annotations=_WRITE_DESIGN)
    def jobset_run(
        *, project: str, jobset: str, output: str | None = None, stop_on_error: bool = False, force: bool = False
    ) -> dict[str, Any]:
        """Run a .kicad_jobset on a .kicad_pro. A DRC job that saves the board goes through the write guard;
        command-line jobs (special_execute) run whatever the jobset says and are reported in runs_commands."""
        return _envelope(
            lambda: run_jobset(project, jobset=jobset, output=output, stop_on_error=stop_on_error, force=force)
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def drc_refill(
        *, board: str, schematic_parity: bool = True, fail_on: FailOn = "error", force: bool = False
    ) -> dict[str, Any]:
        """Refill the board's zones, save it through the write guard, then run the DRC on the saved board."""
        return _envelope(
            lambda: refill_zones(board, schematic_parity=schematic_parity, fail_on=Severity(fail_on), force=force)
        )

    @server.tool(annotations=_RUNS_PROJECT_PROGRAM)
    def schematic_apply_review(*, proposal: str, accept: bool = False, force: bool = False) -> dict[str, Any]:
        """Write what a schematic review proposed in the folder proposal beside the root sheet, through the write
        guard. The tool runs a program with the user's rights: only the project's own generator, which
        schematic-generator.json beside the root names, to check the stored sheets reproduce and to judge a changed
        list again. Refused when a sheet, the root's project, the sheet-changes.json beside the root, the approved list,
        the netlist or a file of the generator's command changed since the review, or one was added beside the root
        (data.changed names them). changes.json is merged into the sheet-changes.json beside the root, an entry
        replacing the one of its kind for the same thing (a move or a turn of one unit, a label, a block, a part's
        text, a flag); the
        approved entries changes.json does not name come first, then changes.json in its own order. With the
        entries as the review wrote them and a merge that changes none, the judged sheets, their project, the merged
        list and the receipt are written (answer yes), once the generator, run again with the list they were judged
        with, writes the same files byte for byte (data.reproduced); when it does not, or when the stored key's only
        refusals are stale entries, the list is judged again as below. Otherwise a call without accept runs the
        generator with the merged list and judges it again (entries it finds stale are dropped, data.stale, and the
        rest judged once more): when nothing is refused and it ends better than the drawing as approved, the result
        is stored and the answer is no with data.step "rejudged" and its key; otherwise data.step is "refused" or
        "not-better" and nothing is stored. A call with accept=true then writes the stored result (refused when
        changes.json changed again; judged again and stored for the next accept when the generator no longer draws
        it). When the generator, run twice with the same list, writes different files, nothing can ever be written:
        data.step is "not-reproducible" and data.unreproduced names the files (a generator must draw the same files
        for the same inputs). The command the proposal's report.json stores must equal the generator file's
        (GeneratorDiffersError otherwise, nothing runs), and without that file the tool refuses."""
        return _envelope(lambda: apply_schematic_review(proposal, project_generator, accept=accept, force=force))


def _register_routing_tools(server: MCPServer[Any], krt_section: object, llm_section: object) -> None:
    @server.tool(name="route_setup", annotations=_WRITE_OUTPUTS)
    def build_router() -> dict[str, Any]:
        """Build KiCadRoutingTools from the configured source commit (git, uv and cargo needed; the first build
        takes a minute or more), or find the build already made. route and route_undo build it when needed."""
        return _envelope(lambda: route_setup(settings=settings_from_config(krt_section)))

    @server.tool(annotations=_WRITE_DESIGN)
    def route(*, board: str, request: RouteArgs, force: bool = False, keep_partial: bool = False) -> dict[str, Any]:
        """Route all nets, named nets or the nets of named components on a copy of the board; KiCad's DRC checks the
        copy. reroute=true deletes the scope's copper first. Only a complete result (nothing unconnected, no DRC error)
        is written, through the write guard, and answers yes. Otherwise the board stays as it was, the answer is no,
        data.not_written says why and data.changed_nets what would have changed; keep_partial=true writes it anyway.
        Scope "all" routes in order: supply nets first and wide (request.supply_width), then signals, ground last
        through its pour (the one ground net without a zone pours over the rest), only the ground pads the fill missed
        routed; request.roles (a roles.toml path) names heat parts, which get cooling copper, and the power entry
        chain; request.one_pass=true routes everything in one run instead."""

        def action() -> Outcome:
            built = request.to_request()
            if built.scope.kind is ScopeKind.ALL and built.action is RouteAction.ROUTE and not request.one_pass:
                order = order_request(built.rules, supply_width=request.supply_width, roles_file=request.roles)
                return route_board_ordered(
                    board,
                    order=order,
                    settings=settings_from_config(krt_section),
                    force=force,
                    keep_partial=keep_partial,
                )
            return route_board(
                board, request=built, settings=settings_from_config(krt_section), force=force, keep_partial=keep_partial
            )

        return _envelope(action)

    @server.tool(annotations=_WRITE_DESIGN)
    def route_undo(
        *,
        board: str,
        scope: Literal["nets", "components"],
        names: list[str],
        power_nets: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Delete the tracks and vias of the named nets, or of the nets of the named components. The router leaves
        GND/VCC/VDD-like nets out of a component's nets: power_nets (fnmatch patterns, components scope only) deletes
        each of the parts' nets they match too, the whole net."""
        target = RouteScope(kind=ScopeKind(scope), names=tuple(names), power_nets=tuple(power_nets or ()))
        return _envelope(
            lambda: route_board(
                board,
                request=RouteRequest(action=RouteAction.UNDO, scope=target),
                settings=settings_from_config(krt_section),
                force=force,
            )
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def footprint_move(*, board: str, move: MoveArgs, force: bool = False) -> dict[str, Any]:
        """Turn a footprint (about its courtyard's centre by default) and/or put its origin at x/y, through the write
        guard. Its tracks stay where they were: re-route its nets next."""
        return _envelope(lambda: move_board_footprint(board, move=move.to_move(), force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def net_rename(*, board: str, old: str, new: str, force: bool = False) -> dict[str, Any]:
        """Rename net old to new on every pad, track, via and zone of a board, through the write guard; nothing moves.
        Names as KiCad shows them (A/B, ~{RESET}); a new name the board already carries is refused (it would join two
        nets). Net-class assignments in the .kicad_pro are not changed."""
        return _envelope(lambda: rename_board_net(board, old=old, new=new, force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def board_place_auto(*, board: str, place: PlaceArgs, force: bool = False) -> dict[str, Any]:
        """Place every part of a board with KiCadRoutingTools' placer, route each seed it places (supply, signals,
        ground through its pour), and write the one that routes best through the write guard. Each schematic block
        (from place.netlist's sheet paths, or place.roles' [blocks]) becomes one group kept near its signal-path
        neighbours and, on a board with two grounds, apart from the other ground's blocks; parts in no block and
        place.fixed stay where they are. Seeds rank by unconnected items, then DRC errors, then parts outside their
        ground's pour, then track mm + 10 per signal via; data.seeds lists every seed, data.chosen the one written.
        The answer is no when even the best leaves something open (it is written all the same). Twelve seeds take
        minutes each; place.seeds narrows.
        place.repair_llm lets Claude Code (the claude command, logged in) repair the chosen board when board_problems
        lists an error there, at most place.llm_max_usd (default: [llm] max_usd in the configuration); data.llm
        reports it, and its board is kept only when better. place.place_only routes no seed: each is judged by its
        placement key (data.seeds[].key) and the best written, for board_review_placement before routing; on the
        pwm SMD board the seeds' routed scores ranged from 549 to 1130, so a placement-only pick can route worse.
        It is refused with repair_search, repair_llm, llm_model or llm_max_usd set away from their defaults."""
        return _envelope(
            lambda: place_board_auto(
                board,
                request=place_request(place, llm=llm_settings(llm_section)),
                settings=settings_from_config(krt_section),
                force=force,
            )
        )

    @server.tool(annotations=_WRITE_NEW, description=_REVIEW_PLACEMENT_TEXT)
    def board_review_placement(*, board: str, review: ReviewArgs | None = None) -> dict[str, Any]:
        """Review a board's placement with Claude Code; the tool's text is ``_REVIEW_PLACEMENT_TEXT``."""
        args = ReviewArgs() if review is None else review
        return _envelope(
            lambda: review_placement(
                board,
                review_request(args, llm=llm_settings(llm_section)),
                settings=settings_from_config(krt_section),
            )
        )


def _register_repair_tools(server: MCPServer[Any], krt_section: object) -> None:
    @server.tool(annotations=_WRITE_DESIGN)
    def board_apply_review(*, proposal: str, accept: bool = False, force: bool = False) -> dict[str, Any]:
        """Write the board a placement review proposed in the folder proposal (from board_review_placement), through
        the write guard. Refused when the board, its project files, the roles file or the netlist changed since
        the review, or a project file was added (data.changed names them). With the calls in changes.json as the
        review wrote them (other line ends or spacing change none), the judged board stored in the folder is written
        as it is (answer yes). With calls removed, reordered or edited, a call without accept applies what is left,
        every call in order on a fresh copy, and judges the list as a whole: when it ends better than the board as it
        is, the result is stored in the folder and the answer is no with data.step "rejudged" and its keys, writing
        nothing; when it ends no better, data.step is "not-better" with its keys and nothing is stored. A routed board
        takes every call's moves first and is routed once. A part the list leaves where it does not fit is named in
        data.misfits and nothing is stored, routed or not. A call with accept=true then writes the stored board
        (refused when changes.json changed again). data.step says what the call did."""
        return _envelope(
            lambda: apply_review(proposal, settings=settings_from_config(krt_section), accept=accept, force=force)
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def board_apply_moves(*, board: str, moves: MovesArgs, force: bool = False) -> dict[str, Any]:
        """Apply proposed part moves to a routed board and judge them. Each of moves.moves turns a part about its
        courtyard centre (rotate, degrees counter-clockwise) and then shifts it ([x, y] mm, y down), its decoupling
        caps along unless caps_along is false; an entry naming block (a block as board_area names each part's) or
        parts (two or more) moves that group as one piece, turned about the centre of the box around all their
        courtyards. The fit is judged after all moves, and a move leaving a part that does not fit is refused before
        routing (data.misfits). The moved parts are routed again on a copy, the ground pours drawn anew, and
        data.before / data.after compare unconnected items, DRC errors, narrowed ground nets and cost; only a better
        result is written (moves.keep "always" writes it regardless). The answer is yes when the result was
        written."""
        return _envelope(
            lambda: apply_board_moves(
                board, moves_request(moves), settings=settings_from_config(krt_section), force=force
            )
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def board_draw_routes(*, board: str, routes: DrawArgs, force: bool = False) -> dict[str, Any]:
        """Draw tracks by hand into a routed board and judge them. Each of routes.routes is one net: net, width (mm),
        legs (each {layer: F.Cu|B.Cu|InN.Cu, points: [[x, y], ...]} mm, y down; each leg starts where the one before
        ends, on another layer, with a via there), radius (corner arcs, default 3 x width; every bend is an arc, a
        corner too tight for half the width is refused) and replace (take the net's tracks off first; its vias
        stay). KiCad refills and checks the result; data.before / data.after compare unconnected items, DRC errors
        and cost, and only a better result is written (routes.keep "always" writes it regardless). The answer is
        yes when the result was written."""
        return _envelope(lambda: draw_board_routes(board, routes, force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def board_finish_tracks(
        *,
        board: str,
        max_width: list[str] | None = None,
        nets: list[str] | None = None,
        keep_pour_percent: float = DEFAULT_KEEP * 100,
        force: bool = False,
    ) -> dict[str, Any]:
        """Finish a routed board's tracks. First a straight track with foreign copper close on both sides moves to the
        middle of its gap, where no ground pour could fill either side (data.centred, data.centring_kept,
        data.centring_reason). Then the supply tracks (pins typed as power; the power entry chain between them and an
        edge connector through fuses, diodes and inductors, data.entry_nets; the nets the nets patterns name) grow
        into the room around them, each run of joined pieces to one width: the least of twice its width, its ceiling
        and the room left at the project's clearances. Signal and ground tracks keep their width. max_width holds
        "PATTERN=MM" ceilings, the first match winning, 3.0 mm for the rest. Nets go one at a time, the widest-routed
        first; KiCad refills and checks the centring and each net, and a change is kept only when nothing new is
        unconnected or breaks a rule and every ground pour keeps its pieces and keep_pour_percent of its area.
        data.nets says what became of each net and why, data.grounds what each pour kept. Run it before
        board_round_bends. The answer is yes when the board was written or had nothing to centre or widen."""
        return _envelope(
            lambda: finish_board_tracks(
                board,
                max_width=[parse_cap(text) for text in max_width or ()],
                nets=nets or (),
                keep_pour=keep_pour_percent / 100,
                force=force,
            )
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def board_round_bends(*, board: str, force: bool = False) -> dict[str, Any]:
        """Make every bend of a routed board's tracks round: an arc in place of each 45 or 90 degree corner, radius
        3 x the track width, less where room is short. Run it last, after routing and repairs. KiCad refills and checks
        the result; nothing is written when it has more unconnected items or errors than the board had
        (data.not_written says so). data.left names every corner that stayed angular, with the reason. The answer is
        yes when the board was written or has no angular bend."""
        return _envelope(lambda: round_board_bends(board, force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def board_place_labels(*, board: str, refs: list[str] | None = None, force: bool = False) -> dict[str, Any]:
        """Place a board's reference labels beside their own parts, as board_place_auto places them: every shown
        label, or those of refs (references such as R1; one the board lacks is refused). Only silkscreen text moves,
        so KiCad does not run. data.unchanged names every label that found no spot reading as its own part's; it
        stays where it was, while the others are written. The answer is yes when every label has its spot."""
        return _envelope(lambda: place_board_labels(board, refs=refs or (), force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def board_steer_routes(*, board: str, steer: SteerArgs, force: bool = False) -> dict[str, Any]:
        """Steer the router on a routed board and judge the result. steer.passes run in order, each one router run
        over its nets (exact names), by default after their copper is undone (reroute; a ground net is refused, give
        it reroute false): layers limits it to those copper layers, width sets its track width (mm). steer.keepouts
        are rectangles {x0, y0, x1, y1} (mm, y down) no routed copper of the passes may reach; steer.keep_away
        [{first, second, gap}] asks the router to keep two net groups gap mm apart where it can. KiCad refills and
        checks the result; data.runs lists every router run, data.entered any keep-out copper reached anyway, and
        data.before / data.after compare unconnected items, DRC errors and cost; only a better result with no
        copper in a keep-out is written (steer.keep "always" writes any finished result). The answer is yes when
        the result was written."""
        return _envelope(
            lambda: steer_board_routes(board, steer, settings=settings_from_config(krt_section), force=force)
        )


def _register_review_tools(server: MCPServer[Any], llm_section: object) -> None:
    @server.tool(annotations=_RUNS_PROJECT_PROGRAM, description=_SCHEMATIC_REVIEW_TEXT)
    def schematic_review(*, root: str, review: SchematicReviewArgs | None = None) -> dict[str, Any]:
        """Review a generated schematic with Claude Code; the tool's text is ``_SCHEMATIC_REVIEW_TEXT``."""
        args = review if review is not None else ReviewSchematicToolInput()

        def action() -> Outcome:
            project = project_review(root, args, llm=llm_settings(llm_section))
            return review_schematic(project.root, project.request, workdir=project.workdir)

        return _envelope(action)


def build_server(*, krt_section: object = None, llm_section: object = None) -> MCPServer[Any]:
    """The MCP server with every KiCad tool registered; the configuration's ``[krt]`` and ``[llm]`` tables."""
    server: MCPServer[Any] = MCPServer(name="kicad-skill", instructions=INSTRUCTIONS, version=__init__conf__.version)
    _register_read_tools(server)
    _register_output_tools(server)
    _register_design_tools(server)
    _register_routing_tools(server, krt_section, llm_section)
    _register_repair_tools(server, krt_section)
    _register_review_tools(server, llm_section)
    return server


def serve(*, krt_section: object = None, llm_section: object = None) -> None:
    """Serve the KiCad tools over stdin/stdout until the client closes the connection."""
    build_server(krt_section=krt_section, llm_section=llm_section).run("stdio")
