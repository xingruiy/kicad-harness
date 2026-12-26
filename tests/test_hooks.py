"""Claude Code and Codex hooks: the settings merge and each event, fed the JSON the agent sends
(no KiCad: the automated checks are stubbed)."""
import io
import json
import os

import pytest
from test_harness import fake_check

from kicad_harness import harness, project, rules
from kicad_harness.cli import main
from kicad_harness.harness import hooks


@pytest.fixture
def proj(tmp_path, monkeypatch):
    """A repo folder holding the project b/, as the session's cwd."""
    project.init(tmp_path / 'b', 'b')
    monkeypatch.chdir(tmp_path)
    return tmp_path / 'b'


def event(cwd, name, sid='s1', **kw):
    return dict(session_id=sid, cwd=str(cwd), hook_event_name=name, **kw)


def tool(cwd, name, tool_name, path):
    return event(cwd, name, tool_name=tool_name, tool_input={'file_path': str(path)})


def settings(proj, text):
    """Give the project a [project.harness] table."""
    (proj / 'kicad-harness.toml').write_text(
        f'[project]\nname = "b"\nschema_version = 1\n[project.harness]\n{text}\n')


def touch(path, extra='\n'):
    with open(path, 'a') as f:
        f.write(extra)


# ------------------------------------------------------------------ settings.json
def test_merge_keeps_other_hooks():
    mine = {'type': 'command', 'command': 'echo hi'}
    before = {'model': 'x', 'hooks': {
        'Stop': [{'hooks': [mine]}],
        'PreToolUse': [{'matcher': 'Bash', 'hooks': [mine]},
                       {'matcher': 'Edit|Write|MultiEdit',
                        'hooks': [{'type': 'command', 'command': 'old/kh agent hook pre-tool'},
                                  mine]}]}}
    once = hooks.merge(before)
    assert hooks.merge(once) == once                         # idempotent
    assert once['model'] == 'x' and len(once['hooks']) == len(hooks.EVENTS)
    stop = once['hooks']['Stop']
    assert stop[0] == {'hooks': [mine]} and stop[1]['hooks'][0]['timeout'] == 600
    pre = [h['command'] for g in once['hooks']['PreToolUse'] for h in g['hooks']]
    assert pre == ['echo hi', 'echo hi', 'kh agent hook pre-tool']   # the old copy replaced
    gone = hooks.merge(once, remove=True)
    assert gone['hooks'] == {'Stop': [{'hooks': [mine]}], 'PreToolUse': [
        {'matcher': 'Bash', 'hooks': [mine]},
        {'matcher': 'Edit|Write|MultiEdit', 'hooks': [mine]}]}
    assert hooks.merge({}, remove=True) == {}


def test_install_and_cli(tmp_path, capsys):
    path = tmp_path / '.claude' / 'settings.json'
    code = main(['agent', 'hooks', 'claude', '--project', str(tmp_path), '--json',
                 '--command', '$CLAUDE_PROJECT_DIR/.venv/bin/kh'])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out['settings'] == str(path) and 'not on PATH' in out['warning']
    data = json.load(open(path))
    assert data['hooks']['PostToolUse'][0]['matcher'] == hooks.MATCHER
    assert data['hooks']['Stop'][0]['hooks'][0]['command'] == \
        '$CLAUDE_PROJECT_DIR/.venv/bin/kh agent hook stop'
    assert main(['agent', 'hooks', 'claude', '--project', str(tmp_path), '--remove']) == 0
    assert json.load(open(path)) == {}
    path.write_text('{not json')
    with pytest.raises(ValueError, match='not touching'):
        hooks.install(str(path))


def test_install_hooks_for_codex(tmp_path, capsys, monkeypatch):
    code = main(['agent', 'install', 'codex', '--project', str(tmp_path), '--hooks', '--json',
                 '--command', '/x/kh'])
    out = json.loads(capsys.readouterr().out)
    path = tmp_path / '.codex' / 'hooks.json'
    assert code == 0 and out['settings'] == str(path) and '/hooks' in out['approve']
    data = json.load(open(path))['hooks']
    assert set(data) == set(hooks.EVENTS.values())
    stop = data['Stop'][0]['hooks'][0]['command']
    assert stop == '/x/kh agent hook stop --agent codex || exit 1'
    assert os.system(stop + ' 2>/dev/null') >> 8 == 1    # no kh there: reported, never a block
    assert data['PostToolUse'][0]['matcher'] == '^(Bash|apply_patch)$'
    before = path.read_text()
    assert main(['agent', 'hooks', 'codex', '--project', str(tmp_path), '--command', '/x/kh']) == 0
    assert path.read_text() == before                    # twice changes nothing: still approved
    assert main(['agent', 'hooks', 'codex', '--project', str(tmp_path), '--remove']) == 0
    assert json.load(open(path)) == {}
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'home'))
    main(['agent', 'hooks', 'codex'])
    assert (tmp_path / 'home' / 'hooks.json').exists()


# ------------------------------------------------------------------ events
def test_nothing_outside_a_project(tmp_path):
    for ev in hooks.EVENTS:
        assert hooks.run(ev, tool(tmp_path, 'X', 'Write', tmp_path / 'a.kicad_sch')) == {}


def test_session_start_and_prompt(proj):
    out = hooks.run('session-start', event(proj.parent, 'SessionStart', source='startup'))
    text = out['hookSpecificOutput']['additionalContext']
    assert 'b: stage process' in text and "P2 [process, guidance] Ask, don't assume" in text
    assert hooks.run('prompt', event(proj.parent, 'UserPromptSubmit', prompt='hi')) == {}
    harness.ask(proj, 'Which connector family?')
    out = hooks.run('prompt', event(proj.parent, 'UserPromptSubmit', prompt='JST'))
    assert '#1 (b, process): Which connector family?' in \
        out['hookSpecificOutput']['additionalContext']


def test_answer_without_a_user_message_is_marked(proj):
    """An answer recorded in the turn that asked: the user can't have given it."""
    say = lambda: hooks.run('prompt', event(proj.parent, 'UserPromptSubmit', prompt='x'))
    say()
    a = harness.ask(proj, 'Which connector family?')
    b = harness.ask(proj, 'Board size limit?')
    for q in (a, b):                          # asked well after that prompt
        st = harness.State.load(proj)
        st.questions[q['id'] - 1]['asked'] = '2999-01-01T00:00:00+00:00'
        st.save()
    assert harness.answer(proj, a['id'], 'JST-PH, I suppose')['heard'] is False
    s = harness.status(proj)
    assert [q['id'] for q in s['unheard']] == [a['id']]
    assert 'answer #1 was recorded with no message from the user' in harness.status_text(s)
    st = harness.State.load(proj)
    st.questions[b['id'] - 1]['asked'] = '2000-01-01T00:00:00+00:00'
    st.save()
    say()                                     # the user wrote after this question
    assert harness.answer(proj, b['id'], '80 x 50 mm')['heard'] is True


def test_pre_tool(proj):
    def decide(tool_name, rel):
        out = hooks.run('pre-tool', tool(proj.parent, 'PreToolUse', tool_name, proj / rel))
        return out.get('hookSpecificOutput', {}).get('permissionDecision')
    assert decide('Write', 'b.kicad_sch') == 'deny'          # P3: whole-file rewrite
    assert decide('Edit', 'b.kicad_sch') is None
    assert decide('Write', 'new.kicad_sch') is None          # a new sheet is fine
    assert decide('Write', 'datasheets/x.md') is None
    assert decide('Write', 'gen/footprints.py') == 'deny'    # a project keeps no generator
    assert decide('Write', 'notes/todo.md') == 'deny'        # not in the layout
    assert decide('Write', '.github/ci.yml') is None
    (proj / 'gen').mkdir()                                   # a folder the user has is theirs
    assert decide('Write', 'gen/footprints.py') is None
    settings(proj, 'dirs = ["notes"]')
    assert decide('Write', 'notes/todo.md') is None


def test_post_tool_parse(proj):
    def post(rel):
        return hooks.run('post-tool', tool(proj.parent, 'PostToolUse', 'Edit', proj / rel))
    assert post('b.kicad_sch') == {}
    (proj / 'b.kicad_sch').write_text('(kicad_sch (version 1) (lib_symbols)\n')
    out = post('b.kicad_sch')
    assert out['decision'] == 'block' and 'no longer parses' in out['reason']
    (proj / 'b.kicad_pro').write_text('{"meta": ')
    assert post('b.kicad_pro')['decision'] == 'block'
    (proj / 'fp-lib-table').write_text('(fp_lib_table (lib (name "b")')
    assert post('fp-lib-table')['decision'] == 'block'


def test_post_tool_footprint(proj, monkeypatch):
    fp = proj / 'library' / 'b.pretty' / 'QFN.kicad_mod'
    fp.write_text('(footprint "QFN" (version 20241229))\n')
    monkeypatch.setattr(rules, 'check', fake_check([
        ('F3', 'error', 'b:QFN: EP has no thermal vias'),
        ('F2', 'warning', 'b:QFN: no F.Fab body outline'),
        ('F3', 'error', 'b:QFN-2: another footprint')]))
    out = hooks.run('post-tool', tool(proj.parent, 'PostToolUse', 'Write', fp))
    assert out['decision'] == 'block' and 'thermal vias' in out['reason']
    assert 'QFN-2' not in out['reason']
    harness.waive(proj, 'F3', reason='user: vias added by the board house, agreed today')
    out = hooks.run('post-tool', tool(proj.parent, 'PostToolUse', 'Write', fp))
    assert 'decision' not in out and 'F.Fab' in out['hookSpecificOutput']['additionalContext']


def test_stop(proj, monkeypatch):
    calls = []
    fake = fake_check([('S3', 'error', 'Pin not connected: J1 Pin 1')])
    monkeypatch.setattr(rules, 'check', lambda *a, **k: calls.append(1) or fake(*a, **k))
    cwd = proj.parent
    stop = lambda: hooks.run('stop', event(cwd, 'Stop', stop_hook_active=False))
    assert stop() == {}                     # no session yet (hooks added mid-session)
    hooks.run('session-start', event(cwd, 'SessionStart'))
    assert stop() == {} and calls == []     # nothing changed: no checks run
    touch(proj / 'b.kicad_sch')
    for _ in range(hooks.MAX_BLOCKS):
        out = stop()
        assert out['decision'] == 'block' and 'S3: Pin not connected' in out['reason']
        assert 'changed the schematic files' in out['reason']
    assert len(calls) == 1                  # the result is cached while nothing changes
    out = stop()
    assert 'decision' not in out and 'after 3 tries' in out['systemMessage']
    hooks.run('session-start', event(cwd, 'SessionStart', source='compact'))
    assert stop() != {}                     # compacted: the session's changes still count
    hooks.run('prompt', event(cwd, 'UserPromptSubmit', prompt='go on'))
    assert stop()['decision'] == 'block'    # a new prompt: the count starts again
    harness.ask(proj, 'Is J1 pin 1 open on purpose?')
    out = stop()
    assert 'decision' not in out and "waiting on the user's answer" in out['systemMessage']
    harness.waive(proj, 'S3', match='J1 Pin 1', reason='user: J1 pin 1 open (question #1)')
    out = stop()
    assert 'decision' not in out
    assert stop() == {}                     # passed: the baseline moved on


def test_stop_leaves_later_stages_to_their_gates(proj, monkeypatch):
    """Placing a board changes the routing and fab files too: their checks (unrouted nets)
    wait until the project reaches them, unless files only they cover change."""
    calls = []
    fake = fake_check([('M1', 'error', '12 unrouted connections')])

    def check(p, stage=None, stages=None):
        calls.append(list(stages))
        return fake(p, stage, stages)
    monkeypatch.setattr(rules, 'check', check)
    cwd = proj.parent
    stop = lambda: hooks.run('stop', event(cwd, 'Stop'))
    harness.set_stage(proj, 'placement', reason='placement is the stage under test here')
    board = proj / 'b.kicad_pcb'
    board.write_text('(kicad_pcb (version 20241229))\n')
    hooks.run('session-start', event(cwd, 'SessionStart'))
    touch(board)
    out = stop()
    assert 'decision' not in out and 'to confirm before kh stage next: L1' in out['systemMessage']
    assert calls == [['placement']]
    assert stop() == {} and len(calls) == 1              # placement passed: baseline moved
    harness.set_stage(proj, 'fab', reason='routed elsewhere; only the fab gate under test')
    out = stop()                                          # fab reached: its turn now
    assert out['decision'] == 'block' and 'M1: 12 unrouted' in out['reason']
    assert calls[-1] == ['routing', 'fab']


def test_stop_leaves_unfinished_work_to_the_gate(proj, monkeypatch):
    """Unrouted nets while routing are work still to do: noted at the end of a turn, not
    sent back; the routing gate waits for them, and once the project is past routing they
    are an error like any other."""
    found = [('R7', 'error', '3 unrouted connections', True)]
    monkeypatch.setattr(rules, 'check', fake_check(found))
    cwd = proj.parent
    stop = lambda: hooks.run('stop', event(cwd, 'Stop'))
    harness.set_stage(proj, 'routing', reason='routing is the stage under test here')
    board = proj / 'b.kicad_pcb'
    board.write_text('(kicad_pcb (version 20241229))\n')
    hooks.run('session-start', event(cwd, 'SessionStart'))
    touch(board)
    out = stop()
    assert 'decision' not in out
    assert 'still to do before kh stage next: R7: 3 unrouted' in out['systemMessage']
    g = harness.next_stage(proj, dry_run=True)
    assert not g.ok and any('3 unrouted' in b.message for b in g.blockers)
    found.append(('R4', 'error', 'a track off the grid'))
    touch(board)
    out = stop()
    assert out['decision'] == 'block' and 'R4: a track off the grid' in out['reason']
    assert 'R7' not in out['reason']
    found.pop()
    harness.set_stage(proj, 'fab', reason='routed elsewhere; only the fab stop under test')
    touch(board)
    out = stop()
    assert out['decision'] == 'block' and 'R7: 3 unrouted' in out['reason']


def test_stop_checks_files_only_a_later_stage_covers(proj, monkeypatch):
    monkeypatch.setattr(rules, 'check', fake_check([('M1', 'error', 'Gerbers older')]))
    cwd = proj.parent
    harness.set_stage(proj, 'routing', reason='routing is the stage under test here')
    hooks.run('session-start', event(cwd, 'SessionStart'))
    (proj / 'fab').mkdir()
    (proj / 'fab' / 'b-bom.csv').write_text('Comment,Designator\n')    # kh pcb fab ran
    out = hooks.run('stop', event(cwd, 'Stop'))
    assert out['decision'] == 'block' and 'changed the fab files' in out['reason']


def test_stop_modes(proj, monkeypatch):
    monkeypatch.setattr(rules, 'check', fake_check([('S3', 'error', 'Pin not connected')]))
    cwd = proj.parent
    hooks.run('session-start', event(cwd, 'SessionStart'))
    settings(proj, 'stop = "warn"')
    touch(proj / 'b.kicad_sch')
    out = hooks.run('stop', event(cwd, 'Stop'))
    assert 'decision' not in out and '1 error in' in out['systemMessage']
    settings(proj, 'stop = "off"')
    assert hooks.run('stop', event(cwd, 'Stop')) == {}


def test_stop_finds_projects_below_cwd(tmp_path, monkeypatch):
    for name in ('a', 'c'):
        project.init(tmp_path / 'boards' / name, name)
    (tmp_path / 'node_modules' / 'x').mkdir(parents=True)
    project.init(tmp_path / 'node_modules' / 'x', 'x')
    roots = hooks.project_roots(event(tmp_path, 'Stop'))
    assert [os.path.relpath(r, tmp_path) for r in roots] == ['boards/a', 'boards/c']


def test_hook_cli(proj, monkeypatch, capsys):
    data = tool(proj.parent, 'PreToolUse', 'Write', proj / 'b.kicad_sch')
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(data)))
    assert main(['agent', 'hook', 'pre-tool']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['hookSpecificOutput']['permissionDecision'] == 'deny'
    monkeypatch.setattr('sys.stdin', io.StringIO(''))
    assert main(['agent', 'hook', 'stop']) == 0 and capsys.readouterr().out == ''

    def boom(event, data, agent):
        raise RuntimeError('bug')
    monkeypatch.setattr(hooks, 'run', boom)
    monkeypatch.setattr('sys.stdin', io.StringIO('{}'))
    assert main(['agent', 'hook', 'stop']) == 1             # reported, never a block
    assert 'RuntimeError: bug' in capsys.readouterr().err
