"""What is in a project and what isn't: settings of another schema_version are refused before
anything is written, nothing of kicad-harness's is kept in a project, and a record that is
missing never counts as an approval.  No KiCad needed."""
import io
import json
import os
import shutil

import pytest
from conftest import files
from test_harness import confirm_all, counting

from kicad_harness import harness, project, rules
from kicad_harness.cli import main
from kicad_harness.harness import gates, hooks, inputs, state

SCH = ('(kicad_sch (version 20250114) (generator "eeschema") (uuid "r") (paper "A4")\n'
       '\t(lib_symbols)\n)\n')
BOARD = '(kicad_pcb (version 20250114) (generator "pcbnew"))\n'
UNREAD = '[project]\nname = "amp"\n'                 # settings without a schema_version
READ = UNREAD + 'schema_version = 1\n'


def user_project(root, toml=UNREAD):
    """A KiCad project with the user's own files in it, also in folders named like ours."""
    (root / 'gen').mkdir(parents=True)
    (root / '.kicad-harness').mkdir()
    (root / 'amp.kicad_pro').write_text('{}')
    (root / 'amp.kicad_sch').write_text(SCH)
    (root / 'amp.kicad_pcb').write_text(BOARD)
    (root / 'gen' / 'notes.yaml').write_text('groups: []\n')
    (root / '.kicad-harness' / 'state.json').write_text(json.dumps(dict(
        version=state.VERSION, stage='fab', confirmed={'S4': dict(how='worst case', inputs='x')})))
    (root / 'kicad-harness.toml').write_text(toml)
    return root


@pytest.fixture
def unread(tmp_path):
    return user_project(tmp_path / 'amp')


@pytest.fixture
def root(tmp_path):
    """A new project."""
    project.init(tmp_path / 'amp', 'amp')
    return tmp_path / 'amp'


@pytest.fixture
def kh(capsys, monkeypatch):
    """kh(*argv): (exit code, the JSON) of a command."""
    def kh(*argv, stdin=None):
        if stdin is not None:
            monkeypatch.setattr('sys.stdin', io.StringIO(stdin))
        code = main([*map(str, argv), '--json'])
        return code, json.loads(capsys.readouterr().out)
    return kh


# ------------------------------------------------------------------ refused before writing
EDIT = 'def edit(ctx):\n    raise AssertionError("never run")\n'
BUILD = EDIT.replace('edit', 'build')
COMMANDS = {                        # every command that reads a project, or could write in one
    'init': lambda r: ['init', r],
    'init --force': lambda r: ['init', r, '--force'],
    'build': lambda r: ['build', r, '--script', '-'],
    'edit': lambda r: ['edit', r, '--script', '-'],
    'edit a sheet': lambda r: ['edit', r / 'amp.kicad_sch', '--script', '-'],
    'sync': lambda r: ['pcb', 'sync', r],
    'necks': lambda r: ['pcb', 'necks', r / 'amp.kicad_pcb'],
    'fanout': lambda r: ['pcb', 'fanout', r / 'amp.kicad_pcb', 'U1'],
    'fab': lambda r: ['pcb', 'fab', r],
    'fab a board': lambda r: ['pcb', 'fab', r / 'amp.kicad_pcb'],
    'fields': lambda r: ['sch', 'fields', r / 'amp.kicad_sch', '--fix'],
    'notes': lambda r: ['sch', 'notes', r / 'amp.kicad_sch', '--fix'],
    'exclude': lambda r: ['sch', 'exclude', r / 'amp.kicad_sch', '--type', 'x', '--refs', 'U1',
                          '--comment', 'y'],
    'layout-compare': lambda r: ['pcb', 'layout-compare', r, '--figures', '-', '-o', r / 'docs'],
    'check': lambda r: ['check', r],
    'review': lambda r: ['review', r, '--through', 'routing'],
    'status': lambda r: ['status', r],
    'stage next': lambda r: ['stage', 'next', r],
    'confirm': lambda r: ['confirm', 'S4', r, '--how', 'long enough evidence text'],
    'waive': lambda r: ['waive', 'S3', r, '--reason', 'long enough reason text'],
    'ask': lambda r: ['ask', 'Which connector?', r],
}


def refused(kh, command, root):
    """What a command says that stops before it writes anything, or runs a program."""
    before = files(root)
    code, out = kh(*COMMANDS[command](root), stdin=BUILD if command == 'build' else EDIT)
    assert code == 2 and files(root) == before, (command, out)
    return out


@pytest.mark.parametrize('command', COMMANDS)
def test_settings_without_a_schema_version_are_refused_untouched(tmp_path, kh, command):
    root = user_project(tmp_path / 'amp')
    beside = sorted(os.listdir(tmp_path))
    out = refused(kh, command, root)
    assert out['error'] == 'UnsupportedSchema' and sorted(os.listdir(tmp_path)) == beside, out
    assert 'schema_version = 1' in out['message'] and 'Nothing was changed' in out['message']
    assert not os.path.exists(os.path.join(state.base(), 'projects'))


@pytest.mark.parametrize('schema', ['2', '0', '"1"', 'true', '1.0'])
def test_an_unknown_schema_is_refused_untouched(tmp_path, kh, schema):
    root = user_project(tmp_path / 'amp', UNREAD + f'schema_version = {schema}\n')
    for command in COMMANDS:
        out = refused(kh, command, root)
        assert out['error'] == 'UnsupportedSchema' and 'reads 1' in out['message'], (command, out)


def test_what_the_message_asks_for_is_enough(unread, kh):
    (unread / 'kicad-harness.toml').write_text(READ)
    before = files(unread)
    code, out = kh('status', unread)
    assert code == 0 and out['stage'] == 'process'          # a state file in there is not ours
    assert all('confirmed' not in s['confirm'] for s in out['stages'])
    assert kh('init', unread) == (0, dict(
        root=str(unread), name='amp', adopted=True, kicad_dir='.', written=[], reopen=False))
    assert files(unread) == before


def test_records_of_another_version_are_not_guessed_at(root):
    harness.confirm(root, 'S4', 'the worst case, sheet p. 3')
    path = state.cache_path(root, state.FILE)
    data = json.loads(open(path).read())
    for version in (state.VERSION - 1, state.VERSION + 1):
        state.write_json(path, dict(data, version=version))
        with pytest.raises(ValueError, match=f'version {version}.*reads {state.VERSION}'):
            harness.State.load(root)


# ------------------------------------------------------------------ nothing in the project
NATIVE = {'amp.kicad_pro', 'amp.kicad_sch', 'fp-lib-table', 'sym-lib-table',
          'library/amp.kicad_sym', 'kicad-harness.toml'}


def test_a_project_holds_native_files_and_one_toml(tmp_path, kh, monkeypatch):
    """Through a new project, its checks, records, gates and hooks."""
    root = tmp_path / 'amp'
    assert kh('init', root)[0] == 0
    assert set(files(root)) == NATIVE
    assert not (root / 'AGENTS.md').exists()
    before = files(root)
    counting(monkeypatch, [('S3', 'error', 'J1')])
    event = dict(session_id='s', cwd=str(root), source='startup')
    hooks.run('session-start', event)
    hooks.run('prompt', event)
    for argv in (['check', root], ['status', root], ['review', root, '--through', 'schematic'],
                 ['confirm', 'S4', root, '--how', 'the worst case, sheet p. 3'],
                 ['waive', 'S3', root, '--ref', 'J1', '--reason', 'the user accepted J1 open'],
                 ['ask', 'Which connector?', root], ['answer', '1', 'JST', root],
                 ['stage', 'next', root], ['stage', 'show', root]):
        assert kh(*argv)[0] in (0, 1), argv
    hooks.run('stop', event)
    assert files(root) == before
    assert sorted(p.name for p in root.iterdir()) == sorted({n.split('/')[0] for n in NATIVE})
    held = os.listdir(state.folder(root))
    assert {'state.json', 'checks.json', 'inputs.json', 'session-s.json'} <= set(held)


def test_a_missing_record_is_no_approval(root, tmp_path, kh, monkeypatch):
    counting(monkeypatch, [('S3', 'error', 'J1')])
    for stage in ('process', 'schematic'):
        confirm_all(root, stage)
    harness.waive(root, 'S3', 'the user accepted J1 open', match='J1')
    review = lambda where: kh('review', where, '--through', 'schematic')
    assert review(root)[0] == 0
    # the checks themselves never read a record: the finding is there with and without it
    assert kh('check', root, '--through', 'schematic')[0] == 1
    copy = tmp_path / 'clone' / 'amp'
    shutil.copytree(root, copy)                                 # another machine, or a copy
    shutil.rmtree(state.base())                                 # and the cache deleted here
    for where in (root, copy):
        code, out = review(where)
        assert code == 1 and {(b['kind'], b['rule']) for b in out['blockers']} == {
            ('error', 'S3'), ('confirm', 'S4')}
        assert not out['evidence'] and not out['waived']
        assert harness.State.load(where).stage == 'process'


def test_records_go_by_the_real_path_of_the_project(tmp_path):
    for name in ('a', 'b'):
        project.init(tmp_path / name / 'amp', 'amp')
    a, b = tmp_path / 'a' / 'amp', tmp_path / 'b' / 'amp'
    link = tmp_path / 'link'
    link.symlink_to(a, target_is_directory=True)
    assert state.folder(a) == state.folder(link) == state.folder(a / 'amp.kicad_pro')
    assert state.folder(a) != state.folder(b)
    other = a / 'other.kicad_pro'                               # two projects in one folder
    other.write_text('{}')
    (a / 'kicad-harness.toml').unlink()
    assert state.folder(other) != state.folder(a / 'amp.kicad_pro')


def test_the_cache_goes_where_the_user_says_but_not_in_the_project(root, tmp_path, monkeypatch):
    monkeypatch.setenv(state.ENV, str(root / 'cache'))
    with pytest.raises(ValueError, match='not kept in it'):
        harness.confirm(root, 'S4', 'the worst case, sheet p. 3')
    monkeypatch.setenv(state.ENV, 'cache')
    with pytest.raises(ValueError, match='absolute path'):
        state.base()
    monkeypatch.delenv(state.ENV)
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'xdg'))
    assert state.base() == str(tmp_path / 'xdg' / 'kicad-harness')
    monkeypatch.setenv('XDG_CACHE_HOME', 'relative')
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    assert state.base().startswith(str(tmp_path / 'home'))
    assert not (root / 'cache').exists()


def test_a_cache_that_cannot_be_written(root, tmp_path, kh, monkeypatch):
    """The checks do without it; a confirmation that isn't kept is an error, never silence."""
    monkeypatch.delenv('CODEX_THREAD_ID', raising=False)  # non-Codex recovery message
    (tmp_path / 'file').write_text('')
    monkeypatch.setenv(state.ENV, str(tmp_path / 'file' / 'cache'))
    counting(monkeypatch)
    assert kh('check', root)[0] == 0 and kh('status', root)[0] == 0
    code, out = kh('confirm', 'S4', root, '--how', 'the worst case, sheet p. 3')
    assert code == 1 and 'not recorded' in out['message'] and state.ENV in out['message']
    text = hooks.run('session-start', dict(session_id='s', cwd=str(root)))
    assert 'ending a turn checks nothing' in text['hookSpecificOutput']['additionalContext']


def test_check_results_go_with_the_content_they_were_made_from(root, monkeypatch):
    """Also of the project's own libraries outside library/, and with the time stamps put back."""
    lib = root / 'parts' / 'own.pretty'
    lib.mkdir(parents=True)
    mod = lib / 'X.kicad_mod'
    mod.write_text('(footprint "X" (layer "F.Cu"))')
    (root / 'fp-lib-table').write_text(project.lib_table(
        'fp', 'own', '${KIPRJMOD}/parts/own.pretty', ''))
    p = project.load(root)
    calls = counting(monkeypatch)
    gates.run_checks(p, ['footprints'])
    gates.run_checks(p, ['footprints'])
    assert len(calls) == 1
    stat = mod.stat()
    mod.write_text('(footprint "X" (layer "B.Cu"))')            # as long as it was
    os.utime(mod, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    real = inputs.os.stat

    def same_times(path, *args, **kw):
        return stat if str(path) == str(mod) else real(path, *args, **kw)
    monkeypatch.setattr(inputs.os, 'stat', same_times)
    gates.run_checks(p, ['footprints'])
    assert len(calls) == 2


# ------------------------------------------------------------------ hooks
def test_hooks_where_the_settings_are_refused(unread):
    """Said at the start of a session; the others don't fail, and still guard its files."""
    before = files(unread)
    event = dict(session_id='s', cwd=str(unread), source='startup')
    text = hooks.run('session-start', event)['hookSpecificOutput']['additionalContext']
    assert 'amp: can\'t be used as it is' in text and 'schema_version = 1' in text
    assert hooks.run('prompt', event) == {} and hooks.run('stop', event) == {}

    def write(name):
        return hooks.run('pre-tool', dict(event, tool_name='Write', tool_input=dict(
            file_path=str(unread / name))))
    assert write('amp.kicad_sch')['hookSpecificOutput']['permissionDecision'] == 'deny'
    assert write('notes/x.md') == {}
    assert files(unread) == before


# ------------------------------------------------------------------ the checks
def test_the_checks_open_no_yaml_and_no_record(unread, monkeypatch):
    """Of the files that are not KiCad's, only the TOML is read."""
    import builtins
    (unread / 'kicad-harness.toml').write_text(READ)
    opened, real = [], builtins.open

    def spy(path, *args, **kw):
        opened.append(str(path))
        return real(path, *args, **kw)
    monkeypatch.setattr(builtins, 'open', spy)
    report = rules.check(str(unread), stages=['process', 'placement', 'routing'])
    mine = {os.path.relpath(f, unread) for f in opened if f.startswith(str(unread))}
    assert {'kicad-harness.toml', 'amp.kicad_pcb'} <= mine
    assert not [f for f in mine if f.startswith(('gen', '.kicad-harness')) or f.endswith('.yaml')]
    assert not report.ok()                                      # nothing is declared
