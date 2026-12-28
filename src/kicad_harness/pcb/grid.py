"""Board-independent raster geometry and path search."""
import heapq
import math

import numpy as np
import shapely
from shapely.geometry import Point

NONET = -1                       # copper that belongs to no net, the board edge, holes
SQUARE_PAD = 1.5                 # mm, a pad this narrow is left square from its middle (R6)
SQUARE_COST = 3.0                # mm of path per mm a start cell lies off a centre line
NECK_COST = 4.0                  # a step inside a neck region costs this many times more
TURN_COST = 0.5                  # mm of path that a turn by 45 degrees costs: straight first (R4)
KEEPOUT = -2                     # a rule area that allows no tracks (or no vias)
DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]


class NoRoute(RuntimeError):
    """No clear path between the terminals on the allowed layers."""


def dilate(m, r):
    """bool (ny, nx) grown by a disk of r cells."""
    if r <= 0:
        return m.copy()
    R = int(math.floor(r))
    ny, nx = m.shape
    c = np.cumsum(np.pad(m, ((0, 0), (R + 1, R + 1))).astype(np.int32), axis=1)
    rows, out = {}, np.zeros_like(m)
    for dj in range(-R, R + 1):
        w = int(math.floor(math.sqrt(max(r * r - dj * dj, 0))))
        if w not in rows:
            rows[w] = (c[:, R + 1 + w:R + 1 + w + nx] - c[:, R - w:R - w + nx]) > 0
        rw = rows[w]
        if dj >= 0:
            out[dj:] |= rw[:ny - dj]
        else:
            out[:ny + dj] |= rw[-dj:]
    return out


def shifted(m, di, dj):
    """out[j, i] = m[j + dj, i + di] (False off the grid)."""
    ny, nx = m.shape
    out = np.zeros_like(m)
    ys, yd = (slice(dj, ny), slice(0, ny - dj)) if dj >= 0 else (slice(0, ny + dj), slice(-dj, ny))
    xs, xd = (slice(di, nx), slice(0, nx - di)) if di >= 0 else (slice(0, nx + di), slice(-di, nx))
    out[yd, xd] = m[ys, xs]
    return out


class Patch:
    """A bool raster kept only over the box it covers (offset j0, i0), grown as copper is
    added outside it: a net's own copper on a layer, which a full-board array per net,
    layer and kind would make gigabytes of on a fine grid."""
    __slots__ = ('j0', 'i0', 'a')

    def __init__(self):
        self.j0 = self.i0 = 0
        self.a = None

    def box(self):
        return self.j0, self.j0 + self.a.shape[0], self.i0, self.i0 + self.a.shape[1]

    def merge(self, j0, j1, i0, i1, m):
        """OR m (bool, the box [j0:j1, i0:i1]) in; returns the cells it newly set."""
        if self.a is None:
            self.j0, self.i0, self.a = j0, i0, np.zeros((j1 - j0, i1 - i0), bool)
        else:
            J0, J1, I0, I1 = self.box()
            if j0 < J0 or i0 < I0 or j1 > J1 or i1 > I1:
                n0, n1, m0, m1 = min(J0, j0), max(J1, j1), min(I0, i0), max(I1, i1)
                b = np.zeros((n1 - n0, m1 - m0), bool)
                b[J0 - n0:J1 - n0, I0 - m0:I1 - m0] = self.a
                self.j0, self.i0, self.a = n0, m0, b
        part = self.a[j0 - self.j0:j1 - self.j0, i0 - self.i0:i1 - self.i0]
        new = m & ~part
        part |= new
        return new

    def at(self, j, i):
        if self.a is None:
            return False
        jj, ii = j - self.j0, i - self.i0
        return 0 <= jj < self.a.shape[0] and 0 <= ii < self.a.shape[1] and bool(self.a[jj, ii])

    def subtract_from(self, b):
        """b (int, ny x nx) minus this raster where it lies."""
        if self.a is not None:
            j0, j1, i0, i1 = self.box()
            b[j0:j1, i0:i1] -= self.a

    def cells(self, keep=None):
        """(js, is) of the cells set, global; keep (bool, ny x nx): only where it is True."""
        if self.a is None:
            return [], []
        j0, j1, i0, i1 = self.box()
        a = self.a if keep is None else self.a & keep[j0:j1, i0:i1]
        js, is_ = np.nonzero(a)
        return js + j0, is_ + i0


class Grid:
    """Rasters of the copper on `layers` over a w x h mm area (u right, v down), cell
    centres at multiples of `pitch`.

    A cell is free for net n on a layer when no copper of another net lies within
    clearance + width / 2 of its centre (`track` raster), or within clearance + via
    radius (`via` raster, every layer)."""

    def __init__(self, w, h, layers, pitch=0.1, clearance=0.2, width=0.2, via_d=0.6,
                 margin=0.02, via_drill=0.3, hole_gap=0.25, neck=None):
        self.pitch, self.layers = pitch, list(layers)
        self.nx, self.ny = int(round(w / pitch)) + 1, int(round(h / pitch)) + 1
        self.clearance, self.width, self.via_d, self.margin = clearance, width, via_d, margin
        self.reach = {'track': clearance + width / 2 + margin,
                      'via': clearance + via_d / 2 + margin}
        # a neck region (a fine-pitch part's courtyard): tracks there are drawn narrower
        # and keep less clearance, as the board's custom rule allows (set_neck()); a path
        # pays `neck_cost` times as much for each step in it, so that it escapes the part
        # there rather than cross it
        self.neck_mask = None
        self.neck_cost = 1.0
        shape = (len(self.layers), self.ny, self.nx)
        self.count = {k: np.zeros(shape, np.int16) for k in self.reach}
        self.mask = {k: {} for k in self.reach}       # (net, layer) -> bool (ny, nx)
        self.copper = {}                               # (net, layer) -> Patch, own
        # drilled holes of any net: a new via keeps hole_gap from each (hole to hole)
        self.hole_reach = hole_gap + via_drill / 2 + margin
        self.holes = np.zeros((self.ny, self.nx), bool)
        self.geoms = {L: [] for L in range(len(self.layers))}   # [(net, geom)] exact

    # ----------------------------------------------------------- rasters
    def li(self, layer):
        return self.layers.index(layer) if isinstance(layer, str) else int(layer)

    def set_neck(self, region, width, clearance, cost=1.0):
        """Inside `region` (shapely, u v) a track is `width` wide and keeps `clearance`:
        the `neck` raster holds every copper added afterwards grown by that reach, and
        blocked() reads it there.  Call before any copper is added."""
        self.reach['neck'] = clearance + width / 2 + self.margin
        self.neck_width, self.neck_clearance, self.neck_cost = width, clearance, cost
        self.count['neck'] = np.zeros((len(self.layers), self.ny, self.nx), np.int16)
        self.mask['neck'] = {}
        m = np.zeros((self.ny, self.nx), bool)
        c = self.cells(region)
        if c is not None:
            j0, j1, i0, i1, mm = c
            m[j0:j1, i0:i1] = mm
        self.neck_mask = m

    def cells(self, geom, grow=0.0):
        """(j0, j1, i0, i1, bool mask) of the cell centres inside geom grown by `grow`."""
        g = geom.buffer(grow, 8) if grow else geom
        if g.is_empty:
            return None
        u0, v0, u1, v1 = g.bounds
        p = self.pitch
        i0, i1 = max(0, int(math.floor(u0 / p))), min(self.nx, int(math.ceil(u1 / p)) + 1)
        j0, j1 = max(0, int(math.floor(v0 / p))), min(self.ny, int(math.ceil(v1 / p)) + 1)
        if i0 >= i1 or j0 >= j1:
            return None
        us, vs = np.meshgrid(np.arange(i0, i1) * p, np.arange(j0, j1) * p)
        # prepared: shapely 2.0 (KiCad's Python) otherwise tests each cell against every
        # vertex, minutes for the board-edge frame over a fine grid
        shapely.prepare(g)
        return j0, j1, i0, i1, shapely.contains_xy(g, us, vs)

    def add(self, net, layer, geom, kinds=None, exact=True):
        """Copper of `net` (NONET: of no net) on a layer (name, index, or None: all).
        kinds: the rasters it blocks ('track', 'via'; default both); exact: also kept
        for the exact clearance checks."""
        if geom is None or geom.is_empty:
            return
        for L in (range(len(self.layers)) if layer is None else [self.li(layer)]):
            if exact:
                self.geoms[L].append((net, geom))
            for kind, grow in self.reach.items():
                if kinds is not None and kind not in kinds and not (
                        kind == 'neck' and 'track' in kinds):
                    continue
                c = self.cells(geom, grow)
                if c is None:
                    continue
                j0, j1, i0, i1, m = c
                new = self.mask[kind].setdefault((net, L), Patch()).merge(j0, j1, i0, i1, m)
                self.count[kind][L, j0:j1, i0:i1] += new
            if kinds is not None:
                continue
            c = self.cells(geom)
            if c is not None:
                j0, j1, i0, i1, m = c
                self.copper.setdefault((net, L), Patch()).merge(j0, j1, i0, i1, m)

    def blocked(self, net, kind='track'):
        """bool (layers, ny, nx): cells net may not use (for tracks inside the neck
        region, by the neck's reach)."""
        b = self.count[kind].copy()
        if net != NONET:
            for L in range(len(self.layers)):
                own = self.mask[kind].get((net, L))
                if own is not None:
                    own.subtract_from(b[L])
        if kind == 'track' and self.neck_mask is not None:
            return np.where(self.neck_mask[None], self.blocked(net, 'neck'), b > 0)
        return b > 0

    def keep_out(self, layer, geom, tracks=True, vias=True):
        """A rule area on a layer (name, index, or None: all): no track and / or no via of
        any net may touch geom.  Touching is what KiCad's DRC reports there, so a track
        may run right beside it: no clearance is added."""
        if geom is None or geom.is_empty:
            return
        for L in (range(len(self.layers)) if layer is None else [self.li(layer)]):
            kinds = [('track', tracks, self.width / 2), ('via', vias, self.via_d / 2)]
            if self.neck_mask is not None:
                kinds.append(('neck', tracks, self.neck_width / 2))
            for kind, on, half in kinds:
                c = self.cells(geom, half + self.margin) if on else None
                if c is None:
                    continue
                j0, j1, i0, i1, m = c
                new = self.mask[kind].setdefault((KEEPOUT, L), Patch()).merge(j0, j1, i0, i1, m)
                self.count[kind][L, j0:j1, i0:i1] += new
            if tracks:                      # the exact checks (stubs, pairs) keep off it too
                self.geoms[L].append((KEEPOUT, geom))

    def add_hole(self, u, v, d):
        """A drilled hole of diameter d (any net)."""
        c = self.cells(Point(u, v).buffer(d / 2, 8), self.hole_reach)
        if c is not None:
            j0, j1, i0, i1, m = c
            self.holes[j0:j1, i0:i1] |= m

    def pair_blocked(self, p, n, grow):
        """bool (layers, ny, nx): cells the centreline of the pair (nets p, n) may not use:
        copper of any other net within the track reach grown by `grow` mm."""
        b = self.count['track'].copy()
        for net in (p, n):
            for L in range(len(self.layers)):
                own = self.mask['track'].get((net, L))
                if own is not None:
                    own.subtract_from(b[L])
        b = b > 0
        return np.stack([dilate(b[L], grow / self.pitch) for L in range(len(self.layers))])

    def pair_via_ok(self, ok_left, ok_right, sv):
        """[bool (ny, nx)] per direction of DIRS: a pair of vias fits here, sv either side
        of the cell square to that direction (ok_left / ok_right: where each one fits)."""
        out = []
        for di, dj in DIRS:
            nu, nv = -dj / math.hypot(di, dj), di / math.hypot(di, dj)    # left normal
            m = np.ones_like(ok_left)
            for ok, k in ((ok_left, 1), (ok_right, -1)):
                fu, fv = k * nu * sv / self.pitch, k * nv * sv / self.pitch
                for a in {math.floor(fu + 1e-9), math.ceil(fu - 1e-9)}:
                    for b in {math.floor(fv + 1e-9), math.ceil(fv - 1e-9)}:
                        m &= shifted(ok, a, b)
            out.append(m)
        return out

    def via_ok(self, net):
        """bool (ny, nx): a via of net fits here (free on every layer, clear of holes)."""
        return ~self.blocked(net, 'via').any(axis=0) & ~self.holes

    def clear(self, net, layer, geom, gap):
        """Exact check: geom on layer keeps `gap` from every other net's copper."""
        L = self.li(layer)
        return all(n == net or g.distance(geom) >= gap - 1e-6 for n, g in self.geoms[L]
                   if g.distance(geom) < gap + 1)

    # ----------------------------------------------------------- search
    def index(self, u, v):
        return (min(self.nx - 1, max(0, int(round(u / self.pitch)))),
                min(self.ny - 1, max(0, int(round(v / self.pitch)))))

    def search(self, net, starts, goals, layers=None, cost=None, via_cost=1.5,
               turn_cost=TURN_COST, region=None, limit=1_500_000, blocked=None, pair_vias=None,
               max_turn=None, goal_dirs=None, straight=1, goal_dir=None, grow=0.0,
               dear=None, dear_cost=6.0):
        """A* from `starts` to `goals`, each {(L, i, j): extra cost}; a start's value may
        be (cost, direction index) for a path that leaves it that way.  layers: indices
        allowed; cost: {L: factor per mm}; region: bool (ny, nx) or None, cells allowed.
        For a pair's centreline: blocked (bool (layers, ny, nx)) in place of the net's
        own; pair_vias ([bool (ny, nx)] per direction, Grid.pair_via_ok): a layer change
        only where the two vias fit, with `straight` cells of straight path before and
        after it (the lines keep clear of each other's via); max_turn
        (in 45-degree steps) per corner, never more than 90 degrees (R4); goal_dirs: the
        directions a goal may be entered, goal_dir the one while still going straight on
        after vias (pairs change layer on no goal cell).  grow: mm more clearance than the
        grid's from other nets' copper, outside the neck region (a net whose class asks more
        than the router's).
        dear (bool (layers, ny, nx)): cells where a step costs `dear_cost` times more, so
        that a path enters them only for want of another way.
        Returns [(L, i, j), ...] from a start to a goal."""
        nL, nx, ny, p = len(self.layers), self.nx, self.ny, self.pitch
        allowed = set(range(nL)) if layers is None else set(layers)
        cost = {L: (cost or {}).get(L, 1.0) for L in range(nL)}
        blk = self.blocked(net) if blocked is None else blocked.copy()
        if pair_vias is None:
            okv = [self.via_ok(net)]
        else:
            okv = [m.copy() for m in pair_vias]
        if grow > 1e-9:
            k, neck = grow / p, self.neck_mask
            for L in range(nL):
                wide = dilate(blk[L], k)
                blk[L] = wide if neck is None else np.where(neck, blk[L], wide)
            for m in okv:
                ok = ~dilate(~m, k)
                m[...] = ok if neck is None else np.where(neck, m, ok)
        if region is not None:
            blk |= ~region[None]
            for m in okv:
                m &= region
        for L in range(nL):
            if L not in allowed:
                blk[L] = True
        free = [bytes((~blk[L]).ravel().astype(np.uint8)) for L in range(nL)]
        slow = (bytes(self.neck_mask.ravel().astype(np.uint8))
                if self.neck_mask is not None and self.neck_cost > 1.0 else None)
        slow_k = self.neck_cost
        sharpest = 2 if max_turn is None else min(2, max_turn)
        avoid = None if dear is None else [bytes(m.ravel().astype(np.uint8)) for m in dear]
        vfree = [bytes(m.ravel().astype(np.uint8)) for m in okv]
        N = nx * ny
        goal_set = {L * N + j * nx + i: c for (L, i, j), c in goals.items()}
        if not goal_set:
            raise NoRoute('no goal cell')
        gi = [k % N % nx for k in goal_set]
        gj = [k % N // nx for k in goal_set]
        gu0, gu1, gv0, gv1 = min(gi), max(gi), min(gj), max(gj)
        cmin = min(cost[L] for L in allowed)

        def h(i, j):
            du = max(gu0 - i, 0, i - gu1)
            dv = max(gv0 - j, 0, j - gv1)
            return math.hypot(du, dv) * p * cmin

        # a state is a cell and, after a pair's vias, the steps still to go straight on
        # (q = cell * M + steps); a plain search has one state per cell
        M = straight + 1 if pair_vias is not None else 1
        best, parent, heap = {}, {}, []
        for (L, i, j), c in starts.items():
            c, d_start = c if isinstance(c, tuple) else (c, -1)
            q = (L * N + j * nx + i) * M
            if c < best.get(q, math.inf):
                best[q] = c
                parent[q] = -1
                heapq.heappush(heap, (c + h(i, j), c, q, d_start))
        diag = p * math.sqrt(2)
        n = 0

        def straight_back(q, dc):
            """The last `straight` steps into state q went in direction dc on its layer (or
            began at a start, which its straight escape leads into)."""
            di, dj = DIRS[dc]
            step = dj * nx + di
            k = q // M
            for _ in range(straight):
                pq = parent.get(q, -1)
                if pq < 0:
                    return True
                pk = pq // M
                if pk != k - step or pk // N != k // N:
                    return False
                q, k = pq, pk
            return True

        def push(q2, g2, i2, j2, d):
            if g2 < best.get(q2, math.inf):
                best[q2] = g2
                parent[q2] = q
                heapq.heappush(heap, (g2 + h(i2, j2), g2, q2, d))

        while heap:
            f, g, q, dc = heapq.heappop(heap)
            if g > best.get(q, math.inf):
                continue
            k, locked = divmod(q, M)
            if k in goal_set:
                path = []
                while q != -1:
                    L, r = divmod(q // M, N)
                    path.append((L, r % nx, r // nx))
                    q = parent[q]
                return path[::-1]
            n += 1
            if n > limit:
                break
            L, r = divmod(k, N)
            j, i = divmod(r, nx)
            fl = free[L]
            for d, (di, dj) in enumerate(DIRS):
                if locked and d != dc:
                    continue
                i2, j2 = i + di, j + dj
                if not (0 <= i2 < nx and 0 <= j2 < ny):
                    continue
                r2 = j2 * nx + i2
                if not fl[r2]:
                    continue
                if di and dj and not (fl[j * nx + i2] or fl[j2 * nx + i]):
                    continue             # no squeezing diagonally between two blocked cells
                step = (diag if di and dj else p) * cost[L]
                if slow is not None and slow[r2]:
                    step *= slow_k
                if avoid is not None and avoid[L][r2]:
                    step *= dear_cost
                if dc >= 0 and d != dc:
                    turn = (d - dc) % 8
                    if min(turn, 8 - turn) > sharpest:
                        continue
                    step += turn_cost * (1 if turn in (1, 7) else 2)
                k2 = L * N + r2
                if goal_dirs is not None and k2 in goal_set and (
                        d not in goal_dirs or (locked and goal_dir is not None and d != goal_dir)):
                    continue
                push(k2 * M + max(locked - 1, 0), g + step + goal_set.get(k2, 0.0), i2, j2, d)
            if pair_vias is None:
                via_here = vfree[0][r]
            else:
                via_here = (not locked and dc >= 0 and vfree[dc][r]
                            and straight_back(q, dc))
            if via_here:
                for L2 in allowed:
                    if L2 == L or not free[L2][r]:
                        continue
                    k2 = L2 * N + r
                    if k2 in goal_set and (pair_vias is not None or
                                           (goal_dirs is not None and dc not in goal_dirs)):
                        continue
                    if pair_vias is None:
                        push(k2, g + via_cost + goal_set.get(k2, 0.0), i, j, -1)
                    else:
                        push(k2 * M + straight, g + via_cost, i, j, dc)
        raise NoRoute(f'no path found ({n} cells searched)')
