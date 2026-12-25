# Projects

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
