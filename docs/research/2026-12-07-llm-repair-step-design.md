# Design: place-auto's opt-in LLM repair step through Claude Code headless

The arms test (`2026-12-07-repair-arms-results.md`) met its pre-registered rule 1: an LLM repaired both SMD seeds the
fixed repairs left open. The user chose how the step reaches the model (D-llm-route): Claude Code headless, the
`claude -p` command, run with the arms test's brief and shell access to `kicad-skill`. This replaces the
pre-registration's "a model call with an API key": no `anthropic` package, no key; the step needs the `claude` CLI
installed and logged in wherever place-auto runs.

## What the headless run was measured to do (Claude Code 2.1.337, lxc-pydev, 2026-12-07)

Each row is MEASURED: a `claude -p ... --output-format stream-json --verbose` run in an empty scratch directory,
read from its own event stream.

| Question                                            | Flags                                                                              | Observed                                                                                                            |
|-----------------------------------------------------|------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------|
| Does a run without `--bare` use the existing login? | `--model opus`                                                                     | yes: `apiKeySource: none`, the reply came back; `--bare` would read only `ANTHROPIC_API_KEY` (its `--help` text)    |
| What loads from the user's setup?                   | `--setting-sources project --tools ""`                                             | none of the user's plugins or hooks; only Claude Code's built-in `cc-plugin-*` set and the claude.ai Docs connector |
| Can the connector be dropped?                       | `--strict-mcp-config`                                                              | yes: `mcp_servers: []`                                                                                              |
| Is Bash fenced to one command?                      | `--tools Bash,Read --allowedTools "Bash(kicad-skill *)" --permission-mode dontAsk` | `ls /` denied; `kicad-skill --version` ran                                                                          |
| Can a chain slip past the fence?                    | same                                                                               | `kicad-skill --help; ls /` and `kicad-skill --help && cat /etc/hostname` both denied                                |
| What may Read open?                                 | same                                                                               | a file in the working directory: yes; `/etc/hostname`: denied                                                       |
| Can Write be confined?                              | `--tools Bash,Read,Write --allowedTools ... "Edit(./**)"`                          | a file in the working directory written; one outside denied and absent                                              |
| Can Write be held to one subfolder?                 | `--allowedTools ... "Edit(./proposals/**)"`                                        | `proposals/m.json` written; `b.kicad_pcb` in the folder and `proposals/../x.json` denied; Read of the board allowed |
| Is a denial reported?                               | any                                                                                | `result.permission_denials` lists each denied call with its input                                                   |
| What does a run cost?                               | the four probes                                                                    | `result.total_cost_usd` 0.027 to 0.045 for 1 to 5 turns                                                             |

## The step

- Opt-in: `board place-auto --repair-llm` (MCP `repair_llm`), off by default. It runs after the fixed repairs, on the
  board place-auto chose, and only when `board problems` lists an error there.
- A scratch working directory holds a copy of the board with its project, the roles file and the rules page. The
  agent never learns the real board's path, and its Read and Write stop at that directory (measured above).
- Allowed: Bash only for the six board commands the arms brief names (`board problems`, `board area`,
  `board nearest-fit`, `board apply-moves`, `board draw-routes`, `board steer-routes`), each as its own
  `Bash(kicad-skill board <verb> *)` rule; Read; Write only under `proposals/`, so the board copy changes only through
  the writing commands. `--permission-mode dontAsk`, so
  nothing waits for a person.
- The brief is the pre-registered one, its paths filled in. Its 6-writing-call budget stays a rule in the brief;
  place-auto counts the writing calls from the event stream and reports them, and `--max-budget-usd` bounds the cost.
- The result: the working copy is judged by the `board apply-moves` key against the board as place-auto had it and
  written through the write guard only when better, as every other repair. Each writing call already keeps only a
  better board, so the copy can only be better or equal.
- Reported: whether it ran and why not, cost, turns, writing calls, denials, before and after.

## Real runs (MEASURED, 2026-12-07, lxc-pydev, Claude Code 2.1.337, model opus)

`board place-auto --seeds 8 --repair-search none --repair-llm --llm-max-usd 10` on a fresh copy of the arms test's
input board (pwm SMD, seed 8: ADC_SCK to J5.3 left open), each through the CLI. Run 1 at commit 7a8553c, runs 2
and 3 with the fixes below uncommitted (the run logs hold the diff's sha256).

| Run | Agent read the rules page | Writing calls (kept)         | Unconnected | Copper mm      | Cost USD | Turns | Agent s |
|-----|---------------------------|------------------------------|-------------|----------------|----------|-------|---------|
| 1   | no (searched, denied)     | 1 (1); 2 `--help` miscounted | 1 -> 0      | 645.9 -> 675.1 | 0.33     | 16    | 73      |
| 2   | yes                       | 2 (verdicts lost)            | 1 -> 0      | 645.9 -> 720.2 | 0.51     | 19    | 142     |
| 3   | yes                       | 3 (no, no, yes)              | 1 -> 0      | 645.9 -> 711.1 | 0.61     | 22    | 139     |

For comparison, the arms test's in-session LLM arm on the same board: 1 writing call, unconnected 0, 668.1 mm.

What the runs changed:

- Run 1's agent never read the rules page: the brief called it "references/pcb-placement.md of the kicad-skill
  plugin", so it searched the filesystem and a plugin folder, and both were denied. The brief now says the current
  folder holds everything and that other shell commands are blocked; runs 2 and 3 read the page first.
- Run 1 counted two `board X --help` calls as writing calls, and `kicad-skill --help` was denied: help is now
  allowed (`Bash(kicad-skill --help)`, `Bash(kicad-skill board --help)`) and never counted.
- Run 2's verdicts could not be read from the agent's stream: it piped one command through `grep`, and the other's
  output did not parse there. Every CLI command now appends its envelope to the file `KICAD_SKILL_JOURNAL` names,
  the step sets that to a file outside the agent's folder, and the writing calls come from it (run 3: all three).
- Read-only shell commands inside the folder are allowed by Claude Code itself (`cd` into it, `ls`, `cat`, `grep`,
  `head`); `python3` and anything that names a path outside the folder were denied. They cannot write, so the board
  copy still changes only through the writing commands.
- `data.llm.calls` lists every call, so a run can be audited by what the agent did, not only by its outcome: run 1
  succeeded without the rules.

## Defaults

Model `opus` and a cost cap of 10 USD, chosen with the three runs above in hand: about 16 times the most
expensive run, so the cap stops a runaway rather than a normal repair; `--llm-max-usd` lowers it per call.
