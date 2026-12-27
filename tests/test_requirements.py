"""R8 uses explicit requirements and the same solved operating cases as R3."""
import json

import pytest
from shapely.geometry import box
from test_routing_checks import board, context, fp, pad, zone

from kicad_harness import cli, harness, project, rules
from kicad_harness.harness import gates, inputs
from kicad_harness.intent import parse_intent
from kicad_harness.pcb import power
from kicad_harness.pcb.current import OZ_MM
from kicad_harness.rules import checks
from kicad_harness.settings import SettingsError

CASE = """
[intent.nets.VIN]
kind = "power"
current_a = 1
[intent.routing]
rail_drop_fraction = 0.02
[intent.thermal]
hot = []
air_c = 30
cooling_w_m2k = 15
max_board_c = 100
[[intent.load_cases]]
name = "full"
paths = [
 {net = "VIN", amps = 1, from = ["J1.1"], to = ["U1.1"]},
 {net = "GND", amps = 1, from = ["U1.2"], to = ["J1.2"]},
]
"""

HEADER = """
[[intent.requirements]]
case = "full"
source = "Operating limits"
revision = "A"
"""
THERMAL = HEADER + 'id = "TEMP"\nkind = "thermal"\n'
RAIL = HEADER + 'id = "DROP"\nkind = "rail_drop"\nnet = "VIN"\nnominal_v = 5\n'
VOLTAGE = HEADER + """
id = "SUPPLY"
kind = "load_voltage"
supply = "VIN"
return_net = "GND"
source_v = [4.9, 5.1]
load_v = [4.85, 5.2]
other_drop_v = [0.01, 0.05]
copper_tolerance = 0.1
"""


def bars():
    # Two 30 mm by 4 mm conductors between the same connector and load.
    return board(*(fp(ref, 'P:Part', x, 10, pad('1', 'VIN', 0, 0, 0.6, 4),
                      pad('2', 'GND', 0, 6, 0.6, 4)) for ref, x in [('J1', 2), ('U1', 32)]),
                 zone('VIN', 'F.Cu', box(1.7, 8, 32.3, 12)),
                 zone('GND', 'F.Cu', box(1.7, 14, 32.3, 18)))


def rows(data):
    return next(c for c in data['coverage'] if c['rule'] == 'R8')['requirements']


def test_requirement_schema():
    req = dict(id='T', source='Specification', revision='A', case='run', kind='thermal')
    with pytest.raises(SettingsError, match='twice'):
        parse_intent(dict(requirements=[req, req]))
    with pytest.raises(SettingsError, match='unit'):
        parse_intent(dict(requirements=[dict(req, unit='V')]))
    with pytest.raises(SettingsError, match='source'):
        parse_intent(dict(requirements=[dict(req, source=' ')]))


def test_requirements_use_one_solution(tmp_path, monkeypatch):
    calls = []
    solve = power.solve_cases

    def counted(*args):
        calls.append(1)
        return solve(*args)

    monkeypatch.setattr(power, 'solve_cases', counted)
    ctx = context(tmp_path, bars(), intent=CASE + THERMAL + RAIL + VOLTAGE)
    report = rules.check(ctx=ctx, stage='routing')
    temp, rail, load = rows(report.as_dict())
    assert calls == [1]
    assert temp['status'] == rail['status'] == 'passed'
    assert temp['limit'] == 100 and temp['margin'] == 100 - temp['value']
    assert rail['limit'] == pytest.approx(0.1)
    drop = power.rho() / OZ_MM * 30 / 4
    assert rail['value'] == pytest.approx(drop, rel=0.03)
    assert load['value'][0] == pytest.approx(4.9 - 0.05 - 2 * drop * 1.1, abs=0.0005)
    assert load['value'][1] == pytest.approx(5.1 - 0.01 - 2 * drop * 0.9, abs=0.0005)
    assert load['status'] == 'failed' and load['margin'] < 0
    assert 5 - 2 * drop - 0.03 > 4.85  # nominal looks good
    assert 'SUPPLY' in report.text() and 'Operating limits' in report.text()
    assert [f.where for f in report.findings if f.rule == 'R8'] == ['SUPPLY']
    gates.record(ctx.p, report)
    assert rows(gates.cached(ctx.p, ['routing']).as_dict()) == [temp, rail, load]


@pytest.mark.parametrize('config, reason', [
    (THERMAL, 'case'),
    (CASE + THERMAL.replace('full', 'unknown'), 'unknown'),
    (CASE.replace('name = "full"', 'name = "full"\nsteady = false') + THERMAL, 'burst'),
    (CASE.replace('max_board_c = 100', '') + THERMAL, 'max_board_c'),
    (CASE.replace('rail_drop_fraction = 0.02', '') + RAIL, 'rail_drop_fraction'),
    (CASE + VOLTAGE.replace('GND', 'absent'), 'absent'),
    (CASE + VOLTAGE.replace('copper_tolerance = 0.1', ''), 'copper_tolerance'),
    (CASE + VOLTAGE.replace('other_drop_v = [0.01, 0.05]', ''), 'other_drop_v'),
    (CASE.replace('from = ["U1.2"]', 'from = ["J1.2"]') + VOLTAGE, 'same terminal'),
    (CASE.replace('["U1.2"], to = ["J1.2"]', '["J1.2"], to = ["U1.2"]') + VOLTAGE, 'return'),
    (CASE.replace('net = "GND", amps = 1', 'net = "GND", amps = 2') + VOLTAGE, 'current'),
])
def test_incomplete_requirement_blocks(tmp_path, config, reason):
    ctx = context(tmp_path, bars(), intent=config)
    rep = rules.check(ctx=ctx, stage='routing')
    req, = rows(rep.as_dict())
    assert req['status'] == 'missing' and reason in req['reason']
    assert rep.missing['R8'] == 'intent' and not rep.ok()
    assert 'MISSING R8' in rep.text() and 'SKIPPED R8' not in rep.text()


def test_high_corner_and_missing_return(tmp_path):
    cfg = CASE + VOLTAGE.replace('5.1]', '5.3]')
    ctx = context(tmp_path / 'high', bars(), intent=cfg)
    row, = rows(rules.check(ctx=ctx, stage='routing').as_dict())
    assert row['status'] == 'failed' and row['margin'] == pytest.approx(5.2 - row['value'][1])
    cut = bars().replace(zone('GND', 'F.Cu', box(1.7, 14, 32.3, 18)), '')
    ctx = context(tmp_path / 'cut', cut, intent=CASE + VOLTAGE)
    row, = rows(rules.check(ctx=ctx, stage='routing').as_dict())
    assert row['status'] == 'missing' and row['value'] is None and row['margin'] is None


def test_missing_requirement_only_blocks_at_routing(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(checks.Context, 'drc', {})
    ctx = context(tmp_path, bars(), intent=THERMAL)
    for stage in ['placement', 'routing']:
        assert cli.main(['review', ctx.p.root, '--through', stage, '--json']) == 1
        data = json.loads(capsys.readouterr().out)
        blockers = [b['kind'] for b in data['blockers'] if b['rule'] == 'R8']
        assert blockers == (['missing'] if stage == 'routing' else [])
    assert any(c['checker'] == 'load_cases' and c['status'] == 'skipped'
               for c in data['check']['coverage'])


def test_review_gate_and_stale_confirmation(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(checks.Context, 'drc', {})
    ctx = context(tmp_path, bars(), intent=CASE + VOLTAGE)
    root = ctx.p.root
    harness.confirm(root, 'R2', 'Reviewed the critical paths against the limits')
    args = ['review', root, '--through', 'routing', '--json']

    def review():
        assert cli.main(args) == 1  # other gates remain open
        return json.loads(capsys.readouterr().out)

    result = review()
    assert any(b['rule'] == 'R8' and b['kind'] == 'error' for b in result['blockers'])
    harness.waive(root, 'R8', 'User accepted only this voltage shortfall', match='SUPPLY')
    result = review()
    assert not any(b['rule'] == 'R8' for b in result['blockers'])
    assert rows(result['check'])[0]['status'] == 'failed'
    assert any(f['rule'] == 'R8' and f['waived'] for f in result['check']['findings'])
    cfg = tmp_path / 'p' / project.CONFIG
    old = inputs.compute(ctx.p, 'routing')
    cfg.write_text(cfg.read_text().replace('4.85', '4.75'))
    assert inputs.compute(project.load(root), 'routing') != old
    result = review()
    assert rows(result['check'])[0]['status'] == 'passed'
    assert any(b['rule'] == 'R2' and b['kind'] == 'stale' for b in result['blockers'])
