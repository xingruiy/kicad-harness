"""Design checks and helpers for manufacturing."""
import os
from collections import Counter

from ..sexpr import find, find_all
from .board import (
    drc_coverage,
    drc_items,
    summarize,
)
from .common import (
    Skip,
)


# ------------------------------------------------------------------ manufacturing
def drc_final(ctx):
    """M1: DRC with zones refilled: nothing at all, nothing unrouted.  What the routing checks
    of the same run find on the board as saved (R7, and L2 and L8 for theirs) is not said
    again: only what the refill adds."""
    found, coverage = list(drc_items(ctx.drc_filled)), drc_coverage(ctx.drc_filled)
    n = len(ctx.drc_filled.get('unconnected_items', []))
    if ctx.stages is None or 'routing' in ctx.stages:
        from .checks import file_uuids, violation
        known = file_uuids(ctx.p)
        said = Counter(violation('drc', v, known=known) for v in drc_items(ctx.drc))
        new = []
        for v in found:
            key = violation('drc', v, known=known)
            if said[key]:
                said[key] -= 1
            else:
                new.append(v)
        found = new
        coverage = [c for c in coverage if c not in drc_coverage(ctx.drc)]
        n = n if n > len(ctx.drc.get('unconnected_items', [])) else 0
    out = summarize(v for v in found if not v.get('excluded')) + coverage
    if n:
        out.append(('error', f'{n} unrouted connections', ''))
    return out


def fab_outputs(ctx):
    """M1: the Gerbers in fab.output read back: made from this board (the manifest's hash
    of it), unchanged since (the manifest's
    hashes), every layer, a closed outline, holes inside it, the zip holding the same
    files."""
    from ..pcb import fab, gerber
    pcb = ctx.board
    root = ctx.p.path(ctx.cfg.fab.output)
    d = os.path.join(root, 'gerbers')
    files = sorted(os.path.join(d, f) for f in os.listdir(d) if fab.OUTPUT_EXT.search(f)) \
        if os.path.isdir(d) else []
    if not files:
        return [('error', f'no manufacturing files in {ctx.rel(d)}: run `kh pcb fab`',
                 '', True)]
    out = []
    stem = fab.output_stem(pcb, ctx.cfg.fab.name)
    uploads = [f'{stem}-gerbers.zip']
    if ctx.cfg.fab.assembly:
        uploads += [f'{stem}-bom.csv', f'{stem}-cpl.csv']
    for name in uploads:
        path = os.path.join(root, name)
        if not os.path.isfile(path) or not os.path.getsize(path):
            out.append(('error', f'missing or empty upload: {name}', ctx.rel(root)))
    try:
        m = fab.read_manifest(pcb, root, ctx.cfg.fab.name)
    except ValueError:
        m = None
    if not isinstance(m, dict) or not isinstance(m.get('files'), dict):
        out.append(('error', 'missing or invalid manifest: run `kh pcb fab` again',
                    ctx.rel(root)))
    else:
        expected = set(uploads) | {os.path.relpath(f, root) for f in files}
        unlisted = sorted(expected - m['files'].keys())
        if unlisted:
            out.append(('error', 'files absent from manifest: ' + ', '.join(unlisted),
                        ctx.rel(root)))
        f = ctx.cfg.fab
        house = f.profile()
        settings = fab.order_settings(house, f.assembly, f.part_field, f.exclude,
                                      f.rotation_field, f.sides, ctx.cfg.bom.rating_field)
        out.extend(('error', msg, ctx.rel(root)) for msg in fab.order_errors(m, settings))
        if f.assembly:
            refs = [part['ref'] for part in fab.board_parts(pcb, ctx.board_tree)
                    if not fab.left_out(part, f.exclude)]
            out.extend(('error', msg, ctx.rel(root)) for msg in
                       fab.reference_errors(root, stem, house, f.part_field, refs))
        if m.get('board_sha256') != fab.sha256(pcb):
            out.append(('error', 'the files were made from another version of the board '
                        f'({ctx.rel(fab.manifest_path(pcb, root, ctx.cfg.fab.name))}): '
                        'run `kh pcb fab` '
                        'again', ctx.rel(root)))
        changed = []
        for name, digest in sorted(m['files'].items()):
            path = os.path.realpath(os.path.join(root, name))
            base = os.path.realpath(root)
            if (os.path.commonpath([base, path]) != base or not os.path.isfile(path)
                    or fab.sha256(path) != digest):
                changed.append(name)
        if changed:
            out.append(('error', 'changed or removed since `kh pcb fab` made them: '
                        + ', '.join(changed), ctx.rel(root)))
    layers = gerber.load(files)
    sides = ctx.cfg.fab.sides
    copper = ['F.Cu'] if sides == 'top' else fab.copper_layers(pcb)
    missing = [n for n in fab.fab_layers(pcb, sides=sides) if n not in layers]
    if missing:
        out.append(('error', f'no Gerber for {", ".join(missing)}', ctx.rel(d)))
    extra = sorted(n for n in layers if n.endswith('.Cu') and n not in copper)
    if extra:
        out.append(('error', f'Gerbers for {", ".join(extra)}, which the board does not have',
                    ctx.rel(d)))
    holes = {str(p[2]) for fp in find_all(ctx.board_tree, 'footprint')
             for p in find_all(fp, 'pad') if find(p, 'drill')}
    if find(ctx.board_tree, 'via'):
        holes.add('thru_hole')
    for kind, layer in [('thru_hole', 'Drill.PTH'), ('np_thru_hole', 'Drill.NPTH')]:
        if kind in holes and layer not in layers:
            out.append(('error', f'missing drill file for {layer}', ctx.rel(d)))
    board = gerber.outline(layers['Edge.Cuts']) if 'Edge.Cuts' in layers else None
    if 'Edge.Cuts' in layers and board is None:
        out.append(('error', 'Edge.Cuts is not a closed outline', ctx.rel(d)))
    if board is not None:
        from shapely.geometry import Point
        stray = [(x, y) for n, l in layers.items() if n.startswith('Drill')
                 for x, y, dia in l.hits if not board.contains(Point(x, y))]
        if stray:
            out.append(('error', f'{len(stray)} holes outside the board outline, e.g. at '
                        f'({stray[0][0]:.2f}, {stray[0][1]:.2f})', ctx.rel(d)))
    z = os.path.join(root, uploads[0])
    if os.path.isfile(z):
        import zipfile
        try:
            with zipfile.ZipFile(z) as zf:
                if sorted(zf.namelist()) != sorted(os.path.basename(f) for f in files):
                    out.append(('error', f'{ctx.rel(z)} has different file names', ''))
                else:
                    for path in files:
                        member = zf.getinfo(os.path.basename(path))
                        with open(path, 'rb') as f:
                            if member.file_size != os.path.getsize(path) or \
                                    zf.read(member) != f.read():
                                out.append(('error', f'ZIP differs from {ctx.rel(path)}',
                                            ctx.rel(z)))
        except (zipfile.BadZipFile, RuntimeError, OSError) as e:
            out.append(('error', f'cannot read upload ZIP: {e}', ctx.rel(z)))
    return out


def fab_parts(ctx):
    """M1: every part the house places has a part number; the rest is listed."""
    from ..pcb import fab
    f = ctx.cfg.fab
    if not f.assembly:
        raise Skip('fab.assembly is false: the house places no parts')
    _, left, out = fab.check_parts(fab.board_parts(ctx.board), f.exclude, f.part_field,
                                   f.profile())
    if left:
        out.append(('info', 'not placed by the house: ' + ', '.join(f'{r} ({w})'
                                                                   for r, w in left), ''))
    return out


def _population(ctx, req, row):
    from ..pcb.fab import board_parts, left_out
    parts = board_parts(ctx.board, ctx.board_tree)
    issues = []
    for ref in req.fitted + req.omitted:
        matches = [p for p in parts if p['ref'] == ref]
        if len(matches) != 1 or ref not in ctx.comps:
            issues.append(f'{ref} needs one board and schematic reference')
            continue
        why = left_out(matches[0], ctx.cfg.fab.exclude)
        omit = ref in req.omitted
        if omit != bool(ctx.comps[ref]['dnp']) or omit != bool(why):
            issues.append(f"{ref} expected {'omitted' if omit else 'fitted'}, "
                          f"schematic {'DNP' if ctx.comps[ref]['dnp'] else 'fitted'}, "
                          f"assembly {why or 'fitted'}")
    return not issues, f"{req.variant} " + (', '.join(issues) or 'matches declared population')


def assembly_variant(ctx):
    from .engineering import assess
    return assess(ctx, 'fab', dict(assembly=_population))
