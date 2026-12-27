"""Result files belong to the reviewer. Never infer release approval from a test."""
import json

import pytest
from conftest import files
from test_feasibility import ASSEMBLY, PART, PROBE

from kicad_harness import cli, project
from kicad_harness.harness import inputs

CHECK = """
[[intent.tests]]
id = "height"
requirement = "FIT"
method = "bench"
procedure = "Measure from the board surface"
unit = "mm"
expected = [0, 1.4]
probe = "ACCESS"
variant = "A"
"""
SIM = """
[[intent.tests]]
id = "settle"
requirement = "FIT"
method = "circuit"
procedure = "Sweep the declared model"
unit = "us"
expected = [0.1, 1.0]
[intent.tests.solver]
tool = "Simulator"
version = "1"
model = "Network"
revision = "2"
settings = { steps = 20 }
"""
FEEDBACK = """
[[intent.tests]]
id = "yield"
requirement = "BUILD"
method = "manufacturing"
procedure = "Review assembly inspection"
[[intent.tests]]
id = "cause"
requirement = "BUILD"
method = "investigation"
procedure = "Reproduce the reported fault"
"""


def design(tmp_path, spec=CHECK + SIM + FEEDBACK):
    root = tmp_path / 'design'
    project.init(root, 'p')
    with (root / project.CONFIG).open('a') as f:
        f.write(PART + PROBE + ASSEMBLY + spec)
    return root


def run(capsys, root, *args, code=1):
    before = files(root)
    assert cli.main([args[0], str(root), *map(str, args[1:]), '--json']) == code
    assert files(root) == before
    return json.loads(capsys.readouterr().out)


def measurement(plan, key, **values):
    test = next(t for t in plan['tests'] if t['id'] == key)
    return dict(test['input'], evidence='Report 15', **values)


def test_plan_and_qualification(tmp_path, capsys):
    root = design(tmp_path)
    plan = run(capsys, root, 'test-plan')
    assert plan['risks'] and plan['tests'][0]['expected'] == [0, 1.4]
    assert plan['tests'][0]['probe'] == 'ACCESS'
    assert plan['tests'][0]['input']['variant'] == 'A'
    data = [measurement(plan, 'height', value=1.6), measurement(plan, 'settle', value=0.5),
            measurement(plan, 'yield', outcome='passed', note='All joints inspected'),
            measurement(plan, 'cause', outcome='failed', note='Fault reproduced')]
    path, previous = tmp_path / 'result.json', tmp_path / 'prior.json'
    path.write_text(json.dumps(data))
    args = ('validate', '--results', path)
    report = run(capsys, root, *args)
    assert [r['status'] for r in report['results']] == ['failed', 'passed', 'passed', 'failed']
    first = report['results'][0]
    assert first['requirement'] == 'FIT' and first['revision'] == plan['revision']
    previous.write_text(json.dumps(report))
    (root / 'p.kicad_pro').write_text('{"changed":true}')
    stale = run(capsys, root, *args, '--previous', previous)
    assert stale['revision'] != plan['revision']
    assert all(row['status'] == 'stale' for row in stale['results'])
    data[0]['value'] = 1.4
    data[-1]['outcome'], data[-1]['note'] = 'passed', 'Verified correction'
    for item in data:
        item['revision'] = stale['revision']
    path.write_text(json.dumps(data))
    new = run(capsys, root, *args, '--previous', previous, code=0)
    assert [d['change'] for d in new['comparison']] == ['resolved', 'unchanged', 'unchanged',
                                                         'resolved']
    assert new['comparison'][-1]['previous']['note'] == 'Fault reproduced'


@pytest.mark.parametrize('method', ['circuit', 'si', 'pi'])
def test_solver_identity(tmp_path, capsys, method):
    root = design(tmp_path, SIM.replace('circuit', method))
    from kicad_harness.validation import plan_inputs
    plan = plan_inputs(project.load(root))
    path = tmp_path / 'simulation.json'

    def status(record):
        path.write_text(json.dumps([record] if record else []))
        report = run(capsys, root, 'validate', '--results', path,
                     code=2 if record and 'missing_tool' in record else 1)
        return report['results'][0]['status']
    assert status(None) == 'pending'
    assert status(measurement(plan, 'settle', missing_tool='No installation')) == 'missing_tool'
    assert status(measurement(plan, 'settle', value=2)) == 'failed'
    for key, value in [('revision', 'old'), ('version', 'old'), ('settings', {'steps': 10})]:
        row = measurement(plan, 'settle', value=0.5)
        row['solver'] = dict(row['solver'], **{key: value})
        assert status(row) == 'mismatch'
    assert status(measurement(plan, 'settle', value=0.5, unit='ms')) == 'mismatch'


def test_hashes_and_ids(tmp_path):
    root = design(tmp_path)
    p = project.load(root)
    cfg = root / project.CONFIG
    setup = cfg.read_text()
    for stage, old, new in [('footprints', '1.5', '1.7'), ('placement', 'top', 'bottom'),
                            ('fab', 'variant = "A"', 'variant = "B"')]:
        before = inputs.compute(p, stage)
        cfg.write_text(setup.replace(old, new))
        assert inputs.compute(project.load(root), stage) != before
    cfg.write_text(setup.replace('probe = "ACCESS"', 'probe = "FIT"'))
    with pytest.raises(ValueError, match='probe'):
        project.load(root)


def test_standalone_validation_and_malformed_history(tmp_path, capsys):
    from kicad_harness.validation import plan_inputs

    root = design(tmp_path, """
[[intent.requirements]]
id = "RIPPLE"
kind = "validation"
source = "Interface specification"
revision = "B"
criterion = "Verify ripple at the load"
""" + SIM.replace('FIT', 'RIPPLE').replace('circuit', 'pi').replace('us"', 'mV"'))
    plan = plan_inputs(project.load(root))
    assert plan['requirements']['RIPPLE']['criterion'] == 'Verify ripple at the load'
    path = tmp_path / 'data.json'
    entry = measurement(plan, 'settle', value=0.5)
    for data in ([entry, entry], [dict(entry, value=True)], [dict(entry, id='undeclared')]):
        path.write_text(json.dumps(data))
        run(capsys, root, 'validate', '--results', path, code=2)
    path.write_text(json.dumps([entry]))
    prior = tmp_path / 'bad.json'
    prior.write_text('{"results":[{"id": [], "status": "passed"}]}')
    run(capsys, root, 'validate', '--results', path, '--previous', prior, code=2)
