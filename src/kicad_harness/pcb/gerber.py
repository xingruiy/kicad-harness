"""Gerber (RS-274X / X2) and Excellon files read back into shapes, and pictures of them: the
board as the house makes it (mask, finish, silkscreen, holes) or chosen layers.

    from kicad_harness.pcb import gerber
    layers = gerber.load('fab/gerbers')         # {KiCad layer name: Layer}; a .zip works too
    gerber.plot(layers, 'top.png', side='top')
    gerber.plot(layers, 'cu.png', layers=['F.Cu', 'Edge.Cuts'])

Reads what KiCad and most CAD tools write: apertures C / R / O / P and macros (primitives 1,
4, 5, 7, 20, 21, 22 with expressions), regions, linear and circular interpolation, dark and
clear polarity; Excellon hits, G85 slots and routed slots.  Not step-and-repeat, block
apertures or the LM / LR / LS transforms (a ValueError says so).  Shapes are in mm, y up,
in the files' own coordinates."""
import math
import os
import re
import zipfile
from dataclasses import dataclass, field

from PIL import Image, ImageChops, ImageDraw
from shapely import affinity
from shapely.geometry import GeometryCollection, LineString, Point, Polygon, box
from shapely.ops import linemerge, unary_union

from .outline import joined

QS = 16                     # quarter-circle segments of round shapes
EMPTY = GeometryCollection()


@dataclass
class Layer:
    name: str               # KiCad layer (F.Cu, In1.Cu, Edge.Cuts, Drill.PTH, ...) or file name
    path: str
    geom: object            # shapely shape of everything drawn, mm
    paths: list = field(default_factory=list)       # stroke centre lines [[(x, y)]] (outlines)
    hits: list = field(default_factory=list)        # drill files: [(x, y, d)], slots by centre
    function: str = ''      # the X2 file function, when the file has one


# ------------------------------------------------------------------ numbers and shapes
class Format:
    """Coordinate format from %FS (Gerber) or the METRIC / INCH line (Excellon)."""

    def __init__(self, zeros='L', ints=3, decs=6):
        self.zeros, self.ints, self.decs = zeros, ints, decs

    def num(self, s):
        if '.' in s:
            return float(s)
        if self.zeros == 'T':                   # trailing zeros left out: pad them back
            sign = s[0] if s[0] in '+-' else ''
            return float(sign + s.lstrip('+-').ljust(self.ints + self.decs, '0')) / \
                10 ** self.decs
        return int(s) / 10 ** self.decs


EXPR = re.compile(r'^[0-9.eE+\-*/() ]*$')


def evaluate(expr, var):
    """An aperture macro expression ($1, + - x /, brackets) with the given variables."""
    s = re.sub(r'\$(\d+)', lambda m: f'({var.get(int(m.group(1)), 0.0)!r})',
               expr.replace('x', '*').replace('X', '*'))
    if not EXPR.match(s):
        raise ValueError(f'bad aperture macro expression {expr!r}')
    return float(eval(s, {'__builtins__': {}}, {})) if s.strip() else 0.0


def regular(x, y, d, n, rot=0.0):
    return Polygon([(x + d / 2 * math.cos(math.radians(rot + 360 * k / n)),
                     y + d / 2 * math.sin(math.radians(rot + 360 * k / n))) for k in range(n)])


def obround(w, h):
    if abs(w - h) < 1e-9:
        return Point(0, 0).buffer(w / 2, QS)
    a = abs(w - h) / 2
    ends = [(-a, 0), (a, 0)] if w > h else [(0, -a), (0, a)]
    return LineString(ends).buffer(min(w, h) / 2, QS)


def standard(kind, a):
    """A standard aperture (C, R, O, P) centred on 0, 0, with its hole cut out."""
    if kind == 'C':
        g, hole = Point(0, 0).buffer(a[0] / 2, QS), a[1:2]
    elif kind == 'R':
        g, hole = box(-a[0] / 2, -a[1] / 2, a[0] / 2, a[1] / 2), a[2:3]
    elif kind == 'O':
        g, hole = obround(a[0], a[1]), a[2:3]
    elif kind == 'P':
        g, hole = regular(0, 0, a[0], int(a[1]), a[2] if len(a) > 2 else 0), a[3:4]
    else:
        raise ValueError(f'unknown aperture {kind}')
    return g.difference(Point(0, 0).buffer(hole[0] / 2, QS)) if hole and hole[0] > 0 else g


def primitive(code, a):
    """(exposure, shape) of one aperture macro primitive."""
    rot = 0.0
    if code == 1:                                   # circle: exp, d, x, y[, rot]
        exp, g = a[0], Point(a[2], a[3]).buffer(a[1] / 2, QS)
        rot = a[4] if len(a) > 4 else 0
    elif code in (2, 20):                           # vector line: exp, w, x1, y1, x2, y2, rot
        exp, rot = a[0], a[6]
        line = LineString([(a[2], a[3]), (a[4], a[5])])
        g = line.buffer(a[1] / 2, cap_style='flat') if line.length else EMPTY
    elif code == 21:                                # centre line: exp, w, h, x, y, rot
        exp, rot = a[0], a[5]
        g = box(a[3] - a[1] / 2, a[4] - a[2] / 2, a[3] + a[1] / 2, a[4] + a[2] / 2)
    elif code == 22:                                # lower-left line: exp, w, h, x, y, rot
        exp, rot = a[0], a[5]
        g = box(a[3], a[4], a[3] + a[1], a[4] + a[2])
    elif code == 4:                                 # outline: exp, n, x0, y0 ... xn, yn, rot
        exp, n = a[0], int(a[1])
        pts = list(zip(a[2:4 + 2 * n:2], a[3:4 + 2 * n:2]))
        rot = a[4 + 2 * n] if len(a) > 4 + 2 * n else 0
        g = Polygon(pts).buffer(0)
    elif code == 5:                                 # polygon: exp, n, x, y, d, rot
        exp, rot = a[0], a[5] if len(a) > 5 else 0
        g = regular(a[2], a[3], a[4], int(a[1]))
    elif code == 7:                                 # thermal: x, y, outer, inner, gap, rot
        x, y, od, idi, gap = a[:5]
        exp, rot = 1, a[5] if len(a) > 5 else 0
        ring = Point(x, y).buffer(od / 2, QS).difference(Point(x, y).buffer(idi / 2, QS))
        g = ring.difference(box(x - od, y - gap / 2, x + od, y + gap / 2)).difference(
            box(x - gap / 2, y - od, x + gap / 2, y + od))
    else:
        raise ValueError(f'aperture macro primitive {code} is not supported')
    return exp, affinity.rotate(g, rot, origin=(0, 0)) if rot else g


def macro(blocks, params):
    """The shape of an aperture macro (its body blocks) with the given parameters."""
    var = {i + 1: v for i, v in enumerate(params)}
    g = EMPTY
    for b in blocks:
        b = b.strip()
        if not b or re.match(r'^0(\s|$)', b):          # comment
            continue
        m = re.match(r'^\$(\d+)\s*=(.*)$', b)
        if m:
            var[int(m.group(1))] = evaluate(m.group(2), var)
            continue
        code, *rest = b.split(',')
        exp, s = primitive(int(code), [evaluate(x, var) for x in rest])
        g = g.union(s) if exp == 1 else g.difference(s) if exp == 0 else \
            g.symmetric_difference(s)
    return g


def arc_points(p0, p1, c, cw):
    """Points after p0 up to p1 along the arc around c (a full circle when p0 == p1)."""
    r = math.dist(p0, c)
    a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
    a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
    sweep = -((a0 - a1) % (2 * math.pi)) if cw else (a1 - a0) % (2 * math.pi)
    if abs(sweep) < 1e-9:
        sweep = -2 * math.pi if cw else 2 * math.pi
    n = max(2, math.ceil(abs(sweep) / (2 * math.pi) * 72))
    return [(c[0] + r * math.cos(a0 + sweep * k / n), c[1] + r * math.sin(a0 + sweep * k / n))
            for k in range(1, n)] + [p1]


def single_quadrant_centre(p0, p1, i, j, cw):
    """G74: I, J carry no sign; the centre is the one giving a <= 90 degree arc."""
    best = None
    for c in ((p0[0] + sx * abs(i), p0[1] + sy * abs(j)) for sx in (1, -1) for sy in (1, -1)):
        a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
        a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
        sweep = (a0 - a1) % (2 * math.pi) if cw else (a1 - a0) % (2 * math.pi)
        err = abs(math.dist(p0, c) - math.dist(p1, c))
        if sweep <= math.pi / 2 + 1e-6 and (best is None or err < best[0]):
            best = (err, c)
    return best[1] if best else (p0[0] + i, p0[1] + j)


def solid(pts):
    """A region contour as a valid polygon (KiCad's fractured outlines included)."""
    if len(pts) < 3:
        return EMPTY
    p = Polygon(pts)
    return p if p.is_valid else p.buffer(0)


def stroke(ap, path):
    shape, d = ap
    if d is not None:                               # round aperture
        if d <= 0:
            return EMPTY
        if len(set(path)) == 1:
            return Point(path[0]).buffer(d / 2, QS)
        return LineString(path).buffer(d / 2, QS)
    return unary_union([unary_union([affinity.translate(shape, *a),
                                     affinity.translate(shape, *b)]).convex_hull
                        for a, b in zip(path, path[1:])])


def fold(objs):
    """Dark and clear objects, in order, as one shape."""
    geom, batch, dark = EMPTY, [], True
    for d, g in objs + [(None, None)]:
        if d != dark and batch:
            u = unary_union(batch)
            geom = geom.union(u) if dark else geom.difference(u)
            batch = []
        dark = d
        if g is not None and not g.is_empty:
            batch.append(g)
    return geom


# ------------------------------------------------------------------ Gerber
TOKEN = re.compile(r'%([^%]*)%|([^%*]+)\*')
WORD = re.compile(r'^(?:G0*(\d+))?((?:[XYIJ][+-]?[\d.]+)*)(?:D0*(\d+))?$')
COORD = re.compile(r'([XYIJ])([+-]?[\d.]+)')


def read_gerber(text, name='', path=''):
    """One Gerber file as a Layer (geometry in mm)."""
    fmt, scale, function = Format(), 1.0, ''
    apertures, macros = {}, {}
    x = y = 0.0
    mode, single, dark, ap, last_d = 1, False, True, None, 1
    region, contour = None, []
    objs, paths = [], []

    def close():
        if len(contour) > 2:
            region.append(solid(contour))
        contour.clear()

    for m in TOKEN.finditer(text):
        ext, word = m.groups()
        if ext is not None:
            ext = re.sub(r'[\r\n]', '', ext)       # line breaks mean nothing, even mid-block
            blocks = [b.strip() for b in ext.split('*') if b.strip()]
            if blocks and blocks[0].startswith('AM'):
                macros[blocks[0][2:]] = blocks[1:]
                continue
            for b in blocks:
                if b.startswith('FS'):
                    f = re.match(r'FS([LT])([AI])X(\d)(\d)Y(\d)(\d)', b)
                    if not f or f.group(2) != 'A':
                        raise ValueError(f'{name}: coordinate format {b} is not supported')
                    fmt = Format(f.group(1), int(f.group(3)), int(f.group(4)))
                elif b.startswith('MO'):
                    scale = 25.4 if b[2:4] == 'IN' else 1.0
                elif b.startswith('AD'):
                    a = re.match(r'ADD(\d+)([^,]+)(?:,(.*))?$', b)
                    kind, params = a.group(2), [float(v) for v in
                                                (a.group(3) or '').split('X') if v]
                    if kind in ('C', 'R', 'O', 'P'):
                        apertures[int(a.group(1))] = (standard(kind, params),
                                                      params[0] if kind == 'C' else None)
                    elif kind in macros:
                        apertures[int(a.group(1))] = (macro(macros[kind], params), None)
                    else:
                        raise ValueError(f'{name}: aperture macro {kind} is not defined')
                elif b.startswith('LP'):
                    dark = b[2] == 'D'
                elif b.startswith('TF.FileFunction,'):
                    function = b.split(',', 1)[1]
                elif b.startswith(('SR', 'LM', 'LR', 'LS', 'AB', 'IP')) and b not in (
                        'SR', 'SRX1Y1I0J0', 'LMN', 'LR0', 'LS1', 'IPPOS'):
                    raise ValueError(f'{name}: %{b}% is not supported')
            continue
        word = word.strip()
        if word.startswith('G04'):
            f = re.search(r'TF\.FileFunction,(.*)$', word)
            function = f.group(1) if f else function
            continue
        if word in ('M02', 'M00', 'M01'):
            break
        w = WORD.match(word)
        if not w:
            raise ValueError(f'{name}: cannot read {word!r}')
        g, coords, d = w.groups()
        if g:
            g = int(g)
            if g in (1, 2, 3):
                mode = g
            elif g in (74, 75):
                single = g == 74
            elif g == 36:
                region = []
            elif g == 37:
                close()
                objs += [(dark, r) for r in region]
                region = None
            elif g in (70, 71):
                scale = 25.4 if g == 70 else 1.0
        if d is not None and int(d) >= 10:
            ap = apertures[int(d)]
            continue
        if not coords and d is None:
            continue
        d = int(d) if d is not None else last_d
        last_d = d
        v = dict(COORD.findall(coords))
        nx = fmt.num(v['X']) if 'X' in v else x
        ny = fmt.num(v['Y']) if 'Y' in v else y
        if d == 1:
            if mode == 1:
                pts = [(nx, ny)]
            else:
                i, j = fmt.num(v.get('I', '0')), fmt.num(v.get('J', '0'))
                c = single_quadrant_centre((x, y), (nx, ny), i, j, mode == 2) if single \
                    else (x + i, y + j)
                pts = arc_points((x, y), (nx, ny), c, mode == 2)
            if region is not None:
                if not contour:
                    contour.append((x, y))
                contour.extend(pts)
            else:
                paths.append([(x, y)] + pts)
                objs.append((dark, stroke(ap, paths[-1])))
        elif d == 2:
            if region is not None:
                close()
        elif d == 3:
            objs.append((dark, affinity.translate(ap[0], nx, ny)))
        x, y = nx, ny
    geom = fold(objs)
    if scale != 1:
        geom = affinity.scale(geom, scale, scale, origin=(0, 0))
        paths = [[(px * scale, py * scale) for px, py in p] for p in paths]
    return Layer(name, path, geom, paths, function=function)


# ------------------------------------------------------------------ Excellon
def read_drill(text, name='', path=''):
    """One Excellon drill file as a Layer: hits [(x, y, d)] and the holes' shape."""
    fmt, scale, function = Format('L', 3, 3), 1.0, ''
    tools, tool = {}, None
    x = y = 0.0
    route, down = False, False
    hits, shapes = [], []

    def at(s):
        nonlocal x, y
        m = re.match(r'^(?:X([+-]?[\d.]+))?(?:Y([+-]?[\d.]+))?$', s)
        if not m:
            raise ValueError(f'{name}: cannot read {s!r}')
        x = fmt.num(m.group(1)) * scale if m.group(1) else x
        y = fmt.num(m.group(2)) * scale if m.group(2) else y
        return x, y

    def slot(a, b):
        d = tools.get(tool, 0)
        if d > 0:
            shapes.append(LineString([a, b]).buffer(d / 2, QS) if a != b else
                          Point(a).buffer(d / 2, QS))
            hits.append(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, d))

    for raw in text.splitlines():
        if raw.startswith(';'):
            f = re.search(r'TF\.FileFunction,(.*)$', raw)
            function = f.group(1).strip() if f else function
            continue
        line = raw.strip()
        if not line:
            continue
        if line.startswith(('METRIC', 'INCH', 'M71', 'M72')):
            inch = line.startswith(('INCH', 'M72'))
            scale = 25.4 if inch else 1.0
            zeros = 'T' if ',LZ' in line else 'L'     # LZ: leading kept, trailing left out
            fmt = Format(zeros, 2 if inch else 3, 4 if inch else 3)
            continue
        t = re.match(r'^T(\d+)(?:F[\d.]+|S[\d.]+)*C([\d.]+)', line)
        if t:
            tools[int(t.group(1))] = float(t.group(2)) * scale
            continue
        t = re.match(r'^T(\d+)$', line)
        if t:
            tool = int(t.group(1))
            continue
        if line == 'M15':
            down = True
        elif line in ('M16', 'M17'):
            down = False
        elif line == 'G05':
            route = False
        elif line.startswith('G00'):
            route = True
            at(line[3:])
        elif line.startswith('G01'):
            start = (x, y)
            end = at(line[3:])
            if down:
                slot(start, end)
        elif 'G85' in line:
            a, b = line.split('G85')
            slot(at(a), at(b))
        elif line[0] in 'XY':
            start = (x, y)
            end = at(line)
            if route and down:
                slot(start, end)
            elif not route:
                slot(end, end)
    return Layer(name, path, unary_union(shapes) if shapes else EMPTY, hits=hits,
                 function=function)


# ------------------------------------------------------------------ files
PROTEL = {'.gtl': 'F.Cu', '.gbl': 'B.Cu', '.gts': 'F.Mask', '.gbs': 'B.Mask',
          '.gto': 'F.Silkscreen', '.gbo': 'B.Silkscreen', '.gtp': 'F.Paste', '.gbp': 'B.Paste',
          '.gm1': 'Edge.Cuts', '.gko': 'Edge.Cuts', '.gml': 'Edge.Cuts', '.gm': 'Edge.Cuts'}
SIDES = {'Top': 'F', 'Bot': 'B'}
FUNCTIONS = {'Soldermask': 'Mask', 'Legend': 'Silkscreen', 'Paste': 'Paste'}
DRILL_EXT = ('.drl', '.xln', '.exc', '.drd', '.txt')


def layer_name(fname, function):
    """The KiCad layer a file holds: from its X2 file function, KiCad's file name, or the
    Protel extension; None when it is none of the fabrication layers."""
    parts = function.split(',')
    if parts[0] == 'Copper' and len(parts) > 2:
        n = int(parts[1].lstrip('L'))
        return {'Top': 'F.Cu', 'Bot': 'B.Cu'}.get(parts[2], f'In{n - 1}.Cu')
    if parts[0] in FUNCTIONS and len(parts) > 1 and parts[1] in SIDES:
        return f'{SIDES[parts[1]]}.{FUNCTIONS[parts[0]]}'
    if parts[0] == 'Profile':
        return 'Edge.Cuts'
    if parts[0] in ('Plated', 'NonPlated', 'MixedPlating'):
        return {'Plated': 'Drill.PTH', 'NonPlated': 'Drill.NPTH'}.get(parts[0], 'Drill')
    if function:
        return None
    stem, ext = os.path.splitext(fname)
    m = re.search(r'-((?:F|B|In\d+)_(?:Cu|Mask|Silkscreen|Paste)|Edge_Cuts)$', stem)
    if m:
        return m.group(1).replace('_', '.', 1)
    if ext.lower() in DRILL_EXT:
        return 'Drill.NPTH' if 'npth' in stem.lower() else 'Drill.PTH'
    m = re.match(r'^\.g(\d+)$', ext.lower())
    return f'In{m.group(1)}.Cu' if m else PROTEL.get(ext.lower())


def sources(src):
    """[(name, path, text)] of the files in a folder, a .zip or one file."""
    if isinstance(src, (list, tuple)):
        return [s for p in src for s in sources(p)]
    if os.path.isdir(src):
        return [s for f in sorted(os.listdir(src)) if os.path.isfile(os.path.join(src, f))
                for s in sources(os.path.join(src, f))]
    if src.lower().endswith('.zip'):
        with zipfile.ZipFile(src) as z:
            return [(os.path.basename(n), f'{src}:{n}', z.read(n).decode('utf-8', 'replace'))
                    for n in sorted(z.namelist()) if not n.endswith('/')]
    with open(src, encoding='utf-8', errors='replace') as f:
        return [(os.path.basename(src), src, f.read())]


def load(src, only=None):
    """{layer name: Layer} of the Gerber and drill files in a folder, .zip, file or list of
    them; other files are skipped.  only: the layer names to read."""
    out = {}
    for fname, path, text in sources(src):
        drill = text.lstrip().startswith(('M48', ';')) and 'M48' in text[:2000]
        if not drill and '%FS' not in text[:5000]:
            continue
        head = re.search(r'TF\.FileFunction,([^*\n]*)', text[:5000])
        name = layer_name(fname, head.group(1).strip() if head else '') or fname
        if only is not None and name not in only:
            continue
        if name in out:
            raise ValueError(f'{path} and {out[name].path} both hold {name}')
        out[name] = (read_drill if drill else read_gerber)(text, name, path)
    return out


def outline(layer):
    """The board shape from an outline layer's strokes (even-odd: cut-outs are holes), or
    None when the strokes form no closed outline.  They may have the gaps that joined() closes."""
    lines = [LineString(p) for p in joined(p for p in layer.paths if len(p) > 1)]
    if not lines:
        return None
    noded = unary_union(lines)
    merged = linemerge(list(getattr(noded, 'geoms', [noded])))
    rings = [Polygon(g.coords) for g in getattr(merged, 'geoms', [merged])
             if g.is_ring and len(g.coords) > 3]
    if not rings:
        return None
    board = EMPTY
    for r in sorted(rings, key=lambda r: -r.area):
        board = board.symmetric_difference(r.buffer(0))
    return board


def holes(layers):
    return unary_union([l.geom for n, l in layers.items() if n.startswith('Drill')])


# ------------------------------------------------------------------ pictures
AS_MADE = dict(bg=(255, 255, 255), laminate=(196, 178, 120), mask=(26, 92, 50),
               mask_cu=(56, 138, 72), finish=(214, 176, 92), silk=(246, 246, 246))
COLORS = {'F.Cu': (200, 52, 52), 'B.Cu': (77, 127, 196), 'F.Mask': (216, 100, 255),
          'B.Mask': (2, 255, 238), 'F.Silkscreen': (242, 237, 161),
          'B.Silkscreen': (232, 178, 167), 'F.Paste': (180, 160, 154), 'B.Paste': (0, 194, 194),
          'Edge.Cuts': (230, 200, 0)}
INNER = [(127, 200, 127), (206, 125, 44), (79, 203, 203), (219, 98, 139)]
OVERLAY_BG = (16, 20, 24)


def polygons(g):
    if g.is_empty:
        return []
    if g.geom_type == 'Polygon':
        return [g]
    return [p for s in getattr(g, 'geoms', []) for p in polygons(s)]


class Canvas:
    """mm to pixels for one picture: bounds (x0, y0, x1, y1), y up, optionally mirrored."""

    def __init__(self, bounds, width, mirror=False):
        x0, y0, x1, y1 = bounds
        m = 0.02 * max(x1 - x0, y1 - y0) + 1.0
        self.x0, self.y0, self.x1, self.y1 = x0 - m, y0 - m, x1 + m, y1 + m
        self.s = width / (self.x1 - self.x0)
        self.size = (width, max(1, round((self.y1 - self.y0) * self.s)))
        self.mirror = mirror

    def px(self, pt):
        u = (self.x1 - pt[0]) if self.mirror else (pt[0] - self.x0)
        return u * self.s, (self.y1 - pt[1]) * self.s

    def mask(self, geom):
        """An 'L' image, 255 inside geom."""
        im = Image.new('L', self.size, 0)
        d = ImageDraw.Draw(im)
        for p in sorted(polygons(geom), key=lambda p: -p.area):   # islands after their holes
            d.polygon([self.px(c) for c in p.exterior.coords], fill=255)
            for r in p.interiors:
                d.polygon([self.px(c) for c in r.coords], fill=0)
        return im


def and_(a, b):
    return ImageChops.multiply(a, b)


def bounds(layers, board):
    if board is not None and not board.is_empty:
        return board.bounds
    shapes = [l.geom for l in layers.values() if not l.geom.is_empty]
    if not shapes:
        raise ValueError('nothing to plot: no Gerber or drill files found')
    return unary_union([s.envelope for s in shapes]).bounds


def plot(src, png=None, layers=None, side='top', mirror=False, width=2200):
    """A picture of Gerber / drill files (folder, .zip, file or load() result).  Without
    layers: the board as made, seen from `side` (bottom: mirrored, as when you turn the
    board over): laminate, mask, the finish on exposed copper, silkscreen, holes.  With
    layers: those layers in KiCad's colours, in the given order, holes cut.  Returns a PIL
    image (saved to png if given)."""
    L = src if isinstance(src, dict) else load(src)
    edge = L.get('Edge.Cuts')
    board = outline(edge) if edge else None
    holes_ = holes(L)
    if layers:
        missing = [n for n in layers if n not in L]
        if missing:
            raise ValueError(f'no file for {", ".join(missing)} (found: {", ".join(sorted(L))})')
        c = Canvas(bounds(L, board), width, mirror)
        im = Image.new('RGB', c.size, OVERLAY_BG)
        for k, n in enumerate(layers):
            color = COLORS.get(n) or INNER[k % len(INNER)]
            m = c.mask(L[n].geom).point(lambda v: v * 3 // 4)
            im.paste(color, (0, 0), m)
        im.paste(OVERLAY_BG, (0, 0), c.mask(holes_))
    else:
        s = 'F' if side == 'top' else 'B'
        c = Canvas(bounds(L, board), width, (side == 'bottom') != mirror)
        if board is None:
            board = unary_union([l.geom for l in L.values()]).envelope
        A = AS_MADE
        brd = c.mask(board)
        cu = c.mask(L[f'{s}.Cu'].geom) if f'{s}.Cu' in L else None
        im = Image.new('RGB', c.size, A['bg'])
        im.paste(A['mask'], (0, 0), brd)
        if cu is not None:
            im.paste(A['mask_cu'], (0, 0), and_(cu, brd))
        if f'{s}.Mask' in L:
            opening = and_(c.mask(L[f'{s}.Mask'].geom), brd)
            im.paste(A['laminate'], (0, 0), opening)
            if cu is not None:
                im.paste(A['finish'], (0, 0), and_(opening, cu))
        elif cu is not None:
            im.paste(A['finish'], (0, 0), and_(cu, brd))
        if f'{s}.Silkscreen' in L:
            im.paste(A['silk'], (0, 0), and_(c.mask(L[f'{s}.Silkscreen'].geom), brd))
        im.paste(A['bg'], (0, 0), c.mask(holes_))
    if png:
        os.makedirs(os.path.dirname(os.path.abspath(png)), exist_ok=True)
        im.save(png)
    return im
