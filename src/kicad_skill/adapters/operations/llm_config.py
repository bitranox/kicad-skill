"""The ``[llm]`` configuration section and the defaults every LLM step of kicad-skill shares.

Each LLM step (``board place-auto --repair-llm``, MCP ``place.repair_llm``) runs on :data:`DEFAULT_LLM_MODEL` unless
the run names another, and reads its cost cap from here: one cap bounds each run of any step.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from kicad_skill.adapters.operations.inputs import InputError

__all__ = ["DEFAULT_LLM_MAX_USD", "DEFAULT_LLM_MODEL", "LLM_SECTION", "LlmSettings", "llm_settings"]

#: The configuration section holding the LLM steps' settings.
LLM_SECTION = "llm"

#: The model every LLM step runs on unless the run names another.
DEFAULT_LLM_MODEL = "opus"

#: The most one run of any LLM step may spend, US dollars, unless ``[llm] max_usd`` (55-llm.toml) or the run says
#: otherwise. It is meant to stop a runaway, not to ration a normal run: a measured repair cost 0.33 to 0.61.
DEFAULT_LLM_MAX_USD = 10.0


class LlmSettings(BaseModel, frozen=True):
    """The ``[llm]`` settings.

    Attributes:
        max_usd: the most one run of any LLM step may spend, US dollars, unless the run names its own cap.
    """

    model_config = ConfigDict(extra="forbid")

    max_usd: float = Field(default=DEFAULT_LLM_MAX_USD, gt=0, le=1000)


def llm_settings(section: object) -> LlmSettings:
    """The settings in a configuration's ``[llm]`` section; absent keys take their defaults, no section too.

    Raises:
        InputError: the section is not a table, a key is unknown or a value is out of range; one
            ``llm.<key>: reason`` per problem.

    Example:
        >>> llm_settings(None).max_usd, llm_settings({"max_usd": 3}).max_usd
        (10.0, 3.0)
    """
    if section is None:
        return LlmSettings()
    if not isinstance(section, Mapping):
        raise InputError(f"{LLM_SECTION}: expected a table, got {type(section).__name__}")
    try:
        return LlmSettings.model_validate(dict(cast("Mapping[str, object]", section)))
    except ValidationError as error:
        problems = "; ".join(
            f"{LLM_SECTION}.{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in error.errors()
        )
        raise InputError(problems) from None
