"""The power entry chain: the nets between a supply pin and the edge connector that feeds it.

Boards are written by hand in KiCad 10's form (:mod:`role_fixtures`): a terminal block ``J1`` at an edge, a fuse,
a diode and a regulator whose input pin is typed ``power_in``.
"""

from __future__ import annotations

from role_fixtures import board, ic, pad, part

from kicad_skill.domain.pcb.entry_chain import EntryChain, entry_chains
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import derive_roles

TERMINAL = "TerminalBlock:TerminalBlock_1x02_P5.00mm"
HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"


def two(ref: str, x: float, a: str, b: str) -> str:
    """A two-pad part with pad 1 on ``a`` and pad 2 on ``b``."""
    return part(ref, x, 20, pad("1", -1, 0, a), pad("2", 1, 0, b))


def connector(ref: str = "J1", net: str = "VIN_RAW", *, fp_id: str = TERMINAL) -> str:
    """A two-pin connector at the left edge: pin 1 on ``net``, pin 2 on ground."""
    return part(ref, 3, 20, pad("1", -1, 0, net), pad("2", 1, 0, "GND"), fp_id=fp_id)


def regulator(supply: str = "VIN", *, typed: bool = True) -> str:
    """An IC whose pin 8 is a supply pin on ``supply`` (typed, or guessed from the net name)."""
    return ic("U1", 40, 20, typed=typed, supply=supply)


def chains(*items: str, max_steps: int = 10_000) -> tuple[EntryChain, ...]:
    geometry = read_board(board(*items))
    return entry_chains(geometry, derive_roles(geometry), max_steps=max_steps)


def test_the_chain_runs_from_the_supply_pin_through_diode_and_fuse_to_the_edge_connector() -> None:
    found = chains(connector(), two("F1", 10, "VIN_RAW", "VIN_FUSED"), two("D1", 20, "VIN_FUSED", "VIN"), regulator())
    assert found == (EntryChain(supply="VIN", connector="J1", parts=("F1", "D1"), nets=("VIN_RAW", "VIN_FUSED")),)


def test_a_resistor_is_never_stepped_through_so_a_pull_up_to_a_terminal_is_no_chain() -> None:
    assert chains(connector(net="SIG_IN"), two("R1", 20, "SIG_IN", "VIN"), regulator()) == ()


def test_a_part_whose_other_pad_is_ground_ends_the_walk() -> None:
    assert chains(connector(net="GND"), two("D2", 20, "VIN", "GND"), regulator()) == ()


def test_a_pin_header_is_no_edge_connector_so_it_ends_no_chain() -> None:
    found = chains(connector(fp_id=HEADER), two("F1", 10, "VIN_RAW", "VIN"), regulator())
    assert found == ()


def test_a_branch_that_reaches_no_connector_adds_nothing() -> None:
    found = chains(connector(), two("F1", 10, "VIN_RAW", "VIN"), two("D3", 30, "VIN", "DEAD_END"), regulator())
    assert [chain.nets for chain in found] == [("VIN_RAW",)]


def test_ferrite_beads_and_inductors_are_stepped_through() -> None:
    found = chains(connector(), two("FB1", 10, "VIN_RAW", "VIN_L"), two("L1", 20, "VIN_L", "VIN"), regulator())
    assert [(chain.parts, chain.nets) for chain in found] == [(("FB1", "L1"), ("VIN_RAW", "VIN_L"))]


def test_a_diode_with_three_nets_is_not_stepped_through() -> None:
    # A dual diode joining two inputs (BAT54C): its reference passes, its three nets do not.
    dual = part("D3", 20, 20, pad("1", -1, 0, "VIN_RAW"), pad("2", 1, 0, "VIN_AUX"), pad("3", 0, 1, "VIN"))
    assert chains(connector(), dual, regulator()) == ()


def test_a_supply_pin_guessed_from_its_net_name_starts_a_walk_too() -> None:
    found = chains(connector(), two("F1", 10, "VIN_RAW", "VIN"), regulator(typed=False))
    assert [(chain.supply, chain.nets) for chain in found] == [("VIN", ("VIN_RAW",))]


def test_parallel_fuses_give_one_chain_each_over_the_same_net() -> None:
    found = chains(connector(), two("F1", 10, "VIN_RAW", "VIN"), two("F2", 12, "VIN_RAW", "VIN"), regulator())
    assert sorted(chain.parts for chain in found) == [("F1",), ("F2",)]
    assert {chain.nets for chain in found} == {("VIN_RAW",)}


def test_a_net_on_a_longer_simple_path_is_found_although_a_shorter_one_reaches_the_connector() -> None:
    # VIN -F1- VIN_RAW (connector), and VIN -D1- X -D2- VIN_RAW: X lies on the simple path VIN, X, VIN_RAW.
    found = chains(
        connector(),
        two("F1", 10, "VIN_RAW", "VIN"),
        two("D1", 20, "VIN", "X"),
        two("D2", 30, "X", "VIN_RAW"),
        regulator(),
    )
    assert {net for chain in found for net in chain.nets} == {"VIN_RAW", "X"}


def test_the_search_stops_at_its_step_bound() -> None:
    items = (connector(), two("F1", 10, "VIN_RAW", "VIN"), regulator())
    assert chains(*items, max_steps=1) == ()
    assert len(chains(*items)) == 1


def test_a_supply_net_that_comes_straight_from_the_connector_has_no_chain() -> None:
    assert chains(connector(net="VIN"), regulator()) == ()
