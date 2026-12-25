"""What a route run owns on a board and the stamp it leaves there, and a net's dead ends taken
off."""
import json
import math
import re
from pathlib import Path

from ...sexpr import find_all
from ..hooks import KEEPOUT_PREFIX
from .driver import kicad

HASH_PROPERTY = 'kicad_harness_route'


def board_stamps(tree):
    """The route stamps in a board file's own properties."""
    return {str(x[2]) for x in find_all(tree, 'property') if x[1] == HASH_PROPERTY}


def project_stamps(pcb):
    """The route stamps in the text variables of the project file beside a board."""
    pro = Path(pcb).with_suffix('.kicad_pro')
    if not pro.is_file():
        return set()
    names = json.loads(pro.read_text(encoding='utf-8')).get('text_variables') or {}
    return {str(v) for k, v in names.items() if k == HASH_PROPERTY}


def write_stamp(pcb, digest):
    """Put a route stamp on a saved board, or take it off (digest None).

    It goes in the board file and in the text variables of the project file beside it: KiCad
    replaces a board's properties by its project's text variables, so a stamp in the board
    alone is lost once KiCad has saved the two."""
    text = pcb.read_text(encoding='utf-8')
    text = re.sub(rf'(?m)^\t\(property "{HASH_PROPERTY}" "[^"]*"\)\n', '', text)
    if digest:
        pos = text.rindex(')')
        text = text[:pos] + f'\t(property "{HASH_PROPERTY}" "{digest}")\n' + text[pos:]
    pcb.write_text(text, encoding='utf-8')
    pro = pcb.with_suffix('.kicad_pro')
    if not pro.is_file():
        return
    data = json.loads(pro.read_text(encoding='utf-8'))
    old = data.get('text_variables') or {}
    new = {k: v for k, v in old.items() if k != HASH_PROPERTY}
    if digest:
        new[HASH_PROPERTY] = digest
    if new != old:
        data['text_variables'] = new
        pro.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def is_copper_zone(z):
    return not z.GetIsRuleArea()


def is_route_zone(z):
    """A copper zone, or a rule area the route hook drew."""
    return is_copper_zone(z) or z.GetZoneName().startswith(KEEPOUT_PREFIX)


def trim_dead_ends(board, net):
    """Take the dead ends of a net off the board: tracks, or the part of a track past its
    last junction, and vias that lead to no pad.  They are what is left when a net was cut
    and joined again somewhere else (Router.connect with to_copper).  A net with a copper
    zone is left alone: its tracks may end in the pour.  Returns the count removed."""
    P = kicad()
    if any(z.GetNetname() == net for z in board.Zones() if not z.GetIsRuleArea()):
        return 0
    pads = [p for fp in board.GetFootprints() for p in fp.Pads() if p.GetNetname() == net]

    def items():
        its = [t for t in board.GetTracks() if t.GetNetname() == net]
        return ([t for t in its if t.Type() != P.PCB_VIA_T],
                [t for t in its if t.Type() == P.PCB_VIA_T])

    def far(q, t):                   # q is not at an end of track t
        return all(math.hypot(q.x - e.x, q.y - e.y) > t.GetWidth() // 2
                   for e in (t.GetStart(), t.GetEnd()))

    # a track that another one (or a via) joins in its middle becomes two at that point
    tracks, vias = items()
    for t in list(tracks):
        if t.Type() != P.PCB_TRACE_T:
            continue                 # arcs are not split
        joins = [q for o in tracks if o is not t and o.GetLayer() == t.GetLayer()
                 for q in (o.GetStart(), o.GetEnd())] + [v.GetPosition() for v in vias]
        for q in joins:
            if t.HitTest(q) and far(q, t):
                rest = P.PCB_TRACK(board)
                rest.SetStart(P.VECTOR2I(q.x, q.y))
                rest.SetEnd(t.GetEnd())
                rest.SetWidth(t.GetWidth())
                rest.SetLayer(t.GetLayer())
                rest.SetNet(t.GetNet())
                board.Add(rest)
                t.SetEnd(P.VECTOR2I(q.x, q.y))
                tracks.append(rest)
    removed = 0
    while True:
        tracks, vias = items()
        dead = []
        for t in tracks:
            for e in (t.GetStart(), t.GetEnd()):
                if not (any(p.IsOnLayer(t.GetLayer()) and p.HitTest(e) for p in pads)
                        or any(v.HitTest(e) for v in vias)
                        or any(o is not t and o.GetLayer() == t.GetLayer() and o.HitTest(e)
                               for o in tracks)):
                    dead.append(t)
                    break
        for v in vias:
            q = v.GetPosition()
            joined = sum(1 for t in tracks if t.HitTest(q)) + sum(1 for p in pads if p.HitTest(q))
            if joined < 2:
                dead.append(v)
        if not dead:
            return removed
        for it in dead:
            board.Delete(it)
        removed += len(dead)
