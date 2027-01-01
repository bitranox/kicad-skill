"""The errors of a DRC by the things they lie between, so that those of two boards can be told apart.

KiCad's own UUIDs do not tell them: an item without one gets another at every save, and copper laid anew is new.

- A part is told by its reference; where another part has the same one, or it has none, by its UUID.
- A pad is told by its part, its number and its place in the part; a text by its part, its layer and its words; a
  drawing or a rule area by its part, or the board, and its shape.
- A track, a via or a poured zone is told by all that is written of it: laid anew elsewhere it is another one.

An error that is there more often than before counts as another one.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, NamedTuple, TypeAlias

from kicad_skill.domain.check.report import Severity
from kicad_skill.domain.pcb.frame import child, layer
from kicad_skill.domain.pcb.owned_groups import members_named
from kicad_skill.domain.pcb.screw_rings import is_ring_group
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from kicad_skill.adapters.operations.routing_results import DrcSummary
    from kicad_skill.domain.check.report import DrcReport, ReportItem, Violation
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "SILK_OVERLAP",
    "BoardError",
    "BoardItem",
    "CheckedBoard",
    "ErrorKey",
    "board_errors",
    "drc_loss",
    "first_few",
    "more_of_a_type",
    "named_errors",
    "new_errors",
    "other_errors",
]

SILK_OVERLAP = "silk_overlap"
#: The errors that come of where the parts and their print lie. What else the DRC says of texts (their size, a mirrored
#: one, one on the edge's layer) no placement changes, and the last check counts it.
_PRINT_TYPES = (SILK_OVERLAP, "silk_over_copper", "silk_edge_clearance")
_NAMED = 5  # so many errors a reason names; the rest is counted
#: Copper of the board alone; a zone is some as well, unless it is a rule area. Copper drawn in a part is the part's.
_LAID = ("segment", "arc", "via", "group", "generated")
_EDGE = "Edge.Cuts"
#: Where the words of a text stand in its item: ``(gr_text "words" ...)``, ``(fp_text user "words" ...)``.
_TEXT_AT = {"property": 2, "fp_text": 2, "gr_text": 1, "fp_text_box": 1, "gr_text_box": 1}
_NOT_ITS_OWN = ("uuid", "filled_polygon")
_SHAPE_NAMES = {"rect": "rectangle", "poly": "polygon"}

#: The type of a DRC error and the keys of its items, sorted: the same on two boards of the same parts.
ErrorKey: TypeAlias = tuple[str, ...]


class BoardItem(NamedTuple):
    """One thing of a board that a report can name.

    Attributes:
        key: the same on two boards of the same parts.
        name: for people.
        stands: it is print or what print lies on, and no step after the placement moves it, takes it away or draws it.
        given: it is of the parts, the print or the outline; no step lays it as copper or as part of a screw ring.
    """

    key: str
    name: str
    stands: bool = False
    given: bool = False


class BoardError(NamedTuple):
    """A DRC error by its type and the items KiCad names for it."""

    kind: str
    items: tuple[BoardItem, ...]

    @property
    def key(self) -> ErrorKey:
        """What tells it on another board of the same parts; KiCad names the items in any order."""
        return (self.kind, *sorted(item.key for item in self.items))

    @property
    def is_given(self) -> bool:
        """Every item of it is of the parts, the print or the outline."""
        return bool(self.items) and all(item.given for item in self.items)

    @property
    def is_print(self) -> bool:
        """It is one of the print that stands (see the module text)."""
        return self.kind in _PRINT_TYPES and bool(self.items) and all(item.stands for item in self.items)

    def __str__(self) -> str:
        between = " and ".join(item.name or "an item without a name" for item in self.items)
        return f"{between} ({self.kind})" if between else self.kind


def board_errors(text: str, report: DrcReport) -> list[BoardError]:
    """Every violation of ``report`` the project rates as an error."""
    return named_errors(text, [one for one in report.violations if one.severity is Severity.ERROR])


def new_errors(found: Iterable[BoardError], before: Mapping[ErrorKey, int]) -> list[BoardError]:
    """Those of ``found`` that are not among the errors ``before``, which says how often each key was there.

    The caller chooses what counts as there before: every error of that board, or only those a new routing keeps.
    """
    left, new = Counter(before), list[BoardError]()
    for one in found:
        if left[one.key] > 0:
            left[one.key] -= 1
        else:
            new.append(one)
    return new


def more_of_a_type(before: Mapping[str, int], after: Mapping[str, int]) -> list[str]:
    """What there are more errors of than before, by KiCad's type: fewer of one type make up for none of another.

    Example:
        >>> more_of_a_type({"clearance": 3}, {"clearance": 1, "shorting_items": 1})
        ['1 shorting_items errors, the board had 0']
    """
    return [
        f"{count} {kind} errors, the board had {before.get(kind, 0)}"
        for kind, count in sorted(after.items())
        if count > before.get(kind, 0)
    ]


def drc_loss(before: DrcSummary, after: DrcSummary) -> str:
    """What a board whose DRC is ``after`` leaves more of than it had ``before``; ``""`` when it is as good."""
    more = more_of_a_type(before.errors_by_type, after.errors_by_type)
    if after.unconnected <= before.unconnected and not more:
        return ""
    counts = (
        f"{after.unconnected} unconnected and {after.errors} errors, the board had {before.unconnected} and "
        f"{before.errors}"
    )
    return f"{counts} ({'; '.join(more)})" if more else counts


class CheckedBoard(NamedTuple):
    """A board as KiCad filled and saved it, and KiCad's DRC of that."""

    text: str
    report: DrcReport


def other_errors(before: CheckedBoard, after: CheckedBoard) -> list[str]:
    """The errors of ``after`` that ``before`` had not between the same items, each with its items and its type."""
    had = Counter(one.key for one in board_errors(before.text, before.report))
    return list(map(str, new_errors(board_errors(after.text, after.report), had)))


def first_few(new: Sequence[BoardError]) -> str:
    """The first of them by name, and how many more there are. Those that read alike are one."""
    told = list(dict.fromkeys(map(str, new)))
    more = f" and {len(told) - _NAMED} more" if len(told) > _NAMED else ""
    return f"{', '.join(told[:_NAMED])}{more}"


def named_errors(text: str, found: Sequence[Violation]) -> list[BoardError]:
    """Each violation by its items; ``text`` is the board the DRC saved, whose UUIDs it names."""
    if not found:
        return []
    known = _board_items(text)

    def item_of(said: ReportItem) -> BoardItem:
        item = known.get(said.uuid) or BoardItem(said.uuid, said.description)
        # a track or a via has no name but the one KiCad gives it, with its net and its place
        return item if item.given else item._replace(name=said.description or item.name)

    return [BoardError(one.type, tuple(map(item_of, one.items))) for one in found]


def _board_items(text: str) -> dict[str, BoardItem]:
    """Everything on the board and in its parts, and the parts themselves, by UUID."""
    board = spans(text)
    parts = [(item, _reference(item)) for item in board.items if item.head == "footprint"]
    often = Counter(reference for _, reference in parts)
    found: dict[str, BoardItem] = {}
    for item, reference in parts:
        uuid = _word(child(item, "uuid"), 1)
        owner = reference if reference and often[reference] == 1 else uuid or reference
        found[uuid] = BoardItem(f"{owner}|{item.head}", reference or "a part without a name", given=True)
        for part_item in item.items:
            found[_word(child(part_item, "uuid"), 1)] = _board_item(text, part_item, owner, reference)
    rings = members_named(board, is_ring_group)
    for item in board.items:
        if item.head != "footprint" and (uuid := _word(child(item, "uuid"), 1)):
            one = _board_item(text, item, "", "")
            found[uuid] = one._replace(given=False) if uuid in rings else one
    found.pop("", None)  # what has no UUID, as the head of the file, is no item a report names
    return found


def _reference(part: Span) -> str:
    return next((_word(item, 2) for item in part.items if _is_reference(item)), "")


def _is_reference(item: Span) -> bool:
    return item.head == "property" and _word(item, 1) == "Reference"


def _word(item: Span | None, index: int) -> str:
    return item.items[index].text if item is not None and len(item.items) > index else ""


def _board_item(text: str, item: Span, owner: str, reference: str) -> BoardItem:
    """A text is told by what it says, for the label run moves it; a drawing by its shape in its part's own frame.

    A pad is told by its number and its place in that frame: its angle is the board's, so turning the part changes it.
    """
    of = f" of {reference}" if reference else ""
    if item.head == "pad":
        number, at = _word(item, 1), child(item, "at")
        key = "|".join((owner, item.head, number, _word(at, 1), _word(at, 2)))
        return BoardItem(key, f"pad {number}{of}" if number else f"pad{of}", stands=True, given=True)
    # a drawing on the mask can be the opening of a screw ring, which the vias' step draws anew
    drawn = item.head.startswith(("fp_", "gr_")) and not layer(item).endswith(".Mask")
    says = _TEXT_AT.get(item.head)
    if says is not None:
        words = _word(item, says)
        name = f"name{of}" if _is_reference(item) else f'text "{words}"{of}'
        stands = drawn or (item.head == "property" and not _is_reference(item))
        key = "|".join((owner, item.head, _word(item, 1), layer(item), words))
        return BoardItem(key, name, stands=stands, given=True)
    # how a zone is filled follows from all that lies in it; a zone filled otherwise is the same one
    shape = " ".join(text[part.start : part.end] for part in item.items if part.head not in _NOT_ITS_OWN)
    kind = item.head.partition("_")[2] or item.head
    name = "the edge of the board" if layer(item) == _EDGE and not owner else f"{_SHAPE_NAMES.get(kind, kind)}{of}"
    laid = item.head in _LAID or (item.head == "zone" and child(item, "keepout") is None)
    return BoardItem("|".join((owner, shape)), name, stands=drawn, given=not laid)
