"""How often a piece of work reads the text it was given: counted, not timed, so a loaded machine changes nothing."""

from __future__ import annotations

import cProfile
from typing import TYPE_CHECKING

from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Callable


def reads(work: Callable[[], object]) -> int:
    """The calls of :func:`~kicad_skill.domain.sexpr.spans` in ``work``: every reading of a board's items is one."""
    profile = cProfile.Profile()
    profile.enable()
    try:
        work()
    finally:
        profile.disable()
    return sum(entry.callcount for entry in profile.getstats() if entry.code is spans.__code__)
