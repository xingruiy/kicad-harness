"""Side-by-side images: a datasheet's land pattern next to a library footprint of the same
part, one row per datasheet figure.

- Board layout row: the datasheet's land pattern (left) and the footprint's copper (right):
  pads filled blue, mask openings green dashed (the board's mask expansion, 0 unless a
  board is given, so they sit on the pad edge unless a pad sets its own), thermal vias
  with their drill white.
- Stencil row: the datasheet's solder paste example and the F.Paste windows in red over
  the copper outline.
The footprint is drawn from the library .kicad_mod with pad numbers, a 0.5 mm grid (1 mm
for large parts), the courtyard grey and the F.Fab body dashed, turned to face the same
way as the datasheet figure.  Under it are the numbers to check against the figure: pad
sizes, centre spans and pitches, the EP, vias and paste coverage.  With a board, the
header also says which parts use the footprint and whether their copies still match.
"""
import math
import os
import re
import tempfile
from collections import defaultdict

import matplotlib

from ...compare.footprint import rows_of

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Polygon  # noqa: E402
from PIL import Image  # noqa: E402

from ...compare.imaging import fit, panel, row, stack  # noqa: E402
from ...compare.pdf import figure  # noqa: E402
from .driver import kicad  # noqa: E402

DPI = 200
HEIGHT = 760            # px, every panel
CU, CU_EDGE, MASK, PASTE, PASTE_EDGE = '#cfe0f5', '#2f6db5', '#2a9d3a', '#f5c6c6', '#c83434'


class _Kicad:
    """The API of the backend at work, looked up on each use."""

    def __getattr__(self, name):
        return getattr(kicad(), name)


P = _Kicad()


# ------------------------------------------------------------------ our side
def polys(ps):
    return [[(P.ToMM(o.CPoint(k).x), P.ToMM(o.CPoint(k).y)) for k in range(o.PointCount())]
            for o in (ps.COutline(i) for i in range(ps.OutlineCount()))]


def pad_shape(pad, layer, grow=0):
    ps = P.SHAPE_POLY_SET()
    pad.TransformShapeToPolygon(ps, layer, int(grow), P.FromMM(0.002), P.ERROR_INSIDE)
    return polys(ps)


def paste_grow(fp, pad):
    """Paste margin of a pad (pad setting, else footprint), internal units; ratio taken on
    the short side."""
    m = pad.GetLocalSolderPasteMargin()
    m = fp.GetLocalSolderPasteMargin() if m is None else m
    r = pad.GetLocalSolderPasteMarginRatio()
    r = fp.GetLocalSolderPasteMarginRatio() if r is None else r
    s = pad.GetSize(P.F_Cu)
    return (m or 0) + (r or 0) * min(s.x, s.y)


def mask_grow(fp, pad, board_exp):
    m = pad.GetLocalSolderMaskMargin()
    m = fp.GetLocalSolderMaskMargin() if m is None else m
    return board_exp if m is None else m


def bbox(pts):
    xs, ys = zip(*pts)
    return min(xs), min(ys), max(xs), max(ys)


def arc_pad(pad, layer):
    """0 / 90 when a round or oval pad stands square to the footprint axes, else None.
    The corners of such a pad's polygon fall inside its arcs (a 0.4 mm ball pad's
    polygon is 0.397 across): pad_extent() measures it by its size instead."""
    if pad.GetShape(layer) not in (P.PAD_SHAPE_CIRCLE, P.PAD_SHAPE_OVAL):
        return None
    turn = pad.GetOrientationDegrees() % 180
    for a in (0, 90, 180):
        if abs(turn - a) < 1e-6:
            return a % 180
    return None


def pad_extent(pad, layer, grow=0):
    """(w, h) mm of a pad on a layer, grown by `grow` (internal units, as pad_shape) a
    side, in footprint axes."""
    turn = arc_pad(pad, layer)
    if turn is not None:
        s = pad.GetSize(layer)
        w, h = P.ToMM(int(s.x + 2 * grow)), P.ToMM(int(s.y + 2 * grow))
        return (h, w) if turn == 90 else (w, h)
    x0, y0, x1, y1 = bbox([p for s in pad_shape(pad, layer, grow) for p in s])
    return x1 - x0, y1 - y0


def view(turn):
    """Footprint mm (y down) -> view mm (y up), turned turn deg CCW."""
    a = math.radians(turn)
    ca, sa = math.cos(a), math.sin(a)
    return lambda x, y: (x * ca + y * sa, x * sa - y * ca)


def draw(fp, mode, turn, board_exp):
    """Render the footprint, copper ('board') or paste ('stencil'), to a PIL image HEIGHT
    px high."""
    tf = view(turn)
    fig = plt.figure(dpi=DPI)
    ax = fig.add_axes([0, 0, 1, 1])

    def poly(pts, **kw):
        ax.add_patch(Polygon([tf(x, y) for x, y in pts], closed=True, **kw))

    pts_all = []
    for layer in (P.F_CrtYd,):
        for pts in polys(fp.GetCourtyard(layer)):
            poly(pts, fill=False, ec='#999999', lw=0.6, zorder=2)
            pts_all += pts
    for item in fp.GraphicalItems():
        if not isinstance(item, P.PCB_SHAPE) or item.GetLayer() != P.F_Fab:
            continue
        if item.GetShape() == P.SHAPE_T_SEGMENT:
            ends = [item.GetStart(), item.GetEnd()]
        elif item.GetShape() == P.SHAPE_T_RECTANGLE:
            ends = list(item.GetRectCorners()) + [item.GetRectCorners()[0]]
        elif item.GetShape() == P.SHAPE_T_POLY:
            ends = list(item.GetCorners()) + [item.GetCorners()[0]]
        else:
            continue
        xs, ys = zip(*(tf(P.ToMM(q.x), P.ToMM(q.y)) for q in ends))
        ax.plot(xs, ys, color='#888888', lw=0.6, ls=(0, (4, 3)), zorder=2)
    labelled = set()
    for pad in fp.Pads():
        on_cu = pad.IsOnLayer(P.F_Cu)
        if on_cu:
            for pts in pad_shape(pad, P.F_Cu):
                pts_all += pts
                if mode == 'board':
                    poly(pts, fc=CU, ec=CU_EDGE, lw=0.8, zorder=3)
                else:
                    poly(pts, fill=False, ec='#9aa7b8', lw=0.6, zorder=3)
        if mode == 'board' and pad.IsOnLayer(P.F_Mask):
            for pts in pad_shape(pad, P.F_Mask, mask_grow(fp, pad, board_exp)):
                poly(pts, fill=False, ec=MASK, lw=1.0, ls=(0, (3, 2)), zorder=4)
        if mode == 'stencil' and pad.IsOnLayer(P.F_Paste):
            for pts in pad_shape(pad, P.F_Paste, paste_grow(fp, pad)):
                pts_all += pts
                poly(pts, fc=PASTE, ec=PASTE_EDGE, lw=0.8, zorder=4)
        if pad.HasHole():
            c = pad.GetPosition()
            d = pad.GetDrillSize()
            if d.x != d.y:              # a slot or an oval hole: draw it as it is
                poly(hole_outline(P.ToMM(c.x), P.ToMM(c.y), P.ToMM(d.x), P.ToMM(d.y),
                                  pad.GetOrientationDegrees()),
                     fc='white', ec='#555555', lw=0.4, zorder=5)
            else:
                hx, hy = tf(P.ToMM(c.x), P.ToMM(c.y))
                ax.add_patch(plt.Circle((hx, hy), P.ToMM(d.x) / 2,
                                        fc='white', ec='#555555', lw=0.4, zorder=5))
        num = pad.GetNumber()
        if num and on_cu and num not in labelled and not is_via(pad):
            labelled.add(num)
            c = pad.GetPosition()
            x, y = tf(P.ToMM(c.x), P.ToMM(c.y))
            ax.text(x, y, num, ha='center', va='center', fontsize=6, zorder=7,
                    color='#1d3d66', weight='bold')
    x0, y0, x1, y1 = bbox([tf(x, y) for x, y in pts_all])
    big = max(x1 - x0, y1 - y0) > 12
    margin = 0.6 if not big else 1.5
    lim = (x0 - margin, x1 + margin, y0 - margin, y1 + margin)
    step = 1.0 if big else 0.5
    for k in range(math.floor(lim[0] / step), math.ceil(lim[1] / step) + 1):
        ax.axvline(k * step, color='#e6e6e6' if k % 2 else '#d2d2d2', lw=0.5, zorder=0)
    for k in range(math.floor(lim[2] / step), math.ceil(lim[3] / step) + 1):
        ax.axhline(k * step, color='#e6e6e6' if k % 2 else '#d2d2d2', lw=0.5, zorder=0)
    ax.axvline(0, color='#aaaaaa', lw=0.6, ls='-.', zorder=1)       # SYMM, as TI draws
    ax.axhline(0, color='#aaaaaa', lw=0.6, ls='-.', zorder=1)
    ax.set_xlim(lim[0], lim[1])
    ax.set_ylim(lim[2], lim[3])
    ax.set_aspect('equal')
    ax.axis('off')
    bar = 5 if big else 1
    bx, by = lim[0] + 0.2 * margin, lim[2] + 0.25 * margin
    ax.plot([bx, bx + bar], [by, by], color='black', lw=2, zorder=8)
    ax.text(bx + bar / 2, by + 0.08 * margin, f'{bar} mm', ha='center', va='bottom',
            fontsize=6, zorder=8)
    w, h = lim[1] - lim[0], lim[3] - lim[2]
    fig.set_size_inches(HEIGHT / DPI * w / h, HEIGHT / DPI)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'fp.png')
        fig.savefig(path, dpi=DPI, facecolor='white')
        plt.close(fig)
        return Image.open(path).convert('RGB')


def hole_outline(x, y, w, h, rot=0.0, n=12):
    """A w x h oval hole at (x, y) as a polygon in footprint mm, turned rot deg (KiCad's
    pad orientation, counter-clockwise on the board)."""
    r = min(w, h) / 2
    dx, dy = (w / 2 - r, 0.0) if w >= h else (0.0, h / 2 - r)
    pts = []
    for cx, cy, a0 in ((x + dx, y + dy, -90), (x - dx, y - dy, 90)):
        for k in range(n + 1):
            a = math.radians(a0 + 180 * k / n if w >= h else a0 + 90 + 180 * k / n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    if rot:
        c, s_ = math.cos(math.radians(-rot)), math.sin(math.radians(-rot))
        pts = [(x + (px - x) * c - (py - y) * s_, y + (px - x) * s_ + (py - y) * c)
               for px, py in pts]
    return pts


# ------------------------------------------------------------------ numbers
def is_via(pad):
    """A thermal via: a small plated hole with no paste that is marked heatsink or shares
    its number with an SMD pad (a stock EP's vias); a small plated pin is not one."""
    if pad.GetAttribute() != P.PAD_ATTRIB_PTH or pad.IsOnLayer(P.F_Paste) \
            or pad.GetDrillSize().x > P.FromMM(0.4):
        return False
    if pad.GetProperty() == P.PAD_PROP_HEATSINK:
        return True
    fp = pad.GetParentFootprint()
    return bool(fp) and any(q.GetAttribute() == P.PAD_ATTRIB_SMD
                            and q.GetNumber() == pad.GetNumber() for q in fp.Pads())


def mm(v):
    return f'{v:.3f}'.rstrip('0').rstrip('.')


def summary(fp, mode):
    """Lines of numbers to check against the datasheet figure, in footprint axes."""
    lines = []
    if mode == 'board':
        groups = defaultdict(list)
        eps = []
        for pad in fp.Pads():
            if not pad.IsOnLayer(P.F_Cu) or is_via(pad):
                continue
            w, h = pad_extent(pad, P.F_Cu)
            if pad.GetProperty() == P.PAD_PROP_HEATSINK:
                eps.append((pad, w, h))
                continue
            c = pad.GetPosition()
            groups[(round(w, 3), round(h, 3))].append(
                (round(P.ToMM(c.x), 4), round(P.ToMM(c.y), 4)))
        for (w, h), cs in sorted(groups.items(), key=lambda g: -len(g[1])):
            s = f'{len(cs)}x {mm(w)} x {mm(h)}'
            # rows run along the pads' short side: wide pads stack in y, sharing an x
            axes = [(0, 1)] if w > h else [(1, 0)] if h > w else [(0, 1), (1, 0)]
            for ax, other in axes:
                rows = defaultdict(list)       # pads sharing this coordinate
                for c in cs:
                    rows[c[ax]].append(c[other])
                rows = {k: v for k, v in rows.items() if len(v) > 1}
                if not rows:
                    continue
                keys = sorted(rows)
                if len(keys) > 1:
                    s += f'; {"xy"[ax]} centres {mm(keys[-1] - keys[0])} apart'
                pitches = sorted({round(b - a, 3) for v in rows.values()
                                  for a, b in zip(sorted(v), sorted(v)[1:])})
                s += f'; pitch {"/".join(mm(p) for p in pitches)}'
            lines.append(s)
        # an EP can be several pads of one number: a larger copper under a mask-defined one
        for num in dict.fromkeys(p.GetNumber() for p, _, _ in eps):
            same = [(p, w, h) for p, w, h in eps if p.GetNumber() == num]
            _, w, h = max(same, key=lambda e: e[1] * e[2])
            s = f'pad {num} copper {mm(w)} x {mm(h)}'
            mk = [bbox([q for s in pad_shape(p, P.F_Mask) for q in s])
                  for p, _, _ in same if p.IsOnLayer(P.F_Mask)]
            if mk and (abs(mk[0][2] - mk[0][0] - w) > 1e-3 or abs(mk[0][3] - mk[0][1] - h) > 1e-3):
                s += f', mask opening {mm(mk[0][2] - mk[0][0])} x {mm(mk[0][3] - mk[0][1])}'
            elif not mk:
                s += ' (under mask)'
            lines.append(s)
        vias = [p for p in fp.Pads() if is_via(p)]
        if vias:
            v = vias[0]
            lines.append(f'{len(vias)} vias {mm(P.ToMM(v.GetDrillSize().x))} drill / '
                         f'{mm(P.ToMM(v.GetSize(P.F_Cu).x))} pad')
    else:
        sizes = defaultdict(int)
        for pad in fp.Pads():
            if not pad.IsOnLayer(P.F_Paste):
                continue
            grow = paste_grow(fp, pad)
            if arc_pad(pad, P.F_Paste) is not None:
                w, h = pad_extent(pad, P.F_Paste, grow)
                sizes[(round(w, 3), round(h, 3))] += 1
                continue
            for s in pad_shape(pad, P.F_Paste, grow):
                x0, y0, x1, y1 = bbox(s)
                sizes[(round(x1 - x0, 3), round(y1 - y0, 3))] += 1
        for (w, h), n in sorted(sizes.items(), key=lambda g: (-g[1], -g[0][0] * g[0][1])):
            lines.append(f'{n}x {mm(w)} x {mm(h)}')
        cov = ep_coverage(fp)
        if cov:
            lines.append(f'EP paste {cov:.0%} of the mask opening')
    return lines


def ep_coverage(fp):
    """Paste area over the EP mask opening, for footprints with separate paste windows."""
    ep = [p for p in fp.Pads() if p.IsOnLayer(P.F_Mask) and p.GetProperty() == P.PAD_PROP_HEATSINK
          and not is_via(p)]
    windows = [p for p in fp.Pads() if p.IsOnLayer(P.F_Paste) and not p.IsOnLayer(P.F_Cu)]
    if not ep or not windows:
        return None
    x0, y0, x1, y1 = bbox([q for s in pad_shape(ep[0], P.F_Mask) for q in s])
    inside = 0.0
    for w in windows:
        a0, b0, a1, b1 = bbox([q for s in pad_shape(w, P.F_Paste) for q in s])
        if a0 >= x0 - 1e-3 and a1 <= x1 + 1e-3 and b0 >= y0 - 1e-3 and b1 <= y1 + 1e-3:
            inside += (a1 - a0) * (b1 - b0)
    return inside / ((x1 - x0) * (y1 - y0))


# ------------------------------------------------------------------ board copies
def other_side(layer):
    """The layer a flipped footprint's `layer` was drawn on: B.Mask for F.Mask and the other
    way round, a layer of neither side as it is.  A thermal via has pads on both."""
    side, dot, name = layer.partition('.')
    return {'F': 'B', 'B': 'F'}.get(side, side) + dot + name


def pad_sig(fp, sx=1, sy=1):
    """Pads as comparable tuples; sx/sy mirror the positions, and B.* layers read as F.*,
    so a footprint flipped to the bottom compares with its library copy."""
    def layers(p):
        names = {fp.GetBoard().GetLayerName(l) if fp.GetBoard() else P.LayerName(l)
                 for l in p.GetLayerSet().Seq()}
        return tuple(sorted(other_side(n) if fp.IsFlipped() else n for n in names))
    return sorted((p.GetNumber(), round(sx * P.ToMM(p.GetFPRelativePosition().x), 3) + 0,
                   round(sy * P.ToMM(p.GetFPRelativePosition().y), 3) + 0,
                   round(P.ToMM(p.GetSize(P.F_Cu).x), 3), round(P.ToMM(p.GetSize(P.F_Cu).y), 3),
                   round(p.GetFPRelativeOrientation().AsDegrees()) % 180, layers(p))
                  for p in fp.Pads())


def board_use(board, lib_fp):
    """(refs using this footprint, refs whose pads differ from the library)."""
    name = lib_fp.GetFPID().GetLibItemName().wx_str()
    refs, stale = [], []
    for f in board.GetFootprints():
        if f.GetFPID().GetLibItemName().wx_str() != name:
            continue
        refs.append(f'{f.GetReference()} {f.GetValue()}')
        mirrors = ((1, -1), (-1, 1)) if f.IsFlipped() else ((1, 1),)
        if all(pad_sig(f, *m) != pad_sig(lib_fp) for m in mirrors):
            stale.append(f.GetReference())
    return sorted(refs, key=ref_key), stale


def ref_key(r):
    m = re.match(r'([A-Z]+)(\d+)', r)
    return (m[1], int(m[2])) if m else (r, 0)


def compare(lib, name, rows, title, source, path, board=None, turn=0, note=None):
    """rows: [(kind 'board'|'stencil', datasheet figure spec (pdf.figure), its caption)];
    none: the footprint alone.  Writes path; returns it."""
    fp = P.FootprintLoad(lib, name)
    if not fp:
        raise FileNotFoundError(f'{name} not in {lib}')
    board_exp = P.ToMM(board.GetDesignSettings().m_SolderMaskExpansion) if board else 0
    head = [f'{name}  ·  {source}']
    if board:
        refs, stale = board_use(board, fp)
        head.append('used by ' + (', '.join(refs) if refs else 'nothing on the board'))
        if stale:
            head.append(f'board copy differs from the library: {", ".join(stale)}')
        elif refs:
            head.append('board copies match the library pad for pad')
    if note:
        head.append(note)
    turned = f', turned {turn:g} deg to match the datasheet' if turn else ''
    built = []
    for kind, spec, cap in rows:
        left = panel(fit(figure(spec), HEIGHT), 'Datasheet', [cap])
        ours = draw(fp, kind, turn, board_exp)
        what = ('copper blue, mask openings green dashed' if kind == 'board'
                else 'F.Paste red over the copper outline')
        right = panel(ours, 'Ours', [f'{what}{turned}'] + summary(fp, kind))
        built.append(row([left, right]))
    if not rows:
        # nothing to compare with (wire pads, a pad of your own): show the footprint, so
        # its sizes can still be read off and checked
        head.append('no datasheet figure: the footprint alone')
        built.append(row([panel(draw(fp, 'board', turn, board_exp), 'Ours',
                                ['copper blue, mask openings green dashed']
                                + summary(fp, 'board'))]))
    return stack(title, head, built, path)


# ------------------------------------------------------------------ spec


def run_spec(spec, only=None):
    """Every listed footprint; returns (written paths, footprints in the library with no
    entry)."""
    lib, outdir = spec.path(spec.library), spec.path(spec.output)
    os.makedirs(outdir, exist_ok=True)
    board = P.LoadBoard(spec.path(spec.board)) if spec.board else None
    written = []
    listed = set()
    for n, e in enumerate(spec.footprints, 1):
        where, name = spec.locate(e.name)
        if where == lib:
            listed.add(name)
        if only and e.name not in only and name not in only:
            continue
        written.append(compare(where, name, rows_of(spec, e), e.title, e.source,
                               os.path.join(outdir, f'{n}_{e.name.replace(":", "_")}.png'),
                               board=board, turn=e.turn, note=e.note))
    # a project with only stock footprints may have no library folder yet
    files = os.listdir(lib) if os.path.isdir(lib) else []
    missing = sorted(f[:-len('.kicad_mod')] for f in files
                     if f.endswith('.kicad_mod') and f[:-len('.kicad_mod')] not in listed)
    return written, missing
