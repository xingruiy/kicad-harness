import json

import pytest
from conftest import context, files, sym, sym_file

from kicad_harness import changes as C, session
from kicad_harness.sexpr import dump, find, find_all, laid_out, parse
from kicad_harness.sheet import Schematic, field_spots, flips_justify, turn


@pytest.mark.parametrize('rot, mirror, want', [
    (0, None, (1, -2)), (90, None, (-2, -1)), (180, None, (-1, 2)), (270, None, (2, 1)),
    (0, 'x', (1, 2)), (90, 'x', (-2, 1)), (0, 'y', (-1, -2)), (90, 'y', (2, -1))])
def test_turn(rot, mirror, want):
    assert turn(1, 2, rot, mirror) == want


def test_flips_justify():
    assert [flips_justify(r, m) for m in (None, 'y') for r in (0, 90, 180, 270)] == [
        False, True, True, False, True, False, False, True]


def test_field_spots():
    def spots(*a, **kw):
        return [(round(x, 3), round(y, 3), j) for x, y, j in field_spots(*a, **kw)]
    box = (-1, -2, 1, 2)
    assert spots(box, {'top', 'bottom'}, 2) == [(2.27, -1.27, 'left'), (2.27, 1.27, 'left')]
    assert spots(box, {'left', 'right'}, 2) == [(0, -3.905, None), (0, 3.905, None)]
    assert spots(box, {'top', 'right', 'left'}, 2) == [(0, 3.905, None), (0, 6.445, None)]
    assert spots(box, {'top'}, 1, power=True) == [(0, 3.905, None)]


def props(node):
    return {p[1]: p for p in find_all(node, 'property')}


def test_place_rotated(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    r = s.root.place('Device:R', (50.8, 50.8), ref='R1', value='10k', rot=90,
                     fields={'Rating': '50 V'})
    assert r.pins == {'1': (46.99, 50.8), '2': (54.61, 50.8)}
    p = props(r.node)
    assert find(p['Reference'], 'at')[3] == 90 and find(p['Value'], 'at')[3] == 90
    assert find(p['Reference'], 'at')[2] < 50.8 < find(p['Value'], 'at')[2]
    assert find(p['Rating'], 'hide') and not find(find(p['Rating'], 'effects'), 'hide')
    u = s.root.place('Regulator_Linear:REG-33', (25.4, 25.4), ref='U1')
    assert u.pin('VI') == (17.78, 25.4)
    s.save()
    t = parse(open(tmp_path / 'b.kicad_sch').read())
    assert [x[1] for x in find_all(find(t, 'lib_symbols'), 'symbol')] == [
        'Device:R', 'Regulator_Linear:REG-33']
    assert find(find(find(find(t, 'symbol'), 'instances'), 'project'), 'path')[2] == \
        ['reference', 'R1']


def test_what_is_written_is_in_the_format_of_kicad_11(tmp_path, stock):
    """A hidden field says so itself, not in its effects, and a symbol has all its flags."""
    from kicad_harness.sexpr import KICAD, SCHEMATIC_FORMAT
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    s.root.place('Device:R', (50.8, 50.8), ref='R1', fields={'Rating': '50 V'})
    s.root.sheet('Ch1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    s.save()
    for name in ('b.kicad_sch', 'ch.kicad_sch'):
        t = parse((tmp_path / name).read_text())
        assert [find(t, k)[1] for k in ('version', 'generator', 'generator_version')] == [
            SCHEMATIC_FORMAT, 'kicad-harness', KICAD] and not find(t, 'embedded_fonts')
    t = parse((tmp_path / 'b.kicad_sch').read_text())
    part = find(t, 'symbol')
    assert [str(x[0]) for x in part[1:10]] == [
        'lib_id', 'at', 'unit', 'body_style', 'exclude_from_sim', 'in_bom', 'on_board',
        'in_pos_files', 'dnp']
    for p in find_all(part, 'property') + find_all(find(t, 'sheet'), 'property'):
        assert not find(find(p, 'effects'), 'hide'), p[1]
        assert find(p, 'show_name') and find(p, 'do_not_autoplace'), p[1]
    assert find(props(part)['Footprint'], 'hide') and not find(props(part)['Value'], 'hide')


def test_repeated_sheet(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('Ch1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16), pins=['IN'])
    assert s.root.sheet_pins['Ch1'] == {'IN': (20.32, 22.86)}
    s.root.place('Device:R', (100, 100), ref='R1')
    ch.place('Device:R', (50.8, 50.8), ref={'Ch1': 'R101', 'Ch2': 'R201'})
    s.root.sheet('Ch2', 'ch.kicad_sch', (50.8, 20.32), (20.32, 10.16))
    paths = ch.copies
    assert list(paths) == ['Ch1', 'Ch2']
    s.save()
    t = parse(open(tmp_path / 'ch.kicad_sch').read())
    inst = find(find(find(t, 'symbol'), 'instances'), 'project')
    assert [(x[1], find(x, 'reference')[1]) for x in find_all(inst, 'path')] == [
        (paths['Ch1'], 'R101'), (paths['Ch2'], 'R201')]
    top = parse(open(tmp_path / 'top.kicad_sch').read())
    pages = [find(find(find(find(b, 'instances'), 'project'), 'path'), 'page')[1]
             for b in find_all(top, 'sheet')]
    assert pages == ['2', '3']
    # opened again: the copies come back, new symbols need a reference per copy
    s2 = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    assert s2.files['ch.kicad_sch'].copies == paths
    s2.files['ch.kicad_sch'].place('Device:R', (76.2, 50.8), ref='R102')
    with pytest.raises(ValueError, match='used 2 times'):
        s2.save()


def uuid_of(node):
    return find(node, 'uuid')[1]


def test_save_writes_only_changed_files(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('A', 'a.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    ch.text(['first', 'second'], (10.16, 10.16))
    ch.text('one\nline', (10.16, 30.48))
    assert len(s.save()) == 2
    text = (tmp_path / 'a.kicad_sch').read_text()
    assert '"\u2022 first\\n\u2022 second"' in text and '"one\\nline"' in text
    s2 = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    assert s2.save() == []                                  # nothing changed, nothing written
    s2.files['a.kicad_sch'].label('X', (50.8, 50.8))
    assert s2.save() == [str(tmp_path / 'a.kicad_sch')]
    assert '"one\\nline"' in (tmp_path / 'a.kicad_sch').read_text()


def test_redraw_keeps_uuids_fields_and_power_numbers(tmp_path, stock):
    path = str(tmp_path / 'b.kicad_sch')
    s = Schematic.new(path)
    r = s.root.place('Device:R', (50.8, 50.8), ref='R1', value='10k')
    s.root.power('power:GND', (25.4, 76.2))
    s.root.power('power:GND', (50.8, 76.2))
    s.save()
    t = parse(open(path).read())
    sid = uuid_of(r.node)
    node = next(n for n in find_all(t, 'symbol') if uuid_of(n) == sid)
    node.insert(node.index(props(node)['Value']) + 1,
                ['property', 'LCSC', 'C25804', ['at', 50.8, 50.8, 0]])   # added in KiCad
    props(node)['Description'][2] = ''                                    # emptied in KiCad
    open(path, 'w').write(dump(t))

    s = Schematic.open(path)
    s.root.clear()
    assert not find_all(s.root.tree, 'symbol')
    r2 = s.root.place('Device:R', (76.2, 50.8), ref='R1', value='4k7')   # moved, new value
    s.root.power('power:GND', (50.8, 76.2))                                # same place
    s.root.power('power:GND', (101.6, 76.2))                               # new
    s.save()
    assert uuid_of(r2.node) == sid
    assert props(r2.node)['LCSC'][2] == 'C25804' and props(r2.node)['Value'][2] == '4k7'
    assert props(r2.node)['Description'][2] == ''          # not the library's text again
    pw = {find(n, 'at')[1]: props(n)['Reference'][2]
          for n in find_all(parse(open(path).read()), 'symbol') if props(n)['Value'][2] == 'GND'}
    assert pw == {50.8: '#PWR02', 101.6: '#PWR01'}       # kept #PWR02; #PWR01 was free
    with pytest.raises(ValueError, match='already on'):
        s.root.place('Device:R', (10.16, 10.16), ref='R1')


def test_move_keeps_uuid_and_copies(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('Ch1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    s.root.sheet('Ch2', 'ch.kicad_sch', (50.8, 20.32), (20.32, 10.16))
    r = ch.place('Device:R', (50.8, 50.8), ref={'Ch1': 'R101', 'Ch2': 'R201'})
    s.save()
    s = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    ch = s.files['ch.kicad_sch']
    m = ch.move('R201', (76.2, 50.8), rot=90)
    assert uuid_of(m.node) == uuid_of(r.node) and m.pins['1'] == (72.39, 50.8)
    assert sorted(find(p, 'reference')[1] for p in
                  find_all(find(find(m.node, 'instances'), 'project'), 'path')) == ['R101', 'R201']
    assert m.sides == {'1': 'left', '2': 'right'}
    assert ch.pin('R101.2') == (80.01, 50.8) and ch.symbol('R101').side('2') == 'right'
    with pytest.raises(KeyError, match='not found'):
        ch.pin('R9.1')


def test_move_lays_out_only_fields_with_text(tmp_path, stock):
    """A field KiCad left visible but empty (a Description of "") shows nothing: moving
    the part must not keep a line for it between the ones that show."""
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('Ch1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    ch.place('Device:R', (50.8, 50.8), ref='R1', value='33', rot=90,
             fields={'Rating': '1/16W'}, show=('Reference', 'Value', 'Rating'))
    s.save()
    s = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    ch = s.files['ch.kicad_sch']
    node = ch.symbol('R1').node
    desc = next(p for p in find_all(node, 'property') if p[1] == 'Description')
    desc[2] = ''
    for x in (desc, find(desc, 'effects') or []):
        h = find(x, 'hide')
        if h:
            x.remove(h)
    m = ch.move('R1', (50.8, 63.5), field_side='right')
    f = {p[1]: find(p, 'at')[1:3] for p in find_all(m.node, 'property')}
    ys = sorted(f[k][1] for k in ('Reference', 'Value', 'Rating'))
    assert round(ys[1] - ys[0], 3) == round(ys[2] - ys[1], 3)  # no gap where Description was
    assert ys[0] < 63.5 < ys[2]                                # centred on the part
    m = ch.set_fields('R1', {'Package': '0402'}, show=('Package',), field_side='right')
    f = {p[1]: find(p, 'at')[1:3] for p in find_all(m.node, 'property')}
    ys = sorted(f[k][1] for k in ('Reference', 'Value', 'Rating', 'Package'))
    assert len({round(b - a, 3) for a, b in zip(ys, ys[1:])}) == 1


def test_field_at_after_place_survives_save(tmp_path, stock):
    """A part placed with its fields left for save() to lay out, then moved with field_at:
    save() keeps the fields where field_at put them."""
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    sh = s.root
    sh.place('Device:R', (50.8, 50.8), ref='R1', value='10k')
    sh.move('R1', (50.8, 50.8), field_at={'Reference': (63.5, 40.64), 'Value': (63.5, 43.18)})
    s.save()
    node = Schematic.open(str(tmp_path / 'top.kicad_sch')).root.symbol('R1').node
    f = {p[1]: tuple(find(p, 'at')[1:3]) for p in find_all(node, 'property')}
    assert f['Reference'] == (63.5, 40.64) and f['Value'] == (63.5, 43.18)


def test_set_fields(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('Ch1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    s.root.sheet('Ch2', 'ch.kicad_sch', (50.8, 20.32), (20.32, 10.16))
    r = ch.place('Device:R', (50.8, 50.8), ref={'Ch1': 'R101', 'Ch2': 'R201'}, value='10k',
                 fields={'Package': '0402'})
    s.save()
    s = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    ch = s.files['ch.kicad_sch']
    m = ch.set_fields('R201', {'Rating': '1/16W', 'Package': '0603'}, show=('Rating',))
    s.save()
    node = next(n for n in find_all(parse(open(tmp_path / 'ch.kicad_sch').read()), 'symbol')
                if uuid_of(n) == uuid_of(r.node))
    f = props(node)
    assert uuid_of(m.node) == uuid_of(r.node) and find(node, 'at')[1:3] == [50.8, 50.8]
    assert f['Rating'][2] == '1/16W' and not find(f['Rating'], 'hide') and \
        not find(find(f['Rating'], 'effects'), 'hide')
    assert f['Package'][2] == '0603' and find(f['Package'], 'effects')
    assert find(f['Value'], 'at')[1:3] != find(f['Rating'], 'at')[1:3]    # laid out apart
    assert sorted(find(p, 'reference')[1] for p in
                  find_all(find(find(node, 'instances'), 'project'), 'path')) == ['R101', 'R201']
    with pytest.raises(KeyError, match='not found'):
        ch.set_fields('R9', {'Rating': '1W'})
    with pytest.raises(KeyError, match='no field'):
        ch.set_fields('R101', {}, show=('MPN',))


def test_reference_field_is_the_lowest_copy(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('Ch2', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))   # first in the root
    s.root.sheet('Ch1', 'ch.kicad_sch', (50.8, 20.32), (20.32, 10.16))
    r = ch.place('Device:R', (50.8, 50.8), ref={'Ch2': 'R201', 'Ch1': 'R101'})
    s.save()
    assert props(r.node)['Reference'][2] == 'R101'
    s = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    ch = s.files['ch.kicad_sch']
    ch.clear()
    ch.place('Device:R', (50.8, 50.8), ref='R101')       # a redraw finds it by R101 again
    s.save()
    assert [p.ref for p in Schematic.open(str(tmp_path / 'top.kicad_sch'))
            .files['ch.kicad_sch'].symbols()] == ['R101']


def test_private_library_fields_stay_in_the_library(tmp_path, stock):
    # KiCad stops reading a sheet at a field written without its value, silently dropping
    # every part after it: a private field is not copied to the placed symbol
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    j = s.root.place('Connector_Generic:Conn_01x02', (50.8, 50.8), ref='J1')
    s.save()
    assert all(p[1] != 'private' and len(p) > 2 and isinstance(p[2], str)
               for p in find_all(j.node, 'property'))
    lib = find(find(parse(open(tmp_path / 'b.kicad_sch').read()), 'lib_symbols'), 'symbol')
    assert ['property', 'private', 'KLC_S3.3', 'library-only note'] == \
        find(lib, 'property')[:4]                       # the library copy keeps it


def test_junctions_on_save(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    r = s.root.place('Device:R', (50.8, 50.8), ref='R1')          # pins at y 46.99 / 54.61
    top = r.pins['1']
    s.root.wire((40.64, top[1]), (60.96, top[1]))                # through pin 1: a junction
    s.root.wire((40.64, 30.48), (40.64, 40.64), (40.64, 60.96))  # straight on: none
    s.root.wire((30.48, 40.64), (40.64, 40.64))                  # a T at (40.64, 40.64)
    s.root.wire(r.pins['2'], (50.8, 63.5))                       # a wire end on a pin: none
    s.save()
    t = parse(open(tmp_path / 'b.kicad_sch').read())
    assert sorted(tuple(find(j, 'at')[1:]) for j in find_all(t, 'junction')) == [
        (40.64, 40.64), (40.64, top[1]), top]


def test_field_layout(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    a = s.root.place('Device:R', (50.8, 50.8), ref='R101', value='10k', rot=90)
    b = s.root.place('Device:R', (50.8, 53.34), ref='R102', value='10k', rot=90)
    c = s.root.place('Device:R', (88.9, 50.8), ref='R3', value='1k', field_side='right')
    s.save()

    def ys(p):
        return sorted(find(props(p.node)[k], 'at')[2] for k in ('Reference', 'Value'))
    assert all(y < 50.8 for y in ys(a)) and all(y > 53.34 for y in ys(b))
    assert find(props(c.node)['Reference'], 'at')[1] > 88.9


def test_field_spots_four_sides():
    box = (-5, -5, 5, 5)
    assert field_spots(box, {'top', 'bottom', 'left', 'right'}, 2) == [
        (6.27, -9.445, 'left'), (6.27, -6.905, 'left')]


def test_section(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    s.root.section('Input filter', (10.16, 10.16), (50.8, 25.4))
    s.save()
    t = parse(open(tmp_path / 'b.kicad_sch').read())
    rect = find(t, 'rectangle')
    assert find(rect, 'end')[1:] == [60.96, 35.56]
    assert find(find(rect, 'stroke'), 'type')[1] == 'dash'
    assert find(t, 'text')[1] == 'Input filter'


def test_bullets_with_title():
    from kicad_harness.sheet import bullets
    assert bullets(['a', 'b'], title='CH1: 12 V / 12 A') == 'CH1: 12 V / 12 A\n• a\n• b'
    assert bullets('a', title='T') == 'T\n• a' and bullets(['a']) == 'a'
    # an indented line continues the item above it
    assert bullets(['a', '  more of a', 'b']) == '• a\n  more of a\n• b'


def test_rename_sheet_keeps_references(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('Ch_1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    ch.place('Device:R', (50.8, 50.8), ref='R7', value='1k')
    s.save()
    s = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    s.root.rename_sheet('Ch_1', 'Channel 1')
    assert s.root.rename_sheet('Ch_1', 'Channel 1') is s.files['ch.kicad_sch']   # done
    with pytest.raises(KeyError):
        s.root.rename_sheet('Nope', 'X')
    ch = s.root.sheet('Channel 1', 'ch.kicad_sch', (20.32, 20.32), (25.4, 10.16))
    assert list(ch.copies) == ['Channel 1']
    ch.clear()
    ch.place('Device:R', (50.8, 50.8), ref='R7', value='1k')
    s.save()
    t = open(tmp_path / 'top.kicad_sch').read()
    assert '"Channel 1"' in t and '"Ch_1"' not in t
    s = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    assert [p.ref for p in s.files['ch.kicad_sch'].symbols()] == ['R7']
    assert len(find_all(s.root.tree, 'sheet')) == 1


def test_redraw_restores_value_footprint_and_copies(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    ch = s.root.sheet('Ch1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    s.root.sheet('Ch2', 'ch.kicad_sch', (50.8, 20.32), (20.32, 10.16))
    r = ch.place('Device:R', (50.8, 50.8), ref={'Ch1': 'R104', 'Ch2': 'R204'}, value='100k',
                 footprint='Resistor_SMD:R_0402_1005Metric', dnp=True)
    s.save()
    s = Schematic.open(str(tmp_path / 'top.kicad_sch'))
    ch = s.files['ch.kicad_sch']
    ch.clear()
    r2 = ch.place('Device:R', (63.5, 50.8), ref='R104')         # one reference is enough
    s.save()
    p = props(r2.node)
    assert (p['Value'][2], p['Footprint'][2]) == ('100k', 'Resistor_SMD:R_0402_1005Metric')
    assert find(r2.node, 'dnp')[1] is True and uuid_of(r2.node) == uuid_of(r.node)
    assert sorted(find(x, 'reference')[1] for x in find_all(
        find(find(r2.node, 'instances'), 'project'), 'path')) == ['R104', 'R204']


def test_redraw_lays_out_a_kept_field_named_in_show(tmp_path, stock):
    path = str(tmp_path / 'b.kicad_sch')
    s = Schematic.new(path)
    s.root.place('Device:R', (50.8, 50.8), ref='R1', value='10k', fields={'Rating': '50V'},
                 show=('Reference', 'Value', 'Rating'), field_side='right')
    s.save()
    at = {}
    for fields in (None, {'Rating': '50V'}):
        s = Schematic.open(path)
        s.root.clear()
        r = s.root.place('Device:R', (101.6, 50.8), ref='R1', fields=fields,
                         show=('Reference', 'Value', 'Rating'), field_side='left')
        p = props(r.node)
        assert p['Rating'][2] == '50V' and not find(find(p['Rating'], 'effects'), 'hide')
        at[bool(fields)] = find(p['Rating'], 'at')[1:3]
    assert at[False] == at[True] and at[False][0] < 101.6       # laid out, not carried


def test_fields_avoid_labels_and_power_text(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    s.root.label('BATT_CURR_SENSE', (45.72, 48.26))              # where R1's fields would go
    r = s.root.place('Device:R', (50.8, 50.8), ref='R1', value='10k', rot=90)
    s.save()
    label = s.root.text_boxes()[0]
    from kicad_harness.sheet import overlap
    assert all(overlap(b, label) == 0 for b in s.root.field_boxes(r.node))


def test_wire_refuses_diagonals(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    with pytest.raises(ValueError, match=r'diagonal: add a corner, e.g. '
                       r'wire\(\(0, 0\), \(2.54, 0\), \(2.54, 5.08\)\)'):
        s.root.wire((0, 0), (2.54, 5.08))
    s.root.wire((0, 0), (2.54, 0), (2.54, 5.08))


def test_drawing_problems(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    u1 = s.root.place('Regulator_Linear:REG-33', (50.8, 50.8), ref='U1')   # body y 48.8-52.8
    s.root.wire(u1.pin('VI'), (43.18, 40.64), (33.02, 40.64))
    s.root.label('IN', (33.02, 40.64))
    s.save()
    assert s.root.drawing_problems() == []

    s.root.place('Regulator_Linear:REG-33', (53.34, 51.435), ref='U2')   # on U1, off grid
    s.root.wire((40.64, 52.07), (60.96, 52.07))                  # through U1 and U2
    s.root.wire((35.56, 40.64), (38.1, 40.64))                   # on the wire to IN
    s.root.add(parse('(wire (pts (xy 30.48 30.48) (xy 35.56 33.02)))'))   # drawn by hand
    s.root.text('a note', (50.8, 50.8))
    found = s.root.drawing_problems()
    assert [m for sev, m in found if sev == 'error'] == [
        'wire (30.48, 30.48)-(35.56, 33.02) is diagonal: draw it horizontal and vertical, '
        'with a corner point',
        'wire (43.18, 40.64)-(33.02, 40.64) and wire (35.56, 40.64)-(38.1, 40.64) lie on '
        'each other',
        'U1 and U2 lie on each other',
        'wire (40.64, 52.07)-(60.96, 52.07) runs through U1',
        'wire (40.64, 52.07)-(60.96, 52.07) runs through U2']
    warnings = [m for sev, m in found if sev == 'warning']
    assert warnings[0] == 'U2 at (53.34, 51.435) is off the 1.27 mm grid'
    assert 'note "a note" lies on U1' in warnings
    assert 'wire (40.64, 52.07)-(60.96, 52.07) crosses note "a note"' in warnings


def test_sheet_pins_on_both_sides(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    s.root.sheet('A', 'a.kicad_sch', (20.32, 20.32), (25.4, 20.32),
                 pins=['X', ('Y', 'input'), ('Z', 'output', 'right'),
                       ('W', 'bidirectional', 'right', 35.56)])
    assert s.root.sheet_pins['A'] == {'X': (20.32, 22.86), 'Y': (20.32, 25.4),
                                      'Z': (45.72, 22.86), 'W': (45.72, 35.56)}
    block = find(s.root.tree, 'sheet')
    z = next(p for p in find_all(block, 'pin') if p[1] == 'Z')
    assert find(z, 'at')[1:] == [45.72, 22.86, 0]
    assert str(find(find(z, 'effects'), 'justify')[1]) == 'right'
    with pytest.raises(ValueError, match='off the block'):
        s.root.sheet('B', 'b.kicad_sch', (60.96, 20.32), (25.4, 10.16),
                     pins=[('Q', 'input', 'left', 40.64)])
    with pytest.raises(ValueError, match='left or right'):
        s.root.sheet('C', 'c.kicad_sch', (60.96, 50.8), (25.4, 10.16), pins=[('Q', 'input', 'top')])


def test_wire_legs_stubs_rails_and_pin_labels(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.place('Device:R', (50.8, 50.8), ref='R1')            # pin 1 up at y 46.99, 2 down
    sh.place('Regulator_Linear:REG-33', (25.4, 25.4), ref='U1')     # VI points left
    assert sh.wire('U1.VI', ('h', 12.7), ('v', 38.1)) == (12.7, 38.1)
    assert sh.pin_dir('U1.VI') == (-1, 0) and sh.pin_dir('R1.2') == (0, 1)
    assert sh.stub('R1.1', 2) == (50.8, 41.91)
    assert sh.gnd('R1.2') == (50.8, 54.61)                    # on the pin, it points down
    assert sh.rail('+3V3', (60.96, 50.8)) == (60.96, 50.8)
    assert sh.rail('+3V3', 'U1.VI') == (15.24, 22.86)         # stub left, then a step up
    assert sh.pin_label('IN', 'U1.VI', kind='hierarchical', n=0, shape='input') == (17.78, 25.4)
    with pytest.raises(ValueError, match='needs a point'):
        sh.wire(('h', 0))
    s.save()
    t = parse(open(tmp_path / 'b.kicad_sch').read())
    lab = find(t, 'hierarchical_label')
    assert lab[1] == 'IN' and find(lab, 'at')[1:] == [17.78, 25.4, 180]
    rots = sorted((find(find(n, 'at'), 'at') or find(n, 'at'))[3] for n in find_all(t, 'symbol')
                  if find(n, 'lib_id') and find(n, 'lib_id')[1].startswith('power:'))
    assert rots == [0, 0, 0]


def test_place_by_reference_after_clear(tmp_path, stock):
    path = str(tmp_path / 'b.kicad_sch')
    s = Schematic.new(path)
    s.root.place('Device:R', (50.8, 50.8), ref='R1', value='4k7')
    s.save()
    s = Schematic.open(path)
    s.root.clear()
    r = s.root.place(None, (25.4, 25.4), ref='R1')
    assert r.lib_id == 'Device:R' and props(r.node)['Value'][2] == '4k7'
    with pytest.raises(ValueError, match='no lib_id'):
        s.root.place(None, (25.4, 50.8), ref='R9')


def test_redraw_with_another_symbol_takes_its_library_fields(tmp_path, stock):
    path = str(tmp_path / 'b.kicad_sch')
    s = Schematic.new(path)
    s.root.place('Device:R', (50.8, 50.8), ref='R1', value='4k7', fields={'LCSC': 'C25744'})
    s.save()
    s = Schematic.open(path)
    s.root.clear()
    # the part swapped for another under the same reference (an NCP1117 for an XC6206):
    # Device:R's Description "Resistor" must not stay; C_Polarized's library has none
    r = s.root.place('Device:C_Polarized', (50.8, 50.8), ref='R1', value='10u')
    s.save()
    t = parse(open(path).read())
    node = next(n for n in find_all(t, 'symbol') if find(n, 'lib_id'))
    p = props(node)
    assert find(node, 'lib_id')[1] == 'Device:C_Polarized' and uuid_of(node) == uuid_of(r.node)
    assert 'Description' not in p
    assert p['LCSC'][2] == 'C25744' and p['Value'][2] == '10u'   # added in KiCad: kept
    # every cleared symbol was placed again and Device:R is no longer used: pruned
    assert [x[1] for x in find_all(find(t, 'lib_symbols'), 'symbol')] == ['Device:C_Polarized']


MCU_SYM = sym('MCU', '(property "Reference" "U" (at 0 5 0))', '(property "Value" "MCU" (at 0 3 0))',
              '(symbol "MCU_0_1" (rectangle (start -5 5) (end 5 -5)))',
              '(symbol "MCU_1_1" (pin bidirectional line (at -7.62 2.54 0) (length 2.54) '
              '(name "PA8") (number "42") (alternate "TIM1_CH1" bidirectional line) '
              '(alternate "USART1_CK" bidirectional line)) '
              '(pin bidirectional line (at -7.62 0 0) (length 2.54) (name "PA9") (number "43") '
              '(alternate "TIM1_CH2" bidirectional line)))')


def test_place_with_alternate_pin_functions(tmp_path, stock):
    (stock / 'MCU_Test.kicad_symdir').mkdir()
    (stock / 'MCU_Test.kicad_symdir' / 'MCU.kicad_sym').write_text(sym_file(MCU_SYM))
    path = str(tmp_path / 'b.kicad_sch')
    s = Schematic.new(path)
    u = s.root.place('MCU_Test:MCU', (50.8, 50.8), ref='U1', alternates={'PA8': 'TIM1_CH1'})
    assert u.pin('TIM1_CH1') == u.pin('PA8') == u.pins['42']     # the alternate names it
    with pytest.raises(ValueError, match='no alternate'):
        s.root.place('MCU_Test:MCU', (101.6, 50.8), ref='U2', alternates={'43': 'SPI1_SCK'})
    with pytest.raises(KeyError, match='not found'):
        s.root.place('MCU_Test:MCU', (101.6, 50.8), ref='U2', alternates={'PB0': 'X'})
    s.save()
    pins = lambda t: {p[1]: (find(p, 'alternate') or [0, None])[1] for p in
                      find_all(next(n for n in find_all(t, 'symbol') if find(n, 'lib_id')), 'pin')}
    assert pins(parse(open(path).read())) == {'42': 'TIM1_CH1', '43': None}
    # drawn again after clear(): the alternates stay unless given; None goes back
    s = Schematic.open(path)
    s.root.clear()
    s.root.place('MCU_Test:MCU', (50.8, 50.8), ref='U1', alternates={'PA9': 'TIM1_CH2'})
    s.save()
    assert pins(parse(open(path).read())) == {'42': 'TIM1_CH1', '43': 'TIM1_CH2'}
    s = Schematic.open(path)
    s.root.clear()
    s.root.place('MCU_Test:MCU', (50.8, 50.8), ref='U1', alternates={'PA8': None})
    s.save()
    assert pins(parse(open(path).read())) == {'42': None, '43': 'TIM1_CH2'}


# an LED: body within +-1.27, pins at +-3.81, emission arrows reaching past pin 1
LED_SYM = sym('LED', '(property "Reference" "D" (at 0 2.54 0))',
              '(property "Value" "LED" (at 0 -2.54 0))',
              '(symbol "LED_0_1" (polyline (pts (xy -1.27 -1.27) (xy -1.27 1.27))) '
              '(polyline (pts (xy 1.27 -1.27) (xy 1.27 1.27) (xy -1.27 0) (xy 1.27 -1.27))) '
              '(polyline (pts (xy -3.048 -0.762) (xy -4.572 -2.286))))',
              '(symbol "LED_1_1" (pin passive line (at -3.81 0 0) (length 2.54) '
              '(name "K") (number "1")) (pin passive line (at 3.81 0 180) (length 2.54) '
              '(name "A") (number "2")))')


def test_parts_overlap_where_their_graphics_do(tmp_path, stock):
    (stock / 'Device.kicad_symdir' / 'LED.kicad_sym').write_text(sym_file(LED_SYM))
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    d = s.root.place('Device:LED', (50.8, 50.8), ref='D1', rot=90)
    assert d.box[3] > d.pins['1'][1]          # the arrows reach past the cathode pin
    s.root.gnd(d.pins['1'])                   # ground symbol on the pin: beside the arrows
    assert [m for sev, m in s.root.drawing_problems() if sev == 'error'] == []
    s.root.gnd((d.pins['1'][0] + 1.27, d.pins['1'][1] - 1.27))   # its bar on the arrows
    assert [m for sev, m in s.root.drawing_problems() if 'lie on' in m] == [
        'D1 and power:GND lie on each other']


def test_field_side_centres_on_the_pins(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    c = s.root.place('Device:C_Polarized', (50.8, 50.8), ref='C1', fields={'Rating': '35V'},
                     show=('Reference', 'Value', 'Rating'), field_side='right')
    ys = sorted(find(props(c.node)[k], 'at')[2] for k in ('Reference', 'Value', 'Rating'))
    assert ys == [48.26, 50.8, 53.34]                        # not up at the pin-1 wire


def test_sections_and_merge(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.section('MCU', (10.16, 10.16), (50.8, 25.4))
    sh.section('Pull-up', (66.04, 10.16), (15.24, 40.64))
    assert [c.title for c in sh.sections()] == ['MCU', 'Pull-up']
    c = sh.merge_sections('MCU', 'Pull-up', title='MCU and pull-up')
    assert c.box == (10.16, 10.16, 81.28, 50.8)
    assert [x.title for x in sh.sections()] == ['MCU and pull-up']
    assert len(find_all(sh.tree, 'rectangle')) == 1
    with pytest.raises(KeyError):
        sh.section_named('Pull-up')


def test_relabel(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.label('SCK', (25.4, 25.4), kind='global', shape='bidirectional')
    sh.label('SCK', (50.8, 25.4), rot=180)
    sh.label('+3V3_SENS', (76.2, 25.4), rot=180, kind='global')
    uuid = find(find(sh.tree, 'global_label'), 'uuid')[1]
    assert sh.relabel('SCK', 'hierarchical', shape='output') == 2
    assert sh.relabel('+3V3_SENS', 'power', lib_id='power:+3V3') == 1
    assert sh.relabel('NOPE') == 0
    s.save()
    t = parse(open(tmp_path / 'b.kicad_sch').read())
    assert not find_all(t, 'global_label') and not find_all(t, 'label')
    hl = find_all(t, 'hierarchical_label')
    assert [(h[1], str(find(h, 'shape')[1])) for h in hl] == [('SCK', 'output')] * 2
    assert find(hl[0], 'uuid')[1] == uuid
    pw = next(n for n in find_all(t, 'symbol') if find(n, 'lib_id'))
    assert find(pw, 'lib_id')[1] == 'power:+3V3' and props(pw)['Value'][2] == '+3V3_SENS'
    assert find(pw, 'at')[1:] == [76.2, 25.4, 90]            # pointing left, as the label read


def test_relabel_power_points_off_the_wire(tmp_path, stock):
    """A label on a wire reads along it: the power symbol made from it points where no
    wire leaves, its own natural way first (up for a rail, down for a ground)."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.wire((25.4, 25.4), (50.8, 25.4))
    sh.label('+5V', (25.4, 25.4))                            # wire end, reading right
    sh.wire((25.4, 50.8), (50.8, 50.8))
    sh.label('DGND', (38.1, 50.8))                           # middle of a wire
    sh.wire((76.2, 25.4), (76.2, 50.8))
    sh.label('+5V', (76.2, 25.4), rot=270)                   # wire end, reading down
    assert sh.wire_ways((38.1, 50.8)) == {(1, 0), (-1, 0)}
    sh.relabel('+5V', 'power', lib_id='power:+3V3')
    sh.relabel('DGND', 'power', lib_id='power:GND')
    ways = {}
    for p in sh.symbols():
        pin = next(iter(p.pins.values()))
        ways[pin] = {'top': (0, 1), 'bottom': (0, -1), 'left': (1, 0),
                     'right': (-1, 0)}[next(iter(p.sides.values()))]
    assert ways[(25.4, 25.4)] == (0, -1)       # up, not along the wire to the right
    assert ways[(38.1, 50.8)] == (0, 1)        # ground: down
    assert ways[(76.2, 25.4)] == (0, -1)       # up, away from the wire below
    for at, way in ways.items():
        assert way not in sh.wire_ways(at)
    assert not [m for e, m in sh.drawing_problems() if 'runs through' in m]


def test_relabel_power_symbol_to_label(tmp_path, stock):
    """A rail that becomes a switched net: its power symbols turn into labels at their
    pin, reading the way the symbol pointed."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.power('power:GND', (50.8, 50.8))                     # bars down
    sh.power('power:GND', (76.2, 50.8), rot=180)            # bars up
    sh.power('power:+3V3', (25.4, 50.8))                    # another net: stays
    assert sh.relabel('GND', 'global', shape='output') == 2
    s.save()
    t = parse(open(tmp_path / 'b.kicad_sch').read())
    libs = [find(n, 'lib_id')[1] for n in find_all(t, 'symbol') if find(n, 'lib_id')]
    assert libs == ['power:+3V3']
    gl = sorted((find(g, 'at')[1:], str(find(g, 'shape')[1])) for g in find_all(t, 'global_label'))
    assert gl == [([50.8, 50.8, 270], 'output'), ([76.2, 50.8, 90], 'output')]
    assert sh.relabel('GND', 'power') == 2                  # and back
    assert sh.relabel('+3V3', 'power') == 0                 # power to power: labels only


def test_drawing_problems_notes_sharing_a_line(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    s.root.text([f'line {i} of a long note with several bullets' for i in range(10)],
                (25.4, 25.4))
    s.root.text(['next note, one line too high', 'second line'], (25.4, 44.45))
    s.root.text(['clear of both', 'second line'], (25.4, 55.88))
    found = [m for _, m in s.root.drawing_problems()]
    assert found == ['note "• line 0 of a long note with s" overlaps note "• next note, one '
                     'line too high"']


def test_drawing_problems_note_past_its_section(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    long = 'a bullet far too long for its frame, so it runs on past the right edge'
    s.root.section('Notes', (25.4, 25.4), (50.8, 25.4))      # notes 7.62 mm under the
    s.root.text(['short', long], (27.94, 33.02))              # frame, clear of its title
    s.root.section('Wide', (25.4, 76.2), (203.2, 25.4))
    s.root.text(['short', long], (27.94, 83.82))
    found = [m for _, m in s.root.drawing_problems()]
    assert len(found) == 1 and 'runs past section "Notes"' in found[0]


def test_stacked_pins_are_one_connection(tmp_path):
    """A FET's three source pins share one point: with one wire there that is two
    connections, not four, and needs no junction."""
    pin = '(pin passive line (at 0 -2.54 90) (length 2.54) (name "S") (number "{}"))'
    (tmp_path / 'f.kicad_sch').write_text(
        '(kicad_sch (version 20250114) (uuid "u") (paper "A4") (lib_symbols '
        '(symbol "t:FET" (symbol "FET_1_1" (rectangle (start -1.27 -1.27) (end 1.27 1.27)) '
        + ' '.join(pin.format(n) for n in '123') + '))) '
        '(symbol (lib_id "t:FET") (at 50.8 50.8 0) (unit 1) (uuid "s") '
        '(property "Reference" "Q1" (at 0 0 0)) (property "Value" "x" (at 0 0 0))) '
        '(wire (pts (xy 50.8 53.34) (xy 50.8 60.96))))')
    sheet = Schematic.open(str(tmp_path / 'f.kicad_sch')).root
    assert sheet.symbol('Q1').pins == {n: (50.8, 53.34) for n in '123'}
    assert sheet.missing_junctions() == []
    # the name finds them, as one pin: they stand on one point
    assert sheet.symbol('Q1').pin('S') == sheet.pin('Q1.S') == (50.8, 53.34)
    assert sheet.pin_dir('Q1.S') == (0, 1)


def test_drawing_problems_missing_junctions(tmp_path, stock):
    """A sheet edited by hand: save() only adds junctions on sheets drawn through this
    module, so drawing_problems() reports the ones missing."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    s.root.add(parse('(wire (pts (xy 25.4 25.4) (xy 35.56 25.4)))'))
    s.root.add(parse('(wire (pts (xy 30.48 25.4) (xy 30.48 30.48)))'))    # tee, no junction
    for x in (40.64, 45.72):                                               # three wire ends
        s.root.add(parse(f'(wire (pts (xy 43.18 25.4) (xy {x} 25.4)))'))
    s.root.add(parse('(wire (pts (xy 43.18 25.4) (xy 43.18 30.48)))'))
    assert s.root.drawing_problems() == [
        ('error', 'no junction at (30.48, 25.4): what ends on the middle of the wire there '
                  'is not connected to it'),
        ('warning', 'no junction at (43.18, 25.4), where three or more connections meet')]
    s.root.add_junctions()
    assert s.root.drawing_problems() == []


def test_set_page_paper_and_title_block(tmp_path):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'), title='Old')
    ch = s.root.sheet('Ch1', 'ch.kicad_sch', (20.32, 20.32), (20.32, 10.16))
    ch.set_page('A3', title='Channel', rev='B', comment2='note')
    s.root.set_page(title='Board')
    assert ch.page() == (420, 297)
    s.save()
    t = parse(open(tmp_path / 'ch.kicad_sch').read())
    assert find(t, 'paper')[1] == 'A3'
    tb = find(t, 'title_block')
    assert find(tb, 'title')[1] == 'Channel' and find(tb, 'rev')[1] == 'B'
    assert find(tb, 'comment')[1:] == [2, 'note']
    t = parse(open(tmp_path / 'top.kicad_sch').read())
    assert find(find(t, 'title_block'), 'title')[1] == 'Board'
    assert len(find_all(find(t, 'title_block'), 'title')) == 1
    with pytest.raises(ValueError):
        ch.set_page('A9')
    with pytest.raises(ValueError):
        ch.set_page(author='me')


def test_wire_from_own_pin_across_the_body(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    u = s.root.place('Regulator_Linear:REG-33', (81.28, 50.8), ref='U1', mirror='y')
    p = u.pins['3']                                             # on the right, mirrored
    s.root.wire(p, (55.88, p[1]))                               # back across U1
    assert any('runs through U1' in m for _, m in s.root.drawing_problems())
    v = s.root.place('Regulator_Linear:REG-33', (81.28, 76.2), ref='U2', mirror='y')
    s.root.wire(v.pins['3'], (101.6, v.pins['3'][1]))           # away from it
    assert not any('through U2' in m for _, m in s.root.drawing_problems())


def test_labels_where_a_wire_belongs(tmp_path, stock):
    """Within a section parts are wired: a net labelled twice there is reported, one
    label per section (naming the net or carrying it out) is not."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.section('Divider', (25.4, 25.4), (50.8, 50.8))
    sh.section('Load', (86.36, 25.4), (25.4, 50.8))
    sh.place('Device:R', (38.1, 50.8), ref='R1')
    sh.place('Device:R', (55.88, 50.8), ref='R2')
    sh.place('Device:R', (99.06, 50.8), ref='R3')
    sh.pin_label('MID', 'R1.1', n=1)
    sh.pin_label('MID', 'R2.1', n=1)           # next to R1: a wire belongs here
    sh.pin_label('OUT', 'R2.2', n=1)
    sh.pin_label('OUT', 'R3.2', n=1)           # in another section: fine
    found = [m for _, m in sh.label_problems()]
    assert len(found) == 1 and found[0].startswith(
        'label MID stands 2 times in section "Divider" ((38.1, 44.45), (55.88, 44.45)): '
        'wire those points to each other')
    assert found[0] in [m for _, m in sh.drawing_problems()]


def test_section_goes_out_to_the_block_grid(tmp_path, stock):
    """A frame covers what was asked, with its corners on the 5.08 mm block grid."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    s.root.section('Filter', (12.7, 39.37), (31.75, 12.7))
    c = s.root.section_named('Filter')
    assert c.box == (10.16, 35.56, 45.72, 55.88)
    assert find(c.text, 'at')[1:3] == [12.7, 38.1]          # 2.54 mm in, 2.54 mm bold (S5)


def test_align_sections_on_save(tmp_path, stock):
    """save() lines up frames drawn this session: one top, and one bottom, per row; one
    left edge per column; right edges within reach.  Frames only grow, and stop where
    they would take in or cut another block's parts."""
    from kicad_harness.sexpr import S, Sym
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.section('A', (25.4, 25.4), (50.8, 50.8))           # (25.4, 25.4)-(76.2, 76.2)
    sh.section('B', (96.52, 30.48), (30.48, 30.48))       # top 5.08 low, short
    sh.section('C', (30.48, 86.36), (55.88, 25.4))        # left 5.08 in, right 10.16 out
    sh.section('D', (101.6, 86.36), (25.4, 10.16))        # in C's row, short
    sh.place('Device:R', (114.3, 104.14), ref='R1')      # under D: D cannot reach C's bottom
    hint = 'not lined up: move it (or its contents) so they line up, or set them clearly apart'
    assert sorted(m for _, m in sh.section_problems()) == [
        f'sections "A" and "B": tops 5.08 mm apart, {hint}',
        f'sections "A" and "C": left edges 5.08 mm apart, {hint}',
        f'sections "A" and "C": right edges 10.16 mm apart, {hint}',
        f'sections "B" and "D": left edges 5.08 mm apart, {hint}']
    s.save()
    sh = Schematic.open(str(tmp_path / 'b.kicad_sch')).root
    box = {c.title: c.box for c in sh.sections()}
    assert box == {'A': (25.4, 25.4, 86.36, 76.2),            # C's right edge
                   'B': (96.52, 25.4, 127.0, 76.2),           # A's top and A's bottom
                   'C': (25.4, 86.36, 86.36, 111.76),         # A's left edge
                   'D': (96.52, 86.36, 127.0, 96.52)}         # B's left edge, held off R1
    assert sh.section_problems() == []
    # a frame drawn by hand, off the grid, is reported, not moved by save()
    sh.add(S('rectangle', S('start', 139.7, 26.67), S('end', 160.02, 50.8),
             S('stroke', S('width', 0), S('type', Sym('dash')))))
    sh.text('E', (140.97, 27.94), size=1.524, bold=True)
    found = [m for _, m in sh.section_problems()]
    assert any('section "E" frame (139.7, 26.67)-(160.02, 50.8) is off the 5.08 mm '
               'block grid' in m for m in found)
    assert any('"B" and "E": tops 1.27 mm apart' in m for m in found)


def test_sections_drawn_by_hand(tmp_path, stock):
    """A frame drawn in KiCad with its title lower in the corner."""
    from kicad_harness.sexpr import S, Sym
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.add(S('rectangle', S('start', 30.48, 30.48), S('end', 129.54, 147.32),
             S('stroke', S('width', 0.254), S('type', Sym('dash'))),
             S('fill', S('type', Sym('none')))))
    sh.text('Hall sensors', (33.02, 35.56), size=2.54, bold=True)
    sh.text('Not a title', (40.64, 60.96), size=2.54, bold=True)
    sh.add(S('rectangle', S('start', 152.4, 30.48), S('end', 203.2, 60.96),
             S('stroke', S('width', 0.254), S('type', Sym('dash')))))     # no title: not a section
    assert [c.title for c in sh.sections()] == ['Hall sensors']
    c = sh.section_named('Hall sensors')
    c.resize((25.4, 25.4), (101.6, 127.0))
    assert c.box == (25.4, 25.4, 127.0, 152.4)
    assert find(c.text, 'at')[1:3] == [27.94, 30.48]                     # same offset as before


def test_passive_fields_and_footprint(tmp_path, stock):
    from kicad_harness.sheet import chip_footprint
    assert chip_footprint('R', '0603') == 'Resistor_SMD:R_0603_1608Metric'
    assert chip_footprint('C', '1210') == 'Capacitor_SMD:C_1210_3225Metric'
    with pytest.raises(ValueError, match='footprint='):
        chip_footprint('C', 'D16x25')
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    r = s.root.resistor((50.8, 50.8), '10k', '1/10W', '0603', ref='R1', rot=90)
    p = props(r.node)
    assert p['Footprint'][2] == 'Resistor_SMD:R_0603_1608Metric'
    assert p['Rating'][2] == '1/10W' and p['Package'][2] == '0603'
    from kicad_harness.sheet import hidden
    assert not hidden(p['Rating']) and hidden(p['Package'])
    with pytest.raises(ValueError, match='rating is required'):
        s.root.resistor((76.2, 50.8), '10k', '', ref='R2')


def test_decoupling_bank(tmp_path, stock):
    """Capacitors in a row on one rail wire and one ground wire, one symbol each."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    caps = sh.decoupling((50.8, 50.8), [dict(value='100nF', rating='16V X7R', ref=f'C{i}')
                                        for i in (1, 2, 3)] +
                         [dict(value='1uF', rating='16V X5R', package='0603', ref='C4')],
                         rail='+3V3', pitch=10.16)
    assert [c.ref for c in caps] == ['C1', 'C2', 'C3', 'C4']
    assert [sorted(c.pins.values(), key=lambda q: q[1])[0] for c in caps] == [
        (round(50.8 + 10.16 * i, 2), 46.99) for i in range(4)]
    wires = sorted(tuple(tuple(q[1:3]) for q in find_all(find(w, 'pts'), 'xy'))
                   for w in find_all(sh.tree, 'wire'))
    assert wires == [((50.8, 46.99), (81.28, 46.99)), ((50.8, 54.61), (81.28, 54.61))]
    powers = sorted(p.lib_id for p in sh.symbols() if p.ref.startswith('#') or not p.ref)
    assert powers == ['power:+3V3', 'power:GND']
    assert find(caps[3].node, 'property') and \
        props(caps[3].node)['Footprint'][2] == 'Capacitor_SMD:C_0603_1608Metric'
    s.save()
    sheet = Schematic.open(str(tmp_path / 'b.kicad_sch')).root
    assert sheet.drawing_problems() == []
    # C2, C3 on both wires, and C1 where the power symbols meet its pins and the wires
    assert len(find_all(sheet.tree, 'junction')) == 6
    with pytest.raises(ValueError):
        sh.decoupling((50.8, 50.8), [])


def test_drawing_problems_field_across_a_section(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.place('Device:R', (53.34, 50.8), ref='R1', value='10k', field_side='right')
    sh.section('Divider', (35.56, 35.56), (20.32, 30.48))  # its right edge cuts R1's fields
    sh.place('Device:R', (101.6, 50.8), ref='R2', value='10k', field_side='right')
    sh.section('Clear', (88.9, 38.1), (25.4, 25.4))
    found = [m for _, m in sh.drawing_problems()]
    assert found and all('crosses the frame of section "Divider"' in m for m in found)
    assert any(m.startswith('R1 Reference') for m in found)


def test_decoupling_ground_each(tmp_path, stock):
    """ground='each': the rail wire along the top, a ground symbol under every capacitor."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.decoupling((50.8, 50.8), [dict(value='100nF', rating='16V X7R', ref=f'C{i}')
                                 for i in (1, 2, 3)], pitch=10.16, ground='each')
    wires = [tuple(tuple(q[1:3]) for q in find_all(find(w, 'pts'), 'xy'))
             for w in find_all(sh.tree, 'wire')]
    assert wires == [((50.8, 46.99), (71.12, 46.99))]
    powers = sorted(p.lib_id for p in sh.symbols() if p.ref.startswith('#') or not p.ref)
    assert powers == ['power:+3V3'] + ['power:GND'] * 3
    s.save()
    assert Schematic.open(str(tmp_path / 'b.kicad_sch')).root.drawing_problems() == []
    with pytest.raises(ValueError):
        sh.decoupling((50.8, 50.8), [dict(value='1uF', rating='16V')], ground='x')


def test_decoupling_pitch_clears_the_fields(tmp_path, stock):
    """Without a pitch each capacitor stands on the 2.54 mm grid clear of the fields of
    the one before it, however long its value and rating."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    caps = sh.decoupling((50.8, 50.8), [
        dict(value='100nF', rating='16V X7R', ref='C1'),
        dict(value='4.7uF', rating='50V X7R 1210 low ESL', package='1210', ref='C2'),
        dict(value='1uF', rating='16V X5R', ref='C3')])
    xs = [find(c.node, 'at')[1] for c in caps]
    assert all(abs((x - 50.8) / 2.54 - round((x - 50.8) / 2.54)) < 1e-6 for x in xs)
    for a, b in zip(caps, caps[1:]):
        right = max(bx[2] for _, _, bx in sh.fields_shown(a.node))
        assert b.box[0] > right
    assert xs[2] - xs[1] > xs[1] - xs[0]           # C2's long rating pushes C3 further
    assert [m for _, m in sh.drawing_problems(junctions=False)] == []


def test_drawing_problems_texts_meeting_off_grid(tmp_path, stock):
    """Two fields a fraction of a line apart, overlapping by a few characters: too small a
    share of their boxes for covers(), but the glyphs run into each other."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.place('Device:R', (50.8, 50.8), ref='R1', value='1N5819W', show=('Value',),
             field_at={'Value': (60.96, 50.8)})
    sh.place('Device:R', (88.9, 50.8), ref='R2', value='10V X5R', show=('Value',),
             field_at={'Value': (66.04, 50.8)})
    for p in find_all(sh.symbol('R2').node, 'property'):
        if p[1] == 'Value':
            find(p, 'at')[2] = 51.7                     # 0.9 mm lower, as stacked fields sit
    found = [m for _, m in sh.drawing_problems()]
    assert any('R1 Value overlaps R2 Value' in m for m in found), found


def test_drawing_problems_section_title_at_its_own_size(tmp_path, stock):
    """A section title is 2.54 mm text: a power symbol's value on its right half is found,
    though a 1.27 mm box of the title would end before it."""
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    sh = s.root
    sh.section('Bank 16', (15.24, 15.24), (127, 71.12))
    sh.power('power:+3V3', (27.94, 24.13))
    found = [m for _, m in sh.drawing_problems()]
    assert 'power:+3V3 Value overlaps note "Bank 16"' in found, found
    (_, title), = [t for t in sh.texts() if t[0] == 'note "Bank 16"']
    assert title[3] - title[1] == pytest.approx(2.54 * 1.6)


def test_sheet_pin_takes_its_labels_direction(tmp_path):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    a = s.root.sheet('A', 'a.kicad_sch', (20.32, 20.32), (25.4, 20.32),
                     pins=['X', ('Y', None, 'right'), ('Z', 'input'), 'W'])
    a.label('X', (50.8, 50.8), kind='hierarchical', shape='output')   # drawn after the block
    a.label('Y', (50.8, 55.88), kind='hierarchical', shape='bidirectional')
    a.label('Z', (50.8, 60.96), kind='hierarchical', shape='output')  # given: kept
    s.save()
    pins = {name: shape for _, _, name, shape, _ in
            Schematic.open(str(tmp_path / 'top.kicad_sch')).root.block_pins()}
    assert pins == {'X': 'output', 'Y': 'bidirectional', 'Z': 'input', 'W': 'passive'}


def test_sheets_in_folders_are_named_from_their_parent(tmp_path, stock):
    """As KiCad reads them (schematic.sheet_file): a sheet in sub/ that holds one of sub/deep/
    names it deep/..., and one of the root's folder ../..."""
    from kicad_harness.schematic import sheet_instances, sheet_tree
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    at, size = (20.32, 20.32), (25.4, 15.24)
    a = s.root.sheet('A', 'sub/a.kicad_sch', at, size, pins=[('X', 'input')])
    a.label('X', (50.8, 50.8), kind='hierarchical', shape='output')
    b = a.sheet('B', 'sub/deep/b.kicad_sch', at, size)
    c = b.sheet('C', 'c.kicad_sch', at, size)
    c.place('Device:R', (50.8, 50.8), ref='R1')
    s.save()
    assert sheet_tree(s.path) == [(('A',), 'sub/a.kicad_sch'), (('A', 'B'), 'sub/deep/b.kicad_sch'),
                                  (('A', 'B', 'C'), 'c.kicad_sch')]
    named = [props(find(parse((tmp_path / f).read_text()), 'sheet'))['Sheetfile'][2]
             for f in ('top.kicad_sch', 'sub/a.kicad_sch', 'sub/deep/b.kicad_sch')]
    assert named == ['sub/a.kicad_sch', 'deep/b.kicad_sch', '../../c.kicad_sch']
    again = Schematic.open(s.path)
    assert set(again.files) == set(s.files) == {
        'top.kicad_sch', 'sub/a.kicad_sch', 'sub/deep/b.kicad_sch', 'c.kicad_sch'}
    assert again.files['c.kicad_sch'].copies == {'A/B/C': sheet_instances(s.path)[-1][1]}
    assert again.root.block_pins()[0][1] == 'sub/a.kicad_sch'          # a key of .files
    assert again.files['sub/a.kicad_sch'].sheet('B', 'sub/deep/b.kicad_sch', at, size) is \
        again.files['sub/deep/b.kicad_sch']                            # found, not made anew
    with pytest.raises(ValueError, match='not b.kicad_sch'):
        again.root.sheet('A', 'b.kicad_sch', at, size)


def test_pin_nets(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'top.kicad_sch'))
    s.root.sheet('A', 'a.kicad_sch', (20.32, 20.32), (25.4, 20.32),
                 pins=[('P', 'output', 'right', 25.4), ('Q', 'output', 'right', 30.48),
                       ('R', 'output', 'right', 35.56)])
    s.root.sheet('B', 'b.kicad_sch', (76.2, 20.32), (25.4, 20.32),
                 pins=[('P', 'input', 'left', 25.4), ('Q', 'input', 'left', 30.48),
                       ('R', 'input', 'left', 35.56)])
    pin = s.root.sheet_pins
    s.root.wire(pin['A']['P'], pin['B']['P'])                  # wired straight across
    s.root.wire(pin['A']['Q'], (55.88, 30.48))                 # joined by a local label
    s.root.label('Q', (55.88, 30.48))
    s.root.wire((66.04, 30.48), pin['B']['Q'])
    s.root.label('Q', (66.04, 30.48))
    s.root.wire(pin['B']['R'], (68.58, 35.56))                 # B.R ends in a power symbol
    s.root.power('power:+3V3', (68.58, 35.56))
    nets = {tuple(sorted(f'{p[0]}.{p[2]}' for p in pins)): other
            for pins, other in s.root.pin_nets()}
    assert nets == {('A.P', 'B.P'): set(), ('A.Q', 'B.Q'): set(), ('A.R',): set(),
                    ('B.R',): {'power'}}


# ------------------------------------------------------------------ ctx.sch of `kh edit`
CAP = dict(value='100n', footprint='parts:C_A', fields={'Rating': '16 V X7R'})


def refs(ctx):
    """{instance path: (reference, unit)} of the parts as the edit has them."""
    return {r['path']: (r['ref'], r['unit']) for r in ctx.sch.uses().symbols}


def ids(changes):
    return {(c.document, c.uuid) for c in changes}


def test_a_capacitor_beside_the_regulator(kit, ctx):
    before, was = files(kit), refs(ctx)
    c = ctx.sch.add_symbol('parts:CAP', beside='U1', **CAP)
    supply = ctx.sch.connect(f'{c.ref}.1', 'U1.VI')
    ground = ctx.sch.connect('C1.2', net='GND')
    made = ctx.changes()
    assert c.ref == 'C1' and {x.op for x in made} == {'add'}
    assert {x.document for x in made} == {'demo.kicad_sch'}
    assert ids(made) == {*c.changed, *supply.changed, *ground.changed} == ctx.sch.made
    part, = c.affected
    assert (part.ref, part.sheet, part.document) == ('C1', '/', 'demo.kicad_sch')
    now = refs(ctx)
    assert was.items() < now.items() and now[part.id] == ('C1', '1')       # nobody renumbered
    assert {i.ref for i in supply.affected} == {'C1', 'U1'}
    assert ctx.sch.joins == [[('C1', '1'), ('U1', '3')], [('C1', '2'), ('U1', '1')]]
    sheet = ctx.sch.sheet()
    root = sheet.joined()
    assert root(sheet.pin('C1.1')) == root(sheet.pin('U1.3')) == root((63.5, 76.2))
    assert root(sheet.pin('C1.1')) != root(sheet.pin('U1.1'))
    assert not [m for sev, m in sheet.drawing_problems() if sev == 'error']
    ctx.set('C1', 'Value', '1u')                                    # it is there for ctx too
    assert ctx.symbols('C1')[0].value == '1u' and files(kit) == before


def test_references_are_the_lowest_that_nothing_has(kit):
    (kit / 'demo.kicad_pcb').write_text(
        '(kicad_pcb (version 20260206) (footprint "x" (layer "F.Cu") (uuid "f1") (at 0 0)\n'
        ' (property "Reference" "C1") (path "/1/2")))')
    ctx = context(kit)
    assert ctx.sch.add_symbol('parts:CAP', beside='U1').ref == 'C2'       # C1 is on the board
    assert [ctx.sch.add_symbol('parts:RES', beside='R1').ref for _ in '12'] == ['R2', 'R3']
    assert ctx.sch.add_symbol('parts:RES', beside='R1', ref='R7').ref == 'R7'
    for taken in ('R9', 'R201'):                                    # on other sheets
        with pytest.raises(ValueError, match=f'{taken} is taken'):
            ctx.sch.add_symbol('parts:RES', beside='R1', ref=taken)
    assert len({r['uuid'] for r in ctx.sch.uses().symbols if r['ref'] in ('R2', 'R3')}) == 2


def test_a_sheet_used_twice_changes_in_both_places_or_not_at_all(ctx):
    paths = {i['sheet']: i['path'] for i in ctx.sch.uses().symbols if i['ref'] in ('R101', 'R201')}
    for call in (lambda **s: ctx.sch.add_symbol('parts:CAP', beside='R101', **s),
                 lambda **s: ctx.sch.set_fields('R101', {'Value': '2k2'}, **s),
                 lambda **s: ctx.sch.replace_footprint(paths['/Ch1/'], 'parts:C_B', **s),
                 lambda **s: ctx.set('R101', 'Value', '2k2', **s),
                 lambda **s: ctx.symbols('R101', **s)):
        for scope in (None, ['R101'], ['R101', 'R201', 'R1']):
            with pytest.raises(C.Shared) as e:
                call(scope=scope)
            assert {i.sheet for i in e.value.impact} == {'/Ch1/', '/Ch2/'}
    assert ctx.changes() == []
    c = ctx.sch.add_symbol('parts:CAP', beside='R101', scope='all', **CAP)
    assert {i.sheet: i.ref for i in c.affected} == {'/Ch1/': 'C1', '/Ch2/': 'C2'}
    assert len({i.id.rpartition('/')[2] for i in c.affected}) == 1       # one symbol, two parts
    with pytest.raises(C.Shared):
        ctx.sch.connect('C1.1', 'R101.1')
    ctx.sch.connect('C1.1', 'R101.1', scope=['C1', 'C2', 'R101', 'R201'])
    assert sorted(ctx.sch.joins) == [[('C1', '1'), ('R101', '1')], [('C2', '1'), ('R201', '1')]]
    done = ctx.sch.set_fields(paths['/Ch2/'], {'Value': '2k2'}, scope='all')
    assert len(done.changed) == 1 and {i.ref for i in done.affected} == {'R101', 'R201'}
    named = ctx.sch.add_symbol('parts:CAP', beside='R201', scope=['/Ch1/', '/Ch2/'],
                               ref={'/Ch1/': 'C11', '/Ch2/': 'C21'})
    assert {i.sheet: i.ref for i in named.affected} == {'/Ch1/': 'C11', '/Ch2/': 'C21'}
    with pytest.raises(ValueError, match='used 2 times'):
        ctx.sch.add_symbol('parts:CAP', beside='R201', scope='all', ref='C30')
    assert {x.document for x in ctx.changes()} == {'sub/ch.kicad_sch'}


def test_a_part_drawn_in_two_units(ctx):
    done = ctx.sch.set_fields('U2', {'Value': 'OPA', 'MPN': 'X1'})
    assert len(done.changed) == 2 and {i.unit for i in done.affected} == {'1', '2'}
    assert [(i.value, i.field('MPN')) for i in ctx.symbols('U2')] == [('OPA', 'X1')] * 2
    one = done.affected[0].id
    with pytest.raises(C.Shared, match='2 places'):                 # a field is the whole part's
        ctx.sch.set_fields(one, {'Value': 'TL072'})
    with pytest.raises(C.Unsupported, match='parts:SOT has no pad 4'):   # of the other unit
        ctx.sch.replace_footprint('U2', 'parts:SOT')
    u3 = ctx.sch.add_symbol('parts:DUAL', beside='U2', footprint='parts:SO8', value='OPB')
    more = ctx.sch.add_symbol('parts:DUAL', beside='U3', ref='U3', unit=2)
    assert u3.ref == more.ref == 'U3'
    assert [i.value for i in ctx.symbols('U3')] == ['OPB'] * 2
    with pytest.raises(ValueError, match='U3 is taken'):
        ctx.sch.add_symbol('parts:DUAL', beside='U3', ref='U3', unit=2)
    pins = [{p[1] for p in find_all(i.node, 'pin')} for i in ctx.symbols('U3')]
    assert pins == [{'1', '2', '3', '4'}] * 2          # KiCad would make up the missing ones


def test_connect_makes_no_short_and_nothing_twice(ctx):
    sheet = ctx.sch.sheet()
    sheet.no_connect(sheet.pin('U2.1'))
    start = ids(ctx.changes())
    for args, kw, error, message in [
            (('U1.3', 'R1.1'), {}, C.Unsupported, 'short'),
            (('R1.1',), dict(net='GND'), C.Unsupported, 'short'),
            (('R1.1',), dict(net='NOPE'), ValueError, 'no net NOPE'),
            (('R1.1',), dict(net='/Ch1/OUT'), ValueError, 'net of /Ch1/'),
            (('U2.1', 'U2.2'), {}, C.Unsupported, 'no-connect'),
            (('R1.1', 'R9.1'), {}, C.Unsupported, 'different sheets'),
            (('R101.1', 'R201.1'), dict(scope='all'), C.Unsupported, 'different sheets'),
            (('U2.2', 'U1.2'), dict(net='X'), C.Unsupported, 'short'),
            (('R1.9', 'U1.2'), {}, KeyError, "no pin '9'"),
            (('R99.1', 'U1.2'), {}, KeyError, 'no symbol R99'),
            (('R1.1',), {}, ValueError, 'connect')]:
        with pytest.raises(error, match=message):
            ctx.sch.connect(*args, **kw)
    assert ctx.sch.connect('R1.1', 'U1.2').changed == []            # by their labels, already
    assert ctx.sch.connect('R1.2', net='GND').changed == []
    assert ids(ctx.changes()) == start


def test_connect_by_name(ctx):
    a = ctx.sch.add_symbol('parts:CAP', beside='U1', **CAP).ref
    b = ctx.sch.add_symbol('parts:CAP', beside='R9', **CAP).ref
    assert ctx.sch.add_symbol('parts:RES', beside='U2').ref == 'R2'
    with pytest.raises(ValueError, match='a name with net='):
        ctx.sch.connect(f'{a}.1', 'R2.1', how='label')
    ctx.sch.connect(f'{a}.1', 'R2.1', net='SENSE', how='label')
    ctx.sch.connect(f'{a}.2', net='VOUT')
    ctx.sch.connect(f'{b}.2', 'U1.1')                     # the rail of another sheet
    ctx.sch.connect(f'{b}.1', net='/Hand/P')
    top, hand = ctx.sch.sheet(), ctx.sch.sheet('/Hand/')
    assert [n[1] for n in find_all(top.tree, 'label')].count('SENSE') == 2
    root = top.joined()
    assert root(top.pin(f'{a}.1')) == root(top.pin('R2.1')) != root(top.pin(f'{a}.2'))
    assert root(top.pin(f'{a}.2')) == root(top.pin('U1.2'))
    assert [p.ref for p in hand.symbols() if hand.is_power(p.node)] == ['#PWR03']
    assert hand.joined()(hand.pin(f'{b}.1')) == hand.joined()(hand.pin('R9.1'))
    for sheet in (top, hand):
        assert not [m for sev, m in sheet.drawing_problems() if sev == 'error']


def test_a_wire_goes_round_what_is_in_its_way(tmp_path, stock):
    s = Schematic.new(str(tmp_path / 'a.kicad_sch')).root
    for ref, x in (('R1', 50.8), ('R2', 63.5), ('R3', 76.2)):
        s.place('Device:R', (x, 50.8), ref=ref)
    s.wire((40.64, 45.72), (88.9, 45.72))                 # above the pins, across the way up
    a, b = s.pin('R1.1'), s.pin('R3.1')
    path = s.route(a, b)
    assert path[0] == a and path[-1] == b and len(path) == 4        # not through R2.1
    assert s.is_clear(path, (a, b)) and not s.is_clear((a, b), (a, b))
    assert not s.is_clear(((50.8, 40.64), (50.8, 45.72)), ((50.8, 40.64),))   # ends on a wire
    assert s.is_clear(((50.8, 40.64), (50.8, 46.99)), ((50.8, 40.64), (50.8, 46.99)))  # crosses
    s.wire(*path)
    with pytest.raises(ValueError, match='would touch'):
        context_of(s, tmp_path).sch.add_symbol('Device:R', at=(63.5, 58.42))    # on R2.2


def context_of(sheet, root):
    sheet.sch.save(junctions=False)
    (root / 'a.kicad_pro').write_text('{}')
    from kicad_harness import project
    return C.EditContext(root, project.load_project(root / 'a.kicad_pro'),
                         {'a.kicad_sch': (root / 'a.kicad_sch').read_text()})


def test_only_the_changed_sheet_is_written_and_only_where_it_changed(kit, ctx):
    before = files(kit)
    ctx.sch.add_symbol('parts:CAP', beside='U1', **CAP)
    texts, made = {f: before[f].decode() for f in ctx.sheets}, ctx.changes()
    assert session.candidate(kit, texts, made) == ['demo.kicad_sch']
    after = files(kit)
    assert {f for f in after if after[f] != before.get(f)} == {'demo.kicad_sch'}
    rest = after['demo.kicad_sch'].decode()
    for c in made:
        depth = 2 if c.uuid.startswith('def') else 1
        rest = rest.replace('\n' + '\t' * depth + laid_out(parse(c.new), depth), '')
    assert rest == texts['demo.kicad_sch']                # every byte that was there still is
    # the sheet that somebody laid out by hand keeps his layout where he left it alone
    ctx = context(kit)
    ctx.sch.set_fields('R9', {'Value': '5k1'})
    assert session.candidate(kit, texts, ctx.changes()) == ['by_hand.kicad_sch']
    assert files(kit)['by_hand.kicad_sch'].decode() == texts['by_hand.kicad_sch'].replace(
        '"4k7"', '"5k1"')


def test_saves_within_an_edit_lose_nothing(kit, ctx):
    path = str(kit / 'demo.kicad_sch')
    one, two = Schematic.open(path), Schematic.open(path)
    one.root.text('first', (20.32, 20.32))
    one.files['sub/ch.kicad_sch'].text('nested', (20.32, 20.32))
    assert len(one.save()) == 2
    two.root.text('second', (20.32, 40.64))
    two.files['by_hand.kicad_sch'].text('second', (20.32, 40.64))
    kept = files(kit)
    with pytest.raises(ValueError, match='demo.kicad_sch was saved by something else'):
        two.save()
    assert files(kit) == kept                             # not the other sheet either
    one.root.text('again', (20.32, 60.96))
    assert one.save() == [path]                           # its own saves are no surprise
    assert ids(ctx.changes()) and not ctx.sch.made        # a program may save the sheets itself
    ctx.sch.set_fields('R1', {'Value': '11k'})
    with pytest.raises(C.Unsupported, match='do one'):    # but not beside ctx: neither is taken
        ctx.changes()


def test_drawing_on_the_sheet_that_the_edit_has(kit, ctx):
    before = files(kit)
    for name, file in (('/', 'demo.kicad_sch'), ('/Ch2/', 'sub/ch.kicad_sch')):
        assert ctx.sch.sheet(name).file == file
    ctx.sch.sheet().text('note', (20.32, 20.32))
    ctx.sch.set_fields('R1', {'Value': '11k'})
    assert ctx.sch.sheet().sch.save() == [] and files(kit) == before
    assert [(c.op, c.type) for c in ctx.changes()] == [('update', 'symbol'), ('add', 'text')]
    with pytest.raises(KeyError, match='no sheet /Ch3/'):
        ctx.sch.sheet('/Ch3/')
    with pytest.raises(C.Unsupported, match='renumber'):
        ctx.sch.set_fields('R1', {'Reference': 'R2'})


PROGRAM = '''
def edit(ctx):
    c = ctx.sch.add_symbol('parts:CAP', beside='U1', value='100n', footprint='parts:C_A',
                           fields={'Rating': '16 V X7R'})
    ctx.sch.connect(f'{c.ref}.1', 'U1.3')
    ctx.sch.connect(f'{c.ref}.2', net='GND')
    ctx.sch.add_symbol('parts:CAP', beside='R201', value='1n', footprint='parts:C_B',
                       fields={'Rating': '16 V X7R'}, scope='all')           # C2 and C3
    ctx.sch.connect('R201.2', 'C3.1', scope='all')
    ctx.sch.connect('C3.2', net='GND', scope='all')
    ctx.set('R1', 'Value', '11k')
'''


@pytest.mark.kicad
@pytest.mark.parametrize('saved_by', ['kicad-harness', 'KiCad'])
def test_the_reviewed_addition_in_kicad(kit, tmp_path, capsys, monkeypatch, saved_by):
    """Previewed, reviewed, made from the change set alone, and judged by KiCad: connections,
    ERC, identities, and the sheet that nobody asked about."""
    from test_edit_kicad import kh_edit

    from kicad_harness import schematic, tools
    from kicad_harness.pcb import ipc
    if saved_by == 'KiCad':
        for f in ('demo.kicad_sch', 'sub/ch.kicad_sch'):
            (kit / f).write_text(ipc.native_text(kit / f, tools.kicad_command()))
    sch = str(kit / 'demo.kicad_sch')
    was, sheets = schematic.symbol_instances(sch), schematic.sheet_instances(sch)
    erc, nets = schematic.erc(sch), schematic.export(sch)[0]
    before = files(kit)                                   # with what kicad-cli left here just now
    seen = kh_edit(capsys, monkeypatch, kit, PROGRAM, '--dry-run')
    assert seen['status'] == 'preview', seen['blockers']
    assert files(kit) == before
    review = tmp_path / 'edit.json'
    review.write_text(json.dumps(seen))
    done = kh_edit(capsys, monkeypatch, kit, None, '--changes', review)
    assert done['status'] == 'applied' and done['changes'] == seen['changes'], done['blockers']
    after = files(kit)
    assert {f for f in after if after[f] != before.get(f)} == {'demo.kicad_sch',
                                                               'sub/ch.kicad_sch'}
    twice, = [c for c in done['changes'] if c['type'] == 'symbol' and c['name'] == 'C2']
    assert {i['sheet']: i['ref'] for i in twice['instances']} == {'/Ch1/': 'C2', '/Ch2/': 'C3'}

    now = {r['path']: r['ref'] for r in schematic.symbol_instances(sch)}
    assert {r['path']: r['ref'] for r in was}.items() <= now.items()
    assert sorted(set(now.values()) - {r['ref'] for r in was})[-3:] == ['C1', 'C2', 'C3']
    assert schematic.sheet_instances(sch) == sheets
    new, parts = schematic.export(sch)
    added = schematic.netdiff({n: {f'{r}.{p}' for r, p, _ in x} for n, x in nets.items()},
                              {n: {f'{r}.{p}' for r, p, _ in x} for n, x in new.items()})
    assert {c['net']: c['added'] for c in added['changed']} == {
        '/VIN': ['C1.1'], 'GND': ['C1.2', 'C2.2', 'C3.2'], '/K': ['C2.1'], '/L': ['C3.1']}
    assert not added['added'] and not added['removed'] and not any(
        c['removed'] for c in added['changed'])
    assert parts['R1']['value'] == '11k' and parts['C3']['footprint'] == 'parts:C_B'
    found = schematic.erc(sch)
    assert not found.get('error') and len(found['warning']) <= len(erc['warning'])
