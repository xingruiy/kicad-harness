"""The placement checks (rules L2 - L8) on small board files written here: no KiCad needed."""
import pytest
from boards import region

from kicad_harness import project
from kicad_harness.rules import checks

X0, Y0 = 100.0, 50.0            # the outline's top-left corner on the page: (u, v) = (0, 0)


def fp(ref, fpid, u, v, rot=0, side='top', crt=(1.0, 0.5), attrs='smd', pads=(),
       ref_layer=None, hide=False, size=1.0, thick=0.15, locked=False):
    """A footprint at board (u, v): a courtyard rectangle of half-size crt, pads (num, net,
    x, y, w, h) in its own frame."""
    b = 'B' if side == 'bot' else 'F'
    w, h = crt
    rows = [f'\t(footprint "{fpid}"', '\t\t(locked yes)' if locked else '',
            f'\t\t(layer "{b}.Cu")', f'\t\t(at {X0 + u} {Y0 + v} {rot})',
            f'\t\t(property "Reference" "{ref}" (at 0 -1 0) (layer "{ref_layer or b + ".SilkS"}")'
            + (' (hide yes)' if hide else '')
            + f' (effects (font (size {size} {size}) (thickness {thick}))))',
            f'\t\t(attr {attrs})',
            f'\t\t(fp_rect (start {-w} {-h}) (end {w} {h}) (layer "{b}.CrtYd"))']
    for num, net, x, y, pw, ph in pads:
        rows.append(f'\t\t(pad "{num}" smd rect (at {x} {y}) (size {pw} {ph}) '
                    f'(layers "{b}.Cu") (net "{net}"))')
    return '\n'.join(r for r in rows if r) + '\n\t)\n'


def board(*items, size=(40, 25), texts=()):
    out = ['(kicad_pcb\n\t(version 20250114)\n',
           f'\t(gr_rect (start {X0} {Y0}) (end {X0 + size[0]} {Y0 + size[1]}) '
           '(layer "Edge.Cuts"))\n']
    for t, layer in texts:
        out.append(f'\t(gr_text "{t}" (at {X0 + 5} {Y0 + 20} 0) (layer "{layer}") '
                   '(effects (font (size 1 1) (thickness 0.15))))\n')
    return ''.join(out) + ''.join(items) + ')\n'


def hole(u, v, d=3.2):
    return (f'\t(gr_circle (center {X0 + u} {Y0 + v}) (end {X0 + u + d / 2} {Y0 + v}) '
            '(layer "Edge.Cuts"))\n')


def context(tmp_path, text, intent='', **cfg):
    """A Context on project p/ with the board `text` and the [intent] tables given."""
    project.init(tmp_path / 'p', 'p')
    root = tmp_path / 'p'
    (root / 'p.kicad_pcb').write_text(text)
    with open(root / project.CONFIG, 'a') as f:
        f.write(intent)
    ctx = checks.Context(project.load(root))
    for k, v in cfg.items():
        setattr(ctx.cfg.fab, k, v)
    ctx.__dict__['rails'] = set()
    ctx.__dict__['drc'] = {}
    return ctx


def messages(found):
    return [m for _, m, _ in found]


def test_board_parts(tmp_path):
    ctx = context(tmp_path, board(
        fp('R1', 'Resistor_SMD:R_0603_1608Metric', 10, 10, rot=90),
        fp('C1', 'Capacitor_SMD:C_0603_1608Metric', 20, 10, side='bot', hide=True,
           locked=True),
        fp('FID1', 'Fiducial:Fiducial_1mm_Mask2mm', 3, 3, attrs='smd board_only')))
    parts = ctx.board_parts
    # turned 90 degrees: the courtyard's long side runs along v
    assert [round(x, 3) for x in parts['R1'].courtyard.bounds] == [109.5, 59.0, 110.5, 61.0]
    assert parts['R1'].side == 'top' and parts['C1'].side == 'bot'
    assert parts['R1'].ref_text == ('F.SilkS', 1.0, 0.15, False)
    assert parts['C1'].ref_text[3] and parts['C1'].locked and not parts['R1'].locked
    assert parts['FID1'].feature and not parts['R1'].feature


def test_clearances(tmp_path):
    pads = [('1', '/A', -0.5, 0, 0.6, 0.6), ('2', '/B', 0.5, 0, 0.6, 0.6)]
    ctx = context(tmp_path, board(
        fp('R1', 'Resistor_SMD:R_0603_1608Metric', 10, 0.9, pads=pads),    # 0.4 to the edge
        fp('J1', 'Connector:Conn', 0.5, 12),                                # at the edge: ok
        fp('R2', 'Resistor_SMD:R_0603_1608Metric', 10, 10),
        fp('R3', 'Resistor_SMD:R_0603_1608Metric', 12.1, 10),               # 0.1 from R2
        fp('U1', 'Package_SO:SOIC-8', 20, 10, crt=(2, 2)),
        fp('R4', 'Resistor_SMD:R_0603_1608Metric', 23.3, 10),               # 0.3 from U1
        fp('R5', 'Resistor_SMD:R_0603_1608Metric', 10, 20, rot=45),
        fp('R6', 'Resistor_SMD:R_0603_1608Metric', 33.5, 3.5),              # on the hole
        fp('C1', 'Capacitor_SMD:C_1206_3216Metric', 30, 20, crt=(2.3, 1.2)),
        hole(36.5, 3.5), hole(36.5, 21.5)))
    found = messages(checks.clearances(ctx))
    assert any(m.startswith('R1 courtyard 0.40 mm from the board edge') for m in found), found
    assert not any(m.startswith('J1') for m in found)
    assert 'R2 and R3 courtyards 0.10 mm apart, less than 0.25 mm (`gap_mm` / `ic_gap_mm`)' \
        in found
    assert any(m.startswith('R4 and U1 courtyards 0.30 mm apart, less than 0.5 mm')
               for m in found), found
    assert any(m.startswith('R5 turned 45 degrees') for m in found)
    # the M3 hole's washer: 3.5 mm from its centre
    assert any(m.startswith('R6 courtyard 2.00 mm from the centre of the 3.2 mm hole at '
                            '(36.50, 3.50), inside the 3.5 mm') for m in found), found
    assert any(m.startswith('C1 (C_1206_3216Metric) 2.6 mm from the hole at (36.5, 21.5)')
               for m in found), found
    sev = {m.split(' ')[0]: s for s, m, _ in checks.clearances(ctx)}
    assert sev['R1'] == sev['R6'] == 'error' and sev['R5'] == 'warning'


def test_clearances_take_the_declared_limits(tmp_path):
    """edge_mm, gap_mm, hole_keep_mm, overhang and rotated of [intent.placement]."""
    text = board(fp('R1', 'R:R', 10, 0.9), fp('R2', 'R:R', 10, 10), fp('R3', 'R:R', 12.1, 10),
                 fp('R5', 'R:R', 10, 20, rot=45), fp('R6', 'R:R', 33.5, 3.5),
                 fp('R7', 'R:R', 20, 0.3), hole(36.5, 3.5))
    limits = ('[intent.placement]\nedge_mm = 0.3\ngap_mm = 0.05\nrotated = ["R5"]\n'
              'overhang = ["R7"]\n')
    ctx = context(tmp_path, text, limits)
    assert messages(checks.clearances(ctx)) == [
        'R6 courtyard 2.00 mm from the centre of the 3.2 mm hole at (36.50, 3.50), inside '
        'the 3.5 mm its screw head and washer cover on the top (`hole_keep_mm` in '
        '[intent.placement]: the standoff or head used)']
    ctx = context(tmp_path / 'b', text, limits + 'hole_keep_mm = 1.9\n')
    assert checks.clearances(ctx) == []


def test_crystals(tmp_path):
    xin = [('1', '/XIN', -1, 0, 1, 1), ('2', 'GND', 1, 0, 1, 1)]
    ic = [('1', '/XIN', -2, 0, 0.5, 0.5), ('2', '+3V3', 2, 0, 0.5, 0.5)]
    ctx = context(tmp_path, board(fp('U1', 'Package_SO:SOIC-8', 10, 10, pads=ic),
                                  fp('Y1', 'Crystal:Crystal_SMD_3215', 15.25, 10, pads=xin)))
    assert messages(checks.crystals(ctx)) == [
        'Y1: 5.50 mm from U1 pad 1 (/XIN), more than 5 mm (move it to the clock pins, or set '
        'its max_distance_mm in intent.groups from the datasheet)']
    far = ('[[intent.groups]]\nname = "clock"\nanchor = "U1"\n'
           'members = [{ref = "Y1", max_distance_mm = 6.0}]\n')
    assert checks.crystals(context(tmp_path / 'far', board(
        fp('U1', 'Package_SO:SOIC-8', 10, 10, pads=ic),
        fp('Y1', 'Crystal:Crystal_SMD_3215', 15.25, 10, pads=xin)), far)) == []
    ctx = context(tmp_path / 'b', board(fp('U1', 'Package_SO:SOIC-8', 10, 10, pads=ic),
                                        fp('Y1', 'Crystal:C', 14, 10, side='bot', pads=xin)))
    assert messages(checks.crystals(ctx)) == [
        "Y1 on the bot, U1 it clocks on the top: a crystal sits on its IC's side"]
    with pytest.raises(checks.Skip):
        checks.crystals(context(tmp_path / 'c', board(fp('U1', 'P:Q', 10, 10, pads=ic))))


def test_noise_separation_and_zones(tmp_path):
    sw = [('1', '/Buck/SW', 0, 0, 1, 1)]
    xin = [('1', '/XIN', 0, 0, 1, 1)]
    parts = (fp('L1', 'Inductor_SMD:L_4x4', 10, 10, crt=(2.5, 2.5), pads=sw),
             fp('Y1', 'Crystal:C', 18, 10, pads=xin),
             fp('R7', 'R:R', 24, 10),
             fp('U5', 'Package_SO:SOIC-8', 30, 10, crt=(2, 2)),
             fp('R9', 'R:R', 33, 20))
    found = checks.noise_separation(context(tmp_path, board(*parts)))
    assert messages(found) == ["Y1 (a crystal) 4.5 mm from L1 (switch node /Buck/SW): keep "
                               "10 mm between them"]
    intent = ('[[intent.zones]]\nname = "sensor"\nkind = "analog"\nparts = ["U5", "R9"]\n'
              '[[intent.zones]]\nname = "buck"\nkind = "switching"\nparts = ["L1", "Y1", "R7"]\n'
              '[[intent.groups]]\nname = "clock"\nanchor = "Y1"\nmembers = ["L1"]\n')
    ctx = context(tmp_path / 'z', board(*parts, region('sensor', 26, 0, 40, 15),
                                        region('buck', 0, 0, 26, 25)), intent)
    found = messages(checks.noise_separation(ctx))
    assert found == [                # Y1 and L1: one group, exempt; Y1 quiet, not noisy
        "U5 (analog zone 'sensor') 3.0 mm from R7 (switching zone 'buck'): keep 10 mm "
        'between them',
        "Y1 (a crystal) 4.0 mm from R7 (switching zone 'buck'): keep 10 mm between them"]
    assert messages(checks.zones(ctx)) == ["R9 lies outside its zone 'sensor'"]
    ctx = context(tmp_path / 'two', board(*parts, region('sensor', 26, 0, 40, 15),
                                          region('buck', 0, 0, 10, 25),
                                          region('buck', 12, 0, 26, 25)),
                  intent.replace(', "R9"', ''))
    found = messages(checks.zones(ctx))
    assert found[0] == '1 parts in no zone of intent.zones: R9'
    assert found[1].startswith("zone 'buck' is 2 separate areas")
    with pytest.raises(checks.Skip):
        checks.zones(context(tmp_path / 'none', board(*parts)))


def test_bottom_side(tmp_path):
    ctx = context(tmp_path, board(
        fp('J1', 'Connector_PinHeader_2.54mm:PinHeader_1x03', 5, 10, side='bot',
           attrs='through_hole'),
        fp('C1', 'Capacitor_SMD:C_1206_3216Metric', 15, 10, side='bot'),
        fp('C2', 'Capacitor_SMD:C_0603_1608Metric', 20, 10, side='bot'),
        fp('D1', 'LED_SMD:LED_0603_1608Metric', 25, 10, side='bot'),
        fp('SW1', 'Button_Switch_SMD:SW_SPST', 30, 10, side='bot'),
        fp('R1', 'Resistor_THT:R_Axial', 25, 20, side='bot', attrs='through_hole'),
        fp('U2', 'Package_BGA:BGA-100', 35, 20, side='bot'),
        fp('U1', 'Package_SO:SOIC-8', 15, 20, crt=(2, 2))))
    found = checks.bottom_side(ctx)
    assert [(s, m.split(':')[0]) for s, m, _ in found] == [
        ('warning', 'C1 (C_1206_3216Metric) on the bottom'),
        ('error', 'R1 (R_Axial) on the bottom is a through-hole part'),
        ('error', 'U2 (BGA-100) on the bottom is a BGA'),
        ('warning', '7 parts on the bottom (C1 C2 D1 J1 R1 SW1 U2) with the top 2% full')]
    with pytest.raises(checks.Skip):
        checks.bottom_side(context(tmp_path / 'b', board(fp('R1', 'R:R', 5, 5))))


def test_bottom_side_agreed_or_soldered_by_hand(tmp_path):
    """Parts of intent.placement.bottom are agreed; one the house doesn't place meets no
    reflow oven and costs no assembly pass."""
    text = board(fp('C1', 'Capacitor_SMD:CP_Elec_6.3x7.7', 10, 10, side='bot'),
                 fp('Q1', 'Package_TO_SOT_THT:TO-220-3', 25, 10, side='bot', attrs='through_hole'))

    def found(name, intent='', **fab):
        ctx = context(tmp_path / name, text, intent)
        for k, v in fab.items():
            setattr(ctx.cfg.fab, k, v)
        return [(s, r) for s, _, r in checks.bottom_side(ctx)], ctx
    both = '[intent.placement]\nbottom = ["C1", "Q1"]\n'
    assert found('asks')[0] == [('error', 'C1'), ('error', 'Q1'), ('warning', '')]
    assert found('agreed', both)[0] == [('info', '')]
    assert found('one', '[intent.placement]\nbottom = ["Q1"]\n')[0] == [
        ('error', 'C1'), ('warning', '')]
    assert found('hand', assembly=False)[0] == [('info', '')]
    assert found('partly', exclude=['Q1'])[0] == [('error', 'C1'), ('warning', '')]
    _, ctx = found('gone', '[intent.placement]\nbottom = ["C1", "C7"]\n')
    assert any('C7 (intent.placement.bottom) is missing' in r for r in ctx.intent.incomplete('L6'))


def test_thermal(tmp_path):
    text = board(fp('Q1', 'Package_TO_SOT_SMD:TO-252', 10, 10, crt=(3, 3)),
                 fp('C9', 'Capacitor_SMD:CP_Elec_6.3x5.8', 18, 10, crt=(3.5, 3.5)),
                 fp('U7', 'Package_SO:SOIC-8', 30, 20, crt=(2, 2)))
    intent = '[intent.thermal]\nhot = ["Q1"]\nsensitive = ["U7"]\n'
    assert messages(checks.thermal(context(tmp_path, text, intent))) == [
        'C9 (an electrolytic) 1.5 mm from hot Q1: keep 10 mm, or move it upstream of the '
        'airflow']
    ctx = context(tmp_path / 'b', text)
    with pytest.raises(checks.Skip):
        checks.thermal(ctx)
    assert 'no intent.thermal.hot' in ctx.intent.incomplete('L7')[0]     # skipped, not passed


def test_test_points(tmp_path):
    tp = [('1', 'GND', 0, 0, 1.5, 1.5)]
    ctx = context(tmp_path, board(
        fp('U1', 'P:Q', 10, 10, pads=[('1', '+3V3', 0, 0, 1, 1), ('2', 'GND', 1, 0, 1, 1)]),
        fp('TP1', 'TestPoint:TestPoint_Pad_D1.5mm', 20, 10, pads=tp),
        fp('TP2', 'TestPoint:TestPoint_Pad_D1.5mm', 21, 10, pads=tp)))
    ctx.__dict__['rails'] = {'+3V3', 'GND', '+5V'}         # +5V: not on this board
    assert messages(checks.test_points(ctx)) == [
        'no test point on +3V3: every rail and ground gets one',
        'test points TP1 and TP2 1.00 mm apart, less than 1.27 mm (2.54 mm preferred)']
    ctx.__dict__['rails'] = set()
    with pytest.raises(checks.Skip):
        checks.test_points(ctx)


def test_fiducials(tmp_path):
    fid = 'Fiducial:Fiducial_1mm_Mask2mm'
    parts = [fp('R1', 'R:R', 10, 10), fp('R2', 'R:R', 10, 10, side='bot')]
    ctx = context(tmp_path, board(*parts, fp('FID1', fid, 3, 3), fp('FID2', fid, 20, 3),
                                  fp('FID3', fid, 37, 3), fp('FID4', fid, 3, 3, side='bot')))
    assert messages(checks.fiducials(ctx)) == [
        "the fiducials on the top stand in a line: the machine cannot find the board's "
        'rotation from them',
        '1 fiducials on the bot, which has parts: 3, not in a line (Fiducial footprints), or '
        'the house puts them on the panel rails (ask)']
    ctx = context(tmp_path / 'b', board(*parts), assembly=False)
    with pytest.raises(checks.Skip):
        checks.fiducials(ctx)


def test_silkscreen(tmp_path):
    parts = [fp('R1', 'R:R', 10, 10), fp('R2', 'R:R', 15, 10, hide=True),
             fp('R3', 'R:R', 20, 10, size=0.6), fp('H1', 'MountingHole:MountingHole_3.2mm',
                                                   30, 10, hide=True)]
    found = messages(checks.silkscreen(context(tmp_path, board(*parts))))
    assert found == ['1 parts show no reference on the silkscreen: R2',
                     'references under 0.8 mm high or 0.15 mm thick: R3',
                     'no board name and revision on the silkscreen: a text such as '
                     '"<board> rev A 2026-12" (or ${REVISION}) in an open area']
    for name in ('demo rev B', 'demo REV-2 2026-12', 'demo v1.2', 'demo ${REVISION}'):
        ctx = context(tmp_path / name.replace('$', ''), board(
            texts=[(name, 'F.SilkS')]))
        assert messages(checks.silkscreen(ctx)) == [], name
    ctx = context(tmp_path / 'c', board(texts=[('3V3 supply', 'F.SilkS'),
                                               ('rev A', 'User.Comments')]))
    assert messages(checks.silkscreen(ctx))[-1].startswith('no board name and revision')


def test_switch_node_names():
    for name in ('SW', 'SW_A', 'SW_1', 'BUCK_SW', 'BUCK_SW2', 'VSW', 'LX', 'LX2', 'PH_A',
                 'PHASE', 'PHASE_B', 'PHASEA', 'sw'):
        assert checks.SWITCH_NODE.match(name), name
    for name in ('SWDIO', 'SWCLK', 'PHOTO', 'LXX', 'SWITCH_IN', 'SW1', 'PH0', 'BTN_SWITCH'):
        assert not checks.SWITCH_NODE.match(name), name
