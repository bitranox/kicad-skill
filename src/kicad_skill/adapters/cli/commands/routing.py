"""The routing commands (``route setup|all|nets|component|undo``), ``board move`` and ``board rename-net``.

Each runs one shared operation (:mod:`kicad_skill.adapters.operations.routing` and
:mod:`~kicad_skill.adapters.operations.placement`,
:mod:`~kicad_skill.adapters.operations.net_rename`). Every board write goes through the write
guard and takes ``--force``. The router build comes from the ``[krt]`` configuration section
(``--set krt.commit=...``, ``--set krt.cache_dir=...``). The root group loads this module only
when one of these commands runs (see ``root.LAZY_COMMANDS``).

The typical loop after turning or moving a part: ``board move BOARD R8 --rotate 90``, then
``route component BOARD R8 --reroute`` deletes that part's tracks and routes them again. For a part of a routed block
``board move`` does both itself and writes the board when it came out better.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

import rich_click as click

from kicad_skill.adapters.input_files import InputError, validated
from kicad_skill.adapters.krt.router import ROUTE_TIMEOUT
from kicad_skill.adapters.operations.align_parts import align_board_parts
from kicad_skill.adapters.operations.block_route import router_tools
from kicad_skill.adapters.operations.board_area import report_board_area
from kicad_skill.adapters.operations.board_draw import draw_board_routes, routes_file
from kicad_skill.adapters.operations.board_finish import finish_board_tracks
from kicad_skill.adapters.operations.board_judge import judge_board_moves
from kicad_skill.adapters.operations.board_labels import place_board_labels
from kicad_skill.adapters.operations.board_moves import (
    apply_board_moves,
    moves_file,
    moves_request,
    nearest_board_fit,
)
from kicad_skill.adapters.operations.board_problems import list_board_problems
from kicad_skill.adapters.operations.board_round import round_board_bends
from kicad_skill.adapters.operations.board_steer import steer_board_routes, steer_file
from kicad_skill.adapters.operations.board_texts import place_board_texts, texts_file
from kicad_skill.adapters.operations.ground_vias import GroundViasInput, place_ground_vias
from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MODEL, LLM_SECTION, llm_settings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
from kicad_skill.adapters.operations.net_rename import rename_board_net
from kicad_skill.adapters.operations.place_auto import place_board_auto, place_request
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.placement_review import review_placement, review_request
from kicad_skill.adapters.operations.pour_check import check_pours
from kicad_skill.adapters.operations.proposal import MAX_CHANGE_CALLS
from kicad_skill.adapters.operations.redraw_tracks import WIDEST_TRACK, RedrawInput, redraw_board_tracks
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.route_blocks import COMMAND as BLOCKS_COMMAND
from kicad_skill.adapters.operations.route_blocks import route_blocks
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
from kicad_skill.adapters.operations.routing import route_board, route_setup, settings_from_config
from kicad_skill.adapters.operations.routing_inputs import (
    AlignPartsInput,
    Keep,
    PlaceAutoInput,
    RepairSearch,
    ReviewPlacementInput,
    RoleFilesInput,
    RouteAgainInput,
    RouteBlocksInput,
    footprint_move,
)
from kicad_skill.domain.pcb.widen_tracks import DEFAULT_KEEP, parse_cap
from kicad_skill.domain.placement import Pivot
from kicad_skill.domain.routing.order import SUPPLY_WIDTH
from kicad_skill.domain.routing.rules import (
    Escalation,
    RouteAction,
    RouteRequest,
    RouteRules,
    RouteScope,
    ScopeKind,
    parse_power_net,
    power_net_pattern,
)

from ..config_load import require_config
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..output import output_mode, output_options, run_operation
from ..typed_click import argument, get_current_context, option

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.results import Outcome

__all__ = ["cli_board", "cli_route"]

_FORCE_HELP = (
    "Overwrite a board with uncommitted changes (a .bak keeps them); never a board that KiCad has open or that "
    "changed on disk during the run."
)
_KEEP_PARTIAL_HELP = (
    "Write the result even when nets stay unconnected or the DRC finds errors (the answer stays no); "
    "without it such a result leaves the board as it was."
)
_KEEP_PARTIAL_BLOCKS_HELP = (
    "Write a block that has a fault too, and a board that held_back lists findings for (the answer stays no); a block "
    "whose router run failed has nothing to write."
)
_NETLIST_HELP = "The board's .net; its sheet paths name each part's block."
_ROLES_HELP = "A roles.toml naming blocks, heat parts, connectors. A ground is told by its net's name alone."
_MOVES_HELP = (
    'A JSON list of moves: [{"reference": "R1", "rotate": 180, "shift": [0, -4], "caps_along": true}, ...]; an entry '
    '{"block": "mcu", ...} or {"parts": ["U1", "R3"], ...} moves a block or those parts as one group.'
)
#: review-placement's help, its bounds formatted from the constants that set them.
_REVIEW_PLACEMENT_HELP = (
    "Let Claude Code (the claude command, logged in) review BOARD's placement and propose part moves beside it.\n\n"
    "The agent works on a copy of BOARD and judges each list of moves it proposes with board judge-moves. The calls "
    "its judge kept are judged again here, in order, on a fresh copy; when they make the placement better, a folder "
    "<name>.review-<YYYYmmdd-HHMMSS> is written beside BOARD: changes.json (the moves, one list per judged call; "
    "delete a call to reject it), report.json (keys before, after and after each call, the agent's calls and cost), "
    "the judged board and before/after pictures. BOARD itself is never written: board apply-review writes it. The "
    "answer is yes when a proposal was written, no when no move made the placement better.\n\n"
    "A board with a broken block group (block:NAME) is refused before the agent starts.\n\n"
    f"The agent stops at its timeout ({AGENT_TIMEOUT:.0f} s) or at its cost cap and proposes what it reached; an agent "
    "that ends with an error before any judged call (not logged in, for one) is an error, exit 2, as is a review whose "
    "every judged call ended in an error (data.errored and data.first_error report them otherwise). On a routed board "
    f"the re-judge routes each kept call's moved parts again: up to {MAX_CHANGE_CALLS} kept calls, each router run up "
    f"to {ROUTE_TIMEOUT:.0f} s, so it can take far longer than the agent."
)
_REROUTE_HELP = (
    "Delete the scope's tracks and vias first, then route it again (after moving a part, or with new rules). A net a "
    "routed block holds copper of is not deleted, only routed: its existing copper stays and is joined (outside the "
    "blocks the router may trim loose ends), and skipped names it, with any old track or via of it outside the blocks "
    "that still ends on nothing."
)


def _config_section(name: str = "krt") -> object:
    """The ``[name]`` section of the loaded configuration (``[krt]`` unless named); exits 78 when it did not load."""
    ctx = get_current_context()
    return require_config(ctx, get_cli_context(ctx)).get(name)


def _rule_options(command: Callable[..., Any]) -> Callable[..., Any]:
    """The per-run rule options every routing command shares."""
    decorators = [
        option(
            "--track-width", type=float, default=None, help="Track width in mm (default: the board's Default class)."
        ),
        option("--clearance", type=float, default=None, help="Copper clearance in mm."),
        option("--via-size", type=float, default=None, help="Via outer diameter in mm."),
        option("--via-drill", type=float, default=None, help="Via drill in mm."),
        option(
            "--power-net",
            "power_nets",
            multiple=True,
            metavar="PATTERN=WIDTH",
            help="Route matching nets at WIDTH mm; with component, a matching net of the parts is routed too.",
        ),
        option(
            "--escalation",
            type=click.Choice([e.value for e in Escalation]),
            default=Escalation.OFF.value,
            show_default=True,
            help="off keeps sizes exact; board or fab let the router narrow a net that does not fit.",
        ),
        option(
            "--rip-existing", multiple=True, metavar="PATTERN", help="Routed nets the router may rip up when blocked."
        ),
        option("--keep-partial", is_flag=True, default=False, help=_KEEP_PARTIAL_HELP),
        option("--force", is_flag=True, default=False, help=_FORCE_HELP),
    ]
    for decorate in reversed(decorators):
        command = decorate(command)
    return command


def _rules(options: dict[str, Any]) -> RouteRules:
    return RouteRules(
        track_width=options["track_width"],
        clearance=options["clearance"],
        via_size=options["via_size"],
        via_drill=options["via_drill"],
        power_nets=tuple(parse_power_net(text) for text in options["power_nets"]),
        escalation=Escalation(options["escalation"]),
        rip_existing=tuple(options["rip_existing"]),
    )


def _route(
    board: str,
    *,
    scope: tuple[ScopeKind, tuple[str, ...], tuple[str, ...]],
    action: RouteAction,
    options: dict[str, Any],
) -> None:
    """Run one route request; ``scope`` is (kind, names, power-net patterns); every refusal is exit 2."""
    kind, names, power_nets = scope
    section = _config_section()
    mode = output_mode(json_out=options.pop("json_out"), json_bare=options.pop("json_bare"))
    force = options.pop("force")
    keep_partial = options.pop("keep_partial")

    def action_() -> Outcome:
        target = RouteScope(kind=kind, names=names, power_nets=power_nets)
        request = RouteRequest(action=action, scope=target, rules=_rules(options))
        settings: KrtSettings = settings_from_config(section)
        return route_board(board, request=request, settings=settings, force=force, keep_partial=keep_partial)

    run_operation("route" if action is RouteAction.ROUTE else f"route {action.value}", mode, action_)


@click.group("route", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_route() -> None:
    """Route a board with KiCadRoutingTools: all nets, named nets, or a component's nets; undo; re-route.

    The router runs on a copy and KiCad's DRC checks it. A route or re-route replaces the board,
    through the write guard, only when every net is connected and the DRC finds no error; then the
    answer is yes. Otherwise the board stays as it was, the answer is no, and the result says what
    would have changed; --keep-partial writes such a result anyway. An undo is written though it leaves
    nets open. Routed blocks (KiCad groups named block:NAME) stay as they are: a board with a broken block
    group is refused, a block's copper is locked before the router starts, and a result that lost any of it
    is not written, --keep-partial or not.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["route", "--help"], obj=build_testing)
        >>> result.exit_code, "component" in result.stdout
        (0, True)
    """


@cli_route.command("setup", context_settings=CLICK_CONTEXT_SETTINGS)
@output_options
def cli_route_setup(*, json_out: bool, json_bare: bool) -> None:
    """Build the router from the configured source commit, or report the build already made.

    The first build fetches the source, makes the router's own Python environment and compiles
    its Rust core (git, uv and cargo needed); later calls find the build in the cache.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["route", "setup", "--help"], obj=build_testing)
        >>> result.exit_code, "source commit" in result.stdout
        (0, True)
    """
    section = _config_section()
    run_operation(
        "route setup",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: route_setup(settings=settings_from_config(section)),
    )


@cli_route.command("all", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--one-pass",
    is_flag=True,
    default=False,
    help="Route every net in one router run, ground included, with no pours (the order below skipped).",
)
@option(
    "--roles",
    "roles_file",
    default=None,
    metavar="FILE",
    help="A roles.toml naming the heat parts (cooling copper) and the power entry chain (the supply pass).",
)
@option(
    "--supply-width",
    type=float,
    default=SUPPLY_WIDTH,
    show_default=True,
    help="Width in mm of supply and ground tracks no --power-net pattern names.",
)
@_rule_options
@output_options
def cli_route_all(*, board: str, one_pass: bool, roles_file: str | None, supply_width: float, **options: Any) -> None:
    """Route every net of BOARD that is not routed yet: supply first, then signals, ground last through its pour.

    The supply nets (the power entry chain's, and every net a bulk capacitor of 10 uF or more
    decouples) go first and wide, then every signal net. Ground is not routed with them: the one
    ground net without a zone pours over the rest of the board on both layers (the board's other
    ground zones are kept), each heat part gets its cooling copper on its tab side, KiCad fills
    them, and only the ground pads the fill left unconnected are routed, each ground with the other
    grounds' zones fenced off. --one-pass routes everything in one run instead.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["route", "all", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    if one_pass:
        _route(board, scope=(ScopeKind.ALL, (), ()), action=RouteAction.ROUTE, options=options)
        return
    section = _config_section()
    mode = output_mode(json_out=options.pop("json_out"), json_bare=options.pop("json_bare"))
    force, keep_partial = options.pop("force"), options.pop("keep_partial")

    def action_() -> Outcome:
        order = order_request(_rules(options), supply_width=supply_width, roles_file=roles_file)
        return route_board_ordered(
            board, order=order, settings=settings_from_config(section), force=force, keep_partial=keep_partial
        )

    run_operation("route", mode, action_)


@cli_route.command("nets", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@argument("nets", nargs=-1, required=True)
@option("--reroute", is_flag=True, default=False, help=_REROUTE_HELP)
@_rule_options
@output_options
def cli_route_nets(*, board: str, nets: tuple[str, ...], reroute: bool, **options: Any) -> None:
    """Route the NETS of BOARD (names or fnmatch patterns such as 'LED_*').

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["route", "nets", "notes.txt", "GND", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = RouteAction.REROUTE if reroute else RouteAction.ROUTE
    _route(board, scope=(ScopeKind.NETS, nets, ()), action=action, options=options)


@cli_route.command("component", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@argument("references", nargs=-1, required=True)
@option("--reroute", is_flag=True, default=False, help=_REROUTE_HELP)
@_rule_options
@output_options
def cli_route_component(*, board: str, references: tuple[str, ...], reroute: bool, **options: Any) -> None:
    """Route the nets of the parts REFERENCES; a power net such as GND only when a --power-net pattern matches it.

    The router leaves GND/VCC/VDD-like nets out of a part's nets. Each of the parts' nets that a
    --power-net pattern matches is undone and routed too, as a whole net, at that pattern's width.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["route", "component", "notes.txt", "R8", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = RouteAction.REROUTE if reroute else RouteAction.ROUTE
    _route(board, scope=(ScopeKind.COMPONENTS, references, ()), action=action, options=options)


@cli_route.command("undo", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@argument("names", nargs=-1, required=True)
@option("--components", is_flag=True, default=False, help="NAMES are component references, not nets.")
@option(
    "--power-net",
    "undo_power_nets",
    multiple=True,
    metavar="PATTERN",
    help="With --components: also delete the whole net of each part's net matching PATTERN (=WIDTH is ignored).",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_route_undo(
    *,
    board: str,
    names: tuple[str, ...],
    components: bool,
    undo_power_nets: tuple[str, ...],
    force: bool,
    **options: Any,
) -> None:
    """Delete the tracks and vias of the nets NAMES (or of the nets of components NAMES).

    The router leaves GND/VCC/VDD-like nets out of a part's nets; --power-net names those to
    delete too, so the options of the re-route that follows can be passed unchanged. '*' stands for every
    net. The router undoes no part of a net that has a locked track or via: skipped names each such net.
    When routed blocks hold all of the nets the undo is refused; board route-blocks --clear-loose deletes
    what lies outside the blocks, and --remove NAME a block's own copper.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["route", "undo", "notes.txt", "GND", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    kind = ScopeKind.COMPONENTS if components else ScopeKind.NETS
    power_nets = tuple(power_net_pattern(text) for text in undo_power_nets)
    rules = {"track_width": None, "clearance": None, "via_size": None, "via_drill": None}
    defaults = {**rules, "power_nets": (), "escalation": Escalation.OFF.value, "rip_existing": ()}
    undo = {**defaults, **options, "force": force, "keep_partial": False}
    _route(board, scope=(kind, names, power_nets), action=RouteAction.UNDO, options=undo)


@click.group("board", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_board() -> None:
    """Place, review and edit a board file: place its parts, move or turn them, judge moves, rename a net.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "--help"], obj=build_testing)
        >>> result.exit_code, "move" in result.stdout
        (0, True)
    """


@cli_board.command("move", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@argument("reference")
@option("--x", "x", type=float, default=None, help="New origin x in mm (with --y).")
@option("--y", "y", type=float, default=None, help="New origin y in mm (with --x).")
@option("--rotate", type=float, default=0.0, show_default=True, help="Degrees, counter-clockwise on screen.")
@option(
    "--about",
    type=click.Choice([p.value for p in Pivot]),
    default=Pivot.CENTRE.value,
    show_default=True,
    help="Turn about the courtyard's centre, or about the origin as KiCad does.",
)
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@option(
    "--keep",
    type=click.Choice(sorted(str(keep.value) for keep in Keep)),
    default=None,
    show_default=Keep.BETTER.value,
    help="Write only a result judged better (see above), or any result.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_move(
    *,
    board: str,
    reference: str,
    x: float | None,
    y: float | None,
    rotate: float,
    about: str,
    roles_file: str | None,
    netlist: str | None,
    keep: str | None,
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Turn part REFERENCE of BOARD and/or put its origin at --x/--y; only the numbers that place it change.

    A part in no routed block goes there at once, whatever it lands on, and its tracks stay: re-route its nets next.
    skipped names the ring of a screw hole that stays at the old place and the ground vias the part lies on now, or
    lies too near to with its copper or its holes: board ground-vias mends both.

    A part of a routed block (the KiCad group block:NAME) is moved as board apply-moves moves it: the whole block is
    routed again, then the nets that leave it, and the board is written only when it came out better (--keep always
    writes it regardless). The answer is yes when it was written, else not_written says why. On a board of 46 parts
    that took one to two and a half minutes, since the board without the move is routed again too, to compare with.
    --roles, --netlist and --keep are for such a part; for any other they have no effect, and skipped says so.
    Only REFERENCE moves: when its decoupling caps ought to go along, use board apply-moves.
    A place where the part does not fit is refused, --keep always or not, and so is a result on which the block could
    not be routed again or would lose something. A board with a broken block group is refused.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "move", "notes.txt", "R8", "--rotate", "90", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """

    def action() -> Outcome:
        move = footprint_move(reference=reference, x=x, y=y, rotate=rotate, about=Pivot(about))
        given = {"roles": roles_file, "netlist": netlist, "keep": keep}
        again = RouteAgainInput.model_validate({name: value for name, value in given.items() if value is not None})
        return move_board_footprint(
            board, move=move, force=force, again=again, settings=lambda: settings_from_config(_config_section())
        )

    run_operation("board move", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("rename-net", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@argument("old")
@argument("new")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_rename_net(*, board: str, old: str, new: str, force: bool, json_out: bool, json_bare: bool) -> None:
    """Rename net OLD of BOARD to NEW on every pad, track, via and zone; nothing moves.

    Names as KiCad shows them (A/B, ~{RESET}). A NEW the board already carries is refused, since
    the rename would join two nets. Net-class assignments in the .kicad_pro are not changed.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "rename-net", "notes.txt", "RESET", "NRST", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board rename-net",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: rename_board_net(board, old=old, new=new, force=force),
    )


@cli_board.command("pour-check", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--net",
    "nets",
    multiple=True,
    metavar="NET",
    help="A net to check (repeatable); by default every ground net with a pour on the board.",
)
@output_options
def cli_board_pour_check(*, board: str, nets: tuple[str, ...], json_out: bool, json_bare: bool) -> None:
    """Check that each ground net of BOARD is one piece of copper without its tracks (rule 6); never writes.

    KiCad judges on a copy: the ground nets' tracks come off, KiCad refills the zones and runs its DRC, and the
    vias that then dangle come off too. What is still unconnected is pour pieces only tracks joined: the answer
    is no. A pad outside every pour of its net is reached by a track on purpose: listed, never a split.

    data.unfilled_holes names every hole in a pour's outline that no other zone fills and no keep-out for pours
    explains, whatever its net: with net, layer, box and area (mm, mm2), from 1 mm2 on. Such a hole stays behind when
    the zone it was cut for is deleted. It can be meant, so it does not change the answer.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "pour-check", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board pour-check", output_mode(json_out=json_out, json_bare=json_bare), lambda: check_pours(board, nets=nets)
    )


@cli_board.command("problems", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@output_options
def cli_board_problems(
    *, board: str, roles_file: str | None, netlist: str | None, json_out: bool, json_bare: bool
) -> None:
    """List every open problem of the routed BOARD, errors first; never writes.

    KiCad refills and checks a copy. The list joins KiCad's DRC (violations and unconnected items), the placement
    lint, the ground pads the fill leaves cut off and the parts outside their ground's pour; each problem names its
    place and the parts and pads there. The answer is yes when nothing of severity error is open.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "problems", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board problems",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: list_board_problems(board, files=RoleFilesInput(roles=roles_file, netlist=netlist)),
    )


@cli_board.command("area", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--x", "x", type=float, required=True, help="The place, mm.")
@option("--y", "y", type=float, required=True, help="The place, mm (y down).")
@option("--radius", type=float, default=8.0, show_default=True, help="Half the window's side, mm (at most 50).")
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@option(
    "--render",
    "render",
    default=None,
    metavar="FILE.png",
    help="Also draw the window into this PNG (overwritten), a cross at the place.",
)
@output_options
def cli_board_area(
    *,
    board: str,
    x: float,
    y: float,
    radius: float,
    roles_file: str | None,
    netlist: str | None,
    render: str | None,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Report what surrounds (--x, --y) on BOARD: parts, nets, free floor and lint findings; never writes BOARD.

    The window is the square of side 2 x --radius around the place. Each part whose courtyard reaches into it is
    listed with its courtyard centre and box, angle, lock, block and roles; each net with its pads there and how
    many track segments, vias and zones of it reach in. --render FILE.png also draws the window: front copper red,
    back copper blue, silkscreen yellow, courtyards magenta, holes white, a cross at the place. The answer is no
    when the window lies off the board.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "area", "notes.txt", "--x", "1", "--y", "2", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board area",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: report_board_area(
            board, (x, y), radius=radius, files=RoleFilesInput(roles=roles_file, netlist=netlist), render=render
        ),
    )


@cli_board.command("nearest-fit", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@argument("reference")
@option("--x", "x", type=float, required=True, help="Where the part's courtyard centre is wanted, mm.")
@option("--y", "y", type=float, required=True, help="Where the part's courtyard centre is wanted, mm (y down).")
@output_options
def cli_board_nearest_fit(*, board: str, reference: str, x: float, y: float, json_out: bool, json_bare: bool) -> None:
    """Find the move that puts REFERENCE on the free spot of BOARD nearest (--x, --y); never writes.

    The part keeps its side and tries its own angle and a quarter turn. The answer is yes with data.move, a move
    for `board apply-moves` (which judges the part with its caps again), or no when no spot is free.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "nearest-fit", "notes.txt", "R1", "--x", "1", "--y", "2", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board nearest-fit",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: nearest_board_fit(board, reference, (x, y)),
    )


@cli_board.command("place-auto", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--netlist", default=None, metavar="FILE", help="The board's .net; its sheet paths name each part's block.")
@option(
    "--roles",
    "roles_file",
    default=None,
    metavar="FILE",
    help="A roles.toml naming the heat parts, the power entry chain and any blocks the netlist lacks.",
)
@option("--fixed", "fixed", multiple=True, metavar="REF", help="A part that stays where it is (repeatable).")
@option(
    "--seeds", default=None, metavar="LIST", help="Seeds to place, e.g. 0-3 or 0,2,5; default: the placer's twelve."
)
@option("--jobs", type=int, default=4, show_default=True, help="Seeds placed in parallel.")
@option(
    "--repair-search",
    type=click.Choice(sorted(str(search.value) for search in RepairSearch)),
    default=RepairSearch.FIRST_CLEAN.value,
    show_default=True,
    help="A cut-off ground pad: stop at the first clean repair that leaves no more parts off their pour, try them all "
    "and keep the best, or (none) leave the seed as routed.",
)
@option(
    "--repair-llm",
    is_flag=True,
    default=False,
    help="When board problems lists an error on the chosen board, let Claude Code (the claude command, logged in) "
    "repair it with the board commands; its board is kept only when better.",
)
@option("--llm-model", default=DEFAULT_LLM_MODEL, show_default=True, help="The model the LLM repair runs on.")
@option(
    "--llm-max-usd",
    type=float,
    default=None,
    help="The most the LLM repair may spend, US dollars; default: [llm] max_usd in the configuration.",
)
@option(
    "--place-only",
    is_flag=True,
    default=False,
    help="Place the seeds and route none: each is judged by its placement key (refused misfits, lint errors and "
    "warnings, airwire crossings, airwire length) and the best is written, ground outlines traced. The routed judge "
    "across all seeds matters: on the pwm SMD board the seeds' routed scores ranged from 549 to 1130, so a "
    "placement-only pick can choose a seed that routes worse. Refused with --repair-search, --repair-llm, "
    "--llm-model or --llm-max-usd set away from their defaults (one given at its default changes nothing and is "
    "taken).",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_place_auto(
    *,
    board: str,
    netlist: str | None,
    roles_file: str | None,
    fixed: tuple[str, ...],
    seeds: str | None,
    jobs: int,
    repair_search: str,
    repair_llm: bool,
    llm_model: str,
    llm_max_usd: float | None,
    place_only: bool,
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Place BOARD with KiCadRoutingTools' placer, route every seed (none with --place-only), write the best.

    Each schematic block becomes one group, kept near its neighbours on the signal path and, on a
    board with an analog and a digital ground, apart from the blocks on the other ground (a neighbour
    there only apart, never near). Parts in no block stay where they are. Every seed is routed in
    order (supply, signals, ground through its pour) and judged by what is left unconnected, then DRC
    errors, then parts left outside their ground's pour, then track length plus 10 mm per signal via;
    the best one is written. The answer is no when even the best leaves something open.
    With --repair-llm, Claude Code run headless repairs the chosen board first when it has an error.
    With --place-only nothing is routed: the seed with the best placement key is written, for a review
    (board review-placement) before routing; the answer is then no when its key still has a refused part
    or a lint error.
    A board with a routed block (the KiCad group block:NAME) is refused before anything runs: take the blocks away
    with board route-blocks --remove. The placer takes no board with tracks or vias; not_placed then names the
    commands that delete them.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "place-auto", "notes.txt", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()
    llm_section = _config_section(LLM_SECTION)

    def action() -> Outcome:
        llm = llm_settings(llm_section)
        args = PlaceAutoInput(
            netlist=netlist,
            roles=roles_file,
            fixed=fixed,
            seeds=seeds,
            jobs=jobs,
            repair_search=RepairSearch(repair_search),
            repair_llm=repair_llm,
            llm_model=llm_model,
            llm_max_usd=llm_max_usd,
            place_only=place_only,
        )
        request = place_request(args, llm=llm)
        return place_board_auto(board, request=request, settings=settings_from_config(section), force=force)

    run_operation("board place-auto", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("apply-moves", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--moves",
    "moves_path",
    required=True,
    metavar="FILE",
    help=_MOVES_HELP,
)
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@option(
    "--keep",
    type=click.Choice(sorted(str(keep.value) for keep in Keep)),
    default=Keep.BETTER.value,
    show_default=True,
    help="Write only a result judged better (see above), or any result.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_apply_moves(
    *,
    board: str,
    moves_path: str,
    roles_file: str | None,
    netlist: str | None,
    keep: str,
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Apply a list of part moves to the routed BOARD, route the moved parts again, and keep the result if better.

    Each move turns a part about its courtyard centre and then shifts it, its decoupling caps along unless the move
    says otherwise. A move leaving a part that no longer fits is refused before any routing. The moved parts are
    routed again on a copy, the ground pours drawn anew, and the result is judged against the board as it was by
    unconnected items, DRC errors, narrowed ground nets and cost; only a better one is written (--keep always
    writes it regardless). The answer is yes when the result was written, else not_written says why.

    The board without the moves is routed again the same way too, which takes about as long again. The moves are
    written only when they beat that board as well: what the new routing alone gains, such as open nets closed, is
    no gain of theirs. Moves no better than the board as it was are refused without that run, and with --keep
    always it is not made.

    A move that takes every part of a routed block (the KiCad group block:NAME) takes its tracks and vias along. One
    that takes some of its parts has the whole block routed again, then the nets that leave it. A board with a broken
    block group is refused. A result on which a block's copper lies on other copper is not written, --keep always or
    not, nor is one on which a block could not be routed again or would lose something. Neither is one with moved
    copper on a thermal via of a heat part that stays, or a moved pad on a locked ground via, or nearer to one than
    the clearance of the two nets. A block routed again with a fault is written with --keep always only, and so is the
    board a failed router run left, which skipped then names.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "apply-moves", "notes.txt", "--moves", "moves.json", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        request = moves_request(moves_file(moves_path, roles=roles_file, netlist=netlist, keep=Keep(keep)))
        return apply_board_moves(board, request, settings=settings_from_config(section), force=force)

    run_operation("board apply-moves", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("judge-moves", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("copy")
@option(
    "--moves",
    "moves_path",
    required=True,
    metavar="FILE",
    help=_MOVES_HELP,
)
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@output_options
def cli_board_judge_moves(
    *, copy: str, moves_path: str, roles_file: str | None, netlist: str | None, json_out: bool, json_bare: bool
) -> None:
    """Judge a list of part moves on COPY, a review's copy of a board, and write the copy only when it got better.

    The placement review's judging command. An unrouted COPY (no track, no via) is judged by its placement key:
    refused parts (off the board, on another part), lint errors, lint warnings, airwire crossings, airwire length,
    ground nets left out; a routed COPY as board apply-moves judges it, the moved parts routed again and
    compared with the unmoved COPY routed the same way too. A move leaving a part that no longer fits is refused.
    COPY's git state is never checked; a KiCad lock still refuses the write.
    The answer is yes when COPY was written.

    A move that takes every part of a routed block (the KiCad group block:NAME) takes its tracks and vias along. One
    that takes some of its parts has the whole block routed again, then the nets that leave it. A COPY with a broken
    block group is refused. A result on which a block's copper lies on other copper is not written, nor is one on
    which a block could not be routed again or would lose something, or has a fault. Neither is one
    with moved copper on a thermal via of a heat part that stays, or a moved pad on a locked ground via, or nearer to
    one than the clearance of the two nets.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "judge-moves", "notes.txt", "--moves", "moves.json", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        request = moves_request(moves_file(moves_path, roles=roles_file, netlist=netlist, keep=Keep.BETTER))
        return judge_board_moves(copy, request, settings=settings_from_config(section))

    run_operation("board judge-moves", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("review-placement", help=_REVIEW_PLACEMENT_HELP, context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option(
    "--netlist",
    default=None,
    metavar="FILE",
    help=_NETLIST_HELP + " The agent's board problems, area and judge-moves read it (nearest-fit takes none).",
)
@option("--llm-model", default=DEFAULT_LLM_MODEL, show_default=True, help="The model the review runs on.")
@option(
    "--llm-max-usd",
    type=float,
    default=None,
    help="The most the review may spend, US dollars; default: [llm] max_usd in the configuration.",
)
@output_options
def cli_board_review_placement(
    *,
    board: str,
    roles_file: str | None,
    netlist: str | None,
    llm_model: str,
    llm_max_usd: float | None,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Let Claude Code review BOARD's placement and propose part moves beside it (help: ``_REVIEW_PLACEMENT_HELP``).

    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "review-placement", "notes.txt", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()
    llm_section = _config_section(LLM_SECTION)

    def action() -> Outcome:
        args = ReviewPlacementInput(roles=roles_file, netlist=netlist, llm_model=llm_model, llm_max_usd=llm_max_usd)
        request = review_request(args, llm=llm_settings(llm_section))
        return review_placement(board, request, settings=settings_from_config(section))

    run_operation("board review-placement", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("apply-review", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("proposal")
@option(
    "--accept",
    is_flag=True,
    default=False,
    help="Write the board an earlier call judged and stored for the trimmed changes.json as it is now.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_apply_review(*, proposal: str, accept: bool, force: bool, json_out: bool, json_bare: bool) -> None:
    """Write the board a placement review proposed in the folder PROPOSAL (from board review-placement).

    Refused when the board, its project files, the roles file or the netlist changed since the review, or a project
    file was added (they are named). With the calls in changes.json as the review wrote them (other line ends or
    spacing change none), the judged board stored in PROPOSAL is written as it is. With calls removed, reordered or
    edited, the first call applies what is left, every call in order on a fresh copy of the board, and judges the
    list as a whole: when it ends better than the board as it is, the result is stored in PROPOSAL and the answer is
    no with its keys (step rejudged), writing nothing; when it ends no better, the keys are shown and nothing is
    stored (step not-better). A routed board takes every call's moves first and is routed once, and is
    judged beside the unmoved board too, as with board apply-moves. A part the list
    leaves where it does not fit is named and nothing is stored, routed or not. Run it again with --accept to write
    the stored board (refused if changes.json changed again). A routed block (the KiCad group block:NAME) moves as
    with board apply-moves. A list that leaves a block with a fault, or its copper on other copper, is stored no more
    than one that ends no better (step not-better), and neither is one with moved copper on a thermal via of a heat
    part that stays, or a moved pad on a locked ground via, or nearer to one than the clearance of the two nets. In a
    place where copper does not fit nothing is routed, and the key after the list is that of the board with the moves
    applied and the moved parts' nets left unrouted. A board on which a routed block would lose something or could not
    be routed again, or that holds a broken one, is never written, however its proposal was judged (step
    block-not-whole). The reason is in not_written. The answer is yes when the board was written.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "apply-review", "notes.txt", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        return apply_review(proposal, settings=settings_from_config(section), accept=accept, force=force)

    run_operation("board apply-review", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("draw-routes", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--routes",
    "routes_path",
    required=True,
    metavar="FILE",
    help='A JSON list of routes: [{"net": "S", "width": 0.3, "legs": [{"layer": "F.Cu", "points": [[x, y], ...]}]}].',
)
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option(
    "--keep",
    type=click.Choice(sorted(str(keep.value) for keep in Keep)),
    default=Keep.BETTER.value,
    show_default=True,
    help="Write only a result better than the board as it was, or any result.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_draw_routes(
    *, board: str, routes_path: str, roles_file: str | None, keep: str, force: bool, json_out: bool, json_bare: bool
) -> None:
    """Draw tracks by hand into the routed BOARD, and keep them if the board gets better.

    Each route is one net: a width and legs, each leg a polyline on one copper layer, starting where the one before
    ends, on another layer, with a via there. Every bend becomes an arc (radius 3 x the width unless given); a corner
    too tight for half the width is refused. "replace": true takes the net's tracks off first (its vias stay).
    KiCad refills and checks the result; only one better than the board as it was, by unconnected items, DRC errors
    and cost, is written (--keep always writes it regardless). The answer is yes when the result was written;
    not_written says why it was not. A board with a broken block group (block:NAME) is refused, and so is "replace" on
    a net a routed block holds copper of; drawn tracks join no block group, and a result that takes something from a
    routed block is not written, --keep always or not.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "draw-routes", "notes.txt", "--routes", "routes.json", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board draw-routes",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: draw_board_routes(board, routes_file(routes_path, roles=roles_file, keep=Keep(keep)), force=force),
    )


def _net_widths(pairs: tuple[str, ...]) -> dict[str, float]:
    """The ``--width`` options by net, each written ``NET=MM`` (the last ``=`` splits, so a net may hold one).

    Raises:
        InputError: a text is no such pair, or a net has two.

    Example:
        >>> _net_widths(("+5V=0.6", "A=B=1"))
        {'+5V': 0.6, 'A=B': 1.0}
    """
    widths: dict[str, float] = {}
    for text in pairs:
        net, _, width = text.rpartition("=")
        try:
            mm = float(width)
        except ValueError:
            net, mm = "", 0.0
        if not net.strip():
            raise InputError(f"--width takes NET=MM, such as +5V=0.6; got {text!r}")
        if net in widths:
            raise InputError(f"--width names {net} twice")
        widths[net] = mm
    return widths


@cli_board.command("redraw-tracks", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--net", "nets", multiple=True, metavar="NAME", help="Draw only this net; repeat for more. Default: all nets.")
@option(
    "--width",
    "widths",
    multiple=True,
    metavar="NET=MM",
    help=f"Track width of a net where there is room, from the board's least to {WIDEST_TRACK:g} mm; repeat for more.",
)
@option(
    "--via-price",
    type=float,
    default=RedrawInput().via_price,
    show_default=True,
    metavar="MM",
    help="The way round, in mm of track, a signal takes to save a via; 0 to 1000.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_redraw_tracks(
    *,
    board: str,
    nets: tuple[str, ...],
    widths: tuple[str, ...],
    via_price: float,
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Take the tracks of the routed BOARD away and draw them anew, all nets together.

    Every loose track goes, and the vias with them. The ground tracks go too, since the pours join the ground pads.
    Locked and grouped copper, routed blocks (block:NAME) and the grounds that are not poured on both sides stay
    (data.kept says what and why): lock a net first whose way is on purpose.

    It takes minutes: up to five drawings of a few minutes each, 6 to 13 minutes in all on boards of about 50
    parts on a busy computer. The first run builds the router too.

    The new tracks run at 0 and 90 degrees with short 45 degree pieces and round bends, few signal vias, room between
    them and one width per net, the supply nets as wide as there is room for (data.widths names where one stays
    narrower). It finds the ways itself; board draw-routes draws those you give it. It moves no part, matches no
    lengths, knows no differential pairs and takes boards of two copper layers. A detour or a small step can be left:
    look at the picture, then move a part or lock a way and run it again.

    The loose ground vias go and are laid again in the lattice the board had; data.ground_lattice is its step in mm, two
    vias of one row that far apart, the row between them half a step on. A board that had none gets only the vias that
    join its pours, and rings round the screw holes are never laid here: board ground-vias is the step for both. skipped
    names a ground that had ten loose vias or more and got less than half as many back.

    KiCad refills and checks the result. It is written only when every net has its way and nothing is worse: no more
    errors of any one type, unconnected items or holes too near each other, no ground pour in more pieces, every routed
    block whole (data.not_written). data.new_errors names the errors between items that had none. data.before and
    data.after hold how the tracks look and the area of each ground pour (pour_areas), which may be smaller. All ground
    pours together keep 95 % of their area; a single one that keeps less is named in data.shrunk_pours and in a warning
    on the last lines, and the board is written all the same. A second run on its own result draws the same tracks and
    vias, but not where data.ground_ways names a ground poured on one side: there it draws others, or is refused and
    leaves the board as it is.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "redraw-tracks", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        asked = {"nets": nets, "widths": _net_widths(widths), "via_price": via_price}
        request = validated(RedrawInput, asked, source="the options")
        return redraw_board_tracks(board, request, settings=settings_from_config(section), force=force)

    run_operation("board redraw-tracks", output_mode(json_out=json_out, json_bare=json_bare), action)


_ALIGNED = AlignPartsInput()


def _named_rows(rows: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """The parts of each ``--row R1,R2,R3``."""
    return tuple(tuple(name.strip() for name in row.split(",")) for row in rows)


@cli_board.command("align-parts", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@option(
    "--roles",
    default=None,
    metavar="FILE",
    help="A roles.toml naming the hot parts, the precision parts and the power entry order. Without it only what the "
    "board shows is kept to, and the answer says what was not known.",
)
@option("--fixed", multiple=True, metavar="REF", help="A part that stays where it is; repeat for more.")
@option("--row", "rows", multiple=True, metavar="R1,R2,R3", help="Hold these parts in one row; repeat for more rows.")
@option(
    "--plug-room",
    type=float,
    default=_ALIGNED.plug_room,
    show_default="by the type of the connector",
    metavar="MM",
    help="One room for every connector, header, jumper, socket and switch, on all sides and beside every neighbour; "
    "0 to 10. Left out, each type gets the room its plug, latch or fingers need, less beside low chip parts: the "
    "table is in the skill's design-rules.md.",
)
@option(
    "--row-gap",
    type=float,
    default=_ALIGNED.row_gap,
    show_default=True,
    metavar="MM",
    help="The least gap between two courtyards of a row; 0 to 10.",
)
@option(
    "--keep-start",
    type=float,
    default=_ALIGNED.keep_start,
    show_default=True,
    metavar="PRICE",
    help="What a mm away from where a part stands costs, in mm of airwire: more keeps the parts nearer; 0 to 100.",
)
@option("--seeds", type=int, default=_ALIGNED.seeds, show_default=True, help="Searches made, numbered from 0; 1 to 64.")
@option(
    "--jobs",
    type=int,
    default=_ALIGNED.jobs,
    show_default=True,
    help="Searches at once, 1 to the cores of this computer. Each keeps one core busy: more shorten the search alone, "
    "not the finishing, and take the cores from whatever else runs.",
)
@option(
    "--finish-at-most",
    type=int,
    default=_ALIGNED.finish_at_most,
    show_default=True,
    help="Placements routed and checked at most, the best first, until one is whole; 1 to 12.",
)
@option(
    "--place-only",
    is_flag=True,
    default=False,
    help="Write the best placement and route nothing. The old tracks and vias are gone (data.taken_off names them), "
    "the pours keep the fill they had, no name is placed and no DRC runs: route all is the next step.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_align_parts(
    *, board: str, rows: tuple[str, ...], force: bool, json_out: bool, json_bare: bool, **asked: object
) -> None:
    """Put the parts of the placed BOARD into straight rows and columns, then route it anew.

    Parts of one kind come into line, turned alike and evenly apart, and stay near where they were. It is a tidying
    step for a board whose placement is good already: board place-auto places one that has none. Parts that are locked,
    named by --fixed, on the edge, on the back, hot, an IC or a mounting hole stay (data.standing says which and why).

    It takes long. The search took 5 to 20 minutes on boards of about 45 to 65 parts on a busy computer (12 seeds up to
    about 50 parts, 6 seeds above), and each placement that is finished 2.5 to 10 minutes: allow 10 to 60 minutes in all
    with the defaults, about a third of the search with --seeds 4. The first run builds the router too.

    A placement counts only when it is calmer than the board (data.before and data.after: figure) and loses nothing: no
    new finding, no capacitor further from its pin than allowed, no longer airwires, no plug that lacks more room in all
    than it did (another part may stand near it now). The best one is worth it when its figure is at least 10 % lower,
    or when plugs get the room the board lacked (data.worth); otherwise nothing is routed or written, with --force as
    well. One that is worth it is finished: routed, drawn anew, ground vias laid, names placed, checked by KiCad's DRC
    and board pour-check. One that leaves a connection open or an error the board had not is dropped, and the next is
    tried. The print is asked first: where the project rates print on a pad, on other print or at the edge as an error,
    a placement with a new one ends there, before its routing.

    Every loose track goes. Routed blocks (block:NAME), locked tracks and tracks in a group of your own are refused:
    the message names the way out. The outline has to be a rectangle and the board has to have two copper layers. Texts
    printed by board place-texts stay where they were: run that again when the answer says so.

    Answer yes: written, once, at the end. data.edge_gap names a long gap the row of ground vias along the edge got. No:
    nothing was written, and data.not_written says whether the board is already as calm, what the best placements
    missed, where each one ended that could not be finished, that a screw ring lies on a net not known as a ground by
    its name (GND in it, VSS at its start, or 0V; --place-only writes all the same), or that the board, its project or
    its rules changed meanwhile. data.moves is a list board apply-moves takes.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "align-parts", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        request = validated(AlignPartsInput, {**asked, "rows": _named_rows(rows)}, source="the options")
        return align_board_parts(board, request, settings=settings_from_config(section), force=force)

    run_operation("board align-parts", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("round-bends", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_round_bends(*, board: str, force: bool, json_out: bool, json_bare: bool) -> None:
    """Make every bend of the routed BOARD's tracks round: an arc in place of each corner.

    The tracks keep their way, so the stairs of the router's grid become waves: draw them anew first (board
    redraw-tracks), which rounds the bends itself, but for those of routed blocks.

    The arc's radius is 3 x the track width, less where room is short, half the width at least. A straight, its
    diagonal and the next straight become one arc where that fits. An arc starts outside the pad the track comes from,
    unless the corner is too near to it. Arcs keep the clearances of the board's project.
    KiCad refills and checks the result, and nothing is written when it has more unconnected items than the board had,
    or more errors of any one type. data.new_errors names those between items that had none. data.left names every
    corner that stayed angular, with the reason.

    New tracks take over the KiCad group and the lock of the tracks they replace, so a routed block (block:NAME) stays
    whole. No arc joins tracks of two groups, or of a group and none: that corner stays, named in data.left. A board
    with a broken block group is refused, and a result that takes something from a block is not written.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "round-bends", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board round-bends",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: round_board_bends(board, force=force),
    )


@cli_board.command("finish-tracks", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--max-width",
    "max_widths",
    multiple=True,
    metavar="PATTERN=MM",
    help="The widest the nets PATTERN matches may become (the first match wins); 3.0 mm for the others.",
)
@option("--net", "nets", multiple=True, metavar="PATTERN", help="Widen the nets PATTERN matches too.")
@option(
    "--keep-pour",
    type=click.FloatRange(0, 100),
    default=DEFAULT_KEEP * 100,
    show_default=True,
    metavar="PERCENT",
    help="The least share of each ground pour's area that must stay.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_finish_tracks(
    *,
    board: str,
    max_widths: tuple[str, ...],
    nets: tuple[str, ...],
    keep_pour: float,
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Centre the routed BOARD's tracks in tight gaps and widen its supply tracks, keeping the ground pours whole.

    A straight track with foreign copper close on both sides moves to the middle of its gap, where no ground pour
    could fill either side (data.centred). Then the supply nets (pins typed as power), the power entry chain between
    them and an edge connector through fuses, diodes and inductors (data.entry_nets) and the nets --net names grow,
    the widest-routed first, each run of joined pieces to one width: the least of twice its width, its ceiling, and
    the room its copper has to everything foreign at the project's clearances. Signal and ground tracks keep their
    width. KiCad refills and checks the centring and each net: a change is kept only when the board has no more
    unconnected items and no more errors of any one type than before, and every ground pour keeps its pieces and
    --keep-pour of its area. data.centring_reason, data.nets and data.grounds say what became of each,
    data.new_errors names the errors between items that had none. Run it before board round-bends, on a board that board
    redraw-tracks does not draw anew: a redrawn one has its widths already.

    Tracks change in place and keep their KiCad group and lock. A board with a broken block group (block:NAME) is
    refused, and a result that takes something from a routed block is not written (data.not_written).

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "finish-tracks", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board finish-tracks",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: finish_board_tracks(
            board,
            max_width=[parse_cap(text) for text in max_widths],
            nets=nets,
            keep_pour=keep_pour / 100,
            force=force,
        ),
    )


@cli_board.command("ground-vias", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--net",
    "nets",
    multiple=True,
    metavar="NAME",
    help="A ground net to lay vias for, the others left as they are; every ground with a pour.",
)
@option("--spacing", type=float, metavar="MM", help="The step of the edge row and the lattice; 2.5 mm, 1.1 at least.")
@option("--via", metavar="SIZE/DRILL", help="The via in mm; 0.6/0.3, or the smallest the board's rules allow.")
@option("--no-rings", is_flag=True, default=False, help="No rings round the screw holes; those there go.")
@option("--hole", "holes", multiple=True, metavar="REF", help="Put a ring round the holes of this part too.")
@option("--remove", is_flag=True, default=False, help="Only take the free ground vias and the rings away.")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_ground_vias(
    *, board: str, no_rings: bool, force: bool, json_out: bool, json_bare: bool, **request: Any
) -> None:
    """Lay the ground vias of the routed BOARD anew: a row along the edge, an even lattice inside, rings round screws.

    The old ground vias nobody needs where they are go first. Those that are locked, in a routed block or another
    KiCad group, in a cooling zone, in a pad of their own net or at the end of a ground track stay, counted in
    data.standing. Only one kept for its pad gives way when it lies in a hole or too near to one, as after a screw hole
    was moved onto it; any other stays there too. Every new via lies in the pours of its own net on both sides; one the
    filled pour does not hold goes again (data.dropped). A point of a signal track further than 3 mm from every ground
    via gets one more where there is room; data.way_after names the worst point left. A piece of a pour that nothing
    joins gets a via into the rest of it.

    A ring is 12 vias round a hole for a screw, its copper bare of solder mask on both sides and closed to tracks.
    Unplated holes of 2.5 mm or more get one; name the part of any other with --hole, once: a later run lays
    that ring again unasked, until --no-rings or --remove takes it. A plated hole whose pad is as wide as the screw's
    head needs none when the pad is on the ground net. data.rings_left_out says which hole has none and why. Ground
    tracks under a ring go when the pour joins their ends.

    With --net the vias and rings of every other ground stay as they are, with --remove and --no-rings too; a hole of
    theirs is told as other-ground in data.rings_left_out.

    KiCad refills and checks the result, and nothing is written when it has more unconnected items than the board had,
    more errors of any one type, or a ground pour in more pieces (data.not_written). data.new_errors names the errors
    between items that had none. A board with a broken block group (block:NAME) is
    refused, and a result that takes something from a routed block is not written.

    Run it after the last change to the tracks (board redraw-tracks or board round-bends) and before board
    place-texts; a second run changes nothing. Before you route ground again, take the vias off with --remove: only
    the vias that join a pour's pieces are left then.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "ground-vias", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board ground-vias",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: place_ground_vias(
            board, validated(GroundViasInput, {**request, "rings": not no_rings}, source="the options"), force=force
        ),
    )


@cli_board.command("place-labels", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--ref", "refs", multiple=True, metavar="REF", help="Place only this part's label; repeat for more parts.")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_place_labels(*, board: str, refs: tuple[str, ...], force: bool, json_out: bool, json_bare: bool) -> None:
    """Place the reference labels of BOARD beside their own parts: every shown one, or those given with --ref.

    Each label goes to a free spot that reads as its own part's, as board place-auto places them; a label with no such
    spot stays where it was and is named in data.unchanged. Only silkscreen text moves. The labels that found a spot
    are written even when others found none.

    A label keeps clear of pads, open vias and other openings of the solder mask, of every text and drawing on the
    silkscreen, and of the courtyards; 0.6 of the letter height stays between it and a text board place-texts printed.
    Over a via the mask covers it goes only when no other spot is as near.
    data.across names those of data.unchanged that lie across another text or line, so you can hide them;
    data.nearer_other names those that stand nearer another part than their own, with that part;
    data.not_read names silkscreen it cannot read, such as a barcode, which a label may cover.

    A reference several parts have means all of them. The answer tells such a part by its place too, as
    "C1 at (25, 20)"; --ref takes that name for the one part.

    A label is shrunk no further than the fab's minimum height and stroke, or those of the .kicad_pro beside the board
    where it asks for more, and keeps the larger silk clearance; one already smaller or thinner is not enlarged.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "place-labels", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board place-labels",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: place_board_labels(board, refs=refs, force=force),
    )


@cli_board.command("place-texts", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--texts",
    "texts_path",
    required=True,
    metavar="FILE",
    help='A JSON object: {"pins": [{"pad": "J1.1", "text": "+12V", "side": "both"}], '
    '"parts": [{"ref": "RV1", "text": "SPEED", "side": "any"}], '
    '"table": {"side": "back", "groups": [{"name": "JP1", "rows": [["1-2", "POT"], ["3-4", "0-10V"]]}]}, '
    '"hide": ["H1"]}. A side is front, back, both or any (the front first); a table takes no both.',
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_place_texts(*, board: str, texts_path: str, force: bool, json_out: bool, json_bare: bool) -> None:
    """Print pin names, texts beside parts and a table on the silkscreen of BOARD, front or back.

    You give the words and the side, the command finds the places: a pin's name beside its pad, the names of one part
    in line where they fit; a text beside its part, nearer to it than to any other; the table in a free area. All
    have one size, the smallest the board's rules allow, and no text is shortened. What finds no room is named in
    data.not_placed (answer no) and the rest is printed. A pad whose part has several of its number needs a position:
    {"pad": "RV1.1", "at": [20.6, 2.3], ...}.

    Everything printed is one KiCad group, kicad_skill:texts, which the next run replaces as a whole: name every text
    each time. data.removed lists the texts of an earlier run that this one does not name. Ungroup the texts in KiCad to
    keep them as your own. "hide" hides reference labels until you show them again in KiCad. Run board place-texts again
    after a part moved or a net changed: data.pins lists the net of every pin named.

    No text stands under a part, its own connector included: the fitted part would hide it. When only such places
    are free, the reason in data.not_placed names the part. A place between a connector and the board's edge, where a
    plug hides it, is taken only when no other is free (at_plug of the text).

    No text ends up on a reference label. A label in the way moves to another spot at its part (data.moved_labels);
    when it has none the text takes another place. With neither, the name of a pin wins: the label is hidden and named
    with the pin in data.labels_hidden_for_names and in skipped, and the answer stays yes. A connector's, jumper's or
    switch's label goes only when no other makes the room, the label of the named part never. The text of a part or the
    table hides none: it stays off that side and is named in skipped with the label. Run board place-labels next for
    the other labels; it leaves a hidden one hidden. A label hidden for a name that a later run does not print stays
    hidden as well: data.labels_left_hidden and skipped name it, show it in KiCad.

    Of the free places the one with the fewest drilled holes under the letters wins (holes of each text). data.cut_signs
    names a text that has only places left where a hole cuts a minus, a dot, a plus or a slash.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "place-texts", "notes.txt", "--texts", "texts.json", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    run_operation(
        "board place-texts",
        output_mode(json_out=json_out, json_bare=json_bare),
        lambda: place_board_texts(board, texts_file(texts_path), force=force),
    )


@cli_board.command("steer-routes", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option(
    "--steer",
    "steer_path",
    required=True,
    metavar="FILE",
    help='A JSON object: {"passes": [{"nets": ["S"], "layers": ["B.Cu"], "width": 0.5, "reroute": true}], '
    '"keepouts": [{"x0": 28, "y0": 27, "x1": 47, "y1": 33}], "keep_away": [{"first": ["CLK"], "second": ["AIN"], '
    '"gap": 0.5}]}.',
)
@option("--roles", "roles_file", default=None, metavar="FILE", help=_ROLES_HELP)
@option(
    "--keep",
    type=click.Choice(sorted(str(keep.value) for keep in Keep)),
    default=Keep.BETTER.value,
    show_default=True,
    help="Write only a result better than the board as it was, or any result.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_steer_routes(
    *, board: str, steer_path: str, roles_file: str | None, keep: str, force: bool, json_out: bool, json_bare: bool
) -> None:
    """Steer the router on the routed BOARD, and keep the result if the board gets better.

    Each pass is one router run over its nets, in the order given, by default after their copper is undone: on the
    layers it names, at the width it names. Keep-outs are rectangles no routed copper of the passes may reach;
    keep-away rules ask the router to keep two net groups a gap apart where it can. A ground net cannot be undone
    (give its pass "reroute": false). KiCad refills and checks the result; only one better than the board as it
    was, by unconnected items, DRC errors and cost, with no copper inside a keep-out, is written (--keep always
    writes any finished result). The answer is yes when the result was written; not_written says why it was not.
    A board with a broken block group (block:NAME) is refused, and so is a pass that would undo a net a routed block
    holds copper of (give it "reroute": false too); a result that takes something from a routed block is not written,
    --keep always or not.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "steer-routes", "notes.txt", "--steer", "steer.json", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        args = steer_file(steer_path, roles=roles_file, keep=Keep(keep))
        return steer_board_routes(board, args, settings=settings_from_config(section), force=force)

    run_operation("board steer-routes", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("route-blocks", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@option(
    "--roles",
    "roles_file",
    default=None,
    metavar="FILE",
    help="A roles.toml naming the power entry chain, the heat_sources and any blocks the netlist lacks.",
)
@option(
    "--block",
    "blocks",
    multiple=True,
    metavar="NAME",
    help="Route this block only (repeatable); without it every block not routed yet.",
)
@option(
    "--margin",
    type=float,
    default=None,
    metavar="MM",
    help="How far a block's area reaches past its parts' courtyards [default: the board's copper edge clearance plus "
    "one track width, also the least it may be].",
)
@option(
    "--remove",
    multiple=True,
    metavar="NAME",
    help="Take this block's group and its own tracks and vias away (repeatable); nothing is routed in that call, and "
    "ground vias the block had deleted do not come back.",
)
@option(
    "--clear-loose",
    is_flag=True,
    default=False,
    help="Delete every track and via outside the block groups, locked ones too, ground copper left out; nothing is "
    "routed in that call.",
)
@option("--keep-partial", is_flag=True, default=False, help=_KEEP_PARTIAL_BLOCKS_HELP)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_route_blocks(
    *,
    board: str,
    netlist: str | None,
    roles_file: str | None,
    blocks: tuple[str, ...],
    margin: float | None,
    remove: tuple[str, ...],
    clear_loose: bool,
    keep_partial: bool,
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Route each schematic block of the placed BOARD alone, and write the blocks that pass.

    Each block is cut out onto a small temporary board and routed there; its tracks and vias come back locked, in one
    KiCad group with its parts (block:NAME). Ground nets are left to the pours, and a block keeps out of the cooling
    areas route all will give the heat_sources of --roles.

    Judged as soon as a block is routed: its nets are connected, no DRC error names its copper and the full board gains
    no DRC error. Judged once, after the last block, on a throwaway copy finished as route all does with its default
    options (leaving nets, poured nets, ground pour, ground repair): the nets leaving a block get connected, none of its
    ground pads is newly cut off its pour or short of relief spokes, and no connection the board had is lost to its
    copper (a supply pour its tracks cut). A block that fails is reported with its faults and left off.

    Nothing of that copy is written. What only route all's copper joins stays open on the written board until it runs:
    nets_left_for_route_all lists the tab nets of heat sources and the nets whose pour a block cut, left_for_route_all
    the ground pads its repair cured.

    Four findings belong to no block of the run and hold the whole board back unless --keep-partial is given; held_back
    lists them either way: a ground fault on a part of no routed block, a DRC error the repair causes, a net of a block
    routed before that connects only without the new copper, and a connection lost in the trial that no single block
    can be held to. The answer is yes when every block was written
    without a fault and held_back is empty. A board opened in KiCad or edited during the run is not written, --force or
    not; the report then stands beside the refusal (refused).

    A board with tracks of its own outside the block groups is refused; --clear-loose deletes them. Ground copper is
    no reason to refuse: ground tracks and locked ground vias are obstacles, and an unlocked ground via in the way of a
    written block's copper is deleted (deleted_ground counts them per net). --remove does not bring those vias back.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["board", "route-blocks", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        args = RouteBlocksInput(
            netlist=netlist, roles=roles_file, blocks=blocks, margin=margin, remove=remove, clear_loose=clear_loose
        )
        tools = partial(router_tools, settings_from_config(section))
        return route_blocks(board, args, tools=tools, force=force, keep_partial=keep_partial)

    run_operation(BLOCKS_COMMAND, output_mode(json_out=json_out, json_bare=json_bare), action)
