"""How the reasons a user reads in ``data`` are spelled: words joined by hyphens, as the options are."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kicad_skill.domain.pcb.ground_vias import StayReason, ViaReason
from kicad_skill.domain.pcb.redraw_error import RedrawReason
from kicad_skill.domain.pcb.redraw_keep import KeepReason
from kicad_skill.domain.pcb.screw_rings import RingReason

if TYPE_CHECKING:
    from enum import Enum


@pytest.mark.parametrize("reasons", [StayReason, ViaReason, RedrawReason, KeepReason, RingReason])
def test_a_reason_is_spelled_as_its_name_with_hyphens(reasons: type[Enum]) -> None:
    assert [one.value for one in reasons] == [one.name.lower().replace("_", "-") for one in reasons]


def test_a_via_that_stays_has_the_same_reason_in_both_commands() -> None:
    assert {one.value for one in StayReason} <= {one.value for one in KeepReason}
