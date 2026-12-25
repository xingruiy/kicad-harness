import json
import os
import shutil
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from kicad_harness.compare.footprint import load as load_fpc
from kicad_harness.pcb import spec
from kicad_harness.project import read_settings

HERE = os.path.dirname(__file__)
EXAMPLES = os.path.join(HERE, '..', 'src', 'kicad_harness', 'skill', 'examples')


def test_the_demos_placement_data_validates():
    s = spec.load(os.path.join(HERE, 'fixtures', 'generation', 'placement.yaml'))
    assert s.groups and s.outline
    assert all(not isinstance(m, str) for g in s.groups for m in g.members)
    assert os.path.isabs(s.project_dir)


def test_the_example_settings_are_a_projects(tmp_path):
    """The skill's intent.toml, as the kicad-harness.toml of a project."""
    path = tmp_path / 'kicad-harness.toml'
    shutil.copyfile(os.path.join(EXAMPLES, 'intent.toml'), path)
    settings, intent = read_settings(str(path))
    assert settings.name == 'my_board' and settings.fab.house == 'jlcpcb'
    assert {z.name for z in intent.zones} == {'input', 'buck'} and intent.thermal.hot
    assert not intent.groups[0].members[-1].support


def test_the_example_program_gives_ctx_place_what_it_takes(tmp_path):
    """tests/test_build.py runs it whole, with KiCad."""
    from kicad_harness.generation import program
    seen = {}

    class Context:
        def place(self, hook=None, **data):
            seen['spec'] = spec.new_board(data, str(tmp_path), 'demo')

        def settings(self, text):
            path = tmp_path / 'kicad-harness.toml'
            path.write_text('[project]\nname = "demo"\nschema_version = 1\n' + text)
            seen['intent'] = read_settings(str(path))[1]

        def connect(self):
            return {'/DIV': [('J1', '2', ''), ('R1', '2', ''), ('R2', '1', '')]}, dict.fromkeys(
                ('J1', 'U1', 'C1', 'C2', 'R1', 'R2'))

        def route(self, hook):
            seen['hook'] = hook

        def __getattr__(self, name):
            return MagicMock()
    with open(os.path.join(EXAMPLES, 'build.py'), encoding='utf-8') as f, \
            program(f.read()) as build:
        build(Context())
    assert set(seen['spec'].fixed) == {'J1', 'U1', 'C1', 'C2', 'R1', 'R2'}
    assert seen['intent'].groups[0].anchor == 'U1' and callable(seen['hook'])


def test_fp_compare_examples_validate():
    s = load_fpc(os.path.join(EXAMPLES, 'fp_compare.yaml'))
    assert s.footprints[0].ti.package


def test_fp_compare_locates_stock_footprints(tmp_path, monkeypatch):
    stock = tmp_path / 'footprints'
    (stock / 'Package_SO.pretty').mkdir(parents=True)
    monkeypatch.setenv('KICAD11_FOOTPRINT_DIR', str(stock))
    (tmp_path / 'gen').mkdir()
    path = tmp_path / 'gen' / 'fp_compare.yaml'
    path.write_text('library: ../library/board.pretty\noutput: ../docs/footprints\n'
                    'footprints: []\n')
    s = load_fpc(str(path))
    own = str(tmp_path / 'library' / 'board.pretty')
    assert s.locate('SOIC-8_Own') == (own, 'SOIC-8_Own')
    assert s.locate('board:SOIC-8_Own') == (own, 'SOIC-8_Own')
    assert s.locate('Package_SO:SOIC-8_3.9x4.9mm_P1.27mm') == (
        str(stock / 'Package_SO.pretty'), 'SOIC-8_3.9x4.9mm_P1.27mm')
    with pytest.raises(FileNotFoundError, match='Package_QFP.pretty'):
        s.locate('Package_QFP:LQFP-48_7x7mm_P0.5mm')


def test_outline_needs_one_source():
    with pytest.raises(ValidationError):
        spec.Outline(dxf='a.dxf', size=(10, 10))
    with pytest.raises(ValidationError):
        spec.Outline()


def test_near_pin_format():
    with pytest.raises(ValidationError, match='REF.PIN'):
        spec.Member(ref='C1', near=['U1'])


def test_unknown_keys_refused():
    with pytest.raises(ValidationError):
        spec.Fixed(at=(0, 0), rotation=90)


def test_schema_is_json():
    json.dumps(spec.Placement.model_json_schema())


def test_groups_optional():
    s = spec.Placement(project='.', outline={'size': (10, 10)},
                       fixed={'J1': {'at': (2, 5)}})
    assert s.groups == [] and s.group_of('J1') is None


def test_netclasses_written_to_the_project(tmp_path):
    from kicad_harness.pcb.setup import set_netclasses
    from kicad_harness.pcb.spec import NetClass
    pro = tmp_path / 'b.kicad_pro'
    pro.write_text(json.dumps({'net_settings': {
        'classes': [{'name': 'Default', 'clearance': 0.2, 'pcb_color': 'x'}],
        'netclass_patterns': [{'netclass': 'Power', 'pattern': 'OLD'},
                              {'netclass': 'Other', 'pattern': 'SIG'}]}}))
    set_netclasses(str(pro), [NetClass(name='Default', clearance=0.3, track_width=1.0),
                              NetClass(name='Power', clearance=0.4, nets=['+24V', 'GND'])])
    ns = json.loads(pro.read_text())['net_settings']
    by = {c['name']: c for c in ns['classes']}
    assert by['Default']['clearance'] == 0.3 and by['Default']['pcb_color'] == 'x'
    assert by['Default']['priority'] == 2147483647
    assert by['Power']['track_width'] == 0.25 and by['Power']['wire_width'] == 6
    assert ns['netclass_patterns'] == [{'netclass': 'Other', 'pattern': 'SIG'},
                                       {'netclass': 'Power', 'pattern': '+24V'},
                                       {'netclass': 'Power', 'pattern': 'GND'}]


def test_netclass_kind_and_current_and_routing_options(tmp_path):
    """A class's kind and current are kicad-harness's own: the project file doesn't get
    them; the routing numbers default to the rulebook's."""
    from kicad_harness.pcb.setup import set_netclasses
    from kicad_harness.pcb.spec import NetClass, Placement
    pro = tmp_path / 'b.kicad_pro'
    pro.write_text('{}')
    set_netclasses(str(pro), [NetClass(name='Power', kind='power', current=2.0,
                                       track_width=1.0, nets=['+5V'])])
    power = json.loads(pro.read_text())['net_settings']['classes'][0]
    assert power['track_width'] == 1.0 and 'kind' not in power and 'current' not in power
    with pytest.raises(ValidationError):
        NetClass(name='X', kind='fast')
    with pytest.raises(ValidationError):
        NetClass(name='X', current=0)
    p = Placement(project='.', onto='b.kicad_pcb')
    assert (p.routing.jumper, p.routing.stitch, p.routing.rail_drop) == (10.0, 10.0, 0.02)
    p = Placement(project='.', onto='b.kicad_pcb', routing={'stitch_edge': 3.0})
    assert p.routing.stitch_edge == 3.0 and p.routing.return_via == 1.0
    with pytest.raises(ValidationError):
        Placement(project='.', onto='b.kicad_pcb', routing={'stich': 3.0})


def test_figure_seen_from():
    from kicad_harness.pcb.spec import Figure
    f = Figure(pdf='a.pdf', page=1, crop=[0, 0, 1, 1], caption='c')
    assert f.seen_from == 'auto'
    kw = dict(pdf='a.pdf', page=1, crop=[0, 0, 1, 1], caption='c')
    assert Figure(**kw, seen_from='top').seen_from == 'top'
    with pytest.raises(ValidationError):
        Figure(**kw, seen_from='side')


def test_drc_exclusion_keys():
    from kicad_harness.pcb.build import exclusion_keys
    rules = [spec.DrcExclusion(type='pth_inside_courtyard', refs=['U1', 'L1'], comment='why')]
    item = lambda desc, x, uid: {'description': desc, 'pos': {'x': x, 'y': 67.15}, 'uuid': uid}
    report = {'violations': [
        {'type': 'pth_inside_courtyard', 'items': [item('PTH pad 21 [GND] of U1', 128.5, 'a'),
                                                    item('Footprint L1', 127.0, 'b')]},
        {'type': 'pth_inside_courtyard', 'items': [item('PTH pad 1 [X] of J1', 1.0, 'c'),
                                                    item('Footprint L1', 127.0, 'b')]},
        {'type': 'clearance', 'items': [item('Pad 1 of U1', 1.0, 'd'),
                                        item('Footprint L1', 2.0, 'b')]}]}
    assert exclusion_keys(report, rules) == [('pth_inside_courtyard|128500000|67150000|a|b', 'why')]
    with pytest.raises(ValidationError):
        spec.DrcExclusion(type='clearance', refs=[], comment='x')


def test_drc_exclusion_keys_in_another_language(tmp_path):
    """The references come from the items' UUIDs: KiCad words the report in its language."""
    from kicad_harness.pcb.build import exclusion_keys, item_refs
    pcb = tmp_path / 'b.kicad_pcb'
    pcb.write_text('(kicad_pcb (footprint "a:b" (uuid "f1") (property "Reference" "J1" (uuid "t"))'
                   ' (pad "1" smd rect (uuid "a")) (pad "" np_thru_hole circle (uuid "b")))'
                   ' (footprint "a:c" (uuid "f2") (property "Reference" "J2")'
                   ' (pad "1" (uuid "c"))))')
    parts = item_refs(pcb)
    assert parts == {'f1': 'J1', 't': 'J1', 'a': 'J1', 'b': 'J1', 'f2': 'J2', 'c': 'J2'}
    item = lambda desc, uid: {'description': desc, 'pos': {'x': 1.0, 'y': 2.0}, 'uuid': uid}
    report = {'violations': [{'type': 'hole_clearance', 'items': [
        item('F.Cu 上 J1 的焊盘 A1 [GND]', 'a'), item('J1 的 NPTH 焊盘', 'b')]}]}
    rules = [spec.DrcExclusion(type='hole_clearance', refs=['J1'], comment='why')]
    assert exclusion_keys(report, rules) == []
    assert exclusion_keys(report, rules, parts) == [('hole_clearance|1000000|2000000|a|b', 'why')]
    rules = [spec.DrcExclusion(type='hole_clearance', refs=['J2'], comment='why')]
    assert exclusion_keys(report, rules, parts) == []


def test_exclude_drc_reports_what_kicad_ignores(tmp_path, monkeypatch):
    """exclude_drc writes the keys, then re-runs DRC: a violation KiCad still reports as
    not excluded (its marker sits elsewhere than the first item) is returned as missed."""
    import json

    from kicad_harness.pcb import build
    pcb = tmp_path / 'b.kicad_pcb'
    pcb.write_text('')
    (tmp_path / 'b.kicad_pro').write_text('{}')
    item = lambda desc, x, uid: {'description': desc, 'pos': {'x': x, 'y': 1.0}, 'uuid': uid}
    v = {'type': 'hole_clearance', 'items': [item('Pad A1 [GND] of J1', 2.0, 'a'),
                                             item('NPTH pad of J1', 2.5, 'b')]}
    runs = []

    def fake(path, *extra):
        runs.append(extra)
        return {'violations': [dict(v, excluded=False) if extra else v]}
    monkeypatch.setattr(build, 'drc_report', fake)
    rules = [spec.DrcExclusion(type='hole_clearance', refs=['J1'], comment='vendor')]
    n, missed = build.exclude_drc(str(pcb), rules)
    assert (n, missed) == (1, ['hole_clearance: Pad A1 [GND] of J1; NPTH pad of J1'])
    assert runs == [(), ('--severity-exclusions',)]
    pro = json.loads((tmp_path / 'b.kicad_pro').read_text())
    assert pro['board']['design_settings']['drc_exclusions'] == [
        ['hole_clearance|2000000|1000000|a|b', 'vendor']]
    monkeypatch.setattr(build, 'drc_report',
                        lambda path, *extra: {'violations': [dict(v, excluded=True) if extra
                                                             else v]})
    assert build.exclude_drc(str(pcb), rules) == (1, [])


def test_outline_or_onto():
    spec.Placement(project='..', onto='../b.kicad_pcb', fixed={'J1': {}})
    with pytest.raises(ValidationError, match='not both'):
        spec.Placement(project='..', onto='../b.kicad_pcb', outline={'size': (10, 10)})
    with pytest.raises(ValidationError, match='not both'):
        spec.Placement(project='..')
    with pytest.raises(ValidationError, match='needs `onto`'):
        spec.Placement(project='..', outline={'size': (10, 10)}, fixed={'J1': {}})


def test_paper_rewrites_the_saved_page(tmp_path):
    from kicad_harness.pcb.build import PlacementError, set_paper
    pcb = tmp_path / 'b.kicad_pcb'
    pcb.write_text('(kicad_pcb\n\t(version 20250000)\n\t(paper "A4")\n)\n')
    set_paper(str(pcb), 'A3')
    assert '(paper "A3")' in pcb.read_text() and 'A4' not in pcb.read_text()
    with pytest.raises(PlacementError, match='paper'):
        set_paper(str(pcb), 'A9')


def test_diff_pair_settings_written_to_the_project(tmp_path):
    from kicad_harness.pcb.setup import set_netclasses
    from kicad_harness.pcb.spec import NetClass
    pro = tmp_path / 'b.kicad_pro'
    pro.write_text(json.dumps({'net_settings': {'classes': [
        {'name': 'Pair', 'diff_pair_width': 0.3, 'diff_pair_gap': 0.3,
         'diff_pair_via_gap': 0.3}]}}))
    set_netclasses(str(pro), [NetClass(name='Pair', nets=['/D_*'], diff_pair_width=0.15,
                                       diff_pair_gap=0.18, max_skew=0.1),
                              NetClass(name='New')])
    by = {c['name']: c for c in json.loads(pro.read_text())['net_settings']['classes']}
    assert (by['Pair']['diff_pair_width'], by['Pair']['diff_pair_gap']) == (0.15, 0.18)
    assert by['Pair']['diff_pair_via_gap'] == 0.3             # not given: kept
    assert 'max_skew' not in by['Pair']                       # kicad-harness's own
    assert by['New']['diff_pair_gap'] == 0.25                 # a new class: KiCad's default


def test_diff_pair_width_and_gap_together():
    from kicad_harness.pcb.spec import NetClass
    with pytest.raises(ValueError, match='together'):
        NetClass(name='Pair', diff_pair_width=0.15)


def test_hole_keeps_its_washer():
    """A mounting hole keeps parts out to its screw's washer (ISO 7089) on both sides, unless
    the spec says what the standoff or head needs (rule L4)."""
    assert [spec.washer_radius(d) for d in (2.2, 2.7, 3.2, 3.5, 4.3, 6.4)] == [
        2.5, 3.0, 3.5, 3.5, 4.5, 6.0]
    assert spec.washer_radius(3.0, 'MountingHole_3.0mm_M2.5') == 3.0     # named: as named
    assert spec.washer_radius(12.0) == 12.0                              # past M8: d
    assert spec.Hole(at=(3, 3), d=3.2).kept() == {'top': 3.5, 'bot': 3.5}
    assert spec.Hole(at=(3, 3), d=3.2, keep={'top': 3.0}).kept() == {'top': 3.0}


def zone_spec(**kw):
    return dict(project='..', onto='../b.kicad_pcb', **kw)


def test_zones():
    s = spec.Placement.model_validate(zone_spec(
        groups=[{'name': 'buck', 'ic': 'U1', 'members': ['U1', 'C1']}],
        zones=[{'name': 'power', 'kind': 'switching', 'rects': [[0, 0, 10, 10]],
                'groups': ['buck'], 'parts': ['J1']}]))
    assert s.zone_parts(s.zones[0]) == ['J1', 'U1', 'C1']
    assert s.zone_of('C1').name == 'power' and s.zone_of('R9') is None
    assert (s.edge, s.gap, s.ic_gap, s.separation) == (1.0, 0.25, 0.5, 10.0)
    with pytest.raises(ValidationError, match='one zone each'):
        spec.Placement.model_validate(zone_spec(zones=[
            {'name': 'a', 'rects': [[0, 0, 1, 1]], 'parts': ['R1']},
            {'name': 'b', 'rects': [[1, 0, 2, 1]], 'parts': ['R1']}]))
    with pytest.raises(ValidationError, match='no group'):
        spec.Placement.model_validate(zone_spec(zones=[
            {'name': 'a', 'rects': [[0, 0, 1, 1]], 'groups': ['nope']}]))
    with pytest.raises(ValidationError):
        spec.Placement.model_validate(zone_spec(zones=[
            {'name': 'a', 'kind': 'noisy', 'rects': [[0, 0, 1, 1]]}]))
