# kicad-harness library recipes

All coordinates are millimetres. Footprints use KiCad's footprint frame: x right, y down,
origin at the package centre. Boards use (u, v): mm from the outline's top-left corner,
v down. Rotations are KiCad's, counter-clockwise degrees.

## Stage by stage

The commands and library calls that reach each stage's goal. They are one way that
works; the gate reads the KiCad files, so another way that leaves them meeting the rules
passes too. The rules behind each line are in [rules.md](rules.md). At every stage,
`kh check --through STAGE` runs that stage's checks and those of the stages before it, as the
gate does. A new project goes through all of them inside one `kh build`; what follows holds for
its program and for a project that exists.

**Process**: datasheets into `datasheets/`, the
requirements written down as the user gave them, part numbers checked against package
and pin table, the inventory in `kicad-harness.toml` (`bom.inventory`).

**Schematic**: draw it in `kh build` with `ctx.schematic()`, change it in KiCad or in `kh edit`
with `ctx.sch` ("Changing a project" below). Both draw with
`kicad_harness.sheet` (it places stock symbols and gives back their pin positions, wires,
labels, power symbols, notes, dashed sections, sub-sheets with per-copy references, and
adds junctions on save; see "Building schematics" below).
A part with no stock symbol gets one from `kicad_harness.symbol` (`ic()`, pins in the
datasheet figure's order). Use `kicad_harness.sexpr` only for what these don't cover.
Place the parts first, then wire them. Then:
- `kh check --through schematic`: ERC and BOM rules (S3), stock symbols (S1), sheet checks (S2, S5)
- `kh sch exclude ... --type pin_to_pin --refs U3 --match VCAP --comment '...'`:
  an ERC error accepted on purpose goes into the project's ERC exclusions with its reason
- `kh sch render ... -o docs/schematics` and `kh sch bom ... -o docs/bom.md`
- `kh sch netlist|pins|pinmap ...` to inspect nets and an MCU's pins
- `kh sch fields ... --fix`: ratings, package codes and part numbers out of
  Value, ratings shown
- before rearranging a sheet, save `kh sch netlist ... > before.txt`; afterwards
  `kh sch netdiff before.txt ...` must report no change
- `kh sch notes ... --fix`: notes of more than one line become • bullet points

**Footprints**: draw them with
`kicad_harness.footprint` (below, and `examples/footprints.py`): the land pattern from
the datasheet, thermal vias at the datasheet positions with the project's drill, paste
kept off the vias. Then `kh fp compare -` with their datasheet figures on standard input, and
look at every image: pad sizes, spans, pitch, EP. Draw missing 3D models with
`kicad_harness.cad` (`kh cad run SCRIPT`, a script outside the project).

**Placement**: follow [placement.md](placement.md) step by step. On a new board `ctx.place()`
takes all of it (`kh schema placement`, `examples/build.py`): holes, edge, fiducials and
keep-outs first, then the parts the drawing places, by hand and locked (`fixed`, `lock`), then
each IC with its support parts in placement order (`groups`). On a board that exists, place in
KiCad or with `ctx.pcb.move()` and `ctx.pcb.repair()` (`kh edit`). What the board is held to goes
in `[intent]`: groups, zones, hot parts, limits. Then:
- `kh pcb layout-compare . --figures - -o docs/layout`: look at every image
- `kh check` measures the board as it is, however it was placed: each
  support part's and crystal's distance to its pin (L2), zones and noise separation (L3),
  edge, holes, spacing, rotation and large MLCCs (L4), the bottom side (L6), heat (L7),
  test points, fiducials and silkscreen (L8)
- `kh pcb render my_board.kicad_pcb -o docs/3d/iso.png`: heights and overhangs. The parts that
  KiCad's 3D viewer is set to hide (by default the DNP ones) are missing

**Before routing**: DRC shows only unrouted nets, plus R0 (routing.md step 0).
Write it as a checklist in the project and go through it with the user: the house's
limits for the chosen layer count and copper weight (trace / space, drill, annular ring)
come first, they set the via size and whether fine-pitch parts fan out. The built-in
house profiles carry them (`houses.profile('jlcpcb').board_limits(4, 1)`). On a new board
`ctx.place(stackup=..., rules=..., netclasses=...)` writes the decisions, with the constraints
raised to the house's; on one that exists set them in KiCad (Board Setup), then run
`kh pcb necks BOARD`. What each net carries (`kind`, `current_a`, `max_skew_mm`) goes in
`[intent.nets]`.

**Routing**: follow [routing.md](routing.md) step by step: the planes first, then the critical
nets (decoupling, switch nodes, crystals, pairs), then the power, then the other signals, then
stitching. On a new board `ctx.route(hook)` draws all of it ("Copper" below), and draws it anew
each time it is called in the run. The copper of a board that exists is edited, never replaced:
in KiCad, or locally with `kh edit`.
- `kh check` measures the copper as the board file holds it (`kicad_harness.pcb.routes`):
  net classes and their currents (R0), the ground plane (R1), decoupling, switch nodes,
  crystals, clocks and pairs (R2), power widths, vias and drop (R3), corners, vias and
  jumpers (R4), return paths (R5), stitching and cleanup (R6), DRC (R7) and declared
  operating limits (R8). Unrouted nets
  block `kh stage next` but don't send you back at the end of a turn while you route.
- `kh pcb nets my_board.kicad_pcb [--net 'USB*']`: each net's class, layers, length, vias
  and widths, the rows of the routing report.
- `kh pcb power . [--case NAME] [-o DIR]`: the `[[intent.load_cases]]` solved through the
  pours, tracks and vias: drop, loss, crowded places, busiest vias, the board's temperature,
  and a picture of each case ("Power" below).

**Fab**: DRC clean with zones refilled, nothing unrouted. Set
`[project.fab]` (house, part_field, assembly, exclude; sides = "top" for a single-sided
board such as aluminum, so the house gets no empty back layers). For a house other than
jlcpcb, write its profile from the house's own BOM and placement templates
("Manufacturing files" below); don't guess the columns. Don't call kicad-cli's exports
yourself:
- `kh pcb fab .` writes fab/gerbers/, `<board>-gerbers.zip`, `<board>-bom.csv`,
  `<board>-cpl.csv` and `<board>-top.png` / `-bottom.png`, drawn from the Gerbers, and
  `<board>-manifest.json` (board hash, git commit, versions, file hashes). It plots the
  zone fills as saved and stops when they are out of date: refill and save in KiCad.
  It lists the parts it left out and why. It checks everything first: while an error
  would fail the order (single-sided board with copper on the back, unannotated or
  duplicate refs, a missing or malformed part number, a part without a position or
  with a bad rotation offset) it writes nothing, lists each part to fix and exits 1.
  Fix them in the schematic and run again; `--force` only when the user asks.
- The upload: `<board>-gerbers.zip` for the PCB, and for assembly `<board>-bom.csv`
  as the BOM and `<board>-cpl.csv` as the CPL / pick-and-place / position file.
- Look at both pictures, and at `kh pcb plot fab/gerbers --layers F.Cu,F.Mask -o ...`
  where something looks wrong. You are checking the files the house gets, not the board.
- Rotations differ between KiCad and some houses: when the house's assembly preview
  shows a part turned, put the correction in the part's `Rotation Offset` field and
  run `pcb fab` again; never edit the CSV.
- `kh pcb fab . --verify` writes nothing and says whether fab/ is exactly what
  the board makes now (dates left out): use it before ordering, and to check a
  checkpoint later.

## A new project in one run (`kh build DIR --script -`)

The program on stdin defines `build(ctx)`. Write it for the one design, pipe it in, don't save
it: the KiCad files and `kicad-harness.toml` are the source afterwards. Paths given to
`ctx` are relative to the project folder.

- `ctx.settings(text)`: the TOML after `[project]`, so `[project.fab]` ... and `[intent]`. Declare
  groups, zones, `thermal.hot` and rail currents (`[]` for none): undeclared ones stop the build.
- `ctx.symbols(lib, *symbols, folder='library')` writes `ic()` symbols, placed as `lib:NAME`.
  `lib = ctx.footprints(name, folder='library')` gives a library with `footprint()`,
  `connector()`, `wire_pads()` and `copy_stock(fpid, model)` as in the next section, without
  `out` and `generator`; `lib.model(file)` copies a 3D model in and returns its `model=` path.
- `ctx.add(source, dest)` copies the user's files in. `ctx.inputs` is the target folder when it
  exists. Never move or edit what is there.
- `ctx.schematic(title)` returns a `Schematic` (below). `ctx.connect()` saves it, runs the S and F
  checks and returns (nets, parts) as `schematic.export()` does.
- `ctx.exclude_erc('pin_to_pin', ['U3'], 'both VCAP pins share one net', match='VCAP')`, before
  `ctx.connect()`: an ERC violation accepted on purpose, with its reason (S3).
- `ctx.place(hook=None, **data)`: "Placement data" below, as arguments. Heat, noise and net
  currents go in `[intent]`. `hook(ctx)` adds graphics and rule areas, no copper.
- `ctx.route(hook)` runs the L checks, then calls `hook(c)` with the route hook's context
  ("Copper" below). Call it again to draw all copper anew.
- `print()` goes to stderr. A failed step raises `BuildFailed`; with `--json` its `stage` and
  `problems` say what to change. Fix the program and run it again: nothing was published.

To change the project later, use `kh edit` (next section) or KiCad. `kh build` refuses a folder
that holds a design.

## Changing a project (`kh edit DIR --script -`)

For native projects. The program on stdin defines `edit(ctx)`; it runs once, on a copy.
Run it with `--dry-run --json` first, look at `changes`, `checks` and `blockers`, then make exactly
that with `kh edit DIR --changes FILE`.

- `ctx.set('R1', 'Value', '11k')`: a field of a part, on its symbols and its footprint. A value set
  on one of them alone fails the parity check.
- `ctx.footprint('R1')`, `ctx.symbols('R1')`, `ctx.item(uuid)`, `ctx.items('segment')` give items
  with `.uuid`, `.name`, `.field(name)`, `.set(name, value)` and `.node`, the item's tree
  (`kicad_harness.sexpr`), to change directly: `find(item.node, 'width')[1] = 0.3`.
- `item.move(x, y)` (a footprint, page mm), `ctx.remove(item)`, `ctx.add(ctx.board, S('via', ...))`.
- `ctx.board` and `ctx.sheets` are the files, `ctx.path(file)` the staged one.

Parts and connections (`ctx.sch`). A part is `'U1'`, or one instance by its path (`Instance.id`); a
pin is `'U1.3'` or `'U1.VIN'`:
- `c = ctx.sch.add_symbol('Device:C', beside='U1', value='100n', footprint=..., fields={'Rating':
  ..., 'Package': ...})`: at a free spot, or `at=(x, y)`; `c.ref` is the lowest free reference.
  `ref='U2', unit=2` draws the next unit of a part.
- `ctx.sch.connect('C1.1', 'U1.3')` draws a wire, or labels where none fits (`net='NAME'` names a net
  that has no name). `connect('C1.2', net='GND')` joins a rail or label that is there. It refuses
  to short two named nets.
- `ctx.sch.replace_footprint('C1', 'lib:NAME')`, `ctx.sch.set_fields('C1', {'MPN': ...})` (new fields
  too; with a board use `ctx.set`).
- `ctx.sch.sheet('/Ch1/')`: that sheet (`Sheet`, below) to draw on. Don't call `clear()` on it, and
  save nothing. A script that opens a sheet with `Schematic.open()` and saves it can't use `ctx` for
  that sheet too.

Libraries (`ctx.library`), only those that the project's own lib tables name inside the project:
- `ctx.library.impact('parts:CAP')` (`kind='footprint'`) lists where an entry is used.
- `ctx.library.update('parts:CAP', definition)` replaces a symbol (`ic()`, or a `(symbol ...)` text)
  with the sheets' copies of it, or a footprint (a .kicad_mod's text) in its file. It also adds a
  symbol to a library file; a new footprint or library file is made in KiCad.

These calls return `.changed` (document, uuid) and `.affected` (every instance). `Shared` lists all
places where a change would show: tell the user what they are before you pass `scope='all'` or the
list of references.

The board after a change of the schematic (`ctx.pcb`, or `kh pcb sync DIR --dry-run --json`):
- `done = ctx.pcb.sync()` puts new parts on the board, parked below it, and gives the others their
  references, fields, footprints and nets by the identity of their symbols. Call it after the
  changes to the schematic. `ctx.pcb.delta()` only says what differs.
- `ctx.pcb.sync(remove=['C7'])` (`--remove C7`) takes off a footprint whose symbol is gone. Ask the
  user before you name one.
- `done.handoff` has what is left: `place` (parked parts), `open` (nets in pieces), `shorts` and
  `loose` (UUIDs of copper to take off or reroute), `pads` (before and after). Repair it in the same
  edit, with `ctx.pcb.repair()` or by hand: `ctx.footprint('C3').move(x, y)`,
  `ctx.add(ctx.board, S('segment', ...))`, `ctx.remove(ctx.item(uuid))`. Until then the status is
  `needs_repair`.

Moving parts of a routed board, and automatic repair (native projects; never a whole board):
- `ctx.pcb.move('J1', dx_mm=5, dy_mm=0)`: page mm, down is positive. It moves the part alone and
  returns its pads before and now. Follow it with `ctx.pcb.repair()`.
- `done = ctx.pcb.repair()` places parked parts and routes every changed pad, in one call for all of
  them. `done.done`; `edited` (UUIDs), `anchors` (where it joined), `nets`, `neighbors` (other nets
  laid anew in part), `extent`, `attempts`, `skew`. Look at them in the dry run and tell the user
  about any neighbour.
- Not `done`: it has changed nothing, and `blockers` names the objects. Tell the user; don't unlock,
  delete or reroute them unasked. Another place for the part, or `ctx.footprint('C3').move(x, y)`
  before `repair()`, is often the better way out than wider limits.
- Limits: `[project.repair]` in kicad-harness.toml, or a dict over them, e.g.
  `ctx.pcb.repair({'max_margin_mm': 10, 'max_neighbor_nets': 0})`. `grid_mm = 0.05` for fine pitch.
- Place a new part well by naming it in `[[intent.groups]]` with `near` before the edit; else it goes
  by the pins that `ctx.sch.connect()` joined it to.
- `ctx.pcb.straighten()`, or `kh pcb straighten DIR [--net 'I2C*'] --dry-run`, lays each line of tracks
  that is at an odd angle or has bends to spare the straighter way that fits (R4): between the same
  pads, vias and branches, on its layer, as wide as before. It moves no via and no locked track. A
  line that R4 still names has no such way: move what is in its way. Call it last in an edit that
  moved something: bends that the move made needless keep the routing gate shut, not the edit out.

What to do about a `status` that is not `applied`:
- `needs_close`: ask the user to save and close the files in `blockers[].paths`, then run the program
  again. Never close KiCad or delete a lock file for them.
- `stale_input`: the project changed. Run the program again; an old change set is refused.
- `validation_failed`: change the edit so that `blockers` goes away. Don't split it to get past it.
- `needs_repair`: nothing was written. Place and route what the handoff lists in the same edit
  (`ctx.pcb.repair()`). A blocker of kind `obstacle` has in `item` what kept a repair from it.
- `rejected`: for a sync, each blocker is a match or a removal to decide, with its `fix`; don't
  decide for the user. A blocker of kind `shared` lists in `impact` where the change would show. A
  replacement that does not fit says which pin or pad. Else the change is not one an edit makes (a
  file's settings, layers, the hierarchy): do it in KiCad.
- `recovery_required`: show the user `recovery.steps`. Don't run them unasked. An edit that a crash
  cut short is also behind a `recovery` blocker of a stage gate, and a `needs_close` with
  `recovery.journal`: never delete or repair `.kh-edit-*` by hand.

`checks.result` `partial` is no pass: say what `checks.coverage.missing` lists. Pass on
`recovery.notes` too: an earlier edit taken back, or a project opened while it was written.

## Footprints (`kicad_harness.footprint`)

```python
from kicad_harness.footprint import (Pad, dual_pins, quad_pins, side_pads, exposed_pad, mirror4,
                                via_grid, footprint, connector, wire_pad_size, line, rect)

OUT = 'library/my_board.pretty'
KW = dict(out=OUT, generator='my_board_footprints',
          project_models='${KIPRJMOD}/library/my_board.3dshapes')

# QFN-24 4x4, 0.5 pitch: (pins per side, pitch, centre-to-centre span, pad length, width)
pads = quad_pins(6, 0.5, 3.825, 0.58, 0.24)
# EP number 25, 2.7 sq, vias at the datasheet's positions, paste windows per quadrant
pads += exposed_pad('25', 2.7, 2.7, [(0, 0), (1.1, 0), (-1.1, 0), (0, 1.1), (0, -1.1)],
                    mirror4([(0.25, 0.25, 1.288, 1.288)]))
info = footprint('Vendor_PKG_QFN-24-1EP_4x4mm_P0.5mm_EP2.7x2.7mm_ThermalVias',
                 'Vendor PKG QFN-24 ... (DocID p.53 example board layout)', 'QFN-24 PKG',
                 4, 4, pads, model='Package_DFN_QFN.3dshapes/....step',
                 opening=(2.7, 2.7), **KW)
print(info)     # path, pads, vias, paste_coverage
```

- `footprint()` checks the pads first (numbers, gaps, paste windows off the drills) and
  raises `FootprintError` listing every problem. Then it draws KLC silk, a pin-1 arrow,
  F.Fab with a chamfer, and the courtyard.
- `model`: a path under the stock 3D directory, `'project'` for
  `<project_models>/<name>.step`, or an absolute or `${VAR}` path.
- Exposed pads: `exposed_pad(num, w, h, vias, paste, mask=(w, h), copper=(w, h))` covers a
  solder-mask-defined opening smaller than the copper (PowerPAD). `via_drill` /
  `via_pad` default to 0.3 / 0.5. Use the project's `kicad-harness.toml` [project.fab] values.
- Connectors and pad fields: `connector(name, descr, tags, pads, items, crt_pts, min_gap_mm,
  ...)` with your own `items` (`line`, `rect`, `poly`, `circle`, `user_text`) and a
  courtyard polygon.
- Wire pads, ready-made: `wire_pads(3, 16, mount='surface', double_sided=True, out=OUT,
  generator=...)` writes `WirePads_1x03_SMD_DoubleSided_P3.00mm_16AWG` (pads sized for
  the gauge, stitching vias, pitch from the insulated wire's outer diameter `WIRE_OD[awg]`
  or `insulation=`, pad 1 marked); `mount='hole'` gives plated holes.  `wire_pads(1, 30,
  mount='surface', out=OUT, generator=...)` is one pad, `WirePad_1x01_SMD_30AWG`, a part
  of its own (no silk).  Surface pads take the project's size with
  `smd=project.load('.').config.fab.wire_smd`: `[project.fab] wire_smd = {margin, lap, end,
  min_len}` in kicad-harness.toml, which F3 checks too (default 26 AWG 1.0 x 2.2).  By hand:
  `drill, pad = wire_pad_size(26)` gives 0.7 / 1.2. Use
  `Pad(str(n), x, y, pad, pad, kind='tht', drill=drill)` (round; `radius=` makes it a
  roundrect, which the gap check measures as a box) and name the footprint
  `WirePads_...`, with the gauge when pads differ from `wire_awg` (`WirePads_..._12AWG`).
  For surface pads (`wire_mount = "surface"`: aluminum boards, or by choice),
  `w, l = wire_smd_pad_size(26)` gives 1.0 x 2.2: use `Pad(str(n), x, y, w, l)`. For a
  pad on both sides, add `Pad(str(n), x, y, w, l, layers=('B.Cu', 'B.Mask'))` and
  stitching vias `Pad(str(n), vx, vy, 0.5, 0.5, kind='via', drill=0.3)` inside it: pads
  of one number may overlap. Gauges go from 10 to 30 AWG.
- A stock footprint whose 3D model KiCad doesn't ship (or with the vendor's model):
  `copy_stock('Package_SO:TI_SO-PowerPAD-8_ThermalVias', OUT, '${KIPRJMOD}/library/
  my_board.3dshapes/X.step', note='why')` copies it into the project library, model
  replaced; a stock model of the same body drawn the other way round stands in with
  `rotate=90` (degrees about z).  Compare it with the datasheet like your own (F1): stock
  land patterns differ.  `kh fp inspect Package_SO:SOIC-8_3.9x4.9mm_P1.27mm` lists a stock
  footprint's pads.
- Slots and oval holes: `Pad('S1', x, y, 0.9, 1.5, kind='tht', drill=(0.5, 1.1))` (a
  plated slot in an oval pad), `Pad('', x, y, 0, 0, kind='npth', drill=(0.95, 0.65))`
  (an oval locating hole).  Chamfered corners, as a datasheet draws the corner pads of a
  fine-pitch QFN: `Pad('1', x, y, 0.5, 0.2, chamfer=(0.5, 'top_right'))` (corners from
  `top_left`, `top_right`, `bottom_left`, `bottom_right`; the cut is ratio x the shorter
  side); the pad checks measure the cut outline.
- Read a footprint back: `read_footprint(path)` gives `.pads` (num, x, y, w, h, drill,
  layers, heatsink, `.signal`), `.graphics` and `.models`.

## Placement data (`ctx.place()` of `kh build`)

For a board that is being made; it is gone with the run. `kh schema placement` has every field,
`examples/build.py` a whole program. Paths start at the new project's folder.

```python
ctx.place(
    layers=4, outline={'size': [50, 30], 'corner': 1.0,        # or {'dxf': 'docs/outline.dxf'}
                       'holes': [{'at': [3, 3], 'd': 3.2}]},   # 'keep': the screw's washer
    edge=1.0, gap=0.25, ic_gap=0.5,        # mm: to the board edge, between courtyards, round an IC
    fixed={'U1': {'at': [20, 15], 'rot': 0},                   # by hand: ICs, connectors, big parts
           'J1': {'at': [2.5, 15], 'rot': 90, 'overhang': True, 'lock': True}},   # the drawing's
    via_ics=['U1'],                        # thermal vias: nothing on the far side under them
    groups=[{'name': 'U1 buck', 'ic': 'U1',                    # the placer's, in this order
             'members': ['U1', 'C1', {'ref': 'C2', 'near': ['U1.3']}, 'R1', 'R2', 'L1']}],
    zones=[{'name': 'buck', 'kind': 'switching', 'rects': [[12, 0, 30, 30]],
            'groups': ['U1 buck']}],                           # keeps its members inside
    reserved=[{'label': 'USB plug', 'side': 'top', 'rects': [[40, 10, 50, 20]]}],
    fiducials=[{'at': [2, 2]}, {'at': [48, 2]}, {'at': [2, 28]}],     # FID1 ..; 'side': 'bot'
    drawings=[{'kind': 'text', 'at': [5, 28], 'text': 'my_board rev A', 'layer': 'F.SilkS'}],
    stackup={'copper': [1], 'thickness': 1.6}, rules={},       # "Board setup" below
    netclasses=[{'name': 'Default', 'clearance': 0.2, 'track_width': 0.25},
                {'name': 'Power', 'clearance': 0.3, 'track_width': 1.0,
                 'nets': ['/+12V', '/+5V']},
                {'name': 'Pair90', 'clearance': 0.15, 'track_width': 0.2, 'nets': ['/USB/D_*'],
                 'diff_pair_width': 0.15, 'diff_pair_gap': 0.18, 'max_skew': 0.15}],
    drc_exclusions=[{'type': 'pth_inside_courtyard', 'refs': ['U1', 'L1'],     # accepted (M1)
                     'comment': 'thermal vias under L1 body'}])
```

What the checks have to know later is refused here, because it would be lost with the run:
`max_distance`, `separation`, `hot`, `heat_sensitive`, `noise_sensitive`, `routing` and a net
class's `kind` and `current` belong in `[intent]`, given with `ctx.settings()`. Declare the
groups and zones there as well, and what differs from the defaults (`edge_mm`, `gap_mm`,
`overhang`).

The placer puts each non-fixed member, in list order, where its pads sit closest to the
group's earlier parts on the same nets. Ground nets pull only toward the IC. With
`near` it goes next to that pin instead. If it reports `no free spot`, move a fixed
part, add `near`, or raise `placer={'reach': 16}`. Each placed part's silkscreen reference then
goes beside its courtyard, clear of the other parts and references; the log names any part
with no free spot for it (move that reference in KiCad).

With `zones`, a member is placed only inside its zone, and the placer keeps `gap`
between courtyards (`ic_gap` around an IC) and each hole's `keep` (the screw's washer,
ISO 7089, when not given). Each fixed part's courtyard keeps `edge` from the board edge
unless it has `overhang`. A keep-out in its footprint (a rule area) stays clear of other parts
on the sides whose copper it is on, and of pins that come through from the other side. Parts
with `lock` are locked in KiCad. `fiducials` become board-only footprints FID1, FID2 ...
(`fiducial_footprint`, default `Fiducial:Fiducial_1mm_Mask2mm`).

The checks take a zone's region from the board's rule area of the same name. Draw it in the
hook, `ctx.draw.rule_area(pts, 'buck', 'F.Cu', footprints=False)`, or later in KiCad.

## What `kh check` measures on the board

It reads the board and `[intent]` (`examples/intent.toml`), however the board was made:
- L2: each group member's closest pad to what it serves (its `near` pins, else the group's
  other parts on the same nets), copper to copper, warned beyond `max_distance_mm` (a member's
  own, else `intent.placement`'s, 2 mm). A capacitor from a rail to ground that no group names
  is measured to the nearest IC supply pin on its rail (up to 1 µF 2 mm, larger ones 10 mm;
  one beside the inductor, diode or connector that feeds the rail is fine). Each crystal or oscillator (ref Y,
  or a Crystal / Oscillator footprint) is measured to the IC pins on its non-rail nets:
  an error beyond 5 mm (its member's `max_distance_mm`) or on the other side.
- L3: parts in no zone or outside their zone's rule area. Switch-node parts (a pad on a net
  named SW, SW_*, *_SW, LX*, PHASE*, PH_*: not SW1 or PH0, which name buttons and port pins)
  and switching zones against crystals, analog and rf zones and `intent.noise.sensitive`,
  courtyard to courtyard, warned under `separation_mm` (10); parts of one group are exempt.
- L4: errors for a courtyard nearer the edge than `edge_mm` (connectors and `overhang`
  exempt) and inside a hole's keep-out (`hole_keep_mm`, else its screw's washer; holes:
  Edge.Cuts circles up to 10 mm and MountingHole footprints). Warnings for courtyards closer
  than `gap_mm` / `ic_gap_mm`, a rotation off 90-degree steps (unless listed in `rotated`), and
  a 1206 or larger MLCC within 5 mm of a hole or connector.
- L6: an error for a part that never goes on the bottom (through-hole, BGA, electrolytic,
  transformer, battery, large inductor). Connectors, switches, LEDs and displays may go on either
  side. Warnings for large passives and ICs there, and for any bottom side at all, with how full the top
  is. Not for parts named in `bottom` of `[intent.placement]` (the user agreed), nor for those the
  house doesn't place (`fab.assembly = false`, `fab.exclude`).
- L7: `intent.thermal.hot` parts against crystals, electrolytics, batteries and
  `intent.thermal.sensitive`, under `separation_mm`.
- L8: rails (power symbols' nets) without a test point; test points on both sides, under
  1.27 mm apart, or under 1 mm across. Fewer than 3 fiducials, or fiducials in a line, on
  a side with parts (`fab.assembly`). DRC's silkscreen findings; references hidden or
  under 0.8 / 0.15 mm; no silk text with a revision ("rev A", "v1.2", `${REVISION}`).

## Comparing with the datasheet (`kh fp compare -`, `kh pcb layout-compare`)

Both read YAML from standard input (`-`) or a file outside the project, and keep only the
images. `kh schema fp-compare` and `kh schema layout-compare` have every field.

```sh
kh fp compare - <<'YAML'                      # in the project folder: paths start there
library: library/my_board.pretty
board: my_board.kicad_pcb                     # optional: who uses it, stale copies
output: docs/footprints
footprints:
  - name: Vendor_PKG_QFN-24-1EP_...
    title: PKG QFN-24 (part)
    source: Vendor DocID
    ti: {pdf: datasheets/....pdf, page: 53, package: RGE0024H, doc: DocID}  # TI auto-crop
  - name: L_Vendor_Part
    title: power inductor
    source: Vendor datasheet
    rows: [{kind: board, pdf: datasheets/....pdf, page: 1, box: [222, 436, 381, 527],
            caption: 'p.1 recommended layout (mm)'}]   # box in points, or frac: page fractions
YAML

kh pcb layout-compare . --figures - -o docs/layout <<'YAML'    # pdf: from the project folder
figures:
  U1 buck:                                    # the name of a group in [[intent.groups]]
    {pdf: datasheets/....pdf, page: 25, crop: [0.08, 0.09, 0.82, 0.52],
     caption: 'DocID Figure 9-10'}            # seen_from: top: a bottom side 'viewed from top'
YAML
```

## Board setup (rule R0)

A new board gets it from `ctx.place()`:

```python
stackup={'copper': [1], 'thickness': 1.6}         # oz per layer, F.Cu first (one value: all)
rules={'min_track_width': 0.127, 'min_through_hole_diameter': 0.2,
       'min_via_annular_width': 0.1}              # only where the design wants more than
                                                  # the house's minimum
netclasses=[...]
```

A board that exists has it already: change it in KiCad (File > Board Setup). `kh edit` doesn't
change settings.

Without `dielectrics` the stack-up's dielectrics are placeholders that share what the
copper leaves.  When pairs are sized for impedance, order a stack-up from the house's
table and give it, F.Cu side first, one entry per gap (a list for a gap of several plies,
written as KiCad sublayers); the board is then as thick as copper and dielectrics:

```python
stackup={'copper': [1, 0.5, 0.5, 1], 'dielectrics': [
    {'kind': 'prepreg', 'material': '7628', 'thickness': 0.2104, 'epsilon_r': 4.4},
    {'kind': 'core', 'material': 'Core', 'thickness': 1.065, 'epsilon_r': 4.6},
    {'kind': 'prepreg', 'material': '7628', 'thickness': 0.2104, 'epsilon_r': 4.4}]}
```

The board house (kicad-harness.toml `fab.house`, default `jlcpcb`) sets the floor: its
`limits` give its minimums as KiCad constraints by copper layers and heaviest copper
weight (the `stackup`'s, else 1 oz).  `ctx.place()` raises any board constraint below them,
keeps the stricter ones, and refuses `rules` below them or a copper weight the house doesn't
make on that many layers; `kh check` (R0) reports a board whose constraints fall below them.

```python
from kicad_harness import houses
houses.profile('jlcpcb').board_limits(4, 1)   # {'min_track_width': 0.09, 'min_clearance': 0.09,
                                              #  'min_via_diameter': 0.25, ...}
```

Only the loosest true minimum goes into `limits` (DRC must pass anything the house
makes); the house's preferred values, PTH annular rings (KiCad has one annular-width
constraint for vias and pads), silkscreen and thin-board microvias are not in them.  A
project's own profile (`[project.fab.houses.<name>]`) takes `limits` rows the same way:
`{layers: [min, max], copper: oz, rules: {constraint: mm}}`, `copper` left out for rows
that hold for every weight.

Everything is checked before the build writes it: the stack-up against the board's copper
layers, and every net class against the constraints. A track width, clearance, via diameter or
drill below them, or a via whose annular ring is, fails DRC on every track of the class.
`kh check --stage routing` reports the same for a project file changed in KiCad.

A class holds on every pad of its nets, and a fine-pitch IC pin or a small passive's pad
can be narrower than the class's track, or closer to its part's other pads than the class
clearance: KiCad's router then starts too wide to leave the pad, and DRC reports the
part's own pads.  So the build also writes neck-downs
into `<project>.kicad_dru`: for each such net and part, a rule that inside the part's
courtyard starts the net's tracks at the pad's width (`opt`, with the board minimum as
`min`) and lets its copper keep the part's own pad gap (`clearance`), never below the
board constraints.  Parts with the same neck share a rule; the rest of the net keeps its
class.  They sit in a marked block right after `(version 1)`;
your own rules go after it and win where both match (scope a whole-net minimum width
with `!A.intersectsCourtyard('U4')` to keep a neck).  A part with no courtyard gets
none (the log says so).  `kh check --stage routing` (R0) warns when the block is not
what the board's pads now need: then `kh pcb necks my_board.kicad_pcb` (`--dry-run`) writes
that block anew, from the net classes and constraints of the project file. Run it after
changing classes in KiCad; the board and project file stay.

```python
from kicad_harness.pcb import setup
found, notes = setup.necks('my_board.kicad_pcb', 'my_board.kicad_pro')
[n.title() for n in found]       # ['neck GND at U3: track 0.3 mm', 'neck VM at U4: ...']
```

Differential pairs (rule R2) get a class of their own: `diff_pair_width` and
`diff_pair_gap` (together, from the house's impedance calculator for the stack-up and
layer), `diff_pair_via_gap` (via to via, default the gap) and `max_skew` (mm).  The first
three go to the project file, where KiCad's interactive router uses them too, and are
checked against `min_track_width` / `min_clearance`; `max_skew` is for `Router.pair` in the
same run, and `kh check` reads `max_skew_mm` in `[intent.nets]`.  Keep the class `clearance`
at or below the gap: KiCad's DRC checks the two lines of a pair against each other with it.

What a net carries is said in `[intent.nets."<net or pattern>"]`, not in its class. `kind`
(power, switching, clock, high_speed, pair, analog, high_voltage, general) gives switch nodes,
fast and analog nets their checks (R2, R5) even
when their names don't tell; without it the names do (SW, LX, CLK, pairs' suffixes, the
power symbols' rails).  `current_a` (the most the net carries) sizes its class: R0 errors on
a class `track_width` below IPC-2221 for it on outer copper, R3 on each
track below it on its layer, and on a via cluster that the whole current passes with too
few vias, and R3 reports each rail's drop.  A thin track passes where a pour or wide tracks
feed the same parts without it.  One that alone feeds a part drawing little of the rail's
current is sized for that part once `[intent.loads]` says so (`U11 = 0.05`, in A, from its
datasheet); a part left out counts as drawing all of it.

`branch_a` beside it is for a net whose current runs in pours, such as a battery rail or a motor
phase that also feeds a sense pin: the most any *track* of the net carries. Once the pour is filled,
the class width and the tracks are held to `branch_a`, and the pour is solved for the load cases.

A load case is a set of currents that flow at once. Give the full load, a burst, and the uneven ones:
one channel alone, a stalled motor, the output farthest from the input. The vias at one bridge that
look plenty for a quarter of the load may take all of it.

```toml
[[intent.load_cases]]
name = "one motor stalled"
watts = {R1 = 0.2, "Q10[13]" = 1.2}      # what parts dissipate; the copper's loss is added
paths = [
    {net = "VBAT", amps = 25, from = ["R1"], to = ["Q101"]},     # a part: its pads on the net
    {net = "GND", amps = 25, from = ["Q103.12"], to = ["J3"]},   # or one pad, or a pattern
]

[intent.thermal]
air_c = 35
cooling_w_m2k = 40                       # each side: some 10 in still air, 30 to 60 in a stream
max_board_c = 90
```

For a mandatory DC or thermal calculation, add a `[[intent.requirements]]` table with a unique `id`,
the `source` and `revision` of its limit, the load case name in `case`, and a `kind`.
R8 checks it at routing. Use `kh schema project` for the types.

- `thermal` uses `thermal.max_board_c` and needs a steady case with cooling.
- `rail_drop` needs the path's `net`, a positive `nominal_v` and an explicit
  `routing.rail_drop_fraction`.
- `load_voltage` needs `supply` and `return_net` matching two opposite paths between
  the same source and load at the same current. Give voltage bounds [min, max] for
  `source_v`, `load_v` and `other_drop_v` (all losses outside the copper), and a
  fractional `copper_tolerance`. Unknown losses or uncertainty leave the gate open.

Use `[[intent.corners]]` to vary an R8 case. Give each corner a distinct `name` and
the base `case`. Optional `load_factor` scales path currents, `watts_factor` scales
component losses, and `air_c` and `cooling_w_m2k` override the thermal assumptions.
R8 enforces the worst margin. The model remains steady state.

Other `[[intent.requirements]]` share the same ID and source fields.
F4 checks `package`, `rail_budget` and `microstrip` before placement. L9 checks
a dedicated `probe` against nominal board geometry. M3 checks `assembly` against
both population lists. Use `validation` for an external criterion with no design gate.
Give each `[[intent.tests]]` a unique ID, requirement ID, method and procedure.
Specify the unit and expected range for measurements. Include model and tool versions
and settings for simulation. Keep reports outside the project.

- `kh trials PROJECT --candidates FILE --json` compares a JSON array of named candidates
  with `moves` (reference `ref`, `dx_mm`, `dy_mm`) and optional local `repair` settings.
  It runs on saved copies. Inspect blockers before proposing an edit.
- `kh test-plan PROJECT --json` lists test identities, expected results and open risks.
- `kh validate PROJECT --results FILE [--previous REPORT] --json` compares a JSON array
  of results with this design. Each record copies a test's `input` and adds an `evidence`
  reference and `value`, review `outcome` and `note`, or `missing_tool` reason.
  Require a fresh result after any change. Keep hardware evidence distinct from approvals.

R3 solves each net as a network of resistors on a 0.2 mm grid, copper at 60 C. It is an error when
no copper joins the two ends or the board gets warmer than `max_board_c`, and a warning when a via
carries more than `via_current_a` or the drop is above `rail_drop_fraction`. `steady = false` leaves
the temperature out, for a burst. The parts of a side share the current alike. The temperature is
as good as `cooling_w_m2k`, which is a guess until it is measured, and a part's own rise over the
board comes on top. Ringing, ripple current and skin effect are not in it: work those out yourself.
`watts = {C5 = 0}` reports the temperature under a part that dissipates nothing but minds the heat.

```python
from kicad_harness.pcb.power import NetGrid
from kicad_harness.pcb.routes import Copper
grid = NetGrid(Copper.read('my_board.kicad_pcb'), 'VBAT', oz=[2, 1, 1, 2])
flow = grid.solve(60, sources=['R1'], sinks=['Q1', 'Q2'])
flow.drop, flow.loss, flow.vias[0].amps, flow.peak['F.Cu']
```

```python
from kicad_harness.pcb import current
current.track_width(2.0)                  # 0.78 mm: 2 A, 1 oz outer, 10 C rise (IPC-2221)
current.track_width(2.0, oz=0.5, inner=True)
current.vias_for(2.5, drill=0.3)          # 3 side by side
current.rail_voltage('/power/+3V3')       # 3.3 (None for VIN, VBUS)
```

`[intent.routing]` holds the numbers the routing checks measure against (R2 - R6),
the rulebook's defaults unless a datasheet, the house or a standard asks for others:
`decoupling_track_mm` (1), `ground_via_mm` (1), `signal_vias` (2), `jumper_mm` (10),
`return_via_mm` (1), `plane_neck_mm` (2), `stitch_mm` (10), `stitch_edge_mm` (5),
`rail_drop_fraction` (0.02), `temp_rise_c` (10), `via_current_a` (1 per 0.3 mm via).
`any_angle` (none) names the nets, by pattern, that the user lets run at any angle (R4).

## Copper (`ctx.route(hook)` of `kh build`)

The hook draws all copper of a new board. A board that exists keeps its copper: change it in
KiCad or with `kh edit` ("Moving parts of a routed board" above).

```python
from shapely.geometry import box

def route(ctx):                    # ctx.draw, ctx.board, ctx.log, ctx.router(), ctx.keepout()
    d = ctx.draw
    d.zone(outline_pts, 'GND', ['In1.Cu', 'In4.Cu'])      # solid pad joins by default
    d.zone(sw_pts, '/Buck/SW', 'B.Cu', priority=3)          # higher priority wins overlaps
    d.track(['Q1.4', (31.0, 19.25)], '/Buck/HO', 0.3, 'F.Cu')   # pads or (u, v)
    d.via((31.0, 19.25), '/Buck/HO', 0.5, 0.2)
    ctx.keepout(circle_pts, ['In2.Cu'], 'kelvin via')    # no zone fill there (a rule area)

    r = ctx.router(pitch=0.05, clearance=0.15, width=0.2, via=(0.5, 0.2),
                   extra={'+BATT': 0.1})        # more room round a net than its class asks
    r.reserve('GND', ['In1.Cu', 'In4.Cu'], outline_pts)  # planes: tracks keep out, vias pass
    r.via_field(box(40, 2, 42, 6), '+BATT', pitch=0.9)   # vias wherever one fits
    r.vias([(41.65, 2.6), (41.65, 3.5)], '+BATT')
    r.fanout('GND', 'C3.2')                              # a via beside the pad
    r.connect('/Gate/GH', 'R5.2', 'Q1.4', layers=['F.Cu', 'In3.Cu'],
              to_copper='only', goal_layers=['In3.Cu'])  # end on the hand-drawn stub's via
    r.net('INHA')                                        # every pad of the net, as a tree

    rp = ctx.router(pitch=0.05, clearance=0.15, width=0.15, via=(0.45, 0.2))
    res = rp.pair('/USB/D_P', '/USB/D_N', ('J1.A6', 'J1.A7'), ('U4.12', 'U4.11'),
                  layers=['F.Cu', 'B.Cu'])         # (P pad, N pad) at each end
    # width / gap / via_gap / max_skew from the net class; res.skew, res.bumps
```

The hooks of `ctx.place()` and `ctx.route()` receive a `kicad_harness.pcb.hooks.HookContext`.
`ctx.board.positions()['U1']` gives (u, v, degrees, side) and `ctx.draw.pad('U1.1')`
(u, v) in board mm. The placement hook also has placement tuples in `ctx.parts` and
keepouts in `ctx.placer.keepout`. Drawing commands and `ctx.keepout()` return None,
`ctx.draw.fill()` a zone count, the router's via and stitching helpers counts, `r.pair()` a
PairResult. The build saves the board.

The router (`ctx.router()`) is a grid maze router: it finds paths around the
copper already on the board (pads, tracks, vias, filled zones, holes) and outside the rule
areas that allow no tracks or vias (the board's and the footprints'), on the layers and
at the costs given, and draws ordinary tracks and vias; `NoRoute` when there is none.
Lay the high-current copper by hand first, then route small signals net by net, the
hardest first.  One Router per track width; each reads the board when made, and before
each call takes in the tracks and vias drawn since on the same Drawer (by hand, or by
another router: `r.sync()`), so several routers can take turns.  `ctx.router()` keeps
each net class's clearance: the copper of a net whose class (`netclasses` of `ctx.place()`)
asks more than the router's
`clearance` is grown by the difference, so a via drawn at 0.15 mm keeps 0.3 mm from a
clock pad; give the router the clearance of the class it draws.  After the hook the build
fills the zones and saves the board.  `d.pad('Q1.4')` gives a pad's (u, v).
Copper that touches a pad of another net fails the build, with each track or via named:
KiCad would give it the pad's net on opening the board, and DRC would not report the short.

`to_copper='only'` joins the pad (and the copper still on it) to the rest of the net's
copper, wherever that is closest; `trim()` takes away dead ends that a join left.

`r.pair(p, n, a, b)` routes a differential pair (rule R2) as one: it searches a
centreline in a corridor as wide as both lines plus the clearance, and draws the two lines
either side of it at the class's gap.  Both lines leave each end square to the line
through their two pads (`exits=((du, dv), (du, dv))` to choose), `escape` mm straight
out, converging at 45 degrees from the pads.  A corner turns 90 degrees at most.  A
layer change is two vias side by side, square to the way the pair goes, with the pair
running straight before and after them, never at a goal.  Each line, breakout and via is
then checked exactly against the other copper, and the run fails with `NoRoute` rather
than draw a line too close.  When the skew is above `max_skew` the shorter line gets
45-degree bumps on its longest straights, bent away from its partner.  If they don't all
fit, the log says how much skew is left and `kh check` warns.  P and N mirrored between
the two ends would have to cross: `NoRoute` (swap the polarity in the schematic where the
parts allow it).  Route pairs right after the power copper, before other signals, one
Router per pair width (its `width` only sizes the corridor; the lines take the pair
width).  `kh check --stage routing` (R2) measures every pair on the board: classes, via
counts, layers and skew.  `return_via='GND'` puts a ground via beside the pair's vias (R5).

`connect()` and `net()` route straight (R4): on the eight directions, with no bend that a
straighter way beside the copper there is would save.  They cut a square corner to two
45-degree bends, `chamfer` track widths back along each leg (Router's, default 2; 0 keeps it),
less where the cut would come too close to other copper.  Tracks drawn with `d.track()` are as
straight as their points.  The rest of the routing steps have helpers too:

```python
r.return_vias('/Clk/MCLK', ground='GND')  # a GND via within 1 mm of each via of the net (R5)
r.stitch('GND')                           # a via every 5 mm along the edge, 10 mm inside (R6)
ctx.draw.fill()                           # then the fragments joined by fewer than 2 vias:
ctx.router(width=0.2).stitch_islands('GND')   # vias into them where GND is on another layer
ctx.draw.fill()
```

`kh check` reads the copper from the board file (`kicad_harness.pcb.routes`, no KiCad):

```python
from kicad_harness.pcb.routes import Copper, net_table
cu = Copper.read('my_board.kicad_pcb')
g = cu.net('/+3V3')                       # its tracks, vias, pads and fills, and how they join
g.path(g.pad_nodes('U1', '2'), g.pad_nodes('C2', '1'))       # (mm of track, [nodes])
net_table('my_board.kicad_pcb', ['*USB*'])  # the rows `kh pcb nets` prints
```

## BGA fan-out (`kh pcb fanout`)

```sh
kh pcb fanout my_board.kicad_pcb U3 --via 0.4/0.25 --width 0.127 [--replace|--prune] [--dry-run]
```

```python
from kicad_harness.pcb.fanout import plan
r = ctx.board.dogbones('U3', via=(0.4, 0.25), width=0.127, skip_nets=('GND',))
r.made, r.skipped            # [Dogbone(pad, net, ball, via)], {pad: why}
plan({'A1': (x, y), ...}, centre, angle)   # {pad: via (x, y)}, no KiCad needed
```

Then route the signals out from the dogbones with a router that keeps the escape's
narrower rule inside the part (the board's custom rule for it, written beside the
neck-downs): `ctx.router(width=0.15, clearance=0.15, neck=('U3', 0.1, 0.1))` draws 0.1 mm
tracks at 0.1 mm inside U3's courtyard and its own width and clearance outside it. Inside,
a step costs `NECK_COST` (4) times more, so a path leaves the part rather than cross it,
and the hole clearance still holds (`neck=(region, width, clearance, cost, hole_gap)`
when the custom rule lowers it there too): a 0.1 mm track between two 0.4 / 0.2 mm vias
0.8 mm apart is exactly 0.25 mm from their holes, so at a 0.25 mm hole clearance an
inner layer passes between the dogbone vias only where the custom rule allows less.

A via half a pitch off each ball on both axes, at the centre of the four balls around
it, pointing away from the package centre (one direction per quadrant), and a track on
the footprint's layer to it.  The row and column through the centre stay free for
escapes.  Balls with no net or an `unconnected-` net, and balls with a track end or via
on them already, are left alone.  The outermost ring (`surface_rings=1`) has nothing
outside it: its signal balls get no via and are tracked straight out on the surface; its
balls on a plane net (a net with a power pin on the board, or `plane_nets`) still get
one.  `--replace` takes the footprint's dogbones away first;
`--prune` takes away only the ones the settings leave out (say the outer ring after a
fan-out with `--surface-rings 0`) and adds none.  Tracks drawn on from a dogbone in KiCad
are kept: only the via goes when they are on the pad's layer, nothing when one is on
another layer or another pad of the net (a part on the back) touches the via.

`--directions plan.json` (`directions={'E4': 'NE', ...}`, footprint frame, N up) fans out
exactly the listed balls, each via to the quad on that side whatever its ring, and leaves
the rest alone: for a plan from an escape router, where some inner balls escape on the
surface and some vias point inward to keep a channel free.  `--plane-width` gives the
plane nets' dogbones their own width.  `--replace` also finds a dogbone drawn another way
(a via at one of the four spots round the ball, with a track from its centre).  The board is edited in place and everything else in it
kept; look at the DRC afterwards (`via_dangling` stays until the planes are poured).

## Manufacturing files (`kicad_harness.pcb.fab`, `kicad_harness.pcb.gerber`)

```python
from kicad_harness.pcb import fab, gerber
r = fab.make('my_board.kicad_pcb', 'fab', house='jlcpcb', part_field='LCSC',
             exclude=('J3',))           # what `kh pcb fab` does, with [project.fab]
print(r.text(), r.placed, r.left_out, r.findings)
r.stopped        # an error would fail the order: nothing written (force=True writes anyway)
r.problems       # [dict(ref, value, footprint, severity, problem)]: per part, what to fix
r.uploads        # {'gerbers': zip, 'bom': csv, 'cpl': csv}: what goes in which upload box
parts = fab.board_parts('my_board.kicad_pcb')   # refs, fields, attrs, side
placed, left, findings = fab.check_parts(parts, ('J3',), 'LCSC', 'jlcpcb')

layers = gerber.load('fab/gerbers')     # {'F.Cu': Layer, ..., 'Drill.PTH': Layer}; or a .zip
board = gerber.outline(layers['Edge.Cuts'])            # shapely polygon, None if not closed
gerber.plot(layers, 'docs/fab/bottom.png', side='bottom')     # as made, mirrored
gerber.plot(layers, 'docs/fab/cu.png', layers=['F.Cu', 'B.Cu', 'Edge.Cuts'])
```

- Gerber and drill settings are the ones the common houses ask for (Protel extensions,
  no X2, silkscreen clipped by the mask, zones refilled, Excellon mm decimal, PTH and NPTH
  apart). `house` changes the BOM and placement columns, the part-number check and the
  board constraints' floor (its `limits`, see Board setup).
  `sides='top'` (fab.sides) makes a single-sided board: F.Cu and the front layers only,
  no bottom picture, and an error for anything on the back (`fab.back_side_use(pcb)`).
- House profiles (`kicad_harness.houses`): `jlcpcb` and `generic` are built in. For another
  house, add a profile to kicad-harness.toml from its BOM / placement templates and set
  `house` to its name (`kh schema project` shows the fields):

  ```toml
  [project.fab]
  house = "myhouse"
  part_field = "MPN"

  [project.fab.houses.myhouse]
  bom = { Designators = "refs", Qty = "qty", Value = "value", MPN = "part", Manufacturer = "manufacturer" }
  cpl = { Designator = "ref", X = "x", Y = "y", Rotation = "rot", Side = "side" }
  units = "mm"                  # appended to x / y
  sides = ["Top", "Bottom"]
  part_number = '[A-Z0-9-]+'    # optional: what a valid part number looks like
  ```

  BOM columns: `refs`, `value`, `footprint`, `qty`, `part` (fab.part_field), `mpn`,
  `manufacturer` (the MPN / Manufacturer field, or an alias such as `Manufacturer Part
  Number`, `MFR_PN`, `MFR`, any case), `rating` (the bom.rating_field field, e.g. `50V
  X7R`), `field:<Name>`; both built-in profiles end with `Manufacturer`, `MPN` and
  `Rating` columns;
  placement columns: `ref`, `value`, `package`, `x`, `y`, `rot`, `side`, `field:<Name>`. A
  `{part_field}` in a header is replaced by fab.part_field.
- Left out of assembly: DNP, excluded from the BOM or position files, footprints named
  `WirePads*`, `TestPoint*`, `MountingHole*`, `Fiducial*`, `NetTie*`, `SolderJumper*`,
  footprints without pads, and `exclude`. Give your own pad-only footprints the
  `exclude_from_bom` / `exclude_from_pos_files` attributes.
- A `Layer` has `.geom` (shapely, mm, y up as in the files), `.paths` (stroke centre
  lines) and, for drill files, `.hits` [(x, y, d)].

## Schematic data (`kicad_harness.schematic`)

`export(sch)` gives `(nets, comps)`. `check(sch)` returns a CheckResult. `render(sch,
outdir)` writes the root and every sub-sheet; each copy of a repeated sheet gets its own
`<file>-<sheet name>.svg`. Also `bom_md([(heading, comps)], path, title)`,
`bom_csv([(heading, comps)], path)`, `pin_names(sch, 'U3')` and `pinmap(nets, 'U3', names)`.
`symbols(sch)` lists the placed symbols with their lib_id, and `sheet_tree(sch)` lists the
sheet hierarchy.

## Building schematics (`kicad_harness.sheet`)

```python
from kicad_harness.sheet import Schematic
s = Schematic.open('my_board.kicad_sch')   # the root and every sheet under it
pw = s.root.sheet('Power', 'power.kicad_sch', at=(30.48, 30.48), size=(25.4, 15.24),
                  pins=[('SIG', 'output', 'right', 35.56)])   # right edge, at y 35.56
ch = s.root.sheet('Ch1', 'channel.kicad_sch', (76.2, 30.48), (25.4, 15.24),
                  pins=[('IN', 'input', 'left', 35.56)])      # facing it: a straight wire
s.root.sheet('Ch2', 'channel.kicad_sch', (76.2, 60.96), (25.4, 15.24), pins=[('IN', 'input')])
s.root.wire(s.root.sheet_pins['Power']['SIG'], s.root.sheet_pins['Ch1']['IN'])

r = ch.place('Device:R', (50.8, 50.8), ref={'Ch1': 'R101', 'Ch2': 'R201'}, value='10k',
             rot=90, footprint='Resistor_SMD:R_0603_1608Metric',
             fields={'Rating': '1/10W 1%', 'Package': '0603'})
ch.label('IN', r.pins['1'], rot=180, kind='hierarchical', shape='input')
ch.wire(r.pins['2'], (63.5, 50.8))
ch.label('MID', (63.5, 50.8))
u = pw.place('Regulator_Linear:AMS1117-3.3', (50.8, 50.8), ref='U1')
pw.power('power:GND', u.pin('GND'))                    # a pin by name when it is unique
pw.section('Regulator', (20.32, 30.48), (63.5, 40.64))  # dashed, titled frame (S2)
pw.text('VOUT 3.3 V, ≤ 0.8 A', (63.5, 40.64))       # a note beside its part (S5, S6)
s.save()                       # junctions added; only the files that changed are written
```

Redrawing a sheet, keeping its parts' link to the board. Only when the user asks for the redraw:
it replaces what was drawn there by hand.

```python
s = Schematic.open('my_board.kicad_sch')
pw = s.files['power.kicad_sch']
pw.clear()                     # symbols, wires, labels, notes; sub-sheet blocks stay
u = pw.place('Regulator_Linear:AMS1117-3.3', (63.5, 50.8), ref='U1')   # same UUID as before
# value, footprint, datasheet, DNP and fields come back from the cleared part; on a sheet
# used more than once one reference brings the others: ch.place('Device:C', at, ref='C1105')
pw.power('power:GND', u.pin('GND'))      # same place as before: same #PWR number
s.save()
# or move one part of a sheet drawn by hand, keeping UUID, copies' references and fields:
s.files['channel.kicad_sch'].move('R101', (76.2, 50.8), rot=90)
# or set fields of a part where it stands (a rating, a part number); `show` makes them
# visible and lays the visible fields out again:
s.files['channel.kicad_sch'].set_fields('C101', {'Rating': '16V'}, show=('Rating',))
```

- Symbols come from the project's sym-lib-table, then the stock libraries (both layouts).
  `place()` returns every pin's position for the rotation (0/90/180/270,
  counter-clockwise) and mirror ('x' / 'y'). Labels, wires, power symbols and
  `no_connect()` connect where they touch those points. Keep `at` on the 1.27 mm grid.
- Wires run horizontal or vertical: `wire()` raises on a diagonal segment, so give the
  corner of an L as its own point, `wire(a, (b[0], a[1]), b)` (rule S2). Before saving,
  `sheet.drawing_problems()` lists [(severity, message)]: diagonal or stacked wires,
  points off the grid, missing junctions (an error where a wire or pin ends on the middle
  of a wire: KiCad leaves it unconnected), parts on each other, wires through a part (errors), and text on
  text, on a part or under a wire (warnings; text boxes are estimates), and anything on
  or past the sheet border or on the title block. `drawing_problems(junctions=False)`
  leaves out the junctions `save()` will add.
- `sheet.set_page('A3', title='Power input', rev='A')` sets the paper (`portrait=True`
  turns it) and the title block (title, date, rev, company, comment1..9). A sub-sheet's
  title is "<board title>: <sheet name>", with the date (S5).  A4 for a sub-sheet, A3 for
  the root and a sub-sheet that cannot fit A4: a block that needs more becomes two sheets.
- Keep the drawing clear of the drawing sheet's border: `sheet.drawing_area()` gives
  `(l, t, r, b)` inside the frame (2.54 mm margin) and the title block's box to keep out
  of, for the sheet's paper (`sheet.page()`: (w, h) mm). Plan sections inside it; when they
  don't fit, go from A4 to A3 rather than crowd the border, and past A3 split the sheet.
- Passives with the S3 fields: `sh.resistor(at, '10k', '1/16W', '0402', ref='R1', rot=90)`,
  `sh.capacitor(at, '100nF', '16V X7R', ref='C1')`, `sh.inductor(...)` set Rating (shown)
  and Package, and the stock chip footprint named after the package
  (`chip_footprint('C', '1210')` -> `Capacitor_SMD:C_1210_3225Metric`); give `footprint=`
  for anything else (a polarised can, a power inductor).  The rest goes to `place()`.
- An IC's decoupling as one bank, next to its supply pins in its own section (S2):
  `sh.decoupling((x, y), [dict(value='100nF', rating='16V X7R', ref='C1'), dict(value='1µF',
  rating='16V X5R', package='0603', ref='C2')], rail='+3V3')` stands the capacitors in a
  row from (x, y) to the right, each clear of the fields of the one before (or `pitch=` mm
  apart), on one rail wire and one ground wire with one power symbol each
  (`ground='each'`: a ground symbol under every capacitor, no ground wire); returns their
  `Placed`.  One bank
  per rail (+3V3, +1V1 ...), not a capacitor with its own symbols per pin.
- `place()` / `move()` return a `Placed`: `pins` {number: (x, y)}, `pin('VIN')`,
  `side('VIN')` (top / bottom / left / right), `box` (the body). On a sheet,
  `pin('U1.5')` / `pin('U1.VIN')` finds a pin of any placed part, `symbol('U1')` the part.
  A name several pins share finds them when they are stacked on one point (a connector's
  VBUS pins, an IC's ground pins); otherwise give the number.
- An MCU pin's peripheral function: `place(..., alternates={'PA8': 'TIM1_CH1'})` draws the
  pin with that alternate name (one the library pin lists; KiCad's pin-function menu),
  which then also finds the pin (`u.pin('TIM1_CH1')`). Drawn again after `clear()` with
  the same lib_id, a symbol keeps its alternates; `{'PA8': None}` goes back to the name.
- Reference and Value go beside the body, on a side without pins, and read horizontally
  on any rotation. On save, each part's fields take the side that overlaps other parts,
  fields, labels, notes and power-symbol text least; `field_side='above' | 'below' | 'left' | 'right'` fixes the
  side. (KiCad keeps a field's angle in the symbol's frame; on a symbol turned
  90 or 270 degrees an angle of 90 reads horizontally, and the builder writes it that way.
  Fields edited by hand need the same.) `show=` lists the visible fields, `field_at=`
  moves one.
- A sheet used more than once needs one reference per copy: `ref={copy: ref}`. A copy is
  named by its sheet names from the root, joined with '/' (`'Ch1/Filter'`). Power symbols
  are numbered per copy.
- UUIDs come from the content (`kicad_harness.ids.uid`): a symbol's from its reference (a
  power symbol's from its position), so drawing a sheet again gives the
  same file and moving a part keeps its link to the board. `clear()` and `place()`
  of the same reference reuse the old UUID and keep fields added in KiCad.
- Every sub-sheet is linked in the root (rule S2): `sheet(name, file, at, size,
  pins=...)` draws its block with a sheet pin per signal (`name`, `(name, shape)`,
  `(name, shape, side)` or `(name, shape, side, y)`), `pin_label('SPI_SCK', 'U1.12',
  kind='hierarchical', shape='output')` the matching label inside, and the root wires
  the pins, from `sheet_pins[block][pin]`: outputs on the right edge, inputs on the left,
  facing pins at the same y for a straight wire, so the root reads as the block diagram.
  The shape is the direction as the sub-sheet sees it: `output` where the signal or rail
  is made, `input` where it is used, `bidirectional` for a line driven from both ends.
  A pin given no shape (or `None`) takes its label's on save, so draw the labels with
  their shapes and leave the pins' out; `kh check` reports a pin and label that differ,
  and a net of sheet pins with no output or two.
  A global label (`kind='global'`) only for a net reaching three or more sheets, such
  as a reset or a bus shared by several blocks; rails are power symbols.
- Drawing helpers, all taking a pin as 'U1.5' / 'U1.VIN' or a point (x, y):
  `wire('U1.3', ('h', 40.64), ('v', 63.5), 'R1.1')` runs legs horizontally / vertically
  from the point before and returns the last point; `stub('U1.3', n)` draws n x 2.54 mm
  straight out of a pin; `pin_label(name, 'U1.3', kind=..., n=2, shape=...)` puts a label
  on such a stub, reading away from the body (for a net leaving the section: within a
  section, `wire()` the pins to each other; `label_problems()` reports a net labelled
  twice in one section); `rail('+3V3', 'U1.VIN')` and `gnd('C1.2')`
  put a power symbol on the pin when it points the right way, else out of it;
  `pin_dir('U1.3')` is the pin's outward step (dx, dy). `stack(x, y, names)` gives a
  `field_at` with the fields stacked from (x, y). After `clear()`, `place(None, at,
  ref='R1')` takes the lib_id from the cleared R1, so a redraw lists references only.
- Sections (S2): `sections()` lists them as `Section`s (`title`, `box`, `contains(at)`,
  `rename()`, `resize(at, size)`, `remove()`); `merge_sections('MCU', 'Pull-up',
  title=...)` grows the first over the others and removes those. One section per IC with
  its support parts, or per function; a lone part goes into the section it serves (an
  off-board connector serving several may keep its own).
- Sections sit on a grid (S2): `section()` takes the frame out to the 5.08 mm block grid
  (`BLOCK_GRID`), and `save()` lines up the frames of a sheet it drew sections on
  (`align_sections()`): side by side, one top and, in a row, one bottom; over each other,
  one left edge, and right edges within 12.7 mm (`ALIGN_REACH`) one line. Frames only
  grow, and an edge stays where growing would take in or cut another block's part, field
  or label, or come within 5.08 mm of another frame. What is left (an edge off the grid,
  edges nearly level, frames closer than 5.08 mm) `section_problems()` lists and
  `drawing_problems()` includes: move the block's contents to fix it, so lay blocks out
  in rows and columns from the start, 10.16 mm apart.
- `relabel(name)` turns every label of that name on a sheet (local, global or
  hierarchical) into a global label, in place and keeping its UUID; `relabel(name,
  'hierarchical', shape='output')` or `'label'` for the other kinds;
  `relabel('+3V3_SENS', 'power', lib_id='power:+3V3')` makes them power symbols (a stock
  one renamed by its Value, S1) pointing the way the label read, or off the wire when the
  label read along one (`free_way(at, *prefer)` gives a way no wire leaves a point by;
  `wire_ways(at)` the ways wires do). Use `relabel(name, 'hierarchical', shape=...)` to
  move a sheet off global labels, then give its block the sheet pins and wire them. For the
  label kinds, power symbols of that net become labels too, at their pin and reading the
  way the symbol pointed: `relabel('LED_RTN', 'hierarchical')` after a rail became a switched
  net (rename the symbols' Value to the new net first, or relabel by the old name and
  rename the labels).
- Notes (S5, S6): a short one beside the part or pin it explains, `text('VOUT 3.33 V',
  at)`, written with ≈ ≤ ≥ ± → × µ Ω: a result, a control pin's state until firmware
  drives it (`'nSLEEP low until the MCU drives'`), the settings the circuit assumes
  (`'SPI mode 3, ≤ 10 MHz'`), what plugs into an off-board connector (wire colours, the
  mating board). No Notes block of derivations: the calculations and their datasheet
  pages are the evidence of `kh confirm S4`. An optional part is drawn and marked DNP,
  `place(..., dnp=True)`, with a note beside it saying when to fit it. Section titles
  (`section()`, 2.54 mm bold) are short names: leave about 7.62 mm under the frame's top
  for the title.
- `field_side='left' | 'right'` stacks the fields centred on the pins' span, so a body
  drawn off centre (a polarised capacitor's + mark) doesn't push them onto a pin's wire.
- `save()` adds the junctions a sheet drawn on needs: three or more wire ends and pins at
  a point, or a wire end or pin on the middle of a wire (`save(junctions=False)` to skip).
  A sheet only opened, or edited with `kicad_harness.sexpr`, is left alone: call
  `sheet.add_junctions()`. Power references take the lowest free number. After saving,
  run `kh sch check`, and `kh sch netlist` when connectivity must not change.

A change of sheets as they stand (relabel, merge sections, move a field) is one `kh edit` program,
run once and not kept. Run again it would fail or do the wrong thing on sheets it already changed.
Compare the netlist before and after: `kh sch netlist` to a file outside the project, then
`kh sch netdiff`.

## Project symbols (`kicad_harness.symbol`)

A part with no stock symbol (rule S1) gets a box symbol drawn with the pin sides and order
of its datasheet application figure (rule S2):

```python
from kicad_harness.symbol import Pin, ic, save
sym = ic('LM5145', value='LM5145RGYR', footprint='my_board:TI_RGY0020B_...',
         datasheet='https://www.ti.com/lit/ds/symlink/lm5145.pdf',
         description='Synchronous buck controller, VQFN-20 (RGY)',
         top=[None, Pin('1', 'EN/UVLO', 'input'), None, Pin('20', 'VIN', 'power_in')],
         left=[None, Pin('2', 'RT'), Pin('3', 'SS/TRK'), Pin('5', 'FB', 'input')],
         right=[None, Pin('17', 'BST'), Pin('18', 'HO', 'output'), Pin('19', 'SW')],
         bottom=[None, Pin('12', 'PGND', 'power_in'), Pin('21', 'PAD')])
save('library/my_board.kicad_sym', sym)   # replaces a symbol of that name, keeps the rest
s.root.place('my_board:LM5145', (101.6, 76.2), ref='U1')
```

- Each side lists its pins in reading order (left / right top to bottom, top / bottom left
  to right); `None` leaves a gap.  A top or bottom pin at the end of its side has its name
  run into the first side pin's name: `ic()` raises then, so start that side with `None`
  (or centre the pin with a few, and a `width=` to hold them).
- Pins sit 2.54 mm apart on the 2.54 mm grid, 5.08 mm long where a number has three or more
  characters (a ball such as `V17`). The body fits the pins and names unless
  `width=` / `height=` (multiples of 5.08 mm) are given.
- Pin numbers must be numbers (an exposed pad takes the next one, S3) or, for a BGA, its
  ball names (`Pin('A1', ...)`, `Pin('AA12', ...)`); a duplicate number or an unknown pin
  type raises `ValueError`.
- Pins sharing a name (three VM pins, two pads of one output) go on one place:
  `Pin('9', 'VM', 'power_in', stack=('10', '11'))` draws pin 9 and stacks 10 and 11 on
  it, hidden and passive (KLC S4.3: a hidden power pin would join a global net of its
  name), so one wire joins them all.
- A part with more pins than one box holds (an FPGA, a large MCU) is drawn in units, one
  per bank or function: `ic(name, units=[Unit('Bank 14', left=[...], right=[...]),
  Unit('Power', left=[...], bottom=[...])], footprint=...)`. Each `Unit` is a box of its
  own with its pins per side (and `width=` / `height=`), and its name shows in KiCad's
  unit list. Place them one by one, numbered from 1 in the order given:
  `sheet.place('my_board:XC7S50', at, ref='U1', unit=2)`; a pin number may be used once
  across all units.

## Editing KiCad files directly (`kicad_harness.sexpr`)

`parse(text)` gives nested lists (keywords are `Sym`). Then `find(node, 'key')` /
`find_all(node, 'key')`, `S('key', ...)` to build a node and `dump(node)` to write it
back. Keep `uuid`s stable (`kicad_harness.ids.uid(*key)`) so the diffs stay small. After any
edit, open the file with kicad-cli (`kh sch check`) to prove it still loads.

## 3D models (`kicad_harness.cad`, inside FreeCAD)

```python
from kicad_harness.cad import bx, cyl_z, prism_y, write, BLACK, METAL
from kicad_harness.footprint import read_footprint
fp = read_footprint('library/my_board.pretty/MyConn.kicad_mod')
parts = [(bx(-3, 3, -2, 2, 0, 4.5), BLACK)]
parts += [(cyl_z(p.x, p.y, 0.25, -3.0, 4.0), METAL) for p in fp.pads if p.drill]
write('library/my_board.3dshapes/MyConn', parts)
```
Run it with `kh cad run SCRIPT` in the project folder, the script in a scratch folder outside the
project. Draw at nominal height in footprint
coordinates. Check that mating parts fit (no wall blocking the plug).

## The harness (`kicad_harness.harness`)

The `kh status / stage / confirm / waive / ask / answer` commands, as functions. Each one
takes a project folder (or a loaded `ProjectPaths`) and keeps its records in the user's cache
folder, never in the project: `$KICAD_HARNESS_CACHE`, else `$XDG_CACHE_HOME/kicad-harness`, else
`~/Library/Caches/kicad-harness` (macOS) or `~/.cache/kicad-harness`, in one folder per
`.kicad_pro` path. Records that are gone count as never given.

```python
from kicad_harness import harness

s = harness.status('.')                    # dict: stage, per-stage confirm status, questions
print(harness.status_text(s))
g = harness.next_stage('.', dry_run=True)  # Gate: ok, blockers [Blocker(kind, stage, ...)]
for b in g.blockers:
    print(b.kind, b.rule, b.message, '->', b.fix)
harness.confirm('.', 'S4', how='R3 with the 12 V rail shorted: 0.36 W, 0805 at 0.5 W '
                'is fine (SLVS044X p.4); 16 V caps on the 12 V rail')
harness.confirm('.', 'F1', how='QFN-24 compare image: pads 0.58 x 0.24, pitch 0.5, EP 2.7 '
                'sq match the figure on p.31')
q = harness.ask('.', 'Which connector family?', rule='P2')
harness.answer('.', q['id'], 'JST-PH, user 2026-11-08')
harness.preview_waiver('.', 'S3', match='J1', exact_ref=True)
harness.waive('.', 'S3', reason='user accepts J1 pin 1 open', match='J1 Pin 1')
```

`harness.gates.annotate(report, state, hashes)` marks a `rules.check` report's waived
findings and each confirm-rule's status (open / confirmed / stale / waived).
`harness.inputs` defines which files each stage covers. On the board, placement covers the
footprints and the outline, and routing covers the copper.
`harness.hooks.run(event, data)` is what `kh agent hook EVENT` runs.
