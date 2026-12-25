"""The copper of a routed board, read from its file (no KiCad): tracks, vias, pads and
zone fills per net and layer, how they join, and paths through them.  The routing checks
(rules R0 - R7) measure the board with it, as the file stands; coordinates are the
file's (page mm, y down).

    from kicad_harness.pcb.routes import Copper
    cu = Copper.read('my_board.kicad_pcb')
    cu.layers                          # ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu']
    g = cu.net('/+3V3')                # NetCopper: its items and how they join
    g.path(g.pad_nodes('U1', '2'), g.pad_nodes('C2', '1'))   # (cost, [node ids]) or None

Two items of a net join where their copper touches on a layer they share: a via or a
plated hole on every layer it spans, a zone through its filled polygons (each one island).
KiCad joins by anchors (track ends, pad and via centres), so a track crossing another
without ending on it joins here and not there: a measurement, not DRC.
"""
import heapq
import math
from dataclasses import dataclass, field
from functools import cached_property

import shapely
from shapely.affinity import rotate
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from ..sexpr import find, find_all, footprint_at, parse

ARC_STEP = 10.0             # degrees between the points an arc is drawn with


def arc_points(a, m, b, step=ARC_STEP):
    """Points along the circular arc from a through m to b."""
    (ax, ay), (mx, my), (bx, by) = a, m, b
    d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if abs(d) < 1e-12:
        return [a, b]
    a2, m2, b2 = ax * ax + ay * ay, mx * mx + my * my, bx * bx + by * by
    ux = (a2 * (my - by) + m2 * (by - ay) + b2 * (ay - my)) / d
    uy = (a2 * (bx - mx) + m2 * (ax - bx) + b2 * (mx - ax)) / d
    r = math.dist((ux, uy), a)
    t0, tm, t1 = (math.atan2(p[1] - uy, p[0] - ux) for p in (a, m, b))
    sweep = (t1 - t0) % (2 * math.pi)
    if (tm - t0) % (2 * math.pi) > sweep:
        sweep -= 2 * math.pi
    n = max(2, int(abs(math.degrees(sweep)) / step))
    return [(ux + r * math.cos(t0 + sweep * k / n), uy + r * math.sin(t0 + sweep * k / n))
            for k in range(n + 1)]


def _xy(node, key):
    n = find(node, key)
    return (float(n[1]), float(n[2])) if n else None


def copper_order(names):
    """Copper layer names in stack order: F.Cu, In1.Cu, In2.Cu, ..., B.Cu."""
    def key(n):
        if n == 'F.Cu':
            return -1
        if n == 'B.Cu':
            return 10 ** 6
        digits = ''.join(c for c in n if c.isdigit())
        return int(digits) if digits else 10 ** 5
    return sorted(dict.fromkeys(names), key=key)


@dataclass
class Track:
    net: str
    layer: str
    a: tuple
    b: tuple
    width: float
    mid: tuple = None          # an arc's middle point
    uuid: str = ''

    @cached_property
    def points(self):
        return arc_points(self.a, self.mid, self.b) if self.mid else [self.a, self.b]

    @cached_property
    def line(self):
        return LineString(self.points) if self.a != self.b else Point(self.a)

    @cached_property
    def copper(self):
        return self.line.buffer(self.width / 2, 8)

    @property
    def length(self):
        return self.line.length

    def direction(self, end):
        """Unit vector from the end `end` (0: a, 1: b) into the track."""
        pts = self.points if end == 0 else self.points[::-1]
        (x0, y0), (x1, y1) = pts[0], pts[1]
        n = math.hypot(x1 - x0, y1 - y0)
        return ((x1 - x0) / n, (y1 - y0) / n) if n else (0.0, 0.0)


@dataclass
class Via:
    net: str
    at: tuple
    d: float
    drill: float
    layers: tuple              # the copper layers it spans, in stack order
    uuid: str = ''

    @cached_property
    def copper(self):
        return Point(self.at).buffer(self.d / 2, 16)


@dataclass
class Pad:
    ref: str
    num: str
    net: str
    layers: tuple              # copper layers, in stack order
    shape: object              # shapely geometry, page mm
    at: tuple
    size: tuple                # (w, h) in the pad's own frame
    rot: float                 # degrees, KiCad's (counter-clockwise on screen)
    kind: str                  # 'smd', 'thru_hole', 'np_thru_hole', 'connect'
    form: str                  # 'rect', 'roundrect', 'circle', 'oval', ...
    pintype: str = ''          # 'power_in', 'power_out', 'passive', ... (Update PCB sets it)
    pinfunction: str = ''
    part: str = ''             # its footprint's UUID
    drill: float = None        # a plated hole's diameter, the smaller one of a slot

    @property
    def through(self):
        return self.kind == 'thru_hole'

    @property
    def smd(self):
        return self.kind == 'smd'

    def corners(self):
        """The pad's rectangle corners (its box for round shapes), page mm."""
        w, h = self.size
        x, y = self.at
        r = box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)
        return list(rotate(r, -self.rot, origin=(x, y)).exterior.coords)[:4]


@dataclass
class Fill:
    """One island of a zone's fill on one layer."""
    net: str
    layer: str
    geom: object
    zone: int                  # index into Copper.zones


@dataclass
class Zone:
    net: str
    layers: tuple
    outline: object            # shapely polygon, page mm
    priority: int = 0
    connect: str = 'thermal'   # 'thermal', 'solid', 'none', 'thru_hole_only'
    spoke: float = None        # thermal bridge width, mm
    name: str = ''
    rule_area: bool = False
    fills: list = field(default_factory=list)
    uuid: str = ''


def _uuid(node):
    found = find(node, 'uuid')
    return str(found[1]) if found else ''


def _drill(node):
    """The diameter in a pad's (drill ...), the smaller one of an oval hole; None without one."""
    found = [float(x) for x in (node or [])[1:] if isinstance(x, (int, float))]
    return min(found) if found else None


def _pad_shape(x, y, w, h, form, rot, rratio=0.0):
    if form == 'circle':
        g = Point(x, y).buffer(w / 2, 16)
    elif form == 'oval' and abs(w - h) > 1e-9:
        d = abs(w - h) / 2
        ends = [(x - d, y), (x + d, y)] if w > h else [(x, y - d), (x, y + d)]
        g = LineString(ends).buffer(min(w, h) / 2, 16)
    elif form == 'oval':
        g = Point(x, y).buffer(w / 2, 16)
    elif form == 'roundrect' and rratio > 0:
        r = rratio * min(w, h)
        g = box(x - w / 2 + r, y - h / 2 + r, x + w / 2 - r, y + h / 2 - r).buffer(r, 8)
    else:
        g = box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)
    return rotate(g, -rot, origin=(x, y)) if rot else g


def _polygon(pts):
    g = Polygon(pts)
    if not g.is_valid:                  # a fractured fill: holes joined by zero-width slits
        g = g.buffer(0)
    return g


class Copper:
    """Everything copper on a board file, by net."""

    def __init__(self, tree):
        self.tree = tree
        codes = {x[1]: x[2] for x in tree[1:]
                 if isinstance(x, list) and x and x[0] == 'net' and len(x) >= 3}
        self._codes = codes
        ly = find(tree, 'layers') or []
        names = [str(x[1]) for x in ly[1:] if isinstance(x, list) and len(x) > 1
                 and str(x[1]).endswith('.Cu')]
        self.layers = copper_order(names or ['F.Cu', 'B.Cu'])
        th = find(find(tree, 'general') or [], 'thickness')
        self.thickness = float(th[1]) if th else 1.6
        self.tracks, self.vias, self.pads, self.zones, self.fills = [], [], [], [], []
        self._read()

    @classmethod
    def read(cls, path):
        return cls(parse(open(path, encoding='utf-8').read()))

    # ------------------------------------------------------------ reading
    def net_of(self, node):
        n = find(node, 'net')
        if n is None or len(n) < 2:
            return ''
        v = n[2] if len(n) >= 3 else n[1]
        if isinstance(v, int):
            name = self._codes.get(v)
            if name is None:
                nn = find(node, 'net_name')
                name = str(nn[1]) if nn else ''
            return name
        return str(v)

    def _span(self, names):
        """Copper layers a layer list names ('*.Cu', 'F&B.Cu', or names), stack order."""
        out = []
        for n in names:
            n = str(n)
            if n in ('*.Cu', '*.*'):
                out += self.layers
            elif n == 'F&B.Cu':
                out += [self.layers[0], self.layers[-1]]
            elif n in self.layers:
                out.append(n)
        return tuple(L for L in self.layers if L in out)

    def _read(self):
        for x in self.tree[1:]:
            if not isinstance(x, list) or not x:
                continue
            key = str(x[0])
            if key in ('segment', 'arc'):
                layer = find(x, 'layer')
                w = find(x, 'width')
                if not layer or not w:
                    continue
                self.tracks.append(Track(self.net_of(x), str(layer[1]), _xy(x, 'start'),
                                         _xy(x, 'end'), float(w[1]),
                                         _xy(x, 'mid') if key == 'arc' else None, _uuid(x)))
            elif key == 'via':
                ly = find(x, 'layers')
                ends = [str(v) for v in ly[1:]] if ly else [self.layers[0], self.layers[-1]]
                idx = sorted(self.layers.index(v) for v in ends if v in self.layers)
                span = tuple(self.layers[idx[0]:idx[-1] + 1]) if idx else tuple(self.layers)
                size, drill = find(x, 'size'), find(x, 'drill')
                self.vias.append(Via(self.net_of(x), _xy(x, 'at'), float(size[1]),
                                     float(drill[1]) if drill else 0.0, span, _uuid(x)))
            elif key == 'footprint':
                self._footprint(x)
            elif key == 'zone':
                self._zone(x)

    def _footprint(self, fp):
        ref = next((str(p[2]) for p in find_all(fp, 'property') if p[1] == 'Reference'), '?')
        at = footprint_at(fp)
        x0, y0 = float(at[1]), float(at[2])
        a = math.radians(float(at[3]) if len(at) > 3 else 0.0)
        for p in find_all(fp, 'pad'):
            pat, size = find(p, 'at'), find(p, 'size')
            if not (pat and size) or len(p) < 4:
                continue
            px, py = float(pat[1]), float(pat[2])
            # KiCad turns a footprint counter-clockwise on screen (y down); pad angles in
            # the file already hold the footprint's
            x = x0 + px * math.cos(a) + py * math.sin(a)
            y = y0 - px * math.sin(a) + py * math.cos(a)
            w, h = float(size[1]), float(size[2])
            rot = float(pat[3]) if len(pat) > 3 else 0.0
            rr = find(p, 'roundrect_rratio')
            form = str(p[3])
            ly = find(p, 'layers')
            layers = self._span(ly[1:] if ly else [])
            if not layers:
                continue
            pt, pf = find(p, 'pintype'), find(p, 'pinfunction')
            self.pads.append(Pad(ref, str(p[1]), self.net_of(p), layers,
                                 _pad_shape(x, y, w, h, form, rot, float(rr[1]) if rr else 0.0),
                                 (x, y), (w, h), rot, str(p[2]), form,
                                 str(pt[1]) if pt else '', str(pf[1]) if pf else '', _uuid(fp),
                                 _drill(find(p, 'drill'))))

    def _zone(self, z):
        ly = find(z, 'layers') or find(z, 'layer')
        layers = self._span(ly[1:] if ly else [])
        poly = find(z, 'polygon')
        pts = [(float(q[1]), float(q[2])) for q in find_all(find(poly, 'pts') or [], 'xy')] \
            if poly else []
        if len(pts) < 3 or not layers:
            return
        cp = find(z, 'connect_pads')
        mode = 'thermal'
        if cp and len(cp) > 1 and not isinstance(cp[1], list):
            mode = {'yes': 'solid', 'no': 'none'}.get(str(cp[1]), str(cp[1]))
        fill = find(z, 'fill') or []
        bridge = find(fill, 'thermal_bridge_width')
        pr = find(z, 'priority')
        name = find(z, 'name')
        zone = Zone(self.net_of(z), layers, _polygon(pts), int(pr[1]) if pr else 0, mode,
                    float(bridge[1]) if bridge else None, str(name[1]) if name else '',
                    find(z, 'keepout') is not None, uuid=_uuid(z))
        k = len(self.zones)
        self.zones.append(zone)
        for fp in find_all(z, 'filled_polygon'):
            layer = find(fp, 'layer')
            fpts = [(float(q[1]), float(q[2])) for q in find_all(find(fp, 'pts') or [], 'xy')]
            if len(fpts) < 3:
                continue
            g = _polygon(fpts)
            if g.is_empty:
                continue
            f = Fill(zone.net, str(layer[1]) if layer else layers[0], g, k)
            zone.fills.append(f)
            self.fills.append(f)

    # ------------------------------------------------------------ queries
    @cached_property
    def nets(self):
        """Every net name on a pad, track, via or zone."""
        out = {p.net for p in self.pads} | {t.net for t in self.tracks}
        out |= {v.net for v in self.vias} | {z.net for z in self.zones if not z.rule_area}
        return sorted(out - {''})

    def pads_of(self, ref, num=None):
        return [p for p in self.pads if p.ref == ref and (num is None or p.num == num)]

    def copper_zones(self):
        return [z for z in self.zones if not z.rule_area and z.net]

    def adjacent(self, layer):
        """The copper layers next to `layer` in the stack."""
        k = self.layers.index(layer)
        return [self.layers[j] for j in (k - 1, k + 1) if 0 <= j < len(self.layers)]

    def outer(self, layer):
        return layer in (self.layers[0], self.layers[-1])

    @property
    def filled(self):
        """Whether the zones hold fills (False: none filled, or no copper zones)."""
        return bool(self.fills)

    def unfilled_zones(self):
        return [z for z in self.copper_zones() if not z.fills]

    def fill_of(self, nets, layer):
        """The union of the fills of these nets on a layer (None when there are none)."""
        gs = [f.geom for f in self.fills if f.layer == layer and f.net in nets]
        return unary_union(gs) if gs else None

    def items_on(self, layer, nets=None, skip=()):
        """[(net, geometry)] of the copper on a layer (tracks, vias, pads, fills), of the
        given nets (None: all), leaving out the nets in `skip`."""
        out = []
        ok = (lambda n: n not in skip) if nets is None else (lambda n: n in nets and n not in skip)
        out += [(t.net, t.copper) for t in self.tracks if t.layer == layer and ok(t.net)]
        out += [(v.net, v.copper) for v in self.vias if layer in v.layers and ok(v.net)]
        out += [(p.net, p.shape) for p in self.pads if layer in p.layers and ok(p.net)]
        out += [(f.net, f.geom) for f in self.fills if f.layer == layer and ok(f.net)]
        return out

    def net(self, name):
        """NetCopper of a net (cached)."""
        cache = self.__dict__.setdefault('_nets', {})
        if name not in cache:
            cache[name] = NetCopper(self, name)
        return cache[name]


class NetCopper:
    """The copper of one net and how it joins: nodes ('t', i) tracks, ('v', i) vias,
    ('p', i) pads, ('f', i) fills (indices into the Copper's lists)."""

    def __init__(self, cu, net):
        self.cu, self.name = cu, net
        self.items = {}
        self.items.update({('t', i): t for i, t in enumerate(cu.tracks) if t.net == net})
        self.items.update({('v', i): v for i, v in enumerate(cu.vias) if v.net == net})
        self.items.update({('p', i): p for i, p in enumerate(cu.pads) if p.net == net})
        self.items.update({('f', i): f for i, f in enumerate(cu.fills) if f.net == net})
        self.adj = {k: set() for k in self.items}
        for layer in cu.layers:
            keys, geoms = [], []
            for k, it in self.items.items():
                g = self.geom(k, layer)
                if g is not None:
                    keys.append(k)
                    geoms.append(g)
            if len(geoms) < 2:
                continue
            tree = shapely.STRtree(geoms)
            a, b = tree.query(geoms, predicate='intersects')
            for i, j in zip(a, b):
                if i < j:
                    self.adj[keys[i]].add(keys[j])
                    self.adj[keys[j]].add(keys[i])

    def geom(self, k, layer):
        """The copper of node k on a layer, or None when it isn't there."""
        it = self.items[k]
        kind = k[0]
        if kind == 't':
            return it.copper if it.layer == layer else None
        if kind == 'v':
            return it.copper if layer in it.layers else None
        if kind == 'p':
            return it.shape if layer in it.layers else None
        return it.geom if it.layer == layer else None

    def of(self, kind):
        return {k: v for k, v in self.items.items() if k[0] == kind}

    def pad_nodes(self, ref, num=None):
        return [k for k, p in self.of('p').items()
                if p.ref == ref and (num is None or p.num == num)]

    def islands(self, without=()):
        """[set of nodes]: the joined groups of the net's copper, nodes in `without`
        taken out."""
        skip, seen, out = set(without), set(), []
        for k in self.items:
            if k in seen or k in skip:
                continue
            group, todo = set(), [k]
            seen.add(k)
            while todo:
                n = todo.pop()
                group.add(n)
                for m in self.adj[n]:
                    if m not in seen and m not in skip:
                        seen.add(m)
                        todo.append(m)
            out.append(group)
        return out

    def joined(self, a, b, without=()):
        """Whether any node of a reaches any node of b, nodes in `without` taken out."""
        b = set(b)
        for g in self.islands(without):
            if g & set(a):
                return bool(g & b)
        return False

    def path(self, starts, goals, cost=None, allowed=None):
        """(total cost, [nodes]) of the cheapest way from any of `starts` to any of
        `goals`, or None.  cost(node): what entering it costs (default a track's length,
        0 for the rest); allowed(node): whether the path may pass through it (start and
        goal nodes always may)."""
        goals = set(goals)
        if cost is None:
            cost = self.length_cost
        best, prev, heap = {}, {}, []
        for s in starts:
            c = cost(s)
            if c < best.get(s, math.inf):
                best[s] = c
                prev[s] = None
                heapq.heappush(heap, (c, s))
        while heap:
            c, n = heapq.heappop(heap)
            if c > best.get(n, math.inf):
                continue
            if n in goals:
                out = []
                while n is not None:
                    out.append(n)
                    n = prev[n]
                return c, out[::-1]
            for m in self.adj[n]:
                if allowed is not None and m not in goals and not allowed(m):
                    continue
                c2 = c + cost(m)
                if c2 < best.get(m, math.inf) - 1e-12:
                    best[m] = c2
                    prev[m] = n
                    heapq.heappush(heap, (c2, m))
        return None

    def length_cost(self, k):
        return self.items[k].length if k[0] == 't' else 0.0

    def vias(self):
        return self.of('v')


def net_table(pcb, patterns=None):
    """[dict(net, cls, layers, length, vias, width_min, width_max, zones)] of a board's
    nets (those matching a KiCad wildcard in `patterns`, by full or last name; every net
    on copper when None): its class in the project file next to the board, the layers of
    its tracks, their length (mm), its vias, its narrowest and widest track and its zones.
    The rows of the routing report (rule R7)."""
    import fnmatch
    import json
    import os

    from .setup import net_class
    cu = Copper.read(pcb)
    pro = os.path.splitext(pcb)[0] + '.kicad_pro'
    pro = json.load(open(pro, encoding='utf-8')) if os.path.exists(pro) else None
    rows = []
    for net in cu.nets:
        short = net.rsplit('/', 1)[-1]
        if patterns and not any(fnmatch.fnmatchcase(net, p) or fnmatch.fnmatchcase(short, p)
                                for p in patterns):
            continue
        ts = [t for t in cu.tracks if t.net == net]
        widths = [t.width for t in ts]
        rows.append(dict(net=net, cls=(net_class(pro, net) or {}).get('name', 'Default')
                         if pro else 'Default',
                         layers=[L for L in cu.layers if any(t.layer == L for t in ts)],
                         length=round(sum(t.length for t in ts), 3),
                         vias=sum(1 for v in cu.vias if v.net == net),
                         width_min=min(widths) if widths else None,
                         width_max=max(widths) if widths else None,
                         zones=sum(1 for z in cu.copper_zones() if z.net == net)))
    return rows
