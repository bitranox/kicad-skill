"""The shipped skill: small enough to survive a compaction, and naming only commands the CLI has.

A compaction keeps only the first 20,000 characters of an invoked skill, so a rule past that point
is gone for the rest of the session; the size test keeps the whole body inside it. The command
scan reads every ``kicad-skill <command>`` the skill quotes and every ``--option`` it names, and
fails on one the CLI does not have, so the skill cannot drift from ``--help``.
"""

from __future__ import annotations

import re
from pathlib import Path

import click
import pytest

from kicad_skill.adapters.cli.root import cli

SKILL_DIR = Path(__file__).resolve().parent.parent / "skills" / "kicad-skill"
SKILL = SKILL_DIR / "SKILL.md"
#: Claude Code re-attaches only this many characters of an invoked skill after a compaction.
COMPACTION_KEEPS = 20_000
#: The skill listing truncates a longer description.
DESCRIPTION_CAP = 1024

_PAGE_LINK = re.compile(r"\]\((references/[a-z0-9-]+\.md)\)")
_INVOCATION = re.compile(r"(?<![/\w-])kicad-skill((?: --(?:set|profile|env-file) [^\s`]+)*) ([a-z][a-z-]*)([^`\n]*)")
_SUBCOMMAND = re.compile(r"\s*([a-z][a-z-]*)")
_OPTION = re.compile(r"(?<![\w-])(--[a-z][a-z-]*)\b")
#: A command written without the program's name, as the design rules do: `board pour-check`.
_BARE_COMMAND = re.compile(r"`((?:board|route|schematic|netlist) [a-z][a-z-]*[^`]*)`")
#: Options the skill names that belong to other programs (git, the Python interpreter).
_FOREIGN = {"--"}


def _text() -> str:
    return SKILL.read_text(encoding="utf-8")


def _front_matter() -> dict[str, str]:
    lines = _text().split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        key, _, value = line.partition(": ")
        fields[key] = value
    return fields


def _context() -> click.Context:
    return click.Context(cli)


def _command(path: tuple[str, ...]) -> click.Command | None:
    current: click.Command | None = cli
    for name in path:
        current = current.get_command(_context(), name) if isinstance(current, click.Group) else None
    return current


def _invocations(text: str) -> list[tuple[tuple[str, ...], list[str]]]:
    """Each command path ``text`` invokes (a group's subcommand included) with the options after it."""
    found: list[tuple[tuple[str, ...], list[str]]] = []
    for match in _INVOCATION.finditer(text):
        command, rest = match[2], match[3]
        group = _command((command,))
        sub = _SUBCOMMAND.match(rest) if isinstance(group, click.Group) else None
        path = (command, sub[1]) if sub else (command,)
        found.append((path, _OPTION.findall(rest[sub.end() :] if sub else rest)))
    return found


def _options_of(command: click.Command) -> set[str]:
    names = {name for param in command.params for name in getattr(param, "opts", [])}
    names |= {name for param in command.params for name in getattr(param, "secondary_opts", [])}
    if isinstance(command, click.Group):
        for name in command.list_commands(_context()):
            sub = command.get_command(_context(), name)
            if sub is not None:
                names |= _options_of(sub)
    return names | {"--help"}


def _missing_commands(text: str) -> set[tuple[str, ...]]:
    return {path for path, _ in _invocations(text) if _command(path) is None}


def _misplaced_options(text: str) -> list[tuple[tuple[str, ...], str]]:
    globals_ = {name for param in cli.params for name in getattr(param, "opts", [])}
    wrong: list[tuple[tuple[str, ...], str]] = []
    for path, options in _invocations(text):
        command = _command(path)
        if command is not None:
            wrong += [(path, o) for o in options if o not in _options_of(command) | globals_ | _FOREIGN]
    return wrong


def _unknown_options(text: str) -> set[str]:
    return set(_OPTION.findall(text)) - _options_of(cli) - _FOREIGN


@pytest.mark.os_agnostic
def test_the_skill_fits_in_what_a_compaction_keeps() -> None:
    assert len(_text()) < COMPACTION_KEEPS


@pytest.mark.os_agnostic
def test_the_front_matter_names_the_skill_and_a_trigger_first_description() -> None:
    fields = _front_matter()
    assert sorted(fields) == ["description", "name"]
    assert fields["name"] == "kicad-skill"
    assert fields["description"].startswith("Use when ")
    assert len(fields["description"]) <= DESCRIPTION_CAP
    # A ": " inside a plain YAML scalar makes the whole block invalid YAML.
    assert ": " not in fields["description"]


@pytest.mark.os_agnostic
def test_the_skill_is_ascii() -> None:
    assert _text().isascii()


@pytest.mark.os_agnostic
def test_the_skill_routes_to_every_reference_page_and_only_to_pages_that_exist() -> None:
    shipped = {page.relative_to(SKILL_DIR).as_posix() for page in (SKILL_DIR / "references").glob("*.md")}
    assert shipped
    assert set(_PAGE_LINK.findall(_text())) == shipped


@pytest.mark.os_agnostic
def test_the_skill_names_commands_at_all() -> None:
    assert len(_invocations(_text())) >= 8


@pytest.mark.os_agnostic
def test_every_command_the_skill_runs_exists() -> None:
    assert _missing_commands(_text()) == set()


@pytest.mark.os_agnostic
def test_every_option_after_a_command_belongs_to_it() -> None:
    assert _misplaced_options(_text()) == []


@pytest.mark.os_agnostic
def test_every_option_the_skill_names_exists_on_some_command() -> None:
    assert _unknown_options(_text()) == set()


def _with_program(text: str) -> str:
    """``text`` with the program's name put before each command written without it, for the scans."""
    return _BARE_COMMAND.sub(r"`kicad-skill \1`", text)


@pytest.mark.os_agnostic
def test_the_skill_sends_the_reader_to_the_design_rules_before_anything_else() -> None:
    opening = _text().split("\n## ", 1)[0]
    assert "(references/design-rules.md)" in opening


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", ["design-rules.md", "pcb-placement.md", "mcp-tools.md"])
def test_the_pages_that_name_commands_promise_only_commands_and_options_that_exist(name: str) -> None:
    page = _with_program((SKILL_DIR / "references" / name).read_text(encoding="utf-8"))
    assert page.isascii()
    assert len(_invocations(page)) >= 20
    assert _missing_commands(page) == set()
    assert _misplaced_options(page) == []


@pytest.mark.os_agnostic
def test_the_scan_of_the_design_rules_reports_an_invented_command() -> None:
    planted = _with_program("`board no-such-command` `board round-bends --no-such-option`")
    assert _missing_commands(planted) == {("board", "no-such-command")}
    assert _misplaced_options(planted) == [(("board", "round-bends"), "--no-such-option")]


@pytest.mark.os_agnostic
def test_the_scans_report_an_invented_command_and_options() -> None:
    """Liveness: the same scans name a command, a misplaced option and an option no command has."""
    planted = "`kicad-skill board turn b.kicad_pcb U3` `kicad-skill erc a.kicad_sch --reroute --no-such-option`"
    assert _missing_commands(planted) == {("board", "turn")}
    assert (("erc",), "--reroute") in _misplaced_options(planted)
    assert _unknown_options(planted) == {"--no-such-option"}
