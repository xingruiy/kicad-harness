"""`kh edit` with KiCad 11, on copies of the project that tests/test_build.py makes: routed,
clean, with its own libraries.  A headless KiCad server that has the project's own board open
stands in for the editor: it is a real KiCad with unsaved edits, but it has no undo list, so
nothing here proves the real editor (session.LIVE_PROVEN stays empty)."""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from boards import field, part, read_board, set_field
from test_native_project import INNER, OTHER, ROOT, SHEET, _demo_at, _empty_with, _sheet_with

from kicad_harness import generation, project, rules, session as sessions, tools, transaction
from kicad_harness.cli import main
from kicad_harness.pcb import ipc
from kicad_harness.rules import checks
from kicad_harness.sexpr import exact, find, find_all, parse

pytestmark = pytest.mark.kicad

VALUE = "def edit(ctx):\n    ctx.set('R1', 'Value', '11k')\n"


@pytest.fixture
def root(routed_project, tmp_path):
    return shutil.copytree(routed_project, tmp_path / 'home' / 'demo')


def kh_edit(capsys, monkeypatch, root, program, *args):
    monkeypatch.setattr(sys, 'stdin', io.StringIO(program or ''))
    how = ('--script', '-') if program else ()
    code = main(['edit', str(root), *how, *map(str, args), '--json'])
    out = json.loads(capsys.readouterr().out)
    assert list(out) == ['status', 'mode', 'documents', 'changes', 'checks', 'blockers',
                         'recovery'], out
    assert code == (0 if out['status'] in transaction.OK else 1)
    return out


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob('*')) if p.is_file()}


def value(root, ref='R1'):
    """(the part's value on the board, in the schematic), as KiCad reads the saved files."""
    with ipc._board(root / 'demo.kicad_pcb', tools.kicad_command()) as api:
        on_board = {fp.reference_field.text.value: fp.value_field.text.value
                    for fp in api.get_footprints()}
    return on_board[ref], checks.Context(project.load_project(root)).comps[ref]['value']


# ------------------------------------------------------------------ headless
def test_a_value_is_previewed_reviewed_and_applied(root, tmp_path, capsys, monkeypatch):
    """One change set over two files: checked as a dry run, then made from its JSON alone."""
    before = tree(root)
    seen = kh_edit(capsys, monkeypatch, root, VALUE, '--dry-run')
    assert (seen['status'], seen['mode'], seen['blockers']) == ('preview', 'headless', [])
    assert tree(root) == before                                  # nor a file of KiCad's beside
    assert {(c['op'], c['document'], c['type'], c['name']) for c in seen['changes']} == {
        ('update', 'demo.kicad_sch', 'symbol', 'R1'),
        ('update', 'demo.kicad_pcb', 'footprint', 'R1')}
    assert all([e['path'] for e in c['edits']] == ['property "Value"'] and 'nets' in c
               and '"10k"' in c['edits'][0]['old'] and '"11k"' in c['edits'][0]['new']
               for c in seen['changes'])
    assert {d['path']: d['type'] for d in seen['documents']}.items() >= {
        'demo.kicad_pcb': 'board', 'demo.kicad_sch': 'sheet', 'demo.kicad_pro': 'project',
        'kicad-harness.toml': 'settings', 'fp-lib-table': 'table',
        'library/nested/footprints/parts.pretty': 'library'}.items()
    assert seen['checks']['result'] == 'pass', seen['checks']
    assert {e['check'] for e in seen['checks']['evidence'] if e['status'] == 'ran'} == {
        'erc', 'netlist', 'drc', 'connectivity', 'parity', 'zone_fill'}

    review = tmp_path / 'edit.json'
    review.write_text(json.dumps(seen))
    done = kh_edit(capsys, monkeypatch, root, None, '--changes', review)
    assert done['status'] == 'applied' and done['changes'] == seen['changes']
    after = tree(root)
    assert after.keys() == before.keys() and os.listdir(root.parent) == ['demo']
    for f, old in before.items():                                # not a byte besides the values
        count = f in ('demo.kicad_pcb', 'demo.kicad_sch')
        at = after[f].find(b'"11k"')
        assert after[f] == (old[:at] + b'"11k"' + old[at + 5:] if count else old), f
    assert value(root) == ('11k', '11k')
    report = rules.check(str(root), stages=list(generation.FINAL))
    assert report.ok(), report.text()
    again = kh_edit(capsys, monkeypatch, root, None, '--changes', review)
    assert again['status'] == 'stale_input' and tree(root) == {**tree(root), **after}


def test_a_value_on_the_board_alone_breaks_parity(root, capsys, monkeypatch):
    before = tree(root)
    r = kh_edit(capsys, monkeypatch, root,
                "def edit(ctx):\n    ctx.footprint('R1').set('Value', '11k')\n")
    assert r['status'] == 'validation_failed' and r['checks']['result'] == 'fail'
    assert [b['kind'] for b in r['blockers']] == ['violation']
    assert 'footprint_symbol_mismatch' in r['blockers'][0]['message'] and tree(root) == before


ADDED = '''
def edit(ctx):
    c = ctx.sch.add_symbol('Device:C', beside='U1', value='100n',
                           footprint='parts:C_0805_2012Metric',
                           fields={'Rating': '16 V X7R', 'Package': '0805'})
    ctx.sch.connect(f'{c.ref}.1', 'U1.3')
    ctx.sch.connect(f'{c.ref}.2', 'U1.1')
'''


def test_an_added_part_needs_its_footprint_on_the_board(root, capsys, monkeypatch):
    """Parity holds it back while there is a board; the schematic alone takes it."""
    before = tree(root)
    r = kh_edit(capsys, monkeypatch, root, ADDED)
    assert r['status'] == 'validation_failed' and tree(root) == before
    assert any(b['message'].startswith('parity: missing_footprint') for b in r['blockers'])
    (root / 'demo.kicad_pcb').unlink()
    r = kh_edit(capsys, monkeypatch, root, ADDED)
    assert r['status'] == 'applied', r['blockers']
    nets = checks.Context(project.load_project(root)).nets
    pins = {(ref, pin): net for net, nodes in nets.items() for ref, pin, _ in nodes}
    assert (pins['C3', '1'], pins['C3', '2']) == ('/VIN', '/GND')


WIDER = '''
from kicad_harness.sexpr import find
def edit(ctx):
    seg = max((i for i in ctx.items('segment') if i.name == '/DIV'), key=lambda i: i.uuid)
    find(seg.node, 'width')[1] = 0.3
'''


def test_a_track_is_widened_and_the_zones_filled_again(root, capsys, monkeypatch):
    before = read_board(root / 'demo.kicad_pcb')
    r = kh_edit(capsys, monkeypatch, root, WIDER)
    assert r['status'] == 'applied', r['blockers']
    change, = r['changes']
    assert (change['type'], change['nets']) == ('segment', ['/DIV'])
    assert change['edits'] == [dict(path='width', old='(width 0.25)', new='(width 0.3)')]
    assert r['checks']['nets'] == ['/DIV'] and r['checks']['refilled']
    after = read_board(root / 'demo.kicad_pcb')
    fills = lambda t: [find_all(z, 'filled_polygon') for z in find_all(t, 'zone')]
    assert fills(after) != fills(before) and all(fills(after))
    assert sorted(find(s, 'width')[1] for s in find_all(after, 'segment')).count(0.3) == 1
    drc = checks.Context(project.load_project(root)).drc         # the fills as saved
    assert not drc['violations'] and not drc['unconnected_items']


def test_kicad_saves_what_an_edit_wrote_as_it_is(root, capsys, monkeypatch):
    """The filled zones too: the next save in KiCad shows nothing but the user's own changes."""
    pcb = root / 'demo.kicad_pcb'

    def saved():
        subprocess.run([*tools.kicad_command(), 'pcb', 'upgrade', '--force', str(pcb)],
                       check=True, capture_output=True)
        return pcb.read_text(encoding='utf-8').split('\n')
    saved()
    r = kh_edit(capsys, monkeypatch, root, WIDER)
    assert r['status'] == 'applied' and r['checks']['refilled'], r['blockers']
    written = pcb.read_text(encoding='utf-8').split('\n')
    assert sorted(written) == sorted(saved())                 # KiCad may order the items anew


def test_an_open_connection_stops_the_edit(root, capsys, monkeypatch):
    before = tree(root)
    r = kh_edit(capsys, monkeypatch, root, '''
def edit(ctx):
    ctx.remove(next(i for i in ctx.items('segment') if i.name == '/VIN'))
''')
    assert r['status'] == 'validation_failed' and tree(root) == before
    assert any('unconnected_items' in b['message'] for b in r['blockers'])


def test_faults_at_pins_without_uuids_are_no_new_ones(root, capsys, monkeypatch):
    """KiCad makes up a UUID for each such pin at every run: the fault that was there before the
    edit is told by its place."""
    sch = root / 'demo.kicad_sch'
    sheet = parse(sch.read_text())
    sheet.remove(next(x for x in find_all(sheet, 'label') if x[1] == 'DIV'))      # J1.2 is open
    for symbol in find_all(sheet, 'symbol'):
        symbol[:] = [x for x in symbol if not (isinstance(x, list) and x[:1] == ['pin'])]
    sch.write_text(exact(sheet) + '\n')
    found = [v for v in checks.evidence(checks.Context(project.load_project(root))).violations
             if v.type == 'pin_not_connected']
    assert found and all(i[0] == '' for v in found for i in v.items), found
    r = kh_edit(capsys, monkeypatch, root, VALUE)
    assert r['status'] == 'applied', r['blockers']
    erc = next(e for e in r['checks']['evidence'] if e['check'] == 'erc')
    assert erc['before'] == erc['after'] > 0


def test_a_commit_whose_id_was_lost_is_cancelled(root):
    """KiCad drops a client's commit without its id, and says when there is none."""
    with ipc._board(root / 'demo.kicad_pcb', tools.kicad_command(), project=True) as api:
        editor = ipc.Editor('', 'board', api.document, (), api.client)
        before = editor.text()
        editor.begin()
        text, = [t for t in api.get_text() if getattr(t, 'value', '') == 'demo rev A']
        text.value = 'pending'
        editor._document.update_items([text])
        editor.drop()
        assert editor.text() == before
        with pytest.raises(ipc.EditorRefused) as e:
            editor.drop()
        assert e.value.invalid
        editor.drop(editor.begin())


def test_a_zone_fill_that_fails(root, capsys, monkeypatch):
    before = tree(root)
    monkeypatch.setattr('kipy.board.Board.refill_zones', lambda self: (_ for _ in ()).throw(
        ipc.ApiError('zone fill failed')))
    r = kh_edit(capsys, monkeypatch, root, WIDER)
    assert r['status'] == 'validation_failed' and 'zone fill failed' in r['blockers'][0]['message']
    assert tree(root) == before


def test_a_sheet_in_a_folder_without_a_board(tmp_path, capsys, monkeypatch):
    """Compared with a baseline that has faults of its own; what can't be checked is said."""
    d = tmp_path / 'home' / 'main'
    (d / 'sub').mkdir(parents=True)
    (d / 'main.kicad_sch').write_text(_empty_with(
        ROOT, _sheet_with(SHEET, 'a', 'sub/a.kicad_sch', f'/{ROOT}')))
    (d / 'sub/a.kicad_sch').write_text(_empty_with(
        OTHER, _sheet_with(INNER, 'b', 'b.kicad_sch', f'/{ROOT}/{SHEET}')))
    (d / 'sub/b.kicad_sch').write_text(
        _demo_at(OTHER.replace('4', '5'), f'/{ROOT}/{SHEET}/{INNER}'))
    (d / 'main.kicad_pro').write_text('{}')
    before = tree(d)
    r = kh_edit(capsys, monkeypatch, d, VALUE)
    assert r['status'] == 'applied', r['blockers']
    assert [c['document'] for c in r['changes']] == ['sub/b.kicad_sch']
    doc, = [x for x in r['documents'] if x['path'] == 'sub/b.kicad_sch']
    assert doc['sheets'] == [f'/{ROOT}/{SHEET}/{INNER}']
    assert r['checks']['result'] == 'partial' and r['checks']['coverage']['missing']
    assert {f for f, x in tree(d).items() if before.get(f) != x} == {'sub/b.kicad_sch'}


# ------------------------------------------------------------------ crash and restart
KILLED = '''
import os, signal, sys
from kicad_harness import cli, session, transaction
session.SOCKET_DIRS = ()
put = transaction.Journal.put
def one(self, row):
    put(self, row)
    os.kill(os.getpid(), signal.SIGKILL)
transaction.Journal.put = one
cli.main(['edit', sys.argv[1], '--script', '-', '--json'])
'''


def test_killed_after_the_first_file(root, capsys, monkeypatch):
    before = tree(root)
    p = subprocess.run([sys.executable, '-c', KILLED, str(root)], input=VALUE, text=True,
                       capture_output=True)
    assert p.returncode == -signal.SIGKILL, p.stderr
    half = tree(root)
    assert len([f for f in before if half[f] != before[f]]) == 1
    r = kh_edit(capsys, monkeypatch, root, VALUE, '--dry-run')
    assert r['status'] == 'recovery_required' and r['recovery']['steps'] and tree(root) == half
    r = kh_edit(capsys, monkeypatch, root, 'def edit(ctx):\n    pass\n')
    assert r['status'] == 'unchanged' and 'took back' in r['recovery']['notes'][0]
    assert tree(root) == before and os.listdir(root.parent) == ['demo']
    assert rules.check(str(root), stages=list(generation.FINAL)).ok()
    assert kh_edit(capsys, monkeypatch, root, VALUE)['status'] == 'applied'
    assert value(root) == ('11k', '11k')


# ------------------------------------------------------------------ an open editor
@contextmanager
def opened(root, monkeypatch, name='api'):
    """KiCad with the project's own board open.  Yields (its Board, its process)."""
    folder = tempfile.mkdtemp(prefix='kh', dir='/tmp')            # a socket's path is short
    socket = Path(os.path.realpath(folder)) / f'{name}.sock'
    with open(Path(folder) / 'log', 'w') as log:
        p = subprocess.Popen([*tools.kicad_command(), 'api-server', '--socket', str(socket),
                              str(root / 'demo.kicad_pcb')], stdout=log, stderr=log)
    client = ipc.KiCadClient(f'ipc://{socket}', 'the-user', '', 10000)
    try:
        with open(Path(folder) / 'log') as log:
            api = ipc._ready(client, p, socket, log)
        monkeypatch.setattr(sessions, 'SOCKET_DIRS', (*sessions.SOCKET_DIRS, str(socket.parent)))
        yield api, p
    finally:
        ipc._close(client)
        p.kill()
        p.wait()
        shutil.rmtree(folder)


def user_moves(api, ref, dx):
    """An edit of the user's, not saved."""
    fp, = [f for f in api.get_footprints() if f.reference_field.text.value == ref]
    text = fp.reference_field.text
    text.position = ipc_vector(text.position.x + dx, text.position.y)
    api.update_items([fp])


def ipc_vector(x, y):
    from kipy.geometry import Vector2
    return Vector2.from_xy(x, y)


@pytest.fixture
def behind(root):
    """The project with R1 changed to 11k in the schematic and not yet on the board."""
    sch = root / 'demo.kicad_sch'
    with edit_sheet(sch) as text:
        text[0] = text[0].replace('"10k"', '"11k"', 1)
    return root


@contextmanager
def edit_sheet(path):
    text = [path.read_text()]
    yield text
    path.write_text(text[0])


BOARD_VALUE = "def edit(ctx):\n    ctx.footprint('R1').set('Value', '11k')\n"
TEXT = "def edit(ctx):\n    ctx.items('gr_text')[0].node[1] = 'demo rev B'\n"


@pytest.fixture
def proven(monkeypatch):
    """As if this KiCad's editor had passed: for the protocol alone."""
    monkeypatch.setattr(sessions, 'LIVE_PROVEN', {
        ('board', tools.kicad_version()): set(sessions.LIVE_NEEDS)})


@pytest.fixture
def unchecked(monkeypatch):
    """Without the checks of the two copies, for the tests of what is said to the editor."""
    monkeypatch.setattr(transaction, 'validate', lambda *a: (dict(
        result='pass', coverage=dict(missing=[])), [], {}))


def test_an_open_board_is_not_written(behind, capsys, monkeypatch):
    """Unproven in the editor, and not behind its back either."""
    before = tree(behind)
    with opened(behind, monkeypatch):
        for mode in ('auto', 'live', 'headless'):
            r = kh_edit(capsys, monkeypatch, behind, BOARD_VALUE, '--mode', mode)
            assert r['status'] == 'needs_close' and r['changes'] == []
            assert str(behind / 'demo.kicad_pcb') in {p for b in r['blockers'] for p in b['paths']}
            assert ('unproven' in {b['kind'] for b in r['blockers']}) == (mode != 'headless')
            assert {f: b for f, b in tree(behind).items() if not f.endswith('.lck')} == before
    lock = behind / '~demo.kicad_pro.lck'                         # killed: the lock stays
    assert lock.exists()
    r = kh_edit(capsys, monkeypatch, behind, BOARD_VALUE)
    assert r['status'] == 'needs_close' and str(lock) in r['blockers'][0]['fix']
    lock.unlink()
    assert kh_edit(capsys, monkeypatch, behind, BOARD_VALUE)['status'] == 'applied'


def test_live_and_headless_make_the_same_change(root, tmp_path, proven, capsys, monkeypatch):
    """The user's unsaved edit is in the snapshot and stays; saved and opened again, the board
    has the change the headless edit makes, and that edit."""
    other = shutil.copytree(root, tmp_path / 'other' / 'demo')     # of the same name
    disk = tree(root)
    with opened(root, monkeypatch) as (api, _):
        user_moves(api, 'J1', 100000)
        unsaved = api.get_as_string()
        r = kh_edit(capsys, monkeypatch, root, TEXT, '--mode', 'live')
        assert r['status'] == 'applied', r
        assert r['mode'] == 'live' and 'undo' in r['recovery'] and not r['recovery']['notes']
        assert {d['path']: d['source'] for d in r['documents']}['demo.kicad_pcb'] == 'live'
        assert api.get_as_string() == unsaved.replace('"demo rev A"', '"demo rev B"')
        assert {f: b for f, b in tree(root).items() if not f.endswith('.lck')} == disk
        r2 = kh_edit(capsys, monkeypatch, other, TEXT)              # its namesake is not open
        assert (r2['status'], r2['mode']) == ('applied', 'headless')
        assert r2['changes'] == r['changes']
        api.save()                                                  # as the user does
    (root / '~demo.kicad_pro.lck').unlink(missing_ok=True)
    moved, still = (read_board(d / 'demo.kicad_pcb') for d in (root, other))
    assert [t[1] for t in find_all(moved, 'gr_text')] == [
        t[1] for t in find_all(still, 'gr_text')] == ['demo rev B']
    at = [find(field(part(t, 'J1'), 'Reference'), 'at')[1] for t in (moved, still)]
    assert at[0] == pytest.approx(at[1] + 0.1, abs=1e-6)
    assert rules.check(str(root), stages=['placement', 'routing']).ok()


def test_a_footprint_that_ipc_would_change_further(behind, proven, capsys, monkeypatch):
    """The rehearsal finds it, the open board never sees it.  Which footprints KiCad changes
    further differs between versions, so here more of R1 is changed on the rehearsal's copy."""
    push = ipc.Editor.push

    def further(self, *args):
        push(self, *args)
        if not self.socket:
            user_moves(ipc.Board(self._client, self._specifier), 'R1', 100000)
    monkeypatch.setattr(ipc.Editor, 'push', further)
    with opened(behind, monkeypatch) as (api, _):
        before = api.get_as_string()
        r = kh_edit(capsys, monkeypatch, behind, BOARD_VALUE)
        assert r['status'] == 'needs_close' and r['changes'] == []
        why = r['blockers'][0]['message']
        assert 'rehearsal' in why and 'footprint R1: property "Reference"' in why
        assert api.get_as_string() == before


def test_a_live_value_of_a_turned_footprint(behind, proven, capsys, monkeypatch):
    """KiCad 11.0.0-rc1 swaps the corners of its rectangles too, and a later nightly doesn't:
    the edit is made only where the value alone changes."""
    alone = value_alone_changes(behind / 'demo.kicad_pcb', 'R1', '11k')
    with opened(behind, monkeypatch) as (api, _):
        before = api.get_as_string()
        r = kh_edit(capsys, monkeypatch, behind, BOARD_VALUE)
        after = api.get_as_string()
    if alone:
        assert (r['status'], r['mode']) == ('applied', 'live'), r
        assert parse(after) == with_value(before, 'R1', '11k') != parse(before)
    else:
        assert r['status'] == 'needs_close' and 'rehearsal' in r['blockers'][0]['message'], r
        assert after == before


def on_the_users_board(monkeypatch, name, first):
    """Run `first` before an Editor method, on the open board and not in the rehearsal."""
    call = getattr(ipc.Editor, name)

    def wrapped(self, *args):
        if self.socket:
            first()
        return call(self, *args)
    monkeypatch.setattr(ipc.Editor, name, wrapped)


def test_a_concurrent_edit_stops_a_live_one(root, proven, unchecked, capsys, monkeypatch):
    with opened(root, monkeypatch) as (api, _):
        moves = [100000]
        on_the_users_board(monkeypatch, 'make',
                           lambda: moves and user_moves(api, 'J1', moves.pop()))
        before = api.get_as_string()
        r = kh_edit(capsys, monkeypatch, root, TEXT)
        assert r['status'] == 'stale_input' and r['changes'] == []
        assert 'demo rev A' in api.get_as_string() != before       # dropped, and theirs is kept
        assert kh_edit(capsys, monkeypatch, root, TEXT)['status'] == 'applied'


@pytest.mark.parametrize('when', ['make', 'push'])
def test_the_editor_goes_away(root, proven, unchecked, capsys, monkeypatch, when):
    before = tree(root)
    with opened(root, monkeypatch) as (_, process):
        def gone():
            process.kill()
            process.wait()
        on_the_users_board(monkeypatch, when, gone)
        r = kh_edit(capsys, monkeypatch, root, TEXT)
        assert r['status'] == 'recovery_required' and r['recovery']['steps'], r
    assert {f: b for f, b in tree(root).items() if not f.endswith('.lck')} == before


def with_value(text, ref, value):
    """A board's tree with another Value of one footprint."""
    tree = parse(text)
    set_field(part(tree, ref), 'Value', value)
    return tree


def value_alone_changes(path, ref, value):
    """Whether this KiCad, sent a footprint's new Value, has it then and all else as it was: on
    a copy of the board, opened anew."""
    with ipc._board(path, tools.kicad_command()) as api:
        before = api.get_as_string()
        assert with_value(before, ref, value) != parse(before)
        fp, = [f for f in api.get_footprints() if f.reference_field.text.value == ref]
        fp.value_field.text.value = value
        api.update_items([fp])
        after = api.get_as_string()
    return parse(after) == with_value(before, ref, value)


def test_doctor_says_what_was_tried(tmp_path, capsys):
    """KiCad versions differ in the update of a footprint (11.0.0 changes more of it, a later
    nightly doesn't): doctor says what this one does.  The rest holds for every version."""
    assert main(['doctor', '--json']) == 0
    c = json.loads(capsys.readouterr().out)['capabilities']
    assert c['error'] is None and c['kicad'] == '.'.join(map(str, tools.kicad_version()))
    board, sheet = (c['editors'][k]['headless'] for k in ('board', 'sheet'))
    assert all(board[op]['ok'] for op in ('snapshot', 'drop', 'push', 'update', 'remove')), board
    assert not board['undo']['ok']
    path = tmp_path / 'p.kicad_pcb'
    path.write_text(ipc.PROBE_BOARD)
    assert board['update_footprint']['ok'] == value_alone_changes(path, 'P1', 'after'), board
    assert all(row['ok'] != bool(row.get('reason')) for row in board.values()), board
    assert sheet['snapshot']['ok'] and not sheet['update']['ok']
    assert c['edit'] == dict(headless=True, live=False,
                             open_projects='needs_close: save and close first')
    assert not any(x['ok'] for x in c['editors']['board']['live'].values())
