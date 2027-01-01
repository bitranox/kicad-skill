"""The silkscreen limits of one board: the fab's, or its own project's where those ask for more.

KiCad's DRC judges silkscreen text by the constraints of the ``.kicad_pro`` beside the board (Board Setup, Design
Rules, Constraints). A label placed by the fab's limits alone fails that check on a board that asks for more, so every
command that places labels takes its limits from :func:`board_silk_limits`.

KiCad writes every constraint into the project file, and ``min_silk_clearance`` as ``0.0`` until somebody sets it (19
of the 21 projects at hand, KiCad's own templates among them). So ``0`` is read as "not set", like a missing key: the
fab's limit holds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, Field

from kicad_skill.adapters.input_files import capped_bytes, parsed_json, validated
from kicad_skill.domain.pcb.silk import SilkLimits

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["board_silk_limits"]

_PROJECT_SUFFIX = ".kicad_pro"
_MAX_PROJECT_BYTES = 4 << 20  # KiCad's own templates are under 20 KB; net classes of a big design add some more

_Length = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]


class _Rules(BaseModel, frozen=True):
    """The silkscreen constraints, mm; ``0`` when not set."""

    min_text_height: _Length = 0.0
    min_text_thickness: _Length = 0.0
    min_silk_clearance: _Length = 0.0


class _DesignSettings(BaseModel, frozen=True):
    rules: _Rules = _Rules()


class _Board(BaseModel, frozen=True):
    design_settings: _DesignSettings = _DesignSettings()


class _Project(BaseModel, frozen=True):
    """The one path of a project file read here; everything else in it is ignored."""

    board: _Board = _Board()


def board_silk_limits(pcb: Path) -> SilkLimits:
    """The limits a label on ``pcb`` has to keep: the fab's, each raised to the project's where that is larger.

    The silk clearance holds against the board edge as well: KiCad's ``silk_edge_clearance`` checks it by the same
    constraint.

    Args:
        pcb: the board file; its project is the ``.kicad_pro`` of the same name beside it.

    Returns:
        The fab's limits when there is no project file, or it sets none of the three constraints.

    Raises:
        InputError: the project file is no JSON, or a constraint in it is no number of 0 or more (the file and the
            key are named).

    Example:
        >>> import tempfile
        >>> from pathlib import Path
        >>> with tempfile.TemporaryDirectory() as folder:
        ...     project = Path(folder, "b.kicad_pro")
        ...     _ = project.write_text('{"board": {"design_settings": {"rules": {"min_text_height": 1.2}}}}')
        ...     limits = board_silk_limits(Path(folder, "b.kicad_pcb"))
        >>> limits.min_height, limits.min_pen
        (1.2, 0.15)
    """
    fab = SilkLimits()
    source = pcb.with_suffix(_PROJECT_SUFFIX)
    if not source.is_file():
        return fab
    with source.open("rb") as stream:
        raw = capped_bytes(stream, source=source, max_bytes=_MAX_PROJECT_BYTES)
    rules = validated(_Project, parsed_json(raw, source=source), source=source).board.design_settings.rules
    return SilkLimits(
        min_height=max(fab.min_height, rules.min_text_height),
        min_pen=max(fab.min_pen, rules.min_text_thickness),
        clearance=max(fab.clearance, rules.min_silk_clearance),
        edge=max(fab.edge, rules.min_silk_clearance),
    )
