"""Adapt a live board for hooks. Never forward unknown attributes or native items."""

from ..hooks import HookContext, Placement
from .fanout import dogbones


class Board:
    def __init__(self, draw):
        self._draw = draw

    def positions(self):
        from .build import placements

        return placements(self._draw.board, self._draw.origin)

    def remove_tracks(self, net: str):
        board = self._draw.board
        items = [t for t in board.GetTracks() if t.GetNetname() == net]
        for item in items:
            board.Delete(item)
        return len(items)

    def unfill(self):
        for zone in self._draw.board.Zones():
            if not zone.GetIsRuleArea():
                zone.UnFill()

    def dogbones(self, ref, **options):
        return dogbones(self._draw.board, ref, **options)


def hook_context(spec, draw, log, parts=None, comps=None, pinnet=None, placer=None):
    def router(**options):
        from .router import Router

        return Routing(Router(draw, **{"spec": spec, "log": log, **options}))

    positions = None if parts is None else {ref: part.pos for ref, part in parts.items()}
    placement = Placement(placer.keepout) if placer is not None else None
    return HookContext(
        spec, Board(draw), Drawing(draw), log, router, positions, comps, pinnet, placement
    )


class Drawing:
    def __init__(self, engine):
        self._engine = engine

    def segment(self, a, b, layer, width=0.1):
        self._engine.segment(a, b, layer, width)

    def arc3(self, a, mid, b, layer, width=0.1):
        self._engine.arc3(a, mid, b, layer, width)

    def arc(self, c, r, a0, a1, layer, width=0.1):
        self._engine.arc(c, r, a0, a1, layer, width)

    def rect(self, r, layer, width=0.1):
        self._engine.rect(r, layer, width)

    def circle(self, u, v, d, layer, width=0.1):
        self._engine.circle(u, v, d, layer, width)

    def rounded_outline(self, u, v, w, h, r, layer, width=0.1):
        self._engine.rounded_outline(u, v, w, h, r, layer, width)

    def text(self, s, u, v, layer, size=0.6, left=True):
        self._engine.text(s, u, v, layer, size, left)

    def rule_area(
        self, pts, name, layer, footprints=True, tracks=False, vias=False, pads=False, zones=False
    ):
        self._engine.rule_area(pts, name, layer, footprints, tracks, vias, pads, zones)

    def pad(self, spec):
        return self._engine.pad(spec)

    def point(self, p):
        return self._engine.point(p)

    def track(self, pts, net, width, layer="F.Cu"):
        self._engine.track(pts, net, width, layer)

    def via(self, at, net, d=0.6, drill=0.3):
        self._engine.via(at, net, d, drill)

    def zone(
        self,
        pts,
        net,
        layer,
        name=None,
        priority=0,
        clearance=0.25,
        min_width=0.25,
        solid=True,
        thermal_gap=0.3,
        spoke=0.5,
    ):
        self._engine.zone(
            pts, net, layer, name, priority, clearance, min_width, solid, thermal_gap, spoke
        )

    def fill(self):
        return self._engine.fill()

    def model_only(self, ref, u, v, path, z=0.0, rot=(0, 0, 0)):
        self._engine.model_only(ref, u, v, path, z, rot)

    def dxf_outline(self, path, layer="Edge.Cuts", width=0.05):
        self._engine.dxf_outline(path, layer, width)


class Routing:
    def __init__(self, engine):
        self._engine = engine

    def courtyard(self, ref):
        return self._engine.courtyard(ref)

    def outline(self):
        return self._engine.outline()

    def sync(self):
        return self._engine.sync()

    def reserve(self, net, layers, region, vias=False):
        self._engine.reserve(net, layers, region, vias)

    def pour(self, pts, net, layers, priority=0, reserve=True, vias=False, **kw):
        self._engine.pour(pts, net, layers, priority, reserve, vias, **kw)

    def connect(
        self,
        net,
        a,
        b,
        layers=None,
        width=None,
        cost=None,
        region=None,
        via=None,
        to_copper=False,
        goal_layers=None,
    ):
        return self._engine.connect(
            net, a, b, layers, width, cost, region, via, to_copper, goal_layers
        )

    def trim(self, net):
        return self._engine.trim(net)

    def net(self, net, pads=None, layers=None, cost=None, region=None, via=None):
        return self._engine.net(net, pads, layers, cost, region, via)

    def fanout(
        self, net, pad, layers=None, reach=2.0, cost=None, in_pad=False, gap=0.1, corner=0.5
    ):
        return self._engine.fanout(net, pad, layers, reach, cost, in_pad, gap, corner)

    def vias(self, points, net, d=None, drill=None):
        return len(self._engine.vias(points, net, d, drill))

    def via_field(self, region, net, pitch=1.0, d=None, drill=None, keep=None):
        return len(self._engine.via_field(region, net, pitch, d, drill, keep))

    def return_vias(self, net, ground="GND", within=1.0):
        return len(self._engine.return_vias(net, ground, within))

    def stitch(self, net="GND", pitch=10.0, edge=5.0, inset=1.0, region=None):
        return len(self._engine.stitch(net, pitch, edge, inset, region))

    def stitch_islands(self, net="GND", links=2, pitch=1.0):
        return len(self._engine.stitch_islands(net, links, pitch))

    def pair_class(self, net):
        return self._engine.pair_class(net)

    def pair(
        self,
        p,
        n,
        a,
        b,
        layers=None,
        width=None,
        gap=None,
        via_gap=None,
        max_skew=None,
        exits=None,
        escape=None,
        cost=None,
        region=None,
        via_cost=None,
        bump=None,
        return_via=None,
    ):
        return self._engine.pair(
            p,
            n,
            a,
            b,
            layers,
            width,
            gap,
            via_gap,
            max_skew,
            exits,
            escape,
            cost,
            region,
            via_cost,
            bump,
            return_via,
        )
