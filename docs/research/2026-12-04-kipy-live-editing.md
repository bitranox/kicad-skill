# kipy live editing on KiCad 10: what works (2026-12-04)

Grounding for backlog item [30], live editing through KiCad's official IPC client (`kicad-python`, import `kipy`).

Every finding carries a tag:

- **MEASURED**: run against a live KiCad on this date, with the call and its output recorded below.
- **CITED**: read from KiCad or kipy documentation, not run here.
- **READ**: read from the installed kipy source or its protobuf stubs, not exercised against KiCad.

## Setup

- KiCad 10.0.8 (Linux distribution package), `kicad-cli` 10.0.8.
- `kicad-python` 0.9.3 (newest on PyPI, uploaded 2026-12-01), with protobuf 5.29.6 and pynng 0.9.0, in a throwaway venv
  built from the Python 3.14 the system provides.
- `pcbnew`, `eeschema` and the `kicad` project manager ran under a private Xvfb display. Each one ran with
  `KICAD_CONFIG_HOME` pointing at a scratch copy of the user configuration and `TMPDIR` pointing at a scratch directory, so
  the real configuration and `/tmp/kicad` stayed untouched.
- The test board is a copy of a real two-layer THT board: 44 footprints, 213 tracks, 1186 vias, 58 zones, 22 nets.

## Turning the API server on, and finding it

| Fact                                                                                                                                                                                                                                                        | Tag      |
|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|----------|
| The server is switched by `api.enable_server` in `<config>/10.0/kicad_common.json` (Preferences > Plugins in the GUI). With `false`, pcbnew starts and no `kicad/` socket directory appears.                                                                | MEASURED |
| `KICAD_CONFIG_HOME` is honoured, so a test or tool can enable the server in a private config without touching the user's.                                                                                                                                   | MEASURED |
| The socket is `$TMPDIR/kicad/api.sock` (with `api.lock` beside it). With `TMPDIR` unset that is `/tmp/kicad/api.sock`, which is kipy's default.                                                                                                             | MEASURED |
| A second instance, started while `api.sock` is live, listens on `$TMPDIR/kicad/api-<pid>.sock`. kipy's default connects only to `api.sock`, so it reaches the FIRST instance and never the second.                                                          | MEASURED |
| After an instance exits on SIGTERM, its socket file stays behind and refuses connections (`ConnectionError: Failed to connect to KiCad: Connection refused`). The next instance started reclaims a stale `api.sock`.                                        | MEASURED |
| Which instance holds a board: `GetOpenDocuments(DOCTYPE_PCB)` returns `board_filename` (base name) plus `project.path` (directory), enough to match an absolute path. Probing every `api*.sock` and asking each one mapped three instances to their boards. | MEASURED |
| No instance running: `KiCad().ping()` fails at once (`ConnectionError ... Connection refused`, under 0.1 s); a socket path in a missing directory fails with `... Permission denied`.                                                                       | MEASURED |
| kipy reads `KICAD_API_SOCKET` and `KICAD_API_TOKEN` from the environment; KiCad sets both for plugins it launches itself. Both names are present in KiCad 10's `libkicommon`.                                                                               | READ     |
| The KiCad lock file (`~<name>.kicad_pcb.lck`) names only host and user, never a PID or socket, and stays behind after a SIGTERM exit just like the socket.                                                                                                  | MEASURED |
| `kicad-cli` 10.0.8 has no `api-server` subcommand (top-level help lists only fp, jobset, pcb, sch, sym, version). kipy 0.9.3 nonetheless ships `kipy.server.KiCadServer`, which launches `kicad-cli api-server --socket ...`; that path needs KiCad 11.     | MEASURED |

## PCB operations against a live pcbnew

Every call went through kipy 0.9.3 against the standalone `pcbnew` process. `b = KiCad().get_board()`.

| Operation | Result | Call and observed output |
|---|---|---|
| Version handshake | works | `get_version()` 10.0.8, `get_api_version()` 10.0.8, `check_version()` True |
| Read board items | works | `get_footprints/get_tracks/get_vias/get_zones/get_nets`: 44/213/1186/58/22; `get_as_string()` returns the whole board as S-expression text (862173 chars) |
| Move a footprint | works | set `fp.position`, `update_items(fp)`; re-read shows the new position |
| Rotate a footprint | works | set `fp.orientation = Angle.from_degrees(90)`, `update_items`; re-read Angle(90.0) |
| Change a value | works | set `fp.value_field.text.value`, `update_items`; re-read shows it; the window title gains `*` (document marked modified) |
| Add / delete a track | works | `create_items(Track(...))` returns the item with a new id; `remove_items` deletes it |
| Add a via | partial | `create_items(Via())` succeeds with diameter 0 and drill 0, no error. Sizes must be set explicitly (`diameter`, `drill_diameter`); then they round-trip |
| Change a track's net | partial | on a track connected to pads, `update_items` RETURNS the new net but a re-read shows the old one: connectivity re-assigns it, and the response does not say so. On a floating track the change sticks |
| Add a footprint | works | `create_items(FootprintInstance(proto=existing.proto))` with the id cleared creates a copy (44 -> 45 footprints); library placement was not tried |
| Selection | works | `add_to_selection`, `get_selection`, `clear_selection` |
| Refill zones | works | `refill_zones(block=True)` returned after 0.5 s for 58 zones |
| DRC | missing | no DRC request exists for KiCad 10. The DRC task messages (`StartDrcTask`, `GetDrcTaskResult`) are marked `Since: 11.0`, and importing their module from kipy 0.9.3 fails (see below). `run_action("pcbnew.DRCTool.runDRC")` returns `RAS_OK` but yields no result data |
| Fabrication export over IPC | missing | `RunBoardJobExport*` cannot be built: `import kipy.board_jobs` fails in 0.9.3. `kicad-cli` stays the export path |
| Save | works | `save()` writes the file (hash changed) |
| Reload from disk | works | after editing the `.kicad_pcb` on disk while it was open, `revert()` reloaded it and the editor showed the on-disk value; the modified marker cleared |
| Commits and undo | works | `begin_commit()` ... `push_commit(c, msg)` = one undo step. Without a commit, each `update_items` call is its own undo step. `run_action("common.Interactive.undo")` / `...redo` step through them (three undos restored value, rotation and position in reverse order) |
| Drop a commit | works | `drop_commit(c)` discards; reads made INSIDE the open commit already returned the old (committed) value, so a client cannot read back its own pending changes |
| Undo history after revert | note | after `revert()` the editor's undo and redo buttons are disabled: a reload empties the history |

## Schematic over IPC on KiCad 10

| Fact                                                                                                                                                                                                                                                                     | Tag      |
|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|----------|
| A standalone `eeschema` with the server enabled opens its own `api-<pid>.sock`. It answers `GetOpenDocuments(DOCTYPE_SCHEMATIC)` (the open sheet is named in `board_filename`) and nothing else: `Ping`, `GetVersion` and `RunAction` all return `no handler available`. | MEASURED |
| A standalone `pcbnew` answers `GetOpenDocuments(DOCTYPE_SCHEMATIC)` with `no handler available`.                                                                                                                                                                         | MEASURED |
| The `kicad` project manager opens its own socket and answers `Ping` and `GetVersion`, but `GetOpenDocuments` and `RunAction` return `no handler available` while no editor is open.                                                                                      | MEASURED |
| Not measured: the project manager with the PCB editor opened inside it (needs a GUI click; no input tool was available on the virtual display).                                                                                                                          | -        |

So on KiCad 10 there is no schematic editing over IPC, as expected.

## kipy 0.9.3 packaging defects

| Module                                                                                | Import result                                                             | Tag      |
|---------------------------------------------------------------------------------------|---------------------------------------------------------------------------|----------|
| `kipy`, `kipy.board`, `kipy.board_types`, `kipy.server`, `kipy.tasks`, `kipy.project` | imports                                                                   | MEASURED |
| `kipy.board_jobs`                                                                     | `TypeError: ... couldn't resolve name '.kiapi.common.types.Units'`        | MEASURED |
| `kipy.board_rules`, `kipy.proto.board.board_tasks_pb2`                                | `TypeError: ... duplicate symbol 'kiapi.board.BoardDesignRules'`          | MEASURED |
| `kipy.schematic`                                                                      | `ImportError: cannot import name 'PageSettings' from 'kipy.common_types'` | MEASURED |
| `kipy.schematic_jobs`                                                                 | `ImportError: cannot import name 'JobResult' from 'kipy.common_types'`    | MEASURED |
| `kipy.proto.schematic.schematic_commands_pb2`                                         | imports, but defines no messages                                          | MEASURED |

The wheel mixes KiCad 10 protocol files with KiCad 11 Python wrappers. Of the protocol messages that carry a version
tag, 46 say `Since: 11.0` (DRC, ERC and refill tasks, task status, library tables, forward and back annotation).
(READ). The board API that KiCad 10 serves works; the KiCad 11 parts cannot be imported.

## KiCad 11 (cited, not measured)

- KiCad 11 adds a headless server through `kicad-cli api-server`, which kipy reaches with its `headless` option and can
  preload a board, schematic or project (CITED: kicad-python documentation, `docs.kicad.org/kicad-python-main`).
- Plotting and export through the IPC API arrive in KiCad 11; KiCad 9 and 10 lack them (CITED: IPC API add-on developer
  documentation, `dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/`).
- kipy documents `get_schematic()` as added for KiCad 11; the IPC documentation describes schematic coverage as still being
  extended (CITED, same two sources). How complete schematic editing is in KiCad 11 was not checked.
- The SWIG `pcbnew` bindings are removed in KiCad 11 (CITED: kicad-python package description).

## Implications for [30]

1. The KiCad 10 PCB live path is real: read, move, rotate, value, track and via create and delete, footprint copy, refill,
   save, reload, and undo through commits all work. One `begin_commit`/`push_commit` per tool call gives the user one undo
   step per agent action.
2. Discovery must not rely on kipy's default socket: enumerate `$TMPDIR/kicad/api*.sock` (and the Flatpak path kipy
   knows), skip sockets that refuse, and pick the instance whose `GetOpenDocuments` names the target board. The KiCad lock
   file cannot do this alone: it names no process, and both lock and socket outlive a killed KiCad.
3. Verify every write by reading it back. `update_items` reported a net change that connectivity silently undid, and
   `Via()` without sizes creates a zero-size via without complaint.
4. A file-level write to an open board does not have to be refused if the live editor holds no unsaved changes: write the
   file, then `revert()` reloads it. That reload empties the user's undo history, which needs to be part of the decision.
5. DRC, ERC, fabrication export and all schematic editing stay on `kicad-cli` and file-level writes on KiCad 10. kipy 0.9.3
   cannot import its own KiCad 11 modules, so a pin must allow only the board modules, or wait for a fixed release.
6. Testing works headlessly: Xvfb plus a private `KICAD_CONFIG_HOME` and `TMPDIR` give an isolated, API-enabled pcbnew in
   a few seconds, usable as an integration fixture.

The first design question for [30] is how write_guard's live branch identifies the instance that owns a locked file, and
what it does when that instance has unsaved changes: edit live over IPC, or refuse.
