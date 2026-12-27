# Engineering review

Use the requirements in `kicad-harness.toml` to record the limits from a drawing,
interface specification or review. Keep the actual net classes, stack-up and geometry
in KiCad. All these declarations are optional. Each requirement needs a unique ID,
a source and its revision. `kh schema project` describes every field.

## How the checks compare with engineering practice

This comparison draws on published engineering guidance. The synthetic benchmarks
in the [roadmap](engineering-roadmap.md) measure diagnostic coverage. They do not
measure agreement with independent engineers.

| Review question | What the harness checks | What the reviewer still decides |
|---|---|---|
| Can the design be made? [Mark Harris's review checklist](https://resources.altium.com/p/pcb-design-and-review-checklist) covers fabricator constraints, the layer stack and mechanical clearance. | F4 compares named rail budgets, package IDs, height allowances, a microstrip estimate and supplier limits before placement. | Check unlisted loads, connector mating, assembly tolerances, actual drawings and supplier sign-off. |
| Will copper run too hot? [IPC-2152's scope](https://www.ipc.org/TOC/IPC-2152.pdf#page=5) links current capacity to allowable temperature rise. | R3 estimates board temperature from DC losses and cooling. R8 checks the declared cases and operating corners. | Verify local conductor and junction temperatures, transient operation and the actual enclosure. The estimate cannot certify compliance. |
| Can the assembled board be debugged? [Cadence's design-for-test guidance](https://resources.academic.cadence.com/pcb-layout/4-ways-to-make-your-pcb-debuggable-when-designing-for-test) describes test points and configurable connections. | L8 covers general test access. L9 checks specified surface probes. M3 checks population. | Review isolation options, fixture reach, test sequence and measurement setup. Capture first-article evidence separately. |

## Before placement

Run `kh review --through footprints --json` and read F4 in `check.coverage`.
These examples use synthetic values. Replace the references, full net names, limits
and sources with the design's own. Each table adds a separate obligation.

```toml
[[intent.requirements]]
id = "FIT"
source = "Enclosure drawing"
revision = "B"
kind = "package"
ref = "U1"
allowed = ["Parts:Small"]
height_mm = 1.3
clearance_mm = 1.5

[intent.loads]
U1 = 0.8

[[intent.requirements]]
id = "RAIL"
source = "Power allocation"
revision = "3"
kind = "rail_budget"
net = "/VCC"
feed = "J1"
loads = ["U1"]
capacity_a = 1.0
reserve_a = 0.1

[[intent.requirements]]
id = "DATA"
source = "Interface specification"
revision = "1"
kind = "microstrip"
net = "/DATA"
layer = "F.Cu"
reference = "In1.Cu"
target_ohm = 50
tolerance = 0.10
basis = "Supplier stack drawing, revision C"
```

Use maximum fitted height including tolerances and the minimum available clearance.
The footprint must match an allowed library ID. The rail check verifies a populated
feed and the named load references on that schematic net. It adds the specified
peak currents and reserve. Review whether the list covers every load, the peaks
coincide and the feed can actually source the current. Check dissipation, startup,
protection and failure modes separately.

For a single-ended external microstrip, prepare a board with the correct stack-up
before placement. Verify the supplier basis against the actual KiCad layers.
F4 checks the selected house's minimum width and separation for the layer count
and copper weight. It estimates bare trace impedance from net-class width `w`,
copper thickness `t`, dielectric thickness `h` and relative permittivity `er` using
[the microstrip approximation, equation 10](https://www.ti.com/lit/an/sprabi2d/sprabi2d.pdf#page=95).

```text
Z (ohm) ≈ 87 / sqrt(er + 1.41) × ln(5.98 h / (0.8 w + t))
```

This screen assumes one dielectric and a continuous adjacent reference. It cannot
verify actual return continuity, mask, etch variation, coupling, differential pairs
or the supplier's tolerances. Missing basis, geometry or supported limits leave the
check incomplete. Resolve a conflict by reviewing the target, spacing, layer choice
and fabricator together. Obtain field-solver or supplier confirmation.

## Operating corners

Attach corners to a case named by an [R8 limit](projects.md#operating-limits).
Use one change per corner to isolate its effect, or group simultaneous extremes.

```toml
[[intent.corners]]
case = "running"
name = "reduced airflow"
cooling_w_m2k = 8

[[intent.corners]]
case = "running"
name = "high load"
load_factor = 1.2
watts_factor = 1.3
air_c = 45
```

Unspecified assumptions keep their base values. R8 scales all case currents together,
scales part dissipation separately and recalculates steady heat including resistive
losses. The DC resistance model stays at its original temperature. Inspect the base
`margin`, each signed `margin_lost`, `limiting` and `worst_margin` in the requirement row.
The worst margin controls the result. A negative loss means a gain. A burst cannot
satisfy a steady-temperature obligation. Review transients separately.

## Layout trials

Save the design first. Put a JSON array like this outside the project.

```json
[
  {"name":"near","moves":[{"ref":"J1","dy_mm":-2}]},
  {"name":"far","moves":[{"ref":"J1","dy_mm":-5}],"repair":{"max_neighbor_nets":0}}
]
```

Run `kh trials . --candidates ../moves.json --json`. Positive displacements are right
and down in millimetres. Each candidate starts from the same saved snapshot. The
default is local repair with the project's search limits. A `repair` object changes
the search budget, and `false` tries the move alone. The usual edit checks enforce
locks and reject regressions. Inspect blockers, check coverage, track length, via count
and operating margins. A candidate accepted on its copy can still have pre-existing
issues. All copies are discarded. To adopt a choice, apply the same moves and repair
settings with `kh edit` and review the result.

## Access, assembly and bring-up

```toml
[[intent.requirements]]
id = "ACCESS"
source = "Fixture drawing"
revision = "2"
kind = "probe"
ref = "TP1"
pad = "1"
net = "/VCC"
face = "top"
diameter_mm = 0.5
keepout_mm = 1.0

[[intent.requirements]]
id = "BUILD"
source = "Assembly drawing"
revision = "3"
kind = "assembly"
variant = "A"
fitted = ["U1"]
omitted = ["R1"]

[[intent.requirements]]
id = "RIPPLE"
source = "Interface specification"
revision = "1"
kind = "validation"
criterion = "Limit rail ripple at the load"

[[intent.tests]]
id = "scope"
requirement = "RIPPLE"
method = "bench"
procedure = "Measure peak-to-peak ripple under the specified load and bandwidth"
probe = "ACCESS"
variant = "A"
unit = "mV"
expected = [0, 50]

[[intent.tests]]
id = "analysis"
requirement = "RIPPLE"
method = "pi"
procedure = "Evaluate peak-to-peak ripple at the load"
unit = "mV"
expected = [0, 50]
[intent.tests.solver]
tool = "Simulator"
version = "1"
model = "Supply network"
revision = "2"
settings = { steps = 20 }

[[intent.tests]]
id = "inspect"
requirement = "BUILD"
method = "manufacturing"
procedure = "Check inspection report against assembly drawing"
```

L9 screens a dedicated surface test point for net, face, mask opening, nominal tip
size, edge and same-side courtyard clearance. Confirm fixture tolerance, hole access,
neighbouring probes and actual assembly height separately. M3 checks the single active
variant's named references. Fitted parts must be populated in the schematic and
included for placement. Omitted parts must be DNP in the schematic and excluded from
placement. Review hand assembly separately.

## External evidence

Keep reports outside the project. They may contain sensitive paths and design details.

```sh
kh test-plan . --json > ../plan.json
kh validate . --results ../results.json --json > ../report.json
kh validate . --results ../new-results.json --previous ../report.json --json
```

The plan lists expected ranges, pending checks, outstanding design risks through fab,
manual decisions and waivers. An exit of 1 flags risks or a missing test plan.
A `validation` criterion requires its own test for validation to pass. Other tests may
refer directly to a design requirement. Pending tests never prevent fabrication.

For each actual result, copy that test's entire `input` object from the plan made
for the tested revision. Keep its identity, unit, method and solver configuration
unchanged. Add an `evidence` reference to the original report and one of the following.

- Use a numeric `value` for bench measurements and circuit, signal integrity (`si`)
  or power integrity (`pi`) analyses. Bounds are inclusive.
- For qualitative `manufacturing` and `investigation` checks, provide an `outcome`
  of `passed` or `failed` and a `note` describing the observation or failure cause.
  These methods also accept a numeric measurement when a range is specified.
- Give `missing_tool` with a reason when the tool was unavailable.

Supply these objects as one JSON array. The revision is a SHA-256 fingerprint of the
native source manifest, including settings. A new revision needs fresh results.
Use the exact tool, model revision and settings for each solver run. Include the
external model file digest as a setting when its contents can change independently.
The importer compares the supplied metadata. It cannot authenticate an external
report or run the instrument. Never relabel an old result with a new revision.

Validation exits 0 only with complete passing evidence, 1 for pending, stale,
mismatched or failed results, and 2 for bad input or a missing tool. Previous reports
supply comparison context only. Check added, removed and changed tests before
interpreting resolutions or regressions. Neither command records an approval.
