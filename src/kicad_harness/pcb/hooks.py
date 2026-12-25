"""Portable API shared by routing and post-build scripts.

Coordinates are millimetres relative to the board origin. Drawing commands
return None, except fill (a zone count). Via helpers return counts.
"""

from dataclasses import dataclass
from typing import Callable, Optional, Protocol

from .fanout import FanoutResult
from .router import PairResult

KEEPOUT_PREFIX = "route: "


class Board(Protocol):
    def positions(self) -> dict:
        """Reference to (u, v, rotation in degrees, 'top' or 'bot')."""
        ...

    def remove_tracks(self, net: str) -> int:
        """Remove the net's tracks and vias before creating any router."""
        ...

    def unfill(self) -> None: ...

    def dogbones(self, ref, **options) -> FanoutResult: ...


@dataclass(frozen=True)
class Placement:
    keepout: dict


@dataclass(frozen=True)
class HookContext:
    spec: object
    board: Board
    draw: "Drawing"
    log: list
    router: Callable[..., "Routing"]
    parts: Optional[dict] = None
    comps: Optional[dict] = None
    pinnet: Optional[dict] = None
    placer: Optional[Placement] = None

    def keepout(self, pts, layers, name, zones=True, tracks=False, vias=False):
        for layer in [layers] if isinstance(layers, str) else layers:
            self.draw.rule_area(
                pts,
                KEEPOUT_PREFIX + name,
                layer,
                footprints=False,
                tracks=tracks,
                vias=vias,
                zones=zones,
            )


class Drawing(Protocol):
    def segment(self, a, b, layer, width=0.1) -> None: ...
    def arc3(self, a, mid, b, layer, width=0.1) -> None: ...
    def arc(self, c, r, a0, a1, layer, width=0.1) -> None: ...
    def rect(self, r, layer, width=0.1) -> None: ...
    def circle(self, u, v, d, layer, width=0.1) -> None: ...
    def rounded_outline(self, u, v, w, h, r, layer, width=0.1) -> None: ...
    def text(self, s, u, v, layer, size=0.6, left=True) -> None: ...
    def rule_area(
        self, pts, name, layer, footprints=True, tracks=False, vias=False, pads=False, zones=False
    ) -> None: ...
    def pad(self, spec) -> tuple: ...
    def point(self, p) -> tuple: ...
    def track(self, pts, net, width, layer="F.Cu") -> None: ...
    def via(self, at, net, d=0.6, drill=0.3) -> None: ...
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
    ) -> None: ...
    def fill(self) -> int: ...
    def model_only(self, ref, u, v, path, z=0.0, rot=(0, 0, 0)) -> None: ...
    def dxf_outline(self, path, layer="Edge.Cuts", width=0.05) -> None: ...


class Routing(Protocol):
    def courtyard(self, ref) -> object: ...
    def outline(self) -> object: ...
    def sync(self) -> int: ...
    def reserve(self, net, layers, region, vias=False) -> None: ...
    def pour(self, pts, net, layers, priority=0, reserve=True, vias=False, **kw) -> None: ...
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
    ) -> int: ...
    def trim(self, net) -> int: ...
    def net(self, net, pads=None, layers=None, cost=None, region=None, via=None) -> int: ...
    def fanout(
        self, net, pad, layers=None, reach=2.0, cost=None, in_pad=False, gap=0.1, corner=0.5
    ) -> int: ...
    def vias(self, points, net, d=None, drill=None) -> int: ...
    def via_field(self, region, net, pitch=1.0, d=None, drill=None, keep=None) -> int: ...
    def return_vias(self, net, ground="GND", within=1.0) -> int: ...
    def stitch(self, net="GND", pitch=10.0, edge=5.0, inset=1.0, region=None) -> int: ...
    def stitch_islands(self, net="GND", links=2, pitch=1.0) -> int: ...
    def pair_class(self, net) -> list: ...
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
    ) -> PairResult: ...
