"""What each design stage covers, as two hashes:

- fingerprint(): path, mtime, ctime and size of the stage's files, and the content of the
  native ones (NATIVE), cheap enough for every hook call, to tell that something changed
  (fingerprints(own=True): only the files no earlier stage covers, own_files());
- content(): what the stage is about, to tell that a confirmation was made before a
  change. The schematic is its parts, nets and notes, not where they are drawn. Placement
  covers footprint positions, pad geometry, courtyards and the outline. Routing tracks the
  copper independently, without the silkscreen. The [intent] table is split the same way
  (INTENT_KEYS). Content hashes are cached by fingerprint, outside the project
  (state.cache_path: inputs.json).
"""
import glob
import hashlib
import json
import os

from ..rules import STAGES
from ..sexpr import find, find_all, footprint_at, parse
from . import state as S

EDGE_LAYERS = ('Edge.Cuts',)
COPPER_KEYS = ('segment', 'arc', 'via', 'zone')
INTENT_KEYS = {'placement': ('groups', 'zones', 'placement', 'thermal', 'noise', 'ground_nets'),
               'routing': ('nets', 'loads', 'load_cases', 'thermal', 'ground_nets', 'routing')}
# read for every fingerprint: a rewrite can keep a file's size and time stamps
NATIVE = ('.kicad_sch', '.kicad_pcb', '.kicad_pro', '.kicad_dru', '.kicad_sym', '.kicad_mod',
          '-lib-table', '.toml')


def _glob(*parts, recursive=False):
    return sorted(p for p in glob.glob(os.path.join(*parts), recursive=recursive)
                  if os.path.isfile(p))


def files(p, stage):
    """The files (absolute paths) a stage covers in project p (a ProjectPaths)."""
    kd, lib = p.kicad_dir, p.library
    if stage == 'process':
        out = [settings_file(p), os.path.join(p.root, 'README.md')]
        out += _glob(p.datasheets, '**', '*', recursive=True)
    elif stage == 'schematic':
        out = _glob(kd, '*.kicad_sch') + _glob(lib, '*.kicad_sym')
        # Include referenced subdirectories without scanning build trees and backups.
        if os.path.isfile(p.schematic):
            from ..schematic import sheet_tree, top_sheets
            for _, top in top_sheets(p.schematic):
                out.append(os.path.join(kd, top))
                try:
                    out += [os.path.join(kd, sub) for _, sub in sheet_tree(out[-1])]
                except (AssertionError, ValueError, OSError, IndexError):
                    pass  # broken sheet: the top-level file still invalidates the check
        out += [os.path.join(kd, 'sym-lib-table'), pro_file(p), *_own_libs(p, 'sym_libs')]
    elif stage == 'footprints':
        out = _glob(lib, '*.pretty', '**', '*', recursive=True)
        out += _glob(lib, '*.3dshapes', '**', '*', recursive=True)
        for folder in _own_libs(p, 'fp_libs'):
            out += _glob(glob.escape(folder), '*.kicad_mod')
        out.append(os.path.join(kd, 'fp-lib-table'))
    elif stage == 'placement':
        out = [p.board, settings_file(p)]
    elif stage == 'routing':
        out = [p.board, settings_file(p), pro_file(p),
               os.path.splitext(p.board)[0] + '.kicad_dru']
    elif stage == 'fab':
        out = [p.board, settings_file(p)]
        out += _glob(p.path(p.config.fab.output), '**', '*', recursive=True)
    else:
        raise ValueError(f'no stage {stage!r}; stages: {", ".join(STAGES)}')
    return [f for f in dict.fromkeys(out) if f and os.path.isfile(f)]


def _own_libs(p, kind):
    """The libraries inside the project that its own table names (kind: fp_libs, sym_libs),
    wherever it keeps them; none while the table doesn't parse."""
    try:
        libs = getattr(p, kind).values()
    except (ValueError, KeyError, IndexError, AssertionError, OSError):
        return []
    return [lib for lib in libs if os.path.normpath(lib).startswith(p.root + os.sep)]


def pro_file(p):
    return os.path.join(p.kicad_dir, p.config.name + '.kicad_pro')


def sources(p):
    """{path relative to the root: (type, SHA-256)} of the native files a project is made of:
    its settings, .kicad_pro, custom rules and library tables, every sheet, the board, and
    the libraries of its own (a folder of footprints or symbols as one).  By content alone:
    a time stamp or an editor's dirty flag says nothing about it."""
    stem = os.path.join(p.kicad_dir, p.config.name)
    rows = [('settings', settings_file(p)), ('project', stem + '.kicad_pro'),
            ('rules', stem + '.kicad_dru')]
    rows += [('table', os.path.join(p.kicad_dir, t)) for t in ('fp-lib-table', 'sym-lib-table')]
    rows += [('sheet', os.path.normpath(os.path.join(p.kicad_dir, f))) for _, _, f in p.sheets]
    rows.append(('board', p.board))
    libs = [*p.fp_libs.values(), *p.sym_libs.values()]
    rows += [('library', lib) for lib in libs
             if os.path.normpath(lib).startswith(p.root + os.sep)]
    out = {}
    for kind, path in rows:
        if path and os.path.exists(path):
            out[os.path.relpath(path, p.root)] = (kind, content_hash(path))
    return out


def changed(then, now):
    """The names whose value differs, or that only one of two {name: fingerprint} has."""
    return sorted(k for k in then.keys() | now.keys() if then.get(k) != now.get(k))


def content_hash(path):
    """The SHA-256 of a file; of a library folder, that of its footprints' or symbols' names
    and contents."""
    if not os.path.isdir(path):
        return _file_hash(path)
    rows = [f'{os.path.relpath(f, path)} {_file_hash(f)}'
            for f in _glob(glob.escape(path), '**', '*.kicad_*', recursive=True)
            if f.endswith(('.kicad_mod', '.kicad_sym'))]
    return hashlib.sha256('\n'.join(rows).encode()).hexdigest()


def settings_file(p):
    """kicad-harness.toml, with the [intent] that the board is held to; None without one."""
    from ..project import config_file
    return config_file(p.root)


def own_files(p):
    """{stage: its files that no earlier stage covers}: placement owns the board, routing owns
    custom rules and fab owns its outputs.  kicad-harness.toml is process's, also where its
    [intent] is placement's and routing's."""
    seen, out = set(), {}
    for s in STAGES:
        fs = files(p, s)
        out[s] = [f for f in fs if f not in seen]
        seen.update(fs)
    return out


def _fingerprint(p, paths):
    rows = []
    for f in paths:
        if f.endswith(NATIVE):
            rows.append(_file_hash(f))
        st = os.stat(f)
        rows.append(f'{os.path.relpath(f, p.root)} {st.st_mtime_ns} {st.st_ctime_ns} {st.st_size}')
    return _hash(rows)


def fingerprint(p, stage):
    paths = files(p, stage)
    if stage == 'footprints' and _due(p, stage):
        paths += files(p, 'schematic') + files(p, 'placement')
    if stage == 'fab' and _due(p, stage):
        paths += files(p, 'schematic')
    return _fingerprint(p, paths) + ('-2' if stage == 'placement' else '')


def extra_fingerprint(p):
    """What the checks read besides the stages' files: kicad-harness's own code (a fixed
    checker finds other things), kicad-cli, the rendered sheets (P3), shared datasheet
    folders above the project and the inventory (P1)."""
    import kicad_harness

    from ..rules import checks
    from ..tools import which
    pkg = os.path.dirname(os.path.abspath(kicad_harness.__file__))
    paths = _glob(pkg, '**', '*.py', recursive=True) + _glob(pkg, '**', '*.yaml',
                                                              recursive=True)
    paths += _glob(p.docs, '**', '*.svg', recursive=True)
    for d in checks.datasheet_dirs(checks.Context(p)):
        if os.path.abspath(d) != os.path.abspath(p.datasheets):     # that one is process's
            paths += _glob(d, '*')
    if p.config.bom.inventory:
        paths.append(p.path(p.config.bom.inventory))
    rows = [kicad_harness.__version__]
    for tool in ('kicad-cli', 'pdftotext', 'pdfinfo'):
        executable = which(tool)
        rows.append(f'{tool} {executable}')
        if executable:
            paths.append(executable)
    for f in paths:
        try:
            st = os.stat(f)
        except OSError:
            continue
        rows.append(f'{f} {st.st_mtime_ns} {st.st_ctime_ns} {st.st_size}')
    return _hash(rows)


def _hash(rows):
    return hashlib.sha256('\n'.join(rows).encode()).hexdigest()[:16]


def _file_hash(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


_TREES = {}             # path: (sha256 of the file, its parsed tree)


def _board_tree(path):
    """The parsed board, or None when it doesn't parse.  Placement and routing both read
    it: parsed once while its bytes are the same (a rewrite can keep mtime, ctime and size)."""
    data = open(path, 'rb').read()
    h = hashlib.sha256(data).digest()
    hit = _TREES.get(path)
    if hit and hit[0] == h:
        return hit[1]
    try:
        tree = parse(data.decode('utf-8'))
    except Exception:
        tree = None
    _TREES[path] = (h, tree)
    return tree


READ_ONLY_LAYERS = ('F.SilkS', 'B.SilkS', 'F.Fab', 'B.Fab')     # there to be read


def _without_print(fp):
    """A footprint without what is only there to be read: where its fields stand and how they
    look (their values stay), and its texts and drawings on the silkscreen and Fab."""
    out = []
    for x in fp:
        key = str(x[0]) if isinstance(x, list) and x else ''
        layer = str((find(x, 'layer') or ['', ''])[1]) if key else ''
        if key == 'property' and not layer.endswith('.Cu'):
            x = x[:3]
        elif key.startswith('fp_') and layer in READ_ONLY_LAYERS:
            continue
        out.append(x)
    return out


def _board_rows(path, stage):
    """The parts of the board a stage covers, as text rows (order kept from the file)."""
    from ..sexpr import dump
    tree = _board_tree(path)
    if tree is None:                           # a board that doesn't parse: hash it whole
        return [_file_hash(path)]
    rows = []
    for node in tree[1:]:
        if not isinstance(node, list) or not node:
            continue
        key = str(node[0])
        if stage == 'placement':
            if key == 'footprint':
                ref = next((x[2] for x in find_all(node, 'property')
                            if len(x) > 2 and x[1] == 'Reference'), '')
                at, layer = footprint_at(node), find(node, 'layer')
                rows.append(f'fp {node[1]} {ref} {dump(at)} {dump(layer)}')
                for item in node[2:]:
                    if not isinstance(item, list) or not item:
                        continue
                    if item[0] == 'pad':
                        # Connectivity belongs to routing. Pad dimensions affect placement.
                        rows.append(dump([x for x in item if not isinstance(x, list)
                                          or x[0] not in ('net', 'uuid', 'pinfunction',
                                                          'pintype', 'zone_layer_connections')]))
                    elif str(item[0]).startswith('fp_'):
                        layer = find(item, 'layer')
                        if layer and layer[1] in ('F.CrtYd', 'B.CrtYd', 'Edge.Cuts'):
                            rows.append(dump(item))
            elif key.startswith('gr_') and (find(node, 'layer') or [None, None])[1] \
                    in EDGE_LAYERS:
                rows.append(dump(node))
        elif stage == 'routing':
            if key in COPPER_KEYS or key in ('setup', 'layers', 'net', 'footprint'):
                # Include pad connectivity, placement and actual plane fills in R2 evidence.
                rows.append(dump(_without_print(node) if key == 'footprint' else node))
    return rows


def netlist(p):
    """(nets, parts) of the schematic (schematic.export), or None when KiCad can't tell."""
    from ..rules.readonly import on_copy
    from ..schematic import export
    try:
        return on_copy(p, p.schematic, export)
    except (AssertionError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None                            # no KiCad (ToolMissing), or a broken sheet


def _schematic_rows(p):
    """What the schematic says, wherever it is drawn: its parts with their fields, its nets,
    and the words of its notes, which give the results of S4.  None when that can't be read."""
    found = netlist(p) if os.path.isfile(p.schematic) else None
    if found is None:
        return None
    nets, parts = found
    rows = [json.dumps([sorted((n, sorted(map(list, pins))) for n, pins in nets.items()), parts],
                       sort_keys=True)]
    for f in files(p, 'schematic'):
        if f.endswith('.kicad_sch'):
            try:
                with open(f, encoding='utf-8') as sheet:
                    tree = parse(sheet.read())
            except (AssertionError, IndexError, OSError, ValueError):
                return None
            rows += [os.path.relpath(f, p.root)] + sorted(
                str(x[1]) for tag in ('text', 'text_box') for x in find_all(tree, tag))
    return rows


def _due(p, stage):
    intent = getattr(p, 'intent', None)
    return [r.model_dump() for r in intent.requirements if r.due == stage] if intent else []


def _intent_rows(p, stage):
    """The [intent] table's share of a stage, as text rows (comments left out)."""
    data = p.intent.model_dump() if p.intent else {}
    if data and not data['placement']['bottom']:
        del data['placement']['bottom']      # newer than some records: unused, it changes none
    rows = {k: data.get(k) for k in INTENT_KEYS[stage]}
    if due := _due(p, stage):  # preserve older hashes when unused
        rows['requirements'] = due
    if stage == 'routing' and data.get('corners'):
        rows['corners'] = data['corners']
    return [json.dumps(rows, sort_keys=True)]


def _pro_rows(path, stage):
    """Keep board constraints independent of the schematic's ERC settings."""
    try:
        data = json.load(open(path, encoding='utf-8'))
    except (OSError, ValueError):
        return [_file_hash(path)]
    if stage == 'routing':
        return [json.dumps([data.get('board', {}).get('design_settings', {}),
                            data.get('net_settings', {})], sort_keys=True)]
    return [json.dumps(data.get('erc', {}), sort_keys=True)]


def compute(p, stage):
    """The content hash of a stage (no cache)."""
    paths = files(p, stage)
    drawn = _schematic_rows(p) if stage == 'schematic' else None
    rows = drawn or []
    if stage == 'footprints' and (due := _due(p, stage)):
        rows += [json.dumps(due, sort_keys=True), compute(p, 'schematic')]
        if any(r['kind'] == 'rail_budget' for r in due):
            rows.append(json.dumps(p.intent.loads, sort_keys=True))
        if any(r['kind'] == 'microstrip' for r in due):
            rows += [p.config.fab.model_dump_json(), *_pro_rows(pro_file(p), 'routing')]
            if os.path.isfile(p.board):
                tree = _board_tree(p.board)
                rows.append(str(find(find(tree or [], 'setup') or [], 'stackup')))
    if drawn is not None:                      # it says what the sheets and symbols come to
        paths = [f for f in paths if f == pro_file(p)]
    for f in paths:
        rel = os.path.relpath(f, p.root)
        if stage in ('placement', 'routing') and f == p.board:
            rows += [rel] + _board_rows(f, stage)
            if stage == 'placement' and _due(p, stage):
                # L9 also depends on pad connectivity and inherited mask margins.
                tree = _board_tree(f) or []
                rows.append(str(find(find(tree, 'setup') or [], 'pad_to_mask_clearance')))
                for fp in find_all(tree, 'footprint'):
                    rows.append(str(find(fp, 'solder_mask_margin')))
                    rows.extend(str(find(pad, 'net')) for pad in find_all(fp, 'pad'))
        elif stage in INTENT_KEYS and f == settings_file(p):
            rows += [rel] + _intent_rows(p, stage)
        elif stage == 'process' and f == settings_file(p):
            # An edited requirement is placement's or routing's, not the parts' evidence.
            rows += [rel, p.config.model_dump_json()]
        elif stage == 'fab' and f == settings_file(p):
            # Only assembly/order settings affect acceptance of the upload package.
            fab = p.config.fab                # a setting newer than some records, likewise
            rows.append(fab.model_dump_json(exclude=None if fab.thermal_vias_filled else {
                'thermal_vias_filled'}))
            rows.append(p.config.bom.rating_field)
            if due := _due(p, 'fab'):
                rows.extend([json.dumps(due, sort_keys=True), compute(p, 'schematic')])
        elif f == pro_file(p):
            rows += [rel] + _pro_rows(f, stage)
        else:
            rows.append(f'{rel} {_file_hash(f)}')
    return _hash(rows)


def content(p, stage, cache=None):
    """The content hash of a stage, from the cache while its fingerprint is unchanged.
    `cache` is a dict to read and fill (saved by hashes())."""
    fp = fingerprint(p, stage)
    if cache is not None and cache.get(stage, {}).get('fingerprint') == fp:
        return cache[stage]['content']
    h = compute(p, stage)
    if cache is not None:
        cache[stage] = dict(fingerprint=fp, content=h)
    return h


def hashes(p, stages=STAGES):
    """{stage: content hash}, using and refreshing the project's cache."""
    path = S.cache_path(p, 'inputs.json')
    cache = S.read_json(path, {})
    before = json.dumps(cache, sort_keys=True)
    out = {st: content(p, st, cache) for st in stages}
    if json.dumps(cache, sort_keys=True) != before:
        S.write_cache(p, 'inputs.json', cache)
    return out


def no_files(p):
    """The fingerprints(own=True) of a project that has none of its files yet."""
    return {st: _fingerprint(p, []) for st in STAGES}


def fingerprints(p, stages=STAGES, own=False):
    """{stage: fingerprint}; own: of the files only that stage covers (own_files())."""
    if own:
        o = own_files(p)
        return {st: _fingerprint(p, o[st]) for st in stages}
    return {st: fingerprint(p, st) for st in stages}
