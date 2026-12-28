# The rulebook

Each rule says what to do, with its exceptions, why, and how this library does or checks it.
There are three kinds:
- **checked**: `kh check` measures it on the design files and reports each finding with its place;
- **confirmed**: no checker can judge it, so the agent records what it looked at and where;
- **guidance**: read and applied, nothing to record.

```sh
kh rules --brief             # the titles
kh rules --stage placement   # one stage, in full
kh rules --id F3             # one rule
kh rules --markdown          # the whole book
```

The rules are defaults. A datasheet, a safety requirement or the board house's real capabilities
override them, and your own choices go in `kicad-harness.toml`: via drill, wire gauge, BOM fields,
the parts inventory, the tools you own, and the board house's formats and part number field
(`[project.fab]`).

The examples below come from the [boards made with it](boards.md).

## Process: nothing from memory

Pin-outs, ratings and order codes recalled from memory are wrong often enough to cost a respin. So
every part starts from its manufacturer's datasheet, saved in the project and cited by page (P1),
and the check matches the PDFs to the BOM both ways. A requirement nobody stated, such as the
supply range, the enclosure or who solders the board, is a question for the user (P2). The
KiCad files stay the only source: SVGs, BOM and pin maps are rendered from them, and
stale ones are reported (P3).

## Schematic: readable by the next person

![The buck converter's section on a schematic sheet of the USB PD supply](images/schematic-sheet.png)

One sheet per functional block, one framed section per circuit. Parts within a section
are wired to each other and labels carry nets between sections (S2). Each resistor, capacitor and
inductor shows its rating next to its value, so a 16 V capacitor on a 5 V rail can be judged on
the sheet (S3). Notes give what the symbols can't: a calculated limit, a pin's state before the
firmware runs, what plugs into a connector (S6).

ERC can't tell whether a part survives. S4 asks for the worst case instead of the nominal one:
maximum input plus transients, a shorted output, ceramic capacitance after DC bias. The agent
confirms it with the calculations and their datasheet pages.

## Footprints: next to the figure they came from

![Datasheet land pattern and stencil next to the project's footprint](images/footprint-compare.png)

A near-miss footprint passes every electrical check and fails in the oven. `kh fp compare` puts the
manufacturer's drawing beside the project's footprint, with its dimensions read back from the
file (F1).

This one also shows F3. The datasheet draws 0.2 mm thermal vias, which cost extra at many board
houses, so the project uses 0.3 mm drills at the same positions. The datasheet's
stencil prints the whole exposed pad. The project prints two windows between the holes, 53 % of the
opening, because paste over an open via drains into it and leaves a void under the part.

F2 covers KiCad's library conventions (pin 1, courtyard, silkscreen clearance) and a 3D model for
each part, which the height and mating checks need.

## Placement: the part of routing you do first

![Datasheet layout example next to the placed group](images/layout-compare.png)

Mechanics come first: outline, holes, and the connectors at the positions the enclosure needs. Then
each IC and its support parts are placed as one group, after the datasheet's layout example, and
`kh pcb layout-compare` shows the two side by side (L1). The green lines are the connections
still to route.

Within a group the smallest, fastest loop wins. A switcher's input capacitor sits across VIN and
GND within 2 mm, each supply pin has a decoupling capacitor within 2 mm, and a crystal stays within
5 mm of its pins (L2). Between groups, switching parts keep 10 mm from crystals and analog
inputs (L3), and hot parts keep the same distance from what heat harms (L7). These are
distances the check measures, courtyard to courtyard or copper to copper.

The rest is about people and machines handling the board: room at the edge and under screw heads
(L4), open routing channels (L5), one assembled side when it fits (L6), and test points, fiducials
and readable marks before the tracks take the room (L8).

## Routing: the return current is half of every net

![Top copper and the ground plane beneath it](images/routing-top-and-ground.png)

*Top copper of the STM32G4 CAN devkit, and the ground plane right under it.*

Widths, clearances and net classes go into the board before the first track, so that DRC enforces
them (R0). The planes come next, because fast return current flows directly beneath its signal:
where the plane has a slot, the current goes round it and the loop radiates. The plane above
has no tracks in it, only via and pad clearances (R1). R5 measures how far each critical track
runs over a gap, and looks for a ground via next to each fast signal's layer change.

Critical nets are routed before general ones: decoupling, switch nodes, crystals, clocks and
differential pairs (R2). Its confirmation is a measurement, not an opinion. From the USB PD
supply's buck converter:

> Input loop: C7 to U2 2.27 mm (VIN) and 2.25 mm (PGND), pad centre to pin centre, all on F.Cu

Power is followed from its source to each load (R3). On a six-layer board, the review estimated that
a chip's 1.1 V supply lost 45 to 80 mV in thin tracks. The agent asked, the user agreed to a
pour, and the estimate fell to about 4 mV.

Then the general signals, short, straight and with few vias (R4), and the pours, stitching and cleanup (R6).
R7 checks DRC, completion and schematic parity. R8 checks the declared
[operating limits](projects.md#operating-limits) against the solved load cases.

## Fab: look at what the house receives

![The STM32G4 CAN devkit's Gerber files drawn as the finished board, top side](../examples/stm32g4-can-devkit/fab/stm32g4_can_devkit-top.png)

![The same, bottom side](../examples/stm32g4-can-devkit/fab/stm32g4_can_devkit-bottom.png)

The board file isn't what gets made. `kh pcb fab` writes the Gerbers, drill files, BOM and placement
file from a clean board, and `--verify` remakes them and compares (M1). It then draws both sides
from the Gerbers themselves, as above. The agent looks at them, and at the
house's own preview, for the outline, holes, mask, pin 1 marks and each part's rotation (M2): a part
turned by 90 degrees passes every other check.

## All rules at a glance

| Stage | Rules |
|---|---|
| process | P1 every part from its datasheet · P2 ask, don't assume · P3 KiCad files are the only source |
| schematic | S1 stock symbols first · S2 readable sheets · S3 ERC clean, rated, footprinted, nets named · S4 rated for the worst case · S5 one drawing style on every sheet · S6 notes say what the drawing can't |
| footprints | F1 stock or manufacturer land pattern, compared with its figure · F2 KLC and 3D models · F3 pads sized for manufacture · F4 feasibility before placement |
| placement | L1 mechanics first, ICs as their layout example · L2 support parts at their pins, smallest loop first · L3 zones along the signal flow, noise kept apart · L4 room to make it (edge, holes, spacing, rotation) · L5 neat groups, open channels · L6 top side first · L7 heat spread out · L8 test access, fiducials and silkscreen · L9 required probe access |
| routing | R0 rules before routing · R1 return paths by domain · R2 critical nets first, each as its datasheet says · R3 power from its source out, sized for its current · R4 direct, straight routes and controlled transitions · R5 return paths unbroken · R6 pours, stitching and cleanup · R7 routed, clean and reported · R8 meet declared operating limits |
| fab | M1 manufacturing files from a clean board, by kicad-harness · M2 look at the files the house receives · M3 assembly variant |
