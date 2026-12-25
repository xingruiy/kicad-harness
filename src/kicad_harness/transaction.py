"""`kh edit`: change items of an existing KiCad project, checked against what it was before, and
written whole or taken back.

    kh edit . --script - --dry-run --json <<'EOF' > edit.json
    def edit(ctx):
        ctx.set('R1', 'Value', '11k')
    EOF
    kh edit . --changes edit.json          # what was reviewed, without running the script again

run() goes through: who has the project open (session.py), a staged snapshot, the script once,
the change set it made (changes.py), that change set on a second copy, the checks of both
copies, and only then the project.  A dry run stops before the last step and is otherwise the
same.  The script is trusted: it runs in this process with the user's rights.

Files are replaced one by one, so a crash can leave some replaced and some not.  Before the
first one, a journal in a hidden folder beside the project (.kh-edit-*) holds the originals,
the new files and their hashes, and it says how far the replacing got.  An edit is `applied`
once KiCad has read every new file back and the whole project is still what was checked.  The
next run takes an unfinished edit back; one that only lacked that last look gets it.  It only
ever removes what is byte for byte what it wrote: a file that someone saved since stays, and
the user is told how to settle it."""
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout, suppress
from contextvars import copy_context
from dataclasses import dataclass, field

from . import changes as C, rules, workspace as W
from .generation import BuildFailed, failures, program
from .harness import gates, inputs
from .project import config_file, load_project
from .schematic import Uses
from .session import (
    NeedsClose,
    NoEditor,
    RecoveryRequired,
    blocker,
    candidate,
    definitions,
    open_session,
    ownership,
    read,
    write,
)
from .sexpr import find_all, parse, parse_nodes
from .tools import ToolMissing, kicad_command

PREFIX = '.kh-edit-'
MARK = 'kicad-harness edit journal'
OK = ('preview', 'applied', 'unchanged')
STATUSES = OK + ('needs_close', 'stale_input', 'validation_failed', 'needs_repair',
                 'recovery_required', 'rejected', 'failed')
STAGES = ('schematic', 'footprints', 'placement', 'routing')     # the rules an edit is held to


@dataclass
class Result:
    """What `kh edit --json` prints.  Only `applied` says that the project has the changes: all
    of them, read back.  `checks.result` is pass, partial (nothing wrong in what ran; see
    checks.coverage for what did not) or fail.  `sync` is there when the edit used
    ctx.pcb.sync(): the delta and the handoff (pcb.sync.Synced; no handoff when the sync was
    refused).  `repair` when it used ctx.pcb.move() or repair() (pcb.repair.Report), with the
    handoff if there was no sync.  `needs_repair`: new parts or copper of the handoff are not
    settled, or the last repair was blocked, and nothing is written."""
    status: str = 'failed'
    mode: str = None
    documents: list = field(default_factory=list)       # changes.Document
    changes: list = field(default_factory=list)         # changes.Change
    checks: dict = field(default_factory=dict)
    blockers: list = field(default_factory=list)        # dict(kind, message, fix, paths)
    recovery: dict = field(default_factory=dict)        # journal, steps, notes, undo
    delta: object = None                                # pcb.sync.Delta
    handoff: object = None                              # pcb.sync.Handoff
    repair: object = None                               # pcb.repair.Report
    root: str = None                                    # the project's; not in the JSON

    @property
    def ok(self):
        return self.status in OK

    def as_dict(self):
        out = dict(status=self.status, mode=self.mode,
                   documents=[d.model_dump() for d in self.documents],
                   changes=[c.model_dump(exclude_none=True) for c in self.changes],
                   checks=self.checks, blockers=self.blockers, recovery=self.recovery)
        left = dict(handoff=self.handoff and self.handoff.model_dump())
        if self.delta is not None:
            out['sync'] = dict(delta=self.delta.model_dump(), **left)
        if self.repair is not None:
            out['repair'] = {**self.repair.model_dump(), **(left if self.delta is None else {})}
        return out

    def text(self):
        lines = [self.status + (f' ({self.mode})' if self.mode else '')]
        shown = self.changes
        if self.delta is not None:         # it says what the many changes of the board come to
            shown = [c for c in self.changes if not c.document.endswith('.kicad_pcb')]
            lines += ['  ' + x for x in self.delta.text().split('\n')]
        if self.repair is not None:
            shown = [c for c in shown if not c.document.endswith('.kicad_pcb')]
            lines += ['  ' + x for x in self.repair.text().split('\n')]
        if len(shown) < len(self.changes):
            lines.append(f'  {len(self.changes) - len(shown)} items of the board change')
        lines += ['  ' + c.text().replace('\n', '\n  ') for c in shown]
        if self.checks:
            lines.append(f'  checks: {self.checks["result"]}')
            lines += [f'    not checked: {c["rule"]}: {c["reason"]}'
                      for c in self.checks['coverage']['missing']]
        lines += [f'  {b["kind"].upper()} {b["message"]}\n    -> {b["fix"]}' for b in self.blockers]
        lines += [f'  {x}' for x in self.recovery.get('notes', [])]
        lines += [f'  {i}. {x}' for i, x in enumerate(self.recovery.get('steps', []), 1)]
        if 'undo' in self.recovery:
            lines.append(f'  {self.recovery["undo"]}')
        return '\n'.join(lines)


# ------------------------------------------------------------------ the journal
def _sha(path):
    return W._digest(path)


def _sync(path, data):
    with open(path, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _copy_file(source, path):
    """A copy that is on the disk, whatever happens next."""
    shutil.copy2(source, path)
    _flush(path)


def _flush(path):
    """Have a file, or the names in a folder, on the disk; not every file system does it."""
    with suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


# why a file is not put back
THEIRS = 'saved by someone else after the edit wrote it, and kept as it is'
LOST = 'left as it is, as the journal has no sound copy of it from before the edit'
MOVED = 'its folder is a link now, and what it leads to is kept as it is'


class Journal:
    """The record of one publication, and the files to settle it with, in a folder of its own
    beside the project: `originals`, `candidates`, `displaced` (what stood in the project when
    a file was replaced) and `withdrawn` (what stood there when one was put back).  `proof`:
    what shows that a publication is complete (proved())."""

    def __init__(self, path, root, state='prepared', rows=(), proof=None):
        self.path, self.root, self.state, self.rows = path, root, state, list(rows)
        self.proof, self._fd = proof, None

    @classmethod
    def make(cls, root):
        path = os.path.realpath(tempfile.mkdtemp(prefix=PREFIX, dir=os.path.dirname(root)))
        j = cls(path, root)
        j._fd = W._lock(os.path.join(path, W.LOCK))
        _sync(os.path.join(path, W.OWNER),
              json.dumps(dict(mark=MARK, path=path, target=root)).encode())
        return j

    def file(self, kind, rel):
        path = os.path.join(self.path, kind, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return path

    def target(self, row):
        return os.path.join(self.root, row['path'])

    def save(self, state=None):
        self.state = state or self.state
        path = os.path.join(self.path, W.JOURNAL)
        _sync(path + '.tmp', json.dumps(dict(state=self.state, files=self.rows, proof=self.proof),
                                        indent=2).encode())
        os.replace(path + '.tmp', path)
        _flush(self.path)

    def stage(self, rel, expected, text):
        """Keep the file as it is, and put its replacement ready.  Stale if it isn't what the
        edit was made from."""
        path = os.path.join(self.root, rel)
        if os.path.realpath(path) != path or not os.path.isfile(path):
            raise C.Unsupported(f'{rel} is a link, or in a linked folder: edit the project it '
                                'leads to')
        if os.stat(os.path.dirname(path)).st_dev != os.stat(self.path).st_dev:
            raise OSError(f'{rel} is on another file system than {self.path}: it could not be '
                          'replaced in one step')
        old, new = (self.file(kind, rel) for kind in ('originals', 'candidates'))
        _copy_file(path, old)
        if _sha(old) != expected:
            raise C.Stale(f'{rel} changed since the edit was made from it')
        _sync(new, text.encode('utf-8'))
        shutil.copymode(path, new)
        for x in (old, new):
            _flush(os.path.dirname(x))
        self.rows.append(dict(path=rel, original=expected, candidate=_sha(new), state='waiting'))

    def _place(self, source, path):
        """Put a copy of `source` where there is no file; FileExistsError when there is one."""
        copy = os.path.join(self.path, 'copy')
        _copy_file(source, copy)
        try:
            W._add(copy, path)
        finally:
            os.unlink(copy)
        _flush(os.path.dirname(path))

    def put(self, row):
        """Replace one file.  What stood there is moved aside first and looked at then, so a
        version saved at the last moment is found and not lost."""
        path, aside = self.target(row), self.file('displaced', row['path'])
        row['state'] = 'writing'
        self.save()
        try:
            os.rename(path, aside)
        except FileNotFoundError as e:
            row['state'] = 'waiting'
            raise C.Stale(f'{row["path"]} was taken away just now') from e
        try:
            if _sha(aside) != row['original']:
                self._place(aside, path)
                raise C.Stale(f'{row["path"]} was saved by someone else just now, and is kept')
            self._place(self.file('candidates', row['path']), path)
        except FileExistsError as e:
            if _sha(aside) == row['original']:
                row['state'] = 'waiting'                 # theirs stands there, none of ours
            raise C.Stale(f'{row["path"]} was saved by someone else just now, and is kept') from e
        row['state'] = 'written'
        self.save()

    def verify(self):
        for row in self.rows:
            if _sha(self.target(row)) != row['candidate'] or \
                    _sha(self.file('displaced', row['path'])) != row['original']:
                raise C.Stale(f'{row["path"]} was saved by someone else during the edit')

    def _ours(self, path, row):
        """Whether a file is the edit's: the candidate, or the start of it where the writing was
        cut short (a file system without hard links gets it piece by piece)."""
        if _sha(path) == row['candidate']:
            return True
        new = self.file('candidates', row['path'])
        if row['state'] != 'writing' or _sha(path) is None or _sha(new) != row['candidate']:
            return False
        with open(path, 'rb') as a, open(new, 'rb') as b:
            return b.read().startswith(a.read())

    def _held(self, row):
        """The file from before the edit: what was moved aside, else the sound copy; or None."""
        aside, old = (self.file(kind, row['path']) for kind in ('displaced', 'originals'))
        return aside if os.path.isfile(aside) else old if _sha(old) == row['original'] else None

    def _restore(self, row):
        """Put one file back.  Returns why not, or None: someone's later version stays."""
        path, out = self.target(row), self.file('withdrawn', row['path'])
        if os.path.realpath(os.path.dirname(path)) != os.path.dirname(path):
            return MOVED
        held = self._held(row)
        try:
            if os.path.lexists(path):
                now = _sha(path)
                if now is not None and now in (row['original'], held and _sha(held)):
                    return None
                if not self._ours(path, row):
                    return THEIRS
                if held is None:
                    return LOST
                os.rename(path, out)
            elif not os.path.isfile(out):
                if held is None:
                    return LOST
                self._place(held, path)
                return None
            # moved out, just now or by a run that ended there: theirs, if it was saved meanwhile
            mine = self._ours(out, row)
            if mine and held is None:
                return LOST
            self._place(held if mine else out, path)
            return None if mine else THEIRS
        except FileExistsError:
            return THEIRS

    def take_back(self):
        """Undo what was replaced, last first, and drop the journal.  RecoveryRequired, with
        the journal kept, when a file isn't the edit's any more.  Returns the files put back."""
        self.state = 'writing'
        if _read_state(self.path) == 'complete':   # said just before it failed: it isn't now
            self.save()
        back, left = [], []
        for row in self.rows[::-1]:
            if row['state'] == 'waiting':
                continue
            why = self._restore(row)
            row['state'] = 'conflict' if why else 'waiting'
            left += [(row, why)] if why else []
            back += [] if why else [row]
            self.save()
        if left:
            raise RecoveryRequired(
                '; '.join([f'{r["path"]}: {why}' for r, why in left] + (
                    [f'put back: {", ".join(r["path"] for r in back)}'] if back else [])),
                self._steps(left, back), self.path)
        self.discard()
        return [r['path'] for r in back]

    def _steps(self, left, back):
        out = []
        for row, why in left:
            path, old, new = (shlex.quote(x) for x in (
                self.target(row), self.file('originals', row['path']),
                self.file('candidates', row['path'])))
            if why == LOST:
                out.append(f'Get {row["path"]} as it was before the edit from your backup or '
                           f'version control, and put it at {path}. {new} is the edit\'s version.')
                continue
            out += [f'Close {row["path"]} in KiCad. Compare it with the file before the edit, '
                    f'{old}, and with the edit\'s version, {new}.',
                    f'To go back to the file before the edit: cp -p {old} {path}. To keep the '
                    'saved one, leave it.']
        if back:
            out.append(f'{", ".join(r["path"] for r in back)}: as before the edit again. If what '
                       'you keep needs the edit\'s version, it is in '
                       f'{shlex.quote(os.path.join(self.path, "candidates"))}.')
        return [*out, f'Then delete the journal: rm -r {shlex.quote(self.path)}. No edit of this '
                'project starts before that.']

    def discard(self):
        W._remove(self.path)
        self.release()

    def release(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def _read_state(path):
    return W._read(os.path.join(path, W.JOURNAL)).get('state')


def publish(root, files, guard=lambda: None, reopen=lambda: None, proof=None):
    """Replace files of the project in `root`: {relative path: (the SHA-256 expected there, the
    new text)}, all or none.  guard() runs when everything is staged, just before the first;
    reopen() when all are written, to read them back.  Whatever fails takes the files back.
    `proof` is kept for proved(), if the run ends before reopen() does."""
    root = os.path.realpath(root)
    j = Journal.make(root)
    try:
        try:
            j.proof = proof
            for rel, (expected, text) in files.items():
                j.stage(rel, expected, text)
            j.save()
            if [x for x in pending(root) if x != j.path]:
                raise BuildFailed('start', f'another kh edit is writing to {root}')
            guard()
        except BaseException:
            j.discard()
            raise
        try:
            for row in j.rows:
                j.put(row)
            j.verify()
            reopen()
            j.verify()
            j.save('complete')
        except BaseException:
            j.take_back()
            raise
        with suppress(OSError, KeyboardInterrupt):      # it is done: the next edit tidies up
            j.discard()
    finally:
        j.release()


def journals(root):
    """The journals beside a project that are its own, made by this user."""
    root = os.path.realpath(root)
    parent, out = os.path.dirname(root), []
    for name in sorted(os.listdir(parent)):
        path = os.path.join(parent, name)
        if not name.startswith(PREFIX) or os.path.islink(path) or not os.path.isdir(path):
            continue
        owner = W._read(os.path.join(path, W.OWNER))
        if owner.get('mark') == MARK and owner.get('target') == root \
                and owner.get('path') == os.path.realpath(path) \
                and os.stat(path).st_uid == os.getuid():
            out.append(path)
    return out


def pending(root):
    """The journals of edits of a project that are being written, or were cut short."""
    try:
        found = journals(root)
    except OSError:                          # the folder above can't be read, nor written then
        return []
    return [d for d in found if os.path.lexists(os.path.join(d, W.JOURNAL))
            and _read_state(d) != 'complete']


def settle_step(root):
    """The command that settles an interrupted edit, and changes nothing else."""
    return ("printf 'def edit(ctx): pass\\n' | kh edit " + shlex.quote(os.path.realpath(root))
            + ' --script -')


def _load(path, root):
    """The Journal in a folder; None when it had not begun to write.  RecoveryRequired for one
    that can't be trusted."""
    file = os.path.join(path, W.JOURNAL)
    if not os.path.lexists(file):
        return None
    data = {} if os.path.islink(file) else W._read(file)
    rows = data.get('files')
    sound = isinstance(rows, list) and rows and all(
        isinstance(r, dict) and r.keys() == {'path', 'original', 'candidate', 'state'}
        and all(isinstance(v, str) for v in r.values())
        and not {'', '.', '..'} & set(r['path'].split(os.sep))
        and all(re.fullmatch('[0-9a-f]{64}', r[k]) for k in ('original', 'candidate'))
        for r in rows)
    if not sound:
        raise RecoveryRequired(
            f'{file}, the record of an interrupted edit, is damaged. Nothing was changed',
            [f'Compare the files of {root} with those in {path}/originals, and copy back what '
             'the edit had replaced.', f'Then delete it: rm -r {shlex.quote(path)}'], path)
    return Journal(path, root, data.get('state'), rows, data.get('proof'))


def _reading(path):
    """The SHA-256 of what KiCad reads in a file (native())."""
    return hashlib.sha256(native(path).encode()).hexdigest()


def proof_of(sources, reopened):
    """What proved() asks for: the fingerprints of the checked copy (inputs.sources()), and what
    KiCad reads in each file that was written ({document: text})."""
    return dict(sources={path: sha for path, (_, sha) in sources.items()},
                reads={doc: hashlib.sha256(text.encode()).hexdigest()
                       for doc, text in reopened.items()})


def proved(p, j):
    """Whether an edit that was cut short had only its last look to go: all of project p is what
    was checked, and KiCad reads the written files so."""
    if not all(_sha(j.target(r)) == r['candidate'] for r in j.rows):
        return False
    try:
        now = {path: sha for path, (_, sha) in inputs.sources(p).items()}
        return now == j.proof['sources'] and all(
            _reading(j.target(r)) == j.proof['reads'][r['path']] for r in j.rows)
    except (ToolMissing, RuntimeError, OSError, LookupError, TypeError, ValueError, AssertionError):
        return False


def settle(p, dry_run=False):
    """Take back, or find complete, what an interrupted edit of project p left.  Returns notes.
    A dry run changes nothing: it says so (RecoveryRequired)."""
    root, notes = os.path.realpath(p.root), []
    for path in journals(root):
        fd = W._lock(os.path.join(path, W.LOCK))
        if fd is None:
            raise BuildFailed('start', f'another kh edit is writing to {root}')
        try:
            j = _load(path, root)
            if j is None:
                if not dry_run:
                    W._remove(path)
                continue
            if dry_run:
                raise RecoveryRequired(
                    f'an edit of {", ".join(r["path"] for r in j.rows)} was interrupted',
                    [f'{settle_step(root)}  # takes it back, as any edit without --dry-run does '
                     'first', f'Its journal: {path}'], path)
            own = ownership(p, [j.target(r) for r in j.rows])
            if not own.clear:
                raise NeedsClose(own.blockers(), path)
            if j.state == 'complete' or proved(p, j):
                j.discard()
                notes.append('an interrupted edit was found complete: '
                             + ', '.join(r['path'] for r in j.rows))
            else:
                back = j.take_back()
                notes.append('took back an interrupted edit: ' + (', '.join(back) or
                                                                  'nothing was written'))
        finally:
            os.close(fd)
    return notes


# ------------------------------------------------------------------ the checks
def _each(call, *items):
    """[call(x)] of independent work on separate files, two at a time: most of it is waiting
    for KiCad.  Each runs in the caller's context (tools.use_kicad_cli)."""
    with ThreadPoolExecutor(2) as pool:
        return [f.result() for f in [pool.submit(copy_context().run, call, x) for x in items]]


def refill(folder, board, changes):
    """Fill the zones of a staged board again where a change moves copper; [Change] of the
    zones whose fill differs.  RuntimeError when KiCad doesn't fill them."""
    from .pcb import ipc
    if not any(c.document == board and C.moves_copper(c) for c in changes):
        return []
    path = os.path.join(folder, board)
    text = read(path)
    before, after = parse(text), parse(text)
    new = {c.uuid for c in changes if c.op == 'add'}
    zones = {C.uuid_of(z): z for z in find_all(after, 'zone')
             if find_all(z, 'filled_polygon') or C.uuid_of(z) in new}
    if not zones:
        return []
    filled = C.split(parse(ipc.native_text(path, kicad_command(), refill=True)))[1]
    lost = [C.name_of(z) for uuid, z in zones.items() if uuid not in filled]
    if lost:
        raise RuntimeError(f'KiCad dropped zones on opening the board: {", ".join(lost)}')
    for uuid, zone in zones.items():
        zone[:] = [x for x in zone if not (isinstance(x, list) and x[:1] == ['filled_polygon'])]
        zone += find_all(filled[uuid], 'filled_polygon')
    derived = C.compare(before, after, board)
    write(path, C.apply(text, derived))
    return derived


def native(path):
    """A file as KiCad writes it again, without the UUIDs that KiCad made up for what had none:
    those are others each time."""
    from .pcb import ipc
    uuid = re.compile(r'\(uuid "([^"]*)"\)')
    given = set(uuid.findall(read(path)))
    return uuid.sub(lambda m: m[0] if m[1] in given else '(uuid "")',
                    ipc.native_text(path, kicad_command()))


def reread(base, edited, changes, derived):
    """({document: its text as KiCad writes it after the edit}, blockers): KiCad reads every
    changed file before and after, and what it reads must differ by the change set alone."""
    texts, out = {}, []
    zones = {c.uuid for c in derived}
    for doc in dict.fromkeys(c.document for c in changes):
        try:
            before, texts[doc] = _each(lambda p: native(os.path.join(p.root, doc)), base, edited)
            found = C.compare(parse(before), parse(texts[doc]), doc)
        except (ToolMissing, RuntimeError, OSError, C.Unsupported) as e:
            out.append(blocker('evidence', f'{doc} could not be read back by KiCad: {e}',
                               'see kh doctor; nothing is written without this', [doc]))
            continue
        missing, extra = C.differences(found, [c for c in changes if c.document == doc], zones)
        out += [blocker('lost', f'KiCad does not keep {x}', 'give the value as KiCad writes it',
                        [doc]) for x in missing]
        out += [blocker('unrequested', f'KiCad changes {x} too', 'ask for that as well, or change '
                        'the edit so that it does not follow. In a file from an older KiCad, open '
                        'and save it once first', [doc]) for x in extra]
    return texts, out


def connectivity(old, new, joins, whole):
    """[blocker] where the exported nets ({name: [(ref, pin, function)]}, before and after) are
    not what ctx.sch was asked for: `joins`, the pins that it connected, are not on one net,
    or, when it drew all there is (`whole`), other pins came together or apart."""
    if not joins and not whole:
        return []
    was, now = ({(r, p): net for net, nodes in nets.items() for r, p, _ in nodes}
                for nets in (old, new))
    out, group = [], {}

    def root(x):
        while group.setdefault(x, x) != x:
            x = group[x]
        return x
    said = lambda pins: ' and '.join('.'.join(p) for p in pins)
    for pins in joins:
        if len({now.get(p, p) for p in pins}) > 1:
            out.append(blocker('connection', f'KiCad does not connect {said(pins)}',
                               'connect them another way, how="label" or how="wire"'))
        for p in pins:
            group[root(was.get(p, p))] = root(was.get(pins[0], pins[0]))
    if not whole or out:
        return out
    nets, asked = {}, {}
    for p in sorted(now.keys() & (was.keys() | {p for pins in joins for p in pins})):
        nets.setdefault(now[p], {}).setdefault(root(was.get(p, p)), p)
        asked.setdefault(root(was.get(p, p)), {}).setdefault(now[p], p)
    fix = 'change the edit: nothing in it asks for that'
    out += [blocker('unrequested', f'the edit joins {said(sorted(x.values()))}', fix)
            for x in nets.values() if len(x) > 1]
    return out + [blocker('unrequested', f'the edit parts {said(sorted(x.values()))}', fix)
                  for x in asked.values() if len(x) > 1]


def validate(base, edited, changes, derived=(), joins=(), whole=False):
    """(checks, blockers, {document: text}) of an edited copy against its baseline, for a dry
    run and an edit alike.  joins, whole: as connectivity() takes them."""
    from .rules import checks

    def look(p):
        ctx = checks.Context(p, list(STAGES))
        return checks.evidence(ctx), rules.check(ctx=ctx, stages=list(STAGES))
    (old, was), (new, now) = _each(look, base, edited)
    pins = [{n: {(r, p) for r, p, _ in nodes} for n, nodes in e.nets.items()} for e in (old, new)]
    moved = sorted(n for n in pins[0].keys() | pins[1].keys() if pins[0].get(n) != pins[1].get(n))
    wired = [c for c in changes if c.document.endswith('.kicad_sch') and C.connects(c)]
    for c in wired:
        c.nets = moved
    nets = sorted({n for c in changes for n in c.nets})
    on = C.item_nets(parse(read(edited.board))) if os.path.exists(edited.board) else {}
    texts, out = reread(base, edited, changes, derived)
    if moved and not wired:
        out.append(blocker('unrequested', f'the nets {", ".join(moved)} changed, which nothing in '
                           'the edit asks for', 'change the edit'))
    if 'netlist' in new.ran:
        out += connectivity(old.nets, new.nets, joins, whole)
    out += [blocker(b.kind, b.message, b.fix, rule=b.rule, stage=b.stage)
            for b in gates.regressions((old, was), (new, now), nets, on)]
    gone = Counter(old.violations) - Counter(new.violations)
    found = dict(
        gates.judged(out, new, now, STAGES, old),
        nets=nets, resolved=[f'{v.check}: {v.message}' for v in gone.elements()],
        refilled=[dict(document=c.document, uuid=c.uuid, name=c.name) for c in derived],
        connections=dict(joins=[[list(p) for p in pins] for pins in joins], whole=whole))
    return found, out, texts


# ------------------------------------------------------------------ an edit
def _editable(p):
    try:
        for doc in {p.board, *(os.path.join(p.kicad_dir, f) for _, _, f in p.sheets)}:
            if os.path.exists(doc):
                C.split(parse_nodes(read(doc)), os.path.relpath(doc, p.root))
    except C.Unsupported:
        raise
    except (AssertionError, IndexError, ValueError) as e:
        raise C.Unsupported(f'{p.root}: a board or sheet file is damaged: {e}') from e
    if p.missing_sheets:
        raise C.Unsupported(f'sheets that are not there: {", ".join(p.missing_sheets)}')
    far = sorted({f for _, _, f in p.sheets if os.path.relpath(
        os.path.join(p.kicad_dir, f), p.root).split(os.sep)[0] == os.pardir})
    if far:
        raise C.Unsupported(f'sheets outside the project: {", ".join(far)}')
    if not (os.path.exists(p.board) or os.path.exists(p.schematic)):
        raise FileNotFoundError(f'{p.root}: no board and no schematic to edit')


def _files(folder):
    """{file: hash} of a staged copy, without what KiCad leaves there."""
    out = {}
    for d, _, names in os.walk(folder):
        for n in names:
            rel = os.path.relpath(os.path.join(d, n), folder)
            if W.leave_out(rel) != 'local state':
                out[rel] = _sha(os.path.join(d, n))
    return out


def _copy(p, folder):
    """Another copy of a staged project, as a Project."""
    shutil.copytree(p.root, folder)
    return load_project(folder if config_file(folder) else os.path.join(
        folder, os.path.relpath(p.pro, p.root)))


def scripted(source, base, texts, folder, live=False, libraries=None):
    """Run edit(ctx) of a program once, on a copy of the snapshot.  Returns ([Change] it made,
    the `joins` and `whole` of connectivity(), ctx.pcb.report or None)."""
    p = _copy(base, folder)
    before = _files(folder)
    with program(source, 'edit') as edit, failures(lambda: 'script'):
        ctx = C.EditContext(folder, p, texts, live, libraries)
        edit(ctx)
        after, changes = _files(folder), ctx.changes()
        used = vars(ctx)
        written = ctx.library.files if 'library' in used else ()
        other = sorted(f for f in before.keys() | after.keys() if before.get(f) != after.get(f)
                       and f not in texts and f not in written)
        if other:
            raise C.Unsupported(f'{", ".join(other)}: an edit changes items of the board and '
                                'the sheets, and libraries through ctx.library, no other file')
        report = ctx.pcb.report if 'pcb' in used else None
        if 'sch' not in used:
            return changes, (), False, report
        made = ctx.sch.made | (ctx.library.made if 'library' in used else set())
        return changes, ctx.sch.joins, all(
            (c.document, c.uuid) in made for c in changes
            if c.document.endswith('.kicad_sch') and C.connects(c)), report


def _reviewed(given, s):
    """What scripted() returned for a change set made earlier, if the project is still what it was
    made from: the connections it was asked for are checked again too."""
    if given.mode != s.mode:
        raise C.Stale(f'the change set was made from a {given.mode} session and this one is '
                      f'{s.mode}: make it again from the project as it is now')
    then, now = ({d.path: d.fingerprint for d in docs} for docs in (given.documents, s.documents))
    changed = inputs.changed(then, now)
    if changed:
        raise C.Stale(f'changed since the change set was made: {", ".join(changed)}. Make it '
                      'again from the project as it is now')
    return given.changes, given.joins, given.whole, None


def change_set(text):
    """The ChangeSet in what `kh edit --dry-run --json` printed.  ValueError for anything else,
    also the output of a run that did not end as a preview."""
    data = json.loads(text)
    if not isinstance(data, dict) or data.get('status') != 'preview':
        raise ValueError('--changes takes the output of a `kh edit --dry-run --json` that ended '
                         'as a preview')
    asked = (data.get('checks') or {}).get('connections')
    if not isinstance(asked, dict):
        raise ValueError('the change set does not say which connections were asked for '
                         '(checks.connections): make it again with --dry-run')
    return C.ChangeSet(mode=data.get('mode'), documents=data.get('documents'),
                       changes=data.get('changes'), **asked)


def _place(changes, base, edited):
    """Say in each change where it shows, by the hierarchy and libraries of the two copies."""
    was, now = Uses(base), Uses(edited)
    for c in changes:
        c.instances = (was if c.op == 'remove' else now).of(c)


def _as_said(texts, base, edited, changes):
    """ValueError unless a change set describes itself truly: it is what gets reviewed."""
    made = [c for doc in dict.fromkeys(c.document for c in changes) for c in C.compare(
        parse(texts[doc]), parse(read(os.path.join(edited.root, doc))), doc)]
    _place(made, base, edited)
    said = lambda cs: sorted((c.model_dump_json(
        exclude={'nets'} if c.document.endswith('.kicad_sch') else None) for c in cs))
    if said(made) != said(changes):
        raise ValueError('the change set does not describe what it does: make it again with '
                         '--dry-run')


def _project(path):
    """load_project(); for a file that an interrupted edit had moved out, or left in a project
    whose sheets can't be read, the project around it."""
    try:
        return load_project(path)
    except (FileNotFoundError, AssertionError, IndexError, ValueError):
        d = os.path.dirname(os.path.realpath(path))
        while not pending(d):
            if d == os.path.dirname(d):
                raise
            d = os.path.dirname(d)
        return load_project(d)


def _edit(r, path, source, given, mode, dry_run):
    p = _project(path)
    r.root = os.path.realpath(p.root)
    notes = settle(p, dry_run)
    if notes:
        r.recovery['notes'] = notes
        print('\n'.join(notes))                # to stderr: also when the program is no program
    p = load_project(path)
    _editable(p)
    s = open_session(p, mode)
    r.mode = s.mode
    try:
        with tempfile.TemporaryDirectory(prefix='kh-edit-') as tmp:
            tmp = os.path.realpath(tmp)
            base, texts = s.snapshot(os.path.join(tmp, 'base'))
            r.documents, libraries = s.documents, definitions(base)
            changes, joins, whole, synced = _reviewed(given, s) if given else scripted(
                source, base, texts, os.path.join(tmp, 'script'), s.mode == 'live', libraries)

            def report(path):
                done = synced and synced(parse(read(path)))
                if done:
                    r.delta, r.handoff, r.repair = done.delta, done.handoff, done.repair
            if not changes:
                report(base.board)
                r.status = 'unchanged'
                return
            why = s.cannot(changes, base.root)
            edited, texts = _copy(base, os.path.join(tmp, 'edited')), {**texts, **libraries}
            written = candidate(edited.root, texts, changes)
            if not given:
                _place(changes, base, edited)
            _as_said(texts, base, edited, changes)
            r.changes = changes
            board = os.path.relpath(edited.board, edited.root)
            try:
                derived = [] if why or board not in texts else refill(
                    edited.root, board, changes)
            except (RuntimeError, C.Unsupported) as e:
                r.status = 'validation_failed'
                r.blockers = [blocker('evidence', f'the zones could not be filled: {e}',
                                      'fill them in KiCad to see why', [board])]
                return
            report(edited.board)                           # by the zones as they are filled now
            checked = inputs.sources(edited)               # before KiCad works in that folder
            if derived and s.mode == 'live':
                why = 'the zones have to be filled again after this edit, in the saved board'
            if why:
                raise NeedsClose([blocker('unproven', why, 'save and close the project in KiCad, '
                                          'and run the edit again: it starts from the saved '
                                          'files', [os.path.join(p.root, d) for d in written])])
            r.checks, r.blockers, reopened = validate(base, edited, changes, derived, joins, whole)
            todo = r.handoff.repairs() if r.handoff else []
            stops = r.repair.blockers if r.repair else []
            if todo or stops:              # what the checks found is mostly the same, in detail
                r.status = 'needs_repair'
                r.blockers = [blocker('obstacle', x.message, 'move or unlock it in KiCad, give '
                                      'ctx.pcb.repair() wider limits, or route by hand', [board],
                                      item=x.model_dump()) for x in stops] + [
                    blocker('repair', x, 'ctx.pcb.repair() in the same edit, or place and route it '
                            'there: the handoff has the pads and the copper', [board])
                    for x in todo] + r.blockers
                return
            if r.blockers:
                r.status = 'validation_failed'
                return
            if dry_run:
                s.recheck()
                r.status = 'preview'
                return
            if s.mode == 'live':
                s.recheck()
                r.recovery.setdefault('notes', []).extend(s.commit(changes))
                r.recovery['undo'] = 'not saved: save the board in KiCad, or take the edit back ' \
                                     'with one undo'
            else:
                _publish(p, s, base, edited, written, reopened, checked)
            r.status = 'applied'
            opened = _opened_since(p) if s.mode == 'headless' else []
            if opened:
                r.recovery.setdefault('notes', []).extend(opened)
    finally:
        s.close()


def _opened_since(p):
    """A note when the project was opened while it was written: that editor may hold what was
    there before, and would save it."""
    own = ownership(p)
    for e in own.editors:
        e.close()
    return [] if own.clear else [
        'opened in KiCad while the edit was written: close it there without saving, and open it '
        f'again ({"; ".join(b["message"] for b in own.blockers())})']


def _publish(p, s, base, edited, written, reopened, checked):
    """`reopened`: what KiCad has to read in the written files; `checked`: inputs.sources() of
    the copy that the checks ran on, which the whole project has to be in the end."""
    then = {d.path: d.fingerprint for d in s.documents}
    # a library folder has one fingerprint, of all its files: the snapshot has each one's
    files = {doc: (then.get(doc) or _sha(os.path.join(base.root, doc)),
                   read(os.path.join(edited.root, doc))) for doc in written}

    def reopen():
        for doc in written:
            if native(os.path.join(p.root, doc)) != reopened[doc]:
                raise RuntimeError(f'{doc}: KiCad reads the written file otherwise than the '
                                   'checked one')
        changed = inputs.changed(checked, inputs.sources(p))
        if changed:                        # also one that the edit does not write
            raise C.Stale(f'saved by someone else during the edit, and kept: {", ".join(changed)}')
    publish(p.root, files, s.recheck, reopen, proof_of(checked, {d: reopened[d] for d in written}))


def _unfinished(root):
    """The journal of an edit that this run could not take back, or None; not one that another
    run is at."""
    for d in pending(root) if root else ():
        fd = W._lock(os.path.join(d, W.LOCK))
        if fd is not None:
            os.close(fd)
            return d
    return None


def run(path='.', source=None, given=None, mode='auto', dry_run=False):
    """`kh edit`: run edit(ctx) of the program `source`, or take the ChangeSet `given`, and make
    the changes in the project at `path`.  Returns a Result; ProgramError, ValueError or
    ToolMissing for a call that can't be made.  What the program prints goes to stderr."""
    r = Result(mode=None if mode == 'auto' else mode)

    def stop(status, message, fix, kind=None, keep=False):
        r.status = status
        r.blockers = [blocker(kind or status, message, fix)]
        if not keep:                       # no change set that could be made again as it is
            r.changes, r.handoff, r.repair = [], None, None
    again = 'run the edit again: it starts from the project as it is now'
    from .pcb import ipc
    try:
        with redirect_stdout(sys.stderr):
            _edit(r, path, source, given, mode, dry_run)
    except NeedsClose as e:
        r.status, r.blockers, r.changes = 'needs_close', e.blockers, []
        if e.journal:
            r.recovery.update(journal=e.journal, steps=[
                'An earlier edit was interrupted, and some files are as it wrote them. Close the '
                'project in KiCad without saving these.',
                f'{settle_step(r.root)}  # takes it back'])
    except C.Stale as e:
        stop('stale_input', str(e), again)
    except (C.Unsupported, NoEditor) as e:
        stop('rejected', str(e), 'change the edit; nothing was changed')
    except RecoveryRequired as e:
        stop('recovery_required', str(e), 'follow recovery.steps', keep=True)
        r.recovery.update(journal=e.journal, steps=e.steps)
    except BuildFailed as e:
        if isinstance(e.__cause__, C.Unsupported):
            stop('rejected', str(e.__cause__), 'change the edit; nothing was changed')
            if isinstance(e.__cause__, C.Shared):
                r.blockers[0].update(kind='shared', impact=[
                    i.model_dump() for i in e.__cause__.impact])
            r.delta = getattr(e.__cause__, 'delta', None)               # pcb.sync.Refused
            if r.delta is not None:
                r.blockers = [blocker(u.kind, u.message, u.fix) for u in r.delta.unresolved]
        else:
            stop('failed', str(e), 'nothing was changed; correct it and run it again')
    except (ipc.EditorLost, ipc.EditorRefused) as e:
        stop('failed', str(e), f'the edit was not made; {again}', 'editor')
    except (KeyboardInterrupt, OSError, RuntimeError) as e:
        if isinstance(e, ToolMissing) or isinstance(e, FileNotFoundError) and not r.documents:
            raise
        what = 'interrupted' if isinstance(e, KeyboardInterrupt) else str(e)
        journal = _unfinished(r.root)
        if r.status == 'applied':                       # only the tidying up was cut short
            r.recovery.setdefault('notes', []).append(f'after the edit was made: {what}')
        elif journal:
            stop('recovery_required', f'{what}, and what was written could not be taken back',
                 'follow recovery.steps', keep=True)
            r.recovery.update(journal=journal, steps=[
                f'When what stopped it is gone: {settle_step(r.root)}  # takes it back, as the '
                'next edit does first', f'The files before the edit are in {journal}/originals.'])
        else:
            stop('failed', what, f'nothing was changed; {again}')
    return r
