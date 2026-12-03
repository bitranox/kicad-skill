"""Talking to ``python -m kicad_skill mcp`` as a real MCP client: a subprocess over stdin/stdout.

The server is started by the MCP SDK's own stdio client, so every call travels as JSON-RPC
through the same transport Claude Code uses. The server's stderr goes to a file in tmp_path.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import anyio
from layer_roots import SYSTEM_LAYER_ROOT_VARIABLES, USER_LAYER_ROOT_VARIABLES
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.types import TextContent
from pydantic import TypeAdapter

if TYPE_CHECKING:
    from pathlib import Path

    from mcp.types import CallToolResult, Tool

#: The envelope a tool returns, checked to be a JSON object with string keys.
_ENVELOPE: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])


@dataclass(frozen=True)
class ToolCall:
    """One tool call to make: the tool's name and its arguments."""

    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolReply:
    """What came back: the envelope (structured content) or, for a tool error, its text."""

    is_error: bool
    envelope: dict[str, Any]
    text: str


def _server(extra_env: dict[str, str]) -> StdioServerParameters:
    # The configuration layers stay redirected under tmp_path in the server too (see conftest.py).
    layers = {
        name: os.environ[name]
        for name in (*SYSTEM_LAYER_ROOT_VARIABLES, *USER_LAYER_ROOT_VARIABLES)
        if name in os.environ
    }
    return StdioServerParameters(command=sys.executable, args=["-m", "kicad_skill", "mcp"], env={**layers, **extra_env})


def _reply(result: CallToolResult) -> ToolReply:
    text = "".join(block.text for block in result.content if isinstance(block, TextContent))
    content: object = result.structured_content
    envelope = _ENVELOPE.validate_python(content) if content is not None else {}
    return ToolReply(is_error=result.is_error, envelope=envelope, text=text)


async def _session(
    calls: list[ToolCall], *, errlog: Path, extra_env: dict[str, str]
) -> tuple[list[Tool], list[ToolReply]]:
    with errlog.open("w", encoding="utf-8") as err:
        async with stdio_client(_server(extra_env), errlog=err) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            replies = [_reply(await session.call_tool(call.name, call.arguments)) for call in calls]
    return tools, replies


def mcp_session(
    calls: list[ToolCall], *, errlog: Path, extra_env: dict[str, str] | None = None
) -> tuple[list[Tool], list[ToolReply]]:
    """Start the server, list its tools, make ``calls`` in order, and stop it."""

    async def run() -> tuple[list[Tool], list[ToolReply]]:
        return await _session(calls, errlog=errlog, extra_env=extra_env or {})

    return anyio.run(run)
