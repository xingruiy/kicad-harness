"""What the harness records about a project: the state below, check results, input hashes and
hook sessions.  All of it is kept outside the project, in the user's cache folder (base()):

    <cache>/kicad-harness/projects/<name>-<id>/{state,checks,inputs,session-*}.json

<id> stands for the real path of the .kicad_pro (identity()), so a copy of a project, or one
that was moved, starts with nothing recorded.  Check results and hashes are used only while
the content they were made from is the same (gates.cache_key, inputs).

It is disposable.  Without it the checks run again, every confirm-rule is open and nothing is
waived or answered: a missing record never counts as an approval.  The checks themselves
(`kh check`) read none of it.  A decision that must outlive this machine belongs in [intent],
in an ERC or DRC exclusion's comment or in the project's own notes.

    {"version": 1, "project": "/boards/amp/amp.kicad_pro", "stage": "schematic",
     "done":      {"process": {"at": ..., "inputs": ...}},
     "confirmed": {"S4": {"how": ..., "at": ..., "stage": ..., "inputs": ...}},
     "waived":    {"S3": {"reason": ..., "match": ..., "at": ...}},
     "questions": [{"id": 1, "stage": ..., "rule": ..., "text": ..., "asked": ...,
                    "answer": null, "answered": null}],
     "history":   [{"at": ..., "event": ..., "stage": ..., "detail": ...}]}

`inputs` is the content hash of the stage when it was recorded (harness.inputs).
"""
import copy
import datetime
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile

from ..rules import STAGES

ENV = 'KICAD_HARNESS_CACHE'         # another cache folder than the user's (an absolute path)
FILE = 'state.json'
VERSION = 1                         # of state.json: no other is read


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def stamp(seconds):
    """The time that now() gives, of a time in seconds."""
    return datetime.datetime.fromtimestamp(seconds).astimezone().isoformat(timespec='seconds')


def base():
    """The folder all records go in: $KICAD_HARNESS_CACHE, else kicad-harness/ in
    $XDG_CACHE_HOME or the system's cache folder of the user."""
    given = os.environ.get(ENV)
    if given:
        if not os.path.isabs(given):
            raise ValueError(f'{ENV}={given}: give an absolute path')
        return given
    xdg = os.environ.get('XDG_CACHE_HOME', '')
    home = '~/Library/Caches' if sys.platform == 'darwin' else '~/.cache'
    return os.path.join(xdg if os.path.isabs(xdg) else os.path.expanduser(home), 'kicad-harness')


def _project(project):
    """A loaded project of a path, or of one loaded already."""
    from ..project import ProjectPaths, load_project
    return project if isinstance(project, ProjectPaths) else load_project(project)


def identity(project):
    """What tells one project from another: the real path of its .kicad_pro."""
    p = _project(project)
    return os.path.join(os.path.realpath(p.kicad_dir), p.config.name + '.kicad_pro')


def folder(project):
    """The folder of a project's records.  ValueError where it would be in the project."""
    p = _project(project)
    key = identity(p)
    name = re.sub(r'[^\w.-]', '_', p.config.name)[:40]
    path = os.path.join(base(), 'projects',
                        f'{name}-{hashlib.sha256(key.encode()).hexdigest()[:16]}')
    if (os.path.realpath(path) + os.sep).startswith(os.path.realpath(p.root) + os.sep):
        raise ValueError(f'{path}: the records of a project are not kept in it; set {ENV} to a '
                         f'folder outside {p.root}')
    return path


def cache_path(project, name):
    return os.path.join(folder(project), name)


def read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    """Write atomically (a temp file renamed over the old one), so a hook running at the
    same time never reads half a file."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix='.tmp-', suffix='.json')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, sort_keys=False)
            f.write('\n')
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_cache(project, name, data):
    """Keep results that can be made again.  False when the cache folder can't be written (a
    sandbox, a full disk): the caller goes on without it."""
    path = cache_path(project, name)
    try:
        write_json(path, data)
    except OSError:
        return False
    return True


class State:
    """The state of a project (a path, or one loaded already).  One without a state file is at
    the process stage with nothing recorded; the file is written on the first save()."""

    def __init__(self, project, data=None):
        self.project = _project(project)
        self.path = cache_path(self.project, FILE)
        self._snapshot = copy.deepcopy(data)
        self.data = data or {}
        d = self.data
        d.setdefault('version', VERSION)
        d.setdefault('project', identity(self.project))
        d.setdefault('stage', STAGES[0])
        for k in ('done', 'confirmed', 'waived'):
            d.setdefault(k, {})
        for k in ('questions', 'history'):
            d.setdefault(k, [])

    @classmethod
    def load(cls, project):
        project = _project(project)
        path = cache_path(project, FILE)
        data = read_json(path, None)
        if data is None and os.path.exists(path):
            raise ValueError(f'{path} is not valid JSON: fix or remove it')
        if data and data.get('version', VERSION) != VERSION:
            raise ValueError(f'{path} holds records of version {data["version"]}, and this '
                             f'kicad-harness reads {VERSION}: update it, or remove the file to '
                             'start with nothing recorded')
        return cls(project, data)

    @property
    def exists(self):
        return os.path.exists(self.path)

    def save(self):
        """Write the state, or raise: a confirmation or waiver that isn't kept is none."""
        try:
            return self._save()
        except OSError as e:
            raise RuntimeError(f'not recorded: {self.path} can\'t be written ({e}). ' + (
                'Ask to run this command outside the sandbox: the hooks, which hold this session '
                'to the gates, read the records there and nowhere else'
                if os.environ.get('CODEX_THREAD_ID') else
                f'Set {ENV} to a folder that can be')) from e

    def _save(self):
        # Lock a stable file, since atomic replacement changes the state file's inode.
        lock = cache_path(self.project, 'state.lock')
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        with open(lock, 'a') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                with open(self.path, encoding='utf-8') as current:
                    snapshot = json.load(current)
            except FileNotFoundError:
                snapshot = None
            if snapshot != self._snapshot:
                raise RuntimeError('project state changed during this operation. '
                                   'Reload the latest state and retry.')
            write_json(self.path, self.data)
            self._snapshot = copy.deepcopy(self.data)
        return self.path

    # ---------------------------------------------------------------- views
    @property
    def stage(self):
        return self.data['stage']

    @stage.setter
    def stage(self, value):
        if value not in STAGES:
            raise ValueError(f'no stage {value!r}; stages: {", ".join(STAGES)}')
        self.data['stage'] = value

    @property
    def confirmed(self):
        return self.data['confirmed']

    @property
    def waived(self):
        return self.data['waived']

    @property
    def done(self):
        return self.data['done']

    @property
    def questions(self):
        return self.data['questions']

    def open_questions(self, stages=None):
        return [q for q in self.questions if q.get('answer') is None
                and (stages is None or q.get('stage') in stages)]

    def log(self, event, stage=None, **detail):
        row = dict(at=now(), event=event, stage=stage or self.stage)
        if detail:
            row['detail'] = detail
        self.data['history'].append(row)
