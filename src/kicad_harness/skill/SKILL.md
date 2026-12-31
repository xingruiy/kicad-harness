---
name: kicad-harness
description: Design or change a KiCad 11 PCB project (schematic, symbols, footprints, 3D models, placement, routing) with the kicad-harness library, CLI, design rules and stage gates (kh stage next, kh confirm, kh ask). Use when starting a new KiCad project, adding or changing parts, drawing footprints from datasheets, placing or routing a board, reviewing a design before or after routing, or making manufacturing files (Gerbers, drill, assembly BOM and placement) and checking them before ordering.
---

# KiCad projects with kicad-harness

kicad-harness is a Python library and a `kh` CLI for KiCad 11 projects, with a short
rulebook: [rules.md](rules.md) (`kh rules`). `kh check` tests most rules for you. You
confirm only the few that no checker can judge, and you ask the user whatever only they
can decide.

Run `kh doctor` first. It says which tools are missing (KiCad 11 is required) and prints
the stock symbol, footprint and 3D model folders: search those, not a guessed path. To use
another KiCad 11 than the one it shows, set `KICAD_CLI` to its `kicad-cli`.

## What can't be skipped

However you work, by hand, with `kh build` or with a program or router of your own:

1. **Make it a kicad-harness project** before the first part: `kh init` or `kh build`.
2. **Declare `[intent]`** before the board: groups with the pins their parts serve, zones,
   thermal, the nets' currents and skews. A check with nothing declared has nothing to measure:
   it is reported as not checked, which is no pass.
3. **Give the pins of your own symbols their electrical types.** With every pin passive, a clean
   ERC says nothing (S3).
4. **Read [placement.md](placement.md) before placing and [routing.md](routing.md) before
   routing**, and work through their steps.
5. **Pass each gate before the next stage's work**: `kh check`, `kh confirm` for what you really
   checked, `kh stage next`. Don't leave the gates for the end, when the board is routed.
6. **Finish or ask.** A board whose gates are open is not done. Say so, with what is missing, and
   put what only the user can decide to them with `kh ask`.

## Review a design

For a review, leave the board, answers and approvals untouched. Run `kh status --json`
then `kh review --through routing --json` on a routed board, or choose the last stage
in scope. Use `--through fab` for an order package. This works even if nothing is
recorded about the project here. Check individual entries in `check.coverage`, including
missing tools and partial checks. Read [review.md](review.md) for the engineering
review and the evidence needed to compare a result with a human review.

## Ground rules

- **Ask instead of assuming** the application, enclosure, cables, mounting or tools the
  user owns (P2).
- **Datasheet first.** Put it in `datasheets/` before using a part, and cite doc ID and
  page for values and land patterns (P1).
- **KiCad files are the source**, with one `kicad-harness.toml` for what they can't say
  (`[intent]`). Keep no generator, placement data or state file in the project, and never
  replace a board or sheet that exists (P3).
- **Stock before custom**, for symbols and footprints (S1, F1).

## Workflow

There are six stages, in order: process, schematic, footprints, placement, routing, fab.
`kh stage next` passes the current gate or lists what blocks it, with the fix for each
item. Every command takes `--json`.

```
kh status                         # stage, confirms left, open questions
kh check --through STAGE          # the automated rules of this stage and the earlier ones
kh confirm ID --how "<evidence>"  # a confirm-rule checked: what you looked at, which page
kh stage next                     # pass the gate, or see what blocks it
kh ask "<question>" [--rule ID]   # record a question and ask the user
kh answer N "<their answer>"      # their answer, in their words
kh waive ID --ref J1 --dry-run              # review every affected finding first
kh waive ID --reason "..." --ref J1         # a finding the user accepted
```

`kh stage next` reuses the last `kh check` while nothing it reads has changed, so run
the checks once per round. `kh check --stage <stage>` checks one stage; without an option
it checks all six. It reads the project's files alone, so a waived finding is still in it:
`kh review` and the gates apply the waivers.

The stage, confirmations, waivers and answers are recorded in the user's cache folder on this
machine, not in the project. A copy, a moved project or a cleared cache starts with none, and
none is ever assumed. Put a decision that has to last where the design is: `[intent]`, the
comment of an ERC or DRC exclusion, or your report.

<!-- kicad-harness:gates -->

A gate passes when, for its stage and every earlier one:
- no check error is left unwaived;
- no check was skipped for want of a tool, a design file or an `[intent]`;
- every confirm-rule is confirmed or waived;
- no question is still open.

Make the evidence specific, for example "R3 at 24 V shorted: 0.4 W, 0805 is rated 0.5 W
(SLVS044X p.4)", never just "checked". A confirmation goes stale when its stage's design
changes (not when a symbol, note or silkscreen text only moves): check it again and confirm it
again.

If a finding is wrong for this design, don't bend the design to pass it. Ask: `kh ask
--rule ID "<why it doesn't apply>"`, continue independent work. Never write an answer the user
didn't give, and never waive a finding on your own.

You don't have to reopen a stage to change its files. The current gate checks every
earlier stage again, and a confirmation goes stale when its design changes. `kh stage set
<stage>` goes back on purpose. When you are done there, `kh stage next --to <the stage
you left>` passes the gates in order to get you back, with one check run.

With `kh agent install claude --project . --hooks`, or `codex` for Codex, hooks enforce all
this:
- the status comes in at session start;
- a whole-file write over a KiCad file is denied, and so is a folder outside the layout;
- a KiCad file that no longer parses is sent back;
- when you end a turn, errors from the checks of the stages you changed send you back to
  fix them or to ask. That covers stages up to the current one, and a later stage only
  when you changed files no earlier stage covers (working ahead on the schematic counts,
  but unrouted nets don't count while you place the board);
- a design that went on past gates it never passed is sent back too, with what blocks them. A
  routed board is held to the routing gate.

In Codex they hold you to every project that your commands and patches change, also in a
scratch folder, and to a new KiCad design in the repository that is no kicad-harness project
yet. `kh` says so when it runs in a Codex session without them: tell the user.

## Start a project

- **A new design.** Settle the parts and the requirements first, then make the whole project
  with one program: `kh build DIR --script -` ([api.md](api.md), `examples/build.py`). It is
  checked at each step and published finished or not at all; the program is not kept. To draw
  it by hand, `kh init DIR --name my_board` makes an empty project for KiCad.
- **An existing KiCad project.** `kh init .` adds only `kicad-harness.toml`. Declare what the
  KiCad files don't say under `[intent]` (`kh schema project`).
- **Changes.** `kh edit DIR --script - --dry-run --json`, then `--changes FILE`: checked
  against what it was, and written whole or not at all. After a change of the schematic,
  `kh pcb sync DIR --dry-run --json` says what its board lacks. In an edit `ctx.pcb.move()` and
  `ctx.pcb.repair()` move and add parts on a routed board, locally; they never route a whole
  board. What they can't solve they refuse, and it is done in KiCad.
- **Settings `kh` refuses** (`UnsupportedSchema`, exit 2: no `schema_version`, or one it doesn't
  read). Nothing was changed. Show the user the message; don't change their settings on your own.

```
my-board/
  my_board.kicad_pro/.kicad_sch/.kicad_pcb, fp-lib-table, sym-lib-table
  library/             my_board.kicad_sym, my_board.pretty/, my_board.3dshapes/
  kicad-harness.toml   settings and [intent] ([project.tooling]: ask the user)
  datasheets/          one PDF per part
  docs/, fab/          exports from the KiCad files, when someone wants them
```

Programs for `kh build` and `kh edit` go to standard input. Write a longer one in a scratch
folder outside the project.

## The stages: what to show the user before each gate

- **Process.** The requirements as they gave them, each open choice as `kh ask`, and the
  parts with their datasheets.
- **Schematic.** The rendered sheets, the BOM, ERC exclusions with their reasons, and the
  worst-case calculations (S4).
- **Footprints.** Each comparison image after you have looked at it yourself (F1).
- **Placement.** Work through [placement.md](placement.md) step by step: inputs, frame,
  fixed parts, zones, critical ICs, the rest, sides, then heat, test and silkscreen.
  Show the zone map, the layout comparisons and a 3D view (L1).
- **Routing.** Work through [routing.md](routing.md) step by step: rules, planes,
  critical nets, power, general signals, return paths, pours and stitching, then the
  gate. Show the decisions made with the user (house, layers, copper weight, net classes
  and their currents: R0), then one report entry per step: the nets routed
  (`kh pcb nets`), the checks, each switch node's area and each rail's drop.
- **Fabrication choices.** Before exporting, ask once which files are needed (Gerbers
  and drill, assembly BOM and CPL, previews) and which house will assemble the board.
  Offer JLCPCB, generic, configured profiles and hand soldering. Honor any choices already
  given. For no preference or hand soldering use `kh pcb fab --house hand-solder`
  with JLCPCB columns and filenames based on the board or revision, without a vendor tag.
  Use `--files all`, `order` (skip previews) or `boards` (Gerbers and drill only).
  For a different house confirm its upload columns, units, side names and rotations
  before using a custom profile. Keep production exports local and out of Git.
- **Fab.** Both Gerber pictures, the parts left out and why, and the upload fields (M2).

At the end of each stage, report the `kh check` summary, what you confirmed and how, the
waivers, each warning you left and why (a warning is a "should", an error a "must"), and
the open questions. For a handoff use `kh review --through STAGE --json`. Write
the review separately from the design. A stage is done only when `kh stage next` passes.

## Tool failures

If a check cannot run, report the command, diagnostic and affected coverage. Preserve
the design. Never alter a rule or a project limit just to clear a gate.

## Problems in kicad-harness itself

When `kh`, a rule or this skill is wrong or lacks something, don't hide it with a workaround in
the board project. Tell the user, and offer to fix it for everyone with a pull request to
https://github.com/xingruiy/kicad-harness. If they agree, follow its `CONTRIBUTING.md`:

- Work in a separate clone, never in the board project or the installed package.
- Keep it **generic**: right for any KiCad 11 project, with nothing about this board in it.
- Keep **private information** out of the code, tests, pictures, branch names, commit messages
  and pull request: no design files, no project, customer or product names, no paths, raw logs
  or keys. Show the problem with a small made-up example, not a renamed copy of the design.
- The repository is public. Before you push or post anything, an issue included, show the user the
  full diff, the commit messages and the text, and wait for a clear yes.

If they'd rather not, carry on with the board and name the problem in your report.

## Reference

- [rules.md](rules.md): the rulebook (`kh rules --id F3` shows one rule)
- [api.md](api.md): the commands stage by stage, then library recipes
- [placement.md](placement.md): how to place a board, step by step, before the first
  track
- [routing.md](routing.md): how to route a placed board, step by step, the critical nets
  first
- `examples/`: `build.py` (a whole project), `intent.toml` (a `kicad-harness.toml`),
  `footprints.py`, `fp_compare.yaml`, `models.py`
- `kh schema project|placement|fp-compare|layout-compare`: JSON Schemas of kicad-harness.toml,
  of what `ctx.place()` takes and of what the two comparisons read
