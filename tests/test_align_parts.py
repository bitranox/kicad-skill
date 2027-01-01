"""``board align-parts``: what it asks before a search, which placement it writes, and why it wrote none.

The questions, the judge of the placements and the write are the real ones. Stand-ins answer for the engine, for
kicad-cli's look at the start and for the finishing of a placement, each through :class:`AlignSteps`; they note when
they are asked, so a test can say that a refused board never came so far.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, NoReturn, Protocol

import pytest
from cooled_board_fixtures import OUTSIDE, cooled_board
from krt_fixtures import fake_build
from role_fixtures import board, cap, filled, ic, pad, part, track, via, wall
from test_align_search import NO_PAIR, ONE_PAIR, OTHER_PAIR, STAIR, TWO_PAIRS, Engine

from kicad_skill.adapters.input_files import InputError, validated
from kicad_skill.adapters.kicad_cli.runner import ToolError, ToolStoppedError
from kicad_skill.adapters.krt.provision import KrtBuildError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.align_finish import (
    BoardState,
    FinishedBoard,
    FinishFailure,
    FinishReport,
    FinishStep,
    ScrewRing,
    SilkOverlap,
    StartBoard,
    StepDone,
    TrackLook,
)
from kicad_skill.adapters.operations.align_parts import AlignSteps, align_board_parts
from kicad_skill.adapters.operations.align_report import AlignPartsData, AloneReason
from kicad_skill.adapters.operations.align_search import SearchPlan, SeedsFailedError, searched
from kicad_skill.adapters.operations.board_labels import LabelsData
from kicad_skill.adapters.operations.results import Answer, RefusedData, Skipped
from kicad_skill.adapters.operations.routing_inputs import AlignPartsInput, MovesInput, PartMoveInput
from kicad_skill.domain.pcb.edge_gaps import EdgeGap
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove, apply_moves
from kicad_skill.domain.pcb.part_kinds import StandReason
from kicad_skill.domain.pcb.pintypes import with_pin_types
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.redraw_error import RedrawError
from kicad_skill.domain.pcb.roles import PinTypeSource, SupplyKind, SupplyPin, derive_roles
from kicad_skill.domain.pcb.row_judge import Gate, Worth
from kicad_skill.domain.pcb.row_problem import RowProblemError
from kicad_skill.domain.pcb.zones import ZoneShape, insert_items, zone_item
from kicad_skill.domain.routing.kept_widths import StoodWidths
from kicad_skill.domain.routing.krt import DRAW_PATCH

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kicad_skill.adapters.krt.part_rows import RowAnswer
    from kicad_skill.adapters.operations.align_search import (
        NamesLeft,
        RunsSeed,
        SearchResult,
        SearchStart,
    )
    from kicad_skill.adapters.operations.results import Outcome
    from kicad_skill.domain.pcb.roles import GivenRoles
    from kicad_skill.domain.pcb.row_problem import RowProblem

_SETTINGS = KrtSettings()
_LOOK = TrackLook(signal_vias=2, length=40.0, length_back=5.0, angular=0, slanted_branches=0, narrow_gaps=0)
_OVERLAP = SilkOverlap(first="Reference 'R1'", second="Reference 'R2'")
_LOCKED_TRACK = track("OUT", (30, 30), (35, 30)).replace("(width 0.25)", "(width 0.25) (locked yes)")
#: Fills the top of the board, so that moving the stair leaves no larger empty area there.
_TOP = wall("W1", 0, 0, 50, 8)
_UUID_TRACK = track("OUT", (30, 30), (35, 30)).replace('(net "OUT")', '(net "OUT") (uuid "t1")')
_USERS_GROUP = '\t(group "mine" (uuid "g1") (members "t1"))'


_TWO_LAYERS = '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal))'


def two_layers(*items: str) -> str:
    """A board of the given items that says it has two copper layers, as the redraw asks."""
    return board(_TWO_LAYERS, *items)


def finished_board(
    text: str,
    *,
    overlaps: tuple[SilkOverlap, ...] = (),
    skipped: tuple[Skipped, ...] = (),
    edge_gap: EdgeGap | None = None,
) -> FinishedBoard:
    steps = (StepDone(step=FinishStep.ROUTE, answer=Answer.YES, seconds=1.0),)
    report = FinishReport(
        steps=steps, failed=None, skipped=skipped, look_before=None, look=_LOOK, short_rings=(), names=None,
        new_silk_overlaps=overlaps, edge_gap=edge_gap,
    )  # fmt: skip
    return FinishedBoard(text, report)


def failed_board(step: FinishStep, reason: str) -> FinishedBoard:
    steps = (StepDone(step=step, answer=Answer.NO, seconds=1.0),)
    report = FinishReport(
        steps=steps, failed=FinishFailure(step=step, reason=reason), skipped=(), look_before=None, look=None,
        short_rings=(), names=None, new_silk_overlaps=(), edge_gap=None,
    )  # fmt: skip
    return FinishedBoard(None, report)


OWN_TEXT = '\t(gr_text "PWR ON" (at 5 30) (layer "F.SilkS") (uuid "x2"))'
RUN_TEXT = (
    '\t(gr_text "IN" (at 5 30) (layer "F.SilkS") (uuid "x1"))',
    '\t(group "kicad_skill:texts" (uuid "g") (members "x1"))',
)


@dataclass
class Bench:
    """A board in a folder of its own, and stand-ins for the long steps that note what they are asked.

    ``ends`` is called with each placement that is finished and its place in the order, from 0.
    """

    pcb: Path
    says: dict[int, RowAnswer | Exception]
    ends: Callable[[str, int], FinishedBoard] = lambda text, turn: finished_board(text)
    asked: list[str] = field(default_factory=list[str])
    placed: list[str] = field(default_factory=list[str])
    given: GivenRoles | None = None
    rings: tuple[ScrewRing, ...] = ()

    def measure(self, text: str, *, pcb: Path, hot: frozenset[str]) -> StartBoard:
        self.asked.append("measure")
        assert pcb.parent != self.pcb.parent
        assert pcb.read_bytes() == self.pcb.read_bytes(), "what tries the machine later copies this file"
        state = BoardState(0, {}, {}, self.rings, 0.0, {}, None, ())
        return StartBoard(pcb, hot, state, read_board(text), StoodWidths())

    def engine(self, settings: KrtSettings, *, draws: bool) -> RunsSeed:
        self.asked.append(f"engine, draws {draws}")
        return Engine(self.says)

    def finish(self, text: str, *, start: StartBoard, roles: GivenRoles | None, settings: KrtSettings) -> FinishedBoard:
        self.asked.append("finish")
        self.given = roles
        self.placed.append(text)
        return self.ends(text, len(self.placed) - 1)

    def run(self, *, force: bool = False, search: Any = searched, **asked: Any) -> Outcome:
        request = AlignPartsInput.model_validate({"seeds": max(1, len(self.says)), **asked})
        steps = AlignSteps(measure=self.measure, engine=self.engine, search=search, finish=self.finish)
        return align_board_parts(self.pcb, request, settings=_SETTINGS, force=force, steps=steps)

    def told(self, **asked: Any) -> tuple[Outcome, AlignPartsData]:
        outcome = self.run(**asked)
        assert isinstance(outcome.data, AlignPartsData)
        return outcome, outcome.data


class MakeBench(Protocol):
    """The fixture ``bench``: a stair of parts, one calmer placement of it and a finish that goes well, by default."""

    def __call__(
        self,
        text: str = ...,
        says: dict[int, RowAnswer | Exception] | None = None,
        ends: Callable[[str, int], FinishedBoard] = ...,
        name: str = "users",
    ) -> Bench: ...


@pytest.fixture
def bench(tmp_path: Path) -> MakeBench:
    def made(
        text: str = two_layers(*STAIR),
        says: dict[int, RowAnswer | Exception] | None = None,
        ends: Callable[[str, int], FinishedBoard] = lambda text, turn: finished_board(text),
        name: str = "users",
    ) -> Bench:
        folder = tmp_path / name
        folder.mkdir()
        pcb = folder / "b.kicad_pcb"
        pcb.write_text(text, encoding="utf-8", newline="")
        return Bench(pcb, {0: TWO_PAIRS} if says is None else says, ends)

    return made


def _header(reference: str, x: float, y: float) -> str:
    """A pin header, its courtyard 4 x 2 mm."""
    return part(
        reference, x, y, pad("1", 0, 0, reference), fp_id="Connector_PinHeader_2.54mm:PinHeader_1x01_P2.54mm_Vertical"
    )


def _files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _moved(answer: RowAnswer) -> str:
    return apply_moves(two_layers(*STAIR), answer.moves, caps={}).text


def _landed_pad() -> tuple[float, float]:
    """Where a pad of the first part to move comes to lie, clear of every pad as they stand."""
    moved = TWO_PAIRS.moves[0].reference
    (part_,) = [one for one in read_board(_moved(TWO_PAIRS)).footprints if one.reference == moved]
    return part_.pads[0].centre.x, part_.pads[0].centre.y


class TestAWrittenBoard:
    def test_the_best_placement_is_finished_and_written(self, bench: MakeBench) -> None:
        one = bench(says={0: ONE_PAIR, 1: TWO_PAIRS})
        outcome, data = one.told()
        assert outcome.answer is Answer.YES
        assert one.asked == ["measure", "engine, draws True", "finish"]
        assert one.pcb.read_text(encoding="utf-8") == _moved(TWO_PAIRS)
        assert data.before is not None and data.after is not None
        assert (data.before.figure, data.after.figure, data.seed, data.candidates) == (9, 5, 1, 2)
        assert (data.not_written, data.look_after) == ("", _LOOK)
        assert data.write is not None and data.write.written

    def test_the_second_is_written_when_the_first_cannot_be_finished(self, bench: MakeBench) -> None:
        def ends(text: str, turn: int) -> FinishedBoard:
            return failed_board(FinishStep.CHECK, "2 connections stay open") if turn == 0 else finished_board(text)

        one = bench(says={0: ONE_PAIR, 1: TWO_PAIRS}, ends=ends)
        outcome, data = one.told()
        assert outcome.answer is Answer.YES
        assert one.pcb.read_text(encoding="utf-8") == _moved(ONE_PAIR)
        assert data.seed == 0
        assert [(tried.seed, tried.figure, tried.report.failed is None) for tried in data.finished] == [
            (1, 5, False),
            (0, 7, True),
        ]

    def test_its_moves_give_the_same_placement_to_apply_moves(self, bench: MakeBench) -> None:
        one = bench()
        _, data = one.told()
        told = [json.loads(move.model_dump_json()) for move in data.moves]
        read = validated(MovesInput, {"moves": told}, source="the list")
        moves = [
            PartMove(entry.reference, shift=entry.shift, rotate=entry.rotate, caps_along=entry.caps_along)
            for entry in read.moves
            if isinstance(entry, PartMoveInput)
        ]
        assert len(moves) == 2
        assert apply_moves(two_layers(*STAIR), moves, caps={}).text == one.placed[0]

    def test_rows_and_what_stands_alone_are_told_with_the_reason(self, bench: MakeBench) -> None:
        _, data = bench().told(fixed=("R3",))
        assert data.rows == [["R1", "R4"]]
        assert [(one.reference, one.reason) for one in data.standing] == [("R3", StandReason.FIXED)]
        assert [(one.reference, one.reason) for one in data.standing_alone] == []

    def test_a_part_no_row_took_is_told(self, bench: MakeBench) -> None:
        _, data = bench().told()
        assert [(one.reference, one.reason) for one in data.standing_alone] == [("R3", AloneReason.NO_ROW)]

    def test_a_part_of_a_row_is_not_said_to_stand_alone(self, bench: MakeBench) -> None:
        """The figure counts each part in one line; a row that shares a part with another line is a row all the same."""
        shared = replace(TWO_PAIRS, rows=(*TWO_PAIRS.rows, ("R4", "R3")))
        _, data = bench(says={0: shared}).told()
        assert data.rows == [["R1", "R4"], ["R4", "R3"]]
        assert data.standing_alone == []

    def test_a_new_silk_overlap_is_named_and_the_answer_is_yes(self, bench: MakeBench) -> None:
        outcome, data = bench(ends=lambda text, turn: finished_board(text, overlaps=(_OVERLAP,))).told()
        assert outcome.answer is Answer.YES
        assert data.new_silk_overlaps == [_OVERLAP]

    def test_a_finding_that_finishing_mended_is_not_told_as_kept(self, bench: MakeBench, tmp_path: Path) -> None:
        """Q1's tab has no thermal via on the start; the finishing lays one."""
        tab = part("Q1", 40, 12, pad("1", -4, 0, "IN"), pad("2", 2, 0, "GND", w=5, h=5))
        rail = tuple(filled(layer, (0, 0, 50, 40)) for layer in ("F.Cu", "B.Cu"))
        laid = via(42, 12, "GND")
        roles = tmp_path / "roles.toml"
        roles.write_text('heat_sources = ["Q1"]\n', encoding="utf-8")

        def as_placed(text: str, turn: int) -> FinishedBoard:
            return finished_board(text)

        def with_the_via(text: str, turn: int) -> FinishedBoard:
            return finished_board(insert_items(text, [f"{laid}\n"]))

        rules = [
            [
                one.rule
                for one in bench(two_layers(*STAIR, tab, *rail), ends=ends, name=name)
                .told(roles=str(roles))[1]
                .kept_findings
            ]
            for name, ends in (("bare", as_placed), ("laid", with_the_via))
        ]
        assert ["thermal-vias" in found for found in rules] == [True, False]

    def test_the_old_routing_is_gone_and_told_net_by_net(self, bench: MakeBench) -> None:
        one = bench(two_layers(*STAIR, track("OUT", (30, 30), (35, 30)), via(35, 30, "OUT")))
        _, data = one.told()
        assert "(segment" not in one.placed[0]
        assert "(via" not in one.placed[0]
        assert [(taken.net, taken.tracks, taken.vias) for taken in data.taken_off] == [("OUT", 1, 1)]

    @pytest.mark.parametrize("place_only", [False, True])
    def test_a_free_ground_via_a_moved_part_came_to_lie_on_is_told_too(
        self, bench: MakeBench, place_only: bool
    ) -> None:
        """Ground is poured on the back alone, so nobody lays its vias again: those out of the way stay."""
        x, y = _landed_pad()
        vias = (via(x, y, "GND"), via(46, 36, "GND"))
        routed = (track("OUT", (30, 34), (35, 34)), filled("B.Cu", (0, 0, 50, 40)), *vias)
        one = bench(two_layers(*STAIR, *routed))
        _, data = one.told(place_only=place_only)
        assert [(gone.net, gone.tracks, gone.vias) for gone in data.taken_off] == [("GND", 0, 1), ("OUT", 1, 0)]
        left = read_board(one.pcb.read_text(encoding="utf-8")).vias
        assert [(at.position.x, at.position.y) for at in left] == [(46, 36)]

    def test_missing_plug_room_is_told_apart_by_whether_a_part_can_go(self, bench: MakeBench) -> None:
        plugs = (_header("J1", 42, 25), _header("J2", 10, 34), _header("J3", 15, 34))
        _, data = bench(two_layers(*STAIR, *plugs, _TOP)).told(fixed=("J2", "J3", "W1"))
        told = {"wanted": 1.5, "family": "pin header, one row; jumper", "missing": 0.5}
        assert [pair.model_dump() for pair in data.plug_room] == [{"first": "J1", "second": "R5", "plug": "J1"} | told]
        assert [pair.model_dump() for pair in data.plug_room_standing] == [
            {"first": "J2", "second": "J3", "plug": "J2"} | told
        ]
        assert data.plug_room_asked is None

    def test_one_room_for_every_plug_is_told_with_what_it_lacks(self, bench: MakeBench) -> None:
        plugs = (_header("J1", 42, 25), _header("J2", 10, 34), _header("J3", 15, 34))
        _, data = bench(two_layers(*STAIR, *plugs, _TOP)).told(fixed=("J2", "J3", "W1"), plug_room=1.25)
        assert data.plug_room_asked == 1.25
        assert [(pair.missing, pair.wanted) for pair in data.plug_room] == [(0.25, 1.25)]

    def test_a_small_capacitor_stands_alone_because_of_its_pin(self, bench: MakeBench) -> None:
        parts = (ic("U1", 20, 34), cap("C1", 13, 32, "100n"))
        _, data = bench(two_layers(*STAIR, *parts, _TOP)).told(fixed=("W1",))
        assert AloneReason.AT_ITS_PIN in [one.reason for one in data.standing_alone if one.reference == "C1"]

    def test_a_via_in_a_group_of_the_users_goes_with_the_rest(self, bench: MakeBench) -> None:
        grouped = via(30, 30, "OUT").replace('(net "OUT")', '(net "OUT") (uuid "t1")')
        one = bench(two_layers(*STAIR, grouped, _USERS_GROUP))
        outcome, data = one.told()
        assert outcome.answer is Answer.YES
        assert '"t1"' not in one.pcb.read_text(encoding="utf-8")
        assert [(taken.net, taken.vias) for taken in data.taken_off] == [("OUT", 1)]

    def test_a_bulk_capacitor_that_went_further_from_its_pin_is_told(self, bench: MakeBench) -> None:
        parts = (ic("U1", 20, 34), cap("C2", 10, 34, "47u"))
        away = replace(TWO_PAIRS, moves=(*TWO_PAIRS.moves, PartMove("C2", shift=(-0.5, 0), caps_along=False)))
        _, data = bench(two_layers(*STAIR, *parts, _TOP), says={0: away}).told(fixed=("W1",))
        assert data.bulk_growth == {"C2": 0.5}

    def test_the_names_left_are_those_the_finishing_left(self, bench: MakeBench) -> None:
        """The search foresees them; the board that is written has those that found no place in the end."""
        labels = LabelsData(
            board="b.kicad_pcb", placed=4, total=5, unchanged=["R3"], across=[], not_read=[], nearer_other=[],
            not_written="", write=None, seconds=0.0,
        )  # fmt: skip

        def ends(text: str, turn: int) -> FinishedBoard:
            done = finished_board(text)
            return replace(done, report=done.report.model_copy(update={"names": labels}))

        foreseen = bench(name="placed").told(place_only=True)[1]
        done = bench(ends=ends).told()[1]
        assert foreseen.after is not None and done.after is not None
        assert (foreseen.after.names_left, done.after.names_left) == ([], ["R3"])

    def test_what_a_step_skipped_is_passed_on(self, bench: MakeBench) -> None:
        told = Skipped(what="ground vias", reason="poured on one side only")
        outcome = bench(ends=lambda text, turn: finished_board(text, skipped=(told,))).run()
        assert told in outcome.skipped

    def test_no_name_of_the_temporary_folder_reaches_the_user(self, bench: MakeBench) -> None:
        assert "kicad_skill_align_" not in str(bench().run().envelope())

    def test_a_gap_in_the_row_along_the_edge_keeps_nothing_from_being_written(self, bench: MakeBench) -> None:
        gap = EdgeGap(before=2.5, after=12.5, start=(5, 1), end=(17.5, 1))
        outcome, data = bench(ends=lambda text, turn: finished_board(text, edge_gap=gap)).told()
        assert outcome.answer is Answer.YES
        told = {"before": 2.5, "after": 12.5, "start": [5.0, 1.0], "end": [17.5, 1.0]}
        assert data.model_dump(mode="json")["edge_gap"] == told


class TestPlacingAlone:
    def test_the_first_placement_is_written_as_placed_and_nothing_is_routed(self, bench: MakeBench) -> None:
        one = bench(two_layers(*STAIR, track("OUT", (30, 30), (35, 30))))
        outcome, data = one.told(place_only=True)
        assert outcome.answer is Answer.YES
        assert one.asked == ["engine, draws False"]
        assert one.pcb.read_text(encoding="utf-8").replace("\n", "") == _moved(TWO_PAIRS).replace("\n", "")
        assert [(taken.net, taken.tracks) for taken in data.taken_off] == [("OUT", 1)]
        assert data.finished == []

    def test_what_was_not_asked_is_told_and_is_no_empty_list(self, bench: MakeBench) -> None:
        outcome, data = bench().told(place_only=True)
        assert data.new_silk_overlaps is None
        assert {"silk overlaps", "pours"} <= {one.what for one in outcome.skipped}

    def test_a_board_the_redraw_does_not_take_can_still_be_placed(self, bench: MakeBench) -> None:
        off = part("R9", 25, 38.5, pad("1", 0, 2.2, "OUT"))
        assert bench(two_layers(*STAIR, off)).run(place_only=True).answer is Answer.YES

    def test_printed_texts_are_mentioned(self, bench: MakeBench) -> None:
        _, data = bench(two_layers(*STAIR, *RUN_TEXT)).told(place_only=True)
        assert "place-texts" in data.texts_note

    def test_a_text_of_the_board_itself_is_mentioned(self, bench: MakeBench) -> None:
        _, data = bench(two_layers(*STAIR, OWN_TEXT)).told(place_only=True)
        assert '1 printed text(s) of its own ("PWR ON")' in data.texts_note


class TestNothingWritten:
    def test_no_placement_is_calmer(self, bench: MakeBench) -> None:
        one = bench(says={0: NO_PAIR})
        before = _files(one.pcb.parent)
        outcome, data = one.told()
        assert (outcome.answer, "finish" in one.asked) == (Answer.NO, False)
        assert "already as calm" in data.not_written
        assert "figure is 9" in data.not_written
        assert "nothing was routed" in data.not_written.lower()
        assert "route all" in data.not_written
        assert [miss.gate for miss in data.seeds[0].missed] == [Gate.CALMER]
        assert _files(one.pcb.parent) == before

    def test_a_routed_board_is_not_told_to_be_routed(self, bench: MakeBench) -> None:
        _, data = bench(two_layers(*STAIR, track("OUT", (30, 30), (35, 30))), says={0: NO_PAIR}).told()
        assert "already as calm" in data.not_written
        assert "route all" not in data.not_written

    def test_calmer_ones_that_miss_a_condition_are_told_with_what_the_best_missed(self, bench: MakeBench) -> None:
        illegal = type(TWO_PAIRS)(False, 2.5, TWO_PAIRS.moves, TWO_PAIRS.rows)
        _, data = bench(says={0: NO_PAIR, 1: illegal}).told()
        assert "1 of 2 placements are calmer" in data.not_written
        assert f"seed 1, figure 5: {Gate.LEGAL.value}" in data.not_written
        assert "already as calm" not in data.not_written

    def test_none_could_be_finished(self, bench: MakeBench) -> None:
        def ends(text: str, turn: int) -> FinishedBoard:
            return failed_board(FinishStep.REDRAW, f"net N{turn} has no way")

        one = bench(says={0: ONE_PAIR, 1: TWO_PAIRS, 2: OTHER_PAIR}, ends=ends)
        before = _files(one.pcb.parent)
        outcome, data = one.told(finish_at_most=2)
        assert outcome.answer is Answer.NO
        assert one.asked.count("finish") == 2
        assert "none of the 2 placements tried could be finished" in data.not_written
        assert "seed 1 ended at redraw tracks: net N0 has no way" in data.not_written
        assert "seed 0 ended at redraw tracks: net N1 has no way" in data.not_written
        assert "1 more passed" in data.not_written
        assert (data.seed, [move.reference for move in data.moves]) == (1, ["R1", "R4"])
        assert (data.taken_off, data.write) == ([], None)
        assert _files(one.pcb.parent) == before

    def test_texts_on_a_board_that_was_not_written_still_stand_right(self, bench: MakeBench) -> None:
        words = two_layers(*STAIR, OWN_TEXT, *RUN_TEXT)
        unfinished = bench(words, ends=lambda text, turn: failed_board(FinishStep.REDRAW, "no"))
        assert unfinished.told()[1].texts_note == ""

    def test_nor_are_they_told_of_when_the_board_changed_during_the_run(self, bench: MakeBench) -> None:
        def ends(text: str, turn: int) -> FinishedBoard:
            one.pcb.write_text(two_layers(*STAIR) + "\n", encoding="utf-8")
            return finished_board(text)

        one = bench(two_layers(*STAIR, OWN_TEXT, *RUN_TEXT), ends=ends)
        assert one.told(force=True)[1].texts_note == ""

    def test_a_print_that_breaks_a_rule_ends_each_before_its_routing(self, bench: MakeBench) -> None:
        """Nobody placed the names or looked for silk overlaps then: neither is told as an empty list."""
        why = 'text "K" of D6 and pad 1 of R6 (silk_over_copper); no later step moves it. Move the text or drawing'
        outcome, data = bench(ends=lambda text, turn: failed_board(FinishStep.PRINT, why)).told()
        assert outcome.answer is Answer.NO
        assert f"seed 0 ended at silk print: {why}" in data.not_written
        assert (data.look_after, data.new_silk_overlaps, data.write) == (None, None, None)
        assert data.after is not None and data.after.names_left == []

    def test_a_board_changed_during_the_run_is_kept_even_with_force(self, bench: MakeBench) -> None:
        def ends(text: str, turn: int) -> FinishedBoard:
            one.pcb.write_text(two_layers(*STAIR) + "\n", encoding="utf-8")
            return finished_board(text)

        one = bench(ends=ends)
        outcome, data = one.told(force=True)
        assert outcome.answer is Answer.NO
        assert "changed" in data.not_written
        assert one.pcb.read_text(encoding="utf-8") == two_layers(*STAIR) + "\n"

    @pytest.mark.parametrize("change", ["written over", "made", "deleted"])
    def test_a_project_or_rules_file_changed_during_the_run_keeps_the_board(
        self, bench: MakeBench, change: str
    ) -> None:
        def ends(text: str, turn: int) -> FinishedBoard:
            if change == "deleted":
                rules.unlink()
            else:
                rules.write_text("(version 1)\n(rule a)", encoding="utf-8")
            return finished_board(text)

        one = bench(ends=ends)
        rules = one.pcb.with_suffix(".kicad_dru")
        if change != "made":
            rules.write_text("(version 1)", encoding="utf-8")
        outcome, data = one.told(force=True)
        assert (outcome.answer, data.write) == (Answer.NO, None)
        assert "b.kicad_dru changed during the run" in data.not_written
        assert one.pcb.read_text(encoding="utf-8") == two_layers(*STAIR)

    def test_a_board_kicad_holds_open_is_refused_before_anything(self, bench: MakeBench) -> None:
        one = bench()
        (one.pcb.parent / "~b.kicad_pcb.lck").write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
        outcome = one.run(force=True, roles="missing.toml")
        assert (outcome.answer, one.asked) == (Answer.NO, [])
        assert isinstance(outcome.data, RefusedData)


#: Eleven resistors down a longer stair, figure 21: a pair more in line is 2 less, which is not a tenth.
LONG_STAIR = tuple(
    part(f"R{n}", 3 + 4.3 * k, 3 + 3.2 * k, pad("1", -1, 0, f"N{n}"), pad("2", 1, 0, "OUT"), fp_id="Lib:R", value="10k")
    for k, n in enumerate(range(1, 12))
)


def _in_line(*references: str) -> RowAnswer:
    moves = tuple(PartMove(reference, shift=(0, 3.2), caps_along=False) for reference in references)
    return replace(TWO_PAIRS, moves=moves, rows=(references,))


LITTLE, ENOUGH = _in_line("R1"), _in_line("R1", "R10")


class TestAlreadyCalmEnough:
    """A figure less than a tenth lower is not worth moving the parts of a board and routing it anew."""

    @pytest.mark.parametrize("found", [LITTLE, NO_PAIR], ids=["a-little-calmer", "no-calmer"])
    def test_a_row_the_user_asked_for_is_told_as_not_made(self, bench: MakeBench, found: RowAnswer) -> None:
        board = two_layers(*(LONG_STAIR if found is LITTLE else STAIR))
        _, free = bench(board, says={0: found}, name="free").told()
        _, data = bench(board, says={0: found}).told(rows=(("R1", "R2"), ("R3", "R4")))
        start = "the rows asked for (R1,R2; R3,R4) were not made, the gain is too small: the board is already as calm"
        assert data.not_written.startswith(start)
        assert data.not_written.endswith(free.not_written)
        assert "asked for" not in free.not_written

    def test_a_ring_that_cannot_be_laid_again_ends_the_run_before_the_search(self, bench: MakeBench) -> None:
        one = bench()
        one.rings = (ScrewRing("H1", "part-H1", "", 12, net="MASSE"),)
        before = _files(one.pcb.parent)
        outcome, data = one.told()
        assert (outcome.answer, one.asked) == (Answer.NO, ["measure"])
        assert data.not_written.startswith("the screw ring of H1 lies on MASSE, which is not known as a ground")
        assert _files(one.pcb.parent) == before
        assert one.told(place_only=True)[0].answer is Answer.YES, "it routes nothing, so it loses no ring unasked"

    @pytest.mark.parametrize("place_only", [False, True])
    def test_a_little_calmer_is_told_and_neither_finished_nor_written(self, bench: MakeBench, place_only: bool) -> None:
        one = bench(two_layers(*LONG_STAIR), says={0: LITTLE})
        before = _files(one.pcb.parent)
        outcome, data = one.told(place_only=place_only, force=True)
        assert (outcome.answer, "finish" in one.asked) == (Answer.NO, False)
        assert "already as calm" in data.not_written
        assert "its figure is 21" in data.not_written
        assert "that of the best placement found 19 (seed 0)" in data.not_written
        assert "at least 10 % lower" in data.not_written
        assert "plug" not in data.not_written
        assert data.not_written.endswith("Nothing was routed: route all routes the board as it stands")
        assert data.before is not None and data.after is not None
        assert (data.before.figure, data.after.figure, data.seed, data.worth, data.write) == (21, 19, 0, None, None)
        assert _files(one.pcb.parent) == before

    def test_a_tenth_calmer_is_written_and_says_so(self, bench: MakeBench) -> None:
        outcome, data = bench(two_layers(*LONG_STAIR), says={0: LITTLE, 1: ENOUGH}).told()
        assert outcome.answer is Answer.YES
        assert data.after is not None
        assert (data.seed, data.after.figure, data.worth) == (1, 17, Worth.CALMER)

    def test_one_that_is_not_worth_it_does_not_stand_in_for_one_that_could_not_be_finished(
        self, bench: MakeBench
    ) -> None:
        one = bench(
            two_layers(*LONG_STAIR),
            says={0: LITTLE, 1: ENOUGH},
            ends=lambda text, turn: failed_board(FinishStep.CHECK, "1 link stays open"),
        )
        outcome, data = one.told()
        assert (outcome.answer, one.asked.count("finish")) == (Answer.NO, 1)
        assert "none of the 1 placements tried could be finished" in data.not_written
        assert "finish-at-most" not in data.not_written

    def test_a_calmer_one_that_leaves_more_names_does_not_take_the_place_of_the_best(self, bench: MakeBench) -> None:
        """The rank puts names before the figure, so the best is a little calmer, and that alone is asked."""
        one = bench(two_layers(*LONG_STAIR), says={0: LITTLE, 1: ENOUGH})
        placed = apply_moves(two_layers(*LONG_STAIR), ENOUGH.moves, caps={}).text

        def one_left(text: str) -> tuple[str, ...]:
            return ("R4",) if text == placed else ()

        def search(
            problem: RowProblem, start: SearchStart, plan: SearchPlan, *, run: RunsSeed, names: NamesLeft
        ) -> SearchResult:
            return searched(problem, start, plan, run=run, names=one_left)

        outcome, data = one.told(search=search)
        assert (outcome.answer, "finish" in one.asked) == (Answer.NO, False)
        assert "that of the best placement found 19 (seed 0)" in data.not_written
        assert "seed 1, figure 17" in data.not_written

    def test_plug_room_the_board_lacked_is_worth_it_without_a_calmer_figure(self, bench: MakeBench) -> None:
        beside = part("R12", 10, 32.5, pad("1", 0, 0, "OUT"), fp_id="Lib:R")
        away = replace(TWO_PAIRS, moves=(PartMove("R12", shift=(0, 1.5), caps_along=False),), rows=())
        outcome, data = bench(two_layers(*LONG_STAIR, _header("J1", 10, 30), beside), says={0: away}).told()
        assert outcome.answer is Answer.YES, data.not_written
        assert data.before is not None and data.after is not None
        assert data.before.figure == data.after.figure
        assert (data.before.plug_room_missing, data.after.plug_room_missing) == (1.0, 0.0)
        assert data.worth is Worth.PLUG_ROOM

    def test_plug_room_still_missing_is_told_as_the_other_way(self, bench: MakeBench) -> None:
        beside = part("R12", 10, 32.5, pad("1", 0, 0, "OUT"), fp_id="Lib:R")
        nearly = replace(TWO_PAIRS, moves=(PartMove("R12", shift=(0, 0.5), caps_along=False),), rows=())
        outcome, data = bench(two_layers(*LONG_STAIR, _header("J1", 10, 30), beside), says={0: nearly}).told()
        assert outcome.answer is Answer.NO
        assert "or when plugs get the room the board lacks: 1 mm is missing, and 0.5 mm still would be" in (
            data.not_written
        )


class TestWhatCannotMove:
    def test_all_parts_locked_names_the_way_out(self, bench: MakeBench) -> None:
        one = bench(two_layers(*(item.replace('(layer "F.Cu")', '(locked yes) (layer "F.Cu")', 1) for item in STAIR)))
        outcome, data = one.told()
        assert (outcome.answer, one.asked) == (Answer.NO, [])
        assert "no part can move" in data.not_written
        assert "5 of them are locked: unlock" in data.not_written
        assert {part.reason for part in data.standing} == {StandReason.LOCKED}

    def test_one_part_alone_makes_no_row(self, bench: MakeBench) -> None:
        one = bench()
        outcome, data = one.told(fixed=("R1", "R2", "R3", "R4"))
        assert (outcome.answer, one.asked) == (Answer.NO, [])
        assert "only R5 can move" in data.not_written
        assert "locked" not in data.not_written

    def test_two_parts_are_enough(self, bench: MakeBench) -> None:
        assert bench().told(fixed=("R2", "R3", "R5"))[0].answer is Answer.YES


_BLOCK = STAIR[0].replace('(layer "F.Cu")', '(layer "F.Cu") (uuid "f1")', 1)
_BLOCK_GROUP = '\t(group "block:mcu" (uuid "g2") (members "f1"))'
_OFF_BOARD = part("R9", 25, 38.5, pad("1", 0, 2.2, "OUT"))
_ROUND = '\t(gr_circle (center 25 20) (end 45 20) (layer "Edge.Cuts"))'
_INNER = '\t(layers (0 "F.Cu" signal) (1 "In1.Cu" signal) (2 "In2.Cu" signal) (31 "B.Cu" signal))'


class TestRefusedBeforeTheSearch:
    @pytest.mark.parametrize(
        ("items", "asked", "error", "words"),
        [
            ((*STAIR, _BLOCK_GROUP.replace("f1", "gone")), {}, InputError, "block"),
            ((_BLOCK, *STAIR[1:], _BLOCK_GROUP), {}, InputError, "align-parts moves the parts.*route-blocks --remove"),
            ((*STAIR, _LOCKED_TRACK), {}, InputError, "unlock the tracks and vias of OUT in KiCad"),
            ((*STAIR, _UUID_TRACK, _USERS_GROUP), {}, InputError, "take the tracks of OUT out of their KiCad group"),
            (STAIR, {"fixed": ("R99",)}, ValueError, "R99"),
            (STAIR, {"rows": (("R1", "R99"),)}, RowProblemError, "R99"),
            ((*STAIR, STAIR[0]), {}, RowProblemError, "more than one part is called R1"),
            ((*STAIR, _OFF_BOARD), {}, RedrawError, "R9.1 of net OUT lies off the board"),
            ((_INNER, *STAIR), {}, RedrawError, "copper layers"),
        ],
        ids=[
            "broken group",
            "routed block",
            "locked track",
            "grouped track",
            "unknown fixed",
            "unknown in a row",
            "shared reference",
            "pad off the board",
            "four layers",
        ],
    )
    def test_with_the_reason_and_no_long_step(
        self, bench: MakeBench, items: tuple[str, ...], asked: dict[str, Any],
        error: type[Exception], words: str,
    ) -> None:  # fmt: skip
        one = bench(board(*items) if _INNER in items else two_layers(*items))
        before = _files(one.pcb.parent)
        with pytest.raises(error, match=words):
            one.run(**asked)
        assert one.asked == []
        assert _files(one.pcb.parent) == before

    def test_a_round_board(self, bench: MakeBench) -> None:
        one = bench(re.sub(r"\t\(gr_rect[^\n]*", _ROUND, two_layers(*STAIR)))
        with pytest.raises(RowProblemError, match="% of the box round the board's outline"):
            one.run()
        assert one.asked == []

    def test_a_board_without_an_outline(self, bench: MakeBench) -> None:
        one = bench(re.sub(r"\t\(gr_rect[^\n]*", "", two_layers(*STAIR)))
        with pytest.raises(ValueError, match="outline"):
            one.run()
        assert one.asked == []

    def test_more_parts_than_one_list_of_moves_holds(self, bench: MakeBench) -> None:
        many = (part(f"R{n}", 2 + n % 47, 1 + n // 47, pad("1", 0, 0, "A"), fp_id="Lib:R") for n in range(257))
        one = bench(two_layers(*many))
        with pytest.raises(RowProblemError, match="257 parts would move; one list of moves holds at most 256"):
            one.run()
        assert one.asked == []

    def test_a_roles_file_that_names_a_part_the_board_has_not(self, bench: MakeBench, tmp_path: Path) -> None:
        roles = tmp_path / "roles.toml"
        roles.write_text('heat_sources = ["U77"]\n', encoding="utf-8")
        one = bench()
        with pytest.raises(ValueError, match="U77"):
            one.run(roles=str(roles))
        assert one.asked == []

    def test_locked_ground_vias_and_the_vias_of_a_hot_part_may_stay(self, bench: MakeBench) -> None:
        ground = OUTSIDE.replace('(uuid "stitch")', '(locked yes) (uuid "stitch")')
        text = _layered(cooled_board()).replace(OUTSIDE, ground)
        assert ground in text
        one = bench(text)
        outcome, data = one.told()
        assert (outcome.answer, one.asked) == (Answer.NO, [])
        assert "only R1 can move" in data.not_written
        assert ("Q1", StandReason.HOT) in [(part.reference, part.reason) for part in data.standing]

    def test_the_cheapest_question_comes_first(self, bench: MakeBench, tmp_path: Path) -> None:
        """One board with every fault: each is told in its turn, once the ones before it are mended."""
        one = bench(board(_INNER, _BLOCK, *STAIR[1:], _BLOCK_GROUP, _LOCKED_TRACK))
        lock = one.pcb.parent / "~b.kicad_pcb.lck"
        lock.write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
        asked: dict[str, Any] = {"roles": str(tmp_path / "missing.toml"), "fixed": ("R99",)}
        assert isinstance(one.run(**asked).data, RefusedData)
        lock.unlink()
        mended: list[tuple[str, Callable[[], object]]] = [
            ("missing.toml", lambda: asked.pop("roles")),
            ("routed blocks mcu", partial(_without, one.pcb, _BLOCK_GROUP)),
            ("unlock", partial(_without, one.pcb, _LOCKED_TRACK)),
            ("R99", lambda: asked.pop("fixed")),
            ("copper layers", partial(_without, one.pcb, _INNER, _TWO_LAYERS)),
        ]
        for words, mend in mended:
            with pytest.raises((InputError, ValueError), match=words):
                one.run(**asked)
            assert one.asked == []
            mend()
        assert one.run(**asked).answer is Answer.YES


def _layered(text: str) -> str:
    """``text`` with its two copper layers named."""
    head, rest = text.split("\n", 1)
    return f"{head}\n{_TWO_LAYERS}\n{rest}"


def _without(pcb: Path, item: str, instead: str = "") -> None:
    text = pcb.read_text(encoding="utf-8")
    assert text.count(item) == 1
    pcb.write_text(text.replace(item, instead), encoding="utf-8")


class TestErrors:
    def test_every_seed_failed(self, bench: MakeBench) -> None:
        one = bench(says={0: ToolError("the engine died"), 1: ToolError("the engine died")})
        with pytest.raises(SeedsFailedError):
            one.run()
        assert one.pcb.read_text(encoding="utf-8") == two_layers(*STAIR)

    def test_a_fault_of_the_machine_in_the_finish_is_an_error_and_no_other_placement_is_tried(
        self, bench: MakeBench
    ) -> None:
        def ends(text: str, turn: int) -> FinishedBoard:
            raise ToolStoppedError("stopped")

        one = bench(says={0: ONE_PAIR, 1: TWO_PAIRS}, ends=ends)
        with pytest.raises(ToolStoppedError):
            one.run()
        assert one.asked.count("finish") == 1
        assert one.pcb.read_text(encoding="utf-8") == two_layers(*STAIR)

    @pytest.mark.os_posix  # fake_build is a POSIX build
    def test_a_router_built_without_the_rows_is_refused_with_the_reason(self, bench: MakeBench, tmp_path: Path) -> None:
        settings = fake_build(tmp_path / "krt", left_out="hunk 2 does not fit")
        one = bench()
        searches: list[RowProblem] = []

        def search(
            problem: RowProblem, start: SearchStart, plan: SearchPlan, *, run: RunsSeed, names: NamesLeft
        ) -> SearchResult:
            searches.append(problem)
            return searched(problem, start, plan, run=Engine(one.says), names=names)

        request, steps = AlignPartsInput(seeds=1, place_only=True), AlignSteps(search=search)
        with pytest.raises(KrtBuildError, match=r"cannot put a board's parts into rows: .*hunk 2 does not fit"):
            align_board_parts(one.pcb, request, settings=settings, steps=steps)
        assert searches == []
        assert one.pcb.read_text(encoding="utf-8") == two_layers(*STAIR)

    @pytest.mark.os_posix  # fake_build is a POSIX build
    @pytest.mark.parametrize("place_only", [False, True])
    def test_a_router_that_cannot_draw_can_still_place(
        self, bench: MakeBench, tmp_path: Path, place_only: bool
    ) -> None:
        settings = fake_build(tmp_path / "krt", left_out="hunk 2 does not fit")
        (manifest,) = (tmp_path / "krt").glob("*/manifest.json")
        held = json.loads(manifest.read_text(encoding="utf-8"))
        held["left_out"] = [left for left in held["left_out"] if left["patch"]["name"] == DRAW_PATCH]
        assert len(held["left_out"]) == 1
        manifest.write_text(json.dumps(held), encoding="utf-8")
        one = bench()

        def search(
            problem: RowProblem, start: SearchStart, plan: SearchPlan, *, run: RunsSeed, names: NamesLeft
        ) -> SearchResult:
            return searched(problem, start, plan, run=Engine(one.says), names=names)

        steps = AlignSteps(measure=one.measure, search=search, finish=one.finish)
        request = AlignPartsInput(seeds=1, place_only=place_only)
        if place_only:
            assert align_board_parts(one.pcb, request, settings=settings, steps=steps).answer is Answer.YES
            return
        with pytest.raises(KrtBuildError, match=r"cannot draw .* anew: .*hunk 2 does not fit.*--place-only draws none"):
            align_board_parts(one.pcb, request, settings=settings, steps=steps)
        assert one.asked == ["measure"]


class TestWhatReachesTheLongSteps:
    def test_every_number_reaches_the_search(self, bench: MakeBench) -> None:
        one, plans, rooms = bench(), list[SearchPlan](), list[float | None]()

        def search(
            problem: RowProblem, start: SearchStart, plan: SearchPlan, *, run: RunsSeed, names: NamesLeft
        ) -> SearchResult:
            plans.append(plan)
            rooms.append(problem.plug_room)
            return searched(problem, start, replace(plan, seeds=(0,), jobs=1), run=run, names=names)

        steps = AlignSteps(measure=one.measure, engine=one.engine, search=search, finish=one.finish)
        asked = {"seeds": 3, "jobs": 1, "plug_room": 0.25, "row_gap": 0.75, "keep_start": 2.5}
        align_board_parts(one.pcb, AlignPartsInput.model_validate(asked), settings=_SETTINGS, steps=steps)
        align_board_parts(one.pcb, AlignPartsInput(), settings=_SETTINGS, steps=steps, force=True)
        search_of = [(room, plan.search.row_gap, plan.search.start) for room, plan in zip(rooms, plans, strict=True)]
        assert search_of == [(0.25, 0.75, 2.5), (None, 0.5, 0.6)]
        assert [(plan.seeds, plan.jobs) for plan in plans] == [
            ((0, 1, 2), 1),
            (tuple(range(12)), AlignPartsInput().jobs),
        ]

    def test_the_roles_reach_the_finishing(self, bench: MakeBench, tmp_path: Path) -> None:
        roles = tmp_path / "roles.toml"
        roles.write_text('heat_sources = ["R5"]\n', encoding="utf-8")
        one = bench()
        one.run(roles=str(roles))
        assert one.given is not None
        assert set(one.given.heat_sources) == {"R5"}

    @pytest.mark.parametrize("board_says", [False, True], ids=["the netlist alone", "the board as well"])
    def test_the_supply_pins_of_the_netlist_reach_the_router_on_the_board(
        self, bench: MakeBench, tmp_path: Path, board_says: bool
    ) -> None:
        """OUT has no name of a supply net and R5 is no IC, so nothing but the netlist tells that it feeds R5."""
        netlist = tmp_path / "b.net"
        netlist.write_text(
            '(export (version "E") (components (comp (ref "R5") (value "x"))) (nets (net (code "1") (name "OUT")'
            ' (node (ref "R5") (pin "1") (pintype "power_in")))))',
            encoding="utf-8",
        )
        text = two_layers(*STAIR)
        if board_says:
            text = with_pin_types(text, [SupplyPin("R5", "1", "", SupplyKind.OUTPUT, PinTypeSource.PAD)])
        one = bench(text)
        outcome = one.run(netlist=str(netlist))
        assert outcome.answer is Answer.YES
        pins = derive_roles(read_board(one.placed[0])).supply_pins
        kind = SupplyKind.OUTPUT if board_says else SupplyKind.INPUT
        assert [(pin.name, pin.kind, pin.source) for pin in pins] == [("R5.1", kind, PinTypeSource.PAD)]

    def test_a_supply_pin_guessed_from_the_name_of_its_net_is_not_written_onto_the_board(
        self, bench: MakeBench
    ) -> None:
        """The router guesses the same from the name, and a guess on the pad would read as the schematic's word."""
        one = bench(two_layers(*STAIR, ic("U9", 40, 35, typed=False)))
        one.run()
        (pin,) = derive_roles(read_board(one.placed[0])).supply_pins
        assert (pin.name, pin.source) == ("U9.8", PinTypeSource.NET_NAME)


class TestAnInterrupt:
    @pytest.mark.parametrize("step", ["measure", "engine", "search", "finish"])
    def test_in_any_long_step_leaves_the_folder_as_it_was_and_no_copy(self, bench: MakeBench, step: str) -> None:
        one = bench()
        before = _files(one.pcb.parent)
        copies: list[Path] = []

        def measure(text: str, *, pcb: Path, hot: frozenset[str]) -> StartBoard:
            copies.append(pcb.parent)
            assert pcb.parent.is_dir()
            return one.measure(text, pcb=pcb, hot=hot)

        def stop(*args: object, **asked: object) -> NoReturn:
            raise KeyboardInterrupt

        steps = replace(AlignSteps(measure=measure, engine=one.engine, finish=one.finish), **{step: stop})
        with pytest.raises(KeyboardInterrupt):
            align_board_parts(one.pcb, AlignPartsInput(seeds=1), settings=_SETTINGS, steps=steps)
        assert _files(one.pcb.parent) == before
        assert [copy.exists() for copy in copies] == ([] if step == "measure" else [False])


class TestWhatIsNotKnown:
    def test_without_a_roles_file(self, bench: MakeBench) -> None:
        told = {one.what: one.reason for one in bench().run().skipped}
        assert "--roles" in told["precision parts and the power entry order"]
        assert "no cooling copper" in told["hot parts"]

    def test_cooling_copper_tells_the_hot_parts(self, bench: MakeBench) -> None:
        told = {one.what for one in bench(_layered(cooled_board())).run().skipped}
        assert "precision parts and the power entry order" in told
        assert "hot parts" not in told

    def test_with_a_roles_file_nothing_is_missing(self, bench: MakeBench, tmp_path: Path) -> None:
        roles = tmp_path / "roles.toml"
        roles.write_text("", encoding="utf-8")
        assert bench().run(roles=str(roles)).skipped == ()

    def test_a_hole_in_a_pour_is_told_although_nothing_can_move(self, bench: MakeBench) -> None:
        shape = ZoneShape(Box(0, 0, 50, 40).polygon(), (Box(10, 25, 20, 35).polygon(),))
        zone = zone_item("GND", "F.Cu", shape, name="pour GND")
        one = bench(two_layers(*STAIR, zone))
        told = [skip for skip in one.run(fixed=("R1", "R2", "R3", "R4", "R5")).skipped if "hole" in skip.what]
        assert [skip.what for skip in told] == ["a hole in the pour of GND on F.Cu"]
        assert "from (10, 25) to (20, 35), 100 mm2" in told[0].reason


class TestAPartOverTheEdge:
    """It may be meant so or be a mistake, so it stays, and the answer says so and what the lint finds on it."""

    @pytest.mark.parametrize("x", [1.0, -10.0], ids=["over the edge", "outside"])
    def test_it_stays_and_is_told_with_its_findings(self, bench: MakeBench, x: float) -> None:
        over = part("R9", x, 34, pad("1", -1, 0, "N9"), pad("2", 1, 0, "OUT"), fp_id="Lib:R")
        outcome, data = bench(two_layers(*STAIR, over)).told(place_only=True)
        assert outcome.answer is Answer.YES
        assert [(one.reference, one.reason) for one in data.standing] == [("R9", StandReason.OVER_EDGE)]
        assert data.seeds[0].missed == []
        kept = [(one.rule, one.message.partition(" ")[0]) for one in data.kept_findings]
        assert ("courtyard-outside-board", "R9's") in kept
        assert ("pad-edge-distance", "R9") in kept

    def test_a_placement_that_moves_it_misses_that_it_stands(self, bench: MakeBench) -> None:
        over = part("R9", 1, 34, pad("1", 1, 0, "OUT"), fp_id="Lib:R")
        away = replace(TWO_PAIRS, moves=(*TWO_PAIRS.moves, PartMove("R9", shift=(5, 0), caps_along=False)))
        outcome, data = bench(two_layers(*STAIR, over), says={0: away}).told(place_only=True)
        assert outcome.answer is Answer.NO
        assert (Gate.STANDING, "R9") in [(miss.gate, miss.what) for miss in data.seeds[0].missed]


class TestGroundPouredOnOneSide:
    def test_its_vias_stay_but_for_those_a_part_came_to_lie_on(self, bench: MakeBench) -> None:
        # R1 moves 3 mm down onto the first via; the second stands far off.
        under, off = via(10, 13, "GND"), via(45, 35, "GND")
        one = bench(two_layers(*STAIR, filled("F.Cu", (0, 0, 50, 40)), under, off))
        one.run()
        assert [(at.position.x, at.position.y) for at in read_board(one.placed[0]).vias] == [(45, 35)]

    def test_poured_on_both_sides_none_stays(self, bench: MakeBench) -> None:
        pours = (filled(layer, (0, 0, 50, 40)) for layer in ("F.Cu", "B.Cu"))
        one = bench(two_layers(*STAIR, *pours, via(45, 35, "GND")))
        one.run()
        assert read_board(one.placed[0]).vias == ()
