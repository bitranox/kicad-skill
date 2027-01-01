"""A board file as a command read it, and the one way a command writes its result over it.

A command reads the board once, works on that text for seconds or for an hour, and replaces the file. Whoever changed
the file meanwhile (KiCad, git, another command) would lose the change. :class:`BoardAsRead` therefore holds the bytes
read, and its :meth:`~BoardAsRead.write` refuses a file that no longer holds exactly these. A command that writes a
board writes through it and never calls
:func:`~kicad_skill.adapters.kicad_files.guarded_write.guarded_write` itself, so it cannot forget the comparison.

For the same reason the user's own KiCad groups are looked after here: no board is written on which a member of one
names nothing, and what each group lost comes back with the write
(:func:`~kicad_skill.domain.pcb.user_groups.with_whole_groups`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.guarded_write import guarded_write
from kicad_skill.adapters.kicad_files.text_files import decoded_text
from kicad_skill.domain.pcb.user_groups import with_whole_groups

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.domain.pcb.replaced_copper import ReplacedItem
    from kicad_skill.domain.pcb.user_groups import GroupLoss
    from kicad_skill.domain.write_guard import ChangeSummary, Decision

__all__ = ["BoardAsRead", "BoardWritten"]


@dataclass(frozen=True)
class BoardWritten:
    """A finished write of a board: what the guard decided, what changed, and what the user's groups lost by it."""

    decision: Decision
    summary: ChangeSummary
    lost: tuple[GroupLoss, ...] = ()


@dataclass(frozen=True)
class BoardAsRead:
    """The board file ``path`` and what it held when this was made.

    A result has to be made from :attr:`content` or :attr:`text`. One made from a second read of the file may hold a
    change that was undone again before :meth:`write` compares, and the comparison then finds nothing.

    Attributes:
        path: the ``.kicad_pcb``.
        content: its bytes, read once, here.

    Raises:
        OSError: the file cannot be read.
    """

    path: Path
    content: bytes = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "content", self.path.read_bytes())

    @cached_property
    def text(self) -> str:
        """The board's text, its line ends all read as one newline."""
        return decoded_text(self.content)

    def write(self, data: bytes, *, force: bool, replaced: Sequence[ReplacedItem] = ()) -> BoardWritten:
        """Replace the board by ``data`` through the write guard if the file still holds :attr:`content`.

        ``data`` is written byte for byte, but for the members of the user's groups that name nothing on it.

        Args:
            data: the new board.
            force: overwrite a board with uncommitted changes (a ``.bak`` keeps them); it lifts neither a KiCad lock
                nor the refusal of a file that changed.
            replaced: which new tracks stand for which old ones; none for a command that replaces no copper.

        Raises:
            WriteRefusedError: the guard refused, the file changed or is gone, or the write did not get its turn;
                nothing was written.
            BoardFileError: the board read or ``data`` holds a group of the user's and is not a whole board.
        """
        text = data.decode("utf-8")
        whole = with_whole_groups(self.text, text, replaced)
        content = data if whole.text == text else whole.text.encode("utf-8")
        done = guarded_write(self.path, content, force=force, expected=self.content)
        return BoardWritten(done.decision, done.summary, whole.lost)
