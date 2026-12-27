# Projects

See [engineering review](engineering.md) for pre-placement requirements, operating
corners, test access, assembly variants and revision-specific verification.

## What is in a project

The KiCad files and one `kicad-harness.toml` are all there is to a project:

```
my-board/
  my_board.kicad_pro/.kicad_sch/.kicad_pcb, fp-lib-table, sym-lib-table
  library/             symbols, footprints and 3D models of its own
  kicad-harness.toml   settings, and under [intent] what the KiCad files can't say
```

No generator, placement data or state file belongs in it. Renders, BOMs and manufacturing files
are written only when you ask for them, and datasheets are yours to add.

## Checking an existing KiCad project

Run `kh init .` in an existing project to add only `kicad-harness.toml`. Use
`kh schema project` for the fields and `kh check . --json` for each automated rule's
result and the reasons for unavailable checks.

```toml
[project]
name = "demo"
schema_version = 1

[intent]
ground_nets = ["/supply/GND"]

[[intent.groups]]
name = "regulator"
anchor = "U1"
members = [{ref = "C1", near = ["U1.3"]}, {ref = "J1", support = false}]

[intent.nets."/supply/VIN"]
current_a = 0.8

[intent.loads]
U3 = 0.05
```

Here C1 must sit near U1 pin 3. J1 belongs to the same group without a support distance
requirement. Use full net names when short names are ambiguous. Use an explicit pattern
like `*/GND` to select multiple nets. Omit `ground_nets` for automatic detection.
`[intent.loads]` gives the most a part draws, in A, so that a track feeding only that part is not
held to the whole rail's `current_a`.

For a rail that runs in pours, `[[intent.load_cases]]` names the currents that flow at once and the
parts they run between. Rule R3 and `kh pcb power` solve the board's copper for them: the drop, the
loss, the vias that carry the most and, with `cooling_w_m2k` in `[intent.thermal]`, the temperature
of the board:

```toml
[intent.thermal]
air_c = 35
cooling_w_m2k = 40       # each side: some 10 in still air, 30 to 60 in a stream
max_board_c = 90

[[intent.load_cases]]
name = "one motor stalled"
watts = {"Q10[13]" = 1.2}
paths = [
    {net = "VBAT", amps = 25, from = ["R1"], to = ["Q101"]},
    {net = "GND", amps = 25, from = ["Q103"], to = ["J3"]},
]
```

`kh pcb power -o maps` draws each case, here the 4-in-1 motor controller at 45 A:

![Current density of each layer and the board's temperature](images/esc-4in1-20x20-power.jpg)

It is a direct-current calculation with an assumed cooling. It does not show ringing or ripple.

### Reading thermal margins

`kh review --through routing` shows steady-state board temperature estimates by load case.
For example, a predicted peak of 72 °C with an 80 °C board limit leaves 8 °C of margin.
R3 compares values before rounding. A negative margin exceeds the limit. Zero is at the
limit. Without `max_board_c` the estimate has no pass or fail verdict.

In `kh review --through routing --json`, find the row with `checker` equal to `load_cases`
in `check.coverage`. When it runs, its `thermal` array has one entry per resolved case.

| Field | Meaning |
|---|---|
| `case`, `status` | Case name and one of `estimated`, `inapplicable` (burst) or `unavailable` (see `reason`). |
| `air_c`, `cooling_w_m2k` | Ambient temperature and assumed cooling coefficient on each side. |
| `peak_c`, `peak_mm` | Estimated peak board temperature and [u, v] in mm from the outline's top left. |
| `max_board_c`, `margin_c` | Declared board limit and limit minus peak. The margin is null when either is unknown. |

Check the separate R3 intent entries for cases with unresolved nets or parts. If no cases
were declared, the checker skips. Use the estimate to select locations and conditions for
prototype measurements. Component junction temperatures need separate verification.

### Operating limits

Add `[[intent.requirements]]` entries to make a calculation mandatory at routing (R8).
Each ID must be unique. Cite the source and revision that establish the limit. Use the
exact case name and net spelling from the load case. These entries are optional in
schema 1. With none, R8 skips and R3 continues to screen the design as before.

The following synthetic example uses two paths between the same connector and load.
Replace the assumptions with bounds for your design. Merge the settings into the
corresponding tables if they already exist.

```toml
[intent.thermal]
air_c = 40
cooling_w_m2k = 12
max_board_c = 80

[intent.routing]
rail_drop_fraction = 0.02

[[intent.load_cases]]
name = "full"
watts = {U1 = 0.5}
paths = [
  {net = "VIN", amps = 1, from = ["J1.1"], to = ["U1.1"]},
  {net = "GND", amps = 1, from = ["U1.2"], to = ["J1.2"]},
]

[[intent.requirements]]
id = "TEMP"
source = "Operating limits section 1"
revision = "A"
case = "full"
kind = "thermal"

[[intent.requirements]]
id = "DROP"
source = "Operating limits section 2"
revision = "A"
case = "full"
kind = "rail_drop"
net = "VIN"
nominal_v = 5

[[intent.requirements]]
id = "SUPPLY"
source = "Operating limits section 3"
revision = "A"
case = "full"
kind = "load_voltage"
supply = "VIN"
return_net = "GND"
source_v = [4.9, 5.1]
load_v = [4.85, 5.2]
other_drop_v = [0.01, 0.05]
copper_tolerance = 0.1
```

| Kind | Method and units | Limit |
|---|---|---|
| `thermal` | `steady_state`, `degC` | Peak board temperature ≤ `thermal.max_board_c`. Requires a steady case and cooling. |
| `rail_drop` | `dc`, `V` | One path's drop ≤ `nominal_v` × explicit `routing.rail_drop_fraction`. |
| `load_voltage` | `dc`, `V` | Voltage at the load must stay within both ends of `load_v`. |

The kind supplies the defaults for `method` and `unit`. These three kinds are due at
`routing`. Other [engineering requirements](engineering.md) have their own stages.
Review the results with `kh review --through routing --json`. The
`operating_limits` entry in `check.coverage` contains `requirements`. Each entry
retains its ID, source, revision, inputs, result and signed margin. A failed limit
produces an error. A required estimate that cannot run blocks as missing evidence.
Review the original findings and any waivers separately. R2 confirmation still covers
the manual review of critical paths and goes stale if the requirements or cases change.

For loaded voltage, use one source and one load with equal currents and reversed
endpoints on distinct nets. Give source and allowable load ranges in volts, minimum
first. Bound additional contact, cable and component drops in `other_drop_v`. Bound
uncertainty in the combined copper drop as a fraction in `copper_tolerance`. An unknown
bound leaves evidence missing. Use zero only with a basis for it.

For supply plus return drop D and fractional uncertainty t, the low corner is
`source_min − D × (1 + t) − other_max`. The high corner is
`source_max − D × (1 − t) − other_min`. The margin is the smaller distance to the
two allowed limits. For example, with 10 mV of combined copper drop, the values
above give 4.839 V to 5.081 V, which misses the minimum by 11 mV. Use separate cases
for different currents. Check turn-on, transients and fault behavior separately under S4.
