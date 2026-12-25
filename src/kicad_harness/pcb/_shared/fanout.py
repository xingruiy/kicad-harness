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

from ..fanout import (
    POWER_PINS,
    Dogbone,
    FanoutResult,
    _spots,
    pitch_of,
    plan,
    rings,
    unconnected,
)
from .driver import kicad


def power_nets(board):
    """Nets with a power pin (power_in / power_out) anywhere on the board."""
    return {p.GetNetname() for fp in board.GetFootprints() for p in fp.Pads()
            if p.GetPinType() in POWER_PINS and p.GetNetCode() > 0}


def _balls(fp):
    P = kicad()
    pads = [p for p in fp.Pads() if p.GetAttribute() == P.PAD_ATTRIB_SMD]
    if not pads:
        raise ValueError(f'{fp.GetReference()}: no SMD pads to fan out')
    mm = P.ToMM
    return pads, {p.GetNumber(): (mm(p.GetPosition().x), mm(p.GetPosition().y)) for p in pads}


def _near(a, b, tol=0.002):
    return math.dist(a, b) < tol


def _context(board, ref, pitch=None, directions=None):
    P = kicad()
    fp = board.FindFootprintByReference(ref)
    if fp is None:
        raise KeyError(f'{ref}: not on the board')
    pads, balls = _balls(fp)
    c = fp.GetPosition()
    centre = (P.ToMM(c.x), P.ToMM(c.y))
    p_ = pitch or pitch_of(list(balls.values()))
    ang = fp.GetOrientationDegrees()
    unknown = set(directions or ()) - set(balls)
    if unknown:
        raise KeyError(f'{ref}: no balls {sorted(unknown)}')
    return (fp, pads, balls, plan(balls, centre, ang, p_, directions),
            rings(balls, centre, ang, p_), p_)


def _why_not(pad, ring, skip_nets, surface_rings, planes, directions=None):
    """Why a ball gets no dogbone under these settings, or None when it gets one."""
    net = pad.GetNetname()
    if pad.GetNetCode() <= 0 or unconnected(net):
        return 'no net'
    if net in skip_nets:
        return 'net skipped'
    if directions is not None:
        return None if pad.GetNumber() in directions else 'not in the directions'
    if ring[pad.GetNumber()] < surface_rings and net not in planes:
        return 'outer ring: tracked out on the surface'
    return None


def remove_dogbones(board, ref, only=None, pitch=None, directions=None):
    """Take away the dogbones of footprint `ref` (of the balls in `only`, default all): the
    via at a ball's planned via spot on its net (or, when there is none, at another of the
    four spots round the ball with a track from the ball's centre to it), and that track.
    Copper drawn on from a dogbone is kept: when every other track at the via is on the
    footprint's layer, only the via goes (the tracks still meet there); when one is on
    another layer, or another pad of the net touches the via (a part on the other side),
    the dogbone stays.  Returns {'removed': [ball], 'via_only': [ball],
    'kept': [ball]}."""
    P = kicad()
    fp, pads, balls, vias, _, p_ = _context(board, ref, pitch, directions)
    mm = P.ToMM
    layer = fp.GetLayer()
    out = dict(removed=[], via_only=[], kept=[])

    def xy(pt):
        return (mm(pt.x), mm(pt.y))
    tracks = list(board.GetTracks())
    for pad in sorted(pads, key=lambda q: q.GetNumber()):
        n, nc = pad.GetNumber(), pad.GetNetCode()
        if only is not None and n not in only:
            continue
        spot, ball = vias[n], balls[n]

        def at(q):
            return [t for t in tracks if t.Type() == P.PCB_VIA_T and t.GetNetCode() == nc
                    and _near(xy(t.GetPosition()), q)]
        via = at(spot)
        if not via:                     # a dogbone drawn another way: its track says so
            for q in _spots(ball, fp.GetOrientationDegrees(), p_):
                if not _near(q, spot) and at(q) and any(
                        t.Type() != P.PCB_VIA_T and t.GetNetCode() == nc
                        and t.GetLayer() == layer
                        and {_near(xy(t.GetStart()), ball), _near(xy(t.GetEnd()), ball)} ==
                        {True, False}
                        and (_near(xy(t.GetStart()), q) or _near(xy(t.GetEnd()), q))
                        for t in tracks):
                    spot, via = q, at(q)
                    break
        if not via:
            continue
        rv = max(mm(v.GetWidth(layer)) for v in via) / 2

        def touches(t):                 # a track end on the via's copper
            return min(math.dist(xy(t.GetStart()), spot), math.dist(xy(t.GetEnd()), spot)) \
                <= rv + 1e-6
        at = [t for t in tracks if t.Type() != P.PCB_VIA_T and t.GetNetCode() == nc
              and touches(t)]
        neck = [t for t in at if t.GetLayer() == layer and
                (_near(xy(t.GetStart()), ball) or _near(xy(t.GetEnd()), ball))]
        rest = [t for t in at if t not in neck]
        # another pad of the net on the via (a part on the other side, via in pad)
        on_pad = any(q.GetNetCode() == nc and q.HitTest(via[0].GetPosition(), P.FromMM(rv))
                     for f in board.GetFootprints() for q in f.Pads()
                     if not (f.GetReference() == ref and q.GetNumber() == n))
        if on_pad or any(t.GetLayer() != layer for t in rest):
            out['kept'].append(n)
            continue
        for v in via:
            board.Delete(v)
            tracks.remove(v)
        if rest:
            out['via_only'].append(n)
            continue
        for t in neck:
            board.Delete(t)
            tracks.remove(t)
        out['removed'].append(n)
    return out


def dogbones(board, ref, via=(0.4, 0.25), width=0.127, skip_nets=(), pitch=None,
             surface_rings=1, plane_nets=None, directions=None, plane_width=None):
    """Fan out footprint `ref` on an open board: one via and one track per ball that has
    a net.  Left alone: balls with no net or an `unconnected-` net, nets in skip_nets,
    balls with a track end or a via on them already, and signal balls in the outermost
    `surface_rings` rings (tracked out on the surface instead).  plane_nets: nets whose
    outer balls still get a via (default: power_nets(board)).  directions: {ball: 'NE' |
    'NW' | 'SE' | 'SW'}: only these balls, each its own way (rings don't matter then).
    plane_width: the track width on plane nets (default: width).  Returns FanoutResult."""
    P = kicad()
    fp, pads, balls, vias, ring, p_ = _context(board, ref, pitch, directions)
    planes = power_nets(board) if plane_nets is None else set(plane_nets)
    layer = fp.GetLayer()

    tracks = list(board.GetTracks())
    res = FanoutResult(ref, p_)
    for pad in sorted(pads, key=lambda q: q.GetNumber()):
        name, net = pad.GetNumber(), pad.GetNetname()
        why = _why_not(pad, ring, skip_nets, surface_rings, planes, directions)
        if why:
            res.skipped[name] = why
            continue
        if any(t.GetNetCode() == pad.GetNetCode() and
               (pad.HitTest(t.GetPosition()) if t.Type() == P.PCB_VIA_T else
                t.GetLayer() == layer and (pad.HitTest(t.GetStart()) or pad.HitTest(t.GetEnd())))
               for t in tracks):
            res.skipped[name] = 'copper already on the ball'
            continue
        vx, vy = vias[name]
        v = P.PCB_VIA(board)
        v.SetPosition(P.VECTOR2I(P.FromMM(vx), P.FromMM(vy)))
        v.SetWidth(P.FromMM(via[0]))
        v.SetDrill(P.FromMM(via[1]))
        v.SetNet(pad.GetNet())
        board.Add(v)
        t = P.PCB_TRACK(board)
        t.SetStart(pad.GetPosition())
        t.SetEnd(v.GetPosition())
        t.SetWidth(P.FromMM(plane_width if plane_width and net in planes else width))
        t.SetLayer(layer)
        t.SetNet(pad.GetNet())
        board.Add(t)
        res.made.append(Dogbone(name, net, balls[name], (vx, vy)))
    return res


def unwanted(board, ref, skip_nets=(), surface_rings=1, plane_nets=None, directions=None):
    """Balls of `ref` with a net that get no dogbone under these settings."""
    _, pads, _, _, ring, _ = _context(board, ref, directions=directions)
    planes = power_nets(board) if plane_nets is None else set(plane_nets)
    return {p.GetNumber() for p in pads
            if _why_not(p, ring, skip_nets, surface_rings, planes, directions)
            not in (None, 'no net')}


def fanout(pcb, ref, via=(0.4, 0.25), width=0.127, out=None, skip_nets=(), save=True,
           surface_rings=1, plane_nets=None, replace=False, prune=False, directions=None,
           plane_width=None):
    """`kh pcb fanout`: dogbones() on a board file, saved to out (default: in place).
    replace: take the footprint's dogbones away first, then fan out again.  prune: only
    take away the dogbones these settings leave out (e.g. the outer ring's signal balls),
    add none.  Either keeps copper drawn on from a dogbone (remove_dogbones).
    directions / plane_width: as dogbones()."""
    from .build import save_board
    P = kicad()
    board = P.LoadBoard(pcb)
    gone = None
    if prune:
        gone = remove_dogbones(board, ref, unwanted(board, ref, skip_nets, surface_rings,
                                                     plane_nets, directions),
                               directions=directions)
        r = FanoutResult(ref, pitch_of(list(_balls(board.FindFootprintByReference(ref))[1]
                                            .values())))
    else:
        gone = remove_dogbones(board, ref, directions=directions) if replace else None
        r = dogbones(board, ref, via, width, skip_nets, surface_rings=surface_rings,
                     plane_nets=plane_nets, directions=directions, plane_width=plane_width)
    if gone:
        r.removed, r.via_only, r.kept = gone['removed'], gone['via_only'], gone['kept']
    if save and (r.made or r.removed or r.via_only):
        save_board(board, out or pcb)
    return r
