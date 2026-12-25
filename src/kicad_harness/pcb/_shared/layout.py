"""Side-by-side images: each IC group as placed on the board next to the datasheet's
layout example (compare.layout.comparison(), or the `figure` of a group in placement data).

- Left: the figure, cropped from the datasheet page.
- Right: the group drawn from the board file: pads (top red, bottom blue, plated holes
  yellow), courtyards, references and the ratsnest of the group's nets (ground nets
  left out).  Other parts are grey, the board outline black, reserved areas dashed.
- The view is turned (and mirrored for an IC on the bottom, i.e. seen from below) so the
  IC's pin 1 is top-left, as most datasheet figures draw it, unless the figure asks to
  keep the board's axes (view: board).  A figure of a bottom side drawn 'viewed from top'
  sets seen_from: top.  A group without an IC is centred on its first member."""

import math
import os
import tempfile

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Polygon, Rectangle  # noqa: E402
from PIL import Image  # noqa: E402

from ...compare.imaging import caption, fit, side_by_side  # noqa: E402
from ...compare.pdf import crop_frac, render_page  # noqa: E402
from .driver import kicad  # noqa: E402

HEIGHT = 900            # px, both panels
DPI = 200
MARGIN = 1.5            # mm around the group
TOP, BOT, PTH, OTHER = '#c83434', '#4d7fc4', '#c2a000', '#c8c8c8'


def outline_pts(ps):
    P = kicad()
    out = []
    for i in range(ps.OutlineCount()):
        o = ps.COutline(i)
        out.append([(P.ToMM(o.CPoint(k).x), P.ToMM(o.CPoint(k).y))
                    for k in range(o.PointCount())])
    return out


def view_transform(ic, mode, extra=0, seen_from='auto'):
    """Board mm -> view mm (y up): IC centre at 0; pin 1 top-left ('pin1') or the board's
    axes ('board'), then `extra` degrees CCW; mirrored when seen from below (seen_from
    'auto': if the IC is on the bottom)."""
    P = kicad()
    c = ic.GetPosition()
    cx, cy = P.ToMM(c.x), P.ToMM(c.y)
    mirror = ic.IsFlipped() if seen_from == 'auto' else seen_from == 'below'
    turn = 0.0
    if mode == 'pin1':
        pin1 = next(p for p in ic.Pads() if p.GetNumber() in ('1', 'A1'))
        q = pin1.GetPosition()
        vx, vy = P.ToMM(q.x) - cx, -(P.ToMM(q.y) - cy)
        if mirror:
            vx = -vx
        # turn by a multiple of 90 deg that puts pin 1 in the top-left quadrant (135 deg)
        a = math.atan2(vy, vx)
        turn = round((math.radians(135) - a) / (math.pi / 2)) * (math.pi / 2)
    turn += math.radians(extra)
    ca, sa = math.cos(turn), math.sin(turn)

    def f(x, y):
        x, y = x - cx, -(y - cy)
        if mirror:
            x = -x
        return x * ca - y * sa, x * sa + y * ca
    return f, mirror


def draw_group(board, members, ic_ref, ax, view='pin1', turn=0, reserved=(),
               origin=(100.0, 50.0), ground_nets=('GND',), seen_from='auto'):
    """Draw the group on ax; returns (limits, mirrored)."""
    P = kicad()
    fps = {f.GetReference(): f for f in board.GetFootprints()}
    members = set(members)
    ic = fps[ic_ref]
    tf, mirror = view_transform(ic, view, turn, seen_from)
    near_side = P.B_Cu if ic.IsFlipped() else P.F_Cu   # the group's side, drawn on top
    xs, ys = [], []
    for r in members:
        bb = fps[r].GetBoundingBox(False)
        for x, y in ((bb.GetLeft(), bb.GetTop()), (bb.GetRight(), bb.GetBottom()),
                     (bb.GetLeft(), bb.GetBottom()), (bb.GetRight(), bb.GetTop())):
            vx, vy = tf(P.ToMM(x), P.ToMM(y))
            xs.append(vx)
            ys.append(vy)
    lim = (min(xs) - MARGIN, max(xs) + MARGIN, min(ys) - MARGIN, max(ys) + MARGIN)

    def poly(pts, **kw):
        ax.add_patch(Polygon([tf(x, y) for x, y in pts], closed=True, **kw))

    # board outline (with holes) and the reserved areas
    ol = P.SHAPE_POLY_SET()
    board.GetBoardPolygonOutlines(ol, True)
    for pts in outline_pts(ol):
        poly(pts, fill=False, ec='black', lw=1.2, zorder=1)
    for i in range(ol.OutlineCount()):
        for h in range(ol.HoleCount(i)):
            o = ol.Hole(i, h)
            poly([(P.ToMM(o.CPoint(k).x), P.ToMM(o.CPoint(k).y)) for k in range(o.PointCount())],
                 fill=False, ec='black', lw=1.0, zorder=1)
    x0, y0 = origin
    for label, rects in reserved:
        for u0, v0, u1, v1 in rects:
            pts = [(x0 + u0, y0 + v0), (x0 + u1, y0 + v0), (x0 + u1, y0 + v1), (x0 + u0, y0 + v1)]
            poly(pts, fill=False, ec='#999999', lw=0.7, ls='--', zorder=1)
            cx, cy = tf(x0 + (u0 + u1) / 2, y0 + (v0 + v1) / 2)
            if lim[0] < cx < lim[1] and lim[2] < cy < lim[3]:
                ax.text(cx, cy, label.split(' ')[0], ha='center', va='center', fontsize=6,
                        color='#888888', zorder=2)

    # far side first, so the near side is drawn on top
    def side_key(f):
        return (f.GetLayer() == near_side, f.GetReference() in members)
    pads_at = {}
    for f in sorted(board.GetFootprints(), key=side_key):
        mine = f.GetReference() in members
        on_b = f.IsFlipped()
        col = (BOT if on_b else TOP) if mine else OTHER
        alpha = 1.0 if f.GetLayer() == near_side else 0.45
        for crt_layer in (P.F_CrtYd, P.B_CrtYd):
            for pts in outline_pts(f.GetCourtyard(crt_layer)):
                poly(pts, fill=False, ec='#888888' if mine else '#dddddd', lw=0.6,
                     ls='-' if mine else ':', zorder=2)
        for pad in f.Pads():
            if not pad.IsOnCopperLayer():
                continue                        # a paste window of an exposed pad has no copper
            pth = pad.GetAttribute() == P.PAD_ATTRIB_PTH
            layer = P.F_Cu if pad.IsOnLayer(P.F_Cu) else P.B_Cu
            for pts in outline_pts(pad.GetEffectivePolygon(layer, P.ERROR_INSIDE)):
                poly(pts, fc=PTH if (pth and mine) else col, ec='none', alpha=alpha,
                     zorder=3 + (f.GetLayer() == near_side))
            if pth:
                c = pad.GetPosition()
                hx, hy = tf(P.ToMM(c.x), P.ToMM(c.y))
                ax.add_patch(plt.Circle((hx, hy), P.ToMM(pad.GetDrillSize().x) / 2,
                                        fc='white', ec='none', zorder=5))
            if mine and pad.GetNetname():
                c = pad.GetPosition()
                pads_at.setdefault(pad.GetNetname(), []).append(tf(P.ToMM(c.x), P.ToMM(c.y)))
        c = f.GetPosition()
        x, y = tf(P.ToMM(c.x), P.ToMM(c.y))
        if lim[0] < x < lim[1] and lim[2] < y < lim[3]:
            big = f.GetReference() == ic_ref
            ax.text(x, y, f.GetReference(), ha='center', va='center', zorder=7,
                    fontsize=11 if big else 6.5, weight='bold' if big else 'normal',
                    color='black' if mine else '#999999',
                    bbox=dict(boxstyle='round,pad=0.1', fc='white', ec='none', alpha=0.7)
                    if mine else None)

    # ratsnest: minimum spanning tree per net (ground left out, it is a plane)
    for net, pts in pads_at.items():
        if net in ground_nets or len(pts) < 2:
            continue
        done, rest = [pts[0]], pts[1:]
        while rest:
            d, a, b = min((math.dist(a, b), a, b) for a in done for b in rest)
            ax.plot([a[0], b[0]], [a[1], b[1]], color='#2a9d3a', lw=0.7, zorder=6)
            done.append(b)
            rest.remove(b)

    ax.set_xlim(lim[0], lim[1])
    ax.set_ylim(lim[2], lim[3])
    ax.set_aspect('equal')
    ax.set_xticks([])
    ax.set_yticks([])
    # scale bar, bottom-left
    bar = 5 if lim[1] - lim[0] > 30 else 1
    x0, y0 = lim[0] + 0.4, lim[2] + 0.4
    ax.plot([x0, x0 + bar], [y0, y0], color='black', lw=2, zorder=8)
    ax.text(x0 + bar / 2, y0 + 0.15, f'{bar} mm', ha='center', va='bottom', fontsize=7, zorder=8)
    ax.add_patch(Rectangle((lim[0], lim[2]), lim[1] - lim[0], lim[3] - lim[2], fill=False,
                           ec='black', lw=1.0, zorder=9))
    return lim, mirror


def render_group(board, path, **kw):
    """draw_group() to a PNG HEIGHT px high (so labels come out the same size in every
    image); returns whether the view is mirrored."""
    fig = plt.figure(figsize=(HEIGHT / DPI, HEIGHT / DPI), dpi=DPI)
    ax = fig.add_axes([0, 0, 1, 1])
    lim, mirror = draw_group(board, ax=ax, **kw)
    w, h = lim[1] - lim[0], lim[3] - lim[2]
    fig.set_size_inches(HEIGHT / DPI * w / h, HEIGHT / DPI)
    fig.savefig(path, dpi=DPI)
    plt.close(fig)
    return mirror


def run_spec(spec, pcb, outdir, title=None):
    """One image per group with a figure: <n>_<ic>.png.  Returns the paths written."""
    P = kicad()
    os.makedirs(outdir, exist_ok=True)
    board = P.LoadBoard(pcb)
    title = title or spec.project_name
    if spec.onto:                    # board (u, v) start at that board's outline
        from ...pcb.build import onto_outline
        spec.origin = onto_outline(spec.path(spec.onto))[1]
    reserved = [(r.label, r.rects) for r in spec.reserved]
    written, n = [], 0
    for g in spec.groups:
        if not g.figure:
            continue
        ic = g.ic or g.members[0].ref              # no IC: centred on the first member
        n += 1
        fig = g.figure
        with tempfile.TemporaryDirectory() as d:
            ours = os.path.join(d, 'ours.png')
            mirror = render_group(board, ours, members=[m.ref for m in g.members], ic_ref=ic,
                                  view=fig.view, turn=fig.turn, reserved=reserved,
                                  origin=spec.origin, ground_nets=spec.placer.ground_nets,
                                  seen_from=fig.seen_from)
            right = Image.open(ours).convert('RGB')
        left = fit(crop_frac(render_page(spec.path(fig.pdf), fig.page), fig.crop), HEIGHT)
        on_bottom = board.FindFootprintByReference(ic).IsFlipped()
        side = (('bottom side, seen from below' if mirror else 'bottom side, seen from top')
                if on_bottom else ('top side, seen from below' if mirror else 'top side'))
        left = caption(left, 'Datasheet', fig.caption)
        right = caption(right, f'{title}: {g.name}',
                        f'{side} · red pads top, blue bottom · green ratsnest (ground omitted)'
                        + (' · dashed: reserved areas' if reserved else ''))
        written.append(side_by_side(left, right, os.path.join(outdir, f'{n}_{ic}.png')))
    return written
