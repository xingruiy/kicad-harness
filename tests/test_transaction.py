"""`kh edit` without KiCad: the files, sessions, journal and comparisons are real; KiCad's
answers and the checks are stood in for (fake_kicad.py).  tests/test_edit_kicad.py asks the
real one."""
import io
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from conftest import failing, files, tree, two_pins, wrap, write
from fake_kicad import FakeKiCad, new_value

from kicad_harness import changes as C, rules, session, tools, transaction as T, workspace
from kicad_harness.cli import main
from kicad_harness.harness import gates, inputs
from kicad_harness.pcb import ipc
from kicad_harness.project import load_project
from kicad_harness.rules import checks
from kicad_harness.sexpr import find, parse

SCH = '''(kicad_sch (version 20250114) (generator "t") (uuid "root") (paper "A4")
\t(lib_symbols)
\t(symbol (lib_id "Device:R") (at 50 50 0) (unit 1) (uuid "y1")
\t\t(property "Reference" "R1" (at 0 0 0))
\t\t(property "Value" "10k" (at 0 0 0))
\t\t(instances (project "demo" (path "/root" (reference "R1") (unit 1)))))
)
'''
PCB = '''(kicad_pcb (version 20261031) (generator "t")
\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal))
\t(footprint "lib:R" (layer "F.Cu") (uuid "f1") (at 10 20)
\t\t(property "Reference" "R1" (at 0 0 0) (uuid "f1r"))
\t\t(property "Value" "10k" (at 0 0 0) (uuid "f1v"))
\t\t(pad "1" smd rect (at -1 0) (net "/A") (uuid "p1")))
\t(segment (start 1 2) (end 3 4) (width 0.2) (layer "F.Cu") (net "/A") (uuid "s1"))
\t(gr_text "rev A" (at 5 5) (layer "F.SilkS") (uuid "t1"))
)
'''
TOML = '[project]\nname = "demo"\nschema_version = 1\n'
FILES = {'demo.kicad_pro': '{}', 'demo.kicad_sch': SCH, 'demo.kicad_pcb': PCB,
         'kicad-harness.toml': TOML, 'notes.md': 'mine'}
VALUE = "def edit(ctx):\n    ctx.set('R1', 'Value', '11k')\n"
TEXT = "def edit(ctx):\n    ctx.item('t1').node[1] = 'rev B'\n"
NOTHING = 'def edit(ctx):\n    pass\n'
CHANGED = {**FILES, 'demo.kicad_sch': SCH.replace('10k', '11k'),
           'demo.kicad_pcb': PCB.replace('10k', '11k')}
ALL = ['erc', 'netlist', 'drc', 'connectivity', 'parity']


@pytest.fixture
def root(tmp_path):
    return write(tmp_path / 'home' / 'demo', FILES)


def judged(p):
    """The stand-in for ERC and DRC: parity, as the two files have it."""
    values = [C.Item('', C.split(parse(Path(f).read_text()))[1][uuid]).value
              for f, uuid in ((p.schematic, 'y1'), (p.board, 'f1'))]
    found = [] if len(set(values)) == 1 else [checks.Violation(
        'parity', 'footprint_symbol_mismatch', items=(('f1', 10, 20),), message='mismatch')]
    return checks.Evidence(ran=list(ALL), violations=found)


class Stage:
    """`evidence`: a function of the staged Project; `kicads`: the running ones by socket."""

    def __init__(self, monkeypatch):
        self.evidence, self.kicads, self.report = judged, {}, lambda p: rules.Report(p.root, [])
        self.reads = lambda text: text
        monkeypatch.setattr(checks, 'evidence', lambda ctx: self.evidence(ctx.p))
        monkeypatch.setattr(rules, 'check', lambda ctx, stages: self.report(ctx.p))
        monkeypatch.setattr(tools, 'need', lambda name: '/opt/kicad-cli')
        monkeypatch.setattr(session, 'sockets', lambda: list(self.kicads))
        monkeypatch.setattr(ipc, 'KiCadClient', lambda url, *a: self.kicads[
            url.removeprefix('ipc://')].client(url, *a))
        monkeypatch.setattr(ipc, '_board', self.private)
        monkeypatch.setattr(ipc, '_sheet', lambda path, cli: self.private(path, cli, 'sheet'))
        monkeypatch.setattr(ipc, '_library', lambda path, cli: self.reads(Path(path).read_text()))

    @contextmanager
    def private(self, path, cli, kind='board', project=False):
        k = FakeKiCad('/private', 'read', self.reads(Path(path).read_text()), kind)
        yield k.board() if kind == 'board' else ipc._Document(k.client(), k.doc)

    def open(self, folder, name='demo', socket='/run/a.sock', **kw):
        k = FakeKiCad(folder, name, (Path(folder) / f'{name}.kicad_pcb').read_text(), **kw)
        self.kicads[socket] = k
        return k


@pytest.fixture
def stage(monkeypatch):
    return Stage(monkeypatch)


@pytest.fixture
def proven(monkeypatch):
    monkeypatch.setattr(session, 'LIVE_PROVEN', {('board', (11, 0, 0)): set(session.LIVE_NEEDS)})


@pytest.fixture
def run(capsys, monkeypatch, stage, root):
    def run(program=VALUE, *args, at=root):
        monkeypatch.setattr(sys, 'stdin', io.StringIO(program))
        how = () if '--changes' in args else ('--script', '-')
        code = main(['edit', str(at), *how, *args, '--json'])
        r = json.loads(capsys.readouterr().out)
        if 'error' not in r:
            assert code == (0 if r['status'] in T.OK else 1) and r['status'] in T.STATUSES
        return r
    return run


@pytest.fixture
def apply(run, root, tmp_path):
    """apply(a preview, **what is different in it): `kh edit --changes` with that file."""
    def apply(seen, at=root, **change):
        path = tmp_path / 'edit.json'
        path.write_text(json.dumps({**seen, **change}))
        return run('', '--changes', str(path), at=at)
    return apply


# ------------------------------------------------------------------ the way through
def test_preview_review_apply(run, apply, root, tmp_path):
    ran = tmp_path / 'ran'
    program = f'open({str(ran)!r}, "a").write("x")\n{VALUE}'
    seen = run(program, '--dry-run')
    assert (seen['status'], seen['mode']) == ('preview', 'headless') and tree(root) == FILES
    assert seen['checks']['result'] == 'pass' and ran.read_text() == 'x'
    done = apply(seen)
    assert done['status'] == 'applied' and done['changes'] == seen['changes']
    assert tree(root) == CHANGED and ran.read_text() == 'x'             # not run again
    assert os.listdir(root.parent) == ['demo']                          # no journal left
    again = apply(seen)
    assert again['status'] == 'stale_input' and again['changes'] == []
    assert run(VALUE)['status'] == 'unchanged'


def test_a_change_set_is_what_it_says(run, apply, root):
    seen = run(TEXT, '--dry-run')
    assert 'ended as a preview' in apply(seen, status='validation_failed')['message']
    renamed = [dict(seen['changes'][0], name='something harmless')]
    assert 'does not describe' in apply(seen, changes=renamed)['message']
    assert apply(seen, mode='live')['status'] == 'stale_input'
    assert apply(seen, changes=[dict(seen['changes'][0], extra=1)])['error']
    assert tree(root) == FILES
    (root / 'demo.kicad_pro').write_text('{"a": 1}')        # a file the change does not touch
    assert apply(seen)['status'] == 'stale_input'


def test_a_change_set_reaches_no_other_file(run, apply, root):
    seen = run(TEXT, '--dry-run')
    write(root.parent, {'other.kicad_pcb': PCB})
    for name in ('../other.kicad_pcb', str(root.parent / 'other.kicad_pcb'), 'demo.kicad_pro'):
        r = apply(seen, changes=[dict(seen['changes'][0], document=name)])
        assert r['status'] == 'stale_input' and 'not in the project' in r['blockers'][0]['message']
    assert tree(root) == FILES and (root.parent / 'other.kicad_pcb').read_text() == PCB


ADDED = '''
def edit(ctx):
    c = ctx.sch.add_symbol('parts:CAP', beside='U1', value='100n', footprint='parts:C_A',
                           fields={'Rating': '16 V'})
    ctx.sch.connect(f'{c.ref}.1', 'U1.3')
'''


def test_a_reviewed_edit_is_held_to_its_connections(run, apply, kit, stage):
    """What ctx.sch was asked for is in the change set, and KiCad's netlist is compared with it
    when that is made too."""
    wired = [True]

    def nets(p):
        added = '"C1"' in Path(p.schematic).read_text()
        return checks.Evidence(ran=['erc', 'netlist'], nets={
            '/VIN': [('U1', '3', ''), *([('C1', '1', '')] if added and wired[0] else [])],
            **({'x': [('C1', '2', '')]} if added else {}),
            **({'y': [('C1', '1', '')]} if added and not wired[0] else {})})
    stage.evidence = nets
    before = files(kit)
    seen = run(ADDED, '--dry-run', at=kit)
    assert seen['status'] == 'preview', seen['blockers']
    assert seen['checks']['connections'] == dict(joins=[[['C1', '1'], ['U1', '3']]], whole=True)
    wired[0] = False
    r = apply(seen, at=kit)
    assert r['status'] == 'validation_failed' and files(kit) == before
    assert [(b['kind'], b['message']) for b in r['blockers']] == [
        ('connection', 'KiCad does not connect C1.1 and U1.3')]
    wired[0] = True
    assert 'checks.connections' in apply(seen, at=kit, checks={})['message']
    done = apply(seen, at=kit)
    assert done['status'] == 'applied' and done['checks'] == seen['checks']


@pytest.mark.parametrize('body, status, message', [
    ('raise ValueError("no")', 'failed', 'no (script line 2)'),
    ('raise KeyboardInterrupt', 'failed', 'interrupted'),
    ('ctx.footprint("R9")', 'failed', '0 footprints R9'),
    ('ctx.tree(ctx.board)[1][1] = 1', 'rejected', 'version changed'),
    ('open(ctx.path("demo.kicad_pro"), "w").write("{ }")', 'rejected', 'demo.kicad_pro'),
    ('open(ctx.path("new.md"), "w").write("x")', 'rejected', 'new.md'),
    ('pass', 'unchanged', None)])
def test_a_script_that_changes_nothing_it_may(run, root, body, status, message):
    r = run(f'def edit(ctx):\n    {body}\n')
    assert r['status'] == status and r['changes'] == [] and tree(root) == FILES
    assert message is None or message in r['blockers'][0]['message']


def test_calls_that_can_not_be_made(run, root, tmp_path):
    assert run('x = 1')['error'] == run('')['error'] == 'ProgramError'
    assert run(VALUE, at=tmp_path / 'none')['error'] == 'FileNotFoundError'
    assert run(VALUE, '--mode', 'live')['status'] == 'rejected'
    (root / 'kicad-harness.toml').write_text('[project]\nname = "demo"\n')
    assert 'schema_version = 1' in run(VALUE)['message']
    (root / 'kicad-harness.toml').write_text(TOML)
    (root / 'demo.kicad_pcb').write_text(PCB[:-10])
    assert run(VALUE)['status'] == 'rejected'


def test_a_script_may_write_the_staged_sheet(run, root):
    r = run('def edit(ctx):\n    p = ctx.path(ctx.sheets[0])\n    t = open(p).read()\n'
            '    open(p, "w").write(t.replace("10k", "11k").replace("\\t", " "))\n'
            '    ctx.footprint("R1").set("Value", "11k")\n')
    assert r['status'] == 'applied' and tree(root) == CHANGED       # its formatting is not taken


# ------------------------------------------------------------------ the comparison
def seen(kind, *ids, check='drc', **kw):
    return checks.Violation(check, kind, items=tuple((i, 1.0, 2.0) for i in ids), **kw)


def test_equal_counts_prove_nothing():
    report = rules.Report('x', [])
    look = lambda *v, missing=None: (checks.Evidence(
        ran=['drc', 'connectivity'], violations=list(v), missing=missing or {}), report)
    old = look(seen('clearance', 'a'), seen('silk', 'b'))
    assert gates.regressions(old, old) == []
    assert gates.regressions(old, look(seen('silk', 'b', message='elsewise'))) == []   # one fixed
    moved = checks.Violation('drc', 'clearance', items=(('a', 1.0, 2.5),))
    for new in (seen('clearance', 'c'), moved, seen('silk', 'a')):      # still two of them
        found = gates.regressions(old, look(new, seen('silk', 'b')))
        assert [b.kind for b in found] == ['violation']
    twice = gates.regressions(old, look(*old[0].violations, seen('silk', 'b')))
    assert len(twice) == 1                                              # a second of the same


def test_open_connections_of_a_touched_net():
    gap = seen('unconnected_items', 'a', 'b', check='connectivity')
    view = checks.Evidence(ran=['connectivity'], violations=[gap]), rules.Report('x', [])
    nets = dict(a='/A', b='/A')
    assert gates.regressions(view, view, ['/B'], nets) == []
    assert [b.kind for b in gates.regressions(view, view, ['/A'], nets)] == ['connection']


def test_rule_errors_and_lost_coverage():
    def report(*findings, status='ran'):
        r = rules.Report('x', [], [rules.Finding('L2', *f) for f in findings])
        r.coverage = [dict(rule='L2', checker='c', status=status, reason='no tool', needs='tool')]
        return checks.Evidence(ran=['drc'], violations=[seen('clearance', 'a')]), r
    old = report(('error', 'C1: 3.2 mm', 'C1'))
    assert gates.regressions(old, old) == []
    assert gates.regressions(old, report(('error', 'clearance: 0.1 mm', ''))) == []   # DRC's
    assert gates.regressions(old, report(('warning', 'C2: 3 mm', 'C2'))) == []
    assert [b.kind for b in gates.regressions(old, report(('error', 'C2: 3 mm', 'C2')))] == ['rule']
    # a stage's work yet to do is for its gate and for a new board, not for an edit
    todo = report(('error', '2 lines of tracks with bends to spare', '', False, True))
    assert gates.regressions(old, todo) == []
    assert 'rule' in [b.kind for b in gates.shortfalls(*todo)]
    assert [b.kind for b in gates.regressions(old, report(status='missing'))] == ['evidence']
    assert gates.regressions(report(status='missing'), report(status='missing')) == []


def test_a_requirement_that_loses_its_part():
    """L2 was not covered in full before either: that hides nothing the edit takes from it."""
    def look(*unmet):
        r = rules.Report('x', [])
        r.intent = dict(matched=[dict(name=n, where='intent.groups "a"') for n in ('C1', 'C2', 'C3')
                                 if n not in unmet])
        r.coverage = [dict(rule='L2', checker='intent', status='missing', needs='intent',
                           reason=f'{n} (intent.groups "a") is missing: not on the board')
                      for n in unmet]
        return checks.Evidence(), r
    assert gates.regressions(look('C1'), look('C1')) == []
    found, = gates.regressions(look('C1'), look('C1', 'C2'))
    assert (found.kind, found.rule) == ('evidence', 'L2') and 'C2 (' in found.message


def test_uuids_that_kicad_makes_up_are_no_new_finding(root):
    """A pin or pad without one in its file gets another at each run: it is told by its place, and
    an open net of it by KiCad's words."""
    def look():
        item = lambda uuid, x: dict(uuid=uuid, pos=dict(x=x, y=2), description='Pad 1 [/A] of R1')
        found = dict(type='fault', severity='error', items=[item('p1', 1), item(str(uuid4()), 3)])
        report = dict(violations=[found], unconnected_items=[dict(found, items=[
            item(str(uuid4()), 1)])], schematic_parity=[])
        return checks.evidence(SimpleNamespace(
            p=load_project(root), erc=dict(sheets=[found | dict(path='/', violations=[found])]),
            nets={}, drc=report, board_tree=parse(PCB))), rules.Report('x', [])
    old, new = look(), look()
    assert old[0].violations == new[0].violations and not old[0].missing
    assert {i[0] for v in old[0].violations for i in v.items} == {'p1', ''}
    assert gates.regressions(old, new) == [] == gates.regressions(old, new, ['/B'], {'p1': '/A'})
    assert [b.kind for b in gates.regressions(old, new, ['/A'], {'p1': '/A'})] == ['connection']


def test_a_new_board_has_no_faults_to_keep():
    clean = checks.Evidence(ran=list(ALL)), rules.Report('x', [])
    assert gates.shortfalls(*clean) == []
    for v in (seen('unconnected_items', 'a', check='connectivity'), seen('clearance', 'a'),
              seen('mismatch', 'a', check='parity', severity='warning')):
        assert gates.shortfalls(checks.Evidence(ran=list(ALL), violations=[v]), clean[1])
    assert not gates.shortfalls(checks.Evidence(
        ran=list(ALL), violations=[seen('silk', 'a', severity='warning')]), clean[1])
    for check in ALL:
        found, = gates.shortfalls(checks.Evidence(ran=[c for c in ALL if c != check]), clean[1])
        assert found.kind == 'evidence' and check in found.message


def test_validation_failures_write_nothing(run, root, stage):
    r = run("def edit(ctx):\n    ctx.footprint('R1').set('Value', '11k')\n")
    assert r['status'] == 'validation_failed' and [b['kind'] for b in r['blockers']] == [
        'violation'] and r['checks']['result'] == 'fail' and r['changes']

    def lacks(p):
        e = judged(p)
        if '11k' in Path(p.board).read_text():
            e.ran.remove('drc')
            e.missing['drc'] = 'KiCad DRC failed'
        return e
    stage.evidence = lacks                                   # the check is lost on the way
    r = run(VALUE)
    assert r['status'] == 'validation_failed' and 'drc did not run' in r['blockers'][0]['message']
    stage.evidence = judged
    stage.reads = lambda text: text.replace('"11k"', '"11k0"')       # KiCad makes another of it
    assert {b['kind'] for b in run(VALUE)['blockers']} == {'lost'}
    stage.reads = lambda text: text.replace('(width 0.2)', '(width 0.3)') if '11k' in text else text
    assert {b['kind'] for b in run(VALUE)['blockers']} == {'unrequested'}
    assert tree(root) == FILES


def test_uuids_that_kicad_makes_up_are_no_change(run, stage):
    """KiCad gives a pin that a sheet leaves out a new UUID each time it opens the file."""
    stage.reads = lambda text: text.replace(
        '(uuid "y1")', f'(uuid "y1") (pin "9" (uuid "{uuid4()}"))')
    assert run(VALUE)['status'] == 'applied'


def test_connections_are_what_was_asked_for():
    def nets(**named):
        return {n: [(*p.split('.'), '') for p in pins.split()] for n, pins in named.items()}

    def said(new, joins=((('C1', '1'), ('U1', '3')),), whole=True):
        return [b['message'] for b in T.connectivity(old, new, joins, whole)]
    old = nets(VIN='U1.3 R1.1', GND='U1.1', auto='R2.1')
    good = dict(VIN='U1.3 R1.1 C1.1', GND='U1.1', other='R2.1', x='C1.2')
    assert said(nets(**good)) == [] == said(nets(**good), joins=())
    assert said(nets(**{**good, 'VIN': 'U1.3 R1.1', 'x': 'C1.2 C1.1'})) == [
        'KiCad does not connect C1.1 and U1.3']
    short = nets(VIN='U1.3 R1.1 C1.1 U1.1', other='R2.1', x='C1.2')
    assert said(short) == ['the edit joins C1.1 and U1.1']
    assert said(short, whole=False) == []                 # the program drew more, itself
    assert said(nets(**{**good, 'VIN': 'U1.3 C1.1', 'y': 'R1.1'})) == [
        'the edit parts C1.1 and R1.1']
    assert said(nets(VIN='U1.3 R1.1', GND='U1.1 R2.1'), joins=()) == [
        'the edit joins R2.1 and U1.1']


NAMED = "def edit(ctx):\n    ctx.library.update('parts:RES', " \
    f"{two_pins('RES', 'R', ('A', 'B'))!r}, scope='all')\n"


def test_a_library_is_written_with_the_sheets_that_copy_it(run, apply, kit, stage, crash):
    stage.evidence = lambda p: checks.Evidence(ran=['erc', 'netlist'])
    before = files(kit)
    seen = run(NAMED, '--dry-run', at=kit)
    assert seen['status'] == 'preview' and files(kit) == before, seen
    assert len(seen['changes']) == 4 and all(len(c['instances']) in (1, 2, 4)
                                             for c in seen['changes'])
    footprint = kit / 'library/parts.pretty/C_B.kicad_mod'    # another file of the libraries
    text = footprint.read_text()
    footprint.write_text(text.replace('smd', 'smd '))
    assert apply(seen, at=kit)['status'] == 'stale_input'
    footprint.write_text(text)
    crash(2, lambda: apply(seen, at=kit))
    assert files(kit) != before
    settled(run, kit)
    assert files(kit) == before
    done = apply(seen, at=kit)
    assert done['status'] == 'applied' and done['changes'] == seen['changes']
    assert {f for f, x in files(kit).items() if x != before[f]} == {
        c['document'] for c in seen['changes']}


def test_a_library_is_written_through_ctx_alone(run, kit):
    before = files(kit)
    r = run('def edit(ctx):\n    with open(ctx.path("library/parts.kicad_sym"), "a") as f:\n'
            '        f.write(" ")\n', at=kit)
    assert r['status'] == 'rejected' and 'ctx.library' in r['blockers'][0]['message']
    assert files(kit) == before


def test_partial_coverage_is_no_pass(run, stage):
    def report(p):
        r = rules.Report(p.root, [])
        r.coverage = [dict(rule='L2', checker='intent', status='missing', reason='undeclared',
                           needs='intent')]
        return r
    stage.report = report
    r = run(VALUE)
    assert r['status'] == 'applied' and r['checks']['result'] == 'partial'
    assert r['checks']['coverage']['missing'][0]['reason'] == 'undeclared'


def test_a_test_turned_off_is_no_pass(run, stage):
    def off(*keys):
        def look(p):
            e = judged(p)
            e.disabled = list(keys)
            return e
        return look
    stage.evidence = off('missing_courtyard')                       # KiCad's own default
    c = run(VALUE, '--dry-run')['checks']
    assert c['result'] == 'pass' and c['coverage']['disabled'] == ['missing_courtyard']
    stage.evidence = off('clearance', 'pin_to_pin', 'missing_courtyard')
    c = run(VALUE, '--dry-run')['checks']
    assert c['result'] == 'partial' and [(x['rule'], x['checker']) for x in
                                         c['coverage']['missing']] == [
        ('ERC', 'pin_to_pin'), ('DRC', 'clearance')]


def test_a_failed_zone_fill(run, root, stage, monkeypatch):
    zone = '\t(zone (net "/A") (layer "F.Cu") (uuid "z1") (filled_polygon (pts (xy 0 0))))\n)\n'
    (root / 'demo.kicad_pcb').write_text(PCB[:-2] + zone)
    before, native = tree(root), ipc.native_text
    wider = 'from kicad_harness.sexpr import find\ndef edit(ctx):\n' \
            '    find(ctx.item("s1").node, "width")[1] = 0.3\n'

    def text(path, cli, refill=False):
        if refill:
            raise RuntimeError('KiCad IPC call failed: busy')
        return native(path, cli)
    monkeypatch.setattr(ipc, 'native_text', text)
    r = run(wider)
    assert r['status'] == 'validation_failed' and 'busy' in r['blockers'][0]['message']
    assert tree(root) == before
    monkeypatch.setattr(ipc, 'native_text', lambda path, cli, refill=False: native(
        path, cli).replace('(xy 0 0)', '(xy 0 1)') if refill else native(path, cli))
    r = run(wider)
    assert r['status'] == 'applied' and [z['uuid'] for z in r['checks']['refilled']] == ['z1']
    assert (root / 'demo.kicad_pcb').read_text() == before['demo.kicad_pcb'].replace(
        '(width 0.2)', '(width 0.3)').replace('(xy 0 0)', '(xy 0 1)')


# ------------------------------------------------------------------ writing, and taking back
def order(run, root):
    return list(dict.fromkeys(c['document'] for c in run(VALUE, '--dry-run')['changes']))


def settled(run, root):
    """The files after the next edit, one of nothing: it takes back what was cut short, and says
    so."""
    r = run(NOTHING, at=root)
    assert r['status'] == 'unchanged' and 'took back' in r['recovery']['notes'][0]
    return tree(root)


def test_the_second_write_fails(run, root, monkeypatch):
    calls = []

    def full(journal, source, path):
        calls.append(path)
        if len(calls) == 2:
            raise OSError('disk full')
    wrap(monkeypatch, T.Journal, '_place', before=full)
    r = run(VALUE)
    assert r['status'] == 'failed' and 'disk full' in r['blockers'][0]['message']
    assert tree(root) == FILES and os.listdir(root.parent) == ['demo']
    assert len(calls) == 4                                  # two written or tried, two put back


def test_a_failure_that_can_not_be_taken_back_at_once(run, root, monkeypatch):
    """The disk stays full: it is said, and the next edit does it."""
    calls = []

    def full(journal, source, path):
        calls.append(path)
        if len(calls) > 1:
            raise OSError('disk full')
    with monkeypatch.context() as patch:
        wrap(patch, T.Journal, '_place', before=full)
        r = run(VALUE)
    assert r['status'] == 'recovery_required' and r['recovery']['steps'] and tree(root) != FILES
    assert Path(r['recovery']['journal'], 'originals').is_dir()
    assert settled(run, root) == FILES


@pytest.mark.parametrize('error', [KeyboardInterrupt(), OSError('busy')])
def test_cut_short_when_it_was_done(run, root, monkeypatch, error):
    with monkeypatch.context() as patch:
        patch.setattr(T.Journal, 'discard', failing(error))
        r = run(VALUE)
    assert r['status'] == 'applied' and tree(root) == CHANGED
    r = run(VALUE)
    assert r['status'] == 'unchanged' and 'found complete' in r['recovery']['notes'][0]
    assert os.listdir(root.parent) == ['demo']


@pytest.mark.parametrize('nth', [1, 2])
def test_a_file_saved_just_before_it_is_replaced(run, root, monkeypatch, nth):
    """Theirs is kept, and what was already written goes back."""
    name = order(run, root)[nth - 1]
    theirs = FILES[name].replace('10k', '47k')

    def late(journal, row):
        if row['path'] == name:
            (root / name).write_text(theirs)
    wrap(monkeypatch, T.Journal, 'put', before=late)
    r = run(VALUE)
    assert r['status'] == 'stale_input' and tree(root) == {**FILES, name: theirs}
    assert os.listdir(root.parent) == ['demo']


def test_a_file_that_appears_in_the_gap(run, root, monkeypatch):
    first, _ = order(run, root)
    theirs = 'saved right now'

    def late(src, dst):
        if str(dst).endswith(first) and not (root / first).exists():
            (root / first).write_text(theirs)
    wrap(monkeypatch, workspace, '_add', before=late)
    r = run(VALUE)
    assert r['status'] == 'stale_input' and tree(root) == {**FILES, first: theirs}


def test_a_file_saved_after_it_was_written(run, root, monkeypatch):
    """It can't be put back without losing their version: both stay, and the steps say how to go
    on.  Following them, the next edit starts."""
    first, second = order(run, root)
    theirs = CHANGED[first].replace('11k', '47k')

    def late(journal, row):
        if row['path'] == second:
            (root / first).write_text(theirs)
    with monkeypatch.context() as patch:
        wrap(patch, T.Journal, 'put', after=late)
        r = run(VALUE)
    assert r['status'] == 'recovery_required' and tree(root) == {**FILES, first: theirs}
    journal = Path(r['recovery']['journal'])
    assert (journal / 'originals' / first).read_text() == FILES[first]
    assert (journal / 'candidates' / first).read_text() == CHANGED[first]
    again = run(VALUE)                                      # blocked until it is settled
    assert again['status'] == 'recovery_required' and again['recovery']['journal'] == str(journal)
    copy = next(x for x in again['recovery']['steps'] if 'cp -p' in x)
    subprocess.run(copy[copy.index('cp -p'):].split('. ')[0], shell=True, check=True)
    r = run(VALUE)
    assert r['status'] == 'applied' and tree(root) == CHANGED and not journal.exists()


class Crash(BaseException):
    """The process is gone: nothing after this line runs."""


@pytest.fixture
def crash(run, monkeypatch):
    """crash(at): an edit that stops dead after that many files, its journal left as it is.
    `inside`: with the next file moved out, and nothing in its place yet."""
    def crash(at, edit=run, inside=False):
        done = []

        def before(journal, row):
            if inside and len(done) == at:
                patch.setattr(journal, '_place', failing(Crash))

        def after(journal, row):
            done.append(row)
            if len(done) == at and not inside:
                raise Crash
        with monkeypatch.context() as patch, pytest.raises(Crash):
            wrap(patch, T.Journal, 'put', before, after)
            for name in ('take_back', 'discard'):
                patch.setattr(T.Journal, name, lambda self: None)
            edit()
    return crash


@pytest.mark.parametrize('at, inside', [(1, False), (0, True), (1, True)])
def test_a_crash_is_taken_back_by_the_next_edit(run, root, crash, at, inside):
    crash(at, inside=inside)
    half = tree(root)
    assert half != FILES
    r = run(VALUE, '--dry-run')
    assert r['status'] == 'recovery_required' and r['recovery']['steps'] and tree(root) == half
    lock = root / '~demo.kicad_pcb.lck'                     # and not under an open editor
    lock.write_text('')
    assert run(VALUE)['status'] == 'needs_close'
    lock.unlink()
    assert tree(root) == half
    assert settled(run, root) == FILES and os.listdir(root.parent) == ['demo']


def test_a_crash_after_the_last_file(run, root, crash):
    crash(2)
    r = run(VALUE)
    assert r['status'] == 'unchanged' and 'found complete' in r['recovery']['notes'][0]
    assert tree(root) == CHANGED


def test_a_crash_and_then_the_users_own_save(run, root, crash):
    crash(1)
    first = next(f for f in FILES if tree(root)[f] != FILES[f])
    (root / first).write_text('theirs')
    r = run(VALUE)
    assert r['status'] == 'recovery_required' and tree(root)[first] == 'theirs'


def test_a_journal_that_can_not_be_trusted(run, root, crash):
    crash(1)
    half, journal = tree(root), T.journals(root)[0]
    record = Path(journal, workspace.JOURNAL)
    good = record.read_text()
    for bad in ('{', good.replace('"demo.kicad_', '"../demo.kicad_'), '{"files": []}'):
        record.write_text(bad)
        r = run(VALUE)
        assert r['status'] == 'recovery_required' and 'damaged' in r['blockers'][0]['message']
        assert tree(root) == half
    record.write_text(good)
    copy = shutil.copytree(journal, root.parent / '.kh-edit-copy')      # not made here
    assert T.journals(root) == [journal]
    other = write(root.parent / 'other' / 'demo', FILES)
    assert run(VALUE, at=other)['status'] == 'applied' and copy.exists()   # nobody else's


@pytest.mark.parametrize('name, theirs', [
    ('demo.kicad_pro', '{"board": {}}'), ('demo.kicad_dru', '(version 1)'),
    ('kicad-harness.toml', TOML + '[intent]\nzones = []\n'),
    ('fp-lib-table', '(fp_lib_table)'), ('demo.kicad_pcb', PCB.replace('10k', '47k'))])
@pytest.mark.parametrize('dry', [True, False])
def test_a_source_saved_while_the_checks_ran(run, root, stage, monkeypatch, name, theirs, dry):
    """Any of them, also one that the edit does not write: a dry run says so as well."""
    wrap(monkeypatch, stage, 'evidence', before=lambda p: (root / name).write_text(theirs))
    r = run(VALUE, *['--dry-run'] * dry)
    assert r['status'] == 'stale_input' and name in r['blockers'][0]['message']
    assert r['changes'] == [] and tree(root) == {**FILES, name: theirs}


def test_a_program_that_writes_to_the_project_itself(run, root):
    r = run(f'def edit(ctx):\n    ctx.set("R1", "Value", "11k")\n'
            f'    open({str(root / "demo.kicad_dru")!r}, "w").write("x")\n')
    assert r['status'] == 'stale_input' and tree(root) == {**FILES, 'demo.kicad_dru': 'x'}


@pytest.mark.parametrize('when', ['put', 'verify'])
def test_another_file_saved_while_the_edit_is_written(run, root, monkeypatch, when):
    """The edit was not checked with it: all is taken back, and theirs stays."""
    pro, theirs = root / 'demo.kicad_pro', '{"theirs": 1}'
    wrap(monkeypatch, T.Journal, when, after=lambda *_: pro.write_text(theirs))
    r = run(VALUE)
    assert r['status'] == 'stale_input' and 'demo.kicad_pro' in r['blockers'][0]['message']
    assert tree(root) == {**FILES, 'demo.kicad_pro': theirs}
    assert os.listdir(root.parent) == ['demo']


def test_opened_while_the_edit_is_written(run, root, monkeypatch):
    """It is applied, and the user is told not to save what that editor may still hold."""
    lock = root / '~demo.kicad_pcb.lck'
    wrap(monkeypatch, T.Journal, 'verify', after=lambda *_: lock.write_text(''))
    r = run(VALUE)
    assert r['status'] == 'applied' and 'without saving' in r['recovery']['notes'][0]
    lock.unlink()
    assert tree(root) == CHANGED


def test_two_edits_at_once(run, root, monkeypatch):
    """One is writing when the other starts, or begins to while the other's checks run."""
    begun = []

    def begin(*_):
        j = T.Journal.make(os.path.realpath(root))
        j.stage('demo.kicad_pcb', inputs.content_hash(root / 'demo.kicad_pcb'), PCB)
        j.save()
        begun.append(j)
    for start in (begin, lambda: wrap(monkeypatch, T, 'validate', before=begin)):
        start()
        r = run(VALUE)
        assert r['status'] == 'failed' and tree(root) == FILES, r
        assert 'another kh edit is writing' in r['blockers'][0]['message']
        begun.pop().discard()


def test_complete_only_when_it_is_read_back(run, root, crash, stage):
    crash(2)                                                 # all are written, none read back
    assert tree(root) == CHANGED
    stage.reads = lambda text: text.replace('11k', '11k ')           # another KiCad, say
    assert settled(run, root) == FILES


def test_complete_only_as_the_whole_project_was_checked(run, root, crash):
    crash(2)
    (root / 'demo.kicad_dru').write_text('theirs')
    assert settled(run, root) == {**FILES, 'demo.kicad_dru': 'theirs'}


def test_a_take_back_that_is_cut_short(run, root, monkeypatch):
    """Interrupted once it was called complete, and killed after one file went back: the journal
    does not pass for complete."""
    done = []

    def interrupted(journal, state=None):
        if state == 'complete':
            raise KeyboardInterrupt

    def one(journal, row):
        if done:
            raise Crash
        done.append(row)
    with monkeypatch.context() as patch, pytest.raises(Crash):
        wrap(patch, T.Journal, 'save', after=interrupted)
        wrap(patch, T.Journal, '_restore', before=one)
        run(VALUE)
    assert tree(root) not in (FILES, CHANGED) and T.pending(root)
    assert settled(run, root) == FILES


def cut(root, crash):
    """A crash with the first file moved out and nothing in its place.  Returns (it, the
    journal)."""
    crash(0, inside=True)
    name, = FILES.keys() - tree(root).keys()
    return name, Path(T.pending(root)[0])


def test_a_file_that_was_written_in_part(run, root, crash):
    """Where there are no hard links a file is copied: a piece of the edit's is the edit's, and a
    piece of anything else is not."""
    name, journal = cut(root, crash)
    whole = (journal / 'candidates' / name).read_text()
    (root / name).write_text(whole[:200])
    assert settled(run, root) == FILES
    name, journal = cut(root, crash)
    (root / name).write_text(whole[:200] + '; theirs')
    lock = root / f'~{name}.lck'               # found though the hierarchy can't be read
    lock.write_text('')
    assert run(VALUE)['status'] == 'needs_close'
    lock.unlink()
    for at in (root, root / name):
        r = run(VALUE, at=at)
        assert r['status'] == 'recovery_required' and (root / name).read_text().endswith('theirs')


def test_without_hard_links(run, root, monkeypatch):
    monkeypatch.setattr(os, 'link', failing(OSError('not supported')))
    assert run(VALUE)['status'] == 'applied' and tree(root) == CHANGED


def test_their_version_survives_a_take_back_cut_short(run, root, crash):
    """Moved out to look at it, and killed before it was put back."""
    crash(1)
    name = next(f for f in FILES if tree(root)[f] != FILES[f])
    out = Path(T.pending(root)[0], 'withdrawn', name)
    out.parent.mkdir(exist_ok=True)
    (root / name).rename(out)
    out.write_text('theirs')
    r = run(VALUE)
    assert r['status'] == 'recovery_required' and (root / name).read_text() == 'theirs'


def test_a_journal_without_the_file_from_before(run, root, crash):
    name, journal = cut(root, crash)
    (journal / 'displaced' / name).unlink()
    (journal / 'originals' / name).write_text('')
    r = run(VALUE)
    assert r['status'] == 'recovery_required' and 'no sound copy' in r['blockers'][0]['message']
    assert 'backup' in r['recovery']['steps'][0] and journal.exists()
    (root / name).write_text(FILES[name])                             # as the step says
    assert run(VALUE)['status'] == 'applied' and tree(root) == CHANGED


def test_the_file_named_is_the_one_moved_out(run, root, crash):
    name, _ = cut(root, crash)
    r = run(NOTHING, at=root / name)
    assert r['status'] == 'unchanged' and tree(root) == FILES, r


def test_a_blocked_recovery_says_what_to_do(run, root, crash):
    """The step is a command that settles it; an open editor is closed first."""
    _, journal = cut(root, crash)
    step = run(VALUE, '--dry-run')['recovery']['steps'][0].split('  #')[0]
    lock = root / '~demo.kicad_pcb.lck'
    lock.write_text('')
    r = run(VALUE)
    assert r['status'] == 'needs_close' and r['recovery']['journal'] == str(journal)
    assert r['recovery']['steps'][1].startswith(step)
    lock.unlink()
    program, _, command = step.partition(' | ')
    assert command == f'kh edit {os.path.realpath(root)} --script -'
    source = subprocess.run(program, shell=True, capture_output=True, text=True, check=True).stdout
    assert run(source)['status'] == 'unchanged' and tree(root) == FILES


def test_a_recovery_is_told_also_when_the_program_is_no_program(root, crash, monkeypatch, capsys):
    cut(root, crash)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('x = 1'))
    assert main(['edit', str(root), '--script', '-', '--json']) == 2
    out, err = capsys.readouterr()
    assert json.loads(out)['error'] == 'ProgramError' and 'took back' in err
    assert tree(root) == FILES


def test_the_reopened_files_are_the_checked_ones(run, root, monkeypatch):
    native = ipc.native_text
    monkeypatch.setattr(ipc, 'native_text', lambda path, cli, refill=False: native(path, cli)
                        + ('x' if str(path).startswith(str(root)) else ''))
    r = run(VALUE)
    assert r['status'] == 'failed' and 'otherwise' in r['blockers'][0]['message']
    assert tree(root) == FILES


def test_a_linked_file_is_not_replaced(run, root):
    os.rename(root / 'demo.kicad_pcb', root.parent / 'real.kicad_pcb')
    os.symlink(root.parent / 'real.kicad_pcb', root / 'demo.kicad_pcb')
    r = run(VALUE)
    assert r['status'] == 'rejected' and (root / 'demo.kicad_pcb').is_symlink()


# ------------------------------------------------------------------ who has it open
@pytest.mark.parametrize('sign, kind', [('~demo.kicad_pcb.lck', 'open'),
                                        ('~demo.kicad_sch.lck', 'open'),
                                        ('~demo.kicad_pro.lck', 'open'),
                                        ('_autosave-demo.kicad_pcb', 'unsaved')])
def test_signs_of_an_open_project(run, root, sign, kind):
    (root / sign).write_text('')
    for mode in ('auto', 'headless', 'live'):
        r = run(VALUE, '--mode', mode)
        assert r['status'] == 'needs_close' and r['blockers'][0]['kind'] == kind
        assert r['changes'] == [] and r['blockers'][0]['paths']
    (root / sign).unlink()
    assert run(VALUE)['status'] == 'applied'


def test_an_editor_that_does_not_say(run, root, stage):
    k = stage.open(root)
    k.status = ipc.ApiStatusCode.AS_BUSY
    r = run(VALUE, '--mode', 'headless')
    assert r['status'] == 'needs_close' and r['blockers'][0]['kind'] == 'unclear'
    k.status, k.alive = None, False                          # a socket left by a crash
    assert run(VALUE)['status'] == 'applied'


def test_two_projects_of_similar_names(run, root, stage, proven):
    """demo in another folder, and demo2 beside it: only this project's own board counts."""
    other = write(root.parent / 'copy' / 'demo', FILES)
    write(root, {'demo2.kicad_pro': '{}', 'demo2.kicad_pcb': PCB})
    twin, near = stage.open(other), stage.open(root, 'demo2', '/run/b.sock')
    p = load_project(root)
    assert session.ownership(p).clear
    r = run(VALUE)
    assert (r['status'], r['mode']) == ('applied', 'headless')
    assert '11k' not in twin.text + near.text
    mine = stage.open(root, socket='/run/c.sock')
    r = run(TEXT)
    assert (r['status'], r['mode']) == ('applied', 'live') and 'rev B' in mine.text
    assert 'rev B' not in twin.text + near.text


def test_a_sheet_is_matched_by_its_place(root, stage):
    (root / 'demo.kicad_sch').write_text(SCH[:-2] + '\t(sheet (at 9 9) (uuid "h1") (property '
                                         '"Sheetname" "io") (property "Sheetfile" "io.kicad_sch"))'
                                         '\n)\n')
    (root / 'io.kicad_sch').write_text(SCH.replace('"root"', '"io"'))
    p, k = load_project(root), stage.open(root, kind='sheet')
    for path, there in ((['root', 'h1'], 'io.kicad_sch'), (['root', 'h2'], None),
                        ([], 'demo.kicad_sch')):
        del k.doc.sheet_path.path[:]
        for uuid in path:
            k.doc.sheet_path.path.add(value=uuid)
        own = session.ownership(p)
        assert [os.path.basename(own.document(e)) for e in own.editors] == (
            [there] if there else [])


def test_opened_while_the_checks_ran(run, root, stage, monkeypatch):
    lock = root / '~demo.kicad_pcb.lck'
    wrap(monkeypatch, stage, 'evidence', before=lambda p: lock.write_text(''))
    r = run(VALUE)
    assert r['status'] == 'needs_close' and r['changes'] == []
    lock.unlink()
    assert tree(root) == FILES


# ------------------------------------------------------------------ the open editor
@pytest.fixture
def k(stage, root, proven):
    """The KiCad that has the board open, of a version whose live edits are proven."""
    return stage.open(root)


def widen(k):
    """An edit of the user's own, not saved."""
    k.edit(lambda _: find(k.item('s1'), 'width').__setitem__(1, 0.25))


def test_a_live_edit_is_one_undo(run, root, k):
    widen(k)
    mine = k.text
    r = run(TEXT)
    assert (r['status'], r['mode'], r['recovery']['notes']) == ('applied', 'live', [])
    assert {d['path']: d['source'] for d in r['documents']}['demo.kicad_pcb'] == 'live'
    assert k.text == mine.replace('rev A', 'rev B') and tree(root) == FILES
    assert [c for c in k.calls if 'Commit' in c] == ['BeginCommit', 'EndCommit'] and not k.pending
    k.undo_once()
    assert k.text == mine and len(k.undo) == 1                              # their own edit


def test_live_is_refused_until_proven(run, root, stage):
    k = stage.open(root)
    r = run(TEXT, '--mode', 'live')
    assert r['status'] == 'needs_close' and [b['kind'] for b in r['blockers']] == [
        'open', 'unproven']
    assert '11.0.0' in r['blockers'][1]['message'] and not k.undo
    assert not [c for c in k.calls if 'Commit' in c or 'Items' in c]


@pytest.mark.parametrize('version, proven_ops', [((11, 0, 1), session.LIVE_NEEDS),
                                                 ((11, 0, 0), ('snapshot', 'push', 'drop'))])
def test_proof_is_for_a_version_and_an_operation(root, stage, monkeypatch, version, proven_ops):
    monkeypatch.setattr(session, 'LIVE_PROVEN', {('board', (11, 0, 0)): set(proven_ops)})
    stage.open(root, version=version)
    with pytest.raises(session.NeedsClose, match='not proven'):
        session.open_session(load_project(root))


@pytest.mark.parametrize('program, why', [
    (VALUE, 'sheets are not edited'),
    ('def edit(ctx):\n    ctx.footprint("R1").move(1, 2)\n', 'not one of the changes')])
def test_what_the_editor_is_not_sent(run, k, program, why):
    """Two documents would need a recovery proven for each."""
    r = run(program)
    assert r['status'] == 'needs_close' and why in r['blockers'][0]['message'], r
    assert not k.undo and 'BeginCommit' not in k.calls


def test_a_change_kicad_does_not_keep_apart(run, k, monkeypatch):
    """Found in the rehearsal, not on the user's board."""
    def more(kicad, *_):
        find(kicad.item('s1'), 'width')[1] = 9
    wrap(monkeypatch, FakeKiCad, '_EndCommit', after=more)
    r = run(TEXT)
    assert r['status'] == 'needs_close' and 'rehearsal' in r['blockers'][0]['message']
    assert not k.undo and 'BeginCommit' not in k.calls


@pytest.mark.parametrize('when', ['BeginCommit', 'UpdateItems'])
def test_the_user_edits_meanwhile(run, k, when):
    k.on[when] = lambda: widen(k)
    r = run(TEXT)
    assert r['status'] == 'stale_input' and r['changes'] == [] and not k.pending
    assert '(width 0.25)' in k.text and 'rev B' not in k.text and len(k.undo) == 1
    assert run(TEXT)['status'] == 'applied'                       # from the board as it is now


def test_a_refused_item_drops_the_commit(run, k):
    k.refuse.add('t1')
    before = k.text
    r = run(TEXT)
    assert r['status'] == 'failed' and 'locked' in r['blockers'][0]['message']
    assert k.text == before and not k.pending and not k.undo


def test_cancelled_while_the_commit_is_open(run, k):
    k.on['UpdateItems'] = failing(KeyboardInterrupt)
    before = k.text
    r = run(TEXT)
    assert r['status'] == 'failed' and 'interrupted' in r['blockers'][0]['message']
    assert k.text == before and not k.pending and not k.undo


@pytest.mark.parametrize('lost, status', [('answer', 'applied'), ('request', 'failed')])
def test_a_lost_answer_to_the_push(run, k, lost, status):
    """The board is read again: never a second push, never an undo."""
    before = k.text
    k.lost['EndCommit'] = lost
    r = run(TEXT)
    assert r['status'] == status, r
    assert k.text == (before.replace('rev A', 'rev B') if status == 'applied' else before)
    assert len(k.undo) == (status == 'applied') and not k.pending
    assert k.calls.count('BeginCommit') == 1


def test_a_push_that_is_interrupted_after_it_arrived(run, k, monkeypatch):
    def late(editor, *_):
        if editor.socket:                                    # not in the rehearsal
            raise KeyboardInterrupt
    wrap(monkeypatch, ipc.Editor, 'push', after=late)
    r = run(TEXT)
    assert r['status'] == 'applied' and 'rev B' in k.text and len(k.undo) == 1


@pytest.mark.parametrize('lost', ['answer', 'request'])
def test_a_lost_answer_to_the_begin(run, k, lost):
    """A commit that may be open is cancelled: the user's next edits would go into it."""
    before = k.text
    k.lost['BeginCommit'] = lost
    r = run(TEXT)
    assert r['status'] == 'failed' and r['changes'] == []
    assert k.text == before and not k.pending and not k.undo and 'EndCommit' in k.calls
    assert run(TEXT)['status'] == 'applied'


def test_an_editor_that_does_not_confirm_the_drop(run, k):
    k.refuse.add('t1')
    k.on['EndCommit'] = lambda: setattr(k, 'status', ipc.ApiStatusCode.AS_BUSY)
    r = run(TEXT)
    assert r['status'] == 'recovery_required' and 'does not say' in r['blockers'][0]['message']


def test_an_edit_after_an_uncertain_push_is_kept(run, k, monkeypatch):
    def later(*_):
        if len(k.undo) == 1:
            widen(k)
    k.lost['EndCommit'] = 'answer'
    wrap(monkeypatch, k, '_SaveDocumentToString', before=later)
    r = run(TEXT)
    assert r['status'] == 'applied' and 'rev B' in k.text and '(width 0.25)' in k.text
    assert any('also changed meanwhile' in n and 'width' in n for n in r['recovery']['notes'])


@pytest.mark.parametrize('when', ['UpdateItems', 'EndCommit'])
def test_a_disconnected_editor(run, root, k, when):
    k.on[when] = lambda: setattr(k, 'alive', False)
    r = run(TEXT)
    assert r['status'] == 'recovery_required' and len(r['recovery']['steps']) == 3
    assert tree(root) == FILES


# ------------------------------------------------------------------ sources, capabilities
def test_sources_are_told_by_content(root):
    p = load_project(root)
    before = inputs.sources(p)
    assert {k: v[0] for k, v in before.items()} == {
        'demo.kicad_pcb': 'board', 'demo.kicad_sch': 'sheet', 'demo.kicad_pro': 'project',
        'kicad-harness.toml': 'settings'}
    os.utime(root / 'demo.kicad_pcb', (1, 1))
    assert inputs.sources(p) == before
    write(root, {'fp-lib-table': '(fp_lib_table (lib (name "a")(uri "${KIPRJMOD}/lib/a.pretty")))',
                 'lib/a.pretty/x.kicad_mod': '(footprint "x")', 'lib/a.pretty/.DS_Store': 'x'})
    now = inputs.sources(load_project(root))
    assert now['lib/a.pretty'][0] == 'library'
    (root / 'lib/a.pretty/.DS_Store').write_text('y')
    assert inputs.sources(load_project(root)) == now


@pytest.fixture
def kicad11(monkeypatch):
    monkeypatch.setattr(tools, 'kicad_version', lambda: (11, 0, 0))
    monkeypatch.setattr(tools, 'kicad_command', lambda: ['kicad-cli'])


def test_capabilities_are_by_editor_and_operation(kicad11, monkeypatch):
    monkeypatch.setattr(ipc, 'probe', lambda cli: dict(
        board=dict(snapshot=None, undo='not headless'), sheet=dict(snapshot=None)))
    c = session.capabilities()
    assert c['editors']['board']['headless'] == dict(
        snapshot=dict(ok=True), undo=dict(ok=False, reason='not headless'))
    assert c['edit']['headless'] and not c['edit']['live']
    monkeypatch.setattr(session, 'LIVE_PROVEN', {('board', (11, 0, 0)): set(session.LIVE_NEEDS)})
    assert session.capabilities()['edit']['live']
    monkeypatch.setattr(tools, 'kicad_command', failing(tools.ToolMissing('no kicad-cli')))
    c = session.capabilities()
    assert c['error'] == 'no kicad-cli' and not c['edit']['headless']


def value_and_angle(node, item):
    new_value(node, item)
    find(find(node, 'fp_text'), 'at')[3] = 0


def nothing(node, item):
    """KiCad says that it did, and did not."""


@pytest.mark.parametrize('kind, does, wrong', [
    ('footprint', new_value, {}),
    ('footprint', value_and_angle, {
        'update_footprint': 'ValueError: it changes other parts of the footprint too'}),
    ('footprint', nothing, {'update_footprint': 'KiCad did not do it'}),
    ('gr_text', nothing, dict.fromkeys(('push', 'update'), 'KiCad did not do it'))],
    ids=['all is well', 'more than the value', 'no new value', 'no new text'])
def test_the_probe_says_what_an_update_did(stage, kicad11, monkeypatch, kind, does, wrong):
    """KiCad versions differ in what an update of a footprint does.  Whichever it is, a headless
    server has no undo, and the open editor is not written."""
    monkeypatch.setitem(FakeKiCad.makes, kind, does)
    c = session.capabilities()
    board = c['editors']['board']['headless']
    wrong = {'undo': 'KiCad did not do it', **wrong}
    for op in ('snapshot', 'drop', 'push', 'update', 'undo', 'update_footprint', 'remove'):
        assert board[op] == (dict(ok=False, reason=wrong[op]) if op in wrong else dict(ok=True)), op
    assert c['error'] is None and c['edit'] == dict(
        headless=True, live=False, open_projects='needs_close: save and close first')
    assert not any(x['ok'] for x in c['editors']['board']['live'].values())
