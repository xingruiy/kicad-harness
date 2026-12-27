import json
import os

import pytest

from kicad_harness.cli import main


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr().out
    return code, out


def test_help_lists_commands(capsys):
    with pytest.raises(SystemExit) as e:
        main(['--help'])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for cmd in ('doctor', 'init', 'build', 'edit', 'rules', 'check', 'sch', 'fp', 'pcb', 'cad',
                'agent', 'status', 'stage', 'confirm', 'waive', 'ask', 'answer'):
        assert cmd in out


def test_rules_json(capsys):
    code, out = run(capsys, 'rules', '--stage', 'footprints', '--json')
    data = json.loads(out)
    assert code == 0 and {r['stage'] for r in data} == {'footprints'}
    code, out = run(capsys, 'rules', '--id', 'P1', '--json')
    assert json.loads(out)['id'] == 'P1'


def test_schema(capsys):
    schemas = {}
    for kind in ('placement', 'fp-compare', 'layout-compare', 'project'):
        code, out = run(capsys, 'schema', kind)
        schemas[kind] = json.loads(out)
        assert code == 0 and 'properties' in schemas[kind]
    place = schemas['placement']                   # what ctx.place() takes, and no more
    assert {'outline', 'fixed', 'netclasses'} <= set(place['properties'])
    assert not {'project', 'output', 'onto', 'route', 'post_build', 'hot', 'routing',
                'max_distance'} & set(place['properties'])
    assert not {'kind', 'current'} & set(place['$defs']['NetClass']['properties'])
    schema = schemas['project']                    # the project file: both of its tables
    assert set(schema['properties']) == {'project', 'intent'}
    native = schema['$defs']['NativeSettings']
    assert 'placement' not in native['properties']
    assert 'schema_version' in native['required']
    assert native['properties']['schema_version']['const'] == 1
    fields = schema['$defs']['NetIntent']['properties']
    assert set(fields) == {'kind', 'current_a', 'branch_a', 'max_skew_mm'}
    assert all(f.get('description') for f in fields.values())


def test_errors_are_json(capsys, tmp_path):
    code, out = run(capsys, 'check', str(tmp_path), '--json')
    assert code == 1 and json.loads(out)['error'] == 'FileNotFoundError'


def test_init_and_agent(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    code, out = run(capsys, 'init', str(tmp_path / 'b'), '--name', 'b', '--json')
    assert code == 0 and any(p.endswith('kicad-harness.toml') for p in json.loads(out)['written'])
    code, out = run(capsys, 'agent', 'install', 'claude', '--json')
    dest = json.loads(out)['dest']
    assert dest == str(tmp_path / 'home' / '.claude' / 'skills' / 'kicad-harness')
    assert os.path.exists(os.path.join(dest, 'rules.md'))
    code, out = run(capsys, 'agent', 'install', 'codex', '--project', str(tmp_path / 'b'))
    assert '<!-- kicad-harness:begin -->' in open(tmp_path / 'b' / 'AGENTS.md').read()
    code, out = run(capsys, 'agent', 'install', 'codex', '--project', str(tmp_path / 'b'))
    assert open(tmp_path / 'b' / 'AGENTS.md').read().count('kicad-harness:begin') == 1


def test_init_existing_project(capsys, tmp_path):
    (tmp_path / 'hw').mkdir()
    (tmp_path / 'hw' / 'amp.kicad_pro').write_text('{}')
    code, out = run(capsys, 'init', str(tmp_path), '--json')
    res = json.loads(out)
    assert code == 0 and res['adopted'] and res['name'] == 'amp' and res['kicad_dir'] == 'hw'
    assert res['written'] == [str(tmp_path / 'kicad-harness.toml')] and not res['reopen']
    assert sorted(p.name for p in tmp_path.rglob('*')) == [
        'amp.kicad_pro', 'hw', 'kicad-harness.toml']          # nothing else is made
    code, out = run(capsys, 'init', str(tmp_path), '--json')
    assert code == 0 and json.loads(out)['written'] == []     # second run: kept as it is
    assert 'kicad_dir = "hw"' in (tmp_path / 'kicad-harness.toml').read_text()
    code, out = run(capsys, 'init', str(tmp_path))
    assert code == 0 and '[intent]' in out and 'kh agent install' not in out
    (tmp_path / 'hw2').mkdir()
    (tmp_path / 'hw2' / 'other.kicad_pro').write_text('{}')
    code, out = run(capsys, 'init', str(tmp_path), '--json')
    assert code == 2 and 'pick one with --kicad-dir' in json.loads(out)['message']
    code, _ = run(capsys, 'init', str(tmp_path), '--kicad-dir', 'hw2', '--name', 'x')
    assert code == 2


def test_harness_commands(capsys, tmp_path, monkeypatch):
    from test_harness import fake_check

    from kicad_harness import rules
    from kicad_harness.harness.state import cache_path
    monkeypatch.setattr(rules, 'check', fake_check([('P1', 'error', 'U1: no datasheet')]))
    b = str(tmp_path / 'b')
    run(capsys, 'init', b, '--name', 'b')
    code, out = run(capsys, 'status', b, '--json')
    assert code == 0 and json.loads(out)['stage'] == 'process'
    code, out = run(capsys, 'check', b, '--stage', 'process', '--json')
    data = json.loads(out)
    assert code == 1 and data['confirm'] == []          # process: nothing to confirm
    assert os.path.exists(cache_path(b, 'checks.json'))
    code, out = run(capsys, 'check', b, '--stage', 'schematic', '--json')
    assert [(c['id'], c['status']) for c in json.loads(out)['confirm']] == [('S4', 'open')]
    code, out = run(capsys, 'stage', 'next', b, '--json')
    kinds = {x['kind'] for x in json.loads(out)['blockers']}
    assert code == 1 and kinds == {'error'}
    assert run(capsys, 'confirm', 'S4', b, '--how', 'ok', '--json')[0] == 2     # usage
    assert run(capsys, 'confirm', 'P2', b, '--how', 'long enough text here')[0] == 2
    assert run(capsys, 'confirm', 'Q9', b, '--how', 'long enough text here')[0] == 2
    code, out = run(capsys, 'confirm', 'S4', b, '--how', 'worst-case sums in the Notes, p.4',
                    '--json')
    assert code == 0 and json.loads(out)['rule'] == 'S4'
    assert run(capsys, 'waive', 'P1', b)[0] == 2                              # no reason
    code, out = run(capsys, 'waive', 'P1', b, '--reason', 'user orders the part with its PDF',
                    '--match', 'U1', '--json')
    assert code == 0 and json.loads(out)['match'] == 'U1'
    code, out = run(capsys, 'ask', 'Board outline fixed?', b, '--stage', 'placement',
                    '--json')
    assert code == 0 and json.loads(out)['id'] == 1
    code, out = run(capsys, 'answer', '1', '80 x 50 mm, fixed', b, '--json')
    assert code == 0 and json.loads(out)['answer'] == '80 x 50 mm, fixed'
    code, out = run(capsys, 'stage', 'show', b, '--json')
    assert code == 0 and json.loads(out)['stage'] == 'process'
    code, out = run(capsys, 'stage', 'set', 'schematic', b, '--json')
    assert code == 2                                                          # no reason
    code, out = run(capsys, 'stage', 'set', 'schematic', b, '--reason',
                    'adopted: the process stage was done by hand', '--json')
    assert code == 0 and json.loads(out)['skipped'] == ['process']


def test_check_scope_and_stage_next_to(capsys, tmp_path, monkeypatch):
    from test_harness import counting

    from kicad_harness import harness
    calls = counting(monkeypatch)
    b = str(tmp_path / 'b')
    run(capsys, 'init', b, '--name', 'b')
    harness.set_stage(b, 'schematic', reason='the process stage is not under test here')
    for scope in ([], ['--all']):                            # whatever stage is on record
        code, out = run(capsys, 'check', b, *scope, '--json')
        assert code == 0 and len(json.loads(out)['stages']) == 6
    code, out = run(capsys, 'check', b, '--through', 'schematic', '--json')
    assert json.loads(out)['stages'] == ['process', 'schematic']         # what its gate checks
    code, out = run(capsys, 'check', b, '--stage', 'footprints', '--json')
    assert json.loads(out)['stages'] == ['footprints']
    for other in (['--all'], ['--through', 'fab']):
        with pytest.raises(SystemExit) as e:
            main(['check', b, '--stage', 'fab', *other])
        assert e.value.code == 2
    capsys.readouterr()
    code, out = run(capsys, 'stage', 'next', b, '--to', 'footprints', '--json')
    data = json.loads(out)                                   # S4 is not confirmed yet
    assert code == 1 and data['stage'] == 'schematic' and data['passed'] == []
    assert [x['rule'] for x in data['blockers']] == ['S4']
    harness.confirm(b, 'S4', how='worst-case sums in the Notes block, p.4 of the sheet')
    harness.confirm(b, 'F1', how='each compare image against its land pattern figure')
    n = len(calls)
    code, out = run(capsys, 'stage', 'next', b, '--to', 'placement', '--json')
    data = json.loads(out)
    assert code == 0 and data['passed'] == ['schematic', 'footprints']
    assert data['now'] == 'placement' and len(calls) == n + 1
    code, out = run(capsys, 'stage', 'next', b, '--to', 'schematic')
    assert code == 2                                         # not ahead: kh stage set


def test_review_fresh_cumulative_read_only(capsys, tmp_path, monkeypatch):
    from test_harness import counting, make

    from kicad_harness import harness
    root = make(tmp_path)
    harness.confirm(root, 'S4', 'worst case at the input, spec p. 8')
    harness.waive(root, 'S3', 'J1 pin left open on purpose', match='J1')
    calls = counting(monkeypatch, [('S3', 'warning', 'J2'), ('S3', 'error', 'J1')])
    files = lambda: {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    before = files()
    args = ['review', str(root), '--through', 'schematic', '--json']
    code, out = run(capsys, *args)
    d = json.loads(out)
    assert code == 0 and d['ok'] and d['current_stage'] == 'process'
    assert 'p. 8' in d['evidence']['S4']['how'] and d['waived']['S3']['match'] == 'J1'
    code, out = run(capsys, *args, '--strict')
    assert code == 1 and json.loads(out)['blockers'][0]['kind'] == 'warning'
    assert calls == [['process', 'schematic']] * 2 and files() == before
    harness.ask(root, 'What input range?')
    code, out = run(capsys, *args)
    assert code == 1 and json.loads(out)['blockers'][0]['kind'] == 'question'


def test_codex_install_preserves_notes(capsys, tmp_path):
    args = ['agent', 'install', 'codex', '--project', str(tmp_path), '--json']
    agents = tmp_path / 'AGENTS.md'
    agents.write_text('# Hardware\n<!-- kicad-harness:end -->')
    assert run(capsys, *args)[0] != 0 and not (tmp_path / '.agents').exists()
    agents.write_text('# Hardware\n')
    assert run(capsys, *args)[0] == 0
    folder = tmp_path / '.agents/skills/kicad-harness'
    (folder / 'notes.md').write_text('local')
    assert run(capsys, *args)[0] == 0
    assert (folder / 'notes.md').read_text() == 'local' and (folder / 'rules.md').exists()
    assert agents.read_text().startswith('# Hardware')
    assert agents.read_text().count('kh doctor') == 1
    assert not (tmp_path / '.claude').exists()


def test_blind_cases_have_no_answer_in_names(tmp_path, monkeypatch):
    import defects
    monkeypatch.setattr(defects, 'DEFECTS', {
        'hidden': ('S3', 'schematic', 'secret', lambda path: None, 'secret finding')})
    monkeypatch.setattr(defects, 'build_placed', lambda d: defects.build(None, d))
    monkeypatch.setattr(defects, 'build_routed', lambda d: defects.build(None, d))
    root = tmp_path / 'assessment'
    assert defects.main(['blind', str(root)]) == 0
    tasks = json.loads((root / 'tasks.json').read_text())
    key = json.loads((root / 'key.json').read_text())
    assert set(tasks) == set(key) == {d.name for d in (root / 'cases').iterdir()}
    assert len(tasks) == 4 and all(k.startswith('case-') for k in tasks)
    assert sum(v['seeded'] is None for v in key.values()) == 3
    assert 'secret' not in str(tasks)


def test_global_json_survives_nested_commands(capsys):
    code, out = run(capsys, '--json', 'agent', 'show', 'review.md')
    assert code == 0 and 'Engineering review' in json.loads(out)['content']


def test_preview_and_apply_reference_waiver(capsys, tmp_path, monkeypatch):
    from test_harness import counting, make

    from kicad_harness import harness, rules
    from kicad_harness.harness import gates
    root = make(tmp_path)
    before = harness.State.load(root).data
    counting(monkeypatch, [('S3', 'error', ref + ': missing') for ref in ('J1', 'J10', 'J101')])
    args = ['waive', 'S3', str(root), '--json']
    for option, count in [('--ref', 1), ('--match', 1), ('--contains', 3)]:
        code, out = run(capsys, *args, option, 'J1', '--dry-run')
        assert code == 0 and len(json.loads(out)['findings']) == count
        assert harness.State.load(root).data == before
    assert run(capsys, *args, '--ref', 'J1', '--reason', 'user accepts missing J1')[0] == 0
    p, st = harness.open_project(root)
    report = gates.annotate(rules.check(p), st, {})
    assert [f.waived for f in report.findings] == [True, False, False]
    assert run(capsys, *args, '--ref', 'J1', '--remove')[0] == 0
    assert not harness.State.load(root).waived


def test_check_refuses_the_wrong_board(tmp_path, capsys):
    (tmp_path / 'demo.kicad_pro').write_text('{}')
    assert run(capsys, 'init', str(tmp_path), '--json')[0] == 0
    target = tmp_path / 'other.kicad_pcb'
    target.write_text('(kicad_pcb)')
    code, out = run(capsys, 'check', str(target), '--stage', 'placement', '--json')
    assert code != 0 and json.loads(out)['error'] == 'AmbiguousProject'


def test_native_check_requires_a_board_for_placement(tmp_path, capsys):
    (tmp_path / 'demo.kicad_pro').write_text('{}')
    code, out = run(capsys, 'check', str(tmp_path), '--stage', 'placement', '--json')
    assert code == 1
    data = json.loads(out)
    results = {r['rule']: r['result'] for r in data['rules']}
    assert results.pop('L9') == 'skipped'  # no probe targets
    assert set(results) >= {'L2', 'L3', 'L4', 'L6', 'L7', 'L8'}
    assert set(results.values()) == {'unavailable'}
    assert all(len(r['reasons']) == 1 for r in data['rules'])

    (tmp_path / 'kicad-harness.toml').write_text("""
[project]
schema_version = 1
name = "demo"
[[intent.requirements]]
id = "P"
kind = "probe"
source = "Test drawing"
revision = "1"
ref = "TP1"
pad = "1"
net = "/V"
face = "top"
diameter_mm = 0.5
keepout_mm = 1
""")
    code, out = run(capsys, 'check', str(tmp_path), '--stage', 'placement', '--json')
    assert code == 1
    rows = json.loads(out)['coverage']
    assert any(r['rule'] == 'L9' and r['status'] == 'missing' and r['needs'] == 'board'
               for r in rows)
