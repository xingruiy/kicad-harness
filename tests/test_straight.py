"""Straight tracks (rule R4): the geometry that the check and the routers share, and the edit that
lays the tracks of a board anew.  No KiCad needed."""
import math
import random

import pytest
from shapely.geometry import LineString, box

from kicad_harness.pcb.router import Grid, simplify
from kicad_harness.pcb.routes import Track
from kicad_harness.pcb.straight import (
    WAYS,
    heads,
    length,
    onto,
    shape,
    squared,
    straighten,
    way,
)

FREE = lambda a, b: True
ANY = lambda way: True


def around(*walls, gap=0.2):
    return lambda a, b: all(LineString([a, b]).distance(w) >= gap for w in walls)


def test_the_eight_directions():
    assert [way((0, 0), (3 * x, 3 * y)) for x, y in WAYS] == list(range(8))
    assert way((0, 0), (10, 1)) is None and way((1, 1), (1, 1)) is None
    assert way((0, 0), (30, 0.004)) == 0                    # what rounding leaves
    assert shape([(0, 0), (4, 0), (5, 1), (5, 5)]) == (2, 2)
    assert shape([(0, 0), (4, 0), (4, 4)]) == (1, 2)
    assert shape([(0, 0), (4, 0), (2, 2)]) is None          # sharper than 90 degrees


def test_an_arc_has_the_directions_of_its_tangents():
    quarter = lambda x: (4 * math.sin(x), 4 - 4 * math.cos(x))
    right = Track('A', 'F.Cu', quarter(0), quarter(math.pi / 2), 0.2, quarter(math.pi / 4))
    assert heads(right) == (0, 2)
    back = Track('A', 'F.Cu', quarter(math.pi / 2), quarter(0), 0.2, quarter(math.pi / 4))
    assert heads(back) == (6, 4)
    part = Track('A', 'F.Cu', quarter(0), quarter(0.6), 0.2, quarter(0.3))
    assert heads(part) == (0, None)


@pytest.mark.parametrize('line, now', [
    ([(0, 0), (3, 0), (4, 1), (6, 1), (7, 0), (10, 0)], [(0, 0), (10, 0)]),            # a bump
    ([(0, 0), (5, 0), (10, 0)], [(0, 0), (10, 0)]),
    ([(0, 0), (4, 0), (5, 1), (5, 5)], None),               # a corner in two bends
    ([(0, 0), (5, 0), (5, 5)], None),                       # and a square one
    ([(0, 0), (4, 0), (8, 4), (12, 4)], None),              # a step
    ([(0, 0), (5, 1), (10, 1)], None),                      # not on the eight directions
])
def test_bends_that_nothing_asks_for(line, now):
    assert straighten(line, FREE) == (now or line)


def test_stairs_become_one_step():
    line = [(0, 0), (5, 0), (6, 1), (7, 1), (8, 2), (9, 2), (10, 3), (15, 3)]
    new = straighten(line, FREE)
    assert shape(line) == (6, 6) and shape(new) == (2, 2)
    assert new[0] == line[0] and new[-1] == line[-1] and length(new) <= length(line) + 1e-6


def test_a_way_round_something_stays():
    bump = [(0, 0), (3, 0), (4, 1), (6, 1), (7, 0), (10, 0)]
    assert straighten(bump, around(box(4.5, -0.5, 5.5, 0.5))) == bump
    assert len(straighten(bump, around(box(4.5, -2, 5.5, -0.3)))) == 2


def test_a_step_to_the_side_goes_where_a_line_between_fits():
    """A step of 0.1 mm between two obstacles that leave room for one straight line, on neither of
    the two that the grid of a router offered."""
    line = [(0, 0), (1, 1), (5, 1), (5.1, 1.1), (9, 1.1), (10, 0.1), (10, -3)]
    fits = around(box(2, 1.27, 3, 2), box(7, 0.3, 8, 0.83))
    assert all(map(fits, line, line[1:]))
    assert not fits((1, 1), (9, 1)) and not fits((1.1, 1.1), (9, 1.1))
    new = straighten(line, fits)
    assert shape(new) == (3, 3) and 1.03 <= new[1][1] == new[2][1] <= 1.07
    assert new[0] == line[0] and new[-2:] == line[-2:] and length(new) <= length(line) + 1e-6


def test_a_step_between_pads_ends_beside_their_centres():
    line, pads = [(0, 0), (4, 0), (4.2, 0.2), (9, 0.2)], (box(-0.2, -0.3, 0.2, 0.3), None)
    assert straighten(line, FREE) == line
    assert straighten(line, FREE, pads=pads) == [(0, 0.2), (9, 0.2)]
    far = [(0, 0), (4, 0), (5, 1), (9, 1)]
    assert straighten(far, FREE, pads=pads) == far


def test_the_ends_keep_their_directions_unless_they_are_free():
    jog = [(0, 0), (5, 0), (6, 1), (10, 1)]
    assert straighten(jog, FREE) == jog
    assert shape(straighten(jog, FREE, ANY, ANY)) == (1, 1)


def test_a_router_takes_two_bends_before_a_square_one():
    cut = [(0, 0), (4, 0), (5, 1), (5, 5)]
    assert straighten(cut, FREE, tidy=True) == cut
    assert straighten([(0, 0), (5, 0), (5, 5)], FREE, ANY, ANY, tidy=True) == [(0, 0), (5, 5)]


def test_a_line_joins_a_pad_beside_its_centre_at_no_odd_angle():
    assert onto([(3, 1), (5, 1)], (1, 1.04), 0.1) == [(1, 1), (3, 1), (5, 1)]
    assert onto([(3, 1), (5, 1)], (1, 1), 0.1) == [(1, 1), (3, 1), (5, 1)]
    turned = (3 - 2 * math.cos(math.radians(20)), 1 - 2 * math.sin(math.radians(20)))
    assert onto([(3, 1), (5, 1)], turned, 0.1)[0] == turned         # a pad at 20 degrees


def test_odd_angles_and_hairpins_are_squared():
    pad = box(0.5, 0.5, 1.5, 1.5)
    assert squared([(1, 1.04), (9, 1)], FREE, (pad, None)) == [(1, 1), (9, 1)]    # in its pad
    assert squared([(1, 1), (9, 3)], FREE, (pad, None)) == [(1, 1), (3, 3), (9, 3)]   # not out
    assert squared([(0, 0), (5, 0), (3, 2), (3, 6)], FREE) == [(0, 0), (2, 2), (3, 2), (3, 6)]
    assert squared([(0, 0), (5, 0), (3, 0), (3, 3)], FREE) == [(0, 0), (3, 0), (3, 3)]
    assert squared([(1, 1), (9, 3)], lambda a, b: False) is None
    assert squared([(0, 0), (5, 0), (0, 0)], FREE) is None                  # out and back
    assert squared([(0, 0), (5, 0), (0, 0), (4, 1), (0, 0)], FREE) is None


@pytest.mark.parametrize('seed', range(8))
def test_what_holds_for_any_line(seed):
    """Lines at random among walls at random, some with odd angles, hairpins and rings: the way that
    comes back starts and ends where the line did, is on the eight directions, no longer, turns
    no more, and its new pieces fit."""
    rng = random.Random(seed)
    for _ in range(60):
        line, k = [(0.0, 0.0)], rng.randrange(8)
        for _ in range(rng.randint(1, 9)):
            k, step = (k + rng.choice((0, 1, -1, 1, -1, 2, -2, 3, 4))) % 8, rng.choice((.05, .5, 2))
            dx, dy = (rng.uniform(-3, 3), rng.uniform(-3, 3)) if rng.random() < 0.15 else (
                WAYS[k][0] * step, WAYS[k][1] * step)
            line.append((round(line[-1][0] + dx, 4), round(line[-1][1] + dy, 4)))
        walls = [box(x, y, x + 0.5, y + 0.5) for x, y in (
            (rng.uniform(-4, 4), rng.uniform(-4, 4)) for _ in range(rng.randint(0, 5)))]
        fits = around(*walls)
        square = squared(line, fits)
        if square is None:
            continue
        new = straighten(square, fits, tidy=rng.random() < 0.5)
        for way_ in (square, new):
            assert shape(way_) is not None, line
            assert math.dist(way_[0], line[0]) < 1e-3 and math.dist(way_[-1], line[-1]) < 1e-3, line
        assert length(new) <= length(square) + 1e-3 and shape(new)[1] <= shape(square)[1], line
        old = LineString(square).buffer(1e-3) if len(square) > 1 else None
        assert old is None or all(fits(a, b) or LineString([a, b]).difference(old).length < 2e-3
                                  for a, b in zip(new, new[1:])) or not all(
                                      map(fits, square, square[1:])), line


def test_the_search_never_turns_sharper_than_90_degrees():
    g = Grid(8, 8, ['F.Cu'], pitch=0.1, clearance=0.2, width=0.2, via_d=0.6)
    g.add(7, 'F.Cu', box(2, 3.9, 6, 4.1))                   # round the end of a wall and back
    path = g.search(1, {(0, 40, 35): 0.0}, {(0, 40, 45): 0.0})
    points = [(i * 0.1, j * 0.1) for i, j in simplify(path)[0][1]]
    assert shape(points) is not None
