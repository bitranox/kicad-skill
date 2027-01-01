"""The texts of a request and the reference labels of a board, placed so that no two of them meet.

The labels give way: a label under a new text goes to the next free spot at its own part, turned, then smaller. The
texts leave each label one of the places it can go to. Where that is not enough because two labels want the same place,
the one that got none claims a narrower choice, at last the place it would have without the texts, and the texts are
placed again round it. A text that finds no place then stays off that side, and the plan names the label it met. Only
the name of a pin wins over a label there: the label is hidden (:mod:`kicad_skill.domain.pcb.names_over_labels`).

:func:`place_texts_and_labels` asks for the spots exactly as ``board place-labels`` does, so that command finds every
label a spot afterwards. A label without a spot even on a board without the texts stays where it is, and the texts keep
off it. What the plan is does not follow from where the labels stand now, but for those, so a second run finds the same
although the first moved labels. One case is left: a label the last claim of :func:`_claims` could not help either.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_texts import HeldLabel, TextPlacer
from kicad_skill.domain.pcb.connectors import is_looked_for
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.names_over_labels import names_first
from kicad_skill.domain.pcb.silk import LabelPlaces
from kicad_skill.domain.pcb.silk_label import Printed, SilkLabel, crowded
from kicad_skill.domain.pcb.text_print import with_hidden_references
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from kicad_skill.domain.pcb.board_texts import TextPlan
    from kicad_skill.domain.pcb.names_over_labels import HiddenLabel
    from kicad_skill.domain.pcb.silk import LabelSpot, SilkLimits
    from kicad_skill.domain.pcb.text_request import TextsRequest

__all__ = ["TextsAndLabels", "place_texts_and_labels"]


@dataclass(frozen=True)
class TextsAndLabels:
    """The places of the texts, and the board with the labels moved or hidden that were in their way.

    Attributes:
        plan: the texts.
        text: the board, without the texts.
        moved: the references of the labels moved.
        hidden: the labels hidden for the name of a pin.
    """

    plan: TextPlan
    text: str
    moved: tuple[str, ...]
    hidden: tuple[HiddenLabel, ...] = ()


def place_texts_and_labels(
    text: str, request: TextsRequest, limits: SilkLimits, *, relaxed: Sequence[SilkLimits] = ()
) -> TextsAndLabels:
    """The places for ``request`` on the board ``text``, which holds none of an earlier run.

    Args:
        text: the board.
        request: the texts.
        limits: the board's silkscreen rules.
        relaxed: the limits a label falls back on, as for :class:`~kicad_skill.domain.pcb.silk.LabelPlaces`.

    Raises:
        TextsError: the request cannot be done on this board (every reason named).
        BoardGeometryError, FrameError: the text is not a board, or a number in it is not one.
    """
    board = read_board(text)
    # Labels are told apart by their reference, so those of parts that share one stay where they are.
    names = Counter(part.reference for part in board.footprints)
    shared = {ref for ref, parts in names.items() if parts > 1}
    texts = TextPlacer(board, spans(text), request, limits)

    def place(hidden: frozenset[str]) -> TextsAndLabels:
        bare = with_hidden_references(text, hidden)
        return _side_by_side(texts, LabelPlaces(bare, limits=limits, relaxed=relaxed, refs=names.keys() - shared))

    looked_for = {part.reference for part in board.footprints if is_looked_for(part)}
    found = names_first(place, never=shared, looked_for=looked_for)
    return replace(found.board, hidden=found.hidden)


def _side_by_side(texts: TextPlacer, labels: LabelPlaces) -> TextsAndLabels:
    """The texts where they leave each of ``labels`` a place, and the labels out of their way."""
    limits = labels.limits
    # Judged at the smallest size: a label an earlier run shrank must not lose its claim to a spot.
    alone = labels.spots(Printed(), smallest=True)
    held = [HeldLabel(ref, labels.places(ref)) for ref in alone]
    held += [HeldLabel(ref, (label,)) for ref, label in labels.standing.items() if ref not in alone]
    held += [HeldLabel(ref, (label,)) for ref, label in labels.fixed]
    while True:
        plan = texts.plan(held)
        printed = _printed(plan, limits)
        # Each round claims a place not claimed before, each label at most four, so this ends.
        lost = [ref for ref in labels.without_spot(printed) if ref in alone]
        if not (claims := _claims(lost, held, alone, labels)):
            break
        held += claims
    spots = labels.spots(printed)
    moving = _in_the_way(labels.standing, spots, printed, limits.clearance)
    done = labels.placed({ref: spots[ref] for ref in moving})
    return TextsAndLabels(plan, done.text, tuple(moving))


def _claims(
    lost: Sequence[str], held: Sequence[HeldLabel], alone: Mapping[str, LabelSpot], labels: LabelPlaces
) -> list[HeldLabel]:
    """What the ``lost`` labels claim from the next round on; nothing when none is lost.

    First one of the places that crowd no other label where that stands without texts; then the one it has itself
    without texts, then every label its own, and at last the place where the lost ones stand now.
    """
    if not lost:
        return []
    clearance = labels.limits.clearance

    def beside_the_others(ref: str) -> tuple[SilkLabel, ...]:
        others = [spot.label for other, spot in alone.items() if other != ref]
        return tuple(
            place
            for place in labels.places(ref)
            if not any(crowded(place, other, clearance=clearance) for other in others)
        )

    claims: tuple[dict[str, tuple[SilkLabel, ...]], ...] = (
        {ref: places for ref in lost if (places := beside_the_others(ref))},
        {ref: (alone[ref].label,) for ref in lost},
        {ref: (spot.label,) for ref, spot in alone.items()},
        {ref: (labels.standing[ref],) for ref in lost},
    )
    for wanted in claims:
        if new := [claim for ref, places in wanted.items() if (claim := HeldLabel(ref, places)) not in held]:
            return new
    return []


def _printed(plan: TextPlan, limits: SilkLimits) -> Printed:
    texts = (*plan.texts, *(plan.table.texts if plan.table is not None else ()))
    labels = (SilkLabel(text.ink, limits.min_height, text.angle == 0, text.side) for text in texts)
    return Printed(tuple(labels), ((plan.table.side, plan.table.box),) if plan.table is not None else ())


def _in_the_way(
    standing: Mapping[str, SilkLabel], spots: Mapping[str, LabelSpot], printed: Printed, clearance: float
) -> list[str]:
    """The labels that have to move to their ``spots``: those the texts meet, and those these meet there in turn."""
    moving = [ref for ref, label in standing.items() if ref in spots and printed.crowds(label, clearance=clearance)]
    for ref in moving:  # grows while it is read
        there = spots[ref].label
        moving += _met(there, {other: label for other, label in standing.items() if other not in moving}, clearance)
    return [ref for ref in standing if ref in moving]


def _met(label: SilkLabel, standing: Mapping[str, SilkLabel], clearance: float) -> Collection[str]:
    return [ref for ref, other in standing.items() if crowded(label, other, clearance=clearance)]
