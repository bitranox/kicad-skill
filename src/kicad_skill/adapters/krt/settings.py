"""The router's settings: the ``[krt]`` section of the layered configuration, read into one typed value.

The defaults build KiCadRoutingTools upstream at the commit of its release v0.24.3. A fork and a
folder of local patches are what the settings exist for (design decision D9: built from source
"because we might need or want to change something").

Example:
    >>> settings = krt_settings({"commit": "0" * 40, "patches": "/work/krt-patches"})
    >>> settings.source().commit == "0" * 40, settings.patches_dir().name
    (True, 'krt-patches')
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import platformdirs
from pydantic import BaseModel, ConfigDict, ValidationError

from kicad_skill.domain.routing.krt import (
    DEFAULT_COMMIT,
    DEFAULT_PYTHON,
    DEFAULT_REPOSITORY,
    KrtSource,
    KrtSourceError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["SECTION", "KrtSettings", "default_cache_root", "krt_settings"]

#: The configuration section holding the router's settings.
SECTION = "krt"


def default_cache_root() -> Path:
    """Where builds go unless ``cache_dir`` says otherwise: ``krt/`` in the user's cache folder."""
    return platformdirs.user_cache_path("kicad-skill", appauthor=False) / "krt"


class KrtSettings(BaseModel, frozen=True):
    """The ``[krt]`` settings.

    Attributes:
        repository: the git repository to build from, upstream or a fork (URL or folder).
        commit: the full commit sha to build; the pin and the content check.
        patches: a folder of ``*.patch``/``*.diff`` files applied with ``git apply`` in name order
            after checkout; empty for none.
        python: the Python version uv builds the router's environment with.
        cache_dir: where builds are kept; empty for :func:`default_cache_root`.
    """

    model_config = ConfigDict(extra="forbid")

    repository: str = DEFAULT_REPOSITORY
    commit: str = DEFAULT_COMMIT
    patches: str = ""
    python: str = DEFAULT_PYTHON
    cache_dir: str = ""

    def source(self) -> KrtSource:
        """The pinned source.

        Raises:
            KrtSourceError: the repository is empty or the commit is not a full sha.
        """
        return KrtSource(repository=self.repository, commit=self.commit)

    def patches_dir(self) -> Path | None:
        """The patch folder, resolved, or ``None`` when no patches are configured."""
        return Path(self.patches).expanduser().resolve() if self.patches.strip() else None

    def cache_root(self) -> Path:
        """The folder holding one build per pinned commit and patch set."""
        return Path(self.cache_dir).expanduser().resolve() if self.cache_dir.strip() else default_cache_root()


def krt_settings(section: Mapping[str, object]) -> KrtSettings:
    """The settings in a configuration's ``[krt]`` section; absent keys take their defaults.

    Raises:
        KrtSourceError: a key is unknown or a value has the wrong type; one ``krt.<key>: reason``
            per problem.
    """
    try:
        return KrtSettings.model_validate(dict(section))
    except ValidationError as error:
        problems = "; ".join(f"{SECTION}.{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors())
        raise KrtSourceError(problems) from None
