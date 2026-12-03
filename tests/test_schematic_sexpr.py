"""Writing s-expressions the way KiCad reads them (the writer the schematic builder uses)."""

from __future__ import annotations

from kicad_skill.domain.sexpr import Symbol, dumps, head, loads, number


def test_numbers_are_written_short_and_without_float_noise() -> None:
    assert number(1.27) == "1.27"
    assert number(3.8100000001) == "3.81"
    assert number(100.0) == "100"
    assert number(-0.0) == "0"
    assert number(-2.54) == "-2.54"


def test_strings_are_quoted_and_escaped_symbols_are_bare() -> None:
    text = dumps([Symbol("property"), 'say "hi" \\ there', Symbol("yes")])
    assert text == '(property "say \\"hi\\" \\\\ there" yes)'


def test_written_text_reads_back_to_the_same_tree() -> None:
    tree = [Symbol("wire"), [Symbol("pts"), [Symbol("xy"), 1.27, 2.54], [Symbol("xy"), 3.81, 2.54]], "a\nb"]
    assert loads(dumps(tree)) == tree


def test_a_list_holding_lists_spreads_over_indented_lines() -> None:
    text = dumps([Symbol("a"), [Symbol("b"), 1], [Symbol("c"), [Symbol("d"), 2]]])
    assert text.splitlines() == ["(a", "\t(b 1)", "\t(c", "\t\t(d 2)", "\t)", ")"]


def test_head_names_the_first_symbol_of_a_list_and_nothing_else() -> None:
    assert head([Symbol("pin"), 1]) == "pin"
    assert head(["pin", 1]) == ""
    assert head(Symbol("pin")) == ""
    assert head([]) == ""
