"""What an edit changes in a project's KiCad files, item by item.

A board or sheet file is a frame (version, layers, setup, library symbols ...) and items: the
nodes with a UUID of their own (a footprint, a track, a symbol, a label).  A Change adds,
updates or removes one item, and says what it expects to find there.  A ChangeSet holds them
with the documents they were made from.  It is plain data: applying it runs no script, and
leaves every byte of a file that it doesn't name.

    found = compare(parse(before), parse(after), 'demo.kicad_pcb')
    text = apply(before, found)

A library symbol and a library footprint are items too, known by their names: in the library
file, and as the copy that a sheet keeps of each symbol it uses (contents()).  Anything else
that differs raises Unsupported: the frame, a sheet's file, a file of another kind."""
import os
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from typing import Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .sexpr import (
    S,
    Sym,
    exact,
    find,
    find_all,
    footprint_at,
    footprint_node,
    laid_out,
    parse,
    parse_nodes,
)

KINDS = {'.kicad_pcb': 'board', '.kicad_sch': 'sheet'}
DEFINITION = 'definition:'            # + its name: the identity of a library symbol or footprint
ATOMS = 'text'                        # the path of an item's own atoms: a label's text, a lib id
COPPER = ('segment', 'arc', 'via', 'zone')
# what connects or moves a footprint's or a symbol's pins; other parts of one (its fields,
# description, models) change no net
MOVES = ('at', 'transform', 'layer', 'pad', ATOMS)
SYMBOL_PINS = ('at', 'mirror', 'unit', 'lib_id', 'pin', 'instances', 'convert', 'body_style')


class Unsupported(ValueError):
    """A change that a change set can't carry, or that this session can't make."""


class Shared(Unsupported):
    """A change that shows in more places than were asked for.  `impact`: all of them
    ([Instance])."""

    def __init__(self, message, impact):
        super().__init__(message)
        self.impact = impact


class Stale(ValueError):
    """The project is not what the change set was made from."""


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Instance(Strict):
    """A place where a change shows: a symbol in one copy of its sheet, such a copy itself (of
    a wire or a label), or a footprint on the board."""
    id: str = Field(description='the UUIDs from the root sheet down, /root/sheet/symbol; of a '
                    'board footprint its own UUID')
    document: str
    sheet: str = Field('', description='the sheet by names: /, /Ch1/')
    ref: str = ''
    unit: str = ''

    def __str__(self):
        return (self.ref or 'sheet') + (f' {self.sheet}' if self.sheet else ' on the board')


def honour(what, places, wanted=(), scope=None):
    """Shared unless the `places` where a change shows ([Instance]) are those asked for: the
    ids `wanted`, or what `scope` names, 'all' or a list of references (of a sheet its path by
    names) and ids.  A change of a shared definition can't be made for some of its places."""
    if scope == 'all':
        return
    named = set(wanted) if scope is None else {scope} if isinstance(scope, str) else set(scope)
    names = [{i.id, i.ref or i.sheet} for i in places]
    unmet = named - set().union(*names) if scope is not None else ()
    if unmet or not all(x & named for x in names):
        raise Shared(f'{what} shows in {len(places)} places: ' + ', '.join(map(str, places))
                     + (f'; not in {", ".join(sorted(unmet))}' if unmet else '')
                     + ". It is one change for all of them: scope='all' says that every one is "
                     'meant', places)


class Edit(Strict):
    """One part of an item: the text of its node before (None: there was none) and after."""
    path: str = Field(description='the node: "at", "property \\"Value\\"", "pad <uuid>"; '
                      f'"{ATOMS}": the item\'s own atoms')
    old: Optional[str] = None
    new: Optional[str] = None


class Change(Strict):
    op: Literal['add', 'update', 'remove']
    document: str = Field(description='the file, relative to the project root')
    uuid: str = Field(description=f'of the item; "{DEFINITION}NAME" for a library entry')
    type: str = Field(description="KiCad's keyword: footprint, segment, symbol, label ...; "
                      'library_symbol, library_footprint')
    name: str = ''
    nets: list[str] = Field(default_factory=list, description='nets whose connections it touches')
    instances: list[Instance] = Field(default_factory=list, description='of a change to a sheet '
                                      'or a library: every place where it shows')
    edits: list[Edit] = Field(default_factory=list, description='of an update')
    old: Optional[str] = Field(None, description='of a removal: the item expected there')
    new: Optional[str] = Field(None, description='of an addition: the item')

    def text(self):
        who = f'{self.document}: {self.op} {self.type} {self.name or self.uuid}'
        rows = [f'    {e.path}: {_brief(e.old)} -> {_brief(e.new)}' for e in self.edits]
        if len(self.instances) > 1 or self.uuid.startswith(DEFINITION) and self.instances:
            rows.append(f'    shows in {len(self.instances)}: '
                        + ', '.join(map(str, self.instances)))
        return '\n'.join([who + (f' [{" ".join(self.nets)}]' if self.nets else ''), *rows])


class Document(Strict):
    """A file the change set was made from, and its fingerprint then."""
    path: str
    type: str = Field(description='board, sheet, project, rules, table, library or settings')
    fingerprint: str = Field(description='SHA-256')
    source: Literal['disk', 'live'] = 'disk'
    sheets: list[str] = Field(default_factory=list, description='of a sheet file: the UUID path '
                              'of each place it is used at')


class ChangeSet(Strict):
    mode: Literal['headless', 'live']
    documents: list[Document]
    changes: list[Change]
    joins: list[list[tuple[str, str]]] = Field(
        default_factory=list, description='(part, pin)s that the edit put on one net each')
    whole: bool = Field(False, description='it changes no other connection')

    def of(self, document):
        return [c for c in self.changes if c.document == document]

    @property
    def files(self):
        return list(dict.fromkeys(c.document for c in self.changes))

    @property
    def nets(self):
        return sorted({n for c in self.changes for n in c.nets})


def _brief(text, limit=60):
    if text is None:
        return '(none)'
    node = parse(f'({text})')
    if len(node) == 1 and isinstance(node[0], list) and node[0][:1] == ['property']:
        text = exact(node[0][2])
    return text if len(text) <= limit else text[:limit - 3] + '...'


# ------------------------------------------------------------------ reading a document
def uuid_of(node):
    found = find(node, 'uuid')
    return str(found[1]) or None if found and len(found) > 1 else None


def split(tree, document=''):
    """(frame {key: node}, items {uuid: node}) of a parsed document."""
    frame, items, seen = {}, {}, Counter()
    for node in tree[1:]:
        uuid = uuid_of(node) if isinstance(node, list) else None
        if uuid is None:
            key = str(node[0]) if isinstance(node, list) and node else repr(node)
            seen[key] += 1
            frame[f'{key}#{seen[key]}'] = node
        elif uuid in items:
            raise Unsupported(f'{document}: two items have the UUID {uuid}')
        else:
            items[uuid] = node
    return frame, items


def contents(tree, document=''):
    """split() with the definitions of a document among its items, as DEFINITION + name: the
    symbols of a library, a sheet's copies of them (lib_symbols), a footprint file's one."""
    fp = footprint_node(tree)
    if fp is not None:
        frame = {} if fp is tree else {f'{x[0]}#1': x for x in tree[1:] if x is not fp}
        return frame, {DEFINITION + str(fp[1]): fp}
    frame, items = split(tree, document)
    if tree[0] == 'kicad_symbol_lib':
        symbols = [x for k, x in frame.items() if k.startswith('symbol#')]
        frame = {k: x for k, x in frame.items() if not k.startswith('symbol#')}
    elif tree[0] == 'kicad_sch' and 'lib_symbols#1' in frame:
        symbols = find_all(frame['lib_symbols#1'], 'symbol')
        frame['lib_symbols#1'] = [x for x in frame['lib_symbols#1']
                                  if not (isinstance(x, list) and x[:1] == ['symbol'])]
    else:
        return frame, items
    names = [DEFINITION + str(x[1]) for x in symbols]
    if len(set(names)) < len(names):
        raise Unsupported(f'{document}: two library symbols have one name')
    return frame, {**items, **dict(zip(names, symbols))}


def kind_of(key, node):
    """The type of an item: its keyword, or library_symbol, library_footprint."""
    return ('library_' if key.startswith(DEFINITION) else '') + str(node[0])


def parts(item):
    """{path: node} of an item's child nodes: a field by its name, a pad or graphic by its
    UUID, the others by their keyword."""
    out, seen = {}, Counter()
    for node in item[1:]:
        if not isinstance(node, list) or not node:
            continue
        key, uuid = str(node[0]), uuid_of(node)
        if key == 'property':
            key += f' {exact(node[_at_name(node)])}'
        elif uuid:
            key += f' {uuid}'
        seen[key] += 1
        out[key if seen[key] == 1 else f'{key}#{seen[key]}'] = node
    return out


def atoms(item):
    return [x for x in item[1:] if not isinstance(x, list)]


def _at_name(prop):
    """Where a property node has its name: (property private "KLC" ...) has a word before it."""
    return 2 if len(prop) > 1 and isinstance(prop[1], Sym) else 1


def field(item, name):
    """An item's property node, or None."""
    return next((p for p in find_all(item, 'property') if p[_at_name(p)] == name), None)


def name_of(item):
    """What people call an item: a part's reference, a label's text, a track's net."""
    own = field(item, 'Sheetname' if item[0] == 'sheet' else 'Reference')
    if own:
        return str(own[2])
    own = [str(x) for x in atoms(item) if not isinstance(x, Sym)]
    return own[0] if own else _net(item, {}) or ''


def _net(node, table):
    """The net of a pad or a piece of copper: (net "A"), or KiCad 9's (net 1 "A") and
    (net 1), named by the board's table."""
    net = find(node, 'net')
    if not net or len(net) < 2:
        return ''
    return table.get(net[-1], '') if isinstance(net[-1], int) else str(net[-1])


def nets_of(item, table, touched=None):
    """The nets that an item connects; of an update, those its `touched` paths have to do with."""
    if item[0] == 'footprint':
        keys = parts(item) if touched is None else touched
        if touched is not None and not any(k.split()[0] in MOVES for k in keys):
            return set()
        whole = touched is None or any(not k.startswith('pad') for k in keys
                                       if k.split()[0] in MOVES)
        found = {_net(p, table) for k, p in parts(item).items()
                 if k.startswith('pad') and (whole or k in keys)}
    else:
        found = {_net(item, table)}
    return found - {''}


def _net_table(board):
    """{number: name} of a board that numbers its nets (KiCad 9 and before)."""
    return {n[1]: str(n[2]) for n in find_all(board, 'net') if len(n) > 2}


def item_nets(board):
    """{uuid: net} of a parsed board's pads and copper, to tell which net a finding is on."""
    table, out = _net_table(board), {}
    for item in split(board)[1].values():
        for node in [item, *(find_all(item, 'pad') if item[0] == 'footprint' else [])]:
            if uuid_of(node) and _net(node, table):
                out[uuid_of(node)] = _net(node, table)
    return out


def moves_copper(change):
    """Whether a board's zones have to be filled again after a change."""
    if change.type in COPPER:
        return True
    if change.type == 'footprint':
        return change.op != 'update' or any(
            e.path.split()[0] in MOVES or e.path.startswith('fp_') for e in change.edits)
    if not change.type.startswith('gr_'):
        return False
    # an update doesn't say the layer it is on
    whole = change.old or change.new or '"Edge.Cuts"'
    return '.Cu"' in whole or '"Edge.Cuts"' in whole


def connects(change):
    """Whether a change to a sheet can change its nets: not one to a part's fields."""
    if change.type in ('text', 'text_box', 'polyline', 'rectangle', 'circle', 'image', 'table',
                       'library_footprint'):
        return False
    if change.type == 'library_symbol':
        return change.op == 'update'                            # its pins may move
    return change.type != 'symbol' or change.op != 'update' or any(
        e.path.split()[0] in SYMBOL_PINS or e.path == 'property "Reference"' for e in change.edits)


# ------------------------------------------------------------------ finding the changes
def compare(before, after, document):
    """[Change] from one parsed document to another, in the order of the file."""
    old_frame, old = contents(before, document)
    new_frame, new = contents(after, document)
    lost = sorted({k.split('#')[0] for k in old_frame.keys() | new_frame.keys()
                   if old_frame.get(k) != new_frame.get(k)})
    if lost or before[:1] != after[:1]:
        raise Unsupported(f'{document}: {", ".join(lost)} changed: an edit adds, updates and '
                          'removes items; the settings and layers of a file are changed in KiCad')
    table, out = _net_table(before), []

    def change(op, uuid, node, nets, **more):
        out.append(Change(
            op=op, document=document, uuid=uuid, type=kind_of(uuid, node), nets=sorted(nets),
            name=uuid[len(DEFINITION):] if uuid.startswith(DEFINITION) else name_of(node), **more))
    for uuid, a in old.items():
        b = new.get(uuid)
        if b is None:
            _not_a_sheet(a, document)
            change('remove', uuid, a, nets_of(a, table), old=exact(a))
        elif a != b:
            edits = _edits(a, b, document)
            if not edits:
                continue                                        # the same parts in another order
            touched = [e.path for e in edits]
            change('update', uuid, a, nets_of(a, table, touched) | nets_of(b, table, touched),
                   edits=edits)
    for uuid, b in new.items():
        if uuid not in old:
            _not_a_sheet(b, document)
            change('add', uuid, b, nets_of(b, table), new=exact(b))
    return out


def _not_a_sheet(item, document):
    if item[0] == 'sheet':
        raise Unsupported(f'{document}: sheet {name_of(item)}: a sheet is added to the '
                          'hierarchy, or taken out of it, in KiCad')


def _edits(a, b, document):
    if a[0] != b[0]:
        raise Unsupported(f'{document}: {uuid_of(a)} was a {a[0]} and is a {b[0]}')
    out, old, new = [], parts(a), parts(b)
    if atoms(a) != atoms(b):
        if len(atoms(a)) != len(atoms(b)):
            raise Unsupported(f'{document}: {a[0]} {name_of(a)}: another kind of item: remove '
                              'it and add the new one')
        out.append(Edit(path=ATOMS, old=_line(atoms(a)), new=_line(atoms(b))))
    for path in [*old, *(p for p in new if p not in old)]:
        if old.get(path) != new.get(path):
            if a[0] == 'sheet' and path == 'property "Sheetfile"':
                raise Unsupported(f'{document}: sheet {name_of(a)}: its file is changed in KiCad')
            out.append(Edit(path=path, old=_text(old.get(path)), new=_text(new.get(path))))
    return out


def _text(node):
    return None if node is None else exact(node)


def _line(values):
    return ' '.join(map(exact, values))


# ------------------------------------------------------------------ applying them
def apply(text, changes):
    """`text` of a document with `changes` made.  Stale unless each finds what it expects."""
    root = parse_nodes(text)
    items = contents(root)[1]
    cuts = []                                                   # (start, end, new text)
    for c in changes:
        item = items.get(c.uuid)
        if c.op == 'add':
            if item is not None:
                raise Stale(f'{c.document}: {c.uuid} is there already')
            node, entry = _parsed(c.new, c), c.uuid.startswith(DEFINITION)
            if (DEFINITION + str(node[1]) if entry else uuid_of(node)) != c.uuid \
                    or kind_of(c.uuid, node) != c.type:
                raise ValueError(f'{c.document}: the added {c.type} is not {c.uuid}')
            holder = find(root, 'lib_symbols') if entry and root[0] == 'kicad_sch' else None
            at = holder.spans[-1][1] if holder is not None else max(
                (x.end for k, x in items.items() if k.startswith(DEFINITION) == entry),
                default=root.spans[-1][1])
            depth = 1 if holder is None else 2
            cuts.append((at, at, '\n' + '\t' * depth + laid_out(node, depth)))
            continue
        if item is None or kind_of(c.uuid, item) != c.type:
            raise Stale(f'{c.document}: {c.type} {c.name or c.uuid} is not there any more')
        if c.op == 'remove':
            _expect(c, item, _parsed(c.old, c))
            cuts.append((_line_start(text, item.start), item.end, ''))
        for e in c.edits:
            cuts += _cuts(text, item, c, e)
    out, end, eol = [], 0, '\r\n' if '\r\n' in text else '\n'
    for start, stop, new in sorted(cuts, key=lambda x: x[:2]):
        if start < end:
            raise ValueError('the change set changes one place twice')
        out += [text[end:start], new.replace('\n', eol)]
        end = stop
    out = ''.join([*out, text[end:]])
    made = [(c.op, c.uuid, _paths(c)) for c in compare(root, parse(out), '')] if changes else []
    if sorted(made) != sorted((c.op, c.uuid, _paths(c)) for c in changes):
        raise ValueError(f'{changes[0].document}: the change set does not come out as it says')
    return out


def _paths(change):
    return sorted(e.path for e in change.edits)


def _parsed(text, change):
    try:
        return parse(text)
    except (ValueError, AssertionError, IndexError, TypeError) as e:
        raise ValueError(f'{change.document}: {change.uuid}: no node: {text!r}') from e


def _expect(change, found, expected):
    if found != expected:
        raise Stale(f'{change.document}: {change.type} {change.name or change.uuid} changed since')


def _line_start(text, at):
    """`at` moved back over the white space before it."""
    while at and text[at - 1].isspace():
        at -= 1
    return at


def _depth(text, at):
    """How far in the line of `at` is indented, in KiCad's tabs."""
    line = text[text.rfind('\n', 0, at) + 1:at]
    return len(line) - len(line.lstrip('\t'))


def _cuts(text, item, change, edit):
    if edit.path == ATOMS:
        old, new = (_parsed(f'({x or ""})', change) for x in (edit.old, edit.new))
        _expect(change, atoms(item), old)
        spans = [s for x, s in zip(item[1:], item.spans[1:]) if not isinstance(x, list)]
        return [(*s, exact(n)) for s, o, n in zip(spans, old, new) if o != n]
    node = parts(item).get(edit.path)
    _expect(change, node, None if edit.old is None else _parsed(edit.old, change))
    if edit.old is None:
        end, depth = item.spans[-1][1], _depth(text, item.start) + 1
        return [(end, end, '\n' + '\t' * depth + laid_out(_parsed(edit.new, change), depth))]
    if edit.new is None:
        return [(_line_start(text, node.start), node.end, '')]
    return _rewrite(text, node, _parsed(edit.new, change))


def _rewrite(text, node, new):
    """The cuts that turn a node into `new`: its differing atoms where the shape is the same."""
    if len(node) != len(new) or any(isinstance(a, list) != isinstance(b, list)
                                    for a, b in zip(node, new)):
        return [(node.start, node.end, laid_out(new, _depth(text, node.start)))]
    out = []
    for a, b, span in zip(node, new, node.spans):
        if isinstance(a, list):
            out += _rewrite(text, a, b)
        elif a != b or isinstance(a, Sym) != isinstance(b, Sym):
            out.append((*span, exact(b)))
    return out


def differences(found, wanted, derived=()):
    """(what `wanted` asks for and `found` lacks, what `found` has besides), as text: KiCad's
    own writing of the documents before and after must differ by the change set and nothing
    else.  `derived`: UUIDs of the zones that were filled again.  A library entry is compared
    as one: KiCad writes out its defaults, and keeps a sheet's copy only while it is used."""
    def rows(changes):
        out = {}
        for c in changes:
            entry = c.uuid.startswith(DEFINITION)
            if entry or c.op != 'update':
                out[c.document, c.uuid, c.op] = c
            for e in [] if entry else c.edits:
                path = 'at' if e.path == 'transform' else e.path     # KiCad 10's, 11's place
                if not (c.uuid in derived and path.startswith('filled_polygon')):
                    out[c.document, c.uuid, path] = c, e
        return out
    got, want = rows(found), rows(wanted)

    def says(rows, key):
        c = rows[key][0] if isinstance(rows[key], tuple) else rows[key]
        return f'{key[0]}: {c.type} {c.name or c.uuid}: {key[2]}'
    wrong = [k for k in want.keys() & got.keys() if isinstance(want[k], tuple)
             and _value(want[k][1]) != _value(got[k][1])]

    def counts(key, *ops):
        return not key[1].startswith(DEFINITION) or key[2] in ops
    lost = [k for k in want.keys() - got.keys() if counts(k, 'add')]
    return (sorted(says(want, k) for k in [*lost, *wrong]),
            sorted(says(got, k) for k in got.keys() - want.keys() if counts(k, 'update')))


def _value(edit):
    """What an edit sets, however the file is formatted: a field's value, an item's own text."""
    if edit.path == ATOMS or edit.new is None:
        return edit.new
    return parse(edit.new)[:3] if edit.path.startswith('property') else None


# ------------------------------------------------------------------ the script's side
class Item:
    """One item of a document, for a script to read and change.  `node` is its tree
    (kicad_harness.sexpr), which can be changed directly too."""

    def __init__(self, document, node):
        self.document, self.node = document, node

    type = property(lambda self: str(self.node[0]))
    uuid = property(lambda self: uuid_of(self.node))
    name = property(lambda self: name_of(self.node))
    ref = property(lambda self: self.field('Reference'))
    value = property(lambda self: self.field('Value'))

    def field(self, name):
        """The value of a field, or None."""
        found = field(self.node, name)
        return None if found is None else str(found[_at_name(found) + 1])

    def set(self, name, value):
        """Set a field the item has."""
        found = field(self.node, name)
        if found is None:
            raise KeyError(f'{self.type} {self.name} has no field {name}')
        found[_at_name(found) + 1] = str(value)

    def move(self, x, y):
        """Put a footprint at (x, y), mm on the page.  Its angle and side stay."""
        if self.type != 'footprint':
            raise Unsupported(f'{self.type} {self.name}: only a footprint is moved this way')
        place = find(self.node, 'transform')
        at = find(place, 'translate') if place else footprint_at(self.node)
        at[1:3] = [x, y]


@dataclass
class Edited:
    """What a call of ctx.sch or ctx.library changed."""
    changed: list                    # [(document, uuid)]: the items, by identity
    affected: list                   # [Instance]: every place where that shows
    ref: str = ''                    # of a new part; the lowest one, on a sheet used repeatedly


class EditContext:
    """What edit(ctx) gets: the project as it is now, staged in `folder`.

        ctx.set('R1', 'Value', '11k')             # on its symbol and its footprint
        ctx.sch.add_symbol('Device:C', beside='U1', value='100n'), ctx.sch.connect('C1.1', 'U1.3')
        ctx.library.update('parts:CAP', symbol)   # a library of the project's own
        ctx.pcb.sync()                            # the board as the schematic has it now
        ctx.footprint('R1').move(112.5, 60)
        ctx.items('segment')[0].node              # any item, as a tree
        ctx.item(uuid), ctx.remove(item), ctx.add(ctx.board, S('gr_text', ...))

    `board` and `sheets` name the files.  A script can also write the staged files itself
    (kicad_harness.sheet.Schematic.open(ctx.path(ctx.sheets[0])) ... save())."""

    def __init__(self, folder, project, documents, live=False, libraries=None):
        self.folder, self.project, self.live = str(folder), project, live
        self.libraries = libraries or {}                        # {path: text}: the project's own
        self.name = project.config.name
        self._docs = documents                                  # {path: text}
        self._trees = {path: parse(text) for path, text in documents.items()}
        self.board = next((p for p in documents if p.endswith('.kicad_pcb')), None)
        self.sheets = [p for p in documents if p.endswith('.kicad_sch')]

    @cached_property
    def sch(self):
        """Parts and connections on the sheets (sheet.SchematicEdit)."""
        from .sheet import SchematicEdit
        return SchematicEdit(self)

    @cached_property
    def library(self):
        """The project's own symbol and footprint libraries (libraries.LibraryEdit)."""
        from .libraries import LibraryEdit
        return LibraryEdit(self)

    @cached_property
    def pcb(self):
        """The board against the schematic (pcb.sync.BoardEdit)."""
        from .pcb.sync import BoardEdit
        return BoardEdit(self)

    def path(self, document):
        return os.path.join(self.folder, document)

    def tree(self, document):
        return self._trees[document]

    def items(self, type=None, document=None):
        """The items of a type, on the board and every sheet or in one document."""
        docs = [document] if document else self._trees
        return [Item(d, n) for d in docs for n in split(self._trees[d], d)[1].values()
                if type in (None, n[0])]

    def item(self, uuid):
        found = next((i for i in self.items() if i.uuid == uuid), None)
        if found is None:
            raise KeyError(f'no item {uuid}')
        return found

    def footprint(self, ref):
        found = self.items('footprint', self.board) if self.board else []
        found = [i for i in found if i.ref == ref]
        if len(found) != 1:
            raise KeyError(f'{len(found)} footprints {ref} on the board')
        return found[0]

    def symbols(self, ref, scope=None):
        """The symbols of a part (its reference, or an instance's path), one per unit.  Shared
        when the sheet is used more than once, as a change shows in every copy: scope='all'
        means them all, and a list of references names them."""
        return [self.item(u) for u in dict.fromkeys(
            row['uuid'] for row in self.sch.select(ref, scope))]

    def set(self, ref, field, value, scope=None):
        """Set a field of a part, on its symbol and on its footprint where they have it.
        `scope` as symbols() takes it."""
        items, refs = [], {ref}
        try:
            rows = self.sch.select(ref, scope) if self.sheets else []
        except KeyError:                                        # a part of the board alone
            rows = []
        if rows:
            if field == 'Footprint':
                self.sch.fits(rows, value)
            items = [self.item(u) for u in dict.fromkeys(row['uuid'] for row in rows)]
            refs |= {row['ref'] for row in rows}
        if self.board:
            items += [i for i in self.items('footprint', self.board) if i.ref in refs]
        items = [i for i in items if i.field(field) is not None]
        if not items:
            raise KeyError(f'{ref} has no field {field}')
        for i in items:
            i.set(field, value)

    def add(self, document, node):
        """Add an item (a tree, or its text) to a document; returns it, with a UUID."""
        node = parse(node) if isinstance(node, str) else node
        if uuid_of(node) is None:
            node.append(S('uuid', str(uuid4())))
        self._trees[document].append(node)
        return Item(document, node)

    def remove(self, item):
        tree = self._trees[item.document]
        tree[:] = [n for n in tree if n is not item.node]

    def staged(self, path):
        """(the tree before, the tree now, the text of its file when the script wrote it, else
        None) of a document.  Changed both ways neither is taken: one would undo the other."""
        text, after = self._docs[path], self._trees[path]
        before = parse(text)
        with open(self.path(path), encoding='utf-8', newline='') as f:
            written = f.read()
        if written == text:
            return before, after, None
        if before != after:
            raise Unsupported(f'{path}: changed through ctx and as a file: do one. '
                              'ctx.sch.sheet() draws on the sheets that ctx has')
        return before, parse(written), written

    def text(self, path):
        """A document as the edit would write it now."""
        before, after, written = self.staged(path)
        if written is not None or before == after:
            return written if written is not None else self._docs[path]
        return apply(self._docs[path], compare(before, after, path))

    def changes(self):
        """[Change] made so far: in the trees, or in a staged file that the script wrote."""
        used, out = vars(self), []
        if 'sch' in used:
            self.sch.settle()
        for path in self._docs:
            before, after, _ = self.staged(path)
            out += compare(before, after, path)
        made = self.library.made if 'library' in used else ()
        for c in out:
            if c.type == 'library_symbol' and c.op == 'update' and (c.document, c.uuid) not in made:
                raise Unsupported(f'{c.document}: its copy of {c.name} is changed: change the '
                                  'symbol in its library, with ctx.library.update()')
        return out + (self.library.changes() if 'library' in used else [])
