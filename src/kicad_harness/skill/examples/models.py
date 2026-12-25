"""Example 3D model script.  Run it in the project folder with `kh cad run
/somewhere/else/models.py`: the .step file is what the project keeps, not this script.

Draws a simple through-hole connector body at nominal height, with its pins read from the
footprint so the model lines up with it."""
import os

from kicad_harness.cad import BLACK, GOLD, bx, cyl_z, write
from kicad_harness.footprint import read_footprint

LIB = 'library'
NAME = 'WirePads_1x03_P2.00mm_Drill0.7mm'

fp = read_footprint(os.path.join(LIB, 'my_board.pretty', NAME + '.kicad_mod'))
xs = [p.x for p in fp.pads]
parts = [(bx(min(xs) - 1.2, max(xs) + 1.2, -1.5, 1.5, 0, 4.0), BLACK)]
parts += [(cyl_z(p.x, p.y, 0.25, -3.0, 3.5), GOLD) for p in fp.pads if p.drill]
print(write(os.path.join(LIB, 'my_board.3dshapes', NAME), parts))
