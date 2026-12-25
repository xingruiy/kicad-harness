"""Board files for the tests: made, edited and read as files, so that what KiCad and
kicad-harness make of them is judged from outside.  Positions are KiCad's page mm unless they
say (u, v), board mm from the corner at ORIGIN."""
import json
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from kicad_harness.pcb._ipc.library import board_text, encode, module, replace
from kicad_harness.sexpr import S, Sym, find, find_all, footprint_at, parse

ORIGIN = (100, 50)
FRONT_SMD = ('F.Cu', 'F.Mask', 'F.Paste')


def page(u, v):
    return ORIGIN[0] + u, ORIGIN[1] + v


# ------------------------------------------------------------------ read
def read_board(path):
    return parse(Path(path).read_text(encoding='utf-8'))


def field(fp, name):
    """A footprint's property node, or None."""
    return next((p for p in find_all(fp, 'property') if p[1] == name), None)


def part(tree, ref):
    return next(fp for fp in find_all(tree, 'footprint') if field(fp, 'Reference')[2] == ref)


def footprints(tree):
    """{ref: (library id, x, y, angle, layer, locked)} as a board file has them."""
    out = {}
    for fp in find_all(tree, 'footprint'):
        x, y, rot = (footprint_at(fp) + [0])[1:4]
        out[field(fp, 'Reference')[2]] = (fp[1], x, y, rot, find(fp, 'layer')[1],
                                          find(fp, 'locked') is not None)
    return out


def copper_items(tree, *skip):
    """A board file's tracks, vias and zones, without the zones' fills and the `skip` nodes."""
    return sorted(repr([x for x in item if not isinstance(x, list)
                        or x[0] not in ('filled_polygon', *skip)])
                  for kind in ('segment', 'arc', 'via', 'zone') for item in find_all(tree, kind))


def kicad_groups(tree):
    """{id: (name, sorted members)} of a board file's groups: references, else 'other'."""
    ref = {find(fp, 'uuid')[1]: field(fp, 'Reference')[2] for fp in find_all(tree, 'footprint')}
    return {find(g, 'uuid')[1]: (g[1], sorted(ref.get(m, 'other')
                                              for m in find(g, 'members')[1:]))
            for g in find_all(tree, 'group')}


# ------------------------------------------------------------------ write
def layout(node, depth=0):
    """A node's text with a line per child, as KiCad lays its files out: kicad-harness reads the
    layer table and the stack-up by their lines (pcb.setup).  Numbers keep all their digits,
    which sexpr.dump() rounds to 0.1 um."""
    if not any(isinstance(x, list) for x in node):
        return encode(node)
    out, nested = '(' + encode(node[0]), False
    for x in node[1:]:
        nested = nested or isinstance(x, list)
        out += '\n' + '\t' * (depth + 1) if nested else ' '
        out += layout(x, depth + 1) if isinstance(x, list) else encode(x)
    return out + '\n' + '\t' * depth + ')'


def save_board(path, tree):
    Path(path).write_text(layout(tree) + '\n', encoding='utf-8')


# ------------------------------------------------------------------ edit
@contextmanager
def edit_board(path):
    """A board file's tree, written back at the end of the block: an edit made outside of
    kicad-harness, as one in KiCad's editor is."""
    tree = read_board(path)
    yield tree
    save_board(path, tree)


def move(fp, x, y, rot=None):
    """Drag a footprint to (x, y), and turn it to `rot` if given."""
    place = find(fp, 'transform')
    if place is None:                            # KiCad 10's (at x y [degrees])
        at = find(fp, 'at')
        at[1:] = [x, y, *(at[3:] if rot is None else [rot])]
        return
    replace(place, 'translate', x, y)
    if rot is not None:
        replace(place, 'rotate', rot)


def add_part(tree, fp):
    """Put a library_part() or pad_part() on a board, its place written as the others' are."""
    if any(find(x, 'transform') is not None for x in find_all(tree, 'footprint')):
        at = find(fp, 'at')
        x, y, rot = (at + [0])[1:4]
        fp[fp.index(at)] = S('transform', S('translate', x, y), S('rotate', rot),
                             S('scale', 1, 1))
    tree.append(fp)


def set_field(fp, name, value):
    old = field(fp, name)
    if old is not None:
        old[2] = value
    else:
        fp.append(S('property', name, value, S('at', 0, 0, 0), S('layer', 'F.Fab'),
                    S('hide', Sym('yes')), S('effects', S('font', S('size', 1, 1)))))


# ------------------------------------------------------------------ make
def library_part(path, ref, at, rot=0, nets=None):
    """A .kicad_mod file as a footprint on a board.  nets: {pad number: net}.  It names no
    library, so DRC has nothing to compare it with."""
    fp = module(Path(path))
    fp[1] = Path(path).stem
    find(fp, 'at')[1:] = [*at, rot]
    field(fp, 'Reference')[2] = ref
    for pad in find_all(fp, 'pad'):              # a pad's angle in a board file is the page's
        place = find(pad, 'at')
        place[1:] = [*place[1:3], ((place[3] if len(place) > 3 else 0) + rot) % 360]
        if (nets or {}).get(pad[1]):
            replace(pad, 'net', nets[pad[1]])
    return fp


def pad_part(ref, at, pads):
    """A footprint of SMD pads alone: [(number, (x, y) from its centre, size, shape, layers,
    net or None)]."""
    def text(name, value, layer):
        return S('property', name, value, S('at', 0, 0, 0), S('layer', layer),
                 S('uuid', str(uuid4())), S('effects', S('font', S('size', 1, 1))))
    return S('footprint', 'Pads', S('layer', 'F.Cu'), S('uuid', str(uuid4())), S('at', *at),
             text('Reference', ref, 'F.SilkS'), text('Value', 'Pads', 'F.Fab'),
             S('attr', Sym('smd')),
             *(S('pad', number, Sym('smd'), Sym(shape), S('at', x, y), S('size', size, size),
                 S('layers', *layers), *([S('net', net)] if net else []),
                 S('uuid', str(uuid4())))
               for number, (x, y), size, shape, layers, net in pads))


def write_board(path, size, parts=(), layers=2):
    """A board file: an outline of `size` mm from ORIGIN (None: no outline) and `parts`.  Its
    nets are its pads'.  Returns the path as a string."""
    edge = [] if size is None else [
        S('gr_rect', S('start', *ORIGIN), S('end', *page(*size)),
          S('stroke', S('width', 0.1), S('type', Sym('solid'))), S('fill', Sym('no')),
          S('layer', 'Edge.Cuts'), S('uuid', str(uuid4())))]
    save_board(path, parse(board_text([*edge, *parts], layers)))
    return str(path)


# ------------------------------------------------------------------ intent
def net_intent(classes):
    """[intent.nets] tables for the nets of net classes given as dicts with a kind, current or
    max_skew: what the checks read, where the classes themselves are KiCad's."""
    fields = {'kind': 'kind', 'current': 'current_a', 'max_skew': 'max_skew_mm'}
    out = []
    for c in classes:
        rows = [f'{name} = {json.dumps(c[k])}' for k, name in fields.items() if k in c]
        out += ['\n'.join([f'[intent.nets.{json.dumps(net)}]', *rows, '']) for net in c['nets']
                if rows]
    return '\n'.join(out)


def region(name, u0, v0, u1, v1):
    """The rule area of a zone of [intent] on a board, as text: a rectangle, board (u, v) mm.
    It keeps nothing out."""
    pts = ' '.join('(xy {} {})'.format(*page(*p)) for p in ((u0, v0), (u1, v0), (u1, v1), (u0, v1)))
    allowed = ' '.join(f'({k} allowed)' for k in ('tracks', 'vias', 'pads', 'copperpour',
                                                  'footprints'))
    return (f'\t(zone (net "") (layers "F.Cu" "B.Cu") (uuid "{uuid4()}") (name "{name}") '
            f'(keepout {allowed}) (polygon (pts {pts})))\n')


# ------------------------------------------------------------------ the demo project
OWN_RULE = '(rule mine\n\t(constraint clearance (min 0.3mm)))\n'


def write_spec(demo, name, **data):
    import yaml

    from kicad_harness.pcb import spec
    path = demo / 'gen' / name
    path.write_text(yaml.safe_dump(dict(project='..', **data)))
    return spec.load(str(path))


def set_footprints(demo, footprints):
    """{ref: library id} into the Footprint fields of the demo's schematic."""
    sch = demo / 'demo.kicad_sch'
    text = sch.read_text()
    for ref, fpid in footprints.items():     # the Footprint field after the part's Reference
        at = text.index('"Footprint" "', text.index(f'"Reference" "{ref}"')) + 13
        text = text[:at] + fpid + text[text.index('"', at):]
    sch.write_text(text)


def full_spec(demo, board):
    """The demo's placement spec with a silkscreen text and a wide net class, to place on a
    `board` that has a custom rule (OWN_RULE) already."""
    import yaml
    path = demo / 'gen' / 'placement.yaml'
    data = yaml.safe_load(path.read_text())
    data['drawings'].append(dict(kind='text', at=[2, 22], text='demo rev A', layer='F.SilkS'))
    data['netclasses'] = [dict(name='Default', clearance=0.2, track_width=3.0)]
    path.write_text(yaml.safe_dump(data))
    board.with_suffix('.kicad_dru').write_text('(version 1)\n' + OWN_RULE)
    return path


def neck_rules(board):
    return [x for x in board.with_suffix('.kicad_dru').read_text().splitlines()
            if x.startswith('(rule "neck')]


def library_drc(board):
    """Counter of the violation types KiCad finds, with its footprint libraries set up."""
    from kicad_harness.tools import kicad_cli
    out = board.with_name(f'{board.stem}-drc.json')
    kicad_cli('pcb', 'drc', '--format', 'json', '--output', out, board)
    violations = json.loads(out.read_text())['violations']
    # a footprint KiCad can't find in its libraries is never compared: no mismatch proves nothing
    missing = sorted({v['description'] for v in violations
                      if v['type'] == 'lib_footprint_issues'})
    assert not missing, (f'{board.name}: KiCad could not compare footprints with their '
                         f'libraries; set up its footprint libraries: {missing}')
    return Counter(v['type'] for v in violations)
