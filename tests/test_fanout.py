"""BGA dogbone fan-out: the via plan (no KiCad) and dogbones() on a board (-m kicad)."""
import math

import pytest
from boards import FRONT_SMD, add_part, edit_board, pad_part, read_board, write_board

from kicad_harness.pcb.fanout import pitch_of, plan, rings, unconnected
from kicad_harness.sexpr import find, find_all


def grid(n=4, p=0.8, at=(10.0, 20.0)):
    off = (n - 1) * p / 2
    return {f'{chr(65 + r)}{c + 1}': (at[0] - off + c * p, at[1] - off + r * p)
            for r in range(n) for c in range(n)}


def bga_board(path, nets, size=0.4, shape='circle'):
    """A four-layer board with U1, a 3 x 3 grid of balls 0.8 mm apart about (50, 50) on the
    page, on `nets` {ball: net}."""
    return write_board(path, None, [pad_part('U1', (50, 50), [
        (ball, at, size, shape, FRONT_SMD, nets.get(ball))
        for ball, at in grid(3, 0.8, (0, 0)).items()])], layers=4)


def test_vias_point_away_from_the_centre_half_a_pitch_off():
    balls = grid()
    vias = plan(balls, (10.0, 20.0))
    assert pitch_of(list(balls.values())) == pytest.approx(0.8)
    for name, (x, y) in balls.items():
        vx, vy = vias[name]
        assert abs(vx - x) == pytest.approx(0.4) and abs(vy - y) == pytest.approx(0.4)
        assert math.dist((vx, vy), (10, 20)) > math.dist((x, y), (10, 20))
    assert vias['A1'] == pytest.approx((8.4, 18.4))          # top left goes up and left
    assert vias['D4'] == pytest.approx((11.6, 21.6))
    # no via between the two centre columns: the channel stays free
    assert not any(abs(vx - 10.0) < 0.39 for vx, _ in vias.values())


def test_vias_keep_their_distance_from_every_ball():
    balls = grid(10)
    vias = plan(balls, (10.0, 20.0))
    for vx, vy in vias.values():
        assert min(math.dist((vx, vy), b) for b in balls.values()) == pytest.approx(
            0.8 * math.sqrt(2) / 2)
    pts = list(vias.values())
    assert min(math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1:]) \
        == pytest.approx(0.8)


def test_rotated_footprint_and_odd_grid():
    balls = grid(3)
    vias = plan(balls, (10.0, 20.0), angle=90.0)
    for name, (x, y) in balls.items():
        assert abs(vias[name][0] - x) == pytest.approx(0.4)
    assert vias['B2'] != balls['B2']                          # the centre ball gets one too
    v45 = plan({'A': (10.0, 19.0)}, (10.0, 20.0), angle=45.0, pitch=0.8)['A']
    assert math.dist(v45, (10.0, 19.0)) == pytest.approx(0.8 * math.sqrt(2) / 2)
    assert v45[1] < 19.0                                      # still away from the centre


def test_directions_chosen_per_ball():
    balls = grid()
    vias = plan(balls, (10.0, 20.0), directions={'A1': 'SE', 'B2': 'NE', 'D4': 'NW'})
    assert vias['A1'] == pytest.approx((8.8 + 0.4, 18.8 + 0.4))     # into the package
    assert vias['B2'] == pytest.approx((9.6 + 0.4, 19.6 - 0.4))
    assert vias['D4'] == pytest.approx((11.2 - 0.4, 21.2 - 0.4))
    assert vias['C3'] == plan(balls, (10.0, 20.0))['C3']            # not listed: as before
    # a footprint turned 90 degrees: N is the footprint's own up, now the board's left
    v = plan(balls, (10.0, 20.0), angle=90.0, directions={'A1': 'NE'})['A1']
    ax, ay = balls['A1']
    assert (v[0] - ax, v[1] - ay) == pytest.approx((-0.4, -0.4))
    with pytest.raises(ValueError):
        plan(balls, (10.0, 20.0), directions={'A1': 'up'})


def test_rings_count_from_the_outside():
    r = rings(grid(10), (10.0, 20.0))
    assert r['A1'] == r['A5'] == r['J10'] == r['E1'] == 0
    assert r['B2'] == r['B9'] == r['I5'] == 1
    assert r['E5'] == r['F6'] == 4
    assert rings(grid(4), (10.0, 20.0), angle=90.0)['B2'] == 1


def test_unconnected_names():
    assert unconnected('unconnected-(U3-PC14-PadA1)') and unconnected('')
    assert not unconnected('GND')


@pytest.mark.kicad
def test_dogbones_on_a_board(tmp_path, session):
    from kicad_harness.pcb._ipc.drawing import Drawer
    from kicad_harness.pcb._shared.fanout import dogbones
    from kicad_harness.pcb.fanout import fanout
    P = session
    out = bga_board(tmp_path / 'f.kicad_pcb', {
        'A1': 'GND', 'A2': 'SIG', 'B2': 'GND', 'C3': 'unconnected-(U1-PadC3)'})
    b = P.LoadBoard(out)
    # 3x3: B2 is the only inner ball.  A1 (GND, a plane net) keeps its via on the outer
    # ring, A2 (a signal) is tracked out on the surface.
    r = dogbones(b, 'U1', via=(0.4, 0.25), width=0.127, plane_nets={'GND'})
    assert sorted(d.pad for d in r.made) == ['A1', 'B2']
    assert r.skipped['A2'] == 'outer ring: tracked out on the surface'
    assert r.skipped['C3'] == 'no net' and r.skipped['A3'] == 'no net'
    a1 = next(d for d in r.made if d.pad == 'A1')
    assert a1.via == pytest.approx((49.2 - 0.4, 49.2 - 0.4))
    vias = [t for t in b.GetTracks() if t.Type() == P.PCB_VIA_T]
    segs = [t for t in b.GetTracks() if t.Type() != P.PCB_VIA_T]
    assert len(vias) == 2 and len(segs) == 2
    assert {P.ToMM(v.GetWidth(P.F_Cu)) for v in vias} == {0.4}
    assert {P.ToMM(t.GetWidth()) for t in segs} == {0.127}
    assert all(t.GetLayer() == P.F_Cu for t in segs)
    assert not dogbones(b, 'U1', plane_nets={'GND'}).made    # a second run adds nothing
    assert [d.pad for d in dogbones(b, 'U1', surface_rings=0).made] == ['A2']
    P.SaveBoard(out, b)
    r2 = fanout(out, 'U1', plane_nets=['GND'])
    assert not r2.made and r2.skipped['A1'] == 'copper already on the ball'
    # prune: what the default settings leave out goes (A1 with no plane net now, A2), and
    # copper drawn on from a dogbone stays: a top track at A2's via keeps its track and
    # loses only the via, a track on another layer at A1's via keeps the whole dogbone
    b = P.LoadBoard(out)
    d = Drawer(b, (0, 0))
    a2via = (50.4, 48.8)              # A2 (50, 49.2) sits on the centre column: + side
    for net, layer, (x, y) in (('SIG', 'F.Cu', a2via), ('GND', 'B.Cu', a1.via)):
        d.track([(x, y), (x, y - 2)], net, 0.127, layer)
    P.SaveBoard(out, b)
    r3 = fanout(out, 'U1', prune=True, plane_nets=[])
    assert (r3.removed, r3.via_only, r3.kept, r3.made) == ([], ['A2'], ['A1'], [])
    assert len(find_all(read_board(out), 'via')) == 2                          # A1, B2
    # replace: B2's dogbone goes and comes back; A1 and A2 are not drawn again
    r4 = fanout(out, 'U1', replace=True, plane_nets=[])
    assert r4.removed == ['B2'] and r4.kept == ['A1'] and [x.pad for x in r4.made] == ['B2']


@pytest.mark.kicad
def test_dogbones_with_directions(tmp_path, session):
    """Directions fan out exactly the listed balls, outer ring or not, each its own way;
    plane nets take their own width; replace finds a dogbone drawn another way."""
    from kicad_harness.pcb._shared.fanout import dogbones
    from kicad_harness.pcb.fanout import fanout
    P = session
    out = bga_board(tmp_path / 'd.kicad_pcb', {'A1': 'GND', 'A2': 'SIG', 'B2': 'SIG2',
                                               'C3': 'GND'})
    b = P.LoadBoard(out)
    # A1 (0.8 up-left of the centre) inward, A2 (top middle, outer ring) out, C3 inward;
    # B2 left out: it escapes on the top layer
    dirs = {'A1': 'SE', 'A2': 'NE', 'C3': 'NW'}
    r = dogbones(b, 'U1', via=(0.45, 0.2), width=0.1, plane_nets={'GND'}, directions=dirs,
                 plane_width=0.25)
    made = {d.pad: d.via for d in r.made}
    assert sorted(made) == ['A1', 'A2', 'C3'] and r.skipped['B2'] == 'not in the directions'
    assert made['A1'] == pytest.approx((49.6, 49.6))
    assert made['A2'] == pytest.approx((50.4, 48.8))
    assert made['C3'] == pytest.approx((50.4, 50.4))
    widths = {(round(P.ToMM(t.GetWidth()), 3), t.GetNetname()) for t in b.GetTracks()
              if t.Type() != P.PCB_VIA_T}
    assert widths == {(0.25, 'GND'), (0.1, 'SIG')}
    P.SaveBoard(out, b)
    # replace with the default plan: the dogbones drawn another way are found and go; the
    # default puts A1 and C3 outward, B2 gets one, A2 (outer ring signal) none
    r2 = fanout(out, 'U1', replace=True, plane_nets=['GND'])
    assert sorted(r2.removed) == ['A1', 'A2', 'C3']
    assert sorted(d.pad for d in r2.made) == ['A1', 'B2', 'C3']
    vias = sorted(tuple(round(c, 2) for c in find(v, 'at')[1:3])
                  for v in find_all(read_board(out), 'via'))
    assert vias == [(48.8, 48.8), (50.4, 50.4), (51.2, 51.2)]


@pytest.mark.kicad
def test_prune_keeps_a_via_that_lands_on_a_pad_on_the_back(tmp_path, session):
    """A part on the other side whose pad sits under a dogbone's via is joined by that
    via: pruning must keep it (the board loses the connection otherwise)."""
    from kicad_harness.pcb._shared.fanout import dogbones
    from kicad_harness.pcb.fanout import fanout
    out = bga_board(tmp_path / 'p.kicad_pcb', {ball: 'SIG' if ball in ('A1', 'C3') else 'OTHER'
                                               for ball in grid(3)}, 0.5, 'rect')
    b = session.LoadBoard(out)
    r = dogbones(b, 'U1', surface_rings=0, plane_nets=[])
    a1 = next(d for d in r.made if d.pad == 'A1').via              # (48.8, 48.8)
    session.SaveBoard(out, b)
    with edit_board(out) as tree:                                  # under the via, on the back
        add_part(tree, pad_part('C1', (a1[0] - 0.2, a1[1]), [
            ('1', (0, 0), 0.5, 'rect', ('B.Cu', 'B.Mask'), 'SIG')]))
    r2 = fanout(out, 'U1', prune=True, plane_nets=[])
    assert 'A1' in r2.kept and 'C3' in r2.removed
