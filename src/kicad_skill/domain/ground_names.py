"""What a net's name says of it being a ground: one rule for the board's side and the schematic's."""

from __future__ import annotations

from typing import Final

__all__ = ["GROUND_NAMES", "is_ground_net"]

#: The rule of :func:`is_ground_net` in words, for a message that says why a net is taken for none.
GROUND_NAMES: Final = "GND in it, VSS at its start, or 0V"


def is_ground_net(name: str) -> bool:
    """A net named as ground, by the last part of its path: ``GND`` anywhere in it, ``VSS`` at its start, or ``0V``.

    ``0V`` counts only as the whole of that part: ``10V`` and ``+0V9`` are supplies. Names such as ``COM``, ``Earth``
    or ``MASSE`` are not guessed.

    Args:
        name: the name as KiCad shows it, its slashes not escaped.

    Example:
        >>> [is_ground_net(n) for n in ("GNDA", "/x/AGND", "VSS", "/psu/0V", "+0V9", "VCC")]
        [True, True, True, True, False, False]
    """
    bare = name.rsplit("/", 1)[-1].upper()
    return "GND" in bare or bare.startswith("VSS") or bare == "0V"
