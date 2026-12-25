"""Design checks and helpers for process."""
import csv
import glob
import os
import re

from .. import pdf as pdftool
from ..schematic import (
    MPN_FIELDS,
    PART_NUMBER,
    natural,
)
from .common import (
    NO_DATASHEET,
    NOTHING_TO_CITE,
    Missing,
    Skip,
)


# ------------------------------------------------------------------ process
def datasheet_dirs(ctx):
    dirs, d = [], ctx.p.root
    for _ in range(4):                       # the project's, and shared ones above it
        cand = os.path.join(d, ctx.cfg.datasheets if d == ctx.p.root else 'datasheets')
        if os.path.isdir(cand):
            dirs.append(cand)
        d = os.path.dirname(d)
    return dirs


squash = lambda x: re.sub(r'[^a-z0-9]', '', str(x).lower())


def part_numbers(ref, c):
    """The part numbers of a part: its MPN field, and its Value when that is one (always
    for an IC or transistor)."""
    out = [c['fields'][f] for f in MPN_FIELDS if c['fields'].get(f)]
    v = c['value'].strip()
    if natural(ref)[0] in ('U', 'IC', 'Q') or PART_NUMBER.fullmatch(v.upper()):
        out.append(v)
    return [k for k in dict.fromkeys(squash(x) for x in out) if len(k) >= 5]


def datasheet_pdfs(ctx):
    """{path: squashed file name} of the PDFs in the datasheet folders."""
    return {os.path.join(d, f): squash(f[:-4]) for d in datasheet_dirs(ctx)
            for f in sorted(os.listdir(d)) if f.lower().endswith('.pdf')}


def cover(key, name):
    """How much of a part number a datasheet file name holds: the length of its longest
    prefix in the name, counted from 5 characters (TPS54331DR in TPS54331_Buck_TI-SLVS839.pdf:
    8); 0 when none is."""
    return next((n for n in range(len(key), 4, -1) if key[:n] in name), 0)


def covers(key, name):
    """Whether a datasheet file name covers a part number (see cover())."""
    return cover(key, name) > 0


def datasheets(ctx):
    """P1: datasheet field on every part that has one; a local PDF for each part number in
    the BOM; no PDF in the project's datasheets/ that no part uses; and text in each PDF
    (a scan can't be searched or cited; checked when a PDF text tool is there).  Parts left out of
    the BOM, and a Datasheet of N/A or none (wire pads, ...), are skipped."""
    out = []
    dirs = datasheet_dirs(ctx)
    pdfs = datasheet_pdfs(ctx)
    missing = {}                                 # part number: [refs]
    for ref, c in sorted(ctx.comps.items(), key=lambda kv: natural(kv[0])):
        if natural(ref)[0] in NO_DATASHEET or not c.get('in_bom', True) or \
                c['datasheet'].strip().lower() in NOTHING_TO_CITE:
            continue
        if ctx.cfg.bom.require_datasheet and not c['datasheet']:
            out.append(('warning', f'{ref} {c["value"]}: no Datasheet field', ''))
        for key in part_numbers(ref, c):
            if not any(covers(key, name) for name in pdfs.values()):
                missing.setdefault(next(x for x in (*(c['fields'].get(f) for f in MPN_FIELDS),
                                                    c['value']) if x and squash(x) == key),
                                   []).append(ref)
    where = ', '.join(ctx.rel(d) for d in dirs) or 'datasheets/'
    for pn, refs in missing.items():
        out.append(('warning', f'{", ".join(refs)} {pn}: no datasheet PDF found in {where}',
                    ''))
    own = os.path.join(ctx.p.root, ctx.cfg.datasheets)
    keys = [k for ref, c in ctx.comps.items() for k in part_numbers(ref, c)]
    cited = ' '.join(c['datasheet'].lower() for c in ctx.comps.values())
    for path, name in pdfs.items():
        if os.path.dirname(path) == own and not any(covers(k, name) for k in keys) and \
                os.path.basename(path).lower() not in cited:
            out.append(('warning', f'{ctx.rel(path)}: no part in the schematic uses it (a '
                        'wrong part number, or a part taken out?)', ''))
    if pdftool.text_tool():            # the project's PDFs, and the shared ones a part uses
        for path, name in pdfs.items():
            if os.path.dirname(path) == own or any(covers(k, name) for k in keys):
                problem = pdf_text_problem(path)
                if problem:
                    out.append(('warning', f'{ctx.rel(path)}: {problem}', ''))
    return out


def pdf_text_problem(path, pages=3):
    """Why nothing can be searched or cited from a PDF (a scan with no text, a file that
    doesn't open as a PDF), or None."""
    try:
        if not pdftool.has_text(path, pages):
            return ('no text in it (a scanned PDF?): nothing in it can be searched or cited; '
                    'get the manufacturer\'s text PDF, or OCR it (ocrmypdf)')
    except pdftool.Unreadable:
        return 'can\'t be read (a broken or encrypted PDF?); download it again'
    return None


DESC_VALUE = re.compile(r'(?<![\w.])(\d+(?:[.,]\d+)?)\s?([pnu\u00b5\u03bcmkMG]?)'
                        r'(Ohm|ohm|\u03a9|\u2126|Hz|dB|V|A|W|F|H|\u00b0?C)(?![A-Za-z])')
UNIT_ALIASES = {'ohm': ('Ohm', 'ohm', '\u03a9', '\u2126', 'W'),   # W: Symbol-font Ω
                'c': ('C', '\u00b0C')}
PREFIX_ALIASES = {'u': ('u', '\u00b5', '\u03bc'), '\u00b5': ('u', '\u00b5', '\u03bc'),
                  '\u03bc': ('u', '\u00b5', '\u03bc')}
NUMBER = re.compile(r'(?<![\d.,])\d+(?:[.,]\d+)?(?![\d.,]*\d)')


def pdf_lines(ctx, path):
    """The lines of a PDF's text, laid out as on the page (cached per check run)."""
    cache = ctx.__dict__.setdefault('_pdf_lines', {})
    if path not in cache:
        try:
            cache[path] = pdftool.text(path, layout=True).splitlines()
        except pdftool.Unreadable:
            cache[path] = []
    return cache[path]


UNIT_ROWS = 6       # text rows (blank ones not counted) searched for a merged UNIT cell


def in_datasheet(lines, number, prefix, unit):
    """Whether a datasheet's text gives number with unit: together ("31 nC"), on one
    table row (Qg ... 31 ... nC), or in a table whose rows share one merged UNIT cell: the
    unit alone right of the number on a nearby row (100 ... / 93  A / 15), searching up and
    down until a row holds something else right of the number (another unit's cell)."""
    value = float(number.replace(',', '.'))
    units = UNIT_ALIASES.get(unit.lstrip('\u00b0').lower(), (unit,))
    prefixes = PREFIX_ALIASES.get(prefix, (prefix,))
    unit_re = re.compile(r'(?<![A-Za-z])(?:%s)(?:%s)(?![A-Za-z])' % (
        '|'.join(map(re.escape, prefixes)), '|'.join(map(re.escape, units))))
    for i, line in enumerate(lines):
        hits = [m for m in NUMBER.finditer(line) if float(m.group().replace(',', '.')) == value]
        if not hits:
            continue
        if unit_re.search(line):
            return True
        end = hits[-1].end()
        above = [r for r in lines[max(0, i - 3 * UNIT_ROWS):i] if r.strip()][::-1]
        below = [r for r in lines[i + 1:i + 1 + 3 * UNIT_ROWS] if r.strip()]
        for rows in (above[:UNIT_ROWS], below[:UNIT_ROWS]):
            for row in rows:
                tail = row[end:].strip()
                if unit_re.fullmatch(tail):
                    return True
                if tail and not NUMBER.fullmatch(tail):
                    break                 # another cell in the unit column: not this one
    return False


def description_values(ctx):
    """P1: each value with a unit in a project symbol's Description (31nC, 80V, 5.7mOhm)
    is in the part's datasheet PDF.  Parts without a local PDF are P1's to report.  Stock
    symbols are left alone: their Description is KiCad's, often of the generic part, and
    not the project's to fix."""
    if not pdftool.text_tool():
        raise Missing(f'no PDF text tool: {pdftool.TEXT_HINT}')
    pdfs = datasheet_pdfs(ctx)
    own = ctx.p.sym_libs                           # the project's libraries, by nickname
    groups = {}                                   # (description, pdf): [refs, value, sheet]
    for sym in ctx.symbols:
        ref, desc = sym['ref'], sym['fields'].get('Description', '')
        if ref.startswith('#') or not DESC_VALUE.search(desc):
            continue
        if sym['lib_id'].partition(':')[0] not in own:
            continue
        keys = part_numbers(ref, sym)              # the best match: STM32H743VIH6 is in
        n, pdf = max(((cover(k, name), path) for k in keys   # stm32h743vi.pdf, not in
                      for path, name in pdfs.items()), default=(0, None))  # stm32f051k8.pdf
        pdf = pdf if n else None
        if pdf:
            g = groups.setdefault((desc, pdf), [[], sym['value'], sym['sheet']])
            if ref not in g[0]:
                g[0].append(ref)
    out = []
    for (desc, pdf), (refs, value, sheet) in groups.items():
        lines = pdf_lines(ctx, pdf)
        who = f'{", ".join(sorted(refs, key=natural))} {value}'
        if not lines:
            continue                              # it can't be read: P1 reports it
        if not any(x.strip() for x in lines):     # a scan, or text drawn as outlines
            values = ', '.join(m.group(0) for m in DESC_VALUE.finditer(desc))
            out.append(('warning', f'{who}: Description gives {values}; {ctx.rel(pdf)} has no '
                        'text to search: check them on its pages by eye, or get '
                        'a text PDF', sheet))
            continue
        for m in DESC_VALUE.finditer(desc):
            if not in_datasheet(lines, *m.groups()):
                out.append(('warning', f'{who}: '
                            f'Description gives {m.group(0)}, not found in {ctx.rel(pdf)}: '
                            'check it against the datasheet and take values from there',
                            sheet))
    return out


def stale_outputs(ctx):
    """P3: rendered sheets older than the schematic."""
    schs = glob.glob(os.path.join(ctx.p.kicad_dir, '*.kicad_sch'))
    if not schs:
        raise Missing('no schematic yet', 'schematic')
    svgs = glob.glob(os.path.join(ctx.p.docs, '**', '*.svg'), recursive=True)
    if not svgs:
        raise Skip('no rendered sheets in docs/ to compare with the schematic')
    if max(map(os.path.getmtime, schs)) > min(map(os.path.getmtime, svgs)) + 1:
        return [('warning', 'rendered sheets are older than the schematic: run '
                 '`kh sch render` (and `sch bom`)', ctx.rel(ctx.p.docs))]
    return []


def read_inventory(path):
    """Every cell of a .csv (or .xls/.xlsx when pandas is installed), upper-cased."""
    if path.lower().endswith('.csv'):
        with open(path, newline='', encoding='utf-8', errors='replace') as f:
            return {c.strip().upper() for row in csv.reader(f) for c in row if c.strip()}
    try:
        import pandas
    except ImportError as e:
        raise Missing(f'reading {os.path.basename(path)} needs pandas (pip install pandas '
                   'xlrd openpyxl), or export it to .csv') from e
    cells = set()
    for df in pandas.read_excel(path, sheet_name=None, header=None).values():
        cells |= {str(v).strip().upper() for v in df.values.ravel() if str(v).strip()
                  and str(v) != 'nan'}
    return cells


def inventory(ctx):
    """P1: parts that match a stocked part carry its number."""
    inv = ctx.cfg.bom.inventory
    if not inv:
        raise Skip('no bom.inventory in kicad-harness.toml')
    path = ctx.p.path(inv)
    if not os.path.exists(path):
        return [('warning', f'inventory {inv} not found', '')]
    cells = read_inventory(path)
    fld = ctx.cfg.bom.inventory_field
    out = []
    for ref, c in sorted(ctx.comps.items(), key=lambda kv: natural(kv[0])):
        if c['fields'].get(fld):
            if c['fields'][fld].upper() not in cells:
                out.append(('info', f'{ref}: {fld} {c["fields"][fld]} is not in the inventory',
                            ''))
            continue
        names = {c['value'].upper()} | {v.upper() for k, v in c['fields'].items()
                                         if k.lower() in ('mpn', 'part', 'partnumber', 'mfr_pn')}
        if names & cells and len(c['value']) >= 5:
            out.append(('warning', f'{ref} {c["value"]} is stocked but has no {fld} field', ''))
    return out
