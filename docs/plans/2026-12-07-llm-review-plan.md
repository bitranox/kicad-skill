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

---

## DETAILED: M2

Written after M1 against the runner as M1 built it (HIGH, "Checkpoint after M1"), from the decomposition the
controller fixed first (interfaces and decisions; the user approved D3, "Two calls: judge, then --accept
(Recommended)", 2026-12-08). Plan run (self-review item 9): every task below was drafted and proven in a scratch clone
of `pcb-krt-placer` from e76b7e2, task by task in this order, each task's blocks applied from files exactly as shown
here and replayed onto the previous task's tip to an identical tree (a planted one-character change reported each
time); after each task ruff, ruff format (this text included), pyright strict and lint-imports were clean and the
task's mutation battery had every arm KILLED. Full suite after Task 10: 2462 passed, 15 skipped (the THT board set).
No real `claude` run was made; the agent is a stand-in program in every test.

Known gap, recorded rather than closed: `board apply-review`'s routed re-judge branch (a trimmed list on a routed
board) is reached in tests only with the stand-in router, which never judges a call better; Task 9 marks it ASSUMED.
Task 12's real run is unrouted, so it does not reach it either; the M2 end reviews decide whether a KRT-marked test
that routes a real board is added.


### Task 4: the runner tidied before M2 uses it: typed calls and answers, a filtered journal, one settings field

The minors M1's end reviews carried into M2 (MID, "Carried from M1's end reviews") and lens finding F6, fixed before
M2's code is written against the runner (decision D1). `place-auto`'s `data.llm` changes shape: the nine fields
copied from the agent's run move under `data.llm.run`, and each call becomes `{tool, target, failed}` instead of a
`tool: target` string. The feature is unreleased (CHANGELOG `[Unreleased]` only), so no compatibility shim; the
CHANGELOG entry is reworded (decision D2). The repair step's behaviour is otherwise unchanged.

**Files:**
- Modify (whole file below): `src/kicad_skill/adapters/operations/llm_config.py`,
  `src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml`, `src/kicad_skill/adapters/operations/llm_runner.py`,
  `src/kicad_skill/adapters/operations/llm_repair.py`, `tests/test_llm_runner.py`, `tests/test_llm_repair.py`
- Modify (replacements below): `src/kicad_skill/adapters/operations/routing_inputs.py` (import, the two LLM
  constants), `src/kicad_skill/adapters/cli/commands/routing.py` (imports),
  `src/kicad_skill/adapters/operations/place_auto.py` (import, `place_request`), `tests/test_llm_repair_kicad.py`,
  `tests/test_place_auto.py`, `tests/test_krt_route_e2e.py`, `tests/test_llm_config.py`, `CHANGELOG.md`,
  `skills/kicad-skill/references/pcb-placement.md` (the `data.llm` field list)
- Create (scratch, not committed): `<scratchpad>/arms-runner-4.json`

**Interfaces:**
- Consumes: Task 3's runner (`PROPOSALS`, `RUNNER_RULES`, `fence`, `JournalError`, `JournalEnvelope`,
  `agent_workspace`, `agent_ready`, `review_with_llm`, `read_journal`); `kicad_skill.adapters.claude_code.headless`:
  `run_agent(request, *, command) -> AgentRun` whose `calls` are `AgentCall(tool: str, target: str,
  failed: bool | None, output: str)`; `kicad_skill.adapters.operations.results.Answer` (`YES = "yes"`, `NO = "no"`).
- Produces (`kicad_skill.adapters.operations.llm_config`): `DEFAULT_LLM_MODEL: str = "opus"`,
  `DEFAULT_LLM_MAX_USD: float = 10.0` (moved from `routing_inputs.py`, which imports the model default from here).
- Produces (`kicad_skill.adapters.operations.llm_runner`):
  - `AGENT_TIMEOUT: float = 3600.0` (renamed from `DEFAULT_TIMEOUT`; `kicad_cli.runner.DEFAULT_TIMEOUT`, 600 s,
    keeps its name)
  - `class AgentCallData(BaseModel, frozen=True)`: `tool: str`, `target: str`, `failed: bool | None`
  - `AgentRunData.calls: list[AgentCallData]` (its other eight fields unchanged)
  - `JournalEnvelope.answer: Answer | None`; a line whose answer is neither `yes` nor `no` is skipped
  - `@dataclass(frozen=True) class LlmRun`: `data: AgentRunData`, `envelopes: list[JournalEnvelope]`
  - `review_with_llm(workspace: Workspace, *, prompt: str, allowed: tuple[str, ...], settings: AgentSettings,
    commands: Collection[str]) -> LlmRun`
  - `read_journal(path: Path, *, commands: Collection[str]) -> list[JournalEnvelope]`: reads the file a line at a
    time (binary, split on `b"\n"` only, each line decoded with `errors="replace"`) and keeps only the envelopes of
    `commands`
  - `journal_envelopes` is removed (only tests used it; they read through `read_journal`)
- Produces (`kicad_skill.adapters.operations.llm_repair`):
  - `@dataclass(frozen=True) class LlmRepairRequest`: `roles_file: str | None`,
    `settings: AgentSettings = field(default_factory=AgentSettings)` (the property `agent_settings` is gone)
  - `LlmRepairData`: `ran, errors_before, model, writes, before, after, kept, refused, run: AgentRunData | None = None,
    seconds` (the nine copied run fields are gone)
  - `LlmWriteData.answer: Answer | None`; `LlmWriteData.from_envelope(envelope: JournalEnvelope) -> LlmWriteData`
  - `WRITING_COMMANDS` joins `__all__`; `journal_writes` is deleted
- Memory (self-review item 7): `read_journal` holds one line's bytes and its decoded text at a time, plus the
  envelopes it keeps; the journal grows by one line per command the agent ran (bounded by the run's cost cap and
  timeout, not by a caller-sized input), and only the kept envelopes grow with it. Measured on this task's code:
  peak 136 507 B at 500 filler lines of 1 KB, 135 894 B at 5000 and at 50 000 (`tracemalloc`).

**Out of scope** - do NOT touch, though they look related:
- `src/kicad_skill/adapters/claude_code/headless.py`: its own `AgentRun` and `AgentCall` stay; the runner's record
  is named `LlmRun` so the two run types are never confused in `llm_runner.py`, which uses both.
- `src/kicad_skill/adapters/kicad_cli/runner.py`'s `DEFAULT_TIMEOUT` (600 s for one kicad-cli call): a different
  timeout, which is why the runner's is renamed.
- `CONFIG.md`'s `[llm]` text: Task 11 rewrites it with the review steps; it already says "one LLM run".
- `docs/plans/` and `docs/research/`: dated records of the earlier names.
- The CLI's and the MCP tool's help texts: they name `data.llm`, not its fields.

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text of a replacement;
- `tests/test_llm_repair_kicad.py` needs a change beyond the replacements below to pass;
- the absence check in Step 5 prints a line;
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_llm_runner.py` (whole file): the stand-in agent now also reports three calls (one ran, one failed, one
whose result never came); the journal tests read through `read_journal` with the commands asked for; new tests for an
answer outside yes/no, for the run keeping only the commands asked for, and for the memory bound (peak at two journal
sizes):

```python
"""The shared runner of the LLM steps: one fenced agent run in a staged folder, its verdicts from the journal."""

from __future__ import annotations

import json
import os
import shutil
import sys
import sysconfig
import tempfile
import tracemalloc
from pathlib import Path

import pytest

from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.operations.llm_runner import (
    PROPOSALS,
    RESULT_CHARS,
    AgentCallData,
    AgentSettings,
    agent_ready,
    agent_workspace,
    read_journal,
    review_with_llm,
)
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE, Answer

ENVELOPE = {"ok": True, "command": "board area", "answer": "yes"}
RULE = "Bash(kicad-skill board area *)"
AREA = ("board area",)


def _call_events() -> list[str]:
    """A stream reporting two Bash calls: one that ran, one that failed, and a Write whose result never came."""
    uses = [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "kicad-skill board area b.kicad_pcb"}},
        {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "kicad-skill board drc b.kicad_pcb"}},
        {"type": "tool_use", "id": "t3", "name": "Write", "input": {"file_path": "proposals/m.json"}},
    ]
    results = [
        {"type": "tool_result", "tool_use_id": "t1", "is_error": False, "content": "{}"},
        {"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": "denied"},
    ]
    return [
        json.dumps({"type": "assistant", "message": {"content": uses}}),
        json.dumps({"type": "user", "message": {"content": results}}),
    ]


def _agent(tmp_path: Path, *, hang: int = 0, answer: str = "done") -> tuple[str, ...]:
    """A stand-in agent: records where it ran, its argv and PATH, appends one envelope to the journal, answers."""
    seen = tmp_path / "seen.json"
    record = "{'cwd': os.getcwd(), 'argv': sys.argv[1:], 'path': os.environ['PATH']}"
    result = {"type": "result", "result": answer, "num_turns": 3, "total_cost_usd": 0.25}
    lines = [
        "import json, os, pathlib, sys, time",
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps({record}))",
        f"pathlib.Path(os.environ[{JOURNAL_VARIABLE!r}]).write_text({json.dumps(ENVELOPE)!r} + '\\n')",
        *(f"print({event!r})" for event in _call_events()),
        f"time.sleep({hang})",
        f"print({json.dumps(result)!r})",
    ]
    script = tmp_path / "agent.py"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (sys.executable, str(script))


def _journal(tmp_path: Path, lines: list[str]) -> Path:
    journal = tmp_path / "journal.jsonl"
    journal.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return journal


def test_the_journal_yields_each_envelope_line_of_the_commands_asked_for_in_order_and_skips_the_rest(
    tmp_path: Path,
) -> None:
    lines = ['{"command": "a"}', "not json", "[1, 2]", '{"answer": "yes"}', "", '{"command": "c", "answer": "yes"}']
    journal = _journal(tmp_path, [*lines, '{"command": "b", "answer": "no"}'])
    assert [(e.command, e.answer) for e in read_journal(journal, commands=("a", "b"))] == [
        ("a", None),
        ("b", Answer.NO),
    ]
    assert read_journal(journal, commands=()) == []


def test_an_envelope_whose_answer_is_neither_yes_nor_no_is_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    lines = [
        '{"command": "a", "answer": "maybe"}',
        '{"command": "a", "answer": "yes"}',
        '{"command": "a", "answer": 1}',
    ]
    journal = _journal(tmp_path, lines)
    assert [e.answer for e in read_journal(journal, commands=("a",))] == [Answer.YES]


def test_a_journal_line_cut_mid_character_is_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    journal = tmp_path / "journal.jsonl"
    journal.write_bytes(json.dumps(ENVELOPE).encode() + b'\n{"command": "board area", "answer": "\xc3')
    assert [e.command for e in read_journal(journal, commands=AREA)] == ["board area"]
    assert read_journal(tmp_path / "missing.jsonl", commands=AREA) == []


def test_an_envelope_holding_a_unicode_line_separator_is_read_back_whole(tmp_path: Path) -> None:
    # The writer leaves U+2028, U+2029 and U+0085 unescaped inside strings; only its newline ends an envelope.
    net = "N" + chr(0x2028) + "E" + chr(0x2029) + "T" + chr(0x0085)
    line = json.dumps({"command": "board area", "answer": "yes", "data": {"net": net}}, ensure_ascii=False)
    journal = tmp_path / "journal.jsonl"
    with journal.open("w", encoding="utf-8", newline="") as stream:
        stream.write(line + "\n" + json.dumps({"command": "board drc"}) + "\r\n" + line + "\r\n")
    envelopes = read_journal(journal, commands=("board area", "board drc"))
    assert [e.command for e in envelopes] == ["board area", "board drc", "board area"]
    assert envelopes[0].data == envelopes[2].data == {"net": net}


def _filler_journal(path: Path, *, fillers: int) -> Path:
    """``fillers`` envelopes of a command not asked for, each with 1 KB of data, and one asked for at each end."""
    filler = json.dumps({"command": "board area", "answer": "yes", "data": {"render": "x" * 1000}})
    kept = json.dumps({"command": "board apply-moves", "answer": "no", "data": {"kept": False}})
    with path.open("w", encoding="utf-8") as stream:
        stream.write(kept + "\n")
        for _ in range(fillers):
            stream.write(filler + "\n")
        stream.write(kept + "\n")
    return path


def _peak_bytes(journal: Path) -> int:
    tracemalloc.start()
    try:
        envelopes = read_journal(journal, commands=("board apply-moves",))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(envelopes) == 2
    return peak


def test_reading_the_journal_holds_the_envelopes_kept_not_the_file(tmp_path: Path) -> None:
    small = _peak_bytes(_filler_journal(tmp_path / "small.jsonl", fillers=500))
    large = _peak_bytes(_filler_journal(tmp_path / "large.jsonl", fillers=5000))
    # 500 and 5000 fillers are about 0.5 and 5 MB of journal; read whole, the peak grows tenfold with them.
    assert large < 2 * small, (small, large)
    assert large < 500_000, large


def _scripts_folder_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An interpreter whose folder holds no ``kicad-skill``, and a scripts folder that does: CI's Windows layout."""
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (tmp_path / "interpreter").mkdir()
    command = scripts / ("kicad-skill.exe" if os.name == "nt" else "kicad-skill")
    command.write_text("", encoding="utf-8")
    command.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "interpreter" / "python"))

    def scripts_path(*_args: object, **_kwargs: object) -> str:
        return str(scripts)

    monkeypatch.setattr(sysconfig, "get_path", scripts_path)
    return command


def test_the_kicad_skill_command_is_found_in_the_scripts_folder_when_not_beside_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = _scripts_folder_only(tmp_path, monkeypatch)
    agent_ready(AgentSettings(agent=("x",)))
    command.unlink()
    with pytest.raises(ToolMissingError, match="kicad-skill"):
        agent_ready(AgentSettings(agent=("x",)))


def test_the_agent_runs_in_the_workspace_with_the_kicad_skill_folder_first_on_path_and_its_journal_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "elsewhere")
    settings = AgentSettings(model="m1", agent=_agent(tmp_path))
    with agent_workspace() as workspace:
        expected = workspace.folder.resolve()
        assert (workspace.folder / PROPOSALS).is_dir()
        run = review_with_llm(workspace, prompt="look", allowed=(RULE,), settings=settings, commands=AREA)
        folders = (workspace.folder, workspace.journal.parent)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert Path(seen["cwd"]).resolve() == expected
    first, *rest = seen["path"].split(os.pathsep)
    assert shutil.which("kicad-skill", path=first) is not None
    assert rest == ["elsewhere"]
    assert "look" in seen["argv"]
    assert "m1" in seen["argv"]
    assert any(RULE in arg for arg in seen["argv"])
    assert [(e.command, e.answer) for e in run.envelopes] == [("board area", Answer.YES)]
    assert any("Edit(./proposals/**)" in arg for arg in seen["argv"])
    data = run.data
    assert (data.finished, data.timed_out, data.cost_usd, data.turns, data.result) == (True, False, 0.25, 3, "done")
    assert data.calls == [
        AgentCallData(tool="Bash", target="kicad-skill board area b.kicad_pcb", failed=False),
        AgentCallData(tool="Bash", target="kicad-skill board drc b.kicad_pcb", failed=True),
        AgentCallData(tool="Write", target="proposals/m.json", failed=None),
    ]
    assert not any(folder.exists() for folder in folders)


def test_the_run_keeps_only_the_envelopes_of_the_commands_the_step_asked_for(tmp_path: Path) -> None:
    settings = AgentSettings(agent=_agent(tmp_path))
    with agent_workspace() as workspace:
        run = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=("board drc",))
    assert run.envelopes == []
    assert len(run.data.calls) == 3


def test_the_agent_path_starts_with_the_scripts_folder_when_the_interpreter_folder_has_no_kicad_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AgentSettings(agent=_agent(tmp_path))
    command = _scripts_folder_only(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", os.pathsep.join(("first", "second")))
    with agent_workspace() as workspace:
        review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA)
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert seen["path"].split(os.pathsep) == [str(command.parent), "first", "second"]


def test_only_the_end_of_a_long_final_answer_is_kept(tmp_path: Path) -> None:
    answer = "a" * 500 + "b" * RESULT_CHARS
    settings = AgentSettings(agent=_agent(tmp_path, answer=answer))
    with agent_workspace() as workspace:
        run = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA)
    assert run.data.result == "b" * RESULT_CHARS


def test_a_run_past_its_timeout_is_stopped_and_reported_as_timed_out(tmp_path: Path) -> None:
    settings = AgentSettings(timeout=2.0, agent=_agent(tmp_path, hang=30))
    with agent_workspace() as workspace:
        run = review_with_llm(workspace, prompt="look", allowed=(), settings=settings, commands=AREA)
    assert run.data.timed_out
    assert not run.data.finished


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="chmod 0o500 on the temp folder does not stop removing what it holds on Windows or for root",
)
def test_a_workspace_folder_that_cannot_be_removed_stays_behind_and_leaving_the_block_raises_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Stands in for a Windows process the killed agent left holding its folder: the folders cannot be removed.
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    try:
        with agent_workspace() as workspace:
            (workspace.folder / "board.kicad_pcb").write_text("board", encoding="utf-8")
            workspace.journal.write_text(json.dumps(ENVELOPE) + "\n", encoding="utf-8")
            temp_root.chmod(0o500)
        left = sorted(entry.name for entry in temp_root.iterdir())
        assert left == sorted((workspace.folder.name, workspace.journal.parent.name))
    finally:
        temp_root.chmod(0o700)


def test_without_claude_on_path_a_run_is_refused_before_it_starts_unless_another_agent_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "elsewhere")
    with pytest.raises(ToolMissingError, match="claude"):
        agent_ready(AgentSettings())
    agent_ready(AgentSettings(agent=(sys.executable,)))
```

`tests/test_llm_repair.py` (whole file): the journal-verdict test reads through `read_journal` and
`LlmWriteData.from_envelope`; a new test pins the request's default settings:

```python
"""place-auto's LLM repair step: the brief, the agent's fence, and its writing calls read back.

What the step keeps or refuses on a real board is in ``test_llm_repair_kicad.py``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from kicad_skill.adapters.operations.llm_repair import (
    WRITING_COMMANDS,
    LlmRepairRequest,
    LlmWriteData,
    agent_rules,
    repair_brief,
)
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT, AgentSettings, read_journal
from kicad_skill.adapters.operations.results import Answer

if TYPE_CHECKING:
    from pathlib import Path


def test_the_brief_names_the_copy_the_roles_the_rules_the_budget_and_where_proposals_go() -> None:
    brief = repair_brief("b.kicad_pcb", roles="roles.toml", rules="pcb-placement.md")
    for part in (
        "`b.kicad_pcb`",
        "--roles roles.toml",
        "`pcb-placement.md`",
        "at most 6",
        "`proposals/`",
        "current folder",
    ):
        assert part in brief, part
    assert "kicad-skill board problems b.kicad_pcb --roles roles.toml --json" in brief


def test_without_a_roles_file_the_brief_names_none() -> None:
    brief = repair_brief("b.kicad_pcb", roles=None, rules="pcb-placement.md")
    assert "--roles" not in brief
    assert "ROLES" not in brief
    assert "kicad-skill board problems b.kicad_pcb --json" in brief


def test_the_agent_may_run_only_the_six_board_commands_and_write_only_proposals() -> None:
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


def _score(unconnected: int, cost: float) -> dict[str, object]:
    return {"unconnected": unconnected, "drc_errors": 0, "ground_necked": [], "cost": cost}


def _envelope(command: str, *, kept: bool, after: dict[str, object] | None) -> dict[str, object]:
    data = {"before": _score(2, 100.0), "after": after, "kept": kept}
    return {"ok": True, "command": command, "answer": "yes" if kept else "no", "data": data, "skipped": []}


def test_each_writing_command_is_read_from_the_journal_with_its_verdict_and_reading_commands_are_not(
    tmp_path: Path,
) -> None:
    error = {"type": "InputError", "message": "steer file s.json does not exist"}
    refused: dict[str, object] = {"ok": False, "command": "board steer-routes", "answer": None, "error": error}
    lines: list[dict[str, object]] = [
        {"ok": True, "command": "board problems", "answer": "no", "data": {"errors": 1}, "skipped": []},
        _envelope("board apply-moves", kept=True, after=_score(1, 104.0)),
        refused,
        _envelope("board draw-routes", kept=False, after=None),
    ]
    journal = tmp_path / "journal.jsonl"
    journal.write_text("\n".join(json.dumps(line) for line in lines) + "\nnot json\n", encoding="utf-8")
    writes = [LlmWriteData.from_envelope(e) for e in read_journal(journal, commands=WRITING_COMMANDS)]
    assert [(w.command, w.answer, w.kept) for w in writes] == [
        ("board apply-moves", Answer.YES, True),
        ("board steer-routes", None, False),
        ("board draw-routes", Answer.NO, False),
    ]
    assert writes[0].before is not None
    assert writes[0].after is not None
    assert (writes[0].before.unconnected, writes[0].after.unconnected) == (2, 1)
    assert writes[1].error == "InputError: steer file s.json does not exist"
    assert (writes[1].before, writes[1].after, writes[2].after, writes[0].error) == (None, None, None, "")


def test_the_brief_says_the_rules_page_is_in_the_agents_own_folder_not_in_a_plugin_to_look_for() -> None:
    brief = repair_brief("b.kicad_pcb", roles=None, rules="pcb-placement.md")
    assert "plugin" not in brief, "a real agent went looking for the page in its plugin folders and was denied"
    assert "blocked" in brief


def test_a_repair_request_carries_the_runners_settings_with_their_defaults() -> None:
    request = LlmRepairRequest(roles_file=None)
    assert request.settings == AgentSettings()
    assert (request.settings.model, request.settings.max_usd, request.settings.timeout) == ("opus", 10.0, AGENT_TIMEOUT)
```

The other tests that build a repair request or read the repair's data, each replacement as written (the text is
exact, leading spaces included; an indented fragment is fenced `text`, not `python`, so the gate's Markdown
formatter leaves it as written; each old text occurs exactly once in its file):

In `tests/test_llm_repair_kicad.py`, replace:

```python
from kicad_skill.adapters.operations.llm_repair import GivenBoard, LlmRepairRequest, agent_rules, repair_with_llm
from kicad_skill.adapters.operations.place_auto import llm_step
```

with:

```python
from kicad_skill.adapters.operations.llm_repair import GivenBoard, LlmRepairRequest, agent_rules, repair_with_llm
from kicad_skill.adapters.operations.llm_runner import AgentCallData, AgentSettings
from kicad_skill.adapters.operations.place_auto import llm_step
```

In `tests/test_llm_repair_kicad.py`, replace:

```text
    return LlmRepairRequest(roles_file=None, model="opus", max_usd=1.0, timeout=5.0 if hang else 120.0, agent=agent)
```

with:

```text
    settings = AgentSettings(model="opus", max_usd=1.0, timeout=5.0 if hang else 120.0, agent=agent)
    return LlmRepairRequest(roles_file=None, settings=settings)
```

In `tests/test_llm_repair_kicad.py`, replace:

```text
    assert (data.errors_before, data.cost_usd, data.turns) == (1, 0.5, 2)
```

with:

```text
    assert data.run is not None
    assert (data.errors_before, data.run.cost_usd, data.run.turns) == (1, 0.5, 2)
```

In `tests/test_llm_repair_kicad.py`, replace:

```text
    assert data.calls == ["Bash: kicad-skill board apply-moves p.kicad_pcb"]
```

with:

```text
    assert data.run.calls == [
        AgentCallData(tool="Bash", target="kicad-skill board apply-moves p.kicad_pcb", failed=False)
    ]
```

In `tests/test_llm_repair_kicad.py`, replace:

```text
    assert (data.ran, data.errors_before) == (False, 0)
    assert not (tmp_path / "argv.json").exists()
```

with:

```text
    assert (data.ran, data.errors_before, data.run) == (False, 0, None)
    assert not (tmp_path / "argv.json").exists()
```

In `tests/test_llm_repair_kicad.py`, replace:

```text
    assert (data.timed_out, data.finished) == (True, False)
```

with:

```text
    assert data.run is not None
    assert (data.run.timed_out, data.run.finished) == (True, False)
```

In `tests/test_place_auto.py`, replace:

```python
from kicad_skill.adapters.operations.llm_config import LlmSettings
```

with:

```python
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.llm_runner import AGENT_TIMEOUT
```

In `tests/test_place_auto.py`, replace:

```text
    assert (llm.roles_file, llm.model, llm.max_usd, llm.agent) == (roles, "claude-opus-5-5[1m]", 2.5, None)
```

with:

```text
    settings = llm.settings
    assert (llm.roles_file, settings.model, settings.max_usd) == (roles, "claude-opus-5-5[1m]", 2.5)
    assert (settings.timeout, settings.agent) == (AGENT_TIMEOUT, None)
```

In `tests/test_place_auto.py`, replace:

```text
    assert (asked.max_usd, capped.max_usd) == (3.0, 1.5)
```

with:

```text
    assert (asked.settings.max_usd, capped.settings.max_usd) == (3.0, 1.5)
```

In `tests/test_krt_route_e2e.py`, replace:

```python
from kicad_skill.adapters.operations.llm_repair import LlmRepairRequest
```

with:

```python
from kicad_skill.adapters.operations.llm_repair import LlmRepairRequest
from kicad_skill.adapters.operations.llm_runner import AgentSettings
```

In `tests/test_krt_route_e2e.py`, replace:

```text
    llm = LlmRepairRequest(roles_file=None, agent=agent)
```

with:

```text
    llm = LlmRepairRequest(roles_file=None, settings=AgentSettings(agent=agent))
```

In `tests/test_llm_config.py`, replace:

```python
from kicad_skill.adapters.operations.llm_config import LLM_SECTION, LlmSettings, llm_settings
```

with:

```python
from kicad_skill.adapters.operations.llm_config import (
    DEFAULT_LLM_MAX_USD,
    DEFAULT_LLM_MODEL,
    LLM_SECTION,
    LlmSettings,
    llm_settings,
)
from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput
```

In `tests/test_llm_config.py`, replace:

```text
    assert LlmSettings().max_usd == 10.0
```

with:

```text
    assert LlmSettings().max_usd == DEFAULT_LLM_MAX_USD == 10.0


def test_place_auto_runs_on_the_shared_default_model() -> None:
    assert PlaceAutoInput().llm_model == DEFAULT_LLM_MODEL == "opus"
```

- [ ] **Step 2: Run the tests to see them fail**

Run each file on its own (a collection error stops the others):

- `.venv/bin/python -m pytest tests/test_llm_runner.py -q`: collection error `ImportError: cannot import name
  'AgentCallData' from 'kicad_skill.adapters.operations.llm_runner'`
- `.venv/bin/python -m pytest tests/test_llm_repair.py -q` and `tests/test_place_auto.py`: `ImportError: cannot
  import name 'AGENT_TIMEOUT' from 'kicad_skill.adapters.operations.llm_runner'`
- `.venv/bin/python -m pytest tests/test_llm_config.py -q`: `ImportError: cannot import name 'DEFAULT_LLM_MODEL'
  from 'kicad_skill.adapters.operations.llm_config'` (`DEFAULT_LLM_MAX_USD` already resolves there, through the
  old module's own import of it)
- `.venv/bin/python -m pytest tests/test_llm_repair_kicad.py -q`: `ImportError: cannot import name 'AgentCallData'`
The assertion-level RED is the battery of Step 6.

- [ ] **Step 3: Implement**

`src/kicad_skill/adapters/operations/llm_config.py` (whole file; the two defaults move here, the docstring names
what every step shares):

```python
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
```

`src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml` (whole file; the cap's comment covers every LLM step,
the measured repair stays as one example):

```toml
# ==============================================================================
# The LLM steps: `kicad-skill board place-auto --repair-llm` (MCP place.repair_llm)
# ==============================================================================
#
# Each step runs Claude Code headless (the `claude` command, logged in), and every
# step reads this section: one setting here bounds them all.
#
# Environment variables: KICAD_SKILL___LLM__<KEY>=value (for example
# KICAD_SKILL___LLM__MAX_USD=3).
# .env: LLM__<KEY>=value
[llm]

# Purpose: The most one run of any LLM step may spend, in US dollars; a step's own
#          option (the repair's `--llm-max-usd`, MCP place.llm_max_usd) overrides it
#          for one run. The default stops only a runaway: a measured repair, for one,
#          cost 0.33 to 0.61.
# Type: float, above 0 and at most 1000
max_usd = 10.0
```

`src/kicad_skill/adapters/operations/llm_runner.py` (whole file):

```python
"""The one runner of kicad-skill's LLM steps: Claude Code, run headless and fenced, in a folder of staged copies.

A step stages the copies its agent works on into :func:`agent_workspace`'s folder, then calls
:func:`review_with_llm` with its brief, its permission rules and the commands whose verdicts it judges. The agent
runs there with the folder holding this install's ``kicad-skill`` command (beside the interpreter, else its scripts
folder) first on its ``PATH``. Every kicad-skill command it runs appends its JSON envelope to the journal
(``KICAD_SKILL_JOURNAL``), which sits in a folder of its own outside the agent's, where the agent's Write cannot reach
it: a step reads the commands' verdicts from there, never from what the agent says.
"""

from __future__ import annotations

import shutil
import sys
import sysconfig
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from kicad_skill.adapters.claude_code.headless import CLAUDE_REMEDY, AgentRequest, run_agent
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_tool
from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MAX_USD, DEFAULT_LLM_MODEL
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE, Answer

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Sequence

__all__ = [
    "AGENT_TIMEOUT",
    "PROPOSALS",
    "RESULT_CHARS",
    "RUNNER_RULES",
    "AgentCallData",
    "AgentRunData",
    "AgentSettings",
    "JournalEnvelope",
    "JournalError",
    "LlmRun",
    "Workspace",
    "agent_ready",
    "agent_workspace",
    "fence",
    "read_journal",
    "review_with_llm",
]

#: Seconds before a run of any LLM step is stopped: the arms test's longest LLM repair took 701 s.
AGENT_TIMEOUT = 3600.0

#: The last characters of the agent's final answer kept for the report.
RESULT_CHARS = 2000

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
        answer: its answer; ``None`` when it could not run.
        data: its data; each step reads the fields of the commands it judges.
        error: why it could not run; ``None`` when it ran.
    """

    model_config = ConfigDict(extra="ignore")

    command: str
    answer: Answer | None = None
    data: object = None
    error: JournalError | None = None


def fence(rules: Sequence[str]) -> tuple[str, ...]:
    """``rules`` and the runner's own rules after them, each once, so no step can leave the fence out.

    Example:
        >>> fence(("Bash(kicad-skill board area *)",))
        ('Bash(kicad-skill board area *)', 'Bash(kicad-skill --help)', 'Edit(./proposals/**)')
    """
    return tuple(dict.fromkeys((*rules, *RUNNER_RULES)))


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
    timeout: float = AGENT_TIMEOUT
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


class AgentCallData(BaseModel, frozen=True):
    """One call the agent made, as its stream reported it.

    Attributes:
        tool: the tool (``Bash``, ``Write``).
        target: the shell command or the file it named.
        failed: whether the call failed; ``None`` when the stream ended before its result.
    """

    tool: str
    target: str
    failed: bool | None


class AgentRunData(BaseModel, frozen=True):
    """How the agent's run went, as its stream and its exit reported it.

    Attributes:
        finished: the run reached its end (it was not cut off).
        timed_out: the run was stopped at its timeout.
        returncode: the agent's exit code.
        cost_usd: what the run cost, as Claude Code reports it.
        turns: the turns it took.
        calls: every call the agent made, in order.
        denials: each call its fence denied.
        result: the end of the agent's final answer.
        log: the last lines the agent wrote to stderr.
    """

    finished: bool
    timed_out: bool
    returncode: int | None
    cost_usd: float | None
    turns: int | None
    calls: list[AgentCallData]
    denials: list[str]
    result: str
    log: str


@dataclass(frozen=True)
class LlmRun:
    """One run of the agent, as a step judges it.

    Attributes:
        data: how the run went.
        envelopes: the envelopes of the commands the step asked for, in the order they ran.
    """

    data: AgentRunData
    envelopes: list[JournalEnvelope]


@contextmanager
def _scratch_folder(prefix: str) -> Generator[Path, None, None]:
    """A new folder in the system temp folder, removed when the block ends as far as it can be.

    What cannot be removed stays behind, unreported: on Windows a process the agent started can still hold the
    folder after a timeout stopped the agent (``taskkill /T /F`` ends its children asynchronously), and raising here
    would discard a run that has already cost money. ``TemporaryDirectory(ignore_cleanup_errors=True)`` does not
    hold that promise: on Python 3.10 (measured 3.10.22) its cleanup of a folder it may not remove recurses until
    ``RecursionError``, the flag notwithstanding.
    """
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@contextmanager
def agent_workspace() -> Generator[Workspace, None, None]:
    """A fresh agent folder and journal; both are removed when the block ends, and one that cannot be stays behind."""
    with _scratch_folder("kicad_skill_llm_") as folder, _scratch_folder("kicad_skill_journal_") as journal_dir:
        (folder / PROPOSALS).mkdir()
        yield Workspace(folder, journal_dir / "journal.jsonl")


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


def agent_ready(settings: AgentSettings) -> None:
    """Refuse up front a run that could not start, so work done before it is not lost to a missing command.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH`` (when ``settings.agent`` names no other program), or no
            ``kicad-skill`` command sits beside this interpreter or in its scripts folder.
    """
    if settings.agent is None:
        find_tool("claude", remedy=CLAUDE_REMEDY)
    _kicad_skill_dir()


def _envelope(line: bytes, commands: Collection[str]) -> JournalEnvelope | None:
    """The line's envelope when it holds one of ``commands``; ``None`` for any other line.

    A line that is no envelope (not JSON, no ``command``, an answer other than yes or no) is skipped like one of a
    command not asked for: the journal is written by every command the agent ran, and one bad line must not cost
    the run.
    """
    try:
        envelope = JournalEnvelope.model_validate_json(line.decode("utf-8", errors="replace"))
    except ValidationError:
        return None
    return envelope if envelope.command in commands else None


def read_journal(path: Path, *, commands: Collection[str]) -> list[JournalEnvelope]:
    """The envelopes of ``commands`` in the journal, in order; none when no such command wrote one.

    The journal is read a line at a time and only the envelopes kept are held, so the commands a step does not
    judge (the agent's reading commands, often most of a run) cost no memory however long the run was. Only ``\\n``
    ends a line: the writer leaves U+2028, U+2029 and U+0085 unescaped inside strings, and a text-mode split would
    cut such an envelope in two; a ``\\r`` left before the ``\\n`` is JSON whitespace. A command stopped at the
    timeout can leave its line cut mid-character: the broken bytes are replaced, so that line is skipped and every
    whole one is kept, rather than the run being lost to a decode error.
    """
    try:
        stream = path.open("rb")
    except FileNotFoundError:
        return []
    with stream:
        return [envelope for envelope in (_envelope(line, commands) for line in stream) if envelope is not None]


def review_with_llm(
    workspace: Workspace,
    *,
    prompt: str,
    allowed: tuple[str, ...],
    settings: AgentSettings,
    commands: Collection[str],
) -> LlmRun:
    """Run the agent in ``workspace.folder`` with ``prompt``, fenced by the permission rules ``allowed``.

    Args:
        workspace: where the agent works and the journal it is given.
        prompt: the step's brief.
        allowed: the step's permission rules; the runner's own are added after them.
        settings: model, cost cap, timeout and agent program.
        commands: the commands whose envelopes the step judges (``board apply-moves``); the rest are not kept.

    Returns:
        How the run went, and the envelopes of ``commands`` the run's commands appended to the journal, in order.

    Raises:
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter or in its scripts folder, is
            missing.
        ToolError: the agent could not start.
    """
    request = AgentRequest(
        prompt=prompt,
        workdir=workspace.folder,
        allowed=fence(allowed),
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
        calls=[AgentCallData(tool=call.tool, target=call.target, failed=call.failed) for call in run.calls],
        denials=list(run.denials),
        result=run.result[-RESULT_CHARS:],
        log=run.log,
    )
    return LlmRun(data=data, envelopes=read_journal(workspace.journal, commands=commands))
```

`src/kicad_skill/adapters/operations/llm_repair.py` (whole file):

```python
"""place-auto's opt-in LLM repair step: Claude Code, run headless, repairs the chosen board with the board commands.

It runs only when ``board problems`` lists an error on the board place-auto chose. The agent works in a folder of
its own holding a copy of the board beside its project, the roles file and the placement rules page; it never
learns where the real board is. It gets the brief of the arms test that found the step worth building
(``docs/research/2026-12-07-repair-arms-prereg.md``), its paths filled in, plus where it works and what is blocked
(the first real run searched the filesystem for the rules page it had beside it, and was denied) and where its JSON
files go. Its fence (:func:`agent_rules`): Bash only for the six board commands and ``--help`` (allowed and not
counted), Write only under ``proposals/``, Read inside the folder (each measured,
``docs/research/2026-12-07-llm-repair-step-design.md``). So the board copy changes
only through ``apply-moves``, ``draw-routes`` and ``steer-routes``, each of which writes only a better board.

What comes back is judged again all the same, by the :class:`~kicad_skill.adapters.operations.board_score.MoveScore`
key against the board as given, and refused when any pad's net changed: the commands never rewire a pad, so a
changed net means the board was written some other way, and a board with different connections can score better
by leaving work out. Only a better board with the same connections is returned.

The six-writing-call budget is a rule of the brief, as in the arms test; the step counts the calls and reports
them, and ``max_usd`` and ``timeout`` bound the run itself.
"""

from __future__ import annotations

import shutil
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ValidationError

from kicad_skill.adapters.claude_code.rules import RULES_PAGE, placement_rules
from kicad_skill.adapters.operations.board_problems import ProblemsData, list_board_problems
from kicad_skill.adapters.operations.board_score import MoveScore, board_score
from kicad_skill.adapters.operations.llm_runner import (
    PROPOSALS,
    AgentRunData,
    AgentSettings,
    JournalEnvelope,
    agent_ready,
    agent_workspace,
    fence,
    review_with_llm,
)
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


__all__ = [
    "WRITING_COMMANDS",
    "GivenBoard",
    "LlmRepairData",
    "LlmRepairRequest",
    "LlmWriteData",
    "agent_rules",
    "llm_ready",
    "repair_brief",
    "repair_with_llm",
]

#: The board commands that change the board; each writes only a better board.
WRITING_VERBS = ("apply-moves", "draw-routes", "steer-routes")

#: Their names in a result envelope.
WRITING_COMMANDS = tuple(f"board {verb}" for verb in WRITING_VERBS)

#: The board commands that only read it.
READING_VERBS = ("problems", "area", "nearest-fit")

#: The most writing calls the brief allows, refused ones included.
WRITE_BUDGET = 6

#: The roles file's name in the agent's folder.
ROLES_NAME = "roles.toml"

_BRIEF = """You repair a placed and routed KiCad board with the `kicad-skill` command line. You work in the current \
folder, which holds everything you need; shell commands other than `kicad-skill board ...` and `--help` are blocked. \
The board is `{board}` (a copy made for you: write it only through the commands below){roles_clause}. First read the \
placement rules and their step 10 in `{rules}`, in this folder. Then run \
`kicad-skill board problems {board}{roles} --json`. For each problem, look at its surroundings with \
`kicad-skill board area {board} --x X --y Y{roles} --render PNG --json` and read the PNG; find free spots with \
`kicad-skill board nearest-fit`. Decide the repair yourself and send it with `kicad-skill board apply-moves`, \
`kicad-skill board draw-routes` or `kicad-skill board steer-routes` (each with{roles} --json); a result is written \
only when it is better than the board as it was (`data.kept`). You may make at most {budget} of these writing calls, \
refused ones included; reading calls are not counted. Stop when `board problems` lists no error, or after the \
{ordinal} writing call. Change no file in any other way. Report every writing call (the JSON file you sent, the \
answer, `data.before` and `data.after`), then the final `board problems` error and warning counts.
Write the JSON files you send, and nothing else, in `{proposals}/`."""

_ORDINALS = {6: "sixth"}


@dataclass(frozen=True)
class LlmRepairRequest:
    """How the step runs.

    Attributes:
        roles_file: the roles file place-auto was given; ``None`` when none.
        settings: how the agent runs: model, cost cap, timeout and agent program.
    """

    roles_file: str | None
    settings: AgentSettings = field(default_factory=AgentSettings)


@dataclass(frozen=True)
class GivenBoard:
    """The board handed to the step.

    Attributes:
        text: the board.
        grounds: its ground nets, left out of the copper cost.
        necked: the ground nets its ground pass narrowed.
    """

    text: str
    grounds: frozenset[str]
    necked: list[str]


class LlmWriteData(BaseModel, frozen=True):
    """One writing command the agent ran, as the command itself recorded it in the journal.

    Attributes:
        command: the command (``board apply-moves``); the agent's whole command line is in ``calls``.
        answer: the command's answer (``yes`` written, ``no`` not); ``None`` when it could not run.
        kept: whether the command wrote the board.
        before: the board as it was; ``None`` when not reported.
        after: the board the command judged; ``None`` when nothing was routed or not reported.
        error: why it could not run (its error type and message); empty when it ran.
    """

    command: str
    answer: Answer | None
    kept: bool
    before: MoveScore | None
    after: MoveScore | None
    error: str = ""

    @classmethod
    def from_envelope(cls, envelope: JournalEnvelope) -> LlmWriteData:
        """The verdict the writing command journaled; a score it did not report, or could not, reads ``None``."""
        raw = envelope.data
        data = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
        error = envelope.error
        return cls(
            command=envelope.command,
            answer=envelope.answer,
            kept=data.get("kept") is True,
            before=_score(data.get("before")),
            after=_score(data.get("after")),
            error="" if error is None else f"{error.type}: {error.message}",
        )


class LlmRepairData(BaseModel, frozen=True):
    """What the step did.

    Attributes:
        ran: whether the agent was started.
        errors_before: the errors ``board problems`` listed on the board given.
        model: the model asked for.
        writes: every writing call, in order.
        before: the board given; ``None`` when the agent was not started.
        after: the board the agent left; ``None`` when it left it as it was or was not started.
        kept: whether the agent's board is the one place-auto goes on with.
        refused: why a better board was not taken (a pad whose net changed); empty otherwise.
        run: how the agent's run went (its calls, denials, cost, turns, whether it timed out; what its commands kept
            by then is judged all the same); ``None`` when it was not started.
        seconds: wall time of the step.
    """

    ran: bool
    errors_before: int
    model: str
    writes: list[LlmWriteData] = []
    before: MoveScore | None = None
    after: MoveScore | None = None
    kept: bool = False
    refused: str = ""
    run: AgentRunData | None = None
    seconds: float = 0.0


def repair_brief(board: str, *, roles: str | None, rules: str) -> str:
    """The arms test's brief with the agent's own paths: the board copy, its roles file, the rules page."""
    return _BRIEF.format(
        board=board,
        roles="" if roles is None else f" --roles {roles}",
        roles_clause="" if roles is None else f", its roles file `{roles}`",
        rules=rules,
        budget=WRITE_BUDGET,
        ordinal=_ORDINALS[WRITE_BUDGET],
        proposals=PROPOSALS,
    )


def agent_rules() -> tuple[str, ...]:
    """The agent's permission rules: each board command as its own Bash rule, the board help, and the runner's."""
    verbs = (*READING_VERBS, *WRITING_VERBS)
    return fence((*(f"Bash(kicad-skill board {verb} *)" for verb in verbs), "Bash(kicad-skill board --help)"))


def _score(value: object) -> MoveScore | None:
    try:
        return MoveScore.model_validate(value) if value is not None else None
    except ValidationError:
        return None


def _pad_nets(text: str) -> dict[str, str]:
    return {f"{fp.reference}.{pad.number}": pad.net for fp in read_board(text).footprints for pad in fp.pads}


def _rewired(before: str, after: str) -> list[str]:
    """The pads whose net differs between the two boards (a pad on one board only counts too)."""
    old, new = _pad_nets(before), _pad_nets(after)
    return sorted(pad for pad in old.keys() | new.keys() if old.get(pad) != new.get(pad))


def llm_ready(request: LlmRepairRequest) -> None:
    """Refuse up front a step that could not run, so a long placement is not lost to a missing command.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH`` (when ``request.settings.agent`` names no other program), or no
            ``kicad-skill`` command sits beside this interpreter or in its scripts folder.
    """
    agent_ready(request.settings)


def _stage(folder: Path, pcb: Path, text: str, roles_file: str | None) -> Path:
    staged = stage_board(pcb, folder, text)
    if roles_file is not None:
        shutil.copyfile(roles_file, folder / ROLES_NAME)
    (folder / RULES_PAGE).write_text(placement_rules(), encoding="utf-8")
    return staged


def _errors(staged: Path, roles_file: str | None) -> int:
    data = list_board_problems(staged, roles_file=roles_file).data
    return data.errors if isinstance(data, ProblemsData) else 0


def _necked(writes: Sequence[LlmWriteData], given: list[str]) -> list[str]:
    """The narrowed grounds of the last board a writing call kept, else those of the board given."""
    kept = [w.after for w in writes if w.kept and w.after is not None]
    return list(kept[-1].ground_necked) if kept else given


def repair_with_llm(pcb: Path, given: GivenBoard, *, request: LlmRepairRequest) -> tuple[LlmRepairData, str | None]:
    """Let the agent repair ``given`` (``pcb`` as place-auto would write it), and return its board when better.

    Args:
        pcb: the board file; its project files are copied beside the agent's copy.
        given: the board to repair, its grounds and its narrowed grounds.
        request: the roles file, and how the agent runs (model, cost cap, timeout, agent program).

    Returns:
        What the step did, and the agent's board when it is better with the same pad nets, else ``None``.

    Raises:
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter or in its scripts folder, is
            missing.
        ToolError: the agent could not start.
        KicadCliError, ReportError: a DRC could not run or be read.
    """
    started = time.monotonic()
    with agent_workspace() as workspace:
        staged = _stage(workspace.folder, pcb, given.text, request.roles_file)
        errors = _errors(staged, request.roles_file)
        if not errors:
            return LlmRepairData(ran=False, errors_before=0, model=request.settings.model), None
        before = board_score(staged, given.text.encode("utf-8"), given.grounds, necked=given.necked)
        roles = None if request.roles_file is None else ROLES_NAME
        prompt = repair_brief(staged.name, roles=roles, rules=RULES_PAGE)
        run = review_with_llm(
            workspace, prompt=prompt, allowed=agent_rules(), settings=request.settings, commands=WRITING_COMMANDS
        )
        final = staged.read_text(encoding="utf-8")
    writes = [LlmWriteData.from_envelope(envelope) for envelope in run.envelopes]
    data = LlmRepairData(
        ran=True, errors_before=errors, model=request.settings.model, writes=writes, before=before, run=run.data
    )
    if final == given.text:
        return data.model_copy(update={"seconds": round(time.monotonic() - started, 1)}), None
    after = board_score(pcb, final.encode("utf-8"), given.grounds, necked=_necked(writes, given.necked))
    rewired = _rewired(given.text, final)
    better = after.key() < before.key()
    update: dict[str, object] = {
        "after": after,
        "kept": better and not rewired,
        "refused": f"pad nets changed: {', '.join(rewired)}" if better and rewired else "",
        "seconds": round(time.monotonic() - started, 1),
    }
    return data.model_copy(update=update), final if better and not rewired else None
```

The callers, the CHANGELOG entry and the rules page, each replacement as written:

In `src/kicad_skill/adapters/operations/routing_inputs.py`, replace:

```python
from pydantic import BaseModel, Field, StringConstraints

from kicad_skill.domain.placement import FootprintMove, Pivot, PlacementError
```

with:

```python
from pydantic import BaseModel, Field, StringConstraints

from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MODEL
from kicad_skill.domain.placement import FootprintMove, Pivot, PlacementError
```

In `src/kicad_skill/adapters/operations/routing_inputs.py`, replace:

```python
#: The model place-auto's LLM repair runs on.
DEFAULT_LLM_MODEL = "opus"

#: The most one LLM repair may spend, US dollars, unless ``[llm] max_usd`` (55-llm.toml) says otherwise:
#: far above a measured repair (0.33 to 0.61), so it stops a runaway.
DEFAULT_LLM_MAX_USD = 10.0

# A model name reaches the agent's command line as one argument; a leading letter or digit keeps it from being
# read as an option. Names look like opus, claude-opus-5-5 or claude-opus-5-5[1m].
_MODEL = r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]*$"
```

with:

```python
# A model name reaches the agent's command line as one argument; a leading letter or digit keeps it from being
# read as an option. Names look like opus, claude-opus-5-5 or claude-opus-5-5[1m].
_MODEL = r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]*$"
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```python
from kicad_skill.adapters.operations.llm_config import LLM_SECTION, llm_settings
```

with:

```python
from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MODEL, LLM_SECTION, llm_settings
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
from kicad_skill.adapters.operations.routing_inputs import (
    DEFAULT_LLM_MODEL,
    Keep,
```

with:

```text
from kicad_skill.adapters.operations.routing_inputs import (
    Keep,
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    llm_ready,
    repair_with_llm,
)
```

with:

```text
    llm_ready,
    repair_with_llm,
)
from kicad_skill.adapters.operations.llm_runner import AgentSettings
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        llm=LlmRepairRequest(
            roles_file=args.roles,
            model=args.llm_model,
            max_usd=llm.max_usd if args.llm_max_usd is None else args.llm_max_usd,
        )
```

with:

```text
        llm=LlmRepairRequest(
            roles_file=args.roles,
            settings=AgentSettings(
                model=args.llm_model,
                max_usd=llm.max_usd if args.llm_max_usd is None else args.llm_max_usd,
            ),
        )
```

In `CHANGELOG.md`, replace:

```text
  (unconnected, DRC errors, narrowed grounds, copper) with every pad on the same net; `data.llm` reports the run
  (every call the agent made, each writing call with the verdict the command itself journaled, denials, cost, turns,
  before and after, kept or why not). Measured on the pwm SMD board's seed 8: three runs each joined the open
```

with:

```text
  (unconnected, DRC errors, narrowed grounds, copper) with every pad on the same net; `data.llm` reports each
  writing call with the verdict the command itself journaled (`writes`), before and after, kept or why not
  (`refused`), and under `run` how the agent's run went (`calls`, each with its `tool`, `target` and whether it
  `failed`; `denials`, `cost_usd`, `turns`, `timed_out`). Measured on the pwm SMD board's seed 8: three runs
  each joined the open
```

In `skills/kicad-skill/references/pcb-placement.md`, replace:

```text
    when it scores better than the chosen seed by the key above and every pad keeps its net; `data.llm` reports
    whether it ran (`ran`, and `errors_before` when it did not), every call the agent made (`calls`), each writing
    call with its verdict (`writes`), the denied calls (`denials`), `cost_usd`, `turns`, `timed_out`, `before` and
    `after`, whether its board was taken (`kept`), and in `refused` the pads whose net changed when a better board was not taken.
```

with:

```text
    when it scores better than the chosen seed by the key above and every pad keeps its net; `data.llm` reports
    whether it ran (`ran`, and `errors_before` when it did not), each writing call with its verdict (`writes`),
    `before` and `after`, whether its board was taken (`kept`), in `refused` the pads whose net changed when a better
    board was not taken, and under `run` how the agent's run went: every call it made (`calls`, each with its `tool`,
    `target` and whether it `failed`), the denied calls (`denials`), `cost_usd`, `turns` and `timed_out`.
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_llm_runner.py tests/test_llm_repair.py tests/test_llm_config.py tests/test_place_auto.py tests/test_llm_repair_kicad.py tests/test_mcp_server.py -q`
and `.venv/bin/python -m pytest --doctest-modules src/kicad_skill/adapters/operations/llm_runner.py src/kicad_skill/adapters/operations/llm_config.py -q`.
Expected: all pass (measured on this task's code: 47 passed, and the two doctests 2 passed; the whole suite 2292 passed, 36 skipped, the skips all environment ones).

- [ ] **Step 5: Absence check**

Run from the worktree, each must print nothing (`grep -w` matches whole names only, so `AGENT_TIMEOUT` and
`kicad_cli.runner`'s own `DEFAULT_TIMEOUT`, outside the second command's paths, do not match):

```bash
grep -rnw --include='*.py' --include='*.md' --include='*.toml' 'journal_writes\|journal_envelopes\|agent_settings' src tests skills CHANGELOG.md CONFIG.md README.md
grep -rnw --include='*.py' 'DEFAULT_TIMEOUT' src/kicad_skill/adapters/operations tests
grep -rnE --include='*.py' '^DEFAULT_LLM_(MODEL|MAX_USD) =' src | grep -v '/llm_config.py:'
```

Dry-run on this task's code: silent on the finished tree; each old name planted back (`journal_writes`,
`journal_envelopes`, `agent_settings`, `DEFAULT_TIMEOUT` in a scratch `tests/_plant.py`, `DEFAULT_LLM_MODEL = "opus"`
in a scratch `src/kicad_skill/adapters/operations/_plant.py`, `journal_writes` in a scratch `skills/_plant.md`)
printed its line. The attribute renames (`request.model` to `request.settings.model`, `data.calls` to
`data.run.calls`) are pyright's to find: the gate's strict check fails on any one left.

- [ ] **Step 6: Mutation battery**

`<scratchpad>/arms-runner-4.json`, run from the worktree:

```json
{
 "tests": [
  "tests/test_llm_runner.py",
  "tests/test_llm_repair.py",
  "tests/test_llm_repair_kicad.py",
  "tests/test_place_auto.py",
  "tests/test_llm_config.py"
 ],
 "arms": [
  {
   "label": "journal read whole",
   "file": "src/kicad_skill/adapters/operations/llm_runner.py",
   "old": "for line in stream)",
   "new": "for line in stream.read().split(b\"\\n\"))"
  },
  {
   "label": "journal not filtered by command",
   "file": "src/kicad_skill/adapters/operations/llm_runner.py",
   "old": "    return envelope if envelope.command in commands else None\n",
   "new": "    return envelope\n"
  },
  {
   "label": "cut line not replaced",
   "file": "src/kicad_skill/adapters/operations/llm_runner.py",
   "old": "line.decode(\"utf-8\", errors=\"replace\")",
   "new": "line.decode(\"utf-8\")"
  },
  {
   "label": "answer read as any string",
   "file": "src/kicad_skill/adapters/operations/llm_runner.py",
   "old": "    answer: Answer | None = None\n",
   "new": "    answer: str | None = None\n"
  },
  {
   "label": "call outcome dropped",
   "file": "src/kicad_skill/adapters/operations/llm_runner.py",
   "old": "failed=call.failed)",
   "new": "failed=None)"
  },
  {
   "label": "step's commands not passed on",
   "file": "src/kicad_skill/adapters/operations/llm_runner.py",
   "old": "read_journal(workspace.journal, commands=commands)",
   "new": "read_journal(workspace.journal, commands=(\"board area\",))"
  },
  {
   "label": "repair judges no writing command",
   "file": "src/kicad_skill/adapters/operations/llm_repair.py",
   "old": "settings=request.settings, commands=WRITING_COMMANDS",
   "new": "settings=request.settings, commands=()"
  },
  {
   "label": "repair drops the run",
   "file": "src/kicad_skill/adapters/operations/llm_repair.py",
   "old": "before=before, run=run.data",
   "new": "before=before"
  },
  {
   "label": "repair verdict loses its answer",
   "file": "src/kicad_skill/adapters/operations/llm_repair.py",
   "old": "            answer=envelope.answer,\n",
   "new": "            answer=None,\n"
  },
  {
   "label": "repair default settings changed",
   "file": "src/kicad_skill/adapters/operations/llm_repair.py",
   "old": "field(default_factory=AgentSettings)",
   "new": "field(default_factory=lambda: AgentSettings(max_usd=None))"
  },
  {
   "label": "readiness ignores the request's agent",
   "file": "src/kicad_skill/adapters/operations/llm_repair.py",
   "old": "    agent_ready(request.settings)\n",
   "new": "    agent_ready(AgentSettings(agent=(\"x\",)))\n"
  },
  {
   "label": "place-auto ignores the run's cap",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "max_usd=llm.max_usd if args.llm_max_usd is None else args.llm_max_usd,",
   "new": "max_usd=llm.max_usd,"
  },
  {
   "label": "place-auto ignores the run's model",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "                model=args.llm_model,\n",
   "new": "                model=\"opus\",\n"
  }
 ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-runner-4.json --timeout 900 --log-dir <scratchpad>/arms-runner-4-logs`
(900 s as in Task 2, Step 6: `tests/test_llm_repair_kicad.py`'s stand-in agent can sleep 600 s; it needs KiCad, so
run the battery on a host that has it.)
Expected: baseline green first and last, every arm KILLED. Measured on this task's code (a clone of `pcb-krt-placer` at e76b7e2 with these blocks applied): baseline GREEN
first and last, 13 of 13 arms KILLED (`cut line not replaced` as KILLED BY ERROR: the `UnicodeDecodeError` escapes
`read_journal`, which is the failure the arm stands for); `journal read whole` is caught by the memory test alone.

- [ ] **Step 7: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, write the message to a file, then `git add` the files listed
above and `git commit -F <file>`. Subject: `LLM runner: typed calls and answers, the journal filtered as it is read,
one settings field`.

### Task 5: the unrouted placement key, judged without KiCad

Design section 2 ("Unrouted board") and decision D5: an unrouted board is judged where its parts stand, in pure
Python, from the placement lint and the airwires, so the key runs on Linux, Windows and macOS and `board judge-moves`
(Task 6) can rank a move list in a fraction of a second. Lower is better, field by field: `refused` (findings of
`courtyard-outside-board` and `courtyard-overlap`, D5; not counted again among the errors), `lint_errors`,
`lint_warnings` (the `reference-*` label rules left out, info findings not counted), `crossings`, `airwire_mm`
(rounded to 0.01 mm). Ground nets are left out of the crossings and the length through `untangle.ground_nets`, the
one function `Placer.untangle` and the lint's `airwire-crossings` rule already use. Two sums of airwire lengths
that start from the int `0` are fixed on the way: a board without airwires had the int length `0` where the types
say `float`, which the key's report (Task 6's JSON) would print as `0`.

**Files:**
- Create: `src/kicad_skill/domain/pcb/placement_key.py`, `tests/test_pcb_placement_key.py`
- Modify (replacements below): `src/kicad_skill/domain/pcb/ratsnest.py` (`ratsnest`'s length sum),
  `src/kicad_skill/domain/pcb/untangle.py` (`_State.score`'s length sum), `tests/test_pcb_untangle.py` (one test)
- Create (scratch, not committed): `<scratchpad>/arms-key-5.json`

**Interfaces:**
- Consumes: `kicad_skill.domain.pcb.lint.lint_board(board, *, overhang: Collection[str] = (), limits=None,
  roles: Roles | None = None) -> list[Finding]` (`Finding.rule: str`, `Finding.severity: "error" | "warning" |
  "info"`; raises `ValueError` when `overhang` names a part the board lacks); `kicad_skill.domain.pcb.ratsnest.
  ratsnest(board, *, exclude: Collection[str] = ()) -> Ratsnest` (`crossings: int`, `length: float`);
  `kicad_skill.domain.pcb.untangle.ground_nets(board, roles: Roles | None = None) -> frozenset[str]` (the roles'
  grounds and every net named as ground); `BoardGeometry.tracks`, `BoardGeometry.vias`.
- Produces (`kicad_skill.domain.pcb.placement_key`):
  - `REFUSING_RULES: frozenset[str] = frozenset({"courtyard-outside-board", "courtyard-overlap"})`
  - `@dataclass(frozen=True) class PlacementKey`: `refused: int`, `lint_errors: int`, `lint_warnings: int`,
    `crossings: int`, `airwire_mm: float` (already rounded to 0.01 mm); `key() -> tuple[int, int, int, int, float]`
    (the five fields in that order; lower is better)
  - `placement_key(board: BoardGeometry, *, roles: Roles | None = None, overhang: Collection[str] = ()) ->
    PlacementKey`
  - `is_routed(board: BoardGeometry) -> bool`: a track or a via; zones alone (pours, keep-outs) do not count
- Memory and time (self-review item 7): one board, already parsed by the caller; the key holds the lint's findings
  (bounded by the board's parts) and one ratsnest (one airwire per pad of a non-ground net); crossing pairs are
  quadratic in the airwires, as for the lint. Nothing is caller-sized beyond the board itself. Measured on this
  task's code: read, roles and key of the pwm SMD board (44 parts) 0.17 to 0.20 s per run, 5 runs.

**Out of scope** - do NOT touch, though they look related:
- `src/kicad_skill/domain/pcb/lint.py`: its `airwire-crossings` finding is info, so the key never counts it; the
  crossings come from `ratsnest` with the same `ground_nets` exclusion.
- `untangle`'s `_LENGTH_EPSILON` (1e-6): it lets the half-turn search stop on float noise; the key's 0.01 mm
  answers another question (is a move list better for a person), so the two tolerances differ on purpose.
- `src/kicad_skill/adapters/`: Task 6 is the first caller.

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text of a replacement;
- a test's premise assertion (the lint findings a fixture must produce) fails: the lint changed, not the key;
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_pcb_placement_key.py` (new file; real boards through `read_board`, nothing patched):

```python
"""The unrouted placement key on hand-written boards: what each field counts, what it leaves out, how keys compare.

Every board is role_fixtures' 50 x 40 mm rectangle; each part has a 4 x 2 mm courtyard. Each test that relies on
a lint finding asserts the finding first, so a fixture that stops producing it fails as a fixture, not as the key.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from role_fixtures import board, filled, ic, pad, part, track, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.placement_key import PlacementKey, is_routed, placement_key
from kicad_skill.domain.pcb.roles import derive_roles


def _labelled(ref: str, x: float, y: float, *, label_y: float) -> str:
    """A part with one pad on net A at its centre and its reference shown on the silkscreen ``label_y`` mm below."""
    return (
        f'\t(footprint "Lib:X" (layer "F.Cu") (at {x} {y})'
        f' (property "Reference" "{ref}" (at 0 {label_y}) (layer "F.SilkS")'
        " (effects (font (size 1 1) (thickness 0.15))))"
        f' (attr smd) (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) {pad("1", 0, 0, "A")})'
    )


def _crossing(net: str) -> tuple[str, ...]:
    """Net A from (10, 10) to (30, 30) and ``net`` from (10, 30) to (30, 10): the two airwires cross."""
    return (
        part("R1", 10, 10, pad("1", 0, 0, "A")),
        part("R2", 30, 30, pad("1", 0, 0, "A")),
        part("R3", 10, 30, pad("1", 0, 0, net)),
        part("R4", 30, 10, pad("1", 0, 0, net)),
    )


def _wire(end_x: float) -> tuple[str, ...]:
    """Net A along y = 20 from x = 10 to ``end_x``."""
    return part("R1", 10, 20, pad("1", 0, 0, "A")), part("R2", end_x, 20, pad("1", 0, 0, "A"))


def test_a_part_off_the_board_and_an_overlap_are_refused_and_not_counted_again_among_the_errors() -> None:
    geo = read_board(board(part("R1", 49, 20), part("R2", 20, 30), part("R3", 23, 30), ic("U1", 30, 10)))
    roles = derive_roles(geo)
    found = sorted(f.rule for f in lint_board(geo, roles=roles) if f.severity == "error")
    assert found == ["courtyard-outside-board", "courtyard-overlap", "decoupling-missing"]
    key = placement_key(geo, roles=roles)
    assert (key.refused, key.lint_errors) == (2, 1)


def test_the_role_rules_count_only_when_roles_are_given() -> None:
    geo = read_board(board(ic("U1", 30, 10)))
    assert placement_key(geo).lint_errors == 0
    assert placement_key(geo, roles=derive_roles(geo)).lint_errors == 1


def test_a_part_named_as_overhanging_is_not_refused() -> None:
    geo = read_board(board(part("R1", 49, 20)))
    assert (placement_key(geo).refused, placement_key(geo, overhang={"R1"}).refused) == (1, 0)


def test_the_label_warnings_are_left_out_and_every_other_warning_counts() -> None:
    geo = read_board(
        board(
            _labelled("R1", 25, 20, label_y=0),
            _labelled("R2", 25, 10, label_y=30),
            part("R3", 2.5, 30, pad("1", -1, 0, "B")),
        )
    )
    warned = sorted(f.rule for f in lint_board(geo) if f.severity == "warning")
    assert warned == ["pad-edge-distance", "reference-outside-board", "reference-over-pad"]
    assert placement_key(geo).lint_warnings == 1


def test_crossing_signal_nets_count_one_crossing_both_lengths_and_no_warning() -> None:
    geo = read_board(board(*_crossing("SIG")))
    assert [(f.rule, f.severity) for f in lint_board(geo)] == [("airwire-crossings", "info")]
    key = placement_key(geo)
    assert (key.crossings, key.airwire_mm, key.lint_warnings) == (1, 56.57, 0)


@pytest.mark.parametrize("ground", ["GND", "/power/AGND", "VSS"])
def test_a_net_named_as_ground_is_left_out_of_the_crossings_and_the_length(ground: str) -> None:
    key = placement_key(read_board(board(*_crossing(ground))))
    assert (key.crossings, key.airwire_mm) == (0, 28.28)


def test_a_net_the_roles_name_as_ground_is_left_out_though_its_name_says_nothing() -> None:
    geo = read_board(board(*_crossing("SIG")))
    roles = replace(derive_roles(geo), grounds=frozenset({"SIG"}))
    key = placement_key(geo, roles=roles)
    assert (key.crossings, key.airwire_mm) == (0, 28.28)


def test_lengths_less_than_0_005_mm_apart_compare_equal_and_0_02_mm_apart_do_not() -> None:
    keys = {end: placement_key(read_board(board(*_wire(end)))).key() for end in (30.0, 30.001, 30.004, 30.02)}
    assert keys[30.0] == keys[30.001] == keys[30.004]
    assert keys[30.02] > keys[30.0]


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        (PlacementKey(0, 9, 9, 9, 999.0), PlacementKey(1, 0, 0, 0, 0.0)),
        (PlacementKey(0, 0, 9, 9, 999.0), PlacementKey(0, 1, 0, 0, 0.0)),
        (PlacementKey(0, 0, 0, 9, 999.0), PlacementKey(0, 0, 1, 0, 0.0)),
        (PlacementKey(0, 0, 0, 0, 999.0), PlacementKey(0, 0, 0, 1, 0.0)),
        (PlacementKey(0, 0, 0, 0, 1.0), PlacementKey(0, 0, 0, 0, 1.01)),
    ],
)
def test_each_field_of_the_key_outweighs_every_field_after_it(better: PlacementKey, worse: PlacementKey) -> None:
    assert better.key() < worse.key()


@pytest.mark.parametrize(
    ("item", "routed"),
    [
        (part("R1", 10, 10, pad("1", 0, 0, "A")), False),
        (track("A", (10, 10), (20, 10)), True),
        (via(20, 20, "A"), True),
        (filled("F.Cu", (0, 0, 50, 40)), False),
    ],
    ids=["part", "track", "via", "pour"],
)
def test_a_board_is_routed_when_it_holds_a_track_or_a_via_and_a_pour_alone_does_not_count(
    item: str, routed: bool
) -> None:
    assert is_routed(read_board(board(item))) is routed
```

In `tests/test_pcb_untangle.py`, replace:

```text
    assert (after.crossings, round(after.length, 6)) == (result.crossings_after, result.length_after)
```

with:

```text
    assert (after.crossings, round(after.length, 6)) == (result.crossings_after, result.length_after)


def test_a_board_without_airwires_reports_its_length_as_the_float_zero() -> None:
    result = Placer(board(part("R1", 10, 10))).untangle()
    assert repr((result.length_before, result.length_after)) == "(0.0, 0.0)"
```

- [ ] **Step 2: Run the tests to see them fail**

- `.venv/bin/python -m pytest tests/test_pcb_placement_key.py -q`: collection error `ModuleNotFoundError: No module
  named 'kicad_skill.domain.pcb.placement_key'`
- `.venv/bin/python -m pytest tests/test_pcb_untangle.py -q`: `1 failed, 15 passed`, the new test failing on its
  assertion (`'(0, 0)' == '(0.0, 0.0)'`)

The assertion-level RED of the key itself is the battery of Step 5.

- [ ] **Step 3: Implement**

`src/kicad_skill/domain/pcb/placement_key.py` (new file):

```python
"""How good an unrouted placement is, without KiCad: the key ``board judge-moves`` ranks a move list by.

A board with no track and no via (:func:`is_routed`) cannot be judged by routing it, so its parts are judged where
they stand, from the placement lint (:func:`~kicad_skill.domain.pcb.lint.lint_board`) and the airwires
(:func:`~kicad_skill.domain.pcb.ratsnest.ratsnest`). Lower is better, field by field in this order:

1. ``refused``: findings of the two rules no board can be built past, a courtyard off the board and two courtyards
   on one spot (:data:`REFUSING_RULES`); they are not counted again among the errors;
2. ``lint_errors``, then ``lint_warnings``: every other error and warning of the lint, the ``reference-*`` label
   rules left out, because a part's label is placed again once its move is kept and would otherwise count against
   the move; info findings are not counted;
3. ``crossings``: pairs of airwires of different nets that cross;
4. ``airwire_mm``: the airwires' total length, to 0.01 mm.

Ground nets are left out of the crossings and the length, as ``Placer.untangle`` leaves them
(:func:`~kicad_skill.domain.pcb.untangle.ground_nets`): they reach a pour, not a track. Pours, tracks and vias are
not read; a pour on an unrouted board neither helps nor hurts its key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint import lint_board
from kicad_skill.domain.pcb.ratsnest import ratsnest
from kicad_skill.domain.pcb.untangle import ground_nets

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["REFUSING_RULES", "PlacementKey", "is_routed", "placement_key"]

#: The lint rules whose findings make a placement one no board can be built from.
REFUSING_RULES = frozenset({"courtyard-outside-board", "courtyard-overlap"})

#: The prefix of the lint rules about where a reference label sits; a kept move has its labels placed again.
_LABEL_RULES = "reference-"


@dataclass(frozen=True)
class PlacementKey:
    """How an unrouted placement stands; :meth:`key` compares two of them.

    Attributes:
        refused: findings of :data:`REFUSING_RULES`.
        lint_errors: the lint's other errors, label rules left out.
        lint_warnings: the lint's warnings, label rules left out.
        crossings: pairs of airwires of different nets that cross, ground nets left out.
        airwire_mm: the airwires' total length in mm, ground nets left out, rounded to 0.01 mm.
    """

    refused: int
    lint_errors: int
    lint_warnings: int
    crossings: int
    airwire_mm: float

    def key(self) -> tuple[int, int, int, int, float]:
        """Lower is better: refused, then errors, then warnings, then crossings, then airwire length.

        Example:
            >>> PlacementKey(0, 0, 1, 0, 0.0).key() > PlacementKey(0, 0, 0, 9, 99.0).key()
            True
        """
        return (self.refused, self.lint_errors, self.lint_warnings, self.crossings, self.airwire_mm)


def is_routed(board: BoardGeometry) -> bool:
    """Whether ``board`` holds a track or a via; a pour alone does not make a board routed."""
    return bool(board.tracks or board.vias)


def placement_key(board: BoardGeometry, *, roles: Roles | None = None, overhang: Collection[str] = ()) -> PlacementKey:
    """The placement key of ``board``.

    Args:
        board: the board as :func:`~kicad_skill.domain.pcb.geometry.read_board` reads it.
        roles: the parts' roles: with them the lint's role rules count too, as ``board problems`` counts them.
        overhang: parts meant to stick out past the edge, exempt from ``courtyard-outside-board``.

    Raises:
        ValueError: ``overhang`` names a part the board does not have.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 29 10) (property "Reference" "R1" (at 0 0) (layer "F.Fab"))
        ...     (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd"))))''')
        >>> placement_key(board), placement_key(board, overhang={"R1"}).key()
        (PlacementKey(refused=1, lint_errors=0, lint_warnings=0, crossings=0, airwire_mm=0.0), (0, 0, 0, 0, 0.0))
    """
    findings = [f for f in lint_board(board, overhang=overhang, roles=roles) if not f.rule.startswith(_LABEL_RULES)]
    nest = ratsnest(board, exclude=ground_nets(board, roles))
    # Rounded so float noise never counts as better: the same airwires summed in another order, or a part moved
    # there and back, differ in the last bits. 0.01 mm is far below any length a placement choice turns on.
    return PlacementKey(
        refused=sum(f.rule in REFUSING_RULES for f in findings),
        lint_errors=sum(f.severity == "error" and f.rule not in REFUSING_RULES for f in findings),
        lint_warnings=sum(f.severity == "warning" for f in findings),
        crossings=nest.crossings,
        airwire_mm=round(nest.length, 2),
    )
```

In `src/kicad_skill/domain/pcb/ratsnest.py`, replace:

```text
    return Ratsnest(tuple(wires), count_crossings(wires), sum(w.length for w in wires))
```

with:

```text
    # Summed from 0.0, so a board with no airwire has the float length its type promises, not the int 0.
    return Ratsnest(tuple(wires), count_crossings(wires), sum((w.length for w in wires), 0.0))
```

In `src/kicad_skill/domain/pcb/untangle.py`, replace:

```text
        return _Score(len(pairs), sum(w.length for w in wires), wires, pairs)
```

with:

```text
        return _Score(len(pairs), sum((w.length for w in wires), 0.0), wires, pairs)
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_pcb_placement_key.py tests/test_pcb_untangle.py src/kicad_skill/domain/pcb/placement_key.py src/kicad_skill/domain/pcb/ratsnest.py -q`
Expected: `39 passed` (measured on this task's code: 19 key tests, 16 untangle tests, the module's two doctests
and ratsnest's two).

- [ ] **Step 5: Mutation battery**

`<scratchpad>/arms-key-5.json`, run from the worktree:

```json
{
 "tests": [
  "tests/test_pcb_placement_key.py",
  "tests/test_pcb_untangle.py",
  "src/kicad_skill/domain/pcb/placement_key.py",
  "src/kicad_skill/domain/pcb/ratsnest.py"
 ],
 "arms": [
  {
   "label": "refused counted again among errors",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "f.severity == \"error\" and f.rule not in REFUSING_RULES",
   "new": "f.severity == \"error\""
  },
  {
   "label": "label rules kept",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": " if not f.rule.startswith(_LABEL_RULES)]",
   "new": "]"
  },
  {
   "label": "info counted as a warning",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "lint_warnings=sum(f.severity == \"warning\"",
   "new": "lint_warnings=sum(f.severity != \"error\""
  },
  {
   "label": "grounds not left out",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "exclude=ground_nets(board, roles)",
   "new": "exclude=()"
  },
  {
   "label": "the roles' grounds ignored",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "exclude=ground_nets(board, roles)",
   "new": "exclude=ground_nets(board, None)"
  },
  {
   "label": "roles not passed to the lint",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "lint_board(board, overhang=overhang, roles=roles)",
   "new": "lint_board(board, overhang=overhang)"
  },
  {
   "label": "overhang not passed to the lint",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "lint_board(board, overhang=overhang, roles=roles)",
   "new": "lint_board(board, roles=roles)"
  },
  {
   "label": "length not rounded",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "airwire_mm=round(nest.length, 2)",
   "new": "airwire_mm=nest.length"
  },
  {
   "label": "refused ranked below errors",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "return (self.refused, self.lint_errors,",
   "new": "return (self.lint_errors, self.refused,"
  },
  {
   "label": "warnings ranked above errors",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "self.lint_errors, self.lint_warnings,",
   "new": "self.lint_warnings, self.lint_errors,"
  },
  {
   "label": "length ranked above crossings",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "self.crossings, self.airwire_mm)",
   "new": "self.airwire_mm, self.crossings)"
  },
  {
   "label": "crossings not counted",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "crossings=nest.crossings",
   "new": "crossings=0"
  },
  {
   "label": "only the overlap refuses",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "REFUSING_RULES = frozenset({\"courtyard-outside-board\", \"courtyard-overlap\"})",
   "new": "REFUSING_RULES = frozenset({\"courtyard-overlap\"})"
  },
  {
   "label": "a via does not make a board routed",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "return bool(board.tracks or board.vias)",
   "new": "return bool(board.tracks)"
  },
  {
   "label": "a pour makes a board routed",
   "file": "src/kicad_skill/domain/pcb/placement_key.py",
   "old": "return bool(board.tracks or board.vias)",
   "new": "return bool(board.tracks or board.vias or board.zones)"
  },
  {
   "label": "an empty ratsnest has the int length 0",
   "file": "src/kicad_skill/domain/pcb/ratsnest.py",
   "old": "sum((w.length for w in wires), 0.0)",
   "new": "sum(w.length for w in wires)"
  },
  {
   "label": "untangle's empty length the int 0",
   "file": "src/kicad_skill/domain/pcb/untangle.py",
   "old": "sum((w.length for w in wires), 0.0)",
   "new": "sum(w.length for w in wires)"
  }
 ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-key-5.json --timeout 900 --log-dir <scratchpad>/arms-key-5-logs`
Expected: baseline green first and last, every arm KILLED. Measured on this task's code (a clone of `pcb-krt-placer`
at ddfeb48 with these blocks applied): baseline GREEN first and last, 17 of 17 arms KILLED, each on an assertion
(`an empty ratsnest has the int length 0` by the module's doctest, which prints `airwire_mm=0.0`).

- [ ] **Step 6: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, write the message to a file in its own command, then
`git add src/kicad_skill/domain/pcb/placement_key.py src/kicad_skill/domain/pcb/ratsnest.py
src/kicad_skill/domain/pcb/untangle.py tests/test_pcb_placement_key.py tests/test_pcb_untangle.py` and
`git commit -F <file>`. Subject: `Placement key: an unrouted board judged without KiCad`.

### Task 6: `board judge-moves`, the placement review's judging command

Design section 2 ("The agent's judging command"): `board judge-moves COPY --moves FILE [--roles FILE]` judges a move
list on the copy the review stages for its agent and writes the copy only when the result is better. The agent never
names the real board, so the copy's git state is never a reason to refuse (the write is forced; a KiCad lock still
refuses). CLI only: it is the agent's command, so it gets no MCP tool. Every run is journaled by `run_operation`,
as every command is, which is how Task 8 reads the agent's kept calls.

What this task decides (the questions the design leaves open):

- **Routed or not**: a copy holding any track or any via is routed (`is_routed`, Task 5). Zones alone, pours or
  keep-outs, do not make it routed: a placed board with pours and no copper is judged by the placement key.
- **`before` on an unrouted copy with pours**: the placement key of the copy as read. The key reads parts, pads,
  labels and the outline, never zones, so a pour neither helps nor hurts it; the written copy keeps its pours as
  they were.
- **Roles**: derived from each side (`derive_roles(board, given=<roles file>)`), the copy before the moves and the
  copy after them, as `board problems` derives them for the board it reads. Which supply pin a cap serves follows
  the parts' positions, so judging the moved copy with the old roles misses a cap that now sits too far from the
  pin it serves at its new spot (the test with C1 shows a move that would read as better). It also makes one
  call's key before equal to the key after of the call that last wrote the copy, which Task 8's cumulative keys
  rely on. The decoupling caps that go along with a moved part are taken from the roles before.
- **Misfits**: the key after the moves is computed and reported, but not compared: a moved part that does not fit
  refuses the moves (answer no, nothing written) whatever the key says, as `board apply-moves` refuses it.
- **An equal key** is not better: answer no, nothing written.
- **`keep`**: never read. A routed copy goes to `apply_board_moves` with `keep=better` whatever the request held,
  so only a better copy is ever written.
- **The moves file**: read through `moves_file` (`board_moves.py`), so its size cap (1 MiB, checked by `stat`
  before the file is read) and `MovesInput`'s limits (1 to 256 moves, shift and turn ranges, unknown keys refused)
  are the ones `apply-moves` has; an empty list is refused there.
- **Answers and exit codes**: yes (0) when the copy was written; no (1) when a moved part does not fit, the result
  is not better, or a KiCad lock refused (then `data` is `RefusedData`, as for `apply-moves`, routed or not, and
  the lock is checked before anything is judged); an error (2) when the copy, the moves file or the roles file is
  missing or malformed, a move names a part the copy lacks or cannot move, or a routed copy cannot be routed or
  checked.
- **Labels**: an unrouted copy is written as the moves leave it; reference labels are not placed again (that needs
  the KiCadRoutingTools build). The key leaves the label rules out, so judging is not affected; whoever writes the
  proposal's judged board (Tasks 8 and 9) decides whether to place them. A routed copy's labels are placed by
  `apply_board_moves` as before.

**Files:**
- Create: `src/kicad_skill/adapters/operations/board_judge.py`, `tests/test_board_judge.py`,
  `tests/test_board_judge_kicad.py`
- Modify (replacements below): `src/kicad_skill/adapters/cli/commands/routing.py` (import, the command after
  `apply-moves`), `tests/test_krt_route_e2e.py` (import, one test)
- Create (scratch, not committed): `<scratchpad>/arms-judge-6.json`

**Interfaces:**
- Consumes: Task 5's `is_routed(board) -> bool`, `placement_key(board, *, roles=None, overhang=()) ->
  PlacementKey`, `PlacementKey.key()`; `board_moves.apply_board_moves(board, request: MovesRequest, *, settings:
  KrtSettings, force: bool = False) -> Outcome` (data `MovesData`, or `RefusedData` when the guard refuses),
  `MovesRequest(moves, order: OrderRequest, keep: Keep = Keep.BETTER)` (frozen dataclass; `order.given` holds the
  roles file's roles), `moves_file(path, *, roles: str | None, keep: Keep) -> MovesInput`,
  `moves_request(args: MovesInput) -> MovesRequest`; `domain.pcb.moves.apply_moves(text, moves, *, caps) ->
  AppliedMoves(text, moved, misfits)`, `decoupling_of(roles)`; `domain.pcb.roles.derive_roles(board, *,
  given=None)`; `guarded_write.check_write(target, *, force)`, `guarded_write(target, data, *, force)` (raises
  `WriteRefusedError`).
- Produces (`kicad_skill.adapters.operations.board_judge`):
  - `class PlacementKeyData(BaseModel, frozen=True)`: `refused: int`, `lint_errors: int`, `lint_warnings: int`,
    `crossings: int`, `airwire_mm: float`, `key: list[float]` (the five in compared order);
    `PlacementKeyData.of(key: PlacementKey) -> PlacementKeyData`
  - `class JudgeData(BaseModel, frozen=True)`: `board: str`, `routed: bool`, `moved: list[str]`,
    `misfits: list[str]`, `before: PlacementKeyData | None`, `after: PlacementKeyData | None` (both `None` for a
    routed copy), `moves: MovesData | None` (a routed copy's `apply-moves` data; `None` for an unrouted one),
    `kept: bool`, `write: WriteData | None = None` (an unrouted copy's write), `seconds: float`
  - `judge_board_moves(board: str | Path, request: MovesRequest, *, settings: KrtSettings) -> Outcome`, command
    `board judge-moves`; `data` is `JudgeData`, or `RefusedData` when a KiCad lock refused
  - CLI: `kicad-skill board judge-moves COPY --moves FILE [--roles FILE] [--json | --json-bare]`; no MCP tool
- Memory and time (self-review item 7): the moves file is capped before it is read (1 MiB, 256 moves); the judge
  holds the copy's text twice (before and after the moves), two parsed boards and two keys, nothing per move beyond
  the moved references. An unrouted judge costs two board reads, two role derivations and two keys (measured on
  this task's code, Task 5: 0.17 to 0.20 s for one read, roles and key of the pwm SMD board); a routed one costs
  what `apply-moves` costs.

**Out of scope** - do NOT touch, though they look related:
- `src/kicad_skill/adapters/operations/board_moves.py`: `apply_board_moves` keeps its own guard check, keep rule
  and key; judge-moves only calls it with `force=True` and `keep=better`.
- `src/kicad_skill/adapters/mcp_server/server.py`: no MCP tool, the command is the agent's.
- The rules page, SKILL.md, README and CHANGELOG: Task 11 documents the review's commands together.
- The agent's fence and brief (`llm_runner`, the review step): Task 8 allows `board judge-moves` there.

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text of a replacement;
- `tests/test_board_judge_kicad.py` or the KRT test is skipped on a host that has kicad-cli and cargo (the routed
  branch would then go unproven);
- the KRT test's premise fails (`data.moves.before.unconnected > 0`): the e2e fixture changed, not the judge;
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_board_judge.py` (new file; no KiCad, real boards, the moves file read as the CLI reads it):

```python
"""``board judge-moves`` on an unrouted copy: judged by the placement key, written only when better, no KiCad needed.

Boards are role_fixtures' 50 x 40 mm rectangle with 4 x 2 mm courtyards; a move list goes through the same
``moves_file`` and ``moves_request`` the CLI reads it with. The routed branch, which needs kicad-cli, is in
``test_board_judge_kicad.py``; a KiCad lock refuses either branch before anything is routed, so both are here.
"""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from role_fixtures import board, cap, ic, pad, part, track

from kicad_skill.adapters.cli.output import JOURNAL_VARIABLE
from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesRequest, moves_file, moves_request
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.results import RefusedData
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

#: Net A from R1 (10, 10) to R2 (30, 30) crosses net SIG from R3 (10, 30) to R4 (30, 10).
CROSSED = (
    part("R1", 10, 10, pad("1", 0, 0, "A")),
    part("R2", 30, 30, pad("1", 0, 0, "A")),
    part("R3", 10, 30, pad("1", 0, 0, "SIG")),
    part("R4", 30, 10, pad("1", 0, 0, "SIG")),
)
#: R2 to (20, 10): net A then runs along y = 10 and no longer crosses SIG.
UNCROSS = [{"reference": "R2", "shift": [-10, -20]}]


def _copy(tmp_path: Path, *items: str) -> Path:
    path = tmp_path / "copy.kicad_pcb"
    path.write_text(board(*items), encoding="utf-8")
    return path


def _request(tmp_path: Path, moves: object, *, roles: Path | None = None) -> MovesRequest:
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps(moves), encoding="utf-8")
    return moves_request(moves_file(listed, roles=str(roles) if roles else None, keep=Keep.BETTER))


def _judge(copy: Path, request: MovesRequest) -> tuple[Outcome, JudgeData]:
    outcome = judge_board_moves(copy, request, settings=KrtSettings(cache_dir=str(copy.parent / "krt")))
    assert isinstance(outcome.data, JudgeData), outcome.data
    return outcome, outcome.data


def _at(copy: Path, reference: str) -> tuple[float, float]:
    position = read_board(copy.read_text(encoding="utf-8")).footprint(reference).position
    return position.x, position.y


def test_moves_that_uncross_two_nets_are_judged_better_and_written(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    outcome, data = _judge(copy, _request(tmp_path, UNCROSS))
    assert (outcome.answer.value, data.routed, data.kept, data.moved, data.misfits) == ("yes", False, True, ["R2"], [])
    assert data.before is not None
    assert data.after is not None
    assert (data.before.crossings, data.before.airwire_mm) == (1, 56.57)
    assert (data.after.crossings, data.after.airwire_mm) == (0, 38.28)
    assert data.after.key == [0, 0, 0, 0, 38.28]
    assert data.write is not None
    assert data.moves is None
    assert _at(copy, "R2") == (20.0, 10.0)


def test_a_key_equal_to_the_one_before_is_not_better_and_nothing_is_written(tmp_path: Path) -> None:
    """A board whose only net is ground: grounds are left out of the airwires, so moving a part changes no field."""
    copy = _copy(tmp_path, part("R1", 10, 10, pad("1", 0, 0, "GND")), part("R2", 30, 30, pad("1", 0, 0, "GND")))
    before = copy.read_bytes()
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "R2", "shift": [0, -5]}]))
    assert data.before is not None
    assert data.after is not None
    assert data.after.key == data.before.key == [0, 0, 0, 0, 0.0]
    assert (outcome.answer.value, data.kept, data.write) == ("no", False, None)
    assert copy.read_bytes() == before


def test_a_move_leaving_a_part_on_another_is_refused_though_the_key_got_better(tmp_path: Path) -> None:
    """R3 overlaps R2 before and after its half-millimetre move, which shortens net A's airwire from 17 to 16.5 mm."""
    copy = _copy(
        tmp_path, part("R2", 20, 20), part("R3", 23, 20, pad("1", 0, 0, "A")), part("R4", 40, 20, pad("1", 0, 0, "A"))
    )
    before = copy.read_bytes()
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "R3", "shift": [0.5, 0]}]))
    assert data.before is not None
    assert data.after is not None
    assert data.after.key < data.before.key, "the fixture's premise: the key alone would keep the move"
    assert (outcome.answer.value, data.misfits, data.kept) == ("no", ["R3"], False)
    assert copy.read_bytes() == before


def test_the_copy_after_the_moves_is_judged_with_the_roles_it_shows_as_board_problems_would(tmp_path: Path) -> None:
    """C1 serves U1 5.6 mm away (a warning); moved next to U2 it serves U2 6.5 mm away: still one warning, longer wires.

    Judged with the roles of the board before, C1 would still serve U1, now 30 mm away, past the 10 mm at which the
    distance rule leaves a capacitor alone: the warning would vanish and the move would read as better.
    """
    copy = _copy(tmp_path, ic("U1", 10, 20), ic("U2", 35, 20), cap("C1", 16, 23, "100n"))
    before = copy.read_bytes()
    outcome, data = _judge(copy, _request(tmp_path, [{"reference": "C1", "shift": [25, 0]}]))
    assert data.before is not None
    assert data.after is not None
    assert (data.before.lint_warnings, data.after.lint_warnings) == (1, 1)
    assert (outcome.answer.value, data.kept) == ("no", False)
    assert copy.read_bytes() == before


def test_a_second_call_starts_from_the_key_the_first_one_wrote(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    _, first = _judge(copy, _request(tmp_path, UNCROSS))
    _, second = _judge(copy, _request(tmp_path, [{"reference": "R4", "shift": [0, 5]}]))
    assert first.kept
    assert second.before == first.after


def test_a_moved_parts_decoupling_cap_goes_along(tmp_path: Path) -> None:
    copy = _copy(tmp_path, ic("U1", 25, 20), cap("C1", 25, 23, "100n"))
    _, data = _judge(copy, _request(tmp_path, [{"reference": "U1", "shift": [0, -8]}]))
    assert data.moved == ["U1", "C1"]


def test_the_roles_file_reaches_the_key(tmp_path: Path) -> None:
    """R1 sticks out past the right edge; the roles file names it as overhanging on purpose."""
    roles = tmp_path / "roles.toml"
    roles.write_text('overhang = ["R1"]\n', encoding="utf-8")
    copy = _copy(tmp_path, part("R1", 49, 20), *CROSSED[1:])
    moves = [{"reference": "R2", "shift": [0, -5]}]
    _, plain = _judge(copy, _request(tmp_path, moves))
    _, given = _judge(copy, _request(tmp_path, moves, roles=roles))
    assert plain.before is not None
    assert given.before is not None
    assert (plain.before.refused, given.before.refused) == (1, 0)


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_a_copy_with_uncommitted_changes_is_written_without_asking_for_force(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "--", copy.name], ["commit", "-q", "-m", "init"]):
        assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=tmp_path).returncode == 0
    copy.write_text(copy.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    outcome, data = _judge(copy, _request(tmp_path, UNCROSS))
    assert (outcome.answer.value, data.kept) == ("yes", True)
    assert _at(copy, "R2") == (20.0, 10.0)


@pytest.mark.parametrize("routed", [False, True], ids=["unrouted", "routed"])
def test_a_kicad_lock_on_the_copy_refuses_before_any_judging_routed_or_not(tmp_path: Path, routed: bool) -> None:
    """The move makes net A longer, so only a refusal made before judging answers with the refused write."""
    copy = _copy(tmp_path, *CROSSED, *((track("A", (10, 10), (30, 30)),) if routed else ()))
    (tmp_path / "~copy.kicad_pcb.lck").write_text('{"hostname":"lab","username":"ann"}', encoding="utf-8")
    before = copy.read_bytes()
    worse = _request(tmp_path, [{"reference": "R2", "shift": [10, 5]}])
    outcome = judge_board_moves(copy, worse, settings=KrtSettings(cache_dir=str(tmp_path)))
    assert isinstance(outcome.data, RefusedData), outcome.data
    assert (outcome.command, outcome.answer.value, outcome.data.write.verdict.value) == (
        "board judge-moves",
        "no",
        "refuse_locked",
    )
    assert copy.read_bytes() == before


def test_a_move_naming_a_part_the_copy_lacks_is_refused_as_input(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    with pytest.raises(ValueError, match="R9") as refused:
        _judge(copy, _request(tmp_path, [{"reference": "R9", "shift": [1, 0]}]))
    assert type(refused.value) is InputError, "the CLI names the refusal InputError, as for any bad input"


def _cli(tmp_path: Path, copy: Path, moves: object, *extra: str) -> int:
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps(moves), encoding="utf-8")
    env = {JOURNAL_VARIABLE: str(tmp_path / "journal.jsonl")}
    args = ["board", "judge-moves", str(copy), "--moves", str(listed), "--json", *extra]
    return CliRunner().invoke(cli, args, obj=build_testing, env=env).exit_code


def test_the_cli_exits_0_when_written_1_when_not_and_2_when_it_cannot_judge(tmp_path: Path) -> None:
    copy = _copy(tmp_path, *CROSSED)
    assert _cli(tmp_path, copy, UNCROSS) == 0
    assert _cli(tmp_path, copy, [{"reference": "R2", "shift": [10, 20]}]) == 1
    assert _cli(tmp_path, copy, []) == 2
    assert _cli(tmp_path, tmp_path / "missing.kicad_pcb", UNCROSS) == 2
    lines = [json.loads(line) for line in (tmp_path / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(line["command"], line["answer"]) for line in lines] == [
        ("board judge-moves", "yes"),
        ("board judge-moves", "no"),
        ("board judge-moves", None),
        ("board judge-moves", None),
    ]


def test_the_cli_reads_the_roles_file_it_is_given(tmp_path: Path) -> None:
    roles = tmp_path / "roles.toml"
    roles.write_text('overhang = ["R1"]\n', encoding="utf-8")
    copy = _copy(tmp_path, part("R1", 49, 20), *CROSSED[1:])
    listed = tmp_path / "moves.json"
    listed.write_text(json.dumps([{"reference": "R2", "shift": [0, -5]}]), encoding="utf-8")
    args = ["board", "judge-moves", str(copy), "--moves", str(listed), "--roles", str(roles), "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert json.loads(result.stdout)["before"]["refused"] == 0


def test_the_cli_refuses_a_moves_file_over_its_size_cap_before_reading_the_copy(tmp_path: Path) -> None:
    listed = tmp_path / "moves.json"
    listed.write_text("[" + " " * (1 << 20) + "]", encoding="utf-8")
    args = ["board", "judge-moves", str(tmp_path / "missing.kicad_pcb"), "--moves", str(listed), "--json-bare"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2
    assert "is larger than 1048576 bytes" in json.loads(result.stdout)["message"]
```

`tests/test_board_judge_kicad.py` (new file; kicad-cli and the stand-in router, POSIX only as
`tests/test_board_moves_grounds.py` is):

```python
"""``board judge-moves`` on a routed copy: handed to ``board apply-moves``, its result nested, never the git guard.

The router is the stand-in (``fake_krt_route.py``, one dangling segment per net it is asked to route), so the moved
part's net stays open and the routed result is worse than the board before; kicad-cli judges both sides.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from krt_fixtures import fake_build
from role_fixtures import board, pad, part, track

from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
    pytest.mark.skipif(shutil.which("git") is None, reason="git missing"),
]


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo).returncode == 0


def test_a_routed_copy_is_judged_as_apply_moves_judges_it_and_kept_only_when_better(tmp_path: Path) -> None:
    """R1 and R2 joined by one track on net A; R2 moved 5 mm down is routed again by the stand-in, which leaves A open.

    The copy sits in a repository with uncommitted changes, which ``board apply-moves`` refuses without ``force``,
    and the request asks to keep any result, which judge-moves never does.
    """
    copy = tmp_path / "copy.kicad_pcb"
    copy.write_text(
        board(
            part("R1", 10, 10, pad("1", 1, 0, "A")),
            part("R2", 30, 10, pad("1", -1, 0, "A")),
            track("A", (11, 10), (29, 10)),
        ),
        encoding="utf-8",
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "--", copy.name)
    _git(tmp_path, "commit", "-q", "-m", "init")
    copy.write_text(copy.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    before = copy.read_bytes()
    request = MovesRequest(moves=(PartMove("R2", shift=(0, 5)),), order=OrderRequest(), keep=Keep.ALWAYS)
    outcome = judge_board_moves(copy, request, settings=fake_build(tmp_path / "cache"))
    data = outcome.data
    assert isinstance(data, JudgeData), data
    assert isinstance(data.moves, MovesData)
    assert data.moves.before.unconnected == 0, "the fixture's premise: the board before is fully connected"
    assert data.moves.after is not None, "the moved part was routed again"
    assert data.moves.after.key() > data.moves.before.key()
    assert (data.routed, data.before, data.after, data.moved, data.misfits) == (True, None, None, ["R2"], [])
    assert (outcome.command, outcome.answer.value) == ("board judge-moves", "no")
    assert (data.kept, data.moves.kept) == (False, False)
    assert copy.read_bytes() == before
```

In `tests/test_krt_route_e2e.py`, replace:

```python
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
```

with:

```python
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
```

In `tests/test_krt_route_e2e.py`, replace:

```text
    assert (answer, data.kept, data.moved) == ("yes", True, ["R1"])
    assert data.write is not None


```

with:

```text
    assert (answer, data.kept, data.moved) == ("yes", True, ["R1"])
    assert data.write is not None


def test_judge_moves_routes_a_routed_copy_again_and_keeps_the_repair(krt: KrtSettings, tmp_path: Path) -> None:
    """The repair above through ``board judge-moves``: a routed copy goes to apply-moves, its result nested."""
    board = _pour_board(tmp_path / "judge" / "judge.kicad_pcb", ring=False)
    _ordered(board, krt)
    board.write_text(move_footprint(board.read_text(encoding="utf-8"), "R1", rotate=180).text, encoding="utf-8")
    request = MovesRequest(moves=(PartMove("R1", rotate=180),), order=OrderRequest())
    outcome = judge_board_moves(board, request, settings=krt)
    data = outcome.data
    assert isinstance(data, JudgeData), data
    assert data.moves is not None
    assert data.moves.after is not None
    assert data.moves.before.unconnected > 0
    assert (data.moves.after.unconnected, data.moves.after.drc_errors) == (0, 0)
    assert (outcome.answer.value, data.routed, data.kept, data.moved) == ("yes", True, True, ["R1"])


```

- [ ] **Step 2: Run the tests to see them fail**

Run each file on its own (a collection error stops the others):

- `.venv/bin/python -m pytest tests/test_board_judge.py -q`, `tests/test_board_judge_kicad.py` and
  `tests/test_krt_route_e2e.py`: collection error `ModuleNotFoundError: No module named
  'kicad_skill.adapters.operations.board_judge'` (the whole e2e module fails to collect until Step 3)

The assertion-level RED is the battery of Step 5.

- [ ] **Step 3: Implement**

`src/kicad_skill/adapters/operations/board_judge.py` (new file):

```python
"""Judge a list of part moves on the review agent's copy of a board, and keep the copy only when it got better.

``board judge-moves COPY --moves FILE`` is the judging command of the placement review: the agent works on a copy
staged in its own folder, never on the user's board, so the copy's git state is no reason to refuse a write
(``force``); a KiCad lock on it still refuses. What "better" means depends on the copy:

* **unrouted** (no track and no via; pours alone do not make a board routed, see
  :func:`~kicad_skill.domain.pcb.placement_key.is_routed`): the moves are applied
  (:func:`~kicad_skill.domain.pcb.moves.apply_moves`, decoupling caps along) and the copy is compared before and
  after by the placement key (:func:`~kicad_skill.domain.pcb.placement_key.placement_key`), without KiCad. Each
  side is judged with the roles derived from it, as ``board problems`` derives them for the board it reads: which
  supply pin a cap serves follows the parts' positions, and a key judged with the old roles would miss a cap that
  now sits too far from the pin it serves at its new spot. So a call's key before is the key after of the call that
  wrote the copy last. A moved part that does not fit refuses the moves whatever the key says, as
  ``board apply-moves`` refuses it; the key after them is still reported. A key equal to the one before is not
  better. The copy is written as the moves leave it: pours stay as they were, and reference labels are not placed
  again (the key leaves the label rules out);
* **routed**: the request goes to :func:`~kicad_skill.adapters.operations.board_moves.apply_board_moves`, which
  routes the moved parts again and judges by the routed key; its result is nested under ``moves``.

Only a better copy is written, whatever the request's ``keep`` says.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.inputs import InputError, existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, write_data
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import apply_moves, decoupling_of
from kicad_skill.domain.pcb.placement_key import PlacementKey, is_routed, placement_key
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.placement import PlacementError

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["JudgeData", "PlacementKeyData", "judge_board_moves"]

_COMMAND = "board judge-moves"


class PlacementKeyData(BaseModel, frozen=True):
    """An unrouted board's placement key, as reported.

    Attributes:
        refused: courtyards off the board or on one spot.
        lint_errors: the placement lint's other errors, the label rules left out.
        lint_warnings: its warnings, the label rules left out.
        crossings: pairs of airwires of different nets that cross, ground nets left out.
        airwire_mm: the airwires' total length, mm, ground nets left out, to 0.01 mm.
        key: the five fields in the order they are compared; lower is better.
    """

    refused: int
    lint_errors: int
    lint_warnings: int
    crossings: int
    airwire_mm: float
    key: list[float]

    @classmethod
    def of(cls, key: PlacementKey) -> PlacementKeyData:
        """``key`` as reported."""
        return cls(
            refused=key.refused,
            lint_errors=key.lint_errors,
            lint_warnings=key.lint_warnings,
            crossings=key.crossings,
            airwire_mm=key.airwire_mm,
            key=list(key.key()),
        )


class JudgeData(BaseModel, frozen=True):
    """What a judged move list did to the copy.

    Attributes:
        board: the copy judged.
        routed: whether the copy held a track or a via, so it was judged routed.
        moved: every part moved, caps included, in the order the moves named them.
        misfits: moved parts that no longer fit.
        before: the unrouted copy's placement key as it was; ``None`` for a routed copy.
        after: its placement key after the moves; ``None`` for a routed copy.
        moves: a routed copy's ``board apply-moves`` result; ``None`` for an unrouted one.
        kept: whether the copy was written.
        write: the unrouted copy's write, when one happened (a routed one's is under ``moves``).
        seconds: wall time.
    """

    board: str
    routed: bool
    moved: list[str]
    misfits: list[str]
    before: PlacementKeyData | None
    after: PlacementKeyData | None
    moves: MovesData | None
    kept: bool
    write: WriteData | None = None
    seconds: float


def judge_board_moves(board: str | Path, request: MovesRequest, *, settings: KrtSettings) -> Outcome:
    """Apply ``request.moves`` to the copy ``board`` and write it only when the result is better.

    The answer is ``yes`` when the copy was written, ``no`` when a moved part does not fit, the result was not
    better (an equal key included), or a KiCad lock refused the write. A refused write's data is
    :class:`~kicad_skill.adapters.operations.results.RefusedData`, as for ``board apply-moves``.

    Raises:
        InputError: ``board`` is missing, or a move names a part the copy lacks or cannot move.
        ValueError: the roles name a part the copy does not have.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a routed copy could
            not be routed or checked (see :func:`~kicad_skill.adapters.operations.board_moves.apply_board_moves`).
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    text = read_text(pcb)
    geo = read_board(text)
    if is_routed(geo):
        return _judge_routed(pcb, replace(request, keep=Keep.BETTER), settings=settings, started=started)
    return _judge_unrouted(pcb, text, geo, request, started=started)


def _judge_routed(pcb: Path, request: MovesRequest, *, settings: KrtSettings, started: float) -> Outcome:
    outcome = apply_board_moves(pcb, request, settings=settings, force=True)
    moves = outcome.data
    if not isinstance(moves, MovesData):
        return Outcome(command=_COMMAND, answer=outcome.answer, data=moves)
    data = JudgeData(
        board=str(pcb),
        routed=True,
        moved=moves.moved,
        misfits=moves.misfits,
        before=None,
        after=None,
        moves=moves,
        kept=moves.kept,
        seconds=_since(started),
    )
    return Outcome(command=_COMMAND, answer=outcome.answer, data=data)


def _judge_unrouted(pcb: Path, text: str, geo: BoardGeometry, request: MovesRequest, *, started: float) -> Outcome:
    decision = check_write(pcb, force=True)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    given = request.order.given
    roles = derive_roles(geo, given=given)
    try:
        applied = apply_moves(text, request.moves, caps=decoupling_of(roles))
    except PlacementError as error:
        raise InputError(str(error)) from error
    moved = read_board(applied.text)
    before = placement_key(geo, roles=roles)
    after = placement_key(moved, roles=derive_roles(moved, given=given))
    data = JudgeData(
        board=str(pcb),
        routed=False,
        moved=list(applied.moved),
        misfits=list(applied.misfits),
        before=PlacementKeyData.of(before),
        after=PlacementKeyData.of(after),
        moves=None,
        kept=False,
        seconds=0.0,
    )
    if applied.misfits or after.key() >= before.key():
        return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": _since(started)}))
    try:
        done = guarded_write(pcb, applied.text.encode("utf-8"), force=True)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    update = {"kept": True, "write": write_data(done.decision, done.summary), "seconds": _since(started)}
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data.model_copy(update=update))


def _since(started: float) -> float:
    return round(time.monotonic() - started, 1)
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```python
from kicad_skill.adapters.operations.board_draw import draw_board_routes, routes_file
```

with:

```python
from kicad_skill.adapters.operations.board_draw import draw_board_routes, routes_file
from kicad_skill.adapters.operations.board_judge import judge_board_moves
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    run_operation("board apply-moves", output_mode(json_out=json_out, json_bare=json_bare), action)
```

with:

```text
    run_operation("board apply-moves", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("judge-moves", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("copy")
@option(
    "--moves",
    "moves_path",
    required=True,
    metavar="FILE",
    help='A JSON list of moves: [{"reference": "R1", "rotate": 180, "shift": [0, -4], "caps_along": true}, ...].',
)
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming grounds, heat parts, blocks.")
@output_options
def cli_board_judge_moves(
    *, copy: str, moves_path: str, roles_file: str | None, json_out: bool, json_bare: bool
) -> None:
    """Judge a list of part moves on COPY, a review's copy of a board, and write the copy only when it got better.

    The placement review's judging command. An unrouted COPY (no track, no via) is judged by its placement key:
    refused parts (off the board, on another part), lint errors, lint warnings, airwire crossings, airwire length,
    ground nets left out; a routed COPY as board apply-moves judges it, the moved parts routed again. A move leaving
    a part that no longer fits is refused. COPY's git state is never checked; a KiCad lock still refuses the write.
    The answer is yes when COPY was written.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "judge-moves", "notes.txt", "--moves", "moves.json", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        request = moves_request(moves_file(moves_path, roles=roles_file, keep=Keep.BETTER))
        return judge_board_moves(copy, request, settings=settings_from_config(section))

    run_operation("board judge-moves", output_mode(json_out=json_out, json_bare=json_bare), action)
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_board_judge.py tests/test_board_judge_kicad.py -q -rs`
Expected: `15 passed`, nothing skipped on a host with kicad-cli (measured on this task's code: 15 passed in 3.2 s).
Run: `.venv/bin/python -m pytest tests/test_cli_docstring_examples.py -q -k judge`
Expected: `2 passed`.
Run: `.venv/bin/python -m pytest tests/test_krt_route_e2e.py -q -rs -k judge_moves --durations=2`
Expected: `1 passed` (measured on this task's code: 37.5 s, of which 30.4 s the fixture's KiCadRoutingTools build
and 6.9 s the test itself, the routed copy routed by the real router and written).

- [ ] **Step 5: Mutation battery**

`<scratchpad>/arms-judge-6.json`, run from the worktree. The two arms on the routed answer name the KRT test as
their own test: only a real router repairs a routed copy, and the spec's shared tests stay fast:

```json
{
 "tests": [
  "tests/test_board_judge.py",
  "tests/test_board_judge_kicad.py",
  "src/kicad_skill/adapters/operations/board_judge.py"
 ],
 "arms": [
  {
   "label": "a routed copy judged as unrouted",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "    if is_routed(geo):\n",
   "new": "    if False:\n"
  },
  {
   "label": "a routed copy kept on any result",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "replace(request, keep=Keep.BETTER)",
   "new": "request"
  },
  {
   "label": "a routed copy guarded by git",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "apply_board_moves(pcb, request, settings=settings, force=True)",
   "new": "apply_board_moves(pcb, request, settings=settings)"
  },
  {
   "label": "a routed refusal answered yes",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "return Outcome(command=_COMMAND, answer=outcome.answer, data=moves)",
   "new": "return Outcome(command=_COMMAND, answer=Answer.YES, data=moves)"
  },
  {
   "label": "a routed answer always no",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "return Outcome(command=_COMMAND, answer=outcome.answer, data=data)",
   "new": "return Outcome(command=_COMMAND, answer=Answer.NO, data=data)",
   "tests": [
    "tests/test_krt_route_e2e.py::test_judge_moves_routes_a_routed_copy_again_and_keeps_the_repair"
   ]
  },
  {
   "label": "a routed copy never reported kept",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "kept=moves.kept,",
   "new": "kept=False,",
   "tests": [
    "tests/test_krt_route_e2e.py::test_judge_moves_routes_a_routed_copy_again_and_keeps_the_repair"
   ]
  },
  {
   "label": "an unrouted copy checked against git first",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "decision = check_write(pcb, force=True)",
   "new": "decision = check_write(pcb)"
  },
  {
   "label": "an unrouted copy written through the git guard",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "guarded_write(pcb, applied.text.encode(\"utf-8\"), force=True)",
   "new": "guarded_write(pcb, applied.text.encode(\"utf-8\"))"
  },
  {
   "label": "a lock found only at the write",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "    if not decision.allowed:\n",
   "new": "    if False:\n"
  },
  {
   "label": "an equal key written",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "after.key() >= before.key()",
   "new": "after.key() > before.key()"
  },
  {
   "label": "a misfit ignored",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "if applied.misfits or after.key()",
   "new": "if after.key()"
  },
  {
   "label": "the copy after judged with the roles before",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "after = placement_key(moved, roles=derive_roles(moved, given=given))",
   "new": "after = placement_key(moved, roles=roles)"
  },
  {
   "label": "the roles file ignored",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "    given = request.order.given\n",
   "new": "    given = None\n"
  },
  {
   "label": "caps left behind",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "caps=decoupling_of(roles)",
   "new": "caps={}"
  },
  {
   "label": "the board as read written back",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "guarded_write(pcb, applied.text.encode(\"utf-8\")",
   "new": "guarded_write(pcb, text.encode(\"utf-8\")"
  },
  {
   "label": "before reported as after",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "before=PlacementKeyData.of(before),",
   "new": "before=PlacementKeyData.of(after),"
  },
  {
   "label": "the compared key not reported",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "key=list(key.key()),",
   "new": "key=[],"
  },
  {
   "label": "an unknown part not an input error",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "        raise InputError(str(error)) from error\n    moved = read_board",
   "new": "        raise\n    moved = read_board"
  },
  {
   "label": "the CLI journals under another name",
   "file": "src/kicad_skill/adapters/cli/commands/routing.py",
   "old": "run_operation(\"board judge-moves\"",
   "new": "run_operation(\"board apply-moves\""
  },
  {
   "label": "the CLI drops the roles file",
   "file": "src/kicad_skill/adapters/cli/commands/routing.py",
   "old": "request = moves_request(moves_file(moves_path, roles=roles_file, keep=Keep.BETTER))\n        return judge_board_moves",
   "new": "request = moves_request(moves_file(moves_path, roles=None, keep=Keep.BETTER))\n        return judge_board_moves"
  }
 ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-judge-6.json --timeout 900 --log-dir <scratchpad>/arms-judge-6-logs`
(the KRT arms build KiCadRoutingTools once each, so run it on a host with kicad-cli and cargo).
Expected: baseline green first and last, every arm KILLED. Measured on this task's code (a clone of `pcb-krt-placer` with Task 5 and these blocks
applied): baseline GREEN first and last, 20 of 20 arms KILLED. In that run the arm `an unknown part not an input
error` was killed by an error (`pytest.raises(InputError)` met the `PlacementError`); the test now catches
`ValueError` and asserts the type, and that arm re-run alone against the test as shown above is KILLED on the
assertion.

- [ ] **Step 6: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, write the message to a file in its own command, then
`git add src/kicad_skill/adapters/operations/board_judge.py src/kicad_skill/adapters/cli/commands/routing.py
tests/test_board_judge.py tests/test_board_judge_kicad.py tests/test_krt_route_e2e.py` and `git commit -F <file>`.
Subject: `board judge-moves: the placement review's judge, written only when better`.

### Task 7: the proposal folder a review leaves beside the board

Design section 1 ("A proposal, never a write") and section 4: a review never writes the design; it leaves a folder
beside the board that the user reads, trims and applies (Task 9). This task builds that folder, its writer and its
reader, in `adapters/operations/proposal.py`, and lets the window drawer leave its centre cross out of a whole-board
picture. Nothing calls the folder code yet: Task 8 writes it, Task 9 reads it.

What this task decides (the questions the design leaves open):

- **The folder**: `<stem>.review-<YYYYmmdd-HHMMSS>/` beside the board, named for the time the review started.
  `proposal_folder` creates it at once (empty), so a review that cannot have one is refused before its agent runs
  and two reviews of one board never share one: the second to start in the same second is refused (`InputError`,
  "exists already"), the next second is free. A board folder that cannot be written is an `InputError` too.
- **What it holds**: `changes.json` (the change list: one entry per kept `judge-moves` call, in order, each
  `{"moves": [...]}` in the shape `judge-moves` reads, so moves that interact stay grouped as the agent judged
  them); the judged board under the board's own file name (what `apply-review` writes when the list is untouched);
  `before.png` and `after.png` (the whole board as given and as judged); `report.json`.
- **`report.json`**: `kind` ("placement"), `board` (the file name), `inputs` (each input file's name and
  sha256 as the review read it), `routed`, `before`, `after`, `cumulative` (the key after each call; the last is
  `after`), `stale_outlines` (Task 8, D8), `changes_sha256` (the sha256 of `changes.json` as written, so a list the
  user trimmed since reads as trimmed), `run` (`AgentRunData`), `model`, `created` (an aware time, written ISO).
  The keys are one union field each (`PlacementKeyData | MoveScore`) and a validator refuses a report whose keys
  are not all of the kind `routed` says: a placement key and a routed key never compare.
- **Written last**: `write_proposal` writes `changes.json`, the judged board, both renders, then `report.json`. A
  folder without a report is never a proposal: a render that fails leaves no report, and `read_proposal` refuses
  it. A report whose `changes_sha256` is not the digest of the list it is written with is refused before anything
  is written.
- **The renders** use `render_window` (`kicad_cli/render.py`, the drawer `board area --render` uses), so they need
  kicad-cli and resvg; each board is staged with the board's project files beside it, and the window is the outline's
  box (else every courtyard's) with a 2 mm margin. A board with neither outline nor part is a `RenderError`.
- **No centre cross on a whole board**: `render_window` draws a magenta cross at the window's centre, which marks
  the place a `board area` window asks about; on a whole board it marks nothing and covers a part. `crop_svg` and
  `render_window` gain `mark_centre: bool = True`; the proposal passes `mark_centre=False`, and `board area` keeps
  the default, so its pictures do not change. The proposal's drawer seam is a protocol (`BoardRender`) that takes the
  keyword, so a stand-in cannot drop it. The area render test's PNG decoder moves to `tests/png_pixels.py`, so the
  proposal's KiCad test reads its renders' pixels the same way.
- **Reading untrusted files**: the user edits `changes.json` (that is how a change is rejected) and anyone may edit
  the rest, so `read_proposal` reads both JSON files as untrusted input: a regular file only (a named pipe is never
  opened: opening one blocks), never more than its cap read (`changes.json` 4 MiB, `report.json` 16 MiB), 1 to 256
  moves per call, at most 32 calls, the board name with no separator, colon or control character, unknown keys
  refused; every problem one `InputError` naming `field: reason` (Task 6's `validated`).
- **Caps** (self-review item 7): `MAX_MOVES_PER_CALL = 256`, as many as one `judge-moves` call takes (a test pins it
  to `MovesInput`); `MAX_CHANGE_CALLS = 32`, a list a person reads call by call and that, on a routed board, is
  routed again call by call; `MAX_CHANGES_BYTES = 4 MiB`, room for the largest list `encode_changes` writes (32
  calls of 256 moves with 256-character references, about 3.4 MB, pinned by a test); `MAX_REPORT_BYTES = 16 MiB`,
  far above any run's report (its bulk is one entry per agent tool call) and far below a file grown by hand.
- **Changed inputs**: `changed_inputs(proposal, board_dir)` names every input whose sha256 differs, that is missing,
  or that is not a regular file; an input outside the board's folder is named by its absolute path. Files are
  hashed a piece at a time (`file_sha256`), never held whole.

**Files:**
- Create: `src/kicad_skill/adapters/operations/proposal.py`, `tests/test_proposal.py`, `tests/test_proposal_kicad.py`,
  `tests/png_pixels.py`
- Modify (replacements below): `src/kicad_skill/domain/pcb/render.py` and
  `src/kicad_skill/adapters/kicad_cli/render.py` (`mark_centre`), `tests/test_pcb_render.py` (one test),
  `tests/test_board_area_render_kicad.py` (its PNG decoder moved to `png_pixels`, its assertions unchanged)
- Create (scratch, not committed): `<scratchpad>/arms-proposal-7.json`

**Interfaces:**
- Consumes: Task 6's `PlacementKeyData`; `board_score.MoveScore`; `board_moves.validated(model, data, *, source)`
  (`field: reason` refusals); `inputs.InputError`; `llm_runner.AgentRunData`; `routing.stage_board(pcb, folder,
  text) -> Path`; `routing_inputs.PartMoveInput`; `kicad_cli.render.render_window(board, box, out, *, pixels=800)`;
  `domain.pcb.geometry.read_board`; `domain.pcb.polygon.Box`, `Point`; `domain.pcb.render.RenderError`.
- Produces: `domain.pcb.render.crop_svg(svg, box, *, pixels, mark_centre: bool = True)` and
  `kicad_cli.render.render_window(board, box, out, *, pixels=800, mark_centre: bool = True)`; `mark_centre=False`
  leaves the centre cross out. In `kicad_skill.adapters.operations.proposal`:
  - `class BoardRender(Protocol)`: `__call__(board, box, out, /, *, mark_centre: bool) -> Path`, the drawer seam
  - `PROPOSAL_CHANGES = "changes.json"`, `PROPOSAL_REPORT = "report.json"`, `RENDER_BEFORE = "before.png"`,
    `RENDER_AFTER = "after.png"`, `MAX_CHANGE_CALLS = 32`, `MAX_MOVES_PER_CALL = 256`, `MAX_CHANGES_BYTES = 4 << 20`,
    `MAX_REPORT_BYTES = 16 << 20`
  - `class ChangeCall(BaseModel, frozen=True, extra="forbid")`: `moves: tuple[PartMoveInput, ...]` (1 to 256)
  - `class InputFile(BaseModel, frozen=True, extra="forbid")`: `name: str`, `sha256: str` (64 lower-case hex)
  - `class ProposalReport(BaseModel, frozen=True, extra="forbid")`: `kind: Literal["placement"] = "placement"`,
    `board: str`, `inputs: tuple[InputFile, ...]` (1 to 8), `routed: bool`, `before`, `after:
    PlacementKeyData | MoveScore`, `cumulative: tuple[PlacementKeyData | MoveScore, ...]` (1 to 32),
    `stale_outlines: tuple[str, ...] = ()`, `changes_sha256: str`, `run: AgentRunData`, `model: str`,
    `created: AwareDatetime`
  - `@dataclass(frozen=True) class Proposal`: `folder`, `report`, `changes: tuple[ChangeCall, ...]`,
    `changes_sha256` (as it is now); `.board -> Path` (the judged board), `.trimmed -> bool`
  - `@dataclass(frozen=True) class ReviewedBoard`: `path: Path`, `before: str`, `judged: str`
  - `proposal_folder(board: Path, now: datetime) -> Path` (creates it; `InputError` when it exists or cannot be made)
  - `encode_changes(changes) -> bytes`, `changes_digest(changes) -> str`
  - `write_proposal(folder, *, report, changes, board: ReviewedBoard, render: BoardRender = render_window) ->
    Proposal` (draws both renders with `mark_centre=False`)
  - `read_proposal(folder: str | Path) -> Proposal` (`InputError` on every problem)
  - `changed_inputs(proposal, board_dir: Path) -> list[str]`, `file_sha256(path) -> str`,
    `input_name(path, board_dir) -> str`
- Memory and time (self-review item 7): reading holds at most the cap plus one byte of each JSON file, proven flat
  at 64 MiB and 640 MiB files (peak under 20 MiB); hashing holds 1 MiB at a time, proven flat at 8 MiB and 80 MiB
  (peak under 4 MiB). Writing holds the change list (at most 3.4 MB encoded) and the two board texts; the two
  renders are one kicad-cli export each (measured: 0.40 s for both on the four-resistor ring board).

**Out of scope** - do NOT touch, though they look related:
- `board area` (`board_area.py`): its window renders keep the centre cross through the default; it is not edited.
- `board apply-review` (Task 9) and the review itself (Task 8): nothing calls this module yet.
- The rules page, SKILL.md, README and CHANGELOG: Task 11.

**STOP conditions** - stop and report rather than improvise, if:
- `tests/test_proposal_kicad.py` is skipped on a host that has kicad-cli and the stock footprints;
- either memory test's peak grows with the file size;
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_proposal.py` (new file; no KiCad: a stand-in drawer is passed at `write_proposal`'s `render` seam):

```python
"""The proposal folder: claimed before a review runs, written with its report last, read back as untrusted input.

Boards are role_fixtures' text; the renders go through a stand-in drawer passed in at ``write_proposal``'s ``render``
seam, which records what it was asked to draw. The real drawer, which needs kicad-cli, is in
``test_proposal_kicad.py``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import tracemalloc
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad, part

from kicad_skill.adapters.operations.board_judge import PlacementKeyData
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_runner import AgentCallData, AgentRunData
from kicad_skill.adapters.operations.proposal import (
    MAX_CHANGE_CALLS,
    MAX_CHANGES_BYTES,
    MAX_MOVES_PER_CALL,
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    RENDER_AFTER,
    RENDER_BEFORE,
    ChangeCall,
    InputFile,
    Proposal,
    ProposalReport,
    ReviewedBoard,
    changed_inputs,
    changes_digest,
    encode_changes,
    file_sha256,
    input_name,
    proposal_folder,
    read_proposal,
    write_proposal,
)
from kicad_skill.adapters.operations.routing_inputs import MovesInput, PartMoveInput
from kicad_skill.domain.pcb.placement_key import PlacementKey
from kicad_skill.domain.pcb.render import RenderError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from pathlib import Path

NOW = datetime(2026, 12, 8, 11, 22, 33, tzinfo=timezone(timedelta(hours=1)))
BEFORE = board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 30, 30, pad("1", 0, 0, "A")))
JUDGED = board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 20, 10, pad("1", 0, 0, "A")))
CALLS = (
    ChangeCall(moves=(PartMoveInput(reference="R2", shift=(-10.0, -20.0)),)),
    ChangeCall(moves=(PartMoveInput(reference="R1", rotate=90.0), PartMoveInput(reference="R2", caps_along=False))),
)
RUN = AgentRunData(
    finished=True,
    timed_out=False,
    returncode=0,
    cost_usd=0.5,
    turns=3,
    calls=[AgentCallData(tool="Bash", target="kicad-skill board judge-moves p.kicad_pcb", failed=False)],
    denials=["Bash: rm p.kicad_pcb"],
    result="done",
    log="",
)


def _key(crossings: int, length: float) -> PlacementKeyData:
    return PlacementKeyData.of(PlacementKey(0, 0, 0, crossings, length))


def _report(changes: Sequence[ChangeCall] = CALLS, **update: object) -> ProposalReport:
    fields: dict[str, object] = {
        "board": "p.kicad_pcb",
        "inputs": (InputFile(name="p.kicad_pcb", sha256="0" * 64),),
        "routed": False,
        "before": _key(1, 40.0),
        "after": _key(0, 10.0),
        "cumulative": (_key(0, 20.0), _key(0, 10.0)),
        "changes_sha256": changes_digest(changes),
        "run": RUN,
        "model": "opus",
        "created": NOW,
    }
    return ProposalReport.model_validate({**fields, **update})


class _Drawer:
    """A stand-in for ``render_window``: records each board it is asked to draw and writes a few bytes."""

    def __init__(self, *, fail: bool = False) -> None:
        self.drawn: list[tuple[str, list[str], tuple[float, float, float, float]]] = []
        self.marks: list[bool] = []
        self.fail = fail

    def __call__(self, staged: Path, box: tuple[float, float, float, float], out: Path, *, mark_centre: bool) -> Path:
        if self.fail:
            raise RuntimeError("the drawer failed")
        siblings = sorted(p.name for p in staged.parent.iterdir())
        self.drawn.append((staged.read_text(encoding="utf-8"), siblings, box))
        self.marks.append(mark_centre)
        out.write_bytes(b"PNG")
        return out


def _written(tmp_path: Path, drawer: _Drawer | None = None) -> Proposal:
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(BEFORE, encoding="utf-8")
    (tmp_path / "p.kicad_pro").write_text("{}", encoding="utf-8")
    folder = proposal_folder(pcb, NOW)
    reviewed = ReviewedBoard(path=pcb, before=BEFORE, judged=JUDGED)
    return write_proposal(folder, report=_report(), changes=CALLS, board=reviewed, render=drawer or _Drawer())


def test_the_folder_is_created_beside_the_board_named_for_its_stem_and_the_time(tmp_path: Path) -> None:
    folder = proposal_folder(tmp_path / "p.kicad_pcb", NOW)
    assert folder == tmp_path / "p.review-20261208-112233"
    assert folder.is_dir()
    assert list(folder.iterdir()) == []


def test_a_second_review_started_in_the_same_second_is_refused_and_the_next_second_is_not(tmp_path: Path) -> None:
    proposal_folder(tmp_path / "p.kicad_pcb", NOW)
    with pytest.raises(InputError, match="exists already"):
        proposal_folder(tmp_path / "p.kicad_pcb", NOW + timedelta(microseconds=999))
    assert proposal_folder(tmp_path / "p.kicad_pcb", NOW + timedelta(seconds=1)).is_dir()


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="a mode-0500 folder stops only non-root POSIX")
def test_a_board_in_a_folder_that_cannot_be_written_has_no_proposal_folder(tmp_path: Path) -> None:
    shut = tmp_path / "shut"
    shut.mkdir()
    shut.chmod(0o500)
    try:
        with pytest.raises(InputError, match="cannot create the proposal folder"):
            proposal_folder(shut / "p.kicad_pcb", NOW)
    finally:
        shut.chmod(0o700)


def test_a_written_proposal_reads_back_as_written_with_the_judged_board_and_both_renders(tmp_path: Path) -> None:
    drawer = _Drawer()
    written = _written(tmp_path, drawer)
    folder = written.folder
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [PROPOSAL_CHANGES, PROPOSAL_REPORT, "p.kicad_pcb", RENDER_BEFORE, RENDER_AFTER]
    )
    assert (folder / "p.kicad_pcb").read_bytes() == JUDGED.encode("utf-8")
    read = read_proposal(folder)
    assert read == written
    assert (read.report, read.changes, read.trimmed) == (_report(), CALLS, False)
    assert read.board == folder / "p.kicad_pcb"
    assert [(text, siblings) for text, siblings, _ in drawer.drawn] == [
        (BEFORE, ["p.kicad_pcb", "p.kicad_pro"]),
        (JUDGED, ["p.kicad_pcb", "p.kicad_pro"]),
    ]
    assert {box for _, _, box in drawer.drawn} == {(-2.0, -2.0, 52.0, 42.0)}, "the outline and a 2 mm margin"
    assert drawer.marks == [False, False], "a whole board has no one place for the centre cross to mark"


def test_a_board_without_an_outline_is_drawn_around_its_courtyards_and_one_with_neither_is_refused(
    tmp_path: Path,
) -> None:
    def bare(*items: str) -> str:
        return "(kicad_pcb (version 20260206)\n" + "\n".join(items) + "\n)\n"

    pcb = tmp_path / "p.kicad_pcb"
    drawer = _Drawer()
    parts = bare(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 20, 30, pad("1", 0, 0, "A")))
    write_proposal(
        proposal_folder(pcb, NOW),
        report=_report(),
        changes=CALLS,
        board=ReviewedBoard(pcb, parts, parts),
        render=drawer,
    )
    assert {box for _, _, box in drawer.drawn} == {(6.0, 7.0, 24.0, 33.0)}, "R1 and R2's courtyards, 2 mm around"
    folder = proposal_folder(pcb, NOW + timedelta(seconds=1))
    with pytest.raises(RenderError, match="no outline and no part"):
        write_proposal(folder, report=_report(), changes=CALLS, board=ReviewedBoard(pcb, bare(), bare()), render=drawer)
    assert not (folder / PROPOSAL_REPORT).exists()


def test_the_change_list_is_written_as_the_report_records_it(tmp_path: Path) -> None:
    written = _written(tmp_path)
    raw = (written.folder / PROPOSAL_CHANGES).read_bytes()
    assert raw == encode_changes(CALLS)
    turned = {"reference": "R1", "shift": [0.0, 0.0], "rotate": 90.0, "caps_along": True}
    assert json.loads(raw)[1]["moves"][0] == turned
    report = json.loads((written.folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    assert report["changes_sha256"] == changes_digest(CALLS)
    assert report["created"] == "2026-12-08T11:22:33+01:00"
    assert report["run"]["denials"] == ["Bash: rm p.kicad_pcb"]


def test_a_report_naming_another_change_list_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    pcb = tmp_path / "p.kicad_pcb"
    folder = proposal_folder(pcb, NOW)
    report = _report(changes=CALLS[:1])
    with pytest.raises(ValueError, match="changes_sha256"):
        write_proposal(folder, report=report, changes=CALLS, board=ReviewedBoard(pcb, BEFORE, JUDGED), render=_Drawer())
    assert list(folder.iterdir()) == []


def test_a_render_that_fails_leaves_no_report_so_the_folder_never_reads_as_a_proposal(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="drawer failed"):
        _written(tmp_path, _Drawer(fail=True))
    folder = tmp_path / "p.review-20261208-112233"
    assert not (folder / PROPOSAL_REPORT).exists()
    with pytest.raises(InputError, match=re.escape("report.json is missing")):
        read_proposal(folder)


def test_a_change_list_the_user_trimmed_reads_as_trimmed(tmp_path: Path) -> None:
    folder = _written(tmp_path).folder
    (folder / PROPOSAL_CHANGES).write_bytes(encode_changes(CALLS[1:]))
    read = read_proposal(folder)
    assert (read.changes, read.trimmed) == (CALLS[1:], True)
    (folder / PROPOSAL_CHANGES).write_bytes(encode_changes([]))
    assert read_proposal(folder).changes == ()


def _replace(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


def _edit_report(folder: Path, **update: object) -> None:
    report = json.loads((folder / PROPOSAL_REPORT).read_text(encoding="utf-8"))
    _replace(folder, PROPOSAL_REPORT, json.dumps({**report, **update}))


def _move(reference: str = "R1") -> dict[str, object]:
    return {"reference": reference, "shift": [1, 0]}


#: Each damage done to a written proposal, and the words its refusal must carry.
DAMAGES: list[tuple[Callable[[Path], object], str]] = [
    (lambda f: (f / PROPOSAL_REPORT).unlink(), "report.json is missing"),
    (lambda f: _replace(f, PROPOSAL_REPORT, "{"), "report.json is not JSON"),
    (lambda f: _edit_report(f, board="../p.kicad_pcb"), "board: String should match pattern"),
    (lambda f: _edit_report(f, board="p.kicad_pcb:x.kicad_pcb"), "board: String should match pattern"),
    (lambda f: _edit_report(f, routed=True), "every key must be a MoveScore"),
    (lambda f: _edit_report(f, inputs=[{"name": "p.kicad_pcb", "sha256": "x"}]), "inputs.0.sha256"),
    (lambda f: _edit_report(f, extra=1), "extra: Extra inputs are not permitted"),
    (lambda f: (f / PROPOSAL_CHANGES).unlink(), "changes.json is missing"),
    (lambda f: _replace(f, PROPOSAL_CHANGES, "[{"), "changes.json is not JSON"),
    (lambda f: _replace(f, PROPOSAL_CHANGES, '[{"moves": []}]'), "calls.0.moves: Tuple should have at least 1"),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps([{"moves": [{**_move(), "jump": 1}]}])),
        "calls.0.moves.0.jump: Extra inputs are not permitted",
    ),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps([{"moves": [_move()] * (MAX_MOVES_PER_CALL + 1)}])),
        f"calls.0.moves: Tuple should have at most {MAX_MOVES_PER_CALL} items",
    ),
    (
        lambda f: _replace(f, PROPOSAL_CHANGES, json.dumps([{"moves": [_move()]}] * (MAX_CHANGE_CALLS + 1))),
        f"calls: Tuple should have at most {MAX_CHANGE_CALLS} items",
    ),
    (lambda f: (f / "p.kicad_pcb").unlink(), "holds no judged board p.kicad_pcb"),
]


@pytest.mark.parametrize(("damage", "message"), DAMAGES)
def test_a_damaged_proposal_is_refused_naming_what_is_wrong(
    tmp_path: Path, damage: Callable[[Path], object], message: str
) -> None:
    folder = _written(tmp_path).folder
    damage(folder)
    with pytest.raises(InputError, match=re.escape(message)):
        read_proposal(folder)


def test_a_folder_that_is_not_there_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="is not a folder"):
        read_proposal(tmp_path / "p.review-20261208-112233")


def _oversized(path: Path, size: int) -> None:
    """A file of ``size`` bytes that takes no disk: a hole."""
    with path.open("wb") as stream:
        stream.truncate(size)


@pytest.mark.parametrize("name", [PROPOSAL_CHANGES, PROPOSAL_REPORT])
def test_a_file_over_its_cap_is_refused_after_reading_no_more_than_the_cap_whatever_its_size(
    tmp_path: Path, name: str
) -> None:
    folder = _written(tmp_path).folder
    peaks: list[int] = []
    for size in (64 << 20, 640 << 20):
        _oversized(folder / name, size)
        tracemalloc.start()
        try:
            with pytest.raises(InputError, match=f"{name} is larger than"):
                read_proposal(folder)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    assert peaks[1] < peaks[0] * 1.1 + (1 << 20), peaks
    assert peaks[1] < 20 << 20, "never more than the cap is read"


def test_the_longest_list_a_review_writes_reads_back_under_the_cap(tmp_path: Path) -> None:
    longest = "R" * 256
    move = PartMoveInput(reference=longest, shift=(-1000.0, -1000.0), rotate=-360.0, caps_along=False)
    calls = [ChangeCall(moves=(move,) * MAX_MOVES_PER_CALL)] * MAX_CHANGE_CALLS
    encoded = encode_changes(calls)
    assert len(encoded) <= MAX_CHANGES_BYTES
    folder = _written(tmp_path).folder
    (folder / PROPOSAL_CHANGES).write_bytes(encoded)
    assert read_proposal(folder).changes == tuple(calls)


def test_a_call_holds_as_many_moves_as_one_judge_moves_call_takes() -> None:
    limits = [getattr(meta, "max_length", None) for meta in MovesInput.model_fields["moves"].metadata]
    assert MAX_MOVES_PER_CALL in limits


def test_an_input_is_named_relative_to_the_board_folder_when_it_lies_there_else_absolute(tmp_path: Path) -> None:
    folder = tmp_path / "board"
    assert input_name(folder / "sub" / "roles.toml", folder) == "sub/roles.toml"
    assert input_name(tmp_path / "roles.toml", folder) == str(tmp_path / "roles.toml")


def test_the_inputs_that_changed_since_the_review_are_named(tmp_path: Path) -> None:
    folder = tmp_path / "board"
    folder.mkdir()
    for name, text in (("p.kicad_pcb", BEFORE), ("p.kicad_pro", "{}"), ("gone.kicad_dru", "x")):
        (folder / name).write_text(text, encoding="utf-8")
    outside = tmp_path / "roles.toml"
    outside.write_text("[blocks]\n", encoding="utf-8")
    names = ("p.kicad_pcb", "p.kicad_pro", "gone.kicad_dru", input_name(outside, folder))
    inputs = tuple(InputFile(name=n, sha256=file_sha256(folder / n)) for n in names)
    proposal = Proposal(folder=folder / "p.review", report=_report(inputs=inputs), changes=CALLS, changes_sha256="")
    assert changed_inputs(proposal, folder) == []
    (folder / "p.kicad_pro").write_text("{ }", encoding="utf-8")
    (folder / "gone.kicad_dru").unlink()
    outside.write_text("[blocks]\nU1 = 'x'\n", encoding="utf-8")
    assert changed_inputs(proposal, folder) == ["p.kicad_pro", "gone.kicad_dru", str(outside)]
    (folder / "p.kicad_pcb").unlink()
    (folder / "p.kicad_pcb").mkdir()
    assert changed_inputs(proposal, folder)[0] == "p.kicad_pcb", "a folder in a file's place has changed"


@contextmanager
def _fed_pipe(path: Path) -> Generator[None]:
    """A named pipe in place of ``path``, fed ``[]`` by a writer waiting for a reader; the writer is let go after.

    Code that opens the pipe reads ``[]`` (a valid, empty change list) instead of waiting forever, so a reader that
    does not ask first fails the test rather than hanging it.
    """
    path.unlink()
    os.mkfifo(path)
    writer = threading.Thread(target=path.write_bytes, args=(b"[]",), daemon=True)
    writer.start()
    try:
        yield
    finally:
        release = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        writer.join(timeout=10)
        os.close(release)


@pytest.mark.skipif(sys.platform == "win32", reason="a named pipe is POSIX")
def test_a_named_pipe_in_a_files_place_is_refused_without_opening_it(tmp_path: Path) -> None:
    folder = _written(tmp_path).folder
    refused = re.escape("changes.json is missing or not a regular file")
    with _fed_pipe(folder / PROPOSAL_CHANGES), pytest.raises(InputError, match=refused):
        read_proposal(folder)
    with _fed_pipe(tmp_path / "p.kicad_pro"), pytest.raises(FileNotFoundError, match="not a regular file"):
        file_sha256(tmp_path / "p.kicad_pro")


def test_a_file_is_hashed_a_piece_at_a_time_whatever_its_size(tmp_path: Path) -> None:
    peaks: list[int] = []
    for size in (8 << 20, 80 << 20):
        big = tmp_path / f"{size}.bin"
        with big.open("wb") as stream:
            stream.truncate(size)
        tracemalloc.start()
        try:
            file_sha256(big)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
        big.unlink()
    assert peaks[1] < peaks[0] * 1.1 + (1 << 20), peaks
    assert peaks[1] < 4 << 20, peaks
```

`tests/png_pixels.py` (new file; the area render test's decoder, now shared):

```python
"""The pixels of an 8-bit RGBA PNG, decoded with the standard library (zlib and the PNG filters).

A test that reads these reads what a viewer would show, not the SVG that produced the picture. Only the shape
kicad-skill's renders have is read: 8 bits per channel, RGBA, no interlacing.
"""

from __future__ import annotations

import struct
import zlib

__all__ = ["PIXEL_BYTES", "RGBA", "count_pixels", "pixel", "png_rows"]

RGBA = tuple[int, int, int, int]

#: The bytes of one RGBA pixel.
PIXEL_BYTES = 4

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RGBA_COLOUR = 6
_SUB, _UP, _AVERAGE, _PAETH = 1, 2, 3, 4


def png_rows(png: bytes) -> list[bytes]:
    """The RGBA rows of an 8-bit RGBA PNG, unfiltered."""
    assert png[:8] == _SIGNATURE
    pos, width, data = 8, 0, b""
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos : pos + 8])
        body = png[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, _, depth, colour = struct.unpack(">IIBB", body[:10])
            assert (depth, colour) == (8, _RGBA_COLOUR)
        elif kind == b"IDAT":
            data += body
    raw = zlib.decompress(data)
    stride = width * PIXEL_BYTES
    rows: list[bytes] = []
    above = bytes(stride)
    for start in range(0, len(raw), stride + 1):
        above = _unfilter(raw[start], bytearray(raw[start + 1 : start + 1 + stride]), above)
        rows.append(above)
    return rows


def pixel(rows: list[bytes], x: int, y: int) -> RGBA:
    """The colour of the pixel at column ``x``, row ``y``."""
    red, green, blue, alpha = rows[y][x * PIXEL_BYTES : (x + 1) * PIXEL_BYTES]
    return (red, green, blue, alpha)


def count_pixels(rows: list[bytes], colour: RGBA) -> int:
    """How many pixels have exactly ``colour``."""
    wanted = bytes(colour)
    return sum([row[x : x + PIXEL_BYTES] for x in range(0, len(row), PIXEL_BYTES)].count(wanted) for row in rows)


def _unfilter(kind: int, line: bytearray, above: bytes) -> bytes:
    for x in range(len(line)):
        left = line[x - PIXEL_BYTES] if x >= PIXEL_BYTES else 0
        corner = above[x - PIXEL_BYTES] if x >= PIXEL_BYTES else 0
        line[x] = (line[x] + _predict(kind, left, above[x], corner)) & 0xFF
    return bytes(line)


def _predict(kind: int, left: int, up: int, corner: int) -> int:
    if kind == _SUB:
        return left
    if kind == _UP:
        return up
    if kind == _AVERAGE:
        return (left + up) // 2
    if kind == _PAETH:
        guess = left + up - corner
        near = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))
        return near[2]
    return 0
```

`tests/test_proposal_kicad.py` (new file; kicad-cli draws both renders):

```python
"""The proposal's renders drawn by kicad-cli: the whole board as given and as judged, each a PNG.

The board is board_fixtures' ring of four stock resistors, which kicad-cli draws with their pads and courtyards. The
pixels are read from the PNG itself (``png_pixels``): no pixel has the colour of ``board area``'s centre cross, which
marks the place a window asks about and on a whole board would mark nothing and cover a part.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, ring_board
from png_pixels import RGBA, count_pixels, png_rows

from kicad_skill.adapters.operations.board_judge import PlacementKeyData
from kicad_skill.adapters.operations.llm_runner import AgentRunData
from kicad_skill.adapters.operations.proposal import (
    RENDER_AFTER,
    RENDER_BEFORE,
    ChangeCall,
    InputFile,
    ProposalReport,
    ReviewedBoard,
    changes_digest,
    proposal_folder,
    write_proposal,
)
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput
from kicad_skill.domain.pcb.moves import PartMove, apply_moves
from kicad_skill.domain.pcb.placement_key import PlacementKey

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

PNG = b"\x89PNG\r\n\x1a\n"
CROSS: RGBA = (255, 0, 255, 255)


def test_both_renders_are_pngs_of_the_whole_board_as_given_and_as_judged(tmp_path: Path) -> None:
    pcb = ring_board(tmp_path / "p.kicad_pcb")
    before = pcb.read_text(encoding="utf-8")
    judged = apply_moves(before, (PartMove("R4", shift=(-10.0, 0.0)),), caps={}).text
    calls = (ChangeCall(moves=(PartMoveInput(reference="R4", shift=(-10.0, 0.0)),)),)
    key = PlacementKeyData.of(PlacementKey(0, 0, 0, 0, 10.0))
    run = AgentRunData(
        finished=True, timed_out=False, returncode=0, cost_usd=0.1, turns=1, calls=[], denials=[], result="", log=""
    )
    report = ProposalReport(
        board=pcb.name,
        inputs=(InputFile(name=pcb.name, sha256="0" * 64),),
        routed=False,
        before=PlacementKeyData.of(PlacementKey(0, 0, 0, 0, 28.28)),
        after=key,
        cumulative=(key,),
        changes_sha256=changes_digest(calls),
        run=run,
        model="opus",
        created=datetime(2026, 12, 8, 11, 0, 0, tzinfo=timezone(timedelta(hours=1))),
    )
    folder = proposal_folder(pcb, report.created)
    write_proposal(folder, report=report, changes=calls, board=ReviewedBoard(path=pcb, before=before, judged=judged))
    drawn = [(folder / name).read_bytes() for name in (RENDER_BEFORE, RENDER_AFTER)]
    assert all(png.startswith(PNG) for png in drawn)
    assert drawn[0] != drawn[1], "R4 stands elsewhere on the judged board"
    assert [count_pixels(png_rows(png), CROSS) for png in drawn] == [0, 0], "no centre cross on a whole board"
```

In `tests/test_board_area_render_kicad.py`, replace:

```text
one centred 1 mm below it 80 px above. The pixels are decoded with the standard library (zlib and the PNG filters),
so the test reads what a viewer would show, not the SVG that produced it.
```

with:

```text
one centred 1 mm below it 80 px above. The pixels are read from the PNG itself (``png_pixels``), so the test reads
what a viewer would show, not the SVG that produced it.
```

In `tests/test_board_area_render_kicad.py`, replace:

```python
import json
import struct
import zlib
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board
```

with:

```python
import json
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board
from png_pixels import PIXEL_BYTES, RGBA, pixel, png_rows
```

In `tests/test_board_area_render_kicad.py`, replace:

```python
RGBA = tuple[int, int, int, int]

HOLE: RGBA = (255, 255, 255, 255)
CROSS: RGBA = (255, 0, 255, 255)
BACKGROUND: RGBA = (16, 16, 16, 255)
BACK_COPPER: RGBA = (77, 127, 196, 255)

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RGBA_COLOUR = 6
_BYTES = 4
_SUB, _UP, _AVERAGE, _PAETH = 1, 2, 3, 4


def _rows(png: bytes) -> list[bytes]:
    """The RGBA rows of an 8-bit RGBA PNG, unfiltered."""
    assert png[:8] == _SIGNATURE
    pos, width, data = 8, 0, b""
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos : pos + 8])
        body = png[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, _, depth, colour = struct.unpack(">IIBB", body[:10])
            assert (depth, colour) == (8, _RGBA_COLOUR)
        elif kind == b"IDAT":
            data += body
    raw = zlib.decompress(data)
    stride = width * _BYTES
    rows: list[bytes] = []
    above = bytes(stride)
    for start in range(0, len(raw), stride + 1):
        above = _unfilter(raw[start], bytearray(raw[start + 1 : start + 1 + stride]), above)
        rows.append(above)
    return rows


def _unfilter(kind: int, line: bytearray, above: bytes) -> bytes:
    for x in range(len(line)):
        left = line[x - _BYTES] if x >= _BYTES else 0
        corner = above[x - _BYTES] if x >= _BYTES else 0
        line[x] = (line[x] + _predict(kind, left, above[x], corner)) & 0xFF
    return bytes(line)


def _predict(kind: int, left: int, up: int, corner: int) -> int:
    if kind == _SUB:
        return left
    if kind == _UP:
        return up
    if kind == _AVERAGE:
        return (left + up) // 2
    if kind == _PAETH:
        guess = left + up - corner
        near = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))
        return near[2]
    return 0


def _pixel(rows: list[bytes], x: int, y: int) -> RGBA:
    red, green, blue, alpha = rows[y][x * _BYTES : (x + 1) * _BYTES]
    return (red, green, blue, alpha)
```

with:

```python
HOLE: RGBA = (255, 255, 255, 255)
CROSS: RGBA = (255, 0, 255, 255)
BACKGROUND: RGBA = (16, 16, 16, 255)
BACK_COPPER: RGBA = (77, 127, 196, 255)
```

In `tests/test_board_area_render_kicad.py`, replace:

```text
    rows = _rows((tmp_path / "w.png").read_bytes())
    assert (len(rows), len(rows[0]) // _BYTES) == (800, 800)
    assert _pixel(rows, *hole) == HOLE
    assert _pixel(rows, 400, 400) == CROSS
    assert _pixel(rows, 0, 0) == BACKGROUND
```

with:

```text
    rows = png_rows((tmp_path / "w.png").read_bytes())
    assert (len(rows), len(rows[0]) // PIXEL_BYTES) == (800, 800)
    assert pixel(rows, *hole) == HOLE
    assert pixel(rows, 400, 400) == CROSS
    assert pixel(rows, 0, 0) == BACKGROUND
```

In `tests/test_board_area_render_kicad.py`, replace:

```text
    rows = _rows((tmp_path / "w.png").read_bytes())
    assert _pixel(rows, 480 + 48, 480) == BACK_COPPER
```

with:

```text
    rows = png_rows((tmp_path / "w.png").read_bytes())
    assert pixel(rows, 480 + 48, 480) == BACK_COPPER
```

In `tests/test_pcb_render.py`, replace:

```text
def test_everything_but_the_root_and_the_cross_is_kept() -> None:
```

with:

```text
def test_a_window_asked_for_no_mark_is_the_same_crop_without_the_cross() -> None:
    marked = crop_svg(PAGE, (30.0, 20.0, 50.0, 30.0), pixels=800)
    bare = crop_svg(PAGE, (30.0, 20.0, 50.0, 30.0), pixels=800, mark_centre=False)
    assert "#ff00ff" not in bare
    assert bare == marked[: marked.rindex("<g ")] + marked[marked.rindex("</svg>") :]


def test_everything_but_the_root_and_the_cross_is_kept() -> None:
```

- [ ] **Step 2: Run the tests to see them fail**

Run: `.venv/bin/python -m pytest tests/test_proposal.py -q` (and `tests/test_proposal_kicad.py` on its own)
Expected: collection error `ModuleNotFoundError: No module named 'kicad_skill.adapters.operations.proposal'`.
Run: `.venv/bin/python -m pytest tests/test_pcb_render.py tests/test_board_area_render_kicad.py -q`
Expected: `1 failed, 14 passed`, the new test with `TypeError: crop_svg() got an unexpected keyword argument
'mark_centre'` (the area tests pass: only their decoder moved).

The assertion-level RED is the battery of Step 5.

- [ ] **Step 3: Implement**

`src/kicad_skill/adapters/operations/proposal.py` (new file):

```python
"""The proposal folder a review leaves beside the design: the change list, its report, the judged result, renders.

A review never writes the design (design section 1, "A proposal, never a write"). It leaves a folder beside the
board, ``<stem>.review-<YYYYmmdd-HHMMSS>/`` (:func:`proposal_folder`), holding:

* ``changes.json`` (:data:`PROPOSAL_CHANGES`): the change list, one entry per judged call the review kept, each
  its own list of part moves in the shape ``board judge-moves`` reads (moves interact, so the calls stay as the
  agent ordered them);
* the judged board under the board's own file name: what ``board apply-review`` writes when the list is untouched;
* ``before.png`` and ``after.png``: the whole board as given and as judged;
* ``report.json`` (:data:`PROPOSAL_REPORT`), written last: the sha256 of every input file, the key before and after,
  the cumulative key after each call, the agent's run, the model, the time, and the sha256 of ``changes.json`` as
  written, so a reader can tell a list the user has trimmed since.

The user may edit ``changes.json`` (that is how a change is rejected) and anyone may edit the rest, so
:func:`read_proposal` reads both JSON files as untrusted input: each behind a byte cap checked as it is read, every
count capped, every file name checked to stay inside the folder, and every problem a typed
:class:`~kicad_skill.adapters.operations.inputs.InputError`.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter, model_validator

from kicad_skill.adapters.kicad_cli.render import render_window
from kicad_skill.adapters.operations.board_judge import PlacementKeyData
from kicad_skill.adapters.operations.board_moves import validated
from kicad_skill.adapters.operations.board_score import MoveScore
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_runner import AgentRunData
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.render import RenderError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

__all__ = [
    "MAX_CHANGES_BYTES",
    "MAX_CHANGE_CALLS",
    "MAX_MOVES_PER_CALL",
    "MAX_REPORT_BYTES",
    "PROPOSAL_CHANGES",
    "PROPOSAL_REPORT",
    "RENDER_AFTER",
    "RENDER_BEFORE",
    "BoardRender",
    "ChangeCall",
    "InputFile",
    "Proposal",
    "ProposalReport",
    "ReviewedBoard",
    "changed_inputs",
    "changes_digest",
    "encode_changes",
    "file_sha256",
    "input_name",
    "proposal_folder",
    "read_proposal",
    "write_proposal",
]

#: The change list's file name in a proposal folder.
PROPOSAL_CHANGES = "changes.json"

#: The report's file name in a proposal folder; written last, so a folder without it is incomplete.
PROPOSAL_REPORT = "report.json"

#: The whole board as given, and as judged.
RENDER_BEFORE = "before.png"
RENDER_AFTER = "after.png"

#: The most calls a change list holds. A person reads the list call by call before applying it, and each call of a
#: routed board is routed again when the list is judged (about 7 s on the small KRT test board, minutes on a dense
#: one), so a review keeps at most this many and reports the rest as cut.
MAX_CHANGE_CALLS = 32

#: The most moves one call holds: as many as one ``board judge-moves`` call takes (``MovesInput``).
MAX_MOVES_PER_CALL = 256

#: The largest ``changes.json`` read, in bytes: the largest list :func:`encode_changes` writes (32 calls of 256
#: moves, each with a 256-character reference, about 3.4 MB) fits under it.
MAX_CHANGES_BYTES = 4 << 20

#: The largest ``report.json`` read, in bytes. Its bulk is the agent's calls, one entry per tool use, bounded by the
#: run's turns; a cap far above any run, so a report is never refused for a long run, while a file grown by hand to
#: gigabytes is.
MAX_REPORT_BYTES = 16 << 20

#: The most input files a report names: the board, its project files and the roles file.
_MAX_INPUTS = 8

#: How far past the board's outline a render reaches, mm, so the edge is drawn whole.
_RENDER_MARGIN = 2.0

#: Bytes hashed per read: a large file is hashed in pieces, never held whole.
_CHUNK = 1 << 20

_SHA256 = r"^[0-9a-f]{64}$"

#: A board's file name inside the proposal folder: no separator, no drive or stream colon, no control character.
_BOARD_NAME = r"^[^/\\:\x00-\x1f]+\.kicad_pcb$"

BoardKey = PlacementKeyData | MoveScore


class ChangeCall(BaseModel, frozen=True, extra="forbid"):
    """One judged call of the change list: its part moves, applied in order.

    Attributes:
        moves: the moves, in the shape ``board judge-moves`` and ``board apply-moves`` read them.
    """

    moves: tuple[PartMoveInput, ...] = Field(min_length=1, max_length=MAX_MOVES_PER_CALL)


class _ChangeList(BaseModel, frozen=True, extra="forbid"):
    """``changes.json`` as read: the list, wrapped so a refusal names each problem by its place in the list."""

    calls: tuple[ChangeCall, ...] = Field(max_length=MAX_CHANGE_CALLS)


_CHANGES = TypeAdapter(tuple[ChangeCall, ...])


class InputFile(BaseModel, frozen=True, extra="forbid"):
    """One file the review read, as it was when the review started.

    Attributes:
        name: the file, relative to the board's folder when it lies there or below (with ``/``), else absolute.
        sha256: its content's SHA-256, lower-case hex.
    """

    name: str = Field(min_length=1, max_length=4096)
    sha256: str = Field(pattern=_SHA256)


class ProposalReport(BaseModel, frozen=True, extra="forbid"):
    """``report.json``: what a review judged, and how its run went.

    Attributes:
        kind: what was reviewed.
        board: the board's file name; the judged board is stored under it in the folder.
        inputs: every file the review read, as it was when the review started.
        routed: whether the board held a track or a via: its keys are then the routed ones (``MoveScore``), else
            placement keys (``PlacementKeyData``).
        before: the board's key as given.
        after: the judged board's key.
        cumulative: the key after each call of the change list, in order; the last is ``after``.
        stale_outlines: ground nets whose ``place`` pour outline was drawn for the parts' old positions and is
            carried unchanged (``route all`` pours a ground as its outline is drawn).
        changes_sha256: the SHA-256 of ``changes.json`` as the review wrote it.
        run: how the agent's run went: its calls, denials, cost, turns, and whether it was cut off.
        model: the model the agent ran on.
        created: when the review started.
    """

    kind: Literal["placement"] = "placement"
    board: str = Field(max_length=255, pattern=_BOARD_NAME)
    inputs: tuple[InputFile, ...] = Field(min_length=1, max_length=_MAX_INPUTS)
    routed: bool
    before: BoardKey
    after: BoardKey
    cumulative: tuple[BoardKey, ...] = Field(min_length=1, max_length=MAX_CHANGE_CALLS)
    stale_outlines: tuple[Annotated[str, Field(max_length=256)], ...] = Field(default=(), max_length=64)
    changes_sha256: str = Field(pattern=_SHA256)
    run: AgentRunData
    model: str = Field(max_length=64)
    created: AwareDatetime

    @model_validator(mode="after")
    def _one_kind_of_key(self) -> ProposalReport:
        """Every key is of the kind ``routed`` says: a routed board's keys and a placement key never compare."""
        kind = MoveScore if self.routed else PlacementKeyData
        if any(type(key) is not kind for key in (self.before, self.after, *self.cumulative)):
            raise ValueError(f"routed is {str(self.routed).lower()}, so every key must be a {kind.__name__}")
        return self


@dataclass(frozen=True)
class Proposal:
    """A proposal folder as read.

    Attributes:
        folder: the folder.
        report: its report.
        changes: its change list as it is now, perhaps trimmed by the user.
        changes_sha256: the SHA-256 of ``changes.json`` as it is now.
    """

    folder: Path
    report: ProposalReport
    changes: tuple[ChangeCall, ...]
    changes_sha256: str

    @property
    def board(self) -> Path:
        """The judged board stored in the folder."""
        return self.folder / self.report.board

    @property
    def trimmed(self) -> bool:
        """Whether ``changes.json`` changed since the review wrote it."""
        return self.changes_sha256 != self.report.changes_sha256


def proposal_folder(board: Path, now: datetime) -> Path:
    """Create the empty proposal folder ``<stem>.review-<YYYYmmdd-HHMMSS>`` beside ``board``, named for ``now``.

    The folder is created here, not later, so a review that cannot have one is refused before its agent runs, and
    two reviews of one board can never share one: the second to start in the same second is refused.

    Raises:
        InputError: the folder exists already, or cannot be created (the board's folder is not writable).
    """
    folder = board.with_name(f"{board.stem}.review-{now:%Y%m%d-%H%M%S}")
    try:
        folder.mkdir()
    except FileExistsError:
        raise InputError(f"{folder} exists already: another review started in the same second") from None
    except OSError as error:
        raise InputError(f"cannot create the proposal folder {folder}: {error.strerror}") from None
    return folder


def encode_changes(changes: Sequence[ChangeCall]) -> bytes:
    """``changes.json`` as a review writes it: the calls, two-space indented, one line end at the end."""
    return _CHANGES.dump_json(tuple(changes), indent=2) + b"\n"


def changes_digest(changes: Sequence[ChangeCall]) -> str:
    """The SHA-256 of ``changes.json`` as :func:`encode_changes` writes it: what the report records."""
    return hashlib.sha256(encode_changes(changes)).hexdigest()


def input_name(path: PurePath, board_dir: PurePath) -> str:
    """How a report names an input file: relative to ``board_dir`` (with ``/``) when it lies there or below.

    Example:
        >>> from pathlib import PurePosixPath as P
        >>> input_name(P("/p/b/x.kicad_pcb"), P("/p/b")), input_name(P("/r/roles.toml"), P("/p/b"))
        ('x.kicad_pcb', '/r/roles.toml')
    """
    try:
        return path.relative_to(board_dir).as_posix()
    except ValueError:
        return str(path)


def file_sha256(path: Path) -> str:
    """The SHA-256 of the file ``path``, read a piece at a time so a large file is never held whole.

    Raises:
        OSError: ``path`` is not a regular file (a missing one, a folder, a device or a pipe), or cannot be read.
    """
    if not path.is_file():
        raise FileNotFoundError(f"{path} is not a regular file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while piece := stream.read(_CHUNK):
            digest.update(piece)
    return digest.hexdigest()


def changed_inputs(proposal: Proposal, board_dir: Path) -> list[str]:
    """The input files of ``proposal`` that are missing from ``board_dir`` or differ from what the review read.

    A file that cannot be read counts as changed: the moves are relative, so they must not be applied to a design
    whose state is not known.
    """
    changed: list[str] = []
    for entry in proposal.report.inputs:
        try:
            same = file_sha256(board_dir / entry.name) == entry.sha256
        except OSError:
            same = False
        if not same:
            changed.append(entry.name)
    return changed


class BoardRender(Protocol):
    """What draws a board's window into a PNG: :func:`~kicad_skill.adapters.kicad_cli.render.render_window`."""

    def __call__(self, board: Path, box: tuple[float, float, float, float], out: Path, /, *, mark_centre: bool) -> Path:
        """Write the PNG ``out`` and return it; ``mark_centre`` draws a cross at the window's centre."""
        ...


@dataclass(frozen=True)
class ReviewedBoard:
    """The board a review was given and the one it judged.

    Attributes:
        path: the board file; its project files are put beside each board drawn.
        before: the board as given.
        judged: the judged board.
    """

    path: Path
    before: str
    judged: str


def write_proposal(
    folder: Path,
    *,
    report: ProposalReport,
    changes: Sequence[ChangeCall],
    board: ReviewedBoard,
    render: BoardRender = render_window,
) -> Proposal:
    """Write the proposal into the empty ``folder``: the change list, the judged board, both renders, the report last.

    Args:
        folder: the folder :func:`proposal_folder` created.
        report: the report; its ``changes_sha256`` is :func:`changes_digest` of ``changes``.
        changes: the change list.
        board: the board file, the board as given and the judged board.
        render: draws a board's window into a PNG (:func:`~kicad_skill.adapters.kicad_cli.render.render_window`),
            asked to leave the centre cross out: a whole board has no one place to mark.

    Raises:
        ValueError: ``report`` names another change list than ``changes``.
        KicadCliError, RenderError: a board could not be drawn.
        OSError: a file could not be written.
    """
    encoded = encode_changes(changes)
    if hashlib.sha256(encoded).hexdigest() != report.changes_sha256:
        raise ValueError("the report's changes_sha256 is not the digest of the change list it is written with")
    (folder / PROPOSAL_CHANGES).write_bytes(encoded)
    (folder / report.board).write_bytes(board.judged.encode("utf-8"))
    with tempfile.TemporaryDirectory(prefix="kicad_skill_proposal_") as tmp:
        for name, text in ((RENDER_BEFORE, board.before), (RENDER_AFTER, board.judged)):
            staged = Path(tmp) / name
            staged.mkdir()
            render(stage_board(board.path, staged, text), _board_box(text), folder / name, mark_centre=False)
    (folder / PROPOSAL_REPORT).write_bytes(report.model_dump_json(indent=2).encode("utf-8") + b"\n")
    return Proposal(folder=folder, report=report, changes=tuple(changes), changes_sha256=report.changes_sha256)


def _board_box(text: str) -> tuple[float, float, float, float]:
    """The window a whole-board render shows: the outline's box, else every courtyard's, with a margin.

    Raises:
        RenderError: the board has neither an outline nor a part.
    """
    geo = read_board(text)
    if geo.outline is not None:
        box = geo.outline.box
    elif geo.footprints:
        corners = [fp.courtyard_box for fp in geo.footprints]
        box = Box.around(Point(x, y) for c in corners for x, y in ((c.x0, c.y0), (c.x1, c.y1)))
    else:
        raise RenderError("the board has no outline and no part to draw")
    return (box.x0 - _RENDER_MARGIN, box.y0 - _RENDER_MARGIN, box.x1 + _RENDER_MARGIN, box.y1 + _RENDER_MARGIN)


def read_proposal(folder: str | Path) -> Proposal:
    """The proposal in ``folder``, read as untrusted input.

    Raises:
        InputError: the folder is missing; ``report.json`` or ``changes.json`` is missing, larger than its cap, not
            JSON or does not fit its shape (one ``field: reason`` per problem); or the judged board is missing.
    """
    resolved = Path(folder).expanduser().resolve()
    if not resolved.is_dir():
        raise InputError(f"proposal {resolved} is not a folder")
    report_file = resolved / PROPOSAL_REPORT
    report = validated(ProposalReport, _capped_json(report_file, MAX_REPORT_BYTES)[1], source=report_file)
    raw, listed = _capped_json(resolved / PROPOSAL_CHANGES, MAX_CHANGES_BYTES)
    changes = validated(_ChangeList, {"calls": listed}, source=resolved / PROPOSAL_CHANGES).calls
    proposal = Proposal(folder=resolved, report=report, changes=changes, changes_sha256=hashlib.sha256(raw).hexdigest())
    if not proposal.board.is_file():
        raise InputError(f"proposal {resolved} holds no judged board {report.board}")
    return proposal


def _capped_json(path: Path, cap: int) -> tuple[bytes, object]:
    """The bytes of the JSON file ``path`` and what they hold; no more than ``cap + 1`` bytes are ever read.

    Raises:
        InputError: the file is missing, not a regular file or unreadable, larger than ``cap`` bytes, not UTF-8 or not
            JSON.
    """
    if not path.is_file():
        raise InputError(f"{path} is missing or not a regular file")
    try:
        with path.open("rb") as stream:
            raw = stream.read(cap + 1)
    except OSError as error:
        raise InputError(f"cannot read {path}: {error.strerror}") from None
    if len(raw) > cap:
        raise InputError(f"{path} is larger than {cap} bytes")
    try:
        return raw, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InputError(f"{path} is not JSON: {error}") from None
```

In `src/kicad_skill/domain/pcb/render.py`, replace:

```text
a window therefore shows exactly that window, and ``width`` / ``height`` set the picture's pixels. A cross marks the
window's centre, the place asked about. An SVG whose frame is not the board's (another origin, another unit, a scale)
is refused rather than cropped to the wrong place.
```

with:

```text
a window therefore shows exactly that window, and ``width`` / ``height`` set the picture's pixels. A cross marks the
window's centre, the place asked about; a picture of a whole board asks about no place, so it can leave the cross out.
An SVG whose frame is not the board's (another origin, another unit, a scale) is refused rather than cropped to the
wrong place.
```

In `src/kicad_skill/domain/pcb/render.py`, replace:

```text
def crop_svg(svg: str, box: tuple[float, float, float, float], *, pixels: int) -> str:
    """``svg`` showing only ``box`` (``x0, y0, x1, y1``, mm), ``pixels`` wide, with a cross at the box's centre.

    The height follows the box's shape. Only the root element's ``width``, ``height`` and ``viewBox`` change, and
    the cross is drawn last, over everything.
```

with:

```text
def crop_svg(svg: str, box: tuple[float, float, float, float], *, pixels: int, mark_centre: bool = True) -> str:
    """``svg`` showing only ``box`` (``x0, y0, x1, y1``, mm), ``pixels`` wide, with a cross at the box's centre.

    The height follows the box's shape. Only the root element's ``width``, ``height`` and ``viewBox`` change, and
    the cross is drawn last, over everything; ``mark_centre=False`` leaves it out.
```

In `src/kicad_skill/domain/pcb/render.py`, replace:

```text
    end = cropped.rindex("</svg>")
    return cropped[:end] + _cross((x0 + x1) / 2, (y0 + y1) / 2, min(wide, high)) + cropped[end:]
```

with:

```text
    if not mark_centre:
        return cropped
    end = cropped.rindex("</svg>")
    return cropped[:end] + _cross((x0 + x1) / 2, (y0 + y1) / 2, min(wide, high)) + cropped[end:]
```

In `src/kicad_skill/adapters/kicad_cli/render.py`, replace:

```text
def render_window(
    board: Path, box: tuple[float, float, float, float], out: Path, *, pixels: int = RENDER_PIXELS
) -> Path:
    """Write the part of ``board`` inside ``box`` (``x0, y0, x1, y1``, mm) to the PNG ``out``, a cross at its centre.
```

with:

```text
def render_window(
    board: Path,
    box: tuple[float, float, float, float],
    out: Path,
    *,
    pixels: int = RENDER_PIXELS,
    mark_centre: bool = True,
) -> Path:
    """Write the part of ``board`` inside ``box`` (``x0, y0, x1, y1``, mm) to the PNG ``out``, a cross at its centre.

    ``mark_centre=False`` leaves the cross out, for a picture of a whole board, which asks about no one place.
```

In `src/kicad_skill/adapters/kicad_cli/render.py`, replace:

```text
        svg = crop_svg(read_text(page), box, pixels=pixels)
```

with:

```text
        svg = crop_svg(read_text(page), box, pixels=pixels, mark_centre=mark_centre)
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_proposal.py tests/test_proposal_kicad.py src/kicad_skill/adapters/operations/proposal.py -q -rs`
Expected: `34 passed`, nothing skipped on a POSIX host with kicad-cli (the named-pipe test is POSIX only, the
read-only-folder test non-root POSIX only). Measured on this task's code: 34 passed in 1.5 s.
Run: `.venv/bin/python -m pytest tests/test_pcb_render.py tests/test_board_area_render_kicad.py src/kicad_skill/domain/pcb/render.py src/kicad_skill/adapters/kicad_cli/render.py -q -rs`
Expected: `16 passed` (measured on this task's code: 16 passed in 4.7 s).

- [ ] **Step 5: Mutation battery**

`<scratchpad>/arms-proposal-7.json`, run from the worktree: one arm per refusal, per cap and per write decision,
and four on `mark_centre` (each drawer ignoring it, the area render losing its cross, the proposal asking for it):

```json
{
 "tests": [
  "tests/test_pcb_render.py",
  "tests/test_board_area_render_kicad.py",
  "tests/test_proposal.py",
  "tests/test_proposal_kicad.py",
  "src/kicad_skill/adapters/operations/proposal.py"
 ],
 "arms": [
  {
   "label": "a same-second folder reused",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "        folder.mkdir()\n",
   "new": "        folder.mkdir(exist_ok=True)\n"
  },
  {
   "label": "an unwritable folder escapes as an OSError",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    except OSError as error:\n        raise InputError(f\"cannot create",
   "new": "    except FileNotFoundError as error:\n        raise InputError(f\"cannot create"
  },
  {
   "label": "a list of too many calls read",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    calls: tuple[ChangeCall, ...] = Field(max_length=MAX_CHANGE_CALLS)",
   "new": "    calls: tuple[ChangeCall, ...] = Field()"
  },
  {
   "label": "a call of too many moves read",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "Field(min_length=1, max_length=MAX_MOVES_PER_CALL)",
   "new": "Field(min_length=1)"
  },
  {
   "label": "an empty call read",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "Field(min_length=1, max_length=MAX_MOVES_PER_CALL)",
   "new": "Field(max_length=MAX_MOVES_PER_CALL)"
  },
  {
   "label": "a file over its cap parsed",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if len(raw) > cap:\n",
   "new": "    if False:\n"
  },
  {
   "label": "the whole file read before the cap",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "            raw = stream.read(cap + 1)",
   "new": "            raw = stream.read()"
  },
  {
   "label": "a pipe or missing file opened",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if not path.is_file():\n        raise InputError(f\"{path} is missing or not a regular file\")\n",
   "new": ""
  },
  {
   "label": "keys of the other kind accepted",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "        if any(type(key) is not kind for key",
   "new": "        if False and any(type(key) is not kind for key"
  },
  {
   "label": "a report naming another list written",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if hashlib.sha256(encoded).hexdigest() != report.changes_sha256:\n",
   "new": "    if False:\n"
  },
  {
   "label": "the report written before the renders",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    (folder / PROPOSAL_CHANGES).write_bytes(encoded)\n",
   "new": "    (folder / PROPOSAL_REPORT).write_bytes(report.model_dump_json(indent=2).encode(\"utf-8\") + b\"\\n\")\n    (folder / PROPOSAL_CHANGES).write_bytes(encoded)\n"
  },
  {
   "label": "a trimmed list read as untrimmed",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "changes_sha256=hashlib.sha256(raw).hexdigest()",
   "new": "changes_sha256=report.changes_sha256"
  },
  {
   "label": "a proposal without its judged board read",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if not proposal.board.is_file():\n",
   "new": "    if False:\n"
  },
  {
   "label": "a changed input read as the same",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "        if not same:\n",
   "new": "        if False:\n"
  },
  {
   "label": "an input is hashed without asking whether it is a file",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if not path.is_file():\n        raise FileNotFoundError(f\"{path} is not a regular file\")\n",
   "new": ""
  },
  {
   "label": "a board name with a separator accepted",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "_BOARD_NAME = r\"^[^/\\\\:\\x00-\\x1f]+\\.kicad_pcb$\"",
   "new": "_BOARD_NAME = r\"^.+\\.kicad_pcb$\""
  },
  {
   "label": "a board name with a colon accepted",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "_BOARD_NAME = r\"^[^/\\\\:\\x00-\\x1f]+\\.kicad_pcb$\"",
   "new": "_BOARD_NAME = r\"^[^/\\\\\\x00-\\x1f]+\\.kicad_pcb$\""
  },
  {
   "label": "the board as given drawn twice",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "(RENDER_AFTER, board.judged)",
   "new": "(RENDER_AFTER, board.before)"
  },
  {
   "label": "a board drawn without its project files",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "render(stage_board(board.path, staged, text)",
   "new": "render(stage_board(staged / \"none\" / board.path.name, staged, text)"
  },
  {
   "label": "the outline drawn without a margin",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "_RENDER_MARGIN = 2.0",
   "new": "_RENDER_MARGIN = 0.0"
  },
  {
   "label": "the outline ignored",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if geo.outline is not None:\n",
   "new": "    if False:\n"
  },
  {
   "label": "a board with no outline and no part drawn anyway",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "        raise RenderError(\"the board has no outline and no part to draw\")",
   "new": "        box = Box(0, 0, 1, 1)"
  },
  {
   "label": "a file hashed whole",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    while piece := stream.read(_CHUNK):",
   "new": "    while piece := stream.read():"
  },
  {
   "label": "render_window ignores the keyword",
   "file": "src/kicad_skill/adapters/kicad_cli/render.py",
   "old": "pixels=pixels, mark_centre=mark_centre)",
   "new": "pixels=pixels)"
  },
  {
   "label": "crop_svg ignores the keyword",
   "file": "src/kicad_skill/domain/pcb/render.py",
   "old": "    if not mark_centre:\n        return cropped\n",
   "new": ""
  },
  {
   "label": "the area render drawn without its cross",
   "file": "src/kicad_skill/adapters/kicad_cli/render.py",
   "old": "    mark_centre: bool = True,\n",
   "new": "    mark_centre: bool = False,\n"
  },
  {
   "label": "the proposal's renders drawn with the cross",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "folder / name, mark_centre=False)",
   "new": "folder / name, mark_centre=True)"
  }
 ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-proposal-7.json --timeout 900 --log-dir <scratchpad>/arms-proposal-7-logs`
Expected: baseline green first and last, every arm KILLED. Measured on this task's code (a clone of `pcb-krt-placer` at Task 6 with these blocks applied): baseline GREEN
first and last, 27 of 27 arms KILLED. One, `an unwritable folder escapes as an OSError`, is killed by an error
rather than an assertion: the mutant lets the `PermissionError` escape where the test expects the typed
`InputError`, and that escape is the defect the test exists for, so no narrower mutant exists.

- [ ] **Step 6: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, write the message to a file in its own command, then
`git add src/kicad_skill/adapters/operations/proposal.py src/kicad_skill/domain/pcb/render.py
src/kicad_skill/adapters/kicad_cli/render.py tests/test_proposal.py tests/test_proposal_kicad.py tests/png_pixels.py
tests/test_pcb_render.py tests/test_board_area_render_kicad.py` and `git commit -F <file>`. Subject: `Proposal folder: a review's change list, report, judged board and renders`.

### Task 8: `board review-placement`, the LLM placement review

Design sections 1 to 4: Claude Code, run headless, reviews a board's placement on a copy and leaves a proposal
beside the board; it never writes the board. `board review-placement BOARD [--roles FILE]` stages the copy with its
project files, the roles file and the placement rules page in the agent's own folder (M1's
`agent_workspace`), runs the agent fenced to `board problems`, `board area`, `board nearest-fit` and
`board judge-moves`, reads the calls its judge kept from the journal, judges them again on a fresh copy, and writes
Task 7's proposal folder when they make the placement better. CLI command and MCP tool.

What this task decides (the questions the design and the decomposition leave open):

- **Where the change list comes from**: the journal, never the agent's files. Each `judge-moves` envelope now
  carries the moves exactly as the call took them (`JudgeData.requested`, added to Task 6's model here), and the
  journal lies outside the agent's folder and fence. The change list is every `judge-moves` call on the copy (its
  `data.board` is the staged copy's resolved path) whose answer is yes and whose `JudgeData` says `kept`, in order
  (D4, D7). A refused call (`RefusedData`), one that could not run, one whose data does not read as `JudgeData`,
  and one that was not kept are counted as judged but never enter the list; a call on any other file (a board the
  agent copied under `proposals/`) is not counted at all. The decomposition's "a kept call whose moves file cannot
  be read stops the list" cannot arise: no moves file is read.
- **The agent leaves the copy changed but journaled no kept call** (it wrote the copy some way the fence should
  have stopped, or only its forbidden route changed it): nothing is proposed. The re-judge starts from the board
  as given and applies only journaled kept calls, so a change made any other way is lost: answer no, no folder.
- **The re-judge**: the kept calls, at most `MAX_CHANGE_CALLS` (32; the rest are reported in `data.kept` and cut),
  are judged again in order by `judge_board_moves` itself on a fresh copy of the board as given, with the roles
  file the review read; the first call not kept again ends the list there. So a forged or stale journal line
  (written by anything but the judge) cannot reach the proposal. Each kept call is strictly better than the board
  the call before left, so a list of one call or more is better than the board as given; `cumulative` holds the key
  after each call, `before` the first call's key before.
- **Nothing better**: when no call survives the re-judge, nothing is written (the claimed folder is removed), the
  answer is `no`, the CLI exits 1, and the data still reports the run (`judged`, `kept`, `proposed: 0`, the agent's
  calls, denials, cost, turns, `timed_out`). The board is never written in any case.
- **A run stopped at its timeout or its cost cap** is judged on what its journal holds by then: the proposal holds
  the kept calls journaled before the stop that survive the re-judge, and `report.run.timed_out` says it was cut
  off (the runner returns the run's data either way). A test stops a stand-in at a 10 s timeout after one kept
  call and finds a one-call proposal.
- **Two reviews of one board in the same second**: the folder is claimed (created empty) before the agent starts,
  after every other up-front check; the second review is refused with `InputError` ("exists already", exit 2)
  before its agent starts, and the first one's folder is untouched.
- **Refusals up front**, in order, before anything is spent: the board (`InputError`), the roles file
  (`InputError`; `RolesFileError` when it does not read as roles, parsed here rather than once the agent ran),
  `claude` and `kicad-skill` (`agent_ready`, `ToolMissingError`), kicad-cli (`find_kicad_cli`), the router build
  (`provision`: the label step and a routed copy's judge need it), the proposal folder. A failure after the folder
  was claimed (the agent cannot start, a render fails) removes the folder and raises.
- **What is recorded about calls and denials**: `data.run` and `report.json`'s `run` are the runner's `AgentRunData`:
  every tool call the agent made (tool, target, failed), every denied call, cost, turns, `timed_out`, the result's
  tail and the log; `data.judged`, `data.kept` and `data.proposed` count the journal's calls on the copy, the kept
  ones, and those that survived the re-judge.
- **A routed board's re-judge is bounded** by the number of calls (at most 32) and by each call's own bounds:
  `judge-moves` hands a routed copy to `apply_board_moves`, whose router runs under `ROUTE_TIMEOUT` (1800 s) and
  whose DRC under kicad-cli's own timeout. It repeats only work the agent's run already did once per call, so a
  review costs about twice its routing time; the agent's run is bounded by its timeout (3600 s) and cost cap.
- **Inputs and their sha256s**: the board, its `.kicad_pro` and `.kicad_dru` when present (a routed copy's judge
  reads its DRC rules from them), and the roles file (it changes the judging: grounds, blocks, decoupling). The
  netlist is not taken (`--netlist` is dropped from the decomposition's signature): no command the agent runs and
  not the re-judge reads one, so it neither changes the judging nor belongs in the record. An input in the board's
  folder is named relative to it, any other by its absolute path.
- **Labels (D6)**: on an unrouted board the moved parts' reference labels are placed again on the final judged board
  before it is stored (`labels_to_place` + `place_labels`, as `apply_board_moves` does); `data.labels` reports it,
  and a label run that did not finish leaves the board as judged and says so in its `log`. A routed board's labels
  are placed by each judged call.
- **Pour outlines (D8)**, checked in the code: `route all` (`route_order.route_board_ordered`) pours each ground
  through the zone the board already has for it (`_zoned`) and draws an outline only for a ground with none, so it
  does not redraw a `place` outline that `place-auto` drew for the old positions. An unrouted judge leaves those
  outlines as they are, so the report names each ground whose `place` outline the proposal carries unchanged
  (`stale_outlines`); a routed copy's judge traces them again (`apply_board_moves` strips `place` outlines and
  traces them anew), so it names none. Task 12 measures what a stale outline costs.
- **Clock**: `review_placement` takes `now` (the local time by default), so the folder name and `created` can be
  pinned by a test.

**Files:**
- Create: `src/kicad_skill/adapters/operations/placement_review.py`, `tests/test_placement_review.py`,
  `tests/test_placement_review_kicad.py`
- Modify (replacements below): `src/kicad_skill/adapters/operations/board_judge.py` (`JudgeData.requested`),
  `src/kicad_skill/adapters/operations/routing_inputs.py` (`ReviewPlacementInput`),
  `src/kicad_skill/adapters/cli/commands/routing.py` (the command after `judge-moves`),
  `src/kicad_skill/adapters/mcp_server/server.py` (the tool, `WRITE_TOOLS`, `INSTRUCTIONS`),
  `tests/test_board_judge.py`, `tests/test_board_judge_kicad.py`, `tests/test_mcp_kicad.py`
- Create (scratch, not committed): `<scratchpad>/arms-review-8.json`

**Interfaces:**
- Consumes: `llm_runner` as Task 4 left it (`AgentSettings`, `AgentRunData`, `JournalEnvelope`, `PROPOSALS`,
  `agent_ready`, `agent_workspace`, `fence`, `review_with_llm(workspace, *, prompt, allowed, settings, commands) ->
  LlmRun`); M1's `claude_code.rules` (`RULES_PAGE`, `placement_rules()`); Task 5's `is_routed`; Task 6's `JudgeData`,
  `PlacementKeyData`, `judge_board_moves`; Task 7's `proposal` module; `board_moves.moves_request`;
  `routing.stage_board`; `krt.labels.place_labels`, `krt.provision.provision`, `krt.router.PROJECT_SUFFIXES`;
  `domain.pcb.moves.labels_to_place`, `domain.pcb.roles.given_roles_from_toml`, `domain.pcb.zones.remove_named`,
  `domain.routing.order.OrderRequest`; `place_auto.LabelData`; `llm_config.llm_settings`.
- Produces:
  - `board_judge.JudgeData.requested: list[PartMoveInput]` (the call's moves as it took them; Task 9 reads none of
    it, the review reads it from the journal)
  - `routing_inputs.ReviewPlacementInput(BaseModel, frozen=True, extra="forbid")`: `roles: str | None`,
    `llm_model: str = DEFAULT_LLM_MODEL`, `llm_max_usd: float | None` (0 < cap <= 1000; `None` takes `[llm] max_usd`)
  - `kicad_skill.adapters.operations.placement_review`: `JUDGE_COMMAND = "board judge-moves"`, `READING_VERBS`,
    `@dataclass(frozen=True) ReviewRequest(roles_file: str | None, settings: AgentSettings)`,
    `review_request(args: ReviewPlacementInput, *, llm: LlmSettings) -> ReviewRequest`,
    `review_brief(board, *, roles, rules) -> str`, `agent_rules() -> tuple[str, ...]`,
    `@dataclass(frozen=True) JournalCalls(judged: int, kept: tuple[ChangeCall, ...])`,
    `journal_calls(envelopes, copy: Path) -> JournalCalls`,
    `class ReviewData(BaseModel, frozen=True)`: `board`, `routed`, `model`, `judged`, `kept`, `proposed`, `before`,
    `after` (`PlacementKeyData | MoveScore | None`), `cumulative`, `labels: LabelData | None`, `stale_outlines`,
    `proposal: str | None`, `run: AgentRunData`, `seconds`;
    `review_placement(board, request, *, settings: KrtSettings, now=<local time>) -> Outcome` (command
    `board review-placement`; yes with `data.proposal`, or no)
  - CLI: `kicad-skill board review-placement BOARD [--roles FILE] [--llm-model M] [--llm-max-usd USD] [--json |
    --json-bare]`; exit 0 proposal written, 1 nothing better, 2 refused or failed
  - MCP: `board_review_placement(board, review: ReviewPlacementInput | None = None)`, in `WRITE_TOOLS` (it writes a
    folder), annotated not destructive and not idempotent (every run writes a new folder and spends money)
- Memory and time (self-review item 7): the journal is read by Task 4's `read_journal`, a line at a time, holding
  only the `judge-moves` envelopes (each holds at most 256 moves); the kept list is capped at 32 calls before the
  re-judge;
  the board is held as bytes and text once, each re-judged call as Task 6 holds it. Time is the agent's run (its
  timeout and cost cap) plus the re-judge (an unrouted call: two keys, measured 0.17 to 0.20 s on the pwm SMD board
  in Task 5; a routed call: one `apply-moves` run), the label step and two renders.

**Out of scope** - do NOT touch, though they look related:
- `board apply-review` (Task 9): this task never writes the board.
- `place-auto --place-only` (Task 10), the rules page, SKILL.md, README, CONFIG.md and CHANGELOG (Task 11).
- `llm_runner` and `llm_repair`: the runner is used as Task 4 left it.

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text of a replacement;
- `tests/test_placement_review_kicad.py` is skipped on a POSIX host with kicad-cli and the stock footprints, or
  `tests/test_mcp_kicad.py` on one that also has the real THT board (`KICAD_SKILL_REAL_THT_BOARD`);
- any test starts the real `claude`: every agent here is a stand-in, and a real run spends money;
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_placement_review.py` (new file; no agent run, no KiCad; `PATH` holds no `claude`):

```python
"""``board review-placement`` without an agent run: its brief, its fence, the calls it reads, its refusals up front.

The journal is a list of envelopes built here the way ``board judge-moves`` writes them; the runs that start an
agent are in ``test_placement_review_kicad.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from role_fixtures import board, pad, part

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.board_judge import JudgeData, PlacementKeyData
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.llm_runner import RUNNER_RULES, JournalEnvelope
from kicad_skill.adapters.operations.placement_review import (
    ReviewRequest,
    agent_rules,
    journal_calls,
    review_brief,
    review_placement,
    review_request,
)
from kicad_skill.adapters.operations.proposal import ChangeCall
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput, ReviewPlacementInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.placement_key import PlacementKey
from kicad_skill.domain.pcb.roles import RolesFileError

COPY = "/work/p.kicad_pcb"
R1 = PartMoveInput(reference="R1", shift=(-10.0, -10.0))
R2 = PartMoveInput(reference="R2", rotate=90.0)


def _judged(*, kept: bool, moves: tuple[PartMoveInput, ...] = (R1,), board: str = COPY) -> dict[str, object]:
    """``board judge-moves`` data for an unrouted copy, as the journal holds it."""
    key = PlacementKeyData.of(PlacementKey(0, 0, 0, 1, 10.0))
    data = JudgeData(
        board=board,
        routed=False,
        requested=list(moves),
        moved=[move.reference for move in moves],
        misfits=[],
        before=key,
        after=key,
        moves=None,
        kept=kept,
        seconds=0.1,
    )
    return data.model_dump(mode="json")


def _envelope(answer: Answer | None, data: object, *, error: object = None) -> JournalEnvelope:
    return JournalEnvelope.model_validate(
        {"command": "board judge-moves", "answer": answer, "data": data, "error": error}
    )


def test_the_brief_names_the_copy_its_roles_the_rules_page_and_the_judge_with_the_proposals_folder() -> None:
    brief = review_brief("p.kicad_pcb", roles="roles.toml", rules="pcb-placement.md")
    assert "kicad-skill board judge-moves p.kicad_pcb --moves proposals/<file>.json --roles roles.toml --json" in brief
    assert "kicad-skill board problems p.kicad_pcb --roles roles.toml --json" in brief
    assert "`pcb-placement.md`" in brief
    bare = review_brief("p.kicad_pcb", roles=None, rules="pcb-placement.md")
    assert "--roles" not in bare
    assert "roles file" not in bare


def test_the_agent_may_run_the_three_reading_commands_its_judge_and_the_board_help_and_nothing_else() -> None:
    assert agent_rules() == (
        "Bash(kicad-skill board problems *)",
        "Bash(kicad-skill board area *)",
        "Bash(kicad-skill board nearest-fit *)",
        "Bash(kicad-skill board judge-moves *)",
        "Bash(kicad-skill board --help)",
        *RUNNER_RULES,
    )


def test_the_change_list_holds_only_the_calls_on_the_copy_its_judge_kept_in_their_order() -> None:
    envelopes = [
        _envelope(Answer.YES, _judged(kept=True)),
        _envelope(Answer.NO, _judged(kept=False, moves=(R2,))),
        _envelope(Answer.NO, {"write": {"path": COPY, "allowed": False}}),
        _envelope(None, None, error={"type": "InputError", "message": "no part R9"}),
        _envelope(Answer.YES, _judged(kept=True, board="/work/proposals/other.kicad_pcb")),
        _envelope(Answer.NO, _judged(kept=True, moves=(R2,))),
        _envelope(Answer.YES, _judged(kept=False, moves=(R2,))),
        _envelope(Answer.YES, _judged(kept=True, moves=(R2, R1))),
    ]
    calls = journal_calls(envelopes, Path(COPY))
    assert calls.judged == 7, "every call but the one on another file"
    assert calls.kept == (ChangeCall(moves=(R1,)), ChangeCall(moves=(R2, R1)))


def test_a_journal_without_a_judged_call_keeps_nothing() -> None:
    calls = journal_calls([], Path(COPY))
    assert (calls.judged, calls.kept) == (0, ())


def test_without_a_cap_of_its_own_the_review_takes_the_configured_one_and_its_own_cap_wins() -> None:
    configured = LlmSettings(max_usd=3.0)
    request = review_request(ReviewPlacementInput(roles="r.toml", llm_model="sonnet"), llm=configured)
    assert (request.roles_file, request.settings.model, request.settings.max_usd) == ("r.toml", "sonnet", 3.0)
    assert review_request(ReviewPlacementInput(llm_max_usd=0.5), llm=configured).settings.max_usd == 0.5


def _board(tmp_path: Path) -> Path:
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 30, 30, pad("1", 0, 0, "A"))))
    return pcb


def _refused(tmp_path: Path, board_file: Path, roles: str | None, error: type[Exception], match: str) -> None:
    """The review of ``board_file`` is refused with ``error`` before anything is built, staged or claimed.

    ``PATH`` holds no ``claude``, so a refusal that came too late is refused for that instead.
    """
    before = sorted(path.name for path in tmp_path.iterdir())
    settings = KrtSettings(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(error, match=match):
        review_placement(board_file, ReviewRequest(roles_file=roles), settings=settings)
    assert sorted(path.name for path in tmp_path.iterdir()) == before, "nothing is built or claimed"


@pytest.fixture(autouse=True)
def _no_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))


def test_a_missing_board_or_roles_file_is_refused_before_anything_else(tmp_path: Path) -> None:
    _refused(tmp_path, tmp_path / "gone.kicad_pcb", None, InputError, "board .* does not exist")
    _refused(tmp_path, _board(tmp_path), str(tmp_path / "gone.toml"), InputError, "roles file .* does not exist")


def test_a_roles_file_that_does_not_read_as_roles_is_refused_before_the_agent_starts(tmp_path: Path) -> None:
    roles = tmp_path / "roles.toml"
    roles.write_text("heat_parts = 3\n", encoding="utf-8")
    _refused(tmp_path, _board(tmp_path), str(roles), RolesFileError, "heat_parts")


def test_without_claude_on_path_the_review_is_refused_before_the_router_is_built_or_a_folder_claimed(
    tmp_path: Path,
) -> None:
    _refused(tmp_path, _board(tmp_path), None, ToolMissingError, "claude")


@pytest.mark.parametrize(("roles", "error"), [(None, "InputError"), ("heat_parts = 3\n", "RolesFileError")])
def test_the_cli_answers_exit_2_naming_the_refusal_of_its_board_or_its_roles_file(
    tmp_path: Path, roles: str | None, error: str
) -> None:
    args = ["board", "review-placement", str(tmp_path / "gone.kicad_pcb"), "--json-bare"]
    if roles is not None:
        (tmp_path / "roles.toml").write_text(roles, encoding="utf-8")
        args = [
            "board",
            "review-placement",
            str(_board(tmp_path)),
            "--roles",
            str(tmp_path / "roles.toml"),
            "--json-bare",
        ]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["type"] == error
```

`tests/test_placement_review_kicad.py` (new file; a stand-in agent running the real `judge-moves`, kicad-cli
renders, the stand-in router build):

```python
"""``board review-placement`` end to end with a stand-in agent: real judge-moves calls, a real re-judge, kicad-cli.

The agent is a script started through this interpreter. It does what a real agent's commands would: it writes move
lists under ``proposals/`` and runs the real ``kicad-skill board judge-moves`` on its copy, which journals each call
where the review reads it. It also does what a fenced agent cannot (forge a journal line, write the copy directly),
to show the review trusts neither. The board is board_fixtures' ring of four stock resistors, unrouted: R1 (10, 10),
R2 (25, 22), R3 (10, 34), R4 (40, 40). Its roles file puts all four in one block, which costs one lint warning, so
the key shows whether the roles reached the judge: (0, 0, 1, 2, 111.67). The router build is the stand-in, which has
no label tool, so the label step reports that it did not finish.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints, ring_board
from click.testing import CliRunner
from krt_fixtures import fake_build
from role_fixtures import filled

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.runner import ToolError
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_runner import AgentSettings
from kicad_skill.adapters.operations.placement_review import ReviewData, ReviewRequest, review_placement
from kicad_skill.adapters.operations.proposal import (
    MAX_CHANGE_CALLS,
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    RENDER_AFTER,
    RENDER_BEFORE,
    changed_inputs,
    read_proposal,
)
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove, apply_moves

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.operations.results import Outcome

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

NOW = datetime(2026, 12, 8, 11, 22, 33, tzinfo=timezone(timedelta(hours=1)))
FOLDER = "p.review-20261208-112233"
ROLES = '[blocks]\nR1 = "ring"\nR2 = "ring"\nR3 = "ring"\nR4 = "ring"\n'

#: R4 10 mm left and up: crossings 2, airwires 87.63 mm. Then R3 10 mm right, its caps (none) left: 72.47 mm.
Moves = list[dict[str, object]]

R4_IN: Moves = [{"reference": "R4", "shift": [-10, -10]}]
R3_IN: Moves = [{"reference": "R3", "shift": [10, 0], "caps_along": False}]
#: R2 20 mm down: a third crossing, so never better.
R2_DOWN: Moves = [{"reference": "R2", "shift": [0, 20]}]

RESULT = {"type": "result", "result": "done", "num_turns": 2, "total_cost_usd": 0.5}

_PRELUDE = [
    "import json, os, pathlib, shutil, subprocess, sys, time",
    "roles = ['--roles', 'roles.toml'] if pathlib.Path('roles.toml').exists() else []",
    "def judge(board, moves, name):",
    "    pathlib.Path('proposals', name).write_text(json.dumps(moves))",
    "    args = ['kicad-skill', 'board', 'judge-moves', board, '--moves', f'proposals/{name}', *roles, '--json']",
    "    subprocess.run(args, check=False, capture_output=True)",
]


def _judge(moves: Moves, name: str, *, board: str = "p.kicad_pcb") -> str:
    """The agent's line judging ``moves`` (written to ``proposals/<name>``) on ``board``."""
    return f"judge({board!r}, {moves!r}, {name!r})"


def _judge_elsewhere(moves: Moves, name: str) -> str:
    """The agent's lines judging ``moves`` on a copy of its copy that it made under ``proposals/``."""
    return "shutil.copyfile('p.kicad_pcb', 'proposals/other.kicad_pcb')\n" + _judge(
        moves, name, board="proposals/other.kicad_pcb"
    )


def _forge(moves: Moves) -> str:
    """The agent's line appending a journal line that claims ``moves`` were judged on the copy and kept."""
    key = {
        "refused": 0,
        "lint_errors": 0,
        "lint_warnings": 0,
        "crossings": 0,
        "airwire_mm": 1.0,
        "key": [0, 0, 0, 0, 1],
    }
    data = {
        "board": "<copy>",
        "routed": False,
        "requested": moves,
        "moved": [move["reference"] for move in moves],
        "misfits": [],
        "before": key,
        "after": key,
        "moves": None,
        "kept": True,
        "seconds": 0.1,
    }
    line = json.dumps({"ok": True, "command": "board judge-moves", "answer": "yes", "data": data, "skipped": []})
    copy = "str(pathlib.Path('p.kicad_pcb').resolve())"
    return f"open(os.environ[{JOURNAL_VARIABLE!r}], 'a').write({line!r}.replace('<copy>', {copy}) + '\\n')"


def _stand_in(tmp_path: Path, lines: list[str]) -> tuple[str, ...]:
    """An agent that marks that it started, runs ``lines`` in its folder, and ends with a result event."""
    marker = f"pathlib.Path({str(tmp_path / 'started')!r}).write_text('yes')"
    body = [*_PRELUDE, marker, *lines, f"print(json.dumps({RESULT!r}))"]
    script = tmp_path / "agent.py"
    script.write_text("\n".join(body) + "\n", encoding="utf-8")
    return (sys.executable, str(script))


def _ring(tmp_path: Path, *, outline: bool = False) -> Path:
    """The ring board and its roles file under ``tmp_path/board``; with ``outline``, a project file and the ``place``
    pour outline a place-auto run would have drawn for a ground net GND."""
    pcb = ring_board(tmp_path / "board" / "p.kicad_pcb")
    (pcb.parent / "roles.toml").write_text(ROLES, encoding="utf-8")
    if outline:
        head, tail = pcb.read_text(encoding="utf-8").rsplit(")", 1)
        pcb.write_text(f"{head}{filled('F.Cu', net='GND', name='place GND')}\n){tail}", encoding="utf-8")
        pcb.with_suffix(".kicad_pro").write_text("{}\n", encoding="utf-8")
    return pcb


def _review(
    tmp_path: Path, lines: list[str], *, timeout: float = 600.0, agent: tuple[str, ...] | None = None
) -> tuple[Path, Outcome]:
    """The ring board reviewed by a stand-in running ``lines`` (or by ``agent``), unless ``_ring`` laid one already."""
    pcb = tmp_path / "board" / "p.kicad_pcb"
    pcb = pcb if pcb.is_file() else _ring(tmp_path)
    settings = AgentSettings(agent=agent or _stand_in(tmp_path, lines), timeout=timeout)
    request = ReviewRequest(roles_file=str(pcb.parent / "roles.toml"), settings=settings)
    return pcb, review_placement(pcb, request, settings=fake_build(tmp_path / "cache"), now=lambda: NOW)


def _data(outcome: Outcome) -> ReviewData:
    assert isinstance(outcome.data, ReviewData), outcome.data
    return outcome.data


def test_the_kept_calls_judged_better_again_are_proposed_beside_the_board_and_the_board_is_not_written(
    tmp_path: Path,
) -> None:
    given = _ring(tmp_path, outline=True).read_bytes()
    lines = [_judge(R4_IN, "a.json"), _judge(R2_DOWN, "b.json"), _judge_elsewhere(R2_DOWN, "c.json")]
    board, outcome = _review(tmp_path, [*lines, _judge(R3_IN, "d.json")])
    data = _data(outcome)
    assert board.read_bytes() == given, "the board is never written"
    assert (outcome.answer.value, data.proposal) == ("yes", str(board.parent / FOLDER))
    assert (data.judged, data.kept, data.proposed, data.routed) == (3, 2, 2, False)
    assert data.before is not None
    assert [key.key for key in (data.before, *data.cumulative)] == [
        [0, 0, 1, 2, 111.67],
        [0, 0, 1, 2, 87.63],
        [0, 0, 1, 2, 72.47],
    ]
    assert data.after == data.cumulative[-1]
    assert (data.run.cost_usd, data.run.turns, data.run.timed_out) == (0.5, 2, False)
    assert data.labels is not None and data.labels.log, "the stand-in build has no label tool"
    assert data.stale_outlines == ["GND"]
    folder = board.parent / FOLDER
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [PROPOSAL_CHANGES, PROPOSAL_REPORT, board.name, RENDER_BEFORE, RENDER_AFTER]
    )
    assert json.loads((folder / PROPOSAL_CHANGES).read_text(encoding="utf-8")) == [
        {"moves": [{"reference": "R4", "shift": [-10.0, -10.0], "rotate": 0.0, "caps_along": True}]},
        {"moves": [{"reference": "R3", "shift": [10.0, 0.0], "rotate": 0.0, "caps_along": False}]},
    ]
    judged = read_board((folder / board.name).read_text(encoding="utf-8"))
    assert {fp.reference: (fp.position.x, fp.position.y) for fp in judged.footprints} == {
        "R1": (10.0, 10.0),
        "R2": (25.0, 22.0),
        "R3": (20.0, 34.0),
        "R4": (30.0, 30.0),
    }
    proposal = read_proposal(folder)
    assert [entry.name for entry in proposal.report.inputs] == ["p.kicad_pcb", "p.kicad_pro", "roles.toml"]
    assert proposal.report.stale_outlines == ("GND",)
    assert (proposal.report.created, proposal.report.model, proposal.trimmed) == (NOW, "opus", False)
    assert proposal.report.cumulative == tuple(data.cumulative)
    assert changed_inputs(proposal, board.parent) == []
    (board.parent / "roles.toml").write_text(ROLES + "\n", encoding="utf-8")
    assert changed_inputs(proposal, board.parent) == ["roles.toml"]


def test_with_no_kept_call_the_answer_is_no_nothing_is_written_and_a_copy_changed_otherwise_counts_for_nothing(
    tmp_path: Path,
) -> None:
    given = ring_board(tmp_path / "given" / "p.kicad_pcb").read_text(encoding="utf-8")
    moved = apply_moves(given, (PartMove("R4", shift=(-10, -10)),), caps={}).text
    write_copy = f"pathlib.Path('p.kicad_pcb').write_text({moved!r})"
    board, outcome = _review(tmp_path, [_judge(R2_DOWN, "a.json"), write_copy])
    data = _data(outcome)
    assert (outcome.answer.value, data.proposal, data.judged, data.kept, data.proposed) == ("no", None, 1, 0, 0)
    assert (data.before, data.after, data.cumulative, data.labels) == (None, None, [], None)
    assert data.run.cost_usd == 0.5, "the run is reported when nothing is proposed"
    assert sorted(p.name for p in board.parent.iterdir()) == ["p.kicad_pcb", "roles.toml"]


def test_a_kept_call_the_judge_does_not_keep_again_ends_the_proposal_there(tmp_path: Path) -> None:
    board, outcome = _review(tmp_path, [_judge(R4_IN, "a.json"), _forge(R2_DOWN), _judge(R3_IN, "b.json")])
    data = _data(outcome)
    assert (outcome.answer.value, data.kept, data.proposed) == ("yes", 3, 1)
    changes = json.loads((board.parent / FOLDER / PROPOSAL_CHANGES).read_text(encoding="utf-8"))
    assert [call["moves"][0]["reference"] for call in changes] == ["R4"]


def test_a_forged_first_call_leaves_nothing_to_propose(tmp_path: Path) -> None:
    board, outcome = _review(tmp_path, [_forge(R2_DOWN), _judge(R4_IN, "a.json")])
    data = _data(outcome)
    assert (outcome.answer.value, data.kept, data.proposed, data.proposal) == ("no", 2, 0, None)
    assert not (board.parent / FOLDER).exists()


def test_a_run_cut_off_at_its_timeout_proposes_what_its_journal_held_by_then(tmp_path: Path) -> None:
    board, outcome = _review(tmp_path, [_judge(R4_IN, "a.json"), "time.sleep(600)"], timeout=10.0)
    data = _data(outcome)
    assert (outcome.answer.value, data.run.timed_out, data.proposed) == ("yes", True, 1)
    assert read_proposal(board.parent / FOLDER).report.run.timed_out is True


def test_no_more_kept_calls_than_a_change_list_holds_are_judged_again_or_proposed(tmp_path: Path) -> None:
    step: Moves = [{"reference": "R4", "shift": [-0.3, -0.3]}]
    _, outcome = _review(tmp_path, [_forge(step)] * (MAX_CHANGE_CALLS + 1))
    data = _data(outcome)
    assert (outcome.answer.value, data.kept, data.proposed) == ("yes", MAX_CHANGE_CALLS + 1, MAX_CHANGE_CALLS)


def test_a_review_that_fails_after_claiming_its_folder_leaves_no_folder_behind(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="cannot start"):
        _review(tmp_path, [], agent=(str(tmp_path / "no-such-agent"),))
    assert sorted(p.name for p in (tmp_path / "board").iterdir()) == ["p.kicad_pcb", "roles.toml"]


def test_a_second_review_in_the_same_second_is_refused_before_its_agent_starts(tmp_path: Path) -> None:
    (tmp_path / "board" / FOLDER).mkdir(parents=True)
    with pytest.raises(InputError, match="exists already"):
        _review(tmp_path, [_judge(R4_IN, "a.json")])
    assert not (tmp_path / "started").exists(), "the agent never started"
    assert list((tmp_path / "board" / FOLDER).iterdir()) == []


def claude_on_path(folder: Path) -> str:
    """A ``PATH`` starting with ``folder``, where a stand-in ``claude`` that judges nothing and ends at once is put."""
    claude = folder / "claude"
    folder.mkdir(parents=True, exist_ok=True)
    claude.write_text(f"#!{sys.executable}\nprint({json.dumps(json.dumps(RESULT))})\n", encoding="utf-8")
    claude.chmod(0o755)
    return os.pathsep.join([str(folder), os.environ.get("PATH", "")])


def test_the_cli_exits_1_with_answer_no_when_the_agent_finds_nothing_better(tmp_path: Path) -> None:
    pcb = ring_board(tmp_path / "board" / "p.kicad_pcb")
    fake_build(tmp_path / "cache")
    env = {"PATH": claude_on_path(tmp_path / "bin"), "KICAD_SKILL___KRT__CACHE_DIR": str(tmp_path / "cache")}
    result = CliRunner(env=env).invoke(cli, ["board", "review-placement", str(pcb), "--json"], obj=build_testing)
    assert result.exit_code == 1, result.output
    envelope = json.loads(result.stdout)
    assert (envelope["command"], envelope["answer"], envelope["data"]["proposal"]) == (
        "board review-placement",
        "no",
        None,
    )
    assert sorted(p.name for p in pcb.parent.iterdir()) == ["p.kicad_pcb"]
```

In `tests/test_mcp_kicad.py`, replace:

```python
from test_route_operation import routed_board_file
```

with:

```python
from test_placement_review_kicad import claude_on_path
from test_route_operation import routed_board_file
```

In `tests/test_mcp_kicad.py`, replace:

```text
        ToolCall("board_nearest_fit", {"board": str(small), "reference": "R2", "x": 30, "y": 30}),
    ]
```

with:

```text
        ToolCall("board_nearest_fit", {"board": str(small), "reference": "R2", "x": 30, "y": 30}),
        ToolCall("board_review_placement", {"board": str(small)}),
    ]
```

In `tests/test_mcp_kicad.py`, replace:

```text
    env = {"KICAD_SKILL___KRT__CACHE_DIR": str(cache)}
```

with:

```text
    env = {"KICAD_SKILL___KRT__CACHE_DIR": str(cache), "PATH": claude_on_path(tmp_path / "bin")}
```

In `tests/test_mcp_kicad.py`, replace:

```text
    _assert_repair_reads(by_call, tmp_path)
```

with:

```text
    _assert_repair_reads(by_call, tmp_path)
    reviewed = by_call["board_review_placement"].envelope
    assert (reviewed["answer"], reviewed["data"]["judged"], reviewed["data"]["proposal"]) == ("no", 0, None)
    assert not any(path.name.startswith("p.review-") for path in small.parent.iterdir())
```

In `tests/test_board_judge.py`, replace:

```python
from kicad_skill.adapters.operations.routing_inputs import Keep
```

with:

```python
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput
```

In `tests/test_board_judge.py`, replace:

```text
def test_a_key_equal_to_the_one_before_is_not_better_and_nothing_is_written(tmp_path: Path) -> None:
```

with:

```text
def test_the_moves_are_reported_as_the_call_named_them_for_the_review_to_take_from_the_journal(
    tmp_path: Path,
) -> None:
    moves = [{"reference": "R2", "shift": [-10, -20], "rotate": 90, "caps_along": False}]
    _, data = _judge(_copy(tmp_path, *CROSSED), _request(tmp_path, moves))
    assert data.requested == [PartMoveInput(reference="R2", shift=(-10.0, -20.0), rotate=90.0, caps_along=False)]


def test_a_key_equal_to_the_one_before_is_not_better_and_nothing_is_written(tmp_path: Path) -> None:
```

In `tests/test_board_judge_kicad.py`, replace:

```python
from kicad_skill.adapters.operations.routing_inputs import Keep
```

with:

```python
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput
```

In `tests/test_board_judge_kicad.py`, replace:

```text
    assert (data.routed, data.before, data.after, data.moved, data.misfits) == (True, None, None, ["R2"], [])
```

with:

```text
    assert (data.routed, data.before, data.after, data.moved, data.misfits) == (True, None, None, ["R2"], [])
    assert data.requested == [PartMoveInput(reference="R2", shift=(0.0, 5.0))]
```

- [ ] **Step 2: Run the tests to see them fail**

Run each file on its own (a collection error stops the others):

- `.venv/bin/python -m pytest tests/test_placement_review.py -q`, `tests/test_placement_review_kicad.py` and
  `tests/test_mcp_kicad.py`: collection error `ModuleNotFoundError: No module named
  'kicad_skill.adapters.operations.placement_review'` (the MCP module imports the KiCad test's helper)
- `.venv/bin/python -m pytest tests/test_board_judge.py tests/test_board_judge_kicad.py -q`: the two new
  assertions fail with `AttributeError: 'JudgeData' object has no attribute 'requested'`

The assertion-level RED is the battery of Step 5.

- [ ] **Step 3: Implement**

`src/kicad_skill/adapters/operations/placement_review.py` (new file):

```python
"""``board review-placement``: Claude Code, run headless, reviews a board's placement and leaves a proposal beside it.

The agent works on a copy of the board, staged with its project files, the roles file and the placement rules page
in a folder of its own (:func:`~kicad_skill.adapters.operations.llm_runner.agent_workspace`); it never learns where
the board is. It reads the copy with ``board problems``, ``board area`` and ``board nearest-fit`` and judges each
list of part moves it proposes with ``board judge-moves``, which writes the copy only when the moves made it better.
Its fence (:func:`agent_rules`): Bash only for those four commands and ``--help``, writes only under ``proposals/``.

What the agent says decides nothing. The change list is read from the journal the commands write, outside the
agent's reach (:func:`journal_calls`): every ``board judge-moves`` call on the copy that its judge kept, in order,
each with the moves it judged. A call on another file, a refused or failed one, and any change to the copy made
some other way do not count. That list is then judged again here, call by call, on a fresh copy of the board as
given, by the same judge (:func:`~kicad_skill.adapters.operations.board_judge.judge_board_moves`): the calls that
come out better again, up to the first that does not, are the proposal. Each such call made the board better than
the call before left it, so a list of one call or more is better than the board as given; with none, no proposal is
written and the answer is ``no``. Otherwise the proposal folder (:mod:`~kicad_skill.adapters.operations.proposal`)
is written beside the board and the answer is ``yes``. The board itself is never written: ``board apply-review``
writes it once the user has looked.

On an unrouted board the moved parts' reference labels are placed again before the judged board is stored, as
``board apply-moves`` places them on a routed one (a routed board's are placed by each judged call already). The
ground pour outlines a ``place-auto`` run drew stay as they were on an unrouted board, and ``route all`` pours a
ground as its outline is drawn, so the report names each ground whose ``place`` outline the proposal carries
unchanged; a routed board's judge traces them again.

A run stopped at its timeout or its cost cap is judged on what its journal holds by then. Everything that can
refuse the review is checked before the agent starts: the board, the roles file, ``claude``, ``kicad-skill``,
``kicad-cli``, the router build (provisioned, so the label step and a routed judge find it), and the proposal
folder, created first so no second review of the board can take its name.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from kicad_skill.adapters.claude_code.rules import RULES_PAGE, placement_rules
from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.labels import place_labels
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.krt.router import PROJECT_SUFFIXES
from kicad_skill.adapters.operations.board_judge import JudgeData, PlacementKeyData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import moves_request
from kicad_skill.adapters.operations.board_score import MoveScore
from kicad_skill.adapters.operations.inputs import existing_file
from kicad_skill.adapters.operations.llm_runner import (
    PROPOSALS,
    AgentRunData,
    AgentSettings,
    JournalEnvelope,
    agent_ready,
    agent_workspace,
    fence,
    review_with_llm,
)
from kicad_skill.adapters.operations.place_auto import LabelData
from kicad_skill.adapters.operations.proposal import (
    MAX_CHANGE_CALLS,
    ChangeCall,
    InputFile,
    ProposalReport,
    ReviewedBoard,
    changes_digest,
    file_sha256,
    input_name,
    proposal_folder,
    write_proposal,
)
from kicad_skill.adapters.operations.results import Answer, Outcome
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import MovesInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import labels_to_place
from kicad_skill.domain.pcb.placement_key import is_routed
from kicad_skill.domain.pcb.roles import given_roles_from_toml
from kicad_skill.domain.pcb.zones import remove_named
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.llm_config import LlmSettings
    from kicad_skill.adapters.operations.routing_inputs import ReviewPlacementInput

__all__ = [
    "JUDGE_COMMAND",
    "READING_VERBS",
    "JournalCalls",
    "ReviewData",
    "ReviewRequest",
    "agent_rules",
    "journal_calls",
    "review_brief",
    "review_placement",
    "review_request",
]

_COMMAND = "board review-placement"

#: The agent's judging command, as its envelope names it.
JUDGE_COMMAND = "board judge-moves"

#: The board commands the agent may run besides its judge; each only reads the copy.
READING_VERBS = ("problems", "area", "nearest-fit")

#: The roles file's name in the agent's folder.
ROLES_NAME = "roles.toml"

_BRIEF = """You review the placement of a KiCad board with the `kicad-skill` command line. You work in the current \
folder, which holds everything you need; shell commands other than `kicad-skill board ...` and `--help` are blocked. \
The board is `{board}`, a copy made for you{roles_clause}. First read the placement rules in `{rules}`, in this \
folder. Then run `kicad-skill board problems {board}{roles} --json`. Look at a place with `kicad-skill board area \
{board} --x X --y Y{roles} --render PNG --json` and read the PNG; find free spots with `kicad-skill board \
nearest-fit`. To try a change, write a JSON list of part moves (`[{{"reference": "R1", "rotate": 90, "shift": [0, \
-4]}}]`) to a new file in `{proposals}/` and judge it with `kicad-skill board judge-moves {board} --moves \
{proposals}/<file>.json{roles} --json`: the copy is written only when the moves make the placement better \
(`data.kept`, with `data.before` and `data.after`), and the kept calls, in order, are what you propose. Keep going \
while you find moves that make it better; stop when you find none. The copy changes only through \
`kicad-skill board judge-moves`: change no file in any other way. Report every judged call (the file you sent and \
whether it was kept) and why you made it.
Write the JSON files you send, and nothing else, in `{proposals}/`."""


@dataclass(frozen=True)
class ReviewRequest:
    """How the review runs.

    Attributes:
        roles_file: a ``roles.toml`` naming grounds, heat parts and blocks the board alone does not show.
        settings: how the agent runs: model, cost cap, timeout and agent program.
    """

    roles_file: str | None
    settings: AgentSettings = field(default_factory=AgentSettings)


@dataclass(frozen=True)
class JournalCalls:
    """The agent's ``board judge-moves`` calls on its copy, as the journal holds them.

    Attributes:
        judged: how many calls the journal holds that did not name another file, kept or not.
        kept: the calls its judge kept, in order, each with the moves it judged.
    """

    judged: int
    kept: tuple[ChangeCall, ...]


class ReviewData(BaseModel, frozen=True):
    """What the review did.

    Attributes:
        board: the board reviewed; it is never written.
        routed: whether it held a track or a via, so it was judged routed.
        model: the model the agent ran on.
        judged: the agent's ``board judge-moves`` calls on its copy.
        kept: those its judge kept.
        proposed: the calls of the proposal: the kept ones judged better again here, in order, up to the first that
            was not, at most :data:`~kicad_skill.adapters.operations.proposal.MAX_CHANGE_CALLS`.
        before: the board's key as given; ``None`` when no call was proposed.
        after: the key after the last proposed call; ``None`` when none was.
        cumulative: the key after each proposed call, in order.
        labels: the reference labels placed on an unrouted board's stored copy; ``None`` when none were placed.
        stale_outlines: ground nets whose ``place`` pour outline the proposal carries unchanged.
        proposal: the proposal folder; ``None`` when none was written.
        run: how the agent's run went: its calls, denials, cost, turns, and whether it was cut off.
        seconds: wall time.
    """

    board: str
    routed: bool
    model: str
    judged: int
    kept: int
    proposed: int
    before: PlacementKeyData | MoveScore | None
    after: PlacementKeyData | MoveScore | None
    cumulative: list[PlacementKeyData | MoveScore]
    labels: LabelData | None
    stale_outlines: list[str]
    proposal: str | None
    run: AgentRunData
    seconds: float


def review_request(args: ReviewPlacementInput, *, llm: LlmSettings) -> ReviewRequest:
    """The request from the CLI's or the MCP tool's arguments; ``llm``'s cap applies unless ``args`` names one."""
    cap = llm.max_usd if args.llm_max_usd is None else args.llm_max_usd
    return ReviewRequest(roles_file=args.roles, settings=AgentSettings(model=args.llm_model, max_usd=cap))


def review_brief(board: str, *, roles: str | None, rules: str) -> str:
    """The agent's brief with its own paths: the board copy, its roles file, the rules page."""
    return _BRIEF.format(
        board=board,
        roles="" if roles is None else f" --roles {roles}",
        roles_clause="" if roles is None else f", with its roles file `{roles}`",
        rules=rules,
        proposals=PROPOSALS,
    )


def agent_rules() -> tuple[str, ...]:
    """The agent's permission rules: a Bash rule per board command it may run, the board help, the runner's."""
    verbs = (*READING_VERBS, "judge-moves")
    return fence((*(f"Bash(kicad-skill board {verb} *)" for verb in verbs), "Bash(kicad-skill board --help)"))


def journal_calls(envelopes: Sequence[JournalEnvelope], copy: Path) -> JournalCalls:
    """The ``board judge-moves`` calls on ``copy`` (a resolved path) among ``envelopes``, and those its judge kept.

    A kept call answered yes with :class:`~kicad_skill.adapters.operations.board_judge.JudgeData` saying so. A
    refused call (its data a ``RefusedData``), one that could not run and one whose data does not read as
    ``JudgeData`` are judged but not kept. A call whose data names another file, such as a board the agent wrote
    under ``proposals/``, is not counted at all.
    """
    judged = 0
    kept: list[ChangeCall] = []
    for envelope in envelopes:
        try:
            data = JudgeData.model_validate(envelope.data)
        except ValidationError:
            data = None
        if data is not None and data.board != str(copy):
            continue
        judged += 1
        if data is not None and data.kept and envelope.answer is Answer.YES:
            kept.append(ChangeCall(moves=tuple(data.requested)))
    return JournalCalls(judged=judged, kept=tuple(kept))


@dataclass(frozen=True)
class _Given:
    """The board and the roles file as the review read them once, and every input file hashed as read."""

    pcb: Path
    text: str
    roles: bytes | None
    order: OrderRequest
    inputs: tuple[InputFile, ...]


@dataclass(frozen=True)
class _Judged:
    """The proposed calls judged again, the key before them and after each, the parts moved and the board left."""

    calls: tuple[ChangeCall, ...] = ()
    before: PlacementKeyData | MoveScore | None = None
    cumulative: tuple[PlacementKeyData | MoveScore, ...] = ()
    moved: tuple[str, ...] = ()
    text: str = ""


@dataclass(frozen=True)
class _Review:
    """One review before its proposal is written: the agent's run, its calls, and their judging here."""

    run: AgentRunData
    calls: JournalCalls
    judged: _Judged
    routed: bool
    labels: LabelData | None
    stored: str


def _local_now() -> datetime:
    return datetime.now().astimezone()


def review_placement(
    board: str | Path,
    request: ReviewRequest,
    *,
    settings: KrtSettings,
    now: Callable[[], datetime] = _local_now,
) -> Outcome:
    """Let the agent review ``board``'s placement and write a proposal beside it when its moves make it better.

    Args:
        board: the board; it is read, never written.
        request: the roles file and how the agent runs.
        settings: the router build, which places the moved parts' labels and judges a routed board.
        now: the clock the proposal folder and the report are stamped with.

    Returns:
        ``yes`` with the proposal folder in ``data.proposal`` when a proposal was written, else ``no``.

    Raises:
        InputError: ``board`` or the roles file is missing, or the proposal folder exists already or cannot be
            created.
        RolesFileError: the roles file is not TOML or names a role that does not exist.
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter or in its scripts folder, is
            missing; or a tool the router build needs.
        KicadCliError: kicad-cli is missing, or failed drawing the board or judging a routed one.
        KrtSourceError, KrtBuildError, ToolError, ReportError: the router could not be built or run.
    """
    started = time.monotonic()
    given = _given(board, request.roles_file)
    agent_ready(request.settings)
    find_kicad_cli()
    installation = provision(settings).installation
    created = now()
    folder = proposal_folder(given.pcb, created)
    try:
        review = _review(given, request, settings=settings, installation=installation)
        if not review.judged.calls or review.judged.before is None:
            shutil.rmtree(folder)
            data = _data(given, request, review, proposal=None, started=started)
            return Outcome(command=_COMMAND, answer=Answer.NO, data=data)
        report = ProposalReport(
            board=given.pcb.name,
            inputs=given.inputs,
            routed=review.routed,
            before=review.judged.before,
            after=review.judged.cumulative[-1],
            cumulative=review.judged.cumulative,
            stale_outlines=tuple(_stale_outlines(review)),
            changes_sha256=changes_digest(review.judged.calls),
            run=review.run,
            model=request.settings.model,
            created=created,
        )
        reviewed = ReviewedBoard(path=given.pcb, before=given.text, judged=review.stored)
        write_proposal(folder, report=report, changes=review.judged.calls, board=reviewed)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    data = _data(given, request, review, proposal=folder, started=started)
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data)


def _given(board: str | Path, roles_file: str | None) -> _Given:
    """The board and the roles file read once and checked, every input file hashed as it was read.

    Raises:
        InputError: the board or the roles file is missing or of the wrong kind.
        RolesFileError: the roles file does not read as roles.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    content = pcb.read_bytes()
    projects = [pcb.with_suffix(suffix) for suffix in PROJECT_SUFFIXES if suffix != pcb.suffix]
    inputs = [InputFile(name=pcb.name, sha256=hashlib.sha256(content).hexdigest())]
    inputs += [InputFile(name=p.name, sha256=file_sha256(p)) for p in projects if p.is_file()]
    roles = None
    order = OrderRequest()
    if roles_file is not None:
        path = existing_file(roles_file, suffixes=(".toml",), role="roles file")
        roles = path.read_bytes()
        order = OrderRequest(given=given_roles_from_toml(_decoded(roles)))
        inputs.append(InputFile(name=input_name(path, pcb.parent), sha256=hashlib.sha256(roles).hexdigest()))
    return _Given(pcb=pcb, text=_decoded(content), roles=roles, order=order, inputs=tuple(inputs))


def _decoded(content: bytes) -> str:
    """``content`` as every command reads a file: UTF-8, each line end read as ``\\n``."""
    return io.TextIOWrapper(io.BytesIO(content), encoding="utf-8").read()


def _review(given: _Given, request: ReviewRequest, *, settings: KrtSettings, installation: KrtInstallation) -> _Review:
    """Run the agent, judge its kept calls again on a fresh copy, and place an unrouted board's moved labels."""
    run, calls = _run_agent(given, request)
    judged = _judge_again(given, calls.kept[:MAX_CHANGE_CALLS], settings=settings)
    routed = is_routed(read_board(given.text))
    labels, stored = (None, judged.text) if routed else _labelled(installation, judged)
    return _Review(run=run, calls=calls, judged=judged, routed=routed, labels=labels, stored=stored)


def _run_agent(given: _Given, request: ReviewRequest) -> tuple[AgentRunData, JournalCalls]:
    """Stage the copy, the roles file and the rules page, run the agent on them, and read its calls back."""
    with agent_workspace() as workspace:
        staged = stage_board(given.pcb, workspace.folder, given.text)
        roles = None
        if given.roles is not None:
            (workspace.folder / ROLES_NAME).write_bytes(given.roles)
            roles = ROLES_NAME
        (workspace.folder / RULES_PAGE).write_text(placement_rules(), encoding="utf-8")
        run = review_with_llm(
            workspace,
            prompt=review_brief(staged.name, roles=roles, rules=RULES_PAGE),
            allowed=agent_rules(),
            settings=request.settings,
            commands=(JUDGE_COMMAND,),
        )
        return run.data, journal_calls(run.envelopes, staged.resolve())


def _judge_again(given: _Given, calls: Sequence[ChangeCall], *, settings: KrtSettings) -> _Judged:
    """Judge ``calls`` again in order on a fresh copy of the board as given, up to the first not judged better."""
    if not calls:
        return _Judged(text=given.text)
    kept: list[ChangeCall] = []
    keys: list[PlacementKeyData | MoveScore] = []
    before: PlacementKeyData | MoveScore | None = None
    moved: dict[str, None] = {}
    with agent_workspace() as workspace:
        staged = stage_board(given.pcb, workspace.folder, given.text)
        for call in calls:
            request = replace(moves_request(MovesInput(moves=call.moves)), order=given.order)
            data = judge_board_moves(staged, request, settings=settings).data
            if not isinstance(data, JudgeData) or not data.kept:
                break
            first, last = _keys(data)
            before = first if before is None else before
            keys.append(last)
            kept.append(call)
            moved.update(dict.fromkeys(data.moved))
        text = read_text(staged)
    return _Judged(calls=tuple(kept), before=before, cumulative=tuple(keys), moved=tuple(moved), text=text)


def _keys(data: JudgeData) -> tuple[PlacementKeyData | MoveScore, PlacementKeyData | MoveScore]:
    """A kept call's key before and after: an unrouted copy's placement keys, a routed copy's routed ones."""
    if data.moves is not None and data.moves.after is not None:
        return data.moves.before, data.moves.after
    if data.before is None or data.after is None:
        raise ValueError(f"{JUDGE_COMMAND} kept a call without its keys")
    return data.before, data.after


def _labelled(installation: KrtInstallation, judged: _Judged) -> tuple[LabelData | None, str]:
    """The unrouted judged board with its moved parts' labels placed again, and the label run.

    With no call proposed nothing moved and the board is as given. A label run that did not finish leaves the board
    as judged and says so in its ``log``.
    """
    if not judged.calls:
        return None, judged.text
    run = place_labels(installation, judged.text, refs=labels_to_place(judged.text, judged.moved))
    labels = LabelData(
        returncode=run.returncode,
        placed=run.placed,
        total=run.total,
        unchanged=list(run.unchanged),
        log="" if run.text is not None else run.log,
    )
    return labels, judged.text if run.text is None else run.text


def _stale_outlines(review: _Review) -> list[str]:
    """The ground nets whose ``place`` pour outline the stored unrouted board carries as place-auto drew it."""
    if review.routed:
        return []
    every = Counter(zone.net for zone in read_board(review.stored).zones)
    bare = Counter(zone.net for zone in read_board(remove_named(review.stored, ["place"])).zones)
    return sorted((every - bare).keys())


def _data(
    given: _Given, request: ReviewRequest, review: _Review, *, proposal: Path | None, started: float
) -> ReviewData:
    """The review's data; without a proposal no key, label or outline is reported."""
    judged = review.judged if proposal is not None else _Judged()
    return ReviewData(
        board=str(given.pcb),
        routed=review.routed,
        model=request.settings.model,
        judged=review.calls.judged,
        kept=len(review.calls.kept),
        proposed=len(judged.calls),
        before=judged.before,
        after=judged.cumulative[-1] if judged.cumulative else None,
        cumulative=list(judged.cumulative),
        labels=review.labels if proposal is not None else None,
        stale_outlines=_stale_outlines(review) if proposal is not None else [],
        proposal=None if proposal is None else str(proposal),
        run=review.run,
        seconds=round(time.monotonic() - started, 1),
    )
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```python
from kicad_skill.adapters.operations.routing_inputs import Keep
```

with:

```python
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```text
        routed: whether the copy held a track or a via, so it was judged routed.
        moved: every part moved, caps included, in the order the moves named them.
```

with:

```text
        routed: whether the copy held a track or a via, so it was judged routed.
        requested: the moves as the call named them, in the shape a moves file holds them: what a review's change
            list takes from the journal.
        moved: every part moved, caps included, in the order the moves named them.
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```text
    board: str
    routed: bool
    moved: list[str]
    misfits: list[str]
    before: PlacementKeyData | None
```

with:

```text
    board: str
    routed: bool
    requested: list[PartMoveInput]
    moved: list[str]
    misfits: list[str]
    before: PlacementKeyData | None
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```text
    data = JudgeData(
        board=str(pcb),
        routed=True,
        moved=moves.moved,
```

with:

```text
    data = JudgeData(
        board=str(pcb),
        routed=True,
        requested=_requested(request),
        moved=moves.moved,
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```text
    data = JudgeData(
        board=str(pcb),
        routed=False,
        moved=list(applied.moved),
```

with:

```text
    data = JudgeData(
        board=str(pcb),
        routed=False,
        requested=_requested(request),
        moved=list(applied.moved),
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```python
def _since(started: float) -> float:
    return round(time.monotonic() - started, 1)
```

with:

```python
def _requested(request: MovesRequest) -> list[PartMoveInput]:
    """The request's moves as a moves file holds them; each came from one, so each fits its shape."""
    return [
        PartMoveInput(reference=move.reference, shift=move.shift, rotate=move.rotate, caps_along=move.caps_along)
        for move in request.moves
    ]


def _since(started: float) -> float:
    return round(time.monotonic() - started, 1)
```

In `src/kicad_skill/adapters/operations/routing_inputs.py`, replace:

```text
    "RepairSearch",
    "RouteRequestInput",
```

with:

```text
    "RepairSearch",
    "ReviewPlacementInput",
    "RouteRequestInput",
```

In `src/kicad_skill/adapters/operations/routing_inputs.py`, replace:

```text
    moves: tuple[PartMoveInput, ...] = Field(min_length=1, max_length=256)
    roles: str | None = Field(default=None, max_length=4096)
    keep: Keep = Keep.BETTER
```

with:

```text
    moves: tuple[PartMoveInput, ...] = Field(min_length=1, max_length=256)
    roles: str | None = Field(default=None, max_length=4096)
    keep: Keep = Keep.BETTER


class ReviewPlacementInput(BaseModel, frozen=True, extra="forbid"):
    """A placement review by Claude Code, as the CLI and the MCP tool take it.

    Attributes:
        roles: a ``roles.toml`` naming the grounds, heat parts and blocks the board alone does not show.
        llm_model: the model the agent runs on.
        llm_max_usd: the most the run may spend, US dollars; ``None`` takes the configured cap (``[llm] max_usd``).
    """

    roles: str | None = Field(default=None, max_length=4096)
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, max_length=64, pattern=_MODEL)
    llm_max_usd: float | None = Field(default=None, gt=0, le=1000)
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```python
from kicad_skill.adapters.operations.placement import move_board_footprint
```

with:

```python
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.placement_review import review_placement, review_request
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    PlaceAutoInput,
    RepairSearch,
    footprint_move,
)
```

with:

```text
    PlaceAutoInput,
    RepairSearch,
    ReviewPlacementInput,
    footprint_move,
)
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    run_operation("board judge-moves", output_mode(json_out=json_out, json_bare=json_bare), action)
```

with:

```text
    run_operation("board judge-moves", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("review-placement", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("board")
@option("--roles", "roles_file", default=None, metavar="FILE", help="A roles.toml naming grounds, heat parts, blocks.")
@option("--llm-model", default=DEFAULT_LLM_MODEL, show_default=True, help="The model the review runs on.")
@option(
    "--llm-max-usd",
    type=float,
    default=None,
    help="The most the review may spend, US dollars; default: llm.max_usd in the configuration (10).",
)
@output_options
def cli_board_review_placement(
    *, board: str, roles_file: str | None, llm_model: str, llm_max_usd: float | None, json_out: bool, json_bare: bool
) -> None:
    """Let Claude Code (the claude command, logged in) review BOARD's placement and propose part moves beside it.

    The agent works on a copy of BOARD and judges each list of moves it proposes with board judge-moves. The calls
    its judge kept are judged again here, in order, on a fresh copy; when they make the placement better, a folder
    <name>.review-<YYYYmmdd-HHMMSS> is written beside BOARD: changes.json (the moves, one list per judged call; delete
    a call to reject it), report.json (keys before, after and after each call, the agent's calls and cost), the
    judged board and before/after pictures. BOARD itself is never written: board apply-review writes it. The answer
    is yes when a proposal was written, no when no move made the placement better.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "review-placement", "notes.txt", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()
    llm_section = _config_section(LLM_SECTION)

    def action() -> Outcome:
        args = ReviewPlacementInput(roles=roles_file, llm_model=llm_model, llm_max_usd=llm_max_usd)
        request = review_request(args, llm=llm_settings(llm_section))
        return review_placement(board, request, settings=settings_from_config(section))

    run_operation("board review-placement", output_mode(json_out=json_out, json_bare=json_bare), action)
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```python
from kicad_skill.adapters.operations.placement import move_board_footprint
```

with:

```python
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.placement_review import review_placement, review_request
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
    PlaceAutoInput,
    RouteRequestInput,
```

with:

```text
    PlaceAutoInput,
    ReviewPlacementInput,
    RouteRequestInput,
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
    "board_place_auto",
    "board_apply_moves",
```

with:

```text
    "board_place_auto",
    "board_review_placement",
    "board_apply_moves",
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
board_place_auto places a whole board with KRT's placer, routes every seed and writes the best;
```

with:

```text
board_place_auto places a whole board with KRT's placer, routes every seed and writes the best;
board_review_placement lets Claude Code propose part moves in a folder beside the board, never writing the board;
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```python
_WRITE_DESIGN = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)
```

with:

```python
_WRITE_DESIGN = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)
_WRITE_NEW = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False)
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```python
PlaceArgs = PlaceAutoInput
```

with:

```python
PlaceArgs = PlaceAutoInput
ReviewArgs = ReviewPlacementInput
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
                request=place_request(place, llm=llm_settings(llm_section)),
                settings=settings_from_config(krt_section),
                force=force,
            )
        )
```

with:

```text
                request=place_request(place, llm=llm_settings(llm_section)),
                settings=settings_from_config(krt_section),
                force=force,
            )
        )

    @server.tool(annotations=_WRITE_NEW)
    def board_review_placement(*, board: str, review: ReviewArgs | None = None) -> dict[str, Any]:
        """Let Claude Code (the claude command, logged in) review a board's placement on a copy and propose part
        moves: each list it judges with board judge-moves and keeps is judged again on a fresh copy, and when they
        make the placement better a folder <name>.review-<YYYYmmdd-HHMMSS> is written beside the board with
        changes.json (one list of moves per judged call), report.json, the judged board and before/after pictures.
        The board is never written; data.proposal names the folder (answer yes), or no move made it better (answer
        no, nothing written). review.roles names a roles.toml; the run spends at most review.llm_max_usd (default:
        the configuration's llm.max_usd, 10)."""
        args = ReviewArgs() if review is None else review
        return _envelope(
            lambda: review_placement(
                board,
                review_request(args, llm=llm_settings(llm_section)),
                settings=settings_from_config(krt_section),
            )
        )
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_placement_review.py tests/test_placement_review_kicad.py tests/test_board_judge.py tests/test_board_judge_kicad.py src/kicad_skill/adapters/operations/placement_review.py -q -rs --durations=5`
Expected: `35 passed`, nothing skipped on a POSIX host with kicad-cli. Measured on this task's code: 35 passed in
29 s; the timeout test takes its 10 s timeout plus about 1 s, the end-to-end review of the ring board (four real
`judge-moves` calls by the stand-in, two re-judged, the label step, two renders) 2.0 s.
Run: `.venv/bin/python -m pytest tests/test_cli_docstring_examples.py -q -k review`
Expected: `2 passed` (the command's docstring example, exit 2 for a board that is not there).
Run: `KICAD_SKILL_REAL_THT_BOARD=<folder of the pwm THT board> .venv/bin/python -m pytest tests/test_mcp_kicad.py tests/test_mcp_server.py -q -rs`
Expected: `10 passed`, nothing skipped. The every-tool test calls `board_review_placement` with a stand-in `claude`
on the server's `PATH` that judges nothing: answer no, no folder (measured on this task's code: 20 s).

- [ ] **Step 5: Mutation battery**

`<scratchpad>/arms-review-8.json`, run from the worktree: one arm per journal filter, per refusal and its order, per
cap and per write decision:

```json
{
 "tests": [
  "tests/test_placement_review.py",
  "tests/test_placement_review_kicad.py",
  "tests/test_board_judge.py",
  "tests/test_board_judge_kicad.py"
 ],
 "arms": [
  {
   "label": "a call on another file counted",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "        if data is not None and data.board != str(copy):\n            continue\n",
   "new": ""
  },
  {
   "label": "a kept call answered no kept",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "if data is not None and data.kept and envelope.answer is Answer.YES:",
   "new": "if data is not None and data.kept:"
  },
  {
   "label": "a call its judge did not keep kept",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "if data is not None and data.kept and envelope.answer is Answer.YES:",
   "new": "if data is not None and envelope.answer is Answer.YES:"
  },
  {
   "label": "an unreadable call not counted",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "        except ValidationError:\n            data = None\n",
   "new": "        except ValidationError:\n            continue\n"
  },
  {
   "label": "the kept calls taken uncapped",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "calls.kept[:MAX_CHANGE_CALLS]",
   "new": "calls.kept"
  },
  {
   "label": "the re-judge goes on past a call not kept again",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "            if not isinstance(data, JudgeData) or not data.kept:\n                break\n",
   "new": "            if not isinstance(data, JudgeData) or not data.kept:\n                continue\n"
  },
  {
   "label": "a call not kept again proposed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "            if not isinstance(data, JudgeData) or not data.kept:\n",
   "new": "            if not isinstance(data, JudgeData):\n"
  },
  {
   "label": "the key before taken from the last call",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "            before = first if before is None else before\n",
   "new": "            before = first\n"
  },
  {
   "label": "the re-judge without the roles",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "            request = replace(moves_request(MovesInput(moves=call.moves)), order=given.order)\n",
   "new": "            request = moves_request(MovesInput(moves=call.moves))\n"
  },
  {
   "label": "a proposal written with nothing proposed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "        if not review.judged.calls or review.judged.before is None:\n",
   "new": "        if review.judged.before is None and not review.judged.calls and False:\n"
  },
  {
   "label": "the folder kept when nothing is proposed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "            shutil.rmtree(folder)\n",
   "new": ""
  },
  {
   "label": "the folder kept after a failure",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "        shutil.rmtree(folder, ignore_errors=True)\n        raise\n",
   "new": "        raise\n"
  },
  {
   "label": "an unrouted board's labels not placed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "    labels, stored = (None, judged.text) if routed else _labelled(installation, judged)\n",
   "new": "    labels, stored = (None, judged.text)\n"
  },
  {
   "label": "no stale outline reported",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "    return sorted((every - bare).keys())\n",
   "new": "    return []\n"
  },
  {
   "label": "the roles file not hashed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "        inputs.append(InputFile(name=input_name(path, pcb.parent), sha256=hashlib.sha256(roles).hexdigest()))\n",
   "new": ""
  },
  {
   "label": "the project files not hashed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "    inputs += [InputFile(name=p.name, sha256=file_sha256(p)) for p in projects if p.is_file()]\n",
   "new": ""
  },
  {
   "label": "the roles read after the agent starts",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "        order = OrderRequest(given=given_roles_from_toml(_decoded(roles)))\n",
   "new": "        order = OrderRequest()\n"
  },
  {
   "label": "the folder claimed before the agent is ready",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "    agent_ready(request.settings)\n    find_kicad_cli()\n    installation = provision(settings).installation\n    created = now()\n    folder = proposal_folder(given.pcb, created)\n",
   "new": "    created = now()\n    folder = proposal_folder(given.pcb, created)\n    agent_ready(request.settings)\n    find_kicad_cli()\n    installation = provision(settings).installation\n"
  },
  {
   "label": "the agent started before the folder is claimed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "    folder = proposal_folder(given.pcb, created)\n    try:\n        review = _review(",
   "new": "    review = _review(given, request, settings=settings, installation=installation)\n    folder = proposal_folder(given.pcb, created)\n    try:\n        review = _review("
  },
  {
   "label": "the moves reported without the call's caps choice",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "caps_along=move.caps_along)",
   "new": "caps_along=True)"
  },
  {
   "label": "a routed call reports no moves",
   "file": "src/kicad_skill/adapters/operations/board_judge.py",
   "old": "        routed=True,\n        requested=_requested(request),\n",
   "new": "        routed=True,\n        requested=[PartMoveInput(reference=\"R1\")],\n"
  },
  {
   "label": "the CLI drops the roles file",
   "file": "src/kicad_skill/adapters/cli/commands/routing.py",
   "old": "ReviewPlacementInput(roles=roles_file,",
   "new": "ReviewPlacementInput(roles=None,"
  }
 ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-review-8.json --timeout 900 --log-dir <scratchpad>/arms-review-8-logs`
Expected: baseline green first and last, every arm KILLED. Measured on this task's code (a clone of `pcb-krt-placer` at Task 7 with these blocks applied): baseline GREEN
first and last, 22 of 22 arms KILLED, about 20 s each. One, `the kept calls taken uncapped`, is killed by an error
rather than an assertion: with 33 kept calls the re-judge keeps 33 and Task 7's `ProposalReport` refuses a
`cumulative` longer than 32 (`ValidationError`), so the review would fail after spending the run; that failure is
the defect, and the report's own cap means no narrower mutant reaches the test's assertion.

- [ ] **Step 6: Gate and commit**

Gate as in Global Constraints (the full suite runs `tests/test_mcp_kicad.py` only with `KICAD_SKILL_REAL_THT_BOARD`
set; set it for this task's gate); on `ALL GATES PASSED`, write the message to a file in its own command, then
`git add src/kicad_skill/adapters/operations/placement_review.py src/kicad_skill/adapters/operations/board_judge.py
src/kicad_skill/adapters/operations/routing_inputs.py src/kicad_skill/adapters/cli/commands/routing.py
src/kicad_skill/adapters/mcp_server/server.py tests/test_placement_review.py tests/test_placement_review_kicad.py
tests/test_board_judge.py tests/test_board_judge_kicad.py tests/test_mcp_kicad.py` and `git commit -F <file>`.
Subject: `board review-placement: an LLM review that proposes part moves beside the board`.

### Task 9: `board apply-review`, writing what a placement review proposed

Design section 1 (Apply): `board apply-review PROPOSAL [--accept] [--force]` writes the board a placement review
proposed in its folder (Task 8), once the user has looked at it. Every input the review read must still hold the
sha256 the report recorded; with `changes.json` as the review wrote it, the judged board stored in the folder is
written byte for byte; with calls removed, reordered or edited, user decision D3 applies: a first call judges what
is left again and stores the result, a second call with `--accept` writes exactly that stored board. Every write goes
through the write guard. CLI command and MCP tool.

What this task decides (the questions the design and the decomposition leave open):

- **Which board is written**: the proposal folder lies beside its board (`<stem>.review-<YYYYmmdd-HHMMSS>/`), so the
  target is the folder's parent joined with `report.board`; every input name is resolved against that folder, as the
  review named it (`input_name`). A proposal folder moved beside another board meets a board (and project file)
  whose sha256 differs, or none at all: it is refused like any changed input, never applied.
- **Changed inputs** (the board, its `.kicad_pro` and `.kicad_dru` when the review hashed them, the roles file):
  checked first, on every call, `--accept` included; any that is missing, unreadable or of another sha256 refuses
  the call with answer `no`, `data.step` `inputs-changed` and `data.changed` naming them. A board routed after the
  review changed its sha256, so it is refused (the moves are relative; routed copper would not follow them).
- **What the report must now carry** (added to Task 7's `ProposalReport`, written by Task 8's review):
  `judged_sha256`, the sha256 of the judged board the review stored, so the untrimmed write is refused when that
  file was edited since ("what was judged is what is written"); and `roles`, the roles file's name among `inputs`,
  so the re-judge reads the same roles file without guessing which input it is. A validator refuses a report whose
  `inputs` lack the board or the named roles file (a report edited to drop them would skip their sha256 check).
- **Untrimmed** (`changes.json`'s sha256 equals `report.changes_sha256`): the stored judged board is hashed a piece
  at a time, read once, hashed again as read, and written through `guarded_write` byte for byte; no judging, no
  router. Answer `yes`, `data.step` `written`, `data.before/after/cumulative` the report's keys. A stored board whose
  sha256 is not `judged_sha256` answers `no` with `stored-changed`.
- **Trimmed** is any other `changes.json` that reads as a change list: calls removed, reordered, a call edited, or
  the same calls written in another layout (the digest is of the bytes; such a list is judged again, which costs a
  re-judge and changes nothing it would write). **An empty list** (`[]`) is a trimmed list with nothing to judge:
  answer `no`, `data.step` `empty`, nothing stored, and any re-judge stored before is removed.
- **D3, the first call** (no `--accept`): the stored re-judge of an earlier call is removed; the trimmed list is
  judged again call by call on a fresh copy of the board as it is now (Task 8's re-judge, made public here as
  `judge_again`, with the roles file the report names); every call must be judged better again, so the list written
  is the list the user left. When one is not, nothing is stored and the answer is `no` with `data.step`
  `not-better` and `data.not_better` the first such call, counted from 1 (a list judged not better than the board
  as it is now is never stored, so nothing of it can be accepted). Else an unrouted board's moved labels are placed
  again (Task 8's `labelled_board`, now deciding routed or not itself), the result is stored as
  `<proposal>/rejudged/<board name>` and `<proposal>/rejudged/rejudged.json` (`RejudgedRecord`: the `changes.json`
  sha256 it judged, the inputs as it read them, the stored board's sha256, `routed`, `before`, `after`,
  `cumulative`), the record written last, and the answer is `no` with `data.step` `rejudged`, the new keys and
  `data.rejudged` naming the stored board. The board is not written.
- **D3, the second call** (`--accept`): refused, writing nothing, when nothing is stored (`nothing-to-accept`; an
  untrimmed list included: `--accept` writes only a stored re-judge), when `changes.json` changed again since the
  re-judge (`changed-again`, the record's sha256 against the file's now), or when the stored record names other
  inputs than the report (`stored-changed`). Besides that, the inputs are checked again as on every call, and the
  stored board must still hold the record's sha256. Then exactly the stored board is written, byte for byte; no
  judging, so a routed re-judge does not run twice. A second `--accept` meets a board changed by the first write:
  `inputs-changed`.
- **Write refusals**: a KiCad lock refuses whatever `--force` says; a tracked board with uncommitted changes is
  refused unless `--force`; outside git a `.bak` is kept. A refusal answers `no` with the guard's `RefusedData`.
- **Exit codes**: 0 `written`; 1 every other answer (`rejudged`, `inputs-changed`, `stored-changed`, `empty`,
  `not-better`, `nothing-to-accept`, `changed-again`, a refused write); 2 a damaged proposal or record (`InputError`:
  missing, over its cap, not JSON, wrong shape), a trimmed call naming a part the board lacks (`InputError`), or the
  router or kicad-cli failing for a trimmed list.
- **Never half**: the board is written only in the two write steps, from one `bytes` value through the guard; a
  re-judge that fails (router, kicad-cli, an unknown part) raises after the old re-judge was removed and before
  anything new is stored; a store cut off before its record holds nothing `--accept` would take.

**Files:**
- Create: `src/kicad_skill/adapters/operations/review_apply.py`, `tests/test_review_apply.py`,
  `tests/proposal_fixtures.py`
- Modify (replacements below): `src/kicad_skill/adapters/operations/proposal.py` (`judged_sha256`, `roles`, the
  validator, the stored re-judge), `src/kicad_skill/adapters/operations/placement_review.py` (the re-judge, the
  inputs and the label step public), `src/kicad_skill/adapters/cli/commands/routing.py` (the command after
  `review-placement`), `src/kicad_skill/adapters/mcp_server/server.py` (the tool, `WRITE_TOOLS`, `INSTRUCTIONS`),
  `tests/test_proposal.py`, `tests/test_proposal_kicad.py`, `tests/test_mcp_kicad.py`
- Create (scratch, not committed): `<scratchpad>/arms-apply-9.json`

**Interfaces:**
- Consumes: Task 6's `judge_board_moves` (through Task 8's re-judge); Task 7's `proposal` module (`Proposal`,
  `ProposalReport`, `ChangeCall`, `InputFile`, `read_proposal`, `changed_inputs`, `file_sha256`, `write_proposal`,
  `_capped_json`); Task 8's `placement_review` internals made public here; `guarded_write.guarded_write`,
  `WriteRefusedError`; `results.write_data`, `RefusedData`; `krt.provision.provision`;
  `kicad_cli.runner.find_kicad_cli`; `place_auto.LabelData`.
- Produces:
  - `proposal.ProposalReport.roles: str | None` and `.judged_sha256: str`; `REJUDGED_FOLDER = "rejudged"`,
    `REJUDGED_RECORD = "rejudged.json"`, `MAX_REJUDGED_BYTES = 1 << 20`, `BoardKey` exported,
    `class RejudgedRecord(BaseModel, frozen=True, extra="forbid")`, `@dataclass(frozen=True) Rejudged(record,
    board)`, `write_rejudged(proposal, record, board: str) -> Rejudged`, `read_rejudged(proposal) -> Rejudged |
    None`, `drop_rejudged(proposal) -> None`
  - `placement_review`: `ReviewInputs` (was `_Given`, gains `roles_name`), `read_inputs(board, roles_file) ->
    ReviewInputs` (was `_given`), `JudgedCalls` (was `_Judged`), `judge_again(given, calls, *, settings) ->
    JudgedCalls` (was `_judge_again`), `labelled_board(installation, judged, *, routed) -> tuple[LabelData | None,
    str]` (was `_labelled`; a routed board is returned as judged)
  - `kicad_skill.adapters.operations.review_apply`: `class ApplyStep(str, Enum)` (`written`, `rejudged`,
    `inputs-changed`, `stored-changed`, `empty`, `not-better`, `nothing-to-accept`, `changed-again`),
    `class ApplyReviewData(BaseModel, frozen=True)`: `proposal`, `board`, `step`, `trimmed`, `calls`, `changed`,
    `not_better`, `routed`, `before`, `after`, `cumulative`, `labels`, `rejudged`, `write`, `seconds`;
    `apply_review(proposal, *, settings: KrtSettings, accept=False, force=False) -> Outcome` (command
    `board apply-review`)
  - CLI: `kicad-skill board apply-review PROPOSAL [--accept] [--force] [--json | --json-bare]`; exit 0 written, 1 every
    other answer, 2 refused input or failed tool
  - MCP: `board_apply_review(proposal, accept=False, force=False)`, in `WRITE_TOOLS`, annotated destructive and not
    idempotent (it writes the design; a second call on a written board is refused)
- Memory and time (self-review item 7): `changes.json` is read behind Task 7's 4 MiB cap (at most 32 calls of 256
  moves), `rejudged.json` behind a 1 MiB cap (its bulk is at most 32 keys), each read no further than its cap plus
  one byte (the cap test of `read_rejudged` uses a file one byte over it); every input and the stored board are
  hashed a megabyte at a time, so a file grown by hand is refused without being read whole; the stored board is
  then read once as bytes, the one value `guarded_write` takes. The re-judge holds what Task 8's holds: the board as
  text once per call. Time: untrimmed and `--accept` are hashing plus one write; a trimmed list is the re-judge (an
  unrouted call: two placement keys, 0.17 to 0.20 s on the pwm SMD board in Task 5; a routed call: one
  `apply-moves` run under `ROUTE_TIMEOUT`, at most 32 calls) plus the label step.

**Out of scope** - do NOT touch, though they look related:
- `place-auto --place-only` (Task 10); the rules page, SKILL.md, README, CONFIG.md and CHANGELOG (Task 11).
- `board judge-moves` and `board apply-moves`: the re-judge calls them as Task 8 does.
- The review's own flow in `placement_review.py` beyond the renames and the two report fields: what it proposes is
  unchanged.

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text of a replacement;
- `tests/test_review_apply.py` skips anything on a POSIX host, or `tests/test_mcp_kicad.py` is skipped on one with
  kicad-cli, the stock footprints and the real THT board (`KICAD_SKILL_REAL_THT_BOARD`);
- any test starts the real `claude`, or a test of the untrimmed path or of a refusal builds a router (they use
  settings no build can come from, so a path that reaches the router fails at once);
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/proposal_fixtures.py` (new file; a proposal folder made as the review makes one, without an agent):

```python
"""A proposal folder made as ``board review-placement`` makes one, without an agent: for the apply tests.

The calls are judged by the review's own re-judge (:func:`judge_again`) on the board as it is on disk, every input is
hashed as the review hashes it, and the folder is written by :func:`write_proposal`; only the renders come from a
stand-in drawer and the stored board keeps its labels as judged (the label step needs the router build).

The board is four parts on role_fixtures' 50 x 40 mm outline: R1 (10, 10) and R2 (40, 10) on net A, R3 (10, 30) and
R4 (40, 30) on net B, 60 mm of airwire. :data:`R2_IN` takes 20 mm off A and :data:`R4_IN` 25 mm off B, so each is
better alone and after the other; :data:`R4_OUT` adds 5 mm to B, so it is never better.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from role_fixtures import board, pad, part

from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.llm_runner import AgentRunData
from kicad_skill.adapters.operations.placement_review import judge_again, read_inputs
from kicad_skill.adapters.operations.proposal import (
    ChangeCall,
    Proposal,
    ProposalReport,
    ReviewedBoard,
    changes_digest,
    proposal_folder,
    write_proposal,
)
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NOW = datetime(2026, 12, 8, 11, 22, 33, tzinfo=timezone(timedelta(hours=1)))

FOUR = board(
    part("R1", 10, 10, pad("1", 0, 0, "A")),
    part("R2", 40, 10, pad("1", 0, 0, "A")),
    part("R3", 10, 30, pad("1", 0, 0, "B")),
    part("R4", 40, 30, pad("1", 0, 0, "B")),
)

R2_IN = ChangeCall(moves=(PartMoveInput(reference="R2", shift=(-20.0, 0.0)),))
R4_IN = ChangeCall(moves=(PartMoveInput(reference="R4", shift=(-25.0, 0.0)),))
R4_OUT = ChangeCall(moves=(PartMoveInput(reference="R4", shift=(5.0, 0.0)),))

RUN = AgentRunData(
    finished=True, timed_out=False, returncode=0, cost_usd=0.5, turns=3, calls=[], denials=[], result="", log=""
)


def four_board(folder: Path, *, roles: str | None = None) -> Path:
    """The four-part board as ``folder/p.kicad_pcb``, with a project file and, when given, ``roles.toml``."""
    folder.mkdir(parents=True, exist_ok=True)
    pcb = folder / "p.kicad_pcb"
    pcb.write_text(FOUR, encoding="utf-8")
    pcb.with_suffix(".kicad_pro").write_text("{}\n", encoding="utf-8")
    if roles is not None:
        (folder / "roles.toml").write_text(roles, encoding="utf-8")
    return pcb


def _render(_board: Path, _box: tuple[float, float, float, float], out: Path, /, *, mark_centre: bool) -> Path:
    out.write_bytes(b"PNG" if not mark_centre else b"")
    return out


def proposal_beside(
    pcb: Path, calls: Sequence[ChangeCall] = (R2_IN, R4_IN), *, roles: Path | None = None, now: datetime = NOW
) -> Proposal:
    """The proposal a review of ``pcb`` whose agent kept ``calls`` writes beside it; every call must be better."""
    given = read_inputs(pcb, None if roles is None else str(roles))
    judged = judge_again(given, calls, settings=KrtSettings(cache_dir=str(pcb.parent / "no-router")))
    assert judged.calls == tuple(calls) and judged.before is not None, "the fixture's premise: every call is better"
    report = ProposalReport(
        board=pcb.name,
        inputs=given.inputs,
        routed=False,
        before=judged.before,
        after=judged.cumulative[-1],
        cumulative=judged.cumulative,
        roles=given.roles_name,
        judged_sha256=hashlib.sha256(judged.text.encode("utf-8")).hexdigest(),
        changes_sha256=changes_digest(calls),
        run=RUN,
        model="opus",
        created=now,
    )
    reviewed = ReviewedBoard(path=pcb, before=given.text, judged=judged.text)
    return write_proposal(proposal_folder(pcb, now), report=report, changes=calls, board=reviewed, render=_render)
```

`tests/test_review_apply.py` (new file; the untrimmed path and every refusal need no router and run on every
system; a trimmed list is judged again with the stand-in router build, POSIX only):

```python
"""``board apply-review``: what each state of a proposal folder answers, and what it writes or stores.

Every proposal is made as a review makes one (tests/proposal_fixtures.py), beside the four-part board outside git,
so a write leaves a ``.bak``. The untrimmed path and every refusal judge nothing and need no router. A trimmed list
is judged again and its moved labels placed again: the stand-in router build (POSIX only: it links this
interpreter) has no label tool, so the label run does not finish and the stored board is the judged one.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from krt_fixtures import fake_build
from proposal_fixtures import R2_IN, R4_IN, R4_OUT, four_board, proposal_beside

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.kicad_cli.runner import run_git
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.placement_review import judge_again, read_inputs
from kicad_skill.adapters.operations.proposal import (
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    REJUDGED_FOLDER,
    REJUDGED_RECORD,
    ChangeCall,
    InputFile,
    Proposal,
    RejudgedRecord,
    encode_changes,
    read_rejudged,
)
from kicad_skill.adapters.operations.results import RefusedData
from kicad_skill.adapters.operations.review_apply import ApplyReviewData, ApplyStep, apply_review
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput
from kicad_skill.composition import build_testing
from kicad_skill.domain.routing.krt import KrtSourceError
from kicad_skill.domain.write_guard import lock_name

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _apply(proposal: Proposal, settings: KrtSettings, *, accept: bool = False, force: bool = False) -> ApplyReviewData:
    outcome = apply_review(proposal.folder, settings=settings, accept=accept, force=force)
    assert outcome.command == "board apply-review"
    data = outcome.data
    assert isinstance(data, ApplyReviewData), data
    assert outcome.answer.value == ("yes" if data.step is ApplyStep.WRITTEN else "no")
    return data


def _trim(proposal: Proposal, calls: Sequence[ChangeCall]) -> None:
    """Write ``calls`` to the proposal's ``changes.json`` as the user would by editing it."""
    (proposal.folder / PROPOSAL_CHANGES).write_bytes(encode_changes(calls))


def _settings(tmp_path: Path) -> KrtSettings:
    """The stand-in router build, laid into the test's cache once."""
    cache = tmp_path / "krt-cache"
    return KrtSettings(cache_dir=str(cache)) if cache.exists() else fake_build(cache)


def _no_router(tmp_path: Path) -> KrtSettings:
    """Settings no router build can come from: a path that reaches the router fails at once, offline."""
    return KrtSettings(patches=str(tmp_path / "no-patches"), cache_dir=str(tmp_path / "empty-cache"))


# -- untrimmed: the judged board is written as stored ------------------------------------------------------------


def test_an_untrimmed_list_writes_the_stored_judged_board_byte_for_byte(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.trimmed, data.calls, data.changed, data.not_better) == (
        ApplyStep.WRITTEN,
        False,
        2,
        [],
        None,
    )
    assert pcb.read_bytes() == proposal.board.read_bytes() != before
    assert (data.before, data.after, data.cumulative) == (
        proposal.report.before,
        proposal.report.after,
        list(proposal.report.cumulative),
    )
    assert data.write is not None and data.write.verdict == "allow_with_backup"
    assert pcb.with_name(pcb.name + ".bak").read_bytes() == before
    assert (data.rejudged, data.labels, data.board) == (None, None, str(pcb))
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


def test_a_stored_judged_board_changed_since_the_review_is_not_written(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    proposal.board.write_bytes(proposal.board.read_bytes() + b"\n")
    assert _apply(proposal, _no_router(tmp_path)).step is ApplyStep.STORED_CHANGED
    assert pcb.read_bytes() == before


def test_a_kicad_lock_refuses_the_write_whatever_force_says(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    (pcb.parent / lock_name(pcb)).write_text('{"hostname": "h", "username": "u"}', encoding="utf-8")
    outcome = apply_review(proposal.folder, settings=_no_router(tmp_path), force=True)
    assert outcome.answer.value == "no"
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict == "refuse_locked"
    assert pcb.read_bytes() == before


def _git(repo: Path, *args: str) -> None:
    config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    assert run_git([*config, "-c", "core.hooksPath=/dev/null", *args], cwd=repo).returncode == 0


def test_a_tracked_board_with_uncommitted_changes_is_written_only_with_force(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    _git(pcb.parent, "init", "-q")
    _git(pcb.parent, "add", "--", pcb.name)
    _git(pcb.parent, "commit", "-q", "-m", "init")
    pcb.write_text(pcb.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    refused = apply_review(proposal.folder, settings=_no_router(tmp_path))
    assert isinstance(refused.data, RefusedData)
    assert pcb.read_bytes() == before
    data = _apply(proposal, _no_router(tmp_path), force=True)
    assert data.step is ApplyStep.WRITTEN
    assert pcb.read_bytes() == proposal.board.read_bytes()


# -- inputs changed: nothing is applied to a board the review did not judge --------------------------------------


def test_a_board_changed_since_the_review_is_refused_and_named(tmp_path: Path) -> None:
    """Routing the board after the review changes its sha256; so does any edit."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    pcb.write_text(pcb.read_text(encoding="utf-8").replace(")\n", ' (segment (start 1 1) (end 2 1) (net "A")))\n'))
    changed = pcb.read_bytes()
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.changed) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pcb"])
    assert (data.before, data.after, data.cumulative, data.write) == (None, None, [], None)
    assert pcb.read_bytes() == changed


def test_a_missing_project_file_and_a_changed_roles_file_are_named(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b", roles='[blocks]\nR1 = "one"\n')
    proposal = proposal_beside(pcb, roles=pcb.parent / "roles.toml")
    assert proposal.report.roles == "roles.toml"
    pcb.with_suffix(".kicad_pro").unlink()
    (pcb.parent / "roles.toml").write_text('[blocks]\nR1 = "two"\n', encoding="utf-8")
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, sorted(data.changed)) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pro", "roles.toml"])


def test_a_proposal_folder_put_beside_another_board_is_refused(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    other = tmp_path / "other"
    other.mkdir()
    (other / "p.kicad_pcb").write_text(pcb.read_text(encoding="utf-8").replace("(at 10 10)", "(at 11 10)"))
    moved = proposal.folder.rename(other / proposal.folder.name)
    outcome = apply_review(moved, settings=_no_router(tmp_path))
    data = outcome.data
    assert isinstance(data, ApplyReviewData)
    assert (data.step, sorted(data.changed)) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pcb", "p.kicad_pro"])
    assert (other / "p.kicad_pcb").read_text(encoding="utf-8").count("(at 11 10)") == 1


def test_inputs_are_checked_before_accept_and_before_a_trimmed_list_is_judged(tmp_path: Path) -> None:
    """A changed board refuses every path: no re-judge is stored for it and nothing is accepted on it."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    pcb.write_bytes(pcb.read_bytes() + b"\n")
    assert _apply(proposal, _no_router(tmp_path)).step is ApplyStep.INPUTS_CHANGED
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.INPUTS_CHANGED
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


def test_a_damaged_proposal_is_an_input_error(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    (proposal.folder / PROPOSAL_REPORT).write_text("{", encoding="utf-8")
    with pytest.raises(InputError):
        apply_review(proposal.folder, settings=_no_router(tmp_path))


# -- trimmed: judged again and stored first, written only by --accept ---------------------------------------------


@pytest.mark.os_posix
def test_a_trimmed_list_is_judged_again_and_stored_and_the_board_is_not_written(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.trimmed, data.calls, data.write) == (ApplyStep.REJUDGED, True, 1, None)
    assert pcb.read_bytes() == before
    expected = judge_again(read_inputs(pcb, None), [R2_IN], settings=_settings(tmp_path))
    assert (data.before, data.cumulative) == (expected.before, list(expected.cumulative))
    assert data.after == expected.cumulative[-1] != proposal.report.after
    stored = read_rejudged(proposal)
    assert stored is not None
    assert data.rejudged == str(stored.board) == str(proposal.folder / REJUDGED_FOLDER / pcb.name)
    assert stored.board.read_text(encoding="utf-8") == expected.text
    assert stored.record.changes_sha256 == hashlib.sha256(encode_changes([R2_IN])).hexdigest()
    assert stored.record.board_sha256 == hashlib.sha256(stored.board.read_bytes()).hexdigest()
    assert stored.record.inputs == proposal.report.inputs
    assert (stored.record.before, stored.record.after) == (data.before, data.after)
    assert data.labels is not None and data.labels.returncode != 0, "the stand-in build has no label tool"


@pytest.mark.os_posix
def test_a_trimmed_list_is_judged_with_the_roles_file_the_review_read_and_records_it(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b", roles='[blocks]\nR1 = "one"\n')
    proposal = proposal_beside(pcb, roles=pcb.parent / "roles.toml")
    _trim(proposal, [R2_IN])
    assert _apply(proposal, _settings(tmp_path)).step is ApplyStep.REJUDGED
    stored = read_rejudged(proposal)
    assert stored is not None
    assert stored.record.inputs == proposal.report.inputs
    assert [entry.name for entry in stored.record.inputs] == ["p.kicad_pcb", "p.kicad_pro", "roles.toml"]
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.WRITTEN


@pytest.mark.os_posix
def test_accept_writes_exactly_the_stored_re_judged_board(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R4_IN])
    judged = _apply(proposal, _settings(tmp_path))
    stored = (proposal.folder / REJUDGED_FOLDER / pcb.name).read_bytes()
    data = _apply(proposal, _no_router(tmp_path), accept=True)
    assert (data.step, data.trimmed, data.rejudged) == (ApplyStep.WRITTEN, True, judged.rejudged)
    assert pcb.read_bytes() == stored != before
    assert (data.before, data.after, data.cumulative) == (judged.before, judged.after, judged.cumulative)
    assert data.write is not None and data.write.verdict == "allow_with_backup"


@pytest.mark.os_posix
def test_accept_twice_is_refused_the_second_time_as_the_board_changed(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.WRITTEN
    written = pcb.read_bytes()
    second = _apply(proposal, _no_router(tmp_path), accept=True)
    assert (second.step, second.changed) == (ApplyStep.INPUTS_CHANGED, ["p.kicad_pcb"])
    assert pcb.read_bytes() == written


def test_accept_with_no_re_judge_stored_is_refused(tmp_path: Path) -> None:
    """Untrimmed or trimmed, ``--accept`` writes only a stored re-judge: without one it writes nothing."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.NOTHING_TO_ACCEPT
    _trim(proposal, [R2_IN])
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.NOTHING_TO_ACCEPT
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_accept_after_changes_json_changed_again_is_refused(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    _trim(proposal, [R4_IN])
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.CHANGED_AGAIN
    assert pcb.read_bytes() == before
    _trim(proposal, [R2_IN])
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.WRITTEN


@pytest.mark.os_posix
def test_a_stored_re_judge_changed_since_is_not_accepted(tmp_path: Path) -> None:
    """Its board edited, or its record naming other inputs than the review's: neither is what was judged."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    board = proposal.folder / REJUDGED_FOLDER / pcb.name
    stored = board.read_bytes()
    board.write_bytes(stored + b"\n")
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.STORED_CHANGED
    board.write_bytes(stored)
    record_file = proposal.folder / REJUDGED_FOLDER / REJUDGED_RECORD
    record = RejudgedRecord.model_validate_json(record_file.read_bytes())
    other = (*record.inputs, InputFile(name="extra.toml", sha256="0" * 64))
    record_file.write_text(record.model_copy(update={"inputs": other}).model_dump_json(), encoding="utf-8")
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.STORED_CHANGED
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_a_damaged_re_judge_record_is_an_input_error(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    (proposal.folder / REJUDGED_FOLDER / REJUDGED_RECORD).write_text('{"routed": "no"}', encoding="utf-8")
    with pytest.raises(InputError):
        apply_review(proposal.folder, settings=_no_router(tmp_path), accept=True)


@pytest.mark.os_posix
def test_a_reordered_list_is_judged_again_in_its_new_order(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R4_IN, R2_IN])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.trimmed, data.calls) == (ApplyStep.REJUDGED, True, 2)
    assert data.cumulative[0] != proposal.report.cumulative[0]
    assert data.after == proposal.report.after


@pytest.mark.os_posix
def test_an_edited_call_not_judged_better_names_it_and_stores_nothing(tmp_path: Path) -> None:
    """The second call edited to move R4 away: it is not better, so the list is not stored, partly or whole."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN, R4_OUT])
    data = _apply(proposal, _settings(tmp_path))
    assert (data.step, data.not_better, data.calls) == (ApplyStep.NOT_BETTER, 2, 2)
    assert (data.before, data.after, data.rejudged) == (None, None, None)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert pcb.read_bytes() == before
    _trim(proposal, [R4_OUT])
    assert _apply(proposal, _settings(tmp_path)).not_better == 1


@pytest.mark.os_posix
def test_an_emptied_list_is_answered_empty_and_drops_a_stored_re_judge(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    _trim(proposal, [])
    data = _apply(proposal, _no_router(tmp_path))
    assert (data.step, data.trimmed, data.calls) == (ApplyStep.EMPTY, True, 0)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert _apply(proposal, _no_router(tmp_path), accept=True).step is ApplyStep.NOTHING_TO_ACCEPT
    assert pcb.read_bytes() == before


@pytest.mark.os_posix
def test_a_list_judged_not_better_drops_the_re_judge_an_earlier_call_stored(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    _apply(proposal, _settings(tmp_path))
    _trim(proposal, [R4_OUT])
    assert _apply(proposal, _settings(tmp_path)).step is ApplyStep.NOT_BETTER
    assert read_rejudged(proposal) is None


@pytest.mark.os_posix
def test_a_call_edited_to_name_a_part_the_board_lacks_is_an_input_error_and_stores_nothing(tmp_path: Path) -> None:
    """changes.json is the user's to edit: a reference typed wrong is refused by the judge, never applied in part."""
    pcb = four_board(tmp_path / "b")
    before = pcb.read_bytes()
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN, ChangeCall(moves=(PartMoveInput(reference="R9", shift=(1.0, 0.0)),))])
    with pytest.raises(InputError, match="R9"):
        apply_review(proposal.folder, settings=_settings(tmp_path))
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    assert pcb.read_bytes() == before


def test_a_trimmed_list_needs_the_router_build(tmp_path: Path) -> None:
    """The re-judge places moved labels with the router's label tool, so a missing build is an error, not a no."""
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    _trim(proposal, [R2_IN])
    with pytest.raises(KrtSourceError, match="no-patches"):
        apply_review(proposal.folder, settings=_no_router(tmp_path))
    assert not (proposal.folder / REJUDGED_FOLDER).exists()


# -- the command line ---------------------------------------------------------------------------------------------


def _cli(*args: str) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(cli, ["board", "apply-review", *args, "--json-bare"], obj=build_testing)
    reply: dict[str, Any] = json.loads(result.stdout)
    return result.exit_code, reply


def test_the_cli_exits_0_when_written_1_for_every_other_answer_and_2_for_a_damaged_proposal(tmp_path: Path) -> None:
    pcb = four_board(tmp_path / "b")
    proposal = proposal_beside(pcb)
    code, reply = _cli(str(proposal.folder), "--accept")
    assert (code, reply["step"]) == (1, "nothing-to-accept")
    code, reply = _cli(str(proposal.folder))
    assert (code, reply["step"]) == (0, "written")
    code, reply = _cli(str(proposal.folder))
    assert (code, reply["step"], reply["changed"]) == (1, "inputs-changed", ["p.kicad_pcb"])
    (proposal.folder / PROPOSAL_CHANGES).write_text("[", encoding="utf-8")
    code, reply = _cli(str(proposal.folder))
    assert (code, reply["type"]) == (2, "InputError")
```

In `tests/test_mcp_kicad.py`, replace:

```python
from typing import TYPE_CHECKING, Any
```

with:

```python
from pathlib import Path
from typing import Any
```

In `tests/test_mcp_kicad.py`, replace:

```python
from test_placement_review_kicad import claude_on_path
```

with:

```python
from proposal_fixtures import four_board, proposal_beside
from test_placement_review_kicad import claude_on_path
```

In `tests/test_mcp_kicad.py`, replace:

```python
from kicad_skill.adapters.mcp_server import READ_TOOLS, WRITE_TOOLS

if TYPE_CHECKING:
    from pathlib import Path
```

with:

```python
from kicad_skill.adapters.mcp_server import READ_TOOLS, WRITE_TOOLS
```

In `tests/test_mcp_kicad.py`, replace:

```text
        ToolCall("board_review_placement", {"board": str(small)}),
```

with:

```text
        ToolCall("board_review_placement", {"board": str(small)}),
        ToolCall("board_apply_review", {"proposal": str(proposal_beside(four_board(tmp_path / "apply")).folder)}),
```

In `tests/test_mcp_kicad.py`, replace:

```text
    refill = by_call["drc_refill"].envelope["data"]["refill"]
```

with:

```text
    applied = by_call["board_apply_review"].envelope
    assert (applied["answer"], applied["data"]["step"], applied["data"]["write"]["verdict"]) == (
        "yes",
        "written",
        "allow_with_backup",
    )
    apply_folder = Path(applied["data"]["proposal"])
    assert (tmp_path / "apply" / "p.kicad_pcb").read_bytes() == (apply_folder / "p.kicad_pcb").read_bytes()
    refill = by_call["drc_refill"].envelope["data"]["refill"]
```

In `tests/test_proposal.py`, replace:

```python
import json
```

with:

```python
import hashlib
import json
```

In `tests/test_proposal.py`, replace:

```text
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
```

with:

```text
    MAX_REJUDGED_BYTES,
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    REJUDGED_FOLDER,
    REJUDGED_RECORD,
```

In `tests/test_proposal.py`, replace:

```text
    ReviewedBoard,
```

with:

```text
    RejudgedRecord,
    ReviewedBoard,
```

In `tests/test_proposal.py`, replace:

```text
    encode_changes,
```

with:

```text
    drop_rejudged,
    encode_changes,
```

In `tests/test_proposal.py`, replace:

```text
    write_proposal,
```

with:

```text
    read_rejudged,
    write_proposal,
    write_rejudged,
```

In `tests/test_proposal.py`, replace:

```text
def _report(changes: Sequence[ChangeCall] = CALLS, **update: object) -> ProposalReport:
```

with:

```text
def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _report(changes: Sequence[ChangeCall] = CALLS, **update: object) -> ProposalReport:
```

In `tests/test_proposal.py`, replace:

```text
        "changes_sha256": changes_digest(changes),
```

with:

```text
        "judged_sha256": _sha(JUDGED),
        "changes_sha256": changes_digest(changes),
```

In `tests/test_proposal.py`, replace:

```text
        report=_report(),
```

with:

```text
        report=_report(judged_sha256=_sha(parts)),
```

In `tests/test_proposal.py`, replace:

```text
        write_proposal(folder, report=_report(), changes=CALLS, board=ReviewedBoard(pcb, bare(), bare()), render=drawer)
```

with:

```text
        empty = ReviewedBoard(pcb, bare(), bare())
        write_proposal(folder, report=_report(judged_sha256=_sha(bare())), changes=CALLS, board=empty, render=drawer)
```

In `tests/test_proposal.py`, replace:

```text
        write_proposal(folder, report=report, changes=CALLS, board=ReviewedBoard(pcb, BEFORE, JUDGED), render=_Drawer())
    assert list(folder.iterdir()) == []
```

with:

```text
        write_proposal(folder, report=report, changes=CALLS, board=ReviewedBoard(pcb, BEFORE, JUDGED), render=_Drawer())
    assert list(folder.iterdir()) == []


def test_a_report_naming_another_judged_board_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    pcb = tmp_path / "p.kicad_pcb"
    folder = proposal_folder(pcb, NOW)
    with pytest.raises(ValueError, match="judged_sha256"):
        write_proposal(
            folder, report=_report(), changes=CALLS, board=ReviewedBoard(pcb, BEFORE, BEFORE), render=_Drawer()
        )
    assert list(folder.iterdir()) == []


def test_the_report_records_the_judged_board_and_the_roles_file_among_its_inputs() -> None:
    inputs = (InputFile(name="p.kicad_pcb", sha256="0" * 64), InputFile(name="../roles.toml", sha256="1" * 64))
    report = _report(inputs=inputs, roles="../roles.toml")
    assert (report.judged_sha256, report.roles) == (_sha(JUDGED), "../roles.toml")
    assert _report().roles is None
```

In `tests/test_proposal.py`, replace:

```text
    (lambda f: (f / PROPOSAL_CHANGES).unlink(), "changes.json is missing"),
```

with:

```text
    (lambda f: _edit_report(f, judged_sha256="x"), "judged_sha256: String should match pattern"),
    (
        lambda f: _edit_report(f, inputs=[{"name": "p.kicad_pro", "sha256": "0" * 64}]),
        "p.kicad_pcb must be among the inputs",
    ),
    (lambda f: _edit_report(f, roles="roles.toml"), "roles.toml must be among the inputs"),
    (lambda f: (f / PROPOSAL_CHANGES).unlink(), "changes.json is missing"),
```

In `tests/test_proposal.py`, replace:

```text
    assert peaks[1] < 4 << 20, peaks
```

with:

```text
    assert peaks[1] < 4 << 20, peaks


# -- the stored re-judge of a trimmed list ------------------------------------------------------------------------

REJUDGED = board(part("R1", 10, 10, pad("1", 0, 0, "A")), part("R2", 25, 10, pad("1", 0, 0, "A")))


def _record(text: str = REJUDGED, **update: object) -> RejudgedRecord:
    fields: dict[str, object] = {
        "changes_sha256": changes_digest(CALLS[1:]),
        "inputs": (InputFile(name="p.kicad_pcb", sha256="0" * 64),),
        "board_sha256": _sha(text),
        "routed": False,
        "before": _key(1, 40.0),
        "after": _key(0, 15.0),
        "cumulative": (_key(0, 15.0),),
    }
    return RejudgedRecord.model_validate({**fields, **update})


def test_a_stored_re_judge_reads_back_as_stored_and_none_is_read_where_none_is_stored(tmp_path: Path) -> None:
    proposal = _written(tmp_path)
    assert read_rejudged(proposal) is None
    stored = write_rejudged(proposal, _record(), REJUDGED)
    assert stored.board == proposal.folder / REJUDGED_FOLDER / "p.kicad_pcb"
    assert stored.board.read_bytes() == REJUDGED.encode("utf-8")
    assert sorted(p.name for p in stored.board.parent.iterdir()) == ["p.kicad_pcb", REJUDGED_RECORD]
    assert read_rejudged(proposal) == stored
    assert read_proposal(proposal.folder) == proposal, "the subfolder is no part of the proposal as reviewed"


def test_a_second_re_judge_replaces_the_first_and_dropping_it_leaves_none(tmp_path: Path) -> None:
    proposal = _written(tmp_path)
    write_rejudged(proposal, _record(), REJUDGED)
    (proposal.folder / REJUDGED_FOLDER / "left.txt").write_text("x", encoding="utf-8")
    again = write_rejudged(proposal, _record(JUDGED, after=_key(0, 10.0), cumulative=(_key(0, 10.0),)), JUDGED)
    assert sorted(p.name for p in again.board.parent.iterdir()) == ["p.kicad_pcb", REJUDGED_RECORD]
    assert read_rejudged(proposal) == again
    drop_rejudged(proposal)
    assert not (proposal.folder / REJUDGED_FOLDER).exists()
    drop_rejudged(proposal)


def test_a_record_naming_another_board_is_refused_and_the_stored_re_judge_kept(tmp_path: Path) -> None:
    proposal = _written(tmp_path)
    stored = write_rejudged(proposal, _record(), REJUDGED)
    with pytest.raises(ValueError, match="board_sha256"):
        write_rejudged(proposal, _record(), JUDGED)
    assert read_rejudged(proposal) == stored


def test_a_subfolder_without_its_record_holds_nothing_stored(tmp_path: Path) -> None:
    """The record is written last: a store cut off before it is no re-judge, so nothing can be accepted from it."""
    proposal = _written(tmp_path)
    (proposal.folder / REJUDGED_FOLDER).mkdir()
    (proposal.folder / REJUDGED_FOLDER / "p.kicad_pcb").write_text(REJUDGED, encoding="utf-8")
    assert read_rejudged(proposal) is None


REJUDGE_DAMAGES: list[tuple[Callable[[Path], object], str]] = [
    (lambda f: (f / "p.kicad_pcb").unlink(), "holds no re-judged board p.kicad_pcb"),
    (lambda f: _replace(f, REJUDGED_RECORD, "{"), "rejudged.json is not JSON"),
    (
        lambda f: _replace(
            f, REJUDGED_RECORD, _record(routed=False).model_dump_json().replace('"routed":false', '"routed":true')
        ),
        "every key must be a MoveScore",
    ),
    (lambda f: _replace(f, REJUDGED_RECORD, _record().model_dump_json()[:-1] + ',"extra":1}'), "extra: Extra inputs"),
    (lambda f: _replace(f, REJUDGED_RECORD, " " * (MAX_REJUDGED_BYTES + 1)), "larger than"),
]


@pytest.mark.parametrize(("damage", "message"), REJUDGE_DAMAGES)
def test_a_damaged_re_judge_is_refused_naming_what_is_wrong(
    tmp_path: Path, damage: Callable[[Path], object], message: str
) -> None:
    proposal = _written(tmp_path)
    write_rejudged(proposal, _record(), REJUDGED)
    damage(proposal.folder / REJUDGED_FOLDER)
    with pytest.raises(InputError, match=re.escape(message)):
        read_rejudged(proposal)
```

In `tests/test_proposal_kicad.py`, replace:

```python
from datetime import datetime, timedelta, timezone
```

with:

```python
import hashlib
from datetime import datetime, timedelta, timezone
```

In `tests/test_proposal_kicad.py`, replace:

```text
        changes_sha256=changes_digest(calls),
```

with:

```text
        judged_sha256=hashlib.sha256(judged.encode("utf-8")).hexdigest(),
        changes_sha256=changes_digest(calls),
```

- [ ] **Step 2: Run the tests to see them fail**

Run each file on its own (a collection error stops the others):

- `.venv/bin/python -m pytest tests/test_review_apply.py -q` and `tests/test_mcp_kicad.py`: collection error
  `ImportError: cannot import name 'judge_again' from 'kicad_skill.adapters.operations.placement_review'` (the
  fixture module imports it)
- `.venv/bin/python -m pytest tests/test_proposal.py -q`: collection error `ImportError: cannot import name
  'MAX_REJUDGED_BYTES' from 'kicad_skill.adapters.operations.proposal'`
- `.venv/bin/python -m pytest tests/test_proposal_kicad.py -q`: `1 failed`, `ValidationError: 1 validation error for
  ProposalReport ... extra_forbidden` (`judged_sha256` is not a field yet)

The assertion-level RED is the battery of Step 5.

- [ ] **Step 3: Implement**

`src/kicad_skill/adapters/operations/review_apply.py` (new file):

```python
"""``board apply-review``: write what a placement review proposed, once the user has looked at it.

A proposal folder (:mod:`~kicad_skill.adapters.operations.proposal`) lies beside its board, so the board is the
folder's sibling named in the report. Before anything else every input the review read (the board, its project
files, the roles file) must still hold the sha256 the report recorded: the moves are relative, so on a board that
changed since (routed, edited, another board put in its place) they would put parts where nobody judged them.

* **Untrimmed** (``changes.json`` holds the bytes the review wrote, its sha256 the report's): the judged board
  stored in the folder is written as it is, through the write guard, so what was judged is what is written and a
  routed board is not routed again. A stored board that is not the one the review judged (its sha256 differs) is
  refused.
* **Trimmed** (``changes.json`` changed: calls removed, reordered or edited): two calls (user decision D3). The
  first judges what is left again, call by call, on a fresh copy of the board, exactly as the review judged its
  calls (:func:`~kicad_skill.adapters.operations.placement_review.judge_again`), places an unrouted board's moved
  labels again, stores the result in the folder (:func:`~kicad_skill.adapters.operations.proposal.write_rejudged`),
  writes nothing to the board and answers ``no`` with the new keys. Every call must be judged better again; when
  one is not, nothing is stored and the answer names it. An empty list has nothing to judge. Then ``--accept``
  writes exactly the stored board, refused when ``changes.json`` changed again since, when the stored board or the
  inputs it was judged from are not the ones recorded, or when nothing is stored.

Every write goes through the write guard: a KiCad lock refuses it, and a tracked board with uncommitted changes is
refused unless ``force``.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, guarded_write
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.operations.place_auto import LabelData
from kicad_skill.adapters.operations.placement_review import judge_again, labelled_board, read_inputs
from kicad_skill.adapters.operations.proposal import (
    BoardKey,
    RejudgedRecord,
    changed_inputs,
    drop_rejudged,
    file_sha256,
    read_proposal,
    read_rejudged,
    write_rejudged,
)
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, write_data

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.proposal import Proposal

__all__ = ["ApplyReviewData", "ApplyStep", "apply_review"]

_COMMAND = "board apply-review"


class ApplyStep(str, Enum):
    """What one ``board apply-review`` call did; only ``written`` wrote the board, only ``rejudged`` stored one."""

    WRITTEN = "written"
    REJUDGED = "rejudged"
    INPUTS_CHANGED = "inputs-changed"
    STORED_CHANGED = "stored-changed"
    EMPTY = "empty"
    NOT_BETTER = "not-better"
    NOTHING_TO_ACCEPT = "nothing-to-accept"
    CHANGED_AGAIN = "changed-again"


class ApplyReviewData(BaseModel, frozen=True):
    """What ``board apply-review`` did.

    Attributes:
        proposal: the proposal folder.
        board: the board it applies to: the folder's sibling the report names.
        step: what this call did.
        trimmed: whether ``changes.json`` changed since the review wrote it.
        calls: the calls ``changes.json`` holds now.
        changed: the inputs whose sha256 differs from the report's, or that are missing (``inputs-changed``).
        not_better: the first call, counted from 1, that was not judged better again (``not-better``); else ``None``.
        routed: whether the board was judged routed.
        before: the board's key before the calls written or stored; ``None`` when none were.
        after: the key after them; ``None`` when none were.
        cumulative: the key after each of them.
        labels: the label run on the stored re-judged board (``rejudged``, unrouted); else ``None``.
        rejudged: the stored re-judged board (``rejudged``, and ``written`` from it with ``--accept``); else ``None``.
        write: the board write (``written``); else ``None``.
        seconds: wall time.
    """

    proposal: str
    board: str
    step: ApplyStep
    trimmed: bool
    calls: int
    changed: list[str]
    not_better: int | None
    routed: bool
    before: BoardKey | None
    after: BoardKey | None
    cumulative: list[BoardKey]
    labels: LabelData | None
    rejudged: str | None
    write: WriteData | None
    seconds: float


@dataclass(frozen=True)
class _Keys:
    """The keys of what was written or stored: before, after, and after each call."""

    before: BoardKey
    after: BoardKey
    cumulative: tuple[BoardKey, ...]


@dataclass(frozen=True)
class _Stored:
    """A board stored in the proposal folder, the sha256 it was judged with, its keys, and whether it is a re-judge."""

    board: Path
    sha256: str
    keys: _Keys
    rejudged: bool = False


@dataclass(frozen=True)
class _Call:
    """One call: the proposal as read, the board it applies to, and when the call started."""

    read: Proposal
    target: Path
    started: float


def apply_review(proposal: str | Path, *, settings: KrtSettings, accept: bool = False, force: bool = False) -> Outcome:
    """Write what the review in the folder ``proposal`` proposed, or judge a trimmed list again (see the module text).

    Args:
        proposal: the proposal folder.
        settings: the router build: it places an unrouted trimmed list's labels and judges a routed one.
        accept: write the re-judge an earlier call stored for the trimmed list as it is now.
        force: overwrite a tracked board with uncommitted changes (a ``.bak`` keeps them); a KiCad lock refuses
            whatever it says.

    Returns:
        ``yes`` when the board was written; ``no`` with ``data.step`` saying why not, a trimmed list judged again
        and stored (``rejudged``) included, or with the write guard's refusal (``RefusedData``).

    Raises:
        InputError: the folder is not a proposal, or a file in it is missing, too large or malformed; or a move of a
            trimmed list names a part the board lacks or cannot move.
        KicadCliError: kicad-cli is missing when a trimmed list of a routed board is judged.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, ReportError: the router could not be built or
            run for a trimmed list.
        OSError: the stored re-judge could not be written or removed.
    """
    started = time.monotonic()
    read = read_proposal(proposal)
    call = _Call(read, read.folder.parent / read.report.board, started)
    changed = changed_inputs(read, read.folder.parent)
    if changed:
        return _answer(call, ApplyStep.INPUTS_CHANGED, changed=changed)
    if accept:
        return _accept(call, force=force)
    if read.trimmed:
        return _rejudge(call, settings=settings)
    report = read.report
    stored = _Stored(read.board, report.judged_sha256, _Keys(report.before, report.after, report.cumulative))
    return _write(call, stored, force=force)


def _accept(call: _Call, *, force: bool) -> Outcome:
    """Write the stored re-judge when it is the one of ``changes.json`` as it is now and of the review's inputs."""
    read = call.read
    stored = read_rejudged(read)
    if stored is None:
        return _answer(call, ApplyStep.NOTHING_TO_ACCEPT)
    record = stored.record
    if record.changes_sha256 != read.changes_sha256:
        return _answer(call, ApplyStep.CHANGED_AGAIN)
    if record.inputs != read.report.inputs:
        return _answer(call, ApplyStep.STORED_CHANGED)
    keys = _Keys(record.before, record.after, record.cumulative)
    board = _Stored(stored.board, record.board_sha256, keys, rejudged=True)
    return _write(call, board, force=force)


def _write(call: _Call, stored: _Stored, *, force: bool) -> Outcome:
    """Write the ``stored`` board to ``target`` byte for byte through the write guard, if it is the one judged.

    It is hashed a piece at a time first, so a file grown by hand is never read whole, and its bytes are hashed
    again as read, so a file changed between the two is not written.
    """
    if file_sha256(stored.board) != stored.sha256:
        return _answer(call, ApplyStep.STORED_CHANGED)
    content = stored.board.read_bytes()
    if hashlib.sha256(content).hexdigest() != stored.sha256:
        return _answer(call, ApplyStep.STORED_CHANGED)
    try:
        done = guarded_write(call.target, content, force=force)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    data = _data(call, ApplyStep.WRITTEN, keys=stored.keys)
    rejudged = str(stored.board) if stored.rejudged else None
    update = {"write": write_data(done.decision, done.summary), "rejudged": rejudged}
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data.model_copy(update=update))


def _rejudge(call: _Call, *, settings: KrtSettings) -> Outcome:
    """Judge the trimmed list again on a fresh copy of the board, every call better again, and store the result."""
    read = call.read
    drop_rejudged(read)
    if not read.changes:
        return _answer(call, ApplyStep.EMPTY)
    if read.report.routed:
        find_kicad_cli()
    installation = provision(settings).installation
    roles = None if read.report.roles is None else str(read.folder.parent / read.report.roles)
    given = read_inputs(call.target, roles)
    judged = judge_again(given, read.changes, settings=settings)
    if len(judged.calls) < len(read.changes) or judged.before is None:
        return _answer(call, ApplyStep.NOT_BETTER, not_better=len(judged.calls) + 1)
    labels, board = labelled_board(installation, judged, routed=read.report.routed)
    record = RejudgedRecord(
        changes_sha256=read.changes_sha256,
        inputs=given.inputs,
        board_sha256=hashlib.sha256(board.encode("utf-8")).hexdigest(),
        routed=read.report.routed,
        before=judged.before,
        after=judged.cumulative[-1],
        cumulative=judged.cumulative,
    )
    stored = write_rejudged(read, record, board)
    keys = _Keys(record.before, record.after, record.cumulative)
    data = _data(call, ApplyStep.REJUDGED, keys=keys)
    update = {"labels": labels, "rejudged": str(stored.board)}
    return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update=update))


def _answer(
    call: _Call, step: ApplyStep, *, changed: list[str] | None = None, not_better: int | None = None
) -> Outcome:
    """A ``no`` for ``step``: nothing written and nothing stored."""
    data = _data(call, step, keys=None)
    update = {"changed": changed or [], "not_better": not_better}
    return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update=update))


def _data(call: _Call, step: ApplyStep, *, keys: _Keys | None) -> ApplyReviewData:
    """The call's data, the keys those of what it wrote or stored."""
    read = call.read
    return ApplyReviewData(
        proposal=str(read.folder),
        board=str(call.target),
        step=step,
        trimmed=read.trimmed,
        calls=len(read.changes),
        changed=[],
        not_better=None,
        routed=read.report.routed,
        before=None if keys is None else keys.before,
        after=None if keys is None else keys.after,
        cumulative=[] if keys is None else list(keys.cumulative),
        labels=None,
        rejudged=None,
        write=None,
        seconds=round(time.monotonic() - call.started, 1),
    )
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```python
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
```

with:

```python
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
@cli_board.command("draw-routes", context_settings=CLICK_CONTEXT_SETTINGS)
```

with:

```text
@cli_board.command("apply-review", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("proposal")
@option(
    "--accept",
    is_flag=True,
    default=False,
    help="Write the board an earlier call judged and stored for the trimmed changes.json as it is now.",
)
@option("--force", is_flag=True, default=False, help=_FORCE_HELP)
@output_options
def cli_board_apply_review(*, proposal: str, accept: bool, force: bool, json_out: bool, json_bare: bool) -> None:
    """Write the board a placement review proposed in the folder PROPOSAL (from board review-placement).

    Refused when the board, its project files or the roles file changed since the review (they are named). With
    changes.json as the review wrote it, the judged board stored in PROPOSAL is written as it is. With calls removed,
    reordered or edited, the first call judges what is left again on a fresh copy of the board, stores the result in
    PROPOSAL and answers no with the new keys, writing nothing; run it again with --accept to write that stored board
    (refused if changes.json changed again). The answer is yes when the board was written.

    \f
    Example:
        >>> import json
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> args = ["board", "apply-review", "notes.txt", "--json-bare"]
        >>> result = CliRunner().invoke(cli, args, obj=build_testing)
        >>> result.exit_code, json.loads(result.stdout)["type"]
        (2, 'InputError')
    """
    section = _config_section()

    def action() -> Outcome:
        return apply_review(proposal, settings=settings_from_config(section), accept=accept, force=force)

    run_operation("board apply-review", output_mode(json_out=json_out, json_bare=json_bare), action)


@cli_board.command("draw-routes", context_settings=CLICK_CONTEXT_SETTINGS)
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```python
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
```

with:

```python
from kicad_skill.adapters.operations.review_apply import apply_review
from kicad_skill.adapters.operations.route_order import order_request, route_board_ordered
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
    "board_apply_moves",
```

with:

```text
    "board_apply_review",
    "board_apply_moves",
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
board_problems, board_area (board_area_render draws it) and board_nearest_fit read a routed board for repair;
```

with:

```text
board_apply_review writes what such a folder proposes (trimmed: judged again first, then accept=true writes it);
board_problems, board_area (board_area_render draws it) and board_nearest_fit read a routed board for repair;
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
    def board_apply_moves(*, board: str, moves: MovesArgs, force: bool = False) -> dict[str, Any]:
```

with:

```text
    def board_apply_review(*, proposal: str, accept: bool = False, force: bool = False) -> dict[str, Any]:
        """Write the board a placement review proposed in the folder proposal (from board_review_placement), through
        the write guard. Refused when the board, its project files or the roles file changed since the review
        (data.changed names them). With changes.json as the review wrote it, the judged board stored in the folder is
        written as it is (answer yes). With calls removed, reordered or edited, a call without accept judges what is
        left again on a fresh copy, stores the result in the folder and answers no with data.step "rejudged" and
        the new keys, writing nothing; a call with accept=true then writes that stored board (refused when
        changes.json changed again). data.step says what the call did."""
        return _envelope(
            lambda: apply_review(proposal, settings=settings_from_config(krt_section), accept=accept, force=force)
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def board_apply_moves(*, board: str, moves: MovesArgs, force: bool = False) -> dict[str, Any]:
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    "ReviewData",
```

with:

```text
    "JudgedCalls",
    "ReviewData",
    "ReviewInputs",
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    "review_brief",
```

with:

```text
    "judge_again",
    "labelled_board",
    "read_inputs",
    "review_brief",
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```python
class _Given:
    """The board and the roles file as the review read them once, and every input file hashed as read."""
```

with:

```python
class ReviewInputs:
    """The board and the roles file as a review (or ``board apply-review``) read them once, every input hashed as read.

    Attributes:
        pcb: the board file.
        text: the board as read.
        roles: the roles file as read; ``None`` when none was given.
        roles_name: the roles file's name among ``inputs``; ``None`` when none was given.
        order: the roles the judge reads, from the roles file.
        inputs: the board, its project files that exist, and the roles file, each with its sha256.
    """
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    order: OrderRequest
```

with:

```text
    roles_name: str | None
    order: OrderRequest
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```python
class _Judged:
    """The proposed calls judged again, the key before them and after each, the parts moved and the board left."""
```

with:

```python
class JudgedCalls:
    """Calls judged again in order: those judged better, the key before them and after each, the parts moved, the board.

    Attributes:
        calls: the calls judged better, in order, up to the first that was not.
        before: the key before the first call; ``None`` when none was judged better.
        cumulative: the key after each call judged better.
        moved: every part those calls moved, each once.
        text: the board after them.
    """
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    judged: _Judged
```

with:

```text
    judged: JudgedCalls
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    given = _given(board, request.roles_file)
```

with:

```text
    given = read_inputs(board, request.roles_file)
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
            changes_sha256=changes_digest(review.judged.calls),
```

with:

```text
            roles=given.roles_name,
            judged_sha256=hashlib.sha256(review.stored.encode("utf-8")).hexdigest(),
            changes_sha256=changes_digest(review.judged.calls),
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
def _given(board: str | Path, roles_file: str | None) -> _Given:
    """The board and the roles file read once and checked, every input file hashed as it was read.
```

with:

```text
def read_inputs(board: str | Path, roles_file: str | None) -> ReviewInputs:
    """The board and the roles file read once and checked, every input file hashed as it was read.

    Args:
        board: the board.
        roles_file: its roles file; ``None`` for none.
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    roles = None
    order = OrderRequest()
    if roles_file is not None:
        path = existing_file(roles_file, suffixes=(".toml",), role="roles file")
        roles = path.read_bytes()
        order = OrderRequest(given=given_roles_from_toml(_decoded(roles)))
        inputs.append(InputFile(name=input_name(path, pcb.parent), sha256=hashlib.sha256(roles).hexdigest()))
    return _Given(pcb=pcb, text=_decoded(content), roles=roles, order=order, inputs=tuple(inputs))
```

with:

```text
    if roles_file is None:
        return ReviewInputs(pcb, _decoded(content), None, None, OrderRequest(), tuple(inputs))
    path = existing_file(roles_file, suffixes=(".toml",), role="roles file")
    roles = path.read_bytes()
    order = OrderRequest(given=given_roles_from_toml(_decoded(roles)))
    name = input_name(path, pcb.parent)
    inputs.append(InputFile(name=name, sha256=hashlib.sha256(roles).hexdigest()))
    return ReviewInputs(pcb, _decoded(content), roles, name, order, tuple(inputs))
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```python
def _review(given: _Given, request: ReviewRequest, *, settings: KrtSettings, installation: KrtInstallation) -> _Review:
    """Run the agent, judge its kept calls again on a fresh copy, and place an unrouted board's moved labels."""
    run, calls = _run_agent(given, request)
    judged = _judge_again(given, calls.kept[:MAX_CHANGE_CALLS], settings=settings)
    routed = is_routed(read_board(given.text))
    labels, stored = (None, judged.text) if routed else _labelled(installation, judged)
```

with:

```python
def _review(
    given: ReviewInputs, request: ReviewRequest, *, settings: KrtSettings, installation: KrtInstallation
) -> _Review:
    """Run the agent, judge its kept calls again on a fresh copy, and place an unrouted board's moved labels."""
    run, calls = _run_agent(given, request)
    judged = judge_again(given, calls.kept[:MAX_CHANGE_CALLS], settings=settings)
    routed = is_routed(read_board(given.text))
    labels, stored = labelled_board(installation, judged, routed=routed)
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
def _run_agent(given: _Given, request: ReviewRequest) -> tuple[AgentRunData, JournalCalls]:
```

with:

```text
def _run_agent(given: ReviewInputs, request: ReviewRequest) -> tuple[AgentRunData, JournalCalls]:
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```python
def _judge_again(given: _Given, calls: Sequence[ChangeCall], *, settings: KrtSettings) -> _Judged:
    """Judge ``calls`` again in order on a fresh copy of the board as given, up to the first not judged better."""
    if not calls:
        return _Judged(text=given.text)
```

with:

```python
def judge_again(given: ReviewInputs, calls: Sequence[ChangeCall], *, settings: KrtSettings) -> JudgedCalls:
    """Judge ``calls`` again in order on a fresh copy of the board as given, up to the first not judged better.

    Each call is judged by :func:`~kicad_skill.adapters.operations.board_judge.judge_board_moves` on the copy the
    call before left, with the roles ``given`` read; so every call returned made the board better than the call
    before it did, and fewer calls than ``calls`` means one was not judged better.

    Args:
        given: the board and the roles as read.
        calls: the calls, in order.
        settings: the router build, which judges a routed board.

    Raises:
        InputError: a move names a part the board lacks or cannot move.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a routed copy could
            not be routed or checked.
    """
    if not calls:
        return JudgedCalls(text=given.text)
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    return _Judged(calls=tuple(kept), before=before, cumulative=tuple(keys), moved=tuple(moved), text=text)
```

with:

```text
    return JudgedCalls(calls=tuple(kept), before=before, cumulative=tuple(keys), moved=tuple(moved), text=text)
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
def _labelled(installation: KrtInstallation, judged: _Judged) -> tuple[LabelData | None, str]:
    """The unrouted judged board with its moved parts' labels placed again, and the label run.

    With no call proposed nothing moved and the board is as given. A label run that did not finish leaves the board
    as judged and says so in its ``log``.
    """
    if not judged.calls:
```

with:

```text
def labelled_board(installation: KrtInstallation, judged: JudgedCalls, *, routed: bool) -> tuple[LabelData | None, str]:
    """The judged board as it is stored, an unrouted one with its moved parts' labels placed again, and the label run.

    A routed board's labels were placed by each judged call (``board apply-moves`` places them), so it is stored as
    judged. With no call proposed nothing moved and the board is as given. A label run that did not finish leaves
    the board as judged and says so in its ``log``.

    Args:
        installation: the router build, whose label tool places the labels.
        judged: the calls judged again and the board they left.
        routed: whether the board held a track or a via.
    """
    if routed or not judged.calls:
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```text
    given: _Given, request: ReviewRequest, review: _Review, *, proposal: Path | None, started: float
) -> ReviewData:
    """The review's data; without a proposal no key, label or outline is reported."""
    judged = review.judged if proposal is not None else _Judged()
```

with:

```text
    given: ReviewInputs, request: ReviewRequest, review: _Review, *, proposal: Path | None, started: float
) -> ReviewData:
    """The review's data; without a proposal no key, label or outline is reported."""
    judged = review.judged if proposal is not None else JudgedCalls()
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
  the cumulative key after each call, the agent's run, the model, the time, and the sha256 of ``changes.json`` as
  written, so a reader can tell a list the user has trimmed since.

The user may edit ``changes.json`` (that is how a change is rejected) and anyone may edit the rest, so
:func:`read_proposal` reads both JSON files as untrusted input: each behind a byte cap checked as it is read, every
count capped, every file name checked to stay inside the folder, and every problem a typed
:class:`~kicad_skill.adapters.operations.inputs.InputError`.
```

with:

```text
  the cumulative key after each call, the agent's run, the model, the time, the sha256 of the judged board, and the
  sha256 of ``changes.json`` as written, so a reader can tell a list the user has trimmed since.

When the user trims the list, ``board apply-review`` judges what is left again and stores the result in the
subfolder :data:`REJUDGED_FOLDER`: the re-judged board under the board's file name and its record
(:data:`REJUDGED_RECORD`, :class:`RejudgedRecord`), written last, which ``--accept`` writes from.

The user may edit ``changes.json`` (that is how a change is rejected) and anyone may edit the rest, so
:func:`read_proposal` and :func:`read_rejudged` read the JSON files as untrusted input: each behind a byte cap
checked as it is read, every count capped, every file name checked to stay inside the folder, and every problem a
typed :class:`~kicad_skill.adapters.operations.inputs.InputError`.
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```python
import tempfile
```

with:

```python
import shutil
import tempfile
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
    "MAX_REPORT_BYTES",
```

with:

```text
    "MAX_REJUDGED_BYTES",
    "MAX_REPORT_BYTES",
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
    "RENDER_AFTER",
    "RENDER_BEFORE",
```

with:

```text
    "REJUDGED_FOLDER",
    "REJUDGED_RECORD",
    "RENDER_AFTER",
    "RENDER_BEFORE",
    "BoardKey",
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
    "ReviewedBoard",
```

with:

```text
    "Rejudged",
    "RejudgedRecord",
    "ReviewedBoard",
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
    "encode_changes",
```

with:

```text
    "drop_rejudged",
    "encode_changes",
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
    "write_proposal",
```

with:

```text
    "read_rejudged",
    "write_proposal",
    "write_rejudged",
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```python
MAX_REPORT_BYTES = 16 << 20
```

with:

```python
MAX_REPORT_BYTES = 16 << 20

#: The subfolder holding a trimmed list's re-judged board and its record.
REJUDGED_FOLDER = "rejudged"

#: The re-judge's record in :data:`REJUDGED_FOLDER`; written last, so a subfolder without it holds nothing stored.
REJUDGED_RECORD = "rejudged.json"

#: The largest re-judge record read, in bytes: its bulk is the keys after each call (at most 32, each a few hundred
#: bytes), so a cap far above that refuses only a file grown by hand.
MAX_REJUDGED_BYTES = 1 << 20
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
        changes_sha256: the SHA-256 of ``changes.json`` as the review wrote it.
```

with:

```text
        roles: the roles file's name among ``inputs``; ``None`` when the review read none.
        judged_sha256: the SHA-256 of the judged board as the review stored it.
        changes_sha256: the SHA-256 of ``changes.json`` as the review wrote it.
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
    changes_sha256: str = Field(pattern=_SHA256)
```

with:

```text
    roles: str | None = Field(default=None, max_length=4096)
    judged_sha256: str = Field(pattern=_SHA256)
    changes_sha256: str = Field(pattern=_SHA256)
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
        kind = MoveScore if self.routed else PlacementKeyData
        if any(type(key) is not kind for key in (self.before, self.after, *self.cumulative)):
            raise ValueError(f"routed is {str(self.routed).lower()}, so every key must be a {kind.__name__}")
        return self
```

with:

```text
        _check_key_kinds((self.before, self.after, *self.cumulative), routed=self.routed)
        return self

    @model_validator(mode="after")
    def _board_and_roles_are_inputs(self) -> ProposalReport:
        """The board and the roles file are among the inputs, so their sha256 is checked before anything is applied."""
        names = {entry.name for entry in self.inputs}
        missing = [name for name in (self.board, self.roles) if name is not None and name not in names]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be among the inputs")
        return self


def _check_key_kinds(keys: Sequence[BoardKey], *, routed: bool) -> None:
    """Refuse ``keys`` unless every one is of the kind ``routed`` says.

    Raises:
        ValueError: a key of the other kind.
    """
    kind = MoveScore if routed else PlacementKeyData
    if any(type(key) is not kind for key in keys):
        raise ValueError(f"routed is {str(routed).lower()}, so every key must be a {kind.__name__}")
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
        ValueError: ``report`` names another change list than ``changes``.
```

with:

```text
        ValueError: ``report`` names another change list than ``changes``, or another judged board than
            ``board.judged``.
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
    (folder / PROPOSAL_CHANGES).write_bytes(encoded)
    (folder / report.board).write_bytes(board.judged.encode("utf-8"))
```

with:

```text
    judged = board.judged.encode("utf-8")
    if hashlib.sha256(judged).hexdigest() != report.judged_sha256:
        raise ValueError("the report's judged_sha256 is not the digest of the judged board it is written with")
    (folder / PROPOSAL_CHANGES).write_bytes(encoded)
    (folder / report.board).write_bytes(judged)
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```text
def _capped_json(path: Path, cap: int) -> tuple[bytes, object]:
```

with:

```text
class RejudgedRecord(BaseModel, frozen=True, extra="forbid"):
    """``rejudged/rejudged.json``: a trimmed change list judged again, kept for ``board apply-review --accept``.

    Attributes:
        changes_sha256: the SHA-256 of ``changes.json`` as it was judged.
        inputs: the input files as the re-judge read them.
        board_sha256: the SHA-256 of the re-judged board stored beside the record.
        routed: whether the board held a track or a via, which decides the kind of every key.
        before: the board's key before the first call.
        after: the key after the last call.
        cumulative: the key after each call, in order; the last is ``after``.
    """

    changes_sha256: str = Field(pattern=_SHA256)
    inputs: tuple[InputFile, ...] = Field(min_length=1, max_length=_MAX_INPUTS)
    board_sha256: str = Field(pattern=_SHA256)
    routed: bool
    before: BoardKey
    after: BoardKey
    cumulative: tuple[BoardKey, ...] = Field(min_length=1, max_length=MAX_CHANGE_CALLS)

    @model_validator(mode="after")
    def _one_kind_of_key(self) -> RejudgedRecord:
        """Every key is of the kind ``routed`` says."""
        _check_key_kinds((self.before, self.after, *self.cumulative), routed=self.routed)
        return self


@dataclass(frozen=True)
class Rejudged:
    """A stored re-judge as read.

    Attributes:
        record: its record.
        board: the re-judged board file.
    """

    record: RejudgedRecord
    board: Path


def write_rejudged(proposal: Proposal, record: RejudgedRecord, board: str) -> Rejudged:
    """Store ``board``, a trimmed list's re-judged board, and its ``record`` in the proposal, the record last.

    A re-judge stored before is removed first: only the last one can be accepted.

    Raises:
        ValueError: ``record`` names another board than ``board``.
        OSError: a file could not be written.
    """
    encoded = board.encode("utf-8")
    if hashlib.sha256(encoded).hexdigest() != record.board_sha256:
        raise ValueError("the record's board_sha256 is not the digest of the board it is stored with")
    drop_rejudged(proposal)
    folder = proposal.folder / REJUDGED_FOLDER
    folder.mkdir()
    (folder / proposal.report.board).write_bytes(encoded)
    (folder / REJUDGED_RECORD).write_bytes(record.model_dump_json(indent=2).encode("utf-8") + b"\n")
    return Rejudged(record=record, board=folder / proposal.report.board)


def read_rejudged(proposal: Proposal) -> Rejudged | None:
    """The re-judge stored in ``proposal``, read as untrusted input; ``None`` when none is stored.

    A subfolder without its record holds nothing stored: the record is written last.

    Raises:
        InputError: the record cannot be read, is larger than its cap, is not JSON or does not fit its shape; or the
            re-judged board is missing.
    """
    folder = proposal.folder / REJUDGED_FOLDER
    record_file = folder / REJUDGED_RECORD
    try:
        record_file.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise InputError(f"cannot read {record_file}: {error.strerror}") from None
    record = validated(RejudgedRecord, _capped_json(record_file, MAX_REJUDGED_BYTES)[1], source=record_file)
    board = folder / proposal.report.board
    if not board.is_file():
        raise InputError(f"{folder} holds no re-judged board {proposal.report.board}")
    return Rejudged(record=record, board=board)


def drop_rejudged(proposal: Proposal) -> None:
    """Remove the re-judge stored in ``proposal``, if one is.

    Raises:
        OSError: it could not be removed.
    """
    try:
        shutil.rmtree(proposal.folder / REJUDGED_FOLDER)
    except FileNotFoundError:
        return


def _capped_json(path: Path, cap: int) -> tuple[bytes, object]:
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_review_apply.py tests/test_proposal.py tests/test_proposal_kicad.py tests/test_placement_review.py tests/test_placement_review_kicad.py src/kicad_skill/adapters/operations/review_apply.py src/kicad_skill/adapters/operations/proposal.py -q -rs --durations=3`
Expected: `91 passed`, nothing skipped on a POSIX host with kicad-cli. Measured on this task's code (Task 8's tree
with these blocks applied): 91 passed in 21 s; the slowest are Task 8's own (its timeout test 10.5 s); no
apply-review test is among the three slowest (each under 1.9 s), the trimmed ones with the stand-in router build.
Run: `.venv/bin/python -m pytest tests/test_cli_docstring_examples.py -q -k review`
Expected: `4 passed` (the review's and apply-review's docstring examples).
Run: `KICAD_SKILL_REAL_THT_BOARD=<folder of the pwm THT board> .venv/bin/python -m pytest tests/test_mcp_kicad.py tests/test_mcp_server.py -q -rs`
Expected: `10 passed`, nothing skipped. The every-tool test now also calls `board_apply_review` on an untrimmed
proposal beside a four-part board: answer yes, step written, decision allow_with_backup (measured: 10 passed in
28 s, the every-tool test 20 s).

- [ ] **Step 5: Mutation battery**

`<scratchpad>/arms-apply-9.json`, run from the worktree: one arm per refusal, per D3 clause, per write decision and
per new report and record check:

```json
{
 "tests": [
  "tests/test_review_apply.py",
  "tests/test_proposal.py",
  "tests/test_placement_review.py",
  "tests/test_placement_review_kicad.py"
 ],
 "arms": [
  {
   "label": "changed inputs not checked",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    if changed:\n        return _answer(call, ApplyStep.INPUTS_CHANGED, changed=changed)\n",
   "new": ""
  },
  {
   "label": "the board as stored in the proposal is the target",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "call = _Call(read, read.folder.parent / read.report.board, started)",
   "new": "call = _Call(read, read.board, started)"
  },
  {
   "label": "--accept ignored",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    if accept:\n        return _accept(call, force=force)\n",
   "new": ""
  },
  {
   "label": "a trimmed list written as the review judged it",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    if read.trimmed:\n        return _rejudge(call, settings=settings)\n",
   "new": ""
  },
  {
   "label": "the stored board written without its sha256 checked",
   "mutations": [
    {
     "file": "src/kicad_skill/adapters/operations/review_apply.py",
     "old": "    if file_sha256(stored.board) != stored.sha256:\n",
     "new": "    if False:\n"
    },
    {
     "file": "src/kicad_skill/adapters/operations/review_apply.py",
     "old": "    if hashlib.sha256(content).hexdigest() != stored.sha256:\n",
     "new": "    if False:\n"
    }
   ]
  },
  {
   "label": "the write guard told to force",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "done = guarded_write(call.target, content, force=force)",
   "new": "done = guarded_write(call.target, content, force=True)"
  },
  {
   "label": "--accept with nothing stored writes the review's board",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    if stored is None:\n        return _answer(call, ApplyStep.NOTHING_TO_ACCEPT)\n",
   "new": "    if stored is None:\n        report = read.report\n        keys = _Keys(report.before, report.after, report.cumulative)\n        return _write(call, _Stored(read.board, report.judged_sha256, keys), force=force)\n"
  },
  {
   "label": "--accept after changes.json changed again",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    if record.changes_sha256 != read.changes_sha256:\n        return _answer(call, ApplyStep.CHANGED_AGAIN)\n",
   "new": ""
  },
  {
   "label": "--accept of a re-judge made from other inputs",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    if record.inputs != read.report.inputs:\n        return _answer(call, ApplyStep.STORED_CHANGED)\n",
   "new": ""
  },
  {
   "label": "--accept writes the review's board, not the stored re-judge",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "board = _Stored(stored.board, record.board_sha256, keys, rejudged=True)",
   "new": "board = _Stored(read.board, read.report.judged_sha256, keys, rejudged=True)"
  },
  {
   "label": "an earlier re-judge kept when the list is judged again",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    read = call.read\n    drop_rejudged(read)\n",
   "new": "    read = call.read\n"
  },
  {
   "label": "an empty list answered as one not judged better",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    if not read.changes:\n        return _answer(call, ApplyStep.EMPTY)\n",
   "new": "    if not read.changes:\n        return _answer(call, ApplyStep.NOT_BETTER)\n"
  },
  {
   "label": "the re-judge made on the proposal's judged board",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "given = read_inputs(call.target, roles)",
   "new": "given = read_inputs(read.board, roles)"
  },
  {
   "label": "the re-judge without the roles file",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "roles = None if read.report.roles is None else str(read.folder.parent / read.report.roles)",
   "new": "roles = None"
  },
  {
   "label": "a list with a call not judged better again stored",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "if len(judged.calls) < len(read.changes) or judged.before is None:",
   "new": "if judged.before is None:"
  },
  {
   "label": "the call not judged better counted from 0",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "not_better=len(judged.calls) + 1)",
   "new": "not_better=len(judged.calls))"
  },
  {
   "label": "the re-judge's key before taken after its first call",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "        before=judged.before,\n        after=judged.cumulative[-1],\n",
   "new": "        before=judged.cumulative[0],\n        after=judged.cumulative[-1],\n"
  },
  {
   "label": "the re-judge answers yes",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    update = {\"labels\": labels, \"rejudged\": str(stored.board)}\n    return Outcome(command=_COMMAND, answer=Answer.NO,",
   "new": "    update = {\"labels\": labels, \"rejudged\": str(stored.board)}\n    return Outcome(command=_COMMAND, answer=Answer.YES,"
  },
  {
   "label": "the re-judge writes the board",
   "file": "src/kicad_skill/adapters/operations/review_apply.py",
   "old": "    stored = write_rejudged(read, record, board)\n",
   "new": "    stored = write_rejudged(read, record, board)\n    call.target.write_text(board, encoding=\"utf-8\")\n"
  },
  {
   "label": "the re-judge's labels never placed",
   "file": "src/kicad_skill/adapters/operations/placement_review.py",
   "old": "    if routed or not judged.calls:\n",
   "new": "    if True:\n"
  },
  {
   "label": "the re-judge record never written",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    (folder / REJUDGED_RECORD).write_bytes(",
   "new": "    (folder / \"elsewhere.json\").write_bytes("
  },
  {
   "label": "a stored re-judge without its board read",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if not board.is_file():\n        raise InputError(f\"{folder} holds no re-judged board",
   "new": "    if False:\n        raise InputError(f\"{folder} holds no re-judged board"
  },
  {
   "label": "the re-judge record read uncapped",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "_capped_json(record_file, MAX_REJUDGED_BYTES)",
   "new": "_capped_json(record_file, MAX_REJUDGED_BYTES + 1)"
  },
  {
   "label": "a report naming another judged board written",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "    if hashlib.sha256(judged).hexdigest() != report.judged_sha256:\n",
   "new": "    if False:\n"
  },
  {
   "label": "a report without the board or the roles among its inputs read",
   "file": "src/kicad_skill/adapters/operations/proposal.py",
   "old": "        if missing:\n            raise ValueError(f\"{', '.join(missing)} must be among the inputs\")\n",
   "new": ""
  },
  {
   "label": "the CLI drops --accept",
   "file": "src/kicad_skill/adapters/cli/commands/routing.py",
   "old": "apply_review(proposal, settings=settings_from_config(section), accept=accept, force=force)",
   "new": "apply_review(proposal, settings=settings_from_config(section), accept=False, force=force)"
  }
 ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-apply-9.json --timeout 900 --log-dir <scratchpad>/arms-apply-9-logs`
Expected: baseline green first and last, every arm KILLED. Measured on this task's code (the clone with these blocks applied): baseline GREEN first
and last, 26 of 26 arms KILLED. Two arms first written more coarsely were killed by an error rather than an
assertion and were narrowed to the arms shown: removing the empty-list check made the re-judge fail on a list
with no call (now: the empty list answered as `not-better`), and a 1 TiB cap made the read allocate past memory
(now: the cap one byte higher, so the planted file one byte over the cap is read and refused for something else).

D3, clause by clause (user decision, verbatim: "First `apply-review P` re-judges the trimmed list, stores the
re-judged board and its key in the proposal folder, writes nothing and answers 'no' with the key. Then
`apply-review P --accept` writes exactly that stored board, refused if changes.json changed again."):

| Clause | Step 3 code | Test | Arm |
|---|---|---|---|
| first call re-judges the trimmed list | `apply_review` -> `_rejudge` -> `judge_again` | `test_a_trimmed_list_is_judged_again_and_stored_and_the_board_is_not_written`, the reorder test | a trimmed list written as the review judged it; the re-judge made on the proposal's judged board; the re-judge without the roles file |
| stores the re-judged board and its key | `write_rejudged` (`rejudged/<board>`, `rejudged.json` last) | the same test, `test_a_stored_re_judge_reads_back_as_stored_and_none_is_read_where_none_is_stored` | the re-judge record never written; the re-judge's key before taken after its first call |
| writes nothing | `_rejudge` writes only under `rejudged/` | the same test (`pcb.read_bytes() == before`) | the re-judge writes the board |
| answers no with the key | `_rejudge` returns `Answer.NO`, `before`/`after`/`cumulative` | `_apply` (answer per step), the same test | the re-judge answers yes |
| `--accept` writes exactly that stored board | `_accept` -> `_write` of `rejudged/<board>` | `test_accept_writes_exactly_the_stored_re_judged_board` | --accept ignored; --accept writes the review's board, not the stored re-judge; the stored board written without its sha256 checked |
| refused if changes.json changed again | `_accept`: record `changes_sha256` against the file's now | `test_accept_after_changes_json_changed_again_is_refused` | --accept after changes.json changed again |

- [ ] **Step 6: Gate and commit**

Gate as in Global Constraints (the full suite runs `tests/test_mcp_kicad.py` only with `KICAD_SKILL_REAL_THT_BOARD`
set; set it for this task's gate); on `ALL GATES PASSED`, write the message to a file in its own command, then
`git add src/kicad_skill/adapters/operations/review_apply.py src/kicad_skill/adapters/operations/proposal.py
src/kicad_skill/adapters/operations/placement_review.py src/kicad_skill/adapters/cli/commands/routing.py
src/kicad_skill/adapters/mcp_server/server.py tests/test_review_apply.py tests/proposal_fixtures.py
tests/test_proposal.py tests/test_proposal_kicad.py tests/test_mcp_kicad.py` and `git commit -F <file>`.
Subject: `board apply-review: write a placement review's proposal, a trimmed list judged again first`.

### Task 10: `place-auto --place-only`, the best placement without routing

Design section 1 (Place only): `board place-auto --place-only` lets KRT place the seeds and routes none of them:
each seed is judged by its placement key (Task 5) and the best is written, so a placement review (Task 8) can look
at it before anything is routed. No ground repair, no LLM step. The help text carries the design's warning: the
routed judge across all seeds is what matters; on the pwm SMD board the seeds' routed scores ranged from 549 to
1130, so a placement-only pick can choose a seed that routes worse.

What this task decides (the questions the design and the decomposition leave open):

- **What a place-only seed goes through**: the placer, then the thermal-window step (electrolytics moved out of a
  hot part's way, `cool_seed` and the re-placement around them), then the traced ground outlines
  (`with_ground_outlines`, as step 3 of a routed seed). The window step is placement, not routing, so it stays;
  the outlines stay because `route all` refuses a board whose two grounds have no zone, so a place-only board
  written without them could not be routed next. What it skips: routing, the ground repair search, the LLM step.
- **The key**: `placement_key(board, roles=derive_roles(board, given=<the caller's roles>))` on the seed as it will
  be written (outlines included). That is `board judge-moves`' derivation for an unrouted board without a netlist,
  so the key reported for the written seed is the `before` a review of that board starts from; the label step
  after the pick moves no part, so it leaves the key as it is. A `--netlist` still names the blocks for the placer,
  as on a routed run; the key is derived as `judge-moves` derives it with no netlist (the board and the roles
  file).
- **The pick**: the seed with the smallest key; an illegal seed (KRT lists parts it could not place) is never
  chosen, as on a routed run. Seeds are listed best first by the same key. Ties keep the placer's order.
- **Options refused with it**: `--repair-search`, `--repair-llm`, `--llm-model` and `--llm-max-usd`, each when set
  away from its default (nothing would read them; an option taken silently would read as applied). `InputError`,
  exit 2, before anything is built; the message names both spellings (`--repair-llm (repair_llm)`) for the CLI and
  the MCP caller. An option given at its default value is not refused: it asks for nothing a run without it would
  not do. `--seeds`, `--jobs`, `--fixed`, `--roles`, `--netlist` and `--force` work as on a routed run.
- **The answer**: `yes` when the best seed was written and its key has no refused part and no lint error; `no`
  otherwise (the board is still written, as a routed run writes a best seed that still has errors), when the write
  was refused, or when no seed was placed legally. Exit 0 for yes, 1 for no, 2 for a refused input or a failed
  tool.
- **What only routing fills** is `null`, never a zero that reads as a measurement (variant table below).

| Field (`data.seeds[]`)                                                | Routed seed                      | Illegal seed (either run) | Place-only seed                   |
|-----------------------------------------------------------------------|----------------------------------|---------------------------|-----------------------------------|
| `unconnected`, `drc_errors`                                           | measured, or null when it failed | null                      | null                              |
| `track_mm`, `signal_vias`, `cost`                                     | measured                         | null (was 0)              | null                              |
| `outside_pour`, `pour_strips`, `pour_split`                           | measured                         | null (was `[]`, 0, false) | measured from the traced outlines |
| `moved_to_window`, `outside_window`                                   | measured                         | `[]`                      | measured                          |
| `ground_turned`, `ground_reserved`, `ground_necked`, `ground_repairs` | measured                         | `""`, `[]`                | `""`, `[]` (no repair is run)     |
| `illegal`                                                             | `[]`                             | the parts KRT listed      | `[]`                              |
| `key`                                                                 | null                             | null                      | the placement key                 |
| `seconds`                                                             | routing and repairs              | 0.0                       | outlines and key                  |

| Field (`data`) | Routed run                           | Place-only run                            |
|----------------|--------------------------------------|-------------------------------------------|
| `chosen`       | the best routed seed; null if none   | the best-keyed legal seed; null if none   |
| `labels`       | the label step on the written board  | the same                                  |
| `write`        | the guard's decision                 | the same                                  |
| `llm`          | the LLM step when asked; else null   | always null (refused with `--place-only`) |
| `seeds`        | best first by unconnected, DRC, cost | best first by placement key               |

The illegal-seed fields that were `0`, `[]` and `false` become `null`: no routing ran for them, so a zero read as
"no track, no via, nothing left out of a pour". `_rank` treats a missing cost as 0 behind its `2**31` sentinels,
so the routed order is unchanged.

- **Where `PlacementKeyData` lives**: it moves from `board_judge` to `board_score`, beside `MoveScore`, because
  `place_auto` now reports it and `board_judge` imports `board_moves`, which imports `place_auto`: importing it from
  `board_judge` would close that cycle. No alias stays in `board_judge`; its importers (`proposal`,
  `placement_review` and three test modules) import it from `board_score`.

**Files:**
- Modify (replacements below): `src/kicad_skill/adapters/operations/place_auto.py` (the request field, the refusal,
  `PlaceSeedData`, `placed_only_seed`, the seed loop), `src/kicad_skill/adapters/operations/routing_inputs.py`
  (`PlaceAutoInput.place_only`), `src/kicad_skill/adapters/operations/board_score.py` and `board_judge.py` (the
  move), `src/kicad_skill/adapters/operations/proposal.py` and `placement_review.py` (imports),
  `src/kicad_skill/adapters/cli/commands/routing.py` (the option and its help),
  `src/kicad_skill/adapters/mcp_server/server.py` (the tool's docstring), `tests/test_place_auto.py`,
  `tests/test_krt_placer.py`, `tests/test_krt_route_e2e.py`, `tests/test_placement_review.py`,
  `tests/test_proposal.py`, `tests/test_proposal_kicad.py`
- Create (scratch, not committed): `<scratchpad>/arms-place-only-10.json`

**Interfaces:**
- Consumes: Task 5's `placement_key`, `derive_roles`; Task 6's `PlacementKeyData`; the placer chain
  (`placed_seeds`, `unrouted_seed`, `cool_seed`, `_Replacer.around`, `with_ground_outlines`, `place_labels`,
  `guarded_write`).
- Produces:
  - `routing_inputs.PlaceAutoInput.place_only: bool = False`; `place_auto.PlaceRequest.place_only: bool = False`
  - `place_auto.place_request` raises `InputError` for `place_only` with a routing option set
  - `place_auto.placed_only_seed(seed, placed, *, traced, grounds, given) -> tuple[PlaceSeedData, bytes]`
  - `place_auto.PlaceSeedData`: `track_mm`, `signal_vias`, `cost`, `outside_pour`, `pour_strips`, `pour_split` now
    optional; new `key: PlacementKeyData | None = None`
  - `board_score.PlacementKeyData` (moved from `board_judge`, unchanged)
  - CLI: `kicad-skill board place-auto BOARD --place-only [...]`; MCP: `board_place_auto(place={"place_only": true,
    ...})`
- Memory and time (self-review item 7): per seed one board text, its outlined copy and its geometry, held only
  while that seed is judged; the best seed's bytes are kept, as on a routed run. Time: the placer as before, then
  per seed the outlines and one placement key (0.17 to 0.20 s on the pwm SMD board in Task 5); no router run.
  Measured on the ring board, four seeds, two jobs: 4.6 s for the whole run with the KRT build already cached
  (the placer included).

**Out of scope** - do NOT touch, though they look related:
- `board review-placement` and `board apply-review` (Tasks 8 and 9): a place-only board is reviewed as any board.
- The routed path of `place-auto`: its ranking, its repairs and its LLM step are unchanged.
- The rules page, SKILL.md, README, CONFIG.md and CHANGELOG (Task 11).

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text of a replacement;
- the KRT-marked test is skipped on a host with the KRT build tools, or routes anything (`written.tracks`);
- the chosen seed's key differs from the key `board judge-moves`' derivation gives the written board;
- an arm of the battery survives and is not an equivalent mutant;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

In `tests/test_krt_placer.py`, replace:

```text
from kicad_skill.adapters.operations.place_auto import (
```

with:

```text
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.place_auto import (
```

In `tests/test_krt_placer.py`, replace:

```text
    placer_options,
```

with:

```text
    placed_only_seed,
    placer_options,
```

In `tests/test_krt_placer.py`, replace:

```python
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
```

with:

```python
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
from kicad_skill.domain.pcb.thermal_window import CoolResult
```

In `tests/test_krt_placer.py`, replace:

```text
def test_a_seed_record_left_unrouted_names_no_part_moved_into_its_window(tmp_path: Path) -> None:
```

with:

```text
def test_a_seed_record_left_unrouted_holds_no_measure_only_routing_makes(tmp_path: Path) -> None:
    """A zero would read as a routed result (no track, no via, nothing left out of a pour): absent is null."""
    record = unrouted_seed(PlacedSeed(10, tmp_path / "s10.kicad_pcb", {"illegal": ["U1"]}))
    assert record is not None
    assert (record.track_mm, record.signal_vias, record.cost) == (None, None, None)
    assert (record.outside_pour, record.pour_strips, record.pour_split, record.key) == (None, None, None, None)
    dumped = record.model_dump(mode="json")
    assert (dumped["track_mm"], dumped["cost"], dumped["pour_strips"]) == (None, None, None)


def test_a_seed_record_left_unrouted_names_no_part_moved_into_its_window(tmp_path: Path) -> None:
```

In `tests/test_krt_placer.py`, replace:

```text
def test_a_part_no_strip_may_join_is_left_outside_the_pour_and_reported() -> None:
```

with:

```text
def test_a_place_only_seed_carries_its_traced_pour_and_the_key_judge_moves_reports_for_it_as_written() -> None:
    signal = part("R4", 30, 30, pad("1", 0, 0, "R1_IN"))
    text = board(_gnda("R1", 10, 20), _gnda("R2", 40, 20), _gndd("R3", 25, 5), signal)
    placed = CoolResult(text, ("R1",), ("R2",))
    record, written = placed_only_seed(4, placed, traced=("GNDA",), grounds=frozenset({"GNDA", "GNDD"}), given=None)
    poured = written.decode("utf-8")
    assert _gnda_zones(poured) == [(("F.Cu",), 1), (("B.Cu",), 1)], "the outline route all pours through"
    assert (record.outside_pour, record.pour_strips, record.pour_split) == ([], 1, False)
    geo = read_board(poured)
    assert record.key is not None
    assert record.key == PlacementKeyData.of(placement_key(geo, roles=derive_roles(geo)))
    assert record.key.airwire_mm > 0, "the premise: a key with something in it"
    assert (record.seed, record.unconnected, record.drc_errors) == (4, None, None)
    assert (record.track_mm, record.signal_vias, record.cost) == (None, None, None)
    assert (record.moved_to_window, record.outside_window, record.illegal, record.ground_repairs) == (
        ["R1"],
        ["R2"],
        [],
        [],
    )


def test_a_place_only_seed_is_keyed_with_the_callers_roles() -> None:
    """U1 named a heat part puts the electrolytic beside it in the key, as board judge-moves would count it."""
    text = board(ic("U1", 25, 20), cap("C1", 30, 20, "47u", fp_id="Capacitor_SMD:CP_Elec_6.3x7.7", flip=True))
    placed = CoolResult(text, (), ())
    given = GivenRoles(heat_sources=frozenset({"U1"}))
    plain, _ = placed_only_seed(0, placed, traced=(), grounds=frozenset({"GND"}), given=None)
    hot, written = placed_only_seed(0, placed, traced=(), grounds=frozenset({"GND"}), given=given)
    assert written.decode("utf-8") == text, "no ground traced, nothing added"
    assert plain.key is not None and hot.key is not None
    assert hot.key.lint_warnings == plain.key.lint_warnings + 1


def test_a_part_no_strip_may_join_is_left_outside_the_pour_and_reported() -> None:
```

In `tests/test_krt_route_e2e.py`, replace:

```python
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.roles import GivenRoles
```

with:

```python
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.roles import GivenRoles, derive_roles
```

In `tests/test_krt_route_e2e.py`, replace:

```text
def test_place_auto_asked_for_the_llm_repair_reports_it_and_starts_no_agent_on_a_clean_board(
```

with:

```text
def test_place_only_places_every_seed_routes_none_and_writes_the_one_with_the_best_placement_key(
    krt: KrtSettings, tmp_path: Path
) -> None:
    board = ring_board(tmp_path / "only" / "ring.kicad_pcb")
    given = GivenRoles(blocks={"R1": "left", "R2": "left", "R3": "right", "R4": "right"})
    request = PlaceRequest(order=OrderRequest(given=given), fixed=("R4",), seeds="0-3", jobs=2, place_only=True)
    outcome = place_board_auto(board, request=request, settings=krt)
    data = outcome.data
    assert isinstance(data, PlaceData)
    assert [step.returncode for step in data.steps] == [0] * len(data.steps)
    legal = [seed for seed in data.seeds if not seed.illegal]
    keys = [tuple(seed.key.key) for seed in legal if seed.key is not None]
    assert len(keys) == len(legal) >= 2
    assert len(set(keys)) > 1, "the premise: the seeds differ by key, so the pick is a choice"
    assert keys == sorted(keys), "best first"
    assert data.chosen == legal[0].seed
    for seed in data.seeds:
        assert (seed.unconnected, seed.drc_errors, seed.track_mm, seed.signal_vias, seed.cost) == (None,) * 5
    written = read_board(board.read_text(encoding="utf-8"))
    assert not written.tracks and not written.vias, "nothing was routed"
    chosen = legal[0].key
    assert chosen is not None
    assert placement_key(written, roles=derive_roles(written, given=given)).key() == tuple(chosen.key)
    assert data.llm is None
    assert data.write is not None
    assert data.labels is not None
    assert data.labels.returncode == 0
    assert outcome.answer.value == ("yes" if (chosen.refused, chosen.lint_errors) == (0, 0) else "no")


def test_place_auto_asked_for_the_llm_repair_reports_it_and_starts_no_agent_on_a_clean_board(
```

In `tests/test_place_auto.py`, replace:

```python
from typing import TYPE_CHECKING
```

with:

```python
import json
from typing import TYPE_CHECKING
```

In `tests/test_place_auto.py`, replace:

```text
    assert "llm.max_usd" in result.stdout
    assert board.read_bytes() == before
```

with:

```text
    assert "llm.max_usd" in result.stdout
    assert board.read_bytes() == before


def test_place_only_reaches_the_request_and_is_off_by_default() -> None:
    assert place_request(PlaceAutoInput(), llm=LlmSettings()).place_only is False
    request = place_request(PlaceAutoInput(place_only=True), llm=LlmSettings())
    assert (request.place_only, request.llm, request.repair_search) == (True, None, RepairSearch.FIRST_CLEAN)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("repair_search", RepairSearch.NONE),
        ("repair_llm", True),
        ("llm_model", "claude-opus-5-5"),
        ("llm_max_usd", 2.0),
    ],
)
def test_place_only_refuses_each_routing_option_it_would_ignore(option: str, value: object) -> None:
    args = PlaceAutoInput.model_validate({"place_only": True, option: value})
    flag = "--" + option.replace("_", "-")
    with pytest.raises(InputError, match=f"--place-only .* {flag} \\({option}\\)"):
        place_request(args, llm=LlmSettings())
    assert place_request(PlaceAutoInput.model_validate({option: value}), llm=LlmSettings()).place_only is False


def test_place_only_takes_a_routing_option_given_at_its_default_value() -> None:
    """Asking for the default asks for nothing a run without the option would not do."""
    args = PlaceAutoInput(place_only=True, repair_search=RepairSearch.FIRST_CLEAN, repair_llm=False)
    assert place_request(args, llm=LlmSettings()).place_only is True


def test_the_cli_passes_place_only_on_and_refuses_it_with_the_llm_repair_before_reading_the_board() -> None:
    args = ["board", "place-auto", "missing.kicad_pcb", "--place-only", "--repair-llm", "--json-bare"]
    refused = CliRunner().invoke(cli, args, obj=build_testing)
    assert refused.exit_code == 2
    reply = json.loads(refused.stdout)
    assert reply["type"] == "InputError"
    assert "--place-only" in reply["message"] and "--repair-llm (repair_llm)" in reply["message"]


def test_the_cli_help_warns_that_a_placement_only_pick_can_route_worse() -> None:
    shown = CliRunner().invoke(cli, ["board", "place-auto", "--help"], obj=build_testing, terminal_width=400)
    assert "--place-only" in shown.output
    assert "549 to 1130" in shown.output
```

In `tests/test_placement_review.py`, replace:

```python
from kicad_skill.adapters.operations.board_judge import JudgeData, PlacementKeyData
```

with:

```python
from kicad_skill.adapters.operations.board_judge import JudgeData
from kicad_skill.adapters.operations.board_score import PlacementKeyData
```

In `tests/test_proposal.py`, replace:

```python
from kicad_skill.adapters.operations.board_judge import PlacementKeyData
```

with:

```python
from kicad_skill.adapters.operations.board_score import PlacementKeyData
```

In `tests/test_proposal_kicad.py`, replace:

```python
from kicad_skill.adapters.operations.board_judge import PlacementKeyData
```

with:

```python
from kicad_skill.adapters.operations.board_score import PlacementKeyData
```

- [ ] **Step 2: Run the tests to see them fail**

Run each file on its own (a collection error stops the others):

- `.venv/bin/python -m pytest tests/test_place_auto.py -q`: `8 failed, 9 passed`; the failures are
  `AttributeError: 'PlaceRequest' object has no attribute 'place_only'` and `ValidationError ... place_only ...
  Extra inputs are not permitted`
- `tests/test_krt_placer.py`, `tests/test_placement_review.py`, `tests/test_proposal.py`,
  `tests/test_proposal_kicad.py`: collection error `ImportError: cannot import name 'PlacementKeyData' from
  'kicad_skill.adapters.operations.board_score'`

The assertion-level RED is the battery of Step 5.

- [ ] **Step 3: Implement**

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    help="The most the LLM repair may spend, US dollars; default: llm.max_usd in the configuration (10).",
)
```

with:

```text
    help="The most the LLM repair may spend, US dollars; default: llm.max_usd in the configuration (10).",
)
@option(
    "--place-only",
    is_flag=True,
    default=False,
    help="Place the seeds and route none: each is judged by its placement key (refused misfits, lint errors and "
    "warnings, airwire crossings, airwire length) and the best is written, ground outlines traced. The routed judge "
    "across all seeds matters: on the pwm SMD board the seeds' routed scores ranged from 549 to 1130, so a "
    "placement-only pick can choose a seed that routes worse. Refused with --repair-search, --repair-llm, "
    "--llm-model and --llm-max-usd.",
)
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    llm_max_usd: float | None,
```

with:

```text
    llm_max_usd: float | None,
    place_only: bool,
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    With --repair-llm, Claude Code run headless repairs the chosen board first when it has an error.
```

with:

```text
    With --repair-llm, Claude Code run headless repairs the chosen board first when it has an error.
    With --place-only nothing is routed: the seed with the best placement key is written, for a review
    (board review-placement) before routing; the answer is then no when its key still has a refused part
    or a lint error.
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
            llm_max_usd=llm_max_usd,
```

with:

```text
            llm_max_usd=llm_max_usd,
            place_only=place_only,
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
        reports it, and its board is kept only when better."""
```

with:

```text
        reports it, and its board is kept only when better. place.place_only routes no seed: each is judged by its
        placement key (data.seeds[].key) and the best written, for board_review_placement before routing; on the
        pwm SMD board the seeds' routed scores ranged from 549 to 1130, so a placement-only pick can route worse.
        It is refused with repair_search, repair_llm, llm_model or llm_max_usd set."""
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```python
from kicad_skill.adapters.operations.inputs import InputError, existing_file
```

with:

```python
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.inputs import InputError, existing_file
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```python
from kicad_skill.domain.pcb.placement_key import PlacementKey, is_routed, placement_key
```

with:

```python
from kicad_skill.domain.pcb.placement_key import is_routed, placement_key
```

In `src/kicad_skill/adapters/operations/board_judge.py`, replace:

```python
__all__ = ["JudgeData", "PlacementKeyData", "judge_board_moves"]

_COMMAND = "board judge-moves"


class PlacementKeyData(BaseModel, frozen=True):
    """An unrouted board's placement key, as reported.

    Attributes:
        refused: courtyards off the board or on one spot.
        lint_errors: the placement lint's other errors, the label rules left out.
        lint_warnings: its warnings, the label rules left out.
        crossings: pairs of airwires of different nets that cross, ground nets left out.
        airwire_mm: the airwires' total length, mm, ground nets left out, to 0.01 mm.
        key: the five fields in the order they are compared; lower is better.
    """

    refused: int
    lint_errors: int
    lint_warnings: int
    crossings: int
    airwire_mm: float
    key: list[float]

    @classmethod
    def of(cls, key: PlacementKey) -> PlacementKeyData:
        """``key`` as reported."""
        return cls(
            refused=key.refused,
            lint_errors=key.lint_errors,
            lint_warnings=key.lint_warnings,
            crossings=key.crossings,
            airwire_mm=key.airwire_mm,
            key=list(key.key()),
        )
```

with:

```python
__all__ = ["JudgeData", "judge_board_moves"]

_COMMAND = "board judge-moves"
```

In `src/kicad_skill/adapters/operations/board_score.py`, replace:

```text
"""How a board stands, as the repair commands and place-auto's LLM step judge it.

The key ranks unconnected items first, then DRC errors, then ground nets the ground pass narrowed, then copper:
an open connection is a broken board, an error a board that fails its rules, a narrowed ground a weaker one, and
copper only a cost.
```

with:

```text
"""How a board stands, routed or only placed, as the repair commands, the review and place-auto report it.

A routed board's key (:class:`MoveScore`) ranks unconnected items first, then DRC errors, then ground nets the ground
pass narrowed, then copper: an open connection is a broken board, an error a board that fails its rules, a narrowed
ground a weaker one, and copper only a cost. An unrouted board's key (:class:`PlacementKeyData`) is the placement key
of :func:`~kicad_skill.domain.pcb.placement_key.placement_key`, as reported.
```

In `src/kicad_skill/adapters/operations/board_score.py`, replace:

```python
__all__ = ["MoveScore", "board_score"]
```

with:

```text
    from kicad_skill.domain.pcb.placement_key import PlacementKey

__all__ = ["MoveScore", "PlacementKeyData", "board_score"]
```

In `src/kicad_skill/adapters/operations/board_score.py`, replace:

```text
def board_score(pcb: Path, content: bytes, grounds: frozenset[str], *, necked: list[str]) -> MoveScore:
```

with:

```text
class PlacementKeyData(BaseModel, frozen=True):
    """An unrouted board's placement key, as reported.

    Attributes:
        refused: courtyards off the board or on one spot.
        lint_errors: the placement lint's other errors, the label rules left out.
        lint_warnings: its warnings, the label rules left out.
        crossings: pairs of airwires of different nets that cross, ground nets left out.
        airwire_mm: the airwires' total length, mm, ground nets left out, to 0.01 mm.
        key: the five fields in the order they are compared; lower is better.
    """

    refused: int
    lint_errors: int
    lint_warnings: int
    crossings: int
    airwire_mm: float
    key: list[float]

    @classmethod
    def of(cls, key: PlacementKey) -> PlacementKeyData:
        """``key`` as reported."""
        return cls(
            refused=key.refused,
            lint_errors=key.lint_errors,
            lint_warnings=key.lint_warnings,
            crossings=key.crossings,
            airwire_mm=key.airwire_mm,
            key=list(key.key()),
        )


def board_score(pcb: Path, content: bytes, grounds: frozenset[str], *, necked: list[str]) -> MoveScore:
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
   :class:`LabelData` says so.
```

with:

```text
   :class:`LabelData` says so.
6. With ``place_only`` (``--place-only``) no seed is routed: each placed seed, its electrolytics moved into their
   window as in step 2, gets the ground pour outlines step 3 traces (``route all`` pours through them later) and
   is judged by its placement key, as ``board judge-moves`` judges an unrouted board
   (:func:`placed_only_seed`); the best key is written as in step 5, with no ground repair and no LLM step. The
   routing options are refused with it (:func:`place_request`): nothing would read them.
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```python
from kicad_skill.adapters.operations.inputs import InputError, existing_file
```

with:

```python
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.inputs import InputError, existing_file
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```python
from kicad_skill.adapters.operations.routing_inputs import RepairSearch
```

with:

```python
from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput, RepairSearch
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```python
from kicad_skill.domain.pcb.roles import derive_roles
```

with:

```python
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.pcb.roles import derive_roles
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    from kicad_skill.adapters.operations.routing_inputs import PlaceAutoInput
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles
```

with:

```text
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import GivenRoles, Roles
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    "placer_options",
```

with:

```text
    "placed_only_seed",
    "placer_options",
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        llm: how the LLM repair step runs on the chosen board; ``None`` leaves it out.
```

with:

```text
        llm: how the LLM repair step runs on the chosen board; ``None`` leaves it out.
        place_only: route no seed: judge each by its placement key and write the best (module text, step 6).
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    llm: LlmRepairRequest | None = None
```

with:

```text
    llm: LlmRepairRequest | None = None
    place_only: bool = False


#: The options only a routed seed reads: the ground repair search and the LLM repair with its model and cap.
_ROUTING_OPTIONS = ("repair_search", "repair_llm", "llm_model", "llm_max_usd")
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        InputError: the roles file is not an existing ``.toml`` file.
    """
```

with:

```text
        InputError: ``place_only`` with a routing option set away from its default (nothing would read it), or the
            roles file is not an existing ``.toml`` file.
    """
    ignored = [name for name in _ROUTING_OPTIONS if getattr(args, name) != PlaceAutoInput.model_fields[name].default]
    if args.place_only and ignored:
        named = ", ".join(f"--{name.replace('_', '-')} ({name})" for name in ignored)
        raise InputError(f"--place-only (place_only) routes no seed, so it cannot take {named}: nothing would read it")
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        else None,
```

with:

```text
        else None,
        place_only=args.place_only,
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    """One seed, routed and judged.
```

with:

```text
    """One seed, routed and judged, or (``place_only``) placed and judged by its placement key.

    A field only routing fills is ``None`` for a seed that was not routed (an illegal seed, every seed of a
    ``place_only`` run), never a zero that reads like a measurement.
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        track_mm: total track length, mm.
        signal_vias: vias neither on a ground nor on a net with a zone of its own.
        cost: track length plus 10 mm per signal via.
        outside_pour: parts of a traced ground outside its pour, their ground pads reached by routed tracks:
            left out so the other ground's pour stays one piece, or in a piece no strip of ground copper could
            join to the rest (rule 6).
        pour_strips: strips of ground copper that join a traced ground's pieces into one.
        pour_split: a traced pour still cuts another ground's pour in two (no single part left out joins it).
        seconds: wall time of its routing.
```

with:

```text
        track_mm: total track length, mm; ``None`` when the seed was not routed.
        signal_vias: vias neither on a ground nor on a net with a zone of its own; ``None`` when not routed.
        cost: track length plus 10 mm per signal via; ``None`` when the seed was not routed.
        outside_pour: parts of a traced ground outside its pour, their ground pads reached by routed tracks:
            left out so the other ground's pour stays one piece, or in a piece no strip of ground copper could
            join to the rest (rule 6); ``None`` when no outline was traced (an illegal seed).
        pour_strips: strips of ground copper that join a traced ground's pieces into one; ``None`` when no outline
            was traced.
        pour_split: a traced pour still cuts another ground's pour in two (no single part left out joins it);
            ``None`` when no outline was traced.
        seconds: wall time spent on the seed after the placer: its routing and repairs, or (``place_only``) its
            outlines and key.
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        ground_repairs: every repair tried on a cut-off ground pad, in order, the one that stands marked ``kept``.
```

with:

```text
        ground_repairs: every repair tried on a cut-off ground pad, in order, the one that stands marked ``kept``.
        key: its placement key (``place_only``), what the seeds rank by then; ``None`` for a routed seed and for an
            illegal one.
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    track_mm: float
    signal_vias: int
    cost: float
    seconds: float
    outside_pour: list[str]
    pour_strips: int
    pour_split: bool
```

with:

```text
    track_mm: float | None
    signal_vias: int | None
    cost: float | None
    seconds: float
    outside_pour: list[str] | None
    pour_strips: int | None
    pour_split: bool | None
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    ground_repairs: list[RepairTry]
```

with:

```text
    ground_repairs: list[RepairTry]
    key: PlacementKeyData | None = None
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        seeds: every placed seed, routed and judged, best first.
        chosen: the seed written; ``None`` when none was placed.
        labels: the label step on the written board; ``None`` when nothing was written.
        llm: the LLM repair step on the chosen seed; ``None`` when it was not asked for or no seed was routed.
```

with:

```text
        seeds: every placed seed, routed (or with ``place_only`` keyed) and judged, best first.
        chosen: the seed written; ``None`` when none was placed legally.
        labels: the label step on the written board; ``None`` when nothing was written.
        llm: the LLM repair step on the chosen seed; ``None`` when it was not asked for (never with ``place_only``)
            or no seed was routed.
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        track_mm=0.0,
        signal_vias=0,
        cost=0.0,
        seconds=0.0,
        outside_pour=[],
        pour_strips=0,
        pour_split=False,
```

with:

```text
        track_mm=None,
        signal_vias=None,
        cost=None,
        seconds=0.0,
        outside_pour=None,
        pour_strips=None,
        pour_split=None,
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    if seed.unconnected is None or seed.drc_errors is None:
        return (2**31, 2**31, seed.cost)
    return seed_key(seed.unconnected, seed.drc_errors, seed.cost)
```

with:

```text
    if seed.unconnected is None or seed.drc_errors is None or seed.cost is None:
        return (2**31, 2**31, seed.cost or 0.0)
    return seed_key(seed.unconnected, seed.drc_errors, seed.cost)


def _seed_rank(seed: PlaceSeedData) -> tuple[float, ...]:
    """What the seeds rank by: a keyed (``place_only``) seed by its placement key, a routed one by :func:`_rank`.

    Both start with what makes a board unusable (refused misfits and lint errors; unconnected items and DRC errors),
    so the written seed is clean when the first two are zero.
    """
    return tuple(seed.key.key) if seed.key is not None else _rank(seed)


def placed_only_seed(
    seed: int, placed: CoolResult, *, traced: tuple[str, ...], grounds: frozenset[str], given: GivenRoles | None
) -> tuple[PlaceSeedData, bytes]:
    """A ``place_only`` seed: its board with the traced ground outlines, judged by its placement key, and its bytes.

    The key is the one ``board judge-moves`` reports for the board as written (roles from the board and ``given``,
    the label rules left out, so placing the labels afterwards leaves it as it is); what only routing measures is
    ``None``.

    Args:
        seed: the seed number.
        placed: the seed's board, its electrolytics moved into their window.
        traced: the grounds whose pour outline is traced from their parts (``route all`` pours through them).
        grounds: every ground net.
        given: the roles from the caller's roles file.
    """
    started = time.monotonic()
    poured, outline = with_ground_outlines(placed.text, traced, grounds)
    geo = read_board(poured)
    key = placement_key(geo, roles=derive_roles(geo, given=given))
    result = PlaceSeedData(
        seed=seed,
        unconnected=None,
        drc_errors=None,
        track_mm=None,
        signal_vias=None,
        cost=None,
        seconds=round(time.monotonic() - started, 1),
        outside_pour=list(outline.left_out),
        pour_strips=outline.joined,
        pour_split=outline.split,
        illegal=[],
        moved_to_window=list(placed.moved),
        outside_window=list(placed.stuck),
        ground_turned="",
        ground_reserved=[],
        ground_necked=[],
        ground_repairs=[],
        key=PlacementKeyData.of(key),
    )
    return result, poured.encode("utf-8")


@dataclass(frozen=True)
class _SeedJudge:
    """How a legal seed is judged: its electrolytics moved into their window, then routed and repaired, or keyed."""

    router: _SeedRouter
    again: _Replacer

    def judged(self, seed: PlacedSeed) -> Routing:
        """The seed's record and the board it leaves: routed (:func:`ground_room`), or (``place_only``) keyed."""
        request = self.again.request
        original = seed.board.read_text(encoding="utf-8")
        placed = cool_seed(original, request, self.again.fixed)
        if placed.moved:
            placed = self.again.around(seed.seed, placed, original)
        if not request.place_only:
            return ground_room(self.router, self.again, seed.seed, placed)
        router = self.router
        return placed_only_seed(
            seed.seed, placed, traced=router.traced, grounds=router.grounds, given=request.order.given
        )
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    The answer is ``yes`` when the best seed was written with nothing unconnected and no DRC error; ``no``
    when the write was refused, no seed was placed, or the best seed still leaves items open or errors
    (it is written all the same, so the caller can look at it).
```

with:

```text
    The answer is ``yes`` when the best seed was written with nothing unconnected and no DRC error (with
    ``place_only``: nothing refused and no lint error in its placement key); ``no`` when the write was refused, no
    seed was placed legally, or the best seed still falls short (it is written all the same, so the caller can look
    at it).
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    best: tuple[tuple[int, int, float], int, bytes] | None = None
```

with:

```text
    best: tuple[tuple[float, ...], int, bytes] | None = None
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
    again = _Replacer(installation, pcb, document, request, fixed)
```

with:

```text
    judge = _SeedJudge(router, _Replacer(installation, pcb, document, request, fixed))
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
            original = seed.board.read_text(encoding="utf-8")
            placed = cool_seed(original, request, fixed)
            if placed.moved:
                placed = again.around(seed.seed, placed, original)
            result, routed = ground_room(router, again, seed.seed, placed)
            judged.append(result)
            if routed is not None and (best is None or _rank(result) < best[0]):
                best = (_rank(result), seed.seed, routed)
```

with:

```text
            result, routed = judge.judged(seed)
            judged.append(result)
            if routed is not None and (best is None or _seed_rank(result) < best[0]):
                best = (_seed_rank(result), seed.seed, routed)
```

In `src/kicad_skill/adapters/operations/place_auto.py`, replace:

```text
        seeds=sorted(judged, key=_rank),
```

with:

```text
        seeds=sorted(judged, key=_seed_rank),
```

In `src/kicad_skill/adapters/operations/placement_review.py`, replace:

```python
from kicad_skill.adapters.operations.board_judge import JudgeData, PlacementKeyData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import moves_request
from kicad_skill.adapters.operations.board_score import MoveScore
```

with:

```python
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import moves_request
from kicad_skill.adapters.operations.board_score import MoveScore, PlacementKeyData
```

In `src/kicad_skill/adapters/operations/proposal.py`, replace:

```python
from kicad_skill.adapters.operations.board_judge import PlacementKeyData
from kicad_skill.adapters.operations.board_moves import validated
from kicad_skill.adapters.operations.board_score import MoveScore
```

with:

```python
from kicad_skill.adapters.operations.board_moves import validated
from kicad_skill.adapters.operations.board_score import MoveScore, PlacementKeyData
```

In `src/kicad_skill/adapters/operations/routing_inputs.py`, replace:

```text
        llm_max_usd: the most it may spend, US dollars; ``None`` takes the configured cap (``[llm] max_usd``).
```

with:

```text
        llm_max_usd: the most it may spend, US dollars; ``None`` takes the configured cap (``[llm] max_usd``).
        place_only: place the seeds and route none of them: each is judged by its placement key and the best written;
            the routing options (``repair_search``, ``repair_llm``, ``llm_model``, ``llm_max_usd``) are refused with
            it rather than ignored.
```

In `src/kicad_skill/adapters/operations/routing_inputs.py`, replace:

```text
    repair_llm: bool = False
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, max_length=64, pattern=_MODEL)
    llm_max_usd: float | None = Field(default=None, gt=0, le=1000)
```

with:

```text
    repair_llm: bool = False
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, max_length=64, pattern=_MODEL)
    llm_max_usd: float | None = Field(default=None, gt=0, le=1000)
    place_only: bool = False
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_place_auto.py tests/test_krt_placer.py tests/test_placement_review.py tests/test_proposal.py tests/test_proposal_kicad.py tests/test_board_judge.py src/kicad_skill/adapters/operations/place_auto.py -q -rs`
Expected: `126 passed`, nothing skipped (measured on this task's code: 126 passed in 2.4 s).
Run: `.venv/bin/python -m pytest tests/test_krt_route_e2e.py -q -rs -k place_only --durations=3`
Expected: `1 passed`, not skipped on a host with the KRT build tools (cargo, a C compiler). Measured: 38 s, of which
32.5 s is the session's KRT build (the fixture's setup) and 5.2 s the place-only run of four seeds on the ring
board. The test asserts: no track and no via on the written board; every seed's routed fields null; the keys best
first and not all equal (so the pick is a choice); the chosen seed is the first; its key equals the key
`judge-moves`' derivation gives the written board; labels placed; `llm` null; the answer follows the key.

- [ ] **Step 5: Mutation battery**

`<scratchpad>/arms-place-only-10.json`, run from the worktree: one arm per refusal, per exclusion, per absent
field and per decision of the pick; the three arms on the pick run the KRT-marked test alone:

```json
{
 "tests": [
  "tests/test_place_auto.py",
  "tests/test_krt_placer.py"
 ],
 "arms": [
  {
   "label": "a routing option taken with --place-only",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "    if args.place_only and ignored:\n",
   "new": "    if False:\n"
  },
  {
   "label": "a routing option refused at its default value",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "if getattr(args, name) != PlaceAutoInput.model_fields[name].default]",
   "new": "if getattr(args, name) is not None]"
  },
  {
   "label": "place_only left out of the request",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "        place_only=args.place_only,\n",
   "new": ""
  },
  {
   "label": "the CLI drops --place-only",
   "file": "src/kicad_skill/adapters/cli/commands/routing.py",
   "old": "            place_only=place_only,\n",
   "new": ""
  },
  {
   "label": "the help without the routed-spread warning",
   "file": "src/kicad_skill/adapters/cli/commands/routing.py",
   "old": "on the pwm SMD board the seeds' routed scores ranged from 549 to 1130",
   "new": "on the pwm SMD board the seeds' routed scores differed"
  },
  {
   "label": "an illegal seed's cost reported as zero",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "        cost=None,\n        seconds=0.0,\n",
   "new": "        cost=0.0,\n        seconds=0.0,\n"
  },
  {
   "label": "a place-only seed's measures reported as zero",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "        track_mm=None,\n        signal_vias=None,\n        cost=None,\n        seconds=round(",
   "new": "        track_mm=0.0,\n        signal_vias=0,\n        cost=0.0,\n        seconds=round("
  },
  {
   "label": "a place-only seed keyed without the caller's roles",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "key = placement_key(geo, roles=derive_roles(geo, given=given))",
   "new": "key = placement_key(geo, roles=derive_roles(geo))"
  },
  {
   "label": "a place-only seed written without its ground outlines",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "    return result, poured.encode(\"utf-8\")\n",
   "new": "    return result, placed.text.encode(\"utf-8\")\n"
  },
  {
   "label": "a place-only seed's key not reported",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "        key=PlacementKeyData.of(key),\n",
   "new": "        key=None,\n"
  },
  {
   "label": "every seed routed",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "        if not request.place_only:\n",
   "new": "        if True:\n",
   "tests": [
    "tests/test_krt_route_e2e.py::test_place_only_places_every_seed_routes_none_and_writes_the_one_with_the_best_placement_key"
   ]
  },
  {
   "label": "the worst key written",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "if routed is not None and (best is None or _seed_rank(result) < best[0]):",
   "new": "if routed is not None and (best is None or _seed_rank(result) > best[0]):",
   "tests": [
    "tests/test_krt_route_e2e.py::test_place_only_places_every_seed_routes_none_and_writes_the_one_with_the_best_placement_key"
   ]
  },
  {
   "label": "place-only seeds ranked as routed ones",
   "file": "src/kicad_skill/adapters/operations/place_auto.py",
   "old": "    return tuple(seed.key.key) if seed.key is not None else _rank(seed)\n",
   "new": "    return _rank(seed)\n",
   "tests": [
    "tests/test_krt_route_e2e.py::test_place_only_places_every_seed_routes_none_and_writes_the_one_with_the_best_placement_key"
   ]
  }
 ]
}
```

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/compuse-toolbox/scripts/mutation_arm.py --battery <scratchpad>/arms-place-only-10.json --timeout 900 --log-dir <scratchpad>/arms-place-only-10-logs`
Expected: baseline green first and last, every arm KILLED. Measured on this task's code (Task 9's commit with these blocks applied): baseline GREEN
first and last, 13 of 13 arms KILLED, about 1 s per unit arm and 60 s per KRT arm (each starts its own pytest
session, so each builds KRT again). One, `a routing option refused at its default value`, is killed by an error
rather than an assertion: the mutant raises `InputError` for an option left at its default, which is the defect
itself (a refusal where none is due), so the tests that expect no refusal fail on that exception; no narrower
mutant can reach an assertion, because the defect is the raise.

- [ ] **Step 6: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, write the message to a file in its own command, then
`git add src/kicad_skill/adapters/operations/place_auto.py src/kicad_skill/adapters/operations/routing_inputs.py
src/kicad_skill/adapters/operations/board_score.py src/kicad_skill/adapters/operations/board_judge.py
src/kicad_skill/adapters/operations/proposal.py src/kicad_skill/adapters/operations/placement_review.py
src/kicad_skill/adapters/cli/commands/routing.py src/kicad_skill/adapters/mcp_server/server.py
tests/test_place_auto.py tests/test_krt_placer.py tests/test_krt_route_e2e.py tests/test_placement_review.py
tests/test_proposal.py tests/test_proposal_kicad.py` and `git commit -F <file>`.
Subject: `place-auto --place-only: write the seed with the best placement key, route none`.

### Task 11: M2 docs and command surface: the changelog, the rules page, the command and tool lists

Tasks 4 to 10 built four commands and changed two JSON shapes; this task writes them down where a user and an
agent look: CHANGELOG `[Unreleased]`, the placement rules page's workflow, SKILL.md's list of command and tool
names, the README's MCP tool list, CONFIG.md's `[llm]` section with its shipped `55-llm.toml`, the MCP server's
instructions and the `board` help summaries. Every sentence is written from the code at Task 10's commit: each
command and option a doc names is checked against its `--help` in Step 4.

What this task decides:

- **Where the review goes in the rules page's workflow**: at the end of step 8 (Check), before step 9 (Route):
  the review judges a placement, and a placement is cheapest to change before it is routed. Step 10 (Repair, on a
  routed board) gets one sentence that the review takes a routed board too. The steps keep their numbers, because
  the LLM repair's brief points the agent at "step 10" (`llm_repair.py`, `_BRIEF`).
- **The runner's JSON change** (`data.llm.run` nested, calls typed `{tool, target, failed}`) is already in the
  `--repair-llm` entry: Task 4 reworded it (commit a94b4a2), and it matches `LlmRepairData` and `AgentRunData` at
  Task 10's commit. This task adds no second entry for it. The illegal seeds' fields that became `null` (Task 10)
  are added to the existing `board place-auto` entry, where the illegal seed is described, instead of a new entry
  contradicting it.
- **The lists that enumerate commands or tools**, found by grepping every non-plan, non-research tracked file for
  four or more command or tool names within four lines (every spelling: `apply-moves` and `apply_moves`,
  `board area` and `board_area`): SKILL.md's name list (missing `version`, the two review tools and the three new
  `board` commands), the README's MCP quick start (missing 12 of the 27 tools: every `board_*` tool and
  `net_rename`), and the MCP server's `INSTRUCTIONS` (missing `board_pour_check`). `READ_TOOLS` and `WRITE_TOOLS`
  already hold the two new tools (Tasks 8 and 9), and the tests that pin the server's tool list
  (`tests/test_mcp_server.py`, `tests/test_mcp_kicad.py`) compare against those tuples, so they need no change.
  The LLM repair's and the review's own command lists (`llm_repair.py`, `placement_review.py`) are fences, not
  lists of every command, and stay as they are.
- **A test pins the three hand-written lists** (`tests/test_command_lists.py`): SKILL.md's list names every tool
  in `READ_TOOLS` and `WRITE_TOOLS` and every `board` subcommand, the README's quick start every tool, the server's
  instructions every `board_*` tool. Nothing pinned them, which is how the README's list fell 12 tools behind.
- **The `board` help summaries**: `kicad-skill board --help` described the group as "move or turn parts, rename a
  net", and `board place-auto`'s first line said it routes every seed, which `--place-only` does not. Both first
  lines are reworded; the bodies already describe `--place-only`.

`bitranox:process-test-driven-development` is skipped for the prose: there is no behaviour to drive. The list
test is TDD-shaped all the same: it is written first and fails on Task 10's commit (Step 2).

REQUIRED SUB-SKILL for the three `skills/kicad-skill/SKILL.md` replacements: `bitranox:meta-skill-writer` (the
bitranox `skill-edit-guard` hook refuses an Edit of a `SKILL.md` from an agent that has not loaded it). Its RED is
Step 2's SKILL.md assertion, its GREEN Step 4's run with `tests/test_skill_md.py`; the reference page
`pcb-placement.md` is not guarded.

**Files:**
- Create: `tests/test_command_lists.py`
- Modify (replacements below): `CHANGELOG.md`, `CONFIG.md`, `README.md`, `skills/kicad-skill/SKILL.md`,
  `skills/kicad-skill/references/pcb-placement.md`, `src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml`
  (comments only), `src/kicad_skill/adapters/mcp_server/server.py` (`INSTRUCTIONS`),
  `src/kicad_skill/adapters/cli/commands/routing.py` (two docstring first lines)

**Interfaces:**
- Consumes: `mcp_server.READ_TOOLS`, `mcp_server.WRITE_TOOLS`, `mcp_server.server.INSTRUCTIONS`, the CLI root
  `adapters.cli.root.cli` and its `board` group; the commands of Tasks 6, 8, 9 and 10 as their `--help` describes
  them.
- Produces: nothing later tasks import. Task 12 (the real run) follows the workflow the rules page now names.

**Out of scope** - do NOT touch, though they look related:
- `src/kicad_skill/adapters/operations/llm_repair.py` and `placement_review.py`: their briefs and fences list the
  commands each agent may run, on purpose not every command.
- The module docstrings of `place_auto.py` (its step 6 already describes `place_only`): internal text, not the
  command surface.
- `.claude-plugin/plugin.json`'s version: bumped when the branch is released, not per task.
- `docs/plans/` and `docs/research/`: dated records.

**STOP conditions** - stop and report rather than improvise, if:
- a file listed above does not hold the quoted text of a replacement exactly once;
- Step 2 does not fail with the three assertion failures it names (a collection or import error is not the RED);
- a command or option a replacement names is not in that command's `--help` (Step 4);
- the gate fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing test**

Create `tests/test_command_lists.py`:

```python
"""The hand-written lists of kicad-skill's MCP tools and board commands name every one.

SKILL.md's list of command and tool names, the README's MCP quick start and the MCP server's instructions are
written by hand, so a new tool or ``board`` command is easily left out of them. Each test reads one list against
the server's tool tuples and the CLI's ``board`` group, the two places a tool or command is registered.
"""

from __future__ import annotations

import re
from pathlib import Path

import click
import pytest

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.mcp_server import READ_TOOLS, WRITE_TOOLS
from kicad_skill.adapters.mcp_server.server import INSTRUCTIONS

ROOT = Path(__file__).resolve().parent.parent
TOOLS = (*READ_TOOLS, *WRITE_TOOLS)


def _between(path: Path, start: str, end: str) -> str:
    """The text of ``path`` from ``start`` up to the first ``end`` after it; both must be there."""
    text = path.read_text(encoding="utf-8")
    first = text.index(start)
    return text[first : text.index(end, first)]


def _board_commands() -> list[str]:
    context = click.Context(cli)
    board = cli.get_command(context, "board")
    assert isinstance(board, click.Group)
    return board.list_commands(context)


@pytest.mark.os_agnostic
def test_the_skills_name_list_names_every_mcp_tool_and_every_board_command() -> None:
    names = _between(ROOT / "skills/kicad-skill/SKILL.md", "CLI command and MCP tool names:", "The MCP `route` tool")
    assert "review-placement" in _board_commands()
    assert [tool for tool in TOOLS if f"`{tool}`" not in names] == []
    assert [name for name in _board_commands() if f"`board {name}`" not in names] == []


@pytest.mark.os_agnostic
def test_the_readme_quick_start_names_every_mcp_tool() -> None:
    quick_start = _between(ROOT / "README.md", "## MCP quick start", "## Python API")
    assert [tool for tool in TOOLS if f"`{tool}`" not in quick_start] == []


@pytest.mark.os_agnostic
def test_the_server_instructions_name_every_board_tool() -> None:
    board_tools = [tool for tool in TOOLS if tool.startswith("board_")]
    assert "board_review_placement" in board_tools
    assert [tool for tool in board_tools if not re.search(rf"\b{tool}\b", INSTRUCTIONS)] == []
```

The `\b` around a tool name keeps `board_area` from being found inside `board_area_render`. The two liveness
asserts (`review-placement`, `board_review_placement`) fail if the lists the test reads from come back empty or
lose the commands this milestone added.

- [ ] **Step 2: Run the test to see it fail**

Run: `.venv/bin/python -m pytest tests/test_command_lists.py -q`
Expected: `3 failed`, each on its list assertion (measured on Task 10's commit):
- SKILL.md: `Left contains 3 more items, first extra item: 'version'` (with `board_review_placement`,
  `board_apply_review`);
- README: `Left contains 12 more items, first extra item: 'board_pour_check'`;
- instructions: `Left contains one more item: 'board_pour_check'`.

- [ ] **Step 3: Write the docs**

In `CHANGELOG.md`, replace:

```text
### Added

- `KICAD_SKILL_JOURNAL`: when it names a file, every command appends the `--json` envelope of its result there,
```

with:

```text
### Added

- `board review-placement BOARD [--roles FILE] [--llm-model M] [--llm-max-usd USD]` (MCP `board_review_placement`
  with `board` and `review: {roles, llm_model, llm_max_usd}`): Claude Code, run headless, reviews a board's
  placement on a copy in a folder of its own, with the roles file and the placement rules page, and proposes part
  moves; the board itself is never written. Bash is fenced to `board problems`, `board area`, `board nearest-fit`,
  `board judge-moves` and `--help`, and writing to the folder's `proposals/`. What the agent says decides nothing:
  the change list is read from the command journal (each `board judge-moves` call on the copy that its judge kept,
  in order, with the moves it judged) and judged again, call by call, on a fresh copy of the board, up to the first
  call that is no longer better. When that makes the placement better, a folder `<name>.review-<YYYYmmdd-HHMMSS>/`
  is written beside the board and the answer is `yes` with its path (`data.proposal`): `changes.json` (one list of
  moves per judged call; delete a call to reject it), the judged board under the board's own file name (on an
  unrouted board the moved parts' reference labels placed again), `before.png` and `after.png` (the whole board as
  given and as judged), and `report.json` (the sha256 of the board, its project files and the roles file; the key
  before, after and after each call; the agent's run, the model and the time; the sha256 of the judged board and of
  `changes.json`). Otherwise the answer is `no` and nothing is written. On an unrouted board `data.stale_outlines`
  names each ground whose traced pour outline the proposal carries unchanged (`route all` pours a ground as its
  outline is drawn). The board, the roles file, `claude`, `kicad-skill`, `kicad-cli`, the router build and the
  folder's name are checked before the agent starts. The run spends at most `--llm-max-usd` US dollars (default:
  `llm.max_usd` in the configuration, 10) and stops after an hour; what its journal holds by then is judged.
- `board apply-review PROPOSAL [--accept] [--force]` (MCP `board_apply_review` with `proposal`, `accept` and
  `force`): writes the board a placement review proposed, through the write guard. Refused when the board, its
  project files or the roles file changed since the review (`data.changed` names them). With `changes.json` as the
  review wrote it, the judged board stored in the folder is written as it is (a routed board is not routed again).
  With calls removed, reordered or edited it takes two calls: the first judges what is left again, call by call, on
  a fresh copy of the board, stores the result in the folder (`rejudged/`), writes nothing and answers `no` with the
  new keys; the second, with `--accept` (MCP `accept: true`), writes exactly that stored board, refused when
  `changes.json` changed again since. A call that writes nothing answers `no`, and `data.step` says what it did:
  `rejudged`, `inputs-changed`, `stored-changed`, `empty`, `not-better`, `nothing-to-accept` or `changed-again`
  (`written` when it wrote the board).
- `board judge-moves COPY --moves FILE [--roles FILE]` (CLI only: the placement review's judging command): judges a
  list of part moves on a review's copy of a board and writes the copy only when it got better. An unrouted copy (no
  track, no via) is judged without KiCad by its placement key (`domain.pcb.placement_key`): parts refused (off the
  board, on another part), then lint errors, lint warnings without the `reference-*` rules, airwire crossings and
  airwire length, the ground nets left out; a routed copy as `board apply-moves` judges it, the moved parts routed
  again (`data.moves`). A move leaving a part that no longer fits is refused. The copy's git state is never checked;
  a KiCad lock still refuses the write.
- `board place-auto --place-only` (MCP `place.place_only`): KRT places the seeds and none is routed. Each seed, its
  electrolytics moved out of a hot part's way and its ground outlines traced, is judged by its placement key
  (`data.seeds[].key`), the seeds are listed best first by that key, and the best legal seed is written with its
  reference labels placed, for a placement review before routing. The answer is `yes` when the written seed's key
  has no refused part and no lint error. A place-only seed's routing fields (`unconnected`, `drc_errors`,
  `track_mm`, `signal_vias`, `cost`) are null. The routed judge across all seeds is what matters: on the pwm SMD
  board the seeds' routed scores ranged from 549 to 1130, so a placement-only pick can choose a seed that routes
  worse. Refused with `--repair-search`, `--repair-llm`, `--llm-model` or `--llm-max-usd` set away from its default.
- `KICAD_SKILL_JOURNAL`: when it names a file, every command appends the `--json` envelope of its result there,
```

In `CHANGELOG.md`, replace:

```text
  in one folder, for place-auto's coming LLM repair step: none of the user's plugins, hooks or MCP servers
  (`--setting-sources project --strict-mcp-config`), only the permission rules given (`--permission-mode dontAsk`),
```

with:

```text
  in one folder, for the LLM steps (place-auto's repair, the placement review): none of the user's plugins, hooks
  or MCP servers (`--setting-sources project --strict-mcp-config`), only the permission rules given
  (`--permission-mode dontAsk`),
```

In `CHANGELOG.md`, replace:

```text
  A seed in which the placer left parts illegal (on another part, off the board) is listed with those parts and
  not routed; the other seeds stand. Each ground but the one that pours the rest gets a pour outline traced from
  its parts, and a part whose inclusion would cut the other ground's pour in two is left outside it, reached by a
  routed track.
```

with:

```text
  A seed in which the placer left parts illegal (on another part, off the board) is listed with those parts and
  not routed, its routing fields (`unconnected`, `drc_errors`, `track_mm`, `signal_vias`, `cost`, `outside_pour`,
  `pour_strips`, `pour_split`) null; the other seeds stand. Each ground but the one that pours the rest gets a pour
  outline traced from its parts, and a part whose inclusion would cut the other ground's pour in two is left
  outside it, reached by a routed track.
```

In `CONFIG.md`, replace:

```text
`kicad-skill board place-auto --repair-llm` (MCP `board_place_auto` with `place.repair_llm`) lets Claude Code, run
headless, repair the board place-auto chose when `board problems` lists an error there.

| Key       | Default | Meaning                                                                                 |
|-----------|---------|-----------------------------------------------------------------------------------------|
| `max_usd` | `10.0`  | The most one LLM run may spend, US dollars; `--llm-max-usd` (`place.llm_max_usd`) wins. |
```

with:

```text
Two commands run Claude Code headless (the `claude` command, logged in), and both read this section:
`kicad-skill board place-auto --repair-llm` (MCP `board_place_auto` with `place.repair_llm`) repairs the board
place-auto chose when `board problems` lists an error there, and `kicad-skill board review-placement` (MCP
`board_review_placement`) reviews a board's placement and proposes part moves beside it.

| Key       | Default | Meaning                                                                                                                                              |
|-----------|---------|------------------------------------------------------------------------------------------------------------------------------------------------------|
| `max_usd` | `10.0`  | The most each run of every LLM step may spend, US dollars; the step's `--llm-max-usd` (`place.llm_max_usd`, `review.llm_max_usd`) wins for that run. |
```

In `src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml`, replace:

```text
# The LLM steps: `kicad-skill board place-auto --repair-llm` (MCP place.repair_llm)
# ==============================================================================
```

with:

```text
# The LLM steps: `kicad-skill board place-auto --repair-llm` (MCP place.repair_llm)
# and `kicad-skill board review-placement` (MCP board_review_placement)
# ==============================================================================
```

In `src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml`, replace:

```text
#          option (the repair's `--llm-max-usd`, MCP place.llm_max_usd) overrides it
```

with:

```text
#          `--llm-max-usd` (MCP place.llm_max_usd, review.llm_max_usd) overrides it
```

In `README.md`, replace:

```text
  outside the request unless you allow it.
```

with:

```text
  outside the request unless you allow it.
- It places a board with KiCadRoutingTools' placer (`board place-auto`), and Claude Code, run
  headless, can review a placement and propose part moves in a folder beside the board
  (`board review-placement`); `board apply-review` writes them once you have looked.
```

In `README.md`, replace:

```text
`kicad-skill mcp` serves these tools over stdin and stdout: `version`, `erc`, `drc`,
`netlist_same`, `schematic_check`, `netlist_export`, `bom`, `fab_export`, `jlc`, `jobset_run`,
`drc_refill`, `route_setup`, `route`, `route_undo` and `footprint_move`. Each one runs the same
```

with:

```text
`kicad-skill mcp` serves these tools over stdin and stdout: `version`, `erc`, `drc`,
`netlist_same`, `schematic_check`, `netlist_export`, `bom`, `fab_export`, `jlc`, `jobset_run`,
`drc_refill`, `route_setup`, `route`, `route_undo`, `footprint_move`, `net_rename`,
`board_place_auto`, `board_review_placement`, `board_apply_review`, `board_problems`, `board_area`,
`board_area_render`, `board_nearest_fit`, `board_pour_check`, `board_apply_moves`,
`board_draw_routes` and `board_steer_routes`. Each one runs the same
```

In `skills/kicad-skill/SKILL.md`, replace:

```text
CLI command and MCP tool names: `erc`, `drc`, `netlist same` / `netlist_same`, `netlist export` /
```

with:

```text
CLI command and MCP tool names: `version`, `erc`, `drc`, `netlist same` / `netlist_same`, `netlist export` /
```

In `skills/kicad-skill/SKILL.md`, replace:

```text
`board pour-check` / `board_pour_check`.
```

with:

```text
`board pour-check` / `board_pour_check`, `board review-placement` / `board_review_placement`,
`board apply-review` / `board_apply_review`, and `board judge-moves` (CLI only: the review's judge).
```

In `skills/kicad-skill/SKILL.md`, replace:

```text
takes `old`, `new` and `force`.
```

with:

```text
takes `old`, `new` and `force`; `board_review_placement` takes `board` and `review: {roles, llm_model,
llm_max_usd}`; `board_apply_review` takes `proposal`, `accept` and `force`.
```

In `skills/kicad-skill/references/pcb-placement.md`, replace:

```text
   on a part moved out of place.
```

with:

```text
   on a part moved out of place.
   To let Claude Code look at the placement before you route, run
   `kicad-skill board review-placement BOARD [--roles roles.toml]` (MCP `board_review_placement` with `board` and
   `review: {roles, llm_model, llm_max_usd}`). It starts Claude Code headless (the `claude` command, installed and
   logged in) on a copy of the board with this page and the roles file; the agent reads the copy with
   `board problems`, `board area` and `board nearest-fit` (step 10) and judges each list of moves it proposes with
   `kicad-skill board judge-moves`, which writes the copy only when the list makes it better. On an unrouted board
   better means a smaller placement key: refused parts (off the board, on another part), then lint errors, lint
   warnings (the reference label rules left out), airwire crossings and airwire length, the ground nets left out;
   on a routed board it means what `board apply-moves` (step 10) judges, the moved parts routed again. The calls
   kept are judged again in order on a fresh copy; when they make the placement better, a folder
   `<name>.review-<YYYYmmdd-HHMMSS>` is written beside the board, and the board itself is never written. The
   folder holds `changes.json` (one list of moves per judged call), `report.json` (the keys before, after and after
   each call, the agent's calls and cost), the judged board, and `before.png` and `after.png`. Look at the
   pictures and the keys, and delete from `changes.json` each call you reject. Then
   `kicad-skill board apply-review FOLDER` (MCP `board_apply_review` with `proposal`) writes the judged board
   through the write guard. With calls removed, reordered or edited it writes nothing at first: it judges what is
   left again on a fresh copy, stores the result and answers `no` with the new keys (`data.step` is `rejudged`);
   `kicad-skill board apply-review FOLDER --accept` (MCP `accept: true`) then writes that stored board. A board,
   project file or roles file changed since the review is refused (`data.changed` names it). The review spends at
   most `--llm-max-usd` US dollars (default: `llm.max_usd` in the configuration, 10). To have the parts placed for
   such a review, `kicad-skill board place-auto BOARD --place-only` (MCP `place.place_only`) lets KRT place every
   seed, routes none, and writes the seed with the best placement key (`data.seeds[].key`). A placement key does
   not foretell the routed result, so route the reviewed board and judge it as step 9 says.
```

In `skills/kicad-skill/references/pcb-placement.md`, replace:

```text
    `target` and whether it `failed`), the denied calls (`denials`), `cost_usd`, `turns` and `timed_out`.
```

with:

```text
    `target` and whether it `failed`), the denied calls (`denials`), `cost_usd`, `turns` and `timed_out`.
    `kicad-skill board review-placement` (step 8) takes a routed board too: each list of moves is then judged as
    `board apply-moves` judges it, and `board apply-review` writes the result once you have looked.
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
board_place_auto places a whole board with KRT's placer, routes every seed and writes the best;
```

with:

```text
board_place_auto places a whole board with KRT's placer, routes every seed and writes the best (place_only:
routes none and writes the seed with the best placement key, for board_review_placement before routing);
```

In `src/kicad_skill/adapters/mcp_server/server.py`, replace:

```text
board_problems, board_area (board_area_render draws it) and board_nearest_fit read a routed board for repair;
```

with:

```text
board_problems, board_area (board_area_render draws it) and board_nearest_fit read a routed board for repair;
board_pour_check checks that each ground net is one piece of copper without its tracks;
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    """Edit a board file: move or turn parts, rename a net.
```

with:

```text
    """Place, review and edit a board file: place its parts, move or turn them, judge moves, rename a net.
```

In `src/kicad_skill/adapters/cli/commands/routing.py`, replace:

```text
    """Place BOARD with KiCadRoutingTools' placer, route every seed, and write the one that routes best.
```

with:

```text
    """Place BOARD with KiCadRoutingTools' placer, route every seed (none with --place-only), write the best.
```

- [ ] **Step 4: Run the tests and check every named command against its help**

Run: `.venv/bin/python -m pytest tests/test_command_lists.py tests/test_skill_md.py tests/test_claude_code_rules.py tests/test_llm_config.py tests/test_packaging.py src/kicad_skill/adapters/cli/commands/routing.py src/kicad_skill/adapters/mcp_server/server.py -q -rs`
Expected: `22 passed`, nothing skipped (measured on this task's code). The MCP tool-list tests
(`tests/test_mcp_server.py`, `tests/test_mcp_kicad.py`) compare against `READ_TOOLS` and `WRITE_TOOLS`, which this
task does not change; the gate runs them.

Run: `.venv/bin/python /home/srvadmin/.claude/plugins/cache/bitranox-skills/bitranox/12.2.4/skills/docs-md-table-formatting/reformat_tables.py --check --strict CONFIG.md`
Expected: exit 0 (the `[llm]` table is aligned).

Run each, and find in its output what the docs above say of it:
- `kicad-skill board --help`: `review-placement`, `apply-review`, `judge-moves`, and the new group summary.
- `kicad-skill board review-placement --help`: `--roles`, `--llm-model`, `--llm-max-usd`; the folder name
  `<name>.review-<YYYYmmdd-HHMMSS>`, `changes.json`, `report.json`, before/after pictures, "BOARD itself is never
  written".
- `kicad-skill board apply-review --help`: `--accept`, `--force`; refused on changed inputs; the trimmed list judged
  again and answered no; `--accept` refused if `changes.json` changed again.
- `kicad-skill board judge-moves --help`: `--moves` (required), `--roles`; the placement key's terms; "COPY's git
  state is never checked; a KiCad lock still refuses the write".
- `kicad-skill board place-auto --help`: `--place-only`, the refused options, the 549 to 1130 warning.

Run: `.venv/bin/python -c "import tests.test_skill_md as t, pathlib; p = pathlib.Path('skills/kicad-skill/references/pcb-placement.md').read_text(encoding='utf-8'); print(sorted(t._missing_commands(p)), t._misplaced_options(p), t._unknown_options(p))"`
Expected: `[('checks',), ('today',)] [] set()`: SKILL.md's own command and option scan, run over the rules page,
finds every option on the command it follows and every command but two words of prose ("kicad-skill checks",
"kicad-skill today", in the page's opening section, not invocations; the same two on Task 10's commit).

- [ ] **Step 5: Gate and commit**

Gate as in Global Constraints; on `ALL GATES PASSED`, write the message to a file in its own command, then
`git add tests/test_command_lists.py CHANGELOG.md CONFIG.md README.md skills/kicad-skill/SKILL.md
skills/kicad-skill/references/pcb-placement.md src/kicad_skill/adapters/config/defaultconfig.d/55-llm.toml
src/kicad_skill/adapters/mcp_server/server.py src/kicad_skill/adapters/cli/commands/routing.py` and
`git commit -F <file>`.
Subject: `M2 docs: review-placement, apply-review, judge-moves and --place-only in the changelog, rules page and lists`.

### Task 12: the real run on pwm's SMD board (controller; it spends money, so it runs only on the user's go)

**Files:**
- Modify: `docs/plans/2026-12-07-llm-review-design.md` (a "Measured" section at its end)

**STOP conditions** - stop and report rather than improvise, if:
- the user has not said go for this run in the session that runs it (its cost is capped by `[llm] max_usd`, 10 USD);
- any earlier M2 task is not committed with the gate green.

- [ ] **Step 1: Copy the board**

Copy pwm-pump-controller's SMD board with its project files into a fresh folder outside both repositories (the real
board is never the target of this run).

- [ ] **Step 2: Place, review, apply, route**

Run in order, each with `--json`, keeping every envelope: `kicad-skill board place-auto <copy> --place-only` (with the
netlist and roles pwm's build uses), `kicad-skill board review-placement <copy> --roles <roles>`, then
`kicad-skill board apply-review <proposal>` (and `--accept` if the list was trimmed), then
`kicad-skill board route all <copy>`.

- [ ] **Step 3: Record**

Add to the design doc's "Measured" section: the placement key before and after the review, the proposal's change
count, the run's cost, turns and minutes, the routed result of the reviewed board (unconnected, DRC errors, copper)
against the routed result of the same seed unreviewed (risk 2 of HIGH), and the proposal's `stale_outlines`.

- [ ] **Step 4: Gate and commit**

Gate as in Global Constraints; subject: `docs: [26] M2 measured on pwm SMD: placement review, apply, route`.
