"""A steer file read at the boundary, and the requests refused before the router is built or anything written."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad, part

from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_steer import steer_board_routes, steer_file
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.routing_inputs import Keep, SteerInput

if TYPE_CHECKING:
    from pathlib import Path


def _file(tmp_path: Path, held: object) -> Path:
    path = tmp_path / "steer.json"
    path.write_text(json.dumps(held), encoding="utf-8")
    return path


def test_a_steer_file_becomes_its_passes_keepouts_and_rules(tmp_path: Path) -> None:
    held = {
        "passes": [{"nets": ["S"], "layers": ["B.Cu"], "width": 0.5, "reroute": False}, {"nets": ["T", "U"]}],
        "keepouts": [{"x0": 1, "y0": 2, "x1": 3, "y1": 4}],
        "keep_away": [{"first": ["CLK"], "second": ["AIN"], "gap": 0.5}],
    }
    args = steer_file(_file(tmp_path, held), roles="roles.toml", keep=Keep.ALWAYS)
    first, second = args.passes
    assert (first.nets, first.layers, first.width, first.reroute) == (("S",), ("B.Cu",), 0.5, False)
    assert (second.nets, second.layers, second.width, second.reroute) == (("T", "U"), (), None, True)
    assert [(k.x0, k.y0, k.x1, k.y1) for k in args.keepouts] == [(1, 2, 3, 4)]
    assert [(r.first, r.second, r.gap) for r in args.keep_away] == [(("CLK",), ("AIN",), 0.5)]
    assert (args.roles, args.keep) == ("roles.toml", Keep.ALWAYS)


def test_a_steer_file_must_hold_an_object(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="holds no JSON object"):
        steer_file(_file(tmp_path, [{"nets": ["S"]}]), roles=None, keep=Keep.BETTER)


#: Steer files each malformed in one field, and the field the refusal names.
_MALFORMED: list[tuple[object, str]] = [
    ({"passes": []}, "passes"),
    ({"passes": [{"nets": ["S"], "layers": ["F.Silkscreen"]}]}, "passes.0.layers.0"),
    ({"passes": [{"nets": []}]}, "passes.0.nets"),
    ({"passes": [{"nets": ["S"], "width": 0}]}, "passes.0.width"),
    ({"passes": [{"nets": ["S"]}], "keep_away": [{"first": ["A"], "second": ["B"], "gap": 0}]}, "keep_away.0.gap"),
    ({"passes": [{"nets": ["S"]}], "keepout": []}, "keepout"),
]


@pytest.mark.parametrize(
    ("held", "problem"), _MALFORMED, ids=["no-pass", "not-copper", "no-net", "no-width", "no-gap", "unknown-key"]
)
def test_a_malformed_steer_file_is_refused_naming_its_field(tmp_path: Path, held: object, problem: str) -> None:
    with pytest.raises(InputError, match=problem):
        steer_file(_file(tmp_path, held), roles=None, keep=Keep.BETTER)


def _board(tmp_path: Path, *items: str) -> Path:
    path = tmp_path / "b.kicad_pcb"
    pads = (pad("1", -1, 0, "GND"), pad("2", 1, 0, "S"), pad("3", 0, 1, "A,B"))
    path.write_text(board(part("R1", 20, 10, *pads), *items), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("spec", "problem"),
    [
        ({"passes": [{"nets": ["S", "Q"]}]}, "no pad of the board is on net Q"),
        ({"passes": [{"nets": ["S"]}], "keep_away": [{"first": ["S"], "second": ["Z"], "gap": 1}]}, "net Z"),
        ({"passes": [{"nets": ["GND"]}]}, "ground net GND would be undone whole"),
        ({"passes": [{"nets": ["S"]}], "keep_away": [{"first": ["A,B"], "second": ["S"], "gap": 1}]}, "cannot name"),
    ],
    ids=["unknown-pass-net", "unknown-keep-away-net", "ground-reroute", "keep-away-separator"],
)
def test_a_request_the_router_cannot_carry_is_refused_before_anything_runs(
    tmp_path: Path, spec: dict[str, object], problem: str
) -> None:
    pcb = _board(tmp_path)
    before = pcb.read_bytes()
    with pytest.raises(InputError, match=problem):
        steer_board_routes(pcb, SteerInput.model_validate(spec), settings=KrtSettings(cache_dir=str(tmp_path / "x")))
    assert pcb.read_bytes() == before
    assert not (tmp_path / "x").exists()


def test_a_ground_pass_without_reroute_gets_past_the_ground_check_to_the_keepout_layer_check(tmp_path: Path) -> None:
    """The ground refusal's way out works: reroute false reaches the next check, here a board whose nine User
    layers all hold something, so its keep-out has nowhere to be drawn."""
    pcb = _board(tmp_path)
    spec = {"passes": [{"nets": ["GND"], "reroute": False}], "keepouts": [{"x0": 0, "y0": 0, "x1": 1, "y1": 1}]}
    used = "".join(f'(gr_line (start 0 0) (end 1 0) (layer "User.{n}"))' for n in range(1, 10))
    pcb.write_text(pcb.read_text(encoding="utf-8").replace("\n)\n", f"\n{used}\n)\n"), encoding="utf-8")
    with pytest.raises(InputError, match="User layer the board leaves empty"):
        steer_board_routes(pcb, SteerInput.model_validate(spec), settings=KrtSettings(cache_dir=str(tmp_path / "x")))
