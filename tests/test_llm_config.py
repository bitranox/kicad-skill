"""The ``[llm]`` configuration section the LLM steps share."""

from __future__ import annotations

from pathlib import Path

import pytest
from toml_files import read_toml

from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_config import (
    DEFAULT_LLM_MAX_USD,
    DEFAULT_LLM_MODEL,
    LLM_SECTION,
    LlmSettings,
    llm_settings,
)
from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput

SHIPPED = Path(__file__).parents[1] / "src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml"


def test_the_llm_settings_take_their_defaults_and_refuse_unknown_keys_and_bad_caps() -> None:
    assert llm_settings(None) == LlmSettings() == llm_settings({})
    assert llm_settings({"max_usd": 2}).max_usd == 2.0
    for section, problem in (
        ({"max_usd": 0}, r"llm\.max_usd: Input should be greater than 0"),
        ({"max_usd": 1001}, r"llm\.max_usd"),
        ({"maxusd": 3}, r"llm\.maxusd: Extra inputs are not permitted"),
        ("10", r"llm: expected a table"),
    ):
        with pytest.raises(InputError, match=problem):
            llm_settings(section)


def test_the_shipped_llm_section_holds_the_defaults_under_the_name_the_code_reads() -> None:
    assert LLM_SECTION == "llm"
    assert llm_settings(read_toml(SHIPPED)[LLM_SECTION]) == LlmSettings()
    assert LlmSettings().max_usd == DEFAULT_LLM_MAX_USD == 10.0


def test_place_auto_runs_on_the_shared_default_model() -> None:
    assert PlaceAutoInput().llm_model == DEFAULT_LLM_MODEL == "opus"
