"""The table of what a plug or a finger goes into: which part falls into which row, and what every row has to hold."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.geometry import FootprintView, read_board
from kicad_skill.domain.pcb.part_kinds import PIN_HEADERS, has_two_ends, part_kind
from kicad_skill.domain.pcb.plug_families import (
    PLUG_FAMILIES,
    Reach,
    is_low,
    needs_plug_room,
    plug_family,
)
from kicad_skill.domain.pcb.plug_room import MOST_BESIDE_LOW

pytestmark = pytest.mark.os_agnostic

_TWO = (pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))
_HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
_DSUB = "Connector_Dsub:DSUB-9_Pins_Vertical_P2.77x2.84mm_MountingHoles"


def _view(ref: str, fp_id: str = "Lib:X", *pads: str) -> FootprintView:
    return read_board(board(part(ref, 10, 10, *(pads or _TWO), fp_id=fp_id))).footprints[0]


@pytest.mark.parametrize(
    ("ref", "fp_id"),
    [
        ("X1", _HEADER),
        ("X1", "PinHeader_1x02_P2.54mm_Vertical"),
        ("X1", "Pin_Headers:Pin_Header_Straight_1x02"),
        ("X1", "Lib:Jumper_Harwin_S1621_P10.9mm"),
        ("X1", "Lib:PinSocket_1x04_P2.54mm_Vertical"),
        ("X1", "Lib:IDC-Header_2x05_P2.54mm_Vertical"),
        ("X1", "Lib:BoxHeader_2x05"),
        ("X1", "Lib:SW_DIP_SPSTx04_Slide_9.78x12.34mm_W7.62mm_P2.54mm"),
        ("X1", "Button_Switch_THT:Push_E-Switch_KS01Q01"),
        ("X1", "Lib:JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical"),
        ("X1", "Lib:Molex_KK-254_AE-6410-02A_1x02_P2.54mm_Vertical"),
        ("X1", "Connector_Harwin:Harwin_M20-7810245_2x02_P2.54mm_Vertical"),
        ("X1", "Lib:TerminalBlock_MaiXu_MX126-5.0-02P_1x02_P5.00mm"),
        ("X1", "Lib:USB_C_Receptacle_GCT_USB4085"),
        ("J1", _DSUB),
        *((f"{letters}1", "Lib:Custom") for letters in ("J", "JP", "CN", "SW")),
        ("J_PROG", "Lib:Custom"),
    ],
)
def test_a_part_something_is_plugged_into_or_a_finger_reaches_needs_room(ref: str, fp_id: str) -> None:
    assert needs_plug_room(_view(ref, fp_id)) is True


@pytest.mark.parametrize(
    ("ref", "fp_id"),
    [
        *((f"{letters}1", "Lib:Custom") for letters in ("P", "CON", "S", "X")),
        ("U1", "Package_DIP:DIP-8_W7.62mm_Socket"),
        ("U1", _HEADER),
        ("XU1", "Package_DIP:DIP-8_W7.62mm_Socket"),
        ("JP1", "Jumper:SolderJumper-2_P1.3mm_Open_Pad1.0x1.5mm"),
        ("J1", "TestPoint:TestPoint_Pad_D1.0mm"),
        ("TP1", _HEADER),
        ("H1", "Connector_Pin:Pin_D1.0mm_L10.0mm"),
        ("J1", "NetTie:NetTie-2_SMD_Pad0.5mm"),
        ("RV1", "Potentiometer_THT:Potentiometer_Alps_RK097_Single_Horizontal_Switch"),
        ("L1", "Inductor_SMD:L_CommonModeChoke_Coilcraft_0603USB"),
        ("D1", "LED_SMD:LED_Lumex_SML-LX0303SIUPGUSB"),
        ("SWCLK1", "Lib:Custom"),
        ("R1", "Resistor_SMD:R_0805_2012Metric"),
        ("", "Lib:Custom"),
    ],
)
def test_a_part_nothing_is_plugged_into_needs_none(ref: str, fp_id: str) -> None:
    assert needs_plug_room(_view(ref, fp_id)) is False


def test_a_mounting_hole_needs_no_room_whatever_its_letters_say() -> None:
    assert needs_plug_room(_view("J1", "MountingHole:MountingHole_3.2mm_M3", pad("1", 0, 0, "GND"))) is False


@pytest.mark.parametrize(
    "fp_id",
    [
        "Connector_Wire:SolderWire-0.5sqmm_1x02_P4.8mm_D0.9mm_OD2.3mm",
        "Connector_Pin:Pin_D1.0mm_L10.0mm",
        "Connector:SpringContact_Harwin_S1941-46R",
        "Button_Switch_SMD:SW_SPST_REED_CT10-XXXX-G1",
        "Jumper:SolderJumper-2_P1.3mm_Open_Pad1.0x1.5mm",
    ],
)
def test_a_soldered_wire_or_a_reed_relay_needs_none_but_is_a_connector_or_a_switch_still(fp_id: str) -> None:
    """Room is all it does not get: which parts belong together and which way they look is asked elsewhere."""
    wire = _view("J1", fp_id)
    assert (plug_family(wire), needs_plug_room(wire)) == (None, False)
    assert has_two_ends(wire) is ("SolderJumper" not in fp_id)


def test_a_jumper_of_solder_pins_stays_in_the_row_of_the_headers() -> None:
    assert part_kind(_view("JP1", "Connector_Wire:SolderWire-0.5sqmm_1x02"), ()) == PIN_HEADERS


# --- which row -----------------------------------------------------------------------------------

_ROWS = [
    ("Connector:Tag-Connect_TC2030-IDC-FP_2x03_P1.27mm_Vertical", "Tag-Connect", 2, 2),
    ("Connector_IDC:IDC-Header_2x05_P2.54mm_Latch6.5mm_Vertical", "IDC, latches drawn open", 1, 1),
    ("Connector_IDC:IDC-Header_2x05_P2.54mm_Latch12.0mm_Vertical", "IDC, latches drawn open", 1, 1),
    ("Connector_IDC:IDC-Header_2x05-1MP_P2.54mm_Latch_Vertical", "IDC, latches drawn shut", 1, 12),
    ("Connector_IDC:IDC-Header_2x05_P2.54mm_Latch_Horizontal", "IDC, latches drawn shut", 1, 12),
    ("Connector_IDC:IDC-Header_2x05_P2.54mm_Vertical", "IDC box without latches", 1.5, 1.5),
    ("Connector_IDC:IDC-Header_2x05_P2.54mm_Horizontal_Lock", "IDC box without latches", 1.5, 1.5),
    ("Own:BoxHeader_2x05", "IDC box without latches", 1.5, 1.5),
    ("Connector_JST:JST_VH_B4P-VH_1x04_P3.96mm_Vertical", "JST VH, upright", 3, 1),
    (
        "Connector_Molex:Molex_Micro-Fit_3.0_43045-0612_2x03_P3.00mm_Vertical",
        "Molex Micro-Fit, Nano-Fit, upright",
        3,
        1,
    ),
    (
        "Connector_Molex:Molex_Mini-Fit_Jr_5566-06A_2x03_P4.20mm_Vertical",
        "Molex Mini-Fit, Mega-Fit, Ultra-Fit, upright",
        4,
        1,
    ),
    ("Connector_FFC-FPC:Hirose_FH12-10S-0.5SH_1x10-1MP_P0.50mm_Horizontal", "FFC, FPC", 1, 1),
    ("Connector_JST:JST_PH_S4B-PH-K_1x04_P2.00mm_Horizontal", "wire housing, plugged from the side", 1, 1),
    ("Connector_JST:JST_VH_S4P-VH_1x04_P3.96mm_Horizontal", "wire housing, plugged from the side", 1, 1),
    ("Connector_Hirose:Hirose_DF13-04P-1.25DS_1x04_P1.25mm_Horizontal", "wire housing, plugged from the side", 1, 1),
    ("Connector_JST:JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical", "wire housing, plugged from above", 1.5, 1.5),
    ("Connector_Molex:Molex_KK-254_AE-6410-04A_1x04_P2.54mm_Vertical", "wire housing, plugged from above", 1.5, 1.5),
    (
        "Connector_Phoenix_MSTB:PhoenixContact_MSTBVA_2,5_4-G-5,08_1x04_P5.08mm_Vertical",
        "pluggable terminal 5 mm (MSTB), upright",
        7,
        1,
    ),
    (
        "Connector_Phoenix_MC:PhoenixContact_MCV_1,5_4-G-3.81_1x04_P3.81mm_Vertical",
        "pluggable terminal 3.5 mm (MC), upright",
        4.5,
        1,
    ),
    ("Connector_Wago:Wago_734-134_1x04_P3.50mm_Vertical", "pluggable terminal 3.5 mm (MC), upright", 4.5, 1),
    (
        "Connector_Phoenix_MC:PhoenixContact_MC_1,5_4-G-3.81_1x04_P3.81mm_Horizontal",
        "pluggable terminal, plugged from the side",
        1,
        1,
    ),
    ("TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2_1x02_P5.00mm", "screw or spring terminal", 1.5, 1),
    ("Connector_Phoenix_SPT:PhoenixContact_SPT_1.5_2-H-3.5_1x02_P3.5mm", "screw or spring terminal", 1.5, 1),
    ("Connector_PinHeader_2.54mm:PinHeader_2x05_P2.54mm_Horizontal", "pin header lying down", 1, 1),
    ("Connector_PinHeader_2.54mm:PinHeader_2x05_P2.54mm_Vertical", "pin header, two rows or more", 1.5, 2.5),
    ("Connector_PinHeader_1.27mm:PinHeader_2x05_P1.27mm_Vertical_SMD", "pin header, two rows or more", 1.5, 2.5),
    (_HEADER, "pin header, one row; jumper", 1.5, 1.5),
    ("Jumper:Jumper_Harwin_S1621_P10.9mm", "pin header, one row; jumper", 1.5, 1.5),
    ("Connector_PinSocket_2.54mm:PinSocket_2x04_P2.54mm_Vertical", "pin socket", 1, 1),
    ("Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal", "USB C, Micro, Mini", 2.2, 2.2),
    ("Connector_USB:USB3_Micro-B_Connfly_DS1104-01", "USB C, Micro, Mini", 2.2, 2.2),
    ("Connector_USB:USB_A_Molex_67643_Horizontal", "USB A, B", 1, 1),
    ("Connector_RJ:RJ45_Amphenol_ARJM11D7", "RJ11, RJ45", 1.5, 1.5),
    ("Connector_BarrelJack:BarrelJack_Horizontal", "barrel jack", 1, 1),
    (_DSUB, "D-Sub, upright", 2.5, 1.5),
    ("Connector_Dsub:DSUB-9_Pins_EdgeMount_P2.77mm", "D-Sub lying down", 1.5, 1.5),
    ("Connector_Coaxial:SMA_Amphenol_132134_Vertical", "SMA", 6, 6),
    ("Connector_Coaxial:BNC_Win_364A2x95_Horizontal", "BNC", 5, 5),
    ("Connector_Coaxial:U.FL_Hirose_U.FL-R-SMT-1_Vertical", "small coaxial (MMCX, U.FL)", 1.5, 1.5),
    ("Connector_Audio:Jack_3.5mm_CUI_SJ1-3533NG_Horizontal", "audio jack", 1, 1),
    ("Connector_Card:microSD_HC_Hirose_DM3AT-SF-PEJM5", "card slot", 1, 1),
    ("Button_Switch_SMD:SW_DIP_SPSTx04_Slide_6.7x11.72mm_W6.73mm_P2.54mm", "DIP, slide or lever switch", 1, 1),
    ("Button_Switch_SMD:Nidec_Copal_CAS-120A", "DIP, slide or lever switch", 1, 1),
    ("Button_Switch_THT:SW_PUSH_6mm", "push button", 3, 3),
    ("Button_Switch_THT:Push_E-Switch_KS01Q01", "push button", 3, 3),
    ("Connector_Samtec_HLE_THT:Samtec_HLE-104-02-xx-DV-TE_2x04_P2.54mm", "connector of unknown type", 2, 2),
    ("Own:Something", "connector of unknown type", 2, 2),
]


@pytest.mark.parametrize(("fp_id", "name", "sides", "ends"), _ROWS)
def test_each_connector_of_kicad_s_libraries_falls_into_its_row(
    fp_id: str, name: str, sides: float, ends: float
) -> None:
    family = plug_family(_view("J1", fp_id))
    assert family is not None
    assert (family.name, family.sides.room, family.ends.room) == (name, sides, ends)


def test_every_row_but_the_one_told_by_the_reference_has_a_part_in_these_tests() -> None:
    told = {name for _, name, _, _ in _ROWS}
    assert [family.name for family in PLUG_FAMILIES if family.name not in told] == [
        "jumper or switch, told by its reference"
    ]


@pytest.mark.parametrize(
    "name",
    [
        "IDC-Header_2x05_P2.54mm_Latch_Vertical",
        "JST_VH_B4P-VH_1x04_P3.96mm_Vertical",
        "Molex_Micro-Fit_3.0_43045-0612_2x03_P3.00mm_Vertical",
        "Molex_Mini-Fit_Jr_5566-06A_2x03_P4.20mm_Vertical",
    ],
)
def test_a_latch_that_swings_beside_the_part_is_known_from_a_copy_in_an_own_library_too(name: str) -> None:
    """These four alone want their room beside a low part as well."""
    ours = plug_family(_view("J1", f"Own:{name}"))
    assert ours is not None
    assert not ours.over_low
    assert plug_family(_view("J1", name)) == ours


def test_no_other_row_wants_all_its_room_beside_a_low_part() -> None:
    assert sum(not family.over_low for family in PLUG_FAMILIES) == 4


@pytest.mark.parametrize(("ref", "room"), [("J1", 2), ("CN2", 2), ("JP1", 1.5), ("SW1", 1.5)])
def test_what_only_its_reference_tells(ref: str, room: float) -> None:
    family = plug_family(_view(ref, "Own:Something"))
    assert family is not None
    assert (family.sides.room, family.ends.room) == (room, room)


def test_a_row_that_asks_for_room_on_two_sides_only_is_refused() -> None:
    """From the side without room a part could come as near as it likes, and :func:`needs_plug_room` would say yes."""
    row = PLUG_FAMILIES[0]
    for spoilt in ({"sides": Reach(0, 0)}, {"ends": Reach(0, 0)}):
        with pytest.raises(ValueError, match="needs room at its sides and at its ends"):
            replace(row, **spoilt)


def test_names_are_told_apart() -> None:
    assert len({family.name for family in PLUG_FAMILIES}) == len(PLUG_FAMILIES)


# --- low parts -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        *("R_0805_2012Metric", "C_1210_3225Metric_Pad1.33x2.70mm_HandSolder", "L_0402_1005Metric", "R_0603"),
        *("D_0603_1608Metric", "LED_1206_3216Metric", "R_01005_0402Metric"),
        *("D_SOD-123", "D_SOD-323_HandSoldering", "D_SC-80"),
        *("SOT-23", "SOT-23-6", "TSOT-23-5", "SOT-23W", "SOT-323_SC-70", "SOT-363_SC-70-6", "SOT-89-3", "SC-59"),
    ],
)
def test_a_flat_part_is_low_whatever_its_library(name: str) -> None:
    assert is_low(_view("R1", f"Own:{name}"))
    assert is_low(_view("R1", name))


@pytest.mark.parametrize(
    "fp_id",
    [
        "Capacitor_SMD:CP_Elec_6.3x5.4",
        "Capacitor_Tantalum_SMD:CP_EIA-3528-21_Kemet-B",
        "Capacitor_SMD:C_1812_4532Metric",
        "Resistor_SMD:R_2512_6332Metric",
        "Diode_SMD:D_MiniMELF",
        "Diode_SMD:D_SMA",
        "Inductor_SMD:L_Bourns_SRN6045TA",
        "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal",
        "Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        "Package_TO_SOT_SMD:SOT-227",
        "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        "Jumper:SolderJumper-2_P1.3mm_Open_Pad1.0x1.5mm",
        "Own:Something",
    ],
)
def test_what_is_taller_or_not_known_is_not_low(fp_id: str) -> None:
    assert not is_low(_view("R1", fp_id))


# --- the page the user reads ---------------------------------------------------------------------

_PAGE = Path(__file__).parents[1] / "skills" / "kicad-skill" / "references" / "design-rules.md"
_HEADING = "## Room for a plug, by type\n"


def _section() -> str:
    return _PAGE.read_text(encoding="utf-8").split(_HEADING, 1)[1].split("\n## ", 1)[0]


def _told(reach: Reach) -> str:
    return f"{reach.room:g} = {reach.reach:g} + {reach.margin:g}"


def test_the_table_of_the_design_rules_is_this_table() -> None:
    lines = [line for line in _section().splitlines() if line.startswith("|")]
    cells = [tuple(cell.strip() for cell in line.strip("|").split("|")) for line in lines[2:]]
    assert cells == [
        (one.name, one.told_by, _told(one.sides), _told(one.ends), "yes" if one.over_low else "no", one.source)
        for one in PLUG_FAMILIES
    ]


def test_the_pages_give_no_room_beside_the_table_but_the_one_at_a_low_part() -> None:
    """A figure said twice goes stale in one of the two places."""
    prose = "\n".join(line for line in _section().split("Two things", 1)[0].splitlines() if not line.startswith("|"))
    assert re.findall(r"[\d.]+ mm", prose) == [f"{MOST_BESIDE_LOW:g} mm", "2 mm"]  # the other is a part's height
    for page in ("design-rules.md", "pcb-placement.md", "mcp-tools.md"):
        text = _PAGE.with_name(page).read_text(encoding="utf-8")
        for paragraph in re.split(r"\n(?=- |\d+\. |\n)", text.replace(_section(), "")):
            if "--plug-room" in paragraph or "`plug_room`" in paragraph:
                assert re.findall(r"\d+(?:\.\d+)?\s+mm at (?:each|its)", paragraph) == []
