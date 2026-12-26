"""Current through a net's real copper, and the heat it makes (rule R3's load cases).

    from kicad_harness.pcb.power import NetGrid, heat
    from kicad_harness.pcb.routes import Copper
    cu = Copper.read('my_board.kicad_pcb')
    grid = NetGrid(cu, 'VBAT', oz=[2, 1, 1, 2])
    flow = grid.solve(60, sources=['R1'], sinks=['Q1', 'Q2.27'])
    flow.drop, flow.loss, flow.vias[0]        # V, W, the busiest ViaLoad

A net is a network of resistors: pours, pads and wide tracks as cells of a square grid on
each layer, thin tracks and via barrels one resistor each.  Steady current, no skin effect,
no inductance: it finds narrow places, crowded vias and losses, not ringing.  Cells and
points are page mm, as in routes.Copper.
"""
import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.geometry import MultiPoint, Point
from shapely.ops import unary_union

from .current import OZ_MM, PLATING, RHO

CELL = 0.2                  # mm, the grid of a net's copper
CELLS = 400_000             # over all layers at most: a large board gets a coarser grid
WIDE = 3                    # cells across: a narrower track is one resistor, not cells
COPPER_C = 60.0             # degrees, the copper's temperature the losses are given at
COPPER_K = 385e-3           # W / (mm K)
BOARD_K = 0.8e-3            # W / (mm K), FR-4 along the board
HEAT_CELL = 0.5             # mm, the grid of the board's temperature


class NotJoined(ValueError):
    """A load has no copper to its source."""


def rho(celsius=COPPER_C):
    """Copper's resistivity in ohm mm at a temperature (RHO is at 20 C)."""
    return RHO * (1 + 0.0039 * (celsius - 20))


class Resistors:
    """A network whose resistors join nodes a[i] and b[i] with conductance g[i]; `extra`: each
    node's conductance to a common zero (heat to the air).  `places`: an integer row per node
    (layer, row, column).  Solved by conjugate gradients, each step corrected on coarser and
    coarser copies of the grid (multigrid): a plain step moves current by one cell."""

    def __init__(self, a, b, g, places, extra=None):
        self.a, self.b, self.g, self.n = a, b, g, len(places)
        self.extra = np.zeros(self.n) if extra is None else extra
        self.diag = np.bincount(a, g, self.n) + np.bincount(b, g, self.n) + self.extra
        self.diag[self.diag == 0] = 1.0
        self.coarse = self.inverse = None
        if self.n > 300:
            up = places.copy()
            up[:, 1:] //= 2
            up, self.up = np.unique(up, axis=0, return_inverse=True)
            self.up = self.up.ravel()
            if len(up) < 0.8 * self.n:
                p, q = self.up[a], self.up[b]
                m = p != q
                # blocks of equal voltage conduct too well: half, but for what joins layers
                flat = places[a, 0] == places[b, 0]
                g2 = np.where(flat, g / 1.8, g)[m]
                self.coarse = Resistors(p[m], q[m], g2, up,
                                        np.bincount(self.up, self.extra, len(up)))
        if self.coarse is None and self.n <= 3000:
            full = np.diag(self.extra + 1e-9 * self.diag)
            np.add.at(full, (a, a), g)
            np.add.at(full, (b, b), g)
            np.add.at(full, (a, b), -g)
            np.add.at(full, (b, a), -g)
            self.inverse = np.linalg.inv(full)

    def mul(self, x):
        y = self.g * (x[self.a] - x[self.b])
        return np.bincount(self.a, y, self.n) - np.bincount(self.b, y, self.n) + self.extra * x

    def _nearly(self, r):
        """About the solution for r: one round over the coarser grids."""
        if self.inverse is not None:
            return self.inverse @ r
        z = 0.6 * r / self.diag
        if self.coarse is None:
            return z
        left = r - self.mul(z)
        z += self.coarse._nearly(np.bincount(self.up, left, self.coarse.n))[self.up]
        return z + 0.6 * (r - self.mul(z)) / self.diag

    def solve(self, rhs, tol=1e-6, steps=5000):
        """Each node's level for the currents `rhs` into the nodes.  Without `extra` those of
        each joined part must sum to zero."""
        x = np.zeros(self.n)
        r = rhs.copy()
        goal = tol * (np.linalg.norm(rhs) or 1.0)
        z = self._nearly(r)
        p, rz = z.copy(), r @ z
        for self.steps in range(steps):
            if np.linalg.norm(r) <= goal:
                return x
            q = self.mul(p)
            k = rz / (p @ q)
            x += k * p
            r -= k * q
            z = self._nearly(r)
            rz, last = r @ z, rz
            p = z + (rz / last) * p
        raise ArithmeticError('the current distribution did not converge')


def joined_parts(n, a, b):
    """A label per node: equal for the nodes that resistors join."""
    label = np.arange(n)
    while True:
        low = np.minimum(label[a], label[b])
        new = label.copy()
        np.minimum.at(new, a, low)
        np.minimum.at(new, b, low)
        np.minimum.at(new, label[a], low)       # the whole part at once, not node by node
        np.minimum.at(new, label[b], low)
        new = new[new]
        if (new == label).all():
            return label
        label = new


@dataclass
class ViaLoad:
    at: tuple
    drill: float
    amps: float                # the most between two layers


@dataclass
class Flow:
    """One current through one net."""
    net: str
    amps: float
    drop: float                # V, from the highest source to the lowest load
    loss: float                # W in the copper
    vias: list                 # [ViaLoad], the busiest first
    density: dict              # {layer: (A / mm map, x0, y0)}, on the net's grid
    peak: dict                 # {layer: (A / mm, (x, y))}: the crowded place of each layer
    heat: list = field(repr=False, default_factory=list)     # [(x, y, W)] for heat()
    cell: float = CELL

    def scaled(self, amps):
        """The same way for another current: volts go with it, watts with its square."""
        k = amps / self.amps
        if k == 1:
            return self
        return Flow(self.net, amps, self.drop * k, self.loss * k * k,
                    [ViaLoad(v.at, v.drill, v.amps * k) for v in self.vias],
                    {la: (d * k, x, y) for la, (d, x, y) in self.density.items()},
                    {la: (p * k, at) for la, (p, at) in self.peak.items()},
                    [h * (1, 1, k * k) for h in self.heat], self.cell)


class NetGrid:
    """A net's copper as resistors; solve() sends currents through it.  `oz`: the copper
    weight of each layer, F.Cu first."""

    def __init__(self, cu, net, oz, cell=CELL, celsius=COPPER_C):
        self.cu, self.net, self.oz = cu, net, list(oz)
        self.pads = [p for p in cu.pads if p.net == net and p.layers]
        self.vias = [v for v in cu.vias if v.net == net]
        tracks = [t for t in cu.tracks if t.net == net]
        layers = cu.layers
        shapes = {}
        for layer in layers:
            gs = [f.geom for f in cu.fills if f.net == net and f.layer == layer]
            gs += [p.shape for p in self.pads if layer in p.layers]
            gs += [v.copper for v in self.vias if layer in v.layers]
            gs += [t.copper for t in tracks if t.layer == layer and t.width >= WIDE * cell - 1e-9]
            if gs:
                shapes[layer] = unary_union(gs)
        if not shapes:
            raise NotJoined(f'{net} has no copper')
        every = unary_union([shapely.box(*s.bounds) for s in shapes.values()]
                            + [t.copper for t in tracks])
        x0, y0, x1, y1 = every.bounds
        cell = max(cell, math.sqrt((x1 - x0) * (y1 - y0) * len(shapes) / CELLS))
        # the cells' centres: a pour that starts on the grid keeps its whole width
        self.cell, self.x0, self.y0 = cell, x0 + cell / 2, y0 + cell / 2
        self.shape = (int((y1 - y0) / cell) + 1, int((x1 - x0) / cell) + 1)
        xs = self.x0 + np.arange(self.shape[1]) * cell
        ys = self.y0 + np.arange(self.shape[0]) * cell
        gx, gy = np.meshgrid(xs, ys)
        self.n = 0
        self.ids, self.at = {}, []               # {layer: node of each cell or -1}
        for layer, s in shapes.items():
            shapely.prepare(s)
            on = shapely.contains_xy(s, gx, gy)
            ids = np.full(self.shape, -1)
            ids[on] = np.arange(self.n, self.n + on.sum())
            self.n += int(on.sum())
            self.at.append(np.column_stack([gx[on], gy[on]]))
            self.ids[layer] = ids
        self.points = {}                         # {(layer, x, y): node}: off the grid
        self.edges = [[], [], []]                # a, b, conductance
        self.sheet = {la: self.oz[layers.index(la)] * OZ_MM / rho(celsius) for la in layers}
        self.rho = rho(celsius)
        for layer, ids in self.ids.items():
            for p, q in ((ids[:, :-1], ids[:, 1:]), (ids[:-1], ids[1:])):
                m = (p >= 0) & (q >= 0)
                self._add(p[m], q[m], np.full(int(m.sum()), self.sheet[layer]))
        self._thin([t for t in tracks if t.width < WIDE * cell - 1e-9])
        self._barrels()
        self.a, self.b = (np.concatenate(x).astype(int) for x in self.edges[:2])
        self.g = np.concatenate(self.edges[2]).astype(float)
        self.at = np.vstack([*self.at, *[[k[1], k[2]] for k in self.points]])
        on = [np.full(int((ids >= 0).sum()), layers.index(la)) for la, ids in self.ids.items()]
        on = np.concatenate([*on, [layers.index(k[0]) for k in self.points]]).astype(int)
        ij = np.rint((self.at[:, ::-1] - (self.y0, self.x0)) / cell).astype(int)
        self.wires = Resistors(self.a, self.b, self.g, np.column_stack([on, ij]))
        self.part = joined_parts(self.n, self.a, self.b)

    def _add(self, a, b, g):
        for have, more in zip(self.edges, (a, b, g)):
            have.append(np.atleast_1d(more))

    def _cell(self, layer, x, y):
        """The node of the copper cell at a point, or None: the nearest one within a cell."""
        ids = self.ids.get(layer)
        if ids is None:
            return None
        i, j = (x - self.x0) / self.cell, (y - self.y0) / self.cell
        a0, b0 = math.floor(i), math.floor(j)
        near = sorted(((i - a) ** 2 + (j - b) ** 2, b, a) for a in (a0, a0 + 1)
                      for b in (b0, b0 + 1)
                      if 0 <= b < self.shape[0] and 0 <= a < self.shape[1])
        for d, b, a in near:
            if d <= 1.0 and ids[b, a] >= 0:
                return int(ids[b, a])
        return None

    def _node(self, layer, x, y):
        """The node at a point of a layer: its cell, else one of its own."""
        k = self._cell(layer, x, y)
        if k is not None:
            return k
        key = (layer, round(x, 3), round(y, 3))
        if key not in self.points:
            self.points[key] = self.n
            self.n += 1
        return self.points[key]

    def _place(self, layer, pt):
        """The node a track's end joins: that of the pad or via it stands on, else its own."""
        p = Point(pt)
        for pad in self.pads:
            if layer in pad.layers and pad.shape.distance(p) < 1e-3:
                return self._node(layer, *pad.shape.centroid.coords[0])
        for v in self.vias:
            if layer in v.layers and math.dist(v.at, pt) <= v.d / 2:
                return self._node(layer, *v.at)
        return self._node(layer, *pt)

    def _thin(self, tracks):
        """Each thin track as a resistor, cut where other tracks and vias join it."""
        ends = defaultdict(list)
        for t in tracks:
            ends[t.layer] += [t.a, t.b]
        for v in self.vias:
            for layer in v.layers:
                ends[layer].append(v.at)
        for t in tracks:
            if t.length < 1e-6:
                continue
            on = [(0.0, t.a), (t.length, t.b)]
            for p in ends[t.layer]:
                q = Point(p)
                s = t.line.project(q)
                if 1e-3 < s < t.length - 1e-3 and t.line.distance(q) <= t.width / 2:
                    on.append((s, p))
            on.sort(key=lambda x: x[0])
            g = t.width * self.sheet[t.layer]
            for (s0, p0), (s1, p1) in zip(on, on[1:]):
                a, b = self._place(t.layer, p0), self._place(t.layer, p1)
                if a != b:
                    self._add(a, b, g / max(s1 - s0, 1e-3))

    def _barrels(self):
        """Vias and plated holes: a resistor between each two layers."""
        cu, self.barrels = self.cu, []           # [(at, drill, [edge])]
        count = sum(len(x) for x in self.edges[0])
        step = cu.thickness / max(len(cu.layers) - 1, 1)
        holes = [(v.at, v.drill, v.layers) for v in self.vias]
        holes += [(p.at, p.drill or min(p.size) / 2, p.layers)
                  for p in self.pads if p.through and len(p.layers) > 1]
        for at, drill, layers in holes:
            mine = []
            area = math.pi * max(drill - PLATING, PLATING) * PLATING
            for la, lb in zip(layers, layers[1:]):
                far = (cu.layers.index(lb) - cu.layers.index(la)) * step
                self._add(self._node(la, *at), self._node(lb, *at), area / (self.rho * far))
                mine.append(count)
                count += 1
            self.barrels.append((at, drill, mine))

    # -------------------------------------------------------------- currents
    def terminal(self, name):
        """The nodes of a part's pads on the net ('Q1'), or of one pad ('Q1.3')."""
        ref, _, num = name.partition('.')
        pads = [p for p in self.pads if p.ref == ref and (not num or p.num == num)]
        if not pads:
            raise NotJoined(f'{name} has no pad on {self.net}')
        out = set()
        for p in pads:
            layer = p.layers[0]
            x0, y0, x1, y1 = p.shape.bounds
            i = np.arange(max(int((x0 - self.x0) / self.cell), 0),
                          min(int((x1 - self.x0) / self.cell) + 2, self.shape[1]))
            j = np.arange(max(int((y0 - self.y0) / self.cell), 0),
                          min(int((y1 - self.y0) / self.cell) + 2, self.shape[0]))
            gi, gj = np.meshgrid(i, j)
            on = shapely.contains_xy(p.shape, self.x0 + gi * self.cell, self.y0 + gj * self.cell)
            found = [int(k) for k in self.ids[layer][gj[on], gi[on]] if k >= 0]
            out.update(found or [self._pad_node(layer, p)])
        return np.array(sorted(out))

    def _pad_node(self, layer, pad):
        k = self._cell(layer, *pad.shape.centroid.coords[0])
        if k is None:
            raise NotJoined(f'{pad.ref}.{pad.num} joins no copper of {self.net}')
        return k

    def solve(self, amps, sources, sinks):
        """The Flow of `amps` in at the sources and out at the sinks, shared alike by the
        parts of each side.  NotJoined when copper is missing between them."""
        rhs = np.zeros(self.n)
        ends = []
        for names, sign in ((sources, 1), (sinks, -1)):
            nodes = [self.terminal(x) for x in names]
            for k in nodes:
                rhs[k] += sign * amps / len(names) / len(k)
            ends.append(nodes)
        home = self.part[ends[0][0][0]]
        for name, k in zip([*sources, *sinks], ends[0] + ends[1]):
            if (self.part[k] != home).any():
                raise NotJoined(f'{self.net}: no copper joins {name} to {sources[0]}')
        v = self.wires.solve(rhs)
        i = self.g * (v[self.a] - v[self.b])
        watts = i * i / self.g
        vias = sorted((ViaLoad(at, d, float(np.abs(i[e]).max())) for at, d, e in self.barrels
                       if e), key=lambda x: -x.amps)
        density, peak = self._density(i)
        mid = (self.at[self.a] + self.at[self.b]) / 2
        return Flow(self.net, amps, float(max(v[k].mean() for k in ends[0])
                                          - min(v[k].mean() for k in ends[1])),
                    float(watts.sum()), vias, density, peak,
                    [np.column_stack([mid, watts])], self.cell)

    def _density(self, i):
        """The current past each cell in A per mm of width.  The peak is the level that a
        thousandth of the layer's copper exceeds: one cell at a corner says little."""
        maps, peaks, k = {}, {}, 0
        for layer, ids in self.ids.items():
            parts = []
            for axis in (1, 0):
                p, q = (ids[:, :-1], ids[:, 1:]) if axis else (ids[:-1], ids[1:])
                m = (p >= 0) & (q >= 0)
                flow = np.zeros(p.shape)
                n = int(m.sum())
                flow[m] = i[k:k + n]
                k += n
                both = np.zeros(ids.shape)
                if axis:
                    both[:, :-1] += flow / 2
                    both[:, 1:] += flow / 2
                else:
                    both[:-1] += flow / 2
                    both[1:] += flow / 2
                parts.append(both)
            d = np.hypot(*parts) / self.cell
            d[ids < 0] = np.nan
            maps[layer] = (d, self.x0, self.y0)
            have = np.sort(d[ids >= 0])
            level = float(have[max(len(have) - 1 - len(have) // 1000, 0)])
            j, c = np.argwhere(np.nan_to_num(d) >= level)[0]
            peaks[layer] = (level, (float(self.x0 + c * self.cell),
                                    float(self.y0 + j * self.cell)))
        return maps, peaks


# ------------------------------------------------------------------ heat
@dataclass
class Heat:
    """The board's steady temperature."""
    rise: object               # K over the air: a map, nan off the board
    x0: float
    y0: float
    cell: float
    watts: float

    @property
    def most(self):
        return float(np.nanmax(self.rise))

    @property
    def where(self):
        j, i = np.unravel_index(np.nanargmax(self.rise), self.rise.shape)
        return float(self.x0 + i * self.cell), float(self.y0 + j * self.cell)

    def at(self, shape):
        """The highest rise under a part (a shapely shape, page mm)."""
        x0, y0, x1, y1 = shape.bounds
        i0, i1 = (int(round((x - self.x0) / self.cell)) for x in (x0, x1))
        j0, j1 = (int(round((y - self.y0) / self.cell)) for y in (y0, y1))
        return float(np.nanmax(self.rise[max(j0, 0):j1 + 1, max(i0, 0):i1 + 1]))


def footprint_area(cu, ref):
    """The hull of a part's pads: where its heat goes into the board."""
    pts = [q for p in cu.pads if p.ref == ref for q in p.corners()]
    if not pts:
        raise NotJoined(f'{ref} has no copper pads on the board')
    return MultiPoint(pts).convex_hull.buffer(HEAT_CELL / 2)


def heat(cu, outline, oz, flows=(), parts=None, cooling=10.0, cell=HEAT_CELL):
    """The Heat of a board (its outline a shapely polygon) from the losses in its copper
    (`flows`) and in its `parts` ({ref: W}).  The board is one sheet that spreads heat in its
    copper and gives it to the air from both sides at `cooling` W/(m2 K): some 10 in still
    air, radiation included, 30 to 60 in a stream.  All of a part's heat goes into the
    board.  A part's own rise over the board comes on top."""
    x0, y0, x1, y1 = outline.bounds
    shape = (int((y1 - y0) / cell) + 1, int((x1 - x0) / cell) + 1)
    x0, y0 = x0 + cell / 2, y0 + cell / 2
    gx, gy = np.meshgrid(x0 + np.arange(shape[1]) * cell, y0 + np.arange(shape[0]) * cell)
    shapely.prepare(outline)
    on = shapely.contains_xy(outline, gx, gy)
    ids = np.full(shape, -1)
    ids[on] = np.arange(on.sum())
    k = np.full(shape, BOARD_K * cu.thickness)
    for layer, w in zip(cu.layers, oz):
        s = unary_union([g for _, g in cu.items_on(layer)])
        if not s.is_empty:
            shapely.prepare(s)
            k += shapely.contains_xy(s, gx, gy) * COPPER_K * w * OZ_MM
    q = np.zeros(shape)

    def put(x, y, w):
        i = np.clip(np.rint((x - x0) / cell).astype(int), 0, shape[1] - 1)
        j = np.clip(np.rint((y - y0) / cell).astype(int), 0, shape[0] - 1)
        np.add.at(q, (j, i), w)
    for f in flows:
        for h in f.heat:
            put(h[:, 0], h[:, 1], h[:, 2])
    for ref, w in (parts or {}).items():
        under = shapely.contains_xy(footprint_area(cu, ref), gx, gy) & on
        if not under.any():
            raise NotJoined(f'{ref} stands off the board')
        q[under] += w / under.sum()
    total = float(q.sum())
    if (~on & (q > 0)).any():                    # rounding at the edge: to the nearest cell
        q[on] *= total / q[on].sum()
    a, b, g = [], [], []
    for (p, r), (kp, kr) in (((ids[:, :-1], ids[:, 1:]), (k[:, :-1], k[:, 1:])),
                             ((ids[:-1], ids[1:]), (k[:-1], k[1:]))):
        m = (p >= 0) & (r >= 0)
        a.append(p[m])
        b.append(r[m])
        g.append(2 / (1 / kp[m] + 1 / kr[m]))
    air = np.full(int(on.sum()), 2 * cooling * 1e-6 * cell * cell)
    j, i = np.nonzero(on)
    t = Resistors(np.concatenate(a), np.concatenate(b), np.concatenate(g),
                  np.column_stack([0 * i, j, i]), air).solve(q[on])
    rise = np.full(shape, np.nan)
    rise[on] = t
    return Heat(rise, x0, y0, cell, total)


# ------------------------------------------------------------------ load cases
@dataclass
class CaseResult:
    case: object                                  # intent.LoadCase
    flows: list                                   # a Flow per path, None where one failed
    problems: list                                # what kept a path from being solved
    heat: object = None                           # Heat, for a steady case with a cooling


def solve_cases(cu, cases, oz, outline=None, cooling=None):
    """[CaseResult] of the load cases of [intent] (intent.LoadCase), each net's grid built
    once."""
    grids, solved, out = {}, {}, []
    for case in cases:
        flows, problems = [], []
        for p in case.paths:
            try:
                if p.net not in grids:
                    grids[p.net] = NetGrid(cu, p.net, oz)
                way = p.net, p.sources, p.sinks
                if way not in solved:
                    solved[way] = grids[p.net].solve(p.amps, p.sources, p.sinks)
                flows.append(solved[way].scaled(p.amps))
            except NotJoined as exc:
                flows.append(None)
                problems.append(str(exc))
        res = CaseResult(case, flows, problems)
        if case.steady and cooling and outline is not None and not problems:
            try:
                res.heat = heat(cu, outline, oz, flows, dict(case.watts), cooling)
            except NotJoined as exc:             # a part without copper pads, or off the board
                problems.append(f'no temperature: {exc}')
        out.append(res)
    return out


def draw_case(res, cu, outline, path, air=25.0, origin=(0.0, 0.0)):
    """A picture of a case: the current density of each layer over all its nets, and the
    board's temperature.  Returns the path."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    layers = [la for la in cu.layers if any(f and la in f.density and np.nanmax(
        f.density[la][0]) > 0.01 for f in res.flows)]
    n = len(layers) + (res.heat is not None)
    if not n:
        raise ValueError(f'{res.case.name}: nothing to draw')
    cols = min(n, 4)
    rows = math.ceil(n / cols)
    x0, y0, x1, y1 = outline.bounds
    fig, axes = plt.subplots(rows, cols, squeeze=False, layout='constrained',
                             figsize=(4.2 * cols, 4.2 * rows * (y1 - y0) / (x1 - x0) + 0.6))
    top = max(p for f in res.flows if f for la, (p, _) in f.peak.items() if la in layers)
    ox, oy = origin

    def show(ax, m, mx, my, cell, **kw):
        h, w = m.shape
        return ax.imshow(m, extent=(mx - ox - cell / 2, mx - ox + (w - 0.5) * cell,
                                    my - oy + (h - 0.5) * cell, my - oy - cell / 2),
                         interpolation='nearest', **kw)
    flat = axes.ravel()
    last = None
    for ax, la in zip(flat, layers):
        for f in res.flows:
            if f and la in f.density:
                last = show(ax, *f.density[la], f.cell, cmap='inferno', vmin=0, vmax=top)
        ax.set_title(la)
    if last is not None:
        fig.colorbar(last, ax=list(flat[:len(layers)]), label='A per mm of width', shrink=0.7)
    if res.heat is not None:
        ax = flat[len(layers)]
        h = res.heat
        im = show(ax, h.rise + air, h.x0, h.y0, h.cell, cmap='turbo')
        ax.set_title(f'{h.most + air:.0f} °C at most, air {air:g} °C')
        fig.colorbar(im, ax=ax, label='°C', shrink=0.7)
    for ax in flat[:n]:
        for poly in getattr(outline, 'geoms', [outline]):
            xs, ys = zip(*poly.exterior.coords)
            ax.plot([x - ox for x in xs], [y - oy for y in ys], color='0.5', lw=0.8)
        ax.set_xlim(x0 - ox - 1, x1 - ox + 1)
        ax.set_ylim(y1 - oy + 1, y0 - oy - 1)
        ax.set_aspect('equal')
    for ax in flat[n:]:
        ax.set_axis_off()
    fig.suptitle(res.case.name)
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path
