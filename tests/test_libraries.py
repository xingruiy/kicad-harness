import os

import pytest
from conftest import R_SYM, context, files, pad_file, sym, sym_file, two_pins

from kicad_harness import changes as C, libraries
from kicad_harness.footprint import missing_models, read_footprint
from kicad_harness.sexpr import find, find_all, parse
from kicad_harness.symbol import save


@pytest.fixture
def clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith('KICAD'):
            monkeypatch.delenv(k)
    monkeypatch.setattr(libraries, 'which', lambda name: None)
    monkeypatch.setattr(libraries, 'DEFAULT_ROOTS', ('/nonexistent/kicad',))


def test_locate_order(tmp_path, monkeypatch, clean_env):
    monkeypatch.setenv('HOME', str(tmp_path))       # not this machine's extracted AppImages
    for root in ('appimage/share/kicad', 'extracted/share/kicad', 'own'):
        for kind in libraries.KINDS:
            (tmp_path / root / kind).mkdir(parents=True)
    (tmp_path / 'extracted' / 'bin').mkdir()
    (tmp_path / 'extracted' / 'bin' / 'kicad-cli').write_text('')
    assert libraries.locate('symbols')[1] == 'not found'
    monkeypatch.setattr(libraries, 'which', lambda name: str(tmp_path / 'extracted' / 'bin' /
                                                             'kicad-cli'))
    assert libraries.locate('footprints') == (
        str(tmp_path / 'extracted' / 'share' / 'kicad' / 'footprints'), 'next to kicad-cli')
    monkeypatch.setenv('KICAD_STOCK_DATA_HOME', str(tmp_path / 'appimage/share/kicad'))
    assert libraries.stock_dir('3dmodels') == str(tmp_path / 'appimage/share/kicad/3dmodels')
    monkeypatch.setenv('KICAD9_SYMBOL_DIR', str(tmp_path / 'own' / 'symbols'))
    assert libraries.locate('symbols') == (str(tmp_path / 'own' / 'symbols'),
                                           'env KICAD9_SYMBOL_DIR')


def test_symbol_libs_both_layouts(tmp_path, stock):
    (stock / 'Legacy.kicad_sym').write_text(sym_file(R_SYM, sym('C')))
    libs = libraries.symbol_libs()
    assert set(libs) == {'Device', 'Connector_Generic', 'Regulator_Linear', 'power',
                         'Legacy'}
    assert libraries.symbol_names(libs['Regulator_Linear']) == ['REG', 'REG-33']
    assert libraries.symbol_names(libs['Legacy']) == ['R', 'C']


def test_load_symbol_extends(stock):
    s = libraries.load_symbol('Regulator_Linear:REG-33')
    assert s[1] == 'Regulator_Linear:REG-33' and not find(s, 'extends')
    props = {p[1]: p[2] for p in find_all(s, 'property')}
    assert props['Value'] == 'REG-33' and props['ki_fp_filters'] == 'SOT?223*'
    assert find(s, 'pin_names')
    assert [u[1] for u in find_all(s, 'symbol')] == ['REG-33_0_1', 'REG-33_1_1']
    with pytest.raises(KeyError):
        libraries.load_symbol('Device:Nope')


def test_load_symbol_project_table(tmp_path, stock):
    kd = tmp_path / 'proj'
    (kd / 'library').mkdir(parents=True)
    (kd / 'library' / 'mine.kicad_sym').write_text(sym_file(sym('Part', '(property '
                                                                '"Reference" "U" (at 0 0 0))')))
    (kd / 'sym-lib-table').write_text('(sym_lib_table (version 7) (lib (name "mine")'
                                      '(type "KiCad")(uri "${KIPRJMOD}/library/mine.kicad_sym")'
                                      '(options "")(descr "")))')
    assert libraries.load_symbol('mine:Part', str(kd))[1] == 'mine:Part'
    assert libraries.lib_table(str(kd), 'sym') == {'mine': str(kd / 'library' /
                                                            'mine.kicad_sym')}


def test_project_libraries_are_named_by_paths_that_move(tmp_path, stock):
    kd = tmp_path / 'proj'
    deep = kd / 'library' / 'power' / 'mine.kicad_sym'
    deep.parent.mkdir(parents=True)
    deep.write_text(sym_file(sym('Part', '(property "Reference" "U" (at 0 0 0))')))
    assert libraries.add_library(str(kd), 'sym', 'mine', str(deep), 'my "parts"') == \
        '${KIPRJMOD}/library/power/mine.kicad_sym'
    libraries.add_library(str(kd), 'sym', 'other', 'library/other.kicad_sym')
    libraries.add_library(str(kd), 'sym', 'mine', str(deep))              # replaced, not added
    libraries.add_library(str(kd), 'sym', 'kicad', '${KICAD11_SYMBOL_DIR}/Device.kicad_symdir')
    moved = tmp_path / 'moved'
    kd.rename(moved)
    table = libraries.lib_table(str(moved), 'sym')
    assert table == {'mine': str(moved / 'library' / 'power' / 'mine.kicad_sym'),
                     'other': str(moved / 'library' / 'other.kicad_sym'),
                     'kicad': str(stock / 'Device.kicad_symdir')}
    assert libraries.load_symbol('mine:Part', str(moved))[1] == 'mine:Part'
    for outside in (str(tmp_path / 'x.pretty'), '../x.pretty', '/opt/x.pretty'):
        with pytest.raises(ValueError, match='outside the project'):
            libraries.add_library(str(moved), 'fp', 'x', outside)
    assert not (moved / 'fp-lib-table').exists()


def test_doctor_rows(stock, monkeypatch):
    from kicad_harness import tools
    monkeypatch.setenv('KICAD_CLI', '/opt/KiCad-11.0.1-x86_64.AppImage')
    monkeypatch.setattr(tools, 'kicad_version', lambda: (11, 0, 1))
    d = tools.doctor()
    assert d['symbols'] == dict(found=True, path=str(stock), version='kicad_symdir, 4 libs',
                                ok=True, needed_for=d['symbols']['needed_for'],
                                source='env KICAD11_SYMBOL_DIR')
    assert d['kicad-cli']['ok'] and d['kicad-cli']['version'] == '11.0.1'
    assert d['kicad-python']['ok'] and d['kicad-python']['version']
    assert 'pcbnew' not in d
    assert {'footprints', '3dmodels'} <= set(d)
    assert d['kicad-harness']['source'] == 'git checkout'          # this repository
    assert os.path.exists(os.path.join(d['kicad-harness']['path'], 'AGENTS.md'))


@pytest.mark.parametrize('version, hint', [((10, 0, 5), 'needs KiCad 11: install KiCad 11'),
                                           (None, 'install KiCad 11')])
def test_doctor_without_kicad_11(version, hint, stock, monkeypatch, capsys):
    from kicad_harness import tools
    from kicad_harness.cli import main
    monkeypatch.setattr(tools, 'kicad_version', lambda: version)
    assert main(['doctor']) == 2
    assert hint in capsys.readouterr().out
    assert not tools.doctor()['kicad-cli']['ok']


def test_locate_extracted_appimage(tmp_path, monkeypatch, clean_env):
    monkeypatch.setenv('HOME', str(tmp_path))
    for v in ('9.0.4', '10.0.1'):
        (tmp_path / f'.local/share/kicad-{v}-appimage/AppDir/share/kicad/symbols').mkdir(
            parents=True)
    assert libraries.locate('symbols') == (
        str(tmp_path / '.local/share/kicad-10.0.1-appimage/AppDir/share/kicad/symbols'),
        'extracted AppImage')


def test_locate_in_the_app_bundle_of_the_kicad_cli_in_use(tmp_path, monkeypatch, clean_env):
    """macOS: KiCad 11 beside an older KiCad.app brings its own libraries."""
    monkeypatch.setenv('HOME', str(tmp_path))
    for folder in ('KiCad', 'KiCad 11'):
        (tmp_path / folder / 'KiCad.app/Contents/SharedSupport/footprints').mkdir(parents=True)
    app = (tmp_path / 'KiCad 11/KiCad.app/Contents').resolve()
    monkeypatch.setattr(libraries, 'which', lambda name: str(app / 'MacOS/kicad-cli'))
    assert libraries.locate('footprints') == (str(app / 'SharedSupport/footprints'),
                                              'next to kicad-cli')


# ------------------------------------------------------------------ what an edit may write
def test_a_copy_for_a_sheet_says_nothing_as_an_empty_text(tmp_path):
    """A library from before 2025-03-18 has '~' for it; in a later file that is a '~'."""
    for version, value in ((20250317, ''), (20250318, '~'), (20261130, '~')):
        lib = tmp_path / f'{version}.kicad_sym'
        lib.write_text(sym_file(two_pins('X', 'R')).replace('20251024', str(version)))
        old = libraries.all_symbols(str(lib))['X']
        new = libraries.sheet_copy(old, str(lib))
        fields = {p[1]: p[2] for p in find_all(new, 'property')}
        pin = find(find_all(new, 'symbol')[1], 'pin')
        assert (fields['Datasheet'], find(pin, 'name')[1], fields['Value']) == (value, value, 'X')
        assert find(find(find_all(old, 'symbol')[1], 'pin'), 'name')[1] == '~'      # its own


def test_only_the_projects_own_libraries_are_written(kit, tmp_path):
    outside = tmp_path / 'shared.kicad_sym'
    outside.write_text(sym_file(two_pins('X', 'R')))
    table = kit / 'sym-lib-table'
    table.write_text(table.read_text().rstrip()[:-1]
                     + f'(lib (name "shared") (type "KiCad") (uri "{outside}")))\n')
    ctx = context(kit)
    before = files(tmp_path)
    for lib_id, new, message in [
            ('Device:R', two_pins('R', 'R'), 'names no library Device'),
            ('shared:X', two_pins('X', 'R'), 'outside the project'),
            ('parts:NEW', pad_file('NEW', '12'), 'there is no library/parts.pretty/NEW.kicad_mod'),
            ('nobody:C_A', pad_file('C_A', '12'), 'fp-lib-table names no library nobody')]:
        with pytest.raises(C.Unsupported, match=message):
            ctx.library.update(lib_id, new, scope='all')
    for bad in (two_pins('OTHER', 'R'), '(wire (pts))'):
        with pytest.raises(ValueError, match='not a symbol or a footprint named RES'):
            ctx.library.update('parts:RES', bad)
    assert ctx.changes() == [] and files(tmp_path) == before


def test_a_footprint_that_fits_and_one_that_does_not(kit, ctx):
    """For a part (the field) and for all that use the entry (the library)."""
    done = ctx.sch.replace_footprint('R1', 'parts:C_B')
    assert len(done.changed) == 1 and ctx.symbols('R1')[0].field('Footprint') == 'parts:C_B'
    for call in (lambda: ctx.sch.replace_footprint('R1', 'parts:C_X'),
                 lambda: ctx.set('R1', 'Footprint', 'parts:C_X'),
                 lambda: ctx.sch.set_fields('R1', {'Footprint': 'parts:C_X'}),
                 lambda: ctx.sch.add_symbol('parts:RES', beside='R1', footprint='parts:C_X')):
        with pytest.raises(C.Unsupported, match='R[12]: parts:C_X has no pad 2 for the pins of'):
            call()
    with pytest.raises(C.Unsupported, match='footprint parts:NONE is not found'):
        ctx.sch.replace_footprint('R1', 'parts:NONE')
    assert [c.name for c in ctx.changes()] == ['R1']
    own = parse('(pin_map_override (mode custom))')        # KiCad 11: this one's pads differ
    ctx.symbols('R9')[0].node.append(own)
    with pytest.raises(C.Unsupported, match='R9: .* has a pin map'):
        ctx.sch.replace_footprint('R9', 'parts:C_B')
    ctx.symbols('R9')[0].node.remove(own)

    assert [str(i) for i in ctx.library.impact('parts:C_A', 'footprint')] == [
        'R101 /Ch1/', 'R201 /Ch2/', 'R9 /Hand/']
    wider = pad_file('C_A', '12').replace('(size 1 1)', '(size 1.2 1)')
    with pytest.raises(C.Shared, match='3 places'):
        ctx.library.update('parts:C_A', wider)
    with pytest.raises(C.Unsupported, match='R101: parts:C_A has no pad 2.*R9: '):
        ctx.library.update('parts:C_A', pad_file('C_A', '13'), scope='all')
    done = ctx.library.update('parts:C_A', wider, scope='all')
    assert done.changed == [('library/parts.pretty/C_A.kicad_mod', 'definition:C_A')]
    entry = ctx.changes()[-1]
    assert (entry.op, entry.type, len(entry.edits)) == ('update', 'library_footprint', 2)
    ctx.library.update('parts:C_B', wider.replace('C_A', 'C_B'))            # R1's alone


def test_a_model_that_is_not_there(ctx):
    gone = '${KIPRJMOD}/library/parts.3dshapes/gone.step'
    for new, message in ((pad_file('SOT', '123', gone), 'gone.step is not there'),
                         (pad_file('SOT', '123', ''), 'it has no 3D model, and had')):
        with pytest.raises(C.Unsupported, match=message):
            ctx.library.update('parts:SOT', new)
        assert ctx.library.update('parts:SOT', new, allow_missing_model=True).changed
        ctx.library.update('parts:SOT', pad_file('SOT', '123'))
    node = parse(pad_file('X', '12', 'kicad-embed://a.step'))
    assert missing_models(node, '/') == ['kicad-embed://a.step']
    node.append(parse('(embedded_files (file (name "a.step") (type model)))'))
    assert missing_models(node, '/') == []


def test_a_footprint_as_kicad_11_saves_it(kit):
    """In a frame of its own, which stays as it is."""
    path = kit / 'library' / 'parts.pretty' / 'SOT.kicad_mod'
    body = path.read_text().replace('\t(version 20241229) (generator "t")\n', '')
    text = f'(kicad_footprint_lib\n\t(version 20261031)\n\t(generator "k")\n\t{body})\n'
    path.write_text(text)
    assert [p.num for p in read_footprint(str(path)).pads] == ['1', '2', '3']
    ctx = context(kit)
    ctx.library.update('parts:SOT', pad_file('SOT', '123').replace('(at 4 0)', '(at 5 0)'))
    change, = ctx.changes()
    assert C.apply(text, [change]) == text.replace('(at 4 0)', '(at 5 0)')


def test_a_library_changed_behind_the_edits_back(kit, ctx):
    ctx.library.update('parts:LED', two_pins('LED', 'D'))
    save(str(kit / 'library' / 'parts.kicad_sym'), parse(two_pins('LED2', 'D')))
    with pytest.raises(C.Unsupported, match='do one'):
        ctx.changes()


FOOTPRINTS = f'''
def edit(ctx):
    ctx.sch.replace_footprint('R1', 'parts:C_B')
    ctx.library.update('parts:C_A', {pad_file('C_A', '12').replace('(size 1 1)', '(size 1.2 1)')!r},
                       scope='all')
'''


@pytest.mark.kicad
def test_replaced_footprints_in_kicad(kit, capsys, monkeypatch):
    from test_edit_kicad import kh_edit

    from kicad_harness import schematic
    sch = str(kit / 'demo.kicad_sch')
    nets = schematic.export(sch)[0]
    before = files(kit)
    done = kh_edit(capsys, monkeypatch, kit, FOOTPRINTS)
    assert done['status'] == 'applied', done['blockers']
    after = files(kit)
    assert {f for f in after if after[f] != before[f]} == {
        'demo.kicad_sch', 'library/parts.pretty/C_A.kicad_mod'}
    assert after['library/parts.pretty/C_A.kicad_mod'] == before[
        'library/parts.pretty/C_A.kicad_mod'].replace(b'(size 1 1)', b'(size 1.2 1)')
    now, parts = schematic.export(sch)
    assert now == nets and {r: c['footprint'] for r, c in parts.items() if r[0] == 'R'} == {
        'R1': 'parts:C_B', 'R9': 'parts:C_A', 'R101': 'parts:C_A', 'R201': 'parts:C_A'}


@pytest.mark.kicad
def test_a_pin_map_that_does_not_fit_in_kicad(kit, capsys, monkeypatch):
    """Refused where it is asked for; and by the checks when a program goes round that."""
    from test_edit_kicad import kh_edit
    before = files(kit)
    asked = "def edit(ctx):\n    ctx.sch.replace_footprint('R1', 'parts:C_X')\n"
    forced = "def edit(ctx):\n    ctx.symbols('R1')[0].set('Footprint', 'parts:C_X')\n"
    r = kh_edit(capsys, monkeypatch, kit, asked)
    assert r['status'] == 'rejected' and 'has no pad 2' in r['blockers'][0]['message']
    r = kh_edit(capsys, monkeypatch, kit, forced)
    assert r['status'] == 'validation_failed' and any(
        b['kind'] == 'rule' and 'C_X' in b['message'] for b in r['blockers']), r['blockers']
    shared = kh_edit(capsys, monkeypatch, kit,
                     "def edit(ctx):\n    ctx.sch.set_fields('R101', {'Value': '2k'})\n")
    assert (shared['status'], shared['blockers'][0]['kind']) == ('rejected', 'shared')
    assert [i['ref'] for i in shared['blockers'][0]['impact']] == ['R101', 'R201']
    assert files(kit) == before
