"""The defect corpus (tests/defects.py) against the real checks: needs KiCad for ERC."""
import defects
import pytest

from kicad_harness import rules

pytestmark = pytest.mark.kicad


def test_every_defect_has_a_checked_rule():
    for name, (rule, stage, what, seed, text) in defects.DEFECTS.items():
        r = rules.get(rule)
        assert r and r.auto and r.stage == stage, name
        assert what and text and callable(seed), name


def test_clean_demo_raises_no_error(tmp_path):
    root = defects.build(None, tmp_path / 'clean')
    rep = rules.check(str(root))
    assert not [f for f in rep.findings if f.severity == 'error'], rep.text()
    for name, (rule, _, _, _, text) in defects.DEFECTS.items():
        assert not any(f.rule == rule and text in f.message for f in rep.findings), name


def test_clean_placed_demo_raises_no_placement_finding(tmp_path):
    """The demo placed cleanly (defects.build_placed): no error up to placement, and none
    of the seeded findings, so each placement checker is silent on a good board."""
    root = defects.build_placed(tmp_path / 'placed')
    rep = rules.check(str(root), stages=['process', 'schematic', 'footprints', 'placement'])
    assert not [f for f in rep.findings if f.severity == 'error'], rep.text()
    found = {(f.rule, f.message) for f in rep.findings}
    for name, (rule, stage, _, _, text) in defects.DEFECTS.items():
        assert not [m for r, m in found if r == rule and text in m], name


def test_clean_routed_demo_raises_no_routing_finding(tmp_path):
    """The demo placed and routed cleanly (defects.build_routed): no error up to routing,
    and none of the seeded findings, so each routing checker is silent on a good board."""
    root = defects.build_routed(tmp_path / 'routed')
    rep = rules.check(str(root), stages=['process', 'schematic', 'footprints', 'placement',
                                         'routing'])
    assert not [f for f in rep.findings if f.severity == 'error'], rep.text()
    assert not [f for f in rep.findings if f.rule.startswith('R') and f.severity != 'info'], \
        rep.text()
    found = {(f.rule, f.message) for f in rep.findings}
    for name, (rule, stage, _, _, text) in defects.DEFECTS.items():
        assert not [m for r, m in found if r == rule and text in m], name


@pytest.mark.parametrize('name', sorted(defects.DEFECTS))
def test_checker_catches_its_defect(name, tmp_path):
    root = defects.build(name, tmp_path / name)
    assert defects.seeded(root, name), f'{defects.DEFECTS[name][0]} missed: ' \
        f'{defects.DEFECTS[name][2]}'


def test_build_and_score(tmp_path, capsys):
    out = tmp_path / 'corpus'
    assert defects.main(['build', str(out)]) == 0
    assert (out / 'key.json').exists() and not (out / 'no-rating' / 'key.json').exists()
    assert defects.main(['score', str(out)]) == 1           # nothing fixed yet
    assert f'0 of {len(defects.DEFECTS)} seeded faults fixed' in capsys.readouterr().out
