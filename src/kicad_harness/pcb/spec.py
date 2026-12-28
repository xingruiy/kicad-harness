"""The placement data of a board that is being made: everything board-specific the builder
needs.  `ctx.place(...)` of a `kh build` program takes it as arguments (new_board()), and it is
gone with the run: no project keeps it and no check reads it.

Coordinates are board mm (u, v) from the outline's top-left corner, v down; rotations are
KiCad's (counter-clockwise degrees); sides are 'top' / 'bot' ('both' for keepouts).
Relative paths start at the project folder.  `kh schema placement` prints the JSON Schema of
what ctx.place() takes (build_schema())."""
import os
import re
from typing import Literal, Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from ..intent import NET_KINDS, ZONE_KINDS
from ..settings import validate
from .setup import OZ_MM, check_rules, netclass_conflicts

Side = Literal['top', 'bot']
Rect = tuple[float, float, float, float]
XY = tuple[float, float]


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


# ISO 7089 washer outside diameters by screw size (mm): what a mounting screw's head
# and washer cover, and so the parts kept out around its hole (rule L4)
WASHERS = {1.6: 4.0, 2: 5.0, 2.5: 6.0, 3: 7.0, 4: 9.0, 5: 10.0, 6: 12.0, 8: 16.0}
# the largest drill each screw size takes (a loose ISO 273 clearance hole, rounded up)
SCREW_HOLES = {1.6: 2.0, 2: 2.6, 2.5: 3.1, 3: 3.7, 4: 4.8, 5: 5.8, 6: 7.0, 8: 9.5}
SCREW_NAME = re.compile(r'(?<![A-Za-z])M(\d+(?:\.\d)?)(?![\d.])')


def screw_size(d, name=''):
    """The metric screw size (3 for M3) a hole of diameter d mm is for: an 'M3' in the
    footprint name, else the smallest size whose clearance hole d fits; None above M8."""
    m = SCREW_NAME.search(name or '')
    if m and float(m.group(1)) in WASHERS:
        return float(m.group(1))
    return next((m for m, hole in sorted(SCREW_HOLES.items()) if d <= hole + 1e-6), None)


def washer_radius(d, name=''):
    """mm from the centre of a mounting hole of diameter d that its screw's washer covers
    (ISO 7089), or d (a hole as wide again) for a hole larger than M8's."""
    m = screw_size(d, name)
    return WASHERS[m] / 2 if m else d


class Hole(Strict):
    """A mounting hole cut in Edge.Cuts, kept clear of courtyards by keep[side] mm from its
    centre, with an optional no-footprint rule area of that radius."""
    at: XY
    d: float
    keep: dict[Side, float] = Field(default_factory=dict, description='mm from the centre '
                                    'kept clear of courtyards on each side (the standoff or '
                                    "head used); not given: the screw's washer (ISO 7089: "
                                    'M2 2.5, M2.5 3, M3 3.5, M4 4.5) on both sides')
    rule_area: Optional[str] = Field(None, description='rule-area name; drawn on each side '
                                     'in rule_area_sides')
    rule_area_sides: list[Side] = Field(default_factory=lambda: ['top'])

    def kept(self):
        """{side: mm kept clear from the centre}: `keep`, else the washer on both sides."""
        if self.keep:
            return dict(self.keep)
        r = washer_radius(self.d)
        return {'top': r, 'bot': r}


class Outline(Strict):
    """Either a DXF of lines and arcs (its top-left becomes (0, 0); ends up to 0.01 mm apart are
    joined) or a w x h rectangle with corner radius."""
    dxf: Optional[str] = None
    size: Optional[XY] = Field(None, description='(w, h) of a rectangular board')
    corner: float = 0.0
    holes: list[Hole] = Field(default_factory=list)
    width: float = 0.05

    @model_validator(mode='after')
    def one_source(self):
        if bool(self.dxf) == bool(self.size):
            raise ValueError('outline needs exactly one of dxf or size')
        return self


class Keepout(Strict):
    side: Literal['top', 'bot', 'both']
    rect: Rect


class Fixed(Strict):
    """A part placed by hand: ICs, connectors, big parts."""
    # left out: where it stands on the `onto` board (a part placed in KiCad), rot and side too
    at: Optional[XY] = Field(None, description='where it goes; a new board needs it')
    rot: float = 0
    side: Side = 'top'
    overhang: bool = Field(False, description='sits at or past the board edge on purpose (a '
                           "connector's mating face, a part at an enclosure cut-out): no "
                           'edge clearance (L4)')
    lock: bool = Field(False, description='lock it in KiCad (a part the outside world '
                       'places, L1): later edits leave it where it stands, as every part '
                       'locked there')
    collide: bool = Field(True, description='false: its courtyard is not checked against '
                          'other parts; give its on-board area as keepouts instead')
    keepouts: list[Keepout] = Field(default_factory=list)
    far_side: Literal['auto', 'courtyard', 'none'] = Field(
        'auto', description='what it blocks on the other side: auto = its pads that reach'
        ' it (through-hole, plated or not, and SMD pads on the far copper, as on a'
        ' double-sided wire pad), and its courtyard if it is a via IC or a mounting hole;'
        ' courtyard = the whole courtyard')


class Member(Strict):
    """A part of a group placed automatically, in list order, near the pins it connects to
    (or the `near` pins, e.g. 'U3.J4').  A part in `fixed` keeps its place; with `near`
    pins it is still measured to them (L2), as a support part placed by hand."""
    ref: str
    side: Side = 'top'
    near: list[str] = Field(default_factory=list)
    max_distance: Optional[float] = Field(None, gt=0, description='mm; overrides the '
                                          "spec's max_distance for this part")

    @field_validator('near')
    @classmethod
    def ref_pin(cls, v):
        for p in v:
            if '.' not in p:
                raise ValueError(f'near pin {p!r} must be REF.PIN, e.g. U3.J4')
        return v


class Figure(Strict):
    """The datasheet's layout example for this group (pcb layout-compare)."""
    pdf: str
    page: int
    crop: Rect = Field(description='page fractions (x0, y0, x1, y1)')
    caption: str
    view: Literal['pin1', 'board'] = Field('pin1', description="pin1: turn so the IC's pin 1 "
                                           "is top-left, as most datasheets draw; board: keep "
                                           "the board's axes")
    turn: float = Field(0, description='extra turn, degrees CCW')
    seen_from: Literal['auto', 'top', 'below'] = Field(
        'auto', description="auto: a group whose IC is on the bottom is drawn seen from below "
        "(mirrored); top: always as seen from the top, for figures of a bottom side drawn "
        "'viewed from top'; below: always mirrored")


class Group(Strict):
    """An IC and its support parts: one KiCad group, placed as the datasheet's layout
    example shows.  `note` keeps the datasheet's layout rules next to the data."""
    name: str
    ic: Optional[str] = None
    members: list[Union[str, Member]]
    note: list[str] = Field(default_factory=list)
    figure: Optional[Figure] = None

    @field_validator('members')
    @classmethod
    def as_members(cls, v):
        return [Member(ref=m) if isinstance(m, str) else m for m in v]


NOISY_ZONES = ('switching',)            # their parts are kept `separation` from ...
QUIET_ZONES = ('analog', 'rf')          # ... these zones' parts (rule L3)


class Zone(Strict):
    """A functional zone of the board (rule L3): a placement region, not a split plane.
    Its parts are `parts` and the members of `groups`; the placer keeps them inside
    `rects`, and `kh check` warns about a part outside them."""
    name: str
    kind: Literal[ZONE_KINDS] = Field('other', description='switching: kept `separation` '
                                      'from analog and rf zones and crystals; ' +
                                      ', '.join(ZONE_KINDS))
    rects: list[Rect] = Field(min_length=1, description='(u0, v0, u1, v1), board mm: '
                              'together one contiguous region')
    parts: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list, description="names of `groups` whose "
                              'members are in this zone')


class FiducialMark(Strict):
    """A global fiducial (rule L8): a board-only footprint FIDn that the build adds."""
    at: XY
    side: Side = 'top'


class Reserved(Strict):
    """Space kept clear for something without a footprint (a plug, a mounting hole),
    outlined on Dwgs.User."""
    label: str
    side: Literal['top', 'bot', 'both']
    rects: list[Rect]


class Drawing(Strict):
    """Graphics on any layer (mechanical context on User.Comments, notes on Dwgs.User).
    kind rect: rect; circle: at, d; segment: a, b; text: at, text, size; rounded: rect
    (u, v, w, h) + r; polygon: pts."""
    kind: Literal['rect', 'circle', 'segment', 'text', 'rounded', 'polygon']
    layer: str = 'User.Comments'
    width: float = 0.1
    rect: Optional[Rect] = None
    at: Optional[XY] = None
    d: Optional[float] = None
    a: Optional[XY] = None
    b: Optional[XY] = None
    r: float = 0.0
    text: Optional[str] = None
    size: float = 0.7
    pts: list[XY] = Field(default_factory=list)


FAST_KINDS = ('clock', 'high_speed', 'pair')     # a return via at each via (rule R5)
CRITICAL_KINDS = FAST_KINDS + ('switching', 'analog')   # over unbroken plane (rule R5)


class NetClass(Strict):
    """A net class written to the project file (rule R0): name 'Default' sets the class
    every other net falls in; nets are KiCad net name patterns, matched against the
    full net name as KiCad does ('/power/+24V', '*/SW_*').  Its track width and clearance
    hold on the whole net, but at a part whose pads can't take them the board's custom rules
    neck them down (setup.necks())."""
    name: str
    clearance: float = 0.2
    track_width: float = 0.25
    via_diameter: float = 0.6
    via_drill: float = 0.3
    nets: list[str] = Field(default_factory=list)
    kind: Optional[Literal[NET_KINDS]] = Field(
        None, description='what the class carries (rule R0), which the routing checks '
        'read: power (give `current`), switching (switch nodes), clock and high_speed '
        '(a return via at each via, over unbroken plane), pair, analog (over unbroken '
        'plane), high_voltage, general; not given: told from the net names (SW, CLK, '
        "pairs' suffixes, the power symbols' rails).  kicad-harness's own, not written "
        'to KiCad')
    current: Optional[float] = Field(None, gt=0, description='A, the most any net of the '
                                     'class carries (rules R0, R3): `kh check` holds its '
                                     'track width to IPC-2221 for it on each layer, the '
                                     'vias its whole current passes to that current, and '
                                     "reports each net's voltage drop.  kicad-harness's "
                                     'own, not written to KiCad')
    diff_pair_width: Optional[float] = Field(None, gt=0, description='mm, each line of a '
                                             'differential pair of this class (rule R2); '
                                             'with diff_pair_gap, from the house\'s '
                                             'impedance calculator for the stack-up')
    diff_pair_gap: Optional[float] = Field(None, gt=0, description='mm, edge to edge '
                                           'between the two lines of a pair')
    diff_pair_via_gap: Optional[float] = Field(None, gt=0, description='mm, edge to edge '
                                               "between a pair's two vias")
    max_skew: Optional[float] = Field(None, ge=0, description='mm, the most a pair\'s two '
                                      'lines may differ in length (rule R2): `Router.pair` '
                                      'adds bumps to the shorter line beyond it and `kh '
                                      "check` warns; kicad-harness's own, not written to KiCad")

    @model_validator(mode='after')
    def pair_width_and_gap(self):
        if (self.diff_pair_width is None) != (self.diff_pair_gap is None):
            raise ValueError(f'net class {self.name}: give diff_pair_width and diff_pair_gap '
                             'together')
        return self


class DrcExclusion(Strict):
    """A DRC finding accepted on purpose (rule M1: understood, excluded with a comment):
    every violation of `type` whose items name all of `refs` is written to the project
    file's DRC exclusions with the comment."""
    type: str = Field(description="DRC check name, as kicad-cli reports it "
                      "('pth_inside_courtyard', 'clearance', ...)")
    refs: list[str] = Field(min_length=1, description='references the violation names')
    comment: str = Field(min_length=1, description='why it is accepted')


class Dielectric(Strict):
    """One ply of dielectric between two copper layers, from the house's stack-up table."""
    kind: Literal['prepreg', 'core'] = Field(description='prepreg or core')
    thickness: float = Field(gt=0, description='mm')
    epsilon_r: float = Field(4.5, gt=1, description="relative permittivity, the house's")
    material: str = Field('FR4', description="the house's name for it, e.g. '3313' or '7628'")
    loss_tangent: float = Field(0.02, ge=0)


class Stackup(Strict):
    """The board's stack-up (rule R0)."""
    copper: list[float] = Field(min_length=1, description='copper weight in oz per layer, '
                                'F.Cu first; one value: every layer')
    thickness: float = Field(1.6, gt=0, description='board thickness, mm; without '
                             '`dielectrics`, the dielectrics share what the copper leaves '
                             '(placeholders: the house sets them)')
    dielectrics: Optional[list[Union[Dielectric, list[Dielectric]]]] = Field(
        None, description="the house's stack-up table (the one ordered, whose impedance "
        'the pairs were sized for), F.Cu side first: one entry per gap between copper '
        'layers, a list for a gap of several plies.  The board is then as thick as its '
        'copper and dielectrics; `thickness`, if given, must agree within 10 %')

    @property
    def gaps(self):
        """[[Dielectric]] per gap, F.Cu side first, or None."""
        if self.dielectrics is None:
            return None
        return [g if isinstance(g, list) else [g] for g in self.dielectrics]

    def board_thickness(self, copper_mm):
        """The board's thickness for these copper thicknesses (mm, F.Cu first)."""
        if self.gaps is None:
            return self.thickness
        return round(sum(copper_mm) + sum(p.thickness for g in self.gaps for p in g), 4)

    @model_validator(mode='after')
    def dielectrics_fit(self):
        gaps = self.gaps
        if gaps is None:
            return self
        if any(not g for g in gaps):
            raise ValueError('stackup.dielectrics: an empty gap')
        if len(self.copper) > 1 and len(gaps) != len(self.copper) - 1:
            raise ValueError(f'stackup.dielectrics lists {len(gaps)} gaps for '
                             f'{len(self.copper)} copper layers ({len(self.copper) - 1})')
        if 'thickness' in self.model_fields_set and len(self.copper) > 1:
            total = self.board_thickness([x * OZ_MM for x in self.copper])
            if abs(total - self.thickness) > 0.1 * self.thickness:
                raise ValueError(f'stackup: the copper and dielectrics add up to {total:g} '
                                 f'mm, not the {self.thickness:g} mm given')
        return self


class RoutingOptions(Strict):
    """The routing rules' numbers (R2 - R6): the rulebook's defaults.  A datasheet, the
    house or an interface standard may ask for others."""
    decoupling_track: float = Field(1.0, gt=0, description='mm of track between a '
                                    'decoupling capacitor and its IC pin, outside both '
                                    'pads (R2); half again the gap the placement left is '
                                    'allowed too')
    ground_via: float = Field(1.0, gt=0, description="mm, a decoupling capacitor's "
                              'ground pad to its ground via, copper to copper (R2)')
    signal_vias: int = Field(2, ge=0, description='vias on a general signal net (R4)')
    jumper: float = Field(10.0, gt=0, description='mm, the longest bottom-layer jumper of a '
                          'signal on a two-layer board (R4)')
    any_angle: list[str] = Field(default_factory=list, description='nets whose tracks may run '
                                 'at any angle and bend as they like (R4)')
    return_via: float = Field(1.0, gt=0, description='mm, a fast signal\'s via to the '
                              'nearest ground via, copper to copper (R5)')
    plane_neck: float = Field(2.0, gt=0, description='mm, the narrowest neck of the '
                              'ground plane (R5)')
    stitch: float = Field(10.0, gt=0, description='mm between ground stitching vias '
                          'across the board (R6)')
    stitch_edge: float = Field(5.0, gt=0, description='mm between ground stitching vias '
                               'along the board edge (R6)')
    rail_drop: float = Field(0.02, gt=0, description='the most a rail may drop from its '
                             'source to its farthest load, a fraction of its voltage (R3)')
    temp_rise: float = Field(10.0, gt=0, description='C a power track may warm up '
                             '(IPC-2221 widths, R0 and R3)')
    via_current: float = Field(1.0, gt=0, description='A one 0.3 mm via carries (larger '
                               'drills in proportion) (R3)')


class PlacerOptions(Strict):
    step: float = 0.2
    reach: float = 16.0
    near_mode: Literal['only', 'add'] = 'only'
    ground_nets: list[str] = Field(default_factory=lambda: ['GND'])
    rotate_max_pads: int = 4


class Placement(Strict):
    version: Literal[1] = 1
    project: str = Field(description='folder holding the .kicad_pro / .kicad_sch')
    name: Optional[str] = Field(None, description='project name; default: the one '
                                '.kicad_pro in `project`')
    output: Optional[str] = Field(None, description='board file to write; the CLI --out '
                                  'overrides it.  A board edited in KiCad is the source: '
                                  'never point this at it, use `onto`')
    onto: Optional[str] = Field(None, description='a board edited in KiCad to place onto, '
                                'written back to it unless `output` / --out says otherwise: '
                                'its outline, stack-up, settings, copper, drawings and the '
                                'parts the spec does not name stay where they stand; parts '
                                'added to the schematic are added (and must be named), '
                                'values, fields and pad nets follow the schematic.  '
                                '`outline` and `layers` then come from the board')
    origin: XY = (100.0, 50.0)
    paper: Optional[str] = Field(None, description="KiCad page size of a new board ('A4', "
                                 "'A3', 'A2', ...; KiCad's default A4 when not given); "
                                 'an `onto` board keeps its own')
    layers: int = 4
    edge: float = Field(1.0, ge=0, description='mm, courtyard to board edge (rule L4: 3 '
                        'near a V-score, 5 when the panel has no rails), for every part '
                        'but those with `overhang`; `kh check` lets connectors (J, P, CN) '
                        'stand at the edge too, as on a board placed in KiCad')
    gap: float = Field(0.25, ge=0, description='mm, courtyard to courtyard, kept by the '
                       'placer and checked by `kh check` (L4); parts in `fixed` need only '
                       'not overlap to be placed')
    ic_gap: float = Field(0.5, ge=0, description='mm, courtyard to courtyard around an IC '
                          '(U, IC), as `gap`')
    max_distance: float = Field(2.0, gt=0, description='mm, copper to copper: how far a '
                                "group member's pad may be from the pad it serves (its near "
                                "pins, or the group's earlier parts on the same net, as the "
                                'placer measures); `kh check` (L2) warns beyond')
    libraries: dict[str, str] = Field(default_factory=dict,
                                      description='extra nickname -> .pretty paths')
    refresh: list[str] = Field(default_factory=list, description='refs on the `onto` board '
                               'that take their footprint from the library again when its '
                               'copper pads differ from the board\'s copy (sizes, drills, '
                               'numbers), losing what was edited in that copy; name them in '
                               '`fixed` or `groups` too.  A part not listed keeps the '
                               "board's copy, with a warning")
    outline: Optional[Outline] = None
    fixed: dict[str, Fixed] = Field(default_factory=dict)
    via_ics: list[str] = Field(default_factory=list, description='ICs with thermal vias: '
                               'nothing on the far side under them, marked by a rule area')
    groups: list[Group] = Field(default_factory=list, description='parts the placer puts, '
                                'IC by IC; fixed parts need not be in one')
    reserved: list[Reserved] = Field(default_factory=list)
    zones: list[Zone] = Field(default_factory=list, description='the zone map (rule L3): '
                              'each part in one zone, kept inside it')
    separation: float = Field(10.0, ge=0, description='mm, courtyard to courtyard: noisy '
                              'parts (on a switch node, in a switching zone) from quiet ones '
                              '(crystals, analog and rf zones, noise_sensitive) (L3), and '
                              '`hot` parts from heat-sensitive ones (L7); parts of one group '
                              'excepted')
    noise_sensitive: list[str] = Field(default_factory=list, description='refs kept '
                                       '`separation` from noisy parts besides crystals and '
                                       'analog / rf zones (references, analog front ends)')
    hot: list[str] = Field(default_factory=list, description='refs that dissipate '
                           'significant heat (the BOM\'s power column), rule L7')
    heat_sensitive: list[str] = Field(default_factory=list, description='refs kept '
                                      '`separation` from `hot` parts besides the crystals, '
                                      'electrolytics and batteries found by footprint '
                                      '(references, temperature sensors)')
    fiducials: list[FiducialMark] = Field(default_factory=list, description='global '
                                          'fiducials, 3 on each side with parts, not in a '
                                          'line (rule L8)')
    fiducial_footprint: str = 'Fiducial:Fiducial_1mm_Mask2mm'
    drawings: list[Drawing] = Field(default_factory=list)
    netclasses: list[NetClass] = Field(default_factory=list, description='net classes for '
                                       'the project file (rule R0); a class not listed keeps '
                                       'what the project has')
    drc_exclusions: list[DrcExclusion] = Field(default_factory=list, description='DRC '
                                               'findings accepted on purpose, with why')
    placer: PlacerOptions = Field(default_factory=PlacerOptions)
    routing: RoutingOptions = Field(default_factory=RoutingOptions, description="the "
                                    "routing rules' numbers (R2 - R6), for `kh check`")
    post_build: Optional[str] = Field(None, description='file.py:function called with the '
                                      'build context before saving, for board-specific extras')
    route: Optional[str] = Field(None, description='file.py:function that draws the copper: '
                                 'called with a RouteContext on the `onto` board after its '
                                 'tracks, vias and zones are cleared')
    stackup: Optional[Stackup] = Field(None, description='stack-up and copper weights, '
                                       'written before the first track (rule R0)')
    rules: dict[str, float] = Field(default_factory=dict, description='KiCad board '
                                    'constraints (Board Setup > Constraints) above the '
                                    "board house's limits (fab.house: those are written "
                                    'anyway, and `rules` may not go below them); '
                                    'no net class may go below them: min_clearance, '
                                    'min_track_width, min_through_hole_diameter, '
                                    'min_via_diameter, min_via_annular_width, '
                                    'min_hole_to_hole, min_hole_clearance, '
                                    'min_copper_edge_clearance (mm)')

    _base: str = PrivateAttr('.')        # the spec's folder, set by load()

    @model_validator(mode='after')
    def outline_or_onto(self):
        if bool(self.outline) == bool(self.onto):
            raise ValueError('give `outline` for a new board, or `onto` for a board edited in '
                             'KiCad (its own outline is used), not both')
        if not self.onto:
            loose = [r for r, f in self.fixed.items() if f.at is None]
            if loose:
                raise ValueError(f'fixed without `at` (where it stands) needs `onto`: {loose}')
            if self.stackup and len(self.stackup.copper) > 1 \
                    and len(self.stackup.copper) != self.layers:
                raise ValueError(f'stackup.copper lists {len(self.stackup.copper)} layers, '
                                 f'`layers` is {self.layers}')
        check_rules(self.rules)
        names = {g.name for g in self.groups}
        seen = {}
        for z in self.zones:
            unknown = [g for g in z.groups if g not in names]
            if unknown:
                raise ValueError(f'zone {z.name!r}: no group {unknown}')
            for ref in self.zone_parts(z):
                if seen.setdefault(ref, z.name) != z.name:
                    raise ValueError(f'{ref} in zones {seen[ref]!r} and {z.name!r}: one '
                                     'zone each')
        bad = netclass_conflicts(self.netclasses, self.rules)
        if bad:
            raise ValueError('net classes below `rules` (every track or via of them fails '
                             'DRC): ' + '; '.join(bad))
        return self

    def path(self, p):
        return p if p is None or os.path.isabs(p) else os.path.normpath(os.path.join(self._base, p))

    @property
    def project_dir(self):
        return self.path(self.project)

    @property
    def project_name(self):
        if self.name:
            return self.name
        pros = [f for f in os.listdir(self.project_dir) if f.endswith('.kicad_pro')]
        if len(pros) != 1:
            raise ValueError(f'{self.project_dir}: set `name`, found {pros or "no .kicad_pro"}')
        return pros[0][:-len('.kicad_pro')]

    @property
    def schematic(self):
        return os.path.join(self.project_dir, self.project_name + '.kicad_sch')

    def group_of(self, ref):
        return next((g for g in self.groups if any(m.ref == ref for m in g.members)), None)

    def zone_parts(self, zone):
        """The refs of a zone: its `parts` and its groups' members."""
        out = list(zone.parts)
        for g in self.groups:
            if g.name in zone.groups:
                out += [m.ref for m in g.members]
        return list(dict.fromkeys(out))

    def zone_of(self, ref):
        return next((z for z in self.zones if ref in self.zone_parts(z)), None)


def load(path):
    data = yaml.safe_load(open(path, encoding='utf-8'))
    return from_data(data, os.path.dirname(os.path.abspath(path)), path)


def from_data(data, base, source='placement data'):
    """The Placement of a dict, with no file behind it (`kh build`): relative paths are taken
    from the folder `base`, `source` names it in errors."""
    spec = validate(Placement, data, source)
    spec._base = os.path.abspath(base)
    return spec


# what `kh build` fills in itself, and what a project says in [intent]: given with
# the placement data it would be lost with the run
RUN_KEYS = ('version', 'project', 'name', 'output', 'onto', 'refresh', 'post_build', 'route')
INTENT_KEYS = {
    'max_distance': 'intent.placement.max_distance_mm',
    'separation': 'intent.placement.separation_mm',
    'noise_sensitive': 'intent.noise.sensitive', 'hot': 'intent.thermal.hot',
    'heat_sensitive': 'intent.thermal.sensitive', 'routing': 'intent.routing'}
INTENT_CLASS_KEYS = {'kind': 'kind', 'current': 'current_a'}


def build_schema():
    """The JSON Schema of what ctx.place() takes: Placement without what the build sets and
    what [intent] says."""
    schema = Placement.model_json_schema()
    gone = {*RUN_KEYS, *INTENT_KEYS}
    schema.update(title='ctx.place()', description='Arguments of ctx.place() in a `kh build` '
                  'program; new_board() refuses the others',
                  properties={k: v for k, v in schema['properties'].items() if k not in gone},
                  required=['outline'])
    cls = schema['$defs']['NetClass']['properties']
    for k in INTENT_CLASS_KEYS:
        del cls[k]
    schema['$defs'].pop('RoutingOptions', None)
    return schema


def new_board(data, folder, name):
    """The Placement of a new board <name>.kicad_pcb in a project folder, from the placement
    data of one run; ValueError for data that belongs to the run or in [intent]."""
    problems = [f'{k}: set by the build' for k in RUN_KEYS if k in data]
    problems += [f'{k}: declare it as {there} in kicad-harness.toml, where the checks read it'
                 for k, there in INTENT_KEYS.items() if k in data]
    for c in data.get('netclasses') or []:
        get = c.get if isinstance(c, dict) else lambda k, c=c: getattr(c, k, None)
        problems += [f'netclasses {get("name")}: {k}: declare {there} for its nets in '
                     '[intent.nets] of kicad-harness.toml, where the checks read it'
                     for k, there in INTENT_CLASS_KEYS.items() if get(k) is not None]
    if problems:
        raise ValueError('placement data: ' + '; '.join(problems))
    return from_data(dict(data, project='.', name=name, output=f'{name}.kicad_pcb'), folder)
