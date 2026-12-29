"""The board brought up to date with its schematic: `ctx.pcb` of `kh edit`, and `kh pcb sync`.

    ctx.pcb.delta()                      # what differs; changes nothing
    done = ctx.pcb.sync(remove=['C7'])   # make it so
    done.handoff                         # what has to be placed and routed before it is written

A footprint belongs to the symbol that its (path ...) leads to, the UUIDs of the sheets and of the
symbol; its reference is only a hint in a message.  What keeps its symbol keeps its UUIDs, place,
side, lock and texts.  Copper takes the new name of a net whose pads all have it, and stays as it
is otherwise: where a net was parted or joined, the handoff says what is short or open.

KiCad has no call for its Update PCB from Schematic outside of the editor, and kicad-python loses
part of a footprint that it updates.  So this changes the board's tree, takes library footprints
as KiCad itself reads and flips them (ipc.native_text), and leaves the verdict to KiCad's schematic
parity and DRC (transaction.validate).  The netlist is KiCad's too, of the sheets as the edit has
them."""
import copy
import math
import os
import tempfile
from collections import Counter
from fnmatch import fnmatchcase
from functools import cached_property
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from typing import Literal, Optional
from uuid import uuid4

import shapely
from pydantic import Field
from shapely.geometry import Point

from ..changes import Item, Strict, Unsupported, uuid_of
from ..ids import uid
from ..libraries import footprint_file
from ..schematic import natural
from ..sexpr import S, Sym, exact, find, find_all, footprint_at, parse
from .netlist import netlist
from .parts import module, owners, reference, replace, ungroup
from .routes import Copper

NC = 'unconnected-('                    # what KiCad names the net of a pin without a connection
FLAGS = ('dnp', 'exclude_from_bom')     # attributes of a footprint that its symbol decides
OWN = ('property', 'pad', 'zone', 'group', 'dimension', 'image', 'table', 'point', 'barcode')
# what a footprint keeps when it gets another from the library
KEPT = ('uuid', 'locked', 'placed', 'at', 'transform', 'layer', 'path', 'sheetname', 'sheetfile',
        'property', 'component_classes', 'units', 'version', 'generator', 'generator_version')
UNTURNED = ('fp_text_box', 'table', 'dimension', 'image', 'barcode')
FRAME = ('version', 'generator', 'generator_version', 'general', 'paper', 'layers')
AUTO_TEXT = ('${REFERENCE}', '${VALUE}', '%R', '%V')
BELOW, APART = 5.0, 1.0                 # mm from the board to the new parts, and between them


# ------------------------------------------------------------------ what differs
class Added(Strict):
    ref: str
    path: str = Field(description='of its symbol')
    footprint: str
    value: str


class Reannotated(Strict):
    uuid: str
    old: Optional[str]
    new: str


class Value(Strict):
    """A field, attribute or pin name that the schematic has otherwise (None: not there)."""
    uuid: str
    ref: str
    field: str
    old: Optional[str]
    new: Optional[str]


class Swap(Strict):
    uuid: str
    ref: str
    old: str
    new: str


class NetChange(Strict):
    """rename: all the pads of one net have one new net, and nothing else is on it.  split: the
    pads of one net are on several now; merge: those of several on one; rewired: both.  joined,
    left: pads that had no connection got one, or lost theirs."""
    kind: Literal['rename', 'split', 'merge', 'rewired', 'joined', 'left']
    old: list[str]
    new: list[str]
    pads: list[str] = Field(description='U1.3 ...: those whose net has another name now')


class Removed(Strict):
    uuid: str
    ref: str
    footprint: str
    asked: bool = Field(description='named in `remove`; otherwise the sync is refused')


class Kept(Strict):
    uuid: str
    ref: str
    why: str


class Unresolved(Strict):
    """What a sync is refused for.  kind: ambiguous, link, removal, annotation, no_footprint,
    library or pads."""
    kind: str
    message: str
    fix: str
    footprints: list[str] = Field(default_factory=list, description='UUIDs on the board')
    symbols: list[str] = Field(default_factory=list, description='references in the schematic')


class Delta(Strict):
    """What a board lacks of its schematic, by symbol identity."""
    added: list[Added] = Field(default_factory=list)
    reannotated: list[Reannotated] = Field(default_factory=list)
    values: list[Value] = Field(default_factory=list)
    swapped: list[Swap] = Field(default_factory=list)
    nets: list[NetChange] = Field(default_factory=list)
    removed: list[Removed] = Field(default_factory=list)
    unresolved: list[Unresolved] = Field(default_factory=list)
    kept: list[Kept] = Field(default_factory=list, description='footprints without a symbol that '
                             'stay: no difference')
    notes: list[str] = Field(default_factory=list)

    @property
    def empty(self):
        return not (self.added or self.reannotated or self.values or self.swapped or self.nets
                    or self.removed or self.unresolved)

    def text(self):
        rows = [f'add {a.ref} {a.value} {a.footprint}' for a in self.added]
        rows += [f'renumber {r.old} -> {r.new}' for r in self.reannotated]
        rows += [f'{v.ref} {v.field}: {v.old or "(none)"} -> {v.new or "(none)"}'
                 for v in self.values]
        rows += [f'{s.ref} footprint: {s.old} -> {s.new}' for s in self.swapped]
        rows += [f'net {n.kind}: {", ".join(n.old) or "(none)"} -> {", ".join(n.new)} '
                 f'[{" ".join(n.pads)}]' for n in self.nets]
        rows += [f'remove {r.ref} {r.footprint}' for r in self.removed]
        return '\n'.join([*(rows or ['the board has what the schematic has']),
                          *(f'note: {n}' for n in self.notes)])


class Refused(Unsupported):
    """The board can't follow the schematic without a decision; nothing was changed.  `delta`
    has all that was found."""

    def __init__(self, delta):
        super().__init__('; '.join(u.message for u in delta.unresolved))
        self.delta = delta


# ------------------------------------------------------------------ what is left to do
class Spot(Strict):
    net: str
    at: list[float] = Field(description='page mm')
    layers: list[str]


class PadChange(Strict):
    """A pad that moved, came, went, or is on a net its old copper is not."""
    part: str = Field(description="its footprint's UUID")
    ref: str
    pad: str
    old: Optional[Spot] = None
    new: Optional[Spot] = None
    copper: list[str] = Field(default_factory=list, description='UUIDs of the tracks, vias and '
                              'zones that met it before')


class Place(Strict):
    """A new footprint, parked off the board."""
    uuid: str
    ref: str
    footprint: str
    at: list[float]


class Open(Strict):
    """A net in pieces.  `broken`: by this edit; otherwise it was open before."""
    net: str
    groups: list[list[str]] = Field(description='the pads that are joined, piece by piece')
    broken: bool


class Short(Strict):
    """Copper of one net on a pad that has another now."""
    net: str
    part: str
    pad: str
    pad_net: str
    copper: list[str]


class Loose(Strict):
    """A track or via that ends where its pad was."""
    net: str
    uuid: str
    at: list[float]


class Handoff(Strict):
    """What placement and routing have to repair before the board can be written; the input of
    an incremental repair.  Every UUID is one of the board after the sync."""
    version: Literal[1] = 1
    place: list[Place] = Field(default_factory=list)
    pads: list[PadChange] = Field(default_factory=list)
    open: list[Open] = Field(default_factory=list)
    shorts: list[Short] = Field(default_factory=list)
    loose: list[Loose] = Field(default_factory=list)
    nets: list[str] = Field(default_factory=list, description='all that is affected')
    locked: list[str] = Field(default_factory=list, description='of the copper named here, what '
                              'is locked')

    @property
    def needed(self):
        return bool(self.repairs())

    def repairs(self):
        """[what is to be done], as text."""
        rows = [f'{p.ref} is new and has no place on the board yet' for p in self.place]
        rows += [f'{o.net} is open: ' + ' | '.join(' '.join(g) for g in o.groups)
                 for o in self.open if o.broken]
        rows += [f'{s.pad} is on {s.pad_net or "no net"} now, and copper of {s.net or "no net"} '
                 f'still joins it: {", ".join(s.copper)}' for s in self.shorts]
        rows += [f'copper of {x.net} ends at ({x.at[0]:g}, {x.at[1]:g}), where its pad was: '
                 f'{x.uuid}' for x in self.loose]
        return rows


class Synced(Strict):
    """What ctx.pcb.sync() did, and what it leaves to do."""
    delta: Delta
    handoff: Handoff


# ------------------------------------------------------------------ reading
def _link(fp):
    found = find(fp, 'path')
    return str(found[1]) if found and len(found) > 1 else ''


def _net(node):
    found = find(node, 'net')
    return str(found[-1]) if found and len(found) > 1 else ''


def _put_net(node, net):
    if net:
        replace(node, 'net', net)
        if find(node, 'net_name'):
            replace(node, 'net_name', net)
    else:
        node[:] = [x for x in node if not (isinstance(x, list) and x[0] in ('net', 'net_name'))]


def _numbers(fp):
    return {str(p[1]) for p in find_all(fp, 'pad')} - {''}


def _angle(fp):
    return (footprint_at(fp) + [0])[3]


def _open(net):
    """Whether a pad on this net is connected to nothing."""
    return not net or net.startswith(NC)


def _most(nets):
    """The net that most pads of a Counter have, a real one first."""
    return min(nets, key=lambda n: (_open(n), -nets[n], n))


def _uuids(node):
    out = set()
    for x in node:
        if isinstance(x, list):
            out |= {str(x[1])} if x[:1] == ['uuid'] and len(x) > 1 else _uuids(x)
    return out


def _alike(a, b):
    """Whether two nodes are the same but for the order of their children."""
    form = lambda n: ([x for x in n if not isinstance(x, list)],
                      sorted((x for x in n if isinstance(x, list)), key=repr))
    return form(a) == form(b)


def _texts(fp):
    return {str(t[2]) for t in find_all(fp, 'fp_text') if t[1] == 'user'}


# ------------------------------------------------------------------ a part from its symbol
def wants(fp, ref, c, pins, pads=True):
    """[(kind, name, old, new)] that a footprint lacks of its symbol, besides its reference and
    nets.  `pads`: the names and types of the pins too."""
    from ._shared.parts import SKIP_FIELDS
    item, props, out = Item('', fp), c['props'], []
    want = {'Value': c['value']}
    want.update({k: v for k, v in (('Datasheet', c['datasheet']), ('Description',
                                                                   c['description']))
                 if v not in ('', '~')})
    want.update({k: v for k, v in props.items()
                 if k not in SKIP_FIELDS and not k.startswith('ki_')})
    for k, v in c['fields'].items():                 # emptied in the schematic
        if v in ('', '~') and k not in ('Footprint', 'Reference', 'Value') \
                and item.field(k) not in (None, '', '~'):
            want[k] = v
    out += [('field', k, item.field(k), str(v)) for k, v in want.items() if item.field(k) != v]
    attr = find(fp, 'attr') or []
    out += [('flag', k, 'yes' if k in attr else 'no', 'yes' if k in props else 'no')
            for k in FLAGS if (k in attr) != (k in props)]
    for key, right in (('sheetname', (c['sheet'], props.get('Sheetname', ''))),
                       ('sheetfile', (props.get('Sheetfile', ''),))):
        node = find(fp, key)
        if node and str(node[1]) not in right:       # KiCad has the path, ctx.place() a name
            out.append(('sheet', key, str(node[1]), str(right[0])))
    for pad in find_all(fp, 'pad') if pads else []:
        names = pins.pins.get((ref, str(pad[1])), ('', ''))
        for key, new in zip(('pinfunction', 'pintype'), names):
            old = str((find(pad, key) or [0, ''])[1])
            if old != new:
                out.append(('pad', f'pad {pad[1]} {key}', old, new))
    return list(dict.fromkeys(out))


def bring(fp, kind, name, new):
    """Make one of wants() so."""
    if kind == 'field':
        item = Item('', fp)
        if item.field(name) is not None:
            return item.set(name, new)
        back = find(fp, 'layer')[1] == 'B.Cu'
        turn = _angle(fp)
        effects = S('effects', S('font', S('size', 1, 1), S('thickness', 0.15)),
                    *([S('justify', Sym('mirror'))] if back else []))
        fp.append(S('property', name, new, S('at', 0, 0, turn),
                    S('layer', 'B.Fab' if back else 'F.Fab'), S('hide', Sym('yes')),
                    S('uuid', uid(uuid_of(fp), name)), effects))
    elif kind == 'flag':
        attr = find(fp, 'attr')
        if attr is None:
            fp.append(attr := S('attr'))
        attr[:] = [x for x in attr if x != name] + [Sym(name)] * (new == 'yes')
        if len(attr) == 1:
            fp[:] = [x for x in fp if x is not attr]
    elif kind == 'sheet':
        replace(fp, name, new)
    else:
        number, key = name.removeprefix('pad ').rsplit(' ', 1)
        for pad in find_all(fp, 'pad'):
            if str(pad[1]) == number:
                pad[:] = [x for x in pad if not (isinstance(x, list) and x[0] == key)]
                if new:
                    pad.append(S(key, new))


def _identify(fp, key, taken, pads):
    """Give a library footprint and its parts the UUIDs that they have on the board: the same
    each time for one symbol, and for a pad that of `pads`, {number: [UUIDs]}, it takes over."""
    new, seen = {}, Counter()
    for i, node in enumerate(x for x in fp if isinstance(x, list) and (
            x[0] in OWN or str(x[0]).startswith('fp_'))):
        here = uid(*key, i)
        if here in taken:
            here = str(uuid4())
        if node[0] == 'pad':
            old, k = pads.get(str(node[1]), []), seen[str(node[1])]
            here = k < len(old) and old[k] or here
            seen[str(node[1])] += 1
        new[uuid_of(node)] = here
        replace(node, 'uuid', here)
    for g in find_all(fp, 'group'):
        members = find(g, 'members') or [None]
        members[1:] = [new.get(m, m) for m in members[1:]]
    own = uid(*key)
    replace(fp, 'uuid', str(uuid4()) if own in taken else own)


def _turn(fp, by):
    """Turn a footprint of KiCad's own writing: a pad and a text have their angle on the page
    there, and all the rest is in the footprint's frame."""
    for x in fp:
        if by and isinstance(x, list) and x[0] in ('pad', 'property', 'fp_text'):
            at = find(x, 'at')
            angle = ((at[3] if len(at) > 3 else 0) + by) % 360
            # KiCad leaves out a pad's 0, and writes a text's
            at[3:] = [int(angle) if angle == int(angle) else angle] if angle or x[0] != 'pad' \
                else []


def _swapped(old, new, library_texts):
    """The footprint `new` in the place of `old`, with what the user and the board gave it."""
    _turn(new, (_angle(old) - _angle(new)) % 360)
    fields = {str(p[1]) for p in find_all(old, 'property')}
    texts = library_texts | _texts(new) | set(AUTO_TEXT)
    out = [old[0], new[1]]
    out += [x for x in old[2:] if not isinstance(x, list) or x[0] in KEPT
            or x[0] == 'fp_text' and x[1] == 'user' and str(x[2]) not in texts
            or x[1:] == ['no'] and find(new, x[0]) is None]
    out += [x for x in new[2:] if isinstance(x, list) and (
        str(x[1]) not in fields if x[0] == 'property' else x[0] not in KEPT)
            and not (x[1:] == ['no'] and find(old, x[0]) is None)]
    flags = [x for x in find(old, 'attr') or [] if x in (*FLAGS, 'exclude_from_pos_files')]
    attr = find(out, 'attr')
    if attr is None and flags:
        out.append(attr := S('attr'))
    for x in flags:
        if x not in attr:
            attr.append(x)
    if attr and set(attr) == set(find(old, 'attr') or []):       # another order is no edit
        attr[:] = find(old, 'attr')
    return out


# ------------------------------------------------------------------ the plan
class Plan:
    """How the board of `tree` follows a schematic, given as netlist() gives it.  `delta`: what
    differs; apply() makes it so.  library(footprint id) loads one, or gives None."""

    def __init__(self, tree, comps, pins, library, remove=()):
        self.tree, self.comps, self.pins, self.library = tree, comps, pins, library
        self.delta = Delta()
        self.nets = {}                                  # {ref: {pad number: net}}
        for (ref, number), net in pins.items():
            self.nets.setdefault(ref, {})[number] = str(net)
        self.pairs, self.gone, self.new = [], [], []    # [(footprint, ref)], [footprint], [ref]
        self.fresh = {}                                 # {ref: the library's footprint for it}
        self.now = {}                                   # {(footprint UUID, pad number): net}
        self._match(remove)
        self._compare()

    def _stop(self, kind, message, fix, footprints=(), symbols=()):
        self.delta.unresolved.append(Unresolved(
            kind=kind, message=message, fix=fix, symbols=list(symbols),
            footprints=[str(uuid_of(fp)) for fp in footprints]))

    def _match(self, remove):
        d, fps = self.delta, find_all(self.tree, 'footprint')
        parts = {r: c for r, c in self.comps.items() if 'exclude_from_board' not in c['props']}
        for ref in sorted({*self.pins.repeated, *(r for r in parts if r.endswith('?'))},
                          key=natural):
            self._stop('annotation', f'{ref} is not one part of the schematic: it is there more '
                       'than once, or not numbered', 'annotate the schematic first', (), [ref])
        leads = {path: ref for ref, c in parts.items() for path in c['paths']}
        found, others = {}, []
        for fp in fps:
            ref = leads.get(_link(fp))
            (others if ref is None else found.setdefault(ref, [])).append(fp)
        asked = self._targets(remove, fps, found)
        for ref, own in found.items():
            stay = [fp for fp in own if id(fp) not in asked]
            if len(stay) == 1:
                self.pairs.append((stay[0], ref))
            else:
                self._stop('ambiguous', f'{len(stay)} footprints on the board are {ref}: '
                           + ', '.join(f'{reference(fp)} {uuid_of(fp)}' for fp in stay),
                           'name the UUIDs of the ones to take off in remove', stay, [ref])
        missing, claimed = {r for r in parts if r not in found}, set()
        for fp in fps:
            ref, stray = str(reference(fp)), any(fp is x for x in others)
            named = dict(uuid=str(uuid_of(fp)), ref=ref)
            if id(fp) in asked:
                self.gone.append(fp)
                d.removed.append(Removed(**named, footprint=str(fp[1]), asked=True))
            elif stray and ref in missing:
                claimed.add(ref)
                self._stop('link', f'{ref}: the board has one that leads to no symbol, and the '
                           f'schematic one that has no footprint ({fp[1]}, '
                           f'{self.comps[ref]["footprint"] or "none"}). The same part?',
                           'if so, link it in KiCad (Update PCB from Schematic, re-link by '
                           f"reference); if not, remove=['{ref}'] replaces it", [fp], [ref])
            elif stray and 'board_only' in (find(fp, 'attr') or ()):
                d.kept.append(Kept(**named, why='marked as not in the schematic'))
            elif stray and _link(fp):
                d.removed.append(Removed(**named, footprint=str(fp[1]), asked=False))
                self._stop('removal', f'{ref}: the schematic has no symbol for it any more',
                           f"remove=['{ref}'] (--remove {ref}) takes it off the board. To keep "
                           "it, mark it 'Not in schematic' in KiCad", [fp])
            elif stray:
                d.kept.append(Kept(**named, why='never linked to a symbol'))
        self.new = sorted(missing - claimed, key=natural)

    def _targets(self, remove, fps, found):
        """{id} of the footprints to take off, by reference or UUID."""
        out, owner = {}, owners(self.tree)
        for name in remove:
            hits = [fp for fp in fps if name in (uuid_of(fp), reference(fp))]
            if len(hits) != 1:
                raise Unsupported(f'remove {name}: {len(hits)} footprints of that name on the '
                                  'board' + (', give the UUID of one' if hits else ''))
            out[id(hits[0])] = hits[0]
            node, group = hits[0], owner.get(uuid_of(hits[0]))
            while node is not None:                     # a group in a locked one is locked too
                if (find(node, 'locked') or [0, 'no'])[1] != 'no' or 'locked' in node:
                    raise Unsupported(f'remove {name}: it is locked: unlock it in KiCad first')
                node, group = group, group and owner.get(uuid_of(group))
        for ref, own in found.items():
            if all(id(fp) in out for fp in own):
                raise Unsupported(f'remove {ref}: its symbol is in the schematic, so it would come '
                                  'back: take the symbol out first')
        return out

    def _take(self, ref, had=None):
        """Load the library footprint of a part.  Its pads, or None when it can't be had."""
        fpid = str(self.comps[ref]['footprint'])
        if not fpid:
            self._stop('no_footprint', f'{ref} has no footprint in the schematic',
                       "give it one, or exclude it from the board, in the symbol's properties",
                       (), [ref])
            return None
        node = self.library(fpid)
        if node is None:
            self._stop('library', f'{ref}: footprint {fpid} is in no library of the project or of '
                       'KiCad', 'correct its Footprint field, or the fp-lib-table', (), [ref])
            return None
        pads, needed = _numbers(node), self.nets.get(ref, {})
        lost = [n for n in needed if n not in pads and (had is None or n in had)]
        if lost:
            self._stop('pads', f'{ref}: {fpid} has no pad {", ".join(sorted(lost, key=natural))} '
                       'for the pins of its symbol', 'choose a footprint with the same pad '
                       "numbers, or change the symbol's pins", (), [ref])
            return None
        self.fresh[ref] = node
        return pads

    def _compare(self):
        d, rows = self.delta, []
        for ref in self.new:
            c = self.comps[ref]
            if self._take(ref) is not None:
                d.added.append(Added(ref=ref, path=c['path'], footprint=str(c['footprint']),
                                     value=str(c['value'])))
        for fp, ref in sorted(self.pairs, key=lambda x: natural(x[1])):
            c, part, pads = self.comps[ref], str(uuid_of(fp)), _numbers(fp)
            if reference(fp) != ref:
                d.reannotated.append(Reannotated(uuid=part, old=reference(fp), new=ref))
            if c['footprint'] != fp[1]:
                pads = self._take(ref, pads) or pads
                if ref in self.fresh:
                    d.swapped.append(Swap(uuid=part, ref=ref, old=str(fp[1]),
                                          new=str(c['footprint'])))
            absent = sorted(self.nets.get(ref, {}).keys() - pads, key=natural)
            if absent:
                d.notes.append(f'{ref}: no pad for pin {", ".join(absent)}')
            d.values += [Value(uuid=part, ref=ref, field=name, old=old, new=new)
                         for _, name, old, new in wants(fp, ref, c, self.pins,
                                                        ref not in self.fresh)]
            for pad in find_all(fp, 'pad'):
                number = str(pad[1])
                if number in pads or not number:
                    new = self.nets.get(ref, {}).get(number, '')
                    self.now[part, number] = new
                    rows.append((f'{ref}.{number}', _net(pad), new))
        d.nets = self._net_changes(list(dict.fromkeys(rows)))

    @cached_property
    def copper(self):
        """The board's copper before."""
        return Copper(self.tree)

    def _net_changes(self, rows):
        """[NetChange] of [(pad, net before, net now)]."""
        out, up = [], {}

        def root(x):
            while up.setdefault(x, x) != x:
                x = up[x]
            return x

        def pads(which):
            return sorted({p for p, old, new in rows if old != new and which(old, new)},
                          key=natural)
        real = {(old, new) for _, old, new in rows if not _open(old) and not _open(new)}
        had, names = {old for old, _ in real}, {str(n) for n in self.pins.values()}
        # a net of the schematic that only copper or a part without a symbol has on the board
        real |= {(n, n) for n in self.copper.nets if n not in had and n in names and not _open(n)}
        for old, new in real:
            up[root(('old', old))] = root(('new', new))
        groups = {}
        for side, net in sorted(up):
            groups.setdefault(root((side, net)), {}).setdefault(side, []).append(net)
        for g in groups.values():
            old, new = g['old'], g['new']
            if old == new and len(old) == 1:
                continue
            kind = {(True, True): 'rename', (True, False): 'split', (False, True): 'merge',
                    (False, False): 'rewired'}[len(old) == 1, len(new) == 1]
            out.append(NetChange(kind=kind, old=old, new=new, pads=pads(
                lambda a, b: a in old and b in new)))
        for old, new in sorted({(a, b) for _, a, b in rows if a != b}):
            if _open(old) and _open(new):
                out.append(NetChange(kind='rename', old=[old] * bool(old), new=[new] * bool(new),
                                     pads=pads(lambda a, b: (a, b) == (old, new))))
        for net in sorted({b for _, a, b in rows if _open(a) and not _open(b)}):
            out.append(NetChange(kind='joined', old=[], new=[net], pads=pads(
                lambda a, b: _open(a) and b == net)))
        for net in sorted({a for _, a, b in rows if _open(b) and not _open(a)}):
            out.append(NetChange(kind='left', old=[net], new=[], pads=pads(
                lambda a, b: a == net and _open(b))))
        return out

    # -------------------------------------------------------------- applying it
    def follow(self):
        """({UUID: net} of the tracks, vias and zones, {(footprint UUID, pad): net} of the parts
        without a symbol) that take another net because the pads they join do.  Copper between
        pads that are apart now keeps its net while one of them has it: a short to repair."""
        cu, items, pads = self.copper, {}, {}
        lists = dict(t=cu.tracks, v=cu.vias, p=cu.pads)

        def now(key):
            if key[0] != 'p':
                return None
            p = cu.pads[key[1]]
            return self.now.get((p.part, p.num))
        for net in cu.nets:
            after = Counter(n for i, p in enumerate(cu.pads) if p.net == net
                            for n in [now(('p', i))] if n is not None)
            if not after or set(after) == {net}:
                continue
            nc, rest, to, bare = cu.net(net), net if net in after else _most(after), {}, []
            for x in self.tree[1:]:                     # lines and shapes on copper
                if isinstance(x, list) and str(x[0]).startswith('gr_') and _net(x) == net:
                    self._follows(items, uuid_of(x), net, rest, 'shape')
            fills = nc.of('f')
            for island in nc.islands(without=fills):
                nets = Counter(n for k in island for n in [now(k)] if n is not None)
                if not nets:
                    bare.append(island)
                to.update(dict.fromkeys(island, rest if not nets else net if net in nets
                                        else _most(nets)))
            for i, z in enumerate(cu.zones):
                if z.net != net or z.rule_area:
                    continue
                mine = [k for k, f in fills.items() if f.zone == i]
                reach = Counter(to[k] for f in mine for k in nc.adj[f]
                                if k in to and not any(k in b for b in bare))
                takes = net if net in after else _most(reach) if reach else rest
                self._follows(items, z.uuid, net, takes, 'zone')
                for island in bare:                     # a stitching via goes with its plane
                    if any(k in nc.adj[f] for f in mine for k in island):
                        to.update(dict.fromkeys(island, takes))
            for (kind, i), takes in to.items():
                item = lists[kind][i]
                if kind != 'p':
                    self._follows(items, item.uuid, net, takes, 'track or via')
                elif (item.part, item.num) not in self.now and takes != net:
                    pads[item.part, item.num] = takes
        return items, pads

    @staticmethod
    def _follows(items, uuid, net, takes, what):
        if takes != net:
            if not uuid:
                raise Unsupported(f'a {what} of {net} has no UUID: open and save the board in '
                                  'KiCad once')
            items[uuid] = takes

    def _from_library(self):
        """({ref: footprint} as KiCad writes them, on the side where the part stands and not
        turned, the version of KiCad's file format)."""
        from ..tools import kicad_command
        from . import ipc
        if not self.fresh:
            return {}, None
        taken, held = _uuids(self.tree), {ref: fp for fp, ref in self.pairs}
        refs, over = {}, []
        for ref, node in self.fresh.items():
            old, pads = held.get(ref), {}
            for p in find_all(old or [], 'pad'):
                pads.setdefault(str(p[1]), []).append(uuid_of(p))
            _identify(node, (self.comps[ref]['path'], node[1]), taken, pads)
            refs[uuid_of(node)] = ref
            if old and find(old, 'layer')[1] == 'B.Cu':
                over.append(uuid_of(node))
        frame = [x for x in self.tree[1:] if isinstance(x, list) and x[0] in FRAME]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'parts.kicad_pcb'
            path.write_text(exact(S('kicad_pcb', *frame, *self.fresh.values())), encoding='utf-8')
            made = parse(ipc.native_text(path, kicad_command(), flip=over))
        given, out = _uuids(list(self.fresh.values())), {}
        for fp in find_all(made, 'footprint'):
            for p in find_all(fp, 'property'):          # KiCad adds the fields that it lacks
                if uuid_of(p) not in given:
                    replace(p, 'uuid', uid(uuid_of(fp), p[1]))
            out[refs[uuid_of(fp)]] = fp
        return out, find(made, 'version')[1]

    def apply(self):
        """Make it so.  Returns {UUID: (x, y)} of the new footprints, which stand in a row below
        the board until they are placed.  Refused when `delta` has something unresolved."""
        if self.delta.unresolved:
            raise Refused(self.delta)
        tree, comps = self.tree, self.comps
        (items, pads), (made, version) = self.follow(), self._from_library()
        older = version is not None and version != (find(tree, 'version') or [0, None])[1]
        for ref, fp in made.items():
            stuck = [k for k in UNTURNED if find(fp, k)] if ref not in self.new else []
            held = next((old for old, r in self.pairs if r == ref), None)
            if older and find(fp, 'zone') or stuck and _angle(held) != _angle(fp):
                raise Unsupported(f'{ref}: {comps[ref]["footprint"]} has a '
                                  f'{"rule area" if older and find(fp, "zone") else stuck[0]}, '
                                  'which can not be put on this board from here: do it in KiCad'
                                  + (', or save the board in KiCad 11 once' if older else ''))
        for fp in self.gone:
            tree[:] = [x for x in tree if x is not fp]
        ungroup(tree, {uuid_of(fp) for fp in self.gone})
        for fp, ref in self.pairs:
            had = {uuid_of(p): p for p in find_all(fp, 'pad')} if ref in made else {}
            if ref in made:
                known = self.library(str(fp[1]))
                fp[:] = _swapped(fp, made[ref], _texts(known) if known else set())
            self._join(fp, ref)
            for i, x in enumerate(fp):                  # the same pad in another order is no edit
                if isinstance(x, list) and x[0] == 'pad' and _alike(x, had.get(uuid_of(x), [])):
                    fp[i] = had[uuid_of(x)]
        parked = self._park([(ref, made[ref]) for ref in self.new], older)
        for node in tree[1:]:
            if isinstance(node, list) and uuid_of(node) in items:
                _put_net(node, items[uuid_of(node)])
        for fp in find_all(tree, 'footprint'):
            for pad in find_all(fp, 'pad'):
                if (uuid_of(fp), str(pad[1])) in pads:
                    _put_net(pad, pads[uuid_of(fp), str(pad[1])])
        return parked

    def _join(self, fp, ref):
        """Give a footprint the reference, fields and nets of its symbol."""
        for kind, name, _, new in [('field', 'Reference', None, ref),
                                   *wants(fp, ref, self.comps[ref], self.pins)]:
            bring(fp, kind, name, new)
        for pad in find_all(fp, 'pad'):
            net = self.nets.get(ref, {}).get(str(pad[1]), '')
            if _net(pad) != net:
                _put_net(pad, net)

    def _park(self, new, older):
        from ..rules.board import board_outline
        if not new:
            return {}
        outline, out = board_outline(self.tree), {}
        boxes = [p.shape.bounds for p in self.copper.pads]
        boxes += [outline.bounds] if outline is not None else []
        x = min((b[0] for b in boxes), default=100.0)
        y = max((b[3] for b in boxes), default=95.0) + BELOW
        reach = {ref: _reach(fp) for ref, fp in new}
        y = round(y + max(reach.values()), 1)
        for ref, fp in new:
            c = self.comps[ref]
            fp[:] = [n for n in fp if not isinstance(n, list) or n[0] not in (
                'version', 'generator', 'generator_version', 'path', 'sheetname', 'sheetfile')]
            fp += [S('path', c['path']), S('sheetname', c['sheet']),
                   S('sheetfile', str(c['props'].get('Sheetfile', '')))]
            place = find(fp, 'transform')
            if older and place:                         # the file has KiCad 10's (at x y)
                place[:] = S('at', 0, 0)
            at = round(x + reach[ref], 1), y
            Item('', fp).move(*at)
            x = at[0] + reach[ref] + APART
            self._join(fp, ref)
            self.tree.append(fp)
            out[uuid_of(fp)] = at
        return out


def _reach(fp):
    """How far a footprint reaches from its origin, mm."""
    far = [1.0]
    for x in fp:
        if isinstance(x, list) and x[0] == 'pad' and find(x, 'at'):
            size = max(find(x, 'size')[1:3])
            far += [abs(v) + size / 2 for v in find(x, 'at')[1:3]]
        elif isinstance(x, list) and str(x[0]).startswith('fp_') and 'text' not in x[0]:
            nodes = [n for n in x if isinstance(n, list)]
            nodes += find_all(find(x, 'pts') or [], 'xy')
            far += [abs(v) for n in nodes if n[0] in ('start', 'mid', 'end', 'center', 'xy')
                    for v in n[1:3]]
    return max(far)


# ------------------------------------------------------------------ the handoff
def _spots(cu):
    """{(footprint UUID, pad number, which of that number): index in cu.pads}."""
    seen, out = Counter(), {}
    for i, p in enumerate(cu.pads):
        out[p.part, p.num, seen[p.part, p.num]] = i
        seen[p.part, p.num] += 1
    return out


def _shorts(cu, spots):
    """{(UUID of a track or via, its net, pad key)} that touch a pad of another net."""
    keys, out = {i: k for k, i in spots.items()}, set()
    for layer in cu.layers:
        pads = [(i, p) for i, p in enumerate(cu.pads) if layer in p.layers]
        items = [x for x in cu.tracks if x.layer == layer]
        items += [x for x in cu.vias if layer in x.layers]
        if pads and items:
            near = shapely.STRtree([p.shape for _, p in pads])
            for a, b in zip(*near.query([x.copper for x in items], predicate='intersects')):
                if items[a].net != pads[b][1].net:
                    out.add((items[a].uuid, items[a].net, keys[pads[b][0]]))
    return out


def _same_place(a, b):
    return (a.layers, a.form, a.kind) == (b.layers, b.form, b.kind) and all(
        abs(x - y) < 1e-6 for x, y in zip((*a.at, *a.size, a.rot), (*b.at, *b.size, b.rot)))


def _pieces(cu, net, spots):
    """[[pad key]]: the pads of a net, piece by piece."""
    keys = {i: k for k, i in spots.items()}
    out = [[keys[i] for kind, i in island if kind == 'p'] for island in cu.net(net).islands()]
    return [sorted(x) for x in out if x]


def apart(groups, home):
    """[(i, j)] of the pieces of a net ([pad key] each) that this edit has to join: they were
    one, or are of different nets, or new.  Two that were apart already are not of its making,
    whatever became of a third.  home: {pad key: (net, piece) before}."""
    had = [{home[k] for k in g if k in home} for g in groups]
    return [(i, j) for j, b in enumerate(had) for i, a in enumerate(had[:j])
            if a & b or not {net for net, _ in a} & {net for net, _ in b}]


def repairs(before, after, parked):
    """The Handoff between two trees of a board.  parked: {UUID: (x, y)} of the new parts."""
    old, new = Copper(before), Copper(after)
    was, now = _spots(old), _spots(new)
    turned = {}                                         # {net before: the nets of its pads now}
    for k in was.keys() & now.keys():
        turned.setdefault(old.pads[was[k]].net, set()).add(new.pads[now[k]].net)

    def followed(net):
        nets = turned.get(net, ())
        if len(nets) != 1 or not net:
            return net
        other, = nets
        return net if _open(net) and not _open(other) else other
    out, nets = Handoff(), {n for net in turned for n in [followed(net)] if n != net}
    ids = {('t', i): x.uuid for i, x in enumerate(old.tracks)}
    ids.update({('v', i): x.uuid for i, x in enumerate(old.vias)})
    ids.update({('f', i): old.zones[f.zone].uuid for i, f in enumerate(old.fills)})
    spot = lambda p: Spot(net=p.net, at=[round(v, 6) for v in p.at], layers=list(p.layers))
    stood = []                                          # the pads of out.pads as they were
    for k in [*was, *(k for k in now if k not in was)]:
        a = old.pads[was[k]] if k in was else None
        b = new.pads[now[k]] if k in now else None
        if a and b and followed(a.net) == b.net and _same_place(a, b):
            continue
        met = old.net(a.net).adj[('p', was[k])] if a and a.net else ()
        out.pads.append(PadChange(
            part=k[0], ref=(b or a).ref, pad=k[1], old=a and spot(a), new=b and spot(b),
            copper=sorted({ids[x] for x in met if x in ids})))
        stood.append(a)
        nets |= {followed(a.net)} if a else set()
        nets |= {b.net} if b else set()
    out.nets = sorted(n for n in nets if n)
    label = lambda k: f'{new.pads[now[k]].ref}.{k[1]}'

    home = {}
    for net in {old.pads[i].net for k, i in was.items() if k in now
                and new.pads[now[k]].net in nets} - {''}:
        for n, piece in enumerate(_pieces(old, net, was)):
            home.update({k: (net, n) for k in piece})
    for net in out.nets:
        groups = [] if _open(net) else _pieces(new, net, now)
        if len(groups) > 1:
            out.open.append(Open(net=net, broken=bool(apart(groups, home)), groups=sorted(
                sorted(dict.fromkeys(map(label, g)), key=natural) for g in groups)))

    known, met = {(c, k) for c, _, k in _shorts(old, was)}, {}
    for c, net, k in _shorts(new, now):
        if (c, k) not in known:
            met.setdefault((net, k), []).append(c)
    out.shorts = [Short(net=net, part=k[0], pad=label(k), pad_net=new.pads[now[k]].net,
                        copper=sorted(cs)) for (net, k), cs in sorted(met.items())]

    shorted = {c for s in out.shorts for c in s.copper}
    nodes = {x.uuid: ('t', i) for i, x in enumerate(new.tracks)}
    nodes.update({x.uuid: ('v', i) for i, x in enumerate(new.vias)})
    for c, pad in zip(out.pads, stood):
        for u in c.copper:
            if u in nodes and u not in shorted and u not in {x.uuid for x in out.loose}:
                out.loose += _loose(new, nodes[u], pad)
    named = {u for c in out.pads for u in c.copper} | shorted | {x.uuid for x in out.loose}
    out.locked = sorted(uuid_of(x) for x in after[1:] if isinstance(x, list)
                        and uuid_of(x) in named and (find(x, 'locked') or [0, 'no'])[1] == 'yes')
    out.place = [Place(uuid=u, ref=str(reference(fp)), footprint=str(fp[1]), at=list(at))
                 for fp in find_all(after, 'footprint') for u in [uuid_of(fp)]
                 for at in [parked.get(u)] if at and tuple(footprint_at(fp)[1:3]) == tuple(at)]
    return out


def _loose(cu, node, pad):
    """[Loose] of a track or via that met `pad`, a pad as it was, and nothing there now."""
    kind, i = node
    item = (cu.tracks if kind == 't' else cu.vias)[i]
    nc = cu.net(item.net)
    if kind == 'v':
        ends = [item.at] if len(nc.adj[node]) < 2 else []
    else:
        ends = [e for e in (item.a, item.b) if pad.shape.intersects(Point(e)) and not any(
            nc.geom(k, item.layer) is not None and nc.geom(k, item.layer).intersects(Point(e))
            for k in nc.adj[node])]
    return [Loose(net=item.net, uuid=item.uuid, at=list(ends[0]))] if ends else []


# ------------------------------------------------------------------ ctx.pcb of `kh edit`
class BoardEdit:
    """Brings the board of an edit up to date with the schematic, as the edit has both.

    A footprint that lost its symbol is taken off only when `remove` names it (reference or
    UUID).  What can't be told or would lose a connection raises Refused, with nothing changed.
    A handoff that needs repairs keeps the edit from being written until the same edit has made
    them: with repair(), or ctx.footprint('C3').move(x, y), ctx.add() and ctx.remove().

        ctx.pcb.sync()                               # or ctx.pcb.move('J1', dx_mm=5)
        done = ctx.pcb.repair()                      # places and routes what that left"""

    def __init__(self, ctx):
        self._ctx = ctx
        self._before, self._last = None, None           # the board before; the last netlist
        self._parked, self._gone = {}, []
        self._netlists, self._loaded = {}, {}
        self._moves, self._repairs = {}, []             # {UUID: repair.Moved}, [repair.Repaired]
        self._straightened = []                         # [repair.Straightened]

    def delta(self, remove=()):
        """The Delta of the board and the schematic, unresolved matters included."""
        return self._plan(remove).delta

    def sync(self, remove=()):
        """Bring the board up to date.  Returns Synced; a second call finds nothing to do."""
        plan, before = self._plan(remove), self._before
        if before is None:
            before = copy.deepcopy(plan.tree)
        if not plan.delta.empty:
            self._parked.update(plan.apply())
        self._before, self._last = before, (plan.comps, plan.pins)
        self._gone += [uuid_of(fp) for fp in plan.gone]
        return Synced(delta=plan.delta, handoff=self.handoff())

    def move(self, ref, dx_mm=0.0, dy_mm=0.0):
        """Move a part, by reference or UUID, on the page (dy_mm down).  Its angle, side and
        copper stay: repair() brings the copper after it.  Returns repair.Moved, with each pad
        before the edit and now."""
        from .joints import locked
        from .repair import Moved
        tree = self._board()
        found = [fp for fp in find_all(tree, 'footprint') if ref in (uuid_of(fp), reference(fp))]
        if len(found) != 1:
            raise KeyError(f'{len(found)} footprints {ref} on the board')
        (fp,), (x, y) = found, footprint_at(found[0])[1:3]
        uuid, to = uuid_of(fp), [round(x + dx_mm, 6), round(y + dy_mm, 6)]
        if not all(map(math.isfinite, to)):
            raise ValueError(f'{ref}: dx_mm and dy_mm are numbers of mm')
        if uuid in locked(tree):
            raise Unsupported(f'{ref} is locked, or in a locked group: unlock it in KiCad first')
        if find(fp, 'zone') and not find(fp, 'transform'):
            raise Unsupported(f'{ref} brings a rule area, which files of KiCad 10 and older have '
                              'on the page: open and save the board in KiCad 11 once')
        if self._before is None:
            self._before = copy.deepcopy(tree)
        Item('', fp).move(*(int(v) if v == int(v) else v for v in to))
        was = self._moves[uuid].old if uuid in self._moves else [x, y]
        self._moves[uuid] = Moved(uuid=uuid, ref=str(reference(fp)), old=was, new=to, pads=[
            p for p in self.handoff().pads if p.part == uuid])
        return self._moves[uuid]

    def repair(self, policy=None):
        """Place the parts that sync() added and bring the copper back to every pad that this edit
        changed, within limits: those of [project.repair] in kicad-harness.toml, or `policy`,
        {name: value} over them.  Returns repair.Repaired.  Not `done`, it has changed nothing
        and names what is in the way, and the edit is not written."""
        from .repair import repair, settings
        self._board()
        limits = settings(self._ctx.project, policy)
        self._repairs.append(repair(self._ctx, self._before or self._ctx.tree(self._ctx.board),
                                    self._parked, list(self._moves), limits))
        return self._repairs[-1]

    def straighten(self, nets=('*',)):
        """Lay each line of tracks that is at an odd angle or has bends to spare (rule R4) the
        straighter way that fits: between the same pads, vias and branches, on its layer, as wide
        as before.  nets: patterns of those to look at.  Locked tracks stay, and so does what the
        rule leaves alone.  Returns [repair.Straightened]; a second call finds nothing to do."""
        from ..rules.routing import spare_bends, track_room
        from .joints import locked
        from .repair import Straightened, seen
        from .straight import merged, redraw
        tree, done = self._board(), []
        fixed, view = locked(tree), seen(self._ctx.project, tree)
        room = track_room(view)
        patterns = [nets] if isinstance(nets, str) else nets
        wanted = lambda n: any(fnmatchcase(x, p) for x in (n, n.rsplit('/', 1)[-1])
                               for p in patterns)
        for _ in range(20):                                 # a line laid anew may make room for one
            had, laid = len(done), set()
            for line, new in spare_bends(view, room):
                mine = {t.uuid for t in line.tracks}
                # a track that two lines share is cut now: the other line waits for the next round
                if not wanted(line.net) or mine & (fixed | laid):
                    continue
                room.redraw(line, redraw(tree, line, new))
                laid |= mine
                done.append(Straightened(net=line.net, layer=line.layer,
                                         was=[list(p) for p in merged(line.points)],
                                         now=[list(p) for p in new]))
            if len(done) == had:
                break
            view = seen(self._ctx.project, tree)
        self._straightened += done
        return done

    def handoff(self, tree=None):
        """The Handoff as the board of the edit, or `tree`, is now: for zones, by the fills that
        it has."""
        if self._before is None:
            return Handoff()
        return repairs(self._before, self._ctx.tree(self._ctx.board) if tree is None else tree,
                       self._parked)

    def report(self, tree):
        """What the edit did to the board through ctx.pcb: `delta` of all its sync() calls (None
        without one), `repair` (repair.Report) of its moves and repairs, and `handoff`, what
        `tree` still needs.  None when it used neither."""
        if self._before is None and not self._repairs and not self._straightened:
            return None
        delta = made = None
        if self._last is not None:
            there = {uuid_of(fp) for fp in find_all(self._before, 'footprint')}
            delta = Plan(self._before, *self._last, self._library,
                         [u for u in self._gone if u in there]).delta
        if self._moves or self._repairs or self._straightened:
            from .repair import Report
            made = Report(moves=list(self._moves.values()), repairs=self._repairs,
                          straightened=self._straightened)
        return SimpleNamespace(delta=delta, repair=made, handoff=self.handoff(tree))

    def _board(self):
        """The board's tree, when it can be worked on."""
        ctx = self._ctx
        if not ctx.board:
            raise Unsupported('there is no board')
        if ctx.staged(ctx.board)[2] is not None:
            raise Unsupported(f'{ctx.board} was written as a file in this edit: use ctx.pcb first, '
                              'and change it through ctx')
        tree = ctx.tree(ctx.board)
        if find_all(tree, 'net'):
            raise Unsupported(f'{ctx.board} numbers its nets, as KiCad 9 and older do: open and '
                              'save it in KiCad 11 once')
        return tree

    def _plan(self, remove):
        ctx = self._ctx
        if not ctx.board or not ctx.sheets:
            raise Unsupported('a sync needs a board and a schematic: '
                              f'there is no {"schematic" if ctx.board else "board"}')
        return Plan(self._board(), *self._netlist(), self._library,
                    [remove] if isinstance(remove, str) else remove)

    def _netlist(self):
        """netlist() of the sheets as the edit has them now, staged or not."""
        ctx = self._ctx
        if 'sch' in vars(ctx):
            ctx.sch.settle()
        texts = {path: ctx.text(path) for path in ctx.sheets}
        key = tuple(texts.values())
        if key not in self._netlists:
            p = ctx.project
            rel = lambda path: os.path.relpath(path, p.root)
            with tempfile.TemporaryDirectory() as tmp:
                files = [p.pro, *(os.path.join(p.kicad_dir, f'{k}-lib-table')
                                  for k in ('sym', 'fp'))]
                for path in [*texts, *(rel(f) for f in files if os.path.exists(f))]:
                    os.makedirs(os.path.dirname(os.path.join(tmp, path)), exist_ok=True)
                    if path not in texts:
                        copyfile(os.path.join(p.root, path), os.path.join(tmp, path))
                for path, text in texts.items():
                    with open(os.path.join(tmp, path), 'w', encoding='utf-8', newline='') as f:
                        f.write(text)
                self._netlists[key] = netlist(os.path.join(tmp, rel(p.schematic)))
        return self._netlists[key]

    def _library(self, fpid):
        """A new copy of a library footprint, the project's as the edit has it; None without."""
        path = footprint_file(fpid, self._ctx.project.kicad_dir)
        if path is None:
            return None
        with open(path, encoding='utf-8') as f:
            key = path, f.read()
        if key not in self._loaded:
            self._loaded[key] = module(Path(path))
        node = copy.deepcopy(self._loaded[key])
        node[1] = fpid
        return node


PROGRAM = 'def edit(ctx):\n    ctx.pcb.sync(remove={!r})\n'       # `kh pcb sync`
STRAIGHTEN = 'def edit(ctx):\n    ctx.pcb.straighten({!r})\n'     # `kh pcb straighten`
