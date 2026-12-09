"""Report what surrounds one place on a board, without writing it: what an LLM reads before moving a part there.

The board is read as it is on disk, with no refill and no DRC: the parts whose courtyard reaches into the window,
the nets there, the free floor and the placement lint's findings in it (:func:`board_area`). On request it also draws
the window as a PNG (:func:`~kicad_skill.adapters.kicad_cli.render.render_window`), the picture an LLM looks at. The
answer is ``yes`` when the window covers some of the board, ``no`` when it lies wholly off it.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from kicad_skill.adapters.kicad_cli.render import render_window
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.inputs import InputError, existing_file, output_file
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routing_inputs import RoleFilesInput
from kicad_skill.domain.pcb.area import Area, AreaNet, AreaPart, board_area
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from kicad_skill.domain.finding import Finding

__all__ = ["MAX_RADIUS", "AreaData", "AreaFindingData", "AreaNetData", "AreaPartData", "report_board_area"]

_COMMAND = "board area"

#: No roles file and no netlist: the roles come from the board alone.
_NO_FILES = RoleFilesInput()

#: The largest window half-side a caller may ask for, mm: a report is about one spot; a bigger window is a board
#: listing, which `board problems` and the lint already give.
MAX_RADIUS = 50.0


class AreaPartData(BaseModel, frozen=True):
    """A part whose courtyard reaches into the window (see :class:`~kicad_skill.domain.pcb.area.AreaPart`)."""

    reference: str
    value: str
    side: str
    centre: tuple[float, float]
    angle: float
    locked: bool
    box: tuple[float, float, float, float]
    block: str
    roles: list[str]


class AreaNetData(BaseModel, frozen=True):
    """A net with copper in the window (see :class:`~kicad_skill.domain.pcb.area.AreaNet`)."""

    name: str
    pads: list[str]
    tracks: int
    vias: int
    zone: bool


class AreaFindingData(BaseModel, frozen=True):
    """A placement lint finding placed in the window."""

    rule: str
    severity: Literal["error", "warning", "info"]
    message: str
    at: tuple[float, float] | None
    items: list[str]


class AreaData(BaseModel, frozen=True):
    """The window around a place and what is in it.

    Attributes:
        board: the board read; it is not written.
        box: the window ``(x0, y0, x1, y1)``, mm.
        parts: the parts whose courtyard reaches into it.
        nets: the nets with copper in it.
        board_mm2: the board area in the window.
        free_mm2: the part of it no courtyard covers (cells about 0.25 mm wide).
        findings: the placement lint's findings placed in it.
        render: the PNG of the window, when one was asked for.
    """

    board: str
    box: tuple[float, float, float, float]
    parts: list[AreaPartData]
    nets: list[AreaNetData]
    board_mm2: float
    free_mm2: float
    findings: list[AreaFindingData]
    render: str | None = None


def report_board_area(
    board: str | Path,
    centre: tuple[float, float],
    *,
    radius: float = 8.0,
    files: RoleFilesInput = _NO_FILES,
    render: str | Path | None = None,
) -> Outcome:
    """What lies in the square of side ``2 * radius`` around ``centre`` on ``board``; the board is not written.

    Args:
        board: the ``.kicad_pcb``.
        centre: the place, mm.
        radius: half the window's side, mm; above 0 and at most :data:`MAX_RADIUS`.
        files: the roles file and the netlist naming what the board alone does not show; none by default.
        render: a ``.png`` to draw the window into (overwritten); its folder must exist.

    Raises:
        InputError: ``board``, the roles file or the netlist is missing or not the expected file, ``radius`` is out
            of range, or ``render`` is not a ``.png`` in an existing folder.
        KicadCliError, RenderError: the picture could not be drawn.
    """
    if not 0 < radius <= MAX_RADIUS:
        raise InputError(f"radius {radius:g} mm is outside 0 to {MAX_RADIUS:g} mm")
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    picture = _picture(render)
    order = order_request(RouteRules(), roles_file=files.roles, netlist_file=files.netlist)
    geo = read_board(read_text(pcb))
    roles = derive_roles(geo, netlist=order.netlist, given=order.given)
    area = board_area(geo, centre, radius, roles=roles, findings=lint_board(geo, roles=roles))
    data = _data(str(pcb), area)
    if picture is not None:
        data = data.model_copy(update={"render": str(render_window(pcb, area.box, picture))})
    return Outcome(command=_COMMAND, answer=Answer.YES if area.board_mm2 > 0 else Answer.NO, data=data)


def _picture(render: str | Path | None) -> Path | None:
    """Where to draw the window, checked before anything is read.

    Raises:
        InputError: not a ``.png``, or its folder does not exist.
    """
    if render is None:
        return None
    if Path(render).suffix.lower() != ".png":
        raise InputError(f"render {render} is not a .png")
    return output_file(render, role="render")


def _data(board: str, area: Area) -> AreaData:
    return AreaData(
        board=board,
        box=area.box,
        parts=[_part(part) for part in area.parts],
        nets=[_net(net) for net in area.nets],
        board_mm2=area.board_mm2,
        free_mm2=area.free_mm2,
        findings=[_finding(finding) for finding in area.findings],
    )


def _part(part: AreaPart) -> AreaPartData:
    return AreaPartData(
        reference=part.reference,
        value=part.value,
        side=part.side,
        centre=part.centre,
        angle=part.angle,
        locked=part.locked,
        box=part.box,
        block=part.block,
        roles=list(part.roles),
    )


def _net(net: AreaNet) -> AreaNetData:
    return AreaNetData(name=net.name, pads=list(net.pads), tracks=net.tracks, vias=net.vias, zone=net.zone)


def _finding(finding: Finding) -> AreaFindingData:
    return AreaFindingData(
        rule=finding.rule,
        severity=finding.severity,
        message=finding.message,
        at=finding.at,
        items=list(finding.items),
    )
