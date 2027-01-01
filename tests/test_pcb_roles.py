"""Part roles of a board: blocks, supply pins, decoupling, edge connectors and the caller's roles.

Boards are written by hand in KiCad 10's form (pad positions relative to the part, nets on the pads);
netlists in the form SKiDL and KiCad write (``sheetpath``, ``pintype``, ``design``/``tool``).
"""

from __future__ import annotations

import pytest
from role_fixtures import board, cap, ic, pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import (
    BlockSource,
    GivenRoles,
    PinTypeSource,
    Roles,
    RolesFileError,
    SupplyKind,
    derive_roles,
    given_roles_from_toml,
    is_ground_net,
    normalise_block,
)
from kicad_skill.domain.schematic.netlist import Netlist, parse_netlist


def roles(*items: str, netlist: Netlist | None = None, given: GivenRoles | None = None) -> Roles:
    return derive_roles(read_board(board(*items)), netlist=netlist, given=given)


def netlist(parts: dict[str, str], *, tool: str = "SKiDL (3.0.0)", types: str = "") -> Netlist:
    """A netlist placing each part on a sheet path; ``types`` is extra ``(net ...)`` text with pin types."""
    comps = "".join(f'(comp (ref "{r}") (value "x") (sheetpath (names "{s}")))' for r, s in parts.items())
    design = f'(design (tool "{tool}"))' if tool else ""
    return parse_netlist(f"(export (version E) {design} (components {comps}) (nets {types}))")


# --- blocks ----------------------------------------------------------------------------------


def test_skidl_group_names_lose_their_counter_and_the_root_is_no_block() -> None:
    net = netlist({"U1": "/power_input1/", "R1": "/stage2_1/", "H1": "/"})
    found = roles(part("U1", 10, 10), part("R1", 20, 10), part("H1", 30, 10), netlist=net)
    assert dict(found.blocks) == {"U1": "power_input", "R1": "stage2", "H1": ""}
    assert found.block_sources["U1"] is BlockSource.NETLIST
    assert found.block_sources["H1"] is BlockSource.NONE


def test_two_instances_of_one_skidl_group_keep_their_counters() -> None:
    net = netlist({"R1": "/ch1/", "R2": "/ch2/", "R3": "/power1/"})
    found = roles(part("R1", 10, 10), part("R2", 20, 10), part("R3", 30, 10), netlist=net)
    assert dict(found.blocks) == {"R1": "ch1", "R2": "ch2", "R3": "power"}


def test_a_netlist_not_from_skidl_keeps_its_sheet_names() -> None:
    found = roles(part("R1", 10, 10), netlist=netlist({"R1": "/Power1/"}, tool="Eeschema 10.0.8"))
    assert dict(found.blocks) == {"R1": "Power1"}


def test_nested_skidl_groups_join_with_a_slash() -> None:
    assert normalise_block("/mcu1/clock1/", skidl=True) == "mcu/clock"


def test_the_board_sheet_name_serves_without_a_netlist_and_the_caller_overrides_both() -> None:
    found = roles(part("R1", 10, 10, sheet="Power"), part("R2", 20, 10), given=GivenRoles(blocks={"R2": "mcu"}))
    assert dict(found.blocks) == {"R1": "Power", "R2": "mcu"}
    assert found.block_sources["R1"] is BlockSource.BOARD
    assert found.block_sources["R2"] is BlockSource.GIVEN
    over = roles(part("R1", 10, 10), netlist=netlist({"R1": "/a1/"}), given=GivenRoles(blocks={"R1": "b"}))
    assert dict(over.blocks) == {"R1": "b"}


def test_members_lists_a_blocks_parts() -> None:
    net = netlist({"R1": "/a1/", "R2": "/b1/", "R3": "/a1/"})
    found = roles(part("R1", 10, 10), part("R2", 20, 10), part("R3", 30, 10), netlist=net)
    assert found.members("a") == ("R1", "R3")


# --- supply pins and grounds -----------------------------------------------------------------


def test_supply_pins_come_from_pad_pin_types_and_ground_pins_are_not_supply_pins() -> None:
    found = roles(ic("U1", 20, 20))
    (pin,) = found.supply_pins
    assert (pin.name, pin.net, pin.kind, pin.source) == ("U1.8", "+5V", SupplyKind.INPUT, PinTypeSource.PAD)
    assert "GND" in found.grounds


def test_supply_pins_come_from_the_netlist_when_the_board_pads_carry_no_type() -> None:
    types = '(net (code 1) (name "+5V") (node (ref "U1") (pin "8") (pintype "POWER-OUT")))'
    found = roles(ic("U1", 20, 20, typed=False), netlist=netlist({"U1": "/a1/"}, types=types))
    (pin,) = found.supply_pins
    assert (pin.name, pin.kind, pin.source) == ("U1.8", SupplyKind.OUTPUT, PinTypeSource.NETLIST)
    assert found.notes == ()


def test_an_ic_without_any_pin_type_gets_supply_pins_guessed_from_net_names_and_a_note() -> None:
    found = roles(ic("U1", 20, 20, typed=False))
    (pin,) = found.supply_pins
    assert (pin.name, pin.source) == ("U1.8", PinTypeSource.NET_NAME)
    (note,) = found.notes
    assert "U1" in note and "+5V" in note


def test_no_guess_for_a_part_whose_pins_are_typed_but_not_as_power_nor_for_a_non_ic() -> None:
    types = '(net (code 1) (name "+5V") (node (ref "U1") (pin "8") (pintype "PASSIVE")))'
    assert roles(ic("U1", 20, 20, typed=False), netlist=netlist({"U1": "/a1/"}, types=types)).supply_pins == ()
    assert roles(part("R1", 20, 20, pad("1", -1, 0, "+5V"), pad("2", 1, 0, "X"))).supply_pins == ()


@pytest.mark.parametrize("name", ["GND", "GNDA", "/x/AGND", "VSS", "VSSA", "0V", "0v", "/psu/0V", "PWR/0V"])
def test_a_ground_is_named_gnd_vss_or_0v(name: str) -> None:
    assert is_ground_net(name)


@pytest.mark.parametrize("name", ["+5V", "SIG", "10V", "+0V9", "0V9", "+0V", "0V_REF", "0V/SIG", "COM", "Earth", ""])
def test_control_no_other_name_is_taken_for_a_ground(name: str) -> None:
    assert not is_ground_net(name)


def test_a_0v_pin_of_an_ic_is_its_ground_and_no_supply_pin() -> None:
    derived = roles(part("U1", 20, 20, pad("1", -1, 0, "0V"), pad("2", 1, 0, "10V")))
    assert derived.grounds == {"0V"}
    assert [(pin.pad, pin.net) for pin in derived.supply_pins] == [("2", "10V")]


# --- decoupling ------------------------------------------------------------------------------


def test_a_capacitor_between_ground_and_a_supply_net_decouples_the_nearest_supply_pin_of_that_net() -> None:
    found = roles(ic("U1", 20, 20), ic("U2", 40, 20), cap("C1", 36, 20, "100n"), cap("C2", 15, 20, "10u"))
    by_cap = {d.capacitor: d for d in found.decoupling}
    assert by_cap["C1"].serves.name == "U2.8"
    assert (by_cap["C1"].supply_pad, by_cap["C1"].ground_pad, by_cap["C1"].bulk) == ("1", "2", False)
    assert by_cap["C2"].serves.name == "U1.8"
    assert by_cap["C2"].bulk and by_cap["C2"].farads == pytest.approx(10e-6)


def test_a_capacitor_serves_the_supply_pin_of_its_own_block_before_a_nearer_one_of_another() -> None:
    items = (ic("U1", 20, 20), ic("U2", 40, 20), cap("C1", 36, 20, "100n"))
    assert roles(*items).decoupling[0].serves.name == "U2.8"
    given = GivenRoles(blocks={"U1": "mcu", "C1": "mcu", "U2": "out"})
    assert roles(*items, given=given).decoupling[0].serves.name == "U1.8"
    alone = GivenRoles(blocks={"C1": "filter", "U1": "mcu", "U2": "out"})
    assert roles(*items, given=alone).decoupling[0].serves.name == "U2.8"  # its block has no supply pin


def test_a_capacitor_not_between_ground_and_a_supply_net_is_no_decoupling() -> None:
    found = roles(ic("U1", 20, 20), cap("C1", 10, 10, "100n", supply="SIG"), cap("C2", 30, 10, "100n", ground="X"))
    assert found.decoupling == ()


def test_a_value_that_is_no_capacitance_is_not_bulk() -> None:
    (dec,) = roles(ic("U1", 20, 20), cap("C1", 15, 20, "big")).decoupling
    assert dec.farads is None and not dec.bulk


# --- connectors ------------------------------------------------------------------------------


def test_terminal_blocks_belong_at_an_edge_and_pin_headers_do_not() -> None:
    found = roles(
        part("J1", 10, 10, fp_id="TerminalBlock:TerminalBlock_MaiXu_MX126-5.0-02P_1x02_P5.00mm"),
        part("J2", 20, 10, fp_id="Connector_JST:JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical"),
        part("J5", 30, 10, fp_id="Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm_Vertical"),
        part("JP1", 40, 10, fp_id="Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"),
        part("R1", 10, 30, fp_id="Connector_Wire:SolderWire"),
    )
    assert found.edge_connectors == {"J1", "J2"}


def test_the_caller_adds_and_removes_edge_connectors() -> None:
    given = GivenRoles(edge_connectors=frozenset({"J5"}), inboard_connectors=frozenset({"J1"}))
    found = roles(
        part("J1", 10, 10, fp_id="TerminalBlock:TB"),
        part("J5", 30, 10, fp_id="Connector_PinHeader_2.54mm:PinHeader_2x03"),
        given=given,
    )
    assert found.edge_connectors == {"J5"}


# --- caller-only roles -----------------------------------------------------------------------


def test_caller_roles_pass_through_and_unknown_names_are_refused() -> None:
    given = GivenRoles(
        heat_sources=frozenset({"U1"}),
        precision_analog=frozenset({"R1"}),
        overhang=frozenset({"R1"}),
        power_entry=("J1", "U1"),
    )
    found = roles(part("U1", 10, 10), part("R1", 20, 10), part("J1", 30, 10), given=given)
    assert (found.heat_sources, found.precision_analog, found.overhang) == ({"U1"}, {"R1"}, {"R1"})
    assert found.power_entry == ("J1", "U1")
    with pytest.raises(ValueError, match="U9"):
        roles(part("U1", 10, 10), given=GivenRoles(heat_sources=frozenset({"U9"})))


def test_a_roles_toml_reads_into_given_roles() -> None:
    text = 'heat_sources = ["U1"]\npower_entry = ["J1", "F1", "U1"]\n[blocks]\nNT1 = "mcu"\n'
    given = given_roles_from_toml(text)
    assert given.heat_sources == {"U1"} and given.power_entry == ("J1", "F1", "U1")
    assert given.blocks == {"NT1": "mcu"}


def test_a_roles_toml_with_an_unknown_key_or_bad_toml_is_refused_naming_the_problem() -> None:
    with pytest.raises(RolesFileError, match="heat_source"):
        given_roles_from_toml('heat_source = ["U1"]\n')
    with pytest.raises(RolesFileError, match="not TOML"):
        given_roles_from_toml("heat_sources = [\n")
    with pytest.raises(RolesFileError, match="power_entry"):
        given_roles_from_toml('power_entry = ["' + "x" * 65 + '"]\n')
