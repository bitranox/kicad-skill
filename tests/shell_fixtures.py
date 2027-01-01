"""What a shell reads in the words a message prints, asked of the shell itself."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

needs_bash = pytest.mark.skipif(sys.platform == "win32", reason="bash on a Windows path may be the WSL launcher")
needs_dash = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no dash")

#: Names that end a quoted word early in one shell or another, each with a character that does not print.
UNPRINTABLE = [
    "sup\nply",
    "it's\ta\\b\x01f",
    "a\u2028b",
    "a'; echo INJECTED #\n",
    "a\\'; echo INJECTED #\n",
    "a'\n; echo INJECTED",
    "a\\\n",
]


def read_by(shell: str, words: str) -> str:
    """What the ``words`` are to ``shell``, each ended by a bar."""
    program = shutil.which(shell)
    if program is None:
        pytest.skip(f"this machine has no {shell}")
    script = f"printf '%s|' {words}\n".encode()
    told = subprocess.run(  # noqa: S603 - the program is the shell itself; the text under test comes on stdin
        [program, "-s"], input=script, capture_output=True, check=False, timeout=60
    )
    return told.stdout.decode("utf-8")
