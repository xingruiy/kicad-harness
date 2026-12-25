"""Map the shared placement and routing algorithms to KiCad IPC objects."""

from pathlib import Path
from types import SimpleNamespace

from kipy.board_types import ArcTrack, BoardLayer as L, Via
from kipy.util.units import from_mm
from shapely.affinity import scale
from shapely.geometry import LineString, Point

from ...rules.board import board_outline
from ...sexpr import find, parse
from ..routes import arc_points
from .geometry import Polys, polygon, xy
from .views import Area, Connected, Footprint


class Conductor(Connected):
    @property
    def m_Uuid(self):
        return SimpleNamespace(AsString=lambda: self.raw.id.value)

    def Type(self):
        return type(self.raw)

    def GetStart(self):
        return self.raw.start

    def GetEnd(self):
        return self.raw.end

    def GetWidth(self, *args):
        return self.raw.diameter if isinstance(self.raw, Via) else self.raw.width

    def GetDrillValue(self):
        return self.raw.drill_diameter

    def SetStart(self, p):
        self.raw.start = p

    def SetEnd(self, p):
        self.raw.end = p
        if self in self.board.tracks:
            self.board.api.update_items([self.raw])

    def SetWidth(self, w):
        if isinstance(self.raw, Via):
            self.raw.diameter = w
        else:
            self.raw.width = w

    def SetDrill(self, d):
        self.raw.drill_diameter = d

    def SetPosition(self, p):
        self.raw.position = p

    def SetLayer(self, lid):
        self.raw.layer = lid

    def SetNet(self, net):
        self.raw.net = getattr(net, "raw", net)

    def HitTest(self, q):
        if isinstance(self.raw, Via):
            shape = Point(xy(self.raw.position))
        elif isinstance(self.raw, ArcTrack):
            shape = LineString(
                arc_points(xy(self.raw.start), xy(self.raw.mid), xy(self.raw.end), step=1)
            )
        else:
            shape = LineString([xy(self.raw.start), xy(self.raw.end)])
        return shape.distance(Point(xy(q))) <= self.GetWidth() / 2


class Board:
    def __init__(self, api, path):
        self.api = api
        self.path = Path(path)
        self.tree = parse(self.path.read_text())
        self.nets = {n.name: n for n in api.get_nets()}
        self.codes = {"": 0, **{n: i + 1 for i, n in enumerate(sorted(self.nets)) if n}}
        self.layers = sorted(l for l in api.get_enabled_layers() if L.BL_F_Cu <= l <= L.BL_B_Cu)
        self.fps = [Footprint(self, f) for f in api.get_footprints()]
        self.tracks = [Conductor(self, t) for t in [*api.get_tracks(), *api.get_vias()]]
        self.deleted = set()  # the ids of the items Delete() took off, as a hook does
        self.asked = {}  # {id: net name} of the tracks and vias Add() drew, as asked for
        self.reload_zones()

    def reload_zones(self):
        self.zones = [Area(self, z) for z in self.api.get_zones()]

    def GetFootprints(self):
        return self.fps

    def FindFootprintByReference(self, ref):
        return next((f for f in self.fps if f.GetReference() == ref), None)

    def GetTracks(self):
        return self.tracks

    def Zones(self):
        return self.zones

    def GetFileName(self):
        return str(self.path)

    def GetLayerName(self, lid):
        return L.Name(lid)[3:].replace("_", ".")

    def GetLayerID(self, name):
        try:
            return L.Value("BL_" + name.replace(".", "_"))
        except ValueError:
            return -1

    def GetEnabledLayers(self):
        return SimpleNamespace(CuStack=lambda: self.layers)

    def FindNet(self, name):
        if name in self.nets:
            return SimpleNamespace(raw=self.nets[name], GetNetCode=lambda: self.codes[name])

    def GetNetsByName(self):
        return {n: self.FindNet(n) for n in self.nets}

    def GetBoardPolygonOutlines(self, ps, *args):
        g = board_outline(self.tree)
        if g is None:
            return False
        ps.set(scale(g, 1e6, 1e6, origin=(0, 0)))
        return True

    def GetDesignSettings(self):
        m = find(find(self.tree, "setup") or [], "pad_to_mask_clearance")
        return SimpleNamespace(m_SolderMaskExpansion=from_mm(m[1]) if m else 0)

    def pad_shapes(self, lid):
        pads = [p for f in self.fps for p in f.pads if p.IsOnLayer(lid)]
        shapes = self.api.get_pad_shapes_as_polygons([p.raw for p in pads], lid)
        if len(shapes) != len(pads):
            raise RuntimeError("KiCad returned incomplete pad polygons")
        for pad, shape in zip(pads, shapes):
            pad.polys[lid] = Polys(polygon(shape))

    def create(self, item):
        """Create one item and return KiCad's copy.  KiCad answers an item it rejects, such
        as one on a layer the board doesn't have, with the item as sent: without an id."""
        (made,) = self.api.create_items([item])
        if not made.id.value:
            layer = getattr(item, "layer", None)
            where = f" on {self.GetLayerName(layer)}" if layer else ""
            raise RuntimeError(f"KiCad rejected a {type(item).__name__}{where}")
        return made

    def Add(self, item):
        net = item.GetNetname()
        item.raw = self.create(item.raw)
        if isinstance(item, Conductor):
            self.tracks.append(item)
            self.asked[item.raw.id.value] = net
        elif isinstance(item, Area):
            self.zones.append(item)

    def Delete(self, item):
        self.api.remove_items([item.raw])
        self.deleted.add(item.raw.id.value)
        (self.tracks if isinstance(item, Conductor) else self.zones).remove(item)
