"""What a session worked on, for an agent that changes files by commands and patches (Codex).

Claude Code's edits name one file each.  Codex sends a patch, or a shell command that may write
anywhere: a board made in a scratch folder and copied into the repo, say.  So a project is a
session's work once a command or a patch of its own names it (or a folder it stands in) and it
changed since the session began.  A project that changes beside it, by another agent's hand, is
not.

The record of a session, <cache>/kicad-harness/sessions/<id>.json (state.base()), holds when it
began (seconds), how far the projects below its folder had come then (seen: {root: stage}), and
the projects (roots) and the loose KiCad files (strays) that it worked on.  Codex may start in any
folder, so what the start of a session looks through is bounded (below()).
"""
import os
import re
import subprocess
import time

from ..project import config_file, config_root
from . import state as S

PATCH = re.compile(r'^\*\*\* (?:(Add|Update|Delete) File|(Move) to): (.+?)[ \t]*$', re.M)
SPLIT = re.compile(r'''[\s'"`=;|&()<>,]+''')
CD = re.compile(r'''(?:^|[;&|\n(])\s*cd\s+["']?([^\s"';&|)]+)''')
SKIP = ('node_modules', 'venv', '__pycache__')
MAX_NAMES = 400             # words of a command looked at
DESIGN = ('.kicad_pro', '.kicad_sch', '.kicad_pcb')
NATIVE = (*DESIGN, '.kicad_dru', '.toml')
LATE = 60                   # s: a session first heard of now began at least this long ago
SEARCH = 1.0                # s: the most that a search for projects below a folder takes
DEPTH = 4                   # levels it goes down
CLOCK = 0.05                # s: a file's time may lie this much before the clock's
# programs that only read, and the subcommands of git and kh that do
READERS = set('awk basename cat cd cmp cut date diff dirname du echo false file find grep head jq '
              'less ls md5 nl pdftotext printf ps pwd realpath rg shasum sort stat strings tail '
              'test tr tree true type uniq wc which ['.split())
READING = {'git': set('blame branch diff grep log ls-files rev-parse show status'.split()),
           'kh': set('check doctor review rules schema status'.split())}


# ------------------------------------------------------------------ the session's record
def path(sid):
    return os.path.join(S.base(), 'sessions', re.sub(r'[^\w.-]', '_', sid or 'none')[:80] + '.json')


def known(sid):
    """Whether a hook ever ran in this session."""
    return os.path.exists(path(sid))


def read(sid):
    return S.read_json(path(sid), None) or dict(began=time.time() - LATE, roots=[], strays=[])


def write(sid, data):
    try:
        S.write_json(path(sid), data)
    except OSError:
        return False
    return True


def below(cwd):
    """The projects below a folder, as far as SEARCH and DEPTH go; none below the user's home
    folder itself or what holds it, which is no place of work."""
    home = os.path.realpath(os.path.expanduser('~'))
    if (home + os.sep).startswith(os.path.join(os.path.realpath(cwd), '')):
        return []
    out, todo, end = [], [(cwd, 0)], time.monotonic() + SEARCH
    while todo and time.monotonic() < end:
        d, depth = todo.pop(0)
        if config_file(d):
            out.append(d)
        elif depth < DEPTH:
            todo += [(e.path, depth + 1) for e in _scan(d) if e.is_dir(follow_symlinks=False)
                     and not e.name.startswith('.') and e.name not in SKIP]
    return sorted(out)


def begin(sid, fresh=False):
    """Start the record of a session; one that goes on (resumed, compacted) keeps its own."""
    if fresh or not known(sid):
        write(sid, dict(began=time.time() - CLOCK, roots=[], strays=[]))


# ------------------------------------------------------------------ what a call names
def patched(text):
    """[(path, 'add' | 'update' | 'delete' | 'move')] of a patch in Codex's apply_patch form."""
    return [(name, (kind or move).lower()) for kind, move, name in PATCH.findall(text or '')]


def named(command, cwd):
    """The files and folders there are that a shell command names, from cwd and from each folder
    it changes to."""
    bases = [cwd]
    for d in CD.findall(command or ''):
        d = os.path.normpath(os.path.join(bases[-1], os.path.expanduser(d)))
        if os.path.isdir(d):
            bases.append(d)
    out = dict.fromkeys(bases[1:])
    for word in list(dict.fromkeys(SPLIT.split(command or '')))[:MAX_NAMES]:
        if len(word) > 1 and not word.startswith('-'):
            for base in bases:
                f = os.path.normpath(os.path.join(base, os.path.expanduser(word)))
                if os.path.exists(f):
                    out[f] = None
    return list(out)


def reads_only(command):
    """Whether every program of a shell command only reads: naming a project is then no work on
    it.  A redirect into a file, `sed -i`, `find -delete` and what isn't known here may write."""
    text = re.sub(r'[0-9&]?>+\s*(/dev/null|&\d)', ' ', command or '')
    if re.search(r'>|\$\(|`|<<', text):
        return False
    for part in re.split(r'[;&|\n]+', text):
        words = [w for w in part.split() if not re.fullmatch(r'\w+=\S*', w)]
        if not words:
            continue
        program = os.path.basename(words[0].strip('"\''))
        if program in READING:
            sub = next((w for w in words[1:] if not w.startswith('-')), '')
            if sub not in READING[program]:
                return False
        elif program == 'sed' and '-i' not in part:
            continue
        elif program not in READERS or program == 'find' and re.search(r'-(exec|delete|ok)', part):
            return False
    return True


def _ctime(f):
    try:
        return os.stat(f).st_ctime
    except OSError:
        return 0.0


def natives(root):
    """The KiCad files and settings of a project folder, one level down too."""
    out = []
    for d in [root, *(e.path for e in _scan(root) if e.is_dir() and not e.name.startswith('.'))]:
        out += [e.path for e in _scan(d) if e.name.endswith(NATIVE) and e.is_file()]
    return out


def _scan(d):
    try:
        return sorted(os.scandir(d), key=lambda e: e.name)
    except OSError:
        return []


def in_git(root):
    """Whether git holds root just as it is: then no one is at work on it."""
    r = subprocess.run(['git', '-C', root, 'status', '--porcelain', '--ignored', '--', '.'],
                       capture_output=True, text=True)
    return r.returncode == 0 and not r.stdout.strip()


def changed(root, began):
    return any(_ctime(f) >= began for f in natives(root)) and not in_git(root)


def new(root, began):
    """Whether the project was made in the session: none of its files is older."""
    return all(_ctime(f) >= began for f in natives(root))


def projects_at(names):
    """The project roots that these paths stand in, or that a named folder directly holds."""
    out = {}
    for f in names:
        root = config_root(f)
        if root:
            out[root] = None
        elif os.path.isdir(f):
            out.update((e.path, None) for e in _scan(f) if e.is_dir() and config_file(e.path))
    return list(out)


def strays_at(names, began, cwd):
    """KiCad designs made in this session, in the session's folder, that are no kicad-harness
    project: a new file with no .kicad_pro beside it from before."""
    top = _top(cwd)
    out = []
    for f in names:
        for g in ([f] if not os.path.isdir(f) else [e.path for e in _scan(f)]):
            d = os.path.dirname(g)
            if (g.endswith(DESIGN) and _ctime(g) >= began and not config_root(g)
                    and (os.path.realpath(g) + os.sep).startswith(top + os.sep)
                    and not any(e.name.endswith('.kicad_pro') and _ctime(e.path) < began
                                for e in _scan(d))):
                out.append(g)
    return list(dict.fromkeys(out))


def _top(cwd):
    """The repository cwd is in, else cwd."""
    r = subprocess.run(['git', '-C', cwd, 'rev-parse', '--show-toplevel'], capture_output=True,
                       text=True)
    return os.path.realpath(r.stdout.strip() if r.returncode == 0 else cwd)


# ------------------------------------------------------------------ how far a design has come
def reach(p):
    """The stage a project's content belongs to, whatever its records say: parts in a schematic,
    footprints on the board, copper, files to order from."""
    out = p.path(p.config.fab.output)
    if any(e.is_file() and not e.name.startswith('.') for e in _scan(out)):
        return 'fab'
    board = _text(p.board)
    if re.search(r'^\s*\((segment|via|arc)\b', board, re.M):
        return 'routing'
    if re.search(r'^\s*\(footprint\b', board, re.M):
        return 'placement'
    sheets = (e.path for e in _scan(p.kicad_dir) if e.name.endswith('.kicad_sch'))
    return 'schematic' if any('(lib_id ' in _text(f) for f in sheets) else 'process'


def _text(f):
    try:
        with open(f, encoding='utf-8', errors='replace') as file:
            return file.read()
    except OSError:
        return ''
