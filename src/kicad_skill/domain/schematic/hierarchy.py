"""A design of several sheets: a root sheet holding a sheet symbol for each child sheet.

A net leaves a child sheet through a hierarchical label and arrives on the root at the sheet
pin of the same name; power symbols are global. Each sheet is checked on its own, the sheet
pins are matched with the hierarchical labels in both directions, and the connections of all
sheets together must join the same pins as the netlist. Only two levels are drawn: the root
and the sheets on it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import TYPE_CHECKING, Generic, TypeVar

from kicad_skill.domain.check.connectivity import connectivity_diff
from kicad_skill.domain.schematic.connectivity import DisjointSets
from kicad_skill.domain.schematic.lint import DECOUPLING_DISTANCE, Finding, lint_design, lint_sheet
from kicad_skill.domain.schematic.netlist import Netlist
from kicad_skill.domain.schematic.sheet import Sheet, SheetError, SheetScope, SheetWriter
from kicad_skill.domain.schematic.sheet_symbol import SheetSymbol, lay_out_pins, name_problems
from kicad_skill.domain.sexpr import dumps

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from kicad_skill.domain.schematic.connectivity import Group
    from kicad_skill.domain.schematic.geometry import Point
    from kicad_skill.domain.schematic.lint import SheetGeometry
    from kicad_skill.domain.schematic.netlist import PinRef
    from kicad_skill.domain.schematic.sheet_symbol import SheetLayout
    from kicad_skill.domain.schematic.symbols import SymbolLibrary

__all__ = ["Schematic", "SchematicBase", "SheetMemo"]

S = TypeVar("S", bound=Sheet)

_SUFFIX = ".kicad_sch"
_ROOT = "root"


def _require_name(name: str) -> None:
    if not name or "/" in name:
        raise ValueError(f"sheet name {name!r} must be non-empty and hold no '/'")


def _require_file(file: str) -> None:
    stem = file.removesuffix(_SUFFIX)
    if not file.endswith(_SUFFIX) or not stem or any(c in file for c in "/\\") or stem.startswith("."):
        raise ValueError(f"sheet file {file!r} must be a bare file name ending in {_SUFFIX}")


def _pins(pins: Iterable[PinRef]) -> str:
    return ", ".join(f"{ref}.{pin}" for ref, pin in sorted(pins))


def _nets(netlist: Netlist, pins: Iterable[PinRef]) -> str:
    names = sorted({n for ref, pin in pins if (n := netlist.parts[ref].pins.get(pin)) is not None})
    return f"net {names[0]}" if len(names) == 1 else f"nets {' and '.join(names)}"


class _SheetWork:
    """What a :class:`SheetMemo` worked out for one sheet holding one content object."""

    def __init__(self, sheet: Sheet) -> None:
        self.sheet, self.content = sheet, sheet.content
        self.layout: SheetGeometry | None = None
        self.findings: dict[float, tuple[Finding, ...]] = {}
        self.problems: tuple[str, ...] | None = None


class SheetMemo:
    """Each sheet's layout, lint findings and problems, worked out once per content object the sheet holds.

    A sheet's whole drawing is its ``content``. A caller that gives a sheet a new ``content`` for every change and
    never changes one in place (``apply_changes`` does exactly that) can hand one memo to every ``lint()`` and
    ``problems()`` call of a design: a sheet still holding the content object the memo last saw is answered from
    it, every other sheet is worked out again. A content changed in place keeps its identity, so the memo would
    answer for the drawing before the change: never share one with code that draws through a sheet's own methods
    (``place``, ``wire``, ``label``, ...).

    The memo holds each sheet it was asked about and that sheet's work: one entry per sheet, whatever the number
    of calls, replaced when the sheet's content is.
    """

    def __init__(self) -> None:
        self._held: dict[int, _SheetWork] = {}

    def _work(self, sheet: Sheet) -> _SheetWork:
        """The work held for ``sheet``'s current content, started afresh when the sheet holds another one."""
        held = self._held.get(id(sheet))
        if held is None or held.sheet is not sheet or held.content is not sheet.content:
            held = _SheetWork(sheet)
            self._held[id(sheet)] = held
        return held

    def layout(self, sheet: Sheet) -> SheetGeometry:
        """``sheet.geometry()`` of its current content."""
        held = self._work(sheet)
        if held.layout is None:
            held.layout = sheet.geometry()
        return held.layout

    def lint(self, sheet: Sheet, *, decoupling_distance: float) -> tuple[Finding, ...]:
        """``sheet``'s own lint findings (:func:`~kicad_skill.domain.schematic.lint.lint_sheet`) of its content."""
        held = self._work(sheet)
        found = held.findings.get(decoupling_distance)
        if found is None:
            found = tuple(lint_sheet(self.layout(sheet), decoupling_distance=decoupling_distance))
            held.findings[decoupling_distance] = found
        return found

    def problems(self, sheet: Sheet) -> tuple[str, ...]:
        """``sheet.problems()`` of its current content."""
        held = self._work(sheet)
        if held.problems is None:
            held.problems = tuple(sheet.problems())
        return held.problems


class SchematicBase(Generic[S]):
    """A design of a root sheet and the child sheets drawn on it as sheet symbols.

    The sheets are of type ``S``: a subclass names it and makes them in ``_blank``, so the
    file-writing design hands out the file-writing sheet type.

    Args:
        netlist: the board netlist every part comes from.
        library: where symbols come from.
        project: the KiCad project name every sheet's instances belong to.
        title: the root sheet's title block title.
        paper: the root sheet's paper, ``A5`` to ``A1``.
    """

    def __init__(
        self,
        netlist: Netlist,
        library: SymbolLibrary,
        *,
        project: str = "schematic",
        title: str = "",
        paper: str = "A4",
    ) -> None:
        self.netlist, self.library, self.project = netlist, library, project
        self.root: S = self._blank(title=title, paper=paper)
        self.children: list[tuple[SheetSymbol, S]] = []

    def _blank(self, *, title: str, paper: str) -> S:
        """A blank sheet of this design's netlist, library and project."""
        raise NotImplementedError

    def new_sheet(self, *, title: str = "", paper: str = "A4") -> S:
        """A blank child sheet of this design's netlist, library and project, not yet on the root."""
        return self._blank(title=title, paper=paper)

    def add_sheet(
        self,
        child: S,
        *,
        name: str,
        file: str,
        at: Point,
        layout: SheetLayout | None = None,
    ) -> SheetSymbol:
        """Draw ``child`` on the root as a sheet symbol with one sheet pin per hierarchical label.

        The pins are taken from the child's hierarchical labels now: a label drawn later has no
        sheet pin, which ``problems()`` reports.

        Args:
            child: the sheet; it must belong to this design's project and netlist.
            name: the sheet's name, unique in the design.
            file: its ``.kicad_sch`` file name, written beside the root file.
            at: the box's top-left corner on the root, on the grid.
            layout: the box's size and which edge a pin goes on, where the defaults do not suit:
                25.4 mm wide and just tall enough, inputs and passive pins left, the others right.

        Returns:
            The sheet symbol; ``symbol["VIN"]`` is where to wire its sheet pin ``VIN``.

        Raises:
            ValueError: the child belongs to another project or netlist, the name or file is
                taken or malformed, or the box is off the grid or too small.
        """
        self._require_new(child, name, file)
        box, pins = lay_out_pins(child.hierarchical_labels(), at=at, layout=layout)
        symbol = SheetSymbol(name=name, file=file, at=at, size=box, pins=pins)
        self.children.append((symbol, child))
        self.root.content.sheets.append(symbol)
        return symbol

    def _require_new(self, child: S, name: str, file: str) -> None:
        _require_name(name)
        if child is self.root or any(c is child for _, c in self.children):
            raise ValueError("this sheet is already part of the design")
        _require_file(file)
        if child.project != self.project:
            raise ValueError(f"the sheet belongs to project {child.project!r}, the design to {self.project!r}")
        if child.netlist != self.netlist:
            raise ValueError("the sheet draws another netlist than the design")
        if any(s.name == name for s, _ in self.children):
            raise ValueError(f"the design already has a sheet named {name!r}")
        if any(s.file == file for s, _ in self.children):
            raise ValueError(f"another sheet is already written to {file}")

    def _sheets(self) -> list[tuple[str, Sheet]]:
        return [(_ROOT, self.root), *((s.name, child) for s, child in self.children)]

    def problems(self, *, memo: SheetMemo | None = None) -> list[str]:
        """Every way the design disagrees with the netlist, each line naming its sheet; empty when it matches.

        Args:
            memo: each sheet's own problems kept from an earlier call (:class:`SheetMemo`); none by default.
        """
        memo = SheetMemo() if memo is None else memo
        found = [f"root sheet: {p}" for p in memo.problems(self.root)]
        for symbol, child in self.children:
            found += [f"sheet {symbol.name}: {p}" for p in memo.problems(child)]
        for symbol, child in self.children:
            found += name_problems(symbol.name, symbol.pins, child.hierarchical_labels())
        found += self._placement_problems()
        return found + self._connection_problems()

    def lint(self, *, decoupling_distance: float = DECOUPLING_DISTANCE, memo: SheetMemo | None = None) -> list[Finding]:
        """Every readability finding of the design, each message naming its sheet like ``problems()``.

        Each sheet is linted on its own (``root sheet: ...``, ``sheet <name>: ...``); the names
        rules run once over all sheets together (``design: ...``). Findings never block ``write()``.

        Args:
            decoupling_distance: how far, in mm, a decoupling capacitor not wired to the pin it
                serves (an IC supply pin or a power output on its net, same sheet) may sit from it.
            memo: each sheet's layout and own findings kept from an earlier call (:class:`SheetMemo`); none by
                default.
        """
        memo = SheetMemo() if memo is None else memo
        found: list[Finding] = []
        for name, sheet in self._sheets():
            where = "root sheet" if name == _ROOT else f"sheet {name}"
            found += [
                replace(f, message=f"{where}: {f.message}")
                for f in memo.lint(sheet, decoupling_distance=decoupling_distance)
            ]
        design = lint_design(self.netlist, [memo.layout(sheet) for _, sheet in self._sheets()])
        return found + [replace(f, message=f"design: {f.message}") for f in design]

    def _placement_problems(self) -> list[str]:
        where: dict[tuple[str, int], list[str]] = defaultdict(list)
        for name, sheet in self._sheets():
            for unit in dict.fromkeys(sheet.placed_units()):
                where[unit].append(name)
        found = [
            f"design: {ref} unit {unit} is placed on sheets {' and '.join(names)}"
            for (ref, unit), names in sorted(where.items())
            if len(names) > 1
        ]
        placed = {ref for ref, _ in where}
        return found + [f"design: {ref} is on no sheet" for ref in sorted(self.netlist.parts) if ref not in placed]

    def _connection_problems(self) -> list[str]:
        drawn = Netlist({}, {f"#{i}": pins for i, pins in enumerate(self.connections())})
        diff = connectivity_diff(self.netlist, drawn)
        found = [
            f"design: the sheets join {_pins(g)} ({_nets(self.netlist, g)}); the netlist does not"
            for g in sorted(diff.only_in_b, key=sorted)
        ]
        return found + [
            f"design: the netlist joins {_pins(g)} ({_nets(self.netlist, g)}); the sheets do not"
            for g in sorted(diff.only_in_a, key=sorted)
        ]

    def connections(self) -> list[frozenset[PinRef]]:
        """The pins each net of the whole design joins, following sheet pins and global power symbols."""
        nodes = [(i, g) for i, (_, sheet) in enumerate(self._sheets()) for g in sheet.drawing().groups]
        sets = DisjointSets(len(nodes))
        for members in _links(nodes, self._labels()).values():
            for i in members[1:]:
                sets.join(members[0], i)
        pins: dict[int, set[PinRef]] = defaultdict(set)
        for i, (_, group) in enumerate(nodes):
            pins[sets.find(i)] |= group.pins
        return [frozenset(p) for p in pins.values()]

    def _labels(self) -> dict[int, tuple[str, set[str]]]:
        """Each child's hierarchical label names and its name, by its index in ``_sheets()``."""
        return {i: (s.name, set(child.hierarchical_labels())) for i, (s, child) in enumerate(self.children, start=1)}

    def text_files(self, root_file: str) -> dict[str, str]:
        """Each file of the design by name, the root file ``root_file`` first.

        Raises:
            SheetError: ``problems()`` is not empty.
            ValueError: ``root_file`` is malformed or is the file of a sheet.
        """
        _require_file(root_file)
        if any(s.file == root_file for s, _ in self.children):
            raise ValueError(f"{root_file} is the file of a sheet; give the root another name")
        problems = self.problems()
        if problems:
            raise SheetError(problems)
        files = {root_file: dumps(SheetWriter(self.root).tree()) + "\n"}
        powers, flags = _counts(self.root)
        for symbol, child in self.children:
            scope = SheetScope(name=symbol.name, power_start=powers, flag_start=flags)
            files[symbol.file] = dumps(SheetWriter(child, scope).tree()) + "\n"
            more_powers, more_flags = _counts(child)
            powers, flags = powers + more_powers, flags + more_flags
        return files


class Schematic(SchematicBase[Sheet]):
    """A design whose sheets are plain :class:`Sheet` objects (see :class:`SchematicBase`)."""

    def _blank(self, *, title: str, paper: str) -> Sheet:
        return Sheet(self.netlist, self.library, project=self.project, title=title, paper=paper)


def _counts(sheet: Sheet) -> tuple[int, int]:
    return sum(t.is_power for t in sheet.content.tags), len(sheet.content.flags)


def _links(
    nodes: list[tuple[int, Group]], labels: Mapping[int, tuple[str, set[str]]]
) -> dict[tuple[str, ...], list[int]]:
    """Node indices that are one net: by global power name, and a child's label with its sheet pin.

    Args:
        nodes: every group of every sheet, with the index of its sheet (0 the root).
        labels: each child's name and hierarchical label names, by sheet index.
    """
    links: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for i, (sheet, group) in enumerate(nodes):
        for name in group.power:
            links["power", name].append(i)
        for child, pin in group.ports:
            links["port", child, pin].append(i)
        child_name, names = labels.get(sheet, ("", set()))
        for name in group.names & names:
            links["port", child_name, name].append(i)
    return links
