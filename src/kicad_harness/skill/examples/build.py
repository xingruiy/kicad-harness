"""Example program for `kh build`: a whole project, drawn, placed, routed and checked in one run.

A 3.3 V regulator with its capacitors and a divider on a two-layer board. Every part, position
and net here belongs to this one design: replace them with yours.

usage: kh build ./my-board --script - < build.py     (keep the program out of the project)
"""
from kicad_harness.symbol import Pin, ic

# what follows [project] in kicad-harness.toml: settings, and what the KiCad files can't say
SETTINGS = """
[project.fab]
assembly = false                       # hand-soldered: no fiducials, no part numbers

[intent]
zones = []

[[intent.groups]]
name = "U1 LDO"
anchor = "U1"
members = [
    {ref = "C1", near = ["U1.3"]},
    {ref = "C2", near = ["U1.2"]},
    "R1", "R2", {ref = "J1", support = false}
]

[intent.thermal]
hot = []

[intent.nets."/VIN"]
kind = "power"
current_a = 0.8

[intent.nets."/+3V3"]
kind = "power"
current_a = 0.8
"""
STOCK = {'Capacitor_SMD:C_0805_2012Metric': 'Capacitor_SMD.3dshapes/C_0805_2012Metric.step',
         'Resistor_SMD:R_0603_1608Metric': 'Resistor_SMD.3dshapes/R_0603_1608Metric.step',
         'Package_TO_SOT_SMD:SOT-223-3_TabPin2': 'Package_TO_SOT_SMD.3dshapes/SOT-223.step',
         'Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical':
             'Connector_PinHeader_2.54mm.3dshapes/PinHeader_1x03_P2.54mm_Vertical.step'}
C, R = 'C_0805_2012Metric', 'R_0603_1608Metric'
PARTS = {   # ref: (symbol, value, footprint, at, fields, {pin: net})
    'J1': ('Connector_Generic:Conn_01x03', 'Input', 'PinHeader_1x03_P2.54mm_Vertical',
           (40.64, 76.2), {}, {'1': 'VIN', '2': 'DIV', '3': 'GND'}),
    'U1': ('ics:DEMO_LDO', 'LDO 3.3 V', 'SOT-223-3_TabPin2', (88.9, 63.5), {},
           {'3': 'VIN', '2': '+3V3', '1': 'GND'}),
    'C1': ('Device:C', '10u', C, (66.04, 76.2), {'Rating': '25 V X5R', 'Package': '0805'},
           {'1': 'VIN', '2': 'GND'}),
    'C2': ('Device:C', '22u', C, (111.76, 76.2), {'Rating': '10 V X5R', 'Package': '0805'},
           {'1': '+3V3', '2': 'GND'}),
    'R1': ('Device:R', '10k', R, (132.08, 76.2), {'Rating': '1/10 W 1%', 'Package': '0603'},
           {'1': '+3V3', '2': 'DIV'}),
    'R2': ('Device:R', '10k', R, (132.08, 104.14), {'Rating': '1/10 W 1%', 'Package': '0603'},
           {'1': 'DIV', '2': 'GND'})}
FLAGS = {'VIN': (55.88, 50.8), 'GND': (55.88, 111.76)}
WIDE, THIN = 0.4, 0.25


def build(ctx):
    ctx.settings(SETTINGS)
    parts = ctx.footprints('parts')                          # library/parts.pretty
    for fpid, model in STOCK.items():
        parts.copy_stock(fpid, model)
    ctx.symbols('ics', ic('DEMO_LDO', left=[Pin('3', 'VI', 'power_in')],
                          right=[Pin('2', 'VO', 'power_out')],
                          bottom=[None, Pin('1', 'GND', 'power_in')]))

    sheet = ctx.schematic('Build demo').root
    for ref, (symbol, value, footprint, at, fields, nets) in PARTS.items():
        sheet.place(symbol, at, ref=ref, value=value, footprint='parts:' + footprint,
                    fields=fields, show=('Reference', 'Value', 'Rating'))
        for pin, net in nets.items():
            sheet.pin_label(net, f'{ref}.{pin}')
    for net, at in FLAGS.items():
        sheet.power('power:PWR_FLAG', at)
        sheet.label(net, at)
    nets, comps = ctx.connect()                              # the schematic checks, the netlist
    assert set(comps) == set(PARTS)
    assert {(r, p) for r, p, _ in nets['/DIV']} == {('J1', '2'), ('R1', '2'), ('R2', '1')}

    ctx.place(                                               # `kh schema placement`
        layers=2, outline={'size': [40, 25], 'corner': 1.0},
        stackup={'copper': [1], 'thickness': 1.6}, rules={'min_copper_edge_clearance': 0.5},
        netclasses=[{'name': 'Power', 'track_width': WIDE, 'nets': ['/VIN', '/+3V3']}],
        fixed={'J1': {'at': [3, 10]}, 'U1': {'at': [18, 12]},
               'C1': {'at': [14.85, 17.9], 'rot': 270}, 'C2': {'at': [11.2, 12], 'rot': 180},
               'R1': {'at': [12.15, 9.2], 'rot': 90}, 'R2': {'at': [13.61, 9.12], 'side': 'bot'}},
        drawings=[{'kind': 'text', 'at': [5, 19], 'text': 'demo rev A', 'layer': 'F.SilkS',
                   'size': 1.0}])
    ctx.route(route)                                         # the placement checks, then this


def route(c):
    d, board = c.draw, [(0, 0), (40, 0), (40, 25), (0, 25)]
    d.track(['J1.1', (5, 10), (9.3, 14.3), 'U1.3', 'C1.1'], '/VIN', WIDE)
    d.track([(21.15, 12), 'U1.2', 'C2.1'], '/+3V3', WIDE)
    d.track(['C2.1', 'R1.1'], '/+3V3', WIDE)
    d.track(['J1.2', (9, 12.54)], '/DIV', THIN, 'B.Cu')
    d.via((9, 12.54), '/DIV')
    d.track([(9, 12.54), (9, 10.5), (10.38, 9.12), (11.125, 8.375), 'R1.2'], '/DIV', THIN)
    d.via((10.38, 9.12), '/DIV')
    d.track([(10.38, 9.12), 'R2.1'], '/DIV', THIN, 'B.Cu')
    for at in ((10.25, 13.35), (14.85, 20.25), (14.85, 8.3)):
        d.via(at, '/GND')
    for layer in ('B.Cu', 'F.Cu'):
        d.zone(board, '/GND', layer, solid=False)
    c.router(width=THIN).stitch('/GND')
    d.fill()
    c.router(width=THIN).stitch_islands('/GND')
