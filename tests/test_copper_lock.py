"""Locking, unlocking and deleting a board's copper by UUID, checked on written text and through KiCad's own reader."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.pcb.copper_lock import (
    CopperItem,
    CopperKind,
    CopperLockError,
    copper_items,
    delete_copper,
    lock_copper,
    unlock_copper,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from typing import SupportsIndex

#: A KiCad 9 board: a numbered net table, a segment, an arc and a via, one segment locked the KiCad 6 way, a
#: segment with no UUID, and a footprint (not copper) whose UUID a caller might pass by mistake.
BOARD = """(kicad_pcb
\t(net 0 "")
\t(net 1 "GND")
\t(footprint "R" (layer "F.Cu") (uuid "fp1") (at 0 0))
\t(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net 1) (uuid "s1"))
\t(segment locked (start 5 0) (end 5 5) (width 0.25) (layer "F.Cu") (net 1) (uuid "s2"))
\t(arc (start 5 5) (mid 6 6) (end 7 5) (width 0.25) (layer "B.Cu") (net 1) (uuid "a1"))
\t(via (at 7 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1) (uuid "v1"))
\t(segment (start 7 5) (end 9 5) (width 0.25) (layer "B.Cu") (net 1))
)
"""


def _states(text: str) -> dict[str, bool]:
    return {item.uuid: item.locked for item in copper_items(text)}


def test_every_track_arc_and_via_is_listed_in_file_order_with_its_net_and_lock() -> None:
    assert copper_items(BOARD) == (
        CopperItem(CopperKind.SEGMENT, "s1", "GND", locked=False),
        CopperItem(CopperKind.SEGMENT, "s2", "GND", locked=True),
        CopperItem(CopperKind.ARC, "a1", "GND", locked=False),
        CopperItem(CopperKind.VIA, "v1", "GND", locked=False),
        CopperItem(CopperKind.SEGMENT, "", "GND", locked=False),
    )


def test_locking_writes_the_lock_where_kicad_10_does_on_only_the_named_items() -> None:
    locked = lock_copper(BOARD, ["s1", "a1", "v1"])
    assert _states(locked) == {"s1": True, "s2": True, "a1": True, "v1": True, "": False}
    assert '(width 0.25) (locked yes) (layer "F.Cu") (net 1) (uuid "s1")' in locked
    assert '(width 0.25) (locked yes) (layer "B.Cu") (net 1) (uuid "a1")' in locked
    assert '(layers "F.Cu" "B.Cu") (locked yes) (net 1) (uuid "v1")' in locked
    assert locked.replace("(locked yes) ", "") == BOARD


#: A segment and a via as KiCad 10 writes them, one child per line.
KICAD_10 = """(kicad_pcb
\t(segment
\t\t(start 0 0)
\t\t(end 5 0)
\t\t(width 0.25)
\t\t(layer "F.Cu")
\t\t(net "A")
\t\t(uuid "s1")
\t)
\t(via
\t\t(at 5 0)
\t\t(size 0.6)
\t\t(drill 0.3)
\t\t(layers "F.Cu" "B.Cu")
\t\t(net "A")
\t\t(uuid "v1")
\t)
)
"""


def test_a_lock_on_a_board_written_one_child_per_line_gets_a_line_of_its_own_and_unlocking_removes_it() -> None:
    locked = lock_copper(KICAD_10, ["s1", "v1"])
    assert '\t\t(width 0.25)\n\t\t(locked yes)\n\t\t(layer "F.Cu")\n' in locked
    assert '\t\t(layers "F.Cu" "B.Cu")\n\t\t(locked yes)\n\t\t(net "A")\n' in locked
    assert unlock_copper(locked, ["s1", "v1"]) == KICAD_10


def test_locking_an_item_already_locked_writes_no_second_lock() -> None:
    once = lock_copper(BOARD, ["s1"])
    assert lock_copper(once, ["s1", "s2"]) == once


def test_unlocking_takes_away_both_spellings_of_the_lock_and_nothing_else() -> None:
    unlocked = unlock_copper(lock_copper(BOARD, ["s1"]), ["s1", "s2"])
    assert _states(unlocked) == {"s1": False, "s2": False, "a1": False, "v1": False, "": False}
    assert unlocked == BOARD.replace("(segment locked (start 5 0)", "(segment (start 5 0)")


def test_deleting_cuts_the_named_items_locked_ones_included_and_leaves_the_rest_as_written() -> None:
    kept = delete_copper(BOARD, ["s2", "v1"])
    assert [item.uuid for item in copper_items(kept)] == ["s1", "a1", ""]
    assert kept == "".join(line + "\n" for line in BOARD.splitlines() if '"s2"' not in line and '"v1"' not in line)


@pytest.mark.parametrize("change", [lock_copper, unlock_copper, delete_copper])
def test_a_uuid_that_names_no_copper_is_refused_naming_only_it(change: object) -> None:
    assert callable(change)
    with pytest.raises(CopperLockError, match="fp1, nothing") as refused:
        change(BOARD, ["s1", "nothing", "fp1"])
    assert refused.value.unknown == ("fp1", "nothing")


def test_the_empty_uuid_of_an_item_without_one_names_nothing() -> None:
    with pytest.raises(CopperLockError):
        lock_copper(BOARD, [""])


def test_no_uuids_change_nothing() -> None:
    assert lock_copper(BOARD, []) == unlock_copper(BOARD, []) == delete_copper(BOARD, []) == BOARD


def test_text_that_is_not_a_board_is_refused() -> None:
    with pytest.raises(BoardFileError):
        copper_items('(kicad_sch (version 1) (uuid "s1"))')


def test_a_lock_written_no_is_not_a_lock() -> None:
    board = BOARD.replace(
        '(width 0.25) (layer "F.Cu") (net 1) (uuid "s1")', '(width 0.25) (locked no) (layer "F.Cu") (net 1) (uuid "s1")'
    )
    assert _states(board)["s1"] is False


def test_an_item_written_with_a_tstamp_instead_of_a_uuid_is_listed_and_locked_by_it() -> None:
    older = BOARD.replace('(layer "B.Cu") (net 1))', '(layer "B.Cu") (net 1) (tstamp "t1"))')
    assert copper_items(older)[-1] == CopperItem(CopperKind.SEGMENT, "t1", "GND", locked=False)
    assert _states(lock_copper(older, ["t1"]))["t1"] is True


class _CountedText(str):
    """A board text that notes how many characters each slice of it copies; a slice or a sum of it goes on noting."""

    copied: list[int]

    @classmethod
    def noting(cls, text: str, copied: list[int]) -> _CountedText:
        made = cls(text)
        made.copied = copied
        return made

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        found = super().__getitem__(key)
        if not isinstance(key, slice):
            return found
        self.copied.append(len(found))
        return self.noting(found, self.copied)

    def __add__(self, other: str) -> str:
        return self.noting(super().__add__(other), self.copied)


def _wide_board(count: int, *, lock: str) -> str:
    """``count`` segments, each followed by a text, as the rest of a real board stands between its tracks."""
    filler = "x" * 200
    return (
        "(kicad_pcb\n"
        + "".join(
            f'\t(segment (start {i} 0) (end {i + 1} 0) (width 0.25) {lock}(layer "F.Cu") (net "A") (uuid "s{i}"))\n'
            f'\t(gr_text "{filler}")\n'
            for i in range(count)
        )
        + ")\n"
    )


@pytest.mark.parametrize(
    ("change", "lock", "slices"),
    [(lock_copper, "", 2), (unlock_copper, "(locked yes) ", 1), (delete_copper, "", 1)],
    ids=["lock", "unlock", "delete"],
)
def test_a_change_of_every_item_costs_in_step_with_the_board_not_with_its_square(
    change: Callable[[str, Collection[str]], str], lock: str, slices: int
) -> None:
    """The text is cut into slices once and joined once, however many items go.

    What is copied is counted, not timed: a loaded machine stretches the time of a large board more than that of a
    small one. The two halves need each other. A rebuild of the whole text per item copies it again each time; one that
    joins its slices into a plain string stops being counted after the first item, and then cuts the text too seldom.
    An item takes one slice; a lock takes a second one, the blanks it is set off by.
    """
    count = 300
    text = _wide_board(count, lock=lock)
    copied: list[int] = []
    change(_CountedText.noting(text, copied), [f"s{i}" for i in range(count)])
    assert sum(copied) <= 1.1 * len(text), "the text is copied more than once"
    assert len(copied) > slices * count, "not every item is cut out of the text that was read"
