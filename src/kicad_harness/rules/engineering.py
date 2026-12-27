"""Optional, sourced requirements on the native design, grouped by due stage."""
import math
import os

from ..pcb.current import OZ_MM
from ..pcb.setup import net_class
from ..sexpr import find, find_all
from .common import Findings, Skip


def assess(ctx, stage, checks):
    rows, missing = [], []
    out = Findings(requirements=rows)
    for req in ctx.p.intent.requirements if ctx.p.intent else ():
        if req.due != stage:
            continue
        row = req.model_dump(mode='json')
        rows.append(row)
        try:
            passed, detail = checks[req.kind](ctx, req, row)
        except ValueError as exc:
            row.update(status='missing', detail=str(exc))
            missing.append(f'{req.id} {exc}')
        else:
            row.update(status='passed' if passed else 'failed', detail=detail)
            if not passed:
                out.append(('error', detail, req.id))
    if not rows:
        raise Skip(f'no requirements declared for {stage}')
    if missing:
        out.measurements.update(status='missing', needs='intent', reason='; '.join(missing))
    return out


def _package(ctx, req, row):
    part = ctx.comps.get(req.ref)
    if not part or part.get('dnp'):
        return False, f'{req.ref} is absent or not populated'
    fp = part.get('footprint')
    margin = req.clearance_mm - req.height_mm
    row.update(footprint=fp, margin_mm=margin)
    return fp in req.allowed and margin >= 0, (
        f'{req.ref} footprint {fp}, allowed {", ".join(req.allowed)}, '
        f'height {req.height_mm:g} mm with {req.clearance_mm:g} mm available')


def _rail(ctx, req, row):
    refs = {ref for ref, *_ in ctx.nets.get(req.net, ())}
    for ref in [req.feed, *req.loads]:
        if ref not in refs or ctx.comps.get(ref, {}).get('dnp', True):
            return False, f'{ref} must be fitted and connected to {req.net}'
    loads = ctx.p.intent.loads
    unknown = set(req.loads) - loads.keys()
    if unknown:
        raise ValueError('declare intent.loads for ' + ', '.join(sorted(unknown)))
    current = math.fsum(loads[ref] for ref in req.loads)
    margin = req.capacity_a - current - req.reserve_a
    row.update(load_a=current, margin_a=margin)
    return margin >= -1e-12, (f'{req.net} needs {current:g} A plus {req.reserve_a:g} A reserve, '
                              f'{req.feed} capacity {req.capacity_a:g} A')


def _positive(value, label):
    try:
        value = float(value)
        if value > 0 and math.isfinite(value):
            return value
    except (TypeError, ValueError):
        pass
    raise ValueError(f'need positive {label}')


def _dimension(layer, key):
    fields = list(find_all(layer, key))
    if len(fields) != 1 or len(fields[0]) < 2:
        raise ValueError(f'need one {key} on {layer[1]} (single ply)')
    return _positive(fields[0][1], key)


def _microstrip(ctx, req, row):
    if req.net not in ctx.nets:
        return False, f'{req.net} missing from schematic'
    if not req.basis or not os.path.isfile(ctx.p.board):
        raise ValueError('need a supplier stack-up basis and board setup')
    stack = find(find(ctx.board_tree, 'setup') or [], 'stackup')
    layers = list(find_all(stack or [], 'layer'))
    if req.layer == 'B.Cu':
        layers.reverse()
    cu = [layer for layer in layers if str(layer[1]).endswith('.Cu')]
    if (len(cu) < 2 or len(cu) % 2 or cu[0][1] != req.layer
            or {layer[1] for layer in cu} != set(ctx.copper.layers)):
        raise ValueError('need the copper stack-up in Board Setup')
    if cu[1][1] != req.reference:
        return False, f'{req.layer} faces {cu[1][1]}, expected {req.reference}'
    gap = layers[layers.index(cu[0]) + 1:layers.index(cu[1])]
    if len(gap) != 1:
        raise ValueError('need a single dielectric to the adjacent reference')
    h, er = _dimension(gap[0], 'thickness'), _dimension(gap[0], 'epsilon_r')
    thickness = [_dimension(layer, 'thickness') for layer in cu]
    if not os.path.isfile(ctx.p.pro):
        raise ValueError('need project net classes')
    cls = net_class(ctx.p.pro, req.net) or {}
    w = _positive(cls.get('track_width'), 'net class width')
    spacing = _positive(cls.get('clearance'), 'net class clearance')
    supplier = ctx.cfg.fab.profile()
    try:
        limits = supplier.board_limits(len(cu), max(thickness) / OZ_MM)
    except ValueError as exc:
        return False, f'supplier capability conflict: {exc}'
    if not {'min_track_width', 'min_clearance'} <= limits.keys():
        raise ValueError('need supplier track and clearance limits')
    row.update(width_mm=w, spacing_mm=spacing, dielectric_mm=h, epsilon_r=er,
               copper_mm=thickness[0], supplier=supplier.name, limits_mm=limits)
    if w < limits['min_track_width'] or spacing < limits['min_clearance']:
        return False, (f'{req.net} width/spacing {w:g}/{spacing:g} mm below supplier minimum '
                       f"{limits['min_track_width']:g}/{limits['min_clearance']:g} mm")
    # Bare external trace, single dielectric, continuous reference plane assumed.
    z = 87 / math.sqrt(er + 1.41) * math.log(5.98 * h / (0.8 * w + thickness[0]))
    if z <= 0 or not math.isfinite(z):
        raise ValueError('geometry outside the microstrip approximation')
    margin = req.target_ohm * req.tolerance - abs(z - req.target_ohm)
    row.update(value=z, margin_ohm=margin)
    return margin >= 0, (f'{req.net} bare microstrip estimate {z:.2f} ohm against '
                         f'{req.target_ohm:g} ohm ±{req.tolerance:.1%}, verify with supplier')


def feasibility(ctx):
    """F4. Decide these constraints before committing to placement."""
    return assess(ctx, 'footprints', dict(package=_package, rail_budget=_rail,
                                          microstrip=_microstrip))
