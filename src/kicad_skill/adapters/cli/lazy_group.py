"""A rich-click group that imports some of its subcommands only when one is looked up.

A subcommand whose module pulls in a heavy dependency (the ``mcp`` command imports the MCP SDK)
would otherwise be imported by every run of the CLI, since the root group registers its commands
at import time. :class:`LazyGroup` names such a command by ``"module:attribute"`` and imports it
in :meth:`~LazyGroup.get_command`, which click calls only when that command runs or when help
lists the group's commands. This is click's documented lazy-loading pattern
(``list_commands`` plus ``get_command``); the loaded module imports its dependencies at top level.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

import rich_click as click

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["LazyGroup"]


class LazyGroup(click.RichGroup):
    """A :class:`rich_click.RichGroup` whose ``lazy_subcommands`` are imported on first lookup.

    Args:
        *args: Passed to :class:`rich_click.RichGroup`.
        lazy_subcommands: Command name to ``"module:attribute"`` of the click command to import.
        **kwargs: Passed to :class:`rich_click.RichGroup`.

    Example:
        >>> group = LazyGroup(name="g", lazy_subcommands={"hello": "kicad_skill.adapters.cli.root:cli"})
        >>> ctx = click.Context(group)
        >>> group.list_commands(ctx)
        ['hello']
        >>> group.get_command(ctx, "hello").name
        'cli'
    """

    def __init__(self, *args: Any, lazy_subcommands: Mapping[str, str] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.lazy_subcommands: dict[str, str] = dict(lazy_subcommands or {})

    def list_commands(self, ctx: click.Context) -> list[str]:
        """The eager and the lazy commands' names, sorted, without importing any lazy one."""
        return sorted({*super().list_commands(ctx), *self.lazy_subcommands})

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        """The command called ``cmd_name``, importing it first if it is a lazy one."""
        if cmd_name in self.lazy_subcommands:
            return self._load(cmd_name)
        return super().get_command(ctx, cmd_name)

    def _load(self, cmd_name: str) -> click.Command:
        """Import the lazy command ``cmd_name``.

        Raises:
            TypeError: The named attribute is not a click command.
        """
        module_name, attribute = self.lazy_subcommands[cmd_name].split(":")
        command: object = getattr(importlib.import_module(module_name), attribute)
        if not isinstance(command, click.Command):
            raise TypeError(f"{self.lazy_subcommands[cmd_name]} is not a click command")
        return command
