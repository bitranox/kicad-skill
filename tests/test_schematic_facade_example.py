"""The schematic facade's module docstring example is runnable Python: every name it uses is defined in it."""

from __future__ import annotations

import ast
import builtins
import textwrap

import pytest

import kicad_skill.schematic

pytestmark = pytest.mark.os_agnostic


def _example(doc: str) -> str:
    """The indented block after the docstring's ``Example::`` line."""
    _, _, after = doc.partition("Example::\n")
    lines = after.splitlines()
    block = [line for line in lines if not line or line.startswith("    ")]
    end = next((i for i, line in enumerate(lines) if line and not line.startswith("    ")), len(lines))
    return textwrap.dedent("\n".join(block[:end]))


def _undefined(source: str) -> set[str]:
    tree = ast.parse(source)
    defined = set(dir(builtins))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom | ast.Import):
            defined |= {(alias.asname or alias.name).split(".")[0] for alias in node.names}
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            defined.add(node.id)
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}
    return used - defined


def test_the_facade_example_imports_every_name_it_uses() -> None:
    source = _example(kicad_skill.schematic.__doc__ or "")
    assert "Schematic(" in source  # the example reached the hierarchical part
    assert _undefined(source) == set()
