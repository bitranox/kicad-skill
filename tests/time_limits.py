"""How long a test waits for another process, where the wait only guards against a hang.

A test of a time limit itself sets its own, small one.
"""

from __future__ import annotations

__all__ = ["HANG_GUARD"]

#: Seconds. Each wait returns the moment the other side is done, so a long guard costs nothing in a run that works. A
#: Windows host with several test runs at once needed more than 30 s for ``python -m kicad_skill --help`` and more than
#: 120 s for one run of a stand-in generator.
HANG_GUARD = 600.0
