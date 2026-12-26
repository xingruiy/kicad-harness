"""Design checks and helpers for schematic."""
import os
import re

from ..footprint.checks import check_numbers
from ..footprint.read import (
    read_footprint,
)
from ..libraries import stock_dir
from ..schematic import (
    bom_rules,
    duplicate_refs,
    erc,
    hidden_ratings,
    lib_symbols,
    natural,
    root_uuid_problem,
)
from ..sexpr import find, find_all
from ..sheet import Schematic, instance_refs, prop, separation, yes
from ..symbol import is_mapped
from .common import (
    CONNECTOR,
    PASSIVE,
    POWER_PIN,
    Missing,
    Skip,
)


# ------------------------------------------------------------------ schematic
def stock_symbols(ctx):
    """S1: project symbols that duplicate a stock one."""
    out, seen = [], set()
    for s in ctx.symbols:
        lib, _, name = s['lib_id'].partition(':')
        if lib in ctx.stock_libs or s['lib_id'] in seen:
            continue
        seen.add(s['lib_id'])
        if name in ctx.stock_symbols:
            out.append(('warning', f'{s["ref"]} uses project symbol {s["lib_id"]}; stock '
                        f'{ctx.stock_symbols[name]}:{name} exists', s['sheet']))
    return out


def connector_symbols(ctx):
    """S1: connectors drawn with custom symbols: from a library of the project's own
    sym-lib-table, or one that is not stock.  Without the stock libraries only the first
    can be told, and the check says so."""
    try:
        stock = ctx.stock_libs
    except Skip:
        stock = None
    own = ctx.p.sym_libs
    out, unknown = [], []
    for s in ctx.symbols:
        lib = s['lib_id'].partition(':')[0]
        if not CONNECTOR.match(s['ref']) or stock is not None and lib in stock:
            continue
        if lib in own or stock is not None:
            out.append(('warning', f'{s["ref"]} uses custom symbol {s["lib_id"]}: use '
                        'Connector_Generic:Conn_01xNN / Conn_02xNN', s['sheet']))
        else:
            unknown.append(s['ref'])
    if unknown and not out:
        raise Missing(f'no stock symbols at {stock_dir("symbols")} to tell whether '
                   f'{", ".join(unknown)} use them (see `kh doctor`)')
    if unknown:
        out.append(('info', f'not checked, no stock symbols: {", ".join(unknown)}', ''))
    return out


# Without these a clean ERC report says too little (board.CORE_DRC for DRC).
CORE_ERC = {'pin_not_connected', 'pin_not_driven', 'power_pin_not_driven', 'pin_to_pin',
            'duplicate_reference', 'label_dangling'}


def erc_bom(ctx):
    """S3: ERC, ratings, package / footprint match, footprints assigned, numeric pads,
    a pad for every pin."""
    ctx.need_schematic()
    b = ctx.cfg.bom
    out = [('error', e, '') for e in bom_rules(ctx.comps, b.rating_field,
                                               tuple(b.rating_prefixes), b.package_field)]
    out += [('error', e, '') for e in hidden_ratings(ctx.symbols, b.rating_field,
                                                     tuple(b.rating_prefixes))]
    missing = sorted((r for r, c in ctx.comps.items() if not c['footprint']), key=natural)
    if missing:
        out.append(('error', f'no footprint: {", ".join(missing)}', ''))
    out += [('error', p, '') for p in [root_uuid_problem(ctx.p.schematic)] if p]
    out += [('error', e, '') for e in duplicate_refs(ctx.p.schematic)]
    try:
        net_names = {}
        sev = erc(ctx.p.schematic, net_names=net_names, report=ctx.erc)
    except (RuntimeError, OSError, ValueError) as e:
        raise Missing(f'KiCad ERC failed: {e}') from e
    out += [('error' if key in CORE_ERC else 'info', f'ERC disabled: {key}', key)
            for key in sev.get('ignored', [])]
    out += [('error', f'ERC {e}', '') for e in sev.get('error', [])]
    out += [('warning', f'excluded ERC finding: {e}', '') for e in sev.get('excluded', [])]
    rails = power_nets(ctx.symbols)
    for e in sev.get('warning', []):
        shorted = rails_shorted(e, rails, net_names.get(e))
        out.append(('error', f'rails {" and ".join(shorted)} are one net: ERC {e}', '')
                   if shorted else ('warning', f'ERC {e}', ''))
    for name, fp in ctx.project_footprints.items():
        out += [('error', e, '') for e in check_numbers(name, fp.pads)]
    pads = {}

    def pads_of(fpid):
        if fpid not in pads:
            path = ctx.footprint_file(fpid) if ':' in fpid else ''
            pads[fpid] = ({p.num for p in read_footprint(path).pads if p.num}
                          if os.path.exists(path) else None)
        return pads[fpid]

    for ref, fpid, missing in pins_without_pads(ctx.nets, ctx.comps, pads_of,
                                                drawn_pins(ctx.p.schematic)):
        out.append(('error', f'{ref}: pin{"s" if len(missing) > 1 else ""} '
                    f'{", ".join(missing)} of the symbol has no pad on {fpid}: its net '
                    'never reaches the board (number the pad as the pin)', ''))
    for fpid, numbers in pads.items():
        if numbers is None:
            out.append(('error', f'cannot verify pin numbers: footprint {fpid} unavailable. '
                        'Check the library table and footprint ID', fpid))
    return out


def drawn_pins(sch):
    """{ref: {pin number}} of the symbols as the schematic draws them.  KiCad 11 maps pins to
    pads, and its netlist can leave out a pin that reaches none: the netlist alone doesn't
    show that fault.  Two kinds are left to the netlist, which has their pads: symbols with a
    pin map, whose pin and pad numbers may differ, and stacked pins ('[1,2]')."""
    out = {}
    for sheet in Schematic.open(sch).files.values():
        paths = set(sheet.copies.values())
        for p in sheet.symbols():
            numbers = {n for n in p.pins if not n.startswith('[')}
            if not numbers or is_mapped(p.node) or is_mapped(sheet.lib_of(p.node)):
                continue
            here = {ref for path, ref in instance_refs(p.node).items() if path in paths}
            for ref in here or {p.ref}:
                out.setdefault(ref, set()).update(numbers)
    return out


def pins_without_pads(nets, comps, pads_of, drawn=None):
    """[(ref, footprint, [pin numbers])]: symbol pins with no pad of that number on the
    part's footprint, so their nets never reach the board.  `nets` as export() gives them
    (unconnected pins are nets of their own), `drawn` the pins as drawn_pins() does;
    pads_of(footprint id) -> the footprint's pad numbers, or None when it can't be read (that
    part is skipped).  Pads with no pin (MP, NC) are not a fault."""
    pins = {ref: set(numbers) for ref, numbers in (drawn or {}).items()}
    for members in nets.values():
        for ref, pin, _ in members:
            pins.setdefault(ref, set()).add(pin)
    out = []
    for ref in sorted(pins, key=natural):
        fpid = (comps.get(ref) or {}).get('footprint')
        pads = pads_of(fpid) if fpid else None
        if pads is not None and pins[ref] - pads:
            out.append((ref, fpid, sorted(pins[ref] - pads, key=natural)))
    return out


BOTH_NAMES = re.compile(r'multiple_net_names: Both (.+?) and (.+?) are attached')
RAIL_NAME = re.compile(r'^([+-]?\d+(\.\d+)?V\d*|[+-]?\d+V\d+|[ADPS]?GND\w*|V(CC|DD|EE|SS)\w*)$',
                       re.I)


def power_nets(symbols):
    """The nets the power symbols name (their Value), power flags left out."""
    return {s['value'] for s in symbols
            if s['ref'].startswith('#') and s['value'] and s['value'] != 'PWR_FLAG'}


def rails_shorted(erc_text, rails, names=None):
    """The two rail names of an ERC multiple_net_names finding when both are rails (a
    power symbol's net, or a name like +5V, 3V3, GND, VCC_IO): a +5V label on a GND wire.
    ERC calls it a warning, but it is a short."""
    if names is None:
        m = BOTH_NAMES.search(erc_text)
        if not m:
            return None
        names = m.groups()
    names = [n.rsplit('/', 1)[-1] for n in names]
    rail = lambda n: n in rails or RAIL_NAME.match(n)
    return names if names[0] != names[1] and all(map(rail, names)) else None


def named_nets(ctx):
    """S3: auto-named nets on switching / power output pins."""
    out = []
    for name, nodes in ctx.nets.items():
        if not name.startswith('Net-(') or len(nodes) < 2:
            continue
        pins = [f'{r}.{fn or p}' for r, p, fn in nodes
                if POWER_PIN.match((fn or '').split('/')[0].rsplit('_', 1)[0] or '-')]
        if pins:
            out.append(('warning', f'unnamed net {name} on {", ".join(pins)}: name it so it '
                        'can get a net class', ''))
    return out


UNTYPED = ('passive', 'unspecified', 'free', 'no_connect')      # pin types ERC says nothing of
MANY_PINS = 8              # from here a chip has supplies, inputs or outputs to tell apart
CHIP = re.compile(r'^(U|IC)\d')


def typed_pins(ctx):
    """S3: an IC from a symbol that is not KiCad's own, with no pin that ERC can judge.  With
    every pin passive, two outputs on one net or a supply that nothing feeds go unseen, and
    so do the rules that look for supply pins."""
    try:
        stock = ctx.stock_libs
    except Skip:
        stock = {}
    kinds = {}                                       # lib_id: the types of its pins
    for sheet in {s['sheet'] for s in ctx.symbols}:
        path = os.path.join(os.path.dirname(ctx.p.schematic), sheet)
        for name, node in lib_symbols(path).items():
            kinds[name] = [str(pin[1]) for unit in [node, *find_all(node, 'symbol')]
                           for pin in find_all(unit, 'pin')]
    found = {}
    for s in ctx.symbols:
        pins = kinds.get(s['lib_id'], [])
        if (CHIP.match(s['ref']) and s['lib_id'].partition(':')[0] not in stock
                and len(pins) > 3 and set(pins) <= set(UNTYPED)):
            found.setdefault('error' if len(pins) >= MANY_PINS else 'warning', set()).add(s['ref'])
    out = []
    for severity, refs in sorted(found.items()):
        names = sorted(refs, key=natural)
        out.append((severity, f'{", ".join(names)}: every pin is passive or has no type, so ERC '
                    'can find nothing wrong on them: give the pins of the symbol the types of the '
                    'datasheet (power_in, power_out, input, output, bidirectional)',
                    ' '.join(names)))
    return out


# a connector's Value left as its symbol's name says what it is, not what it connects to
GENERIC_CONNECTOR = re.compile(r'^(Conn|Screw_Terminal)_\d')


def connector_values(ctx):
    """S1: connectors whose Value is still their symbol's name (Conn_01x05, Conn_Coaxial)."""
    conns = [s for s in ctx.symbols if CONNECTOR.match(s['ref'])]
    if not conns:
        raise Skip('no connector')
    names = sorted({s['ref'] for s in conns if GENERIC_CONNECTOR.match(str(s['value'])) or
                    str(s['value']) == s['lib_id'].partition(':')[2]}, key=natural)
    if not names:
        return []
    many = len(names) > 1
    return [('info', f'connector{"s" * many} {_shown(names)} {"keep" if many else "keeps"} '
             'the symbol\'s name as Value: name what it connects to (motor phases, sensor '
             'cable, host link) and put the part number in MPN', '')]


# shapes a sheet pin drives its net with (passive: unknown, so it may)
DRIVES = {'output', 'bidirectional', 'tri_state', 'passive'}


def _directions(s, f, sheet):
    """S2: a sheet pin shows the direction its hierarchical label does, and each net of
    sheet pins in the parent has one block making the signal."""
    out, passive = [], {}
    for block, file, name, shape, _ in sheet.block_pins():
        child = s.files.get(file)
        label = child.label_shapes().get(name) if child is not None else None
        if label and label != shape:
            out.append(('warning', f'sheet pin {name} on block {block} is {shape}, its label '
                        f'in {file} {label}: give both the direction the signal takes, seen '
                        f'from {file}', f))
        elif shape == 'passive':
            passive.setdefault(block, []).append(name)
    for block, names in passive.items():
        out.append(('info', f'block {block}: sheet pin{"s" * (len(names) > 1)} '
                    f'{_shown(names)} show no direction (passive): mark each as its sheet '
                    'sees it, output where the signal or rail is made, input where it is '
                    'used, bidirectional for a line driven from both ends, and its label the '
                    "same (Sheet.relabel(name, 'hierarchical', shape=...))", f))
    for pins, other in sheet.pin_nets():
        if len(pins) < 2 or other:            # a rail ending in a power symbol, a part ...
            continue
        shapes = [p[3] for p in pins]
        names = _shown(f'{p[0]}.{p[2]}' for p in pins)
        if shapes.count('output') > 1:
            out.append(('warning', f'{shapes.count("output")} outputs drive one net ({names}): '
                        'one block makes a signal, the others use it (input)', f))
        elif not DRIVES & set(shapes):
            out.append(('warning', f'nothing drives the net of {names}: every sheet pin on '
                        'it is an input; the block that makes the signal has it as an output',
                        f))
    return out


def sheet_links(ctx):
    """S2: sub-sheets linked in the parent sheet by sheet pins and hierarchical labels;
    global labels only for a net that reaches three or more sheets (a copy of a reused
    sheet counts as one), never just to join two; no sheet block without sheet pins
    where its parent holds anything else (it would stand unconnected there, even when its
    rails reach the other blocks through power symbols); no section holding a lone part,
    or passives only (support parts drawn apart from the IC they serve).  KiCad's ERC (S3)
    reports a sheet pin left unwired and one without its hierarchical label.  Sheet pins
    show the direction of their labels, and a net of sheet pins has one output."""
    if not os.path.exists(ctx.p.schematic):
        raise Missing('no schematic yet', 'schematic')
    s = Schematic.open(ctx.p.schematic)
    out = []
    seen = {}
    for f, sheet in s.files.items():
        for n in find_all(sheet.tree, 'global_label'):
            seen.setdefault(n[1], set()).add(f)
        parts = [p for p in sheet.symbols() if p.ref and not p.ref.startswith('#')]
        blocks = find_all(sheet.tree, 'sheet')
        if len(blocks) > 1 or (blocks and parts):
            for b in blocks:
                if not find_all(b, 'pin'):
                    name = (prop(b, 'Sheetname') or [0, 0, '?'])[2]
                    out.append(('warning', f'sheet {name} has no sheet pins, so it stands '
                                'unconnected here: bring out what links it to the other '
                                'blocks, rails too (a hierarchical label on each rail it '
                                'makes or uses, its pin wired to the blocks the rail comes '
                                'from or feeds)', f))
        out += _directions(s, f, sheet)
        for c in sheet.sections():
            inside = sorted({p.ref for p in parts if c.contains(find(p.node, 'at')[1:3])},
                            key=natural)
            if len(inside) == 1 and not CONNECTOR.match(inside[0]):   # one serving many
                out.append(('info', f'section "{c.title}" holds only {inside[0]}: draw it in '
                            'the section of the IC it serves (Sheet.merge_sections)', f))
            elif inside and all(PASSIVE.fullmatch(r) for r in inside):
                out.append(('info', f'section "{c.title}" holds only passives '
                            f'({_shown(inside)}): draw support parts (decoupling, pull-ups, '
                            'dividers) next to the pins they serve, in the section of that IC '
                            '(Sheet.decoupling draws a bank); keep the section only for a '
                            'circuit of its own, such as a filter', f))
    uses = lambda files: sum(max(1, len(s.files[x].copies)) for x in files)
    for f in s.files:
        mine = {n for n, fs in seen.items() if f == min(fs)}       # each name reported once
        lone = sorted((n for n in mine if seen[n] == {f}), key=natural)
        if lone and len(s.files) == 1:
            out.append(('warning', f'global label{"s" * (len(lone) > 1)} {_shown(lone)} on '
                        'a one-sheet schematic: use local labels (Sheet.relabel(name, '
                        "'label'))", f))
        elif lone and uses([f]) == 1:
            out.append(('info', f'global label{"s" * (len(lone) > 1)} {_shown(lone)} '
                        'found on this sheet only: check the spelling (a misspelt name splits '
                        "the net), or make it a local label", f))
        pairs = sorted((n for n in mine if len(seen[n]) > 1 and uses(seen[n]) < 3),
                       key=natural)
        for n in pairs:
            out.append(('warning', f'global label {n} only joins {" and ".join(sorted(seen[n]))}'
                        ': link them through the hierarchy instead, a hierarchical label in '
                        "the sub-sheet (Sheet.relabel(name, 'hierarchical')) and its sheet "
                        'pin wired in the parent', f))
    return out


def _shown(names, n=8):
    names = sorted(names, key=natural)
    return ', '.join(names[:n]) + (f' and {len(names) - n} more' if len(names) > n else '')


def drawing(ctx):
    """S2: straight wires on the grid, nothing drawn on top of anything else."""
    if not os.path.exists(ctx.p.schematic):
        raise Missing('no schematic yet', 'schematic')
    s = Schematic.open(ctx.p.schematic)
    return [(sev, msg, f) for f, sheet in s.files.items()
            for sev, msg in sheet.drawing_problems()]


SMALL_PAPER = ('A5', 'A4', 'A3', 'USLetter', 'USLegal', 'USLedger', 'A', 'B')
SECTION_TITLE_LONG = 40                   # characters: a name, not a description
# ASCII stand-ins for the signs a note writes (S5): (pattern, the sign to write instead)
ASCII_SIGNS = [(re.compile(r'<='), '≤'), (re.compile(r'>='), '≥'), (re.compile(r'->'), '→'),
               (re.compile(r'\+/-'), '±'), (re.compile(r'(?<![\w~])~\s?\d+(?:\.\d+)?'), '≈'),
               (re.compile(r'(?<![\w.])\d+(?:\.\d+)?\s?u[FHAVW]\b'), 'µ'),
               (re.compile(r'(?<![\w.])\d+(?:\.\d+)?\s?ohms?\b', re.I), 'Ω'),
               (re.compile(r'(?<![\w.])\d+(?:\.\d+)?\s+x\s+\d+(?:\.\d+)?\b'), '×')]
ASCII_VALUE = re.compile(r'^\d+(?:\.\d+)?u[FH]$')


def _text_size(node):
    size = find(find(find(node, 'effects') or [], 'font') or [], 'size')
    return float(size[1]) if size else 1.27


def _alternates(sheet, placed):
    """{pin number: [alternate names]} of a placed symbol's library pins."""
    lib = sheet.lib(placed.lib_id)
    out = {}
    for u in [lib] + find_all(lib, 'symbol'):
        for p in find_all(u, 'pin'):
            alts = [str(a[1]) for a in find_all(p, 'alternate')]
            if alts and find(p, 'number'):
                out[str(find(p, 'number')[1])] = alts
    return out


def _style_alternates(ctx, alt_pins):
    """Pins whose net is named for one of their alternate functions, not selected."""
    missed = {}
    for net, nodes in ctx.nets.items():
        base = net.rsplit('/', 1)[-1]
        for ref, pin, _ in nodes:
            f, pins = alt_pins.get(ref, (None, {}))
            alts, shown = pins.get(str(pin), ((), None))
            named = [a for a in alts if a == base or a.endswith(('_' + base, '-' + base))]
            if named and shown not in named:
                missed.setdefault((f, ref), []).append(f'{pin} ({named[0]})')
    return [('info', f'{ref} pins named for a function they do not show: {_shown(pins)}; '
             'select it (place(..., alternates={pin: function}), or Alternate pin function '
             'in KiCad)', f) for (f, ref), pins in sorted(missed.items())]


def sheet_style(ctx):
    """S5: page sizes, sub-sheet titles, section titles, sections holding no part, notes
    on the root, ASCII signs in notes and values, pins that don't show the function their
    net is named for."""
    if not os.path.exists(ctx.p.schematic):
        raise Missing('no schematic yet', 'schematic')
    s = Schematic.open(ctx.p.schematic)
    out = []
    root_title = str((find(find(s.root.tree, 'title_block') or [], 'title') or [0, ''])[1])
    alt_pins = {}                                   # ref: (file, {number: (alts, shown)})
    for f, sheet in s.files.items():
        paper = str((find(sheet.tree, 'paper') or [0, 'A4'])[1])
        if paper not in SMALL_PAPER:
            out.append(('warning', f'paper {paper}: split the sheet by function, so each '
                        'part fits A4 (A3 when it cannot)', f))
        if sheet is not s.root and root_title:
            tb = find(sheet.tree, 'title_block') or []
            title = str((find(tb, 'title') or [0, ''])[1])
            if not title.startswith(root_title):
                out.append(('info', f'title block "{title}": write "{root_title}: <sheet '
                            'name>" (Sheet.set_page(title=...))', f))
            if not find(tb, 'date'):
                out.append(('info', 'title block has no date (Sheet.set_page(date=...))', f))
        parts = [p for p in sheet.symbols() if p.ref]
        sections = sheet.sections()
        small = [f'"{c.title}"' for c in sections if _text_size(c.text) < 2.54 - 1e-6]
        if small:
            out.append(('info', f'section title{"s" * (len(small) > 1)} smaller than 2.54 mm: '
                        f'{_shown(small, 4)} (Sheet.section draws them so)', f))
        for c in sections:
            if len(c.title) > SECTION_TITLE_LONG:
                out.append(('info', f'section title "{c.title}" is a description: name the '
                            'function, and put part numbers and citations in a note', f))
            inside = [p.ref for p in parts if c.contains(find(p.node, 'at')[1:3])]
            if inside and all(r.startswith('#') for r in inside):
                out.append(('warning', f'section "{c.title}" holds no part, only power '
                            'symbols or flags: put PWR_FLAGs and rail labels on their rail '
                            'in the circuit', f))
        notes = [t for t in find_all(sheet.tree, 'text')
                 if 'bold' not in str(find(t, 'effects'))]
        if sheet is s.root and find_all(sheet.tree, 'sheet') and notes:
            out.append(('info', f'notes on the root ({len(notes)}): '
                        'it holds the block diagram only; move them to the sheet they '
                        'concern, or to the README', f))
        signs = {}
        for t in notes:
            for pat, sign in ASCII_SIGNS:
                m = pat.search(str(t[1]))
                if m:
                    signs.setdefault(sign, m.group(0))
        if signs:
            out.append(('info', 'notes write ' + ', '.join(
                f'"{a}" for {b}' for b, a in sorted(signs.items())), f))
        values = sorted({p.ref for p in parts if not p.ref.startswith('#') and
                         ASCII_VALUE.match(str((prop(p.node, 'Value') or [0, 0, ''])[2]))},
                        key=natural)
        if values:
            out.append(('info', f'values with u for µ: {_shown(values)} (write 4.7µF)', f))
        for p in parts:
            if p.ref.startswith('#') or p.ref in alt_pins:
                continue
            alts = _alternates(sheet, p)
            if alts:
                shown = {str(q[1]): str(find(q, 'alternate')[1])
                         for q in find_all(p.node, 'pin') if find(q, 'alternate')}
                alt_pins[p.ref] = (f, {n: (a, shown.get(n)) for n, a in alts.items()})
    if alt_pins:
        out += _style_alternates(ctx, alt_pins)
    return out


NOTE_REACH = 12.7       # mm from a part's body to the note about it


def dnp_notes(ctx):
    """S6: every part marked DNP has a note beside it (when to fit it)."""
    if not os.path.exists(ctx.p.schematic):
        raise Missing('no schematic yet', 'schematic')
    s = Schematic.open(ctx.p.schematic)
    out, any_dnp = [], False
    for f, sheet in s.files.items():
        notes = [box for _, box in sheet.notes()]
        alone = set()
        for p in sheet.symbols():
            if not p.ref or p.ref.startswith('#') or not yes((find(p.node, 'dnp') or
                                                              [0, False])[1]):
                continue
            any_dnp = True
            if not any(separation(p.box, b) <= NOTE_REACH for b in notes):
                alone.add(p.ref)
        if alone:
            out.append(('info', f'DNP part{"s" * (len(alone) > 1)} {_shown(alone)} with no '
                        f'note within {NOTE_REACH:g} mm: say beside it when to fit it', f))
    if not any_dnp:
        raise Skip('no part marked DNP')
    return out
