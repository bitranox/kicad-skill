"""The nets a router run acts on, as KiCadRoutingTools picks them, and the same run with some of them left out.

An undo of a net a routed block holds changes nothing, since the router undoes no part of a net with a locked item. A
command that wants to say so, or to go on with the other nets, has to know which nets a name, a pattern or a part
stands for before the router starts. :func:`run_nets` answers that from the arguments of the run and the board, by the
rules of the pinned build's ``--nets`` and ``--component``:

* names and patterns are held against the names in the file, by :func:`fnmatch.fnmatchcase`; one without a ``/`` also
  against the last part of a sheet path (``AIN_V`` picks ``/x/AIN_V``). A name with a ``[`` that names a net means that
  net, not a pattern;
* ``!NAME`` takes nets out again, those a later pattern would add included; exclusions alone stand for every other net;
* a pattern picks no ``unconnected-*`` net, unless one part has two pads or more on it that the part does not join
  itself; the net's own name does;
* parts alone stand for the nets on their pads without the power nets; with ``--nets`` beside them, for those nets of
  theirs that the patterns pick.

A name no net has is left out here; the router warns of it and goes on.

Example:
    >>> board = '(kicad_pcb (segment (net "/x/AIN_V")) (segment (net "B")))'
    >>> sorted(run_nets(("--nets", "AIN_V", "--undo"), board)), sorted(run_nets(("--nets", "!B", "--undo"), board))
    (['/x/AIN_V'], ['/x/AIN_V'])
    >>> without_nets(("--nets", "*", "--undo"), board, ["B"])
    ('--nets', '*', '!B', '--undo')
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Final

from kicad_skill.domain.pcb.frame import reference
from kicad_skill.domain.routing.copper import board_span, item_net, net_numbers
from kicad_skill.domain.routing.raw_names import arg_groups, board_names, exact_name, with_raw_names
from kicad_skill.domain.routing.rules import krt_name, reference_matches
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from kicad_skill.domain.sexpr import Span

__all__ = ["names_to_type", "run_nets", "without_nets"]

_NETS: Final = "--nets"
_PARTS: Final = "--component"
_UNCONNECTED: Final = "unconnected-"
#: The nets a part does not stand for by itself, upper case.
_POWER: Final = ("*GND*", "*VCC*", "*VDD*", "+*V", "-*V", "UNCONNECTED-*")


@dataclass(frozen=True)
class _Board:
    """What the router's choice of nets depends on.

    Attributes:
        names: every net's name, as the file holds it.
        pool: those a pattern can pick.
        parts: the nets on each part's pads, by reference.
    """

    names: frozenset[str]
    pool: frozenset[str]
    parts: Mapping[str, frozenset[str]]


def _children(item: Span, head: str) -> list[Span]:
    return [child for child in item.items if child.is_list and child.head == head]


def _jumpered(footprint: Span) -> list[set[str]] | None:
    """The groups of pad numbers the part joins itself; ``None`` when it joins every pad of one number."""
    same = _children(footprint, "duplicate_pad_numbers_are_jumpers")
    if any(len(child.items) > 1 and child.items[1].text == "yes" for child in same):
        return None
    groups = (group for child in _children(footprint, "jumper_pad_groups") for group in child.items if group.is_list)
    return [{number.text for number in group.items} for group in groups]


def _open_doubles(footprint: Span, pads: Iterable[tuple[str, str]]) -> set[str]:
    """The ``unconnected-*`` nets on two pads or more of ``footprint`` that the part does not join itself."""
    numbers: defaultdict[str, list[str]] = defaultdict(list)
    for number, net in pads:
        if net.lower().startswith(_UNCONNECTED):
            numbers[net].append(number)
    joined = _jumpered(footprint)
    return {
        net
        for net, found in numbers.items()
        if len(found) > 1
        and not (len(set(found)) == 1 if joined is None else any(set(found) <= group for group in joined))
    }


def _read(text: str) -> _Board:
    board = board_span(text)
    numbered = net_numbers(board)
    parts: defaultdict[str, set[str]] = defaultdict(set)
    doubles: set[str] = set()
    for footprint in _children(board, "footprint"):
        numbers = [(pad.items[1].text, item_net(pad, numbered)) for pad in _children(footprint, "pad")]
        pads = [(number, net) for number, net in numbers if net]
        parts[reference(footprint)] |= {net for _, net in pads}
        doubles |= _open_doubles(footprint, pads)
    # one automatic name on several parts is a clash of names, not a net to join
    doubles = {net for net in doubles if sum(net in nets for nets in parts.values()) == 1}
    names = frozenset(name for name in board_names(text) if name)
    pool = frozenset(name for name in names if not name.lower().startswith(_UNCONNECTED)) | doubles
    return _Board(names, pool, {ref: frozenset(nets) for ref, nets in parts.items()})


def _leaf(name: str) -> str:
    return name.rsplit("/", 1)[-1]


def _names_a_net(pattern: str, names: Collection[str]) -> bool:
    return pattern in names or ("/" not in pattern and any(_leaf(name) == pattern for name in names))


def _wild(pattern: str) -> bool:
    return "*" in pattern or "?" in pattern


def _matching(pattern: str, board: _Board) -> set[str]:
    """The nets of the pool ``pattern`` picks."""
    literal = "[" in pattern and not _wild(pattern) and _names_a_net(pattern, board.names)

    def picks(name: str) -> bool:
        return name == pattern if literal else fnmatchcase(name, pattern) or name == pattern

    return {name for name in board.pool if picks(name) or ("/" not in pattern and picks(_leaf(name)))}


def _picked(patterns: Sequence[str], board: _Board) -> set[str]:
    """The nets ``--nets`` with ``patterns`` stands for."""

    def excludes(pattern: str) -> bool:
        return pattern.startswith("!") and pattern not in board.names

    found: set[str] = set()
    out: set[str] = set()
    for pattern in ("*", *patterns) if all(map(excludes, patterns)) else patterns:
        if excludes(pattern):
            gone = _matching(pattern[1:], board)
            out |= gone if _wild(pattern) else {*gone, pattern[1:]}
            found -= gone
            continue
        wanted = pattern[1:] if pattern.startswith("\\!") else pattern
        matches = _matching(wanted, board)
        # its own name picks a net no pattern does
        named = {wanted} & board.names if not matches and not _wild(wanted) else set[str]()
        found |= (matches | named) - out
    return found


def _on_parts(references: Sequence[str], board: _Board) -> set[str]:
    known = ((ref, nets) for ref, nets in board.parts.items() if ref)
    chosen = (nets for ref, nets in known if any(reference_matches(ref, wanted) for wanted in references))
    return {net for nets in chosen for net in nets}


def _selected(args: Sequence[str], board: _Board) -> frozenset[str]:
    groups = dict(arg_groups(args))
    patterns = [pattern.strip() for pattern in groups.get(_NETS, ()) if pattern.strip()]
    if not (references := groups.get(_PARTS, ())):
        return frozenset(_picked(patterns, board))
    nets = _on_parts(references, board)
    if patterns:
        return frozenset(nets & _picked(patterns, board))
    return frozenset(net for net in nets if not any(fnmatchcase(net.upper(), power) for power in _POWER))


def run_nets(args: Sequence[str], text: str) -> frozenset[str]:
    """The nets the router run ``args`` acts on, by the names the board ``text`` holds (see the module text).

    Args:
        args: the ``route.py`` arguments after the board, nets named as KiCad shows them or as the file holds them.
        text: the ``.kicad_pcb`` text the run would read.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return _selected(with_raw_names(args, text), _read(text))


def names_to_type(nets: Collection[str], text: str) -> dict[str, str | None]:
    """What to give a command for each of the ``nets`` of the board ``text``, so that it takes these and no others.

    A command reads a net's name as a pattern, so ``GND*`` alone would take ``GND/SIG`` along. Each net is named as
    KiCad shows it where that picks it and none but ``nets``, else by :func:`exact_name`, else not at all (``None``):
    the router trims a name, so none picks a net whose name ends in a blank.

    Args:
        nets: nets of the board, by the names the file holds.
        text: the ``.kicad_pcb`` text.

    Raises:
        BoardFileError: the text is not a whole board.

    Example:
        >>> board = '(kicad_pcb (segment (net "GND*")) (segment (net "GND/SIG")) (segment (net "-GND")))'
        >>> names_to_type(["GND*", "-GND"], board)
        {'-GND': '-GND', 'GND*': 'GN[D/][*]'}
    """
    wanted = frozenset(nets)

    def picks(name: str, net: str) -> bool:
        picked = run_nets((_NETS, krt_name(name)), text)
        return net in picked and picked <= wanted

    return {
        net: next((name for name in (unescape_string(net), exact_name(net)) if picks(name, net)), None)
        for net in sorted(wanted)
    }


def _only(name: str, board: _Board) -> str:
    """The plainest pattern that picks the net ``name`` and no other."""
    plain = krt_name(name)
    return plain if _picked([plain], board) == {name} else exact_name(name)


def _all_but(name: str, board: _Board) -> str:
    """The exclusion of the net ``name`` and no other; ``!NAME`` itself may be a net, which it would add."""
    plain = f"!{_only(name, board)}"
    return plain if plain not in board.names else f"!{exact_name(name)}"


def without_nets(args: Sequence[str], text: str, left_out: Collection[str]) -> tuple[str, ...]:
    """The router run ``args`` with the nets ``left_out`` taken out of what it acts on; ``()`` when none is left.

    The run keeps its own names and patterns, so the router still says which of them it does not know. Parts without
    ``--nets`` get their other nets named, since ``--nets`` beside them takes in the power nets they leave out.

    Args:
        args: the ``route.py`` arguments after the board, a flag first.
        text: the ``.kicad_pcb`` text the run would read.
        left_out: nets to leave as they are, by the names the file holds.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    board = _read(text)
    raw = with_raw_names(args, text)
    acted = _selected(raw, board)
    if not (gone := acted & set(left_out)):
        return tuple(args)
    if gone == acted:
        return ()
    groups = arg_groups(raw)
    exclusions = tuple(_all_but(net, board) for net in sorted(gone))
    out: list[str] = []
    given = dict(groups).get(_NETS)
    if given is None:
        parts = _PARTS in dict(groups)
        given = tuple(_only(net, board) for net in sorted(acted - gone)) if parts else ("*",)
        groups = [(_NETS, given), *groups]
    for flag, values in groups:
        out += [flag, *values, *(exclusions if flag == _NETS else ())]
    return tuple(out)
