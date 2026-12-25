"""The .kicad_mod writer: properties, attributes, graphics, ${REFERENCE} on F.Fab, pads and
an optional 3D model, after the checks in checks.py."""
import math
import os
import re

from ..ids import uid
from ..libraries import portable
from ..sexpr import FOOTPRINT_FORMAT, S, Sym, dump, find, find_all, header
from .checks import (
    MIN_PAD_GAP,
    PASTE_TO_DRILL,
    FootprintError,
    check_gaps,
    check_holes,
    check_numbers,
    check_pads,
    check_paste,
    min_gap,
    paste_coverage,
)
from .geometry import r3
from .graphics import courtyard, fab_body, line, pin1_arrow, silk_outline, text_prop

MODELS = '${KICAD10_3DMODEL_DIR}'     # what KiCad 11's stock footprints use too


def write_footprint(name, descr, tags, attr, items, pads, ref_y, val_y, fab_size, model,
                    fab_at=(0, 0), *, out, generator):
    """Write out/<name>.kicad_mod and return its path.  ref_y: the reference's y on the
    centre line, or its (x, y)."""
    ref_x, ref_y = (r3(ref_y[0]), r3(ref_y[1])) if isinstance(ref_y, tuple) else (0, ref_y)
    node = S('footprint', name, S('layer', 'F.Cu'), S('descr', descr), S('tags', tags),
             text_prop('Reference', 'REF**', ref_x, ref_y, 'F.SilkS', 1, name),
             text_prop('Value', name, 0, val_y, 'F.Fab', 1, name),
             text_prop('Datasheet', '', 0, 0, 'F.Fab', 1, name, hide=True),
             text_prop('Description', '', 0, 0, 'F.Fab', 1, name, hide=True),
             S('attr', *[Sym(a) for a in attr]), S('duplicate_pad_numbers_are_jumpers', False))
    node += items
    node.append(S('fp_text', Sym('user'), '${REFERENCE}', S('at', r3(fab_at[0]), r3(fab_at[1]), 0),
                  S('layer', 'F.Fab'),
                  S('uuid', uid('fp', name, 'fabref')),
                  S('effects', S('font', S('size', fab_size, fab_size),
                                 S('thickness', r3(fab_size * 0.15))))))
    node += [p.node(name) for p in pads]
    node.append(S('embedded_fonts', False))
    if model:
        node.append(S('model', model, S('offset', S('xyz', 0, 0, 0)),
                      S('scale', S('xyz', 1, 1, 1)), S('rotate', S('xyz', 0, 0, 0))))
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, name + '.kicad_mod')
    with open(path, 'w') as f:
        f.write(dump(S('kicad_footprint_lib', *header(FOOTPRINT_FORMAT, generator), node)) + '\n')
    return path


def silk_ys(items):
    """y of every point drawn on F.SilkS by the graphics items."""
    ys = []
    for n in items:
        if str(n[0]) not in ('fp_line', 'fp_poly', 'fp_circle') or \
                str(find(n, 'layer')[1]) != 'F.SilkS':
            continue
        w = find(find(n, 'stroke'), 'width')[1] / 2
        if str(n[0]) == 'fp_circle':
            (_, cx, cy), (_, ex, ey) = find(n, 'center'), find(n, 'end')
            ys.append(cy - math.hypot(ex - cx, ey - cy) - w)
            continue
        pts = find_all(find(n, 'pts'), 'xy') if find(n, 'pts') else \
            [find(n, 'start'), find(n, 'end')]
        ys += [p[2] - w for p in pts]
    return ys


def model_path(model, name, project_models=None, stock=MODELS, project_dir=None):
    """'project' -> project_models/<name>.step; a relative path -> under the stock 3D
    model directory; a ${VAR} path as is, and an absolute one too, unless project_dir (the
    folder of the .kicad_pro) is given: then relative to ${KIPRJMOD}, so that it holds when
    the project is moved."""
    if not model:
        return None
    if model == 'project':
        if not project_models:
            raise ValueError(f'{name}: model="project" needs project_models')
        return f'{project_models}/{name}.step'
    if model.startswith(('/', '$')):
        return portable(model, project_dir) if project_dir else model
    return f'{stock}/{model}'


def footprint(name, descr, tags, bw, bh, pads, model=None, silk_rect=None, pin1=True,
              opening=None, *, out, generator, project_models=None, stock_models=MODELS,
              paste_to_drill=PASTE_TO_DRILL, project_dir=None):
    """A package footprint: body bw x bh, pads (pads[0] is pin 1), checks, KLC silk /
    fab / courtyard, written to out/<name>.kicad_mod.  SMD, or through-hole when it has
    numbered 'tht' pads.

    opening = (w, h) of the EP mask opening, to check the paste windows against.
    model: see model_path().  Returns dict(path, pads, vias, paste_coverage)."""
    errs = (check_numbers(name, pads) + check_pads(name, pads)
            + check_holes(name, pads, MIN_PAD_GAP))
    cov = None
    if opening:
        errs += check_paste(name, pads, opening, paste_to_drill)
        cov = paste_coverage(pads, opening)
    if errs:
        raise FootprintError('\n'.join(errs))
    hy, crt = courtyard(name, bw, bh, pads)
    items = []
    items += silk_outline(name, bw, bh, pads, silk_rect)
    if pin1:
        items.append(pin1_arrow(name, pads[0]))
    items += fab_body(name, bw, bh, chamfer=pin1)
    items += crt
    fab_size = r3(min(1.0, max(0.4, min(bw, bh) / 4)))
    # the reference goes above the courtyard, and above any silk that reaches past it (a
    # pin-1 arrow over a tall pad), so it never sits on the arrow
    top = min([-hy] + silk_ys(items))
    # a part with plated-hole pins is a through-hole part: the assembly files and the
    # board's statistics read this attribute
    attr = ['through_hole' if any(p.kind == 'tht' and p.num for p in pads) else 'smd']
    path = write_footprint(name, descr, tags, attr, items, pads, r3(top - 0.75), hy + 0.75,
                           fab_size, model_path(model, name, project_models, stock_models,
                                                project_dir), out=out, generator=generator)
    return dict(path=path, pads=sum(1 for p in pads if p.num),
                vias=sum(1 for p in pads if p.kind == 'via'), paste_coverage=cov)


def connector(name, descr, tags, pads, items, crt_pts, min_gap_mm, attr=('through_hole',),
              fab_size=0.6, fab_at=None, model=None, ref_at=None, *, out, generator,
              project_models=None, stock_models=MODELS, project_dir=None):
    """A connector or pad-field footprint with its own graphics: items are the silk / fab /
    user lines, crt_pts the courtyard polygon, fab_at the F.Fab reference (default: the
    courtyard's centre), ref_at the silk reference (default: centred above the
    courtyard).  Copper of different pads >= min_gap_mm apart.  model: see model_path().
    Returns dict(path, pads, min_gap)."""
    errs = (check_numbers(name, pads) + check_gaps(name, pads, min_gap_mm)
            + check_holes(name, pads, min_gap_mm))
    if errs:
        raise FootprintError('\n'.join(errs))
    # rect() and polyline() give lists of lines: take them as they come
    items = [g for it in items for g in (it if isinstance(it, list) and it and
                                         isinstance(it[0], list) else [it])]
    n = len(crt_pts)
    items = items + [line(crt_pts[i], crt_pts[(i + 1) % n], 'F.CrtYd', 0.05, name, f'crt{i}')
                     for i in range(n)]
    xs, ys = [x for x, _ in crt_pts], [y for _, y in crt_pts]
    fab_at = fab_at or ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    path = write_footprint(name, descr, tags, list(attr), items, pads,
                           tuple(ref_at) if ref_at else min(ys) - 0.75,
                           max(ys) + 0.75, fab_size,
                           model_path(model, name, project_models, stock_models, project_dir),
                           fab_at, out=out, generator=generator)
    return dict(path=path, pads=sum(1 for p in pads if p.num), min_gap=min_gap(pads))


def wire_pads(n, awg, *, mount='hole', double_sided=False, pitch=None, insulation=None,
              gap=0.5, via_drill=None, via_pad=None, via_pitch=1.0, name=None, model=None,
              smd=None, out, generator, project_models=None, project_dir=None):
    """A row of n wire pads along x (pad 1 at the left, the row centred on the origin)
    for leads of `awg` gauge (rule F3), named WirePads_... with the gauge so `kh
    check` sizes them for it.

    mount 'hole': plated holes sized by wire_pad_size(awg).  mount 'surface': pads the
    lead is lapped onto, wire_smd_pad_size(awg, **smd), long side along y (the wires leave
    in -y); smd: the project's fab.wire_smd (a dict or the setting itself) for pads of
    another size than the default; double_sided=True adds the same pad on B.Cu, joined by
    a grid of stitching vias (via_drill / via_pad, default VIA_DRILL / VIA_PAD, via_pitch
    apart) so a wire can go on either side.  pitch: centre to centre; by default the
    insulated wires (insulation, the outer diameter, default WIRE_OD[awg]) fit side by side
    with `gap` between the pads or the insulation, whichever is wider.  Silk marks pad 1
    of a row (on both sides for a double-sided pad); a single pad has no silk.  Returns
    connector()'s dict(path, pads, min_gap)."""
    from .geometry import (
        VIA_DRILL,
        VIA_PAD,
        WIRE_OD,
        Pad,
        awg_diameter,
        wire_pad_size,
        wire_smd_pad_size,
    )
    if mount not in ('hole', 'surface'):
        raise ValueError(f"mount {mount!r}: 'hole' or 'surface'")
    if double_sided and mount != 'surface':
        raise ValueError('double_sided is for surface pads: a plated hole has both sides')
    awg_diameter(awg)                                    # a known gauge
    vd, vp = via_drill or VIA_DRILL, via_pad or VIA_PAD
    od = insulation or WIRE_OD[awg]
    if mount == 'hole':
        drill, d = wire_pad_size(awg)
        w = h = d
        kind = (f'plated holes {drill} mm in {d} mm pads' if n > 1 else
                f'a plated hole {drill} mm in a {d} mm pad')
    else:
        if smd is not None and not isinstance(smd, dict):
            smd = smd.model_dump()                       # fab.wire_smd
        w, h = wire_smd_pad_size(awg, **(smd or {}))
        kind = (f'surface pads {w} x {h} mm' if n > 1 else f'a surface pad {w} x {h} mm') \
            + (' on both sides' if double_sided else '')
    pitch = pitch or round(max(w, od) + gap, 2)
    if pitch - w < gap - 1e-6:
        raise ValueError(f'pitch {pitch} mm leaves {pitch - w:.2f} mm between pads (< {gap})')
    tag = 'THT' if mount == 'hole' else 'SMD_DoubleSided' if double_sided else 'SMD'
    name = name or (f'WirePads_1x{n:02d}_{tag}_P{pitch:.2f}mm_{awg}AWG' if n > 1 else
                    f'WirePad_1x01_{tag}_{awg}AWG')      # one pad, placed on its own
    cols = max(1, int((w - vp) // via_pitch) + 1)
    rows = max(1, int((h - vp) // via_pitch) + 1)
    pads, items = [], []
    for k in range(n):
        x, num = r3((k - (n - 1) / 2) * pitch), str(k + 1)
        if mount == 'hole':
            pads.append(Pad(num, x, 0, w, h, kind='tht', drill=drill,
                            radius=0.25 if k == 0 else None))
            continue
        pads.append(Pad(num, x, 0, w, h, layers=('F.Cu', 'F.Mask'), radius=0.25))
        if double_sided:
            pads.append(Pad(num, x, 0, w, h, layers=('B.Cu', 'B.Mask'), radius=0.25))
            pads += [Pad(num, r3(x + (i - (cols - 1) / 2) * via_pitch),
                         r3((j - (rows - 1) / 2) * via_pitch), vp, vp, kind='via', drill=vd)
                     for i in range(cols) for j in range(rows)]
    hx, hy = (n - 1) / 2 * pitch + w / 2, h / 2
    sx, sy = r3(hx + 0.3), r3(hy + 0.3)
    silk = ('F.SilkS', 'B.SilkS') if double_sided else ('F.SilkS',)
    for layer in silk if n > 1 else ():                   # pad 1 tick, left of pad 1
        items.append(line((-sx, -sy), (-sx, sy), layer, 0.12, name, f'p1{layer}'))
    box = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
    for layer in ('F.Fab', 'B.Fab') if double_sided else ('F.Fab',):
        items += [line(box[i], box[(i + 1) % 4], layer, 0.1, name, f'{layer}{i}')
                  for i in range(4)]
    cx, cy = r3(sx + 0.25), r3(sy + 0.25)
    vias = f', joined by {cols} x {rows} stitching vias {vd}/{vp} mm' if double_sided else ''
    row = f'; pitch {pitch} mm for {od} mm insulation' if n > 1 else ''   # one pad: no row
    return connector(name, f'{n} wire pad{"s" if n > 1 else ""} for {awg} AWG leads: '
                     f'{kind}{vias}{row}', f'wire pad solder {awg}AWG', pads, items,
                     [(-cx, -cy), (cx, -cy), (cx, cy), (-cx, cy)], gap,
                     attr=('through_hole',) if mount == 'hole' else ('smd',), model=model,
                     out=out, generator=generator, project_models=project_models,
                     project_dir=project_dir)


STOCK_COPY = re.compile(r'Stock [^:\s]+:\S+, 3D model replaced')


def is_stock_copy(descr):
    """Whether a footprint is a copy_stock() copy: KiCad's own drawing, but its model."""
    return bool(STOCK_COPY.match(descr or ''))


def copy_stock(fpid, out, model, note=None, rotate=None, project_dir=None):
    """Copy the stock footprint `fpid` ('Package_SO:TI_SO-PowerPAD-8_ThermalVias') into the
    project library `out` unchanged but for its 3D model (rule F2: a stock footprint whose
    model the library no longer ships, or one you have from the vendor).  model: as
    model_path() takes it ('project' is not allowed: give the path); note: why, put in
    front of the description; rotate: degrees about z for the model, KiCad's model
    rotation (a stand-in model drawn the other way round).  Returns the written path."""
    from ..libraries import stock_dir
    lib, name = fpid.split(':', 1)
    src = os.path.join(stock_dir('footprints'), lib + '.pretty', name + '.kicad_mod')
    if not os.path.exists(src):
        raise FileNotFoundError(f'{fpid}: no stock footprint at {src}')
    with open(src, encoding='utf-8') as f:
        text = f.read()
    path = model_path(model, name, project_dir=project_dir)
    text, n = re.subn(r'\(model "[^"]*"', lambda m: f'(model "{path}"', text, count=1)
    if n != 1:
        raise ValueError(f'{fpid}: the stock footprint names no 3D model to replace')
    if rotate is not None:
        at = text.index('(model "')
        head, rest = text[:at], text[at:]
        turn = f'(rotate\n\t\t\t(xyz 0 0 {rotate:g})\n\t\t)'
        rest, n = re.subn(r'\(rotate\s*\(xyz [^)]*\)\s*\)', lambda m: turn, rest, count=1)
        if n != 1:                                  # no rotate node: add one
            rest = re.sub(r'\(model "[^"]*"', lambda m: f'{m.group(0)}\n\t\t{turn}', rest,
                          count=1)
        text = head + rest
    text = re.sub(r'\(descr "', lambda m: f'(descr "Stock {fpid}, 3D model replaced'
                  f'{": " + note if note else ""}; ', text, count=1)
    os.makedirs(out, exist_ok=True)
    dst = os.path.join(out, name + '.kicad_mod')
    with open(dst, 'w', encoding='utf-8') as f:
        f.write(text)
    return dst
