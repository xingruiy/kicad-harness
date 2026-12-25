# Making a new project in one run

`kh build` takes a Python program on standard input and publishes the KiCad project it makes:

```sh
kh build ./demo --script - <<'EOF'
from kicad_harness.symbol import Pin, ic

def build(ctx):
    ctx.settings('[intent]\ngroups = []\nzones = []\n[intent.thermal]\nhot = []')
    ctx.symbols('parts', ic('LOAD', left=[Pin('1', 'IN')], right=[Pin('2', 'OUT')]))
    lib = ctx.footprints('parts')                   # library/parts.pretty
    lib.copy_stock('Resistor_SMD:R_0603_1608Metric', 'Resistor_SMD.3dshapes/R_0603_1608Metric.step')
    sheet = ctx.schematic('Demo').root
    ...                                             # sheet.place(), sheet.wire(), sheet.label()
    nets, parts = ctx.connect()                     # schematic checks, then the netlist
    ctx.place(layers=2, outline={'size': [40, 25]}, fixed={'U1': {'at': [18, 12]}})
    ctx.route(lambda r: r.draw.track(['U1.1', 'R1.1'], '/VIN', 0.4))
EOF
```

- The schematic and footprint checks pass before anything is placed, the placement checks before
  the first track, and all of them again on a copy in another folder before the project is
  published. What `[intent]` leaves undeclared stops the build, as it fails `kh check`. That last
  check also takes KiCad's own verdict in full: ERC, DRC (once more with the zones filled anew),
  parity and every connection. `checks` in the JSON lists them.
- The target is a new folder, or one without a KiCad design. Files already in it (datasheets, a
  `kicad-harness.toml`) are used and kept. A folder with a design is refused: edit that
  one in place.
- On a failure or an interruption the target stays as it was. The work happens in a hidden folder
  beside it, `.kh-build-*`. If the process is killed, the next build in that place removes it, and
  first takes back any files the killed one had begun to publish.
- The result is the KiCad files and `kicad-harness.toml`. The program, its placement data and its
  hooks aren't kept, and no path in the project depends on where it was made.
- The program runs with your rights. The temporary folder is no sandbox: run only programs you
  trust.

The [library recipes](../src/kicad_harness/skill/api.md) list the calls, and
[build.py](../src/kicad_harness/skill/examples/build.py) is a whole program. Only a board that is
being made is placed and routed as a whole; one that exists is edited.
