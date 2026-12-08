# LLM review of placement and schematics: implementation plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development to implement this plan
> task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

Mode: quality

**Goal:** Build backlog item [26] as designed in `docs/plans/2026-12-07-llm-review-design.md`: one shared runner for
kicad-skill's LLM steps, a placement review and a schematic review that leave proposals the user applies.

**Architecture:** The repair step's Claude Code plumbing (`adapters/operations/llm_repair.py`) becomes one runner
module that every LLM step stages its copies into and runs its fenced agent through; the settings move into one
`[llm]` section. The placement review and the schematic review are new operations on that runner, each with its own
judging command and an apply command.

**Tech Stack:** Python 3.10+, pydantic 2, rich-click CLI, the MCP server, Claude Code headless (`claude -p`), kicad-cli
10 (DRC, ERC, netlist export), bmk (`make test`).

## Global Constraints

- Design: `docs/plans/2026-12-07-llm-review-design.md` as committed in 5e1c115 (frozen input of this plan).
- Python floor 3.10 (`requires-python` in `pyproject.toml`); CI runs Linux, Windows and macOS.
- pyright strict (`typeCheckingMode = "strict"`), ruff with `line-length = 120`, import-linter layers: every block
  below is written to pass them.
- No `pcbnew` in `src/` (bytes scanned by `tests/test_no_pcbnew_in_src.py`, docstrings included).
- One `[llm]` configuration section replaces `[llm_repair]` (user decision D-26-llm-config, 2026-12-07: "One shared
  [llm] section (Recommended)"); environment `KICAD_SKILL___LLM__MAX_USD`.
- `place-auto --repair-llm` keeps writing a better board directly (D-26-repair-writes: "Keep writing directly
  (Recommended)"); only the two reviews propose (D-26-keep: "Propose first, you approve (Recommended)").
- Gate: `make test` through `gate.py` in the worktree, the `.env` loaded first; a commit only on `ALL GATES PASSED`.
- Commit messages: no Claude/AI attribution of any kind; written to a file in an earlier command, then
  `git commit -F`.

---

## HIGH: milestones

| Milestone | Delivers                                                                                                                                                | Ends with                                                |
|-----------|---------------------------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------|
| M1        | `[llm]` section; the shared runner `llm_runner.py`; the repair step on it, behaviour unchanged; runner hardening (Task 3)                               | gate green, two commits                                  |
| M2        | `board judge-moves`, the unrouted placement key, `board review-placement`, proposal folders, `board apply-review`, `place-auto --place-only`, MCP tools | gate green; one real run on pwm SMD, cost recorded       |
| M3        | the drag pass at `Schematic.write` with its receipt, `schematic review --generator`, `schematic apply-review`                                           | gate green; one real run on one pwm sheet, cost recorded |

MVP slice: M1 plus M2 (placement review on any board). Cut from this plan: a per-use cost cap (the user chose one
shared cap), any automatic apply of a review, and reviews inside `place-auto`.

Risks, ranked:

1. The drag pass (M3) is the largest unknown: keeping dragged wires orthogonal without landing on other items. Its
   effort is unmeasured; M3 gets its tasks only after M2 is in.
2. A placement-only key can disagree with what routing later shows (design section 2); the M2 real run measures it
   on pwm by routing the proposal and comparing.
3. Version skew: pwm's venv imports kicad_skill from the main checkout, so a generator can run without the drag
   pass; the receipt (M3) turns that into a refusal.

**Checkpoint after M1:** M2's detailed tasks are written against the runner as M1 built it (its names, its
signatures), not against this plan's intent; M3's after M2's real run. Until then M2 and M3 stay at the MID altitude
below, on purpose.

## MID: components and verification

### M1: shared runner and `[llm]`

- `adapters/operations/llm_config.py`: `LLM_SECTION = "llm"`, `LlmSettings`, `llm_settings()` (moved from
  `llm_repair.py`). Shipped file `adapters/config/defaultconfig.d/55-llm.toml` replaces `55-llm-repair.toml`.
- `adapters/operations/llm_runner.py`: `AgentSettings`, `Workspace`, `agent_workspace()`, `agent_ready()`,
  `journal_envelopes()`, `review_with_llm()` returning `(AgentRunData, envelopes)`.
- `llm_repair.py` keeps its brief, fence, verdicts and judging, and runs through the runner; `data.llm`'s JSON
  stays the same field for field.
- Verification: the existing repair tests pass unchanged (`tests/test_llm_repair.py`, and the KiCad-marked
  `tests/test_llm_repair_kicad.py`, which drives `repair_with_llm` end to end with a stand-in agent); a new runner
  test with a stand-in agent runs on all three systems (no KiCad); a mutation battery on the runner.
- Memory: the runner reads the journal whole; it grows by one envelope per command the agent ran. No turn cap is
  passed, so what bounds it is the run's cost cap and its timeout (with `max_usd` `None`, the timeout alone); each
  envelope is one command's JSON output. It does not grow with a caller-sized input (lens review F7).
- Task 3 (from the lens review, F1, F3, F4, F5): the runner finds `kicad-skill` in the interpreter's scripts folder
  too (CI installs into the interpreter, no venv), owns the `proposals/` folder and its own fence rules, reads a
  journal line cut mid-character without losing the run, and returns typed envelopes.

### M2: placement review

- `domain/pcb/placement_key.py`: `PlacementKey` (refused misfits, lint errors, lint warnings without `reference-*`,
  airwire crossings, airwire length, grounds left out) from `domain/pcb/moves.py`, `lint_board`, `ratsnest`. Pure
  Python, no KiCad.
- `adapters/operations/board_judge.py`: `board judge-moves COPY --moves FILE`: unrouted board -> placement key,
  routed board -> the apply-moves key; writes the copy only when better; never checks the real board's git state.
- `adapters/operations/proposal.py`: the proposal folder `<name>.review-<YYYYmmdd-HHMMSS>/` (changes.json,
  report.json with input sha256 and cumulative keys, the judged result, renders) and its reader.
- `adapters/operations/placement_review.py`: `board review-placement BOARD [--netlist] [--roles]` on the runner;
  the orchestrator re-judges the agent's final list.
- `board apply-review PROPOSAL`: sha256 refusal; untrimmed list -> stored result written as is; trimmed list ->
  re-judged, key shown, then written through the write guard.
- `place-auto --place-only`: KRT places, no routing; best seed by placement key; every seed's key reported.
- CLI and MCP tools for each; CHANGELOG; the rules page's workflow names the review.
- Verification: unit fixtures for each key component and refusal; stand-in agents for the review; mutation arms on
  every judge and refusal; one real run on pwm SMD (`--place-only`, review, apply, `route all`), cost and keys
  recorded in the design doc.
- Settled when M2's tasks are written (lens review F6): the review requests and `LlmRepairRequest` carry the
  runner's `AgentSettings` as one field instead of repeating its four.
- Carried from M1's end reviews into M2's tasks (recorded, not fixed in M1; the fix round 4b8cb1c changed the
  journal split to `split("\n")`, which Task 3's block now shows): `review_with_llm` returns a bare tuple (a small
  record instead); `AgentRunData.calls` flattens the headless calls to strings and drops `failed` (M2's report.json
  needs them typed); `LlmRepairData` copies `AgentRunData`'s nine fields by hand (nest the run, so a new field
  reaches every step); the journal is parsed whole and kept (7.4x its size, measured; filter by command while
  reading, line by line); `journal_writes` is dead in production; the `[llm]` defaults and their measured-repair
  comments live in `routing_inputs.py` and `55-llm.toml` (move them to `llm_config.py`, reword for every step);
  `DEFAULT_TIMEOUT` shares its name with `kicad_cli.runner`'s 600 s one; `JournalEnvelope.answer` is a plain `str`.

### M3: schematic review

- `domain/schematic/drag.py`: apply a change list to finished sheets (move/turn a symbol dragging the wire ends on
  its pins, orthogonal corners added; move a label with its stub end); overlap and connection changes reported.
- `Schematic.write`: reads `sheet-changes.json` beside the root (or `KICAD_SKILL_SHEET_CHANGES`), honours
  `KICAD_SKILL_DESIGN_OUT`, writes `drag-receipt.json`.
- `adapters/operations/schematic_review.py`: `schematic review ROOT --generator "<command>"` (argv fixed at staging,
  process-group kill on timeout, explicit encoding); judge = kicad-cli netlist against the board's, receipt, ERC,
  schematic lint; `schematic apply-review PROPOSAL` merges by (sheet, reference) with from-positions.
- A change list (`sheet-changes.json`, `KICAD_SKILL_SHEET_CHANGES`, a proposal's `changes.json`) is capped by a byte
  limit on its file and an entry count, as the moves file is (design section 4; lens review F10).
- A stale entry (its part no longer sits where it was judged) is treated like an entry the user removed: reported,
  dropped, the rest applied and judged again, the new key shown before writing; a refusal of that re-judge writes
  nothing (user decision on lens review F9, 2026-12-07: "Drop stale, re-judge rest (Recommended)"; supersedes design
  section 3's "reported and not applied" and section 4's "refuses ... a stale entry").
- Verification: drag unit tests; a stand-in generator; KiCad-marked judge tests; one real run on one pwm sheet.

---

## DETAILED: M1

Plan run (self-review item 9, 2026-12-07): both tasks were applied from this file's own code blocks to a scratch
clone of `pcb-krt-placer` at 5e1c115 and checked there with `PYTHONPATH` on the clone's `src` (the MCP test's server
child was given the same path, since `tests/mcp_helpers.py` starts it with a fresh environment). Found and folded in:
four imports in `tests/test_llm_repair.py` and one in `llm_repair.py` left unused by Task 1, `LlmSettings` needing the
`TYPE_CHECKING` block in `place_auto.py` (TC001), and `@contextmanager` on an `Iterator` return reported deprecated by
pyright (now `Generator[Workspace, None, None]`). After that: ruff, ruff format and pyright clean; Task 1's tests 31
passed, Task 2's 26 passed (the KiCad end-to-end repair tests among them, unchanged); the absence check silent and
each old spelling planted back found.

### Task 1: one `[llm]` section, read by every LLM step

**Files:**
- Create: `src/kicad_skill/adapters/operations/llm_config.py`
- Create: `tests/test_llm_config.py`
- Rename: `src/kicad_skill/adapters/config/defaultconfig.d/55-llm-repair.toml` -> `55-llm.toml` (`git mv`)
- Modify: `src/kicad_skill/adapters/operations/llm_repair.py` (remove `LLM_SECTION`, `LlmSettings`, `llm_settings`)
- Modify: `src/kicad_skill/adapters/operations/place_auto.py:56-63,150`
- Modify: `src/kicad_skill/adapters/operations/routing_inputs.py:176,199`
- Modify: `src/kicad_skill/adapters/cli/commands/routing.py:30,625`
- Modify: `src/kicad_skill/adapters/cli/commands/mcp.py:8,24`
- Modify: `src/kicad_skill/adapters/mcp_server/server.py:45,344,400`
- Modify: `tests/test_llm_repair.py:15-22,97-112`, `tests/test_place_auto.py:15,118,121`,
  `tests/test_mcp_server.py:149-150`, `tests/test_packaging.py:53`
- Modify: `CONFIG.md:539-551`, `CHANGELOG.md:23-25`, `skills/kicad-skill/references/pcb-placement.md:244`

**Interfaces:**
- Produces: `kicad_skill.adapters.operations.llm_config` with `LLM_SECTION: str = "llm"`,
  `class LlmSettings(BaseModel, frozen=True)` (`max_usd: float`), `def llm_settings(section: object) -> LlmSettings`.

**Out of scope** - do NOT touch, though they look related:
- The module `llm_repair.py`'s name and its other names (`LlmRepairData`, `repair_with_llm`): the section is
  renamed, the step is not.
- `docs/research/2026-12-07-llm-repair-step-design.md` and `docs/plans/2026-12-07-llm-review-design.md`: neither
  names the section's keys (the design names `[llm_repair]` only as what `[llm]` replaces).

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text;
- the absence check in Step 6 prints a line outside the files listed;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_llm_config.py` (new) drives the section reader and the shipped file:

```python
"""The ``[llm]`` configuration section the LLM steps share."""

from __future__ import annotations

from pathlib import Path

import pytest
from toml_files import read_toml

from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_config import LLM_SECTION, LlmSettings, llm_settings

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
    assert LlmSettings().max_usd == 10.0
```

Delete the two tests this file replaces from `tests/test_llm_repair.py`
(`test_the_llm_repair_settings_take_their_defaults_and_refuse_unknown_keys_and_bad_caps` and
`test_the_shipped_llm_repair_section_holds_the_settings_defaults`), `LlmSettings`, `llm_settings` from its import
block, and the imports only those tests used: `from pathlib import Path`, `import pytest`,
`from toml_files import read_toml` and `from kicad_skill.adapters.operations.inputs import InputError` (measured in
the plan run: ruff F401 on all four once the tests are gone); then `.venv/bin/ruff check --fix tests/test_llm_repair.py` closes the gap they leave in the import block (I001).

In `tests/test_place_auto.py` change line 15 to
`from kicad_skill.adapters.operations.llm_config import LlmSettings`, and lines 118 and 121 to:

```python
    args = ["--set", "llm.max_usd=0", "board", "place-auto", str(board), "--repair-llm", "--json-bare"]
```

```python
    assert "llm.max_usd" in result.stdout
```

In `tests/test_mcp_server.py` lines 149-150:

```python
    _, replies = mcp_session([call], errlog=tmp_path / "e", extra_env={"KICAD_SKILL___LLM__MAX_USD": "0"})
    assert "llm.max_usd" in replies[0].text
```

In `tests/test_packaging.py` line 53: `f"{PACKAGE}/adapters/config/defaultconfig.d/55-llm.toml",`.

- [ ] **Step 2: Run the tests to see them fail at assertion level**

Run: `.venv/bin/python -m pytest tests/test_place_auto.py::test_the_cli_reads_the_cap_from_the_configuration_and_refuses_a_bad_one_before_placing -q`
Expected: FAIL at `assert "llm.max_usd" in result.stdout`: the unknown `[llm]` section is ignored, and place-auto
exits 2 for another reason before the cap matters (`InputError` "no part of the board belongs to a schematic block",
or `ToolMissingError` without `claude` on PATH; lens review F8, probed). This is the assertion-level RED; `tests/test_llm_config.py` fails at collection (`No module named
...llm_config`) until Step 3.

- [ ] **Step 3: Write the section module**

`src/kicad_skill/adapters/operations/llm_config.py`:

```python
"""The ``[llm]`` configuration section: the settings kicad-skill's LLM steps share.

``board place-auto --repair-llm`` (MCP ``place.repair_llm``) reads it; one cap bounds each run.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.routing_inputs import DEFAULT_LLM_MAX_USD

__all__ = ["LLM_SECTION", "LlmSettings", "llm_settings"]

#: The configuration section holding the LLM steps' settings.
LLM_SECTION = "llm"


class LlmSettings(BaseModel, frozen=True):
    """The ``[llm]`` settings.

    Attributes:
        max_usd: the most one LLM run may spend, US dollars, unless the run names its own cap.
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
```

In `llm_repair.py` delete the block from `#: The configuration section holding the step's settings.` through the end
of `llm_settings` (the lines between `_ORDINALS = {6: "sixth"}` and `@dataclass(frozen=True)` above
`class LlmRepairRequest`), remove `"LLM_SECTION"`, `"LlmSettings"`, `"llm_settings"` from `__all__`, and remove the
imports only that block used: `from collections.abc import Mapping`,
`from kicad_skill.adapters.operations.inputs import InputError`, and `ConfigDict, Field` from the pydantic import (it
keeps `BaseModel, ValidationError`).

Rename the shipped file and write it:

```bash
git -C /media/srv-main-softdev/hardware/kicad-skill/.worktrees/krt-placer mv \
  src/kicad_skill/adapters/config/defaultconfig.d/55-llm-repair.toml \
  src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml
```

`src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml`:

```toml
# ==============================================================================
# The LLM steps: `kicad-skill board place-auto --repair-llm` (MCP place.repair_llm)
# ==============================================================================
#
# Each step runs Claude Code headless (the `claude` command, logged in).
#
# Environment variables: KICAD_SKILL___LLM__<KEY>=value (for example
# KICAD_SKILL___LLM__MAX_USD=3).
# .env: LLM__<KEY>=value
[llm]

# Purpose: The most one LLM run may spend, in US dollars; `--llm-max-usd` (MCP place.llm_max_usd)
#          overrides it for one run. Measured repairs cost 0.33 to 0.61, so the default stops only a
#          runaway.
# Type: float, above 0 and at most 1000
max_usd = 10.0
```

- [ ] **Step 4: Point every reader at the new module and name**

- `place_auto.py`: remove `LlmSettings,` from the `llm_repair` import block and add
  `from kicad_skill.adapters.operations.llm_config import LlmSettings` inside its `if TYPE_CHECKING:` block (line 86;
  the module uses it only in annotations, ruff TC001); line 150: ``llm`` is the configuration's
  ``[llm]`` section; its cap applies unless ``args`` names one.
- `routing_inputs.py` line 176: `#: The most one LLM repair may spend, US dollars, unless ``[llm] max_usd``
  (55-llm.toml) says otherwise:`; line 199: ``... ``None`` takes the configured cap (``[llm] max_usd``).``
- `cli/commands/routing.py` line 30:
  `from kicad_skill.adapters.operations.llm_config import LLM_SECTION, llm_settings`; line 625:
  `help="The most the LLM repair may spend, US dollars; default: llm.max_usd in the configuration (10).",`
- `cli/commands/mcp.py` line 8: `from kicad_skill.adapters.operations.llm_config import LLM_SECTION`; line 24:
  `the configuration's [krt] section (the router build) and the LLM steps its [llm] section,`
- `mcp_server/server.py` line 45: `from kicad_skill.adapters.operations.llm_config import llm_settings`; line 344:
  `... at most place.llm_max_usd (default: the configuration's llm.max_usd, 10); data.llm`; line 400:
  `"""The MCP server with every KiCad tool registered; the configuration's ``[krt]`` and ``[llm]`` tables."""`
- `CONFIG.md` lines 539-551:

~~~markdown
### `[llm]`: the LLM steps

`kicad-skill board place-auto --repair-llm` (MCP `board_place_auto` with `place.repair_llm`) lets Claude Code, run
headless, repair the board place-auto chose when `board problems` lists an error there.

| Key       | Default | Meaning                                                                                 |
|-----------|---------|-----------------------------------------------------------------------------------------|
| `max_usd` | `10.0`  | The most one LLM run may spend, US dollars; `--llm-max-usd` (`place.llm_max_usd`) wins. |

```bash
# Cap every LLM run at 3 USD
export KICAD_SKILL___LLM__MAX_USD=3
```
~~~

- `CHANGELOG.md` lines 24-25: `cost cap comes from the new `[llm]` configuration section (`max_usd`, default 10;
  environment `KICAD_SKILL___LLM__MAX_USD`), and `--llm-max-usd` (MCP `place.llm_max_usd`) overrides it for one run.`
  (reflowed to 120 columns).
- `skills/kicad-skill/references/pcb-placement.md` line 244: `default: `llm.max_usd` in the configuration`.

- [ ] **Step 5: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_llm_config.py tests/test_llm_repair.py tests/test_place_auto.py tests/test_mcp_server.py tests/test_packaging.py -q`
Expected: all pass (the KiCad-marked ones pass or skip as before).

- [ ] **Step 6: Absence check**

Run: `grep -rnE --include='*.py' --include='*.toml' --include='*.md' '\[llm_repair\]|llm_repair\.max_usd|LLM_REPAIR__|55-llm-repair' src tests skills CONFIG.md CHANGELOG.md`
Expected: no output, exit 1. (Checked against the after-state: none of `[llm]`, `llm.max_usd`, `LLM__`, `55-llm.toml`
matches; each old spelling planted back matches.)

- [ ] **Step 7: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, write the message to a file, then
`git add` the files listed above and `git commit -F <file>`. Subject: `[llm] section replaces [llm_repair], read by
every LLM step`.

### Task 2: the shared runner, with the repair step on it

**Files:**
- Create: `src/kicad_skill/adapters/operations/llm_runner.py`
- Create: `tests/test_llm_runner.py`
- Create (scratch, not committed): `<scratchpad>/arms-runner.json`
- Modify: `src/kicad_skill/adapters/operations/llm_repair.py` (imports, constants, `LlmRepairRequest`,
  `journal_writes`, `llm_ready`, `repair_with_llm`, `__all__`)

**Interfaces:**
- Consumes: `kicad_skill.adapters.claude_code.headless`: `AgentRequest(prompt, workdir, allowed, model, max_usd,
  timeout, path_dirs, environment)`, `run_agent(request, *, command) -> AgentRun` (fields `finished`, `timed_out`,
  `returncode`, `cost_usd`, `turns`, `calls` of `AgentCall(tool, target, ...)`, `denials`, `result`, `log`).
- Produces (`kicad_skill.adapters.operations.llm_runner`):
  - `DEFAULT_TIMEOUT: float = 3600.0`, `RESULT_CHARS: int = 2000`
  - `@dataclass(frozen=True) class AgentSettings(model: str, max_usd: float | None, timeout: float,
    agent: tuple[str, ...] | None)`, all defaulted
  - `@dataclass(frozen=True) class Workspace(folder: Path, journal: Path)`
  - `class AgentRunData(BaseModel, frozen=True)`: `finished, timed_out, returncode, cost_usd, turns, calls, denials,
    result, log`
  - `agent_workspace() -> contextlib.AbstractContextManager[Workspace]`
  - `agent_ready(settings: AgentSettings) -> None`
  - `journal_envelopes(text: str) -> list[dict[str, object]]`
  - `review_with_llm(workspace: Workspace, *, prompt: str, allowed: tuple[str, ...], settings: AgentSettings)
    -> tuple[AgentRunData, list[dict[str, object]]]`
  - `LlmRepairRequest.agent_settings -> AgentSettings` (property, in `llm_repair.py`)

**Out of scope** - do NOT touch, though they look related:
- `adapters/claude_code/headless.py`: the runner calls it as it is; its stream parsing has its own tests.
- `LlmRepairData`'s fields: `data.llm` in place-auto's JSON must stay the same field for field.

**STOP conditions** - stop and report rather than improvise, if:
- `tests/test_llm_repair.py` or `tests/test_llm_repair_kicad.py` needs a change to pass (the refactor must not
  change the step's behaviour);
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_llm_runner.py` drives `review_with_llm` with a stand-in agent program (no KiCad, no `claude`):

```python
"""The shared runner of the LLM steps: one fenced agent run in a staged folder, its verdicts from the journal."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.operations.llm_runner import (
    RESULT_CHARS,
    AgentSettings,
    agent_ready,
    agent_workspace,
    journal_envelopes,
    review_with_llm,
)
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE

ENVELOPE = {"ok": True, "command": "board area", "answer": "yes"}
RULE = "Bash(kicad-skill board area *)"


def _agent(tmp_path: Path, *, hang: int = 0, answer: str = "done") -> tuple[str, ...]:
    """A stand-in agent: records where it ran, its argv and PATH, appends one envelope to the journal, answers."""
    seen = tmp_path / "seen.json"
    record = "{'cwd': os.getcwd(), 'argv': sys.argv[1:], 'path': os.environ['PATH']}"
    result = {"type": "result", "result": answer, "num_turns": 3, "total_cost_usd": 0.25}
    lines = [
        "import json, os, pathlib, sys, time",
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps({record}))",
        f"pathlib.Path(os.environ[{JOURNAL_VARIABLE!r}]).write_text({json.dumps(ENVELOPE)!r} + '\\n')",
        f"time.sleep({hang})",
        f"print({json.dumps(result)!r})",
    ]
    script = tmp_path / "agent.py"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (sys.executable, str(script))


def test_the_journal_yields_each_json_object_line_in_order_and_skips_the_rest() -> None:
    text = '{"command": "a"}\nnot json\n[1, 2]\n\n{"command": "b"}\n'
    assert journal_envelopes(text) == [{"command": "a"}, {"command": "b"}]


def test_the_agent_runs_in_the_workspace_with_the_kicad_skill_folder_first_on_path_and_its_journal_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "elsewhere")
    settings = AgentSettings(model="m1", agent=_agent(tmp_path))
    with agent_workspace() as workspace:
        expected = workspace.folder.resolve()
        run, envelopes = review_with_llm(workspace, prompt="look", allowed=(RULE,), settings=settings)
        folders = (workspace.folder, workspace.journal.parent)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert Path(seen["cwd"]).resolve() == expected
    assert seen["path"].split(os.pathsep) == [str(Path(sys.executable).parent), "elsewhere"]
    assert "look" in seen["argv"]
    assert "m1" in seen["argv"]
    assert any(RULE in arg for arg in seen["argv"])
    assert envelopes == [ENVELOPE]
    assert (run.finished, run.timed_out, run.cost_usd, run.turns, run.result) == (True, False, 0.25, 3, "done")
    assert not any(folder.exists() for folder in folders)


def test_only_the_end_of_a_long_final_answer_is_kept(tmp_path: Path) -> None:
    answer = "a" * 500 + "b" * RESULT_CHARS
    settings = AgentSettings(agent=_agent(tmp_path, answer=answer))
    with agent_workspace() as workspace:
        run, _ = review_with_llm(workspace, prompt="look", allowed=(), settings=settings)
    assert run.result == "b" * RESULT_CHARS


def test_a_run_past_its_timeout_is_stopped_and_reported_as_timed_out(tmp_path: Path) -> None:
    settings = AgentSettings(timeout=2.0, agent=_agent(tmp_path, hang=30))
    with agent_workspace() as workspace:
        run, _ = review_with_llm(workspace, prompt="look", allowed=(), settings=settings)
    assert run.timed_out
    assert not run.finished


def test_without_claude_on_path_a_run_is_refused_before_it_starts_unless_another_agent_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "elsewhere")
    with pytest.raises(ToolMissingError, match="claude"):
        agent_ready(AgentSettings())
    agent_ready(AgentSettings(agent=(sys.executable,)))
```

- [ ] **Step 2: Run the tests to see them fail**

Run: `.venv/bin/python -m pytest tests/test_llm_runner.py -q`
Expected: collection error `No module named 'kicad_skill.adapters.operations.llm_runner'`. The assertion-level RED
comes from the battery in Step 6, where each arm breaks one behaviour these tests name.

- [ ] **Step 3: Write the runner**

`src/kicad_skill/adapters/operations/llm_runner.py`:

```python
"""The one runner of kicad-skill's LLM steps: Claude Code, run headless and fenced, in a folder of staged copies.

A step stages the copies its agent works on into :func:`agent_workspace`'s folder, then calls
:func:`review_with_llm` with its brief and its permission rules. The agent runs there with the ``kicad-skill``
command beside this interpreter first on its ``PATH``. Every kicad-skill command it runs appends its JSON envelope
to the journal (``KICAD_SKILL_JOURNAL``), which sits in a folder of its own outside the agent's, where the agent's
Write cannot reach it: a step reads the commands' verdicts from there, never from what the agent says.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel

from kicad_skill.adapters.claude_code.headless import CLAUDE_REMEDY, AgentRequest, run_agent
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_tool
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE
from kicad_skill.adapters.operations.routing_inputs import DEFAULT_LLM_MAX_USD, DEFAULT_LLM_MODEL

if TYPE_CHECKING:
    from collections.abc import Generator

__all__ = [
    "DEFAULT_TIMEOUT",
    "RESULT_CHARS",
    "AgentRunData",
    "AgentSettings",
    "Workspace",
    "agent_ready",
    "agent_workspace",
    "journal_envelopes",
    "review_with_llm",
]

#: Seconds before a run is stopped: the arms test's longest LLM repair took 701 s.
DEFAULT_TIMEOUT = 3600.0

#: The last characters of the agent's final answer kept for the report.
RESULT_CHARS = 2000


@dataclass(frozen=True)
class AgentSettings:
    """How the agent runs.

    Attributes:
        model: the model the agent runs on.
        max_usd: the most the run may spend, US dollars; ``None`` sets no cap.
        timeout: seconds before the run is stopped.
        agent: the agent program and its leading arguments; ``None`` runs ``claude`` found on ``PATH``.
    """

    model: str = DEFAULT_LLM_MODEL
    max_usd: float | None = DEFAULT_LLM_MAX_USD
    timeout: float = DEFAULT_TIMEOUT
    agent: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Workspace:
    """Where one run works.

    Attributes:
        folder: the agent's working folder; the step stages its copies here.
        journal: the journal the commands append to, in a folder of its own outside ``folder``.
    """

    folder: Path
    journal: Path


class AgentRunData(BaseModel, frozen=True):
    """How the agent's run went, as its stream and its exit reported it.

    Attributes:
        finished: the run reached its end (it was not cut off).
        timed_out: the run was stopped at its timeout.
        returncode: the agent's exit code.
        cost_usd: what the run cost, as Claude Code reports it.
        turns: the turns it took.
        calls: every call the agent made, in order, as ``tool: command or file``.
        denials: each call its fence denied.
        result: the end of the agent's final answer.
        log: the last lines the agent wrote to stderr.
    """

    finished: bool
    timed_out: bool
    returncode: int | None
    cost_usd: float | None
    turns: int | None
    calls: list[str]
    denials: list[str]
    result: str
    log: str


@contextmanager
def agent_workspace() -> Generator[Workspace, None, None]:
    """A fresh agent folder and journal; both are removed when the block ends."""
    with (
        tempfile.TemporaryDirectory(prefix="kicad_skill_llm_") as folder,
        tempfile.TemporaryDirectory(prefix="kicad_skill_journal_") as journal_dir,
    ):
        yield Workspace(Path(folder), Path(journal_dir) / "journal.jsonl")


def _kicad_skill_dir() -> Path:
    """The folder of the ``kicad-skill`` command beside this interpreter, which the agent's PATH starts with.

    Raises:
        ToolMissingError: the running interpreter's folder holds no ``kicad-skill`` command.
    """
    folder = Path(sys.executable).parent
    if shutil.which("kicad-skill", path=str(folder)) is None:
        raise ToolMissingError("kicad-skill", f"install kicad-skill so its command sits beside {sys.executable}")
    return folder


def agent_ready(settings: AgentSettings) -> None:
    """Refuse up front a run that could not start, so work done before it is not lost to a missing command.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH`` (when ``settings.agent`` names no other program), or no
            ``kicad-skill`` command sits beside this interpreter.
    """
    if settings.agent is None:
        find_tool("claude", remedy=CLAUDE_REMEDY)
    _kicad_skill_dir()


def journal_envelopes(text: str) -> list[dict[str, object]]:
    """Each JSON object in the journal, in order (one envelope a line); a line that holds none is skipped.

    Example:
        >>> journal_envelopes('{"command": "board area"}')
        [{'command': 'board area'}]
    """
    envelopes: list[dict[str, object]] = []
    for line in text.splitlines():
        try:
            envelope = json.loads(line)
        except ValueError:
            continue
        if isinstance(envelope, dict):
            envelopes.append(cast("dict[str, object]", envelope))
    return envelopes


def review_with_llm(
    workspace: Workspace, *, prompt: str, allowed: tuple[str, ...], settings: AgentSettings
) -> tuple[AgentRunData, list[dict[str, object]]]:
    """Run the agent in ``workspace.folder`` with ``prompt``, fenced by the permission rules ``allowed``.

    Returns:
        How the run went, and every envelope the commands it ran appended to the journal, in order.

    Raises:
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter, is missing.
        ToolError: the agent could not start.
    """
    request = AgentRequest(
        prompt=prompt,
        workdir=workspace.folder,
        allowed=allowed,
        model=settings.model,
        max_usd=settings.max_usd,
        timeout=settings.timeout,
        path_dirs=(_kicad_skill_dir(),),
        environment=((JOURNAL_VARIABLE, str(workspace.journal)),),
    )
    run = run_agent(request, command=settings.agent)
    data = AgentRunData(
        finished=run.finished,
        timed_out=run.timed_out,
        returncode=run.returncode,
        cost_usd=run.cost_usd,
        turns=run.turns,
        calls=[f"{call.tool}: {call.target}" for call in run.calls],
        denials=list(run.denials),
        result=run.result[-RESULT_CHARS:],
        log=run.log,
    )
    journal = workspace.journal.read_text(encoding="utf-8") if workspace.journal.is_file() else ""
    return data, journal_envelopes(journal)
```

- [ ] **Step 4: Put the repair step on the runner**

In `llm_repair.py`:

The import block becomes:

```python
from __future__ import annotations

import shutil
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ValidationError

from kicad_skill.adapters.claude_code.rules import RULES_PAGE, placement_rules
from kicad_skill.adapters.operations.board_problems import ProblemsData, list_board_problems
from kicad_skill.adapters.operations.board_score import MoveScore, board_score
from kicad_skill.adapters.operations.llm_runner import (
    DEFAULT_TIMEOUT,
    AgentSettings,
    agent_ready,
    agent_workspace,
    journal_envelopes,
    review_with_llm,
)
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import DEFAULT_LLM_MAX_USD, DEFAULT_LLM_MODEL
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
```

Remove `"DEFAULT_TIMEOUT"` from `__all__`, and delete the constants `DEFAULT_TIMEOUT` and `RESULT_CHARS` and their
comments, and the function `_kicad_skill_dir`.

`LlmRepairRequest` gains, after its fields:

```python
    @property
    def agent_settings(self) -> AgentSettings:
        """The runner's settings: model, cost cap, timeout and agent program."""
        return AgentSettings(model=self.model, max_usd=self.max_usd, timeout=self.timeout, agent=self.agent)
```

`journal_writes` and a helper replace the old `journal_writes`:

```python
def _writes(envelopes: Sequence[dict[str, object]]) -> list[LlmWriteData]:
    return [_write(envelope) for envelope in envelopes if envelope.get("command") in WRITING_COMMANDS]


def journal_writes(text: str) -> list[LlmWriteData]:
    """Each writing command's verdict, in order, from the journal the commands appended to (one envelope a line)."""
    return _writes(journal_envelopes(text))
```

`llm_ready` becomes:

```python
def llm_ready(request: LlmRepairRequest) -> None:
    """Refuse up front a step that could not run, so a long placement is not lost to a missing command.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH`` (when ``request.agent`` names no other program), or no
            ``kicad-skill`` command sits beside this interpreter.
    """
    agent_ready(request.agent_settings)
```

`repair_with_llm`'s body, from `started = time.monotonic()` through the construction of `data`, becomes (the lines
after it, from `if final == given.text:`, stay as they are):

```python
    started = time.monotonic()
    with agent_workspace() as workspace:
        staged = _stage(workspace.folder, pcb, given.text, request.roles_file)
        errors = _errors(staged, request.roles_file)
        if not errors:
            return LlmRepairData(ran=False, errors_before=0, model=request.model), None
        before = board_score(staged, given.text.encode("utf-8"), given.grounds, necked=given.necked)
        roles = None if request.roles_file is None else ROLES_NAME
        prompt = repair_brief(staged.name, roles=roles, rules=RULES_PAGE)
        settings = request.agent_settings
        run, envelopes = review_with_llm(workspace, prompt=prompt, allowed=agent_rules(), settings=settings)
        final = staged.read_text(encoding="utf-8")
    writes = _writes(envelopes)
    data = LlmRepairData(
        ran=True,
        errors_before=errors,
        model=request.model,
        finished=run.finished,
        timed_out=run.timed_out,
        returncode=run.returncode,
        cost_usd=run.cost_usd,
        turns=run.turns,
        writes=writes,
        calls=run.calls,
        denials=run.denials,
        before=before,
        result=run.result,
        log=run.log,
    )
```

The module docstring's sentence on the journal stays true (the journal is still outside the agent's folder, now
through the runner); no docstring change.

- [ ] **Step 5: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_llm_runner.py tests/test_llm_repair.py tests/test_llm_repair_kicad.py tests/test_place_auto.py -q`
Expected: all pass; `tests/test_llm_repair*.py` unchanged since Task 1.

- [ ] **Step 6: Mutation battery**

`<scratchpad>/arms-runner.json`, run from the worktree:

```json
{
  "tests": ["tests/test_llm_runner.py", "tests/test_llm_repair.py", "tests/test_llm_repair_kicad.py"],
  "arms": [
    {"label": "journal not passed", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "        environment=((JOURNAL_VARIABLE, str(workspace.journal)),),\n", "new": "        environment=(),\n"},
    {"label": "kicad-skill folder not on PATH", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "        path_dirs=(_kicad_skill_dir(),),\n", "new": "        path_dirs=(),\n"},
    {"label": "timeout ignored", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "        timeout=settings.timeout,\n", "new": "        timeout=DEFAULT_TIMEOUT,\n"},
    {"label": "rules dropped", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "        allowed=allowed,\n", "new": "        allowed=(),\n"},
    {"label": "whole answer kept", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "result=run.result[-RESULT_CHARS:],", "new": "result=run.result,"},
    {"label": "non-object lines kept", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "        if isinstance(envelope, dict):\n", "new": "        if True:\n"},
    {"label": "reading commands counted as writes", "file": "src/kicad_skill/adapters/operations/llm_repair.py",
     "old": "if envelope.get(\"command\") in WRITING_COMMANDS]", "new": "]"},
    {"label": "claude checked although another agent is named", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "    if settings.agent is None:\n", "new": "    if True:\n"},
    {"label": "model ignored", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "        model=settings.model,\n", "new": "        model=DEFAULT_LLM_MODEL,\n"},
    {"label": "agent runs elsewhere", "file": "src/kicad_skill/adapters/operations/llm_runner.py",
     "old": "        workdir=workspace.folder,\n", "new": "        workdir=workspace.journal.parent,\n"},
    {"label": "repair drops the journal's verdicts", "file": "src/kicad_skill/adapters/operations/llm_repair.py",
     "old": "    writes = _writes(envelopes)\n", "new": "    writes = []\n"}
  ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-runner.json --timeout 900 --log-dir <scratchpad>/arms-runner-logs`
(900 s: with the timeout arm, `test_llm_repair_kicad.py`'s stand-in agent sleeps its full 600 s; at 300 s that
arm read TIMEOUT although `test_llm_runner.py` had already failed it.)
Expected: baseline green first and last, every arm KILLED (`tests/test_llm_repair_kicad.py` needs KiCad: run the
battery on a host that has it, as this one does; lens review F2).

- [ ] **Step 7: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, `git add` the two new files and `llm_repair.py`, commit with
the message file. Subject: `LLM steps share one runner: staging, fenced agent run, journal`.

### Task 3: the runner owns its fence and its journal, and finds kicad-skill outside a venv

Lens review findings F1, F3, F4, F5 (2026-12-07): the runner refused every non-venv install on Windows (CI's
included), left the `proposals/` fence to each caller, lost a whole run to one journal line cut mid-character, and
handed back raw dicts.

**Files:**
- Modify: `src/kicad_skill/adapters/operations/llm_runner.py`
- Modify: `src/kicad_skill/adapters/operations/llm_repair.py` (`PROPOSALS`, `agent_rules`, `_stage`, `_write`, `_writes`)
- Modify: `tests/test_llm_runner.py`, `tests/test_llm_repair.py:45-57,59-90` (the fence order and the journal test)

**Interfaces:**
- Consumes: Task 2's runner.
- Produces (`llm_runner`): `PROPOSALS: str = "proposals"`, `RUNNER_RULES: tuple[str, ...]`,
  `fence(rules: Sequence[str]) -> tuple[str, ...]`, `class JournalError(BaseModel, frozen=True)` (`type`, `message`),
  `class JournalEnvelope(BaseModel, frozen=True)` (`command: str`, `answer: str | None`, `data: object`,
  `error: JournalError | None`), `read_journal(path: Path) -> list[JournalEnvelope]`;
  `journal_envelopes(text) -> list[JournalEnvelope]`; `review_with_llm` returns `list[JournalEnvelope]`;
  `agent_workspace()` creates `folder / PROPOSALS`.

**Out of scope** - do NOT touch: `LlmRepairRequest`'s fields (lens finding F6 is settled when M2's tasks are
written); `headless.py`.

**STOP conditions** - stop and report rather than improvise, if:
- `tests/test_llm_repair_kicad.py` needs a change to pass;
- a test outside the Files list pins the old `ToolMissingError` text of `_kicad_skill_dir`;
- an arm of the battery survives and is not an equivalent mutant.

- [ ] **Step 1: Write the failing tests**

In `tests/test_llm_runner.py`: add `import sysconfig` and `from kicad_skill.adapters.operations.llm_runner import
PROPOSALS, read_journal` (to the existing import block), and replace the journal test and the envelope assertion:

```python
def test_the_journal_yields_each_envelope_line_in_order_and_skips_the_rest() -> None:
    text = '{"command": "a"}\nnot json\n[1, 2]\n{"answer": "yes"}\n\n{"command": "b", "answer": "no"}\n'
    assert [(e.command, e.answer) for e in journal_envelopes(text)] == [("a", None), ("b", "no")]


def test_a_journal_line_cut_mid_character_is_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    journal = tmp_path / "journal.jsonl"
    journal.write_bytes(json.dumps(ENVELOPE).encode() + b'\n{"command": "board area", "answer": "\xc3')
    assert [e.command for e in read_journal(journal)] == ["board area"]
    assert read_journal(tmp_path / "missing.jsonl") == []


def test_the_kicad_skill_command_is_found_in_the_scripts_folder_when_not_beside_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    command = scripts / ("kicad-skill.exe" if os.name == "nt" else "kicad-skill")
    command.write_text("", encoding="utf-8")
    command.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))

    def scripts_path(*_args: object, **_kwargs: object) -> str:
        return str(scripts)

    monkeypatch.setattr(sysconfig, "get_path", scripts_path)
    agent_ready(AgentSettings(agent=("x",)))
    command.unlink()
    with pytest.raises(ToolMissingError, match="kicad-skill"):
        agent_ready(AgentSettings(agent=("x",)))
```

In `test_the_agent_runs_in_the_workspace_...`: inside the `with` block add
`assert (workspace.folder / PROPOSALS).is_dir()`; replace `assert envelopes == [ENVELOPE]` with
`assert [(e.command, e.answer) for e in envelopes] == [("board area", "yes")]`; add
`assert any("Edit(./proposals/**)" in arg for arg in seen["argv"])` (the caller passed only `RULE`).

In `tests/test_llm_repair.py` the fence test's expected tuple becomes (the runner's rules come last):

```python
    assert agent_rules() == (
        "Bash(kicad-skill board problems *)",
        "Bash(kicad-skill board area *)",
        "Bash(kicad-skill board nearest-fit *)",
        "Bash(kicad-skill board apply-moves *)",
        "Bash(kicad-skill board draw-routes *)",
        "Bash(kicad-skill board steer-routes *)",
        "Bash(kicad-skill board --help)",
        "Bash(kicad-skill --help)",
        "Edit(./proposals/**)",
    )
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_llm_runner.py -q` (import error until Step 3: `PROPOSALS`,
`read_journal`), then after Step 3 `tests/test_llm_repair.py`. The assertion-level RED is the battery of Step 5.

- [ ] **Step 3: Implement**

`llm_runner.py`: add `import sysconfig`; `from collections.abc import Sequence` joins the `TYPE_CHECKING` block;
the pydantic import becomes `from pydantic import BaseModel, ConfigDict, ValidationError`; `json` and `cast` are no
longer imported. Add to `__all__`: `"PROPOSALS"`, `"RUNNER_RULES"`, `"JournalEnvelope"`, `"JournalError"`,
`"fence"`, `"read_journal"`, keeping it sorted (ruff RUF022). New and changed code:

```python
#: The folder, inside the agent's, where the agent may write; the only place it may.
PROPOSALS = "proposals"

#: The rules every agent gets on top of its step's: the top-level help, and writing under ``proposals/``.
RUNNER_RULES = ("Bash(kicad-skill --help)", f"Edit(./{PROPOSALS}/**)")


class JournalError(BaseModel, frozen=True):
    """A command's error, as its envelope carries it.

    Attributes:
        type: the error's type name.
        message: what went wrong.
    """

    type: str = ""
    message: str = ""


class JournalEnvelope(BaseModel, frozen=True):
    """One command's result, as the command appended it to the journal.

    Attributes:
        command: the command (``board apply-moves``).
        answer: its answer (``yes``, ``no``); ``None`` when it could not run.
        data: its data; each step reads the fields of the commands it judges.
        error: why it could not run; ``None`` when it ran.
    """

    model_config = ConfigDict(extra="ignore")

    command: str
    answer: str | None = None
    data: object = None
    error: JournalError | None = None


def fence(rules: Sequence[str]) -> tuple[str, ...]:
    """``rules`` and the runner's own rules after them, each once, so no step can leave the fence out.

    Example:
        >>> fence(("Bash(kicad-skill board area *)",))
        ('Bash(kicad-skill board area *)', 'Bash(kicad-skill --help)', 'Edit(./proposals/**)')
    """
    return tuple(dict.fromkeys((*rules, *RUNNER_RULES)))
```

`agent_workspace` creates the writable folder before it yields:

```python
    with (
        tempfile.TemporaryDirectory(prefix="kicad_skill_llm_") as folder,
        tempfile.TemporaryDirectory(prefix="kicad_skill_journal_") as journal_dir,
    ):
        (Path(folder) / PROPOSALS).mkdir()
        yield Workspace(Path(folder), Path(journal_dir) / "journal.jsonl")
```

`_kicad_skill_dir` looks in the interpreter's scripts folder too:

```python
def _kicad_skill_dir() -> Path:
    """The folder holding this install's ``kicad-skill`` command, which the agent's PATH starts with.

    A venv puts it beside the interpreter; an install into a system interpreter puts it in the interpreter's
    scripts folder (on Windows ``Scripts`` below ``python.exe``, as CI's install does). Both are tried, in that
    order.

    Raises:
        ToolMissingError: neither folder holds a ``kicad-skill`` command.
    """
    for folder in (Path(sys.executable).parent, Path(sysconfig.get_path("scripts"))):
        if shutil.which("kicad-skill", path=str(folder)) is not None:
            return folder
    raise ToolMissingError("kicad-skill", f"install kicad-skill into the environment of {sys.executable}")
```

`journal_envelopes` and the new `read_journal`:

```python
def _envelope(line: str) -> JournalEnvelope | None:
    try:
        return JournalEnvelope.model_validate_json(line)
    except ValidationError:
        return None


def journal_envelopes(text: str) -> list[JournalEnvelope]:
    """Each command envelope in the journal, in order (one a line); a line that holds none is skipped.

    Example:
        >>> [e.command for e in journal_envelopes('{"command": "board area"}')]
        ['board area']
    """
    return [envelope for envelope in map(_envelope, text.split("\n")) if envelope is not None]


def read_journal(path: Path) -> list[JournalEnvelope]:
    """The journal's envelopes; none when no command wrote one.

    A command stopped at the timeout can leave its line cut mid-character: the broken bytes are replaced, so that
    line is skipped and every whole one before it is kept, rather than the run being lost to a decode error.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    return journal_envelopes(text)
```

In `review_with_llm`: the return annotation becomes `tuple[AgentRunData, list[JournalEnvelope]]`, the request's
rules `allowed=fence(allowed),`, and its last two lines become `return data, read_journal(workspace.journal)`.

`llm_repair.py`: delete `PROPOSALS` and its comment, and import `PROPOSALS`, `JournalEnvelope` and `fence` from the
runner (`journal_envelopes` stays imported); `agent_rules` becomes:

```python
def agent_rules() -> tuple[str, ...]:
    """The agent's permission rules: each board command as its own Bash rule, the board help, and the runner's."""
    verbs = (*READING_VERBS, *WRITING_VERBS)
    return fence((*(f"Bash(kicad-skill board {verb} *)" for verb in verbs), "Bash(kicad-skill board --help)"))
```

`_stage` drops its line `(folder / PROPOSALS).mkdir()`; `_write` and `_writes` take envelopes:

```python
def _write(envelope: JournalEnvelope) -> LlmWriteData:
    raw = envelope.data
    data = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
    error = envelope.error
    return LlmWriteData(
        command=envelope.command,
        answer=envelope.answer,
        kept=data.get("kept") is True,
        before=_score(data.get("before")),
        after=_score(data.get("after")),
        error="" if error is None else f"{error.type}: {error.message}",
    )


def _writes(envelopes: Sequence[JournalEnvelope]) -> list[LlmWriteData]:
    return [_write(envelope) for envelope in envelopes if envelope.command in WRITING_COMMANDS]
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_llm_runner.py tests/test_llm_repair.py tests/test_llm_repair_kicad.py tests/test_place_auto.py -q`
and `.venv/bin/python -m pytest --doctest-modules src/kicad_skill/adapters/operations/llm_runner.py -q`.
Expected: all pass.

- [ ] **Step 5: Mutation battery**

A spec of its own (`<scratchpad>/arms-runner-3.json`), tests `tests/test_llm_runner.py`, `tests/test_llm_repair.py`,
arms on `llm_runner.py`: `errors="replace"` removed (`encoding="utf-8", errors="replace")` ->
`encoding="utf-8")`); the scripts folder dropped (`(Path(sys.executable).parent, Path(sysconfig.get_path("scripts")))`
-> `(Path(sys.executable).parent,)`); the fence not applied (`allowed=fence(allowed),` -> `allowed=allowed,`); the
writable folder not made (`        (Path(folder) / PROPOSALS).mkdir()\n` -> ``). Run as in Task 2, Step 6. Expected:
every arm KILLED.

- [ ] **Step 6: Gate and commit**

Gate as in Global Constraints; subject: `LLM runner: owns the proposals fence, reads a cut journal, finds
kicad-skill outside a venv`.
