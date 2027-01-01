"""The read commands: ``version``, ``erc``, ``drc``, ``netlist export``/``same``, ``schematic check``; the judge.

Each command runs one shared operation (:mod:`kicad_skill.adapters.operations`) and prints its
outcome through :mod:`..output`; exit 0 means yes/clean, 1 no/violations/refused, 2 could not run.
``drc --refill-zones --save-board`` writes the board, through the write guard. ``schematic judge-changes`` runs a
schematic review's generator and writes only into the review's workspace; ``schematic review`` runs that review and
writes only its proposal folder; ``schematic apply-review`` writes what a review proposed beside the root sheet,
through the write guard.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

import rich_click as click

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations import (
    check_netlist_same,
    check_schematic,
    export_netlist,
    kicad_version,
    run_drc,
    run_erc,
)
from kicad_skill.adapters.operations import refill_zones as save_refilled_board
from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MODEL, LLM_SECTION, llm_settings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
from kicad_skill.adapters.operations.schematic_apply import COMMAND as APPLY_REVIEW
from kicad_skill.adapters.operations.schematic_apply import apply_schematic_review, given_generator
from kicad_skill.adapters.operations.schematic_judge import COMMAND, judge_changes
from kicad_skill.adapters.operations.schematic_review import COMMAND as REVIEW_COMMAND
from kicad_skill.adapters.operations.schematic_review import (
    ReviewSchematicInput,
    review_schematic,
    schematic_review_request,
)
from kicad_skill.domain.check.report import Severity

from ..config_load import require_config
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..output import output_mode, output_options, render_error, run_operation
from ..typed_click import argument, get_current_context, option

if TYPE_CHECKING:
    from kicad_skill.adapters.operations.results import Outcome

__all__ = ["cli_drc", "cli_erc", "cli_netlist", "cli_schematic", "cli_version"]

_FAIL_ON = click.Choice([Severity.ERROR.value, Severity.WARNING.value])
_FAIL_ON_HELP = "Which violations make the answer no: errors only, or errors and warnings."
_FORCE_HELP = (
    "Overwrite a tracked design file with uncommitted changes (a .bak keeps them); never one that KiCad has open, "
    "nor a board that changed on disk during the run."
)
#: schematic review's help, its bound formatted from the constant that sets it.
_REVIEW_HELP = (
    "Let Claude Code (the claude command, logged in) review how readable the schematic ROOT is and propose moves and "
    "turns of its symbols, labels and blocks, and moves of part texts and power flags, beside it. GENERATOR is the "
    "command that draws ROOT (a script writing it with kicad_skill), run as given from this folder; put -- before "
    "it when one of its arguments starts with -.\n\n"
    "The generator runs first with the change list approved so far (sheet-changes.json beside ROOT): that drawing's "
    "key is the one to beat; when its sheets join other pins than the netlist, the review is refused before the "
    "agent starts. The agent works on copies and judges each change list it makes with schematic judge-changes; the "
    "list its judge kept last is judged again here, and when it makes the drawing better and joins the netlist's "
    "pins a folder <name>.review-<YYYYmmdd-HHMMSS> is written beside ROOT: changes.json (the whole list), report.json "
    "(keys before and after, every input's sha256, the agent's calls and cost), the judged sheets and before/after "
    "PDFs. The sheets are never written: schematic apply-review writes the list. The answer is yes when a proposal "
    "was written, no when no list made the drawing better.\n\n"
    f"The agent stops at its timeout ({AGENT_TIMEOUT:.0f} s) or at its cost cap and proposes what it reached; an "
    "agent that ends with an error before any judged list (not logged in, for one) is an error, exit 2, as is a "
    "review whose every judged list ended in an error, and a run during which the real sheets changed (a generator "
    "whose kicad_skill ignores KICAD_SKILL_DESIGN_OUT, or another program writing them meanwhile)."
)


@click.command("version", context_settings=CLICK_CONTEXT_SETTINGS)
@output_options
def cli_version(*, json_out: bool, json_bare: bool) -> None:
    """Print which kicad-cli runs and the KiCad version it reports.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(
        ...     cli, ["version", "--json-bare"], obj=build_testing, env={"KICAD_CLI": "no-such-kicad-cli"}
        ... )
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'KicadCliError')
    """
    run_operation("version", output_mode(json_out=json_out, json_bare=json_bare), kicad_version)


@click.command("erc", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("schematic")
@option("--fail-on", type=_FAIL_ON, default="error", show_default=True, help=_FAIL_ON_HELP)
@output_options
def cli_erc(*, schematic: str, fail_on: str, json_out: bool, json_bare: bool) -> None:
    """Run KiCad's electrical rules check on SCHEMATIC (the root .kicad_sch).

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["erc", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(run_erc, schematic, fail_on=Severity(fail_on))
    run_operation("erc", output_mode(json_out=json_out, json_bare=json_bare), action)


@click.command("drc", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--parity/--no-parity", default=True, show_default=True, help="Compare with <board>.kicad_sch beside it.")
@option("--refill-zones", is_flag=True, default=False, help="Refill copper zones before checking.")
@option("--save-board", is_flag=True, default=False, help="Save the refilled board (needs --refill-zones).")
@option("--fail-on", type=_FAIL_ON, default="error", show_default=True, help=_FAIL_ON_HELP)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_drc(
    *,
    board: str,
    parity: bool,
    refill_zones: bool,
    save_board: bool,
    fail_on: str,
    force: bool,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Run KiCad's design rules check on BOARD; with --refill-zones --save-board the board is written.

    With --save-board a board with a broken block group (block:NAME) is refused before KiCad saves it, and a refilled
    board on which a routed block lost something is not written: the answer is no and not_written says what it lost.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["drc", "board.kicad_pcb", "--save-board", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["message"]
        (2, '--save-board needs --refill-zones, as in kicad-cli')
    """
    mode = output_mode(json_out=json_out, json_bare=json_bare)
    severity = Severity(fail_on)
    if save_board and not refill_zones:
        code = render_error("drc", InputError("--save-board needs --refill-zones, as in kicad-cli"), mode)
        get_current_context().exit(int(code))
    if save_board:
        save = partial(save_refilled_board, board, schematic_parity=parity, fail_on=severity, force=force)
        run_operation("drc refill", mode, save)
    action = partial(run_drc, board, schematic_parity=parity, refill_zones=refill_zones, fail_on=severity)
    run_operation("drc", mode, action)


@click.group("netlist", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_netlist() -> None:
    """Export a schematic's netlist, or compare two netlists by the pins they join.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["netlist", "--help"], obj=build_testing)
        >>> result.exit_code
        0
        >>> "same" in result.stdout and "export" in result.stdout
        True
    """


@cli_netlist.command("export", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("schematic")
@option("-o", "--output", required=True, help="The .net file to write.")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_netlist_export(*, schematic: str, output: str, force: bool, json_out: bool, json_bare: bool) -> None:
    """Write the netlist kicad-cli exports from SCHEMATIC (the whole hierarchy) to OUTPUT.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["netlist", "export", "notes.txt", "-o", "out.net", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(export_netlist, schematic, output=output, force=force)
    run_operation("netlist export", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_netlist.command("same", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("first")
@argument("second")
@output_options
def cli_netlist_same(*, first: str, second: str, json_out: bool, json_bare: bool) -> None:
    """Whether FIRST and SECOND join the same pins, net names ignored.

    Each is a .net file, a .kicad_sch (its netlist from kicad-cli) or a .kicad_pcb (its pads' nets).

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["netlist", "same", "a.txt", "b.net", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(check_netlist_same, first, second)
    run_operation("netlist same", output_mode(json_out=json_out, json_bare=json_bare), action)


@click.group("schematic", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_schematic() -> None:
    """Check a schematic; review a generated one with Claude Code, judge and apply the review's change list.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["schematic", "--help"], obj=build_testing)
        >>> result.exit_code
        0
        >>> "check" in result.stdout
        True
    """


@cli_schematic.command("check", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("schematic")
@option("--netlist", default=None, help="The .net to compare with; by default <schematic>.net beside it.")
@option("--fail-on", type=_FAIL_ON, default="error", show_default=True, help=_FAIL_ON_HELP)
@output_options
def cli_schematic_check(*, schematic: str, netlist: str | None, fail_on: str, json_out: bool, json_bare: bool) -> None:
    """Run every check that applies to SCHEMATIC: ERC, and its pins against the netlist and the board.

    A comparison whose file is missing is reported as skipped, never as passed.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["schematic", "check", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(check_schematic, schematic, netlist=netlist, fail_on=Severity(fail_on))
    run_operation("schematic check", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_schematic.command("judge-changes", context_settings=CLICK_CONTEXT_SETTINGS)
@option(
    "--changes",
    "changes_path",
    required=True,
    metavar="FILE",
    help='A change list: {"changes": [{"kind": "move", "sheet": "top.kicad_sch", "ref": "R2", "unit": 1, '
    '"from": [76.2, 50.8], "dx": 2.54, "dy": 0}, {"kind": "label", ...}, {"kind": "turn", ...}, '
    '{"kind": "block", ...}, {"kind": "field", ...}, {"kind": "flag", ...}]}.',
)
@output_options
def cli_schematic_judge_changes(*, changes_path: str, json_out: bool, json_bare: bool) -> None:
    """Judge a schematic review's change list: run the generator with it and keep it when the drawing got better.

    The schematic review's judging command, run in the review's workspace: schematic-setup.json there names the
    generator, the real root sheet, the board's netlist and the approved list; judge-best.json the key to beat
    (judged here from the approved list when missing). A working folder at or under a proposals/ folder beside a
    schematic-setup.json is refused, so the agent cannot judge with a setup it wrote. The list is judged merged with
    the approved list, as apply-review merges it: an approved entry stays unless the list holds an entry for the same
    thing, which replaces it (data.restored names the approved entries kept, data.changes the list judged); a list
    with two entries for one thing is refused. The generator writes into a
    temporary folder; a run during which the real sheets changed is refused (a generator whose kicad_skill ignores
    KICAD_SKILL_DESIGN_OUT, or another program writing them meanwhile), and a receipt that does not read names both
    kicad_skill versions. The key, lowest best: entries refused or stale (plus one when the sheets join other
    pins than the board's netlist), ERC errors, lint errors, lint warnings, crossings. A better list whose sheets
    join the netlist's pins is kept as proposals/best-changes.json with its sheets under proposals/best/; the answer
    is yes when it was kept.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["schematic", "judge-changes", "--changes", "changes.json", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(judge_changes, changes_path)
    run_operation(COMMAND, output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_schematic.command("review", help=_REVIEW_HELP, context_settings=CLICK_CONTEXT_SETTINGS)
@argument("root")
@argument("generator", nargs=-1, required=True)
@option(
    "--netlist",
    default=None,
    metavar="FILE",
    help="The board's .net (or .kicad_pcb) the judged sheets must join the pins of; default: <root>.net beside ROOT.",
)
@option("--llm-model", default=DEFAULT_LLM_MODEL, show_default=True, help="The model the review runs on.")
@option(
    "--llm-max-usd",
    type=float,
    default=None,
    help="The most the review may spend, US dollars; default: [llm] max_usd in the configuration.",
)
@output_options
def cli_schematic_review(
    *,
    root: str,
    generator: tuple[str, ...],
    netlist: str | None,
    llm_model: str,
    llm_max_usd: float | None,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Let Claude Code review ROOT's readability and propose symbol and label moves (help: ``_REVIEW_HELP``).

    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["schematic", "review", "notes.txt", "python", "gen.py", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    ctx = get_current_context()
    llm_section = require_config(ctx, get_cli_context(ctx)).get(LLM_SECTION)

    def action() -> Outcome:
        args = ReviewSchematicInput(generator=generator, netlist=netlist, llm_model=llm_model, llm_max_usd=llm_max_usd)
        return review_schematic(root, schematic_review_request(args, llm=llm_settings(llm_section)))

    run_operation(REVIEW_COMMAND, output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_schematic.command("apply-review", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("proposal")
@argument("generator", nargs=-1, required=True)
@option(
    "--accept",
    is_flag=True,
    default=False,
    help="Write the drawing an earlier call judged and stored for changes.json as it is now.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_schematic_apply_review(
    *, proposal: str, generator: tuple[str, ...], accept: bool, force: bool, json_out: bool, json_bare: bool
) -> None:
    """Write what a schematic review proposed in the folder PROPOSAL beside the root sheet.

    GENERATOR is the command the review ran, given again as schematic review takes it and run from the folder the
    review ran in; put -- before it when one of its arguments starts with -. It must equal the command the
    proposal's report.json stores (its program made absolute, as the review made it) and that folder the stored
    one, else it is refused naming both and nothing runs: apply-review never runs a command a proposal folder names.

    Refused when a sheet, the root's project, the sheet-changes.json beside the root, the approved list, the netlist
    or a file the generator's command names changed since the review, or a sheet, project or list was added beside
    the root (they are named). changes.json is merged into the sheet-changes.json beside the root by what each entry
    changes: an entry replaces the one of its kind for the same thing (a move or a turn of one unit, a label, a
    block, a part's text, a flag), never adds a second; the approved entries changes.json does not name come first, then
    changes.json in its own order. With the entries as the review wrote them and a merge that changes none of them,
    the judged sheets stored in PROPOSAL, their project, the merged list and the receipt are written as they are,
    once the generator, run again with the list they were judged with, writes the same files byte for byte
    (data.reproduced); when it does not, or when the only refusals the stored key counts are stale entries, the list
    is judged again as below instead. Otherwise the first call runs the generator with the merged list and judges it
    again (netlist, ERC, lint; entries the generator finds stale are dropped and the rest judged once more): when
    nothing is refused and it ends better than the drawing as approved, the result is stored in PROPOSAL and the
    answer is no with its key (step rejudged); otherwise the key is shown and nothing is stored (step refused or
    not-better). Run it again with --accept to write the stored result (refused if changes.json changed again;
    judged again and stored for the next --accept when the generator no longer draws it). When the generator, run
    twice with the same list, writes different files, nothing can ever be written (step not-reproducible,
    data.unreproduced names the files): a generator must draw the same files for the same inputs. The answer is yes
    when the design was written.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["schematic", "apply-review", "notes.txt", "python", "gen.py", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """

    def action() -> Outcome:
        return apply_schematic_review(proposal, given_generator(generator), accept=accept, force=force)

    run_operation(APPLY_REVIEW, output_mode(json_out=json_out, json_bare=json_bare), action)
