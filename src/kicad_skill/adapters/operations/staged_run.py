"""Router runs on one staged copy of a board, stopping at the first that fails, and the supply and signal passes.

Every command that routes more than one group of nets does it in passes on a staged copy: the supply nets first and
wide, then the signals (:func:`~kicad_skill.domain.routing.order.order_runs`). The copy and the runs made on it are
kept here, once. The router is a callable, so the passes run the same whatever program edits the copy.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.routing_results import PassData
from kicad_skill.domain.pcb.copper_lock import copper_items, delete_copper
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.routing.kept_widths import drawn_narrower
from kicad_skill.domain.routing.order import SUPPLY_WIDTH, NetGroups, order_runs, raised_nets
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.router import KrtRun
    from kicad_skill.domain.routing.kept_widths import StoodWidths
    from kicad_skill.domain.routing.order import OrderRequest
    from kicad_skill.domain.routing.rules import RouteRules

__all__ = ["RouterCall", "StagedRun", "route_as_wide", "route_passes"]


class RouterCall(Protocol):
    """One router run that edits the staged board ``copy`` in place."""

    def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
        """Run the router on ``copy`` with ``args``.

        Raises:
            ToolError: the router could not start or ran past its timeout.
        """
        ...


class StagedRun:
    """The staged copy and the runs made on it.

    Attributes:
        router: the router.
        copy: the staged board.
        runs: the runs so far.
        narrower: the nets a second try drew narrower than they stood before a move, since that width did not pass.
        after_run: what the copy becomes after each run that succeeds, from its text; ``None`` leaves it as it is.
    """

    def __init__(self, router: RouterCall, copy: Path) -> None:
        self.router = router
        self.copy = copy
        self.runs: list[KrtRun] = []
        self.narrower: set[str] = set()
        self.after_run: Callable[[str], str] | None = None

    def route(self, args: Sequence[str]) -> bool:
        """One router run on the copy; whether it succeeded.

        Raises:
            ToolError: the router could not start or ran past its timeout.
        """
        self.runs.append(self.router(self.copy, args))
        ok = self.runs[-1].returncode == 0
        if ok and self.after_run is not None:
            routed = self.text
            if (kept := self.after_run(routed)) != routed:
                self.edit(kept)
        return ok

    def edit(self, change: str) -> None:
        """Replace the copy's text."""
        self.copy.write_text(change, encoding="utf-8")

    def note_narrower(self, before: str, nets: Collection[str], stood: StoodWidths) -> None:
        """Add to :attr:`narrower` those of ``nets`` that the runs since ``before`` drew narrower than they stood.

        ``before`` is the text of the copy then, ``stood`` how wide the nets were before the move.
        """
        widths = {net: stood.tracks[net] for net in nets}
        self.narrower |= drawn_narrower(read_board(before), read_board(self.text), widths)

    @property
    def text(self) -> str:
        """The copy as it stands."""
        return read_text(self.copy)

    @property
    def failure(self) -> str:
        """Which run failed, its exit code and the last line it printed; ``""`` when the last run succeeded."""
        if not self.runs or self.runs[-1].returncode == 0:
            return ""
        last = self.runs[-1]
        said = f": {lines[-1]}" if (lines := last.log.splitlines()) else ""
        return f"route.py run {len(self.runs)} ({' '.join(last.args)}) exited {last.returncode}{said}"


def route_as_wide(
    run: StagedRun, nets: NetGroups, order: OrderRequest, *, open_nets: Callable[[Collection[str]], Collection[str]]
) -> tuple[list[PassData], bool]:
    """:func:`route_passes` by ``order``, each net no narrower than ``order.stood`` where it can pass.

    A net that is open with that width loses what the passes drew for it and is routed again as the order alone would:
    a narrow track joins, an open link does not. What the net had on the copy before the passes stays, since a block
    holds it; the router's ``--undo`` would take that too. :attr:`StagedRun.narrower` names the net.

    Args:
        run: the staged copy.
        nets: the nets of the two passes.
        order: the rules, the supply width and how wide the nets stood.
        open_nets: which of the nets it is given are unconnected on the copy as it stands. It is asked only when a net
            was routed wider than the rules alone would.

    Raises:
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: ``open_nets`` could not run KiCad's check or read its report.
    """
    before = run.text
    passes, ok = route_passes(run, nets, order.rules, supply_width=order.supply_width, stood=order.stood)
    raised = raised_nets(replace(nets, ground=()), order)
    if not ok or not raised:
        return passes, ok
    tight = frozenset(open_nets(raised))
    if not tight:
        return passes, True
    run.edit(_without_drawn(run.text, tight, before))
    again = NetGroups(
        supply=tuple(net for net in nets.supply if net in tight),
        signal=tuple(net for net in nets.signal if net in tight),
        ground=(),
    )
    bare = run.text
    more, ok = route_passes(run, again, order.rules, supply_width=order.supply_width)
    run.note_narrower(bare, tight, order.stood)
    return [*passes, *more], ok


def _without_drawn(text: str, nets: Collection[str], before: str) -> str:
    """``text`` without the tracks and vias of ``nets`` that the board ``before`` does not have.

    ``nets`` are named as KiCad shows them.
    """
    stood = {item.uuid for item in copper_items(before)}
    drawn = {item.uuid for item in copper_items(text) if unescape_string(item.net) in nets and item.uuid} - stood
    return delete_copper(text, drawn)


def route_passes(
    run: StagedRun,
    nets: NetGroups,
    rules: RouteRules,
    *,
    supply_width: float = SUPPLY_WIDTH,
    stood: StoodWidths | None = None,
) -> tuple[list[PassData], bool]:
    """The supply and signal passes on the copy, and whether every run of them succeeded.

    A net ``stood`` names is routed no narrower than that (:func:`~kicad_skill.domain.routing.order.order_runs`).

    Raises:
        ToolError: the router could not start or ran past its timeout.
    """
    names: list[PassData] = []
    if nets.supply:
        names.append(PassData(name="supply", nets=list(nets.supply)))
    if nets.signal:
        names.append(PassData(name="signal", nets=list(nets.signal)))
    passes: list[PassData] = []
    for data, args in zip(names, order_runs(nets, rules, supply_width=supply_width, stood=stood), strict=True):
        passes.append(data)
        if not run.route(args):
            return passes, False
    return passes, True
