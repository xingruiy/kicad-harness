"""Board-scoped IPC snapshots. Net codes are local indices, never KiCad file IDs."""

from types import SimpleNamespace

from kipy.board_types import BoardLayer as L, Zone
from kipy.geometry import Vector2
from kipy.proto.common.types import base_types_pb2 as ep
from shapely.affinity import rotate, translate
from shapely.geometry import Point
from shapely.ops import unary_union

from .geometry import Polys, courtyard, paths, polygon, transform, xy


def angle(value):
    return SimpleNamespace(AsDegrees=lambda: value)


class Graphic:
    def __init__(self, raw):
        self.raw = raw

    def GetLayer(self):
        return self.raw.layer

    def GetShape(self):
        return type(self.raw)

    def GetStart(self):
        return self.raw.start

    def GetEnd(self):
        return self.raw.end

    def GetCorners(self):
        return [Vector2.from_xy(*map(round, p)) for p in paths(self.raw)]

    GetRectCorners = GetCorners


class Connected:
    def __init__(self, board, raw):
        self.board = board
        self.raw = raw

    def GetNetname(self):
        return self.raw.net.name if self.raw.net else ""

    def GetNetCode(self):
        return self.board.codes[self.GetNetname()]

    def GetNet(self):
        return self.raw.net

    def GetPosition(self):
        return self.raw.position

    def GetLayer(self):
        return self.raw.layer

    def IsLocked(self):
        return self.raw.locked


class Pad(Connected):
    def __init__(self, fp, raw):
        super().__init__(fp.board, raw)
        self.fp = fp
        self.stack = raw.padstack
        self.outer = (
            self.stack.back_outer_layers if fp.IsFlipped() else self.stack.front_outer_layers
        )
        self.polys = {}

    def GetNumber(self):
        return self.raw.number

    def GetAttribute(self):
        return self.raw.pad_type

    def GetProperty(self):
        return self.raw.fab_property

    def GetParentFootprint(self):
        return self.fp

    def GetLocalClearance(self):
        """nm the pad, else its footprint, asks round its copper (a fiducial's); None: neither."""
        own = self.raw.copper_clearance_override
        return self.fp.raw.overrides.copper_clearance if own is None else own

    def GetDrillSize(self):
        return self.stack.drill.diameter

    def HasHole(self):
        return self.GetDrillSize().x > 0

    def IsOnLayer(self, lid):
        return lid in self.stack.layers

    def IsOnCopperLayer(self):
        return any(L.BL_F_Cu <= l <= L.BL_B_Cu for l in self.stack.layers)

    def GetLayerSet(self):
        return SimpleNamespace(Seq=lambda: self.stack.layers)

    def GetOrientationDegrees(self):
        return self.stack.angle.degrees

    def GetOrientation(self):
        return angle(self.GetOrientationDegrees())

    def GetFPRelativeOrientation(self):
        return angle(self.GetOrientationDegrees() - self.fp.GetOrientationDegrees())

    def GetFPRelativePosition(self):
        return transform(
            self.GetPosition() - self.fp.GetPosition(), -self.fp.GetOrientationDegrees()
        )

    def copper(self, lid):
        return self.stack.copper_layer(lid) or self.stack.copper_layers[0]

    def GetSize(self, lid):
        return self.copper(lid).size

    def GetShape(self, lid):
        return self.copper(lid).shape

    def GetLocalSolderMaskMargin(self):
        return self.outer.solder_mask_settings.solder_mask_margin

    def GetLocalSolderPasteMargin(self):
        return self.outer.solder_paste_settings.solder_paste_margin

    def GetLocalSolderPasteMarginRatio(self):
        return self.outer.solder_paste_settings.solder_paste_margin_ratio

    def GetPinType(self):
        return {ep.EPT_POWER_INPUT: "power_in", ep.EPT_POWER_OUTPUT: "power_out"}.get(
            self.raw.symbol_pin.type, ""
        )

    def GetEffectivePolygon(self, lid, err=0):
        if lid not in self.polys:
            self.board.pad_shapes(lid)
        return self.polys[lid]

    def TransformShapeToPolygon(self, out, lid, grow, *args):
        # The IPC pad shape call already includes aperture expansion on technical layers.
        out.set(self.GetEffectivePolygon(lid).geometry)

    def HitTest(self, q, margin=0):
        return any(
            self.GetEffectivePolygon(lid).geometry.distance(Point(xy(q))) <= margin
            for lid in (L.BL_F_Cu, L.BL_B_Cu)
            if self.IsOnLayer(lid)
        )


class Footprint(Connected):
    def __init__(self, board, raw):
        super().__init__(board, raw)
        self.pads = [Pad(self, p) for p in raw.definition.pads]

    def GetReference(self):
        return self.raw.reference_field.text.value

    def GetValue(self):
        return self.raw.value_field.text.value

    def GetOrientationDegrees(self):
        return self.raw.orientation.degrees

    def IsFlipped(self):
        return self.raw.layer == L.BL_B_Cu

    def GetFPIDAsString(self):
        return str(self.raw.definition.id)

    def GetFPID(self):
        name = self.GetFPIDAsString().split(":")[-1]
        return SimpleNamespace(GetLibItemName=lambda: SimpleNamespace(wx_str=lambda: name))

    def GetBoard(self):
        return self.board

    def Pads(self):
        return self.pads

    def GraphicalItems(self):
        return [Graphic(s) for s in self.raw.definition.shapes]

    def GetCourtyard(self, lid):
        return Polys(courtyard(self.raw, lid))

    def GetBoundingBox(self, *args):
        b = self.board.api.get_item_bounding_box(self.raw)
        return SimpleNamespace(
            GetLeft=lambda: b.pos.x,
            GetTop=lambda: b.pos.y,
            GetRight=lambda: b.pos.x + b.size.x,
            GetBottom=lambda: b.pos.y + b.size.y,
        )

    def Zones(self):
        return [PartArea(self, z) for z in self.raw.definition.items if isinstance(z, Zone)]

    def GetLocalSolderMaskMargin(self):
        return getattr(self.raw.overrides.solder_mask, "solder_mask_margin", None)

    def GetLocalSolderPasteMargin(self):
        return getattr(self.raw.overrides.solder_paste, "solder_paste_margin", None)

    def GetLocalSolderPasteMarginRatio(self):
        return getattr(self.raw.overrides.solder_paste, "solder_paste_margin_ratio", None)


class Area(Connected):
    def IsFilled(self):
        return self.raw.filled

    def GetIsRuleArea(self):
        return self.raw.is_rule_area()

    def GetZoneName(self):
        return self.raw.name

    def IsOnLayer(self, lid):
        return lid in self.raw.layers

    def GetDoNotAllowTracks(self):
        return self.raw.rule_area_settings.keepout_tracks

    def GetDoNotAllowVias(self):
        return self.raw.rule_area_settings.keepout_vias

    def Outline(self):
        return Polys(polygon(self.raw.outline))

    def GetFilledPolysList(self, lid):
        return Polys(unary_union([polygon(p) for p in self.raw.filled_polygons.get(lid, [])]))

    def UnFill(self):
        self.raw.proto.ClearField("filled_polygons")
        self.raw.proto.filled = False
        self.board.api.update_items([self.raw])


class PartArea(Area):
    """A footprint's own zone, which KiCad 11 has in the footprint's frame."""

    def __init__(self, fp, raw):
        super().__init__(fp.board, raw)
        self.fp = fp

    def Outline(self):
        turned = rotate(super().Outline().geometry, -self.fp.GetOrientationDegrees(), origin=(0, 0))
        return Polys(translate(turned, *xy(self.fp.raw.position)))
