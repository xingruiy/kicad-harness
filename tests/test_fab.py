import csv
import json
import os
import subprocess

from kicad_harness.cli import main
from kicad_harness.pcb import fab


def footprint(ref, fpid, value='x', attr='smd', layer='F.Cu', pads=2, tags=None, **fields):
    props = ''.join(f'\t\t(property "{k}" "{v}" (at 0 0 0) (layer "F.Fab"))\n'
                    for k, v in dict(Reference=ref, Value=value, **fields).items())
    pad = ''.join(f'\t\t(pad "{n + 1}" smd rect (at {n} 0) (size 1 1) (layers "{layer}"))\n'
                  for n in range(pads))
    tags = f'\t\t(tags "{tags}")\n' if tags else ''
    return (f'\t(footprint "{fpid}"\n\t\t(layer "{layer}")\n\t\t(at 0 0)\n{tags}{props}'
            f'\t\t(attr {attr})\n{pad}\t)\n')


def board(path, *fps):
    path.write_text('(kicad_pcb\n\t(version 20250114)\n\t(layers\n\t\t(0 "F.Cu" signal)\n'
                    '\t\t(4 "In1.Cu" signal)\n\t\t(6 "In2.Cu" signal)\n\t\t(2 "B.Cu" signal)\n'
                    '\t\t(25 "Edge.Cuts" user)\n\t)\n' + ''.join(fps) + ')\n')
    return str(path)


def demo_board(tmp_path):
    return board(
        tmp_path / 'b.kicad_pcb',
        footprint('R1', 'R:R_0603', '10k', LCSC='C25804'),
        footprint('R2', 'R:R_0603', '4k7', layer='B.Cu', LCSC='C25804'),
        footprint('U1', 'P:SOT-23', 'LDO'),
        footprint('C1', 'C:C_0402', '100n', LCSC='CL05B104'),
        footprint('W1', 'p:WirePads_1x02', attr='through_hole'),
        footprint('TP1', 'p:Pad', attr='smd exclude_from_bom'),
        footprint('D1', 'L:LED', attr='smd dnp', LCSC='C1'),
        footprint('J1', 'C:Header', attr='through_hole'),
        footprint('H1', 'MountingHole:MountingHole_3.2mm', attr='through_hole'),
        footprint('G1', 'p:Logo', attr='smd', pads=0))


def test_copper_layers_and_parts(tmp_path):
    pcb = demo_board(tmp_path)
    assert fab.copper_layers(pcb) == ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu']
    parts = fab.board_parts(pcb)
    r2 = next(p for p in parts if p['ref'] == 'R2')
    assert r2['side'] == 'bottom' and r2['fields']['LCSC'] == 'C25804' and r2['pads'] == 2
    placed, left, found = fab.check_parts(parts, ('J1', 'J9'), 'LCSC', 'jlcpcb')
    assert [p['ref'] for p in placed] == ['C1', 'R1', 'R2', 'U1']
    assert dict(left) == {'D1': 'DNP', 'G1': 'no pads', 'H1': 'board feature MountingHole_3.2mm',
                          'J1': 'fab.exclude', 'TP1': 'excluded from the BOM',
                          'W1': 'board feature WirePads_1x02'}
    assert [(s, m) for s, m, _ in found] == [
        ('warning', 'fab.exclude names J9, not on the board'),
        ('error', 'no LCSC part number: U1'),
        ('error', 'LCSC values that are not LCSC numbers (C<digits>): C1 CL05B104'),
        ('warning', 'LCSC C25804 is on parts that differ in value: 10k on R1; 4k7 on R2: '
         'make the fields agree if they are one part, or give each part its own number')]
    _, _, found = fab.check_parts(parts, (), 'LCSC', 'generic')
    assert not any('not LCSC numbers' in m for _, m, _ in found)


def test_wire_pads_are_board_features(tmp_path):
    """Every kind of wire pad stays out of the house's files, with no part number asked:
    wire_pads()'s row and single pad, a renamed one known by its tags, KiCad's
    Connector_Wire.  A part tagged with 'wire' (a Samtec discrete wire terminal) is placed."""
    pcb = board(tmp_path / 'w.kicad_pcb',
                footprint('W1', 'p:WirePads_1x02_THT_P2.00mm_26AWG', attr='through_hole'),
                footprint('W2', 'p:WirePad_1x01_THT_26AWG', attr='through_hole', pads=1),
                footprint('W3', 'p:Battery_Leads', tags='wire pad solder 22AWG'),
                footprint('W4', 'Connector_Wire:SolderWire-0.5sqmm_1x01_D0.9mm_OD2.1mm',
                          attr='through_hole', pads=1, tags='connector wire 0.5sqmm'),
                footprint('J1', 'Connector_Samtec_MicroMate:Samtec_T1M-02-X-SV-L_1x02_P1.00mm',
                          tags='conn samtec discrete wire terminal'))
    placed, left, found = fab.check_parts(fab.board_parts(pcb), (), 'LCSC', 'jlcpcb')
    assert [p['ref'] for p in placed] == ['J1']
    assert dict(left) == {
        'W1': 'board feature WirePads_1x02_THT_P2.00mm_26AWG',
        'W2': 'board feature WirePad_1x01_THT_26AWG', 'W3': 'board feature Battery_Leads',
        'W4': 'board feature SolderWire-0.5sqmm_1x01_D0.9mm_OD2.1mm'}
    assert [m for _, m, _ in found] == ['no LCSC part number: J1']


def test_order_breaking_parts(tmp_path):
    """Unannotated and duplicate refs are errors; every problem names its part."""
    pcb = board(tmp_path / 'd.kicad_pcb',
                footprint('R1', 'R:R_0603', '10k', LCSC='C25804'),
                footprint('R1', 'R:R_0805', '1k', LCSC='C17513'),
                footprint('R?', 'R:R_0603', '22k', LCSC='C31850'),
                footprint('C1', 'C:C_0402', '100n'))
    problems = []
    _, _, found = fab.check_parts(fab.board_parts(pcb), (), 'LCSC', 'jlcpcb', problems)
    assert [(s, m) for s, m, _ in found] == [
        ('error', 'not annotated: R? 22k'),
        ('error', 'duplicate references: R1 (2 footprints)'),
        ('error', 'no LCSC part number: C1')]
    assert [(p['ref'], p['footprint'], p['problem']) for p in problems] == [
        ('R?', 'R_0603', 'not annotated'),
        ('R1', 'R_0603', 'duplicate reference (2 footprints)'),
        ('R1', 'R_0805', 'duplicate reference (2 footprints)'),
        ('C1', 'C_0402', 'no LCSC part number')]


def fake_kicad(monkeypatch):
    def gerbers(pcb, outdir, board=None, sides='both'):
        import os
        os.makedirs(outdir, exist_ok=True)
        path = os.path.join(outdir, 'b-F_Cu.gtl')
        open(path, 'w').write('G04*\n')
        return [path]
    monkeypatch.setattr(fab, 'gerbers', gerbers)
    monkeypatch.setattr(fab, 'kicad_version', lambda: (10, 0, 5))
    monkeypatch.setattr(fab, 'positions', lambda pcb: {
        r: dict(x=1, y=-2, rot=0.0, side='top', value='', package='')
        for r in ('C1', 'R1', 'R2', 'U1')})


def test_make_stops_before_writing(tmp_path, monkeypatch):
    fake_kicad(monkeypatch)
    pcb, out = demo_board(tmp_path), tmp_path / 'fab'
    r = fab.make(pcb, out, exclude=('J1',), preview=False)
    assert r.stopped and not r.ok and r.files == [] and not out.exists()
    assert ('U1', 'error', 'no LCSC part number') in [
        (p['ref'], p['severity'], p['problem']) for p in r.problems]
    text = r.text()
    assert '\033[' not in text and text.splitlines()[-1].startswith('  STOPPED: the order')
    assert text.index('ERROR') < text.index('WARNING')
    assert '    U1  LDO   SOT-23  no LCSC part number' in text.splitlines()
    assert '\033[1;31m' in r.text(color=True)
    assert r.as_dict()['stopped'] is True and r.as_dict()['uploads'] == {}

    r = fab.make(pcb, out, exclude=('J1',), preview=False, force=True)
    assert not r.stopped and not r.ok
    assert {k: v.rsplit('/', 1)[-1] for k, v in r.uploads.items()} == {
        'gerbers': 'b-gerbers.zip', 'bom': 'b-bom.csv', 'cpl': 'b-cpl.csv'}
    assert 'assembly order: the CPL / pick-and-place / position file' in r.text()
    assert rows(out / 'b-cpl.csv')[1:] == [['C1', '1.0000mm', '-2.0000mm', 'Top', '0'],
                                           ['R1', '1.0000mm', '-2.0000mm', 'Top', '0'],
                                           ['R2', '1.0000mm', '-2.0000mm', 'Top', '0'],
                                           ['U1', '1.0000mm', '-2.0000mm', 'Top', '0']]

    r = fab.make(pcb, out, assembly=False, preview=False)   # bare board: nothing to stop it
    assert r.ok and not r.stopped and list(r.uploads) == ['gerbers']


def rows(path):
    with open(path, newline='') as f:
        return list(csv.reader(f))


def test_bom_and_cpl(tmp_path):
    parts = fab.board_parts(demo_board(tmp_path))
    placed = [p for p in parts if p['ref'] in ('R1', 'R2', 'C1')]
    placed[0]['fields']['Rotation Offset'] = '90'           # C1
    placed[2]['value'] = '10k'                               # R2 now groups with R1
    for p in placed[1:]:
        p['fields'].update(MPN='RC0603FR-0710KL', mfr='Yageo',   # aliases, any case
                           Rating=' 1% 0.1W ')
    placed[0]['fields'].update(Rating='16V X7R', Volts='50V C0G')
    fab.bom_csv(placed, tmp_path / 'bom.csv')
    assert rows(tmp_path / 'bom.csv') == [
        ['Comment', 'Designator', 'Footprint', 'LCSC Part #', 'Manufacturer', 'MPN', 'Rating'],
        ['100n', 'C1', 'C_0402', 'CL05B104', '', '', '16V X7R'],
        ['10k', 'R1,R2', 'R_0603', 'C25804', 'Yageo', 'RC0603FR-0710KL', '1% 0.1W']]
    fab.bom_csv(placed, tmp_path / 'v.csv', rating_field='Volts')   # bom.rating_field
    assert [r[-1] for r in rows(tmp_path / 'v.csv')] == ['Rating', '50V C0G', '']
    fab.bom_csv(placed, tmp_path / 'g.csv', 'generic')
    assert rows(tmp_path / 'g.csv')[2] == ['R1,R2', '10k', 'R_0603', '2', 'C25804', 'Yageo',
                                           'RC0603FR-0710KL', '1% 0.1W']
    fab.bom_csv(placed, tmp_path / 'g.csv', 'generic', 'MPN')   # MPN header once
    assert rows(tmp_path / 'g.csv')[0] == ['Reference', 'Value', 'Footprint', 'Qty', 'MPN',
                                           'Manufacturer', 'Rating']
    placed[2]['fields']['Rating'] = '5% 0.1W'               # a different rating: its own row
    fab.bom_csv(placed, tmp_path / 'bom.csv')
    assert [r[1] for r in rows(tmp_path / 'bom.csv')[1:]] == ['C1', 'R1', 'R2']
    placed[2]['fields'].update(Rating='1% 0.1W', MPN='RC0603JR-0710KL')  # a different part
    fab.bom_csv(placed, tmp_path / 'bom.csv')
    assert [r[1] for r in rows(tmp_path / 'bom.csv')[1:]] == ['C1', 'R1', 'R2']
    pos = {'C1': dict(x=1, y=-2, rot=-90.0, side='top', value='100n', package='C_0402'),
           'R1': dict(x=3.25, y=-4, rot=0.0, side='top', value='10k', package='R_0603'),
           'R2': dict(x=5, y=-6, rot=180.0, side='bottom', value='10k', package='R_0603')}
    assert fab.cpl_csv(placed, pos, tmp_path / 'cpl.csv') == []
    assert rows(tmp_path / 'cpl.csv') == [
        ['Designator', 'Mid X', 'Mid Y', 'Layer', 'Rotation'],
        ['C1', '1.0000mm', '-2.0000mm', 'Top', '0'], ['R1', '3.2500mm', '-4.0000mm', 'Top', '0'],
        ['R2', '5.0000mm', '-6.0000mm', 'Bottom', '180']]
    placed[2]['fields'].update(MPN='', mfr='')              # the same part, MPN only on R1
    fab.bom_csv(placed, tmp_path / 'bom.csv')
    assert rows(tmp_path / 'bom.csv')[2] == ['10k', 'R1,R2', 'R_0603', 'C25804', 'Yageo',
                                             'RC0603FR-0710KL', '1% 0.1W']
    placed[1]['fields']['Rotation Offset'] = 'ninety'
    del pos['R2']
    assert [m for _, m, _ in fab.cpl_csv(placed, pos, tmp_path / 'cpl.csv')] == [
        "R1: Rotation Offset 'ninety' is not a number", 'R2: kicad-cli gave it no position']


def test_plot_needs_layers_for_a_board(capsys, tmp_path):
    pcb = board(tmp_path / 'b.kicad_pcb')
    assert main(['pcb', 'plot', pcb, '-o', str(tmp_path / 'x.png'), '--json']) == 2
    assert '--layers' in json.loads(capsys.readouterr().out)['message']


HOUSE_TOML = '''
[project.fab]
house = "mine"
part_field = "MPN"

[project.fab.houses.mine]
bom = { Parts = "refs", Count = "qty", "{part_field}" = "part", Maker = "field:Manufacturer" }
cpl = { Part = "ref", X = "x", Y = "y", Angle = "rot", Face = "side" }
units = " mm"
sides = ["T", "B"]
part_number = '[A-Z0-9-]+'
part_number_name = "upper-case MPNs"
'''


def test_project_house_profile(tmp_path, capsys):
    from kicad_harness import project
    project.init(tmp_path, 'b')
    (tmp_path / 'kicad-harness.toml').write_text(
        '[project]\nname = "b"\nschema_version = 1\n' + HOUSE_TOML)
    f = project.load(tmp_path).config.fab
    house = f.profile()
    assert house.name == 'mine' and f.profile('jlcpcb').part_number == r'C\d+'
    parts = fab.board_parts(demo_board(tmp_path))
    for p in parts:
        p['fields']['MPN'] = 'c25804' if p['ref'] == 'R2' else 'X1'
        p['fields']['Manufacturer'] = 'Acme'
    placed, _, found = fab.check_parts(parts, (), 'MPN', house)
    assert [m for _, m, _ in found if 'not upper' in m] == [
        'MPN values that are not upper-case MPNs: R2 c25804']
    fab.bom_csv(placed, tmp_path / 'bom.csv', house, 'MPN')
    assert rows(tmp_path / 'bom.csv')[:2] == [['Parts', 'Count', 'MPN', 'Maker'],
                                              ['C1', '1', 'X1', 'Acme']]
    pos = {p['ref']: dict(x=1, y=2, rot=90.0, side=p['side'], value='', package='')
           for p in placed}
    fab.cpl_csv(placed, pos, tmp_path / 'cpl.csv', house)
    assert rows(tmp_path / 'cpl.csv')[:2] == [['Part', 'X', 'Y', 'Angle', 'Face'],
                                              ['C1', '1.0000 mm', '2.0000 mm', '90', 'T']]
    assert ['R2', '1.0000 mm', '2.0000 mm', '90', 'B'] in rows(tmp_path / 'cpl.csv')
    assert main(['pcb', 'fab', str(tmp_path), '--house', 'nope', '--json']) == 2
    assert 'one of generic, jlcpcb, mine' in json.loads(capsys.readouterr().out)['message']


def test_house_profile_errors():
    import pytest
    from pydantic import ValidationError

    from kicad_harness import houses, project
    assert houses.house_names() == ['generic', 'jlcpcb']
    with pytest.raises(ValidationError, match='unknown board house'):
        project.Fab(house='nope')
    with pytest.raises(ValidationError, match='unknown columns colour'):
        houses.House(bom={'A': 'colour'}, cpl={})
    with pytest.raises(ValidationError):
        houses.House(bom={}, cpl={}, part_number='C(')


def test_single_sided_layers_and_back_side_use(tmp_path):
    pcb = demo_board(tmp_path)
    assert fab.fab_layers(pcb, sides='top') == ['F.Cu', 'F.Mask', 'F.Silkscreen', 'F.Paste',
                                                'Edge.Cuts']
    assert 'B.Mask' in fab.fab_layers(pcb) and 'In1.Cu' in fab.fab_layers(pcb)
    assert fab.back_side_use(pcb) == ['R2 on the back']
    tht = footprint('J1', 'C:Header').replace(
        'smd rect (at 0 0) (size 1 1) (layers "F.Cu")',
        'thru_hole circle (at 0 0) (size 1.7 1.7) (drill 1) (layers "*.Cu" "*.Mask")')
    assert fab.back_side_use(board(tmp_path / 'h.kicad_pcb', tht)) == ['J1 pad 1: plated hole']
    top = board(tmp_path / 't.kicad_pcb', footprint('R1', 'R:R_0603'),
                '\t(segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net 1))\n')
    assert fab.back_side_use(top) == []
    back = board(tmp_path / 'u.kicad_pcb',
                 '\t(segment (start 0 0) (end 1 0) (width 0.2) (layer "B.Cu") (net 1))\n'
                 '\t(via (at 0 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))\n')
    assert fab.back_side_use(back) == ['1 segment on B.Cu', '1 vias']


def test_manifest_and_verify(tmp_path, monkeypatch):
    """make() writes a manifest of the board and files; verify() makes them again and
    compares them, dates left out."""
    fake_kicad(monkeypatch)
    pcb, out = demo_board(tmp_path), tmp_path / 'fab'
    kw = dict(exclude=('C1', 'J1', 'U1'))
    r = fab.make(pcb, out, preview=False, **kw)
    assert r.ok, r.text()
    m = json.loads((out / 'b-manifest.json').read_text())
    assert m['board'] == 'b.kicad_pcb' and m['board_sha256'] == fab.sha256(pcb)
    assert m['kicad'] == '10.0.5' and m['git'] is None and m['exclude'] == ['C1', 'J1', 'U1']
    assert sorted(m['files']) == ['b-bom.csv', 'b-cpl.csv', 'b-gerbers.zip',
                                  'gerbers/b-F_Cu.gtl']
    assert 'what made these files, not uploaded' in r.text()
    assert 'manifest' not in r.uploads

    v = fab.verify(pcb, out, **kw)
    assert v.ok and {st for _, st in v.files} == {'same'}, v.text()
    # No part uses this field, so the regenerated bytes alone cannot detect the change.
    changed = fab.verify(pcb, out, rotation_field='Other', **kw)
    assert not changed.ok and 'setting rotation_field' in changed.text()
    assert not os.path.exists(out / 'b-top.png')            # verify writes nothing there

    g = out / 'gerbers' / 'b-F_Cu.gtl'                       # only the date changed: same
    g.write_text('G04 Created by KiCad (PCBNEW 10.0.5) date 2026-01-01 00:00:00*\nG04*\n')
    (out / 'gerbers' / 'b-B_Cu.gbl').write_text('G04*\n')    # a stray layer
    (out / 'b-bom.csv').write_text('edited\n')
    v = fab.verify(pcb, out, **kw)
    assert dict(v.files) == {'gerbers/b-F_Cu.gtl': 'same', 'b-gerbers.zip': 'same',
                             'b-bom.csv': 'differs', 'b-cpl.csv': 'same',
                             'gerbers/b-B_Cu.gbl': 'extra'}
    assert not v.ok and 'NOT the files this board makes' in v.text()
    assert v.as_dict()['files'][0] == dict(path='b-bom.csv', status='differs')

    os.remove(out / 'b-manifest.json')
    v = fab.verify(pcb, out, **kw)
    assert v.manifest is None and 'predate the manifest' in v.findings[0][1]


def test_name_renames_every_file(tmp_path, monkeypatch):
    """make(name=...) names the uploads, the Gerbers and the manifest after name, not the
    board file; verify() and read_manifest() find them by the same name."""
    fake_kicad(monkeypatch)
    pcb, out = demo_board(tmp_path), tmp_path / 'fab'
    kw = dict(exclude=('C1', 'J1', 'U1'), name='b-revB')
    r = fab.make(pcb, out, preview=False, **kw)
    assert r.ok, r.text()
    m = fab.read_manifest(pcb, str(out), 'b-revB')
    assert m['name'] == 'b-revB' and m['board'] == 'b.kicad_pcb'
    assert sorted(m['files']) == ['b-revB-bom.csv', 'b-revB-cpl.csv', 'b-revB-gerbers.zip',
                                  'gerbers/b-revB-F_Cu.gtl']
    assert fab.read_manifest(pcb, str(out)) is None
    v = fab.verify(pcb, out, **kw)
    assert v.ok and {st for _, st in v.files} == {'same'}, v.text()
    assert fab.renamed('other.gtl', pcb, 'b-revB') == 'other.gtl'
    try:
        fab.make(pcb, out, name='../x')
        raise AssertionError('a path as name')
    except ValueError:
        pass


def test_same_output_leaves_out_dates(tmp_path):
    a, b = tmp_path / 'a-PTH.drl', tmp_path / 'b-PTH.drl'
    a.write_bytes(b'M48\n; DRILL file KiCad 10.0.5 date 2026-11-02T14:53:36\nT1C0.300\n')
    b.write_bytes(b'M48\n; DRILL file KiCad 10.0.5 date 2026-11-03T09:00:00\nT1C0.300\n')
    assert fab.same_output(str(a), str(b))
    b.write_bytes(b'M48\n; DRILL file KiCad 10.0.5 date 2026-11-03T09:00:00\nT1C0.350\n')
    assert not fab.same_output(str(a), str(b))
    c, d = tmp_path / 'a.csv', tmp_path / 'b.csv'               # not a Gerber: every byte
    c.write_text('G04 Created by KiCad x date 1*\n')
    d.write_text('G04 Created by KiCad x date 2*\n')
    assert not fab.same_output(str(c), str(d))


def test_git_state(tmp_path):
    def git(*a):
        subprocess.run(['git', '-C', str(tmp_path), *a], check=True, capture_output=True)
    pcb = demo_board(tmp_path)
    assert fab.git_state(pcb) is None
    git('init', '-q')
    git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'x')
    (tmp_path / 'fab').mkdir()
    (tmp_path / 'fab' / 'b-bom.csv').write_text('a\n')
    git('add', '.')
    git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'board')
    s = fab.git_state(pcb, str(tmp_path / 'fab'))
    assert len(s['commit']) == 40 and not s['dirty']
    (tmp_path / 'fab' / 'b-bom.csv').write_text('b\n')        # the output folder: not dirty
    assert not fab.git_state(pcb, str(tmp_path / 'fab'))['dirty']
    (tmp_path / 'b.kicad_pcb').write_text('(kicad_pcb)\n')
    assert fab.git_state(pcb, str(tmp_path / 'fab'))['dirty']


def test_zone_fills_skips_a_board_without_zones(tmp_path):
    assert fab.zone_fills(demo_board(tmp_path), []) == []        # no kicad-cli call



def test_part_number_conflict_names_the_field(tmp_path):
    """One part number on parts whose fields are spelt differently: the warning names the
    field that disagrees and the refs with each value; a field left empty on some parts
    is no conflict."""
    pcb = board(tmp_path / 't.kicad_pcb',
                footprint('C1', 'C:C_0402', '100n', LCSC='C1525', MPN='CL05B104KO5NNNC',
                          Manufacturer='Samsung', Rating='16V X7R'),
                footprint('C2', 'C:C_0402', '100n', LCSC='C1525', Rating='16V X7R'),
                footprint('C3', 'C:C_0402', '100n', LCSC='C1525', Rating='16V'),
                footprint('C4', 'C:C_0603', '4n7', LCSC='C53987', Manufacturer='Fenghua'),
                footprint('C5', 'C:C_0603', '4n7', LCSC='C53987', Manufacturer='FH'))
    _, _, found = fab.check_parts(fab.board_parts(pcb), (), 'LCSC', 'jlcpcb')
    tail = ': make the fields agree if they are one part, or give each part its own number'
    assert [m for _, m, _ in found] == [
        'LCSC C1525 is on parts that differ in rating: 16V X7R on C1, C2; 16V on C3' + tail,
        'LCSC C53987 is on parts that differ in manufacturer: Fenghua on C4; FH on C5' + tail]


def test_one_part_number_with_label_values(tmp_path):
    """Terminals whose value is a label ("24 V in", "CAN") but share part number and MPN
    are one part: one BOM row, no "different parts" warning."""
    pcb = board(tmp_path / 't.kicad_pcb',
                footprint('J1', 'T:TB_2P', '24 V in', LCSC='C918120', MPN='DB125-2P'),
                footprint('J2', 'T:TB_2P', 'CAN', LCSC='C918120', MPN='DB125-2P'),
                footprint('R1', 'R:R_0603', '10k', LCSC='C25804'),
                footprint('R2', 'R:R_0603', '4k7', LCSC='C25804'))
    placed, _, found = fab.check_parts(fab.board_parts(pcb), (), 'LCSC', 'jlcpcb')
    assert [m for _, m, _ in found] == [
        'LCSC C25804 is on parts that differ in value: 10k on R1; 4k7 on R2: make the '
        'fields agree if they are one part, or give each part its own number']
    fab.bom_csv(placed, tmp_path / 'bom.csv')
    assert [r[:4] for r in rows(tmp_path / 'bom.csv')[1:]] == [
        ['DB125-2P', 'J1,J2', 'TB_2P', 'C918120'],
        ['10k', 'R1', 'R_0603', 'C25804'], ['4k7', 'R2', 'R_0603', 'C25804']]


def test_effective_order_settings_and_custom_columns(tmp_path):
    from kicad_harness import houses
    house = houses.profile('jlcpcb').model_copy(deep=True)

    def settings(rotation='Offset', rating='Rating', exclude=('J2', 'J1')):
        return fab.order_settings(house, True, 'LCSC', exclude, rotation, 'both', rating)
    base = settings()
    assert base == settings(exclude=['J1', 'J2', 'J1'])
    assert base != settings(rotation='Other')
    assert base != settings(rating='Voltage')
    house.cpl = dict(reversed(list(house.cpl.items())))
    assert base != settings()
    house.bom = {'Components': 'refs'}
    house.cpl = {'Part': 'ref'}
    (tmp_path / 'test-bom.csv').write_text('Components\n"R1,R2"\n')
    cpl = tmp_path / 'test-cpl.csv'
    cpl.write_text('Part\nR1\nR2\n')
    assert not fab.reference_errors(tmp_path, 'test', house, 'LCSC', ['R1', 'R2'])
    cpl.write_text('Part\nR1\nR1\n')
    errors = fab.reference_errors(tmp_path, 'test', house, 'LCSC', ['R1', 'R2'])
    assert len(errors) == 1 and 'R2' in errors[0] and 'duplicates 1' in errors[0]


def test_fab_choices(monkeypatch):
    from argparse import Namespace

    from kicad_harness.cli import fab_choices
    from kicad_harness.project import Fab

    args = Namespace(json=False, verify=False, non_interactive=False, files=None,
                     no_assembly=False, no_preview=False, house=None)
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('sys.stdout.isatty', lambda: True)
    answers = iter(['order', 'generic', 'boards', '', ''])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    house, assembly, preview, manual = fab_choices(args, Fab())
    assert (house.name, assembly, preview, manual) == ('generic', True, False, False)
    assert fab_choices(args, Fab())[1:] == (False, False, False)
    assert fab_choices(args, Fab()) == (Fab().profile(), True, True, True)
    args.json = True
    assert fab_choices(args, Fab(house='generic'))[0].name == 'generic'
    args.house = 'hand-solder'
    result = fab_choices(args, Fab(assembly=False, house='generic'))
    assert result == (Fab().profile(), True, True, True)


def test_hand_solder_numbers(tmp_path):
    parts = fab.board_parts(demo_board(tmp_path))
    for part in parts:
        part['fields'].pop('LCSC', None)
    _, _, findings = fab.check_parts(parts, hand_solder=True)
    assert any(level == 'warning' and 'no LCSC' in msg for level, msg, _ in findings)
    assert fab.order_errors({'hand_solder': True}, {})
