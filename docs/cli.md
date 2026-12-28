# Using it by hand

The same commands work by hand, without an agent:

```sh
kh build my-board --script - < build.py  # a new project from one program, checked
kh init my-board --name my_board         # or an empty one, to draw in KiCad
kh init .                                # or adopt the KiCad project already here
kh rules --brief                         # the rulebook
kh check my-board --stage schematic      # ERC, ratings, stock symbols, named nets, ...
kh sch render my-board/my_board.kicad_sch -o my-board/docs/schematics
kh sch bom my-board/my_board.kicad_sch -o my-board/docs/bom.md    # or CSV, to a .csv file
kh fp compare - < fp_compare.yaml        # footprints next to datasheet figures (in my-board)
kh pcb layout-compare my-board --figures figures.yaml -o my-board/docs/layout
kh edit my-board --script - --dry-run --json < edit.py     # what a change would do
kh trials my-board --candidates moves.json --json          # compare moves on saved copies
kh pcb sync my-board --dry-run --json    # what the board lacks of its schematic
kh pcb straighten my-board --dry-run     # tracks with bends to spare, and the straighter way
kh pcb necks my-board/my_board.kicad_pcb          # neck-down rules, after changing net classes
kh pcb nets my-board/my_board.kicad_pcb           # each net's class, length, vias, widths
kh pcb power my-board -o maps                     # load cases: drop, loss, busy vias, heat
kh check my-board --stage routing                 # planes, critical nets, power, return paths
kh pcb render my-board/my_board.kicad_pcb -o my-board/docs/3d/iso.png
kh pcb fab my-board                      # Gerbers, drill, zip, BOM, placement in my-board/fab
kh pcb plot my-board/fab/gerbers -o bottom.png --side bottom   # the files, not the board
kh check my-board --stage fab           # DRC, files current, part numbers
kh test-plan my-board --json > plan.json           # expected ranges and open risks
kh validate my-board --results results.json --json > report.json
```

See [engineering review](engineering.md) for the trial and test result formats.
Keep the input and output reports outside the design folder.

`kh schema project|placement|fp-compare|layout-compare` prints the JSON Schema of
`kicad-harness.toml`, of what `ctx.place()` takes and of what the two comparisons read.
Worked examples are in [skill/examples](../src/kicad_harness/skill/examples). Library
recipes are in [skill/api.md](../src/kicad_harness/skill/api.md).

```python
from kicad_harness.footprint import quad_pins, exposed_pad, mirror4, footprint
pads = quad_pins(6, 0.5, 3.825, 0.58, 0.24)
pads += exposed_pad('25', 2.7, 2.7, [(0, 0), (1.1, 0), (-1.1, 0), (0, 1.1), (0, -1.1)],
                    mirror4([(0.25, 0.25, 1.288, 1.288)]))
footprint('My_QFN-24', 'QFN-24 (DocID p.53)', 'QFN-24', 4, 4, pads, opening=(2.7, 2.7),
          out='library/my.pretty', generator='gen_footprints')
```
