"""M1's DRC on refilled zones beside the routing checks' DRC (no KiCad: both reports are made
here)."""
from kicad_harness import project
from kicad_harness.rules import checks


def item(uuid, x):
    return {'uuid': uuid, 'pos': {'x': x, 'y': 1.0}, 'description': f'Track {uuid}'}


def violation(kind, *items, severity='warning', excluded=False):
    return {'type': kind, 'severity': severity, 'description': kind, 'items': list(items),
            'excluded': excluded}


def report(*violations, unconnected=0, ignored=()):
    return {'violations': list(violations), 'schematic_parity': [],
            'unconnected_items': [{}] * unconnected,
            'ignored_checks': [{'key': k, 'description': k} for k in ignored]}


def final(tmp_path, saved, filled, stages=None):
    root = tmp_path / 'p'
    if not root.exists():
        project.init(root, 'p')
        (root / 'p.kicad_pcb').write_text('(kicad_pcb (segment (uuid "a")) (segment (uuid "b")))')
    ctx = checks.Context(project.load(root), stages)
    ctx.__dict__.update(drc=saved, drc_filled=filled)
    return [(s, m.split(':')[0]) for s, m, _ in checks.drc_final(ctx)]


def test_drc_final_says_what_the_refill_adds(tmp_path):
    silk = violation('silk_overlap', item('a', 1))
    moved = violation('silk_overlap', item('a', 2))
    short = violation('clearance', item('b', 3), severity='error')
    # the same finding under a UUID that KiCad makes up anew for an item without one
    made_up = [violation('silk_edge_clearance', item(u, 5)) for u in ('x1', 'x2')]
    saved, filled = report(silk, made_up[0]), report(silk, made_up[1])
    assert final(tmp_path, saved, filled) == []
    assert final(tmp_path, saved, filled, ['fab']) == [
        ('warning', 'silk_overlap'), ('warning', 'silk_edge_clearance')]
    assert final(tmp_path, saved, report(silk, silk, moved, short)) == [
        ('warning', 'silk_overlap'), ('warning', 'silk_overlap'), ('error', 'clearance')]


def test_drc_final_coverage_and_open_nets_once(tmp_path):
    off = report(unconnected=2, ignored=['clearance'])
    assert final(tmp_path, off, off) == []
    assert final(tmp_path, off, off, ['fab']) == [
        ('error', 'DRC disabled'), ('error', '2 unrouted connections')]
    assert final(tmp_path, off, report(unconnected=3)) == [('error', '3 unrouted connections')]
