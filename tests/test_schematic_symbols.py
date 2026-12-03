"""Symbols read from the installed KiCad libraries."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from kicad_fixtures import SYSTEM_SYMBOL_DIR, needs_library

from kicad_skill.domain.sexpr import head
from kicad_skill.schematic import SymbolLibrary, default_symbol_dirs

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_library


def test_the_kicad_symbol_dir_variable_wins_over_the_system_dir(tmp_path: Path) -> None:
    assert default_symbol_dirs({"KICAD10_SYMBOL_DIR": str(tmp_path)}) == [tmp_path]
    assert default_symbol_dirs({}) == [SYSTEM_SYMBOL_DIR]


@pytest.fixture(scope="module")
def lib() -> SymbolLibrary:
    return SymbolLibrary()


def _heads(node: Any) -> list[str]:
    if not isinstance(node, list):
        return []
    items = cast("list[Any]", node)
    found = [head(items)]
    for child in items:
        found.extend(_heads(child))
    return found


def test_pins_carry_number_name_and_connection_point(lib: SymbolLibrary) -> None:
    pins = {p.number: p for p in lib.load("Device:R").pins}
    assert pins["1"].at == pytest.approx((0.0, 3.81))
    assert pins["2"].at == pytest.approx((0.0, -3.81))
    names = {p.name: p.number for p in lib.load("Regulator_Linear:L7805").pins}
    assert names == {"IN": "1", "GND": "2", "OUT": "3"}


def test_the_body_spans_the_outline_and_the_pins(lib: SymbolLibrary) -> None:
    assert lib.load("Device:R").body == pytest.approx((-1.016, -3.81, 1.016, 3.81))


def test_reference_and_value_positions_come_from_the_library(lib: SymbolLibrary) -> None:
    fields = lib.load("Regulator_Linear:L7805").fields
    assert fields["Reference"] == pytest.approx((-3.81, 3.175))
    assert fields["Value"] == pytest.approx((0.0, 3.175))


def test_a_multi_unit_part_lists_its_pins_per_unit(lib: SymbolLibrary) -> None:
    sym = lib.load("74xx:74LS125")
    assert sym.units == 5
    assert {p.number for p in sym.unit_pins(1)} == {"1", "2", "3"}
    assert {p.number for p in sym.unit_pins(5)} == {"7", "14"}


def test_a_power_symbol_is_marked_as_one(lib: SymbolLibrary) -> None:
    assert lib.load("power:GND").is_power
    assert not lib.load("Device:R").is_power


def test_a_derived_symbol_gets_its_parents_pins_and_is_embedded_flat(lib: SymbolLibrary) -> None:
    child = lib.load("Regulator_Linear:ADP7142ARDZ-1.8")
    parent = lib.load("Regulator_Linear:ADP7142ARDZ")
    assert {(p.number, p.name) for p in child.pins} == {(p.number, p.name) for p in parent.pins}
    assert child.definition[1] == "Regulator_Linear:ADP7142ARDZ-1.8"
    assert "extends" not in _heads(child.definition)
    units = [x[1] for x in child.definition if head(x) == "symbol"]
    assert units and all(name.startswith("ADP7142ARDZ-1.8_") for name in units)


def test_an_unknown_symbol_is_refused_by_name(lib: SymbolLibrary) -> None:
    with pytest.raises(LookupError, match="Device:NoSuchPart"):
        lib.load("Device:NoSuchPart")
    with pytest.raises(LookupError, match="NoSuchLib:R"):
        lib.load("NoSuchLib:R")
