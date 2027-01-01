"""Ask the router's compiled engine for the rows of one seed; run as a script by the Python of the router's environment.

    python -I part_rows_child.py MODULE_FOLDER REQUEST REPLY PROGRESS

:mod:`~kicad_skill.adapters.krt.part_rows` writes ``REQUEST`` and reads ``REPLY``, both JSON, and checks both. This
file runs where neither this package nor its dependencies are installed, so it needs the standard library alone. What
it is doing goes to ``PROGRESS`` before it does it: of a run that is ended nothing else is left.

Its input is a pipe that ends when the process that started it does. The engine looks for nothing while it searches, so
a thread waits for that end, and nobody searches on for a caller that was killed.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import cast

__all__ = ["main"]

_TOLD = ("legal", "broken", "link", "crossings", "empty", "moves", "rows")


def _record(value: object) -> object:
    """``value`` with every list a tuple, those inside a record too: the engine takes its rows as tuples only.

    Example:
        >>> _record({"at": [1, [2.0]], "mark": None})
        {'at': (1, (2.0,)), 'mark': None}
    """
    if isinstance(value, dict):
        return {name: _record(one) for name, one in cast("dict[str, object]", value).items()}
    return tuple(map(_record, cast("list[object]", value))) if isinstance(value, list) else value


def _end_with_the_caller() -> None:
    while os.read(0, 1):  # not sys.stdin: its lock, held by a thread that waits, breaks the end of the program
        pass
    os._exit(1)


def main(folder: str, request: str, reply: str, progress: str) -> None:
    """Answer ``request`` into ``reply``; an error of the engine ends the program with its traceback."""
    asked = json.loads(Path(request).read_text(encoding="utf-8"))
    problem, options, seed = asked["problem"], asked["options"], asked["seed"]
    with Path(progress).open("w", encoding="utf-8") as told:
        doing = f"part_rows: {len(problem['parts'])} parts, seed {seed}, {options['passes']} passes"
        print(doing, file=told)
    sys.path.insert(0, folder)
    engine = importlib.import_module("grid_router")
    # after the import: on Windows a read that waits on the input can hold up the loading of a compiled module
    threading.Thread(target=_end_with_the_caller, daemon=True).start()
    answer = engine.part_rows(_record(problem), _record(options), seed)
    told_of = dict(zip(_TOLD, answer, strict=True))
    Path(reply).write_text(json.dumps(told_of), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
