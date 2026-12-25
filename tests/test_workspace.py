"""The build workspace without KiCad: what is published, what is never touched, and what a run
that was cut short leaves behind (kicad_harness.workspace)."""
import json
import os
import shutil
import subprocess
import sys

import pytest
from conftest import failing, tree, wrap, write

from kicad_harness import workspace
from kicad_harness.workspace import PendingRecovery, TargetError, Workspace

PROJECT = {'demo.kicad_pro': '{}', 'demo.kicad_sch': '(kicad_sch)', 'demo.kicad_pcb': '(kicad_pcb)',
           'fp-lib-table': '(fp_lib_table)', 'library/a/b.pretty/R.kicad_mod': '(footprint "R")'}
INPUTS = {'datasheets/part.pdf': 'a datasheet', 'library/vendor.step': 'a model',
          'notes.md': 'mine'}


def left(folder):
    return sorted(p.name for p in folder.glob(workspace.PREFIX + '*'))


def make(target, files=PROJECT):
    """A build of `files` into target."""
    with Workspace(target) as ws:
        write(type(target)(ws.work), files)
        ws.collect()
        return ws.publish()


@pytest.fixture
def target(tmp_path):
    return tmp_path / 'demo'


@pytest.fixture
def inputs(target):
    write(target, INPUTS)
    return target


def killed(target, after, prefix=''):
    """Build in a process that is killed (SIGKILL: nothing of it cleans up) before it adds
    file number `after` to the target."""
    code = f'''
import os, signal, sys
sys.path[:0] = {sys.path!r}
from pathlib import Path
from kicad_harness import workspace
import test_workspace
add, calls = workspace._add, []
def stop(src, dst):
    if len(calls) == {after}:
        os.kill(os.getpid(), signal.SIGKILL)
    calls.append(dst)
    add(src, dst)
workspace._add = stop
{prefix}
test_workspace.make(Path({str(target)!r}))
'''
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == -9, p.stderr


# ------------------------------------------------------------------ publication
def test_a_new_folder_appears_whole(target):
    assert set(make(target)) == set(PROJECT)
    assert tree(target) == PROJECT
    assert left(target.parent) == []
    assert target.stat().st_mode & 0o777 == 0o777 & ~_umask()


def _umask():
    old = os.umask(0)
    os.umask(old)
    return old


def test_user_files_stay_and_are_not_moved(inputs):
    before = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in inputs.rglob('*') if p.is_file()}
    assert set(make(inputs)) == set(PROJECT)
    assert tree(inputs) == {**INPUTS, **PROJECT}
    assert {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in before} == before
    assert left(inputs.parent) == []


@pytest.mark.parametrize('name', ['old.kicad_pro', 'sub/old.kicad_sch', 'a/b/OLD.KICAD_PCB',
                                  'fp-lib-table', 'demo.kicad_dru'])
def test_an_existing_design_is_refused_before_anything_is_made(inputs, name):
    write(inputs, {name: 'theirs'})
    before = tree(inputs)
    with pytest.raises(TargetError, match='already holds a design'):
        with Workspace(inputs):
            pytest.fail('the build started')
    assert tree(inputs) == before and left(inputs.parent) == []


def test_targets_that_are_no_folder(tmp_path):
    (tmp_path / 'file').write_text('x')
    (tmp_path / 'link').symlink_to(tmp_path / 'file')
    for bad in (tmp_path / 'file', tmp_path / 'link', tmp_path / 'no' / 'parent', '/'):
        with pytest.raises(TargetError):
            Workspace(bad).__enter__()
    assert left(tmp_path) == [] and (tmp_path / 'file').read_text() == 'x'


@pytest.mark.parametrize('files', [
    {'library/a': 'a file where a folder goes'}, {'library/a/b.pretty/R.kicad_mod': 'their own'}])
def test_a_file_in_the_way_stops_publication(inputs, files):
    write(inputs, files)
    before = tree(inputs)
    with pytest.raises(TargetError, match='would be replaced'):
        make(inputs)
    assert tree(inputs) == before and left(inputs.parent) == []


def test_a_file_of_the_users_brought_in_unchanged_is_kept(inputs):
    files = {**PROJECT, 'library/vendor.step': INPUTS['library/vendor.step']}
    assert 'library/vendor.step' not in make(inputs, files)
    assert tree(inputs) == {**INPUTS, **PROJECT}


def test_nothing_is_written_through_a_link(inputs, tmp_path):
    shutil.rmtree(inputs / 'library')
    (tmp_path / 'elsewhere').mkdir()
    (inputs / 'library').symlink_to(tmp_path / 'elsewhere')
    with pytest.raises(TargetError, match='through a link'):
        make(inputs)
    assert not any((tmp_path / 'elsewhere').iterdir()) and not (inputs / 'demo.kicad_pro').exists()


def test_local_state_and_scripts_are_left_out(target):
    litter = ['demo.kicad_prl', '~demo.kicad_sch.lck', 'fp-info-cache', 'demo-backups/1.zip',
              '__pycache__/x.pyc', 'build.py', 'tools/run.sh', 'gen/notes.yaml',
              '.kicad-harness/state.json', '.DS_Store']
    with Workspace(target) as ws:
        write(type(target)(ws.work), {**PROJECT, **dict.fromkeys(litter, 'x')})
        out = dict(ws.collect())
        assert not os.path.exists(ws.work)
        ws.publish()
    assert sorted(out) == sorted(litter)
    assert out['build.py'] == 'a script' and out['demo.kicad_prl'] == 'local state'
    assert tree(target) == PROJECT


def test_a_link_is_not_published(target, tmp_path):
    (tmp_path / 'lib').mkdir()
    with pytest.raises(ValueError, match='symbolic link'):
        with Workspace(target) as ws:
            write(type(target)(ws.work), PROJECT)
            os.symlink(tmp_path / 'lib', os.path.join(ws.work, 'shared'))
            ws.collect()
    assert not target.exists() and (tmp_path / 'lib').exists()


def test_without_hard_links_files_are_copied(inputs, monkeypatch):
    monkeypatch.setattr(os, 'link', failing(OSError('not supported')))
    make(inputs)
    assert tree(inputs) == {**INPUTS, **PROJECT}


# ------------------------------------------------------------------ cut short
@pytest.mark.parametrize('after', range(len(PROJECT)))
@pytest.mark.parametrize('error', [KeyboardInterrupt, OSError])
def test_an_interrupted_publication_is_taken_back(inputs, monkeypatch, after, error):
    calls = []

    def stop(src, dst):
        calls.append(dst)
        if len(calls) > after:                  # the file is there, the call never returned
            raise error('stop')
    wrap(monkeypatch, workspace, '_add', after=stop)
    with pytest.raises(error):
        make(inputs)
    assert tree(inputs) == INPUTS and not (inputs / 'library' / 'a').exists()
    assert left(inputs.parent) == []


def test_a_file_that_appears_meanwhile_is_not_replaced(inputs, monkeypatch):
    def race(src, dst):
        if dst.endswith('demo.kicad_pro'):
            (inputs / 'demo.kicad_pro').write_text('{}')          # even with the same content
    wrap(monkeypatch, os, 'link', before=race)
    with pytest.raises(TargetError, match='appeared during the build'):
        make(inputs)
    assert tree(inputs) == {**INPUTS, 'demo.kicad_pro': '{}'}


def test_a_new_folder_taken_meanwhile_is_not_replaced(target, monkeypatch):
    wrap(monkeypatch, os, 'rename', before=lambda src, dst: write(target, INPUTS))
    with pytest.raises(TargetError):
        make(target)
    assert tree(target) == INPUTS and left(target.parent) == []


@pytest.mark.parametrize('after', [0, 2, len(PROJECT) - 1])
def test_a_killed_publication_is_recovered_by_the_next_build(inputs, after):
    killed(inputs, after)
    assert left(inputs.parent) and not (inputs / 'demo.kicad_pro').exists()
    with Workspace(inputs) as ws:
        assert any('took back' in n and 'library/a/b.pretty' in n for n in ws.notes)
        assert tree(inputs) == INPUTS
    assert left(inputs.parent) == [] and tree(inputs) == INPUTS
    assert (inputs / 'library/a/b.pretty').is_dir()               # could be the user's


def test_a_finished_publication_is_not_taken_back(inputs):
    """Killed after the last file, before the journal went: the project is the user's now."""
    killed(inputs, len(PROJECT), prefix='''
unlink = os.unlink
def last(path, *a, **kw):
    if str(path).endswith(workspace.JOURNAL):
        os.kill(os.getpid(), signal.SIGKILL)
    unlink(path, *a, **kw)
os.unlink = last''')
    (inputs / 'demo.kicad_pro').write_text('{"edited": 1}')       # in place
    replace(inputs / 'demo.kicad_sch', '(kicad_sch edited)')      # by a new file
    (inputs / 'demo.kicad_pcb').unlink()
    now = tree(inputs)
    with pytest.raises(TargetError, match='already holds a design'):
        Workspace(inputs).__enter__()
    assert tree(inputs) == now and len(now) == len(INPUTS) + len(PROJECT) - 1
    assert left(inputs.parent) == []


def test_partial_files_edited_since_are_kept_with_the_recovery_data(inputs):
    killed(inputs, 3)
    edited, = [n for n in ('demo.kicad_sch',) if (inputs / n).exists()]
    with open(inputs / edited, 'a') as f:       # in place: the same file as the hard link
        f.write(' edited')
    with pytest.raises(PendingRecovery, match=edited):
        Workspace(inputs).__enter__()
    assert (inputs / edited).read_text().endswith('edited')
    assert len(left(inputs.parent)) == 1
    os.rename(inputs / edited, inputs / 'kept.txt')               # as the message says
    make(inputs)
    assert tree(inputs) == {**INPUTS, **PROJECT, 'kept.txt': '(kicad_sch) edited'}
    assert left(inputs.parent) == []


def replace(path, text):
    """Save a file as editors do: a new one in its place."""
    new = path.with_name(path.name + '.new')
    new.write_text(text)
    os.replace(new, path)


def refused(target, match):
    """The next build stops with everything as it is: the target, the journal, the staged files."""
    path, = target.parent.glob(workspace.PREFIX + '*')
    before = tree(target), tree(path)
    with pytest.raises(PendingRecovery, match=match):
        Workspace(target).__enter__()
    assert (tree(target), tree(path)) == before and (path / workspace.JOURNAL).exists()


@pytest.mark.parametrize('name', ['demo.kicad_sch', 'fp-lib-table'])
def test_an_identical_file_of_the_users_is_not_taken_back(inputs, name):
    """In place of a published file, or where none was published yet."""
    killed(inputs, 2)
    assert (inputs / name).exists() == (name == 'demo.kicad_sch')
    replace(inputs / name, PROJECT[name])
    refused(inputs, name)
    (inputs / name).unlink()
    make(inputs)
    assert tree(inputs) == {**INPUTS, **PROJECT} and left(inputs.parent) == []


def test_files_that_are_all_there_are_no_proof_of_completion(inputs):
    killed(inputs, len(PROJECT) - 1)
    write(inputs, {'demo.kicad_pro': '{"theirs": 1}'})
    refused(inputs, 'demo.kicad_pro')


def test_the_whole_project_there_is_complete_whoever_wrote_it(inputs):
    killed(inputs, len(PROJECT) - 1)
    write(inputs, {'demo.kicad_pro': PROJECT['demo.kicad_pro']})
    with pytest.raises(TargetError, match='already holds a design'):
        Workspace(inputs).__enter__()
    assert tree(inputs) == {**INPUTS, **PROJECT} and left(inputs.parent) == []


def test_recovery_does_not_follow_a_link(inputs, tmp_path):
    """The user moved the folder with a published file away and linked to it."""
    killed(inputs, len(PROJECT) - 1)
    os.rename(inputs / 'library', tmp_path / 'elsewhere')
    (inputs / 'library').symlink_to(tmp_path / 'elsewhere')
    before = tree(tmp_path / 'elsewhere')
    assert 'a/b.pretty/R.kicad_mod' in before
    refused(inputs, 'R.kicad_mod')
    assert tree(tmp_path / 'elsewhere') == before


def test_a_folder_replaced_by_a_link_during_publication(inputs, tmp_path, monkeypatch):
    elsewhere = tmp_path / 'elsewhere'

    def swap(src, dst):
        if dst.endswith('fp-lib-table'):
            os.rename(inputs / 'library', elsewhere)
            (inputs / 'library').symlink_to(elsewhere)
    wrap(monkeypatch, workspace, '_add', after=swap)
    with pytest.raises(PendingRecovery, match='R.kicad_mod'):
        make(inputs)
    assert tree(elsewhere) == {'vendor.step': INPUTS['library/vendor.step']}
    assert (elsewhere / 'a/b.pretty').is_dir()


H = workspace.hashlib.sha256(b'precious').hexdigest()


@pytest.mark.parametrize('journal', [
    '', '{"files": {"demo.kic', '[]', '{}', '{"files": {}}', '{"files": [], "dirs": []}',
    '{"files": {"a": null}, "dirs": []}', '{"files": {"a": "abc"}, "dirs": []}',
    '{"files": {}, "dirs": [1]}', '{"files": {}, "dirs": ["../empty"]}',
    *(json.dumps(dict(files={f: H}, dirs=[]))
      for f in ('../precious', 'library/../../precious', './notes.md', '', 'ABSOLUTE'))])
def test_a_damaged_journal_is_kept_and_not_acted_on(inputs, tmp_path, journal):
    precious = tmp_path / 'precious'
    precious.write_text('precious')
    (tmp_path / 'empty').mkdir()
    ws = Workspace(inputs).__enter__()
    os.makedirs(ws.ready)
    os.link(precious, os.path.join(ws.path, 'ready', 'precious'))      # as if it were ours
    with open(os.path.join(ws.path, workspace.JOURNAL), 'w') as f:
        f.write(journal.replace('ABSOLUTE', str(precious)))
    ws.__exit__()
    refused(inputs, 'damaged')
    assert precious.read_text() == 'precious' and (tmp_path / 'empty').is_dir()


def test_a_folder_the_user_makes_meanwhile_is_not_removed(inputs, monkeypatch):
    def race(path, data):
        if path.endswith(workspace.JOURNAL):
            (inputs / 'library/a').mkdir()
    wrap(monkeypatch, workspace, '_write', after=race)
    monkeypatch.setattr(workspace, '_add', failing(OSError('stop')))
    with pytest.raises(OSError, match='stop'):
        make(inputs)
    assert (inputs / 'library/a').is_dir() and not (inputs / 'library/a/b.pretty').exists()
    assert tree(inputs) == INPUTS and left(inputs.parent) == []


def test_copies_are_kept_as_nothing_proves_whose_they_are(inputs, monkeypatch):
    calls = []

    def full(a, b):
        calls.append(b)
        if len(calls) == 3:
            raise OSError('disk full')
    monkeypatch.setattr(os, 'link', failing(OSError('not supported')))
    wrap(monkeypatch, shutil, 'copyfileobj', after=full)
    with pytest.raises(PendingRecovery, match='demo.kicad_pcb, demo.kicad_sch'):
        make(inputs)
    assert tree(inputs) == {**INPUTS, **{f: PROJECT[f] for f in ('demo.kicad_pcb',
                                                                 'demo.kicad_sch')}}
    refused(inputs, 'demo.kicad_pcb, demo.kicad_sch')


def test_taking_back_can_be_interrupted_too(inputs, monkeypatch):
    """All files were there: what is left of them must not pass for a complete publication."""
    published, gone = [], []

    def stop(path):
        if str(path).endswith(workspace.JOURNAL):
            published.append(tree(inputs))
            raise OSError('stop')
        if published:
            if gone:
                raise KeyboardInterrupt
            gone.append(path)
    wrap(monkeypatch, os, 'unlink', before=stop)
    with pytest.raises(KeyboardInterrupt):
        make(inputs)
    monkeypatch.undo()
    assert published == [{**INPUTS, **PROJECT}] and gone == ['demo.kicad_pro']
    assert len(tree(inputs)) == len(INPUTS) + len(PROJECT) - 1
    with Workspace(inputs) as ws:
        assert any('took back' in n for n in ws.notes) and tree(inputs) == INPUTS


# ------------------------------------------------------------------ abandoned workspaces
def test_restart_cleans_what_is_abandoned_and_nothing_else(inputs, tmp_path):
    other = tmp_path / 'other'
    write(other, INPUTS)
    killed(other, 2)                                              # recovery data for `other`
    pending, = left(tmp_path)
    killed(tmp_path / 'third', 0, prefix='''
def stop(*a):
    os.kill(os.getpid(), signal.SIGKILL)
workspace.Workspace.publish = stop''')                            # abandoned, nothing pending
    abandoned, = set(left(tmp_path)) - {pending}
    write(tmp_path, {'.kh-build-mine/notes.txt': 'only the name',
                     '.kh-build-copy/' + workspace.OWNER:
                     (tmp_path / abandoned / workspace.OWNER).read_text()})
    (tmp_path / '.kh-build-link').symlink_to(tmp_path / abandoned)
    foreign = {'.kh-build-mine', '.kh-build-copy', '.kh-build-link'}
    with Workspace(tmp_path / 'busy') as running:
        busy = os.path.basename(running.path)
        assert any(abandoned in n for n in running.notes)
        with Workspace(inputs) as ws:
            assert set(left(tmp_path)) == foreign | {pending, busy, os.path.basename(ws.path)}
            assert any(pending in n and str(other) in n for n in ws.notes)
        assert os.path.isdir(running.work)
    os.unlink(tmp_path / '.kh-build-link')
    assert set(left(tmp_path)) == foreign - {'.kh-build-link'} | {pending}
    make(other)                                                   # its own target settles it
    assert tree(other) == {**INPUTS, **PROJECT} and pending not in left(tmp_path)


def test_cleaning_does_not_follow_links(target, tmp_path):
    write(tmp_path / 'precious', INPUTS)
    with Workspace(target) as ws:
        os.symlink(tmp_path / 'precious', os.path.join(ws.work, 'inputs'))
        os.symlink(tmp_path / 'precious', os.path.join(ws.path, 'inputs'))
    assert tree(tmp_path / 'precious') == INPUTS and left(tmp_path) == []


def test_a_workspace_that_cannot_be_removed_stays_known(target, monkeypatch):
    with Workspace(target) as ws:
        path = ws.path
        monkeypatch.setattr(shutil, 'rmtree', failing(OSError('busy')))
    assert any('could not be removed' in n for n in ws.notes)
    with open(os.path.join(path, workspace.OWNER)) as f:
        assert json.load(f)['mark'] == workspace.MARK
    monkeypatch.undo()
    with Workspace(target):
        assert not os.path.exists(path)
