"""Design checks and helpers for placement."""
import math
import re
from dataclasses import dataclass

from ..footprint.read import (
    is_board_feature,
)
from ..schematic import (
    natural,
)
from ..sexpr import find, find_all, footprint_at, is_hidden
from .board import (
    _arc_points,
    drc_items,
    parts_off_board,
    summarize,
    support_parts,
)
from .common import (
    DRC_PLACEMENT,
    DRC_SILK,
    Skip,
)
from .schematic import (
    RAIL_NAME,
)


def drc_placement(ctx):
    """L2: DRC courtyard, rule-area, copper-to-edge and hole violations, every part on the
    board (DRC doesn't flag a footprint lying outside the outline), each group's support
    parts at the pins they serve (support_distances), and the capacitors no group names
    (loose_capacitors)."""
    out = summarize(v for v in drc_items(ctx.drc)
                    if not v.get('excluded') and DRC_PLACEMENT.search(v.get('type', '')))
    out += support_parts(ctx, ctx.board_pad_map,
                         [r for r, p in ctx.board_parts.items() if is_crystal(p)])
    out += loose_capacitors(ctx, ctx.board_pad_map)
    off = parts_off_board(ctx.board_tree)
    if off is None:
        out.append(('warning', 'no closed board outline on Edge.Cuts', ''))
    elif off:
        refs = sorted(off, key=lambda r: (re.sub(r'\d+', '', r), int(re.sub(r'\D', '', r) or 0)))
        out.append(('error', f'{len(off)} footprints outside the board outline: '
                    + ' '.join(refs), ''))
    return out


def farads(value):
    """A capacitor's Value in farads ('100nF', '4u7', '0.47 µF'), None when it names none."""
    m = re.match(r'(\d+)(?:\.(\d+))?\s*([pnuµμm])(\d*)\s*F?(?![\w.])', value.strip())
    if not m or (m[2] and m[4]):
        return None
    scale = {'p': 1e-12, 'n': 1e-9, 'm': 1e-3}.get(m[3], 1e-6)
    return float(f'{m[1]}.{m[2] or m[4] or 0}') * scale


def loose_capacitors(ctx, pads):
    """L2: a capacitor from a rail to ground that no group measures (support_distances) stands
    at a supply pin of an IC on that rail, or where a part feeds the rail: the smaller ones
    within the spec's max_distance, more than SMALL_CAPACITOR within BULK_REACH, copper to
    copper.  One finding a rail.  Pins count by the type the board's pads hold: a board
    without pin types has no such finding."""
    spec = ctx.placement
    measured = {m.ref for g in spec.groups for m in g.members if m.near or m.ref not in spec.fixed}
    kinds, values = {}, {}
    for fp in find_all(ctx.board_tree, 'footprint'):
        text = {str(p[1]): str(p[2]) for p in find_all(fp, 'property')}
        ref = text.get('Reference', '?')
        values[ref] = text.get('Value', '')
        for p in find_all(fp, 'pad'):
            kind = find(p, 'pintype')
            if kind:
                kinds[ref, str(p[1])] = str(kind[1]).split('+')[0]
    # KiCad stacks an IC's pins of one rail: the first has the supply type, the others are passive
    fed = {(ref, net) for ref, ps in pads.items() if IC_REF.match(ref)
           for num, net, _ in ps if kinds.get((ref, num)) in SUPPLY_PINS}
    supply, feed = {}, {}                    # net: [(shape, 'U1 pad 3')]
    for ref, ps in pads.items():
        for num, net, shape in ps:
            if (ref, net) in fed and kinds.get((ref, num)) in (*SUPPLY_PINS, 'passive'):
                supply.setdefault(net, []).append((shape, f'{ref} pad {num}'))
            elif FEED_REF.match(ref):
                feed.setdefault(net, []).append((shape, f'{ref} pad {num}'))
    ground, far = set(ctx.ground_nets), {}
    for ref, ps in pads.items():
        if not re.match(r'C\d', ref) or len(ps) != 2 or ref in measured:
            continue
        rail = [(net, shape) for _, net, shape in ps if net not in ground]
        if len(rail) != 1 or rail[0][0] not in supply:
            continue
        net, mine = rail[0]
        size = farads(values[ref])
        limit = (spec.max_distance if size is not None and size <= SMALL_CAPACITOR
                 else max(BULK_REACH, spec.max_distance))
        if any(mine.distance(s) <= limit + 1e-6 for s, _ in supply[net] + feed.get(net, [])):
            continue
        d, pin = min((mine.distance(s), what) for s, what in supply[net])
        far.setdefault(net, []).append((-d, ref, f'{ref} ({values[ref]}) is {d:.2f} mm from '
                                        f'{pin}, more than {limit:g} mm'))
    out = []
    for net in sorted(far, key=natural):
        rows = sorted(far[net])
        more = f', and {len(rows) - LISTED} more' if len(rows) > LISTED else ''
        out.append(('warning', f'{net}: ' + '; '.join(r[2] for r in rows[:LISTED]) + more
                    + '. No group names the pins they serve: move them there, or name the pins in '
                    'intent.groups (`near`, with a max_distance_mm from the datasheet)',
                    ' '.join(sorted((r[1] for r in rows), key=natural))))
    return out


# ------------------------------------------------------------------ placement: L2 - L8
IC_REF = re.compile(r'^(U|IC)\d')
CONNECTOR_REF = re.compile(r'^(J|P|CN)\d')
SERIES_REF = re.compile(r'^(L|FB)\d')     # an inductor or ferrite: a rail's feed (R3)
PASS_REF = re.compile(r'^(Q|D)\d')       # a FET or diode in series between two rails (R3)
TEST_POINT_REF = re.compile(r'^TP\d')
CRYSTAL_REF = re.compile(r'^Y\d')
CRYSTAL_NAME = re.compile(r'^(Crystal|Oscillator|Resonator)', re.I)
ELECTROLYTIC = re.compile(r'^(CP_Elec|CP_Radial|CP_Axial|C_Elec)', re.I)
BATTERY = re.compile(r'^(BT|BAT)\d')
# a switch node's name (rule S3 names them): SW, SW_A, BUCK_SW, VSW, LX, LX2, PHASE_B,
# PH_A; not SW1 (a button as often as a buck channel), PH0 (a port pin), SWDIO, SWCLK
SWITCH_NODE = re.compile(r'^(SW|SW[_-]\w+|\w+[_-]SW\d*|VSW\d*|LX\d*|LX[_-]\w+|PHASE\w*|'
                         r'PH[_-]\w+)$', re.I)
LARGE_CHIP = r'(1206|1210|1806|1812|1825|2010|2220|2225|2512)'
LARGE_MLCC = re.compile(rf'^C_{LARGE_CHIP}_')
LARGE_PASSIVE = re.compile(rf'^(R|C|L)_{LARGE_CHIP}_')
REVISION = re.compile(r'(?<!\w)(rev[\s._-]*[A-Z0-9]+|v\d+(\.\d+)*)(?!\w)|\$\{REVISION\}', re.I)
CRYSTAL_REACH = 5.0       # mm, a crystal's pad to its IC's clock pin, copper to copper (L2)
MLCC_REACH = 5.0          # mm, a large MLCC from mounting holes and connectors (L4)
SILK_TEXT = (0.8, 0.15)   # mm, the smallest silkscreen text: height, line width (L8)
FIDUCIALS = 3             # global fiducials on each side with parts (L8)
TP_PITCH = 1.27           # mm, the closest test points a fixture probes (L8)
TP_PAD = 1.0              # mm, the smallest test point pad
LARGE_IC_AREA = 100.0     # mm2 of courtyard: an IC too large for the bottom (L6)
LARGE_INDUCTOR_AREA = 25.0  # mm2 of courtyard: an inductor too heavy for the bottom (L6)
SMALL_CAPACITOR = 1e-6    # F: up to here a capacitor decouples a pin, above it is bulk (L2)
BULK_REACH = 10.0         # mm, a bulk capacitor to a supply pin it serves (L2)
SUPPLY_PINS = ('power_in', 'power_out')    # pin types a decoupling capacitor serves (L2, R2)
# a part that feeds a rail: an inductor, ferrite, diode, FET, fuse, connector or battery (L2)
FEED_REF = re.compile(r'^(L|FB|D|Q|F|J|P|CN|TB|BT|BAT)\d')
LISTED = 10               # findings of one kind listed one by one, then counted


@dataclass
class BoardPart:
    """A footprint on the board, read from the file: page mm, side 'top' or 'bot'."""
    ref: str
    fpid: str
    side: str
    x: float
    y: float
    rot: float
    attrs: tuple
    courtyard: object = None      # shapely geometry, None without one
    ref_text: tuple = None        # (layer, height, thickness, hidden) of its Reference
    locked: bool = False

    @property
    def name(self):
        return self.fpid.split(':', 1)[-1]

    @property
    def lib(self):
        return self.fpid.split(':', 1)[0] if ':' in self.fpid else ''

    @property
    def feature(self):
        """Part of the board, not a part on it: hole, fiducial, test point, net tie, wire
        pad, or a board-only footprint (a logo)."""
        return 'board_only' in self.attrs or is_board_feature(self.fpid)

    @property
    def through_hole(self):
        return 'through_hole' in self.attrs

    @property
    def area(self):
        return self.courtyard.area if self.courtyard is not None else 0.0


def is_crystal(p):
    return bool(CRYSTAL_REF.match(p.ref) or CRYSTAL_NAME.match(p.lib)
                or CRYSTAL_NAME.match(p.name))


def is_test_point(p):
    return bool(TEST_POINT_REF.match(p.ref) or p.lib == 'TestPoint'
                or p.name.startswith('TestPoint'))


def is_fiducial(p):
    return p.lib == 'Fiducial' or p.name.startswith('Fiducial') or p.ref.startswith('FID')


def is_mounting_hole(p):
    return p.lib == 'MountingHole' or p.name.startswith('MountingHole')


def _transform(x0, y0, rot):
    """Footprint (x, y) -> board, as KiCad turns a footprint (counter-clockwise, v down)."""
    a = math.radians(rot)
    c, s = math.cos(a), math.sin(a)
    return lambda px, py: (x0 + px * c + py * s, y0 - px * s + py * c)


def footprint_courtyard(fp, to):
    """The footprint's courtyard (F.CrtYd / B.CrtYd lines, arcs, rectangles, polygons,
    circles) as one shapely geometry in board mm, or None."""
    from shapely.geometry import Point, Polygon
    from shapely.ops import unary_union

    from ..pcb.outline import chain

    def pt(node, key):
        n = find(node, key)
        return to(float(n[1]), float(n[2])) if n else None
    pieces, rings = [], []
    for item in fp[1:]:
        if not isinstance(item, list) or not item or str(item[0]) not in (
                'fp_line', 'fp_rect', 'fp_poly', 'fp_circle', 'fp_arc'):
            continue
        layer = find(item, 'layer')
        if not layer or not str(layer[1]).endswith('.CrtYd'):
            continue
        kind = str(item[0])
        if kind == 'fp_line':
            pieces.append([pt(item, 'start'), pt(item, 'end')])
        elif kind == 'fp_arc':
            pieces.append(_arc_points(pt(item, 'start'), pt(item, 'mid'), pt(item, 'end')))
        elif kind == 'fp_rect':
            a, b = find(item, 'start'), find(item, 'end')
            (x0, y0), (x1, y1) = (float(a[1]), float(a[2])), (float(b[1]), float(b[2]))
            rings.append(Polygon([to(x0, y0), to(x1, y0), to(x1, y1), to(x0, y1)]))
        elif kind == 'fp_circle':
            c, e = pt(item, 'center'), pt(item, 'end')
            rings.append(Point(c).buffer(math.dist(c, e), 32))
        else:
            pts = [to(float(q[1]), float(q[2])) for q in find_all(find(item, 'pts') or [], 'xy')]
            if len(pts) >= 3:
                rings.append(Polygon(pts))
    rings += [Polygon(r) for r in chain(pieces) if len(r) >= 4 and math.dist(r[0], r[-1]) < 1e-3]
    rings = [r if r.is_valid else r.buffer(0) for r in rings]
    rings = [r for r in rings if r.area > 0]
    return unary_union(rings) if rings else None


def _font(node):
    """(height, thickness) of a text's font; thickness None when the file gives none."""
    font = find(find(node, 'effects') or [], 'font') or []
    size, thick = find(font, 'size'), find(font, 'thickness')
    return (float(size[1]) if size else 1.0), (float(thick[1]) if thick else None)


def _yes(node, key):
    """A (key yes) / (key) flag, or a bare key token, of a node."""
    flag = find(node, key)
    if flag is not None:
        return len(flag) == 1 or str(flag[1]) == 'yes'
    return key in [x for x in node[1:] if not isinstance(x, list)]


def board_parts(tree):
    """{ref: BoardPart} of a board's footprints."""
    out = {}
    for fp in find_all(tree, 'footprint'):
        at = footprint_at(fp)
        x, y = float(at[1]), float(at[2])
        rot = float(at[3]) if len(at) > 3 else 0.0
        layer = find(fp, 'layer')
        attr = find(fp, 'attr')
        ref, ref_text = '?', None
        for field in find_all(fp, 'property'):
            if field[1] == 'Reference':
                ref = str(field[2])
                lay = find(field, 'layer')
                ref_text = (str(lay[1]) if lay else '',) + _font(field) + (is_hidden(field),)
        out[ref] = BoardPart(
            ref, str(fp[1]), 'bot' if layer and str(layer[1]) == 'B.Cu' else 'top', x, y, rot,
            tuple(str(a) for a in attr[1:]) if attr else (),
            footprint_courtyard(fp, _transform(x, y, rot)), ref_text, _yes(fp, 'locked'))
    return out


def _refs(refs, n=LISTED):
    refs = sorted(refs, key=natural)
    return ' '.join(refs[:n]) + (f' and {len(refs) - n} more' if len(refs) > n else '')


def _quiet_net(ctx, net, ground):
    """Ground or a rail: a net that clocks nothing."""
    name = net.rsplit('/', 1)[-1]
    return net in ground or net in ctx.rails or bool(RAIL_NAME.match(name))


def _same_group(view, a, b):
    """Whether a group holds both parts.  One anchor may have several groups."""
    return any(a in g.refs and b in g.refs for g in view.groups)


def crystals(ctx):
    """L2: each crystal, resonator or oscillator on the IC side of the board and within
    CRYSTAL_REACH (its group member's max_distance) of the IC pins it clocks, copper to
    copper; ground and rails don't count as its clock nets."""
    parts, pads = ctx.board_parts, ctx.board_pad_map
    xtals = [p for p in parts.values() if is_crystal(p)]
    if not xtals:
        raise Skip('no crystals or oscillators on the board')
    view = ctx.placement
    ground = set(view.placer.ground_nets)
    out = []
    for x in sorted(xtals, key=lambda p: natural(p.ref)):
        mine = pads.get(x.ref, [])
        nets = {net for _, net, _ in mine if net and not _quiet_net(ctx, net, ground)}
        best = None
        for ref, ps in pads.items():
            if ref == x.ref or not IC_REF.match(ref):
                continue
            for n, net, g in ps:
                if net in nets:
                    d = min(q.distance(g) for _, nn, q in mine if nn == net)
                    if best is None or d < best[0]:
                        best = (d, ref, n, net)
        if best is None:
            continue                 # it clocks no IC on this board
        d, ic, n, net = best
        member = next((m for g in view.groups for m in g.members if m.ref == x.ref), None)
        limit = (member.max_distance if member else None) or CRYSTAL_REACH
        if parts[ic].side != x.side:
            out.append(('error', f'{x.ref} on the {x.side}, {ic} it clocks on the '
                        f'{parts[ic].side}: a crystal sits on its IC\'s side', x.ref))
        if d > limit + 1e-6:
            out.append(('error', f'{x.ref}: {d:.2f} mm from {ic} pad {n} ({net}), more '
                        f'than {limit:g} mm (move it to the clock pins, or set its '
                        'max_distance_mm in intent.groups from the datasheet)', x.ref))
    return out


def zones(ctx):
    """L3: the zone map: every part in one zone of [intent], inside it, each zone one region:
    the board's rule area of the same name."""
    view = ctx.placement
    parts = ctx.board_parts
    if not view.zones:
        raise Skip('no zones declared in [intent]')
    out = []
    unzoned = [r for r, p in parts.items() if not p.feature and view.zone_of(r) is None]
    if unzoned:
        out.append(('warning', f'{len(unzoned)} parts in no zone of intent.zones: '
                    f'{_refs(unzoned)}', ''))
    for z in view.zones:
        region = z.region
        if region is None:
            continue                 # no rule area of its name: the IntentReport says so
        if region.geom_type != 'Polygon':
            out.append(('warning', f'zone {z.name!r} is {len(region.geoms)} separate areas: '
                        'a zone is one region (rule areas that touch)', ''))
        grown = region.buffer(1e-3)
        away = [r for r in view.zone_parts(z) if r in parts
                and parts[r].courtyard is not None and not grown.contains(parts[r].courtyard)]
        for r in sorted(away, key=natural):
            out.append(('warning', f'{r} lies outside its zone {z.name!r}', r))
    return out


def _closer(a, b, limit):
    """The courtyard distance of BoardParts a and b when below limit, else None."""
    if a.courtyard is None or b.courtyard is None:
        return None
    ax0, ay0, ax1, ay1 = a.courtyard.bounds
    bx0, by0, bx1, by1 = b.courtyard.bounds
    if ax0 - bx1 >= limit or bx0 - ax1 >= limit or ay0 - by1 >= limit or by0 - ay1 >= limit:
        return None
    d = a.courtyard.distance(b.courtyard)
    return d if d < limit - 1e-6 else None


def noise_separation(ctx):
    """L3: noisy parts (on a switch-node net, in a switching zone) keep `separation` from
    quiet ones (crystals, analog and rf zones, noise_sensitive), parts of one group
    excepted."""
    from ..pcb.spec import NOISY_ZONES, QUIET_ZONES
    parts, pads, view = ctx.board_parts, ctx.board_pad_map, ctx.placement
    sep = view.separation
    noisy = {}                       # ref: why
    for ref, ps in pads.items():
        p = parts.get(ref)
        if p is None or p.feature or CONNECTOR_REF.match(ref):
            continue
        sw = sorted({net for _, net, _ in ps if SWITCH_NODE.match(net.rsplit('/', 1)[-1])})
        if sw:
            noisy[ref] = f'switch node {sw[0]}'
    quiet = {p.ref: 'a crystal' for p in parts.values() if is_crystal(p)}
    for z in view.zones:
        for r in view.zone_parts(z):
            if z.kind in NOISY_ZONES:
                noisy.setdefault(r, f'switching zone {z.name!r}')
            elif z.kind in QUIET_ZONES:
                quiet.setdefault(r, f'{z.kind} zone {z.name!r}')
    for r in view.noise_sensitive:
        quiet.setdefault(r, 'noise-sensitive')
    noisy = {r: w for r, w in noisy.items() if r in parts and r not in quiet}
    quiet = {r: w for r, w in quiet.items() if r in parts}
    if not noisy:
        raise Skip('no switch-node nets (SW, SW_*, *_SW, LX*, PHASE*, PH_*) and no '
                   'switching zones')
    if not quiet:
        raise Skip('no crystals, analog or rf zones or intent.noise.sensitive parts')
    out = []
    for q in sorted(quiet, key=natural):
        near = sorted((d, n) for n in noisy if not _same_group(view, n, q)
                      for d in [_closer(parts[q], parts[n], sep)] if d is not None)
        if near:
            d, n = near[0]
            others = ' '.join(sorted({m for _, m in near[1:]}, key=natural))
            out.append(('warning', f'{q} ({quiet[q]}) {d:.1f} mm from {n} ({noisy[n]})'
                        + (f', and from {others}' if others else '')
                        + f': keep {sep:g} mm between them', q))
    return out


def mounting_holes(ctx):
    """[(x, y, d, name, ref)] of the board's mounting holes, page mm: Edge.Cuts circles
    up to 10 mm across, and MountingHole footprints (their largest drill)."""
    holes = []
    for item in ctx.board_tree[1:]:
        if isinstance(item, list) and item and str(item[0]) == 'gr_circle':
            layer = find(item, 'layer')
            if layer and layer[1] == 'Edge.Cuts':
                c, e = find(item, 'center'), find(item, 'end')
                d = 2 * math.dist((float(c[1]), float(c[2])), (float(e[1]), float(e[2])))
                if d <= 10:
                    holes.append((float(c[1]), float(c[2]), d, '', None))
    for fp in find_all(ctx.board_tree, 'footprint'):
        name = str(fp[1]).split(':', 1)[-1]
        if not name.startswith('MountingHole'):
            continue
        drills = [float(dr[1]) for pad in find_all(fp, 'pad')
                  for dr in [find(pad, 'drill')] if dr and len(dr) > 1
                  and str(dr[1]) != 'oval']
        at = footprint_at(fp)
        ref = next((str(q[2]) for q in find_all(fp, 'property') if q[1] == 'Reference'), '?')
        x, y = float(at[1]), float(at[2])
        if drills and not any(math.dist((x, y), h[:2]) < 0.1 for h in holes):
            holes.append((x, y, max(drills), name, ref))
    return holes


def _hole_keep(view, hole):
    """{side: mm kept from the hole's centre}: hole_keep_mm, else its screw's washer."""
    from ..pcb.spec import washer_radius
    _, _, d, name, _ = hole
    r = view.hole_keep or washer_radius(d, name)
    return {'top': r, 'bot': r}


def clearances(ctx):
    """L4: courtyards `edge` from the board edge (connectors and parts with `overhang`
    excepted), out of each mounting hole's washer, `gap` from each other (`ic_gap` around
    an IC); rotations in steps of 90 degrees; large MLCCs MLCC_REACH from holes and
    connectors."""
    from shapely.geometry import Point, Polygon
    view, parts = ctx.placement, ctx.board_parts
    outline = ctx.outline
    if outline is None:
        raise Skip('no closed board outline')
    origin = ctx.board_origin
    holes = mounting_holes(ctx)
    hole_refs = {r for r, p in parts.items() if is_mounting_hole(p)}
    outer = Polygon(outline.exterior) if outline.geom_type == 'Polygon' else outline
    cutouts = [Polygon(r) for r in getattr(outline, 'interiors', [])
               if not any(Polygon(r).contains(Point(h[:2])) for h in holes)]
    rim = outer.exterior if outline.geom_type == 'Polygon' else outer.boundary
    out = []
    real = {r: p for r, p in parts.items() if not p.feature and p.courtyard is not None}
    for r, p in sorted(real.items(), key=lambda kv: natural(kv[0])):
        if r in view.overhang or CONNECTOR_REF.match(r):
            continue
        if not outer.covers(Point(p.x, p.y)):
            continue                 # parked off the board: L2 says so
        d = min([rim.distance(p.courtyard)] + [c.exterior.distance(p.courtyard)
                                               for c in cutouts])
        if not outer.contains(p.courtyard):
            d = 0.0
        if d < view.edge - 1e-3:
            out.append(('error', f'{r} courtyard {d:.2f} mm from the board edge, less than '
                        f'{view.edge:g} mm (`edge_mm` in [intent.placement]; `overhang` there '
                        'for a part that sits at the edge on purpose)', r))
    for h in holes:
        keep = _hole_keep(view, h)
        u, v = h[0] - origin[0], h[1] - origin[1]
        for r, p in sorted(parts.items(), key=lambda kv: natural(kv[0])):
            if r in hole_refs or p.courtyard is None or p.side not in keep:
                continue
            d = Point(h[:2]).distance(p.courtyard)
            if d < keep[p.side] - 1e-3:
                out.append(('error', f'{r} courtyard {d:.2f} mm from the centre of the '
                            f'{h[2]:g} mm hole at ({u:.2f}, {v:.2f}), inside the '
                            f'{keep[p.side]:g} mm its screw head and washer cover on the '
                            f'{p.side} (`hole_keep_mm` in [intent.placement]: the standoff or '
                            'head used)', r))
    close = []
    limits = '`gap_mm` / `ic_gap_mm`'
    refs = sorted(real, key=natural)
    for i, a in enumerate(refs):
        for b in refs[i + 1:]:
            pa, pb = real[a], real[b]
            if pa.side != pb.side:
                continue
            limit = view.ic_gap if IC_REF.match(a) or IC_REF.match(b) else view.gap
            d = _closer(pa, pb, limit)
            if d is not None and d > 1e-6:          # an overlap is DRC's (L2)
                close.append((a, b, d, limit))
    for a, b, d, limit in close[:LISTED]:
        out.append(('warning', f'{a} and {b} courtyards {d:.2f} mm apart, less than '
                    f'{limit:g} mm ({limits})', a))
    if len(close) > LISTED:
        out.append(('warning', f'{len(close) - LISTED} more pairs of courtyards closer than '
                    f'{limits}', ''))
    for r, p in sorted(real.items(), key=lambda kv: natural(kv[0])):
        off = p.rot % 90
        if min(off, 90 - off) > 0.01 and r not in view.rotated:
            out.append(('warning', f'{r} turned {p.rot:g} degrees: 0, 90, 180 or 270 unless '
                        'its datasheet asks (then name it in `rotated` of [intent.placement])', r))
    for r, p in sorted(real.items(), key=lambda kv: natural(kv[0])):
        if not LARGE_MLCC.match(p.name):
            continue
        near = [(Point(h[:2]).distance(p.courtyard) - h[2] / 2,
                 f'the hole at ({h[0] - origin[0]:.1f}, {h[1] - origin[1]:.1f})')
                for h in holes]
        near += [(p.courtyard.distance(q.courtyard), q.ref) for q in real.values()
                 if CONNECTOR_REF.match(q.ref)]
        near = sorted(n for n in near if n[0] < MLCC_REACH)
        if near:
            out.append(('warning', f'{r} ({p.name}) {max(near[0][0], 0):.1f} mm from '
                        f'{near[0][1]}: a large MLCC keeps {MLCC_REACH:g} mm from mounting '
                        'holes and connectors, where the board flexes and cracks it', r))
    return out


def placed_from_outside(p):
    """A part whose side the cable, the stack or the enclosure sets: a connector, a switch,
    an LED, a display."""
    return bool(CONNECTOR_REF.match(p.ref) or re.match(r'^(SW|S|BTN|LED|DS)\d', p.ref)
                or p.lib.startswith(('LED', 'Button_Switch', 'Display'))
                or p.name.startswith('LED'))


def never_on_bottom(p):
    """Why a part does not belong on the bottom side (L6), or None."""
    name, ref = p.name, p.ref
    if placed_from_outside(p):
        return None
    if p.through_hole:
        return 'a through-hole part'
    if 'BGA' in name.upper():
        return 'a BGA'
    if ELECTROLYTIC.match(name):
        return 'an electrolytic capacitor (heavy and tall)'
    if p.lib.startswith('Transformer') or re.match(r'^T\d', ref):
        return 'a transformer (heavy)'
    if p.lib.startswith('Battery') or BATTERY.match(ref):
        return 'a battery'
    if re.match(r'^L\d', ref) and p.area > LARGE_INDUCTOR_AREA:
        return f'an inductor of {p.area:.0f} mm2 (heavy)'
    return None


def bottom_side(ctx):
    """L6: parts on top; of those the house places, on the bottom only small light ones, and
    using it at all is the user's cost decision.  Parts named in intent.placement.bottom are
    agreed, and one soldered by hand (fab.assembly off, or in fab.exclude) hangs over no
    reflow oven and costs no assembly pass."""
    parts, outline = ctx.board_parts, ctx.outline
    bottom = [p for p in parts.values() if p.side == 'bot' and not p.feature]
    if not bottom:
        raise Skip('no parts on the bottom')
    fab, agreed = ctx.cfg.fab, ctx.placement.bottom
    placed = [p for p in bottom if fab.assembly and p.ref not in fab.exclude]
    asked = [p for p in placed if p.ref not in agreed]
    out = []
    for p in sorted(asked, key=lambda p: natural(p.ref)):
        why = never_on_bottom(p)
        if why:
            out.append(('error', f'{p.ref} ({p.name}) on the bottom is {why}: only when the '
                        'drawing requires it and the user agrees (kh ask --rule L6; then '
                        'name it in `bottom` of [intent.placement])', p.ref))
        elif LARGE_PASSIVE.match(p.name):
            out.append(('warning', f'{p.ref} ({p.name}) on the bottom: passives there are '
                        '0201 to 0805', p.ref))
        elif IC_REF.match(p.ref) and p.area > LARGE_IC_AREA:
            out.append(('warning', f'{p.ref} ({p.name}) on the bottom: ICs there are small '
                        'and light (SOIC, small QFN)', p.ref))
    full = ''
    if outline is not None:
        top = sum(p.area for p in parts.values() if p.side == 'top' and not p.feature)
        full = f' with the top {top / outline.area:.0%} full'
    shown = asked or bottom
    said = f'{len(shown)} parts on the bottom ({_refs(p.ref for p in shown)}){full}'
    if asked:
        out.append(('warning', f'{said}: a second assembly pass, for one of L6\'s reasons and '
                    'with the user\'s consent (then name them in `bottom` of '
                    '[intent.placement])', ''))
    else:
        out.append(('info', f'{said}: ' + ('agreed in [intent.placement], or soldered by hand'
                    if placed else 'soldered by hand, no assembly pass'), ''))
    return out


def thermal(ctx):
    """L7: `hot` parts keep `separation` from heat-sensitive ones (crystals, electrolytics,
    batteries, heat_sensitive), parts of one group excepted."""
    view, parts = ctx.placement, ctx.board_parts
    if not view.hot:
        raise Skip('no hot parts declared in [intent.thermal]')
    sensitive = {p.ref: 'a crystal' for p in parts.values() if is_crystal(p)}
    sensitive.update({p.ref: 'an electrolytic' for p in parts.values()
                      if ELECTROLYTIC.match(p.name)})
    sensitive.update({p.ref: 'a battery' for p in parts.values()
                      if BATTERY.match(p.ref) or p.lib.startswith('Battery')})
    sensitive.update({r: 'heat-sensitive' for r in view.heat_sensitive})
    out = []
    for h in sorted(view.hot, key=natural):
        if h not in parts:
            continue
        for s in sorted(sensitive, key=natural):
            if s == h or s not in parts or s in view.hot or _same_group(view, h, s):
                continue
            d = _closer(parts[h], parts[s], view.separation)
            if d is not None:
                out.append(('warning', f'{s} ({sensitive[s]}) {d:.1f} mm from hot {h}: keep '
                            f'{view.separation:g} mm, or move it upstream of the airflow', s))
    return out


def test_points(ctx):
    """L8: a test point on every rail and ground (the power symbols' nets), on one side,
    TP_PITCH apart, pads TP_PAD across."""
    parts, pads = ctx.board_parts, ctx.board_pad_map
    rails = ctx.rails
    if not rails:
        raise Skip('no power symbols: no rails to give test points')
    tps = {r: p for r, p in parts.items() if is_test_point(p)}
    on_board = {net for ps in pads.values() for _, net, _ in ps}
    tested = {net for r in tps for _, net, _ in pads.get(r, [])}
    out = []
    missing = sorted((r for r in rails if r in on_board and r not in tested), key=natural)
    if missing:
        out.append(('warning', f'no test point on {", ".join(missing)}: every rail and '
                    'ground gets one', ''))
    if len({p.side for p in tps.values()}) > 1:
        out.append(('warning', 'test points on both sides: a fixture probes one side', ''))
    shapes = [(r, g) for r in tps for _, _, g in pads.get(r, [])]
    small = sorted({r for r, g in shapes
                    if min(g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1])
                    < TP_PAD - 1e-3}, key=natural)
    if small:
        out.append(('warning', f'test point pads under {TP_PAD:g} mm: {_refs(small)}', ''))
    for i, (a, ga) in enumerate(shapes):
        for b, gb in shapes[i + 1:]:
            if a != b and parts[a].side == parts[b].side:
                d = ga.centroid.distance(gb.centroid)
                if d < TP_PITCH - 1e-3:
                    out.append(('warning', f'test points {a} and {b} {d:.2f} mm apart, less '
                                f'than {TP_PITCH:g} mm (2.54 mm preferred)', a))
    return out


def _in_line(pts, tol=1.0):
    """Whether the points lie within tol mm of one straight line."""
    from itertools import combinations
    for a, b, c in combinations(pts, 3):
        base = math.dist(a, b) or 1e-9
        h = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / base
        if h > tol:
            return False
    return True


def fiducials(ctx):
    """L8: FIDUCIALS global fiducials on each side with parts, not in a line."""
    if not ctx.cfg.fab.assembly:
        raise Skip('fab.assembly is off: no machine places the parts')
    parts = ctx.board_parts
    sides = [s for s in ('top', 'bot')
             if any(p.side == s and not p.feature for p in parts.values())]
    out = []
    for s in sides:
        fids = [(p.x, p.y) for p in parts.values() if is_fiducial(p) and p.side == s]
        if len(fids) < FIDUCIALS:
            out.append(('warning', f'{len(fids)} fiducials on the {s}, which has parts: '
                        f'{FIDUCIALS}, not in a line (Fiducial footprints), or '
                        'the house puts them on the panel rails (ask)', ''))
        elif _in_line(fids):
            out.append(('warning', f'the fiducials on the {s} stand in a line: the machine '
                        'cannot find the board\'s rotation from them', ''))
    return out


def silkscreen(ctx):
    """L8: silkscreen DRC (over pads, over other silk, past the edge, text sizes) before
    routing; a reference on the silkscreen for each part, SILK_TEXT or larger; the board's
    name and revision in silk text."""
    out = summarize(v for v in drc_items(ctx.drc) if not v.get('excluded')
                    and DRC_SILK.search(v.get('type', '')))
    parts = ctx.board_parts
    h_min, t_min = SILK_TEXT
    hidden, small = [], []
    for r, p in parts.items():
        if p.feature or p.ref_text is None:
            continue
        layer, h, t, hide = p.ref_text
        if hide or not layer.endswith('SilkS'):
            hidden.append(r)
        elif h < h_min - 1e-3 or (t is not None and t < t_min - 1e-3):
            small.append(r)
    if hidden:
        out.append(('warning', f'{len(hidden)} parts show no reference on the silkscreen: '
                    f'{_refs(hidden)}', ''))
    if small:
        out.append(('warning', f'references under {h_min:g} mm high or {t_min:g} mm thick: '
                    f'{_refs(small)}', ''))
    texts = []
    for item in ctx.board_tree[1:]:
        if isinstance(item, list) and item and str(item[0]) in ('gr_text', 'gr_text_box'):
            layer = find(item, 'layer')
            if layer and str(layer[1]).endswith('SilkS'):
                texts.append(str(item[1]))
                h, t = _font(item)
                if h < h_min - 1e-3 or (t is not None and t < t_min - 1e-3):
                    out.append(('warning', f'silkscreen text {str(item[1])[:30]!r} '
                                f'{h:g} mm high, {t if t is not None else "default"} thick: '
                                f'at least {h_min:g} / {t_min:g} mm', ''))
    if not any(REVISION.search(t) for t in texts):
        out.append(('warning', 'no board name and revision on the silkscreen: a text such as '
                    '"<board> rev A 2026-12" (or ${REVISION}) in an open area', ''))
    return out


def _probe(ctx, req, row):
    from shapely.geometry import Point

    from ..pcb.parts import reference
    name = f'{req.ref}.{req.pad}'
    pads = [p for p in ctx.copper.pads if (p.ref, p.num) == (req.ref, req.pad)]
    if len(pads) != 1:
        return False, f'{name} needs one dedicated test pad'
    if not is_test_point(ctx.board_parts[req.ref]):
        raise ValueError(f'{name} needs a dedicated test point or manual access review')
    pad, = pads
    face = 'F' if req.face == 'top' else 'B'
    if pad.net != req.net or f'{face}.Cu' not in pad.layers:
        return False, f'{name} must reach {req.net} on the {req.face}'
    if pad.through or pad.drill:
        raise ValueError(f'{name} needs a separate assessment of hole and probe geometry')
    owner, node = next((fp, p) for fp in find_all(ctx.board_tree, 'footprint')
                       if reference(fp) == req.ref for p in find_all(fp, 'pad')
                       if str(p[1]) == req.pad)
    layers = find(node, 'layers') or []
    if f'{face}.Mask' not in layers and '*.Mask' not in layers:
        return False, f'{name} has no mask opening on the {req.face}'
    margin = find(node, 'solder_mask_margin') or find(owner, 'solder_mask_margin') or (
        find(find(ctx.board_tree, 'setup') or [], 'pad_to_mask_clearance'))
    radius = req.diameter_mm / 2
    center = Point(pad.at)
    available = center.distance(pad.shape.boundary) + min(0, float(margin[1]) if margin else 0)
    row.update(contact_mm=2 * available, page_mm=list(pad.at))
    if not pad.shape.covers(center) or available + 1e-9 < radius:
        return False, f'{name} has too little exposed copper for a {req.diameter_mm:g} mm tip'
    if ctx.outline is None:
        raise ValueError('need a closed outline for probe access')
    reach = radius + req.keepout_mm
    if not ctx.outline.covers(center) or center.distance(ctx.outline.boundary) < reach:
        return False, f'{name} lacks probe clearance at the board edge'
    for ref, part in ctx.board_parts.items():
        if ref == req.ref or part.side != ('top' if face == 'F' else 'bot'):
            continue
        if part.courtyard is None:
            raise ValueError(f'{ref} lacks a courtyard for probe clearance')
        if center.distance(part.courtyard) < reach:
            return False, f'{name} probe clearance blocked by {ref}'
    return True, f'{name} on {req.net} accessible from {req.face} in nominal geometry'


def probe_access(ctx):
    from .engineering import assess
    return assess(ctx, 'placement', dict(probe=_probe))
