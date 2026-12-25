"""KiCad's reads of a project, made on a disposable copy of it.

kicad-cli writes beside the files it opens: `sch erc`, `sch export netlist` and `pcb drc` each
replace the project's .kicad_prl, the user's own view of it, or make one.  A check changes
nothing in a project, so KiCad gets a copy of what it reads, and the copy goes when it is done.

Each file lies below the temporary folder at its own absolute path.  So what the project finds
relative to its folder is found in the copy too, also above it (${KIPRJMOD}/../parts.pretty),
and without the temporary folder's name a path in KiCad's answer is the project's again."""
import glob
import json
import os
import re
import shutil
import tempfile

from ..schematic import sheet_instances
from ..sexpr import find_all, parse

OWN = ('.kicad_pro', '.kicad_prl', '.kicad_dru', '.kicad_sch', '.kicad_pcb')
TABLES = ('fp-lib-table', 'sym-lib-table', 'design-block-lib-table')
PROJECT = re.compile(r'\$[{(]KIPRJMOD[})]')
SIM_LIBRARY = re.compile(r'\(property\s+"Sim\.Library"\s+"([^"]+)"')
# a damaged file is copied as it is, without what it leads to: KiCad says what is wrong with it
DAMAGED = (AssertionError, AttributeError, IndexError, KeyError, OSError, TypeError, ValueError)


def project_path(uri, folder):
    """The path of what KiCad finds from the project's folder by `uri`; None for what it finds
    wherever the project is: an absolute path, another variable's, a URL."""
    path = os.path.expandvars(PROJECT.sub(lambda m: folder, uri))
    if not path or '$' in path or '://' in path or (
            os.path.isabs(path) and not PROJECT.search(uri)):
        return None
    return os.path.normpath(os.path.join(folder, path))


def libraries(table, folder, above=()):
    """The libraries that a library table names from the project's folder, and those of the
    tables that it names."""
    out = []
    try:
        with open(table, encoding='utf-8') as f:
            rows = [{x[0]: x[1] for x in lib[1:] if isinstance(x, list) and len(x) > 1}
                    for lib in find_all(parse(f.read()), 'lib')]
    except DAMAGED:
        return out
    for row in rows:
        uri = str(row.get('uri', ''))
        path = project_path(uri, folder)
        out += [path] if path else []
        if row.get('type') == 'Table' and uri not in above:
            out += libraries(path or os.path.expandvars(uri), folder, (*above, uri))
    return out


def _sheets(p):
    """The sheet files as the hierarchy is now (p.sheets keeps what it first read)."""
    if not os.path.exists(p.schematic):
        return []
    try:
        return [os.path.join(p.kicad_dir, f) for _, _, f in sheet_instances(p.schematic)]
    except DAMAGED:
        return glob.glob(os.path.join(glob.escape(p.kicad_dir), '**', '*.kicad_sch'),
                         recursive=True)


def _named(p, sheets):
    """What the project file and the sheets name by a path: drawing sheets, and the models
    that ERC reads when its simulation test is on."""
    out = []
    try:
        with open(os.path.join(p.kicad_dir, p.config.name + '.kicad_pro'), encoding='utf-8') as f:
            data = json.load(f)
        out += [data.get(k, {}).get('page_layout_descr_file') or '' for k in ('schematic',
                                                                              'pcbnew')]
    except DAMAGED:
        pass
    for sheet in sheets:
        try:
            with open(sheet, encoding='utf-8') as f:
                out += SIM_LIBRARY.findall(f.read())
        except DAMAGED:
            pass
    return out


def sources(p):
    """The files and library folders of project p that KiCad finds from its folder, as absolute
    paths; also those that are not there."""
    folder, sheets = p.kicad_dir, _sheets(p)
    tables = [os.path.join(folder, t) for t in TABLES]
    out = [os.path.join(folder, p.config.name + ext) for ext in OWN] + tables + sheets
    for table in tables:
        out += libraries(table, folder)
    out += filter(None, (project_path(uri, folder) for uri in _named(p, sheets)))
    return list(dict.fromkeys(map(os.path.normpath, out)))


def copy(p, top):
    """Copy the sources() of project p below the folder `top`; of a library folder its files.
    Links are followed: nothing in the copy leads back to the project."""
    os.makedirs(top + p.kicad_dir, exist_ok=True)
    for path in sources(p):
        files = [path]
        if os.path.isdir(path):
            os.makedirs(top + path, exist_ok=True)       # an empty library is a library
            files = [os.path.join(path, f) for f in sorted(os.listdir(path))]
        for f in files:
            if os.path.isfile(f) and not os.path.exists(top + f):
                os.makedirs(os.path.dirname(top + f), exist_ok=True)
                shutil.copyfile(f, top + f)


def at_home(found, top):
    """What KiCad found in a copy below `top`, with the project's own paths."""
    if isinstance(found, str):
        return found.replace(top, '')
    if isinstance(found, dict):
        return {k: at_home(v, top) for k, v in found.items()}
    if isinstance(found, (list, tuple)):
        return type(found)(at_home(x, top) for x in found)
    return found


def on_copy(p, path, read):
    """read(the copy of `path`), on a new copy of project p that is deleted after it.  `path` is
    a file of p; what is returned, or raised as a RuntimeError, names p's files."""
    with tempfile.TemporaryDirectory(prefix='kh-read-') as d:
        top = os.path.realpath(d)
        copy(p, top)
        try:
            return at_home(read(top + path), top)
        except RuntimeError as e:                        # ToolMissing too
            raise type(e)(at_home(str(e), top)) from e
