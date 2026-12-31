"""Integration tests against KiCad 11 on the demo fixture (pytest -m kicad)."""
import io
import json
import math
import os
import re
import shutil
from pathlib import Path

import pytest
from boards import (
    ORIGIN,
    add_part,
    edit_board,
    field,
    footprints,
    kicad_groups,
    library_drc,
    library_part,
    move,
    page,
    part,
    read_board,
    set_field,
    write_board,
)
from conftest import FIXTURES
from generate import main as generate

from kicad_harness import rules, schematic, tools
from kicad_harness.cli import main
from kicad_harness.footprint import dual_pins, exposed_pad, footprint
from kicad_harness.sexpr import S, Sym, find, find_all

pytestmark = pytest.mark.kicad


def drawer(session, path):
    from kicad_harness.pcb._ipc.drawing import Drawer
    return Drawer(session.LoadBoard(path))


def rect(bb):
    """A KiCad box as a shapely one."""
    from shapely.geometry import box
    return box(bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())


def sch(demo):
    return str(demo / 'demo.kicad_sch')


def fab_found(demo, name):
    """[(severity, message, where)] of one of M1's checkers on the demo."""
    from kicad_harness.project import load
    from kicad_harness.rules import checks
    return getattr(checks, name)(checks.Context(load(str(demo)), ['fab']))


def test_schematic(demo, tmp_path):
    nets, comps = schematic.export(sch(demo))
    assert set(comps) == {'J1', 'U1', 'C1', 'C2', 'R1', 'R2'}
    assert sorted(r for r, _, _ in nets['/DIV']) == ['J1', 'R1', 'R2']
    r = schematic.check(sch(demo))
    assert r.ok, r.text()
    out = schematic.render(sch(demo), str(tmp_path / 'svg'))
    assert [os.path.basename(p) for p in out] == ['demo.svg']
    schematic.bom_md([('Demo', comps)], str(tmp_path / 'bom.md'), 'Demo BOM')
    assert '| R1 | 10k | 1/10 W 1% | 0603 |' in open(tmp_path / 'bom.md').read()
    names = schematic.pin_names(sch(demo), 'U1')
    assert names['3'] == 'VI'
    assert ('3', 'VI', '', 'VIN') in schematic.pinmap(nets, 'U1', names)


def test_bom_rule_violation(demo):
    path = sch(demo)
    text = open(path).read().replace('"1/10 W 1%"', '""', 1)
    open(path, 'w').write(text)
    r = schematic.check(path)
    assert not r.ok and any('has no rating' in e for e in r.errors)


def l2(rep):
    """The parts that L2 finds fault with."""
    return [f.where for f in rep.findings if f.rule == 'L2']


def test_check_and_place(demo, capsys):
    rep = rules.check(str(demo), stages=['process', 'schematic', 'footprints'])
    assert rep.ok(), rep.text()
    rep = rules.check(str(demo))
    assert 'S3' in rep.ran and 'L2' not in rep.ran          # no board yet: no pass either
    assert not rep.ok() and rep.missing['L2'] == 'board'
    assert generate(['place', demo / 'gen' / 'placement.yaml']) == 0
    res = json.loads(capsys.readouterr().out)
    assert res['parts']['U1'] == dict(u=18.0, v=12.0, rot=0, side='top')
    assert res['parts']['R2']['side'] == 'bot'
    pcb = res['output']
    assert os.path.exists(pcb)
    # the board passes the placement checks
    from kicad_harness.project import load
    p = load(str(demo))
    os.replace(pcb, p.board)
    # pads take their pin function and type, as Update PCB from Schematic gives them
    from kicad_harness.pcb.routes import Copper
    pins = {(q.ref, q.num): (q.pinfunction, q.pintype) for q in Copper.read(p.board).pads}
    assert pins[('U1', '3')][0].startswith('VI') and pins[('U1', '3')][1] == 'power_in'
    assert pins[('U1', '2')][1] == 'power_out'
    rep = rules.check(str(demo), 'placement')
    assert 'L2' in rep.ran and not rep.count('error'), rep.text()
    assert l2(rep) == [], rep.text()
    # C1 dragged away from U1 pin 3 in KiCad: L2 says so
    with edit_board(p.board) as tree:
        move(part(tree, 'C1'), 108, 72)
    rep = rules.check(str(demo), 'placement')
    assert l2(rep) == ['C1'], rep.text()
    # pictures of it
    assert main(['pcb', 'plot', p.board, '--layers', 'F.Cu,Edge.Cuts', '-o',
                 str(demo / 'docs' / 'top.png')]) == 0
    capsys.readouterr()
    layout_compare(demo, 'U1 LDO', capsys)
    # an exposed pad's paste windows are pads without copper
    with edit_board(p.board) as tree:
        part(tree, 'U1').append(S('pad', '', Sym('smd'), Sym('rect'), S('at', 0, 0),
                                  S('size', 1, 1), S('layers', 'F.Paste')))
    layout_compare(demo, 'U1 LDO', capsys)


def layout_compare(demo, group, capsys):
    """`kh pcb layout-compare` of a group of the demo's [intent], its figure on standard input."""
    figure = dict(pdf='datasheets/figure.pdf', page=1, crop=[0.1, 0.1, 0.9, 0.9], caption='test')
    out = demo / 'docs' / 'layout'
    before = {p for p in demo.rglob('*') if p.is_file()}
    with pytest.MonkeyPatch.context() as m:
        m.setattr('sys.stdin', io.StringIO(json.dumps(dict(figures={group: figure}))))
        code = main(['pcb', 'layout-compare', str(demo), '--figures', '-', '-o', str(out),
                     '--json'])
    res = json.loads(capsys.readouterr().out)
    assert (code, res) == (0, dict(written=[str(out / '1_U1.png')]))
    made = {p for p in demo.rglob('*') if p.is_file()} - before
    assert {p for p in made if p.suffix != '.kicad_prl'} <= {out / '1_U1.png'}


def test_layout_compare_names_the_groups_it_has(demo, capsys, monkeypatch):
    assert generate(['place', demo / 'gen' / 'placement.yaml', '--out',
                     demo / 'demo.kicad_pcb']) == 0
    capsys.readouterr()
    monkeypatch.setattr('sys.stdin', io.StringIO(
        '{figures: {U9: {pdf: x.pdf, page: 1, crop: [0, 0, 1, 1], caption: x}}}'))
    assert main(['pcb', 'layout-compare', str(demo), '--figures', '-', '-o', 'x', '--json']) == 1
    message = json.loads(capsys.readouterr().out)['message']
    assert "no group 'U9'" in message and "'U1 LDO'" in message


def test_place_puts_references_clear_of_silk_and_pads(demo, capsys):
    from kicad_harness.pcb.build import drc_report
    assert generate(['place', demo / 'gen' / 'placement.yaml']) == 0
    pcb = json.loads(capsys.readouterr().out)['output']
    silk = [v for v in drc_report(pcb)['violations']
            if v['type'].startswith('silk') and 'Reference field' in json.dumps(v)]
    assert silk == []


def test_place_keeps_a_parked_parts_reference_off_the_board(demo, capsys, session):
    """A part fixed off the board (parked until it is placed by hand) gets its reference
    beside it, off the board: not across the edge, where it would label another part."""
    import yaml

    from kicad_harness.pcb._ipc.placement import Placed
    spec = demo / 'gen' / 'placement.yaml'
    d = yaml.safe_load(spec.read_text())
    # its courtyard (3.6 mm wide) ends 0.3 mm short of the edge: a spot beside it on the
    # right reaches onto the board
    d['fixed']['J1'] = {'at': [-2.1, 10.0], 'rot': 0, 'collide': False}
    spec.write_text(yaml.safe_dump(d))
    assert generate(['place', spec]) == 0
    pcb = json.loads(capsys.readouterr().out)['output']
    b = session.LoadBoard(pcb)
    fp = Placed(b, b.FindFootprintByReference('J1').raw)
    edge = ORIGIN[0]
    crt = fp.GetCourtyard(session.F_CrtYd).BBox()
    assert session.ToMM(crt.GetRight()) < edge             # parked: wholly off the board
    assert session.ToMM(fp.Reference().GetBoundingBox().GetRight()) < edge


def test_fp_compare(demo, capsys):
    lib = str(demo / 'library' / 'demo.pretty')
    pads = dual_pins(4, 1.27, 5.4, 1.55, 0.6)
    footprint('Demo_SOIC-8', 'SOIC-8 test', 'SOIC-8', 3.9, 4.9, pads, out=lib, generator='t')
    assert main(['fp', 'compare', str(demo / 'gen' / 'fp_compare.yaml'), '--json']) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out['written']) == 1 and os.path.exists(out['written'][0])
    rep = rules.check(str(demo), 'footprints')
    assert {'F2', 'F3'} <= set(rep.ran) and not rep.count('error'), rep.text()


def test_fp_compare_stock_footprint_without_project_library(tmp_path, capsys):
    (tmp_path / 'gen').mkdir()
    spec = tmp_path / 'gen' / 'fp_compare.yaml'
    spec.write_text('library: ../library/none.pretty\noutput: ../docs/footprints\n'
                    'footprints:\n  - {name: "Resistor_SMD:R_0603_1608Metric", '
                    'title: R 0603, source: stock}\n')
    assert main(['fp', 'compare', str(spec), '--json']) == 0
    out = json.loads(capsys.readouterr().out)
    assert [os.path.basename(p) for p in out['written']] == [
        '1_Resistor_SMD_R_0603_1608Metric.png'] and out['unlisted'] == []
    assert os.path.exists(out['written'][0])


def test_fp_compare_measures_round_pads_by_size(tmp_path, session):
    """Round and oval pads read their size, not their polygon's (0.4 read 0.397)."""
    from kicad_harness.footprint import Pad
    from kicad_harness.pcb._shared.footprint import summary
    lib = str(tmp_path / 'demo.pretty')
    pads = [Pad(str(i + 1), 2.0 * i, 0, 0.4, 0.4, radius=None) for i in range(3)]  # round
    pads += [Pad('9', 1.0, 3.0, 1.0, 2.1, kind='tht', drill=(0.6, 1.7))]           # oval
    footprint('Demo_Round', 'round pads', 'test', 6, 6, pads, out=lib, generator='t')
    lines = summary(session.FootprintLoad(lib, 'Demo_Round'), 'board')
    assert lines[0].startswith('3x 0.4 x 0.4;') and '1x 1 x 2.1' in lines, lines


def test_thermal_via_rule(demo):
    lib = str(demo / 'library' / 'demo.pretty')
    pads = dual_pins(4, 1.27, 5.4, 1.55, 0.6)
    pads += exposed_pad('9', 2.4, 3.1, [(0, -0.6), (0, 0.6)], [], via_drill=0.2, via_pad=0.4)
    footprint('Demo_SOIC-8-1EP', 'SOIC-8 EP test', 'SOIC-8', 3.9, 4.9, pads, out=lib,
              generator='t')
    rep = rules.check(str(demo), 'footprints')
    assert any(f.rule == 'F3' and 'project uses 0.3 / 0.5' in f.message for f in rep.findings)


def test_place_all_fixed_and_wire_pad_edge(demo, capsys):
    """No groups when every part is fixed; F3 measures a rect wire pad by its long side."""
    import yaml

    from kicad_harness.footprint import Pad, connector
    from kicad_harness.project import load
    from kicad_harness.rules import checks
    path = demo / 'gen' / 'placement.yaml'
    s = yaml.safe_load(open(path))
    del s['groups']
    s['fixed'].update({'C1': {'at': [12, 5]}, 'C2': {'at': [24, 5]}, 'R1': {'at': [12, 20]},
                       'R2': {'at': [24, 20], 'side': 'bot'}})
    yaml.safe_dump(s, open(path, 'w'))
    assert generate(['place', path]) == 0
    p = load(str(demo))
    os.replace(json.loads(capsys.readouterr().out)['output'], p.board)
    # a 1 x 3 mm surface wire pad, centre 1.6 mm from the top edge: 0.1 mm of clearance
    lib = str(demo / 'library' / 'demo.pretty')
    connector('WirePads_1x01_Test', 'test', 'wire', [Pad('1', 0, 0, 1, 3)], [],
              [(-1, -2), (1, -2), (1, 2), (-1, 2)], 0.5, out=lib, generator='t')
    with edit_board(p.board) as tree:
        add_part(tree, library_part(Path(lib) / 'WirePads_1x01_Test.kicad_mod', 'W1',
                                    (110, 51.6)))
    found = checks.wire_pad_edges(checks.Context(p), {'WirePads_1x01_Test'}, 0.5)
    assert [m for _, m, _ in found] == [
        'W1 pad 1: copper 0.10 mm from the board edge (>= 0.5)']


def build_hierarchy(folder):
    """Root with a connector and two copies of a channel sheet; each channel holds a nested
    filter sheet.  Parts are rotated and mirrored, nets joined by labels at the pin ends."""
    from kicad_harness.sheet import Schematic
    s = Schematic.new(str(folder / 'top.kicad_sch'))
    j = s.root.place('Connector_Generic:Conn_01x02', (25.4, 50.8), ref='J1', value='In')
    s.root.label('SIG', j.pins['1'])
    s.root.power('power:GND', j.pins['2'])
    s.root.power('power:PWR_FLAG', j.pins['2'])
    for k, name in enumerate(('Ch1', 'Ch2')):
        ch = s.root.sheet(name, 'channel.kicad_sch', (50.8 + 38.1 * k, 38.1), (25.4, 15.24),
                          pins=[('IN', 'input')])
        s.root.label('SIG', s.root.sheet_pins[name]['IN'], rot=180)
    r = ch.place('Device:R', (50.8, 50.8), ref={'Ch1': 'R101', 'Ch2': 'R201'}, rot=90,
                 value='10k')
    ch.label('IN', r.pins['1'], rot=180, kind='hierarchical', shape='input')
    ch.label('MID', r.pins['2'])
    c = ch.place('Device:C', (76.2, 60.96), ref={'Ch1': 'C101', 'Ch2': 'C201'}, mirror='x',
                 value='100n')
    ch.label('MID', c.pins['1'])
    ch.power('power:GND', c.pins['2'])
    f = ch.sheet('Filter', 'filter.kicad_sch', (101.6, 38.1), (20.32, 10.16), pins=['MID'])
    ch.label('MID', ch.sheet_pins['Filter']['MID'], rot=180)
    c = f.place('Device:C', (50.8, 50.8), ref={'Ch1/Filter': 'C111', 'Ch2/Filter': 'C211'},
                rot=180, value='1n')
    f.label('MID', c.pins['1'], kind='hierarchical')
    f.power('power:GND', c.pins['2'], rot=180)
    s.save()
    return s.path


def test_sheet_builder_hierarchy(tmp_path):
    sch = build_hierarchy(tmp_path)
    nets, comps = schematic.export(sch)
    assert set(comps) == {'J1', 'R101', 'R201', 'C101', 'C201', 'C111', 'C211'}
    groups = {frozenset(f'{r}.{p}' for r, p, _ in nodes) for nodes in nets.values()}
    assert {'J1.1', 'R101.1', 'R201.1'} in groups
    assert {'R101.2', 'C101.1', 'C111.1'} in groups and {'R201.2', 'C201.1', 'C211.1'} in groups
    assert {'J1.2', 'C101.2', 'C111.2', 'C201.2', 'C211.2'} in groups
    assert not schematic.erc(sch).get('error'), schematic.erc(sch)
    out = schematic.render(sch, str(tmp_path / 'svg'))
    assert sorted(os.path.basename(p) for p in out) == [
        'channel-Ch1.svg', 'channel-Ch2.svg', 'filter-Ch1-Filter.svg', 'filter-Ch2-Filter.svg',
        'top.svg']
    from kicad_harness.project import load
    from kicad_harness.rules import checks
    ctx = checks.Context(load(sch))
    assert checks.stock_symbols(ctx) == [] and checks.connector_symbols(ctx) == []


def number_parts(board):
    """An LCSC number on every footprint of the board file."""
    with edit_board(board) as tree:
        for k, fp in enumerate(find_all(tree, 'footprint')):
            set_field(fp, 'LCSC', f'C{1000 + k}')


def test_fab(demo, capsys):
    """pcb fab on the placed demo board: files, part numbers, the fab checks, Gerber plots."""
    from kicad_harness.project import load
    assert generate(['place', demo / 'gen' / 'placement.yaml']) == 0
    p = load(str(demo))
    os.replace(json.loads(capsys.readouterr().out)['output'], p.board)
    assert main(['pcb', 'fab', str(demo), '--house', 'jlcpcb', '--exclude', 'J1', '--json']) == 1
    res = json.loads(capsys.readouterr().out)
    assert res['placed'] == ['C1', 'C2', 'R1', 'R2', 'U1']
    assert res['left_out'] == [dict(ref='J1', why='fab.exclude')]
    assert res['findings'][0]['message'] == 'no LCSC part number: C1, C2, R1, R2, U1'
    assert res['stopped'] and res['files'] == [] and len(res['problems']) == 5
    fab_dir = demo / 'fab'
    assert not (fab_dir / 'gerbers').exists()           # the order would fail: nothing made
    assert main(['pcb', 'fab', str(demo), '--house', 'jlcpcb', '--exclude', 'J1',
                 '--force', '--json']) == 1
    assert not json.loads(capsys.readouterr().out)['stopped']
    names = sorted(os.listdir(fab_dir / 'gerbers'))
    assert 'demo-F_Cu.gtl' in names and 'demo-Edge_Cuts.gm1' in names and \
        'demo-PTH.drl' in names and not any(n.endswith('.gbrjob') for n in names)
    rep = rules.check(str(demo), 'fab')
    # CLI-only exclusions must be reconciled with the project before release.
    issues = str(fab_found(demo, 'fab_outputs'))
    assert 'setting exclude' in issues and 'bom references' in issues and 'cpl references' in issues
    assert any(sev == 'error' for sev, _, _ in fab_found(demo, 'fab_parts'))
    assert any(f.rule == 'M1' and 'unrouted' in f.message for f in rep.findings)

    number_parts(p.board)                           # numbers on the board: fab passes
    rep = rules.check(str(demo), 'fab')
    assert any(f.rule == 'M1' and 'another version of the board' in f.message
               for f in rep.findings), rep.text()
    assert main(['pcb', 'fab', str(demo), '--house', 'jlcpcb', '--json']) == 0
    res = json.loads(capsys.readouterr().out)
    assert {os.path.basename(f) for f in res['files']} >= {
        'demo-gerbers.zip', 'demo-bom.csv', 'demo-cpl.csv', 'demo-top.png', 'demo-bottom.png'}
    assert sorted(res['uploads']) == ['bom', 'cpl', 'gerbers']
    cpl = open(fab_dir / 'demo-cpl.csv').read().splitlines()
    assert cpl[0] == 'Designator,Mid X,Mid Y,Layer,Rotation' and len(cpl) == 7
    assert 'R2,113.6100mm,-59.1200mm,Bottom,0' in cpl     # placed with gap 0.25, ic_gap 0.5
    rep = rules.check(str(demo), 'fab')
    assert not [x for name in ('fab_outputs', 'fab_parts') for x in fab_found(demo, name)
                if x[0] != 'info'], rep.text()
    assert main(['pcb', 'plot', str(fab_dir / 'demo-gerbers.zip'), '--side', 'bottom', '-o',
                 str(demo / 'docs' / 'bottom.png'), '--json']) == 0
    assert 'Drill.PTH' in json.loads(capsys.readouterr().out)['layers']
    config = demo / 'kicad-harness.toml'
    original = config.read_text()
    config.write_text(original.replace('exclude = []', 'exclude = ["J1"]'))
    issues = str(fab_found(demo, 'fab_outputs'))
    assert 'setting exclude' in issues and 'bom references' in issues and 'cpl references' in issues
    config.write_text(original)
    # Same names, different copper. Even a refreshed manifest must not hide this.
    from kicad_harness.pcb import fab
    upload = fab_dir / 'demo-gerbers.zip'
    import zipfile
    with zipfile.ZipFile(upload, 'w') as archive:
        for f in (fab_dir / 'gerbers').iterdir():
            archive.writestr(f.name, b'wrong' if f.suffix == '.gtl' else f.read_bytes())
    manifest = fab_dir / 'demo-manifest.json'
    data = json.loads(manifest.read_text())
    data['files'][upload.name] = fab.sha256(upload)
    manifest.write_text(json.dumps(data))
    assert any('ZIP differs' in m for _, m, _ in fab_found(demo, 'fab_outputs'))
    upload.unlink()
    manifest.unlink()
    (fab_dir / 'demo-cpl.csv').unlink()
    messages = str(fab_found(demo, 'fab_outputs'))
    assert all(x in messages for x in ('invalid manifest', upload.name, 'demo-cpl.csv'))
    assert main(['pcb', 'plot', str(fab_dir / 'gerbers'), '--layers', 'F.Cu,Edge.Cuts', '-o',
                 str(demo / 'docs' / 'cu.png')]) == 0


def test_fab_zone_fills_and_verify(demo, capsys, session):
    """pcb fab plots the zone fills as saved, stops when they are out of date, and
    --verify tells whether the fab folder is what the board makes."""
    from kicad_harness.project import load
    assert generate(['place', demo / 'gen' / 'placement.yaml']) == 0
    p = load(str(demo))
    os.replace(json.loads(capsys.readouterr().out)['output'], p.board)
    number_parts(p.board)
    d = drawer(session, p.board)
    d.zone([(0, 0), (40, 0), (40, 25), (0, 25)], '/GND', 'B.Cu', solid=False)
    assert d.fill() == 1
    session.SaveBoard(p.board, d.board)

    config = demo / 'kicad-harness.toml'
    config.write_text(config.read_text().replace('exclude = []', 'exclude = ["J1"]'))
    fab_args = ['pcb', 'fab', str(demo), '--no-preview', '--json']
    assert main(fab_args) == 0
    res = json.loads(capsys.readouterr().out)
    assert any(f.endswith('demo-manifest.json') for f in res['files'])
    m = json.loads((demo / 'fab' / 'demo-manifest.json').read_text())
    assert m['kicad'] == '.'.join(map(str, tools.kicad_version()))
    assert 'gerbers/demo-B_Cu.gbl' in m['files']
    assert main([*fab_args, '--verify']) == 0
    res = json.loads(capsys.readouterr().out)
    assert res['ok'] and {f['status'] for f in res['files']} == {'same'}, res
    rep = rules.check(str(demo), 'fab')
    assert not [x for x in fab_found(demo, 'fab_outputs') if x[0] == 'error'], rep.text()

    (demo / 'fab' / 'demo-cpl.csv').write_text('edited\n')
    rep = rules.check(str(demo), 'fab')
    assert any(f.rule == 'M1' and 'changed or removed since' in f.message
               and 'demo-cpl.csv' in f.message for f in rep.findings), rep.text()
    assert main([*fab_args, '--verify']) == 1
    res = json.loads(capsys.readouterr().out)
    assert dict((f['path'], f['status']) for f in res['files'])['demo-cpl.csv'] == 'differs'

    with edit_board(p.board) as tree:               # saved without its fill: stale
        for z in find_all(tree, 'zone'):
            if find(z, 'filled_polygon'):
                z[:] = [x for x in z if not isinstance(x, list) or x[0] != 'filled_polygon']
                fill = find(z, 'fill')              # (fill yes ...): no longer
                fill[1:] = [x for x in fill[1:] if isinstance(x, list)]
    before = (demo / 'fab' / 'gerbers' / 'demo-B_Cu.gbl').read_bytes()
    assert main(fab_args) == 1
    res = json.loads(capsys.readouterr().out)
    assert res['stopped'] and res['files'] == []
    assert any(f['message'].startswith('B.Cu: the zone fills saved in the board are out of '
                                       'date') for f in res['findings']), res['findings']
    assert (demo / 'fab' / 'gerbers' / 'demo-B_Cu.gbl').read_bytes() == before


def test_erc_names_the_file_of_each_item(tmp_path):
    from kicad_harness.sheet import Schematic
    sch = build_hierarchy(tmp_path)
    s = Schematic.open(sch)
    s.files['filter.kicad_sch'].wire((30.48, 30.48), (40.64, 30.48))    # a loose wire
    s.save()
    warnings = schematic.erc(sch).get('warning', [])
    assert any('unconnected_wire_endpoint' in w and 'filter.kicad_sch at (' in w
               for w in warnings), warnings


def test_drawer_text_mirrored_on_the_back(tmp_path, session):
    """Text on a back layer reads from the back (mirrored, as KiCad places it there)."""
    out = write_board(tmp_path / 't.kicad_pcb', (20, 10))
    d = drawer(session, out)
    d.text('TOP', 2, 2, 'F.SilkS', 1.0)
    d.text('BACK', 2, 6, 'B.SilkS', 1.0)
    session.SaveBoard(out, d.board)
    mirrored = {t[1]: 'mirror' in (find(find(t, 'effects'), 'justify') or [])
                for t in find_all(read_board(out), 'gr_text')}
    assert mirrored == {'TOP': False, 'BACK': True}


def stock_part(fpid, ref, at, rot=0, nets=None):
    """A stock footprint at (u, v) on a write_board() board."""
    from kicad_harness.pcb.parts import stock_footprints
    lib, name = fpid.split(':')
    return library_part(Path(stock_footprints()) / f'{lib}.pretty' / f'{name}.kicad_mod', ref,
                        page(*at), rot, nets)


def test_drawer_copper(tmp_path, session):
    """What a Drawer draws, and the route stamp on it: opening, filling and saving the board
    again leaves the stamp good, an edit doesn't."""
    from kicad_harness.pcb._ipc.routing import signature
    out = write_board(tmp_path / 'c.kicad_pcb', (20, 10), [
        stock_part('Resistor_SMD:R_0603_1608Metric', 'R1', (15, 7),
                   nets={'1': 'VIN', '2': 'GND'})], layers=4)
    d = drawer(session, out)
    assert len(d.track([(1, 1), (5, 1), (5, 4)], 'VIN', 0.5)) == 2
    v = d.via((5, 4), 'VIN')
    assert d.uv(v.GetPosition()) == pytest.approx((5, 4))
    d.via((10, 7), 'GND')                    # joins the pours to R1.2, so none is an island
    d.zone([(0.5, 5), (19.5, 5), (19.5, 9.5), (0.5, 9.5)], 'GND', ['F.Cu', 'B.Cu'], name='gnd')
    d.zone([(0.5, 0.5), (19.5, 0.5), (19.5, 9.5), (0.5, 9.5)], 'GND', 'In1.Cu', solid=False)
    assert d.fill() == 2
    with pytest.raises(KeyError):
        d.net('NOPE')
    session.SaveBoard(out, d.board)
    tree = read_board(out)
    original = signature(tree)
    assert [len(find_all(tree, kind)) for kind in ('segment', 'via', 'zone')] == [2, 2, 2]
    assert all(find(z, 'filled_polygon') for z in find_all(tree, 'zone'))
    again = drawer(session, out)
    assert again.fill() == 2
    session.SaveBoard(out, again.board)
    tree = read_board(out)
    assert signature(tree) == original
    find(find(find(tree, 'zone'), 'connect_pads'), 'clearance')[1] += 0.01
    assert signature(tree) != original


def test_an_outline_is_closed_when_kicad_says_so(tmp_path, session):
    """The outline as the checks read it, from the board and from its Gerber (M1), and what KiCad's
    DRC says of it: made from a DXF whose arcs end beside its lines, and with a gap a little under
    and a little over what KiCad joins."""
    from test_outline import slot

    from kicad_harness.pcb import gerber
    from kicad_harness.rules.board import board_outline

    def gap(mm):
        sides = [((0, 0), (20 - mm, 0)), ((20, 0), (20, 10)), ((20, 10), (0, 10)),
                 ((0, 10), (0, 0))]
        return lambda d: [d.segment(a, b, 'Edge.Cuts') for a, b in sides]
    for name, draw, closed in (('dxf', lambda d: d.dxf_outline(slot(tmp_path)[0]), True),
                               ('under', gap(0.0099), True), ('over', gap(0.0101), False)):
        board = tmp_path / f'{name}.kicad_pcb'
        d = drawer(session, write_board(board, None))
        draw(d)
        session.SaveBoard(board, d.board)
        tools.kicad_cli('pcb', 'export', 'gerbers', '--layers', 'Edge.Cuts', '-o',
                        f'{tmp_path / name}{os.sep}', board)
        made = gerber.outline(gerber.load(str(tmp_path / name))['Edge.Cuts'])
        assert (library_drc(board)['invalid_outline'] == 0) == closed, name
        assert (made is not None) == closed, name
        assert (board_outline(read_board(board)) is not None) == closed, name


def test_a_zones_region_drawn_by_a_hook(tmp_path, session):
    """skill/api.md: the rule area that gives a zone of [intent] its region keeps nothing out,
    and the checks find it by its name."""
    from kicad_harness.pcb.routes import Copper
    out = write_board(tmp_path / 'z.kicad_pcb', (20, 10), [])
    d = drawer(session, out)
    d.rule_area([(2, 1), (12, 1), (12, 8), (2, 8)], 'buck', 'F.Cu', footprints=False)
    session.SaveBoard(out, d.board)
    keepout = find(find(read_board(out), 'zone'), 'keepout')
    assert {k[1] for k in keepout[1:]} == {'allowed'} and len(keepout) == 6
    area, = [z for z in Copper.read(str(out)).zones if z.rule_area]
    assert area.name == 'buck' and area.outline.area == pytest.approx(70)


def test_place_onto_board_edited_in_kicad(demo, capsys, session):
    """`onto`: parts placed into a board edited in KiCad, which keeps its own edits; a part
    new in the schematic is added, a part placed by hand stays, re-running changes nothing."""
    import yaml

    from kicad_harness.pcb._ipc.placement import uid, ungroup
    from kicad_harness.pcb.build import positions
    from kicad_harness.pcb.routes import Copper
    from kicad_harness.project import load
    from kicad_harness.rules.placement import board_parts
    from kicad_harness.sexpr import parse
    spec = demo / 'gen' / 'placement.yaml'
    assert generate(['place', spec]) == 0
    p = load(str(demo))
    os.replace(json.loads(capsys.readouterr().out)['output'], p.board)
    r2 = positions(p.board)['R2']        # bottom, right of U1: the hole's far side covers it
    with edit_board(p.board) as tree:                      # edits made in KiCad
        back = next(x for x in find(tree, 'layers')[1:] if x[1] == 'B.Cu')
        back.append('Bottom_GND')
        tree.append(parse('(gr_text "hand edit" (at 105 70 0) (layer "F.SilkS") '
                          '(uuid "0d7c2a50-0000-4000-8000-00000000000a") '
                          '(effects (font (size 1 1) (thickness 0.15))))'))
        move(part(tree, 'J1'), 103, 64)
        c2 = part(tree, 'C2')                              # new in the schematic
        ungroup(tree, {uid(c2)})
        tree.remove(c2)
    d = drawer(session, p.board)                           # a GND pour filled in KiCad
    d.zone([(0, 0), (40, 0), (40, 25), (0, 25)], '/GND', 'B.Cu', solid=False)
    assert d.fill() == 1
    session.SaveBoard(p.board, d.board)
    with edit_board(p.board) as tree:                      # board only: an obstacle
        add_part(tree, stock_part('MountingHole:MountingHole_2.7mm_M2.5', 'H9',
                                  (max(r2[0] + 1.5, 25.55), r2[1])))
    s = yaml.safe_load(open(spec))
    for k in ('output', 'outline', 'layers', 'drawings'):
        del s[k]
    s['onto'] = '../demo.kicad_pcb'
    s['post_build'] = 'hooks.py:keepouts'
    (demo / 'gen' / 'hooks.py').write_text(
        'import json\n'
        'def keepouts(ctx):\n'
        '    json.dump(ctx.placer.keepout, open(__file__[:-8] + "keepouts.json", "w"))\n')
    s['fixed']['J1'] = {}                                  # where it stands
    s['fixed']['U1'] = {'at': [18.0, 11.0]}
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res['output'] == str(p.board)
    assert 'C2: added from the schematic' in res['log']
    assert '1 copper zones refilled for the new positions' in res['log']
    from kicad_harness.pcb.build import drc_report
    assert not [v for v in drc_report(p.board)['violations']
                if v['type'] in ('hole_clearance', 'clearance')], 'stale zone fill'
    pos = positions(p.board)
    assert pos['J1'][:2] == (3.0, 14.0) and pos['U1'][:2] == (18.0, 11.0)
    assert 'C2' in pos and pos['R2'][3] == 'bot'
    tree = read_board(p.board)
    parts = board_parts(tree)
    keep = parts['H9'].courtyard
    hb = [x - o for x, o in zip(keep.bounds, ORIGIN * 2)]
    bot = json.load(open(demo / 'gen' / 'keepouts.json'))['bot']     # its line's width more
    assert any(all(abs(a - b) < 0.05 for a, b in zip(k, hb)) for k in bot), (hb, bot)
    for f in parts.values():                            # nothing under H9 on the bottom
        if f.side == 'bot':
            assert not f.courtyard.intersects(keep), f.ref

    def kept(tree):
        """(the back's name, texts, groups, rule areas)"""
        back = next(x for x in find(tree, 'layers')[1:] if x[1] == 'B.Cu')
        return (back[3], sorted(x[1] for x in find_all(tree, 'gr_text')),
                len(find_all(tree, 'group')),
                len([z for z in find_all(tree, 'zone') if find(z, 'keepout')]))
    before = kept(tree)                                 # the first build's texts stay too
    assert before[:3] == ('Bottom_GND', ['demo board', 'hand edit', 'label area'], 1)
    assert Copper(tree).pads_of('C2', '1')[0].net
    capsys.readouterr()
    layout_compare(demo, 'U1 LDO', capsys)
    assert generate(['place', spec]) == 0       # again: nothing piles up
    capsys.readouterr()
    assert positions(p.board) == pos and kept(read_board(p.board)) == before


def test_place_onto_keeps_locked_parts_fiducials_and_zones(demo, capsys):
    """`lock` locks a fixed part; on an `onto` board every part locked in KiCad stays where
    it stands and a spec that moves one is refused (L1); fiducials are added once and moved,
    not doubled, by a rerun (L8); the placer keeps a part inside its zone (L3)."""
    import yaml

    from kicad_harness.pcb._ipc.library import replace
    from kicad_harness.pcb.build import positions
    from kicad_harness.project import load
    from kicad_harness.sexpr import is_hidden
    p = load(str(demo))
    spec = demo / 'gen' / 'placement.yaml'
    s = yaml.safe_load(open(spec))
    s['fixed']['J1']['lock'] = True
    s['fiducials'] = [{'at': [3, 3]}, {'at': [28, 22]}, {'at': [3, 22]}]
    s['zones'] = [{'name': 'left', 'kind': 'power', 'rects': [[0, 0, 22, 25]],
                   'parts': ['U1', 'C1', 'C2', 'J1']},
                  {'name': 'right', 'kind': 'analog', 'rects': [[22, 0, 40, 25]],
                   'parts': ['R1', 'R2']}]
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec, '--out', p.board]) == 0
    assert '3 fiducials: FID1 (3, 3) top' in ' '.join(json.loads(capsys.readouterr().out)['log'])
    pos = positions(p.board)
    for ref in ('R1', 'R2'):                     # in their zone, though U1 pulls them left
        assert pos[ref][0] > 22, (ref, pos[ref])
    with edit_board(p.board) as tree:
        assert find(part(tree, 'J1'), 'locked')[1] == 'yes'
        fid = part(tree, 'FID1')
        assert 'board_only' in find(fid, 'attr') and is_hidden(field(fid, 'Reference'))
        r1 = part(tree, 'R1')                    # dragged and locked in KiCad
        move(r1, 130, 70)
        replace(r1, 'locked', Sym('yes'))
    for k in ('output', 'outline', 'layers', 'drawings'):
        del s[k]
    s['onto'] = '../demo.kicad_pcb'
    s['fiducials'][0]['at'] = [4, 3]
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec]) == 0
    log = json.loads(capsys.readouterr().out)['log']
    assert '2 parts locked in KiCad stay where they stand: J1 R1' in log, log
    pos = positions(p.board)
    assert pos['R1'][:2] == (30.0, 20.0) and pos['FID1'][:2] == (4.0, 3.0)
    assert sorted(r for r in pos if r.startswith('FID')) == ['FID1', 'FID2', 'FID3']
    s['fixed']['J1']['at'] = [4.0, 10.0]          # moving a locked part: refused
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec]) == 1
    assert 'J1 is locked on demo.kicad_pcb' in json.loads(capsys.readouterr().out)['message']
    assert positions(p.board)['J1'] == pos['J1']


def test_place_onto_keeps_unnamed_parts_and_syncs_fields(demo, capsys):
    """`onto`: parts already on the board that the spec does not name stay where they
    stand; fields edited in the schematic reach the footprints already placed."""
    import yaml

    from kicad_harness.pcb.build import positions
    from kicad_harness.project import load
    spec = demo / 'gen' / 'placement.yaml'
    assert generate(['place', spec]) == 0
    p = load(str(demo))
    os.replace(json.loads(capsys.readouterr().out)['output'], p.board)
    before = positions(p.board)
    text = open(sch(demo)).read()
    assert '(property "Rating" "1/10 W 1%"' in text
    open(sch(demo), 'w').write(text.replace('(property "Rating" "1/10 W 1%"',
                                            '(property "Rating" "1/8 W 1%"'))
    s = yaml.safe_load(open(spec))
    for k in ('output', 'outline', 'layers', 'drawings', 'groups'):
        del s[k]
    s['onto'] = '../demo.kicad_pcb'
    s['fixed'] = {'U1': {}}
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec]) == 0
    log = json.loads(capsys.readouterr().out)['log']
    assert '5 parts the spec does not name stay where they stand' in log
    assert 'R1: Rating from the schematic' in log
    assert positions(p.board) == before
    assert field(part(read_board(p.board), 'R1'), 'Rating')[2] == '1/8 W 1%'


def test_place_onto_swaps_a_footprint(demo, capsys, session):
    """`onto`: a part whose Footprint field changed in the schematic gets the new footprint
    where the spec puts it, and the references of the parts that stay are kept clear."""
    import yaml

    from kicad_harness.pcb._ipc.placement import Placed
    from kicad_harness.pcb.routes import Copper
    from kicad_harness.project import load
    spec = demo / 'gen' / 'placement.yaml'
    assert generate(['place', spec]) == 0
    p = load(str(demo))
    out = json.loads(capsys.readouterr().out)
    os.replace(out['output'], p.board)
    was = out['parts']['U1']
    text = open(sch(demo)).read()
    assert text.count('"Package_TO_SOT_SMD:SOT-223-3_TabPin2"') == 2     # symbol and part
    open(sch(demo), 'w').write(text.replace('"Package_TO_SOT_SMD:SOT-223-3_TabPin2"',
                                            '"Package_TO_SOT_SMD:SOT-89-3"'))
    s = yaml.safe_load(open(spec))
    for k in ('output', 'outline', 'layers', 'drawings', 'groups'):
        del s[k]
    s['onto'] = '../demo.kicad_pcb'
    s['fixed'] = {'U1': {'at': [was['u'], was['v']], 'rot': 0}}
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec]) == 0
    log = json.loads(capsys.readouterr().out)['log']
    assert ('U1: footprint Package_TO_SOT_SMD:SOT-223-3_TabPin2 replaced by '
            'Package_TO_SOT_SMD:SOT-89-3') in log
    b = session.LoadBoard(p.board)
    assert footprints(b.tree)['U1'][0] == 'Package_TO_SOT_SMD:SOT-89-3'
    assert {q.net for q in Copper(b.tree).pads_of('U1', '3')} == {'/VIN'}
    refs = {f.GetReference(): Placed(b, f.raw).Reference() for f in b.GetFootprints()}
    u1 = refs.pop('U1')
    assert len(refs) == 5
    for ref, other in refs.items():          # its reference found a spot clear of theirs
        if other.GetLayer() == u1.GetLayer():
            assert not rect(u1.GetBoundingBox()).intersects(rect(other.GetBoundingBox())), ref


def test_place_onto_leaves_hand_placed_parts_exactly(demo, capsys):
    """`onto`: parts placed in KiCad and named in `fixed` without `at` stay to the nanometre
    and are not refused for courtyards that touch (DRC and L4 judge those); a part whose
    footprint is replaced starts where the old one stood, not at the page origin."""
    import yaml

    from kicad_harness.project import load
    from kicad_harness.rules.placement import board_parts
    spec = demo / 'gen' / 'placement.yaml'
    assert generate(['place', spec]) == 0
    p = load(str(demo))
    os.replace(json.loads(capsys.readouterr().out)['output'], p.board)
    with edit_board(p.board) as tree:
        parts = board_parts(tree)
        c1, r1 = parts['C1'], parts['R1']
        dx = c1.courtyard.bounds[2] - r1.courtyard.bounds[0] - 0.02 + 7e-6    # 0.02 mm overlap,
        dy = c1.courtyard.bounds[1] - r1.courtyard.bounds[1] + 3e-6            # off the mm grid
        move(part(tree, 'R1'), round(r1.x + dx, 6), round(r1.y + dy, 6))
        parts = board_parts(tree)
        assert parts['R1'].courtyard.intersection(parts['C1'].courtyard).area > 0
        stood = {r: at[1:] for r, at in footprints(tree).items() if r in ('C1', 'R1', 'U1')}
    text = open(sch(demo)).read()
    open(sch(demo), 'w').write(text.replace('"Package_TO_SOT_SMD:SOT-223-3_TabPin2"',
                                            '"Package_TO_SOT_SMD:SOT-89-3"'))
    s = yaml.safe_load(open(spec))
    for k in ('output', 'outline', 'layers', 'drawings'):
        del s[k]
    s['onto'] = '../demo.kicad_pcb'
    s['fixed'] = {'J1': {}, 'U1': {}, 'C1': {}, 'R1': {}}      # where they stand
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec]) == 0
    log = json.loads(capsys.readouterr().out)['log']
    assert any(line.startswith('U1: footprint Package_TO_SOT_SMD:SOT-223-3_TabPin2 replaced')
               for line in log), log
    assert 'U1: added from the schematic' not in log
    after = footprints(read_board(p.board))
    assert {ref: after[ref][1:] for ref in stood} == stood
    assert after['U1'][0] == 'Package_TO_SOT_SMD:SOT-89-3'


def test_place_onto_keeps_kicad_groups(demo, capsys):
    """`onto` with a spec that groups nothing (parts added or kept where they stand): the
    parts it names keep their KiCad group, a replaced footprint takes the old one's place
    in it, and a via IC's redrawn thermal area joins its group."""
    import yaml

    from kicad_harness.project import load
    spec = demo / 'gen' / 'placement.yaml'
    assert generate(['place', spec]) == 0
    p = load(str(demo))
    os.replace(json.loads(capsys.readouterr().out)['output'], p.board)
    before = kicad_groups(read_board(p.board))
    assert [refs for _, refs in before.values()] == [['C1', 'C2', 'J1', 'R1', 'R2', 'U1']]
    text = open(sch(demo)).read()
    open(sch(demo), 'w').write(text.replace('"Package_TO_SOT_SMD:SOT-223-3_TabPin2"',
                                            '"Package_TO_SOT_SMD:SOT-89-3"'))
    s = yaml.safe_load(open(spec))
    for k in ('output', 'outline', 'layers', 'drawings', 'groups'):
        del s[k]
    s['onto'] = '../demo.kicad_pcb'
    s['fixed'] = {'U1': {}, 'R1': {}}
    s['via_ics'] = ['U1']
    yaml.safe_dump(s, open(spec, 'w'))
    assert generate(['place', spec]) == 0
    log = json.loads(capsys.readouterr().out)['log']
    assert any(line.startswith('U1: footprint') for line in log), log
    after = kicad_groups(read_board(p.board))
    assert after.keys() == before.keys()
    assert [refs for _, refs in after.values()] == [      # other: the thermal area
        ['C1', 'C2', 'J1', 'R1', 'R2', 'U1', 'other']]


def test_harness_gates_and_stop_hook(demo, capsys):
    """The process and schematic gates pass on the demo once its confirm-rules are
    confirmed, and the Stop hook sends back an ERC error the session made."""
    from kicad_harness import harness
    from kicad_harness.harness import hooks
    from kicad_harness.sexpr import dump, parse
    for stage in ('process', 'schematic'):
        for r in rules.catalogue(stage):
            if r.confirm:
                harness.confirm(demo, r.id, how=f'{r.id} checked on the demo by the test')
        assert main(['stage', 'next', str(demo), '--json']) == 0, capsys.readouterr().out
        assert json.loads(capsys.readouterr().out)['ok']
    assert harness.State.load(demo).stage == 'footprints'
    ev = dict(session_id='t', cwd=str(demo), hook_event_name='Stop')
    hooks.run('session-start', {**ev, 'hook_event_name': 'SessionStart'})
    assert hooks.run('stop', ev) == {}
    tree = parse(open(sch(demo)).read())
    first = next(i for i, x in enumerate(tree) if isinstance(x, list) and x[:1] == ['label'])
    del tree[first]                                      # a pin left unconnected
    open(sch(demo), 'w').write(dump(tree) + '\n')
    out = hooks.run('stop', ev)
    assert out['decision'] == 'block' and 'pin_not_connected' in out['reason']
    s = harness.status(demo)
    assert s['stages'][1]['changed_since_done']          # the schematic changed after its gate


def pair_file(tmp_path, mirrored=False, extra=()):
    """A 30 x 20 mm two-layer board: a 1.27 mm header J1 and an SOIC-8 U1 joined by the
    pair /D_P, /D_N (U1.3 / U1.2; mirrored: U1.2 / U1.3, so the lines would cross).  J1.1 is
    on X, a net for other copper, and the other pads on GND."""
    ground = dict.fromkeys('12345678', 'GND')
    pair = {'2': '/D_P', '3': '/D_N'}
    return write_board(
        tmp_path / ('mirrored.kicad_pcb' if mirrored else 'pair.kicad_pcb'), (30, 20), [
            stock_part('Connector_PinHeader_1.27mm:PinHeader_1x04_P1.27mm_Vertical', 'J1',
                       (4, 8), nets={**ground, **pair, '1': 'X'}),
            stock_part('Package_SO:SOIC-8_3.9x4.9mm_P1.27mm', 'U1', (24, 12), 90,
                       {**ground, **(pair if mirrored else {'3': '/D_P', '2': '/D_N'})}),
            *extra])


def pair_board(session, tmp_path, wall=True, **options):
    """pair_file() open, with (wall) a track of X across the way on F.Cu."""
    out = pair_file(tmp_path, **options)
    d = drawer(session, out)
    if wall:
        d.track([(14, 1), (14, 19)], 'X', 0.3, 'F.Cu')
    return session, d.board, d, out


def test_router_joins_a_cut_net_and_keeps_out_of_rule_areas(tmp_path, session):
    """connect(..., to_copper=True) starts from the copper already joined to its first pad
    (what is left of a cut track) instead of taking it for the goal, and goes round a rule
    area that allows no tracks; trim() takes a dead end off and leaves the rest."""
    from kicad_harness.pcb._shared.router import Router
    from kicad_harness.tools import kicad_cli
    P, b, d, out = pair_board(session, tmp_path, wall=False)
    stub, = d.track(['J1.2', (8, 9.27)], '/D_P', 0.2, 'F.Cu')        # a stub out of J1.2
    d.rule_area([(11, 2), (15, 2), (15, 18), (11, 18)], 'no tracks', 'F.Cu',
                footprints=False, tracks=True)
    r = Router(d, pitch=0.1, clearance=0.2, width=0.2, via=(0.6, 0.3))
    assert r.connect('/D_P', 'J1.2', 'U1.3', to_copper=True) > 0
    assert r.connect('/D_P', 'J1.2', 'U1.3', to_copper=True) == 0       # joined already
    tracks = [t for t in b.GetTracks() if t.GetNetname() == '/D_P' and t.Type() != P.PCB_VIA_T]
    for t in tracks:                         # nothing of it on F.Cu inside the area
        for q in (t.GetStart(), t.GetEnd()):
            u, v = d.uv(q)
            assert not (b.GetLayerName(t.GetLayer()) == 'F.Cu' and 11 < u < 15 and 2 < v < 18)
    # what the router drew leaves from the stub's end: on its 0.1 mm grid, so not to the micron,
    # but inside the stub's copper (0.1 mm round its end), where KiCad joins the two
    ends = [d.uv(q) for t in tracks if t is not stub for q in (t.GetStart(), t.GetEnd())]
    assert min(math.dist(q, (8, 9.27)) for q in ends) < 0.1, ends
    assert r.trim('/D_P') == 0
    d.track([(6, 9.27), (6, 6)], '/D_P', 0.2, 'F.Cu')        # a dead end off the stub's middle
    n = len(b.GetTracks())
    assert r.trim('/D_P') == 1 and len(b.GetTracks()) == n   # the stub is two pieces now
    P.SaveBoard(out, b)
    kicad_cli('pcb', 'drc', '--format', 'json', '--severity-all', '-o',
              str(tmp_path / 'drc.json'), out, check=False)
    drc = json.load(open(tmp_path / 'drc.json'))
    mine = [v for v in drc['violations'] + drc['unconnected_items']
            if any('/D_P' in i['description'] for i in v['items'])]
    assert not mine, [(v['description'], [i['description'] for i in v['items']]) for v in mine]


@pytest.mark.parametrize('of', ['pad', 'footprint'])
def test_router_keeps_a_pads_own_clearance(tmp_path, session, of):
    """A fiducial asks 0.6 mm round its copper, on its pad or on its footprint: a track goes
    round it by that much, not by the router's 0.2 mm."""
    from boards import ORIGIN, pad_part, page, write_board
    from shapely.geometry import LineString, Point

    from kicad_harness.pcb._ipc.drawing import Drawer
    from kicad_harness.pcb._shared.router import Router
    from kicad_harness.sexpr import S, find
    f = ('F.Cu',)
    mark = pad_part('FID1', page(10, 5), [('', (0, 0), 1.0, 'circle', f, None)])
    (find(mark, 'pad') if of == 'pad' else mark).append(S('clearance', 0.6))
    board = session.LoadBoard(write_board(tmp_path / 'b.kicad_pcb', (20, 10), [
        pad_part('J1', page(4, 5), [('1', (0, 0), 1.0, 'rect', f, 'X')]), mark,
        pad_part('J2', page(16, 5), [('1', (0, 0), 1.0, 'rect', f, 'X')])]))
    d = Drawer(board, ORIGIN)
    Router(d, pitch=0.1, clearance=0.2, width=0.2, via=(0.6, 0.3)).net('X', None, layers=['F.Cu'])
    gaps = [LineString([d.uv(t.GetStart()), d.uv(t.GetEnd())]).distance(Point(10, 5)) - 0.5 - 0.1
            for t in board.GetTracks()]
    assert 0.6 - 1e-6 <= min(gaps) < 0.8, gaps


def test_router_joins_a_pad_that_was_fanned_out(tmp_path, session):
    """A via fanned out of a pad is not the net's joined copper: net() still routes to it."""
    from boards import ORIGIN, pad_part, page, write_board

    from kicad_harness.pcb._ipc.drawing import Drawer
    from kicad_harness.pcb._shared.router import Router
    from kicad_harness.pcb.routes import Copper
    parts = [pad_part(f'J{i}', page(x, 5), [('1', (0, 0), 1.0, 'rect', ('F.Cu',), 'X')])
             for i, x in ((1, 4), (2, 10), (3, 16))]
    out = tmp_path / 'b.kicad_pcb'
    board = session.LoadBoard(write_board(out, (20, 10), parts))
    r = Router(Drawer(board, ORIGIN), pitch=0.1, clearance=0.2, width=0.2, via=(0.6, 0.3))
    r.fanout('X', 'J2.1')
    r.fanout('X', 'J3.1')
    assert r.net('X', None) > 0
    session.SaveBoard(str(out), board)
    g = Copper.read(str(out)).net('X')
    assert g.path(g.pad_nodes('J1', '1'), g.pad_nodes('J2', '1'))
    assert g.path(g.pad_nodes('J1', '1'), g.pad_nodes('J3', '1'))


def test_router_pair(tmp_path, session):
    from kicad_harness.pcb._shared.router import NoRoute, Router
    from kicad_harness.rules import checks
    from kicad_harness.sexpr import parse
    from kicad_harness.tools import kicad_cli
    _, _, dm, _ = pair_board(session, tmp_path, mirrored=True)
    with pytest.raises(NoRoute, match='mirrored'):
        Router(dm, pitch=0.05, clearance=0.2, width=0.2).pair(
            '/D_P', '/D_N', ('J1.2', 'J1.3'), ('U1.2', 'U1.3'), width=0.2, gap=0.2)
    P, b, d, out = pair_board(session, tmp_path)
    r = Router(d, pitch=0.05, clearance=0.2, width=0.2, via=(0.6, 0.3))
    with pytest.raises(ValueError, match='below this router'):
        r.pair('/D_P', '/D_N', ('J1.2', 'J1.3'), ('U1.3', 'U1.2'), width=0.2, gap=0.15)
    res = r.pair('/D_P', '/D_N', ('J1.2', 'J1.3'), ('U1.3', 'U1.2'), width=0.2, gap=0.2,
                 max_skew=0.05)
    assert res.vias == 2 and res.skew <= 0.05 and res.bumps > 0, r.log
    assert 'skew' in r.log[-1]
    P.SaveBoard(out, b)
    kicad_cli('pcb', 'drc', '--format', 'json', '--severity-all', '-o',
              str(tmp_path / 'drc.json'), out, check=False)
    drc = json.load(open(tmp_path / 'drc.json'))
    on_pair = [v for v in drc['violations']
               if any('/D_' in i['description'] for i in v['items'])]
    assert not on_pair, on_pair
    assert not any('/D_' in i['description'] for v in drc['unconnected_items']
                   for i in v['items'])
    names, cu = checks.board_copper(parse(open(out).read()))
    found = checks.pair_findings(names, cu, None, lambda n: 0.05)
    assert [sev for sev, _, _ in found] == ['info'], found


def test_router_pair_takes_the_spec_class(tmp_path, session):
    from types import SimpleNamespace

    from kicad_harness.pcb._shared.router import Router
    from kicad_harness.pcb.spec import NetClass
    _, b, d, _ = pair_board(session, tmp_path, wall=False)
    cls = NetClass(name='Pair', clearance=0.2, nets=['/D_*'], diff_pair_width=0.25,
                   diff_pair_gap=0.2, max_skew=0.02)
    log = []
    r = Router(d, pitch=0.05, clearance=0.2, width=0.2,
               spec=SimpleNamespace(netclasses=[cls]), log=log)
    assert r.pair_class('/D_N') == [0.25, 0.2, None, 0.02]
    res = r.pair('/D_P', '/D_N', ('J1.2', 'J1.3'), ('U1.3', 'U1.2'))
    assert res.vias == 0 and res.skew <= 0.02 and log == [r.log[-1]]
    widths = {round(t.GetWidth() / 1e6, 3) for t in b.GetTracks() if t.GetNetname() == '/D_P'}
    assert widths == {0.25}


def test_router_fanout_beside_the_pad_keeping_class_clearances(tmp_path, session):
    """fanout() puts the via beside a small pad with a mask dam between (not in it, R4),
    off its end or a side rather than a corner (R6), and keeps the clearance a wider
    class asks of other nets' pads (class_extra), as DRC does."""
    from types import SimpleNamespace

    from shapely.geometry import Point

    from kicad_harness.pcb._ipc.placement import Part, Placed, commit
    from kicad_harness.pcb._shared.router import Router, poly_set
    from kicad_harness.pcb.spec import NetClass
    P, b, d, out = pair_board(session, tmp_path, wall=False)
    cls = NetClass(name='Fast', clearance=0.5, nets=['/D_*'])
    r = Router(d, pitch=0.05, clearance=0.15, width=0.25, via=(0.5, 0.25),
               spec=SimpleNamespace(netclasses=[cls]))
    assert r.fanout('GND', 'U1.4', reach=2.5) >= 1
    via = [t for t in b.GetTracks() if t.Type() == P.PCB_VIA_T][-1]
    at = Point(*d.uv(via.GetPosition()))
    pads = {p.GetNumber(): p for p in b.FindFootprintByReference('U1').Pads()}

    def shape(n):
        return poly_set(pads[n].GetEffectivePolygon(P.F_Cu, P.ERROR_INSIDE), d.origin)
    assert shape('4').distance(at) >= 0.25 + 0.1 - 1e-6           # beside, a 0.1 mm dam
    assert shape('3').distance(at) >= 0.25 + 0.5 - 0.05           # /D_P's class: 0.5 mm
    cu, cv = d.pad('U1.4')
    assert min(abs(at.x - cu), abs(at.y - cv)) <= 0.1               # on a centre line
    # a part on the back whose GND pad lies where that via went: the via keeps out of
    # it too (on F.Cu it would sit in no pad, on B.Cu in the cap's)
    (tmp_path / 'b').mkdir()
    P, b, d, out = pair_board(session, tmp_path / 'b', wall=False, extra=[
        stock_part('Capacitor_SMD:C_0603_1608Metric', 'C9', (24, 3),
                   nets={'1': 'X', '2': 'GND'})])
    b.fps = [Placed(b, f.raw) for f in b.fps]
    parts = {f.GetReference(): Part(f, d.origin) for f in b.fps}
    for p in parts.values():
        p.stay()
    du, dv = next((u, v) for n, u, v in parts['C9'].pads((0, 0, 0, 'bot')) if n == '2')
    parts['C9'].place(at.x - du, at.y - dv, 0, 'bot')
    commit(b, parts, {'C9'})
    pad2 = next(p for p in parts['C9'].fp.Pads() if p.GetNumber() == '2')
    assert pad2.IsOnLayer(P.B_Cu)
    assert d.uv(pad2.GetPosition()) == pytest.approx((at.x, at.y), abs=1e-3)
    r = Router(d, pitch=0.05, clearance=0.15, width=0.25, via=(0.5, 0.25),
               spec=SimpleNamespace(netclasses=[cls]))
    r.fanout('GND', 'U1.4', reach=2.5)
    via = [t for t in b.GetTracks() if t.Type() == P.PCB_VIA_T][-1]
    cap = poly_set(pad2.GetEffectivePolygon(P.B_Cu, P.ERROR_INSIDE), d.origin)
    assert cap.distance(Point(*d.uv(via.GetPosition()))) >= 0.25 + 0.1 - 1e-6


def test_router_net_takes_in_pads_already_joined(tmp_path, session):
    """Router.net() draws nothing between pads the net's copper joins already: a track
    drawn by hand, or a pour reserved for the net (filled only at the end); a pad left
    out is routed to the nearest of that copper."""
    from copy import deepcopy
    from uuid import uuid4

    from kicad_harness.pcb._ipc.library import replace
    from kicad_harness.pcb._shared.router import Router
    out = pair_file(tmp_path)
    with edit_board(out) as tree:            # a second J1.4, at (4, 15)
        j1 = part(tree, 'J1')
        twin = deepcopy(next(p for p in find_all(j1, 'pad') if p[1] == '4'))
        find(twin, 'at')[1:3] = [0, 7]
        replace(twin, 'uuid', str(uuid4()))
        j1.append(twin)
    d = drawer(session, out)
    b = d.board
    d.track(['J1.2', (8, 8.635), (20, 8.635), 'U1.3'], '/D_P', 0.25, 'F.Cu')
    r = Router(d, pitch=0.1, clearance=0.2, width=0.25, via=(0.6, 0.3))
    assert r.net('/D_P', None, layers=['F.Cu']) == 0
    # a footprint's two pads of one number (a terminal's two rows) are joined too
    r2 = Router(d, pitch=0.1, clearance=0.2, width=0.25, via=(0.6, 0.3))
    assert r2.net('GND', ['J1.4'], layers=['F.Cu']) > 0
    # U1's GND pins 5-8 (one side of the SOIC) under a GND pour: joined, no track
    xs = [d.pad(f'U1.{n}') for n in (5, 6, 7, 8)]
    u0, v0 = min(x for x, _ in xs) - 0.5, min(y for _, y in xs) - 0.5
    u1, v1 = max(x for x, _ in xs) + 0.5, max(y for _, y in xs) + 0.5
    r.reserve('GND', 'F.Cu', [(u0, v0), (u1, v0), (u1, v1), (u0, v1)])
    before = len(list(b.GetTracks()))
    assert r.net('GND', ['U1.5', 'U1.6', 'U1.7', 'U1.8'], layers=['F.Cu']) == 0
    # U1.4, outside the pour, is joined to it, not to each of the four
    made = r.net('GND', ['U1.5', 'U1.6', 'U1.7', 'U1.8', 'U1.4'], layers=['F.Cu'])
    assert 0 < made <= 3 and len(list(b.GetTracks())) == before + made


def test_routers_on_one_drawer_see_what_the_others_drew(tmp_path, session):
    """A Router reads the board when it is made; what another router on the same Drawer,
    or a hand call, draws after that it takes in before its next search: it keeps clear
    of other nets' copper and joins its own net's (to_copper)."""
    from shapely.geometry import LineString

    from kicad_harness.pcb._shared.router import Router
    P, b, d, out = pair_board(session, tmp_path, wall=False)
    r1 = Router(d, pitch=0.1, clearance=0.2, width=0.25, via=(0.6, 0.3))
    r2 = Router(d, pitch=0.1, clearance=0.2, width=0.25, via=(0.6, 0.3))
    # drawn after both were made: a wall of X across the board on F.Cu but for a gap at
    # the bottom, and a stub of /D_P from U1.3 towards J1
    d.track([(14, 0.6), (14, 17.5)], 'X', 0.3, 'F.Cu')
    u, v = d.pad('U1.3')
    stub = d.track(['U1.3', (u - 3, v)], '/D_P', 0.25, 'F.Cu')
    assert r1.connect('/D_N', 'J1.3', 'U1.2', layers=['F.Cu']) > 0
    wall = LineString([(14, 0.6), (14, 17.5)])
    dn = [t for t in b.GetTracks() if t.GetNetname() == '/D_N']
    assert all(LineString([d.uv(t.GetStart()), d.uv(t.GetEnd())]).distance(wall)
               >= 0.15 + 0.125 + 0.2 - 1e-3 for t in dn)
    # r2 sees r1's /D_N tracks and the stub: /D_P ends on the stub, clear of /D_N
    assert r2.connect('/D_P', 'J1.2', 'U1.3', layers=['F.Cu'], to_copper='only') > 0
    end = LineString([d.uv(stub[0].GetStart()), d.uv(stub[0].GetEnd())])
    dp = [t for t in b.GetTracks() if t.GetNetname() == '/D_P' and t not in stub]
    assert min(LineString([d.uv(t.GetStart()), d.uv(t.GetEnd())]).distance(end)
               for t in dp) < 0.125         # ends inside the stub (on a 0.1 mm grid)
    for t in dp:
        seg = LineString([d.uv(t.GetStart()), d.uv(t.GetEnd())])
        for o in dn:
            assert seg.distance(LineString([d.uv(o.GetStart()), d.uv(o.GetEnd())])) \
                >= 0.2 + 0.25 - 1e-3
    # an item deleted since it was drawn is left alone
    t = d.track([(2, 2), (3, 2)], 'X', 0.3, 'F.Cu')[0]
    b.Delete(t)
    assert r1.sync() == len(dp)   # r2's /D_P tracks are taken in; not the deleted one


def test_router_keeps_the_routed_nets_class_clearance(tmp_path, session):
    """A net whose class asks more clearance than the router's (a clock routed by the
    general router) keeps its class's from other nets' copper, as DRC asks: through a
    1.2 mm gap in a wall at 0.15 mm, not at 0.6."""
    from types import SimpleNamespace

    from kicad_harness.pcb._shared.router import NoRoute, Router
    from kicad_harness.pcb.spec import NetClass
    for name, clearance in (('a', 0.15), ('b', 0.6)):
        (tmp_path / name).mkdir()
        P, b, d, out = pair_board(session, tmp_path / name, wall=False)
        d.track([(14, 0.4), (14, 9.0)], 'X', 0.2, 'F.Cu')
        d.track([(14, 10.4), (14, 19.6)], 'X', 0.2, 'F.Cu')
        cls = NetClass(name='Clock', clearance=clearance, nets=['/D_P'])
        r = Router(d, pitch=0.05, clearance=0.15, width=0.2, via=(0.5, 0.25),
                   spec=SimpleNamespace(netclasses=[cls]))
        if clearance > 0.5:
            with pytest.raises(NoRoute):
                r.connect('/D_P', 'J1.2', 'U1.3', layers=['F.Cu'])
        else:
            assert r.connect('/D_P', 'J1.2', 'U1.3', layers=['F.Cu']) > 0


def test_router_neck_narrows_tracks_inside_a_courtyard(tmp_path, session):
    """Router(neck=(ref, width, clearance)): inside the part's courtyard the track is
    drawn at the neck's width, outside at the router's."""
    from shapely.geometry import LineString, Point, box

    from kicad_harness.pcb._shared.router import Router
    P, b, d, out = pair_board(session, tmp_path, wall=False)
    r = Router(d, pitch=0.05, clearance=0.2, width=0.25, via=(0.6, 0.3),
               neck=('U1', 0.12, 0.12))
    assert r.connect('/D_P', 'J1.2', 'U1.3', layers=['F.Cu']) > 0
    yard = r.courtyard('U1')
    widths = {}
    for t in b.GetTracks():
        if t.GetNetname() != '/D_P' or t.Type() == P.PCB_VIA_T:
            continue
        seg = LineString([d.uv(t.GetStart()), d.uv(t.GetEnd())])
        widths.setdefault(round(t.GetWidth() / 1e6, 3), []).append(seg)
    assert set(widths) == {0.12, 0.25}, widths
    assert all(yard.buffer(1e-3).contains(s) for s in widths[0.12])
    assert not any(yard.contains(s) for s in widths[0.25])
    # the neck's smaller clearance still keeps the hole clearance from drilled holes: a
    # column of vias 0.8 mm apart across the board, a 0.1 mm track at 0.1 between two
    # of them is 0.25 mm from their holes: no way at 0.25 mm (the router keeps a margin),
    # a way at the neck's own 0.2
    from kicad_harness.pcb.router import NoRoute
    for gap in (0.25, 0.2):
        (tmp_path / str(gap)).mkdir()
        P, b, d, out = pair_board(session, tmp_path / str(gap), wall=False)
        holes = [d.via((14.0, 0.4 + 0.8 * k), 'X', 0.4, 0.2) for k in range(25)]
        r = Router(d, pitch=0.05, clearance=0.2, width=0.25, via=(0.6, 0.3), hole_gap=0.25,
                   neck=(box(13, 0, 15, 20), 0.1, 0.1, 1.0, gap))
        if gap == 0.25:
            with pytest.raises(NoRoute):
                r.connect('/D_P', 'J1.2', 'U1.3', layers=['F.Cu'])
            continue
        r.connect('/D_P', 'J1.2', 'U1.3', layers=['F.Cu'])
        for t in b.GetTracks():
            if t.GetNetname() == '/D_P' and t.Type() != P.PCB_VIA_T:
                seg = LineString([d.uv(t.GetStart()), d.uv(t.GetEnd())])
                for v in holes:
                    at = Point(*d.uv(v.GetPosition()))
                    assert seg.distance(at) - t.GetWidth() / 2e6 - 0.1 >= 0.2 - 1e-3


def test_router_bends_return_vias_and_stitching(tmp_path, capsys, session):
    """connect() bends by 45 degrees; pair(return_via=) puts a ground via beside each of
    the pair's vias; stitch() and stitch_islands() tie the two ground pours together: the
    routing checks find nothing there (R4 - R6), DRC nothing on what was drawn, and `kh
    pcb nets` lists it."""
    from kicad_harness import project
    from kicad_harness.pcb._shared.router import Router
    from kicad_harness.rules import checks
    from kicad_harness.tools import kicad_cli
    P, b, d, out = pair_board(session, tmp_path)     # the wall X forces the pair to vias
    r = Router(d, pitch=0.05, clearance=0.2, width=0.2, via=(0.6, 0.3))
    res = r.pair('/D_P', '/D_N', ('J1.2', 'J1.3'), ('U1.3', 'U1.2'), width=0.2, gap=0.2,
                 return_via='GND')
    assert res.vias == 2, r.log
    assert r.connect('GND', 'J1.4', 'U1.5') > 0
    outline = [(0.6, 0.6), (29.4, 0.6), (29.4, 19.4), (0.6, 19.4)]     # clear of the edge
    d.zone(outline, 'GND', 'F.Cu', solid=False)
    d.zone(outline, 'GND', 'B.Cu', solid=False)
    assert len(Router(d, width=0.2).stitch('GND')) > 10
    d.fill()
    Router(d, width=0.2).stitch_islands('GND')
    d.fill()
    P.SaveBoard(out, b)
    project.init(tmp_path / 'p', 'p')
    shutil.copy(out, tmp_path / 'p' / 'p.kicad_pcb')
    ctx = checks.Context(project.load(tmp_path / 'p'))
    ctx.__dict__['rails'] = set()
    assert checks.track_shapes(ctx) == []
    assert checks.return_vias(ctx) == []
    assert checks.stitching(ctx) == []
    kicad_cli('pcb', 'drc', '--format', 'json', '--severity-all', '-o',
              str(tmp_path / 'drc.json'), out, check=False)
    drc = json.load(open(tmp_path / 'drc.json'))
    bad = [v for v in drc['violations'] if v['severity'] == 'error' and any(
        'GND' in i['description'] or '/D_' in i['description'] for i in v['items'])]
    assert not bad, [(v['description'], [i['description'] for i in v['items']]) for v in bad]
    assert main(['pcb', 'nets', out, '--net', '/D_*', '--json']) == 0
    rows = json.loads(capsys.readouterr().out)['nets']
    assert [(x['net'], x['vias']) for x in rows] == [('/D_N', 1), ('/D_P', 1)]


def test_neck_downs_let_a_wide_class_reach_fine_pitch_pins(tmp_path, session):
    """A power class wider than a QFN's pins and gaps and an 0402's pads: KiCad's DRC
    reports the QFN's own pads until the board setup writes the neck-downs, then passes;
    a track under the board's minimum inside the courtyard still fails, on the neck rule."""
    from kicad_harness.pcb import setup, spec
    from kicad_harness.pcb._shared.router import Router
    from kicad_harness.pcb.build import drc_report
    from kicad_harness.rules.board import CORE_DRC
    pcb = write_board(tmp_path / 'n.kicad_pcb', (20, 10), [
        stock_part('Package_DFN_QFN:QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm', 'U1', (6, 5),
                   nets={'1': 'PWR', '2': 'SIG', '17': 'GND'}),
        stock_part('Capacitor_SMD:C_0402_1005Metric', 'C1', (14, 5),
                   nets={'1': 'PWR', '2': 'GND'})])
    shutil.copy(os.path.join(FIXTURES, 'demo', 'demo.kicad_pro'), tmp_path / 'n.kicad_pro')
    s = spec.Placement(project='.', onto='n.kicad_pcb', rules={'min_track_width': 0.15},
                       netclasses=[{'name': 'Default', 'clearance': 0.15, 'track_width': 0.2},
                                   {'name': 'Power', 'clearance': 0.3, 'track_width': 1.0,
                                    'nets': ['PWR']}])
    s._base = str(tmp_path)

    def drc():                               # the copper checks: silkscreen is no matter here
        return [v for v in drc_report(pcb)['violations'] if v['type'] in CORE_DRC]

    setup.set_netclasses(str(tmp_path / 'n.kicad_pro'), s.netclasses)    # the classes alone
    assert {v['type'] for v in drc()} == {'clearance'}       # U1.1 to U1.2 and the pad under
    log = setup.setup(s).log
    assert any(x.startswith('neck-downs (n.kicad_dru): PWR at C1: track 0.5') for x in log), log
    assert drc() == []
    # KiCad reads the neck: it, not the class, is what a too thin track breaks there
    d = drawer(session, pcb)
    u, v = d.pad('U1.1')
    d.track(['U1.1', (u - 1.5, v)], 'PWR', 0.1)
    session.SaveBoard(pcb, d.board)
    found = [v['description'] for v in drc() if v['type'] == 'track_width']
    assert len(found) == 1 and "neck PWR at U1:" in found[0], found
    # the router keeps the neck's clearance at U1's own pads, the class's everywhere else:
    # a class 0.3 mm round U1.1 would leave U1.2 no room
    r = Router(drawer(session, pcb), pitch=0.05, clearance=0.15, width=0.15, spec=s)
    code = r.board.FindNet('PWR').GetNetCode()
    neck = next(n for n in setup.necks(pcb, str(tmp_path / 'n.kicad_pro'))[0]
                if n.net == 'PWR' and 'U1' in n.refs and n.clearance is not None)
    assert r.extra[code] == pytest.approx(0.15)
    assert r.pad_extra[(code, 'U1')] == pytest.approx(neck.clearance - 0.15)
    assert (code, 'C1') not in r.pad_extra


def test_portable_route_hook(tmp_path):
    from kicad_harness.pcb import build, copper, spec

    path = pair_file(tmp_path)
    (tmp_path / 'placement.yaml').write_text(
        'project: .\nname: pair\nonto: pair.kicad_pcb\nroute: hooks.py:route\n')
    (tmp_path / 'hooks.py').write_text("""
def route(ctx):
    assert not hasattr(ctx.board, 'GetTracks')
    assert not hasattr(ctx.draw, 'P') and not hasattr(ctx.draw, 'board')
    assert ctx.board.positions()['J1'] == (4, 8, 0, 'top')
    assert ctx.draw.track([(10, 10), (12, 10)], 'GND', 0.2) is None
    assert ctx.draw.via((12, 10), 'GND') is None
    r = ctx.router(width=0.2)
    assert not hasattr(r, 'board') and not hasattr(r, 'd')
    assert r.sync() == 0
    assert r.vias([], 'GND') == 0
    assert ctx.keepout([(1, 1), (2, 1), (2, 2)], 'F.Cu', 'test') is None
""")
    placement = spec.load(str(tmp_path / 'placement.yaml'))
    before = build.positions(path)
    original = (tmp_path / 'pair.kicad_pcb').read_bytes()

    def fail(ctx):
        ctx.draw.via((10, 10), 'GND')
        raise ValueError('incomplete routing')

    with pytest.raises(ValueError, match='incomplete routing'):
        copper.route(placement, hook=fail)
    assert (tmp_path / 'pair.kicad_pcb').read_bytes() == original
    assert copper.route(placement, save=False).tracks == 1
    assert (tmp_path / 'pair.kicad_pcb').read_bytes() == original
    for _ in range(2):
        result = copper.route(placement)
        assert (result.tracks, result.vias) == (1, 1)
        assert build.positions(path) == before
    with edit_board(path) as tree:
        find(find(tree, 'segment'), 'width')[1] = 0.4
    with pytest.raises(RuntimeError, match='force=True'):
        copper.route(placement)


def test_a_sheet_moved_whole_is_the_same_schematic(demo):
    """S4 goes stale with a value, not with where KiCad draws the parts."""
    from kicad_harness.harness import inputs
    from kicad_harness.project import load_project
    p = load_project(demo)
    first = inputs.compute(p, 'schematic')
    nets, parts = inputs.netlist(p)
    assert nets and parts
    sheet = next(f for f in inputs.files(p, 'schematic') if f.endswith('.kicad_sch')
                 and '(symbol\n' in open(f, encoding='utf-8').read())
    text = open(sheet, encoding='utf-8').read()
    head, body = text[:text.index('(lib_symbols')], text[text.index('(lib_symbols'):]
    end = body.index('\n\t)\n') + 4                      # the library symbols keep their frame
    moved = re.sub(r'\((at|xy|start|end|mid|center) (-?[\d.]+) (-?[\d.]+)', lambda m:
                   f'({m[1]} {float(m[2]) + 2.54:g} {float(m[3]) + 5.08:g}', body[end:])
    assert moved != body[end:]
    Path(sheet).write_text(head + body[:end] + moved, encoding='utf-8')
    assert inputs.compute(p, 'schematic') == first
    r = next(x for x in parts if x.startswith('R'))
    Path(sheet).write_text(re.sub(
        rf'(\(property "Reference" "{r}".*?\(property "Value" ")[^"]*', r'\g<1>4.7k', text,
        count=1, flags=re.S), encoding='utf-8')
    assert inputs.compute(p, 'schematic') != first
