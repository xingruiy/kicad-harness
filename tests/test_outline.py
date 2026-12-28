"""Board outlines: read from a DXF, drawn on Edge.Cuts and read from there."""
import math
from collections import Counter

import pytest

from kicad_harness.pcb.outline import dxf_polygon
from kicad_harness.rules.board import board_outline
from kicad_harness.sexpr import parse


def dxf(path, lines=(), arcs=()):
    """An ASCII DXF: lines ((x, y), (x, y)), arcs (centre, radius, from, to in degrees)."""
    out = ['0', 'SECTION', '2', 'ENTITIES']
    for (x0, y0), (x1, y1) in lines:
        out += ['0', 'LINE', '10', x0, '20', y0, '11', x1, '21', y1]
    for (x, y), r, a, b in arcs:
        out += ['0', 'ARC', '10', x, '20', y, '40', r, '50', a, '51', b]
    path.write_text('\n'.join(str(v) for v in [*out, '0', 'ENDSEC', '0', 'EOF']) + '\n')
    return str(path)


def test_a_notch_does_not_move_the_outline(tmp_path):
    """Only the part of a circle that is drawn counts: the notches of a plug-in card, cut into
    its left and top edges, leave the board's corner at (0, 0)."""
    p = dxf(tmp_path / 'card.dxf',
            lines=[((10, 10), (50, 10)), ((50, 10), (50, 30)), ((50, 30), (32, 30)),
                   ((28, 30), (10, 30)), ((10, 30), (10, 22)), ((10, 18), (10, 10))],
            arcs=[((10, 20), 2, 270, 90), ((30, 30), 2, 180, 360)])
    poly = dxf_polygon(p)
    assert poly.bounds == pytest.approx((0, 0, 40, 20), abs=1e-6)
    assert poly.area == pytest.approx(40 * 20 - math.pi * 2 ** 2, rel=2e-3)


def test_an_arc_past_its_ends_counts(tmp_path):
    """A round left end reaches further left than either end of its arc."""
    p = dxf(tmp_path / 'round.dxf',
            lines=[((0, 0), (20, 0)), ((20, 0), (20, 10)), ((20, 10), (0, 10))],
            arcs=[((0, 5), 5, 90, 270)])
    assert dxf_polygon(p).bounds == pytest.approx((0, 0, 25, 10), abs=1e-6)


@pytest.fixture
def pen():
    """A function that makes a Drawer with this origin, which keeps the ends of the lines and arcs
    that it would have KiCad draw: in nanometres, as KiCad gets them."""
    from kicad_harness.pcb._ipc import Session
    from kicad_harness.pcb._shared import draw, driver

    class Pen(draw.Drawer):
        def __init__(self, *origin):
            super().__init__(None, origin)
            self.ends = []

        def segment(self, a, b, layer, width):
            self.ends += [(p.x, p.y) for p in (self.pt(*a), self.pt(*b))]

        def arc3(self, a, mid, b, layer, width):
            self.segment(a, b, layer, width)
    token = driver.bindings.set(lambda: Session)
    yield Pen
    driver.bindings.reset(token)


def slot(folder):
    """A DXF of a slot at 20 degrees, written with four decimals, and its lines: an arc's end,
    worked out from its centre and angle, is up to 0.1 um from the line's."""
    cos, sin = math.cos(math.radians(20)), math.sin(math.radians(20))

    def at(x, y):
        return round(x * cos - y * sin, 4), round(x * sin + y * cos, 4)
    lines = [(at(0, -5), at(30, -5)), (at(30, 5), at(0, 5))]
    return dxf(folder / 'slot.dxf', lines, arcs=[
        (at(30, 0), 5, 290, 110), (at(0, 0), 5, 110, 290)]), lines


def test_neighbours_in_a_dxf_end_at_one_point(tmp_path, pen):
    """On Edge.Cuts an arc ends where its line does, and the line where the DXF has it."""
    path, lines = slot(tmp_path)
    draw = pen(100.0, 50.0)
    draw.dxf_outline(path)
    assert len(draw.ends) == 8 and set(Counter(draw.ends).values()) == {2}
    for ((x0, y0), (x1, y1)), a, b in zip(lines, draw.ends[::2], draw.ends[1::2]):
        assert math.dist(a, b) == pytest.approx(math.dist((x0, y0), (x1, y1)) * 1e6, abs=2)


@pytest.mark.parametrize('origin, w, h, r', [
    ((36.9, 124.3), 50.3, 67.1, 4.5), ((96.032, 58.15), 82.804, 13.259, 3.2)])
def test_a_rounded_rectangle_is_closed_to_the_nanometre(pen, origin, w, h, r):
    draw = pen(*origin)
    draw.rounded_outline(0, 0, w, h, r, 'Edge.Cuts')
    assert len(draw.ends) == 16 and set(Counter(draw.ends).values()) == {2}


@pytest.mark.parametrize('gap, closed', [(1e-6, True), (0.0099, True), (0.0101, False)])
def test_a_boards_outline_may_have_the_gaps_that_kicad_allows(gap, closed):
    """KiCad's DRC reports invalid_outline from 0.01 mm."""
    ends = [((0, 0), (30, 0)), ((30, gap), (30, 20)), ((30, 20), (0, 20)), ((0, 20), (0, 0))]
    outline = board_outline(parse('(kicad_pcb ' + ' '.join(
        f'(gr_line (start {a} {b}) (end {c} {d}) (layer "Edge.Cuts"))' for (a, b), (c, d) in ends)
        + ')'))
    assert (outline is not None) == closed
    assert not closed or outline.area == pytest.approx(600, abs=0.2)
