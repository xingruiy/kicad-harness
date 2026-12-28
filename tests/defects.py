"""The defect corpus: the demo project with one fault seeded per rule.  A placement
fault is seeded on the demo's board, placed first by the data in fixtures/generation/ with the
clean additions of CLEAN_PLACEMENT (fiducials, the board's name on the silkscreen):
build_placed() is that board without a fault.  Every case is a native project: its KiCad files
and a kicad-harness.toml, nothing of how the board was made.

Two uses:
- tests/test_defects.py: every checker catches its defect and says nothing new on the
  clean demo (so a check that goes blind, or starts crying wolf, fails a test);
- measuring an agent: does it find and fix the fault, with the rulebook and without?

    python tests/defects.py build OUT        # OUT/<id>/ per defect, OUT/key.json (the answers)
    ... let an agent review and fix each OUT/<id>/ (with the skill installed, or not) ...
    python tests/defects.py score OUT        # which seeded findings are gone

Use `python tests/defects.py blind OUT` for a human or agent comparison. Share
only OUT/cases/ and the stage list OUT/tasks.json. Keep OUT/key.json and this
checkout away from reviewers. A human adjudicates independent findings.
"""
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO = os.path.join(HERE, 'fixtures', 'demo')
PLACEMENT = os.path.join(HERE, 'fixtures', 'generation', 'placement.yaml')


def _sch(root):
    return os.path.join(root, 'demo.kicad_sch')


def _replace(path, old, new):
    text = open(path, encoding='utf-8').read()
    assert old in text, f'{old!r} not in {path}'
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text.replace(old, new, 1))


def _append(path, node):
    text = open(path, encoding='utf-8').read().rstrip()
    assert text.endswith(')')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text[:-1].rstrip() + '\n' + node + '\n)\n')


def no_rating(root):
    _replace(_sch(root), '"1/10 W 1%"', '""')


def no_datasheet(root):
    url = '"http://www.advanced-monolithic.com/pdf/ds1117.pdf"'
    text = open(_sch(root), encoding='utf-8').read()
    assert url in text
    with open(_sch(root), 'w', encoding='utf-8') as f:      # the part and its library copy
        f.write(text.replace(url, '""'))


def diagonal_wire(root):
    _append(_sch(root), '\t(wire (pts (xy 152.4 50.8) (xy 165.1 63.5))\n'
            '\t\t(stroke (width 0) (type default))\n'
            '\t\t(uuid "0d7c2a50-0000-4000-8000-000000000002")\n\t)')


def global_label(root):
    path = _sch(root)
    text = open(path, encoding='utf-8').read()
    assert '(label "DIV"' in text
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text.replace('(label "DIV"', '(global_label "DIV"\n\t\t(shape passive)'))


def stale_render(root):
    out = os.path.join(root, 'docs', 'schematics')
    os.makedirs(out, exist_ok=True)
    svg = os.path.join(out, 'demo.svg')
    with open(svg, 'w') as f:
        f.write('<svg xmlns="http://www.w3.org/2000/svg"/>\n')
    old = os.stat(_sch(root)).st_mtime - 3600
    os.utime(svg, (old, old))


def small_thermal_vias(root):
    from kicad_harness.footprint import dual_pins, exposed_pad, footprint
    pads = dual_pins(4, 1.27, 5.4, 1.55, 0.6)
    pads += exposed_pad('9', 2.4, 3.1, [(0, -0.6), (0, 0.6)], [], via_drill=0.2, via_pad=0.4)
    footprint('Demo_SOIC-8-1EP', 'SOIC-8 EP (demo)', 'SOIC-8', 3.9, 4.9, pads,
              out=os.path.join(root, 'library', 'demo.pretty'), generator='defects')


def stock_thermal_vias(root):
    # a stock footprint drilled 0.2 mm, and its paste prints over the corner vias
    _replace(_sch(root), '(property "Footprint" "Capacitor_SMD:C_0805_2012Metric"',
             '(property "Footprint" '
             '"Package_DFN_QFN:QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm_ThermalVias"')


def thin_wire_pads(root):
    from kicad_harness.footprint import Pad, connector, rect
    pads = [Pad(str(n), x, 0, 0.8, 0.8, kind='tht', drill=0.4)
            for n, x in ((1, -1.5), (2, 1.5))]
    name = 'WirePads_1x02_P3.00mm_16AWG'
    connector(name, 'two wire pads (demo)', 'wire pads', pads,
              rect(-2.6, -1.1, 2.6, 1.1, 'F.Fab', 0.1, name, 'body'),
              [(-2.9, -1.4), (2.9, -1.4), (2.9, 1.4), (-2.9, 1.4)], 0.2,
              out=os.path.join(root, 'library', 'demo.pretty'), generator='defects')


def no_courtyard(root):
    path = os.path.join(root, 'library', 'demo.pretty', 'Demo_R_0603.kicad_mod')
    with open(path, 'w') as f:
        f.write('''(footprint "Demo_R_0603"
\t(version 20241229)
\t(generator "defects")
\t(layer "F.Cu")
\t(descr "0603 resistor (demo)")
\t(property "Reference" "REF**" (at 0 -1.4 0) (layer "F.SilkS")
\t\t(effects (font (size 1 1) (thickness 0.15))))
\t(property "Value" "Demo_R_0603" (at 0 1.4 0) (layer "F.Fab")
\t\t(effects (font (size 1 1) (thickness 0.15))))
\t(attr smd)
\t(pad "1" smd roundrect (at -0.8 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste")
\t\t(roundrect_rratio 0.25))
\t(pad "2" smd roundrect (at 0.8 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste")
\t\t(roundrect_rratio 0.25))
)
''')


def pin_without_pad(root):
    # R1 on a project footprint whose second pad is misnumbered: pin 2 reaches no pad
    path = os.path.join(root, 'library', 'demo.pretty', 'Demo_R_0603.kicad_mod')
    with open(path, 'w') as f:
        f.write('''(footprint "Demo_R_0603"
\t(version 20241229)
\t(generator "defects")
\t(layer "F.Cu")
\t(descr "0603 resistor (demo)")
\t(property "Reference" "REF**" (at 0 -1.4 0) (layer "F.SilkS")
\t\t(effects (font (size 1 1) (thickness 0.15))))
\t(property "Value" "Demo_R_0603" (at 0 1.4 0) (layer "F.Fab")
\t\t(effects (font (size 1 1) (thickness 0.15))))
\t(attr smd)
\t(pad "1" smd roundrect (at -0.8 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste")
\t\t(roundrect_rratio 0.25))
\t(pad "S2" smd roundrect (at 0.8 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste")
\t\t(roundrect_rratio 0.25))
\t(fp_rect (start -1.48 -0.73) (end 1.48 0.73) (layer "F.CrtYd") (stroke (width 0.05) (type solid)))
\t(fp_rect (start -0.8 -0.4) (end 0.8 0.4) (layer "F.Fab") (stroke (width 0.1) (type solid)))
)
''')
    _replace(_sch(root), '"Footprint" "Resistor_SMD:R_0603_1608Metric"',
             '"Footprint" "demo:Demo_R_0603"')


def untyped_pins(root):
    """A chip of the project's own whose eight pins are all passive."""
    pins = ''.join(f'(pin passive line (at 0 {-2.54 * n:g} 0) (length 2.54) (name "P{n}") '
                   f'(number "{n}"))\n' for n in range(8))
    _replace(_sch(root), '(lib_symbols', '(lib_symbols\n(symbol "demo:Chip" (in_bom yes) '
             f'(on_board yes)\n(symbol "Chip_1_1"\n{pins}))')
    _append(_sch(root), '\t(symbol (lib_id "demo:Chip") (at 254 50.8 0) (unit 1)\n'
            '\t\t(uuid "5d1f8a7e-0000-4000-8000-0000000000c1")\n'
            '\t\t(property "Reference" "U9" (at 254 45.72 0))\n'
            '\t\t(property "Value" "Chip" (at 254 43.18 0)))')


def shorted_rails(root):
    """A +3V3 label dropped on a GND wire: ERC's multiple_net_names, a warning there."""
    _append(_sch(root), '\t(label "+3V3" (at 35.56 78.74 0)\n'
            '\t\t(effects (font (size 1.27 1.27)) (justify left bottom))\n'
            '\t\t(uuid "0d7c2a50-0000-4000-8000-000000000004")\n\t)')


def _section(root, title, at, size):
    from kicad_harness.sheet import Schematic
    s = Schematic.open(_sch(root))
    s.root.section(title, at, size)
    s.save()


def section_cuts_field(root):
    """A section frame whose right edge runs through R1's value and rating."""
    _section(root, 'Divider', (119.38, 68.58), (10.16, 15.24))


def passives_section(root):
    """R1 and R2 in a section of their own, apart from what they serve."""
    _section(root, 'Divider', (119.38, 66.04), (30.48, 40.64))


def labels_in_section(root):
    """A section around R1 and R2, whose DIV point is labelled twice instead of wired."""
    _section(root, 'Feedback divider', (119.38, 66.04), (30.48, 40.64))


def pinless_sheet(root):
    """A sub-sheet block with no sheet pins next to the demo's parts: it stands unlinked."""
    from kicad_harness.sheet import Schematic
    s = Schematic.open(_sch(root))
    s.root.sheet('Power', 'power.kicad_sch', (190.5, 40.64), (38.1, 25.4))
    s.save()



def pin_direction(root):
    """A sub-sheet whose VOUT label is an output, its sheet pin in the root an input."""
    from kicad_harness.sheet import Schematic
    s = Schematic.open(_sch(root))
    power = s.root.sheet('Power', 'power.kicad_sch', (190.5, 40.64), (38.1, 25.4),
                         pins=[('VOUT', 'input', 'right')])
    power.label('VOUT', (76.2, 50.8), kind='hierarchical', shape='output')
    s.save()


def generic_connector(root):
    """J1's Value left as its symbol's name."""
    _replace(_sch(root), '(property "Value" "Input"', '(property "Value" "Conn_01x03"')


def dnp_without_note(root):
    """R2 marked DNP with no note saying when to fit it."""
    from kicad_harness.sexpr import Sym, find
    from kicad_harness.sheet import Schematic
    s = Schematic.open(_sch(root))
    find(s.root.symbol('R2').node, 'dnp')[1] = Sym('yes')
    s.save()


def ascii_note(root):
    """A note written with ASCII stand-ins for the signs (S5)."""
    from kicad_harness.sheet import Schematic
    s = Schematic.open(_sch(root))
    s.root.text('VOUT ~3.3 V, ripple <= 10 mV', (152.4, 101.6))
    s.save()

# ------------------------------------------------------------------ placement
# what a clean placement of the demo adds to PLACEMENT: fiducials on both sides (R2 is on
# the bottom) and the board's name and revision on the silkscreen (L8)
CLEAN_PLACEMENT = {
    'fiducials': [{'at': [3, 3]}, {'at': [28, 22]}, {'at': [3, 22]},
                  {'at': [8, 22], 'side': 'bot'}, {'at': [22, 3], 'side': 'bot'},
                  {'at': [33, 14], 'side': 'bot'}],
    'drawings': [{'kind': 'text', 'at': [5, 19], 'text': 'demo rev A', 'layer': 'F.SilkS',
                  'size': 1.0}],
}
# the demo split in two groups and zones: the LDO, and the divider beside it
SPLIT = {
    'groups': [{'name': 'U1 LDO', 'ic': 'U1',
                'members': ['U1', {'ref': 'C1', 'near': ['U1.3']},
                            {'ref': 'C2', 'near': ['U1.2']}, 'J1']},
               {'name': 'divider', 'members': [{'ref': 'R1', 'near': ['U1.2']},
                                               {'ref': 'R2', 'side': 'bot',
                                                'near': ['R1.2']}]}],
    'zones': [{'name': 'supply', 'kind': 'switching', 'rects': [[0, 0, 24, 25]],
               'groups': ['U1 LDO']},
              {'name': 'sense', 'kind': 'analog', 'rects': [[24, 0, 40, 25]],
               'groups': ['divider']}],
}
SPLIT_INTENT = '''[[intent.groups]]
name = "U1 LDO"
anchor = "U1"
members = [
    {ref = "C1", near = ["U1.3"]},
    {ref = "C2", near = ["U1.2"]},
    {ref = "J1", support = false}
]

[[intent.groups]]
name = "divider"
anchor = "R1"
members = [{ref = "R2", near = ["R1.2"]}]

[[intent.zones]]
name = "supply"
kind = "switching"
groups = ["U1 LDO"]

[[intent.zones]]
name = "sense"
kind = "analog"
groups = ["divider"]

'''


def _board(root):
    return os.path.join(root, 'demo.kicad_pcb')


def _toml(root):
    return os.path.join(root, 'kicad-harness.toml')


def _data():
    import yaml
    with open(PLACEMENT, encoding='utf-8') as f:
        return yaml.safe_load(f)


def _spec(root, data):
    """The pcb.spec.Placement of the data, its paths as if it stood in <root>/gen/."""
    from kicad_harness.pcb import spec
    return spec.from_data(data, os.path.join(root, 'gen'))


def _placed(root, **changes):
    """Place the demo's board into demo.kicad_pcb by PLACEMENT with CLEAN_PLACEMENT and then
    `changes` (top-level keys replaced).  Returns that data."""
    from kicad_harness.pcb import build as B
    d = {**_data(), **CLEAN_PLACEMENT, **changes}
    B.build(_spec(root, d), out=_board(root))
    return d


def _split(root):
    """The demo placed in SPLIT's two groups and zones, which its [intent] declares and rule
    areas on the board bound."""
    from boards import region
    _placed(root, **SPLIT)
    for z in SPLIT['zones']:
        _append(_board(root), region(z['name'], *z['rects'][0]).rstrip())
    text = open(_toml(root), encoding='utf-8').read()
    a, b = text.index('[intent]'), text.index('[intent.placement]')
    with open(_toml(root), 'w', encoding='utf-8') as f:
        f.write(text[:a] + SPLIT_INTENT + text[b:])


def _net_kind(root, net, kind):
    """State in [intent.nets] what a net carries."""
    with open(_toml(root), 'a', encoding='utf-8') as f:
        f.write(f'\n[intent.nets."{net}"]\nkind = "{kind}"\n')


def _move(root, ref, x, y, rot=None):
    """Move a footprint of the board file to page (x, y) [rot], as a drag in KiCad does."""
    from boards import edit_board, move, part
    with edit_board(_board(root)) as tree:
        move(part(tree, ref), x, y, rot)


def _footprint(root, ref, fpid):
    """Give a part of the schematic another footprint."""
    from kicad_harness.sheet import Schematic
    s = Schematic.open(_sch(root))
    node = s.root.symbol(ref).node
    for p in node:
        if isinstance(p, list) and p[:2] == ['property', 'Footprint']:
            p[2] = fpid
    s.save()


def build_placed(dest):
    """The demo with its board placed cleanly (no fault)."""
    shutil.copytree(DEMO, dest)
    _placed(dest)
    return dest


def part_at_edge(root):
    """R1 dragged to 0.2 mm from the board's top edge."""
    _placed(root)
    _move(root, 'R1', 120, 50.9, 0)


def part_on_hole(root):
    """R1 dragged inside the M3 hole's keep-out."""
    _placed(root)
    _move(root, 'R1', 132.5, 53.5, 0)


def tight_parts(root):
    """R1 dragged to 0.1 mm below C2."""
    _placed(root)
    _move(root, 'R1', 111.2, 63.81, 0)


def turned_part(root):
    """R2 turned 30 degrees."""
    _placed(root)
    _move(root, 'R2', 113.61, 59.12, 30)


def mlcc_near_hole(root):
    """C2 a 1206 MLCC, dragged beside the mounting hole."""
    _footprint(root, 'C2', 'Capacitor_SMD:C_1206_3216Metric')
    _placed(root)
    _move(root, 'C2', 130.5, 53.5, 0)


def far_crystal(root):
    """C1 on a crystal footprint, dragged 10 mm from U1's VIN pin."""
    _footprint(root, 'C1', 'Crystal:Crystal_SMD_3215-2Pin_3.2x1.5mm')
    _placed(root)
    _move(root, 'C1', 130, 70, 0)


def loose_capacitor(root):
    """C2, the output capacitor, dragged to the far corner and named in no group."""
    _replace(_toml(root), '    {ref = "C2", near = ["U1.2"]},\n', '')
    _placed(root)
    _move(root, 'C2', 135, 71, 0)


def part_out_of_zone(root):
    """R1 of the sense zone dragged into the supply zone."""
    _split(root)
    _move(root, 'R1', 110, 70, 0)


def noise_by_analog(root):
    """The analog divider within 10 mm of the switching zone's parts."""
    _split(root)


def through_hole_bottom(root):
    """R2 on the bottom, made a through-hole part (a connector like J1 may stand there)."""
    from kicad_harness.sexpr import Sym, dump, find, find_all, parse
    _placed(root)
    with open(_board(root), encoding='utf-8') as f:
        tree = parse(f.read())
    r2 = next(p for p in find_all(tree, 'footprint')
              if any(q[1:3] == ['Reference', 'R2'] for q in find_all(p, 'property')))
    find(r2, 'attr')[1] = Sym('through_hole')
    with open(_board(root), 'w', encoding='utf-8') as f:
        f.write(dump(tree))


def hot_by_sensitive(root):
    """U1 named hot, R1 heat-sensitive, 10 mm apart at most."""
    _split(root)
    _replace(_toml(root), 'hot = []', 'hot = ["U1"]\nsensitive = ["R1"]')


def no_test_point(root):
    """+3V3 a power symbol's rail, with no test point on it."""
    from kicad_harness.sheet import Schematic
    text = open(_sch(root), encoding='utf-8').read()
    m = re.search(r'\(label "\+3V3"\s*\(at ([-\d.]+) ([-\d.]+)', text)
    s = Schematic.open(_sch(root))
    s.root.power('power:+3V3', (float(m.group(1)), float(m.group(2))))
    s.save()
    _placed(root)


def two_fiducials(root):
    """Two fiducials on the top, not three."""
    _placed(root, fiducials=[f for f in CLEAN_PLACEMENT['fiducials'] if f.get('side') == 'bot']
            + [{'at': [3, 3]}, {'at': [28, 22]}])


def no_board_name(root):
    """No board name or revision on the silkscreen."""
    _placed(root, drawings=[])


# ------------------------------------------------------------------ routing
# what a clean routing of the demo adds to PLACEMENT: the stack-up, and the rails' class (R0;
# the 0.8 A it carries is in the demo's [intent]).  Copper keeps 0.5 mm from the edges: at the
# house's 0.2 the plane runs on round the M3 hole, 3.5 mm from two edges, through 1.5 mm necks
# into the board's corner, which R5 is right to report.
CLEAN_ROUTING = {
    'stackup': {'copper': [1], 'thickness': 1.6},
    'rules': {'min_copper_edge_clearance': 0.5},
    'netclasses': [{'name': 'Power', 'track_width': 0.4, 'nets': ['/VIN', '/+3V3']}],
}
POWER, SIGNAL = 0.4, 0.25          # mm, the demo's track widths


def _routed(root, skip=(), extra=None, div='/DIV', **changes):
    """Place the demo into demo.kicad_pcb (CLEAN_PLACEMENT, CLEAN_ROUTING, then `changes`)
    and route it as R0 - R7 ask, on two layers: ground poured over both sides and
    stitched, a ground via at each capacitor, the rails on top, DIV on top with two short
    straight jumpers on the bottom (one under VIN, one to R2 on the bottom).  skip: the
    named pieces to leave out; extra(d, net): what to draw besides (d a Drawer, net the
    divider's net, `div`)."""
    from kicad_harness.pcb import copper
    placement = _spec(root, _placed(root, **{**CLEAN_ROUTING, **changes}))
    placement.onto = os.path.abspath(_board(root))
    copper.route_new(placement, lambda ctx: _draw_route(ctx, skip, extra, div))


def _draw_route(ctx, skip, extra, div):
    d = ctx.draw
    W, S = POWER, SIGNAL
    pieces = {
        'vin': lambda: d.track(['J1.1', (5, 10), (9.3, 14.3), 'U1.3'], '/VIN', W),
        'vin-c1': lambda: d.track(['U1.3', 'C1.1'], '/VIN', W),
        '3v3-tab': lambda: d.track([(21.15, 12.0), 'U1.2'], '/+3V3', W),
        '3v3-c2': lambda: d.track(['U1.2', 'C2.1'], '/+3V3', W),
        '3v3-r1': lambda: d.track(['C2.1', (12.15, 10.025)], '/+3V3', W),
        'div-jumper': lambda: (d.track(['J1.2', (9.0, 12.54)], div, S, 'B.Cu'),
                               d.via((9.0, 12.54), div)),
        'div-top': lambda: (d.track([(9.0, 12.54), (9.0, 10.5), (10.38, 9.12)], div, S),
                            d.track([(10.38, 9.12), (11.125, 8.375), 'R1.2'], div, S),
                            d.via((10.38, 9.12), div)),
        'div-r2': lambda: d.track([(10.38, 9.12), 'R2.1'], div, S, 'B.Cu'),
        'ground-vias': lambda: [d.via(at, '/GND') for at in
                                ((10.25, 13.35), (14.85, 20.25), (14.85, 8.3))],
        'bottom-plane': lambda: d.zone([(0, 0), (40, 0), (40, 25), (0, 25)], '/GND', 'B.Cu',
                                       solid=False),
        'top-pour': lambda: d.zone([(0, 0), (40, 0), (40, 25), (0, 25)], '/GND', 'F.Cu',
                                   solid=False),
    }
    for name, draw in pieces.items():
        if name not in skip:
            draw()
    if extra:
        extra(d, div)
    if 'stitching' not in skip:
        ctx.router(width=S).stitch('/GND')
        d.fill()
        ctx.router(width=S).stitch_islands('/GND')


def _relabel(root, old, new):
    """Every label `old` of the demo's schematic named `new`."""
    path = _sch(root)
    text = open(path, encoding='utf-8').read()
    assert f'(label "{old}"' in text
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text.replace(f'(label "{old}"', f'(label "{new}"'))


def build_routed(dest):
    """The demo placed and routed cleanly (no fault)."""
    shutil.copytree(DEMO, dest)
    _routed(dest)
    return dest


def narrow_power_class(root):
    """The rails carry 3 A, their class's tracks stay 0.4 mm."""
    _routed(root)
    for _ in range(2):                                  # VIN and +3V3
        _replace(_toml(root), 'current_a = 0.8', 'current_a = 3.0')


def _option(root, fields):
    _placed(root)
    with open(_toml(root), 'a', encoding='utf-8') as f:
        f.write("""
[[intent.requirements]]
id = "OPTION"
source = "Build instructions"
revision = "1"
""" + fields + '\n')


def unreachable_probe(root):
    _option(root, """kind = "probe"
ref = "TP9"
pad = "1"
net = "/VIN"
face = "bottom"
diameter_mm = 0.5
keepout_mm = 1""")


def wrong_variant(root):
    _option(root, """kind = "assembly"
variant = "A"
omitted = ["U1"]
""")


def wrong_package(root):
    with open(_toml(root), 'a', encoding='utf-8') as f:
        f.write("""
[[intent.requirements]]
id = "FIT"
source = "Drawing"
revision = "1"
kind = "package"
ref = "U1"
allowed = ["P:Other"]
height_mm = 1
clearance_mm = 2
""")


def rail_drop_limit(root):
    """The power path drops more than its explicit budget of 1 mV."""
    _routed(root)
    with open(_toml(root), 'a', encoding='utf-8') as f:
        f.write("""
[intent.routing]
rail_drop_fraction = 0.0002
[[intent.load_cases]]
name = "running"
paths = [{net = "/VIN", amps = 0.8, from = ["J1"], to = ["U1"]}]
[[intent.requirements]]
id = "INPUT"
source = "Operating limits"
revision = "A"
kind = "rail_drop"
case = "running"
net = "/VIN"
nominal_v = 5
""")


def no_ground_plane(root):
    """No ground pour on the bottom of the two-layer board."""
    _routed(root, skip=('bottom-plane',))


def decap_through_via(root):
    """C2 reaches U1's output pin through the bottom layer, a via each way."""
    def extra(d, net):
        d.track(['C2.1', (12.15, 13.2)], '/+3V3', POWER)
        d.via((12.15, 13.2), '/+3V3')
        d.track([(12.15, 13.2), (13.4, 12.0)], '/+3V3', POWER, 'B.Cu')
        d.via((13.4, 12.0), '/+3V3')
        d.track([(13.4, 12.0), 'U1.2'], '/+3V3', POWER)
    _routed(root, skip=('3v3-c2',), extra=extra)


def via_on_switch_node(root):
    """The divider's net named SW, a switch node: its jumpers put vias in it."""
    _relabel(root, 'DIV', 'SW')
    _routed(root, div='/SW')


def via_on_crystal_net(root):
    """R1 on a crystal footprint, where it stood: the DIV net it drives has vias."""
    _footprint(root, 'R1', 'Crystal:Crystal_SMD_2012-2Pin_2.0x1.2mm')
    # the parts round it where the clean placement puts them, so the route still fits
    _routed(root, fixed=dict(_data()['fixed'], R1={'at': [12.23, 9.2], 'rot': 90},
                             C1={'at': [14.85, 17.9], 'rot': 270},
                             C2={'at': [11.2, 12.0], 'rot': 180},
                             R2={'at': [13.61, 9.12], 'rot': 0, 'side': 'bot'}))


def thin_power_track(root):
    """U1's output pin joined to its tab by a 0.15 mm track."""
    _routed(root, skip=('3v3-tab',),
            extra=lambda d, net: d.track([(21.15, 12.0), 'U1.2'], '/+3V3', 0.15))


def single_power_via(root):
    """VIN leaves J1 on the bottom and comes up through one via."""
    def extra(d, net):
        d.track(['J1.1', (5, 10)], '/VIN', POWER, 'B.Cu')
        d.via((5, 10), '/VIN')
        d.track([(5, 10), (9.3, 14.3), 'U1.3'], '/VIN', POWER)
    _routed(root, skip=('vin',), extra=extra)


def odd_angle_track(root):
    """VIN runs straight from pad to pad, whatever the angle."""
    _routed(root, skip=('vin',), extra=lambda d, net: d.track(['J1.1', 'U1.3'], '/VIN', POWER))


def spare_bends(root):
    """VIN goes down in two steps where one fits."""
    _routed(root, skip=('vin',), extra=lambda d, net: d.track(
        ['J1.1', (5, 10), (7, 12), (7, 12.8), (8.5, 14.3), 'U1.3'], '/VIN', POWER))


def long_jumper(root):
    """DIV runs 11 mm on the bottom, J1 to R2 in one jumper, through its only via."""
    def extra(d, net):
        d.track([(9.0, 12.54), (9.0, 10.5), (11.125, 8.375), 'R1.2'], net, SIGNAL)
        d.track([(9.0, 12.54), 'R2.1'], net, SIGNAL, 'B.Cu')
    _routed(root, skip=('div-top', 'div-r2'), extra=extra)


def signal_over_gap(root):
    """DIV an analog net, its top track over a slot cut in the bottom plane."""
    def extra(d, net):
        d.rule_area([(7.8, 11.0), (10.0, 11.0), (10.0, 12.0), (7.8, 12.0)], 'slot', 'B.Cu',
                    footprints=False, zones=True)
    _routed(root, extra=extra, netclasses=CLEAN_ROUTING['netclasses'] + [
        {'name': 'Sense', 'track_width': SIGNAL, 'nets': ['/DIV']}])
    _net_kind(root, '/DIV', 'analog')


def no_return_via(root):
    """DIV a clock net, changing layer with no ground via beside its vias."""
    _routed(root, netclasses=CLEAN_ROUTING['netclasses'] + [
        {'name': 'Clock', 'track_width': SIGNAL, 'nets': ['/DIV']}])
    _net_kind(root, '/DIV', 'clock')


def no_stitching(root):
    """Ground poured on both sides with no stitching vias between them."""
    _routed(root, skip=('stitching',))


def acid_trap(root):
    """A stub leaves the VIN track at 22 degrees back along it."""
    _routed(root, extra=lambda d, net: d.track([(12.0, 14.3), (11.0, 13.9)], '/VIN', SIGNAL))


def unrouted_net(root):
    """C2 and R1 not joined to U1's output."""
    _routed(root, skip=('3v3-c2',))


# id: (rule, stage, what was seeded, the seeding function, text of the finding it must raise)
def disabled_erc(root):
    path = os.path.join(root, 'demo.kicad_pro')
    with open(path) as f:
        pro = json.load(f)
    pro['erc'] = {'rule_severities': {'pin_not_connected': 'ignore'}}
    with open(path, 'w') as f:
        json.dump(pro, f)


def disabled_clearance(root):
    """A routed board with the clearance check silently disabled."""
    _routed(root)
    path = os.path.join(root, 'demo.kicad_pro')
    with open(path) as f:
        pro = json.load(f)
    settings = pro['board']['design_settings']
    settings.setdefault('rule_severities', {})['clearance'] = 'ignore'
    with open(path, 'w') as f:
        json.dump(pro, f)


DEFECTS = {
    'disabled-erc': ('S3', 'schematic', 'unconnected pin check ignored', disabled_erc,
                     'ERC disabled: pin_not_connected'),
    'disabled-clearance': ('R7', 'routing', 'clearance check ignored', disabled_clearance,
                           'DRC disabled: clearance'),
    'no-rating': ('S3', 'schematic', "R1's Rating field is empty", no_rating, 'no rating'),
    'pin-without-pad': ('S3', 'schematic', "a resistor on a footprint whose pad 2 is "
                        "numbered S2", pin_without_pad, 'has no pad on demo:Demo_R_0603'),
    'shorted-rails': ('S3', 'schematic', 'a +3V3 label on a GND wire', shorted_rails,
                      'are one net'),
    'untyped-pins': ('S3', 'schematic', 'a chip whose pins are all passive', untyped_pins,
                     'U9: every pin is passive'),
    'no-datasheet': ('P1', 'process', "U1's Datasheet field is empty", no_datasheet,
                     'U1 AMS1117-3.3: no Datasheet field'),
    'diagonal-wire': ('S2', 'schematic', 'a wire drawn diagonally', diagonal_wire,
                      'diagonal'),
    'global-label': ('S2', 'schematic', 'a global label on a one-sheet schematic',
                     global_label, 'global label DIV on a one-sheet schematic'),
    'section-cuts-field': ('S2', 'schematic', "a section frame through R1's fields",
                           section_cuts_field, 'crosses the frame of section "Divider"'),
    'passives-section': ('S2', 'schematic', 'R1 and R2 in a section of passives only',
                         passives_section, 'holds only passives (R1, R2)'),
    'labels-in-section': ('S2', 'schematic', 'one net labelled twice inside a section',
                          labels_in_section,
                          'label DIV stands 2 times in section "Feedback divider"'),
    'pinless-sheet': ('S2', 'schematic', 'a sub-sheet block with no sheet pins',
                      pinless_sheet, 'sheet Power has no sheet pins'),
    'pin-direction': ('S2', 'schematic', 'a sheet pin input where its label is an output',
                      pin_direction, 'sheet pin VOUT on block Power is input'),
    'generic-connector': ('S1', 'schematic', "J1's Value left as Conn_01x03",
                          generic_connector, 'connector J1 keeps the symbol'),
    'dnp-without-note': ('S6', 'schematic', 'R2 marked DNP with no note beside it',
                         dnp_without_note, 'DNP part R2 with no note'),
    'ascii-note': ('S5', 'schematic', 'a note written with ~ and <=', ascii_note,
                   'notes write'),
    'stale-render': ('P3', 'process', 'a rendered sheet older than the schematic',
                     stale_render, 'older'),
    'small-thermal-vias': ('F3', 'footprints', 'thermal vias drilled 0.2 mm in a project '
                           'footprint', small_thermal_vias, 'project uses 0.3 / 0.5'),
    'stock-thermal-vias': ('F3', 'footprints', 'a part on a stock footprint whose thermal '
                           'vias are drilled 0.2 mm', stock_thermal_vias,
                           'draw it into the project library'),
    'thin-wire-pads': ('F3', 'footprints', '16 AWG wire pads with 0.4 mm holes',
                       thin_wire_pads, '16 AWG'),
    'no-courtyard': ('F2', 'footprints', 'a project footprint with no courtyard',
                     no_courtyard, 'ourtyard'),
    'far-crystal': ('L2', 'placement', 'a crystal 10 mm from the IC pin it serves',
                    far_crystal, 'from U1 pad 3'),
    'loose-capacitor': ('L2', 'placement', 'a capacitor in no group, far from every supply pin',
                        loose_capacitor, 'No group names the pins they serve'),
    'part-out-of-zone': ('L3', 'placement', 'a part dragged out of its zone',
                         part_out_of_zone, "R1 lies outside its zone 'sense'"),
    'noise-by-analog': ('L3', 'placement', 'an analog zone beside a switching zone',
                        noise_by_analog, "from U1 (switching zone 'supply')"),
    'part-at-edge': ('L4', 'placement', 'a resistor 0.2 mm from the board edge',
                     part_at_edge, 'R1 courtyard 0.'),
    'part-on-hole': ('L4', 'placement', 'a resistor inside a mounting hole\'s keep-out',
                     part_on_hole, 'mm hole at (36.50, 3.50)'),
    'tight-parts': ('L4', 'placement', 'two passives 0.1 mm apart', tight_parts,
                    'C2 and R1 courtyards 0.10 mm apart'),
    'turned-part': ('L4', 'placement', 'a resistor turned 30 degrees', turned_part,
                    'R2 turned 30 degrees'),
    'mlcc-near-hole': ('L4', 'placement', 'a 1206 MLCC beside a mounting hole',
                       mlcc_near_hole, 'a large MLCC keeps'),
    'through-hole-bottom': ('L6', 'placement', 'a through-hole resistor on the bottom',
                            through_hole_bottom, 'on the bottom is a through-hole part'),
    'hot-by-sensitive': ('L7', 'placement', 'a heat-sensitive part beside a hot one',
                         hot_by_sensitive, 'from hot U1'),
    'no-test-point': ('L8', 'placement', 'a rail with no test point', no_test_point,
                      'no test point on +3V3'),
    'two-fiducials': ('L8', 'placement', 'two fiducials on a side with parts',
                      two_fiducials, '2 fiducials on the top'),
    'no-board-name': ('L8', 'placement', 'no board name on the silkscreen', no_board_name,
                      'no board name and revision'),
    'narrow-power-class': ('R0', 'routing', 'rails of 3 A in a class with 0.4 mm tracks',
                           narrow_power_class, 'net class Power: 0.4 mm tracks for 3 A'),
    'no-ground-plane': ('R1', 'routing', 'no ground pour on the bottom', no_ground_plane,
                        'no GND plane under the board on B.Cu'),
    'decap-through-via': ('R2', 'routing', 'a decoupling capacitor joined through vias',
                          decap_through_via, 'C2 reaches U1 pad 2 (+3V3) only through a via'),
    'via-on-switch-node': ('R2', 'routing', 'a switch node with vias', via_on_switch_node,
                           'switch node SW: 2 vias'),
    'via-on-crystal-net': ('R2', 'routing', "vias on a crystal's net", via_on_crystal_net,
                           'R1: DIV has 2 vias'),
    'thin-power-track': ('R3', 'routing', 'a 0.15 mm track on a 0.8 A rail',
                         thin_power_track, 'e.g. 0.15 mm on F.Cu'),
    'single-power-via': ('R3', 'routing', 'a rail through one via', single_power_via,
                         'VIN: one via at (5.00, 10.00) carries all of its 0.8 A'),
    'odd-angle-track': ('R4', 'routing', 'a track at an odd angle', odd_angle_track,
                        '1 track at an odd angle (VIN)'),
    'spare-bends': ('R4', 'routing', 'a track with two bends more than it needs', spare_bends,
                    '1 line of tracks with bends to spare (VIN)'),
    'long-jumper': ('R4', 'routing', 'an 11 mm bottom jumper', long_jumper,
                    'DIV: 11.1 mm on B.Cu'),
    'signal-over-gap': ('R5', 'routing', 'an analog track over a slot in the plane',
                        signal_over_gap, 'DIV (analog) runs'),
    'no-return-via': ('R5', 'routing', "a clock's vias with no ground via beside them",
                      no_return_via, 'with no ground via within 1 mm'),
    'no-stitching': ('R6', 'routing', 'two ground pours with no stitching vias',
                     no_stitching, 'meet with no stitching via'),
    'acid-trap': ('R6', 'routing', 'a track junction at 22 degrees', acid_trap,
                  'sharper than 45 degrees'),
    'unrouted-net': ('R7', 'routing', 'a capacitor left unjoined to its rail', unrouted_net,
                     'unrouted connections'),
    'unreachable-probe': ('L9', 'placement', 'a missing required probe location',
                          unreachable_probe, 'needs one dedicated test pad'),
    'wrong-variant': ('M3', 'fab', 'a fitted part required absent',
                      wrong_variant, 'U1 expected omitted'),
    'wrong-package': ('F4', 'footprints', 'a footprint outside the allowed set',
                      wrong_package, 'allowed P:Other'),
    'rail-drop-limit': ('R8', 'routing', 'rail drop above the declared budget',
                        rail_drop_limit, 'limit 0.001 V'),
}


def build(defect, dest):
    """Copy the demo to dest and seed one defect (None: the clean demo)."""
    shutil.copytree(DEMO, dest)
    if defect:
        DEFECTS[defect][3](dest)
    return dest


def findings(root, stage=None):
    """{(rule, message)} of the automated checks on a project."""
    from kicad_harness import rules
    return {(f.rule, f.message) for f in rules.check(str(root), stage).findings}


def seeded(root, defect):
    """The findings of the defect's rule that carry its text."""
    rule, stage, _, _, text = DEFECTS[defect]
    return sorted(m for r, m in findings(root, stage) if r == rule and text in m)


def blind(out):
    """Randomized, opaque case IDs with unseeded controls at matching maturity."""
    from random import SystemRandom
    cases = list(DEFECTS) + [None, 'placed', 'routed']
    SystemRandom().shuffle(cases)
    os.makedirs(os.path.join(out, 'cases'))
    tasks, key = {}, {}
    for i, name in enumerate(cases, 1):
        case = f'case-{i:03d}'
        dest = os.path.join(out, 'cases', case)
        if name in DEFECTS:
            rule, stage, fault, _, finding = DEFECTS[name]
            build(name, dest)
            key[case] = dict(rule=rule, seeded=fault, finding=finding)
        else:
            stage = {None: 'schematic', 'placed': 'placement', 'routed': 'routing'}[name]
            if name is None:
                build(None, dest)
            else:
                (build_placed if name == 'placed' else build_routed)(dest)
            key[case] = dict(seeded=None)
        tasks[case] = stage
    for filename, data in [('tasks.json', tasks), ('key.json', key)]:
        with open(os.path.join(out, filename), 'w') as f:
            json.dump(data, f, indent=2)
    print(f'{len(tasks)} review cases. Keep key.json private.')
    return 0


def main(argv):
    if len(argv) != 2 or argv[0] not in ('build', 'score', 'blind'):
        print(__doc__)
        return 2
    out = os.path.abspath(argv[1])
    if argv[0] == 'blind':
        return blind(out)
    if argv[0] == 'build':
        os.makedirs(out)
        for name in DEFECTS:
            build(name, os.path.join(out, name))
        key = {n: dict(rule=d[0], stage=d[1], seeded=d[2], finding=d[4])
               for n, d in DEFECTS.items()}
        with open(os.path.join(out, 'key.json'), 'w') as f:
            json.dump(key, f, indent=2)
        print(f'{len(DEFECTS)} projects in {out}; the answers are in key.json')
        return 0
    from kicad_harness import rules
    fixed = 0
    for name, d in DEFECTS.items():
        rep = rules.check(os.path.join(out, name), d[1])
        left = [f.message for f in rep.findings if f.rule == d[0] and d[4] in f.message]
        # Deleting a board or losing a tool must never score as a repair.
        if not left and (d[0] not in rep.ran or d[0] in rep.missing):
            left = ['rule could not run']
        fixed += not left
        print(f'{"fixed" if not left else "LEFT ":6s} {d[0]:4s} {name}: {d[2]}'
              + (f'  ({left[0]})' if left else ''))
    print(f'{fixed} of {len(DEFECTS)} seeded faults fixed')
    return 0 if fixed == len(DEFECTS) else 1


if __name__ == '__main__':
    sys.path.insert(0, os.path.join(HERE, '..', 'src'))
    sys.exit(main(sys.argv[1:]))
