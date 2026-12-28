"""Courtyard placer: each support part goes to the free spot where its pads sit closest to
the pins it connects to (decoupling at the supply pins, set resistors at their pins).

Boxes are (u0, v0, u1, v1) in board mm; a position is (u, v, rot, side)."""
import math
import re

import numpy as np
from shapely.geometry import Point, box
from shapely.ops import unary_union

IC_REF = re.compile(r'^(U|IC)\d')        # an IC's reference: `ic_gap` around it


def fmt(b):
    return '(' + ', '.join(f'{x:.2f}' for x in b) + ')'


def overlap(a, b, gap=0.05):
    return not (a[2] + gap <= b[0] or b[2] + gap <= a[0] or a[3] + gap <= b[1] or
                b[3] + gap <= a[1])


def sides(side):
    return ('top', 'bot') if side == 'both' else (side,)


def other(side):
    return 'top' if side == 'bot' else 'bot'


class Placer:
    """parts {ref: Part}; pinnet {(ref, pad): net}.

    inside(box) -> bool: the courtyard is inside the board (with its edge clearance);
    gap: courtyard to courtyard; holes: [(u, v, {'top': r, 'bot': r})] kept clear by r;
    overhang: refs allowed past the board edge; no_collide: refs whose courtyards other
    parts may overlap (their real footprint area is given as keepouts instead);
    near_mode: 'only' = a part with `near` pins is pulled to those pins alone, 'add' = to
    them and (at half weight) to the group's earlier parts too;
    ground_nets: nets that pull only toward the group's IC (a plane, not a trace);
    ic_gap: courtyard to courtyard when either part is an IC (IC_REF), default `gap`;
    zones: {ref: [box]}: the part's courtyard stays inside one of the boxes' union."""

    def __init__(self, parts, pinnet, inside=None, gap=0.05, holes=(), overhang=(),
                 no_collide=(), near_mode='only', ground_nets=('GND',), step=0.2, reach=16.0,
                 rotate_max_pads=4, ic_gap=None, zones=None):
        self.parts, self.pinnet = parts, pinnet
        self.inside = inside or (lambda b: True)
        self.gap, self.holes = gap, list(holes)
        self.ic_gap = gap if ic_gap is None else ic_gap
        self.zones = {}
        for ref, rects in (zones or {}).items():
            self.zones[ref] = unary_union([box(*r) for r in rects])
        self.overhang, self.no_collide = set(overhang), set(no_collide)
        self.near_mode, self.ground_nets = near_mode, set(ground_nets)
        self.step, self.reach, self.rotate_max_pads = step, reach, rotate_max_pads
        self.keepout = {'top': [], 'bot': []}
        self.no_pads = {'top': [], 'bot': []}    # copper keepouts: no pin comes through either
        self.through = []            # parts auto() placed with pads on the far side

    def add_keepout(self, side, rect):
        for s in sides(side):
            self.keepout[s].append(tuple(rect))

    def placed(self, side):
        return [p for p in self.parts.values()
                if p.pos and p.pos[3] == side and p.ref not in self.no_collide]

    def why(self, part, at, gap=None):
        """'free', or why the part's courtyard can't be at `at`.  gap: courtyard to
        courtyard, the placer's own by default; 0 for a part placed by hand, which need
        only not overlap the others."""
        b = part.box(at)
        side = at[3]
        for q in self.placed(side):
            if q is part:
                continue
            g = gap if gap is not None else (
                self.ic_gap if IC_REF.match(part.ref) or IC_REF.match(q.ref) else self.gap)
            if overlap(b, q.box(), g):
                return f'courtyard {fmt(b)} hits {q.ref} {fmt(q.box())}'
        zone = self.zones.get(part.ref)
        if zone is not None and not zone.buffer(1e-6).contains(box(*b)):
            return f'courtyard {fmt(b)} outside its zone'
        for k in self.keepout[side]:
            if overlap(b, k, 0):
                return f'courtyard {fmt(b)} in reserved {fmt(k)}'
        for u, v, keep in self.holes:
            if box(*b).distance(Point(u, v)) < keep.get(side, 0):
                return f'courtyard {fmt(b)} on the hole at ({u}, {v})'
        if part.ref not in self.overhang and not self.inside(b):
            return (f'courtyard {fmt(b)} outside the board or nearer its edge than '
                    '`edge` (`overhang` for a part at the edge on purpose)')
        return 'free'

    def free(self, part, at):
        return self.why(part, at) == 'free'

    def why_far(self, part, at):
        """'free', or why an automatically placed part can't be at `at` because of the far
        side: its pads that reach the far side (through-hole, or SMD on the far copper)
        under a part or in a copper keepout there, or its courtyard on such pads of a part
        placed before it.
        (Fixed parts bring their far-side keepouts through `add_keepout`, by their own
        `far_side` setting.)"""
        b, far = part.box(at), other(at[3])
        through = getattr(part, 'through', None)
        for t in (through(at) if through else []):
            for q in self.placed(far):
                if q is not part and overlap(t, q.box(), 0):
                    return (f'far-side pad {fmt(t)} under {q.ref} {fmt(q.box())} '
                            f'on the {far}')
            for k in self.no_pads[far]:
                if overlap(t, k, 0):
                    return f'far-side pad {fmt(t)} in a keepout {fmt(k)} on the {far}'
        for q in self.through:
            if q is not part and q.pos and q.pos[3] == far:
                for t in q.through():
                    if overlap(b, t, 0):
                        return f'courtyard {fmt(b)} on {q.ref} far-side pad {fmt(t)}'
        return 'free'

    def targets(self, part, opts, anchors):
        """[(net, (u, v), weight)] the part's pads should sit close to."""
        out = []
        for ref, pin in opts.get('near', []):
            for n, u, v in self.parts[ref].pads():
                if n == pin:
                    out.append((self.pinnet.get((ref, n)), (u, v), 1.0))
        my_nets = {self.pinnet.get((part.ref, n)) for n, _, _ in part.pads((0, 0, 0, 'top'))}
        near = 'near' in opts
        for ref in ([] if near and self.near_mode == 'only' else anchors):
            q = self.parts.get(ref)
            if not q or not q.pos or q is part:
                continue
            for n, u, v in q.pads():
                net = self.pinnet.get((ref, n))
                if net not in my_nets or net is None:
                    continue
                if net in self.ground_nets and ref != anchors[0]:
                    continue                  # ground: only the IC's own pins
                w = 0.5 if (near or net in self.ground_nets) else 1.0
                out.append((net, (u, v), w))
        return out

    def cost(self, part, at, targets):
        """Sum over the part's pads of the weighted distance to the nearest target point on
        the pad's net."""
        by_net = {}
        for net, pt, w in targets:
            by_net.setdefault(net, []).append((pt, w))
        c = 0.0
        for n, u, v in part.pads(at):
            pts = by_net.get(self.pinnet.get((part.ref, n)))
            if pts:
                c += min(math.hypot(u - x, v - y) * w for (x, y), w in pts)
        return c

    def auto(self, part, opts, anchors):
        """Best free spot on a `step` grid within `reach` of the targets' centroid; the cost
        (Placer.cost plus a small pull to the centroid) is evaluated on the whole grid at
        once at the positions the part would take (rounded to 0.01 mm).  Ties go to the
        first candidate in (rotation, u, v) order.  Small parts (<= rotate_max_pads pads)
        also try the four rotations."""
        side = opts.get('side', 'top')
        targets = self.targets(part, opts, anchors)
        if not targets:
            raise RuntimeError(f'{part.ref}: nothing to place it near (no shared nets with '
                               f'{anchors[:1] or "its group"}; give it near: pins)')
        cu = sum(p[1][0] for p in targets) / len(targets)
        cv = sum(p[1][1] for p in targets) / len(targets)
        rots = (0, 90, 180, 270) if len(part.pads((0, 0, 0, side))) <= self.rotate_max_pads \
            else (0,)
        k = int(self.reach / self.step)
        g = np.arange(-k, k + 1) * self.step
        gi, gj = np.meshgrid(g, g, indexing='ij')
        # candidate positions as placed (0.01 mm), and the cost evaluated there
        U = np.array([round(float(cu + x), 2) for x in g])[:, None] + 0 * gj
        V = np.array([round(float(cv + x), 2) for x in g])[None, :] + 0 * gi
        by_net = {}
        for net, p, w in targets:
            by_net.setdefault(net, []).append((p, w))
        cands = []
        for rot in rots:
            c = 0.02 * np.hypot(gi, gj)
            for n, pu, pv in part.pads((0, 0, rot, side)):
                pts = by_net.get(self.pinnet.get((part.ref, n)))
                if not pts:
                    continue
                c = c + np.min([np.hypot(U + pu - x, V + pv - y) * w for (x, y), w in pts],
                               axis=0)
            for idx in np.argsort(c, axis=None, kind='stable'):
                i, j = np.unravel_index(idx, c.shape)
                cands.append((float(c[i, j]), (float(U[i, j]), float(V[i, j]), rot, side)))
        cands.sort(key=lambda t: t[0])
        for _, at in cands:
            if self.free(part, at) and self.why_far(part, at) == 'free':
                part.place(*at)
                if getattr(part, 'through', None) and part.through():
                    self.through.append(part)
                return at
        where = ' inside its zone' if part.ref in self.zones else ''
        raise RuntimeError(f'{part.ref}: no free spot{where} near ({cu:.1f}, {cv:.1f}) '
                           f'{side}')
