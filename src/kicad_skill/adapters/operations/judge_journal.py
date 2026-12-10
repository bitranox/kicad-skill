"""The judge calls a review reads back from its agent's journal: counted, the first error kept, the kept ones folded.

A review never believes its agent: what its judge kept is read from the journal the judge command appends to,
outside the agent's reach. Both reviews read it the same way (:func:`read_judge_calls`), told apart only by their
data model, which calls are their own (the board copy, the workspace) and what a kept call carries:

* a call whose data reads as the model but names another copy or workspace is not counted at all (one the agent
  set up under ``proposals/`` itself);
* every other call is judged, kept or not; one whose envelope carries an error could not run, and those are
  counted with the first one's error;
* a call is kept when it answered yes and its data says so.

The journal is read as a stream, once: the reader holds the counts, the first error and only the kept calls its
:class:`KeptPolicy` keeps (the first few, :class:`FirstKept`, or the latest one a check accepts,
:class:`LatestKept`), never a list of every call, so a run's length does not decide the memory it takes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from kicad_skill.adapters.operations.llm_runner import TARGET_CHARS, JournalEnvelope, JournalError
from kicad_skill.adapters.operations.results import Answer

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

__all__ = ["FirstKept", "JudgeCalls", "KeptPolicy", "LatestKept", "error_text", "read_judge_calls"]

_K = TypeVar("_K")
_D = TypeVar("_D", bound=BaseModel)


@dataclass(frozen=True)
class JudgeCalls(Generic[_K]):
    """A review's judge calls, as the journal holds them.

    Attributes:
        judged: how many calls the journal holds that did not name another copy or workspace, kept or not.
        kept: the kept calls the review's policy held, in order.
        kept_count: how many calls were kept, held or not.
        errored: how many of the ``judged`` calls could not run: their envelope carries an error.
        first_error: the first such call's error, ``<type>: <message>`` cut to the length a run keeps of a target;
            ``None`` when none could not run.
    """

    judged: int
    kept: tuple[_K, ...]
    kept_count: int
    errored: int = 0
    first_error: str | None = None

    @property
    def none_ran(self) -> bool:
        """Whether there was a call and every one ended in an error: the judge decided nothing."""
        return self.judged > 0 and self.errored == self.judged


class KeptPolicy(Protocol[_K]):
    """Which kept calls a review holds, decided one kept call at a time."""

    def fold(self, held: tuple[_K, ...], kept: _K) -> tuple[_K, ...]:
        """The calls held after ``kept``, given those held before it."""
        ...


@dataclass(frozen=True)
class FirstKept(Generic[_K]):
    """Hold the first ``limit`` kept calls, in order; later ones are only counted.

    Example:
        >>> FirstKept[int](limit=2).fold((1, 2), 3)
        (1, 2)
    """

    limit: int

    def fold(self, held: tuple[_K, ...], kept: _K) -> tuple[_K, ...]:
        """``held`` with ``kept`` after it while fewer than ``limit`` are held."""
        return held if len(held) >= self.limit else (*held, kept)


@dataclass(frozen=True)
class LatestKept(Generic[_K]):
    """Hold the latest kept call ``accepts`` takes; an earlier one stays held while later ones are not taken.

    Example:
        >>> LatestKept[int](accepts=lambda n: n > 0).fold((4,), -1)
        (4,)
    """

    accepts: Callable[[_K], bool]

    def fold(self, held: tuple[_K, ...], kept: _K) -> tuple[_K, ...]:
        """``(kept,)`` when ``accepts`` takes it, else ``held``."""
        return (kept,) if self.accepts(kept) else held


def error_text(error: JournalError) -> str:
    """``<type>: <message>`` (the message alone when the type is empty), cut to :data:`TARGET_CHARS`.

    Example:
        >>> error_text(JournalError(type="InputError", message="no part R9"))
        'InputError: no part R9'
    """
    text = f"{error.type}: {error.message}" if error.type else error.message
    return text[:TARGET_CHARS]


def read_judge_calls(
    envelopes: Iterable[JournalEnvelope],
    *,
    model: type[_D],
    ours: Callable[[_D], bool],
    kept: Callable[[_D], _K | None],
    policy: KeptPolicy[_K],
) -> JudgeCalls[_K]:
    """The judge calls among ``envelopes``, read once in order, and the kept ones ``policy`` holds.

    Args:
        envelopes: the judge command's envelopes, in the order they ran; a stream is read once.
        model: the judge's data model.
        ours: whether a call's data names this review's copy or workspace.
        kept: what a call whose data says it was kept carries; ``None`` when its judge did not keep it.
        policy: which kept calls to hold.
    """
    judged = kept_count = errored = 0
    first_error: str | None = None
    held: tuple[_K, ...] = ()
    for envelope in envelopes:
        try:
            data: _D | None = model.model_validate(envelope.data)
        except ValidationError:
            data = None
        if data is not None and not ours(data):
            continue
        judged += 1
        if envelope.error is not None:
            errored += 1
            first_error = first_error if first_error is not None else error_text(envelope.error)
        if data is not None and envelope.answer is Answer.YES and (item := kept(data)) is not None:
            kept_count += 1
            held = policy.fold(held, item)
    return JudgeCalls(judged=judged, kept=held, kept_count=kept_count, errored=errored, first_error=first_error)
