"""Write the integration-test project tests/fixtures/demo/ from KiCad's stock libraries:
a 3-pin input header, an AMS1117-3.3 LDO with its capacitors and a resistor divider, all
stock symbols and footprints, nets joined by labels at the pin ends.  Built with
kicad_harness.sheet, so it doubles as an example of it.

usage: python3 tests/fixtures/make_fixture.py   (needs KiCad's stock symbol library)
The output is committed; rerun only to change the fixture.
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'src'))

from kicad_harness.project import kicad_pro, lib_table  # noqa: E402
from kicad_harness.sheet import Schematic  # noqa: E402

NAME = 'demo'
ROOT = os.path.join(HERE, NAME)
KD = ROOT                                    # the KiCad project sits in the root
# ref: (lib_id, value, footprint, at, fields)
PARTS = {
    'J1': ('Connector_Generic:Conn_01x03', 'Input', 'Connector_PinHeader_2.54mm:'
           'PinHeader_1x03_P2.54mm_Vertical', (40.64, 76.2), {}),
    'U1': ('Regulator_Linear:AMS1117-3.3', 'AMS1117-3.3', 'Package_TO_SOT_SMD:'
           'SOT-223-3_TabPin2', (88.9, 63.5),
           {'Datasheet': 'http://www.advanced-monolithic.com/pdf/ds1117.pdf'}),
    'C1': ('Device:C', '10u', 'Capacitor_SMD:C_0805_2012Metric', (66.04, 76.2),
           {'Rating': '25 V X5R', 'Package': '0805'}),
    'C2': ('Device:C', '22u', 'Capacitor_SMD:C_0805_2012Metric', (111.76, 76.2),
           {'Rating': '10 V X5R', 'Package': '0805'}),
    'R1': ('Device:R', '10k', 'Resistor_SMD:R_0603_1608Metric', (127.0, 76.2),
           {'Rating': '1/10 W 1%', 'Package': '0603'}),
    'R2': ('Device:R', '10k', 'Resistor_SMD:R_0603_1608Metric', (127.0, 96.52),
           {'Rating': '1/10 W 1%', 'Package': '0603'}),
    '#FLG01': ('power:PWR_FLAG', 'PWR_FLAG', '', (55.88, 55.88), {}),
    '#FLG02': ('power:PWR_FLAG', 'PWR_FLAG', '', (55.88, 106.68), {}),
}
# (ref, pin) -> net label
NETS = {
    ('J1', '1'): 'VIN', ('U1', '3'): 'VIN', ('C1', '1'): 'VIN', ('#FLG01', '1'): 'VIN',
    ('J1', '3'): 'GND', ('U1', '1'): 'GND', ('C1', '2'): 'GND', ('C2', '2'): 'GND',
    ('R2', '2'): 'GND', ('#FLG02', '1'): 'GND',
    ('U1', '2'): '+3V3', ('C2', '1'): '+3V3', ('R1', '1'): '+3V3',
    ('R1', '2'): 'DIV', ('R2', '1'): 'DIV', ('J1', '2'): 'DIV',
}


def main():
    # kicad-harness.toml is written by hand; only the KiCad files are written again
    for f in (f'{NAME}.kicad_pro', f'{NAME}.kicad_sch', 'fp-lib-table'):
        if os.path.exists(os.path.join(KD, f)):
            os.remove(os.path.join(KD, f))
    shutil.rmtree(os.path.join(KD, 'library'), ignore_errors=True)
    os.makedirs(os.path.join(KD, 'library', f'{NAME}.pretty'))
    s = Schematic.new(os.path.join(KD, f'{NAME}.kicad_sch'), title=NAME)
    for ref, (lib_id, value, fp, at, fields) in PARTS.items():
        if lib_id.startswith('power:'):
            part = s.root.power(lib_id, at)
        else:
            part = s.root.place(lib_id, at, ref=ref, value=value, footprint=fp,
                                datasheet=fields.get('Datasheet', ''),
                                fields={k: v for k, v in fields.items() if k != 'Datasheet'},
                                show=('Reference', 'Value', 'Rating'))   # rule S3
        for num, pos in part.pins.items():
            if (ref, num) in NETS:
                s.root.label(NETS[ref, num], pos)
    s.save()
    with open(os.path.join(KD, f'{NAME}.kicad_pro'), 'w') as f:
        f.write(json.dumps(kicad_pro(NAME, s.root.uuid), indent=2) + '\n')
    with open(os.path.join(KD, 'fp-lib-table'), 'w') as f:
        f.write(lib_table('fp', NAME, f'${{KIPRJMOD}}/library/{NAME}.pretty', 'demo'))
    open(os.path.join(KD, 'library', f'{NAME}.pretty', '.keep'), 'w').close()
    print(ROOT)


if __name__ == '__main__':
    main()
