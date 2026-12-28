# Changelog

## 0.1.0

First release, for KiCad 11.

- **Projects.** The KiCad files and one `kicad-harness.toml` are the whole project. `kh init` makes
  an empty one, or adds the settings file to a KiCad project you already have.
- **`kh build`** makes a new project from one Python program: schematic, libraries, placement and
  routing. It is checked at each step, and written only when it passes. `ctx.exclude_erc()` accepts
  an ERC violation on purpose, with its reason.
- **`kh edit` and `kh pcb sync`** change an existing project. A change is previewed, compared with
  the project as it was, and written whole or not at all; the next run takes back a crashed one.
  Close the project in KiCad first: live edits of an open board are not enabled.
- **The rulebook.** 30 design rules in six stages, from the datasheets to the manufacturing files.
  `kh check` tests 24 of them.
- **Stage gates.** A stage is passed with clean checks and recorded evidence (`kh stage`,
  `kh confirm`, `kh waive`, `kh ask`), `kh review` checks it all afresh, and hooks for Claude Code
  and Codex hold the agent to it: a turn can't end on a design that went past its gates.
- **Poured rails.** `branch_a` beside `current_a` in `[intent.nets]` holds the tracks of a net to what
  they carry when its main current runs in pours (R0, R3).
- **Load cases.** `[[intent.load_cases]]` names currents and the parts they run between. R3 and
  `kh pcb power` solve the pours, tracks and vias for them: drop, loss, the busiest vias, the
  crowded places and an estimate of the board's temperature, with pictures.
- **Straight tracks.** R4 holds tracks to horizontal, vertical and 45-degree lines that bend by 45 or
  90 degrees, with no bend that a straighter way would save. The routers draw like that, and
  `kh pcb straighten` lays the tracks of an existing board anew. `any_angle` in `[intent.routing]`
  exempts nets.
- **Commands** for schematics (netlist, ERC, BOM, pin maps, renders), footprints and layouts next to
  their datasheet figures, boards (nets, neck-downs, 3D renders, plots), manufacturing files
  (Gerbers, drill, BOM, placement, `--verify`) and 3D models with FreeCAD. Each has `--json`.
- **An Agent Skill** for Claude Code and Codex: `kh agent install`.
- **Six example boards**, designed by an agent from written briefs. None has been built.
