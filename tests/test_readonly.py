"""A check writes nothing in the project: KiCad reads a disposable copy (rules/readonly.py)."""
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kicad_harness import libraries, project, rules, schematic
from kicad_harness.harness import gates
from kicad_harness.rules import checks, readonly

PRL = '{\n  "board": {"opacity": {"tracks": 0.25}},\n  "mine": "as I left it"\n}\n'


def state(folder):
    """{path: (bytes, time of the last change)} of all below a folder, the folders too."""
    return {p.relative_to(folder).as_posix(): (p.read_bytes() if p.is_file() else None,
                                               p.stat().st_mtime_ns)
            for p in sorted(Path(folder).rglob('*'))}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def table(kind, *rows):
    return f'({kind}_lib_table (version 7) ' + ' '.join(
        f'(lib (name "{n}")(type "{t}")(uri "{uri}")(options "")(descr ""))'
        for n, t, uri in rows) + ')'


def sheet(uuid, *subs):
    return f'(kicad_sch (version 20250114) (uuid "{uuid}") (lib_symbols) ' + ' '.join(
        f'(sheet (uuid "{uuid}{i}") (property "Sheetname" "S{i}") (property "Sheetfile" "{f}"))'
        for i, f in enumerate(subs)) + ')'


@pytest.fixture
def home(tmp_path):
    """home/ws/amp, a project that also uses what lies beside it in home/ws."""
    ws = tmp_path / 'home' / 'ws'
    root = ws / 'amp'
    project.init(root, 'amp')
    write(root / 'amp.kicad_pro', json.dumps({
        'schematic': {'page_layout_descr_file': '${KIPRJMOD}/../frames/a4.kicad_wks'},
        'pcbnew': {'page_layout_descr_file': 'own.kicad_wks'}}))
    write(root / 'amp.kicad_prl', PRL)
    write(root / 'amp.kicad_pcb', '(kicad_pcb)')
    write(root / 'amp.kicad_dru', '(version 1)')
    write(root / 'own.kicad_wks', 'own frame')
    write(root / 'amp.kicad_sch', sheet('r', 'sub/ch.kicad_sch', '../common/io.kicad_sch',
                                        'gone.kicad_sch'))
    write(root / 'sub' / 'ch.kicad_sch', sheet('c', 'deep.kicad_sch'))
    write(root / 'sub' / 'deep.kicad_sch', sheet('d').replace(
        '(lib_symbols)', '(symbol (property "Sim.Library" "spice/npn.lib"))'))
    write(root / 'spice' / 'npn.lib', '.model')
    write(root / 'datasheets' / 'big.pdf', 'no business of KiCad')
    write(ws / 'common' / 'io.kicad_sch', sheet('i'))
    write(ws / 'frames' / 'a4.kicad_wks', 'shared frame')
    write(ws / 'shared' / 'chips.pretty' / 'SOT.kicad_mod', '(footprint "SOT")')
    write(ws / 'more' / 'far.pretty' / 'QFN.kicad_mod', '(footprint "QFN")')
    write(tmp_path / 'stock' / 'R.pretty' / 'R_0402.kicad_mod', '(footprint "R_0402")')
    write(ws / 'more' / 'fp-lib-table', table('fp', ('far', 'KiCad',
                                                     '${KIPRJMOD}/../more/far.pretty')))
    write(root / 'fp-lib-table', table(
        'fp', ('amp', 'KiCad', '${KIPRJMOD}/library/amp.pretty'),
        ('chips', 'KiCad', '${KIPRJMOD}/../shared/chips.pretty'),
        ('more', 'Table', '${KIPRJMOD}/../more/fp-lib-table'),
        ('stock', 'KiCad', f'{tmp_path}/stock/R.pretty')))
    return ws


@pytest.fixture
def kicad(monkeypatch):
    """A kicad-cli that replaces the .kicad_prl beside the file it opens, as KiCad 11 does.
    `runs`: what it opened, with the files it found there; `fail`: what it says instead."""
    class Fake:
        runs, fail = [], None

        def __call__(self, *args):
            path, out = Path(args[-1]), Path(args[-2])
            top = Path(str(path)[:-len(self.at)])
            self.runs.append((args[:3], path, {
                p.relative_to(top).as_posix(): p.read_text() for p in top.rglob('*')
                if p.is_file()}, [p for p in top.rglob('*') if p.is_symlink()]))
            path.with_suffix('.kicad_prl').write_text('{"kicad": "its own"}')
            path.with_suffix('.kicad_pro').write_text('{"kicad": "its own"}')
            if self.fail:
                raise RuntimeError(f'kicad-cli failed (3): {path}\n{self.fail}')
            found = [dict(type='lib', severity='error', description=f'{path.parent}/x is gone',
                          items=[])]
            out.write_text(
                f'(export (components (comp (ref "R1") (value "1k") (datasheet "{path.parent}'
                '/datasheets/big.pdf"))) (nets (net (name "A") (node (ref "R1") (pin "1")))))'
                if 'netlist' in args else json.dumps(
                    dict(sheets=[dict(path='/', violations=found)]) if 'erc' in args else
                    dict(violations=found, unconnected_items=[], schematic_parity=[])))
    fake = Fake()
    monkeypatch.setattr(checks, 'need', lambda name: '/opt/kicad-cli')
    for module in (checks, schematic):
        monkeypatch.setattr(module, 'kicad_cli', fake)
    return fake


READS = dict(netlist=lambda c: c.exported, erc=lambda c: c.erc, drc=lambda c: c.drc,
             refilled=lambda c: c.drc_filled)


@pytest.mark.parametrize('name', READS)
def test_kicad_reads_a_copy_that_is_gone_afterwards(home, kicad, name):
    root = home / 'amp'
    p, before = project.load(root), state(home)
    key = gates.cache_key(p)
    ctx = checks.Context(p, ['schematic'])
    kicad.at = p.board if name in ('drc', 'refilled') else p.schematic
    found = READS[name](ctx)
    assert state(home) == before
    [(_, path, files, links)] = kicad.runs
    at = lambda f: str(f).lstrip('/')
    assert str(path).endswith(kicad.at) and str(path) != kicad.at and not path.exists()
    assert files[at(root / 'amp.kicad_prl')] == PRL and not links       # as KiCad had it before
    assert {f for f in files if f.startswith(at(home))} == {at(home / f) for f in (
        'amp/amp.kicad_pro', 'amp/amp.kicad_prl', 'amp/amp.kicad_pcb', 'amp/amp.kicad_dru',
        'amp/amp.kicad_sch', 'amp/sub/ch.kicad_sch', 'amp/sub/deep.kicad_sch',
        'amp/own.kicad_wks', 'amp/spice/npn.lib', 'amp/fp-lib-table', 'amp/sym-lib-table',
        'amp/library/amp.kicad_sym', 'common/io.kicad_sch', 'frames/a4.kicad_wks',
        'shared/chips.pretty/SOT.kicad_mod', 'more/fp-lib-table',
        'more/far.pretty/QFN.kicad_mod')}
    assert not [f for f in files if 'stock' in f]                # found where it is, by its path
    # the project, its place and what the stage records know it by are the same
    assert ctx.p is p and ctx.stages == ['schematic'] and gates.cache_key(p) == key
    if name == 'netlist':
        assert found[0] == {'A': [('R1', '1', '')]}
        assert found[1]['R1']['datasheet'] == str(root / 'datasheets' / 'big.pdf')
    else:
        rows = found['sheets'][0]['violations'] if name == 'erc' else found['violations']
        assert rows[0]['description'] == f'{root}/x is gone'


def test_a_failure_leaves_the_project_alone_and_names_its_file(home, kicad):
    p, before = project.load(home / 'amp'), state(home)
    kicad.fail = 'no'
    for at, name in ((p.schematic, 'erc'), (p.board, 'drc')):
        kicad.at = at
        with pytest.raises(checks.Missing, match='failed') as e:
            READS[name](checks.Context(p))
        assert f': {at}\n' in str(e.value)
    kicad.at = p.schematic
    with pytest.raises(RuntimeError) as e:
        checks.Context(p).exported
    assert f': {p.schematic}\n' in str(e.value)
    assert state(home) == before and not any(run[1].exists() for run in kicad.runs)


def test_no_preferences_are_made_where_there_were_none(home, kicad):
    p = project.load(home / 'amp')
    os.unlink(home / 'amp' / 'amp.kicad_prl')
    before, kicad.at = state(home), p.board
    checks.Context(p).drc
    assert state(home) == before
    assert not [f for f in kicad.runs[0][2] if f.endswith('.kicad_prl')]


def test_a_sheet_added_since_and_a_damaged_one_are_copied(home, tmp_path):
    root = home / 'amp'
    p = project.load(root)
    assert len(p.sheets) == 4                                     # read, and kept, before the edit
    write(root / 'gone.kicad_sch', sheet('g'))
    assert str(root / 'gone.kicad_sch') in readonly.sources(p)
    write(root / 'sub' / 'ch.kicad_sch', '(kicad_sch (uuid "c"')  # KiCad is to say so
    write(root / 'fp-lib-table', '(fp_lib_table (lib')
    readonly.copy(p, str(tmp_path / 'top'))
    copied = tmp_path / 'top' / str(root).lstrip('/')
    for f in ('sub/ch.kicad_sch', 'sub/deep.kicad_sch', 'gone.kicad_sch', 'fp-lib-table'):
        assert (copied / f).read_bytes() == (root / f).read_bytes()


def test_links_are_followed_and_an_empty_library_stays_one(home, tmp_path):
    root = home / 'amp'
    os.rename(root / 'amp.kicad_prl', home / 'kept.kicad_prl')
    os.symlink(home / 'kept.kicad_prl', root / 'amp.kicad_prl')
    top = tmp_path / 'top'
    readonly.copy(project.load(root), str(top))
    copied = top / str(root).lstrip('/')
    assert not (copied / 'amp.kicad_prl').is_symlink()
    (copied / 'amp.kicad_prl').write_text('KiCad')
    assert (home / 'kept.kicad_prl').read_text() == PRL
    assert (copied / 'library' / 'amp.pretty').is_dir()


@pytest.mark.parametrize('uri, path', [
    ('${KIPRJMOD}/lib/a.pretty', '/w/p/lib/a.pretty'), ('$(KIPRJMOD)/a', '/w/p/a'),
    ('${KIPRJMOD}/../a.pretty', '/w/a.pretty'), ('lib/a.pretty', '/w/p/lib/a.pretty'),
    ('../${KH_TEST_PART}/a', '/w/part/a'), ('/opt/a.pretty', None), ('', None),
    ('${KH_TEST_DIR}/a.pretty', None), ('${KH_TEST_UNSET}/a.pretty', None),
    ('https://example.com/a', None), ('kicad-embed://a.kicad_wks', None)])
def test_what_is_found_from_the_project_folder(monkeypatch, uri, path):
    monkeypatch.setenv('KH_TEST_DIR', '/opt/parts')
    monkeypatch.setenv('KH_TEST_PART', 'part')
    monkeypatch.delenv('KH_TEST_UNSET', raising=False)
    assert readonly.project_path(uri, '/w/p') == path


# ------------------------------------------------------------------ KiCad itself
def kh(*args):
    """What a kh command prints as JSON, run in a process of its own."""
    r = subprocess.run([sys.executable, '-c', 'import sys; from kicad_harness.cli import main; '
                        'sys.exit(main(sys.argv[1:]))', *map(str, args), '--json'],
                       capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr
    return json.loads(r.stdout)


@pytest.mark.kicad
def test_check_and_review_leave_the_project_as_it_is(tmp_path, kit, monkeypatch):
    """On the demo with its board, a footprint library beside the project, and on a hierarchy
    with a sheet used twice: `kh check` and `kh review` change no file, also at the same time,
    and a check finds what it finds when KiCad reads the project itself, which replaces the
    .kicad_prl.  Two KiCads at a time, as `kh edit` runs them."""
    import defects
    ws = tmp_path / 'ws'
    ws.mkdir()
    demo = Path(defects.build_placed(str(ws / 'demo')))
    stock = Path(libraries.stock_dir('footprints')) / 'Resistor_SMD.pretty'
    shutil.copytree(stock, ws / 'shared' / 'Resistor_SMD.pretty')
    names = demo / 'fp-lib-table'
    text = names.read_text().replace('${KICAD10_FOOTPRINT_DIR}/Resistor_SMD.pretty',
                                     '${KIPRJMOD}/../shared/Resistor_SMD.pretty')
    assert '../shared' in text
    names.write_text(text)
    roots = (demo, kit)
    for root in roots:
        (root / 'demo.kicad_prl').write_text(PRL)
    before = [state(root.parent) for root in roots]
    with ThreadPoolExecutor(2) as pool:
        review = pool.submit(kh, 'review', demo, '--through', 'fab')
        checked = list(pool.map(lambda root: kh('check', root), roots))
        assert review.result()['stage'] == 'fab'
        assert [state(root.parent) for root in roots] == before
        for report, checker in zip(checked, ('drc_final', 'erc_bom')):      # KiCad did run
            assert checker in {c['checker'] for c in report['coverage'] if c['status'] == 'ran'}
        monkeypatch.setattr(checks, 'on_copy', lambda p, path, read: read(path))
        direct = list(pool.map(lambda root: rules.check(str(root)).as_dict(), roots))
    assert json.loads(json.dumps(direct)) == checked
    for root in roots:
        assert (root / 'demo.kicad_prl').read_text() != PRL, \
            'KiCad no longer writes it: this test shows nothing'
