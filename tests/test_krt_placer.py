"""The decap limits the placer chain writes into KRT's emitted intent file: the pin limit, the caps it leaves
out, and the bulk caps held near their pins."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, cap, ic

from kicad_skill.adapters.krt.placer import NearPin, PlacerOptions, hold_near, limit_decaps
from kicad_skill.adapters.operations.place_auto import PlaceRequest, placer_options
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint_support import BULK_DECOUPLING_WARNING, DECOUPLING_WARNING
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path


def test_the_limit_is_added_beside_the_intents_own_keys(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({"version": 8, "decaps": {"exempt": ["C9"]}, "keepouts": []}), encoding="utf-8")
    limit_decaps(intent, 4.5)
    assert json.loads(intent.read_text(encoding="utf-8")) == {
        "version": 8,
        "decaps": {"exempt": ["C9"], "max_pin_distance_mm": 4.5},
        "keepouts": [],
    }


def test_an_intent_without_decaps_gets_them(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text("{}", encoding="utf-8")
    limit_decaps(intent, 5.0)
    assert json.loads(intent.read_text(encoding="utf-8")) == {"decaps": {"max_pin_distance_mm": 5.0}}


@pytest.mark.parametrize("text", ["[]", '{"decaps": [1]}'])
def test_an_intent_of_another_shape_is_refused(tmp_path: Path, text: str) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"intent\.json"):
        limit_decaps(intent, 5.0)


def test_the_default_limit_is_rule_elevens_warning_distance() -> None:
    assert PlacerOptions(fixed=()).decap_pin_mm == DECOUPLING_WARNING


def test_exempt_caps_are_added_after_the_ones_the_intent_names_without_repeats(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({"decaps": {"exempt": ["C9", "C1"]}}), encoding="utf-8")
    limit_decaps(intent, 5.0, exempt=("C1", "C3"))
    assert json.loads(intent.read_text(encoding="utf-8"))["decaps"] == {
        "exempt": ["C9", "C1", "C3"],
        "max_pin_distance_mm": 5.0,
    }


def test_no_exempt_caps_leave_the_intents_exempt_key_out(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text("{}", encoding="utf-8")
    limit_decaps(intent, 5.0, exempt=())
    assert "exempt" not in json.loads(intent.read_text(encoding="utf-8"))["decaps"]


def test_the_placer_exempts_exactly_the_bulk_caps_so_each_pin_needs_a_small_one() -> None:
    geo = read_board(
        board(ic("U1", 20, 20), cap("C1", 15, 20, "100n"), cap("C2", 25, 20, "47u"), cap("C3", 10, 20, "10u"))
    )
    options = placer_options(PlaceRequest(order=OrderRequest(), seeds="0-3", jobs=2), ("H1",), derive_roles(geo))
    assert (options.decap_exempt, options.fixed, options.seeds, options.jobs) == (("C2", "C3"), ("H1",), "0-3", 2)
    assert options.near == (
        NearPin("C2", "1", "U1", "8", BULK_DECOUPLING_WARNING),
        NearPin("C3", "1", "U1", "8", BULK_DECOUPLING_WARNING),
    )


def test_each_bulk_cap_becomes_a_pad_edge_claim_to_the_pin_it_serves(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({"version": 8}), encoding="utf-8")
    hold_near(intent, [NearPin("C3", "1", "U1", "3", 12.0)])
    assert json.loads(intent.read_text(encoding="utf-8")) == {
        "version": 8,
        "proximity": [
            {"ref": "C3", "near": "U1", "max_mm": 12.0, "basis": "pad_edge", "pads": {"C3": ["1"], "U1": ["3"]}}
        ],
    }


def test_a_pair_the_intent_already_claims_is_not_claimed_twice(tmp_path: Path) -> None:
    intent = tmp_path / "intent.json"
    own = {"ref": "C3", "near": "U1", "max_mm": 3.0}
    intent.write_text(json.dumps({"proximity": [own]}), encoding="utf-8")
    hold_near(intent, [NearPin("C3", "1", "U1", "3", 12.0), NearPin("C1", "1", "U1", "1", 12.0)])
    rows = json.loads(intent.read_text(encoding="utf-8"))["proximity"]
    assert [(r["ref"], r["near"], r["max_mm"]) for r in rows] == [("C3", "U1", 3.0), ("C1", "U1", 12.0)]


@pytest.mark.parametrize("text", ["[]", '{"proximity": {}}'])
def test_an_intent_whose_proximity_is_no_list_is_refused(tmp_path: Path, text: str) -> None:
    intent = tmp_path / "intent.json"
    intent.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"intent\.json"):
        hold_near(intent, [NearPin("C3", "1", "U1", "3", 12.0)])
