"""ctx.pcb.move() and ctx.pcb.repair() without KiCad: what is laid, what stays to the byte, and
what stops it.  poured() stands in for KiCad's zone filler.  tests/test_repair_kicad.py saves the
results and asks KiCad."""
import io
import json
import math
import sys
from pathlib import Path

import pytest
import shapely
from boards import layout
from conftest import context
from test_sync import sync_evidence
from test_transaction import FILES as PLAIN, Stage, write

from kicad_harness import changes as C, tools, transaction
from kicad_harness.cli import main
from kicad_harness.pcb import ipc, joints, repair, sync
from kicad_harness.pcb.netlist import PinNets
from kicad_harness.pcb.routes import Copper
from kicad_harness.pcb.straight import way
from kicad_harness.project import Repair
from kicad_harness.rules.board import board_outline
from kicad_harness.settings import SettingsError
from kicad_harness.sexpr import S, exact, find, find_all, footprint_at, parse

PRO = {'board': {'design_settings': {'rules': {
    'min_clearance': 0.15, 'min_copper_edge_clearance': 0.5, 'min_hole_to_hole': 0.25}}},
    'net_settings': {'classes': [
        dict(name='Default', clearance=0.2, track_width=0.25, via_diameter=0.6, via_drill=0.3),
        dict(name='Pair', clearance=0.15, track_width=0.2, via_diameter=0.6, via_drill=0.3,
             diff_pair_width=0.2, diff_pair_gap=0.2)],
        'netclass_patterns': [dict(netclass='Pair', pattern='/D?')]}}
BOTH = ('F.Cu', 'B.Cu')


# ------------------------------------------------------------------ boards
def chip(uuid, ref, at, nets, spots=((-1, 0), (1, 0)), yard=(1.75, 1.0), more='', layer='F.Cu',
         size=1):
    """Square pads at `spots`, and a courtyard round the place."""
    rows = ' '.join(
        f'(pad "{i}" smd rect (at {x} {y}) (size {size} {size}) (layers "{layer}") '
        + (f'(net "{net}") ' if net else '') + f'(uuid "{uuid}p{i}"))'
        for i, ((x, y), net) in enumerate(zip(spots, nets), 1))
    return (f'(footprint "l:R" (layer "{layer}") (uuid "{uuid}") (at {at[0]} {at[1]}) '
            f'(property "Reference" "{ref}" (at 0 0 0) (layer "F.Fab") (uuid "{uuid}r")) '
            f'(property "Value" "1k" (at 0 0 0) (layer "F.Fab") (uuid "{uuid}v")) '
            f'(fp_rect (start {-yard[0]} {-yard[1]}) (end {yard[0]} {yard[1]}) '
            f'(stroke (width 0.05) (type solid)) (layer "{layer[0]}.CrtYd") (uuid "{uuid}c")) '
            f'(attr smd) {more} {rows})')


def seg(uuid, net, a, b, layer='F.Cu', width=0.25, more=''):
    return (f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) '
            f'(layer "{layer}") (net "{net}") {more} (uuid "{uuid}"))')


def xy(points):
    return ' '.join(f'(xy {x} {y})' for x, y in points)


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def area(uuid, points, layers=BOTH, bans=('tracks', 'vias')):
    """A rule area that allows none of `bans`."""
    rules = ' '.join(f'({k} {"not_allowed" if k in bans else "allowed"})' for k in (
        'tracks', 'vias', 'pads', 'copperpour', 'footprints'))
    return (f'(zone (net "") (layers {" ".join(map(json.dumps, layers))}) (uuid "{uuid}") '
            f'(name "{uuid}") (keepout {rules}) (polygon (pts {xy(points)})))')


def pour(uuid, net, points, layer='F.Cu'):
    """A zone, to be filled by filled()."""
    return (f'(zone (net "{net}") (layer "{layer}") (uuid "{uuid}") (polygon (pts {xy(points)})) '
            f'(filled_polygon (layer "{layer}") (pts {xy(points)})))')


def board(*items, size=(40, 30)):
    return '\n'.join([
        '(kicad_pcb (version 20261031) (generator "t") (layers (0 "F.Cu" signal) '
        '(2 "B.Cu" signal))', *items,
        f'(gr_rect (start 0 0) (end {size[0]} {size[1]}) (stroke (width 0.05) (type solid)) '
        '(fill no) (layer "Edge.Cuts") (uuid "e1"))', ')'])


def filled(tree):
    """Its zones filled: solid on their own net, 0.25 mm from any other's copper, no islands
    dropped.  A polygon with holes comes in strips without."""
    cu, edge = joints.copper(tree), board_outline(tree).buffer(-0.5)
    fills = {id(f.geom) for f in cu.fills}
    for z in find_all(tree, 'zone'):
        if find(z, 'keepout'):
            continue
        net, layer = find(z, 'net')[1], find(z, 'layer')[1]
        z[:] = [x for x in z if not (isinstance(x, list) and x[0] == 'filled_polygon')]
        shape = shapely.Polygon([q[1:3] for q in find_all(find(find(z, 'polygon'), 'pts'), 'xy')])
        shape = shape.intersection(edge)
        for a in joints.rule_areas(tree, cu):
            if 'copperpour' in a.bans and layer in a.layers:
                shape = shape.difference(a.shape)
        for other, g in cu.items_on(layer):
            if other != net and id(g) not in fills:
                shape = shape.difference(g.buffer(0.25))
        shape = shape.buffer(-0.1).buffer(0.1)
        for g in getattr(shape, 'geoms', [shape]):
            cuts = sorted({shapely.Polygon(h).centroid.x for h in g.interiors})
            x0, y0, x1, y1 = g.bounds
            for a, b in zip([x0 - 1, *cuts], [*cuts, x1 + 1]):
                strip = g.intersection(shapely.box(a, y0 - 1, b, y1 + 1))
                z += [S('filled_polygon', S('layer', layer), S('pts', *(
                    S('xy', *p) for p in q.exterior.coords[:-1])))
                    for q in getattr(strip, 'geoms', [strip]) if q.geom_type == 'Polygon']
    return tree


@pytest.fixture(autouse=True)
def kicad(monkeypatch):
    """A KiCad that fills zones and turns parts over.  `calls`: how it was asked."""
    calls = []

    def native(path, cli, refill=False, flip=()):
        calls.append((refill, list(flip)))
        tree = parse(Path(path).read_text())
        for fp in find_all(tree, 'footprint'):
            if C.uuid_of(fp) in flip:
                for node in [fp, *find_all(fp, 'pad'), *find_all(fp, 'fp_rect')]:
                    names = find(node, 'layers') or find(node, 'layer')
                    names[1:] = [str(n).replace('F.', 'B.') for n in names[1:]]
        return layout(filled(tree) if refill else tree)
    monkeypatch.setattr(ipc, 'native_text', native)
    for module in (tools, transaction):
        monkeypatch.setattr(module, 'kicad_command', lambda: ['kicad-cli'])
    return calls


class Rig:
    """An edit of a project with this board."""

    def __init__(self, folder, text, toml=''):
        self.text = layout(filled(parse(text)))
        self.root = write(folder / 'home' / 'demo', {
            **PLAIN, 'demo.kicad_pcb': self.text, 'demo.kicad_pro': json.dumps(PRO),
            'kicad-harness.toml': PLAIN['kicad-harness.toml'] + toml})
        self.ctx, self.before = context(self.root), parse(self.text)
        self.pcb = self.ctx.pcb

    @property
    def tree(self):
        return self.ctx.tree(self.ctx.board)

    @property
    def changed(self):
        """{UUID: [path], or the op} of the items that differ."""
        return {c.uuid: [e.path for e in c.edits] or c.op
                for c in C.compare(self.before, self.tree, 'b')}

    def new(self, net=None):
        """The tracks that were not there."""
        had = C.split(self.before)[1]
        return [t for t in Copper(self.tree).tracks if t.uuid not in had and net in (None, t.net)]

    def whole(self, *nets):
        """Each net in one piece, as KiCad joins copper, on zones filled anew."""
        tree = filled(parse(exact(self.tree)))
        w = joints.Work(tree, joints.copper(tree))
        return all(sum(any(k[0] == 'p' for k in g) for g in joints.Net(w, n).islands()) == 1
                   for n in nets)

    def clear(self, least=0.2):
        """No two nets closer than this on a layer, pours left out."""
        cu = joints.copper(self.tree)
        for layer in cu.layers:
            rows = [(t.net, t.copper) for t in cu.tracks if t.layer == layer]
            rows += [(v.net, v.copper) for v in cu.vias]
            rows += [(p.net or p.ref, p.shape) for p in cu.pads if layer in p.layers]
            if any(a != b and g.distance(h) < least - 1e-3
                   for i, (a, g) in enumerate(rows) for b, h in rows[:i]):
                return False
        return True

    def outside(self, done):
        """Whether all copper outside the area of a repair is as it was, net by net."""
        zone = shapely.union_all([shapely.Polygon(a) for a in done.extent.areas]).buffer(0.01)
        old, new = (Copper(t) for t in (self.before, self.tree))

        def rest(cu, layer, net):
            return shapely.union_all([x.copper for x in [*cu.tracks, *cu.vias] if x.net == net
                                      and layer in (getattr(x, 'layers', None) or [x.layer])]
                                     ).difference(zone)
        return all(rest(old, layer, net).symmetric_difference(rest(new, layer, net)).area < 1e-3
                   for layer in BOTH for net in {*old.nets, *new.nets})


@pytest.fixture
def rig(tmp_path):
    return lambda *items, toml='', **kw: Rig(tmp_path, board(*items, **kw), toml)


ROW = ((0, -1.5), (0, 1.5))
# J1 at (10, 15): /A to R1.1 and /B to R2.1, straight to the right
J1 = chip('j1', 'J1', (10, 15), ('/A', '/B'), ROW, (1, 2.5))
REST = [chip('r1', 'R1', (25, 13.5), ('/A', '')), chip('r2', 'R2', (25, 16.5), ('/B', '')),
        seg('a1', '/A', (10, 13.5), (17, 13.5)), seg('a2', '/A', (17, 13.5), (24, 13.5)),
        seg('b1', '/B', (10, 16.5), (24, 16.5))]


def stopped(done, *kinds):
    """The blockers of a repair that changed nothing."""
    assert not done.done and not done.edited and [b.kind for b in done.blockers] == list(kinds), \
        done.blockers
    assert len(done.attempts) <= 8 and all(a.result in ('blocked', 'rejected')
                                           for a in done.attempts)
    return done.blockers


# ------------------------------------------------------------------ a clear move
def test_a_move_along_its_tracks_shortens_them(rig):
    """The pads land on the old tracks: nothing is laid, and what led on goes."""
    r = rig(J1, *REST)
    m = r.pcb.move('J1', dx_mm=5, dy_mm=0)
    assert (m.old, m.new) == ([10, 15], [15, 15])
    assert {(p.pad, *p.old.at, *p.new.at, *p.copper) for p in m.pads} == {
        ('1', 10, 13.5, 15, 13.5, 'a1'), ('2', 10, 16.5, 15, 16.5, 'b1')}
    done = r.pcb.repair()
    assert done.done and not done.blockers and done.nets == ['/A', '/B'] and not done.neighbors
    assert r.changed == {'j1': ['at'], 'a1': ['start'], 'b1': ['start']}
    assert {e.uuid for e in done.edited} == {'j1', 'a1', 'b1'} and done.changed_mm == 10
    assert [find(C.split(r.tree)[1][u], 'start')[1:] for u in ('a1', 'b1')] == [
        [15, 13.5], [15, 16.5]]
    assert r.whole('/A', '/B') and not r.pcb.handoff().needed
    assert [a.result for a in done.attempts] == ['kept'] and done.extent.margin_mm == 5


def test_a_move_off_its_tracks_lays_new_ones(rig):
    r = rig(J1, *REST)
    r.pcb.move('J1', dy_mm=5)
    done = r.pcb.repair()
    assert done.done, done.blockers
    # the old tracks are joined where they began, and none of them is touched
    assert {u: op for u, op in r.changed.items() if op != 'add'} == {'j1': ['at']}
    assert [(a.net, a.at, a.kind, a.uuid) for a in done.anchors] == [
        ('/A', [10, 13.5], 'track', 'a1'), ('/B', [10, 16.5], 'track', 'b1')]
    assert r.whole('/A', '/B') and r.clear() and r.outside(done)
    zone = shapely.union_all([shapely.Polygon(a) for a in done.extent.areas])
    assert r.new() and all(zone.covers(t.copper) and t.width == 0.25 for t in r.new())
    assert {round(math.degrees(math.atan2(t.b[1] - t.a[1], t.b[0] - t.a[0]))) % 45
            for t in r.new()} == {0}


def test_the_same_edit_gives_the_same_board(tmp_path):
    made = []
    for name in 'ab':
        r = Rig(tmp_path / name, board(J1, *REST))
        r.pcb.move('J1', dy_mm=5)
        assert r.pcb.repair().done
        made.append(exact(r.tree))
    assert made[0] == made[1]


def test_two_moves_are_one_from_where_it_stood(rig):
    r = rig(J1, *REST)
    r.pcb.move('J1', dx_mm=2)
    m = r.pcb.move('j1', dx_mm=3)                                     # by UUID too
    assert (m.old, m.new) == ([10, 15], [15, 15]) and m.pads[0].old.at == [10, 13.5]
    assert r.pcb.repair().done and r.whole('/A', '/B')


@pytest.mark.parametrize('ref, part, error', [
    ('J9', J1, KeyError),
    ('J1', J1.replace('(at 10 15)', '(locked yes) (at 10 15)'), C.Unsupported),
    ('J1', J1 + '(group "g" (locked yes) (uuid "gg") (members "j1"))', C.Unsupported)])
def test_a_part_that_is_not_moved(rig, ref, part, error):
    r = rig(part, *REST)
    with pytest.raises(error):
        r.pcb.move(ref, dx_mm=5)
    assert r.changed == {}


def test_nothing_to_repair(rig):
    r = rig(J1, *REST)
    done = r.pcb.repair()
    assert done.done and not done.edited and r.changed == {}


def test_a_net_open_before_does_not_hide_a_new_break(rig):
    """C1.1 was never joined to the rest of /A: that is not this edit's, J1.1 is."""
    r = rig(J1, *REST, chip('c1', 'C1', (33, 8), ('/A', '')))
    r.pcb.move('J1', dy_mm=5)
    assert {(o.net, o.broken) for o in r.pcb.handoff().open} == {('/A', True), ('/B', True)}
    assert r.pcb.repair().done
    assert [(o.net, o.broken) for o in r.pcb.handoff().open] == [('/A', False)]
    assert 'a1' not in r.changed


# ------------------------------------------------------------------ something in the way
def test_a_detour(rig):
    """Round a rule area on both layers; no neighbour is touched while there is a way."""
    r = rig(J1, *REST, area('w', rect(6, 17.2, 14, 17.5)))
    r.pcb.move('J1', dy_mm=5)
    done = r.pcb.repair()
    assert done.done and not done.neighbors and done.vias == 0
    wall = shapely.Polygon(rect(6, 17.2, 14, 17.5))
    assert not any(t.copper.intersects(wall) for t in r.new()) and r.whole('/A', '/B')
    assert r.clear() and done.changed_mm > 15


# /N runs under where the pad of /A comes, from N1 round to N2; no via, and nothing on the back
SHUT = [area('back', rect(0, 0, 40, 30), ('B.Cu',)),
        area('front', rect(0, 0, 40, 30), ('F.Cu',), ('vias',))]
NEAR = [chip('n1', 'N1', (3, 18), ('', '/N')), chip('n2', 'N2', (36, 18), ('/N', ''))]


def test_a_neighbouring_trace_gives_way(rig):
    """Only after every margin failed; cut where it is in the way and joined again."""
    r = rig(J1, *REST, *SHUT, *NEAR, seg('nn', '/N', (4, 18), (35, 18)))
    r.pcb.move('J1', dy_mm=5)
    done = r.pcb.repair()
    assert done.done and done.neighbors == ['/N'], done.blockers
    tries = [(a.margin_mm, a.result, a.neighbors) for a in done.attempts]
    assert tries[:3] == [(m, 'blocked', []) for m in (5, 10, 20)]
    assert all(n == ['/N'] for _, _, n in tries[3:]) and len(tries) <= 6
    kept, = [a for a in done.attempts if a.result == 'kept']          # the shortest of them
    assert kept.changed_mm == min(a.changed_mm for a in done.attempts[3:]) == done.changed_mm
    assert r.whole('/A', '/B', '/N') and r.clear() and r.outside(done)
    assert r.changed['nn'] == ['end']                                 # it keeps its UUID
    assert {u for u, op in r.changed.items() if op != 'add'} == {'j1', 'nn'}
    assert {a.uuid for a in done.anchors if a.net == '/N'} >= {'nn'}
    assert done.changed_mm < 30                                       # its far half is no change


def test_a_neighbour_is_changed_within_limits_only(rig):
    r = rig(J1, *REST, *SHUT, *NEAR, seg('nn', '/N', (4, 18), (35, 18)))
    r.pcb.move('J1', dy_mm=5)
    b, = stopped(r.pcb.repair({'max_neighbor_nets': 0}), 'track')
    assert (b.uuid, b.net, b.locked) == ('nn', '/N', False) and 'neighbouring net' in b.message
    assert r.changed == {'j1': ['at']}                                # the move, and no copper
    assert r.pcb.repair().done                                        # another try starts clean


@pytest.mark.parametrize('trace, toml, why', [
    (seg('nn', '/N', (4, 18), (35, 18), more='(locked yes)'), '', 'locked'),
    (seg('nn', '/N', (4, 18), (35, 18)) + '(group "" (locked yes) (uuid "g") (members "nn"))', '',
     'locked'),
    (seg('nn', '/N', (4, 18), (35, 18)), '\n[intent.nets."/N"]\nkind = "clock"\n', 'a clock net'),
    (seg('nn', '/N', (4, 18), (35, 18)), '\n[intent.nets."/N"]\ncurrent_a = 1\n', 'a power net'),
    (seg('nn', '/N', (4, 18), (35, 18)), '\n[intent]\nground_nets = ["/N"]\n', 'a ground net')])
def test_a_neighbour_that_is_not_moved(rig, trace, toml, why):
    r = rig(J1, *REST, *SHUT, *NEAR, trace, toml=toml)
    r.pcb.move('J1', dy_mm=5)
    b, = stopped(r.pcb.repair(), 'track')
    assert b.uuid == 'nn' and why in b.message and b.locked == (why == 'locked')
    assert r.changed == {'j1': ['at']}


def test_a_locked_branch_of_the_same_net(rig):
    """It stays to the byte: the pad is led back to where it ends."""
    rest = [x.replace('(net "/B") ', '(net "/B") (locked yes)') if '"b1"' in x else x for x in REST]
    r = rig(J1, *rest)
    r.pcb.move('J1', dx_mm=5, dy_mm=5)
    done = r.pcb.repair()
    assert done.done, done.blockers
    assert 'b1' not in r.changed and r.whole('/A', '/B') and r.clear()
    assert [(a.kind, a.at, a.uuid) for a in done.anchors if a.net == '/B'] == [
        ('locked', [10, 16.5], 'b1')]
    r = Rig(r.root.parent.parent / 'gone', board(J1, *rest))
    r.tree.remove(C.split(r.tree)[1]['j1'])                           # nothing left to lead to it
    r.pcb._before = parse(r.text)
    b, = stopped(r.pcb.repair(), 'track')
    assert b.locked and b.uuid == 'b1'


def test_exhausted_bounds(rig):
    """The pads end up walled in: what is in the way is named, and nothing is changed."""
    walls = [area(f'w{i}', rect(*x)) for i, x in enumerate([
        (7, 17, 13, 17.3), (7, 23, 13, 23.3), (7, 17, 7.3, 23), (12.7, 17, 13, 23)])]
    r = rig(J1, *REST, *walls)
    r.pcb.move('J1', dy_mm=5)
    done = r.pcb.repair()
    b, = stopped(done, 'keepout')
    assert b.uuid in ('w0', 'w1', 'w2', 'w3') and r.changed == {'j1': ['at']}
    assert [a.margin_mm for a in done.attempts] == [5, 10, 20]        # and then no neighbours
    assert len(r.pcb.repair({'max_attempts': 1}).attempts) == 1


def test_the_area_bounds_the_search(rig):
    """The way round is 12 mm off: out of reach at 5 mm, found at 20."""
    wall = area('w', rect(0.5, 17.2, 24, 17.5))
    r = rig(J1, *REST, wall)
    r.pcb.move('J1', dy_mm=5)
    b, = stopped(r.pcb.repair({'max_margin_mm': 5}), 'keepout')
    assert b.uuid == 'w' and r.changed == {'j1': ['at']}
    done = r.pcb.repair()
    assert done.done and done.extent.margin_mm == 20 and r.whole('/A', '/B')


# ------------------------------------------------------------------ pours
GND = [pour('gf', 'GND', rect(1, 1, 39, 29)), pour('gb', 'GND', rect(1, 1, 39, 29), 'B.Cu')]


def outlines(tree):
    return {C.uuid_of(z): exact(find(z, 'polygon')) for z in find_all(tree, 'zone')}


def test_a_ground_pour_gives_way_and_is_filled_again(rig, kicad):
    """Its outline is the user's and stays; the fill is left to `kh edit`, which makes it anew."""
    j1 = chip('j1', 'J1', (10, 15), ('/A', '/B', 'GND'), (*ROW, (0, 4.5)), (1, 5.5))
    r = rig(j1, *REST, chip('c1', 'C1', (33, 8), ('', 'GND')), *GND)
    r.pcb.move('J1', dy_mm=5)
    done = r.pcb.repair()
    assert done.done and done.refilled == ['gf'] and kicad == [(True, [])]
    assert outlines(r.tree) == outlines(r.before) and not {'gf', 'gb'} & r.changed.keys()
    assert r.whole('/A', '/B', 'GND') and not r.new('GND')            # the pour reaches its pad


def test_a_pad_that_the_pour_does_not_reach_gets_copper(rig):
    """J1.3 comes to stand where a rule area keeps the fill off: the candidate that relied on it is
    rejected once it is filled, and the next one lays a track."""
    j1 = chip('j1', 'J1', (10, 15), ('/A', '/B', 'GND'), (*ROW, (0, 4.5)), (1, 5.5))
    r = rig(j1, *REST, chip('c1', 'C1', (33, 8), ('', 'GND')), GND[0],
            seg('g1', 'GND', (4, 21), (4, 28)),
            area('moat', rect(8, 23, 12, 26), ('F.Cu',), ('copperpour',)))
    r.pcb.move('J1', dy_mm=5)
    done = r.pcb.repair()
    assert done.done and r.new('GND') and r.whole('/A', '/B', 'GND')
    first, *more = done.attempts
    assert first.result == 'rejected' and 'GND is' in first.why
    assert 'kept' in [a.result for a in more] and done.anchors[0].uuid == 'g1'


@pytest.mark.parametrize('right, way', [(14, True), (39, False)])
def test_another_nets_pour_obstructs(rig, right, way):
    """A power pour is gone round, and where it leaves no way round it is the blocker."""
    r = rig(J1, *REST, pour('pf', '/PWR', rect(5 if way else 1, 17.2, right, 17.9)),
            pour('pb', '/PWR', rect(5 if way else 1, 17.2, right, 17.9), 'B.Cu'))
    r.pcb.move('J1', dy_mm=5)
    done = r.pcb.repair()
    if way:
        body = shapely.Polygon(rect(5, 17.2, right, 17.9))
        assert done.done and r.whole('/A', '/B') and outlines(r.tree) == outlines(r.before)
        assert not any(t.line.intersects(body) for t in r.new())
    else:
        b = stopped(done, *(['pour'] * len(done.blockers)))[0]
        assert b.uuid in ('pf', 'pb') and b.net == '/PWR' and r.changed == {'j1': ['at']}


# ------------------------------------------------------------------ where a part may stand
def test_an_edge_connector(tmp_path):
    """Its courtyard reaches over the edge: along the edge it goes, and not off it either way."""
    items = [chip('j1', 'J1', (1.5, 15), ('/A', '/B'), ((1, -1.5), (1, 1.5)), (2.5, 2.5)),
             *REST[:2],
             seg('a1', '/A', (2.5, 13.5), (24, 13.5)), seg('b1', '/B', (2.5, 16.5), (24, 16.5))]
    r = Rig(tmp_path / 'along', board(*items))
    r.pcb.move('J1', dy_mm=5)
    assert r.pcb.repair().done and r.whole('/A', '/B')
    for dx, why in ((5, 'mating face'), (-1.6, 'less than 0.5 mm from the board edge')):
        r = Rig(tmp_path / str(dx), board(*items))
        r.pcb.move('J1', dx_mm=dx)
        done = r.pcb.repair()
        assert why in stopped(done, 'edge')[0].message and len(done.attempts) == 1
        assert {u for u in r.changed} == {'j1'}


GROUP = '\n[[intent.groups]]\nname = "g"\nanchor = "R1"\nmembers = [{ref = "J1", ' \
        'max_distance_mm = 14}]\n'


@pytest.mark.parametrize('more, toml, move, kind', [
    ((), '', (14, 0), 'courtyard'),
    ((area('k', rect(8, 18, 12, 24), bans=('footprints',)),), '', (0, 5), 'keepout'),
    ((area('k', rect(8, 18, 12, 24), ('F.Cu',), ('pads',)),), '', (0, 5), 'keepout'),
    ((area('io', rect(5, 5, 14, 19), bans=()),), '\n[[intent.zones]]\nname = "io"\n'
     'parts = ["J1"]\n', (0, 5), 'zone'),
    ((), GROUP, (-4, 0), 'group'),
    ((chip('c9', 'C9', (10, 20), ('/Z', ''), layer='B.Cu'),), '', (0, 5), None)])
def test_where_a_moved_part_can_not_stand(rig, more, toml, move, kind):
    """Checked before anything is routed; what was wrong before the edit is not its fault."""
    r = rig(J1, *REST, *more, toml=toml)
    r.pcb.move('J1', *move)
    done = r.pcb.repair()
    if kind is None:                                                  # the other side is free
        assert done.done
    else:
        assert {b.kind for b in done.blockers} == {kind} and len(done.attempts) == 1
        assert r.changed == {'j1': ['at']}
        r.pcb.move('J1', *(-v for v in move))
        assert r.pcb.repair().done and r.changed == {}


# ------------------------------------------------------------------ a differential pair
def pair(net, side, k):
    y = lambda off: 15 + side * off
    way = [(10, y(.5)), (10.3, y(.2)), (29.7, y(.2)), (30, y(.5))]
    return [seg(f'{k}{i}', net, a, b, width=0.2) for i, (a, b) in enumerate(zip(way, way[1:]))]


ENDS = [chip(u, ref, (x, 15), ('/DP', '/DN'), ((0, -.5), (0, .5)), (1, 1), size=0.5)
        for u, ref, x in (('j1', 'J1', 10), ('u2', 'U2', 30))]
LINES = [*pair('/DP', -1, 'p'), *pair('/DN', 1, 'n')]


@pytest.mark.parametrize('move', [(2, 4), (5, 0), (-5, 0)])
def test_a_pair_is_routed_together(rig, move):
    r = rig(*ENDS, *LINES)
    r.pcb.move('J1', *move)
    done = r.pcb.repair()
    assert done.done, done.blockers
    s, = done.skew
    assert (s.pair, s.before_mm) == (['/DP', '/DN'], 0) and s.after_mm <= s.limit_mm == 0.1
    assert r.whole('/DP', '/DN') and r.clear(0.15) and r.outside(done)
    assert {t.width for t in r.new()} == {0.2}
    p, n = (shapely.union_all([t.line for t in r.new(x)]) for x in ('/DP', '/DN'))
    assert p.distance(n) == pytest.approx(0.4, abs=2e-3)              # the gap of the old lines
    assert {a.uuid[0] for a in done.anchors} == {'p', 'n'} and 'u2' not in r.changed


def test_a_pair_that_can_not_keep_its_skew(rig):
    """What differs lies in the locked ends at U2, more than the project allows."""
    lines = [x.replace('(net ', '(locked yes) (net ') if x.endswith(('"p2"))', '"n2"))')) else x
             for x in LINES]
    lines = [x.replace('(end 30 14.5)', '(end 30.2 14.5)') for x in lines]
    r = rig(*ENDS, *lines, toml='\n[intent.nets."/DP"]\nmax_skew_mm = 0.1\n')
    r.pcb.move('J1', 2, 4)
    b, = stopped(r.pcb.repair(), 'skew')
    assert 'more than 0.100 mm' in b.message and r.changed == {'j1': ['at']}


def test_a_pair_is_not_routed_by_halves(rig):
    """A part on one line alone, and a neighbour in the pair's way."""
    r = rig(*ENDS, *LINES, chip('c1', 'C1', (20, 12), ('/DP', '')), seg(
        'c', '/DP', (19, 12), (19, 14.8), width=0.2))
    r.pcb.move('C1', dy_mm=-4)
    b, = stopped(r.pcb.repair(), 'pair')
    assert '/DP' in b.message and r.changed == {'c1': ['at']}


# ------------------------------------------------------------------ new parts
@pytest.fixture
def adding(rig, monkeypatch):
    """A rig whose schematic has parts besides: {ref: nets}.  The library has one chip."""
    def make(new, *items, **kw):
        r, pins = rig(*items, **kw), PinNets()
        pins.repeated = []
        pins.update({(ref, str(i)): net for ref, nets in new.items()
                     for i, net in enumerate(nets, 1)})
        # the first is the symbol y1 of the sheet, which the project's groups are looked up in
        paths = dict(zip(new, ('/y1', '/y2')))
        sheet = r.ctx.tree('demo.kicad_sch')
        for node in find_all(find(sheet, 'symbol'), 'property'):
            node[2] = next(iter(new)) if node[1] == 'Reference' else node[2]
        path = find(find(find(find(sheet, 'symbol'), 'instances'), 'project'), 'path')
        find(path, 'reference')[1] = next(iter(new))
        comps = {ref: dict(value='1u', footprint='l:R', datasheet='', description='', sheet='/',
                           path=at, paths=(at,), props={}, fields={}) for ref, at in paths.items()}
        monkeypatch.setattr(sync, 'netlist', lambda path: (comps, pins))
        monkeypatch.setattr(sync.BoardEdit, '_library', lambda self, fpid: parse(
            chip('x', 'REF**', (0, 0), ('', ''), size=0.8)))
        left = r.pcb.sync().handoff
        assert {p.ref for p in left.place} == set(new) and left.needed
        return r
    return make


def stands(r, ref):
    fp, = [f for f in find_all(r.tree, 'footprint') if C.Item('', f).ref == ref]
    return fp, footprint_at(fp)


NEAR_R1 = '\n[[intent.groups]]\nname = "g"\nanchor = "R1"\nmembers = [{ref = "C3", ' \
          'near = ["R1.1"], max_distance_mm = 1.5}]\n'


def test_a_new_part_is_placed_and_routed(adding):
    """By its group's pin, clear of everything, and joined to the track and the pour."""
    r = adding({'C3': ('/A', 'GND')}, J1, *REST, chip('c1', 'C1', (33, 8), ('', 'GND')), *GND,
               toml=NEAR_R1)
    done = r.pcb.repair()
    assert done.done, done.blockers
    fp, (_, x, y, *_) = stands(r, 'C3')
    pads = {p.num: p for p in joints.copper(r.tree).pads if p.ref == 'C3'}
    pin, = [p for p in joints.copper(r.tree).pads if (p.ref, p.num) == ('R1', '1')]
    assert pads['1'].shape.distance(pin.shape) <= 1.5 and 1 < x < 39 and 1 < y < 29
    assert r.whole('/A', '/B', 'GND') and r.clear() and r.outside(done)
    assert {u for u, op in r.changed.items() if op != 'add'} == set()  # nothing there changed
    assert C.uuid_of(fp) in {e.uuid for e in done.edited} and not done.neighbors


def test_a_new_part_goes_by_the_pins_it_was_connected_to(adding):
    r = adding({'C3': ('/A', '/B')}, J1, *REST)
    r.ctx.sch.joins += [[('C3', '1'), ('R1', '1')], [('C3', '2'), ('R2', '1')]]
    assert r.pcb.repair().done
    _, (_, x, y, *_) = stands(r, 'C3')
    assert math.dist((x, y), (24, 15)) < 6 and r.whole('/A', '/B') and r.clear()


def test_new_parts_keep_off_what_is_there(adding):
    """Two at once, by the nets alone: off each other, off the tracks and out of a rule area."""
    ban = area('k', rect(1, 1, 39, 12), bans=('footprints',))
    r = adding({'C3': ('/A', '/B'), 'C4': ('/A', '/B')}, J1, *REST, ban)
    done = r.pcb.repair()
    assert done.done, done.blockers
    at = [stands(r, ref)[1][1:3] for ref in ('C3', 'C4')]
    assert math.dist(*at) > 2 and min(y for _, y in at) > 13 and r.clear()
    assert r.whole('/A', '/B')


def test_a_new_part_goes_to_the_side_of_the_part_it_serves(adding, kicad):
    r = adding({'C3': ('/A', '')}, chip('r1', 'R1', (20, 15), ('/A', ''), layer='B.Cu'))
    assert r.pcb.repair().done
    fp, _ = stands(r, 'C3')
    assert find(fp, 'layer')[1] == 'B.Cu' and (False, [C.uuid_of(fp)]) in kicad
    assert {t.layer for t in r.new('/A')} == {'B.Cu'} and r.whole('/A')


def test_a_new_part_with_no_place(adding):
    r = adding({'C3': ('/A', '')}, J1, *REST, area('k', rect(0, 0, 40, 30), bans=('footprints',)))
    b = stopped(r.pcb.repair(), 'place')[0]
    assert 'C3: no free spot' in b.message and r.pcb.handoff().place  # parked as it was
    r = adding({'C4': ('/Z', '')}, J1, *REST)
    assert 'nothing to place it near' in stopped(r.pcb.repair(), 'place')[0].message


# ------------------------------------------------------------------ limits
def test_the_limits_come_from_the_toml(rig):
    assert Repair().model_dump() == dict(margin_mm=5, max_margin_mm=20, max_neighbor_nets=2,
                                         max_attempts=8, grid_mm=0.1)
    assert Repair().margins() == [5, 10, 20] and Repair(margin_mm=15).margins() == [15, 20]
    r = rig(J1, *REST, toml='[project.repair]\nmargin_mm = 3\nmax_margin_mm = 3\n')
    assert repair.settings(r.ctx.project, None).margins() == [3]
    assert repair.settings(r.ctx.project, {'max_attempts': 2}).max_attempts == 2
    r.pcb.move('J1', dy_mm=5)
    assert r.pcb.repair().extent.margin_mm == 3
    for policy in ({'margin_mm': 9}, {'max_attempts': 0}, {'forever': True}):
        with pytest.raises(SettingsError):
            r.pcb.repair(policy)


# ------------------------------------------------------------------ what joins what
def work(*items):
    tree = parse(board(*items))
    return joints.Work(tree, joints.copper(tree), joints.locked(tree))


VIA = '(via (at 20 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "/A") (uuid "v1"))'
ARC = '(arc (start 20 10) (mid 22 12) (end 24 10) (width 0.25) (layer "F.Cu") (net "/A") ' \
      '(uuid "c1"))'
ALL = shapely.box(0, 0, 40, 30)


def test_kicad_joins_tracks_by_their_ends():
    """Two that cross are apart; one that ends on another, a via's centre and a pad join."""
    nc = joints.Net(work(seg('x', '/A', (5, 10), (15, 10)), seg('y', '/A', (10, 5), (10, 15)),
                         seg('z', '/A', (12, 10), (12, 20))), '/A')
    assert sorted(map(len, nc.islands())) == [1, 2]
    assert nc.touch['t', 'x'] == {('t', 'z'): [7.0]}


@pytest.mark.parametrize('items, stop, total, through', [
    ([VIA, seg('b', '/A', (20, 10), (20, 20), 'B.Cu')], 'nothing', 20, ['a', 'v1', 'b']),
    ([VIA, seg('b', '/A', (20, 10), (20, 20), 'B.Cu', more='(locked yes)')], 'locked', 10,
     ['a', 'v1']),
    ([seg('b', '/A', (15, 10), (15, 20))], 'junction', 5, ['a']),
    ([seg('b', '/A', (20, 10), (30, 10)), seg('c', '/A', (20, 10), (20, 20))], 'junction', 10,
     ['a']),
    ([chip('r1', 'R1', (21, 10), ('/A', ''))], 'pad', 10, ['a']),
    ([ARC, chip('r1', 'R1', (25, 10), ('/A', ''))], 'pad', 16.28, ['a', 'c1'])])
def test_the_tail_of_a_loose_end(items, stop, total, through):
    """From (10, 10), where a pad was, to what holds the copper."""
    w = work(seg('a', '/A', (10, 10), (20, 10)), *items)
    t = joints.tail(joints.Net(w, '/A'), ('t', 'a'), 0, ALL)
    assert (t.stop, [k[1] for k, *_ in t.stretches]) == (stop, through)
    assert t.total == pytest.approx(total, abs=0.02) and t.open == (stop in ('junction', 'pad'))
    joints.trim(w, t)
    if stop != 'locked':                                              # it goes up to what holds it
        kept = {u for u in through if u in w.tracks or u in w.vias}
        assert kept == ({'a'} if total == 5 else set())
    assert w.result() is not w.tree and 'a' in C.split(w.tree)[1]     # the board's tree is not


def test_a_tail_ends_where_the_area_does():
    w = work(seg('a', '/A', (10, 10), (30, 10)))
    t = joints.tail(joints.Net(w, '/A'), ('t', 'a'), 0, shapely.box(0, 0, 18, 30))
    assert (t.stop, t.total, t.open) == ('boundary', 8, False) and t.ends[-1].at == (18, 10)
    joints.trim(w, t, 3)
    assert (w.tracks['a'].a, w.tracks['a'].b) == ((13, 10), (30, 10)) and w.changed_mm() == 3


# ------------------------------------------------------------------ kh edit
@pytest.fixture
def kh(tmp_path, monkeypatch, capsys):
    stage = Stage(monkeypatch)
    stage.evidence = lambda p: sync_evidence()
    monkeypatch.setattr(ipc, 'native_text', lambda path, cli, **kw: Path(path).read_text())
    root = write(tmp_path / 'home' / 'demo', {
        **PLAIN, 'demo.kicad_pcb': board(J1, *REST), 'demo.kicad_pro': json.dumps(PRO)})

    def run(program, *args):
        monkeypatch.setattr(sys, 'stdin', io.StringIO(program))
        code = main(['edit', str(root), '--script', '-', *args])
        return code, capsys.readouterr().out
    run.pcb = root / 'demo.kicad_pcb'
    return run


MOVE = "def edit(ctx):\n    ctx.pcb.move('J1', {}, {})\n"


# ------------------------------------------------------------------ straight tracks (R4)
JOG = [(10, 13.5), (14, 13.5), (15, 12.5), (17, 12.5), (18, 13.5), (24, 13.5)]


def jogged(net='/A', dy=0.0, more='', name='a'):
    pts = [(x, y + dy) for x, y in JOG]
    return [seg(f'{name}{k}', net, a, b, more=more) for k, (a, b) in enumerate(zip(pts, pts[1:]))]


def bends(tree, net):
    from kicad_harness.pcb.straight import lines
    return sum(line.bends for line in lines(Copper(tree)) if line.net == net)


def test_straighten_lays_spare_bends_anew(rig):
    r = rig(J1, *REST[:2], *jogged(), *jogged('/B', 3.0, name='b'))
    done = r.pcb.straighten('/A')
    assert [(x.net, x.layer, len(x.was) - 2, x.now) for x in done] == [
        ('/A', 'F.Cu', 4, [[10.0, 13.5], [24.0, 13.5]])]
    assert set(r.changed) == {f'a{k}' for k in range(5)} | {t.uuid for t in r.new()}
    assert [t.width for t in r.new()] == [0.25] and bends(r.tree, '/B') == 4
    assert [x.net for x in r.pcb.straighten()] == ['/B'] and r.pcb.straighten() == []
    assert r.whole('/A', '/B') and r.clear() and not bends(r.tree, '/A') + bends(r.tree, '/B')
    text = r.pcb.report(r.tree).repair.text()
    assert text.split('\n')[0] == '/A on F.Cu from (10, 13.5) to (24, 13.5): 4 bends, now 0'


def test_straighten_leaves_what_is_needed_or_locked(rig):
    locked = rig(J1, *REST[:2], *jogged(more='(locked yes)'))
    assert locked.pcb.straighten() == [] and locked.changed == {}


@pytest.mark.parametrize('wall', [seg('w', '/B', (16, 13.5), (16, 14.5)),
                                  area('w', rect(15.5, 13.2, 16.5, 14), bans=('tracks',))])
def test_straighten_goes_round_what_stands_there(rig, wall):
    r = rig(J1, *REST[:2], *jogged(), wall)
    assert r.pcb.straighten('/A') == [] and r.changed == {}


def test_straighten_keeps_a_branch(rig):
    """A track that a branch joins on its way is cut there: the line beyond is laid anew."""
    r = rig(J1, *REST[:2], *jogged(), seg('t', '/A', (12, 13.5), (12, 11)))
    done = r.pcb.straighten()
    assert [x.now for x in done] == [[[12.0, 13.5], [24.0, 13.5]]] and r.whole('/A')
    assert sorted((t.a, t.b) for t in r.new()) == [((10, 13.5), (12, 13.5)),
                                                   ((12, 13.5), (24, 13.5))]
    assert 't' not in r.changed


def test_straighten_squares_odd_angles_within_the_pads(rig):
    """A track that misses its pad's centre by a little, and one at any angle."""
    r = rig(J1, *REST[:2], seg('a1', '/A', (10, 13.5), (17, 13.4)),
            seg('a2', '/A', (17, 13.4), (24, 13.4)), seg('b1', '/B', (10, 16.5), (15, 18)),
            seg('b2', '/B', (15, 18), (24, 16.5)))
    done = {x.net: x.now for x in r.pcb.straighten()}
    assert done['/A'] == [[10.0, 13.4], [24.0, 13.4]]
    ways = [way(t.a, t.b) for t in r.new()]
    assert None not in ways and r.whole('/A', '/B') and r.clear() and r.pcb.straighten() == []


def test_two_lines_do_not_take_the_same_way(rig):
    """What one line leaves free the next may take, but not what it took."""
    other = [(10, 16.5), (13, 16.5), (13.4, 16.1), (18.6, 16.1), (19, 16.5), (24, 16.5)]
    r = rig(J1, *REST[:2], *jogged(), *(seg(f'b{k}', '/B', a, b) for k, (a, b) in enumerate(
        zip(other, other[1:]))))
    assert {x.net for x in r.pcb.straighten()} == {'/A', '/B'}
    assert r.whole('/A', '/B') and r.clear()


def test_a_move_is_not_written_before_its_copper_follows(kh):
    before = kh.pcb.read_text()
    code, out = kh(MOVE.format(0, 5), '--json')
    r = json.loads(out)
    assert (code, r['status']) == (1, 'needs_repair') and kh.pcb.read_text() == before
    assert 'sync' not in r and r['repair']['repairs'] == [] and r['repair']['handoff']['open']
    assert r['repair']['moves'][0]['old'] == [10, 15]
    assert {b['kind'] for b in r['blockers']} == {'repair'}


def test_a_repair_is_previewed_and_written(kh):
    program = MOVE.format(0, 5) + '    assert ctx.pcb.repair().done\n'
    seen = json.loads(kh(program, '--dry-run', '--json')[1])
    code, out = kh(program, '--json')
    done = json.loads(out)
    assert (seen['status'], code, done['status']) == ('preview', 0, 'applied')
    assert done['changes'] == seen['changes'] and done['repair']['repairs'][0]['done']
    assert '(at 10 20)' in kh.pcb.read_text()
    code, out = kh(MOVE.format(0, -1) + '    ctx.pcb.repair()\n', '--dry-run')
    assert code == 0 and 'move J1 (10, 20) -> (10, 19)' in out and 'mm of track changed' in out


def test_a_blocked_repair_names_the_object(kh):
    before = kh.pcb.read_text()
    code, out = kh(MOVE.format(14, 0) + '    ctx.pcb.repair()\n', '--json')
    r = json.loads(out)
    assert (code, r['status']) == (1, 'needs_repair') and kh.pcb.read_text() == before
    first = r['blockers'][0]
    assert first['kind'] == 'obstacle' and first['item']['kind'] == 'courtyard'
    assert 'overlaps that of R1' in first['message']
