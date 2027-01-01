"""Why a board is not drawn anew, or a drawing not put on it."""

from __future__ import annotations

from enum import Enum

__all__ = ["RedrawError", "RedrawReason"]


class RedrawReason(str, Enum):
    """Why a board is not drawn, or a drawing not put on it."""

    LAYERS = "layers"
    """It has more than two copper layers."""
    NO_OUTLINE = "no-outline"
    """It has no closed outline."""
    TOO_LARGE = "too-large"
    """Its grid has too many cells."""
    UNKNOWN_NET = "unknown-net"
    """A net was named that the board does not have, or a width given for one that no pad is on."""
    NOT_DRAWN = "not-drawn"
    """A width was given for a net that is not drawn."""
    BAD_SIZE = "bad-size"
    """A width or a via is no size copper can have."""
    OFF_BOARD = "off-board"
    """A pad of a drawn net, or a line of the answer, lies off the board."""
    TOO_NEAR = "too-near"
    """A line of the answer is nearer to something than the clearance."""
    OTHER_COPPER = "other-copper"
    """The board the answer is put on does not hold just the copper that stays."""


class RedrawError(ValueError):
    """The board cannot be drawn, or the answer cannot be put on it.

    Attributes:
        reason: why.
    """

    def __init__(self, reason: RedrawReason, message: str) -> None:
        self.reason = reason
        super().__init__(message)
