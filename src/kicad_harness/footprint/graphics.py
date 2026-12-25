"""Footprint graphics after the KiCad library conventions (KLC): pin 1 top-left, courtyard
0.25 mm around pads and body, 0.12 mm silk kept 0.2 mm off copper, F.Fab body with a
pin-1 chamfer.  Every function returns S-expression nodes; `fp` is the footprint name
and `tag` keeps the generated UUIDs stable."""
import math

from ..ids import uid
from ..sexpr import S, Sym
from .geometry import r3

SILK_W, SILK_TO_PAD = 0.12, 0.2
CRT_MARGIN = 0.25
CRT_W, FAB_W = 0.05, 0.1


def line(a, b, layer, width, fp, tag):
    return S('fp_line', S('start', r3(a[0]), r3(a[1])), S('end', r3(b[0]), r3(b[1])),
             S('stroke', S('width', width), S('type', Sym('solid'))), S('layer', layer),
             S('uuid', uid('fp', fp, layer, tag, a, b)))


def poly(pts, layer, width, fill, fp, tag):
    return S('fp_poly', S('pts', *[S('xy', r3(x), r3(y)) for x, y in pts]),
             S('stroke', S('width', width), S('type', Sym('solid'))), S('fill', fill),
             S('layer', layer), S('uuid', uid('fp', fp, layer, tag)))


def circle(c, r, layer, width, fp, tag):
    return S('fp_circle', S('center', r3(c[0]), r3(c[1])), S('end', r3(c[0] + r), r3(c[1])),
             S('stroke', S('width', width), S('type', Sym('solid'))), S('fill', False),
             S('layer', layer), S('uuid', uid('fp', fp, layer, tag, c)))


def rect(x0, y0, x1, y1, layer, width, fp, tag):
    c = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return [line(c[i], c[(i + 1) % 4], layer, width, fp, f'{tag}{i}') for i in range(4)]


def polyline(pts, layer, width, fp, tag, closed=True):
    n = len(pts)
    return [line(pts[i], pts[(i + 1) % n], layer, width, fp, f'{tag}{i}')
            for i in range(n if closed else n - 1)]


def user_text(s, x, y, layer, size, fp):
    return S('fp_text', Sym('user'), s, S('at', r3(x), r3(y), 0), S('layer', layer),
             S('uuid', uid('fp', fp, 'text', s)),
             S('effects', S('font', S('size', size, size), S('thickness', r3(size * 0.15)))))


def text_prop(name, value, x, y, layer, size, fp, hide=False):
    eff = S('effects', S('font', S('size', size, size), S('thickness', r3(size * 0.15))))
    n = S('property', name, value, S('at', x, r3(y), 0), S('layer', layer))
    if hide:
        n.append(S('hide', True))
    n += [S('uuid', uid('fp', fp, 'prop', name)), eff]
    return n


def clip_segment(a, b, boxes, min_len=0.2):
    """Parts of the axis-aligned segment a-b outside every box, min_len or longer."""
    horiz = a[1] == b[1]
    lo, hi = sorted((a[0], b[0]) if horiz else (a[1], b[1]))
    fixed = a[1] if horiz else a[0]
    cuts = []
    for x0, y0, x1, y1 in boxes:
        f0, f1, s0, s1 = (y0, y1, x0, x1) if horiz else (x0, x1, y0, y1)
        if f0 + 1e-6 < fixed < f1 - 1e-6:
            cuts.append((s0, s1))
    pieces, cur = [], lo
    for s0, s1 in sorted(cuts):
        if s0 > cur:
            pieces.append((cur, min(s0, hi)))
        cur = max(cur, s1)
    if cur < hi:
        pieces.append((cur, hi))
    out = []
    for p0, p1 in pieces:
        if p1 - p0 >= min_len:
            out.append(((p0, fixed), (p1, fixed)) if horiz else ((fixed, p0), (fixed, p1)))
    return out


def silk_outline(fp, bw, bh, pads, rect=None, silk_w=SILK_W, silk_to_pad=SILK_TO_PAD):
    """Body outline +0.11 mm (or the half sizes in rect), cut back to keep silk_to_pad off
    copper."""
    hx, hy = rect or (bw / 2 + 0.11, bh / 2 + 0.11)
    keep = silk_to_pad + silk_w / 2
    boxes = [p.box(keep) for p in pads if any('Cu' in l for l in p.layers)]
    corners = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
    out = []
    for i in range(4):
        for a, b in clip_segment(corners[i], corners[(i + 1) % 4], boxes):
            out.append(line(a, b, 'F.SilkS', silk_w, fp, f'silk{i}'))
    return out


def pin1_arrow(fp, pad, silk_w=SILK_W):
    """Filled triangle beyond pin 1's outer end, pointing at it (KiCad style)."""
    x0 = pad.x - pad.w / 2 - 0.27 if pad.w >= pad.h else pad.x
    if pad.w >= pad.h:
        tip = (x0, pad.y)
        pts = [tip, (x0 - 0.33, pad.y - 0.24), (x0 - 0.33, pad.y + 0.24)]
    else:
        y0 = pad.y - pad.h / 2 - 0.27
        pts = [(pad.x, y0), (pad.x - 0.24, y0 - 0.33), (pad.x + 0.24, y0 - 0.33)]
    return poly(pts, 'F.SilkS', silk_w, True, fp, 'pin1')


def fab_body(fp, bw, bh, chamfer=True):
    """F.Fab body outline, with a pin-1 chamfer at the top-left corner."""
    hx, hy = bw / 2, bh / 2
    c = min(1.0, 0.25 * min(bw, bh)) if chamfer else 0
    pts = [(-hx + c, -hy), (hx, -hy), (hx, hy), (-hx, hy), (-hx, -hy + c)]
    return [line(pts[i], pts[(i + 1) % len(pts)], 'F.Fab', FAB_W, fp, f'fab{i}')
            for i in range(len(pts))]


def courtyard(fp, bw, bh, pads, margin=CRT_MARGIN):
    """(half height, lines): a rectangle `margin` around the body and every pad, on a
    0.01 mm grid."""
    xs = [bw / 2] + [max(abs(b[0]), abs(b[2])) for b in (p.box() for p in pads)]
    ys = [bh / 2] + [max(abs(b[1]), abs(b[3])) for b in (p.box() for p in pads)]
    hx = math.ceil((max(xs) + margin) * 100 - 1e-6) / 100
    hy = math.ceil((max(ys) + margin) * 100 - 1e-6) / 100
    c = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
    return hy, [line(c[i], c[(i + 1) % 4], 'F.CrtYd', CRT_W, fp, f'crt{i}') for i in range(4)]
