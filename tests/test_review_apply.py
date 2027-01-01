"""``board apply-review``: what each state of a proposal folder answers, and what it writes or stores.

Every proposal is made as a review makes one (tests/proposal_fixtures.py), beside the four-part board outside git,
so a write leaves a ``.bak``. The untrimmed path and every refusal judge nothing and need no router. A trimmed list
is judged again and its moved labels placed again: the stand-in router build (POSIX only: it links this
interpreter) has no label tool, so the label run does not finish and the stored board is the judged one.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import shutil
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from kicad_fixtures import HAVE_KICAD_CLI
from krt_fixtures import fake_build
from proposal_fixtures import (
    R2_IN,
    R2_OUT,
    R4_IN,
    R4_OUT,
    four_board,
    proposal_beside,
    proposal_of,
)
from role_fixtures import board, netlist_file, pad, part

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_score import BoardKey, PlacementKeyData
from kicad_skill.adapters.operations.placement_review import judge_again, read_inputs
from kicad_skill.adapters.operations.proposal import (
    ChangeCall,
    Proposal,
    RejudgedRecord,
    encode_changes,
    read_rejudged,
)
from kicad_skill.adapters.operations.proposal_files import (
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    REJUDGED_FOLDER,
    REJUDGED_RECORD,
    InputFile,
)
from kicad_skill.adapters.operations.results import RefusedData
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.routing_inputs import BlockMoveInput, PartMoveInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.placement_key import PlacementKey
from kicad_skill.domain.write_guard import lock_name

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path


def _apply(proposal: Proposal, settings: KrtSettings, *, accept: bool = False, force: bool = False) -> ApplyReviewData:
    outcome = apply_review(proposal.folder, settings=settings, accept=accept, force=force)
    assert outcome.command == "board apply-review"
    data = outcome.data
    assert isinstance(data, ApplyReviewData), data
    assert outcome.answer.value == ("yes" if data.step is ApplyStep.WRITTEN else "no")
    return data


def _trim(proposal: Proposal, calls: Sequence[ChangeCall]) -> None:
    """Write ``calls`` to the proposal's ``changes.json`` as the user would by editing it."""
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes(calls))


def _settings(tmp_path: Path) -> KrtSettings:
    """The stand-in router build, laid into the test's cache once."""
    cache = tmp_path / "krt-cache"
    return KrtSettings(cache_dir=str(cache)) if cache.exists() else fake_build(cache)


def _no_router(tmp_path: Path) -> KrtSettings:
    """Settings no router build can come from: a path that reaches the router fails at once, offline."""
    return KrtSettings(patches=str(tmp_path / "no-patches"), cache_dir=str(tmp_path / "empty-cache"))


def _one_block(pcb: Path) -> Path:
    """A netlist beside ``pcb`` putting all four parts in one block, spread over the board: one lint warning."""
    return netlist_file(pcb.with_suffix(".net"), dict.fromkeys(("R1", "R2", "R3", "R4"), "all"))


# -- untrimmed: the judged board is written as stored ------------------------------------------------------------


def test_an_untrimmed_list_writes_the_stored_judged_board_byte_for_byte(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.trimmed, data.calls, data.changed, data.misfits) == (
        ApplyStep.WRITTEN,
        False,
        2,
        [],
        [],
    )
    assert pcb.read_bytes() == proposal.board.read_bytes() != before
    assert (data.before, data.after, data.cumulative) == (
        proposal.report.before,
        proposal.report.after,
        list(proposal.report.cumulative),
    )
    assert data.write is not None and data.write.verdict == "allow_with_backup"
    assert pcb.with_name(pcb.name + ".bak").read_bytes() == before
    assert (data.rejudged, data.labels, data.board) == (None, None, str(pcb))
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


_SAME_CALLS: dict[str, Callable[[bytes], bytes]] = {
    "crlf": lambda raw: raw.replace(b"\n", b"\r\n"),
    "no-last-line-end": lambda raw: raw.rstrip(b"\n"),
    "reindented": lambda raw: json.dumps(json.loads(raw), indent=4).encode("utf-8"),
}


@pytest.mark.parametrize("rewrite", _SAME_CALLS.values(), ids=_SAME_CALLS.keys())
def test_a_list_saved_again_with_the_same_calls_is_untrimmed_and_writes_the_judged_board(
    tmp_path: Path, rewrite: Callable[[bytes], bytes]
) -> None:
    """An editor that changes line ends, the last line end or the spacing has trimmed nothing: no call differs."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    listed = proposal.folder / PROPOSAL_CHANGES
    listed.write_bytes(rewrite(listed.read_bytes()))
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.trimmed) == (ApplyStep.WRITTEN, False)
    assert pcb.read_bytes() == proposal.board.read_bytes()


def test_a_stored_judged_board_changed_since_the_review_is_not_written(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    proposal.board.write_bytes(proposal.board.read_bytes() + b"\n")
    assert _apply(proposal, _no_router(tmp_path)).step is ApplyStep.STORED_CHANGED
    assert pcb.read_bytes() == before


def test_a_kicad_lock_refuses_the_write_whatever_force_says(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    (pcb.parent / lock_name(pcb)).write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    outcome = apply_review(proposal.folder, settings=_no_router(tmp_path), force=True)
    assert outcome.answer.value == "no"
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict == "refuse_locked"
    assert pcb.read_bytes() == before


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo).returncode == 0


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_a_tracked_board_with_uncommitted_changes_is_written_only_with_force(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    _git(pcb.parent, "init", "-q")
    _git(pcb.parent, "add", "--", pcb.name)
    _git(pcb.parent, "commit", "-q", "-m", "init")
    pcb.write_text(pcb.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    refused = apply_review(proposal.folder, settings=_no_router(tmp_path))
    assert isinstance(refused.data, RefusedData)
    assert pcb.read_bytes() == before
    data = _apply(proposal, _no_router(tmp_path), force=True)
    assert data.step is ApplyStep.WRITTEN
    assert pcb.read_bytes() == proposal.board.read_bytes()


# -- inputs changed: nothing is applied to a board the review did not judge --------------------------------------


def test_a_board_changed_since_the_review_is_refused_and_named(tmp_path: Path) -> None:
    """Routing the board after the review changes its sha256; so does any edit."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    pcb.write_text(pcb.read_text(encoding="utf-8").replace(")\n", ' (segment (start 1 1) (end 2 1) (net "A")))\n'))
    changed = pcb.read_bytes()
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.changed) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pcb"])
    assert (data.before, data.after, data.cumulative, data.write) == (None, None, [], None)
    assert pcb.read_bytes() == changed


def test_the_netlist_the_review_read_is_an_input_and_a_changed_one_is_named(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    net = _one_block(pcb)
    proposal = proposal_beside(pcb, netlist=net)
    assert isinstance(proposal.report.before, PlacementKeyData)
    assert (proposal.report.netlist, proposal.report.before.lint_warnings) == ("p.net", 1)
    assert "p.net" in [entry.name for entry in proposal.report.inputs]
    net.write_text(net.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.changed) == (ApplyStep.INPUTS_CHANGED, ["p.net"])


@pytest.mark.os_posix
def test_a_trimmed_list_is_judged_with_the_netlist_the_review_read(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb, netlist=_one_block(pcb))
    _trim(proposal, [R2_IN])
    data = _apply(proposal, _settings(tmp_path))
    assert data.step is ApplyStep.REJUDGED
    assert isinstance(data.before, PlacementKeyData)
    assert data.before.lint_warnings == 1


def test_a_missing_project_file_and_a_changed_roles_file_are_named(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b", roles='[blocks]\nR1 = "one"\n')
    proposal = proposal_beside(pcb, roles=pcb.parent / "roles.toml")
    assert proposal.report.roles == "roles.toml"
    pcb.with_suffix(".kicad_pro").unlink()
    (pcb.parent / "roles.toml").write_text('[blocks]\nR1 = "two"\n', encoding="utf-8")
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, sorted(data.changed)) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pro", "roles.toml"])


def test_a_proposal_folder_put_beside_another_board_is_refused(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    other = tmp_path / "other"
    other.mkdir()
    (other / "p.kicad_pcb").write_text(pcb.read_text(encoding="utf-8").replace("(at 10 10)", "(at 11 10)"))
    moved = proposal.folder.rename(other / proposal.folder.name)
    outcome = apply_review(moved, settings=_no_router(tmp_path))
    data = outcome.data
    assert isinstance(data, ApplyReviewData)
    assert (data.step, sorted(data.changed)) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pcb", "p.kicad_pro"])
    assert (other / "p.kicad_pcb").read_text(encoding="utf-8").count("(at 11 10)") == 1


def test_inputs_are_checked_before_accept_and_before_a_trimmed_list_is_judged(tmp_path: Path) -> None:
    """A changed board refuses every path: no re-judge is stored for it and nothing is accepted on it."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    pcb.write_bytes(pcb.read_bytes() + b"\n")
    assert _apply(proposal, _no_router(tmp_path)).step is ApplyStep.INPUTS_CHANGED
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.INPUTS_CHANGED
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


@pytest.mark.parametrize("accept", [False, True], ids=["rejudge", "accept"])
def test_a_project_file_added_since_the_review_is_named_on_every_path(tmp_path: Path, accept: bool) -> None:
    """A re-judge would read the new rules file, so --accept would refuse it as stored-changed after every re-judge:
    it is named up front instead, and no re-judge is stored."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    pcb.with_suffix(".kicad_dru").write_text("(version 1)\n", encoding="utf-8")
    data = _apply(proposal, _no_router(tmp_path), accept=accept)
    assert (data.step, data.changed) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_dru"])
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


def test_a_damaged_proposal_is_an_input_error(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    (proposal.folder / PROPOSAL_REPORT).write_text("{", encoding="utf-8")
    with pytest.raises(InputError):
        apply_review(proposal.folder, settings=_no_router(tmp_path))


# -- trimmed: judged again and stored first, written only by --accept ---------------------------------------------


@pytest.mark.os_posix
def test_a_trimmed_list_is_judged_again_and_stored_and_the_board_is_not_written(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.trimmed, data.calls, data.write) == (ApplyStep.REJUDGED, True, 1, None)
    assert pcb.read_bytes() == before
    expected = judge_again(read_inputs(pcb), [R2_IN], settings=_settings(tmp_path))
    assert expected.trail is not None
    assert (data.before, data.cumulative) == (expected.trail.before, list(expected.trail.cumulative))
    assert data.after == expected.trail.cumulative[-1] != proposal.report.after
    stored = read_rejudged(proposal)
    assert stored is not None
    assert data.rejudged == str(stored.board) == str(proposal.folder / REJUDGED_FOLDER / pcb.name)
    assert stored.board.read_text(encoding="utf-8") == expected.text
    assert stored.record.changes_sha256 == hashlib.sha256(encode_changes([R2_IN])).hexdigest()
    assert stored.record.board_sha256 == hashlib.sha256(stored.board.read_bytes()).hexdigest()
    assert stored.record.inputs == proposal.report.inputs
    assert (stored.record.before, stored.record.after) == (data.before, data.after)
    assert data.labels is not None and data.labels.unchanged == []


#: The netlist's blocks of the four-part board: R1 and R3 on the left, R2 and R4 on the right.
SIDES = {"R1": "left", "R2": "right", "R3": "left", "R4": "right"}

#: Block ``right`` 20 mm left, then the left parts 5 mm right: each call takes airwire off both nets.
RIGHT_IN = ChangeCall(moves=(BlockMoveInput(block="right", shift=(-20.0, 0.0)),))
LEFT_IN = ChangeCall(moves=(BlockMoveInput(parts=("R1", "R3"), shift=(5.0, 0.0)),))


@pytest.mark.os_posix
def test_a_trimmed_list_moves_a_block_by_its_name_through_the_netlist_the_review_read(tmp_path: Path) -> None:
    """The change list keeps the block's name; judged again, the name takes the parts the netlist puts in it."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb, (RIGHT_IN, LEFT_IN), netlist=netlist_file(pcb.with_suffix(".net"), SIDES))
    assert proposal.changes == (RIGHT_IN, LEFT_IN)
    _trim(proposal, [RIGHT_IN])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.misfits) == (ApplyStep.REJUDGED, [])
    stored = read_rejudged(proposal)
    assert stored is not None
    placed = {
        fp.reference: (fp.position.x, fp.position.y)
        for fp in read_board(stored.board.read_text(encoding="utf-8")).footprints
    }
    assert placed == {"R1": (10, 10), "R2": (20, 10), "R3": (10, 30), "R4": (20, 30)}


@pytest.mark.os_posix
def test_a_trimmed_list_is_judged_with_the_roles_file_the_review_read_and_records_it(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b", roles='[blocks]\nR1 = "one"\n')
    proposal = proposal_beside(pcb, roles=pcb.parent / "roles.toml")
    _trim(proposal, [R2_IN])
    assert _apply(proposal, _settings(tmp_path)).step is ApplyStep.REJUDGED
    stored = read_rejudged(proposal)
    assert stored is not None
    assert stored.record.inputs == proposal.report.inputs
    assert [entry.name for entry in stored.record.inputs] == ["p.kicad_pcb", "p.kicad_pro", "roles.toml"]
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.WRITTEN


@pytest.mark.os_posix
def test_accept_writes_exactly_the_stored_re_judged_board(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R4_IN])
    judged = _apply(proposal, _settings(tmp_path))
    stored = (proposal.folder / REJUDGED_FOLDER / pcb.name).read_bytes()
    data = _apply(proposal, _no_router(tmp_path), accept=True)
    assert (data.step, data.trimmed, data.rejudged) == (ApplyStep.WRITTEN, True, judged.rejudged)
    assert pcb.read_bytes() == stored != before
    assert (data.before, data.after, data.cumulative) == (judged.before, judged.after, judged.cumulative)
    assert data.write is not None and data.write.verdict == "allow_with_backup"


@pytest.mark.os_posix
def test_accept_twice_is_refused_the_second_time_as_the_board_changed(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.WRITTEN
    written = pcb.read_bytes()
    second = _apply(proposal, _no_router(tmp_path), accept=True)
    assert (second.step, second.changed) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pcb"])
    assert pcb.read_bytes() == written


def test_accept_with_no_re_judge_stored_is_refused(tmp_path: Path) -> None:
    """Untrimmed or trimmed, ``--accept`` writes only a stored re-judge: without one it writes nothing."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.NOTHING_TO_ACCEPT
    _trim(proposal, [R2_IN])
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.NOTHING_TO_ACCEPT
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_accept_after_changes_json_changed_again_is_refused(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    _trim(proposal, [R4_IN])
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.CHANGED_AGAIN
    assert pcb.read_bytes() == before
    _trim(proposal, [R2_IN])
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.WRITTEN


@pytest.mark.os_posix
def test_a_stored_re_judge_changed_since_is_not_accepted(tmp_path: Path) -> None:
    """Its board edited, or its record naming other inputs than the review's: neither is what was judged."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    board = proposal.folder / REJUDGED_FOLDER / pcb.name
    stored = board.read_bytes()
    board.write_bytes(stored + b"\n")
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.STORED_CHANGED
    board.write_bytes(stored)
    record_file = proposal.folder / REJUDGED_FOLDER / REJUDGED_RECORD
    record = RejudgedRecord.model_validate_json(record_file.read_bytes())
    other = (*record.inputs, InputFile(name="extra.toml", sha256="0" * 64))
    record_file.write_text(record.model_copy(update={"inputs": other}).model_dump_json(), encoding="utf-8")
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.STORED_CHANGED
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_a_damaged_re_judge_record_is_an_input_error(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    (proposal.folder / REJUDGED_FOLDER / REJUDGED_RECORD).write_text('{"routed": "no"}', encoding="utf-8")
    with pytest.raises(InputError):
        apply_review(proposal.folder, settings=_no_router(tmp_path), accept=True)


@pytest.mark.os_posix
def test_a_reordered_list_is_judged_again_in_its_new_order(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R4_IN, R2_IN])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.trimmed, data.calls) == (ApplyStep.REJUDGED, True, 2)
    assert data.cumulative[0] != proposal.report.cumulative[0]
    assert data.after == proposal.report.after


def _airwires(keys: Sequence[BoardKey | None]) -> list[float]:
    """Each placement key's airwire length, mm."""
    lengths: list[float] = []
    for key in keys:
        assert isinstance(key, PlacementKeyData), key
        lengths.append(key.airwire_mm)
    return lengths


@pytest.mark.os_posix
def test_a_list_better_as_a_whole_is_stored_though_one_of_its_calls_made_it_worse(tmp_path: Path) -> None:
    """User decision: the list is judged as a whole, with no gate per call. R2 in takes 20 mm of airwire off,
    R4 out puts 5 mm back: 60 -> 40 -> 45 mm, better than the board as it is, so it is stored."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN, R4_OUT])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.calls) == (ApplyStep.REJUDGED, 2)
    assert _airwires([data.before, *data.cumulative]) == [60.0, 40.0, 45.0]
    assert data.after == data.cumulative[-1]
    assert read_rejudged(proposal) is not None
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
@pytest.mark.parametrize(
    ("calls", "lengths"),
    [((R4_OUT,), [60.0, 65.0]), ((R2_IN, R2_OUT), [60.0, 40.0, 60.0])],
    ids=["ends-worse", "ends-equal"],
)
def test_a_list_that_ends_no_better_shows_its_keys_and_stores_nothing(
    tmp_path: Path, calls: tuple[ChangeCall, ...], lengths: list[float]
) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, calls)
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.calls, data.rejudged, data.labels) == (ApplyStep.NOT_BETTER, len(calls), None, None)
    assert _airwires([data.before, *data.cumulative]) == lengths
    assert data.after == data.cumulative[-1]
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_an_unrouted_list_that_ends_with_a_part_on_another_shows_its_key_names_it_and_stores_nothing(
    tmp_path: Path,
) -> None:
    """User decision: a list ending with any part that does not fit is not stored, routed or not. R3 and R4 overlap on
    the board as given; the list clears them and puts R2 on R1 instead: the key is better (one overlap either way,
    25 mm less airwire), yet R2 does not fit."""
    folder = tmp_path / "b"
    folder.mkdir()
    pcb = folder / "p.kicad_pcb"
    parts = (("R1", 10, "A", 10), ("R2", 40, "A", 10), ("R3", 10, "B", 30), ("R4", 12, "B", 30))
    pcb.write_text(board(*(part(ref, x, y, pad("1", 0, 0, net)) for ref, x, net, y in parts)), encoding="utf-8")
    pcb.with_suffix(".kicad_pro").write_text("{}\n", encoding="utf-8")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb, (R2_IN,))
    moves = (PartMoveInput(reference="R2", shift=(-28.0, 0.0)), PartMoveInput(reference="R4", shift=(3.0, 0.0)))
    _trim(proposal, [ChangeCall(moves=moves)])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.misfits, data.rejudged, data.labels) == (ApplyStep.NOT_BETTER, ["R2"], None, None)
    assert _airwires([data.before, *data.cumulative]) == [32.0, 7.0], "the key alone would have stored it"
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert pcb.read_bytes() == before


def _routed_proposal(pcb: Path, calls: Sequence[ChangeCall]) -> Proposal:
    """A proposal of the four-part board with one track drawn, so routed, as a review of it would record one."""
    pcb.write_text(pcb.read_text(encoding="utf-8").rsplit(")", 1)[0] + TRACK + ")\n", encoding="utf-8")
    return proposal_of(pcb, calls)


TRACK = '\t(segment (start 10 10) (end 20 10) (width 0.25) (layer "F.Cu") (net "A"))\n'

#: R2 onto R1: a part that does not fit.
R2_ON_R1 = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(-30.0, 0.0)),))

#: R2 off R1 again, to where :data:`R2_IN` puts it.
R2_OFF_R1 = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(10.0, 0.0)),))


@pytest.mark.os_posix
def test_a_report_that_calls_a_routed_board_unrouted_is_refused_before_anything_is_judged(tmp_path: Path) -> None:
    """report.json is no input the sha256 check covers: whether the board is routed is read from the board itself,
    so a hand-set routed false cannot have a routed board judged by its placement key and stored with stale tracks."""
    pcb = four_board(tmp_path / "b")
    proposal = _routed_proposal(pcb, (R2_IN,))
    report = json.loads((proposal.folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    key = PlacementKeyData.of(PlacementKey(0, 0, 0, 0, 1.0)).model_dump()
    edited = {**report, "routed": False, "before": key, "after": key, "cumulative": [key]}
    (proposal.folder / PROPOSAL_REPORT).write_text(json.dumps(edited), encoding="utf-8")
    _trim(proposal, [R4_IN])
    with pytest.raises(InputError, match="routed is false, but the board holds a track or a via"):
        apply_review(proposal.folder, settings=_settings(tmp_path))
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


def _rejudged(tmp_path: Path, proposal: Proposal, calls: Sequence[ChangeCall]) -> ApplyReviewData:
    """``calls`` written to the routed ``proposal``'s ``changes.json`` and judged again with the stand-in router."""
    _trim(proposal, calls)
    return _apply(proposal, _settings(tmp_path))


@pytest.mark.os_posix
def test_a_part_an_earlier_call_left_on_another_is_named_after_a_later_call_that_moves_others(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb, (R2_IN, R4_IN))
    onto_r1 = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(-28.0, 0.0)),))
    _trim(proposal, [onto_r1, R4_IN])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.misfits) == (ApplyStep.NOT_BETTER, ["R2"])
    assert pcb.read_bytes() == before


def _undone_nets(log: Path) -> list[list[str]]:
    """The nets of each router run that deleted routing (a part routed again starts with one), in order."""
    runs = [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    undone = [argv[argv.index("--nets") + 1 :] for argv in runs if "--undo" in argv and "--nets" in argv]
    return [list(itertools.takewhile(lambda arg: not arg.startswith("--"), nets)) for nets in undone]


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_routed_list_is_moved_whole_then_routed_once_and_judged_by_one_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "router.jsonl"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    pcb = four_board(tmp_path / "b")
    proposal = _routed_proposal(pcb, (R2_IN,))
    data = _rejudged(tmp_path, proposal, [R4_IN, R2_IN])
    undone = _undone_nets(log)
    assert len(undone) == 1, f"one reroute of every moved part, not one per call: {undone}"
    assert {"A", "B"} <= set(undone[0]), "R4's net B and R2's net A, both moved parts"
    assert data.after is not None
    assert (data.cumulative, data.misfits) == ([data.after], [])
    assert data.step in {ApplyStep.REJUDGED, ApplyStep.NOT_BETTER}


#: R2 (40, 10) and R4 (40, 30) moved as one group 20 mm left: each of nets A and B loses 20 mm of airwire.
RIGHT_PARTS_IN = ChangeCall(moves=(BlockMoveInput(parts=("R2", "R4"), shift=(-20.0, 0.0)),))


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_routed_block_entry_routes_every_part_of_the_block_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "router.jsonl"
    monkeypatch.setenv("FAKE_KRT_LOG", str(log))
    pcb = four_board(tmp_path / "b")
    proposal = _routed_proposal(pcb, (R2_IN,))
    data = _rejudged(tmp_path, proposal, [RIGHT_PARTS_IN])
    undone = _undone_nets(log)
    assert len(undone) == 1, undone
    assert set(undone[0]) == {"A", "B"}, "R2's net A and R4's net B: both parts of the block"
    assert (data.cumulative, data.misfits) == ([data.after], [])


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_routed_list_whose_overlap_a_later_call_clears_is_routed_and_judged(tmp_path: Path) -> None:
    """The overlap R2_ON_R1 leaves is gone after R2_OFF_R1: only the end result is judged."""
    pcb = four_board(tmp_path / "b")
    proposal = _routed_proposal(pcb, (R2_IN,))
    data = _rejudged(tmp_path, proposal, [R2_ON_R1, R2_OFF_R1])
    assert data.after is not None
    assert (data.cumulative, data.misfits) == ([data.after], [])
    assert data.step in {ApplyStep.REJUDGED, ApplyStep.NOT_BETTER}


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_routed_list_that_ends_with_a_part_that_does_not_fit_shows_its_key_names_it_and_stores_nothing(
    tmp_path: Path,
) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = _routed_proposal(pcb, (R2_IN,))
    before = pcb.read_bytes()
    data = _rejudged(tmp_path, proposal, [R4_IN, R2_ON_R1])
    assert (data.step, data.misfits, data.calls, data.rejudged) == (ApplyStep.NOT_BETTER, ["R2"], 2, None)
    assert data.before is not None
    assert data.after is not None, "the end result is routed and its key shown"
    assert data.cumulative == [data.after]
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_an_emptied_list_is_answered_empty_and_drops_a_stored_re_judge(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    _trim(proposal, [])
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.trimmed, data.calls) == (ApplyStep.EMPTY, True, 0)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.NOTHING_TO_ACCEPT
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_a_list_judged_not_better_drops_the_re_judge_an_earlier_call_stored(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    _trim(proposal, [R4_OUT])
    assert _apply(proposal, _settings(tmp_path)).step is ApplyStep.NOT_BETTER
    assert read_rejudged(proposal) is None


@pytest.mark.os_posix
def test_a_call_edited_to_name_a_part_the_board_lacks_is_an_input_error_and_stores_nothing(tmp_path: Path) -> None:
    """changes.json is the user's to edit: a reference typed wrong is refused by the judge, never applied in part."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN, ChangeCall(moves=(PartMoveInput(reference="R9", shift=(1.0, 0.0)),))])
    with pytest.raises(InputError, match="R9"):
        apply_review(proposal.folder, settings=_settings(tmp_path))
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert pcb.read_bytes() == before


def test_an_unrouted_trimmed_list_is_judged_again_without_a_router_build(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    data = _apply(proposal, _no_router(tmp_path))
    assert data.step is ApplyStep.REJUDGED
    assert (proposal.folder / REJUDGED_FOLDER / pcb.name).is_file()


# -- the command line ---------------------------------------------------------------------------------------------


def _cli(*args: str) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(cli, ["board", "apply-review", *args, "--json-bare"], obj=build_testing)
    reply: dict[str, Any] = json.loads(result.stdout)
    return result.exit_code, reply


def test_the_cli_exits_0_when_written_1_for_every_other_answer_and_2_for_a_damaged_proposal(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    code, reply = _cli(str(proposal.folder), "--accept")
    assert (code, reply["step"]) == (1, "nothing-to-accept")
    code, reply = _cli(str(proposal.folder))
    assert (code, reply["step"]) == (0, "written")
    code, reply = _cli(str(proposal.folder))
    assert (code, reply["step"], reply["changed"]) == (1, "inputs-changed", ["p.kicad_pcb"])
    (proposal.folder / PROPOSAL_CHANGES).write_text("[", encoding="utf-8")
    code, reply = _cli(str(proposal.folder))
    assert (code, reply["type"]) == (2, "InputError")


@pytest.mark.os_posix
@pytest.mark.kicad
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
@pytest.mark.parametrize("locked", [True, False], ids=["locked", "unlocked"])
def test_a_routed_list_judged_again_names_the_net_the_user_locked(tmp_path: Path, *, locked: bool) -> None:
    pcb = four_board(tmp_path / "b")
    track = TRACK.replace(" (layer", " (locked yes) (layer") if locked else TRACK
    pcb.write_text(pcb.read_text(encoding="utf-8").rsplit(")", 1)[0] + track + ")\n", encoding="utf-8")
    proposal = proposal_of(pcb, (R4_IN,))
    _trim(proposal, [R2_IN])
    outcome = apply_review(proposal.folder, settings=_settings(tmp_path))
    assert [entry.what for entry in outcome.skipped] == (["net A"] if locked else [])
