"""Adapters layer - infrastructure and framework integrations.

Contains adapter implementations that connect the application to external
systems and frameworks (CLI, configuration, logging).

Contents:
    * :mod:`.config` - Configuration loading, deployment, and display
    * :mod:`.logging` - Logging setup with lib_log_rich
    * :mod:`.cli` - Click CLI framework integration
    * :mod:`.kicad_files` - KiCad files: symbol libraries, netlists, sheets, footprints
    * :mod:`.kicad_cli` - kicad-cli: ERC, DRC, fab and assembly exports
    * :mod:`.input_files` - files a caller passes: path checks, JSON read within byte, value and digit caps
"""

from __future__ import annotations

__all__: list[str] = []
