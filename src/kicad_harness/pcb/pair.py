"""Differential pairs (rule R2): KiCad's pair naming, and the geometry `Router.pair` draws
with: the two lines offset either side of a centreline, and the bumps that add length to
the shorter one.  Pure numpy / shapely, board (u, v) mm.

Sides follow the usual maths convention in (u, v): left of a direction (du, dv) is
(-dv, du), and `side()` and `offset()` agree on it, so the line offset by +s is the one
`side()` calls +1."""
import math

SUFFIXES = {'P': 'N', 'N': 'P', '+': '-', '-': '+'}
BUMP_GAIN = 2 * (math.sqrt(2) - 1)        # length a 45-degree bump adds per mm of height


# ------------------------------------------------------------------ naming
def partner(name):
    """The other net of a pair, as KiCad pairs them (the last character P / N or + / -,
    the rest equal), or None."""
    name = str(name)
    if len(name) < 2 or name[-1] not in SUFFIXES:
        return None
    return name[:-1] + SUFFIXES[name[-1]]


def diff_pairs(names):
    """[(p, n)] of the pairs among net names (both nets present), sorted."""
    have = set(map(str, names))
    return sorted((x, partner(x)) for x in have if x[-1:] in 'P+' and partner(x) in have)


# ------------------------------------------------------------------ vectors
def unit(v):
    n = math.hypot(*v)
    if n < 1e-12:
        raise ValueError('zero-length direction')
    return (v[0] / n, v[1] / n)


def left(d):
    return (-d[1], d[0])


def cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def add(a, b, k=1.0):
    return (a[0] + k * b[0], a[1] + k * b[1])


def side(p_pad, n_pad, travel):
    """+1 when the P pad lies left of the direction of travel (seen from N), else -1."""
    c = cross(travel, (p_pad[0] - n_pad[0], p_pad[1] - n_pad[1]))
    if abs(c) < 1e-9:
        raise ValueError('the pair runs along the line through its pads')
    return 1 if c > 0 else -1


def length(pts):
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def dedupe(pts, eps=1e-9):
    out = []
    for p in pts:
        p = (float(p[0]), float(p[1]))
        if not out or math.dist(out[-1], p) > eps:
            out.append(p)
    return out


# ------------------------------------------------------------------ offset lines
def _meet(l1, l2):
    """Where the lines through l1 = (point, dir) and l2 meet; their joint when parallel."""
    (p, d), (q, e) = l1, l2
    c = cross(d, e)
    if abs(c) < 1e-9:
        return q
    t = cross((q[0] - p[0], q[1] - p[1]), e) / c
    return add(p, d, t)


def offset(pts, s):
    """The polyline pts offset by s to its left (s < 0: right), mitred at the corners, as a
    track running beside it keeps a constant gap.  Where a short segment on the inside of
    a bend vanishes, it is dropped and its neighbours meet; at the ends the line keeps its
    end points (start and end offset square to the first and last segment)."""
    pts = dedupe(pts)
    if len(pts) < 2:
        raise ValueError('a line needs two points')
    segs = []                                   # (offset start, dir) per segment
    for a, b in zip(pts, pts[1:]):
        d = unit((b[0] - a[0], b[1] - a[1]))
        segs.append((add(a, left(d), s), d))
    first = segs[0][0]
    d_last = segs[-1][1]
    last = add(pts[-1], left(d_last), s)
    while True:
        verts = [first] + [_meet(segs[k], segs[k + 1]) for k in range(len(segs) - 1)] + [last]
        bad = next((k for k, (_, d) in enumerate(segs)
                    if dot((verts[k + 1][0] - verts[k][0], verts[k + 1][1] - verts[k][1]), d)
                    < -1e-9), None)
        if bad is None or len(segs) == 1:
            return dedupe(verts)
        segs.pop(bad)                           # the ends stay where they are


def couple(pts, s):
    """(left, right): the two lines of a pair whose centreline is pts, s from it."""
    return offset(pts, s), offset(pts, -s)


# ------------------------------------------------------------------ skew
def bump(a, d, m, x, h):
    """A 45-degree trapezoid bump of height h on the straight from a along unit d, bent
    towards unit normal m, starting x from a: its four points (3h long, adds
    BUMP_GAIN * h)."""
    return [add(a, d, x), add(add(a, d, x + h), m, h), add(add(a, d, x + 2 * h), m, h),
            add(a, d, x + 3 * h)]


def bumps(pts, away, need, h_max, clear, margin=0.0, spacing=0.0, ends=(1, 1)):
    """Add about `need` mm to the polyline pts with bumps on its longest straights, bent
    to the `away` side (+1 left, -1 right).  Each bump is at most h_max high, keeps
    `margin` from the straight's ends and `spacing` from the next bump, and is kept only
    when clear(bump points) says it is clear.  ends: segments at the start and end left
    alone (the breakouts).  Returns (new points, length added)."""
    pts = dedupe(pts)
    if need <= 1e-9 or h_max <= 0:
        return pts, 0.0
    count = max(1, math.ceil(need / (BUMP_GAIN * h_max) - 1e-9))
    h = need / (BUMP_GAIN * count)
    lo, hi = ends[0], len(pts) - 1 - ends[1]
    order = sorted(range(lo, hi), key=lambda k: -math.dist(pts[k], pts[k + 1]))
    placed = {}                                     # segment -> [bump points]
    left_to_add = count
    for k in order:
        if not left_to_add:
            break
        a, b = pts[k], pts[k + 1]
        seg = math.dist(a, b)
        d = unit((b[0] - a[0], b[1] - a[1]))
        m = left(d) if away > 0 else (d[1], -d[0])
        x = margin
        while left_to_add and x + 3 * h <= seg - margin + 1e-9:
            bp = bump(a, d, m, x, h)
            if clear(bp):
                placed.setdefault(k, []).extend(bp)
                left_to_add -= 1
                x += 3 * h + max(spacing, h)
            else:
                x += h
    out = [pts[0]]
    for k in range(len(pts) - 1):
        out += placed.get(k, [])
        out.append(pts[k + 1])
    out = dedupe(out)
    return out, length(out) - length(pts)
