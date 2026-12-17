"""The routing commands (``route setup|all|nets|component|undo``), ``board move`` and ``board rename-net``.

Each runs one shared operation (:mod:`kicad_skill.adapters.operations.routing` and
:mod:`~kicad_skill.adapters.operations.placement`,
:mod:`~kicad_skill.adapters.operations.net_rename`). Every board write goes through the write
guard and takes ``--force``. The router build comes from the ``[krt]`` configuration section
(``--set krt.commit=...``, ``--set krt.cache_dir=...``). The root group loads this module only
when one of these commands runs (see ``root.LAZY_COMMANDS``).

The typical loop after turning or moving a part: ``board move BOARD R8 --rotate 90``, then
``route component BOARD R8 --reroute`` deletes that part's tracks and routes them again.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import rich_click as click

from kicad_skill.adapters.krt.router import ROUTE_TIMEOUT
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
from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MODEL, LLM_SECTION, llm_settings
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
    Keep,
    PlaceAutoInput,
    RepairSearch,
    ReviewPlacementInput,
    RoleFilesInput,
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

_FORCE_HELP = "Overwrite a board with uncommitted changes (a .bak keeps them); never overrides a KiCad lock."
_KEEP_PARTIAL_HELP = (
    "Write the result even when nets stay unconnected or the DRC finds errors (the answer stays no); "
    "without it such a result leaves the board as it was."
)
_NETLIST_HELP = "The board's .net; its sheet paths name each part's block."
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
    f"The agent stops at its timeout ({AGENT_TIMEOUT:.0f} s) or at its cost cap and proposes what it reached; an agent "
    "that ends with an error before any judged call (not logged in, for one) is an error, exit 2, as is a review whose "
    "every judged call ended in an error (data.errored and data.first_error report them otherwise). On a routed board "
    f"the re-judge routes each kept call's moved parts again: up to {MAX_CHANGE_CALLS} kept calls, each router run up "
    f"to {ROUTE_TIMEOUT:.0f} s, so it can take far longer than the agent."
)
_REROUTE_HELP = (
    "Delete the scope's tracks and vias first, then route it again (after moving a part, or with new rules)."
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
    would have changed; --keep-partial writes such a result anyway. An undo is always written.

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
    delete too, so the options of the re-route that follows can be passed unchanged.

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
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Turn part REFERENCE of BOARD and/or put its origin at --x/--y; only the numbers that place it change.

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
        return move_board_footprint(board, move=move, force=force)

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
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming grounds, heat parts, blocks.")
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
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming grounds, heat parts, blocks.")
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
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming grounds, heat parts, blocks.")
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@option(
    "--keep",
    type=click.Choice(sorted(str(keep.value) for keep in Keep)),
    default=Keep.BETTER.value,
    show_default=True,
    help="Write only a result better than the board as it was, or any result.",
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
    writes it regardless). The answer is yes when the result was written.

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
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming grounds, heat parts, blocks.")
@option("--netlist", default=None, metavar="FILE", help=_NETLIST_HELP)
@output_options
def cli_board_judge_moves(
    *, copy: str, moves_path: str, roles_file: str | None, netlist: str | None, json_out: bool, json_bare: bool
) -> None:
    """Judge a list of part moves on COPY, a review's copy of a board, and write the copy only when it got better.

    The placement review's judging command. An unrouted COPY (no track, no via) is judged by its placement key:
    refused parts (off the board, on another part), lint errors, lint warnings, airwire crossings, airwire length,
    ground nets left out; a routed COPY as board apply-moves judges it, the moved parts routed again. A move leaving
    a part that no longer fits is refused. COPY's git state is never checked; a KiCad lock still refuses the write.
    The answer is yes when COPY was written.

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
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming grounds, heat parts, blocks.")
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
    stored (step not-better). A routed board takes every call's moves first and is routed once. A part the list
    leaves where it does not fit is named and nothing is stored, routed or not. Run it again with --accept to write
    the stored board (refused if changes.json changed again). The answer is yes when the board was written.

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
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming the grounds.")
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
    and cost, is written (--keep always writes it regardless). The answer is yes when the result was written.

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


@cli_board.command("round-bends", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_round_bends(*, board: str, force: bool, json_out: bool, json_bare: bool) -> None:
    """Make every bend of the routed BOARD's tracks round: an arc in place of each 45 or 90 degree corner.

    The arc's radius is 3 x the track width, less where room is short, half the width at least. A straight, its
    diagonal and the next straight become one arc where that fits. Arcs keep the clearances of the board's project.
    KiCad refills and checks the result, and nothing is written when it has more unconnected items or errors than the
    board had. data.left names every corner that stayed angular, with the reason.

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
    width. KiCad refills and checks the centring and each net: a change is kept only when nothing new is unconnected
    or breaks a rule, and every ground pour keeps its pieces and --keep-pour of its area. data.centring_reason,
    data.nets and data.grounds say what became of each. Run it before board round-bends.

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
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming the grounds.")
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
    writes any finished result). The answer is yes when the result was written.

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
