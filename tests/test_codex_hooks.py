"""Codex held to the gates: what its commands and patches make its session's work, and what a turn
can't end with (no KiCad: the automated checks are stubbed)."""
import json
import os
import shutil
import subprocess
import time

import pytest
from test_harness import confirm_all, fake_check

from kicad_harness import harness, project, rules
from kicad_harness.harness import hooks, work
from kicad_harness.rules import check as real_check

INTENT = {'L2': ('no [[intent.groups]]: the parts that serve U1 are not named', 'intent')}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """The git repository a session runs in, with a board of someone else's committed."""
    top = tmp_path / 'repo'
    project.init(top / 'boards' / 'old', 'old')
    git = lambda *a: subprocess.run(['git', '-C', str(top), '-c', 'user.name=t', '-c',
                                     'user.email=t@t', *a], check=True, capture_output=True)
    git('init')
    git('add', '.')
    git('commit', '-m', 'x')
    monkeypatch.chdir(top)
    monkeypatch.setattr(rules, 'check', fake_check(missing=INTENT))
    time.sleep(0.12)                                    # older than the session
    call('session-start', source='startup')
    return top


def call(event, **kw):
    return hooks.run(event, dict(session_id='c1', cwd=os.getcwd(), **kw), 'codex')


def ran(command):
    """The reply to a shell command that has run."""
    return call('post-tool', tool_name='Bash', tool_input={'command': command})


def said(reply):
    return reply.get('hookSpecificOutput', {}).get('additionalContext', '')


def patch(event, *files):
    text = '*** Begin Patch\n' + ''.join(f'*** {how} File: {f}\n+x\n' for how, f in files)
    return call(event, tool_name='apply_patch', tool_input={'command': text + '*** End Patch\n'})


def draw(root, *, parts=True, placed=True, routed=True):
    """The least of a design that has come so far."""
    name = next(root.glob('*.kicad_pro')).stem
    symbol = '(symbol (lib_id "Device:R") (property "Reference" "R1"))' if parts else ''
    (root / f'{name}.kicad_sch').write_text(f'(kicad_sch (version 1) (lib_symbols)\n{symbol})\n')
    board = ('\n\t(footprint "R")' if placed else '') + ('\n\t(segment (start 0 0))' if routed
                                                       else '')
    (root / f'{name}.kicad_pcb').write_text(f'(kicad_pcb (version 1){board}\n)\n')


# ------------------------------------------------------------------ what is a session's work
def test_a_board_made_anywhere_is_held_to_its_gates(repo, tmp_path):
    """Made in a scratch folder by a program, copied into the repo when it is done."""
    card = tmp_path / 'scratch' / 'card'
    assert call('stop') == {}
    project.init(card, 'amp')
    told = said(ran(f'.venv/bin/kh init {card} --name amp'))
    assert 'held to its gates' in told and 'process stage' in told and 'routing.md' in told
    assert ran(f'python3 gen.py {card}') == {}          # said once
    draw(card)
    out = call('stop')
    assert out['decision'] == 'block'
    assert 'the design has come to routing' in out['reason']
    assert 'stands at the process stage with the gates up to placement not passed' in out['reason']
    assert 'no [[intent.groups]]' in out['reason'] and 'kh confirm S4' in out['reason']
    assert 'kh stage next --to routing' in out['reason']
    shutil.copytree(card, repo / 'boards' / 'new' / 'card')
    assert 'held to its gates' in said(ran(f'cp -R {card} boards/new/'))
    assert call('stop')['reason'].count('the design has come to routing') == 2


def test_the_gates_passed_let_the_turn_end(repo, tmp_path, monkeypatch):
    card = tmp_path / 'card'
    project.init(card, 'amp')
    ran(f'kh init {card}')
    draw(card)
    assert call('stop')['decision'] == 'block'
    monkeypatch.setattr(rules, 'check', fake_check())       # [intent] declared
    with open(card / 'kicad-harness.toml', 'a') as f:
        f.write('# declared\n')
    for stage in ('schematic', 'footprints', 'placement'):
        confirm_all(card, stage)
    harness.advance(card, 'routing')
    out = call('stop')                                      # routed: the routing gate is left
    assert 'with its gate not passed' in out['reason'] and 'kh confirm R2' in out['reason']
    confirm_all(card, 'routing')
    assert 'decision' not in call('stop')
    harness.next_stage(card)
    assert 'decision' not in call('stop')


def test_errors_come_first_and_only_of_what_there_is(repo, tmp_path, monkeypatch):
    seen = []
    fake = fake_check([('S3', 'error', 'U1: every pin is passive'), ('M1', 'error', 'no Gerbers')])
    monkeypatch.setattr(rules, 'check', lambda p, stage=None, stages=None: seen.append(
        list(stages)) or fake(p, stage, stages))
    card = tmp_path / 'card'
    project.init(card, 'amp')
    ran(f'kh init {card}')
    draw(card)
    reason = call('stop')['reason']
    assert 'S3: U1: every pin is passive' in reason and 'M1' not in reason
    assert 'the gates up to placement' in reason and 'routing' in reason
    assert seen == [['process', 'schematic', 'footprints', 'placement']]


def test_unrouted_nets_at_the_routing_stage_are_no_gate_yet(repo, tmp_path, monkeypatch):
    card = tmp_path / 'card'
    project.init(card, 'amp')
    ran(f'kh init {card}')
    draw(card)
    harness.set_stage(card, 'routing', reason='routing is the stage under test here')
    monkeypatch.setattr(hooks, 'standing', lambda st, since: st.stage)
    monkeypatch.setattr(rules, 'check', fake_check([('R7', 'error', '3 unrouted', True)]))
    out = call('stop')
    assert 'decision' not in out and '3 unrouted' in out['systemMessage']


@pytest.mark.parametrize('complete, message', [(False, 'other_drop_v'), (True, 'failed')])
def test_required_operating_case_at_stop(repo, tmp_path, monkeypatch, complete, message):
    from test_requirements import CASE, VOLTAGE, bars
    from test_routing_checks import context, seg

    # Exercise the real checker and gate. Isolate R8 from unrelated design checks.
    cfg = CASE + (VOLTAGE if complete else VOLTAGE.replace('other_drop_v = [0.01, 0.05]', ''))
    copper = bars().rstrip()[:-1] + seg((2, 10), (32, 10), 'VIN') + ')'
    ctx = context(tmp_path, copper, intent=cfg)
    card = tmp_path / 'p'
    ran(f'kh init {card}')
    harness.set_stage(card, 'routing', reason='exercise the routing gate')
    monkeypatch.setattr(hooks, 'standing', lambda st, since: st.stage)
    r8 = rules.get('R8')
    monkeypatch.setattr(rules, 'catalogue', lambda stage=None: [r8])
    monkeypatch.setattr(rules, 'check', real_check)
    with open(ctx.p.board, 'a') as stream:
        stream.write('\n')
    out = call('stop')
    assert out['decision'] == 'block'
    assert 'R8' in out['reason'] and 'SUPPLY' in out['reason'] and message in out['reason']


def test_a_board_beside_the_session_is_not_its_work(repo):
    """Another agent at work in the same repository."""
    old = repo / 'boards' / 'old'
    for command in ('cat boards/old/old.kicad_sch', f'cd {old} && ls -la | head; git status',
                    'rg -n GND boards/old 2>/dev/null', 'kh review boards/old --json'):
        assert work.reads_only(command)
    draw(old)
    assert ran('cat boards/old/old.kicad_sch') == {}
    out = call('stop')
    assert 'decision' not in out
    assert 'old changed during this session, by no command that names it' in out['systemMessage']
    assert call('stop') == {}                               # said once
    ran('python3 route.py boards/old/old.kicad_pcb')        # now it is
    assert call('stop')['decision'] == 'block'


def test_what_git_holds_as_it_is_is_no_work(repo, tmp_path):
    """A new worktree has new files of every board."""
    subprocess.run(['git', 'worktree', 'add', '-b', 'two', str(tmp_path / 'two')], check=True,
                   capture_output=True)
    assert ran(f'git worktree add -b two {tmp_path}/two && ls {tmp_path}/two/boards/old') == {}
    assert call('stop') == {}


def test_reads_only():
    for command in ('sed -n 1,5p a.kicad_pcb', 'grep -c "(via" a.kicad_pcb | head -3', 'cd a; pwd',
                    'X=1 git log --oneline', '.venv/bin/kh check a --json 2>&1 | tail -5'):
        assert work.reads_only(command), command
    for command in ('sed -i s/a/b/ a.kicad_pcb', 'cat x > a.kicad_pcb', 'python3 a.py', 'cp a b',
                    'kh build a --script -', 'ls && rm -r a', 'find . -delete', 'cat <<E | tee a',
                    'git checkout a', 'cat $(python3 x)'):
        assert not work.reads_only(command), command


# ------------------------------------------------------------------ no quiet way round
def test_the_settings_of_a_new_board_do_not_turn_it_off(repo, tmp_path):
    card = tmp_path / 'card'
    project.init(card, 'amp')
    ran(f'kh init {card}')
    draw(card)
    with open(card / 'kicad-harness.toml', 'a') as f:
        f.write('\n[project.harness]\nstop = "off"\n')
    assert call('stop')['decision'] == 'block'


def test_a_jump_past_gates_needs_the_user(repo, tmp_path):
    card = tmp_path / 'card'
    project.init(card, 'amp')
    ran(f'kh init {card}')
    draw(card)
    harness.set_stage(card, 'routing', reason='the earlier stages look fine to me')
    out = call('stop')
    assert 'only the user can allow that' in out['reason']
    assert 'stands at the process stage' in out['reason']
    assert 'kh stage set process' in out['reason']
    q = harness.ask(card, 'May I leave out the gates before routing?')
    out = call('stop')
    assert 'decision' not in out and "waiting on the user's answer" in out['systemMessage']
    call('prompt', prompt='yes')
    harness.answer(card, q['id'], 'yes, for this trial')
    assert 'went past gates' not in call('stop').get('reason', '')


def test_it_gives_up_after_some_tries_and_leaves_talk_alone(repo, tmp_path):
    card = tmp_path / 'card'
    project.init(card, 'amp')
    ran(f'kh init {card}')
    draw(card)
    for _ in range(hooks.MAX_BLOCKS):
        assert call('stop')['decision'] == 'block'
    out = call('stop')
    assert 'decision' not in out and 'after 3 tries' in out['systemMessage']
    call('prompt', prompt='thanks')
    assert 'decision' not in call('stop')                   # nothing changed since
    call('prompt', prompt='move R1')
    draw(card, routed=True)
    with open(card / 'amp.kicad_pcb', 'a') as f:
        f.write('\n')
    assert call('stop')['decision'] == 'block'


def test_a_kicad_design_outside_any_project(repo):
    loose = repo / 'boards' / 'new' / 'new.kicad_pcb'
    loose.parent.mkdir()
    loose.write_text('(kicad_pcb (version 1))\n')
    assert 'Run kh init' in said(ran(f'python3 make.py {loose}'))
    assert 'Run kh init' in call('stop')['reason']
    project.init(loose.parent, 'new')
    assert 'Run kh init' not in call('stop').get('reason', '')


# ------------------------------------------------------------------ patches
def test_patches(repo):
    old = 'boards/old'
    deny = lambda *f: patch('pre-tool', *f).get('hookSpecificOutput', {}).get('permissionDecision')
    assert deny(('Add', f'{old}/old.kicad_sch')) == 'deny'            # P3: written whole
    assert deny(('Delete', f'{old}/old.kicad_sch'), ('Add', f'{old}/old.kicad_sch')) == 'deny'
    assert deny(('Update', f'{old}/old.kicad_sch'), ('Add', f'{old}/docs/x.md')) is None
    assert deny(('Add', f'{old}/gen/make.py')) == 'deny'              # not in the layout
    assert deny(('Add', 'notes.md')) is None
    assert work.patched('*** Update File: a b.kicad_sch\n*** Move to: c.kicad_sch\n') == [
        ('a b.kicad_sch', 'update'), ('c.kicad_sch', 'move')]
    (repo / old / 'old.kicad_sch').write_text('(kicad_sch (version 1)\n')
    out = patch('post-tool', ('Update', f'{old}/old.kicad_sch'))
    assert out['decision'] == 'block' and 'no longer parses' in out['reason']


def test_the_start_of_a_session_is_short(repo):
    for i in range(20):
        project.init(repo / 'boards' / f'b{i}', f'b{i}')
    text = said(call('session-start', source='startup'))
    assert len(text) < 2500 and 'b0 (stage process)' in text and '6 more' in text


def test_kh_says_when_nothing_holds_the_session(repo, monkeypatch, capsys):
    from kicad_harness.cli import main
    monkeypatch.setenv('CODEX_THREAD_ID', 'c1')
    main(['status', 'boards/old'])
    assert 'no kicad-harness hook' not in capsys.readouterr().err    # one ran in this session
    monkeypatch.setenv('CODEX_THREAD_ID', 'c2')
    main(['status', 'boards/old'])
    assert 'kh agent hooks codex' in capsys.readouterr().err
    main(['rules', '--brief'])
    assert capsys.readouterr().err == ''
    monkeypatch.delenv('CODEX_THREAD_ID')
    main(['status', 'boards/old'])
    assert capsys.readouterr().err == ''


def test_a_sandbox_is_no_reason_for_other_records(repo, monkeypatch):
    monkeypatch.delenv('CODEX_THREAD_ID', raising=False)
    def refuse(*a):
        raise PermissionError(1, 'Operation not permitted')
    monkeypatch.setattr(harness.state, 'write_json', refuse)
    with pytest.raises(RuntimeError, match='Set KICAD_HARNESS_CACHE'):
        harness.ask(repo / 'boards' / 'old', 'What input range?')
    monkeypatch.setenv('CODEX_THREAD_ID', 'c1')
    with pytest.raises(RuntimeError, match='outside the sandbox'):
        harness.ask(repo / 'boards' / 'old', 'What input range?')


def test_the_start_looks_only_so_far(repo, tmp_path, monkeypatch):
    """The hooks may run in every folder there is: a home folder is no place to search."""
    assert [os.path.basename(r) for r in work.below(str(tmp_path))] == ['old']
    assert work.read('c1')['seen'] == {str(repo / 'boards' / 'old'): 'process'}
    monkeypatch.setenv('HOME', str(tmp_path / 'home' / 'me'))
    assert work.below(str(tmp_path)) == [] == work.below(str(tmp_path / 'home' / 'me'))
    monkeypatch.setattr(work, 'SEARCH', 0)
    assert work.below(str(repo)) == []


def test_records(repo, tmp_path):
    began = work.read('c1')['began']
    ran(f'touch {tmp_path}')
    call('session-start', source='compact')                 # goes on
    assert work.read('c1')['began'] == began
    call('session-start', source='clear')
    assert work.read('c1')['began'] > began
    assert not work.known('c2') and json.dumps(work.read('c2'))
