"""A stand-in for KiCadRoutingTools' ``py_router/route.py`` that tests run in its place.

It understands just enough of route.py's command line to be told apart from it in a result:
``<board> --overwrite [--nets N ...] [--track-width W] [--undo]``. A route adds one segment per
named net at the given width; an undo removes every segment of those nets. Each call is appended
as one JSON line to the file ``FAKE_KRT_LOG`` names (argv, working folder, the files beside the
board, any foreign-Python variables it was given, and its KICAD_RECONCILE_RIP_ESCALATION).
``FAKE_KRT_FAIL`` makes the call whose flags include it exit 3 without writing; ``FAKE_KRT_CUT`` makes
it stop inside the write, as route.py does on a full disk: half the board in the file, exit 1.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

_FOREIGN = ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME")


def _values(args: list[str], flag: str) -> list[str]:
    if flag not in args:
        return []
    rest = args[args.index(flag) + 1 :]
    return rest[: next((i for i, a in enumerate(rest) if a.startswith("--")), len(rest))]


def _record(board: Path) -> None:
    log = os.environ.get("FAKE_KRT_LOG")
    if not log:
        return
    call = {
        "argv": sys.argv[1:],
        "cwd": str(Path.cwd()),
        "siblings": sorted(p.name for p in board.parent.iterdir()),
        "foreign": {k: v for k, v in os.environ.items() if k in _FOREIGN},
        "rip_escalation": os.environ.get("KICAD_RECONCILE_RIP_ESCALATION"),
    }
    with Path(log).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(call) + "\n")


def _edit(text: str, args: list[str]) -> str:
    nets = _values(args, "--nets")
    if "--undo" in args:
        for net in nets:
            text = re.sub(r'\n\t\(segment [^\n]*\(net "' + re.escape(net) + r'"\)[^\n]*', "", text)
        return text
    width = (_values(args, "--track-width") or ["0.25"])[0]
    added = "".join(
        f'\n\t(segment (start 1 {10 + i}) (end 2 {10 + i}) (width {width}) (layer "F.Cu") (net "{net}"))'
        for i, net in enumerate(nets)
    )
    return text.rstrip()[:-1].rstrip() + added + "\n)\n"


def main() -> int:
    """Edit the board as the arguments say; the exit code is route.py's (0, or 3 or 1 when told to fail)."""
    board, args = Path(sys.argv[1]), sys.argv[3:]
    _record(board)
    if os.environ.get("FAKE_KRT_FAIL", "\0") in args:
        sys.stdout.write("fake route.py: refusing as asked\n")
        return 3
    edited = _edit(board.read_text(encoding="utf-8"), args)
    if os.environ.get("FAKE_KRT_CUT", "\0") in args:
        board.write_text(edited[: edited.index('"') + 2], encoding="utf-8")
        sys.stdout.write("OSError: [Errno 28] No space left on device\n")
        return 1
    board.write_text(edited, encoding="utf-8")
    sys.stdout.write("fake route.py: done\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
