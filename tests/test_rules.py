import os
import re

import pytest

from kicad_harness import rules
from kicad_harness.rules import checks
from kicad_harness.sheet import Schematic


def test_catalogue():
    rs = rules.catalogue()
    ids = [r.id for r in rs]
    assert len(ids) == len(set(ids)) >= 12
    for r in rs:
        assert r.stage in rules.STAGES, r.id
        assert r.title and r.rule and r.why, r.id
        assert r.recipe is None or r.recipe.strip(), f'{r.id}: empty recipe'
        assert isinstance(r.auto, tuple) and isinstance(r.confirm, bool), r.id
        for name in r.auto:
            assert callable(getattr(checks, name, None)), f'{r.id}: no checker {name}'
    assert {r.mode for r in rs} >= {'auto', 'confirm', 'guidance'}


def test_markdown_lists_every_rule():
    md = rules.markdown()
    for r in rules.catalogue():
        assert f'### {r.id}. {r.title} ({r.mode})' in md
        assert f'*Why:* {r.why}' in md
    f2 = rules.get('F2')
    assert f'*With kicad-harness:* {f2.recipe}' in md
    assert 'Rule: ' in f2.text() and 'Rule' not in f2.text(full=False)
    table = rules.gate_table()
    assert '| process | P1 P3 |  | P2 |' in table and '| footprints | F2 F3 F4 | F1 |  |' in table


def test_docs_count_and_list_the_rules():
    root = os.path.join(os.path.dirname(__file__), '..')
    readme = open(os.path.join(root, 'README.md'), encoding='utf-8').read()
    book = open(os.path.join(root, 'docs', 'rulebook.md'), encoding='utf-8').read()
    rs = rules.catalogue()
    assert f'holds {len(rs)} design rules' in readme
    assert f'tests {sum(bool(r.auto) for r in rs)} of them' in readme
    assert f'The {len(rs)} rules by stage' in readme
    for r in rs:
        assert re.search(rf'[|·] {r.id} ', book), f'{r.id} is not in the docs/rulebook.md table'


def test_no_board_specific_text():
    """The rulebook is generic: no project names, refs or vendors' application details."""
    md = rules.markdown().lower()
    for word in ('foc', 'scanner', 'carrier', 'jetson', 'easyeda', 'drv83', 'stm32', 'pico'):
        assert word not in md, word


def test_get():
    assert rules.get('f3').auto == ('thermal_vias', 'wire_pads')
    assert rules.get('nope') is None


def schematic_with(path, *placed):
    """A schematic holding (ref, lib_id) symbols, enough for the symbol checks."""
    body = ''.join(f'\t(symbol (lib_id "{lib_id}") (at 0 0 0) (property "Reference" "{ref}" '
                   f'(at 0 0 0)) (property "Value" "x" (at 0 0 0)))\n' for ref, lib_id in placed)
    path.write_text(f'(kicad_sch\n\t(version 20250114)\n\t(lib_symbols)\n{body})\n')


def symbol_context(tmp_path, *placed):
    from kicad_harness import project
    project.init(tmp_path / 'p', 'p')
    p = project.load(tmp_path / 'p')
    schematic_with(tmp_path / 'p' / 'p.kicad_sch', *placed)
    return checks.Context(p)


def test_stock_symbol_rules_symdir(tmp_path, stock):
    ctx = symbol_context(tmp_path, ('J1', 'Connector_Generic:Conn_01x02'), ('R1', 'p:R'),
                         ('J2', 'p:MyConn'), ('U1', 'Regulator_Linear:REG-33'))
    assert [m for _, m, _ in checks.stock_symbols(ctx)] == [
        'R1 uses project symbol p:R; stock Device:R exists']
    assert [m.split(':')[0] for _, m, _ in checks.connector_symbols(ctx)] == [
        'J2 uses custom symbol p']


def test_stock_symbol_rules_skip_without_stock(tmp_path, monkeypatch):
    monkeypatch.setenv('KICAD11_SYMBOL_DIR', str(tmp_path / 'none'))
    ctx = symbol_context(tmp_path, ('J1', 'Connector_Generic:Conn_01x02'))
    for check in (checks.stock_symbols, checks.connector_symbols):
        with pytest.raises(checks.Skip):
            check(ctx)


def test_datasheet_rule_skips_nothing_to_cite(tmp_path):
    from kicad_harness import project
    project.init(tmp_path, 'p')
    ctx = checks.Context(project.load(tmp_path))
    part = dict(value='x', fields={}, dnp=False, footprint='', lib_id='', in_bom=True)
    ctx.__dict__['exported'] = ({}, {
        'J1': dict(part, datasheet=''), 'J2': dict(part, datasheet='N/A'),
        'J3': dict(part, datasheet='none'), 'J4': dict(part, datasheet='', in_bom=False)})
    assert [m for _, m, _ in checks.datasheets(ctx)] == ['J1 x: no Datasheet field']


def wire_context(tmp_path, *pads, mount='hole', name='WirePads_x'):
    from kicad_harness import project
    from kicad_harness.footprint import FootprintInfo
    project.init(tmp_path, 'p')
    ctx = checks.Context(project.load(tmp_path))
    ctx.cfg.fab.wire_mount = mount
    ctx.__dict__['project_footprints'] = {f'p:{name}': FootprintInfo(name, pads=list(pads))}
    ctx.__dict__['used_stock_footprints'] = {}
    return ctx


def test_wire_pads_measure_pad_shape(tmp_path):
    from kicad_harness.footprint import PadInfo
    smd = dict(type='smd', shape='rect', layers=('F.Cu', 'F.Mask'))
    # 1 x 3 mm pads, 3.2 mm apart along their long side: 0.2 mm of copper between them
    for rot, at in ((0, (0, 3.2)), (90, (3.2, 0))):
        ctx = wire_context(tmp_path / str(rot), PadInfo('1', x=0, y=0, w=1, h=3, rot=rot, **smd),
                           PadInfo('2', x=at[0], y=at[1], w=1, h=3, rot=rot, **smd))
        assert [m for _, m, _ in checks.wire_pads(ctx)] == [
            'p:WirePads_x: pads 1/2 0.20 mm apart (>= 0.5)'], rot
    tht = dict(type='thru_hole', shape='circle', w=1.2, h=1.2, drill=0.7, layers=('*.Cu',))
    ctx = wire_context(tmp_path / 'c', PadInfo('1', x=0, y=0, **tht),
                       PadInfo('2', x=2, y=0, **tht))
    assert checks.wire_pads(ctx) == []


def test_wire_pads_only_wire_footprints(tmp_path):
    """'wire' inside another word (a vendor's name) makes no wire-pad footprint; 'wire' as
    a word of the name or tags does."""
    from kicad_harness.footprint import PadInfo
    pad = PadInfo('1', 'thru_hole', 'circle', 0, 0, 2.0, 2.0, drill=1.3, layers=('*.Cu',))
    ctx = wire_context(tmp_path / 'a', pad, name='BNC_BatWireless_X_16AWG')
    assert checks.wire_pads(ctx) == []
    ctx = wire_context(tmp_path / 'b', pad, name='Wire_Solder_16AWG')
    assert [m for _, m, _ in checks.wire_pads(ctx)] == [
        'p:Wire_Solder_16AWG: pad 1 drill 1.3 mm < 1.6 mm for 16 AWG']


def test_wire_footprints_and_board_features():
    """One test of what a wire pad is, for F2, F3 and the fab files alike: wire_pads()'s
    names (a row and the single pad), KiCad's Connector_Wire, 'wire' as a word of the name,
    or 'wire pad' in the tags.  Stock parts tagged with 'wire' (Samtec's discrete wire
    terminals, Wuerth's flat-wire inductors, wire-loop test points) are not wire pads."""
    from kicad_harness.footprint import is_board_feature, is_wire_footprint
    for name, tags in (('p:WirePads_1x02_P5.00mm_16AWG', ''), ('p:WirePad_1x01_THT_26AWG', ''),
                       ('Connector_Wire:SolderWire-0.5sqmm_1x01_D0.9mm_OD2.1mm', ''),
                       ('Connector_Wire:SolderWirePad_1x01_SMD_1x2mm', ''),
                       ('p:Wire_Solder_16AWG', ''), ('p:Pads_x', 'two wire pads'),
                       ('p:Battery_Leads', 'wire pad solder 22AWG')):
        assert is_wire_footprint(name, tags) and is_board_feature(name, tags), name
    for name, tags in (('p:Cable_Wireless_Module', 'wireless'),
                       ('Connector_Samtec_MicroMate:Samtec_T1M-02-X-SV-L_1x02_P1.00mm',
                        'conn samtec discrete wire terminal'),
                       ('Inductor_SMD:L_Wuerth_HCI-1890', 'flat-wire shielded Wuerth SMT'),
                       ('Resistor_THT:R_Bare_Metal_Element_L16.3mm',
                        'Resistor Bare Metal Strip Wire Horizontal')):
        assert not is_wire_footprint(name, tags) and not is_board_feature(name, tags), name
    assert is_wire_footprint('TestPoint:TestPoint_Loop_D2.50mm_Drill1.0mm',
                             'test point wire loop bead') is False
    for name in ('TestPoint:TestPoint_Pad_1.0x1.0mm', 'MountingHole:MountingHole_3.2mm_M3',
                 'Fiducial:Fiducial_1mm_Mask2mm', 'NetTie:NetTie-2_SMD_Pad0.5mm',
                 'Jumper:SolderJumper-2_P1.3mm_Open_Pad1.0x1.5mm'):
        assert is_board_feature(name), name


def test_wire_pads_surface_mount(tmp_path):
    from kicad_harness.footprint import PadInfo
    ctx = wire_context(tmp_path / 'a', PadInfo('1', 'thru_hole', 'circle', 0, 0, 1.2, 1.2,
                                               drill=0.7, layers=('*.Cu',)), mount='surface')
    assert ['plated wire holes' in m for _, m, _ in checks.wire_pads(ctx)] == [True]
    ctx = wire_context(tmp_path / 'b', PadInfo('1', 'smd', 'rect', 0, 0, 1.0, 1.5,
                                               layers=('F.Cu',)), mount='surface')
    assert [m for _, m, _ in checks.wire_pads(ctx)] == [
        'p:WirePads_x: pad 1 1.0 x 1.5 mm < 1.0 x 2.2 mm for 26 AWG']


def test_wire_pads_surface_size_is_the_projects(tmp_path):
    """F3 checks a surface pad against the project's fab.wire_smd, not only the default."""
    from kicad_harness.footprint import PadInfo
    pad = PadInfo('1', 'smd', 'rect', 0, 0, 0.55, 1.3, layers=('F.Cu', 'F.Mask'))
    ctx = wire_context(tmp_path / 'a', pad, mount='surface', name='WirePad_1x01_SMD_30AWG')
    assert [m for _, m, _ in checks.wire_pads(ctx)] == [
        'p:WirePad_1x01_SMD_30AWG: pad 1 0.55 x 1.3 mm < 0.85 x 2.0 mm for 30 AWG']
    ctx = wire_context(tmp_path / 'b', pad, mount='surface', name='WirePad_1x01_SMD_30AWG')
    ctx.cfg.fab.wire_smd.margin, ctx.cfg.fab.wire_smd.lap = 0.15, 2
    ctx.cfg.fab.wire_smd.end, ctx.cfg.fab.wire_smd.min_len = 0.8, 1.2
    assert checks.wire_pads(ctx) == []


def test_wire_pads_double_sided(tmp_path):
    """Surface pads on both sides joined by stitching vias: the vias are no wire holes, the
    sides of one pad are no gap, and a gauge in the name sets the pad size."""
    from kicad_harness.footprint import PadInfo
    pads = []
    for num, x in (('1', 0), ('2', 3.0)):
        pads += [PadInfo(num, 'smd', 'rect', x, 0, 1.9, 4.9, layers=('F.Cu', 'F.Mask')),
                 PadInfo(num, 'smd', 'rect', x, 0, 1.9, 4.9, layers=('B.Cu', 'B.Mask')),
                 PadInfo(num, 'thru_hole', 'circle', x, 1.0, 0.5, 0.5, drill=0.3,
                         layers=('*.Cu',))]
    ctx = wire_context(tmp_path / 'a', *pads, mount='surface', name='WirePads_2_16AWG')
    assert checks.wire_pads(ctx) == []
    ctx = wire_context(tmp_path / 'b', *pads, mount='surface', name='WirePads_2_12AWG')
    assert [m for _, m, _ in checks.wire_pads(ctx)] == [
        'p:WirePads_2_12AWG: pad 1 1.9 x 4.9 mm < 2.65 x 7.15 mm for 12 AWG']


def test_connector_rule_without_stock(tmp_path, monkeypatch):
    monkeypatch.setenv('KICAD11_SYMBOL_DIR', str(tmp_path / 'none'))
    ctx = symbol_context(tmp_path, ('J1', 'Connector_Generic:Conn_01x05'), ('J2', 'p:MyConn'))
    # the project's own library (p, in its sym-lib-table) is custom; J1 can't be told
    assert [(s, m.split(':')[0]) for s, m, _ in checks.connector_symbols(ctx)] == [
        ('warning', 'J2 uses custom symbol p'), ('info', 'not checked, no stock symbols')]
    ctx = symbol_context(tmp_path / 'b', ('J1', 'Connector_Generic:Conn_01x05'))
    with pytest.raises(checks.Skip, match='J1'):
        checks.connector_symbols(ctx)


def text_pdf(path, text='Typical application circuit and electrical characteristics'):
    """A one-page PDF with `text` (a line, or a list of lines) on it; text=None: a page
    with no text, like a scan."""
    lines = [text] if isinstance(text, str) else text or []
    stream = 'BT /F1 10 Tf 12 TL 72 720 Td ' + ' '.join(
        f"({x}) Tj T*" for x in lines) + ' ET' if lines else ''
    objs = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
            '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R '
            '/Resources << /Font << /F1 5 0 R >> >> >>',
            f'<< /Length {len(stream)} >>\nstream\n{stream}\nendstream',
            '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    out, offsets = '%PDF-1.4\n', []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f'{i} 0 obj\n{o}\nendobj\n'
    xref = len(out)
    out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'
    out += ''.join(f'{o:010d} 00000 n \n' for o in offsets)
    out += f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(out.encode())


def test_datasheet_rule_matches_part_numbers_and_pdfs(tmp_path):
    from kicad_harness import project
    project.init(tmp_path, 'p')
    for f in ('TPS54331_Buck_TI-SLVS839.pdf', 'LM358_OpAmp_TI-SNOSBT3.pdf',
              'BAT54_Schottky_Nexperia.pdf', 'Board_Mount_Spec.pdf'):
        text_pdf(tmp_path / 'datasheets' / f)
    ctx = checks.Context(project.load(tmp_path))
    part = dict(fields={}, dnp=False, footprint='', lib_id='', in_bom=True, datasheet='x')
    ctx.__dict__['exported'] = ({}, {
        'U1': dict(part, value='TPS54331DR'), 'U2': dict(part, value='MS5611-01BA03'),
        'U3': dict(part, value='MS5611-01BA03'), 'D1': dict(part, value='BAT54'),
        'J1': dict(part, value='Conn', fields={'MPN': 'SM04B-GHS-TB'}),
        'C1': dict(part, value='10u', fields={'MPN': 'GRM188R61A106'}),   # passives: no PDF
        'H1': dict(part, value='M3', datasheet='datasheets/Board_Mount_Spec.pdf')})
    assert [m for _, m, _ in checks.datasheets(ctx)] == [
        'J1 SM04B-GHS-TB: no datasheet PDF found in datasheets',
        'U2, U3 MS5611-01BA03: no datasheet PDF found in datasheets',
        'datasheets/LM358_OpAmp_TI-SNOSBT3.pdf: no part in the schematic uses it '
        '(a wrong part number, or a part taken out?)']


@pytest.mark.skipif(not checks.pdftool.text_tool(), reason='needs pdftotext (poppler) or macOS')
def test_datasheet_rule_flags_pdfs_without_text(tmp_path):
    from kicad_harness import project
    project.init(tmp_path, 'p')
    text_pdf(tmp_path / 'datasheets' / 'BSC057N08NS3_MOSFET_Infineon.pdf', text=None)
    text_pdf(tmp_path / 'datasheets' / 'LM358_OpAmp_TI-SNOSBT3.pdf')
    (tmp_path / 'datasheets' / 'TPS54331_Buck_TI-SLVS839.pdf').write_bytes(b'not a pdf')
    ctx = checks.Context(project.load(tmp_path))
    part = dict(fields={}, dnp=False, footprint='', lib_id='', in_bom=True, datasheet='x')
    ctx.__dict__['exported'] = ({}, {'Q1': dict(part, value='BSC057N08NS3'),
                                     'U1': dict(part, value='LM358'),
                                     'U2': dict(part, value='TPS54331DR')})
    assert [m.split(' (')[0] for _, m, _ in checks.datasheets(ctx)] == [
        'datasheets/BSC057N08NS3_MOSFET_Infineon.pdf: no text in it',
        "datasheets/TPS54331_Buck_TI-SLVS839.pdf: can't be read"]


@pytest.mark.skipif(not checks.pdftool.text_tool(), reason='needs pdftotext (poppler) or macOS')
def test_description_values_are_looked_up_in_the_datasheet(tmp_path):
    from kicad_harness import project
    project.init(tmp_path / 'p', 'p')
    root = tmp_path / 'p'
    text_pdf(root / 'datasheets' / 'BSC057N08NS3_MOSFET_Infineon.pdf', [
        'Drain-source voltage        VDS      80             V',
        'Drain-source on-state resistance  RDS(on)  -  4.7  5.7  mOhm',
        'Gate charge total           Qg       -     28    37     nC',
        'Gate threshold voltage 2 V at ID = 31 uA'])
    # sorts first and shares 'BSC05' with the part: the best match is still the one above
    text_pdf(root / 'datasheets' / 'BSC050N03LS_MOSFET_Infineon.pdf', 'no values here')
    sch = root / 'p.kicad_sch'
    sym = lambda ref, desc: (
        f'\t(symbol (lib_id "{"Transistor_FET" if ref == "Q3" else "p"}:BSC057N08NS3") '
        f'(at 0 0 0) (property "Reference" "{ref}" (at 0 0 0)) (property "Value" '
        f'"BSC057N08NS3" (at 0 0 0)) (property "Description" "{desc}" (at 0 0 0)))\n')
    desc = '80V Vds, 5.7mOhm Rds(on), 31nC Qg, N-Channel MOSFET, TDSON-8'
    # Q3 is a stock symbol: its Description is KiCad's, and isn't looked up
    sch.write_text('(kicad_sch\n\t(version 20250114)\n\t(lib_symbols)\n'
                   f'{sym("Q2", desc)}{sym("Q1", desc)}{sym("Q3", desc + ", 99A")}'
                   f'{sym("#PWR01", "5V")})\n')
    ctx = checks.Context(project.load(root))
    assert [m for _, m, _ in checks.description_values(ctx)] == [
        'Q1, Q2 BSC057N08NS3: Description gives 31nC, not found in '
        'datasheets/BSC057N08NS3_MOSFET_Infineon.pdf: check it against the datasheet and '
        'take values from there']
    # a datasheet with no text (a scan, or text drawn as outlines): one finding, by eye
    text_pdf(root / 'datasheets' / 'BSC057N08NS3_MOSFET_Infineon.pdf', text=None)
    ctx = checks.Context(project.load(root))
    assert [m for _, m, _ in checks.description_values(ctx)] == [
        'Q1, Q2 BSC057N08NS3: Description gives 80V, 5.7mOhm, 31nC; '
        'datasheets/BSC057N08NS3_MOSFET_Infineon.pdf has no text to search: check them on '
        'its pages by eye, or get a text PDF']


def test_in_datasheet_merged_unit_cell():
    rows = ['  VDS   Drain-to-Source Voltage                     60        V',
            '        Continuous Drain Current (Package limited)  100',
            '',
            '        Continuous Drain Current (Silicon limited),',
            '  ID',
            '        TC = 25 C',
            '                                                     93        A',
            '        Continuous Drain Current                     15',
            '  PD    Power Dissipation                           3.2',
            '                                                              W']
    assert checks.in_datasheet(rows, '100', '', 'A')
    assert checks.in_datasheet(rows, '15', '', 'A') and checks.in_datasheet(rows, '3.2', '', 'W')
    assert not checks.in_datasheet(rows, '60', '', 'A')       # its row has its own unit
    assert not checks.in_datasheet(rows, '100', '', 'W')      # W is too far below


def test_drawing(tmp_path):
    ctx = symbol_context(tmp_path)
    sch = tmp_path / 'p' / 'p.kicad_sch'
    sch.write_text('(kicad_sch (version 20250114) (uuid "u") (lib_symbols) '
                   '(wire (pts (xy 50.8 50.8) (xy 53.34 50.8))) '
                   '(wire (pts (xy 53.34 50.8) (xy 55.88 53.34))))')
    assert checks.drawing(ctx) == [
        ('error', 'wire (53.34, 50.8)-(55.88, 53.34) is diagonal: draw it horizontal and '
         'vertical, with a corner point', 'p.kicad_sch')]


def test_drawing_border(tmp_path):
    ctx = symbol_context(tmp_path)
    sch = tmp_path / 'p' / 'p.kicad_sch'
    sch.write_text('(kicad_sch (version 20250114) (uuid "u") (paper "A4") (lib_symbols) '
                   '(wire (pts (xy 7.62 50.8) (xy 50.8 50.8))) '        # over the frame
                   '(wire (pts (xy 200.66 190.5) (xy 210.82 190.5))) '  # on the title block
                   '(wire (pts (xy 50.8 101.6) (xy 101.6 101.6))) '     # clear
                   '(rectangle (start 20.32 15.24) (end 60.96 40.64)))')  # 3.24 mm in
    assert checks.drawing(ctx) == [
        ('error', 'wire (7.62, 50.8)-(50.8, 50.8) is on or past the sheet border: keep it '
         '2.54 mm inside the frame', 'p.kicad_sch'),
        ('error', 'wire (200.66, 190.5)-(210.82, 190.5) is on the title block: keep it '
         '2.54 mm clear of it', 'p.kicad_sch')]
    sheet = Schematic.open(str(sch)).root
    assert sheet.page() == (297, 210)
    sheet.tree[3] = ['paper', 'A3', 'portrait']
    assert sheet.page() == (297, 420)


def test_sheet_links(tmp_path, stock):
    from kicad_harness.sheet import Schematic
    ctx = symbol_context(tmp_path)
    s = Schematic.new(ctx.p.schematic)
    sh = s.root
    sh.label('SCK', (25.4, 25.4), kind='global')            # one sheet: a local label will do
    sh.section('MCU', (12.7, 12.7), (50.8, 50.8))
    sh.place('Device:R', (25.4, 38.1), ref='R1')
    sh.place('Device:R', (38.1, 38.1), ref='R2')
    sh.place('Regulator_Linear:REG-33', (50.8, 50.8), ref='U1')
    sh.section('Pull-up', (76.2, 12.7), (25.4, 25.4))
    sh.place('Device:R', (88.9, 25.4), ref='R3')
    sh.power('power:GND', (88.9, 30.48))
    sh.section('Decoupling', (114.3, 12.7), (38.1, 25.4))    # an IC's capacitors, apart
    sh.place('Device:C', (120.65, 25.4), ref='C1')
    sh.place('Device:C', (133.35, 25.4), ref='C2')
    s.save()
    assert checks.sheet_links(ctx) == [
        ('info', 'section "Pull-up" holds only R3: draw it in the section of the IC it serves '
         '(Sheet.merge_sections)', 'p.kicad_sch'),
        ('info', 'section "Decoupling" holds only passives (C1, C2): draw support parts '
         '(decoupling, pull-ups, dividers) next to the pins they serve, in the section of '
         'that IC (Sheet.decoupling draws a bank); keep the section only for a circuit of '
         'its own, such as a filter', 'p.kicad_sch'),
        ('warning', "global label SCK on a one-sheet schematic: use local labels "
         "(Sheet.relabel(name, 'label'))", 'p.kicad_sch')]


def test_sheet_links_global(tmp_path, stock):
    from kicad_harness.sheet import Schematic
    ctx = symbol_context(tmp_path)
    s = Schematic.new(ctx.p.schematic)
    a = s.root.sheet('A', 'a.kicad_sch', (25.4, 25.4), (25.4, 12.7))
    b = s.root.sheet('B', 'b.kicad_sch', (63.5, 25.4), (25.4, 12.7))
    c = s.root.sheet('C', 'c.kicad_sch', (101.6, 25.4), (25.4, 12.7))
    for sh, names in ((a, ('SCK', 'MISO', 'RST')), (b, ('SCK', 'MOSI', 'RST')), (c, ('RST',))):
        for i, name in enumerate(names):
            sh.label(name, (25.4, 25.4 + 2.54 * i), kind='global')
    s.save()
    found = [f for f in checks.sheet_links(ctx)      # pinless blocks: see the next test
             if 'has no sheet pins' not in f[1]]
    assert found == [                                # RST reaches three sheets: fine
        ('info', 'global label MISO found on this sheet only: check the spelling (a misspelt '
         'name splits the net), or make it a local label', 'a.kicad_sch'),
        ('warning', 'global label SCK only joins a.kicad_sch and b.kicad_sch: link them '
         'through the hierarchy instead, a hierarchical label in the sub-sheet '
         "(Sheet.relabel(name, 'hierarchical')) and its sheet pin wired in the parent",
         'a.kicad_sch'),
        ('info', 'global label MOSI found on this sheet only: check the spelling (a misspelt '
         'name splits the net), or make it a local label', 'b.kicad_sch')]


def test_sheet_links_pinless_block(tmp_path, stock):
    from kicad_harness.sheet import Schematic
    ctx = symbol_context(tmp_path)
    s = Schematic.new(ctx.p.schematic)
    s.root.sheet('A', 'a.kicad_sch', (25.4, 25.4), (25.4, 12.7),
                 pins=[('X', 'output', 'right', 30.48)])
    b = s.root.sheet('B', 'b.kicad_sch', (76.2, 25.4), (25.4, 12.7),
                     pins=[('X', 'input', 'left', 30.48)])
    s.root.wire(s.root.sheet_pins['A']['X'], s.root.sheet_pins['B']['X'])
    s.root.sheet('Power', 'power.kicad_sch', (25.4, 63.5), (25.4, 12.7))  # rails only
    b.label('X', (25.4, 25.4), kind='hierarchical', shape='input')
    b.sheet('Leaf', 'leaf.kicad_sch', (50.8, 50.8), (25.4, 12.7))   # alone in B: nothing
    s.save()                                                       # to link it to
    assert checks.sheet_links(ctx) == [
        ('warning', 'sheet Power has no sheet pins, so it stands unconnected here: bring out '
         'what links it to the other blocks, rails too (a hierarchical label on each rail it '
         'makes or uses, its pin wired to the blocks the rail comes from or feeds)',
         'p.kicad_sch')]


def test_sheet_links_reused_sheet(tmp_path, stock):
    from kicad_harness.sheet import Schematic
    ctx = symbol_context(tmp_path)
    s = Schematic.new(ctx.p.schematic)
    for i in (1, 2):
        ch = s.root.sheet(f'Ch{i}', 'ch.kicad_sch', (25.4, 25.4 * i), (25.4, 12.7),
                          pins=[('IN', 'input')])
    ch.label('IN', (25.4, 25.4), kind='hierarchical', shape='input')
    ch.label('TLM', (25.4, 27.94), kind='global')      # two copies and the root: three
    s.root.label('TLM', (76.2, 25.4), kind='global')
    s.save()
    assert checks.sheet_links(ctx) == []


def test_sheet_style(tmp_path, stock):
    from kicad_harness.sheet import Schematic
    ctx = symbol_context(tmp_path)
    s = Schematic.new(ctx.p.schematic)
    s.root.set_page('A3', title='Board')
    a = s.root.sheet('Buck', 'a.kicad_sch', (25.4, 25.4), (25.4, 12.7))
    b = s.root.sheet('MCU', 'b.kicad_sch', (76.2, 25.4), (25.4, 12.7))
    s.root.text('Supply 5 V', (25.4, 76.2))                       # a note on the root
    a.set_page('A4', title='Board: Buck', date='2026-01-01')      # in style
    a.section('Buck', (25.4, 25.4), (50.8, 50.8))
    a.place('Device:R', (38.1, 50.8), ref='R1', value='1k')
    a.text('VOUT ≈ 3.3 V, ripple ≤ 10 mV', (50.8, 38.1))
    b.set_page('A2', title='MCU and friends')                     # big, wrong title, no date
    b.section('A microcontroller with every support part it needs', (25.4, 25.4),
              (50.8, 50.8))
    b.place('Device:C', (38.1, 50.8), ref='C1', value='4.7uF')
    b.text('VDD <= 3.6 V, 2 x 10 uF', (50.8, 38.1))
    b.section('ERC flags', (101.6, 25.4), (25.4, 25.4))
    b.power('power:GND', (114.3, 38.1))
    s.save()
    t = b.tree[[str(n[0]) if isinstance(n, list) else '' for n in b.tree].index('text')]
    assert str(t[1]).startswith('A microcontroller')
    found = checks.sheet_style(ctx)
    assert found == [
        ('info', 'notes on the root (1): it holds the block diagram only; move them to the '
         'sheet they concern, or to the README', 'p.kicad_sch'),
        ('warning', 'paper A2: split the sheet by function, so each part fits A4 (A3 when '
         'it cannot)', 'b.kicad_sch'),
        ('info', 'title block "MCU and friends": write "Board: <sheet name>" '
         '(Sheet.set_page(title=...))', 'b.kicad_sch'),
        ('info', 'title block has no date (Sheet.set_page(date=...))', 'b.kicad_sch'),
        ('info', 'section title "A microcontroller with every support part it needs" is a '
         'description: name the function, and put part numbers and citations in a note',
         'b.kicad_sch'),
        ('warning', 'section "ERC flags" holds no part, only power symbols or flags: put '
         'PWR_FLAGs and rail labels on their rail in the circuit', 'b.kicad_sch'),
        ('info', 'notes write "10 uF" for µ, "2 x 10" for ×, "<=" for ≤', 'b.kicad_sch'),
        ('info', 'values with u for µ: C1 (write 4.7µF)', 'b.kicad_sch')]


def test_drc_gate_reports_placement_errors_when_l2_does_not_run(tmp_path):
    from kicad_harness import project
    project.init(tmp_path / 'p', 'p')
    report = {'violations': [
        {'type': 'copper_edge_clearance', 'severity': 'error', 'description': 'edge', 'items': []},
        {'type': 'silk_overlap', 'severity': 'warning', 'description': 'silk', 'items': []}],
        'unconnected_items': [{}]}

    def found(stages):
        ctx = checks.Context(project.load(tmp_path / 'p'), stages)
        ctx.__dict__['drc'] = report
        return checks.drc_gate(ctx)

    def gate(stages):
        return sorted(f[0] for f in found(stages))

    assert gate(['routing']) == ['error', 'error', 'warning']
    assert gate(['placement', 'routing']) == ['error']      # edge: L2's; silk: L8's
    assert gate(None) == ['error']
    # what is left is the unrouted connection: unfinished work, not a fault
    assert [f[1].split(':')[0] for f in found(None) if f[3:] == (True,)] == \
        ['1 unrouted connections']
    ctx = checks.Context(project.load(tmp_path / 'p'), ['placement'])
    ctx.__dict__['drc'] = report
    ctx.__dict__['board_tree'] = ['kicad_pcb']
    assert [m for _, m, _ in checks.silkscreen(ctx)][0] == 'silk_overlap: silk []'


def test_gate_setup_wants_stackup_and_netclasses(tmp_path):
    import json
    pcb = tmp_path / 'b.kicad_pcb'
    pcb.write_text('(kicad_pcb\n\t(general\n\t\t(thickness 1.6)\n\t)\n\t(setup\n'
                   '\t\t(pad_to_mask_clearance 0)\n\t)\n)\n')
    (tmp_path / 'b.kicad_pro').write_text(json.dumps({'net_settings': {
        'classes': [{'name': 'Default'}], 'netclass_patterns': []}}))
    assert len(checks.gate_setup(str(pcb))) == 2
    from kicad_harness.pcb.setup import write_stackup
    write_stackup(str(pcb), [0.035] * 4, 1.6)
    (tmp_path / 'b.kicad_pro').write_text(json.dumps({'net_settings': {
        'classes': [{'name': 'Default'}, {'name': 'Power'}],
        'netclass_patterns': [{'netclass': 'Power', 'pattern': '+5V'}]}}))
    assert checks.gate_setup(str(pcb)) == []


def test_parts_off_board():
    from kicad_harness.sexpr import parse
    edge = '(layer "Edge.Cuts")'
    board = parse(f'''(kicad_pcb
      (gr_line (start 0 2) (end 0 10) {edge})
      (gr_line (start 0 10) (end 10 10) {edge})
      (gr_line (start 10 10) (end 10 0) {edge})
      (gr_line (start 10 0) (end 2 0) {edge})
      (gr_arc (start 2 0) (mid 0.585786 0.585786) (end 0 2) {edge})
      (gr_circle (center 5 5) (end 6 5) {edge})
      (gr_line (start -50 -50) (end -40 -50) (layer "F.SilkS"))
      (footprint "R" (at 3 3) (property "Reference" "R1"))
      (footprint "R" (at 20 3) (property "Reference" "R2"))
      (footprint "H" (at 5 5) (property "Reference" "H1"))
      (footprint "C" (at 0.2 0.2) (property "Reference" "C10")))''')
    assert checks.parts_off_board(board) == ['R2', 'C10']  # H1 in a cut-out is on the board
    assert checks.parts_off_board(parse('(kicad_pcb (footprint "R" (at 1 1)))')) is None


def pcb_part(ref, at, *pads, layer='F.Cu'):
    """A footprint for a board file: pads are (number, (x, y[, angle]), (w, h), net[, shape])."""
    body = ''.join(
        f'(pad "{n}" smd {shape[0] if shape else "roundrect"} (at {" ".join(map(str, p))}) '
        f'(size {s[0]} {s[1]}) (net "{net}") (layers "{layer}"))'
        for n, p, s, net, *shape in pads)
    return (f'(footprint "X" (layer "{layer}") (at {" ".join(map(str, at))}) '
            f'(property "Reference" "{ref}") {body})')


def chip(ref, at, net1, net2):
    """A 0603 at `at` = (x, y, rot): pads 1 / 2 at -0.8 / +0.8 along its length."""
    rot = at[2] if len(at) > 2 else 0
    return pcb_part(ref, at, ('1', (-0.8, 0, rot), (0.8, 0.9), net1),
                    ('2', (0.8, 0, rot), (0.8, 0.9), net2))


def test_board_pads_place_pads_like_kicad():
    from kicad_harness.sexpr import parse
    # positions as KiCad reports them for these footprint and pad entries
    board = parse('(kicad_pcb ' + pcb_part(
        'R1', (123.49, 59.2, 90), ('1', (-0.825, 0, 90), (0.8, 0.95), '/A'),
        ('2', (0.825, 0, 90), (0.8, 0.95), '/B')) + pcb_part(
        'R2', (123.65, 59.42, -90), ('1', (-0.825, 0, 270), (0.8, 0.95), '/A'),
        layer='B.Cu') + pcb_part(
        'J1', (103, 60), ('2', (0, 2.54), (1.7, 1.7), '/C', 'circle'),
        ('3', (0, 5.08), (1.2, 2.0), '/D', 'oval')) + ')')
    pads = checks.board_pads(board)

    def bounds(ref, i):
        return [round(v, 3) for v in pads[ref][i][2].bounds]
    assert bounds('R1', 0) == [123.015, 59.625, 123.965, 60.425]
    assert bounds('R1', 1) == [123.015, 57.975, 123.965, 58.775]
    assert bounds('R2', 0) == [123.175, 58.195, 124.125, 58.995]
    assert bounds('J1', 0) == [102.15, 61.69, 103.85, 63.39]
    assert bounds('J1', 1) == [102.4, 64.08, 103.6, 66.08]
    assert [(n, net) for n, net, _ in pads['R1']] == [('1', '/A'), ('2', '/B')]


def demo_spec(**kw):
    from kicad_harness.pcb import spec
    data = dict(project='.', outline={'size': [40, 30]},
                fixed={'U1': {'at': [10, 10]}, 'J1': {'at': [2, 10]}},
                groups=[{'name': 'U1', 'ic': 'U1', 'members': [
                    'U1', {'ref': 'C1', 'near': ['U1.3']}, 'C2', 'R1', 'R2', 'J1', 'C9']}])
    data.update(kw)
    return spec.Placement.model_validate(data)


def demo_text(c1=(8.0, 12.0), c2=(13.0, 10.0), r1=(13.0, 12.5), r2=(15.0, 12.5)):
    """U1: pad 2 (OUT) right, pad 3 (IN) left, pad 1 (GND) at the bottom; C1 IN-GND,
    C2 OUT-GND, R1 OUT-FB, R2 FB-GND."""
    return ('(kicad_pcb ' + pcb_part(
        'U1', (10, 10), ('1', (0, 2), (1, 1), 'GND'), ('2', (1.5, 0), (1, 1), '/OUT'),
        ('3', (-1.5, 0), (1, 1), '/IN')) +
        pcb_part('J1', (2, 10), ('1', (0, 0), (1.7, 1.7), '/IN')) +
        chip('C1', c1, '/IN', 'GND') + chip('C2', c2, '/OUT', 'GND') +
        chip('R1', r1, '/OUT', '/FB') + chip('R2', r2, '/FB', 'GND') + ')')


def demo_board(**at):
    from kicad_harness.sexpr import parse
    return checks.board_pads(parse(demo_text(**at)))


def test_support_distances():
    # all at their pins (C9 is in the group but not on the board)
    assert checks.support_distances(demo_spec(), demo_board()) == ([], ['C9'])
    # C1 dragged away from U1 pin 3; its near pin is what counts, not J1 next to it
    far, _ = checks.support_distances(demo_spec(), demo_board(c1=(4.5, 10.0)))
    assert far == [('C1', 3.9, 'U1 pad 3 (/IN)', 2.0)]
    # R2 serves FB: measured to R1's FB pad (an earlier member), not to U1's GND pin
    far, _ = checks.support_distances(demo_spec(), demo_board(r2=(13.0, 18.0)))
    assert far == [('R2', 4.67, 'R1 pad 2 (/FB)', 2.0)]
    # a part's own limit wins over the spec's
    groups = [{'name': 'U1', 'ic': 'U1', 'members': [
        'U1', {'ref': 'C1', 'near': ['U1.3'], 'max_distance': 4.0}]}]
    assert checks.support_distances(demo_spec(groups=groups),
                                    demo_board(c1=(4.5, 10.0))) == ([], [])
    assert checks.support_distances(demo_spec(groups=groups, max_distance=5.0),
                                    demo_board(c1=(1.0, 20.0)))[0][0][0] == 'C1'


def test_support_distances_fixed_member_with_near_pins():
    # C1 placed by hand (fixed) but named with its near pin: still measured to it
    s = demo_spec(fixed={'U1': {'at': [10, 10]}, 'J1': {'at': [2, 10]},
                         'C1': {'at': [4.5, 10.0]}})
    far, _ = checks.support_distances(s, demo_board(c1=(4.5, 10.0)))
    assert far == [('C1', 3.9, 'U1 pad 3 (/IN)', 2.0)]
    # a fixed member without near pins (a connector, a big part) is not measured
    s = demo_spec(fixed={'U1': {'at': [10, 10]}, 'J1': {'at': [2, 10]},
                         'R2': {'at': [13.0, 18.0]}})
    assert checks.support_distances(s, demo_board(r2=(13.0, 18.0)))[0] == []


def test_support_distances_ground_only_toward_the_ic():
    # C2 shares only GND with the parts before it, and GND counts toward U1 alone: its
    # GND pad 0.4 mm from R2's is still 1.23 mm from U1's
    groups = [{'name': 'U1', 'ic': 'U1', 'members': ['U1', 'R2', 'C2']}]
    pads = demo_board(r2=(10.0, 13.5), c2=(12.8, 13.5, 180))
    pads['C2'][0] = ('1', '/X', pads['C2'][0][2])
    assert pads['C2'][1][2].distance(pads['R2'][1][2]) == pytest.approx(0.4)
    s = demo_spec(groups=groups, fixed={'U1': {'at': [10, 10]}}, max_distance=1.0)
    assert checks.support_distances(s, pads)[0] == [('C2', 1.23, 'U1 pad 1 (GND)', 1.0)]


def loose_capacitors(tmp_path, *caps, groups=''):
    """The findings on a rail with one IC supply pin at (0, 0), fed by L1 at (60, 0)."""
    from kicad_harness import project
    root = tmp_path / f'p{len(list(tmp_path.iterdir()))}'
    project.init(root, 'p')
    pin = '(pad "1" smd rect (at 0 0) (size 1 1) (net "/VDD") (layers "F.Cu") (pintype "power_in"))'
    (root / 'p.kicad_pcb').write_text(
        '(kicad_pcb (footprint "X" (layer "F.Cu") (at 0 0) (property "Reference" "U1") '
        + pin + ' (pad "3" smd rect (at 0 -20) (size 1 1) (net "/VDD") (layers "F.Cu") '
        '(pintype "passive")) (pad "2" smd rect (at -5 0) (size 1 1) (net "/OUT") (layers "F.Cu") '
        '(pintype "output")))' + chip('L1', (60, 0), '/SW', '/VDD') + ''.join(
            chip(ref, at, net, 'GND').replace(
                '(property "Reference"', f'(property "Value" "{value}") (property "Reference"')
            for ref, at, net, value in caps) + ')')
    with open(root / 'kicad-harness.toml', 'a') as f:
        f.write(groups)
    ctx = checks.Context(project.load(root))
    return checks.loose_capacitors(ctx, ctx.board_pad_map)


def test_a_capacitor_that_no_group_names_is_measured_too(tmp_path):
    # pad 1 of the chip lies 0.8 mm left of its middle, both pads reach 0.4 and 0.5 mm out
    near, far = ('C1', (2.0, 0), '/VDD', '100nF'), ('C2', (8.0, 0), '/VDD', '0.47µF')
    found = loose_capacitors(tmp_path, near, far)
    assert [(s, r) for s, _, r in found] == [('warning', 'C2')]
    assert found[0][1].startswith('/VDD: C2 (0.47µF) is 6.30 mm from U1 pad 1, more than 2 mm')
    assert 'intent.groups' in found[0][1]
    # a pin stacked on the first is passive in KiCad's symbols, and a supply pin all the same
    assert loose_capacitors(tmp_path, ('C1', (2.0, -20), '/VDD', '100nF')) == []
    # one finding a rail, the farthest first
    both = loose_capacitors(tmp_path, far, ('C3', (12.0, 0), '/VDD', '100n'))
    assert len(both) == 1 and both[0][1].index('C3') < both[0][1].index('C2')
    # named with its pin, it is the group's: support_distances measures it
    group = ('[[intent.groups]]\nname = "U1"\nanchor = "U1"\n'
             'members = [{ref = "C2", near = ["U1.1"], max_distance_mm = 7}]\n')
    assert loose_capacitors(tmp_path, far, groups=group) == []


def test_loose_capacitors_that_need_no_group(tmp_path):
    # bulk has 10 mm; where the rail is fed it stands well too; a signal's filter is no matter of L2
    assert loose_capacitors(tmp_path, ('C1', (9.0, 0), '/VDD', '22uF'),
                            ('C2', (58.0, 4.0), '/VDD', '47µF'),
                            ('C3', (30.0, 0), '/OUT', '100nF')) == []
    assert 'more than 10 mm' in loose_capacitors(tmp_path, ('C1', (30, 0), '/VDD', '4u7'))[0][1]


@pytest.mark.parametrize('text, farad', [
    ('100nF', 1e-7), ('0.47µF', 4.7e-7), ('4u7', 4.7e-6), ('10 uF', 1e-5), ('18p', 1.8e-11),
    ('DNP', None), ('', None), ('100', None)])
def test_farads(text, farad):
    assert checks.farads(text) == (farad and pytest.approx(farad))


def test_l2_reads_the_groups_of_the_intent(tmp_path):
    from kicad_harness import project
    root = tmp_path / 'p'
    project.init(root, 'p')
    (root / 'p.kicad_pcb').write_text(demo_text(c1=(4.5, 10.0)))

    def found():
        ctx = checks.Context(project.load(root))
        return checks.support_parts(ctx, ctx.board_pad_map), ctx.intent.incomplete('L2')
    parts, reasons = found()
    assert parts == [] and 'no [[intent.groups]]' in reasons[0]        # not declared: no pass
    with open(root / 'kicad-harness.toml', 'a') as f:
        f.write('[[intent.groups]]\nname = "U1"\nanchor = "U1"\nmembers = ['
                '{ref = "C1", near = ["U1.3"]}, "C2", "R1", "R2", "C9"]\n')
    parts, reasons = found()
    assert [f[0] for f in parts] == ['warning']
    assert parts[0][1].startswith('C1: 3.90 mm from U1 pad 3 (/IN), more than 2 mm')
    assert parts[0][2] == 'C1'
    assert len(reasons) == 1 and reasons[0].startswith('C9 (intent.groups "U1" members)')


def test_thermal_vias_of_a_stock_exposed_pad(tmp_path):
    """Vias inside an exposed pad of their own number count without the heatsink property
    (stock footprints), and paste printed over them is an error."""
    from kicad_harness.footprint import PadInfo
    via = dict(type='thru_hole', shape='circle', w=0.6, h=0.6, drill=0.3, layers=('*.Cu',))
    pads = [PadInfo('9', 'smd', 'rect', 0, 0, 2.6, 3.1, layers=('F.Cu', 'F.Mask', 'F.Paste')),
            PadInfo('9', 'smd', 'rect', 0, 0, 2.95, 4.5, layers=('F.Cu',)),
            PadInfo('9', x=0.6, y=0.6, **via), PadInfo('9', x=0.6, y=1.8, **via),
            PadInfo('1', 'smd', 'rect', -2.7, -1.9, 1.55, 0.6, layers=('F.Cu', 'F.Paste'))]
    ctx = wire_context(tmp_path, *pads, name='SO-8-EP')
    assert [m for _, m, _ in checks.thermal_vias(ctx)] == [
        'p:SO-8-EP: thermal vias 0.3 / 0.6 mm, project uses 0.3 / 0.5',
        'p:SO-8-EP: paste at (0, 0) 2.6 x 3.1 mm prints over the via at (0.6, 0.6): use '
        'separate paste windows']
    assert [s for s, _, _ in checks.thermal_vias(ctx)] == ['warning', 'error']
    for name in ('WirePads_x', 'WirePad_1x01_SMD_DoubleSided_16AWG'):   # wire_pads' to check
        assert checks.thermal_vias(wire_context(tmp_path / name, *pads, name=name)) == []


def test_thermal_vias_of_a_stock_footprint_in_the_schematic(tmp_path):
    """A stock footprint that parts use is checked like the project's own, and its
    findings name the parts."""
    from kicad_harness.footprint import FootprintInfo, PadInfo
    via = dict(type='thru_hole', shape='circle', w=0.5, h=0.5, drill=0.2, layers=('*.Cu',))
    pads = [PadInfo('49', 'smd', 'rect', 0, 0, 5.6, 5.6, layers=('F.Cu', 'F.Mask')),
            PadInfo('49', x=0, y=0, **via), PadInfo('49', x=1.275, y=0, **via),
            PadInfo('', 'smd', 'roundrect', 0.7, 0.7, 1.08, 1.08, layers=('F.Paste',))]
    ctx = wire_context(tmp_path, name='unused')
    ctx.__dict__['project_footprints'] = {}
    ctx.__dict__['used_stock_footprints'] = {
        'Package_DFN_QFN:QFN_ThermalVias': (FootprintInfo('QFN_ThermalVias', pads=pads),
                                            'U2, U5')}
    assert checks.thermal_vias(ctx) == [
        ('warning', 'Package_DFN_QFN:QFN_ThermalVias: thermal vias 0.2 / 0.5 mm, project uses '
         '0.3 / 0.5: draw it into the project library with them', 'U2, U5'),
        ('warning', 'Package_DFN_QFN:QFN_ThermalVias: paste window at (0.7, 0.7) 0.06 mm from '
         'the via at (1.275, 0); draw it into the project library so, or set '
         'fab.thermal_vias_filled when the house fills and caps them', 'U2, U5')]
    ctx.cfg.fab.thermal_vias_filled = True
    assert [m for _, m, _ in checks.thermal_vias(ctx)] == [
        'Package_DFN_QFN:QFN_ThermalVias: thermal vias 0.2 / 0.5 mm, project uses 0.3 / 0.5: '
        'draw it into the project library with them']
    ctx.__dict__['used_stock_footprints'] = {}
    with pytest.raises(checks.Skip):
        checks.thermal_vias(ctx)


def test_layout_text_places_words_in_columns():
    from kicad_harness import pdf
    words = [('VDS', 10, 100, 25, 110), ('80', 200, 100.5, 210, 110.5),
             ('V', 300, 100, 305, 110),
             ('RDS(on)', 10, 112, 45, 122), ('5.7', 200, 112, 215, 122),
             ('mOhm', 300, 112, 320, 122),
             ('Qg', 30, 130, 40, 140), ('28', 200, 130, 210, 140)]
    lines = pdf.layout_text(words, space_width=5).splitlines()
    assert lines == ['VDS' + ' ' * 35 + '80' + ' ' * 18 + 'V',
                     'RDS(on)' + ' ' * 31 + '5.7' + ' ' * 17 + 'mOhm',
                     ' ' * 4 + 'Qg' + ' ' * 32 + '28']
    assert pdf.layout_text([]) == ''
    # words that overlap or touch still get one space between them
    assert pdf.layout_text([('abcdef', 0, 0, 30, 10), ('x', 5, 0, 10, 10)],
                           space_width=5) == 'abcdef x\n'
    # the default space width follows the text height: 10 pt text, a 28 pt gap = 10 spaces
    assert pdf.layout_text([('a', 0, 0, 5, 10), ('b', 33, 0, 38, 10)]) == 'a' + ' ' * 10 + 'b\n'


@pytest.mark.skipif(checks.pdftool.text_tool() != 'pdfkit', reason='macOS PDFKit only')
def test_pdfkit_reads_text_words_and_renders(tmp_path, monkeypatch):
    from kicad_harness import pdf
    monkeypatch.setattr(pdf, 'image_tool', lambda: 'pdfkit')  # even with pdftoppm on PATH
    text_pdf(tmp_path / 'a.pdf', ['Drain-source voltage  VDS  80  V', 'second line'])
    assert pdf.text(str(tmp_path / 'a.pdf')).count('\f') == 1
    assert 'VDS' in pdf.text(str(tmp_path / 'a.pdf'))
    layout = pdf.text(str(tmp_path / 'a.pdf'), layout=True).splitlines()
    assert layout[0].index('80') > layout[0].index('VDS')
    assert layout[1].strip() == 'second line'
    words = pdf.words(str(tmp_path / 'a.pdf'), 1)
    assert words[0][0] == 'Drain-source' and 60 < words[0][1] < 80 and 60 < words[0][2] < 90
    assert pdf.render(str(tmp_path / 'a.pdf'), 1, 72).size == (612, 792)
    with pytest.raises(pdf.Unreadable, match='no page 2'):
        pdf.render(str(tmp_path / 'a.pdf'), 2, 72)
    assert pdf.has_text(str(tmp_path / 'a.pdf'))
    text_pdf(tmp_path / 'scan.pdf', text=None)
    assert not pdf.has_text(str(tmp_path / 'scan.pdf'))
    (tmp_path / 'bad.pdf').write_bytes(b'not a pdf')
    with pytest.raises(pdf.Unreadable):
        pdf.text(str(tmp_path / 'bad.pdf'))


def test_pins_without_pads():
    nets = {'GND': [('J1', 'A1', ''), ('J1', 'SH', ''), ('U1', '3', '')],
            'VBUS': [('J1', 'A4', ''), ('U1', '1', '')],
            'unconnected-(U1-NC-Pad2)': [('U1', '2', '')],
            'X': [('R9', '1', '')]}
    comps = {'J1': {'footprint': 'lib:USBC'}, 'U1': {'footprint': 'lib:SOT'},
             'R9': {'footprint': 'lib:Unreadable'}}
    pads = {'lib:USBC': {'A1', 'A4', 'S1', 'MP'}, 'lib:SOT': {'1', '2', '3', '4'}}
    # J1's shell pin SH has no pad (they are numbered S1); U1's extra pad 4 is no fault;
    # a footprint that can't be read is skipped
    assert checks.pins_without_pads(nets, comps, pads.get) == [('J1', 'lib:USBC', ['SH'])]
    # a pin KiCad 11 left out of the netlist, as it reaches no pad: known from the drawing
    drawn = {'U1': {'1', '2', '3', '5'}, '#PWR01': {'1'}}
    assert checks.pins_without_pads(nets, comps, pads.get, drawn) == [
        ('J1', 'lib:USBC', ['SH']), ('U1', 'lib:SOT', ['5'])]


def test_drawn_pins(tmp_path, stock):
    """The pins of every part as drawn, one entry per sheet copy; a symbol with a pin map is
    left to the netlist, where KiCad has put its pads."""
    from kicad_harness.sexpr import S
    path = str(tmp_path / 'top.kicad_sch')
    s = Schematic.new(path)
    r = s.root.place('Device:R', (50.8, 50.8), ref='R1', value='1k')
    for k, name in enumerate(('A', 'B')):
        ch = s.root.sheet(name, 'ch.kicad_sch', (76.2 + 38.1 * k, 38.1), (25.4, 15.24))
    ch.place('Device:C', (50.8, 50.8), ref={'A': 'C1', 'B': 'C2'}, value='1u')
    s.save()
    both = {'1', '2'}
    assert checks.drawn_pins(path) == {'R1': both, 'C1': both, 'C2': both}
    r.node.append(S('pin_map_override', S('mode', 'custom')))
    s.save()
    assert checks.drawn_pins(path) == {'C1': both, 'C2': both}


def test_rails_shorted():
    rails = checks.power_nets([{'ref': '#PWR01', 'value': 'DGND'},
                               {'ref': '#FLG01', 'value': 'PWR_FLAG'},
                               {'ref': 'R1', 'value': '10k'}])
    assert rails == {'DGND'}
    erc = ("/Driver/ multiple_net_names: Both {} and {} are attached to the same items; "
           "{} will be used in the netlist [...]")
    assert checks.rails_shorted(erc.format('DGND', '+5V', 'DGND'), rails) == ['DGND', '+5V']
    assert checks.rails_shorted(erc.format('+3V3', 'GND', '+3V3'), set()) == ['+3V3', 'GND']
    assert checks.rails_shorted(erc.format('AIO9', 'DIO9', 'AIO9'), rails) is None
    assert checks.rails_shorted(erc.format('DGND', 'SDA', 'DGND'), rails) is None
    assert checks.rails_shorted('multiple_net_names: 冲突', rails, ['+3V3', 'GND']) == [
        '+3V3', 'GND']
    assert checks.rails_shorted('pin_not_connected: Pin not connected', rails) is None


def test_klc_silk_measures_round_pads_as_circles(tmp_path):
    """Silk inside a round pad's bounding box can still clear the pad: the clearance is
    measured to the circle, and a line that does come too close still warns."""
    from kicad_harness.footprint import FootprintInfo, PadInfo
    pad = PadInfo('2', 'thru_hole', 'circle', 0, 0, 4.0, 4.0, drill=2.9, layers=('*.Cu',))

    def silk(x0):
        info = FootprintInfo('X', pads=[pad], graphics=[
            dict(kind='line', layer='F.SilkS', width=0.12, pts=[(x0, 1.96), (-3.0, 1.96)])])
        ctx = wire_context(tmp_path / str(x0), name='X')
        ctx.__dict__['project_footprints'] = {'p:X': info}
        return [m for _, m, _ in checks.klc(ctx) if 'silk' in m and 'from pad' in m]
    assert silk(-1.5) == []          # inside the 4 x 4 box, 0.41 mm from the circle
    assert silk(-0.9) == ['p:X: silk 0.10 mm from pad 2 (>= 0.2)']


def test_klc_silk_measures_oval_and_roundrect_pads_by_their_shape(tmp_path):
    """An oval pad is a stadium and a roundrect pad has round corners: silk past the pad's
    box corner can clear them (a USB-C shield slot's silk line), and silk that comes too
    close still warns."""
    from kicad_harness.footprint import FootprintInfo, PadInfo
    oval = PadInfo('SH', 'thru_hole', 'oval', 0, 0, 1.0, 2.1, drill=0.6, layers=('*.Cu',))
    rrect = PadInfo('A1', 'smd', 'roundrect', 0, 0, 0.6, 1.15, layers=('F.Cu',), rratio=0.25)

    def silk(pad, x, y0, tag):
        info = FootprintInfo('X', pads=[pad], graphics=[
            dict(kind='line', layer='F.SilkS', width=0.12, pts=[(x, y0), (x, y0 + 1.7)])])
        ctx = wire_context(tmp_path / tag, name='X')
        ctx.__dict__['project_footprints'] = {'p:X': info}
        return [m for _, m, _ in checks.klc(ctx) if 'silk' in m and 'from pad' in m]
    # 0.195 mm from the oval's box, 0.27 from the stadium
    assert silk(oval, 0.35, 1.305, 'o1') == []
    assert silk(oval, 0.35, 1.10, 'o2') == ['p:X: silk 0.09 mm from pad SH (>= 0.2)']
    # 0.14 mm past the box corner each way: 0.14 from the box, 0.20 from the corner arc
    assert silk(rrect, 0.44, 0.715, 'r1') == []
    assert silk(rrect, 0.40, 0.60, 'r2') == ['p:X: silk 0.10 mm from pad A1 (>= 0.2)']


def test_read_footprint_keeps_the_roundrect_ratio(tmp_path):
    from kicad_harness.footprint import read_footprint
    path = tmp_path / 'X.kicad_mod'
    path.write_text('(footprint "X"\n\t(pad "1" smd roundrect\n\t\t(at 0 0)\n\t\t(size 0.6 1.15)'
                    '\n\t\t(layers "F.Cu")\n\t\t(roundrect_rratio 0.25)\n\t)\n\t(pad "2" smd rect'
                    '\n\t\t(at 1 0)\n\t\t(size 0.6 1.15)\n\t\t(layers "F.Cu")\n\t)\n)\n')
    assert [p.rratio for p in read_footprint(str(path)).pads] == [0.25, 0.0]


def test_models_leave_single_wire_pads_alone(tmp_path):
    """F2: a wire pad carries no part, so no 3D model: a row (WirePads_...) and a single
    pad (WirePad_1x01_..., wire_pads(1, ...)) alike, and nor do net ties and solder
    jumpers; any other footprint needs one."""
    from kicad_harness import project
    from kicad_harness.footprint import wire_pads
    project.init(tmp_path, 'p')
    ctx = checks.Context(project.load(tmp_path))
    lib = ctx.fp_libs['p']
    one = wire_pads(1, 22, mount='surface', out=lib, generator='t')['path']
    row = wire_pads(2, 26, out=lib, generator='t')['path']
    text = open(one).read()
    assert '(tags "wire pad solder 22AWG")' in text
    for other in ('Thing', 'NetTie-2_SMD_Pad0.5mm', 'SolderJumper-2_P1.3mm_Open'):
        with open(os.path.join(lib, other + '.kicad_mod'), 'w') as f:  # no wire pad by tags
            f.write(text.replace('(tags "wire pad solder 22AWG")', '(tags "thing")'))
    ctx.need_schematic = lambda: None
    ctx.__dict__['exported'] = ({}, {                  # (nets, components) of the schematic
        'J1': {'footprint': 'p:' + os.path.basename(one)[:-len('.kicad_mod')]},
        'J2': {'footprint': 'p:' + os.path.basename(row)[:-len('.kicad_mod')]},
        'NT1': {'footprint': 'p:NetTie-2_SMD_Pad0.5mm'},
        'JP1': {'footprint': 'p:SolderJumper-2_P1.3mm_Open'},
        'X1': {'footprint': 'p:Thing'}})
    assert checks.models(ctx) == [('warning', 'p:Thing has no 3D model', 'X1')]


def test_klc_leaves_stock_copies_to_kicad(tmp_path):
    """A copy_stock() copy keeps KiCad's drawing (silk 0.1 mm off its pads in some stock
    footprints): F2 judges it as the stock footprint, by its model only."""
    from kicad_harness.footprint import FootprintInfo, PadInfo
    pad = PadInfo('1', 'smd', 'rect', 0, 0, 1.0, 1.0, layers=('F.Cu',))
    near = [dict(kind='line', layer='F.SilkS', width=0.12, pts=[(0.62, -1), (0.62, 1)])]

    def found(descr):
        info = FootprintInfo('X', descr=descr, pads=[pad], graphics=near)
        ctx = wire_context(tmp_path / str(len(descr)), name='X')
        ctx.__dict__['project_footprints'] = {'p:X': info}
        return [m for _, m, _ in checks.klc(ctx) if 'from pad' in m]
    assert found('my part') == ['p:X: silk 0.06 mm from pad 1 (>= 0.2)']
    assert found('Stock Oscillator:X, 3D model replaced: why; osc') == []


def test_sheet_pin_directions(tmp_path):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    pins = [('OUT', 'output', 'right', 25.4), ('IN', 'input', 'right', 30.48),
            ('SIG', 'passive', 'right', 35.56)]
    a = s.root.sheet('A', 'a.kicad_sch', (20.32, 20.32), (25.4, 20.32), pins=pins)
    b = s.root.sheet('B', 'b.kicad_sch', (76.2, 20.32), (25.4, 20.32),
                     pins=[(n, 'output' if n == 'OUT' else 'input', 'left', y)
                           for n, _, _, y in pins])
    a.label('IN', (50.8, 50.8), kind='hierarchical', shape='output')   # differs from its pin
    b.label('OUT', (50.8, 50.8), kind='hierarchical', shape='output')
    for name in ('OUT', 'IN', 'SIG'):
        s.root.wire(s.root.sheet_pins['A'][name], s.root.sheet_pins['B'][name])
    msgs = [m for _, m, _ in checks._directions(s, s.root.file, s.root)]
    assert msgs[0] == ('sheet pin IN on block A is input, its label in a.kicad_sch output: '
                       'give both the direction the signal takes, seen from a.kicad_sch')
    assert msgs[1].startswith('block A: sheet pin SIG show')
    assert msgs[2].startswith('2 outputs drive one net (A.OUT, B.OUT)')
    assert msgs[3].startswith('nothing drives the net of A.IN, B.IN')
    assert len(msgs) == 4                              # A.SIG and B.SIG: A may drive it


def test_connector_values_and_dnp_notes(tmp_path):
    from kicad_harness import project
    project.init(tmp_path, 'p')
    body = ''.join(
        f'\t(symbol (lib_id "{lib}") (at {x} 50.8 0) (dnp {dnp}) (property "Reference" "{ref}" '
        f'(at 0 0 0)) (property "Value" "{value}" (at 0 0 0)))\n'
        for ref, lib, value, x, dnp in [
            ('J1', 'Connector_Generic:Conn_01x05', 'Conn_01x05', 25.4, 'no'),
            ('J2', 'Connector:Conn_Coaxial', 'Conn_Coaxial', 50.8, 'no'),
            ('J3', 'Connector_Generic:Conn_01x03', 'Motor phases', 76.2, 'no'),
            ('R1', 'Device:R', '10k', 101.6, 'yes'),
            ('R2', 'Device:R', '10k', 177.8, 'yes')])
    note = '\t(text "R1 DNP: fit for a long cable" (at 106.68 50.8 0))\n'
    (tmp_path / 'p.kicad_sch').write_text(f'(kicad_sch\n\t(version 20250114)\n\t(uuid "u")\n'
                                          f'\t(lib_symbols)\n{body}{note})\n')
    ctx = checks.Context(project.load(tmp_path))
    assert [m for _, m, _ in checks.connector_values(ctx)] == [
        "connectors J1, J2 keep the symbol's name as Value: name what it connects to (motor "
        "phases, sensor cable, host link) and put the part number in MPN"]
    assert [m for _, m, _ in checks.dnp_notes(ctx)] == [
        'DNP part R2 with no note within 12.7 mm: say beside it when to fit it']


def typed_pins(tmp_path, *parts, stock=()):
    """typed_pins() of a sheet with parts (reference, lib_id, [pin types, one a pin])."""
    from kicad_harness import project
    root = tmp_path / f'p{len(list(tmp_path.iterdir()))}'
    project.init(root, 'p')
    libs = ''.join(
        f'(symbol "{lib}" (symbol "{lib.partition(":")[2]}_1_1" ' + ''.join(
            f'(pin {kind} line (at 0 {n} 0) (length 2.54) (name "P{n}") (number "{n}"))'
            for n, kind in enumerate(kinds, 1)) + '))' for _, lib, kinds in parts)
    body = ''.join(f'(symbol (lib_id "{lib}") (at 0 0 0) (property "Reference" "{ref}") '
                   f'(property "Value" "x"))' for ref, lib, _ in parts)
    (root / 'p.kicad_sch').write_text(
        f'(kicad_sch (version 20250114) (uuid "u") (lib_symbols {libs}) {body})\n')
    ctx = checks.Context(project.load(root))
    ctx.stock_libs = dict.fromkeys(stock)
    return checks.typed_pins(ctx)


def test_an_ic_whose_pins_have_no_type(tmp_path):
    # ERC finds nothing on such a part, whatever is wired to it
    found = typed_pins(tmp_path, ('U1', 'p:CPU', ['passive'] * 8),
                       ('U2', 'p:CPU', ['passive'] * 8), ('U3', 'p:RAM', ['unspecified'] * 9))
    assert [(s, w) for s, _, w in found] == [('error', 'U1 U2 U3')]
    assert found[0][1].startswith('U1, U2, U3: every pin is passive or has no type, so ERC')
    # one typed pin is enough: which of the others need one is the designer's to say
    assert typed_pins(tmp_path, ('U1', 'p:CPU', ['power_in'] + ['passive'] * 9)) == []


def test_untyped_pins_that_are_right(tmp_path):
    passive = ['passive'] * 12
    # a stock symbol is KiCad's to type, and a connector, a socket or a network has no direction
    assert typed_pins(tmp_path, ('U1', 'Lib:Array', passive), ('J1', 'p:Edge', passive),
                      ('RN1', 'p:Net', passive), stock=['Lib']) == []
    # a few pins (a clamp, an optocoupler) may well all be passive: said, not refused
    found = typed_pins(tmp_path, ('U1', 'p:Clamp', ['passive'] * 6))
    assert [s for s, _, _ in found] == ['warning']


def test_drc_keeps_findings_separate_and_detects_disabled_checks():
    problems = [dict(type='clearance', severity='warning', description=f'J{i}',
                     items=[dict(pos=dict(x=i, y=2))]) for i in range(5)]
    found = checks.summarize(problems)
    assert len(found) == 5 and all(s == 'error' for s, _, _ in found)
    assert found[-1][-1] == '(4, 2) mm'
    result = checks.drc_coverage(dict(ignored_checks=[dict(key='shorting_items')],
                                      violations=[dict(problems[0], excluded=True)]))
    assert [s for s, _, _ in result] == ['error', 'warning']


def test_missing_drc_parity_fails_closed(tmp_path, monkeypatch):
    from pathlib import Path

    from kicad_harness import project
    project.init(tmp_path, 'b')
    (tmp_path / 'b.kicad_pcb').write_text('(kicad_pcb)')

    def fake(*args):
        Path(args[-2]).write_text('{"violations": [], "unconnected_items": []}')
    monkeypatch.setattr(checks, 'kicad_cli', fake)
    ctx = checks.Context(project.load(tmp_path))
    with pytest.raises(checks.Missing, match='schematic_parity'):
        checks.drc_gate(ctx)
    assert checks.fab_outputs(ctx)[0][0] == 'error'
