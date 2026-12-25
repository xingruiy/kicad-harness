"""`kh build` without KiCad: the order of the steps, what stops them, and what is published.
The libraries, sheets, settings and files are real; the board and the checks are stood in for.
tests/test_build.py makes a real board."""
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import failing, tree, wrap, write

from kicad_harness import generation, project, rules, schematic
from kicad_harness.cli import main
from kicad_harness.pcb import backend
from kicad_harness.pcb.build import Result
from kicad_harness.pcb.copper import RouteResult
from kicad_harness.rules import checks
from kicad_harness.sexpr import find, footprint_node, parse
from kicad_harness.workspace import PREFIX, Workspace

INPUTS = {'datasheets/part.pdf': 'a datasheet', 'notes.md': 'mine'}
PROGRAM = '''
from kicad_harness.footprint import dual_pins
from kicad_harness.symbol import Pin, ic


def build(ctx):
    print('building', ctx.name)
    ctx.settings("""[intent]
groups = []
zones = []
""")
    own = ctx.footprints('own', folder='library/power/footprints')
    own.footprint('Own_SOIC-8', 'SOIC-8 (test)', 'SOIC-8', 3.9, 4.9,
                  dual_pins(4, 1.27, 5.4, 1.55, 0.6), model='project')
    ctx.symbols('parts', ic('PART', left=[Pin('1', 'IN')], right=[Pin('2', 'OUT')]),
                folder='library/power/symbols')
    s = ctx.schematic('Test')
    s.root.place('parts:PART', (101.6, 76.2), ref='U1', footprint='own:Own_SOIC-8')
    r = s.root.place('Device:R', (127, 76.2), ref='R1', value='10k', footprint='own:Own_SOIC-8')
    s.root.label('OUT', r.pins['1'])
    ctx.connect()
    ctx.place(layers=2, outline={'size': [40, 25]}, fixed={'U1': {'at': [10, 10]}})
    ctx.route(lambda c: c.append('drawn'))
'''
BOARD = '''(kicad_pcb (version 20260206) (generator "test")
\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal))
\t(footprint "own:Own_SOIC-8" (layer "F.Cu") (at 110 60) (property "Reference" "U1")
\t\t(model "${KIPRJMOD}/library/power/footprints/own.3dshapes/Own_SOIC-8.step"))
%s)
'''
TRACK = '\t(segment (start 1 1) (end 2 1) (width 0.2) (layer "F.Cu") (net "/OUT"))\n'


class FakeKiCad:
    """The backend and the checks: `events` is what the build asked of them, in order."""

    def __init__(self, monkeypatch):
        self.events, self.findings, self.stop = [], {}, {}
        self.placed = self.drawn = ''
        self.shorts, self.specs = [], []
        monkeypatch.setattr(backend, 'current', lambda: self)
        monkeypatch.setattr(rules, 'check', self.check)
        monkeypatch.setattr(schematic, 'export', lambda sch: ({}, {}))
        self.evidence = checks.Evidence(
            ran=['erc', 'netlist', 'drc', 'connectivity', 'parity', 'zone_fill'])
        monkeypatch.setattr(checks, 'evidence', lambda ctx: self.evidence)

    def event(self, name, path):
        self.events.append(name)
        (Path(path).parent / 'demo.kicad_prl').write_text('{}')      # KiCad's local state
        if name in self.stop:
            raise self.stop[name]

    def check(self, folder, stages, ctx=None):
        assert project.load_project(folder).config.name == 'demo'
        name = 'check ' + stages[-1]
        self.event(name if len(stages) < 4 else 'final check', f'{folder}/x')
        return rules.Report('demo', stages, self.findings.get(self.events[-1], []),
                            require_complete=True)

    def place(self, spec, out, save, *, hook=None):
        self.specs.append(spec.model_copy())
        path = out or spec.path(spec.output)
        self.event('place', path)
        Path(path).write_text(BOARD % self.placed)
        return Result(path, {}, ['placed'])

    def route(self, spec, out, force, save, *, hook, fresh=False):
        assert fresh and spec.onto and os.path.exists(spec.onto)
        self.event('route', spec.onto)
        hook(self.events)
        Path(spec.onto).write_text(BOARD % (self.drawn or TRACK))
        return RouteResult(spec.onto, 1, 0, 0, ['routed', *self.shorts], self.shorts)


STEPS = ['check footprints', 'place', 'check placement', 'route', 'drawn', 'final check']


@pytest.fixture
def kicad(monkeypatch, stock):
    return FakeKiCad(monkeypatch)


@pytest.fixture
def target(tmp_path):
    return tmp_path / 'home' / 'demo'


@pytest.fixture(autouse=True)
def home(target):
    target.parent.mkdir()
    return target.parent


@pytest.fixture
def build(capsys, monkeypatch, target):
    """build(program): (exit code, the JSON) of `kh build`."""
    def build(program=PROGRAM, *args, at=target):
        monkeypatch.setattr(sys, 'stdin', io.StringIO(program))
        code = main(['build', str(at), '--script', '-', '--json', *args])
        return code, json.loads(capsys.readouterr().out)
    return build


# ------------------------------------------------------------------ the whole way
def test_build_publishes_a_project_that_moves(kicad, target, home, build):
    code, r = build()
    assert code == 0, r
    assert kicad.events == STEPS
    files = {'demo.kicad_pro', 'demo.kicad_sch', 'demo.kicad_pcb', 'kicad-harness.toml',
             'fp-lib-table', 'sym-lib-table', 'library/power/symbols/parts.kicad_sym',
             'library/power/footprints/own.pretty/Own_SOIC-8.kicad_mod'}
    assert set(tree(target)) == set(r['files']) == files
    assert r['project'] == str(target) and r['log'] == ['placed', 'routed']
    assert r['left_out'] == [dict(file='demo.kicad_prl', why='local state')]
    assert [p.name for p in home.iterdir()] == ['demo']             # no workspace
    # nothing of the run in it, and every path holds in another place
    assert not [f for f, text in tree(target).items() if PREFIX in text or str(home) in text]
    moved = home / 'elsewhere' / 'renamed'
    moved.parent.mkdir()
    target.rename(moved)
    p = project.load_project(moved)
    assert p.config.name == 'demo' and p.intent.groups == []
    assert p.fp_libs == {'own': str(moved / 'library/power/footprints/own.pretty')}
    assert p.sym_libs == {'parts': str(moved / 'library/power/symbols/parts.kicad_sym')}
    assert generation.unportable(str(moved), PREFIX) == []
    mod = moved / 'library/power/footprints/own.pretty/Own_SOIC-8.kicad_mod'
    assert find(footprint_node(parse(mod.read_text())), 'model')[1] == \
        '${KIPRJMOD}/library/power/footprints/own.3dshapes/Own_SOIC-8.step'


def test_a_folder_with_the_users_files(kicad, target, home, build):
    """Their datasheets and settings stay as they are; the settings are the build's."""
    toml = '# mine\n[project]\nname = "demo"\nschema_version = 1\n[intent]\ngroups = []\n'
    write(target, {**INPUTS, 'kicad-harness.toml': toml})
    code, r = build(PROGRAM.replace('    ctx.settings(', '    str('))
    assert code == 0, r
    assert 'kicad-harness.toml' not in r['files']
    assert {f: t for f, t in tree(target).items() if f not in r['files']} == {
        **INPUTS, 'kicad-harness.toml': toml}
    code, r = build(PROGRAM, '--name', 'demo', at=home / 'demo2')
    assert code == 0 and (home / 'demo2' / 'demo.kicad_pro').exists()


def test_placement_data_and_hooks_live_in_the_run(kicad, target, build):
    assert build()[0] == 0
    spec, = kicad.specs
    assert spec.output == 'demo.kicad_pcb' and not spec.onto and not spec.route
    assert not [f for f in tree(target) if 'placement' in f or f.endswith(('.yaml', '.py'))]


def test_sheets_changed_after_connect_are_checked_again(kicad, build):
    late = PROGRAM.replace('    ctx.place(', "    s.root.label('IN', r.pins['2'])\n    ctx.place(")
    assert build(late)[0] == 0
    assert kicad.events == ['check footprints', *STEPS]


def test_the_board_must_match_the_checked_sheets(kicad, target, build):
    late = PROGRAM.replace('    ctx.route(', "    s.root.label('IN', r.pins['2'])\n    ctx.route(")
    code, r = build(late)
    assert code == 1 and 'place the board again' in r['message'] and not target.exists()


def test_a_second_route_redraws_the_new_board(kicad, build):
    assert build(PROGRAM + "    ctx.route(lambda c: c.append('again'))\n")[0] == 0
    assert kicad.events == [*STEPS[:-1], 'route', 'again', STEPS[-1]]


@pytest.mark.parametrize('own', [False, True], ids=['stock models', 'own models'])
def test_the_integration_program_draws_a_clean_sheet(stock, target, tmp_path, monkeypatch, own):
    """test_build.PROGRAM up to its first check, on stand-in symbols and footprints, so that a
    fault in how it draws shows without KiCad.  KiCad's 3D models are not installed: with its own
    ones, as the routed_project fixture makes it, the project lacks none."""
    from conftest import sym, sym_file
    from test_build import PROGRAM as program, own_models

    from kicad_harness.footprint.read import missing_models, read_node
    from kicad_harness.rules import checks
    monkeypatch.setenv('KICAD11_3DMODEL_DIR', str(tmp_path / 'not installed'))
    if own:
        (tmp_path / 'part.step').write_text('ISO-10303-21;')
        program = own_models(program, tmp_path / 'part.step')
    pins = ' '.join(f'(pin passive line (at -5.08 {y} 0) (length 3.81) (name "Pin_{n}") '
                    f'(number "{n}"))' for n, y in ((1, 2.54), (2, 0), (3, -2.54)))
    write(stock, {
        'Connector_Generic.kicad_symdir/Conn_01x03.kicad_sym': sym_file(sym(
            'Conn_01x03', '(property "Reference" "J" (at 0 5 0))',
            f'(symbol "Conn_01x03_1_1" (rectangle (start -1.27 3.81) (end 1.27 -3.81)) {pins})')),
        'power.kicad_symdir/PWR_FLAG.kicad_sym': sym_file(sym(
            'PWR_FLAG', '(power)', '(property "Reference" "#FLG" (at 0 1.9 0) (hide yes))',
            '(property "Value" "PWR_FLAG" (at 0 3.81 0))',
            '(symbol "PWR_FLAG_0_0" (pin power_out line (at 0 0 90) (length 0) (name "~") '
            '(number "1")))'))})
    monkeypatch.setenv('KICAD11_FOOTPRINT_DIR', str(tmp_path / 'footprints'))
    write(tmp_path / 'footprints', {
        f'{lib}.pretty/{name}.kicad_mod': f'(footprint "{name}" (descr "x") (model "x.step"))'
        for lib, name in (('Capacitor_SMD', 'C_0805_2012Metric'),
                          ('Resistor_SMD', 'R_0603_1608Metric'),
                          ('Package_TO_SOT_SMD', 'SOT-223-3_TabPin2'),
                          ('Connector_PinHeader_2.54mm', 'PinHeader_1x03_P2.54mm_Vertical'))})
    found, pins_of, lacks = [], {}, {}

    def look(folder, stages, ctx=None):
        lacks.update({f.stem: missing_models(read_node(f), folder)
                      for f in Path(folder).rglob('*.kicad_mod')})
        ctx = checks.Context(project.load_project(folder))
        for check in (checks.drawing, checks.sheet_links, checks.sheet_style,
                      checks.stock_symbols, checks.connector_values):
            found.extend(check(ctx))
        pins_of.update(checks.drawn_pins(ctx.p.schematic))
        raise RuntimeError('looked')
    monkeypatch.setattr(rules, 'check', look)
    with pytest.raises(generation.BuildFailed, match='looked'):
        generation.run(str(target), program)
    assert {r: len(p) for r, p in pins_of.items()} == {
        'J1': 3, 'U1': 3, 'C1': 2, 'C2': 2, 'R1': 2, 'R2': 2, '#FLG01': 1, '#FLG02': 1}
    assert not [f for f in found if f[0] == 'error'], found
    assert len(lacks) == 4 and all(bool(models) != own for models in lacks.values()), lacks


# ------------------------------------------------------------------ what stops it
@pytest.mark.parametrize('step, reached', [
    ('check footprints', 1), ('check placement', 3), ('final check', len(STEPS))])
def test_failed_checks_stop_the_build(kicad, home, build, step, reached):
    """No layout on a schematic with errors, no track on a placement with errors, and no
    project with either."""
    kicad.findings[step] = [rules.Finding('S3', 'error', 'a fault', 'U1'),
                            rules.Finding('S2', 'warning', 'a detail')]
    code, r = build()
    assert (code, r['error'], r['problems']) == (1, 'BuildFailed', ['S3: a fault (U1)'])
    assert kicad.events == STEPS[:reached]
    assert list(home.iterdir()) == []


def test_warnings_are_reported(kicad, build):
    kicad.findings['final check'] = [rules.Finding('S2', 'warning', 'a detail', 'U1')]
    code, r = build()
    assert code == 0 and r['warnings'] == [dict(rule='S2', message='a detail', where='U1')]


def test_an_incomplete_check_stops_the_build(kicad, home, build, monkeypatch):
    check = kicad.check

    def incomplete(folder, stages, ctx=None):
        report = check(folder, stages)
        report.coverage = [dict(rule='L2', checker='intent', status='missing', needs='intent',
                                reason='no [[intent.groups]]')]
        report.summarize_coverage()
        return report
    monkeypatch.setattr(rules, 'check', incomplete)
    code, r = build()
    assert code == 1 and r['problems'] == ['L2 not checked: no [[intent.groups]]']
    assert list(home.iterdir()) == []


def test_a_new_board_is_complete_or_not_published(kicad, home, build):
    """KiCad's own verdict in full, also where the rules find nothing."""
    ran = list(kicad.evidence.ran)
    for check in ran[:-1]:
        kicad.evidence = checks.Evidence(ran=[c for c in ran if c != check])
        code, r = build()
        assert (code, r['stage'], len(r['problems'])) == (1, 'checks', 1)
        assert r['problems'][0].startswith(f'{check} did not run')
    for check, severity in (('connectivity', 'error'), ('parity', 'warning'), ('drc', 'error'),
                            ('erc', 'error'), ('zone_fill', 'error')):
        kicad.evidence = checks.Evidence(ran=ran, violations=[
            checks.Violation(check, 'a_fault', severity=severity, message='a_fault: here')])
        code, r = build()
        assert (code, r['problems']) == (1, [f'{check}: a_fault: here'])
    assert list(home.iterdir()) == []
    kicad.evidence = checks.Evidence(ran=ran, violations=[
        checks.Violation('drc', 'silk_overlap', severity='warning')])
    code, r = build()
    assert code == 0 and r['checks']['result'] == 'pass'
    assert {e['check']: (e['status'], e['after']) for e in r['checks']['evidence']} == {
        c: ('ran', int(c == 'drc')) for c in ran}


def test_a_short_kicad_hides_stops_the_build(kicad, home, build):
    kicad.shorts = ['WARNING: 1 tracks / vias touch a pad of another net']
    code, r = build()
    assert code == 1 and r['stage'] == 'routing' and 'another net' in r['message']
    kept = PROGRAM.replace('    ctx.route(lambda c: c.append(\'drawn\'))',
                           '    try:\n        ctx.route(lambda c: None)\n'
                           '    except RuntimeError:\n        pass')
    code, r = build(kept)
    assert code == 1 and r['stage'] == 'checks' and list(home.iterdir()) == []


def test_copper_waits_for_the_placement_check(kicad, home, build):
    kicad.placed = TRACK
    code, r = build()
    assert code == 1 and 'ctx.route()' in r['message']
    assert kicad.events == STEPS[:2] and list(home.iterdir()) == []


@pytest.mark.parametrize('body, stage, message', [
    ('    pass', 'settings', 'made no board'),
    ('    ctx.connect()', 'schematic', 'ctx.schematic()'),
    ('    raise ValueError("no")', 'settings', 'ValueError: no (script line 2)'),
    ('    exit(0)', 'settings', 'called exit()'),
    ('    ctx.settings("[intent]\\ntypo = 1")', 'settings', 'typo'),
    ('    ctx.settings("[project]\\nname = \'x\'")', 'settings', 'project'),
    ('    ctx.add("/etc/hosts", "../out")', 'settings', 'outside the project'),
    ('    ctx.footprints("x", folder="/tmp")', 'libraries', 'outside the project')])
def test_a_program_that_does_not_finish(kicad, home, build, body, stage, message):
    code, r = build(f'def build(ctx):\n{body}\n')
    assert (code, r['stage']) == (1, stage) and message in r['message'], r
    assert list(home.iterdir()) == []


@pytest.mark.parametrize('program', ['', 'def build(ctx:', 'x = 1\n'])
def test_no_usable_program(home, build, program):
    code, r = build(program)
    assert (code, r['error']) == (2, 'ProgramError') and list(home.iterdir()) == []


def test_only_standard_input_is_taken(target, capsys):
    with pytest.raises(SystemExit) as e:
        main(['build', str(target), '--script', 'build.py'])
    assert e.value.code == 2 and 'invalid choice' in capsys.readouterr().err


@pytest.mark.parametrize('key, value, there', [
    ('onto', 'x.kicad_pcb', 'set by the build'), ('post_build', 'x.py:f', 'set by the build'),
    ('hot', ['U1'], 'intent.thermal.hot'), ('routing', {}, 'intent.routing'),
    ('netclasses', [dict(name='P', current=2.0)], r'current_a')])
def test_data_that_would_be_lost_with_the_run_is_refused(kicad, build, key, value, there):
    code, r = build(PROGRAM.replace('ctx.place(', f'ctx.place({key}={value!r}, '))
    assert code == 1 and there in r['message'] and 'place' not in kicad.events


# ------------------------------------------------------------------ existing designs
def test_an_existing_design_is_refused_before_the_program_runs(kicad, target, build, tmp_path):
    write(target, {**INPUTS, 'other.kicad_sch': 'theirs'})
    before = tree(target)
    code, r = build(f'open({str(tmp_path / "ran")!r}, "w")\n' + PROGRAM)
    assert code == 2 and 'already holds a design' in r['message'] and 'kh edit' in r['message']
    assert tree(target) == before and not (tmp_path / 'ran').exists() and not kicad.events


@pytest.mark.parametrize('toml, error', [
    ('[project]\nname = "demo"\n', 'UnsupportedSchema'),
    ('[project]\nname = "demo"\nschema_version = 1\nkicad_dir = "hw"\n', 'TargetError'),
    ('[project]\nname = "other"\nschema_version = 1\n', 'TargetError'),
    ('not toml', 'TargetError')])
def test_settings_the_build_can_not_keep(kicad, target, build, toml, error):
    write(target, {**INPUTS, 'kicad-harness.toml': toml})
    before = tree(target)
    code, r = build(PROGRAM, '--name', 'demo')
    assert (code, r['error']) == (2, error) and tree(target) == before


# ------------------------------------------------------------------ interruptions
@pytest.mark.parametrize('error', [KeyboardInterrupt(), RuntimeError('stop')])
@pytest.mark.parametrize('step', [
    'script', 'settings', 'libraries', 'schematic', 'check footprints', 'place',
    'check placement', 'route', 'final check', 'publication'])
@pytest.mark.parametrize('existing', [False, True])
def test_every_step_interrupted(kicad, target, home, build, monkeypatch, step, error, existing):
    if existing:
        write(target, INPUTS)
    program = PROGRAM
    line = {'script': 'def build(ctx):', 'settings': '    own = ', 'libraries': '    s = ctx',
            'schematic': '    ctx.connect()'}.get(step)
    if line:                                      # the program stops itself there
        program = PROGRAM.replace(line, ' ' * (len(line) - len(line.lstrip()))
                                  + f'raise {error!r}\n{line}', 1)
    elif step == 'publication':
        def stop(src, dst):
            if str(dst).startswith(str(target)):
                raise error
        wrap(monkeypatch, os, 'link' if existing else 'rename', before=stop)
    else:
        kicad.stop[step] = error
    code, r = build(program)
    assert code == 1, r
    if isinstance(error, KeyboardInterrupt):
        assert 'is as it was' in r['message']
    if existing:
        assert tree(target) == INPUTS and [p.name for p in home.iterdir()] == ['demo']
    else:
        assert list(home.iterdir()) == []


def test_interrupted_once_the_project_is_there(kicad, target, build, monkeypatch):
    """The message says what the user finds."""
    wrap(monkeypatch, os, 'rename', after=failing(KeyboardInterrupt))
    code, r = build()
    assert code == 1 and 'holds the finished project' in r['message']
    assert (target / 'demo.kicad_pcb').exists() and [p.name for p in target.parent.iterdir()] == [
        'demo']


@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGINT, signal.SIGKILL])
def test_a_stopped_process(kicad, target, home, tmp_path, build, sig):
    """What the agent's shell sends when it gives up.  Killed outright, the workspace waits for
    the next build in the same folder."""
    write(target, INPUTS)
    ready = tmp_path / 'ready'
    program = ('import time\ndef build(ctx):\n    ctx.schematic()\n'
               f'    open({str(ready)!r}, "w").close()\n    time.sleep(60)\n')
    p = subprocess.Popen([sys.executable, '-m', 'kicad_harness.cli', 'build', str(target),
                          '--script', '-', '--json'], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        p.stdin.write(program)
        p.stdin.close()
        for _ in range(600):
            if ready.exists() or p.poll() is not None:
                break
            time.sleep(0.05)
        assert ready.exists(), p.stderr.read()
        p.send_signal(sig)
        code = p.wait(20)
        out = p.stdout.read()
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
        p.stderr.close()
    assert tree(target) == INPUTS
    workspaces = [x for x in home.iterdir() if x.name.startswith(PREFIX)]
    if sig != signal.SIGKILL:
        assert code == 1 and 'is as it was' in json.loads(out)['message'] and not workspaces
        return
    assert code == -sig and len(workspaces) == 1
    code, r = build()
    assert code == 0 and any('abandoned' in x for x in r['log'])
    assert [x.name for x in home.iterdir()] == ['demo'] and INPUTS.items() <= tree(target).items()


# ------------------------------------------------------------------ what may be published
@pytest.mark.parametrize('files, problem', [
    ({'fp-lib-table': '(fp_lib_table (lib (name "a")(uri "/opt/a.pretty")))'}, 'a is at /opt'),
    ({'fp-lib-table': '(fp_lib_table (lib (name "a")(uri "a.pretty")))'}, 'a is at a.pretty'),
    ({'sym-lib-table': '(sym_lib_table (lib (name "a")(uri "${KIPRJMOD}/no.kicad_sym")))'},
     'a is not in the project'),
    ({'sym-lib-table': '(sym_lib_table (lib (name "a")(uri "${KIPRJMOD}/../a.kicad_sym")))',
      '../a.kicad_sym': ''}, 'a is not in the project'),
    ({'l/a.pretty/x.kicad_mod': '(footprint "x" (model "/home/me/x.step"))'}, 'absolute path'),
    ({'docs/notes.md': 'made in /tmp/TOKEN/work'}, 'names the build workspace'),
    ({'demo.kicad_pcb': '(kicad_pcb (property "kicad_harness_route" "ipc1:0"))'}, 'route stamp'),
    ({'demo.kicad_sch': '(kicad_sch (uuid "r") (sheet (uuid "s") (property "Sheetname" "a")'
      ' (property "Sheetfile" "a.kicad_sch")))'}, 'a.kicad_sch is not in the project'),
    ({'demo.kicad_sch': '(kicad_sch (uuid "r") (sheet (uuid "s") (property "Sheetname" "a")'
      ' (property "Sheetfile" "../a.kicad_sch")))', '../a.kicad_sch': '(kicad_sch (uuid "a"))'},
     'outside the project')])
def test_what_would_not_hold_elsewhere(tmp_path, files, problem):
    root = tmp_path / 'demo'
    write(root, {'demo.kicad_pro': '{}', 'demo.kicad_sch': '(kicad_sch (uuid "r"))',
                 'kicad-harness.toml': '[project]\nname = "demo"\nschema_version = 1\n'})
    assert generation.unportable(str(root), 'TOKEN') == []
    write(root, files)
    found = generation.unportable(str(root), 'TOKEN')
    assert len(found) == 1 and problem in found[0]


def test_stock_and_embedded_paths_are_kicads(tmp_path):
    write(tmp_path, {
        'demo.kicad_pro': '{}', 'demo.kicad_sch': '(kicad_sch (uuid "r"))',
        'fp-lib-table': '(fp_lib_table (lib (name "R")(uri "${KICAD11_FOOTPRINT_DIR}/R.pretty")))',
        'demo.kicad_pcb': '(kicad_pcb (footprint "a" (model "${KICAD11_3DMODEL_DIR}/R.step"))'
                          ' (footprint "b" (model "kicad-embed://b.step")))'})
    assert generation.unportable(str(tmp_path), 'TOKEN') == []


def test_user_files_are_copied_in(target, tmp_path):
    write(tmp_path / 'mine', INPUTS)
    with Workspace(target) as ws:
        ctx = generation.Build(ws)
        assert ctx.inputs is None
        ctx.add(tmp_path / 'mine' / 'notes.md', 'docs/notes.md')
        ctx.add(tmp_path / 'mine' / 'datasheets', 'datasheets')
        assert (Path(ctx.folder) / 'docs' / 'notes.md').read_text() == 'mine'
        assert (Path(ctx.folder) / 'datasheets' / 'part.pdf').exists()
    assert tree(tmp_path / 'mine') == INPUTS
