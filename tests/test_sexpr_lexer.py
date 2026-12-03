"""The one s-expression tokenizer and its two views: KiCad's lexer rules, problems, round trips."""

from __future__ import annotations

import operator
from typing import Any, cast

import pytest

from kicad_skill.domain.sexpr import (
    MAX_NESTING,
    Escaped,
    SexprError,
    Symbol,
    dumps,
    head,
    is_keyword,
    loads,
    net_name_escape,
    parse,
    raw_text,
    unescape_string,
)


@pytest.mark.parametrize(
    ("written", "read"),
    [
        (r"a\nb", "a\nb"),
        (r"a\tb", "a\tb"),
        (r"a\rb", "a\rb"),
        (r"\a\b\f\v", "\x07\x08\x0c\x0b"),
        (r"say \"hi\"", 'say "hi"'),
        (r"back\\slash", "back\\slash"),
        (r"\x41\x4a", "AJ"),
        (r"\x4", "\x04"),
        (r"\101\7", "A\x07"),
        (r"\xc3\xa9", chr(0xE9)),
        (r"\q stays", "\\q stays"),
        (r"\xZZ", "\\xZZ"),
    ],
)
def test_a_quoted_token_decodes_c_escapes_in_both_views(written: str, read: str) -> None:
    text = f'(t "{written}")'
    assert parse(text).tree == ["t", read]
    assert loads(text) == [Symbol("t"), read]


def test_the_analysis_view_decodes_brace_escapes_and_keeps_the_written_form() -> None:
    tree = parse('(net "/A{slash}B" plain)').tree
    assert isinstance(tree, list)
    name = tree[1]
    assert name == "/A/B"
    assert isinstance(name, Escaped)
    assert raw_text(name) == "/A{slash}B"
    plain = tree[2]
    assert isinstance(plain, str)
    assert raw_text(plain) == "plain"


def test_the_editing_view_keeps_brace_escapes_as_written() -> None:
    assert loads('(net "/A{slash}B")') == [Symbol("net"), "/A{slash}B"]


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("A{slash}B", "A/B"),
        ("{dblquote}x{dblquote}", '"x"'),
        ("a{comma}b{colon}c{space}d{dollar}", "a,b:c d$"),
        ("~{RESET}", "~{RESET}"),
        ("${VAR}", "${VAR}"),
        ("{nope}", "{nope}"),
        ("{slash", "{slash"),
        ("{", "{"),
        ("{{slash}}", "{/}"),
    ],
)
def test_unescape_string_shows_names_as_kicad_does(text: str, shown: str) -> None:
    assert unescape_string(text) == shown


def test_a_net_name_escaped_for_kicad_reads_back_unescaped() -> None:
    escaped = net_name_escape("/power/+5V\n")
    assert escaped == "{slash}power{slash}+5V"
    assert unescape_string(escaped) == "/power/+5V"


def test_a_hash_starts_a_comment_only_as_the_first_thing_on_its_line() -> None:
    text = "# file comment (\n(a #b c\n  # indented comment )\n\t#tabbed comment\n d)"
    result = parse(text)
    assert result.tree == ["a", "#b", "c", "d"]
    assert result.problems == ()
    assert loads(text) == [Symbol("a"), Symbol("#b"), Symbol("c"), Symbol("d")]


def test_an_atom_ends_only_at_whitespace_nul_or_a_parenthesis() -> None:
    assert parse('(a"b c\x00d e;f[g]h)').tree == ['a"b', "c", "d", "e;f[g]h"]


def test_a_quote_starts_a_string_only_as_a_token_s_first_character() -> None:
    assert loads('(x a"b "c d")') == [Symbol("x"), Symbol('a"b'), "c d"]


def test_a_quoted_keyword_lookalike_is_a_string_not_the_flag() -> None:
    tree = parse('(pin "hide" hide "private" private "other")').tree
    assert [is_keyword(token, "hide") for token in tree[1:3]] == [False, True]
    assert [is_keyword(token, "private") for token in tree[3:5]] == [False, True]
    assert tree[1] == "hide"  # still compares equal as text
    assert not is_keyword(["hide"], "hide")


def test_lists_nested_too_deep_are_left_out_with_a_problem_not_a_crash() -> None:
    depth = MAX_NESTING + 5
    text = "(" * depth + "x" + ")" * depth + " "
    result = parse(text)
    assert result.problems == (f"lists nest deeper than {MAX_NESTING} levels; the deeper ones are left out",)
    node: Any = result.tree
    lists = 0
    while isinstance(node, list):
        lists += 1
        items = cast("list[Any]", node)
        node = items[0] if items else None
    assert lists == MAX_NESTING
    with pytest.raises(SexprError, match="nest deeper"):
        loads(text)


def test_a_nested_list_at_the_cap_is_kept_whole() -> None:
    text = "(" * MAX_NESTING + "x" + ")" * MAX_NESTING
    assert parse(text).problems == ()


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("(kicad_sch (version 1) (paper", "the text ends inside 2 open list(s)"),
        ('(a "never closed)', "a quoted string is never closed"),
        ("(a) b", "1 more expression(s) follow the first one; only the first is read"),
        (") (a)", "a ')' closes no open list"),
    ],
)
def test_broken_input_is_reported_by_parse_and_refused_by_loads(text: str, problem: str) -> None:
    assert problem in parse(text).problems
    with pytest.raises(SexprError) as caught:
        loads(text)
    assert problem in caught.value.problems


def test_a_truncated_file_keeps_what_was_read() -> None:
    assert parse("(kicad_sch (version 1) (paper").tree == ["kicad_sch", ["version", "1"], ["paper"]]


@pytest.mark.parametrize("text", ["", "   \n\t", "# only a comment\n"])
def test_text_without_any_expression_is_refused_by_both_views(text: str) -> None:
    with pytest.raises(SexprError, match="no s-expression"):
        parse(text)
    with pytest.raises(SexprError, match="no s-expression"):
        loads(text)


def test_numbers_read_as_int_or_float_and_other_words_as_symbols() -> None:
    tree = loads("(n 7 -3 +2 0.5 -1.27 .5 3. 1e3 2.5E-2 inf nan 1_000 1-2 0x10 abc)")
    assert tree == [
        Symbol("n"),
        7,
        -3,
        2,
        0.5,
        -1.27,
        0.5,
        3.0,
        1000.0,
        0.025,
        Symbol("inf"),
        Symbol("nan"),
        Symbol("1_000"),
        Symbol("1-2"),
        Symbol("0x10"),
        Symbol("abc"),
    ]
    assert isinstance(tree, list)
    assert all(type(x) is int for x in tree[1:4])


def test_every_atom_kind_survives_a_round_trip() -> None:
    tree = [
        Symbol("all"),
        Symbol("yes"),
        42,
        -7,
        1.27,
        "plain",
        "",
        'quote " and \\ backslash',
        "two\nlines",
        "A{slash}B",
        [Symbol("nested"), [Symbol("deeper"), 0.5]],
    ]
    assert loads(dumps(tree)) == tree


def test_a_boolean_is_written_as_yes_or_no() -> None:
    assert dumps([Symbol("flags"), True, False]) == "(flags yes no)"


def test_a_slash_escaped_net_name_survives_loads_and_dumps_byte_identical() -> None:
    text = '(net\n\t(code 3)\n\t(name "/power{slash}+5V")\n\t(node\n\t\t(ref "U1")\n\t\t(pin "3")\n\t)\n)'
    assert dumps(loads(text)) == text


def test_a_symbol_is_not_equal_to_the_quoted_string_with_the_same_text() -> None:
    assert Symbol("pin") == Symbol("pin")
    assert Symbol("pin") != "pin"
    assert not operator.eq("pin", Symbol("pin"))  # the str on the left asks the Symbol
    assert len({Symbol("pin"), "pin"}) == 2
    assert repr(Symbol("pin")) == "Symbol('pin')"
    assert Symbol("pin").value() == "pin"
    assert type(Symbol("pin").value()) is str


def test_head_ignores_atoms_empty_lists_and_lists_starting_with_a_string() -> None:
    assert head([Symbol("pin"), 1]) == "pin"
    assert head("pin") == ""
    assert head([]) == ""
    assert head(["pin"]) == ""
