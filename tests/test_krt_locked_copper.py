"""The two router behaviours routed blocks rest on, pinned on the KiCadRoutingTools build kicad-skill pins.

A block's copper is written locked (:mod:`kicad_skill.domain.pcb.copper_lock`). On that build:

1. the router's whole-net undo, the call ``route_order.reroute_part`` makes, removes NOTHING of a net that holds a
   locked item: it refuses the net whole, exits 0, and its unlocked copper stays too;
2. so kicad-skill deletes a net's unlocked copper itself, by UUID, and a nets-scoped route (the runs ``route_board``
   hands ``route_copy``) joins the net again from the locked items, which stay byte for byte.

One router run per behaviour, on a copy of one ring board routed once for the module.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board
from krt_fixtures import cargo_missing

from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import route_copy, run_on_copy, stage_copy
from kicad_skill.adapters.operations.routing import route_board, routed_drc
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.copper_lock import copper_items, delete_copper, lock_copper
from kicad_skill.domain.routing.copper import item_net
from kicad_skill.domain.routing.rules import (
    RouteAction,
    RouteRequest,
    RouteRules,
    RouteScope,
    ScopeKind,
    krt_name,
    krt_runs,
)
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.settings import KrtSettings

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.krt,
    pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}"),
]

#: The ring board's net with the most copper once routed (five segments on the pinned build).
_NET = "D"
#: How many of its items are locked: some, never all, so the net has unlocked copper to take away.
_LOCKED = 2


@pytest.fixture(scope="module")
def routed_ring(krt: KrtSettings, tmp_path_factory: pytest.TempPathFactory) -> str:
    """The ring board's text, routed whole once for this module."""
    board = ring_board(tmp_path_factory.mktemp("routed") / "ring.kicad_pcb")
    request = RouteRequest(action=RouteAction.ROUTE, scope=RouteScope(kind=ScopeKind.ALL))
    data = route_board(board, request=request, settings=krt).data
    assert isinstance(data, RouteData)
    assert all(run.returncode == 0 for run in data.runs), [run.log for run in data.runs]
    return board.read_text(encoding="utf-8")


def _written(text: str) -> list[str]:
    """Each track, arc and via of :data:`_NET` exactly as ``text`` writes it, in file order."""
    items = spans(text).items
    return [text[i.start : i.end] for i in items if i.head in ("segment", "arc", "via") and item_net(i, {}) == _NET]


def _net_uuids(text: str) -> list[str]:
    return [item.uuid for item in copper_items(text) if item.net == _NET]


def _board(folder: Path, text: str) -> Path:
    board = folder / "ring" / "ring.kicad_pcb"
    board.parent.mkdir(parents=True)
    board.write_text(text, encoding="utf-8")
    return board


def test_an_undo_of_a_net_holding_a_locked_item_removes_none_of_its_copper(
    krt: KrtSettings, routed_ring: str, tmp_path: Path
) -> None:
    uuids = _net_uuids(routed_ring)
    assert len(uuids) > _LOCKED, f"the fixture's premise: net {_NET} has more than {_LOCKED} items"
    locked = lock_copper(routed_ring, uuids[:_LOCKED])
    board = _board(tmp_path, locked)

    with tempfile.TemporaryDirectory(prefix="kicad_skill_locked_undo_") as folder:
        copy = stage_copy(board, Path(folder))
        run = run_on_copy(provision(krt).installation, copy, ("--nets", krt_name(_NET), "--undo"))
        after = copy.read_text(encoding="utf-8")

    assert run.returncode == 0, run.log
    assert _written(after) == _written(locked), run.log


def test_a_net_route_joins_the_locked_items_again_once_its_unlocked_copper_is_deleted(
    krt: KrtSettings, routed_ring: str, tmp_path: Path
) -> None:
    uuids = _net_uuids(routed_ring)
    keep, drop = uuids[:_LOCKED], uuids[_LOCKED:]
    assert drop, f"the fixture's premise: net {_NET} has more than {_LOCKED} items"
    text = delete_copper(lock_copper(routed_ring, keep), drop)
    assert _net_uuids(text) == keep, "only the locked items are left before the route"
    pinned = _written(text)
    board = _board(tmp_path, text)

    runs = krt_runs(RouteAction.ROUTE, RouteScope(kind=ScopeKind.NETS, names=(_NET,)), RouteRules())
    routed = route_copy(provision(krt).installation, board, runs)
    assert routed.board is not None, [run.log for run in routed.runs]

    assert all(item in routed.board.decode("utf-8") for item in pinned), [run.log for run in routed.runs]
    drc = routed_drc(board, routed.board)
    assert (drc.unconnected, drc.errors) == (0, 0)
