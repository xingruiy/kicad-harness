# Engineering review of a KiCad design

## Start from the design intent

Record the revision, intended use, operating limits, fault cases, assembly variant,
stack-up, fabricator, and unresolved decisions. Trace requirements to project notes,
component ordering codes and datasheet revisions, mechanical drawings, interface
specifications and process capabilities. Flag missing evidence. Never use a nominal
rulebook dimension as proof of compliance.

Run `kh review --through routing --json` for a routed board. Select an earlier stage
for a partial design or `fab` for a release package. The output covers all earlier
gates even when the project has no saved progress. A blocked gate may reflect missing
evidence, missing tools or a real defect. Distinguish them in the report.

1. Read `blockers`, then `check.findings` including warnings, ignored tests and waivers.
   Inspect `check.coverage` per checker. A rule can run one check and skip another.
   A model that guessed the net class, rail voltage or current distribution needs review.
2. Check `evidence` against the current files and `check.confirm` status. Confirmations
   are records made by a reviewer. Verify the referenced source, units and margin.
   Inspect broad waivers, KiCad exclusions and changes to limits against the baseline.
3. Independently trace at least the highest-risk path in each applicable category
   below. Report unsupported analysis and validation still needed. Do not mark a
   review complete on the basis of zero errors.

## What to inspect

| Area | Evidence to collect |
|---|---|
| Power and protection | Trace every source to loads and back, including reverse paths, sequencing, inrush, faults, brownout and back-power through I/O. Check tolerances, derating, protection ratings, bias, startup and thermal margin. |
| Connectivity | Compare intended pins, supply domains, exposed pads, no-connects, interface levels, pulls, programming and reset states with the schematic, ERC and board parity. Check connector numbering from the mating side. |
| Footprints and mechanics | Overlay the exact package variant. Check pin one, polarity, holes, mask, paste and thermal pad. Verify height, mounting hardware, cable access and enclosure tolerances from actual drawings. |
| Placement and routing | Trace high di/dt loops, decoupling and feedback, then clock and pair paths. Inspect filled reference copper under each segment, transitions and crossings. Check impedance, delay, skew and stubs against edge rate and the interface specification. |
| Power copper | Bound steady and transient drop including return, via plating, necks and contacts. Check actual temperature and load sharing. R3's path estimate covers tracks and vias. Declared load cases also use a distributed DC model of pours, pads, tracks and vias. Check which cases ran and what the model omits. |
| Thermal margin | Read `thermal` on the `load_cases` row of `check.coverage`. Compare the steady board estimate with the declared limit. Check ambient temperature, cooling per side, component losses and the hottest location. Flag missing cases and limits. Verify component junction temperatures and transient heating separately. |
| Operating limits | Read `requirements` on the R8 `operating_limits` row. Match each ID, source and revision to the design brief. Check both loaded voltage bounds, the return path and losses outside copper. Report missing evidence, failed limits, waivers and manual decisions separately. |
| Safety and isolation | Identify the applicable product requirements. Document working and transient voltage, material group, pollution degree, altitude and insulation type. Measure through air and along surfaces around slots, screws, heatsinks and enclosure. Require qualified review where applicable. |
| Assembly and test | Check placement side, DNP and variants, rotation convention, polarity, fiducials, access for probes and rework. Define current-limited bring-up, expected rail and reset readings, test points, acceptance limits and any EMC or thermal testing needed. |
| Release | Run `kh pcb fab --verify` with the actual order settings. Inspect the final plots, drills, BOM, placement and vendor preview, including cutouts and bottom-side rotation. Record the exact upload revision. Keep ordering separate from review. |

Before placement, inspect F4 for the rail load list, fitted height and supplier
stack-up basis. Reconcile conflicts with the design owner. For R8 report both the
base and limiting operating corner. Check actual fixture access even when L9 passes.
Compare M3 with the intended assembly order. Export pending prototype work with
`kh test-plan --json`. Compare external results with `kh validate` against the same
revision, including missing tools, test changes and unresolved investigations.

## Report

Lead with potential injury, equipment damage, nonfunction and failures that prevent
manufacture. Separate those from uncertain risks, missing evidence and style suggestions.
For each finding give the rule, net or reference, file and layer or coordinates, measured
value, required limit with source, consequence, proposed change and verification step.
State which checks ran, what remains unknown and what still needs human sign-off.
When authorized to edit, compare the same inputs and checks before and after each
change. Inspect the netlist, board diff, exclusions, locked items and manufacturing
outputs for regressions.

## Reference points

- [KiCad 10 CLI](https://docs.kicad.org/10.0/en/cli/cli.html) and
  [PCB Editor](https://docs.kicad.org/10.0/en/pcbnew/pcbnew.html) describe DRC, refills,
  exclusions and disabled checks.
- [IPC-2152 scope](https://www.ipc.org/TOC/IPC-2152.pdf) and
  [current and temperature considerations](https://www.ipc.org/system/files/technical_resource/E7%26S22_03.pdf)
  explain why stack-up and allowable temperature rise matter.
- [High-speed interface layout guidance, section 2](https://www.ti.com/lit/an/spraar7j/spraar7j.pdf)
  illustrates return discontinuities. Apply the actual device and interface specifications.
- [IEC 60664-1 scope](https://webstore.iec.ch/en/publication/107319) describes insulation
  coordination within its stated scope. Establish the governing product standard and
  edition for the application.
