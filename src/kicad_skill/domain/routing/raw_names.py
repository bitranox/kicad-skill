"""The net names of a router run, and of copper added to a board, as the board file holds them.

KiCad shows a net's name decoded: a label ``PB0/MOSI`` is the net ``PB0/MOSI`` everywhere a person reads it, and
``PB0{slash}MOSI`` in the ``.kicad_pcb``, where a bare ``/`` separates sheets. Every command here works with the shown
name; KiCadRoutingTools matches ``--nets``, ``--power-nets``, ``--rip-existing-nets`` and the names in a
``--keep-away`` rule against the name in the file. :func:`with_raw_names` puts the file's name in, last, when the
arguments and the board are both at hand. The shown name alone would not do: ``/a/b`` is the shown form of ``/a/b``
and of ``/a{slash}b``, and only the board tells which it has.

KiCad reads a board the same way: a zone, a track or a via written on ``PB0/MOSI`` is on a second net of that name,
not on ``PB0{slash}MOSI``; only a via over filled copper is put on that copper's net. :func:`with_raw_nets` gives new
items the file's name before they go onto the board.

A pattern that reads a net in the file already is left alone, so a run without escaped names keeps its arguments.
Where a shown name or a pattern stands for escaped nets, each is named on its own, by a pattern that matches it and no
other: the characters ``fnmatch`` would read are bracketed, and a name without a ``/``, which the router also holds
against the last part of every sheet path, carries one in a bracket (``MOS[I/]``), which stops that.

Example:
    >>> board = '(kicad_pcb (segment (net "/PB0{slash}MOSI")) (segment (net "B")))'
    >>> with_raw_names(("--nets", "/PB0/MOSI", "B", "--undo"), board)
    ('--nets', '/PB0{slash}MOSI', 'B', '--undo')
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from glob import escape
from typing import TYPE_CHECKING

from kicad_skill.domain.routing.rules import krt_name
from kicad_skill.domain.sexpr import parse, quoted, raw_text

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

__all__ = ["arg_groups", "board_names", "exact_name", "with_raw_names", "with_raw_nets"]

_NAME_FLAGS = frozenset({"--nets", "--power-nets", "--rip-existing-nets"})
_WIDTHS = "--power-nets-widths"
_KEEP_AWAY = "--keep-away"
#: Every ``(net "NAME")`` or ``(net 3 "NAME")``; a quote inside another string is escaped, so none matches there.
_NET = re.compile(r'\(net\s+(?:\d+\s+)?"(?:[^"\\]|\\.)*"\s*\)')
#: The name in an item's ``(net "NAME")`` and ``(net_name "NAME")``.
_ITEM_NET = re.compile(r'(?<=\(net )"(?:[^"\\]|\\.)*"|(?<=\(net_name )"(?:[^"\\]|\\.)*"')


def board_names(text: str) -> dict[str, str]:
    """The name KiCad shows for each net of the board, by the name the file holds."""
    names: dict[str, str] = {}
    for written in set(_NET.findall(text)):
        token = parse(written).tree[-1]
        if isinstance(token, str):
            names[raw_text(token)] = str(token)
    return names


def exact_name(raw: str) -> str:
    """The pattern that matches the file's name ``raw`` and no other net.

    Example:
        >>> exact_name("MOSI"), exact_name("/a/MOSI"), exact_name("+")
        ('MOS[I/]', '/a/MOSI', '[/+]')
    """
    if "/" not in raw:
        at = max((index for index, char in enumerate(raw) if char.isalnum()), default=len(raw) - 1)
        head, tail = _exact_head(raw[:at]) if at else "", escape(raw[at + 1 :])
        # a "]" ends a bracket unless it comes first, and a "!" or "^" in first place turns it round
        either = f"{raw[at]}/" if raw[at].isalnum() or raw[at] == "]" else f"/{raw[at]}"
        return f"{head}[{either}]{tail}"
    return _exact_head(raw)


def _exact_head(raw: str) -> str:
    """``raw`` with nothing the router reads as a flag, an exclusion or a pattern."""
    return f"[ -!]{escape(raw[1:])}" if raw.startswith("!") else krt_name(escape(raw))


def _expanded(pattern: str, names: Mapping[str, str]) -> tuple[str, ...]:
    """``pattern``, and the nets of the board it names only as KiCad shows them."""
    alike = [raw for raw, shown in names.items() if pattern == krt_name(shown)]
    found = alike or [raw for raw, shown in names.items() if fnmatchcase(shown, pattern)]
    unread = sorted(raw for raw in found if raw != names[raw] and not fnmatchcase(raw, pattern))
    kept = () if unread and len(unread) == len(found) else (pattern,)
    return (*kept, *map(exact_name, unread))


def _expanded_rule(rule: str, names: Mapping[str, str]) -> str:
    """A ``--keep-away`` value (``A,B:C:0.5``) with both sides' nets expanded, a space in a name written ``?``."""
    *sides, gap = rule.split(":")
    named = (",".join(new for name in side.split(",") for new in _expanded(name, names)) for side in sides)
    return ":".join((*(side.replace(" ", "?") for side in named), gap))


def arg_groups(args: Sequence[str]) -> list[tuple[str, tuple[str, ...]]]:
    """The arguments as flags, each with the values after it."""
    starts = [at for at, arg in enumerate(args) if arg.startswith("--")]
    ends = [*starts[1:], len(args)]
    return [(args[start], tuple(args[start + 1 : end])) for start, end in zip(starts, ends, strict=True)]


def with_raw_names(args: Sequence[str], text: str) -> tuple[str, ...]:
    """The ``route.py`` arguments ``args`` with every net named as the board ``text`` holds it (see the module text).

    Args:
        args: the arguments after the board, a flag first, the nets named as KiCad shows them.
        text: the ``.kicad_pcb`` text the run will read.

    Returns:
        The arguments to run with; a power-net pattern that stands for several nets has its width once for each.
    """
    names = board_names(text)
    if all(raw == shown for raw, shown in names.items()):
        return tuple(args)
    groups = arg_groups(args)
    powered = dict(groups).get("--power-nets", ())
    out: list[str] = []
    for flag, values in groups:
        out.append(flag)
        if flag in _NAME_FLAGS:
            out += [name for value in values for name in _expanded(value, names)]
        elif flag == _WIDTHS:
            out += [width for value, width in zip(powered, values, strict=True) for _ in _expanded(value, names)]
        elif flag == _KEEP_AWAY:
            out += [_expanded_rule(value, names) for value in values]
        else:
            out += values
    return tuple(out)


def with_raw_nets(items: Iterable[str], text: str) -> list[str]:
    """New board items with every net named as the board ``text`` holds it (see the module text).

    A net the board holds under the very name an item gives, or not at all, stays as it is.

    Args:
        items: board items (tracks, vias, zones), their nets named as KiCad shows them.
        text: the ``.kicad_pcb`` text they are for.

    Example:
        >>> with_raw_nets(['(via (net "PWR/GND"))'], '(kicad_pcb (segment (net "PWR{slash}GND")))')
        ['(via (net "PWR{slash}GND"))']
    """
    names = board_names(text)
    held = {quoted(shown): quoted(raw) for raw, shown in names.items() if raw != shown and shown not in names}
    return [_ITEM_NET.sub(lambda name: held.get(name.group(), name.group()), item) for item in items]
