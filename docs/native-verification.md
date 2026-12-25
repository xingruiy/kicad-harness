# Native workflow verification

Local qualification on macOS with KiCad CLI 11.0.0 and kicad-python 0.9.3.
The release fixtures use temporary projects and isolated KiCad servers. Relocation on
this host exercises a fresh project path and empty cache. A second machine and the
interactive desktop editor remain untested.

## What the checks establish

- **Generation and portability.** The release fixture builds and relocates the board,
  removes the original and cache, and checks it again. Only native assets, library tables
  and one `kicad-harness.toml` are required. Generated exports are optional.
- **Incremental edits.** The lifecycle fixture makes a manual change in a private KiCad
  server, adds a capacitor, synchronizes and repairs, moves a routed connector by 5 mm,
  and reopens the board. The second sync produces zero changes. The fixture compares
  copper by UUID, preserves unaffected footprints and checks connectivity, schematic
  parity, ERC and DRC. It restores the fixture project file after the simulated manual
  edit because the server rewrites the root sheet UUID.
- **Scope and recovery.** Repair tests cover fixed branches, a nearby unlocked track,
  a differential pair, an obstructing pour and exhausted bounds. The crash test kills
  publication between schematic and board writes. The next edit restores the baseline
  byte for byte before retrying. Concurrent saves require reconciliation whenever
  ownership of a replacement is uncertain.

## Capability boundaries

The board probe supports snapshots, push, drop, item updates and removals on a private
server. It cannot establish desktop undo. An IPC footprint update changed unrelated
geometry in the probe with KiCad 11.0.0; the nightly in CI changes the value alone there.
That covers the probe's plain footprint only, so each change is still rehearsed on a copy.
No desktop editor version is enabled for live writes. Save and
close affected documents and regenerate the preview from disk. Native desktop PCB
update equivalence is unverified. The tests use KiCad netlists, pad assignments,
library checks and parity for comparison.

Run `kh doctor --json` for installed capabilities. Run `ruff check .`, `pytest`
and `pytest -m kicad` in a clean checkout for the current test results.
