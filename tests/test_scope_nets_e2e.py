"""The nets :mod:`kicad_skill.domain.routing.scope_nets` says a run acts on, held against the pinned router.

Every net of the board has one unlocked track, on no pad. The router undoes a scope, and the nets that lost their
track are the nets it picked: its answer, not its log.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from board_fixtures import Placed, board_text, needs_cli_and_footprints, with_nets
from krt_fixtures import cargo_missing

from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import run_on_copy
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind
from kicad_skill.domain.routing.scope_nets import run_nets, without_nets

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.settings import KrtSettings

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

_PINS = {
    ("C7", "1"): "+5V",
    ("C7", "2"): "GNDD",
    ("U3", "1"): "+5V",
    ("U3", "2"): "/x/AIN_V",
    ("R1", "1"): "PB0{slash}MOSI",
}
_LOOSE = (
    "AIN_V_REF",
    "/x/PB0{slash}MOSI",
    "/a/b",
    "/a{slash}b",
    "D[3]",
    "D3",
    "-12V",
    "!RESET",
    "RESET",
    "/y/SCK",
    "SCK",
)
_NETS = sorted({*_PINS.values(), *_LOOSE})


def _board() -> str:
    text = with_nets(board_text([Placed("C7", 10, 10), Placed("U3", 30, 10), Placed("R1", 10, 30)]), _PINS)
    tracks = [
        f'\t(segment (start 5 {40 + at * 0.4:.1f}) (end 25 {40 + at * 0.4:.1f}) (width 0.15) (layer "F.Cu") '
        f'(net "{net}") (uuid "00000000-0000-4000-8000-0000000000{at:02d}"))\n'
        for at, net in enumerate(_NETS)
    ]
    return insert_items(text, tracks)


def _undone(settings: KrtSettings, args: tuple[str, ...]) -> set[str]:
    """The nets whose track the router takes away for ``args``; none when it refuses the scope."""
    with tempfile.TemporaryDirectory(prefix="kicad_skill_scope_") as folder:
        board = Path(folder) / "b.kicad_pcb"
        board.write_text(_board(), encoding="utf-8")
        run_on_copy(provision(settings).installation, board, args)
        return set(_NETS) - {item.net for item in copper_items(board.read_text(encoding="utf-8"))}


def _nets(*names: str) -> RouteScope:
    return RouteScope(kind=ScopeKind.NETS, names=names)


def _parts(*names: str, power: tuple[str, ...] = ()) -> RouteScope:
    return RouteScope(kind=ScopeKind.COMPONENTS, names=names, power_nets=power)


@pytest.mark.parametrize(
    ("scope", "added", "picked"),
    [
        pytest.param(_nets("AIN_V"), (), {"/x/AIN_V"}, id="short name of a sheet path"),
        pytest.param(_nets("AIN_*"), (), {"/x/AIN_V", "AIN_V_REF"}, id="glob"),
        pytest.param(_nets("*SCK", "!SCK"), (), set[str](), id="exclusion by the short name"),
        pytest.param(_nets("*SCK", "!/y/SCK"), (), {"SCK"}, id="exclusion by the whole name"),
        pytest.param(_nets("!*[!V]"), (), {"+5V", "/x/AIN_V", "-12V"}, id="exclusions alone"),
        pytest.param(_nets("/a/b"), (), {"/a/b", "/a{slash}b"}, id="two nets shown alike"),
        pytest.param(_nets("/x/PB0/MOSI"), (), {"/x/PB0{slash}MOSI"}, id="a net with a slash"),
        pytest.param(_nets("PB0/MOSI"), (), {"PB0{slash}MOSI"}, id="a global net with a slash"),
        pytest.param(_nets("D[3]"), (), {"D[3]"}, id="a name with a bracket"),
        pytest.param(_nets("D[2-4]"), (), {"D3"}, id="a bracket that is a pattern"),
        pytest.param(_nets("-12V", "!RESET"), (), {"-12V", "!RESET"}, id="a dash and an active-low name"),
        pytest.param(_nets("NOPE", "D3"), (), {"D3"}, id="a name no net has"),
        pytest.param(_nets("NOPE"), (), set[str](), id="no net at all"),
        pytest.param(_parts("C7"), (), set[str](), id="a part on power nets alone"),
        pytest.param(_parts("u3", "R*"), (), {"/x/AIN_V", "PB0{slash}MOSI"}, id="parts without their power nets"),
        pytest.param(_parts("U3", power=("+5V",)), ("+5V",), {"/x/AIN_V", "+5V"}, id="a power net asked for"),
        pytest.param(RouteScope(kind=ScopeKind.ALL), (), set(_NETS), id="every net"),
    ],
)
def test_the_router_undoes_exactly_the_nets_a_scope_resolves_to(
    krt: KrtSettings, scope: RouteScope, added: tuple[str, ...], picked: set[str]
) -> None:
    runs = RouteRequest(action=RouteAction.UNDO, scope=scope).runs(added)
    assert {net for args in runs for net in run_nets(args, _board())} == picked
    assert {net for args in runs for net in _undone(krt, args)} == picked


@pytest.mark.parametrize(
    ("args", "left_out", "picked"),
    [
        (("--nets", "*", "--undo"), ("SCK", "/a/b", "!RESET", "D[3]"), {*_NETS} - {"SCK", "/a/b", "!RESET", "D[3]"}),
        (("--nets", "*", "--undo"), ("/a{slash}b", "RESET", "-12V"), {*_NETS} - {"/a{slash}b", "RESET", "-12V"}),
        (("--nets", "/a/b", "--undo"), ("/a/b",), {"/a{slash}b"}),
        (("--component", "U3", "R1", "--undo"), ("PB0{slash}MOSI",), {"/x/AIN_V"}),
    ],
)
def test_the_router_leaves_the_nets_taken_out_of_a_run(
    krt: KrtSettings, args: tuple[str, ...], left_out: tuple[str, ...], picked: set[str]
) -> None:
    assert _undone(krt, without_nets(args, _board(), left_out)) == picked
