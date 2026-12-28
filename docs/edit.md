# Changing an existing project

`kh edit` runs a program's `edit(ctx)` once on a copy of the project, and turns what it changed
into a change set: the items by UUID, their old and new parts, and the nets they touch.

```sh
kh edit . --script - --dry-run --json > edit.json <<'EOF'
def edit(ctx):
    ctx.set('R1', 'Value', '11k')          # on its symbol and its footprint
EOF
kh edit . --changes edit.json              # that change set, without running the program again
```

- A dry run and an edit are judged alike, against the project as it was. A new ERC, DRC or parity
  finding (by type, item and place, not by count), an open connection on a net the edit touches, a
  new rule error, a check that did not run, or anything KiCad changes besides stops it. Zones are
  filled again when copper moves. `checks.result` is `pass`, `partial` (`checks.coverage` says what
  could not be checked, or is turned off in the project) or `fail`.
- Only the text that changes is rewritten, in KiCad's own layout. The `status` says what happened: `applied` (all of it is
  in the project, KiCad read it back, and no other source file changed meanwhile), `preview`,
  `unchanged`, `needs_close`, `stale_input`, `validation_failed`, `needs_repair`, `rejected`,
  `failed` or `recovery_required`.
- A reviewed change set is checked like the first time, the connections asked for included. It is
  refused (`stale_input`) when a sheet, the board, a library of the project or its settings changed
  since, also one it does not touch.
- **Close the project in KiCad first.** An open one gives `needs_close`, with the files. Save,
  close and run it again: it starts from the saved files. `kh edit` can change the open board
  itself (`--mode live`), but only for a KiCad version whose editor was shown to undo it safely.
  None is yet; `kh doctor --json` lists it under `capabilities`.
- The files are replaced one by one, with the originals and a journal in `.kh-edit-*` beside the
  project. After a crash the next `kh edit` takes the unfinished edit back, and until then the stage
  gates and `kh review` are blocked. A file that you saved since is kept: `recovery.steps` then gives
  the commands to settle it.
- An edit adds, updates and removes items of the board and the sheets, and entries of the project's
  own libraries. Settings, layers, new library files and the sheet hierarchy are changed in KiCad.
  The program runs with your rights, so run only ones you trust.

## Parts, connections and library entries

Parts, connections and library entries have calls of their own, which leave everything else on the
sheet as it is:

```python
def edit(ctx):
    c = ctx.sch.add_symbol('Device:C', beside='U1', value='100n',
                           footprint='Capacitor_SMD:C_0402_1005Metric',
                           fields={'Rating': '16V X7R', 'Package': '0402'})   # the next free C
    ctx.sch.connect(f'{c.ref}.1', 'U1.3')              # a wire, or labels where none fits
    ctx.sch.connect(f'{c.ref}.2', net='GND')
    ctx.sch.replace_footprint('C2', 'parts:C_0603')
    ctx.library.update('parts:LDO', symbol, scope='all')   # in the library and on every sheet
```

- **What is shared changes everywhere or not at all.** A sheet used twice, a part in several units
  or a library entry that several parts use is refused with the list of every place it shows in,
  until `scope='all'` (or the exact references) says that all are meant. Each change in the change
  set lists its `instances`.
- A footprint has to have a pad for every pin, in all units, and its 3D model. A symbol has to keep
  its pins on their wires. A sheet whose copy of a symbol is not the library's is refused.
- KiCad's netlist has to show the connections that were asked for, and no others.
- On a project with a board, a part added to the schematic fails the parity check until
  `ctx.pcb.sync()` has put it on the board too.

## Bringing the board up to date: `kh pcb sync`

`kh pcb sync` brings an existing board up to date with its schematic, also inside an edit:

```sh
kh pcb sync . --dry-run --json       # what differs, and what it would leave to repair
kh pcb sync . --remove C7            # C7's symbol is gone: take its footprint off too
```

- Footprints are matched by the UUIDs of sheet and symbol, never by reference. `sync.delta` lists
  the parts added, renumbered, swapped and removed, the changed fields, and the nets: `rename`
  (copper follows), apart from `split`, `merge` and `rewired`.
- A matched footprint keeps its UUIDs, place, side, lock and texts, also when it gets another
  footprint. Footprints marked "Not in schematic" stay, and so does copper that no net change touches.
- `rejected`: two footprints for one symbol, a footprint without its symbol that `--remove` does not
  name, a new footprint without a pad for every pin, or a part that only its reference would match.
- `needs_repair`: nothing is written while a new part has no place, a net is open, or copper joins
  nets that are apart now. `sync.handoff` lists the parked parts, the pads before and after, the
  pieces of each open net and the UUIDs of the copper. Repair it in the same edit, by hand or with
  `ctx.pcb.repair()`.

## Moving and repairing: `ctx.pcb.move()` and `ctx.pcb.repair()`

`ctx.pcb.repair()` places the parts that a sync added and routes what an edit left open, and
`ctx.pcb.move()` moves a part of a routed board:

```python
def edit(ctx):
    ctx.pcb.move('J1', dx_mm=5)            # the part; its copper stays behind
    done = ctx.pcb.repair()                # brings the copper after it
    print(done.anchors, done.blockers)     # to stderr; the JSON has it all under "repair"
```

- **Only what the changed pads need.** It joins each pad to the nearest place where the old copper
  goes on, and takes off what then leads nowhere. Everything else keeps its UUID and geometry:
  locked items, other branches, pairs, power and ground nets, zone outlines. Zones are only filled
  again.
- It looks within 5 mm of the changed pads, then 10 and 20. Only then may it cut and join again
  unlocked tracks in the way, of up to 2 general signal nets. It stops after 8 attempts, each from
  the board as it is, and never routes the whole board. `[project.repair]` in `kicad-harness.toml`
  (`kh schema project`) or `ctx.pcb.repair({'max_margin_mm': 10})` sets other limits.
- A new part goes near the pins of its group in `[intent]`, or those that the edit connected it to.
  Courtyards, board edges, sides, holes, rule areas, zones and group distances are checked first, for
  moved parts too. A connector that stands over the edge can move along it, not off it.
- Both lines of a differential pair are routed side by side and their skew is compared, or neither.
- `needs_repair` with `obstacle` blockers: it found no way, names what is in the way by UUID, and
  nothing is written.
- **Its limits.** It repairs around a change and does not route boards. It won't move other parts,
  give way on power, ground or locked copper, or redraw zones. What it refuses, route in KiCad.

## Straight tracks: `kh pcb straighten`

Rule R4 holds tracks to horizontal, vertical and 45-degree lines that bend by 45 or 90 degrees, and
to as few bends as fit. `kh pcb straighten` lays the lines anew that are at an odd angle or have bends
to spare, also inside an edit (`ctx.pcb.straighten()`):

```sh
kh pcb straighten . --dry-run        # each line, its bends before and after
kh pcb straighten . --net 'I2C*'     # only these nets
```

- A line runs from one pad, via or branch to the next. It keeps its layer and width and gets no longer.
  Its ends stay where they are, but for one in a pad, which may move aside within the pad's middle.
- Vias, locked tracks, pairs, length-tuning patterns and the nets in `any_angle` of
  `[intent.routing]` stay as they are.
- A new way keeps every net class's clearance, the strictest one of a custom rule, the board's
  constraints and rule areas. It crosses no other net's pour but ground, cuts no plane next to a
  critical track (R5), and takes no critical track off its plane.
- It breaks no other rule for the sake of a bend: it comes no closer to a clock (R2), a switch node or
  a crystal than the old way did, and crosses no pad's corner that the old way didn't (R6).
- As with any edit, the zones are filled again and nothing is written if KiCad finds the board worse.
- A move can leave tracks beside it with bends that nothing asks for any more. That keeps no edit from
  being written, but the routing gate shut: straighten them in the same edit, or later.
- It can't move a via or a neighbour that is in the way: do that in KiCad.
