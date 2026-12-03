"""The table (``fp-lib-table``) through which KiCad finds a project's footprint libraries."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kicad_skill.domain.sexpr import Symbol, dumps

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["fp_lib_table"]

_TABLE_VERSION = 7


def fp_lib_table(libraries: Mapping[str, str]) -> str:
    """A project ``fp-lib-table`` naming each library (nickname -> folder, ``${KIPRJMOD}`` allowed)."""
    table: list[Any] = [Symbol("fp_lib_table"), [Symbol("version"), _TABLE_VERSION]]
    for name, uri in libraries.items():
        table.append(
            [
                Symbol("lib"),
                [Symbol("name"), name],
                [Symbol("type"), "KiCad"],
                [Symbol("uri"), uri],
                [Symbol("options"), ""],
                [Symbol("descr"), ""],
            ]
        )
    return dumps(table) + "\n"
