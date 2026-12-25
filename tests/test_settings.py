import pytest

from kicad_harness import settings
from kicad_harness.pcb.spec import Placement
from kicad_harness.project import NativeSettings, load
from kicad_harness.settings import SettingsError, validate


def test_unknown_setting_names_it_and_says_how_to_update(tmp_path):
    (tmp_path / 'kicad-harness.toml').write_text(
        '[project]\nname = "b"\nschema_version = 1\n'
        '[project.fab]\nwire_agw = 22\nsides_x = "top"\n')
    with pytest.raises(SettingsError) as e:
        load(str(tmp_path))
    msg = str(e.value)
    assert 'kicad-harness.toml [project]: 2 problems' in msg
    assert 'unknown setting fab.wire_agw = 22; did you mean fab.wire_awg?' in msg
    assert "unknown setting fab.sides_x = 'top'" in msg
    assert 'This is kicad-harness' in msg and 'update kicad-harness:' in msg and 'misspelt' in msg


def test_other_errors_stay_short():
    with pytest.raises(SettingsError) as e:
        validate(NativeSettings, {'name': 'b', 'schema_version': 1, 'fab': {'wire_awg': 'thick'}},
                 'kicad-harness.toml')
    msg = str(e.value)
    assert msg.startswith('kicad-harness.toml: 1 problem\n  fab.wire_awg:') and "'thick'" in msg
    assert 'update kicad-harness' not in msg


def test_nested_spec_suggestion():
    data = {'project': '..', 'outline': {'size': [10, 10], 'cornr': 1}}
    with pytest.raises(SettingsError) as e:
        validate(Placement, data, 'placement.yaml')
    assert 'unknown setting outline.cornr = 1; did you mean outline.corner?' in str(e.value)


@pytest.mark.parametrize('version, git, said', [
    ('0.0.1.dev1+gabc123456', ('/x', 'abc1234 2026-01-02'), '0.0.1.dev1+gabc123456'),
    ('0.0.1.dev1+gabc123456', ('/x', 'def5678 2026-01-03'),
     '0.0.1.dev1+gabc123456 (now at def5678)'),
    ('0.0.1.dev1+gabc123456', ('/x', ''), '0.0.1.dev1+gabc123456'),
    ('1.0.0', None, '1.0.0')])
def test_running_names_the_commit_of_a_checkout_that_moved_on(monkeypatch, version, git, said):
    """An editable install keeps the version it was installed with."""
    monkeypatch.setattr('kicad_harness.__version__', version)
    monkeypatch.setattr(settings, 'checkout', lambda: git)
    assert settings.running() == said
