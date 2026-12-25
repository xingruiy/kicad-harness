"""Where an edit works: on a project's saved files (Headless), or on the board that is open in
an editor (Live).  open_session() finds out who has the project open and picks one; each
gives a verified snapshot to edit, and says again before writing whether it still holds.

A live edit is only made with operations that were shown to work in the real editor of that
KiCad version, its undo included (LIVE_PROVEN).  A headless server can't show that, so
without an entry there the user is asked to save and close (NeedsClose), and the edit starts
again from the saved files."""
import glob
import os
import shutil
from dataclasses import dataclass, field

from . import workspace
from .changes import Document, Stale, Unsupported, apply, compare, differences
from .harness import inputs
from .sexpr import parse

# {('board', (11, 0, 0)): {operations}} shown to work in the real editor of that version
LIVE_PROVEN = {}
LIVE_NEEDS = ('snapshot', 'update', 'remove', 'push', 'drop', 'undo')
SOCKET_DIRS = ('/tmp/kicad', '~/.var/app/org.kicad.KiCad/cache/tmp/kicad')
SKIP_DIRS = ('__pycache__', 'node_modules')                 # no part of a KiCad project
OPEN_FIX = 'save it, close it in KiCad and run the edit again: it starts from the saved files'


class NeedsClose(RuntimeError):
    """The user has to save and close first.  `blockers`: what is open, or not clear; `journal`:
    of an interrupted edit that waits for that too."""

    def __init__(self, blockers, journal=None):
        super().__init__('; '.join(b['message'] for b in blockers))
        self.blockers, self.journal = blockers, journal


class NoEditor(ValueError):
    """--mode live, and no editor has the project open."""


class RecoveryRequired(RuntimeError):
    """What was written could not be taken back safely.  `steps`: what the user does."""

    def __init__(self, message, steps, journal=None):
        super().__init__(message)
        self.steps, self.journal = steps, journal


def blocker(kind, message, fix, paths=(), **more):
    return dict(kind=kind, message=message, fix=fix, paths=list(paths), **more)


# ------------------------------------------------------------------ who has it open
def sockets():
    """The API sockets of the KiCads that may be running, KICAD_API_SOCKET's first."""
    found = [os.environ.get('KICAD_API_SOCKET', '').removeprefix('ipc://')]
    for d in SOCKET_DIRS:
        found += sorted(glob.glob(os.path.join(os.path.expanduser(d), '*.sock')))
    return list(dict.fromkeys(os.path.realpath(s) for s in found if s))


def _same(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.realpath(a) == os.path.realpath(b)


def has_open(p, editor):
    """Whether an editor's document is project p's: the same folder and project name, and for
    a board its file, for a sheet a place in the hierarchy.  Never by name alone: another
    folder can hold a project of the same name."""
    if not editor.folder or not _same(editor.folder, p.kicad_dir):
        return False
    if editor.kind == 'board':
        return editor.file == os.path.basename(p.board)
    places = [uuids for _, uuids, _ in _sheets(p)]
    return editor.name == p.config.name and (
        not editor.sheet or not places or editor.sheet in places)


@dataclass
class Ownership:
    """What shows that project p is open somewhere; `clear` when nothing does."""
    p: object
    editors: list = field(default_factory=list)        # ipc.Editor of its documents
    locks: dict = field(default_factory=dict)          # {document: its lock file}
    unsaved: dict = field(default_factory=dict)        # {document: an autosave beside it}
    silent: list = field(default_factory=list)         # (why) an editor can't be asked

    @property
    def clear(self):
        return not (self.editors or self.locks or self.unsaved or self.silent)

    def rel(self, path):
        return os.path.relpath(path, self.p.root)

    def document(self, editor):
        if editor.kind == 'board':
            return self.p.board
        file = next((f for _, uuids, f in _sheets(self.p) if uuids == editor.sheet), None)
        return os.path.join(self.p.kicad_dir, file) if file else self.p.schematic

    def blockers(self):
        open_ = dict.fromkeys(self.document(e) for e in self.editors)
        out = [blocker('open', f'{self.rel(d)} is open in KiCad', OPEN_FIX, [d]) for d in open_]
        out += [blocker('open', f'{self.rel(d)} is locked ({os.path.basename(lock)}): KiCad has '
                        'it open, or left the lock behind in a crash',
                        f'{OPEN_FIX}. With no KiCad running, delete {lock}', [d])
                for d, lock in self.locks.items() if d not in open_]
        out += [blocker('unsaved', f'{self.rel(d)}: {os.path.basename(f)} holds edits that were '
                        'never saved', 'open it in KiCad and save or discard them, then close it',
                        [d]) for d, f in self.unsaved.items() if d not in open_]
        out += [blocker('unclear', f'a KiCad is running and does not say what it has open: {why}',
                        'finish what it is doing (a dialog, a check) or close it, and run the '
                        'edit again', self.documents()) for why in self.silent]
        return out

    def documents(self):
        return [f for f in _documents(self.p) if os.path.exists(f)]

    def live_problem(self):
        """Why the open project can't be edited where it is open, or None."""
        if self.silent:
            return 'an editor does not answer'
        if [e.kind for e in self.editors] != ['board']:
            return 'a live edit needs the board open in one editor, and no sheet: sheets are ' \
                   'not edited over IPC, and their unsaved edits can not all be read'
        other = [d for d in self.locks if d.endswith('.kicad_sch')]
        if other:
            return f'{self.rel(other[0])} is open where it can not be read'
        return live_gap(self.editors[0])


def live_gap(editor):
    """What isn't proven of an editor's operations, or None."""
    proven = LIVE_PROVEN.get((editor.kind, editor.version), ())
    gap = [op for op in LIVE_NEEDS if op not in proven]
    version = '.'.join(map(str, editor.version))
    return f'changes in the open {editor.kind} editor of KiCad {version} are not proven to be ' \
           f'safe ({", ".join(gap)})' if gap else None


def _sheets(p):
    """p.sheets; none when one can't be read, as an edit that was cut short can leave it."""
    try:
        return p.sheets
    except (AssertionError, IndexError, ValueError):
        return []


def _documents(p):
    """The files KiCad locks and an edit writes: the board, the sheets, the project file."""
    stem = os.path.join(p.kicad_dir, p.config.name)
    sheets = [os.path.normpath(os.path.join(p.kicad_dir, f)) for _, _, f in _sheets(p)]
    return list(dict.fromkeys([p.board, *sheets, stem + '.kicad_pro']))


def ownership(p, also=()):
    """The Ownership of project p: KiCad's lock files and autosaves beside its documents, and
    what the running editors say they have open.  `also`: more files to look beside, for a
    project whose sheets don't say which they are."""
    from .pcb import ipc
    out = Ownership(p)
    for path in dict.fromkeys([*_documents(p), *also]):
        folder, name = os.path.split(path)
        lock, auto = (os.path.join(folder, n) for n in (f'~{name}.lck', f'_autosave-{name}'))
        if os.path.lexists(lock):
            out.locks[path] = lock
        if os.path.exists(auto):
            out.unsaved[path] = auto
    found, silent = ipc.editors(sockets())
    out.silent = [f'{socket}: {why}' for socket, why in silent]
    for e in found:
        if has_open(p, e):
            out.editors.append(e)
            continue
        if not e.folder and e.file == os.path.basename(p.board):
            out.silent.append(f'{e.socket}: it has a {e.file} open and does not say from where')
        e.close()
    return out


# ------------------------------------------------------------------ the snapshot
def stage(p, folder):
    """Copy project p to `folder` as far as KiCad and the checks read it, and make sure that
    nothing was written meanwhile.  KiCad leaves files beside the ones it opens, so it only
    ever opens copies.  Returns the Project of the copy."""
    from .project import config_file, load_project
    apart = {os.path.normpath(p.path(x)) for x in (
        p.config.datasheets, p.config.docs, p.config.fab.output)} - {p.root, p.kicad_dir}

    def ignore(d, names):
        return [n for n in names if n.startswith('.') or n.endswith('-backups') or n in SKIP_DIRS
                or os.path.join(d, n) in apart or workspace.leave_out(n) == 'local state']
    before = inputs.sources(p)
    shutil.copytree(p.root, folder, ignore=ignore, ignore_dangling_symlinks=True)
    pro = os.path.join(folder, os.path.relpath(p.kicad_dir, p.root), p.config.name + '.kicad_pro')
    staged = load_project(folder if config_file(folder) else pro)
    if not before == inputs.sources(staged) == inputs.sources(p):
        raise Stale(f'{p.root} changed while it was read: run the edit again')
    return staged


def read(path):
    """A file's text as it is, line ends included."""
    with open(path, encoding='utf-8', newline='') as f:
        return f.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(text)


def definitions(p):
    """{file: text} of the symbol libraries and footprints of project p's own, relative to its
    root: what ctx.library may change."""
    out = {}
    for lib in [*p.fp_libs.values(), *p.sym_libs.values()]:
        if os.path.normpath(lib).startswith(p.root + os.sep):
            for path in [lib] if os.path.isfile(lib) else sorted(
                    glob.glob(os.path.join(glob.escape(lib), '*.kicad_*'))):
                if path.endswith(('.kicad_sym', '.kicad_mod')):
                    out[os.path.relpath(path, p.root)] = read(path)
    return out


class Headless:
    """An edit of the saved files.  Nothing may have them open, from start to end."""
    mode = 'headless'

    def __init__(self, p):
        self.p, self.documents = p, []

    def snapshot(self, folder):
        """Stage the project in `folder`.  Returns (its Project, {document: text}); the
        fingerprints are in `documents`."""
        staged = stage(self.p, folder)
        self.documents = self._documents(staged)
        return staged, {d.path: read(os.path.join(folder, d.path)) for d in self.documents
                        if d.type in ('board', 'sheet')}

    def _documents(self, staged):
        places = {}
        for _, uuids, file in staged.sheets:
            rel = os.path.relpath(os.path.join(staged.kicad_dir, file), staged.root)
            places.setdefault(rel, []).append(uuids)
        return [Document(path=path, type=kind, fingerprint=sha, sheets=places.get(path, []))
                for path, (kind, sha) in inputs.sources(staged).items()]

    def recheck(self):
        """Stale or NeedsClose unless the project is still as the snapshot has it, and nobody
        opened it."""
        own = ownership(self.p)
        if not own.clear:
            raise NeedsClose(own.blockers())
        self.verify()

    def verify(self):
        then = {d.path: d.fingerprint for d in self.documents if d.source == 'disk'}
        now = {path: sha for path, (_, sha) in inputs.sources(self.p).items()
               if path not in {d.path for d in self.documents if d.source == 'live'}}
        changed = inputs.changed(then, now)
        if changed:
            raise Stale(f'changed since the edit was made from it: {", ".join(changed)}')

    def cannot(self, changes, folder):
        """Why this session can't make the changes to the snapshot in `folder`, or None."""
        return None

    def close(self):
        pass


class Live(Headless):
    """An edit of the board in an open editor, as one commit that one undo takes back.  The
    user saves."""
    mode = 'live'

    def __init__(self, p, editor):
        super().__init__(p)
        self.editor, self.text = editor, None
        self.board = os.path.relpath(p.board, p.root)

    def snapshot(self, folder):
        staged = stage(self.p, folder)
        self.text = self.editor.text()
        if self.text != self.editor.text():
            raise Stale(f'{self.board} changed while it was read: run the edit again')
        write(staged.board, self.text)
        self.documents = self._documents(staged)
        for d in self.documents:
            if d.path == self.board:
                d.source = 'live'
        return staged, {d.path: read(os.path.join(folder, d.path)) for d in self.documents
                        if d.type in ('board', 'sheet')}

    def recheck(self):
        """The whole board counts, not the items the edit touches: the checks ran on it all."""
        own = ownership(self.p)
        for e in own.editors:
            e.close()
        if [(e.socket, e.kind) for e in own.editors] != [(self.editor.socket, 'board')] \
                or own.live_problem():
            raise NeedsClose(own.blockers() or [blocker(
                'open', f'{self.board} is not open in the editor any more', OPEN_FIX,
                [self.p.board])])
        self.verify()
        self._unchanged()

    def _unchanged(self):
        if self.editor.text() != self.text:
            raise Stale(f'{self.board} was edited in KiCad since the edit was made from it')

    def _ours_alone(self, changes):
        """Stale when the board has a change besides those of the open commit.  KiCad shows a
        text's at once and a footprint's or a removal only when it is pushed."""
        found = compare(parse(self.text), parse(self.editor.text()), self.board)
        extra = differences(found, changes)[1]
        if extra:
            raise Stale(f'{self.board} was edited in KiCad meanwhile: {"; ".join(extra)}')

    def cannot(self, changes, folder):
        """Also what KiCad would change besides, found out on a private copy: a commit is one
        thing to undo, but a wrong one is on the user's board first."""
        from . import tools
        from .pcb import ipc
        why = next(filter(None, map(ipc.unsupported, changes)), None)
        if why:
            return why
        try:
            before, after = ipc.rehearse(os.path.join(folder, self.board), tools.kicad_command(),
                                         changes)
            missing, extra = differences(compare(parse(before), parse(after), self.board), changes)
        except (RuntimeError, Unsupported, Stale) as e:
            return f'KiCad does not take the change in a rehearsal: {e}'
        if missing or extra:
            return 'in a rehearsal KiCad ' + ' and '.join(filter(None, [
                missing and f'does not keep {"; ".join(missing)}',
                extra and f'changes {"; ".join(extra)} too']))

    def close(self):
        self.editor.close()

    def commit(self, changes, message='kh edit'):
        """Make the changes as one commit, and read the board again to see that they are what
        changed.  Returns notes.  Whatever fails before the push drops the commit."""
        from .pcb import ipc
        self._unchanged()
        try:
            commit = self.editor.begin()
        except ipc.EditorRefused:             # it says that none is open
            raise
        except BaseException as e:            # one may be, and would take the user's next edits in
            self._cancel(None, changes, e)
            raise
        try:
            self.editor.make(changes)
            self._ours_alone(changes)
        except BaseException as e:
            self._cancel(commit, changes, e)
            raise
        try:
            self.editor.push(commit, message)
        except BaseException as e:             # it may have arrived all the same
            return self._settle(commit, changes, e)
        return self._look(changes)

    def _cancel(self, commit, changes, cause):
        """Drop an open commit (None: whose id was lost), and see that nothing of it is on the
        board.  Returns whether KiCad had it open; RecoveryRequired when it doesn't say, as it
        may be pending still."""
        from .pcb import ipc
        pending = True
        try:
            if not isinstance(cause, (Stale, ipc.EditorRefused)):
                self.editor.reconnect()        # what was asked last may still be answered
            try:
                self.editor.drop(commit)
            except ipc.EditorRefused as e:
                if not e.invalid:
                    raise
                pending = False                # pushed, or gone with the editor's restart
        except (ipc.EditorLost, ipc.EditorRefused) as e:
            raise RecoveryRequired(
                f'{self.board}: the editor does not say whether the edit was made or cancelled '
                f'({e})', self._steps()) from cause
        ours = {c.uuid for c in changes}
        if pending and any(c.uuid in ours for c in self._found()):
            raise RecoveryRequired(f'{self.board}: the edit was cancelled, and what it touches '
                                   'is not as it was', self._steps()) from cause
        return pending

    def _settle(self, commit, changes, cause):
        """After a push without a good answer.  Dropping the commit tells whether it had
        arrived: then there is none any more, and the board is read.  Never a second push, and
        never an undo, which could take back an edit of the user's."""
        from .pcb import ipc
        if self._cancel(commit, changes, cause) or not self._found():
            raise ipc.EditorRefused(f'{self.board}: the commit was not made ({cause}); the '
                                    'board does not have it') from cause
        return ['the answer to the commit was lost: found on the board', *self._look(changes)]

    def _found(self):
        """[Change] on the board since the snapshot, whoever made them."""
        from .pcb import ipc
        try:
            return compare(parse(self.text), parse(self.editor.text()), self.board)
        except (Unsupported, ipc.EditorLost, ipc.EditorRefused) as e:
            raise RecoveryRequired(f'{self.board}: what changed can not be told: {e}',
                                   self._steps()) from e

    def _look(self, changes):
        """Read the board after the push.  Edits of the user's that came in between are kept."""
        missing, extra = differences(self._found(), changes)
        if missing:
            raise RecoveryRequired(f'{self.board}: after the commit the board does not have '
                                   f'{"; ".join(missing)}', self._steps())
        return [f'also changed meanwhile, not by this edit: {x}' for x in extra]

    def _steps(self):
        return [f'Look at {self.board} in the open editor. Nothing was saved: the file on disk '
                'is as it was.',
                'If the edit is there and unwanted, and it is the last entry of the undo list '
                '("kh edit"), undo it; with later edits of yours after it, change it back by hand.',
                'Then save and close the board, and run the edit again.']


def open_session(p, mode='auto'):
    """The Headless or Live session for project p.  NeedsClose when it is open and can't be
    edited there; `mode`: auto, headless or live."""
    own = ownership(p)
    if own.clear:
        if mode == 'live':
            raise NoEditor(f'no editor has {p.config.name} of {p.kicad_dir} open: use --mode '
                           'headless')
        return Headless(p)
    why = own.live_problem() if mode != 'headless' else None
    if mode != 'headless' and why is None:
        return Live(p, own.editors[0])
    for e in own.editors:
        e.close()
    found = own.blockers()
    if why:
        found.append(blocker('unproven', why, OPEN_FIX, own.documents()))
    raise NeedsClose(found)


def candidate(folder, texts, changes):
    """Make a change set in a staged project.  Returns the documents written."""
    out = []
    for path in dict.fromkeys(c.document for c in changes):
        if path not in texts:
            raise Stale(f'{path} is not in the project')
        write(os.path.join(folder, path), apply(texts[path], [
            c for c in changes if c.document == path]))
        out.append(path)
    return out


# ------------------------------------------------------------------ what this KiCad can do
def capabilities():
    """What edits can use, by editor and operation, for `kh doctor --json`.  headless: tried now
    on a board and a sheet made for it; live: shown before in this version's real editor."""
    from importlib import metadata

    from . import tools
    version = tools.kicad_version()
    out = dict(kicad='.'.join(map(str, version)) if version else None,
               kicad_python=metadata.version('kicad-python'), editors={}, error=None)
    try:
        from .pcb import ipc
        found = ipc.probe(tools.kicad_command())
    except (tools.ToolMissing, RuntimeError, OSError, ImportError) as e:
        out['error'], found = str(e), {}
    row = lambda why: dict(ok=why is None, **({'reason': why} if why else {}))
    for kind in ('board', 'sheet'):
        proven = LIVE_PROVEN.get((kind, version), ())
        out['editors'][kind] = dict(
            headless={op: row(why) for op, why in found.get(kind, {}).items()},
            live={op: row(None if op in proven else 'not proven in the real editor of this '
                          'version') for op in LIVE_NEEDS})
    reads = [found.get(k, {}).get('snapshot', 'not tried') is None for k in ('board', 'sheet')]
    live = all(x['ok'] for x in out['editors']['board']['live'].values())
    out['edit'] = dict(headless=all(reads), live=live, open_projects=(
        'edited in the board editor' if live else 'needs_close: save and close first'))
    return out
