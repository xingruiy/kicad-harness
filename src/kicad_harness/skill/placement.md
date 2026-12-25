# Placing a board, step by step

The placement stage's method. Work through the steps in order and finish each step's
exit check before the next. Route nothing until the placement gate passes
(`kh stage next`). The rules are L1–L8 in [rules.md](rules.md).

**Where the placement lives.** The board file holds it. On a new board `ctx.place()` of
`kh build` places the parts ([api.md](api.md), "Placement data"); on a board that exists, place
in KiCad or with `kh edit`. What the checks need to know goes in `[intent]` of
`kicad-harness.toml` (`examples/intent.toml`). Names in `code` below without `intent.` are
arguments of `ctx.place()`.

**MUST and SHOULD.** In `kh check`, an error is a MUST: it blocks the gate. A warning is a
SHOULD: fix it, or write the reason in your report. A finding you believe is wrong for
this design goes to the user (`kh ask --rule ID`), never to a waiver of your own.

**Resolve conflicting limits.** Preserve safety, mechanical fit, electrical and thermal
performance, manufacturing and test requirements together. Cite any device-specific
placement limit in a comment beside its `[intent]` entry. Escalate incompatible requirements before moving parts.

**Stop and ask the user** (`kh ask`) when:
- an input below is missing or contradicts another;
- a MUST cannot be met, or two MUSTs conflict;
- safety, RF, isolation or impedance requirements call for specialist review;
- the design needs the bottom side, more layers or a bigger board: these are cost
  decisions;
- a datasheet's advice conflicts with a safety rule.

Never move a part locked in KiCad, and never change footprints, the netlist, the layer
count or the outline to make placement easier: those go back to their own stage, with
the user.

## 0. Inputs (L1)

Before placing anything, have these:
- the netlist, with a footprint for every part, each with a courtyard and a 3D model
  (F2 checks both);
- the BOM, with the height, weight and power dissipation of the large parts;
- the mechanical drawing: outline, mounting holes, connector and UI positions,
  enclosure cut-outs, height limits for each side;
- the house's limits, the layer count, and whether the bottom may carry parts;
- the electrical constraints: high-current nets and their currents, switch nodes,
  clocks, pairs, impedance targets, sensitive analog nets, isolation boundaries;
- the thermal conditions: ambient, airflow direction, heatsink or enclosure contact.

Write down three lists, for `[intent]` and your report:
- the critical parts: main ICs, regulators, crystals, connectors, power stages, and
  anything with a layout guide;
- the nets by what they carry: power, switching, clock and high-speed, sensitive analog,
  general (`intent.nets`);
- the datasheet layout notes: each rule with its value and page.

## 1. Frame (L1, L4)

- The outline from the drawing (`outline`, or drawn on Edge.Cuts in KiCad).
- Mounting holes exactly as drawn: `MountingHole` parts of the schematic, or holes of the
  outline. Each keeps parts out to its washer (M3: 7 mm across) on both sides, unless
  `intent.placement.hole_keep_mm` says what the standoff or head needs.
- The edge keep-out (`edge`, `intent.placement.edge_mm`: 1 mm; 3 mm near a V-score; 5 mm
  without panel rails), and `reserved` areas for height limits, antennas, isolation gaps, and
  labels or cables that touch the board (rule areas in KiCad).
- The layer plan: on 2 layers, parts and signals on top over a near-solid bottom ground;
  on 4 layers, signal / ground / power / signal (R0 writes it).
- Three global fiducials on each side with parts, not in a line, inside the edge
  keep-out (`fiducials`).

## 2. Parts the outside world places (L1)

Place these by hand and lock them (`fixed` with `lock`, or in KiCad):
- connectors on the edge at the drawing's positions, mating face at the edge
  (`overhang`, `intent.placement.overhang`), with room for plug, cable bend and fingers;
- switches, LEDs, displays and pots at their cut-outs;
- antennas at an edge or corner, with the datasheet's copper keep-out on every layer;
- parts that bolt to something.

Each connector's protection (ESD, TVS, fuse, common-mode choke, filter) goes right behind
it. Check the result in 3D (`kh pcb render`): within 0.1 mm of the drawing, and no
collisions.

## 3. Zones (L3)

- Put every part in one zone (`intent.zones`: power entry, switching, digital, high-speed I/O,
  analog, RF, isolated). Each zone is one region next to the connectors it serves: a rule area
  of the zone's name on the board.
- Order the zones along the flow: input, protection, conversion, processing, output.
- Switching parts keep 10 mm from analog, references and crystals
  (`intent.placement.separation_mm`).
  High-current paths stay short and out of the analog and clock areas.
- An isolation gap stays empty except for the parts that bridge it.
- Zones are placement regions: ground stays one plane.
- With `zones` the build keeps the members it places inside their zone, and draws the map on
  User.Comments.

## 4. Critical ICs and their support parts (L2)

Each IC and its support parts form a group (`intent.groups`; `groups` for the build's placer).
Fix the IC at the centre of its zone, turned for the fewest crossing
airwires. Place the members in this order, smallest loop and fastest edge first:
1. a switcher's input capacitor across VIN and GND (the hot loop, 2 mm);
2. the inductor at SW;
3. the output capacitors;
4. the feedback divider at FB, away from the inductor;
5. one decoupling capacitor per supply pin, the smallest value closest (2 mm), then the
   bulk capacitors (10 mm);
6. the crystal on the IC's side within 5 mm of its clock pins, with its load capacitors;
7. terminations, AC-coupling pairs, op-amp feedback, ADC reference and anti-alias parts;
8. memories and buses as the reference design places them;
9. pull-ups and straps last.

Give a member that serves one pin that pin (`near = ["U1.5"]`). `kh pcb layout-compare` sets
each group beside the datasheet figure you give it: look at every image.

## 5. Everything else (L4, L5)

- Each remaining part goes next to the pin it connects to most, inside its zone, in rows
  and columns on the grid with equal spacing.
- Same-type parts share an orientation; polarized parts point the same way; pin 1 sits
  in one corner.
- Leave routing channels for buses and power feeds, and escape room around fine-pitch
  parts.
- Heavy parts go near holes; nothing in a connector's plug path.
- Large MLCCs keep 5 mm from holes, connectors and break lines.
- Tall parts keep their own height from fine-pitch ICs and test points.
- Spacing: 0.25 mm between courtyards (`gap`, `intent.placement.gap_mm`), 0.5 mm around ICs
  (`ic_gap`, `ic_gap_mm`), 2 mm around a BGA or QFN that may be reworked.

## 6. Top or bottom (L6)

Everything goes on top. The bottom is for one of these reasons only, and the user agrees
first:
- the top is over 80 % full (`kh check` reports how full it is);
- a 2 mm or 5 mm distance of L2 can't be met on the top;
- decoupling under a BGA;
- the drawing asks for it;
- a connector, switch, LED or display belongs on that side for the cable, the stack or the enclosure.

Otherwise only small light parts go there. Name the ones the user agreed to in `bottom` of
`[intent.placement]`. Parts soldered by hand (`fab.assembly` off, or in `fab.exclude`) may go on
either side: tell the user which.

## 7. Heat, assembly, test, silkscreen (L7, L8)

- Name the hot parts (`intent.thermal.hot`) and other heat-sensitive ones
  (`intent.thermal.sensitive`).
- Add test points on every rail, on ground and on key signals; they are schematic parts,
  so go back to the schematic stage for them.
- Add local fiducials at fine-pitch ICs.
- Put the board's name and revision in an F.SilkS text (`drawings`).
- Re-check the L2 distances after every move.

## 8. The gate

`kh check`, then `kh stage next`. The placement gate is the checklist: DRC clean
(courtyards, edge, keep-outs), the distances measured (L2, L4), zones and separation
(L3), sides (L6), heat (L7), fiducials, test points and silkscreen (L8), and L1 confirmed
with the 3D view and the layout comparisons. A failed item sends you back to the step
that owns it; don't patch around it.

## Report

At the end of each step, add one entry to your report (docs/placement.md, or your
message):

```
STEP: <number and name>
PLACED: refdes | u mm | v mm | rotation | side | zone | locked
CHECKS: rule | limit | measured | pass/fail      (kh check, kh check --json)
DEVIATIONS: warning left | reason
OPEN QUESTIONS: kh ask numbers
EXIT CHECK: pass | fail (which item)
```

In a build's hook `ctx.board.positions()` gives every part's (u, v, rot, side).
