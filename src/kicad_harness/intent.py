"""What a design requires that its KiCad files don't say: the [intent] table of
kicad-harness.toml, and how it holds against the project as it is.

    [[intent.groups]]                    # which parts serve which part (L2)
    name = "controller supply"
    anchor = "U1"
    members = ["C1", {ref = "C2", near = ["U1.3"], max_distance_mm = 1.0}]

    [intent.thermal]
    hot = ["Q1"]                         # parts that dissipate (L7)

    [intent.nets.VBUS]
    current_a = 2.0                      # the most the net carries (R0, R3)

KiCad's files own what is measured: positions, stack-up, net classes, track widths.  A
limit here says what the measured value has to meet and never stands in for it, so
coordinates, class values, hooks and approvals are refused (forbidden()).

Names are looked up on every run: resolve_intent(project, take_snapshot(project)) matches
references, pads, nets and rule areas against the schematic and the board, a renamed part
by its symbol's identity, and says what is missing, stale or ambiguous and which rules
can't be checked in full for it.  Its `view` holds the matched part only: what the checks
read."""
import fnmatch
import os
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .settings import SettingsError, validate

NET_KINDS = ('power', 'switching', 'clock', 'high_speed', 'pair', 'analog', 'high_voltage',
             'general')
ZONE_KINDS = ('power', 'switching', 'digital', 'high_speed', 'analog', 'rf', 'isolated',
              'io', 'other')


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, allow_inf_nan=False)


# ------------------------------------------------------------------ the TOML
class Member(Strict):
    """A part of a group that needs more said than its reference."""
    ref: str
    support: bool = Field(True, description='false for a functional group member without '
                          'a pin-distance requirement, such as a panel connector')
    near: list[str] = Field(default_factory=list, description='the pads it serves, as '
                            "REF.PAD ('U1.3'); not given: the nearest pad of the group's "
                            'anchor or earlier members on a net it shares')
    max_distance_mm: Optional[float] = Field(None, gt=0, description='copper to copper, for '
                                             'this part (its datasheet asks for less, or '
                                             "allows more, than placement.max_distance_mm)")

    @model_validator(mode='after')
    def support_distance(self):
        if not self.support and (self.near or self.max_distance_mm is not None):
            raise ValueError('near and max_distance_mm require support=true')
        return self

    @field_validator('near')
    @classmethod
    def ref_pad(cls, v):
        for p in v:
            if not all(p.partition('.')[::2]):
                raise ValueError(f'near pad {p!r} must be REF.PAD, e.g. U1.3')
        return v


class Group(Strict):
    """A part and the parts that serve it (L2): decoupling, bootstrap, feedback, crystal."""
    name: str
    anchor: str = Field(description='the part served, e.g. "U1"')
    members: list[Union[str, Member]] = Field(min_length=1, description='references, or '
                                              '{ref, support, near, max_distance_mm}')

    @field_validator('members')
    @classmethod
    def as_members(cls, v):
        return [Member(ref=m) if isinstance(m, str) else m for m in v]


class Zone(Strict):
    """A functional zone (L3).  Its region is the KiCad rule area of the same name on the
    board; its parts are `parts` and the parts of `groups`."""
    name: str = Field(description="the board's rule area of this name is the zone's region")
    kind: Literal[ZONE_KINDS] = Field('other', description='switching keeps its distance '
                                      'from analog and rf: ' + ', '.join(ZONE_KINDS))
    parts: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list, description='names of intent.groups')


class PlacementLimits(Strict):
    """Placement limits; one left out is the rulebook's (L2 - L4, L7)."""
    edge_mm: Optional[float] = Field(None, ge=0, description='courtyard to board edge (L4)')
    gap_mm: Optional[float] = Field(None, ge=0, description='courtyard to courtyard (L4)')
    ic_gap_mm: Optional[float] = Field(None, ge=0, description='courtyard to courtyard around '
                                       'an IC (L4)')
    max_distance_mm: Optional[float] = Field(None, gt=0, description="a group member's pad to "
                                             'the pad it serves, copper to copper (L2)')
    separation_mm: Optional[float] = Field(None, ge=0, description='noisy parts from quiet '
                                           'ones (L3), hot parts from heat-sensitive ones '
                                           '(L7), courtyard to courtyard')
    hole_keep_mm: Optional[float] = Field(None, gt=0, description='kept clear round the centre '
                                          'of each mounting hole, for a standoff or head '
                                          "wider than the screw's washer (L4)")
    overhang: list[str] = Field(default_factory=list, description='references that sit at or '
                                'past the board edge on purpose (L4)')
    rotated: list[str] = Field(default_factory=list, description='references turned off the '
                               '90 degree steps on purpose, as their datasheet asks (L4)')
    bottom: list[str] = Field(default_factory=list, description='references the user agreed to '
                              'have on the bottom, whatever they are (L6: ask first)')


class Thermal(Strict):
    hot: Optional[list[str]] = Field(None, description='references that dissipate '
                                     'significant heat (L7); [] when none does')
    sensitive: list[str] = Field(default_factory=list, description='references kept away from '
                                 'them besides crystals, electrolytics and batteries')
    air_c: float = Field(25, description='the air around the board, in C (load_cases)')
    cooling_w_m2k: Optional[float] = Field(None, gt=0, description='heat each side gives to the '
                                           'air, W/(m2 K): some 10 in still air, 30 to 60 in a '
                                           "stream. With it a steady load case gives the board's "
                                           'temperature (R3)')
    max_board_c: Optional[float] = Field(None, description='the hottest the board may get in a '
                                         'steady load case (R3)')

    @model_validator(mode='after')
    def limit_can_be_checked(self):
        if self.max_board_c is not None and self.cooling_w_m2k is None:
            raise ValueError('max_board_c needs cooling_w_m2k: the temperature follows from it')
        return self


class Noise(Strict):
    sensitive: list[str] = Field(default_factory=list, description='references kept away from '
                                 'switch nodes besides crystals and the analog and rf zones '
                                 '(L3)')


class NetIntent(Strict):
    """What a net carries.  At least one field."""
    kind: Optional[Literal[NET_KINDS]] = Field(None, description='what the routing rules take '
                                               'it for (R0); not given: told from its name')
    current_a: Optional[float] = Field(None, gt=0, description='the most it carries: its class '
                                       'width, tracks, vias and drop are held to it (R0, R3)')
    branch_a: Optional[float] = Field(None, gt=0, description='for a net whose current runs in '
                                      'pours: the most a track of it carries (a branch to a '
                                      'sense pin, a supply pin, a small connector). Its tracks '
                                      'and class width are held to this one, and the pours '
                                      'are solved for the load_cases (R0, R3)')
    max_skew_mm: Optional[float] = Field(None, ge=0, description='the most the two lines of '
                                         'its pair may differ in length (R2)')

    @model_validator(mode='after')
    def says_something(self):
        if self.kind is None and self.current_a is None and self.max_skew_mm is None:
            raise ValueError('give kind, current_a or max_skew_mm')
        if self.branch_a is not None and (self.current_a is None
                                          or self.branch_a > self.current_a):
            raise ValueError('branch_a goes with a current_a, and is no more than it')
        return self


class CurrentPath(Strict):
    """One current through one net, from the parts that feed it to those that take it."""
    net: str = Field(description='a net of the board: its full name, or its last part when one '
                     'net ends in it')
    amps: float = Field(gt=0)
    sources: list[str] = Field(alias='from', min_length=1, description="references ('R1': its "
                               "pads on the net), pads ('J1.3') or patterns ('Q?01'); they share "
                               'the current alike')
    sinks: list[str] = Field(alias='to', min_length=1, description='where it leaves the net, '
                             'named in the same way')


class LoadCase(Strict):
    """A load to solve the copper for (R3): currents that flow at the same time."""
    name: str
    paths: list[CurrentPath] = Field(min_length=1)
    watts: dict[str, Annotated[float, Field(ge=0)]] = Field(
        default_factory=dict, description='what parts dissipate meanwhile, by reference or '
        "pattern (each one that much). The copper's own loss is added")
    steady: bool = Field(True, description='false for a burst: its currents and losses are '
                         "solved, the board's temperature is not")


class RoutingLimits(Strict):
    """Routing limits; one left out is the rulebook's (R2 - R6)."""
    decoupling_track_mm: Optional[float] = Field(None, gt=0, description='track between a '
                                                 'decoupling capacitor and its pin (R2)')
    ground_via_mm: Optional[float] = Field(None, gt=0, description="a decoupling capacitor's "
                                           'ground pad to its via (R2)')
    signal_vias: Optional[int] = Field(None, ge=0, description='vias on a general signal (R4)')
    jumper_mm: Optional[float] = Field(None, gt=0, description='longest bottom jumper on two '
                                       'layers (R4)')
    any_angle: list[str] = Field(default_factory=list, description='nets (patterns) that the '
                                 'user agreed to have at any angle and with bends of any kind, '
                                 'an RF line or a flex for example (R4: ask first)')
    return_via_mm: Optional[float] = Field(None, gt=0, description="a fast signal's via to "
                                           'the nearest ground via (R5)')
    plane_neck_mm: Optional[float] = Field(None, gt=0, description='narrowest neck of the '
                                           'ground plane (R5)')
    stitch_mm: Optional[float] = Field(None, gt=0, description='between stitching vias (R6)')
    stitch_edge_mm: Optional[float] = Field(None, gt=0, description='between stitching vias '
                                            'along the edge (R6)')
    rail_drop_fraction: Optional[float] = Field(None, gt=0, lt=1, description='most a rail may '
                                                'drop, of its voltage: 0.02 is 2 % (R3)')
    temp_rise_c: Optional[float] = Field(None, gt=0, description='a power track may warm up '
                                         '(R0, R3)')
    via_current_a: Optional[float] = Field(None, gt=0, description='one 0.3 mm via carries '
                                           '(R3)')


class Sourced(Strict):
    model_config = ConfigDict(str_strip_whitespace=True)
    id: str = Field(min_length=1, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
    source: str = Field(min_length=1)
    revision: str = Field(min_length=1)


class Package(Sourced):
    kind: Literal['package']
    due: Literal['footprints'] = 'footprints'
    ref: str = Field(min_length=1)
    allowed: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)
    height_mm: float = Field(gt=0)
    clearance_mm: float = Field(gt=0)


class RailBudget(Sourced):
    kind: Literal['rail_budget']
    due: Literal['footprints'] = 'footprints'
    net: str = Field(min_length=1)
    feed: str = Field(min_length=1)
    loads: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)
    capacity_a: float = Field(gt=0)
    reserve_a: float = Field(0, ge=0)

    @model_validator(mode='after')
    def distinct(self):
        if len(set(self.loads + [self.feed])) != len(self.loads) + 1:
            raise ValueError('use distinct feed and load references')
        return self


class Microstrip(Sourced):
    kind: Literal['microstrip']
    due: Literal['footprints'] = 'footprints'
    net: str = Field(min_length=1)
    layer: Literal['F.Cu', 'B.Cu']
    reference: str = Field(min_length=1)
    target_ohm: float = Field(gt=0)
    tolerance: float = Field(gt=0, lt=1)
    basis: Optional[str] = Field(None, min_length=1)


class Probe(Sourced):
    kind: Literal['probe']
    due: Literal['placement'] = 'placement'
    ref: str = Field(min_length=1)
    pad: str = Field(min_length=1)
    net: str = Field(min_length=1)
    face: Literal['top', 'bottom']
    diameter_mm: float = Field(gt=0)
    keepout_mm: float = Field(ge=0, description='free distance from tip to neighbouring parts')


class Assembly(Sourced):
    kind: Literal['assembly']
    due: Literal['fab'] = 'fab'
    variant: str = Field(min_length=1)
    fitted: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list)
    omitted: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list)

    @model_validator(mode='after')
    def distinct(self):
        refs = self.fitted + self.omitted
        if not refs or len(set(refs)) != len(refs):
            raise ValueError('specify distinct parts to fit or omit')
        return self


class ValidationTarget(Sourced):
    """An external obligation, independent of permission to fabricate a prototype."""
    kind: Literal['validation']
    due: Literal['validation'] = 'validation'
    criterion: str = Field(min_length=1)


class OperatingLimit(Sourced):
    """A sourced obligation for a named operating case, checked at routing."""
    case: str = Field(min_length=1)
    due: Literal['routing'] = 'routing'


class BoardTemperature(OperatingLimit):
    """Steady peak against intent.thermal.max_board_c."""
    kind: Literal['thermal']
    unit: Literal['degC'] = 'degC'
    method: Literal['steady_state'] = 'steady_state'


class RailDrop(OperatingLimit):
    """One path against nominal_v times intent.routing.rail_drop_fraction."""
    kind: Literal['rail_drop']
    unit: Literal['V'] = 'V'
    method: Literal['dc'] = 'dc'
    net: str = Field(min_length=1)
    nominal_v: float = Field(gt=0)


Volts = Annotated[float, Field(ge=0)]


class LoadVoltage(OperatingLimit):
    """Loaded DC range for a single source and load. Voltage pairs are [min, max]."""
    kind: Literal['load_voltage']
    unit: Literal['V'] = 'V'
    method: Literal['dc'] = 'dc'
    supply: str = Field(min_length=1)
    return_net: str = Field(min_length=1)
    source_v: tuple[Volts, Volts]
    load_v: tuple[Volts, Volts]
    other_drop_v: Optional[tuple[Volts, Volts]] = Field(
        None, description='bounds on losses outside the copper model, including contacts')
    copper_tolerance: Optional[float] = Field(
        None, ge=0, le=1, description='fractional uncertainty in the modeled DC drop')

    @field_validator('source_v', 'load_v', 'other_drop_v')
    @classmethod
    def ordered(cls, value):
        if value is not None and value[0] > value[1]:
            raise ValueError('give the minimum voltage before the maximum')
        return value


Requirement = Annotated[Union[BoardTemperature, RailDrop, LoadVoltage, Package,
                              RailBudget, Microstrip, Probe, Assembly, ValidationTarget],
                        Field(discriminator='kind')]


class Corner(Strict):
    """Sensitivity relative to a named DC case. Unspecified inputs keep the base value."""
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1)
    case: str = Field(min_length=1)
    load_factor: float = Field(1, gt=0)
    watts_factor: float = Field(1, ge=0)
    air_c: Optional[float] = None
    cooling_w_m2k: Optional[float] = Field(None, gt=0)


Text = Annotated[str, Field(min_length=1)]


class Solver(Strict):
    model_config = ConfigDict(str_strip_whitespace=True)
    tool: Text
    version: Text
    model: Text
    revision: Text
    settings: dict[Text, Union[bool, int, float, Text]] = Field(min_length=1)


class Verification(Strict):
    """A measurement or review to perform separately from release of the board."""
    model_config = ConfigDict(str_strip_whitespace=True)
    id: Text
    requirement: Text
    method: Literal['bench', 'circuit', 'si', 'pi', 'manufacturing', 'investigation']
    procedure: Text
    probe: Optional[Text] = None
    variant: Optional[Text] = None
    unit: Optional[Text] = None
    expected: Optional[tuple[float, float]] = None
    solver: Optional[Solver] = None

    @model_validator(mode='after')
    def complete(self):
        simulated = self.method in ('circuit', 'si', 'pi')
        if simulated != bool(self.solver):
            raise ValueError('specify solver only and always for circuit, si and pi')
        if self.expected is None:
            if simulated or self.method == 'bench' or self.unit:
                raise ValueError('measurement needs an expected range')
        elif not self.unit or self.expected[0] > self.expected[1]:
            raise ValueError('give the unit and the minimum before the maximum')
        return self


class Intent(Strict):
    """[intent]: requirements only.  `groups`, `zones` and `thermal.hot` left out are not
    declared, and the rules that need them are reported as incomplete; an empty list
    declares that there are none."""
    groups: Optional[list[Group]] = None
    zones: Optional[list[Zone]] = None
    placement: PlacementLimits = Field(default_factory=PlacementLimits)
    thermal: Thermal = Field(default_factory=Thermal)
    noise: Noise = Field(default_factory=Noise)
    nets: dict[str, NetIntent] = Field(default_factory=dict, description='by net name: the '
                                       "full name ('/power/+24V'), its last part when one net "
                                       "ends in it ('+24V'), or a pattern ('*/USB_*'); a more "
                                       'exact name wins')
    loads: dict[str, Annotated[float, Field(ge=0)]] = Field(
        default_factory=dict, description='A, the most a part draws from a rail, by reference: '
        'a track that alone feeds such parts is sized for them (R3). A part left out may draw '
        "the rail's whole current_a")
    load_cases: list[LoadCase] = Field(default_factory=list, description='the loads that the '
                                       'pours, tracks and vias are solved for as a network of '
                                       'resistors (R3, kh pcb power): the full load, and the '
                                       'uneven ones')
    ground_nets: Optional[list[str]] = Field(
        None, description='full names, unique short names or explicit patterns. Omit to '
        'infer ground nets from the board. An empty list disables inference.')
    routing: RoutingLimits = Field(default_factory=RoutingLimits)
    tests: list[Verification] = Field(default_factory=list)
    corners: list[Corner] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)

    @model_validator(mode='after')
    def names_agree(self):
        ids = [r.id for r in self.requirements]
        if len(set(ids)) != len(ids):
            raise ValueError('requirement IDs used twice: ' +
                             ', '.join(sorted({i for i in ids if ids.count(i) > 1})))
        probes = {r.id for r in self.requirements if r.kind == 'probe'}
        variants = {r.variant for r in self.requirements if r.kind == 'assembly'}
        if len({t.id for t in self.tests}) != len(self.tests):
            raise ValueError('duplicate test ID')
        for test in self.tests:
            if test.requirement not in ids:
                raise ValueError(f'{test.id} needs a declared requirement')
            if test.probe and test.probe not in probes:
                raise ValueError(f'{test.id} needs a declared probe')
            if test.variant and test.variant not in variants:
                raise ValueError(f'{test.id} needs the active assembly variant')
        if len(variants) > 1:
            raise ValueError('specify one active assembly variant per design')
        for c in self.corners:
            if c.name == 'base' or not any(r.due == 'routing' and r.case == c.case
                                           for r in self.requirements):
                raise ValueError('name each corner distinctly from base and give it an R8 case')
        for what, items in (('corner', self.corners), ('group', self.groups), ('zone', self.zones),
                            ('load case', self.load_cases)):
            names = [x.name for x in items or []]
            twice = sorted({n for n in names if names.count(n) > 1})
            if twice:
                raise ValueError(f'{what} names used twice: {", ".join(twice)}')
        have = {g.name for g in self.groups or []}
        for z in self.zones or []:
            unknown = [g for g in z.groups if g not in have]
            if unknown:
                raise ValueError(f'zone {z.name!r}: no group {", ".join(unknown)}')
        return self


# ------------------------------------------------------------------ what doesn't belong
_CODE = 'no code or generator is named here: the KiCad files are the source'
_WHERE = 'positions and outlines are measured on the board, never declared'
_NATIVE = "KiCad's own setting: change it in the project (Board Setup), it is read from there"
_HISTORY = 'approvals are not project settings (kh confirm, kh waive)'
FORBIDDEN = {
    **dict.fromkeys(('hook', 'hooks', 'post_build', 'route', 'script', 'scripts', 'generator',
                     'generators', 'gen'), _CODE),
    **dict.fromkeys(('at', 'x', 'y', 'xy', 'position', 'positions', 'coordinates', 'rect',
                     'rects', 'pts', 'points', 'outline', 'rot', 'rotation', 'side', 'fixed',
                     'holes', 'keepouts', 'reserved', 'drawings', 'fiducials'), _WHERE),
    **dict.fromkeys(('track_width', 'clearance', 'via_diameter', 'via_drill',
                     'diff_pair_width', 'diff_pair_gap', 'netclass', 'netclasses', 'stackup',
                     'layers', 'thickness', 'rules'), _NATIVE),
    **dict.fromkeys(('confirm', 'confirmed', 'confirmations', 'waive', 'waived', 'waivers',
                     'approved', 'approval', 'approvals', 'history'), _HISTORY),
}


def _dotted(path):
    out = ''
    for k in path:
        out += f'[{k}]' if isinstance(k, int) else ('.' if out else '') + str(k)
    return out


def forbidden(data, root='intent', deep=True):
    """[message] per setting of a table that a project may not declare (FORBIDDEN).  The
    names in intent.nets are nets, whatever they are called.  deep=False: only the table's
    own keys."""
    out = []

    def walk(node, path):
        if isinstance(node, list):
            for i, x in enumerate(node):
                walk(x, path + (i,))
        elif isinstance(node, dict):
            for k, v in node.items():
                if k in FORBIDDEN and path != ('intent', 'nets'):
                    out.append(f'{_dotted(path + (k,))}: {FORBIDDEN[k]}')
                elif deep:
                    walk(v, path + (k,))
    walk(data, (root,))
    return out


def refuse(problems, source):
    """SettingsError listing the problems of a settings file, if there are any."""
    if problems:
        n = len(problems)
        raise SettingsError('\n  '.join([f'{source}: {n} problem{"s" * (n > 1)}'] + problems))


def parse_intent(data, source='[intent]'):
    """The Intent of an [intent] table (a dict), or SettingsError."""
    refuse(forbidden(data), source)
    return validate(Intent, data, source)


# ------------------------------------------------------------------ the native facts
@dataclass(frozen=True)
class Symbol:
    """A part of the schematic: its reference, and the id of each of its units as a
    footprint's (path ...) gives it."""
    ref: str
    ids: frozenset


@dataclass(frozen=True)
class Footprint:
    """A part on the board: its reference there, the id of the symbol it was made from
    ('' for one placed by hand), its pad numbers, and the (pad, net) of the connected ones
    (None: not read, so nothing is concluded from it)."""
    ref: str
    id: str
    pads: frozenset
    nets: Optional[frozenset] = None


@dataclass(frozen=True)
class Snapshot:
    """The native facts that intent is resolved against, read once.  `symbols` is None
    without a schematic, `footprints` without a board."""
    symbols: Optional[tuple] = None
    footprints: Optional[tuple] = None
    nets: frozenset = frozenset()
    areas: dict = field(default_factory=dict)      # rule area name: shapely region, page mm
    rails: frozenset = frozenset()                 # the nets the power symbols name
    missing_sheets: tuple = ()                     # sheet files the hierarchy names, not there


def _symbols(sch):
    from .schematic import symbol_instances
    by_ref = defaultdict(list)
    for s in symbol_instances(sch):
        if s['ref'] and s['ref'][-1] != '?' and s['ref'][0] != '#':
            by_ref[s['ref']].append(s)
    out = []
    for ref, us in by_ref.items():
        units = [u['unit'] for u in us]
        if len(set(units)) == len(units) and len({u['lib_id'] for u in us}) == 1:
            out.append(Symbol(ref, frozenset(u['id'] for u in us if u['id'])))
        else:                       # two parts under one reference, not units of one
            out += [Symbol(ref, frozenset([u['id']] if u['id'] else [])) for u in us]
    return tuple(out)


def _footprints(tree):
    from .sexpr import find, find_all
    out = []
    for fp in find_all(tree, 'footprint'):
        ref = next((str(p[2]) for p in find_all(fp, 'property') if p[1] == 'Reference'), '')
        path = find(fp, 'path')
        pads = [(str(p[1]), find(p, 'net')) for p in find_all(fp, 'pad') if str(p[1])]
        out.append(Footprint(ref, str(path[1]) if path and len(path) > 1 else '',
                             frozenset(n for n, _ in pads),
                             frozenset((n, str(net[-1])) for n, net in pads if net and net[-1])))
    return tuple(out)


def take_snapshot(project, tree=None, copper=None, rails=None):
    """The Snapshot of a project's files as they are now.  `tree` (the parsed board),
    `copper` (pcb.routes.Copper) and `rails`: the caller's own, when it has read them."""
    from .sexpr import parse
    has_sch = os.path.exists(project.schematic)
    if rails is None:
        from .rules.schematic import power_nets
        from .schematic import symbols
        rails = power_nets(symbols(project.schematic)) if has_sch else ()
    parts = _symbols(project.schematic) if has_sch else None
    lost = tuple(project.missing_sheets)
    if not os.path.exists(project.board):
        return Snapshot(parts, rails=frozenset(rails), missing_sheets=lost)
    from shapely.ops import unary_union

    from .pcb.routes import Copper
    if tree is None:
        with open(project.board, encoding='utf-8') as f:
            tree = parse(f.read())
    copper = copper or Copper(tree)
    areas = defaultdict(list)
    for z in copper.zones:
        if z.rule_area and z.name:
            areas[z.name].append(z.outline)
    return Snapshot(parts, _footprints(tree), frozenset(n for n in copper.nets if n),
                    {n: unary_union(gs) for n, gs in areas.items()}, frozenset(rails), lost)


# ------------------------------------------------------------------ the report
@dataclass(frozen=True)
class Target:
    """One name the TOML uses, and what it is in the project.  status: matched, missing
    (nowhere), stale (the part it named has another reference now, or is gone), ambiguous
    (several candidates), unavailable (nothing yet to look it up in)."""
    where: str
    kind: str                 # part | pad | net | area
    name: str
    status: str
    found: tuple = ()         # the board's names for it
    note: str = ''
    rules: tuple = ()


@dataclass(frozen=True)
class Conflict:
    where: str
    message: str
    rules: tuple = ()


@dataclass(frozen=True)
class RuleCoverage:
    """What a rule gets from [intent].  status: complete; incomplete (reasons say what is
    not declared or not found); unavailable (no board yet to look it up on); none (nothing
    declared for it, and nothing on this board asks for it)."""
    rule: str
    status: str
    reasons: tuple = ()


@dataclass(frozen=True)
class IntentReport:
    targets: tuple
    conflicts: tuple
    coverage: tuple
    view: object              # IntentView: what the checks read

    @property
    def matched(self):
        return [t for t in self.targets if t.status == 'matched']

    @property
    def unresolved(self):
        return [t for t in self.targets if t.status != 'matched']

    def incomplete(self, rule):
        """Why `rule` can't be checked in full, [] when it can."""
        return [r for c in self.coverage if c.rule == rule and c.status == 'incomplete'
                for r in c.reasons]

    def as_dict(self):
        plain = lambda x: {k: list(v) if isinstance(v, tuple) else v
                           for k, v in asdict(x).items()}
        return dict(matched=[plain(t) for t in self.matched],
                    unresolved=[plain(t) for t in self.unresolved],
                    conflicts=[plain(c) for c in self.conflicts],
                    coverage=[plain(c) for c in self.coverage])


# ------------------------------------------------------------------ the checks' view
@dataclass(frozen=True)
class NetNeed:
    """What the TOML requires of one net; None where it says nothing."""
    kind: Optional[str] = None
    current: Optional[float] = None
    max_skew: Optional[float] = None
    branch: Optional[float] = None


@dataclass(frozen=True)
class PathView:
    net: str
    amps: float
    sources: tuple
    sinks: tuple


@dataclass(frozen=True)
class CaseView:
    name: str
    paths: tuple
    watts: tuple = ()          # (ref, W)
    steady: bool = True


@dataclass(frozen=True)
class ViewMember:
    ref: str
    near: tuple = ()
    max_distance: Optional[float] = None


@dataclass(frozen=True)
class ViewGroup:
    name: str
    ic: Optional[str]
    members: tuple            # what L2 can measure
    refs: tuple               # every matched part of it, the anchor first


@dataclass(frozen=True)
class ViewZone:
    name: str
    kind: str
    parts: tuple
    groups: tuple
    region: object = None     # the rule area, page mm; None when the board has none


@dataclass(frozen=True)
class ViewPlacer:
    ground_nets: tuple
    near_mode: str = 'only'


@dataclass(frozen=True)
class IntentView:
    """The declared requirements by the board's own names, read-only.  What KiCad owns isn't
    here: the checks measure it."""
    edge: float
    gap: float
    ic_gap: float
    max_distance: float
    separation: float
    hole_keep: Optional[float]
    placer: ViewPlacer
    routing: object
    groups: tuple = ()
    zones: tuple = ()
    hot: tuple = ()
    heat_sensitive: tuple = ()
    noise_sensitive: tuple = ()
    overhang: frozenset = frozenset()
    rotated: frozenset = frozenset()
    bottom: frozenset = frozenset()
    nets: object = field(default_factory=lambda: MappingProxyType({}))    # {full name: NetNeed}
    loads: object = field(default_factory=lambda: MappingProxyType({}))   # {ref: A} (R3)
    load_cases: tuple = ()
    air: float = 25.0
    cooling: Optional[float] = None
    max_board: Optional[float] = None
    fixed: object = field(default_factory=lambda: MappingProxyType({}))   # no part placed by
    #                                              hand is told apart (board.support_distances)

    def group_of(self, ref):
        return next((g for g in self.groups if ref in g.refs), None)

    def zone_parts(self, zone):
        out = list(zone.parts)
        for g in self.groups:
            if g.name in zone.groups:
                out += g.refs
        return list(dict.fromkeys(out))

    def zone_of(self, ref):
        return next((z for z in self.zones if ref in self.zone_parts(z)), None)


# ------------------------------------------------------------------ resolving
def _short(net):
    return net.rsplit('/', 1)[-1]


def _by(items, key):
    out = defaultdict(list)
    for x in items or ():
        out[key(x)].append(x)
    return out


SYNC = 'update the board from the schematic'


class _Resolver:
    """Looks the TOML's names up in a Snapshot and keeps a Target for each."""

    def __init__(self, snap):
        self.snap = snap
        self.targets = []
        self.symbols = _by(snap.symbols, lambda s: s.ref)
        self.owner = {i: s.ref for s in snap.symbols or () for i in s.ids}
        self.placed = _by(snap.footprints, lambda f: f.ref)
        self.by_id = _by((f for f in snap.footprints or () if f.id), lambda f: f.id)
        self.gap = (f' (its sheet file {", ".join(snap.missing_sheets)} is missing)'
                    if snap.missing_sheets else '')

    def keep(self, where, kind, name, status, found=(), note='', rules=()):
        self.targets.append(Target(where, kind, name, status, tuple(found), note,
                                   tuple(rules)))

    def find_part(self, ref):
        """(status, the board's reference or None, note)."""
        snap = self.snap
        if snap.symbols is None and snap.footprints is None:
            return 'unavailable', None, 'no schematic or board yet'
        syms, placed = self.symbols.get(ref, []), self.placed.get(ref, [])
        if len(syms) > 1:
            return 'ambiguous', None, f'{len(syms)} symbols are called {ref}'
        if syms and snap.footprints is None:
            return 'matched', ref, 'not on a board yet'
        mine = [f for i in sorted(syms[0].ids) for f in self.by_id.get(i, [])] if syms else []
        if len(mine) > 1:
            return 'ambiguous', None, f'{len(mine)} footprints on the board come from its symbol'
        if mine:
            now = mine[0].ref
            if len(self.placed[now]) > 1:
                return 'ambiguous', None, f'{len(self.placed[now])} footprints are called {now}'
            return 'matched', now, '' if now == ref else f'still {now} on the board: {SYNC}'
        if len(placed) > 1:
            return 'ambiguous', None, f'{len(placed)} footprints are called {ref}'
        if not placed:
            if syms:
                return 'missing', None, 'in the schematic, not on the board'
            return 'missing', None, 'no such part in the schematic' + self.gap
        fp = placed[0]
        if snap.symbols is None or not fp.id:
            return 'matched', ref, ''
        now = self.owner.get(fp.id)
        if syms:
            if now:
                return 'ambiguous', None, (f"the board's {ref} is {now} in the schematic, whose "
                                           f'{ref} is another part: {SYNC}')
            return 'stale', None, (f"the board's {ref} was made from a symbol that is gone, not "
                                   f"from the schematic's {ref}: {SYNC}")
        if now:
            return 'stale', None, f'the schematic calls it {now} now: name {now} here, and {SYNC}'
        return 'stale', None, (f'its symbol is gone from the schematic{self.gap}: take it out '
                               f'here, or {SYNC}')

    def part(self, where, ref, rules):
        """The board's reference of a part, or None when it isn't matched."""
        status, found, note = self.find_part(ref)
        self.keep(where, 'part', ref, status, [found] if found else [], note, rules)
        return found

    def parts(self, where, refs, rules):
        found = [self.part(where, r, rules) for r in dict.fromkeys(refs)]
        return tuple(r for r in found if r)

    def pad(self, where, name, rules):
        """'REF.PAD' by the board's reference, or None."""
        ref, _, num = name.partition('.')
        status, found, note = self.find_part(ref)
        if status == 'matched' and self.snap.footprints is None:
            status, found, note = 'unavailable', None, 'no board yet to find the pad on'
        elif status == 'matched' and num not in self.placed[found][0].pads:
            status, found, note = 'missing', None, f'{found} has no pad {num}'
        found = f'{found}.{num}' if found else None
        self.keep(where, 'pad', name, status, [found] if found else [], note, rules)
        return found

    def nets(self, where, name, rules):
        """(rank, nets) a name stands for: rank 0 a full name, 1 a last name, 2 a pattern."""
        have = self.snap.nets
        rank, found, status, note = 0, [], 'matched', ''
        if self.snap.footprints is None:
            status, note = 'unavailable', 'no board yet to read nets from'
        elif name in have:
            found = [name]
        else:
            found = sorted(n for n in have if _short(n) == name)
            rank = 1
            if len(found) > 1:
                status, note = 'ambiguous', ('several nets end in it (' + ', '.join(found)
                                             + '): give the full name, or a pattern')
            elif not found:
                rank = 2
                if any(c in name for c in '*?['):
                    found = sorted(n for n in have if fnmatch.fnmatchcase(n, name))
                if not found:
                    status, note = 'missing', 'no such net on the board'
        self.keep(where, 'net', name, status, found, note, rules)
        return rank, found if status == 'matched' else []


def _limits(model, given, defaults):
    """{name: value} of the limits: what the TOML gives, else the rulebook's default."""
    out = {}
    for name in type(given).model_fields:
        key = re.sub(r'_(mm|c|a|fraction)$', '', name)
        if key in defaults:
            v = getattr(given, name)
            out[key] = model.model_fields[key].default if v is None else v
    return out


def _groups(intent, r):
    zoned = {n for z in intent.zones or [] for n in z.groups}
    out = []
    for g in intent.groups or []:
        where = f'intent.groups "{g.name}"'
        rules = ('L2', 'L3') if g.name in zoned else ('L2',)      # its parts are the zone's
        ic = r.part(f'{where} anchor', g.anchor, rules)
        members, refs = [], [ic] if ic else []
        for m in g.members:
            ref = r.part(f'{where} members', m.ref, rules + (('R2',) if m.near else ()))
            near = [r.pad(f'{where} {m.ref} near', p, ('L2', 'R2')) for p in m.near]
            if ref is None:
                continue
            refs.append(ref)
            if not m.support:
                continue
            near = tuple(p for p in near if p)
            if near or (ic and not m.near):      # else nothing left to measure it to
                members.append(ViewMember(ref, near, m.max_distance_mm))
        out.append(ViewGroup(g.name, ic, tuple(members), tuple(dict.fromkeys(refs))))
    return tuple(out)


def _zones(intent, r):
    out = []
    for z in intent.zones or []:
        where = f'intent.zones "{z.name}"'
        region = r.snap.areas.get(z.name)
        status, note = 'matched', ''
        if r.snap.footprints is None:
            status, note = 'unavailable', 'no board yet'
        elif region is None:
            status, note = 'missing', ('no rule area of that name on the board: draw one round '
                                       'the zone')
        r.keep(where, 'area', z.name, status, [z.name] if region is not None else [], note,
               ('L3',))
        out.append(ViewZone(z.name, z.kind, r.parts(f'{where} parts', z.parts, ('L3',)),
                            tuple(z.groups), region))
    return tuple(out)


# {TOML field: (NetNeed field, the rules that read it)}: a net's kind picks the checks that
# look at it (rules.routing.net_uses), so a net that isn't found is missing from all of them
FIELDS = {'kind': ('kind', ('R0', 'R2', 'R4', 'R5')), 'current_a': ('current', ('R0', 'R3')),
          'branch_a': ('branch', ('R0', 'R3')),
          'max_skew_mm': ('max_skew', ('R2',))}


def _net_needs(intent, r, ground):
    """({net: NetNeed}, [Conflict]): for each net and field the most exact name's value."""
    from .pcb.pair import partner
    claims, conflicts = defaultdict(list), []      # (net, field): [(rank, value, name)]
    grounded = []                  # (name, nets) given a current, where all are ground nets
    for name, n in intent.nets.items():
        given = [f for f in FIELDS if getattr(n, f) is not None]
        rules = {x for f in given for x in FIELDS[f][1]} | ({'R3'} if n.kind == 'power' else set())
        rank, found = r.nets('intent.nets', name, tuple(sorted(rules)))
        if n.current_a is not None and found and ground.issuperset(found):
            grounded.append((name, found))
        for f in given:
            on = found
            if f == 'max_skew_mm' and found:       # a pair has one skew: both lines take it
                on = [x for x in found if partner(x) in r.snap.nets]
                if not on:
                    conflicts.append(Conflict(f'intent.nets.{name}', 'max_skew_mm on a net '
                                              'that has no pair partner on the board (...P / '
                                              '...N or ...+ / ...-)', ('R2',)))
                on = sorted({y for x in on for y in (x, partner(x))})
            for net in on:
                claims[net, f].append((rank, getattr(n, f), name))
    needs = defaultdict(dict)
    said = set()
    for (net, f), cs in sorted(claims.items()):
        best = min(c[0] for c in cs)
        top = [c for c in cs if c[0] == best]
        if len({c[1] for c in top}) == 1:
            needs[net][FIELDS[f][0]] = top[0][1]
            continue
        names = tuple(sorted({c[2] for c in top}))
        if (names, f) not in said:                 # once, not per net of two patterns
            said.add((names, f))
            conflicts.append(Conflict(
                f'intent.nets.{names[0]}', f'{f} of {net} is given as '
                + ' and '.join(f'{v} ("{k}")' for _, v, k in top), FIELDS[f][1]))
    for name, found in grounded:
        if not any(needs[net].get('kind') for net in found):
            conflicts.append(Conflict(f'intent.nets.{name}', 'current_a on a ground net is not '
                                      'checked: widths, vias and drop are held to a current on '
                                      'rails, the ground plane is R1\'s. Take it out',
                                      FIELDS['current_a'][1]))
    return {net: NetNeed(**v) for net, v in needs.items()}, conflicts


def _unmeasured(view, snap):
    """[Conflict] per group member L2 finds nothing to measure to (rules.board.
    support_distances): no pad it names, or no net it shares with the anchor or an earlier
    member, ground only with the anchor."""
    nets = {f.ref: f.nets for f in snap.footprints or () if f.nets is not None}
    ground, out = set(view.placer.ground_nets), []
    for g in view.groups:
        anchors = [g.ic] if g.ic else []
        for m in g.members:
            if m.ref in nets and all(a in nets for a in anchors):
                mine = {net for _, net in nets[m.ref]}
                if m.near:
                    to = [p.partition('.')[::2] for p in m.near]
                    found = bool(mine) and any(n == num for r, num in to
                                               for n, _ in nets.get(r, ()))
                else:
                    found = any(net in mine and (net not in ground or a == anchors[0])
                                for a in anchors for _, net in nets[a])
                if not found:
                    what = ('it or the pads it names have no net' if m.near else
                            f'it shares no net with {", ".join(anchors)}')
                    out.append(Conflict(f'intent.groups "{g.name}"', f'{m.ref}: {what}, so its '
                                        'distance is not checked. Name the pads it serves '
                                        '(near), or set support = false', ('L2',)))
            anchors.append(m.ref)
    return out


def _part_conflicts(view):
    out = []
    zone = {}
    for z in view.zones:
        for ref in view.zone_parts(z):
            if zone.setdefault(ref, z.name) != z.name:
                out.append(Conflict(f'intent.zones "{z.name}"', f'{ref} is in zone '
                                    f'"{zone[ref]}" too: one zone each', ('L3',)))
    for ref in view.hot:
        if ref in view.heat_sensitive:
            out.append(Conflict('intent.thermal', f'{ref} is both hot and sensitive', ('L7',)))
    return out


ACTIVE_REF = re.compile(r'^(U|IC|Q|VR|PS)\d')      # parts that may be the hot ones (L7)
PAIR_KINDS = (None, 'pair', 'high_speed', 'clock')     # two nets named as a pair are one (R2)
# Ground selection feeds pad distances, net classification and routing checks.
GROUND_RULES = ('L2', 'R0', 'R1', 'R2', 'R3', 'R4', 'R5', 'R6')
GROUND_READERS = ('R1', 'R2', 'R5', 'R6')       # what can't be judged without a ground net
RULES = ('L2', 'L3', 'L4', 'L6', 'L7', 'R0', 'R1', 'R2', 'R3', 'R4', 'R5', 'R6')


def _matching(r, where, names):
    """The board's parts and pads that names and patterns ('Q?01', 'J1.3') stand for, or None
    when one stands for nothing."""
    out = []
    for name in names:
        ref, dot, pad = name.partition('.')
        if any(c in ref for c in '*?['):
            refs = sorted(x for x in r.placed if fnmatch.fnmatchcase(x, ref))
            if not refs:
                r.keep(where, 'part', name, 'missing', [], 'no part on the board matches it',
                       ('R3',))
            found = [f'{x}{dot}{pad}' for x in refs]
        else:
            found = [name]
        got = [(r.pad if '.' in x else r.part)(where, x, ('R3',)) for x in found]
        out += got or [None]
    return tuple(dict.fromkeys(out)) if None not in out else None


def _load_cases(intent, r):
    """The load cases whose nets and parts are all found: one with a part missing would be
    solved for another load than the one meant."""
    out = []
    for case in intent.load_cases:
        where, paths, whole = f'intent.load_cases {case.name!r}', [], True
        for p in case.paths:
            _, nets = r.nets(where, p.net, ('R3',))
            ends = [_matching(r, where, x) for x in (p.sources, p.sinks)]
            if len(nets) != 1 or None in ends:
                whole = False
                continue
            paths.append(PathView(nets[0], p.amps, *ends))
        watts = {}
        for name, w in case.watts.items():
            found = _matching(r, where, [name])
            whole = whole and found is not None
            watts.update(dict.fromkeys(found or (), w))
        if whole:
            out.append(CaseView(case.name, tuple(paths), tuple(sorted(watts.items())),
                                case.steady))
    return tuple(out)


def _undeclared(intent, snap, view):
    """{rule: [reason]}: what this board needs said and the TOML doesn't say."""
    from .pcb.pair import diff_pairs
    from .rules.placement import IC_REF
    from .rules.routing import GROUND_NAME
    from .rules.schematic import RAIL_NAME
    from .schematic import natural
    if snap.footprints is None:
        return {}
    names = lambda xs: ', '.join(sorted(xs, key=natural)[:8]) + (
        f' and {len(xs) - 8} more' if len(xs) > 8 else '')
    out = {}
    ics = [f.ref for f in snap.footprints if IC_REF.match(f.ref)]
    active = [f.ref for f in snap.footprints if ACTIVE_REF.match(f.ref)]
    if ics and intent.groups is None:
        out['L2'] = [f'no [[intent.groups]]: the parts that serve {names(ics)} are not named, '
                     'so their distances are not checked (groups = [] when there are none)']
    if ics and intent.zones is None:
        out['L3'] = ['no [[intent.zones]]: the zone map is not checked (zones = [] when the '
                     'board has one zone)']
    if active and intent.thermal.hot is None:
        out['L7'] = ['no intent.thermal.hot: heat spacing is not checked (hot = [] when no '
                     'part dissipates)']
    ground = set(view.placer.ground_nets)
    if ics and snap.nets and not ground and intent.ground_nets is None:
        out |= {rule: ['no net is named like a ground (GND, AGND ...) and [intent] gives no '
                       'ground_nets: the plane, ground vias and stitching are not checked '
                       '(ground_nets = [] when there is none)'] for rule in GROUND_READERS}
    rails = []
    for net in snap.nets:
        short, need = _short(net), view.nets.get(net, NetNeed())
        if (net in ground or GROUND_NAME.match(short)
                or net.startswith('unconnected-') or need.current):
            continue
        named = net in snap.rails or short in snap.rails or RAIL_NAME.match(short)
        if need.kind == 'power' or (need.kind is None and named):
            rails.append(net)
    if rails:
        out['R3'] = [f'no current_a in [intent.nets] for {names(rails)}: their widths, vias '
                     'and drop are not checked']
    pairs = [p for p, n in diff_pairs(snap.nets)
             if view.nets.get(p, NetNeed()).max_skew is None
             and all(view.nets.get(x, NetNeed()).kind in PAIR_KINDS for x in (p, n))]
    if pairs:
        out.setdefault('R2', []).append(
            f'no max_skew_mm in [intent.nets] for the pairs of {names(pairs)}: their skew is '
            'reported, not checked')
    return out


def _coverage(targets, conflicts, undeclared):
    out = []
    for rule in RULES:
        mine = [t for t in targets if rule in t.rules]
        reasons = [f'{t.name} ({t.where}) is {t.status}: {t.note}' for t in mine
                   if t.status not in ('matched', 'unavailable')]
        reasons += [f'{c.where}: {c.message}' for c in conflicts if rule in c.rules]
        reasons += undeclared.get(rule, [])
        status = ('incomplete' if reasons else 'none' if not mine else 'unavailable'
                  if any(t.status == 'unavailable' for t in mine) else 'complete')
        out.append(RuleCoverage(rule, status, tuple(dict.fromkeys(reasons))))
    return tuple(out)


def resolve_intent(project, snapshot):
    """The IntentReport of a project's [intent] against its native facts (take_snapshot).
    Reads no file and changes none."""
    from .pcb.spec import Placement, RoutingOptions
    intent = project.intent or Intent()
    r = _Resolver(snapshot)
    groups, zones = _groups(intent, r), _zones(intent, r)
    p, heat = intent.placement, intent.thermal
    if intent.ground_nets is None:
        from .rules.routing import GROUND_NAME
        named = sorted(n for n in snapshot.nets if _short(n) == 'GND')
        if not named:
            named = sorted(n for n in snapshot.nets if GROUND_NAME.match(_short(n)))
    else:
        named = []
        for g in intent.ground_nets:
            _, found = r.nets('intent.ground_nets', g, GROUND_RULES)
            named.extend(found)
    needs, conflicts = _net_needs(intent, r, set(named))
    view = IntentView(
        **_limits(Placement, p, ('edge', 'gap', 'ic_gap', 'max_distance', 'separation')),
        hole_keep=p.hole_keep_mm,
        placer=ViewPlacer(tuple(dict.fromkeys(named))),
        routing=RoutingOptions(**_limits(RoutingOptions, intent.routing,
                                         RoutingOptions.model_fields)),
        groups=groups, zones=zones,
        hot=r.parts('intent.thermal.hot', heat.hot or [], ('L7',)),
        heat_sensitive=r.parts('intent.thermal.sensitive', heat.sensitive, ('L7',)),
        noise_sensitive=r.parts('intent.noise.sensitive', intent.noise.sensitive, ('L3',)),
        overhang=frozenset(r.parts('intent.placement.overhang', p.overhang, ('L4',))),
        rotated=frozenset(r.parts('intent.placement.rotated', p.rotated, ('L4',))),
        bottom=frozenset(r.parts('intent.placement.bottom', p.bottom, ('L6',))),
        nets=MappingProxyType(needs),
        loads=MappingProxyType({found: amps for ref, amps in intent.loads.items()
                                if (found := r.part('intent.loads', ref, ('R3',)))}),
        load_cases=_load_cases(intent, r), air=heat.air_c, cooling=heat.cooling_w_m2k,
        max_board=heat.max_board_c)
    conflicts += _part_conflicts(view) + _unmeasured(view, snapshot)
    return IntentReport(tuple(r.targets), tuple(conflicts),
                        _coverage(r.targets, conflicts, _undeclared(intent, snapshot, view)),
                        view)
