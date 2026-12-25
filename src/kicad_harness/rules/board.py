"""Design checks and helpers for board."""
import math

from ..sexpr import find, find_all, footprint_at


# ------------------------------------------------------------------ board
def drc_items(report):
    for v in report.get('violations', []):
        yield v
    for v in report.get('schematic_parity', []):
        yield dict(v, type='parity:' + v.get('type', ''))


def describe(v):
    items = '; '.join(i.get('description', '') for i in v.get('items', []))
    return f"{v.get('type')}: {v.get('description', '')} [{items}]"


# Loss of these checks invalidates the routing gate even on an empty DRC report.
CORE_DRC = {
    'annular_width', 'clearance', 'copper_edge_clearance', 'creepage', 'drill_out_of_range',
    'hole_clearance', 'invalid_outline', 'shorting_items', 'track_width', 'tracks_crossing',
    'unconnected_items', 'net_conflict', 'missing_footprint', 'extra_footprint',
    'duplicate_footprints',
}


def drc_coverage(report):
    """Show skipped tests separately from accepted exceptions on individual objects."""
    out = []
    for test in report.get('ignored_checks', []):
        key = test['key']
        out.append(('error' if key in CORE_DRC else 'info',
                    f'DRC disabled: {key} ({test.get("description", "")})', key))
    for v in drc_items(report):
        if v.get('excluded'):
            out.append(('warning', f'excluded DRC finding: {describe(v)}', ''))
    return out


def summarize(violations):
    """Keep each finding independently waivable, including its original location."""
    out = []
    for v in violations:
        kind = v.get('type', '').removeprefix('parity:')
        severity = 'error' if kind in CORE_DRC else v['severity']
        pos = next((i['pos'] for i in v.get('items', []) if i.get('pos')), None)
        where = f"({pos['x']:g}, {pos['y']:g}) mm" if pos else ''
        out.append((severity, describe(v), where))
    return out


def _arc_points(a, m, b, step=5.0):
    """Points along the circular arc from a through m to b."""
    (ax, ay), (mx, my), (bx, by) = a, m, b
    d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if abs(d) < 1e-12:
        return [a, b]
    a2, m2, b2 = ax**2 + ay**2, mx**2 + my**2, bx**2 + by**2
    ux = (a2 * (my - by) + m2 * (by - ay) + b2 * (ay - my)) / d
    uy = (a2 * (bx - mx) + m2 * (ax - bx) + b2 * (mx - ax)) / d
    r = math.dist((ux, uy), a)
    t0, tm, t1 = (math.atan2(p[1] - uy, p[0] - ux) for p in (a, m, b))
    sweep = (t1 - t0) % (2 * math.pi)
    if (tm - t0) % (2 * math.pi) > sweep:  # m not on the counter-clockwise way: go the other way
        sweep -= 2 * math.pi
    n = max(2, int(abs(math.degrees(sweep)) / step))
    return [(ux + r * math.cos(t0 + sweep * k / n), uy + r * math.sin(t0 + sweep * k / n))
            for k in range(n + 1)]


def board_outline(tree):
    """The board's Edge.Cuts (lines, arcs, rectangles, polygons, circles drawn on the board,
    not in footprints) as a shapely polygon, holes cut out; None when there is no closed ring."""
    from shapely.geometry import Point, Polygon
    from shapely.ops import unary_union

    from ..pcb.outline import chain

    def xy(node, key):
        n = find(node, key)
        return (float(n[1]), float(n[2])) if n else None
    pieces, rings = [], []
    for item in tree[1:]:
        if not isinstance(item, list) or not item or not str(item[0]).startswith('gr_'):
            continue
        layer = find(item, 'layer')
        if not layer or layer[1] != 'Edge.Cuts':
            continue
        kind = str(item[0])
        if kind == 'gr_line':
            pieces.append([xy(item, 'start'), xy(item, 'end')])
        elif kind == 'gr_arc':
            pieces.append(_arc_points(xy(item, 'start'), xy(item, 'mid'), xy(item, 'end')))
        elif kind == 'gr_rect':
            (x0, y0), (x1, y1) = xy(item, 'start'), xy(item, 'end')
            rings.append(Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)]))
        elif kind == 'gr_circle':
            c, e = xy(item, 'center'), xy(item, 'end')
            rings.append(Point(c).buffer(math.dist(c, e), 32))
        elif kind == 'gr_poly':
            pts = [(float(p[1]), float(p[2])) for p in find_all(find(item, 'pts') or [], 'xy')]
            if len(pts) >= 3:
                rings.append(Polygon(pts))
    rings += [Polygon(r) for r in chain(pieces) if len(r) >= 4 and math.dist(r[0], r[-1]) < 1e-3]
    rings = sorted((r for r in rings if r.is_valid and r.area > 0), key=lambda r: -r.area)
    if not rings:
        return None
    return rings[0].difference(unary_union(rings[1:])) if len(rings) > 1 else rings[0]


def parts_off_board(tree):
    """References of the footprints whose origin is outside the board outline (its outer
    ring: a footprint in a cut-out, such as a mounting hole, is on the board)."""
    from shapely.geometry import Point, Polygon
    outline = board_outline(tree)
    if outline is None:
        return None
    outline = Polygon(outline.exterior) if outline.geom_type == 'Polygon' else outline
    out = []
    for fp in find_all(tree, 'footprint'):
        at = footprint_at(fp)
        if at and not outline.covers(Point(float(at[1]), float(at[2]))):
            ref = next((str(p[2]) for p in find_all(fp, 'property') if p[1] == 'Reference'), '?')
            out.append(ref)
    return out


def board_pads(tree):
    """{ref: [(pad number, net, copper shape)]} of a board's footprints, in board mm (both
    sides in one plane): circles round, ovals as stadiums, the rest as their rotated box."""
    from shapely.affinity import rotate
    from shapely.geometry import LineString, Point, box
    out = {}
    for fp in find_all(tree, 'footprint'):
        ref = next((str(p[2]) for p in find_all(fp, 'property') if p[1] == 'Reference'), '?')
        at = footprint_at(fp)
        x0, y0 = float(at[1]), float(at[2])
        a = math.radians(float(at[3]) if len(at) > 3 else 0.0)
        pads = out.setdefault(ref, [])
        for p in find_all(fp, 'pad'):
            net, pat, size = find(p, 'net'), find(p, 'at'), find(p, 'size')
            if not (net and pat and size) or not str(p[1]):
                continue
            px, py = float(pat[1]), float(pat[2])
            # KiCad rotates a footprint counter-clockwise on screen (v down); pad angles
            # in the file already include the footprint's
            x = x0 + px * math.cos(a) + py * math.sin(a)
            y = y0 - px * math.sin(a) + py * math.cos(a)
            w, h = float(size[1]), float(size[2])
            rot = float(pat[3]) if len(pat) > 3 else 0.0
            if str(p[3]) == 'circle':
                g = Point(x, y).buffer(w / 2)
            elif str(p[3]) == 'oval' and w != h:
                d = abs(w - h) / 2
                ends = [(x - d, y), (x + d, y)] if w > h else [(x, y - d), (x, y + d)]
                g = rotate(LineString(ends).buffer(min(w, h) / 2), -rot, origin=(x, y))
            else:
                g = rotate(box(x - w / 2, y - h / 2, x + w / 2, y + h / 2), -rot,
                           origin=(x, y))
            pads.append((str(p[1]), str(net[-1]), g))     # KiCad 9 and before: (net 1 "GND")
    return out


def support_distances(spec, pads, skip=()):
    """L2's first clause on the board as it is: for each group member placed by the placer
    (not fixed, not the group's IC), the copper-to-copper distance from its pads to what it
    serves, measured as the placer aims: its `near` pins, else the pads of the group's
    earlier parts on the nets it shares (ground nets only toward the IC); the closest
    non-ground connection counts, ground only when there is no other.  A fixed member
    that names its `near` pins (a support part placed by hand) is measured to them too.
    Returns
    [(ref, distance, 'U1 pad 3 (/VIN)', limit)] for the members beyond their limit
    (Member.max_distance, else the spec's), and the members that aren't on the board.
    Members in `skip` (crystals, which crystals() measures) are anchors only."""
    ground = set(spec.placer.ground_nets)
    far, missing = [], []
    for g in spec.groups:
        anchors = [g.ic] if g.ic else []
        for m in g.members:
            ref = m.ref
            if ref == g.ic or (ref in spec.fixed and not m.near) or ref in skip:
                anchors.append(ref)
                continue
            mine = pads.get(ref)
            if not mine:
                missing.append(ref)
                anchors.append(ref)
                continue
            targets = []                     # (net, ref, pad, shape)
            for spec_pin in m.near:
                r, num = spec_pin.split('.', 1)
                targets += [(net, r, n, s) for n, net, s in pads.get(r, []) if n == num]
            if not m.near or (spec.placer.near_mode == 'add' and ref not in spec.fixed):
                nets = {net for _, net, _ in mine}
                for r in dict.fromkeys(anchors):
                    targets += [(net, r, n, s) for n, net, s in pads.get(r, [])
                                if net in nets and r != ref
                                and (net not in ground or r == anchors[0])]
            best = {}                        # ground?: (distance, target)
            for net, r, n, s in targets:
                on_net = [q for _, nn, q in mine if nn == net]
                for q in on_net or ([q for _, _, q in mine] if m.near else []):
                    d = q.distance(s)
                    k = net in ground
                    if k not in best or d < best[k][0]:
                        best[k] = (d, f'{r} pad {n} ({net})')
            if not best:
                anchors.append(ref)
                continue
            d, what = best.get(False) or best[True]
            limit = m.max_distance or spec.max_distance
            if d > limit + 1e-6:
                far.append((ref, round(d, 2), what, limit))
            anchors.append(ref)
    return far, missing


def support_parts(ctx, pads, skip=()):
    """L2: support parts at the pins they serve, on the board as it now is (`skip`: the
    crystals, which crystals() measures).  What a group names and the board lacks is the
    IntentReport's to say."""
    far, _ = support_distances(ctx.placement, pads, skip)
    return [('warning', f'{ref}: {d:.2f} mm from {what}, more than {limit:g} mm (move it to '
             'that pin, or its max_distance_mm in intent.groups)', ref)
            for ref, d, what, limit in far]
