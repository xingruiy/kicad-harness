"""One board placed and routed by the generation algorithms, each step in a process of its own
(tests/generate.py), and what must come out: geometry, connectivity,
zone fills, project settings and DRC findings, as the spec and the hook ask for them.  Boards
are read with kicad-harness's own readers, never compared as text.

These were comparisons of KiCad 10's boards with KiCad 11's, until the two agreed."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from boards import (
    ORIGIN,
    edit_board,
    full_spec,
    kicad_groups,
    library_drc,
    neck_rules,
    page,
    part,
    read_board,
    set_footprints,
    write_spec,
)
from conftest import FIXTURES, pad_file
from shapely.affinity import rotate, translate
from shapely.geometry import GeometryCollection, LineString, Point, Polygon, box
from shapely.ops import unary_union

from kicad_harness.pcb import setup
from kicad_harness.pcb._ipc.library import OTHER_LAYERS
from kicad_harness.pcb._ipc.routing import signature
from kicad_harness.pcb.build import drc_report
from kicad_harness.pcb.hooks import KEEPOUT_PREFIX
from kicad_harness.pcb.outline import rounded_rect
from kicad_harness.pcb.routes import Copper
from kicad_harness.rules.board import CORE_DRC, board_outline
from kicad_harness.rules.placement import board_parts
from kicad_harness.sexpr import find, find_all

pytestmark = pytest.mark.kicad

# Every part placed by hand, so that the copper below meets known pads.
PLACEMENT = dict(
    layers=2, outline=dict(size=[40, 25], corner=1.0),
    fixed=dict(J1=dict(at=[3, 10]), U1=dict(at=[18, 12]), C1=dict(at=[10, 14.3], rot=180),
               C2=dict(at=[26, 12]), R1=dict(at=[26, 18]), R2=dict(at=[26, 21], side='bot')))
SETUP = dict(
    stackup=dict(copper=[1], thickness=1.6),
    rules=dict(min_track_width=0.2, min_clearance=0.15, min_copper_edge_clearance=0.5),
    netclasses=[dict(name='Default', clearance=0.2, track_width=0.25, via_diameter=0.6,
                     via_drill=0.3),
                dict(name='Power', clearance=0.3, track_width=0.5, via_diameter=0.8,
                     via_drill=0.4, nets=['/VIN', '/+3V3'])])
# Three faults on purpose (FAULTS): R1.1 is left unrouted, the last piece of DIV is thinner
# than min_track_width, and the via at (7, 9.2) is 0.25 mm from VIN, which passes the Default
# class and not Power's.
TRACKS = [
    (['J1.1', (10.95, 10), 'C1.1', 'U1.3'], '/VIN', 0.5, 'F.Cu'),
    ([(14.85, 12), (21.15, 12), 'C2.1'], '/+3V3', 0.5, 'F.Cu'),
    (['J1.2', (6, 12.54), (6, 19.5), (26.825, 19.5)], '/DIV', 0.25, 'F.Cu'),
    ([(26.825, 19.5), 'R1.2'], '/DIV', 0.15, 'F.Cu'),
    ([(26.825, 19.5), 'R2.1'], '/DIV', 0.25, 'B.Cu'),
    (['C1.2', (7.5, 14.3)], '/GND', 0.5, 'F.Cu'),
    (['U1.1', (14.85, 7.5)], '/GND', 0.5, 'F.Cu'),
    (['C2.2', (29, 12)], '/GND', 0.5, 'F.Cu'),
]
VIAS = [((26.825, 19.5), '/DIV'), ((7.5, 14.3), '/GND'), ((14.85, 7.5), '/GND'),
        ((29, 12), '/GND'), ((7, 9.2), '/GND')]
ANTENNA = [(32, 4), (36, 4), (36, 8), (32, 8)]
GROUND = [(1, 1), (39, 1), (39, 24), (1, 24)]
HOOK = f"""
def route(ctx):
    for track in {TRACKS!r}:
        ctx.draw.track(*track)
    for at, net in {VIAS!r}:
        ctx.draw.via(at, net)
    ctx.keepout({ANTENNA!r}, 'B.Cu', 'antenna')
    ctx.draw.zone({GROUND!r}, '/GND', 'B.Cu', name='ground')
"""
JOINED = {                             # net -> the pads each piece of its copper joins
    '/VIN': {frozenset({'J1.1', 'C1.1', 'U1.3'})},
    '/+3V3': {frozenset({'U1.2', 'C2.1'}), frozenset({'R1.1'})},
    '/DIV': {frozenset({'J1.2', 'R1.2', 'R2.1'})},
    '/GND': {frozenset({'J1.3', 'U1.1', 'C1.2', 'C2.2', 'R2.2'})},
}
FAULTS = {('unconnected_items', ('/+3V3',)), ('track_width', ('/DIV',)),
          ('clearance', ('/GND', '/VIN'))}


def run(*args, code=0):
    """The JSON of a command in a process of its own."""
    p = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)
    assert p.returncode == code, p.stdout + p.stderr
    return json.loads(p.stdout)


def generate(*args, code=0):
    return run(Path(__file__).with_name('generate.py'), *args, code=code)


@pytest.fixture(scope='module')
def routed(tmp_path_factory):
    """The demo placed and then routed, in a copy of its KiCad files: the board's path.  There
    is no kicad-harness.toml, as the copper of a project's board is never replaced."""
    root = tmp_path_factory.mktemp('regression') / 'demo'
    shutil.copytree(Path(FIXTURES) / 'demo', root, ignore=shutil.ignore_patterns('*.toml'))
    gen, board = root / 'gen', root / 'demo.kicad_pcb'
    gen.mkdir()
    (gen / 'placement.yaml').write_text(yaml.safe_dump(dict(project='..', **PLACEMENT, **SETUP)))
    (gen / 'route.yaml').write_text(yaml.safe_dump(
        dict(project='..', onto='../demo.kicad_pcb', route='hook.py:route', **SETUP)))
    (gen / 'hook.py').write_text(HOOK)
    generate('place', gen / 'placement.yaml', '--out', board)
    result = generate('route', gen / 'route.yaml')
    assert not [line for line in result['log'] if line.startswith('WARNING')]
    return board


@pytest.fixture(scope='module')
def copper(routed):
    return Copper.read(routed)


def on_page(points):
    return Polygon([page(*p) for p in points])


def assert_same(expected, found, tolerance=0.001):
    """[(what, geometry)] twice: as many of each, in the same places (mm)."""
    groups = []
    for rows in (expected, found):
        groups.append({})
        for what, geom in rows:
            groups[-1].setdefault(what, []).append(geom)
    expected, found = groups
    assert {k: len(v) for k, v in expected.items()} == {k: len(v) for k, v in found.items()}
    for what, geoms in expected.items():
        apart = GeometryCollection(geoms).hausdorff_distance(GeometryCollection(found[what]))
        assert apart < tolerance, f'{what}: {apart:.4f} mm apart'


def test_placement_and_positions(demo, tmp_path):
    """The placer puts the demo's parts where it always did, twice the same, and the report,
    the board file and `pcb positions` agree on where that is."""
    boards = [tmp_path / f'{name}.kicad_pcb' for name in ('one', 'two')]
    one, two = (generate('place', demo / 'gen' / 'placement.yaml', '--out', b)['parts']
                for b in boards)
    assert one == two
    assert (one['J1']['u'], one['J1']['v'], one['U1']['u'], one['U1']['v']) == (3, 10, 18, 12)
    assert (one['R2']['u'], one['R2']['v']) == pytest.approx((13.61, 9.12))
    assert {ref for ref, p in one.items() if p['side'] == 'bot'} == {'R2'}

    before = boards[0].read_bytes()
    origin = (98.125, 49.75)                     # 1.875 and 0.25 mm off the board's own
    read = run('-m', 'kicad_harness.cli', 'pcb', 'positions', boards[0], '--origin', *origin,
               '--json')
    assert boards[0].read_bytes() == before
    in_file = board_parts(read_board(boards[0]))
    assert read.keys() == in_file.keys() == one.keys()
    for ref, p in one.items():
        expected = [p['u'] + 1.875, p['v'] + 0.25, p['rot'] % 360]
        assert read[ref][:3] == pytest.approx(expected, abs=1e-3), ref
        q = in_file[ref]
        assert [q.x - origin[0], q.y - origin[1], q.rot % 360] == pytest.approx(
            expected, abs=1e-3), ref
        assert read[ref][3] == q.side == p['side'], ref


def test_placed_board_is_complete(demo, tmp_path):
    """Its layer table, texts and neck-downs."""
    board = tmp_path / 'placed.kicad_pcb'
    generate('place', full_spec(demo, board), '--out', board)
    tree = read_board(board)
    assert {tuple(map(str, x)) for x in find(tree, 'layers')[1:]} == {
        ('0', 'F.Cu', 'signal'), ('2', 'B.Cu', 'signal'),
        *((str(n), name, 'user', *alias) for n, name, *alias in OTHER_LAYERS)}
    texts = {(x[1], find(x, 'layer')[1]) for x in find_all(tree, 'gr_text')}
    assert {('demo rev A', 'F.SilkS'), ('demo board', 'Cmts.User')} <= texts
    assert neck_rules(board)


def test_turned_parts_still_match_their_library(demo, tmp_path):
    """Turning and flipping a part leaves its graphics to the nanometre: 1 nm off, KiCad
    reports the footprint as changed from its library.  A library's own mismatches are there
    with every part unturned too."""
    turned = dict(U1=90, C1=90, C2=270, R1=180, R2=90)
    mismatches = []
    for name, rots in (('plain', {}), ('turned', turned)):
        board = tmp_path / f'{name}.kicad_pcb'
        fixed = {ref: {**f, 'rot': rots.get(ref, 0)} for ref, f in PLACEMENT['fixed'].items()}
        write_spec(demo, 'turned.yaml', layers=2, outline=PLACEMENT['outline'], fixed=fixed)
        generate('place', demo / 'gen' / 'turned.yaml', '--out', board)
        placed = board_parts(read_board(board))
        assert {ref: p.rot % 360 for ref, p in placed.items()} == {
            ref: rots.get(ref, 0) for ref in fixed}
        mismatches.append(library_drc(board)['lib_footprint_mismatch'])
    assert mismatches[0] == mismatches[1]


def test_rectangles_turn_with_their_part(demo):
    """Footprints drawn with rectangles, as many of KiCad's own are, between the quarter turns:
    silkscreen, body and courtyard stand round the pads, and DRC finds no part over another."""
    drawn = {'SilkS': 1.2, 'Fab': 1.0, 'CrtYd': 1.5}         # mm past the centres of the pads
    plug = pad_file('Plug', '12', model=None).rstrip().removesuffix(')') + ''.join(
        f'\t(fp_rect (start {-y} {-y}) (end {2 + y} {y}) (stroke (width 0.05) (type solid)) '
        f'(fill no) (layer "F.{layer}"))\n' for layer, y in drawn.items()) + ')\n'
    (demo / 'library' / 'demo.pretty' / 'Plug.kicad_mod').write_text(plug)
    set_footprints(demo, dict.fromkeys(('C1', 'C2', 'R2'), 'demo:Plug'))
    turned = dict(C1=dict(at=[12, 5], rot=45), C2=dict(at=[33, 20], rot=135),
                  R2=dict(at=[10, 20], rot=217.5, side='bot'))
    write_spec(demo, 'turned.yaml', **{**PLACEMENT, 'fixed': {**PLACEMENT['fixed'], **turned}})
    board = demo / 'demo.kicad_pcb'
    generate('place', demo / 'gen' / 'turned.yaml', '--out', board)
    tree = read_board(board)
    placed = board_parts(tree)
    for ref, f in turned.items():
        yard = rotate(box(-1.5, -1.5, 3.5, 1.5), -f['rot'], origin=(0, 0))
        assert_same([(ref, translate(yard, *page(*f['at'])))], [(ref, placed[ref].courtyard)])
        fp = part(tree, ref)                     # and in its own frame, as its library has them
        assert_same([(layer, box(-y, -y, 2 + y, y)) for layer, y in drawn.items()],
                    [(find(g, 'layer')[1][2:], Polygon([q[1:3] for q in find_all(p, 'xy')]))
                     for g in find_all(fp, 'fp_poly') for p in find_all(g, 'pts')] +
                    [(find(g, 'layer')[1][2:], box(*find(g, 'start')[1:], *find(g, 'end')[1:]))
                     for g in find_all(fp, 'fp_rect')])
    assert not library_drc(board)['courtyards_overlap']


def test_geometry(copper):
    # the corners are arcs, read as chords: a chord more or less is about 1 um
    outline = translate(rounded_rect(0, 0, 40, 25, 1.0), *ORIGIN)
    assert_same([('outline', outline)], [('outline', board_outline(copper.tree))],
                tolerance=0.01)

    def point(p):
        if not isinstance(p, str):
            return page(*p)
        pad, = copper.pads_of(*p.split('.'))
        return pad.at
    assert point('J1.1') == pytest.approx(page(3, 10))
    assert point('C1.1') == pytest.approx(page(10.95, 14.3))         # turned by 180 degrees
    assert point('R2.1') == pytest.approx(page(25.175, 21))          # flipped, x kept
    assert_same([((net, layer, width), LineString([point(a), point(b)]))
                 for points, net, width, layer in TRACKS for a, b in zip(points, points[1:])],
                [((t.net, t.layer, round(t.width, 4)), t.line) for t in copper.tracks])
    assert_same([((net, 0.6, 0.3), Point(page(*at))) for at, net in VIAS],
                [((v.net, round(v.d, 4), round(v.drill, 4)), Point(v.at)) for v in copper.vias])
    assert_same([(('ground', '/GND', False), on_page(GROUND)),
                 ((KEEPOUT_PREFIX + 'antenna', '', True), on_page(ANTENNA))],
                [((z.name, z.net or '', z.rule_area), z.outline) for z in copper.zones])


def test_zone_fills(copper):
    """The pour is its outline less the keepout and the other nets with their clearance."""
    assert {(f.net, f.layer) for f in copper.fills} == {('/GND', 'B.Cu')}
    fill = copper.fill_of({'/GND'}, 'B.Cu')
    keepout = on_page(ANTENNA)
    assert fill.intersection(keepout.buffer(-0.01)).area < 1e-6
    others = [p.shape for p in copper.pads if 'B.Cu' in p.layers and p.net != '/GND']
    others += [Point(v.at).buffer(v.d / 2) for v in copper.vias if v.net != '/GND']
    others += [t.line.buffer(t.width / 2) for t in copper.tracks
               if t.layer == 'B.Cu' and t.net != '/GND']
    assert len(others) >= 5                              # J1.1, J1.2, R2.1, DIV's via and track
    assert min(fill.distance(g) for g in others) > 0.25 - 0.01
    expected = on_page(GROUND).difference(
        unary_union([keepout, *(g.buffer(0.25) for g in others)]))
    assert fill.symmetric_difference(expected).area < 0.01 * expected.area


def test_connectivity(copper):
    assert {net: {frozenset(f'{copper.pads[i].ref}.{copper.pads[i].num}'
                            for kind, i in island if kind == 'p')
                  for island in copper.net(net).islands()} for net in copper.nets} == JOINED


def test_project_settings(routed):
    """What the specs set, and the sheet list they don't touch."""
    keys = ('clearance', 'track_width', 'via_diameter', 'via_drill')

    def table(classes):
        return {c['name']: {k: c[k] for k in keys} for c in classes}
    pro = json.loads(routed.with_suffix('.kicad_pro').read_text())
    classes, rules = setup.project_settings(pro)
    assert table(classes) == table(SETUP['netclasses'])
    assert {k: rules.get(k) for k in SETUP['rules']} == SETUP['rules']
    assert {net: setup.net_class(pro, net)['name'] for net in JOINED} == {
        '/VIN': 'Power', '/+3V3': 'Power', '/DIV': 'Default', '/GND': 'Default'}
    assert setup.board_copper_oz(str(routed)) == [1, 1]
    source = json.loads((Path(FIXTURES) / 'demo' / 'demo.kicad_pro').read_text())
    assert pro['sheets'] == source['sheets']


def test_drc_finds_the_faults(routed, tmp_path):
    """The checks the routing gate stands on (CORE_DRC), as {(check, nets)}."""
    project = tmp_path / 'drc'                    # KiCad may upgrade the project it opens
    shutil.copytree(routed.parent, project)
    report = drc_report(str(project / routed.name))
    found = {(v['type'], tuple(sorted({net for item in v['items'] for net in
                                       re.findall(r'\[([^][]+)\]', item['description'])})))
             for v in report['violations'] + report['unconnected_items']
             if v['type'] in CORE_DRC}
    assert FAULTS <= found
    assert not {'shorting_items', 'tracks_crossing'} & {check for check, _ in found}


def test_onto_regroups(routed, tmp_path):
    """The routed board, which has no KiCad group, placed onto with one group and then with
    another: the parts end up together as the spec says, and the parts and the copper stay."""
    def items(tree):
        cu = Copper(tree)
        return ({(p.ref, p.num, p.net, p.at) for p in cu.pads},
                {(t.net, t.layer, t.a, t.b) for t in cu.tracks}, {(v.net, v.at) for v in cu.vias})

    shutil.copytree(routed.parent, tmp_path / 'demo')
    board = tmp_path / 'demo' / routed.name
    before = read_board(board)
    assert not kicad_groups(before)
    parts = sorted(PLACEMENT['fixed'])
    for groups, expected in (
            (dict(groups=[dict(name='all', members=parts)]), [parts]),
            (dict(groups=[dict(name='U1 LDO', ic='U1', members=['U1', 'C1', 'C2'])],
                  via_ics=['U1']),
             [['C1', 'C2', 'U1', 'other'], ['J1', 'R1', 'R2']])):    # other: U1's thermal area
        write_spec(tmp_path / 'demo', 'onto.yaml', onto=f'../{routed.name}',
                   fixed={r: {} for r in parts}, **groups)
        generate('place', tmp_path / 'demo' / 'gen' / 'onto.yaml')
        tree = read_board(board)
        assert sorted(members for _, members in kicad_groups(tree).values()) == expected
        assert items(tree) == items(before)


def test_route_again_after_kicad_saved_the_board(routed, tmp_path, session):
    """Opening, refilling and saving the board in KiCad is no edit of the copper: the next
    route replaces it unasked.  Moving a via by hand is one.  A board placed anew has no copper
    to protect, whatever was routed in its project before."""
    shutil.copytree(routed.parent, tmp_path / 'demo')
    board = tmp_path / 'demo' / routed.name
    drawn = signature(read_board(board))
    opened = session.LoadBoard(board)
    opened.api.refill_zones()
    session.SaveBoard(board, opened)
    assert signature(read_board(board)) == drawn             # as KiCad writes it again
    gen = tmp_path / 'demo' / 'gen'
    result = generate('route', gen / 'route.yaml')
    assert (result['vias'], result['zones']) == (len(VIAS), 1)
    with edit_board(board) as tree:
        find(find(tree, 'via'), 'at')[1] += 0.1
    assert 'force=True' in generate('route', gen / 'route.yaml', code=1)['message']
    generate('place', gen / 'placement.yaml', '--out', board)
    assert generate('route', gen / 'route.yaml')['vias'] == len(VIAS)
