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
| Can Write be held to one subfolder?                 | `--allowedTools ... "Edit(./proposals/**)"`                                        | `proposals/m.json` written; `b.kicad_pcb` in the folder and `proposals/../x.json` denied; Read of the board allowed  |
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

## Not decided here

The default cost cap and model are put to the user with the first measured cost of a real repair run.
