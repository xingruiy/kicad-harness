"""Board house profiles: the columns of the assembly BOM and placement file, and the part
numbers the house orders by, and what it can make (its minimum track, space, drill...) as
KiCad board constraints.  The built-in ones are in houses.yaml; a project adds its own in
kicad-harness.toml under [project.fab.houses.<name>].

    from kicad_harness import houses
    h = houses.profile('jlcpcb')             # or config.fab.profile(): the project's own too
    h.bom, h.cpl, h.part_number
    h.board_limits(4, 1)                     # {constraint: mm} for 4 layers, 1 oz copper"""
import os
import re
from functools import lru_cache
from typing import Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

BOM_COLUMNS = ('refs', 'value', 'footprint', 'qty', 'part', 'mpn', 'manufacturer', 'rating')
CPL_COLUMNS = ('ref', 'value', 'package', 'x', 'y', 'rot', 'side')
# KiCad board constraints (Board Setup > Constraints, mm) a spec's `rules` and a house's
# `limits` may set
RULE_KEYS = {'min_clearance', 'min_track_width', 'min_through_hole_diameter',
             'min_via_diameter', 'min_via_annular_width', 'min_hole_to_hole',
             'min_hole_clearance', 'min_copper_edge_clearance', 'min_connection',
             'min_microvia_diameter', 'min_microvia_drill', 'min_silk_clearance',
             'min_text_height', 'min_text_thickness'}
EPS = 1e-9


def check_columns(cols, known):
    bad = [v for v in cols.values() if v not in known and not
           (v.startswith('field:') and len(v) > 6)]
    if bad:
        raise ValueError(f'unknown columns {", ".join(bad)}: use {", ".join(known)} or '
                         'field:<Name>')
    return cols


def check_rules(rules):
    bad = sorted(set(rules) - RULE_KEYS)
    if bad:
        raise ValueError(f'unknown constraints {bad}: use {sorted(RULE_KEYS)}')
    return rules


class Limit(BaseModel):
    """One row of a house's limits: constraints for boards of `layers` copper layers and,
    with `copper`, a heaviest copper weight up to that many oz (above the next lighter
    row's)."""
    model_config = ConfigDict(extra='forbid')
    layers: tuple[int, int] = Field(description='copper layers, [min, max]')
    copper: Optional[float] = Field(None, gt=0, description='oz: the heaviest copper this '
                                    'row covers; none: every weight')
    rules: dict[str, float] = Field(description='KiCad board constraint -> mm')

    @field_validator('rules')
    @classmethod
    def known(cls, v):
        return check_rules(v)


class House(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field('', description='set from the profile key')
    bom: dict[str, str] = Field(description='BOM header -> column: ' + ', '.join(BOM_COLUMNS)
                                + ' or field:<Name> (mpn, manufacturer: the MPN / '
                                'Manufacturer field or its usual aliases; rating: the '
                                'bom.rating_field field); "{part_field}" '
                                'in a header is fab.part_field')
    cpl: dict[str, str] = Field(description='placement header -> column: '
                                + ', '.join(CPL_COLUMNS) + ' or field:<Name>')
    units: str = Field('', description='appended to the x / y values, e.g. "mm"')
    sides: tuple[str, str] = Field(('top', 'bottom'), description='side column for top, '
                                   'bottom')
    part_number: Optional[str] = Field(None, description='regular expression every part '
                                       'number must match')
    part_number_name: str = Field('', description='what the part numbers are, for messages')
    limits: list[Limit] = Field(default_factory=list, description='what the house can make, '
                                'as KiCad board constraints: `kh build` raises a new '
                                "board's to them and `kh check` (R0) reports a board below "
                                'them; rows by layer count and copper weight, the larger '
                                'value wins where they overlap')
    limits_source: str = Field('', description='where the limits come from, and when read')

    @field_validator('bom')
    @classmethod
    def bom_columns(cls, v):
        return check_columns(v, BOM_COLUMNS)

    @field_validator('cpl')
    @classmethod
    def cpl_columns(cls, v):
        return check_columns(v, CPL_COLUMNS)

    @field_validator('part_number')
    @classmethod
    def compiles(cls, v):
        try:
            v is None or re.compile(v)
        except re.error as e:
            raise ValueError(f'part_number {v!r}: {e}') from None
        return v

    def part_ok(self, number):
        return self.part_number is None or re.fullmatch(self.part_number, number) is not None

    def board_limits(self, layers, copper=1.0):
        """{constraint: mm}: the least this house makes on a board of `layers` copper layers
        whose heaviest copper is `copper` oz.  {} for a house without limits; ValueError
        when it doesn't make such a board."""
        if not self.limits:
            return {}
        rows = [r for r in self.limits if r.layers[0] <= layers <= r.layers[1]]
        if not rows:
            raise ValueError(f'{self.name} makes no {layers}-layer boards')
        weighted = sorted((r for r in rows if r.copper is not None), key=lambda r: r.copper)
        if weighted:
            fit = [r for r in weighted if r.copper >= copper - EPS]
            if not fit:
                raise ValueError(f'{self.name} makes {layers}-layer boards with copper up to '
                                 f'{weighted[-1].copper:g} oz, not {copper:g} oz')
            rows = [r for r in rows if r.copper is None] + \
                [r for r in weighted if r.copper == fit[0].copper]
        out = {}
        for r in rows:
            for k, v in r.rules.items():
                out[k] = max(v, out.get(k, v))
        return out


@lru_cache(maxsize=None)
def builtin():
    """{name: House} of the profiles kicad-harness ships."""
    with open(os.path.join(os.path.dirname(__file__), 'houses.yaml'), encoding='utf-8') as f:
        return {k: House(name=k, **v) for k, v in yaml.safe_load(f).items()}


def house_names(custom=None):
    return sorted(set(builtin()) | set(custom or {}))


def profile(house, custom=None):
    """The House called `house` (a House is returned as it is); the project's own profiles
    in `custom` ({name: House}) come before the built-in ones."""
    if isinstance(house, House):
        return house
    found = (custom or {}).get(house) or builtin().get(house)
    if found is None:
        raise ValueError(f'unknown board house {house!r}: one of {", ".join(house_names(custom))} '
                         '(or add [project.fab.houses.<name>] to kicad-harness.toml)')
    return found if found.name else found.model_copy(update=dict(name=house))
