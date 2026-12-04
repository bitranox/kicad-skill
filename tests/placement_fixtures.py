"""Netlists for the placement helper tests: a linear power supply block and a small MCU block.

The power block has the topology of a typical input stage: connector, polyfuse and reverse
polarity diode in series, a TVS and two input capacitors from the input rail to ground, a 7805,
two output capacitors and a power LED with its resistor. ``extra`` adds a part on another sheet
that also uses VIN, so the block's VIN leaves it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_fixtures import make_netlist

if TYPE_CHECKING:
    from kicad_skill.schematic import Netlist, PinRef

POWER_PARTS = {
    "J1": ("Connector_Generic:Conn_01x02", "PWR 12-24V"),
    "F1": ("Device:Polyfuse", "0.5A/60V"),
    "D1": ("Device:D_Schottky", "1N5819"),
    "D2": ("Device:D_Zener", "P6KE30A"),
    "C1": ("Device:C_Polarized", "47u/50V"),
    "C2": ("Device:C", "100n/100V"),
    "U1": ("Regulator_Linear:L7805", "L7805"),
    "C3": ("Device:C_Polarized", "47u/50V"),
    "C4": ("Device:C", "100n"),
    "R1": ("Device:R", "2k2"),
    "D3": ("Device:LED", "green PWR"),
}


def power_nets() -> dict[str, set[PinRef]]:
    """The power block's nets."""
    return {
        "VIN_RAW": {("J1", "1"), ("F1", "1")},
        "VIN_FUSED": {("F1", "2"), ("D1", "2")},
        "VIN": {("D1", "1"), ("D2", "1"), ("C1", "1"), ("C2", "1"), ("U1", "1")},
        "+5V": {("U1", "3"), ("C3", "1"), ("C4", "1"), ("R1", "1")},
        "LED_A": {("R1", "2"), ("D3", "2")},
        "GND": {
            ("J1", "2"),
            ("D2", "2"),
            ("C1", "2"),
            ("C2", "2"),
            ("U1", "2"),
            ("C3", "2"),
            ("C4", "2"),
            ("D3", "1"),
        },
    }


def power_block(*, extra: bool = False) -> Netlist:
    """The power block; with ``extra``, divider resistor R9 on another sheet also hangs on VIN."""
    parts, nets = dict(POWER_PARTS), power_nets()
    if extra:
        parts["R9"] = ("Device:R", "100k")
        nets["VIN"].add(("R9", "1"))
        nets["VIN_SENSE"] = {("R9", "2")}
    return make_netlist(parts, nets)


def mcu_block() -> Netlist:
    """An ATtiny45 with decoupling, a pull-up on its top right pin and a pull-down on its bottom right pin.

    4u7 and 100n on VCC; the PWM output sits between the pulled pins; pins 2, 3 and 7 stay open.
    """
    return make_netlist(
        {
            "U2": ("MCU_Microchip_ATtiny:ATtiny45-20P", "ATtiny45-20P"),
            "C5": ("Device:C", "4u7"),
            "C6": ("Device:C", "100n"),
            "R4": ("Device:R", "10k"),
            "R5": ("Device:R", "100k"),
        },
        {
            "+5V": {("U2", "8"), ("C5", "1"), ("C6", "1"), ("R4", "1")},
            "GND": {("U2", "4"), ("C5", "2"), ("C6", "2"), ("R5", "2")},
            "~{CS}": {("U2", "5"), ("R4", "2")},
            "EN": {("U2", "1"), ("R5", "1")},
            "PWM_OUT": {("U2", "6")},
        },
    )
