"""A stand-in for the engine that draws tracks, found by a command the way it finds a real build, and its boards.

The build is :func:`krt_fixtures.fake_build`'s with a Python module in place of the compiled one, so a run goes through
the build's checks, its own process and both files. What the module answers is Python the test writes: it sees the
question as the engine gets it, and the number of drawings asked for before.
"""

from __future__ import annotations

import hashlib
import json
import textwrap
from itertools import pairwise
from typing import TYPE_CHECKING

from krt_fixtures import fake_build
from test_pcb_ground_lattice import XY, drawn
from test_pcb_ground_lattice_kicad import board_file

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings

#: What every stand-in starts with. ``straight`` joins a net's groups by straight lines on ``layer``, a point a number
#: says is turned aside to; ``turned`` is one way through the points given. Places are the engine's: from the corner of
#: the board, mm.
_ENGINE = """\
import json
from pathlib import Path

CALLS = Path({calls!r})
BOARD = Path({board!r})


def groups(net):
    first = {{}}
    for x, y, *_, group in net[3]:
        first.setdefault(group, (x, y))
    return list(first.values())


def way(*lines, vias=()):
    return (True, 1.0, [(layer, list(points)) for layer, points in lines], list(vias))


NONE = (False, 0.0, [], [])


def straight(net):
    first, *others = groups(net) or [None]
    return way(*((0, [first, other]) for other in others))


def widest_ways(grid, shapes, nets, options):
    return widest(nets, len(CALLS.read_text().splitlines()) if CALLS.exists() else 0)


def widest(nets, number):
    return [9.0] * len(nets)


def calm_draw(grid, shapes, pads, nets, starts, options):
    with CALLS.open("a") as told:
        print(json.dumps([[net[0], len(groups(net))] for net in nets]), file=told)
    number = len(CALLS.read_text().splitlines())
    ways, touching = draw(nets, number)
    return (ways, touching, 1, [f"drawing {{number}}"])


def draw(nets, number):
    return [straight(net) for net in nets], []
"""


class StandIn:
    """The stand-in engine of one test.

    Attributes:
        settings: what a command finds it by.
    """

    def __init__(self, folder: Path, board: Path, body: str = "") -> None:
        cache = folder / "krt"
        self._calls = folder / "calls.txt"
        self.settings: KrtSettings = fake_build(cache)
        (root,) = cache.iterdir()
        module = root / "src" / "rust_router" / "grid_router.so"
        module.unlink()
        engine = module.with_suffix(".py")
        text = _ENGINE.format(calls=str(self._calls), board=str(board)) + "\n\n" + textwrap.dedent(body)
        engine.write_text(text, encoding="utf-8")
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        manifest["module"]["path"] = engine.relative_to(root).as_posix()
        manifest["module"]["sha256"] = hashlib.sha256(engine.read_bytes()).hexdigest()
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    @property
    def drawings(self) -> list[list[list[float]]]:
        """For each drawing asked for the width and the number of groups of every net, in the order of the nets."""
        if not self._calls.exists():
            return []
        return [json.loads(line) for line in self._calls.read_text(encoding="utf-8").splitlines()]


def part(ref: str, net: str, at: XY, *, size: XY = (1.0, 1.0), supply: bool = False, plated: bool = False) -> str:
    """A part with one pad, a supply pin of an IC when ``supply``."""
    kind, layers, drill = ("thru_hole", '"*.Cu" "*.Mask"', "(drill 0.8)") if plated else ("smd", '"F.Cu" "F.Mask"', "")
    pintype = ' (pintype "power_in")' if supply else ""
    return (
        f'(footprint "Lib:P" (layer "F.Cu") (at {at[0]} {at[1]}) (property "Reference" "{ref}" (at 0 0)'
        f' (layer "F.Fab")) (pad "1" {kind} rect (at 0 0) (size {size[0]} {size[1]}) {drill} (layers {layers})'
        f' (net "{net}"){pintype}))'
    )


def track(net: str, *points: XY, width: float = 0.4, layer: str = "F.Cu", more: str = "") -> str:
    """Straight tracks through ``points``."""
    return "\n".join(
        f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) (layer "{layer}") (net "{net}"){more})'
        for a, b in pairwise(points)
    )


def written(folder: Path, *items: str, pour: bool = True, rule: str = "", **settings: object) -> Path:
    """A 50 x 40 mm board, ground poured on both sides unless ``pour`` is off, a custom rule beside it."""
    pcb = board_file(folder, drawn(*items, pour=pour))
    text = pcb.read_text(encoding="utf-8")
    pcb.write_text(text.replace('(4 "In1.Cu" signal) (6 "In2.Cu" signal) ', "", 1), encoding="utf-8")
    if rule:
        pcb.with_suffix(".kicad_dru").write_text(f"(version 1)\n{rule}\n", encoding="utf-8")
    if settings:
        beside = pcb.with_suffix(".kicad_pro")
        project = json.loads(beside.read_text(encoding="utf-8"))
        project["board"]["design_settings"].update(settings)
        beside.write_text(json.dumps(project), encoding="utf-8")
    return pcb


def with_supply_class(pcb: Path, *, pattern: str) -> None:
    """One net class more in the project beside ``pcb``: ``Supply``, 0.6 mm, for the nets that ``pattern`` names."""
    beside = pcb.with_suffix(".kicad_pro")
    project = json.loads(beside.read_text(encoding="utf-8"))
    settings = project["net_settings"]
    settings["classes"] = [settings["classes"][0], {"name": "Supply", "clearance": 0.6, "priority": 0}]
    settings["netclass_patterns"] = [{"netclass": "Supply", "pattern": pattern}]
    beside.write_text(json.dumps(project), encoding="utf-8")
