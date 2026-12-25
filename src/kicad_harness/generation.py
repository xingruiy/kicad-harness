"""`kh build`: one program makes a new KiCad project, which is checked and then published
whole, or not at all.

    kh build ./demo --script - <<'EOF'
    def build(ctx):
        ctx.settings('[intent]\\nzones = []\\n')
        parts = ctx.footprints('parts')                 # library/parts.pretty
        parts.footprint('MyPkg', ...)
        ctx.symbols('demo', ic('MyPart', ...))          # library/demo.kicad_sym
        s = ctx.schematic('Demo')
        s.root.place('demo:MyPart', (100.33, 76.2), ref='U1', footprint='parts:MyPkg')
        nets, parts = ctx.connect()                     # the schematic checks, the netlist
        ctx.place(layers=2, outline={'size': [40, 25]}, fixed={'U1': {'at': [18, 12]}})
        ctx.route(lambda r: r.draw.track(['U1.1', 'C1.1'], '/VIN', 0.4))
    EOF

The program holds what is particular to the design; this module stages, checks and
publishes.  It works in a workspace (workspace.py) that is gone afterwards: the KiCad files
and kicad-harness.toml are the only result, with no script, placement data, stamp or path of
the run in them.  The program is trusted: it runs in this process with the user's rights."""
import hashlib
import json
import os
import re
import shutil
import sys
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass, field
from types import ModuleType

from . import rules
from .ids import uid
from .project import (
    CONFIG,
    SCHEMA,
    config_file,
    kicad_pro,
    load_project,
    read_settings,
    refuse_unsupported,
    settings_text,
)
from .settings import UnsupportedSchema
from .sexpr import find, find_all, parse, unescape
from .tools import ToolMissing
from .workspace import TABLES, PendingRecovery, TargetError, Workspace

SCRIPT = '<build script>'
NAME = re.compile(r'\w[\w .+-]*')
# the checks before each step, and on the finished project
BEFORE_LAYOUT = ('schematic', 'footprints')
BEFORE_ROUTING = ('placement',)
FINAL = BEFORE_LAYOUT + BEFORE_ROUTING + ('routing',)
CONNECTIVITY = ('.kicad_sch', '.kicad_sym', '.kicad_mod') + TABLES     # what a board is built from
MODEL = re.compile(r'\(model\s+"((?:[^"\\]|\\.)*)"')


class ProgramError(ValueError):
    """Standard input holds no usable program."""


class BuildFailed(RuntimeError):
    """The build stopped in `stage`; nothing was published.  `problems`: what the checks found."""

    def __init__(self, stage, message, problems=()):
        super().__init__(f'{stage}: {message}')
        self.stage, self.problems = stage, list(problems)


@dataclass
class BuildResult:
    project: str
    name: str
    files: list                                    # published, relative to the project
    report: rules.Report
    checks: dict                                   # harness.gates.judged(), as of `kh edit`
    left_out: list = field(default_factory=list)   # [(file, why)]
    log: list = field(default_factory=list)

    @property
    def warnings(self):
        return [f for f in self.report.findings if f.severity == 'warning']

    def as_dict(self):
        return dict(project=self.project, name=self.name, files=self.files,
                    warnings=[dict(rule=f.rule, message=f.message, where=f.where)
                              for f in self.warnings],
                    confirm=[r.id for r in self.report.confirm], checks=self.checks,
                    left_out=[dict(file=f, why=why) for f, why in self.left_out], log=self.log)

    def text(self):
        return '\n'.join(
            [f'{self.project}: {self.name} published, {len(self.files)} files; checked through '
             f'{FINAL[-1]} with {len(self.warnings)} warnings']
            + [f'  WARNING {f.rule}: {f.message}' for f in self.warnings]
            + [f'  left out: {f} ({why})' for f, why in self.left_out]
            + [f'  {x}' for x in self.log]
            + ['  To confirm yourself: ' + ' '.join(r.id for r in self.report.confirm)])


def problems(report):
    """What keeps a report from passing: its errors, and what could not be checked."""
    out = [f'{f.rule}: {f.message}' + (f' ({f.where})' if f.where else '')
           for f in report.findings if f.severity == 'error']
    out += [f'{c["rule"]} not checked: {c["reason"]}' for c in report.coverage
            if c['status'] == 'missing']
    return list(dict.fromkeys(out))


class Build:
    """What build(ctx) gets.  The calls follow the stages: settings, libraries, the schematic,
    connect(), place(), route().

    `folder`: the project folder being made, where relative paths start; `name`: the
    project's name; `inputs`: the target folder when it exists, with the user's own files in
    it.  Copy those in with add(): never move or change them."""

    def __init__(self, ws, name=None):
        self._ws, self.folder = ws, ws.work
        self.inputs = ws.target if os.path.isdir(ws.target) else None
        self.stage, self.log = 'settings', []
        self._own = config_file(ws.target) if self.inputs else None
        given = self._own_name() if self._own else None
        self.name = given or name or os.path.basename(ws.target).replace('-', '_')
        if name and name != self.name:
            raise TargetError(f'{self._own} is for {self.name}, not {name}')
        if not NAME.fullmatch(self.name):
            raise TargetError(f'{self.name!r} is no project name: give one with --name')
        self._sch = self._drawn = self._spec = None
        self._erc = []
        self._verified, self._shorts = False, []
        config = os.path.join(self.folder, CONFIG)
        if self._own:
            shutil.copyfile(self._own, config)
        else:
            _write(config, settings_text(self.name))
        _write(self._file('.kicad_pro'), json.dumps(
            kicad_pro(self.name, uid('project', self.name, 'root')), indent=2) + '\n')

    def _own_name(self):
        """The project name in the target's own kicad-harness.toml, which the build keeps."""
        try:
            cfg, _ = read_settings(self._own)
        except UnsupportedSchema:
            raise
        except ValueError as e:
            raise TargetError(str(e)) from e
        if os.path.normpath(cfg.kicad_dir) != '.':
            raise TargetError(f'{self._own}: a build needs kicad_dir = "."')
        return cfg.name

    def _file(self, ext):
        return os.path.join(self.folder, self.name + ext)

    @property
    def board(self):
        """The .kicad_pcb being made."""
        return self._file('.kicad_pcb')

    def path(self, rel):
        """A path in the project folder; ValueError for one that leaves it."""
        path = os.path.normpath(os.path.join(self.folder, rel))
        if os.path.commonpath([path, self.folder]) != self.folder:
            raise ValueError(f'{rel} is outside the project folder')
        return path

    # -------------------------------------------------------------- settings and libraries
    def settings(self, text):
        """Write kicad-harness.toml: `text` is what follows its [project] table, so the
        [project.fab], [project.bom] ... and [intent] tables (`kh schema project`)."""
        if self._own:
            raise ValueError(f'{self._own} is the project\'s: change it there')
        path = os.path.join(self.folder, CONFIG)
        _write(path, f'[project]\nname = {json.dumps(self.name, ensure_ascii=False)}\n'
               f'schema_version = {SCHEMA}\n\n{text.strip()}\n')
        read_settings(path)                         # says what is wrong with it, now

    def symbols(self, lib, *symbols, folder='library'):
        """Write symbols (symbol.ic()) into <folder>/<lib>.kicad_sym, named `lib` in the
        project's sym-lib-table: place them as 'lib:NAME'.  Returns the file."""
        from .symbol import save
        self.stage = 'libraries'
        return save(self.path(os.path.join(folder, lib + '.kicad_sym')), *symbols,
                    project_dir=self.folder)

    def footprints(self, lib, folder='library'):
        """The footprint library <folder>/<lib>.pretty (footprint.Library), named `lib` in the
        project's fp-lib-table."""
        from .footprint import Library
        self.stage = 'libraries'
        return Library(lib, self.path(os.path.join(folder, lib + '.pretty')), self.folder)

    def add(self, source, dest):
        """Copy a file or folder of the user's (a datasheet, a 3D model, a DXF outline) to
        `dest` in the project.  Returns the copy's path."""
        path = self.path(dest)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.isdir(source):
            shutil.copytree(source, path, dirs_exist_ok=True)
        else:
            shutil.copyfile(source, path)
        return path

    # -------------------------------------------------------------- schematic
    def schematic(self, title=None):
        """The root schematic (sheet.Schematic) to draw on; connect() saves it."""
        from .sheet import Schematic
        self.stage = 'schematic'
        if self._sch is None:
            self._sch = Schematic.new(self._file('.kicad_sch'), title or self.name)
        return self._sch

    def connect(self):
        """Save the sheets, run the schematic and footprint checks, and return the
        connectivity (schematic.export()): nets {name: [(ref, pin, function)]} and parts."""
        from .schematic import export
        self.stage = 'schematic'
        if self._sch is None:
            raise BuildFailed(self.stage, 'nothing drawn: start with ctx.schematic()')
        self._sch.save()
        self._exclude_erc()
        self._gate(self.folder, BEFORE_LAYOUT)
        self._drawn = self._digest()
        return export(self._file('.kicad_sch'))

    def exclude_erc(self, type, refs, comment, match=''):
        """Accept an ERC violation on purpose (rule S3), as `kh sch exclude` does: its type
        ('pin_to_pin'), every reference it names, and why.  match: text in its description.
        connect() writes it into the project's ERC exclusions, where KiCad shows the comment,
        and fails when nothing matches or KiCad still reports it."""
        if not comment.strip():
            raise ValueError(f'exclude_erc({type!r}): say in `comment` why it is accepted')
        self._erc.append(dict(type=type, refs=list(refs), comment=comment, match=match))
        self._drawn = None

    def _exclude_erc(self):
        from .schematic import exclude_erc
        for rule in self._erc:
            keys, missed = exclude_erc(self._file('.kicad_sch'), [rule])
            what = f"{rule['type']} at {', '.join(rule['refs'])}"
            if missed:
                self._fail('KiCad still reports an excluded ERC violation', missed)
            if not keys:
                self._fail('exclude_erc() matches nothing', [f'{what}: no such ERC violation'])

    def _digest(self):
        h = hashlib.sha256()
        for d, dirs, files in os.walk(self.folder):
            dirs.sort()
            for f in sorted(files):
                if f.endswith(CONNECTIVITY):
                    h.update(os.path.join(d, f).encode())
                    with open(os.path.join(d, f), 'rb') as r:
                        h.update(hashlib.sha256(r.read()).digest())
        return h.hexdigest()

    def _connected(self):
        """Whether the sheets and libraries are the ones connect() checked."""
        if self._sch is not None:
            self._sch.save()
        return self._drawn is not None and self._digest() == self._drawn

    # -------------------------------------------------------------- board
    def place(self, hook=None, **data):
        """Make the board: outline, stack-up, constraints, net classes and footprints, from
        placement data as `kh schema placement` describes it (outline, layers, stackup, rules,
        netclasses, fixed, groups, fiducials, drawings ...).  hook(ctx) adds other graphics.
        Runs connect() first when the sheets changed since.  Returns build.Result."""
        from .pcb.build import build_new
        from .pcb.routes import Copper
        from .pcb.spec import new_board
        if not self._connected():
            self.connect()
        self.stage, self._verified, self._shorts = 'placement', False, []
        self._spec = None
        spec = new_board(data, self.folder, self.name)
        result = build_new(spec, hook)
        copper = Copper.read(self.board)
        if copper.tracks or copper.vias or copper.copper_zones():
            raise BuildFailed(self.stage, 'the hook of ctx.place() drew copper: draw it in '
                              'ctx.route(), after the placement is checked')
        self._spec = spec
        self.log += result.log
        return result

    def verify_placement(self):
        """Run the placement checks on the board; route() does before the first track."""
        if self._spec is None:
            raise BuildFailed(self.stage, 'no board yet: ctx.place(...) makes it')
        if not self._connected():
            raise BuildFailed('placement', 'the sheets or libraries changed after ctx.place(): '
                              'place the board again')
        self.stage = 'placement'
        self._gate(self.folder, BEFORE_ROUTING)
        self._verified = True

    def route(self, hook):
        """Check the placement, then draw the copper: hook(ctx) gets a pcb.hooks.HookContext
        (draw, router(), keepout() ...) and draws all of it.  Calling route() again draws it
        anew.  Copper on a pad of another net fails the build.  Returns copper.RouteResult."""
        from .pcb.copper import route_new
        if not (self._verified and self._connected()):
            self.verify_placement()
        self.stage = 'routing'
        self._spec.onto = self.board
        result = route_new(self._spec, hook)
        self.log += [x for x in result.log if x not in self.log]
        self._shorts = result.shorts
        if self._shorts:
            raise BuildFailed(self.stage, ' '.join(self._shorts))
        return result

    # -------------------------------------------------------------- checks
    def _fail(self, what, found):
        raise BuildFailed(self.stage, f'{what}:\n  ' + '\n  '.join(found), found)

    def _gate(self, folder, stages, ctx=None):
        report = rules.check(folder, stages=list(stages), ctx=ctx)
        if not report.ok():
            self._fail('the checks fail', problems(report))
        return report

    def _finish(self):
        """Sort out what is published and check a copy of it in another place, with the folder
        it was made in gone: the rules, and KiCad's own verdict in full (gates.shortfalls()).
        Returns (the report, what was left out, `checks` of the BuildResult)."""
        from .harness import gates
        from .rules import checks
        if self._sch is not None:
            self._sch.save()
        if self._spec is None:
            raise BuildFailed(self.stage, 'the script made no board: ctx.place(...)')
        self.stage = 'checks'
        if self._shorts:
            raise BuildFailed(self.stage, ' '.join(self._shorts))
        left_out = self._ws.collect()
        found = unportable(self._ws.ready, self._ws.token)
        if found:
            raise BuildFailed(self.stage, 'the project would not hold where it is published:\n  '
                              + '\n  '.join(found))
        shutil.copytree(self._ws.ready, self._ws.check)      # KiCad leaves files beside it
        ctx = checks.Context(load_project(self._ws.check), list(FINAL))
        report = self._gate(self._ws.check, FINAL, ctx)
        evidence = checks.evidence(ctx)
        short = gates.shortfalls(evidence, report)
        if short:
            self._fail('the board is not complete', [b.message for b in short])
        return report, left_out, gates.judged(short, evidence, report, FINAL)


def _write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


# ------------------------------------------------------------------ what may be published
def unportable(folder, token):
    """[problem] of a project that would not work in another place: paths that lead out of it
    or to a file it doesn't have, and traces of the run (`token`: the workspace's name)."""
    from .pcb.copper import HASH_PROPERTY
    out = []
    marks = [(token, 'names the build workspace'), (HASH_PROPERTY, 'holds a route stamp')]
    for d, _, files in os.walk(folder):
        for name in sorted(files):
            path = os.path.join(d, name)
            rel = os.path.relpath(path, folder)
            with open(path, 'rb') as f:
                data = f.read()
            out += [f'{rel} {what}' for mark, what in marks if mark.encode() in data]
            if name in TABLES:
                for lib in find_all(parse(data.decode('utf-8')), 'lib'):
                    uri = find(lib, 'uri')[1]
                    if not uri.startswith('${'):
                        out.append(f'{rel}: library {find(lib, "name")[1]} is at {uri}, not '
                                   'under ${KIPRJMOD} or one of KiCad\'s folders')
                    elif not _within(uri, folder):
                        out.append(f'{rel}: library {find(lib, "name")[1]} is not in the project '
                                   f'({uri})')
            elif name.endswith(('.kicad_mod', '.kicad_pcb')):
                models = {unescape(m) for m in MODEL.findall(data.decode('utf-8'))}
                out += [f'{rel}: 3D model {m} is an absolute path: copy it into the project '
                        '(ctx.footprints(...).model())' for m in sorted(models) if os.path.isabs(m)]
    p = load_project(folder)
    out += [f'sheet {f} is not in the project' for f in p.missing_sheets]
    out += [f'sheet {f} is outside the project' for f in sorted({f for _, _, f in p.sheets})
            if f.split(os.sep)[0] == os.pardir]
    return out


def _within(uri, folder):
    """Whether a ${KIPRJMOD} path is a file or folder of the project; True for other
    variables."""
    head, _, rel = uri.partition('/')
    if head != '${KIPRJMOD}':
        return True
    path = os.path.normpath(os.path.join(folder, rel))
    return path.startswith(folder + os.sep) and os.path.exists(path)


# ------------------------------------------------------------------ the program
@contextmanager
def program(source, entry='build'):
    """The build() of a program (or the function `entry`, for kh edit), its module in
    sys.modules while the block runs."""
    if not source.strip():
        raise ProgramError(f'no program on standard input: it defines {entry}(ctx)')
    try:
        code = compile(source, SCRIPT, 'exec', dont_inherit=True)
    except (SyntaxError, ValueError) as e:
        raise ProgramError(f'the {entry} script does not compile: {e}') from e
    module = ModuleType(f'kh_{entry}_script')
    sys.modules[module.__name__] = module
    try:
        with failures(lambda: 'script'):
            exec(code, module.__dict__)
        if not callable(getattr(module, entry, None)):
            raise ProgramError(f'the {entry} script defines no {entry}(ctx)')
        yield getattr(module, entry)
    finally:
        sys.modules.pop(module.__name__, None)


@contextmanager
def failures(stage):
    """Any failure as a BuildFailed that says the stage and the script's line."""
    try:
        yield
    except (BuildFailed, ProgramError, TargetError, PendingRecovery, ToolMissing):
        raise
    except (Exception, SystemExit) as e:           # exit() is no way to finish a build
        what = 'the script called exit()' if isinstance(e, SystemExit) else \
            f'{type(e).__name__}: {e}'
        raise BuildFailed(stage(), what + _line(e)) from e


def _line(e):
    lines, tb = [], e.__traceback__
    while tb:
        if tb.tb_frame.f_code.co_filename == SCRIPT:
            lines.append(tb.tb_lineno)
        tb = tb.tb_next
    return f' (script line {lines[-1]})' if lines else ''


def run(target, source, name=None):
    """`kh build TARGET --script -`: run the program `source` and publish what it makes to
    `target`, a new folder or one without a design.  Returns BuildResult; on any failure or
    interruption the target is as it was.  What the program prints goes to stderr."""
    refuse_unsupported(target)
    with redirect_stdout(sys.stderr), Workspace(target) as ws, program(source) as build:
        ctx = Build(ws, name)
        with failures(lambda: ctx.stage):
            build(ctx)
            report, left_out, checks = ctx._finish()
            ctx.stage = 'publication'
            files = ws.publish()
    return BuildResult(ws.target, ctx.name, files, report, checks, left_out, ctx.log + ws.notes)
