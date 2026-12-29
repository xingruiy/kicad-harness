"""ctx.pcb and `kh pcb sync` without KiCad: what a board lacks of a schematic, what changes for it
and what does not, and what is left to repair.  tests/test_sync_kicad.py asks KiCad."""
import copy
import io
import json
import sys
from pathlib import Path

import pytest
from boards import layout
from conftest import context, files, make_kit, pad_file
from test_transaction import FILES as PLAIN, Stage, write

from kicad_harness import changes as C, tools
from kicad_harness.cli import main
from kicad_harness.pcb import ipc, sync
from kicad_harness.pcb.netlist import PinNets
from kicad_harness.pcb.parts import module
from kicad_harness.sexpr import find, find_all, footprint_at, parse

ROW = {'R': ('1', '2'), 'R_WIDE': ('1', '2'), 'R_X': ('1', '3')}


def fp(uuid, ref, at, nets, path='', attr='smd', name='l:R', more=''):
    """Pads 1 mm square at -1 and +1 mm from the place."""
    pads = ' '.join(
        f'(pad "{n}" smd rect (at {x} 0) (size 1 1) (layers "F.Cu") '
        + (f'(net "{net}") ' if net else '') + f'(uuid "{uuid}p{n}"))'
        for n, x, net in zip('12', (-1, 1), nets))
    return (f'(footprint "{name}" (layer "F.Cu") (uuid "{uuid}") (at {at[0]} {at[1]}) '
            f'(property "Reference" "{ref}" (at 0 -2 0) (layer "F.SilkS") (uuid "{uuid}r")) '
            f'(property "Value" "1k" (at 0 2 0) (layer "F.Fab") (uuid "{uuid}v")) '
            + (f'(path "{path}") ' if path else '') + f'(attr {attr}) {more} {pads})')


def seg(uuid, net, a, b, more=''):
    return (f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.2) (layer "F.Cu") '
            f'(net "{net}") {more} (uuid "{uuid}"))')


# /VIN: J1.1 - R1.1; /DIV: J1.2 - R1.2 - R2.1; /GND: R2.2 by a via to a plane, stitched
BOARD = '\n'.join([
    '(kicad_pcb (version 20261031) (generator "t") (layers (0 "F.Cu" signal) (2 "B.Cu" signal))',
    fp('r1', 'R1', (10, 10), ('/VIN', '/DIV'), '/s1'),
    fp('r2', 'R2', (20, 10), ('/DIV', '/GND'), '/s2'),
    fp('j1', 'J1', (10, 20), ('/VIN', '/DIV'), '/s3'),
    fp('h1', 'H1', (30, 30), ('/GND', '/DIV'), attr='board_only exclude_from_bom'),
    seg('t1', '/DIV', (11, 10), (19, 10)), seg('t2', '/VIN', (9, 20), (9, 10)),
    seg('t3', '/DIV', (11, 20), (11, 10), '(locked yes)'),
    '(via (at 21 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "/GND") (uuid "v1"))',
    '(via (at 25 25) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "/GND") (uuid "v2"))',
    '(zone (net "/GND") (layer "B.Cu") (uuid "z1") (polygon (pts (xy 0 0) (xy 40 0) (xy 40 40) '
    '(xy 0 40))) (filled_polygon (layer "B.Cu") (pts (xy 0 0) (xy 40 0) (xy 40 40) (xy 0 40))))',
    '(gr_text "mine" (at 5 5) (layer "F.SilkS") (uuid "g1"))',
    '(gr_rect (start 0 0) (end 40 40) (layer "Edge.Cuts") (uuid "e1"))', ')'])
NETS = dict(R1=('/VIN', '/DIV'), R2=('/DIV', '/GND'), J1=('/VIN', '/DIV'))
PATHS = dict(R1='/s1', R2='/s2', J1='/s3')


def schematic(nets=NETS, paths=PATHS, repeated=(), **parts):
    """netlist()'s answer; parts: {ref: what differs from an ordinary one}."""
    comps, pins = {}, PinNets()
    pins.repeated = list(repeated)
    for ref, of in nets.items():
        path = paths.get(ref, f'/new-{ref}')
        comps[ref] = {**dict(value='1k', footprint='l:R', datasheet='', description='', path=path,
                             paths=(path,), sheet='/', props={}, fields={}), **parts.get(ref, {})}
        pins.update({(ref, n): net for n, net in zip('12', of) if net})
    return comps, pins


@pytest.fixture
def lib(tmp_path, monkeypatch):
    """The library l, and a KiCad that gives back what it reads; its flip turns a part by 180."""
    folder = tmp_path / 'l.pretty'
    folder.mkdir()
    for name, pads in ROW.items():
        text = pad_file(name, pads, model=None)
        text = text.replace('(at 2 0)', '(at 6 0)') if name == 'R_WIDE' else text
        (folder / f'{name}.kicad_mod').write_text(text)

    def read(path, cli, refill=False, flip=()):
        tree = parse(Path(path).read_text())
        for part in find_all(tree, 'footprint'):
            if C.uuid_of(part) in flip:
                find(part, 'layer')[1] = 'B.Cu'
                find(part, 'at')[3:] = [180]
                for pad in find_all(part, 'pad'):
                    find(pad, 'at')[3:] = [180]
        return layout(tree)
    monkeypatch.setattr(ipc, 'native_text', read)
    monkeypatch.setattr(tools, 'kicad_command', lambda: ['kicad-cli'])

    def load(fpid):
        path = folder / f'{fpid.partition(":")[2]}.kicad_mod'
        return module(path) if path.exists() else None
    return load


class Board:
    """A board tree, synced against a schematic and compared with what it was."""

    def __init__(self, lib, text=BOARD):
        self.lib, self.before, self.tree, self.parked = lib, parse(text), parse(text), {}

    def plan(self, sch, remove=()):
        return sync.Plan(self.tree, *sch, self.lib, remove)

    def sync(self, sch, remove=()):
        delta = (plan := self.plan(sch, remove)).delta
        self.parked = plan.apply()
        assert self.plan(sch).delta.empty, self.plan(sch).delta      # nothing left to do
        return delta

    @property
    def left(self):
        return sync.repairs(self.before, self.tree, self.parked)

    @property
    def changed(self):
        """{uuid: [path]} of the items that differ, {uuid: op} of those added or removed."""
        return {c.uuid: [e.path for e in c.edits] or c.op
                for c in C.compare(self.before, self.tree, 'b')}

    def item(self, uuid):
        return C.split(self.tree)[1][uuid]

    def nets(self, *uuids):
        return [find(self.item(u), 'net')[1] for u in uuids]


@pytest.fixture
def board(lib):
    return Board(lib)


def kinds(delta):
    return {k for k in ('added', 'reannotated', 'values', 'swapped', 'nets', 'removed',
                        'unresolved') if getattr(delta, k)}


# ------------------------------------------------------------------ parts that stay
def test_a_board_in_step_has_no_difference(board):
    delta = board.plan(schematic()).delta
    assert delta.empty and not board.left.needed and board.left.nets == []
    assert [(k.ref, k.uuid) for k in delta.kept] == [('H1', 'h1')]


def test_values_and_references_follow_the_symbol(board):
    """Matched by path: two parts that trade their references stay where they are."""
    nets = {'R2': NETS['R1'], 'R1': NETS['R2'], 'J1': NETS['J1']}
    sch = schematic(nets, dict(R2='/s1', R1='/s2', J1='/s3'), R2=dict(
        value='2k', props={'MPN': 'X1', 'dnp': ''}, fields={'Value': '2k', 'MPN': 'X1'}))
    delta = board.sync(sch)
    assert kinds(delta) == {'reannotated', 'values'}
    assert {(r.uuid, r.old, r.new) for r in delta.reannotated} == {
        ('r1', 'R1', 'R2'), ('r2', 'R2', 'R1')}
    assert {(v.uuid, v.field, v.old, v.new) for v in delta.values} == {
        ('r1', 'Value', '1k', '2k'), ('r1', 'MPN', None, 'X1'), ('r1', 'dnp', 'no', 'yes')}
    assert {u: sorted(p) for u, p in board.changed.items()} == {
        'r1': ['attr', 'property "MPN"', 'property "Reference"', 'property "Value"'],
        'r2': ['property "Reference"']}
    assert not board.left.needed


def test_a_field_emptied_in_the_schematic(lib):
    board = Board(lib, BOARD.replace('(path "/s1")', '(path "/s1") (property "MPN" "X1") '
                                     '(property "Mine" "kept")', 1))
    delta = board.sync(schematic(R1=dict(fields={'MPN': ''})))
    assert [(v.field, v.old, v.new) for v in delta.values] == [('MPN', 'X1', '')]
    assert C.Item('', board.item('r1')).field('Mine') == 'kept'       # the board's own


def test_two_copies_of_one_sheet(lib):
    """One symbol, two parts: the sheet's UUID tells them apart, whatever their references."""
    text = BOARD.replace('"/s1"', '"/A/s"').replace('"/s2"', '"/B/s"')
    paths = dict(R1='/A/s', R2='/B/s', J1='/s3')
    assert Board(lib, text).plan(schematic(paths=paths)).delta.empty
    delta = Board(lib, text).sync(schematic(
        {'R101': NETS['R1'], 'R201': NETS['R2'], 'J1': NETS['J1']},
        dict(R101='/A/s', R201='/B/s', J1='/s3')))
    assert {(r.uuid, r.new) for r in delta.reannotated} == {('r1', 'R101'), ('r2', 'R201')}
    # a part in several units is one footprint, by any unit's symbol
    assert Board(lib, text).plan(schematic(paths=paths, R1=dict(
        path='/A/u', paths=('/A/u', '/A/s')))).delta.empty


# ------------------------------------------------------------------ nets
def renamed(sch, **names):
    return {r: tuple(names.get(n.strip('/'), n) for n in of) for r, of in sch.items()}


def test_a_renamed_net_takes_its_copper(board):
    delta = board.sync(schematic(renamed(NETS, DIV='/FB')))
    assert kinds(delta) == {'nets'}
    assert [n.model_dump() for n in delta.nets] == [dict(
        kind='rename', old=['/DIV'], new=['/FB'], pads=['J1.2', 'R1.2', 'R2.1'])]
    assert board.changed == {'r1': ['pad r1p2'], 'r2': ['pad r2p1'], 'j1': ['pad j1p2'],
                             'h1': ['pad h1p2'], 't1': ['net'], 't3': ['net']}
    assert not board.left.needed and board.left.pads == [] and board.left.nets == ['/FB']


def test_nets_that_trade_names_are_renamed(board):
    delta = board.sync(schematic(renamed(NETS, DIV='/VIN', VIN='/DIV')))
    assert {(n.kind, *n.old, *n.new) for n in delta.nets} == {
        ('rename', '/DIV', '/VIN'), ('rename', '/VIN', '/DIV')}
    assert board.nets('t1', 't2', 't3') == ['/VIN', '/DIV', '/VIN'] and not board.left.needed


def test_the_pins_of_a_part_trade_nets_on_a_board_with_more_tracks_than_pads(lib):
    """What follows a pad is asked of tracks and vias too, by their own numbers."""
    more = [seg(f'x{i}', '/DIV', (19, 10 + i), (19, 11 + i)) for i in range(12)]
    board = Board(lib, BOARD.replace('(gr_text', '\n'.join([*more, '(gr_text']), 1))
    delta = board.sync(schematic({**NETS, 'J1': ('/DIV', '/VIN')}))
    assert {p for n in delta.nets for p in n.pads} == {'J1.1', 'J1.2'}
    assert board.changed == {'j1': ['pad j1p1', 'pad j1p2']}          # no copper is guessed at
    assert {s.pad for s in board.left.shorts} == {'J1.1', 'J1.2'}


def test_a_split_net_is_a_short_to_repair(board):
    delta = board.sync(schematic({**NETS, 'J1': ('/VIN', '/SENSE')}))
    assert [n.model_dump() for n in delta.nets] == [dict(
        kind='split', old=['/DIV'], new=['/DIV', '/SENSE'], pads=['J1.2'])]
    assert board.changed == {'j1': ['pad j1p2']}                      # no copper is guessed at
    left = board.left
    assert [s.model_dump() for s in left.shorts] == [dict(
        net='/DIV', part='j1', pad='J1.2', pad_net='/SENSE', copper=['t3'])]
    assert left.needed and not left.loose and left.locked == ['t3']
    assert [(o.groups, o.broken) for o in left.open] == [([['H1.2'], ['R1.2', 'R2.1']], False)]
    pad, = left.pads
    assert (pad.old.net, pad.new.net, pad.old.at, pad.copper) == (
        '/DIV', '/SENSE', [11, 20], ['t3']) and left.nets == ['/DIV', '/SENSE']
    board.tree.remove(board.item('t3'))                               # the repair
    assert not board.left.needed


def test_a_net_split_into_new_names(board):
    """Each piece of copper goes with the pads it joins; a plane and its stitching via with
    most of them."""
    board.tree.remove(board.item('t1'))                               # R2.1 was open already
    board.before = copy.deepcopy(board.tree)
    delta = board.sync(schematic(dict(R1=('/VIN', '/A'), R2=('/B', '/AGND'), J1=('/VIN', '/A'))))
    assert {(n.kind, *n.old, *n.new) for n in delta.nets} == {
        ('split', '/DIV', '/A', '/B'), ('rename', '/GND', '/AGND')}
    assert board.nets('t3', 'v1', 'v2', 'z1') == ['/A', '/AGND', '/AGND', '/AGND']
    assert not board.left.needed


def test_merged_nets_are_open(board):
    delta = board.sync(schematic(renamed(NETS, DIV='/VIN')))
    assert [(n.kind, n.old, n.new) for n in delta.nets] == [
        ('merge', ['/DIV', '/VIN'], ['/VIN'])]
    assert board.nets('t1', 't2', 't3') == ['/VIN'] * 3
    o, = board.left.open
    assert o.broken and o.groups == [['H1.2'], ['J1.1', 'R1.1'], ['J1.2', 'R1.2', 'R2.1']] \
        and not board.left.shorts


def test_a_pin_moved_to_another_net(board):
    """/DIV lost it and /VIN has it: neither a rename nor hidden in one."""
    delta = board.sync(schematic({**NETS, 'J1': ('/VIN', '/VIN')}))
    assert [(n.kind, n.pads) for n in delta.nets] == [('rewired', ['J1.2'])]
    assert board.changed == {'j1': ['pad j1p2']}
    assert [s.pad for s in board.left.shorts] == ['J1.2']
    assert [o.net for o in board.left.open if o.broken] == ['/VIN']


def test_pins_without_a_connection(board):
    """KiCad's own names for them are no nets that parts share."""
    delta = board.sync(schematic({**NETS, 'J1': ('/VIN', 'unconnected-(J1-Pad2)')}))
    assert [(n.kind, n.old, n.new, n.pads) for n in delta.nets] == [
        ('left', ['/DIV'], [], ['J1.2'])]
    assert [s.pad for s in board.left.shorts] == ['J1.2']
    board.before = copy.deepcopy(board.tree)
    delta = board.sync(schematic())
    assert [(n.kind, n.new, n.pads) for n in delta.nets] == [('joined', ['/DIV'], ['J1.2'])]
    assert not board.left.needed                                      # its track is still there


def test_what_was_open_before_is_not_blamed_on_the_sync(board):
    board.tree.remove(board.item('t1'))
    board.before = copy.deepcopy(board.tree)
    board.sync(schematic(renamed(NETS, DIV='/FB')))
    o, = board.left.open
    assert not o.broken and not board.left.needed                     # KiCad's DRC decides


# ------------------------------------------------------------------ parts that come
def test_a_new_part_waits_below_the_board(board):
    sch = schematic({**NETS, 'C3': ('/VIN', '/GND')}, C3=dict(
        value='100n', props={'Sheetfile': 'a.kicad_sch', 'Rating': '16 V'}))
    delta = board.sync(sch)
    assert kinds(delta) == {'added'} and [a.ref for a in delta.added] == ['C3']
    (new, op), = board.changed.items()
    part, left = board.item(new), board.left
    assert op == 'add' and [find(p, 'net')[1] for p in find_all(part, 'pad')] == ['/VIN', '/GND']
    assert (find(part, 'path')[1], C.Item('', part).value, C.Item('', part).field('Rating')) == (
        '/new-C3', '100n', '16 V')
    assert all(C.uuid_of(p) for p in find_all(part, 'pad')) and footprint_at(part)[2] > 41
    assert [(p.uuid, p.at) for p in left.place] == [(new, list(board.parked[new]))]
    assert {(o.net, o.broken) for o in left.open} == {('/VIN', True), ('/GND', True)}
    assert {(p.pad, p.old, p.new.net) for p in left.pads} == {
        ('1', None, '/VIN'), ('2', None, '/GND')}
    again = Board(board.lib)
    again.sync(sch)
    assert again.tree == board.tree                                   # the same UUIDs each time
    C.Item('', part).move(9, 14)                                      # on the track of /VIN
    assert left.needed and [o.net for o in board.left.open] == ['/GND'] and not board.left.place


def test_a_part_that_can_not_be_had(board):
    new = {ref: ('/VIN', '/GND') for ref in ('C3', 'C4', 'C5')}
    sch = schematic({**NETS, **new}, C3=dict(footprint=''), C4=dict(footprint='l:NONE'),
                    C5=dict(footprint='l:R_X'))
    delta = board.plan(sch).delta
    assert [(u.kind, u.symbols) for u in delta.unresolved] == [
        ('no_footprint', ['C3']), ('library', ['C4']), ('pads', ['C5'])]
    with pytest.raises(sync.Refused, match='l:R_X has no pad 2') as e:
        board.plan(sch).apply()
    assert e.value.delta == delta and board.changed == {}


def test_a_symbol_kept_off_the_board(board):
    sch = schematic({**NETS, 'X1': ('/VIN', '')}, X1=dict(props={'exclude_from_board': ''}))
    assert board.plan(sch).delta.empty


# ------------------------------------------------------------------ another footprint
def turned(text, turn, side):
    """R1 turned by degrees, on a side, locked, with a text of the user's."""
    text = text.replace('(uuid "r1") (at 10 10)', f'(uuid "r1") (locked yes) (at 10 10 {turn}) '
                        '(fp_text user "hands off" (at 0 5 90) (layer "F.SilkS") (uuid "r1t"))')
    return text.replace('(layer "F.Cu") (uuid "r1")', f'(layer "{side}.Cu") (uuid "r1")')


@pytest.mark.parametrize('turn, side, angle', [(90, 'F', [90]), (90, 'B', [90]), (0, 'B', [])])
def test_a_swap_keeps_the_place_and_what_the_user_did(lib, turn, side, angle):
    """A pad's angle is the page's; KiCad leaves out one of 0."""
    board = Board(lib, turned(BOARD, turn, side))
    was = copy.deepcopy(board.item('r1'))
    delta = board.sync(schematic(R1=dict(footprint='l:R_WIDE')))
    assert [s.model_dump() for s in delta.swapped] == [dict(
        uuid='r1', ref='R1', old='l:R', new='l:R_WIDE')] and kinds(delta) == {'swapped'}
    now = board.item('r1')
    assert now[1] == 'l:R_WIDE' and set(board.changed) == {'r1'}
    for key in ('uuid', 'at', 'layer', 'locked', 'path', 'property', 'fp_text'):
        assert find_all(now, key) == find_all(was, key), key
    pads = find_all(now, 'pad')
    assert [C.uuid_of(p) for p in pads] == ['r1p1', 'r1p2']
    assert [find(p, 'at')[1:] for p in pads] == [[0, 0, *angle], [6, 0, *angle]]


def test_a_swap_that_leaves_its_tracks(board):
    """Pads at 0 and 6 mm where they were at -1 and 1."""
    board.sync(schematic(R1=dict(footprint='l:R_WIDE')))
    left = board.left
    assert {x.uuid for x in left.loose} == {'t2'} and left.needed
    # t1 and t3 still meet each other, and t1 the new pad 2 on its way
    assert {(p.pad, *p.old.at, *p.new.at) for p in left.pads} == {
        ('1', 9, 10, 10, 10), ('2', 11, 10, 16, 10)}
    assert [(o.net, o.groups) for o in left.open if o.broken] == [('/VIN', [['J1.1'], ['R1.1']])]


def test_a_swap_to_the_same_pads_changes_no_pad(lib):
    """Also when the library writes them in another order: KiCad would see no edit there."""
    text = BOARD.replace('(at -1 0) (size 1 1) (layers "F.Cu") (net "/VIN") (uuid "r1p1")',
                         '(net "/VIN") (uuid "r1p1") (at 0 0) (layers "F.Cu" "F.Mask" "F.Paste") '
                         '(size 1 1)').replace('(attr smd)', '(attr exclude_from_bom smd)', 1)
    board = Board(lib, text.replace('"l:R" (layer "F.Cu") (uuid "r1")',
                                    '"l:OLD" (layer "F.Cu") (uuid "r1")'))
    sch = schematic(R1=dict(props={'exclude_from_bom': ''}))
    assert kinds(board.sync(sch)) == {'swapped'}
    assert board.changed == {'r1': [C.ATOMS, 'pad r1p2']}


def test_a_swap_that_loses_a_pad_is_refused(board):
    delta = board.plan(schematic(R1=dict(footprint='l:R_X'))).delta
    assert [(u.kind, u.symbols) for u in delta.unresolved] == [('pads', ['R1'])]
    assert delta.swapped == []


# ------------------------------------------------------------------ parts that go, and riddles
WITHOUT = {r: n for r, n in NETS.items() if r != 'J1'}


def test_nothing_is_removed_unasked(board):
    delta = board.plan(schematic(WITHOUT)).delta
    assert [(r.ref, r.asked) for r in delta.removed] == [('J1', False)]
    u, = delta.unresolved
    assert (u.kind, u.footprints) == ('removal', ['j1']) and "remove=['J1']" in u.fix
    with pytest.raises(sync.Refused):
        board.sync(schematic(WITHOUT))
    board.tree.append(parse('(group "g" (uuid "gg") (members "j1" "r1"))'))
    board.before = copy.deepcopy(board.tree)
    delta = board.sync(schematic(WITHOUT), ['J1'])
    assert kinds(delta) == {'removed'} and board.changed == {'j1': 'remove', 'gg': ['members']}
    left = board.left
    assert {x.uuid for x in left.loose} == {'t2', 't3'} and left.needed
    assert {(p.ref, p.pad, p.new) for p in left.pads} == {('J1', '1', None), ('J1', '2', None)}


@pytest.mark.parametrize('remove, text, why', [
    ('R1', BOARD, 'symbol is in the schematic'), ('X9', BOARD, '0 footprints'),
    ('J1', BOARD.replace('(uuid "j1")', '(uuid "j1") (locked yes)', 1), 'locked'),
    ('J1', BOARD[:-1] + '(group "g" (locked yes) (uuid "gg") (members "j1")))', 'locked'),
    ('J1', BOARD.replace('"H1"', '"J1"'), '2 footprints')])
def test_a_removal_that_is_not_made(lib, remove, text, why):
    with pytest.raises(C.Unsupported, match=why):
        Board(lib, text).plan(schematic(WITHOUT), [remove])


def test_a_reference_alone_is_no_match(lib):
    """The part may be another one of that name: the user says."""
    board = Board(lib, BOARD.replace('(path "/s1")', '(path "/gone")', 1))
    delta = board.plan(schematic()).delta
    u, = delta.unresolved
    assert (u.kind, u.footprints, u.symbols) == ('link', ['r1'], ['R1']) and not delta.added
    delta = board.sync(schematic(), ['r1'])                           # by UUID: replaced
    assert kinds(delta) == {'added', 'removed'} and board.left.place[0].ref == 'R1'


def test_two_footprints_of_one_symbol(lib):
    board = Board(lib, BOARD.replace('(path "/s3")', '(path "/s1")', 1))
    sch = schematic(WITHOUT)
    u, = board.plan(sch).delta.unresolved
    assert (u.kind, sorted(u.footprints)) == ('ambiguous', ['j1', 'r1'])
    assert not board.plan(sch, ['j1']).delta.unresolved


def test_a_schematic_that_is_not_annotated(board):
    delta = board.plan(schematic({**NETS, 'C?': ('/VIN', '/GND')}, repeated=['R1'])).delta
    assert [(u.kind, u.symbols) for u in delta.unresolved] == [
        ('annotation', ['C?']), ('annotation', ['R1'])]


# ------------------------------------------------------------------ ctx.pcb
def test_the_netlist_is_of_the_staged_sheets(tmp_path, monkeypatch, lib):
    """Parts that the edit has drawn are in it; nothing is written to the staged copy for it."""
    root = make_kit(tmp_path / 'home' / 'demo')
    (root / 'demo.kicad_pcb').write_text(BOARD)
    seen = []

    def netlist(path):
        folder = Path(path).parent
        assert folder != root and Path(path).name == 'demo.kicad_sch'
        seen.append({f: t.decode() for f, t in files(folder).items()})
        return schematic()
    monkeypatch.setattr(sync, 'netlist', netlist)
    ctx, before = context(root), files(root)
    assert ctx.pcb.delta().empty and ctx.pcb.sync().delta.empty and len(seen) == 1
    assert {f for f in before if f.endswith(('_sch', '_pro', '-table'))} == set(seen[0])
    part = ctx.sch.add_symbol('parts:CAP', beside='U1', value='100n', footprint='parts:C_A',
                              fields={'Rating': '16V'})
    ctx.pcb.delta()
    assert f'"{part.ref}"' in seen[1]['demo.kicad_sch'] and files(root) == before
    assert seen[1]['sub/ch.kicad_sch'] == before['sub/ch.kicad_sch'].decode()
    sheet = root / 'by_hand.kicad_sch'                                # written as a file instead
    sheet.write_text(sheet.read_text().replace('4k7', '5k1'))
    ctx.pcb.delta()
    assert '5k1' in seen[2]['by_hand.kicad_sch']


def test_a_board_it_can_not_work_on(tmp_path, monkeypatch, lib):
    root = make_kit(tmp_path / 'home' / 'demo')
    monkeypatch.setattr(sync, 'netlist', lambda path: schematic())
    with pytest.raises(C.Unsupported, match='no board'):
        context(root).pcb.sync()
    pcb = root / 'demo.kicad_pcb'
    pcb.write_text(BOARD.replace('(layers', '(net 1 "/VIN") (layers', 1))
    with pytest.raises(C.Unsupported, match='KiCad 9'):
        context(root).pcb.sync()
    pcb.write_text(BOARD)
    ctx = context(root)
    pcb.write_text(BOARD.replace('mine', 'yours'))
    with pytest.raises(C.Unsupported, match='written as a file'):
        ctx.pcb.sync()


# ------------------------------------------------------------------ kh pcb sync
@pytest.fixture
def cli(tmp_path, monkeypatch, capsys, lib):
    """kh on a project with BOARD; cli.sch is its netlist."""
    stage = Stage(monkeypatch)
    stage.evidence = lambda p: sync_evidence()
    monkeypatch.setattr(ipc, 'native_text', lambda path, cli, **kw: Path(path).read_text())
    root = write(tmp_path / 'home' / 'demo', {**PLAIN, 'demo.kicad_pcb': BOARD})

    class Run:
        sch = schematic()

        def __call__(self, *args, program=None):
            monkeypatch.setattr(sys, 'stdin', io.StringIO(program or ''))
            how = ['edit', str(root), '--script', '-'] if program else ['pcb', 'sync', str(root)]
            code = main([*how, *args, '--json'])
            return code, json.loads(capsys.readouterr().out)
    run = Run()
    run.root, run.pcb = root, root / 'demo.kicad_pcb'
    monkeypatch.setattr(sync, 'netlist', lambda path: run.sch)
    return run


def sync_evidence():
    from kicad_harness.rules import checks
    return checks.Evidence(ran=['erc', 'netlist', 'drc', 'connectivity', 'parity'])


def test_sync_previews_applies_and_is_done(cli):
    code, r = cli()
    assert (code, r['status']) == (0, 'unchanged') and r['sync']['delta']['nets'] == []
    cli.sch = schematic(renamed(NETS, DIV='/FB'))
    code, seen = cli('--dry-run')
    assert (code, seen['status']) == (0, 'preview') and cli.pcb.read_text() == BOARD
    assert list(seen) == ['status', 'mode', 'documents', 'changes', 'checks', 'blockers',
                          'recovery', 'sync']
    assert [n['kind'] for n in seen['sync']['delta']['nets']] == ['rename']
    assert seen['sync']['handoff']['version'] == 1 and seen['checks']['nets'] == ['/DIV', '/FB']
    code, done = cli()
    assert (code, done['status'], done['changes']) == (0, 'applied', seen['changes'])
    assert cli.pcb.read_text() == BOARD.replace('/DIV', '/FB')        # not a byte besides
    assert cli()[1]['status'] == 'unchanged'


def test_the_report_for_people(cli, capsys):
    cli.sch = schematic({**NETS, 'J1': ('/VIN', '/SENSE')})
    assert main(['pcb', 'sync', str(cli.root), '--dry-run']) == 1
    out = capsys.readouterr().out
    assert 'net split: /DIV -> /DIV, /SENSE [J1.2]' in out and '1 items of the board' in out
    assert 'REPAIR J1.2 is on /SENSE now, and copper of /DIV still joins it: t3' in out


def test_open_repairs_are_never_written(cli):
    """Reported by a dry run and an edit alike; the same edit can make them."""
    cli.sch = schematic({**NETS, 'J1': ('/VIN', '/SENSE')})
    for args in (['--dry-run'], []):
        code, r = cli(*args)
        assert (code, r['status']) == (1, 'needs_repair') and cli.pcb.read_text() == BOARD
        assert [b['kind'] for b in r['blockers']] == ['repair'] and r['changes']
        assert r['sync']['handoff']['shorts'][0]['copper'] == ['t3']
    program = 'def edit(ctx):\n    left = ctx.pcb.sync().handoff\n    assert left.needed\n' \
              '    for s in left.shorts:\n        for u in s.copper:\n' \
              '            ctx.remove(ctx.item(u))\n'
    code, r = cli(program=program)
    assert (code, r['status']) == (0, 'applied') and r['sync']['delta']['nets']
    assert '"t3"' not in cli.pcb.read_text() and '/SENSE' in cli.pcb.read_text()


def test_a_refused_sync_says_what_it_found(cli):
    cli.sch = schematic(WITHOUT)
    code, r = cli('--dry-run')
    assert (code, r['status'], r['changes']) == (1, 'rejected', [])
    assert [b['kind'] for b in r['blockers']] == ['removal']
    assert r['sync']['handoff'] is None and r['sync']['delta']['removed'][0]['ref'] == 'J1'
    code, r = cli('--remove', 'J1')
    assert (code, r['status']) == (1, 'needs_repair') and cli.pcb.read_text() == BOARD
    assert {x['uuid'] for x in r['sync']['handoff']['loose']} == {'t2', 't3'}


def test_the_report_of_an_edit_that_syncs_twice(cli, monkeypatch):
    """The delta is of the whole edit, from the board as it was."""
    answers = [schematic(renamed(NETS, DIV='/FB')), schematic(renamed(NETS, DIV='/X'))]
    monkeypatch.setattr(sync, 'netlist', lambda path: answers.pop(0))
    code, r = cli(program='''def edit(ctx):
    ctx.pcb.sync()
    ctx.items('symbol')[0].set('Value', '11k')          # the schematic is another now
    assert not ctx.pcb.sync().delta.empty
''')
    assert (code, r['status']) == (0, 'applied') and not answers
    assert [(n['old'], n['new']) for n in r['sync']['delta']['nets']] == [(['/DIV'], ['/X'])]
