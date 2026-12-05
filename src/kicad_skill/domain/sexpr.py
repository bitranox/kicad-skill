# Tokenizer rules adapted from kicad-happy (MIT), see THIRD_PARTY_NOTICES.md
"""KiCad s-expressions: one tokenizer, an analysis view, an editing view and one writer.

The tokenizer follows KiCad's own lexer: a quoted token decodes C escapes (``\\n``, ``\\x41``,
octal ``\\101``; an unknown escape keeps its backslash), ``#`` starts a comment only as the
first thing on its line, an unquoted atom ends only at whitespace, NUL or a parenthesis, and a
quote starts a string only as a token's first character.

Three views share it:

* :func:`parse` (analysis): every atom is a ``str``; KiCad's brace escapes (``{slash}``) are
  decoded and the written form stays reachable through :func:`raw_text`; a quoted ``"hide"`` or
  ``"private"`` is told apart from the keyword by :func:`is_keyword`. Problems (a truncated file,
  lists nested too deep) are reported in :class:`ParseResult`, never raised.
* :func:`loads` (editing): an unquoted atom is a :class:`Symbol`, a number ``int`` or ``float``,
  a quoted atom ``str`` with brace escapes kept as written, so :func:`dumps` writes them back
  unchanged. Any problem raises :class:`SexprError`.

:func:`spans` (surgical editing): every list and atom with its place in the text, so a change
  replaces exactly the characters of what it changes and leaves every other byte as written.
  :func:`dumps` would rewrite a whole board and round its coordinates to 4 decimals, where KiCad
  writes boards with 6.

:func:`dumps` writes a tree tab-indented, the way KiCad 10 writes its files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, TypeAlias, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

__all__ = [
    "MAX_NESTING",
    "Escaped",
    "Expr",
    "Node",
    "ParseResult",
    "QuotedKeyword",
    "SexprError",
    "Span",
    "Symbol",
    "dumps",
    "head",
    "is_keyword",
    "loads",
    "net_name_escape",
    "number",
    "parse",
    "quoted",
    "raw_text",
    "spans",
    "unescape_string",
]

# Far above any KiCad file (a board nests a few dozen levels) and below Python's recursion
# limit, which recursive tree walkers would otherwise hit.
MAX_NESTING = 200


class Symbol(str):
    """An unquoted word such as ``pin`` or ``yes``, told apart from the quoted string ``"pin"``.

    Example:
        >>> Symbol("yes") == "yes", Symbol("yes") == Symbol("yes")
        (False, True)
    """

    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        return type(other) is Symbol and str.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    def __hash__(self) -> int:
        return str.__hash__(self)

    def __repr__(self) -> str:
        return f"Symbol({str.__repr__(self)})"

    def value(self) -> str:
        """The word as a plain ``str``."""
        return str(self)


class Escaped(str):
    """An analysis-view atom whose text carried brace escapes: the value is decoded, ``raw`` as written.

    Example:
        >>> token = parse('(net "A{slash}B")').tree[1]
        >>> token, raw_text(token)
        ('A/B', 'A{slash}B')
    """

    __slots__ = ("raw",)
    raw: str

    def __new__(cls, value: str, raw: str) -> Escaped:
        token = super().__new__(cls, value)
        token.raw = raw
        return token


class QuotedKeyword(str):
    """A quoted analysis-view atom that spells a keyword (``"hide"``, ``"private"``): a string, not the flag."""

    __slots__ = ()


Node: TypeAlias = "str | list[Node]"
Expr: TypeAlias = "Symbol | str | int | float | list[Expr]"


class SexprError(ValueError):
    """The text is not one well-formed s-expression; ``problems`` says why, one line each."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ParseResult:
    """The analysis view of a text: its tree, and why the tree is partial (empty when it is whole)."""

    tree: Node
    problems: tuple[str, ...]


class _Kind(Enum):
    OPEN = "open"
    CLOSE = "close"
    ATOM = "atom"
    QUOTED = "quoted"
    UNTERMINATED = "unterminated"


_TOKEN = re.compile(
    r"""(?P<newline>\n)
       |(?P<space>[ \t\r\0]+)
       |(?P<open>\()
       |(?P<close>\))
       |"(?P<quoted>[^"\\]*(?:\\.[^"\\]*)*)"
       |"(?P<unterminated>.*)
       |(?P<atom>[^ \t\n\r\0()]+)""",
    re.DOTALL | re.VERBOSE,
)
_KINDS = {
    "open": _Kind.OPEN,
    "close": _Kind.CLOSE,
    "atom": _Kind.ATOM,
    "quoted": _Kind.QUOTED,
    "unterminated": _Kind.UNTERMINATED,
}


def _tokens(text: str) -> Iterator[tuple[_Kind, str]]:
    """Every token of ``text`` in order; whitespace and line-start ``#`` comments are dropped."""
    for kind, token, _, _ in _located_tokens(text):
        yield kind, token


def _located_tokens(text: str) -> Iterator[tuple[_Kind, str, int, int]]:
    """Every token of ``text`` with where it starts and ends (quotes included for a quoted one)."""
    pos, at_line_start = 0, True
    # Every character starts one of the alternatives and none matches the empty string, so the
    # match fails exactly at the end of the text.
    while (found := _TOKEN.match(text, pos)) is not None:
        group, pos = found.lastgroup or "", found.end()
        if group in ("newline", "space"):
            at_line_start = at_line_start or group == "newline"
            continue
        token = found.group(group)
        if at_line_start and group == "atom" and token.startswith("#"):
            newline = text.find("\n", found.start())
            pos = len(text) if newline < 0 else newline
            continue
        at_line_start = False
        yield _KINDS[group], token, found.start(), found.end()


_C_ESCAPES = {"a": "\x07", "b": "\x08", "f": "\x0c", "n": "\n", "r": "\r", "t": "\t", "v": "\x0b", '"': '"', "\\": "\\"}
_C_ESCAPE = re.compile(r"\\(x[0-9A-Fa-f]{1,2}|[0-7]{1,3}|.)", re.DOTALL)


def _escape_bytes(code: str) -> bytes:
    if code[0] == "x" and len(code) > 1:
        return bytes([int(code[1:], 16)])
    if code[0] in "01234567":
        return bytes([int(code, 8) & 0xFF])
    if code in _C_ESCAPES:
        return _C_ESCAPES[code].encode()
    return ("\\" + code).encode("utf-8", "surrogatepass")


def _unescape_quoted(written: str) -> str:
    """A quoted token's text as KiCad reads it: ``\\x`` and octal escapes are raw bytes read as UTF-8."""
    if "\\" not in written:
        return written
    out = bytearray()
    pos = 0
    for found in _C_ESCAPE.finditer(written):
        out += written[pos : found.start()].encode("utf-8", "surrogatepass")
        out += _escape_bytes(found.group(1))
        pos = found.end()
    out += written[pos:].encode("utf-8", "surrogatepass")
    return out.decode("utf-8", "replace")


# KiCad's UnescapeString table (common/string_utils.cpp).
_BRACE_TOKENS = {
    "dblquote": '"',
    "quote": "'",
    "lt": "<",
    "gt": ">",
    "backslash": "\\",
    "slash": "/",
    "bar": "|",
    "comma": ",",
    "colon": ":",
    "space": " ",
    "dollar": "$",
    "tab": "\t",
    "return": "\n",
    "brace": "{",
}
_DEPTH_STEP = {"{": 1, "}": -1}
# A brace group after one of these is KiCad markup (${VAR}, ~{overbar}, ^{super}, _{sub}), not an escape.
_MARKUP_PREFIXES = frozenset("$~^_")


def _closing_brace(text: str, start: int) -> int:
    """Index of the ``}`` closing the ``{`` at ``start``, or ``len(text)`` when it is never closed."""
    depth = 0
    for index in range(start, len(text)):
        depth += _DEPTH_STEP.get(text[index], 0)
        if depth == 0:
            return index
    return len(text)


def _brace_group(text: str, start: int, prefix: str) -> tuple[str, int]:
    """The decoded brace group at ``start`` and the index after it."""
    end = _closing_brace(text, start)
    inner = text[start + 1 : end]
    if end >= len(text):
        return "{" + unescape_string(inner), end
    if prefix in _MARKUP_PREFIXES or inner not in _BRACE_TOKENS:
        return "{" + unescape_string(inner) + "}", end + 1
    return _BRACE_TOKENS[inner], end + 1


def unescape_string(text: str) -> str:
    """The text KiCad shows for an escaped name (KiCad's ``UnescapeString``).

    Example:
        >>> unescape_string("A{slash}B"), unescape_string("~{RESET}"), unescape_string("{nope}")
        ('A/B', '~{RESET}', '{nope}')
    """
    if "{" not in text:
        return text
    out: list[str] = []
    pos, prefix = 0, ""
    while pos < len(text):
        if text[pos] != "{":
            prefix = text[pos]
            out.append(prefix)
            pos += 1
            continue
        decoded, pos = _brace_group(text, pos, prefix)
        out.append(decoded)
        prefix = text[pos - 1]
    return "".join(out)


def net_name_escape(text: str) -> str:
    """A net name as KiCad writes it (``EscapeString`` for net names): ``/`` becomes ``{slash}``.

    Example:
        >>> net_name_escape("A/B")
        'A{slash}B'
    """
    return text.replace("/", "{slash}").replace("\n", "").replace("\r", "")


def raw_text(token: str) -> str:
    """An analysis-view atom's text as written in the file, brace escapes kept."""
    return token.raw if isinstance(token, Escaped) else str(token)


_KEYWORD_LOOKALIKES = frozenset({"hide", "private"})


def is_keyword(token: object, word: str) -> bool:
    """True only for an unquoted analysis-view atom equal to ``word``: a quoted ``"hide"`` is a string.

    Example:
        >>> tree = parse('(pin "hide" hide)').tree
        >>> is_keyword(tree[1], "hide"), is_keyword(tree[2], "hide")
        (False, True)
    """
    return isinstance(token, str) and token == word and not isinstance(token, QuotedKeyword)


def _analysis_atom(written: str) -> str:
    decoded = unescape_string(written)
    return written if decoded == written else Escaped(decoded, written)


def _analysis_quoted(written: str) -> str:
    token = _analysis_atom(_unescape_quoted(written))
    return QuotedKeyword(token) if token in _KEYWORD_LOOKALIKES else token


_INTEGER = re.compile(r"[+-]?[0-9]+")
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _editing_atom(written: str) -> Expr:
    if _INTEGER.fullmatch(written):
        return int(written)
    if _DECIMAL.fullmatch(written):
        return float(written)
    return Symbol(written)


class _TreeBuilder:
    """Nests a token stream into lists, recording why the result is partial."""

    def __init__(self, atom: Callable[[str], object], quoted: Callable[[str], object]) -> None:
        self.atom, self.quoted = atom, quoted
        self.top: list[object] = []
        self.stack: list[list[object]] = [self.top]
        self.skipped = 0  # depth inside a list left out for nesting too deep
        self.problems: list[str] = []

    def open(self) -> None:
        if self.skipped or len(self.stack) > MAX_NESTING:
            if not self.skipped:
                self.problems.append(f"lists nest deeper than {MAX_NESTING} levels; the deeper ones are left out")
            self.skipped += 1
            return
        child: list[object] = []
        self.stack[-1].append(child)
        self.stack.append(child)

    def close(self) -> None:
        if self.skipped:
            self.skipped -= 1
        elif len(self.stack) > 1:
            self.stack.pop()
        else:
            self.problems.append("a ')' closes no open list")

    def leaf(self, kind: _Kind, text: str) -> None:
        if self.skipped:
            return
        if kind is _Kind.UNTERMINATED:
            self.problems.append("a quoted string is never closed")
        self.stack[-1].append(self.atom(text) if kind is _Kind.ATOM else self.quoted(text))

    def feed(self, kind: _Kind, text: str) -> None:
        if kind is _Kind.OPEN:
            self.open()
        elif kind is _Kind.CLOSE:
            self.close()
        else:
            self.leaf(kind, text)

    def result(self) -> tuple[object, list[str]]:
        if not self.top:
            raise SexprError(["the text holds no s-expression"])
        problems = list(self.problems)
        if len(self.stack) > 1 or self.skipped:
            problems.append(f"the text ends inside {len(self.stack) - 1 + self.skipped} open list(s)")
        if len(self.top) > 1:
            problems.append(f"{len(self.top) - 1} more expression(s) follow the first one; only the first is read")
        return self.top[0], problems


def _build(text: str, atom: Callable[[str], object], quoted: Callable[[str], object]) -> tuple[object, list[str]]:
    builder = _TreeBuilder(atom, quoted)
    for kind, token in _tokens(text):
        builder.feed(kind, token)
    return builder.result()


def parse(text: str) -> ParseResult:
    """The analysis view of ``text``: atoms as ``str`` with brace escapes decoded.

    Raises:
        SexprError: the text holds no expression at all. Every other problem is reported in
            ``ParseResult.problems`` with the partial tree.

    Example:
        >>> result = parse('(net (code 3) (name "/A{slash}B"))')
        >>> result.tree, result.problems
        (['net', ['code', '3'], ['name', '/A/B']], ())
    """
    tree, problems = _build(text, _analysis_atom, _analysis_quoted)
    return ParseResult(cast("Node", tree), tuple(problems))


def loads(text: str) -> Expr:
    """The editing view of ``text``: ``Symbol`` words, ``int``/``float`` numbers, quoted ``str`` as written.

    Raises:
        SexprError: the text is not exactly one well-formed expression.

    Example:
        >>> loads('(at 1.27 -2 "A{slash}B")')
        [Symbol('at'), 1.27, -2, 'A{slash}B']
    """
    tree, problems = _build(text, _editing_atom, _unescape_quoted)
    if problems:
        raise SexprError(problems)
    return cast("Expr", tree)


def number(value: float) -> str:
    """A coordinate or size as KiCad writes it: at most 4 decimals, no trailing zeros, no ``-0``.

    Example:
        >>> number(3.8100000001), number(100.0), number(-0.0)
        ('3.81', '100', '0')
    """
    text = f"{round(value, 4):.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


_QUOTE_ESCAPES = str.maketrans({"\\": "\\\\", '"': '\\"', "\n": "\\n"})


def quoted(text: str) -> str:
    """``text`` as a quoted atom, the way KiCad writes a string: backslash, quote and newline escaped.

    Example:
        >>> quoted('say "hi"')
        '"say \\\\"hi\\\\""'
    """
    return '"' + text.translate(_QUOTE_ESCAPES) + '"'


def _atom(node: object) -> str:
    if isinstance(node, Symbol):
        return str(node)
    if isinstance(node, bool):
        return "yes" if node else "no"
    if isinstance(node, (int, float)):
        return number(float(node))
    return quoted(str(node))


def _dump(node: object, indent: int, lines: list[str]) -> None:
    pad = "\t" * indent
    if not isinstance(node, list):
        lines.append(pad + _atom(node))
        return
    items = cast("list[object]", node)
    split = next((i for i, item in enumerate(items) if isinstance(item, list)), len(items))
    opening = pad + "(" + " ".join(_atom(item) for item in items[:split])
    if split == len(items):
        lines.append(opening + ")")
        return
    lines.append(opening)
    for item in items[split:]:
        _dump(item, indent + 1, lines)
    lines.append(pad + ")")


def dumps(node: object) -> str:
    """Write ``node`` tab-indented, each nested list on its own line.

    A ``list`` is a list, a :class:`Symbol` a bare word, a ``bool`` ``yes``/``no``, an ``int`` or
    ``float`` a number (see :func:`number`), and anything else the quoted text of ``str(node)``.

    The atoms before a list's first child stay on its opening line; everything after that,
    atoms included, gets a line of its own, so the order of items never changes.

    Example:
        >>> print(dumps([Symbol("a"), [Symbol("b"), 1], "x"]).replace(chr(9), "<TAB>"))
        (a
        <TAB>(b 1)
        <TAB>"x"
        )
    """
    lines: list[str] = []
    _dump(node, 0, lines)
    return "\n".join(lines)


def head(node: object) -> str:
    """The keyword an editing-view list starts with (``"pin"`` for ``(pin ...)``), else ``""``.

    Example:
        >>> head([Symbol("pin"), 1]), head(["pin", 1])
        ('pin', '')
    """
    if isinstance(node, list) and node:
        first = cast("list[object]", node)[0]
        if isinstance(first, Symbol):
            return str(first)
    return ""


@dataclass(frozen=True)
class Span:
    """One list or atom of a text and where it sits: ``text[start:end]`` is exactly what was written.

    Attributes:
        start: the offset of its first character (an opening parenthesis or quote included).
        end: the offset just past its last character.
        text: an atom's value: an unquoted atom as written, a quoted one without its quotes and
            with its C escapes decoded; empty for a list.
        quoted: the atom was written in quotes.
        items: a list's items in order; empty for an atom.
        is_list: it is a list.
    """

    start: int
    end: int
    text: str = ""
    quoted: bool = False
    items: tuple[Span, ...] = ()
    is_list: bool = False

    @property
    def head(self) -> str:
        """The keyword a list starts with (``at`` for ``(at 1 2)``), else ``""``."""
        if self.is_list and self.items and not self.items[0].is_list and not self.items[0].quoted:
            return self.items[0].text
        return ""


def _span_close(stack: list[tuple[int, list[Span]]], end: int) -> None:
    if len(stack) == 1:  # only the root holder is left: no list is open
        raise SexprError(["a ')' closes no open list"])
    start, items = stack.pop()
    stack[-1][1].append(Span(start=start, end=end, items=tuple(items), is_list=True))


def spans(text: str) -> Span:
    """Every list and atom of ``text`` with its place in the text (see :class:`Span`).

    Raises:
        SexprError: the text is not exactly one well-formed expression.

    Example:
        >>> at = spans("(at 1.5 -2)")
        >>> at.head, [item.text for item in at.items], (at.items[2].start, at.items[2].end)
        ('at', ['at', '1.5', '-2'], (8, 10))
    """
    stack: list[tuple[int, list[Span]]] = [(0, [])]
    for kind, token, start, end in _located_tokens(text):
        if kind is _Kind.OPEN:
            if len(stack) > MAX_NESTING:
                raise SexprError([f"lists nest deeper than {MAX_NESTING} levels"])
            stack.append((start, []))
        elif kind is _Kind.CLOSE:
            _span_close(stack, end)
        elif kind is _Kind.UNTERMINATED:
            raise SexprError(["a quoted string is never closed"])
        else:
            quoted = kind is _Kind.QUOTED
            value = _unescape_quoted(token) if quoted else token
            stack[-1][1].append(Span(start=start, end=end, text=value, quoted=quoted))
    top = stack[0][1]
    if len(stack) > 1 or len(top) != 1:
        raise SexprError([f"expected one whole expression; {len(stack) - 1} list(s) left open, {len(top)} at the top"])
    return top[0]
