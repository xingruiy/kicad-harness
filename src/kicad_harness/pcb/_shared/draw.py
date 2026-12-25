"""Points, nets, tracks and vias in board coordinates (u, v): mm from the outline's top-left
corner, v down, placed on KiCad's page at `origin`."""
import math

from .driver import kicad

LEGACY = {'Dwgs.User': 'User.Drawings', 'Cmts.User': 'User.Comments', 'Eco1.User': 'User.Eco1',
          'Eco2.User': 'User.Eco2', 'F.SilkS': 'F.Silkscreen', 'B.SilkS': 'B.Silkscreen',
          'F.CrtYd': 'F.Courtyard', 'B.CrtYd': 'B.Courtyard'}


def layer_id(board, layer):
    """A layer given by id or by name, KiCad's ('User.Drawings') or legacy ('Dwgs.User')."""
    if isinstance(layer, int):
        return layer
    P = kicad()
    names = {layer, LEGACY.get(layer, layer)} | {k for k, v in LEGACY.items() if v == layer}
    for name in names:
        lid = board.GetLayerID(name)
        if lid >= 0:
            return lid
    for lid in range(P.PCB_LAYER_ID_COUNT):
        if P.LayerName(lid) in names or board.GetLayerName(lid) in names:
            return lid
    raise ValueError(f'unknown layer {layer!r}')


class Drawer:
    """A backend adds segment(), arc3(), rect(), circle(), text(), rule_area(), zone(), fill()
    and model_only()."""

    def __init__(self, board, origin=(100.0, 50.0)):
        self.P = kicad()
        self.board, self.origin = board, tuple(origin)
        # the ids (KIID) of the tracks and vias drawn here, in order: a Router on this
        # Drawer takes in those drawn after it was made (by hand or by another router)
        self.drawn = []

    def mm(self, v):
        return self.P.FromMM(v)

    def pt(self, u, v):
        return self.P.VECTOR2I(self.mm(self.origin[0] + u), self.mm(self.origin[1] + v))

    def arc(self, c, r, a0, a1, layer, width=0.1):
        """Arc about c from angle a0 to a1 (degrees, screen y down, a1 > a0)."""
        def at(a):
            return (c[0] + r * math.cos(math.radians(a)), c[1] + r * math.sin(math.radians(a)))
        return self.arc3(at(a0), at((a0 + a1) / 2), at(a1), layer, width)

    def rounded_outline(self, u, v, w, h, r, layer, width=0.1):
        if r <= 0:
            return self.rect((u, v, u + w, v + h), layer, width)
        self.segment((u + r, v), (u + w - r, v), layer, width)
        self.segment((u + w, v + r), (u + w, v + h - r), layer, width)
        self.segment((u + w - r, v + h), (u + r, v + h), layer, width)
        self.segment((u, v + h - r), (u, v + r), layer, width)
        for (cu, cv), a0 in (((u + r, v + r), 180), ((u + w - r, v + r), 270),
                             ((u + w - r, v + h - r), 0), ((u + r, v + h - r), 90)):
            self.arc((cu, cv), r, a0, a0 + 90, layer, width)

    # -------------------------------------------------------------- copper
    def net(self, name):
        """The board's net `name` (KeyError when the board has no such net)."""
        n = self.board.FindNet(name)
        if n is None:
            raise KeyError(f'net {name!r} not on the board')
        return n

    def uv(self, p):
        """Board (u, v) of a KiCad point."""
        return (self.P.ToMM(p.x) - self.origin[0], self.P.ToMM(p.y) - self.origin[1])

    def pad(self, spec):
        """(u, v) of a pad given as 'U1.5' (the pad's centre)."""
        ref, num = spec.split('.', 1)
        fp = self.board.FindFootprintByReference(ref)
        if fp is None:
            raise KeyError(f'{ref}: not on the board')
        pads = [p for p in fp.Pads() if p.GetNumber() == num]
        if not pads:
            raise KeyError(f'{spec}: no such pad')
        return self.uv(pads[0].GetPosition())

    def point(self, p):
        return self.pad(p) if isinstance(p, str) else (float(p[0]), float(p[1]))

    def track(self, pts, net, width, layer='F.Cu'):
        """Tracks through the points (a pad 'U1.5' or (u, v)) on one copper layer; returns
        the segments."""
        P, out = self.P, []
        pts = [self.point(p) for p in pts]
        for a, b in zip(pts, pts[1:]):
            if a == b:
                continue
            t = P.PCB_TRACK(self.board)
            t.SetStart(self.pt(*a))
            t.SetEnd(self.pt(*b))
            t.SetWidth(self.mm(width))
            t.SetLayer(layer_id(self.board, layer))
            t.SetNet(self.net(net))
            self.board.Add(t)
            self.drawn.append(t.m_Uuid.AsString())
            out.append(t)
        return out

    def via(self, at, net, d=0.6, drill=0.3):
        """A through via at a point or pad."""
        P = self.P
        v = P.PCB_VIA(self.board)
        v.SetPosition(self.pt(*self.point(at)))
        v.SetWidth(self.mm(d))
        v.SetDrill(self.mm(drill))
        v.SetNet(self.net(net))
        self.board.Add(v)
        self.drawn.append(v.m_Uuid.AsString())
        return v

    def dxf_outline(self, path, layer='Edge.Cuts', width=0.05):
        """Edge.Cuts from a DXF, its top-left at (0, 0)."""
        from ..outline import dxf_segments
        for s in dxf_segments(path):
            if s[0] == 'line':
                self.segment(s[1], s[2], layer, width)
            else:
                self.arc3(s[1], s[2], s[3], layer, width)
