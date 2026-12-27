"""Current through copper and the heat it makes (pcb.power, rule R3's load cases), against
cases that can be worked out by hand.  No KiCad needed."""
import json
import math

import numpy as np
import pytest
from shapely.geometry import box
from test_routing_checks import FOUR, X0, Y0, board, context, fp, has, pad, track, via, zone

from kicad_harness import cli, rules
from kicad_harness.harness import gates
from kicad_harness.pcb import power
from kicad_harness.pcb.current import OZ_MM, via_resistance
from kicad_harness.pcb.power import NetGrid, NotJoined, heat, joined_parts
from kicad_harness.pcb.routes import Copper
from kicad_harness.rules import checks
from kicad_harness.sexpr import parse

R60 = power.rho() / OZ_MM              # ohm per square of 1 oz copper at 60 C


def ends(net='VBAT', u0=2, u1=32, v=10, h=4):
    """J1 and U1: a bar of a pad at each end of a pour."""
    return [fp('J1', 'P:J', u0, v, pad('1', net, 0, 0, 0.6, h)),
            fp('U1', 'P:U', u1, v, pad('1', net, 0, 0, 0.6, h))]


def grid(*items, net='VBAT', oz=(1, 1), **kw):
    return NetGrid(Copper(parse(board(*items, **kw))), net, oz)


def test_a_bar_of_copper():
    """30 squares over 4 wide: 7.5 squares in a row."""
    f = grid(*ends(), zone('VBAT', 'F.Cu', box(1.7, 8, 32.3, 12))).solve(10, ['J1'], ['U1'])
    assert f.drop == pytest.approx(10 * R60 * 30 / 4, rel=0.03)
    assert f.loss == pytest.approx(10 * f.drop, rel=0.03)
    assert f.peak['F.Cu'][0] == pytest.approx(10 / 4, rel=0.08)
    twice = grid(*ends(), zone('VBAT', 'F.Cu', box(1.7, 8, 32.3, 12)), oz=(2, 1))
    assert twice.solve(10, ['J1'], ['U1']).drop == pytest.approx(f.drop / 2, rel=1e-3)


def test_a_neck_is_found():
    neck = [zone('VBAT', 'F.Cu', box(*b)) for b in (
        (1.7, 8, 14, 12), (14, 9.5, 20, 10.5), (20, 8, 32.3, 12))]
    f = grid(*ends(), *neck).solve(10, ['J1'], ['U1'])
    level, (x, y) = f.peak['F.Cu']
    assert level > 9 and 13.5 <= x - X0 <= 20.5 and 9 <= y - Y0 <= 11


def test_thin_tracks_and_vias():
    """A track narrower than the grid resolves, and the vias, are resistors of their own."""
    halves = [track([(2, 10), (17, 10)], 'VBAT', 0.2), via((17, 10), 'VBAT'),
              track([(17, 10), (32, 10)], 'VBAT', 0.2, 'B.Cu')]
    far = [fp('J1', 'P:J', 2, 10, pad('1', 'VBAT', 0, 0)),
           fp('U1', 'P:U', 32, 10, pad('1', 'VBAT', 0, 0, layer='B.Cu'), side='bot')]
    f = grid(*far, *halves).solve(1, ['J1'], ['U1'])
    barrel = via_resistance(0.3, 1.6) * power.rho() / power.RHO
    assert f.drop == pytest.approx(R60 * 30 / 0.2 + barrel, rel=0.02)
    assert [round(v.amps, 3) for v in f.vias] == [1.0]
    # a branch that joins the middle of a track carries its share alone
    tee = [*far, *halves, fp('U2', 'P:U', 9, 14, pad('1', 'VBAT', 0, 0)),
           track([(9, 10), (9, 14)], 'VBAT', 0.2)]
    g = grid(*tee).solve(1, ['J1'], ['U2'])
    assert g.drop == pytest.approx(R60 * 11 / 0.2, rel=0.03) and g.vias[0].amps < 1e-6


def test_vias_share_by_where_they_stand():
    """Two pours over each other, joined by a row of vias: the ones at the ends of the way
    carry the most, which a count of vias does not say."""
    row = [via((14 + k, 10), 'VBAT') for k in range(5)]
    far = [fp('J1', 'P:J', 2, 10, pad('1', 'VBAT', 0, 0, 0.6, 4)),
           fp('U1', 'P:U', 32, 10, pad('1', 'VBAT', 0, 0, 0.6, 4, layer='B.Cu'), side='bot')]
    f = grid(*far, zone('VBAT', 'F.Cu', box(1.7, 8, 19, 12)),
             zone('VBAT', 'B.Cu', box(13, 8, 32.3, 12)), *row).solve(10, ['J1'], ['U1'])
    amps = {round(v.at[0] - X0): v.amps for v in f.vias}
    assert sum(amps.values()) == pytest.approx(10, rel=1e-3)
    assert min(amps[14], amps[18]) > 1.3 * amps[16]


def test_parts_share_alike_and_what_is_not_joined_is_told():
    two = [*ends(), fp('U2', 'P:U', 17, 10, pad('1', 'VBAT', 0, 0, 0.6, 4))]
    pour = zone('VBAT', 'F.Cu', box(1.7, 8, 32.3, 12))
    f = grid(*two, pour).solve(10, ['J1'], ['U1', 'U2.1'])
    assert f.drop == pytest.approx(R60 / 4 * (10 * 15 + 5 * 15), rel=0.04)
    cut = grid(*two, zone('VBAT', 'F.Cu', box(1.7, 8, 20, 12)),
               zone('VBAT', 'F.Cu', box(24, 8, 32.3, 12)))
    assert cut.solve(10, ['J1'], ['U2']).drop > 0
    with pytest.raises(NotJoined, match='no copper joins U1 to J1'):
        cut.solve(10, ['J1'], ['U1'])
    with pytest.raises(NotJoined, match='U9 has no pad on VBAT'):
        cut.solve(10, ['J1'], ['U9'])


def test_joined_parts():
    a, b = np.array([0, 1, 4, 7]), np.array([1, 2, 5, 6])
    label = joined_parts(8, a, b)
    assert [sorted(np.flatnonzero(label == x)) for x in sorted(set(label))] == [
        [0, 1, 2], [3], [4, 5], [6, 7]]


# ------------------------------------------------------------------ heat
def test_even_heat_warms_the_board_evenly():
    """All over a full copper plane: W over the two faces and their cooling."""
    size = (40, 25)
    whole = zone('GND', 'F.Cu', box(0, 0, *size))
    text = board(fp('U1', 'P:U', 20, 12.5, pad('1', 'GND', 0, 0, 39.9, 24.9)), whole, size=size)
    cu = Copper(parse(text))
    outline = box(X0, Y0, X0 + size[0], Y0 + size[1])
    h = heat(cu, outline, (1, 1), parts={'U1': 2.0}, cooling=20)
    even = 2.0 / (2 * 20 * 1e-6 * size[0] * size[1])
    assert h.watts == pytest.approx(2.0) and h.most == pytest.approx(even, rel=0.05)
    assert float(np.nanmean(h.rise)) == pytest.approx(even, rel=0.02)
    # the same heat in one corner: hotter there, and the heat to the air still adds up
    text = board(fp('U1', 'P:U', 3, 3, pad('1', 'GND', 0, 0, 3, 3)), whole, size=size)
    c = heat(Copper(parse(text)), outline, (1, 1), parts={'U1': 2.0}, cooling=20)
    assert c.most > 1.5 * even and math.dist(c.where, (X0 + 3, Y0 + 3)) < 3
    assert float(np.nanmean(c.rise)) == pytest.approx(even, rel=0.02)
    assert c.at(box(X0 + 2, Y0 + 2, X0 + 4, Y0 + 4)) == pytest.approx(c.most)


# ------------------------------------------------------------------ the rule and the command
NETS = '[intent.nets.VBAT]\nkind = "power"\ncurrent_a = 40\nbranch_a = 0.5\n'
CASE = ('[[intent.load_cases]]\nname = "full load"\npaths = [{net = "VBAT", amps = 20, '
        'from = ["J1"], to = ["U?"]}]\n')


def two_layers(vias):
    return board(fp('J1', 'P:J', 2, 10, pad('1', 'VBAT', 0, 0, 0.6, 4)),
                 fp('U1', 'P:U', 32, 10, pad('1', 'VBAT', 0, 0, 0.6, 4, layer='B.Cu'), side='bot'),
                 zone('VBAT', 'F.Cu', box(1.7, 8, 20, 12)),
                 zone('VBAT', 'B.Cu', box(13, 8, 32.3, 12)),
                 *[via((14 + k % 5, 8.6 + 0.7 * (k // 5)), 'VBAT') for k in range(vias)],
                 size=(40, 25))


def test_load_cases_rule(tmp_path):
    ctx = context(tmp_path / 'none', two_layers(3), intent=NETS)
    with pytest.raises(checks.Skip):
        checks.load_cases(ctx)
    row = next(c for c in rules.check(ctx=ctx, stage='routing').coverage
               if c['checker'] == 'load_cases')
    assert row['status'] == 'skipped' and 'thermal' not in row
    assert [f[0] for f in checks.power_widths(ctx) if 'nothing measures the pours' in f[1]] == [
        'warning']
    few = context(tmp_path / 'few', two_layers(3), intent=NETS + CASE)
    assert has(checks.power_widths(few), 'the pours are solved for full load')
    found = checks.load_cases(few)
    assert [f[0] for f in found] == ['info', 'warning'], found
    assert has(found, 'full load: VBAT 20 A:') and has(found, '3 vias above the 1.0 A')
    many = NETS + CASE + '[intent.routing]\nvia_current_a = 2\n'
    assert [f[0] for f in checks.load_cases(context(tmp_path / 'many', two_layers(25),
                                                    intent=many))] == ['info']
    cut = checks.load_cases(context(tmp_path / 'cut', two_layers(0), intent=NETS + CASE))
    assert [f[0] for f in cut] == ['error'] and has(cut, 'no copper joins U1 to J1')


def test_load_cases_temperature(tmp_path):
    warm = CASE.replace('paths', 'watts = {U1 = 3}\npaths')
    for limit, level in ((1000, 'info'), (60, 'error')):
        text = (f'{NETS}[intent.thermal]\ncooling_w_m2k = 15\nair_c = 40\n'
                f'max_board_c = {limit}\n{warm}')
        found = checks.load_cases(context(tmp_path / str(limit), two_layers(25), intent=text))
        said = [f for f in found if 'the board reaches' in f[1]]
        assert [f[0] for f in said] == [level] and 'under U1' in said[0][1], found
    burst = text.replace('name = "full load"', 'name = "full load"\nsteady = false')
    assert not has(checks.load_cases(context(tmp_path / 'burst', two_layers(25), intent=burst)),
                   'the board reaches')


def thermal_rows(report):
    return next(c for c in report['coverage'] if c['checker'] == 'load_cases')['thermal']


@pytest.mark.parametrize('peak, limit, expected, note', [
    (72, 80, 8, '8 °C remaining'),
    (80, 80, 0, '0 °C remaining'),
    (80.1, 80, -0.1, '0.1 °C over'),
    (72, None, None, 'no board temperature limit'),
])
def test_thermal_margin(tmp_path, monkeypatch, peak, limit, expected, note):
    config = NETS + '[intent.thermal]\nair_c = 30\ncooling_w_m2k = 15\n'
    if limit is not None:
        config += f'max_board_c = {limit}\n'
    ctx = context(tmp_path, two_layers(25), intent=config + CASE)
    calls = []

    def temperature(*args):
        calls.append(1)
        return power.Heat(np.array([[peak - 30]]), X0 + 2, Y0 + 3, 1, 2)

    monkeypatch.setattr(power, 'heat', temperature)
    report = rules.check(ctx=ctx, stage='routing')
    row, = thermal_rows(report.as_dict())
    assert row['case'] == 'full load' and row['status'] == 'estimated'
    assert (row['air_c'], row['cooling_w_m2k']) == (30, 15)
    assert row['peak_c'] == peak and row['peak_mm'] == [2, 3]
    assert row['max_board_c'] == limit
    assert row['margin_c'] == (None if expected is None else pytest.approx(expected))
    assert note in report.text()
    errors = [f for f in report.findings if f.rule == 'R3' and f.severity == 'error'
              and 'the board reaches' in f.message]
    assert len(errors) == int(expected is not None and expected < 0)
    gates.record(ctx.p, report)
    cached = gates.cached(ctx.p, ['routing'])
    assert thermal_rows(cached.as_dict()) == [row] and note in cached.text()
    assert calls == [1]


def test_thermal_unavailable(tmp_path):
    cooling = '[intent.thermal]\ncooling_w_m2k = 15\nmax_board_c = 80\n'
    for folder, vias, reason in [('cut', 0, 'no copper joins'), ('cooling', 25, 'cooling_w_m2k'),
                                 ('outline', 25, 'no closed board outline')]:
        config = NETS + ('' if folder == 'cooling' else cooling) + CASE
        ctx = context(tmp_path / folder, two_layers(vias), intent=config)
        if folder == 'outline':
            ctx.outline = None
        report = rules.check(ctx=ctx, stage='routing')
        row, = thermal_rows(report.as_dict())
        assert row['status'] == 'unavailable' and reason in row['reason']
        assert row['margin_c'] is None and row['peak_c'] is None and reason in report.text()


def test_review_thermal_cases(tmp_path, capsys, monkeypatch):
    # A synthetic board with no schematic. Keep the CLI test independent of KiCad.
    monkeypatch.setattr(checks.Context, 'drc', {})
    burst = CASE.replace('full load', 'pulse') + 'steady = false\n'
    missing = CASE.replace('full load', 'unresolved').replace('U?', 'U99')
    config = NETS + '[intent.thermal]\ncooling_w_m2k = 15\nmax_board_c = 150\n'
    ctx = context(tmp_path, two_layers(25), intent=config + CASE + burst + missing)
    args = ['review', ctx.p.root, '--through', 'routing']
    assert cli.main([*args, '--json']) == 1
    data = json.loads(capsys.readouterr().out)
    full, pulse = thermal_rows(data['check'])
    assert full['margin_c'] == 150 - full['peak_c']
    assert pulse['case'] == 'pulse' and pulse['status'] == 'inapplicable'
    assert pulse['margin_c'] is None and 'burst' in pulse['reason']
    assert any(c['status'] == 'missing' and 'unresolved' in c['reason']
               for c in data['check']['coverage'] if c['rule'] == 'R3')
    assert any('pulse: VBAT' in f['message'] for f in data['check']['findings'])
    assert cli.main(args) == 1
    text = capsys.readouterr().out
    assert 'steady-state board' in text and '150 °C' in text and pulse['reason'] in text


def test_heat_in_a_part_without_pads_is_told(tmp_path):
    text = two_layers(25).rstrip()[:-1] + fp('H1', 'P:H', 5, 20) + ')'
    ctx = context(tmp_path, text, intent=NETS + '[intent.thermal]\ncooling_w_m2k = 15\n'
                  + CASE.replace('paths', 'watts = {H1 = 1}\npaths'))
    found = checks.load_cases(ctx)
    assert ('error', 'full load: no temperature: H1 has no copper pads on the board', '') in found
    assert has(found, 'full load: VBAT 20 A:')


def test_a_case_with_a_part_missing_is_not_solved(tmp_path):
    ctx = context(tmp_path, two_layers(3), intent=NETS + CASE.replace('"U?"', '"U1", "Q*"'))
    assert ctx.placement.load_cases == ()
    assert any('Q*' in r and 'missing' in r for r in ctx.intent.incomplete('R3'))


def test_the_command(tmp_path, capsys):
    text = NETS + '[intent.thermal]\ncooling_w_m2k = 15\n' + CASE
    context(tmp_path, two_layers(25), intent=text)
    root = str(tmp_path / 'p')
    assert cli.main(['pcb', 'power', root, '--json', '-o', str(tmp_path / 'out')]) == 0
    case = json.loads(capsys.readouterr().out)['cases'][0]
    assert case['paths'][0]['net'] == 'VBAT' and len(case['paths'][0]['busiest_vias']) == 5
    assert case['heat']['max_c'] > 25 and (tmp_path / 'out' / 'full-load.png').stat().st_size > 5000
    with pytest.raises(SystemExit, match="no load case 'stall': there are 'full load'"):
        cli.main(['pcb', 'power', root, '--case', 'stall'])


def test_four_layers_take_their_weights():
    planes = [zone('VBAT', la, box(1.7, 8, 32.3, 12)) for la in ('F.Cu', 'In1.Cu')]
    rows = [via((u, 8.5 + k), 'VBAT') for u in (2.6, 31.4) for k in range(4)]
    f = grid(*ends(), *planes, *rows, oz=(2, 1, 1, 2), layers=FOUR).solve(12, ['J1'], ['U1'])
    outer, inner = f.peak['F.Cu'][0], f.peak['In1.Cu'][0]
    assert outer > inner and f.drop < 12 * R60 * 30 / 4 / 2
