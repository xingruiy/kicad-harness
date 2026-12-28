"""A routed board put right round the pads that an edit moved, added or took off, and nowhere
else: ctx.pcb.move() and ctx.pcb.repair() of `kh edit`.

    ctx.pcb.move('J1', dx_mm=5)               # the part; its copper stays where it is
    done = ctx.pcb.repair()                   # the copper brought to it, new parts placed
    done.done, done.blockers                  # or what is in the way, and nothing changed

What has to be done is sync.Handoff's.  The track that led to an old pad is a joints.Tail: the
new route joins it where the least track changes, or what holds it, and the rest of it goes.
Those places are the anchors.  All else stays: locked items, other branches, pairs, power and
ground.  The search keeps to an area round the changed pads.  It is widened first, and only
then unlocked tracks of a few general signals that are in the way are cut and joined again.
Each attempt starts from the board as the edit has it, and there is a last one: no way leads
from here to routing the board (project.Repair has the limits, [project.repair] in the TOML).

The candidate's zones are filled by KiCad to see whether every net still holds, but only their
outlines are the design: the fills of the edit are made by `kh edit` itself, with DRC, before
anything is written.  A ground pour gives way to a track; another net's does not."""
import copy
import json
import math
import os
from collections import deque
from contextlib import contextmanager
from dataclasses import replace as changed
from tempfile import TemporaryDirectory
from typing import Literal, Optional

import numpy as np
import shapely
from pydantic import Field
from shapely.affinity import rotate, translate
from shapely.geometry import LineString, Point, box
from shapely.ops import substring, unary_union

from ..changes import COPPER, Item, Strict, compare, uuid_of
from ..project import Repair
from ..sexpr import S, exact, find, find_all, footprint_at, is_hidden, parse
from . import joints, sync
from ._shared.router import Router
from .grid import NONET, Grid, NoRoute
from .joints import EPS, NEAR, End, Net, Work, loose_ends, tail, trim
from .pair import partner
from .parts import reference, replace
from .placer import Placer
from .router import chamfer, simplify
from .setup import net_class, project_settings
from .straight import straighten

VIA_MM = 1.5             # mm of track that a via counts as
TURN_MM = 0.15           # a turn by 45 degrees: less copper changed comes before fewer bends
OLD_MM = 0.9             # a mm of old track taken off, against one laid: a tie goes to less copper
OTHER_LAYER = 1.5        # a mm on a layer that the net does not use there
PLANE_LAYER = 20.0       # the same on a layer that is there for planes: only a via lands on it
SKEW_MM = 0.1            # what a pair without max_skew_mm may get worse by
DETOUR = 1.2             # a route this much longer than straight may be shorter in a wider area
STUB_MM = 1.2            # how far straight out of a pad the first free place may be
SILK_MM = 0.05           # silkscreen to a pad's opening or other silkscreen
PAIR_TRIES = 8           # places where a pair is tried to be taken up, in one candidate
LISTED = 20              # blockers reported at most
ROUNDS = 24              # joins and cuts of one net before a candidate is given up


# ------------------------------------------------------------------ what is reported
class Obstacle(Strict):
    """What is in the way.  kind: 'track', 'via', 'pad', 'pour', 'courtyard', 'edge', 'hole',
    'keepout', 'side', 'zone', 'group', 'place', 'pair', 'skew', 'vias', 'region' (the area holds
    no way) or 'connection'."""
    kind: str
    message: str
    uuid: Optional[str] = Field(None, description='of the item, or of its footprint')
    net: str = ''
    locked: bool = False


class Anchor(Strict):
    """Where new copper joins what stays."""
    net: str
    at: list[float] = Field(description='page mm')
    layers: list[str]
    kind: Literal['pad', 'track', 'junction', 'via', 'zone', 'locked', 'boundary']
    uuid: str = Field('', description='of the item it joins')


class Edited(Strict):
    uuid: str
    op: Literal['add', 'update', 'remove']
    type: str
    net: str = ''


class Extent(Strict):
    """The area that the copper of a repair stays in."""
    margin_mm: float
    areas: list[list[list[float]]] = Field(description='outlines, page mm')


class Attempt(Strict):
    """result: 'kept', 'valid' (another was better), 'blocked' (no way), 'rejected' (a way that
    KiCad's fills, a skew or a limit speak against)."""
    margin_mm: float
    neighbors: list[str] = Field(default_factory=list, description='other nets it changed')
    result: Literal['kept', 'valid', 'blocked', 'rejected']
    why: str = ''
    changed_mm: Optional[float] = None
    vias: Optional[int] = None


class Skew(Strict):
    pair: list[str]
    before_mm: float
    after_mm: float
    limit_mm: float


class Moved(Strict):
    """A part that ctx.pcb.move() moved, from where it was before the edit."""
    uuid: str
    ref: str
    old: list[float]
    new: list[float]
    pads: list[sync.PadChange] = Field(default_factory=list)


class Repaired(Strict):
    """What ctx.pcb.repair() did (`done`), or why it changed nothing (`blockers`)."""
    done: bool
    edited: list[Edited] = Field(default_factory=list)
    anchors: list[Anchor] = Field(default_factory=list)
    nets: list[str] = Field(default_factory=list, description='of the changed pads')
    neighbors: list[str] = Field(default_factory=list, description='other nets that were laid anew '
                                 'in part')
    extent: Optional[Extent] = None
    attempts: list[Attempt] = Field(default_factory=list)
    blockers: list[Obstacle] = Field(default_factory=list)
    changed_mm: float = Field(0.0, description='track laid and taken off')
    vias: int = Field(0, description='vias added')
    refilled: list[str] = Field(default_factory=list, description='zones whose fill changes; their '
                                'outlines do not')
    skew: list[Skew] = Field(default_factory=list)


class Straightened(Strict):
    """A line of tracks that ctx.pcb.straighten() laid anew between the same ends."""
    net: str
    layer: str
    was: list[list[float]] = Field(description='its ends and bends before, page mm')
    now: list[list[float]]

    def text(self):
        ends = ' to '.join(f'({p[0]:g}, {p[1]:g})' for p in (self.now[0], self.now[-1]))
        return (f'{self.net} on {self.layer} from {ends}: {len(self.was) - 2} bends, now '
                f'{len(self.now) - 2}')


class Report(Strict):
    """`repair` in the JSON of `kh edit`."""
    moves: list[Moved]
    repairs: list[Repaired]
    straightened: list[Straightened] = Field(default_factory=list)

    @property
    def blockers(self):
        """[Obstacle] that keep the edit from being written: the last repair's."""
        return self.repairs[-1].blockers if self.repairs and not self.repairs[-1].done else []

    def text(self):
        at = lambda p: f'({p[0]:g}, {p[1]:g})'
        rows = [f'move {m.ref} {at(m.old)} -> {at(m.new)}' for m in self.moves]
        for r in self.repairs:
            tries = f'{len(r.attempts)} attempt' + 's' * (len(r.attempts) != 1)
            rows.append(
                f'repair of {", ".join(r.nets) or "no net"} blocked after {tries}' if not r.done
                else f'repair of {", ".join(r.nets) or "no net"}: {r.changed_mm:g} mm of track '
                f'changed, {r.vias} vias added, {tries}' + (
                    f', {", ".join(r.neighbors)} laid anew in part' if r.neighbors else ''))
        return '\n'.join(rows + [x.text() for x in self.straightened])


class Blocked(Exception):
    """A candidate that comes to nothing.  net: the one that found no way; final: another
    candidate would end alike."""

    def __init__(self, why, obstacles=(), net='', final=False):
        super().__init__(why)
        self.obstacles, self.net, self.final = list(obstacles), net, final


# ------------------------------------------------------------------ the project's limits
class Limits:
    """Net classes and board constraints of the .kicad_pro."""

    def __init__(self, path):
        with open(path, encoding='utf-8') as f:
            self.pro = json.load(f)
        self.rules, self._classes = project_settings(self.pro)[1], {}

    def of(self, net):
        if net not in self._classes:
            self._classes[net] = net_class(self.pro, net) or {}
        return self._classes[net]

    def least(self, rule, default=0.0):
        value = self.rules.get(rule)
        return default if value is None else value

    def clearance(self, net):
        return max(self.of(net).get('clearance') or 0.2, self.least('min_clearance'))

    def apart(self, a, b):
        return max(self.clearance(a), self.clearance(b))

    def width(self, net):
        return max(self.of(net).get('track_width') or 0.25, self.least('min_track_width'))

    def via(self, net):
        d = max(self.of(net).get('via_diameter') or 0.6, self.least('min_via_diameter'))
        return d, max(self.of(net).get('via_drill') or 0.3,
                      self.least('min_through_hole_diameter'))


@contextmanager
def staged(ctx):
    """A copy of the edit's project with its sheets as it has them now: the rules are asked
    there, and KiCad fills the zones of candidates."""
    from ..project import load_project
    from ..session import write
    from ..transaction import _copy
    if 'sch' in vars(ctx):
        ctx.sch.settle()
    with TemporaryDirectory(prefix='kh-repair-') as tmp:
        p = _copy(ctx.project, os.path.join(os.path.realpath(tmp), 'project'))
        for path in ctx.sheets:
            write(os.path.join(p.root, path), ctx.text(path))
        yield load_project(p.pro)


def seen(project, tree, **known):
    """The rules' view of a tree of the board (rules.checks.Context)."""
    from ..rules.checks import Context
    out = Context(project)
    vars(out).update(board_tree=tree, **known)
    return out


def standing(node, x, y, rot):
    """A copy of a footprint at (x, y), turned to `rot`."""
    out = copy.deepcopy(node)
    sync._turn(out, (rot - sync._angle(node)) % 360)
    Item('', out).move(x, y)
    place = find(out, 'transform')
    if place:
        replace(place, 'rotate', rot)
    else:
        footprint_at(out)[3:] = [rot] if rot else []
    return out


# ------------------------------------------------------------------ routing in one area
class _Pen:
    """What Router.pair() draws with: it keeps the lines and vias, in the grid's mm."""

    def __init__(self, ends):
        self.lines, self.vias, self.ends = [], [], ends

    def track(self, pts, net, width, layer):
        self.lines.append((net, layer, list(pts), width))
        return []

    def via(self, at, net, d, drill):
        self.vias.append((net, at))

    def pad(self, spec):
        return self.ends[spec][0]


class _PairEnd:
    """One line's end of a pair, a pad or a cut track, as Router.pair() asks for it."""

    def __init__(self, net, layers):
        self.net, self.layers = net, layers

    def IsOnLayer(self, layer):
        return layer in self.layers

    def GetNetCode(self):
        return self.net

    GetNetname = GetNetCode


class Local(Router):
    """The router on the area of a candidate: its grid, pads and drawing are the candidate's,
    and a net's code is its name.  `soft`: UUIDs of tracks and vias that a path may cross at a
    price; they are cut afterwards.  `bare`: as if there were no pours and rule areas, to see
    what is in the way.  A grid of an area and not of the board, so that what is outside can't
    be reached."""

    def __init__(self, job, w, nets, width, clearance, via, start, soft=(), bare=False):
        limits, cu = job.limits, w.cu
        x0, y0, x1, y1 = w.inner.buffer(1.0).bounds
        p = job.policy.grid_mm
        # the changed pad's centre is a place of the grid: tracks leave it straight
        self.origin = tuple(s - math.ceil((s - lo) / p) * p for s, lo in zip(start, (x0, y0)))
        self.width, self.clearance, self.via, self.via_cost = width, clearance, via, VIA_MM
        self.layers, self.lid = list(cu.layers), {n: n for n in cu.layers}
        self.margin, self.chamfer, self.neck, self.cost = 1e3, 2.0, None, {}
        self.log, self.mine, self.pre, self._grow = [], {}, {}, 0.0
        self.job, self.w, self.nets = job, w, nets
        size = x1 - self.origin[0], y1 - self.origin[1]
        self.grid, self.soft = (Grid(
            *size, self.layers, p, clearance, width, via[0], via_drill=via[1],
            hole_gap=limits.least('min_hole_to_hole', 0.25)) for _ in range(2))
        window = box(x0, y0, x1, y1).buffer(clearance + width + 1.0)

        def add(net, layers, shape, grid=self.grid, **kw):
            if shape.intersects(window):
                more = limits.clearance(net) - clearance if net not in nets else 0.0
                shape = self.local(shape.buffer(more) if more > EPS else shape)
                for layer in layers:
                    grid.add(net or NONET, layer, shape, **kw)
        for kind in (w.tracks, w.vias):
            for uuid, x in kind.items():
                layers = [x.layer] if kind is w.tracks else x.layers
                add(x.net, layers, x.copper, self.soft if uuid in soft else self.grid)
                if kind is w.vias and x.copper.intersects(window):
                    self.grid.add_hole(*self.uv(x.at), x.drill)
        for q in w.pads:
            hole = q.kind == 'np_thru_hole'
            more = max(0.0, limits.least('min_hole_clearance', 0.25) - clearance) if hole else 0.0
            add('' if hole else q.net, q.layers, q.shape.buffer(more) if more else q.shape)
            if q.net in nets:                               # no via in or at a pad of its own
                add('', q.layers, q.shape, kinds=('via',), exact=False)
        usable = job.usable()
        for f in w.fills if not bare else ():               # a via may pass a plane, no track
            if f.net not in nets and f.net not in job.ground:
                add(f.net, [f.layer], f.geom, kinds=('track',), exact=f.layer in usable)
        for a in job.areas if not bare else ():
            if {'tracks', 'vias'} & a.bans and a.shape.intersects(window):
                for layer in a.layers:
                    self.grid.keep_out(layer, self.local(a.shape), 'tracks' in a.bans,
                                       'vias' in a.bans)
        edge = max(0.0, limits.least('min_copper_edge_clearance', 0.5) - clearance)
        add('', self.layers, window.difference(job.outline.buffer(-edge)))
        for layer, shape in job.learned:
            add('', [layer], shape, self.soft)
        self.region = np.zeros((self.grid.ny, self.grid.nx), bool)
        c = self.grid.cells(self.local(w.inner))
        if c is not None:
            j0, j1, i0, i1, m = c
            self.region[j0:j1, i0:i1] = m

    def local(self, shape):
        return translate(shape, -self.origin[0], -self.origin[1])

    def uv(self, p):
        return p[0] - self.origin[0], p[1] - self.origin[1]

    def page(self, p):
        return p[0] + self.origin[0], p[1] + self.origin[1]

    # what Router.pair() asks of the open board
    def net_code(self, net):
        return net

    def pair_class(self, net):
        return [None] * 4

    def pad(self, spec):
        return [self.d.ends[spec][1]]

    def add_item(self, t, pre=False):
        pass

    # ------------------------------------------------------------ one net
    def fits(self, net, layer, a, b, grid=None):
        return (grid or self.grid).clear(net, layer, LineString([a, b]).buffer(self.width / 2, 8),
                                         self.clearance)

    def cells(self, net, ends, free):
        """({cell: cost}, {cell: (End, the exact place there or None)}) of the ends of a route."""
        g, cost, where = self.grid, {}, {}

        def put(cell, c, end, at):
            if c < cost.get(cell, math.inf):
                cost[cell], where[cell] = c, (end, at)

        def stub(layer, end, at, cell, more=0.0):
            L, p = g.li(layer), (cell[0] * g.pitch, cell[1] * g.pitch)
            if not free[L, cell[1], cell[0]] or math.dist(p, at) > EPS and not self.fits(
                    net, layer, at, p):
                return False
            put((L, *cell), end.cost + more, end, at)
            return True

        def along(e):
            """Every place of a straight track, each joined square from the cell beside it."""
            (a, b, before), t = e.span, self.w.tracks[e.uuid]
            L, way = g.li(t.layer), substring(t.line, min(a, b), max(a, b))
            c = g.cells(self.local(way).buffer(0.75 * g.pitch))
            if c is None:
                return
            j0, j1, i0, i1, m = c
            for j, i in zip(*np.nonzero(m & free[L, j0:j1, i0:i1])):
                cell = int(i0 + i), int(j0 + j)
                s = t.line.project(Point(self.page((cell[0] * g.pitch, cell[1] * g.pitch))))
                s = next((x for x in (a, b) if abs(s - x) < g.pitch),
                         min(max(s, min(a, b)), max(a, b)))
                at, gone = joints.point_on(t, s), abs(s - a)
                end = e if before is None else changed(
                    e, upto=before + gone, kind=e.tail.stop if s == b and e.tail.stop in (
                        'junction', 'boundary') else e.kind)
                put((L, *cell), e.cost + (OLD_MM * gone if before is not None else 0.0),
                    changed(end, at=at), self.uv(at))
        for e in ends:
            if e.span is not None:
                along(e)
                continue
            if e.area is not None:                          # anywhere in a fill
                for layer in e.layers:
                    c = g.cells(self.local(e.area))
                    if c is not None:
                        j0, j1, i0, i1, m = c
                        for j, i in zip(*np.nonzero(m & free[g.li(layer), j0:j1, i0:i1])):
                            put((g.li(layer), int(i0 + i), int(j0 + j)), e.cost, e, None)
                continue
            at = self.uv(e.at)
            for layer in e.layers:
                if e.pad is None:
                    i, j = g.index(*at)
                    if math.dist(at, (i * g.pitch, j * g.pitch)) < g.pitch:
                        stub(layer, e, at, (i, j))
                    continue
                # a pad is left from its centre along its axes: square over a side or an end
                turn = math.radians(e.pad.rot)
                for k, half in enumerate((*e.pad.size, *e.pad.size)):
                    du, dv = math.cos(turn + k * math.pi / 2), -math.sin(turn + k * math.pi / 2)
                    for n in range(int((half / 2 + STUB_MM) / g.pitch) + 1):
                        s = n * g.pitch
                        i, j = (round(v / g.pitch) for v in (at[0] + du * s, at[1] + dv * s))
                        if not (0 <= i < g.nx and 0 <= j < g.ny):
                            break
                        if stub(layer, e, at, (i, j), s) and s > half / 2:
                            break
        return cost, where

    def route(self, net, starts, goals, usable, home):
        """(lines [(layer, points)], vias [point], start End, goal End), page mm, of the cheapest
        way from one of the ends to one of the others.  usable: the layers for tracks; home:
        those that the net is on there."""
        blocked = self.grid.blocked(net)
        free = ~blocked & self.region[None]
        s, at_s = self.cells(net, starts, free)
        t, at_t = self.cells(net, goals, free)
        if not s or not t:
            raise NoRoute('no free place at ' + ('the pad' if not s else 'what it has to join'))
        landing = {e.layers[0] for e in goals + starts if e.area is not None}
        cost = {self.grid.li(n): 1.0 if n in home else OTHER_LAYER if n in usable else PLANE_LAYER
                for n in {*usable, *landing}}
        path = self.grid.search(net, s, t, list(cost), cost, VIA_MM, TURN_MM, region=self.region,
                                blocked=None, dear=self.soft.blocked(net))
        (first, head), (last, end) = at_s[path[0]], at_t[path[-1]]
        lines, vias, runs = [], [], simplify(path)
        for k, (L, cells) in enumerate(runs):
            name = self.layers[L]
            fits = lambda a, b, name=name: self.fits(net, name, a, b)
            pts = _snapped([(i * self.grid.pitch, j * self.grid.pitch) for i, j in cells],
                           head if k == 0 else None, end if k == len(runs) - 1 else None, fits)
            # straighter, but across no neighbour that the path went round
            pts = straighten(pts, lambda a, b: fits(a, b) and self.fits(net, name, a, b, self.soft),
                             (lambda way: True) if k else None,
                             (lambda way: True) if k + 1 < len(runs) else None, tidy=True)
            pts = _long(_bends(chamfer(pts, self.chamfer * self.width, fits)), self.width, fits)
            lines.append((name, [self.page(p) for p in pts]))
            if k + 1 < len(runs):
                i, j = runs[k + 1][1][0]
                vias.append(self.page((i * self.grid.pitch, j * self.grid.pitch)))
        return lines, vias, first, last

    # ------------------------------------------------------------ a pair
    def two(self, nets, a, b, exits, gap, skew):
        """Router.pair() from a to b, each {net: (place, layers)}.  Returns the pen's (lines,
        vias) in page mm."""
        ends = {f'{end}.{net}': (self.uv(at), _PairEnd(net, layers))
                for end, of in (('a', a), ('b', b)) for net, (at, layers) in of.items()}
        self.d, (p, n) = _Pen(ends), nets
        try:
            self.pair(p, n, (f'a.{p}', f'a.{n}'), (f'b.{p}', f'b.{n}'), width=self.width, gap=gap,
                      via_gap=max(gap, self.clearance), max_skew=skew, exits=exits,
                      layers=self.job.usable(), region=self.local(self.w.inner))
        except ValueError as e:                             # no direction, no room in its gap
            raise NoRoute(str(e)) from e
        return ([(net, layer, [self.page(q) for q in pts]) for net, layer, pts, _ in self.d.lines],
                [(net, self.page(at)) for net, at in self.d.vias])


def _snapped(pts, head, end, fits):
    """The points of a path with its ends put exactly on `head` and `end`: the first corner
    slides along, so that no odd angle is left; where it can't, a short piece leads there."""
    out = list(pts)
    for exact_at, step in ((head, 1), (end, -1)):
        if exact_at is None:
            continue
        line = out[::step]
        a, new = line[0], None
        if math.dist(exact_at, a) < EPS:
            continue
        if len(line) > 2 and math.dist(exact_at, a) < 0.5:
            d, e = ((q[0] - p[0], q[1] - p[1]) for p, q in zip(line, line[1:3]))
            c = d[0] * e[1] - d[1] * e[0]
            off = line[1][0] - exact_at[0], line[1][1] - exact_at[1]
            along = (off[0] * e[1] - off[1] * e[0]) / c if abs(c) > EPS else -1
            q = exact_at[0] + along * d[0], exact_at[1] + along * d[1]
            left = (line[2][0] - q[0]) * e[0] + (line[2][1] - q[1]) * e[1]
            if along > 0 and left > 0 and fits(exact_at, q) and fits(q, line[2]):
                new = [exact_at, q, *line[2:]]
        elif len(line) == 2 and math.dist(exact_at, a) < 0.1 and fits(exact_at, line[1]):
            new = [exact_at, line[1]]
        out = (new or [exact_at, *line])[::step]
    return out


def _long(pts, width, fits):
    """Points of a line without pieces shorter than it is wide, where that fits: KiCad takes
    the ends of such a piece for one another and finds it dangling."""
    k = 0
    while k < len(pts) - 1 and len(pts) > 2:
        if math.dist(pts[k], pts[k + 1]) < width:
            for i in (j for j in (k, k + 1) if 0 < j < len(pts) - 1):
                if fits(pts[i - 1], pts[i + 1]):
                    del pts[i]
                    k = -1
                    break
        k += 1
    return pts


def _bends(pts):
    """Points of a line without those it goes straight through."""
    out = []
    for p in pts:
        if out and math.dist(out[-1], p) < NEAR:
            continue
        if len(out) > 1:
            (ax, ay), (bx, by) = out[-2:]
            u, v = (bx - ax, by - ay), (p[0] - bx, p[1] - by)
            if abs(u[0] * v[1] - u[1] * v[0]) < 1e-6 and u[0] * v[0] + u[1] * v[1] > 0:
                out[-1] = p
                continue
        out.append(p)
    return out


# ------------------------------------------------------------------ placing new parts
class _Part:
    """A footprint of the board as the placer takes it, in page mm."""

    def __init__(self, w, node, to_place=False):
        self.w, self.node, self.ref = w, node, str(reference(node))
        self.uuid, self._shapes = str(uuid_of(node)), {}
        at = footprint_at(node)
        self.side = 'bot' if find(node, 'layer')[1] == 'B.Cu' else 'top'
        self.home = at[1], at[2], sync._angle(node) % 360, self.side
        self.pos = None if to_place else self.home

    def place(self, *at):
        self.pos = at

    def shapes(self, rot):
        """(courtyard, [Pad], [(silkscreen layer, shape)]) turned to `rot`, at (0, 0)."""
        from ..rules.placement import board_parts
        if rot not in self._shapes:
            node = standing(self.node, 0, 0, rot)
            pads = self.w.pads_of(node)
            court = board_parts(S('kicad_pcb', node))[self.ref].courtyard
            if court is None:                               # KiCad has none to check either
                court = unary_union([p.shape for p in pads] or [Point(0, 0)]).envelope
            self._shapes[rot] = court, pads, silkscreen(node)
        return self._shapes[rot]

    def box(self, at=None):
        x, y, rot, _ = at or self.pos
        x0, y0, x1, y1 = self.shapes(rot)[0].bounds
        return x0 + x, y0 + y, x1 + x, y1 + y

    def pads(self, at=None):
        x, y, rot, _ = at or self.pos
        return [(p.num, p.at[0] + x, p.at[1] + y) for p in self.shapes(rot)[1]]

    def through(self, at=None, grow=0.25):
        x, y, rot, _ = at or self.pos
        return [(a + x - grow, b + y - grow, c + x + grow, d + y + grow)
                for p in self.shapes(rot)[1] if p.kind != 'smd'
                for a, b, c, d in [p.shape.bounds]]


class _Spots(Placer):
    """The placer, asking `clash(part, at)` too: the copper, silkscreen and rule areas that are
    there."""
    clash = staticmethod(lambda part, at: None)

    def why(self, part, at, gap=None):
        out = super().why(part, at, gap)
        return out if out != 'free' else self.clash(part, at) or out


def silkscreen(node):
    """[(layer, shape)] of a footprint's, or a board's, silkscreen; a text as its box."""
    from ..rules.placement import _font
    board = node[0] == 'kicad_pcb'
    to, out = (lambda x, y: (x, y)) if board else joints._turned(node), []
    ref = '' if board else str(reference(node))
    for x in node[1:]:
        layer = find(x, 'layer') if isinstance(x, list) else None
        if not layer or not str(layer[1]).endswith('.SilkS') or is_hidden(x):
            continue
        kind, at = str(x[0]).split('_')[-1], find(x, 'at')
        if x[0] == 'property' or kind == 'text':
            words = str(x[1] if board else x[2]).replace('${REFERENCE}', ref)
            if not at or not words.strip():
                continue
            high, thick = _font(x)
            wide = max(map(len, words.split('\n'))) * high + (thick or 0.15)
            tall = 1.4 * high * (words.count('\n') + 1)
            side = find(find(x, 'effects') or [], 'justify') or ()
            reach = wide if {'left', 'right'} & set(side) else wide / 2       # either way
            shape = box(-reach, -tall / 2, reach, tall / 2)
            shape = rotate(shape, -(at[3] if len(at) > 3 else 0), origin=(0, 0))
            out.append((str(layer[1]), translate(shape, *to(at[1], at[2]))))
            continue
        pts = [to(q[1], q[2]) for key in ('start', 'mid', 'end') for q in find_all(x, key)]
        pts += [to(q[1], q[2]) for q in find_all(find(x, 'pts') or [], 'xy')]
        if kind == 'circle' and find(x, 'center'):
            c = find(x, 'center')
            shape = Point(to(c[1], c[2])).buffer(math.dist(to(c[1], c[2]), pts[0])).exterior
        elif kind == 'rect' and len(pts) == 2:
            shape = LineString(pts).envelope.boundary
        elif len(pts) > 1:
            shape = LineString([*pts, *(pts[:1] if kind == 'poly' else [])])
        else:
            continue
        width = find(find(x, 'stroke') or [], 'width') or [0, 0.12]
        out.append((str(layer[1]), shape.buffer(max(width[1], 0.01) / 2)))
    return out


# ------------------------------------------------------------------ the repair
class Job:
    """One repair of a board: from `before`, the tree the edit found, and `tree`, what it has
    made of it."""

    def __init__(self, before, tree, parked, project, board, policy, moved=(), joins=()):
        from ..intent import NetNeed
        from ..rules.placement import is_crystal
        self.before, self.tree, self.parked = before, tree, parked
        self.project, self.board, self.policy = project, board, policy
        self.limits, self.joins = Limits(project.pro), joins
        self.old = Work(before, joints.copper(before), joints.locked(before))
        self.base = Work(tree, joints.copper(tree), joints.locked(tree))
        self.hand = sync.repairs(before, tree, parked)
        self.c = seen(project, tree, copper=self.base.cu)
        self.was = seen(project, before, copper=self.old.cu, intent=self.c.intent)
        self.view, self.ground = self.c.placement, frozenset(self.c.ground_nets)
        self.outline, self.areas = self.c.outline, joints.rule_areas(tree, self.base.cu)
        self.uses, self.need = self.c.net_uses, lambda net: self.view.nets.get(net, NetNeed())
        self.crystals = [r for r, p in self.c.board_parts.items() if is_crystal(p)]
        self.new = [p.uuid for p in self.hand.place]
        self.parts = list(dict.fromkeys([*moved, *(p.part for p in self.hand.pads)]))
        self.refs_old, self.refs = ({str(uuid_of(fp)): str(reference(fp)) for fp in find_all(
            t, 'footprint')} for t in (before, tree))
        self.spot_old, self.spot = sync._spots(self.old.cu), sync._spots(self.base.cu)
        self.key = {i: k for k, i in self.spot.items()}
        changed = {(p.part, p.pad) for p in self.hand.pads}
        self.changed = {k for k in {*self.spot_old, *self.spot} if k[:2] in changed}
        self.nets = [n for n in self.hand.nets if not sync._open(n)]
        self.zoned = {z.net for z in self.base.cu.copper_zones()}
        self.supplied = {p.net for p in self.base.pads if p.pintype in ('power_in', 'power_out')}
        self.pairs = [(n, partner(n)) for n in self.nets if n[-1:] in 'P+' and self.is_pair(n)
                      and partner(n) in self.nets]
        # from failed attempts: places to avoid, pads that a fill did not reach, the nets that
        # found no way, and whether a neighbour that could give way was in it
        self.learned, self.unfilled, self.first, self.wants = [], set(), [], False
        self.tried, self.spots, self._homes, self.attempts = {}, {}, {}, []
        self.printed = self._stood = None                             # read when parts are placed

    # -------------------------------------------------------------- what may change
    def is_pair(self, net):
        from ..intent import PAIR_KINDS
        return partner(net) in self.uses and all(
            self.need(x).kind in PAIR_KINDS for x in (net, partner(net)))

    def coupled(self, a, b):
        """Whether two nets are the lines of one pair, whose gap is its own."""
        return partner(a) == b and self.is_pair(a)

    def fixed(self, net):
        """Why a net's copper is not moved out of another's way, or None."""
        kind = self.uses[net].kind if net in self.uses else 'general'
        if not net:
            return 'copper of no net'
        if self.is_pair(net):
            return 'a line of a differential pair'
        if kind != 'general':
            return f'a {kind.replace("_", " ")} net'
        if net in self.zoned or net in self.supplied or self.need(net).current:
            return 'a power net'
        return None

    def stuck(self, w, uuid, net):
        """Why a track or via can't be cut in this attempt, or None."""
        if uuid in w.locked:
            return 'locked'
        if uuid in w.laid:
            return 'laid by this repair'
        if uuid in w.spare:
            return None
        if w.closed:
            return 'in the way'
        why = self.fixed(net)
        if why is None and net not in self.nets and net not in w.neighbors:
            if w.budget == 0:
                return 'a neighbouring net'
            if len(w.neighbors) >= w.budget:
                return f'more than {w.budget} neighbouring net' + 's' * (w.budget > 1)
        return why

    def obstacle(self, w, uuid, x, why=None):
        kind = 'track' if uuid in w.tracks else 'via'
        why = why or self.stuck(w, uuid, x.net) or 'in the way'
        at = x.a if kind == 'track' else x.at
        return Obstacle(kind=kind, uuid=uuid, net=x.net, locked=uuid in w.locked,
                        message=f'{kind} of {x.net or "no net"} at ({at[0]:g}, {at[1]:g}): {why}')

    # -------------------------------------------------------------- where a part stands
    def trouble(self, c, w, uuid):
        """{key: Obstacle}: what is wrong with where a part stands, but for its routing."""
        from ..rules.placement import (
            CONNECTOR_REF,
            _hole_keep,
            is_mounting_hole,
            mounting_holes,
            never_on_bottom,
        )
        refs, out = self.refs_old if c is self.was else self.refs, {}
        ref, ids = refs.get(uuid), {r: u for u, r in refs.items()}
        part = c.board_parts.get(ref)
        if part is None:
            return out
        yard = part.courtyard
        pads = [p for p in w.pads if p.part == uuid]

        def say(kind, key, message, **more):
            out[kind, key] = Obstacle(kind=kind, uuid=uuid, message=f'{ref}: {message}', **more)
        for r, q in c.board_parts.items():
            if r == ref or yard is None or q.courtyard is None:
                continue
            if q.side == part.side and yard.intersection(q.courtyard).area > 1e-4:
                say('courtyard', ids.get(r), f'its courtyard overlaps that of {r}')
        for q in w.pads:
            other = c.board_parts.get(q.ref)
            if q.part == uuid or other is None:
                continue
            if yard is not None and q.kind != 'smd' and other.side != part.side \
                    and yard.intersects(q.shape):
                say('side', q.part, f'it stands on a through-hole pad of {q.ref}, from the other '
                    'side')
            for p in pads:
                if p.kind != 'smd' and other.courtyard is not None and other.side != part.side \
                        and other.courtyard.intersects(p.shape):
                    say('side', q.part, f'its pad {p.num} comes out under {q.ref}')
                if set(p.layers) & set(q.layers) and (p.net != q.net or not p.net) and \
                        p.shape.distance(q.shape) < self.limits.apart(p.net, q.net) - 1e-4:
                    say('pad', (p.num, q.part, q.num), f'its pad {p.num} is too close to {q.ref} '
                        f'pad {q.num}', net=q.net)
        rim, least = self.outline.boundary, self.limits.least('min_copper_edge_clearance', 0.5)
        near = [p.num for p in pads if not self.outline.contains(p.shape)
                or rim.distance(p.shape) < least - 1e-4]
        if near:
            say('edge', 'copper', f'pad {", ".join(near)} less than {least:g} mm from the board '
                'edge')
        if yard is not None and not part.feature:
            if not self.outline.contains(yard):
                say('edge', 'out', 'its courtyard reaches over the board edge')
            elif rim.distance(yard) < self.view.edge - 1e-3 and ref not in self.view.overhang \
                    and not CONNECTOR_REF.match(ref):
                say('edge', 'near', f'its courtyard is less than {self.view.edge:g} mm from the '
                    'board edge')
        holes = mounting_holes(c)
        for x, y, d, name, r in holes if yard is not None else []:
            keep = _hole_keep(self.view, (x, y, d, name, r)).get(part.side, 0)
            if r != ref and Point(x, y).distance(yard) < keep - 1e-3:
                say('hole', r or (x, y), f'it stands under the screw of the hole at ({x:g}, {y:g})')
            for other, q in c.board_parts.items() if r == ref and is_mounting_hole(part) else []:
                if q.courtyard is not None and other != ref and \
                        Point(x, y).distance(q.courtyard) < keep - 1e-3:
                    say('hole', other, f'its screw would cover {other}')
        front = w.cu.layers[0 if part.side == 'top' else -1]
        body = yard if yard is not None else unary_union([p.shape for p in pads])
        for a in self.areas:
            if a.part != uuid and (
                    'footprints' in a.bans and front in a.layers and a.shape.intersects(body)
                    or 'pads' in a.bans and any(set(p.layers) & set(a.layers)
                                                and a.shape.intersects(p.shape) for p in pads)):
                say('keepout', a.uuid, f'the rule area {a.name or a.uuid} allows no part there')
        zone = self.view.zone_of(ref)
        if zone is not None and zone.region is not None and yard is not None \
                and not zone.region.buffer(1e-3).contains(yard):
            say('zone', zone.name, f'it lies outside its zone {zone.name!r}')
        if uuid in self.new and part.side == 'bot' and never_on_bottom(part):
            say('side', 'bottom', f'{never_on_bottom(part)} is not put on the bottom')
        return out

    def distances(self, c):
        """{key: Obstacle} of the group members too far from the pins they serve (L2)."""
        from ..rules.board import support_distances
        far, _ = support_distances(self.view, c.board_pad_map, self.crystals)
        return {('group', ref): Obstacle(kind='group', message=(
            f'{ref}: {d:g} mm from {what}, more than {limit:g} mm (intent.groups)'))
            for ref, d, what, limit in far}

    def edge_kept(self, c, uuid):
        """[Obstacle] for a part that stood over the board edge and now does not."""
        ref = self.refs.get(uuid)
        a, b = self.was.board_parts.get(self.refs_old.get(uuid)), c.board_parts.get(ref)
        if a is None or b is None or a.courtyard is None or b.courtyard is None \
                or a.feature or self.outline.contains(a.courtyard) \
                or not self.outline.contains(b.courtyard):
            return []
        return [Obstacle(kind='edge', uuid=uuid, message=(
            f'{ref}: it stands over the board edge, as its mating face has to, and would end up '
            f'{self.outline.boundary.distance(b.courtyard):.2f} mm inside'))]

    def land(self, w):
        """Blocked unless the changed parts can stand where they are; copper that lies under
        their pads is cut."""
        c = seen(self.project, w.result(), intent=self.c.intent)
        found = {}
        for uuid in self.parts:
            old = self.trouble(self.was, self.old, uuid)
            found.update({k + (uuid,): o for k, o in self.trouble(c, w, uuid).items()
                          if k not in old})
            found.update({('edge', 'left', uuid): o for o in self.edge_kept(c, uuid)})
        old = self.distances(self.was)
        found.update({k: o for k, o in self.distances(c).items() if k not in old})
        if found:
            raise Blocked('a part can not stand there', found.values(), final=not self.new)
        for k in self.changed & self.spot.keys():
            p = w.pads[self.spot[k]]
            self.push(w, p.net, [(p.layers, p.shape)])

    # -------------------------------------------------------------- new parts
    def serves(self, w, ref, pads):
        """(options and anchors for the placer) of a new part: the pins of its group, those the
        edit connected it to, or a part that shares a net with it, an IC first."""
        from ..rules.placement import IC_REF
        from ..schematic import natural
        there = {(p.ref, p.num) for p in w.pads if p.part not in self.new or p.part in w.placed}
        for g in self.view.groups:
            for i, m in enumerate(g.members):
                near = [p for n in m.near for p in [tuple(n.split('.', 1))] if p in there]
                if m.ref == ref and (near or g.ic):
                    names = {r for r, _ in there}
                    earlier = [r for r in (g.ic, *(x.ref for x in g.members[:i])) if r in names]
                    if near or earlier:
                        return ({'near': near} if near else {}), earlier or [near[0][0]]
        near = list(dict.fromkeys(tuple(q) for pins in self.joins
                                  if any(q[0] == ref for q in pins) for q in pins
                                  if q[0] != ref and tuple(q) in there))
        if near:
            return {'near': near}, [near[0][0]]
        mine = {p.net for p in pads if p.net} - self.ground
        by = sorted({p.ref for p in w.pads if (p.ref, p.num) in there and p.net in mine},
                    key=lambda r: (not IC_REF.match(r), natural(r)))
        if not by:
            raise Blocked(f'{ref} shares no net with a part on the board', [Obstacle(
                kind='place', message=f'{ref}: nothing to place it near: name the pins it serves '
                'in intent.groups, or move it there with ctx.footprint().move()')])
        return {}, by[:1]

    def place(self, w, margin):
        """Put the parked parts where they serve, one after another, no further off than the
        margin.  Blocked when there is no spot, for good at the last margin."""
        from ..rules.placement import _hole_keep, mounting_holes
        w.placed = set()
        if not self.new:
            return
        nodes = {u: n for u, n in w.items.items() if n[0] == 'footprint'}
        holes = [(h[0], h[1], _hole_keep(self.view, h)) for h in mounting_holes(self.c)]
        inner = self.outline.buffer(-self.view.edge)
        if self._stood is None:
            self._stood = {p.ref: p for u, n in nodes.items() if u not in self.new
                           for p in [_Part(self.base, n)]}
        parts = dict(self._stood)
        for uuid in self.new:
            part = _Part(w, nodes[uuid], True)
            opts, anchors = self.serves(w, part.ref, [p for p in w.pads if p.part == uuid])
            side = parts[anchors[0]].side
            if side != part.side:
                part = _Part(w, self.over(part.node), True)
            hub = Point(parts[anchors[0]].home[:2])
            around = {r: q for r, q in parts.items() if box(*q.box()).distance(hub) < 40.0
                      or r in anchors or r in {n for n, _ in opts.get('near', ())}}
            zone, front = self.view.zone_of(part.ref), w.cu.layers[0 if side == 'top' else -1]
            room = inner.difference(unary_union([
                a.shape for a in self.areas if a.part != uuid and 'footprints' in a.bans
                and front in a.layers]))
            if zone is not None and zone.region is not None:
                room = room.intersection(zone.region)
            shapely.prepare(room)
            placer = _Spots(
                {**around, part.ref: part}, {(p.ref, p.num): p.net for p in w.pads},
                inside=lambda b, room=room: room.contains(box(*b)), gap=self.view.gap,
                ic_gap=self.view.ic_gap, holes=holes, overhang=self.view.overhang,
                ground_nets=self.ground, reach=min(16.0, margin))
            placer.clash = self.clash(w, uuid, side)
            try:
                if room.is_empty:
                    raise RuntimeError(f'{part.ref}: no free spot: no area of the board allows it')
                x, y, rot, _ = placer.auto(part, {**opts, 'side': side}, anchors)
            except RuntimeError as e:
                raise Blocked(str(e), [Obstacle(kind='place', uuid=uuid, message=str(e))],
                              final=room.is_empty or margin >= min(
                                  16.0, self.policy.max_margin_mm)) from e
            w.put(standing(part.node, x, y, rot))
            w.placed.add(uuid)
            parts[part.ref] = part
            self.spots[uuid] = x, y, rot

    def clash(self, w, uuid, side):
        """clash(part, at) for _Spots: what the part would lie on, or None."""
        if self.printed is None:
            self.printed = [s for node in [w.tree, *(
                n for u, n in w.items.items() if n[0] == 'footprint' and u not in self.new)]
                for s in silkscreen(node)]
        cu = [(x.copper, x.net, (x.layer,), 'track') for x in w.tracks.values()]
        cu += [(x.copper, x.net, x.layers, 'via') for x in w.vias.values()]
        cu += [(x.shape, x.net, x.layers, 'pad') for x in w.pads if x.part != uuid]
        front = w.cu.layers[0 if side == 'top' else -1]
        letter = front[0]
        silk = [s for layer, s in [*self.printed, *(
            m for u in w.placed for m in silkscreen(w.nodes[u]))] if layer[0] == letter]
        copper, printed = (shapely.STRtree(x) for x in ([c[0] for c in cu], silk))
        openings = shapely.STRtree([c[0] for c in cu if c[3] == 'pad' and front in c[2]])
        most = max([self.limits.clearance(n) for n in {c[1] for c in cu}], default=0.2)
        areas = [a for a in self.areas if a.part != uuid and {'footprints', 'pads'} & a.bans]

        def clash(part, at):
            x, y, rot, _ = at
            if any(math.dist((x, y), t[:2]) < 1.0 and rot == t[2]
                   for t in self.tried.get(uuid, ())):
                return 'tried already'
            yard, pads, marks = part.shapes(rot)
            for p in pads:
                shape = translate(p.shape, x, y)
                for i in copper.query(shape.buffer(most)):
                    other, net, layers, kind = cu[i]
                    # a via of its own net would draw the solder off, a track may lead there
                    same = net == p.net and net
                    if set(layers) & set(p.layers) and not (same and kind == 'track') and \
                            shape.distance(other) < (0.1 if same else
                                                     self.limits.apart(net, p.net)):
                        return f'pad {p.num} on a {kind} of {net or "no net"}'
                if len(printed.query(shape.buffer(SILK_MM), predicate='intersects')):
                    return f'pad {p.num} on silkscreen'
                if any('pads' in a.bans and set(a.layers) & set(p.layers)
                       and a.shape.intersects(shape) for a in areas):
                    return 'in a rule area'
            body = translate(yard, x, y)
            if any('footprints' in a.bans and front in a.layers and a.shape.intersects(body)
                   for a in areas):
                return 'in a rule area'
            for layer, mark in marks:
                mark = translate(mark, x, y).buffer(SILK_MM) if layer[0] == letter else None
                if mark is not None and (len(printed.query(mark, predicate='intersects'))
                                         or len(openings.query(mark, predicate='intersects'))):
                    return 'its silkscreen on another part'
            return None
        return clash

    def over(self, node):
        """A parked footprint turned over to the other side by KiCad."""
        from ..tools import kicad_command
        from . import ipc
        frame = [x for x in self.tree[1:] if isinstance(x, list) and x[0] in sync.FRAME]
        path = os.path.join(os.path.dirname(self.project.root), 'side.kicad_pcb')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(exact(S('kicad_pcb', *frame, node)))
        made = parse(ipc.native_text(path, kicad_command(), flip=[uuid_of(node)]))
        out, = find_all(made, 'footprint')
        out[:] = [x for x in out if not isinstance(x, list) or x[0] not in (
            'version', 'generator', 'generator_version')]
        if find(node, 'at') and find(out, 'transform'):       # the file has KiCad 10's
            find(out, 'transform')[:] = footprint_at(out)
        return out

    # -------------------------------------------------------------- one candidate
    def attempt(self, margin, budget):
        """A Work with every changed net joined.  Blocked when there is no way."""
        w = self.base.copy()
        w.budget, w.neighbors, w.spare = budget, [], set()
        w.spots = self.spots = {}
        w.anchors, w.direct, w.laid, w.vias_added, w.closed = [], True, {}, 0, False
        w.unfilled = frozenset(i for k, i in self.spot.items() if k in self.unfilled)
        w.expected = frozenset(i for k, i in self.spot.items() if k in self.changed) - w.unfilled
        self.place(w, margin)
        around = []
        for uuid in self.parts:
            shapes = [p.shape for places, pads in ((self.spot_old, self.old.pads),
                                                   (self.spot, w.pads))
                      for k, i in places.items() if k[0] == uuid and k in self.changed
                      for p in [pads[i]]]
            around += [unary_union(shapes).convex_hull] if shapes else []
        w.outer = unary_union([g.buffer(margin) for g in around]).intersection(self.outline)
        w.inner = unary_union([g.buffer(max(margin - self.inset(), 0.05)) for g in around]
                              ).intersection(self.outline)
        self.loosen(w)
        w.spare = {node[1] for net in self.nets for nc in [Net(w, net)]
                   for loose in loose_ends(w, nc)
                   for node, *_ in tail(nc, *loose, w.inner).stretches}
        self.land(w)
        for pair in self.pairs:
            self.join_pair(w, *pair)
        nets = sorted(self.nets, key=lambda n: self.first.index(n) if n in self.first
                      else len(self.first))
        for net in nets:
            self.join(w, net)
        w.closed = True                                     # now join what was cut, and cut no more
        for net in [*nets, *w.neighbors]:
            self.join(w, net)
        self.check(w)
        return w

    def inset(self):
        """How far inside its area a path stays, so that its copper, and what is cut to clear it,
        do too."""
        return max([self.width(n) / 2 + self.limits.clearance(n) for n in self.nets],
                   default=0.0) + 0.3

    def loosen(self, w):
        """Note the ends of the copper that led to the pads as they were."""
        for k in self.changed & self.spot_old.keys():
            p = self.old.pads[self.spot_old[k]]
            for uuid, t in w.tracks.items():
                was = self.old.tracks.get(uuid)
                if was is not None and was.net == p.net and t.layer in p.layers:
                    w.loose += [(('t', uuid), end) for end, at in ((0, t.a), (1, t.b))
                                if p.shape.distance(Point(at)) <= EPS]
            w.loose += [(('v', uuid), None) for uuid, v in w.vias.items()
                        if uuid in self.old.vias and self.old.vias[uuid].net == p.net
                        and p.shape.distance(Point(v.at)) <= EPS]

    def width(self, net):
        """That of the widest track that led to the net's changed pads, else its class's."""
        led = [t.width for k in self.changed & self.spot_old.keys()
               for p in [self.old.pads[self.spot_old[k]]]
               for u, t in self.old.tracks.items() if t.net == p.net and t.layer in p.layers
               and any(p.shape.distance(Point(e)) <= EPS for e in (t.a, t.b))
               if self.base.tracks[u].net == net] if self.changed else []
        return max(led, default=self.limits.width(net))

    def homes(self, keys):
        """{pad key: (net, piece)} before the edit, of these pads."""
        for net in {self.old.pads[self.spot_old[k]].net for k in keys if k in self.spot_old}:
            if net and net not in self._homes:
                own = {i: k for k, i in self.spot_old.items()}
                self._homes[net] = {own[i]: (net, n) for n, piece in enumerate(
                    Net(self.old, net).islands()) for kind, i in piece if kind == 'p'}
        return {k: v for of in self._homes.values() for k, v in of.items()}

    def tidy(self, w, net):
        """(Net, [Tail]) once the copper that leads from nothing to nothing is gone."""
        while True:
            nc = Net(w, net)
            tails = [tail(nc, *loose, w.inner) for loose in loose_ends(w, nc)]
            idle = next((t for t in tails if t.stop == 'nothing'), None)
            if idle is None:
                return nc, tails
            trim(w, idle)

    def pieces(self, nc, tails=()):
        """[(island, island)]: the pieces of a net that have to be joined."""
        shut = {t.node for t in tails if not t.open}
        found = [(g, [self.key[i] for kind, i in g if kind == 'p']) for g in nc.islands()]
        pads = [g for g, keys in found if keys]
        keys = [keys for _, keys in found if keys]
        # copper without a pad that can't go has to lead somewhere too
        return [(pads[i], pads[j]) for i, j in sync.apart(keys, self.homes(sum(keys, [])))] + [
            (g, other) for g, own in found if not own and g & shut for other in pads]

    def join(self, w, net):
        """Join the pieces of a net that the edit parted, and take off what is left over."""
        for _ in range(ROUNDS):
            nc, tails = self.tidy(w, net)
            open_ = self.pieces(nc, tails)
            if open_:
                if self.is_pair(net):
                    raise Blocked(f'{net} is one line of a pair', [Obstacle(
                        kind='pair', net=net, message=f'{net} is a line of a differential pair: '
                        'here both lines are routed, from one part to where they run side by '
                        'side, or neither. Route it by hand')], net)
                self.connect(w, nc, tails, open_)
                continue
            if not tails:
                return
            t = tails[0]
            if not t.open:
                uuid = t.node[1]
                x = nc.items[t.node]
                raise Blocked(f'copper of {net} would end where its pad was', [
                    self.obstacle(w, uuid, x, 'locked, and leads nowhere now') if uuid in w.locked
                    else Obstacle(kind='region', uuid=uuid, net=net, message=f'the track of {net} '
                                  'that is left over goes on outside the area')], net)
            trim(w, t)
        raise Blocked(f'{net} does not come together', net=net)

    def ends(self, w, nc, islands, tails):
        """[End] where a route may leave or reach these pieces."""
        out = []
        # where the fill did not reach a pad, copper that ends in it beside the pad is no help
        bare = {n for i in w.unfilled if w.pads[i].net == nc.name for n in w.pads[i].layers}
        for g in islands:
            mine = [t for t in tails if t.node in g]
            shut = [t for t in mine if not t.open]
            for t in shut[:1] or mine:
                spans = {k[1]: (a, b, before) for k, a, b, before in t.stretches
                         if k[0] == 't' and w.tracks[k[1]].mid is None}
                out += [changed(e, cost=OLD_MM * e.cost) for e in t.ends if e.uuid not in spans]
                for uuid, span in spans.items():
                    x = w.tracks[uuid]
                    out.append(End(joints.point_on(x, span[0]), (x.layer,), 'track', uuid,
                                   OLD_MM * span[2], t, span=span))
            if shut:
                continue
            rest = OLD_MM * sum(t.total for t in mine)
            dead = {s[0]: s for t in mine for s in t.stretches}
            for k in g:
                x = nc.items[k]
                if k[0] == 'p':
                    if w.inner.intersects(x.shape):
                        out.append(End(x.at, x.layers, 'pad', x.part, rest, pad=x))
                elif k[0] == 'f':
                    room = x.geom.buffer(-self.limits.via(nc.name)[0] / 2).intersection(w.inner)
                    if not room.is_empty and x.layer not in bare:
                        out.append(End((),(x.layer,), 'zone', w.cu.zones[x.zone].uuid, rest,
                                       area=room))
                elif k[0] == 'v':
                    if k not in dead and w.inner.covers(Point(x.at)):
                        out.append(End(x.at, x.layers, 'via', x.uuid, rest))
                elif x.copper.intersects(w.inner):
                    _, start, stop, _ = dead.get(k, (k, 0.0, 0.0, 0.0))
                    a, b = (0.0, x.length) if k not in dead else (
                        (stop, x.length) if stop > start else (0.0, stop))
                    if k in dead and b - a < NEAR:
                        continue
                    if x.mid is None and b - a > NEAR:
                        out.append(End(joints.point_on(x, a), (x.layer,), 'track', x.uuid, rest,
                                       span=(a, b, None)))
                    else:                                   # an arc is joined at its ends
                        out += [End(at, (x.layer,), 'track', x.uuid, rest) for at in (x.a, x.b)
                                if w.inner.covers(Point(at))]
        return out

    def usable(self):
        """The copper layers for tracks: the outer ones, and inner ones that have some."""
        cu = self.base.cu
        kinds = {str(x[1]): str(x[2]) for x in (find(self.tree, 'layers') or [])[1:]
                 if isinstance(x, list) and len(x) > 2}
        return [n for n in cu.layers if cu.outer(n) or kinds.get(n) != 'power'
                and any(t.layer == n for t in cu.tracks)]

    def connect(self, w, nc, tails, open_):
        """Lay one route between two pieces, cut what it crosses, and drop the old way.  open_:
        pieces()."""
        net = nc.name
        moved = lambda g: any(k[0] == 'p' and self.key[k[1]] in self.changed for k in g)
        one = min((g for pair in open_ for g in pair), key=lambda g: (not moved(g), len(g)))
        others = [b if a is one else a for a, b in open_ if one is a or one is b]
        starts = self.ends(w, nc, [one], tails)
        goals = self.ends(w, nc, others, tails)
        if not starts or not goals:
            raise Blocked(f'nothing of {net} to join within the area', [Obstacle(
                kind='region', net=net, message=f'{net}: what it has to join lies outside the '
                'area')], net)
        lost = [w.tracks[t.node[1]].width for t in tails if t.node[1] in w.tracks]
        width = self.width(net) if net in self.nets else max(lost, default=self.limits.width(net))
        start = next((e.at for e in starts if e.pad is not None), None) or next(
            (e.at for e in starts if e.at), w.inner.centroid.coords[0])
        args = [net], width, self.limits.clearance(net), self.limits.via(net), start
        home = {t.layer for t in w.tracks.values() if t.net == net
                and t.copper.intersects(w.inner)} or set(starts[0].layers)
        soft = {u for kind in (w.tracks, w.vias) for u, x in kind.items()
                if x.net != net and self.stuck(w, u, x.net) is None}
        try:
            lines, vias, first, last = Local(self, w, *args, soft).route(
                net, starts, goals, self.usable(), home)
        except NoRoute as e:
            raise Blocked(f'{net}: {e}', self.blocking(w, args, starts, goals, home), net) from e
        self.draw(w, [(net, *line) for line in lines], [(net, at) for at in vias], width)
        for e in (last, first):
            if e.tail is not None:
                trim(w, e.tail, e.upto)
            if not any(e.pad is w.pads[self.spot[k]] for k in self.changed & self.spot.keys()):
                at = e.at or lines[-1][1][-1]
                w.anchors.append(Anchor(net=net, at=[round(v, 4) for v in at], kind=e.kind,
                                        layers=list(e.layers), uuid=e.uuid))
        run = sum(LineString(p).length for _, p in lines if len(p) > 1)
        crow = math.dist(first.at, last.at) if first.at and last.at else run
        w.direct = w.direct and run <= DETOUR * crow + 0.5

    def draw(self, w, lines, vias, width):
        """Put routes on the candidate and clear their way."""
        for net, layer, pts in lines:
            made = [t for a, b in zip(pts, pts[1:]) for t in [w.lay(net, layer, a, b, width)] if t]
            w.laid.update((t.uuid, t) for t in made)
            self.push(w, net, [((layer,), t.copper) for t in made])
        for net, at in vias:
            v = w.drill(net, at, *self.limits.via(net))
            w.vias_added += 1
            w.laid[v.uuid] = v
            self.push(w, net, [(v.layers, v.copper)])

    def blocking(self, w, args, starts, goals, home):
        """[Obstacle] on the way that a route would take if tracks and vias gave way: those that
        it can't have moved."""
        items, net = {**w.tracks, **w.vias}, args[0][0]
        for bare in (False, True):                          # then pours and rule areas too
            try:
                lines, vias, *_ = Local(self, w, *args, set(items), bare).route(
                    net, starts, goals, self.usable(), home)
                break
            except NoRoute:
                continue
        else:
            return [Obstacle(kind='region', net=net, message=f'{net}: no room between the pads '
                             'and edges of the area')]
        shapes = [((layer,), LineString(p).buffer(args[1] / 2)) for layer, p in lines if len(p) > 1]
        shapes += [(w.cu.layers, Point(at).buffer(args[3][0] / 2)) for at in vias]
        hit = [(u, x) for u, x in items.items()
               if x.net != net and self.meets(x, x.net, net, shapes)]
        out = [self.obstacle(w, u, x) for u, x in hit if self.stuck(w, u, x.net)] or [
            self.obstacle(w, u, x) for u, x in hit]
        on = lambda layers, shape: any(set(layers) & set(n) and s.intersects(shape)
                                       for n, s in shapes)
        for a in self.areas if bare else []:
            if {'tracks', 'vias'} & a.bans and on(a.layers, a.shape):
                out.append(Obstacle(kind='keepout', uuid=a.uuid, message=f'the rule area '
                                    f'{a.name or a.uuid} allows no copper of {net} there'))
        for i in {f.zone for f in w.fills if f.net not in (net, *self.ground)
                  and on([f.layer], f.geom)} if bare else ():
            z = w.cu.zones[i]
            out.append(Obstacle(kind='pour', uuid=z.uuid, net=z.net, message=f'the pour of {z.net} '
                                'is not cut by a repair'))
        return out

    # -------------------------------------------------------------- clearing the way
    def meets(self, x, net, other, shapes):
        """Whether a track or via is closer than its clearance to one of [(layers, shape)]."""
        layers, need = getattr(x, 'layers', None) or (x.layer,), self.limits.apart(net, other)
        return any(set(layers) & set(on) and s.distance(x.copper) < need - 1e-4
                   for on, s in shapes)

    def push(self, w, net, shapes):
        """Cut the tracks and vias of other nets that new copper comes too close to.  Blocked for
        one that may not be touched."""
        zone = unary_union([s for _, s in shapes])
        reach = zone.buffer(1.0)
        for uuid, x in [*w.tracks.items(), *w.vias.items()]:
            if x.net == net or not x.copper.intersects(reach) \
                    or self.coupled(net, x.net) \
                    or uuid not in w.tracks and uuid not in w.vias \
                    or not self.meets(x, x.net, net, shapes):
                continue
            why = self.stuck(w, uuid, x.net)
            if why:
                raise Blocked(f'{net}: {why}', [self.obstacle(w, uuid, x, why)], net)
            if x.net not in self.nets and x.net not in w.neighbors:
                w.neighbors.append(x.net)
            self.cut(w, uuid, x, zone.buffer(self.limits.apart(net, x.net) + 0.02))

    def cut(self, w, uuid, x, zone):
        """Take the part of a track that lies in a zone off, or a whole arc or via."""
        nc = Net(w, x.net)
        node = ('t' if uuid in w.tracks else 'v', uuid)
        if node[0] == 'v':
            near = [(o, end) for o in nc.touch[node] if o[0] == 't'
                    for end in nc.ends_at(o, node, x.at)[:1]]
            w.drop(uuid)
            w.loose += near
            return
        way = x.line.intersection(zone.buffer(x.width / 2))
        at = [x.line.project(Point(p)) for p in shapely.get_coordinates(way)] or [0.0, x.length]
        p, q = min(at), max(at)
        if x.mid is not None:
            p, q = 0.0, x.length
        stays = x.width / 2 + NEAR                           # no stump shorter than it is wide
        p, q = 0.0 if p < stays else p, x.length if x.length - q < stays else q
        if not w.outer.covers(LineString([joints.point_on(x, s) for s in (p, q)])
                              if q - p > EPS else Point(joints.point_on(x, p))):
            raise Blocked(f'{x.net} would have to be cut outside the area', [self.obstacle(
                w, uuid, x, 'it goes on outside the area')], x.net)
        for o, where in nc.touch[node].items():
            if o[0] == 't' and any(p - stays <= s <= q + stays for s in where):
                w.loose += [(o, end) for end in (0, 1) if node in nc.at_end(o, end)]
        a, b = joints.point_on(x, p), joints.point_on(x, q)
        if p <= 0.0 and q >= x.length:
            w.drop(uuid)
        elif p <= 0.0:
            w.reshape(uuid, b, x.b)
            w.loose.append((node, 0))
        else:
            w.reshape(uuid, x.a, a)
            if q < x.length:
                new = w.lay(x.net, x.layer, b, x.b, x.width)
                w.cut_from[new.uuid] = w.cut_from.get(uuid, uuid)
                w.loose += [(('t', new.uuid), 0)] + [
                    (('t', new.uuid), 1)] * ((node, 1) in w.loose)
                w.spare |= {new.uuid} if uuid in w.spare else set()
            w.loose.append((node, 1))

    # -------------------------------------------------------------- pairs
    def join_pair(self, w, p, n):
        """Route both lines of a pair together, from the part's pads to where their old tracks
        still run side by side, or to the pads they led to."""
        sides, why = {}, None
        for net in (p, n):
            nc, tails = self.tidy(w, net)
            sides[net] = nc, tails, self.pieces(nc, tails)
        if not any(open_ for _, _, open_ in sides.values()):
            return
        ends = {}
        for net, (nc, tails, open_) in sides.items():
            pads = [nc.items[k] for pair in open_ for g in pair for k in g if len(g) == 1
                    and k[0] == 'p' and self.key[k[1]] in self.changed]
            if len(open_) != 1 or len(pads) != 1 or len(tails) != 1 \
                    or not tails[0].stretches or tails[0].node[0] != 't':
                why = f'{net} is not one track to one pad of the part'
            else:
                ends[net] = nc, pads[0], tails[0]
        if why is None and ends[p][1].part != ends[n][1].part:
            why = 'its lines come from two parts'
        if why is None:
            width = w.tracks[ends[p][2].node[1]].width
            blocked, best = Blocked('its lines run side by side nowhere in the area'), None
            for a, b, joined, cuts, exits, gap in self.side_by_side(ends[p], ends[n], width):
                trial = w.copy()
                trial.anchors, trial.laid = list(w.anchors), dict(w.laid)
                trial.neighbors, trial.spare = list(w.neighbors), set(w.spare)
                for net, upto in cuts.items():
                    trim(trial, ends[net][2], upto)
                kept = trial.length(p) - trial.length(n)
                try:
                    lines, vias = Local(
                        self, trial, [p, n], width, min(self.limits.clearance(p), gap),
                        self.limits.via(p), ends[p][1].at, trial.spare).two(
                            (p, n), a, b, exits, gap,
                            max(0.0, self.skew_limit(p, n) - abs(kept)))
                    self.draw(trial, lines, vias, width)
                    self.check_skew(trial, p, n)
                except NoRoute as e:
                    blocked = Blocked(str(e))
                    continue
                except Blocked as e:
                    blocked = e
                    continue
                for (net, (at, layers)), uuid in zip(b.items(), joined):
                    trial.anchors.append(Anchor(
                        net=net, at=[round(v, 4) for v in at], layers=list(layers),
                        kind='pad' if exits is None else 'track', uuid=uuid))
                if best is None or trial.changed_mm() < best.changed_mm() - NEAR:
                    best = trial
            if best is not None:
                vars(w).update(vars(best))
                return
            if blocked.obstacles:
                raise blocked
            why = str(blocked)
        raise Blocked(f'{p} / {n}: {why}', [Obstacle(
            kind='pair', net=p, message=f'{p} / {n}: {why}. Both lines of a pair are routed or '
            'neither, and nothing is moved out of their way')], p)

    def side_by_side(self, one, two, width):
        """The places where a pair can be taken up, the shortest first: (the pads' ends, the
        others, the UUIDs there, {net: mm of its tail to take off}, exits, gap)."""
        (nc_p, pad_p, tail_p), (nc_n, pad_n, tail_n) = one, two
        a = {q.net: (q.at, q.layers) for q in (pad_p, pad_n)}
        mid = [sum(v) / 2 for v in zip(pad_p.at, pad_n.at)]
        found = []
        for e in tail_p.ends:
            if e.kind not in ('track', 'junction', 'boundary'):
                continue
            t = self.base.tracks.get(e.uuid)
            if t is None or t.mid is not None or t.width != width or t.length < NEAR:
                continue
            d = (t.b[0] - t.a[0]) / t.length, (t.b[1] - t.a[1]) / t.length
            for (kind, uuid), start, stop, before in tail_n.stretches:
                o = self.base.tracks.get(uuid)
                if kind == 'v' or o.mid is not None or o.layer != t.layer or o.width != width \
                        or o.length < NEAR:
                    continue
                f = (o.b[0] - o.a[0]) / o.length, (o.b[1] - o.a[1]) / o.length
                s = o.line.project(Point(e.at))
                at = joints.point_on(o, s)
                off = at[0] - e.at[0], at[1] - e.at[1]
                gap = math.hypot(*off) - width
                if abs(d[0] * f[1] - d[1] * f[0]) > 1e-3 or abs(off[0] * d[0] + off[1] * d[1]) \
                        > 1e-3 or not 0 < gap < 6 * width \
                        or not min(start, stop) - EPS <= s <= max(start, stop) + EPS:
                    continue
                # out of the cut, back the way the old line came
                came = next(x for x in tail_p.stretches if x[0] == ('t', e.uuid))
                back = (-d[0], -d[1]) if came[2] > came[1] else d
                cuts = {pad_p.net: e.upto, pad_n.net: before + abs(s - start)}
                b = {pad_p.net: (e.at, (t.layer,)), pad_n.net: (at, (o.layer,))}
                centre = (e.at[0] + at[0]) / 2, (e.at[1] + at[1]) / 2
                found.append((OLD_MM * sum(cuts.values()) + 2 * math.dist(mid, centre),
                              (a, b, (e.uuid, uuid), cuts, (None, back), round(gap, 6))))
        found.sort(key=lambda x: x[0])
        out = [x for _, x in found[::max(1, len(found) // PAIR_TRIES)][:PAIR_TRIES]]
        held = [next((nc.items[o] for o in nc.touch[t.stretches[-1][0]] if o[0] == 'p'), None)
                if t.stop == 'pad' else None for nc, t in ((nc_p, tail_p), (nc_n, tail_n))]
        if all(held) and held[0].part == held[1].part:
            gap = out[0][-1] if out else self.limits.of(pad_p.net).get('diff_pair_gap') or 0.2
            out.append((a, {q.net: (q.at, q.layers) for q in held}, [q.part for q in held],
                        {pad_p.net: None, pad_n.net: None}, None, gap))
        return out

    def skew_limit(self, p, n):
        limits = [m for m in (self.need(p).max_skew, self.need(n).max_skew) if m is not None]
        return min(limits) if limits else abs(self.old.length(p) - self.old.length(n)) + SKEW_MM

    def check_skew(self, w, p, n):
        after, limit = abs(w.length(p) - w.length(n)), self.skew_limit(p, n)
        if after > limit + 1e-3:
            raise Blocked(f'{p} / {n}: skew', [Obstacle(
                kind='skew', net=p, message=f'{p} / {n}: its lines would differ by {after:.3f} mm, '
                f'more than {limit:.3f} mm')], p)

    # -------------------------------------------------------------- the verdict
    def check(self, w):
        """Blocked unless all that differs is what a repair may change: in the area, of its nets,
        not locked, and clear of everything else."""
        items = {**self.base.tracks, **self.base.vias}
        allowed, room, differs = {*self.nets, *w.neighbors}, w.outer.buffer(1e-3), {}
        for uuid in w.nodes:
            pair = items.get(uuid), w.tracks.get(uuid) or w.vias.get(uuid)
            for x in filter(None, pair):
                if uuid in w.locked or x.net not in allowed:
                    raise Blocked('an edit out of scope', [self.obstacle(
                        w, uuid, x, 'not for a repair to change')])
                for layer in getattr(x, 'layers', None) or (x.layer,):
                    differs.setdefault((x.net, layer), ([], []))[x is pair[1]].append(x)
        for before, after in differs.values():              # a track cut in two is the same copper
            a, b = (unary_union([x.copper for x in xs]) for xs in (before, after))
            if not room.covers(a.symmetric_difference(b).buffer(-1e-3)):
                x = (before or after)[0]
                raise Blocked('an edit out of scope', [self.obstacle(
                    w, x.uuid, x, 'its copper outside the area would change')])
        for net in sorted(allowed):                         # R4, on a net without a pour
            had, has = (sum(v.net == net for v in vias.values())
                        for vias in (self.base.vias, w.vias))
            most = max(had, self.view.routing.signal_vias)
            if has > most and net not in self.zoned and self.fixed(net) is None:
                raise Blocked(f'{net}: {has} vias', [Obstacle(
                    kind='vias', net=net, message=f'{net} would have {has} vias, more than {most} '
                    '(intent.routing.signal_vias)')], net)
        near = [(u, o) for u, o in [*w.tracks.items(), *w.vias.items()]
                if o.copper.intersects(w.outer.buffer(1.0))]
        for x in w.laid.values():
            if x.uuid not in w.tracks and x.uuid not in w.vias:
                continue
            shape = [(getattr(x, 'layers', None) or (x.layer,), x.copper)]
            for uuid, o in near:
                if o.net != x.net and self.meets(o, o.net, x.net, shape) \
                        and not self.coupled(o.net, x.net):
                    raise Blocked(f'{x.net} too close to {o.net}', [self.obstacle(w, uuid, o)],
                                  x.net)
            for q in w.pads:
                if q.net != x.net and set(q.layers) & set(shape[0][0]) and q.shape.distance(
                        x.copper) < self.limits.apart(q.net, x.net) - 1e-3 \
                        and not self.coupled(q.net, x.net):
                    raise Blocked(f'{x.net} too close to {q.ref}', [Obstacle(
                        kind='pad', uuid=q.part, net=q.net, message=f'{x.net} comes too close to '
                        f'{q.ref} pad {q.num}')], x.net)

    def judge(self, w):
        """[Obstacle] of a candidate once KiCad has filled its zones: nets that are apart then."""
        tree, w.refilled = self.filled(w)
        hand = sync.repairs(self.before, tree, self.parked)
        out = [Obstacle(kind='connection', message=x) for x in hand.repairs()]
        now = Work(tree, joints.copper(tree)) if w.fills else w      # by the fills there are now
        for net in dict.fromkeys([*self.nets, *w.neighbors, *sorted(self.zoned)]):
            nc = Net(now, net)
            if self.pieces(nc):
                pour = next((z.uuid for z in now.cu.copper_zones() if z.net == net), None)
                out.append(Obstacle(
                    kind='pour' if pour else 'connection', uuid=pour, net=net,
                    message=f'{net} is in pieces' + ' once its pour is filled again' * bool(pour)))
                # next time its changed pads get copper of their own, and the route another way
                self.unfilled |= {self.key[i] for kind, i in nc.items if kind == 'p'
                                  and self.key[i] in self.changed}
        if out:
            self.learned += [(layer, x.copper) for x in w.laid.values()
                             for layer in getattr(x, 'layers', None) or (x.layer,)
                             if x.net not in {o.net for o in out}]
        return out

    def filled(self, w):
        """(the candidate's tree with its zones filled by KiCad, [UUID] of those that differ)."""
        from ..session import read, write
        from ..transaction import refill
        tree = w.result()
        write(self.project.board, exact(tree))
        try:
            done = refill(self.project.root, self.board, compare(self.before, tree, self.board))
        except RuntimeError as e:
            raise Blocked('the zones could not be filled', [Obstacle(
                kind='pour', message=f'KiCad did not fill the zones: {e}')]) from e
        return (parse(read(self.project.board)) if done else tree), [c.uuid for c in done]

    # -------------------------------------------------------------- all of them
    def run(self):
        """(Repaired, the Work to commit or None)."""
        if self.outline is None:
            return self.failed([Obstacle(kind='edge', message='the board has no closed outline on '
                                         'Edge.Cuts')]), None
        todo = deque((m, k) for k in range(self.policy.max_neighbor_nets + 1)
                     for m in self.policy.margins())
        found, last = [], []

        def note(margin, w, result, why=''):
            self.attempts.append(Attempt(
                margin_mm=margin, neighbors=w.neighbors if w else [], result=result, why=why,
                changed_mm=round(w.changed_mm(), 3) if w else None,
                vias=w.vias_added if w else None))
        while todo or found:
            margin, budget = todo[0] if todo else (None, None)
            spent = len(self.attempts) >= self.policy.max_attempts
            if found and (spent or budget != found[0][1].budget or found[-1][1].direct):
                # the best of this many neighbours: the fewest of them, then mm, then vias
                found.sort(key=lambda x: (len(x[1].neighbors), round(x[1].changed_mm(), 3),
                                          x[1].vias_added))
                (m, w, row) = found.pop(0)
                known = len(self.unfilled), len(self.learned)
                try:
                    last = self.judge(w)
                except Blocked as e:
                    last = e.obstacles
                if not last:
                    self.attempts[row].result = 'kept'
                    return self.done(m, w), w
                self.attempts[row].result = 'rejected'
                self.attempts[row].why = last[0].message
                self.elsewhere(w.spots)
                if w.spots or (len(self.unfilled), len(self.learned)) != known:
                    todo.appendleft((m, w.budget))
                continue
            # more neighbours are no help where none is in the way
            if spent or not todo or budget and not self.new and not self.wants:
                break
            todo.popleft()
            try:
                w = self.attempt(margin, budget)
            except Blocked as e:
                last = e.obstacles or [Obstacle(kind='connection', net=e.net, message=str(e))]
                note(margin, None, 'blocked', str(e))
                if e.net:                                   # it goes first next time
                    self.first = [e.net, *(n for n in self.first if n != e.net)]
                self.elsewhere(self.spots)
                self.wants |= any(o.uuid and o.net not in self.nets and not o.locked
                                  and o.kind in ('track', 'via') and self.fixed(o.net) is None
                                  for o in last)
                if e.final:
                    break
                continue
            note(margin, w, 'valid')
            found.append((margin, w, len(self.attempts) - 1))
        return self.failed(last), None

    def elsewhere(self, spots):
        """Try the new parts at other places next time."""
        for uuid, at in spots.items():
            self.tried.setdefault(uuid, []).append(at)

    def failed(self, obstacles):
        unique = {(o.kind, o.uuid, o.message): o for o in obstacles}
        return Repaired(done=False, nets=self.nets, attempts=self.attempts,
                        blockers=list(unique.values())[:LISTED])

    def done(self, margin, w):
        edited = []
        for uuid, node in w.nodes.items():
            old = w.items.get(uuid)
            if old is None and node is None:
                continue
            x = node or old
            edited.append(Edited(
                uuid=uuid, op='add' if old is None else 'remove' if node is None else 'update',
                type=str(x[0]), net=sync._net(x) if x[0] in COPPER else ''))
        edited += [Edited(uuid=u, op='update', type='footprint') for u in self.parts
                   if u not in w.nodes and u in w.items]
        areas = [[[round(v, 3) for v in q] for q in g.exterior.coords]
                 for g in getattr(w.outer, 'geoms', [w.outer]) if not g.is_empty]
        return Repaired(
            done=True, edited=edited, nets=self.nets, neighbors=w.neighbors, anchors=w.anchors,
            extent=Extent(margin_mm=margin, areas=areas), attempts=self.attempts,
            changed_mm=round(w.changed_mm(), 3), vias=w.vias_added, refilled=w.refilled,
            skew=[Skew(pair=[p, n], limit_mm=round(self.skew_limit(p, n), 4), **{
                key: round(abs(x.length(p) - x.length(n)), 4)
                for key, x in (('before_mm', self.old), ('after_mm', w))}) for p, n in self.pairs])


def settings(project, given):
    """The Repair limits: the project's, with those of a call over them."""
    from ..settings import validate
    own = getattr(project.config, 'repair', None) or Repair()
    if isinstance(given, Repair):
        return given
    return validate(Repair, {**own.model_dump(), **(given or {})}, 'ctx.pcb.repair()')


def repair(ctx, before, parked, moved, policy):
    """Repaired of the board of an edit, whose tree has the changes when it is `done`."""
    tree = ctx.tree(ctx.board)
    joins = ctx.sch.joins if 'sch' in vars(ctx) else ()
    with staged(ctx) as project:
        out, w = Job(before, tree, parked, project, ctx.board, policy, moved, joins).run()
        if w is not None:
            w.commit()
        return out
