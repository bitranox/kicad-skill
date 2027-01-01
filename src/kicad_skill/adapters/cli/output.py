"""How the KiCad commands print their outcome: text, a ``--json`` envelope, or ``--json-bare`` data.

Every KiCad command runs one shared operation (:mod:`kicad_skill.adapters.operations`) and ends
here. The exit code means the same in every output mode:

* ``0`` - it ran and the answer is yes (clean, same, written);
* ``1`` - it ran and the answer is no (violations, differences, a refused write);
* ``2`` - it could not run (a bad path, kicad-cli missing or failing, an unreadable report).

``--json`` prints ``{ok, command, answer, data, skipped}`` on stdout, and on failure
``{ok: false, command, answer: null, data: null, skipped: [], error: {type, message}}``.
``--json-bare`` prints only ``data``, and on failure only ``{type, message}``. Warnings and
diagnostics go to stderr in every mode, so stdout stays parseable.

With :data:`JOURNAL_VARIABLE` naming a file, every command also appends its ``--json`` envelope there as one line,
whatever it printed: a caller that runs commands through someone else (place-auto's LLM step, whose agent may pipe
or cut the output) reads each verdict from the journal rather than from what reached it.
"""

from __future__ import annotations

import json
import os
from enum import Enum, IntEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from kicad_skill.adapters.operations.results import (
    JOURNAL_VARIABLE,
    Answer,
    BomData,
    CheckData,
    DrcData,
    ErcData,
    JobsetData,
    NetlistExportData,
    NetlistSameData,
    Outcome,
    RefusedData,
    SchematicCheckData,
    WriteData,
)

from . import safe_console
from .align_output import align_lines
from .redraw_output import redraw_lines
from .route_output import routing_lines
from .typed_click import get_current_context, option

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pydantic import BaseModel, JsonValue

__all__ = [
    "JOURNAL_VARIABLE",
    "JSON_FLAGS",
    "AnswerExit",
    "OutputMode",
    "error_envelope",
    "output_mode",
    "output_options",
    "render",
    "render_error",
    "run_operation",
    "wants_json",
]

#: The flags that switch a command to JSON output.
JSON_FLAGS = ("--json", "--json-bare")


class AnswerExit(IntEnum):
    """The KiCad commands' exit codes, the same in every output mode."""

    YES = 0
    NO = 1
    ERROR = 2


class OutputMode(str, Enum):
    """How a command prints its outcome."""

    TEXT = "text"
    JSON = "json"
    JSON_BARE = "json-bare"


def output_options(command: Callable[..., Any]) -> Callable[..., Any]:
    """Add ``--json`` and ``--json-bare`` to a command; it receives them as ``json_out`` and ``json_bare``."""
    with_bare = option("--json-bare", "json_bare", is_flag=True, default=False, help="Print only the data as JSON.")
    with_json = option(
        "--json", "json_out", is_flag=True, default=False, help="Print the {ok, command, answer, data, skipped} JSON."
    )
    return with_json(with_bare(command))


def output_mode(*, json_out: bool, json_bare: bool) -> OutputMode:
    """The mode the two flags ask for; ``--json-bare`` wins when both are given."""
    if json_bare:
        return OutputMode.JSON_BARE
    return OutputMode.JSON if json_out else OutputMode.TEXT


def wants_json(args: Sequence[str]) -> OutputMode | None:
    """The JSON mode ``args`` ask for, or ``None``; a flag after ``--`` is an operand and does not count."""
    before = list(args[: args.index("--")]) if "--" in args else list(args)
    if "--json-bare" in before:
        return OutputMode.JSON_BARE
    return OutputMode.JSON if "--json" in before else None


def _journal(envelope: JsonValue) -> None:
    """Append ``envelope`` to the journal file, when :data:`JOURNAL_VARIABLE` names one."""
    path = os.environ.get(JOURNAL_VARIABLE)
    if not path:
        return
    try:
        with Path(path).open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    except OSError as error:
        safe_console.echo(f"Warning: journal {path} not written: {error}", err=True)


def error_envelope(command: str, error: BaseException) -> dict[str, JsonValue]:
    """The ``--json`` envelope for an operation that could not run."""
    return {
        "ok": False,
        "command": command,
        "answer": None,
        "data": None,
        "skipped": [],
        "error": {"type": type(error).__name__, "message": str(error)},
    }


def _print_json(value: JsonValue) -> None:
    safe_console.echo(json.dumps(value, ensure_ascii=False, indent=2))


def _write_lines(write: WriteData) -> list[str]:
    if write.bytes_after is None:
        return [f"refused: {write.reason}"]
    lines = [f"wrote {write.path} (+{write.lines_added}/-{write.lines_removed} lines, {write.bytes_after} bytes)"]
    if write.backup:
        lines.append(f"backup: {write.backup}")
    return lines


def _check_lines(data: CheckData, violations: Sequence[object]) -> list[str]:
    counts = ", ".join(f"{severity.value} {count}" for severity, count in data.counts.items() if count)
    lines = [f"{data.path}: {counts or 'no violations'} ({data.failing} failing at {data.fail_on.value})"]
    lines += [f"  {violation}" for violation in violations]
    return lines


def _violation_text(data: ErcData | DrcData) -> list[str]:
    found = data.report.all_violations()
    return [f"[{v.severity.value}] {v.type}: {v.description}" for v in found]


def _same_lines(data: NetlistSameData) -> list[str]:
    verdict = "same pins" if data.same else "different pins"
    lines = [f"{data.a} ({data.a_kind}) vs {data.b} ({data.b_kind}): {verdict}"]
    lines += [f"  only in first: {group}" for group in data.only_in_a]
    lines += [f"  only in second: {group}" for group in data.only_in_b]
    return lines


def _check_data_lines(data: BaseModel) -> list[str] | None:
    if isinstance(data, ErcData | DrcData):
        lines = _check_lines(data, _violation_text(data))
        if isinstance(data, DrcData):
            lines += [data.not_written] if data.not_written else []
            lines += _write_lines(data.refill) if data.refill else []
        return lines
    if isinstance(data, NetlistSameData):
        return _same_lines(data)
    if isinstance(data, SchematicCheckData):
        sides = [side for side in (data.netlist, data.board) if side is not None]
        compared = [line for side in sides for line in _same_lines(side)]
        return _check_lines(data.erc, _violation_text(data.erc)) + compared
    return None


def _output_data_lines(data: BaseModel) -> list[str] | None:
    if isinstance(data, RefusedData | NetlistExportData | BomData):
        return _write_lines(data.write)
    if isinstance(data, JobsetData):
        return [data.log, f"kicad-cli exited {data.returncode}"]
    return None


def _as_json(data: BaseModel) -> str:
    return json.dumps(data.model_dump(mode="json"), ensure_ascii=False, indent=2)


def _data_lines(data: BaseModel) -> list[str]:
    renderers = (
        _check_data_lines,
        _output_data_lines,
        partial(routing_lines, write_lines=_write_lines),
        partial(align_lines, write_lines=_write_lines),
        partial(redraw_lines, as_json=_as_json),
    )
    for render in renderers:
        lines = render(data)
        if lines is not None:
            return lines
    return [_as_json(data)]


def _warnings(outcome: Outcome) -> list[str]:
    data = outcome.data
    if isinstance(data, JobsetData) and data.runs_commands:
        return ["warning: this jobset runs command lines (special_execute); what they write is not guarded"]
    return []


def render(outcome: Outcome, mode: OutputMode) -> AnswerExit:
    """Print ``outcome`` in ``mode`` and return its exit code."""
    for warning in _warnings(outcome):
        safe_console.echo(warning, err=True)
    if mode is OutputMode.JSON:
        _print_json(outcome.envelope())
    elif mode is OutputMode.JSON_BARE:
        _print_json(outcome.data.model_dump(mode="json"))
    else:
        safe_console.echo(f"{outcome.command}: {outcome.answer.value}")
        for line in _data_lines(outcome.data):
            safe_console.echo(line)
        for item in outcome.skipped:
            safe_console.echo(f"skipped {item.what}: {item.reason}")
    return AnswerExit.YES if outcome.answer is Answer.YES else AnswerExit.NO


def render_error(command: str, error: BaseException, mode: OutputMode) -> AnswerExit:
    """Print why ``command`` could not run, in ``mode``, and return :attr:`AnswerExit.ERROR`."""
    if mode is OutputMode.JSON:
        _print_json(error_envelope(command, error))
    elif mode is OutputMode.JSON_BARE:
        _print_json({"type": type(error).__name__, "message": str(error)})
    safe_console.echo(f"Error: {command}: {type(error).__name__}: {error}", err=True)
    return AnswerExit.ERROR


def run_operation(command: str, mode: OutputMode, action: Callable[[], Outcome]) -> NoReturn:
    """Run ``action``, print its outcome or why it could not run, and exit with the matching code.

    Every exception is reported as a typed error (its class name and message), never a
    traceback: this is the boundary where a CLI caller reads results.
    """
    try:
        outcome = action()
    except Exception as error:  # the CLI boundary: any failure becomes a typed error and exit 2
        _journal(error_envelope(command, error))
        code = render_error(command, error, mode)
    else:
        _journal(outcome.envelope())
        code = render(outcome, mode)
    get_current_context().exit(int(code))
