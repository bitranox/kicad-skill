"""Reading the commands an agent's brief tells it to run."""

from __future__ import annotations

import re
import shlex
from pathlib import Path


def board_arguments(brief: str) -> dict[str, Path]:
    """The board each command of ``brief`` names, as a shell reads it, by the command's verb.

    Only the commands written out with their options are read. An option stands where an argument was expected when
    the name was not ended, and then the parse gives that instead.
    """
    commands = re.findall(r"`kicad-skill board (\S+) ([^`]* --json)`", brief)
    return {verb: Path(shlex.split(rest)[0]) for verb, rest in commands if not rest.startswith(("-", "(with"))}
