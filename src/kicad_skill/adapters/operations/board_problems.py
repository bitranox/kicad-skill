"""List every open problem of a routed board, without writing it: what an LLM or a person reads before proposing moves.

A copy of the board, beside its project and rules, is refilled and checked by KiCad in one call
(:func:`refill_and_check`), so the ground pads a pour cuts off are judged on the fill KiCad itself draws. The list
joins KiCad's DRC, the placement lint (with the roles), those cut-off pads and the parts that stand outside their
ground's traced pour (:func:`board_problems`). The answer is ``yes`` when nothing of severity error is open.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.router import PROJECT_SUFFIXES
from kicad_skill.adapters.operations.inputs import existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routing_inputs import RoleFilesInput
from kicad_skill.domain.pcb.geometry import BoardGeometry, read_board
from kicad_skill.domain.pcb.ground_split import Joining, ground_outline
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.net_islands import cut_off_pads
from kicad_skill.domain.pcb.problems import GroundGaps, Problem, board_problems
from kicad_skill.domain.pcb.roles import Roles, derive_roles
from kicad_skill.domain.pcb.zones import remove_named
from kicad_skill.domain.routing.judge import traced_grounds
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from kicad_skill.domain.check.report import DrcReport

__all__ = ["ProblemData", "ProblemsData", "list_board_problems"]

_COMMAND = "board problems"

#: No roles file and no netlist: the roles come from the board alone.
_NO_FILES = RoleFilesInput()


class ProblemData(BaseModel, frozen=True):
    """One open problem (see :class:`~kicad_skill.domain.pcb.problems.Problem`)."""

    source: Literal["drc", "lint", "ground"]
    kind: str
    severity: Literal["error", "warning", "info"]
    message: str
    at: tuple[float, float] | None
    items: list[str]


class ProblemsData(BaseModel, frozen=True):
    """The board's open problems, errors first.

    Attributes:
        board: the board judged; it is not written.
        errors: problems of severity error.
        warnings: problems of severity warning.
        problems: every problem, errors first, then warnings, then info.
    """

    board: str
    errors: int
    warnings: int
    problems: list[ProblemData]


def _filled(pcb: Path, folder: Path) -> tuple[str, DrcReport]:
    """A copy of ``pcb`` and its project files in ``folder``, refilled by KiCad: its text and its DRC."""
    for suffix in PROJECT_SUFFIXES:
        source = pcb.with_suffix(suffix)
        if source.is_file():
            shutil.copyfile(source, folder / source.name)
    staged = folder / pcb.name
    report = refill_and_check(staged)
    return read_text(staged), report


def _ground_gaps(geo: BoardGeometry, text: str, roles: Roles) -> GroundGaps:
    grounds = frozenset(roles.grounds)
    cut_off = tuple(pad for net in sorted(grounds) for pad in cut_off_pads(text, net))
    # A `place` outline is place-auto's own trace of a ground, not a zone the user drew: read with it, that ground
    # counts as zoned and is never traced, so no part would ever be reported outside its pour on a placed board.
    bare = read_board(remove_named(text, ["place"]))
    outlines = [ground_outline(geo, net, others=grounds - {net}, join=Joining()) for net in traced_grounds(bare, roles)]
    outside = tuple(dict.fromkeys(ref for outline in outlines for ref in (*outline.left_out, *outline.apart)))
    return GroundGaps(cut_off=cut_off, outside_pour=outside)


def _data(problem: Problem) -> ProblemData:
    return ProblemData(
        source=problem.source,
        kind=problem.kind,
        severity=problem.severity,
        message=problem.message,
        at=problem.at,
        items=list(problem.items),
    )


def list_board_problems(board: str | Path, *, files: RoleFilesInput = _NO_FILES) -> Outcome:
    """Every open problem of ``board``; the board is not written.

    Args:
        board: the routed ``.kicad_pcb``.
        files: the roles file and the netlist naming what the board alone does not show; none by default.

    Raises:
        InputError: ``board``, the roles file or the netlist is missing or not the expected file.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    order = order_request(RouteRules(), roles_file=files.roles, netlist_file=files.netlist)
    with tempfile.TemporaryDirectory(prefix="kicad_skill_problems_") as tmp:
        text, report = _filled(pcb, Path(tmp))
    geo = read_board(text)
    roles = derive_roles(geo, netlist=order.netlist, given=order.given)
    found = board_problems(geo, report, findings=lint_board(geo, roles=roles), ground=_ground_gaps(geo, text, roles))
    data = ProblemsData(
        board=str(pcb),
        errors=sum(p.severity == "error" for p in found),
        warnings=sum(p.severity == "warning" for p in found),
        problems=[_data(problem) for problem in found],
    )
    return Outcome(command=_COMMAND, answer=Answer.NO if data.errors else Answer.YES, data=data)
