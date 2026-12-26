"""Write project symbols: a box with pins on its four sides, for a part with no stock
symbol (rule S1), drawn with the pin sides and order of its datasheet application figure
(rule S2).

    from kicad_harness.symbol import Pin, ic, save
    sym = ic('LM5145', value='LM5145RGYR', footprint='my_board:TI_RGY0020B_...',
             datasheet='https://www.ti.com/lit/ds/symlink/lm5145.pdf',
             description='75 V synchronous buck controller, VQFN-20 (RGY)',
             top=[None, Pin('1', 'EN/UVLO', 'input'), Pin('20', 'VIN', 'power_in')],
             left=[Pin('2', 'RT'), Pin('3', 'SS/TRK'), None, Pin('5', 'FB', 'input')],
             right=[...], bottom=[...])
    save('library/my_board.kicad_sym', sym)      # replaces a symbol of the same name

Each side lists its pins in reading order (left and right top to bottom, top and bottom
left to right); None leaves a gap: a pin at the end of the top or bottom side has
its name run into the first side pin's name, which ic() refuses, so start such a side with
None.  Pins sit 2.54 mm apart and on the 2.54 mm grid, so
wires drawn by kicad_harness.sheet meet them; they are 2.54 mm long, or 5.08 mm where a
number has three or more characters.  Pin numbers are numbers: an exposed pad takes
the next number (rule S3).  A BGA's pins take its ball names (A1, AA12).  Pins of one
name (three VM pins, two OUT pins) go on one place: `Pin('9', 'VM', 'power_in',
stack=('10', '11'))` draws pin 9 and stacks 10 and 11 on it, hidden and passive (KLC
S4.3: a hidden power pin would join a global net of its name).

A part with more pins than one box holds (an FPGA, a large MCU) is drawn in units, one per
bank or function, each a box of its own:

    sym = ic('XC7S50-CSGA324', footprint='Package_BGA:Xilinx_CSGA324', units=[
        Unit('Bank 14', left=[Pin('P18', 'IO_L1P_T0_D00_MOSI_14', 'bidirectional'), ...]),
        Unit('Power', left=[Pin('G7', 'VCCINT', 'power_in'), ...], right=[...])])
    sheet.place('my_board:XC7S50-CSGA324', at, ref='U1', unit=2)
"""
import math
import os
import re
from dataclasses import dataclass

from .sexpr import SYMBOL_FORMAT, S, Sym, dump, field_node, find, find_all, header, parse

PITCH = 2.54
FONT = 1.27
CHAR = 0.85 * FONT          # mean width of a pin-name character, for the body width
NAME_OFFSET = 0.762         # pin name inside the body edge (pin_names offset)
TYPES = ('input', 'output', 'bidirectional', 'tri_state', 'passive', 'free', 'unspecified',
         'power_in', 'power_out', 'open_collector', 'open_emitter', 'no_connect')
SIDE_ANGLE = {'left': 0, 'right': 180, 'top': 270, 'bottom': 90}   # pin points into the body
BALL = re.compile(r'[A-Z]{1,2}\d+')                 # a BGA ball: A1, AA12


def number_key(n):
    """Sort key of a pin number: 2 before 10, and balls by row then column (A2, A10, B1,
    ..., Y1, AA1)."""
    m = re.fullmatch(r'([A-Z]*)(\d+)', str(n))
    return (len(m.group(1)), m.group(1), int(m.group(2)))


@dataclass
class Pin:
    number: str
    name: str
    type: str = 'passive'
    hidden: bool = False
    stack: tuple = ()          # more pin numbers of this name, drawn hidden on this one

    def __post_init__(self):
        if self.type not in TYPES:
            raise ValueError(f'pin {self.number} {self.name}: type {self.type!r} is not one '
                             f'of {", ".join(TYPES)}')
        if isinstance(self.stack, (str, int)):
            self.stack = (self.stack,)
        self.stack = tuple(str(n) for n in self.stack)
        for n in (self.number, *self.stack):
            if not str(n).isdigit() and not BALL.fullmatch(str(n)):
                raise ValueError(f'pin {self.name}: number {n!r} is not a number or a '
                                 'BGA ball such as A1 (an exposed pad takes the next number, '
                                 'rule S3)')

    def numbers(self):
        """This pin's number and the numbers stacked on it."""
        return [str(self.number), *self.stack]


@dataclass
class Unit:
    """One unit of a symbol drawn in several (`ic(units=[...])`): a box of its own, with
    its pins per side as ic() takes them.  name: shown in KiCad's unit list ('Bank 14')."""
    name: str = ''
    left: tuple = ()
    right: tuple = ()
    top: tuple = ()
    bottom: tuple = ()
    width: float = None
    height: float = None


def font_effects(justify=None, size=FONT, bold=False):
    f = S('font', S('size', size, size))
    if bold:
        f.append(S('bold', True))
    e = S('effects', f)
    if justify:
        e.append(S('justify', Sym(justify)))
    return e


def prop(name, value, at=(0, 0), hide=True, justify=None, bold=False):
    return field_node(name, value, S('at', at[0], at[1], 0), font_effects(justify, bold=bold),
                      hide)


def span(n):
    """Body length along a side holding n pin places: a multiple of 2 x PITCH, so the
    pins, centred on the origin, land on the PITCH grid."""
    return 2 * PITCH * math.ceil((n + 1) / 2)


def pin_length(pins):
    """The length of a symbol's pins: whole pitches that hold the longest number drawn on one,
    so that a ball name (V17, AA12) does not run over the edge of the body."""
    longest = max((len(str(p.number)) for p in pins if not p.hidden), default=1)
    return PITCH * math.ceil(longest * CHAR / PITCH)


def name_box(p, x, y, angle, x0, y0):
    """Approximate box (l, b, r, t) of a pin's name inside the body, symbol frame (y up)."""
    if p.hidden or not p.name or p.name == '~':
        return None
    n = len(p.name) * CHAR
    gap = NAME_OFFSET
    return {0: (-x0 + gap, y - FONT / 2, -x0 + gap + n, y + FONT / 2),       # left side
            180: (x0 - gap - n, y - FONT / 2, x0 - gap, y + FONT / 2),       # right side
            270: (x - FONT / 2, y0 - gap - n, x + FONT / 2, y0 - gap),       # top side
            90: (x - FONT / 2, -y0 + gap, x + FONT / 2, -y0 + gap + n)}[angle]


def name_clashes(places, x0, y0):
    """[(pin, pin)] whose names, read across each other at a corner of the body (a top or
    bottom pin's name running down / up into a side pin's name), overlap."""
    boxes = [(p, name_box(p, x, y, a, x0, y0), a) for p, x, y, a in places]
    across = [(p, b) for p, b, a in boxes if b and a in (90, 270)]
    along = [(p, b) for p, b, a in boxes if b and a in (0, 180)]
    return [(q, p) for p, a in across for q, b in along
            if min(a[2], b[2]) - max(a[0], b[0]) > 0.05 and
            min(a[3], b[3]) - max(a[1], b[1]) > 0.05]


def box(name, left, right, top, bottom, width=None, height=None, length=PITCH):
    """(x0, y0, [(pin, x, y, angle)]): the half width and height of a body holding these
    pins on its sides, and where each pin goes.  The body is sized to its pins and their
    names unless width / height (mm) are given.  length: the pins'."""
    left, right, top, bottom = (list(x) for x in (left, right, top, bottom))
    names = lambda side: max((len(p.name) for p in side if p), default=0)
    w = width or max(span(max(len(top), len(bottom))),
                     2 * PITCH * math.ceil((CHAR * (names(left) + names(right)) + 2 * PITCH)
                                           / (2 * PITCH)))
    h = height or max(span(max(len(left), len(right))),
                      2 * PITCH * math.ceil((CHAR * (names(top) + names(bottom)) + 2 * PITCH)
                                            / (2 * PITCH)))
    off = lambda v: abs(v / (2 * PITCH) - round(v / (2 * PITCH)))   # float-safe: 20.32 % 5.08
    if off(w) > 1e-6 or off(h) > 1e-6:                               # is 5.0799..., not 0
        raise ValueError(f'{name}: width and height must be multiples of {2 * PITCH} mm')
    x0, y0 = w / 2, h / 2
    places = []
    for side, plist in (('left', left), ('right', right), ('top', top), ('bottom', bottom)):
        n = w if side in ('top', 'bottom') else h
        if len(plist) + 1 > round(n / PITCH):
            raise ValueError(f'{name}: {len(plist)} pins do not fit on the {side} side')
        for i, p in enumerate(plist):
            if p is None:
                continue
            step = (i + 1) * PITCH
            along = -n / 2 + step if side in ('top', 'bottom') else n / 2 - step
            at = {'left': (-x0 - length, along), 'right': (x0 + length, along),
                  'top': (along, y0 + length), 'bottom': (along, -y0 - length)}[side]
            places.append((p, round(at[0], 4), round(at[1], 4), SIDE_ANGLE[side]))
    clash = name_clashes(places, x0, y0)
    if clash:
        raise ValueError(f'{name}: pin names drawn on each other inside the body: '
                         + '; '.join(f'{a.number} {a.name} / {b.number} {b.name}'
                                     for a, b in clash)
                         + '. Leave a None gap at that end of the top / bottom side (or '
                         'of the left / right side), or give a larger width / height')
    return x0, y0, places


def rectangle(x0, y0):
    return S('rectangle', S('start', -x0, y0), S('end', x0, -y0),
             S('stroke', S('width', 0.254), S('type', Sym('default'))),
             S('fill', S('type', Sym('background'))))


def pin_nodes(places, length=PITCH):
    """The pin nodes; a pin's `stack` numbers follow it at the same point, hidden and
    passive (KiCad's stacked pins, KLC S4.3: one wire end joins them all, and a hidden
    power pin would join a global net of its name).  Under a no_connect pin they stay
    no_connect: KiCad joins overlapping passive pins into one net, which would tie the
    package's NC pads together on the board."""
    out = []
    for p, x, y, a in places:
        for i, num in enumerate(p.numbers()):
            kind = p.type if not i or p.type == 'no_connect' else 'passive'
            pin = S('pin', Sym(kind), Sym('line'), S('at', x, y, a), S('length', length))
            if p.hidden or i:
                pin.append(S('hide', True))
            pin += [S('name', p.name, font_effects()), S('number', num, font_effects())]
            out.append(pin)
    return out


def ic(name, left=(), right=(), top=(), bottom=(), ref='U', value=None, footprint='',
       datasheet='~', description='', keywords='', width=None, height=None, units=None):
    """A symbol node (kicad_symbol_lib child) for a box with pins on its sides.  The body
    is sized to its pins and their names unless width / height (mm) are given.  units:
    [Unit] draws the part in several units instead, each a box of its own with its pins
    (place them with `sheet.place(..., unit=n)`, n from 1 in the order given)."""
    if units is not None:
        if left or right or top or bottom or width or height:
            raise ValueError(f'{name}: give the pins and sizes in the units, not beside them')
        if not units:
            raise ValueError(f'{name}: units is empty')
        length = pin_length([p for u in units for side in (u.left, u.right, u.top, u.bottom)
                             for p in side if p])
        boxes = [box(f'{name} unit {i}' + (f' ({u.name})' if u.name else ''), u.left,
                     u.right, u.top, u.bottom, u.width, u.height, length)
                 for i, u in enumerate(units, 1)]
    else:
        length = pin_length([p for side in (left, right, top, bottom) for p in side if p])
        boxes = [box(name, left, right, top, bottom, width, height, length)]
    nums = [n for _, _, places in boxes for p, *_ in places for n in p.numbers()]
    dup = sorted({n for n in nums if nums.count(n) > 1}, key=number_key)
    if dup:
        raise ValueError(f'{name}: pin numbers used twice: {", ".join(dup)}')
    if units is None:
        x0, y0, places = boxes[0]
        drawn = [S('symbol', f'{name}_0_1', rectangle(x0, y0)),
                 S('symbol', f'{name}_1_1', *pin_nodes(places, length))]
    else:                      # no common unit 0: each unit has its own body
        drawn = [S('symbol', f'{name}_{i}_1', *([S('unit_name', u.name)] if u.name else []),
                   rectangle(x0, y0), *pin_nodes(places, length))
                 for i, (u, (x0, y0, places)) in enumerate(zip(units, boxes), 1)]
    x0, y0 = max(b[0] for b in boxes), max(b[1] for b in boxes)
    return S('symbol', name, S('pin_names', S('offset', NAME_OFFSET)),
             S('exclude_from_sim', False), S('in_bom', True), S('on_board', True),
             S('in_pos_files', True), S('duplicate_pin_numbers_are_jumpers', False),
             prop('Reference', ref, (-x0, y0 + 3.81), False, 'left', bold=True),
             prop('Value', value or name, (-x0, y0 + 1.905), False, 'left'),
             prop('Footprint', footprint), prop('Datasheet', datasheet),
             prop('Description', description),
             *([prop('ki_keywords', keywords)] if keywords else []),
             *drawn, S('embedded_fonts', False))


# ------------------------------------------------------------------ reading and comparing
def pin_table(sym):
    """{(unit, body style, number): (name, x, y)} of a library symbol's pins, in all its units
    (unit 0: common to them).  An unnamed pin's name is ''."""
    out = {}
    for u in find_all(sym, 'symbol'):
        m = re.search(r'_(\d+)_(\d+)$', u[1])
        for p in find_all(u, 'pin') if m else []:
            name, at = str(find(p, 'name')[1]), find(p, 'at')
            out[int(m[1]), int(m[2]), str(find(p, 'number')[1])] = (
                '' if name == '~' else name, at[1], at[2])
    return out


def pin_names(sym):
    """{number: name} of a library symbol's pins."""
    return {n: name for (_, _, n), (name, _, _) in pin_table(sym).items()}


def pads_of_pin(number):
    """The pad numbers a pin number stands for: KiCad writes stacked pins as '[1,3-5]'."""
    out = []
    for part in number[1:-1].split(',') if re.fullmatch(r'\[.+\]', number) else [number]:
        m = re.fullmatch(r'([A-Za-z]*)(\d+)-([A-Za-z]*)(\d+)', part.strip())
        out += [f'{m[1]}{i}' for i in range(int(m[2]), int(m[4]) + 1)] \
            if m and m[3] in ('', m[1]) else [part.strip()]
    return out


def is_mapped(node):
    """Whether a library or placed symbol has a pin map (KiCad 11): then a pin's number is not
    its pad's."""
    return any(isinstance(x, list) and x and str(x[0]).startswith('pin_map') for x in node or [])


def pin_changes(old, new, unit=1):
    """[problem] of drawing a placed unit from `new` where it was drawn from `old`: a pin that
    is gone or moved away from its wire, or a function that went to another pin number.  A pin
    that only got another name is no problem."""
    before, after = pin_table(old), pin_table(new)
    names = [{name for name, _, _ in t.values() if name} for t in (before, after)]
    out = []
    for key, (name, *at) in before.items():
        if key[0] not in (0, unit):
            continue
        what = f'pin {key[2]}' + (f' ({name})' if name else '')
        if key not in after:
            out.append(f'{what} is gone')
            continue
        now, *there = after[key]
        if there != at:
            out.append(f'{what} moves from ({at[0]:g}, {at[1]:g}) to ({there[0]:g}, {there[1]:g})')
        if now != name and (name in names[1] or now in names[0]):
            out.append(f'{what} is {now or "unnamed"} now')
    return out


EMPTY_LIB = dump(S('kicad_symbol_lib', *header(SYMBOL_FORMAT))) + '\n'


def save(lib_path, *symbols, project_dir=None):
    """Put the symbols into a .kicad_sym library (created when missing), replacing those
    of the same names and keeping the others.  project_dir: also name the library, after its
    file, in that project's sym-lib-table.  Returns the library path."""
    text = open(lib_path, encoding='utf-8').read() if os.path.exists(lib_path) else EMPTY_LIB
    lib = parse(text)
    for sym in symbols:
        old = [s for s in find_all(lib, 'symbol') if s[1] == sym[1]]
        if old:
            lib[lib.index(old[0])] = sym
        else:
            lib.append(sym)
    os.makedirs(os.path.dirname(os.path.abspath(lib_path)), exist_ok=True)
    with open(lib_path, 'w', encoding='utf-8') as f:
        f.write(dump(lib) + '\n')
    if project_dir:
        from .libraries import add_library
        add_library(project_dir, 'sym', os.path.splitext(os.path.basename(lib_path))[0], lib_path)
    return lib_path
