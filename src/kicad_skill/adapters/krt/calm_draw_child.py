"""Ask the router's compiled engine one question; run as a script by the Python of the router's environment.

    python -I calm_draw_child.py MODULE_FOLDER REQUEST REPLY PROGRESS

:mod:`~kicad_skill.adapters.krt.calm_draw` writes ``REQUEST`` and reads ``REPLY``, both JSON, and checks both. This
file runs where neither this package nor its dependencies are installed, so it needs the standard library alone. What
it is doing goes to ``PROGRESS`` as it does it: of a run that is stopped nothing else is left.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import cast

__all__ = ["main"]

_ASKED = {
    "calm_draw": ("grid", "shapes", "pads", "nets", "starts", "options"),
    "widest_ways": ("grid", "shapes", "nets", "options"),
}
_TOLD = {"calm_draw": ("ways", "touching", "searches", "log")}


def _rows(value: object) -> object:
    """``value`` with every list a tuple: the engine takes its rows as tuples only.

    Example:
        >>> _rows([[1, [2.0, 3.0]], []])
        ((1, (2.0, 3.0)), ())
    """
    return tuple(map(_rows, cast("list[object]", value))) if isinstance(value, list) else value


def main(folder: str, request: str, reply: str, progress: str) -> None:
    """Answer ``request`` into ``reply``; an error of the engine ends the program with its traceback."""
    asked = json.loads(Path(request).read_text(encoding="utf-8"))
    function = asked["function"]
    with Path(progress).open("w", encoding="utf-8") as told:
        print(f"{function}: {len(asked['nets'])} nets, {len(asked['shapes'])} shapes", file=told, flush=True)
    sys.path.insert(0, folder)
    engine = importlib.import_module("grid_router")
    answer = getattr(engine, function)(*(_rows(asked[name]) for name in _ASKED[function]))
    names = _TOLD.get(function)
    told_of = dict(zip(names, answer)) if names else {"widths": answer}  # noqa: B905 - the reader checks the reply
    Path(reply).write_text(json.dumps(told_of), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
