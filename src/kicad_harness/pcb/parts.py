"""Footprint library discovery and file signatures, and footprints as nodes of a board's tree."""

from uuid import uuid4

from ..libraries import lib_table, stock_dir
from ..sexpr import S, find, find_all, footprint_node, parse


def stock_footprints():
    """KiCad's own footprint folder."""
    return stock_dir('footprints')


def fp_lib_table(project_dir):
    """{nickname: .pretty path} from the project's fp-lib-table, ${KIPRJMOD} resolved."""
    return lib_table(project_dir, 'fp')


def file_pad_signature(path):
    """pad_signature() of a .kicad_mod file."""
    with open(path, encoding='utf-8') as f:
        return node_pad_signature(footprint_node(parse(f.read())))


def node_pad_signature(fp):
    """pad_signature() of a footprint node, from a .kicad_mod or a board file: the same for
    any copy of one library footprint, wherever it stands."""
    from ..footprint.read import read_pads
    rows = []
    for p in read_pads(fp):
        if not any(lay.endswith('.Cu') for lay in p.layers):
            continue
        if p.type == 'np_thru_hole' and max(p.w, p.h) <= (p.drill or 0.0):
            continue                 # a bare hole: no copper, as KiCad sees it

        rows.append((p.num, round(p.w, 3), round(p.h, 3), round(p.drill or 0.0, 3)))
    return sorted(rows)


# ------------------------------------------------------------------ in a board's tree
def replace(node, key, *args):
    """Give a node's child `key` these values; it is added when missing."""
    element = find(node, key)
    if element is None:
        node.append(S(key, *args))
    else:
        element[1:] = args


def module(path):
    """A .kicad_mod (pathlib) as a footprint to put on a board: at (0, 0), with new UUIDs."""
    fp = footprint_node(parse(path.read_text(encoding='utf-8')))
    if fp is None:
        raise ValueError(f'{path}: no footprint')
    fp[1] = path.parent.stem + ':' + path.stem
    fp[2:] = [x for x in fp[2:] if not isinstance(x, list) or x[0] not in (
        'version', 'generator', 'generator_version', 'uuid', 'at', 'transform')]
    fp.insert(3, S('at', 0, 0))

    def renew(node):
        for item in node:
            if isinstance(item, list):
                if item[0] == 'uuid':
                    item[1] = str(uuid4())
                else:
                    renew(item)
    renew(fp)
    return fp


def uid(node):
    return (find(node, 'uuid') or [None, None])[1]


def reference(fp):
    return next((p[2] for p in find_all(fp, 'property') if p[1] == 'Reference'), None)


def owners(tree):
    """{item id: the KiCad group node it is directly in}."""
    return {i: g for g in find_all(tree, 'group') for i in (find(g, 'members') or [])[1:]}


def ungroup(tree, gone):
    """Take the items `gone`, ids, out of their KiCad groups; a group this empties goes too."""
    while gone:
        emptied = set()
        for g in find_all(tree, 'group'):
            members = find(g, 'members') or [None]
            left = [i for i in members[1:] if i not in gone]
            if len(left) < len(members) - 1:
                members[1:] = left
                if not left:
                    tree.remove(g)
                    emptied.add(uid(g))
        gone = emptied
