# How the harness works

**You can skip this page.** Your agent already knows all of it from the skill and runs these
commands itself. To move on a stage, waive a finding or review a design, just ask it to. Read on if
you want to know what happens underneath, or to run the commands by hand.

The gates are in the CLI, so they apply whichever agent runs them. A project moves through six
stages: process, schematic, footprints, placement, routing, fab.

- **Stage gates.** `kh stage next` moves the project to the next stage only when:
  - the automated checks of this stage and every earlier one pass, or the user waived
    the findings;
  - every confirm-rule is confirmed with its evidence (`kh confirm ID --how "..."`);
  - every question put to the user (`kh ask`) has its answer recorded (`kh answer`).
- **Recorded outside the project.** The stage, the confirmations, the waivers with their
  reasons and the user's answers are kept in your cache folder on this machine, by the path of
  the `.kicad_pro`: `$KICAD_HARNESS_CACHE`, else `~/Library/Caches/kicad-harness` on macOS and
  `~/.cache/kicad-harness` on Linux. A copied or moved project, another computer or a cleared
  cache starts with none, and none is ever assumed. A confirmation goes stale when its stage's
  design changes: for the schematic its parts, nets and notes, for the routed board its copper,
  footprints and rules. Moving a symbol on its sheet or a reference on the silkscreen leaves it
  valid. If two writers edit the records, the second save reports a conflict: read
  the latest and retry the change.
- **A way out of a wrong check.** `kh ask --rule ID "..."` puts a finding that doesn't
  fit the design to the user as a question, so the agent need not bend the design to
  pass. Mounting holes centred on the board's edge are one example: the checks report them as
  outside the outline. The agent asks, the user accepts it, and the waiver names that question.
- **Hooks** for Claude Code and Codex, which hold the agent to the gates.
  - The session starts with the project's status.
  - Writing a whole KiCad file over an existing one is denied, and so is a folder outside
    the layout.
  - An edit that breaks a KiCad file is sent back.
  - A design that went on past gates it never passed is sent back, with what blocks them.
  - Ending a turn runs the checks of the stages the session changed, up to the current
    stage. A later stage is checked only when files no earlier stage covers changed, so
    placing a board doesn't trigger the fab check for unrouted nets. While the checks
    report errors, the agent is sent back to fix them, to get a waiver, or to ask the
    user. This happens at most 3 times per prompt. `[project.harness] stop = "warn"`
    only tells the user instead.

`kh status --json` separates `historical_completion` from current `verification`, which is
`unknown` when the last cumulative check is missing, partial or stale; `kh check` refreshes
it. A required tool that failed to run can block completion.

`kh check` itself reads only the KiCad files and `kicad-harness.toml`, never these records: a
waived finding is still in its report. The gates, the hooks and `kh review` apply the records.

## Waivers

Preview the scope of an exception with `kh waive S3 --ref J1 --dry-run`.
Use `--ref J1` for the complete designator. `--match J1` also matches a whole
reference, while `--contains J1` includes J10 and J101. A finding listing several
parts is waived as a unit. Omitting the selector waives the rule as a whole.

## Review an existing design

```sh
kh review --through routing --json
```

`kh review` runs fresh checks through the stage you name, without changing the workflow state or
the check cache, so it also works on a project that has no records here. Without `--through` it
stops at the recorded stage (process for a new project). Both `kh check` and `kh review` run KiCad's
netlist export, ERC and DRC on disposable copies to protect local `.kicad_prl` preferences.

The JSON includes blockers with fixes, per-checker coverage, evidence, waivers and stage input
hashes. Exit 1 means blocked, including by missing requirements, manual confirmations or open
questions. Add `--strict` to block on unwaived warnings. For an iteration focused on findings use
`kh check`: errors exit 1, as do warnings with `--strict`. Missing required
inputs (including design intent, tools and files) also exit 1. Inapplicable checks can skip.

For a manufacturing review run `kh review --through fab` and `kh pcb fab --verify`. M1 blocks on
missing manufacturing outputs, a missing manifest, mismatched ZIP contents and missing required
assembly files. The manifest records the resolved house profile, exclusions, rating and rotation
fields; M1 compares them with the project's settings and reads both assembly CSVs. Keep intended
CLI overrides in the project configuration, so that the review sees them.

Read the [engineering review checklist](../src/kicad_harness/skill/review.md) and the
[comparison procedure](../BENCHMARK.md). Gate success alone cannot establish electrical
safety, thermal margin, signal integrity, manufacturability or equivalence to expert review.
