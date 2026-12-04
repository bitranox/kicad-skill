# Installing kicad-skill

kicad-skill is a Python package with a command line (`kicad-skill`), an MCP server
(`kicad-skill mcp`) and a Claude Code skill. It drives KiCad through `kicad-cli`, so KiCad itself
must be installed too.

## What you need

- Python 3.10 or newer. [uv](https://docs.astral.sh/uv/) is the recommended way to install and
  run it; pip works as well. On Windows the free-threaded builds (3.14t, 3.15t) cannot install
  it yet: the `mcp` package requires pywin32 there, which publishes no free-threaded wheels.
- KiCad 10 with `kicad-cli` on `PATH`. To use a different `kicad-cli`, set
  `KICAD_CLI=/path/to/kicad-cli`.
- For routing only: git, uv and a Rust toolchain (`cargo` and `rustc`, from
  [rustup](https://rustup.rs/)). Every other command runs without them.

## Install uv

```bash
# macOS and Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## Run it without installing

`uvx` runs the released package in a temporary environment:

```bash
uvx kicad-skill --help
uvx kicad-skill version --json     # which kicad-cli runs, and its KiCad version
```

## Install the command

```bash
uv tool install kicad-skill        # an isolated environment, kicad-skill on PATH
uv tool upgrade kicad-skill        # later, to the newest release
```

With pip instead, in a virtual environment of your choice:

```bash
python -m pip install kicad-skill
```

## Use the Python API in your own project

```bash
uv add kicad-skill
```

`kicad_skill.schematic`, `kicad_skill.footprint`, `kicad_skill.check`, `kicad_skill.fab` and
`kicad_skill.guard` are then importable. Each opens with a runnable example in its docstring:
`python -c "import kicad_skill.footprint as m; help(m)"`.

## From a checkout

```bash
git clone https://github.com/bitranox/kicad-skill.git
cd kicad-skill
uv sync                            # the project environment in .venv, dev tools included
uv run kicad-skill --help
```

For working on kicad-skill itself (`make test`, the test markers, the release steps), see
[DEVELOPMENT.md](DEVELOPMENT.md).

## Check the installation

```bash
kicad-skill --version              # prints: kicad-skill version X.Y.Z (the installed release)
kicad-skill version --json         # kicad-cli found, and the KiCad version it reports
```

`kicad-skill version` exits 2 with a `KicadCliError` when no `kicad-cli` is found.

## Routing: build the router once

Routing uses KiCadRoutingTools, built from source at a pinned commit:

```bash
kicad-skill route setup --json
```

The first run downloads the source, makes the router's own Python environment with uv and compiles
its Rust core with cargo, which takes about a minute. Later runs, and every `route` command, reuse
that build. A missing git, uv, cargo or rustc is reported by name with how to install it. The
source repository, the commit and a folder of local patches are settings, so a fork builds the
same way: see [CONFIG.md](CONFIG.md), section `[krt]`.

## Claude Code

The repository is a Claude Code plugin marketplace. In Claude Code:

```text
/plugin marketplace add bitranox/kicad-skill
/plugin install kicad-skill@kicad-skill
```

This installs the skill and registers the MCP server pinned to the released version. For the MCP
server alone:

```bash
claude mcp add kicad-skill -- uvx kicad-skill mcp
```
