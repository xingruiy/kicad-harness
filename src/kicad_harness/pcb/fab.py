"""Manufacturing files from a board, through kicad-cli: Gerbers and drill files (and a zip of
them), and for assembly a BOM and a placement (CPL) file in the board house's columns, plus
pictures of the Gerbers.

    from kicad_harness.pcb import fab
    r = fab.make('b.kicad_pcb', 'fab', house='jlcpcb', part_field='LCSC')
    print(r.text())

The house places only real parts: DNP parts, parts excluded from the BOM or the position
files, board features (wire pads, test points, mounting holes, fiducials, net ties, solder
jumpers) and the refs you list stay out of the BOM and the placement file.

The Gerbers are plotted from the zone fills as saved, so the same board file gives the same
files (dates aside) and `verify()` can tell whether a fab folder came from a board.  Fills
that are out of date stop the run (zone_fills()).  <board>-manifest.json records what made
the files: the board's hash, its git commit, the tool versions and each file's hash."""
import csv
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field

from .. import houses
from ..footprint.read import is_board_feature
from ..schematic import MANUFACTURER_FIELDS, MPN_FIELDS, first_field, natural
from ..settings import running
from ..sexpr import find, find_all, parse
from ..tools import kicad_cli, kicad_version

LAYERS = ('F.Mask', 'B.Mask', 'F.Silkscreen', 'B.Silkscreen', 'F.Paste', 'B.Paste',
          'Edge.Cuts')
FRONT = tuple(n for n in LAYERS if not n.startswith('B.'))
OUTPUT_EXT = re.compile(r'\.(gbr|gtl|gbl|gts|gbs|gto|gbo|gtp|gbp|gm1|g\d+|drl|gbrjob)$', re.I)
# lines of a Gerber / drill file that change with the date of the run, not with the board
DATE_LINE = re.compile(r'^(G04 Created by KiCad .* date |; DRILL file .* date '
                       r'|.*TF\.CreationDate,)')
# mm: copper that changes less than this much in width on a refill is refill noise (KiCad
# moves fill vertices by about a micrometre from run to run)
FILL_TOLERANCE = 0.025


def read_board(pcb):
    with open(pcb, encoding='utf-8') as f:
        return parse(f.read())


def copper_layers(pcb, board=None):
    """The board's copper layers, top to bottom (F.Cu, In1.Cu, ..., B.Cu)."""
    t = board or read_board(pcb)
    names = [str(x[1]) for x in find(t, 'layers')[1:] if isinstance(x, list)
             and str(x[1]).endswith('.Cu')]
    inner = sorted((n for n in names if n.startswith('In')), key=lambda n: int(n[2:-3]))
    return [n for n in ('F.Cu',) if n in names] + inner + [n for n in ('B.Cu',) if n in names]


def fab_layers(pcb, board=None, sides='both'):
    """The layers made into Gerbers: every copper layer and both sides' mask, silkscreen
    and paste, or with sides 'top' (a single-sided board) F.Cu and the front ones."""
    if sides == 'top':
        return ['F.Cu', *FRONT]
    return copper_layers(pcb, board) + list(LAYERS)


def back_side_use(pcb, board=None):
    """What a single-sided board must not have: [what] for copper on B.Cu (tracks, zones,
    pads, footprints placed on the back), vias and plated holes."""
    t = board or read_board(pcb)
    out = []
    for fp in find_all(t, 'footprint'):
        ref = next((str(p[2]) for p in find_all(fp, 'property') if p[1] == 'Reference'), '?')
        if str(find(fp, 'layer')[1]) == 'B.Cu':
            out.append(f'{ref} on the back')
            continue
        for pad in find_all(fp, 'pad'):
            layers = [str(x) for x in (find(pad, 'layers') or [])[1:]]
            if str(pad[2]) == 'thru_hole':
                out.append(f'{ref} pad {pad[1]}: plated hole')
            elif 'B.Cu' in layers or '*.Cu' in layers:
                out.append(f'{ref} pad {pad[1]} on B.Cu')
    for kind in ('segment', 'arc', 'zone', 'gr_line', 'gr_rect', 'gr_poly', 'gr_text'):
        n = sum(1 for x in find_all(t, kind)
                if 'B.Cu' in [str(v) for v in (find(x, 'layer') or [None, None])[1:2]
                              + (find(x, 'layers') or [None])[1:]])
        if n:
            out.append(f'{n} {kind} on B.Cu')
    n = len(find_all(t, 'via'))
    if n:
        out.append(f'{n} vias')
    return out


def board_parts(pcb, board=None):
    """[dict(ref, value, footprint, tags, fields, attr, side, pads)] of every footprint on
    the board; fields are the footprint's properties (the schematic fields Update PCB
    copies)."""
    t = board or read_board(pcb)
    out = []
    for fp in find_all(t, 'footprint'):
        props = {str(p[1]): str(p[2]) for p in find_all(fp, 'property') if len(p) > 2}
        attr = [str(a) for a in (find(fp, 'attr') or [None])[1:]]
        layer, tags = find(fp, 'layer'), find(fp, 'tags')
        out.append(dict(ref=props.get('Reference', ''), value=props.get('Value', ''),
                        footprint=str(fp[1]), tags=str(tags[1]) if tags and len(tags) > 1 else '',
                        fields=props, attr=attr,
                        side='bottom' if layer and layer[1] == 'B.Cu' else 'top',
                        pads=len(find_all(fp, 'pad'))))
    return sorted(out, key=lambda p: natural(p['ref']))


def left_out(p, exclude=()):
    """Why the house doesn't place this part, or None when it does."""
    name = p['footprint'].split(':')[-1]
    if 'dnp' in p['attr']:
        return 'DNP'
    if p['ref'] in exclude:
        return 'fab.exclude'
    if 'exclude_from_bom' in p['attr']:
        return 'excluded from the BOM'
    if 'exclude_from_pos_files' in p['attr']:
        return 'excluded from position files'
    if is_board_feature(name, p.get('tags', '')):
        return f'board feature {name}'
    if not p['pads']:
        return 'no pads'
    return None


def problem(p, severity, what):
    """One line of FabResult.problems: a placed part and what is wrong with it."""
    return dict(ref=p['ref'], value=p['value'], footprint=p['footprint'].split(':')[-1],
                severity=severity, problem=what)


def annotated(ref):
    return bool(ref) and not ref.endswith('?')


def check_parts(parts, exclude=(), part_field='LCSC', house='jlcpcb', problems=None, *,
                hand_solder=False):
    """(placed, left [(ref, why)], findings [(severity, message, where)]): the parts the
    house places, the rest, and what is wrong with them.  Errors are what makes the
    assembly order fail: an unannotated or duplicate reference, a missing part number or
    one that is not the house's (houses.House.part_number).  house: a name or a
    houses.House.  problems: a list that gets one problem() per part and finding."""
    house = houses.profile(house)
    problems = [] if problems is None else problems
    placed, left = [], []
    for p in parts:
        why = left_out(p, exclude)
        if why:
            left.append((p['ref'], why))
        else:
            placed.append(p)
    out = []
    unknown = sorted(set(exclude) - {p['ref'] for p in parts}, key=natural)
    if unknown:
        out.append(('warning', f'fab.exclude names {", ".join(unknown)}, not on the board', ''))
    loose = [p for p in placed if not annotated(p['ref'])]
    if loose:
        out.append(('error', 'not annotated: ' + ', '.join(
            f'{p["ref"] or "(no reference)"} {p["value"]}' for p in loose), ''))
        problems += [problem(p, 'error', 'not annotated') for p in loose]
    count = {}
    for p in placed:
        if annotated(p['ref']):
            count.setdefault(p['ref'], []).append(p)
    dup = {r: ps for r, ps in count.items() if len(ps) > 1}
    if dup:
        out.append(('error', 'duplicate references: ' + ', '.join(
            f'{r} ({len(ps)} footprints)' for r, ps in dup.items()), ''))
        problems += [problem(p, 'error', f'duplicate reference ({len(ps)} footprints)')
                     for ps in dup.values() for p in ps]
    num = {id(p): p['fields'].get(part_field, '').strip() for p in placed}
    missing = [p for p in placed if not num[id(p)]]
    if missing:
        level = 'warning' if hand_solder else 'error'
        out.append((level, f'no {part_field} part number: '
                    f'{", ".join(p["ref"] for p in missing)}', ''))
        problems += [problem(p, level, f'no {part_field} part number') for p in missing]
    bad = [p for p in placed if num[id(p)] and not house.part_ok(num[id(p)])]
    if bad:
        what = house.part_number_name or f'{house.name} part numbers'
        out.append(('error', f'{part_field} values that are not {what}: '
                    f'{", ".join(p["ref"] + " " + num[id(p)] for p in bad)}', ''))
        problems += [problem(p, 'error', f'{part_field} {num[id(p)]} is not one of the {what}')
                     for p in bad]
    by = {}
    for p in placed:
        if num[id(p)]:
            by.setdefault(num[id(p)], []).append(p)
    for n, ps in by.items():
        keys = [_bom_key(p, part_field, 'Rating') for p in ps]
        if len(set(merge_rows(keys))) > 1:
            out.append(('warning', f'{part_field} {n} is on {_differences(ps, keys)}: make '
                        'the fields agree if they are one part, or give each part its own '
                        'number', ''))
            problems += [problem(p, 'warning', f'{part_field} {n} is also on '
                                 + ', '.join(q['ref'] for q in ps if q is not p)) for p in ps]
    return placed, left, out


# ------------------------------------------------------------------ files
def clear_outputs(outdir):
    """Remove the Gerber and drill files in outdir (made if missing)."""
    os.makedirs(outdir, exist_ok=True)
    for f in os.listdir(outdir):
        if OUTPUT_EXT.search(f) and os.path.isfile(os.path.join(outdir, f)):
            os.remove(os.path.join(outdir, f))


def gerbers(pcb, outdir, board=None, sides='both'):
    """Gerbers of every copper layer, both masks, silkscreens and pastes and the outline
    (sides 'top': F.Cu and the front ones only, see fab_layers()), and the drill files
    (plated and non-plated apart), into outdir; older Gerber / drill files there are
    removed first.  Settings as the common board houses ask: Protel
    extensions, no X2 or netlist attributes, silkscreen clipped by the mask, zones as
    saved (not refilled: see zone_fills()), Excellon in mm with decimals, absolute origin,
    slots in the alternate format."""
    clear_outputs(outdir)
    layers = fab_layers(pcb, board, sides)
    out = outdir.rstrip(os.sep) + os.sep
    kicad_cli('pcb', 'export', 'gerbers', '--layers', ','.join(layers), '--subtract-soldermask',
              '--no-x2', '--no-netlist', '-o', out, pcb)
    kicad_cli('pcb', 'export', 'drill', '--format', 'excellon', '--excellon-units', 'mm',
              '--excellon-zeros-format', 'decimal', '--drill-origin', 'absolute',
              '--excellon-oval-format', 'alternate', '--excellon-separate-th', '-o', out, pcb)
    for f in os.listdir(outdir):
        if f.endswith('.gbrjob'):
            os.remove(os.path.join(outdir, f))
    return sorted(os.path.join(outdir, f) for f in os.listdir(outdir) if OUTPUT_EXT.search(f))


def zone_fills(pcb, made, board=None, sides='both'):
    """Errors for copper layers whose saved zone fills are out of date: made (the Gerbers
    gerbers() plotted from the fills as saved) against the same layers plotted with the
    zones refilled.  Differences narrower than 2 * FILL_TOLERANCE are refill noise.  A
    board without zones has nothing to check."""
    t = board or read_board(pcb)
    if not find_all(t, 'zone'):
        return []
    from . import gerber
    copper = ['F.Cu'] if sides == 'top' else copper_layers(pcb, t)
    saved = gerber.load(made, only=copper)
    with tempfile.TemporaryDirectory() as d:
        kicad_cli('pcb', 'export', 'gerbers', '--layers', ','.join(copper), '--no-x2',
                  '--no-netlist', '--check-zones', '-o', d + os.sep, pcb)
        filled = gerber.load(d, only=copper)
    out = []
    for n in copper:
        if n not in saved or n not in filled:
            continue
        diff = saved[n].geom.symmetric_difference(filled[n].geom).buffer(-FILL_TOLERANCE)
        if diff.area > 1e-4:
            pt = diff.representative_point()
            out.append(('error', f'{n}: the zone fills saved in the board are out of date '
                        f'(refilling changes {diff.area:.2f} mm² of copper, e.g. at '
                        f'({pt.x:.2f}, {-pt.y:.2f})): refill the zones (B) in KiCad and save',
                        n))
    return out


def zip_files(files, path):
    """The files, flat, in a zip with fixed dates (same files, same zip)."""
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for f in files:
            info = zipfile.ZipInfo(os.path.basename(f), (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(f, 'rb') as fh:
                z.writestr(info, fh.read())
    return path


def column(p, col):
    """A field:<Name> column of part p (the first part of a BOM row)."""
    return p['fields'].get(col[6:], '') if col.startswith('field:') else None


def bom_csv(placed, path, house='jlcpcb', part_field='LCSC', rating_field='Rating'):
    """The assembly BOM in the house's columns: one row per value / footprint / part
    number / MPN / manufacturer / rating (the rating_field field, e.g. "50V X7R").  A
    header that comes twice (e.g. "{part_field}" and MPN with part_field MPN) is written
    once, the first time."""
    house = houses.profile(house)
    keys = merge_rows([_bom_key(p, part_field, rating_field) for p in placed])
    groups = {}
    for p, key in zip(placed, keys):
        groups.setdefault(key, []).append(p)
    rows = sorted(groups.items(), key=lambda kv: natural(kv[1][0]['ref']))
    cols = {}
    for h, c in house.bom.items():
        cols.setdefault(h.replace('{part_field}', part_field), c)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for (v, fp, n, mpn, maker, rating), ps in rows:
            cell = dict(refs=','.join(p['ref'] for p in ps), value=v, footprint=fp,
                        qty=len(ps), part=n, mpn=mpn, manufacturer=maker, rating=rating)
            w.writerow(cell[c] if c in cell else column(ps[0], c) for c in cols.values())
    return path


def _bom_key(p, part_field, rating_field):
    return (p['value'], p['footprint'].split(':')[-1], p['fields'].get(part_field, '').strip(),
            first_field(p['fields'], MPN_FIELDS), first_field(p['fields'], MANUFACTURER_FIELDS),
            p['fields'].get(rating_field, '').strip())


_KEY_NAMES = ('value', 'footprint', None, 'MPN', 'manufacturer', 'rating')


def _differences(parts, keys):
    """'parts that differ in rating: 16V X7R on C1, C2; 16V on C3': each BOM key field
    (_bom_key) that holds more than one filled-in value among parts, with the refs of each
    value; a field left empty on some parts doesn't count, as merge_rows fills it in."""
    found = []
    one_mpn = keys[0][3] and all(k[3] == keys[0][3] for k in keys)
    for i, name in enumerate(_KEY_NAMES):
        if name == 'value' and one_mpn:          # a value used as a label: no conflict
            continue
        refs = {}
        for p, k in zip(parts, keys):
            if name and k[i]:
                refs.setdefault(k[i], []).append(p['ref'])
        if len(refs) > 1:
            found.append((name, '; '.join(f'{v} on {", ".join(r)}' for v, r in refs.items())))
    if not found:
        return 'different parts: ' + ', '.join(
            f'{p["ref"]} {p["value"]} {p["footprint"].split(":")[-1]}' for p in parts)
    names = [n for n, _ in found]
    names = names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]
    return f'parts that differ in {names}: ' + '; '.join(
        (f'{n} ' if len(found) > 1 else '') + d for n, d in found)


def _same_part(a, b):
    """Two BOM keys (value, footprint, part number, MPN, manufacturer, rating) are one part:
    the same part number and footprint, no MPN / manufacturer / rating that disagree, and
    the same value or the same MPN (a value used as a label, e.g. "24 V in" and "CAN" on
    one terminal type)."""
    if not a[2] or a[1:3] != b[1:3]:
        return False
    if any(x and y and x != y for x, y in zip(a[3:], b[3:])):
        return False
    return a[0] == b[0] or (a[3] and a[3] == b[3])


def merge_rows(keys):
    """One BOM key per part, with the keys of parts that are one part (_same_part) merged:
    a field that only some of them fill comes from those, and differing values give way
    to the MPN."""
    rows = []                                    # [members' keys]
    for k in keys:
        row = next((r for r in rows if all(_same_part(k, m) for m in r)), None)
        if row is None:
            rows.append([k])
        else:
            row.append(k)
    merged = {}
    for r in rows:
        first = lambda i: next((m[i] for m in r if m[i]), '')
        value = r[0][0] if len({m[0] for m in r}) == 1 else first(3)
        key = (value, r[0][1], r[0][2], first(3), first(4), first(5))
        for m in r:
            merged.setdefault(m, key)
    return [merged[k] for k in keys]


def positions(pcb):
    """{ref: dict(x, y, rot, side, value, package)} from kicad-cli's position file (mm, y up
    as in the Gerbers, absolute origin)."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, 'pos.csv')
        kicad_cli('pcb', 'export', 'pos', '--format', 'csv', '--units', 'mm', '--side', 'both',
                  '-o', out, pcb)
        with open(out, newline='', encoding='utf-8') as f:
            rows = list(csv.DictReader(f))
    return {r['Ref']: dict(x=float(r['PosX']), y=float(r['PosY']), rot=float(r['Rot']),
                           side=r['Side'], value=r['Val'], package=r['Package'])
            for r in rows}


def cpl_rows(placed, pos, rotation_field='Rotation Offset', problems=None):
    """(rows, findings): the placement file's rows [(part, position, rotation)] (a part's
    rotation field, in degrees, added to its rotation) and errors for parts without a
    position or with a bad offset.  problems: as in check_parts()."""
    problems = [] if problems is None else problems
    out, rows = [], []
    for p in placed:
        q = pos.get(p['ref'])
        if q is None:
            out.append(('error', f'{p["ref"]}: kicad-cli gave it no position', ''))
            problems.append(problem(p, 'error', 'no position from kicad-cli'))
            continue
        off = p['fields'].get(rotation_field, '').strip() if rotation_field else ''
        try:
            rot = (q['rot'] + (float(off) if off else 0.0)) % 360
        except ValueError:
            out.append(('error', f'{p["ref"]}: {rotation_field} {off!r} is not a number', ''))
            problems.append(problem(p, 'error', f'{rotation_field} {off!r} is not a number'))
            rot = q['rot'] % 360
        rows.append((p, q, rot))
    return rows, out


def cpl_csv(placed, pos, path, house='jlcpcb', rotation_field='Rotation Offset', rows=None):
    """The placement file of the placed parts in the house's columns (rows: cpl_rows(),
    made here when not given).  Returns findings for parts without a position or a bad
    offset."""
    house = houses.profile(house)
    out = []
    if rows is None:
        rows, out = cpl_rows(placed, pos, rotation_field)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(house.cpl)
        for p, q, rot in rows:
            cell = dict(ref=p['ref'], value=q['value'], package=q['package'],
                        x=f'{q["x"]:.4f}{house.units}', y=f'{q["y"]:.4f}{house.units}',
                        rot=f'{rot:g}', side=house.sides[q['side'] != 'top'])
            w.writerow(cell[c] if c in cell else column(p, c) for c in house.cpl.values())
    return out


# what each file at the top of the output folder is for: (ending, uploads key, label)
PURPOSE = (('-gerbers.zip', 'gerbers', 'PCB order: the Gerber upload'),
           ('-bom.csv', 'bom', 'assembly order: the BOM'),
           ('-cpl.csv', 'cpl', 'assembly order: the CPL / pick-and-place / position file'),
           ('-manifest.json', None, 'what made these files, not uploaded'),
           ('.png', None, 'picture, not uploaded'))
PAINT = dict(error='1;31', warning='33', stop='1;31', ok='32')


def purpose(path):
    """(uploads key, label) of a file pcb fab writes, or (None, '')."""
    return next(((k, label) for end, k, label in PURPOSE if path.endswith(end)), (None, ''))


@dataclass
class FabResult:
    board: str
    output: str
    house: str
    layers: list = field(default_factory=list)       # copper layers
    files: list = field(default_factory=list)
    placed: list = field(default_factory=list)       # refs
    left_out: list = field(default_factory=list)     # (ref, why)
    findings: list = field(default_factory=list)     # (severity, message, where)
    problems: list = field(default_factory=list)     # problem(): per part
    stopped: bool = False                            # errors: nothing was written
    order: dict = field(default_factory=dict)

    @property
    def ok(self):
        return not any(s == 'error' for s, _, _ in self.findings)

    @property
    def uploads(self):
        """{'gerbers' | 'bom' | 'cpl': path} of the files the house gets."""
        out = {}
        for f in self.files:
            k = purpose(f)[0]
            if k and os.path.dirname(f) == self.output:
                out[k] = f
        return out

    def as_dict(self):
        return dict(board=self.board, output=self.output, house=self.house, ok=self.ok,
                    stopped=self.stopped, copper_layers=self.layers, files=self.files,
                    uploads=self.uploads, placed=self.placed,
                    left_out=[dict(ref=r, why=w) for r, w in self.left_out],
                    findings=[dict(severity=s, message=m, where=w)
                              for s, m, w in self.findings],
                    problems=self.problems)

    def text(self, color=False):
        """The report; color: errors red, warnings yellow (ANSI)."""
        def paint(s, kind):
            return f'\033[{PAINT[kind]}m{s}\033[0m' if color and kind in PAINT else s
        lines = [f'{os.path.relpath(self.output)}: {os.path.basename(self.board)}, '
                 f'{len(self.layers)} copper layers, {self.house} formats']
        top = [f for f in self.files if os.path.dirname(f) == self.output]
        width = max((len(os.path.relpath(f)) for f in top), default=0)
        lines += [f'  wrote {os.path.relpath(f):{width}s}  {purpose(f)[1]}'.rstrip()
                  for f in top]
        if self.placed or self.left_out:
            manual = self.order.get('hand_solder')
            target = 'for hand soldering' if manual else 'placed by the house'
            lines.append(f'  {len(self.placed)} parts {target}')
        if self.left_out:
            lines.append('  left out: ' + ', '.join(f'{r} ({w})' for r, w in self.left_out))
        rank = dict(error=0, warning=1)
        lines += [paint(f'  {s.upper():7s} {m}', s)
                  for s, m, _ in sorted(self.findings, key=lambda f: rank.get(f[0], 2))]
        if self.problems:
            ps = sorted(self.problems, key=lambda p: (rank.get(p['severity'], 2),
                                                      natural(p['ref'])))
            w = [max(len(p[k] or '-') for p in ps) for k in ('ref', 'value', 'footprint')]
            lines.append('  parts to fix:')
            lines += [paint(f'    {p["ref"] or "-":{w[0]}s}  {p["value"] or "-":{w[1]}s}  '
                            f'{p["footprint"] or "-":{w[2]}s}  {p["problem"]}', p['severity'])
                      for p in ps]
        if self.stopped:
            old = os.path.isdir(self.output) and os.listdir(self.output)
            lines.append(paint('  STOPPED: the order would fail, nothing written'
                               + (f' (the files in {os.path.relpath(self.output)} are from '
                                  'an earlier run)' if old else '')
                               + '. Fix the errors, or run again with --force', 'stop'))
        return '\n'.join(lines)


def order_settings(house, assembly, part_field, exclude, rotation_field, sides, rating_field):
    """Effective settings, including CLI overrides and the ordered house columns."""
    profile = houses.profile(house)
    data = profile.model_dump(mode='json')
    for key in ('bom', 'cpl'):
        data[key] = [[k, v] for k, v in data[key].items()]
    return dict(house=profile.name, profile=data, sides=sides, assembly=assembly,
                part_field=part_field if assembly else None,
                rotation_field=rotation_field if assembly else None,
                rating_field=rating_field if assembly else None,
                exclude=sorted(set(exclude), key=natural) if assembly else None)


def order_errors(record, expected):
    """Compare a stored manifest with the effective settings of this order."""
    if record.get('hand_solder') and 'hand_solder' not in expected:
        expected = dict(expected, hand_solder=False)
    return [f'manifest differs from order setting {key}: regenerate the package'
            for key, value in expected.items() if key not in record or record[key] != value]


def reference_errors(root, stem, house, part_field, expected):
    """Read both upload lists independently, including duplicate designators."""
    errors = []
    for kind, column_name in [('bom', 'refs'), ('cpl', 'ref')]:
        columns = getattr(house, kind)
        header = next((h for h, c in columns.items() if c == column_name), None)
        if header is None:
            errors.append(f'house profile lacks {kind} designators')
            continue
        if kind == 'bom':
            header = header.replace('{part_field}', part_field)
        path = os.path.join(root, f'{stem}-{kind}.csv')
        try:
            with open(path, encoding='utf-8', newline='') as f:
                reader = csv.DictReader(f, strict=True)
                if header not in (reader.fieldnames or []):
                    raise ValueError(f'missing column {header}')
                refs = [r.strip() for row in reader for r in (row.get(header) or '').split(',')]
        except (OSError, ValueError, csv.Error) as e:
            errors.append(f'cannot read {kind} references: {e}')
            continue
        if sorted(refs) != sorted(expected):
            errors.append(f'{kind} references differ from the order: '
                          f'missing {sorted(set(expected) - set(refs))}, '
                          f'extra {sorted(set(refs) - set(expected))}, '
                          f'duplicates {len(refs) - len(set(refs))}')
    return errors


def make(pcb, outdir, house='jlcpcb', assembly=True, part_field='LCSC', exclude=(),
         rotation_field='Rotation Offset', preview=True, width=2200, sides='both',
         rating_field='Rating', force=False, name=None, hand_solder=False):
    """Everything the house needs, into outdir:
      gerbers/                  Gerbers and drill files (gerbers())
      <board>-gerbers.zip       the same files, to upload
      <board>-bom.csv           assembly BOM, <board>-cpl.csv placement (with assembly)
      <board>-top.png / -bottom.png   pictures of the Gerbers (with preview)
      <board>-manifest.json     what made them (manifest())
    <board> is the board file's name without .kicad_pcb, or name when given (e.g.
    "board-revB"); the Gerber and drill files are renamed to match.
    house is a name or a houses.House (a project's own: `config.fab.profile()`).  sides
    'top': a single-sided board (fab_layers()); anything on its back is an error.
    Everything is checked first: while an error would fail the order (the house can't
    make the board or can't order a part, see check_parts(); zone fills out of date, see
    zone_fills()), nothing is written and the result is `stopped`, unless force.  Returns
    a FabResult; its problems say per part what to fix."""
    house = houses.profile(house)
    if not os.path.exists(pcb):
        raise FileNotFoundError(f'no board at {pcb}')
    outdir = os.path.abspath(outdir)
    stem = output_stem(pcb, name)
    t = read_board(pcb)
    r = FabResult(os.path.abspath(pcb), outdir, house.name,
                  ['F.Cu'] if sides == 'top' else copper_layers(pcb, t))
    r.findings = [('error', f'single-sided board (fab.sides "top"): {w}', '')
                  for w in (back_side_use(pcb, t) if sides == 'top' else ())]
    if assembly:
        placed, r.left_out, found = check_parts(board_parts(pcb, t), exclude, part_field,
                                                house, r.problems, hand_solder=hand_solder)
        r.placed = [p['ref'] for p in placed]
        rows, bad = cpl_rows(placed, positions(pcb), rotation_field, r.problems)
        r.findings += found + bad
    if not r.ok and not force:
        r.stopped = True
        return r
    gdir = os.path.join(outdir, 'gerbers')
    with tempfile.TemporaryDirectory() as tmp:
        made = gerbers(pcb, tmp, t, sides)
        r.findings += zone_fills(pcb, made, t, sides)
        if not r.ok and not force:
            r.stopped = True
            return r
        clear_outputs(gdir)
        made = [shutil.move(f, os.path.join(gdir, renamed(os.path.basename(f), pcb, stem)))
                for f in made]
    r.files = made + [zip_files(made, os.path.join(outdir, f'{stem}-gerbers.zip'))]
    if assembly:
        r.files.append(bom_csv(placed, os.path.join(outdir, f'{stem}-bom.csv'), house,
                               part_field, rating_field))
        cpl = os.path.join(outdir, f'{stem}-cpl.csv')
        cpl_csv(placed, None, cpl, house, rotation_field, rows)
        r.files.append(cpl)
    if preview:
        from . import gerber
        layers = gerber.load(made)
        # a single-sided board's back is bare (aluminum): no Gerber to draw it from
        for side in ('top',) if sides == 'top' else ('top', 'bottom'):
            png = os.path.join(outdir, f'{stem}-{side}.png')
            gerber.plot(layers, png, side=side, width=width)
            r.files.append(png)
    settings = order_settings(house, assembly, part_field, exclude, rotation_field,
                              sides, rating_field)
    if hand_solder:
        settings['hand_solder'] = True
    r.order = settings
    r.files.append(manifest(pcb, outdir, r.files, name=stem, **settings))
    return r


# ------------------------------------------------------------------ provenance
def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def git_state(path, ignore=None):
    """dict(commit, dirty) of the git work tree that holds path, or None outside one.
    dirty: tracked files under path's folder changed since the commit, the folder ignore
    (the fab output) not counted."""
    d = os.path.dirname(os.path.abspath(path))
    spec = ['--', '.']
    if ignore and not os.path.relpath(ignore, d).startswith('..'):
        spec.append(f':(exclude){os.path.relpath(ignore, d)}')

    def git(*a):
        return subprocess.run(['git', '-C', d, *a], capture_output=True, text=True,
                              check=True).stdout.strip()
    try:
        commit = git('rev-parse', 'HEAD')
        dirty = bool(git('status', '--porcelain', '--untracked-files=no', *spec))
    except (OSError, subprocess.CalledProcessError):
        return None
    return dict(commit=commit, dirty=dirty)


def output_stem(pcb, name=None):
    """What the output files are named after: name, or the board file without .kicad_pcb."""
    if name and (os.sep in name or name in ('.', '..')):
        raise ValueError(f'fab name {name!r}: a file name, not a path')
    return name or os.path.splitext(os.path.basename(pcb))[0]


def renamed(fname, pcb, stem):
    """A file kicad-cli named after the board (<board>-F_Cu.gtl), named after stem."""
    board = os.path.splitext(os.path.basename(pcb))[0]
    return stem + fname[len(board):] if fname.startswith(board + '-') else fname


def manifest_path(pcb, outdir, name=None):
    return os.path.join(outdir, output_stem(pcb, name) + '-manifest.json')


def manifest(pcb, outdir, files, name=None, **settings):
    """Write <board>-manifest.json into outdir: when and from which board file (its sha256
    and git commit, `dirty` when it had uncommitted changes) the files were made, by which
    kicad-harness and KiCad, the settings, and each file's sha256 by its path in outdir."""
    v = kicad_version()
    data = dict(made=datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
                kicad_harness=running(), kicad='.'.join(map(str, v)) if v else None,
                board=os.path.basename(pcb), board_sha256=sha256(pcb),
                git=git_state(pcb, outdir), name=output_stem(pcb, name), **settings,
                files={os.path.relpath(f, outdir): sha256(f) for f in sorted(files)})
    path = manifest_path(pcb, outdir, name)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
        f.write('\n')
    return path


def read_manifest(pcb, outdir, name=None):
    """The manifest pcb fab wrote into outdir (named after name, see make()), or None."""
    path = manifest_path(pcb, outdir, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def undated(data):
    """A Gerber or drill file's bytes without the lines that hold the run's date."""
    return b'\n'.join(ln for ln in data.splitlines()
                      if not DATE_LINE.match(ln.decode('utf-8', 'replace')))


def same_output(a, b):
    """Whether files a and b of two pcb fab runs hold the same: Gerber and drill files
    with their date lines left out, a zip by its members, anything else byte for byte."""
    if a.endswith('.zip'):
        with zipfile.ZipFile(a) as za, zipfile.ZipFile(b) as zb:
            if sorted(za.namelist()) != sorted(zb.namelist()):
                return False
            return all(undated(za.read(n)) == undated(zb.read(n)) for n in za.namelist())
    with open(a, 'rb') as fa, open(b, 'rb') as fb:
        da, db = fa.read(), fb.read()
    return undated(da) == undated(db) if OUTPUT_EXT.search(a) else da == db


@dataclass
class VerifyResult:
    board: str
    output: str
    manifest: dict = None                            # read_manifest(), None without one
    files: list = field(default_factory=list)        # (path in output, same|differs|missing|extra)
    findings: list = field(default_factory=list)     # (severity, message, where)

    @property
    def ok(self):
        return all(st == 'same' for _, st in self.files) and \
            not any(s == 'error' for s, _, _ in self.findings)

    def as_dict(self):
        return dict(board=self.board, output=self.output, ok=self.ok, manifest=self.manifest,
                    files=[dict(path=p, status=st) for p, st in self.files],
                    findings=[dict(severity=s, message=m, where=w)
                              for s, m, w in self.findings])

    def text(self, color=False):
        def paint(s, kind):
            return f'\033[{PAINT[kind]}m{s}\033[0m' if color and kind in PAINT else s
        lines = [f'{os.path.relpath(self.output)}: checked against {os.path.basename(self.board)}'
                 ' (made again, dates left out; pictures not compared)']
        m = self.manifest
        if m:
            g = m.get('git') or {}
            lines.append(f'  manifest: made {m.get("made")} by kicad-harness '
                         f'{m.get("kicad_harness")}, '
                         f'KiCad {m.get("kicad")}' + (f', commit {g["commit"][:12]}'
                                                      + (' (uncommitted changes)'
                                                         if g.get('dirty') else '')
                                                      if g.get('commit') else ''))
        bad = [(p, st) for p, st in self.files if st != 'same']
        lines.append(f'  {len(self.files) - len(bad)} of {len(self.files)} files the same')
        lines += [paint(f'  {st.upper():7s} {p}', 'error') for p, st in bad]
        rank = dict(error=0, warning=1)
        lines += [paint(f'  {s.upper():7s} {msg}', s)
                  for s, msg, _ in sorted(self.findings, key=lambda f: rank.get(f[0], 2))]
        lines.append(paint('  OK: the files are what this board makes', 'ok') if self.ok else
                     paint('  NOT the files this board makes', 'stop'))
        return '\n'.join(lines)


def verify(pcb, outdir, **kw):
    """Whether the files in outdir are the ones `make(pcb, outdir, **kw)` writes: makes them
    again into a scratch folder (no pictures, even when an error would stop the order) and
    compares each upload and Gerber (same_output()), and the board against the manifest's
    hash.  Writes nothing in outdir."""
    outdir = os.path.abspath(outdir)
    name = kw.get('name')
    r = VerifyResult(os.path.abspath(pcb), outdir, read_manifest(pcb, outdir, name))
    if r.manifest is None:
        r.findings.append(('warning', f'no {os.path.basename(manifest_path(pcb, outdir, name))}: '
                           'these files predate the manifest, or were not made by pcb fab', ''))
    elif r.manifest.get('board_sha256') != sha256(pcb):
        r.findings.append(('info', 'the board file differs from the one in the manifest '
                           '(the files are compared all the same)', ''))
    with tempfile.TemporaryDirectory() as tmp:
        new = make(pcb, tmp, **{**kw, 'preview': False, 'force': True})
        r.findings += [f for f in new.findings if f[0] == 'error']
        if r.manifest is not None:
            r.findings += [('error', msg, '') for msg in order_errors(r.manifest, new.order)]
        made = {os.path.relpath(f, tmp): f for f in new.files
                if not f.endswith('-manifest.json')}
        for rel, f in sorted(made.items()):
            old = os.path.join(outdir, rel)
            r.files.append((rel, 'missing' if not os.path.exists(old) else
                            'same' if same_output(old, f) else 'differs'))
        gdir = os.path.join(outdir, 'gerbers')
        if os.path.isdir(gdir):
            r.files += [(os.path.join('gerbers', n), 'extra') for n in sorted(os.listdir(gdir))
                        if OUTPUT_EXT.search(n) and os.path.join('gerbers', n) not in made]
    return r
