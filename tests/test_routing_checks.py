"""The routing checks (rules R0 - R6) and the copper model they read (pcb.routes), on
small board files written here: no KiCad needed."""
import json
import math

import pytest
from boards import net_intent
from shapely.geometry import box

from kicad_harness import project
from kicad_harness.pcb import current
from kicad_harness.pcb.router import chamfer
from kicad_harness.pcb.routes import Copper, net_table
from kicad_harness.pcb.setup import merge_netclasses
from kicad_harness.pcb.spec import NetClass
from kicad_harness.rules import checks
from kicad_harness.sexpr import parse

X0, Y0 = 100.0, 50.0            # the outline's top-left corner on the page: (u, v) = (0, 0)
TWO = ('F.Cu', 'B.Cu')
FOUR = ('F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu')


def xy(u, v):
    return f'{X0 + u:g} {Y0 + v:g}'


def seg(a, b, net, w=0.25, layer='F.Cu'):
    return (f'\t(segment (start {xy(*a)}) (end {xy(*b)}) (width {w}) (layer "{layer}") '
            f'(net "{net}"))\n')


def track(pts, net, w=0.25, layer='F.Cu'):
    return ''.join(seg(a, b, net, w, layer) for a, b in zip(pts, pts[1:]))


def via(at, net, d=0.6, drill=0.3):
    return (f'\t(via (at {xy(*at)}) (size {d}) (drill {drill}) (layers "F.Cu" "B.Cu") '
            f'(net "{net}"))\n')


def ring(poly):
    """A polygon's points as KiCad writes a fill: each hole joined to the outline by a
    zero-width cut from the outline's first point."""
    from shapely.geometry.polygon import orient
    poly = orient(poly, 1.0)
    pts = list(poly.exterior.coords)[:-1]
    for hole in poly.interiors:
        h = list(hole.coords)[:-1]
        pts += [pts[0]] + h + [h[0]]
    return ' '.join(f'(xy {xy(u, v)})' for u, v in pts)


def zone(net, layer, poly, fills=None, spoke=0.5, connect=''):
    """A zone over poly (shapely, board mm) filled as `fills` (polygons; None: the zone
    itself, []: not filled)."""
    fills = [poly] if fills is None else fills
    filled = ''.join(f'(filled_polygon (layer "{layer}") (pts {ring(f)}))' for f in fills)
    return (f'\t(zone (net "{net}") (layer "{layer}") (connect_pads{connect} (clearance '
            f'0.25)) (min_thickness 0.25) (fill yes (thermal_gap 0.3) (thermal_bridge_width '
            f'{spoke})) (polygon (pts {ring(poly)})) {filled})\n')


def pad(num, net, x, y, w=0.6, h=0.6, layer='F.Cu', pintype=None):
    if layer == '*':
        return (f'(pad "{num}" thru_hole circle (at {x} {y}) (size {w} {w}) (drill {w / 2}) '
                f'(layers "*.Cu") (net "{net}"))')
    return (f'(pad "{num}" smd rect (at {x} {y}) (size {w} {h}) (layers "{layer}") '
            f'(net "{net}")' + (f' (pintype "{pintype}")' if pintype else '') + ')')


def fp(ref, fpid, u, v, *pads, crt=(1.0, 0.5), side='top'):
    b = 'B' if side == 'bot' else 'F'
    w, h = crt
    return (f'\t(footprint "{fpid}" (layer "{b}.Cu") (at {xy(u, v)} 0)\n'
            f'\t\t(property "Reference" "{ref}" (at 0 -1 0) (layer "{b}.SilkS"))\n'
            f'\t\t(attr smd)\n\t\t(fp_rect (start {-w} {-h}) (end {w} {h}) (layer "{b}.CrtYd"))\n'
            + ''.join(f'\t\t{p}\n' for p in pads) + '\t)\n')


def board(*items, layers=TWO, size=(40, 25)):
    ids = {'F.Cu': 0, 'B.Cu': 2, 'In1.Cu': 4, 'In2.Cu': 6}
    ly = ' '.join(f'({ids[n]} "{n}" signal)' for n in layers)
    return ('(kicad_pcb\n\t(version 20250114)\n\t(general (thickness 1.6))\n'
            f'\t(layers {ly})\n'
            f'\t(gr_rect (start {xy(0, 0)}) (end {xy(*size)}) (layer "Edge.Cuts"))\n'
            + ''.join(items) + ')\n')


def context(tmp_path, text, netclasses=(), intent=''):
    """A Context on project p/ holding the board `text`, net classes (dicts) in the project
    file, and what their nets carry (kind, current) in [intent.nets], with more of `intent`."""
    project.init(tmp_path / 'p', 'p')
    root = tmp_path / 'p'
    (root / 'p.kicad_pcb').write_text(text)
    classes = [dict(c) for c in netclasses]
    with open(root / project.CONFIG, 'a') as f:
        f.write(net_intent(classes) + intent)
    pro = root / 'p.kicad_pro'
    d = json.loads(pro.read_text()) if pro.exists() else {}
    merge_netclasses(d, [NetClass(**c) for c in classes])
    pro.write_text(json.dumps(d))
    ctx = checks.Context(project.load(root))
    ctx.__dict__['rails'] = set()
    ctx.__dict__['drc'] = {}
    return ctx


def messages(found):
    return [f[1] for f in found]


def has(found, text):
    return any(text in m for m in messages(found))


POWER = {'name': 'Power', 'kind': 'power', 'current': 2.5, 'track_width': 1.1,
         'nets': ['+5V']}


# ------------------------------------------------------------------ the model
def test_copper_reads_and_joins():
    text = board(
        fp('U1', 'P:U', 10, 10, pad('1', '+3V3', 0, 0)),
        fp('C1', 'P:C', 20, 10, pad('1', '+3V3', 0, 0)),
        track([(10, 10), (12, 10)], '+3V3'), via((12, 10), '+3V3'),
        track([(12, 10), (18, 10)], '+3V3', layer='B.Cu'), via((18, 10), '+3V3'),
        track([(18, 10), (20, 10)], '+3V3'),
        zone('GND', 'B.Cu', box(0, 0, 40, 25), fills=[box(0, 0, 40, 25).difference(
            box(5, 8, 25, 12))]),
        layers=FOUR)
    cu = Copper(parse(text))
    assert cu.layers == list(FOUR) and cu.thickness == 1.6
    assert cu.nets == ['+3V3', 'GND']
    assert cu.vias[0].layers == FOUR                      # a through via spans every layer
    g = cu.net('+3V3')
    assert len(g.islands()) == 1
    cost, path = g.path(g.pad_nodes('U1'), g.pad_nodes('C1'))
    assert cost == pytest.approx(10.0)
    assert [k[0] for k in path] == ['p', 't', 'v', 't', 'v', 't', 'p']
    assert g.path(g.pad_nodes('U1'), g.pad_nodes('C1'), allowed=lambda k: k[0] != 'v') is None
    vias = list(g.vias())
    assert not g.joined(g.pad_nodes('U1'), g.pad_nodes('C1'), without=vias[:1])
    hole = cu.fills[0].geom                    # a fill with a hole in it reads as one
    assert hole.is_valid and hole.area == pytest.approx(1000 - 80)


def test_current():
    assert current.track_width(1.0) == pytest.approx(0.30, abs=0.01)
    assert current.track_width(3.0) == pytest.approx(1.37, abs=0.01)
    assert current.track_width(1.0, inner=True) > 2 * current.track_width(1.0)
    assert current.track_width(1.0, oz=2) == pytest.approx(current.track_width(1.0) / 2)
    assert current.vias_for(0.05) == current.vias_for(1.0) == 1 and current.vias_for(2.5) == 3
    assert current.vias_for(2.5, drill=0.6) == 2
    assert current.track_resistance(100, 0.2) == pytest.approx(0.2457, abs=1e-3)
    assert [current.rail_voltage(n) for n in ('/pwr/+3V3', '5V', '+1.8V', 'VCC_1V2', '-12V',
                                             'VIN', 'GND')] == [3.3, 5, 1.8, 1.2, 12, None, None]


def test_net_table(tmp_path):
    ctx = context(tmp_path, board(track([(1, 1), (5, 1), (5, 4)], '+5V', 1.1),
                                  via((5, 4), 'SIG'), track([(5, 4), (9, 4)], 'SIG')),
                  netclasses=[POWER])
    rows = {r['net']: r for r in net_table(str(ctx.p.board))}
    assert rows['+5V']['cls'] == 'Power' and rows['+5V']['length'] == 7.0
    assert rows['SIG'] == dict(net='SIG', cls='Default', layers=['F.Cu'], length=4.0, vias=1,
                               width_min=0.25, width_max=0.25, zones=0)
    assert [r['net'] for r in net_table(str(ctx.p.board), ['S*'])] == ['SIG']


def test_chamfer():
    assert chamfer([(0, 0), (5, 0), (5, 5)], 1.0) == [(0, 0), (4, 0), (5, 1), (5, 5)]
    assert chamfer([(0, 0), (5, 0), (5, 5)], 1.0, clear=lambda a, b: False) == \
        [(0, 0), (5, 0), (5, 5)]
    assert chamfer([(0, 0), (5, 0), (8, 3)], 1.0) == [(0, 0), (5, 0), (8, 3)]   # 45: kept
    # a short leg limits the cut, so that a pad's stub keeps most of its length
    assert chamfer([(0, 0), (1, 0), (1, 5)], 1.0) == [(0, 0), (0.55, 0), (1, 0.45), (1, 5)]


# ------------------------------------------------------------------ R0, R1
def test_net_classes(tmp_path):
    text = board(fp('U1', 'P:U', 10, 10, pad('1', 'SW', 0, 0), pad('2', '+5V', 1, 0),
                    pad('3', 'PWR', 2, 0)))
    ctx = context(tmp_path / 'a', text, netclasses=[
        dict(POWER, current=3.0, track_width=0.4),
        {'name': 'Rail', 'kind': 'power', 'nets': ['PWR']}])
    found = checks.net_classes(ctx)
    assert has(found, 'switch nodes in the Default class: SW')
    assert has(found, 'net class Power: 0.4 mm tracks for 3 A, IPC-2221 estimate 1.37 mm')
    assert [f[0] for f in found if 'Power' in f[1]] == ['error']
    # a rail with no current stated is not covered in full, whatever its class
    assert 'no current_a in [intent.nets] for PWR' in ctx.intent.incomplete('R3')[0]
    ctx = context(tmp_path / 'b', text, netclasses=[
        POWER, {'name': 'Rail', 'kind': 'power', 'current': 0.1, 'nets': ['PWR']},
        {'name': 'Switch', 'kind': 'switching', 'track_width': 1.0, 'nets': ['SW']}])
    assert checks.net_classes(ctx) == []


def test_ground_plane(tmp_path):
    parts = fp('U1', 'P:U', 10, 10, pad('1', 'GND', 0, 0), pad('2', 'SIG', 1, 0))
    found = checks.ground_plane(context(tmp_path / 'a', board(parts)))
    assert found[0][0] == 'warning' and has(found, 'no GND plane under the board on B.Cu')
    empty = zone('GND', 'B.Cu', box(0, 0, 40, 25), fills=[])
    findings = checks.ground_plane(context(tmp_path / 'empty', board(parts, empty)))
    assert findings[0][0] == 'error' and has(findings, 'no saved fill')
    half = zone('GND', 'B.Cu', box(0, 0, 20, 25))
    assert has(checks.ground_plane(context(tmp_path / 'b', board(parts, half))), 'cover 50%')
    full = zone('GND', 'B.Cu', box(0, 0, 40, 25))
    assert checks.ground_plane(context(tmp_path / 'c', board(parts, full))) == []
    ctx = context(tmp_path / 'top', board(parts))
    ctx.cfg.fab.sides = 'top'                 # a single-sided board: no plane layer
    with pytest.raises(checks.Skip):
        checks.ground_plane(ctx)
    four = board(parts, zone('GND', 'In1.Cu', box(0, 0, 40, 25)),
                 zone('+5V', 'In1.Cu', box(30, 0, 40, 25)),
                 seg((1, 1), (5, 1), 'SIG', layer='In1.Cu'),
                 fp('U2', 'P:U', 20, 10, pad('1', 'AGND', 0, 0)), layers=FOUR)
    found = messages(checks.ground_plane(context(tmp_path / 'd', four)))
    assert found == ['2 ground nets (AGND, GND): verify the return path in each domain. '
                     'Preserve intentional isolation',
                     'In1.Cu holds zones of +5V: check for splits under fast traces',
                     'tracks on the ground plane layer In1.Cu (SIG): route on the other layers '
                     'and keep the plane whole']


# ------------------------------------------------------------------ R2
def decap(*copper):
    """U1 pin 1 (+3V3) at (10, 10), C1 pads +3V3 (12, 10) and GND (13, 10)."""
    return board(fp('U1', 'P:U', 10, 10, pad('1', '+3V3', 0, 0)),
                 fp('C1', 'P:C', 12.5, 10, pad('1', '+3V3', -0.5, 0), pad('2', 'GND', 0.5, 0)),
                 *copper)


def test_decoupling(tmp_path):
    ok = checks.decoupling(context(tmp_path / 'a', decap(
        track([(10, 10), (12, 10)], '+3V3'), via((13, 11), 'GND'))))
    assert ok == []
    found = messages(checks.decoupling(context(tmp_path / 'b', decap(
        track([(10, 10), (10, 11.5)], '+3V3'), via((10, 11.5), '+3V3'),
        track([(10, 11.5), (12, 11.5)], '+3V3', layer='B.Cu'), via((12, 11.5), '+3V3'),
        track([(12, 11.5), (12, 10)], '+3V3')))))
    assert found == [
        'C1 reaches U1 pad 1 (+3V3) only through a via: pin to capacitor on one layer, its '
        'ground via after it, never a via between',
        'C1: no ground via within 1 mm of its ground pad: one right at the pad, so the loop '
        'closes there']
    found = messages(checks.decoupling(context(tmp_path / 'c', decap(
        track([(10, 10), (10, 14), (12, 14), (12, 10)], '+3V3'), via((13, 11), 'GND')))))
    assert found == ['C1: 9.4 mm of track to U1 pad 1 (+3V3), more than 2.1 mm: straight '
                     'from the pad to the pin, as wide as the pad allows']


def test_decoupling_serves_supply_pins(tmp_path):
    """When the pads hold pin types, a capacitor at an IC's signal input (a filter) is no
    decoupling capacitor."""
    text = board(fp('U1', 'P:U', 10, 10, pad('1', 'SENSE', 0, 0, pintype='input')),
                 fp('C1', 'P:C', 12.5, 10, pad('1', 'SENSE', -0.5, 0),
                    pad('2', 'GND', 0.5, 0)),
                 track([(10, 10), (10, 14), (12, 14), (12, 10)], 'SENSE'))
    with pytest.raises(checks.Skip):
        checks.decoupling(context(tmp_path, text))


def test_switch_nodes(tmp_path):
    text = board(
        fp('U1', 'P:U', 10, 10, pad('1', 'SW', 0, 0, 1, 1), pad('2', 'FB', 0, 3)),
        fp('L1', 'P:L', 14, 10, pad('1', 'SW', -1, 0, 1, 1), pad('2', '+5V', 1, 0, 1, 1),
           crt=(2.0, 1.5)),
        track([(10, 10), (13, 10)], 'SW', 1.0), via((11, 11), 'SW'),
        track([(11.5, 8), (11.5, 12)], 'SIG', layer='B.Cu'),
        track([(10, 13), (14, 13), (14, 11.2)], 'FB'),
        zone('GND', 'B.Cu', box(0, 0, 40, 25)))
    found = checks.switch_nodes(context(tmp_path, text))
    assert has(found, 'switch node SW: 1 vias')
    assert has(found, 'SIG on B.Cu runs next to switch node SW on F.Cu')
    assert not has(found, 'GND on B.Cu')                  # ground may lie next to it
    assert has(found, 'feedback FB runs over the inductor or within 1 mm of the switch node')
    assert [f[0] for f in found if 'mm2 of copper on' in f[1]] == ['info', 'info']


def test_clocks(tmp_path):
    text = board(
        fp('U1', 'P:U', 10, 10, pad('1', 'XIN', 0, 0), pad('2', 'XOUT', 0, 1)),
        fp('Y1', 'Crystal:Crystal_SMD_2012', 14, 10, pad('1', 'XIN', -0.7, 0),
           pad('2', 'XOUT', 0.7, 0), crt=(1.2, 0.8)),
        track([(10, 10), (11, 10)], 'XIN'), via((11, 10), 'XIN'),
        track([(11, 10), (13.3, 10)], 'XIN', layer='B.Cu'),
        track([(10, 11), (14.7, 11), (14.7, 10)], 'XOUT'),
        track([(14, 5), (14, 15)], 'SIG', layer='B.Cu'),
        track([(20, 2), (30, 2)], 'MCU_CLK'), track([(20, 2.5), (30, 2.5)], 'DATA'))
    found = messages(checks.clocks(context(tmp_path, text)))
    assert 'Y1: XIN has 1 vias: crystal traces stay on the IC\'s layer, short, with no vias' \
        in found
    assert 'SIG runs under Y1: nothing but ground under a crystal' in found
    assert any(m.startswith('MCU_CLK runs within two track widths of DATA for 10.0 mm')
               for m in found)
    assert not any('DATA runs' in m for m in found)       # DATA is no clock
    # on four layers, the plane on layer 2 shields what runs on layers 3 and 4
    four = text.replace('(layers (0 "F.Cu" signal) (2 "B.Cu" signal))',
                        '(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) '
                        '(2 "B.Cu" signal))')
    found = messages(checks.clocks(context(tmp_path / 'four', four)))
    assert not any('under Y1' in m for m in found)


def test_clocks_leave_a_crystal_its_two_lines(tmp_path):
    """XIN, XOUT and XTAL behind the drive resistor run side by side; a stranger beside them
    is still told, and two clocks side by side are told once."""
    text = board(
        fp('Y1', 'Crystal:Crystal_SMD_2012', 14, 10, pad('1', 'XIN', -0.7, 0),
           pad('2', 'XTAL', 0.7, 0), crt=(1.2, 0.8)),
        fp('R5', 'P:R', 18, 10, pad('1', 'XTAL', 0, 0), pad('2', 'XOUT', 1, 0)),
        track([(2, 4), (12, 4)], 'XIN'), track([(2, 4.5), (12, 4.5)], 'XOUT'),
        track([(2, 5), (12, 5)], 'SIG'),
        track([(20, 2), (30, 2)], 'A_CLK'), track([(20, 2.5), (30, 2.5)], 'B_CLK'))
    clock = {'name': 'Clock', 'kind': 'clock', 'nets': ['XIN', 'XOUT', 'XTAL', 'A_CLK', 'B_CLK']}
    near = [m.split(' for ')[0] for m in messages(checks.clocks(
        context(tmp_path, text, netclasses=[clock]))) if 'two track widths' in m]
    assert near == ['A_CLK runs within two track widths of B_CLK',
                    'XOUT runs within two track widths of SIG']


# ------------------------------------------------------------------ R3
def rail(*copper, size=(40, 25)):
    """J1 pin 1 (+5V, through hole) the source at (2, 10); U2 pin 1 the load at (30, 10);
    C1 a capacitor on the rail."""
    return board(fp('J1', 'P:J', 2, 10, pad('1', '+5V', 0, 0, 1.7, layer='*')),
                 fp('U2', 'P:U', 30, 10, pad('1', '+5V', 0, 0, 1.2, 1.2)),
                 fp('C1', 'P:C', 30, 13, pad('1', '+5V', 0, 0)), *copper, size=size)


def test_power_widths(tmp_path):
    wide = track([(2, 10), (30, 10)], '+5V', 1.1)
    assert checks.power_widths(context(tmp_path / 'a', rail(wide, zone(
        '+5V', 'F.Cu', box(2, 8, 30, 12))), netclasses=[POWER])) == []
    found = checks.power_widths(context(tmp_path / 'b', rail(
        track([(2, 10), (20, 10)], '+5V', 1.1), track([(20, 10), (30, 10)], '+5V', 0.3)),
        netclasses=[POWER]))
    assert messages(found) == [
        '+5V (Power, 2.5 A): 1 track narrower than IPC-2221 estimates on its layer, e.g. 0.3 mm on '
        'F.Cu at (20.00, 10.00), where 1.06 mm carries it: widen them (a neck-down to a pad '
        "stays inside its part's courtyard), or give the parts they feed their own current in "
        '[intent.loads]',
        '+5V carries 2.5 A on a two-layer board: a pour on the top, not a track']
    # into the courtyard of a part whose pad is narrower: a neck-down
    neck = fp('U3', 'P:U', 20, 15, pad('1', '+5V', 0, 0, 0.3, 0.3), crt=(1.5, 1.5))
    found = checks.power_widths(context(tmp_path / 'c', rail(
        wide, neck, track([(20, 10), (20, 14)], '+5V', 1.1), track([(20, 14), (20, 15)],
                                                                   '+5V', 0.3)),
        netclasses=[POWER]))
    assert not has(found, 'narrower than IPC-2221')
    with pytest.raises(checks.Skip):
        checks.power_widths(context(tmp_path / 'd', rail(wide)))


def test_power_widths_leave_light_branches(tmp_path):
    """A branch that ends only at resistors, capacitors or test points (a feedback
    divider, a pull-up, C1, a probe pad) carries their current, not the rail's: it may be
    thin.  A resistor whose other pad is on another rated net (a shunt) carries the rail's
    current: its branch is held to the width, as is one to an IC (a load)."""
    wide = track([(2, 10), (30, 10)], '+5V', 1.1)
    divider = [fp('R5', 'P:R', 20, 16, pad('1', '+5V', 0, 0), pad('2', 'FB', 1, 0)),
               fp('TP1', 'P:TP', 12, 16, pad('1', '+5V', 0, 0, 1.0, 1.0)),
               track([(20, 10), (20, 13), (20, 16)], '+5V', 0.2),     # to R5 only
               track([(12, 10), (12, 16)], '+5V', 0.2),               # to TP1 only
               track([(30, 10), (30, 13)], '+5V', 0.2)]               # to C1 only
    found = checks.power_widths(context(tmp_path / 'a', rail(wide, *divider),
                                        netclasses=[POWER]))
    assert not has(found, 'narrower than IPC-2221'), found
    shunt = dict(POWER, name='Out', nets=['+5V_OUT'])
    found = checks.power_widths(context(tmp_path / 'b', rail(
        wide, fp('R6', 'P:R', 20, 16, pad('1', '+5V', 0, 0), pad('2', '+5V_OUT', 1, 0)),
        track([(20, 10), (20, 16)], '+5V', 0.3)), netclasses=[POWER, shunt]))
    assert has(found, '+5V (Power, 2.5 A): 1 track narrower')
    found = checks.power_widths(context(tmp_path / 'c', rail(
        wide, fp('U3', 'P:U', 20, 16, pad('1', '+5V', 0, 0, 1.2, 1.2)),
        track([(20, 10), (20, 16)], '+5V', 0.3)), netclasses=[POWER]))
    assert has(found, '+5V (Power, 2.5 A): 1 track narrower')


def test_power_widths_of_a_poured_net_are_its_branches(tmp_path):
    """A net whose current runs in a pour says what its tracks carry (`branch_a`): they and
    the class are held to that, and the report asks for a load case to solve the pour for.  Without
    the pour the tracks carry it all."""
    pour = zone('+5V', 'F.Cu', box(1, 8, 32, 12))
    sense = [fp('U3', 'P:U', 20, 16, pad('1', '+5V', 0, 0, 1.2, 1.2)),
             track([(20, 11), (20, 16)], '+5V', 0.2)]
    thin = {'name': 'Power', 'track_width': 0.2, 'nets': ['+5V']}
    says = '[intent.nets."+5V"]\nkind = "power"\ncurrent_a = 40\n'
    ctx = context(tmp_path / 'a', rail(pour, *sense), netclasses=[thin],
                  intent=says + 'branch_a = 0.3\n')
    assert checks.net_classes(ctx) == []
    found = checks.power_widths(ctx)
    assert [f[0] for f in found if 'narrower' in f[1]] == []
    assert [f[0] for f in found if 'nothing measures the pours' in f[1]] == ['warning']
    assert has(found, '+5V: 40 A runs in its pours, 0.3 A at most in its tracks')
    # a branch that carries more than its track can
    ctx = context(tmp_path / 'b', rail(pour, *sense), netclasses=[thin],
                  intent=says + 'branch_a = 3\n')
    assert has(checks.net_classes(ctx), 'net class Power: 0.2 mm tracks for 3 A')
    assert has(checks.power_widths(ctx), '+5V (Power, 3 A): 1 track narrower')
    # no pour, or one that is not filled: the whole current is in the tracks
    for name, copper in (('c', ()), ('d', (zone('+5V', 'F.Cu', box(1, 8, 32, 12), fills=[]),))):
        ctx = context(tmp_path / name, rail(track([(2, 10), (30, 10)], '+5V', 0.2), *copper),
                      netclasses=[thin], intent=says + 'branch_a = 0.3\n')
        assert has(checks.net_classes(ctx), 'net class Power: 0.2 mm tracks for 40 A')
        assert has(checks.power_widths(ctx), '+5V (Power, 40 A): 1 track narrower')


def test_power_widths_beside_a_pour(tmp_path):
    """A thin track between copper that a pour or wide tracks join anyway carries next to
    nothing.  Two thin tracks side by side don't make up for each other."""
    def thin(name, *copper, **kw):
        found = checks.power_widths(context(tmp_path / name, rail(*copper),
                                            netclasses=[POWER], **kw))
        return [m for m in messages(found) if 'narrower than IPC-2221' in m]
    wide = track([(2, 10), (30, 10)], '+5V', 1.1)
    loop = track([(10, 10), (10, 16), (25, 16), (25, 10)], '+5V', 0.2)
    assert thin('track', wide, loop) == []
    assert thin('pour', zone('+5V', 'F.Cu', box(2, 8, 30, 12)), loop) == []
    halves = [zone('+5V', 'F.Cu', box(2, 8, 14, 12)), zone('+5V', 'F.Cu', box(18, 8, 30, 12))]
    bridges = [track([(12, v), (20, v)], '+5V', 0.3) for v in (9, 11)]
    assert '2 tracks narrower' in thin('halves', *halves, *bridges)[0]
    # a regulator's tab feeds the rail, and its output pin joins it by a thin track only
    pins = [fp('U5', 'P:U', 10, 14, pad('2', '+5V', 0, -4, 1.2, 1.2, pintype='power_out'),
               pad('2', '+5V', 0, 2, 1.2, 1.2, pintype='power_out')),
            track([(10, 10), (10, 16)], '+5V', 0.15)]
    assert '1 track narrower' in thin('pin', wide, *pins)[0]
    # J1 passes the rail on to J2: no other load, and the track between them carries it
    through = [fp(f'J{n}', 'P:J', u, 10, pad('1', '+5V', 0, 0, 1.7, layer='*'))
               for n, u in ((1, 2), (2, 30))]
    for w, told in ((0.3, True), (1.1, False)):
        found = checks.power_widths(context(tmp_path / f'through{w}', board(
            *through, track([(2, 10), (30, 10)], '+5V', w)), netclasses=[POWER]))
        assert has(found, '1 track narrower') == told
    # J1 and J2 may each feed the rail alone: J2's thin track has to carry it then
    second = [fp('J2', 'P:J', 20, 18, pad('1', '+5V', 0, 0, 1.7, layer='*')),
              track([(20, 10), (20, 18)], '+5V', 0.3)]
    assert '1 track narrower' in thin('second', wide, *second)[0]
    assert thin('header', wide, *second, intent='[intent.loads]\nJ2 = 0.1\n') == []


def test_power_widths_of_a_poured_net_with_declared_loads(tmp_path):
    """`branch_a` is the most that a track of a poured net carries, and [intent.loads] what the
    parts behind one draw: the smaller of the two holds."""
    pour = zone('+5V', 'F.Cu', box(1, 8, 32, 12))
    sense = [fp('U3', 'P:U', 20, 16, pad('1', '+5V', 0, 0, 1.2, 1.2)),
             track([(20, 11), (20, 16)], '+5V', 0.2)]
    says = '[intent.nets."+5V"]\nkind = "power"\ncurrent_a = 40\nbranch_a = 3\n'
    thin = {'name': 'Power', 'track_width': 1.5, 'nets': ['+5V']}
    for name, draws, told in (('all', '', 'carries it'), ('some', '\n[intent.loads]\nU3 = 2\n',
                              'carries its 2 A'), ('little', '\n[intent.loads]\nU3 = 0.1\n', None)):
        found = checks.power_widths(context(tmp_path / name, rail(pour, *sense),
                                            netclasses=[thin], intent=says + draws))
        assert has(found, 'narrower') == bool(told) and (not told or has(found, told)), found


def test_power_widths_take_the_declared_loads(tmp_path):
    """A track that alone feeds parts of [intent.loads] is held to what they draw together;
    one part left out, and it is the whole rail's."""
    wide = track([(2, 10), (30, 10)], '+5V', 1.1)
    branch = [fp('U3', 'P:U', 20, 16, pad('1', '+5V', 0, 0, 1.2, 1.2)),
              fp('U4', 'P:U', 20, 20, pad('1', '+5V', 0, 0, 1.2, 1.2)),
              track([(20, 10), (20, 16), (20, 20)], '+5V', 0.2)]

    def thin(name, loads):
        ctx = context(tmp_path / name, rail(wide, *branch), netclasses=[POWER],
                      intent=f'[intent.loads]\n{loads}\n')
        return [m for m in messages(checks.power_widths(ctx)) if 'narrower than IPC-2221' in m]
    assert thin('small', 'U3 = 0.05\nU4 = 0.1') == []
    assert "carries its 1.2 A: widen" in thin('sum', 'U3 = 0.6\nU4 = 0.6')[0]
    assert '1.06 mm carries it: widen' in thin('one', 'U3 = 0.05')[0]
    ctx = context(tmp_path / 'gone', rail(wide), netclasses=[POWER],
                  intent='[intent.loads]\nU9 = 0.05\n')
    assert any('U9 (intent.loads) is missing' in r for r in ctx.intent.incomplete('R3'))


def test_power_paths(tmp_path):
    def via_row(n):
        return [via((10, 10 + 0.9 * k), '+5V') for k in range(n)]
    one = [track([(2, 10), (10, 10)], '+5V', 1.1, 'B.Cu'), *via_row(1),
           track([(10, 10), (30, 10)], '+5V', 1.1), track([(30, 10), (30, 13)], '+5V', 1.1)]
    found = checks.power_paths(context(tmp_path / 'a', rail(*one), netclasses=[POWER]))
    assert messages(found)[0] == ('+5V: 1 via at (10.00, 10.00) carries all of its 2.5 A '
                                  "(1.0 A each): 3 side by side, across the current's way")
    assert found[0][0] == 'error'
    assert messages(found)[1].startswith('+5V: ') and 'drop' in messages(found)[1]
    three = [track([(2, 10), (10, 10), (10, 11.8)], '+5V', 1.1, 'B.Cu'), *via_row(3),
             track([(10, 10), (30, 10)], '+5V', 1.1), track([(10, 10), (10, 11.8)], '+5V', 1.1)]
    found = checks.power_paths(context(tmp_path / 'b', rail(*three), netclasses=[POWER]))
    assert [f[0] for f in found] == ['info']
    # one via: enough for 50 mA, worth a spare at 0.8 A, too few above what it carries
    for amps, severity in ((0.05, []), (0.8, ['warning']), (1.2, ['error'])):
        found = checks.power_paths(context(tmp_path / f'one{amps}', rail(*one),
                                           netclasses=[dict(POWER, current=amps)]))
        assert [f[0] for f in found if 'via' in f[1]] == severity, found
    # a long thin rail: the drop at the class's full current
    thin = dict(POWER, current=1.0, track_width=0.2)
    far = rail(track([(2, 10), (2, 20), (100, 20), (100, 10), (30, 10)], '+5V', 0.2),
               size=(110, 25))
    found = checks.power_paths(context(tmp_path / 'c', far, netclasses=[thin]))
    drop = current.track_resistance(10 + 98 + 10 + 70, 0.2)      # V at 1 A
    assert found == [('warning', f'+5V: {drop * 1000:.0f} mV drop ({drop / 5:.1%} of 5 V) from '
                      'J1 pad 1 to U2 pad 1 at 1 A, more than 2%: widen it, or make it a '
                      'pour', '+5V')]


def test_power_paths_source_is_the_inductor(tmp_path):
    """With no power_out pin, a rail's source is its end of an inductor or ferrite in series
    (a switching regulator's output), not a connector on it (a header that only takes the
    rail out): the drop is measured from L1, so the far header is a load."""
    text = board(fp('L1', 'P:L', 2, 10, pad('1', 'SW', -1, 0, 1.2, 1.2),
                    pad('2', '+5V', 1, 0, 1.2, 1.2)),
                 fp('U2', 'P:U', 30, 10, pad('1', '+5V', 0, 0, 1.2, 1.2)),
                 fp('J1', 'P:J', 40, 10, pad('1', '+5V', 0, 0, 1.7, layer='*')),
                 track([(3, 10), (30, 10), (40, 10)], '+5V', 1.1), size=(45, 25))
    found = messages(checks.power_paths(context(tmp_path, text, netclasses=[POWER])))
    assert len(found) == 1 and 'from L1 pad 2 to J1 pad 1' in found[0], found


def test_power_paths_source_is_a_series_fet(tmp_path):
    """A rail that only a FET feeds (a soft start) starts at it, where the FET's other side is a
    rail with a current too.  The rail before it still starts at its connector, and a FET to a
    net without a current is no source."""
    text = board(fp('J1', 'P:J', 2, 10, pad('1', '+5V', 0, 0, 1.7, layer='*')),
                 fp('Q1', 'P:Q', 10, 10, pad('1', '+5V', -1, 0, 1.2, 1.2),
                    pad('2', 'VM', 1, 0, 1.2, 1.2), pad('3', 'GATE', 0, 2, 1.2, 1.2)),
                 fp('U2', 'P:U', 30, 10, pad('1', 'VM', 0, 0, 1.2, 1.2)),
                 track([(2, 10), (9, 10)], '+5V', 1.1), track([(11, 10), (30, 10)], 'VM', 1.1),
                 size=(45, 25))
    both = dict(POWER, nets=['+5V', 'VM'])
    found = messages(checks.power_paths(context(tmp_path / 'a', text, netclasses=[both])))
    assert len(found) == 2 and 'from J1 pad 1 to Q1 pad 1' in found[0], found
    assert 'from Q1 pad 2 to U2 pad 1' in found[1], found
    found = messages(checks.power_paths(context(tmp_path / 'b', text, netclasses=[
        dict(POWER, nets=['VM'])])))
    assert len(found) == 1 and 'VM: no source' in found[0], found


def test_power_paths_source_is_a_shunt(tmp_path):
    """A poured rail starts at the current shunt that feeds it, in the pour, not at the small
    connector on a branch of its tracks; the rail before the shunt still starts at its own
    connector.  The two vias of the branch don't carry the rail's current."""
    text = board(fp('J1', 'P:J', 2, 10, pad('1', 'BATT', 0, 0, 1.7, layer='*')),
                 fp('R1', 'P:R', 8, 10, pad('1', 'BATT', -2, 0, 1.5, 3),
                    pad('2', 'VBAT', 2, 0, 1.5, 3)),
                 fp('U2', 'P:U', 20, 10, pad('1', 'VBAT', 0, 0, 1.2, 1.2)),
                 fp('J2', 'P:J', 40, 10, pad('1', 'VBAT', 0, 0, 0.6, 1.5)),
                 zone('BATT', 'F.Cu', box(1, 8, 7, 12)), zone('VBAT', 'F.Cu', box(9, 8, 28, 12)),
                 via((27, 10), 'VBAT'), track([(27, 10), (36, 10)], 'VBAT', 0.3, 'B.Cu'),
                 via((36, 10), 'VBAT'), track([(36, 10), (40, 10)], 'VBAT', 0.3), size=(45, 25))
    says = ''.join(f'[intent.nets."{n}"]\nkind = "power"\ncurrent_a = 80\nbranch_a = 0.5\n'
                   for n in ('BATT', 'VBAT'))
    found = checks.power_paths(context(tmp_path, text, intent=says))
    assert [f[0] for f in found] == ['info', 'info'], found
    said = messages(found)
    assert 'from J1 pad 1 to R1 pad 1' in said[0], said
    assert 'from R1 pad 2 to J2 pad 1 at 0.5 A' in said[1], said


def test_power_paths_leave_light_parts(tmp_path):
    """A feedback divider's top (a resistor with its other pad on no rated net) draws no
    load current: the drop is measured to the farthest load, not to it, however far."""
    text = rail(track([(2, 10), (30, 10)], '+5V', 1.1),
                fp('R5', 'P:R', 30, 22, pad('1', '+5V', 0, 0), pad('2', 'FB', 1, 0)),
                track([(30, 10), (30, 22)], '+5V', 0.2))
    found = messages(checks.power_paths(context(tmp_path, text, netclasses=[POWER])))
    assert len(found) == 1 and 'to U2 pad 1' in found[0], found


# ------------------------------------------------------------------ R4
def shapes(tmp_path, *items, intent='', **kw):
    return checks.track_shapes(context(tmp_path, board(*items), intent=intent, **kw))


def test_tracks_run_on_eight_directions(tmp_path):
    found = shapes(tmp_path / 'a', track([(5, 5), (10, 6), (14, 6)], 'SIG'),
                   seg((5, 10), (9, 14), 'OK'))
    assert found == [('error', '1 track at an odd angle (SIG), e.g. SIG on F.Cu at (5.00, 5.00) '
                      '(168.7 degrees): tracks run horizontally, vertically or at 45 degrees '
                      '(kh pcb straighten)', '', True)]
    # what rounding leaves is no angle
    assert shapes(tmp_path / 'b', seg((5, 5), (25, 5.004), 'SIG')) == []
    # the pads of a turned part are left along them
    turned = fp('U1', 'P:U', 20, 10, pad('1', 'SIG', 0, 0)).replace(
        '(at 0 0)', '(at 0 0 20)').replace(') 0)', ') 20)', 1)
    a = math.radians(20)
    out = (20 + 2 * math.cos(a), 10 - 2 * math.sin(a))
    assert shapes(tmp_path / 'c', turned, seg((20, 10), out, 'SIG')) == []


def test_tracks_turn_by_45_or_90_degrees(tmp_path):
    parts = fp('R1', 'P:R', 5, 5, pad('1', 'SIG', 0, 0))
    bent = lambda *pts: (parts, track(pts, 'SIG'))
    assert shapes(tmp_path / 'a', *bent((5, 5), (10, 5), (10, 10), (14, 14))) == []
    found = shapes(tmp_path / 'b', *bent((5, 5), (10, 5), (7, 8), (7, 14)))
    assert messages(found) == ['1 bend sharper than 90 degrees (SIG), e.g. SIG on F.Cu at '
                               '(10.00, 5.00): tracks turn by 45 or 90 degrees (kh pcb '
                               'straighten)']
    # a bend inside a pad is none, nor are tracks that lie on each other
    assert shapes(tmp_path / 'c', *bent((9, 9), (5, 5), (9, 5))) == []
    assert shapes(tmp_path / 'd', *bent((9, 5), (14, 5), (9, 5))) == []


def arc(a, mid, b, net):
    return (f'\t(arc (start {xy(*a)}) (mid {xy(*mid)}) (end {xy(*b)}) (width 0.25) '
            f'(layer "F.Cu") (net "{net}"))\n')


def test_arcs_round_a_bend(tmp_path):
    r = 2 - 2 * math.sqrt(0.5)
    good = (seg((5, 5), (10, 5), 'SIG'), arc((10, 5), (12 - r, 5 + r), (12, 7), 'SIG'),
            seg((12, 7), (12, 12), 'SIG'))
    assert shapes(tmp_path / 'a', *good) == []
    a = math.radians(30)                                    # a third of a quarter turn
    end, mid = ((10 + 4 * math.sin(x), 5 + 4 - 4 * math.cos(x)) for x in (a, a / 2))
    found = shapes(tmp_path / 'b', good[0], arc((10, 5), mid, end, 'SIG'))
    assert messages(found) == ['1 track at an odd angle (SIG), e.g. SIG on F.Cu at (10.00, 5.00) '
                               '(an arc): tracks run horizontally, vertically or at 45 degrees '
                               '(kh pcb straighten)']


JOG = [(3, 5), (8, 5), (9, 6), (12, 6), (13, 5), (20, 5)]


def test_bends_to_spare(tmp_path):
    found = shapes(tmp_path / 'a', track(JOG, 'SIG'))
    assert messages(found) == ['1 line of tracks with bends to spare (SIG), e.g. SIG on F.Cu from '
                               '(3.00, 5.00) to (20.00, 5.00): 4 bends where a straight track '
                               'fits (kh pcb straighten)']
    assert found[0][0] == 'error'
    # a wide step needs its two bends, a corner cut in two is as good as a square one
    assert shapes(tmp_path / 'b', track([(3, 5), (8, 5), (12, 9), (20, 9)], 'SIG')) == []
    assert shapes(tmp_path / 'c', track([(3, 5), (8, 5), (9, 6), (9, 12)], 'SIG')) == []
    # stairs become one
    found = shapes(tmp_path / 'd', track([(3, 5), (8, 5), (9, 6), (10, 6), (11, 7), (20, 7)],
                                         'SIG'))
    assert 'from (3.00, 5.00) to (20.00, 7.00): 4 bends where 2 would do, by (' in found[0][1]


@pytest.mark.parametrize('what, there', [
    ('a pad', fp('C1', 'P:C', 10.5, 5, pad('1', 'GND', 0, 0))),
    ('a track below its clearance', seg((10.5, 4.5), (10.5, 4.66), 'X')),
    ('a via of a third net', via((10.5, 5), 'X')),
    ('a hole without copper', fp('H1', 'P:H', 10.5, 5, '(pad "" np_thru_hole circle (at 0 0) '
                                 '(size 0.6 0.6) (drill 0.6) (layers "*.Cu" "*.Mask"))')),
    ('a pour', zone('VBUS', 'F.Cu', box(10, 4, 11, 5.4))),
    ('a rule area', '\t(zone (net "") (layer "F.Cu") (name "x") (keepout (tracks not_allowed) '
     '(vias allowed) (pads allowed) (copperpour allowed) (footprints allowed)) (polygon (pts '
     f'(xy {xy(10, 4)}) (xy {xy(11, 4)}) (xy {xy(11, 5.2)}) (xy {xy(10, 5.2)}))))\n'),
])
def test_a_bend_round_something_is_needed(tmp_path, what, there):
    assert shapes(tmp_path, track(JOG, 'SIG'), there) == [], what


def test_a_straighter_way_may_cross_ground_and_its_own_net(tmp_path):
    ground = zone('GND', 'F.Cu', box(0, 0, 40, 25), [box(10, 4, 11, 5.4)])
    below = seg((10.5, 5), (10.5, 9), 'X', layer='B.Cu')
    assert has(shapes(tmp_path, track(JOG, 'SIG'), ground, below), '4 bends where a straight')


def test_bends_kept_by_what_the_file_says(tmp_path):
    """The board's edge, a wider clearance of a net class or of a custom rule."""
    low = [(u, v - 4.4) for u, v in JOG]                    # 0.6 mm from the edge, then 1.6
    assert shapes(tmp_path / 'a', track(low, 'SIG')) == []
    near = seg((10.5, 3), (10.5, 4), 'HV')                  # 0.75 mm from the straight way
    assert shapes(tmp_path / 'b', track(JOG, 'SIG'), near) != []
    assert shapes(tmp_path / 'c', track(JOG, 'SIG'), near, netclasses=[
        {'name': 'HV', 'clearance': 1.0, 'track_width': 0.25, 'nets': ['HV']}]) == []
    ctx = context(tmp_path / 'd', board(track(JOG, 'SIG'), near))
    (tmp_path / 'd' / 'p' / 'p.kicad_dru').write_text(
        '(version 1)\n(rule hv\n\t(condition "A.NetName == \'HV\'")\n'
        '\t(constraint clearance (min 1mm)))\n')
    assert checks.track_shapes(ctx) == []


def test_a_branch_a_pad_and_a_via_end_a_line(tmp_path):
    """What joins a line on its way stays joined: it is straightened up to there only."""
    for k, there in enumerate((seg((10.5, 6), (10.5, 9), 'SIG'),
                               fp('R1', 'P:R', 10.5, 6, pad('1', 'SIG', 0, 0)))):
        assert shapes(tmp_path / str(k), track(JOG, 'SIG'), there) == []
    # a via may be left in any direction, so that each half needs one bend of its two
    found = shapes(tmp_path / 'v', track(JOG, 'SIG'), via((10.5, 6), 'SIG'))
    assert messages(found) == ['2 lines of tracks with bends to spare (SIG), e.g. SIG on F.Cu from '
                               '(3.00, 5.00) to (10.50, 6.00): 2 bends where 1 would do, by '
                               '(9.50, 5.00) (kh pcb straighten)']
    # a via whose centre lies in the track, if beside its centre line, joins it too
    beside = shapes(tmp_path / 'w', track(JOG, 'SIG'), via((10.5, 6.1), 'SIG'))
    assert has(beside, '2 lines of tracks') and not has(beside, 'a straight track')
    assert has(shapes(tmp_path / 'x', track(JOG, 'SIG'), via((10.5, 6.2), 'SIG')), 'a straight')


def test_a_straighter_way_leaves_return_paths_whole(tmp_path):
    """On two layers a bottom track cuts the ground plane: none is asked to go under a clock, and
    a clock is not asked to leave its plane."""
    ground = zone('GND', 'B.Cu', box(0, 0, 40, 25))
    clock = seg((10.5, 3), (10.5, 5.2), 'CLK')              # the straight way passes under it
    low = track(JOG, 'SIG', layer='B.Cu')
    assert shapes(tmp_path / 'a', low, ground, clock) == []
    assert has(shapes(tmp_path / 'b', low, ground, clock.replace('CLK', 'LED')), 'a straight track')
    plane = zone('GND', 'B.Cu', box(0, 0, 40, 25), [box(0, 0, 40, 25) - box(10, 4, 11, 5.3)])
    top = track(JOG, 'CLK')
    assert shapes(tmp_path / 'c', top, plane) == []
    assert has(shapes(tmp_path / 'd', top, ground), 'a straight track')


CLOCK = {'name': 'Clock', 'kind': 'clock', 'track_width': 0.25, 'nets': ['SCK']}


def test_a_straighter_way_keeps_its_distance_from_a_clock(tmp_path):
    """The straight way fits, but runs beside a clock where the bend kept 3W from it."""
    clock = seg((9, 4.4), (12, 4.4), 'SCK')
    assert shapes(tmp_path / 'a', track(JOG, 'SIG'), clock, netclasses=[CLOCK]) == []
    assert has(shapes(tmp_path / 'b', track(JOG, 'SIG'), clock.replace('SCK', 'LED')), 'a straight')
    # and so for a clock that would come beside another net
    led = seg((9, 4.4), (12, 4.4), 'LED')
    assert shapes(tmp_path / 'c', track(JOG, 'SCK'), led, netclasses=[CLOCK]) == []


def test_the_run_beside_a_clock_is_the_whole_of_it(tmp_path):
    """Measured over all pieces of the two tracks, however they are cut."""
    pieces = [(3, 5), (5, 5), (7, 5), (9, 5)]
    for k, clock in enumerate((track(pieces, 'SCK'), seg((3, 5), (9, 5), 'SCK'))):
        ctx = context(tmp_path / str(k), board(clock, track([(u, 5.5) for u, _ in pieces], 'LED')),
                      netclasses=[CLOCK])
        assert has(checks.clocks(ctx), 'SCK runs within two track widths of LED for 6.')


def test_a_straighter_way_enters_a_pad_in_its_middle(tmp_path):
    """One bend fewer would lead across the pad's corner (R6)."""
    parts = fp('U1', 'P:U', 10, 10, pad('1', 'SIG', 0, 0, 2.0, 0.4))
    line = [(10, 10), (12, 10), (13, 11), (13, 13), (14, 14), (18, 14)]
    ctx = context(tmp_path / 'a', board(parts, track(line, 'SIG')))
    from kicad_harness.pcb.straight import lines
    from kicad_harness.rules.routing import spare_bends
    assert [x.bends for x in lines(ctx.copper)] == [4]
    for _, new in spare_bends(ctx):
        laid = track([(u - X0, v - Y0) for u, v in new], 'SIG')
        ctx = context(tmp_path / 'b', board(parts, laid))
    assert not has(checks.copper_cleanup(ctx), 'across its corner')
    assert checks.track_shapes(ctx) == []


def test_a_pour_keeps_the_track_that_feeds_it(tmp_path):
    fed = zone('SIG', 'F.Cu', box(10, 5.6, 11, 9))
    assert shapes(tmp_path, track(JOG, 'SIG'), fed) == []


def test_nets_that_may_bend(tmp_path):
    odd = track([(3, 12), (9, 14), (15, 12)], 'RF_IN')
    assert len(shapes(tmp_path / 'a', odd, track(JOG, 'SIG'))) == 2
    assert shapes(tmp_path / 'b', odd, track(JOG, 'SIG'),
                  intent='[intent.routing]\nany_angle = ["RF_*", "SIG"]\n') == []
    # the two lines of a pair bend together, and a length-tuning pattern on purpose
    pair = track(JOG, 'D_P') + track([(u, v + 0.5) for u, v in JOG], 'D_N')
    assert shapes(tmp_path / 'c', pair) == []
    tuned = track(JOG, 'CK').replace('(net "CK")', '(net "CK") (uuid "u-1")')
    group = '\t(generated (uuid "g") (type tuning_pattern) (name "") (members "u-1"))\n'
    assert shapes(tmp_path / 'd', tuned) != [] and shapes(tmp_path / 'e', tuned, group) == []


def test_signal_routing(tmp_path):
    text = board(
        fp('R1', 'R:R_0603', 20, 20, pad('1', 'A', 0, 0, 0.8, 0.9)),
        via((20, 20), 'A'), via((5, 2), 'B'), via((6, 2), 'B'), via((7, 2), 'B'),
        track([(1, 5), (13, 5)], 'C', layer='B.Cu'),
        track([(1, 8), (4, 8), (6, 10)], 'D', layer='B.Cu'),
        track([(1, 12), (3, 12), (4, 13), (6, 13)], 'E', layer='B.Cu'))
    found = messages(checks.signal_routing(context(tmp_path, text)))
    assert '1 signal net with more than 2 vias: B (3): route them on one layer, dipping only ' \
        'to cross' in found
    assert any(m.startswith('1 via in SMD pads, e.g. in R1 pad 1 at (20.00, 20.00)')
               for m in found)
    assert any(m.startswith('C: 12.0 mm on B.Cu from (1.00, 5.00), more than 10 mm')
               for m in found)
    # two vias that are not in line need one bend
    assert 'E: its jumper on B.Cu at (1.00, 12.00) bends 2 times: once at most' in found
    assert not any(m.startswith('D:') for m in found)


# ------------------------------------------------------------------ R5
def plane(*holes):
    """A GND plane over the bottom, its fill cut by `holes` (shapely polygons)."""
    full = box(0, 0, 40, 25)
    fill = full
    for h in holes:
        fill = fill.difference(h)
    return zone('GND', 'B.Cu', full, fills=[fill])


def test_reference_planes(tmp_path):
    clk = fp('U1', 'P:U', 5, 5, pad('1', 'CLK', 0, 0), pad('2', 'GND', 0, 1))
    line = track([(5, 5), (30, 5)], 'CLK')
    assert checks.reference_planes(context(tmp_path / 'a', board(clk, line, plane()))) == []
    slot = board(clk, line, plane(box(10, 3, 12, 8)))
    found = checks.reference_planes(context(tmp_path / 'b', slot))
    assert found == [('warning', 'CLK (clock, by its name) runs 2.0 mm over no plane on the '
                      'layer next to it, e.g. on F.Cu near (11.00, 5.00): route it over '
                      'unbroken plane, or move what cuts the plane there', 'CLK')]
    # a net that is stated to be a clock makes it a must
    found = checks.reference_planes(context(tmp_path / 'b2', slot, netclasses=[
        {'name': 'Clock', 'kind': 'clock', 'nets': ['CLK']}]))
    assert found == [('error', 'CLK (clock) runs 2.0 mm over no plane on the layer next to '
                      'it, e.g. on F.Cu near (11.00, 5.00): route it over unbroken plane, or '
                      'move what cuts the plane there', 'CLK')]
    segmented = track([(5, 5), (10.2, 5), (10.4, 5), (30, 5)], 'CLK')
    split = board(clk, segmented, plane(box(10, 3, 10.5, 8)))
    assert has(checks.reference_planes(context(tmp_path / 'split', split)), 'runs 0.5 mm')
    own_pour = board(clk, line, zone('CLK', 'B.Cu', box(0, 0, 40, 25)))
    assert has(checks.reference_planes(context(tmp_path / 'own', own_pour)), 'runs 25.0 mm')
    no_ref = context(tmp_path / 'no-ref', board(clk, line), netclasses=[
        {'name': 'Clock', 'kind': 'clock', 'nets': ['CLK']}])
    assert checks.reference_planes(no_ref)[0][0] == 'error'
    # its own via opens the plane round it: no gap
    own = board(clk, track([(5, 5), (20, 5)], 'CLK'), via((20, 5), 'CLK'),
                track([(20, 5), (25, 5)], 'CLK', layer='B.Cu'),
                plane(box(19.2, 4.2, 20.8, 5.8), box(20, 4.6, 25.5, 5.4)),
                zone('GND', 'F.Cu', box(0, 0, 40, 25), fills=[box(0, 0, 40, 25).difference(
                    box(4.5, 4.6, 20.8, 5.4)).difference(box(19.2, 4.2, 20.8, 5.8))]))
    assert not has(checks.reference_planes(context(tmp_path / 'c', own)), 'CLK')
    # two halves of the plane joined by a 1 mm neck
    neck = plane(box(10, -1, 11, 12), box(10, 13, 11, 26))
    found = messages(checks.reference_planes(context(tmp_path / 'd', board(clk, neck))))
    assert found == ['the ground plane on B.Cu narrows below 2 mm near (10.50, 12.40), where '
                     'two parts of it (724 and 249 mm2) hang together: spread out the jumpers '
                     'or via rows that cut it, or stitch the parts']
    unfilled = board(clk, line, zone('GND', 'B.Cu', box(0, 0, 40, 25), fills=[]))
    assert messages(checks.reference_planes(context(tmp_path / 'e', unfilled))) == [
        '1 copper zones not filled (GND): fill them (B in KiCad) before the planes can be read']


def test_return_vias(tmp_path):
    parts = fp('U1', 'P:U', 5, 5, pad('1', 'USB_DP', 0, 0), pad('2', 'USB_DN', 0, 1))
    pair = [via((10, 5), 'USB_DP'), via((10, 6), 'USB_DN')]
    found = checks.return_vias(context(tmp_path / 'a', board(parts, *pair)))
    assert found == [
        ('warning', f'USB_D{x} (pair, by its name): 1 via with no ground via within 1 mm, e.g. '
         f'at (10.00, {y:.2f}): a ground via beside each, so that the return current changes '
         'layer with the signal (Router.return_vias)', f'USB_D{x}')
        for x, y in (('N', 6), ('P', 5))]
    found = checks.return_vias(context(tmp_path / 'a2', board(parts, *pair), netclasses=[
        {'name': 'USB', 'kind': 'pair', 'nets': ['USB_D*'], 'diff_pair_width': 0.2,
         'diff_pair_gap': 0.2}]))
    assert [(f[0], f[1].split(' within')[0]) for f in found] == [
        ('error', 'USB_DN: 1 via with no ground via'),
        ('error', 'USB_DP: 1 via with no ground via')]
    near = board(parts, *pair, via((11.2, 5.5), 'GND'))
    assert checks.return_vias(context(tmp_path / 'b', near)) == []


# ------------------------------------------------------------------ R6
def pours(*vias):
    full = box(0, 0, 40, 25)
    return board(zone('GND', 'F.Cu', full), zone('GND', 'B.Cu', full), *vias)


def test_stitching(tmp_path):
    found = messages(checks.stitching(context(tmp_path / 'a', pours())))
    assert found[0].startswith('2 ground pour fragments joined to the rest through no via')
    assert any(m.startswith('the ground pours on F.Cu, B.Cu meet with no stitching via within')
               for m in found)
    assert any(m.startswith('ground stitching vias along the board edge more than 5 mm apart')
               for m in found)
    edge = [(u, v) for u in (1, 6, 11, 16, 21, 26, 31, 36, 39) for v in (1, 24)]
    edge += [(u, v) for u in (1, 39) for v in range(6, 24, 5)]
    inside = [(u, v) for u in range(6, 40, 9) for v in (8, 17)]
    stitched = pours(*[via(p, 'GND') for p in edge + inside])
    assert checks.stitching(context(tmp_path / 'b', stitched)) == []
    island = board(zone('GND', 'F.Cu', box(0, 0, 40, 25), fills=[box(0, 0, 40, 20),
                                                                 box(5, 21, 10, 24)]),
                   *[via(p, 'GND') for p in edge + inside if p[1] < 20], via((7, 22), 'GND'))
    found = messages(checks.stitching(context(tmp_path / 'c', island)))
    assert found == ['1 ground pour fragment joined to the rest through one via, e.g. on '
                     'F.Cu at (7.50, 22.50): stitch them with vias, or take them out']


def test_copper_cleanup(tmp_path):
    text = board(
        fp('R1', 'Resistor_SMD:R_0603_1608Metric', 20, 10, pad('1', 'A', -0.8, 0, 0.8, 0.95),
           pad('2', 'B', 0.8, 0, 0.8, 0.95)),
        track([(10, 10), (19.2, 10)], 'A', 0.8), track([(20.8, 10), (25, 10)], 'B', 0.2),
        fp('U1', 'P:U', 30, 20, pad('1', 'C', 0, 0, 1.0, 1.0)),
        track([(25, 15), (30.45, 20.45)], 'C'),
        track([(2, 2), (12, 2)], 'D'), track([(6, 2), (4, 1)], 'D'),
        track([(2, 4), (12, 4)], 'E'), track([(6, 4), (5, 3)], 'E'),     # 45: allowed
        # a stub into a 4 mm thermal pad 0.6 mm from its corner: no corner of it
        fp('U3', 'P:U', 10, 20, pad('1', 'F', 0, 0, 4.0, 4.0)),
        track([(5, 18.6), (9, 18.6)], 'F'),
        zone('GND', 'B.Cu', box(0, 0, 40, 25), spoke=0.2))
    found = messages(checks.copper_cleanup(context(tmp_path, text)))
    assert found == [
        '1 track junction sharper than 45 degrees, e.g. D on F.Cu at (6.00, 2.00): join at 45 '
        'degrees or square (a T), where no etchant is trapped',
        '1 track enter an SMD pad across its corner, e.g. C into U1 pad 1 at (29.50, 19.50): '
        'leave a pad from its end or the middle of a side',
        'R1: 0.8 mm of track on pad 1, 0.2 mm on pad 2: alike widths on both pads of a small '
        'chip, so that it does not tombstone in reflow',
        'the GND zone on B.Cu: thermal spokes 0.2 mm, at least 0.25 mm',
        'copper covers 3% of F.Cu and 100% of B.Cu: pour ground over the free space of F.Cu, '
        'so that the board does not warp in reflow']
