"""Build a placed board from the schematic and placement data (spec.Placement): outline,
footprints with nets and schematic links (so *Update PCB from schematic* finds every part
already there), hand-placed parts, automatic placement per group, keepouts, rule areas and one
KiCad group per IC.

`kh build` places a new board with build_new().  build() also places onto a board that exists
(`onto`), which moves only the parts the data names and keeps everything else; a part locked
in KiCad never moves (rule L1).  No command calls it: a project's board is changed in KiCad or
with `kh edit`."""
import importlib.util
import json
import os
import re
from dataclasses import dataclass

from .outline import dxf_polygon, rounded_rect, with_holes


class PlacementError(RuntimeError):
    """The spec can't be placed as written; the message says which part and why."""


@dataclass
class Result:
    output: str
    parts: dict                     # ref -> (u, v, rot, side)
    log: list

    def as_dict(self):
        return dict(output=self.output, parts={r: dict(u=p[0], v=p[1], rot=p[2], side=p[3])
                                               for r, p in self.parts.items()}, log=self.log)


def board_polygon(spec):
    o = spec.outline
    poly = dxf_polygon(spec.path(o.dxf)) if o.dxf else rounded_rect(0, 0, *o.size, o.corner)
    return with_holes(poly, [(h.at[0], h.at[1], h.d) for h in o.holes])


def load_hook(spec, ref=None):
    """The function a spec names as 'file.py:function' (post_build, or `ref`)."""
    path, func = (ref or spec.post_build).rsplit(':', 1)
    path = spec.path(path)
    mod_spec = importlib.util.spec_from_file_location('kicad_harness_post_build', path)
    mod = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(mod)
    return getattr(mod, func)


def onto_outline(pcb):
    """(polygon in board (u, v), origin): the Edge.Cuts of a board file, with (0, 0) at its
    top-left corner, and where that corner is on KiCad's page."""
    from shapely.affinity import translate

    from ..rules.checks import board_outline
    from ..sexpr import parse
    poly = board_outline(parse(open(pcb, encoding='utf-8').read()))
    if poly is None:
        raise PlacementError(f'{pcb}: no closed Edge.Cuts outline to place onto')
    x0, y0 = poly.bounds[:2]
    return translate(poly, -x0, -y0), (round(x0, 6), round(y0, 6))


PAPER_SIZES = ('A0', 'A1', 'A2', 'A3', 'A4', 'A5', 'A', 'B', 'C', 'D', 'E', 'USLetter',
               'USLegal', 'USLedger')


def set_paper(pcb, paper):
    """Set a saved board's page size: the file's (paper ...) line is rewritten."""
    if paper not in PAPER_SIZES:
        raise PlacementError(f'paper {paper!r}: one of {", ".join(PAPER_SIZES)}')
    text = open(pcb, encoding='utf-8').read()
    new, n = re.subn(r'\(paper "[^"]*"(?: portrait)?\)', f'(paper "{paper}")', text, count=1)
    if n != 1:
        raise PlacementError(f'{pcb}: no (paper ...) line to set')
    with open(pcb, 'w', encoding='utf-8') as f:
        f.write(new)


def violation_refs(item):
    """References a DRC item description names: 'Pad 21 [GND] of U1', 'Footprint L1'."""
    d = item['description']
    return set(re.findall(r'\bof ([A-Z]+[0-9]+)\b', d)) | set(
        re.findall(r'^Footprint ([A-Z]+[0-9]+)\b', d))


def item_refs(pcb):
    """{uuid of a footprint or of anything in it: its reference} of a saved board.  What a DRC
    report says of an item in words is in KiCad's language."""
    from ..sexpr import find, find_all, parse
    out = {}

    def walk(node, ref):
        for x in node:
            if isinstance(x, list):
                if x and x[0] == 'uuid':
                    out[str(x[1])] = ref
                walk(x, ref)
    with open(pcb, encoding='utf-8') as f:
        text = f.read()
    for fp in find_all(parse(text), 'footprint') if text.strip() else ():
        ref = next((p[2] for p in find_all(fp, 'property') if p[1] == 'Reference'), '')
        if ref and find(fp, 'uuid'):
            walk(fp, ref)
    return out


def exclusion_keys(report, rules, parts=None):
    """[(key, comment)] for the violations of a kicad-cli DRC report (dict) that match
    spec.DrcExclusion rules.  The key is KiCad's: type|x|y|uuid|uuid (nm).  `parts`: the
    board's item_refs(), by which `refs` are found whatever language KiCad describes the
    items in."""
    out = []
    for v in report.get('violations', []):
        refs = set().union(*(violation_refs(i) for i in v['items'])) if v['items'] else set()
        refs |= {(parts or {}).get(i.get('uuid')) for i in v['items']} - {None}
        for r in rules:
            if v['type'] == r.type and set(r.refs) <= refs:
                first = v['items'][0]['pos']
                key = '|'.join([v['type'], str(round(first['x'] * 1e6)),
                                str(round(first['y'] * 1e6))] + [i['uuid'] for i in v['items']])
                out.append((key, r.comment))
                break
    return out


def drc_report(pcb, *extra):
    import tempfile

    from ..tools import kicad_cli
    with tempfile.TemporaryDirectory() as d:
        rep = os.path.join(d, 'drc.json')
        kicad_cli('pcb', 'drc', '--format', 'json', '--severity-all', *extra, '-o', rep, pcb,
                  check=False)
        return json.load(open(rep))


def exclude_drc(pcb, rules):
    """Run DRC on a saved board and write the violations matching `rules` into its
    project file's DRC exclusions (replacing those there), then run DRC again to see
    which KiCad honours.  Returns (written, [descriptions of those it does not]).

    The key is built from the first item's position; KiCad keys on its marker position,
    which is the same for some checks (courtyards) but not for others (a clearance
    marker sits at the collision point, which the JSON report does not give)."""
    report = drc_report(pcb)
    parts = item_refs(pcb)
    keys = exclusion_keys(report, rules, parts)
    pro = os.path.splitext(pcb)[0] + '.kicad_pro'
    with open(pro) as f:
        d = json.load(f)
    ds = d.setdefault('board', {}).setdefault('design_settings', {})
    ds['drc_exclusions'] = [[k, c] for k, c in keys]
    with open(pro, 'w') as f:
        json.dump(d, f, indent=2)
        f.write('\n')
    if not keys:
        return 0, []
    after = drc_report(pcb, '--severity-exclusions')
    missed = [describe_violation(v) for v in after.get('violations', [])
              if not v.get('excluded') and exclusion_keys({'violations': [v]}, rules, parts)]
    return len(keys), missed


def describe_violation(v):
    return f"{v['type']}: " + '; '.join(i['description'] for i in v.get('items', []))


def build(spec, out=None, save=True):
    """Place the board; returns Result.  out overrides spec.output (and spec.onto).  Internal."""
    from .backend import current
    return current().place(spec, out, save)


def build_new(spec, hook=None):
    """Place the new board of one run (spec.new_board()); returns Result.  hook(ctx) draws
    board-specific extras before it is saved, as a spec's post_build does, but is a function
    of the running program: no file names it."""
    if spec.onto:
        raise ValueError('build_new makes a new board; build() places onto one')
    from .backend import current
    return current().place(spec, None, True, hook=hook)


def positions(pcb, origin=(100.0, 50.0)):
    """{ref: (u, v, rot, side)} of a board file, in board coordinates."""
    from .backend import current
    return current().positions(pcb, origin)
