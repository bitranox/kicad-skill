"""The text lines of ``board redraw-tracks``: the data as JSON, then what the user is to look at before going on."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.operations.redraw_tracks import RedrawData
from kicad_skill.domain.pcb.board_groups import shown_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

__all__ = ["redraw_lines"]


def redraw_lines(data: BaseModel, *, as_json: Callable[[BaseModel], str]) -> list[str] | None:
    """The text lines of a ``redraw-tracks`` result, its data printed by ``as_json``, else ``None``.

    A ground pour that shrank comes last, one line each: within a hundred lines of figures nobody would see it.
    """
    if not isinstance(data, RedrawData):
        return None
    shrunk = [
        f"warning: the ground pour of {shown_name(one.net)} keeps {one.percent:.1f}% of its area, "
        f"{one.after:.1f} of {one.before:.1f} mm2"
        for one in data.shrunk_pours
    ]
    return [as_json(data), *shrunk]
