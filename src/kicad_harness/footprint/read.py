"""Read a .kicad_mod back: pads, graphic lines, attributes and models, without KiCad.
Handy for 3D model scripts (pin positions) and for checks on hand-drawn footprints.
is_wire_footprint() and is_board_feature() tell from a footprint's name and tags what it is."""
import os
import re
from dataclasses import asdict, dataclass, field

from ..sexpr import find, find_all, footprint_node, parse

GRAPHICS = ('fp_line', 'fp_rect', 'fp_poly', 'fp_circle', 'fp_arc', 'fp_text')
# name prefixes: wire_pads()'s WirePads_1xNN_ / WirePad_1x01_, KiCad's Connector_Wire
WIRE_PADS = ('wirepad', 'solderwire')
# name prefixes of KiCad's other board features (TestPoint, MountingHole ... libraries)
BOARD_FEATURES = ('TestPoint', 'MountingHole', 'Fiducial', 'NetTie', 'SolderJumper')
WIRE_WORD = re.compile(r'(?<![a-z])wire(?![a-z])')
WIRE_PAD_TAG = re.compile(r'(?<![a-z])wire[ _-]?pads?(?![a-z])')


def is_wire_footprint(name, tags=''):
    """True for a wire-pad footprint (a lead soldered to the board): named as wire_pads()
    names it (WirePads_1x03_..., the single WirePad_1x01_...) or as KiCad's Connector_Wire
    library (SolderWire-..., SolderWirePad_...), 'wire' a word of its own in the name
    ('Wire_Solder_16AWG'), or tagged 'wire pad' (wire_pads() tags it so under any name).
    'wire' inside another word (a vendor called BatWireless) is not one, and nor are the
    tags of a part that has wires ('discrete wire terminal', 'flat-wire' inductors)."""
    short = name.split(':', 1)[-1].lower()
    return (short.startswith(WIRE_PADS) or WIRE_WORD.search(short) is not None
            or WIRE_PAD_TAG.search((tags or '').lower()) is not None)


def is_board_feature(name, tags=''):
    """True for a footprint that is part of the board, not a part on it: a wire pad, test
    point, mounting hole, fiducial, net tie or solder jumper.  The house places nothing
    there, and it needs no 3D model."""
    return (name.split(':', 1)[-1].startswith(BOARD_FEATURES)
            or is_wire_footprint(name, tags))


@dataclass
class PadInfo:
    num: str
    type: str                 # smd / thru_hole / np_thru_hole / connect
    shape: str                # rect / roundrect / circle / oval / custom ...
    x: float
    y: float
    w: float
    h: float
    rot: float = 0.0
    drill: float = None
    layers: tuple = ()
    heatsink: bool = False
    rratio: float = 0.0       # roundrect corner radius / the shorter side

    @property
    def signal(self):
        """A numbered smd pad with paste: a signal pin (not an EP or a via)."""
        return self.type == 'smd' and bool(self.num) and 'F.Paste' in self.layers \
            and not self.heatsink


@dataclass
class FootprintInfo:
    name: str
    descr: str = ''
    tags: str = ''
    attr: tuple = ()
    pads: list = field(default_factory=list)
    lines: list = field(default_factory=list)      # [(layer, (x0, y0), (x1, y1))]
    graphics: list = field(default_factory=list)   # [dict(kind, layer, width, pts)]
    models: list = field(default_factory=list)

    def as_dict(self):
        d = asdict(self)
        d['pads'] = [asdict(p) for p in self.pads]
        return d

    def on(self, layer):
        return [g for g in self.graphics if g['layer'] == layer]

    def lines_on(self, layer):
        return [(a, b) for l, a, b in self.lines if l == layer]


def read_pads(node):
    """[PadInfo] of a footprint node, from a .kicad_mod or a board file (where `rot` holds the
    footprint's own angle too)."""
    pads = []
    for p in find_all(node, 'pad'):
        at = find(p, 'at')
        size = find(p, 'size')
        drill = find(p, 'drill')
        d = None
        if drill:
            nums = [x for x in drill[1:] if isinstance(x, (int, float))]
            d = float(nums[0]) if nums else None
        prop = find(p, 'property')
        rr = find(p, 'roundrect_rratio')
        pads.append(PadInfo(
            num=str(p[1]), type=str(p[2]), shape=str(p[3]), x=float(at[1]), y=float(at[2]),
            rot=float(at[3]) if len(at) > 3 else 0.0, w=float(size[1]), h=float(size[2]),
            drill=d, layers=tuple(str(x) for x in (find(p, 'layers') or [None])[1:]),
            heatsink=bool(prop and str(prop[1]) == 'pad_prop_heatsink'),
            rratio=float(rr[1]) if rr else 0.0))
    return pads


def pad_numbers(node):
    """The numbers of a footprint node's pads (paste windows and plain holes have none)."""
    return {str(p[1]) for p in find_all(node, 'pad')} - {''}


def missing_models(node, project_dir):
    """[path] of the 3D models that a footprint node names and that aren't there, as files or
    embedded in it."""
    from ..libraries import model_file
    inside = {f'kicad-embed://{find(f, "name")[1]}'
              for f in find_all(find(node, 'embedded_files') or [], 'file')}
    return [m[1] for m in find_all(node, 'model')
            if m[1] not in inside and not os.path.isfile(model_file(m[1], project_dir))]


def read_node(path):
    """The footprint node of a .kicad_mod file."""
    with open(path, encoding='utf-8') as f:
        node = footprint_node(parse(f.read()))
    if node is None:
        raise ValueError(f'{path}: no footprint')
    return node


def read_footprint(path):
    t = read_node(path)
    info = FootprintInfo(name=t[1])
    for key in ('descr', 'tags'):
        n = find(t, key)
        if n:
            setattr(info, key, n[1])
    a = find(t, 'attr')
    info.attr = tuple(str(x) for x in a[1:]) if a else ()
    info.pads = read_pads(t)
    for g in t[1:]:
        if not (isinstance(g, list) and str(g[0]) in GRAPHICS):
            continue
        kind = str(g[0])[3:]
        layer = (find(g, 'layer') or [None, ''])[1]
        stroke = find(g, 'stroke')
        width = float(find(stroke, 'width')[1]) if stroke and find(stroke, 'width') else \
            float((find(g, 'width') or [None, 0])[1])
        if kind == 'poly':
            pts = [(float(x[1]), float(x[2])) for x in find_all(find(g, 'pts') or [], 'xy')]
        elif kind == 'text':
            at = find(g, 'at')
            pts = [(float(at[1]), float(at[2]))] if at else []
        else:
            pts = [(float(n[1]), float(n[2])) for n in
                   (find(g, k) for k in ('start', 'center', 'mid', 'end')) if n]
        info.graphics.append(dict(kind=kind, layer=layer, width=width, pts=pts))
        if kind == 'line':
            info.lines.append((layer, pts[0], pts[-1]))
    info.models = [m[1] for m in find_all(t, 'model')]
    return info


def read_library(pretty):
    """{name: FootprintInfo} of every footprint in a .pretty folder."""
    return {f[:-len('.kicad_mod')]: read_footprint(os.path.join(pretty, f))
            for f in sorted(os.listdir(pretty)) if f.endswith('.kicad_mod')}
