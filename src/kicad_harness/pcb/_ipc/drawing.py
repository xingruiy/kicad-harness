"""Emit board graphics, rule areas and copper through the running IPC document."""

from pathlib import Path

from kipy.board_types import (
    BoardArc,
    BoardCircle,
    BoardLayer,
    BoardRectangle,
    BoardSegment,
    BoardText,
    Footprint3DModel,
    FootprintInstance,
    Zone,
)
from kipy.geometry import PolygonWithHoles, PolyLineNode, Vector2, Vector3D
from kipy.proto.board import board_types_pb2 as bt

from .._shared.draw import Drawer as CommonDrawer, layer_id
from .views import Area


class Drawer(CommonDrawer):
    def graphic(self, item, layer, width):
        item.layer = layer_id(self.board, layer)
        item.attributes.stroke.width = self.mm(width)
        return self.board.create(item)

    def segment(self, a, b, layer, width=0.1):
        item = BoardSegment()
        item.start, item.end = self.pt(*a), self.pt(*b)
        return self.graphic(item, layer, width)

    def arc3(self, a, mid, b, layer, width=0.1):
        item = BoardArc()
        item.start, item.mid, item.end = self.pt(*a), self.pt(*mid), self.pt(*b)
        return self.graphic(item, layer, width)

    def rect(self, r, layer, width=0.1):
        item = BoardRectangle()
        item.top_left, item.bottom_right = self.pt(*r[:2]), self.pt(*r[2:])
        return self.graphic(item, layer, width)

    def circle(self, u, v, d, layer, width=0.1):
        item = BoardCircle()
        item.center = self.pt(u, v)
        item.radius_point = self.pt(u + d / 2, v)
        return self.graphic(item, layer, width)

    def text(self, s, u, v, layer, size=0.6, left=True):
        t = BoardText()
        t.layer = layer_id(self.board, layer)
        t.value = s
        t.position = self.pt(u, v)
        a = t.attributes
        a.size = Vector2.from_xy_mm(size, size)
        a.mirrored = BoardLayer.Name(t.layer).startswith("BL_B_")
        a.stroke_width = self.mm(max(0.15, size * 0.12) if layer.endswith("SilkS") else size * 0.12)
        a.visible = True
        if left:
            for field, name in [
                ("horizontal_alignment", "HA_LEFT"),
                ("vertical_alignment", "VA_TOP"),
            ]:
                enum = a.proto.DESCRIPTOR.fields_by_name[field].enum_type
                setattr(a, field, enum.values_by_name[name].number)
        self.board.create(t)

    def area(self, pts, layer, name):
        z = Zone()
        z.name = name or ""
        z.layers = [
            layer_id(self.board, l) for l in ([layer] if isinstance(layer, (str, int)) else layer)
        ]
        outline = PolygonWithHoles()
        for p in pts:
            outline.outline.append(PolyLineNode.from_point(self.pt(*p)))
        outline.outline.closed = True
        z.outline = outline
        return z

    def rule_area(
        self, pts, name, layer, footprints=True, tracks=False, vias=False, pads=False, zones=False
    ):
        z = self.area(pts, layer, name)
        z.type = bt.ZT_RULE_AREA
        r = z.rule_area_settings
        r.keepout_footprints = footprints
        r.keepout_tracks = tracks
        r.keepout_vias = vias
        r.keepout_pads = pads
        r.keepout_copper = zones
        item = Area(self.board, z)
        self.board.Add(item)
        return item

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
        z = self.area(pts, layer, name)
        z.net = self.net(net).raw
        z.priority = priority
        z.clearance = self.mm(clearance)
        z.min_thickness = self.mm(min_width)
        z.connection.zone_connection = bt.ZCS_FULL if solid else bt.ZCS_THERMAL
        # kipy 0.9.3's connection.thermal_spokes is a copy: what is set on it never reaches the
        # zone, and KiCad takes 0 mm for both. The message itself is the zone's.
        spokes = z.connection.proto.thermal_spokes
        spokes.gap.value_nm = self.mm(thermal_gap)
        spokes.width.value_nm = self.mm(spoke)
        item = Area(self.board, z)
        self.board.Add(item)
        return item

    def fill(self):
        count = sum(not z.GetIsRuleArea() for z in self.board.zones)
        if count:
            self.board.api.refill_zones()
            self.board.reload_zones()
        return count

    def model_only(self, ref, u, v, path, z=0.0, rot=(0, 0, 0), in_position_files=False):
        f = FootprintInstance()
        f.reference_field.text.value = ref
        f.value_field.text.value = Path(path).name
        f.reference_field.visible = f.value_field.visible = False
        f.attributes.not_in_schematic = True
        f.attributes.exclude_from_bill_of_materials = True
        f.attributes.exclude_from_position_files = not in_position_files
        # KiCad's 3D viewer can be set to hide parts of no type, and kicad-cli renders as it is set
        f.attributes.mounting_style = bt.FMS_SMD
        f.layer = BoardLayer.BL_F_Cu
        f.position = self.pt(u, v)
        model = Footprint3DModel()
        model.filename = str(Path(path).absolute())
        model.offset = Vector3D.from_xyz(0, 0, z)
        model.rotation = Vector3D.from_xyz(*rot)
        model.scale = Vector3D.from_xyz(1, 1, 1)
        model.visible = True
        model.opacity = 1
        f.definition.add_item(model)
        self.board.create(f)
