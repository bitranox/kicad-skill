"""``board route-blocks`` on a two-block board: refusals, the trial route, partial results and the one write."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from block_fixtures import (
    BLOCKS,
    FakeKicad,
    FakeRouter,
    error,
    ground_via,
    grouped_part,
    ident,
    is_cut_out,
    open_link,
    segment,
    two_blocks,
)
from pydantic import ValidationError
from role_fixtures import Rect, filled, netlist_file, pad

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.operations.block_route import BlockTools, FaultKind
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData
from kicad_skill.adapters.operations.route_blocks import RouteBlocksData, route_blocks
from kicad_skill.adapters.operations.routing import KEEP_PARTIAL_HINT
from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
from kicad_skill.domain.check.report import DrcReport, Position, ReportItem, Severity, Violation
from kicad_skill.domain.pcb.board_groups import BoardGroup, block_groups, board_groups, render_group
from kicad_skill.domain.pcb.cooling import cooling_layout, cooling_zones
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items, without_fills
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.router import KrtRun

pytestmark = pytest.mark.os_agnostic

_LOCK = '{"hostname": "h", "username": "u"}'


class _Bench:
    """The board with its netlist in a folder of its own, and the stand-ins a run reaches."""

    def __init__(
        self, folder: Path, text: str, *, router: FakeRouter | None = None, kicad: FakeKicad | None = None
    ) -> None:
        folder.mkdir(exist_ok=True)
        self.pcb = folder / "b.kicad_pcb"
        self.pcb.write_text(text, encoding="utf-8")
        self.netlist = netlist_file(folder / "b.net", BLOCKS)
        self.router = router or FakeRouter()
        self.kicad = kicad or FakeKicad()
        self.before = self.pcb.read_bytes()
        self.built = 0

    def tools(self) -> BlockTools:
        self.built += 1
        return BlockTools(router=self.router, refill=self.kicad)

    def run(self, *blocks: str, margin: float | None = None, force: bool = False, partial: bool = False) -> Outcome:
        args = RouteBlocksInput(netlist=str(self.netlist), blocks=blocks, margin=margin)
        return route_blocks(self.pcb, args, tools=self.tools, force=force, keep_partial=partial)

    @property
    def text(self) -> str:
        return self.pcb.read_text(encoding="utf-8")

    @property
    def untouched(self) -> bool:
        return self.pcb.read_bytes() == self.before


def _link_stays_open(text: str) -> DrcReport:
    """KiCad finds LINK unconnected on the trial route's board, and nothing anywhere else."""
    return DrcReport(unconnected_items=(open_link("LINK"),) if ident("LINK") in text else ())


def _with_a_far_part() -> str:
    """Two blocks no net joins: OTHER leaves ``left`` and LINK leaves ``right``, both to J1, a part in no block."""
    text = two_blocks(grouped_part("J1", 25, 30, pad("1", -1, 0, "LINK"), pad("2", 1, 0, "OTHER")))
    return text.replace('(net "LINK")', '(net "OTHER")', 1)


def _data(outcome: Outcome) -> RouteBlocksData:
    assert isinstance(outcome.data, RouteBlocksData)
    return outcome.data


def _faults(outcome: Outcome) -> dict[str, list[FaultKind]]:
    return {block.name: [fault.kind for fault in block.faults] for block in _data(outcome).blocks}


def _held(outcome: Outcome) -> list[str]:
    return [held.kind.value for held in _data(outcome).held_back]


def _written(outcome: Outcome) -> list[str]:
    return [block.name for block in _data(outcome).blocks if block.written]


def test_both_blocks_are_routed_and_written_as_kicad_saved_them(tmp_path: Path) -> None:
    kicad = FakeKicad(fill=lambda text: text.replace("(kicad_pcb ", '(kicad_pcb (generator "filled") ', 1))
    bench = _Bench(tmp_path, two_blocks(), kicad=kicad)
    outcome = bench.run()
    data = _data(outcome)
    assert (outcome.command, outcome.answer, data.not_written) == ("board route-blocks", Answer.YES, "")
    assert data.write is not None
    assert (_written(outcome), data.leaving) == (["left", "right"], ["LINK"])
    assert '(generator "filled")' in bench.text
    groups = block_groups(bench.text, BLOCKS)
    assert ([group.block for group in groups.blocks], groups.findings) == (["left", "right"], ())
    assert {(item.uuid, item.locked) for item in copper_items(bench.text)} == {(ident("A"), True), (ident("B"), True)}


def test_blocks_are_routed_by_name_and_the_trial_sees_the_copper_of_both(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    bench.run()
    assert [nets for nets, _, _ in bench.router.seen] == [["A"], ["B"], ["LINK"]]
    trial = bench.router.seen[2][2]
    assert not is_cut_out(trial)
    assert ident("A") in trial and ident("B") in trial


def test_a_block_with_a_fault_is_left_off_and_the_other_is_written(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        return DrcReport(violations=(error("clearance", "A"),) if is_cut_out(text) and ident("A") in text else ())

    bench = _Bench(tmp_path, two_blocks(), kicad=FakeKicad(judge))
    outcome = bench.run()
    assert outcome.answer is Answer.NO
    assert _faults(outcome) == {"left": [FaultKind.CUT_OUT_ERROR], "right": []}
    assert _written(outcome) == ["right"]
    assert ident("A") not in bench.text and ident("B") in bench.text
    assert _data(outcome).not_written.startswith("blocks with a fault: left; pass --keep-partial")


def _broken_names(bench: _Bench) -> _Bench:
    """``bench`` with a line break in the name of each block, as its netlist gives it."""
    given = bench.netlist.read_text(encoding="utf-8")
    bench.netlist.write_text(given.replace("left1", "le\\nft").replace("right1", "rig\\nht"), encoding="utf-8")
    bench.pcb.write_text(bench.text.replace('"block:right"', '"block:rig\\nht"'), encoding="utf-8")
    return bench


def _said(outcome: Outcome) -> str:
    data = _data(outcome)
    return " | ".join(
        [data.not_written, *(held.message for held in data.held_back), *(s.what for s in outcome.skipped)]
    )


def test_every_sentence_that_names_a_block_with_a_line_break_in_its_name_is_one_line(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        return DrcReport(violations=(error("clearance", "A"),) if is_cut_out(text) and ident("A") in text else ())

    said = _said(_broken_names(_Bench(tmp_path / "fault", two_blocks(), kicad=FakeKicad(judge))).run())
    assert "blocks with a fault: le\\nft;" in said and "the board without le\\nft" in said
    assert said.isprintable()
    bare = two_blocks().replace('(net "A")', '(net "A1")', 1).replace('(net "B")', '(net "B1")', 1)
    said = _said(_broken_names(_Bench(tmp_path / "bare", bare)).run())
    assert "| block le\\nft | block rig\\nht |" in said
    assert said.isprintable()
    kicad = _held_by_left(_apart("B", cured=False, pieces=_J1_APART))
    said = _said(_broken_names(_Bench(tmp_path / "ground", _with_a_ground_part(), kicad=kicad)).run())
    assert "repair of the board without le\\nft leaves faults" in said
    assert said.isprintable()
    said = _said(_broken_names(_right_first(tmp_path, _walled_by_left)).run())
    assert "LINK (block rig\\nht)" in said
    assert said.isprintable()
    said = _said(_broken_names(_right_first(tmp_path, _link_stays_open)).run())
    assert "net LINK of block rig\\nht" in said
    assert said.isprintable()


def test_the_trial_holds_the_copper_of_a_block_with_a_fault_and_the_board_written_does_not(tmp_path: Path) -> None:
    """Without the faulty neighbour's copper the trial would have to route through its bare parts as well."""

    def judge(text: str) -> DrcReport:
        faulty = is_cut_out(text) and ident("A") in text
        walled = not is_cut_out(text) and ident("LINK") in text and ident("A") not in text
        return DrcReport(
            violations=(error("clearance", "A"),) if faulty else (),
            unconnected_items=(open_link("LINK"),) if walled else (),
        )

    bench = _Bench(tmp_path, two_blocks(), kicad=FakeKicad(judge))
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.CUT_OUT_ERROR], "right": []}
    assert (_written(outcome), _data(outcome).leaving) == (["right"], ["LINK"])
    assert ident("A") in bench.router.seen[-1][2]
    assert ident("A") not in bench.text and "block:left" not in bench.text


def test_a_leaving_net_open_in_the_trial_takes_every_block_that_holds_it_off(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(), kicad=FakeKicad(_link_stays_open))
    outcome = bench.run()
    assert outcome.answer is Answer.NO
    assert _faults(outcome) == {"left": [FaultKind.LEAVING_NET], "right": [FaultKind.LEAVING_NET]}
    assert "LINK" in _data(outcome).blocks[0].faults[0].message
    assert _data(outcome).write is None and bench.untouched


def test_a_block_that_does_not_hold_the_open_net_stays(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, _with_a_far_part(), kicad=FakeKicad(_link_stays_open))
    outcome = bench.run()
    assert _faults(outcome) == {"left": [], "right": [FaultKind.LEAVING_NET]}
    assert _written(outcome) == ["left"]
    assert ident("A") in bench.text
    assert ident("B") not in bench.text and "block:right" not in bench.text
    assert ident("B") not in bench.kicad.checked[-1]


def test_a_trial_that_fails_names_the_reason_in_every_block_with_a_leaving_net(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(), router=FakeRouter(hangs=frozenset({"LINK"})))
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.LEAVING_NET], "right": [FaultKind.LEAVING_NET]}
    assert "did not finish in 1800 s" in _data(outcome).blocks[0].faults[0].message
    assert bench.untouched


def test_keep_partial_writes_a_block_with_a_fault_and_the_answer_stays_no(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(), kicad=FakeKicad(_link_stays_open))
    outcome = bench.run(partial=True)
    assert outcome.answer is Answer.NO
    assert (_written(outcome), _data(outcome).not_written) == (["left", "right"], "")
    assert _faults(outcome)["left"] == [FaultKind.LEAVING_NET]
    assert ident("A") in bench.text


def test_keep_partial_writes_a_block_with_an_error_on_the_full_board(tmp_path: Path) -> None:
    kicad = FakeKicad(lambda text: DrcReport(violations=(error("clearance", "R1"),) if ident("A") in text else ()))
    bench = _Bench(tmp_path, two_blocks(), kicad=kicad)
    outcome = bench.run("left", partial=True)
    assert (outcome.answer, _written(outcome)) == (Answer.NO, ["left"])
    assert _faults(outcome) == {"left": [FaultKind.BOARD_ERROR]}
    assert _data(outcome).drc.errors == 1


def test_keep_partial_cannot_write_a_block_whose_router_run_failed_and_is_not_offered_for_it(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(), router=FakeRouter(fails=frozenset({"A"})))
    outcome = bench.run(partial=True)
    assert outcome.answer is Answer.NO
    assert (_faults(outcome)["left"], _written(outcome)) == ([FaultKind.ROUTER_FAILED], ["right"])
    assert _data(outcome).not_written == "blocks with a fault: left"


def test_only_the_named_block_is_routed(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    outcome = bench.run("right")
    assert list(_faults(outcome)) == ["right"]
    assert (outcome.answer, _written(outcome)) == (Answer.YES, ["right"])
    assert ident("A") not in bench.text


def test_a_second_run_takes_the_blocks_still_missing_and_tells_the_others(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    bench.run("right")
    outcome = bench.run(force=True)
    assert (outcome.answer, _written(outcome)) == (Answer.YES, ["left"])
    assert (outcome.skipped[0].what, "routed already" in outcome.skipped[0].reason) == ("block right", True)
    assert ident("A") in bench.text and ident("B") in bench.text


def test_a_block_routed_already_is_never_routed_over(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    bench.run()
    with pytest.raises(InputError, match="every block is routed already"):
        bench.run(force=True)
    with pytest.raises(InputError, match="routed already: right"):
        bench.run("right", force=True)


def test_a_ground_without_a_pour_is_checked_and_not_named_as_skipped(tmp_path: Path) -> None:
    assert _Bench(tmp_path / "bare", two_blocks()).run().skipped == ()
    assert _Bench(tmp_path / "poured", two_blocks(filled("F.Cu", (0, 0, 50, 40)))).run().skipped == ()


def test_copper_outside_every_block_group_refuses_the_board_by_net(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(segment("A", "s1"), segment("A", "s2"), segment("GND", "g")))
    with pytest.raises(
        InputError, match=r"by net: A \(2\); route-blocks --clear-loose deletes them; .* route undo"
    ) as refused:
        bench.run()
    assert "place-auto" not in str(refused.value), "it refuses a board that has tracks"
    assert bench.built == 0 and bench.untouched


def test_ground_copper_outside_every_block_group_is_no_reason_to_refuse(tmp_path: Path) -> None:
    assert _Bench(tmp_path, two_blocks(segment("GND", "g"))).run().answer is Answer.YES


def test_a_broken_block_group_refuses_the_board_and_names_the_way_out(tmp_path: Path) -> None:
    group = f'\t(group "block:left" (uuid "{ident("g")}") (members "{ident("R1")}"))'
    bench = _Bench(tmp_path, two_blocks(group))
    with pytest.raises(InputError, match=r"R2 is in the block but not in its group; route-blocks --remove BLOCK"):
        bench.run()
    assert bench.built == 0


def test_a_block_the_roles_file_leaves_out_stays_whole_beside_a_new_one(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    assert bench.run("left").answer is Answer.YES
    roles = tmp_path / "roles.toml"
    roles.write_text('[blocks]\nR3 = "right"\nR4 = "right"\n', encoding="utf-8")
    outcome = route_blocks(bench.pcb, RouteBlocksInput(roles=str(roles)), tools=bench.tools, force=True)
    assert (outcome.answer, _data(outcome).not_written, _written(outcome)) == (Answer.YES, "", ["right"])
    assert [group.name for group in board_groups(bench.text)] == ["block:left", "block:right"]


def test_an_unknown_block_is_refused_with_the_boards_blocks(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="no block power; the board has left, right"):
        _Bench(tmp_path, two_blocks()).run("power")


def test_a_board_whose_parts_have_no_block_asks_for_the_netlist(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    with pytest.raises(InputError, match="give the netlist or a roles file"):
        route_blocks(bench.pcb, RouteBlocksInput(), tools=bench.tools)


def test_a_board_with_routed_blocks_asks_for_the_netlist_too_and_not_for_their_removal(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    assert bench.run().answer is Answer.YES
    with pytest.raises(InputError, match="no part of the board is in a block; give the netlist or a roles") as refused:
        route_blocks(bench.pcb, RouteBlocksInput(), tools=bench.tools, force=True)
    assert "--remove" not in str(refused.value)


def test_a_margin_under_the_boards_floor_is_refused_and_a_wider_one_is_used(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    rules = {"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 2.0}}}}
    bench.pcb.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
    with pytest.raises(InputError, match="below the board's floor"):
        bench.run(margin=1.5)
    assert _data(bench.run(margin=2.5)).margin == 2.5


def test_a_board_open_in_kicad_is_refused_before_anything_runs(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    (tmp_path / "~b.kicad_pcb.lck").write_text(_LOCK, encoding="utf-8")
    outcome = bench.run(force=True)
    assert outcome.answer is Answer.NO and isinstance(outcome.data, RefusedData)
    assert bench.built == 0 and bench.untouched


def test_a_board_opened_in_kicad_during_the_run_is_not_written(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        del text
        (tmp_path / "~b.kicad_pcb.lck").write_text(_LOCK, encoding="utf-8")
        return DrcReport()

    bench = _Bench(tmp_path, two_blocks(), kicad=FakeKicad(judge))
    outcome = bench.run()
    data = _data(outcome)
    assert (outcome.answer, data.write, _written(outcome)) == (Answer.NO, None, [])
    assert data.refused is not None and data.refused.verdict is Verdict.REFUSE_LOCKED
    assert data.not_written == data.refused.reason
    assert [(block.name, block.tracks) for block in data.blocks] == [("left", 1), ("right", 1)]
    assert bench.untouched


def test_a_group_kicad_saved_broken_holds_the_whole_write_back(tmp_path: Path) -> None:
    kicad = FakeKicad(fill=lambda text: text.replace(f'(uuid "{ident("B")}")', f'(uuid "{ident("fresh")}")', 1))
    bench = _Bench(tmp_path, two_blocks(), kicad=kicad)
    outcome = bench.run()
    assert outcome.answer is Answer.NO and bench.untouched
    assert "KiCad saved a broken block group" in _data(outcome).not_written


def test_an_error_that_shows_only_once_a_block_is_off_again_holds_the_write_back(tmp_path: Path) -> None:
    trials: list[str] = []

    def judge(text: str) -> DrcReport:
        if ident("LINK") in text:
            trials.append(text)
            return _link_stays_open(text)
        return DrcReport(violations=(error("clearance", "R1"),) if trials else ())

    bench = _Bench(tmp_path, _with_a_far_part(), kicad=FakeKicad(judge))
    outcome = bench.run()
    assert outcome.answer is Answer.NO and bench.untouched
    assert _data(outcome).not_written == "the board gains DRC errors: clearance 1"


def test_blocks_with_nothing_to_route_are_told_and_nothing_is_written(tmp_path: Path) -> None:
    text = two_blocks().replace('(net "A")', '(net "A1")', 1).replace('(net "B")', '(net "B1")', 1)
    bench = _Bench(tmp_path, text)
    outcome = bench.run()
    assert outcome.answer is Answer.NO and bench.untouched
    assert _data(outcome).not_written == "no block has a net with two pads inside it"
    assert [one.what for one in outcome.skipped] == ["block left", "block right", "ground pads of GND"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_uncommitted_changes_are_refused_without_force(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "board"]):
        assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=tmp_path).returncode == 0
    bench.pcb.write_text(bench.text + "\n", encoding="utf-8")
    refused = bench.run()
    assert refused.answer is Answer.NO and isinstance(refused.data, RefusedData)
    assert bench.run(force=True).answer is Answer.YES


@pytest.mark.parametrize("field", [{"margin": 0}, {"margin": float("nan")}, {"blocks": [""]}, {"nonsense": 1}])
def test_the_request_is_checked_at_the_boundary(field: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RouteBlocksInput.model_validate(field)


# --- ground faults, judged after the trial repair ---------------------------------------------

_WHOLE = ((0, 0, 50, 40),)
#: R1.3 lies on the smaller piece of the first, R4.1 on that of the second.
_R1_APART = ((0, 0, 50, 12), (0, 12.5, 50, 40))
_R4_APART = ((0, 0, 30, 40), (30.5, 0, 50, 40))
#: Where the board's three ground pads lie.
_DOWN = ((10, 10.5), (11, 14), (34, 14))


def _ground_open(apart: bool) -> DrcReport:
    """KiCad's report where a ground pad is ``apart`` from the others, as it says so of every such pad."""
    return DrcReport(unconnected_items=(open_link("GND"),) if apart else ())


def _poured(pieces: tuple[Rect, ...] = _WHOLE) -> str:
    return filled("F.Cu", *pieces)


def _apart(by: str, *, cured: bool, pieces: tuple[Rect, ...] = _R1_APART) -> FakeKicad:
    """A KiCad whose fill falls in ``pieces`` while the track ``by`` is there, until a ground track joins it again.

    ``cured`` says whether that track, the ground pass of the repair, helps.
    """

    def split(text: str) -> bool:
        return ident(by) in text and not (cured and ident("GND") in text)

    def fill(text: str) -> str:
        whole, parted = _poured().strip(), _poured(pieces).strip()
        return text.replace(whole, parted) if split(text) else text.replace(parted, whole)

    def judge(text: str) -> DrcReport:
        return DrcReport(unconnected_items=(open_link("GND"),) if split(text) and not is_cut_out(text) else ())

    return FakeKicad(judge, fill)


def _ground_left(outcome: Outcome) -> list[tuple[str, str]]:
    return [(left.pad, left.fault.value) for left in _data(outcome).left_for_route_all]


def _messages(outcome: Outcome, block: str) -> list[str]:
    return [fault.message for data in _data(outcome).blocks if data.name == block for fault in data.faults]


def test_a_ground_pad_the_trial_repair_joins_is_no_fault_and_is_named_as_left_for_route_all(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(_poured()), kicad=_apart("A", cured=True))
    outcome = bench.run()
    assert (outcome.answer, _faults(outcome), _data(outcome).not_written) == (
        Answer.YES,
        {"left": [], "right": []},
        "",
    )
    assert _ground_left(outcome) == [("R1.3", "cut_off")]
    assert [nets for nets, _, _ in bench.router.seen] == [["A"], ["B"], ["LINK"], ["GND"]]
    assert ident("GND") not in bench.text and ident("LINK") not in bench.text


@pytest.mark.parametrize("partial", [False, True])
def test_a_ground_pad_the_repair_leaves_apart_is_the_fault_of_the_block_that_owns_the_part(
    tmp_path: Path, partial: bool
) -> None:
    bench = _Bench(tmp_path, two_blocks(_poured()), kicad=_apart("A", cured=False))
    outcome = bench.run(partial=partial)
    assert outcome.answer is Answer.NO
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD], "right": []}
    assert _messages(outcome, "left") == ["cut off their pour after the trial ground repair: R1.3"]
    assert _written(outcome) == (["left", "right"] if partial else ["right"])
    assert _ground_left(outcome) == []


def test_a_neighbours_wall_that_stays_when_the_owner_is_taken_off_holds_the_write_back(tmp_path: Path) -> None:
    """``right`` walls R1.3 in: taking ``left`` off does not free it, so the board is not written as if it did."""
    bench = _Bench(tmp_path, two_blocks(_poured()), kicad=_apart("B", cured=False))
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD], "right": []}
    assert outcome.answer is Answer.NO and bench.untouched
    assert _data(outcome).not_written == "the board gains ground faults the trial repair did not cure: R1.3"


def test_a_ground_pad_cut_off_before_any_block_was_routed_is_held_against_nobody(tmp_path: Path) -> None:
    kicad = FakeKicad(judge=lambda text: DrcReport(unconnected_items=() if is_cut_out(text) else (open_link("GND"),)))
    outcome = _Bench(tmp_path, two_blocks(_poured(_R1_APART)), kicad=kicad).run()
    assert (outcome.answer, _faults(outcome)) == (Answer.YES, {"left": [], "right": []})
    assert _ground_left(outcome) == []
    assert _excused(outcome) == ["ground pad R1.3 (cut_off)"]


def _excused(outcome: Outcome) -> list[str]:
    return [one.what for one in outcome.skipped if "without the new copper too" in one.reason]


def _apart_from_the_start(cure: Callable[[str], bool]) -> FakeKicad:
    """A KiCad that finds R1.3 cut off the drawn pour until a ground track joins it, where ``cure`` lets it."""

    def split(text: str) -> bool:
        return not is_cut_out(text) and not (ident("GND") in text and cure(text))

    def fill(text: str) -> str:
        whole, parted = _poured().strip(), _poured(_R1_APART).strip()
        return text.replace(whole, parted) if split(text) else text.replace(parted, whole)

    return FakeKicad(lambda text: DrcReport(unconnected_items=(open_link("GND"),) if split(text) else ()), fill)


def _trials(bench: _Bench, net: str = "LINK") -> list[bool]:
    """Whether ``left``'s copper was on the board of each trial route, in order."""
    return [ident("A") in text for nets, _, text in bench.router.seen if net in nets]


def test_a_pad_cut_off_before_that_the_repair_joins_only_without_the_new_copper_is_the_blocks_fault(
    tmp_path: Path,
) -> None:
    kicad = _apart_from_the_start(lambda text: ident("A") not in text)
    bench = _Bench(tmp_path, two_blocks(_poured(_R1_APART)), kicad=kicad)
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD], "right": []}
    assert _messages(outcome, "left") == ["cut off their pour after the trial ground repair: R1.3"]
    assert (_written(outcome), _excused(outcome)) == (["right"], [])
    assert _trials(bench) == [True, False], "tried once more on the board as it was"


def test_a_pad_cut_off_before_that_the_repair_joins_costs_no_second_trial(tmp_path: Path) -> None:
    kicad = _apart_from_the_start(lambda _: True)
    bench = _Bench(tmp_path, two_blocks(_poured(_R1_APART)), kicad=kicad)
    outcome = bench.run()
    assert (outcome.answer, _excused(outcome), _trials(bench)) == (Answer.YES, [], [True])


@pytest.mark.parametrize("blocks", [("left",), ("right",)])
def test_a_pad_cut_off_before_is_not_excused_when_the_trial_without_the_new_copper_does_not_finish(
    tmp_path: Path, blocks: tuple[str, ...]
) -> None:
    """R1 is ``left``'s: with ``right`` alone in the run its pad holds the write back instead."""
    own = {"left": "A", "right": "B"}[blocks[0]]

    @dataclass
    class HangsWithoutNewCopper(FakeRouter):
        def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
            self.hangs = frozenset() if ident(own) in copy.read_text(encoding="utf-8") else frozenset({"LINK"})
            return super().__call__(copy, args)

    kicad = _apart_from_the_start(lambda _: False)
    bench = _Bench(tmp_path, two_blocks(_poured(_R1_APART)), router=HangsWithoutNewCopper(), kicad=kicad)
    outcome = bench.run(*blocks)
    said = _messages(outcome, "left") + [held.message for held in _data(outcome).held_back]
    (message,) = said
    assert "R1.3" in message
    assert message.endswith(
        "; whether the new copper is the reason is not known, the trial without it did not finish: "
        "route.py did not finish in 1800 s"
    )
    assert _data(outcome).write is None and bench.untouched
    assert _excused(outcome) == []


def test_another_pad_of_the_same_number_cut_off_is_a_new_fault(tmp_path: Path) -> None:
    """R1 has two pads 3: one is apart from the start, the block's track moves the split over to the other."""
    twin = two_blocks(_poured(((0, 0, 50, 12), (0, 12.5, 50, 40))))
    twin = twin.replace(pad("3", 0, 0.5, "GND"), f"{pad('3', 0, 0.5, 'GND')} {pad('3', 0, 14, 'GND')}")
    moved = _poured(((0, 0, 50, 21), (0, 21.5, 50, 40)))

    def fill(text: str) -> str:
        return text.replace(_poured(_R1_APART).strip(), moved.strip()) if ident("A") in text else text

    kicad = FakeKicad(lambda text: _ground_open(not is_cut_out(text)), fill)
    outcome = _Bench(tmp_path, twin, kicad=kicad).run("left")
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD]}


def test_a_ground_fault_on_a_part_no_block_of_the_run_owns_holds_the_whole_write_back(tmp_path: Path) -> None:
    kicad = _apart("A", cured=False, pieces=_R4_APART)
    bench = _Bench(tmp_path, two_blocks(_poured()), kicad=kicad)
    outcome = bench.run("left")
    assert _faults(outcome) == {"left": []}
    assert outcome.answer is Answer.NO and bench.untouched
    assert _data(outcome).not_written == (
        f"the trial ground repair leaves faults on parts of no routed block: R4.1 (cut_off); {KEEP_PARTIAL_HINT}"
    )


def test_a_ground_fault_on_a_block_that_got_no_copper_holds_the_write_back_too(tmp_path: Path) -> None:
    """Its owner has no copper to take off, so it is another block's copper that is in the way."""
    kicad = _apart("A", cured=False, pieces=_R4_APART)
    bench = _Bench(tmp_path, two_blocks(_poured()), router=FakeRouter(fails=frozenset({"B"})), kicad=kicad)
    outcome = bench.run()
    assert _faults(outcome)["left"] == []
    assert _data(outcome).write is None and bench.untouched
    assert "R4.1 (cut_off)" in _data(outcome).not_written
    assert _held(outcome) == ["ground_pad"]


def test_an_error_the_repair_itself_causes_holds_the_whole_write_back(tmp_path: Path) -> None:
    apart = _apart("A", cured=True)

    def judge(text: str) -> DrcReport:
        found = (error("clearance", "GND", x=5),) if ident("GND") in text else ()
        return apart.judge(text).model_copy(update={"violations": found})

    bench = _Bench(tmp_path, two_blocks(_poured()), kicad=FakeKicad(judge, apart.fill))
    outcome = bench.run()
    assert _faults(outcome) == {"left": [], "right": []}
    assert outcome.answer is Answer.NO and bench.untouched
    assert _data(outcome).not_written == (
        f"the trial ground repair causes DRC errors: clearance 1; {KEEP_PARTIAL_HINT}"
    )
    assert _ground_left(outcome) == [], "nothing was written, so nothing is left for route all"


def _starved(x: float, y: float) -> Violation:
    at = Position(x=x, y=y)
    items = (ReportItem(uuid="zone"), ReportItem(uuid="pad", pos=at))
    return Violation(type="starved_thermal", severity=Severity.ERROR, items=items)


@pytest.mark.parametrize("cured", [True, False])
def test_a_starved_ground_pad_is_judged_after_the_repair_joined_it_solidly(tmp_path: Path, cured: bool) -> None:
    def judge(text: str) -> DrcReport:
        stands = ident("A") in text and not is_cut_out(text) and not (cured and "(zone_connect 2)" in text)
        return DrcReport(violations=(_starved(10, 10.5),) if stands else ())

    outcome = _Bench(tmp_path, two_blocks(_poured()), kicad=FakeKicad(judge)).run()
    assert _faults(outcome) == {"left": [] if cured else [FaultKind.GROUND_PAD], "right": []}
    assert _ground_left(outcome) == ([("R1.3", "starved_thermal")] if cured else [])
    if not cured:
        assert _messages(outcome, "left") == ["with too few relief spokes after the trial ground repair: R1.3"]


def test_a_starved_pad_of_no_ground_is_the_blocks_error_at_once(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        return DrcReport(violations=(_starved(9, 10),) if ident("A") in text and not is_cut_out(text) else ())

    outcome = _Bench(tmp_path, two_blocks(_poured()), kicad=FakeKicad(judge)).run("left")
    assert _faults(outcome) == {"left": [FaultKind.BOARD_ERROR]}
    assert _messages(outcome, "left") == ["the full board gains DRC errors: starved_thermal 1"]


@pytest.mark.parametrize(
    ("router", "says"),
    [
        (FakeRouter(fails=frozenset({"GND"})), "exited 3: no path"),
        (FakeRouter(hangs=frozenset({"GND"})), "did not finish in 1800 s"),
    ],
)
def test_a_ground_pass_that_fails_leaves_every_block_with_a_ground_pad_not_judged(
    tmp_path: Path, router: FakeRouter, says: str
) -> None:
    bench = _Bench(tmp_path, two_blocks(_poured()), router=router, kicad=_apart("A", cured=True))
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD], "right": [FaultKind.GROUND_PAD]}
    for block in ("left", "right"):
        (message,) = _messages(outcome, block)
        assert message.startswith("not judged") and says in message
    assert outcome.answer is Answer.NO and bench.untouched


def test_a_failed_trial_is_no_fault_of_a_block_without_a_ground_pad_or_a_leaving_net(tmp_path: Path) -> None:
    text = two_blocks(_poured()).replace('(net "LINK")', '(net "GND")', 1).replace('(net "LINK")', '(net "L2")', 1)
    text = text.replace(pad("1", -1, 0, "GND"), pad("1", -1, 0, "N1"))
    bench = _Bench(tmp_path, text, router=FakeRouter(fails=frozenset({"GND"})), kicad=_apart("A", cured=True))
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD], "right": []}


def test_a_ground_pad_walled_off_an_inner_plane_is_the_blocks_fault(tmp_path: Path) -> None:
    """The same board with the plane on the back layer is the control: the verdict does not depend on the layer."""

    def verdict(layer: str) -> tuple[list[str], list[str]]:
        """R1.3 has no way down to the plane once ``left`` is routed, the other ground pads have a via each."""
        vias = [f'(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))' for x, y in _DOWN]
        text = two_blocks(filled(layer, *_WHOLE), *vias)
        lost = '(via (at 10 10.5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))'
        kicad = FakeKicad(
            lambda text: _ground_open(ident("A") in text and not is_cut_out(text)),
            lambda text: text.replace(lost, "") if ident("A") in text else text,
        )
        outcome = _Bench(tmp_path / layer, text, kicad=kicad).run()
        return _messages(outcome, "left"), _written(outcome)

    walled = (["cut off their pour after the trial ground repair: R1.3"], ["right"])
    assert (verdict("In1.Cu"), verdict("B.Cu")) == (walled, walled)


@pytest.mark.parametrize("found_open", [True, False])
def test_an_open_ground_whose_zones_hold_no_copper_is_told(tmp_path: Path, found_open: bool) -> None:
    """There is a zone, so ``route all`` draws none, and nothing a pad could be cut off from."""
    kicad = FakeKicad(lambda text: _ground_open(found_open and not is_cut_out(text)))
    outcome = _Bench(tmp_path, two_blocks(_poured(())), kicad=kicad).run()
    told = {one.what: one.reason for one in outcome.skipped}
    assert list(told) == (["ground pads of GND"] if found_open else [])
    assert not found_open or "no copper" in told["ground pads of GND"]
    assert _written(outcome) == ["left", "right"]


def test_the_trial_repair_runs_when_no_net_leaves_the_blocks(tmp_path: Path) -> None:
    text = two_blocks(_poured()).replace('(net "LINK")', '(net "L1")', 1).replace('(net "LINK")', '(net "L2")', 1)
    outcome = _Bench(tmp_path, text, kicad=_apart("A", cured=False)).run()
    assert _data(outcome).leaving == []
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD], "right": []}


def test_a_ground_without_a_zone_is_judged_on_the_pour_route_all_will_draw(tmp_path: Path) -> None:
    """The pour comes after the leaving nets, as in ``route all``, and is on no board the run writes."""
    kicad = _drawn_pour(lambda text: _R1_APART if ident("A") in text else _WHOLE)
    bench = _Bench(tmp_path, two_blocks(), kicad=kicad)
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.GROUND_PAD], "right": []}
    assert _written(outcome) == ["right"]
    assert [one.what for one in outcome.skipped] == ["trial route of the board without left"]
    assert "pour GND" not in bench.router.seen[2][2]
    assert "pour GND" not in bench.text


def _drawn_pour(pieces: Callable[[str], tuple[Rect, ...]]) -> FakeKicad:
    """A KiCad that fills the pour of ``route all`` in the pieces ``pieces`` gives for the board."""

    def fill(text: str) -> str:
        if '"kicad_skill:pour GND"' not in text or is_cut_out(text):
            return text
        return text.rstrip()[:-1] + _poured(pieces(text)) + "\n)\n"

    def judge(text: str) -> DrcReport:
        apart = '"kicad_skill:pour GND"' in text and not is_cut_out(text) and pieces(text) != _WHOLE
        return _ground_open(apart)

    return FakeKicad(judge, fill)


def test_a_pad_the_missing_pour_would_cut_off_without_any_block_is_held_against_nobody(tmp_path: Path) -> None:
    outcome = _Bench(tmp_path, two_blocks(), kicad=_drawn_pour(lambda _: _R1_APART)).run()
    assert (outcome.answer, _faults(outcome)) == (Answer.YES, {"left": [], "right": []})
    assert _ground_left(outcome) == []
    assert _excused(outcome) == ["ground pad R1.3 (cut_off)"]


def test_a_pad_a_block_cuts_off_the_missing_pour_is_left_for_route_all_when_the_repair_joins_it(tmp_path: Path) -> None:
    kicad = _drawn_pour(lambda text: _R1_APART if ident("A") in text and ident("GND") not in text else _WHOLE)
    outcome = _Bench(tmp_path, two_blocks(), kicad=kicad).run()
    assert (outcome.answer, _faults(outcome)) == (Answer.YES, {"left": [], "right": []})
    assert _ground_left(outcome) == [("R1.3", "cut_off")]


def test_two_grounds_without_a_zone_are_refused_before_the_router_is_built(tmp_path: Path) -> None:
    text = two_blocks().replace(pad("1", -1, 0, "GND"), pad("1", -1, 0, "GNDA"))
    bench = _Bench(tmp_path, text)
    with pytest.raises(InputError, match="ground nets GND, GNDA have no zone; draw the zones of all of them but one"):
        bench.run()
    assert bench.built == 0 and bench.untouched


def test_cooling_copper_route_all_laid_on_a_ground_is_not_its_zone(tmp_path: Path) -> None:
    text = two_blocks().replace(pad("1", -1, 0, "GND"), pad("1", -1, 0, "GNDA", w=1.2))
    (cooling,) = cooling_layout(read_board(text), ("R4",))
    assert cooling.net == "GNDA"
    bench = _Bench(tmp_path, insert_items(text, cooling_zones([cooling])))
    with pytest.raises(InputError, match="ground nets GND, GNDA have no zone"):
        _cooled(bench, heat="R4")


# --- the cooling areas of route all -----------------------------------------------------------


def test_the_thermal_vias_a_block_is_routed_beside_keep_the_projects_hole_rule(tmp_path: Path) -> None:
    def seen(name: str, gap: float) -> int:
        bench = _Bench(tmp_path / name, two_blocks(_poured()))
        rules = {"board": {"design_settings": {"rules": {"min_hole_to_hole": gap}}}}
        bench.pcb.with_suffix(".kicad_pro").write_text(json.dumps(rules), encoding="utf-8")
        _cooled(bench, heat="R2")
        return max(len(read_board(text).vias) for _, _, text in bench.router.seen)

    assert seen("wide", 9.0) == 1 < seen("usual", 0.25)


def test_cooling_areas_are_on_every_board_the_router_sees_and_on_no_board_that_is_written(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(_poured()), router=FakeRouter(vias=frozenset({"A"})))
    roles = tmp_path / "roles.toml"
    roles.write_text('heat_sources = ["R2"]\n', encoding="utf-8")
    args = RouteBlocksInput(netlist=str(bench.netlist), roles=str(roles))
    outcome = route_blocks(bench.pcb, args, tools=bench.tools)
    assert (outcome.answer, _written(outcome)) == (Answer.YES, ["left", "right"])
    left, _, trial = (text for _, _, text in bench.router.seen)
    for text in (left, trial):
        assert '"kicad_skill:cooling-keepout R2"' in text
        assert "GND" in {via.net for via in read_board(text).vias}
        assert '"kicad_skill:cooling R2"' not in text
    assert any('"kicad_skill:cooling R2"' in text and ident("LINK") in text for text in bench.kicad.checked)
    assert "cooling" not in bench.text
    assert {via.net for via in read_board(bench.text).vias} == {"A"}


def test_the_pour_and_the_cooling_copper_of_an_escaped_ground_are_on_the_net_the_file_holds(tmp_path: Path) -> None:
    """The ground has no zone, so the trial draws its pour; R2's tab is on it, and so are the vias and zones there."""
    bench = _Bench(tmp_path, two_blocks().replace('"GND"', '"PWR{slash}GND"'))
    outcome = _cooled(bench, heat="R2")
    assert outcome.answer is Answer.YES
    last = bench.kicad.checked[-1]
    assert {'"kicad_skill:pour PWR/GND"', '"kicad_skill:cooling R2"'} <= set(re.findall(r'"kicad_skill:[^"]*"', last))
    assert "PWR/GND" in {via.net for via in read_board(last).vias}
    seen = [*bench.kicad.checked, *(text for _, _, text in bench.router.seen)]
    assert [text for text in seen if '(net "PWR/GND")' in text or '(net_name "PWR/GND")' in text] == []


def test_the_cooling_copper_of_an_escaped_net_routed_in_its_block_is_on_the_net_the_file_holds(tmp_path: Path) -> None:
    """The heat part's tab is on ``A``, which its block routes: the cut-out gets the cooling zones too."""
    text = two_blocks(_poured()).replace(pad("1", -1, 0, "A"), pad("1", -1, 0, "PB0{slash}A", w=1.2))
    bench = _Bench(tmp_path, text)
    assert _cooled(bench, heat="R2").answer is Answer.YES
    (cooled,) = [text for text in bench.kicad.checked if is_cut_out(text) and '"kicad_skill:cooling R2"' in text]
    zones = [zone for zone in read_board(cooled).zones if zone.net == "PB0/A"]
    assert len(zones) == 2
    assert '(net "PB0/A") (net_name' not in cooled


def test_a_track_without_a_uuid_is_told_beside_thermal_vias_that_have_none(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks(_poured()), router=FakeRouter(bare=frozenset({"A"})))
    roles = tmp_path / "roles.toml"
    roles.write_text('heat_sources = ["R2"]\n', encoding="utf-8")
    outcome = route_blocks(bench.pcb, RouteBlocksInput(netlist=str(bench.netlist), roles=str(roles)), tools=bench.tools)
    assert _faults(outcome)["left"] == [FaultKind.ROUTER_FAILED]


# --- what holds the write back, and the way on ------------------------------------------------


def test_keep_partial_writes_past_a_ground_fault_on_a_part_of_no_routed_block_and_still_names_it(
    tmp_path: Path,
) -> None:
    bench = _Bench(tmp_path, two_blocks(_poured()), kicad=_apart("A", cured=False, pieces=_R4_APART))
    outcome = bench.run("left", partial=True)
    data = _data(outcome)
    assert (outcome.answer, _written(outcome), data.not_written) == (Answer.NO, ["left"], "")
    assert _faults(outcome) == {"left": []}
    assert [(held.kind.value, "R4.1 (cut_off)" in held.message) for held in data.held_back] == [("ground_pad", True)]
    assert ident("A") in bench.text


def test_keep_partial_writes_past_an_error_of_the_repair_and_still_names_it(tmp_path: Path) -> None:
    apart = _apart("A", cured=True)

    def judge(text: str) -> DrcReport:
        found = (error("clearance", "GND", x=5),) if ident("GND") in text else ()
        return apart.judge(text).model_copy(update={"violations": found})

    bench = _Bench(tmp_path, two_blocks(_poured()), kicad=FakeKicad(judge, apart.fill))
    outcome = bench.run(partial=True)
    assert (outcome.answer, _written(outcome), _held(outcome)) == (Answer.NO, ["left", "right"], ["repair_error"])
    assert _ground_left(outcome) == [("R1.3", "cut_off")]


def test_keep_partial_never_writes_a_broken_block_group(tmp_path: Path) -> None:
    kicad = FakeKicad(fill=lambda text: text.replace(f'(uuid "{ident("B")}")', f'(uuid "{ident("fresh")}")', 1))
    bench = _Bench(tmp_path, two_blocks(), kicad=kicad)
    outcome = bench.run(partial=True)
    assert (outcome.answer, _data(outcome).write) == (Answer.NO, None) and bench.untouched
    assert "KiCad saved a broken block group" in _data(outcome).not_written


# --- the board as written, without the blocks taken off ---------------------------------------


def _left_fails(text: str) -> DrcReport:
    return DrcReport(violations=(error("clearance", "A"),) if is_cut_out(text) and ident("A") in text else ())


def test_a_board_written_without_a_faulty_block_says_it_was_not_tried_and_names_the_shared_nets(
    tmp_path: Path,
) -> None:
    bench = _Bench(tmp_path, two_blocks(), kicad=FakeKicad(_left_fails))
    outcome = bench.run()
    assert _written(outcome) == ["right"]
    (told,) = outcome.skipped
    assert told.what == "trial route of the board without left"
    assert "nets of the written blocks with a pad in them: LINK" in told.reason
    assert sum("LINK" in nets for nets, _, _ in bench.router.seen) == 1, "no second trial"


def test_a_board_written_without_a_faulty_block_that_shares_no_net_says_that_too(tmp_path: Path) -> None:
    outcome = _Bench(tmp_path, _with_a_far_part(), kicad=FakeKicad(_left_fails)).run()
    (told,) = outcome.skipped
    assert told.what == "trial route of the board without left"
    assert "no net of the written blocks has a pad in them" in told.reason


@pytest.mark.parametrize("blocks", [("left",), ()])
def test_nothing_is_said_of_a_trial_when_no_board_was_written_without_a_block(
    tmp_path: Path, blocks: tuple[str, ...]
) -> None:
    """One run takes its only block off and writes nothing, the other takes none off."""
    kicad = FakeKicad(_left_fails) if blocks else FakeKicad()
    outcome = _Bench(tmp_path, two_blocks(), kicad=kicad).run(*blocks)
    assert outcome.skipped == ()


def _held_by_left(kicad: FakeKicad) -> FakeKicad:
    """``kicad``, with an error of ``left``'s own on its cut-out, so ``left`` comes off again."""

    def judge(text: str) -> DrcReport:
        report = kicad.judge(text)
        return report.model_copy(update={"violations": (*report.violations, *_left_fails(text).violations)})

    return FakeKicad(judge, kicad.fill)


#: J1.1 lies on the smaller piece.
_J1_APART = ((0, 0, 50, 25), (0, 25.5, 50, 40))


def _with_a_ground_part() -> str:
    return two_blocks(_poured(), grouped_part("J1", 15, 30, pad("1", 0, 0, "GND")))


def test_a_ground_fault_that_goes_with_the_faulty_block_does_not_hold_the_others_back(tmp_path: Path) -> None:
    kicad = _held_by_left(_apart("A", cured=False, pieces=_J1_APART))
    bench = _Bench(tmp_path, _with_a_ground_part(), kicad=kicad)
    outcome = bench.run()
    data = _data(outcome)
    assert _faults(outcome) == {"left": [FaultKind.CUT_OUT_ERROR], "right": []}
    assert (outcome.answer, _written(outcome), data.held_back) == (Answer.NO, ["right"], [])
    assert data.not_written.startswith("blocks with a fault: left")
    assert _trials(bench) == [True, False], "the board to be written was tried once"
    (told,) = outcome.skipped
    assert told.what == "nets leaving the written blocks, on the board without left"
    assert "LINK" in told.reason


def test_an_error_of_the_repair_that_goes_with_the_faulty_block_does_not_hold_the_others_back(tmp_path: Path) -> None:
    apart = _apart("A", cured=True)

    def judge(text: str) -> DrcReport:
        found = (error("clearance", "GND", x=5),) if ident("GND") in text else ()
        return apart.judge(text).model_copy(update={"violations": found})

    outcome = _Bench(tmp_path, two_blocks(_poured()), kicad=_held_by_left(FakeKicad(judge, apart.fill))).run()
    assert (_written(outcome), _held(outcome)) == (["right"], [])


def test_a_ground_fault_that_stays_without_the_faulty_block_still_holds_the_write_back(tmp_path: Path) -> None:
    kicad = _held_by_left(_apart("B", cured=False, pieces=_J1_APART))
    bench = _Bench(tmp_path, _with_a_ground_part(), kicad=kicad)
    outcome = bench.run()
    assert _data(outcome).write is None and bench.untouched
    assert [held.message for held in _data(outcome).held_back] == [
        "the trial ground repair of the board without left leaves faults: J1.1 (cut_off)"
    ]


def test_a_ground_fault_a_passing_block_has_only_without_the_faulty_one_holds_the_write_back(tmp_path: Path) -> None:
    """J1.1 is free once ``left`` is off, but R4.1, of ``right``, is cut off then."""
    whole = _poured().strip()

    def pieces(text: str) -> str:
        if is_cut_out(text) or ident("LINK") not in text:
            return whole
        return _poured(_J1_APART if ident("A") in text else _R4_APART).strip()

    def fill(text: str) -> str:
        for one in (_poured(_J1_APART).strip(), _poured(_R4_APART).strip()):
            text = text.replace(one, whole)
        return text.replace(whole, pieces(text))

    kicad = FakeKicad(lambda text: _ground_open(pieces(text) != whole), fill)
    bench = _Bench(tmp_path, _with_a_ground_part(), kicad=_held_by_left(kicad))
    outcome = bench.run()
    assert _faults(outcome)["right"] == [] and bench.untouched
    assert "R4.1 (cut_off)" in _data(outcome).not_written and "J1.1" not in _data(outcome).not_written


def test_what_holds_the_write_back_stands_when_the_board_without_the_faulty_block_cannot_be_tried(
    tmp_path: Path,
) -> None:
    @dataclass
    class HangsWithoutLeft(FakeRouter):
        def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
            self.hangs = frozenset() if ident("A") in copy.read_text(encoding="utf-8") else frozenset({"LINK"})
            return super().__call__(copy, args)

    kicad = _held_by_left(_apart("A", cured=False, pieces=_J1_APART))
    bench = _Bench(tmp_path, _with_a_ground_part(), router=HangsWithoutLeft(), kicad=kicad)
    outcome = bench.run()
    (held,) = _data(outcome).held_back
    assert "J1.1 (cut_off)" in held.message
    assert held.message.endswith(
        "; not judged again without left: that trial did not finish: route.py did not finish in 1800 s"
    )
    assert _data(outcome).write is None and bench.untouched


def _split_by(pieces: Callable[[str], tuple[Rect, ...]]) -> FakeKicad:
    """A KiCad that fills the drawn pour in the pieces ``pieces`` gives for a board, a cut-out's always whole."""

    def shape(text: str) -> tuple[Rect, ...]:
        return _WHOLE if is_cut_out(text) else pieces(text)

    def fill(text: str) -> str:
        for one in (_J1_APART, _R1_APART, _R4_APART):
            text = text.replace(_poured(one).strip(), _poured().strip())
        unfilled = without_fills(f"({_poured()})")[1:-1].strip()  # as cooling copper laid beside it leaves the pour
        text = text.replace(unfilled, _poured().strip())
        return text.replace(_poured().strip(), _poured(shape(text)).strip())

    return FakeKicad(lambda text: _ground_open(shape(text) != _WHOLE), fill)


def test_what_is_left_for_route_all_is_what_the_trial_of_the_written_board_joined(tmp_path: Path) -> None:
    """The repair joins J1.1 again once ``left`` is off, so the first trial does not know of it."""

    def pieces(text: str) -> tuple[Rect, ...]:
        joined = ident("GND") in text and ident("A") not in text
        return _J1_APART if ident("B") in text and not joined else _WHOLE

    outcome = _Bench(tmp_path, _with_a_ground_part(), kicad=_held_by_left(_split_by(pieces))).run()
    assert (_written(outcome), _held(outcome)) == (["right"], [])
    assert _ground_left(outcome) == [("J1.1", "cut_off")]


def test_an_excused_pad_is_named_as_the_trial_of_the_written_board_leaves_it(tmp_path: Path) -> None:
    """R1.3 is cut off before the run; with ``left`` on the board it is not, and J1.1 is instead."""
    kicad = _split_by(lambda text: _J1_APART if ident("A") in text else _R1_APART)
    outcome = _Bench(tmp_path, _with_a_ground_part(), kicad=_held_by_left(kicad)).run()
    assert (_written(outcome), _held(outcome)) == (["right"], [])
    assert _excused(outcome) == ["ground pad R1.3 (cut_off)"]


def test_a_pad_cut_off_before_is_not_excused_when_it_would_only_be_starved_without_the_new_copper(
    tmp_path: Path,
) -> None:
    kicad = _split_by(lambda text: _WHOLE if ident("GND") in text and ident("A") not in text else _R1_APART)

    def judge(text: str) -> DrcReport:
        starved = ident("GND") in text and ident("A") not in text and not is_cut_out(text)
        return kicad.judge(text).model_copy(update={"violations": (_starved(10, 10.5),) if starved else ()})

    outcome = _Bench(tmp_path, two_blocks(_poured()), kicad=FakeKicad(judge, kicad.fill)).run()
    assert _messages(outcome, "left") == ["cut off their pour after the trial ground repair: R1.3"]
    assert _excused(outcome) == []


def _three_blocks(folder: Path, judge: Callable[[str], DrcReport]) -> _Bench:
    """``right`` routed before, its LINK leaving it for J1; ``left`` and ``third``, on net ``C``, still to route."""
    third = (
        grouped_part("R5", 20, 30, pad("1", -1, 0, "C"), pad("2", 1, 0, "")),
        grouped_part("R6", 20, 34, pad("1", -1, 0, "C"), pad("2", 1, 0, "")),
    )
    text = _with_a_far_part().rstrip()[:-1] + "\n".join(third) + "\n)\n"
    bench = _Bench(folder, text)
    netlist_file(bench.netlist, {**BLOCKS, "R5": "third", "R6": "third"})
    assert bench.run("right").answer is Answer.YES
    bench.before = bench.pcb.read_bytes()
    bench.kicad, bench.router = _held_by_left(FakeKicad(judge)), FakeRouter()
    return bench


def test_a_net_of_an_earlier_block_only_the_faulty_block_walls_in_does_not_hold_the_others_back(tmp_path: Path) -> None:
    bench = _three_blocks(tmp_path, _walled_by_left)
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.CUT_OUT_ERROR], "third": []}
    assert (_written(outcome), _held(outcome)) == (["third"], [])
    assert ident("C") in bench.text and ident("A") not in bench.text


def test_the_board_as_it_was_is_tried_once_however_often_it_is_asked_about(tmp_path: Path) -> None:
    """LINK is walled in by either new block, so both trials with new copper ask whether it was open before."""

    def judge(text: str) -> DrcReport:
        walled = ident("LINK") in text and (ident("A") in text or ident("C") in text)
        return DrcReport(unconnected_items=(open_link("LINK"),) if walled else ())

    bench = _three_blocks(tmp_path, judge)
    outcome = bench.run()
    assert (_data(outcome).write, _held(outcome)) == (None, ["leaving_net"])
    trials = [(ident("A") in text, ident("C") in text) for nets, _, text in bench.router.seen if "LINK" in nets]
    assert trials == [(True, True), (False, False), (False, True)]


# --- blocks routed before the run -------------------------------------------------------------


def _right_first(folder: Path, judge: Callable[[str], DrcReport], *, router: FakeRouter | None = None) -> _Bench:
    """``right`` is on the board already; LINK leaves it for J1 and no net of it reaches ``left``."""
    bench = _Bench(folder, _with_a_far_part())
    assert bench.run("right").answer is Answer.YES
    bench.before = bench.pcb.read_bytes()
    bench.kicad, bench.router = FakeKicad(judge), router or FakeRouter()
    return bench


def _walled_by_left(text: str) -> DrcReport:
    walled = ident("LINK") in text and ident("A") in text
    return DrcReport(unconnected_items=(open_link("LINK"),) if walled else ())


def test_a_net_of_a_block_routed_before_that_the_new_copper_walls_in_holds_the_write_back(tmp_path: Path) -> None:
    bench = _right_first(tmp_path, _walled_by_left)
    outcome = bench.run()
    data = _data(outcome)
    assert (outcome.answer, _faults(outcome)) == (Answer.NO, {"left": []})
    assert bench.untouched and data.leaving == ["LINK", "OTHER"]
    assert _held(outcome) == ["leaving_net"]
    assert "LINK (block right)" in data.not_written and data.not_written.endswith(KEEP_PARTIAL_HINT)
    trials = [text for nets, _, text in bench.router.seen if "LINK" in nets]
    assert [ident("A") in text for text in trials] == [True, False], "tried once more on the board as it was"


def test_keep_partial_writes_past_a_walled_in_net_of_a_block_routed_before(tmp_path: Path) -> None:
    outcome = _right_first(tmp_path, _walled_by_left).run(partial=True)
    assert (outcome.answer, _written(outcome), _data(outcome).not_written) == (Answer.NO, ["left"], "")
    assert _held(outcome) == ["leaving_net"]


def test_a_net_of_a_block_routed_before_that_was_open_without_the_new_copper_is_told_and_holds_nothing(
    tmp_path: Path,
) -> None:
    outcome = _right_first(tmp_path, _link_stays_open).run()
    assert (outcome.answer, _written(outcome), _held(outcome)) == (Answer.YES, ["left"], [])
    told = {one.what: one.reason for one in outcome.skipped}
    assert "without the new blocks" in told["net LINK of block right"]


def test_the_board_as_it_was_is_tried_only_when_a_net_of_a_block_routed_before_stays_open(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        return DrcReport(unconnected_items=(open_link("OTHER"),) if ident("OTHER") in text else ())

    bench = _right_first(tmp_path, judge)
    outcome = bench.run()
    assert _faults(outcome) == {"left": [FaultKind.LEAVING_NET]}
    assert sum("LINK" in nets for nets, _, _ in bench.router.seen) == 1


def test_a_trial_that_does_not_finish_leaves_the_nets_of_blocks_routed_before_not_judged(tmp_path: Path) -> None:
    bench = _right_first(tmp_path, _link_stays_open, router=FakeRouter(hangs=frozenset({"LINK"})))
    outcome = bench.run()
    (held,) = _data(outcome).held_back
    assert held.kind.value == "leaving_net"
    assert held.message.startswith("not judged, the nets leaving the blocks routed before: LINK (block right)")
    assert bench.untouched


def test_a_second_trial_that_does_not_finish_is_not_read_as_a_net_open_before(tmp_path: Path) -> None:
    """Whether LINK connected without the new copper is not known, so it is held back and said."""

    @dataclass
    class HangsWithoutLeft(FakeRouter):
        def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
            self.hangs = frozenset() if ident("A") in copy.read_text(encoding="utf-8") else frozenset({"LINK"})
            return super().__call__(copy, args)

    outcome = _right_first(tmp_path, _walled_by_left, router=HangsWithoutLeft()).run()
    (held,) = _data(outcome).held_back
    assert "LINK (block right)" in held.message and "did not finish in 1800 s" in held.message
    assert _data(outcome).write is None


@pytest.mark.parametrize("named", [(), ("left",)])
def test_a_block_routed_before_is_told_as_not_judged_again(tmp_path: Path, named: tuple[str, ...]) -> None:
    bench = _Bench(tmp_path, two_blocks())
    bench.run("right")
    (told,) = bench.run(*named).skipped
    assert (told.what, "not judged again" in told.reason) == ("block right", True)


def _with_nothing_to_route_in_left() -> str:
    return two_blocks().replace('(net "A")', '(net "A1")', 1)


def test_a_block_with_nothing_to_route_does_not_keep_a_finished_board_from_reading_as_routed(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, _with_nothing_to_route_in_left())
    assert bench.run("right").answer is Answer.YES
    built = bench.built
    with pytest.raises(InputError, match=r"every block is routed already .*nothing to route in left"):
        bench.run()
    assert bench.built == built
    named = bench.run("left")
    assert _data(named).not_written == "no block has a net with two pads inside it"


def test_a_block_with_nothing_to_route_does_not_hide_one_that_has(tmp_path: Path) -> None:
    outcome = _Bench(tmp_path, _with_nothing_to_route_in_left()).run()
    assert (outcome.answer, _written(outcome)) == (Answer.YES, ["right"])


# --- groups in the way ------------------------------------------------------------------------


def _group(name: str, *members: str) -> str:
    held = " ".join(f'"{ident(member)}"' for member in members)
    return f'\t(group "{name}" (uuid "{ident(name)}") (members {held}))\n'


@pytest.mark.parametrize(("name", "said"), [("mine", "group mine"), ("", "an unnamed group")])
def test_a_part_in_a_users_group_is_refused_before_the_router_is_built(tmp_path: Path, name: str, said: str) -> None:
    group = _group(name, "R2", "R4")
    bench = _Bench(tmp_path, two_blocks(group))
    with pytest.raises(InputError, match=rf"R2 is in {said}.*R4 is in {said}.*ungroup it in KiCad"):
        bench.run()
    assert bench.built == 0 and bench.untouched
    bench.pcb.write_text(bench.text.replace(group, ""), encoding="utf-8")
    assert bench.run().answer is Answer.YES


def test_a_users_group_with_a_part_of_no_block_that_gets_a_group_is_no_reason_to_refuse(tmp_path: Path) -> None:
    text = _with_nothing_to_route_in_left().rstrip()[:-1] + _group("mine", "R1") + ")\n"
    outcome = _Bench(tmp_path, text).run()
    assert (outcome.answer, _written(outcome)) == (Answer.YES, ["right"])


@pytest.mark.parametrize("members", [("R1", "R2", "a"), ("a",)])
def test_a_group_named_only_the_prefix_is_refused_and_ungrouping_it_leads_on(
    tmp_path: Path, members: tuple[str, ...]
) -> None:
    group = _group("block:", *members)
    bench = _Bench(tmp_path, two_blocks(segment("A", "a"), group))
    with pytest.raises(InputError, match=r"names no block; ungroup it in KiCad .* --clear-loose") as refused:
        bench.run()
    assert "--remove" not in str(refused.value)
    bench.pcb.write_text(bench.text.replace(group, ""), encoding="utf-8")
    with pytest.raises(InputError, match=r"by net: A \(1\)"):
        bench.run()
    cleared = route_blocks(bench.pcb, RouteBlocksInput(clear_loose=True), tools=bench.tools)
    assert (cleared.answer, bench.run().answer) == (Answer.YES, Answer.YES)


# --- edits during a run, and what waits for route all ------------------------------------------


@pytest.mark.parametrize("force", [False, True])
def test_a_board_edited_during_the_run_keeps_the_edit_and_the_report_is_given(tmp_path: Path, force: bool) -> None:
    def judge(text: str) -> DrcReport:
        del text
        bench.pcb.write_bytes(edited)
        return DrcReport()

    bench = _Bench(tmp_path, two_blocks(), kicad=FakeKicad(judge))
    edited = bench.before + b"\n"
    outcome = bench.run(force=force)
    data = _data(outcome)
    assert (outcome.answer, data.write) == (Answer.NO, None)
    assert data.refused is not None and data.refused.verdict is Verdict.REFUSE_CHANGED
    assert (len(data.blocks), data.left_for_route_all, data.not_written) == (2, [], data.refused.reason)
    assert bench.pcb.read_bytes() == edited and not list(tmp_path.glob("*.bak"))


def test_a_board_with_windows_line_ends_is_no_edit(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, two_blocks())
    bench.pcb.write_bytes(bench.before.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert bench.run().answer is Answer.YES


def _tab_on_a() -> str:
    """R1's pad 1 is its largest, so ``A`` is the net of its tab."""
    return two_blocks(_poured()).replace(pad("1", -1, 0, "A"), pad("1", -1, 0, "A", w=1.2), 1)


def _cooled(bench: _Bench, *, partial: bool = False, heat: str = "R1") -> Outcome:
    roles = bench.pcb.with_name("roles.toml")
    roles.write_text(f'heat_sources = ["{heat}"]\n', encoding="utf-8")
    args = RouteBlocksInput(netlist=str(bench.netlist), roles=str(roles))
    return route_blocks(bench.pcb, args, tools=bench.tools, keep_partial=partial)


def test_a_tab_net_only_the_cooling_zone_joins_is_named_as_left_for_route_all(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        return DrcReport(unconnected_items=() if '"kicad_skill:cooling R1"' in text else (open_link("A"),))

    outcome = _cooled(_Bench(tmp_path, _tab_on_a(), kicad=FakeKicad(judge)))
    assert (outcome.answer, _faults(outcome)) == (Answer.YES, {"left": [], "right": []})
    assert _data(outcome).nets_left_for_route_all == ["A"]


def test_a_cut_out_that_gets_a_cooling_zone_is_filled_from_scratch(tmp_path: Path) -> None:
    """KiCad puts a thermal via that lies in an old fill of another net on that net."""
    bench = _Bench(tmp_path, _tab_on_a())
    _cooled(bench)
    cut = [text for text in bench.kicad.checked if is_cut_out(text) and '"kicad_skill:cooling R1"' in text]
    assert cut and not [text for text in cut if "filled_polygon" in text]


def test_the_trial_lays_a_thermal_via_again_that_its_router_run_took(tmp_path: Path) -> None:
    class _Sweeps(FakeRouter):
        def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
            run = super().__call__(copy, args)
            lines = copy.read_text(encoding="utf-8").splitlines(keepends=True)
            copy.write_text("".join(line for line in lines if not line.startswith("\t(via ")), encoding="utf-8")
            return run

    tab = pad("1", -1, 0, "A", w=4, h=4)  # room for thermal vias
    bench = _Bench(tmp_path, two_blocks(_poured()).replace(pad("1", -1, 0, "A"), tab, 1), router=_Sweeps())
    _cooled(bench)
    trials = [text for text in bench.kicad.checked if not is_cut_out(text) and ident("LINK") in text]
    assert trials and all("\t(via " in text for text in trials)


def test_a_tab_net_the_tracks_join_is_not_left_for_route_all(tmp_path: Path) -> None:
    assert _data(_cooled(_Bench(tmp_path, _tab_on_a()))).nets_left_for_route_all == []


def test_a_tab_net_open_on_the_cut_out_too_is_a_fault_and_nothing_route_all_joins(tmp_path: Path) -> None:
    kicad = FakeKicad(lambda _: DrcReport(unconnected_items=(open_link("A"),)))
    outcome = _cooled(_Bench(tmp_path, _tab_on_a(), kicad=kicad), partial=True)
    assert FaultKind.OPEN_NET in _faults(outcome)["left"]
    assert (_written(outcome), _data(outcome).nets_left_for_route_all) == (["left", "right"], [])


def test_a_board_whose_trial_did_not_finish_names_nothing_as_left_for_route_all(tmp_path: Path) -> None:
    """What ``route all`` joins is only known from a trial that did; the run of the next test is the control."""
    apart = _apart("A", cured=True)

    def judge(text: str) -> DrcReport:
        tab = () if '"kicad_skill:cooling R1"' in text else (open_link("A"),)
        report = apart.judge(text)
        return report.model_copy(update={"unconnected_items": (*report.unconnected_items, *tab)})

    router = FakeRouter(hangs=frozenset({"LINK"}))
    bench = _Bench(tmp_path, _tab_on_a(), router=router, kicad=FakeKicad(judge, apart.fill))
    outcome = _cooled(bench, partial=True)
    assert _written(outcome) == ["left", "right"]
    assert (_ground_left(outcome), _data(outcome).nets_left_for_route_all) == ([], [])


def test_a_tab_net_still_open_in_the_trial_is_not_named_as_left_for_route_all(tmp_path: Path) -> None:
    """``A`` leaves ``left`` for J1, so the cooling copper that joins it inside the block is not enough."""
    far = grouped_part("J1", 25, 30, pad("1", 0, 0, "A"))
    text = _tab_on_a().rstrip()[:-1] + far + "\n)\n"
    kicad = FakeKicad(lambda text: DrcReport(unconnected_items=() if is_cut_out(text) else (open_link("A"),)))
    outcome = _cooled(_Bench(tmp_path, text, kicad=kicad), partial=True)
    assert FaultKind.LEAVING_NET in _faults(outcome)["left"]
    assert (_written(outcome), _data(outcome).nets_left_for_route_all) == (["left", "right"], [])


def test_a_tab_net_the_trial_of_the_written_board_leaves_open_is_not_named_as_left_for_route_all(
    tmp_path: Path,
) -> None:
    """``B`` leaves ``right`` for J2 and connects only while ``left``, which comes off, is on the board."""
    parts = (grouped_part("J1", 15, 30, pad("1", 0, 0, "GND")), grouped_part("J2", 25, 30, pad("1", 0, 0, "B")))
    tab = pad("2", 1, 0, "B")
    text = two_blocks(_poured(), *parts)
    at = text.index(tab, text.index('"R4"'))
    text = text[:at] + text[at:].replace(tab, pad("2", 1, 0, "B", w=1.2), 1)
    apart = _split_by(lambda text: _J1_APART if ident("A") in text else _WHOLE)

    def judge(text: str) -> DrcReport:
        joined = is_cut_out(text) or ('"kicad_skill:cooling R4"' in text and ident("A") in text)
        report = apart.judge(text)
        return report.model_copy(
            update={"unconnected_items": (*report.unconnected_items, *(() if joined else (open_link("B"),)))}
        )

    outcome = _cooled(_Bench(tmp_path, text, kicad=_held_by_left(FakeKicad(judge, apart.fill))), heat="R4")
    assert (_written(outcome), _data(outcome).nets_left_for_route_all) == (["right"], [])


@pytest.mark.parametrize("edited", [False, True])
def test_a_refused_write_leaves_nothing_for_route_all(tmp_path: Path, edited: bool) -> None:
    """The run without the edit is the control: it names a ground pad and the tab net."""
    apart = _apart("A", cured=True)

    def judge(text: str) -> DrcReport:
        if edited:
            bench.pcb.write_bytes(bench.before + b"\n")
        report = apart.judge(text)
        tab = () if '"kicad_skill:cooling R1"' in text else (open_link("A"),)
        return report.model_copy(update={"unconnected_items": (*report.unconnected_items, *tab)})

    bench = _Bench(tmp_path, _tab_on_a(), kicad=FakeKicad(judge, apart.fill))
    outcome = _cooled(bench)
    left = (_ground_left(outcome), _data(outcome).nets_left_for_route_all)
    assert (_data(outcome).refused is not None, left) == (
        (True, ([], [])) if edited else (False, ([("R1.3", "cut_off")], ["A"]))
    )


# --- connections of other nets the new copper opens ---

#: ``5V`` joins J1, J2 and J3, parts in no block, through a pour of its own; it is no net of any block.
_5V_PADS = {"J1": 5, "J2": 25, "J3": 45}
_J1_OFF = ((0, 30, 15, 40), (15.5, 30, 50, 40))
_J3_OFF = ((0, 30, 35, 40), (35.5, 30, 50, 40))
_BOTH_OFF = ((0, 30, 15, 40), (15.5, 30, 35, 40), (35.5, 30, 50, 40))
_5V_WHOLE = ((0, 30, 50, 40),)


def _5v(pieces: tuple[Rect, ...]) -> str:
    return filled("F.Cu", *pieces, net="5V", name="pour 5V")


def _with_5v(*extra: str, pieces: tuple[Rect, ...] = _5V_WHOLE) -> str:
    parts = [grouped_part(ref, x, 35, pad("1", 0, 0, "5V"), pad("2", 1.5, 0, "")) for ref, x in _5V_PADS.items()]
    return two_blocks(_5v(pieces), *parts, *extra)


def _5v_filled(pieces: Callable[[str], tuple[Rect, ...]], judge: Callable[[str], DrcReport] | None = None) -> FakeKicad:
    """A KiCad whose fill of the ``5V`` pour falls in the ``pieces`` of the board's text, and finds the net open then.

    A track of ``5V`` joins the pieces again unless ``pieces`` says otherwise. ``judge`` adds what else it finds.
    """

    def fill(text: str) -> str:
        for known in (_5V_WHOLE, _J1_OFF, _J3_OFF, _BOTH_OFF):
            text = text.replace(_5v(known).strip(), _5v(pieces(text)).strip())
        return text

    def report(text: str) -> DrcReport:
        found = judge(text) if judge else DrcReport()
        links = () if is_cut_out(text) or len(pieces(text)) == 1 else (open_link("5V"),)
        return found.model_copy(update={"unconnected_items": (*found.unconnected_items, *links)})

    return FakeKicad(report, fill)


def _cut_by(name: str, *, joined_again: bool) -> Callable[[str], tuple[Rect, ...]]:
    """``5V`` loses J1 while the track ``name`` is on the board, until a track of its own when ``joined_again``."""
    return lambda text: _J1_OFF if ident(name) in text and not (joined_again and ident("5V") in text) else _5V_WHOLE


def _kinds(outcome: Outcome) -> dict[str, list[str]]:
    return {name: [kind.value for kind in kinds] for name, kinds in _faults(outcome).items()}


_OPENED = "opens connections the board had, and the trial does not join them again: 5V (J1.1)"


def test_a_net_the_new_copper_opens_and_the_trial_joins_again_is_named_as_left_for_route_all(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(_cut_by("A", joined_again=True)))
    outcome = bench.run()
    data = _data(outcome)
    assert (outcome.answer, _kinds(outcome), data.held_back) == (Answer.YES, {"left": [], "right": []}, [])
    assert (data.leaving, data.nets_left_for_route_all, outcome.skipped) == (["LINK"], ["5V"], ())
    assert _trials(bench, "5V") == [True], "routed as route all would, and no second trial"
    assert ident("5V") not in bench.text


def test_a_poured_net_no_new_copper_opens_is_routed_in_the_trial_and_not_named(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(lambda _: _5V_WHOLE))
    outcome = bench.run()
    assert (outcome.answer, _data(outcome).nets_left_for_route_all, _trials(bench, "5V")) == (Answer.YES, [], [True])


@pytest.mark.parametrize("partial", [False, True])
def test_a_net_the_trial_cannot_join_again_is_the_fault_of_the_block_that_opened_it(
    tmp_path: Path, partial: bool
) -> None:
    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(_cut_by("B", joined_again=False)))
    outcome = bench.run(partial=partial)
    data = _data(outcome)
    assert (outcome.answer, _kinds(outcome)) == (Answer.NO, {"left": [], "right": ["opened_net"]})
    assert _messages(outcome, "right") == [_OPENED]
    assert (_written(outcome), data.held_back) == (["left", "right"] if partial else ["left"], [])
    assert data.nets_left_for_route_all == []
    assert _trials(bench, "5V") == [True, False], "once more on the board as it was"


def test_a_connection_is_missed_though_as_many_were_open_before(tmp_path: Path) -> None:
    """J1 stands alone before the run; afterwards J3 does, and one link of ``5V`` is open each time."""
    kicad = _5v_filled(lambda text: _J3_OFF if ident("A") in text else _J1_OFF)
    outcome = _Bench(tmp_path, _with_5v(pieces=_J1_OFF), kicad=kicad).run()
    assert _kinds(outcome) == {"left": ["opened_net"], "right": []}
    assert _messages(outcome, "left") == [_OPENED.replace("J1.1", "J3.1")]


def test_a_connection_open_before_is_held_against_nobody(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, _with_5v(pieces=_J1_OFF), kicad=_5v_filled(lambda _: _J1_OFF))
    outcome = bench.run()
    assert (outcome.answer, _kinds(outcome), outcome.skipped) == (Answer.YES, {"left": [], "right": []}, ())
    assert (_data(outcome).nets_left_for_route_all, _trials(bench)) == ([], [True])


def test_a_connection_the_trial_opens_without_the_new_copper_too_is_told_and_held_against_nobody(
    tmp_path: Path,
) -> None:
    """The track of ``LINK``, which every route of the board needs, cuts J1 off the pour."""
    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(_cut_by("LINK", joined_again=False)))
    outcome = bench.run()
    assert (outcome.answer, _kinds(outcome), _data(outcome).held_back) == (Answer.YES, {"left": [], "right": []}, [])
    assert _excused(outcome) == ["connections of net 5V"]
    assert _trials(bench) == [True, False]


def _cut_beside_link(text: str) -> tuple[Rect, ...]:
    """``LINK`` finds a way that spares the pour until ``left``'s copper is there."""
    return _J1_OFF if ident("LINK") in text and ident("A") in text else _5V_WHOLE


def test_a_connection_only_the_trial_opens_is_the_fault_of_the_one_block_there_is(tmp_path: Path) -> None:
    outcome = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(_cut_beside_link)).run("left")
    assert (_kinds(outcome), _messages(outcome, "left")) == ({"left": ["opened_net"]}, [_OPENED])
    assert _held(outcome) == []


@pytest.mark.parametrize("partial", [False, True])
def test_a_connection_only_the_trial_opens_beside_two_blocks_holds_the_write_back(
    tmp_path: Path, partial: bool
) -> None:
    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(_cut_beside_link))
    outcome = bench.run(partial=partial)
    assert (outcome.answer, _kinds(outcome)) == (Answer.NO, {"left": [], "right": []})
    assert _held(outcome) == ["opened_net"]
    assert _data(outcome).held_back[0].message == f"the new copper {_OPENED}"
    assert _written(outcome) == (["left", "right"] if partial else [])


def test_what_the_trial_opens_beside_a_faulty_block_only_does_not_hold_the_other_back(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(_cut_beside_link, _left_fails))
    outcome = bench.run()
    assert (_kinds(outcome)["right"], _held(outcome), _written(outcome)) == ([], [], ["right"])


def test_what_the_trial_still_opens_without_the_faulty_block_holds_the_write_back(tmp_path: Path) -> None:
    def pieces(text: str) -> tuple[Rect, ...]:
        return _J1_OFF if ident("LINK") in text and ident("B") in text else _5V_WHOLE

    outcome = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(pieces, _left_fails)).run()
    assert (_held(outcome), _written(outcome)) == (["opened_net"], [])


def test_a_net_the_board_without_the_faulty_block_opens_and_no_trial_joined_is_not_written(tmp_path: Path) -> None:
    def pieces(text: str) -> tuple[Rect, ...]:
        return _J1_OFF if ident("B") in text and ident("A") not in text else _5V_WHOLE

    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(pieces, _left_fails))
    outcome = bench.run()
    assert (outcome.answer, bench.untouched) == (Answer.NO, True)
    assert _data(outcome).not_written == "the board loses connections no trial joined again: 5V"
    assert _data(outcome).nets_left_for_route_all == []


def test_a_net_only_the_faulty_block_opened_is_not_left_for_route_all(tmp_path: Path) -> None:
    kicad = _5v_filled(_cut_by("A", joined_again=True), _left_fails)
    outcome = _Bench(tmp_path, _with_5v(), kicad=kicad).run()
    assert (_written(outcome), _data(outcome).nets_left_for_route_all) == (["right"], [])


@pytest.mark.parametrize("fails", ["LINK", "5V"])
def test_a_trial_that_does_not_finish_leaves_an_opened_net_not_judged(tmp_path: Path, fails: str) -> None:
    router = FakeRouter(fails=frozenset({fails}))
    bench = _Bench(tmp_path, _with_5v(), router=router, kicad=_5v_filled(_cut_by("A", joined_again=True)))
    outcome = bench.run(partial=True)
    (said,) = _messages(outcome, "left")
    assert "the connections it opened (5V)" in said and "did not finish" in said
    assert "connections" not in _messages(outcome, "right")[0]
    assert _data(outcome).nets_left_for_route_all == []


@pytest.mark.parametrize("blocks", [("left",), ()])
def test_an_opened_net_is_not_excused_when_the_board_as_it_was_cannot_be_tried(
    tmp_path: Path, blocks: tuple[str, ...]
) -> None:
    class _FailsBare(FakeRouter):
        """A router whose run fails on a board without any block's copper."""

        def __call__(self, copy: Path, args: Sequence[str], /) -> KrtRun:
            text = copy.read_text(encoding="utf-8")
            self.fails = frozenset() if is_cut_out(text) or ident("A") in text else frozenset({"LINK"})
            return super().__call__(copy, args)

    outcome = _Bench(tmp_path, _with_5v(), router=_FailsBare(), kicad=_5v_filled(_cut_beside_link)).run(*blocks)
    held = [one.message for one in _data(outcome).held_back]
    (said,) = _messages(outcome, "left") if blocks else held
    assert "the trial without it did not finish" in said and "no path" in said


@pytest.mark.parametrize("cut_by", [("A",), ("A", "LINK")], ids=["by the block", "in the trial only"])
def test_an_opened_net_that_leaves_the_blocks_is_named_once_per_block(tmp_path: Path, cut_by: tuple[str, ...]) -> None:
    """``LINK`` has a pour here, which is cut between R1 and R3 once ``left``'s copper is there: both blocks hold it."""
    whole, parted = ((0, 0, 50, 9.9),), ((0, 0, 20, 9.9), (21, 0, 50, 9.9))

    def pour(pieces: tuple[Rect, ...]) -> str:
        return filled("F.Cu", *pieces, net="LINK", name="pour LINK").strip()

    def judge(text: str) -> DrcReport:
        return DrcReport(unconnected_items=(open_link("LINK"),) if pour(parted) in text else ())

    def fill(text: str) -> str:
        old, new = (whole, parted) if all(ident(name) in text for name in cut_by) else (parted, whole)
        return text.replace(pour(old), pour(new))

    kicad = FakeKicad(lambda text: judge(fill(text)) if not is_cut_out(text) else DrcReport(), fill)
    outcome = _Bench(tmp_path, two_blocks(filled("F.Cu", *whole, net="LINK", name="pour LINK")), kicad=kicad).run()
    assert _kinds(outcome) == {"left": ["leaving_net"], "right": ["leaving_net"]}
    assert _held(outcome) == []


def test_a_block_taken_off_for_what_it_opened_leaves_nothing_else_to_say_of_the_board(tmp_path: Path) -> None:
    bench = _Bench(tmp_path, _with_5v(), kicad=_5v_filled(_cut_by("A", joined_again=False)))
    outcome = bench.run("left")
    assert (_kinds(outcome), bench.untouched) == ({"left": ["opened_net"]}, True)
    assert _data(outcome).not_written == f"blocks with a fault: left; {KEEP_PARTIAL_HINT}"


def test_a_net_a_block_opens_that_every_route_of_the_board_opens_too_does_not_bar_the_write(tmp_path: Path) -> None:
    kicad = _5v_filled(lambda text: _J1_OFF if ident("A") in text or ident("LINK") in text else _5V_WHOLE)
    outcome = _Bench(tmp_path, _with_5v(), kicad=kicad).run()
    assert (outcome.answer, _written(outcome)) == (Answer.YES, ["left", "right"])
    assert (_excused(outcome), _data(outcome).nets_left_for_route_all) == (["connections of net 5V"], [])


def test_a_connection_the_ground_repair_opens_is_judged_too(tmp_path: Path) -> None:
    """The repair's track on ``GND``, which only ``left``'s copper makes needed, cuts J1 off ``5V``."""
    ground = _apart("A", cured=True)
    supply = _5v_filled(lambda text: _J1_OFF if ident("GND") in text else _5V_WHOLE, ground.judge)
    kicad = FakeKicad(supply.judge, lambda text: supply.fill(ground.fill(text)))
    outcome = _Bench(tmp_path, _with_5v(_poured()), kicad=kicad).run()
    assert (_held(outcome), _ground_left(outcome)) == (["opened_net"], [])
    assert _data(outcome).held_back[0].message == f"the new copper {_OPENED}"


# --- old ground vias --------------------------------------------------------------------------

#: Each block's track on a row of its own; LINK's stays at (1, 1).
_ROWS = {"A": (8.0, 12.0), "B": (33.0, 12.0)}


def _vias(text: str) -> set[str]:
    there = {item.uuid for item in copper_items(text) if item.net == "GND"}
    return {name for name in ("a", "b", "away", "r1") if ident(name) in there}


def _deleted(outcome: Outcome) -> list[tuple[str, int, int]]:
    return [(net.net, net.tracks, net.vias) for net in _data(outcome).deleted_ground]


def _stitched(folder: Path, *extra: str, kicad: FakeKicad | None = None, fails: str = "") -> _Bench:
    """A ground via on each block's track, and one away from both."""
    vias = (ground_via(8.5, 12, "a"), ground_via(33.5, 12, "b"), ground_via(20, 30, "away"))
    router = FakeRouter(starts=_ROWS, fails=frozenset({fails} if fails else ()))
    return _Bench(folder, two_blocks(*vias, *extra), router=router, kicad=kicad)


def test_the_result_names_the_deleted_ground_vias_by_net_and_a_second_run_takes_the_board(tmp_path: Path) -> None:
    other = ground_via(33.2, 12, "x").replace('"GND"', '"/S{slash}1/GND"')
    bench = _stitched(tmp_path, other)
    outcome = bench.run()
    assert (outcome.answer, _deleted(outcome)) == (Answer.YES, [("/S/1/GND", 0, 1), ("GND", 0, 2)])
    assert _vias(bench.text) == {"away"}
    route_blocks(bench.pcb, RouteBlocksInput(remove=("left",)), tools=bench.tools, force=True)
    again = bench.run(force=True)
    assert (again.answer, _written(again), _deleted(again)) == (Answer.YES, ["left"], [])


def test_a_group_of_the_users_that_held_a_deleted_ground_via_is_named(tmp_path: Path) -> None:
    mine = render_group(BoardGroup("mine", ident("mine"), (ident("a"), ident("away"))))
    other = render_group(BoardGroup("untouched", ident("other"), (ident("away"),)))
    bench = _stitched(tmp_path, mine, other)
    outcome = bench.run()
    assert (outcome.answer, _deleted(outcome)) == (Answer.YES, [("GND", 0, 2)])
    assert [(one.what, "holds 1 via it" in one.reason) for one in outcome.skipped if one.what.startswith("group ")] == [
        ("group mine", True)
    ]
    members = {group.name: group.members for group in board_groups(bench.text)}
    assert (members["mine"], members["untouched"]) == ((ident("away"),), (ident("away"),))


def test_a_block_taken_off_keeps_the_ground_vias_that_were_in_its_way(tmp_path: Path) -> None:
    kicad = FakeKicad(lambda text: DrcReport(unconnected_items=(open_link("B"),) if ident("B") in text else ()))
    bench = _stitched(tmp_path, kicad=kicad)
    outcome = bench.run()
    assert (_written(outcome), _deleted(outcome)) == (["left"], [("GND", 0, 1)])
    assert _vias(bench.text) == {"b", "away"}


def test_a_via_two_blocks_need_gone_stays_gone_when_one_of_them_comes_off(tmp_path: Path) -> None:
    bench = _stitched(tmp_path, kicad=FakeKicad(lambda text: _ground_open(False)))
    bench.router.starts = {"A": (8.0, 12.0), "B": (8.0, 12.2)}
    bench.kicad.judge = lambda text: DrcReport(unconnected_items=(open_link("A"),) if ident("A") in text else ())
    outcome = bench.run()
    assert (_written(outcome), _deleted(outcome)) == (["right"], [("GND", 0, 1)])
    assert _vias(bench.text) == {"b", "away"}


def test_a_run_that_writes_no_block_deletes_nothing(tmp_path: Path) -> None:
    kicad = FakeKicad(
        lambda text: DrcReport(unconnected_items=tuple(open_link(net) for net in "AB" if ident(net) in text))
    )
    bench = _stitched(tmp_path, kicad=kicad)
    outcome = bench.run()
    assert (_written(outcome), _deleted(outcome), bench.untouched) == ([], [], True)
    assert _data(outcome).drc.unconnected == 0, "the DRC told is that of the board that stands"


def test_a_write_the_guard_refuses_names_no_deleted_via(tmp_path: Path) -> None:
    def judge(text: str) -> DrcReport:
        del text
        (tmp_path / "~b.kicad_pcb.lck").write_text(_LOCK, encoding="utf-8")
        return DrcReport()

    outcome = _stitched(tmp_path, kicad=FakeKicad(judge)).run()
    assert (_data(outcome).refused is not None, _deleted(outcome)) == (True, [])


def test_a_group_of_the_users_loses_the_deleted_via_and_stays(tmp_path: Path) -> None:
    bench = _stitched(tmp_path, _group("mine", "a", "away"))
    assert bench.run().answer is Answer.YES
    mine = next(group for group in board_groups(bench.text) if group.name == "mine")
    assert (mine.uuid, mine.members) == (ident("mine"), (ident("away"),))


@pytest.mark.parametrize("cured", [True, False])
def test_a_ground_pad_joined_only_through_a_deleted_via_is_judged_after_the_trial_repair(
    tmp_path: Path, cured: bool
) -> None:
    """R1.3 reaches the pour on the back through one via, which A's track runs over."""
    joined = "(at 10 10.5)"

    def judge(text: str) -> DrcReport:
        return _ground_open(joined not in text and not is_cut_out(text) and not (cured and ident("GND") in text))

    vias = [ground_via(x, y, f"down{x}{y}") for x, y in _DOWN]
    router = FakeRouter(starts={"A": (9.5, 10.5)} | ({"GND": (10.0, 10.5)} if cured else {}))
    bench = _Bench(tmp_path, two_blocks(filled("B.Cu", *_WHOLE), *vias), router=router, kicad=FakeKicad(judge))
    outcome = bench.run("left")
    assert _faults(outcome) == {"left": [] if cured else [FaultKind.GROUND_PAD]}
    assert _ground_left(outcome) == ([("R1.3", "cut_off")] if cured else [])
    assert bench.untouched is not cured


def test_the_trial_of_the_board_as_it_was_keeps_every_ground_via(tmp_path: Path) -> None:
    """R1.3 is cut off before the run and the repair does not join it, so the trial is run on that board too."""
    vias = (ground_via(8.5, 20, "a"), ground_via(33.5, 20, "b"), ground_via(20, 30, "away"))  # off the pour's gap
    bench = _Bench(
        tmp_path,
        two_blocks(_poured(_R1_APART), *vias),
        router=FakeRouter(starts={"A": (8.0, 20.0), "B": (33.0, 20.0)}),
        kicad=_apart_from_the_start(lambda text: ident("A") not in text),
    )
    bench.run()
    trials = [_vias(text) for nets, _, text in bench.router.seen if "LINK" in nets]
    assert trials == [{"away"}, {"a", "b", "away"}]


def test_ground_copper_kicad_renets_only_without_the_blocks_taken_off_holds_the_write_back(tmp_path: Path) -> None:
    track = segment("GND", "r1")

    def fill(text: str) -> str:
        alone = ident("A") in text and ident("B") not in text and ident("LINK") not in text and bench.router.runs[2:]
        return text.replace(track, track.replace('"GND"', '"A"')) if alone and not is_cut_out(text) else text

    kicad = FakeKicad(lambda text: DrcReport(unconnected_items=(open_link("B"),) if ident("B") in text else ()), fill)
    bench = _stitched(tmp_path, track, kicad=kicad)
    outcome = bench.run()
    assert _data(outcome).not_written == ("KiCad puts ground copper on the net of the copper it touches: GND at (1, 1)")
    assert bench.untouched
