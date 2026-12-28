"""A grid maze router for scripted copper (a `route` hook): it finds clear paths between
pads, on the layers and at the costs the hook gives, and draws them with a Drawer.

It is a helper, not an autorouter for a whole board: lay the high-current copper (pours,
via fields, wide tracks) by hand first, then let it find the small-signal paths around
what is there, net by net in the order the hook asks.  Everything it draws is ordinary
tracks and vias; DRC is the judge.

Two layers of code:
- Grid (pcb.grid): rasters of the copper (one per layer, inflated by clearance + half the track
  width, and by clearance + the via radius), A* over them.  Pure numpy / shapely.
- Router: reads the open board into a Grid, routes pad to pad, draws tracks and vias.
"""
import fnmatch
import math
import os

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .. import pair as pr
from ..grid import (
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
from ..router import PairResult, _polys, chamfer, class_extra, simplify
from ..straight import onto, straighten


def poly_set(ps, origin, scale=1e-6):
    """A SHAPE_POLY_SET as a shapely geometry in board (u, v) mm."""
    polys = []
    for k in range(ps.OutlineCount()):
        def ring(chain):
            return [(chain.CPoint(n).x * scale - origin[0], chain.CPoint(n).y * scale - origin[1])
                    for n in range(chain.PointCount())]
        outer = ring(ps.Outline(k))
        if len(outer) < 3:
            continue
        holes = [ring(ps.Hole(k, h)) for h in range(ps.HoleCount(k))]
        polys.append(Polygon(outer, [x for x in holes if len(x) >= 3]))
    return unary_union(polys) if polys else None


class Router:
    """Routes nets on the open board through a Drawer.  `layers`: copper layer names the
    grid covers (default: every copper layer of the board); `cost`: {layer: factor} (a
    plane layer costs more, so paths keep off it); width / clearance / via: the track
    and via this router draws (one Router per width class); `neck` (region, width,
    clearance) narrows both inside a region, a BGA's escape.  With the placement data
    (`spec`, as RouteContext.router() gives it) the copper of a net whose class asks more
    clearance than `clearance` keeps that much more (class_extra), at a part where the
    custom rules neck its clearance down the neck's (neck_extra); `extra` ({name pattern:
    mm}) adds nets or overrides both."""

    def __init__(self, draw, pitch=0.1, clearance=0.2, width=0.2, via=(0.6, 0.3),
                 layers=None, cost=None, via_cost=1.5, edge=0.3, extra=None, margin=6.0,
                 hole_gap=0.25, spec=None, log=None, chamfer=2.0, neck=None):
        self.d, self.P, self.board = draw, draw.P, draw.board
        # corners of 90 degrees or more are cut back this many track widths along each leg
        # (rule R4: 45-degree bends); 0 keeps the grid's corners
        self.chamfer = chamfer
        self.spec = spec                 # the placement data (net classes for pair())
        self.log = [] if log is None else log
        cu = list(self.board.GetEnabledLayers().CuStack())
        names = [self.board.GetLayerName(lid) for lid in cu]
        self.layers = list(layers or names)
        self.lid = {n: self.board.GetLayerID(n) for n in self.layers}
        self.width, self.clearance, self.via, self.via_cost = width, clearance, via, via_cost
        self.margin = margin             # mm around the terminals a search may use
        # extra clearance around nets whose class asks more than this router's
        # clearance (the spec's net classes), and around those given ({name pattern: mm})
        nets = {str(name): ni.GetNetCode() for name, ni in self.board.GetNetsByName().items()}
        self.extra = {}
        self.pad_extra = {}              # (net code, ref) -> mm: a neck's clearance at its part
        if spec is not None and getattr(spec, 'netclasses', None):
            for name, mm in class_extra(spec.netclasses, nets, clearance).items():
                self.extra[nets[name]] = mm
            self.pad_extra = self.neck_extra(nets, clearance)
        for pat, mm in (extra or {}).items():
            for name, code in nets.items():
                if fnmatch.fnmatchcase(name, pat):
                    self.extra[code] = mm
                    self.pad_extra = {k: v for k, v in self.pad_extra.items() if k[0] != code}
        self.cost = {self.layers.index(k): v for k, v in (cost or {}).items()}
        outline = self.outline()
        u0, v0, u1, v1 = outline.bounds
        self.grid = Grid(u1, v1, self.layers, pitch, clearance, width, via[0],
                         via_drill=via[1], hole_gap=hole_gap)
        # neck: (region, width, clearance[, cost[, hole_gap]]), region a shapely polygon
        # (u, v) or a part's reference (its courtyard): inside it tracks are drawn `width`
        # wide and keep `clearance` (and `hole_gap`, default the router's, from drilled
        # holes), as the board's custom rule for a fine-pitch part allows (a BGA's
        # escape), and each step costs `cost` times more (NECK_COST), so a path leaves the
        # part there rather than cross it; outside, this router's own hold
        self.neck = None
        self.neck_hole_extra = 0.0
        if neck is not None:
            region, nw, nc = neck[:3]
            if isinstance(region, str):
                region = self.courtyard(region)
            self.neck = (region, nw, nc)
            self.grid.set_neck(region, nw, nc, neck[3] if len(neck) > 3 else NECK_COST)
            # a hole keeps hole_gap (or the neck's own, its fifth item) from copper there
            # too: the neck's smaller clearance grows it by more
            gap = neck[4] if len(neck) > 4 else hole_gap
            self.neck_hole_extra = max(0.0, gap - nc)
        # copper keeps hole_gap from a drilled hole's wall (KiCad's hole clearance), which
        # matters where no pad surrounds the hole (NPTH) or its annular ring is thin
        self.hole_extra = max(0.0, hole_gap - clearance)
        self.grid.add(NONET, None, shapely.box(-5, -5, u1 + 5, v1 + 5).difference(
            outline.buffer(-edge)))
        self.mine = {}                   # L -> bool (ny, nx): tracks this router drew
        self.pre = {}                    # (net, L) -> Patch: tracks / vias already there
        self.through = {}                # net -> Patch: its vias and plated holes
        self.known = set()               # ids of the tracks / vias in the grid
        self._grow = 0.0                 # the net being drawn: its class's extra clearance
        self.read_board()
        # the Drawer's tracks and vias up to here are on the board, read above; sync()
        # takes in the ones drawn after
        self.seen = len(getattr(draw, 'drawn', ()))

    def neck_extra(self, nets, clearance):
        """{(net code, ref): mm}: where the custom rules neck a net's clearance down inside
        a part's courtyard (the pads of a fine-pitch part are closer than its class asks),
        its pads there keep that clearance, not the class's (setup.necks, as the board's
        custom rules hold it)."""
        from ..setup import necks
        path = self.board.GetFileName()
        pro = os.path.splitext(path)[0] + '.kicad_pro'
        if not path or not os.path.exists(path) or not os.path.exists(pro):
            return {}
        found, _ = necks(path, pro)
        return {(nets[n.net], ref): max(0.0, round(n.clearance - clearance, 6))
                for n in found if n.clearance is not None and n.net in nets for ref in n.refs}

    def courtyard(self, ref):
        """A part's courtyard as a shapely polygon (u, v)."""
        fp = self.board.FindFootprintByReference(ref)
        if fp is None:
            raise KeyError(f'{ref}: not on the board')
        side = self.P.B_CrtYd if fp.GetLayer() == self.P.B_Cu else self.P.F_CrtYd
        g = poly_set(fp.GetCourtyard(side), self.d.origin)
        if g is None or g.is_empty:
            raise ValueError(f'{ref}: no courtyard')
        return g

    def widths_at(self, geom):
        """(width, clearance) a track there takes: the neck's inside the neck region."""
        if self.neck is not None and self.neck[0].contains(geom):
            return self.neck[1], self.neck[2]
        return self.width, self.clearance + self._grow

    def draw_tracks(self, uv, net, layer):
        """Tracks through uv on a layer, the neck's width inside the neck region."""
        if self.neck is None:
            return self.d.track(uv, net, self.width, layer)
        region, nw = self.neck[0], self.neck[1]
        out = []
        for a, b in zip(uv, uv[1:]):
            if math.dist(a, b) < 1e-9:
                continue
            seg = LineString([a, b])
            for geom, w in ((seg.intersection(region), nw), (seg.difference(region), self.width)):
                for piece in getattr(geom, 'geoms', [geom]):
                    if piece.geom_type == 'LineString' and piece.length > 1e-6:
                        out += self.d.track(list(piece.coords), net, w, layer)
        return out

    def outline(self):
        P = self.P
        ps = P.SHAPE_POLY_SET()
        self.board.GetBoardPolygonOutlines(ps, True)
        g = poly_set(ps, self.d.origin)
        if g is None:
            raise RuntimeError('the board has no closed Edge.Cuts outline')
        return g

    def uv(self, p):
        return self.d.uv(p)

    def read_board(self):
        """Every pad, track, via and filled zone of the board into the grid, and the rule
        areas that allow no tracks or no vias (the board's, and the ones footprints bring:
        under a module's test points, an antenna)."""
        P, g = self.P, self.grid
        err = getattr(P, 'ERROR_INSIDE', 0)
        areas = []
        for fp in self.board.GetFootprints():
            areas += list(fp.Zones())
            ref = fp.GetReference()
            for pad in fp.Pads():
                net = pad.GetNetCode() or NONET
                own = max(0.0, P.ToMM(pad.GetLocalClearance() or 0) - self.clearance)
                for name, lid in self.lid.items():
                    if pad.IsOnLayer(lid) and pad.IsOnCopperLayer():
                        ps = pad.GetEffectivePolygon(lid, err)
                        geom = poly_set(ps, self.d.origin)
                        if own and geom is not None:       # more than its net's class asks
                            more = self.pad_extra.get((net, ref), self.extra.get(net, 0.0))
                            geom = geom.buffer(max(0.0, own - more), 8)
                        g.add(net, name, self.grow(net, geom, ref))
                if pad.HasHole():
                    u, v = self.uv(pad.GetPosition())
                    r = max(P.ToMM(pad.GetDrillSize().x), P.ToMM(pad.GetDrillSize().y)) / 2
                    self.add_drill(net, u, v, 2 * r)
                    if net != NONET and pad.GetAttribute() == P.PAD_ATTRIB_PTH:
                        self.joins_layers(net, Point(u, v).buffer(r, 8))
        for t in self.board.GetTracks():
            self.add_item(t, pre=True)
        for z in self.board.Zones():
            if z.GetIsRuleArea():
                areas.append(z)
                continue
            if not z.IsFilled():
                continue
            for name, lid in self.lid.items():
                if z.IsOnLayer(lid):
                    g.add(z.GetNetCode() or NONET, name,
                          poly_set(z.GetFilledPolysList(lid), self.d.origin))
        for z in areas:
            tracks, vias = z.GetDoNotAllowTracks(), z.GetDoNotAllowVias()
            if not z.GetIsRuleArea() or not (tracks or vias):
                continue
            geom = poly_set(z.Outline(), self.d.origin)
            for name, lid in self.lid.items():
                if z.IsOnLayer(lid):
                    g.keep_out(name, geom, tracks, vias)

    def joins_layers(self, net, geom):
        """A via or plated hole of net: its copper on every layer is one piece there."""
        c = self.grid.cells(geom)
        if c is not None:
            j0, j1, i0, i1, m = c
            self.through.setdefault(net, Patch()).merge(j0, j1, i0, i1, m)

    def add_drill(self, net, u, v, d):
        """A drilled hole of diameter d: other nets' copper keeps the hole clearance from
        its wall on every layer, and new vias the hole-to-hole gap."""
        g = self.grid
        g.add(net, None, self.grow(net, Point(u, v).buffer(d / 2 + self.hole_extra, 8)))
        if self.neck is not None and self.neck_hole_extra > self.hole_extra + 1e-9:
            g.add(net, None, self.grow(net, Point(u, v).buffer(
                d / 2 + self.neck_hole_extra, 8)), kinds=('neck',))
        g.add_hole(u, v, d)

    def sync(self):
        """Take in the tracks and vias drawn on this router's Drawer since it last looked
        (by hand, or by another Router on the same Drawer: a router reads the board
        once, when it is made), so that it keeps clear of them and its net's count as
        copper to join.  Every routing call does this first.  Returns how many."""
        drawn = getattr(self.d, 'drawn', None)
        if drawn is None or self.seen >= len(drawn):
            return 0
        new = [k for k in drawn[self.seen:] if k not in self.known]
        self.seen = len(drawn)
        if not new:
            return 0
        # by id among the board's own: an item deleted since (trimmed) is gone, and its
        # Python object must not be touched
        live = {t.m_Uuid.AsString(): t for t in self.board.GetTracks()}
        n = 0
        for k in new:
            t = live.get(k)
            if t is not None:
                self.add_item(t, pre=True)
                n += 1
        return n

    def add_item(self, t, pre=False):
        P, g = self.P, self.grid
        self.known.add(t.m_Uuid.AsString())
        net = t.GetNetCode() or NONET
        if t.Type() == P.PCB_VIA_T:
            u, v = self.uv(t.GetPosition())
            line = Point(u, v)
            geom = line.buffer(P.ToMM(t.GetWidth(P.F_Cu)) / 2, 8)
            g.add(net, None, self.grow(net, geom))
            self.add_drill(net, u, v, P.ToMM(t.GetDrillValue()))
            if net != NONET:
                self.joins_layers(net, geom)
            layers = range(len(self.layers))
        else:
            name = self.board.GetLayerName(t.GetLayer())
            if name not in self.lid:
                return
            a, b = self.uv(t.GetStart()), self.uv(t.GetEnd())
            line = LineString([a, b]) if a != b else Point(a)
            geom = line.buffer(P.ToMM(t.GetWidth()) / 2, 8)
            g.add(net, name, self.grow(net, geom))
            layers = [g.li(name)]
        if pre and net != NONET:
            # where a later path may join: the via's centre, the track's centre line (a
            # path that stopped at the copper's rim would only touch it, and KiCad joins
            # a track where its end lies inside the other item)
            c = g.cells(line.buffer(0.75 * g.pitch, 8))
            if c is not None:
                j0, j1, i0, i1, m = c
                for L in layers:
                    self.pre.setdefault((net, L), Patch()).merge(j0, j1, i0, i1, m)

    def pre_terminals(self, net):
        """{(L, i, j): 0}: cells on the tracks and vias of net (drawn by hand before this
        router started, or by this router)."""
        out = {}
        blk = self.grid.blocked(net)
        for (n, L), m in self.pre.items():
            if n == net:
                for j, i in zip(*m.cells(~blk[L])):
                    out[(L, int(i), int(j))] = 0.0
        return out

    def island(self, net, seeds):
        """{(L, i, j)}: the cells of net's copper (pads, tracks, vias, filled zones) that
        are joined to the seed cells: side by side on a layer, or through a via or plated
        hole."""
        g = self.grid
        cu = [g.copper.get((net, L)) for L in range(len(g.layers))]
        thru = self.through.get(net)
        todo = [k for k in seeds if cu[k[0]] is not None and cu[k[0]].at(k[2], k[1])]
        seen = set(todo)
        while todo:
            L, i, j = todo.pop()
            nxt = [(L, i + di, j + dj) for di, dj in DIRS]
            if thru is not None and thru.at(j, i):
                nxt += [(M, i, j) for M in range(len(cu)) if M != L]
            for k in nxt:
                M, a, b = k
                if (k not in seen and 0 <= a < g.nx and 0 <= b < g.ny
                        and cu[M] is not None and cu[M].at(b, a)):
                    seen.add(k)
                    todo.append(k)
        return seen

    def grow(self, net, geom, ref=None):
        """geom grown by the clearance net's class (or, at part `ref`, its neck) asks
        beyond this router's."""
        e = self.pad_extra.get((net, ref), self.extra.get(net))
        return geom.buffer(e, 8) if e and geom is not None else geom

    # ------------------------------------------------------------ planes, pours
    def reserve(self, net, layers, region, vias=False):
        """Keep tracks of other nets out of a region (a shapely polygon, or a list of
        (u, v)) on these layers: a plane or pour of `net` goes there.  Vias still pass
        (a plane keeps its clearance around them) unless vias=True: a small pour, such
        as a switch node, that another net's via would cut in two.  The region counts as
        the net's copper from here on (the zone fills only at the end): pads in it are
        joined (net(), connect(to_copper=...)), and a path may end on it."""
        geom = region if hasattr(region, 'geom_type') else Polygon(region)
        geom = geom.buffer(-self.clearance)      # the pour itself keeps that from tracks
        nc = self.net_code(net) if isinstance(net, str) else net
        g = self.grid
        for layer in ([layers] if isinstance(layers, str) else layers):
            g.add(nc, layer, geom, kinds=('track', 'via') if vias else ('track',),
                  exact=False)
            c = g.cells(geom)
            if c is not None:
                j0, j1, i0, i1, m = c
                L = g.li(layer)
                g.copper.setdefault((nc, L), Patch()).merge(j0, j1, i0, i1, m)
                self.pre.setdefault((nc, L), Patch()).merge(j0, j1, i0, i1, m)

    def pour(self, pts, net, layers, priority=0, reserve=True, vias=False, **kw):
        """A copper zone (Drawer.zone) of net over pts on these layers, reserved for it
        (other nets' tracks, and with vias=True their vias, keep out) unless
        reserve=False.  Returns the zone."""
        z = self.d.zone(pts, net, layers, priority=priority, **kw)
        if reserve:
            self.reserve(net, layers, pts, vias=vias)
        return z

    # ------------------------------------------------------------ terminals
    def pad(self, spec):
        ref, num = spec.split('.', 1)
        fp = self.board.FindFootprintByReference(ref)
        if fp is None:
            raise KeyError(f'{ref}: not on the board')
        pads = [p for p in fp.Pads() if p.GetNumber() == num]
        if not pads:
            raise KeyError(f'{spec}: no such pad')
        return pads

    def net_code(self, net):
        return self.d.net(net).GetNetCode()

    def pad_terminals(self, pads, net):
        """{(L, i, j): cost}, {key: (pad centre, layer)}: the free cells inside the pads,
        and for small pads the first free cell along each of their axes (a straight stub
        back to the pad centre is drawn).  Inside a small pad a cell costs more the
        farther it lies from the pad's centre lines (SQUARE_COST mm per mm), so a path
        leaves from the middle of an end or a side, not across a corner (R6)."""
        g, P = self.grid, self.P
        blk = g.blocked(net)
        out, stubs = {}, {}
        err = getattr(P, 'ERROR_INSIDE', 0)
        for pad in pads:
            c = self.uv(pad.GetPosition())
            ang = math.radians(pad.GetOrientation().AsDegrees())
            size = pad.GetSize(P.F_Cu) if hasattr(pad, 'GetSize') else pad.GetSize()
            sx, sy = P.ToMM(size.x), P.ToMM(size.y)
            for name, lid in self.lid.items():
                if not pad.IsOnLayer(lid):
                    continue
                L = g.li(name)
                shape = poly_set(pad.GetEffectivePolygon(lid, err), self.d.origin)
                cl = g.cells(shape.buffer(-min(self.width / 2, 0.05)))
                small = min(sx, sy) <= SQUARE_PAD
                if cl is not None:
                    j0, _, i0, _, m = cl
                    for jj, ii in zip(*np.nonzero(m)):
                        i, j = i0 + ii, j0 + jj
                        if not blk[L, j, i]:
                            off = 0.0
                            if small:
                                du, dv = i * g.pitch - c[0], j * g.pitch - c[1]
                                x = du * math.cos(ang) - dv * math.sin(ang)
                                y = du * math.sin(ang) + dv * math.cos(ang)
                                off = SQUARE_COST * min(abs(x), abs(y))
                            out[(L, i, j)] = off
                # straight stubs out of the pad, along its axes
                for k, half in enumerate((sx / 2, sy / 2, sx / 2, sy / 2)):
                    a = ang + k * math.pi / 2
                    du, dv = math.cos(a), -math.sin(a)
                    for s in np.arange(0, half + 1.2, g.pitch / 2):
                        u, v = c[0] + du * s, c[1] + dv * s
                        i, j = g.index(u, v)
                        if not (0 <= i < g.nx and 0 <= j < g.ny):
                            break
                        if not blk[L, j, i]:
                            pu, pv = i * g.pitch, j * g.pitch
                            w, cl = self.widths_at(Point(c))
                            stub = LineString([c, (pu, pv)]).buffer(w / 2)
                            if g.clear(net, L, stub, cl):
                                key = (L, i, j)
                                if key not in out:
                                    out[key] = math.hypot(pu - c[0], pv - c[1])
                                    stubs[key] = (c, name)
                            break
        return out, stubs

    def copper_terminals(self, net, layers=None):
        """{(L, i, j): 0}: cells on routed copper of `net` (tracks this router drew)."""
        out = {}
        for (n, L), m in self.grid.copper.items():
            if n != net or (layers is not None and L not in layers):
                continue
            mine = self.mine.get(L)
            if mine is None:
                continue
            for j, i in zip(*m.cells(mine)):
                out[(L, int(i), int(j))] = 0.0
        return out

    # ------------------------------------------------------------ routing
    def connect(self, net, a, b, layers=None, width=None, cost=None, region=None,
                via=None, to_copper=False, goal_layers=None):
        """Route net from pad(s) a to pad(s) b ('U1.5', or a list of them): draws the
        tracks and vias and returns their count.  layers: names allowed (default all);
        region: a shapely polygon (u, v) the path must stay in; to_copper: the tracks and
        vias of net already on the board count as b too (a hand-drawn stub from b), except
        the ones already joined to a, which the path may start from instead; 'only': b's
        pads are no goal, so `connect(net, a, a, to_copper='only')` joins a to the rest of
        a net whose copper was cut in two.  Returns 0 when a already reaches b."""
        self.sync()
        nc = self.net_code(net)
        if width and abs(width - self.width) > 1e-9:
            raise ValueError('width differs from this router\'s: make another Router')
        pa = [p for s in ([a] if isinstance(a, str) else a) for p in self.pad(s)]
        pb = [p for s in ([b] if isinstance(b, str) else b) for p in self.pad(s)]
        for p in pa + pb:
            if p.GetNetCode() != nc:
                raise ValueError(f'{p.GetParentFootprint().GetReference()}.{p.GetNumber()} is '
                                 f'on {p.GetNetname()}, not {net}')
        s, ss = self.pad_terminals(pa, nc)
        t, ts = self.pad_terminals(pb, nc)
        if to_copper == 'only':
            t, ts = {}, {}
        if to_copper:
            pre = self.pre_terminals(nc)
            mine = self.island(nc, s)                # copper that a reaches already
            if any(k in mine for k in t):
                return 0
            s.update({k: v for k, v in pre.items() if k in mine and k not in s})
            t.update({k: v for k, v in pre.items() if k not in mine and k not in t})
        if goal_layers is not None:
            keep = {self.grid.li(x) for x in goal_layers}
            t = {k: v for k, v in t.items() if k[0] in keep}
        return self.run(net, nc, s, ss, t, ts, layers, cost, region, via)

    def trim(self, net):
        """Take away the dead ends of net (copper.trim_dead_ends): what a cut net leaves
        behind once connect(..., to_copper=...) has joined it again somewhere else.  The
        grid keeps them as the net's own copper, which costs other nets a little room."""
        from .copper import trim_dead_ends
        return trim_dead_ends(self.board, net)

    def run(self, net, nc, s, ss, t, ts, layers, cost, region, via):
        g = self.grid
        Ls = None if layers is None else [g.li(x) for x in layers]
        cst = dict(self.cost)
        cst.update({g.li(k): v for k, v in (cost or {}).items()})
        if not s or not t:
            raise NoRoute('no free cell at ' + ('the start' if not s else 'the end'))
        # search inside the terminals' box grown by `margin` mm (a failed search then
        # stops early), and inside `region` when given
        reg = self.search_region(list(s) + list(t), region)
        # a net whose class asks more clearance than this router's keeps its class's
        grow = self.extra.get(nc, 0.0)
        path = g.search(nc, s, t, Ls, cst, self.via_cost if via is None else via, region=reg,
                        grow=grow)
        self._grow = grow
        try:
            return self.draw_path(net, nc, path, {**ss, **ts})
        finally:
            self._grow = 0.0

    def search_region(self, cells, region=None):
        """bool (ny, nx): the box round the terminal cells grown by `margin` mm (a failed
        search then stops early), inside `region` (a shapely polygon) when given."""
        g = self.grid
        k = int(round(self.margin / g.pitch))
        reg = np.zeros((g.ny, g.nx), bool)
        reg[max(0, min(c[2] for c in cells) - k):max(c[2] for c in cells) + k + 1,
            max(0, min(c[1] for c in cells) - k):max(c[1] for c in cells) + k + 1] = True
        if region is not None:
            c = g.cells(region)
            m2 = np.zeros((g.ny, g.nx), bool)
            if c:
                j0, j1, i0, i1, m = c
                m2[j0:j1, i0:i1] = m
            reg &= m2
        return reg

    def mark(self, L, uv, width):
        """Cells under tracks this router drew (copper_terminals)."""
        g = self.grid
        for a, b in zip(uv, uv[1:]):
            c = g.cells(LineString([a, b]).buffer(width / 2))
            if c:
                j0, j1, i0, i1, m = c
                mm = self.mine.setdefault(L, np.zeros((g.ny, g.nx), bool))
                mm[j0:j1, i0:i1] |= m

    def draw_path(self, net, nc, path, stubs):
        g, d = self.grid, self.d
        p = g.pitch
        made = 0
        first, last = path[0], path[-1]
        runs = simplify(path)
        for k, (L, pts) in enumerate(runs):
            uv = [(i * p, j * p) for i, j in pts]
            if k == 0 and first in stubs:
                uv = onto(uv, stubs[first][0], p)
            if k == len(runs) - 1 and last in stubs:
                uv = onto(uv[::-1], stubs[last][0], p)[::-1]
            name = g.layers[L]

            def fits(a, b, L=L):
                w, cl = self.widths_at(LineString([a, b]))
                return g.clear(nc, L, LineString([a, b]).buffer(w / 2), cl)
            # no bend that a straighter way saves (R4); a via is left in any direction
            uv = straighten(uv, fits, (lambda way: True) if k else None,
                            (lambda way: True) if k + 1 < len(runs) else None, tidy=True)
            if self.chamfer:
                uv = chamfer(uv, self.chamfer * self.width, fits)
            for t in self.draw_tracks(uv, net, name):
                self.add_item(t, pre=True)
                made += 1
            self.mark(L, uv, self.width)
            if k + 1 < len(runs):
                i, j = runs[k + 1][1][0]
                v = d.via((i * p, j * p), net, *self.via)
                self.add_item(v, pre=True)
                made += 1
        return made

    def net(self, net, pads, layers=None, cost=None, region=None, via=None):
        """Connect every pad of a list (or every pad of the net when pads is None) as a
        tree: each next pad routes to the nearest copper already joined.  Pads that the
        net's copper joins already (tracks, vias, pours reserved for it) take no path, and
        a path may start or end on that copper.  Returns the segments and vias drawn."""
        self.sync()
        nc = self.net_code(net)
        if pads is None:
            pads = [f'{fp.GetReference()}.{p.GetNumber()}' for fp in self.board.GetFootprints()
                    for p in fp.Pads() if p.GetNetCode() == nc]
            pads = list(dict.fromkeys(pads))
        # each pad on its own: a footprint's pads of one number (a terminal's two rows)
        # are joined by copper too
        each = [q for x in pads for q in self.pad(x)]
        each = list({id(q): q for q in each}.values())
        at = {k: self.uv(q.GetPosition()) for k, q in enumerate(each)}
        cells = {k: self.pad_terminals([q], nc) for k, q in enumerate(each)}
        joined = [0]
        todo = list(range(1, len(each)))
        made = 0
        while todo:
            s, ss = {}, {}
            for x in joined:
                s.update(cells[x][0])
                ss.update(cells[x][1])
            mine = self.island(nc, s)            # the copper the joined pads reach
            near = [x for x in todo if any(k in mine for k in cells[x][0])]
            if near:
                joined += near
                todo = [x for x in todo if x not in near]
                continue
            pre = self.pre_terminals(nc)
            s.update({k: v for k, v in pre.items() if k in mine and k not in s})
            # what this router drew, but for a piece that no joined pad reaches yet (a via
            # fanned out of a pad still to do): from there the path would be nothing
            s.update({k: v for k, v in self.copper_terminals(nc).items()
                      if k in mine and k not in s})
            todo.sort(key=lambda x: min(math.dist(at[x], at[c]) for c in joined))
            nxt = todo.pop(0)
            t, ts = cells[nxt]
            theirs = self.island(nc, t)          # and what the next pad reaches
            t = {**t, **{k: v for k, v in pre.items() if k in theirs and k not in t}}
            made += self.run(net, nc, s, ss, t, ts,
                             layers, cost, region, via)
            joined.append(nxt)
        return made

    def fanout(self, net, pad, layers=None, reach=2.0, cost=None, in_pad=False, gap=0.1,
               corner=0.5):
        """A via for a pad that joins a plane: the nearest spot (within `reach` mm) where
        a via of the net fits beside the pad, its copper `gap` mm clear of the pad's (a
        solder-mask dam, rule R4), and the track to it on the pad's layer.  A spot on one
        of the pad's centre lines costs `corner` mm less than any other, so the track
        leaves from the middle of an end or a side, not across a corner (R6).  in_pad:
        the via may stand in the pad (a thermal pad, or vias the house fills and caps)."""
        self.sync()
        g = self.grid
        nc = self.net_code(net)
        pads = self.pad(pad)
        s, ss = self.pad_terminals(pads, nc)
        if not s:
            raise NoRoute(f'{pad}: no free cell at the pad')
        okv = g.via_ok(nc)
        c = self.d.pad(pad)
        i0, j0 = g.index(*c)
        r = int(reach / g.pitch)
        ia, ib = max(0, i0 - r), min(g.nx, i0 + r + 1)
        ja, jb = max(0, j0 - r), min(g.ny, j0 + r + 1)
        ok = okv[ja:jb, ia:ib].copy()
        if not in_pad and ok.any():
            # clear of this pad, and of the net's other SMD pads round it on any layer (a
            # part on the other side): a via in a pad wicks its solder away (R4)
            err = getattr(self.P, 'ERROR_INSIDE', 0)
            win = shapely.box(ia * g.pitch, ja * g.pitch, ib * g.pitch, jb * g.pitch)
            near = [p for fp in self.board.GetFootprints() for p in fp.Pads()
                    if p.GetNetCode() == nc and p.GetAttribute() == self.P.PAD_ATTRIB_SMD
                    and win.buffer(2.0).contains(Point(*self.uv(p.GetPosition())))]
            shapes = [poly_set(p.GetEffectivePolygon(self.lid[n], err), self.d.origin)
                      for p in list(pads) + near for n in self.lid if p.IsOnLayer(self.lid[n])]
            body = shapely.union_all([x for x in shapes if x is not None])
            us, vs = np.meshgrid(np.arange(ia, ib) * g.pitch, np.arange(ja, jb) * g.pitch)
            far = shapely.distance(body, shapely.points(us, vs)) >= self.via[0] / 2 + gap - 1e-9
            ok &= far
        # square off the pad: on one of its centre lines, so that the track crosses the
        # middle of an end or a side (R6 measures a quarter of the narrow side from a corner)
        P0 = pads[0]
        size = P0.GetSize(self.P.F_Cu) if hasattr(P0, 'GetSize') else P0.GetSize()
        hx, hy = self.P.ToMM(size.x) / 2, self.P.ToMM(size.y) / 2
        tol = 0.25 * min(hx, hy) + g.pitch / 2
        a = math.radians(P0.GetOrientation().AsDegrees())
        goals = {}
        Ls = {L for L, _, _ in s}
        for dj, di in zip(*np.nonzero(ok)):
            du, dv = (ia + int(di)) * g.pitch - c[0], (ja + int(dj)) * g.pitch - c[1]
            x, y = du * math.cos(a) - dv * math.sin(a), du * math.sin(a) + dv * math.cos(a)
            extra = 0.0 if min(abs(x), abs(y)) <= tol else corner
            for L in Ls:
                goals[(L, ia + int(di), ja + int(dj))] = extra
        if not goals:
            raise NoRoute(f'{pad}: no room for a via within {reach} mm'
                          + ('' if in_pad else ' beside the pad'))
        Lsn = list(Ls) if layers is None else [g.li(x) for x in layers]
        path = g.search(nc, s, goals, Lsn, {**self.cost, **(cost or {})}, 99.0)
        made = self.draw_path(net, nc, path, ss) if len(path) > 1 or path[0] in ss else 0
        L, i, j = path[-1]
        v = self.d.via((i * g.pitch, j * g.pitch), net, *self.via)
        self.add_item(v)
        return made + 1

    def vias(self, points, net, d=None, drill=None):
        """Vias of net at the given (u, v) points where one fits; returns those drawn."""
        self.sync()
        g = self.grid
        nc = self.net_code(net)
        d, drill = d or self.via[0], drill or self.via[1]
        out = []
        for u, v in points:
            i, j = g.index(u, v)
            if not g.via_ok(nc)[j, i]:
                continue
            via = self.d.via((u, v), net, d, drill)
            self.add_item(via)
            out.append(via)
        return out

    def via_field(self, region, net, pitch=1.0, d=None, drill=None, keep=None):
        """Vias of `net` on a `pitch` grid inside a shapely region (u, v), wherever one
        fits clear of every other net on every layer.  Returns the vias drawn."""
        self.sync()
        g = self.grid
        nc = self.net_code(net)
        d = d or self.via[0]
        drill = drill or self.via[1]
        if abs(d - self.via[0]) > 1e-9:
            raise ValueError('via size differs from this router\'s: make another Router')
        okv = g.via_ok(nc)
        shapely.prepare(region)
        if keep is not None:
            shapely.prepare(keep)
        u0, v0, u1, v1 = region.bounds
        out = []
        for v in np.arange(v0 + pitch / 2, v1, pitch):
            for u in np.arange(u0 + pitch / 2, u1, pitch):
                if not shapely.contains_xy(region, u, v):
                    continue
                i, j = g.index(u, v)
                uu, vv = i * g.pitch, j * g.pitch
                if not okv[j, i] or (keep is not None and not shapely.contains_xy(keep, uu, vv)):
                    continue
                via = self.d.via((uu, vv), net, d, drill)
                self.add_item(via)
                okv = g.via_ok(nc)
                out.append(via)
        return out

    def _via_near(self, okv, at, reach):
        """(i, j) of the free via spot (okv) nearest to at = (u, v) within reach mm, or
        None."""
        g = self.grid
        r = int(math.ceil(reach / g.pitch))
        i0, j0 = g.index(*at)
        ja, jb = max(0, j0 - r), min(g.ny, j0 + r + 1)
        ia, ib = max(0, i0 - r), min(g.nx, i0 + r + 1)
        jj, ii = np.nonzero(okv[ja:jb, ia:ib])
        if not len(ii):
            return None
        d = np.hypot((ii + ia) * g.pitch - at[0], (jj + ja) * g.pitch - at[1])
        k = int(np.argmin(d))
        return (int(ii[k] + ia), int(jj[k] + ja)) if d[k] <= reach + 1e-9 else None

    def _vias_of(self, nc):
        """[((u, v), diameter)] of the net's vias and plated holes on the board."""
        P = self.P
        out = [(self.uv(t.GetPosition()), P.ToMM(t.GetWidth(P.F_Cu)))
               for t in self.board.GetTracks() if t.Type() == P.PCB_VIA_T
               and t.GetNetCode() == nc]
        out += [(self.uv(p.GetPosition()), max(P.ToMM(p.GetSize(P.F_Cu).x),
                                                P.ToMM(p.GetSize(P.F_Cu).y)))
                for fp in self.board.GetFootprints() for p in fp.Pads()
                if p.GetNetCode() == nc and p.GetAttribute() == P.PAD_ATTRIB_PTH]
        return out

    def return_vias(self, net, ground='GND', within=1.0):
        """A via of `ground` beside each via of `net` that has none within `within` mm,
        copper to copper (rule R5): the nearest spot where one of this router's vias
        fits.  Returns the vias drawn; a via with no room is logged."""
        self.sync()
        g, P = self.grid, self.P
        nc, gc = self.net_code(net), self.net_code(ground)
        vd, vdrill = self.via
        have = self._vias_of(gc)
        out = []
        for t in list(self.board.GetTracks()):
            if t.Type() != P.PCB_VIA_T or t.GetNetCode() != nc:
                continue
            at, d = self.uv(t.GetPosition()), P.ToMM(t.GetWidth(P.F_Cu))
            if any(math.dist(at, q) - (d + qd) / 2 <= within + 1e-6 for q, qd in have):
                continue
            spot = self._via_near(g.via_ok(gc), at, d / 2 + within + vd / 2)
            if spot is None:
                self.log.append(f'return via for {net} at ({at[0]:.2f}, {at[1]:.2f}): no room '
                                f'for a {ground} via within {within:g} mm')
                continue
            q = (spot[0] * g.pitch, spot[1] * g.pitch)
            via = self.d.via(q, ground, vd, vdrill)
            self.add_item(via)
            have.append((q, vd))
            out.append(via)
        return out

    def stitch(self, net='GND', pitch=10.0, edge=5.0, inset=1.0, region=None):
        """Stitching vias of `net` (rule R6): a row every `edge` mm along the board outline,
        `inset` mm in from it, and a `pitch` mm grid inside; a spot with no room takes the
        nearest free one within a quarter of its spacing.  region: a shapely polygon (u,
        v) they stay in (where the net's pours overlap).  Returns the vias drawn."""
        self.sync()
        from shapely.geometry import Point
        g = self.grid
        nc = self.net_code(net)
        vd, vdrill = self.via
        outline = self.outline()
        targets = []
        for ring in _polys(outline.buffer(-inset)):
            line = ring.exterior
            n = max(3, int(math.ceil(line.length / edge)))
            targets += [((p.x, p.y), edge / 4) for p in
                        (line.interpolate(k * line.length / n) for k in range(n))]
        u0, v0, u1, v1 = outline.bounds
        inner = outline.buffer(-(inset + edge / 2))
        for v in np.arange(v0 + pitch / 2, v1, pitch):
            for u in np.arange(u0 + pitch / 2, u1, pitch):
                if inner.contains(Point(u, v)):
                    targets.append(((u, v), pitch / 4))
        out = []
        for at, reach in targets:
            if region is not None and not region.contains(Point(at)):
                continue
            spot = self._via_near(g.via_ok(nc), at, reach)
            if spot is None:
                continue
            via = self.d.via((spot[0] * g.pitch, spot[1] * g.pitch), net, vd, vdrill)
            self.add_item(via)
            out.append(via)
        return out

    def stitch_islands(self, net='GND', links=2, pitch=1.0):
        """After a fill (Drawer.fill()): vias of `net` into each island of its pours that
        joins the rest through fewer than `links` vias or plated holes (rule R6), where the
        net's pour is on another layer too.  Returns the vias drawn; fill again after."""
        self.sync()
        from shapely.geometry import Point
        from shapely.ops import unary_union
        g = self.grid
        nc = self.net_code(net)
        vd, vdrill = self.via
        fills = {}
        for z in self.board.Zones():
            if z.GetIsRuleArea() or z.GetNetCode() != nc or not z.IsFilled():
                continue
            for name, lid in self.lid.items():
                if z.IsOnLayer(lid):
                    geom = poly_set(z.GetFilledPolysList(lid), self.d.origin)
                    if geom is not None:
                        fills.setdefault(name, []).append(geom)
        fills = {k: unary_union(v) for k, v in fills.items()}
        out = []
        for name, geom in fills.items():
            others = unary_union([v for k, v in fills.items() if k != name])
            for island in _polys(geom):
                have = sum(1 for q, _ in self._vias_of(nc) if island.contains(Point(q)))
                if have >= links or others.is_empty:
                    continue
                room = island.buffer(-vd / 2).intersection(others.buffer(-vd / 2))
                c = room.representative_point() if not room.is_empty else None
                spots = []
                if c is not None:
                    u0, v0, u1, v1 = room.bounds
                    spots = sorted(((u, v) for v in np.arange(v0, v1 + 1e-9, pitch)
                                    for u in np.arange(u0, u1 + 1e-9, pitch)
                                    if room.contains(Point(u, v))),
                                   key=lambda q: math.dist(q, (c.x, c.y)))
                for q in spots:
                    if have >= links:
                        break
                    i, j = g.index(*q)
                    if not g.via_ok(nc)[j, i]:
                        continue
                    via = self.d.via((i * g.pitch, j * g.pitch), net, vd, vdrill)
                    self.add_item(via)
                    out.append(via)
                    have += 1
                if have < links:
                    p = island.representative_point()
                    self.log.append(f'{net} island on {name} at ({p.x:.2f}, {p.y:.2f}): '
                                    f'{have} via(s), no room for more: take it out')
        return out

    # ------------------------------------------------------------ differential pairs
    def pair_class(self, net):
        """[width, gap, via_gap, max_skew] for a pair net: the spec's net class whose `nets`
        match it, the rest from the project file's class of the net (no max_skew there);
        None where neither sets it."""
        out = [None] * 4
        for c in (self.spec.netclasses if self.spec is not None else []):
            if any(fnmatch.fnmatchcase(net, pat) for pat in c.nets):
                out = [c.diff_pair_width, c.diff_pair_gap, c.diff_pair_via_gap, c.max_skew]
                break
        pro = os.path.splitext(self.board.GetFileName())[0] + '.kicad_pro'
        if None in out[:3] and os.path.exists(pro):
            from ..setup import net_class
            c = net_class(pro, net) or {}
            for k, key in enumerate(('diff_pair_width', 'diff_pair_gap', 'diff_pair_via_gap')):
                if out[k] is None:
                    out[k] = c.get(key)
        return out

    def pair(self, p, n, a, b, layers=None, width=None, gap=None, via_gap=None,
             max_skew=None, exits=None, escape=None, cost=None, region=None, via_cost=None,
             bump=None, return_via=None):
        """Route a differential pair: nets p and n from a = (P pad, N pad) to b = (P pad,
        N pad), e.g. ('J1.3', 'J1.2'), side by side at `gap`, each line `width` wide.
        width / gap / via_gap: default the net class's (the spec's, else the project's);
        max_skew: mm, default the spec class's: beyond it the shorter line gets 45-degree
        bumps (at most `bump` mm high, default width + 2 gap) on its long straights.

        The pair leaves each end square to the line through its two pads (or along
        exits = (dir at a, dir at b), (du, dv) pointing away from the pads), `escape` mm
        straight out (default 2 x the pitch of the pair) before it may turn; it turns at
        most 90 degrees per corner and changes layer only going straight, through two
        vias side by side (via_gap apart, this router's via size).  A pair whose P and N
        are mirrored between the two ends would have to cross: NoRoute.  return_via: a
        ground net: a via of it beside the pair's vias (return_vias(), rule R5).  Returns
        a PairResult and adds a line to the log."""
        self.sync()
        g, d = self.grid, self.d
        cw, cg, cv, cs = self.pair_class(p)
        wp, gap = width or cw, gap or cg
        if not wp or not gap:
            raise ValueError(f'{p}: no diff pair width / gap: pass them, or set the net '
                             "class's diff_pair_width and diff_pair_gap")
        via_gap = via_gap or cv or gap
        max_skew = cs if max_skew is None else max_skew
        vd, vdrill = self.via
        if min(gap, via_gap) < self.clearance - 1e-9:
            raise ValueError(f'{p}: pair gap {gap:g} / via gap {via_gap:g} mm below this '
                             f"router's clearance {self.clearance:g} mm: DRC fails between "
                             'the two lines (lower the class clearance, or make a Router '
                             'with it)')
        s, sv = (wp + gap) / 2, (vd + via_gap) / 2
        codes = {p: self.net_code(p), n: self.net_code(n)}

        ends = []
        for end in (a, b):
            if isinstance(end, str) or len(end) != 2:
                raise ValueError(f'{end!r}: a pair end is (P pad, N pad), e.g. ("J1.3", "J1.2")')
            pads = {}
            for spec, net in zip(end, (p, n)):
                pads[net] = self.pad(spec)
                for x in pads[net]:
                    if x.GetNetCode() != codes[net]:
                        raise ValueError(f'{spec} is on {x.GetNetname()}, not {net}')
            lay = [name for name, lid in self.lid.items()
                   if all(any(x.IsOnLayer(lid) for x in pads[net]) for net in (p, n))]
            ends.append((d.pad(end[0]), d.pad(end[1]), lay))
        (Pa, Na, la), (Pb, Nb, lb) = ends
        Ma = ((Pa[0] + Na[0]) / 2, (Pa[1] + Na[1]) / 2)
        Mb = ((Pb[0] + Nb[0]) / 2, (Pb[1] + Nb[1]) / 2)

        def exit_dir(P0, N0, M, other, given):
            if given is not None:
                return pr.unit(given)
            t = pr.left(pr.unit((P0[0] - N0[0], P0[1] - N0[1])))
            return t if pr.dot(t, (other[0] - M[0], other[1] - M[1])) >= 0 else (-t[0], -t[1])
        ta = exit_dir(Pa, Na, Ma, Mb, exits[0] if exits else None)
        tb = exit_dir(Pb, Nb, Mb, Ma, exits[1] if exits else None)
        sigma = pr.side(Pa, Na, ta)
        if pr.side(Pb, Nb, (-tb[0], -tb[1])) != sigma:
            raise NoRoute(f'{p} / {n}: P and N are mirrored between {a} and {b}, so the '
                          'lines would have to cross: swap the polarity in the schematic '
                          'where the parts allow it, or route this pair by hand')
        side = {p: sigma, n: -sigma}
        Ca = pr.add(Ma, ta, max(0.0, math.dist(Pa, Na) / 2 - s))   # 45-degree breakouts
        Cb = pr.add(Mb, tb, max(0.0, math.dist(Pb, Nb) / 2 - s))

        allowed = set(range(len(g.layers))) if layers is None else {g.li(x) for x in layers}
        La = [g.li(x) for x in la if g.li(x) in allowed]
        Lb = [g.li(x) for x in lb if g.li(x) in allowed]
        if not La or not Lb:
            raise NoRoute(f'{p} / {n}: no allowed layer has both pads at '
                          f'{a if not La else b}')
        corr = g.pair_blocked(codes[p], codes[n], s + wp / 2 - self.width / 2)
        esc = escape if escape is not None else 2 * (wp + gap)

        def ray(C, t, Ls):
            """{(L, i, j): mm from C} of the free cells straight out from C, from `esc` on
            to the first blocked cell after a free one (at most 3 mm further)."""
            out = {}
            k0 = max(1, int(math.ceil(esc / g.pitch)))
            for L in Ls:
                seen = False
                for k in range(k0, k0 + int(round(3.0 / g.pitch))):
                    i, j = g.index(*pr.add(C, t, k * g.pitch))
                    if corr[L, j, i]:
                        if seen:
                            break
                        continue
                    seen = True
                    out.setdefault((L, i, j), k * g.pitch)
            return out
        dirs = [pr.unit(x) for x in DIRS]
        da = max(range(8), key=lambda k: pr.dot(dirs[k], ta))
        into_b = (-tb[0], -tb[1])
        goal_dirs = {k for k in range(8) if pr.dot(dirs[k], into_b) >= -1e-9}
        starts = {k: (c, da) for k, c in ray(Ca, ta, La).items()}
        goals = ray(Cb, tb, Lb)
        if not starts or not goals:
            raise NoRoute(f'{p} / {n}: no room for the pair straight out of '
                          f'{a if not starts else b}: try `exits` or a shorter `escape`')
        okP, okN = g.via_ok(codes[p]), g.via_ok(codes[n])
        pv = g.pair_via_ok(*((okP, okN) if sigma > 0 else (okN, okP)), sv)
        cst = dict(self.cost)
        cst.update({g.li(k): v for k, v in (cost or {}).items()})
        path = g.search(codes[p], starts, goals, None if layers is None else sorted(allowed),
                        cst, self.via_cost if via_cost is None else via_cost,
                        region=self.search_region(list(starts) + list(goals), region),
                        blocked=corr, pair_vias=pv, max_turn=2, goal_dirs=goal_dirs,
                        goal_dir=max(range(8), key=lambda k: pr.dot(dirs[k], into_b)),
                        straight=int(math.ceil((sv + vd / 2 + self.clearance + wp / 2)
                                               / g.pitch)))

        # the centreline, per layer: C_a, the path, C_b
        runs = [(L, [(i * g.pitch, j * g.pitch) for i, j in pts]) for L, pts in simplify(path)]
        runs[0][1].insert(0, Ca)
        runs[-1][1].append(Cb)
        lines = {p: [], n: []}                   # net -> [(L, points)]
        vias = {p: [], n: []}
        for k, (L, uv) in enumerate(runs):
            uv = pr.dedupe(uv)
            if len(uv) < 2:
                raise NoRoute(f'{p} / {n}: a layer change with no track between')
            for net in (p, n):
                pts = pr.offset(uv, side[net] * s)
                if k:
                    pts = [vias[net][-1]] + pts
                if k + 1 < len(runs):
                    dv = pr.unit((uv[-1][0] - uv[-2][0], uv[-1][1] - uv[-2][1]))
                    vias[net].append(pr.add(uv[-1], pr.left(dv), side[net] * sv))
                    pts = pts + [vias[net][-1]]
                lines[net].append((L, pts))
        for net, (P0, P1) in ((p, (Pa, Pb)), (n, (Na, Nb))):
            lines[net][0] = (lines[net][0][0], [P0] + lines[net][0][1])
            lines[net][-1] = (lines[net][-1][0], lines[net][-1][1] + [P1])

        def clear(net, L, pts):
            return g.clear(codes[net], L, LineString(pr.dedupe(pts)).buffer(wp / 2),
                           self.clearance)
        for net in (p, n):
            for L, pts in lines[net]:
                if not clear(net, L, pts):
                    raise NoRoute(f'{p} / {n}: the {net} line comes too close to other '
                                  'copper (at a breakout or the escape): try `exits`, '
                                  '`escape`, or route this pair by hand')
            for v in vias[net]:
                if not all(g.clear(codes[net], L, Point(v).buffer(vd / 2), self.clearance)
                           for L in range(len(g.layers))):
                    raise NoRoute(f'{p} / {n}: no room for the {net} via at {v[0]:.2f}, '
                                  f'{v[1]:.2f}')
        for (L, x), (_, y) in zip(lines[p], lines[n]):
            if LineString(x).distance(LineString(y)) < wp + self.clearance - 1e-6:
                raise NoRoute(f'{p} / {n}: the two lines come closer than the clearance '
                              '(at the breakouts): check the pad pitch against width + gap')

        def via_clear(pts, net):
            """pts (a line of the other net) keeps the clearance from net's vias."""
            ls = LineString(pr.dedupe(pts))
            return all(ls.distance(Point(v)) >= vd / 2 + wp / 2 + self.clearance - 1e-6
                       for v in vias[net])
        for net, other in ((p, n), (n, p)):
            if not all(via_clear(pts, other) for _, pts in lines[net]):
                raise NoRoute(f'{p} / {n}: the {net} line passes too close to a {other} via')

        # skew: bumps on the shorter line
        length = {net: sum(pr.length(x) for _, x in lines[net]) for net in (p, n)}
        added = 0.0
        if max_skew is not None and abs(length[p] - length[n]) > max_skew + 1e-9:
            short = p if length[p] < length[n] else n
            other = n if short == p else p
            need = abs(length[p] - length[n])
            for k, (L, pts) in enumerate(lines[short]):
                partner = LineString(lines[other][k][1])

                def ok(bp, L=L, partner=partner):
                    return (clear(short, L, bp) and via_clear(bp, other) and
                            LineString(bp).distance(partner) >= wp + gap - 1e-6)
                new, got = pr.bumps(pts, side[short], need - added, bump or wp + 2 * gap, ok,
                                    margin=s + wp, spacing=wp)
                lines[short][k] = (L, new)
                added += got
                if need - added <= 1e-6:
                    break
            length[short] += added

        tracks = nv = 0
        for net in (p, n):
            for L, pts in lines[net]:
                pts = pr.dedupe(pts)
                for t in d.track(pts, net, wp, g.layers[L]):
                    self.add_item(t, pre=True)
                    tracks += 1
                self.mark(L, pts, wp)
            for v in vias[net]:
                self.add_item(d.via(v, net, vd, vdrill), pre=True)
                nv += 1
        if return_via and nv:
            for net in (p, n):
                self.return_vias(net, return_via)
        res = PairResult(p, n, tracks, nv, length[p], length[n], added)
        msg = (f'pair {p} / {n}: {length[p]:.2f} / {length[n]:.2f} mm, skew {res.skew:.3f} mm'
               + (f' ({added:.2f} mm of bumps)' if added else '') + f', {nv // 2} via pairs')
        if max_skew is not None and res.skew > max_skew + 1e-6:
            msg += f'; above max_skew {max_skew:g} mm: no room for more bumps'
        self.log.append(msg)
        return res
