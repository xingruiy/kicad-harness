"""The steps of a placement that need no board API of their own: the spec checked against the
board's parts, automatic placement, reservations, reference texts, and saving with the project
file kept."""
import json
import os

from shapely.geometry import box as shapely_box

from ...schematic import natural
from ..build import PlacementError
from ..outline import inside
from ..placer import Placer, fmt, other, overlap
from ..spec import Fixed
from .driver import kicad


def where_it_stands(part):
    """(u, v, rot, side) of a part's footprint on the board as loaded, to the nanometre
    KiCad keeps, so that placing it there again leaves it where it was."""
    P = kicad()
    q = part.fp.GetPosition()
    return (round(P.ToMM(q.x) - part.origin[0], 6), round(P.ToMM(q.y) - part.origin[1], 6),
            round(part.fp.GetOrientationDegrees(), 6) % 360,
            'bot' if part.fp.IsFlipped() else 'top')


THERMAL_AREA = 'thermal vias: no parts on this side'
ZONE_LAYER = 'User.Comments'        # the zone map (L3)


def same_place(here, f, tol=0.005):
    """Whether a part standing at here = (u, v, rot, side) is where Fixed f puts it."""
    return (abs(here[0] - f.at[0]) <= tol and abs(here[1] - f.at[1]) <= tol
            and abs((here[2] - f.rot + 180) % 360 - 180) <= 0.01 and here[3] == f.side)


def validate_parts(spec, parts, locked_at, base, added, log):
    locked = sorted((r for r in parts if r in locked_at), key=natural)
    for ref in locked:               # locked in KiCad: it stays where it stands (L1)
        f = spec.fixed.get(ref)
        here = where_it_stands(parts[ref])
        if f is not None and f.at is not None and not same_place(here, f):
            raise PlacementError(
                f'{ref} is locked on {os.path.basename(base)} at ({here[0]:g}, {here[1]:g}) '
                f'rot {here[2]:g} {here[3]}, the spec puts it at ({f.at[0]:g}, {f.at[1]:g}) '
                f'rot {f.rot:g} {f.side}: a locked part moves only with the user\'s consent '
                '(they unlock it in KiCad), else take its `at` out of the spec')
        if f is None and spec.group_of(ref):
            spec.fixed[ref] = Fixed()        # a group member: not the placer's to move
    if locked:
        log.append(f'{len(locked)} parts locked in KiCad stay where they stand: '
                   + ' '.join(locked))

    grouped = [m.ref for g in spec.groups for m in g.members]
    dup = sorted({r for r in grouped if grouped.count(r) > 1})
    if dup:
        raise PlacementError(f'in two groups: {dup}')
    missing = sorted(set(parts) - set(grouped) - set(spec.fixed))
    kept = []                        # on the `onto` board, not named: stay where they stand
    if base:
        kept = [r for r in missing if r not in added]
        missing = [r for r in missing if r in added]
        for r in kept:
            spec.fixed[r] = Fixed()
        if kept:
            log.append(f'{len(kept)} parts the spec does not name stay where they stand')
    if missing:
        raise PlacementError(f'not in any group and not fixed: {missing}' +
                             (' (new in the schematic: name them in the spec)' if base else ''))
    extra = sorted(set(grouped) - set(parts))
    if extra:
        raise PlacementError(f'grouped but no footprint: {extra}')
    unknown = sorted(set(spec.fixed) - set(parts))
    if unknown:
        raise PlacementError(f'fixed but no footprint: {unknown}')
    unknown = sorted(set(spec.refresh) - set(parts))
    if unknown:
        raise PlacementError(f'to refresh but no footprint: {unknown}')
    return locked, grouped, kept


def arrange(spec, parts, pinnet, poly, holes, others, locked, kept):
    zones = {r: z.rects for z in spec.zones for r in spec.zone_parts(z)
             if r not in spec.fixed}
    placer = Placer(parts, pinnet, inside=lambda b: inside(poly, b, spec.edge), gap=spec.gap,
                    ic_gap=spec.ic_gap, zones=zones,
                    holes=[(h.at[0], h.at[1], h.kept()) for h in holes],
                    overhang=[r for r, f in spec.fixed.items() if f.overhang] + list(others),
                    no_collide=[r for r, f in spec.fixed.items() if not f.collide],
                    near_mode=spec.placer.near_mode, ground_nets=spec.placer.ground_nets,
                    step=spec.placer.step, reach=spec.placer.reach,
                    rotate_max_pads=spec.placer.rotate_max_pads)
    for r in spec.reserved:
        for rect in r.rects:
            placer.add_keepout(r.side, rect)

    # hand-placed parts, then the keepouts they bring
    for ref, f in spec.fixed.items():
        if f.at is None:
            parts[ref].stay()
        else:
            parts[ref].place(f.at[0], f.at[1], f.rot, f.side)
        if f.lock:
            parts[ref].fp.SetLocked(True)
    owned = []                       # (ref, side, box)
    areas = []                       # the same for copper: no pin comes through either
    for ref, p in others.items():    # mounting holes, logos: their courtyard on both sides
        owned.append((ref, other(p.pos[3]), p.box()))
    for ref, f in spec.fixed.items():
        p = parts[ref]
        far = other(p.pos[3])
        # a via IC's vias, and what a screw's head and washer cover, take the whole courtyard
        whole = ref in spec.via_ics or getattr(p, 'mounting', False)
        if f.far_side == 'courtyard' or (f.far_side == 'auto' and whole):
            owned.append((ref, far, p.box()))
        elif f.far_side == 'auto':
            owned += [(ref, far, b) for b in p.through_keepouts()]
        areas += [(ref, s, b) for s, b in p.copper_rule_areas()]
        for k in f.keepouts:
            owned += [(ref, s, k.rect) for s in (('top', 'bot') if k.side == 'both'
                                                  else (k.side,))]
    owned += areas
    for ref in spec.via_ics:
        if ref not in spec.fixed:
            raise PlacementError(f'{ref}: via ICs must be fixed (placed by hand)')
    for ref, f in spec.fixed.items():
        if not f.collide or ref in kept or ref in locked or f.at is None:
            continue                 # placed in KiCad, where it stands: DRC and L4 judge it
        p = parts[ref]
        why = placer.why(p, p.pos, gap=0)    # by hand: no overlap; `gap` is the placer's
        for o_ref, s, k in owned:
            if o_ref != ref and s == p.pos[3] and overlap(p.box(), k, 0):
                why = f'courtyard {fmt(p.box())} in {o_ref} keepout {fmt(k)}'
        for t in p.through_keepouts(0):
            for o_ref, s, k in areas:
                if o_ref != ref and s != p.pos[3] and overlap(t, k, 0):
                    why = f'far-side pad {fmt(t)} in {o_ref} keepout {fmt(k)}'
        if why != 'free':
            raise PlacementError(f'{ref} (fixed): {why}')
    for _, s, k in owned:
        placer.keepout[s].append(tuple(k))
    for _, s, k in areas:
        placer.no_pads[s].append(tuple(k))

    # everything else, group by group, in list order
    for g in spec.groups:
        anchors = [g.ic] if g.ic else []
        for m in g.members:
            if m.ref not in spec.fixed:
                opts = {'side': m.side}
                if m.near:
                    opts['near'] = [p.split('.', 1) for p in m.near]
                try:
                    placer.auto(parts[m.ref], opts, anchors)
                except RuntimeError as e:
                    raise PlacementError(f'{e} (group {g.name!r})') from e
            anchors.append(m.ref)
    return placer


def draw_reservations(spec, draw, base):
    # reservations, groups, rule areas
    for z in spec.zones if not base else ():
        for rect in z.rects:
            draw.rect(rect, ZONE_LAYER, 0.08)
        draw.text(f'zone {z.name} ({z.kind})', z.rects[0][0] + 0.15, z.rects[0][1] + 0.15,
                  ZONE_LAYER, 0.45)
    for r in spec.reserved if not base else ():
        for rect in r.rects:
            draw.rect(rect, 'Dwgs.User', 0.08)
        rect = r.rects[0]
        draw.text(r.label + ('' if r.side == 'top' else f' [{r.side}]'), rect[0] + 0.15,
                  rect[1] + 0.15, 'Dwgs.User', 0.45)


REF_GAP = 0.15         # mm between a reference's text and the courtyards around it
REF_SLIDE = 0.5        # mm steps a reference slides along a side of its courtyard


def place_references(parts, refs, poly, edge, holes=()):
    """Put the silkscreen Reference of each part in `refs` beside its courtyard, reading
    horizontally: the first spot above, below, right or left of it (then a little further
    out) whose text box lies inside the board (off it, for a part parked off the board),
    clear of every courtyard on its side, of every through-hole pad and mounting hole, of
    the references placed before it and of the references of the parts not in `refs`,
    which stay where they are.
    Where the footprint leaves it (on its own body, a neighbour's pad) DRC reports silk
    over silk and silk clipped by the mask.  Returns the refs with no free spot, whose
    reference stays where the footprint put it."""
    P = kicad()
    side_of = {r: p.pos[3] for r, p in parts.items() if p.pos}
    crt = {s: [p.box() for p in parts.values() if p.pos and p.pos[3] == s]
           for s in ('top', 'bot')}
    through = [b for p in parts.values() if p.pos for b in p.through_keepouts(0.1)]
    drills = [(h.at[0] - h.d / 2 - REF_GAP, h.at[1] - h.d / 2 - REF_GAP,
               h.at[0] + h.d / 2 + REF_GAP, h.at[1] + h.d / 2 + REF_GAP) for h in holes]
    taken = {'top': [], 'bot': []}
    for r, p in parts.items():       # the other parts' references keep their place
        f = p.fp.Reference()
        if r not in refs and p.pos and f.IsVisible() and \
                f.GetLayer() in (P.F_SilkS, P.B_SilkS):
            taken['top' if f.GetLayer() == P.F_SilkS else 'bot'].append(
                p.mm_box(f.GetBoundingBox()))
    stuck = []
    # parts with more pads first (connectors, ICs): a mounting hole's reference has the
    # whole corner to go to, a connector's only the strip beside it
    for ref in sorted(refs, key=lambda r: (-len(parts[r].fp.Pads()), parts[r].box()[1],
                                           parts[r].box()[0])):
        p, side = parts[ref], side_of.get(ref)
        f = p.fp.Reference()
        if side is None or not f.IsVisible() or \
                f.GetLayer() not in (P.F_SilkS, P.B_SilkS):
            continue
        f.SetTextAngle(P.EDA_ANGLE(0, P.DEGREES_T))
        tb = p.mm_box(f.GetBoundingBox())
        w, h = tb[2] - tb[0], tb[3] - tb[1]
        b = p.box()
        cu, cv = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        g = REF_GAP
        # a part parked off the board keeps its reference off it too: beside the part,
        # not across the edge on the board, where it would read as another part's
        parked = not poly.intersects(shapely_box(*b))
        # centred on a side first, then sliding along it (a neighbour or a mounting hole
        # may take the middle of a long connector's side), then a little further out
        su = [s * REF_SLIDE for s in range(int((b[2] - b[0]) / 2 / REF_SLIDE) + 1)]
        sv = [s * REF_SLIDE for s in range(int((b[3] - b[1]) / 2 / REF_SLIDE) + 1)]
        spots = []
        for d in (0, 0.4, 0.8, 1.2):
            for k in range(max(len(su), len(sv))):
                for s in {su[min(k, len(su) - 1)], -su[min(k, len(su) - 1)]}:
                    spots += [(cu + s, b[1] - g - h / 2 - d), (cu + s, b[3] + g + h / 2 + d)]
                for s in {sv[min(k, len(sv) - 1)], -sv[min(k, len(sv) - 1)]}:
                    spots += [(b[2] + g + w / 2 + d, cv + s), (b[0] - g - w / 2 - d, cv + s)]
        for u, v in spots:
            t = (u - w / 2, v - h / 2, u + w / 2, v + h / 2)
            if (not poly.intersects(shapely_box(*t)) if parked else inside(poly, t, edge)) \
                    and not any(
                    overlap(t, o, 0) for o in crt[side] + through + drills + taken[side]):
                f.SetPosition(P.VECTOR2I(P.FromMM(p.origin[0] + u),
                                         P.FromMM(p.origin[1] + v)))
                taken[side].append(t)
                break
        else:
            stuck.append(ref)
    return stuck


def drawing(draw, d):
    if d.kind == 'rect':
        draw.rect(d.rect, d.layer, d.width)
    elif d.kind == 'circle':
        draw.circle(*d.at, d.d, d.layer, d.width)
    elif d.kind == 'segment':
        draw.segment(d.a, d.b, d.layer, d.width)
    elif d.kind == 'text':
        draw.text(d.text, *d.at, d.layer, d.size)
    elif d.kind == 'rounded':
        draw.rounded_outline(*d.rect, d.r, d.layer, d.width)
    elif d.kind == 'polygon':
        for a, b in zip(d.pts, d.pts[1:] + d.pts[:1]):
            draw.segment(a, b, d.layer, d.width)


def save_board(board, out):
    """SaveBoard rewrites the project file next to the board without the schematic's sheet
    list: keep the original and take only the new board settings from it."""
    P = kicad()
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    pro = os.path.splitext(out)[0] + '.kicad_pro'
    old = json.load(open(pro)) if os.path.exists(pro) else None
    P.SaveBoard(out, board)
    if old is None or not os.path.exists(pro):
        return
    new = json.load(open(pro))
    for k, v in new.items():
        if k == 'board' or k not in old:
            old[k] = v
    with open(pro, 'w') as f:
        json.dump(old, f, indent=2)
        f.write('\n')


def placements(b, origin):
    P = kicad()
    out = {}
    for f in b.GetFootprints():
        q = f.GetPosition()
        out[f.GetReference()] = (round(P.ToMM(q.x) - origin[0], 4),
                                 round(P.ToMM(q.y) - origin[1], 4),
                                 round(f.GetOrientationDegrees(), 2) % 360,
                                 'bot' if f.IsFlipped() else 'top')
    return out
