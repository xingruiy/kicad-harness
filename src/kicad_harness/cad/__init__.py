"""Simple 3D part models with FreeCAD, for parts KiCad has no model for.

Runs inside FreeCAD's Python only: `kh cad run my_models.py` starts freecadcmd with
kicad-harness importable.  Shapes are given in footprint coordinates (x right, y down, z up
from the board top) and turned into model coordinates (y up) here, so the model lines up
with the footprint it is drawn for; read pin positions from the .kicad_mod with
kicad_harness.footprint.read_footprint().

    from kicad_harness.cad import bx, cyl_z, write, BLACK, METAL
    parts = [(bx(-2, 2, -1.5, 1.5, 0, 0.9), BLACK)]
    write('library/my.3dshapes/MyPart', parts)       # MyPart.step + MyPart.wrl
"""
import math
import os

try:
    import FreeCAD as App
    import Part
except ImportError as e:            # pragma: no cover - only inside FreeCAD
    raise ImportError('kicad_harness.cad needs FreeCAD: run the script with `kh cad run`') \
        from e

V = App.Vector

# colours (r, g, b), 0..1
YELLOW = (0.93, 0.72, 0.10)
GOLD = (0.86, 0.68, 0.25)
BLACK = (0.08, 0.08, 0.09)
BODY_BLACK = (0.15, 0.15, 0.15)
GREY = (0.35, 0.35, 0.38)
METAL = (0.78, 0.79, 0.82)
ALU = (0.70, 0.72, 0.76)
CERAMIC = (0.90, 0.88, 0.82)
SILVER = (0.85, 0.85, 0.87)
PCB_GREEN = (0.08, 0.33, 0.20)
BLUE = (0.10, 0.25, 0.65)


# ------------------------------------------------------------------ shapes
def bx(x0, x1, y0, y1, z0, z1):
    """Box between the given footprint coordinates."""
    ya, yb = sorted((-y0, -y1))
    return Part.makeBox(x1 - x0, yb - ya, z1 - z0, V(x0, ya, z0))


def cyl_z(x, y, r, z0, z1):
    """Vertical cylinder (a pin, a standoff)."""
    return Part.makeCylinder(r, z1 - z0, V(x, -y, z0), V(0, 0, 1))


def cyl_y(x, z, r, y0, y1):
    """Cylinder along the footprint y axis, from y0 to y1."""
    ya, yb = sorted((-y0, -y1))
    return Part.makeCylinder(r, yb - ya, V(x, ya, z), V(0, 1, 0))


def cyl_x(y, z, r, x0, x1):
    """Cylinder along the footprint x axis, from x0 to x1."""
    return Part.makeCylinder(r, x1 - x0, V(x0, -y, z), V(1, 0, 0))


def prism_y(pts_xz, y0, y1):
    """Extrude a closed (x, z) polygon along footprint y from y0 to y1 (a bent lead, a
    connector profile)."""
    ya, yb = sorted((-y0, -y1))
    w = Part.makePolygon([V(x, ya, z) for x, z in pts_xz] + [V(pts_xz[0][0], ya, pts_xz[0][1])])
    return Part.Face(w).extrude(V(0, yb - ya, 0))


def prism_x(pts_yz, x0, x1):
    """Extrude a closed (y, z) polygon along footprint x from x0 to x1."""
    w = Part.makePolygon([V(x0, -y, z) for y, z in pts_yz] + [V(x0, -pts_yz[0][0], pts_yz[0][1])])
    return Part.Face(w).extrude(V(x1 - x0, 0, 0))


def hexagon(x, y, af, z0, z1):
    """Hex prism, af across flats (a nut, a hex standoff)."""
    r = af / math.sqrt(3)
    pts = [V(x + r * math.cos(math.radians(60 * k)), -y + r * math.sin(math.radians(60 * k)), z0)
           for k in range(6)]
    return Part.Face(Part.makePolygon(pts + [pts[0]])).extrude(V(0, 0, z1 - z0))


def rounded_slab(x0, x1, y0, y1, z0, z1, r):
    """Box with its vertical edges filleted by r."""
    b = bx(x0, x1, y0, y1, z0, z1)
    edges = [e for e in b.Edges if abs(e.Vertexes[0].Point.z - e.Vertexes[1].Point.z) > 1e-6]
    return b.makeFillet(r, edges)


def chamfer_top(shape, d):
    """Chamfer the top edges (a pin-1 bevel, a package edge)."""
    zmax = shape.BoundBox.ZMax
    edges = [e for e in shape.Edges if all(abs(v.Point.z - zmax) < 1e-6 for v in e.Vertexes)]
    return shape.makeChamfer(d, edges)


# ------------------------------------------------------------------ output
def write(path_noext, parts, tolerance=0.05, note='drawn with kicad_harness.cad'):
    """parts: [(shape, rgb)] -> <path>.step (mm) and a coloured <path>.wrl (0.1 inch, as
    KiCad's 3D viewer expects).  Returns the two paths."""
    os.makedirs(os.path.dirname(os.path.abspath(path_noext)), exist_ok=True)
    Part.makeCompound([s for s, _ in parts]).exportStep(path_noext + '.step')
    k = 1 / 2.54
    out = ['#VRML V2.0 utf8', f'# {note}']
    for shape, rgb in parts:
        pts, tris = shape.tessellate(tolerance)
        if not tris:
            continue
        r, g, b = rgb
        out.append('Shape { appearance Appearance { material Material { '
                   f'diffuseColor {r:.3f} {g:.3f} {b:.3f} specularColor 0.25 0.25 0.25 '
                   'shininess 0.3 } }')
        out.append(' geometry IndexedFaceSet { creaseAngle 0.5 coord Coordinate { point [')
        out.append(','.join(f'{p.x * k:.5f} {p.y * k:.5f} {p.z * k:.5f}' for p in pts))
        out.append('] } coordIndex [')
        out.append(','.join(f'{a},{b_},{c},-1' for a, b_, c in tris))
        out.append('] } }')
    with open(path_noext + '.wrl', 'w') as f:
        f.write('\n'.join(out) + '\n')
    return path_noext + '.step', path_noext + '.wrl'
