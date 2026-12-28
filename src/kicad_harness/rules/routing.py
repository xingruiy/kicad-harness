"""Design checks and helpers for routing."""
import fnmatch
import json
import math
import os
import re
from dataclasses import dataclass, replace

from ..schematic import (
    natural,
)
from ..sexpr import find, find_all, parse
from .board import (
    drc_coverage,
    drc_items,
    summarize,
)
from .common import (
    DRC_PLACEMENT,
    DRC_SILK,
    Findings,
    Skip,
)
from .placement import (
    CONNECTOR_REF,
    IC_REF,
    LISTED,
    PASS_REF,
    SERIES_REF,
    SUPPLY_PINS,
    SWITCH_NODE,
    _quiet_net,
    is_crystal,
)
from .schematic import (
    RAIL_NAME,
)

# ------------------------------------------------------------------ routing: R0 - R6
# Measured on the board file as it stands (pcb.routes.Copper), page mm; reported in the
# board's (u, v).  The numbers a datasheet or the house may change are in [intent.routing];
# these are the rulebook's own.
GROUND_NAME = re.compile(r'^[ADPSC]?GND\w*$', re.I)
FEEDBACK_NET = re.compile(r'^(V?FB\d*|V?FB[_-]\w+|\w+[_-]V?FB\d*)$', re.I)
CLOCK_TOKENS = ('SCK', 'SCLK', 'MCLK', 'BCLK', 'LRCLK', 'WCLK', 'XIN', 'XOUT')
DECOUPLING_REACH = 3.0    # mm copper to copper: a capacitor this close to an IC pin on its
#                           net serves that pin (R2), unless its group names its `near` pads
PLANE_COVER = 0.9         # of the board under the ground plane on its layer (R1)
PLANE_ZONE = 0.25         # of the board under a zone that makes its net a plane (R5)
POUR_CURRENT = 2.0        # A: on two layers a rail above it is a pour, not a track (R3)
VIA_IN_PAD_AREA = 2.0     # mm2: a via in a smaller SMD pad wicks its solder away (R4)
GAP_TOLERANCE = 0.3       # mm of a critical track over no plane before it counts (R5)
OWN_HOLE = 0.5            # mm round a net's own vias and holes where its plane may open (R5)
PLANE_PART = 4.0          # mm2: a part of a plane that a neck may cut off (R5)
FB_REACH = 1.0            # mm a feedback track keeps from switch-node copper (R2)
COUPLED = 1.0             # mm a clock may run near another signal before it counts (R2)
STITCH_REACH = 3.0        # mm from the edge: a via of the edge row (R6)
SPOKE = 0.25              # mm, the narrowest thermal spoke (R6)
BALANCE = 0.5             # the most the copper cover of mirrored layers may differ (R6)
TOMBSTONE = 2.0           # the most track widths may differ on a small chip's pads (R6)
CORNER = 0.25             # of a pad's narrow side: a track entering this near a corner (R6)
CORNER_MAX = 0.3         # mm at most: a stub into a large (thermal) pad is no corner
ACID = 45.0               # degrees: a junction sharper than this traps etchant (R6)
OVERLAP = 5.0             # degrees: tracks this close in direction lie on each other
SMALL_CHIP = re.compile(r'^(R|C|L|D|LED|F|FB)_(01005|0201|0402|0603|0805)_')
KIND_WORDS = {'power': 'power rails', 'switching': 'switch nodes', 'clock': 'clock nets',
              'high_speed': 'high-speed nets', 'analog': 'analog nets',
              'high_voltage': 'high-voltage nets'}


def _short(net):
    return str(net).rsplit('/', 1)[-1]


def _nets(nets, n=LISTED):
    names = sorted(nets, key=natural)
    return ', '.join(_short(x) for x in names[:n]) + (
        f' and {len(names) - n} more' if len(names) > n else '')


def _uv(ctx, p):
    x0, y0 = ctx.board_origin
    return f'({p[0] - x0:.2f}, {p[1] - y0:.2f})'


def is_clock_net(net):
    """A clock by its name: a token CLK..., ...CLK, XTAL..., OSC..., SCK, MCLK, XIN ..."""
    for t in re.split(r'[_.\-\s]+', _short(net).upper()):
        if t.startswith(('CLK', 'XTAL', 'OSC')) or t.endswith('CLK') or t in CLOCK_TOKENS:
            return True
    return False


@dataclass
class NetUse:
    """What a net is for the routing checks: its class in the project file, what [intent]
    requires of it (intent.NetNeed; None when nothing), and its kind: the `kind` stated
    there, else told from the name: ground, switching (SW ...), pair, clock, power (a power
    symbol's rail, a rail's name, a net with a `current_a`), or general.  A must that rests
    on the kind (R5) is an error only for a kind that is stated."""
    net: str
    cls: str
    need: object
    kind: str

    @property
    def stated(self):
        """Whether the kind is stated for the net, not told from its name."""
        return self.need is not None and self.need.kind == self.kind

    @property
    def current(self):
        return self.need.current if self.need is not None else None

    def in_tracks(self, cu):
        """The most a track of the net carries: its `branch_a` when a pour carries the rest
        (it has one, filled), else its `current_a`."""
        branch = self.need.branch if self.need is not None else None
        return branch if branch and any(f.net == self.net for f in cu.fills) else self.current


def _project_json(pcb):
    """The .kicad_pro beside a board, as JSON, or None without one."""
    pro = os.path.splitext(pcb)[0] + '.kicad_pro'
    if not os.path.exists(pro):
        return None
    with open(pro, encoding='utf-8') as f:
        return json.load(f)


def net_uses(ctx):
    """{net: NetUse} for every net of the board."""
    from ..pcb.pair import partner
    from ..pcb.setup import net_class
    cu = ctx.copper
    pro = _project_json(ctx.board)
    names = set(cu.nets)
    gnds = ctx.ground_nets
    out = {}
    for net in names:
        c = (net_class(pro, net) or {}).get('name', 'Default') if pro else 'Default'
        need = ctx.placement.nets.get(net)
        short = _short(net)
        if net.startswith('unconnected-'):          # KiCad's net of a pin left open
            kind = 'general'
        elif need is not None and need.kind:
            kind = need.kind
        elif net in gnds:
            kind = 'ground'
        elif SWITCH_NODE.match(short):
            kind = 'switching'
        elif partner(net) in names:
            kind = 'pair'
        elif is_clock_net(net):
            kind = 'clock'
        elif (net in ctx.rails or short in ctx.rails or RAIL_NAME.match(short)
              or (need is not None and need.current)):
            kind = 'power'
        else:
            kind = 'general'
        out[net] = NetUse(net, c, need, kind)
    return out


def ground_nets(ctx):
    """The board's ground nets: those of intent.ground_nets, else the nets called GND, else
    those named like a ground (AGND, PGND_1 ...), as intent.resolve_intent() found them."""
    return set(ctx.placement.placer.ground_nets)


def _routing(ctx):
    """The routing limits (spec.RoutingOptions): [intent.routing] over the rulebook's."""
    return ctx.placement.routing


def _routed(ctx):
    """The board's copper, or Skip when nothing is routed on it yet."""
    cu = ctx.copper
    if not cu.tracks and not cu.vias:
        raise Skip('nothing routed yet')
    return cu


def _layer_oz(ctx):
    """{copper layer: oz}: the board's stack-up, else 1 oz."""
    from ..pcb.setup import board_copper_oz
    cu = ctx.copper
    oz = board_copper_oz(ctx.board)
    if not oz or len(oz) != len(cu.layers):
        oz = [1.0] * len(cu.layers)
    return dict(zip(cu.layers, oz))


def _node(nc, item):
    return next(k for k, v in nc.items.items() if v is item)


def _parts(g):
    """The polygons of a shapely geometry."""
    if g is None or g.is_empty:
        return []
    return list(g.geoms) if hasattr(g, 'geoms') else [g]


def _rated_classes(ctx):
    """[(net class, its track width in mm or None, A)] to hold to a current: the .kicad_pro's
    classes with the most any of their nets is declared to carry (Default is reported for
    its nets instead)."""
    from ..pcb.setup import project_settings
    amps = {}
    for u in ctx.net_uses.values():
        if u.current and u.kind != 'ground' and u.cls != 'Default':
            amps[u.cls] = max(amps.get(u.cls, 0.0), u.in_tracks(ctx.copper))
    pro = _project_json(ctx.board)
    widths = {c.get('name'): c.get('track_width') for c in project_settings(pro)[0]} \
        if pro else {}
    return [(name, widths.get(name), a) for name, a in sorted(amps.items())]


def net_classes(ctx):
    """R0: the nets that need a class of their own have one (switch nodes, rails, clocks,
    high-speed and analog nets, not the Default class), and a class whose nets carry a
    `current_a` is as wide as IPC-2221 asks for it on outer copper (for a poured net's
    `branch_a`, where it gives one)."""
    from ..pcb.current import track_width
    uses = ctx.net_uses
    out = []
    need = {}
    for u in uses.values():
        if u.cls == 'Default' and u.kind in KIND_WORDS:
            need.setdefault(u.kind, []).append(u.net)
    for kind, nets in sorted(need.items()):
        how = 'Board Setup > Net Classes' + (
            '; their `current_a` in [intent.nets]' if kind == 'power' else '')
        out.append(('warning', f'{KIND_WORDS[kind]} in the Default class: {_nets(nets)}: give '
                    f'them a class of their own ({how})', ''))
    weights = _layer_oz(ctx)
    outer = ctx.copper.layers
    oz = weights[outer[0]] if ctx.cfg.fab.sides == 'top' else min(
        weights[outer[0]], weights[outer[-1]])
    rise = _routing(ctx).temp_rise
    for name, width, amps in _rated_classes(ctx):
        w = track_width(amps, oz, False, rise)
        if width is not None and width < w - 1e-3:
            out.append(('error', f'net class {name}: {width:g} mm tracks for '
                        f'{amps:g} A, IPC-2221 estimate {w:.2f} mm on {oz:g} oz '
                        f'outer copper ({rise:g} C rise): widen the class, or ask the user '
                        "with the calculator's figure for this stack-up (kh ask --rule R0)",
                        name))
    return out


def ground_plane(ctx):
    """R1: one ground net, poured over the whole board on the plane layer (the bottom of a
    two-layer board, layer 2 of four or more), and nothing else on that layer of a
    multilayer board."""
    from shapely.ops import unary_union
    cu = ctx.copper
    if len(cu.layers) < 2 or ctx.cfg.fab.sides == 'top':
        raise Skip('one copper layer (or fab.sides = "top"): no plane layer')
    gnds = ctx.ground_nets
    if not gnds:
        raise Skip('no ground net on the board (intent.ground_nets)')
    outline = ctx.outline
    if outline is None:
        raise Skip('no closed board outline')
    out = []
    named = sorted((n for n in cu.nets if GROUND_NAME.match(_short(n))), key=natural)
    if len(named) > 1:
        out.append(('warning', f'{len(named)} ground nets ({_nets(named)}): verify the '
                    'return path in each domain. Preserve intentional isolation', ''))
    gnd = max(sorted(gnds), key=lambda n: sum(p.net == n for p in cu.pads))
    plane = cu.layers[1] if len(cu.layers) >= 4 else cu.layers[-1]
    zs = [z.outline for z in cu.copper_zones() if z.net in gnds and plane in z.layers]
    cover = unary_union(zs).intersection(outline).area / outline.area if zs else 0.0
    if not zs:
        out.append(('warning', f'no {_short(gnd)} plane under the board on {plane}: '
                    'verify the reference layer and return paths for this stack-up', plane))
    elif cover < PLANE_COVER:
        out.append(('warning', f'{plane} ground zone outlines cover {cover:.0%} of the board. '
                    'Review return paths around cutouts and keepouts', plane))
    if zs and cu.fill_of(gnds, plane) is None:
        out.append(('error', f'{plane} ground zones have no saved fill. Refill and inspect '
                    'the return paths before routing sign-off', plane))
    if len(cu.layers) >= 4:
        others = sorted({z.net for z in cu.copper_zones()
                         if z.net not in gnds and plane in z.layers}, key=natural)
        if others:
            out.append(('warning', f'{plane} holds zones of {_nets(others)}: '
                        'check for splits under fast traces', plane))
        tracks = sorted({t.net for t in cu.tracks if t.layer == plane}, key=natural)
        if tracks:
            out.append(('warning', f'tracks on the ground plane layer {plane} ({_nets(tracks)}):'
                        ' route on the other layers and keep the plane whole', plane))
    return out


def decoupling(ctx):
    """R2: a capacitor at an IC pin (its group's `near` pads, else the nearest IC pad on its
    net within DECOUPLING_REACH, a supply pin when the pads hold pin types) joins it on
    one layer with no via between, by no more
    track than `decoupling_track` (or half again the gap the placement left), and has a
    ground via within `ground_via` of its ground pad."""
    import shapely
    from shapely.ops import unary_union
    cu, opts = _routed(ctx), _routing(ctx)
    gnds = ctx.ground_nets
    near = {m.ref: m.near for g in ctx.placement.groups for m in g.members if m.near}
    by_ref = {}
    for p in cu.pads:
        by_ref.setdefault(p.ref, []).append(p)
    ic_pads = [p for p in cu.pads if IC_REF.match(p.ref) and p.net]
    returns = [v.copper for v in cu.vias if v.net in gnds]
    returns += [p.shape for p in cu.pads if p.net in gnds and p.through]
    tree = shapely.STRtree(returns) if returns else None
    out, seen = [], 0
    for ref in sorted(by_ref, key=natural):
        ps = by_ref[ref]
        if not re.match(r'^C\d', ref) or len(ps) != 2:
            continue
        g = [p for p in ps if p.net in gnds]
        s = [p for p in ps if p.net and p.net not in gnds]
        if len(g) != 1 or len(s) != 1:
            continue
        gp, sp = g[0], s[0]
        pins = []
        for pin in near.get(ref, []):
            r, n = pin.split('.', 1)
            pins += [q for q in by_ref.get(r, []) if q.num == n and q.net == sp.net
                     and IC_REF.match(r)]
        if not pins:
            pins = [q for q in ic_pads if q.net == sp.net
                    and sp.shape.distance(q.shape) <= DECOUPLING_REACH]
            if any(q.pintype for q in pins):  # the pads know their pin types: supply pins
                pins = [q for q in pins if q.pintype in SUPPLY_PINS]
        if not pins:
            continue
        seen += 1
        q = min(pins, key=lambda q: sp.shape.distance(q.shape))
        gap = sp.shape.distance(q.shape)
        what = f'{q.ref} pad {q.num} ({_short(sp.net)})'
        nc = cu.net(sp.net)
        a, b = _node(nc, sp), _node(nc, q)
        if set(sp.layers) & set(q.layers) and nc.joined([a], [b]):
            found = nc.path([a], [b], allowed=lambda k: k[0] != 'v' and not (
                k[0] == 'p' and nc.items[k].through))
            if found is None:
                out.append(('warning', f'{ref} reaches {what} only through a via: pin to '
                            'capacitor on one layer, its ground via after it, never a via '
                            'between', ref))
            else:
                tracks = [nc.items[k].line for k in found[1] if k[0] == 't']
                length = unary_union(tracks).difference(
                    unary_union([sp.shape, q.shape])).length if tracks else 0.0
                limit = max(opts.decoupling_track, 1.5 * gap)
                if length > limit + 0.05:
                    out.append(('warning', f'{ref}: {length:.1f} mm of track to {what}, more '
                                f'than {limit:.1f} mm: straight from the pad to the pin, as '
                                'wide as the pad allows', ref))
        d = math.inf
        if tree is not None:
            j = tree.query_nearest(gp.shape, all_matches=False)
            d = gp.shape.distance(returns[int(j[0])]) if len(j) else math.inf
        if d > opts.ground_via + 1e-6:
            out.append(('warning', f'{ref}: no ground via within {opts.ground_via:g} mm of its '
                        'ground pad' + (f' (the nearest {d:.1f} mm)' if d < math.inf else '')
                        + ': one right at the pad, so the loop closes there', ref))
    if not seen:
        raise Skip('no capacitor at an IC pin')
    return out


def switch_nodes(ctx):
    """R2: each switch node small, on one layer with no vias, nothing but ground next to it
    on the adjacent layers; feedback traces kept off the switch node and its inductor.  The
    area of each is reported (R7's log)."""
    from shapely.ops import unary_union
    cu, uses, parts = _routed(ctx), ctx.net_uses, ctx.board_parts
    sws = sorted((n for n, u in uses.items() if u.kind == 'switching'), key=natural)
    if not sws:
        raise Skip('no switch-node nets (SW, SW_*, *_SW, LX*, PHASE*, PH_*: S3) and no '
                   'switching class')
    gnds = ctx.ground_nets
    out, copper = [], {}
    for net in sws:
        nv = len(cu.net(net).vias())
        if nv:
            out.append(('warning', f'switch node {_short(net)}: {nv} vias: keep the switch '
                        'node and its hot loop on one layer, with no vias', net))
        for L in cu.layers:
            gs = [g for _, g in cu.items_on(L, {net})]
            if not gs:
                continue
            g = copper[(net, L)] = unary_union(gs)
            out.append(('info', f'switch node {_short(net)}: {g.area:.1f} mm2 of copper on {L}',
                        net))
            for L2 in cu.adjacent(L):
                under = {}
                for n2, g2 in cu.items_on(L2, skip=gnds | set(sws)):
                    a = g2.intersection(g).area
                    if a > 0.01:
                        under[n2] = under.get(n2, 0.0) + a
                for n2 in sorted(under, key=natural):
                    out.append(('warning', f'{_short(n2)} on {L2} runs next to switch '
                                f'node {_short(net)} on {L} ({under[n2]:.1f} mm2 overlap): '
                                'nothing but ground on the layer next to a switch node', net))
    fbs = _feedback_nets(ctx, sws)
    coils = [parts[p.ref].courtyard for p in cu.pads if p.net in sws and re.match(r'^L\d', p.ref)
             and p.ref in parts and parts[p.ref].courtyard is not None]
    coil = unary_union(coils) if coils else None
    for fb in sorted(fbs, key=natural):
        bad = [t for t in cu.tracks if t.net == fb and (
            (coil is not None and t.line.intersects(coil))
            or any(t.line.distance(g) < FB_REACH for (n, L), g in copper.items()
                   if L == t.layer))]
        if bad:
            out.append(('warning', f'feedback {_short(fb)} runs over the inductor or within '
                        f'{FB_REACH:g} mm of the switch node at {_uv(ctx, bad[0].a)}: route it '
                        'from the output capacitor to FB away from both', fb))
    return out


def _crystal_areas(ctx):
    """{reference: (layers, area, its nets, load capacitors)} of the crystals: nothing but ground
    under them and their load capacitors, on their layer and the next one."""
    from shapely.ops import unary_union
    cu, parts, gnds, out = ctx.copper, ctx.board_parts, ctx.ground_nets, {}
    for x in parts.values():
        if not is_crystal(x):
            continue
        nets = {p.net for p in cu.pads_of(x.ref) if p.net and not _quiet_net(ctx, p.net, gnds)}
        loads = sorted({p.ref for p in cu.pads if p.net in nets and re.match(r'^C\d', p.ref)},
                       key=natural)
        yards = [parts[r].courtyard for r in [x.ref] + loads
                 if r in parts and parts[r].courtyard is not None]
        side = {L for p in cu.pads_of(x.ref) for L in p.layers}
        if yards:                               # a plane shields the layers behind it
            out[x.ref] = (side | {L2 for L in side for L2 in cu.adjacent(L)}, unary_union(yards),
                          {p.net for p in cu.pads_of(x.ref)}, loads)
    return out


def _crystal_nets(cu, ref, quiet):
    """The nets of a crystal: its pads', and those behind a resistor in series with them
    (the drive's)."""
    nets = {p.net for p in cu.pads_of(ref) if p.net and not quiet(p.net)}
    for r in {p.ref for p in cu.pads if p.net in nets and re.match(r'^R\d', p.ref)}:
        ends = {p.net for p in cu.pads_of(r) if p.net}
        if len(ends) == 2 and not any(quiet(n) for n in ends):
            nets |= ends
    return nets


def clocks(ctx):
    """R2: a crystal's nets with no vias and nothing but ground under the crystal and its
    load capacitors (on its layer and the next one: a plane shields the rest); clocks and
    high-speed nets 3W from other signals (two track widths between), but for the lines of
    one crystal, whose pins are side by side."""
    import shapely
    from shapely.ops import unary_union
    cu, uses, parts = _routed(ctx), ctx.net_uses, ctx.board_parts
    gnds = ctx.ground_nets
    xtals = [p for p in parts.values() if is_crystal(p)]
    fast = {n for n, u in uses.items() if u.kind in ('clock', 'high_speed')}
    if not xtals and not fast:
        raise Skip('no crystals, oscillators or clock nets')
    out, areas = [], _crystal_areas(ctx)
    for x in sorted(xtals, key=lambda p: natural(p.ref)):
        nets = {p.net for p in cu.pads_of(x.ref) if p.net and not _quiet_net(ctx, p.net, gnds)}
        for net in sorted(nets, key=natural):
            nv = len(cu.net(net).vias())
            if nv:
                out.append(('warning', f'{x.ref}: {_short(net)} has {nv} vias: crystal traces '
                            "stay on the IC's layer, short, with no vias", x.ref))
        if x.ref not in areas:
            continue
        near, area, mine, loads = areas[x.ref]
        under = {t.net for t in cu.tracks if t.net not in mine and t.net not in gnds
                 and t.layer in near and t.line.intersects(area)}
        if under:
            out.append(('warning', f'{_nets(under)} run' + ('s' if len(under) == 1 else '')
                        + f' under {x.ref}' + (' and its load capacitors' if loads else '')
                        + ': nothing but ground under a crystal', x.ref))
    from ..pcb.pair import partner
    own = [_crystal_nets(cu, x.ref, lambda n: _quiet_net(ctx, n, gnds)) for x in xtals]
    near = {}
    for layer in cu.layers:
        ts = [t for t in cu.tracks if t.layer == layer]
        if not ts:
            continue
        tree = shapely.STRtree([t.line for t in ts])
        for t in ts:
            if t.net not in fast:
                continue
            zone = t.line.buffer(t.width / 2 + 2 * t.width, 8)
            for j in tree.query(zone):
                o = ts[j]
                if o.net in (t.net, partner(t.net)) or o.net in gnds:
                    continue
                if any(t.net in nets and o.net in nets for nets in own):
                    continue                   # one crystal's two lines, side by side by nature
                run = o.line.intersection(t.line.buffer(t.width / 2 + 2 * t.width
                                                        + o.width / 2, 8))
                if run.length > 0:
                    near.setdefault((t.net, o.net, layer), []).append(run)
    runs = {}                                   # the pieces of a run together
    for (a, b, layer), pieces in near.items():
        key = (*(sorted((a, b)) if b in fast else (a, b)), layer)       # two fast nets: said once
        runs[key] = max(runs.get(key, 0.0), unary_union(pieces).length)
    for (a, b, layer), run in sorted(runs.items()):
        if run > COUPLED:
            out.append(('warning', f'{_short(a)} runs within two track widths of {_short(b)} '
                        f'for {run:.1f} mm on {layer}: keep 3W (two widths between) from a '
                        'clock or fast signal to the others', a))
    return out


LIGHT_PART = re.compile(r'^(R|C|TP)\d')   # a branch to these alone carries their current
SHUNT_REF = re.compile(r'^R\d')          # one in series between two rated rails feeds the second


def _light(nc, p, rated, gnds):
    """A pad of a resistor, capacitor or test point whose other pads are on no other rated
    net: a branch to it carries its own small current, not the rail's (a divider, a
    pull-up, a decoupling capacitor, a probe pad).  One whose other pad is on another rated
    net (a current shunt, a series part) carries the rail's."""
    if not LIGHT_PART.match(p.ref):
        return False
    others = {q.net for q in nc.cu.pads_of(p.ref) if q.net and q.net != nc.name}
    return not (others & (set(rated) - gnds))


def _carrying(nc, rated, gnds):
    """The nodes of a rated net's copper (NetCopper) that carry its current: what is
    left when the branches that end only at resistors, capacitors and test points (a
    divider, a pull-up, a decoupling capacitor, a probe pad) are pruned from their ends
    inward.  A resistor or capacitor whose other pad is on another rated net (a current
    shunt, a series part) carries it: kept, with its branch."""
    def prunable(k):
        return k[0] in ('t', 'v') or (k[0] == 'p' and _light(nc, nc.items[k], rated, gnds))

    def end(k):       # a dead end: what is left round it all touches, so it joins nothing
        nb = [m for m in nc.adj[k] if m in alive]
        return all(b in nc.adj[a] for i, a in enumerate(nb) for b in nb[i + 1:])
    alive = set(nc.items)
    todo = [k for k in alive if prunable(k)]
    while todo:
        k = todo.pop()
        if k not in alive or not prunable(k) or not end(k):
            continue
        alive.discard(k)
        todo += [m for m in nc.adj[k] if m in alive]
    return alive


def _branch_currents(nc, narrow, sources, loads, full):
    """{track node: A} for the `narrow` tracks of a rated net (NetCopper).  Without them the
    rail's source still feeds what hangs on its pours and wide tracks; a narrow track
    carries what the loads cut off with it draw, and nothing when it only runs beside
    copper that feeds them all.  `sources`: the pad nodes that feed the rail, each taken as
    the only one that does: how two pins of a part share the current is not known, so a
    narrow track between them may carry all of it.  `loads`: {pad node: (ref, A or None)},
    None the whole rail's; the other sources are among them, as the current may leave by one
    (a connector that passes the rail on).  Tracks that no source reaches count as carrying
    `full`."""
    amps = dict.fromkeys(narrow, 0.0)
    reached = set()
    whole, parts = nc.islands(), nc.islands(without=narrow)
    for src in sources:
        joined = next(g for g in whole if src in g)
        fed = next(g for g in parts if src in g)
        reached |= joined
        for branch in nc.islands(without=fed):
            mine = branch & amps.keys()
            if not mine or not branch <= joined:
                continue
            draws = {loads[k] for k in branch if k in loads}
            total = full if any(a is None for _, a in draws) else min(
                full, sum(a for _, a in draws))
            for k in mine:
                amps[k] = max(amps[k], total)
    return {k: a if k in reached else full for k, a in amps.items()}


def _feeding(u, nc, pads):
    """The pads of a rated net that may feed it.  What feeds a pour stands in it: a connector
    on a branch of tracks, where `branch_a` says that the current is in the pour, is a load."""
    if u.in_tracks(nc.cu) >= u.current:
        return pads
    return {k: p for k, p in pads.items() if any(m[0] == 'f' for m in nc.adj[k])}


def power_widths(ctx):
    """R3: the tracks of a net with a `current_a` that carry it (not a branch
    to resistors, capacitors and test points alone: _carrying) as wide as IPC-2221 asks
    on their layer, but inside the courtyard of a part whose pad of the net is narrower
    (a neck-down to it).  A narrower track that a pour or wide tracks make up for passes, and
    one that alone feeds parts of [intent.loads] carries what they draw (_branch_currents).
    The tracks of a net poured for its current carry its `branch_a` at most where one is given,
    and the pour itself is solved for the load cases (load_cases).
    On two layers a rail of more than POUR_CURRENT A is a pour."""
    from shapely.ops import unary_union

    from ..pcb.current import track_width
    cu, uses = ctx.copper, ctx.net_uses
    rated = {n: u for n, u in uses.items() if u.current and u.kind != 'ground'}
    if not rated:
        raise Skip('no net with a `current_a` in [intent.nets]')
    oz, rise = _layer_oz(ctx), _routing(ctx).temp_rise
    parts = ctx.board_parts
    gnds = ctx.ground_nets
    out = []
    for net in sorted(rated, key=natural):
        u = rated[net]
        nc = cu.net(net)
        carry = {id(nc.items[k]) for k in _carrying(nc, rated, gnds) if k[0] == 't'}
        most = u.in_tracks(cu)
        if most < u.current:
            solved = [c.name for c in ctx.placement.load_cases
                      if any(p.net == net for p in c.paths)]
            what = (f'{_short(net)}: {u.current:g} A runs in its pours, {most:g} A at most in '
                    'its tracks')
            out.append(('info', f'{what}: the pours are solved for {", ".join(solved)}', net)
                       if solved else
                       ('warning', f'{what}: nothing measures the pours. Give the full load and '
                        'the uneven ones in [[intent.load_cases]] (kh pcb power)', net))
        need = {L: track_width(most, oz[L], not cu.outer(L), rise) for L in cu.layers}
        # a track may neck down inside the courtyard of a part whose pad of the net is
        # narrower than the width (setup.necks())
        necks = {p.ref for p in cu.pads if p.net == net
                 and any(min(p.size) < need[L] - 1e-3 for L in p.layers)}
        yards = [parts[r].courtyard for r in necks
                 if r in parts and parts[r].courtyard is not None]
        yards = unary_union(yards) if yards else None
        pads = nc.of('p')
        draws = ctx.placement.loads
        src = _rail_sources(cu, net, _feeding(u, nc, pads), set(rated) - gnds)
        src = [k for k in src if pads[k].ref not in draws] or src     # declared a load
        loads = {k: (p.ref, draws.get(p.ref)) for k, p in pads.items()
                 if not _light(nc, p, rated, gnds)}
        narrow = [k for k, t in nc.of('t').items() if t.width < need[t.layer] - 1e-3]
        amps = _branch_currents(nc, narrow, src, loads, most)
        thin = []
        for k in narrow:
            t = nc.items[k]
            if id(t) not in carry or t.width >= track_width(
                    amps[k], oz[t.layer], not cu.outer(t.layer), rise) - 1e-3:
                continue
            if (t.line.difference(yards).length if yards is not None else t.length) > 0.05:
                thin.append((t, amps[k]))
        if thin:
            t, a = min(thin, key=lambda x: x[0].width)
            wide = track_width(a, oz[t.layer], not cu.outer(t.layer), rise)
            out.append(('error', f'{_short(net)} ({u.cls}, {most:g} A): {len(thin)} '
                        f'track{"s" if len(thin) > 1 else ""} narrower than IPC-2221 estimates on '
                        f'its layer, e.g. {t.width:g} mm on {t.layer} at {_uv(ctx, t.a)}, where '
                        f'{wide:.2f} mm carries ' + ('it' if a == most else f'its {a:g} A')
                        + ': widen them (a neck-down to a pad stays inside its part\'s '
                        'courtyard), or give the parts they feed their own current in '
                        '[intent.loads]', net))
        if (len(cu.layers) == 2 and u.current > POUR_CURRENT
                and not any(z.net == net for z in cu.copper_zones())):
            out.append(('warning', f'{_short(net)} carries {u.current:g} A on a two-layer '
                        'board: a pour on the top, not a track', net))
    return out


def _thermal_case(ctx, res, view=None):
    """Report the same unrounded board peak used for the R3 limit comparison."""
    view = view or ctx.placement
    row = dict(case=res.case.name, air_c=view.air, cooling_w_m2k=view.cooling,
               max_board_c=view.max_board, peak_c=None, peak_mm=None, margin_c=None)
    if res.heat is not None:
        peak = res.heat.most + view.air
        at = [v - origin for v, origin in zip(res.heat.where, ctx.board_origin)]
        row.update(status='estimated', peak_c=peak, peak_mm=at)
        if view.max_board is not None:
            row['margin_c'] = view.max_board - peak
    elif not res.case.steady:
        row.update(status='inapplicable', reason='burst case, no steady temperature')
    elif res.problems:
        row.update(status='unavailable', reason='; '.join(res.problems))
    elif view.cooling is None:
        row.update(status='unavailable', reason='no intent.thermal.cooling_w_m2k')
    else:
        row.update(status='unavailable', reason='no closed board outline')
    return row


def thermal_text(row):
    """Render the case separately from findings, whose text can match a waiver."""
    name = row['case']
    if row['status'] != 'estimated':
        return f"{name}: {row['status']} ({row['reason']})"
    u, v = row['peak_mm']
    margin = row['margin_c']
    if margin is None:
        result = 'no board temperature limit'
    else:
        direction = 'over' if margin < 0 else 'remaining'
        result = f"{abs(margin):.4g} °C {direction} (limit {row['max_board_c']:g} °C)"
    return (f"{name}: {row['peak_c']:g} °C at ({u:.2f}, {v:.2f}) mm, {result}, "
            f"air {row['air_c']:g} °C, cooling {row['cooling_w_m2k']:g} W/(m² K) per side")


def load_cases(ctx):
    """R3: each load case of [intent] solved through the copper as it is (pcb.power): what
    joins its ends, the drop, the loss, the vias that carry more than they should and, for a
    steady case with a cooling given, the board's temperature against
    intent.thermal.max_board_c."""
    from ..pcb.current import rail_voltage, via_capacity
    from ..pcb.power import footprint_area
    view, opts = ctx.placement, _routing(ctx)
    if not view.load_cases:
        raise Skip('no [[intent.load_cases]] to solve the copper for')
    cu = ctx.copper
    if not (cu.tracks or cu.vias or cu.fills):
        raise Skip('nothing routed yet')
    thermal = []
    out, crowded = Findings(thermal=thermal), {}
    for res in ctx.solved_cases:
        name = res.case.name
        estimate = _thermal_case(ctx, res)
        thermal.append(estimate)
        out += [('error', f'{name}: {why}', '') for why in res.problems]
        for f in (f for f in res.flows if f):
            layer, (level, at) = max(f.peak.items(), key=lambda x: x[1][0])
            busy = f.vias[0] if f.vias else None
            volts = rail_voltage(f.net)
            out.append(('info', f'{name}: {_short(f.net)} {f.amps:g} A: {f.drop * 1000:.0f} mV '
                        f'drop, {f.loss:.2f} W in the copper, {level:.1f} A per mm of width at '
                        f'most ({layer} at {_uv(ctx, at)})'
                        + (f', busiest via {busy.amps:.1f} A at {_uv(ctx, busy.at)}' if busy
                           else ''), f.net))
            if volts and f.drop / volts > opts.rail_drop + 1e-9:
                out.append(('warning', f'{name}: {_short(f.net)} drops {f.drop / volts:.1%} of its '
                            f'{volts:g} V, more than {opts.rail_drop:.0%}: more copper', f.net))
            full = [v for v in f.vias if v.amps > via_capacity(v.drill, opts.via_current) + 1e-9]
            if full:
                crowded.setdefault(f.net, []).append((full[0].amps, name, full))
        if res.heat is None:
            continue
        h, air = res.heat, view.air
        parts = sorted(((h.at(footprint_area(cu, r)) + air, r) for r, _ in res.case.watts),
                       reverse=True)[:3]
        u, v = estimate['peak_mm']
        said = (f"{name}: {h.watts:.1f} W: the board reaches {estimate['peak_c']:.0f} C at "
                f'({u:.2f}, {v:.2f}) in air of {air:g} C, cooled by {view.cooling:g} W/(m2 K)'
                + (' (under ' + ', '.join(f'{r} {t:.0f} C' for t, r in parts) + ')' if parts
                   else ''))
        over = estimate['margin_c'] is not None and estimate['margin_c'] < 0
        out.append(('error' if over else 'info', said + (
            f', more than {view.max_board:g} C: less loss, more copper or more air' if over
            else ''), ''))
    for net, cases in crowded.items():           # once per net, for its worst case
        amps, name, full = max(cases, key=lambda x: x[0])
        most = via_capacity(full[0].drill, opts.via_current)
        out.append(('warning', f'{_short(net)}: {len(full)} via{"s" if len(full) > 1 else ""} '
                    f'above the {most:.1f} A that one is good for in {name!r}, {amps:.1f} A at '
                    f'{_uv(ctx, full[0].at)} the most: add vias there, or spread the ones that are',
                    net))
    return out


def _required_path(case, res, net):
    """Match the path spelling in the declaration, then check the resolved net is unique."""
    indices = [i for i, path in enumerate(case.paths) if path.net == net]
    if len(indices) != 1:
        raise ValueError(f'need one path for {net!r} in this case')
    i, = indices
    path = res.case.paths[i]
    if sum(p.net == path.net for p in res.case.paths) != 1:
        raise ValueError(f'multiple paths on {path.net}, currents may overlap')
    if res.flows[i] is None:
        raise ValueError('; '.join(res.problems))
    if set(path.sources) & set(path.sinks):
        raise ValueError(f'{net!r} uses the same terminal as source and load')
    return path, res.flows[i].drop


def _voltage_budget(req, case, res, row):
    """Bounds for a single DC loop at the declared current. No implicit zero losses."""
    supply, forward = _required_path(case, res, req.supply)
    back, reverse = _required_path(case, res, req.return_net)
    row.update(supply_drop_v=forward, return_drop_v=reverse, current_a=supply.amps)
    if supply.net == back.net or supply.amps != back.amps:
        raise ValueError('need distinct supply and return nets with equal current')
    ends = (supply.sources, supply.sinks, back.sources, back.sinks)
    if any(len(end) != 1 for end in ends):
        raise ValueError('need a single source and load on each path')
    source, load, start, stop = (end[0].partition('.')[0] for end in ends)
    if source == load or (start, stop) != (load, source):
        raise ValueError('return path must run from the load back to the source')
    row.update(source_ref=source, load_ref=load)
    unknown = [k for k in ('other_drop_v', 'copper_tolerance') if getattr(req, k) is None]
    if unknown:
        raise ValueError('unknown ' + ', '.join(unknown))
    drop = forward + reverse
    low = req.source_v[0] - drop * (1 + req.copper_tolerance) - req.other_drop_v[1]
    high = req.source_v[1] - drop * (1 - req.copper_tolerance) - req.other_drop_v[0]
    row.update(value=[low, high], margin=min(low - req.load_v[0], req.load_v[1] - high))


def _operating_limit(ctx, req, case, res, row, view=None):
    intent = ctx.p.intent
    if req.kind == 'thermal':
        row['scope'] = 'board'
        row['limit'] = intent.thermal.max_board_c
    elif req.kind == 'rail_drop':
        row['scope'] = req.net
        fraction = intent.routing.rail_drop_fraction
        row['rail_drop_fraction'] = fraction
        if fraction is not None:
            row['limit'] = req.nominal_v * fraction
    else:
        row['scope'] = f'{req.supply} and {req.return_net}'
        row['limit'] = list(req.load_v)
    if case is None:
        raise ValueError(f'unknown load case {req.case!r}')
    if res is None:
        if not (ctx.copper.tracks or ctx.copper.vias or ctx.copper.fills):
            raise ValueError('no routed copper')
        raise ValueError('unresolved nets or parts in the case, see R3 intent')
    if req.kind == 'thermal':
        estimate = _thermal_case(ctx, res, view)
        row['thermal'] = estimate
        if estimate['status'] != 'estimated':
            raise ValueError(estimate['reason'])
        if row['limit'] is None:
            raise ValueError('no intent.thermal.max_board_c')
        row.update(value=estimate['peak_c'], margin=estimate['margin_c'])
    elif req.kind == 'rail_drop':
        path, drop = _required_path(case, res, req.net)
        if row['limit'] is None:
            raise ValueError('no explicit intent.routing.rail_drop_fraction')
        row.update(value=drop, margin=row['limit'] - drop, current_a=path.amps)
    else:
        _voltage_budget(req, case, res, row)


def _corner(ctx, res, corner):
    """Linear DC paths share the base grid. Recompute heat with the changed losses."""
    from ..pcb.power import NotJoined, heat
    view = ctx.placement
    if corner.air_c is not None:
        view = replace(view, air=corner.air_c)
    if corner.cooling_w_m2k is not None:
        view = replace(view, cooling=corner.cooling_w_m2k)
    paths = tuple(replace(p, amps=p.amps * corner.load_factor) for p in res.case.paths)
    watts = tuple((ref, w * corner.watts_factor) for ref, w in res.case.watts)
    flows = [f.scaled(path.amps) if f else None for f, path in zip(res.flows, paths)]
    trial = replace(res, case=replace(res.case, paths=paths, watts=watts), flows=flows,
                    heat=None, problems=res.problems.copy())
    if trial.case.steady and view.cooling and ctx.outline is not None and not trial.problems:
        try:
            trial.heat = heat(ctx.copper, ctx.outline, list(_layer_oz(ctx).values()),
                              flows, dict(watts), view.cooling)
        except NotJoined as exc:
            trial.problems.append(str(exc))
    return trial, view


def _compare(ctx, req, case, res, row, cache):
    for c in ctx.p.intent.corners:
        if c.case != req.case:
            continue
        if c.name not in cache:
            cache[c.name] = _corner(ctx, res, c)
        trial, view = cache[c.name]
        sample = c.model_dump()
        row.setdefault('corners', []).append(sample)
        try:
            _operating_limit(ctx, req, case, trial, sample, view)
        except ValueError as exc:
            sample.update(status='missing', reason=str(exc))
            raise ValueError(f'{c.name}: {exc}') from exc
        sample.update(margin_lost=row['margin'] - sample['margin'],
                      status='failed' if sample['margin'] < 0 else 'passed')
        if 'worst_margin' not in row:
            row.update(limiting='base', worst_margin=row['margin'])
        if sample['margin'] < row['worst_margin']:
            row.update(limiting=c.name, worst_margin=sample['margin'])


def requirement_text(row):
    def number(value):
        if isinstance(value, (tuple, list)):
            return ' to '.join(f'{x:.6g}' for x in value)
        return f'{value:.6g}'

    title = (f"{row['id']} ({row['kind']}, {row['scope']}, {row['case']}, {row['method']}, "
             f"{row['source']} rev {row['revision']})")
    if row['status'] == 'missing':
        return f"{title}: missing evidence, {row['reason']}"
    unit = row['unit']
    worst = ''
    if 'limiting' in row:
        worst = (f", limiting {row['limiting']} margin {row['worst_margin']:.5g} {unit}"
                 f" (lost {row['margin'] - row['worst_margin']:.5g} {unit} from base)")
    return (f"{title}: {row['status']}, {number(row['value'])} {unit}, "
            f"limit {number(row['limit'])} {unit}, margin {row['margin']:.5g} {unit}{worst}")


def operating_limits(ctx):
    """R8: required cases block even when R3 alone would skip an optional calculation."""
    intent = ctx.p.intent
    limits = [req for req in intent.requirements if req.due == 'routing'] if intent else []
    if not limits:
        raise Skip('no operating limits declared in [[intent.requirements]]')
    cases = {case.name: case for case in intent.load_cases}
    cu = ctx.copper
    solved = {res.case.name: res for res in ctx.solved_cases} if (
        cu.tracks or cu.vias or cu.fills) else {}
    rows, missing = [], []
    out = Findings(requirements=rows)
    cache = {}
    for req in limits:
        row = dict(req.model_dump(mode='json'), value=None, limit=None, margin=None)
        rows.append(row)
        try:
            _operating_limit(ctx, req, cases.get(req.case), solved.get(req.case), row)
            _compare(ctx, req, cases[req.case], solved[req.case], row, cache)
        except ValueError as exc:
            row.update(status='missing', reason=str(exc))
            missing.append(requirement_text(row))
            continue
        row['status'] = 'failed' if row.get('worst_margin', row['margin']) < 0 else 'passed'
        if row['status'] == 'failed':
            out.append(('error', requirement_text(row), req.id))
    if missing:
        out.measurements.update(status='missing', needs='intent', reason='; '.join(missing))
    return out


def _via_clusters(nc):
    """[[via node]]: a net's vias side by side (centres within 2.5 diameters), together."""
    vs = list(nc.vias().items())
    groups = []
    for k, v in vs:
        hit = [g for g in groups if any(math.dist(v.at, nc.items[m].at)
                                        <= 2.5 * max(v.d, nc.items[m].d) for m in g)]
        merged = [k] + [m for g in hit for m in g]
        groups = [g for g in groups if g not in hit] + [merged]
    return groups


def _rail_sources(cu, net, pads, rails=()):
    """The pads a rail's current comes from: its power_out pins; else the rail's end of an
    inductor or ferrite in series (a switching regulator's output, a filtered supply: its
    other pad on another net, not ground); else its connector pins; else the rail's end of a
    FET, diode or resistor in series with another of `rails` (a soft start, a load switch,
    reverse polarity protection, a current shunt)."""
    src = [k for k, p in pads.items() if p.pintype == 'power_out']
    if src:
        return src
    src = [k for k, p in pads.items() if SERIES_REF.match(p.ref) and any(
        q.net and q.net != net and q.net not in ('GND',) for q in cu.pads_of(p.ref))]
    src = src or [k for k, p in pads.items() if CONNECTOR_REF.match(p.ref)]
    return src or [k for k, p in pads.items() if (PASS_REF.match(p.ref) or SHUNT_REF.match(
        p.ref)) and any(
        q.net != net and q.net in rails for q in cu.pads_of(p.ref))]


def power_paths(ctx):
    """R3: from each rated net's source (a power_out pin, else an inductor or ferrite in
    series, else a connector pin, else a FET or diode in series: _rail_sources) to its
    loads (pins of parts other than the light ones, _light: a feedback divider or a pull-up
    draws no load current): a via cluster that the
    whole current must pass holds enough vias side by side (a lone one loaded past
    SPARE_VIA of what it carries is a warning: nothing is left if it opens), and the drop
    to the farthest load at the net's full current is within `rail_drop` of the rail's
    voltage.  Each rail's drop is reported (R7's log)."""
    from ..pcb.current import (
        SPARE_VIA,
        rail_voltage,
        track_resistance,
        via_capacity,
        via_resistance,
        vias_for,
    )
    cu, uses, opts = ctx.copper, ctx.net_uses, _routing(ctx)
    rated = {n: u for n, u in uses.items() if u.current and u.kind != 'ground'}
    if not rated:
        raise Skip('no net with a `current_a` in [intent.nets]')
    _routed(ctx)
    oz = _layer_oz(ctx)
    out = []
    for net in sorted(rated, key=natural):
        u = rated[net]
        nc = cu.net(net)
        pads = nc.of('p')
        src = _rail_sources(cu, net, _feeding(u, nc, pads), set(rated) - ctx.ground_nets)
        if not src:
            out.append(('info', f'{_short(net)}: no source (a power_out pin, an inductor or '
                        'ferrite in series, a connector, or a FET, diode or shunt in series with '
                        'another rail that has a `current_a`) found: its vias and drop are not '
                        'measured', net))
            continue
        reach = set().union(*[g for g in nc.islands() if g & set(src)])
        loads = [k for k, p in pads.items() if k not in src and k in reach
                 and not _light(nc, p, rated, ctx.ground_nets)]
        if not loads:
            continue
        for cluster in _via_clusters(nc):
            groups = [g for g in nc.islands(without=cluster) if g & set(src)]
            if any(x in g for g in groups for x in loads):
                continue                     # the current has another way round
            drill = min(nc.items[k].drill for k in cluster)
            need = vias_for(u.current, drill, opts.via_current)
            at = nc.items[cluster[0]].at
            carries = via_capacity(drill, opts.via_current)
            if len(cluster) == need == 1 and u.current > SPARE_VIA * carries + 1e-9:
                out.append(('warning', f'{_short(net)}: one via at {_uv(ctx, at)} carries all of '
                            f'its {u.current:g} A, of the {carries:.1f} A it is good for: a second '
                            'beside it keeps the rail when one barrel opens', net))
            if len(cluster) < need:
                out.append(('error', f'{_short(net)}: {len(cluster)} via'
                            + ('s' if len(cluster) > 1 else '') + f' at {_uv(ctx, at)} carr'
                            + ('y' if len(cluster) > 1 else 'ies') + f' all of its '
                            f'{u.current:g} A ({carries:.1f} A '
                            f'each): {need} side by side, across the current\'s way', net))

        def ohm(k, nc=nc):
            it = nc.items[k]
            if k[0] == 't':
                return track_resistance(it.length, it.width, oz[it.layer])
            if k[0] == 'v':
                return via_resistance(it.drill, cu.thickness)
            return 0.0
        worst = None
        for x in loads:
            found = nc.path(src, [x], cost=ohm)
            if found and (worst is None or found[0] > worst[0]):
                worst = (found[0], found[1][0], x)
        if worst is None:
            continue
        amps = u.in_tracks(cu)               # a fill has no resistance here
        drop = worst[0] * amps
        a, b = nc.items[worst[1]], nc.items[worst[2]]
        where = f'from {a.ref} pad {a.num} to {b.ref} pad {b.num} at {amps:g} A'
        volts = rail_voltage(net)
        if volts:
            share = drop / volts
            high = share > opts.rail_drop + 1e-9
            out.append(('warning' if high else 'info', f'{_short(net)}: {drop * 1000:.0f} mV '
                        f'drop ({share:.1%} of {volts:g} V) {where}'
                        + (f', more than {opts.rail_drop:.0%}: widen it, or make it a pour'
                           if high else ''), net))
        else:
            out.append(('info', f'{_short(net)}: {drop * 1000:.0f} mV drop {where}', net))
    return out


def _corners(cu):
    """[(net, layer, (x, y), [unit directions out of the point])] where tracks of a net
    meet on a layer, away from its pads and vias: every track end there, and both ways
    along a track whose middle the point lies on (a T)."""
    import shapely
    from shapely.geometry import Point
    by = {}
    for t in cu.tracks:
        if t.length > 1e-4:                  # a zero-length track has no direction
            by.setdefault((t.net, t.layer), []).append(t)
    out = []
    for (net, layer), ts in by.items():
        ends = {}
        for t in ts:
            for e, p in ((0, t.a), (1, t.b)):
                ends.setdefault((round(p[0], 4), round(p[1], 4)), []).append(t.direction(e))
        stops = [p.shape for p in cu.pads if p.net == net and layer in p.layers]
        stops += [v.copper for v in cu.vias if v.net == net and layer in v.layers]
        stop = shapely.STRtree(stops) if stops else None
        lines = shapely.STRtree([t.line for t in ts])
        for key, dirs in ends.items():
            pt = Point(key)
            if stop is not None and len(stop.query(pt, predicate='intersects')):
                continue
            dirs = list(dirs)
            for j in lines.query(pt.buffer(1e-3)):
                t = ts[j]
                if min(math.dist(key, t.a), math.dist(key, t.b)) < 1e-3 or \
                        t.line.distance(pt) > 1e-3 or t.mid is not None:
                    continue
                for far in (t.a, t.b):
                    n = math.dist(key, far)
                    dirs.append(((far[0] - key[0]) / n, (far[1] - key[1]) / n))
            if len(dirs) >= 2:
                out.append((net, layer, key, dirs))
    return out


def _angle(a, b):
    """Degrees between two unit vectors."""
    return math.degrees(math.acos(max(-1.0, min(1.0, a[0] * b[0] + a[1] * b[1]))))


def _tuned(tree):
    """UUIDs of the tracks in KiCad's length-tuning patterns: their bends are the purpose."""
    return {str(u) for g in find_all(tree, 'generated') for u in (find(g, 'members') or [])[1:]}


def track_room(ctx):
    """Where the tracks of the board may run (pcb.straight.Room), or None without a project file,
    which has the clearances."""
    from ..pcb.joints import copper, rule_areas
    from ..pcb.repair import Limits
    from ..pcb.straight import Room
    base = os.path.splitext(ctx.board)[0]
    if not os.path.exists(base + '.kicad_pro'):
        return None
    rules = ''
    if os.path.exists(base + '.kicad_dru'):
        with open(base + '.kicad_dru', encoding='utf-8') as f:
            rules = f.read()
    cu = copper(ctx.board_tree)
    return Room(cu, Limits(base + '.kicad_pro'), ctx.outline, rule_areas(ctx.board_tree, cu),
                ctx.ground_nets, rules, _manners(ctx))


def _manners(ctx):
    """What R2, R5 and R6 ask of a track beside its clearance (pcb.straight.Manners)."""
    from shapely.ops import unary_union

    from ..pcb.pair import partner
    from ..pcb.straight import Manners
    cu, uses, gnds = ctx.copper, ctx.net_uses, ctx.ground_nets
    fast = {n for n, u in uses.items() if u.kind in ('clock', 'high_speed')}
    own = [_crystal_nets(cu, x.ref, lambda n: _quiet_net(ctx, n, gnds))
           for x in ctx.board_parts.values() if is_crystal(x)]

    def spaced(a, b):
        if a in gnds or b in gnds or partner(a) == b or any(a in s and b in s for s in own):
            return None
        return a if a in fast else b if b in fast else None
    loud = {n for n, u in uses.items() if u.kind == 'switching'}
    noisy = {L: [g for _, g in cu.items_on(L, loud)] for L in cu.layers}
    return Manners(
        frozenset(_critical_nets(ctx)), frozenset(_plane_nets(ctx)), spaced, COUPLED,
        tuple((layers, area, mine | set(gnds)) for layers, area, mine, _ in
              _crystal_areas(ctx).values()),
        frozenset(_feedback_nets(ctx, loud)),
        {L: unary_union(gs) for L, gs in noisy.items() if gs}, FB_REACH, _corners_crossed)


def _feedback_nets(ctx, switching):
    return {p.net for p in ctx.copper.pads if p.net and p.net not in ctx.ground_nets
            and p.net not in switching and (FEEDBACK_NET.match(_short(p.net))
                                            or FEEDBACK_NET.match(p.pinfunction or '-'))}


def _corners_crossed(line, q):
    """How often a track's line crosses the outline of a rectangular SMD pad near a corner (R6)."""
    return len(_near_corners(line, q)) if q.smd and q.form in ('rect', 'roundrect') else 0


def _near_corners(line, q):
    from shapely.geometry import Point, Polygon
    cross = line.intersection(Polygon(q.corners()).exterior)
    return [(c.x, c.y) for c in (_parts(cross) if cross.geom_type != 'Point' else [cross])
            if c.geom_type == 'Point' and min(c.distance(Point(k)) for k in q.corners()) < min(
                CORNER * min(q.size), CORNER_MAX)]


def spare_bends(ctx, room=None):
    """Each (pcb.straight.Line, points of a straighter way that fits) of the board's tracks, looked
    for one after the other in `room` (straight.Room; the board's own by default): lines with
    bends to spare, and those at odd angles.  Not asked: the nets of `any_angle`, length-tuning
    patterns, and bends to spare of pairs, whose lines bend together."""
    from ..pcb.straight import lines
    cu, uses, tuned, free = _routed(ctx), ctx.net_uses, _tuned(ctx.board_tree), _any_angle(ctx)
    room = room or track_room(ctx)
    for line in lines(cu) if room is not None else ():
        if line.net in free or any(t.uuid in tuned for t in line.tracks):
            continue
        new = line.straighter(room, line.net in uses and uses[line.net].kind == 'pair')
        if new is not None:
            yield line, new


def _any_angle(ctx):
    """The nets whose tracks may run and bend as they like (intent.routing.any_angle)."""
    return {n for n in ctx.copper.nets for p in _routing(ctx).any_angle
            if fnmatch.fnmatchcase(n, p) or fnmatch.fnmatchcase(_short(n), p)}


def _turned_pads(cu):
    """{(net, layer): [Pad]} of the pads that stand at an odd angle."""
    out = {}
    for q in cu.pads:
        if min(q.rot % 45, -q.rot % 45) > 0.5:
            for L in q.layers:
                out.setdefault((q.net, L), []).append(q)
    return out


def track_shapes(ctx):
    """R4: a track runs horizontally, vertically or at 45 degrees and turns by 45 or 90 degrees,
    an arc too, and no line of tracks has bends that a straighter way on its layer would save.
    A track that leaves the pad of a turned part along it may have the part's angle.  To lay the
    tracks straight is work of the stage: it keeps the gate shut, and no edit from being made."""
    from shapely.geometry import Point

    from ..pcb.straight import heads, turn
    cu, free = _routed(ctx), _any_angle(ctx)
    odd, sharp, turned = [], [], _turned_pads(cu)
    for t in cu.tracks:
        if t.net in free or t.length < 1e-6:
            continue
        a, b = heads(t)
        if a is None or b is None:
            angle = math.degrees(math.atan2(t.a[1] - t.b[1], t.b[0] - t.a[0])) % 180
            if t.mid is None and any(
                    min((angle - q.rot) % 45, (q.rot - angle) % 45) < 1.0
                    and any(q.shape.intersects(Point(p)) for p in (t.a, t.b))
                    for q in turned.get((t.net, t.layer), ())):
                continue
            odd.append((t.net, t.layer, t.a, f' ({angle:.1f} degrees)' if t.mid is None else
                        ' (an arc)'))
        elif turn(a, b) > 2:
            sharp.append((t.net, t.layer, t.mid))
    # tracks that lie on each other (0 degrees) look like one, and make no bend
    sharp += [(net, layer, p) for net, layer, p, dirs in _corners(cu)
              if net not in free and len(dirs) == 2 and OVERLAP < _angle(*dirs) < 89.0]
    out = []
    if odd:
        net, layer, p, angle = odd[0]
        out.append(('error', f'{len(odd)} track' + ('s' if len(odd) > 1 else '') + ' at an odd '
                    f'angle ({_nets({x[0] for x in odd})}), e.g. {_short(net)} on {layer} at '
                    f'{_uv(ctx, p)}{angle}: tracks run horizontally, vertically or at 45 degrees '
                    '(kh pcb straighten)', '', True))
    if sharp:
        net, layer, p = sharp[0]
        out.append(('error', f'{len(sharp)} bend' + ('s' if len(sharp) > 1 else '') + ' sharper '
                    f'than 90 degrees ({_nets({x[0] for x in sharp})}), e.g. {_short(net)} on '
                    f'{layer} at {_uv(ctx, p)}: tracks turn by 45 or 90 degrees '
                    '(kh pcb straighten)', '', True))
    spare = [x for x in spare_bends(ctx) if x[0].square]
    if spare:
        line, new = max(spare, key=lambda x: x[0].bends - len(x[1]) + 2)
        way = ' by ' + ', '.join(_uv(ctx, p) for p in new[1:-1]) if len(new) > 2 else ''
        fewer = f'{len(new) - 2} would do,{way}' if way else 'a straight track fits'
        out.append(('error', f'{len(spare)} line' + ('s' if len(spare) > 1 else '') + ' of tracks '
                    f'with bends to spare ({_nets({x[0].net for x in spare})}), e.g. '
                    f'{_short(line.net)} on {line.layer} from {_uv(ctx, line.points[0])} to '
                    f'{_uv(ctx, line.points[-1])}: {line.bends} bends where {fewer} '
                    '(kh pcb straighten)', '', True))
    return out


def signal_routing(ctx):
    """R4: a general signal net has at most `signal_vias` vias; no via in an SMD pad
    smaller than VIA_IN_PAD_AREA; on two layers, each bottom jumper of a signal is one
    straight track at most `jumper` long."""
    import shapely
    from shapely.geometry import Point
    cu, uses, opts = _routed(ctx), ctx.net_uses, _routing(ctx)
    zoned = {z.net for z in cu.copper_zones()}
    count = {}
    for v in cu.vias:
        count[v.net] = count.get(v.net, 0) + 1
    out = []
    many = sorted((n for n, c in count.items() if c > opts.signal_vias and n not in zoned
                   and uses.get(n) and uses[n].kind == 'general'), key=natural)
    if many:
        out.append(('warning', f'{len(many)} signal net' + ('s' if len(many) > 1 else '')
                    + f' with more than {opts.signal_vias} vias: '
                    + ', '.join(f'{_short(n)} ({count[n]})' for n in many[:LISTED])
                    + ': route them on one layer, dipping only to cross', ''))
    small = [p for p in cu.pads if p.smd and p.shape.area < VIA_IN_PAD_AREA]
    if small:
        tree = shapely.STRtree([p.shape for p in small])
        hits = []
        for v in cu.vias:
            for j in tree.query(Point(v.at), predicate='intersects'):
                if set(small[j].layers) & set(v.layers):
                    hits.append((v, small[j]))
        if hits:
            v, p = hits[0]
            out.append(('warning', f'{len(hits)} via' + ('s' if len(hits) > 1 else '')
                        + f' in SMD pads, e.g. in {p.ref} pad {p.num} at {_uv(ctx, v.at)}: '
                        'only where the house fills and caps them (ask the user, kh ask --rule '
                        'R4); otherwise beside the pad', p.ref))
    if len(cu.layers) == 2:
        bottom = cu.layers[-1]
        signal, bent = {n for n, u in uses.items() if u.kind not in ('ground', 'power')} - zoned, {}
        for net, L, p, dirs in _corners(cu):
            if L == bottom and len(dirs) == 2 and _angle(*dirs) < 179.0:
                bent.setdefault(net, set()).add(p)
        for net in sorted(signal, key=natural):
            ts = [t for t in cu.tracks if t.net == net and t.layer == bottom]
            runs = []
            for t in ts:                      # bottom tracks joined end to end, one run
                hit = [r for r in runs if any(t.copper.intersects(o.copper) for o in r)]
                runs = [r for r in runs if r not in hit] + [[o for r in hit for o in r] + [t]]
            for r in runs:
                length = sum(t.length for t in r)
                ends = {(round(p[0], 4), round(p[1], 4)) for t in r for p in (t.a, t.b)}
                bends = len(ends & bent.get(net, set())) + sum(t.mid is not None for t in r)
                if length > opts.jumper + 1e-6:
                    out.append(('warning', f'{_short(net)}: {length:.1f} mm on {bottom} from '
                                f'{_uv(ctx, r[0].a)}, more than {opts.jumper:g} mm: a bottom '
                                'jumper only crosses another track, short and straight, and '
                                'cuts the ground plane', net))
                elif bends > 1:                 # two vias that are not in line need one
                    out.append(('warning', f'{_short(net)}: its jumper on {bottom} at '
                                f'{_uv(ctx, r[0].a)} bends {bends} times: once at most', net))
    return out


def _critical_nets(ctx):
    """The nets whose tracks stay over unbroken plane (R5): by their kind, and crystals'."""
    from ..pcb.spec import CRITICAL_KINDS
    crit = {n for n, u in ctx.net_uses.items() if u.kind in CRITICAL_KINDS}
    for x in ctx.board_parts.values():
        if is_crystal(x):
            crit |= {p.net for p in ctx.copper.pads_of(x.ref) if p.net
                     and not _quiet_net(ctx, p.net, ctx.ground_nets)}
    return crit


def _plane_nets(ctx):
    """The nets whose pours are a reference plane (R5): ground, power, and one that covers much
    of the board."""
    from ..pcb.spec import CRITICAL_KINDS
    uses, outline = ctx.net_uses, ctx.outline
    big = {z.net for z in ctx.copper.copper_zones() if outline is not None
           and z.outline.intersection(outline).area >= PLANE_ZONE * outline.area}
    planes = set(ctx.ground_nets) | big | {n for n, u in uses.items() if u.kind == 'power'}
    # A wide signal pour, or the trace's own pour, is not evidence of a return path.
    return planes - {n for n, u in uses.items() if u.kind in CRITICAL_KINDS}


def reference_planes(ctx):
    """R5: every critical track (switch nodes, clocks, high-speed nets, pairs, analog
    nets, crystal nets) over unbroken plane on the layer next to it; the ground plane
    with no neck narrower than `plane_neck` between two parts of it."""
    import shapely
    from shapely.ops import nearest_points, unary_union

    from ..pcb.spec import CRITICAL_KINDS
    cu, uses, opts = ctx.copper, ctx.net_uses, _routing(ctx)
    zones = cu.copper_zones()
    if not zones or not cu.filled:
        declared = {t.net for t in cu.tracks if t.net in uses and uses[t.net].stated
                    and uses[t.net].kind in CRITICAL_KINDS}
        if declared:
            return [('error', f'no filled reference plane to verify declared critical nets '
                     f'{_nets(declared)}. Check the stack-up and refill zones', '')]
    if not zones:
        raise Skip('no copper zones: no planes yet (R1)')
    out = []
    unfilled = cu.unfilled_zones()
    if unfilled:
        out.append(('warning', f'{len(unfilled)} copper zones not filled ('
                    f'{_nets({z.net for z in unfilled})}): fill them (B in KiCad) before the '
                    'planes can be read', ''))
    if not cu.filled:
        return out
    gnds = ctx.ground_nets
    outline = ctx.outline
    planes, crit = _plane_nets(ctx), _critical_nets(ctx)
    plane_on = {L: cu.fill_of(planes, L) for L in cu.layers}
    gaps, cover = {}, {}
    for t in cu.tracks:
        if t.net not in crit:
            continue
        key = (t.net, t.layer)
        if key not in cover:            # the plane may open round the net's own holes
            under = [plane_on[L] for L in cu.adjacent(t.layer) if plane_on[L] is not None]
            under += [v.copper.buffer(OWN_HOLE, 8) for v in cu.vias if v.net == t.net]
            under += [p.shape.buffer(OWN_HOLE, 8) for p in cu.pads
                      if p.net == t.net and p.through]
            cover[key] = unary_union(under) if under else None
            if cover[key] is not None:
                shapely.prepare(cover[key])
        c = cover[key]
        if c is not None and c.contains(t.line):
            continue
        off = t.line.difference(c) if c is not None else t.line
        if off.length > 1e-6:
            gaps.setdefault(t.net, []).append((off.length, t, off))
    for net in sorted(gaps, key=natural):
        total = sum(x[0] for x in gaps[net])
        if total <= GAP_TOLERANCE + 1e-6:
            continue  # apply tolerance once per net, regardless of segment boundaries
        _, t, off = max(gaps[net], key=lambda x: x[0])
        piece = max(getattr(off, 'geoms', [off]), key=lambda g: g.length)
        p = piece.interpolate(0.5, normalized=True).coords[0]      # the middle of the gap
        u = uses.get(net)
        stated = u is not None and u.stated and u.kind in CRITICAL_KINDS
        out.append(('error' if stated else 'warning', f'{_short(net)} ('
                    + (u.kind if u is not None and u.kind in CRITICAL_KINDS else 'crystal')
                    + ('' if stated else ', by its name') + f') runs {total:.1f} mm over no '
                    f'plane on the layer next to it, e.g. on {t.layer} near {_uv(ctx, p)}: '
                    'route it over unbroken plane, or move what cuts the plane there', net))
    if len(cu.layers) == 2:
        plane_layers = [cu.layers[-1]]
    else:                                 # the inner layers mostly ground
        plane_layers = [L for L in cu.layers[1:-1] if outline is not None
                        and cu.fill_of(gnds, L) is not None
                        and cu.fill_of(gnds, L).area >= 0.5 * outline.area]
    r = opts.plane_neck / 2
    for L in plane_layers:
        g = cu.fill_of(gnds, L)
        for part in _parts(g):
            if part.area < 2 * PLANE_PART:
                continue
            pieces = [q for q in _parts(part.buffer(-r, 8).buffer(r, 8)) if q.area >= PLANE_PART]
            if len(pieces) > 1:
                a, b = sorted(pieces, key=lambda q: -q.area)[:2]
                p1, p2 = nearest_points(a, b)
                mid = ((p1.x + p2.x) / 2, (p1.y + p2.y) / 2)
                out.append(('warning', f'the ground plane on {L} narrows below '
                            f'{opts.plane_neck:g} mm near {_uv(ctx, mid)}, where two parts of '
                            f'it ({a.area:.0f} and {b.area:.0f} mm2) hang together: spread out '
                            'the jumpers or via rows that cut it, or stitch the parts', L))
    return out


def return_vias(ctx):
    """R5: a ground via within `return_via` of every via of a fast net (pairs, clocks,
    high-speed classes), copper to copper: the return current changes layer there too.  An
    error for a class whose `kind` says so, a warning for a net told fast by its name."""
    import shapely

    from ..pcb.spec import FAST_KINDS
    cu, uses, opts = _routed(ctx), ctx.net_uses, _routing(ctx)
    fast = {n for n, u in uses.items() if u.kind in FAST_KINDS}
    vias = [v for v in cu.vias if v.net in fast]
    if not vias:
        raise Skip('no vias on fast nets (pairs, clocks, high-speed classes)')
    gnds = ctx.ground_nets
    ground = [v.copper for v in cu.vias if v.net in gnds]
    ground += [p.shape for p in cu.pads if p.net in gnds and p.through]
    tree = shapely.STRtree(ground) if ground else None
    far = {}
    for v in vias:
        d = math.inf
        if tree is not None:
            for j in tree.query(v.copper.buffer(opts.return_via + 1e-6)):
                d = min(d, v.copper.distance(ground[j]))
        if d > opts.return_via + 1e-6:
            far.setdefault(v.net, []).append(v)
    out = []
    for net in sorted(far, key=natural):
        vs = far[net]
        out.append(('error' if uses[net].stated else 'warning', f'{_short(net)}'
                    + ('' if uses[net].stated else f' ({uses[net].kind}, by its name)') + ': '
                    + f'{len(vs)} via' + ('s' if len(vs) > 1 else '')
                    + f' with no ground via within {opts.return_via:g} mm, e.g. at '
                    f'{_uv(ctx, vs[0].at)}: a ground via beside each, so that the return '
                    'current changes layer with the signal (Router.return_vias)', net))
    return out


def _nearest(points, targets):
    """Distance from each point (N, 2) to the nearest of targets (M, 2); inf without any."""
    import numpy as np
    import shapely
    out = np.full(len(points), np.inf)
    if len(points) and len(targets):
        tree = shapely.STRtree(shapely.points(np.asarray(targets)))
        idx, d = tree.query_nearest(shapely.points(np.asarray(points)), return_distance=True,
                                    all_matches=False)
        out[idx[0]] = d
    return out


def stitching(ctx):
    """R6: ground pours on two or more layers tied together by vias every `stitch` mm
    across the board and every `stitch_edge` mm along its edge; no pour fragment joined
    to the rest through one via or none."""
    import numpy as np
    import shapely
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    cu, opts = ctx.copper, _routing(ctx)
    gnds = ctx.ground_nets
    if not cu.filled:
        raise Skip('no zone fills (fill them: B in KiCad)')
    fills = {L: cu.fill_of(gnds, L) for L in cu.layers}
    layers = [L for L in cu.layers if fills[L] is not None]
    if not layers:
        raise Skip('no ground pour')
    links = [(v.at, v.copper, v.layers) for v in cu.vias if v.net in gnds]
    links += [(p.at, p.shape, p.layers) for p in cu.pads if p.net in gnds and p.through]
    out = []
    if len(cu.layers) > 1:
        tree = shapely.STRtree([g for _, g, _ in links]) if links else None
        frags = {0: [], 1: []}
        for f in cu.fills:
            if f.net not in gnds:
                continue
            hits = [] if tree is None else tree.query(f.geom, predicate='intersects')
            n = sum(1 for j in hits if f.layer in links[j][2])
            if n < 2:
                frags[n].append(f)
        for n, fs in frags.items():
            if fs:
                p = fs[0].geom.representative_point().coords[0]
                out.append(('warning', f'{len(fs)} ground pour fragment' + ('s' if len(fs) > 1
                                                                            else '')
                            + f' joined to the rest through {"no via" if n == 0 else "one via"},'
                            f' e.g. on {fs[0].layer} at {_uv(ctx, p)}: stitch them with vias, '
                            'or take them out', ''))
    if len(layers) < 2:
        return out
    overlap = unary_union([fills[a].intersection(fills[b]) for i, a in enumerate(layers)
                           for b in layers[i + 1:]])
    shapely.prepare(overlap)
    pts = np.array([at for at, _, _ in links]) if links else np.zeros((0, 2))
    core = overlap.buffer(-1.0)
    if not core.is_empty:
        x0, y0, x1, y1 = core.bounds
        xs, ys = np.meshgrid(np.arange(x0, x1, 1.0), np.arange(y0, y1, 1.0))
        shapely.prepare(core)
        inside = shapely.contains_xy(core, xs, ys)
        sample = np.column_stack([xs[inside], ys[inside]])
        if len(sample):
            d = _nearest(sample, pts)
            k = int(np.argmax(d))
            if d[k] > opts.stitch / math.sqrt(2) + 0.5:
                out.append(('warning', f'the ground pours on {", ".join(layers)} meet with no '
                            f'stitching via within {min(d[k], 99):.1f} mm of '
                            f'{_uv(ctx, sample[k])}: vias every {opts.stitch:g} mm across the '
                            'board (Router.stitch)', ''))
    outline = ctx.outline
    if outline is not None:
        rims = [Polygon(r) for r in ([outline.exterior] if outline.geom_type == 'Polygon'
                                     else [g.exterior for g in outline.geoms])]
        edge = unary_union([r.exterior for r in rims])
        near = shapely.distance(shapely.points(pts), edge) <= STITCH_REACH if len(pts) else []
        rows = pts[near] if len(pts) else pts
        worst, where = 0.0, None
        for rim in rims:
            for line in _parts(rim.buffer(-1.0)):
                path = line.exterior
                at = shapely.get_coordinates(shapely.line_interpolate_point(
                    path, np.arange(0, path.length, 0.5)))
                bad = shapely.contains_xy(overlap, at[:, 0], at[:, 1]) & (
                    _nearest(at, rows) > opts.stitch_edge / 2 + 0.5)
                run, start = 0.0, None
                for k, b in enumerate(list(bad) + [False]):
                    if b:
                        run += 0.5
                        start = start if start is not None else tuple(at[k])
                    else:
                        if run > worst:
                            worst, where = run, start
                        run, start = 0.0, None
        if worst > 0:
            out.append(('warning', f'ground stitching vias along the board edge more than '
                        f'{opts.stitch_edge:g} mm apart: a {worst:.0f} mm stretch from '
                        f'{_uv(ctx, where)}: a row every {opts.stitch_edge:g} mm, 1 mm in '
                        'from the edge (Router.stitch)', ''))
    return out


def copper_cleanup(ctx):
    """R6: no junction of tracks sharper than ACID (an acid trap); a track enters an SMD pad
    from an end or the middle of a side, not across a corner; a small two-terminal chip
    gets alike track widths on both pads; thermal spokes SPOKE wide at least; the copper
    of mirrored layers balanced within BALANCE."""
    import shapely
    from shapely.geometry import Point
    from shapely.ops import unary_union
    cu = _routed(ctx)
    out = []
    traps = []
    for net, layer, p, dirs in _corners(cu):
        if len(dirs) < 3:
            continue
        angs = sorted(math.atan2(d[1], d[0]) for d in dirs)
        gaps = [math.degrees(b - a) for a, b in zip(angs, angs[1:])]
        gaps.append(math.degrees(angs[0] + 2 * math.pi - angs[-1]))
        # sharper than 45 degrees; tracks that lie on each other (0 degrees) are no trap
        if any(OVERLAP < g < ACID - 1.0 for g in gaps):
            traps.append((net, layer, p))
    if traps:
        net, layer, p = traps[0]
        out.append(('warning', f'{len(traps)} track junction' + ('s' if len(traps) > 1 else '')
                    + f' sharper than {ACID:g} degrees, e.g. {_short(net)} on {layer} at '
                    f'{_uv(ctx, p)}: join at 45 degrees or square (a T), where no etchant is '
                    'trapped', ''))
    smd = [q for q in cu.pads if q.smd and q.form in ('rect', 'roundrect') and q.net]
    tree = shapely.STRtree([q.shape for q in smd]) if smd else None
    across, widths = [], {}
    for t in cu.tracks:
        for e, end in ((0, t.a), (1, t.b)):
            if tree is None:
                break
            for j in tree.query(Point(end), predicate='intersects'):
                q = smd[j]
                if q.net != t.net or t.layer not in q.layers:
                    continue
                widths.setdefault((q.ref, q.num), []).append(t.width)
                across += [(t, q, p) for p in _near_corners(t.line, q)]
    if across:
        t, q, p = across[0]
        out.append(('warning', f'{len(across)} track' + ('s' if len(across) > 1 else '')
                    + f' enter an SMD pad across its corner, e.g. {_short(t.net)} into {q.ref} '
                    f'pad {q.num} at {_uv(ctx, p)}: leave a pad from its end or the middle of '
                    'a side', q.ref))
    for ref, part in sorted(ctx.board_parts.items(), key=lambda kv: natural(kv[0])):
        if not SMALL_CHIP.match(part.name):
            continue
        ps = [q for q in cu.pads_of(ref) if q.smd]
        if len(ps) != 2:
            continue
        w = [max(widths.get((q.ref, q.num), [0.0])) for q in ps]
        if min(w) > 0 and max(w) / min(w) > TOMBSTONE + 1e-6:
            out.append(('warning', f'{ref}: {w[0]:g} mm of track on pad {ps[0].num}, {w[1]:g} '
                        f'mm on pad {ps[1].num}: alike widths on both pads of a small chip, so '
                        'that it does not tombstone in reflow', ref))
    thin = [z for z in cu.copper_zones() if z.connect == 'thermal' and z.spoke is not None
            and z.spoke < SPOKE - 1e-6]
    for z in thin:
        out.append(('warning', f'the {_short(z.net)} zone on {", ".join(z.layers)}: thermal '
                    f'spokes {z.spoke:g} mm, at least {SPOKE:g} mm', _short(z.net)))
    outline = ctx.outline
    if cu.filled and outline is not None and len(cu.layers) > 1:
        cover = {}
        for L in cu.layers:
            gs = [g for _, g in cu.items_on(L)]
            cover[L] = (unary_union(gs).intersection(outline).area / outline.area) if gs else 0.0
        n = len(cu.layers)
        for i in range(n // 2):
            a, b = cu.layers[i], cu.layers[n - 1 - i]
            if abs(cover[a] - cover[b]) > BALANCE:
                bare = a if cover[a] < cover[b] else b
                out.append(('warning', f'copper covers {cover[a]:.0%} of {a} and {cover[b]:.0%} '
                            f'of {b}: pour ground over the free space of {bare}, so that the '
                            'board does not warp in reflow', bare))
    return out


# ------------------------------------------------------------------ differential pairs
def arc_length(a, m, b):
    """Length of the arc from a through m to b."""
    (ax, ay), (bx, by), (cx, cy) = a, m, b
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return math.dist(a, b)
    s1, s2, s3 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    u = ((s1 * (by - cy) + s2 * (cy - ay) + s3 * (ay - by)) / d,
         (s1 * (cx - bx) + s2 * (ax - cx) + s3 * (bx - ax)) / d)

    def ang(q):
        return math.atan2(q[1] - u[1], q[0] - u[0])
    turn = (ang(b) - ang(a)) % (2 * math.pi)
    if (ang(m) - ang(a)) % (2 * math.pi) > turn:
        turn = 2 * math.pi - turn
    return math.dist(a, u) * turn


def board_copper(tree):
    """(net names, {net: {'length': mm, 'layers': set, 'vias': n}}) of a board's parsed
    tree: every net on a pad, track or via, and each net's routed copper.  Nets by name
    (KiCad 10), or by code through the board's net table (older files)."""
    codes = {x[1]: x[2] for x in tree[1:]
             if isinstance(x, list) and x and x[0] == 'net' and len(x) >= 3}

    def net_of(node):
        n = find(node, 'net')
        if n is None or len(n) < 2:
            return None
        v = n[2] if len(n) >= 3 else n[1]
        return codes.get(v) if isinstance(v, int) else v
    names = set(codes.values()) - {''}
    for fp in find_all(tree, 'footprint'):
        for pad in find_all(fp, 'pad'):
            name = net_of(pad)
            if name:
                names.add(name)
    copper = {}
    for x in tree[1:]:
        if not (isinstance(x, list) and x and x[0] in ('segment', 'arc', 'via')):
            continue
        name = net_of(x)
        if not name:
            continue
        names.add(name)
        c = copper.setdefault(name, {'length': 0.0, 'layers': set(), 'vias': 0})
        if x[0] == 'via':
            c['vias'] += 1
            continue
        pt = {k: tuple(find(x, k)[1:3]) for k in ('start', 'mid', 'end') if find(x, k)}
        c['length'] += (arc_length(pt['start'], pt['mid'], pt['end']) if x[0] == 'arc'
                        else math.dist(pt['start'], pt['end']))
        c['layers'].add(find(x, 'layer')[1])
    return names, copper


def pair_findings(names, copper, pro=None, max_skew=None):
    """R2 for the pairs among net names (KiCad's naming, pcb.pair.diff_pairs): both nets
    in one net class, not Default (`pro`: the .kicad_pro JSON); and once both are routed
    (`copper`, board_copper), the same via count and layers, and a skew within
    max_skew(net) (mm or None).  Skip when there are no pairs."""
    from ..pcb.pair import diff_pairs as pairs_of
    from ..pcb.setup import net_class
    pairs = pairs_of(names)
    if not pairs:
        raise Skip('no differential pairs (nets named ...P / ...N or ...+ / ...-)')
    out = []
    for p, n in pairs:
        where = f'{p} / {n}'
        if pro is not None:
            cp, cn = ((net_class(pro, x) or {}).get('name', 'Default') for x in (p, n))
            if cp != cn:
                out.append(('error', f'{p} is in net class {cp}, {n} in {cn}: both lines of '
                            'a pair take one class (its diff pair width and gap)', where))
            elif cp == 'Default':
                out.append(('warning', 'the pair is in the Default net class: give it its '
                            'own, with a differential pair width and gap from the impedance '
                            '(Board Setup > Net Classes)', where))
        a, b = copper.get(p), copper.get(n)
        if not a or not b or not a['length'] or not b['length']:
            continue                      # not routed yet: DRC reports it unconnected
        if a['vias'] != b['vias']:
            out.append(('warning', f'{p} has {a["vias"]} vias, {n} {b["vias"]}: change '
                        'layers together, through a via pair', where))
        if a['layers'] != b['layers']:
            out.append(('warning', f'{p} runs on {", ".join(sorted(a["layers"]))}, {n} on '
                        f'{", ".join(sorted(b["layers"]))}: route the lines side by side',
                        where))
        skew = abs(a['length'] - b['length'])
        lim = max_skew(p) if max_skew else None
        lengths = f'{p} {a["length"]:.2f} mm, {n} {b["length"]:.2f} mm'
        if lim is not None and skew > lim + 1e-6:
            out.append(('warning', f'skew {skew:.3f} mm is above max_skew_mm {lim:g} mm '
                        f'({lengths}): add length to the shorter line near the mismatch',
                        where))
        else:
            out.append(('info', f'skew {skew:.3f} mm ({lengths})'
                        + ('' if lim is not None else '; [intent.nets] sets no max_skew_mm'),
                        where))
    return out


def diff_pairs(ctx):
    """R2: differential pairs on the board, as pair_findings, with each pair's max_skew_mm
    from [intent.nets]."""
    pcb = ctx.board
    names, copper = board_copper(parse(open(pcb, encoding='utf-8').read()))

    def max_skew(net):
        need = ctx.placement.nets.get(net)
        return need.max_skew if need else None
    return pair_findings(names, copper, _project_json(pcb), max_skew)


def drc_gate(ctx):
    """R7: DRC clean, schematic parity, nothing unrouted.  The placement types are L2's
    and the silkscreen's L8's: left out here only when the placement checks run in the
    same check, so that `--stage routing` still reports a courtyard overlap, copper on the
    board edge or silk on a pad.  Unrouted connections are an error of unfinished work:
    they block the routing gate, not the end of a turn while routing (harness.hooks)."""
    l2 = ctx.stages is None or 'placement' in ctx.stages
    out = summarize(v for v in drc_items(ctx.drc) if not v.get('excluded')
                    and not (l2 and (DRC_PLACEMENT.search(v.get('type', ''))
                                     or DRC_SILK.search(v.get('type', '')))))
    out += drc_coverage(ctx.drc)
    n = len(ctx.drc.get('unconnected_items', []))
    if n:
        out.append(('error', f'{n} unrouted connections: the board is routed when DRC shows '
                    'none (critical nets R2, power R3, the rest R4)', '', True))
    return out


def board_setup(ctx):
    """R0: the stack-up, the net classes and the house's limits, in the board and its
    project file (gate_setup)."""
    return gate_setup(ctx.board, ctx.cfg.fab.profile())


def gate_setup(pcb, house=None):
    """R0: the board has a stack-up (copper weights decided), the project net classes
    beyond Default, no net class below the board constraints, its neck-downs in the
    custom rules as `kh pcb necks` writes them, and (with `house`, a houses.House) no
    board constraint below what the house makes."""
    from ..pcb.setup import house_floor, netclass_conflicts, project_settings
    out = []
    setup = find(parse(open(pcb, encoding='utf-8').read()), 'setup')
    if setup is None or find(setup, 'stackup') is None:
        out.append(('warning', 'no stack-up in the board: decide the copper weights and '
                    'set them (Board Setup > Physical Stackup)', os.path.basename(pcb)))
    pro = os.path.splitext(pcb)[0] + '.kicad_pro'
    if os.path.exists(pro):
        with open(pro, encoding='utf-8') as f:
            d = json.load(f)
        ns = d.get('net_settings', {})
        names = {c.get('name') for c in ns.get('classes', [])} - {'Default'}
        if not names or not ns.get('netclass_patterns'):
            out.append(('warning', 'no net classes besides Default (or none assigned): set '
                        'power, switch-node and high-current classes (Board Setup > Net '
                        'Classes)', os.path.basename(pro)))
        classes, rules = project_settings(d)
        out += [('error', f'{m}: every track or via of it fails DRC', os.path.basename(pro))
                for m in netclass_conflicts(classes, rules)]
        out += stale_necks(pcb, d, rules)
        if house is not None and house.limits:
            try:
                floor, made = house_floor(house, pcb)
            except ValueError as e:
                return out + [('error', str(e), os.path.basename(pcb))]
            low = [f'{k} {"unset" if rules.get(k) is None else f"{rules[k]:g}"} (< {m:g})'
                   for k, m in sorted(floor.items())
                   if rules.get(k) is None or rules[k] < m - 1e-9]
            if low:
                out.append(('error', f'board constraints below what the house makes '
                            f'({made}), so DRC passes copper it cannot make: '
                            f'{", ".join(low)}; raise them in Board Setup > Constraints',
                            os.path.basename(pro)))
    return out


def _rule_lines(block):
    return [x for x in block.splitlines() if x.strip() and not x.lstrip().startswith('#')]


def stale_necks(pcb, pro, rules):
    """R0: the neck-downs in the board's .kicad_dru are the ones its pads need under the
    project's net classes (`pro`: its JSON) and constraints: a part or class changed
    since `kh pcb necks` leaves a class too wide for a pad, or a neck nothing needs."""
    from ..pcb.setup import dru_file, dru_split, neck_block, necks
    dru = dru_file(pcb)
    try:
        found, _ = necks(pcb, pro, rules)
        have = ''
        if os.path.exists(dru):
            with open(dru, encoding='utf-8') as f:
                have = dru_split(f.read())[1]
    except ValueError as e:
        return [('warning', str(e), os.path.basename(dru))]
    if _rule_lines(neck_block(found)) == _rule_lines(have):    # the note may differ
        return []
    if not found:
        return [('warning', 'neck-downs that no pad needs any more (a part or net class '
                 f'changed): run `kh pcb necks {os.path.basename(pcb)}` to take them out',
                 os.path.basename(dru))]
    what = '; '.join(n.title()[len('neck '):] for n in found[:3]) + (
        f' and {len(found) - 3} more' if len(found) > 3 else '')
    return [('warning', f'neck-downs {"out of date" if have else "missing"}: pads narrower '
             'than their net class track, or closer to their part\'s other pads than its '
             f'clearance ({what}), where KiCad starts a track too wide to leave the pad: run '
             f'`kh pcb necks {os.path.basename(pcb)}`', os.path.basename(dru))]
