"""A stand-in for KiCadRoutingTools' ``py_router/route.py`` that tests run in its place.

It understands just enough of route.py's command line to be told apart from it in a result:
``<board> --overwrite [--nets N ...] [--track-width W] [--power-nets P ... --power-nets-widths W ...] [--undo]``. A
route adds one segment per named net at the given width, one a power-net pattern matches at that pattern's when it is
wider; an undo removes every segment of those nets. ``*`` stands for every net
of the board and ``!NAME`` takes one out; a lock stops nothing here. Each call is appended
as one JSON line to the file ``FAKE_KRT_LOG`` names (argv, working folder, the files beside the
board, any foreign-Python variables it was given, and its KICAD_RECONCILE_RIP_ESCALATION).
``FAKE_KRT_FAIL`` makes the call whose flags include it exit 3 without writing, ``FAKE_KRT_FAIL_ON`` every call whose
board holds that text; ``FAKE_KRT_CUT`` makes it stop
inside the write, as route.py does on a full disk: half the board in the file, exit 1.
``FAKE_KRT_LOSE`` names a word: every call also deletes the segments whose line holds it.
``FAKE_KRT_SWAP`` is a JSON pair of texts: every call also puts the second in place of the first.
``FAKE_KRT_TRACKS`` is a JSON object: the tracks a route draws for a net in place of its one segment, each
``[x1, y1, x2, y2]`` and with a UUID, as the real router writes them; one that lies on the board already is not drawn.
``FAKE_KRT_TIGHT`` is a JSON object: the widest track a net has room for; a route told to draw it wider draws none.
``FAKE_KRT_UNDO_VIAS``, set to anything, makes an undo remove the vias of its nets too, as the real router does.
``FAKE_KRT_TOUCH`` names a file every call makes, such as KiCad's lock on a board opened during the run.
``FAKE_KRT_BREAK`` is a JSON pair, a flag and a file: the call given that flag puts an empty file
no one may run in its place once it has routed, as an environment that breaks between two runs.
``FAKE_KRT_SAVE`` names a folder: each call leaves the board as it was given there, ``0.kicad_pcb`` first.
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from fnmatch import fnmatchcase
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


def _save(board: Path) -> None:
    if folder := os.environ.get("FAKE_KRT_SAVE"):
        saved = Path(folder)
        (saved / f"{len(list(saved.iterdir()))}.kicad_pcb").write_bytes(board.read_bytes())


def _named(text: str, args: list[str]) -> list[str]:
    given = _values(args, "--nets")
    if given and all(name.startswith("!") for name in given):  # as the real router: every net but these
        given = ["*", *given]
    every = sorted(set(re.findall(r'\(net "([^"]+)"\)', text)))
    out = {name[1:] for name in given if name.startswith("!")}
    wanted = [net for name in given if not name.startswith("!") for net in (every if name == "*" else [name])]
    return [net for net in dict.fromkeys(wanted) if net not in out]


def _drawn(text: str, net: str, *, at: int, width: str) -> str:
    """The segments a route adds for ``net``: those ``FAKE_KRT_TRACKS`` lists for it, or one at the height ``at``."""
    tracks = json.loads(os.environ.get("FAKE_KRT_TRACKS", "{}"))
    if net not in tracks:
        return f'\n\t(segment (start 1 {at}) (end 2 {at}) (width {width}) (layer "F.Cu") (net "{net}"))'
    paths = [f"(start {x1} {y1}) (end {x2} {y2})" for x1, y1, x2, y2 in tracks[net]]
    return "".join(
        f'\n\t(segment {path} (width {width}) (layer "F.Cu") (net "{net}") (uuid "{uuid.uuid4()}"))'
        for path in paths
        if path not in text
    )


def _width(net: str, args: list[str]) -> str:
    """The width of the tracks of ``net``, as the real router picks it: the first pattern counts, no less than all's."""
    given = (_values(args, "--track-width") or ["0.25"])[0]
    powers = zip(_values(args, "--power-nets"), _values(args, "--power-nets-widths"), strict=True)
    own = next((width for pattern, width in powers if fnmatchcase(net, pattern)), given)
    return max(own, given, key=float)


def _edit(text: str, args: list[str]) -> str:
    nets = _named(text, args)
    if lost := os.environ.get("FAKE_KRT_LOSE"):
        text = re.sub(r"\n\t\(segment [^\n]*" + re.escape(lost) + r"[^\n]*", "", text)
    if swap := os.environ.get("FAKE_KRT_SWAP"):
        old, new = json.loads(swap)
        text = text.replace(old, new)
    if "--undo" in args:
        kinds = "segment|via" if os.environ.get("FAKE_KRT_UNDO_VIAS") else "segment"
        for net in nets:
            text = re.sub(rf'\n\t\((?:{kinds}) [^\n]*\(net "' + re.escape(net) + r'"\)[^\n]*', "", text)
        return text
    room = json.loads(os.environ.get("FAKE_KRT_TIGHT", "{}"))
    widths = {net: _width(net, args) for net in nets}
    added = "".join(
        _drawn(text, net, at=10 + i, width=widths[net])
        for i, net in enumerate(nets)
        if float(widths[net]) <= room.get(net, float("inf"))
    )
    return text.rstrip()[:-1].rstrip() + added + "\n)\n"


def _refuses(board: Path, args: list[str]) -> bool:
    held = os.environ.get("FAKE_KRT_FAIL_ON")
    return os.environ.get("FAKE_KRT_FAIL", "\0") in args or (
        held is not None and held in board.read_text(encoding="utf-8")
    )


def _break(args: list[str]) -> None:
    flag, path = json.loads(os.environ.get("FAKE_KRT_BREAK", '["\\u0000", ""]'))
    if flag in args:
        Path(path).unlink()
        Path(path).touch(mode=0o600)


def main() -> int:
    """Edit the board as the arguments say; the exit code is route.py's (0, or 3 or 1 when told to fail)."""
    board, args = Path(sys.argv[1]), sys.argv[3:]
    _record(board)
    _save(board)
    if made := os.environ.get("FAKE_KRT_TOUCH"):
        Path(made).write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    if _refuses(board, args):
        sys.stdout.write("fake route.py: refusing as asked\n")
        return 3
    edited = _edit(board.read_text(encoding="utf-8"), args)
    if os.environ.get("FAKE_KRT_CUT", "\0") in args:
        board.write_text(edited[: edited.index('"') + 2], encoding="utf-8")
        sys.stdout.write("OSError: [Errno 28] No space left on device\n")
        return 1
    board.write_text(edited, encoding="utf-8")
    _break(args)
    sys.stdout.write("fake route.py: done\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
