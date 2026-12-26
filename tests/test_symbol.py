import json

import pytest
from conftest import context, files, two_pins

from kicad_harness import changes as C, project
from kicad_harness.cli import main
from kicad_harness.sexpr import find, find_all, parse
from kicad_harness.sheet import Schematic
from kicad_harness.symbol import Pin, Unit, ic, pads_of_pin, pin_changes, pin_names, save


def buck():
    return ic('BUCK', value='BUCK1', footprint='lib:QFN', description='a buck',
              top=[None, Pin('1', 'EN', 'input'), Pin('8', 'VIN', 'power_in')],
              left=[Pin('2', 'RT'), None, Pin('3', 'FB', 'input')],
              right=[Pin('7', 'BST'), Pin('6', 'SW'), Pin('5', 'LO', 'output')],
              bottom=[Pin('4', 'GND', 'power_in'), Pin('9', 'EP')])


def test_ic_pins_on_grid():
    sym = buck()
    pins = {find(p, 'number')[1]: find(p, 'at')[1:] for p in
            find_all(next(s for s in find_all(sym, 'symbol') if s[1] == 'BUCK_1_1'), 'pin')}
    assert len(pins) == 9
    for x, y, _ in pins.values():
        assert abs(x / 2.54 - round(x / 2.54)) < 1e-6 and abs(y / 2.54 - round(y / 2.54)) < 1e-6
    assert pins['2'][2] == 0 and pins['7'][2] == 180 and pins['1'][2] == 270
    assert pins['2'][1] > pins['3'][1]                    # left side reads top to bottom
    assert pins['1'][0] < pins['8'][0]                    # top side reads left to right
    assert pins['2'][1] - pins['3'][1] == pytest.approx(2 * 2.54)    # the gap is kept


def test_ic_rejects_bad_pins():
    with pytest.raises(ValueError, match='not a number'):
        Pin('EP', 'EP')
    with pytest.raises(ValueError, match='used twice'):
        ic('X', left=[Pin('1', 'A')], right=[Pin('1', 'B')])
    with pytest.raises(ValueError, match='type'):
        Pin('1', 'A', 'analog')


def test_save_and_place(tmp_path, stock):
    (tmp_path / 'b.kicad_pro').write_text('{}')
    project.init(tmp_path, 'b')
    lib = tmp_path / 'library' / 'b.kicad_sym'
    save(str(lib), buck())
    save(str(lib), buck())                                 # replaced, not added twice
    assert [s[1] for s in find_all(parse(lib.read_text()), 'symbol')] == ['BUCK']
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    u = s.root.place('b:BUCK', (50.8, 50.8), ref='U1')
    assert u.side('VIN') == 'top' and u.side('RT') == 'left' and u.side('SW') == 'right'
    x, y = u.pin('EN')
    assert abs(x / 1.27 - round(x / 1.27)) < 1e-6 and abs(y / 1.27 - round(y / 1.27)) < 1e-6


def test_ic_rejects_names_on_each_other():
    from kicad_harness.symbol import Pin, ic
    left = [Pin('1', 'INHA', 'input'), Pin('2', 'INLA', 'input'), Pin('3', 'INHB', 'input')]
    with pytest.raises(ValueError, match='1 INHA / 4 GVDD'):
        ic('X', left=left, top=[Pin('4', 'GVDD', 'power_in')], width=15.24)
    ic('X', left=left, top=[None, None, Pin('4', 'GVDD', 'power_in')], width=15.24)


def test_ic_auto_size_survives_float_modulo():
    """A body sized by ic() itself is accepted: 20.32 % 5.08 is 5.0799..., not 0."""
    sym = ic('BUCK2', left=[Pin('6', 'VIN', 'power_in'), Pin('7', 'EN', 'input'), None,
                            Pin('8', 'MODE/S-CONF', 'input')],
             right=[Pin('4', 'SW', 'power_out'), Pin('3', 'VOS', 'input'),
                    Pin('1', 'FB/VSET', 'input'), Pin('2', 'PG', 'open_collector')],
             bottom=[None, Pin('5', 'GND', 'power_in')])
    assert sym[1] == 'BUCK2'
    with pytest.raises(ValueError, match='multiples'):
        ic('BAD', left=[Pin('1', 'A')], width=7.0)


def test_redraw_takes_the_symbol_as_the_library_has_it_now(tmp_path, stock):
    """clear() drops the file's copy of a library symbol: a symbol changed since is drawn
    with its new pins, not the copy made at the first place()."""
    (tmp_path / 'b.kicad_pro').write_text('{}')
    project.init(tmp_path, 'b')
    lib, path = str(tmp_path / 'library' / 'b.kicad_sym'), str(tmp_path / 'b.kicad_sch')
    save(lib, ic('X', left=[Pin('1', 'A')], right=[Pin('2', 'B')]))
    s = Schematic.new(path)
    s.root.place('b:X', (50.8, 50.8), ref='U1')
    s.save()
    save(lib, ic('X', left=[Pin('1', 'A'), Pin('3', 'C')], right=[Pin('2', 'B')]))
    s = Schematic.open(path)
    s.root.clear()
    u = s.root.place('b:X', (50.8, 50.8), ref='U1')
    assert u.has('C')


def test_bga_ball_numbers():
    """A BGA's pins take its ball names; anything else that is not a number is refused."""
    assert Pin('A1', 'IO').number == 'A1' and Pin('AA12', 'IO').number == 'AA12'
    for bad in ('EP', 'A', '1A', 'a1', 'ABC1'):
        with pytest.raises(ValueError, match='not a number'):
            Pin(bad, 'X')
    with pytest.raises(ValueError, match='used twice: A2, A10, B1'):
        ic('X', left=[Pin('B1', 'A'), Pin('A10', 'B'), Pin('A2', 'C')],
           right=[Pin('B1', 'D'), Pin('A10', 'E'), Pin('A2', 'F')])


def test_pins_are_as_long_as_their_numbers():
    """A ball name such as V17 stays on its pin instead of running over the body's edge."""
    def drawn(sym):
        return [(find(p, 'number')[1], find(p, 'length')[1], find(p, 'at')[1:])
                for u in find_all(sym, 'symbol') for p in find_all(u, 'pin')]
    assert {length for _, length, _ in drawn(buck())} == {2.54}          # short numbers: as before
    for number in ('V17', 'AA12', '100'):
        sym = ic('X', units=[Unit(left=[Pin(number, 'A')]), Unit(right=[Pin('2', 'B')])])
        pins = drawn(sym)
        assert {length for _, length, _ in pins} == {5.08}               # alike in every unit
        for unit, (_, length, (x, y, _)) in zip(find_all(sym, 'symbol'), pins):
            assert abs(x) - length == pytest.approx(abs(find(find(unit, 'rectangle'), 'start')[1]))
            assert abs(x / 2.54 - round(x / 2.54)) < 1e-6
    hidden = ic('X', left=[Pin('9', 'VM', 'power_in', stack=('100',))])
    assert {length for _, length, _ in drawn(hidden)} == {2.54}      # a stacked number is hidden


def fpga():
    from kicad_harness.symbol import Unit
    return ic('FPGA', footprint='lib:BGA', units=[
        Unit('Bank 14', left=[Pin('A1', 'IO_L1P_14', 'bidirectional'),
                              Pin('A2', 'IO_L1N_14', 'bidirectional')]),
        Unit('Power', left=[Pin('B1', 'VCCINT', 'power_in')],
             right=[Pin('B2', 'GND', 'power_in')],
             bottom=[None, Pin('C1', 'VCCO_14', 'power_in')])])


def test_ic_units():
    from kicad_harness.symbol import Unit
    sym = fpga()
    subs = {s[1]: s for s in find_all(sym, 'symbol')}
    assert list(subs) == ['FPGA_1_1', 'FPGA_2_1']          # no common unit 0
    assert find(subs['FPGA_1_1'], 'unit_name')[1] == 'Bank 14'
    assert find(subs['FPGA_2_1'], 'unit_name')[1] == 'Power'
    assert all(find(s, 'rectangle') for s in subs.values())   # a body per unit
    nums = lambda s: [find(p, 'number')[1] for p in find_all(s, 'pin')]
    assert nums(subs['FPGA_1_1']) == ['A1', 'A2']
    assert nums(subs['FPGA_2_1']) == ['B1', 'B2', 'C1']
    with pytest.raises(ValueError, match='used twice: A1'):
        ic('X', units=[Unit(left=[Pin('A1', 'A')]), Unit(left=[Pin('A1', 'B')])])
    with pytest.raises(ValueError, match='in the units'):
        ic('X', left=[Pin('1', 'A')], units=[Unit(left=[Pin('2', 'B')])])
    with pytest.raises(ValueError, match='unit 2 \\(Wide\\).*do not fit'):
        ic('X', units=[Unit(left=[Pin('1', 'A')]),
                       Unit('Wide', left=[Pin('2', 'B'), Pin('3', 'C'), Pin('4', 'D')],
                            height=5.08)])
    with pytest.raises(ValueError, match='empty'):
        ic('X', units=[])


def test_place_units(tmp_path, stock):
    """Each unit is placed by its number and gives back its own pins."""
    (tmp_path / 'b.kicad_pro').write_text('{}')
    project.init(tmp_path, 'b')
    save(str(tmp_path / 'library' / 'b.kicad_sym'), fpga())
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    a = s.root.place('b:FPGA', (50.8, 50.8), ref='U1', unit=1)
    b = s.root.place('b:FPGA', (101.6, 50.8), ref='U1', unit=2)
    assert sorted(a.pins) == ['A1', 'A2'] and sorted(b.pins) == ['B1', 'B2', 'C1']
    assert b.side('VCCINT') == 'left' and b.side('GND') == 'right'
    assert b.side('VCCO_14') == 'bottom'
    assert s.root.pin('U1.B2') == b.pins['B2']
    s.save()
    again = Schematic.open(str(tmp_path / 'b.kicad_sch'))
    assert sorted(p.unit for p in again.root.symbols('U1')) == [1, 2]


def test_ic_stacked_pins(tmp_path):
    sym = ic('DRV', footprint='lib:QFN',
             top=[None, Pin('9', 'VM', 'power_in', stack=('10', '11'))],
             left=[Pin('1', 'IN', 'input')],
             right=[Pin('13', 'OUT', 'output', stack='14')])
    unit = next(s for s in find_all(sym, 'symbol') if s[1] == 'DRV_1_1')
    pins = {find(p, 'number')[1]: (find(p, 'at')[1:], find(p, 'hide') is not None)
            for p in find_all(unit, 'pin')}
    assert set(pins) == {'1', '9', '10', '11', '13', '14'}
    assert pins['9'][0] == pins['10'][0] == pins['11'][0] and pins['13'][0] == pins['14'][0]
    assert not pins['9'][1] and pins['10'][1] and pins['11'][1] and pins['14'][1]
    kinds = {find(p, 'number')[1]: str(p[1]) for p in find_all(unit, 'pin')}
    assert kinds['9'] == 'power_in' and kinds['10'] == kinds['11'] == 'passive'
    assert kinds['13'] == 'output' and kinds['14'] == 'passive'
    nc = ic('NCS', left=[Pin('1', 'IN', 'input')],
            bottom=[None, Pin('5', 'NC', 'no_connect', stack=('6', '7'))])
    nc_unit = next(s for s in find_all(nc, 'symbol') if s[1] == 'NCS_1_1')
    nc_kinds = {find(p, 'number')[1]: str(p[1]) for p in find_all(nc_unit, 'pin')}
    assert nc_kinds['5'] == nc_kinds['6'] == nc_kinds['7'] == 'no_connect'   # not one net
    with pytest.raises(ValueError, match='used twice'):
        ic('DUP', left=[Pin('1', 'A', stack='2'), Pin('2', 'B')])
    with pytest.raises(ValueError, match='not a number'):
        Pin('1', 'A', stack=('X-1',))
    lib = tmp_path / 'lib.kicad_sym'
    save(str(lib), sym)
    assert len(find_all(next(s for s in find_all(parse(lib.read_text()), 'symbol')
                             if s[1] == 'DRV'), 'symbol')) == 2


def test_save_names_the_library_in_the_project(tmp_path):
    lib = tmp_path / 'library' / 'ics' / 'mine.kicad_sym'
    save(str(lib), buck())
    assert not (tmp_path / 'sym-lib-table').exists()
    save(str(lib), buck(), project_dir=str(tmp_path))
    s = Schematic.new(str(tmp_path / 'b.kicad_sch'))
    s.root.place('mine:BUCK', (101.6, 76.2), ref='U1')
    s.save()
    assert '"mine:BUCK"' in (tmp_path / 'b.kicad_sch').read_text()


# ------------------------------------------------------------------ replacing a symbol
def test_what_a_replaced_symbol_does_to_its_pins():
    old = parse(two_pins('X', 'D', ('K', 'A')))
    same = lambda *a, **kw: pin_changes(old, parse(two_pins('X', 'D', *a, **kw)))
    assert same(('K', 'A')) == [] and same(('CATHODE', 'A')) == []       # another word for it
    assert same(('A', 'K')) == ['pin 1 (K) is A now', 'pin 2 (A) is K now']
    assert same(('K', 'A'), y=5.08) == ['pin 1 (K) moves from (0, 3.81) to (0, 5.08)',
                                        'pin 2 (A) moves from (0, -3.81) to (0, -5.08)']
    assert same(('K', 'A'), numbers='13') == ['pin 2 (A) is gone']
    assert pin_names(parse(two_pins('X', 'D'))) == {'1': '', '2': ''}    # '~' is no name
    dual = ic('D', units=[Unit(left=[Pin('1', 'A')]), Unit(left=[Pin('2', 'B')])])
    less = ic('D', units=[Unit(left=[Pin('1', 'A')]), Unit(left=[Pin('3', 'B')])])
    assert pin_changes(dual, less, unit=1) == []          # the other unit's
    assert pin_changes(dual, less, unit=2) == ['pin 2 (B) is gone']


def test_stacked_pins_stand_for_their_pads():
    assert [pads_of_pin(n) for n in ('7', 'A12', '[1,3-5]', '[A1-A3]', '[A1-B2]')] == [
        ['7'], ['A12'], ['1', '3', '4', '5'], ['A1', 'A2', 'A3'], ['A1-B2']]


def test_a_symbol_is_replaced_with_the_copies_of_it(kit, ctx):
    """Named pins on a part that is on three sheets, one of them used twice."""
    new = two_pins('RES', 'R', ('A', 'B'))
    where = [str(i) for i in ctx.library.impact('parts:RES')]
    assert where == ['R1 /', 'R101 /Ch1/', 'R201 /Ch2/', 'R9 /Hand/']
    with pytest.raises(C.Shared, match='4 places: R1 /, R101 /Ch1/, R201 /Ch2/, R9 /Hand/'):
        ctx.library.update('parts:RES', new)
    with pytest.raises(C.Shared):
        ctx.library.update('parts:RES', new, scope=['R1'])
    assert ctx.changes() == [] and ctx.library.files == []
    done = ctx.library.update('parts:RES', new, scope=['R1', 'R101', 'R201', 'R9'])
    assert [str(i) for i in done.affected] == where
    made = ctx.changes()
    assert {(c.document, c.uuid) for c in made} == set(done.changed) == {
        ('library/parts.kicad_sym', 'definition:RES'), *(
            (f, 'definition:parts:RES') for f in ('demo.kicad_sch', 'sub/ch.kicad_sch',
                                                  'by_hand.kicad_sch'))}
    assert {c.type for c in made} == {'library_symbol'}
    assert ctx.library.update('parts:RES', new, scope='all').changed == []       # it is that
    # what is placed now has it too, also on a sheet that had none
    c = ctx.sch.add_symbol('parts:RES', beside='U1', footprint='parts:C_A')
    assert ctx.sch.sheet().symbol(c.ref).names == {'A': ['1'], 'B': ['2']}


@pytest.mark.parametrize('new, problem', [
    (two_pins('RES', 'R', y=5.08), 'R1: pin 1 moves from'),
    (two_pins('RES', 'R', numbers='13'), 'R1: pin 2 is gone; R1: parts:C_A has no pad 3')])
def test_a_symbol_that_would_lose_its_wires_or_pads(kit, ctx, new, problem):
    with pytest.raises(C.Unsupported) as e:
        ctx.library.update('parts:RES', new, scope='all')
    assert problem in str(e.value) and 'R9: ' in str(e.value)       # every part it is wrong for
    assert ctx.changes() == [] and ctx.library.files == []


def test_a_copy_that_is_not_the_librarys(kit):
    """by_hand.kicad_sch draws R9 from something else than the library has: replacing the entry
    would change more there than anyone looked at."""
    path = kit / 'by_hand.kicad_sch'
    text = path.read_text()
    at = text.index('"RES_1_1"')
    path.write_text(text[:at] + text[at:].replace('(name "~"', '(name "OLD"', 1))
    ctx = context(kit)
    with pytest.raises(C.Unsupported, match="R9: by_hand.kicad_sch draws it from a copy that is "
                                            "not the library's"):
        ctx.library.update('parts:RES', two_pins('RES', 'R', ('A', 'B')), scope='all')
    with pytest.raises(C.Unsupported, match='has other pins than the library'):
        ctx.sch.add_symbol('parts:RES', beside='R9')
    lib = find(ctx.tree('by_hand.kicad_sch'), 'lib_symbols')
    find(lib, 'symbol').append(parse('(note "changed directly")'))
    with pytest.raises(C.Unsupported, match='with ctx.library.update'):
        ctx.changes()


def test_a_symbol_that_others_extend(kit):
    lib = kit / 'library' / 'parts.kicad_sym'
    save(str(lib), parse('(symbol "RES_1K" (extends "RES") (property "Reference" "R")'
                         ' (property "Value" "1k"))'))
    s = Schematic.open(str(kit / 'demo.kicad_sch'))
    s.root.place('parts:RES_1K', (152.4, 121.92), ref='R50', footprint='parts:C_A')
    s.save()
    ctx = context(kit)
    assert 'R50 /' in map(str, ctx.library.impact('parts:RES'))
    done = ctx.library.update('parts:RES', two_pins('RES', 'R', ('A', 'B')), scope='all')
    assert ('demo.kicad_sch', 'definition:parts:RES_1K') in done.changed
    assert ctx.sch.sheet().symbol('R50').names == {'A': ['1'], 'B': ['2']}
    alone = ctx.library.update('parts:RES_1K', '(symbol "RES_1K" (extends "RES") (property '
                               '"Reference" "R") (property "Value" "1k0"))')      # R50's alone
    assert [i.ref for i in alone.affected] == ['R50'] and len(alone.changed) == 2


def test_a_new_symbol_and_one_with_more_pins(kit, ctx):
    assert ctx.library.update('parts:LED', two_pins('LED', 'D', ('K', 'A'))).affected == []
    assert ctx.sch.add_symbol('parts:LED', beside='R1', footprint='parts:C_A').ref == 'D1'
    reg = ic('REG', left=[Pin('3', 'VI', 'power_in')], right=[Pin('2', 'VO', 'power_out')],
             bottom=[None, Pin('1', 'GND', 'power_in')], top=[None, Pin('4', 'EN')],
             width=10.16, height=10.16)                    # the size it had: no pin moves
    with pytest.raises(C.Unsupported, match='U1: parts:SOT has no pad 4'):
        ctx.library.update('parts:REG', reg)
    ctx.sch.set_fields('U1', {'Footprint': ''})
    ctx.library.update('parts:REG', reg)                   # one part: no scope to ask for
    ctx.sch.replace_footprint('U1', 'parts:SO8')
    u1 = ctx.symbols('U1')[0].node
    assert [p[1] for p in find_all(u1, 'pin')] == ['3', '2', '1', '4']


UPDATE = f'''
def edit(ctx):
    ctx.library.update('parts:RES', {two_pins('RES', 'R', ('A', 'B'))!r}, scope='all')
    ctx.set('R201', 'Value', '2k2', scope='all')
'''


@pytest.mark.kicad
def test_a_replaced_symbol_in_kicad(kit, tmp_path, capsys, monkeypatch):
    """The library and every copy in one step: KiCad finds no mismatch, and no net moved."""
    from test_edit_kicad import kh_edit

    from kicad_harness import schematic
    sch = str(kit / 'demo.kicad_sch')
    pins = lambda: {(r, p, net) for net, x in schematic.export(sch)[0].items() for r, p, _ in x}
    nets, was, before = pins(), schematic.symbol_instances(sch), files(kit)
    seen = kh_edit(capsys, monkeypatch, kit, UPDATE, '--dry-run')
    assert seen['status'] == 'preview' and files(kit) == before, seen['blockers']
    entry, = [c for c in seen['changes'] if c['document'].endswith('.kicad_sym')]
    assert [i['ref'] for i in entry['instances']] == ['R1', 'R101', 'R201', 'R9']
    review = tmp_path / 'edit.json'
    entry['instances'].pop()                               # what was reviewed says too little
    review.write_text(json.dumps(seen))
    assert main(['edit', str(kit), '--changes', str(review), '--json']) == 2
    assert 'does not describe' in capsys.readouterr().out and files(kit) == before
    done = kh_edit(capsys, monkeypatch, kit, UPDATE)
    assert done['status'] == 'applied', done['blockers']
    after = files(kit)
    assert {f for f in after if after[f] != before[f]} == {
        'library/parts.kicad_sym', 'demo.kicad_sch', 'sub/ch.kicad_sch', 'by_hand.kicad_sch'}
    assert b'"by hand"' in after['by_hand.kicad_sch'] and b'0.501960784' in after[
        'by_hand.kicad_sch']
    assert pins() == nets and [(r['path'], r['ref']) for r in schematic.symbol_instances(
        sch)] == [(r['path'], r['ref']) for r in was]
    assert not any('lib_symbol' in x for x in sum(schematic.erc(sch).values(), []))
    parts = schematic.export(sch)[1]
    assert parts['R101']['value'] == parts['R201']['value'] == '2k2'
