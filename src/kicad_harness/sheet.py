"""Write KiCad 10 schematics: symbols (with their pin positions), wires, labels, power
symbols, notes, sections and sub-sheets, including sheets used more than once.

    from kicad_harness.sheet import Schematic
    s = Schematic.open('my_board.kicad_sch')   # or Schematic.new(path)
    ch = s.root.sheet('Ch1', 'channel.kicad_sch', at=(30.48, 30.48), size=(25.4, 15.24))
    s.root.sheet('Ch2', 'channel.kicad_sch', at=(68.58, 30.48), size=(25.4, 15.24))
    ch.clear()                                   # redraw: the symbols keep their UUIDs
    r = ch.place('Device:R', (50.8, 50.8), ref={'Ch1': 'R101', 'Ch2': 'R201'},
                 value='10k', rot=90, footprint='Resistor_SMD:R_0603_1608Metric')
    ch.wire(r.pins['1'], (40.64, 50.8))
    ch.label('IN', (40.64, 50.8))
    s.save()                                     # junctions added, changed files written

Coordinates are schematic millimetres, y down; keep them on the 1.27 mm grid.  A sheet
used more than once gets one reference per copy (ref={copy: ref}, the copy named by its
sheet names from the root joined with '/').  Field text reads horizontally on any
rotation: KiCad keeps a field's angle in the symbol's frame and swaps horizontal and
vertical when the symbol is turned 90 or 270 degrees, so those store 90.

A symbol's UUID comes from its reference (a power symbol's from its position), so moving
it keeps the link to the board.  clear() remembers the symbols it removes: placing the
same reference again reuses that UUID and keeps the fields added in KiCad, and a power
symbol drawn at the same place keeps its #PWR number.
"""
import copy
import itertools
import math
import os
import re
from collections import Counter
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from uuid import uuid4

from .changes import DEFINITION, Edited, Instance, Unsupported, honour, uuid_of
from .ids import uid
from .libraries import footprint_file, load_symbol, sheet_copy, symbol_library
from .schematic import Uses, natural, sheet_file, sheet_instances
from .sexpr import (
    SCHEMATIC_FORMAT,
    S,
    Sym,
    dump,
    field_node,
    find,
    find_all,
    header,
    is_hidden,
    parse,
    unhide,
)
from .symbol import pads_of_pin, pin_names

FONT = 1.27
SECTION_TITLE_REACH = 7.62     # mm from a section frame's corner to its title
SECTION_TITLE = 2.54           # mm, a section title's text size (rule S5)
SECTION_STROKE = 0.254         # mm, a section frame's dashed line
GRID = 1.27                                       # schematic grid, mm
TAIL = ('sheet_instances', 'embedded_fonts')      # nodes that stay at the end of a file
GRAPHICS = ('rectangle', 'polyline', 'circle', 'arc', 'bezier', 'text', 'pin')
DRAWN = ('symbol', 'wire', 'bus', 'bus_entry', 'junction', 'no_connect', 'label',
         'global_label', 'hierarchical_label', 'netclass_flag', 'text', 'text_box',
         'rectangle', 'polyline', 'circle', 'arc', 'bezier', 'image')   # what clear() removes
SIDES = ('above', 'below', 'right', 'left')
PIN_SIDE = {'above': 'top', 'below': 'bottom', 'right': 'right', 'left': 'left'}
OUT = {'left': (-1, 0), 'right': (1, 0), 'top': (0, -1), 'bottom': (0, 1)}  # pin direction
LABEL_ROT = {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}   # label pointing that way
STEP = 2.54                                       # stub length unit, mm
# paper (w, h) landscape, mm; KiCad's default drawing sheet: a frame FRAME inside the edge,
# reference ticks to 2 mm inside that, and a TITLE_BLOCK (w, h) in the inner corner
PAPER = {'A5': (210, 148), 'A4': (297, 210), 'A3': (420, 297), 'A2': (594, 420),
         'A1': (841, 594), 'A0': (1189, 841), 'A': (279.4, 215.9), 'B': (431.8, 279.4),
         'C': (558.8, 431.8), 'D': (863.6, 558.8), 'E': (1117.6, 863.6),
         'USLetter': (279.4, 215.9), 'USLegal': (355.6, 215.9), 'USLedger': (431.8, 279.4)}
FRAME = 12.0
TITLE_BLOCK = (108.0, 32.0)
BORDER_GAP = 2.54                                 # drawing to frame and title block, minimum
# section frames (rule S2): corners on the block grid, lined up in rows and columns; edges
# within ALIGN_REACH of each other are meant to be one line, frames BLOCK_GRID apart at least
BLOCK_GRID = 5.08
ALIGN_REACH = 12.7
WIRE_REACH = 76.2                                 # a longer wire gives way to labels, mm
NET_NAMES = ('power', 'global_label', 'label', 'hierarchical_label')   # what names a net
KEEP = object()
# chip passives: imperial package code -> KiCad's metric code in the stock footprint names
CHIP_METRIC = {'01005': '0402', '0201': '0603', '0402': '1005', '0603': '1608',
               '0805': '2012', '1206': '3216', '1210': '3225', '1806': '4516',
               '1812': '4532', '2010': '5025', '2512': '6332'}
CHIP_LIBS = {'R': 'Resistor_SMD', 'C': 'Capacitor_SMD', 'L': 'Inductor_SMD'}


def chip_footprint(kind, package):
    """The stock footprint of a chip resistor / capacitor / inductor ('R', 'C', 'L') by
    its imperial package code: chip_footprint('R', '0603') ->
    'Resistor_SMD:R_0603_1608Metric' (the name rule S3 checks the Package field against)."""
    if kind not in CHIP_LIBS:
        raise ValueError(f'{kind!r}: one of {", ".join(CHIP_LIBS)}')
    if package not in CHIP_METRIC:
        raise ValueError(f'package {package!r}: one of {", ".join(CHIP_METRIC)}; give '
                         'footprint= for other packages')
    return f'{CHIP_LIBS[kind]}:{kind}_{package}_{CHIP_METRIC[package]}Metric'


def turn(dx, dy, rot=0, mirror=None):
    """A symbol-frame offset (library units, y up) to a schematic offset (y down) for a
    symbol at `rot` degrees (counter-clockwise) and mirror 'x' / 'y' / None."""
    x, y = dx, -dy
    for _ in range(int(rot) // 90 % 4):
        x, y = y, -x
    if mirror == 'x':
        y = -y
    elif mirror == 'y':
        x = -x
    return x, y


def snap(v):
    return round(v + 0.0, 4)


def yes(v):
    return v in (True, 'yes', Sym('yes'))


def effects(justify=None, size=FONT, bold=False):
    font = S('font', S('size', size, size))
    if bold:
        font.append(S('bold', True))
    e = S('effects', font)
    if justify:
        e.append(S('justify', *map(Sym, justify.split())))
    return e


def units_of(sym, unit, style=1):
    """The unit nodes of a lib symbol that draw `unit` (and the common unit 0)."""
    out = []
    for u in find_all(sym, 'symbol'):
        m = re.search(r'_(\d+)_(\d+)$', u[1])
        if m and int(m.group(1)) in (0, unit) and int(m.group(2)) in (0, style):
            out.append(u)
    return out


def lib_shapes(sym, unit):
    """The points of each graphic of a unit's body (not the pins), library frame: one
    list per rectangle, circle, arc ..., and per segment of an unfilled polyline (an
    L-shaped line covers only its two strokes)."""
    shapes = []
    for u in units_of(sym, unit):
        for g in u:
            if not isinstance(g, list) or g[0] not in GRAPHICS or g[0] == 'pin':
                continue
            fill = find(find(g, 'fill') or [], 'type')
            if g[0] == 'polyline' and (not fill or fill[1] == 'none'):
                xys = [(xy[1], xy[2]) for xy in find_all(find(g, 'pts') or [], 'xy')]
                shapes += [[a, b] for a, b in zip(xys, xys[1:])] or [xys] * bool(xys)
                continue
            pts = []
            for k in ('start', 'end', 'mid', 'at'):
                n = find(g, k)
                if n:
                    pts.append((n[1], n[2]))
            for xy in find_all(find(g, 'pts') or [], 'xy'):
                pts.append((xy[1], xy[2]))
            c, r = find(g, 'center'), find(g, 'radius')
            if c and r:
                pts += [(c[1] - r[1], c[2] - r[1]), (c[1] + r[1], c[2] + r[1])]
            if pts:
                shapes.append(pts)
    return shapes


def lib_points(sym, unit):
    """Points of a unit's body (its graphics, not the pins), library frame."""
    return [q for pts in lib_shapes(sym, unit) for q in pts]


def solid(box, m=0.1):
    """A graphic's box for the overlap test: shrunk by m where it has extent (touching
    is allowed), a line given a width of 2 x 0.05 mm so that two lines can cross."""
    out = list(box)
    for lo, hi in ((0, 2), (1, 3)):
        if box[hi] - box[lo] > 2 * m:
            out[lo], out[hi] = box[lo] + m, box[hi] - m
        else:
            c = (box[lo] + box[hi]) / 2
            out[lo], out[hi] = c - 0.05, c + 0.05
    return tuple(out)


def lib_pins(sym, unit):
    """[(number, name, x, y, angle)] of a unit's pins, library frame; the angle points
    from the pin's free end into the body."""
    out = []
    for u in units_of(sym, unit):
        for p in find_all(u, 'pin'):
            at = find(p, 'at')
            out.append((str(find(p, 'number')[1]), str(find(p, 'name')[1]), at[1], at[2],
                        at[3] if len(at) > 3 else 0))
    return out


def pin_side(angle, rot, mirror):
    """The side of the placed body a pin leaves from: top, bottom, left or right."""
    a = int(angle) // 90 % 4
    dx, dy = turn((1, 0, -1, 0)[a], (0, 1, 0, -1)[a], rot, mirror)
    return 'left' if dx > 0.5 else 'right' if dx < -0.5 else 'top' if dy > 0.5 else 'bottom'


def flips_justify(rot, mirror):
    """Whether KiCad draws a field's left / right justification swapped on a symbol at
    this rotation and mirror (it does so on the transforms that turn the x axis round)."""
    return (rot % 360 in (90, 180)) != (mirror == 'y')


def side_spots(box, side, n):
    """n fields stacked on one side of a body box (l, t, r, b): 'above', 'below', 'right',
    'left', or 'corner' (above the top right corner, for bodies with pins on every side)."""
    l, t, r, b = box
    cx, cy = (l + r) / 2, (t + b) / 2
    gap, pitch = FONT * 1.5, FONT * 2
    if side == 'right':
        return [(r + FONT, cy + (i - (n - 1) / 2) * pitch, 'left') for i in range(n)]
    if side == 'left':
        return [(l - FONT, cy + (i - (n - 1) / 2) * pitch, 'right') for i in range(n)]
    if side == 'above':
        return [(cx, t - gap - (n - 1 - i) * pitch, None) for i in range(n)]
    if side == 'corner':
        return [(r + FONT, t - gap - (n - 1 - i) * pitch, 'left') for i in range(n)]
    return [(cx, b + gap + i * pitch, None) for i in range(n)]


def field_spots(box, sides, n, power=False):
    """Where n visible fields go around a body box (l, t, r, b), as [(x, y, justify)]:
    a power symbol's on the side away from its pin; else above and below the body when no
    pin leaves the top or bottom, else stacked on a side without pins, else above the top
    right corner."""
    l, t, r, b = box
    gap, pitch = FONT * 1.5, FONT * 2
    away = {'top': 'below', 'bottom': 'above', 'left': 'right', 'right': 'left'}
    if power and len(sides) == 1:
        return side_spots(box, away[next(iter(sides))], n)
    if not sides & {'top', 'bottom'}:
        return [((l + r) / 2, t - gap, None)][:n] + [((l + r) / 2, b + gap + i * pitch, None)
                                                      for i in range(n - 1)]
    side = next((x for x in ('right', 'left', 'above', 'below')
                 if PIN_SIDE[x] not in sides), 'corner')
    return side_spots(box, side, n)


def field_layouts(box, sides, n, power=False):
    """Candidate field layouts, best first: field_spots(), then each side without pins."""
    out = [field_spots(box, sides, n, power)]
    for side in SIDES:
        if PIN_SIDE[side] not in sides:
            spots = side_spots(box, side, n)
            if spots not in out:
                out.append(spots)
    return out


def stack(x, y, names=('Reference', 'Value'), pitch=1.9, up=False):
    """field_at for fields stacked down from (x, y), or up to it: {name: (x, y)}."""
    n = len(names)
    return {k: (x, y + (i - (n - 1 if up else 0)) * pitch) for i, k in enumerate(names)}


def label_node(text, x, y, rot, kind, shape, uuid):
    """A label node: kind 'label', 'global' or 'hierarchical' (with a shape)."""
    side = 'left' if rot % 360 in (0, 90) else 'right'
    if kind == 'label':
        node = S('label', text, S('at', x, y, rot), effects(justify=f'{side} bottom'))
    elif kind in ('global', 'hierarchical'):
        node = S(f'{kind}_label', text, S('shape', Sym(shape)), S('at', x, y, rot),
                 effects(justify=side))
    else:
        raise ValueError(f'label kind {kind!r}: label, global or hierarchical')
    node.append(S('uuid', uuid))
    return node


# KiCad's stroke font, advance per character as a share of the text size, measured on
# kicad-cli's SVG export (KiCad 10): '50V X5R' 7.68 mm, 'W25Q16JVSSIQ' 13.67 mm,
# 'Raspberry Pi Pico' 16.75 mm at 1.27 mm.  A flat 0.65 read texts 25-30 % short, so a
# value running into the next part went unreported.
NARROW, WIDE = set("iIl.,:;'|!`"), set('MWmw@%')


def text_width(text, size=FONT):
    """Approximate width (mm) of one line of text in KiCad's stroke font."""
    w = sum(0.44 if c in NARROW else 1.1 if c in WIDE else 0.65 if c == ' '
            else 0.8 if c.islower() else 0.9 for c in str(text))
    return max(w, 0.9) * size


def font_size(node):
    """The text height (mm) in a node's (effects (font (size h w))), FONT when it has none."""
    size = find(find(find(node, 'effects') or [], 'font') or [], 'size')
    return float(size[1]) if size else FONT


def text_box(x, y, text, just, size=FONT):
    """Approximate box (l, t, r, b) of a one-line field at (x, y)."""
    w = text_width(text, size)
    x0 = x if just == 'left' else x - w if just == 'right' else x - w / 2
    return (x0, y - size / 2, x0 + w, y + size / 2)


def overlap(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def shrink(box, m):
    return (box[0] + m, box[1] + m, box[2] - m, box[3] - m)


def straddles(box, frame):
    """Whether box lies partly inside frame and partly outside it: across its edge."""
    inside = frame[0] <= box[0] and frame[1] <= box[1] and box[2] <= frame[2] \
        and box[3] <= frame[3]
    return not inside and overlap(box, frame) > 0


def pin_box(p):
    """A placed part's body with its pins: (l, t, r, b)."""
    pts = [*p.pins.values(), p.box[:2], p.box[2:]]
    return (min(q[0] for q in pts), min(q[1] for q in pts),
            max(q[0] for q in pts), max(q[1] for q in pts))


def into(a, b, box):
    """Whether the segment a-b runs into the inside of box (l, t, r, b)."""
    t0, t1 = 0.0, 1.0
    d = (b[0] - a[0], b[1] - a[1])
    for k, lo, hi in ((0, box[0], box[2]), (1, box[1], box[3])):
        if lo >= hi:
            return False
        if abs(d[k]) < 1e-9:
            if not lo < a[k] < hi:
                return False
            continue
        u, v = (lo - a[k]) / d[k], (hi - a[k]) / d[k]
        t0, t1 = max(t0, min(u, v)), min(t1, max(u, v))
    return t1 - t0 > 1e-9


def on_segment(q, a, b):
    """Whether point q lies on the segment a-b, its ends included."""
    (x, y), (x1, y1), (x2, y2) = q, a, b
    return min(x1, x2) - 1e-6 <= x <= max(x1, x2) + 1e-6 and \
        min(y1, y2) - 1e-6 <= y <= max(y1, y2) + 1e-6 and \
        abs((x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)) < 1e-6


def lie_on(s, t):
    """Whether two horizontal or vertical segments share more than a point."""
    for k in (0, 1):
        if s[0][k] == s[1][k] == t[0][k] == t[1][k]:
            (a, b), (c, d) = (sorted((u[0][1 - k], u[1][1 - k])) for u in (s, t))
            if min(b, d) - max(a, c) > 1e-6:
                return True
    return False


def straight(path):
    """A path without repeated points and corners that are none; None when it doubles back."""
    out = []
    for q in path:
        if out and q == out[-1]:
            continue
        if len(out) > 1:
            (ax, ay), (bx, by) = out[-2:]
            if ax == bx == q[0] or ay == by == q[1]:
                if (bx - ax) * (q[0] - bx) + (by - ay) * (q[1] - by) < 0:
                    return None
                out.pop()
        out.append(q)
    return tuple(out) if len(out) > 1 else None


def on_grid(v):
    return abs(v / GRID - round(v / GRID)) < 1e-3


def on_block_grid(v):
    return abs(v / BLOCK_GRID - round(v / BLOCK_GRID)) < 1e-3


def block_snap(v, up):
    """v to the block grid: up (to the right / down) or down (to the left / up)."""
    k = v / BLOCK_GRID
    return snap((math.ceil(k - 1e-6) if up else math.floor(k + 1e-6)) * BLOCK_GRID)


def separation(a, b):
    """How far apart two boxes are (negative: they overlap)."""
    return max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3])


def inside(box, frame):
    return frame[0] <= box[0] and frame[1] <= box[1] and box[2] <= frame[2] \
        and box[3] <= frame[3]


def side_by_side(a, b):
    """Two frames in one row: their heights overlap."""
    return a[1] < b[3] and b[1] < a[3]


def stacked(a, b):
    """Two frames in one column: their widths overlap."""
    return a[0] < b[2] and b[0] < a[2]


def xy(p):
    return f'({p[0]:g}, {p[1]:g})'


def prop(node, name):
    return next((p for p in find_all(node, 'property') if p[1] == name), None)


def hidden(p):
    return is_hidden(p)


def put_field(node, name, text):
    """Set a field of a placed symbol; a new one is hidden, after the others."""
    p = prop(node, name)
    if p is None:
        at = find(node, 'at')
        p = field_node(name, '', S('at', *at[1:3], 90 if (at + [0])[3] % 180 else 0),
                       effects(), hide=True)
        last = max(i for i, x in enumerate(node) if isinstance(x, list) and x[0] == 'property')
        node.insert(last + 1, p)
    p[2] = str(text)


def instance_refs(node):
    """{instance path: reference} of a placed symbol."""
    return {path[1]: (find(path, 'reference') or [0, ''])[1]
            for path in find_all(find(find(node, 'instances') or [], 'project') or [], 'path')}


DOT = '\u2022'                   # the bullet of a note: a dot, not Markdown's - or +
BULLET = re.compile(r'^\s*(\u2022|\d+[.)])\s')
MARKDOWN = re.compile(r'^([-*+\u2013\u00b7])\s+')


def bullets(text, title=None):
    """A note as KiCad text: a list of more than one line (or any list under a title)
    becomes dot bullet points, below the title when there is one.  An indented line
    continues the item above it: it stays indented, without a dot."""
    lines = [text] if isinstance(text, str) and title else text
    if isinstance(lines, str):
        return lines
    lines = list(lines)
    if len(lines) == 1 and not title:
        return lines[0]
    return '\n'.join(([title] if title else []) +
                     [f'  {x.strip()}' if x[:1].isspace() else f'{DOT} {x}' for x in lines])


ABBREV = re.compile(r'(?:\b(?:e\.g|i\.e|vs|cf|Fig|Ref|No|Eq|Sec|approx|incl)|\b[A-Za-z])\.$')
SENTENCE = re.compile(r'(?<=[.!?])\s+(?=[A-Z])')
JOINS = {'and', 'or', 'the', 'a', 'an', 'of', 'to', 'for', 'with', 'on', 'at', 'in', 'by',
         'from', 'via', 'is', 'are', 'than', 'when', 'if', 'but'}


def indent(x):
    return len(x) - len(x.lstrip())


def is_table(x):
    """A table row: columns lined up with runs of spaces, tabs or '|'."""
    return '|' in x or '\t' in x.strip() or bool(re.search(r'[^\s.!?:]\s{2,}\S', x.strip()))


def is_heading(x):
    """A heading line: SHORT CAPITALS, or a short line ending with ':'."""
    t = x.strip()
    if len(t) > 60 or t.endswith('.') or BULLET.match(t) or MARKDOWN.match(t) or \
            is_table(t):
        return False
    caps = re.search(r'[A-Z]{3}', t) and not re.search(r'[a-z=<>\u2248\u00b1]', t)
    return bool(caps) or t.endswith(':') and ': ' not in t


def ends(x):
    return x.rstrip().rstrip(')\'"').endswith(('.', '!', '?', ':'))


def continues(prev, x, width):
    """Whether line x carries on the sentence of the line before it."""
    p, t = prev.strip(), x.strip()
    if ends(p) or BULLET.match(t) or MARKDOWN.match(t) or is_table(x) or is_heading(x):
        return False
    words = p.split()
    if p.endswith((',', '-', '\u2013', '=', '+', '/', '(')) or words and words[-1] in JOINS:
        return True
    if not t[:1].isalnum() or t[:1].islower():
        return True
    return len(p) >= max(30, 0.7 * width)       # wrapped at the note's width


def sentences(lines):
    """Lines of prose as sentences, each a list of lines: a sentence that ends inside a
    line starts the next one there; other line breaks stay."""
    out, cur = [], []
    for line in lines:
        parts = SENTENCE.split(line)
        merged = [parts[0]]
        for s in parts[1:]:                   # no split after an abbreviation
            if ABBREV.search(merged[-1]):
                merged[-1] += ' ' + s
            else:
                merged.append(s)
        for i, s in enumerate(merged):
            if i and cur:
                out.append(cur)
                cur = []
            cur.append(s)
    return out + ([cur] if cur else [])


def note_items(text):
    """A note as a list of (kind, lines): 'blank', 'title' / 'heading' (kept as they are),
    'bullet' (dot or numbered, kept with the indented lines that continue it), 'markdown'
    and 'prose' (to be bulleted; lines stripped), and 'table' (a row; the first row of a
    table, its header, is a 'heading')."""
    lines = str(text).splitlines()
    width = max((len(x.strip()) for x in lines), default=0)
    items, base = [], 0                       # base: indent of the open item's first line
    for x in lines:
        t = x.strip()
        last = items[-1] if items else None
        open_ = last and last[0] in ('bullet', 'markdown', 'prose')
        if not t:
            items.append(('blank', [x]))
        elif open_ and indent(x) > base and not MARKDOWN.match(t):
            last[1].append(x if last[0] == 'bullet' else t)      # indented: continues it
        elif last and last[0] == 'table' and indent(x) > base:   # a cell wrapped in line
            last[1].append(' ' * (indent(x) - base) + t)
        elif open_ and continues(last[1][-1], x, width):
            last[1].append('  ' + t if last[0] == 'bullet' else t)
        elif BULLET.match(x):
            items.append(('bullet', [x]))
            base = indent(x)
        elif MARKDOWN.match(t):
            sub = open_ and indent(x) > base
            items.append(('markdown', ['  ' if sub else '', t]))
            if not sub:
                base = indent(x)
        elif is_heading(x) or not any(k != 'blank' for k, _ in items) and not ends(t) \
                and len(SENTENCE.split(t)) == 1:
            items.append(('heading', [x]))
        elif is_table(x):
            items.append(('table', [t]))
            base = indent(x)
        else:
            items.append(('prose', [t]))
            base = indent(x)
    # the first row of a table is its header when its cells are column titles (a few
    # words each): rows (bulleted or not) follow it
    row = lambda i: i < len(items) and (items[i][0] == 'table' or items[i][0] == 'bullet'
                                        and is_table(BULLET.sub('', items[i][1][0])))
    titles = lambda x: all(len(c.split()) <= 3 for c in re.split(r'\s{2,}|\t|\|', x) if c)
    for i in [i for i, (k, v) in enumerate(items) if k == 'table' and len(v) == 1 and
              titles(v[0]) and not (i and row(i - 1)) and row(i + 1)]:
        items[i] = ('heading', items[i][1])
    # a first line that the next one carries on is prose, not a title
    first = next((i for i, (k, _) in enumerate(items) if k != 'blank'), None)
    if first is not None and items[first][0] == 'heading' and not is_heading(
            items[first][1][0]):
        nxt = items[first + 1] if first + 1 < len(items) else None
        if nxt and nxt[0] == 'prose' and continues(items[first][1][0], nxt[1][0], width):
            items[first:first + 2] = [('prose', [items[first][1][0].strip(), *nxt[1]])]
        elif not nxt or nxt[0] == 'blank':
            items[first] = ('prose', [items[first][1][0].strip()])
    return items


def bulleted(text):
    """A note of more than one line as dot bullet points, one per sentence: Markdown
    bullets ('- ', '* ', '+ ') become dots, prose and table rows get one; a title or
    heading line, a dot bullet and the indented lines that continue it stay.  A note of
    one sentence (wrapped or not) stays as it is."""
    if len([x for x in str(text).splitlines() if x.strip()]) < 2:
        return text
    items = note_items(text)
    solid = [k for k, _ in items if k != 'blank']
    if solid == ['prose'] and len(sentences(next(v for k, v in items if k == 'prose'))) < 2:
        return text
    out = []
    for kind, lines in items:
        if kind in ('blank', 'heading', 'bullet'):
            out += lines
            continue
        pre, lines = (lines[0], [MARKDOWN.sub('', lines[1]), *lines[2:]]) \
            if kind == 'markdown' else ('', lines)
        for s in ([lines] if kind == 'table' else sentences(lines)):
            out += [f'{pre}{DOT} {s[0]}'] + [f'{pre}  {y}' for y in s[1:]]
    return '\n'.join(out)


@dataclass
class Placed:
    """A placed symbol: its node and the schematic position and side of each pin."""
    lib_id: str
    node: list
    pins: dict                                   # number: (x, y)
    names: dict = field(default_factory=dict)    # pin name: [numbers]
    sides: dict = field(default_factory=dict)    # number: top / bottom / left / right
    ref: str = ''
    unit: int = 1
    box: tuple = (0, 0, 0, 0)                    # body (l, t, r, b), schematic frame
    shapes: list = field(default_factory=list)   # a box per graphic of the body

    def number(self, key):
        """A pin number, from a number or from a name that is unique.  Pins of one name
        stacked on one point (a connector's four VBUS pins, an IC's ground pins) count as
        one: the name gives the first of them."""
        if key in self.pins:
            return key
        nums = self.names.get(key, [])
        if not nums or len({self.pins[n] for n in nums}) != 1:
            raise KeyError(f'{self.ref or self.lib_id}: pin {key!r} ' +
                           ('is not unique' if nums else 'not found'))
        return nums[0]

    def has(self, key):
        """Whether `key` finds one pin (see number())."""
        nums = self.names.get(key, [])
        return key in self.pins or (bool(nums) and len({self.pins[n] for n in nums}) == 1)

    def pin(self, key):
        """Position of a pin by number, or by name when that name is unique (or its pins
        are stacked on one point)."""
        return self.pins[self.number(key)]

    def side(self, key):
        """The side of the body pin `key` leaves from: top, bottom, left or right."""
        return self.sides[self.number(key)]


@dataclass
class Section:
    """A dashed, titled frame on a sheet (Sheet.section / Sheet.sections)."""
    sheet: object
    rect: list
    text: list

    @property
    def title(self):
        return str(self.text[1])

    @property
    def box(self):
        """(l, t, r, b) of the frame."""
        (x1, y1), (x2, y2) = find(self.rect, 'start')[1:3], find(self.rect, 'end')[1:3]
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))

    def contains(self, at):
        l, t, r, b = self.box
        return l <= at[0] <= r and t <= at[1] <= b

    def rename(self, title):
        self.text[1] = title
        self.sheet.changed = True

    def resize(self, at, size):
        """Move the frame's top-left corner to `at` and give it `size`; the title moves
        with the corner, keeping its offset from it."""
        x, y = snap(at[0]), snap(at[1])
        x0, y0 = (float(v) for v in find(self.rect, 'start')[1:3])
        tx, ty = (float(v) for v in find(self.text, 'at')[1:3])
        find(self.rect, 'start')[1:3] = [x, y]
        find(self.rect, 'end')[1:3] = [snap(x + size[0]), snap(y + size[1])]
        find(self.text, 'at')[1:3] = [snap(x + tx - x0), snap(y + ty - y0)]
        self.sheet.changed = True

    def remove(self):
        """Remove the frame and its title (what was inside stays)."""
        self.sheet.tree.remove(self.rect)
        self.sheet.tree.remove(self.text)
        self.sheet.changed = True


class Sheet:
    """One .kicad_sch file of a Schematic, and the copies (instance paths) it is used in."""

    def __init__(self, sch, file, tree):
        self.sch, self.file, self.tree = sch, file, tree
        self.saved = dump(tree)    # what the file held: save() writes it only when changed
        self.on_disk = None        # the file's text as it was read or saved here
        self.copies = {}           # copy key ('' for the root, 'Ch1', 'Ch1/Filter'): path
        self.blocks = []           # (sheet name, block uuid, child Sheet)
        self.sheet_pins = {}       # sheet block name: {pin name: (x, y)}
        self.pending = []          # (symbol node, refs, unit, kept refs): written on save
        self.new_blocks = []       # sheet blocks whose instances are written on save
        self.label_shaped = []     # (sheet pin node, child Sheet): shaped as its label on save
        self.autofields = []       # (symbol node, field names) laid out on save
        self.cleared = []          # symbol nodes clear() removed, for place() to reuse
        self.changed = False       # drawn on since the last save: junctions, fields
        self.framed = False        # section() drawn since the last save: align_sections

    def add_copy(self, key, path):
        """This file is used once more, at `path`; so is every sheet under it."""
        self.copies[key] = path
        for name, bid, child in self.blocks:
            child.add_copy(f'{key}/{name}' if key else name, f'{path}/{bid}')

    def add_block(self, name, bid, child):
        self.blocks.append((name, bid, child))
        for key, path in list(self.copies.items()):
            child.add_copy(f'{key}/{name}' if key else name, f'{path}/{bid}')

    @property
    def uuid(self):
        return find(self.tree, 'uuid')[1]

    def add(self, node):
        i = next((k for k, x in enumerate(self.tree) if isinstance(x, list) and x[0] in TAIL),
                 len(self.tree))
        self.tree.insert(i, node)
        self.changed = True
        return node

    def lib(self, lib_id):
        """The lib_symbols entry for lib_id, copied into this file the first time."""
        libs = find(self.tree, 'lib_symbols')
        if libs is None:
            libs = S('lib_symbols')
            self.tree.insert(next(k for k, x in enumerate(self.tree) if isinstance(x, list)
                                  and x[0] == 'paper') + 1, libs)
        sym = next((s for s in find_all(libs, 'symbol') if s[1] == lib_id), None)
        if sym is None:
            sym = self.sch.symbol(lib_id)
            libs.append(sym)
        return sym

    def lib_of(self, node):
        """The lib_symbols entry a placed symbol uses (by lib_name, else lib_id)."""
        name = (find(node, 'lib_name') or find(node, 'lib_id'))[1]
        return next((s for s in find_all(find(self.tree, 'lib_symbols') or [], 'symbol')
                     if s[1] == name), None)

    # -------------------------------------------------------------- reading symbols
    def placed(self, node):
        """The Placed for a symbol node on this sheet: pin positions and sides."""
        lib_id = find(node, 'lib_id')[1]
        at = find(node, 'at')
        x0, y0, rot = at[1], at[2], at[3] if len(at) > 3 else 0
        mirror = str(find(node, 'mirror')[1]) if find(node, 'mirror') else None
        unit = (find(node, 'unit') or [0, 1])[1]
        sym = self.lib_of(node)
        ref = (prop(node, 'Reference') or [0, 0, ''])[2]
        p = Placed(lib_id, node, {}, ref=ref, unit=unit)
        if sym is None:
            p.box = (x0, y0, x0, y0)
            return p
        lpins = lib_pins(sym, unit)
        body = [turn(px, py, rot, mirror) for px, py in lib_points(sym, unit)] or \
            [turn(px, py, rot, mirror) for _, _, px, py, _ in lpins] or [(0, 0)]
        p.box = (x0 + min(x for x, _ in body), y0 + min(y for _, y in body),
                 x0 + max(x for x, _ in body), y0 + max(y for _, y in body))
        for pts in lib_shapes(sym, unit):
            q = [turn(px, py, rot, mirror) for px, py in pts]
            p.shapes.append((x0 + min(x for x, _ in q), y0 + min(y for _, y in q),
                             x0 + max(x for x, _ in q), y0 + max(y for _, y in q)))
        alt = {str(q[1]): str(find(q, 'alternate')[1]) for q in find_all(node, 'pin')
               if find(q, 'alternate')}
        for num, name, px, py, a in lpins:
            dx, dy = turn(px, py, rot, mirror)
            p.pins[num] = (snap(x0 + dx), snap(y0 + dy))
            p.names.setdefault(name, []).append(num)
            if num in alt and alt[num] != name:   # a chosen alternate names the pin too
                p.names.setdefault(alt[num], []).append(num)
            p.sides[num] = pin_side(a, rot, mirror)
        return p

    def refs_of(self, node):
        """Every reference a symbol node carries: its Reference field and one per copy."""
        out = {(prop(node, 'Reference') or [0, 0, ''])[2], *instance_refs(node).values()}
        for n, refs, *_ in self.pending:
            if n is node and isinstance(refs, dict):
                out |= set(refs.values())
        return out - {''}

    def symbols(self, ref=None):
        """[Placed] of the symbols on this sheet (all units), or those of one reference."""
        return [self.placed(n) for n in find_all(self.tree, 'symbol')
                if find(n, 'lib_id') and (ref is None or ref in self.refs_of(n))]

    def symbol(self, ref, unit=None):
        """The Placed of `ref` on this sheet (one reference of any copy); give unit for a
        part drawn in several units."""
        found = [p for p in self.symbols(ref) if unit is None or p.unit == unit]
        if len(found) != 1:
            raise KeyError(f'{ref}' + (f' unit {unit}' if unit else '') + f' on {self.file}: '
                           + ('drawn in several units, give unit=' if found else 'not found'))
        return found[0]

    def pin(self, spec):
        """Position of a pin given as 'U1.5' or 'U1.VIN' (any unit of U1)."""
        ref, key = spec.split('.', 1)
        parts = self.symbols(ref)
        if not parts:
            raise KeyError(f'{ref} on {self.file}: not found')
        for p in parts:
            if p.has(key):
                return p.pin(key)
        return parts[0].pin(key)                    # raises with the reason

    # -------------------------------------------------------------- symbols
    def take_cleared(self, lib_id, refs, unit, at):
        """The symbol clear() removed that this one replaces: same reference and unit, or
        (power symbols) the same lib_id at the same place."""
        for i, n in enumerate(self.cleared):
            if (find(n, 'unit') or [0, 1])[1] != unit:
                continue
            if refs and refs & self.refs_of(n) or not refs and find(n, 'lib_id')[1] == lib_id \
                    and tuple(find(n, 'at')[1:3]) == at:
                return self.cleared.pop(i)
        return None

    def place(self, lib_id, at, ref=None, value=None, rot=0, mirror=None, unit=1,
              footprint=None, datasheet=None, fields=None, show=('Reference', 'Value'),
              field_at=None, field_side=None, dnp=None, in_bom=None, alternates=None):
        """Place lib_id with its origin at `at`.  ref: 'R1', or {copy: ref} on a sheet
        used more than once (after clear(), one of its references is enough).  Value,
        Footprint, Datasheet, DNP and in BOM not given come from the symbol clear()
        removed, else from the library; drawn with another lib_id, the old symbol's other
        library fields (Description, ...) are the new library's.  fields: extra
        properties, hidden unless named in `show`;
        field_side: 'above', 'below', 'left' or 'right' to put the visible fields there
        (default: beside the body, clear of other parts, chosen on save); field_at:
        {name: (x, y)} to put one field at a point.  Returns a Placed with every pin's
        position and side.  lib_id None: the lib_id of the symbol clear() removed with
        that reference (redrawing a sheet by references alone).  alternates: {pin number
        or unique pin name: alternate function}, e.g. {'PA8': 'TIM1_CH1'}: the pin is
        drawn with that alternate name (an MCU pin's peripheral function); each must be
        one the library pin lists.  A symbol drawn again with the same lib_id keeps the
        alternates it had unless they are given here."""
        if lib_id is None:
            want = set(ref.values()) if isinstance(ref, dict) else {ref}
            old = next((n for n in self.cleared if want & self.refs_of(n)
                        and (find(n, 'unit') or [0, 1])[1] == unit), None)
            if old is None:
                raise ValueError(f'{ref}: no lib_id given and no cleared symbol to take it '
                                 'from')
            lib_id = find(old, 'lib_id')[1]
        if mirror not in (None, 'x', 'y') or rot % 90:
            raise ValueError(f'{lib_id}: rot must be a multiple of 90, mirror x / y / None')
        if field_side not in (None, *SIDES):
            raise ValueError(f'field_side {field_side!r}: one of {", ".join(SIDES)}')
        sym = self.lib(lib_id)
        x0, y0 = snap(at[0]), snap(at[1])
        names = set(ref.values()) if isinstance(ref, dict) else {ref} if ref else set()
        first = ref if isinstance(ref, str) else next(iter((ref or {}).values()), '')
        clash = [p.ref for r in names for p in self.symbols(r) if p.unit == unit]
        if clash:
            raise ValueError(f'{clash[0]} (unit {unit}) is already on {self.file}: move() it, '
                             'or clear() the sheet before drawing it again')
        old = self.take_cleared(lib_id, names, unit, (x0, y0))
        # the old symbol's fields that carry over.  Drawn with another symbol, the fields
        # its library entry defines (Description, ...) described the other part: they
        # don't.  Value, Footprint and Datasheet still fall back to the old ones, and the
        # fields added in KiCad (LCSC, MPN) stay.
        kept_props = find_all(old or [], 'property')
        if old is not None and find(old, 'lib_id')[1] != lib_id:
            stale = ({p[1] for p in find_all(self.lib_of(old) or [], 'property')}
                     | {'Description'}) - {'Reference', 'Value', 'Footprint', 'Datasheet'}
            kept_props = [p for p in kept_props if p[1] not in stale]
        if old is not None:            # what the call leaves out stays as it was
            had = lambda k: (prop(old, k) or [0, 0, None])[2]
            value = had('Value') if value is None else value
            footprint = had('Footprint') if footprint is None else footprint
            datasheet = had('Datasheet') if datasheet is None else datasheet
            dnp = yes((find(old, 'dnp') or [0, False])[1]) if dnp is None else dnp
            if in_bom is None and find(old, 'in_bom'):
                in_bom = yes(find(old, 'in_bom')[1])
            if isinstance(ref, str) and len(self.copies) > 1:
                by_path = {v: k for k, v in self.copies.items()}
                was = {by_path[p]: r for p, r in instance_refs(old).items() if p in by_path}
                if set(was) == set(self.copies):
                    ref = was                # the other copies keep their references
        dnp = bool(dnp)
        sid = find(old, 'uuid')[1] if old else uid(self.file, 'symbol', first, unit) \
            if names else uid(self.file, 'symbol', lib_id, x0, y0, unit)
        node = S('symbol', S('lib_id', lib_id), S('at', x0, y0, int(rot) % 360))
        if mirror:
            node.append(S('mirror', Sym(mirror)))
        flag = lambda k, d: yes(find(sym, k)[1]) if find(sym, k) else d
        node += [S('unit', unit), S('body_style', 1),
                 S('exclude_from_sim', flag('exclude_from_sim', False)),
                 S('in_bom', flag('in_bom', True) if in_bom is None else in_bom),
                 S('on_board', flag('on_board', True)),
                 S('in_pos_files', flag('in_pos_files', True)), S('dnp', dnp), S('uuid', sid)]

        props = {}
        for p in find_all(sym, 'property'):        # private fields stay in the library
            if not p[1].startswith('ki_') and p[1] != 'private':
                props[p[1]] = [p[2], hidden(p)]
        over = {'Reference': first, 'Value': value, 'Footprint': footprint,
                'Datasheet': datasheet, **(fields or {})}
        for k in ('Reference', 'Value', 'Footprint', 'Datasheet'):
            props.setdefault(k, ['', k not in ('Reference', 'Value')])
        for k, v in over.items():
            if v is not None:
                props.setdefault(k, ['', k not in ('Reference', 'Value')])[0] = str(v)
        for p in kept_props:                          # a library field edited in KiCad (a
            if p[1] in props and p[1] not in over:    # Description emptied) keeps its text
                props[p[1]][0] = p[2]
        for p in kept_props:                          # a field of the old symbol named in
            if p[1] in show and p[1] not in props:    # show is laid out like the others
                props[p[1]] = [p[2], False]
        visible = [k for k, (_, lib_hidden) in props.items() if k in show and not
                   (lib_hidden and k in ('Reference', 'Value'))]
        angle = 90 if rot % 180 == 90 else 0
        for name, (val, _) in props.items():
            node.append(field_node(name, val, S('at', x0, y0, angle), effects(),
                                   hide=name not in visible))
        if old:                       # fields added in KiCad, and not set here, stay
            ox, oy = find(old, 'at')[1:3]
            for p in kept_props:                      # (a private one, which KiCad can't
                if p[1] not in props and p[1] != 'private':  # read here, is dropped)
                    q = [*p]
                    a = find(q, 'at')
                    q[q.index(a)] = S('at', snap(a[1] - ox + x0), snap(a[2] - oy + y0), *a[3:])
                    node.append(q)
        alt = self.pin_alternates(sym, unit, old if old is not None and
                                  find(old, 'lib_id')[1] == lib_id else None, alternates)
        # the other units' pins too, as KiCad has them: it makes up new UUIDs for missing ones
        # each time it opens the file
        for num in dict.fromkeys([n for n, *_ in lib_pins(sym, unit)] + list(pin_names(sym))):
            pin = S('pin', num, S('uuid', uid(sid, 'pin', num)))
            if num in alt:
                pin.append(S('alternate', alt[num]))
            node.append(pin)
        self.add(node)
        kept = None
        if old and not names:          # a power symbol drawn again keeps its numbers
            by_path = {v: k for k, v in self.copies.items()}
            kept = {by_path[p]: r for p, r in instance_refs(old).items() if p in by_path}
            for r in kept.values():
                self.sch.seen_ref(r)
        self.pending.append((node, ref, unit, kept))
        placed = self.placed(node)
        self.lay_fields(placed, visible, field_side, field_at)
        return placed

    def passive(self, kind, at, value, rating, package='0402', ref=None, lib_id=None,
                footprint=None, fields=None, show=('Reference', 'Value', 'Rating'),
                rating_field='Rating', package_field='Package', **kw):
        """Place a resistor, capacitor or inductor (kind 'R' / 'C' / 'L') with the fields
        rule S3 asks for: its rating in `rating_field`, shown, and its package code in
        `package_field`, with the stock chip footprint named after it unless `footprint`
        is given (a polarised capacitor, a power inductor).  lib_id defaults to Device:R /
        C / L.  The rest goes to place(); returns its Placed."""
        if not rating:
            raise ValueError(f'{ref or kind}: a rating is required (rule S3), e.g. '
                             "'50V X7R', '1/10W', 'Isat 3A'")
        fp = footprint or chip_footprint(kind, package)
        return self.place(lib_id or f'Device:{kind}', at, ref=ref, value=value, footprint=fp,
                          fields={rating_field: rating, package_field: package,
                                  **(fields or {})}, show=show, **kw)

    def resistor(self, at, value, rating, package='0402', **kw):
        """passive('R', ...): sh.resistor(at, '10k', '1/16W', ref='R1', rot=90)."""
        return self.passive('R', at, value, rating, package, **kw)

    def capacitor(self, at, value, rating, package='0402', **kw):
        """passive('C', ...): sh.capacitor(at, '100nF', '16V X7R', ref='C1')."""
        return self.passive('C', at, value, rating, package, **kw)

    def inductor(self, at, value, rating, package='0603', **kw):
        """passive('L', ...); a power inductor gives its own footprint= and package."""
        return self.passive('L', at, value, rating, package, **kw)

    def decoupling(self, at, caps, rail='+3V3', gnd='GND', pitch=None, ground='wire'):
        """A bank of capacitors drawn as one block, the way a datasheet figure draws an
        IC's supply decoupling: they stand in a row from `at` (the first one's centre) to
        the right, between one rail wire along their top pins and one ground wire along
        their bottom pins, with one power symbol on each wire, at the left.  Draw it in the
        section of the IC it serves, next to its supply pins (rule S2).  `caps` lists each
        capacitor as capacitor()'s keyword arguments: value and rating, and ref, package,
        fields ... as needed.  Each one's fields stand on its right; the next capacitor
        goes on the 2.54 mm grid clear of them, or `pitch` mm on when given.  ground='each':
        a ground symbol under every capacitor instead of the ground wire.  Returns their
        Placed, left to right."""
        if ground not in ('wire', 'each'):
            raise ValueError(f"decoupling(): ground={ground!r}, 'wire' or 'each'")
        if not caps:
            raise ValueError('decoupling(): no capacitors')
        x0, y = snap(at[0]), snap(at[1])
        x, placed = x0, []
        for c in caps:
            kw = dict(c)
            value, rating = kw.pop('value'), kw.pop('rating')
            kw.setdefault('field_side', 'right')
            p = self.capacitor((x, y), value, rating, **kw)
            placed.append(p)
            if pitch:
                x = snap(x + pitch)
                continue
            right = max([b[2] for _, _, b in self.fields_shown(p.node)] + [p.box[2]])
            # the next body's left edge one grid step clear of these fields
            need = right + GRID + (x - p.box[0])
            x = snap(x0 + math.ceil((need - x0) / (2 * GRID) - 1e-6) * 2 * GRID)
        ends = [sorted(p.pins.values(), key=lambda q: q[1]) for p in placed]
        tops, bots = [e[0] for e in ends], [e[-1] for e in ends]
        if len(placed) > 1:
            self.wire(tops[0], tops[-1])
            if ground == 'wire':
                self.wire(bots[0], bots[-1])
        self.rail(rail, tops[0])
        for b in bots if ground == 'each' else bots[:1]:
            self.gnd(b, gnd)
        return placed

    def pin_alternates(self, sym, unit, old, given):
        """{pin number: alternate} for a symbol being placed: the old symbol's (same
        lib_id) overridden by `given` ({number or unique name: alternate}), each checked
        against the alternates the library pin lists."""
        lib = {}                                  # number: (name, [alternates])
        for u in units_of(sym, unit):
            for p in find_all(u, 'pin'):
                lib[str(find(p, 'number')[1])] = (str(find(p, 'name')[1]),
                                                  [str(a[1]) for a in find_all(p, 'alternate')])
        out = {}
        for p in find_all(old or [], 'pin'):
            a = find(p, 'alternate')
            if a and str(p[1]) in lib:
                out[str(p[1])] = str(a[1])
        for key, name in (given or {}).items():
            key = str(key)
            nums = [key] if key in lib else [n for n, (nm, _) in lib.items() if nm == key]
            if len(nums) != 1:
                raise KeyError(f'{sym[1]}: pin {key!r} '
                               + ('is not unique' if nums else 'not found'))
            num = nums[0]
            if name is None or name == lib[num][0]:
                out.pop(num, None)                # back to the pin's own name
                continue
            if name not in lib[num][1]:
                raise ValueError(f'{sym[1]} pin {key} ({lib[num][0]}): no alternate {name!r}; '
                                 f'it has {", ".join(lib[num][1]) or "none"}')
            out[num] = name
        return out

    def move(self, ref, at, rot=None, mirror=KEEP, unit=None, field_side=None,
             field_at=None):
        """Move a symbol already on the sheet, keeping its UUID, its references (one per
        copy) and its fields; rot / mirror default to what it has.  Its visible fields
        are laid out again (field_side / field_at as in place()).  Wires are not moved."""
        node = self.symbol(ref, unit).node
        at_node = find(node, 'at')
        old_x, old_y = at_node[1], at_node[2]
        rot = (at_node[3] if len(at_node) > 3 else 0) if rot is None else int(rot) % 360
        x0, y0 = snap(at[0]), snap(at[1])
        node[node.index(at_node)] = S('at', x0, y0, rot)
        if mirror is not KEEP:
            old = find(node, 'mirror')
            if old:
                node.remove(old)
            if mirror:
                node.insert(node.index(find(node, 'at')) + 1, S('mirror', Sym(mirror)))
        angle = 90 if rot % 180 == 90 else 0
        visible = []
        for p in find_all(node, 'property'):
            a = find(p, 'at')
            p[p.index(a)] = S('at', snap(a[1] - old_x + x0), snap(a[2] - old_y + y0), angle)
            if not hidden(p) and str(p[2]):     # an empty field shows nothing: no line for it
                visible.append(p[1])
        self.changed = True
        placed = self.placed(node)
        self.lay_fields(placed, visible, field_side, field_at)
        return placed

    def set_fields(self, ref, fields, show=(), unit=None, field_side=None, field_at=None):
        """Set fields of a symbol already on the sheet ({name: text}, a new one added),
        keeping where it is, its UUID and its references.  Fields named in `show` are made
        visible (the others keep theirs; a new one is hidden); when that shows a field, the
        visible fields are laid out again (field_side / field_at as in place())."""
        targets = [p.node for p in self.symbols(ref) if unit is None or p.unit == unit]
        if not targets:
            raise KeyError(f'{ref} not found on {self.file}')
        placed = None
        for node in targets:
            for name, text in fields.items():
                put_field(node, name, text)
            shown = False
            for name in show:
                p = prop(node, name)
                if p is None:
                    raise KeyError(f'{ref} has no field {name!r}')
                if hidden(p):
                    unhide(p)
                    shown = True
            self.changed = True
            placed = self.placed(node)
            if shown or field_side or field_at:
                visible = [p[1] for p in find_all(node, 'property')
                           if not hidden(p) and str(p[2])]
                self.lay_fields(placed, visible, field_side, field_at)
        return placed

    def lay_fields(self, placed, visible, field_side=None, field_at=None):
        """Put the visible fields of a placed symbol beside its body: on field_side, at
        field_at, or (the rest) where save() finds them clear of other parts."""
        node = placed.node
        # the latest layout wins: a part placed with its fields left to save() and then
        # moved, or given field_at, is not laid out again over what was set here
        self.autofields = [a for a in self.autofields if a[0] is not node]
        auto = [k for k in visible if not (field_at and k in field_at)]
        x0, y0 = find(node, 'at')[1:3]
        for name, (x, y) in (field_at or {}).items():
            if name in visible:
                self.set_field(node, name, snap(x), snap(y), None)
        if not auto:
            return
        box, sides = placed.box, set(placed.sides.values())
        if field_side in ('left', 'right') and placed.pins:
            # centred on the pins' span: a body drawn off centre (a polarised capacitor's
            # + mark) would push the stack onto the wire at a pin
            ys = [y for _, y in placed.pins.values()] + [box[1], box[3]]
            mid = (min(ys) + max(ys)) / 2 - (box[1] + box[3]) / 2
            box = (box[0], box[1] + mid, box[2], box[3] + mid)
        spots = side_spots(box, field_side, len(auto)) if field_side else \
            field_spots(box, sides, len(auto), bool(find(self.lib_of(node), 'power')))
        for name, spot in zip(auto, spots):
            self.set_field(node, name, *spot)
        if not field_side:
            self.autofields.append((node, auto))

    def set_field(self, node, name, x, y, just):
        """Put a field at (x, y) with left / right / centred justification; the stored
        justification accounts for the symbol's rotation and mirror."""
        at = find(node, 'at')
        rot = at[3] if len(at) > 3 else 0
        mirror = str(find(node, 'mirror')[1]) if find(node, 'mirror') else None
        if just and flips_justify(rot, mirror):
            just = {'left': 'right', 'right': 'left'}[just]
        p = prop(node, name)
        a = find(p, 'at')
        p[p.index(a)] = S('at', snap(x), snap(y), *a[3:])
        e = find(p, 'effects')
        if e is None:
            p.append(effects(justify=just))
            return
        j = find(e, 'justify')
        if j:
            e.remove(j)
        if just:
            e.insert(2 if len(e) > 1 else 1, S('justify', Sym(just)))

    def fields_shown(self, node):
        """[(name, text, box)] of the visible fields of a symbol node."""
        out = []
        for p in find_all(node, 'property'):
            if hidden(p) or not p[2]:
                continue
            a, j = find(p, 'at'), find(find(p, 'effects') or [], 'justify')
            just = next((str(x) for x in (j or [])[1:] if str(x) in ('left', 'right')), None)
            rot = find(node, 'at')[3] if len(find(node, 'at')) > 3 else 0
            mirror = str(find(node, 'mirror')[1]) if find(node, 'mirror') else None
            if just and flips_justify(rot, mirror):
                just = {'left': 'right', 'right': 'left'}[just]
            out.append((p[1], str(p[2]), text_box(a[1], a[2], str(p[2]), just)))
        return out

    def field_boxes(self, node):
        """Boxes of the visible fields of a symbol node."""
        return [b for _, _, b in self.fields_shown(node)]

    def place_fields(self):
        """Lay out the fields placed without field_side / field_at: each symbol takes the
        candidate layout that overlaps other parts, fields and wires least."""
        parts = self.symbols()
        obstacles = []                    # (owner node id or None, box, is a field)
        for p in parts:
            pts, m = [*p.pins.values(), p.box[:2], p.box[2:]], FONT / 2   # body, pins
            xs, ys = [x for x, _ in pts], [y for _, y in pts]
            obstacles.append((id(p.node), (min(xs) - m, min(ys) - m, max(xs) + m,
                                           max(ys) + m), False))
            obstacles += [(id(p.node), b, True) for b in self.field_boxes(p.node)]
        for w in find_all(self.tree, 'wire'):
            (_, x1, y1), (_, x2, y2) = find_all(find(w, 'pts'), 'xy')[:2]
            obstacles.append((None, (min(x1, x2) - 0.1, min(y1, y2) - 0.1,
                                     max(x1, x2) + 0.1, max(y1, y2) + 0.1), False))
        obstacles += [(None, b, False) for b in self.text_boxes()]
        by_node = {id(p.node): p for p in parts}
        is_power = lambda n: bool(find(self.lib_of(n) or [], 'power'))
        # power symbols first: their text has one place to go, the parts' fields move
        for node, names in sorted(self.autofields, key=lambda a: not is_power(a[0])):
            p = by_node.get(id(node))
            if p is None:
                continue
            power = is_power(node)
            obstacles = [o for o in obstacles if not (o[0] == id(node) and o[2])]
            texts = [str(prop(node, k)[2]) for k in names]
            best = None
            for spots in field_layouts(p.box, set(p.sides.values()), len(names), power):
                boxes = [text_box(x, y, t, j) for (x, y, j), t in zip(spots, texts)]
                score = sum(overlap(b, o) for b in boxes for k, o, _ in obstacles
                            if k != id(node))
                if best is None or score < best[0] - 1e-9:
                    best = (score, spots, boxes)
            for name, spot in zip(names, best[1]):
                self.set_field(node, name, *spot)
            obstacles += [(id(node), b, True) for b in best[2]]
        self.autofields = []

    def texts(self):
        """[(description, box)] of the labels and notes on the sheet, boxes approximate,
        at each one's own text size (a section title is twice a note's)."""
        out = []
        for kind in ('label', 'global_label', 'hierarchical_label', 'text'):
            for n in find_all(self.tree, kind):
                at = find(n, 'at')
                x, y, rot = at[1], at[2], (at[3] if len(at) > 3 else 0) % 360
                lines = str(n[1]).splitlines() or ['']
                size = font_size(n)
                w = max(text_width(x, size) for x in lines) + (size * 1.5 if kind[0] in 'gh'
                                                                else 0.3)
                h = size * 1.6 * len(lines)
                what = f'note "{lines[0][:30]}"' if kind == 'text' else \
                    f'{kind.replace("_", " ")} {lines[0]}'
                if kind == 'text':
                    out.append((what, (x, y, x + w, y + h)))
                    continue
                lo, hi = (-h, 0) if kind == 'label' else (-h / 2, h / 2)   # beside the wire
                out.append((what, {0: (x, y + lo, x + w, y + hi),
                                   180: (x - w, y + lo, x, y + hi),
                                   90: (x + lo, y - w, x + hi, y),
                                   270: (x + lo, y, x + hi, y + w)}.get(rot, (x, y, x, y))))
        return out

    def text_boxes(self):
        """Approximate boxes of the labels and notes on the sheet."""
        return [b for _, b in self.texts()]

    def notes(self):
        """[(text, box)] of the notes on the sheet: its texts but the bold ones (section
        titles), boxes approximate."""
        out = []
        for n in find_all(self.tree, 'text'):
            if 'bold' in str(find(n, 'effects')):
                continue
            x, y = find(n, 'at')[1:3]
            lines = str(n[1]).splitlines() or ['']
            size = font_size(n)
            w = max(text_width(t, size) for t in lines)
            out.append((str(n[1]), (x, y, x + w, y + size * 1.6 * len(lines))))
        return out

    def page(self):
        """(w, h) of the paper in mm, from its (paper ...) size and orientation."""
        p = find(self.tree, 'paper') or ['paper', 'A4']
        if str(p[1]) == 'User':
            return float(p[2]), float(p[3])
        w, h = PAPER.get(str(p[1]), PAPER['A4'])
        return (h, w) if 'portrait' in map(str, p[2:]) else (w, h)

    def set_page(self, paper=None, title=None, portrait=False, **fields):
        """The paper size ('A4', 'A3' ... as in PAPER; portrait=True turns it) and the
        title block: title, and date, rev, company or comment1..comment9 as fields.
        Fields not given keep their value."""
        if paper:
            if paper not in PAPER:
                raise ValueError(f'paper {paper!r}: one of {", ".join(PAPER)}')
            node = find(self.tree, 'paper')
            new = S('paper', paper, *([Sym('portrait')] if portrait else []))
            if node is None:
                self.tree.insert(next(i for i, x in enumerate(self.tree)
                                      if isinstance(x, list) and str(x[0]) == 'uuid') + 1, new)
            else:
                node[:] = new
        keys = ('title', 'date', 'rev', 'company')
        bad = [k for k in fields if k not in keys and not re.fullmatch(r'comment[1-9]', k)]
        if bad:
            raise ValueError(f'title block fields {bad}: title, date, rev, company, comment1..9')
        if title is not None:
            fields['title'] = title
        if not fields:
            return
        tb = find(self.tree, 'title_block')
        if tb is None:
            tb = S('title_block')
            self.tree.insert(self.tree.index(find(self.tree, 'paper')) + 1, tb)
        for k, v in fields.items():
            key = ('comment', int(k[7:])) if k.startswith('comment') else (k,)
            old = next((n for n in tb[1:] if isinstance(n, list) and
                        tuple(n[:len(key)]) == (Sym(key[0]), *key[1:])), None)
            if old is None:
                tb.append(S(*key, v))
            else:
                old[len(key)] = v
        order = (*keys, 'comment')                      # as KiCad writes them
        tb[1:] = sorted(tb[1:], key=lambda n: (order.index(n[0]),
                                               n[1] if n[0] == 'comment' else 0))

    def drawing_area(self):
        """(l, t, r, b) inside the drawing sheet's frame, and the title block's (l, t, r, b)
        in its bottom-right corner: everything drawn stays inside the first and out of the
        second, BORDER_GAP clear of both (rule S2)."""
        w, h = self.page()
        g = BORDER_GAP
        area = (FRAME + g, FRAME + g, w - FRAME - g, h - FRAME - g)
        title = (w - FRAME - TITLE_BLOCK[0] - g, h - FRAME - TITLE_BLOCK[1] - g, w, h)
        return area, title

    def border_problems(self, parts=None, segs=None):
        """[(severity, message)] for what is drawn on or past the drawing sheet's frame or
        on its title block (rule S2).  Text boxes are estimates: text findings are
        warnings."""
        (l, t, r, b), title = self.drawing_area()
        parts = self.symbols() if parts is None else parts
        items = []                          # (severity, what, box)
        for p in parts:
            name = p.ref or p.lib_id
            items.append(('error', name, pin_box(p)))
            items += [('warning', f'{name} {k}', shrink(bx, 0.1))
                      for k, _, bx in self.fields_shown(p.node)]
        if segs is None:
            segs = [tuple(tuple(q[1:3]) for q in find_all(find(w, 'pts'), 'xy')[:2])
                    for w in find_all(self.tree, 'wire')]
        for a, c in segs:
            items.append(('error', f'wire {xy(a)}-{xy(c)}', (min(a[0], c[0]), min(a[1], c[1]),
                                                              max(a[0], c[0]), max(a[1], c[1]))))
        items += [('warning', what, shrink(bx, 0.1)) for what, bx in self.texts()]
        for n in find_all(self.tree, 'rectangle'):
            (x1, y1), (x2, y2) = find(n, 'start')[1:3], find(n, 'end')[1:3]
            items.append(('error', f'frame at {xy((min(x1, x2), min(y1, y2)))}',
                          (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))))
        for n in find_all(self.tree, 'sheet'):
            (x, y), (w, h) = find(n, 'at')[1:3], find(n, 'size')[1:3]
            name = (prop(n, 'Sheetname') or [0, 0, ''])[2]
            items.append(('error', f'sheet {name}'.strip(), (x, y - FONT * 1.6, x + w,
                                                               y + h + FONT * 1.6)))
        out = []
        for sev, what, bx in items:
            if bx[0] < l - 1e-6 or bx[1] < t - 1e-6 or bx[2] > r + 1e-6 or bx[3] > b + 1e-6:
                out.append((sev, f'{what} is on or past the sheet border: keep it '
                            f'{BORDER_GAP} mm inside the frame'))
            elif bx[0] < title[2] and bx[2] > title[0] and bx[1] < title[3] \
                    and bx[3] > title[1]:           # a wire is a box of no width
                out.append((sev, f'{what} is on the title block: keep it {BORDER_GAP} mm '
                            'clear of it'))
        return out

    def drawing_problems(self, junctions=True):
        """[(severity, message)] for what makes the sheet hard to read (rule S2): wires
        that are diagonal or lie on each other, labels where a wire belongs
        (label_problems), points off the 1.27 mm grid, missing junctions, parts on top of
        each other, wires through a part, text on text, on a
        part or under a wire, a part, field or label across a section's frame, and
        anything on the sheet border or title block.
        Text boxes are estimates, so text findings are warnings.  junctions=False leaves
        out the missing junctions, for a generator that checks before save() adds them."""
        out = []
        segs = []
        for w in find_all(self.tree, 'wire'):
            (_, x1, y1), (_, x2, y2) = find_all(find(w, 'pts'), 'xy')[:2]
            segs.append(((snap(x1), snap(y1)), (snap(x2), snap(y2))))
        parts = self.symbols()

        def name(p):
            if p.ref.startswith('#'):
                return f'{(prop(p.node, "Value") or [0, 0, p.lib_id])[2]} symbol {p.ref}'
            return p.ref or p.lib_id

        def wire(s):
            return f'wire {xy(s[0])}-{xy(s[1])}'

        for s in segs:
            if s[0][0] != s[1][0] and s[0][1] != s[1][1]:
                out.append(('error', f'{wire(s)} is diagonal: draw it horizontal and '
                            'vertical, with a corner point'))
        stacked = set()                     # ends of wires on each other: reported once
        for i, a in enumerate(segs):
            for b in segs[i + 1:]:
                for k in (0, 1):            # both on one vertical (k=0) / horizontal line
                    if not (a[0][k] == a[1][k] == b[0][k] == b[1][k]):
                        continue
                    o = 1 - k
                    lo = max(min(a[0][o], a[1][o]), min(b[0][o], b[1][o]))
                    hi = min(max(a[0][o], a[1][o]), max(b[0][o], b[1][o]))
                    if hi - lo > 1e-6:
                        out.append(('error', f'{wire(a)} and {wire(b)} lie on each other'))
                        stacked.update(a + b)
                    break
        off = [f'{name(p)} at {xy(find(p.node, "at")[1:3])}' for p in parts
               if not all(map(on_grid, find(p.node, 'at')[1:3]))]
        off += [f'{wire(s)}' for s in segs if not all(on_grid(v) for q in s for v in q)]
        for kind in ('label', 'global_label', 'hierarchical_label', 'junction', 'no_connect'):
            for n in find_all(self.tree, kind):
                at = find(n, 'at')[1:3]
                if not all(map(on_grid, at)):
                    text = f' {n[1]}' if isinstance(n[1], str) else ''
                    off.append(f'{kind.replace("_", " ")}{text} at {xy(at)}')
        out += [('warning', f'{x} is off the {GRID} mm grid') for x in off]
        for q, on_wire in self.missing_junctions() if junctions else ():
            if q in stacked:
                continue
            if on_wire:
                out.append(('error', f'no junction at {xy(q)}: what ends on the middle of '
                            'the wire there is not connected to it'))
            else:
                out.append(('warning', f'no junction at {xy(q)}, where three or more '
                            'connections meet'))

        bodies = [(p, shrink(p.box, 0.1)) for p in parts]
        # parts lie on each other where their graphics do: the body's box alone would
        # flag an LED's emission arrows, which reach past its pin, over a ground symbol
        drawn = {id(p): [solid(b) for b in p.shapes or [p.box]] for p in parts}
        for i, p in enumerate(parts):
            for q in parts[i + 1:]:
                if overlap(shrink(p.box, -0.05), shrink(q.box, -0.05)) > 0 and \
                        any(overlap(a, b) > 0 for a in drawn[id(p)] for b in drawn[id(q)]):
                    out.append(('error', f'{name(p)} and {name(q)} lie on each other'))
        for p, box in bodies:
            # a wire from one of the part's own pins may still double back across its body;
            # only a pin that ends inside the body (no pin line) excuses its wire
            inside = {q for q in p.pins.values()
                      if box[0] < q[0] < box[2] and box[1] < q[1] < box[3]}
            for s in segs:
                if not (set(s) & inside) and into(*s, box):
                    out.append(('error', f'{wire(s)} runs through {name(p)}'))

        texts = [(id(p.node), f'{name(p)} {k}', b) for p in parts
                 for k, _, b in self.fields_shown(p.node)]
        texts += [(None, what, b) for what, b in self.texts()]
        texts = [(o, what, shrink(b, 0.1)) for o, what, b in texts]

        def covers(a, b):           # a share of the smaller box: text boxes are estimates
            area = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
            return area > 0 and overlap(a, b) > 0.2 * area

        def clash(a, b):            # two texts whose glyphs meet (boxes shrunk 0.1 mm):
            w = min(a[2], b[2]) - max(a[0], b[0])   # half a character across, and lines
            h = min(a[3], b[3]) - max(a[1], b[1])   # under 1 mm apart, however small a share
            return w > 0.4 * FONT and h > 0.1       # of the boxes that is

        def lines_on(a, b):         # two notes sharing a line of text, however long they are
            w = min(a[2], b[2]) - max(a[0], b[0])
            h = min(a[3], b[3]) - max(a[1], b[1])
            return w > 2 * FONT and h > 0.4 * FONT
        for i, (_, what, a) in enumerate(texts):
            for _, other, b in texts[i + 1:]:
                if covers(a, b) or clash(a, b) or what.startswith('note') and \
                        other.startswith('note') and lines_on(a, b):
                    out.append(('warning', f'{what} overlaps {other}'))
            for p, box in bodies:
                if covers(a, box) and texts[i][0] != id(p.node):
                    out.append(('warning', f'{what} lies on {name(p)}'))
            for s in segs:
                if into(*s, a):
                    out.append(('warning', f'{wire(s)} crosses {what}'))
        # a note written inside a section stays inside it: a long bullet runs on past the
        # dashed frame and reads as part of whatever lies beyond it
        notes = [(what, b) for what, b in self.texts() if what.startswith('note')]
        # a part, a field or a label across a section's frame belongs to neither side: the
        # dashed line runs through it (a value sticking out of its IC's section)
        across = [(name(p), shrink(pin_box(p), 0.05)) for p in parts]
        # text a hair from the dashed line reads as cut by it: the boxes are estimates, so
        # pad them rather than shrink them here
        across += [(f'{name(p)} {k}', shrink(b, -0.25)) for p in parts
                   for k, _, b in self.fields_shown(p.node)]
        across += [(what, shrink(b, -0.25)) for what, b in self.texts()
                   if not what.startswith('note')]
        for sec in self.sections():
            l, t, r, b = sec.box
            for what, (x0, y0, x1, y1) in notes:
                if l <= x0 <= r and t <= y0 <= b and (x1 > r or y1 > b):
                    out.append(('warning', f'{what} runs past section "{sec.title}": '
                                'widen the section, or split the line'))
            for what, bx in across:
                if straddles(bx, sec.box):
                    out.append(('warning', f'{what} crosses the frame of section '
                                f'"{sec.title}": move it (or its fields, field_side / '
                                'field_at) inside, or resize the section'))
        return out + self.label_problems() + self.section_problems() + \
            self.border_problems(parts, segs)

    def power(self, lib_id, at, rot=0, value=None):
        """A power symbol (power:GND, power:+3V3, power:PWR_FLAG ...); its #PWR / #FLG
        reference is numbered per copy when the schematic is saved."""
        return self.place(lib_id, at, ref=None, value=value, rot=rot)

    # -------------------------------------------------------------- redrawing
    def clear(self):
        """Remove everything drawn on this sheet (symbols, wires, junctions, labels, notes,
        graphics) to draw it again; the sub-sheet blocks stay.  The removed symbols are
        remembered: see place().  The file's copies of library symbols go too, where the
        library still has the symbol, so a symbol changed in its library is drawn as it is
        now (and ERC reports no lib_symbol_mismatch); a copy with no library stays."""
        keep = []
        for x in self.tree:
            if isinstance(x, list) and x and x[0] in DRAWN:
                if x[0] == 'symbol' and find(x, 'lib_id'):
                    self.cleared.append(x)
                    for r in self.refs_of(x):
                        if r.startswith('#'):
                            self.sch.free_ref(r)
                continue
            keep.append(x)
        self.tree[:] = keep
        libs = find(self.tree, 'lib_symbols')
        if libs:                # copies the libraries still have are taken from them
            def in_library(sym):    # again: a symbol edited since is drawn as it is now
                try:
                    return bool(self.sch.symbol(sym[1]))
                except Exception:
                    return False
            libs[1:] = [x for x in libs[1:] if not (isinstance(x, list) and in_library(x))]
        self.pending, self.autofields = [], []
        self.changed = True

    def prune_lib(self):
        """Drop the lib_symbols no placed symbol uses any more."""
        libs = find(self.tree, 'lib_symbols')
        used = {(find(n, 'lib_name') or find(n, 'lib_id'))[1]
                for n in find_all(self.tree, 'symbol') if find(n, 'lib_id')}
        if libs:
            libs[1:] = [s for s in libs[1:] if not (isinstance(s, list) and s[1] not in used)]

    # -------------------------------------------------------------- connections
    def point(self, p):
        """(x, y) of a point given as (x, y) or as a pin 'U1.5' / 'U1.VIN'."""
        return self.pin(p) if isinstance(p, str) else (snap(p[0]), snap(p[1]))

    def wire(self, *pts):
        """Wire segments through the points in order, each horizontal or vertical: give
        the corner of an L as a point of its own (rule S2).  A point is (x, y), a pin
        ('U1.5'), or a leg from the point before: ('h', x) runs horizontally to x,
        ('v', y) vertically to y.  Returns the last point."""
        out = []
        for p in pts:
            if isinstance(p, tuple) and p and p[0] in ('h', 'v'):
                if not out:
                    raise ValueError(f'wire leg {p} needs a point before it')
                px, py = out[-1]
                out.append((snap(p[1]), py) if p[0] == 'h' else (px, snap(p[1])))
            else:
                out.append(self.point(p))
        pts = [p for i, p in enumerate(out) if i == 0 or p != out[i - 1]]
        for a, b in zip(pts, pts[1:]):
            if a[0] != b[0] and a[1] != b[1]:
                raise ValueError(f'wire {xy(a)}-{xy(b)} is diagonal: add a corner, e.g. '
                                 f'wire({xy(a)}, {xy((b[0], a[1]))}, {xy(b)})')
            self.add(S('wire', S('pts', S('xy', *a), S('xy', *b)),
                       S('stroke', S('width', 0), S('type', Sym('default'))),
                       S('uuid', uid(self.file, 'wire', *a, *b))))
        return pts[-1] if pts else None

    def pin_dir(self, spec):
        """The unit step (dx, dy) pointing out of pin `spec` ('U1.5'), away from the body."""
        ref, key = spec.split('.', 1)
        part = next((p for p in self.symbols(ref) if p.has(key)), None)
        if part is None:
            raise KeyError(f'{spec} on {self.file}: not found')
        return OUT[part.side(key)]

    def stub(self, spec, n=1):
        """A wire n x 2.54 mm straight out of a pin; returns its far end."""
        (x, y), (dx, dy) = self.pin(spec), self.pin_dir(spec)
        return self.wire((x, y), (x + dx * STEP * n, y + dy * STEP * n))

    def rail(self, net, p, down=False):
        """A power symbol (net '+3V3' means power:+3V3) at a point or pin, pointing up
        (down: down, as a ground): on the pin when the pin already points that way; out
        of it one stub when the pin points the other way (the symbol then points along
        the pin); else one stub and one step up (down).  Returns where it stands."""
        lib_id = net if ':' in net else f'power:{net}'
        want = (0, 1) if down else (0, -1)
        at, way = self.point(p), want
        if isinstance(p, str):
            d = self.pin_dir(p)
            if d != want:
                at = self.stub(p)
                if d == (-want[0], -want[1]):
                    way = d
                else:
                    at = self.wire(at, (at[0], at[1] + want[1] * STEP))
        self.power(lib_id, at, rot=self.power_rot(lib_id, way))
        return at

    def power_way(self, lib_id):
        """The way power symbol lib_id points unrotated: (0, -1) up for a rail, (0, 1)
        down for a ground."""
        num, name, px, py, angle = lib_pins(self.lib(lib_id), 1)[0]
        return (0, 1) if pin_side(angle, 0, None) == 'top' else (0, -1)

    def wire_ways(self, at):
        """The ways (dx, dy) wires leave a point: from a wire end, or both ways along a
        wire passing through it."""
        x, y = snap(at[0]), snap(at[1])
        out = set()
        for w in find_all(self.tree, 'wire'):
            (_, x1, y1), (_, x2, y2) = find_all(find(w, 'pts'), 'xy')[:2]
            x1, y1, x2, y2 = snap(x1), snap(y1), snap(x2), snap(y2)
            for (ax, ay), (bx, by) in (((x1, y1), (x2, y2)), ((x2, y2), (x1, y1))):
                on = (ax == bx == x and min(ay, by) <= y <= max(ay, by)) or \
                     (ay == by == y and min(ax, bx) <= x <= max(ax, bx))
                if on and (bx, by) != (x, y):
                    out.add(((bx > x) - (bx < x), (by > y) - (by < y)))
        return out

    def free_way(self, at, *prefer):
        """The first of `prefer`, then of the other ways, that no wire leaves `at` by
        (where a power symbol or label at that point can point without lying on a wire);
        the first preference when every way is taken."""
        taken = self.wire_ways(at)
        ways = list(dict.fromkeys([*prefer, (0, -1), (0, 1), (1, 0), (-1, 0)]))
        return next((w for w in ways if w not in taken), ways[0])

    def power_rot(self, lib_id, way):
        """The rotation that points power symbol lib_id's body the way (dx, dy) from its
        pin: a rail's arrow up is 0, a ground's bars down is 0."""
        num, name, px, py, angle = lib_pins(self.lib(lib_id), 1)[0]
        need = {(0, -1): 'bottom', (0, 1): 'top', (-1, 0): 'right', (1, 0): 'left'}[way]
        return next(r for r in (0, 90, 180, 270) if pin_side(angle, r, None) == need)

    def gnd(self, p, net='GND'):
        """A ground symbol under a point or pin (see rail())."""
        return self.rail(net, p, down=True)

    def pin_label(self, name, spec, kind='label', n=1, shape='passive'):
        """A label (kind as in label()) on a stub n x 2.54 mm out of a pin (n=0: on the
        pin), reading away from the body.  Returns the label's point."""
        end = self.stub(spec, n) if n else self.pin(spec)
        self.label(name, end, rot=LABEL_ROT[self.pin_dir(spec)], kind=kind, shape=shape)
        return end

    def junction(self, at):
        x, y = snap(at[0]), snap(at[1])
        if (x, y) in self.points('junction'):
            return
        self.add(S('junction', S('at', x, y), S('diameter', 0), S('color', 0, 0, 0, 0),
                   S('uuid', uid(self.file, 'junction', x, y))))

    def points(self, kind):
        return {(snap(find(n, 'at')[1]), snap(find(n, 'at')[2]))
                for n in find_all(self.tree, kind)}

    def missing_junctions(self):
        """[(point, on_wire)] where three or more connections meet without a junction: wire
        ends, pins (one per part however many it stacks there), sheet pins, and a wire
        passing through (which counts twice).  on_wire:
        the point lies on the middle of a wire, which KiCad doesn't connect without one."""
        segs = []
        for w in find_all(self.tree, 'wire'):
            (_, x1, y1), (_, x2, y2) = find_all(find(w, 'pts'), 'xy')[:2]
            segs.append(((snap(x1), snap(y1)), (snap(x2), snap(y2))))
        ends = Counter(p for s in segs for p in s)
        # a part's pins stacked on one point (a FET's three source pins) are one connection
        pins = Counter(xy for p in self.symbols() for xy in set(p.pins.values()))
        for b in find_all(self.tree, 'sheet'):
            for sp in find_all(b, 'pin'):
                pins[(snap(find(sp, 'at')[1]), snap(find(sp, 'at')[2]))] += 1

        def through(q, a, b):
            (x, y), (x1, y1), (x2, y2) = q, a, b
            if abs((x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)) > 1e-6:
                return False
            d = (x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)
            return 1e-6 < d < (x2 - x1) ** 2 + (y2 - y1) ** 2 - 1e-6
        have = self.points('junction') | self.points('no_connect')
        out = []
        for q in sorted(set(ends) | set(pins)):
            mid = sum(through(q, a, b) for a, b in segs)
            if q in have or not (ends[q] or mid):
                continue
            if ends[q] + pins[q] + 2 * mid >= 3:
                out.append((q, bool(mid)))
        return out

    def add_junctions(self):
        """Junctions where three or more connections meet (missing_junctions).  Returns the
        points added."""
        added = [q for q, _ in self.missing_junctions()]
        for q in added:
            self.junction(q)
        return added

    def no_connect(self, at):
        x, y = snap(at[0]), snap(at[1])
        self.add(S('no_connect', S('at', x, y), S('uuid', uid(self.file, 'nc', x, y))))

    def label(self, text, at, rot=0, kind='label', shape='passive'):
        """A net label; kind 'hierarchical' (matching a sheet pin on the block in the
        parent: how sub-sheets link, rule S2) or 'global' (only for a net on three or more
        sheets) with a shape: input, output, bidirectional, tri_state or passive."""
        x, y = snap(at[0]), snap(at[1])
        self.add(label_node(text, x, y, rot, kind, shape, uid(self.file, kind, text, x, y)))

    def relabel(self, name, kind='global', shape='passive', lib_id=None):
        """Turn every label named `name` on this sheet (local, global or hierarchical)
        into one of `kind`: 'label', 'global', 'hierarchical' (with `shape`) or 'power',
        a power symbol of lib_id (default power:<name>; a stock one renamed by its Value
        when the names differ, rule S1) pointing the way the label read.  Labels keep
        their place and UUID.  For the label kinds, power symbols of net `name` become
        labels too, at their pin and reading the way the symbol pointed (a net that is no
        longer a rail, e.g. a switched return).  Returns how many were changed (rule S2:
        signals between sheets as hierarchical labels, rails as power symbols)."""
        kinds = ('label', 'global_label', 'hierarchical_label')
        nodes = [n for n in self.tree if isinstance(n, list) and n and n[0] in kinds
                 and n[1] == name]
        for n in nodes:
            at, i = find(n, 'at'), self.tree.index(n)
            x, y, rot = at[1], at[2], int(at[3] if len(at) > 3 else 0) % 360
            if kind == 'power':
                self.tree.pop(i)
                lib = lib_id or f'power:{name}'
                way = {0: (1, 0), 90: (0, -1), 180: (-1, 0), 270: (0, 1)}[rot]
                # a label on a wire reads along it: point the symbol off the wire
                way = self.free_way((x, y), way, self.power_way(lib))
                self.power(lib, (x, y), rot=self.power_rot(lib, way),
                           value=name if lib.split(':', 1)[1] != name else None)
            else:
                self.tree[i] = label_node(name, x, y, rot, kind, shape, find(n, 'uuid')[1])
        powers = [] if kind == 'power' else [
            n for n in find_all(self.tree, 'symbol') if find(n, 'lib_id')
            and find(self.lib(find(n, 'lib_id')[1]), 'power') is not None
            and (prop(n, 'Value') or [0, 0, ''])[2] == name]
        for n in powers:
            p = self.placed(n)
            num = next(iter(p.pins))
            (x, y), side = p.pins[num], p.sides[num]
            way = {'top': (0, 1), 'bottom': (0, -1), 'left': (1, 0), 'right': (-1, 0)}[side]
            for r in self.refs_of(n):
                if r.startswith('#'):
                    self.sch.free_ref(r)
            self.tree[self.tree.index(n)] = label_node(
                name, x, y, LABEL_ROT[way], kind, shape, uid(self.file, kind, name, x, y))
        self.changed = self.changed or bool(nodes) or bool(powers)
        return len(nodes) + len(powers)

    def text(self, text, at, size=FONT, bold=False, title=None):
        """A note (a result, what firmware must know: rules S5, S6) with its top-left corner
        at `at`.  A list of lines is written as dot bullet points (one line stays as it
        is), under `title` when given."""
        text = bullets(text, title)
        x, y = snap(at[0]), snap(at[1])
        self.add(S('text', text, S('exclude_from_sim', False), S('at', x, y, 0),
                   effects(justify='left top', size=size, bold=bold),
                   S('uuid', uid(self.file, 'text', text[:40], x, y))))

    def section(self, title, at, size):
        """A dashed, titled frame around a part of the sheet (rule S2): top-left corner at
        `at`, size (w, h), the title (SECTION_TITLE mm bold, rule S5) inside its top-left
        corner: leave about 7.62 mm above the first part for it.  The frame goes out to the
        BLOCK_GRID (5.08 mm) on every side, so it still covers what `at` and `size` did,
        and save() lines the sheet's frames up (align_sections)."""
        x, y = block_snap(at[0], False), block_snap(at[1], False)
        r, b = block_snap(at[0] + size[0], True), block_snap(at[1] + size[1], True)
        self.framed = True
        self.add(S('rectangle', S('start', x, y), S('end', r, b),
                   S('stroke', S('width', SECTION_STROKE), S('type', Sym('dash'))),
                   S('fill', S('type', Sym('none'))),
                   S('uuid', uid(self.file, 'section', title, x, y))))
        self.text(title, (x + STEP, y + STEP), size=SECTION_TITLE, bold=True)

    def sections(self):
        """The sections on this sheet (dashed frames with a bold title in their top-left
        corner), top to bottom, left to right.  The title is the bold text nearest the
        corner within SECTION_TITLE_REACH of it: section() writes it at (+1.27, +1.27), frames
        drawn in KiCad often have it lower, e.g. (+2.54, +5.08)."""
        titles = [(float(find(t, 'at')[1]), float(find(t, 'at')[2]), t)
                  for t in find_all(self.tree, 'text') if 'bold' in str(find(t, 'effects'))]
        out = []
        for r in find_all(self.tree, 'rectangle'):
            if str((find(find(r, 'stroke') or [], 'type') or [0, ''])[1]) != 'dash':
                continue
            x, y = (float(v) for v in find(r, 'start')[1:3])
            near = [(math.hypot(tx - x, ty - y), t) for tx, ty, t in titles
                    if 0 <= tx - x <= SECTION_TITLE_REACH and 0 <= ty - y <= SECTION_TITLE_REACH]
            if near:
                out.append(Section(self, r, min(near, key=lambda d: d[0])[1]))
        return sorted(out, key=lambda c: (c.box[1], c.box[0]))

    def section_named(self, title):
        found = [c for c in self.sections() if c.title == title]
        if not found:
            raise KeyError(f'no section {title!r} on {self.file}')
        return found[0]

    def merge_sections(self, into, *others, title=None):
        """Section `into` (a title) grows to cover `others` too, whose frames and titles
        go; title renames it.  Returns the Section (rule S2: one section per IC with its
        support parts, or per function)."""
        keep = self.section_named(into)
        boxes = [keep.box]
        for t in others:
            c = self.section_named(t)
            boxes.append(c.box)
            c.remove()
        keep.resize((min(b[0] for b in boxes), min(b[1] for b in boxes)),
                    (max(b[2] for b in boxes) - min(b[0] for b in boxes),
                     max(b[3] for b in boxes) - min(b[1] for b in boxes)))
        if title:
            keep.rename(title)
        self.framed = True
        return keep

    def align_sections(self, reach=ALIGN_REACH):
        """Line the section frames up on a grid (rule S2) by growing them, never moving
        or shrinking one, so what is inside stays inside: every edge goes out to the
        BLOCK_GRID; frames side by side whose tops are within `reach` take the highest of
        those tops, and a row of frames with one top takes the row's lowest bottom
        (else the lowest within `reach`); frames over each other take the leftmost of left
        edges within `reach`, and the rightmost of right edges within `reach`.  An edge
        moves only where its frame then takes in no part, field or text it did not hold,
        cuts none, keeps BLOCK_GRID (or the gap it had) from the other frames and stays in
        the drawing area, off the title block.  save() runs it on a sheet that section()
        or merge_sections() drew on.  Returns the sections it changed."""
        secs = self.sections()
        if not secs:
            return []
        parts = self.symbols()
        items = [shrink(pin_box(p), 0.05) for p in parts]
        items += [shrink(b, -0.25) for p in parts for _, _, b in self.fields_shown(p.node)]
        items += [shrink(b, 0.1) for _, b in self.texts()]
        area, title = self.drawing_area()
        boxes = [c.box for c in secs]
        start = list(boxes)

        def grow(i, edge, v):
            old = boxes[i]
            if abs(v - old[edge]) < 1e-6 or (v > old[edge]) != (edge >= 2):
                return False                # only outwards
            new = tuple(v if k == edge else old[k] for k in range(4))
            limit = area[edge]
            if (v < limit - 1e-6) if edge < 2 else (v > limit + 1e-6):
                return False
            if overlap(new, title) > 0 and not overlap(old, title) > 0:
                return False
            for j, o in enumerate(boxes):
                if j != i and separation(new, o) < min(BLOCK_GRID, separation(old, o)) - 1e-6:
                    return False
            for bx in items:
                if straddles(bx, new) and not straddles(bx, old):
                    return False
                if inside(bx, new) and not overlap(bx, old) > 0:
                    return False            # something of the next block taken in
            boxes[i] = new
            return True

        n = len(boxes)
        for i in range(n):
            for edge in range(4):
                grow(i, edge, block_snap(boxes[i][edge], edge >= 2))
        for _ in range(2):
            for i in range(n):
                rows = [j for j in range(n) if side_by_side(boxes[i], boxes[j])]
                cols = [j for j in range(n) if stacked(boxes[i], boxes[j])]
                grow(i, 1, min(boxes[j][1] for j in rows
                               if abs(boxes[j][1] - boxes[i][1]) <= reach))
                grow(i, 0, min(boxes[j][0] for j in cols
                               if abs(boxes[j][0] - boxes[i][0]) <= reach))
            for i in range(n):
                rows = [j for j in range(n) if side_by_side(boxes[i], boxes[j])]
                cols = [j for j in range(n) if stacked(boxes[i], boxes[j])]
                row = [boxes[j][3] for j in rows if abs(boxes[j][1] - boxes[i][1]) < 1e-6]
                if not grow(i, 3, max(row)):
                    grow(i, 3, max(boxes[j][3] for j in rows
                                   if abs(boxes[j][3] - boxes[i][3]) <= reach))
                grow(i, 2, max(boxes[j][2] for j in cols
                               if abs(boxes[j][2] - boxes[i][2]) <= reach))
        out = []
        for c, old, new in zip(secs, start, boxes):
            if new != old:
                c.resize(new[:2], (new[2] - new[0], new[3] - new[1]))
                out.append(c)
        return out

    def label_problems(self):
        """[(severity, message)] for labels used where a wire belongs (rule S2): a net
        whose name stands on two or more local or hierarchical labels within one section
        (or, outside the sections, on the sheet).  Parts of one section are wired to each
        other; a label names a net once, or carries it to another section or sheet."""
        secs = self.sections()
        groups = {}
        for kind in ('label', 'hierarchical_label'):
            for n in find_all(self.tree, kind):
                at = tuple(find(n, 'at')[1:3])
                sec = next((c for c in secs if c.contains(at)), None)
                groups.setdefault((n[1], id(sec)), (sec, []))[1].append(at)
        out = []
        for (name, _), (sec, ats) in sorted(groups.items(), key=lambda g: g[0][0]):
            if len(ats) < 2:
                continue
            where = f'section "{sec.title}"' if sec else 'the sheet, outside the sections'
            out.append(('warning', f'label {name} stands {len(ats)} times in {where} '
                        f'({", ".join(xy(a) for a in sorted(ats))}): wire those points to '
                        'each other and keep one label at most, to name the net or carry it '
                        'to another section or sheet'))
        return out

    def section_problems(self):
        """[(severity, message)] for section frames not on a grid (rule S2): an edge off
        the BLOCK_GRID, frames side by side whose tops (or, with one top, bottoms) are
        nearly but not quite level, frames over each other whose left or right edges
        nearly line up, and frames closer than BLOCK_GRID."""
        out = []
        secs = self.sections()
        hint = 'move it (or its contents) so they line up, or set them clearly apart'
        for c in secs:
            off = [v for v in c.box if not on_block_grid(v)]
            if off:
                out.append(('warning', f'section "{c.title}" frame {xy(c.box[:2])}-'
                            f'{xy(c.box[2:])} is off the {BLOCK_GRID} mm block grid: put '
                            'its corners on it (Sheet.section does)'))
        for i, a in enumerate(secs):
            for b in secs[i + 1:]:
                pa, pb = a.box, b.box
                d = separation(pa, pb)
                if -1e-6 < d < BLOCK_GRID - 1e-6:
                    out.append(('warning', f'sections "{a.title}" and "{b.title}" are '
                                f'{d:g} mm apart: keep {BLOCK_GRID} mm between frames'))
                edges = []
                if side_by_side(pa, pb):
                    edges += [('tops', 1)]
                    if abs(pa[1] - pb[1]) < 1e-6:
                        edges += [('bottoms', 3)]
                if stacked(pa, pb):
                    edges += [('left edges', 0), ('right edges', 2)]
                for what, k in edges:
                    gap = abs(pa[k] - pb[k])
                    if 1e-6 < gap <= ALIGN_REACH:
                        out.append(('warning', f'sections "{a.title}" and "{b.title}": '
                                    f'{what} {gap:g} mm apart, not lined up: {hint}'))
        return out

    # -------------------------------------------------------------- hierarchy
    def sheet(self, name, file, at, size, pins=()):
        """A sub-sheet block named `name` for `file` (relative to the root's folder);
        returns that file's Sheet.  Use the same file again for another copy.  Rule S2
        links every sub-sheet in its parent through its pins: name, (name, shape),
        (name, shape, side) or (name, shape, side, y): side 'left'
        (default) or 'right' edge, y the pin's height on the sheet (default: 2.54 mm
        below the edge's previous pin, the first 2.54 mm below the top).  A shape of None
        (or none given) is the direction of the hierarchical label of that name in `file`,
        read on save so the label may be drawn after the block; passive when there is none.
        Wire the root straight across by giving facing pins the same y.  Their positions
        are in self.sheet_pins[name].  A block of that name already here is moved and
        resized instead, keeping its copies."""
        x, y = snap(at[0]), snap(at[1])
        w, h = size
        bid = uid(self.file, 'sheet', name)
        file = os.path.normpath(file)
        # KiCad reads a Sheetfile from the folder of the sheet that names it (sheet_file)
        near = os.path.relpath(file, os.path.dirname(self.file) or '.').replace(os.sep, '/')
        old = next((b for b in find_all(self.tree, 'sheet')
                    if (prop(b, 'Sheetname') or [0, 0, ''])[2] == name), None)
        if old is not None and sheet_file(self.file, prop(old, 'Sheetfile')[2]) != file:
            raise ValueError(f'sheet {name} on {self.file} is {prop(old, "Sheetfile")[2]}, '
                             f'not {near}')
        child = self.sch.files.get(file) or self.sch.load_file(file)
        block = S('sheet', S('at', x, y), S('size', w, h), S('exclude_from_sim', False),
                  S('in_bom', True), S('on_board', True), S('dnp', False),
                  S('fields_autoplaced', True),
                  S('stroke', S('width', 0.1524), S('type', Sym('solid'))),
                  S('fill', S('color', 0, 0, 0, 0.0)),
                  S('uuid', find(old, 'uuid')[1] if old else bid),
                  field_node('Sheetname', name, S('at', x, snap(y - 0.7116), 0),
                             effects(justify='left bottom')),
                  field_node('Sheetfile', near, S('at', x, snap(y + h + 0.5846), 0),
                             effects(justify='left top')))
        self.sheet_pins[name] = {}
        last = {'left': y, 'right': y}
        for p in pins:
            p = (p,) if isinstance(p, str) else tuple(p)
            pname, shape, side, py = p + (None, 'left', None)[len(p) - 1:]
            if side not in last:
                raise ValueError(f'sheet pin {pname}: side {side!r}, left or right')
            py = snap(last[side] + 2.54 if py is None else py)
            if not y < py < y + h:
                raise ValueError(f'sheet pin {pname} at y {py} is off the block {name} '
                                 f'({y} to {snap(y + h)})')
            last[side] = py
            px, angle = (x, 180) if side == 'left' else (snap(x + w), 0)
            node = S('pin', pname, Sym(shape or 'passive'), S('at', px, py, angle),
                     S('uuid', uid(bid, 'pin', pname)), effects(justify=side))
            block.append(node)
            if shape is None:
                self.label_shaped.append((node, child))
            self.sheet_pins[name][pname] = (px, py)
        if old is not None:
            if find(old, 'instances'):
                block.append(find(old, 'instances'))
            self.tree[self.tree.index(old)] = block
            self.new_blocks = [block if b is old else b for b in self.new_blocks]
            self.changed = True
            return child
        self.add(block)
        self.new_blocks.append(block)
        self.add_block(name, bid, child)
        return child

    def label_shapes(self):
        """{name: shape} of this sheet's hierarchical labels (input, output, ...): the
        direction each signal takes, seen from this sheet."""
        return {str(n[1]): str(find(n, 'shape')[1])
                for n in find_all(self.tree, 'hierarchical_label') if find(n, 'shape')}

    def block_pins(self):
        """[(block name, file, pin name, shape, (x, y))] of the sheet blocks drawn here, the
        file as in Schematic.files."""
        out = []
        for b in find_all(self.tree, 'sheet'):
            name = str((prop(b, 'Sheetname') or [0, 0, '?'])[2])
            file = sheet_file(self.file, str((prop(b, 'Sheetfile') or [0, 0, ''])[2]))
            for p in find_all(b, 'pin'):
                at = find(p, 'at')
                out.append((name, file, str(p[1]), str(p[2]), (snap(at[1]), snap(at[2]))))
        return out

    def pin_nets(self):
        """The sheet pins wired to each other on this sheet: [(pins, other)], pins a list of
        block_pins() entries on one net, other the set of what else is on it: 'power' (a
        power symbol), 'part' (a pin of a part), 'label' (a global or hierarchical label: the
        net goes on to another sheet).  Points are joined as joined() says."""
        root, other = self.joined(), {}
        for kind in ('global_label', 'hierarchical_label'):
            for q in self.points(kind):
                other.setdefault(q, set()).add('label')
        for p in self.symbols():
            what = 'power' if p.lib_id.startswith('power:') else 'part'
            for q in set(p.pins.values()):
                other.setdefault(q, set()).add(what)
        nets = {}
        for pin in self.block_pins():
            nets.setdefault(root(pin[4]), []).append(pin)
        kinds = {}
        for q, what in other.items():
            kinds.setdefault(root(q), set()).update(what)
        return [(pins, kinds.get(r, set())) for r, pins in nets.items()]

    def joined(self, touching=False):
        """root(point), the same for all points that this sheet joins: wires at their ends and
        at junctions, a label anywhere along a wire, and local labels of one name.  touching:
        all that may be one net, so also a pin or a wire's end on the middle of a wire (which
        KiCad 11 joins when it opens the file) and the other names that meet on a sheet."""
        parent = {}

        def root(q):
            while parent.setdefault(q, q) != q:
                parent[q] = parent[parent[q]]
                q = parent[q]
            return q

        def join(a, b):
            parent[root(a)] = root(b)

        segs = self.segments('wire')
        for a, b in segs:
            join(a, b)
        named, along = {}, set(self.points('junction'))
        for kind in ('label', 'global_label', 'hierarchical_label'):
            for n in find_all(self.tree, kind):
                q = (snap(find(n, 'at')[1]), snap(find(n, 'at')[2]))
                along.add(q)
                if kind == 'label' or touching:
                    named.setdefault((str(n[1]), kind == 'global_label'), []).append(q)
        if touching:
            along |= {q for s in segs for q in s}
            for p in self.symbols():
                along |= set(p.pins.values())
                if self.is_power(p.node):
                    name = str((prop(p.node, 'Value') or [0, 0, ''])[2])
                    named.setdefault((name, True), []).extend(p.pins.values())
        for q in along:
            for a, b in segs:
                if on_segment(q, a, b):
                    join(q, a)
        for qs in named.values():
            for q in qs[1:]:
                join(q, qs[0])
        return root

    def segments(self, *kinds):
        """[(end, end)] of the wires ('wire') or buses ('bus') on the sheet."""
        return [tuple((snap(q[1]), snap(q[2])) for q in find_all(find(w, 'pts'), 'xy')[:2])
                for kind in kinds for w in find_all(self.tree, kind)]

    def is_power(self, node):
        """Whether a placed symbol names a net (a rail or a ground, not a PWR_FLAG)."""
        return find(self.lib_of(node) or [], 'power') is not None and \
            find(node, 'lib_id')[1].rpartition(':')[2] != 'PWR_FLAG'

    # -------------------------------------------------------------- finding free places
    def contacts(self):
        """Every point where something on the sheet connects, or says that it doesn't: pins,
        sheet pins, ends of wires, buses and bus entries, junctions, labels, no-connects."""
        out = {q for p in self.symbols() for q in p.pins.values()}
        out |= {pin[4] for pin in self.block_pins()}
        out |= {q for s in self.segments('wire', 'bus') for q in s}
        for kind in ('junction', 'no_connect', 'label', 'global_label', 'hierarchical_label',
                     'netclass_flag', 'directive_label', 'bus_entry'):
            out |= self.points(kind)
        for n in find_all(self.tree, 'bus_entry'):
            (x, y), (w, h) = find(n, 'at')[1:3], find(n, 'size')[1:3]
            out.add((snap(x + w), snap(y + h)))
        return out

    def bodies(self):
        """Boxes that no wire runs through: the parts with their pins, the sheet blocks and the
        title block."""
        out = [pin_box(p) for p in self.symbols()] + [self.drawing_area()[1]]
        for n in find_all(self.tree, 'sheet'):
            (x, y), (w, h) = find(n, 'at')[1:3], find(n, 'size')[1:3]
            out.append((x, y, x + w, y + h))
        return out

    def written(self):
        """Boxes of the texts on the sheet: fields, labels and notes."""
        return self.text_boxes() + [b for p in self.symbols() for b in self.field_boxes(p.node)]

    def drawn(self):
        """(contacts, wires and buses, bodies), as is_clear() takes them."""
        return self.contacts(), self.segments('wire', 'bus'), self.bodies()

    def is_clear(self, path, ends, drawn=None):
        """Whether a wire along `path` (points, each leg horizontal or vertical) would connect
        to nothing but what is at its `ends`, and run through no part."""
        contacts, segs, bodies = drawn or self.drawn()
        area = self.drawing_area()[0]
        legs = list(zip(path, path[1:]))
        return all(inside((*q, *q), area) for q in path) and not (
            any(on_segment(q, a, b) for q in contacts - set(ends) for a, b in legs)
            or any(on_segment(q, a, b) for q in ends for a, b in legs if q not in (a, b))
            or any(into(a, b, x) for x in bodies for a, b in legs)
            or any(lie_on(leg, s) for leg in legs for s in segs)
            or any(on_segment(q, *s) for q in path if q not in ends for s in segs))

    def route(self, a, b, reach=25.4):
        """The shortest path of at most three legs from point a to b that is_clear(), or None;
        `reach`: how far it may go around, mm."""
        def lines(i):
            lo, hi = min(a[i], b[i]) - reach, max(a[i], b[i]) + reach
            grid = [snap(k * GRID) for k in range(math.ceil(lo / GRID), math.floor(hi / GRID) + 1)]
            return dict.fromkeys([a[i], b[i], *grid])
        ways = [(a, (m, a[1]), (m, b[1]), b) for m in lines(0)]
        ways += [(a, (a[0], m), (b[0], m), b) for m in lines(1)]
        texts, drawn, found = self.written(), self.drawn(), []
        for path in filter(None, map(straight, ways)):
            legs = list(zip(path, path[1:]))
            cost = sum(abs(p[0] - q[0]) + abs(p[1] - q[1]) for p, q in legs) + STEP * len(legs) \
                + 2 * STEP * sum(into(p, q, t) for p, q in legs for t in texts)
            found.append((cost, path))
        return next((p for _, p in sorted(found) if self.is_clear(p, (a, b), drawn)), None)

    def rename_sheet(self, old, new):
        """Rename sub-sheet block `old` to `new`, keeping its UUID, so the parts in it (and
        in the sheets under it) keep their references; sheet() then finds it by the new
        name.  Returns the block's Sheet; when there is a block named `new` already and
        none named `old` (renamed on an earlier run), nothing changes."""
        blocks = {(prop(b, 'Sheetname') or [0, 0, ''])[2]: b
                  for b in find_all(self.tree, 'sheet')}
        if new in blocks and old not in blocks:
            return next(c for n, _, c in self.blocks if n == new)
        if old not in blocks or new in blocks:
            raise KeyError(f'sheet {old!r} on {self.file}: ' +
                           (f'{new!r} is taken' if new in blocks else 'not found'))
        prop(blocks[old], 'Sheetname')[2] = new
        i, (_, bid, child) = next((i, b) for i, b in enumerate(self.blocks) if b[0] == old)
        self.blocks[i] = (new, bid, child)
        if old in self.sheet_pins:
            self.sheet_pins[new] = self.sheet_pins.pop(old)
        renames = {f'{k}/{old}' if k else old: f'{k}/{new}' if k else new
                   for k in self.copies}

        def rekey(sheet):
            for key in list(sheet.copies):
                for a, b in renames.items():
                    if key == a or key.startswith(a + '/'):
                        sheet.copies[b + key[len(a):]] = sheet.copies.pop(key)
            for _, _, c in sheet.blocks:
                rekey(c)
        rekey(child)
        self.changed = True
        return child

    # -------------------------------------------------------------- saving
    def settle(self):
        """Complete what was placed since the last save, its instances and automatic fields, and
        leave everything else on the sheet as it is."""
        self.write_instances()
        if self.autofields:
            self.place_fields()
        self.cleared, self.changed, self.framed = [], False, False

    def write_instances(self):
        """Write the instances of the sheet blocks and symbols added since the last save."""
        for block in self.new_blocks:
            block.append(S('instances', S('project', self.sch.project, *[
                S('path', path, S('page', str(self.sch.next_page())))
                for path in self.copies.values()])))
        self.new_blocks = []
        for node, child in self.label_shaped:
            shape = child.label_shapes().get(str(node[1]))
            if shape:
                node[2] = Sym(shape)
        self.label_shaped = []
        for node, ref, unit, kept in self.pending:
            lib_id = find(node, 'lib_id')[1]
            if ref is None and lib_id.startswith('power:'):
                prefix = '#FLG' if lib_id == 'power:PWR_FLAG' else '#PWR'
                refs = {k: (kept or {}).get(k) or self.sch.next_ref(prefix)
                        for k in self.copies}
            elif isinstance(ref, str):
                if len(self.copies) > 1:
                    raise ValueError(f'{self.file} is used {len(self.copies)} times '
                                     f'({", ".join(self.copies)}): give {lib_id} '
                                     'ref={copy: reference}')
                refs = {k: ref for k in self.copies}
            else:
                refs = dict(ref or {})
                missing = [k for k in self.copies if k not in refs]
                if missing:
                    raise ValueError(f'{lib_id} in {self.file}: no reference for '
                                     f'{", ".join(missing)}')
            # the lowest reference, not the first copy in the root's order: stable for
            # a script that finds the part again by it
            prop(node, 'Reference')[2] = min(refs.values(), key=natural)
            node.append(S('instances', S('project', self.sch.project, *[
                S('path', path, S('reference', refs[k]), S('unit', unit))
                for k, path in self.copies.items()])))
        self.pending = []

    def finish(self, junctions=True):
        """write_instances(), and on a sheet drawn on lay out the automatic fields, add the
        missing junctions and drop the library symbols that nothing uses."""
        self.write_instances()
        if self.changed:
            self.place_fields()
            if self.framed:
                self.align_sections()
            if junctions:
                self.add_junctions()
            # also when every cleared symbol was placed again: one drawn with another
            # symbol leaves its old lib_symbols entry unused
            self.prune_lib()
        self.cleared, self.changed, self.framed = [], False, False


def read_text(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def empty_sheet(key):
    return S('kicad_sch', *header(SCHEMATIC_FORMAT), S('uuid', uid('sheet', key)),
             S('paper', 'A4'), S('lib_symbols'))


class Schematic:
    """A root schematic and the sheet files under it, edited together and saved at once."""

    def __init__(self, path, tree, project=None):
        self.path = os.path.abspath(path)
        self.folder = os.path.dirname(self.path)
        self.project = project or os.path.splitext(os.path.basename(path))[0]
        self.files, self.symbols = {}, {}
        self.page, self.refs = 1, {}
        self.root = Sheet(self, os.path.basename(path), tree)
        self.files[self.root.file] = self.root
        self.read(self.root)
        self.root.add_copy('', f'/{self.root.uuid}')

    @classmethod
    def new(cls, path, title=None, project=None):
        """A new, empty root schematic (written on save)."""
        from .project import kicad_sch
        name = os.path.splitext(os.path.basename(path))[0]
        s = cls(path, parse(kicad_sch(name, uid('project', name, 'root'), title or name)),
                project)
        s.root.saved = None
        return s

    @classmethod
    def open(cls, path, project=None):
        """An existing root schematic and every sheet under it."""
        text = read_text(path)
        s = cls(path, parse(text), project)
        s.root.on_disk = text
        return s

    def load_file(self, file):
        path = os.path.join(self.folder, file)
        text = read_text(path) if os.path.exists(path) else None
        self.files[file] = Sheet(self, file, empty_sheet((self.project, file)) if text is None
                                 else parse(text))
        self.files[file].on_disk = text
        if text is None:
            self.files[file].saved = None
        self.read(self.files[file])
        return self.files[file]

    def read(self, sheet):
        """Pages, power references and the sub-sheets already in a file."""
        for s in find_all(sheet.tree, 'symbol'):
            for p in find_all(s, 'property'):
                if p[1] == 'Reference':
                    self.seen_ref(p[2])
            for r in instance_refs(s).values():
                self.seen_ref(r)
        for b in find_all(sheet.tree, 'sheet'):
            props = {p[1]: p[2] for p in find_all(b, 'property')}
            for path in find_all(find(find(b, 'instances') or [], 'project') or [], 'path'):
                page = (find(path, 'page') or [0, ''])[1]
                if str(page).isdigit():
                    self.page = max(self.page, int(page))
            file = sheet_file(sheet.file, props['Sheetfile'])
            child = self.files.get(file) or self.load_file(file)
            sheet.add_block(props['Sheetname'], find(b, 'uuid')[1], child)

    def seen_ref(self, ref):
        m = re.match(r'(#[A-Z]+)(\d+)$', str(ref))
        if m:
            self.refs.setdefault(m.group(1), set()).add(int(m.group(2)))

    def free_ref(self, ref):
        m = re.match(r'(#[A-Z]+)(\d+)$', str(ref))
        if m:
            self.refs.get(m.group(1), set()).discard(int(m.group(2)))

    def next_ref(self, prefix):
        """The lowest free number for a power reference, so redrawn sheets keep theirs."""
        used = self.refs.setdefault(prefix, set())
        n = next(i for i in range(1, len(used) + 2) if i not in used)
        used.add(n)
        return f'{prefix}{n:02d}'

    def next_page(self):
        self.page += 1
        return self.page

    def symbol(self, lib_id):
        """lib_id from the project's sym-lib-table or the stock libraries."""
        if lib_id not in self.symbols:
            self.symbols[lib_id] = load_symbol(lib_id, self.folder)
        return [*self.symbols[lib_id]]

    def save(self, junctions=True):
        """Write the files that changed (every file of a new schematic); returns their
        paths.  junctions: add the missing ones on the sheets drawn on (Sheet.add_junctions).
        ValueError, with nothing written, when one of them was saved by something else since
        it was read here: one of the two changes would be lost."""
        for sheet in self.files.values():
            sheet.finish(junctions)
        changed = []
        for file, sheet in self.files.items():
            text, path = dump(sheet.tree), os.path.join(self.folder, file)
            if text == sheet.saved:
                continue
            if sheet.on_disk is not None and os.path.exists(path) and \
                    read_text(path) != sheet.on_disk:
                raise ValueError(f'{path} was saved by something else since it was opened here: '
                                 'open it again and repeat the change')
            changed.append((sheet, path, text))
        for sheet, path, text in changed:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text + '\n')
            sheet.saved, sheet.on_disk = text, text + '\n'
        return [path for _, path, _ in changed]


# ------------------------------------------------------------------ ctx.sch of `kh edit`
class StagedSchematic(Schematic):
    """The sheets of a project.Project on trees that are parsed already, {file: tree}: all its
    top-level sheets and what is under them.  The edit that has the trees writes them."""

    def __init__(self, p, trees):
        self.trees = trees
        tops = [(names, path, f) for names, path, f in sheet_instances(p.schematic, dict(trees))
                if path.count('/') == 1]
        super().__init__(p.schematic, trees[tops[0][2]], p.config.name)
        for names, path, f in tops[1:]:
            (self.files.get(f) or self.load_file(f)).add_copy(names, path)

    def load_file(self, file):
        self.files[file] = Sheet(self, file, self.trees[file])
        self.read(self.files[file])
        return self.files[file]

    def symbol(self, lib_id):
        if lib_id not in self.symbols:
            self.symbols[lib_id] = sheet_copy(load_symbol(lib_id, self.folder),
                                              symbol_library(lib_id, self.folder))
        return copy.deepcopy(self.symbols[lib_id])

    def save(self, junctions=False):
        """Complete what was drawn.  Nothing is written here."""
        for sheet in self.files.values():
            sheet.settle()
        return []


class SchematicEdit:
    """Adds parts and connections to the sheets of a project, and leaves what is drawn there:

        c = ctx.sch.add_symbol('Device:C', beside='U1', value='100n', footprint='parts:C_0402')
        ctx.sch.connect(f'{c.ref}.1', 'U1.3')              # a wire, or labels when none fits
        ctx.sch.connect(f'{c.ref}.2', net='GND')
        ctx.sch.replace_footprint('C1', 'parts:C_0603')

    A part is named by its reference, or one instance of it by its full path, the UUIDs from
    the root sheet down (`Instance.id`); a pin is the part with '.5' or '.VIN' behind it.

    A sheet file used more than once, and a part drawn in several units, change everywhere at
    once.  A call that reaches further than the parts it names raises changes.Shared, which
    lists every place, and changes nothing.  scope='all' allows it, and so does the list of the
    references it reaches.  Each call returns changes.Edited, or changes nothing."""

    def __init__(self, ctx):
        self._ctx, self.p = ctx, ctx.project
        self.trees = {os.path.relpath(os.path.join(self.p.root, d), self.p.kicad_dir): ctx.tree(d)
                      for d in ctx.sheets}
        self.joins = []              # [[(ref, pin), ...]]: pins that connect() put on one net
        self.made = set()            # (document, uuid) of what these calls drew
        self._sch = None

    @property
    def sheets(self):
        """The StagedSchematic: its `files` are the Sheet objects."""
        if self._sch is None:
            if not self.trees:
                raise KeyError(f'{self.p.root}: no schematic')
            self._sch = StagedSchematic(self.p, self.trees)
        return self._sch

    def sheet(self, name='/'):
        """The Sheet at a path by names ('/', '/Ch1/') or UUIDs, to draw on directly.  What is
        drawn is in the edit; there is nothing to save."""
        return self.sheets.files[self._place(self.uses(), name)[2]]

    def uses(self):
        """schematic.Uses of the project as the edit has it now."""
        ctx = self._ctx
        return Uses(self.p, self.trees, ctx.tree(ctx.board) if ctx.board else [])

    def settle(self):
        if self._sch is not None:
            self._sch.save()

    def _place(self, uses, name):
        found = [s for s in uses.sheets if name in s[:2]]
        if not found:
            raise KeyError(f'no sheet {name}: ' + ', '.join(s[0] for s in uses.sheets))
        return found[0]

    def node(self, row):
        """The placed symbol of a row of Uses.symbols."""
        return next(n for n in find_all(self.trees[row['file']], 'symbol')
                    if uuid_of(n) == row['uuid'])

    def drawn(self, row):
        """The sheet's own copy of the library symbol that a placed one (a row of Uses.symbols)
        is drawn from, or None."""
        return next((s for s in find_all(find(self.trees[row['file']], 'lib_symbols') or [],
                                         'symbol') if s[1] == row['drawn']), None)

    def _document(self, file):
        return os.path.relpath(os.path.join(self.p.kicad_dir, file), self.p.root)

    @contextmanager
    def _drawing(self, file):
        """Draw on a sheet: all of it, or nothing when the block fails.  Yields a list that
        gets the (document, uuid) of what was added."""
        sheet, doc, added = self.sheets.files[file], self._document(file), []
        tree, libs = sheet.tree, find(sheet.tree, 'lib_symbols')
        before, copies = list(tree), list(libs or [])
        try:
            yield added
            sheet.settle()
        except BaseException:
            tree[:] = before
            if libs is not None:
                libs[:] = copies
            sheet.pending, sheet.autofields, sheet.changed = [], [], False
            raise
        old = {id(x) for x in (*before, *copies)}
        taken = {uuid_of(x) for x in before if isinstance(x, list)}
        if self._ctx.board:                      # a footprint whose symbol is gone keeps its link
            taken |= {str(find(fp, 'path')[1]).rpartition('/')[2] for fp in
                      find_all(self._ctx.tree(self._ctx.board), 'footprint') if find(fp, 'path')}
        for n in tree:
            if id(n) in old or not isinstance(n, list) or uuid_of(n) is None:
                continue
            if uuid_of(n) in taken:
                find(n, 'uuid')[1] = str(uuid4())
                for pin in find_all(n, 'pin') if n[0] == 'symbol' else []:
                    find(pin, 'uuid')[1] = str(uuid4())
            taken.add(uuid_of(n))
            added.append((doc, uuid_of(n)))
        added += [(doc, DEFINITION + str(s[1])) for s in find_all(
            find(tree, 'lib_symbols') or [], 'symbol') if id(s) not in old]
        self.made |= set(added)

    # -------------------------------------------------------------- parts
    def select(self, target, scope=None, units=True):
        """The rows of Uses.symbols where a change to a part shows: all its units (units=False:
        the ones named), in every copy of their sheets.  Shared when that is more than `target`
        and `scope` name."""
        uses = self.uses()
        found = uses.find(target)
        rows = uses.reach(found, units)
        honour(f'a change to {target}', [uses.instance(r) for r in rows],
               {r['path'] for r in found}, scope)
        return rows

    def fits(self, rows, fpid, allow_missing_model=False):
        """Unsupported unless the footprint is there, has a pad for every pin of these symbols
        (all units) and the 3D models it names, and the sheets' copies of the symbols have the
        pins that the library gives them."""
        out = []
        for r in rows:
            out += [f'{r["ref"]}: {x}' for x in self._misfits(
                self.drawn(r), r['lib_id'], fpid, allow_missing_model, placed=self.node(r))]
        if out:
            raise Unsupported('; '.join(dict.fromkeys(out)))

    def _misfits(self, sym, lib_id, fpid, allow_missing_model, names=False, placed=()):
        from .footprint.read import missing_models, read_node
        if sym is None:
            return [f'the sheet has no copy of {lib_id}, so its pins are not known']
        out, project = [], self.p.kicad_dir
        with suppress(KeyError):             # without its library the copy is all there is
            have, want = pin_names(sym), pin_names(load_symbol(lib_id, project))
            if have != want if names else have.keys() != want.keys():
                out.append(f'the sheet\'s copy of {lib_id} has other pins than the library: '
                           'update it from the library in KiCad first')
        if fpid:
            out += self._ctx.library.pin_map(sym, fpid, placed=placed)
            path = footprint_file(fpid, project)
            if path and not allow_missing_model:
                out += [f'{fpid}: 3D model {m} is not there'
                        for m in missing_models(read_node(path), project)]
        return out

    def replace_footprint(self, target, fpid, scope=None, allow_missing_model=False):
        """Give a part another footprint ('lib:NAME'): all its units.  Refused when fits() is."""
        rows = self.select(target, scope)
        self.fits(rows, fpid, allow_missing_model)
        return self._put(rows, {'Footprint': fpid})

    def set_fields(self, target, fields, scope=None):
        """Set fields of a part ({name: text}), on all its units; a new one is hidden.  Its
        other fields, its place and its UUID stay.  With a board use ctx.set(), which sets the
        footprint's too."""
        if 'Reference' in fields:
            raise Unsupported(f'{target}: an edit does not renumber parts')
        rows = self.select(target, scope)
        if fields.get('Footprint'):
            self.fits(rows, fields['Footprint'])
        return self._put(rows, fields)

    def _put(self, rows, fields):
        changed = []
        for r in rows:
            node, key = self.node(r), (self._document(r['file']), r['uuid'])
            if key not in changed and any((prop(node, k) or [0, 0, None])[2] != str(v)
                                          for k, v in fields.items()):
                for k, v in fields.items():
                    put_field(node, k, v)
                changed.append(key)
        uses = self.uses()
        paths = {r['path'] for r in rows}
        return Edited(changed, [uses.instance(r) for r in uses.symbols if r['path'] in paths])

    def renew(self, symbols, rows):
        """Take {lib_id: symbol} for the sheets' own copies, and give the symbols placed from
        them (`rows`) the pins they have now.  Returns the (document, uuid) that changed."""
        out = []
        for file, tree in self.trees.items():
            for s in find_all(find(tree, 'lib_symbols') or [], 'symbol'):
                if s[1] in symbols and s != symbols[s[1]]:
                    s[:] = copy.deepcopy(symbols[s[1]])
                    out.append((self._document(file), DEFINITION + str(s[1])))
        for r in rows:
            node, names = self.node(r), pin_names(symbols[r['lib_id']])
            have = {str(p[1]) for p in find_all(node, 'pin')}
            key = self._document(r['file']), r['uuid']
            if have == names.keys() or key in out:
                continue
            node[:] = [x for x in node if not (isinstance(x, list) and x[0] == 'pin'
                                               and str(x[1]) not in names)]
            for n in sorted(names.keys() - have, key=natural):
                node.append(S('pin', n, S('uuid', uid(r['uuid'], 'pin', n))))
            out.append(key)
        if self._sch is not None:
            self._sch.symbols.clear()                # read before the library changed
        return out

    def add_symbol(self, lib_id, beside=None, at=None, sheet=None, ref=None, value=None,
                   footprint=None, fields=None, rot=0, mirror=None, unit=1, show=None,
                   scope=None, allow_missing_model=False):
        """Place lib_id at a free spot next to the part `beside`, or with its origin `at` (mm)
        on `sheet` ('/Ch1/', default the one of `beside`, else the root).  ref: not given, it
        gets the lowest number that is free in the schematic and on the board, one for each
        copy of the sheet; 'C7', or {sheet: reference} for copies; that of a part there, with
        another `unit`, draws its next unit.  show: the visible fields, by default the
        reference, the value and the rating (rule S3).  The rest is as in Sheet.place()."""
        uses, show = self.uses(), show or ('Reference', 'Value', self.p.config.bom.rating_field)
        near = uses.find(beside)[0] if beside else None
        if near is None and at is None:
            raise ValueError(f'{lib_id}: where? give beside= a part, or at=')
        place = self._place(uses, sheet or (near['path'].rpartition('/')[0] if near else '/'))
        if near and place[2] != near['file']:
            raise ValueError(f'{beside} is on {near["sheet"]}, not on {place[0]}')
        file, sh = place[2], self.sheets.files[place[2]]
        copies = sorted((s for s in uses.sheets if s[2] == file), key=lambda s: [
            int(x) if x.isdigit() else x for x in re.split(r'(\d+)', s[0])])   # /Ch2/, /Ch10/
        honour(f'a new part on {self._document(file)}', [
            Instance(id=path, document=self._document(file), sheet=names)
            for names, path, _ in copies], {place[1]}, scope)
        contacts, segs, _ = sh.drawn()
        with self._drawing(file) as added:
            sym = sh.lib(lib_id)
            refs = self._refs(uses, copies, sh, lib_id, sym, ref, unit)
            for r in uses.symbols:                   # another unit of a part has its fields
                if r['ref'] in refs.values():
                    have = {p[1]: p[2] for p in find_all(self.node(r), 'property')
                            if p[1] not in ('Reference', 'private')}
                    value = have.pop('Value', None) if value is None else value
                    footprint = have.pop('Footprint', None) if footprint is None else footprint
                    fields = {**have, **(fields or {})}
            p = sh.place(lib_id, at or (0, 0), ref=refs, value=value, rot=rot, mirror=mirror,
                         unit=unit, footprint=footprint, fields=fields, show=show)
            first = min(refs.values(), key=natural)
            problems = self._misfits(sym, lib_id, prop(p.node, 'Footprint')[2],
                                     allow_missing_model, names=True)
            if problems:
                raise Unsupported(f'{first}: ' + '; '.join(problems))
            if at is None:
                p = sh.move(first, self._spot(sh, p, sh.placed(self.node(near))), unit=unit)
            for n, q in p.pins.items():
                if q in contacts or any(on_segment(q, *s) for s in segs):
                    raise ValueError(f'pin {n} of {first} would touch what is drawn at {xy(q)}, '
                                     'and connect to it: place it elsewhere, then connect()')
        uuid, uses = uuid_of(p.node), self.uses()
        return Edited(added, [uses.instance(r) for r in uses.symbols if r['uuid'] == uuid
                              and r['file'] == file], first)

    def _refs(self, uses, copies, sh, lib_id, sym, ref, unit):
        """{copy of the sheet: reference} of a new symbol."""
        keys = {path: k for k, path in sh.copies.items()}
        if ref is not None:
            given = ref if isinstance(ref, dict) else {path: ref for _, path, _ in copies}
            given = {keys[path]: given[k] for names, path, _ in copies for k in (names, path)
                     if k in given}
            if len(given) < len(copies) or len(set(given.values())) < len(given):
                raise ValueError(f'{lib_id}: {self._document(sh.file)} is used {len(copies)} '
                                 'times: give ref={sheet: reference}, one of its own for each of '
                                 + ', '.join(names for names, _, _ in copies))
            for r in uses.symbols:
                if r['ref'] in given.values() and (r['lib_id'] != lib_id
                                                   or r['unit'] == str(unit)):
                    raise ValueError(f'{r["ref"]} is taken, on {r["sheet"]}')
            return given
        prefix = re.sub(r'[\d?]+$', '', str((prop(sym, 'Reference') or [0, 0, ''])[2])) or 'U'
        if prefix.startswith('#'):
            return {keys[path]: self.sheets.next_ref(prefix) for _, path, _ in copies}
        used = {r['ref'] for r in uses.symbols}
        used |= {str((prop(fp, 'Reference') or [0, 0, ''])[2]) for fp in uses.footprints}
        free = (f'{prefix}{i}' for i in itertools.count(1) if f'{prefix}{i}' not in used)
        return {keys[path]: next(free) for _, path, _ in copies}

    def _spot(self, sh, new, near):
        """The origin next to the part `near` where the symbol `new`, drawn at (0, 0), with its
        fields and room for a stub of wire, is clear of everything on the sheet."""
        def around(boxes):
            return tuple(f(b[i] for b in boxes) for i, f in enumerate((min, min, max, max)))
        own = shrink(around([pin_box(new), *sh.field_boxes(new.node)]), -STEP)
        others = [p for p in sh.symbols() if p.node is not new.node]
        taken = [b for p in others for b in (pin_box(p), *sh.field_boxes(p.node))]
        taken += [(min(a[0], b[0]) - 0.1, min(a[1], b[1]) - 0.1, max(a[0], b[0]) + 0.1,
                   max(a[1], b[1]) + 0.1) for a, b in sh.segments('wire', 'bus')]
        taken += [(*q, *q) for q in sh.contacts() - set(new.pins.values())]
        taken += [shrink(b, -FONT) for b in sh.bodies()[len(others) + 1:]] + sh.text_boxes()
        frames = [tuple(f(find(n, k)[i] for k in ('start', 'end')) for f, i in (
            (min, 1), (min, 2), (max, 1), (max, 2))) for n in find_all(sh.tree, 'rectangle')]
        area, target = sh.drawing_area()[0], pin_box(near)
        home = [f for f in frames if inside(target, f)]
        x0, y0 = (GRID * round(v / GRID) for v in find(near.node, 'at')[1:3])
        spots = []
        for i, j in itertools.product(range(-80, 81), repeat=2):
            x, y = snap(x0 + i * STEP), snap(y0 + j * STEP)
            box = (own[0] + x, own[1] + y, own[2] + x, own[3] + y)
            if inside(box, area) and not any(straddles(box, f) for f in frames):
                spots.append((not all(inside(box, f) for f in home),
                              round(max(separation(box, target), 0) / (2 * STEP)),
                              math.hypot(x - x0, y - y0), -x, y, box))
        for *_, x, y, box in sorted(spots):
            if not any(b[0] < box[2] and b[2] > box[0] and b[1] < box[3] and b[3] > box[1]
                       for b in taken):
                return -x, y
        raise ValueError(f'no room next to {near.ref} on {self._document(sh.file)}: give at=')

    # -------------------------------------------------------------- connections
    def connect(self, a, b=None, net=None, how='auto', scope=None):
        """Connect pin `a` ('C1.1') to pin `b`, or to the net named `net` that is there.  Two
        pins of one sheet get a wire (one that touches and crosses no other pin or part); where
        none fits, or how='label', each gets a label or power symbol of the net, whose name is
        `net` when it has none yet.  Never a short: two nets of different names are refused,
        and so is a pin with a no-connect.  Nothing is drawn when they are joined already."""
        if how not in ('auto', 'wire', 'label') or b is None and net is None:
            raise ValueError("connect(pin, pin) or connect(pin, net=...), and how is 'auto', "
                             "'wire' or 'label'")
        uses = self.uses()
        first, *second = [self._end(uses, x) for x in (a, b) if x is not None]
        rows, sh = [e.row for e in (first, *second)], first.sheet
        reach = uses.reach(rows, units=False)
        places = [uses.instance(r) for r in reach]
        honour(f'a connection of {a}' + (f' and {b}' if b else ''), places,
               {r['path'] for r in rows}, scope)
        for e in (first, *second):
            if e.at in e.sheet.points('no_connect'):
                raise Unsupported(f'{e.spec} has a no-connect flag: remove it first, if the pin '
                                  'is to be used')
        name = net and net.rpartition('/')[2]
        given = other = None                         # ((name, wide), kind, node); a pin on it
        if second and second[0].place != first.place:
            there = second.pop()
            wide = [k for k in there.names if k[1]]
            if not wide:
                raise Unsupported(f'{a} and {b} are on different sheets, and {b} is on no rail or '
                                  'global label: carry the net there by sheet pins, in KiCad')
            given, other = (wide[0], *there.names[wide[0]]), (there.row['ref'], there.number)
            _shorts(a, first.names, b, there.names)
        elif second:
            _shorts(a, first.names, b, second[0].names)
            names = {**first.names, **second[0].names}
            if name and names and name not in {k[0] for k in names}:
                raise ValueError(f'{a} and {b} are on {_said(names)}, not on {net}')
            if names:
                best = min(names, key=lambda k: NET_NAMES.index(names[k][0]))
                given = best, *names[best]
            elif name:
                given = (name, False), 'label', None
        else:
            given, other = self._named(uses, first.row, net)
            _shorts(a, first.names, net, {given[0]: None})
        ends = [first, *second]
        for path in {r['path'].rpartition('/')[0] for r in reach}:
            pins = [(r['ref'], pads_of_pin(e.number)[0]) for e in ends for r in reach
                    if r['path'] == f'{path}/{e.row["uuid"]}']
            if len(pins) == len(ends):
                self.joins.append([*pins, *([other] if other else [])])
        root = sh.joined(touching=True)
        if root(first.at) == root(ends[-1].at) if second else given[0] in first.names:
            return Edited([], places)
        with self._drawing(sh.file) as added:
            bare = {q for q, _ in sh.missing_junctions()}
            path = sh.route(first.at, second[0].at) if second and how != 'label' else None
            if path and how == 'auto' and given and sum(
                    abs(p[0] - q[0]) + abs(p[1] - q[1]) for p, q in zip(path, path[1:])) \
                    > WIRE_REACH:
                path = None
            if path:
                sh.wire(*path)
            elif how == 'wire' or given is None:
                raise ValueError(f'no wire fits from {a} to {b or net}: ' + (
                    'give their net a name with net=, and it is joined by labels'
                    if given is None else "how='label' joins them by the name of the net"))
            for e in ends if not path else ():
                if given[0] not in e.names:
                    self._tag(sh, e.at, OUT[e.placed.sides[e.number]], given[0][0], *given[1:])
            for q, _ in sh.missing_junctions():
                if q in {e.at for e in ends} - bare:
                    sh.junction(q)
        return Edited(added, places)

    def _end(self, uses, spec):
        """The End that 'C1.1', 'U1.VIN' or '/root/sheet/symbol.1' names."""
        target, _, key = spec.partition('.')
        for r in uses.find(target):
            sh = self.sheets.files[r['file']]
            p = sh.placed(self.node(r))
            if p.has(key):
                n = p.number(key)
                return End(spec, r, sh, p, n, p.pins[n], self._net(sh, p.pins[n])[0])
        raise KeyError(f'{spec}: {target} has no pin {key!r}, or more than one')

    def _net(self, sh, at):
        """What the sheet shows of the net at a point: ({(name, wide): (kind, node)}, wide for a
        name that holds on every sheet, and [(symbol UUID, pin number)])."""
        root, names, pins = sh.joined(touching=True), {}, []
        here = root(at)
        for kind in NET_NAMES[1:]:
            for n in find_all(sh.tree, kind):
                if root(_at(n)) == here:
                    names.setdefault((str(n[1]), kind == 'global_label'), (kind, n))
        for p in sh.symbols():
            on = [n for n, q in p.pins.items() if root(q) == here]
            if on and sh.is_power(p.node):
                names[str(prop(p.node, 'Value')[2]), True] = 'power', p.node
            elif not p.lib_id.endswith(':PWR_FLAG'):
                pins += [(uuid_of(p.node), n) for n in on]
        return names, pins

    def _named(self, uses, row, net):
        """(((name, wide), kind, node), a pin on it as (ref, number) or None) of the net to
        connect a part to: a rail or global label of that name on any sheet, or a label on its
        own.  KiCad's full name of a local one ('/Ch1/SENSE') is taken too."""
        path, _, name = net.rpartition('/')
        if path + '/' not in ('/', row['sheet']):
            raise ValueError(f'{net} is a net of {path}/, and {row["ref"]} is on {row["sheet"]}')
        tags = []
        for file, sh in self.sheets.files.items():
            if not net.startswith('/'):
                tags += [('power', p.node, next(iter(p.pins.values())), file, sh)
                         for p in sh.symbols() if p.pins and sh.is_power(p.node)
                         and prop(p.node, 'Value')[2] == name]
            tags += [(kind, n, _at(n), file, sh) for kind in NET_NAMES[1:]
                     if (not net.startswith('/') if kind == 'global_label' else file == row['file'])
                     for n in find_all(sh.tree, kind) if n[1] == name]
        if not tags:
            raise ValueError(f'no net {net} to connect {row["ref"]} to: it is no power symbol or '
                             'global label, nor a label on its sheet. A new net is named where '
                             'two pins are connected: connect(pin, pin, net=...)')
        tags = sorted(tags, key=lambda t: NET_NAMES.index(t[0]))
        tags = [t for t in tags if (t[0] in NET_NAMES[:2]) == (tags[0][0] in NET_NAMES[:2])]
        kind, node, _, _, sh = tags[0]
        wide = kind in NET_NAMES[:2]
        if kind == 'power':                          # on another sheet it is drawn as here
            lib_id = find(node, 'lib_id')[1]
            sym = copy.deepcopy(sh.lib_of(node))
            sym[1] = lib_id
            self.sheets.symbols.setdefault(lib_id, sym)
        for _, _, at, file, sh in tags:
            for uuid, n in self._net(sh, at)[1]:
                for r in uses.symbols:
                    if (r['file'], r['uuid']) == (file, uuid) and (
                            wide or r['sheet'] == row['sheet']):
                        return ((name, wide), kind, node), (r['ref'], pads_of_pin(n)[0])
        return ((name, wide), kind, node), None

    def _tag(self, sh, at, way, name, kind, node):
        """Name the net at a point, as `node` does (a power symbol or a label of that kind): on
        the point when a wire is there, else on a stub that runs `way`."""
        drawn, texts, wires = sh.drawn(), sh.written(), sh.wire_ways(at)
        lib_id = find(node, 'lib_id')[1] if kind == 'power' else None
        want = sh.power_way(lib_id) if lib_id else way
        def leg(q, d, n=1):
            return snap(q[0] + d[0] * STEP * n), snap(q[1] + d[1] * STEP * n)
        if wires:
            tries = [([at], d) for d in (want, *OUT.values()) if d not in wires]
        elif lib_id and way == want:
            tries = [([at], want), *(([at, leg(at, way, n)], want) for n in (1, 2, 3))]
        elif lib_id:
            tries = [([at, leg(at, way, n), leg(leg(at, way, n), want)], want) for n in (1, 2, 3)
                     if way != (-want[0], -want[1])]
            tries += [([at, leg(at, way, n)], way) for n in (1, 2, 3)]
        else:
            tries = [*(([at, leg(at, way, n)], way) for n in (1, 2, 3, 4)), ([at], way)]
        long, half = (3 * GRID, 1.5 * GRID) if lib_id else (text_width(name) + FONT, FONT / 2)
        room = []
        for path, d in tries:
            if len(path) > 1 and not sh.is_clear(path, (at,), drawn):
                continue
            (x, y), (x1, y1) = path[-1], leg(path[-1], d, long / STEP)
            box = (min(x, x1) - half * abs(d[1]), min(y, y1) - half * abs(d[0]),
                   max(x, x1) + half * abs(d[1]), max(y, y1) + half * abs(d[0]))
            over = sum(q != at and inside((*q, *q), box) for q in drawn[0]) \
                + sum(into(*s, box) for s in drawn[1]) \
                + sum(overlap(shrink(box, 0.1), b) > 0 for b in (*drawn[2], *texts))
            room.append((over, len(room), path, d))
        if not room:
            raise ValueError(f'no room for {name} at {xy(at)}: place the part with more space '
                             'around it')
        _, _, path, d = min(room, key=lambda r: r[:2])
        if len(path) > 1:
            sh.wire(*path)
        if not lib_id:
            shape = find(node or [], 'shape') or [0, 'passive']
            sh.label(name, path[-1], LABEL_ROT[d], 'global' if kind == 'global_label' else 'label',
                     str(shape[1]))
            return
        rot = sh.power_rot(lib_id, d)
        _, _, px, py, _ = lib_pins(sh.lib(lib_id), 1)[0]
        dx, dy = turn(px, py, rot)
        sh.place(lib_id, (path[-1][0] - dx, path[-1][1] - dy), rot=rot, value=name,
                 ref={k: self.sheets.next_ref('#PWR') for k in sh.copies}, show=('Value',))


@dataclass
class End:
    """A pin that connect() works on.  names: the net's, as SchematicEdit._net() gives them."""
    spec: str
    row: dict
    sheet: Sheet
    placed: Placed
    number: str
    at: tuple
    names: dict

    @property
    def place(self):
        """The copy of the sheet it is on."""
        return self.row['path'].rpartition('/')[0]


def _at(node):
    return tuple(snap(v) for v in find(node, 'at')[1:3])


def _said(names):
    return ', '.join(k[0] for k in names)


def _shorts(a, names, b, others):
    if names and others and not names.keys() & others.keys():
        raise Unsupported(f'{a} is on {_said(names)} and {b} on {_said(others)}: connecting them '
                          'would short the two')
