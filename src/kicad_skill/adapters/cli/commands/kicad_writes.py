"""The write commands: ``fab export``, ``bom``, ``jlc`` and ``jobset run``.

Each runs one shared operation (:mod:`kicad_skill.adapters.operations`). A write that can hit a
KiCad design file (a BOM path the caller chose, a jobset that saves the board) goes through the
write guard and takes ``--force``; the fab and JLC files carry generated names only, which the
guard writes freely, so those commands have no ``--force``.
"""

from __future__ import annotations

from functools import partial

import rich_click as click

from kicad_skill.adapters.operations import export_bom, export_fab_files, export_jlc, fab_options, run_jobset

from ..constants import CLICK_CONTEXT_SETTINGS
from ..output import output_mode, output_options, run_operation
from ..typed_click import argument, option

__all__ = ["cli_bom", "cli_fab", "cli_jlc", "cli_jobset"]

_FORCE_HELP = (
    "Overwrite a tracked design file with uncommitted changes (a .bak keeps them); never overrides a KiCad lock."
)


@click.group("fab", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_fab() -> None:
    """Write manufacturing files.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["fab", "--help"], obj=build_testing)
        >>> result.exit_code
        0
        >>> "export" in result.stdout
        True
    """


@cli_fab.command("export", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--folder", default=None, help="Where to write; by default fab/ beside the board.")
@option("--netlist", default=None, help="The .net the board was built from; the BOM comes from it.")
@option("--positions", is_flag=True, default=False, help="Also write the pick-and-place file.")
@option("--renders/--no-renders", default=True, show_default=True, help="Also write 3D renders.")
@option("--render-quality", type=click.Choice(["basic", "high"]), default="high", show_default=True)
@output_options
def cli_fab_export(
    *,
    board: str,
    folder: str | None,
    netlist: str | None,
    positions: bool,
    renders: bool,
    render_quality: str,
    json_out: bool,
    json_bare: bool,
) -> None:
    """Write Gerbers, drill files, their zip, the BOM, the schematic PDF and optionally positions and renders.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["fab", "export", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    options = fab_options(positions=positions, renders=renders, render_quality=render_quality)
    action = partial(export_fab_files, board, folder=folder, netlist=netlist, options=options)
    run_operation("fab export", output_mode(json_out=json_out, json_bare=json_bare), action)


@click.command("bom", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("source")
@option("-o", "--output", default=None, help="The CSV to write; by default fab/<source>_bom.csv beside SOURCE.")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_bom(*, source: str, output: str | None, force: bool, json_out: bool, json_bare: bool) -> None:
    """Write the BOM of SOURCE (a .kicad_sch or a .net) as CSV.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["bom", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(export_bom, source, output=output, force=force)
    run_operation("bom", output_mode(json_out=json_out, json_bare=json_bare), action)


@click.command("jlc", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--schematic", default=None, help="The root schematic; by default <board>.kicad_sch beside it.")
@option("--folder", default=None, help="Where to write; by default fab/ beside the board.")
@option("--lcsc-field", default="LCSC", show_default=True, help="The symbol field holding the LCSC part number.")
@output_options
def cli_jlc(
    *, board: str, schematic: str | None, folder: str | None, lcsc_field: str, json_out: bool, json_bare: bool
) -> None:
    """Write JLCPCB's BOM and CPL; the answer is no while parts lack an LCSC number or a position.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["jlc", "notes.txt", "--json-bare"], obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(export_jlc, board, schematic=schematic, folder=folder, lcsc_field=lcsc_field)
    run_operation("jlc", output_mode(json_out=json_out, json_bare=json_bare), action)


@click.group("jobset", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_jobset() -> None:
    """Run KiCad jobsets.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["jobset", "--help"], obj=build_testing)
        >>> result.exit_code
        0
        >>> "run" in result.stdout
        True
    """


@cli_jobset.command("run", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("project")
@option("-f", "--file", "jobset", required=True, help="The .kicad_jobset to run.")
@option("--output", default=None, help="Run only the output with this id.")
@option("--stop-on-error", is_flag=True, default=False, help="Stop at the first failing job.")
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_jobset_run(
    *, project: str, jobset: str, output: str | None, stop_on_error: bool, force: bool, json_out: bool, json_bare: bool
) -> None:
    """Run the jobset FILE on PROJECT (.kicad_pro); a jobset that saves the board goes through the write guard.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["jobset", "run", "notes.txt", "-f", "j.kicad_jobset", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    action = partial(run_jobset, project, jobset=jobset, output=output, stop_on_error=stop_on_error, force=force)
    run_operation("jobset run", output_mode(json_out=json_out, json_bare=json_bare), action)
