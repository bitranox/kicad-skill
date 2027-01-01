"""Router runs on one staged board: the supply pass before the signal pass, and the first failure ends them."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from kicad_skill.adapters.krt.router import KrtRun
from kicad_skill.adapters.operations.staged_run import StagedRun, route_as_wide, route_passes
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.kept_widths import StoodWidths
from kicad_skill.domain.routing.order import NetGroups, OrderRequest
from kicad_skill.domain.routing.raw_names import arg_groups, with_raw_nets
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.routing_results import PassData

pytestmark = pytest.mark.os_agnostic

_NETS = NetGroups(supply=("+5V",), signal=("A", "B"), ground=("GND",))


class _Router:
    """A router that marks the copy with the nets of each run and fails the run that names ``failing``."""

    def __init__(self, failing: str = "") -> None:
        self.failing = failing

    def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
        with copy.open("a", encoding="utf-8") as stream:
            stream.write(f"{' '.join(args)}\n")
        return KrtRun(args=tuple(args), returncode=3 if self.failing in args else 0, log="")


def _staged(tmp_path: Path, router: _Router) -> StagedRun:
    copy = tmp_path / "b.kicad_pcb"
    copy.write_text("", encoding="utf-8")
    return StagedRun(router, copy)


def test_supply_is_routed_before_the_signals_at_its_own_width_and_ground_never(tmp_path: Path) -> None:
    run = _staged(tmp_path, _Router())
    passes, ok = route_passes(run, _NETS, RouteRules(), supply_width=0.9)
    assert ok
    assert [(done.name, done.nets) for done in passes] == [("supply", ["+5V"]), ("signal", ["A", "B"])]
    first, second = run.text.splitlines()
    assert "+5V" in first and "0.9" in first
    assert "A" in second.split() and "B" in second.split() and "0.9" not in second
    assert "GND" not in run.text


def test_a_failed_pass_is_the_last_one_made(tmp_path: Path) -> None:
    run = _staged(tmp_path, _Router(failing="+5V"))
    passes, ok = route_passes(run, _NETS, RouteRules())
    assert not ok
    assert [done.name for done in passes] == ["supply"]
    assert len(run.runs) == 1


def test_an_edit_is_what_the_next_run_sees(tmp_path: Path) -> None:
    run = _staged(tmp_path, _Router())
    run.edit("edited\n")
    assert run.route(["--nets", "A"])
    assert run.text == "edited\n--nets A\n"


class _Drawing:
    """A router that draws one track per net it is given, at the width a power-net entry names or 0.25 mm.

    As the real one does, on the net the file holds.
    """

    def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
        groups = dict(arg_groups(args))
        wide = dict(zip(groups.get("--power-nets", ()), groups.get("--power-nets-widths", ()), strict=True))
        drawn = [
            f'(segment (start 0 0) (end 9 0) (width {wide.get(net, "0.25")}) (layer "F.Cu") (net "{net}")'
            f' (uuid "{uuid4()}"))'
            for net in groups["--nets"]
        ]
        text = copy.read_text(encoding="utf-8")
        copy.write_text(insert_items(text, with_raw_nets(drawn, text)), encoding="utf-8")
        return KrtRun(args=tuple(args), returncode=0, log="")


_HELD = (
    '(segment (start 0 5) (end 9 5) (width 0.6) (locked yes) (layer "F.Cu") (net "A/1")'
    ' (uuid "11111111-1111-4111-8111-111111111111"))'
)


def _wide_run(
    tmp_path: Path, *opens: str, held: str = _HELD
) -> tuple[list[tuple[str, float]], list[PassData], list[list[str]]]:
    """The tracks after nets ``A/1`` and ``B`` are routed, both 0.6 mm wide before, and what was asked about."""
    copy = tmp_path / "b.kicad_pcb"
    copy.write_text(f"(kicad_pcb {held})", encoding="utf-8")
    run, asked = StagedRun(_Drawing(), copy), list[list[str]]()

    def still_open(nets: Collection[str]) -> tuple[str, ...]:
        asked.append(sorted(nets))
        return opens

    order = OrderRequest(stood=StoodWidths({"A/1": 0.6, "B": 0.6, "C": 0.2}))
    nets = NetGroups(supply=(), signal=("A/1", "B", "C"), ground=())
    passes, ok = route_as_wide(run, nets, order, open_nets=still_open)
    assert ok
    return sorted((track.net, track.width) for track in read_board(run.text).tracks), passes, asked


@pytest.mark.parametrize("written", ["A/1", "A{slash}1"])
def test_a_net_open_at_its_width_is_drawn_narrower_and_keeps_what_it_had(tmp_path: Path, written: str) -> None:
    """A label with a slash is one net under two spellings: KiCad shows ``A/1`` and writes ``A{slash}1``."""
    tracks, passes, asked = _wide_run(tmp_path, "A/1", held=_HELD.replace("A/1", written))
    assert asked == [["A/1", "B"]], "C was no wider than it is routed, so nobody asks about it"
    assert tracks == [("A/1", 0.25), ("A/1", 0.6), ("B", 0.6), ("C", 0.25)]
    assert [done.nets for done in passes] == [["A/1", "B", "C"], ["A/1"]]


def test_an_order_that_makes_no_net_narrower_asks_nothing(tmp_path: Path) -> None:
    """The question takes a refill and a DRC of the board."""
    copy = tmp_path / "b.kicad_pcb"
    copy.write_text("(kicad_pcb)", encoding="utf-8")

    def refused(nets: Collection[str]) -> tuple[str, ...]:
        raise AssertionError(f"asked about {nets}")

    nets = NetGroups(supply=("V",), signal=("C",), ground=())
    order = OrderRequest(stood=StoodWidths({"V": 0.6, "C": 0.3}))
    assert route_as_wide(StagedRun(_Drawing(), copy), nets, order, open_nets=refused)[1]


def test_nets_joined_at_their_width_are_routed_once(tmp_path: Path) -> None:
    tracks, passes, _ = _wide_run(tmp_path)
    assert tracks == [("A/1", 0.6), ("A/1", 0.6), ("B", 0.6), ("C", 0.25)]
    assert len(passes) == 1
