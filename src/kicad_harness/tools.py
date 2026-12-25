"""External programs: KiCad 11's kicad-cli (required), pdftoppm / pdftotext (poppler),
inkscape and freecadcmd (optional)."""
import glob
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache

MIN_KICAD = (10, 99)            # KiCad 11 and the nightlies that lead to it


class ToolMissing(RuntimeError):
    """A program or module the call needs is not installed."""


HINTS = {
    'kicad-cli': 'install KiCad 11 (https://www.kicad.org/download/) or set KICAD_CLI (a '
                 'kicad-cli or a KiCad .AppImage)',
    'pdftoppm': 'install poppler-utils',
    'pdftotext': 'install poppler-utils',
    'inkscape': 'install inkscape',
    'freecadcmd': 'install FreeCAD (freecadcmd) or set FREECADCMD',
}
ENV = {'kicad-cli': 'KICAD_CLI', 'freecadcmd': 'FREECADCMD'}
# Other names a program goes by on PATH: the FreeCAD snap's command is freecad.cmd, and
# some packages install FreeCADCmd.
ALIASES = {'freecadcmd': ('FreeCADCmd', 'freecad.cmd')}
# Installs that don't put the program on PATH, as glob patterns: the macOS app bundles.
# KiCad 11 often stands beside an older KiCad.app, in a folder of its own.
INSTALLED = {'kicad-cli': ('/Applications/KiCad 11/KiCad.app/Contents/MacOS/kicad-cli',
                           '/Applications/KiCad*/KiCad.app/Contents/MacOS/kicad-cli'),
             'inkscape': ('/Applications/Inkscape.app/Contents/MacOS/inkscape',),
             'freecadcmd': ('/snap/bin/freecad.cmd',
                            '/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd')}

_kicad_cli = ContextVar('kicad_cli', default=None)      # use_kicad_cli()'s choice


@contextmanager
def use_kicad_cli(path):
    """Run KiCad through the kicad-cli (or KiCad .AppImage) at `path` in this context, instead
    of the one which() finds."""
    path = os.path.abspath(os.path.expanduser(path))
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        raise ToolMissing(f'no kicad-cli at {path}')
    token = _kicad_cli.set(path)
    try:
        yield
    finally:
        _kicad_cli.reset(token)


def which(name):
    """Path of a program, or None.  KICAD_CLI / FREECADCMD override the search; after
    PATH (the name, then its ALIASES) come the usual installs that leave it off PATH
    (INSTALLED).  Of several kicad-cli the first recent enough is taken, else the first."""
    if name == 'kicad-cli' and _kicad_cli.get():
        return _kicad_cli.get()
    env = ENV.get(name)
    if env and os.environ.get(env):
        return os.environ[env]
    found = [shutil.which(n) for n in (name, *ALIASES.get(name, ()))]
    found += [p for pattern in INSTALLED.get(name, ()) for p in sorted(glob.glob(pattern))
              if os.access(p, os.X_OK)]
    found = list(dict.fromkeys(p for p in found if p))
    if name == 'kicad-cli' and len(found) > 1:
        return next((p for p in found if recent(version_of(p))), found[0])
    return found[0] if found else None


def is_appimage(path):
    return path.endswith('.AppImage')


def command(path):
    """How to start the program at `path`: a KiCad AppImage runs its bundled kicad-cli."""
    return [path, *(['kicad-cli'] if is_appimage(path) else [])]


def need(name):
    """Path of a program; ToolMissing without it, and for a KiCad older than MIN_KICAD."""
    path = which(name)
    if not path:
        raise ToolMissing(f'{name} not found: {HINTS.get(name, "install it")}')
    if name == 'kicad-cli':
        v = version_of(path)
        if not recent(v):
            what = f'is KiCad {".".join(map(str, v))}' if v else 'does not run'
            raise ToolMissing(f'{path} {what}, and kicad-harness needs KiCad 11: {HINTS[name]}')
    return path


def run(name, *args, check=True, capture=True, **kw):
    """Run a program by name with its arguments; CompletedProcess with text output."""
    return _run(name, [*command(need(name)), *map(str, args)], check, capture, **kw)


def _run(name, cmd, check=True, capture=True, **kw):
    try:
        if not capture or 'stdout' in kw or 'stderr' in kw:
            return subprocess.run(cmd, check=check, capture_output=capture, text=True, **kw)
        # Output goes to files, not pipes: an AppImage's runtime can outlive the program
        # it ran (it waits while another KiCad uses the same mount) and keeps the pipes
        # open, so reading them to the end would hang for as long as that KiCad runs.
        with tempfile.TemporaryFile('w+') as out, tempfile.TemporaryFile('w+') as err:
            p = subprocess.run(cmd, stdout=out, stderr=err, text=True, **kw)
            out.seek(0)
            err.seek(0)
            p.stdout, p.stderr = out.read(), err.read()
        if check:
            p.check_returncode()
        return p
    except subprocess.CalledProcessError as e:
        msg = (e.stderr or e.stdout or '').strip()
        raise RuntimeError(f'{name} failed ({e.returncode}): {" ".join(cmd[1:])}\n{msg}') from e


def kicad_cli(*args, **kw):
    return run('kicad-cli', *args, **kw)


def kicad_command():
    """The command line that starts kicad-cli, for a process the caller runs itself."""
    return command(os.path.realpath(need('kicad-cli')))


def recent(version):
    return bool(version) and version[:2] >= MIN_KICAD


def version_of(path):
    """(major, minor, patch) of the kicad-cli at `path`, or None when it doesn't run."""
    try:
        return _version(path, os.stat(path).st_mtime_ns)
    except OSError:
        return None


@lru_cache(maxsize=None)
def _version(path, mtime):
    """Asked once per process and file: starting kicad-cli takes a moment."""
    out = _run('kicad-cli', [*command(path), 'version'], check=False).stdout
    m = re.search(r'(\d+)\.(\d+)\.(\d+)', out)
    return tuple(int(x) for x in m.groups()) if m else None


def kicad_version():
    """(major, minor, patch) of the kicad-cli in use, or None if it is missing."""
    path = which('kicad-cli')
    return version_of(path) if path else None


LIBRARIES = (('symbols', ('.kicad_symdir', '.kicad_sym'), 'S1, kicad_harness.sheet'),
             ('footprints', ('.pretty',), 'kh build, F2'),
             ('3dmodels', ('.3dshapes',), 'F2, pcb render'))


def library_row(kind, exts, use):
    from .libraries import KINDS, locate
    path, how = locate(kind)
    counts = {e: len(glob.glob(os.path.join(glob.escape(path), '*' + e))) for e in exts}
    n = sum(counts.values())
    fmt = next((e.lstrip('.') for e in exts if counts[e]), '')
    row = dict(found=n > 0, path=path, version=f'{fmt}, {n} libs' if n else None, ok=n > 0,
               needed_for=use, source=how)
    if not n:
        row['hint'] = (f'no stock {kind} at {path}: set KICAD11_{KINDS[kind]}_DIR or '
                       'KICAD_STOCK_DATA_HOME (for an AppImage, extract it with '
                       '--appimage-extract and use squashfs-root/share/kicad)')
    return row


def harness_row():
    """Where this kicad-harness runs from: a git checkout (fix it there) or a package."""
    from .settings import running
    here = os.path.dirname(os.path.abspath(__file__))
    root = here
    while root != os.path.dirname(root) and not os.path.exists(os.path.join(root, '.git')):
        root = os.path.dirname(root)
    git = os.path.exists(os.path.join(root, '.git'))
    return dict(found=True, path=root if git else here, version=running(), ok=True,
                needed_for='fixes to kicad-harness itself',
                source='git checkout' if git else 'installed package: not for editing')


def kicad_row():
    v = kicad_version()
    row = dict(found=bool(v), path=which('kicad-cli'),
               version='.'.join(map(str, v)) if v else None, ok=recent(v),
               needed_for='everything')
    if not row['ok']:
        row['hint'] = ('kicad-harness needs KiCad 11: ' if v else '') + HINTS['kicad-cli']
    return row


def ipc_row():
    """kicad-python, the client of KiCad's IPC API.  A dependency: missing only from an
    install older than it."""
    from importlib import metadata, util
    spec = util.find_spec('kipy')
    row = dict(found=bool(spec), path=os.path.dirname(spec.origin) if spec else None,
               version=metadata.version('kicad-python') if spec else None, ok=bool(spec),
               needed_for='pcb, fp compare, pcb layout-compare')
    if not spec:
        row['hint'] = 'install kicad-harness again: pip brings kicad-python'
    return row


def doctor():
    """{tool: {found, path, version, ok, needed_for[, hint]}} for everything kicad-harness can
    use, and the stock library folders it resolved (with `source`: how it found them)."""
    out = {'kicad-harness': harness_row(), 'kicad-cli': kicad_row(), 'kicad-python': ipc_row()}
    for kind, exts, use in LIBRARIES:
        out[kind] = library_row(kind, exts, use)
    from .pdf import PDFKIT, pdfkit
    for name, use in (('pdftoppm', 'datasheet figures'),
                      ('pdftotext', 'datasheet text: P1, TI figure auto-crop')):
        p = which(name)
        out[name] = dict(found=bool(p), path=p, version=None, ok=bool(p), needed_for=use)
        if not p and pdfkit():                      # macOS: PDFKit stands in
            out[name].update(found=True, path=pdfkit(), version=PDFKIT, ok=True,
                             source='stands in for poppler')
    for name, use in (('inkscape', 'pcb plot of a .kicad_pcb'), ('freecadcmd', 'cad run')):
        p = which(name)
        out[name] = dict(found=bool(p), path=p, version=None, ok=bool(p), needed_for=use)
    return out
