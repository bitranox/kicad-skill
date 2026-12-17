"""The proposal folder: claimed before a review runs, written with its report last, read back as untrusted input.

Boards are role_fixtures' text; the renders go through a stand-in drawer passed in at ``write_proposal``'s ``render``
seam, which records what it was asked to draw. The real drawer, which needs kicad-cli, is in
``test_proposal_kicad.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import tracemalloc
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad, part

from kicad_skill.adapters.input_files import (
    MAX_JSON_DEPTH,
    MAX_JSON_INT_DIGITS,
    MAX_JSON_VALUES,
    MAX_SHOWN_PROBLEMS,
    InputError,
    parsed_json,
)
from kicad_skill.adapters.operations.board_score import MoveScore, PlacementKeyData
from kicad_skill.adapters.operations.llm_runner import (
    LOG_CHARS,
    MAX_CALLS,
    RESULT_CHARS,
    TARGET_CHARS,
    AgentCallData,
    AgentRunData,
)
from kicad_skill.adapters.operations.proposal import (
    MAX_CHANGE_CALLS,
    MAX_CHANGES_BYTES,
    MAX_MOVES_PER_CALL,
    MAX_REJUDGED_BYTES,
    MAX_REPORT_BYTES,
    RENDER_AFTER,
    RENDER_BEFORE,
    ChangeCall,
    Proposal,
    ProposalReport,
    RejudgedRecord,
    ReviewedBoard,
    changed_inputs,
    changes_digest,
    drop_rejudged,
    encode_changes,
    read_proposal,
    read_rejudged,
    write_proposal,
    write_rejudged,
)
from kicad_skill.adapters.operations.proposal_files import (
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    REJUDGED_FOLDER,
    REJUDGED_RECORD,
    InputFile,
    file_sha256,
    input_name,
    proposal_folder,
)
from kicad_skill.adapters.operations.routing_inputs import MAX_MOVED_PARTS, BlockMoveInput, MovesInput, PartMoveInput
from kicad_skill.domain.pcb.placement_key import PlacementKey
from kicad_skill.domain.pcb.render import RenderError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from pathlib import Path

NOW = datetime(2026, 12, 8, 11, 22, 33, tzinfo=timezone(timedelta(hours=1)))
BEFORE = board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 30, 30, pad("1", 0, 0, "A")))
JUDGED = board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 20, 10, pad("1", 0, 0, "A")))
CALLS = (
    ChangeCall(moves=(PartMoveInput(reference="R2", shift=(-10.0, -20.0)),)),
    ChangeCall(moves=(PartMoveInput(reference="R1", rotate=90.0), PartMoveInput(reference="R2", caps_along=False))),
)
RUN = AgentRunData(
    finished=True,
    timed_out=False,
    returncode=0,
    cost_usd=0.5,
    turns=3,
    subtype="success",
    is_error=False,
    stopped_at_cap=False,
    max_usd=10.0,
    calls=[AgentCallData(tool="Bash", target="kicad-skill board judge-moves p.kicad_pcb", failed=False)],
    calls_cut=0,
    denials=["Bash: rm p.kicad_pcb"],
    denials_cut=0,
    result="done",
    log="",
)


def _key(crossings: int, length: float) -> PlacementKeyData:
    return PlacementKeyData.of(PlacementKey(0, 0, 0, crossings, length))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _report(changes: Sequence[ChangeCall] = CALLS, **update: object) -> ProposalReport:
    fields: dict[str, object] = {
        "board": "p.kicad_pcb",
        "inputs": (InputFile(name="p.kicad_pcb", sha256="0" * 64),),
        "routed": False,
        "before": _key(1, 40.0),
        "after": _key(0, 10.0),
        "cumulative": (_key(0, 20.0), _key(0, 10.0)),
        "judged_sha256": _sha(JUDGED),
        "changes_sha256": changes_digest(changes),
        "run": RUN,
        "model": "opus",
        "created": NOW,
    }
    return ProposalReport.model_validate({**fields, **update})


class _Drawer:
    """A stand-in for ``render_window``: records each board it is asked to draw and writes a few bytes."""

    def __init__(self, *, fail: bool = False) -> None:
        self.drawn: list[tuple[str, list[str], tuple[float, float, float, float]]] = []
        self.marks: list[bool] = []
        self.fail = fail

    def __call__(self, staged: Path, box: tuple[float, float, float, float], out: Path, *, mark_centre: bool) -> Path:
        if self.fail:
            raise RuntimeError("the drawer failed")
        siblings = sorted(p.name for p in staged.parent.iterdir())
        self.drawn.append((staged.read_text(encoding="utf-8"), siblings, box))
        self.marks.append(mark_centre)
        out.write_bytes(b"PNG")
        return out


def _written(tmp_path: Path, drawer: _Drawer | None = None) -> Proposal:
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(BEFORE, encoding="utf-8")
    (tmp_path / "p.kicad_pro").write_text("{}", encoding="utf-8")
    folder = proposal_folder(pcb, NOW)
    reviewed = ReviewedBoard(path=pcb, before=BEFORE, judged=JUDGED)
    return write_proposal(folder, report=_report(), changes=CALLS, board=reviewed, render=drawer or _Drawer())


def test_the_folder_is_created_beside_the_board_named_for_its_stem_and_the_time(tmp_path: Path) -> None:
    folder = proposal_folder(tmp_path / "p.kicad_pcb", NOW)
    assert folder == tmp_path / "p.review-20261208-112233"
    assert folder.is_dir()
    assert list(folder.iterdir()) == []


def test_a_second_review_started_in_the_same_second_is_refused_and_the_next_second_is_not(tmp_path: Path) -> None:
    proposal_folder(tmp_path / "p.kicad_pcb", NOW)
    with pytest.raises(InputError, match="exists already"):
        proposal_folder(tmp_path / "p.kicad_pcb", NOW + timedelta(microseconds=999))
    assert proposal_folder(tmp_path / "p.kicad_pcb", NOW + timedelta(seconds=1)).is_dir()


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="a mode-0500 folder stops only non-root POSIX")
def test_a_board_in_a_folder_that_cannot_be_written_has_no_proposal_folder(tmp_path: Path) -> None:
    shut = tmp_path / "shut"
    shut.mkdir()
    shut.chmod(0o500)
    try:
        with pytest.raises(InputError, match="cannot create the proposal folder"):
            proposal_folder(shut / "p.kicad_pcb", NOW)
    finally:
        shut.chmod(0o700)


def test_a_written_proposal_reads_back_as_written_with_the_judged_board_and_both_renders(tmp_path: Path) -> None:
    drawer = _Drawer()
    written = _written(tmp_path, drawer)
    folder = written.folder
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [PROPOSAL_CHANGES, PROPOSAL_REPORT, "p.kicad_pcb", RENDER_BEFORE, RENDER_AFTER]
    )
    assert (folder / "p.kicad_pcb").read_bytes() == JUDGED.encode("utf-8")
    read = read_proposal(folder)
    assert read == written
    assert (read.report, read.changes, read.trimmed) == (_report(), CALLS, False)
    assert read.board == folder / "p.kicad_pcb"
    assert [(text, siblings) for text, siblings, _ in drawer.drawn] == [
        (BEFORE, ["p.kicad_pcb", "p.kicad_pro"]),
        (JUDGED, ["p.kicad_pcb", "p.kicad_pro"]),
    ]
    assert {box for _, _, box in drawer.drawn} == {(-2.0, -2.0, 52.0, 42.0)}, "the outline and a 2 mm margin"
    assert drawer.marks == [False, False], "a whole board has no one place for the centre cross to mark"


def test_a_board_without_an_outline_is_drawn_around_its_courtyards_and_one_with_neither_is_refused(
    tmp_path: Path,
) -> None:
    def bare(*items: str) -> str:
        return "(kicad_pcb (version 20260206)\n" + "\n".join(items) + "\n)\n"

    pcb = tmp_path / "p.kicad_pcb"
    drawer = _Drawer()
    parts = bare(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 20, 30, pad("1", 0, 0, "A")))
    write_proposal(
        proposal_folder(pcb, NOW),
        report=_report(judged_sha256=_sha(parts)),
        changes=CALLS,
        board=ReviewedBoard(pcb, parts, parts),
        render=drawer,
    )
    assert {box for _, _, box in drawer.drawn} == {(6.0, 7.0, 24.0, 33.0)}, "R1 and R2's courtyards, 2 mm around"
    folder = proposal_folder(pcb, NOW + timedelta(seconds=1))
    with pytest.raises(RenderError, match="no outline and no part"):
        empty = ReviewedBoard(pcb, bare(), bare())
        write_proposal(folder, report=_report(judged_sha256=_sha(bare())), changes=CALLS, board=empty, render=drawer)
    assert not (folder / PROPOSAL_REPORT).exists()


def test_both_pictures_show_one_window_that_holds_the_outline_and_every_courtyard_of_either_board(
    tmp_path: Path,
) -> None:
    """A part standing past the edge (an overhang part, say) is in the picture, and before and after line up."""
    pcb = tmp_path / "p.kicad_pcb"
    out = board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 60, 20, pad("1", 0, 0, "A")))
    drawer = _Drawer()
    write_proposal(
        proposal_folder(pcb, NOW),
        report=_report(judged_sha256=_sha(out)),
        changes=CALLS,
        board=ReviewedBoard(pcb, BEFORE, out),
        render=drawer,
    )
    assert [box for _, _, box in drawer.drawn] == [(-2.0, -2.0, 64.0, 42.0)] * 2, "R2's courtyard reaches x 62"


def test_the_change_list_is_written_as_the_report_records_it(tmp_path: Path) -> None:
    written = _written(tmp_path)
    raw = (written.folder / PROPOSAL_CHANGES).read_bytes()
    assert raw == encode_changes(CALLS)
    turned = {"reference": "R1", "shift": [0.0, 0.0], "rotate": 90.0, "caps_along": True}
    assert json.loads(raw)[1]["moves"][0] == turned
    report = json.loads((written.folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    assert report["changes_sha256"] == changes_digest(CALLS)
    assert report["created"] == "2026-12-08T11:22:33+01:00"
    assert report["run"]["denials"] == ["Bash: rm p.kicad_pcb"]


def test_a_report_naming_another_change_list_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    pcb = tmp_path / "p.kicad_pcb"
    folder = proposal_folder(pcb, NOW)
    report = _report(changes=CALLS[:1])
    with pytest.raises(ValueError, match="changes_sha256"):
        write_proposal(folder, report=report, changes=CALLS, board=ReviewedBoard(pcb, BEFORE, JUDGED), render=_Drawer())
    assert list(folder.iterdir()) == []


def test_a_report_naming_another_judged_board_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    pcb = tmp_path / "p.kicad_pcb"
    folder = proposal_folder(pcb, NOW)
    with pytest.raises(ValueError, match="judged_sha256"):
        write_proposal(
            folder, report=_report(), changes=CALLS, board=ReviewedBoard(pcb, BEFORE, BEFORE), render=_Drawer()
        )
    assert list(folder.iterdir()) == []


def test_the_report_records_the_judged_board_and_the_roles_file_among_its_inputs() -> None:
    inputs = (InputFile(name="p.kicad_pcb", sha256="0" * 64), InputFile(name="../roles.toml", sha256="1" * 64))
    report = _report(inputs=inputs, roles="../roles.toml")
    assert (report.judged_sha256, report.roles) == (_sha(JUDGED), "../roles.toml")
    assert _report().roles is None


def test_a_render_that_fails_leaves_no_report_so_the_folder_never_reads_as_a_proposal(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="drawer failed"):
        _written(tmp_path, _Drawer(fail=True))
    folder = tmp_path / "p.review-20261208-112233"
    assert not (folder / PROPOSAL_REPORT).exists()
    with pytest.raises(InputError, match=re.escape("report.json is missing")):
        read_proposal(folder)


def test_a_change_list_the_user_trimmed_reads_as_trimmed(tmp_path: Path) -> None:
    folder = _written(tmp_path).folder
    (folder / PROPOSAL_CHANGES).write_bytes(encode_changes(CALLS[1:]))
    read = read_proposal(folder)
    assert (read.changes, read.trimmed) == (CALLS[1:], True)
    (folder / PROPOSAL_CHANGES).write_bytes(encode_changes([]))
    assert read_proposal(folder).changes == ()


def _replace(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


def _edit_report(folder: Path, **update: object) -> None:
    report = json.loads((folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    _replace(folder, PROPOSAL_REPORT, json.dumps({**report, **update}))


_RUN_JSON = RUN.model_dump(mode="json")
_LIGHT = MoveScore(unconnected=0, drc_errors=0, ground_necked=[], cost=1.0).model_dump()
_HEAVY_EXTRA = {**MoveScore(unconnected=1, drc_errors=0, ground_necked=[], cost=1.0).model_dump(), "extra": 1}


def _move(reference: str = "R1") -> dict[str, object]:
    return {"reference": reference, "shift": [1, 0]}


def _parts(count: int) -> dict[str, object]:
    """A block entry listing ``count`` parts."""
    return {"parts": [f"R{i}" for i in range(count)], "shift": [1, 0]}


#: Each damage done to a written proposal, and the words its refusal must carry.
DAMAGES: list[tuple[Callable[[Path], object], str]] = [
    (lambda f: (f / PROPOSAL_REPORT).unlink(), "report.json is missing"),
    (lambda f: _replace(f, PROPOSAL_REPORT, "{"), "report.json is not JSON"),
    (lambda f: _edit_report(f, board="../p.kicad_pcb"), "board: String should match pattern"),
    (lambda f: _edit_report(f, board="p.kicad_pcb:x.kicad_pcb"), "board: String should match pattern"),
    (lambda f: _edit_report(f, routed=True), "every key must be a MoveScore"),
    (lambda f: _edit_report(f, inputs=[{"name": "p.kicad_pcb", "sha256": "x"}]), "inputs.0.sha256"),
    (lambda f: _edit_report(f, extra=1), "extra: Extra inputs are not permitted"),
    (lambda f: _edit_report(f, judged_sha256="x"), "judged_sha256: String should match pattern"),
    (
        lambda f: _edit_report(f, inputs=[{"name": "p.kicad_pro", "sha256": "0" * 64}]),
        "p.kicad_pcb must be among the inputs",
    ),
    (lambda f: _edit_report(f, roles="roles.toml"), "roles.toml must be among the inputs"),
    (lambda f: (f / PROPOSAL_CHANGES).unlink(), "changes.json is missing"),
    (lambda f: _replace(f, PROPOSAL_CHANGES, "[{"), "changes.json is not JSON"),
    (lambda f: _replace(f, PROPOSAL_CHANGES, '[{"moves": []}]'), "calls.0.moves: Tuple should have at least 1"),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps([{"moves": [{**_move(), "jump": 1}]}])),
        "calls.0.moves.0.part.jump: Extra inputs are not permitted",
    ),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps([{"moves": [_move()] * (MAX_MOVES_PER_CALL + 1)}])),
        f"calls.0.moves: Tuple should have at most {MAX_MOVES_PER_CALL} items",
    ),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps([{"moves": [_parts(MAX_MOVED_PARTS), _move()]}])),
        f"calls.0.moves: Value error, the moves name {MAX_MOVED_PARTS + 1} parts in all",
    ),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps([{"moves": [_move()]}] * (MAX_CHANGE_CALLS + 1))),
        f"calls: Tuple should have at most {MAX_CHANGE_CALLS} items",
    ),
    (lambda f: (f / "p.kicad_pcb").unlink(), "holds no judged board p.kicad_pcb"),
    (lambda f: _edit_report(f, before={**_key(1, 40.0).model_dump(), "extra": 1}), "Extra inputs are not permitted"),
    (lambda f: _edit_report(f, before={**_key(1, 40.0).model_dump(), "key": [9, 9, 9, 9, 9]}), "key must be"),
    (lambda f: _edit_report(f, after=_key(0, 5.0).model_dump()), "after must be the last of cumulative"),
    (
        lambda f: _edit_report(f, routed=True, before=_HEAVY_EXTRA, after=_LIGHT, cumulative=[_LIGHT]),
        "Extra inputs are not permitted",
    ),
    (lambda f: _edit_report(f, run={**_RUN_JSON, "extra": 1}), "run.extra: Extra inputs are not permitted"),
    (
        lambda f: _edit_report(
            f, run={**_RUN_JSON, "calls": [{"tool": "Bash", "target": "x", "failed": None, "x": 1}]}
        ),
        "run.calls.0.x: Extra inputs are not permitted",
    ),
    (lambda f: _edit_report(f, run={**_RUN_JSON, "stopped_at_cap": True}), "stopped_at_cap"),
    (lambda f: _edit_report(f, run={**_RUN_JSON, "subtype": "error_max_budget_usd"}), "stopped_at_cap"),
]


@pytest.mark.parametrize(("damage", "message"), DAMAGES)
def test_a_damaged_proposal_is_refused_naming_what_is_wrong(
    tmp_path: Path, damage: Callable[[Path], object], message: str
) -> None:
    folder = _written(tmp_path).folder
    damage(folder)
    with pytest.raises(InputError, match=re.escape(message)):
        read_proposal(folder)


def test_a_folder_that_is_not_there_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="is not a folder"):
        read_proposal(tmp_path / "p.review-20261208-112233")


def _oversized(path: Path, size: int) -> None:
    """A file of ``size`` bytes that takes no disk: a hole."""
    with path.open("wb") as stream:
        stream.truncate(size)


@pytest.mark.parametrize("name", [PROPOSAL_CHANGES, PROPOSAL_REPORT])
def test_a_file_over_its_cap_is_refused_after_reading_no_more_than_the_cap_whatever_its_size(
    tmp_path: Path, name: str
) -> None:
    folder = _written(tmp_path).folder
    peaks: list[int] = []
    for size in (64 << 20, 640 << 20):
        _oversized(folder / name, size)
        tracemalloc.start()
        try:
            with pytest.raises(InputError, match=f"{name} is larger than"):
                read_proposal(folder)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    assert peaks[1] < peaks[0] * 1.1 + (1 << 20), peaks
    assert peaks[1] < 20 << 20, "never more than the cap is read"


_LONGEST = "R" * 256
_FAR = (-1000.0, -1000.0)
_PAIR = BlockMoveInput(parts=(_LONGEST,) * 2, shift=_FAR, rotate=-360.0, caps_along=False)

#: The longest call of each shape: as many entries, or as many parts named, as a call may hold, every name as long
#: as a name may be. A part move and a block by its name cost the most JSON values per part named; a list of parts
#: costs the most bytes per entry.
LONGEST_CALLS: dict[str, tuple[PartMoveInput | BlockMoveInput, ...]] = {
    "part-moves": (PartMoveInput(reference=_LONGEST, shift=_FAR, rotate=-360.0, caps_along=False),)
    * MAX_MOVES_PER_CALL,
    "named-blocks": (BlockMoveInput(block=_LONGEST, shift=_FAR, rotate=-360.0, caps_along=False),) * MAX_MOVES_PER_CALL,
    "part-pairs": (_PAIR,) * (MAX_MOVED_PARTS // 2),
    "one-long-list": (
        BlockMoveInput(parts=(_LONGEST,) * MAX_MOVED_PARTS, shift=_FAR, rotate=-360.0, caps_along=False),
    ),
}


@pytest.mark.parametrize("moves", LONGEST_CALLS.values(), ids=LONGEST_CALLS.keys())
def test_the_longest_list_a_review_writes_reads_back_under_the_cap(
    tmp_path: Path, moves: tuple[PartMoveInput | BlockMoveInput, ...]
) -> None:
    calls = [ChangeCall(moves=moves)] * MAX_CHANGE_CALLS
    encoded = encode_changes(calls)
    assert len(encoded) <= MAX_CHANGES_BYTES
    folder = _written(tmp_path).folder
    (folder / PROPOSAL_CHANGES).write_bytes(encoded)
    assert read_proposal(folder).changes == tuple(calls)


#: A character JSON writes as six bytes (``\\u0001``): the most any kept character can cost.
_WIDE = "\x01"


def test_the_longest_run_a_review_keeps_gives_a_report_under_its_read_cap() -> None:
    """Every bounded field at its bound, of the character that costs most: the report still reads back."""
    assert len(_longest_report().model_dump_json(indent=2).encode("utf-8")) + 1 <= MAX_REPORT_BYTES


def test_the_report_cap_is_sized_from_the_longest_run_a_review_keeps_not_far_above_it() -> None:
    """The cap follows the run's bounds: a file twice the longest report a review writes is grown by hand."""
    longest = len(_longest_report().model_dump_json(indent=2).encode("utf-8")) + 1
    assert 2 * longest > MAX_REPORT_BYTES, (MAX_REPORT_BYTES, longest)


def _longest_report() -> ProposalReport:
    """A report with every bounded field at its bound, of the character that costs most."""
    call = AgentCallData(tool=_WIDE * 64, target=_WIDE * TARGET_CHARS, failed=None)
    run = RUN.model_copy(
        update={
            "subtype": _WIDE * 64,
            "calls": [call] * MAX_CALLS,
            "denials": [_WIDE * TARGET_CHARS] * MAX_CALLS,
            "result": _WIDE * RESULT_CHARS,
            "log": _WIDE * LOG_CHARS,
        }
    )
    inputs = tuple(InputFile(name=_WIDE * 4095 + str(i), sha256="0" * 64) for i in range(8))
    return _report(
        run=AgentRunData.model_validate(run.model_dump()),
        inputs=(InputFile(name="p.kicad_pcb", sha256="0" * 64), *inputs[1:]),
        cumulative=(_key(0, 10.0),) * MAX_CHANGE_CALLS,
        stale_outlines=(_WIDE * 256,) * 64,
        model=_WIDE * 64,
    )


def _filler(size: int) -> str:
    """A JSON list of empty objects about ``size`` bytes long: the most values a byte carries, each one a problem."""
    return "[" + "{}," * (size // 3 - 1) + "{}]"


def _holding(folder: Path, name: str, filler: str) -> str:
    """``name`` holding ``filler``: the change list itself, or the report with it as its keys after each call."""
    if name == PROPOSAL_CHANGES:
        return filler
    report = json.loads((folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    return json.dumps({**report, "cumulative": "@@"}).replace('"@@"', filler)


@pytest.mark.parametrize("name", [PROPOSAL_CHANGES, PROPOSAL_REPORT])
def test_a_file_of_many_small_values_is_refused_in_memory_that_does_not_grow_with_the_file(
    tmp_path: Path, name: str
) -> None:
    """Past the file's own bytes (read, then decoded), what a refusal takes stays the same however long the file."""
    folder = _written(tmp_path).folder
    beyond: list[int] = []
    for size in (256 << 10, 1 << 20):
        _replace(folder, name, _holding(folder, name, _filler(size)))
        tracemalloc.start()
        try:
            with pytest.raises(InputError, match=re.escape(name)):
                read_proposal(folder)
            beyond.append(tracemalloc.get_traced_memory()[1] - 2 * size)
        finally:
            tracemalloc.stop()
    assert beyond[1] < beyond[0] * 1.25 + (1 << 20), beyond


def test_the_reading_stops_at_the_value_budget_before_the_rest_of_the_file(tmp_path: Path) -> None:
    """A list past the budget is refused for its length: what follows the budget (not JSON here) is never parsed."""
    folder = _written(tmp_path).folder
    _replace(folder, PROPOSAL_CHANGES, "[" + "{}," * (MAX_JSON_VALUES + 1) + " not JSON")
    with pytest.raises(InputError, match=f"{PROPOSAL_CHANGES} holds more than {MAX_JSON_VALUES} JSON values"):
        read_proposal(folder)


def test_json_nested_as_deep_as_the_value_budget_allows_is_refused_as_input(tmp_path: Path) -> None:
    folder = _written(tmp_path).folder
    depth = MAX_JSON_VALUES - 1
    _replace(folder, PROPOSAL_CHANGES, "[" * depth + "]" * depth)
    with pytest.raises(InputError, match=f"{PROPOSAL_CHANGES} nests deeper than {MAX_JSON_DEPTH} levels"):
        read_proposal(folder)


@pytest.mark.parametrize("sign", ["", "-"])
def test_an_integer_longer_than_its_digit_bound_is_refused_as_input(tmp_path: Path, sign: str) -> None:
    folder = _written(tmp_path).folder
    long = sign + "1" * (MAX_JSON_INT_DIGITS + 1)
    _replace(folder, PROPOSAL_CHANGES, f'[{{"moves": [{{"reference": "R1", "shift": [{long}, 0]}}]}}]')
    with pytest.raises(InputError, match=f"{PROPOSAL_CHANGES} holds an integer of more than {MAX_JSON_INT_DIGITS}"):
        read_proposal(folder)
    longest = sign + "1" * MAX_JSON_INT_DIGITS
    assert parsed_json(longest.encode(), source=folder / PROPOSAL_CHANGES) == int(longest), "the bound itself is read"


def test_a_refusal_names_the_first_problems_and_counts_the_rest(tmp_path: Path) -> None:
    folder = _written(tmp_path).folder
    _replace(folder, PROPOSAL_CHANGES, json.dumps([{}] * 30))
    with pytest.raises(InputError) as refused:
        read_proposal(folder)
    message = str(refused.value)
    assert "calls.0.moves: Field required" in message
    assert message.count("Field required") == MAX_SHOWN_PROBLEMS
    assert message.endswith(f"and {30 - MAX_SHOWN_PROBLEMS} more"), message


def test_a_report_over_its_read_cap_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    """A routed key's narrowed grounds are the board's own nets: a report can still outgrow the cap that way."""
    pcb = tmp_path / "p.kicad_pcb"
    folder = proposal_folder(pcb, NOW)
    heavy = MoveScore(unconnected=0, drc_errors=0, ground_necked=["G" * 1000] * 600, cost=1.0)
    report = _report(routed=True, before=heavy, after=heavy, cumulative=(heavy,) * MAX_CHANGE_CALLS)
    with pytest.raises(ValueError, match="larger than"):
        write_proposal(folder, report=report, changes=CALLS, board=ReviewedBoard(pcb, BEFORE, JUDGED), render=_Drawer())
    assert list(folder.iterdir()) == []


def test_a_call_holds_as_many_moves_as_one_judge_moves_call_takes() -> None:
    limits = [getattr(meta, "max_length", None) for meta in MovesInput.model_fields["moves"].metadata]
    assert MAX_MOVES_PER_CALL in limits


def test_an_input_is_named_relative_to_the_board_folder_when_it_lies_there_else_absolute(tmp_path: Path) -> None:
    folder = tmp_path / "board"
    assert input_name(folder / "sub" / "roles.toml", folder) == "sub/roles.toml"
    assert input_name(tmp_path / "roles.toml", folder) == str(tmp_path / "roles.toml")


def test_the_inputs_that_changed_since_the_review_are_named(tmp_path: Path) -> None:
    folder = tmp_path / "board"
    folder.mkdir()
    for name, text in (("p.kicad_pcb", BEFORE), ("p.kicad_pro", "{}"), ("gone.kicad_dru", "x")):
        (folder / name).write_text(text, encoding="utf-8")
    outside = tmp_path / "roles.toml"
    outside.write_text("[blocks]\n", encoding="utf-8")
    names = ("p.kicad_pcb", "p.kicad_pro", "gone.kicad_dru", input_name(outside, folder))
    inputs = tuple(InputFile(name=n, sha256=file_sha256(folder / n)) for n in names)
    proposal = Proposal(folder=folder / "p.review", report=_report(inputs=inputs), changes=CALLS, changes_sha256="")
    assert changed_inputs(proposal, folder) == []
    (folder / "p.kicad_pro").write_text("{ }", encoding="utf-8")
    (folder / "gone.kicad_dru").unlink()
    outside.write_text("[blocks]\nU1 = 'x'\n", encoding="utf-8")
    assert changed_inputs(proposal, folder) == ["p.kicad_pro", "gone.kicad_dru", str(outside)]
    (folder / "p.kicad_pcb").unlink()
    (folder / "p.kicad_pcb").mkdir()
    assert changed_inputs(proposal, folder)[0] == "p.kicad_pcb", "a folder in a file's place has changed"


def test_a_project_file_of_the_board_added_since_the_review_is_named(tmp_path: Path) -> None:
    """The review would have read it (as its inputs), so a re-judge reads it too: the design is not the one judged."""
    folder = tmp_path / "board"
    folder.mkdir()
    (folder / "p.kicad_pcb").write_text(BEFORE, encoding="utf-8")
    inputs = (InputFile(name="p.kicad_pcb", sha256=file_sha256(folder / "p.kicad_pcb")),)
    proposal = Proposal(folder=folder / "p.review", report=_report(inputs=inputs), changes=CALLS, changes_sha256="")
    (folder / "q.kicad_dru").write_text("(version 1)\n", encoding="utf-8")
    (folder / "p.kicad_pro").mkdir()
    assert changed_inputs(proposal, folder) == [], "another board's rules, and a folder no review reads as a file"
    (folder / "p.kicad_dru").write_text("(version 1)\n", encoding="utf-8")
    assert changed_inputs(proposal, folder) == ["p.kicad_dru"]


@contextmanager
def _fed_pipe(path: Path) -> Generator[None]:
    """A named pipe in place of ``path``, fed ``[]`` by a writer waiting for a reader; the writer is let go after.

    Code that opens the pipe reads ``[]`` (a valid, empty change list) instead of waiting forever, so a reader that
    does not ask first fails the test rather than hanging it.
    """
    # Checked on every platform the gate types for; on Windows the os module has no FIFOs and the tests skip.
    if sys.platform == "win32":
        raise NotImplementedError("a named pipe is POSIX")
    path.unlink()
    os.mkfifo(path)
    writer = threading.Thread(target=path.write_bytes, args=(b"[]",), daemon=True)
    writer.start()
    try:
        yield
    finally:
        release = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        writer.join(timeout=10)
        os.close(release)


@pytest.mark.skipif(sys.platform == "win32", reason="a named pipe is POSIX")
def test_a_named_pipe_in_a_files_place_is_refused_without_opening_it(tmp_path: Path) -> None:
    folder = _written(tmp_path).folder
    refused = re.escape("changes.json is missing or not a regular file")
    with _fed_pipe(folder / PROPOSAL_CHANGES), pytest.raises(InputError, match=refused):
        read_proposal(folder)
    with _fed_pipe(tmp_path / "p.kicad_pro"), pytest.raises(FileNotFoundError, match="not a regular file"):
        file_sha256(tmp_path / "p.kicad_pro")


def test_a_file_is_hashed_a_piece_at_a_time_whatever_its_size(tmp_path: Path) -> None:
    peaks: list[int] = []
    for size in (8 << 20, 80 << 20):
        big = tmp_path / f"{size}.bin"
        with big.open("wb") as stream:
            stream.truncate(size)
        tracemalloc.start()
        try:
            file_sha256(big)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
        big.unlink()
    assert peaks[1] < peaks[0] * 1.1 + (1 << 20), peaks
    assert peaks[1] < 4 << 20, peaks


# -- the stored re-judge of a trimmed list ------------------------------------------------------------------------

REJUDGED = board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 25, 10, pad("1", 0, 0, "A")))


def _record(text: str = REJUDGED, **update: object) -> RejudgedRecord:
    fields: dict[str, object] = {
        "changes_sha256": changes_digest(CALLS[1:]),
        "inputs": (InputFile(name="p.kicad_pcb", sha256="0" * 64),),
        "board_sha256": _sha(text),
        "routed": False,
        "before": _key(1, 40.0),
        "after": _key(0, 15.0),
        "cumulative": (_key(0, 15.0),),
    }
    return RejudgedRecord.model_validate({**fields, **update})


def test_a_stored_re_judge_reads_back_as_stored_and_none_is_read_where_none_is_stored(tmp_path: Path) -> None:
    proposal = _written(tmp_path)
    assert read_rejudged(proposal) is None
    stored = write_rejudged(proposal, _record(), REJUDGED)
    assert stored.board == proposal.folder / REJUDGED_FOLDER / "p.kicad_pcb"
    assert stored.board.read_bytes() == REJUDGED.encode("utf-8")
    assert sorted(p.name for p in stored.board.parent.iterdir()) == ["p.kicad_pcb", REJUDGED_RECORD]
    assert read_rejudged(proposal) == stored
    assert read_proposal(proposal.folder) == proposal, "the subfolder is no part of the proposal as reviewed"


def test_a_second_re_judge_replaces_the_first_and_dropping_it_leaves_none(tmp_path: Path) -> None:
    proposal = _written(tmp_path)
    write_rejudged(proposal, _record(), REJUDGED)
    (proposal.folder / REJUDGED_FOLDER / "left.txt").write_text("x", encoding="utf-8")
    again = write_rejudged(proposal, _record(JUDGED, after=_key(0, 10.0), cumulative=(_key(0, 10.0),)), JUDGED)
    assert sorted(p.name for p in again.board.parent.iterdir()) == ["p.kicad_pcb", REJUDGED_RECORD]
    assert read_rejudged(proposal) == again
    drop_rejudged(proposal)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    drop_rejudged(proposal)


def test_a_record_naming_another_board_is_refused_and_the_stored_re_judge_kept(tmp_path: Path) -> None:
    proposal = _written(tmp_path)
    stored = write_rejudged(proposal, _record(), REJUDGED)
    with pytest.raises(ValueError, match="board_sha256"):
        write_rejudged(proposal, _record(), JUDGED)
    assert read_rejudged(proposal) == stored


def test_a_subfolder_without_its_record_holds_nothing_stored(tmp_path: Path) -> None:
    """The record is written last: a store cut off before it is no re-judge, so nothing can be accepted from it."""
    proposal = _written(tmp_path)
    (proposal.folder / REJUDGED_FOLDER).mkdir()
    (proposal.folder / REJUDGED_FOLDER / "p.kicad_pcb").write_text(REJUDGED, encoding="utf-8")
    assert read_rejudged(proposal) is None


REJUDGE_DAMAGES: list[tuple[Callable[[Path], object], str]] = [
    (lambda f: (f / "p.kicad_pcb").unlink(), "holds no re-judged board p.kicad_pcb"),
    (lambda f: _replace(f, REJUDGED_RECORD, "{"), "rejudged.json is not JSON"),
    (
        lambda f: _replace(
            f, REJUDGED_RECORD, _record(routed=False).model_dump_json().replace('"routed":false', '"routed":true')
        ),
        "every key must be a MoveScore",
    ),
    (lambda f: _replace(f, REJUDGED_RECORD, _record().model_dump_json()[:-1] + ',"extra":1}'), "extra: Extra inputs"),
    (lambda f: _replace(f, REJUDGED_RECORD, " " * (MAX_REJUDGED_BYTES + 1)), "larger than"),
    (
        lambda f: _replace(f, REJUDGED_RECORD, _record().model_dump_json().replace('"after":{', '"after":{"x":1,')),
        "Extra inputs are not permitted",
    ),
    (
        lambda f: _replace(
            f, REJUDGED_RECORD, json.dumps({**_record().model_dump(mode="json"), "after": _key(0, 1.0).model_dump()})
        ),
        "after must be the last of cumulative",
    ),
]


@pytest.mark.parametrize(("damage", "message"), REJUDGE_DAMAGES)
def test_a_damaged_re_judge_is_refused_naming_what_is_wrong(
    tmp_path: Path, damage: Callable[[Path], object], message: str
) -> None:
    proposal = _written(tmp_path)
    write_rejudged(proposal, _record(), REJUDGED)
    damage(proposal.folder / REJUDGED_FOLDER)
    with pytest.raises(InputError, match=re.escape(message)):
        read_rejudged(proposal)
