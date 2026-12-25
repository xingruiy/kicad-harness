"""Regression checks for native project intent and coverage."""
import pytest

from kicad_harness import project
from kicad_harness.intent import Footprint, Snapshot, Symbol, resolve_intent
from kicad_harness.settings import SettingsError


def configured(root, text):
    (root / 'demo.kicad_pro').write_text('{}')
    (root / 'kicad-harness.toml').write_text(
        '[project]\nname="demo"\nschema_version=1\n' + text)
    return project.load_project(root)


@pytest.mark.parametrize('bad', [
    '[intent.nets.VIN]\ncurrent_a=inf', '[intent.nets.VIN]\nmax_skew_mm=nan',
    'generator="gen/board.py"', '[intent]\nroute="hook.py:route"',
    '[[intent.groups]]\nname="a"\nanchor="U1"\nx=12',
    '[intent.nets.VIN]\nbranch_a=1', '[intent.nets.VIN]\ncurrent_a=1\nbranch_a=2',
])
def test_forbid_generator_inputs(tmp_path, bad):
    with pytest.raises(SettingsError):
        configured(tmp_path, bad)


def test_repeated_sheet_and_reannotation(tmp_path):
    p = configured(tmp_path, '[intent.thermal]\nhot=["Q2"]')
    board = (Footprint('Q1', '/a/q', frozenset()), Footprint('Q2', '/b/q', frozenset()))
    first = Symbol('Q1', frozenset(['/a/q']))
    second = Symbol('Q2', frozenset(['/b/q']))
    report = resolve_intent(p, Snapshot((first, second), board))
    assert set(report.view.hot) == {'Q2'}
    assert not report.incomplete('L7')
    renamed = Symbol('Q3', second.ids)
    report = resolve_intent(p, Snapshot((first, renamed), board))
    assert report.incomplete('L7')
    assert any(t.name == 'Q2' and t.status == 'stale' for t in report.unresolved)


def test_missing_part_and_duplicate_placement(tmp_path):
    p = configured(tmp_path, '[intent.thermal]\nhot=["Q1", "Q2"]')
    fp = Footprint('Q1', '', frozenset())
    report = resolve_intent(p, Snapshot((), (fp, fp)))
    assert {(t.name, t.status) for t in report.unresolved} == {
        ('Q1', 'ambiguous'), ('Q2', 'missing')}
    assert report.incomplete('L7')


@pytest.mark.parametrize('bad', ['near=["U1.3"]', 'max_distance_mm=2'])
def test_group_only_member_cannot_hide_a_pin_requirement(tmp_path, bad):
    with pytest.raises(SettingsError, match='support=true'):
        configured(tmp_path, '[[intent.groups]]\nname="a"\nanchor="U1"\n'
                   'members=[{ref="J1", support=false, ' + bad + '}]')


@pytest.mark.parametrize('selector,expected,status', [
    ('GND', set(), 'ambiguous'),
    ('/a/GND', {'/a/GND'}, 'matched'),
    ('*/GND', {'/a/GND', '/b/GND'}, 'matched'),
    ('missing', set(), 'missing'),
])
def test_ground_selection(tmp_path, selector, expected, status):
    from types import SimpleNamespace

    from kicad_harness.rules.routing import ground_nets
    p = configured(tmp_path, f'[intent]\nground_nets=["{selector}"]')
    snap = Snapshot((), (), frozenset(['/a/GND', '/b/GND']))
    report = resolve_intent(p, snap)
    assert report.targets[0].status == status
    assert bool(report.incomplete('R1')) == (status != 'matched')
    assert ground_nets(SimpleNamespace(p=p, placement=report.view, copper=snap)) == expected


def test_exact_ground_name_stays_exact(tmp_path):
    from types import SimpleNamespace

    from kicad_harness.rules.routing import ground_nets
    p = configured(tmp_path, '[intent]\nground_nets=["GND"]')
    snap = Snapshot((), (), frozenset(['GND', '/b/GND']))
    report = resolve_intent(p, snap)
    assert ground_nets(SimpleNamespace(p=p, placement=report.view, copper=snap)) == {'GND'}


def test_pair_conflict_and_missing_limit(tmp_path):
    p = configured(tmp_path, '[intent.nets.USB_P]\nmax_skew_mm=0.2\n'
                   '[intent.nets.USB_N]\nmax_skew_mm=0.5')
    snap = Snapshot((), (), frozenset(['/USB_P', '/USB_N']))
    report = resolve_intent(p, snap)
    assert report.conflicts and report.incomplete('R2')
    p = configured(tmp_path, '[intent.nets.USB_P]\nmax_skew_mm=0.2')
    report = resolve_intent(p, snap)
    assert not report.incomplete('R2')
    assert all(report.view.nets[x].max_skew == 0.2 for x in snap.nets)
    assert resolve_intent(configured(tmp_path, ''), snap).incomplete('R2')


def board_of(**parts):
    """Footprints placed by hand, REF={pad: net}."""
    return tuple(Footprint(ref, '', frozenset(nets), frozenset(nets.items()))
                 for ref, nets in parts.items())


def group(*members, name='supply'):
    return (f'[[intent.groups]]\nname="{name}"\nanchor="U1"\n'
            f'members=[{", ".join(members)}]\n')


@pytest.mark.parametrize('kind,rules', [
    ('high_speed', {'R0', 'R2', 'R4', 'R5'}), ('power', {'R0', 'R2', 'R3', 'R4', 'R5'})])
def test_lost_net_kind_is_incomplete_wherever_the_kind_is_read(tmp_path, kind, rules):
    """A renamed fast net would otherwise lose its R5 errors and still pass R5."""
    p = configured(tmp_path, f'[intent.nets.LINK]\nkind="{kind}"')
    report = resolve_intent(p, Snapshot((), (), frozenset(['/a/LINK', '/b/LINK'])))
    assert {c.rule for c in report.coverage if c.status == 'incomplete'} == rules


def test_lost_group_member_is_incomplete_for_every_rule_that_reads_it(tmp_path):
    snap = Snapshot((), board_of(U1={'1': 'VIN', '2': 'GND'}), frozenset(['VIN', 'GND']))

    def lost(text):
        report = resolve_intent(configured(tmp_path, text), snap)
        return {c.rule for c in report.coverage if any('C9' in r for r in c.reasons)}
    assert lost(group('"C9"')) == {'L2'}
    assert lost(group('{ref="C9", near=["U1.1"]}')) == {'L2', 'R2'}
    assert lost(group('"C9"') + '[[intent.zones]]\nname="z"\ngroups=["supply"]\n') == {
        'L2', 'L3'}


@pytest.mark.parametrize('member,nets,measured', [
    ('"C1"', {'1': 'VIN', '2': 'GND'}, True),
    ('"C1"', {'1': 'VOUT', '2': 'GND'}, True),              # to the anchor's ground pad
    ('"C1"', {'1': 'VOUT', '2': 'AUX'}, False),
    ('"C1"', {}, False),                                    # no pad of it is connected
    ('{ref="C1", near=["U1.1"]}', {'1': 'VOUT', '2': 'AUX'}, True),
    ('{ref="C1", support=false}', {'1': 'VOUT', '2': 'AUX'}, True),
])
def test_member_that_cannot_be_measured_is_incomplete(tmp_path, member, nets, measured):
    p = configured(tmp_path, group(member))
    board = board_of(U1={'1': 'VIN', '2': 'GND'}, C1=nets)
    report = resolve_intent(p, Snapshot((), board, frozenset(['VIN', 'GND', 'VOUT', 'AUX'])))
    assert bool(report.incomplete('L2')) != measured, report.incomplete('L2')


def test_member_is_measured_to_an_earlier_member(tmp_path):
    p = configured(tmp_path, group('"Y1"', '"C1"'))
    board = board_of(U1={'1': 'OSC'}, Y1={'1': 'OSC', '2': 'XB'}, C1={'1': 'XB'})
    assert not resolve_intent(p, Snapshot((), board, frozenset(['OSC', 'XB']))).incomplete('L2')


def test_unknown_ground_is_asked_for(tmp_path):
    snap = Snapshot((), board_of(U1={'1': 'VSS'}), frozenset(['VSS']))

    def asked(text):
        report = resolve_intent(configured(tmp_path, text), snap)
        return {c.rule for c in report.coverage if any('ground_nets' in r for r in c.reasons)}
    assert asked('') == {'R1', 'R2', 'R5', 'R6'}
    assert not asked('[intent]\nground_nets=["VSS"]') and not asked('[intent]\nground_nets=[]')


def test_current_on_ground_is_not_silently_ignored(tmp_path):
    snap = Snapshot((), (), frozenset(['GND', '/VIN']))

    def reasons(text):
        return resolve_intent(configured(tmp_path, text), snap).incomplete('R3')
    vin = '[intent.nets.VIN]\ncurrent_a=2\n'
    assert any('ground' in r for r in reasons(vin + '[intent.nets.GND]\ncurrent_a=2'))
    assert not reasons(vin + '[intent.nets.GND]\ncurrent_a=2\nkind="power"')
    assert not reasons('[intent.nets."*"]\ncurrent_a=2')     # a pattern that holds a rail too


def test_parts_of_any_shared_group_are_together(tmp_path):
    """One anchor may have several groups: decoupling, feedback, its crystal."""
    from kicad_harness.rules.placement import _same_group
    p = configured(tmp_path, group('"C1"') + group('"Y1"', name='clock'))
    board = board_of(U1={'1': 'N'}, C1={'1': 'N'}, Y1={'1': 'N'})
    view = resolve_intent(p, Snapshot((), board, frozenset(['N']))).view
    assert _same_group(view, 'U1', 'C1') and _same_group(view, 'Y1', 'U1')
    assert not _same_group(view, 'C1', 'Y1')
