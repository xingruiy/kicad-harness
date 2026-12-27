import json
import os
import shutil

import pytest
from conftest import write

from kicad_harness import agent, project, rules, schematic
from kicad_harness.harness import inputs


def _sheet(uuid, name, file):
    return (f'(sheet (uuid "{uuid}") (property "Sheetname" "{name}")'
            f' (property "Sheetfile" "{file}"))')


def test_init_layout(tmp_path):
    """The KiCad files, in the root, and one TOML: no agent files, folders for scripts or
    exports, or records."""
    written = project.init(tmp_path, 'board')
    there = {str(p) for p in tmp_path.rglob('*') if p.is_file()}
    assert set(written) == there == {str(tmp_path / rel) for rel in (
        'kicad-harness.toml', 'board.kicad_pro', 'board.kicad_sch', 'fp-lib-table',
        'sym-lib-table', 'library/board.kicad_sym')}
    assert [p.name for p in tmp_path.rglob('*') if p.is_dir()] == ['library', 'board.pretty']
    assert project.init(tmp_path, 'board') == []          # never overwrites


def test_load(tmp_path):
    project.init(tmp_path, 'board')
    p = project.load(tmp_path)
    assert p.config.name == 'board' and p.config.fab.thermal_via_drill == 0.3
    assert p.schematic == str(tmp_path / 'board.kicad_sch')
    assert project.load(p.schematic).root == p.root


def test_load_without_config(tmp_path):
    write(tmp_path, {'x/y/z.kicad_pro': '{}'})
    p = project.load(tmp_path)
    assert p.config.name == 'z' and p.kicad_dir == str(tmp_path / 'x' / 'y')


def test_skill_files():
    files = agent.skill_files()
    assert files['SKILL.md'].startswith('---\nname: kicad-harness\n')
    assert '### F3.' in files['rules.md']
    skill = files['SKILL.md']
    assert agent.GATES not in skill and '| fab | M1 M3 | M2 |  |' in skill
    table = skill[skill.index('|---|---|---|---|'):].split('\n\n')[0].replace('|', ' ')
    for r in rules.catalogue():                 # the table names every rule
        assert f' {r.id} ' in table, r.id
    assert 'examples/build.py' in files
    assert '(placement.md)' in skill and '## 4. Critical ICs' in files['placement.md']
    assert 'schema_version = 1' in files['examples/intent.toml']


def test_agents_are_told_how_to_contribute():
    """Generic, nothing private, and nothing published without the user's yes."""
    for text in (agent.skill_files()['SKILL.md'], agent.AGENTS_BLOCK):
        for words in ('https://github.com/xingruiy/kicad-harness', 'CONTRIBUTING.md', 'generic',
                      'private', 'separate clone', 'yes'):
            assert words in ' '.join(text.split()), words


def test_a_new_project_names_its_top_level_sheet(tmp_path):
    """Else KiCad 11 adds the sheet on opening the project, with a UUID of zeros (S3)."""
    from kicad_harness import schematic
    project.init(tmp_path, 'amp')
    pro = json.loads((tmp_path / 'amp.kicad_pro').read_text())
    top, = pro['schematic']['top_level_sheets']
    assert (top['filename'], top['name']) == ('amp.kicad_sch', 'amp')
    assert top['uuid'] == pro['sheets'][0][0]
    assert schematic.root_uuid_problem(str(tmp_path / 'amp.kicad_sch')) is None
    assert f'(uuid "{top["uuid"]}")' in (tmp_path / 'amp.kicad_sch').read_text()


def test_agent_refuses_foreign_folder(tmp_path):
    (tmp_path / 'notes.txt').write_text('mine')
    with pytest.raises(FileExistsError):
        agent.install('claude', dest=str(tmp_path))
    assert os.path.exists(tmp_path / 'notes.txt')


def test_init_adopts_root_project(tmp_path):
    """An existing project gets kicad-harness.toml and nothing else: no folders, library
    tables, state or agent files, and its own files stay as they are."""
    files = {'amp.kicad_pro': '{}', 'amp.kicad_sch': '(kicad_sch)',
             'sym-lib-table': '(sym_lib_table (version 7))'}
    write(tmp_path, files)
    assert project.existing(tmp_path) == ('amp', '.')
    written = project.init(tmp_path, 'amp', kicad_dir='.')
    assert written == [str(tmp_path / 'kicad-harness.toml')]
    assert sorted(p.name for p in tmp_path.rglob('*')) == sorted([*files, 'kicad-harness.toml'])
    assert {n: (tmp_path / n).read_text() for n in files} == files
    p = project.load(tmp_path)
    assert p.schematic == str(tmp_path / 'amp.kicad_sch')
    assert p.config.schema_version == 1
    assert p.intent.groups is None and p.intent.thermal.hot is None     # nothing declared yet


def test_init_adopt_keeps_its_settings_file(tmp_path):
    (tmp_path / 'amp.kicad_pro').write_text('{}')
    toml = tmp_path / 'kicad-harness.toml'
    project.init(tmp_path, 'amp', kicad_dir='.')
    template = toml.read_text()
    toml.write_text(template + '[intent.thermal]\nhot = ["Q1"]\n')
    assert project.init(tmp_path, 'amp', kicad_dir='.') == []
    assert project.load(tmp_path).intent.thermal.hot == ['Q1']
    assert project.init(tmp_path, 'amp', kicad_dir='.', force=True) == [str(toml)]
    assert toml.read_text() == template


def test_init_adopts_a_name_toml_must_quote(tmp_path):
    d = write(tmp_path / 'hw "rev 2"', {'Netzgerät.kicad_pro': '{}'})
    name, kicad_dir = project.existing(tmp_path)
    project.init(tmp_path, name, kicad_dir=kicad_dir)
    p = project.load(tmp_path)
    assert p.config.name == 'Netzgerät' and p.kicad_dir == str(d)


def test_ambiguous_roots_are_refused(tmp_path):
    """Which project is meant is never guessed."""
    write(tmp_path, {'main.kicad_pro': '{}', 'panel.kicad_pro': '{}'})
    with pytest.raises(project.AmbiguousProject, match='main.kicad_pro, panel.kicad_pro'):
        project.load_project(tmp_path)
    assert project.load_project(tmp_path / 'panel.kicad_pro').config.name == 'panel'
    toml = tmp_path / 'kicad-harness.toml'
    toml.write_text('[project]\nname = "main"\nschema_version = 1\n')
    assert project.load_project(tmp_path).config.name == 'main'
    assert project.load_project(tmp_path / 'main.kicad_pro').root == str(tmp_path)
    with pytest.raises(project.AmbiguousProject, match='there is for main'):
        project.load_project(tmp_path / 'panel.kicad_pro')      # the settings are main's
    toml.write_text('[project]\nname = "mian"\nschema_version = 1\n')
    with pytest.raises(project.AmbiguousProject, match='no mian.kicad_pro'):
        project.load_project(tmp_path)


def test_project_reads_its_hierarchy_and_library_tables(tmp_path):
    sheets = [_sheet('s1', 'Ch1', 'ch.kicad_sch'), _sheet('s2', 'Ch2', 'ch.kicad_sch'),
              _sheet('s3', 'IO', 'io.kicad_sch')]
    write(tmp_path, {
        'a.kicad_pro': '{}', 'a.kicad_sch': f'(kicad_sch (uuid "r") {" ".join(sheets)})',
        'ch.kicad_sch': '(kicad_sch (uuid "c"))',
        'fp-lib-table': '(fp_lib_table (lib (name "own")(type "KiCad")'
                        '(uri "${KIPRJMOD}/own.pretty")(options "")(descr "")))'})
    p = project.load_project(tmp_path)
    assert p.pro == str(tmp_path / 'a.kicad_pro')
    assert p.sheets == [('/', '/r', 'a.kicad_sch'), ('/Ch1/', '/r/s1', 'ch.kicad_sch'),
                        ('/Ch2/', '/r/s2', 'ch.kicad_sch')]
    assert p.missing_sheets == ['io.kicad_sch']
    assert {n: os.path.normpath(f) for n, f in p.fp_libs.items()} == {
        'own': str(tmp_path / 'own.pretty')}
    assert p.sym_libs == {}


def test_a_project_without_settings_has_nothing_declared(tmp_path):
    (tmp_path / 'a.kicad_pro').write_text('{}')
    p = project.load_project(tmp_path)
    assert p.config.schema_version == 1 and p.intent is None
    assert sorted(x.name for x in tmp_path.iterdir()) == ['a.kicad_pro']      # only read


def test_existing_needs_one_project(tmp_path):
    write(tmp_path, {'a/a.kicad_pro': '{}', 'b/b.kicad_pro': '{}'})
    with pytest.raises(ValueError, match='2 KiCad projects'):
        project.existing(tmp_path)
    assert project.existing(tmp_path, 'b') == ('b', 'b')
    with pytest.raises(ValueError):
        project.existing(tmp_path, '.')


def test_fab_wire_settings():
    from pydantic import ValidationError
    assert project.Fab().wire_mount == 'hole'
    with pytest.raises(ValidationError, match='known gauges'):
        project.Fab(wire_awg=17)
    assert project.Fab().wire_smd.model_dump() == dict(margin=0.3, lap=3, end=1.0, min_len=2.0)
    assert project.Fab(wire_smd={'margin': 0.15}).wire_smd.lap == 3
    for bad in (dict(wire_mount='glue'), dict(wire_smd={'lap': 0}), dict(wire_smd={'width': 1})):
        with pytest.raises(ValidationError):
            project.Fab(**bad)


def test_install_replaces_its_agents_block(tmp_path):
    (tmp_path / 'AGENTS.md').write_text(f'# repo\n\n{agent.BEGIN}\nold\n{agent.END}\n\ntail\n')
    text = open(agent.agents_md(tmp_path)).read()
    assert '\nold\n' not in text and text.count(agent.BEGIN) == text.count(agent.END) == 1
    assert text.startswith('# repo') and text.rstrip().endswith('tail')


def test_upgrade_preserves_notes_even_if_destination_is_invalid(tmp_path):
    notes = tmp_path / 'notes.md'
    notes.write_text('local work')
    dest = write(tmp_path / 'kicad-harness', {
        'SKILL.md': '---\nname: kicad-harness\n---\n',
        'examples/mine.yaml': 'my own'})
    link = dest / 'api.md'
    link.symlink_to(notes)
    with pytest.raises(FileExistsError):
        agent.install('codex', dest=dest)
    assert notes.read_text() == 'local work'
    link.unlink()
    agent.install('codex', dest=dest)
    assert (dest / 'examples' / 'mine.yaml').read_text() == 'my own'
    assert agent.leftovers(dest) == ['examples/mine.yaml']


@pytest.mark.parametrize('stored', ['unknown', 'ipc1:prior-edit'])
def test_route_refuses_to_replace_modified_copper(stored, monkeypatch):
    """A stamp that doesn't fit the copper stops the run, also when all tracks were deleted by
    hand."""
    from types import SimpleNamespace

    from kicad_harness.pcb._ipc import routing
    from kicad_harness.sexpr import parse
    board = SimpleNamespace(tree=parse(f'(kicad_pcb (property "kicad_harness_route" "{stored}"))'),
                            tracks=[], zones=[])
    monkeypatch.setattr(routing, 'apply', lambda *a, **kw: None)
    monkeypatch.setattr(routing, 'onto_outline', lambda _: (None, (0, 0)))
    monkeypatch.setattr(routing, 'Drawer', lambda *_: pytest.fail('unexpected redraw'))
    spec = SimpleNamespace(onto='board.kicad_pcb', path=str, route='route.py:main')
    with pytest.raises(RuntimeError, match='force=True'):
        routing.route(SimpleNamespace(LoadBoard=lambda _: board), spec, None, False, True, None)


@pytest.mark.parametrize('suffix', ['.kicad_pro', '.kicad_pcb', '.kicad_sch'])
def test_explicit_file_never_redirects_to_a_sibling(tmp_path, suffix):
    write(tmp_path, {'main.kicad_pro': '{}', 'main.kicad_sch': '(kicad_sch (uuid "root"))',
                     'main.kicad_pcb': '(kicad_pcb)'})
    project.init(tmp_path, 'main', kicad_dir='.')
    other = tmp_path / ('other' + suffix)
    with pytest.raises(FileNotFoundError):
        project.load_project(other)
    other.write_text('{}')
    with pytest.raises(project.AmbiguousProject):
        project.load_project(other)
    assert project.load_project(tmp_path / ('main' + suffix)).config.name == 'main'


def test_explicit_child_sheet_resolves_to_its_parent(tmp_path):
    write(tmp_path, {
        'main.kicad_pro': '{}', 'sub/io.kicad_sch': '(kicad_sch (uuid "io"))',
        'main.kicad_sch': f'(kicad_sch (uuid "root") {_sheet("s1", "io", "sub/io.kicad_sch")})'})
    project.init(tmp_path, 'main', kicad_dir='.')
    assert project.load_project(tmp_path / 'sub' / 'io.kicad_sch').config.name == 'main'


def test_folder_inside_a_configured_project_keeps_its_settings(tmp_path):
    """`kh check .` in the KiCad folder must not drop the intent declared at the root."""
    hw = write(tmp_path / 'hw' / 'main', {'main.kicad_pro': '{}'})
    project.init(tmp_path, 'main', kicad_dir='hw/main')
    toml = tmp_path / project.CONFIG
    toml.write_text(toml.read_text() + '[intent.thermal]\nhot = ["Q1"]\n')
    for path in (hw, hw.parent, hw / 'main.kicad_pro'):
        p = project.load_project(path)
        assert p.root == str(tmp_path) and p.intent.thermal.hot == ['Q1']
    (hw / 'panel.kicad_pro').write_text('{}')               # the settings say which is meant
    assert project.load_project(hw).config.name == 'main'
    other = write(tmp_path / 'other', {'jig.kicad_pro': '{}'})      # another under the root
    p = project.load_project(other)
    assert p.config.name == 'jig' and p.root == str(other) and p.intent is None


def test_native_settings_need_their_kicad_project(tmp_path):
    write(tmp_path, {
        'hw/amp.kicad_pro': '{}',
        project.CONFIG: '[project]\nname = "amp"\nschema_version = 1\nkicad_dir = "old"\n'})
    with pytest.raises(FileNotFoundError, match=r'no amp\.kicad_pro in .*hw.amp\.kicad_pro'):
        project.load_project(tmp_path)


def test_sheet_without_settings_resolves_to_the_project_that_holds_it(tmp_path):
    write(tmp_path, {
        'main.kicad_pro': '{}', 'sub/io.kicad_sch': '(kicad_sch (uuid "io"))',
        'main.kicad_sch': f'(kicad_sch (uuid "r") {_sheet("s1", "io", "sub/io.kicad_sch")})'})
    child = tmp_path / 'sub' / 'io.kicad_sch'
    p = project.load_project(child)
    assert p.config.name == 'main' and p.root == str(tmp_path)
    loose = tmp_path / 'loose.kicad_sch'
    loose.write_text('(kicad_sch (uuid "l"))')
    with pytest.raises(project.AmbiguousProject, match='no project there uses it'):
        project.load_project(loose)
    shutil.copy(tmp_path / 'main.kicad_pro', tmp_path / 'twin.kicad_pro')
    shutil.copy(tmp_path / 'main.kicad_sch', tmp_path / 'twin.kicad_sch')
    with pytest.raises(project.AmbiguousProject, match='main.kicad_pro, twin.kicad_pro'):
        project.load_project(child)


def test_nested_sheet_files_are_relative_to_their_parent_sheet(tmp_path):
    """As KiCad reads them (test_native_project checks that against its netlist)."""
    write(tmp_path, {
        'a.kicad_pro': '{}',
        'a.kicad_sch': f'(kicad_sch (uuid "r") {_sheet("s1", "A", "sub/x.kicad_sch")})',
        'sub/x.kicad_sch': f'(kicad_sch (uuid "x") {_sheet("s2", "B", "y.kicad_sch")}'
                           f' {_sheet("s3", "C", "gone.kicad_sch")})',
        'sub/y.kicad_sch': '(kicad_sch (uuid "y") (symbol (lib_id "Device:R") (uuid "u1")'
                           ' (property "Reference" "R1") (property "Value" "1k")))'})
    p = project.load_project(tmp_path)
    assert [s[2] for s in p.sheets] == ['a.kicad_sch', 'sub/x.kicad_sch', 'sub/y.kicad_sch']
    assert p.missing_sheets == ['sub/gone.kicad_sch']
    assert [(s['ref'], s['id']) for s in schematic.symbol_instances(p.schematic)] == [
        ('R1', '/s1/s2/u1')]
    assert [s['ref'] for s in schematic.symbols(p.schematic)] == ['R1']
    assert schematic.sheet_uuid_paths(p.schematic)['/A/B/'] == '/r/s1/s2'
    assert str(tmp_path / 'sub' / 'y.kicad_sch') in inputs.files(p, 'schematic')


def test_every_top_level_sheet_belongs_to_the_hierarchy(tmp_path):
    """KiCad 11 projects may hold several: the parts of each reach the one board."""
    tops = [dict(filename=f'{n}.kicad_sch', name=n, uuid=u)
            for n, u in (('a', 'r'), ('io', 'q'), ('lost', 'z'))]

    def part(uuid, ref, path):
        return (f'(symbol (lib_id "Device:R") (uuid "{uuid}") (property "Reference" "{ref}")'
                f' (instances (project "a" (path "{path}" (reference "{ref}") (unit 1)))))')
    write(tmp_path, {
        'a.kicad_pro': json.dumps({'schematic': {'top_level_sheets': tops}}),
        'a.kicad_sch': f'(kicad_sch (uuid "r") {part("u1", "R1", "/r")})',
        'io.kicad_sch': f'(kicad_sch (uuid "q") {part("u2", "R2", "/q")}'
                        f' {_sheet("s1", "x", "sub/x.kicad_sch")})',
        'sub/x.kicad_sch': f'(kicad_sch (uuid "x") {part("u3", "R3", "/q/s1")})'})
    p = project.load_project(tmp_path)
    assert p.sheets == [('/a/', '/r', 'a.kicad_sch'), ('/io/', '/q', 'io.kicad_sch'),
                        ('/io/x/', '/q/s1', 'sub/x.kicad_sch')]
    assert p.missing_sheets == ['lost.kicad_sch']
    assert {s['ref']: s['id'] for s in schematic.symbol_instances(p.schematic)} == {
        'R1': '/u1', 'R2': '/u2', 'R3': '/s1/u3'}
    assert {s['ref'] for s in schematic.symbols(p.schematic)} == {'R1', 'R2', 'R3'}
    assert str(tmp_path / 'sub' / 'x.kicad_sch') in inputs.files(p, 'schematic')
    assert project.load_project(tmp_path / 'io.kicad_sch').config.name == 'a'
