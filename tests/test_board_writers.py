"""Only a listed module may call the write guard itself; whatever writes a board goes through ``BoardAsRead``.

``BoardAsRead`` compares the file with what the command read. ``guarded_write`` takes that comparison as an option,
which a new command would leave out without anything going wrong, so the callers are listed here.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "kicad_skill"

#: The names that put bytes into a design file, and the modules that may name each: what they write is no board.
_WRITERS = {
    "guarded_write": {
        "adapters/kicad_files/board_as_read.py",  # the way for boards
        "adapters/kicad_files/guarded_write.py",
        "adapters/kicad_files/text_files.py",  # generated footprints and sheets
        "adapters/operations/schematic_apply.py",  # sheets and their change list
        "adapters/operations/writes.py",  # the netlist and the BOM
        "guard.py",  # the public API
    },
    "write_if_changed": {
        "adapters/kicad_files/footprint_files.py",
        "adapters/kicad_files/schematic_files.py",
        "adapters/kicad_files/text_files.py",
    },
    "begin_write": {
        "adapters/kicad_files/guarded_write.py",
        "adapters/operations/writes.py",  # a jobset whose DRC job saves the board: kicad-cli writes it itself
        "guard.py",
    },
    "atomic_write": {"adapters/kicad_files/guarded_write.py", "guard.py"},
}


def modules_naming(root: Path, name: str) -> set[str]:
    """The modules under ``root`` whose code names ``name``: an import, a call, an attribute."""
    found: set[str] = set()
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = {getattr(node, "id", None), getattr(node, "attr", None)}
            if isinstance(node, ast.ImportFrom):
                names = {alias.name for alias in node.names}
            if isinstance(node, ast.FunctionDef):
                names = {node.name}
            if name in names:
                found.add(path.relative_to(root).as_posix())
    return found


def test_only_the_listed_modules_name_what_writes_a_design_file() -> None:
    assert {name: modules_naming(SRC, name) for name in _WRITERS} == _WRITERS


def test_the_listed_operations_write_no_board_with_the_guard_itself() -> None:
    """Two listed modules hold operations on boards too: what they hand to the guard is named here."""
    targets: dict[str, list[str]] = {}
    for module in ("schematic_apply", "writes"):
        tree = ast.parse((SRC / "adapters" / "operations" / f"{module}.py").read_text(encoding="utf-8"))
        targets[module] = [
            ast.unparse(node.args[0])
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "guarded_write"
        ]
    assert targets == {"schematic_apply": ["target.path"], "writes": ["out", "target"]}  # sheets; netlist and BOM


def _board_writes(root: Path) -> set[str]:
    """The modules under ``root`` that write a board read as :class:`BoardAsRead`: a ``.write(..., force=...)``."""
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "write"
        and any(keyword.arg == "force" for keyword in node.keywords)
    }


def test_every_command_writes_its_board_where_the_users_groups_and_the_refusal_are_told(tmp_path: Path) -> None:
    """``write_board`` hands back both; a command that called the write itself could leave either out."""
    assert _board_writes(SRC) == {"adapters/operations/board_write.py"}
    (tmp_path / "new.py").write_text("read.write(data, force=force)\n", encoding="utf-8")
    assert _board_writes(tmp_path) == {"new.py"}


def _untold_writes(root: Path) -> tuple[int, list[str]]:
    """How many functions under ``root`` call ``write_board``, and those that never read what the user's groups lost."""
    calls, untold = 0, list[str]()
    for path in root.rglob("*.py"):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            nodes = list(ast.walk(function))
            if not any(isinstance(n, ast.Call) and ast.unparse(n.func) == "write_board" for n in nodes):
                continue
            calls += 1
            bound = {
                ast.unparse(n.targets[0])
                for n in nodes
                if isinstance(n, ast.Assign) and "write_board(" in ast.unparse(n)
            }
            read = {
                ast.unparse(n.value) for n in nodes if isinstance(n, ast.Attribute) and n.attr in {"skipped", "lost"}
            }
            if not bound & read:
                untold.append(f"{path.stem}.{function.name}")
    return calls, untold


def test_every_command_that_writes_a_board_tells_what_the_users_groups_lost(tmp_path: Path) -> None:
    calls, untold = _untold_writes(SRC)
    assert (calls >= 18, untold) == (True, [])
    told = "def told():\n    done = write_board(r, d, force=f)\n    return done.skipped\n"
    (tmp_path / "new.py").write_text(told + told.replace("told", "quiet").replace("done.skipped", "done.data"))
    assert _untold_writes(tmp_path) == (2, ["new.quiet"])


def test_the_scan_finds_an_import_a_call_and_an_attribute(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("from x import guarded_write as w\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("import x\nx.guarded_write(1)\n", encoding="utf-8")
    (tmp_path / "c.py").write_text("text = 'guarded_write'\n", encoding="utf-8")
    assert modules_naming(tmp_path, "guarded_write") == {"a.py", "b.py"}
