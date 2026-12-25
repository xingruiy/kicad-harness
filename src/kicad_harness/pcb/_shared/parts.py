"""Footprint libraries, and Part: a footprint plus its courtyard and pad offsets for each side
and rotation, in board coordinates."""
import os

from ..parts import fp_lib_table, stock_footprints
from .driver import kicad


class Libraries:
    """Where `lib:name` footprints come from: explicit paths, then the project's
    fp-lib-table, then the stock folder <stock>/<lib>.pretty."""

    def __init__(self, project_dir=None, extra=None, stock=None):
        self.paths = dict(fp_lib_table(project_dir)) if project_dir else {}
        self.paths.update(extra or {})
        self.stock = stock or stock_footprints()

    def path(self, lib):
        return self.paths.get(lib) or os.path.join(self.stock, lib + '.pretty')


SKIP_FIELDS = {'Sheetname', 'Sheetfile', 'dnp', 'Footprint', 'exclude_from_bom',
               'exclude_from_board', 'Reference', 'Value', 'Datasheet', 'Description'}


def far_side_pads(fp):
    """The footprint's pads that reach the other side of the board from it: through-hole
    pads, plated or not, and SMD pads on the far outer copper (a double-sided wire pad,
    an edge connector's back row)."""
    P = kicad()
    far = P.F_Cu if fp.IsFlipped() else P.B_Cu
    return [p for p in fp.Pads()
            if p.GetAttribute() in (P.PAD_ATTRIB_PTH, P.PAD_ATTRIB_NPTH) or p.IsOnLayer(far)]


class Part:
    """A footprint plus its pad / courtyard offsets for each (side, rotation).
    pos = (u, v, rot, side) once placed; side is 'top' or 'bot'.
    A backend adds geom(), stay(), place(), through_keepouts() and copper_rule_areas()."""

    def __init__(self, ref, fp, origin=(100.0, 50.0)):
        self.ref, self.fp, self.origin = ref, fp, tuple(origin)
        self.cache = {}
        self.thru_cache = {}
        self.pos = None

    def through(self, at=None, grow=0.25):
        """Boxes of the pads that reach the far side (far_side_pads) at `at` (default:
        where the part is), grown by grow mm."""
        u, v, rot, side = at or self.pos
        self.geom(side, rot)
        return [(b[0] + u - grow, b[1] + v - grow, b[2] + u + grow, b[3] + v + grow)
                for b in self.thru_cache[(side, rot)]]

    def box(self, at=None):
        u, v, rot, side = at or self.pos
        b, _ = self.geom(side, rot)
        return (b[0] + u, b[1] + v, b[2] + u, b[3] + v)

    def pads(self, at=None):
        u, v, rot, side = at or self.pos
        _, ps = self.geom(side, rot)
        return [(n, x + u, y + v) for n, x, y in ps]

    def mm_box(self, bb, grow=0.0):
        """A KiCad BOX2I as board (u0, v0, u1, v1), grown by grow mm."""
        P = kicad()
        x0, y0 = self.origin
        return (P.ToMM(bb.GetLeft()) - x0 - grow, P.ToMM(bb.GetTop()) - y0 - grow,
                P.ToMM(bb.GetRight()) - x0 + grow, P.ToMM(bb.GetBottom()) - y0 + grow)
