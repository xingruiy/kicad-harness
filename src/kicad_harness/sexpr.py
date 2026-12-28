"""Minimal S-expression reader/writer for KiCad files.

A node is a list whose first element is a Sym (the keyword); atoms are Sym
(bare tokens), str (quoted strings), int or float.
"""
from __future__ import annotations

import re
from decimal import Decimal


class Sym(str):
    """A bare (unquoted) token."""


_ESCAPE = re.compile(r'\\(.)', re.S)
_CHARS = {'n': '\n', 't': '\t', 'r': '\r'}
_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))', re.S)


def unescape(s):
    """A quoted string's text: \\n, \\t and \\r are control characters, any other escaped
    character stands for itself (\\" and \\\\)."""
    return _ESCAPE.sub(lambda m: _CHARS.get(m.group(1), m.group(1)), s) if '\\' in s else s


def parse(text):
    stack, cur = [], []
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN.match(text, pos)
        if not m:
            if text[pos:].strip() == '':
                break
            raise ValueError(f'bad s-expression near {text[pos:pos + 40]!r}')
        pos = m.end()
        if m.group(1):
            stack.append(cur)
            cur = []
        elif m.group(2):
            done, cur = cur, stack.pop()
            cur.append(done)
        elif m.group(3) is not None:
            cur.append(unescape(m.group(3)))
        else:
            tok = m.group(4)
            try:
                cur.append(int(tok))
            except ValueError:
                try:
                    cur.append(float(tok))
                except ValueError:
                    cur.append(Sym(tok))
    assert len(cur) == 1, 'expected a single top-level expression'
    return cur[0]


class Node(list):
    """A list of parse_nodes(): text[start:end] is its own text, and spans[i] that of its
    element i."""
    __slots__ = ('start', 'end', 'spans')


def parse_nodes(text):
    """parse(), with lists that know where they stand in the text, to change a part of a file
    and leave every other byte.  ValueError for text that is not one whole expression."""
    stack, top, pos = [], None, 0
    while m := _TOKEN.match(text, pos):
        start, pos = m.start(m.lastindex), m.end()
        if top is not None and not stack:
            raise ValueError(f'more than one expression, at {text[start:start + 40]!r}')
        if m.group(1):
            node = Node()
            node.start, node.spans = start, []
            stack.append(node)
            top = top if top is not None else node
            continue
        if not stack:
            raise ValueError(f'bad s-expression near {text[start:start + 40]!r}')
        if m.group(2):
            item = stack.pop()
            item.end = pos
            if not stack:
                continue
            start = item.start
        elif m.group(3) is not None:
            item, start = unescape(m.group(3)), start - 1        # the quotes are its text too
        else:
            item = _bare(m.group(4))
        stack[-1].append(item)
        stack[-1].spans.append((start, pos))
    if top is None or stack or text[pos:].strip():
        raise ValueError('the s-expression is cut short' if stack else
                         f'bad s-expression near {text[pos:pos + 40]!r}')
    return top


def _bare(token):
    for kind in (int, float):
        try:
            return kind(token)
        except ValueError:
            pass
    return Sym(token)


def exact(node):
    """A node's text on one line, its numbers with all their digits (dump() rounds them)."""
    if isinstance(node, list):
        return '(' + ' '.join(map(exact, node)) + ')'
    return f'{Decimal(repr(node)):f}' if isinstance(node, float) else atom(node)


def laid_out(node, indent):
    """A node's text as KiCad lays it out at that depth in a file, its numbers with all their
    digits: what an edit puts into a file that KiCad saves again without touching it."""
    return dump(node, indent, exact)


def num(v):
    if isinstance(v, float):
        s = f'{v:.4f}'.rstrip('0').rstrip('.')
        return '0' if s in ('-0', '') else s
    return str(v)


def atom(v):
    if isinstance(v, Sym):
        return str(v)
    if isinstance(v, bool):
        return 'yes' if v else 'no'
    if isinstance(v, (int, float)):
        return num(v)
    s = str(v).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n') \
        .replace('\t', '\\t').replace('\r', '\\r')
    return f'"{s}"'


XY_COLUMNS = 99     # KiCad's formatter: an (xy ...) joins its line while it is shorter


def dump(node, indent=0, text=None):
    """Pretty-print as KiCad does: short lists of atoms stay on one line, and a run of
    (xy ...) points shares a line until it reaches XY_COLUMNS characters (tab = 1), so a
    file KiCad saved comes back unchanged.  `text`: how an atom is written (default: atom())."""
    write = text or atom
    if not isinstance(node, list):
        return write(node)
    if all(not isinstance(x, list) for x in node):
        return '(' + ' '.join(write(x) for x in node) + ')'
    pad = '\t' * (indent + 1)
    head = [write(x) for x in node if not isinstance(x, list)]
    # keep leading atoms on the first line, then one child per line
    out = '(' + ' '.join(head)
    line, xy = 0, False
    for x in node:
        if isinstance(x, list):
            part = dump(x, indent + 1, text)
            was, xy = xy, x[:1] == ['xy'] and '\n' not in part
            if was and xy and line < XY_COLUMNS:
                out += ' ' + part
                line += 1 + len(part)
            else:
                out += '\n' + pad + part
                line = len(pad) + len(part)
    return out + '\n' + '\t' * indent + ')'


# the file formats of KiCad 11, which the files made here are written in
KICAD = '11.0'
SCHEMATIC_FORMAT = SYMBOL_FORMAT = 20261130
FOOTPRINT_FORMAT = 20261031


def header(version, generator='kicad-harness'):
    """The nodes a KiCad file starts with: its format, what wrote it, and for which KiCad."""
    return [S('version', version), S('generator', generator), S('generator_version', KICAD)]


def field_node(name, value, at, effects, hide=False):
    """A field (property) of a symbol or a sheet, as KiCad 11 writes it."""
    return S('property', name, value, at, *([S('hide', True)] if hide else []),
             S('show_name', False), S('do_not_autoplace', False), effects)


def is_hidden(node):
    """Whether a property, text or pin node is hidden: (hide yes) in it (KiCad 11 for a
    field) or in its effects (KiCad 8 to 10), or a bare hide atom there (KiCad 7 and older:
    (effects (font ...) hide))."""
    for n in (node, find(node, 'effects') or []):
        h = find(n, 'hide')
        if h is not None and len(h) > 1 and (h[1] is True or str(h[1]) == 'yes'):
            return True
        if any(isinstance(x, Sym) and x == 'hide' for x in n[1:]):
            return True
    return False


def set_hidden(node):
    """Hide a field, as KiCad 11 writes it: (hide yes) after its position."""
    unhide(node)
    at = find(node, 'at')
    node.insert(node.index(at) + 1 if at is not None else len(node), S('hide', True))


def unhide(node):
    """Drop every hide mark from a node and its effects, in any spelling."""
    for n in (node, find(node, 'effects') or []):
        n[1:] = [x for x in n[1:] if not (isinstance(x, list) and x and x[0] == 'hide')
                 and not (isinstance(x, Sym) and x == 'hide')]


def find(node, key):
    """First child list with the given keyword."""
    for x in node:
        if isinstance(x, list) and x and x[0] == key:
            return x
    return None


def find_all(node, key):
    return [x for x in node if isinstance(x, list) and x and x[0] == key]


def footprint_node(tree):
    """The footprint of a parsed .kicad_mod: the file itself, or, as KiCad 11 saves it, the one
    in a (kicad_footprint_lib ...).  None for another file."""
    if tree[0] == 'kicad_footprint_lib':
        return find(tree, 'footprint')
    return tree if tree[0] in ('footprint', 'module') else None


def footprint_at(fp):
    """A board footprint's (at x y [degrees]) node, or None.  KiCad 11 writes (transform
    (translate x y) (rotate degrees) (scale 1 1)) instead: it comes back as the (at ...) of
    KiCad 10, so a board reads, and fingerprints, the same from either version's file."""
    at, move = find(fp, 'at'), find(fp, 'transform')
    if at is not None or move is None:
        return at
    x, y = (find(move, 'translate') or [None, 0, 0])[1:3]
    turn = (find(move, 'rotate') or [None, 0])[1]
    if any(k != 1 for k in (find(move, 'scale') or [None])[1:]):
        raise ValueError(f'footprint {fp[1]}: scaled footprints are not supported')
    return S('at', x, y, *([turn] if turn else []))


def S(*items):
    """Build a node; string first item becomes the keyword."""
    items = list(items)
    if items and isinstance(items[0], str) and not isinstance(items[0], Sym):
        items[0] = Sym(items[0])
    return items
