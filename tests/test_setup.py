"""Board setup (ctx.place() of `kh build`, and `kh pcb necks`): stack-up, constraints, net
classes and neck-downs before the first track.  No KiCad needed: it is all text and JSON."""
import json

import pytest
from boards import edit_board, write_board

from kicad_harness import cli, houses
from kicad_harness.pcb import setup, spec
from kicad_harness.rules import checks

BOARD = '''(kicad_pcb
\t(version 20260206)
\t(generator "pcbnew")
\t(general
\t\t(thickness 1.6)
\t)
\t(paper "A4")
\t(layers
\t\t(0 "F.Cu" signal)
\t\t(4 "In1.Cu" signal)
\t\t(6 "In2.Cu" signal)
\t\t(2 "B.Cu" signal)
\t\t(5 "F.SilkS" user "F.Silkscreen")
\t\t(25 "Edge.Cuts" user)
\t)
\t(setup
\t\t(pad_to_mask_clearance 0)
\t)
\t(net 0 "")
)
'''


def project(tmp_path, classes=None, rules=None):
    """A placed board (4 copper layers), its project file and a spec placing onto it."""
    (tmp_path / 'b.kicad_pcb').write_text(BOARD)
    (tmp_path / 'b.kicad_pro').write_text(json.dumps({
        'board': {'design_settings': {'rules': rules or {'min_clearance': 0.0,
                                                         'allow_blind_buried_vias': False}}},
        'net_settings': {'classes': classes or [{'name': 'Default', 'clearance': 0.2,
                                                 'track_width': 0.2, 'via_diameter': 0.6,
                                                 'via_drill': 0.3}],
                         'netclass_patterns': []}}))
    return tmp_path / 'b.kicad_pcb', tmp_path / 'b.kicad_pro'


def onto(tmp_path, **kw):
    s = spec.Placement(project='.', onto='b.kicad_pcb', **kw)
    s._base = str(tmp_path)
    return s


SETUP = dict(stackup={'copper': [1, 0.5, 0.5, 1], 'thickness': 1.6},
             rules={'min_track_width': 0.15, 'min_via_annular_width': 0.1},
             netclasses=[{'name': 'Default', 'clearance': 0.2, 'track_width': 0.2},
                         {'name': 'Power', 'track_width': 1.0, 'nets': ['+12V']}])


def test_copper_layer_count(tmp_path):
    pcb, _ = project(tmp_path)
    assert setup.copper_layer_count(str(pcb)) == 4
    made = write_board(tmp_path / 'made.kicad_pcb', (20, 10), layers=6)   # the tests' own boards
    assert setup.copper_layer_count(made) == 6
    with edit_board(made):
        pass
    assert setup.copper_layer_count(made) == 6


def test_setup_writes_stackup_rules_netclasses_and_passes_the_gate(tmp_path):
    pcb, pro = project(tmp_path)
    assert len(checks.gate_setup(str(pcb))) == 2              # no stack-up, only Default
    r = setup.setup(onto(tmp_path, **SETUP))
    assert r.output == str(pcb) and len(r.log) == 4
    assert r.log[1].startswith('house limits (jlcpcb, 4 layers, 1 oz)')
    t = pcb.read_text()
    assert t.count('(stackup') == 1 and '(thickness 0.035)' in t and '(thickness 0.0175)' in t
    d = json.loads(pro.read_text())
    rules = d['board']['design_settings']['rules']
    assert rules['min_track_width'] == 0.15                    # the spec's, above the house's
    assert rules['min_clearance'] == 0.09                      # raised from 0
    assert rules['min_through_hole_diameter'] == 0.15 and rules['allow_blind_buried_vias'] is False
    assert {c['name'] for c in d['net_settings']['classes']} == {'Default', 'Power'}
    assert checks.gate_setup(str(pcb), houses.profile('jlcpcb')) == []
    setup.setup(onto(tmp_path, **SETUP))                       # again: replaced, not added
    assert pcb.read_text().count('(stackup') == 1


def test_dry_run_writes_nothing(tmp_path):
    pcb, pro = project(tmp_path)
    before = pcb.read_text(), pro.read_text()
    r = setup.setup(onto(tmp_path, **SETUP), save=False)
    assert r.output is None and len(r.log) == 4
    assert (pcb.read_text(), pro.read_text()) == before


def test_nothing_to_write_or_no_board(tmp_path):
    project(tmp_path)
    (tmp_path / 'kicad-harness.toml').write_text(
        '[project]\nname = "b"\nschema_version = 1\n[project.fab]\nhouse = "generic"\n')
    with pytest.raises(ValueError, match='no `stackup`.*generic no limits'):
        setup.setup(onto(tmp_path))
    (tmp_path / 'b.kicad_pcb').unlink()
    with pytest.raises(FileNotFoundError, match='no board yet'):
        setup.setup(onto(tmp_path, **SETUP))


def test_stackup_layers_must_match_the_board(tmp_path):
    pcb, _ = project(tmp_path)
    before = pcb.read_text()
    with pytest.raises(ValueError, match='lists 2 layers, the board has 4'):
        setup.setup(onto(tmp_path, stackup={'copper': [1, 1]}))
    assert pcb.read_text() == before
    with pytest.raises(ValueError, match='lists 2 layers'):       # a new board: at load
        spec.Placement(project='.', outline={'size': (10, 10)}, layers=4,
                       stackup={'copper': [1, 1]})


def test_netclasses_below_the_rules_are_refused():
    found = setup.netclass_conflicts(
        [spec.NetClass(name='Sig', track_width=0.1, via_diameter=0.45, via_drill=0.3)],
        {'min_track_width': 0.127, 'min_via_annular_width': 0.1, 'min_clearance': 0.1})
    assert len(found) == 2 and 'track width 0.1' in found[0] and 'annular ring' in found[1]
    assert setup.netclass_conflicts([{'name': 'X', 'track_width': None}],
                                    {'min_track_width': 0.2}) == []
    pair = spec.NetClass(name='Pair', diff_pair_width=0.1, diff_pair_gap=0.08)
    found = setup.netclass_conflicts([pair], {'min_track_width': 0.127, 'min_clearance': 0.1})
    assert ['diff pair width 0.1' in m or 'diff pair gap 0.08' in m for m in found] == [True] * 2
    # a project class carries KiCad's diff pair defaults whether it has pairs or not
    assert setup.netclass_conflicts([{'name': 'Power', 'diff_pair_width': 0.2}],
                                    {'min_track_width': 0.3}) == []
    with pytest.raises(ValueError, match='below `rules`'):
        spec.Placement(project='.', outline={'size': (10, 10)},
                       rules={'min_via_diameter': 0.5},
                       netclasses=[{'name': 'Default', 'via_diameter': 0.45}])
    with pytest.raises(ValueError, match='unknown constraints'):
        spec.Placement(project='.', outline={'size': (10, 10)}, rules={'min_width': 0.1})


def test_project_classes_below_the_new_rules_are_refused(tmp_path):
    """A class the spec doesn't name, already in the project, is checked too."""
    pcb, pro = project(tmp_path, classes=[{'name': 'Fine', 'track_width': 0.1}])
    before = pro.read_text()
    with pytest.raises(ValueError, match='net class Fine'):
        setup.setup(onto(tmp_path, rules={'min_track_width': 0.15}))
    assert pro.read_text() == before


def test_gate_reports_netclasses_below_the_constraints(tmp_path):
    pcb, _ = project(tmp_path, classes=[{'name': 'Default', 'track_width': 0.1}],
                     rules={'min_track_width': 0.15})
    found = checks.gate_setup(str(pcb))
    assert [s for s, *_ in found if s == 'error'] == ['error']


def test_setup_from_a_file_of_data(tmp_path):
    import yaml
    project(tmp_path)
    (tmp_path / 'placement.yaml').write_text(yaml.safe_dump(
        dict(project='.', onto='b.kicad_pcb', **SETUP)))
    out = setup.setup(spec.load(str(tmp_path / 'placement.yaml'))).as_dict()
    assert out['output'].endswith('b.kicad_pcb') and len(out['log']) == 4
    with pytest.raises(FileNotFoundError):
        spec.load(str(tmp_path / 'nope.yaml'))


# ------------------------------------------------------------------ the house's limits
def test_jlcpcb_limits_by_layers_and_copper():
    h = houses.profile('jlcpcb')
    four = h.board_limits(4, 1)
    assert four['min_track_width'] == four['min_clearance'] == 0.09
    assert four['min_through_hole_diameter'] == 0.15 and four['min_via_diameter'] == 0.25
    assert four['min_copper_edge_clearance'] == 0.2
    assert h.board_limits(4, 0.5)['min_track_width'] == 0.09     # lighter: the 1 oz row
    assert h.board_limits(4, 1.5)['min_track_width'] == 0.15     # between: the heavier row
    assert h.board_limits(2, 1)['min_track_width'] == 0.1
    assert h.board_limits(2, 3.5)['min_clearance'] == 0.25
    assert h.board_limits(1, 1)['min_through_hole_diameter'] == 0.3
    with pytest.raises(ValueError, match='up to 2 oz, not 3 oz'):
        h.board_limits(4, 3)
    with pytest.raises(ValueError, match='no 40-layer'):
        h.board_limits(40, 1)
    assert houses.profile('generic').board_limits(4, 1) == {}
    with pytest.raises(ValueError, match='unknown constraints'):
        houses.House(bom={}, cpl={}, limits=[{'layers': (1, 2), 'rules': {'min_width': 1}}])


def test_rules_below_the_house_are_refused(tmp_path):
    pcb, pro = project(tmp_path)
    before = pro.read_text()
    with pytest.raises(ValueError, match='min_clearance 0.05 mm is below 0.09'):
        setup.setup(onto(tmp_path, rules={'min_clearance': 0.05}))
    with pytest.raises(ValueError, match='up to 2 oz, not 3 oz'):     # not made at all
        setup.setup(onto(tmp_path, stackup={'copper': [3], 'thickness': 1.6}))
    assert pro.read_text() == before


def test_heavier_copper_raises_and_stricter_project_values_stay(tmp_path):
    pcb, pro = project(tmp_path, rules={'min_clearance': 0.2, 'min_track_width': 0.1})
    setup.setup(onto(tmp_path, stackup={'copper': [2, 1, 1, 2], 'thickness': 1.6}))
    rules = json.loads(pro.read_text())['board']['design_settings']['rules']
    assert rules['min_clearance'] == 0.2                       # stricter than 0.15: kept
    assert rules['min_track_width'] == 0.15                    # 2 oz multilayer
    assert setup.board_copper_oz(str(pcb)) == [2, 1, 1, 2]


def test_gate_reports_constraints_below_the_house(tmp_path):
    pcb, _ = project(tmp_path, rules={'min_clearance': 0.05, 'min_track_width': 0.2})
    found = [m for s, m, _ in checks.gate_setup(str(pcb), houses.profile('jlcpcb'))
             if s == 'error']
    assert len(found) == 1 and 'min_clearance 0.05 (< 0.09)' in found[0] \
        and 'min_via_diameter unset' in found[0] and 'min_track_width' not in found[0]
    assert not [s for s, *_ in checks.gate_setup(str(pcb), houses.profile('generic'))
                if s == 'error']


# ------------------------------------------------------------------ neck-downs
def footprint(ref, at, pads, courtyard=True):
    """A placed footprint at (u, v, rot); pads: (number, (x, y), (w, h), net, kind), on
    F.Cu, each at the footprint's angle (as KiCad writes them)."""
    crt = ('\t\t(fp_rect (start -2 -2) (end 2 2) (stroke (width 0.05) (type solid)) '
           '(fill no) (layer "F.CrtYd"))\n') if courtyard else ''
    body = ''
    for n, (x, y), (w, h), net, kind in pads:
        if kind == 'thru_hole':
            body += (f'\t\t(pad "{n}" thru_hole circle (at {x} {y} {at[2]}) (size {w} {h}) '
                     f'(drill 1) (layers "*.Cu" "*.Mask") (net 1 "{net}"))\n')
        else:
            body += (f'\t\t(pad "{n}" smd {kind} (at {x} {y} {at[2]}) (size {w} {h}) '
                     f'(layers "F.Cu" "F.Mask" "F.Paste") (roundrect_rratio 0.25) '
                     f'(net "{net}"))\n')
    return (f'\t(footprint "x:{ref}" (layer "F.Cu") (at {at[0]} {at[1]} {at[2]})\n'
            f'\t\t(property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))\n'
            f'{crt}{body}\t)\n')


PARTS = (
    # a fine-pitch IC turned 90 degrees: 0.25 mm pins at 0.5 mm, 0.2 mm from its pad
    footprint('U1', (50, 50, 90), [('1', (-1.45, -0.25), (0.8, 0.25), 'PWR', 'rect'),
                                   ('2', (-1.45, 0.25), (0.8, 0.25), 'SIG', 'rect'),
                                   ('5', (0, 0), (1.7, 1.7), 'GND', 'rect')])
    # an 0402: its pads narrower than the class track, 0.48 mm apart
    + footprint('C1', (60, 50, 0), [('1', (-0.51, 0), (0.54, 0.64), 'PWR', 'roundrect'),
                                    ('2', (0.51, 0), (0.54, 0.64), 'GND', 'roundrect')])
    # a through-hole pin wider than the track (the older (net N "name") form)
    + footprint('J1', (70, 50, 0), [('1', (0, 0), (1.7, 1.7), 'PWR', 'thru_hole')])
    # no courtyard: no rule can find it
    + footprint('R9', (80, 50, 0), [('1', (0, 0), (0.5, 0.5), 'PWR', 'rect')],
                courtyard=False))

NECKS = dict(stackup={'copper': [1], 'thickness': 1.6},
             rules={'min_track_width': 0.15},
             netclasses=[{'name': 'Default', 'clearance': 0.15, 'track_width': 0.2},
                         {'name': 'Power', 'clearance': 0.3, 'track_width': 1.0,
                          'nets': ['PWR']}])


def parted(tmp_path, **kw):
    pcb, pro = project(tmp_path, **kw)
    pcb.write_text(BOARD[:BOARD.rindex(')')] + PARTS + ')\n')
    return pcb, pro


def test_board_pads_in_board_mm(tmp_path):
    pcb, _ = parted(tmp_path)
    pads = setup.board_pads(str(pcb))
    assert sorted(pads) == ['C1', 'J1', 'R9', 'U1'] and pads['R9'][0] is False
    p1 = pads['U1'][1][0]
    # (-1.45, -0.25) turned 90 degrees on screen (v down): (u, v) -> (v, -u)
    assert (round(p1.shape.centroid.x, 6), round(p1.shape.centroid.y, 6)) == (49.75, 51.45)
    minx, miny, maxx, maxy = p1.shape.bounds                  # 0.8 long, now along v
    assert (round(maxx - minx, 6), round(maxy - miny, 6), p1.narrow) == (0.25, 0.8, 0.25)
    assert pads['J1'][1][0].layers == {setup.CU_ALL} and pads['J1'][1][0].net == 'PWR'


def test_necks_at_narrow_pads_and_tight_gaps(tmp_path):
    pcb, pro = parted(tmp_path)
    d = setup.merge_netclasses(json.loads(pro.read_text()),
                               spec.Placement(project='.', onto='b', **NECKS).netclasses)
    found, notes = setup.necks(str(pcb), d, {'min_track_width': 0.15, 'min_clearance': 0.1})
    assert [n.as_dict() for n in found] == [
        dict(net='PWR', refs=['C1'], width=0.54, clearance=None),      # 0.48 mm gap fits
        dict(net='PWR', refs=['U1'], width=0.25, clearance=0.2)]
    assert notes == ['R9: no courtyard, so no neck-down for PWR there (a rule finds the '
                     'part by its courtyard)']
    assert found[1].rule() == (
        '(rule "neck PWR at U1: track 0.25 mm, clearance 0.2 mm"\n'
        '\t(condition "A.NetName == \'PWR\' && A.Type != \'Zone\' && '
        'A.intersectsCourtyard(\'U1\')")\n'
        '\t(constraint track_width (min 0.15mm) (opt 0.25mm))\n'
        '\t(constraint clearance (min 0.2mm)))\n')
    # never below the board's minimum: a 0.25 mm pin under a 0.3 mm minimum keeps 0.3
    found, _ = setup.necks(str(pcb), d, {'min_track_width': 0.3, 'min_clearance': 0.25})
    assert [(n.refs, n.width, n.clearance) for n in found] == [(['C1'], 0.54, None),
                                                               (['U1'], 0.3, 0.25)]


def test_parts_with_the_same_neck_share_a_rule():
    n = setup.Neck('GND', ['U1', 'U2'], 0.3, None, 0.1)
    assert "(A.intersectsCourtyard('U1') || A.intersectsCourtyard('U2'))" in n.rule()
    assert 'Zone' not in n.rule()                   # a track width means nothing to a zone
    # a clearance neck leaves the net's pours out: they cross the courtyard as well
    c = setup.Neck('GND', ['U1', 'U2'], None, 0.2, 0.1)
    assert ("A.NetName == 'GND' && A.Type != 'Zone' && (A.intersectsCourtyard('U1') || "
            "A.intersectsCourtyard('U2'))") in c.rule()
    many = setup.Neck('GND', [f'C{k}' for k in range(1, 9)], 0.5, None)
    assert many.title() == 'neck GND at C1, C2, C3, C4, C5, C6 and 2 more: track 0.5 mm'


def test_setup_writes_necks_before_the_hand_written_rules(tmp_path):
    pcb, pro = parted(tmp_path)
    dru = tmp_path / 'b.kicad_dru'
    mine = '# my own\n(rule "mine"\n\t(condition "A.NetName == \'SIG\'")\n' \
           '\t(constraint clearance (min 0.5mm)))\n'
    dru.write_text('(version 1)\n\n' + mine)
    setup.set_netclasses(str(pro), onto(tmp_path, **NECKS).netclasses)   # classes alone
    assert [s for s, m, _ in checks.gate_setup(str(pcb)) if 'neck-downs missing' in m] \
        == ['warning']
    r = setup.setup(onto(tmp_path, **NECKS))
    assert r.log[-2].startswith('NOTE: R9: no courtyard')
    assert r.log[-1] == ('neck-downs (b.kicad_dru): PWR at C1: track 0.54 mm; PWR at U1: '
                         'track 0.25 mm, clearance 0.2 mm')
    text = dru.read_text()
    assert text.startswith('(version 1)\n\n' + setup.DRU_BEGIN + '\n')
    assert text.endswith(setup.DRU_END + '\n\n' + mine)         # theirs after: it wins
    assert checks.gate_setup(str(pcb), houses.profile('jlcpcb')) == []
    r = setup.setup(onto(tmp_path, **NECKS))                    # again: the same file
    assert dru.read_text() == text and '(b.kicad_dru, unchanged)' in r.log[-1]
    # a wider pitch class: no neck needed any more, the hand rule stays
    calm = dict(NECKS, netclasses=[{'name': 'Default', 'clearance': 0.15, 'track_width': 0.2},
                                   {'name': 'Power', 'clearance': 0.2, 'track_width': 0.25,
                                    'nets': ['PWR']}])
    r = setup.setup(onto(tmp_path, **calm))
    assert r.log[-1] == 'neck-downs: none needed any more, taken out of b.kicad_dru'
    assert dru.read_text() == '(version 1)\n\n' + mine
    assert checks.gate_setup(str(pcb), houses.profile('jlcpcb')) == []


def test_setup_makes_the_rules_file_only_when_needed(tmp_path):
    pcb, _ = parted(tmp_path)
    dru = tmp_path / 'b.kicad_dru'
    setup.setup(onto(tmp_path, **NECKS), save=False)           # dry run: nothing written
    assert not dru.exists()
    setup.setup(onto(tmp_path, **NECKS))
    assert dru.read_text().startswith('(version 1)\n\n' + setup.DRU_BEGIN)
    dru.unlink()
    pcb, _ = project(tmp_path)                                  # no parts: no file
    setup.setup(onto(tmp_path, **NECKS))
    assert not dru.exists()


def test_gate_reports_necks_out_of_date(tmp_path):
    pcb, _ = parted(tmp_path)
    setup.setup(onto(tmp_path, **NECKS))
    text = pcb.read_text().replace('(size 0.54 0.64)', '(size 0.4 0.5)')   # 0402 -> 0201
    pcb.write_text(text)
    found = [m for s, m, _ in checks.gate_setup(str(pcb)) if 'neck' in m]
    assert len(found) == 1 and found[0].startswith('neck-downs out of date') \
        and 'PWR at C1: track 0.4 mm' in found[0]


def test_cli_necks_writes_only_the_rules_file(tmp_path, capsys):
    """`kh pcb necks BOARD`: no spec, the project file's own classes; the board and the
    project file stay as they are."""
    pcb, pro = parted(tmp_path)
    setup.set_netclasses(str(pro), onto(tmp_path, **NECKS).netclasses)   # set in KiCad
    board, project_file = pcb.read_text(), pro.read_text()
    dru = tmp_path / 'b.kicad_dru'
    assert cli.main(['pcb', 'necks', str(pcb), '--dry-run', '--json']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['output'] is None and not dru.exists()
    assert out['log'][-1].startswith('neck-downs (b.kicad_dru): PWR at C1: track 0.54 mm')
    msg = [m for s, m, _ in checks.gate_setup(str(pcb)) if 'neck-downs missing' in m]
    assert len(msg) == 1 and '`kh pcb necks b.kicad_pcb`' in msg[0]
    assert cli.main(['pcb', 'necks', str(pcb)]) == 0
    assert dru.read_text().startswith('(version 1)\n\n' + setup.DRU_BEGIN)
    assert (pcb.read_text(), pro.read_text()) == (board, project_file)
    assert [m for s, m, _ in checks.gate_setup(str(pcb)) if 'neck' in m] == []
    capsys.readouterr()
    assert cli.main(['pcb', 'necks', str(pcb)]) == 0                # again: unchanged
    assert '(b.kicad_dru, unchanged)' in capsys.readouterr().out
    pcb, _ = project(tmp_path)                                      # no parts: none
    dru.unlink()
    assert setup.board_necks(str(pcb)) == ['neck-downs: none needed (b.kicad_dru unchanged)']
    assert not dru.exists()
    (tmp_path / 'b.kicad_pro').unlink()
    assert cli.main(['pcb', 'necks', str(pcb)]) == 1


def test_neck_block_in_the_rules_text():
    block = setup.DRU_BEGIN + '\n(rule "n")\n' + setup.DRU_END + '\n'
    assert setup.with_necks('', block) == '(version 1)\n\n' + block
    assert setup.with_necks('(rule "x")\n', block) == '(version 1)\n\n' + block + '\n(rule "x")\n'
    once = setup.with_necks('# head\n(version 1)\n(rule "x")\n', block)
    assert once == '# head\n(version 1)\n\n' + block + '\n(rule "x")\n'
    assert setup.with_necks(once, block) == once
    assert setup.with_necks(once, '') == '# head\n(version 1)\n\n(rule "x")\n'
    with pytest.raises(ValueError, match='without'):
        setup.dru_split('(version 1)\n' + setup.DRU_BEGIN + '\n(rule "n")\n')


def test_custom_pad_narrow_side():
    from kicad_harness.sexpr import parse
    pad = parse('(pad "5" smd custom (at 0 0) (size 0.2 0.2) (layers "F.Cu") '
                '(options (clearance outline) (anchor rect)) (primitives (gr_poly (pts '
                '(xy -1 -0.5) (xy 1 -0.5) (xy 1 0.5) (xy -1 0.5)) (width 0) (fill yes))))')
    shape, narrow = setup.pad_outline(pad)
    assert round(shape.area, 6) == 2.0 and round(narrow, 6) == 1.0
