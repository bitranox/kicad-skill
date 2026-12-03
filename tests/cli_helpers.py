"""Running the CLI in-process and reading its JSON, and the direct kicad-cli reports to compare it with."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from kicad_fixtures import kicad_cli

from kicad_skill.adapters.cli.main import main
from kicad_skill.composition import build_testing

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    """Run the CLI with ``args`` through ``main``; returns exit code, stdout and stderr."""
    code = main(list(args), services_factory=build_testing)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def cli_json(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    """Run the CLI with ``args --json``; returns the exit code and the parsed envelope."""
    code, out, _ = cli(capsys, *args, "--json")
    envelope: dict[str, Any] = json.loads(out)
    return code, envelope


def kicad_report(tmp_path: Path, *args: str) -> dict[str, Any]:
    """The JSON report of a direct kicad-cli check (``args``: the subcommand words, then the input file)."""
    out = tmp_path / "direct-report.json"
    kicad_cli(*args[:-1], "--format", "json", "--severity-all", "-o", str(out), args[-1])
    report: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return report


def violation_keys(violations: list[dict[str, Any]]) -> list[tuple[str, str, tuple[str, ...]]]:
    """Each violation as (type, severity, item UUIDs), sorted: what two runs of one check must agree on."""
    return sorted((v["type"], v["severity"], tuple(item["uuid"] for item in v.get("items", []))) for v in violations)


def violation_kinds(violations: list[dict[str, Any]]) -> list[tuple[str, str, int]]:
    """Each violation as (type, severity, number of items), sorted: for boards whose pads KiCad gives fresh UUIDs."""
    return sorted((v["type"], v["severity"], len(v.get("items", []))) for v in violations)
