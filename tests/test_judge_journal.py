"""The one journal reader both reviews use: which judge calls count, which are kept, and what it holds meanwhile.

The envelopes are what a judge command appends to the journal, built here from a small data model of the test's
own (a workspace, a kept flag, a payload), so the reader's rules are pinned apart from either review's model. The
memory tests write a real journal file and stream it through :func:`iter_journal`.
"""

from __future__ import annotations

import json
import tracemalloc
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.operations.judge_journal import FirstKept, JudgeCalls, LowestKept, read_judge_calls
from kicad_skill.adapters.operations.llm_runner import TARGET_CHARS, JournalEnvelope, iter_journal

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

COMMAND = "test judge"
HERE = "/work/here"


class _Judged(BaseModel, frozen=True):
    """A judge call's data as the test journals it."""

    where: str
    kept: bool
    item: int
    payload: tuple[int, ...] = ()


def _envelope(item: int, *, kept: bool = True, answer: str | None = "yes", where: str = HERE) -> JournalEnvelope:
    data = _Judged(where=where, kept=kept, item=item).model_dump()
    return JournalEnvelope.model_validate({"command": COMMAND, "answer": answer, "data": data})


def _failed(message: str, kind: str = "InputError") -> JournalEnvelope:
    return JournalEnvelope.model_validate({"command": COMMAND, "error": {"type": kind, "message": message}})


def _calls(envelopes: Iterable[JournalEnvelope], policy: FirstKept[int] | LowestKept[int]) -> JudgeCalls[int]:
    return read_judge_calls(
        envelopes,
        model=_Judged,
        ours=lambda data: data.where == HERE,
        kept=lambda data: data.item if data.kept else None,
        policy=policy,
    )


def test_a_call_counts_unless_it_names_another_workspace_and_is_kept_only_when_it_said_yes_and_kept() -> None:
    envelopes = [
        _envelope(1),
        _envelope(2, where="/work/proposals"),  # the agent's own setup: not counted at all
        _envelope(3, kept=False),
        _envelope(4, answer="no"),  # kept in its data, but the call said no
        JournalEnvelope.model_validate({"command": COMMAND, "answer": "yes", "data": {"other": 1}}),
        _failed("no setup"),
        _envelope(5),
    ]
    calls = _calls(envelopes, FirstKept(limit=10))
    assert (calls.judged, calls.kept, calls.kept_count) == (6, (1, 5), 2)
    assert (calls.errored, calls.first_error, calls.none_ran) == (1, "InputError: no setup", False)


def test_the_first_kept_policy_holds_the_first_calls_and_counts_every_kept_one() -> None:
    calls = _calls((_envelope(i) for i in range(7)), FirstKept(limit=3))
    assert (calls.judged, calls.kept, calls.kept_count) == (7, (0, 1, 2), 7)


def _even_ranked_by_tens(item: int) -> tuple[int, ...]:
    return (item // 10,)


def test_the_lowest_kept_policy_holds_the_accepted_call_of_lowest_rank_the_later_of_equal_ranks() -> None:
    lowest = LowestKept[int](accepts=lambda item: item % 2 == 0, rank=_even_ranked_by_tens)
    envelopes = [_envelope(24), _envelope(12), _envelope(36), _envelope(5), _envelope(14), _envelope(2, kept=False)]
    calls = _calls(envelopes, lowest)
    assert (calls.kept, calls.kept_count) == ((14,), 5), "12 beats 24 and 36 though journaled between; 14 ties it"
    assert _calls([_envelope(5)], lowest).kept == ()


def test_errors_are_counted_and_the_first_one_kept_cut_to_a_target_s_length() -> None:
    envelopes = [_failed("x" * (3 * TARGET_CHARS)), _failed("second", kind="")]
    calls = _calls(envelopes, FirstKept(limit=1))
    assert (calls.judged, calls.errored, calls.none_ran) == (2, 2, True)
    assert calls.first_error == ("InputError: " + "x" * TARGET_CHARS)[:TARGET_CHARS]
    assert _calls([_failed("only the message", kind="")], FirstKept(limit=1)).first_error == "only the message"


def test_no_call_is_not_none_ran() -> None:
    calls = _calls([], FirstKept(limit=1))
    assert (calls.judged, calls.kept, calls.kept_count, calls.errored, calls.none_ran) == (0, (), 0, 0, False)


def _journal(path: Path, calls: int) -> Path:
    """A journal of ``calls`` kept judge calls, each carrying 20,000 numbers, among the agent's reading calls."""
    with path.open("w", encoding="utf-8") as journal:
        for item in range(calls):
            data = _Judged(where=HERE, kept=True, item=item, payload=tuple(range(20_000))).model_dump()
            journal.write(json.dumps({"command": COMMAND, "answer": "yes", "data": data}) + "\n")
            journal.write(json.dumps({"command": "test read", "answer": "yes", "data": {}}) + "\n")
    return path


def _peak(path: Path, policy: FirstKept[int] | LowestKept[int]) -> int:
    tracemalloc.start()
    try:
        calls = _calls(iter_journal(path, commands=(COMMAND,)), policy)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert calls.kept_count == sum(1 for line in path.open(encoding="utf-8") if COMMAND in line)
    return peak


def test_reading_the_journal_holds_no_more_for_many_calls_than_for_few(tmp_path: Path) -> None:
    few, many = _journal(tmp_path / "few.jsonl", 5), _journal(tmp_path / "many.jsonl", 40)
    for policy in (FirstKept[int](limit=3), LowestKept[int](accepts=lambda item: item >= 0, rank=lambda _: (0,))):
        grown = _peak(many, policy) - _peak(few, policy)
        assert grown < 256 << 10, (policy, grown)  # one envelope of 20,000 numbers parses to about 1.3 MB
