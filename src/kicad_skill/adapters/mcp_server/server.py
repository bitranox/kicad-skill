"""The MCP server: the CLI's KiCad operations as MCP tools over stdin/stdout.

Every tool calls the same operation the CLI command of that name runs
(:mod:`kicad_skill.adapters.operations`) and returns the same envelope the CLI prints under
``--json``: ``{ok, command, answer, data, skipped}``. An operation that could not run (a bad
path, kicad-cli missing or failing) is a tool error whose text names the error's type
(``Error executing tool erc: InputError: ...``; the SDK writes the part before the type).

Writes are on (design decision D4) and go through the write guard: a file open in KiCad is
refused whatever ``force`` says, and so is a board that changed on disk while the tool ran; a
tracked file with uncommitted changes is refused unless ``force`` is true, and outside
git a ``.bak`` is written first. A refusal is not an error: the envelope answers ``no`` and its data
names the refused write and why, beside the report of what ran before it.

Built on the official MCP Python SDK; in mcp 2.x its ``FastMCP`` is called ``MCPServer``.
"""

from __future__ import annotations

from functools import partial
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
from kicad_skill.adapters.operations.align_parts import align_board_parts
from kicad_skill.adapters.operations.block_route import router_tools
from kicad_skill.adapters.operations.board_area import report_board_area
from kicad_skill.adapters.operations.board_draw import draw_board_routes
from kicad_skill.adapters.operations.board_finish import finish_board_tracks
from kicad_skill.adapters.operations.board_labels import place_board_labels
from kicad_skill.adapters.operations.board_moves import apply_board_moves, moves_request, nearest_board_fit
from kicad_skill.adapters.operations.board_problems import list_board_problems
from kicad_skill.adapters.operations.board_round import round_board_bends
from kicad_skill.adapters.operations.board_steer import steer_board_routes
from kicad_skill.adapters.operations.board_texts import TextsInput, place_board_texts
from kicad_skill.adapters.operations.ground_vias import GroundViasInput, place_ground_vias
from kicad_skill.adapters.operations.llm_config import llm_settings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
from kicad_skill.adapters.operations.net_rename import rename_board_net
from kicad_skill.adapters.operations.place_auto import place_board_auto, place_request
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.placement_review import review_placement, review_request
from kicad_skill.adapters.operations.pour_check import check_pours
from kicad_skill.adapters.operations.proposal import MAX_CHANGE_CALLS
from kicad_skill.adapters.operations.redraw_tracks import RedrawInput, redraw_board_tracks
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.route_blocks import route_blocks
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
from kicad_skill.adapters.operations.routing import route_board, route_setup, settings_from_config
from kicad_skill.adapters.operations.routing_inputs import (
    AlignPartsInput,
    DrawInput,
    FootprintMoveInput,
    MovesInput,
    PlaceAutoInput,
    ReviewPlacementInput,
    RoleFilesInput,
    RouteBlocksInput,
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
    "board_align_parts",
    "board_review_placement",
    "board_apply_review",
    "schematic_apply_review",
    "board_apply_moves",
    "board_draw_routes",
    "board_redraw_tracks",
    "board_finish_tracks",
    "board_round_bends",
    "board_ground_vias",
    "board_place_texts",
    "board_place_labels",
    "board_steer_routes",
    "board_route_blocks",
    "schematic_review",
)

INSTRUCTIONS = """KiCad 10 tools through kicad-cli: ERC, DRC, netlist comparison, fab files, BOM, JLC files, jobsets;
routing with KiCadRoutingTools (route_setup builds it once; route, route_undo), footprint_move and net_rename;
board_place_auto places a whole board with KRT's placer, routes every seed and writes the best (place_only:
routes none and writes the seed with the best placement key, for board_review_placement before routing);
board_align_parts puts the parts of a placed board into straight rows and columns, routes it anew and writes the calmest
placement that comes out whole (10 to 60 minutes; place_only: routes none);
board_review_placement lets Claude Code propose part moves in a folder beside the board, never writing the board;
board_apply_review writes what such a folder proposes (trimmed: judged again first, then accept=true writes it);
board_route_blocks routes each schematic block of a placed board alone and keeps the good ones locked, one KiCad
group per block, before route connects the rest;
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
board_redraw_tracks takes a routed board's tracks away and draws them anew, all nets together (6 to 13 minutes on two
boards of about 70 mm);
board_finish_tracks centres tracks in gaps no pour can fill, then widens the supply tracks into free room while every
ground pour stays whole and keeps 95% of its area; board_round_bends makes every 45 and 90 degree bend an arc;
board_ground_vias lays the ground vias anew: a row along the edge, an even lattice, rings round the screw holes;
board_place_texts prints pin names, part texts and a table on the silkscreen, front or back; board_place_labels
places the reference labels of a whole board (or of named parts) beside their own parts.
After routing, in this order: board_redraw_tracks, board_ground_vias (for a board without a lattice of ground vias or
rings round its screw holes), board_place_texts, board_place_labels, drc. Only a board that is not redrawn takes
board_finish_tracks, then board_round_bends, in place of board_redraw_tracks. A redraw leaves the tracks of routed
blocks as they are: on a board that has some, run board_round_bends after it, for their corners.
To improve part of a board: footprint_move the part, then route with scope "components", its reference
and reroute=true; data.changed_nets names every net whose copper changed and data.drc the result. A net a routed
block (KiCad group block:NAME) holds copper of keeps that copper and is only joined; skipped names it. For a part of
a routed block footprint_move routes the block and its nets again itself and writes only a better board.
Every tool returns {ok, command, answer, data, skipped}; answer is "yes" (clean, same, written) or "no"
(violations, differences, a refused write). skipped names checks that applied but could not run.
Writes go through a guard: a file open in KiCad is always refused, and a board that changed on disk during the
call too (call again); a tracked file with uncommitted changes is refused unless force=true; outside git a .bak
is kept. Paths must exist and be the expected KiCad file."""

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
    "A board with a broken block group (block:NAME) is refused before the agent starts. "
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
TextsArgs = TextsInput
GroundViasArgs = GroundViasInput
AlignArgs = AlignPartsInput
RedrawArgs = RedrawInput
RouteBlocksArgs = RouteBlocksInput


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
        net are listed per net (outside_pour), never a split. data.unfilled_holes names every hole in a pour's outline,
        of any net, that no other zone fills and no keep-out for pours explains (net, layer, box and area in mm and
        mm2, from 1 mm2 on), such as one left when a zone was deleted; it can be meant, so the answer stays."""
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
        """Refill the board's zones, save it through the write guard, then run the DRC on the saved board. A board with
        a broken block group (block:NAME) is refused before KiCad saves it; a refilled board on which a routed block
        lost something is not written (answer no, data.not_written says what), and the DRC is the board's as it is."""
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


def _register_routing_tools(server: MCPServer[Any], krt_section: object) -> None:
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
        chain; request.one_pass=true routes everything in one run instead. Routed blocks (KiCad groups block:NAME)
        stay as they are: a board with a broken block group is refused, and a result that lost any of a block is not
        written, keep_partial or not. reroute=true does not delete a net a block holds copper of, only routes it: its
        existing copper stays and is joined (outside the blocks the router may trim loose ends), and skipped names it,
        with any old track or via of it outside the blocks that still ends on nothing."""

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
        each of the parts' nets they match too, the whole net. The name "*" stands for every net. The router undoes no
        part of a net that has a locked track or via: skipped names each such net. When routed blocks hold all of the
        nets the undo is refused: board_route_blocks with request.clear_loose deletes what lies outside the blocks,
        with request.remove a block's own copper."""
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
        guard. A part in no routed block goes there at once, whatever it lands on, and its tracks stay: re-route its
        nets next. skipped names the ring of a screw hole that stays at the old place and the ground vias the part lies
        on now, or lies too near to with its copper or its holes: board_ground_vias mends both.
        A part of a routed block (the KiCad group block:NAME) is moved as board_apply_moves moves it: the whole block is
        routed again, then the nets that leave it, and the board is written only when it came out better (move.keep
        "always" writes it regardless). data.moves is what board_apply_moves reports, data.after the place asked for.
        The answer is yes when it was written, else data.not_written says why. On a board of 46 parts that took one to
        two and a half minutes, since the board without the move is routed again too, to compare with.
        move.roles, move.netlist and move.keep are for such a part; for any other they have no effect, and skipped
        says so. Only move.reference moves: when its decoupling caps ought to go along, use board_apply_moves. A place
        where the part does not fit is refused, whatever move.keep says, and so is a result on which the block could
        not be routed again or would lose something. A board with a broken block group is refused."""
        return _envelope(
            lambda: move_board_footprint(
                board,
                move=move.to_move(),
                force=force,
                again=move,
                settings=lambda: settings_from_config(krt_section),
            )
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def net_rename(*, board: str, old: str, new: str, force: bool = False) -> dict[str, Any]:
        """Rename net old to new on every pad, track, via and zone of a board, through the write guard; nothing moves.
        Names as KiCad shows them (A/B, ~{RESET}); a new name the board already carries is refused (it would join two
        nets). Net-class assignments in the .kicad_pro are not changed."""
        return _envelope(lambda: rename_board_net(board, old=old, new=new, force=force))


def _register_placement_tools(server: MCPServer[Any], krt_section: object, llm_section: object) -> None:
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
        It is refused with repair_search, repair_llm, llm_model or llm_max_usd set away from their defaults.
        A board with a routed block (the KiCad group block:NAME) is refused before anything runs. The placer takes no
        board with tracks or vias; data.not_placed then names what deletes them."""
        return _envelope(
            lambda: place_board_auto(
                board,
                request=place_request(place, llm=llm_settings(llm_section)),
                settings=settings_from_config(krt_section),
                force=force,
            )
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def board_align_parts(*, board: str, request: AlignArgs | None = None, force: bool = False) -> dict[str, Any]:
        """Put the parts of a placed board into straight rows and columns, turned alike and evenly apart, near where
        they were, then route it anew. A tidying step for a board whose placement is good already; board_place_auto
        places one that has none. The call says nothing until it is done, and it takes long: the search took 5 to 20
        minutes on boards of about 45 to 65 parts on a busy computer, each placement that is finished 2.5 to 10 minutes,
        so allow 10 to 60 minutes in all with the defaults (12 seeds), about a third of the search with request.seeds 4;
        the first call builds the router too. A placement counts only when it is calmer than the board (data.before and
        data.after: figure) and loses nothing: no new finding, no capacitor too far from its pin, no longer airwires, no
        plug that lacks more room in all than it did, though another part may stand near it now. The best is worth it
        when its figure is at least 10 % lower, or when plugs get the room the
        board lacked (data.worth); otherwise nothing is routed or written, with force as well. One that is worth it is
        routed, drawn anew, its ground vias laid, its names placed, and checked by KiCad's DRC and the pour check; one
        that leaves a connection open or a new error is dropped and the next is tried. The print is asked first: where
        the project rates print on a pad, on other print or at the edge as an error, a placement with a new one ends
        there, before its routing.
        request.fixed: parts that stay; locked ones, ICs, hot parts, mounting holes and those on the edge or the back
        stay anyway (data.standing). request.rows: parts to hold in one row each. request.roles names a roles.toml,
        request.netlist the board's .net. request.plug_room (mm, 0 to 10): one room at every connector and switch, on
        all sides; left out, each type gets its own, and data.plug_room names each pair that lacks some, with the type
        and the room it wants. request.row_gap: mm between two courtyards, 0 to 10. request.keep_start, 0 to 100: what a
        mm away from the start costs, in mm of airwire. request.seeds: 1 to 64 searches. request.jobs: how many at once,
        each on a core of its own; more shorten the search alone. request.finish_at_most: 1 to 12 placements tried.
        request.place_only writes the best placement without its tracks and routes nothing: the old routing is gone
        (data.taken_off), the pours keep their old fill, and no DRC runs. Every loose track goes; routed blocks
        (block:NAME), locked tracks and tracks in a group of the user's are refused, and so is an outline that is no
        rectangle or a board of more than two copper layers. The answer is yes when the board was written. It is no,
        with nothing written, when no placement is calmer by so much, none meets the conditions, none could be finished,
        a screw ring lies on a net not known as a ground by its name (GND in it, VSS at its start, or 0V; place_only
        writes all the same), or the board, its project or its rules changed meanwhile: data.not_written.
        data.after.names_left, data.new_silk_overlaps, data.texts_note and data.edge_gap (a long gap the row of ground
        vias along the edge got) say what is left to do. data.moves is a list board_apply_moves takes."""
        return _envelope(
            lambda: align_board_parts(board, request, settings=settings_from_config(krt_section), force=force)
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
        takes every call's moves first and is routed once, and is judged beside the unmoved board too
        (data.unmoved), as with board_apply_moves. A part the list leaves where it does not fit is named in
        data.misfits and nothing is stored, routed or not. A call with accept=true then writes the stored board
        (refused when changes.json changed again). A routed block (the KiCad group block:NAME) moves as with
        board_apply_moves. A list that leaves a block with a fault, or its copper on other copper
        (data.copper_misfits), is stored no more than one that ends no better (data.step "not-better"), and neither is
        one with moved copper on a thermal via of a heat part that stays, or a moved pad on a locked ground via, or
        nearer to one than the clearance of the two nets (data.copper_misfits too). With data.copper_misfits nothing is
        routed, and data.after is the key of the board with the moves applied and the moved parts' nets left unrouted.
        A board on which a routed block would lose something or could not be routed again, or that holds a broken one,
        is never written (data.step "block-not-whole"). The reason is in data.not_written. data.step says what the
        call did."""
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
        result is written (moves.keep "always" writes it regardless). The board
        without the moves is routed again the same way too (data.unmoved its score), which takes about as long again.
        The moves are written only when they beat that board as well: what the new routing alone gains, such as open
        nets closed, is no gain of theirs. Moves no better than the board as it was are refused without that run.
        With moves.keep "always" that board is not routed.
        A move that takes every part of a routed block (the KiCad group block:NAME) takes its tracks and vias along. One
        that takes some of its parts has the whole block routed again, then the nets that leave it (data.blocks). A
        board with a broken block group is refused. A result on which a block's copper lies on other copper
        (data.copper_misfits) is not written, whatever moves.keep says, nor is one on which a block could not be
        routed again or would lose something. Neither is one with moved copper on a thermal via of a heat part that
        stays, or a moved pad on a locked ground via, or nearer to one than the clearance of the two nets
        (data.copper_misfits too). A block routed again with a fault is written with moves.keep "always"
        only, and so is the board a failed router run left, which skipped then names. The answer is yes when the
        result was written, else data.not_written says why."""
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
        and cost, and only a better result is written (routes.keep "always" writes it regardless). A board with a
        broken block group (block:NAME) is refused, and so is replace on a net a routed block holds copper of; the new
        tracks join no block group, and a result that takes something from a routed block is never written. The answer
        is yes when the result was written, else data.not_written says why."""
        return _envelope(lambda: draw_board_routes(board, routes, force=force))


def _register_finish_tools(server: MCPServer[Any], krt_section: object) -> None:
    """The steps after routing, in the order they are run in."""

    @server.tool(annotations=_WRITE_DESIGN)
    def board_redraw_tracks(*, board: str, request: RedrawArgs | None = None, force: bool = False) -> dict[str, Any]:
        """Take a routed board's tracks away and draw them anew, all nets together. The call takes minutes and says
        nothing until it is done: up to five drawings of a few minutes each, 6 to 13 minutes in all on boards of
        about 50 parts on a busy computer; the first call builds the router too. Every loose track goes, and the
        vias with them, the ground tracks as well, since the pours join the ground pads. Locked and grouped copper,
        routed blocks (block:NAME) and the grounds not poured on both sides stay (data.kept): lock a net first whose way
        is on purpose. The new tracks run at 0 and 90 degrees with short 45 degree pieces and round bends, few signal
        vias, room between them and one width per net, the supply nets as wide as there is room for (data.widths). It
        finds the ways itself; board_draw_routes draws those you give it. It moves no part, matches no lengths, knows no
        differential pairs and takes boards of two copper layers. request.nets: the nets to draw (default: all).
        request.widths: {net: mm} from the board's least track width to 10. request.via_price: the way round, in mm of
        track, a signal takes to save a via, 0 to 1000. The loose ground vias go and are laid again in the lattice the
        board had (data.ground_lattice, its step in mm: two vias of one row that far apart, the row between them half a
        step on); a board that had none gets only the vias that join its pours, and rings round the screw holes are
        never laid here: board_ground_vias is the step for both. skipped names a ground that had ten loose vias or more
        and got less than half as many back. KiCad refills and checks the result; it is written only when every net has
        its way and there are no more errors of any one type, unconnected items, holes too near each other or pieces of
        a ground pour than before and every routed block is whole (data.not_written). data.new_errors names the errors
        between items that had none. data.before and data.after hold how the tracks look and the area of each ground
        pour (pour_areas), which may be smaller. All ground pours together keep 95 % of their area; a single one that
        keeps less is named in data.shrunk_pours (net, before, after, percent), the answer yes all the same: tell the
        user. A second run on its own result draws the same tracks and vias, but not where data.ground_ways names a
        ground poured on one side: there it draws others, or is refused and leaves the board as it is. The answer is
        yes when the board was written."""
        return _envelope(
            lambda: redraw_board_tracks(board, request, settings=settings_from_config(krt_section), force=force)
        )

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
        first; KiCad refills and checks the centring and each net, and a change is kept only when the board has
        no more unconnected items and no more errors of any one type than before and every ground pour keeps its pieces
        and keep_pour_percent of its area. data.new_errors names the errors between items that had none.
        data.nets says what became of each net and why, data.grounds what each pour kept. Tracks keep their KiCad
        group and lock; a board with a broken block group (block:NAME) is refused, and a result that takes something
        from a routed block is not written (data.not_written). Run it before board_round_bends, on a board that
        board_redraw_tracks does not draw anew: a redrawn one has its widths already. The answer is yes when the board
        was written or had nothing to centre or widen."""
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
        """Make every bend of a routed board's tracks round: an arc in place of each corner, radius 3 x the track
        width, less where room is short or a pad is near: an arc starts outside it. The tracks keep their way, so the
        stairs of the router's grid become waves: draw them anew first (board_redraw_tracks), which rounds the bends
        itself, but for those of routed blocks. Run it as the last change to the tracks, after routing and repairs and
        before board_ground_vias. KiCad refills and checks the result; nothing is written when it has more unconnected
        items than the board had, or more errors of any one type (data.not_written says so; data.new_errors names the
        errors between items that had none). data.left names every corner that stayed angular, with the reason. New
        tracks take over the KiCad group and the lock of those they replace; no arc joins tracks of two groups, or of a
        group and none. A board with a broken block group (block:NAME) is refused, and a result that takes something
        from a routed block is not written. The answer is yes when the board was written or has no angular bend."""
        return _envelope(lambda: round_board_bends(board, force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def board_ground_vias(*, board: str, request: GroundViasArgs | None = None, force: bool = False) -> dict[str, Any]:
        """Lay a routed board's ground vias anew: a row along the edge, an even lattice inside, a ring of 12 round
        each screw hole with bare copper. The free old ground vias go first; those that are locked, in a routed block
        or another KiCad group, in a cooling zone, in a pad of their own net or at the end of a ground track stay,
        counted in data.standing. Only one kept for its pad gives way when it lies in a hole or too near to one, as
        after a screw hole was moved onto it; any other stays there too.
        request.nets: the grounds (default: every ground with a pour; each needs one on both outer layers). The vias
        and rings of the others stay as they are.
        request.spacing: the step in mm, 2.5 by default, 1.1 at least. request.via: "0.6/0.3". request.rings=false: no
        rings. request.holes: parts whose holes get a ring too, on later runs unasked, until rings=false or remove
        takes it (unplated holes of 2.5 mm or more get one unasked; data.other_holes names the rest; a plated
        hole whose pad is as wide as the screw's head needs none when that pad is on the ground net).
        request.remove=true only takes the free vias and the rings away, which is what to do before routing ground
        again. A new via the filled pour does not hold goes again (data.dropped). A point of
        a signal track further than 3 mm from every ground via gets one more where there is room; data.way_after names
        the worst point left and how many mm of track stay that far. data.rings_left_out says which hole got no ring
        and why (other-ground: it is that of a ground not asked for). data.notes holds what to decide: grounds joined
        by a metal case, many holes a fab may charge for. KiCad
        refills and checks the result; a worse one, as one with more errors of any one type, is not written
        (data.not_written); data.new_errors names the errors between items that had none. A board with a broken block
        group (block:NAME) is refused, and a result that takes something from a routed block is not written. Run it
        after the last change to the tracks (board_redraw_tracks or board_round_bends) and before board_place_texts; a
        second run changes nothing. The answer is yes when the board was written or its vias stand where they belong."""
        return _envelope(lambda: place_ground_vias(board, request, force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def board_place_texts(*, board: str, texts: TextsArgs, force: bool = False) -> dict[str, Any]:
        """Print pin names, texts beside parts and a table on a board's silkscreen, front or back. You give the words
        and the side (front, back, both, or any: the front first), the tool finds places, angles and one size, the
        smallest the board's rules allow. texts.pins [{pad: "J1.1", text, side}]: each name beside its pad, those of
        one part in line where they fit; at [x, y] picks the nearest of several pads of one number. texts.parts
        [{ref, text, side}]: beside the part, nearer to it than to any other. texts.table {side, groups: [{name, rows:
        [["1-2", "POT"], ...]}]}: in a free area, not on both sides. texts.hide: parts whose reference label is
        hidden, until it is shown again in KiCad. Everything printed is one KiCad group, kicad_skill:texts, which the
        next run replaces as a whole: name every text each time (data.removed lists those of an earlier run that this
        one does not name, skipped counts them). data.not_placed names what found no room, with the
        reason and whether the other side has room (the answer is no, the rest is printed). data.pins gives the net
        of every pin named: check the texts against it, and run this again after a part moved or a net changed.
        No text stands under a part, its own connector included, since the fitted part would hide it; when only such
        places are free the reason says so. at_plug marks a text between a connector and the board's edge, where a plug
        hides it: taken only when no other place is free.
        A reference label in the way moves to another spot at its part (data.moved_labels). When neither it nor the
        name of a pin has another place, the label is hidden: data.labels_hidden_for_names and skipped name it with the
        pin, tell the user which; the answer stays yes. Labels of connectors, jumpers and switches go last, that of the
        named part never. The text of a part or the table hides none: it stays off that side and skipped names both.
        data.labels_left_hidden names each label an earlier run hid for a name this one does not print: it stays
        hidden, tell the user to show it in KiCad.
        Places with the fewest drilled holes under the letters win; data.cut_signs names a text whose minus, dot, plus
        or slash a hole still cuts.
        Run board_place_labels next."""
        return _envelope(lambda: place_board_texts(board, texts, force=force))

    @server.tool(annotations=_WRITE_DESIGN)
    def board_place_labels(*, board: str, refs: list[str] | None = None, force: bool = False) -> dict[str, Any]:
        """Place a board's reference labels beside their own parts, as board_place_auto places them: every shown
        label, or those of refs (references such as R1; one the board lacks is refused). Only silkscreen text moves,
        so KiCad does not run. data.unchanged names every label that found no spot reading as its own part's; it
        stays where it was, while the others are written. data.across names those of them that lie across another text
        or line, so you can hide them; data.nearer_other names those that stand nearer another part than their own,
        with that part. A reference several parts have means all of them; the answer tells such a part by its place too,
        as C1 at (25, 20), and refs takes that name for the one part. Labels keep clear of every text and drawing on
        the silkscreen, of open vias and of what the solder mask leaves open; over a covered via only when no other spot
        is as near. data.not_read names silkscreen it cannot read, such as a barcode. A label is shrunk no further than
        the fab's minimum height and stroke, or those of the .kicad_pro beside the board where it asks for more, and
        keeps the larger silk clearance; one already smaller or thinner is not enlarged. The answer is yes when every
        label has its spot."""
        return _envelope(lambda: place_board_labels(board, refs=refs or (), force=force))


def _register_block_tools(server: MCPServer[Any], krt_section: object) -> None:
    @server.tool(annotations=_WRITE_DESIGN)
    def board_steer_routes(*, board: str, steer: SteerArgs, force: bool = False) -> dict[str, Any]:
        """Steer the router on a routed board and judge the result. steer.passes run in order, each one router run
        over its nets (exact names), by default after their copper is undone (reroute; a ground net is refused, give
        it reroute false): layers limits it to those copper layers, width sets its track width (mm). steer.keepouts
        are rectangles {x0, y0, x1, y1} (mm, y down) no routed copper of the passes may reach; steer.keep_away
        [{first, second, gap}] asks the router to keep two net groups gap mm apart where it can. KiCad refills and
        checks the result; data.runs lists every router run, data.entered any keep-out copper reached anyway, and
        data.before / data.after compare unconnected items, DRC errors and cost; only a better result with no
        copper in a keep-out is written (steer.keep "always" writes any finished result). A board with a broken block
        group (block:NAME) is refused, and so is a pass that would undo a net a routed block holds copper of (give it
        reroute false too); a result that takes something from a routed block is never written. The answer is yes when
        the result was written, else data.not_written says why."""
        return _envelope(
            lambda: steer_board_routes(board, steer, settings=settings_from_config(krt_section), force=force)
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def board_route_blocks(
        *, board: str, request: RouteBlocksArgs, force: bool = False, keep_partial: bool = False
    ) -> dict[str, Any]:
        """Route each schematic block of a placed board alone on a small cut-out board and copy the tracks back,
        locked, in one KiCad group per block (block:<name>). request.netlist (the board's .net) or request.roles (a
        roles.toml) names each part's block; request.blocks picks blocks, without it every block not routed yet is
        taken; request.margin (mm) widens the area around a block's parts. Ground nets are left to the pours, and a
        block keeps out of the cooling areas route's scope "all" will give the heat_sources of request.roles. A block
        is written only when its nets are connected, no DRC error names its copper and the full board gains no DRC
        error (judged as each block is routed), and when, after the last block, a throwaway copy finished as scope
        "all" does with its default options (leaving nets, poured nets, ground pour, ground repair) connects the nets
        leaving it, leaves none of its ground pads newly cut off or short of relief spokes, and has every connection
        the board had before its copper (a supply pour its tracks cut). Nothing of that copy is written: until scope
        "all" runs, data.nets_left_for_route_all (tab nets of heat sources, joined by its cooling copper, and nets
        whose pour a block cut) and data.left_for_route_all (ground pads its repair cured) stay open or faulty on the
        written board. data.blocks says per block what was routed and every fault, data.not_written which were left
        off, or why nothing was written. data.held_back lists what no block of the run can be held to and holds the
        whole board back: a ground fault on a part of no routed block, a DRC error the repair causes, a net of a block
        routed before that connects only without the new copper, a connection lost in the trial that no single block
        can be held to. The answer is yes when every block was written without a fault and held_back is empty.
        keep_partial=true writes blocks with a fault, and past held_back, too (the answer stays no). A board opened in
        KiCad or edited during the run is not written, force or not: data.refused. A board with tracks outside the
        block groups is refused; request.clear_loose=true deletes them: every track and via outside the block groups
        except ground copper, locked ones too. request.remove takes the named blocks' groups and copper away. Both
        route nothing and take no other option. Ground tracks and locked ground vias are obstacles; an unlocked ground
        via in the way of a written block's copper is deleted, data.deleted_ground counts them per net, and
        request.remove does not bring them back."""
        return _envelope(
            lambda: route_blocks(
                board,
                request,
                tools=partial(router_tools, settings_from_config(krt_section)),
                force=force,
                keep_partial=keep_partial,
            )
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
    _register_routing_tools(server, krt_section)
    _register_placement_tools(server, krt_section, llm_section)
    _register_repair_tools(server, krt_section)
    _register_finish_tools(server, krt_section)
    _register_block_tools(server, krt_section)
    _register_review_tools(server, llm_section)
    return server


def serve(*, krt_section: object = None, llm_section: object = None) -> None:
    """Serve the KiCad tools over stdin/stdout until the client closes the connection."""
    build_server(krt_section=krt_section, llm_section=llm_section).run("stdio")
