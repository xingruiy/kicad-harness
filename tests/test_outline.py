"""Board outlines read from a DXF (kicad_harness.pcb.outline)."""
import math

import pytest

from kicad_harness.pcb.outline import dxf_polygon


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
