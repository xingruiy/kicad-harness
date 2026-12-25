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
