"""Change sets without KiCad: what they find, what they refuse, and that applying one leaves
every other byte."""
import pytest

from kicad_harness import changes as C
from kicad_harness.sexpr import S, exact, find, laid_out, parse, parse_nodes

BOARD = '''(kicad_pcb
\t(version 20261031)  (generator "pcbnew")
\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal))
\t(footprint "lib:R" (layer "F.Cu") (uuid "f1")
\t\t(at 10.123456 20 90)
\t\t(property "Reference" "R1" (at 0 -1 0) (uuid "f1r"))
\t\t(property "Value" "10k \\"x\\""
\t\t\t(at 0 1 0) (uuid "f1v"))
\t\t(pad "1" smd rect (at -1 0) (net "/A") (uuid "p1"))
\t\t(pad "2" smd rect (at 1 0) (net "GND") (uuid "p2")))
\t(segment (start 1 2) (end 3 4) (width 0.20) (layer "F.Cu") (net "/A") (uuid "s1"))
\t(segment (start 3 4) (end 5 4) (width 0.20) (layer "F.Cu") (net "/B") (uuid "s2"))
\t(gr_text "rev A" (at 5 5) (layer "F.SilkS") (uuid "t1"))
)
'''
SHEET = '''(kicad_sch (version 1) (uuid "root") (lib_symbols)
 (symbol (lib_id "Device:R") (at 1 2 0) (uuid "y1")
  (property "Reference" "R1") (property "Value" "10k"))
 (label "OUT" (at 3 3 0) (uuid "l1"))
 (sheet (at 9 9) (uuid "h1") (property "Sheetname" "io") (property "Sheetfile" "io.kicad_sch"))
)'''


def diff(text, edit, document='a.kicad_pcb'):
    tree = parse(text)
    edit(tree)
    return C.compare(parse(text), tree, document)


def item(tree, uuid):
    return C.split(tree)[1][uuid]


def test_nodes_know_their_text():
    for text in (BOARD, SHEET, '(a "" (b) -1.50 "q\\"(" x)'):
        root = parse_nodes(text)
        assert root == parse(text)

        def look(node):
            assert parse(text[node.start:node.end]) == node
            for x, (start, end) in zip(node, node.spans, strict=True):
                assert parse(f'({text[start:end]})') == [x]
                if isinstance(x, list):
                    look(x)
        look(root)
    for bad in ('', '(a', '(a))', '(a) (b)', '(a) x', 'x', '(a "b)'):
        with pytest.raises(ValueError):
            parse_nodes(bad)
    assert exact(parse('(at 10.123456 0.0000001 -3 "a\\"b" yes)')) == \
        '(at 10.123456 0.0000001 -3 "a\\"b" yes)'


def test_an_update_changes_its_own_bytes_alone():
    def edit(t):
        C.Item('', item(t, 'f1')).set('Value', '11k')
        find(item(t, 's1'), 'width')[1] = 0.3
        item(t, 't1')[1] = 'rev B'
    found = diff(BOARD, edit)
    assert [(c.op, c.type, c.uuid, c.name, c.nets) for c in found] == [
        ('update', 'footprint', 'f1', 'R1', []), ('update', 'segment', 's1', '/A', ['/A']),
        ('update', 'gr_text', 't1', 'rev A', [])]
    assert [e.path for c in found for e in c.edits] == ['property "Value"', 'width', C.ATOMS]
    assert C.apply(BOARD, found) == BOARD.replace('"10k \\"x\\""', '"11k"').replace(
        '(width 0.20)', '(width 0.3)', 1).replace('"rev A"', '"rev B"')
    crlf = BOARD.replace('\n', '\r\n')
    assert C.apply(crlf, found).count('\r\n') == crlf.count('\r\n')
    assert C.ChangeSet(mode='headless', documents=[], changes=found).nets == ['/A']


def test_add_and_remove():
    new = parse('(via (at 5 4) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "/B")'
                ' (uuid "v1"))')

    def edit(t):
        t.remove(item(t, 's2'))
        t.append(new)
    found = diff(BOARD, edit)
    assert [(c.op, c.uuid, c.nets) for c in found] == [('remove', 's2', ['/B']),
                                                       ('add', 'v1', ['/B'])]
    text = C.apply(BOARD, found)
    assert C.split(parse(text))[1].keys() == {'f1', 's1', 't1', 'v1'}
    assert text.replace('\n\t' + laid_out(new, 1), '') == BOARD.replace(
        BOARD[BOARD.index('\n\t(segment (start 3 4)'):BOARD.index('\n\t(gr_text')], '')
    with pytest.raises(C.Stale, match='not there any more'):
        C.apply(text, found[:1])
    with pytest.raises(C.Stale, match='there already'):
        C.apply(text, found[1:])


def test_an_edit_writes_as_kicad_lays_it_out():
    """Children on lines of their own, points side by side up to KiCad's width, every digit."""
    ring = [S('xy', 100 + i * 1.234567, 50.000001) for i in range(9)]
    zone = S('zone', S('net', '/B'), S('uuid', 'z1'), S('polygon', S('pts', *ring)))
    found = diff(BOARD, lambda t: t.append(zone))
    text = C.apply(BOARD, found)
    lines = text[text.index('\n\t(zone'):].split('\n')
    assert lines[1:3] == ['\t(zone', '\t\t(net "/B")'] and '\t\t(polygon' in lines
    points = [x for x in lines if '(xy' in x]
    assert 1 < len(points) < len(ring) and max(map(len, points)) < 130
    assert all(x.startswith('\t\t\t\t(xy') for x in points)
    assert '(xy 101.234567 50.000001)' in text and C.split(parse(text))[1]['z1'] == zone
    again = C.apply(text, diff(text, lambda t: find(item(t, 'z1'), 'polygon').append(ring[0])))
    assert '\n\t\t(polygon\n\t\t\t(pts\n' in again
    crlf = C.apply(BOARD.replace('\n', '\r\n'), found)
    assert crlf == text.replace('\n', '\r\n')


def test_a_moved_footprint_has_all_its_nets_and_a_pad_its_own():
    move = diff(BOARD, lambda t: C.Item('', item(t, 'f1')).move(11, 20))
    assert move[0].nets == ['/A', 'GND'] and C.moves_copper(move[0])
    assert '(at 11 20 90)' in C.apply(BOARD, move)

    def pad(t):
        find(find(item(t, 'f1'), 'pad'), 'net')[1] = '/C'
    assert diff(BOARD, pad)[0].nets == ['/A', '/C']
    new = BOARD.replace('(at 10.123456 20 90)', '(transform (translate 10.5 20) (rotate 90) '
                        '(scale 1 1))')
    move = diff(new, lambda t: C.Item('', item(t, 'f1')).move(11, 20))
    assert '(translate 11 20) (rotate 90)' in C.apply(new, move)
    old = BOARD.replace('(layers (0', '(net 1 "/A") (net 2 "GND") (layers (0').replace(
        '(net "/A")', '(net 1)').replace('(net "GND")', '(net 2 "GND")')
    assert C.item_nets(parse(old)) == dict(p1='/A', p2='GND', s1='/A', s2='/B')


@pytest.mark.parametrize('text, old, new, message', [
    (BOARD, '20261031', '20261101', 'version changed'),
    (BOARD, '(0 "F.Cu" signal)', '(0 "F.Cu" power)', 'layers changed'),
    (BOARD, '(uuid "s2")', '(uuid "s1")', 'two items have the UUID s1'),
    (BOARD, '(gr_text "rev A"', '(gr_line "rev A"', 'was a gr_text'),
    (SHEET, '(lib_symbols)', '(lib_symbols (note "x"))', 'lib_symbols changed'),
    (SHEET, '"io.kicad_sch"', '"other.kicad_sch"', 'its file is changed in KiCad'),
    (SHEET, '(uuid "h1")', '(uuid "h2")', 'a sheet is added')])
def test_what_an_edit_can_not_change(text, old, new, message):
    assert text.count(old) == 1
    with pytest.raises(C.Unsupported, match=message):
        C.compare(parse(text), parse(text.replace(old, new)), 'a')


LIBRARY = '''(kicad_symbol_lib (version 20241209)
\t(symbol "C"   (property "Value" "C") (symbol "C_1_1" (pin passive line (number "1"))))
\t(symbol "R" (property "Value" "R"))
)
'''
FOOTPRINT = '''(footprint "F" (version 20241229)
\t(pad "1" smd rect (at -1.0 0) (uuid "p1"))
\t(pad "2" smd rect (at 1.0 0)))
'''


@pytest.mark.parametrize('document, text, old, new, key', [
    ('l.kicad_sym', LIBRARY, '"Value" "C"', '"Value" "CAP"', 'library_symbol C'),
    ('f.kicad_mod', FOOTPRINT, '(at 1.0 0)', '(at 1.5 0)', 'library_footprint F'),
    ('f.kicad_mod', f'(kicad_footprint_lib (version 1)\n {FOOTPRINT})\n', '(at 1.0 0)',
     '(at 1.5 0)', 'library_footprint F'),
    ('a.kicad_sch', SHEET.replace('(lib_symbols)', '(lib_symbols (symbol "p:C" (x "C")))'),
     '(x "C")', '(x "D")', 'library_symbol p:C')])
def test_a_library_entry_is_an_item_by_its_name(document, text, old, new, key):
    """One kind of change for a library file and for a sheet's copy; the other bytes stay."""
    wanted = text.replace(old, new)
    found, = C.compare(parse(text), parse(wanted), document)
    assert f'{found.type} {found.name}' == key and found.uuid == C.DEFINITION + found.name
    assert C.apply(text, [found]) == wanted
    assert not C.moves_copper(found) and C.connects(found) == (found.type == 'library_symbol')


def test_library_entries_come_and_go():
    more = LIBRARY.replace('\t(symbol "R"', '\t(symbol "D" (x 1))\n\t(symbol "R"')
    found, = C.compare(parse(LIBRARY), parse(more), 'l.kicad_sym')
    assert (found.op, found.uuid) == ('add', 'definition:D') and not C.connects(found)
    assert C.contents(parse(C.apply(LIBRARY, [found])))[1].keys() == {
        'definition:C', 'definition:R', 'definition:D'}
    sheet = SHEET.replace('(lib_symbols)', '(lib_symbols (symbol "p:C" (x 1)))')
    found, = C.compare(parse(SHEET), parse(sheet), 'a.kicad_sch')
    assert parse(C.apply(SHEET, [found])) == parse(sheet)
    back, = C.compare(parse(sheet), parse(SHEET), 'a.kicad_sch')
    assert back.op == 'remove' and parse(C.apply(sheet, [back])) == parse(SHEET)
    with pytest.raises(C.Unsupported, match='one name'):
        C.contents(parse(LIBRARY.replace('"R"', '"C"')), 'l.kicad_sym')
    # KiCad drops a copy that nothing uses, and writes out defaults: neither is held against it
    assert C.differences([back], []) == ([], []) and C.differences([found], [])[1] == []
    assert C.differences([], [found])[0]                       # an entry asked for must be there


def test_a_shared_change_is_honoured_whole_or_refused():
    places = [C.Instance(id=f'/r/{i}/y', document='c.kicad_sch', sheet=f'/Ch{i}/', ref=f'R{i}01')
              for i in (1, 2)]
    for scope in ('all', ['R101', 'R201'], ['/r/1/y', 'R201']):
        C.honour('it', places, ['/r/1/y'], scope)
    C.honour('it', places, ['/r/1/y', '/r/2/y'])
    for wanted, scope in ((['/r/1/y'], None), ((), ['R101']), ((), ['R101', 'R201', 'R301'])):
        with pytest.raises(C.Shared, match=r'2 places: R101 /Ch1/, R201 /Ch2/') as e:
            C.honour('it', places, wanted, scope)
        assert e.value.impact == places


def test_expected_values_are_checked():
    found = diff(BOARD, lambda t: C.Item('', item(t, 'f1')).set('Value', '11k'))
    with pytest.raises(C.Stale, match='footprint R1 changed since'):
        C.apply(BOARD.replace('10k', '12k'), found)
    found[0].edits[0].path = 'property "Reference"'
    with pytest.raises(C.Stale):
        C.apply(BOARD, found)
    twice = diff(BOARD, lambda t: C.Item('', item(t, 'f1')).set('Value', '11k'))
    with pytest.raises(ValueError, match='twice|as it says'):
        C.apply(BOARD, twice + twice)


def test_a_reformatted_file_is_no_change():
    assert C.compare(parse(BOARD), parse(' '.join(BOARD.split('\n')).replace('0.20', '0.2')),
                     'a') == []


def test_differences_of_kicads_own_writing():
    want = diff(BOARD, lambda t: C.Item('', item(t, 'f1')).set('Value', '11k'))

    def more(t):
        C.Item('', item(t, 'f1')).set('Value', '11k')
        find(item(t, 's2'), 'net')[1] = '/A'
    assert C.differences(want, want) == ([], [])
    assert C.differences(diff(BOARD, more), want) == ([], ['a.kicad_pcb: segment /B: net'])
    assert C.differences([], want) == (['a.kicad_pcb: footprint R1: property "Value"'], [])
    other = diff(BOARD, lambda t: C.Item('', item(t, 'f1')).set('Value', '12k'))
    assert C.differences(other, want)[0]                       # there, with another value


def test_which_changes_move_copper_or_nets():
    text = diff(BOARD, lambda t: item(t, 't1').__setitem__(1, 'rev B'))
    value = diff(BOARD, lambda t: C.Item('', item(t, 'f1')).set('Value', '1'))
    assert not C.moves_copper(value[0])
    assert C.moves_copper(diff(BOARD, lambda t: t.remove(item(t, 's1')))[0])
    assert not C.moves_copper(diff(BOARD, lambda t: t.remove(item(t, 't1')))[0]) and text
    field = diff(SHEET, lambda t: C.Item('', item(t, 'y1')).set('Value', '1'), 'a.kicad_sch')
    ref = diff(SHEET, lambda t: C.Item('', item(t, 'y1')).set('Reference', 'R2'), 'a.kicad_sch')
    label = diff(SHEET, lambda t: item(t, 'l1').__setitem__(1, 'IN'), 'a.kicad_sch')
    assert [C.connects(x[0]) for x in (field, ref, label)] == [False, True, True]


def test_added_items_get_an_id(tmp_path):
    from types import SimpleNamespace
    (tmp_path / 'a.kicad_pcb').write_text(BOARD)
    project = SimpleNamespace(config=SimpleNamespace(name='a'))
    ctx = C.EditContext(tmp_path, project, {'a.kicad_pcb': BOARD})
    made = ctx.add(ctx.board, S('gr_text', 'x', S('at', 1, 1), S('layer', 'F.SilkS')))
    assert len(made.uuid) == 36 and ctx.item(made.uuid).name == 'x'
    ctx.footprint('R1').set('Value', '11k')
    ctx.remove(ctx.item('s1'))
    assert [c.op for c in ctx.changes()] == ['update', 'remove', 'add']
    with pytest.raises(KeyError):
        ctx.footprint('R9')
    (tmp_path / 'a.kicad_pcb').write_text(BOARD.replace('rev A', 'rev B'))
    with pytest.raises(C.Unsupported, match='do one'):
        ctx.changes()
    ctx = C.EditContext(tmp_path, project, {'a.kicad_pcb': BOARD})   # written as a file alone
    assert [c.uuid for c in ctx.changes()] == ['t1']
