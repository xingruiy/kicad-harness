"""KiCad's stock libraries and a project's library tables.

- stock_dir(kind) / locate(kind): KiCad's own 'symbols', 'footprints' or '3dmodels' folder;
- symbol_libs() / symbol_names(): symbol libraries in either layout, KiCad's
  <Lib>.kicad_symdir folders (one .kicad_sym per symbol) or single <Lib>.kicad_sym files;
- lib_table(): {nickname: path} from a project's fp-lib-table or sym-lib-table; add_library()
  names a library there, by a path that holds when the project is moved (portable());
- load_symbol(): a symbol, `extends` resolved, ready for a schematic's lib_symbols;
- footprint_file() / model_file(): the files that a footprint's and a 3D model's name lead to;
- LibraryEdit: ctx.library of `kh edit`, which replaces entries of the project's own libraries.
"""
import copy
import glob
import os
import re

from .changes import DEFINITION, Edited, Unsupported, compare, honour
from .sexpr import S, dump, exact, find, find_all, footprint_node, parse
from .tools import which

KINDS = {'symbols': 'SYMBOL', 'footprints': 'FOOTPRINT', '3dmodels': '3DMODEL'}
DEFAULT_ROOTS = ('/usr/share/kicad', '/usr/local/share/kicad',
                 '/var/lib/flatpak/app/org.kicad.KiCad/current/active/files/share/kicad',
                 '/Applications/KiCad 11/KiCad.app/Contents/SharedSupport',
                 '/Applications/KiCad/KiCad.app/Contents/SharedSupport')
EXTRACTED = ('~/.local/share/kicad*-appimage/AppDir/share/kicad',   # extracted AppImages
             '~/.local/share/kicad*-appimage/AppDir/usr/share/kicad',
             '~/squashfs-root/usr/share/kicad', '~/squashfs-root/share/kicad')
SYMBOL_HEAD = re.compile(r'^\t\(symbol "([^"]+)"', re.M)


def roots():
    """[(folder, how it was found)] that may hold KiCad's stock data, best first: the
    AppImage's KICAD_STOCK_DATA_HOME, next to the kicad-cli in use, an extracted AppImage
    (~/.local/share/kicad-*-appimage/AppDir, ~/squashfs-root; the newest first), the
    usual installs."""
    out = []
    if os.environ.get('KICAD_STOCK_DATA_HOME'):
        out.append((os.environ['KICAD_STOCK_DATA_HOME'], 'env KICAD_STOCK_DATA_HOME'))
    cli = which('kicad-cli')
    if cli:
        d = os.path.dirname(os.path.realpath(cli))
        out += [(os.path.normpath(os.path.join(d, rel)), 'next to kicad-cli')
                for rel in ('../share/kicad', '../usr/share/kicad', '../SharedSupport')]
    found = {p for pattern in EXTRACTED for p in glob.glob(os.path.expanduser(pattern))}
    newest = sorted(found, key=lambda p: [int(n) for n in re.findall(r'\d+', p)], reverse=True)
    out += [(p, 'extracted AppImage') for p in newest]
    return out + [(d, 'default') for d in DEFAULT_ROOTS]


def locate(kind):
    """(folder, how it was found) of the stock `kind` library: KICAD11_* / KICAD10_* /
    KICAD9_* / KICAD_*_DIR when set, else the first root that has it ('not found' if none)."""
    for v in ('11', '10', '9', ''):
        env = f'KICAD{v}_{KINDS[kind]}_DIR'
        if os.environ.get(env):
            return os.environ[env], f'env {env}'
    for root, how in roots():
        if os.path.isdir(os.path.join(root, kind)):
            return os.path.join(root, kind), how
    return os.path.join(DEFAULT_ROOTS[0], kind), 'not found'


def stock_dir(kind):
    """KiCad's stock 'symbols', 'footprints' or '3dmodels' folder."""
    return locate(kind)[0]


def symbol_libs(folder=None):
    """{library: path} of the symbol libraries in a folder (default: the stock one), both
    .kicad_symdir folders and .kicad_sym files."""
    folder = folder or stock_dir('symbols')
    out = {}
    for ext in ('.kicad_symdir', '.kicad_sym'):
        for p in sorted(glob.glob(os.path.join(glob.escape(folder), '*' + ext))):
            out.setdefault(os.path.basename(p)[:-len(ext)], p)
    return out


def symbol_names(path):
    """Names of the symbols in a .kicad_symdir folder or a .kicad_sym file."""
    if os.path.isdir(path):
        return sorted(f[:-len('.kicad_sym')] for f in os.listdir(path)
                      if f.endswith('.kicad_sym'))
    return SYMBOL_HEAD.findall(open(path, encoding='utf-8').read())


def lib_table(project_dir, kind='fp'):
    """{nickname: path} from the project's fp-lib-table (kind 'fp') or sym-lib-table
    ('sym'), with ${KIPRJMOD} and the stock ${KICADn_*_DIR} variables resolved."""
    path = os.path.join(project_dir, f'{kind}-lib-table')
    if not os.path.exists(path):
        return {}
    stock = {'FOOTPRINT': 'footprints', 'SYMBOL': 'symbols', '3DMODEL': '3dmodels'}

    def var(m):
        return os.environ.get(m.group(0)[2:-1]) or stock_dir(stock[m.group(1)])
    out = {}
    for lib in find_all(parse(open(path, encoding='utf-8').read()), 'lib'):
        fields = {x[0]: x[1] for x in lib[1:] if isinstance(x, list) and len(x) > 1}
        uri = fields.get('uri', '').replace('${KIPRJMOD}', project_dir)
        uri = re.sub(r'\$\{KICAD\d*_(FOOTPRINT|SYMBOL|3DMODEL)_DIR\}', var, uri)
        out[fields['name']] = os.path.normpath(os.path.expandvars(uri))
    return out


def portable(path, project_dir):
    """A file or folder of the project as KiCad finds it wherever the project is moved:
    ${KIPRJMOD}/library/x.step.  A path that starts with a variable stays as it is; a
    relative one is taken from the project folder.  ValueError for one outside it."""
    if path.startswith('${'):
        return path
    root = os.path.realpath(project_dir)
    rel = os.path.relpath(os.path.realpath(os.path.join(root, path)), root)
    if rel.split(os.sep)[0] == os.pardir:
        raise ValueError(f'{path} is outside the project folder {project_dir}: copy it into the '
                         'project, so that it moves with it')
    return '${KIPRJMOD}/' + rel.replace(os.sep, '/')


def add_library(project_dir, kind, name, path, descr=''):
    """Name a project library in its fp-lib-table (kind 'fp') or sym-lib-table ('sym'), made
    when missing; an entry of that name is replaced, the others stay.  The path, at any depth
    in the project, is written relative to ${KIPRJMOD}.  Returns that path."""
    uri = portable(path, project_dir)
    table = os.path.join(project_dir, f'{kind}-lib-table')
    if os.path.exists(table):
        with open(table, encoding='utf-8') as f:
            tree = parse(f.read())
    else:
        tree = S(f'{kind}_lib_table', S('version', 7))
    tree[1:] = [x for x in tree[1:] if not (isinstance(x, list) and x[0] == 'lib'
                                            and find(x, 'name')[1] == name)]
    tree.append(S('lib', S('name', name), S('type', 'KiCad'), S('uri', uri), S('options', ''),
                  S('descr', descr)))
    with open(table, 'w', encoding='utf-8') as f:
        f.write(dump(tree) + '\n')
    return uri


def library_symbols(path, name):
    """{name: node} of the symbols `name` needs from a library (it and the symbol it
    extends, if any)."""
    if os.path.isdir(path):
        files = [os.path.join(path, name + '.kicad_sym')]
    else:
        files = [path]
    out = {}
    while files:
        f = files.pop()
        if not os.path.exists(f):
            continue
        for s in find_all(parse(open(f, encoding='utf-8').read()), 'symbol'):
            out[s[1]] = s
            ext = find(s, 'extends')
            if ext and ext[1] not in out and os.path.isdir(path):
                files.append(os.path.join(path, ext[1] + '.kicad_sym'))
    return out


def field_name(p):
    """A property node's field name: (property "Name" "value" ...), or a library-only
    (property private "Name" "value" ...)."""
    return p[2] if p[1] == 'private' and len(p) > 3 and isinstance(p[2], str) else p[1]


def load_symbol(lib_id, project_dir=None):
    """The symbol `lib_id` (Device:R) from the project's sym-lib-table, else the stock
    library, as a schematic's lib_symbols holds it: named lib_id, with a derived symbol's
    units copied from its parent."""
    path, name = symbol_library(lib_id, project_dir), lib_id.split(':', 1)[1]
    syms = library_symbols(path, name) if path else {}
    if name not in syms:
        raise KeyError(f'symbol {lib_id} ({path or "no library " + lib_id.split(":")[0]})')
    return flat_symbol(syms, name, lib_id)


def symbol_library(lib_id, project_dir=None):
    """The library file or folder of a symbol, the project's or KiCad's; None when there is
    none."""
    nick = lib_id.split(':', 1)[0]
    return (lib_table(project_dir, 'sym') if project_dir else {}).get(nick) or \
        symbol_libs().get(nick)


def sheet_copy(sym, path):
    """A symbol of the library `path` as a sheet of any version can hold it: in a file from
    before 2025-03-18 '~' stands for an empty text, and in a later one it is a '~'."""
    if os.path.isdir(path):
        path = next(iter(sorted(glob.glob(os.path.join(glob.escape(path), '*.kicad_sym')))))
    with open(path, encoding='utf-8') as f:
        version = re.search(r'\(version (\d+)\)', f.read(400))
    sym = copy.deepcopy(sym)
    if version and int(version[1]) < 20250318:
        texts = [(p, p.index(field_name(p)) + 1) for p in find_all(sym, 'property')]
        texts += [(find(p, 'name'), 1) for u in find_all(sym, 'symbol')
                  for p in find_all(u, 'pin')]
        for node, i in texts:
            if node[i] == '~':
                node[i] = ''
    return sym


def flat_symbol(syms, name, lib_id):
    """Symbol `name` of {name: node}, named lib_id, with what it takes from the symbol that it
    extends."""
    sym = syms[name]
    ext = find(sym, 'extends')
    if ext:                     # what the child doesn't set comes from the parent
        if ext[1] not in syms:
            raise KeyError(f'symbol {ext[1]}, which {lib_id} extends')
        parent = flat_symbol(syms, ext[1], ext[1])
        own = [x for x in sym if not (isinstance(x, list) and x[0] == 'extends')]
        key = lambda x: (x[0], field_name(x) if x[0] == 'property' else None)
        keys = {key(x) for x in own[2:] if isinstance(x, list)}
        units = []
        for x in parent[2:]:
            if not isinstance(x, list):
                continue
            if x[0] == 'symbol':
                units.append([x[0], x[1].replace(ext[1], name, 1), *x[2:]])
            elif key(x) not in keys:
                own.append(x)
        sym = own + units
    sym = list(sym)
    sym[1] = lib_id
    return sym


def all_symbols(path):
    """{name: node} of every symbol in a library, either layout."""
    files = sorted(glob.glob(os.path.join(glob.escape(path), '*.kicad_sym'))) \
        if os.path.isdir(path) else [path]
    out = {}
    for f in files:
        with open(f, encoding='utf-8') as text:
            out.update((s[1], s) for s in find_all(parse(text.read()), 'symbol'))
    return out


def family(syms, name):
    """[name, and the symbols of {name: node} derived from it (extends), at any depth]."""
    out = [name]
    for parent in out:                                          # it grows while it is read
        out += [n for n, s in syms.items()
                if n not in out and (find(s, 'extends') or [0, None])[1] == parent]
    return out


def nicknames(libs, file):
    """The names in {nickname: path} of the library that `file` is, or lies in."""
    file = os.path.normpath(file)
    return [n for n, path in libs.items()
            if os.path.normpath(path) in (file, os.path.dirname(file))]


def footprint_file(fpid, project_dir=None):
    """The .kicad_mod of a footprint (lib:NAME), from the project's fp-lib-table or else the
    stock library; None when there is none."""
    lib, _, name = fpid.partition(':')
    folder = (lib_table(project_dir) if project_dir else {}).get(lib) or \
        os.path.join(stock_dir('footprints'), lib + '.pretty')
    path = os.path.join(folder, name + '.kicad_mod')
    return path if name and os.path.isfile(path) else None


def model_file(path, project_dir):
    """The file that a footprint's 3D model path leads to, its variables resolved."""
    s = path.replace('${KIPRJMOD}', project_dir)
    s = re.sub(r'\$\{KICAD\d*_3DMODEL_DIR\}', lambda m: stock_dir('3dmodels'), s)
    return os.path.expandvars(s)


# ------------------------------------------------------------------ ctx.library of `kh edit`
class LibraryEdit:
    """Replaces an entry of a library that the project has for itself, in one step with the
    copies of it that the sheets keep:

        ctx.library.impact('parts:CAP')                       # where it is used
        ctx.library.update('parts:CAP', symbol, scope='all')
        ctx.library.update('parts:C_0805', footprint)         # a .kicad_mod's text, or its tree

    Only files that the project's own library tables name, inside the project, are written.  An
    entry that several parts use is changed for all of them or not at all (Shared says where)."""

    def __init__(self, ctx):
        self._ctx, self._dir = ctx, ctx.project.kicad_dir
        self._trees, self._written = {}, {}                     # {document: tree}, {.: text}
        self.made = set()             # (document, uuid) of the sheets' copies that follow it

    @property
    def files(self):
        """The library files changed so far, relative to the project root."""
        return list(self._trees)

    def impact(self, lib_id, kind='symbol'):
        """[Instance]: every place where a symbol, itself or through one that extends it, or a
        footprint (kind='footprint') is used."""
        uses, (nick, _, name) = self._ctx.sch.uses(), lib_id.partition(':')
        if kind == 'footprint':
            return uses.of_footprint(lib_id)
        path = symbol_library(lib_id, self._dir)
        names = family(all_symbols(path), name) if path else [name]
        return uses.of_symbol(*(nick + ':' + n for n in names))

    def update(self, lib_id, definition, scope=None, allow_missing_model=False):
        """Put `definition`, a (symbol ...) or (footprint ...) as a tree or as text, in the place
        of lib_id ('parts:CAP'), or add it to a symbol library that doesn't have it.  scope:
        'all', or the references that use it; needed when more than one part does.

        Refused, with nothing changed: pins that would leave their wires or their pads, a
        sheet whose copy is neither the old nor the new symbol, a 3D model that is not there
        (allow_missing_model takes it).  Returns Edited."""
        new = parse(definition if isinstance(definition, str) else exact(definition))
        new = footprint_node(new) or new
        nick, _, name = lib_id.partition(':')
        if new[0] not in ('symbol', 'footprint') or str(new[1]) != name:
            raise ValueError(f'{lib_id}: the definition is ({new[0]} {str(new[1])[:40]} ...), '
                             f'not a symbol or a footprint named {name}')
        kind = 'sym' if new[0] == 'symbol' else 'fp'
        doc, libs = self._target(nick, name, kind), lib_table(self._dir, kind)
        tree = self._trees.get(doc) or parse(self._ctx.libraries[doc])
        nicks = nicknames(libs, self._ctx.path(doc))
        if kind == 'sym':
            return self._symbol(doc, tree, new, all_symbols(libs[nick]), nicks, scope)
        return self._footprint(doc, tree, new, [f'{n}:{name}' for n in nicks], scope,
                               allow_missing_model)

    def _target(self, nick, name, kind):
        """The file of an entry, relative to the root.  Unsupported unless it is the project's."""
        path, root = lib_table(self._dir, kind).get(nick), os.path.realpath(self._ctx.folder)
        if path is None:
            raise Unsupported(f"{nick}:{name}: the project's {kind}-lib-table names no library "
                              f"{nick}. An edit writes to the project's own libraries alone")
        if os.path.isdir(path):
            path = os.path.join(path, name + ('.kicad_sym' if kind == 'sym' else '.kicad_mod'))
        doc = os.path.relpath(os.path.realpath(path), root)
        if doc.split(os.sep)[0] == os.pardir:
            raise Unsupported(f'{nick}:{name}: the library is outside the project ({path})')
        if doc not in self._ctx.libraries:
            raise Unsupported(f'{nick}:{name}: there is no {doc}. An edit changes the files that '
                              'are there: a new library or footprint file is made in KiCad')
        return doc

    def _symbol(self, doc, tree, new, syms, nicks, scope):
        from .symbol import pin_changes, pin_names
        ctx, name, then = self._ctx, str(new[1]), {}
        old, after = syms.get(name), {**syms, name: new}
        for nick in nicks:
            for n in family(syms, name):
                then[f'{nick}:{n}'] = (
                    flat_symbol(syms, n, n) if n in syms else None,
                    sheet_copy(flat_symbol(after, n, f'{nick}:{n}'), ctx.path(doc)))
        uses = ctx.sch.uses()
        rows = [r for r in uses.symbols if r['lib_id'] in then]
        places = [uses.instance(r) for r in rows]
        lib_id = f'{nicks[0]}:{name}'
        _honour(f'library symbol {lib_id}', places, scope)
        problems = []
        for r in rows:
            ref, copied, (was, now) = r['ref'], ctx.sch.drawn(r), then[r['lib_id']]
            if r['drawn'] != r['lib_id'] or copied is None or pin_names(copied) not in (
                    was and pin_names(was), pin_names(now)):
                problems.append(f'{ref}: {uses.document(r["file"])} draws it from a copy that is '
                                "not the library's: update it from the library in KiCad first")
                continue
            problems += [f'{ref}: {x}' for x in pin_changes(copied, now, int(r['unit']))]
            if r['footprint']:
                problems += [f'{ref}: {x}' for x in self.pin_map(
                    now, r['footprint'], placed=ctx.sch.node(r))]
        _refuse(lib_id, problems)
        if old == new:
            return Edited([], places)
        entry = next((s for s in find_all(tree, 'symbol') if s[1] == name), None)
        if entry is None:
            tree.append(new)
        else:
            entry[:] = new
        self._keep(doc, tree)
        copies = ctx.sch.renew({k: now for k, (_, now) in then.items()}, rows)
        self.made |= set(copies)
        return Edited([(doc, DEFINITION + name), *copies], places)

    def _footprint(self, doc, tree, new, fpids, scope, allow_missing_model):
        from .footprint.read import missing_models, pad_numbers
        ctx, old, heads = self._ctx, footprint_node(tree), ('version', 'generator',
                                                            'generator_version')
        own = [x for x in new[2:] if not (isinstance(x, list) and x[0] in heads)]
        # the file says its version: in the footprint, or around it
        head = [find(new, k) or find(old, k) for k in heads] if old is tree else []
        new = [*new[:2], *(x for x in head if x), *own]
        uses = ctx.sch.uses()
        places = uses.of_footprint(*fpids)
        _honour(f'library footprint {fpids[0]}', places, scope)
        problems = []
        for r in uses.symbols:
            if r['footprint'] in fpids and ctx.sch.drawn(r) is not None:
                problems += [r['ref'] + ': ' + x for x in self.pin_map(
                    ctx.sch.drawn(r), fpids[0], pad_numbers(new), ctx.sch.node(r))]
        if not allow_missing_model:
            problems += [f'3D model {m} is not there' for m in missing_models(new, self._dir)]
            if find(old, 'model') and not find(new, 'model'):
                problems.append(f'it has no 3D model, and had {find(old, "model")[1]}')
        _refuse(fpids[0], problems)
        if old == new:
            return Edited([], places)
        old[:] = new
        self._keep(doc, tree)
        return Edited([(doc, DEFINITION + str(new[1]))], places)

    def pin_map(self, sym, fpid, pads=None, placed=()):
        """[problem] that keeps the pins of a library symbol, all its units, from the pads of a
        footprint (footprint.check_pin_map)."""
        from .footprint.checks import check_pin_map
        from .footprint.read import pad_numbers, read_node
        if pads is None:
            path = footprint_file(fpid, self._dir)
            if path is None:
                return [f'footprint {fpid} is not found, so its pads can not be checked']
            pads = pad_numbers(read_node(path))
        return check_pin_map(fpid, sym, pads, placed)

    def _keep(self, doc, tree):
        """Have the staged file too, for what is placed after this."""
        self._trees[doc], self._written[doc] = tree, exact(tree) + '\n'
        with open(self._ctx.path(doc), 'w', encoding='utf-8') as f:
            f.write(self._written[doc])

    def changes(self):
        out = []
        for doc, tree in self._trees.items():
            with open(self._ctx.path(doc), encoding='utf-8') as f:
                if f.read() != self._written[doc]:
                    raise Unsupported(f'{doc}: changed through ctx.library and as a file: do one')
            out += compare(parse(self._ctx.libraries[doc]), tree, doc)
        return out


def _refuse(lib_id, problems):
    if problems:
        raise Unsupported(f'{lib_id} is no replacement: ' + '; '.join(dict.fromkeys(problems)))


def _honour(what, places, scope):
    """changes.honour(), where a definition that one part alone uses needs no scope."""
    drawn = [i for i in places if i.sheet]
    alone = len({i.ref for i in places}) == 1 and len({i.unit for i in drawn}) == len(drawn)
    honour(what, places, [i.id for i in places] if alone else (), scope)
