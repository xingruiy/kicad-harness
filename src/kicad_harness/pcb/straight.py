"""Straight tracks (rule R4): a track runs horizontally, vertically or at 45 degrees, bends by
45 or 90 degrees, and takes no bend that a straighter way would save.

Plain geometry in mm, no KiCad.  The check (rules.routing.track_shapes) and the routers share
it: what a router draws goes through straighten(), so the check finds nothing left in it.

    room = Room(cu, limits, outline)            # a board's copper, its limits, its outline
    for line in lines(cu):                      # each run of tracks between pads, vias, branches
        line.straighter(room)                   # its points with fewer bends, or None
"""
import math
import re
from dataclasses import dataclass, field

import shapely
from shapely.geometry import LineString, Point

from ..changes import uuid_of
from ..ids import uid
from ..sexpr import S
from .routes import Track

ON_AXIS = 0.01              # mm a track's end may lie beside its direction: rounding, no angle
SAME = 1e-4                 # mm: a place this near another, or beside a line, is on it
DIAG = math.sqrt(0.5)
# the eight directions in 45-degree steps, as grid.DIRS counts them
WAYS = ((1.0, 0.0), (DIAG, DIAG), (0.0, 1.0), (-DIAG, DIAG),
        (-1.0, 0.0), (-DIAG, -DIAG), (0.0, -1.0), (DIAG, -DIAG))
SLIDES = 7                  # places tried for the middle piece of a way with two bends, and
#                             between two pieces that become one
SQUARE = 2.5                # bends by 45 degrees that a router takes rather than a square one
SHORTER = 1e-6              # mm


def way(a, b, tol=ON_AXIS):
    """The direction from a to b in 45-degree steps (0 to 7), or None when it is none of the
    eight.  A piece of no length has none either."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if math.hypot(dx, dy) < 1e-9:
        return None
    k = round(math.atan2(dy, dx) / (math.pi / 4)) % 8
    ux, uy = WAYS[k]
    return k if abs(dx * uy - dy * ux) <= tol else None


def heads(track):
    """The directions of a track (routes.Track) at its two ends, both read from a to b: an arc's
    are its tangents.  None for one that is none of the eight."""
    if track.mid is None:
        return (way(track.a, track.b),) * 2
    (ax, ay), (mx, my), (bx, by) = track.a, track.mid, track.b
    d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if abs(d) < 1e-12:                          # its middle lies on the line between its ends
        return (way(track.a, track.b),) * 2
    a2, m2, b2 = ax * ax + ay * ay, mx * mx + my * my, bx * bx + by * by
    cx = (a2 * (my - by) + m2 * (by - ay) + b2 * (ay - my)) / d
    cy = (a2 * (bx - mx) + m2 * (ax - bx) + b2 * (mx - ax)) / d
    r, s = math.dist((cx, cy), track.a), 1.0 if d > 0 else -1.0       # d > 0: x towards y
    return tuple(way((0.0, 0.0), (-s * (y - cy) / r, s * (x - cx) / r)) for x, y in
                 (track.a, track.b))


def turn(d, e):
    """How far a track turns from the direction d to e, in 45-degree steps (0 to 4)."""
    k = (e - d) % 8
    return min(k, 8 - k)


def length(pts):
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def merged(pts):
    """The points of a line without those it goes straight through, to what rounding leaves, or
    stands still on."""
    out = []
    for p in pts:
        if out and math.dist(out[-1], p) < SAME:
            continue
        while len(out) > 1:
            (ax, ay), (bx, by) = out[-2:]
            u, v = (bx - ax, by - ay), (p[0] - bx, p[1] - by)
            beside = abs(u[0] * v[1] - u[1] * v[0])         # times the way from a to p, in mm
            if beside > SAME * math.dist(out[-2], p) or u[0] * v[0] + u[1] * v[1] < 0:
                break
            out.pop()
        out.append(p)
    if len(out) > 1:
        out[-1] = pts[-1]                       # the end itself, not a place beside it
    return out


def onto(pts, at, reach):
    """The line `pts` from the place `at`, a pad's centre, that its first piece leads straight to.
    Where the router's grid lies a little beside the centre, the line begins beside it, up to
    `reach` mm: it still ends in the pad, and at no odd angle.  A pad that is turned itself is
    left along its own axis."""
    dx, dy = pts[0][0] - at[0], pts[0][1] - at[1]
    if math.hypot(dx, dy) < 1e-9 or way(at, pts[0], 1e-6) is not None:
        return [at, *pts]
    ux, uy = WAYS[round(math.atan2(dy, dx) / (math.pi / 4)) % 8]
    far = dx * ux + dy * uy
    start = pts[0][0] - far * ux, pts[0][1] - far * uy
    return [start if math.dist(start, at) <= reach else at, *pts]


def shape(pts):
    """(bends, their sum in 45-degree steps) of a line on the eight directions, or None when a
    piece is on none of them or a bend is sharper than 90 degrees."""
    ways = [way(a, b) for a, b in zip(pts, pts[1:])]
    if None in ways:
        return None
    turns = [turn(d, e) for d, e in zip(ways, ways[1:])]
    return None if max(turns, default=0) > 2 else (sum(1 for t in turns if t), sum(turns))


def _between(a, b):
    """The points between a and b of every way with up to two bends that is no longer than need
    be or a plain L, straightest first."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    sx, sy = math.copysign(1.0, dx), math.copysign(1.0, dy)
    ax, ay = abs(dx), abs(dy)
    m, rest = min(ax, ay), abs(ax - ay)
    if m < SAME or rest < SAME:
        yield ()
        return
    ux, uy = (sx, 0.0) if ax > ay else (0.0, sy)          # the straight part's direction
    diag = lambda p, k: (p[0] + sx * k, p[1] + sy * k)
    flat = lambda p, k: (p[0] + ux * k, p[1] + uy * k)
    yield (diag(a, m),)
    yield (flat(a, rest),)
    for k in range(1, SLIDES + 1):
        f = k / (SLIDES + 1)
        p = flat(a, rest * f)
        yield p, diag(p, m)
        p = diag(a, m * f)
        yield p, flat(p, rest)
    yield ((b[0], a[1]),)
    yield ((a[0], b[1]),)


def _levels(pts, pads):
    """(i, j, part): where a line steps to the side and goes on in its direction, the points i to j
    anew with one piece in place of the two, on the line of one of them or between."""
    ways, end = [way(a, b) for a, b in zip(pts, pts[1:])], len(pts) - 1
    for k in range(len(ways) - 2):
        if ways[k] != ways[k + 2] or ways[k + 1] == ways[k]:
            continue
        ux, uy = WAYS[ways[k]]
        side = lambda p, q: ux * (q[1] - p[1]) - uy * (q[0] - p[0])      # mm of q beside p
        step = side(pts[k], pts[k + 2])
        first, last = k == 0, k + 3 == end

        def moved(p, w, off):
            """p on the line `off` beside it, along the piece in direction w that ends there."""
            wx, wy = (-uy, ux) if w is None else WAYS[w]
            s = off / (ux * wy - uy * wx)
            return p[0] + s * wx, p[1] + s * wy
        if any(w is not None and (w - ways[k]) % 4 == 0 for w in (
                None if first else ways[k - 1], None if last else ways[k + 3])):
            continue                            # a piece beside them that runs along them
        for n in range(SLIDES + 2):
            off = step * n / (SLIDES + 1)
            if first and off and (pads[0] is None) or last and off != step and pads[1] is None:
                continue
            a = moved(pts[k], None if first else ways[k - 1], off)
            b = moved(pts[k + 3], None if last else ways[k + 3], off - step)
            if first and off and not pads[0].contains(Point(a)) or \
                    last and off != step and not pads[1].contains(Point(b)):
                continue
            i, j = max(0, k - 1), min(end, k + 4)
            part = [*pts[i:k], a, b, *pts[k + 4:j + 1]]
            # neither piece beside them is turned round, nor the one between
            if all(way(p, q) in (w, None) for p, q, w in zip(part, part[1:], [
                    *ways[i:k], ways[k], *ways[k + 3:j]])):
                yield i, j, part


def squared(pts, fits, pads=(None, None)):
    """The line `pts` brought onto the eight directions, with no bend sharper than 90 degrees: an
    end in a pad moves to the side (`pads`: where each end may be, or None for one that stays),
    and another piece at an odd angle or a sharp bend gives way to a way with a bend more.  None
    where that does not fit."""
    pts = merged(pts)
    for pad in pads:                            # first one end, then the other
        if pad is not None and len(pts) > 1 and way(*pts[:2]) is None:
            new = onto(pts[1:], pts[0], math.inf)
            if pad.contains(Point(new[0])) and fits(*new[:2]):
                pts = merged(new)
        pts.reverse()
    k, steps = 0, 20 * len(pts)                 # each step takes a fault away or goes on
    while k < len(pts) - 1:
        steps -= 1
        if not steps or math.dist(pts[k], pts[k + 1]) < 1e-6:
            return None
        a, b = way(pts[k], pts[k + 1]), way(*pts[k + 1:k + 3]) if k + 2 < len(pts) else None
        far = k + 1 if a is None else k + 2 if b is not None and turn(a, b) > 2 else None
        if far is not None:
            before = [p for p in pts[max(0, k - 1):k] if way(p, pts[k]) is not None]
            for mid in _between(pts[k], pts[far]):
                part = [pts[k], *mid, pts[far]]
                if shape(merged(before + part)) and all(map(fits, part, part[1:])):
                    pts[k:far + 1] = part
                    break
            else:
                return None
            k = max(-1, k - 2)
        k += 1
    pts = merged(pts)
    return pts if shape(pts) is not None else None


def straighten(pts, fits, leaves=None, arrives=None, tidy=False, pads=(None, None), good=None):
    """The line `pts` [(x, y)] with fewer bends, where a straighter way fits: one with fewer
    bends that also turns less in all and is no longer, so that neither a corner cut in two
    45-degree bends nor a square one counts as a bend to save.

    fits(a, b): whether a new piece from a to b keeps its clearances.  leaves(way), arrives(way):
    whether the line may leave its first point, or come into its last one, in that direction
    (0 to 7); by default a new way keeps to the old one's.  pads: where each end may move, or
    None for one that stays.  tidy, for a router: any way that is better by its bends, a square
    one worth SQUARE of 45 degrees, or as good and shorter.  good(points): whether a whole line
    will do, when its pieces fit.

    A line that is not on the eight directions all along comes back as it was."""
    pts = merged(pts)
    if len(pts) < 3 or shape(pts) is None:
        return pts
    first, last = way(*pts[:2]), way(*pts[-2:])
    leaves = leaves or (lambda k: k == first)
    arrives = arrives or (lambda k: k == last)
    price = lambda bends, turns: (turns - bends) * SQUARE + 2 * bends - turns
    while True:
        end, found = len(pts) - 1, []
        parts = [(i, j, [pts[i], *mid, pts[j]]) for i in range(end - 1)
                 for j in range(i + 2, end + 1) for mid in _between(pts[i], pts[j])]
        was = {}
        for i, j, part in [*parts, *_levels(pts, pads)]:
            # the points from i to j anew, with the pieces beside them that they meet
            before, after = pts[max(0, i - 1):i], pts[j + 1:j + 2]
            if (i, j) not in was:
                was[i, j] = *shape(before + pts[i:j + 1] + after), length(pts[i:j + 1])
            bends, turns, here = was[i, j]
            longer, whole = length(part) - here, merged(before + part + after)
            s = shape(whole) if longer < SHORTER and len(whole) > 1 else None
            if s is None or i == 0 and not leaves(way(*whole[:2])) or \
                    j == end and not arrives(way(*whole[-2:])):
                continue
            gain = price(*s) - price(bends, turns), round(longer, 4)
            if gain < (0, 0) if tidy else s[0] < bends and s[1] < turns:
                found.append((*gain, len(found), i, j, part))
        for *_, i, j, part in sorted(found, key=lambda f: f[:3]):
            new = merged(pts[:i] + part + pts[j + 1:])
            if shape(new) and all(fits(a, b) for a, b in zip(part, part[1:])) and (
                    good is None or good(new)):
                pts = new
                break
        else:
            return pts


# ------------------------------------------------------------------ on a board
NEAR = 1e-3                 # mm: two places this close are one


@dataclass
class Line:
    """Tracks of a net on one layer, end to end from one pad, via, branch or loose end to the
    next.  tracks[k] runs from points[k] to points[k + 1], and may go on beyond them.  `free`:
    whether each end is a via, which a track may leave in any direction.  `pads`: where each end
    may move in the pad that it lies in, or None."""
    net: str
    layer: str
    width: float                # of its widest track
    points: list
    tracks: list = field(repr=False)            # routes.Track
    free: tuple = (False, False)
    pads: tuple = field(default=(None, None), repr=False)

    @property
    def square(self):
        """Whether it runs on the eight directions, with no bend sharper than 90 degrees."""
        return len(merged(self.points)) < 2 or shape(merged(self.points)) is not None

    @property
    def bends(self):
        pts = merged(self.points)
        return (shape(pts) or [max(0, len(pts) - 2)])[0]

    def rests(self):
        """[(track, a, b)]: what its tracks have beyond the line, where another one joins them."""
        spans = {}
        for t, a, b in zip(self.tracks, self.points, self.points[1:]):
            spans.setdefault(id(t), (t, []))[1].extend((a, b))
        out = []
        for t, taken in spans.values():
            far = sorted(taken, key=lambda p: math.dist(p, t.a))
            out += [(t, a, b) for a, b in ((t.a, far[0]), (far[-1], t.b)) if math.dist(a, b) > NEAR]
        return out

    def straighter(self, room, squared_only=False):
        """The points of a straighter way that fits, or None when there is none: one with fewer
        bends (straighten), for a line that is not `square` one that is (squared), whose bends
        `squared_only` keeps.  A line that ends where it began is a ring, or tracks that lie on
        each other, and stays."""
        if self.square and (squared_only or self.bends < 1) or any(
                t.mid is not None for t in self.tracks) or math.dist(
                    self.points[0], self.points[-1]) < NEAR:
            return None
        old, me = LineString(self.points), (self.net, self.layer)
        had = room.cuts(*me, self.width, old)
        fits = lambda a, b: room.fits(*me, self.width, a, b, had)
        was = room.faults(*me, self.width, self.points)

        def sound(pts):
            """Whether a pour of its own net that hangs on the line is reached by the new way too,
            and no return path is worse than it was."""
            line, cuts = LineString(pts), room.cuts(*me, self.width, LineString(pts))
            return not (any(g.intersects(old) and not g.intersects(line)
                            for g in room.pours.get(me, ()))
                        or any(mm > had[j] + 0.05 for j, mm in cuts.items())
                        or self.net in room.critical
                        and room.bare(*me, line) > room.bare(*me, old) + 0.05)

        def good(pts):
            return len(pts) > 1 and sound(pts) and all(
                much <= was.get(what, 0.0) + 0.05
                for what, much in room.faults(*me, self.width, pts).items())
        pts = self.points if self.square else squared(self.points, fits, self.pads)
        if pts is None or squared_only:
            return pts if pts is not None and len(pts) > 1 and sound(pts) else None
        ends = [(lambda k: True) if f else None for f in self.free]
        if self.square:
            new = straighten(pts, fits, *ends, pads=self.pads, good=good)
            return new if shape(new)[0] < self.bends else None
        # an odd angle or a hairpin has to go: at best without a fault, on any way there is
        new = straighten(pts, fits, *ends, tidy=True, pads=self.pads, good=good)
        if not good(new):
            ways = [merged([pts[0], *mid, pts[-1]]) for mid in _between(pts[0], pts[-1])]
            new = next((w for w in ways if shape(w) and all(map(fits, w, w[1:])) and good(w)), new)
        return new if len(new) > 1 and sound(new) else None


def lines(cu):
    """[Line] of a board's copper (routes.Copper).  A place where a third track, a pad or a via of
    the net joins ends a line, also in the middle of a track: as KiCad joins them, by a track's
    end or the centre of a pad or via that lies in the track, if beside its centre line."""
    by = {}
    for t in cu.tracks:
        if t.length > 1e-6:
            by.setdefault((t.net, t.layer), []).append(t)
    out = []
    for (net, layer), ts in by.items():
        out += _lines(cu, net, layer, ts)
    return out


def _lines(cu, net, layer, ts):
    key = lambda p: (round(p[0], 4), round(p[1], 4))
    pads = [p for p in cu.pads if p.net == net and layer in p.layers]
    joins = [(p.shape, p.at) for p in pads]
    vias = [(v.copper, v.at) for v in cu.vias if v.net == net and layer in v.layers]
    solid = shapely.STRtree([g for g, _ in joins + vias]) if joins + vias else None
    tree = shapely.STRtree([t.line for t in ts])
    # each track cut where another one's end, a pad's or a via's centre lies in it
    marks = {key(p) for t in ts for p in (t.a, t.b)} | {key(at) for _, at in joins + vias}
    widest, cuts, stop = max(t.width for t in ts) / 2, {}, set()
    for p in marks:
        for j in tree.query(Point(p).buffer(widest)):
            t = ts[j]
            if t.mid is not None or t.line.distance(Point(p)) > max(NEAR, t.width / 2 - NEAR):
                continue
            q = t.line.interpolate(t.line.project(Point(p)))
            q = p if t.line.distance(Point(p)) < NEAR else key((q.x, q.y))
            if min(math.dist(q, t.a), math.dist(q, t.b)) > NEAR:
                cuts.setdefault(int(j), set()).add(q)
                stop.add(q)
    pieces = []
    for j, t in enumerate(ts):
        a, b = key(t.a), key(t.b)
        stops = sorted(cuts.get(j, ()), key=lambda p: math.dist(p, a))
        for p, q in zip([a, *stops], [*stops, b]):
            if p != q:
                pieces.append((p, q, t))
    at = {}
    for k, (p, q, _) in enumerate(pieces):
        at.setdefault(p, []).append(k)
        at.setdefault(q, []).append(k)

    def ends(p):
        """Whether a line ends at p, whether that is at a via, and the shape of the pad there."""
        hit = [int(j) for j in solid.query(Point(p), predicate='intersects')] if solid else []
        pad = next((pads[j] for j in hit if j < len(pads)), None)
        return len(at[p]) != 2 or p in stop or bool(hit), any(j >= len(pads) for j in hit), pad

    out, seen = [], set()
    for k in range(len(pieces)):
        if k in seen:
            continue
        seen.add(k)
        pts, run = [pieces[k][0], pieces[k][1]], [pieces[k][2]]
        for side in (0, 1):
            while True:
                p = pts[-1]
                nxt = [j for j in at[p] if j not in seen]
                if ends(p)[0] or not nxt:
                    break
                seen.add(nxt[0])
                a, b, t = pieces[nxt[0]]
                pts.append(b if a == p else a)
                run.append(t)
            pts.reverse()
            run.reverse()
        _, free, held = zip(ends(pts[0]), ends(pts[-1]))
        # an end may move in the middle of its pad, away from the corners (R6); not where a branch
        # joins
        room = tuple(None if q is None or p in stop else q.shape.buffer(-min(q.size) / 4)
                     for p, q in zip((pts[0], pts[-1]), held))
        out.append(Line(net, layer, max(t.width for t in run), pts, run, free, room))
    return out


CLEARANCE_RULE = re.compile(r'\(\s*constraint\s+(?:clearance|hole_clearance|edge_clearance)\s*'
                            r'\(\s*min\s+([\d.]+)\s*(mm|mil|in|um)')
MM = {'mm': 1.0, 'mil': 0.0254, 'in': 25.4, 'um': 0.001}


@dataclass
class Manners:
    """What the rules ask of a track beside its clearance; none of it may be worse on a straighter
    way.  rules.routing makes them, by the measures of its checks."""
    critical: frozenset = frozenset()           # nets that keep the plane next to them (R5) ...
    planes: frozenset = frozenset()             # ... and the nets that make one
    spaced: object = None       # (net, other) -> the one of them that the other keeps 3W from (R2)
    spare: float = 0.0                          # mm that they may run closer
    crystals: tuple = ()                        # (layers, area, its nets): for no others (R2)
    feedback: frozenset = frozenset()           # nets that keep `reach` mm from ...
    loud: dict = field(default_factory=dict)    # ... {layer: switch-node copper} (R2)
    reach: float = 0.0
    corners: object = None      # (LineString, Pad) -> times it crosses the pad near a corner (R6)


class Room:
    """Where a new track may run on a board as it stands, by each net's clearance and the board's
    constraints (repair.Limits).  It rather says no than yes: the strictest clearance of a custom
    rule holds everywhere, and the pours of other nets, but for ground, stay as they are.  No way
    leads under or over the tracks of critical nets, and none takes them off their plane."""

    def __init__(self, cu, limits, outline, areas=(), ground=(), rules='', manners=None):
        self.limits, self.outline, self.manners = limits, outline, manners or Manners()
        critical, planes = self.manners.critical, self.manners.planes
        self.cu, self.critical, self.planes, self._cover = cu, critical, planes, {}
        self.beside = {L: [t for t in cu.tracks if t.net in critical and t.layer in cu.adjacent(L)]
                       for L in cu.layers if cu.fill_of(planes, L) is not None}
        self.above = {L: shapely.STRtree([t.line for t in ts]) for L, ts in self.beside.items()}
        self.floor = max([float(x) * MM[u] for x, u in CLEARANCE_RULE.findall(rules)], default=0.0)
        self.edge = max(limits.least('min_copper_edge_clearance', 0.5), self.floor)
        self.hole = max(limits.least('min_hole_clearance', 0.25), self.floor)
        items = {L: [] for L in cu.layers}
        put = lambda L, shape, half, net, gap=None, uuid=None: items[L].append(
            (shape, half, net, gap, uuid))      # gap: None for the clearance of the nets
        for t in cu.tracks:
            put(t.layer, t.line, t.width / 2, t.net, uuid=t.uuid)
        for v in cu.vias:
            for L in v.layers:
                put(L, Point(v.at), v.d / 2, v.net)
                put(L, Point(v.at), v.drill / 2, v.net, self.hole)
        for p in cu.pads:
            bare = p.kind == 'np_thru_hole'
            for L in cu.layers if bare or p.drill else p.layers:
                if bare:
                    put(L, p.shape, 0.0, None, self.hole)
                    continue
                if L in p.layers:
                    put(L, p.shape, 0.0, p.net)
                if p.drill:
                    put(L, Point(p.at), p.drill / 2, p.net, self.hole)
        self.pours = {}                         # (net, layer) -> its fills there
        for f in cu.fills:
            self.pours.setdefault((f.net, f.layer), []).append(f.geom)
            if f.net not in ground:
                put(f.layer, f.geom, 0.0, f.net, 0.0)
        for a in areas:
            for L in a.layers if 'tracks' in a.bans else ():
                put(L, a.shape, 0.0, None, 0.0)
        self.items, self.pads = items, {}       # (net, layer) -> its pads there
        for p in cu.pads:
            for L in p.layers:
                self.pads.setdefault((p.net, L), []).append(p)
        self.widest = max((t.width for t in cu.tracks), default=0.0)
        self.trees = {L: shapely.STRtree([x[0] for x in xs]) for L, xs in items.items() if xs}
        nets = {x[2] for xs in items.values() for x in xs if x[2]}
        self.reach = max([limits.clearance(n) for n in nets] + [self.floor, self.hole]) + max(
            [x[1] for xs in items.values() for x in xs], default=0.0)

    def redraw(self, line, tracks):
        """Have `tracks` (routes.Track) in place of those of a Line."""
        gone = {t.uuid for t in line.tracks}
        layer = [x for x in self.items[line.layer] if x[4] not in gone]
        layer += [(t.line, t.width / 2, t.net, None, t.uuid) for t in tracks]
        self.items[line.layer] = layer
        self.trees[line.layer] = shapely.STRtree([x[0] for x in layer])

    def cuts(self, net, layer, width, line):
        """{index in self.beside[layer]: mm} of the critical tracks that lose the plane of this
        layer to a track along `line`."""
        if layer not in self.above:
            return {}
        gap = line.buffer(width / 2 + self.limits.clearance(net))
        found = ((int(j), self.beside[layer][j]) for j in self.above[layer].query(gap))
        return {j: t.line.intersection(gap).length for j, t in found if t.line.intersects(gap)}

    def bare(self, net, layer, line):
        """mm of `line`, on this layer, with no plane next to it."""
        if layer not in self._cover:
            fills = [self.cu.fill_of(self.planes, L) for L in self.cu.adjacent(layer)]
            self._cover[layer] = shapely.union_all([g for g in fills if g is not None])
        return line.difference(self._cover[layer]).length

    def faults(self, net, layer, width, pts):
        """{what: how much} of the faults that the rules would find in a track of the net along
        `pts` as it lies between the others (Manners)."""
        m, line, out = self.manners, LineString(pts), {}
        if m.spaced is not None and layer in self.trees:
            near, wide = {}, line.buffer(3 * max(width, self.widest) + self.widest)
            for j in self.trees[layer].query(wide):
                g, half, of, _, uuid = self.items[layer][j]
                first = m.spaced(net, of) if uuid is not None and of and of != net else None
                if first == net:                # of the other's track, what is near the line
                    near.setdefault(of, []).append(g.intersection(line.buffer(2.5 * width + half)))
                elif first:
                    near.setdefault(of, []).append(line.intersection(
                        g.buffer(5 * half + width / 2)))
            out |= {('near', of): max(shapely.union_all(gs).length - m.spare, 0.0)
                    for of, gs in near.items()}
        for k, (layers, area, own) in enumerate(m.crystals):
            if layer in layers and net not in own and line.intersects(area):
                out['crystal', k] = line.intersection(area).length
        if net in m.feedback and layer in m.loud:
            out['feedback', ''] = max(m.reach - line.distance(m.loud[layer]), 0.0)
        if m.corners is not None:
            for p in self.pads.get((net, layer), ()):
                if p.shape.intersects(line):
                    ends = [LineString(x) for x in zip(pts, pts[1:])
                            if any(p.shape.intersects(Point(q)) for q in x)]
                    out['corner', (p.part, p.num, p.at)] = sum(m.corners(x, p) for x in ends)
        return out

    def apart(self, a, b):
        return max(self.limits.apart(a, b) if b else self.limits.clearance(a), self.floor)

    def fits(self, net, layer, width, a, b, had=()):
        """Whether a track of the net from a to b keeps clear of everything on its layer, and of
        the critical tracks next to it but those that it crossed before (`had`, from cuts())."""
        g, half = LineString([a, b]), width / 2
        if self.outline is not None and (
                not self.outline.contains(g) or
                self.outline.boundary.distance(g) < half + self.edge - 1e-6):
            return False
        tree = self.trees.get(layer)
        if tree is None:
            return True
        x0, y0, x1, y1 = g.bounds
        r = half + self.reach
        for j in tree.query(shapely.box(x0 - r, y0 - r, x1 + r, y1 + r)):
            other, hw, of, gap, _ = self.items[layer][j]
            if of == net:
                continue
            need = self.apart(net, of) if gap is None else gap
            if g.distance(other) < half + hw + need - 1e-6:
                return False
        return set(self.cuts(net, layer, width, g)) <= set(had)


def redraw(tree, line, new):
    """Lay the tracks of a Line in a board's tree on the points `new`, as wide as its widest.
    Returns the new ones (routes.Track)."""
    old = {t.uuid for t in line.tracks}
    at = next(k for k, x in enumerate(tree) if isinstance(x, list) and str(uuid_of(x)) in old)
    tree[:] = [x for x in tree if not (isinstance(x, list) and str(x[0]) == 'segment'
                                       and str(uuid_of(x)) in old)]
    pieces = [(a, b, line.width) for a, b in zip(new, new[1:])]
    pieces += [(a, b, t.width) for t, a, b in line.rests()]
    mm = lambda p: tuple(int(v) if v == int(v) else v for v in (round(float(x), 6) for x in p))
    out = [Track(line.net, line.layer, mm(a), mm(b), w, uuid=uid(
        'straight', line.net, line.layer, *mm(a), *mm(b), *sorted(old))) for a, b, w in pieces]
    tree[at:at] = [S('segment', S('start', *t.a), S('end', *t.b), S('width', t.width),
                     S('layer', t.layer), S('net', t.net), S('uuid', t.uuid)) for t in out]
    return out
