"""The router's grid search and the stack-up writer (no KiCad needed)."""
import pytest
import shapely
from shapely.geometry import LineString

from kicad_harness.pcb.router import NONET, Grid, NoRoute, simplify
from kicad_harness.pcb.setup import balanced_end, stackup_block, write_stackup
from kicad_harness.sexpr import parse


def grid():
    return Grid(10, 6, ['F.Cu', 'B.Cu'], pitch=0.1, clearance=0.2, width=0.2, via_d=0.6)


def test_straight_path_and_simplify():
    g = grid()
    path = g.search(1, {(0, 10, 30): 0.0}, {(0, 90, 30): 0.0})
    assert path[0] == (0, 10, 30) and path[-1] == (0, 90, 30)
    assert simplify(path) == [(0, [(10, 30), (90, 30)])]


def test_wall_forces_a_via_and_other_layer():
    g = grid()
    g.add(7, 'F.Cu', shapely.box(4.8, 0, 5.2, 6))           # a wall of net 7 on top only
    path = g.search(1, {(0, 10, 30): 0.0}, {(0, 90, 30): 0.0})
    runs = simplify(path)
    assert [L for L, _ in runs] == [0, 1, 0]                 # down, under the wall, up
    for L, i, j in path:                                     # never on top inside the wall
        assert not (L == 0 and 46 <= i <= 54)


def test_own_copper_does_not_block_and_reservation_blocks_tracks_only():
    g = grid()
    g.add(1, 'F.Cu', shapely.box(4.8, 0, 5.2, 6))            # the same net: no obstacle
    assert len(simplify(g.search(1, {(0, 10, 30): 0.0}, {(0, 90, 30): 0.0}))) == 1
    g.add(2, 'B.Cu', shapely.box(0, 0, 10, 6), kinds=('track',), exact=False)  # a plane
    assert not g.blocked(2)[1].any()
    assert g.blocked(1)[1].all() and g.via_ok(1).any()       # tracks out, vias still pass


def test_keep_out_blocks_every_net_without_adding_clearance():
    g = grid()
    g.keep_out('F.Cu', shapely.box(4.8, 0, 5.2, 6), tracks=True, vias=False)   # a wall, top
    assert g.blocked(1)[0, 30, 50] and g.blocked(NONET)[0, 30, 50]
    assert not g.blocked(1)[1].any()                         # the other layer stays free
    assert not g.blocked(1)[0, 30, 46]                       # 0.4 away: a track fits beside it
    assert g.via_ok(1)[30, 50]                               # tracks only: a via may stand in it
    runs = simplify(g.search(1, {(0, 10, 30): 0.0}, {(0, 90, 30): 0.0}))
    assert [L for L, _ in runs] == [0, 1, 0]                 # under the area, not through it
    g.keep_out('B.Cu', shapely.box(4.8, 0, 5.2, 6), tracks=False, vias=True)
    assert not g.via_ok(1)[30, 50] and not g.blocked(1)[1, 30, 50]
    stub = LineString([(4, 3), (6, 3)]).buffer(0.1)          # the exact check knows it too
    assert not g.clear(1, 'F.Cu', stub, 0.2)


def test_a_path_enters_dear_cells_for_want_of_another_way():
    """Where a repair may cut a neighbour: round it while there is a way, else straight across,
    on the layer that is dear and no other."""
    ends = {(0, 10, 30): 0.0}, {(0, 90, 30): 0.0}
    for top, crossed in ((5, 0), (6, 8)):
        g, soft = grid(), grid()
        soft.add(7, 'F.Cu', shapely.box(4.8, 0, 5.2, top))
        dear = soft.blocked(1)
        assert dear[0].any() and not dear[1].any()
        path = g.search(1, *ends, layers=[0], dear=dear, dear_cost=20.0)
        inside = sum(bool(dear[L, j, i]) for L, i, j in path)
        assert (inside > 0) == (crossed > 0) and path[-1] == (0, 90, 30)
        assert g.search(1, *ends, layers=[0]) == [(0, i, 30) for i in range(10, 91)]
    assert {L for L, _, _ in g.search(1, *ends, dear=dear, dear_cost=20.0)} == {0, 1}


def test_no_route_raises():
    g = Grid(10, 6, ['F.Cu'], pitch=0.1)
    g.add(NONET, 'F.Cu', shapely.box(4.8, 0, 5.2, 6))
    try:
        g.search(1, {(0, 10, 30): 0.0}, {(0, 90, 30): 0.0})
    except NoRoute:
        return
    raise AssertionError('expected NoRoute')


def test_exact_clearance_check():
    g = grid()
    g.add(3, 'F.Cu', shapely.box(5, 2, 6, 3))
    near = LineString([(4, 3.3), (7, 3.3)]).buffer(0.1)      # 0.2 from the box
    far = LineString([(4, 3.5), (7, 3.5)]).buffer(0.1)
    assert not g.clear(1, 'F.Cu', near, 0.25) and g.clear(1, 'F.Cu', far, 0.25)


def test_stackup_block_parses_and_adds_up():
    text = stackup_block([0.035] * 6, 1.6)
    node = parse(text)
    layers = [x for x in node[1:] if isinstance(x, list) and x[0] == 'layer']
    names = [x[1] for x in layers]
    assert names[:4] == ['F.SilkS', 'F.Paste', 'F.Mask', 'F.Cu'] and names[-1] == 'B.SilkS'
    assert sum(1 for n in names if n.endswith('.Cu')) == 6
    thick = 0.0
    for x in layers:
        if x[1] in ('F.Mask', 'B.Mask'):
            continue
        for y in x[2:]:
            if isinstance(y, list) and y[0] == 'thickness':
                thick += float(y[1])
    assert abs(thick - 1.6) < 1e-3


def test_write_stackup_replaces(tmp_path):
    pcb = tmp_path / 'b.kicad_pcb'
    pcb.write_text('(kicad_pcb\n\t(general\n\t\t(thickness 1.2)\n\t)\n\t(setup\n'
                   '\t\t(pad_to_mask_clearance 0)\n\t)\n)\n')
    write_stackup(str(pcb), [0.035] * 4, 1.6)
    write_stackup(str(pcb), [0.07] * 4, 1.6)                 # again: replaced, not added
    t = pcb.read_text()
    assert t.count('(stackup') == 1 and '(thickness 0.07)' in t and '(thickness 1.6)' in t
    assert balanced_end(t, 0) == len(t.rstrip('\n'))
    parse(t)


def test_stackup_block_takes_the_house_dielectrics(tmp_path):
    """The house's table goes in as it is: each gap's plies (KiCad sublayers) with their
    thickness and permittivity, the board as thick as copper plus dielectrics."""
    from kicad_harness.pcb.spec import Stackup
    p = dict(kind='prepreg', material='3313', thickness=0.0994, epsilon_r=4.1)
    c = dict(kind='core', material='Core', thickness=0.1, epsilon_r=4.6)
    mid = [dict(kind='prepreg', material='7628', thickness=0.2104, epsilon_r=4.4),
           dict(kind='core', material='Core', thickness=0.7, epsilon_r=4.6),
           dict(kind='prepreg', material='7628', thickness=0.2104, epsilon_r=4.4)]
    s = Stackup(copper=[1, 0.5, 0.5, 0.5, 0.5, 1], dielectrics=[p, c, mid, c, p])
    copper = [0.035, 0.0175, 0.0175, 0.0175, 0.0175, 0.035]
    assert s.board_thickness(copper) == round(0.14 + 2 * 0.0994 + 0.2 + 1.1208, 4)
    text = stackup_block(copper, s.board_thickness(copper), gaps=s.gaps)
    parse(text)
    assert text.count('addsublayer') == 2 and '(epsilon_r 4.1)' in text
    assert '(material "7628")' in text and '(type "core")' in text
    pcb = tmp_path / 'b.kicad_pcb'
    pcb.write_text('(kicad_pcb\n\t(general\n\t\t(thickness 1.6)\n\t)\n\t(setup\n'
                   '\t\t(pad_to_mask_clearance 0)\n\t)\n)\n')
    write_stackup(str(pcb), copper, s.board_thickness(copper), gaps=s.gaps)
    assert '(thickness 1.6596)' in pcb.read_text()      # 0.14 Cu + 1.5196
    with pytest.raises(ValueError, match='gaps'):
        Stackup(copper=[1, 1, 1, 1], dielectrics=[p, c])
    with pytest.raises(ValueError, match='add up to'):
        Stackup(copper=[1, 0.5, 0.5, 0.5, 0.5, 1], thickness=1.0, dielectrics=[p, c, mid, c, p])
    with pytest.raises(ValueError, match='gaps'):
        stackup_block([0.035] * 4, 1.6, gaps=s.gaps)


def test_class_extra_keeps_each_class_clearance():
    from kicad_harness.pcb.router import class_extra
    from kicad_harness.pcb.spec import NetClass
    classes = [NetClass(name='CLOCK', clearance=0.3, nets=['*/CLK*']),
               NetClass(name='POWER', clearance=0.2, nets=['VM', '*/CLK_SLOW']),
               NetClass(name='Default', clearance=0.15)]
    names = ['/io/CLK100', '/io/CLK_SLOW', 'VM', 'GND', 'unconnected-(U1-Pad3)', '']
    # list order is KiCad's priority: CLK_SLOW is CLOCK's; Default's 0.15 adds nothing
    assert class_extra(classes, names, 0.15) == {'/io/CLK100': 0.15, '/io/CLK_SLOW': 0.15,
                                                 'VM': 0.05}
    assert class_extra(classes, names, 0.3) == {}
    assert class_extra(classes[:2], names, 0.1) == {'/io/CLK100': 0.2, '/io/CLK_SLOW': 0.2,
                                                    'VM': 0.1}


def test_a_pour_reserved_with_its_vias_keeps_other_vias_out():
    """Router.reserve(vias=True) adds the pour as track and via copper of its net on its
    layer: no via of another net fits there, the pour's own net's still does, and other
    layers stay free for tracks."""
    g = grid()
    pour = shapely.box(3, 2, 6, 4)
    g.add(2, 'F.Cu', pour, kinds=('track', 'via'), exact=False)
    i, j = g.index(4.5, 3)
    assert not g.via_ok(1)[j, i] and g.via_ok(2)[j, i]
    assert g.blocked(1)[0, j, i] and not g.blocked(1)[1, j, i]
    k, m = g.index(8.5, 3)
    assert g.via_ok(1)[m, k]


def test_a_neck_region_lets_a_narrow_track_through():
    """Inside the neck region (a BGA's courtyard) a track takes the neck's width and
    clearance: a 0.4 mm gap that a 0.15 mm track at 0.15 mm cannot pass, a 0.1 at 0.1
    can; outside the region the gap stays shut."""
    def walls(neck):
        g = Grid(10, 6, ['F.Cu', 'B.Cu'], pitch=0.05, clearance=0.15, width=0.15, via_d=0.4)
        if neck is not None:
            g.set_neck(neck, 0.1, 0.1)
        g.add(7, 'F.Cu', shapely.box(4.5, 0, 5.5, 2.8))
        g.add(7, 'F.Cu', shapely.box(4.5, 3.2, 5.5, 6))
        return g
    start, goal = {(0, 10, 60): 0.0}, {(0, 190, 60): 0.0}
    path = walls(shapely.box(4, 0, 6, 6)).search(1, start, goal, layers=[0])
    assert any(90 <= i <= 110 and L == 0 for L, i, j in path)
    for neck in (None, shapely.box(0, 0, 3, 6)):
        with pytest.raises(NoRoute):
            walls(neck).search(1, start, goal, layers=[0])


def test_a_neck_region_costs_more_to_cross():
    """With a neck cost a path goes round the neck region when it can, rather than
    through it."""
    g = Grid(10, 6, ['F.Cu', 'B.Cu'], pitch=0.1, clearance=0.15, width=0.15, via_d=0.4)
    g.set_neck(shapely.box(3, 1, 7, 5), 0.1, 0.1, cost=4.0)
    path = g.search(1, {(0, 10, 30): 0.0}, {(0, 90, 30): 0.0}, layers=[0])
    inside = sum(1 for L, i, j in path if 30 < i < 70 and 10 < j < 50)
    assert inside == 0
