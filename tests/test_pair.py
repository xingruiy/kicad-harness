"""Differential pairs: naming, the two lines' geometry, skew bumps, the pair search and the
R2 checker (no KiCad needed)."""
import math

import pytest
import shapely
from shapely.geometry import LineString

from kicad_harness.pcb import pair as pr
from kicad_harness.pcb.router import DIRS, Grid, NoRoute, simplify
from kicad_harness.rules import checks
from kicad_harness.sexpr import parse


def test_kicad_pair_naming():
    names = ['/X/D_P', '/X/D_N', 'A+', 'A-', 'B+', 'GND', '/EN', '/EP_LONE', 'P', 'N']
    assert pr.diff_pairs(names) == [('/X/D_P', '/X/D_N'), ('A+', 'A-')]
    assert pr.partner('CLK_N') == 'CLK_P' and pr.partner('GND') is None
    assert pr.partner('N') is None                        # a suffix needs a base name


def test_offset_keeps_the_gap_through_corners():
    c = [(0, 0), (5, 0), (7, -2), (7, -6), (9, -6)]        # 45 and 90 degree bends
    left, right = pr.couple(c, 0.2)
    assert LineString(left).distance(LineString(right)) == pytest.approx(0.4)
    for line, k in ((left, 1), (right, -1)):
        assert line[0] == pytest.approx((0, 0.2 * k))
        assert line[-1] == pytest.approx((9, -6 + 0.2 * k))
        assert LineString(line).distance(LineString(c)) == pytest.approx(0.2)
        # mitred: no further from the centreline than an outer 90-degree corner
        assert LineString(line).hausdorff_distance(LineString(c)) <= 0.2 * math.sqrt(2) + 1e-9


def test_offset_drops_a_segment_that_vanishes_inside_a_bend():
    c = [(0, 0), (3, 0), (3.05, -0.05), (3.05, -3)]
    left, right = pr.couple(c, 0.3)
    assert len(right) == 3                                 # the inner jog is gone
    assert LineString(left).distance(LineString(right)) == pytest.approx(0.6)


def test_side_and_mirrored_ends():
    # pads stacked in v, leaving in +u: P above (smaller v) is to the right in (u, v) maths
    assert pr.side((0, 0), (0, 1), (1, 0)) == -1
    assert pr.side((0, 1), (0, 0), (1, 0)) == 1
    with pytest.raises(ValueError):
        pr.side((0, 0), (1, 0), (1, 0))


def test_bumps_add_the_length_asked_and_respect_clear():
    line = [(0, 0), (1, 0), (11, 0), (12, 0)]
    new, added = pr.bumps(line, 1, 0.5, 0.3, lambda bp: True, margin=0.5, spacing=0.2)
    assert added == pytest.approx(0.5) and pr.length(new) == pytest.approx(12.5)
    assert all(p[1] >= -1e-9 for p in new)                 # bent to the left (+v here)
    assert new[0] == (0, 0) and new[1] == (1, 0)           # the breakout left alone
    none, added = pr.bumps(line, 1, 0.5, 0.3, lambda bp: False)
    assert added == 0 and none == line


def pair_grid():
    g = Grid(12, 6, ['F.Cu', 'B.Cu'], pitch=0.05, clearance=0.2, width=0.2, via_d=0.6)
    return g, 0.2, 0.2, 0.6                               # width, gap, via


def test_pair_corridor_is_the_track_raster_grown():
    g, wp, gap, _ = pair_grid()
    g.add(7, 'F.Cu', shapely.box(5.9, 2.9, 6.1, 3.1))
    g.add(1, 'F.Cu', shapely.box(2, 2, 3, 3))              # the pair's own copper: free
    corr = g.pair_blocked(1, 2, 0.3)
    track = g.blocked(1)[0]
    assert (corr[0] >= track).all() and corr[0].sum() > track.sum()
    j, i = 60, int(round((6.1 + 0.2 + 0.1 + 0.3 - 0.05) / 0.05))   # just inside the growth
    assert corr[0, j, i] and not track[j, i]
    assert not corr[0, 50, 50] and not corr[1].any()


def test_pair_search_changes_layer_straight_through_a_via_pair():
    g, wp, gap, vd = pair_grid()
    g.add(7, 'F.Cu', shapely.box(5.85, 0, 6.15, 6))        # a wall on top: under it
    s, sv = (wp + gap) / 2, (vd + gap) / 2
    corr = g.pair_blocked(1, 2, s + wp / 2 - g.width / 2)
    pv = g.pair_via_ok(g.via_ok(1), g.via_ok(2), sv)
    K = 20
    path = g.search(1, {(0, 20, 60): (0.0, 0)}, {(0, 220, 60): 0.0}, blocked=corr,
                    pair_vias=pv, max_turn=2, goal_dirs={0, 1, 7}, goal_dir=0, straight=K)
    runs = simplify(path)
    assert [L for L, _ in runs] == [0, 1, 0]
    # straight on (east) for K cells after each layer change, and K before the second
    changes = [n for n in range(1, len(path)) if path[n][0] != path[n - 1][0]]
    for n in changes:
        L, i, j = path[n]
        assert path[n:n + K + 1] == [(L, i + m, j) for m in range(K + 1)]
    L, i, j = path[changes[1] - 1]
    assert path[changes[1] - K:changes[1]] == [(L, i - K + 1 + m, j) for m in range(K)]
    # both vias fit where it changed layer (left and right of the way it goes)
    for n in changes:
        L, i, j = path[n]
        assert pv[0][j, i]


def test_pair_search_refuses_a_via_where_one_of_the_two_does_not_fit():
    g, wp, gap, vd = pair_grid()
    g.add(7, 'F.Cu', shapely.box(5.85, 0, 6.15, 6))
    # a column of other copper on both layers 0.45 mm above the pair's way: the upper
    # via (0.4 mm off the centreline) never fits beside it, so nor does a via pair
    g.add(8, None, shapely.box(0, 2.45, 12, 2.5))
    g.add(8, None, shapely.box(0, 3.5, 12, 3.55))
    s, sv = (wp + gap) / 2, (vd + gap) / 2
    corr = g.pair_blocked(1, 2, s + wp / 2 - g.width / 2)
    pv = g.pair_via_ok(g.via_ok(1), g.via_ok(2), sv)
    assert not pv[0][60].any()
    with pytest.raises(NoRoute):
        g.search(1, {(0, 20, 60): (0.0, 0)}, {(0, 220, 60): 0.0}, blocked=corr,
                 pair_vias=pv, max_turn=2, straight=20)


def test_dirs_are_eight_neighbours():
    assert len(set(DIRS)) == 8 and all(max(abs(a), abs(b)) == 1 for a, b in DIRS)


# ------------------------------------------------------------------ the R2 checker
def board(tracks):
    body = ''.join(tracks)
    return parse(f'(kicad_pcb\n\t(net 0 "")\n{body})\n')


def seg(net, a, b, layer='F.Cu'):
    return (f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.2) '
            f'(layer "{layer}") (net "{net}"))\n')


def via(net, at):
    return f'\t(via (at {at[0]} {at[1]}) (size 0.6) (drill 0.3) (net "{net}"))\n'


PRO = {'net_settings': {'classes': [{'name': 'Default', 'priority': 2147483647},
                                    {'name': 'Pair', 'priority': 0},
                                    {'name': 'Other', 'priority': 1}],
                        'netclass_patterns': [{'netclass': 'Pair', 'pattern': '/D_*'}]}}


def test_board_copper_lengths_vias_layers_and_arcs():
    tree = parse('(kicad_pcb (net 0 "") (net 3 "/OLD")\n'
                 '(segment (start 0 0) (end 3 4) (layer "F.Cu") (net 3))\n'
                 '(arc (start 1 0) (mid 0 1) (end -1 0) (layer "B.Cu") (net "/D_P"))\n'
                 + via('/D_P', (0, 0)) + ')')
    names, cu = checks.board_copper(tree)
    assert names == {'/OLD', '/D_P'}
    assert cu['/OLD']['length'] == pytest.approx(5)
    assert cu['/D_P']['length'] == pytest.approx(math.pi) and cu['/D_P']['vias'] == 1
    assert cu['/D_P']['layers'] == {'B.Cu'}


def test_pair_findings():
    tree = board([seg('/D_P', (0, 0), (10, 0)), seg('/D_N', (0, 0.4), (10.3, 0.4)),
                  via('/D_P', (10, 0))])
    names, cu = checks.board_copper(tree)
    out = checks.pair_findings(names, cu, PRO, lambda n: 0.1)
    msgs = [(sev, m) for sev, m, _ in out]
    assert ('warning', '/D_P has 1 vias, /D_N 0: change layers together, through a via '
            'pair') in msgs
    assert any(sev == 'warning' and m.startswith('skew 0.300 mm is above max_skew_mm 0.1')
               for sev, m in msgs)
    ok = checks.pair_findings(names, cu, PRO, lambda n: 0.5)
    assert [sev for sev, _, _ in ok] == ['warning', 'info']


def test_pair_findings_classes_and_unrouted():
    names = {'A+', 'A-', '/D_P', '/D_N'}
    pro = {'net_settings': {**PRO['net_settings'], 'netclass_patterns': [
        {'netclass': 'Pair', 'pattern': '/D_P'}, {'netclass': 'Other', 'pattern': '/D_N'}]}}
    out = checks.pair_findings(names, {}, pro)
    assert [(sev, w) for sev, _, w in out] == [('error', '/D_P / /D_N'),
                                               ('warning', 'A+ / A-')]
    with pytest.raises(checks.Skip):
        checks.pair_findings({'GND', '/EN'}, {}, PRO)
