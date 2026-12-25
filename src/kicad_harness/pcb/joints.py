"""The copper of a board that is being repaired (repair.py): what joins what, and a candidate
that can be cut and drawn on without touching the board's tree.

routes.Copper joins whatever touches.  KiCad joins a track by its ends, and a pad and a via by
their centres too, so a repair that is to pass KiCad's connectivity needs that finer view:

    w = Work(tree, copper(tree), locked(tree))
    nc = Net(w, '/VIN')             # pads, tracks, arcs, vias and fills, and where they meet
    nc.islands()
    tail(nc, ('t', uuid), 0, area)  # the track from a loose end back to what holds it

Nodes are ('t', uuid) tracks and arcs, ('v', uuid) vias, ('p', i) pads and ('f', i) fills,
indices into Work.pads and Work.fills.  Coordinates are the file's, page mm."""
import copy
import math
from dataclasses import dataclass, field
from uuid import uuid4

import shapely
from shapely.affinity import rotate, translate
from shapely.geometry import Point
from shapely.ops import substring

from ..changes import Unsupported, split, uuid_of
from ..ids import uid
from ..sexpr import S, find, find_all, footprint_at
from .parts import owners, replace
from .routes import Copper, Track, Via
from .setup import pad_outline

EPS = 1e-6
NEAR = 1e-3              # mm: two places this close are one
STEP = 0.5               # mm between the places noted along a tail (End)
POUR = 3.0               # mm: how near a pour is that will reach a pad within its outline


# ------------------------------------------------------------------ reading
def _turned(fp):
    """(x, y) of a footprint -> the board's, as KiCad turns it."""
    at = footprint_at(fp)
    a = math.radians(at[3] if len(at) > 3 else 0.0)
    c, s = math.cos(a), math.sin(a)
    return lambda x, y: (at[1] + x * c + y * s, at[2] - x * s + y * c)


def copper(tree):
    """routes.Copper of a tree, with the real shape of custom pads: it takes their anchor."""
    cu = Copper(tree)
    if any(p.form == 'custom' for p in cu.pads):
        shapes = {}
        for fp in find_all(tree, 'footprint'):
            to = _turned(fp)
            for p in find_all(fp, 'pad'):
                if str(p[3]) == 'custom' and find(p, 'at') and pad_outline(p):
                    at = find(p, 'at')
                    x, y = to(at[1], at[2])
                    shapes[str(uuid_of(fp)), str(p[1]), round(x, 3), round(y, 3)] = translate(
                        rotate(pad_outline(p)[0], -(at[3] if len(at) > 3 else 0), origin=(0, 0)),
                        x, y)
        for p in cu.pads:
            p.shape = shapes.get((p.part, p.num, *(round(v, 3) for v in p.at)), p.shape)
    return cu


def is_locked(node):
    return (find(node, 'locked') or [0, 'no'])[-1] != 'no' or 'locked' in node


def locked(tree):
    """{UUID} of the items that are locked, by themselves or in a locked group."""
    items, owner, out = split(tree)[1], owners(tree), set()
    for uuid, node in items.items():
        seen = set()
        while node is not None and id(node) not in seen:
            seen.add(id(node))
            if is_locked(node):
                out.add(uuid)
                break
            node = owner.get(uuid_of(node))
    return out


@dataclass
class Area:
    """A rule area: `bans`: 'tracks', 'vias', 'pads', 'footprints', 'copperpour'."""
    uuid: str
    name: str
    shape: object
    layers: tuple
    bans: frozenset
    part: str = ''                 # the UUID of the footprint that brings it


def rule_areas(tree, cu):
    """[Area] of the board and of its footprints.  KiCad 11 has a footprint's in its own frame,
    and older files have them on the page."""
    out = []
    for holder in [tree, *find_all(tree, 'footprint')]:
        board = holder is tree
        to = _turned(holder) if not board and find(holder, 'transform') else lambda x, y: (x, y)
        for z in find_all(holder, 'zone'):
            keep, names = find(z, 'keepout'), find(z, 'layers') or find(z, 'layer') or []
            pts = [to(q[1], q[2]) for q in find_all(
                find(find(z, 'polygon') or [], 'pts') or [], 'xy')]
            if keep is None or len(pts) < 3:
                continue
            shape = shapely.Polygon(pts)
            out.append(Area(str(uuid_of(z) or ''), str((find(z, 'name') or [0, ''])[1]),
                            shape if shape.is_valid else shape.buffer(0), cu._span(names[1:]),
                            frozenset(str(x[0]) for x in keep[1:] if isinstance(x, list)
                                      and x[-1] == 'not_allowed'),
                            '' if board else str(uuid_of(holder))))
    return out


# ------------------------------------------------------------------ a candidate
def mm(p):
    """A place to 0.1 um, its whole numbers as KiCad writes them: 103 and not 103.0."""
    out = (round(float(v), 4) for v in p)
    return tuple(int(v) if v == int(v) else v for v in out)


class Work:
    """The tracks, vias and pads of one candidate.  It is made from a tree and never changes
    it: `nodes` has what differs, {UUID: the item's node, None for one taken off}."""

    def __init__(self, tree, cu, fixed=()):
        self.tree, self.cu, self.locked = tree, cu, frozenset(fixed)
        self.items = split(tree)[1]
        self.tracks = {t.uuid: t for t in cu.tracks}
        self.vias = {v.uuid: v for v in cu.vias}
        self.pads, self.fills = list(cu.pads), list(cu.fills)
        if '' in self.tracks or '' in self.vias:
            raise Unsupported('a track or via has no UUID: open and save the board in KiCad once')
        self.nodes = {}
        self.cut_from = {}              # {UUID of the far half of a track cut in two: the track's}
        self.loose = []                 # [(node, end)]: ends that lost what they led to
        # pads (indices) that no fill is trusted to reach, and those that one is taken to reach
        # once it is made again: where a pad came, the old fill keeps clear of what was there
        self.unfilled = self.expected = frozenset()

    def copy(self):
        out = copy.copy(self)
        for name in ('tracks', 'vias', 'pads', 'nodes', 'loose', 'cut_from'):
            setattr(out, name, copy.copy(getattr(self, name)))
        return out

    def _fresh(self, *key):
        here = uid('repair', *key)
        return str(uuid4()) if here in self.items or self.nodes.get(here) else here

    def lay(self, net, layer, a, b, width):
        """A new track; None for one without a length."""
        a, b = mm(a), mm(b)
        if a == b:
            return None
        uuid = self._fresh(net, layer, *a, *b)
        self.nodes[uuid] = S('segment', S('start', *a), S('end', *b), S('width', width),
                             S('layer', layer), S('net', net), S('uuid', uuid))
        self.tracks[uuid] = Track(net, layer, a, b, width, None, uuid)
        return self.tracks[uuid]

    def drill(self, net, at, d, drill):
        """A new through via."""
        at, ends = mm(at), (self.cu.layers[0], self.cu.layers[-1])
        uuid = self._fresh(net, 'via', *at)
        self.nodes[uuid] = S('via', S('at', *at), S('size', d), S('drill', drill),
                             S('layers', *ends), S('net', net), S('uuid', uuid))
        self.vias[uuid] = Via(net, at, d, drill, tuple(self.cu.layers), uuid)
        return self.vias[uuid]

    def drop(self, uuid):
        """Take a track or via off."""
        self.tracks.pop(uuid, None)
        self.vias.pop(uuid, None)
        self.nodes[uuid] = None

    def reshape(self, uuid, a, b):
        """Give a straight track other ends; it keeps its UUID."""
        t = self.tracks[uuid]
        node = copy.deepcopy(self.nodes.get(uuid) or self.items[uuid])
        ends = [old if math.dist(old, new) < EPS else mm(new) for old, new in ((t.a, a), (t.b, b))]
        for key, old, new in zip(('start', 'end'), (t.a, t.b), ends):
            if new is not old:
                replace(node, key, *new)
        self.nodes[uuid] = node
        self.tracks[uuid] = Track(t.net, t.layer, *ends, t.width, None, uuid)

    def put(self, node):
        """Stand a footprint as `node` has it."""
        uuid = str(uuid_of(node))
        self.nodes[uuid] = node
        places = [i for i, p in enumerate(self.pads) if p.part == uuid]
        for i, p in zip(places, self.pads_of(node), strict=True):
            self.pads[i] = p

    def pads_of(self, node):
        return copper(S('kicad_pcb', find(self.tree, 'layers'), node)).pads

    def result(self):
        """The board's tree with the changes in it; the nodes of the rest are the board's own."""
        out = []
        for x in self.tree:
            uuid = uuid_of(x) if isinstance(x, list) else None
            if uuid not in self.nodes:
                out.append(x)
            elif self.nodes[uuid] is not None:
                out.append(self.nodes[uuid])
        return out + [n for u, n in self.nodes.items() if n is not None and u not in self.items]

    def commit(self):
        """Make the changes in the tree itself."""
        for uuid, node in self.nodes.items():
            old = self.items.get(uuid)
            if old is None:
                self.tree += [node] if node is not None else []
            elif node is None:
                self.tree[:] = [x for x in self.tree if x is not old]
            else:
                old[:] = node

    def changed_mm(self):
        """mm of track laid and taken off."""
        was = {t.uuid: t.length for t in self.cu.tracks if t.uuid in self.nodes}
        out = sum(was.values())
        for uuid in self.nodes:
            if uuid in self.tracks:             # what is left of an old one is no change
                kept = self.cut_from.get(uuid, uuid) in was
                out += self.tracks[uuid].length * (-1 if kept else 1)
        return out

    def length(self, net):
        return sum(t.length for t in self.tracks.values() if t.net == net)


# ------------------------------------------------------------------ how a net joins
class Net:
    """The copper of one net.  `touch`: {node: {node it meets: [mm along it, of a track]}}."""

    def __init__(self, work, net):
        self.work, self.name = work, net
        self.items = {('t', u): t for u, t in work.tracks.items() if t.net == net}
        self.items.update({('v', u): v for u, v in work.vias.items() if v.net == net})
        self.items.update({('p', i): p for i, p in enumerate(work.pads) if p.net == net})
        self.items.update({('f', i): f for i, f in enumerate(work.fills) if f.net == net})
        self.touch = {k: {} for k in self.items}
        for layer in work.cu.layers:
            here = [(k, g) for k in self.items for g in [self.shape(k, layer)] if g is not None]
            if len(here) < 2:
                continue
            shapes = [g for _, g in here]
            for i, j in zip(*shapely.STRtree(shapes).query(shapes, predicate='intersects')):
                if i < j:
                    self._meet(here[i][0], here[j][0])
        for i in work.expected:
            p = self.items.get(('p', i))
            if p is not None and not any(o[0] == 'f' for o in self.touch['p', i]):
                near = [(f.geom.distance(p.shape), k) for k, f in self.items.items()
                        if k[0] == 'f' and f.layer in p.layers
                        and work.cu.zones[f.zone].outline.covers(Point(p.at))]
                if near and min(near)[0] <= POUR:
                    k = min(near)[1]
                    self.touch['p', i][k], self.touch[k]['p', i] = [], []

    def shape(self, k, layer):
        x = self.items[k]
        if layer != x.layer if k[0] in 'tf' else layer not in x.layers:
            return None
        return x.geom if k[0] == 'f' else x.shape if k[0] == 'p' else x.copper

    def _meet(self, a, b):
        at_a, at_b = self._along(a, b), self._along(b, a)
        x, y = self.items[a], self.items[b]
        kinds = {a[0], b[0]}
        if 't' in kinds:
            joined = at_a or at_b
        elif 'f' in kinds:
            joined = not ({i for kind, i in (a, b) if kind == 'p'} & self.work.unfilled)
        else:
            joined = any(g.distance(Point(z.at)) <= EPS for g, z in (
                (self._body(a), y), (self._body(b), x)))
        if joined:
            for k, o, at in ((a, b, at_a), (b, a, at_b)):
                self.touch[k][o] = sorted({*self.touch[k].get(o, ()), *at})

    def _body(self, k):
        return self.items[k].shape if k[0] == 'p' else self.items[k].copper

    def _along(self, k, o):
        """Where on track k something of the net joins it, mm from its start."""
        if k[0] != 't':
            return []
        t, x = self.items[k], self.items[o]
        if t.a == t.b:
            return [0.0] if o[0] != 'f' or x.geom.intersects(Point(t.a)) else []
        ends = [(0.0, Point(t.a)), (t.length, Point(t.b))]
        reach = t.width / 2 + EPS
        if o[0] == 'f':
            return [s for s, e in ends if x.geom.intersects(e)]
        if o[0] == 't':
            out = {s for s, e in ends if x.line.distance(e) <= x.width / 2 + EPS}
            near = [e for e in map(Point, (x.a, x.b)) if t.line.distance(e) <= reach]
            return sorted(out | {t.line.project(e) for e in near})
        body, centre = self._body(o), Point(x.at)
        out = [s for s, e in ends if body.distance(e) <= EPS]
        return out or ([t.line.project(centre)] if t.line.distance(centre) <= reach else [])

    def at_end(self, k, end):
        """The nodes that meet a track at its start (0) or its end (1)."""
        t = self.items[k]
        near = min(t.width / 2, t.length / 2) + EPS
        return [o for o, at in self.touch[k].items()
                if any((s if end == 0 else t.length - s) <= near for s in at)]

    def ends_at(self, k, node, at):
        """The ends of track k that `node` meets, the one nearest to a place first."""
        t = self.items[k]
        return sorted((e for e in (0, 1) if node in self.at_end(k, e)),
                      key=lambda e: math.dist(at, t.b if e else t.a))

    def islands(self):
        """[{node}]: the pieces of the net."""
        seen, out = set(), []
        for k in self.items:
            if k in seen:
                continue
            group, todo = {k}, [k]
            while todo:
                new = [o for o in self.touch[todo.pop()] if o not in group]
                group.update(new)
                todo += new
            seen |= group
            out.append(group)
        return out


# ------------------------------------------------------------------ from a loose end back
@dataclass
class End:
    """A place where a new track may start or stop.  `cost`: mm of old track that goes when it
    does; `upto`: how far its tail goes then (None: all of it)."""
    at: tuple
    layers: tuple
    kind: str                       # pad, track, junction, via, zone, locked, boundary
    uuid: str = ''
    cost: float = 0.0
    tail: object = None
    upto: float = None
    pad: object = None              # routes.Pad: any place of it that a track can leave
    area: object = None             # a fill
    span: tuple = None              # anywhere on a straight track, from mm to mm along it


@dataclass
class Tail:
    """The copper that led to a pad and now leads nowhere, from its loose end to what still
    holds it.  stop: 'junction', 'pad', 'via' or 'zone', beyond which the net goes on;
    'locked' or 'boundary', which can't go, so that the net has to be joined before them; or
    'nothing', copper that serves nobody."""
    node: tuple
    stretches: list = field(default_factory=list)     # [(node, from mm, to mm, mm before it)]
    ends: list = field(default_factory=list)          # [End] along it
    total: float = 0.0
    stop: str = 'nothing'

    @property
    def open(self):
        return self.stop in ('junction', 'pad', 'via', 'zone')


def point_on(t, s):
    """The place s mm along a track, its own ends exactly."""
    return t.a if s <= EPS else t.b if s >= t.length - EPS else t.line.interpolate(s).coords[0]


def _inside(t, start, stop, area):
    """How far a track stays in the area on its way from start to stop, mm; None when it does
    not start there."""
    at = Point(point_on(t, start))
    if not area.covers(at):
        return None
    if t.a == t.b:
        return 0.0
    way = substring(t.line, min(start, stop), max(start, stop))
    if area.covers(way):
        return abs(stop - start)
    parts = getattr(way.intersection(area), 'geoms', [way.intersection(area)])
    here = min(parts, key=lambda g: g.distance(at))
    return max(abs(t.line.project(Point(p)) - start) for p in here.coords)


def tail(nc, node, end, area):
    """The Tail of a loose end, `end` of a track or a via (None).  Only what lies in the area can
    go."""
    out, came, seen, locks = Tail(node), None, set(), nc.work.locked
    while True:
        seen.add(node)
        if node[0] == 'v':
            v = nc.items[node]
            if area.covers(Point(v.at)):
                kind = 'locked' if node[1] in locks else 'via'
                out.ends.append(End(v.at, v.layers, kind, node[1], out.total, out, out.total))
            else:
                out.stop = 'boundary'
                return out
            rest = [o for o in nc.touch[node] if o != came]
            if node[1] in locks:
                out.stop = 'locked'
                return out
            onward = [(o, e) for o in rest if o[0] == 't' for e in nc.ends_at(o, node, v.at)]
            if len(rest) > 1 or rest and (not onward or rest[0] in seen):
                out.stop = 'via'
                return out
            out.stretches.append((node, 0.0, 0.0, out.total))
            if not rest:
                return out
            came, (node, end) = node, onward[0]
            continue
        t = nc.items[node]
        start = 0.0 if end == 0 else t.length
        way = 1 if end == 0 else -1

        def place(d, kind):
            out.ends.append(End(point_on(t, start + way * d), (t.layer,), kind, node[1],
                                out.total + d, out, out.total + d))
        far = _inside(t, start, t.length - start, area)
        if node[1] in locks or far is None:
            out.stop = 'locked' if node[1] in locks else 'boundary'
            if far is not None:
                place(0.0, 'locked')
            return out
        near = min(t.width / 2, t.length / 2) + EPS
        meets = [(abs(s - start), o) for o, at in nc.touch[node].items() if o != came for s in at]
        meets = [(d, o) for d, o in meets if d > near or t.length <= near]
        stop = min((d for d, _ in meets), default=t.length)
        middle = stop < t.length - near
        if t.mid is not None and (far < stop - NEAR or middle):      # an arc goes whole or stays
            place(0.0, 'locked')
            out.stop = 'locked'
            return out
        steps = int((min(far, stop) - NEAR) / STEP) if t.mid is None else 0
        for d in (0.0, *(STEP * (k + 1) for k in range(steps))):
            place(d, 'track')
        out.stretches.append((node, start, start + way * min(far, stop), out.total))
        if far < stop - NEAR:
            if far > NEAR:
                place(far, 'boundary')
            out.total += far
            out.stop = 'boundary'
            return out
        here = list(dict.fromkeys(o for d, o in meets if d <= stop + near))
        came, last = node, len(here) == 1 and not middle and here[0]
        if not here:
            place(stop, 'track')
        elif last and last[0] in 'pf':
            out.stop = 'pad' if last[0] == 'p' else 'zone'
        elif last and last[0] == 'v' and last not in seen:
            out.total += stop
            node = last
            continue
        else:
            ends = nc.ends_at(last, node, point_on(t, start + way * stop)) if last else []
            if ends and last not in seen and nc.at_end(last, ends[0]) == [node]:
                out.total += stop
                node, end = last, ends[0]
                continue
            out.stop = 'junction'
            place(stop, 'junction')
        out.total += stop
        return out


def trim(work, t, upto=None):
    """Take a tail off from its loose end: `upto` mm of it, or all that can go."""
    upto = t.total if upto is None else upto
    for (kind, uuid), start, stop, before in t.stretches:
        if kind == 'v':
            if before < upto - EPS or upto >= t.total - EPS and t.stop == 'nothing':
                work.drop(uuid)
            continue
        track, part = work.tracks.get(uuid), abs(stop - start)
        if track is None or before >= upto - NEAR:
            continue
        gone = min(part, upto - before)
        if gone >= track.length - min(track.width / 2, track.length / 2) - EPS and (
                gone >= part - NEAR):
            work.drop(uuid)
            continue
        at = point_on(track, start + (gone if stop >= start else -gone))
        work.reshape(uuid, *((at, track.b) if stop >= start else (track.a, at)))


def loose_ends(work, nc):
    """[(node, end)] of work.loose, of this net, that still lead nowhere: a via (end None) with
    one thing left on it, or none."""
    out = []
    for node, end in dict.fromkeys(work.loose):
        if node not in nc.items:
            continue
        if node[0] == 'v':
            rest = list(nc.touch[node])
            if not rest or len(rest) == 1 and rest[0][0] == 't':
                out.append((node, end))
        elif not nc.at_end(node, end):
            out.append((node, end))
    return out
