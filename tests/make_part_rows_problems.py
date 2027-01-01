"""The invented problems of ``tests/data/part_rows/``: where their numbers come from.

No figure is taken from a real board: the sizes of the parts are round numbers, and a seeded generator strews the parts
and draws their nets. ``test_krt_part_rows.py`` checks that the files are what :func:`problem` gives. The answers beside
them are the engine's own; ``python tests/make_part_rows_problems.py`` writes the problems, never the answers.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FOLDER = Path(__file__).with_name("data") / "part_rows"

Record = dict[str, Any]


@dataclass(frozen=True)
class Sort:
    """Parts of one kind: how many, how large, and what of a record they have."""

    count: int
    size: tuple[float, float]
    given: Record = field(default_factory=dict[str, Any])


@dataclass(frozen=True)
class Board:
    seed: int
    corner: tuple[float, float]
    size: tuple[float, float]
    nets: int
    sorts: tuple[Sort, ...]
    vias: int = 0
    #: Rows the caller names, as (kind, how many of it).
    named: tuple[tuple[int, int], ...] = ()


STANDS: Record = {"role": "stands"}
ROOM = [[1.5, 1.5], [1.5, 1.5]]  # beside a tall part and beside a low one, along x and along y
PLUG: Record = {"plug": ROOM}
HEADER: Record = {"plug": ROOM, "header": True, "polar": True}


def _sorts(*, chips: int, headers: int, bulk: int, small: int, diodes: int, resistors: int) -> tuple[Sort, ...]:
    """Large ones first, so that each still finds a place."""
    return (
        Sort(1, (12, 9), STANDS | PLUG | {"overhang": True}),  # the supply's connector, at the edge
        Sort(1, (10, 7), STANDS),  # the hot part
        Sort(1, (7, 4), STANDS | {"keep_out": True}),
        Sort(chips, (8, 6), STANDS | {"polar": True}),
        Sort(bulk, (6, 6), {"polar": True, "bulk": True}),
        Sort(headers, (3, 8), HEADER),
        Sort(2, (7, 5), PLUG),  # a switch: no header, and yet it needs room
        Sort(small, (3, 2), {"role": "alone"}),
        Sort(diodes, (4, 2), {"polar": True, "mark": 0}),
        Sort(3, (5, 3), {"polar": True, "mark": 0}),
        Sort(3, (3, 3), {"polar": True, "mark": 1}),
        Sort(resistors, (4, 2)),
        Sort(resistors // 2, (5, 2)),
    )


#: The rim of a screw hole of 6 mm, its corners at round figures.
_HALF_A_RIM = [[3, 0], [2.4, 1.8], [1.8, 2.4], [0, 3], [-1.8, 2.4], [-2.4, 1.8]]
RIM = _HALF_A_RIM + [[-x, -y] for x, y in _HALF_A_RIM]

RESISTORS, DIODES = 11, 8  # their places in what ``_sorts`` gives

#: The problem of each file.
BOARDS = {
    "invented_80_by_45": Board(
        1, (0, 0), (80, 45), 24, _sorts(chips=3, headers=3, bulk=3, small=5, diodes=5, resistors=9)
    ),
    "invented_70_by_64": Board(
        2,
        (10, 20),
        (70, 64),
        28,
        _sorts(chips=3, headers=4, bulk=4, small=6, diodes=6, resistors=11),
        vias=12,
        named=((RESISTORS, 4),),
    ),
    "invented_130_by_90": Board(
        3,
        (50, 30),
        (130, 90),
        36,
        _sorts(chips=5, headers=4, bulk=4, small=8, diodes=8, resistors=16),
        vias=20,
        named=((RESISTORS, 5), (DIODES, 3)),
    ),
}


def _gap(a: Record, b: Record) -> float:
    """The larger of the gaps along x and y."""
    return max(abs(a["at"][k] - b["at"][k]) - (a["size"][k] + b["size"][k]) / 2 for k in (0, 1))


def _distance(a: Record, a_at: list[float], b: Record, b_at: list[float]) -> float:
    return math.sqrt(sum((a["at"][k] + a_at[k] - b["at"][k] - b_at[k]) ** 2 for k in (0, 1)))


class _Maker:
    def __init__(self, board: Board) -> None:
        self.board = board
        # The one method whose numbers are the same in every Python version.
        self.draw = random.Random(board.seed).random  # noqa: S311 - the same numbers on every run, nothing secret
        (x, y), (w, h) = board.corner, board.size
        self.box = (x, y, x + w, y + h)
        self.holes = [[a, b] for a in (x + 4, x + w - 4) for b in (y + 4, y + h - 4)]
        self.parts: list[Record] = []
        self.bulk: list[bool] = []

    def between(self, low: float, high: float) -> float:
        return round(low + (high - low) * self.draw(), 2)

    def below(self, end: int) -> int:
        return int(end * self.draw())

    def place(self, made: Record) -> None:
        """Puts a part where it breaks no rule."""
        w, h = made["size"]
        x0, y0, x1, y1 = self.box
        for _ in range(20_000):
            made["at"] = [self.between(x0 + w / 2 + 1, x1 - w / 2 - 1), self.between(y0 + h / 2 + 1, y1 - h / 2 - 1)]
            if made["overhang"]:
                made["at"][0] = x0 + w / 2 - 2
            clear = all(max(abs(made["at"][k] - q[k]) - made["size"][k] / 2 for k in (0, 1)) > 5 for q in self.holes)
            if clear and all(_gap(made, other) > 0.6 for other in self.parts):
                self.parts.append(made)
                return
        raise ValueError(f"no room for part {len(self.parts)}")

    def part(self, kind: int, sort: Sort) -> Record:
        turn = self.below(4)
        w, h = sort.size if turn % 2 == 0 else sort.size[::-1]
        given = dict(sort.given)
        self.bulk.append(given.pop("bulk", False))
        if "mark" in given:
            given["mark"] = [given["mark"], turn]
        # Two pads at the ends along the longer side, and the net of each.
        ends = [[w / 2 - 0.5, 0.0], [0.5 - w / 2, 0.0]] if w > h else [[0.0, h / 2 - 0.5], [0.0, 0.5 - h / 2]]
        nets = [self.below(self.board.nets), self.below(self.board.nets)]
        copper = [[x - 0.4, y - 0.4, x + 0.4, y + 0.4] for x, y in ends]
        made: Record = {
            "role": "free",
            "kind": None if given.get("role") == "stands" else kind,
            "polar": False,
            "long": "level" if w > h else "upright" if h > w else "square",
            "turn": turn,
            "size": [w, h],
            "header": False,
            "plug": None,
            "low": False,
            "mark": None,
            "keep_out": False,
            "hole": False,
            "overhang": False,
            "courtyard": [[-w / 2, -h / 2, w / 2, h / 2]],
            "covers": [[-w / 2, -h / 2, w / 2, h / 2]],
            "outlines": [],
            "pads": [[net, *end] for net, end in zip(nets, ends, strict=True)],
            "copper": copper,
            "faces": [[net, (0 if w > h else 1) + 2 * k] for k, net in enumerate(nets)],
            "pad_box": [0.5, *(f(box[k] for box in copper) for k, f in enumerate((min, min, max, max)))],
        }
        made |= given
        if made["keep_out"]:
            made |= {"pads": [], "copper": [], "faces": [], "pad_box": None}
        return made

    def screw(self, at: list[float]) -> Record:
        """A screw hole as a part: it stands, and plugs keep clear of it."""
        bare: Record = {"role": "stands", "kind": None, "size": [6, 6], "courtyard": [[-3, -3, 3, 3]], "hole": True}
        bare |= {"covers": [], "outlines": [RIM]}
        none: Record = {"pads": [], "copper": [], "faces": [], "pad_box": None, "long": "square", "turn": 0}
        return self.part(0, Sort(1, (6, 6))) | none | bare | {"at": at}

    def cap(self, i: int) -> Record:
        """What a capacitor may do: come no further from a chip's pin than it is now, a bulk one 10 mm."""
        pad = self.parts[i]["pads"][0][1:]
        chips = [k for k, p in enumerate(self.parts) if p["role"] == "stands" and p["polar"]]
        serves = min(chips, key=lambda k: _distance(self.parts[i], pad, self.parts[k], self.parts[k]["pads"][0][1:]))
        pin = self.parts[serves]["pads"][0][1:]
        self.parts[i]["pads"][0][0] = self.parts[serves]["pads"][0][0]
        self.parts[i]["faces"][0][0] = self.parts[serves]["pads"][0][0]
        far = _distance(self.parts[i], pad, self.parts[serves], pin)
        limit = round(far + (10 if self.bulk[i] else 0.5), 2)
        return {
            "part": i,
            "serves": serves,
            "limit": limit,
            "bulk": self.bulk[i],
            "pad": pad + pad,
            "pin": pin + pin,
            "round": 0.4,
        }

    def vias(self) -> list[list[float]]:
        """Vias that stay, clear of every part."""
        found: list[list[float]] = []
        x0, y0, x1, y1 = self.box
        while len(found) < self.board.vias:
            via: Record = {"at": [self.between(x0 + 2, x1 - 2), self.between(y0 + 2, y1 - 2)], "size": [0, 0]}
            if all(_gap(via, p) > 0.5 for p in self.parts):
                found.append([*via["at"], 0.6])
        return found

    def problem(self) -> Record:
        for kind, sort in enumerate(self.board.sorts):
            for _ in range(sort.count):
                self.place(self.part(kind, sort))
        of_kind = [[i for i, p in enumerate(self.parts) if p["kind"] == kind] for kind in range(len(self.board.sorts))]
        moving = [i for i, p in enumerate(self.parts) if p["role"] != "stands"]
        caps = [self.cap(i) for i in moving if self.bulk[i] or self.parts[i]["role"] == "alone"]
        served = {cap["part"]: cap["serves"] for cap in caps}
        # The hot part is number 1; what keeps away from it is each bulk capacitor.
        heats = [[i, 1, min(8.0, round(_gap(self.parts[i], self.parts[1]), 2))] for i in moving if self.bulk[i]]
        # From the connector over two diodes to a bulk capacitor, nearest first.
        way = [*of_kind[DIODES][:2], next(i for i in moving if self.bulk[i])]
        way.sort(key=lambda i: _distance(self.parts[i], [0, 0], self.parts[0], [0, 0]))
        blocks = [served.get(i, self.below(3) + 3 if self.draw() < 0.7 else None) for i in range(len(self.parts))]
        self.parts += [self.screw(at) for at in self.holes]
        return {
            "board": list(self.box),
            "parts": self.parts,
            "caps": caps,
            "heats": heats,
            "entry": [0, *way],
            "holes": self.holes,
            "vias": self.vias(),
            "blocks": blocks + [None] * len(self.holes),
            "borders": [[i, 3 + self.below(3)] for i in moving[::9]],
            "rows": [of_kind[kind][-count:] for kind, count in self.board.named],
        }


def problem(name: str) -> str:
    """The text of the file ``name``: one part a line, every number to a thousandth of a millimetre."""
    made = json.loads(json.dumps(_Maker(BOARDS[name]).problem()), parse_float=lambda text: round(float(text), 3))
    parts = ",\n".join(f"  {json.dumps(part)}" for part in made.pop("parts"))
    rest = ",\n".join(f" {json.dumps(key)}: {json.dumps(value)}" for key, value in made.items())
    return f'{{\n "parts": [\n{parts}\n ],\n{rest}\n}}\n'


if __name__ == "__main__":
    for each in BOARDS:
        (FOLDER / f"{each}.json").write_bytes(problem(each).encode())
