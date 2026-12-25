"""Dogbone fan-out of a ball grid (`kh pcb fanout`): beside each ball, a via at the
centre of the four balls around it, offset half a pitch on both axes away from the
package centre (one direction per quadrant), joined to the ball by a short track.

Vias in the same quadrant sit on their own grid, half a pitch off the balls, so each
via is as far from the four balls around it as the grid allows (pitch * sqrt(2) / 2
centre to centre).  Between the quadrants a channel without vias is left free.

The outermost ring (`surface_rings`) has nothing outside it: its signal balls are
tracked straight out on the pad's layer and get no via.  Its balls on a plane net (a net
with a power pin anywhere on the board, or one named in `plane_nets`) still get one.

`directions` ({ball: 'NE' | 'NW' | 'SE' | 'SW'}, in the footprint's frame, N up) replaces
that plan with one chosen per ball, e.g. by an escape router: each listed ball's via goes
to the centre of the four balls on that side, whatever its ring, and the balls not listed
get none."""
import math
from dataclasses import dataclass, field

POWER_PINS = ('power_in', 'power_out')
DIRECTIONS = {'NE': (1.0, -1.0), 'NW': (-1.0, -1.0), 'SE': (1.0, 1.0), 'SW': (-1.0, 1.0)}


@dataclass
class Dogbone:
    pad: str            # ball name, e.g. 'E4'
    net: str
    ball: tuple         # (x, y) mm, KiCad page coordinates
    via: tuple


@dataclass
class FanoutResult:
    ref: str
    pitch: float
    made: list = field(default_factory=list)       # [Dogbone]
    skipped: dict = field(default_factory=dict)    # pad -> why
    removed: list = field(default_factory=list)    # balls whose dogbone was taken away
    via_only: list = field(default_factory=list)   # ... only the via: tracks drawn on stay
    kept: list = field(default_factory=list)       # ... kept: other copper joins at the via

    def as_dict(self):
        return dict(ref=self.ref, pitch=self.pitch, removed=self.removed,
                    via_only=self.via_only, kept=self.kept,
                    made=[dict(pad=d.pad, net=d.net, ball=d.ball, via=d.via)
                          for d in self.made], skipped=self.skipped)


def pitch_of(points):
    """The ball pitch: the smallest distance between two ball centres."""
    best = math.inf
    for i, a in enumerate(points):
        for b in points[i + 1:]:
            d = math.dist(a, b)
            if 1e-6 < d < best:
                best = d
    if best is math.inf:
        raise ValueError('need at least two balls to find the pitch')
    return round(best, 4)


def _frame(angle):
    a = math.radians(angle)
    ca, sa = math.cos(a), math.sin(a)

    def to_local(dx, dy):           # KiCad: y down, a positive angle turns counter-clockwise
        return (dx * ca - dy * sa, dx * sa + dy * ca)

    def to_board(lx, ly):
        return (lx * ca + ly * sa, -lx * sa + ly * ca)
    return to_local, to_board


def plan(balls, centre, angle=0.0, pitch=None, directions=None):
    """Via position for each ball.  balls: {name: (x, y)}; centre: the package centre;
    angle: the footprint's rotation in degrees (KiCad's, counter-clockwise on screen).
    A ball on a centre line (odd grids) goes to the + side of that axis.  directions:
    {name: 'NE' | 'NW' | 'SE' | 'SW'} (footprint frame, N up) for balls whose via goes
    elsewhere.  Returns {name: (x, y)}."""
    p = pitch or pitch_of(list(balls.values()))
    to_local, to_board = _frame(angle)
    directions = directions or {}
    bad = {n: d for n, d in directions.items() if d not in DIRECTIONS}
    if bad:
        raise ValueError(f'directions: {bad}: give NE, NW, SE or SW')
    out = {}
    for name, (x, y) in balls.items():
        lx, ly = to_local(x - centre[0], y - centre[1])
        sx = -1.0 if lx < -1e-6 else 1.0
        sy = -1.0 if ly < -1e-6 else 1.0
        if name in directions:
            sx, sy = DIRECTIONS[directions[name]]
        ox, oy = to_board(sx * p / 2, sy * p / 2)
        out[name] = (round(x + ox, 6), round(y + oy, 6))
    return out


def _spots(ball, angle, pitch):
    """The four via spots round a ball: the centres of the ball quads it is a corner of."""
    _, to_board = _frame(angle)
    out = []
    for sx, sy in DIRECTIONS.values():
        ox, oy = to_board(sx * pitch / 2, sy * pitch / 2)
        out.append((ball[0] + ox, ball[1] + oy))
    return out


def rings(balls, centre, angle=0.0, pitch=None):
    """Ring of each ball counted from the outside of the grid: 0 for the outermost.
    Returns {name: ring}."""
    p = pitch or pitch_of(list(balls.values()))
    to_local, _ = _frame(angle)
    loc = {n: to_local(x - centre[0], y - centre[1]) for n, (x, y) in balls.items()}
    xs = [lx for lx, _ in loc.values()]
    ys = [ly for _, ly in loc.values()]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    return {n: int(round(min(lx - x0, x1 - lx, ly - y0, y1 - ly) / p))
            for n, (lx, ly) in loc.items()}


def unconnected(net):
    return not net or net.startswith('unconnected-') or net.startswith('/unconnected-')


def fanout(pcb, ref, via=(0.4, 0.25), width=0.127, out=None, skip_nets=(), save=True,
           surface_rings=1, plane_nets=None, replace=False, prune=False, directions=None,
           plane_width=None):
    """`kh pcb fanout`: dogbones() on a board file, saved to out (default: in place).
    replace: take the footprint's dogbones away first, then fan out again.  prune: only
    take away the dogbones these settings leave out (e.g. the outer ring's signal balls),
    add none.  Either keeps copper drawn on from a dogbone (remove_dogbones).
    directions / plane_width: as dogbones()."""
    from .backend import current
    return current().escape(pcb, ref, via, width, out, skip_nets, save, surface_rings,
                            plane_nets, replace, prune, directions, plane_width)
