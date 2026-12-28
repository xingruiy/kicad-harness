"""Checks and outputs read from a KiCad schematic through kicad-cli.

- export(): netlist and components;
- erc(): ERC violations by severity; exclude_erc(): accepted ones written to the project
  file's ERC exclusions with a comment;
- bom_rules() / check(): ERC plus the BOM rules, as a CheckResult;
- render(): every sheet as SVG, named after its file (and copy);
- bom_md() / pinmap_md(): Markdown tables to keep next to the rendered sheets; bom_csv();
- read_nets() / netdiff(): two netlists compared, for a sheet rearranged (rule S2);
- field_fixes(): values that hold a rating, package or part number, hidden ratings,
  missing Package fields (rule S3); note_fixes(): notes as dot bullet points.
"""
import copy
import csv
import json
import os
import re
import shutil
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field

from .changes import DEFINITION, Instance
from .sexpr import S, find, find_all, is_hidden as sexpr_hidden, parse, set_hidden, unhide
from .tools import kicad_cli

SIZED_FP = re.compile(r'_\d{4}_\d{4}Metric')    # R_0402_1005Metric: named after the package code
AUTO_NET = re.compile(r'^(.*/)?(Net-\(|unconnected-\()')   # names KiCad makes up
RATING = re.compile(r'(±?[\d.,/]+\s*[mkMuµ]?(V|W|A|%)|\d+\s*ppm(/K|/°C)?|X\d[A-Z]|C0G|NP0|'
                    r'Y5V|Z5U)', re.I)
PACKAGE = re.compile(r'0201|0402|0603|0805|1206|1210|1812|2010|2512')
PART_NUMBER = re.compile(r'(?=[A-Z0-9-]*[A-Z])(?=[A-Z0-9-]*\d)'
                         r'(?!\d+[PNUMKG]?(HZ|F|H|V|A|W|OHM)$)'   # 25MHZ, 100NF: a quantity
                         r'[A-Z0-9][A-Z0-9-]{4,}')
# the field names a part number (MPN) and its manufacturer go by, first match wins
MPN_FIELDS = ('MPN', 'Manufacturer Part Number', 'Manufacturer_Part_Number', 'MFR_PN',
              'Part Number', 'PN')
MANUFACTURER_FIELDS = ('Manufacturer', 'Manufacturer_Name', 'MFR', 'Mfr')


def first_field(fields, names):
    """The first non-empty one of fields (a part's {name: value}) named in names, any case."""
    low = {k.lower(): v.strip() for k, v in fields.items() if str(v).strip()}
    return next((low[n.lower()] for n in names if n.lower() in low), '')


def is_hidden(p):
    """Whether a placed symbol's property node is hidden (either file format's mark)."""
    return sexpr_hidden(p)


def hidden_ratings(syms, rating_field='Rating', rating_prefixes=('R', 'C', 'L')):
    """Errors for ratings that are set but not shown (rule S3): [message]."""
    return sorted({f'{s["ref"]}: {rating_field} {s["fields"][rating_field]!r} is hidden; '
                   'show it' for s in syms if natural(s['ref'])[0] in rating_prefixes
                   and s['fields'].get(rating_field) and rating_field in s['hidden']},
                  key=natural)


def natural(ref):
    """Sort key: R2 before R10."""
    m = re.match(r'([A-Za-z#]*)(\d*)(.*)', ref)
    return m.group(1), int(m.group(2) or 0), m.group(3)


def export(sch):
    """(nets, comps): nets {name: [(ref, pin, pin function)]}; comps {ref: dict(value,
    footprint, dnp, in_bom, fields, lib_id, datasheet)} for every part (power symbols and
    flags left out)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'out.net')
        kicad_cli('sch', 'export', 'netlist', '--format', 'kicadsexpr', '-o', out, sch)
        t = parse(open(out, encoding='utf-8').read())
    nets = {}
    for net in find_all(find(t, 'nets'), 'net'):
        nodes = []
        for n in find_all(net, 'node'):
            ref = find(n, 'ref')[1]
            if ref.startswith('#'):
                continue
            fn = find(n, 'pinfunction')
            nodes.append((ref, find(n, 'pin')[1], fn[1] if fn else ''))
        if nodes:
            nets[find(net, 'name')[1]] = nodes
    comps = {}
    for c in find_all(find(t, 'components'), 'comp'):
        ref = find(c, 'ref')[1]
        fields = {find(fl, 'name')[1]: (fl[2] if len(fl) > 2 else '') for fl in
                  find_all(find(c, 'fields') or [], 'field')}
        props = {find(p, 'name')[1] for p in find_all(c, 'property')}
        fp = find(c, 'footprint')
        ds = find(c, 'datasheet')
        src = find(c, 'libsource')
        lib_id = f"{find(src, 'lib')[1]}:{find(src, 'part')[1]}" if src else ''
        comps[ref] = dict(value=find(c, 'value')[1], fields=fields, dnp='dnp' in props,
                          in_bom='exclude_from_bom' not in props,
                          footprint=fp[1] if fp else '', lib_id=lib_id,
                          datasheet=ds[1] if ds and ds[1] != '~' else '')
    return nets, comps


def _label_names(texts):
    """Map ERC item UUIDs to original net names independently of KiCad's locale."""
    names = {}
    for text in texts.values():
        tree = parse(text)
        for tag in ('label', 'global_label', 'hierarchical_label'):
            for label in find_all(tree, tag):
                uid = find(label, 'uuid')
                if uid:
                    names[uid[1]] = label[1]
        for symbol in find_all(tree, 'symbol'):
            props = {p[1]: p[2] for p in find_all(symbol, 'property')}
            uid = find(symbol, 'uuid')
            if uid and props.get('Reference', '').startswith('#') and props.get('Value'):
                names[uid[1]] = props['Value']
    return names


def erc(sch, *, net_names=None, report=None):
    """ERC descriptions by severity, including excluded findings and ignored tests.
    `report`: an erc_report() of it that is there already."""
    report = report or erc_report(sch)
    files = [os.path.basename(sch)] + sorted({f for _, f in sheet_tree(sch)})
    folder = os.path.dirname(os.path.abspath(sch))
    texts = {f: open(os.path.join(folder, f), encoding='utf-8').read() for f in files
             if os.path.exists(os.path.join(folder, f))}

    scale = erc_pos_scale(report, sheets_page(sch))
    mm = scale / 1e4                                    # report units to mm on the sheet
    exclusions, paths = project_erc_exclusions(sch), sheet_uuid_paths(sch)

    def where(item):              # kicad-cli may file an item under another sheet's path
        uuid = item.get('uuid')
        f = next((f for f, t in texts.items() if uuid and f'"{uuid}"' in t), None)
        pos = item.get('pos')
        at = f" at ({round(pos['x'] * mm, 2):g}, {round(pos['y'] * mm, 2):g})" if pos else ''
        return f'{f}{at}: ' if f else ''

    labels = None
    sev = defaultdict(list)
    for test in report.get('ignored_checks', []):
        sev['ignored'].append(test['key'])
    for sheet in report.get('sheets', []):
        for v in sheet.get('violations', []):
            items = '; '.join(where(i) + i.get('description', '') for i in v.get('items', []))
            twin = excluded_twin(v, paths.get(sheet.get('path', '/')), scale, exclusions)
            message = f"{sheet.get('path', '')} {v['type']}: {v['description']} [{items}]"
            if net_names is not None and v['type'] == 'multiple_net_names':
                if labels is None:
                    labels = _label_names(texts)
                pair = [labels.get(i.get('uuid')) for i in v.get('items', [])]
                if len(pair) == 2 and all(pair):
                    net_names[message] = pair
            sev['excluded' if v.get('excluded') or twin else v['severity']].append(message)
    return dict(sev)


def erc_report(sch):
    """kicad-cli's ERC report (dict), exclusions included and marked."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'erc.json')
        kicad_cli('sch', 'erc', '--format', 'json', '--severity-all', '--severity-exclusions',
                  '-o', out, sch)
        with open(out, encoding='utf-8') as f:
            report = json.load(f)
        if not isinstance(report, dict) or not isinstance(report.get('sheets'), list) or \
                not report['sheets'] or any(not isinstance(s.get('violations'), list)
                                            for s in report['sheets']):
            raise ValueError('incomplete KiCad ERC report')
        return report


def sheet_file(parent, name):
    """A sheet's file relative to the root schematic's folder: KiCad reads its Sheetfile
    `name` relative to the folder of the `parent` file that holds the sheet."""
    return os.path.normpath(os.path.join(os.path.dirname(parent), name))


def top_sheets(sch):
    """[(name, file)] of the project's top-level sheets, as the .kicad_pro of `sch` lists
    them (schematic.top_level_sheets: a KiCad project may have several), `sch` first; the
    name is '' for the only one."""
    top, pro = os.path.basename(sch), os.path.splitext(sch)[0] + '.kicad_pro'
    try:
        with open(pro, encoding='utf-8') as f:
            listed = json.load(f)['schematic']['top_level_sheets']
        names = {os.path.normpath(t['filename']): t.get('name') or '' for t in listed}
    except (OSError, ValueError, KeyError, TypeError):
        names = {}                       # no project file, or one of before KiCad 10
    if len(names) < 2 or top not in names:
        return [('', top)]
    return [(names.pop(top), top)] + [(n, f) for f, n in names.items()]


def sheet_uuid_paths(sch):
    """{sheet path by names as kicad-cli's ERC report gives it ('/', '/MCU/'): the same
    sheet as KiCad's UUID path from the root ('/<root uuid>', '/<root uuid>/<sheet uuid>')}."""
    folder = os.path.dirname(os.path.abspath(sch))
    top = parse(open(sch, encoding='utf-8').read())
    root = '/' + find(top, 'uuid')[1]
    out = {'/': root}

    def walk(f, names, path, above):
        t = parse(open(os.path.join(folder, f), encoding='utf-8').read())
        for s in find_all(t, 'sheet'):
            props = {p[1]: p[2] for p in find_all(s, 'property')}
            if 'Sheetfile' not in props:
                continue
            n, sub = names + (props.get('Sheetname', ''),), sheet_file(f, props['Sheetfile'])
            here = f"{path}/{find(s, 'uuid')[1]}"
            out['/' + '/'.join(n) + '/'] = here
            if sub not in above and os.path.exists(os.path.join(folder, sub)):
                walk(sub, n, here, above | {sub})
    walk(os.path.basename(sch), (), root, {os.path.basename(sch)})
    return out


ERC_REF = re.compile(r'\b(?:Symbol|Field|Pin of) (#?[A-Z]+[0-9]+)\b')
NIL_UUID = '00000000-0000-0000-0000-000000000000'


def erc_pos_scale(report, page=297.0):
    """Schematic units (100 nm) per unit of the item positions in a kicad-cli ERC report.
    Older KiCad 10 releases (10.0.5) report mm / 100, later ones (10.0.8) mm.  On the old
    scale every position lies within the longest page side (mm) / 100; on the new one that
    would put every item in the page's corner, outside the frame."""
    coords = [abs(c) for s in report.get('sheets', []) for v in s.get('violations', [])
              for i in v.get('items', []) if 'pos' in i
              for c in (i['pos'].get('x', 0), i['pos'].get('y', 0))]
    return 1e6 if coords and max(coords) <= page / 100 else 1e4


def sheets_page(sch):
    """The longest paper side (mm) among the schematic files next to `sch`."""
    from .sheet import PAPER
    folder, longest = os.path.dirname(os.path.abspath(sch)), PAPER['A4'][0]
    for f in os.listdir(folder):
        if f.endswith('.kicad_sch'):
            p = find(parse(open(os.path.join(folder, f), encoding='utf-8').read()), 'paper')
            if p and str(p[1]) == 'User':
                longest = max(longest, float(p[2]), float(p[3]))
            elif p:
                longest = max(longest, *PAPER.get(str(p[1]), PAPER['A4']))
    return longest


def erc_violation_key(v, path, scale):
    """KiCad 10's exclusion key of one ERC violation: type|x|y|uuid|uuid|path|path|path,
    positions in schematic units (100 nm; `scale` per report unit) and each path the
    sheet's UUID path from the root.  None for a violation without items."""
    items = v.get('items', [])
    if not items or not path:
        return None
    pos = items[0]['pos']
    uuids = [i['uuid'] for i in items[:2]] + [NIL_UUID] * (2 - len(items[:2]))
    return '|'.join([v['type'], str(round(pos['x'] * scale)), str(round(pos['y'] * scale)),
                     *uuids, path, path, path])


def item_refs(sch):
    """{uuid of a placed symbol or of one of its pins: {UUID path of a sheet it is on: its
    reference there}}.  What an ERC report says of an item in words is in KiCad's language."""
    folder, out = os.path.dirname(os.path.abspath(sch)), {}
    for _, path, f in sheet_instances(sch):
        t = parse(open(os.path.join(folder, f), encoding='utf-8').read())
        for s in find_all(t, 'symbol'):
            ref = next((p[2] for p in find_all(s, 'property') if p[1] == 'Reference'), '')
            for proj in find_all(find(s, 'instances') or [], 'project'):
                for p in find_all(proj, 'path'):
                    if p[1] == path and find(p, 'reference'):
                        ref = find(p, 'reference')[1]
            for node in (s, *find_all(s, 'pin')):
                if find(node, 'uuid'):
                    out.setdefault(find(node, 'uuid')[1], {})[path] = ref
    return out


def erc_exclusion_keys(report, paths, rules, scale=None, parts=None):
    """[(key, comment)] for the violations of an ERC report that match `rules`: dicts with
    `type`, `refs` (every one named by the violation's items) and optionally `match` (text
    in the violation or item descriptions).  Keys as erc_violation_key(); `scale` per
    report unit, by default erc_pos_scale(report).  `parts`: the schematic's item_refs(), by
    which `refs` are found whatever language KiCad describes the items in."""
    scale = scale or erc_pos_scale(report)
    out = []
    for sheet in report.get('sheets', []):
        path = paths.get(sheet.get('path', '/'))
        for v in sheet.get('violations', []):
            items = v.get('items', [])
            text = ' '.join([v.get('description', '')] + [i.get('description', '') for i in items])
            refs = set(ERC_REF.findall(text))
            for i in items:
                at = (parts or {}).get(i.get('uuid'), {})
                # kicad-cli may file an item under another sheet's path: then the reference
                # it has on every sheet, if that is one
                here = {at[path]} if path in at else set(at.values())
                refs |= here if len(here) == 1 else set()
            for r in rules:
                key = erc_violation_key(v, path, scale)
                if (v['type'] == r['type'] and set(r['refs']) <= refs
                        and r.get('match', '') in text and key):
                    out.append((key, r['comment']))
                    break
    return out


def project_erc_exclusions(sch):
    """{key: comment} of the ERC exclusions in the project file next to `sch`."""
    pro = os.path.splitext(sch)[0] + '.kicad_pro'
    if not os.path.exists(pro):
        return {}
    with open(pro, encoding='utf-8') as f:
        ex = json.load(f).get('erc', {}).get('erc_exclusions', [])
    return {(e[0] if isinstance(e, list) else e): (e[1] if isinstance(e, list) and len(e) > 1
                                                   else '') for e in ex}


def root_uuid_problem(sch):
    """The error when the root schematic's UUID is not the one its project file gives the
    top-level sheet (schematic.top_level_sheets), else None.  kicad-cli roots sheet paths at
    the file's UUID, KiCad's editor at the project's, so an ERC exclusion (keyed by sheet
    path) holds in one of them only: the editor drops its sheet paths on save, and moves
    every symbol instance to its own root.  Happens to a .kicad_pro copied from another
    project."""
    pro = os.path.splitext(sch)[0] + '.kicad_pro'
    if not os.path.exists(pro):
        return None
    with open(pro, encoding='utf-8') as f:
        tops = json.load(f).get('schematic', {}).get('top_level_sheets') or []
    name = os.path.basename(sch)
    want = next((t.get('uuid') for t in tops if t.get('filename') == name), None)
    have = find(parse(open(sch, encoding='utf-8').read()), 'uuid')
    have = have[1] if have else None
    if not want or not have or want == have:
        return None
    if not want.strip('0-'):
        return (f'{os.path.basename(pro)} gives its top-level sheet {name} a UUID of zeros, as '
                f'KiCad does for a project that did not list it: set it to {have}, the (uuid) of '
                f'{name}, in schematic.top_level_sheets')
    return (f"{name} has UUID {have}, but {os.path.basename(pro)} gives its top-level sheet "
            f"{want}: kicad-cli and KiCad's editor then disagree on sheet paths, and the "
            f"editor drops the ERC exclusions' paths on save.  Set the (uuid) of {name} to "
            f"{want}, the root the editor gives symbol instances")


def excluded_twin(v, path, scale, exclusions):
    """True when KiCad left violation `v` unexcluded although its key is excluded: KiCad
    reports some conflicts twice with the same items (pin_to_pin: once per check), keeps
    its exclusions as a set of keys, and marks only the first of identical markers."""
    return not v.get('excluded') and erc_violation_key(v, path, scale) in exclusions


def excluded_twins(sch, report):
    """{id(violation)} of an erc_report() of `sch` whose twin the project excludes."""
    exclusions = project_erc_exclusions(sch)
    if not exclusions:
        return set()
    scale, paths = erc_pos_scale(report, sheets_page(sch)), sheet_uuid_paths(sch)
    return {id(v) for s in report.get('sheets', []) for v in s.get('violations', [])
            if excluded_twin(v, paths.get(s.get('path', '/')), scale, exclusions)}


def moved_exclusion(old, key):
    """True when exclusion `old` is violation `key` at another position: the same check
    on the same items and sheets, its part moved since (the old key no longer matches)."""
    a, b = old.split('|'), key.split('|')
    return a != b and len(a) == len(b) == 8 and a[0] == b[0] and a[3:] == b[3:]


def exclude_erc(sch, rules):
    """Write the ERC violations matching `rules` (see erc_exclusion_keys) into the project
    file's ERC exclusions, keeping the exclusions already there (but for one of the same
    violation at an old position: moved_exclusion), and run ERC again.
    Returns (keys written, [descriptions of matched violations KiCad still reports]).
    Raises ValueError, writing nothing, on a root_uuid_problem()."""
    problem = root_uuid_problem(sch)
    if problem:
        raise ValueError(problem)
    report, paths = erc_report(sch), sheet_uuid_paths(sch)
    scale, parts = erc_pos_scale(report, sheets_page(sch)), item_refs(sch)
    # once each: KiCad reports some conflicts twice (excluded_twin)
    keys = list(dict.fromkeys(erc_exclusion_keys(report, paths, rules, scale, parts)))
    pro = os.path.splitext(sch)[0] + '.kicad_pro'
    with open(pro, encoding='utf-8') as f:
        d = json.load(f)
    ex = d.setdefault('erc', {}).setdefault('erc_exclusions', [])
    have = {(e[0] if isinstance(e, list) else e) for e in ex}
    new = list({k: (k, c) for k, c in keys if k not in have}.values())
    moved = [e for e in ex if any(moved_exclusion(e[0] if isinstance(e, list) else e, k)
                                  for k, _ in new)]
    ex[:] = [e for e in ex if e not in moved] + [[k, c] for k, c in new]
    if new:
        with open(pro, 'w', encoding='utf-8') as f:
            json.dump(d, f, indent=2)
            f.write('\n')
    after = erc_report(sch)
    written = {k for k, _ in keys} | set(project_erc_exclusions(sch))
    left = [{**after, 'sheets': [{**s, 'violations': [v]}]}
            for s in after.get('sheets', []) for v in s.get('violations', [])
            if not v.get('excluded')
            and not excluded_twin(v, paths.get(s.get('path', '/')), scale, written)]
    missed = [f"{r['sheets'][0].get('path', '')} {r['sheets'][0]['violations'][0]['type']}: "
              f"{r['sheets'][0]['violations'][0]['description']}"
              for r in left if erc_exclusion_keys(r, paths, rules, scale, parts)]
    return [k for k, _ in keys], missed


def bom_rules(comps, rating_field='Rating', rating_prefixes=('R', 'C', 'L'),
              package_field='Package'):
    """Errors against the BOM rules: every part whose reference prefix is in
    rating_prefixes shows a rating, and a passive or LED footprint named after a package
    code (R_0402_1005Metric) matches the part's package field."""
    errs = []
    for ref, c in sorted(comps.items(), key=lambda kv: natural(kv[0])):
        prefix = natural(ref)[0]
        if rating_field and prefix in rating_prefixes and not c['fields'].get(rating_field):
            errs.append(f'{ref} has no rating')
        fp = c['footprint']
        size = (c['fields'].get(package_field) or '').split(' ')[0]
        if package_field and SIZED_FP.search(fp) and f'_{size}_' not in fp:
            errs.append(f'{ref} (package {size or "?"}) has footprint {fp}')
    return errs


@dataclass
class CheckResult:
    schematic: str
    parts: int
    errors: list = field(default_factory=list)
    erc: dict = field(default_factory=dict)
    missing_footprints: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.errors

    def as_dict(self):
        return dict(schematic=self.schematic, parts=self.parts, ok=self.ok, errors=self.errors,
                    missing_footprints=self.missing_footprints,
                    erc={k: v for k, v in self.erc.items()})

    def text(self):
        name = os.path.basename(self.schematic)
        lines = [f'{name}: {self.parts} parts']
        for w in self.erc.get('warning', []):
            lines.append(f'  ERC warning {w}')
        for x in self.erc.get('excluded', []):
            lines.append(f'  ERC excluded {x}')
        lines.append(f"  ERC: {len(self.erc.get('error', []))} errors, "
                     f"{len(self.erc.get('warning', []))} warnings, "
                     f"{len(self.erc.get('excluded', []))} excluded")
        lines += [f'  ERROR {e}' for e in self.errors]
        return '\n'.join(lines)


def _reader(sch, trees):
    """read(file) -> the parsed sheet file beside `sch`, from `trees` when it is there."""
    folder, trees = os.path.dirname(os.path.abspath(sch)), {} if trees is None else trees

    def read(f):
        if f not in trees:
            with open(os.path.join(folder, f), encoding='utf-8') as text:
                trees[f] = parse(text.read())
        return trees[f]
    return read


def sheet_instances(sch, trees=None):
    """[(sheet path by names as KiCad's netlist gives it, UUID path, sheet file)] of the root
    and every sheet under it, one entry per copy of a repeated sheet.  With several top-level
    sheets (top_sheets()) each is a root, its path starting with its name; one whose file is
    not there is left out.  trees: {file: tree} of sheets that are parsed already."""
    folder, read = os.path.dirname(os.path.abspath(sch)), _reader(sch, trees)
    out = []

    def walk(f, names, path, above):
        for s in find_all(read(f), 'sheet'):
            props = {p[1]: p[2] for p in find_all(s, 'property')}
            if 'Sheetfile' not in props:
                continue
            n, sub = names + (props.get('Sheetname', ''),), sheet_file(f, props['Sheetfile'])
            here = f"{path}/{find(s, 'uuid')[1]}"
            if sub not in above and os.path.exists(os.path.join(folder, sub)):
                out.append(('/' + '/'.join(n) + '/', here, sub))
                walk(sub, n, here, above | {sub})
    for i, (name, top) in enumerate(top_sheets(sch)):
        if i and not os.path.exists(os.path.join(folder, top)):
            continue
        uuid = find(read(top), 'uuid')
        root, names = '/' + (uuid[1] if uuid else ''), (name,) if name else ()
        out.append(('/' + '/'.join(names + ('',)), root, top))
        walk(top, names, root, {top})
    return out


def symbol_instances(sch, trees=None):
    """[dict(ref, unit, lib_id, sheet, id, path, uuid, file, footprint, drawn)] of every placed
    symbol of a hierarchy, one per copy of its sheet: the reference and unit of that copy (the
    Reference field when no instance matches), the sheet path by names, and the id a
    footprint's (path ...) names the symbol by ('/sheet uuid/symbol uuid', the root's uuid left
    out).  path: the id with the root's uuid; drawn: the name of the sheet's own copy of the
    library symbol.  trees as in sheet_instances()."""
    trees = {} if trees is None else trees
    read, out = _reader(sch, trees), []
    for name, path, f in sheet_instances(sch, trees):
        below = ''.join('/' + x for x in path.split('/')[2:])      # '/root/a/b' -> '/a/b'
        for s in find_all(read(f), 'symbol'):
            if not find(s, 'lib_id'):
                continue
            props = {p[1]: p[2] for p in find_all(s, 'property') if len(p) > 2}
            ref = props.get('Reference', '')
            unit = find(s, 'unit')[1] if find(s, 'unit') else 1
            for proj in find_all(find(s, 'instances') or [], 'project'):
                for p in find_all(proj, 'path'):
                    if p[1] == path:
                        ref = find(p, 'reference')[1] if find(p, 'reference') else ref
                        unit = find(p, 'unit')[1] if find(p, 'unit') else unit
            uuid = (find(s, 'uuid') or [0, ''])[1]
            out.append(dict(ref=str(ref), unit=str(unit), lib_id=find(s, 'lib_id')[1],
                            sheet=name, id=f'{below}/{uuid}' if uuid else '',
                            path=f'{path}/{uuid}', uuid=uuid, file=f,
                            footprint=str(props.get('Footprint', '')),
                            drawn=(find(s, 'lib_name') or find(s, 'lib_id'))[1]))
    return out


class Uses:
    """Where the parts, sheets and library entries of a project (project.Project) are used.
    `symbols`: symbol_instances(); `sheets`: sheet_instances().  trees: {sheet file: tree},
    board: the board's tree, where they are not as the files have them."""

    def __init__(self, p, trees=None, board=None):
        self.p, there = p, os.path.exists(p.schematic)
        trees = dict(trees or {})
        self.sheets = sheet_instances(p.schematic, trees) if there else []
        self.symbols = symbol_instances(p.schematic, trees) if there else []
        if board is None and os.path.exists(p.board):
            with open(p.board, encoding='utf-8') as f:
                board = parse(f.read())
        self.footprints = find_all(board or [], 'footprint')

    def document(self, path):
        """A file of the KiCad folder as a change set names it: relative to the root."""
        return os.path.relpath(os.path.join(self.p.kicad_dir, path), self.p.root)

    def find(self, target):
        """The rows of `symbols` that a target names: the one at a full UUID path
        ('/root/sheet/symbol'), or all units of a reference.  KeyError for none; ValueError
        for a reference that two parts have."""
        key = 'path' if target.startswith('/') else 'ref'
        found = [r for r in self.symbols if r[key] == target]
        if not found:
            raise KeyError(f'no symbol {target} in the schematic')
        if len({r['unit'] for r in found}) < len(found):
            raise ValueError(f'{target} names {len(found)} symbols: take one by its path: '
                             + ', '.join(r['path'] for r in found))
        return found

    def reach(self, found, units=True):
        """The rows where a change to the symbols of `found` shows: every copy of their sheets
        and, for what a whole part shares (units: value, footprint, fields), its other units."""
        paths = {r['path'] for r in found}
        while True:
            nodes = {(r['file'], r['uuid']) for r in self.symbols if r['path'] in paths}
            refs = {r['ref'] for r in self.symbols if units and r['path'] in paths
                    and r['ref'] and not r['ref'].endswith('?')}
            more = [r for r in self.symbols if (r['file'], r['uuid']) in nodes or r['ref'] in refs]
            if len(more) == len(paths):
                return more
            paths = {r['path'] for r in more}

    def instance(self, row):
        return Instance(id=row['path'], document=self.document(row['file']), sheet=row['sheet'],
                        ref=row['ref'], unit=row['unit'])

    def of_symbol(self, *lib_ids):
        """[Instance] of the symbols placed from these library entries."""
        return [self.instance(r) for r in self.symbols if r['lib_id'] in lib_ids]

    def of_footprint(self, *fpids):
        """[Instance] of the parts that name one of these footprints, and of their copies on
        the board."""
        board = os.path.relpath(self.p.board, self.p.root)
        return [self.instance(r) for r in self.symbols if r['footprint'] in fpids] + [
            Instance(id=str(find(fp, 'uuid')[1]), document=board, ref=str(next(
                (x[2] for x in find_all(fp, 'property') if x[1] == 'Reference'), '')))
            for fp in self.footprints if fp[1] in fpids and find(fp, 'uuid')]

    def of(self, change):
        """[Instance]: every place where a changes.Change shows."""
        from .libraries import all_symbols, family, nicknames
        doc, name = change.document, change.uuid.removeprefix(DEFINITION)
        if doc.endswith('.kicad_pcb'):
            return []                                           # the item itself
        if doc.endswith('.kicad_sch'):
            key = {'library_symbol': 'drawn', 'symbol': 'uuid'}.get(change.type)
            if key:
                return [self.instance(r) for r in self.symbols
                        if r[key] == name and self.document(r['file']) == doc]
            return [Instance(id=path, document=doc, sheet=names)
                    for names, path, f in self.sheets if self.document(f) == doc]
        path = os.path.join(self.p.root, doc)
        if change.type == 'library_footprint':
            return self.of_footprint(*(f'{n}:{name}' for n in nicknames(self.p.fp_libs, path)))
        return self.of_symbol(*(f'{n}:{x}' for n in nicknames(self.p.sym_libs, path)
                                for x in family(all_symbols(self.p.sym_libs[n]), name)))


def duplicate_refs(sch):
    """[error] per reference two symbols share, power symbols and flags included: KiCad's
    editor reports these (duplicate_reference) but kicad-cli's ERC never checks them.  The
    reference of each sheet copy is its instance's (the Reference field when none matches);
    the units of one multi-unit part may share it.  [] when the project ignores the check."""
    pro = os.path.splitext(sch)[0] + '.kicad_pro'
    if os.path.exists(pro):
        with open(pro, encoding='utf-8') as f:
            sev = json.load(f).get('erc', {}).get('rule_severities', {})
        if sev.get('duplicate_reference') == 'ignore':
            return []
    uses = defaultdict(list)
    for s in symbol_instances(sch):
        if s['ref'] and not s['ref'].endswith('?'):
            uses[s['ref']].append((s['sheet'], s['unit'], s['lib_id']))
    errs = []
    for ref, u in sorted(uses.items(), key=lambda kv: natural(kv[0])):
        units, libs = [x[1] for x in u], {x[2] for x in u}
        if len(u) > 1 and (len(set(units)) < len(units) or len(libs) > 1):
            errs.append(f"{ref} names {len(u)} symbols (on {', '.join(sorted({x[0] for x in u}))})"
                        ": give each its own reference (KiCad's editor reports "
                        "duplicate_reference; kicad-cli's ERC does not check it)")
    return errs


def check(sch, need_footprints=True, comps=None, **rules):
    """ERC and BOM rules for one schematic.  rules: bom_rules() keywords."""
    if comps is None:
        _, comps = export(sch)
    errs = bom_rules(comps, **rules)
    errs += hidden_ratings(symbols(sch), rules.get('rating_field', 'Rating'),
                           rules.get('rating_prefixes', ('R', 'C', 'L')))
    missing = sorted((r for r, c in comps.items() if not c['footprint']), key=natural)
    if missing and need_footprints:
        errs.append(f'no footprint: {", ".join(missing)}')
    errs += [p for p in [root_uuid_problem(sch)] if p] + duplicate_refs(sch)
    sev = erc(sch)
    errs += ['ERC ' + e for e in sev.get('error', [])]
    return CheckResult(sch, len(comps), errs, sev, missing)


def sheet_tree(sch):
    """[(sheet names from the root down, sheet file)] of every sub-sheet under a root
    schematic (this file only, not the project's other top-level sheets), depth first; a
    sheet file used more than once is listed once per copy."""
    folder = os.path.dirname(os.path.abspath(sch))
    out = []

    def walk(f, names, above):
        t = parse(open(os.path.join(folder, f), encoding='utf-8').read())
        for s in find_all(t, 'sheet'):
            props = {p[1]: p[2] for p in find_all(s, 'property')}
            if 'Sheetfile' not in props:
                continue
            path = names + (props.get('Sheetname', ''),)
            sub = sheet_file(f, props['Sheetfile'])
            out.append((path, sub))
            if sub not in above and os.path.exists(os.path.join(folder, sub)):
                walk(sub, path, above | {sub})
    walk(os.path.basename(sch), (), {os.path.basename(sch)})
    return out


def sheet_svg_names(tree):
    """{sheet names: SVG file stem}: a sheet file used once is named after the file, each
    copy of a repeated one <file>-<sheet name> (<file>-<path> when the names repeat too)."""
    copies = defaultdict(list)
    for names, f in tree:
        copies[f].append(names)
    safe = lambda x: re.sub(r'[^\w.-]+', '_', x)
    out = {}
    for f, paths in copies.items():
        stem = os.path.splitext(os.path.basename(f))[0]
        if len(paths) == 1:
            out[paths[0]] = stem
            continue
        unique = len({p[-1] for p in paths}) == len(paths)
        for p in paths:
            out[p] = f'{stem}-' + ('-'.join(map(safe, p)) if not unique else safe(p[-1]))
    return out


def render(sch, outdir, root_name=None):
    """Plot every sheet to <outdir>: the root as <root_name or root file>.svg and each
    sub-sheet as <sheet file>.svg, or <sheet file>-<sheet name>.svg for each copy of a sheet
    used more than once (sheet_svg_names()).  Returns the files written."""
    project = os.path.splitext(os.path.basename(sch))[0]
    norm = lambda x: re.sub(r'[^\w]', '_', x)
    names = {norm('-'.join(p)): stem for p, stem in sheet_svg_names(sheet_tree(sch)).items()}
    written = []
    os.makedirs(outdir, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        kicad_cli('sch', 'export', 'svg', '-o', tmp, sch)
        for f in sorted(os.listdir(tmp)):
            stem = os.path.splitext(f)[0]
            if stem == project:
                key = root_name or project
            else:                       # kicad-cli: <root>-<sheet names joined by ->
                key = names.get(norm(stem[len(project) + 1:]))
                if key is None:
                    raise RuntimeError(f'kicad-cli wrote {f}, which matches no sheet of {sch}')
            dst = os.path.join(outdir, f'{key}.svg')
            shutil.move(os.path.join(tmp, f), dst)
            written.append(dst)
    return written


BOM_COLUMNS = ('Ref', 'Value', 'Rating', 'Package', 'Footprint', 'LCSC', 'Note')
BOM_NOTE = ('Generated from the KiCad schematics by the render script; edit the schematics, '
            'not this file.')


def bom_cell(ref, c, col, lcsc_fields=('LCSC', 'LCSC_Reuse'), marks=True):
    """marks: Markdown in the cells of a part that is not fitted or has no footprint."""
    f = c['fields']
    if col == 'Ref':
        return ref
    if col == 'Value':
        return c['value'] + (' **DNP**' if c['dnp'] and marks else '')
    if col == 'Footprint':
        return c['footprint'] or ('*to draw*' if marks else '')
    if col == 'LCSC':
        return ' / '.join(x for x in (f.get(k, '') for k in lcsc_fields) if x)
    return f.get(col, '')


def bom_md(boards, path, title, columns=BOM_COLUMNS, note=BOM_NOTE):
    """boards: [(heading, comps)]; one table per board.  columns: Ref, Value, Footprint,
    LCSC (LCSC + LCSC_Reuse) or any field name."""
    out = [f'# {title}', '', note]
    for heading, comps in boards:
        out += ['', f'## {heading} ({len(comps)} parts)', '',
                '| ' + ' | '.join(columns) + ' |', '|' + '---|' * len(columns)]
        for ref in sorted(comps, key=natural):
            cells = [bom_cell(ref, comps[ref], col) for col in columns]
            out.append('| ' + ' | '.join(x.replace('|', '/') for x in cells) + ' |')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(out) + '\n')


def bom_csv(boards, path, columns=BOM_COLUMNS):
    """As bom_md(), in one CSV table: a DNP column says which parts are not fitted, and a Board
    column whose they are if there are several boards.  Parts that KiCad excludes from the BOM
    are left out."""
    columns, several = list(dict.fromkeys([*columns, 'DNP'])), len(boards) > 1
    with open(path, 'w', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh)
        w.writerow(['Board'] * several + columns)
        for heading, comps in boards:
            for ref in sorted((r for r, c in comps.items() if c.get('in_bom', True)), key=natural):
                cells = {col: bom_cell(ref, comps[ref], col, marks=False) for col in columns}
                cells['DNP'] = 'DNP' if comps[ref]['dnp'] else ''
                w.writerow([heading] * several + list(cells.values()))


def pin_names(sch, ref):
    """{pin number: pin name} of `ref`'s symbol, from the schematic's own library copy."""
    folder = os.path.dirname(os.path.abspath(sch))
    for f in sorted(os.listdir(folder)):
        if not f.endswith('.kicad_sch'):
            continue
        t = parse(open(os.path.join(folder, f), encoding='utf-8').read())
        for s in find_all(t, 'symbol'):
            props = {p[1]: p[2] for p in find_all(s, 'property')}
            if find(s, 'lib_id') and props.get('Reference') == ref:
                lib_id = find(s, 'lib_id')[1]
                sym = next(x for x in find_all(find(t, 'lib_symbols'), 'symbol') if x[1] == lib_id)
                out = {}

                def walk(node):
                    for x in node:
                        if isinstance(x, list) and x[0] == 'pin':
                            out[find(x, 'number')[1]] = find(x, 'name')[1]
                        elif isinstance(x, list) and x[0] == 'symbol':
                            walk(x)
                walk(sym)
                return out
    return {}


def pinmap(nets, ref, names=None):
    """[(pin, name, function, net)] of every pin of `ref`, in pin order; a chosen alternate
    function shows in `function`, unconnected pins say so."""
    names = names or {}
    rows = []
    for name, nodes in nets.items():
        for r, pin, fn in nodes:
            if r == ref:
                net = '(not connected)' if name.startswith('unconnected-') else name.split('/')[-1]
                if fn.endswith(f'_{pin}'):        # kicad-cli appends the number to the name
                    fn = fn[:-len(pin) - 1]
                pname = names.get(pin, fn)
                rows.append((pin, pname, '' if fn == pname else fn, net))
    rows.sort(key=lambda x: natural(x[0]))
    return rows


def pinmap_md(nets, ref, path, title, intro='', names=None,
              note='Generated from the KiCad schematic by the render script.'):
    """Every pin of `ref` as a Markdown table (see pinmap())."""
    out = [f'# {title}', '', note]
    if intro:
        out += ['', intro]
    out += ['', '| Pin | Name | Function | Net |', '|---|---|---|---|']
    out += [f'| {p} | {n} | {fn} | {net} |' for p, n, fn, net in pinmap(nets, ref, names)]
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(out) + '\n')


def symbols(sch):
    """Every placed symbol on the schematic, the project's other top-level sheets
    (top_sheets()) and their sub-sheets: [dict(ref, lib_id, value, sheet, fields, hidden)]
    (power symbols and flags included); hidden: the names of the fields not shown."""
    folder = os.path.dirname(os.path.abspath(sch))
    seen, todo, out = set(), [f for _, f in top_sheets(sch)][::-1], []
    while todo:
        f = todo.pop()
        if f in seen or not os.path.exists(os.path.join(folder, f)):
            continue
        seen.add(f)
        t = parse(open(os.path.join(folder, f), encoding='utf-8').read())
        for s in find_all(t, 'sheet'):
            props = {p[1]: p[2] for p in find_all(s, 'property')}
            if 'Sheetfile' in props:
                todo.append(sheet_file(f, props['Sheetfile']))
        for s in find_all(t, 'symbol'):
            if not find(s, 'lib_id'):
                continue
            props = {p[1]: p[2] for p in find_all(s, 'property')}
            hide = [p[1] for p in find_all(s, 'property') if is_hidden(p)]
            out.append(dict(ref=props.get('Reference', ''), lib_id=find(s, 'lib_id')[1],
                            value=props.get('Value', ''), sheet=f, fields=props,
                            hidden=hide))
    return out


def lib_symbols(sch_or_lib):
    """{name: node} of the symbols in a .kicad_sym library or a schematic's lib_symbols."""
    t = parse(open(sch_or_lib, encoding='utf-8').read())
    root = find(t, 'lib_symbols') if t[0] == 'kicad_sch' else t
    return {s[1]: s for s in find_all(root or [], 'symbol')}


# ------------------------------------------------------------------ netlist diff
def read_nets(path):
    """{net: {'REF.PIN'}} from `kh sch netlist` output (its text, or --json) or from
    a .kicad_sch (exported through kicad-cli)."""
    if path.endswith('.kicad_sch'):
        nets, _ = export(path)
        return {n: {f'{r}.{p}' for r, p, _ in nodes} for n, nodes in nets.items()}
    text = open(path, encoding='utf-8').read()
    if text.lstrip().startswith('{'):
        nets = json.loads(text).get('nets', {})
        return {n: {f'{x[0]}.{x[1]}' for x in nodes} for n, nodes in nets.items()}
    out = {}
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r'\d+ parts, \d+ nets', line.strip()):
            continue
        name, _, nodes = line.rpartition(': ')
        if not _:
            name, nodes = line.rstrip(':'), ''
        out[name] = set(nodes.split())
    return out


def netdiff(before, after):
    """What changed between two netlists ({net: {'REF.PIN'}}): named nets by name, nets
    KiCad named itself (Net-(...), unconnected-(...)) by their pins.
    dict(changed=[dict(net, added, removed)], renamed=[(old, new)], added=[dict(net, pins)],
    removed=[dict(net, pins)])."""
    auto = lambda n: bool(AUTO_NET.match(n))
    out = dict(changed=[], renamed=[], added=[], removed=[])
    for n in sorted(set(before) & set(after)):
        if auto(n):
            continue
        add, rem = after[n] - before[n], before[n] - after[n]
        if add or rem:
            out['changed'].append(dict(net=n, added=sorted(add, key=natural),
                                       removed=sorted(rem, key=natural)))
    gone = [n for n in before if auto(n) or n not in after]
    new = [n for n in after if auto(n) or n not in before]
    pins_new = {}
    for n in new:
        pins_new.setdefault(frozenset(after[n]), []).append(n)
    for n in sorted(gone, key=lambda n: (auto(n), n)):
        match = pins_new.get(frozenset(before[n]))
        if match:
            m = match.pop(0)
            new.remove(m)
            if not (auto(n) and auto(m)) and n != m:
                out['renamed'].append((n, m))
        else:
            out['removed'].append(dict(net=n, pins=sorted(before[n], key=natural)))
    out['added'] = [dict(net=n, pins=sorted(after[n], key=natural)) for n in sorted(new)]
    return out


def netdiff_text(d):
    if not any(d.values()):
        return 'netlists match'
    lines = [f"{len(d['changed'])} changed, {len(d['renamed'])} renamed, "
             f"{len(d['added'])} added, {len(d['removed'])} removed"]
    for c in d['changed']:
        lines.append(f"  ~ {c['net']}: " + ' '.join(['+' + p for p in c['added']] +
                                                     ['-' + p for p in c['removed']]))
    lines += [f'  > {a} -> {b}' for a, b in d['renamed']]
    lines += [f"  + {x['net']}: {' '.join(x['pins'])}" for x in d['added']]
    lines += [f"  - {x['net']}: {' '.join(x['pins'])}" for x in d['removed']]
    return '\n'.join(lines)


# ------------------------------------------------------------------ field fixes
def split_value(value):
    """(value, rating, package, part number) of a Value like '22u 3A SRP7028A' or
    '100n 50V X7R 0402'; '' for what the value doesn't hold.  rating is None when the rest
    is neither ratings, package codes nor a part number."""
    head, *rest = re.split(r'[\s,]+', value.strip()) or ['']
    rating = [t for t in rest if RATING.fullmatch(t)]
    package = [t for t in rest if PACKAGE.fullmatch(t)]
    mpn = [t for t in rest if t not in rating + package and PART_NUMBER.fullmatch(t)]
    if len(rating) + len(package) + len(mpn) != len(rest) or len(mpn) > 1:
        return value, None, None, None
    return (head if rest else value), ' '.join(rating), ' '.join(package), ''.join(mpn)


def field_fixes(sch, rating_field='Rating', rating_prefixes=('R', 'C', 'L'),
                package_field='Package', mpn_field='MPN', fix=False):
    """S3 fields of every part on the schematic and its sheets.  On R / C / L (the rating
    prefixes) a rating, package code or part number written into Value moves to its own
    field, and a hidden rating is shown.  On every part whose footprint is named after its
    package code (R_0603_1608Metric, LED_0603_..., L_0805_...), Package is filled.  A
    rating moved out of Value stays visible, under the value.  Returns [dict(ref, file,
    set={field: value}, show=[field], problem)]; with fix the changes are written (only
    the files that change)."""
    from .sheet import Schematic, prop
    s = Schematic.open(sch)
    out = []
    for file, sheet in s.files.items():
        for p in sheet.symbols():
            node, ref = p.node, p.ref
            if ref.startswith('#'):
                continue
            get = lambda k: (prop(node, k) or [0, 0, ''])[2].strip()
            want, show, problem = {}, [], ''
            if natural(ref)[0] in rating_prefixes:
                value, rating, package, mpn = split_value(get('Value'))
                if rating is None:
                    problem = (f'Value {get("Value")!r}: not a value with ratings, a package '
                               'code and a part number')
                else:
                    if value != get('Value'):
                        want['Value'] = value
                    for k, v in ((rating_field, rating), (package_field, package),
                                 (mpn_field, mpn)):
                        if v and get(k) and get(k) != v:
                            problem = f'Value says {v}, {k} says {get(k)}'
                        elif v and k:
                            want[k] = v
                q = prop(node, rating_field)
                if q is not None and get(rating_field) and is_hidden(q):
                    show.append(rating_field)
                if not problem and not get(rating_field) and rating_field not in want:
                    problem = f'no {rating_field}'
            m = re.search(r'_(\d{4})_\d{4}Metric', get('Footprint'))
            if package_field and m and not get(package_field) and package_field not in want:
                want[package_field] = m.group(1)
            if want or show or problem:
                out.append(dict(ref=ref, file=file, set=want, show=show, problem=problem))
            if fix:
                for k, v in want.items():
                    set_field(node, k, v, visible=k == rating_field)
                for k in show:
                    set_field(node, k, get(k), visible=True)
    if fix:
        s.save(junctions=False)
    return out


def set_field(node, name, value, visible=False):
    """Set a placed symbol's field.  A new field is a copy of Value's (hidden unless
    visible); a field made visible goes under the lowest visible Reference / Value."""
    from .sheet import prop
    q = prop(node, name)
    if q is None:
        v = prop(node, 'Value')
        q = copy.deepcopy(v)
        q[1] = name
        node.insert(node.index(v) + 1, q)
        hide(q, True)
    q[2] = value
    if visible and is_hidden(q):
        hide(q, False)
        shown = [find(prop(node, k), 'at') for k in ('Reference', 'Value')
                 if prop(node, k) is not None and not is_hidden(prop(node, k))]
        if shown:
            low = max(shown, key=lambda a: a[2])
            e, src = find(q, 'effects'), find(prop(node, 'Value'), 'effects')
            q[q.index(find(q, 'at'))] = S('at', low[1], round(low[2] + 2.54, 4), *low[3:])
            if src is not None and e is not None:
                q[q.index(e)] = copy.deepcopy(src)
                unhide(q)
    return q


def hide(p, on):
    """Show or hide a property node."""
    if on:
        set_hidden(p)
    else:
        unhide(p)


def note_fixes(sch, fix=False):
    """Dot bullets on the schematic and its sheets: [dict(file, before, after)] of the notes of
    more than one line that aren't dot bullet points; with fix they are rewritten
    (only the files that change)."""
    from .sheet import Schematic, bulleted
    s = Schematic.open(sch)
    out = []
    for file, sheet in s.files.items():
        for kind in ('text', 'text_box'):
            for n in find_all(sheet.tree, kind):
                new = bulleted(n[1])
                if new != n[1]:
                    out.append(dict(file=file, before=n[1], after=new))
                    if fix:
                        n[1] = new
    if fix:
        s.save(junctions=False)
    return out
