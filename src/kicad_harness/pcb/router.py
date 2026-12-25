"""A grid maze router for scripted copper (a `route` hook): it finds clear paths between
pads, on the layers and at the costs the hook gives, and draws them with a Drawer.

It is a helper, not an autorouter for a whole board: lay the high-current copper (pours,
via fields, wide tracks) by hand first, then let it find the small-signal paths around
what is there, net by net in the order the hook asks.  Everything it draws is ordinary
tracks and vias; DRC is the judge.

The grid, path helpers and pair results are portable. Use ctx.router() in hooks.
The backend reads board obstacles into the grid and writes the resulting paths.
"""
import fnmatch
import math
from dataclasses import dataclass

from .grid import (
    DIRS as DIRS,
    KEEPOUT as KEEPOUT,
    NECK_COST as NECK_COST,
    NONET as NONET,
    SQUARE_COST as SQUARE_COST,
    SQUARE_PAD as SQUARE_PAD,
    Grid as Grid,
    NoRoute as NoRoute,
    Patch as Patch,
    dilate as dilate,
    shifted as shifted,
)


def _polys(g):
    """The polygons of a shapely geometry."""
    if g is None or g.is_empty:
        return []
    return [x for x in getattr(g, 'geoms', [g]) if x.geom_type == 'Polygon']


def chamfer(pts, cut, clear=None):
    """The polyline pts [(u, v)] with each corner of 90 degrees or sharper cut across, so
    that it bends by half as much twice (rule R4: 45-degree bends): the corner gives way to
    two points `cut` mm back along each leg, at most 0.45 of the shorter leg, so that a
    pad's stub keeps most of its length.  clear(a, b): whether a new segment a-b fits;
    when not, half the cut is tried, down to nothing (the corner stays)."""
    pts = [tuple(p) for p in pts]
    k = 1
    while k < len(pts) - 1:
        a, p, b = pts[k - 1], pts[k], pts[k + 1]
        la, lb = math.dist(a, p), math.dist(p, b)
        if la < 1e-9 or lb < 1e-9:
            pts.pop(k)
            continue
        d1 = ((p[0] - a[0]) / la, (p[1] - a[1]) / la)
        d2 = ((b[0] - p[0]) / lb, (b[1] - p[1]) / lb)
        turn = math.degrees(math.acos(max(-1.0, min(1.0, d1[0] * d2[0] + d1[1] * d2[1]))))
        if turn < 89.0:
            k += 1
            continue
        c = min(cut, 0.45 * min(la, lb))
        done = False
        while c > 1e-3 and not done:
            q1 = (p[0] - d1[0] * c, p[1] - d1[1] * c)
            q2 = (p[0] + d2[0] * c, p[1] + d2[1] * c)
            if clear is None or clear(q1, q2):
                pts[k:k + 1] = [q1, q2]
                done = True
            else:
                c /= 2
        k += 2 if done else 1
    return pts


def simplify(path):
    """[(L, i, j)] -> [(L, [(i, j), ...corners])] runs per layer, collinear points dropped."""
    runs = []
    for L, i, j in path:
        if not runs or runs[-1][0] != L:
            runs.append((L, [(i, j)]))
            continue
        pts = runs[-1][1]
        if len(pts) >= 2:
            (i0, j0), (i1, j1) = pts[-2], pts[-1]
            if (i1 - i0) * (j - j1) == (j1 - j0) * (i - i1):
                pts[-1] = (i, j)
                continue
        pts.append((i, j))
    return runs


@dataclass
class PairResult:
    """What Router.pair drew: tracks and vias of both nets, each line's length (mm, pad
    centre to pad centre), and the length its bumps added to the shorter one."""
    p: str
    n: str
    tracks: int
    vias: int
    length_p: float
    length_n: float
    bumps: float = 0.0

    @property
    def skew(self):
        return abs(self.length_p - self.length_n)


def class_extra(netclasses, names, clearance):
    """{net name: mm} for the nets whose net class (spec.NetClass list, KiCad's priority
    in list order; Default's for a net no other class takes) asks more clearance than
    `clearance`: the difference, which the router grows their copper by, so that what it
    draws keeps each class's clearance as KiCad's DRC does."""
    default = next((c for c in netclasses if c.name == 'Default'), None)
    out = {}
    for name in names:
        name = str(name)
        if not name or name.startswith('unconnected-'):
            continue
        c = next((c for c in netclasses if c.name != 'Default'
                  and any(fnmatch.fnmatchcase(name, pat) for pat in c.nets)), default)
        if c is not None and c.clearance > clearance + 1e-9:
            out[name] = round(c.clearance - clearance, 6)
    return out
