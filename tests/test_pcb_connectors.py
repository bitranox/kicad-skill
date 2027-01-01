"""What counts as a connector: by its letters where they are proof, by its footprint where they are not."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad, part
from test_part_kinds import _view  # pyright: ignore[reportPrivateUsage] - the one-part board of the sibling test

from kicad_skill.domain.pcb.connectors import is_connector, is_edge_connector, is_looked_for
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.part_kinds import StandReason, standing
from kicad_skill.domain.pcb.plug_families import needs_plug_room
from kicad_skill.domain.pcb.roles import derive_roles

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.domain.pcb.geometry import FootprintView

_BLOCK = "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2-5.08_1x02_P5.08mm_Horizontal"
_JST = "Connector_JST:JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical"
_HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
_OLD_HEADER = "Pin_Headers:Pin_Header_Straight_1x02_Pitch2.54mm"
_SOCKET = "Connector_PinSocket_2.54mm:PinSocket_1x04_P2.54mm_Vertical"
_CRYSTAL = "Crystal:Crystal_HC49-4H_Vertical"
_SWITCH = "Button_Switch_THT:SW_DIP_SPSTx04_Slide_9.78x12.34mm_W7.62mm_P2.54mm"
_SOLDER_JUMPER = "Jumper:SolderJumper-2_P1.3mm_Open_Pad1.0x1.5mm"

#: Reference, footprint, and the answers: a connector, one that takes a wire from outside, looked for, plug room.
_ANSWERS = [
    *((ref, _BLOCK, "yes yes yes yes") for ref in ("J1", "P1", "CN1", "CON1", "X1", "S1", "TB1", "KL1", "X1A", "")),
    *((ref, _JST, "yes yes yes yes") for ref in ("J1", "CN2", "X2", "BT1")),
    *((ref, _HEADER, "yes no yes yes") for ref in ("J5", "P5", "CN5", "X5")),
    *((ref, _OLD_HEADER, "yes no yes yes") for ref in ("J5", "X5")),
    *((ref, "Lib:Custom", "yes yes yes yes") for ref in ("J1", "CN1", "J_PROG")),
    *((ref, "Lib:Custom", "no no no no") for ref in ("P1", "S1", "CON1", "X1", "TB1")),
    ("X1", _CRYSTAL, "no no no no"),
    ("U1", _SOCKET, "no no no no"),
    ("U1", _BLOCK, "no no no no"),
    ("ISP1", _HEADER, "no no no yes"),
    ("R1", "Connector_Wire:SolderWire", "no no no no"),
    ("TP1", _HEADER, "no no no no"),
    ("JP1", _HEADER, "no no yes yes"),
    ("JP1", _SOLDER_JUMPER, "no no yes no"),
    ("SW1", _SWITCH, "no no yes yes"),
    ("S1", _SWITCH, "no no yes yes"),
    ("TP1", "TestPoint:TestPoint_Pad_D1.0mm", "no no no no"),
    ("X1", "TestPoint:TestPoint_Pad_D1.0mm", "no no no no"),
    ("H1", "MountingHole:MountingHole_3.2mm_M3", "no no no no"),
    ("H1", _BLOCK, "no no no no"),
]


@pytest.mark.parametrize(("ref", "fp_id", "answers"), _ANSWERS)
def test_one_answer_decides_what_a_connector_is(ref: str, fp_id: str, answers: str) -> None:
    view = _view(ref, fp_id)
    asked: tuple[Callable[[FootprintView], bool], ...]
    asked = (is_connector, is_edge_connector, is_looked_for, needs_plug_room)
    assert " ".join("yes" if question(view) else "no" for question in asked) == answers


@pytest.mark.parametrize(
    ("ref", "fp_id", "stands"),
    [
        ("CN1", _BLOCK, True),
        ("X1", _BLOCK, True),
        ("J1", _BLOCK, True),
        ("X1", _CRYSTAL, False),
        ("J1", _HEADER, False),
    ],
)
def test_a_connector_stands_whatever_its_letters(ref: str, fp_id: str, stands: bool) -> None:
    text = board(part(ref, 25, 37, pad("1", -1, 0, "A"), pad("2", 1, 0, "B"), fp_id=fp_id))
    view = read_board(text)
    reasons = standing(view, derive_roles(view), hot=(), fixed=())
    assert reasons == ({ref: StandReason.EDGE_CONNECTOR} if stands else {})


@pytest.mark.parametrize("ref", ["J1", "X1"])
def test_the_lint_wants_a_terminal_block_at_the_edge_and_lets_its_pads_come_near(ref: str) -> None:
    def rules(x: float) -> set[str]:
        text = board(part(ref, x, 20, pad("1", -1, 0, "A"), pad("2", 1, 0, "B"), fp_id=_BLOCK))
        return {finding.rule for finding in lint_board(read_board(text))} & {"connector-edge", "pad-edge-distance"}

    assert (rules(25), rules(2.2)) == ({"connector-edge"}, set())
