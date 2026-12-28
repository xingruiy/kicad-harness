import pytest

from kicad_harness import schematic


def write_sheet(path, *sheets):
    body = ''.join(f'\t(sheet (at 0 0) (size 10 10) (property "Sheetname" "{n}" (at 0 0 0)) '
                   f'(property "Sheetfile" "{f}" (at 0 0 0)))\n' for n, f in sheets)
    path.write_text(f'(kicad_sch\n\t(version 20250114)\n{body})\n')


def test_sheet_tree_and_names(tmp_path):
    write_sheet(tmp_path / 'top.kicad_sch', ('Ch 1', 'channel.kicad_sch'),
                ('Ch2', 'channel.kicad_sch'), ('Power', 'power.kicad_sch'))
    write_sheet(tmp_path / 'channel.kicad_sch', ('Filter', 'filter.kicad_sch'))
    write_sheet(tmp_path / 'power.kicad_sch', ('Aux', 'aux.kicad_sch'))
    write_sheet(tmp_path / 'filter.kicad_sch')
    tree = schematic.sheet_tree(str(tmp_path / 'top.kicad_sch'))
    assert tree == [(('Ch 1',), 'channel.kicad_sch'), (('Ch 1', 'Filter'), 'filter.kicad_sch'),
                    (('Ch2',), 'channel.kicad_sch'), (('Ch2', 'Filter'), 'filter.kicad_sch'),
                    (('Power',), 'power.kicad_sch'), (('Power', 'Aux'), 'aux.kicad_sch')]
    assert schematic.sheet_svg_names(tree) == {
        ('Ch 1',): 'channel-Ch_1', ('Ch2',): 'channel-Ch2',
        ('Ch 1', 'Filter'): 'filter-Ch_1-Filter', ('Ch2', 'Filter'): 'filter-Ch2-Filter',
        ('Power',): 'power', ('Power', 'Aux'): 'aux'}


def test_netdiff(tmp_path):
    before = {'VIN': {'J1.1', 'U1.3'}, 'GND': {'J1.3', 'U1.1'}, 'OLD': {'R1.1', 'R2.1'},
              'Net-(R3-Pad1)': {'R3.1', 'U1.4'}, 'Net-(R4-Pad1)': {'R4.1', 'U1.5'}}
    after = {'VIN': {'J1.1', 'U1.3', 'C1.1'}, 'GND': {'J1.3', 'U1.1'}, 'NEW': {'R1.1', 'R2.1'},
             'Net-(U1-Pad4)': {'R3.1', 'U1.4'}, 'Net-(R4-Pad1)': {'R4.1', 'U1.6'}}
    d = schematic.netdiff(before, after)
    assert d['changed'] == [dict(net='VIN', added=['C1.1'], removed=[])]
    assert d['renamed'] == [('OLD', 'NEW')]                 # same pins: a rename
    assert d['removed'] == [dict(net='Net-(R4-Pad1)', pins=['R4.1', 'U1.5'])]
    assert d['added'] == [dict(net='Net-(R4-Pad1)', pins=['R4.1', 'U1.6'])]
    assert not schematic.netdiff(before, before)['changed']
    txt = tmp_path / 'n.txt'
    txt.write_text('2 parts, 2 nets\nGND: J1.3 U1.1\nVIN: J1.1 U1.3\n')
    js = tmp_path / 'n.json'
    js.write_text('{"nets": {"GND": [["J1", "3", ""], ["U1", "1", "GND"]], '
                  '"VIN": [["J1", "1", ""], ["U1", "3", "VI"]]}, "components": {}}')
    assert schematic.read_nets(str(txt)) == schematic.read_nets(str(js)) == {
        'GND': {'J1.3', 'U1.1'}, 'VIN': {'J1.1', 'U1.3'}}
    from kicad_harness.cli import main
    assert main(['sch', 'netdiff', str(txt), str(js)]) == 0


def test_split_value():
    assert schematic.split_value('100n 50V X7R 0402') == ('100n', '50V X7R', '0402', '')
    assert schematic.split_value('10k, 1%') == ('10k', '1%', '', '')
    assert schematic.split_value('4k7') == ('4k7', '', '', '')
    assert schematic.split_value('22u SRP7028A') == ('22u', '', '', 'SRP7028A')
    assert schematic.split_value('Ferrite bead') == ('Ferrite bead', None, None, None)


def test_field_fixes(tmp_path, stock):
    from kicad_harness.sheet import Schematic
    path = str(tmp_path / 'b.kicad_sch')
    s = Schematic.new(path)
    s.root.place('Device:R', (50.8, 50.8), ref='R1', value='10k 1%',
                 footprint='Resistor_SMD:R_0603_1608Metric')
    s.root.place('Device:R', (76.2, 50.8), ref='R2', value='1k', fields={'Rating': '1%'})
    s.root.place('Device:R', (101.6, 50.8), ref='L1', value='22u 3A SRP7028A')
    s.root.place('Device:R', (127.0, 50.8), ref='D1', value='red',
                 footprint='LED_SMD:LED_0603_1608Metric')
    s.save()
    rows = schematic.field_fixes(path)
    assert [(r['ref'], r['set'], r['show'], r['problem']) for r in rows] == [
        ('R1', {'Value': '10k', 'Rating': '1%', 'Package': '0603'}, [], ''),
        ('R2', {}, ['Rating'], ''),                       # hidden: S3 wants it shown
        ('L1', {'Value': '22u', 'Rating': '3A', 'MPN': 'SRP7028A'}, [], ''),
        ('D1', {'Package': '0603'}, [], '')]              # any part with a sized footprint
    schematic.field_fixes(path, fix=True)
    assert schematic.field_fixes(path) == []
    syms = {x['ref']: x for x in schematic.symbols(path)}
    assert syms['R1']['fields']['Value'] == '10k' and syms['R1']['fields']['Rating'] == '1%'
    assert 'Rating' not in syms['R1']['hidden'] and 'Rating' not in syms['R2']['hidden']
    assert 'MPN' in syms['L1']['hidden'] and 'Package' in syms['R1']['hidden']
    assert schematic.hidden_ratings(syms.values()) == []
    syms['R1']['hidden'].append('Rating')
    assert schematic.hidden_ratings(syms.values()) == ["R1: Rating '1%' is hidden; show it"]


def test_note_fixes(tmp_path, stock):
    from kicad_harness.sheet import Schematic
    path = str(tmp_path / 'b.kicad_sch')
    s = Schematic.new(path)
    s.root.text('CH1: 12 V / 12 A\n- R1 sets the gain.\nC1 filters it.\n  (p.12)', (10, 10))
    s.root.text('one line', (10, 40))
    s.save()
    rows = schematic.note_fixes(path)
    assert [r['after'] for r in rows] == [
        'CH1: 12 V / 12 A\n\u2022 R1 sets the gain.\n\u2022 C1 filters it.\n  (p.12)']
    schematic.note_fixes(path, fix=True)
    assert schematic.note_fixes(path) == []


def test_bulleted_wrapped_prose_tables_and_headings():
    from kicad_harness.sheet import bulleted
    D = '\u2022'
    # a sentence wrapped across lines is one bullet; a sentence ending inside a line ends it
    assert bulleted('Priority mode: MODE = VIN1. VIN wins when +5V > 4.48 V\n'
                    '(34.8k / 10k); otherwise USB VBUS.\nR208 sets it.') == (
        f'{D} Priority mode: MODE = VIN1.\n{D} VIN wins when +5V > 4.48 V\n'
        f'  (34.8k / 10k); otherwise USB VBUS.\n{D} R208 sets it.')
    assert bulleted('MS5611 on SPI1, CS on PC2, 3.3 V supply\nwith 100 nF at pin 1.\n'
                    'IST8310 on I2C3.') == (
        f'{D} MS5611 on SPI1, CS on PC2, 3.3 V supply\n  with 100 nF at pin 1.\n'
        f'{D} IST8310 on I2C3.')
    # table rows get one, the header row doesn't; headings stay; indented Markdown under a
    # heading is top level
    note = bulleted('PIN MAP\nPin   Function\nPA0   UART4_TX\nPA1   UART4_RX\n\n'
                    'PORTING NOTES\n  *  Use fmu-v5 as a base.\n  *  Remap the UARTs in\n'
                    '     board.h.')
    assert note == (f'PIN MAP\nPin   Function\n{D} PA0   UART4_TX\n{D} PA1   UART4_RX\n\n'
                    f'PORTING NOTES\n{D} Use fmu-v5 as a base.\n{D} Remap the UARTs in\n'
                    '  board.h.')
    assert bulleted(note) == note
    # a key / value table without a header: every row gets one, and a line indented under
    # a row's value column is that cell wrapped, kept where it lines up
    note = bulleted('OVERVIEW\n  Input   6S LiPo on XT60.  TVS, bulk cap.\n'
                    '  BEC     Dual buck:  CH1 12 V 12 A\n'
                    '                      CH2 5 V 6 A\n'
                    '  ESC     4 x AM32,\n          telemetry wired-AND.')
    assert note == (f'OVERVIEW\n{D} Input   6S LiPo on XT60.  TVS, bulk cap.\n'
                    f'{D} BEC     Dual buck:  CH1 12 V 12 A\n'
                    '                      CH2 5 V 6 A\n'
                    f'{D} ESC     4 x AM32,\n          telemetry wired-AND.')
    assert bulleted(note) == note
    assert bulleted('One sentence wrapped at the width\nof the note.') == \
        'One sentence wrapped at the width\nof the note.'


def test_part_number_not_a_quantity():
    from kicad_harness.schematic import PART_NUMBER
    assert not any(PART_NUMBER.fullmatch(v) for v in ('25MHZ', '100NF', '22UH', '470KOHM'))
    assert all(PART_NUMBER.fullmatch(v) for v in ('TPS54331DR', '1N4148W', '74HC00', '2N7002'))


def test_erc_exclusion_keys(tmp_path):
    (tmp_path / 'top.kicad_sch').write_text(
        '(kicad_sch (version 20250114) (uuid "r00t")\n'
        ' (sheet (at 0 0) (size 10 10) (uuid "mcu1") (property "Sheetname" "MCU" (at 0 0 0))'
        ' (property "Sheetfile" "mcu.kicad_sch" (at 0 0 0))))\n')
    write_sheet(tmp_path / 'mcu.kicad_sch')
    paths = schematic.sheet_uuid_paths(str(tmp_path / 'top.kicad_sch'))
    assert paths == {'/': '/r00t', '/MCU/': '/r00t/mcu1'}
    report = {'sheets': [{'path': '/MCU/', 'violations': [
        {'type': 'pin_to_pin', 'description': 'Pins of type Power output and Power output',
         'items': [{'description': 'Symbol U3 Pin E7 [VCAP, Power output, Line]',
                    'pos': {'x': 1.1684, 'y': 2.032}, 'uuid': 'a'},
                   {'description': 'Symbol U3 Pin F8 [VCAP, Power output, Line]',
                    'pos': {'x': 1.1684, 'y': 2.0574}, 'uuid': 'b'}]},
        {'type': 'pin_to_pin', 'description': 'other',
         'items': [{'description': 'Symbol U4 Pin 1 [X]', 'pos': {'x': 1, 'y': 1},
                    'uuid': 'c'}]}]}]}
    rule = dict(type='pin_to_pin', refs=['U3'], match='VCAP', comment='VCAP pins tied')
    assert schematic.erc_exclusion_keys(report, paths, [rule]) == [
        ('pin_to_pin|1168400|2032000|a|b|/r00t/mcu1|/r00t/mcu1|/r00t/mcu1', 'VCAP pins tied')]
    assert schematic.erc_exclusion_keys(report, paths, [{**rule, 'match': 'VDD'}]) == []
    # later KiCad 10 releases report mm rather than mm / 100: the same key
    for v in report['sheets'][0]['violations']:
        for i in v['items']:
            i['pos'] = {k: c * 100 for k, c in i['pos'].items()}
    assert schematic.erc_pos_scale(report) == 1e4
    assert schematic.erc_exclusion_keys(report, paths, [rule]) == [
        ('pin_to_pin|1168400|2032000|a|b|/r00t/mcu1|/r00t/mcu1|/r00t/mcu1', 'VCAP pins tied')]


def test_erc_exclusion_keys_in_another_language(tmp_path):
    """KiCad describes an ERC item in its own language: its part is found by the item's id, on
    the sheet copy the violation is on."""
    (tmp_path / 'top.kicad_sch').write_text(
        '(kicad_sch (version 20260306) (uuid "r00t")\n' + ''.join(
            f' (sheet (at 0 0) (size 10 10) (uuid "s{n}") (property "Sheetname" "{n}" (at 0 0 0))'
            ' (property "Sheetfile" "sub.kicad_sch" (at 0 0 0)))\n' for n in 'AB') + ')\n')
    (tmp_path / 'sub.kicad_sch').write_text(
        '(kicad_sch (version 20260306) (uuid "s0b")\n'
        ' (symbol (lib_id "Amp:Dual") (at 0 0 0) (unit 1) (uuid "u") (pin "2" (uuid "p2"))'
        ' (property "Reference" "U1" (at 0 0 0)) (instances (project "top"'
        ' (path "/r00t/sA" (reference "U1") (unit 1))'
        ' (path "/r00t/sB" (reference "U7") (unit 1))))))\n')
    sch = str(tmp_path / 'top.kicad_sch')
    parts, paths = schematic.item_refs(sch), schematic.sheet_uuid_paths(sch)
    assert parts == {i: {'/r00t/sA': 'U1', '/r00t/sB': 'U7'} for i in ('u', 'p2')}
    report = {'sheets': [{'path': f'/{n}/', 'violations': [
        {'type': 'pin_to_pin', 'description': 'x', 'items': [
            {'description': '\u7b26\u53f7 \u5f15\u811a 2', 'uuid': 'p2',
             'pos': {'x': 50.8, 'y': 50.8}}]}]} for n in 'AB']}

    def keys(ref, **kw):
        rule = dict(type='pin_to_pin', refs=[ref], comment='')
        return [k.split('|')[-1] for k, _ in schematic.erc_exclusion_keys(
            report, paths, [rule], **kw)]
    assert keys('U1') == []                                  # by the words alone: not found
    assert keys('U1', parts=parts) == ['/r00t/sA']
    assert keys('U7', parts=parts) == ['/r00t/sB'] and keys('U9', parts=parts) == []


def test_root_uuid_problem(tmp_path):
    """A .kicad_pro copied from another project names another top-level sheet UUID than the
    root file's: KiCad's editor then drops exclusion paths, so exclude_erc refuses."""
    import json
    sch = str(tmp_path / 'top.kicad_sch')
    (tmp_path / 'top.kicad_sch').write_text('(kicad_sch (version 20260306) (uuid "r00t"))\n')
    assert schematic.root_uuid_problem(sch) is None                 # no project file
    pro = tmp_path / 'top.kicad_pro'
    pro.write_text(json.dumps({'erc': {'erc_exclusions': []}}))
    assert schematic.root_uuid_problem(sch) is None                 # no top_level_sheets
    tops = lambda u: json.dumps({'erc': {'erc_exclusions': []}, 'schematic': {
        'top_level_sheets': [{'filename': 'top.kicad_sch', 'name': 'top', 'uuid': u}]}})
    pro.write_text(tops('r00t'))
    assert schematic.root_uuid_problem(sch) is None
    pro.write_text(tops('0ther'))
    problem = schematic.root_uuid_problem(sch)
    assert 'r00t' in problem and 'Set the (uuid) of top.kicad_sch to 0ther' in problem
    pro.write_text(tops('00000000-0000-0000-0000-000000000000'))    # KiCad's own, on opening
    assert 'set it to r00t' in schematic.root_uuid_problem(sch)
    pro.write_text(tops('0ther'))
    with pytest.raises(ValueError, match='0ther'):
        schematic.exclude_erc(sch, [dict(type='pin_to_pin', refs=['U1'], comment='x')])
    assert json.loads(pro.read_text())['erc']['erc_exclusions'] == []


def test_duplicate_refs(tmp_path):
    """A power symbol on the root numbered like one on a sub-sheet is a duplicate; the units
    of one part are not, nor a repeated sheet's parts, which each copy's instance names."""
    import json

    def sym(uuid, lib, ref, unit, paths):
        inst = ''.join(f'(path "{p}" (reference "{r}") (unit {unit}))' for p, r in paths)
        return (f' (symbol (lib_id "{lib}") (at 0 0 0) (unit {unit}) (uuid "{uuid}")'
                f' (property "Reference" "{ref}" (at 0 0 0))'
                f' (instances (project "top" {inst})))\n')

    def block(uuid, name):
        return (f' (sheet (at 0 0) (size 10 10) (uuid "{uuid}") (property "Sheetname" "{name}"'
                f' (at 0 0 0)) (property "Sheetfile" "sub.kicad_sch" (at 0 0 0)))\n')
    (tmp_path / 'top.kicad_sch').write_text(
        '(kicad_sch (version 20260306) (uuid "r00t")\n'
        + sym('p1', 'power:GND', '#PWR03', 1, [('/r00t', '#PWR03')])
        + block('sa', 'A') + block('sb', 'B') + ')\n')
    (tmp_path / 'sub.kicad_sch').write_text(
        '(kicad_sch (version 20260306) (uuid "s0b")\n'
        + sym('p2', 'power:GND', '#PWR01', 1, [('/r00t/sa', '#PWR01'), ('/r00t/sb', '#PWR03')])
        + sym('u1', 'Amp:Dual', 'U1', 1, [('/r00t/sa', 'U1'), ('/r00t/sb', 'U2')])
        + sym('u2', 'Amp:Dual', 'U1', 2, [('/r00t/sa', 'U1'), ('/r00t/sb', 'U2')]) + ')\n')
    sch = str(tmp_path / 'top.kicad_sch')
    assert [p for _, p, _ in schematic.sheet_instances(sch)] == ['/r00t', '/r00t/sa',
                                                                 '/r00t/sb']
    errs = schematic.duplicate_refs(sch)
    assert len(errs) == 1 and errs[0].startswith('#PWR03 names 2 symbols (on /, /B/)')
    (tmp_path / 'top.kicad_pro').write_text(json.dumps(
        {'erc': {'rule_severities': {'duplicate_reference': 'ignore'}}}))
    assert schematic.duplicate_refs(sch) == []


def test_moved_exclusion():
    key = 'pin_to_pin|889000|1981200|a|b|/r|/r|/r'
    assert schematic.moved_exclusion('pin_to_pin|2108200|2743200|a|b|/r|/r|/r', key)
    assert not schematic.moved_exclusion(key, key)                         # the same one
    assert not schematic.moved_exclusion('pin_to_pin|2108200|2743200|a|c|/r|/r|/r', key)
    assert not schematic.moved_exclusion('pin_not_connected|1|2|a|b|/r|/r|/r', key)


@pytest.mark.kicad
def test_exclude_erc(tmp_path):
    """Two regulators with their outputs tied on a sub-sheet: KiCad honours the key exclude_erc
    writes.  (Two PWR_FLAGs on one net are no pin conflict to KiCad 11.)"""
    import json

    from kicad_harness.sheet import Schematic
    path = str(tmp_path / 'top.kicad_sch')
    (tmp_path / 'top.kicad_pro').write_text(json.dumps({'erc': {'erc_exclusions': []}}))
    s = Schematic.new(path)
    s.root.sheet('Sub', 'sub.kicad_sch', (25.4, 25.4), (25.4, 15.24))
    sub = s.files['sub.kicad_sch']
    u1 = sub.place('Regulator_Linear:AMS1117-3.3', (50.8, 50.8), ref='U1')
    u2 = sub.place('Regulator_Linear:AMS1117-3.3', (78.74, 50.8), ref='U2', mirror='y')
    sub.wire(u1.pins['2'], u2.pins['2'])                      # both VO, power outputs
    s.save()
    rule = dict(type='pin_to_pin', refs=['U1', 'U2'], comment='outputs tied on purpose')
    keys, missed = schematic.exclude_erc(path, [rule])
    assert len(keys) == 1 and missed == []
    pro = json.load(open(tmp_path / 'top.kicad_pro'))
    assert pro['erc']['erc_exclusions'] == [[keys[0], 'outputs tied on purpose']]
    assert schematic.exclude_erc(path, [rule])[0] == keys     # nothing added twice
    assert len(json.load(open(tmp_path / 'top.kicad_pro'))['erc']['erc_exclusions']) == 1


def test_bom_in_a_csv_file_is_csv(tmp_path, monkeypatch, capsys):
    """One table, its cells as they are in the schematic and without the parts that KiCad keeps
    out of the BOM; Markdown under any other name."""
    import csv

    from kicad_harness.cli import main
    part = dict(value='10k', footprint='Lib:R', dnp=False, in_bom=True, datasheet='',
                fields={'Rating': '1/10 W, 1%', 'LCSC': 'C1', 'LCSC_Reuse': 'C2'})
    parts = {'R10': part, 'R2': dict(part, dnp=True, footprint=''), 'TP1': dict(part, in_bom=False)}
    monkeypatch.setattr(schematic, 'export', lambda sch: ({}, parts))

    def bom(name, *args):
        assert main(['sch', 'bom', *args, '-o', str(tmp_path / name)]) == 0
        return (tmp_path / name).read_text(encoding='utf-8')
    rows = list(csv.DictReader(bom('parts.CSV', 'a.kicad_sch').splitlines()))
    fitted = dict(Ref='R10', Value='10k', Rating='1/10 W, 1%', Package='', Footprint='Lib:R',
                  LCSC='C1 / C2', Note='', DNP='')
    assert rows == [dict(fitted, Ref='R2', Footprint='', DNP='DNP'), fitted]
    two = bom('two.csv', 'a.kicad_sch::Main', 'b.kicad_sch', '--columns', 'Ref,DNP,Value')
    assert two.splitlines() == ['Board,Ref,DNP,Value', 'Main,R2,DNP,10k', 'Main,R10,,10k',
                                'b,R2,DNP,10k', 'b,R10,,10k']
    assert bom('parts.md', 'a.kicad_sch').startswith('# Bill of materials\n')


def test_erc_counts_an_excluded_twin_as_excluded(tmp_path):
    """KiCad reports some pin conflicts twice with the same items and marks only the first
    as excluded: the second, with the same key, counts as excluded too."""
    (tmp_path / 'top.kicad_sch').write_text('(kicad_sch (version 20250114) (uuid "r00t"))\n')
    v = {'type': 'pin_to_pin', 'description': 'Pins of type Open collector and Power output',
         'items': [{'description': 'Symbol U2 Pin 5 [ST]', 'pos': {'x': 2.1336, 'y': 0.7112},
                    'uuid': 'a'},
                   {'description': 'Symbol #FLG01 Pin 1', 'pos': {'x': 0.3556, 'y': 0.6604},
                    'uuid': 'b'}]}
    key = schematic.erc_violation_key(v, '/r00t', 1e6)
    assert key == 'pin_to_pin|2133600|711200|a|b|/r00t|/r00t|/r00t'
    assert schematic.excluded_twin(v, '/r00t', 1e6, {key: 'ST tied to GND'})
    assert not schematic.excluded_twin({**v, 'excluded': True}, '/r00t', 1e6, {key: ''})
    assert not schematic.excluded_twin(v, '/r00t', 1e6, {})
    import json
    (tmp_path / 'top.kicad_pro').write_text(json.dumps(
        {'erc': {'erc_exclusions': [[key, 'ST tied to GND']]}}))
    assert schematic.project_erc_exclusions(str(tmp_path / 'top.kicad_sch')) == {
        key: 'ST tied to GND'}
