import os
import shutil

import pytest

from kicad_harness import libraries, tools
from kicad_harness.harness import inputs

FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')


def pytest_addoption(parser):
    parser.addoption('--shard', metavar='K/N', type=shard,
                     help='run only part K (from 0) of the N parts that the chosen tests make')


def shard(text):
    k, n = map(int, text.split('/'))
    if not 0 <= k < n:
        raise ValueError(text)
    return k, n


@pytest.hookimpl(trylast=True)      # after -m and -k have chosen
def pytest_collection_modifyitems(config, items):
    """Dealt out by name, so that the N parts together are all the tests, each of them once."""
    if config.getoption('--shard') is None:
        return
    k, n = config.getoption('--shard')
    mine = set(sorted(i.nodeid for i in items)[k::n])
    config.hook.pytest_deselected(items=[i for i in items if i.nodeid not in mine])
    items[:] = [i for i in items if i.nodeid in mine]


@pytest.fixture(autouse=True)
def needs_kicad(request, monkeypatch):
    """A kicad-marked test fails without KiCad 11: asked for with `-m kicad`, a skip would
    pass for a success."""
    if request.node.get_closest_marker('kicad') is None:
        return
    try:
        tools.need('kicad-cli')
    except tools.ToolMissing as e:
        pytest.fail(str(e))
    if 'KICAD10_FOOTPRINT_DIR' not in os.environ:    # the demo's fp-lib-table names it
        monkeypatch.setenv('KICAD10_FOOTPRINT_DIR', libraries.stock_dir('footprints'))


@pytest.fixture(autouse=True)
def no_netlist(request, monkeypatch):
    """Only a kicad-marked test asks KiCad for a netlist to tell a schematic by."""
    if request.node.get_closest_marker('kicad') is None:
        monkeypatch.setattr(inputs, 'netlist', lambda p: None)


@pytest.fixture(autouse=True)
def cache(tmp_path_factory, monkeypatch):
    """Each test has a cache folder of its own, never the user's."""
    path = tmp_path_factory.mktemp('cache')
    monkeypatch.setenv('KICAD_HARNESS_CACHE', str(path))
    return path


@pytest.fixture(autouse=True)
def no_open_editors(monkeypatch):
    """No test asks the KiCads that the user has running: it names the sockets it means."""
    from kicad_harness import session
    monkeypatch.setattr(session, 'SOCKET_DIRS', ())
    monkeypatch.delenv('KICAD_API_SOCKET', raising=False)


@pytest.fixture
def session():
    """KiCad's API as the shared algorithms call it, bound while the test runs."""
    from kicad_harness.pcb._ipc import Session
    with Session(tools.kicad_command()) as s:
        yield s


@pytest.fixture(scope='session')
def routed_project(tmp_path_factory):
    """The native project that tests/test_build.py makes, routed and clean, with 3D models of its
    own: work on a copy.  It takes KiCad a while, so it is made once."""
    import json

    from test_build import PROGRAM, kh_build, own_models
    step = tmp_path_factory.mktemp('model') / 'part.step'
    step.write_text('ISO-10303-21;')
    root = tmp_path_factory.mktemp('routed') / 'demo'
    code, result = kh_build(root, own_models(PROGRAM, step))
    assert code == 0, json.dumps(result, indent=2)
    return root


@pytest.fixture
def demo(tmp_path):
    """A copy of the demo project with a one-page test PDF in datasheets/, and gen/ with the
    data that the tests place its board by (tests/generate.py): to its checks a leftover."""
    root = tmp_path / 'demo'
    shutil.copytree(os.path.join(FIXTURES, 'demo'), root)
    shutil.copytree(os.path.join(FIXTURES, 'generation'), root / 'gen')
    make_pdf(root / 'datasheets' / 'figure.pdf')
    return root


def make_pdf(path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=(8.27, 11.69))
    ax = fig.add_axes([0, 0, 1, 1])
    for x in (0.3, 0.7):
        for y in (0.35, 0.45, 0.55, 0.65):
            ax.add_patch(plt.Rectangle((x - 0.06, y - 0.02), 0.12, 0.04, color='black'))
    ax.text(0.5, 0.2, 'LAND PATTERN EXAMPLE', ha='center')
    ax.axis('off')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


def sym_file(*symbols):
    return ('(kicad_symbol_lib\n\t(version 20251024)\n\t(generator "t")\n' +
            ''.join(symbols) + ')\n')


def sym(name, *body):
    return f'\t(symbol "{name}"\n' + ''.join(f'\t\t{b}\n' for b in body) + '\t)\n'


R_SYM = sym('R', '(property "Reference" "R" (at 2.032 0 90))',
            '(property "Value" "R" (at 0 0 90))',
            '(property "Description" "Resistor" (at 0 0 0) (hide yes))',
            '(symbol "R_1_1" (pin passive line (at 0 3.81 270) (length 1.27) '
            '(name "~") (number "1")) (pin passive line (at 0 -3.81 90) (length 1.27) '
            '(name "~") (number "2")))')


@pytest.fixture
def stock(tmp_path, monkeypatch):
    """A stock symbol folder as KiCad ships it (.kicad_symdir libraries), set as
    KICAD11_SYMBOL_DIR: Device:R, Device:C, Connector_Generic:Conn_01x02,
    Regulator_Linear:REG-33, which extends REG, Device:C_Polarized (body drawn above its
    centre), power:GND and power:+3V3."""
    d = tmp_path / 'stock' / 'symbols'
    files = {
        'Device.kicad_symdir/R.kicad_sym': sym_file(R_SYM),
        'Device.kicad_symdir/C.kicad_sym': sym_file(sym(
            'C', '(property "Reference" "C" (at 0.635 2.54 0))',
            '(property "Value" "C" (at 0.635 -2.54 0))',
            '(symbol "C_0_1" (rectangle (start -2.032 0.762) (end 2.032 -0.762)))',
            '(symbol "C_1_1" (pin passive line (at 0 3.81 270) (length 2.794) '
            '(name "~") (number "1")) (pin passive line (at 0 -3.81 90) (length 2.794) '
            '(name "~") (number "2")))')),
        'Connector_Generic.kicad_symdir/Conn_01x02.kicad_sym': sym_file(sym(
            'Conn_01x02', '(property private "KLC_S3.3" "library-only note" (at 0 0 0) '
            '(hide yes))')),
        'Regulator_Linear.kicad_symdir/REG.kicad_sym': sym_file(sym(
            'REG', '(pin_names (offset 0.254))', '(property "Reference" "U" (at 0 5 0))',
            '(property "ki_fp_filters" "SOT?223*" (at 0 0 0))',
            '(symbol "REG_0_1" (rectangle (start -5 2) (end 5 -2)))',
            '(symbol "REG_1_1" (pin power_in line (at -7.62 0 0) (length 2.54) '
            '(name "VI") (number "3")))')),
        'Regulator_Linear.kicad_symdir/REG-33.kicad_sym': sym_file(sym(
            'REG-33', '(extends "REG")', '(property "Reference" "U" (at 0 5 0))',
            '(property "Value" "REG-33" (at 0 3 0))')),
        'power.kicad_symdir/GND.kicad_sym': sym_file(sym(
            'GND', '(power)', '(property "Reference" "#PWR" (at 0 -6.35 0) (hide yes))',
            '(property "Value" "GND" (at 0 -3.81 0))',
            '(symbol "GND_0_1" (polyline (pts (xy 0 0) (xy 0 -1.27) (xy 1.27 -1.27))))',
            '(symbol "GND_1_1" (pin power_in line (at 0 0 270) (length 0) (hide yes) '
            '(name "GND") (number "1")))')),
        'power.kicad_symdir/+3V3.kicad_sym': sym_file(sym(
            '+3V3', '(power)', '(property "Reference" "#PWR" (at 0 -3.81 0) (hide yes))',
            '(property "Value" "+3V3" (at 0 3.556 0))',
            '(symbol "+3V3_0_1" (polyline (pts (xy -0.762 1.27) (xy 0 2.54) (xy 0.762 1.27))))',
            '(symbol "+3V3_1_1" (pin power_in line (at 0 0 90) (length 0) (hide yes) '
            '(name "+3V3") (number "1")))')),
        'Device.kicad_symdir/C_Polarized.kicad_sym': sym_file(sym(   # body above centre
            'C_Polarized', '(property "Reference" "C" (at 0 0 0))',
            '(property "Value" "C_Polarized" (at 0 0 0))',
            '(symbol "C_Polarized_0_1" (rectangle (start -2.286 2.794) (end 2.286 -1.016)))',
            '(symbol "C_Polarized_1_1" (pin passive line (at 0 3.81 270) (length 1.27) '
            '(name "~") (number "1")) (pin passive line (at 0 -3.81 90) (length 1.27) '
            '(name "~") (number "2")))')),
    }
    for rel, text in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text)
    monkeypatch.setenv('KICAD11_SYMBOL_DIR', str(d))
    return d


# ------------------------------------------------------------------ a project to edit
MODEL = '${KIPRJMOD}/library/parts.3dshapes/part.step'
SHOWN = {'Rating': '1/10 W', 'Tolerance': '1%'}


def two_pins(name, ref, names=('~', '~'), y=3.81, numbers='12'):
    """A library symbol of a chip passive: its first pin above, its second below."""
    pin = '(pin passive line (at 0 {} {}) (length 1.27) (name "{}") (number "{}"))'
    return sym(name, f'(property "Reference" "{ref}" (at 2.54 1.27 0))',
               f'(property "Value" "{name}" (at 2.54 -1.27 0))',
               '(property "Footprint" "" (at 0 0 0) (hide yes))',
               '(property "Datasheet" "~" (at 0 0 0) (hide yes))',
               f'(symbol "{name}_0_1" (rectangle (start -1.016 2.54) (end 1.016 -2.54)))',
               f'(symbol "{name}_1_1" ' + pin.format(y, 270, names[0], numbers[0])
               + ' ' + pin.format(-y, 90, names[1], numbers[1]) + ')')


def power_symbol(name, kind='power_in'):
    return sym(name, '(power)', '(property "Reference" "#PWR" (at 0 -6.35 0) (hide yes))',
               f'(property "Value" "{name}" (at 0 -3.81 0))',
               f'(symbol "{name}_0_1" (polyline (pts (xy 0 0) (xy 0 -1.27) (xy 1.27 -1.27))))',
               f'(symbol "{name}_1_1" (pin {kind} line (at 0 0 270) (length 0) (hide yes) '
               f'(name "{name}") (number "1")))')


def pad_file(name, pads, model=MODEL):
    """A .kicad_mod with SMD pads of these numbers in a row."""
    rows = [f'\t(pad "{n}" smd rect (at {2 * i} 0) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste"))'
            for i, n in enumerate(pads)]
    if model:
        rows.append(f'\t(model "{model}" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) '
                    '(rotate (xyz 0 0 0)))')
    return '\n'.join([f'(footprint "{name}"', '\t(version 20241229) (generator "t")',
                      '\t(layer "F.Cu")', '\t(attr smd)', *rows, ')', ''])


def make_kit(root):
    """A schematic with libraries of its own and no board: a regulator U1 with R1, a part U2 in
    two units, sub/ch.kicad_sch used twice (R101 and R201, from VOUT to U2), and
    by_hand.kicad_sch, laid out as no program does it."""
    from kicad_harness.libraries import add_library
    from kicad_harness.sexpr import parse
    from kicad_harness.sheet import Schematic
    from kicad_harness.symbol import Pin, Unit, ic, save
    lib = root / 'library'
    (lib / 'parts.pretty').mkdir(parents=True)
    (lib / 'parts.3dshapes').mkdir()
    (lib / 'parts.3dshapes' / 'part.step').write_text('ISO-10303-21;')
    for name, pads in dict(C_A='12', C_B='12', C_X='13', SOT='123', SO8='1234').items():
        (lib / 'parts.pretty' / f'{name}.kicad_mod').write_text(pad_file(name, pads))
    save(str(lib / 'parts.kicad_sym'),
         *map(parse, (two_pins('CAP', 'C'), two_pins('RES', 'R'), power_symbol('GND'),
                      power_symbol('PWR_FLAG', 'power_out'))),
         ic('REG', left=[Pin('3', 'VI', 'power_in')], right=[Pin('2', 'VO', 'power_out')],
            bottom=[None, Pin('1', 'GND', 'power_in')]),
         ic('DUAL', units=[Unit(left=[Pin('1', 'A1')], right=[Pin('2', 'A2')]),
                           Unit(left=[Pin('3', 'B1')], right=[Pin('4', 'B2')])]),
         project_dir=str(root))
    add_library(str(root), 'fp', 'parts', str(lib / 'parts.pretty'))
    (root / 'demo.kicad_pro').write_text('{}')
    (root / 'kicad-harness.toml').write_text('[project]\nname = "demo"\nschema_version = 1\n')

    s = Schematic.new(str(root / 'demo.kicad_sch'))
    top, chip = s.root, dict(footprint='parts:C_A', fields=SHOWN,
                             show=('Reference', 'Value', 'Rating'))
    top.place('parts:REG', (101.6, 76.2), ref='U1', footprint='parts:SOT')
    top.pin_label('VIN', 'U1.3')
    top.pin_label('VOUT', 'U1.2')
    top.place('parts:RES', (152.4, 76.2), ref='R1', value='10k', **chip)
    top.pin_label('VOUT', 'R1.1')
    for i, (at, pin) in enumerate([((101.6, 91.44), 'U1.1'), ((152.4, 91.44), 'R1.2')], 1):
        top.place('parts:GND', at, ref=f'#PWR0{i}')
        top.wire(pin, at)
    top.place('parts:PWR_FLAG', (63.5, 76.2), ref='#FLG01')
    top.label('VIN', (63.5, 76.2))
    top.place('parts:PWR_FLAG', (114.3, 91.44), ref='#FLG02')
    top.wire((101.6, 91.44), (114.3, 91.44))
    for unit, y in ((1, 121.92), (2, 142.24)):
        top.place('parts:DUAL', (101.6, y), ref='U2', unit=unit, footprint='parts:SO8')
    for n, net in enumerate('KLMN', 1):
        top.pin_label(net, f'U2.{n}')
    for name, y, net in (('Ch1', 40.64, 'K'), ('Ch2', 66.04, 'L')):
        ch = top.sheet(name, 'sub/ch.kicad_sch', (203.2, y), (25.4, 15.24), pins=['IN', 'OUT'])
        top.label('VOUT', top.sheet_pins[name]['IN'], rot=180)
        top.label(net, top.sheet_pins[name]['OUT'], rot=180)
    ch.place('parts:RES', (101.6, 76.2), ref={'Ch1': 'R101', 'Ch2': 'R201'}, value='1k', **chip)
    ch.pin_label('IN', 'R101.1', kind='hierarchical')
    ch.pin_label('OUT', 'R101.2', kind='hierarchical')
    hand = top.sheet('Hand', 'by_hand.kicad_sch', (203.2, 101.6), (25.4, 15.24))
    hand.place('parts:RES', (50.8, 50.8), ref='R9', value='4k7', **chip)
    hand.pin_label('P', 'R9.1')
    hand.pin_label('Q', 'R9.2')
    s.save()
    by_hand = root / 'by_hand.kicad_sch'
    text = by_hand.read_text().replace('\n\t', '\n   ').rstrip()
    by_hand.write_text(text[:-1] + '(text   "by hand" (exclude_from_sim no) (at 20.32 20.32 0)\n\n'
                       ' (effects (font (size 1.27 1.27) (color 0 0 0 0.501960784)))\n'
                       '  (uuid "0d7c2a50-0000-4000-8000-0000000000aa")) )  \n')
    return root


@pytest.fixture
def kit(tmp_path):
    return make_kit(tmp_path / 'home' / 'demo')


def context(root):
    """What an edit's program gets as `ctx`, on the project itself."""
    from kicad_harness import changes, project, session
    p = project.load_project(root)
    texts = {f: session.read(os.path.join(root, f)) for f in dict.fromkeys(
        [f for _, _, f in p.sheets] + ['demo.kicad_pcb'] * os.path.exists(p.board))}
    return changes.EditContext(root, p, texts, libraries=session.definitions(p))


@pytest.fixture
def ctx(kit):
    return context(kit)


def files(root):
    """{path: bytes} of a folder."""
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob('*')) if p.is_file()}


def tree(folder):
    """{path: text} of a folder, with nothing for one that isn't there."""
    return {f: data.decode() for f, data in files(folder).items()}


def write(folder, files):
    """Make {path: text} in a folder, which it returns."""
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text)
    return folder


# ------------------------------------------------------------------ faults to order
def failing(error):
    """A function that raises this, whatever it is given."""
    def fail(*args, **kw):
        raise error
    return fail


def wrap(patch, owner, name, before=None, after=None):
    """Have something happen just before or after each call of owner.name, given its positional
    arguments.  What it raises comes out of the call.  `patch`: a MonkeyPatch."""
    call = getattr(owner, name)

    def wrapped(*args, **kw):
        if before:
            before(*args)
        result = call(*args, **kw)
        if after:
            after(*args)
        return result
    patch.setattr(owner, name, wrapped)
