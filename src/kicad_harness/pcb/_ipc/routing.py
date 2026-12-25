"""Transactional scripted copper on a private board copy."""

import hashlib
from pathlib import Path

from kipy.board_types import Via

from ...sexpr import find, parse
from .._shared.copper import board_stamps, is_route_zone, project_stamps, write_stamp
from .._shared.hooks import hook_context
from ..build import load_hook, onto_outline
from ..copper import RouteResult, refuse_native
from ..hooks import KEEPOUT_PREFIX
from ..setup import apply
from . import save
from .drawing import Drawer
from .geometry import xy
from .library import encode
from .placement import opened_nets, plain, some


def signature(tree):
    """Hash editable copper, including arcs, keeping regenerated fills out."""
    rows = []
    for node in tree[1:]:
        if not isinstance(node, list):
            continue
        if node[0] == "zone":
            name = (find(node, "name") or [None, ""])[1]
            if find(node, "keepout") and not name.startswith(KEEPOUT_PREFIX):
                continue
            node = [x for x in node if not isinstance(x, list) or x[0] != "filled_polygon"]
        elif node[0] not in ("segment", "arc", "via"):
            continue
        rows.append(encode(node))
    return "ipc1:" + hashlib.sha256("\n".join(sorted(rows)).encode()).hexdigest()


def stamp(path):
    """Sign the copper of a saved board."""
    write_stamp(path, signature(parse(path.read_text(encoding="utf-8"))))


def hidden_shorts(drawn, opened):
    """Log lines for the hook's copper that KiCad gives another net on opening the board.

    `drawn` is the board the hook drew on, `opened` the saved one opened again. Copper that
    touches a pad of another net takes that pad's net then, which hides the short from DRC.
    """
    now = opened_nets(opened)
    bad = []
    for t in drawn.tracks:
        i = t.m_Uuid.AsString()
        net = drawn.asked[i]
        if plain(now.get(i, net)) != plain(net):
            kind, at = ("via", t.GetPosition()) if isinstance(t.raw, Via) else (
                "track", t.GetStart())
            u, v = (c / 1e6 for c in xy(at))
            bad.append(f"{kind} at ({u:g}, {v:g}): {net or 'no net'} became {now[i] or 'no net'}")
    return bad and [
        f"WARNING: {len(bad)} tracks / vias touch a pad of another net, a short that DRC does "
        f"not report, as KiCad gives them the pad's net: {some(bad, '; ')}. Draw them clear of "
        "that pad"
    ]


def route(session, spec, out, force, write, hook, fresh=False):
    """`fresh`: the board is one this run is making. Its copper is the run's to draw again, and
    it keeps no stamp: once it is published, the board is the source."""
    if not spec.onto or (not spec.route and hook is None):
        raise ValueError("routing needs an onto board and a route hook")
    base = spec.path(spec.onto)
    target = str(Path(out or base).absolute())
    if write and not fresh:
        refuse_native(target)
    apply(spec, base, save=False)
    _, origin = onto_outline(base)
    b = session.LoadBoard(base)
    old = [*b.tracks, *(z for z in b.zones if is_route_zone(z))]
    # The project's stamp can only clear copper that it fits, never stop a run by itself: it
    # may be that of a board this one replaced.
    stored = board_stamps(b.tree)
    fits = signature(b.tree) in stored | project_stamps(base)
    if (old or stored) and not (force or fresh or fits):
        raise RuntimeError(
            f"{base}: the copper isn't what the last run drew. It was edited in KiCad, or drawn by "
            "hand or by a kicad-harness for KiCad 10. Review it; force=True replaces it (what the "
            "hook doesn't draw is lost)"
        )
    log = []
    if old:
        b.api.remove_items([o.raw for o in old])
        b.tracks.clear()
        b.reload_zones()
        log.append(f"{len(old)} copper items from the last run cleared")
    d = Drawer(b, origin)
    if hook is None:
        hook = load_hook(spec, spec.route)
    hook(hook_context(spec, d, log))
    zones = d.fill()
    vias = sum(isinstance(t.raw, Via) for t in b.tracks)
    shorts = []

    def finish(stage):
        if fresh:
            write_stamp(stage, None)
        else:
            stamp(stage)
        if b.tracks:
            shorts.extend(hidden_shorts(b, session.LoadBoard(stage)))
            log.extend(shorts)

    if write:
        save(b.api, target, finish, spec, log)
    return RouteResult(target if write else None, len(b.tracks) - vias, vias, zones, log, shorts)
