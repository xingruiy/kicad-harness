"""Side-by-side images: a datasheet's land pattern next to a library footprint of the same
part, one row per datasheet figure.

- Board layout row: the datasheet's land pattern (left) and the footprint's copper (right):
  pads filled blue, mask openings green dashed (the board's mask expansion, 0 unless a
  board is given, so they sit on the pad edge unless a pad sets its own), thermal vias
  with their drill white.
- Stencil row: the datasheet's solder paste example and the F.Paste windows in red over
  the copper outline.
The footprint is drawn from the library .kicad_mod with pad numbers, a 0.5 mm grid (1 mm
for large parts), the courtyard grey and the F.Fab body dashed, turned to face the same
way as the datasheet figure.  Under it are the numbers to check against the figure: pad
sizes, centre spans and pitches, the EP, vias and paste coverage.  With a board, the
header also says which parts use the footprint and whether their copies still match.
"""
import os
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from ..libraries import stock_dir
from ..settings import validate


class Row(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['board', 'stencil'] = 'board'
    pdf: str
    page: int
    caption: str
    ti_package: Optional[str] = Field(None, description='TI package code: crop the page\'s '
                                      '"LAND PATTERN / SOLDER PASTE EXAMPLE" automatically')
    box: Optional[tuple[float, float, float, float]] = Field(None, description='crop, points')
    frac: Optional[tuple[float, float, float, float]] = Field(None, description='crop, page '
                                                              'fractions')


class TiPair(BaseModel):
    """TI land pattern page + the stencil page after it."""
    model_config = ConfigDict(extra='forbid')
    pdf: str
    page: int
    package: str
    doc: str = Field(description='document number for the captions, e.g. SLVSE94G')


class Entry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(description='a footprint in `library`, or `Lib:Name`: one in '
                      "KiCad's stock library Lib (a stock footprint is compared like your "
                      'own), or in `library` when its folder is Lib.pretty')
    title: str
    source: str
    rows: list[Row] = Field(default_factory=list)
    ti: Optional[TiPair] = None
    turn: float = 0
    note: Optional[str] = None


class FpCompare(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: Literal[1] = 1
    library: str = Field(description='.pretty folder')
    board: Optional[str] = Field(None, description='a .kicad_pcb, to report which parts use '
                                 'each footprint and whether their copies match')
    output: str = Field(description='folder for <n>_<footprint>.png')
    footprints: list[Entry]
    _base: str = PrivateAttr('.')

    def path(self, p):
        return p if p is None or os.path.isabs(p) else os.path.normpath(os.path.join(self._base, p))

    def locate(self, name):
        """(library folder, footprint name) of an entry's name: `Name` in `library`, or
        `Lib:Name` in the stock library Lib (`library` itself when it is Lib.pretty)."""
        lib = self.path(self.library)
        if ':' not in name:
            return lib, name
        nick, item = name.split(':', 1)
        if os.path.basename(lib.rstrip(os.sep)) == f'{nick}.pretty':
            return lib, item
        stock = os.path.join(stock_dir('footprints'), f'{nick}.pretty')
        if not os.path.isdir(stock):
            raise FileNotFoundError(f'{name}: no library {nick}.pretty in {self.library} or '
                                    f'the stock footprints ({stock_dir("footprints")})')
        return stock, item


def load(path, text=None):
    """The FpCompare of a file, whose folder its relative paths start at; or of `text`, with
    paths from the current folder (`kh fp compare -`)."""
    if text is None:
        with open(path, encoding='utf-8') as f:
            text = f.read()
        base = os.path.dirname(os.path.abspath(path))
    else:
        base = os.getcwd()
    spec = validate(FpCompare, yaml.safe_load(text), path)
    spec._base = base
    return spec


def rows_of(spec, e):
    out = []
    if e.ti:
        pdf = spec.path(e.ti.pdf)
        out += [('board', ('ti', pdf, e.ti.page, e.ti.package, 'board'),
                 f'{e.ti.doc} p.{e.ti.page} example board layout'),
                ('stencil', ('ti', pdf, e.ti.page + 1, e.ti.package, 'stencil'),
                 f'{e.ti.doc} p.{e.ti.page + 1} example stencil design')]
    for r in e.rows:
        pdf = spec.path(r.pdf)
        if r.ti_package:
            fig = ('ti', pdf, r.page, r.ti_package, r.kind)
        elif r.box:
            fig = ('box', pdf, r.page, r.box)
        elif r.frac:
            fig = ('frac', pdf, r.page, r.frac)
        else:
            fig = ('frac', pdf, r.page, (0, 0, 1, 1))
        out.append((r.kind, fig, r.caption))
    return out


def run_spec(spec, only=None):
    """Every listed footprint; returns (written paths, footprints in the library with no
    entry)."""
    from ..pcb.backend import current
    return current().compare_footprints(spec, only)
