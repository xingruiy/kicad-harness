"""`kh pcb sync` with KiCad 11, on copies of the routed project that tests/test_build.py makes.

KiCad has no command line or IPC call for its Update PCB from Schematic, so its own judgement of
the result stands in for a run of it: the netlist of the schematic against the nets of the pads
as KiCad reads the board, and DRC with schematic parity and library footprints compared."""
import io
import json
import shutil
import sys

import pytest
from boards import ORIGIN, library_drc, part, read_board
from conftest import context, make_kit

from kicad_harness import tools
from kicad_harness.cli import main
from kicad_harness.pcb import ipc
from kicad_harness.pcb._ipc.library import board_text
from kicad_harness.pcb.netlist import netlist
from kicad_harness.project import load_project
from kicad_harness.rules import checks
from kicad_harness.sexpr import exact, find, find_all, parse

pytestmark = pytest.mark.kicad


@pytest.fixture
def root(routed_project, tmp_path):
    return shutil.copytree(routed_project, tmp_path / 'home' / 'demo')


@pytest.fixture
def kh(root, capsys, monkeypatch):
    """`kh pcb sync`, or `kh edit` with a program.  A dry run finds the same (test_sync.py)."""
    def run(program=None):
        monkeypatch.setattr(sys, 'stdin', io.StringIO(program or ''))
        how = ['edit', str(root), '--script', '-'] if program else ['pcb', 'sync', str(root)]
        code = main([*how, '--json'])
        return code, json.loads(capsys.readouterr().out)
    return run


def edit(path, *changes):
    text = path.read_text()
    for old, new, count in changes:
        assert text.count(old) == count, (old, text.count(old))
        text = text.replace(old, new)
    path.write_text(text)


def in_step(root):
    """KiCad's verdict: every pad of the board as it reads it has the schematic's net, and the
    two have the same parts."""
    comps, pins = netlist(str(root / 'demo.kicad_sch'))
    with ipc._board(root / 'demo.kicad_pcb', tools.kicad_command()) as api:
        on_board = {(fp.reference_field.text.value, p.number): p.net.name
                    for fp in api.get_footprints() for p in fp.definition.pads if p.number}
    assert {k: n for k, n in on_board.items() if k[0] in comps} == dict(pins)
    return checks.Context(load_project(root)).drc['schematic_parity']


def copper(root):
    """The board's tracks, vias and zones without their fills."""
    return {find(x, 'uuid')[1]: [n for n in x if not isinstance(n, list)
                                 or n[0] != 'filled_polygon']
            for kind in ('segment', 'arc', 'via', 'zone')
            for x in find_all(read_board(root / 'demo.kicad_pcb'), kind)}


def test_names_of_parts_and_nets(root, kh):
    """A reference and a net renamed in the schematic: applied, with the copper of that net and no
    other changed, and nothing left to do."""
    assert kh()[1]['status'] == 'unchanged'
    old = copper(root)
    edit(root / 'demo.kicad_sch', ('"R1"', '"R7"', 2), ('(label "DIV"', '(label "FB"', 3))
    edit(root / 'kicad-harness.toml', ('"R1"', '"R7"', 1))
    code, r = kh()
    assert (code, r['status']) == (0, 'applied'), r['blockers']
    delta = r['sync']['delta']
    assert [(x['old'], x['new']) for x in delta['reannotated']] == [('R1', 'R7')]
    assert [(n['kind'], n['old'], n['new']) for n in delta['nets']] == [
        ('rename', ['/DIV'], ['/FB'])]
    now = copper(root)
    assert {u for u in old if old[u] != now[u]} == {
        u for u, x in old.items() if find(x, 'net')[1] == '/DIV'} and now.keys() == old.keys()
    assert in_step(root) == [] and kh()[1]['status'] == 'unchanged'


def test_a_split_net_is_reported_and_not_written(root, kh):
    board = root / 'demo.kicad_pcb'
    before = board.read_bytes()
    text = (root / 'demo.kicad_sch').read_text()
    at = text.index('(label "DIV"')                                    # J1.2, the first drawn
    (root / 'demo.kicad_sch').write_text(text[:at] + text[at:].replace('DIV', 'SENSE', 1))
    code, r = kh()
    assert (code, r['status']) == (1, 'needs_repair') and board.read_bytes() == before
    assert [(n['kind'], n['new']) for n in r['sync']['delta']['nets']] == [
        ('split', ['/DIV', '/SENSE'])]
    assert [(s['pad'], s['net']) for s in r['sync']['handoff']['shorts']] == [('J1.2', '/DIV')]
    parity = next(e for e in r['checks']['evidence'] if e['check'] == 'parity')
    assert (parity['status'], parity['after']) == ('ran', 0)


CAPACITOR = '''
from kicad_harness.sexpr import S
def edit(ctx):
    c = ctx.sch.add_symbol('Device:C', beside='U1', value='100n',
                           footprint='parts:C_0805_2012Metric',
                           fields={'Rating': '16 V X7R', 'Package': '0805'})
    ctx.sch.connect(f'{c.ref}.1', 'U1.3')
    ctx.sch.connect(f'{c.ref}.2', 'U1.1')
    left = ctx.pcb.sync().handoff
    assert [p.ref for p in left.place] == [c.ref] and {o.net for o in left.open} == {
        '/VIN', '/GND'}
    assert ctx.pcb.sync().delta.empty
'''
REPAIR = '''
    ctx.footprint(c.ref).move(111.6, 67.6)              # beside C1, in the ground pour
    ctx.add(ctx.board, S('segment', S('start', 110.65, 64.3), S('end', 110.65, 67.6),
                         S('width', 0.4), S('layer', 'F.Cu'), S('net', '/VIN')))
'''


def test_the_added_capacitor(root, kh):
    """Staged in the schematic and on the board in one edit: held back while it is parked, and
    applied when that edit places and routes it."""
    before, old = (root / 'demo.kicad_pcb').read_bytes(), copper(root)
    code, r = kh(program=CAPACITOR)
    assert (code, r['status']) == (1, 'needs_repair'), r['blockers']
    assert (root / 'demo.kicad_pcb').read_bytes() == before
    parity = next(e for e in r['checks']['evidence'] if e['check'] == 'parity')
    assert (parity['status'], parity['after']) == ('ran', 0)
    code, r = kh(program=CAPACITOR + REPAIR)
    assert (code, r['status']) == (0, 'applied'), r['blockers']
    now = copper(root)
    assert {u: now[u] for u in old} == old and len(now) == len(old) + 1
    assert in_step(root) == [] and kh()[1]['status'] == 'unchanged'
    assert not library_drc(root / 'demo.kicad_pcb')['lib_footprint_mismatch']


def test_another_footprint_on_a_routed_board(root, kh):
    """R1 stands turned on the front and R2 on the back: KiCad finds both to be the library's,
    where and as they stood."""
    lib = root / 'library/nested/footprints/parts.pretty'
    name = 'R_0603_1608Metric'
    text = (lib / f'{name}.kicad_mod').read_text()
    (lib / 'R_NEW.kicad_mod').write_text(text.replace(name, 'R_NEW', 1).replace(
        '(attr smd)', '(attr smd)\n\t(fp_line (start -1.2 0.9) (end 0.2 0.9) (stroke (width 0.1) '
        '(type solid)) (layer "F.Fab"))', 1))
    edit(root / 'demo.kicad_sch', (f'"parts:{name}"', '"parts:R_NEW"', 2))
    old, was = copper(root), read_board(root / 'demo.kicad_pcb')
    code, r = kh()
    assert (code, r['status']) == (0, 'applied'), r['blockers']
    assert {(s['ref'], s['new']) for s in r['sync']['delta']['swapped']} == {
        ('R1', 'parts:R_NEW'), ('R2', 'parts:R_NEW')}
    now = read_board(root / 'demo.kicad_pcb')
    for ref in ('R1', 'R2'):
        a, b = part(was, ref), part(now, ref)
        assert b[1] == 'parts:R_NEW'
        for key in ('uuid', 'transform', 'at', 'layer', 'path', 'locked'):
            assert find(a, key) == find(b, key), (ref, key)
        assert {find(p, 'uuid')[1] for p in find_all(a, 'pad')} == {
            find(p, 'uuid')[1] for p in find_all(b, 'pad')}
    assert copper(root) == old and in_step(root) == []
    assert not library_drc(root / 'demo.kicad_pcb')['lib_footprint_mismatch']
    assert kh()[1]['status'] == 'unchanged'


def test_a_board_from_a_sheet_used_twice(tmp_path):
    """Every part of a hierarchy onto an empty board that has a hole of its own: KiCad's parity
    has nothing but the hole's say, and the second sync nothing to do."""
    root = make_kit(tmp_path / 'home' / 'demo')
    x, y = ORIGIN
    hole = parse(f'(footprint "Hole" (layer "F.Cu") (uuid "0d7c2a50-0000-4000-8000-0000000000bb") '
                 f'(at {x + 5} {y + 5}) (property "Reference" "H1" (at 0 0 0) (layer "F.SilkS") '
                 '(uuid "0d7c2a50-0000-4000-8000-0000000000bc") (effects (font (size 1 1)))) '
                 '(attr board_only exclude_from_pos_files exclude_from_bom) '
                 '(pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) '
                 '(layers "*.Cu" "*.Mask") (uuid "0d7c2a50-0000-4000-8000-0000000000bd")))')
    edge = parse(f'(gr_rect (start {x} {y}) (end {x + 60} {y + 40}) (stroke (width 0.1) '
                 '(type solid)) (fill no) (layer "Edge.Cuts") '
                 '(uuid "0d7c2a50-0000-4000-8000-0000000000be"))')
    pcb = root / 'demo.kicad_pcb'
    pcb.write_text(board_text([edge, hole]))
    ctx = context(root)
    done = ctx.pcb.sync()
    assert {a.ref for a in done.delta.added} >= {'R101', 'R201', 'U1', 'U2'}
    assert [k.ref for k in done.delta.kept] == ['H1'] and done.handoff.needed
    ctx.set('R101', 'Value', '2k', scope='all')
    assert ctx.pcb.sync().delta.empty                                  # set() did the board too
    board = ctx.tree(ctx.board)
    assert find(part(board, 'R101'), 'path')[1] != find(part(board, 'R201'), 'path')[1]
    texts = {f: ctx.text(f) for f in ctx.sheets}
    pcb.write_text(exact(board))
    for f, text in texts.items():
        (root / f).write_text(text)
    assert [v for v in in_step(root) if 'H1' not in json.dumps(v)] == []
    assert context(root).pcb.delta().empty
