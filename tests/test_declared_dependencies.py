"""Every third-party module the package imports at run time is a declared dependency.

A module that is only installed because another dependency pulls it in works until that
dependency drops it or caps its version, and then the package breaks for a reason its own
metadata never mentioned. Imports under ``if TYPE_CHECKING:`` are not counted: they never
run in an installed package.
"""

from __future__ import annotations

import ast
import operator
import re
import sys
from importlib.metadata import packages_distributions
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from toml_files import read_toml

if TYPE_CHECKING:
    from collections.abc import Callable

_ROOT = Path(__file__).parent.parent
_PACKAGE = "kicad_skill"
_SOURCE = _ROOT / "src" / _PACKAGE


def _normalise(name: str) -> str:
    """PEP 503 name normalisation, so ``rich_click`` and ``rich-click`` compare equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_distributions() -> set[str]:
    requirements: list[str] = read_toml(_ROOT / "pyproject.toml")["project"]["dependencies"]
    names = (re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement) for requirement in requirements)
    return {_normalise(match.group(0)) for match in names if match}


def _is_type_checking_block(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


_VersionTuple = tuple[int, ...]

_COMPARISONS: dict[type[ast.cmpop], Callable[[_VersionTuple, _VersionTuple], bool]] = {
    ast.GtE: operator.ge,
    ast.Gt: operator.gt,
    ast.LtE: operator.le,
    ast.Lt: operator.lt,
}


def _version_bound(node: ast.expr) -> _VersionTuple | None:
    """The literal tuple of ints a ``sys.version_info`` comparison is made against, or None."""
    if not isinstance(node, ast.Tuple):
        return None
    parts = [element.value for element in node.elts if isinstance(element, ast.Constant)]
    if len(parts) != len(node.elts) or not all(type(part) is int for part in parts):
        return None
    return tuple(part for part in parts if isinstance(part, int))


def _version_gate(node: ast.AST) -> bool | None:
    """Whether an ``if sys.version_info <op> (X, Y):`` holds on this interpreter; None for any other node.

    A version-gated import names a stdlib module on one side and its backport on the other
    (``tomllib`` / ``tomli``). Only the branch this interpreter takes ever runs, so only that
    branch is checked: on 3.10 the backport must be declared, on 3.11+ the stdlib name is stdlib.
    """
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return None
    test = node.test
    left, ops, right = test.left, test.ops, test.comparators
    is_version_info = isinstance(left, ast.Attribute) and left.attr == "version_info"
    if not is_version_info or len(ops) != 1 or type(ops[0]) not in _COMPARISONS:
        return None
    bound = _version_bound(right[0])
    if bound is None:
        return None
    running: _VersionTuple = (sys.version_info.major, sys.version_info.minor, sys.version_info.micro)[: len(bound)]
    return _COMPARISONS[type(ops[0])](running, bound)


def _runtime_imports(tree: ast.AST) -> set[str]:
    """Top-level module names imported outside ``if TYPE_CHECKING:`` blocks and untaken version branches."""
    found: set[str] = set()
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        if _is_type_checking_block(node):
            continue
        gate = _version_gate(node)
        if gate is not None and isinstance(node, ast.If):
            pending.extend(node.body if gate else node.orelse)
            continue
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
        pending.extend(ast.iter_child_nodes(node))
    return found


def _third_party_runtime_imports() -> dict[str, list[str]]:
    """Each third-party top-level module the package imports at run time, with its importers."""
    importers: dict[str, list[str]] = {}
    for path in sorted(_SOURCE.rglob("*.py")):
        for module in _runtime_imports(ast.parse(path.read_text(encoding="utf-8"))):
            if module in sys.stdlib_module_names or module == _PACKAGE:
                continue
            importers.setdefault(module, []).append(str(path.relative_to(_ROOT)))
    return importers


@pytest.mark.os_agnostic
def test_the_scan_sees_the_package_s_own_third_party_imports() -> None:
    """Control: the scan must find imports it is known to contain, or an empty result proves nothing."""
    assert {"pydantic", "lib_layered_config", "rich_click"} <= set(_third_party_runtime_imports())


@pytest.mark.os_agnostic
def test_every_runtime_import_is_a_declared_dependency() -> None:
    declared = _declared_distributions()
    providers = packages_distributions()

    undeclared = {
        module: importers
        for module, importers in _third_party_runtime_imports().items()
        if not {_normalise(dist) for dist in providers.get(module, [module])} & declared
    }

    assert undeclared == {}, f"imported at run time but not in [project].dependencies: {undeclared}"


@pytest.mark.os_agnostic
def test_a_version_gate_counts_only_the_branch_this_interpreter_takes() -> None:
    """``tomllib`` on 3.11+ and ``tomli`` on 3.10: the untaken branch never runs, so it is not counted."""
    source = (
        "import sys\n"
        "if sys.version_info >= (3, 0):\n    import taken_mod\nelse:\n    import untaken_mod\n"
        "if sys.version_info < (3, 0):\n    import untaken_too\nelse:\n    import taken_too\n"
    )

    found = _runtime_imports(ast.parse(source))

    assert {"taken_mod", "taken_too"} <= found
    assert not {"untaken_mod", "untaken_too"} & found


@pytest.mark.os_agnostic
def test_an_ordinary_if_still_counts_both_branches() -> None:
    source = "if FLAG:\n    import first_mod\nelse:\n    import second_mod\n"

    assert {"first_mod", "second_mod"} <= _runtime_imports(ast.parse(source))
