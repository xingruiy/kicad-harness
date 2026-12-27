"""Engineering checks run with the same inputs as the stage gates."""
import pytest
from test_routing_checks import board, context

from kicad_harness import rules
from kicad_harness.pcb.setup import stackup_block
from kicad_harness.rules import checks


def need(name, kind, fields):
    return f"""
[[intent.requirements]]
id = "{name}"
source = "Design brief"
revision = "1"
kind = "{kind}"
{fields}
"""


PART = need('FIT', 'package', 'ref = "U1"\nallowed = ["P:Small"]\n'
            'height_mm = 1.5\nclearance_mm = 1.4')
RAIL = need('POWER', 'rail_budget', 'net = "VCC"\nfeed = "J1"\nloads = ["U1"]\ncapacity_a = 1')
LINE = need('LINE', 'microstrip', 'net = "DATA"\nlayer = "F.Cu"\nreference = "B.Cu"\n'
            'target_ohm = 50\ntolerance = 0.1\nbasis = "Approved stack revision C"')


def design(tmp_path, spec, stack=True):
    text = board()
    if stack:
        text = text.rstrip()[:-1] + '(setup\n' + stackup_block([0.035, 0.035], 0.27) + '))'
    ctx = context(tmp_path, text, [dict(name='Fast', nets=['DATA'], track_width=0.17,
                                       clearance=0.2, via_diameter=0.6, via_drill=0.3)],
                  intent='[intent.loads]\nU1 = 1.2\n' + spec)
    ctx.exported = ({'VCC': [('U1', '1', ''), ('J1', '1', '')],
                     'DATA': [('U1', '2', ''), ('J1', '2', '')]},
                    {'U1': dict(footprint='P:Small', dnp=False),
                     'J1': dict(dnp=False, footprint='')})
    return ctx


def test_preplacement_budgets(tmp_path):
    ctx = design(tmp_path, PART + RAIL)
    result = checks.feasibility(ctx)
    assert {f[2] for f in result} == {'FIT', 'POWER'}
    assert 'height' in result[0][1] and 'capacity' in result[1][1]
    ctx.comps['U1']['footprint'] = 'P:Other'
    assert 'P:Other' in checks.feasibility(ctx)[0][1]
    assert not checks.feasibility(design(tmp_path / 'ok', PART.replace('1.4', '1.6') +
                                        RAIL.replace('capacity_a = 1', 'capacity_a = 2')))


def test_impedance_basis_and_house(tmp_path):
    ctx = design(tmp_path, LINE)
    result = checks.feasibility(ctx)
    row, = result.measurements['requirements']
    assert row['value'] == pytest.approx(69.61, abs=0.2)
    assert row['status'] == 'failed'
    assert not checks.feasibility(design(tmp_path / 'ok', LINE.replace('= 50', '= 70')))
    for sub, spec, stack in [('basis', LINE.split('basis =')[0], True), ('board', LINE, False)]:
        ctx = design(tmp_path / sub, spec, stack)
        report = rules.check(ctx=ctx, stage='footprints')
        assert any(c['rule'] == 'F4' and c.get('needs') == 'intent' for c in report.coverage)
    ctx = design(tmp_path / 'thin', LINE)
    text = open(ctx.p.pro).read().replace('0.17', '0.01')
    with open(ctx.p.pro, 'w') as f:
        f.write(text)
    assert 'supplier' in checks.feasibility(ctx)[0][1]


def test_corner_comparison(tmp_path):
    from test_power import CASE, NETS, two_layers
    spec = (NETS + CASE + '[intent.thermal]\ncooling_w_m2k = 20\nair_c = 30\n'
            'max_board_c = 100\n[intent.routing]\nrail_drop_fraction = 0.05\n'
            + need('T', 'thermal', 'case = "full load"')
            + need('D', 'rail_drop', 'case = "full load"\nnet = "VBAT"\nnominal_v = 5')
            + '[[intent.corners]]\nname = "hot"\ncase = "full load"\nair_c = 40\n'
            '[[intent.corners]]\nname = "weak fan"\ncase = "full load"\ncooling_w_m2k = 10\n'
            '[[intent.corners]]\nname = "surge"\ncase = "full load"\nload_factor = 2\n')
    ctx = context(tmp_path, two_layers(15), intent=spec)
    t, d = checks.operating_limits(ctx).measurements['requirements']
    assert t['corners'][0]['margin_lost'] == pytest.approx(10)
    assert t['corners'][1]['margin_lost'] > 0
    assert d['limiting'] == 'surge'
    assert d['corners'][2]['value'] == pytest.approx(2 * d['value'])
    assert d['corners'][2]['margin_lost'] == pytest.approx(d['value'])
    spec = spec.replace('paths =', 'steady = false\npaths =')
    burst = context(tmp_path / 'burst', two_layers(15), intent=spec)
    t, d = checks.operating_limits(burst).measurements['requirements']
    assert t['status'] == 'missing' and 'burst' in t['reason']
    assert d['limiting'] == 'surge'


PROBE = need('ACCESS', 'probe', 'ref = "TP1"\npad = "1"\nnet = "VCC"\nface = "top"\n'
             'diameter_mm = 0.5\nkeepout_mm = 1')
ASSEMBLY = need('BUILD', 'assembly', 'variant = "A"\nfitted = ["U1"]\nomitted = ["R1"]')


def test_access_and_variant(tmp_path):
    from test_routing_checks import fp, pad

    def sample(name, mask=True, x=6, dnp=True):
        opening = pad('1', 'VCC', 0, 0, 1, 1)
        if mask:
            opening = opening.replace('F.Cu"', 'F.Cu" "F.Mask"')
        r = fp('R1', 'P:R', 20, 10, pad('1', 'VCC', 0, 0))
        if dnp:
            r = r.replace('attr smd', 'attr smd dnp')
        text = board(fp('TP1', 'P:TP', 10, 10, opening),
                     fp('U1', 'P:IC', x, 10, pad('1', 'VCC', 0, 0)), r)
        ctx = context(tmp_path / name, text, intent=PROBE + ASSEMBLY)
        ctx.exported = ({}, {'U1': dict(dnp=False), 'R1': dict(dnp=dnp)})
        return ctx

    ok = sample('ok')
    assert not checks.probe_access(ok)
    assert not checks.assembly_variant(ok)
    assert 'mask' in checks.probe_access(sample('mask', mask=False))[0][1]
    assert 'U1' in checks.probe_access(sample('blocked', x=8.2))[0][1]
    wrong = checks.assembly_variant(sample('wrong', dnp=False))
    assert 'R1' in wrong[0][1] and 'A' in wrong[0][1]


def test_probe_net_and_stack_invalidate_only_affected_stages(tmp_path):
    from pathlib import Path

    from test_routing_checks import fp, pad

    from kicad_harness.harness import inputs
    text = board(fp('TP1', 'P:TP', 10, 10, pad('1', 'VCC', 0, 0)))
    ctx = context(tmp_path, text, intent=PROBE)
    before = inputs.compute(ctx.p, 'placement')
    Path(ctx.p.board).write_text(text.replace('VCC', 'OTHER'))
    assert before != inputs.compute(ctx.p, 'placement')
    ctx = design(tmp_path / 'line', LINE)
    before = inputs.compute(ctx.p, 'footprints')
    path = Path(ctx.p.board)
    path.write_text(path.read_text().replace('epsilon_r 4.5', 'epsilon_r 3.9'))
    assert before != inputs.compute(ctx.p, 'footprints')


def test_corner_only_failure_blocks(tmp_path):
    from test_requirements import CASE, RAIL, bars
    text = CASE + RAIL + '\n[[intent.corners]]\nname = "overload"\ncase = "full"\nload_factor = 100'
    ctx = context(tmp_path, bars(), intent=text)
    found = checks.operating_limits(ctx)
    row, = found.measurements['requirements']
    assert row['margin'] > 0 > row['worst_margin']
    assert row['status'] == 'failed'
    assert found[0][0] == 'error' and 'limiting overload' in found[0][1]
