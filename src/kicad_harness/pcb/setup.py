"""Board setup (rule R0): the stack-up, board constraints and net classes of `ctx.place()` (kh
build), written into a new board file and its project file.  The constraints are raised to
what the project's board house makes (houses.House.limits, by layer count and copper weight),
and `rules` below that are refused.

With them go the neck-downs (necks()): custom rules in <project>.kicad_dru that take a net
class down to what its pads allow, inside the courtyards of the parts whose pads are
narrower than its track or closer together than its clearance.  `kh pcb necks` writes those
for a board that exists.  All of it is text and JSON: no KiCad needed."""
import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Optional

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from ..houses import EPS, RULE_KEYS, check_rules  # noqa: F401  (RULE_KEYS: re-exported)
from ..sexpr import atom, find, find_all, footprint_at, parse

OZ_MM = 0.035                     # copper thickness of 1 oz/ft2

# a net class value and the board constraint it may not go below
CLASS_LIMITS = (('track_width', 'min_track_width', 'track width'),
                ('clearance', 'min_clearance', 'clearance'),
                ('via_diameter', 'min_via_diameter', 'via diameter'),
                ('via_drill', 'min_through_hole_diameter', 'via drill'),
                ('diff_pair_width', 'min_track_width', 'diff pair width'),
                ('diff_pair_gap', 'min_clearance', 'diff pair gap'),
                ('diff_pair_via_gap', 'min_clearance', 'diff pair via gap'))
PAIR_KEYS = ('diff_pair_width', 'diff_pair_gap', 'diff_pair_via_gap')

NETCLASS_DEFAULTS = dict(bus_width=12, diff_pair_gap=0.25, diff_pair_via_gap=0.25,
                         diff_pair_width=0.2, line_style=0, microvia_diameter=0.3,
                         microvia_drill=0.1, pcb_color='rgba(0, 0, 0, 0.000)',
                         schematic_color='rgba(0, 0, 0, 0.000)', tuning_profile='',
                         wire_width=6)


# ------------------------------------------------------------------ checks
def netclass_conflicts(classes, rules):
    """Net classes asking for less than the board constraints allow: every track or via
    of such a class fails DRC.  `classes` are spec.NetClass or .kicad_pro class dicts (a
    value missing or None is not checked; the diff pair values only in spec classes, as
    every project class carries KiCad's defaults for them, pairs or not), `rules`
    {constraint: mm}.  Returns [message]."""
    out = []
    for c in classes:
        get = c.get if isinstance(c, dict) else (lambda k, c=c: getattr(c, k, None))
        name = get('name')
        for key, rule, what in CLASS_LIMITS:
            if key in PAIR_KEYS and isinstance(c, dict):
                continue
            v, lim = get(key), rules.get(rule)
            if v is not None and lim is not None and v < lim - EPS:
                out.append(f'net class {name}: {what} {v:g} mm is below {rule} {lim:g} mm')
        d, drill, ring = get('via_diameter'), get('via_drill'), rules.get('min_via_annular_width')
        if d is not None and drill is not None and ring is not None \
                and (d - drill) / 2 < ring - EPS:
            out.append(f'net class {name}: via {d:g}/{drill:g} mm leaves a '
                       f'{(d - drill) / 2:g} mm annular ring, below min_via_annular_width '
                       f'{ring:g} mm')
    return out


# ------------------------------------------------------------------ stack-up
def stackup_block(copper_mm, thickness, mask=0.01, indent='\t\t', gaps=None):
    """A KiCad (stackup ...) block: copper thicknesses in mm (F.Cu first), the board
    thickness, and the dielectrics: `gaps` ([[spec.Dielectric]] per gap, F.Cu side first,
    the house's table: several plies are KiCad sublayers), else placeholders alternating
    prepreg / core of equal thickness filling the rest (the house's stack-up sets the real
    ones)."""
    n = len(copper_mm)
    if n < 2 or n % 2:
        raise ValueError('a stack-up needs an even number of copper layers, 2 or more')
    names = ['F.Cu'] + [f'In{k}.Cu' for k in range(1, n - 1)] + ['B.Cu']
    if gaps is not None:
        if len(gaps) != n - 1:
            raise ValueError(f'the dielectrics list {len(gaps)} gaps; {n} copper layers '
                             f'have {n - 1}')
    else:
        die = (thickness - sum(copper_mm)) / (n - 1)
        if die <= 0.05:
            raise ValueError(f'{thickness} mm is too thin for {sum(copper_mm):.3f} mm of '
                             'copper')
    i2, i3 = indent + '\t', indent + '\t\t'

    def layer(name, *props):
        return f'{i2}(layer "{name}"\n' + ''.join(f'{i3}{p}\n' for p in props) + f'{i2})\n'

    def ply(d):
        return [f'(thickness {d.thickness:.4f})', f'(material "{d.material}")',
                f'(epsilon_r {d.epsilon_r:g})', f'(loss_tangent {d.loss_tangent:g})']
    out = f'{indent}(stackup\n'
    out += layer('F.SilkS', '(type "Top Silk Screen")')
    out += layer('F.Paste', '(type "Top Solder Paste")')
    out += layer('F.Mask', '(type "Top Solder Mask")', f'(thickness {mask:g})')
    for k, (name, cu) in enumerate(zip(names, copper_mm)):
        out += layer(name, '(type "copper")', f'(thickness {cu:.4g})')
        if k < n - 1 and gaps is not None:
            plies = gaps[k]
            props = [f'(type "{plies[0].kind}")'] + ply(plies[0])
            for d in plies[1:]:
                props += ['addsublayer'] + ply(d)
            out += layer(f'dielectric {k + 1}', *props)
        elif k < n - 1:
            kind = 'prepreg' if k % 2 == 0 else 'core'
            out += layer(f'dielectric {k + 1}', f'(type "{kind}")', f'(thickness {die:.4f})',
                         '(material "FR4")', '(epsilon_r 4.5)', '(loss_tangent 0.02)')
    out += layer('B.Mask', '(type "Bottom Solder Mask")', f'(thickness {mask:g})')
    out += layer('B.Paste', '(type "Bottom Solder Paste")')
    out += layer('B.SilkS', '(type "Bottom Silk Screen")')
    out += f'{i2}(copper_finish "None")\n{i2}(dielectric_constraints no)\n{indent})\n'
    return out


def balanced_end(text, start):
    """Index just past the s-expression starting at text[start] == '('."""
    depth, k, quoted = 0, start, False
    while k < len(text):
        c = text[k]
        if quoted:
            if c == '\\':
                k += 1
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
        elif c == '(':
            depth += 1
        elif c == ')':
            depth -= 1
            if depth == 0:
                return k + 1
        k += 1
    raise ValueError('unbalanced s-expression')


def copper_layer_count(pcb):
    """Copper layers of a board file, read from its (layers ...) table."""
    text = open(pcb, encoding='utf-8').read()
    m = re.search(r'\n\t*\(layers\b', text)
    if not m:
        raise ValueError(f'{pcb}: no (layers) table')
    start = text.index('(', m.start())
    block = text[start:balanced_end(text, start)]
    return len(re.findall(r'\(\s*\d+\s+"[^"]*\.Cu"', block))


def write_stackup(pcb, copper_mm, thickness, gaps=None):
    """Write (or replace) the board file's stack-up and set its thickness (`gaps`: as
    stackup_block's)."""
    text = open(pcb, encoding='utf-8').read()
    m = re.search(r'\n(\t*)\(setup\b', text)
    if not m:
        raise ValueError(f'{pcb}: no (setup) section')
    setup_at = m.start() + 1
    setup_end = balanced_end(text, setup_at + len(m.group(1)))
    setup = text[setup_at:setup_end]
    block = stackup_block(copper_mm, thickness, indent=m.group(1) + '\t', gaps=gaps)
    s = re.search(r'\n\t*\(stackup\b', setup)
    if s:
        a = s.start() + 1
        b = balanced_end(setup, setup.index('(', a))
        if setup[b:b + 1] == '\n':
            b += 1
        setup = setup[:a] + block + setup[b:]
    else:
        nl = setup.index('\n') + 1
        setup = setup[:nl] + block + setup[nl:]
    text = text[:setup_at] + setup + text[setup_end:]
    text = re.sub(r'(\(general\s*\(thickness )[0-9.]+', rf'\g<1>{thickness:g}', text, count=1)
    with open(pcb, 'w', encoding='utf-8') as f:
        f.write(text)


def copper_thicknesses(stackup, layers):
    oz = stackup.copper if len(stackup.copper) > 1 else stackup.copper * layers
    if len(oz) != layers:
        raise ValueError(f'stackup.copper lists {len(oz)} layers, the board has {layers}')
    return [round(x * OZ_MM, 4) for x in oz]


# ------------------------------------------------------------------ project file
def set_rules(pro, rules):
    """Board constraints (mm) into a .kicad_pro's board.design_settings.rules."""
    check_rules(rules)
    with open(pro) as f:
        d = json.load(f)
    d.setdefault('board', {}).setdefault('design_settings', {}).setdefault(
        'rules', {}).update(rules)
    with open(pro, 'w') as f:
        json.dump(d, f, indent=2)
        f.write('\n')


def set_netclasses(pro, classes):
    """Write net classes (spec.NetClass) into a .kicad_pro: each replaces the class of that
    name, keeping its other settings (colours; the diff-pair ones the spec leaves out);
    its nets replace the patterns that pointed at it.  Other classes and patterns stay."""
    with open(pro) as f:
        d = json.load(f)
    merge_netclasses(d, classes)
    with open(pro, 'w') as f:
        json.dump(d, f, indent=2)
        f.write('\n')


def merge_netclasses(d, classes):
    """set_netclasses() on a .kicad_pro's JSON already loaded, in place; returns it."""
    ns = d.setdefault('net_settings', {})
    have = ns.setdefault('classes', [])
    pats = ns.setdefault('netclass_patterns', [])
    ns.setdefault('meta', {'version': 5})
    names = {c.name for c in classes}
    for k, c in enumerate(classes):
        old = next((x for x in have if x.get('name') == c.name), None)
        if old is None:
            old = dict(NETCLASS_DEFAULTS)
            have.append(old)
        old.update(name=c.name, clearance=c.clearance, track_width=c.track_width,
                   via_diameter=c.via_diameter, via_drill=c.via_drill,
                   priority=2147483647 if c.name == 'Default' else k)
        old.update({key: getattr(c, key) for key in PAIR_KEYS if getattr(c, key) is not None})
    pats[:] = [p for p in pats if p.get('netclass') not in names]
    pats += [{'netclass': c.name, 'pattern': n} for c in classes for n in c.nets]
    return d


def project_settings(pro):
    """(net classes, board constraints) of a .kicad_pro: ([class dict], {rule: mm}).
    `pro`: a path, or the project file's JSON already loaded."""
    d = json.load(open(pro, encoding='utf-8')) if isinstance(pro, str) else pro
    classes = d.get('net_settings', {}).get('classes', [])
    rules = d.get('board', {}).get('design_settings', {}).get('rules', {})
    return classes, {k: v for k, v in rules.items()
                     if isinstance(v, (int, float)) and not isinstance(v, bool)}


def net_class(pro, net):
    """The class dict a net falls in by the .kicad_pro's netclass patterns (KiCad
    wildcards; where several match, the class with the lowest priority number), else
    Default's (None when the project has no Default class either).  `pro`: a path, or
    the project file's JSON already loaded."""
    import fnmatch
    d = json.load(open(pro, encoding='utf-8')) if isinstance(pro, str) else pro
    ns = d.get('net_settings', {})
    classes = {c.get('name'): c for c in ns.get('classes', [])}
    hits = [classes[x['netclass']] for x in ns.get('netclass_patterns', [])
            if x.get('netclass') in classes and fnmatch.fnmatchcase(str(net), x.get('pattern', ''))]
    if hits:
        return min(hits, key=lambda c: c.get('priority', 0))
    return classes.get('Default')


# ------------------------------------------------------------------ neck-downs
# A net class holds on every pad of its nets, but a fine-pitch IC pin or a small passive's
# pad can be narrower than the class's track, or closer to the part's other pads than its
# clearance: KiCad's router then starts too wide to leave the pad, and DRC reports the
# part's own pads.  Custom rules in <project>.kicad_dru take the class down to what the
# pad allows inside that part's courtyard (a "neck-down"); the rest of the net keeps it.
DRU_BEGIN = '# kicad-harness neck-downs'
DRU_END = '# end of kicad-harness neck-downs'
DRU_NOTE = (
    "# Written by `kh pcb necks` (rule R0): where a pad is narrower than its net class's\n"
    "# track, or closer to its part's other pads than the class clearance, a track of\n"
    "# the net starts as wide as the pad and keeps the part's own pad gap, inside that\n"
    "# part's courtyard.  Rewritten on every run: put your own rules after the end\n"
    "# line; they win where both match.\n")
NECK_STEP = 0.001             # mm: a neck's width and clearance are rounded down to it
NECK_REFS = 6                 # references named in a rule's title before "and N more"
CU_ALL = '*'                  # a pad on every copper layer


@dataclass
class Pad:
    """A copper pad of a placed footprint, in board mm (u right, v down)."""
    ref: str
    number: str
    net: str
    layers: frozenset         # copper layer names, or {CU_ALL}
    shape: object             # shapely geometry, board mm
    narrow: float             # the pad's narrow side, mm


@dataclass
class Neck:
    """A neck-down rule: inside the courtyards of `refs`, a track of `net` starts `width`
    wide (no less than `min_width`, the board's minimum) and copper of the net keeps
    `clearance` (its pads, tracks and vias: not its zones, which cross the courtyard
    too); None: the net class's fits there."""
    net: str
    refs: list
    width: Optional[float]
    clearance: Optional[float]
    min_width: float = 0.0

    def title(self):
        refs = ', '.join(self.refs[:NECK_REFS]) + (
            f' and {len(self.refs) - NECK_REFS} more' if len(self.refs) > NECK_REFS else '')
        what = ([f'track {self.width:g} mm'] if self.width is not None else []) + \
            ([f'clearance {self.clearance:g} mm'] if self.clearance is not None else [])
        return f'neck {self.net} at {refs}: {", ".join(what)}'

    def rule(self):
        at = ' || '.join(f"A.intersectsCourtyard('{r}')" for r in self.refs)
        # a pour of the net crosses the courtyard too: a clearance neck leaves zones out,
        # or it would take the whole pour's clearance down, all over the board
        cond = f"A.NetName == '{self.net}' && " + (
            "A.Type != 'Zone' && " if self.clearance is not None else '') + (
            f'({at})' if len(self.refs) > 1 else at)
        out = [f'(rule {atom(self.title())}', f'\t(condition {atom(cond)})']
        if self.width is not None:
            out.append(f'\t(constraint track_width (min {self.min_width:g}mm) '
                       f'(opt {self.width:g}mm))')
        if self.clearance is not None:
            out.append(f'\t(constraint clearance (min {self.clearance:g}mm))')
        return '\n'.join(out) + ')\n'

    def as_dict(self):
        return dict(net=self.net, refs=self.refs, width=self.width, clearance=self.clearance)


def _at(node):
    """(u, v, degrees) of a node's (at ...) or a footprint's KiCad 11 (transform ...),
    (0, 0, 0) without one."""
    a = footprint_at(node)
    if a is None:
        return 0.0, 0.0, 0.0
    nums = [float(x) for x in a[1:] if isinstance(x, (int, float))]
    return nums[0], nums[1], nums[2] if len(nums) > 2 else 0.0


def _rounded(w, h, r):
    """A w x h rectangle about the origin with corners of radius r."""
    if r <= 0:
        return box(-w / 2, -h / 2, w / 2, h / 2)
    a, b = max(w / 2 - r, 0.0), max(h / 2 - r, 0.0)
    if a < EPS and b < EPS:
        core = Point(0, 0)
    elif a < EPS or b < EPS:
        core = LineString([(-a, -b), (a, b)])
    else:
        core = box(-a, -b, a, b)
    return core.buffer(r, 8)


def _primitives(pad):
    """The shapes of a custom pad's primitives, in the pad's frame."""
    out = []
    for g in find(pad, 'primitives') or []:
        if not isinstance(g, list) or not g:
            continue
        wn = find(g, 'width')
        w = float(wn[1]) if wn else 0.0
        fill = find(g, 'fill')
        filled = fill is not None and str(fill[1]) in ('yes', 'solid')

        def xy(key):
            n = find(g, key)
            return (float(n[1]), float(n[2])) if n else None
        if g[0] == 'gr_poly':
            pts = [(float(p[1]), float(p[2])) for p in find_all(find(g, 'pts') or [], 'xy')]
            if len(pts) >= 3:
                out.append(Polygon(pts).buffer(w / 2) if w else Polygon(pts))
        elif g[0] == 'gr_rect' and xy('start') and xy('end'):
            (x0, y0), (x1, y1) = xy('start'), xy('end')
            r = box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            out.append(r.buffer(w / 2) if filled or not w else r.exterior.buffer(w / 2))
        elif g[0] == 'gr_circle' and xy('center') and xy('end'):
            c, e = xy('center'), xy('end')
            rad = math.dist(c, e)
            out.append(Point(c).buffer(rad + w / 2, 16) if filled or not w
                       else Point(c).buffer(rad, 16).exterior.buffer(w / 2))
        elif g[0] == 'gr_line' and xy('start') and xy('end'):
            out.append(LineString([xy('start'), xy('end')]).buffer(max(w, EPS) / 2))
    return out


def pad_outline(pad):
    """(shapely shape of a board-file (pad ...) in its own frame, unrotated and about its
    centre, its narrow side in mm), or None for a pad with no size."""
    size = find(pad, 'size')
    if size is None:
        return None
    w = float(size[1])
    h = float(size[2]) if len(size) > 2 else w
    kind = str(pad[3]) if len(pad) > 3 else 'rect'
    if kind == 'circle':
        return Point(0, 0).buffer(w / 2, 16), w
    if kind == 'oval':
        return _rounded(w, h, min(w, h) / 2), min(w, h)
    if kind == 'roundrect':
        rr = find(pad, 'roundrect_rratio')
        return _rounded(w, h, (float(rr[1]) if rr else 0.25) * min(w, h)), min(w, h)
    shape = box(-w / 2, -h / 2, w / 2, h / 2)       # rect, trapezoid; chamfers left on
    if kind == 'custom':
        anchor = find(find(pad, 'options') or [], 'anchor')
        if anchor is not None and str(anchor[1]) == 'circle':
            shape = Point(0, 0).buffer(w / 2, 16)
        shape = unary_union([shape] + _primitives(pad))
        return shape, min_width(shape) or min(w, h)
    return shape, min(w, h)


def min_width(geom):
    """The narrowest a shape is across, in any direction (0 for a line or point): with
    one edge of its convex hull flat, which is where the minimum always lies."""
    hull = geom.convex_hull
    if hull.geom_type != 'Polygon':
        return 0.0
    pts = list(hull.exterior.coords)[:-1]
    best = None
    for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
        n = math.hypot(x1 - x0, y1 - y0)
        if n < EPS:
            continue
        across = [((x - x0) * (y0 - y1) + (y - y0) * (x1 - x0)) / n for x, y in pts]
        w = max(across) - min(across)
        best = w if best is None else min(best, w)
    return best or 0.0


def _ref(fp):
    for p in find_all(fp, 'property'):
        if len(p) > 2 and p[1] == 'Reference':
            return str(p[2])
    for t in find_all(fp, 'fp_text'):
        if len(t) > 2 and str(t[1]) == 'reference':
            return str(t[2])
    return None


def _has_courtyard(fp):
    for g in fp:
        if isinstance(g, list) and g and str(g[0]).startswith('fp_'):
            layer = find(g, 'layer')
            if layer is not None and str(layer[1]) in ('F.CrtYd', 'B.CrtYd'):
                return True
    return False


def board_pads(pcb):
    """{reference: (has a courtyard, [Pad])} of a board file's footprints: their copper
    pads (not the unplated holes), with nets and shapes in board mm.  Text only."""
    with open(pcb, encoding='utf-8') as f:
        tree = parse(f.read())
    out = {}
    for fp in find_all(tree, 'footprint'):
        ref = _ref(fp)
        if not ref:
            continue
        fu, fv, frot = _at(fp)
        c, s = math.cos(math.radians(frot)), math.sin(math.radians(frot))
        pads = []
        for p in find_all(fp, 'pad'):
            if len(p) < 3 or str(p[2]) == 'np_thru_hole':
                continue
            cu = set()
            for x in (find(p, 'layers') or [])[1:]:
                x = str(x)
                if x in ('*.Cu', 'F&B.Cu'):
                    cu |= {CU_ALL} if x == '*.Cu' else {'F.Cu', 'B.Cu'}
                elif x.endswith('.Cu'):
                    cu.add(x)
            got = pad_outline(p)
            if not cu or got is None:
                continue
            shape, narrow = got
            pu, pv, prot = _at(p)                  # its place in the footprint, its angle
            shape = affinity.rotate(shape, -prot, origin=(0, 0))      # on the board
            shape = affinity.translate(shape, fu + pu * c + pv * s, fv - pu * s + pv * c)
            net = find(p, 'net')
            name = str(net[-1]) if net is not None and isinstance(net[-1], str) else ''
            pads.append(Pad(ref, str(p[1]), name, frozenset(cu), shape, narrow))
        out[ref] = (_has_courtyard(fp), pads)
    return out


def _natural(ref):
    return [int(t) if t.isdigit() else t for t in re.split(r'(\d+)', ref)]


def _down(x):
    return round(math.floor(x / NECK_STEP + 1e-6) * NECK_STEP, 6)


def _share_copper(a, b):
    return CU_ALL in a.layers or CU_ALL in b.layers or bool(a.layers & b.layers)


def necks(pcb, pro, rules=None):
    """The neck-downs a placed board needs under its project's net classes: for each net
    and part, the narrowest pad of the net there against its class's track width, and the
    smallest gap from those pads to the part's pads of other nets (on a copper layer both
    have) against its class clearance.  A neck is that pad width or gap, rounded down to
    NECK_STEP and no less than the board's min_track_width / min_clearance.
    `pro`: the .kicad_pro path or its JSON (the classes and patterns); `rules`: the board
    constraints, default the project's.  Returns ([Neck], [note])."""
    if isinstance(pro, str):
        with open(pro, encoding='utf-8') as f:
            d = json.load(f)
    else:
        d = pro
    if rules is None:
        rules = project_settings(d)[1]
    min_w, min_c = rules.get('min_track_width') or 0.0, rules.get('min_clearance') or 0.0
    classes, found, notes = {}, {}, []
    for ref, (courtyard, pads) in sorted(board_pads(pcb).items()):
        nets = {}
        for p in pads:
            if p.net and not p.net.startswith('unconnected-'):
                nets.setdefault(p.net, []).append(p)
        for net, mine in sorted(nets.items()):
            if net not in classes:
                classes[net] = net_class(d, net) or {}
            cw, cc = classes[net].get('track_width'), classes[net].get('clearance')
            width = clearance = None
            narrow = min(p.narrow for p in mine)
            if cw is not None and narrow < cw - EPS:
                width = max(min_w, _down(narrow))
            gaps = [p.shape.distance(q.shape) for p in mine for q in pads
                    if q.net != net and _share_copper(p, q)] if cc is not None else []
            if gaps and min(gaps) < cc - EPS:
                clearance = max(min_c, _down(min(gaps)))
            width = width if width is not None and width < cw - EPS else None
            clearance = clearance if clearance is not None and clearance < cc - EPS else None
            if width is None and clearance is None:
                continue
            if not courtyard:
                notes.append(f'{ref}: no courtyard, so no neck-down for {net} there '
                             '(a rule finds the part by its courtyard)')
            elif any(ch in net for ch in '\'"\\'):
                notes.append(f'{net}: a quote or backslash in the net name, so no neck-down '
                             f'rule for it at {ref}: write one by hand')
            else:
                found.setdefault((net, width, clearance), []).append(ref)
    out = [Neck(net, sorted(refs, key=_natural), w, c, min_w)
           for (net, w, c), refs in found.items()]
    return sorted(out, key=lambda n: (n.net, [_natural(r) for r in n.refs])), notes


def dru_file(pcb):
    return os.path.splitext(pcb)[0] + '.kicad_dru'


def neck_block(found):
    """The .kicad_dru text of these neck-downs between their marker lines ('' for none)."""
    if not found:
        return ''
    return DRU_BEGIN + '\n' + DRU_NOTE + ''.join(n.rule() for n in found) + DRU_END + '\n'


def dru_split(text):
    """(text before, the neck-down block or '', text after) of a .kicad_dru."""
    lines = text.splitlines(keepends=True)
    b = next((i for i, x in enumerate(lines) if x.startswith(DRU_BEGIN)), None)
    if b is None:
        return text, '', ''
    e = next((i for i in range(b, len(lines)) if lines[i].startswith(DRU_END)), None)
    if e is None:
        raise ValueError(f'the custom rules have "{DRU_BEGIN}" without "{DRU_END}": '
                         'mend the file by hand')
    return ''.join(lines[:b]), ''.join(lines[b:e + 1]), ''.join(lines[e + 1:])


def with_necks(text, block):
    """A .kicad_dru's text with its neck-down block replaced by `block` ('' takes it
    away): right after (version 1), so the hand-written rules after it win."""
    before, _, after = dru_split(text)
    body = before + after
    m = re.search(r'^[ \t]*\(version\s+\d+\)[^\n]*\n?', body, re.M)
    head, rest = (body[:m.end()].rstrip() + '\n', body[m.end():]) if m else ('(version 1)\n',
                                                                            body)
    rest = rest.lstrip('\n')
    return head + ('\n' + block if block else '') + ('\n' + rest if rest.strip() else '')


def write_necks(pcb, found, save=True):
    """Put these neck-downs in the board's .kicad_dru (made when there is none and they
    are some), its other rules kept.  Returns whether the file changes."""
    path = dru_file(pcb)
    old = None
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            old = f.read()
    block = neck_block(found)
    if old is None and not block:
        return False
    new = with_necks(old or '', block)
    if new == old:
        return False
    if save:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(new)
    return True


# ------------------------------------------------------------------ the house's limits
def board_copper_oz(pcb):
    """Copper weights (oz) in the board file's stack-up, F.Cu first; None without one."""
    text = open(pcb, encoding='utf-8').read()
    m = re.search(r'\n\t*\(stackup\b', text)
    if not m:
        return None
    start = text.index('(', m.start())
    block = text[start:balanced_end(text, start)]
    found = re.findall(r'\(layer\s+"[^"]*\.Cu"\s*\(type\s+"copper"\)\s*'
                       r'\(thickness\s+([0-9.]+)', block)
    return [round(float(x) / OZ_MM, 2) for x in found] or None


def house_of(spec):
    """The board house of the spec's project (its kicad-harness.toml fab.house; jlcpcb when it
    has none)."""
    from .. import project
    root = project.config_root(spec.project_dir)
    fab = project.load(root).config.fab if root else project.Fab()
    return fab.profile()


def house_floor(house, pcb, stackup=None):
    """(the house's limits {constraint: mm} for this board, a note saying for what): its
    copper layers and heaviest copper, from `stackup` (spec.Stackup) or the board's own
    stack-up, else 1 oz."""
    layers = copper_layer_count(pcb)
    if stackup:
        oz, src = max(stackup.copper), 'oz'
    else:
        weights = board_copper_oz(pcb)
        oz, src = (max(weights), 'oz') if weights else (1.0, 'oz (no stack-up yet)')
    return house.board_limits(layers, oz), f'{house.name}, {layers} layers, {oz:g} {src}'


# ------------------------------------------------------------------ write it
def apply(spec, pcb, save=True, house=None):
    """Write the spec's stack-up into the board file, and its constraints and net classes
    into the project file next to it, the constraints raised to what the board house
    makes (`house`: a houses.House, default the project's).  Everything is checked before
    anything is written: the stack-up against the board's copper layers, `rules` against
    the house's limits, the net classes against the constraints the project will hold.
    Returns the log lines; nothing written with save=False."""
    pro = os.path.splitext(pcb)[0] + '.kicad_pro'
    house = house_of(spec) if house is None else house
    copper = thickness = None
    if spec.stackup:
        copper = copper_thicknesses(spec.stackup, copper_layer_count(pcb))
        thickness = spec.stackup.board_thickness(copper)
        stackup_block(copper, thickness, gaps=spec.stackup.gaps)   # raises when it can't be built
    floor, made = house_floor(house, pcb, spec.stackup)       # raises when it isn't made
    low = [f'{k} {spec.rules[k]:g} mm is below {v:g} mm'
           for k, v in sorted(floor.items()) if k in spec.rules and spec.rules[k] < v - EPS]
    if low:
        raise ValueError(f'`rules` below what the board house makes ({made}; '
                         f'{house.limits_source or "its limits"}): DRC would pass copper it '
                         'cannot make:\n  ' + '\n  '.join(low))
    if (spec.rules or spec.netclasses) and not os.path.exists(pro):
        raise FileNotFoundError(f'{pro}: no project file next to the board for the '
                                'constraints and net classes')
    raised = {}
    if os.path.exists(pro):
        have, rules = project_settings(pro)
        raised = {k: v for k, v in floor.items()
                  if k not in spec.rules and (rules.get(k) is None or rules[k] < v - EPS)}
        before = dict(rules)
        rules = {**rules, **raised, **spec.rules}
        names = {c.name for c in spec.netclasses}
        bad = netclass_conflicts(list(spec.netclasses) +
                                 [c for c in have if c.get('name') not in names], rules)
        if bad:
            raise ValueError(f'{os.path.basename(pro)}: net classes below the board '
                             'constraints (every track or via of them fails DRC); fix '
                             '`netclasses` / `rules`:\n  ' + '\n  '.join(bad))
    log = []
    if copper:
        if save:
            write_stackup(pcb, copper, thickness, gaps=spec.stackup.gaps)
        log.append(f'stack-up: {len(copper)} layers, copper '
                   f'{"/".join(f"{x:g}" for x in spec.stackup.copper)} oz, '
                   f'{thickness:g} mm, '
                   + ('dielectrics from the spec' if spec.stackup.gaps else
                      'placeholder dielectrics'))
    if spec.rules or raised:
        if save:
            set_rules(pro, {**raised, **spec.rules})
    if raised:
        log.append(f'house limits ({made}): ' + ', '.join(
            f'{k} {before[k]:g} -> {v:g}' if before.get(k) is not None else f'{k} {v:g}'
            for k, v in raised.items()))
    if spec.rules:
        log.append('constraints: ' + ', '.join(f'{k} {v:g}' for k, v in spec.rules.items()))
    if spec.netclasses:
        if save:
            set_netclasses(pro, spec.netclasses)
        log.append('net classes: ' + ', '.join(c.name for c in spec.netclasses))
    if os.path.exists(pro):
        with open(pro, encoding='utf-8') as f:
            merged = merge_netclasses(json.load(f), spec.netclasses)
        log += neck_log(pcb, merged, rules, save)
    return log


def neck_log(pcb, pro, rules, save=True):
    """Write the neck-downs the board needs under these classes (`pro`: the project file's
    JSON as it will be) and constraints into its .kicad_dru; returns the log lines."""
    found, notes = necks(pcb, pro, rules)
    changed = write_necks(pcb, found, save)
    name = os.path.basename(dru_file(pcb))
    out = [f'NOTE: {n}' for n in notes]
    if found:
        out.append(f'neck-downs ({name}{"" if changed else ", unchanged"}): '
                   + '; '.join(n.title()[len('neck '):] for n in found))
    elif changed:
        out.append(f'neck-downs: none needed any more, taken out of {name}')
    return out


def board_necks(pcb, save=True):
    """`kh pcb necks`: the neck-downs a placed board needs under its project file's own
    net classes and constraints, written into its .kicad_dru (`save`); nothing else
    changes.  Returns the log lines."""
    pro = os.path.splitext(pcb)[0] + '.kicad_pro'
    if not os.path.exists(pcb):
        raise FileNotFoundError(f'{pcb}: no such board')
    if not os.path.exists(pro):
        raise FileNotFoundError(f'{pro}: no project file next to the board (its net '
                                'classes say what the pads need)')
    with open(pro, encoding='utf-8') as f:
        d = json.load(f)
    return neck_log(pcb, d, project_settings(d)[1], save) or [
        f'neck-downs: none needed ({os.path.basename(dru_file(pcb))} unchanged)']


@dataclass
class SetupResult:
    output: str                   # the board written (None on a dry run)
    log: list = field(default_factory=list)

    def as_dict(self):
        return dict(output=self.output, log=self.log)


def setup(spec, out=None, save=True):
    """Write the spec's stack-up, constraints and net classes into a placed board (`out`,
    else the spec's `onto` board, else its `output`), before the first track, and raise its
    constraints to the board house's limits.  Nothing else in the board changes.  Internal:
    no command calls it, as a project's board is set up in KiCad."""
    house = house_of(spec)
    if not (spec.stackup or spec.rules or spec.netclasses or house.limits):
        raise ValueError(f'the spec has no `stackup`, `rules` or `netclasses` to write, and '
                         f'the board house {house.name} no limits')
    pcb = os.path.abspath(out) if out else spec.path(spec.onto) or spec.path(spec.output)
    if not pcb:
        raise ValueError('board setup: give out (the spec has no onto or output board)')
    if not os.path.exists(pcb):
        raise FileNotFoundError(f'{pcb}: no board yet: place it first')
    log = apply(spec, pcb, save=save, house=house)
    return SetupResult(pcb if save else None, log)
