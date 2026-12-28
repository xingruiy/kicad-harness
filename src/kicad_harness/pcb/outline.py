"""Board outlines: from a DXF (LINE / ARC entities) or a rounded rectangle, as Edge.Cuts
shapes and as a shapely polygon for the placer's inside-the-board test.

Board coordinates (u, v) are mm from the outline's top-left corner, v down; the board's
`origin` puts that corner on KiCad's page."""
import math
from collections import Counter

from shapely import STRtree
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

JOIN = 0.01             # mm: the ends of two strokes this close meet, as for KiCad's DRC


def dxf_entities(path):
    """LINE and ARC entities of an ASCII DXF as dicts of group code -> value."""
    lines = open(path).read().splitlines()
    pairs = [(lines[i].strip(), lines[i + 1].strip()) for i in range(0, len(lines) - 1, 2)]
    ents, cur, in_ent = [], None, False
    for code, val in pairs:
        if code == '2' and val == 'ENTITIES':
            in_ent = True
        elif in_ent and code == '0':
            if cur:
                ents.append(cur)
            cur = {'type': val} if val in ('LINE', 'ARC') else None
            if val == 'ENDSEC':
                break
        elif cur is not None and code in ('10', '20', '11', '21', '40', '50', '51'):
            cur[code] = float(val)
    return ents


def dxf_frame(ents):
    """(xmin, ymax) of what is drawn: DXF y is up, so (u, v) = (x - xmin, ymax - y)."""
    xs, ys = [], []
    for e in ents:
        if e['type'] == 'LINE':
            xs += [e['10'], e['11']]
            ys += [e['20'], e['21']]
            continue
        a, b = e['50'], e['51']
        sweep = (b - a) % 360 or 360
        # an arc reaches furthest at its ends, or where it passes 0, 90, 180 or 270 degrees
        for deg in [a, b] + [q for q in (0, 90, 180, 270) if (q - a) % 360 < sweep]:
            xs.append(e['10'] + e['40'] * math.cos(math.radians(deg)))
            ys.append(e['20'] + e['40'] * math.sin(math.radians(deg)))
    return min(xs), max(ys)


def dxf_segments(path, arc_step=5.0):
    """The outline as board (u, v) shapes: [('line', a, b) | ('arc', a, mid, b)], plus a
    polyline approximation of each for the polygon.  Ends that meet are the same point."""
    ents = dxf_entities(path)
    xmin, ymax = dxf_frame(ents)

    def uv(x, y):
        return (x - xmin, ymax - y)
    shapes = []
    for e in ents:
        if e['type'] == 'LINE':
            shapes.append(('line', uv(e['10'], e['20']), uv(e['11'], e['21'])))
        else:
            cx, cy, r = e['10'], e['20'], e['40']
            a0, a1 = math.radians(e['50']), math.radians(e['51'])
            if a1 < a0:
                a1 += 2 * math.pi
            am = (a0 + a1) / 2
            n = max(2, int(math.degrees(a1 - a0) / arc_step))
            pts = [uv(cx + r * math.cos(a0 + (a1 - a0) * k / n),
                      cy + r * math.sin(a0 + (a1 - a0) * k / n)) for k in range(n + 1)]
            shapes.append(('arc', uv(cx + r * math.cos(a0), cy + r * math.sin(a0)),
                           uv(cx + r * math.cos(am), cy + r * math.sin(am)),
                           uv(cx + r * math.cos(a1), cy + r * math.sin(a1)), pts))
    # lines first, so that theirs stay: they are the file's own, an arc's ends are worked out
    shapes.sort(key=lambda s: s[0] == 'arc')
    ends = joined([s[1], s[2] if s[0] == 'line' else s[3]] for s in shapes)
    return [('line', a, b) if s[0] == 'line' else ('arc', a, s[2], b, [a, *s[4][1:-1], b])
            for s, (a, b) in zip(shapes, ends)]


def joined(paths, tol=JOIN):
    """The paths, lists of points, with their gaps closed: each end that is no other's is paired
    with the nearest such end up to tol away, and the later one moves to the earlier."""
    paths = [list(p) for p in paths]
    ends = Counter(p for path in paths for p in (path[0], path[-1]))
    loose = [p for p, n in ends.items() if n == 1]
    if not loose:
        return paths
    points = [Point(p) for p in loose]
    near = STRtree(points).query(points, predicate='dwithin', distance=tol)
    moved, paired = {}, set()
    for _, i, j in sorted((math.dist(loose[i], loose[j]), i, j) for i, j in near.T if i < j):
        if not paired & {i, j}:
            paired |= {i, j}
            moved[loose[j]] = loose[i]
    for path in paths:
        path[0], path[-1] = (moved.get(p, p) for p in (path[0], path[-1]))
    return paths


def chain(pieces):
    """Join polylines end to end into closed rings."""
    rings, todo = [], joined(pieces)
    while todo:
        ring = todo.pop(0)
        grown = True
        while grown and ring[0] != ring[-1]:
            grown = False
            for i, p in enumerate(todo):
                if ring[-1] == p[0]:
                    ring += p[1:]
                elif ring[-1] == p[-1]:
                    ring += p[::-1][1:]
                else:
                    continue
                todo.pop(i)
                grown = True
                break
        rings.append(ring)
    return rings


def dxf_polygon(path):
    """Shapely polygon of a DXF outline: the largest ring is the board, the rest holes."""
    pieces = [[s[1], s[2]] if s[0] == 'line' else s[4] for s in dxf_segments(path)]
    rings = sorted((Polygon(r) for r in chain(pieces) if len(r) >= 4), key=lambda p: -p.area)
    if not rings:
        raise ValueError(f'{path}: no closed outline')
    outer = rings[0]
    return outer.difference(unary_union(rings[1:])) if len(rings) > 1 else outer


def rounded_rect(u, v, w, h, r):
    """Shapely rectangle with corner radius r."""
    if r <= 0:
        return box(u, v, u + w, v + h)
    return box(u + r, v + r, u + w - r, v + h - r).buffer(r, 32)


def with_holes(poly, holes):
    """holes: [(u, v, d)] cut out of the polygon."""
    return poly.difference(unary_union([Point(u, v).buffer(d / 2, 32) for u, v, d in holes])) \
        if holes else poly


def inside(poly, b, edge):
    """Courtyard box (u0, v0, u1, v1) at least `edge` inside the outline."""
    return poly.buffer(-edge).contains(box(*b))
