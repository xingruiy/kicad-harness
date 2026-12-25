"""Design checks and helpers for footprints."""
import math
import os
import re

from ..footprint.geometry import wire_pad_size, wire_smd_pad_size
from ..footprint.read import (
    is_board_feature,
    is_wire_footprint,
    read_footprint,
)
from ..libraries import model_file
from ..schematic import (
    natural,
)
from .common import (
    Skip,
)


# ------------------------------------------------------------------ footprints
def need_footprints(ctx):
    if not ctx.project_footprints:
        raise Skip('no footprints in the project libraries')
    return ctx.project_footprints


def pad_box(p, grow=0.0):
    w, h = (p.h, p.w) if round(p.rot) % 180 == 90 else (p.w, p.h)
    return (p.x - w / 2 - grow, p.y - h / 2 - grow, p.x + w / 2 + grow, p.y + h / 2 + grow)


def klc(ctx):
    """F2: courtyard, fab, silk width / clearance, pin 1 top-left.  A copy_stock() copy
    keeps KiCad's own drawing, judged like the stock footprint it is: only its model."""
    from ..footprint import is_stock_copy
    out = []
    for name, fp in need_footprints(ctx).items():
        if is_stock_copy(fp.descr):
            continue
        crt = [pt for g in fp.on('F.CrtYd') for pt in g['pts']]
        cu = [p for p in fp.pads if any('Cu' in l for l in p.layers)]
        # non-plated holes for another part (stabiliser wire holes, mounting posts) may lie
        # outside the courtyard, as in KiCad's own Cherry MX footprints: no copper there
        crt_pads = [p for p in cu if p.type != 'np_thru_hole']
        if not crt:
            out.append(('warning', f'{name}: no F.CrtYd courtyard', ''))
        elif crt_pads:
            xs, ys = [x for x, _ in crt], [y for _, y in crt]
            for p in crt_pads:
                b = pad_box(p)
                if b[0] < min(xs) - 1e-3 or b[2] > max(xs) + 1e-3 or b[1] < min(ys) - 1e-3 \
                        or b[3] > max(ys) + 1e-3:
                    out.append(('warning', f'{name}: pad {p.num} outside the courtyard', ''))
                    break
        if not fp.on('F.Fab'):
            out.append(('warning', f'{name}: no F.Fab body outline', ''))
        for g in fp.on('F.SilkS'):
            if g['kind'] in ('line', 'rect') and g['width'] and abs(g['width'] - 0.12) > 1e-3:
                out.append(('info', f'{name}: silk width {g["width"]} (KLC: 0.12)', ''))
                break
        bad = None
        from shapely.geometry import LineString
        shapes = [(p, pad_geom(p)) for p in cu]      # round pads as circles, not boxes
        for g in fp.on('F.SilkS'):
            if g['kind'] != 'line':
                continue
            seg = LineString([g['pts'][0], g['pts'][-1]])
            for p, shape in shapes:
                d = seg.distance(shape) - g['width'] / 2
                if d < 0.2 - 2e-3:
                    bad = (p.num, d)
                    break
            if bad:
                break
        if bad:
            out.append(('warning', f'{name}: silk {bad[1]:.2f} mm from pad {bad[0]} (>= 0.2)',
                        ''))
        nums = [p for p in cu if p.num and p.type != 'np_thru_hole']
        one = next((p for p in nums if p.num in ('1', 'A1')), None)
        if one and len({p.num for p in nums}) > 2:
            mx = sum(p.x for p in nums) / len(nums)
            my = sum(p.y for p in nums) / len(nums)
            if one.x > mx + 1e-3 and one.y > my - 1e-3 or one.y > my + 1e-3 and one.x > mx - 1e-3:
                tht = all(p.type == 'thru_hole' for p in nums)     # connectors follow the part
                out.append(('info' if tht else 'warning', f'{name}: pin {one.num} is not '
                            'top-left' + (' (through-hole: check it follows the part\'s '
                                          'drawing)' if tht else ''), ''))
    return out


def thermal_vias(ctx):
    """F3: thermal via drill / pad as configured, paste off the holes.  A thermal via is a
    small plated hole marked heatsink, or one inside an SMD pad of its own number (a stock
    footprint's exposed pad vias carry no heatsink property); the stitching vias of
    wire pads (is_wire_footprint) are wire_pads'.  The stock footprints the schematic's
    parts use are checked too (KiCad's ..._ThermalVias drill 0.2 mm): their findings name
    the parts."""
    f = ctx.cfg.fab
    own = [(name, fp, '') for name, fp in ctx.project_footprints.items()]
    stock = [(name, fp, refs) for name, (fp, refs) in ctx.used_stock_footprints.items()]
    if not own and not stock:
        raise Skip('no footprints in the project libraries or the schematic')
    out = []
    for name, fp, where in own + stock:
        if is_wire_footprint(name, fp.tags):
            continue
        fix = ': draw it into the project library with them' if where else ''
        smd = [pad_box(q) + (q.num,) for q in fp.pads
               if q.type == 'smd' and any(lay.endswith('.Cu') for lay in q.layers)]
        vias = [p for p in fp.pads if p.type == 'thru_hole' and p.drill and p.drill < 0.45
                and 'F.Paste' not in p.layers and (p.heatsink or any(
                    num == p.num and x0 <= p.x <= x1 and y0 <= p.y <= y1
                    for x0, y0, x1, y1, num in smd))]
        if not vias:
            continue
        sizes = {(p.drill, p.w) for p in vias}
        for d, w in sorted(sizes):
            if abs(d - f.thermal_via_drill) > 1e-3 or abs(w - f.thermal_via_pad) > 1e-3:
                out.append(('warning', f'{name}: thermal vias {d} / {w} mm, project uses '
                            f'{f.thermal_via_drill} / {f.thermal_via_pad}{fix}', where))
        # a stock footprint is KiCad's to draw, and prints over its small vias nearly always
        severity = 'warning' if where else 'error'
        fix = ('; draw it into the project library so, or set fab.thermal_vias_filled when the '
               'house fills and caps them' if where else '')
        for w in (p for p in fp.pads if 'F.Paste' in p.layers and not f.thermal_vias_filled):
            b = pad_box(w)
            for v in vias:
                dd = math.hypot(max(b[0] - v.x, 0, v.x - b[2]), max(b[1] - v.y, 0, v.y - b[3]))
                if dd == 0:
                    out.append((severity, f'{name}: paste at ({w.x}, {w.y}) {w.w} x {w.h} mm '
                                f'prints over the via at ({v.x}, {v.y}): use separate paste '
                                f'windows{fix}', where))
                    break
                if dd - v.drill / 2 < f.paste_to_drill - 1e-3:
                    out.append((severity, f'{name}: paste window at ({w.x}, {w.y}) '
                                f'{dd - v.drill / 2:.2f} mm from the via at ({v.x}, {v.y})'
                                f'{fix}', where))
                    break
    return out


def pad_geom(p):
    """A pad's copper as a shapely shape: circles round, ovals as stadiums, roundrects with
    their corners rounded, the rest (custom too) as their (rotated) box."""
    from shapely.affinity import rotate
    from shapely.geometry import LineString, Point, box
    if p.shape == 'circle':
        return Point(p.x, p.y).buffer(p.w / 2)
    r = 0.0
    if p.shape == 'oval':
        r = min(p.w, p.h) / 2
    elif p.shape == 'roundrect':
        r = min(p.w, p.h) * min(p.rratio, 0.5)
    dx, dy = p.w / 2 - r, p.h / 2 - r
    if r and (dx < 1e-9 or dy < 1e-9):          # a round end on a line, or a circle
        core = LineString([(p.x - dx, p.y - dy), (p.x + dx, p.y + dy)]) if dx + dy > 1e-9 \
            else Point(p.x, p.y)
    else:
        core = box(p.x - dx, p.y - dy, p.x + dx, p.y + dy)
    g = core.buffer(r) if r else core
    return rotate(g, -p.rot, origin=(p.x, p.y)) if p.rot else g


def wire_pads(ctx):
    """F3: wire-pad footprints (is_wire_footprint): drill (plated) or pad size (surface)
    for the wire gauge, pad-to-pad spacing; board edge distance when a board exists."""
    f = ctx.cfg.fab
    out, names = [], set()
    for name, fp in need_footprints(ctx).items():
        if not is_wire_footprint(name, fp.tags):
            continue
        names.add(name.split(':', 1)[1])
        m = re.search(r'(\d+)AWG', name)               # a gauge in the name wins
        awg = int(m.group(1)) if m else f.wire_awg
        drill, _ = wire_pad_size(awg)
        sw, sl = wire_smd_pad_size(awg, **f.wire_smd.model_dump())
        pads = [p for p in fp.pads if p.type == 'thru_hole' or
                p.type == 'smd' and any(l.endswith('.Cu') for l in p.layers)]
        smd = [p for p in pads if p.type == 'smd']
        # a hole inside a surface pad of the same number stitches its sides: not a wire hole
        tht = [p for p in pads if p.type == 'thru_hole' and not any(
            q.num == p.num and abs(p.x - q.x) + p.w / 2 <= q.w / 2 + 1e-6 and
            abs(p.y - q.y) + p.h / 2 <= q.h / 2 + 1e-6 for q in smd)]
        if tht and f.wire_mount == 'surface':
            out.append(('warning', f'{name}: plated wire holes, but the project has none '
                        '(fab.wire_mount = "surface"): use surface wire pads', ''))
        for p in tht:
            if p.drill and p.drill < drill - 1e-3:
                out.append(('warning', f'{name}: pad {p.num} drill {p.drill} mm < {drill} mm '
                            f'for {awg} AWG', ''))
                break
        for p in pads:
            if p.type == 'smd' and (min(p.w, p.h) < min(sw, sl) - 1e-3
                                    or max(p.w, p.h) < max(sw, sl) - 1e-3):
                out.append(('warning', f'{name}: pad {p.num} {p.w} x {p.h} mm < {sw} x {sl} '
                            f'mm for {awg} AWG', ''))
                break
        shapes = [pad_geom(p) for p in pads]
        for i, a in enumerate(pads):
            for j in range(i + 1, len(pads)):
                if a.num == pads[j].num:            # one pad: both sides, its vias
                    continue
                g = shapes[i].distance(shapes[j])
                if g < f.wire_pad_edge - 1e-3:
                    out.append(('warning', f'{name}: pads {a.num}/{pads[j].num} {g:.2f} mm '
                                f'apart (>= {f.wire_pad_edge})', ''))
                    break
    if names and os.path.exists(ctx.p.board):
        out += wire_pad_edges(ctx, names, f.wire_pad_edge)
    return out


def wire_pad_edges(ctx, names, edge):
    from ..tools import ToolMissing
    try:
        found = wire_pad_edge_findings(ctx.p.board, sorted(names), edge)
    except ToolMissing as exc:
        return [('info', f'{exc}: wire pad edge distance not checked', '')]
    return [tuple(f) for f in found]


def resolve_model(ctx, path):
    return model_file(path, ctx.p.kicad_dir)


def models(ctx):
    """F2: every footprint in the schematic names a 3D model that exists."""
    ctx.need_schematic()
    users = {}
    for ref, c in sorted(ctx.comps.items(), key=lambda kv: natural(kv[0])):
        if c['footprint']:
            users.setdefault(c['footprint'], []).append(ref)
    out = []
    for fpid, refs in users.items():
        where = ', '.join(refs)
        f = ctx.footprint_file(fpid)
        if not os.path.exists(f):
            out.append(('error', f'footprint {fpid} not found ({f})', where))
            continue
        info = read_footprint(f)
        if not info.models:
            if 'board_only' not in info.attr and not is_board_feature(fpid, info.tags):
                out.append(('warning', f'{fpid} has no 3D model', where))
        elif not any(os.path.exists(resolve_model(ctx, m)) for m in info.models):
            out.append(('warning', f'{fpid}: 3D model {info.models[0]} not found', where))
    return out


def wire_pad_edge_findings(board, names, edge):
    """[(severity, message, where)] for wire-pad copper of footprints named in `names`
    closer than `edge` mm to the board outline."""
    from ..pcb.backend import current
    return current().wire_pad_edge_findings(board, names, edge)
