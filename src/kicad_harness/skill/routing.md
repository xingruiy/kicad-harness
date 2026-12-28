# Routing a board, step by step

The routing stage's method. Work through the steps in order and finish each step's exit
check before the next: the nets that matter most go first, while the board is still
empty. Step N is rule RN in [rules.md](rules.md). The calls and commands are in
[api.md](api.md) ("Board setup", "Copper").

**Before you start.** The placement gate has passed (`kh stage next`). The placed parts
stay where they are while you route. If routing shows a placement problem, stop and
report it (`kh ask --rule R7`). Never move a part to make a route fit.

**MUST and SHOULD.** In `kh check`, an error is a MUST: it blocks the gate. A warning is
a SHOULD: fix it, or write the reason in your report. A finding you believe is wrong for
this design goes to the user (`kh ask --rule ID`), never to a waiver of your own.

**Resolve conflicts before routing.** Meet applicable safety, functional, electrical,
mechanical and manufacturing limits together. Use preferred geometry only within those
limits. Record a source, revision and units for each constraint. Numbers below are
starting points unless the project has adopted them. An error marks a harness gate,
including conservative screening policies that may need an engineering review.

**Stop and ask the user** (`kh ask`) when:
- a critical net (step 2) can't meet its rules without moving a locked part;
- a MUST can't be met, or two MUSTs conflict;
- the house's stack-up can't reach a required impedance;
- safety, isolation, signal integrity or RF analysis requires a specialist;
- the routing needs another layer, a smaller via or a finer track than the house plan
  allows: these are cost decisions.

**Never**:
- move a placed part;
- change the netlist, footprints or layer count, or the net classes once step 0 is done;
- bridge intentional isolation or split a reference without an approved design basis;
- take an autorouter's result for the nets of step 2 without checking each one against R2.

**Where the copper lives.** The board file holds it, and nothing redraws it. On a new board
the hook of `ctx.route()` in `kh build` draws all copper in one run: write it in the order of
the steps below. On a board that exists, route in KiCad; `kh edit` with `ctx.pcb.repair()`
routes only what a change touched, never a whole board. After each step run `kh check`, and
add the step's entry to the report.

## 0. Rules (R0)

Write every rule into the board before the first track, so DRC enforces them as you go.
- **Net classes** come from the lists of placement step 0: power and high current,
  switch nodes, clocks and high speed, differential pairs, sensitive analog, high
  voltage, general. Every net belongs to one class (`netclasses` of `ctx.place()`, or Board
  Setup in KiCad). Say in `[intent.nets]` what the nets carry: `kind`, and `current_a` for
  each power net.
- **Widths.** Use the board stack-up, load, temperature and voltage-drop budget.
  The built-in legacy IPC-2221 fit is a screening calculation. Validate with applicable
  IPC-2152 data or analysis and the supplier's finished copper and plating.
- **Spacing.** Apply fabrication and electrical requirements together. Check clearance,
  surface creepage and insulation separately for each barrier.
- **Vias.** One signal via (0.3 mm drill, 0.6 mm pad) and one power via. Microvias or
  vias in pads only when the house makes them and a BGA's pitch needs them.
- **Pairs.** Give each pair class its pair width and gap, and its nets `max_skew_mm` in
  `[intent.nets]`. Record the impedance, tolerance and timing source for each interface. Give a
  parallel bus with matching constraints a class of its own.
- **The house's limits** (fab.house) are hard limits: `ctx.place()` raises the board's
  constraints to them and refuses anything below, and `kh check` reports a board below them.

After a change of the classes in KiCad, run `kh pcb necks BOARD`.

Exit check: no R0 finding, and DRC shows only unrouted nets.

## 1. Planes (R1)

Identify the reference for each signal layer. Prefer uninterrupted ground beneath fast
signals within one electrical domain. A common starting point is B.Cu on a two-layer
board or In1.Cu on a multilayer board. Check every routed side, including the reference
for the bottom side. Respect isolation, slots and antenna keepouts specified by the design.
Use `Drawer.zone` and `Router.fanout` only within the intended domain. Refill and inspect
the actual return paths before accepting R1 and R5.

## 2. Critical nets (R2)

Prioritize the most constrained and sensitive paths based on the design.
1. **Decoupling.** Minimize loop inductance from the supply pin through the
   capacitor and its return. Check both pad connections, reference planes and via
   paths against the device guidance. The 1 mm distance is an initial target.
2. **Switching regulators.**
   - The hot loop (input capacitor, switch, diode or low-side FET) on one layer, short and
     wide, with no vias.
   - Minimize switch-node copper subject to current and thermal limits. Follow the
     component maker’s layout for the layers below it.
   - The feedback track runs from the output capacitor (or the remote sense point) to FB,
     away from the inductor and the switch node.
3. **Clocks and crystals.**
   - Crystal traces as short as possible, on the IC's layer, with no vias.
   - Ground pour, or a guard trace stitched to ground, round the crystal and its load
     capacitors. No other signal runs under them.
   - Clock nets on one layer where possible, 3W from other signals (two track widths
     between them).
4. **Differential pairs and fast nets.**
   - Route each pair together at one width and gap, on one layer where possible, and
     symmetric round obstacles: `Router.pair(..., return_via='GND')`.
   - Match the two lengths within the pair (0.15 mm unless the interface allows more),
     with the meander near the mismatched end.
   - A layer change goes through both vias together, with a ground via within 1 mm
     (`Router.return_vias`).
   - No stubs: a test point on a fast net sits inline.
5. **Sensitive analog.** Away from digital and switching nets, with ground between.
   Route a differential measurement (current shunt, bridge) as a pair, its Kelvin
   connections from the inside edges of the sense resistor's pads.
6. **High voltage.** Keep the clearance and creepage the standard asks, with slots in
   the board where it asks more creepage than the surface gives.

Exit check: every critical net routed and no R2 error. Then `kh confirm R2 --how "..."`
with each loop's and pair's measured length and vias (`kh pcb nets --net 'USB*'`), the
pairs' impedance from the house's calculator, and the datasheet pages you checked.

## 3. Power (R3)

1. **From the source outward.** Start at the regulator output or the input connector,
   trace the complete DC circuit including ground and check peak loads separately.
2. **Width from current.** Every power track that carries the rail's current takes its
   class's width; a branch to resistors, capacitors or test points alone (a divider, a
   pull-up) carries only theirs. Where it necks down to reach a pad, keep the narrow part
   short and inside that part's courtyard.
3. **Vias from current.** Verify barrel plating, temperature rise, current sharing and
   reliability before choosing `via_current_a`. Check bottlenecks at both ends.
4. **Pours.** Use them where they improve the path. For a rail that needs one, declare
   `[[intent.load_cases]]`: the full load and the uneven ones. `kh pcb power . -o DIR` draws
   where the current crowds, which vias carry it and how warm the board gets. Counting vias
   doesn't tell: the ones nearest the source and the load take the most.
5. **The return.** On two layers, a power track on top runs over unbroken bottom ground,
   so that its return flows right under it.
6. **Voltage drop.** From the source to the farthest load the drop stays within that
   load's tolerance: under 2 % of the rail's voltage to start with.

Exit check: every power net routed and no R3 error. `kh check` gives each rail's drop at
its class's full current (R3 notes): copy them into the report, and for each load case the
drop, the loss, the busiest via and the highest temperature with the cooling assumed.

## 4. General signals (R4)

Route the rest on the top first. Use the other layers only to cross, and keep the
ground plane whole.
1. **Fan out fine-pitch parts first.** Escape every QFN, BGA and fine-pitch pin to a via
   or an open channel before routing the rest (`kh pcb fanout`, `Router.fanout`).
2. **Route by group.** Buses (SPI, I2C, parallel data) run side by side, at one spacing
   and in one order, and stay together across layer changes.
3. **Layers.**
   - Two layers: route on top. A signal dips to the bottom only to cross another track,
     as one jumper of 10 mm at most, straight or with a single bend.
   - Four layers: route on layers 1 and 4, one mostly across and the other mostly along,
     so that they cross easily.
4. **Shape.** Tracks run horizontally, vertically or at 45 degrees and bend by 45 or 90
   degrees, nothing else. They run as straight as the board lets them: no bend that a
   straighter way on the same layer would save. The Router routes like that. On a board
   routed in KiCad, `kh pcb straighten DIR --dry-run` shows what it would lay straighter, and
   without `--dry-run` it does. What it leaves needs another place for a via or a neighbour.
   Only an RF line, a flex or the like may bend otherwise: ask the user, then name its nets in
   `any_angle`.
5. **Vias.** Two per signal net at most without a reason in the report. No via in an SMD
   pad unless the house fills and caps it.
6. **Spacing.** The default clearance between signals, and 3W between fast edges and
   anything sensitive.
7. **Edge and connectors.** Tracks keep 0.5 mm from the board edge (1 mm by a V-score),
   and run straight into connectors, not round other connectors.
8. **Rip-up.** When a net can't route without breaking a MUST, rip up the lowest-priority
   nets round it and route them again. Never weaken a critical net of step 2. If that
   fails, stop and report.

Exit check: no unrouted net (R7), no R4 error, and each warning left has its reason.

## 5. Return paths (R5)

Trace the return paths for fast edges and sensitive signals, including transitions.
1. **Fill the zones** (the build does; B in KiCad) and look at each plane on its
   own: slots, splits, narrow necks, and islands made by tracks, via clusters or
   anti-pads.
2. **No signal over a gap.** No clock, high-speed, switching or analog track crosses a
   gap or slot in the plane next to it. Reroute the signal, or move what makes the gap.
3. **Via fences.** A row of vias whose anti-pads overlap (under connectors and BGAs)
   cuts a slot. Stagger them, or leave plane between them.
4. **Layer changes.** A ground via within 1 mm of each fast signal's via. Where its
   reference plane changes from ground to power, put a stitching capacitor between the
   planes by the crossing.
5. **Jumpers on two layers.** Each bottom jumper cuts the plane: keep them short and
   spread out, never side by side.
6. **Islands.** Ground copper joined to the rest by a neck under 2 mm, or not at all:
   stitch it or take it out.

Exit check: no R5 finding.

## 6. Pours, stitching, cleanup (R6)

- **Pours.** Fill the free space of the signal layers with ground, not floating copper.
- **Stitching.** Tie the ground layers together with vias every 10 mm across the board,
  and every 5 mm along the edge and round switchers (`Router.stitch('GND')`). After a
  fill, `Router.stitch_islands('GND')` stitches the fragments, or take them out.
- **Thermal reliefs.** Pads that join a pour get thermal relief spokes, so that they can
  be soldered: four, 0.25 mm each at least (`Drawer.zone(..., solid=False)`).
  High-current pads and thermal pads join solid, and a thermal pad gets the via array
  its datasheet shows.
- **Cleanup.**
  - No slivers or necks below the house's minimum.
  - No acute junctions: join at 45 degrees or square.
  - No dangling tracks or unconnected vias.
  - Tracks leave a pad from its end or the middle of a side, never across a corner.
  - Both pads of a small two-terminal part get alike track widths, so that it doesn't
    tombstone in reflow.
  - Teardrops where the house asks for them.
  - Copper roughly balanced between the layers, so that the board doesn't warp.

Exit check: no R6 finding, and DRC clean with the zones filled.

## 7. The gate (R7, R8)

For each `[[intent.requirements]]` entry, check the source and revision, case and limits.
R8 checks steady board temperature, rail drop and voltage at a single load. Trace supply
and return together. Establish the source range, other losses and copper uncertainty
before accepting a voltage budget. Never fill unknowns with zeros. Review transients,
faults and tolerances outside the model under S4 and R2. Inspect missing evidence and
failed requirements separately, including any waivers.

The board leaves routing only when every item passes. A failed item sends you back to
the step that owns it:
- DRC clean against the house's rules, with no unrouted net (R0, R4);
- the board matches the schematic: no shorts, opens or extra connections (all steps);
- every decoupling capacitor joins pin, capacitor, ground via, with no detour (R2);
- the switching hot loops on one layer with no vias, and each switch node's area in the
  report (R2);
- every pair and length-matched group within its impedance and length (R2);
- every power track and via sized for its current, each rail's drop within its
  limit, and every poured rail solved for its load cases (R3);
- no critical net over a gap in its plane, and a return via at every fast layer change
  (R5);
- no ground plane island, and no neck below its minimum width (R1, R5);
- high-voltage clearance and creepage met, and signed off by the user (R0, R2);
- pours filled, stitching complete, no slivers, acid traps or dangling copper (R6);
- the silkscreen still clear of the exposed pads after the routing changes (L8);
- every warning left has its reason in the report.

Unrouted nets are unfinished work: `kh check` reports them as an error, which blocks
`kh stage next`, but the harness doesn't send you back for them at the end of a turn
while you route. Run `kh check`, then `kh stage next`.

## Report

At the end of each step, add one entry to your report (docs/routing.md, or your message):

```
STEP: <number and name>
ROUTED: net | class | layers | length mm | vias | width mm      (kh pcb nets BOARD)
CHECKS: rule | limit | measured | pass/fail                     (kh check, kh check --json)
DEVIATIONS: warning left | net | reason
PLACEMENT ISSUES: parts whose position blocks a MUST
OPEN QUESTIONS: kh ask numbers
EXIT CHECK: pass | fail (which item)
```

## Numbers

Harness defaults for preliminary review. The house's limits, a current calculator
(IPC-2152), the house's impedance calculator and each interface standard override them.
`[intent.routing]` in `kicad-harness.toml` holds the ones `kh check` measures; class values and
constraints are the board's own (Board Setup).

| Rule | Default | Level | Where, check |
|---|---|---|---|
| Signal track width | 0.2 mm (the house's minimum often 0.127 mm) | SHOULD | class track width |
| Signal clearance | 0.2 mm | SHOULD | class clearance |
| Power path | Validate heating and drop per layer with the intended stack-up | Review | R0 and R3 use a legacy IPC-2221 fit |
| Rail current that turns a track into a pour (two layers) | above about 2 A | SHOULD | R3 |
| Standard signal via | 0.3 mm drill, 0.6 mm pad | SHOULD | class via size |
| Current per 0.3 mm via | 1 A screening assumption; a spare beside a lone via above half of it | Harness gate; the spare SHOULD | `via_current_a`, R3 |
| Decoupling capacitor to pin | 1 mm of track at most, as wide as the pad allows | SHOULD | `decoupling_track_mm`, R2 |
| Decoupling capacitor's ground via | at its pad | SHOULD | `ground_via_mm` (1 mm), R2 |
| Track directions and bends | 0, 45 and 90 degrees; bends of 45 or 90 | MUST | `any_angle` for the nets the user exempts, R4 |
| Bends that a straighter way would save | none | MUST | R4, `kh pcb straighten` |
| Vias per general signal net | 2 at most | SHOULD | `signal_vias`, R4 |
| Differential pair impedance | USB 2.0 90 ohm; Ethernet, LVDS 100 ohm; 10 % | MUST | class, confirm R2 |
| Skew within a pair | 0.15 mm unless the interface allows more | SHOULD | `max_skew_mm` in `[intent.nets]`, R2 |
| Clock and fast-edge spacing | 3W centre to centre (a gap of two widths) | SHOULD | R2 |
| Ground return via to a fast signal's via | 1 mm at most | MUST | `return_via_mm`, R5 |
| Bottom jumper (two layers) | 10 mm at most | SHOULD | `jumper_mm`, R4 |
| Ground plane neck | 2 mm at least | SHOULD | `plane_neck_mm`, R5 |
| Copper to board edge | Confirm outline and scoring tolerances with the fabricator | Process limit | constraint, copper to edge, DRC (R7) |
| Ground stitching vias | every 10 mm across the board; 5 mm along the edge and round switchers | SHOULD | `stitch_mm`, `stitch_edge_mm`, R6 |
| Rail voltage drop, source to farthest load | 2 % of the rail's voltage at most | SHOULD | `rail_drop_fraction`, R3 |
| Thermal relief | 4 spokes, 0.25 mm each at least | SHOULD | R6 |
| High-voltage clearance and creepage | derive each from the applicable product safety requirements | MUST | class clearance, ask the user |
