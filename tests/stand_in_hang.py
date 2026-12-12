"""A stand-in generator that hangs, for the judge's timeout tests.

It starts a child that sleeps, writes the child's pid to ``--pid-file`` and then sleeps itself, so only a kill of the
whole process tree ends both. It imports nothing but the standard library: the judge's timeout in these tests is a
few seconds, and the full stand-in (``stand_in_generator.py``) first imports kicad_skill's drawing code, which on a
loaded Windows host took long enough that the timeout fired before the child was started.

Run as ``python stand_in_hang.py ROOT [MODE] --pid-file FILE``; ROOT and MODE are accepted and ignored, so the same
setup shape as the full stand-in's serves both.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

__all__ = ["main"]


def main() -> None:
    """Start the sleeping child, write its pid, then sleep past any test's timeout."""
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("mode", nargs="?", default="hangs")
    parser.add_argument("--pid-file", type=Path, required=True)
    args = parser.parse_args()
    # The child outlives its parent's own sleep, so only a kill of the whole tree ends it within a test.
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    args.pid_file.write_text(str(sleeper.pid), encoding="utf-8")
    time.sleep(120)


if __name__ == "__main__":
    main()
