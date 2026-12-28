import pytest

from kicad_harness.pcb.placer import Placer, overlap


class FakePart:
    """A 1 x 0.5 mm two-pad part; its pads at +-0.4 mm along u."""

    def __init__(self, ref, w=1.0, h=0.5):
        self.ref, self.w, self.h = ref, w, h
        self.pos = None

    def geom(self, side, rot):
        w, h = (self.h, self.w) if rot % 180 else (self.w, self.h)
        d = 0.4 if rot % 180 == 0 else 0
        e = 0.4 if rot % 180 else 0
        return (-w / 2, -h / 2, w / 2, h / 2), [('1', -d, -e), ('2', d, e)]

    def place(self, u, v, rot, side):
        self.pos = (u, v, rot, side)

    def box(self, at=None):
        u, v, rot, side = at or self.pos
        b, _ = self.geom(side, rot)
        return (b[0] + u, b[1] + v, b[2] + u, b[3] + v)

    def pads(self, at=None):
        u, v, rot, side = at or self.pos
        _, ps = self.geom(side, rot)
        return [(n, x + u, y + v) for n, x, y in ps]


def setup():
    ic, cap = FakePart('U1', 3, 3), FakePart('C1')
    ic.geom = lambda side, rot: ((-1.5, -1.5, 1.5, 1.5), [('1', -1.5, 0), ('2', 1.5, 0)])
    ic.place(10, 10, 0, 'top')
    pinnet = {('U1', '1'): 'VIN', ('U1', '2'): 'GND', ('C1', '1'): 'VIN', ('C1', '2'): 'GND'}
    return {'U1': ic, 'C1': cap}, pinnet


def test_places_near_pins_without_overlap():
    parts, pinnet = setup()
    p = Placer(parts, pinnet, inside=lambda b: b[0] >= 0 and b[1] >= 0, step=0.1, reach=5)
    at = p.auto(parts['C1'], {'side': 'top'}, ['U1'])
    assert not overlap(parts['C1'].box(), parts['U1'].box(), 0.05)
    # the cap's VIN pad ends up next to the IC's VIN pin (left side)
    (n, u, v), = [x for x in parts['C1'].pads() if x[0] == '1']
    assert abs(u - 8.5) < 1.5 and abs(v - 10) < 1.5, at


def test_keepout_respected():
    parts, pinnet = setup()
    p = Placer(parts, pinnet, step=0.1, reach=5)
    p.add_keepout('top', (5, 5, 8.45, 15))
    p.auto(parts['C1'], {'side': 'top'}, ['U1'])
    assert not overlap(parts['C1'].box(), (5, 5, 8.45, 15), 0)


def test_why():
    parts, pinnet = setup()
    p = Placer(parts, pinnet, inside=lambda b: False)
    assert 'hits U1' in p.why(parts['C1'], (10, 10, 0, 'top'))
    assert 'outside the board' in p.why(parts['C1'], (30, 30, 0, 'top'))


def test_why_gap():
    """The placer keeps its gap; a part placed by hand (gap=0) need only not overlap."""
    parts, pinnet = setup()
    p = Placer(parts, pinnet, gap=0.2)
    at = (12.02, 10, 0, 'top')                   # C1's courtyard 0.02 mm right of U1's
    assert 'hits U1' in p.why(parts['C1'], at)
    assert p.why(parts['C1'], at, gap=0) == 'free'
    assert 'hits U1' in p.why(parts['C1'], (11.9, 10, 0, 'top'), gap=0)


def test_ic_gap_and_zones():
    """Around an IC (U, IC) the placer keeps ic_gap, between other parts gap; a part with a
    zone stays inside it (rule L3)."""
    parts, pinnet = setup()
    parts['R1'] = FakePart('R1')
    parts['R1'].place(14, 10, 0, 'top')                  # courtyard 13.5 .. 14.5
    p = Placer(parts, pinnet, gap=0.1, ic_gap=0.5)
    assert 'hits U1' in p.why(parts['C1'], (12.3, 10, 0, 'top'))     # 0.3 from U1
    assert p.why(parts['C1'], (12.3, 13, 0, 'top')) == 'free'
    assert p.why(parts['C1'], (12.85, 10, 0, 'top')) == 'free'        # 0.15 from R1
    assert 'hits R1' in p.why(parts['C1'], (12.95, 10, 0, 'top'))     # 0.05 from R1
    p = Placer(parts, pinnet, step=0.1, reach=5, zones={'C1': [(5, 12, 20, 20)]})
    assert 'outside its zone' in p.why(parts['C1'], (14, 5, 0, 'top'))
    p.auto(parts['C1'], {'side': 'top'}, ['U1'])
    assert parts['C1'].box()[1] >= 12, parts['C1'].pos


def test_through_hole_pads_keep_off_the_far_side():
    """An auto-placed through-hole part keeps its pads off the far side's parts, and parts
    placed after it keep off its pads on their side."""
    parts, pinnet = setup()
    hdr = FakePart('J1', 1, 3)
    hdr.through = lambda at=None: [(b[0] - 0.25, b[1] - 0.25, b[2] + 0.25, b[3] + 0.25)
                                   for b in [hdr.box(at)]]
    parts['J1'] = hdr
    pinnet.update({('J1', '1'): 'VIN', ('J1', '2'): 'GND'})
    p = Placer(parts, pinnet, step=0.1, reach=6)
    # J1 on the bottom right under U1 (top) would put its pins through U1
    p.auto(hdr, {'side': 'bot'}, ['U1'])
    assert not overlap(hdr.through()[0], parts['U1'].box(), 0)
    assert p.through == [hdr]
    # a top-side part placed later stays off J1's pins
    cap = parts['C1']
    pinnet.update({('C1', '1'): 'VIN', ('C1', '2'): 'GND'})
    p.auto(cap, {'side': 'top', 'near': [('J1', '1')]}, ['U1'])
    assert not overlap(cap.box(), hdr.through()[0], 0)
    assert 'far-side pad' in p.why_far(hdr, (10, 10, 0, 'bot'))


@pytest.mark.kicad
def test_far_copper_smd_pads_reach_the_far_side(tmp_path, session):
    """A top footprint's SMD pad on B.Cu (a double-sided wire pad) blocks the bottom like
    a through-hole pad; its F.Cu pad doesn't.  On the bottom, the other pad is the far one."""
    from boards import ORIGIN, pad_part, page, write_board

    from kicad_harness.pcb._ipc.placement import Part, Placed, commit
    from kicad_harness.pcb._shared.parts import far_side_pads
    b = session.LoadBoard(write_board(tmp_path / 'wire.kicad_pcb', (30, 20), [
        pad_part('J1', page(5, 5), [('1', (x, 0), 1.0, 'rect', (layer,), None)
                                    for layer, x in (('F.Cu', -2.0), ('B.Cu', 2.0))])]))
    b.fps = [Placed(b, f.raw) for f in b.fps]
    part = Part(b.fps[0], ORIGIN)
    part.place(10.0, 10.0, 0, 'top')
    assert part.through(grow=0) == [pytest.approx((11.5, 9.5, 12.5, 10.5))]
    assert part.through_keepouts(grow=0) == [pytest.approx((11.5, 9.5, 12.5, 10.5))]
    # on the bottom at rot 0 (mirrored top to bottom, x kept): the library's B.Cu pad is
    # on F.Cu now, the far side again
    part.place(10.0, 10.0, 0, 'bot')
    assert part.through(grow=0) == [pytest.approx((11.5, 9.5, 12.5, 10.5))]
    assert part.through_keepouts(grow=0) == [pytest.approx((11.5, 9.5, 12.5, 10.5))]
    commit(b, {'J1': part}, {'J1'})              # and KiCad flips it to just there
    assert part.fp.IsFlipped()
    assert [session.ToMM(p.GetPosition().x) for p in far_side_pads(part.fp)] == [
        pytest.approx(112.0)]


@pytest.mark.kicad
@pytest.mark.parametrize('rot, side, want', [
    (0, 'top', (11, 7, 15, 9)), (90, 'top', (7, 5, 9, 9)), (0, 'bot', (11, 11, 15, 13))])
def test_a_parts_own_keepout_goes_with_it(tmp_path, session, rot, side, want):
    """A module's antenna keepout: the pour that KiCad fills stays off it where the part was put,
    which is also where the placer and the router see it, from the first place and the next."""
    from boards import ORIGIN, pad_part, page, write_board
    from shapely import box

    from kicad_harness.pcb._ipc.drawing import Drawer
    from kicad_harness.pcb._ipc.placement import Part, Placed, commit
    from kicad_harness.pcb._shared.router import poly_set
    from kicad_harness.sexpr import S, Sym
    at = page(20, 15)
    fp = pad_part('U1', at, [('1', (0, 0), 1.0, 'rect', ('F.Cu',), None)])
    bans = [S(k, Sym('allowed' if k == 'footprints' else 'not_allowed'))
            for k in ('tracks', 'vias', 'pads', 'copperpour', 'footprints')]
    # the board file is of a version that has it on the page: 1 to 5 mm right, 1 to 3 mm up
    fp.append(S('zone', S('net', 0), S('net_name', ''), S('layers', 'F.Cu', 'B.Cu'),
                S('uuid', '5f0c2f4e-0000-4000-8000-000000000001'), S('hatch', Sym('edge'), 0.5),
                S('keepout', *bans), S('polygon', S('pts', *(
                    S('xy', at[0] + x, at[1] + y)
                    for x, y in ((1, -1), (5, -1), (5, -3), (1, -3)))))))
    b = session.LoadBoard(write_board(tmp_path / 'antenna.kicad_pcb', (30, 20), [fp]))
    for spot in ((14.0, 8.0), (10.0, 10.0)):         # twice: the second from where it stands
        b.fps = [Placed(b, f.raw) for f in b.fps]
        part = Part(b.fps[0], ORIGIN)
        part.place(*spot, rot, side)
        shift = spot[0] - 10, spot[1] - 10, spot[0] - 10, spot[1] - 10
        area = [a + d for a, d in zip(want, shift)]
        assert dict(part.copper_rule_areas()) == dict.fromkeys(('top', 'bot'),
                                                               pytest.approx(area))
        commit(b, {'U1': part}, {'U1'})
        zone, = b.fps[0].Zones()
        assert poly_set(zone.Outline(), ORIGIN).bounds == pytest.approx(area)
    draw = Drawer(b, ORIGIN)
    for layer in ('F.Cu', 'B.Cu'):
        draw.zone([(1, 1), (29, 1), (29, 19), (1, 19)], '', layer)
    draw.fill()
    for zone in b.Zones():
        lid, = [i for i in (session.F_Cu, session.B_Cu) if zone.IsOnLayer(i)]
        pour = poly_set(zone.GetFilledPolysList(lid), ORIGIN)
        assert pour.area > 100 and pour.intersection(box(*want)).area < 0.05
        assert pour.intersection(box(*want).buffer(0.5)).area > 1       # and goes up to it


@pytest.mark.kicad
def test_a_keepout_blocks_the_sides_it_is_on(tmp_path, session):
    """The keep-out of a part's own footprint, 2 to 6 mm right of it and so past its courtyard.
    Another part may lie over it on a side whose copper it isn't on, by hand or by the placer,
    but no pin may come up through it."""
    from boards import ORIGIN, pad_part, page, write_board
    from shapely.geometry import box

    from kicad_harness.pcb import spec
    from kicad_harness.pcb._ipc.placement import Part, Placed
    from kicad_harness.pcb._shared.build import arrange
    from kicad_harness.pcb.build import PlacementError
    from kicad_harness.sexpr import S, Sym
    layers = dict(U1=['F.Cu'], U2=['B.Cu', 'In1.Cu'], U3=['F.Cu', 'B.Cu'], U4=['In1.Cu'])
    blocks = dict(U1={'top'}, U2={'bot'}, U3={'top', 'bot'}, U4=set())     # with the part on top
    made = [pad_part(ref, page(5 + 8 * i, 5), [('1', (0, 0), 1.0, 'rect', ('F.Cu',), None)])
            for i, ref in enumerate([*layers, 'R1'])]
    made.append(pad_part('J1', page(5, 25), []))
    made[-1].append(S('pad', '1', Sym('thru_hole'), Sym('circle'), S('at', 0, 0),
                      S('size', 1.5, 1.5), S('drill', 0.8), S('layers', '*.Cu', '*.Mask')))
    for fp in made:
        fp.append(S('fp_rect', S('start', -1, -1), S('end', 1, 1), S('fill', Sym('no')),
                    S('stroke', S('width', 0.05), S('type', Sym('solid'))), S('layer', 'F.CrtYd')))
    for i, (fp, on) in enumerate(zip(made, layers.values())):
        x, y = page(5 + 8 * i, 5)
        fp.append(S('zone', S('net', 0), S('net_name', ''), S('layers', *on),
                    S('uuid', f'5f0c2f4e-0000-4000-8000-00000000000{i}'),
                    S('hatch', Sym('edge'), 0.5),
                    S('keepout', *(S(k, Sym('not_allowed')) for k in ('tracks', 'vias', 'pads')),
                      *(S(k, Sym('allowed')) for k in ('copperpour', 'footprints'))),
                    S('polygon', S('pts', *(S('xy', x + u, y + v) for u, v in (
                        (2, -2), (6, -2), (6, 2), (2, 2)))))))
    board = session.LoadBoard(write_board(tmp_path / 'b.kicad_pcb', (40, 30), made, layers=4))
    board.fps = [Placed(board, f.raw) for f in board.fps]
    parts = {f.GetReference(): Part(f, ORIGIN) for f in board.fps}

    def arranged(**fixed):
        data = spec.from_data(dict(project='.', layers=4, outline=dict(size=[40, 30]),
                                   fixed=fixed), str(tmp_path))
        return arrange(data, {r: parts[r] for r in fixed}, {}, box(0, 0, 40, 30), [], {}, [], [])

    def refused(**fixed):
        try:
            arranged(**fixed)
        except PlacementError as e:
            assert 'keepout' in str(e)
            return True
        return False
    flip = {'top': 'bot', 'bot': 'top'}
    for ref, own in blocks.items():
        for side in ('top', 'bot'):              # on the bottom its F.Cu is the board's B.Cu
            chip_at = dict(at=[10, 15], side=side)
            taken = own if side == 'top' else {flip[s] for s in own}
            for other in ('top', 'bot'):
                over = dict(at=[14, 15], side=other)
                case = f'{ref} {side}, over its keep-out on the {other}'
                assert refused(**{ref: chip_at, 'R1': over}) == (other in taken), case
                assert refused(**{ref: chip_at, 'J1': over}) == bool(taken), case
                placer, spot = arranged(**{ref: chip_at}), (14, 15, 0, other)
                assert placer.free(parts['R1'], spot) == (other not in taken), case
                assert (placer.free(parts['J1'], spot) and placer.why_far(parts['J1'], spot)
                        == 'free') == (not taken), case


@pytest.mark.parametrize('rot', [90, 180, 270])
def test_a_quarter_turn_leaves_pads_to_the_nanometre(rot):
    """kipy's own rotation truncates: a pad 1 nm off makes KiCad call the footprint changed."""
    from kipy.board_types import FootprintInstance, Pad
    from kipy.geometry import Vector2

    from kicad_harness.pcb._ipc.placement import orient
    centre, fp, expected = (103_675_000, 67_500_000), FootprintInstance(), []
    fp.position = Vector2.from_xy(*centre)
    for x, y in ((-3_200_000, -3_695_000), (2_400_000, -3_680_000), (-4_320_000, 1_075_000)):
        pad = Pad()
        pad.position = Vector2.from_xy(centre[0] + x, centre[1] + y)
        fp.definition.add_item(pad)
        for _ in range(rot // 90):
            x, y = y, -x
        expected.append((centre[0] + x, centre[1] + y))
    orient(fp, rot)
    assert [(p.position.x, p.position.y) for p in fp.definition.pads] == expected


@pytest.mark.parametrize('rot', [45, 135, 90, 217.5])
def test_a_rectangle_goes_where_its_part_goes(rot):
    """Off the quarter turns kipy makes a polygon of it, which its move then leaves behind."""
    import math

    from kipy.board_types import BoardRectangle, BoardSegment, FootprintInstance
    from kipy.geometry import Vector2

    from kicad_harness.pcb._ipc.geometry import paths
    from kicad_harness.pcb._ipc.placement import stand
    fp = FootprintInstance()
    fp.position = Vector2.from_xy_mm(3, 4)
    rectangle, diagonal = BoardRectangle(), BoardSegment()      # the segment was always right
    rectangle.top_left = diagonal.start = Vector2.from_xy_mm(2, 2)
    rectangle.bottom_right = diagonal.end = Vector2.from_xy_mm(6, 5)
    fp.definition.add_item(rectangle)
    fp.definition.add_item(diagonal)
    stand(fp, rot, Vector2.from_xy_mm(120, 60))
    sent = FootprintInstance(fp.proto).definition.shapes        # what KiCad gets
    a = math.radians(rot)
    want = [(120e6 + 1e6 * (x * math.cos(a) + y * math.sin(a)),
             60e6 + 1e6 * (y * math.cos(a) - x * math.sin(a)))
            for x, y in ((-1, -2), (-1, 1), (3, 1), (3, -2))]
    corners, ends = (sorted(set(paths(shape))) for shape in sent)
    assert corners == [pytest.approx(p, abs=2) for p in sorted(want)]        # nm
    assert ends == [pytest.approx(p, abs=2) for p in sorted(want[::2])]
