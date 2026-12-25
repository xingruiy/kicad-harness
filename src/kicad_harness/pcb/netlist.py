"""The schematic's netlist as the board builder needs it: per-part fields and sheet links,
and the net of every pad."""
import os
import tempfile

from ..sexpr import find, find_all, parse
from ..tools import kicad_cli


class PinNets(dict):
    """{(ref, pad number): net name}, and in `pins` {(ref, pad number): (pin function,
    pin type)}: what Update PCB from Schematic gives a pad besides its net.  `repeated`: the
    references that more than one part has, of which only the last is in the netlist's comps."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.pins, self.repeated = {}, []


def netlist(sch):
    """(comps, pinnet): comps {ref: dict(value, footprint, datasheet, description, path, paths,
    sheet, props, fields)}: props the symbol's properties (Sheetname, Sheetfile, dnp, ...) and
    the fields that hold something, fields all of them; path what a footprint names the symbol
    by, paths that of each of its units; sheet the sheet's path by names.  pinnet {(ref, pad
    number): net name} (a PinNets: its `pins` hold each pin's function and type)."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, 'board.net')
        kicad_cli('sch', 'export', 'netlist', '-o', out, sch)
        n = parse(open(out, encoding='utf-8').read())
    comps, pinnet = {}, PinNets()
    for c in find_all(find(n, 'components'), 'comp'):
        props = {find(p, 'name')[1]: (find(p, 'value') or [None, ''])[1]
                 for p in find_all(c, 'property')}
        fields = {find(f, 'name')[1]: f[2] if len(f) > 2 else ''
                  for f in find_all(find(c, 'fields') or [], 'field')}
        props.update({k: v for k, v in fields.items() if v and k != 'Footprint'})
        sp, ref = find(c, 'sheetpath'), find(c, 'ref')[1]
        paths = tuple(find(sp, 'tstamps')[1] + x for x in find(c, 'tstamps')[1:])
        if ref in comps and ref not in pinnet.repeated:
            pinnet.repeated.append(ref)
        comps[ref] = dict(
            value=find(c, 'value')[1], footprint=(find(c, 'footprint') or [None, ''])[1],
            datasheet=(find(c, 'datasheet') or [None, ''])[1],
            description=(find(c, 'description') or [None, ''])[1],
            path=paths[0], paths=paths, sheet=(find(sp, 'names') or [None, ''])[1],
            props=props, fields=fields)
    for ne in find_all(find(n, 'nets'), 'net'):
        name = find(ne, 'name')[1]
        for nd in find_all(ne, 'node'):
            key = (find(nd, 'ref')[1], str(find(nd, 'pin')[1]))
            pinnet[key] = name
            fn, kind = find(nd, 'pinfunction'), find(nd, 'pintype')
            pinnet.pins[key] = (str(fn[1]) if fn else '', str(kind[1]) if kind else '')
    return comps, pinnet
