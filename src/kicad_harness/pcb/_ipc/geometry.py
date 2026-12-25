"""Convert IPC geometry into the polygon and bounding box views used by the router."""

import math
from types import SimpleNamespace

from kipy.board_types import BoardArc, BoardCircle, BoardPolygon, BoardRectangle, BoardSegment
from kipy.geometry import Vector2
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union

from ..routes import arc_points


def xy(q):
    return q.x, q.y


def bounds(g):
    if g.is_empty:
        raise ValueError("empty board geometry")
    x, y, u, v = g.bounds
    return SimpleNamespace(
        GetLeft=lambda: x, GetTop=lambda: y, GetRight=lambda: u, GetBottom=lambda: v
    )


def ring(points):
    return SimpleNamespace(
        CPoint=lambda i: Vector2.from_xy(*map(round, points[i])), PointCount=lambda: len(points)
    )


class Polys:
    def __init__(self, g=None):
        self.set(g)

    def set(self, g):
        self.geometry = g
        self.parts = (
            []
            if g is None or g.is_empty
            else [p for p in getattr(g, "geoms", [g]) if p.geom_type == "Polygon"]
        )

    def BBox(self):
        return bounds(self.geometry)

    def OutlineCount(self):
        return len(self.parts)

    def Outline(self, i):
        return ring(list(self.parts[i].exterior.coords)[:-1])

    COutline = Outline

    def HoleCount(self, i):
        return len(self.parts[i].interiors)

    def Hole(self, i, j):
        return ring(list(self.parts[i].interiors[j].coords)[:-1])


def line(points):
    result = []
    for n in points:
        if n.has_arc:
            a = n.arc
            result.extend(arc_points(xy(a.start), xy(a.mid), xy(a.end)))
        else:
            result.append(xy(n.point))
    return result


def polygon(p):
    return Polygon(line(p.outline), [line(h) for h in p.holes]).buffer(0)


def paths(shape):
    if isinstance(shape, BoardSegment):
        return [xy(shape.start), xy(shape.end)]
    if isinstance(shape, BoardRectangle):
        return list(box(*xy(shape.top_left), *xy(shape.bottom_right)).exterior.coords)
    if isinstance(shape, BoardCircle):
        return list(Point(xy(shape.center)).buffer(shape.radius(), 32).exterior.coords)
    if isinstance(shape, BoardArc):
        return arc_points(xy(shape.start), xy(shape.mid), xy(shape.end))
    if isinstance(shape, BoardPolygon):
        return line(shape.polygons[0].outline)
    return []


def courtyard(fp, lid):
    lines = [
        LineString(points)
        for s in fp.definition.shapes
        if s.layer == lid and len(points := paths(s)) >= 2
    ]
    return unary_union(list(polygonize(lines)))


def transform(q, angle):
    rad = math.radians(angle)
    c, s = math.cos(rad), math.sin(rad)
    return Vector2.from_xy(round(q.x * c + q.y * s), round(q.y * c - q.x * s))
