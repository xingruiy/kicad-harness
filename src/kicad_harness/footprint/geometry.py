"""Pads and pad patterns, in footprint millimetres (x right, y down, origin at the centre)."""
import math

from ..ids import uid
from ..sexpr import S, Sym

VIA_DRILL, VIA_PAD = 0.3, 0.5     # thermal vias: a standard mechanical drill at any fab


def r3(v):
    return round(v + 0.0, 4)


_SMD_RADIUS = 0.05


CORNERS = ('top_left', 'top_right', 'bottom_left', 'bottom_right')


class Pad:
    """kind: 'smd', 'via' (thermal via), 'tht' (plated hole, round unless radius is set) or
    'npth' (a non-plated round hole of diameter w: a locating peg, a mounting post; num
    '', drill defaults to w); an smd pad has 0.05 mm corners by default, radius=None makes
    it round, radius=0 square-cornered.  num is the pad number as a string; '' for a
    paste-only window or a non-plated hole.

    drill=(dw, dh) makes an oval hole: a plated slot (tht, an oval pad w x h around it) or,
    for npth, an oval hole of that size.  chamfer=(ratio, corners) cuts the named corners
    of an smd pad (corners from CORNERS; the cut is ratio x the shorter side), as land
    patterns do where two rows of a fine-pitch package meet."""

    def __init__(self, num, x, y, w, h, layers=('F.Cu', 'F.Mask', 'F.Paste'), radius=...,
                 kind='smd', drill=None, heatsink=False, chamfer=None):
        if radius is ...:
            radius = None if kind in ('tht', 'npth') else _SMD_RADIUS
        if kind == 'npth':
            if isinstance(drill, (tuple, list)):
                num, (w, h), radius = '', drill, None
            else:
                num, h, drill, radius = '', w, drill or w, None
        if isinstance(drill, list):
            drill = tuple(drill)
        if chamfer is not None:
            ratio, corners = chamfer
            corners = (corners,) if isinstance(corners, str) else tuple(corners)
            bad = [c for c in corners if c not in CORNERS]
            if kind != 'smd' or bad or not 0 < ratio <= 0.5:
                raise ValueError(f'pad {num}: chamfer {chamfer!r}: an smd pad, ratio in '
                                 f'(0, 0.5], corners from {CORNERS}')
            chamfer = (ratio, corners)
        self.num, self.x, self.y, self.w, self.h = num, x, y, w, h
        self.layers, self.radius, self.kind, self.drill = layers, radius, kind, drill
        self.heatsink, self.chamfer = heatsink, chamfer
        if kind in ('tht', 'npth'):
            self.layers = ('*.Cu', '*.Mask')

    @property
    def oval(self):
        """A slot or an oval hole: the drill is (w, h)."""
        return isinstance(self.drill, tuple)

    def _drill(self):
        if self.oval:
            return S('drill', Sym('oval'), r3(self.drill[0]), r3(self.drill[1]))
        return S('drill', self.drill)

    def outline(self):
        """The copper outline as a polygon (box corners, chamfers cut) for gap checks."""
        x0, y0, x1, y1 = self.box()
        c = self.chamfer[0] * min(self.w, self.h) if self.chamfer else 0
        cut = self.chamfer[1] if self.chamfer else ()
        pts = []
        for name, (cx, cy), (dx1, dy1), (dx2, dy2) in (
                ('top_left', (x0, y0), (0, 1), (1, 0)),
                ('top_right', (x1, y0), (-1, 0), (0, 1)),
                ('bottom_right', (x1, y1), (0, -1), (-1, 0)),
                ('bottom_left', (x0, y1), (1, 0), (0, -1))):
            if name in cut:
                pts += [(cx + dx1 * c, cy + dy1 * c), (cx + dx2 * c, cy + dy2 * c)]
            else:
                pts.append((cx, cy))
        return pts

    def __repr__(self):
        return (f'Pad({self.num!r}, {self.x}, {self.y}, {self.w}, {self.h}, kind={self.kind!r}'
                f', layers={self.layers})')

    def box(self, grow=0.0):
        return (self.x - self.w / 2 - grow, self.y - self.h / 2 - grow,
                self.x + self.w / 2 + grow, self.y + self.h / 2 + grow)

    def node(self, fp):
        if self.kind == 'via':
            n = S('pad', self.num, Sym('thru_hole'), Sym('circle'), S('at', r3(self.x), r3(self.y)),
                  S('size', self.w, self.h), S('drill', self.drill),
                  S('property', Sym('pad_prop_heatsink')), S('layers', '*.Cu'),
                  S('remove_unused_layers', False), S('zone_connect', 2))
        elif self.kind == 'npth' and self.oval:
            n = S('pad', '', Sym('np_thru_hole'), Sym('oval'), S('at', r3(self.x), r3(self.y)),
                  S('size', r3(self.w), r3(self.h)), self._drill(), S('layers', *self.layers))
        elif self.kind == 'npth':
            n = S('pad', '', Sym('np_thru_hole'), Sym('circle'), S('at', r3(self.x), r3(self.y)),
                  S('size', r3(self.w), r3(self.w)), S('drill', r3(self.drill)),
                  S('layers', *self.layers))
        elif self.kind == 'tht':
            shape = 'roundrect' if self.radius else \
                'oval' if self.oval or self.w != self.h else 'circle'
            n = S('pad', self.num, Sym('thru_hole'), Sym(shape), S('at', r3(self.x), r3(self.y)),
                  S('size', r3(self.w), r3(self.h)), self._drill(),
                  S('layers', *self.layers))
            if self.radius:
                n.append(S('roundrect_rratio', r3(min(0.25, self.radius / min(self.w, self.h)))))
            n.append(S('remove_unused_layers', False))
        elif self.radius is None:
            n = S('pad', self.num, Sym('smd'), Sym('circle'), S('at', r3(self.x), r3(self.y)),
                  S('size', r3(self.w), r3(self.h)), S('layers', *self.layers))
        else:
            shape = 'roundrect' if self.radius or self.chamfer else 'rect'
            n = S('pad', self.num, Sym('smd'), Sym(shape), S('at', r3(self.x), r3(self.y)),
                  S('size', r3(self.w), r3(self.h)))
            if self.heatsink:
                n.append(S('property', Sym('pad_prop_heatsink')))
            n.append(S('layers', *self.layers))
            if self.radius or self.chamfer:
                n.append(S('roundrect_rratio', r3(min(0.25, (self.radius or 0)
                                                       / min(self.w, self.h)))))
            if self.chamfer:
                n.append(S('chamfer_ratio', r3(self.chamfer[0])))
                n.append(S('chamfer', *[Sym(c) for c in self.chamfer[1]]))
            if self.heatsink:
                n.append(S('zone_connect', 2))
        n.append(S('uuid', uid('fp', fp, 'pad', self.num, self.x, self.y, self.layers)))
        return n


def side_pads(n0, xs, ys, w, h):
    """Pads n0, n0+1, ... at the given centres."""
    return [Pad(str(n0 + i), x, y, w, h) for i, (x, y) in enumerate(zip(xs, ys))]


def quad_pins(n, pitch, span, pl, pw):
    """Square QFN, n pins per side, KiCad numbering: left down, bottom right, right up,
    top left.  span = pad-centre to pad-centre across the package; pad pl long, pw wide."""
    c = span / 2
    row = [(-(n - 1) / 2 + i) * pitch for i in range(n)]
    return (side_pads(1, [-c] * n, row, pl, pw) +
            side_pads(n + 1, row, [c] * n, pw, pl) +
            side_pads(2 * n + 1, [c] * n, row[::-1], pl, pw) +
            side_pads(3 * n + 1, row[::-1], [-c] * n, pw, pl))


def dual_pins(n, pitch, span, pl, pw):
    """SOIC / SOT / SON style: n pins per side, 1..n down the left, n+1..2n up the right."""
    row = [(-(n - 1) / 2 + i) * pitch for i in range(n)]
    return side_pads(1, [-span / 2] * n, row, pl, pw) + side_pads(n + 1, [span / 2] * n,
                                                                    row[::-1], pl, pw)


def exposed_pad(num, w, h, vias, paste, mask=None, copper=None, via_drill=VIA_DRILL,
                via_pad=VIA_PAD):
    """EP: top copper+mask, bottom copper, thermal vias, separate paste windows.

    vias = [(x, y)] at the datasheet's positions; paste = [(x0, y0, x1, y1)] windows;
    mask = (w, h) of a solder-mask-defined opening smaller than the copper;
    copper = (w, h) of that larger copper.
    """
    pads = []
    if copper:
        pads.append(Pad(num, 0, 0, *copper, layers=('F.Cu',), radius=0, heatsink=True))
    pads.append(Pad(num, 0, 0, *(mask or (w, h)), layers=('F.Cu', 'F.Mask'), radius=0,
                    heatsink=True))
    pads.append(Pad(num, 0, 0, *(copper or (w, h)), layers=('B.Cu',), radius=0, heatsink=True))
    for x, y in vias:
        pads.append(Pad(num, x, y, via_pad, via_pad, kind='via', drill=via_drill))
    for x0, y0, x1, y1 in paste:
        pads.append(Pad('', (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0,
                        layers=('F.Paste',), radius=0.1))
    return pads


def via_grid(nx, ny, pitch_x, pitch_y=None):
    """nx x ny via positions centred on the origin."""
    pitch_y = pitch_x if pitch_y is None else pitch_y
    return [((-(nx - 1) / 2 + i) * pitch_x, (-(ny - 1) / 2 + j) * pitch_y)
            for j in range(ny) for i in range(nx)]


def mirror4(rects):
    """Rects given for x>=0, y>=0 -> all four quadrants; a rect starting on an axis
    becomes one rect across it."""
    out = []
    for x0, y0, x1, y1 in rects:
        xs = [(-x1, x1)] if x0 == 0 else [(x0, x1), (-x1, -x0)]
        ys = [(-y1, y1)] if y0 == 0 else [(y0, y1), (-y1, -y0)]
        out += [(xa, ya, xb, yb) for xa, xb in xs for ya, yb in ys]
    return out


def _seg_dist(p, q, a, b):
    """Distance between segments pq and ab (points when the ends coincide)."""
    def pt_seg(c, s0, s1):
        dx, dy = s1[0] - s0[0], s1[1] - s0[1]
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((c[0] - s0[0]) * dx + (c[1] - s0[1]) * dy) / L))
        return math.hypot(c[0] - s0[0] - t * dx, c[1] - s0[1] - t * dy)

    def cross(o, u, v):
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])
    d1, d2, d3, d4 = cross(a, b, p), cross(a, b, q), cross(p, q, a), cross(p, q, b)
    if d1 * d2 < 0 and d3 * d4 < 0:          # proper crossing
        return 0.0
    return min(pt_seg(p, a, b), pt_seg(q, a, b), pt_seg(a, p, q), pt_seg(b, p, q))


def _inside(pt, poly):
    x, y = pt
    n, hit = len(poly), False
    for i in range(n):
        (x0, y0), (x1, y1) = poly[i], poly[(i + 1) % n]
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            hit = not hit
    return hit


def _core(p):
    """(points, r): a pad as a point, segment or polygon grown by r."""
    round_ = p.kind in ('tht', 'npth') and not p.radius or p.radius is None
    if round_ and p.w != p.h:                 # an oval pad (a slot): a stadium
        r = min(p.w, p.h) / 2
        dx, dy = (p.w / 2 - r, 0) if p.w > p.h else (0, p.h / 2 - r)
        return [(p.x - dx, p.y - dy), (p.x + dx, p.y + dy)], r
    if round_:
        return [(p.x, p.y)], p.w / 2
    return p.outline(), 0.0


def pad_gap(a, b):
    """Copper-to-copper distance of two pads: round pads as circles, oval ones as
    stadiums, chamfered ones with their corners cut, the rest as boxes."""
    pa, ra = _core(a)
    pb, rb = _core(b)
    if len(pa) > 2 and _inside(pb[0], pa) or len(pb) > 2 and _inside(pa[0], pb):
        return -ra - rb
    ea = [(pa[i], pa[(i + 1) % len(pa)]) for i in range(len(pa))] if len(pa) > 1 else \
        [(pa[0], pa[0])]
    eb = [(pb[i], pb[(i + 1) % len(pb)]) for i in range(len(pb))] if len(pb) > 1 else \
        [(pb[0], pb[0])]
    d = min(_seg_dist(p, q, u, v) for p, q in ea for u, v in eb)
    return d - ra - rb


# wire gauge -> (max strand-bundle diameter mm); hole = conductor + 0.2 mm clearance
AWG_DIAMETER = {30: 0.25, 28: 0.32, 26: 0.40, 24: 0.51, 22: 0.64, 20: 0.81, 18: 1.02,
                16: 1.29, 14: 1.63, 12: 2.05, 10: 2.59}


# typical outer diameter of silicone-insulated stranded wire, mm: sets how close two wire
# pads may sit with the leads side by side (override with insulation= for your wire)
WIRE_OD = {30: 0.8, 28: 0.9, 26: 1.1, 24: 1.3, 22: 1.5, 20: 1.8, 18: 2.1, 16: 2.5,
           14: 3.1, 12: 3.6, 10: 4.4}


def awg_diameter(awg):
    try:
        return AWG_DIAMETER[awg]
    except KeyError:
        raise ValueError(f'{awg} AWG: known gauges are {sorted(AWG_DIAMETER)}') from None


def up05(v):
    """Round up to 0.05 mm."""
    return math.ceil(v * 20 - 1e-9) / 20


def wire_pad_size(awg, tinned_margin=0.3, ring=0.25):
    """(drill, pad) for soldering a stranded wire of this gauge through the board: the
    drill takes the stripped, tinned lead with margin; the annular ring is `ring` wide.
    26 AWG gives 0.7 / 1.2 mm."""
    drill = up05(awg_diameter(awg) + tinned_margin)
    return drill, round(drill + 2 * ring, 3)


def wire_smd_pad_size(awg, margin=0.3, lap=3, end=1.0, min_len=2.0):
    """(width, length) of a surface pad a wire of this gauge is lap-soldered onto, for
    boards without plated holes (aluminum) or by choice: `margin` of copper each side of
    the lead, and a length of `lap` lead diameters plus `end` mm, at least `min_len`; each
    rounded up to 0.05 mm.  The defaults give 26 AWG 1.0 x 2.2; a project sets its own in
    kicad-harness.toml (fab.wire_smd), which F3 checks against."""
    d = awg_diameter(awg)
    return up05(d + 2 * margin), up05(max(min_len, lap * d + end))
