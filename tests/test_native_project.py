"""A real KiCad design judged by its own files and its kicad-harness.toml alone."""
import json
import re
import shutil
import tempfile

import defects
import pytest
from conftest import files

from kicad_harness import project, rules
from kicad_harness.cli import main
from kicad_harness.intent import take_snapshot
from kicad_harness.sexpr import find, find_all, parse
from kicad_harness.tools import kicad_cli

pytestmark = pytest.mark.kicad

INTENT = """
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


@pytest.fixture(scope='module')
def routed(tmp_path_factory):
    return defects.build_routed(tmp_path_factory.mktemp('native') / 'routed')


@pytest.fixture
def clean(routed, tmp_path):
    """A clone without a kicad-harness.toml: configure() gives it one."""
    return shutil.copytree(routed, tmp_path / 'fresh', ignore=shutil.ignore_patterns(
        '*.toml', '*.kicad_prl'))


def configure(root, intent=INTENT):
    (root / project.CONFIG).write_text('[project]\nname="demo"\nschema_version=1\n'
                                       '[project.fab]\nwire_awg=26\n' + intent)


def check(root, stage, capsys):
    code = main(['check', str(root), '--stage', stage, '--json'])
    return code, json.loads(capsys.readouterr().out)


def test_a_clean_clone_passes_with_its_intent(clean, tmp_path):
    """Nothing but the KiCad files and the TOML, and the check adds nothing of its own."""
    configure(clean)
    before = files(clean)
    assert {f for f in before if not f.startswith('library/')} <= {
        'demo.kicad_pro', 'demo.kicad_sch', 'demo.kicad_pcb', 'demo.kicad_dru', 'fp-lib-table',
        project.CONFIG}
    native = rules.check(str(clean), stages=['placement', 'routing'])
    assert native.ok() and not native.missing, native.text()
    ran = {c['checker']: c['status'] for c in native.coverage}
    assert {k for k, status in ran.items() if status == 'skipped'} >= {'zones', 'thermal'}
    assert not any(f.rule == 'L2' and f.where == 'J1' for f in native.findings)
    assert any(t['name'] == 'J1' for t in native.intent['matched'])
    after = {f: b for f, b in files(clean).items() if not f.endswith('.kicad_prl')}
    assert after == before                                      # KiCad's own preferences apart


def test_required_intent_controls_exit_status(clean, capsys):
    for stage, unavailable in [('placement', {'L2', 'L3', 'L7'}), ('routing', {'R3'})]:
        code, data = check(clean, stage, capsys)
        assert code == 1 and data['summary']['error'] == 0
        assert {r['rule'] for r in data['rules'] if r['result'] == 'unavailable'} == unavailable
    configure(clean, INTENT.replace('hot = []', 'hot = ["Q999"]'))
    code, data = check(clean, 'placement', capsys)
    assert code == 1 and data['summary']['error'] == 0
    assert any(t['name'] == 'Q999' and t['status'] == 'missing'
               for t in data['intent']['unresolved'])
    configure(clean)
    assert check(clean, 'placement', capsys)[0] == 0
    assert check(clean, 'routing', capsys)[0] == 0


def test_operating_limits_on_routed_copper(clean, capsys):
    """One loop from the connector to the load and back through the filled ground."""
    limits = INTENT + """
[[intent.load_cases]]
name = "continuous"
paths = [
    {net = "/VIN", amps = 0.8, from = ["J1"], to = ["U1"]},
    {net = "/GND", amps = 0.8, from = ["U1"], to = ["J1"]},
]
[[intent.requirements]]
id = "DC"
source = "Input budget"
revision = "A"
kind = "load_voltage"
case = "continuous"
supply = "/VIN"
return_net = "/GND"
source_v = [4.9, 5.1]
load_v = [4.7, 5.2]
other_drop_v = [0.01, 0.05]
copper_tolerance = 0.1
"""
    for cfg, expected, result in [
        (limits, 0, 'passed'),
        (limits.replace('4.7', '4.89'), 1, 'failed'),
        (limits.replace('copper_tolerance = 0.1', ''), 1, 'missing'),
    ]:
        configure(clean, cfg)
        code, data = check(clean, 'routing', capsys)
        row, = next(c['requirements'] for c in data['coverage'] if c['rule'] == 'R8')
        assert row['supply_drop_v'] > 0 and row['return_drop_v'] > 0
        assert (code, row['status']) == (expected, result), data['findings']


def test_renamed_part_is_followed_by_its_identity(clean):
    """C1 becomes C7 in the schematic, the board not updated yet."""
    configure(clean)
    sch = clean / 'demo.kicad_sch'
    text = sch.read_text()
    assert text.count('"C1"') == 2                       # its field and its sheet instance
    sch.write_text(text.replace('"C1"', '"C7"'))
    stale = rules.check(str(clean), stage='placement')
    c1, = [t for t in stale.intent['unresolved'] if t['kind'] == 'part']
    assert (c1['name'], c1['status']) == ('C1', 'stale') and 'C7' in c1['note']
    assert stale.missing['L2'] == 'intent' and not stale.ok()
    configure(clean, INTENT.replace('"C1"', '"C7"'))
    followed = rules.check(str(clean), stage='placement')
    assert not followed.intent['unresolved'] and 'L2' not in followed.missing
    c7, = [t for t in followed.intent['matched'] if t['name'] == 'C7']
    assert c7['found'] == ['C1'] and 'still C1 on the board' in c7['note']


ROOT, SHEET, INNER, OTHER = (f'{n * 8}-{n * 4}-4{n * 3}-8{n * 3}-{n * 12}' for n in '1234')


def _sheet_with(uuid, name, file, path):
    return (f'(sheet (at 50 50) (size 20 20) (uuid "{uuid}")'
            f' (property "Sheetname" "{name}" (at 50 49 0))'
            f' (property "Sheetfile" "{file}" (at 50 71 0))'
            f' (instances (project "main" (path "{path}" (page "2")))))')


def _empty_with(uuid, body):
    return (f'(kicad_sch (version 20250114) (generator "eeschema") (generator_version "10.0")'
            f' (uuid "{uuid}") (paper "A4") (lib_symbols) {body})')


def _demo_at(uuid, path, tens=''):
    """The demo's schematic as the sheet at `path`, its references renumbered."""
    with open(f'{defects.DEMO}/demo.kicad_sch', encoding='utf-8') as f:
        text = f.read()
    own = str(find(parse(text), 'uuid')[1])
    text = text.replace(f'(path "/{own}"', f'(path "{path}"').replace(own, uuid)
    return re.sub(r'\(reference "([A-Z]+)(\d+)"\)', rf'(reference "\g<1>{tens}\2")',
                  text.replace('(project "demo"', '(project "main"'))


def _kicad_ids(sch):
    """{(reference, id)} of the parts in KiCad's own netlist, the id as a footprint has it."""
    with tempfile.TemporaryDirectory() as d:
        kicad_cli('sch', 'export', 'netlist', '--format', 'kicadsexpr', '-o', f'{d}/n', str(sch))
        with open(f'{d}/n', encoding='utf-8') as f:
            comps = find_all(find(parse(f.read()), 'components'), 'comp')
    return {(find(c, 'ref')[1], find(find(c, 'sheetpath'), 'tstamps')[1] + find(c, 'tstamps')[1])
            for c in comps}


@pytest.mark.parametrize('layout', ['nested folders', 'two top-level sheets'])
def test_identities_are_kicads(tmp_path, layout):
    pro = {}
    if layout == 'nested folders':
        (tmp_path / 'sub').mkdir()
        (tmp_path / 'main.kicad_sch').write_text(_empty_with(
            ROOT, _sheet_with(SHEET, 'a', 'sub/a.kicad_sch', f'/{ROOT}')))
        (tmp_path / 'sub/a.kicad_sch').write_text(_empty_with(
            OTHER, _sheet_with(INNER, 'b', 'b.kicad_sch', f'/{ROOT}/{SHEET}')))
        (tmp_path / 'sub/b.kicad_sch').write_text(
            _demo_at(OTHER.replace('4', '5'), f'/{ROOT}/{SHEET}/{INNER}'))
    else:
        pro = {'schematic': {'top_level_sheets': [
            dict(filename='main.kicad_sch', name='main', uuid=ROOT),
            dict(filename='io.kicad_sch', name='io', uuid=OTHER)]}}
        (tmp_path / 'main.kicad_sch').write_text(_demo_at(ROOT, f'/{ROOT}'))
        (tmp_path / 'io.kicad_sch').write_text(_demo_at(OTHER, f'/{OTHER}', '9'))
    (tmp_path / 'main.kicad_pro').write_text(json.dumps(pro))
    snap = take_snapshot(project.load_project(tmp_path))
    ours = {(s.ref, i) for s in snap.symbols for i in s.ids}
    assert ours == _kicad_ids(tmp_path / 'main.kicad_sch')
    assert len(ours) == (6 if layout == 'nested folders' else 12)


def test_native_limits_use_real_pad_and_track_geometry(clean):
    pcb = clean / 'demo.kicad_pcb'
    before = pcb.read_bytes()
    configure(clean, INTENT.replace('0.8', '3.0').replace(
        'near = ["U1.3"]', 'near = ["U1.3"], max_distance_mm = 0.01'))
    report = rules.check(str(clean), stages=['placement', 'routing'])
    assert {f.rule for f in report.findings if f.severity == 'error'} >= {'R0', 'R3'}
    assert any(f.rule == 'L2' and f.where == 'C1' for f in report.findings)
    assert pcb.read_bytes() == before
