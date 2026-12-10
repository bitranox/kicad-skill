"""A rich-click group that imports some of its subcommands only when one is looked up.

A subcommand whose module pulls in a heavy dependency (the ``mcp`` command imports the MCP SDK)
would otherwise be imported by every run of the CLI, since the root group registers its commands
at import time. :class:`LazyGroup` names such a command by ``"module:attribute"`` and imports it
in :meth:`~LazyGroup.get_command`. This is click's documented lazy-loading pattern
(``list_commands`` plus ``get_command``); the loaded module imports its dependencies at top level.

rich-click renders the group's help in ``format_options``, and there it calls ``get_command`` for
every listed command just to read its one line of help. While that runs, :class:`LazyGroup` hands
out a stand-in carrying the registry's short help instead, so ``--help`` imports no lazy command.
Running a command, its own ``--help`` and shell completion still get the real command.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import rich_click as click

if TYPE_CHECKING:
    from collections.abc import Mapping

#: ``ctx.meta`` key set while the group renders its own help listing (see ``format_options``).
_LISTING = "kicad_skill.lazy_group.listing"

__all__ = ["LazyCommand", "LazyGroup"]


@dataclass(frozen=True, slots=True)
class LazyCommand:
    """Where a lazy command lives, and the one line help shows for it in its group's listing.

    Attributes:
        target: ``"module:attribute"`` of the click command.
        short_help: The command's line in the group's listing.
    """

    target: str
    short_help: str


class LazyGroup(click.RichGroup):
    """A :class:`rich_click.RichGroup` whose ``lazy_subcommands`` are imported on first lookup.

    Args:
        *args: Passed to :class:`rich_click.RichGroup`.
        lazy_subcommands: Command name to the :class:`LazyCommand` that locates it.
        **kwargs: Passed to :class:`rich_click.RichGroup`.

    Example:
        >>> hello = LazyCommand("kicad_skill.adapters.cli.root:cli", "Hello.")
        >>> group = LazyGroup(name="g", lazy_subcommands={"hello": hello})
        >>> ctx = click.Context(group)
        >>> group.list_commands(ctx)
        ['hello']
        >>> group.get_command(ctx, "hello").name
        'cli'
    """

    def __init__(self, *args: Any, lazy_subcommands: Mapping[str, LazyCommand] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.lazy_subcommands: dict[str, LazyCommand] = dict(lazy_subcommands or {})

    def list_commands(self, ctx: click.Context) -> list[str]:
        """The eager and the lazy commands' names, sorted, without importing any lazy one."""
        return sorted({*super().list_commands(ctx), *self.lazy_subcommands})

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        """The command called ``cmd_name``, importing it first if it is a lazy one.

        While this group renders its own help listing, a lazy command is answered by a stand-in
        that carries only its name and short help, and nothing is imported.
        """
        entry = self.lazy_subcommands.get(cmd_name)
        if entry is None:
            return super().get_command(ctx, cmd_name)
        if ctx.meta.get(_LISTING):
            return click.RichCommand(name=cmd_name, short_help=entry.short_help)
        return self._load(cmd_name)

    def format_options(self, ctx: click.RichContext, formatter: click.RichHelpFormatter) -> None:
        """Render the options and the command listing, listing lazy commands without importing them."""
        ctx.meta[_LISTING] = True
        try:
            super().format_options(ctx, formatter)
        finally:
            ctx.meta.pop(_LISTING, None)

    def _load(self, cmd_name: str) -> click.Command:
        """Import the lazy command ``cmd_name``.

        Raises:
            TypeError: The named attribute is not a click command.
        """
        target = self.lazy_subcommands[cmd_name].target
        module_name, attribute = target.split(":")
        command: object = getattr(importlib.import_module(module_name), attribute)
        if not isinstance(command, click.Command):
            raise TypeError(f"{target} is not a click command")
        return command
