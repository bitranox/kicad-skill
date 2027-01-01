"""Footprints that share one reference: which they are, locking them, and what place-auto makes of them."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from role_fixtures import board, pad, part

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.krt.placer import NearPin
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.place_auto import NET_TIE_HOLD, net_tie_ties, place_board_auto, place_request
from kicad_skill.adapters.operations.place_guard import refuse_shared_references
from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.floorplan import net_tie_anchor, plan_blocks
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.shared_references import lock_footprints, shared_references

if TYPE_CHECKING:
    from pathlib import Path

HOLE = "MountingHole:MountingHole_3.2mm_M3"
BARE = '(pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu" "*.Mask"))'
PLATED = '(pad "1" thru_hole circle (at 0 0) (size 5 5) (drill 3.2) (layers "*.Cu" "*.Mask") (net "GND"))'


def hole(ref: str, x: float, y: float, pad_text: str = BARE) -> str:
    return part(ref, x, y, pad_text, fp_id=HOLE)


def resistor(ref: str, x: float, y: float, *, sheet: str = "", nets: tuple[str, str] = ("A", "B")) -> str:
    return part(ref, x, y, pad("1", -1, 0, nets[0]), pad("2", 1, 0, nets[1]), sheet=sheet)


def locked(footprint: str) -> str:
    return footprint.replace(' (layer "F.Cu")', ' (locked yes) (layer "F.Cu")', 1)


MCU = part("U1", 20, 20, pad("8", -1.5, 0, "+5V"), pad("4", 1.5, 0, "GND"))
TIE = part("NT1", 30, 30, pad("1", -0.5, 0, "GNDA"), pad("2", 0.5, 0, "GND"), fp_id="NetTie:NetTie-2_SMD_Pad0.5mm")


# --- the domain


def test_each_shared_reference_comes_with_its_footprints_in_file_order() -> None:
    geo = read_board(board(hole("REF**", 5, 5), resistor("R1", 20, 10), resistor("REF**", 30, 10)))
    assert {ref: [fp.fp_id for fp in twins] for ref, twins in shared_references(geo).items()} == {
        "REF**": [HOLE, "Lib:X"]
    }


def test_every_footprint_of_a_reference_is_locked_once_and_the_rest_stays_as_written() -> None:
    items = (hole("REF**", 5, 5), locked(hole("REF**", 45, 5)), resistor("R1", 20, 10))
    done = lock_footprints(board(*items), ["REF**"])
    assert done == board(locked(items[0]), items[1], items[2])
    assert [fp.locked for fp in read_board(done).footprints] == [True, True, False]


def test_a_footprint_locked_as_kicad_6_wrote_it_is_not_locked_twice() -> None:
    text = board(hole("REF**", 5, 5).replace(' (layer "F.Cu")', ' locked (layer "F.Cu")', 1))
    assert lock_footprints(text, ["REF**"]) == text


@pytest.mark.parametrize("twins", [(BARE, PLATED), (PLATED, BARE)], ids=["bare first", "plated first"])
def test_a_net_tie_finds_its_pin_on_a_board_whose_holes_share_a_reference(twins: tuple[str, str]) -> None:
    geo = read_board(board(hole("REF**", 5, 5, twins[0]), hole("REF**", 45, 5, twins[1]), MCU, TIE))
    roles = derive_roles(geo)
    anchor = net_tie_anchor(geo.footprint("NT1"), geo, roles)
    assert anchor is not None
    assert (anchor.reference, anchor.number, anchor.net) == ("U1", "4", "GND")
    assert net_tie_ties(geo, roles) == (NearPin("NT1", "2", "U1", "4", NET_TIE_HOLD),)
    assert plan_blocks(geo, roles).regions


def test_a_net_tie_goes_to_the_twin_that_has_its_net() -> None:
    """Two ICs of one reference: the first has no pad on a net of the tie."""
    other = part("U1", 10, 10, pad("1", 0, 0, "SIG"))
    geo = read_board(board(other, MCU, TIE))
    assert net_tie_ties(geo, derive_roles(geo)) == (NearPin("NT1", "2", "U1", "4", NET_TIE_HOLD),)


def test_a_net_tie_goes_to_the_ic_of_its_own_block() -> None:
    other = part("U0", 10, 10, pad("1", 0, 0, "GND"))
    geo = read_board(board(other, MCU, TIE))
    roles = derive_roles(geo, given=GivenRoles(blocks={"U0": "power", "U1": "mcu", "NT1": "mcu"}))
    assert net_tie_ties(geo, roles) == (NearPin("NT1", "2", "U1", "4", NET_TIE_HOLD),)


# --- which boards are refused

IN_BLOCK = GivenRoles(blocks={"R1": "x", "REF**": "x"})


@pytest.mark.parametrize(
    ("twins", "given"),
    [
        ((hole("REF**", 5, 5), resistor("REF**", 30, 10)), None),
        ((resistor("REF**", 30, 10), hole("REF**", 5, 5)), None),
        ((resistor("REF**", 30, 10, sheet="Power"), hole("REF**", 5, 5)), None),
        ((part("REF**", 30, 10, sheet="Power"), hole("REF**", 5, 5)), None),
        ((resistor("REF**", 30, 10), resistor("REF**", 40, 10)), None),
        ((locked(hole("REF**", 5, 5)), resistor("REF**", 30, 10)), None),
        ((hole("REF**", 5, 5), hole("REF**", 45, 5)), IN_BLOCK),
        ((locked(resistor("REF**", 5, 5)), locked(resistor("REF**", 45, 5))), IN_BLOCK),
    ],
    ids=[
        "hole and part",
        "part and hole",
        "a part of a sheet",
        "a part without a net",
        "two parts",
        "one of them locked",
        "holes in a block",
        "locked in a block",
    ],
)
def test_a_part_to_place_that_shares_its_reference_is_refused(twins: tuple[str, str], given: GivenRoles | None) -> None:
    geo = read_board(board(*twins, resistor("R1", 20, 10, sheet="Power")))
    with pytest.raises(InputError) as refused:
        refuse_shared_references(geo, derive_roles(geo, given=given))
    said = str(refused.value)
    assert "REF**" in said
    assert "2 footprints" in said
    assert "reference of its own" in said


@pytest.mark.parametrize(
    "twins",
    [
        (hole("REF**", 5, 5), hole("REF**", 45, 5)),
        (hole("REF**", 5, 5, PLATED), hole("REF**", 45, 5, PLATED)),
        (part("REF**", 5, 5, fp_id="Lib:Logo"), hole("REF**", 45, 5)),
        (locked(resistor("REF**", 5, 5)), locked(resistor("REF**", 45, 5))),
        (hole("REF**", 5, 5), resistor("REF", 45, 5)),
    ],
    ids=["bare holes", "plated holes", "a logo", "both locked", "no twins"],
)
def test_footprints_that_only_stand_may_share_a_reference(twins: tuple[str, str]) -> None:
    geo = read_board(board(*twins, resistor("R1", 20, 10, sheet="Power")))
    refuse_shared_references(geo, derive_roles(geo))


def test_the_message_names_every_shared_reference_and_what_has_it() -> None:
    items = [hole("REF**", 5, 5), resistor("REF**", 30, 10), resistor("R7", 10, 10), resistor("R7", 10, 20)]
    geo = read_board(board(*items, hole("H", 45, 5), hole("H", 45, 35)))
    with pytest.raises(InputError) as refused:
        refuse_shared_references(geo, derive_roles(geo))
    said = str(refused.value)
    assert f"REF** (2 footprints: {HOLE}, Lib:X)" in said
    assert "R7 (2 footprints: Lib:X, Lib:X)" in said
    assert "H (" not in said


# --- through the command


def test_place_auto_refuses_such_a_board_before_the_placer_is_built(tmp_path: Path) -> None:
    file = tmp_path / "b.kicad_pcb"
    items = (hole("REF**", 5, 5), resistor("REF**", 30, 10), resistor("R1", 20, 10, sheet="Power"), MCU, TIE)
    file.write_text(board(*items), encoding="utf-8")
    before = file.read_bytes()
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(InputError, match=r"REF\*\*"):
        place_board_auto(file, request=place_request(PlaceAutoInput(), llm=LlmSettings()), settings=settings)
    shown = CliRunner().invoke(cli, ["board", "place-auto", str(file), "--json-bare"], obj=build_testing)
    assert (shown.exit_code, "REF**" in shown.stdout) == (2, True)
    assert file.read_bytes() == before
    assert not (tmp_path / "cache").exists()
