# Working on kicad-harness

kicad-harness is the toolkit and rulebook that coding agents use to build KiCad 11 projects.
Keep it **generic**. No project, board, part or vendor-application details go into the
library, the rules or the skill: they belong in the user's project (its KiCad files and
kicad-harness.toml). `tests/test_rules.py` guards the rulebook.

This repository is public and takes changes from its users. [CONTRIBUTING.md](CONTRIBUTING.md) says
what must stay out of the code, tests, commit messages and pull requests, and what to show the user
before anything is pushed.

## Codex in this checkout

This repository develops the toolkit. Board projects receive their own instructions from
`kh agent install codex --project <board-root>`. Keep those instructions in `agent.py`.
Use existing `.venv/bin/kh`, `.venv/bin/pytest` and `.venv/bin/ruff` when present. For a
new checkout create a virtual environment and install `pip install -e '.[dev]'`.
Run `kh doctor --json` to see which KiCad 11 is used (`KICAD_CLI` chooses another). Any
Python from 3.10 works. Without KiCad 11 the integration tests fail; don't make them skip.

Refresh the local skill without modifying this file or the user's global settings with
`.venv/bin/kh agent install codex --dest .agents/skills/kicad-harness`.
For review behavior test `kh review --through STAGE --json` on a temporary fixture, with
`KICAD_HARNESS_CACHE` set to a temporary folder (the tests do) so that your own records stay.
Keep skipped, missing, waived and manual checks distinct.
See [BENCHMARK.md](BENCHMARK.md) for comparing design reviews.
A board made in this repository (`examples/`) is a board project like any other: follow the skill,
stage by stage, with the hooks of `kh agent hooks codex`.

## Layout
- `src/kicad_harness/`: library modules (see `__init__.py`), the CLI (`cli.py`), and
  `rules/catalogue.yaml` (the rulebook), `rules/checks.py` (shared context and exports),
  and `harness/` (stage gates, their records, the Claude Code hooks).
- **A project is its KiCad files and one `kicad-harness.toml`.** Nothing else of ours is
  written there: no spec, script, state or cache. `harness/state.py` keeps records in the user's
  cache folder, by the real path of the `.kicad_pro`; one that is missing never counts as an
  approval. `rules.check()` reads the native files and the TOML, never the records.
- Whatever would write in a project calls `project.refuse_unsupported()` first: settings without
  the `schema_version` that is read (`project.SCHEMA`) are refused before anything changes.
- `src/kicad_harness/pcb/`: the public PCB API goes through `backend.current()`. `_ipc/`
  drives headless KiCad 11 servers (kicad-python, `kipy`), `_shared/` holds the algorithms,
  which reach KiCad only through the open session (`_shared/driver.py`). `build.build()`,
  `copper.route()` and `setup.setup()` take a spec file and are internal: `kh build` uses their
  algorithms, `tests/generate.py` drives them for the tests, no command does.
- `kh edit`: `changes.py` (change sets), `session.py` (who has the project open, snapshots, live
  commits) and `transaction.py` (checks, journal, recovery). `rules.checks.evidence()` is what KiCad
  finds, compared by `gates.regressions()` for an edit and held to `gates.shortfalls()` for a new
  board (`kh build`); `inputs.sources()` are the fingerprints. A new way to fail while writing gets
  its fault injected in `tests/test_transaction.py`, and the next run settles it or says how.
  `ctx.sch` is `sheet.SchematicEdit`, `ctx.library` is `libraries.LibraryEdit`; both work on the
  edit's parsed files and write nothing in the project. `schematic.Uses` says where a part, sheet
  or library entry is used. `ctx.pcb` is `pcb/sync.BoardEdit`: `Plan` finds and makes the
  differences on the board's tree, `repairs()` the `Handoff`, a versioned format that placement and routing read. `pcb/repair.py` settles it
  locally (`Job.attempt` makes one candidate, `judge` asks KiCad's fills), on `pcb/joints.py`: a
  candidate's copper and how KiCad joins it. Neither changes the tree before a repair is `done`,
  and no whole-net removal or board routing belongs there. `tests/conftest.py` has a small
  project for them (`kit`) and a routed one (`routed_project`). `session.LIVE_PROVEN` gets a
  KiCad version only after its real editor, undo included, was shown to work; a headless server
  or `tests/fake_kicad.py` is no proof.
- `src/kicad_harness/skill/`: the Agent Skill (`SKILL.md`, `api.md`, `examples/`). `rules.md`
  is generated from the catalogue at install time, so don't add a copy. `tests/test_build.py`
  runs `examples/build.py`.
- `README.md` holds only the overview and a TL;DR that links to `docs/`, one page per topic.
  Details go in those pages.
- `tests/`: unit tests (no KiCad) and integration tests (`-m kicad`, need KiCad 11), most in
  `test_kicad.py`, `test_ipc.py` and `test_board_regression.py`. `tests/boards.py` makes and
  edits board files for them, and the `session` fixture opens boards in KiCad.
  `tests/fixtures/make_fixture.py` regenerates the demo project, and `tests/fixtures/generation/`
  has the placement data that `tests/generate.py` and the `demo` fixture use. `tests/defects.py` is
  the defect corpus: the demo with one fault seeded per rule. A new checker gets a defect
  there, so `test_defects.py` (`-m kicad`) shows it fires on the fault and not on the
  clean demo. `tests/golden/` holds
  footprint writer output, which must stay byte-identical.

## Rules for changes
- A new rule: add it to `catalogue.yaml` (id, stage, title, rule, why; optional recipe,
  auto, confirm). Keep it short: what to do (with its exceptions) and why. `kh` commands
  and library calls go in `recipe`. Prefer a checker over a confirm-rule: add one to
  the corresponding stage module and re-export it from `rules/checks.py`.
  Each checker in `auto` returns `[(severity, message,
  where)]` and raises `Skip` when there's nothing to check, or `Missing(msg, needs)` when
  it can't run for want of a tool or of a stage's design file (`needs`: tool, schematic,
  board): the stage gates block on `Missing`, not on `Skip`. An error with a fourth item
  `True` is the stage's unfinished work (unrouted nets, tracks not laid straight): it blocks
  the gate, neither an edit nor the end of a turn in that stage. `confirm: true` only for what no checker can judge and is
  worth the agent's time; a rule with neither is guidance. Board checks read the file
  (`pcb.routes.Copper` for the copper), without starting KiCad.
  Merging or renumbering rules makes the records that name them wrong: bump `state.VERSION`,
  and carry a confirmation or waiver over only when its rule asks for no more than it did.
- The harness reads only the catalogue's `stage`, `auto` and `confirm`, and the project's
  own paths (`harness/inputs.py` says which files each stage covers).
- Output formats (footprints, BOM, pin maps, images) are stable. Change them only on
  purpose, and regenerate the goldens in the same commit.
- Every CLI command keeps `--json` and the exit codes (0 ok, 1 findings, 2 usage/tool).
- KiCad 11 has no `pcbnew` module: nothing imports it. `kipy` stays inside `pcb/_ipc` and
  `pcb/ipc.py` (`tests/test_backend.py`). `kicad_harness.cad` is imported only inside FreeCAD.

## Checks before committing
```sh
ruff check .
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest            # unit
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -m kicad   # integration, KiCad 11
```
The integration tests are slow: `--shard 0/4` to `--shard 3/4` are four parts to run side by
side, as CI does.
