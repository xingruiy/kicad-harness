"""`kh build` with KiCad 11: a routed board made from nothing by a program on standard input,
moved elsewhere, and judged there by KiCad with the build's workspace long gone.

The program is the skill's example: the demo's circuit where tests/defects.py routes it
cleanly, with libraries of its own."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from boards import field, library_drc, read_board

import kicad_harness
from kicad_harness import generation, project, rules, schematic
from kicad_harness.pcb import build, copper, spec
from kicad_harness.pcb.routes import Copper
from kicad_harness.rules import checks
from kicad_harness.sexpr import find, find_all
from kicad_harness.workspace import PREFIX

pytestmark = pytest.mark.kicad


def changed(program, *swaps):
    for old, new in swaps:
        assert program.count(old) == 1, old
        program = program.replace(old, new)
    return program


# the skill's example, with its libraries in nested folders
EXAMPLE = Path(kicad_harness.__file__).parent / 'skill' / 'examples' / 'build.py'
PROGRAM = changed(
    EXAMPLE.read_text(encoding='utf-8'),
    ("ctx.footprints('parts')", "ctx.footprints('parts', folder='library/nested/footprints')"),
    ("bottom=[None, Pin('1', 'GND', 'power_in')]))",
     "bottom=[None, Pin('1', 'GND', 'power_in')]), folder='library/nested/symbols')"))


def own_models(program, step):
    """The program with its 3D models in the project, each a copy of the file `step`.  KiCad's
    own are a package that a computer may not have (CI doesn't), and `kh edit` refuses to add a
    part whose model is not there."""
    return changed(program, (
        'parts.copy_stock(fpid, model)',
        f"parts.copy_stock(fpid, parts.model({str(step)!r}, model.rpartition('/')[2]))"))


PLACED = {'J1': (3, 10, 0, 'top'), 'U1': (18, 12, 0, 'top'), 'C1': (14.85, 17.9, 270, 'top'),
          'C2': (11.2, 12, 180, 'top'), 'R1': (12.15, 9.2, 90, 'top'),
          'R2': (13.61, 9.12, 0, 'bot')}
FILES = {'demo.kicad_pro', 'demo.kicad_sch', 'demo.kicad_pcb', 'kicad-harness.toml',
         'fp-lib-table', 'sym-lib-table', 'library/nested/symbols/ics.kicad_sym'}


def kh_build(target, program):
    """As an agent runs it: (exit code, the JSON on stdout)."""
    p = subprocess.run([sys.executable, '-m', 'kicad_harness.cli', 'build', str(target),
                        '--script', '-', '--json'], input=program, capture_output=True, text=True)
    assert p.stdout, p.stderr
    return p.returncode, json.loads(p.stdout)


@pytest.fixture(scope='module')
def built(tmp_path_factory):
    """(the command's result, what stood in the folder then, the project after it was moved)."""
    home = tmp_path_factory.mktemp('build')
    code, result = kh_build(home / 'demo', PROGRAM)
    assert code == 0, json.dumps(result, indent=2)
    beside = [p.name for p in home.iterdir()]
    moved = home / 'another place' / 'board'
    moved.parent.mkdir()
    shutil.move(home / 'demo', moved)
    return result, beside, moved


@pytest.fixture
def board(built):
    return built[2] / 'demo.kicad_pcb'


def test_only_the_project_is_published(built):
    result, beside, moved = built
    assert beside == ['demo']
    files = set(result['files'])
    made = {p.relative_to(moved).as_posix() for p in moved.rglob('*') if p.is_file()}
    assert FILES <= files <= made
    footprints = {f for f in files if f.endswith('.kicad_mod')}
    assert len(footprints) == 4 and all(
        f.startswith('library/nested/footprints/parts.pretty/') for f in footprints)
    assert files - FILES - footprints <= {'demo.kicad_dru'}              # neck-downs, if any
    assert generation.unportable(str(moved), PREFIX) == []
    for f in files:
        assert str(moved.parents[1]) not in (moved / f).read_text(encoding='utf-8'), f


def test_the_moved_project_passes_the_checks(built):
    report = rules.check(str(built[2]), stages=list(generation.FINAL))
    assert report.ok(), report.text()


def test_erc_drc_and_parity(built):
    moved = built[2]
    assert not schematic.erc(str(moved / 'demo.kicad_sch')).get('error')
    drc = checks.Context(project.load_project(moved)).drc
    assert drc['unconnected_items'] == [] and drc['schematic_parity'] == []
    assert not [v for v in drc['violations'] if v['severity'] == 'error'], drc['violations']


def test_libraries_and_links(built, board):
    """Every footprint is found through the moved project's own table and is its library's, and
    leads to its symbol."""
    tree = read_board(board)
    parts = {field(fp, 'Reference')[2]: fp for fp in find_all(tree, 'footprint')}
    assert set(parts) == set(PLACED) and all(fp[1].startswith('parts:') for fp in parts.values())
    assert not library_drc(board)['lib_footprint_mismatch']              # asserts none is missing
    symbols = {s['ref']: s['id'] for s in schematic.symbol_instances(
        str(board.with_suffix('.kicad_sch'))) if not s['ref'].startswith('#')}
    assert {ref: find(fp, 'path')[1] for ref, fp in parts.items()} == symbols


def test_the_board_opens_in_kicad(board, session):
    opened = session.LoadBoard(board)
    assert {fp.GetReference() for fp in opened.fps} == set(PLACED)
    assert {t.GetNetname() for t in opened.tracks} == {'/VIN', '/+3V3', '/DIV', '/GND'}
    for ref, (*at, side) in build.positions(str(board)).items():
        assert (*at, side) == (*map(pytest.approx, PLACED[ref][:3]), PLACED[ref][3]), ref
    made = Copper.read(str(board))
    assert made.vias and len(made.copper_zones()) == 2 and not made.unfilled_zones()


def test_the_published_board_is_not_redrawn(board):
    before = board.read_bytes()
    onto = spec.from_data(dict(project='.', name='demo', onto=board.name), board.parent)
    with pytest.raises(ValueError, match='is the source'):
        copper.route(onto, hook=lambda ctx: pytest.fail('drawn'), force=True)
    code, result = kh_build(board.parent, PROGRAM)
    assert code == 2 and 'already holds a design' in result['message']
    assert board.read_bytes() == before


@pytest.mark.parametrize('old, new, stage, problem', [
    ("FLAGS = {'VIN': (55.88, 50.8), 'GND': (55.88, 111.76)}", "FLAGS = {'VIN': (55.88, 50.8)}",
     'schematic', 'power_pin_not_driven'),
    ('[intent.thermal]', '[intent.placement]\nedge_mm = 8.0\n\n[intent.thermal]', 'placement',
     'L4: C1'),
    ("    d.track(['C2.1', 'R1.1'], '/+3V3', WIDE)\n", '', 'checks', 'unrouted')])
def test_a_fault_stops_the_build_at_its_step(tmp_path, old, new, stage, problem):
    code, result = kh_build(tmp_path / 'demo', changed(PROGRAM, (old, new)))
    assert (code, result['stage']) == (1, stage), result
    assert any(problem in p for p in result['problems']), result
    assert list(tmp_path.iterdir()) == []


TIED = """
from kicad_harness.symbol import Pin, ic


def build(ctx):
    ctx.settings('[project.bom]\\nrequire_datasheet = false\\n')
    pins = [Pin('1', 'VCAP', 'power_out'), Pin('2', 'VCAP', 'power_out')]
    ctx.symbols('demo', ic('CORE', left=pins))
    sheet = ctx.schematic('Tied').root
    u = sheet.place('demo:CORE', (101.6, 76.2), ref='U1',
                    footprint='Package_TO_SOT_SMD:SOT-23')
    sheet.wire(u.pins['1'], u.pins['2'])
    ctx.exclude_erc('pin_to_pin', ['U1'], 'the datasheet ties them', match=MATCH)
    ctx.connect()
"""


@pytest.mark.parametrize('match, problem', [('VCAP', None), ('VREF', 'no such ERC violation')])
def test_an_erc_violation_is_excluded_with_its_reason(tmp_path, match, problem):
    """Two outputs of one part on one net: excluded, the schematic no longer fails for them."""
    program = TIED.replace('MATCH', repr(match))
    code, result = kh_build(tmp_path / 'demo', program)
    assert code == 1, result                    # it makes no board, so nothing is published
    if problem:
        assert any(problem in p for p in result['problems']), result
    else:
        assert not any('pin_to_pin' in p for p in result['problems']), result


HOLE = """
def build(ctx):
    ctx.settings('[project.bom]\\nrequire_datasheet = false\\n\\n'
                 '[intent]\\ngroups = []\\nzones = []\\n'
                 '[intent.thermal]\\nhot = []\\n')
    sheet = ctx.schematic('Hole').root
    sheet.place('Mechanical:MountingHole', (50.8, 50.8), ref='H1',
                footprint='MountingHole:MountingHole_3.2mm_M3')
    for i, x in enumerate((76.2, 101.6), 1):
        sheet.resistor((x, 76.2), '1k', '1/16W 1%', ref=f'R{i}')
    sheet.wire((76.2, 72.39), (101.6, 72.39))
    sheet.wire((76.2, 80.01), (101.6, 80.01))
    ctx.connect()
    ctx.place(layers=2, outline={'size': [30, 20]}, fixed={
        'H1': {'at': [6, 6]}, 'R1': {'at': [20, 10]}, 'R2': {'at': [8.6, 6], 'side': 'bot'}})
"""


def test_a_screw_keeps_both_sides_clear(tmp_path):
    """A MountingHole footprint on top: no part under its washer on the bottom either."""
    code, result = kh_build(tmp_path / 'demo', HOLE)
    assert (code, result['stage']) == (1, 'placement'), result
    assert 'R2 (fixed)' in result['message'] and 'H1 keepout' in result['message'], result


def test_the_verdict_takes_an_excluded_violation(tmp_path):
    """KiCad reports the tied outputs twice and marks one as excluded: the finished board is
    judged by its exclusions as the schematic check is."""
    from kicad_harness import schematic
    from kicad_harness.sheet import Schematic
    from kicad_harness.symbol import Pin, ic, save
    root = tmp_path / 'demo'
    project.init(root, 'demo')
    save(str(root / 'library' / 'demo.kicad_sym'),
         ic('CORE', left=[Pin('1', 'VCAP', 'power_out'), Pin('2', 'VCAP', 'power_out')]))
    (root / 'sym-lib-table').write_text(
        '(sym_lib_table (version 7) (lib (name "demo")(type "KiCad")'
        '(uri "${KIPRJMOD}/library/demo.kicad_sym")(options "")(descr "")))')
    sch = str(root / 'demo.kicad_sch')
    s = Schematic.open(sch)
    u = s.root.place('demo:CORE', (101.6, 76.2), ref='U1')
    s.root.wire(u.pins['1'], u.pins['2'])
    s.save()

    def left():
        found = checks.evidence(checks.Context(project.load_project(str(root)))).violations
        return [v for v in found if v.check == 'erc' and v.type == 'pin_to_pin' and not v.excluded]
    assert left()
    schematic.exclude_erc(sch, [dict(type='pin_to_pin', refs=['U1'], comment='tied on purpose')])
    assert left() == []
