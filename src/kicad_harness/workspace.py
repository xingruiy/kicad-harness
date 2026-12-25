"""The disposable folder `kh build` works in, and the one step that puts its result in place.

    with Workspace('demo') as ws:      # refuses a folder that already holds a design
        ...                            # make the project in ws.work
        ws.collect()                   # what may be published: ws.work -> ws.ready
        ws.publish()                   # ws.ready -> demo, whole or not at all

The workspace is a hidden folder beside the target, so that a new folder appears by one
rename.  A folder that exists (with datasheets, a kicad-harness.toml ...) takes the files one
by one instead: none is ever overwritten, the .kicad_pro comes last, and a journal in the
workspace says what to take back when that is cut short.  Leaving the `with` block removes
the workspace.

A run that was killed leaves its workspace behind.  The next run beside it removes it, if it
is one of ours (its owner file says so) and no process holds its lock.  One with a journal
holds recovery data: it stays until a run for the same target has taken the partial files
back.  A file is only removed with proof that this module put it there: it is the same file
(a hard link) as the one staged in the workspace, still has the published content, and no link
leads to it.  Without that for every file there, or with a journal that can't be trusted,
nothing is removed and the user is asked.

A workspace keeps unfinished work out of the project; it does not confine a program."""
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager

PREFIX = '.kh-build-'
MARK = 'kicad-harness build workspace'
OWNER, LOCK, JOURNAL = 'owner.json', 'lock', 'publish.json'

DESIGN = ('.kicad_pro', '.kicad_sch', '.kicad_pcb', '.kicad_dru')     # a design is there
TABLES = ('fp-lib-table', 'sym-lib-table')
# what KiCad and Python leave behind, and what belongs to a run: never published
LOCAL = ('*.kicad_prl', '*.lck', '~*', 'fp-info-cache', '_autosave-*', '#auto_saved_files#',
         '*-bak', '*.bak', '*-cache.lib', '.DS_Store', '*.py[cod]')
SCRIPTS = ('*.py', '*.pyw', '*.sh', '*.ipynb')
RUN_DIRS = ('gen', '__pycache__')


class TargetError(ValueError):
    """The target can't take a new project; nothing in it was changed."""


class PendingRecovery(RuntimeError):
    """An interrupted publication that can't be taken back without the user."""


# ------------------------------------------------------------------ the target
def existing_design(folder):
    """The files of a KiCad design in a folder and below, relative to it."""
    out = []
    for d, dirs, files in os.walk(folder):
        dirs[:] = sorted(x for x in dirs if x != '.git' and not x.startswith(PREFIX))
        out += [os.path.relpath(os.path.join(d, f), folder) for f in sorted(files)
                if f.lower().endswith(DESIGN) or f in TABLES]
    return out


def check_target(target):
    """Raise unless a new project can go to `target`, a real path."""
    parent, name = os.path.split(target)
    if not name or not os.path.isdir(parent):
        raise TargetError(f'{target}: no folder can be made there')
    if not os.path.lexists(target):
        return
    if not os.path.isdir(target):
        raise TargetError(f'{target} exists and is not a folder')
    found = existing_design(target)
    if found:
        more = f' and {len(found) - 3} more' if len(found) > 3 else ''
        raise TargetError(
            f'{target} already holds a design ({", ".join(found[:3])}{more}): `kh build` only '
            'makes new projects and never replaces one. Change this one in KiCad, or with '
            '`kh edit`')


# ------------------------------------------------------------------ ownership
def _lock(path):
    """A descriptor holding the lock file's lock until it is closed or its process ends;
    None when another process holds it, or the file system has no locks."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path, data):
    """Whole or not at all: a journal cut short would lose what it is there to say."""
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    os.replace(path + '.tmp', path)


def _owner(path):
    """The owner file of a workspace made here by this user, else {}.  A copy, or a folder
    that only has the name, isn't one."""
    if os.path.islink(path) or not os.path.isdir(path):
        return {}
    data = _read(os.path.join(path, OWNER))
    ours = (data.get('mark') == MARK and data.get('path') == os.path.realpath(path)
            and os.stat(path).st_uid == os.getuid())
    return data if ours else {}


def _remove(path):
    """Delete a workspace, its owner file last: one cut short here is still known as ours.
    Links are removed, never followed."""
    for name in sorted(os.listdir(path), key=lambda n: (n == OWNER, n == LOCK, n)):
        item = os.path.join(path, name)
        if os.path.isdir(item) and not os.path.islink(item):
            shutil.rmtree(item)
        else:
            os.unlink(item)
    os.rmdir(path)


def sweep(target):
    """Remove the abandoned workspaces beside `target`, after taking back what a killed
    publication left in it.  Returns what was done, as log lines."""
    parent, notes = os.path.dirname(target), []
    for name in sorted(os.listdir(parent)):
        path = os.path.join(parent, name)
        owner = _owner(path) if name.startswith(PREFIX) else {}
        if not owner:
            continue
        fd = _lock(os.path.join(path, LOCK))
        if fd is None:
            continue                         # a build that is still running
        try:
            if os.path.lexists(os.path.join(path, JOURNAL)):
                if owner.get('target') != target:
                    notes.append(f'kept {path}: it holds recovery data of an interrupted '
                                 f'publication to {owner.get("target")} (build there again to '
                                 'recover)')
                    continue
                notes.append(recover(path, target))
            _remove(path)
            notes.append(f'removed the abandoned workspace {name}')
        except OSError as e:
            notes.append(f'could not remove the abandoned workspace {name}: {e}')
        finally:
            os.close(fd)
    return notes


# ------------------------------------------------------------------ publication
def _files(folder):
    """The files below a folder, relative to it, the project file last."""
    out = [os.path.relpath(os.path.join(d, f), folder)
           for d, _, files in os.walk(folder) for f in files]
    return sorted(out, key=lambda f: (f.endswith('.kicad_pro'), f))


def _digest(path):
    """The hash of a regular file's content; None for anything else."""
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def _add(src, dst):
    """Put a file where there is none; FileExistsError when there is."""
    try:
        os.link(src, dst)
        return
    except FileExistsError:
        raise
    except OSError:
        pass                                 # no hard links here, or another file system
    with open(src, 'rb') as a, open(dst, 'xb') as b:
        try:
            shutil.copyfileobj(a, b)
            b.flush()
        except BaseException:
            if os.path.samestat(os.fstat(b.fileno()), os.lstat(dst)):
                os.unlink(dst)
            raise


@contextmanager
def _folder(root, rel=''):
    """A descriptor of the folder `rel` below `root`.  OSError when there is none, or when it,
    `root` or a folder between them is a link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in rel.split(os.sep) if rel else ():
            above, fd = fd, os.open(part, flags, dir_fd=fd)
            os.close(above)
        yield fd
    finally:
        os.close(fd)


# what is found where a file was to be published
OURS = 'ours'         # the file staged in `ready`, hard linked, as it was published
EDITED = 'edited'     # that file, with other content now
SAME = 'same'         # another file with the published content: the user's, or a copy we made
OTHER = 'other'       # anything else, also what can't be read or is behind a link


def _at(target, ready, rel, digest, take=False):
    """What is at `rel` of the target (see above), or None.  `take`: remove it if it is ours.
    `digest` is from before publication, as an edit also changes the staged file."""
    folder, name = os.path.split(rel)
    try:
        with _folder(ready, folder) as d:
            staged = os.stat(name, dir_fd=d, follow_symlinks=False)
    except (OSError, ValueError):
        staged = None                        # nothing to prove it with
    try:
        with _folder(target, folder) as d:
            if not stat.S_ISREG(os.stat(name, dir_fd=d, follow_symlinks=False).st_mode):
                return OTHER
            with open(name, 'rb', opener=lambda p, flags: os.open(
                    p, flags | os.O_NOFOLLOW, dir_fd=d)) as f:
                same = hashlib.sha256(f.read()).hexdigest() == digest
            found = os.stat(name, dir_fd=d, follow_symlinks=False)
            ours = staged and found.st_nlink > 1 and os.path.samestat(found, staged)
            if take and ours and same:
                os.unlink(name, dir_fd=d)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return OTHER
    return (OURS if same else EDITED) if ours else (SAME if same else OTHER)


def _take_back(target, ready, files):
    """Remove the published `files`, {file: hash}: all, or none if one there isn't provably
    ours.  Returns those that aren't.  The last one goes first: with it there, `recover` takes
    the publication for complete."""
    last_first = list(files.items())[::-1]
    for take in (False, True):
        kept = [f for f, digest in last_first
                if _at(target, ready, f, digest, take) not in (None, OURS)]
        if kept:
            return sorted(kept)
    return []


def _make_folder(target, rel, made):
    """Make a folder and note its identity in `made`, unless someone else made it meanwhile."""
    parent, name = os.path.split(rel)
    with _folder(target, parent) as d:
        try:
            os.mkdir(name, dir_fd=d)
        except FileExistsError:
            return
        made[rel] = os.stat(name, dir_fd=d, follow_symlinks=False)


def _remove_folders(target, made):
    """Remove the folders this process made that are still there and empty."""
    for rel, ours in reversed(made.items()):
        parent, name = os.path.split(rel)
        try:
            with _folder(target, parent) as d:
                if os.path.samestat(os.stat(name, dir_fd=d, follow_symlinks=False), ours):
                    os.rmdir(name, dir_fd=d)
        except OSError:
            pass                             # gone, or in use


def _journal(path):
    """(files, folders) of a journal; None unless it is whole and stays below the target."""
    data = {} if os.path.islink(path) else _read(path)
    files, dirs = data.get('files'), data.get('dirs')
    if not isinstance(files, dict) or not isinstance(dirs, list):
        return None
    below = all(isinstance(p, str) and not {'', '.', '..'} & set(p.split(os.sep))
                for p in [*files, *dirs])
    hashes = all(isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h) for h in files.values())
    return (files, dirs) if below and hashes else None


def recover(path, target):
    """Settle the publication a killed run left in `target`.  It was complete if every file has
    the published content, or if the last one is ours, whatever the user did since: they are
    put there in order.  Else the files are taken back.  The folders stay: nothing proves who
    made an empty one."""
    journal = os.path.join(path, JOURNAL)
    ready = os.path.join(path, 'ready', os.path.basename(target))
    plan = _journal(journal)
    if plan is None:
        raise PendingRecovery(
            f'{journal}, the record of an interrupted publication to {target}, is damaged. '
            f'Nothing was removed: look for unfinished files in {target}, then delete {path}')
    files, dirs = plan
    found = [_at(target, ready, f, digest) for f, digest in files.items()]
    if all(x in (OURS, SAME) for x in found) or found[-1] in (OURS, EDITED):
        os.unlink(journal)
        return f'the interrupted publication to {target} was complete'
    kept = _take_back(target, ready, files)
    if kept:
        raise PendingRecovery(_kept(target, kept, path))
    os.unlink(journal)
    return (f'took back the files of an interrupted publication to {target}'
            + (f'; folders it may have made are left: {", ".join(dirs)}' if dirs else ''))


def _kept(target, files, path):
    return (f'{target}: an interrupted build left files that changed since, or that can\'t be '
            f'told from yours: {", ".join(files)}. They are not deleted: move them away, then '
            f'build again. What was to be published is in {os.path.join(path, "ready")}')


def leave_out(rel):
    """Why a file of the workspace isn't published, or None."""
    *dirs, name = rel.split(os.sep)
    if any(d in RUN_DIRS or d.startswith('.') or d.endswith('-backups') for d in dirs):
        return 'belongs to the run'
    if any(fnmatch.fnmatchcase(name, p) for p in LOCAL):
        return 'local state'
    if any(fnmatch.fnmatchcase(name.lower(), p) for p in SCRIPTS):
        return 'a script'
    return None


class Workspace:
    """See the module.  `target`: the project folder to make.  Inside: `work`, the project
    being made, `ready`, what is published, and `check`, a copy of it to run KiCad on."""

    def __init__(self, target):
        self.target = os.path.realpath(target)
        self.path = self._fd = None
        self.notes = []

    def _sub(self, name):
        return os.path.join(self.path, name, os.path.basename(self.target))

    work = property(lambda self: self._sub('work'))
    ready = property(lambda self: self._sub('ready'))
    check = property(lambda self: self._sub('check'))

    @property
    def token(self):
        """A name found in every path into the workspace, however it is written."""
        return os.path.basename(self.path)

    def __enter__(self):
        if os.path.isdir(os.path.dirname(self.target)):
            self.notes = sweep(self.target)
        check_target(self.target)
        self.path = os.path.realpath(tempfile.mkdtemp(prefix=PREFIX,
                                                      dir=os.path.dirname(self.target)))
        try:
            self._fd = _lock(os.path.join(self.path, LOCK))
            _write(os.path.join(self.path, OWNER),
                   dict(mark=MARK, path=self.path, target=self.target))
            os.makedirs(self.work)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if not os.path.lexists(os.path.join(self.path, JOURNAL)):
                _remove(self.path)
        except OSError as e:
            self.notes.append(f'{self.path} could not be removed ({e}); the next build beside it '
                              'tries again')
        finally:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def collect(self):
        """Copy what may be published from `work` to `ready`, then delete `work`, so that
        nothing still finds a file there.  Returns [(file, why)] of those left out."""
        out = []
        for d, dirs, files in os.walk(self.work):
            for name in sorted(dirs + files):
                src = os.path.join(d, name)
                rel = os.path.relpath(src, self.work)
                why = leave_out(rel) if name in files else None
                if why:
                    out.append((rel, why))
                elif os.path.islink(src):
                    raise ValueError(f'{rel} is a symbolic link: copy the file into the project')
                elif name in files:
                    dst = os.path.join(self.ready, rel)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copyfile(src, dst)
        shutil.rmtree(self.work)
        return out

    def publish(self):
        """Put `ready` in place of the target: all of it, or nothing.  Returns the files added,
        relative to the target."""
        files = _files(self.ready)
        if os.path.lexists(self.target):
            return self._merge(files)
        try:
            os.rename(self.ready, self.target)
        except OSError as e:                 # made by someone else since __enter__
            raise TargetError(f'{self.target} can\'t be made: {e}') from e
        return files

    def _plan(self, files):
        """(files, folders) to add to the target, or TargetError for what is in the way."""
        check_target(self.target)
        there = lambda rel: os.path.join(self.target, rel)
        dirs = sorted({d for f in files for d in _parents(f)})
        bad = [d for d in dirs if os.path.lexists(there(d))
               and (os.path.islink(there(d)) or not os.path.isdir(there(d)))]
        new = [f for f in files if not os.path.lexists(there(f))]
        bad += [f for f in files if f not in new        # the user's own, brought in with add()
                and _digest(there(f)) != _digest(os.path.join(self.ready, f))]
        if bad:
            raise TargetError(f'{self.target}: {", ".join(bad)} would be replaced, or written '
                              'through a link. Move it away, or build into another folder')
        return new, [d for d in dirs if not os.path.lexists(there(d))]

    def _merge(self, files):
        new, dirs = self._plan(files)
        digests = {f: _digest(os.path.join(self.ready, f)) for f in new}
        journal, tried, made = os.path.join(self.path, JOURNAL), {}, {}
        _write(journal, dict(files=digests, dirs=dirs))
        try:
            for d in dirs:
                _make_folder(self.target, d, made)
            for f in new:
                tried[f] = digests[f]
                folder, name = os.path.split(f)
                with _folder(self.target, folder) as d:              # no link leads there
                    try:
                        _add(os.path.join(self.ready, f), os.path.join(self.target, f))
                    except FileExistsError as e:
                        del tried[f]         # someone else's
                        raise TargetError(f'{self.target}: {f} appeared during the build and '
                                          'is not replaced') from e
                    os.stat(name, dir_fd=d, follow_symlinks=False)   # nor did one meanwhile
            os.unlink(journal)
        except BaseException as e:
            if os.path.lexists(journal):
                kept = _take_back(self.target, self.ready, tried)
                if kept:                     # the journal and `ready` stay for the user
                    raise PendingRecovery(_kept(self.target, kept, self.path)) from e
                _remove_folders(self.target, made)
                os.unlink(journal)
            raise
        return new


def _parents(rel):
    """The folders above a relative path: a/b/c -> a, a/b."""
    parts = rel.split(os.sep)[:-1]
    return [os.sep.join(parts[:i + 1]) for i in range(len(parts))]
