"""tools: which kicad-cli is used, and running programs.  No KiCad needed: shell scripts that
answer `version` stand in for it."""
import json
import sys
import time

import pytest

from kicad_harness import tools
from kicad_harness.cli import main


def test_run_does_not_wait_for_a_child_that_keeps_the_output_open(monkeypatch):
    # like an AppImage runtime that stays behind while another KiCad uses its mount
    script = ('import subprocess, sys; print("done"); sys.stdout.flush(); '
              'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])')
    monkeypatch.setattr(tools, 'need', lambda name: sys.executable)
    t = time.monotonic()
    p = tools.run('python', '-c', script)
    assert time.monotonic() - t < 10
    assert p.stdout.strip() == 'done'


def test_run_reports_a_failure_with_its_output(monkeypatch):
    monkeypatch.setattr(tools, 'need', lambda name: sys.executable)
    with pytest.raises(RuntimeError, match='boom'):
        tools.run('python', '-c', 'import sys; sys.stderr.write("boom"); sys.exit(3)')
    p = tools.run('python', '-c', 'import sys; sys.exit(3)', check=False)
    assert p.returncode == 3


@pytest.fixture
def kicads(tmp_path, monkeypatch):
    """install(where, version) puts a kicad-cli into tmp_path/where, which returns its path.
    Only tmp_path/bin (PATH) and tmp_path/Applications are searched."""
    def install(where, version):
        path = tmp_path / where / 'kicad-cli'
        path.parent.mkdir(parents=True)
        path.write_text(f'#!/bin/sh\necho {version}\n')
        path.chmod(0o755)
        return str(path)
    monkeypatch.delenv('KICAD_CLI', raising=False)
    monkeypatch.setenv('PATH', str(tmp_path / 'bin'))
    monkeypatch.setitem(tools.INSTALLED, 'kicad-cli', tuple(
        str(tmp_path) + pattern for pattern in tools.INSTALLED['kicad-cli']))
    return install


BUNDLE = 'KiCad.app/Contents/MacOS'


def test_finds_kicad_11_beside_older_ones(kicads):
    """The kicad-cli on PATH and the usual KiCad.app are KiCad 10: neither is taken."""
    kicads('bin', '10.0.8')
    kicads(f'Applications/KiCad/{BUNDLE}', '10.0.5')
    eleven = kicads(f'Applications/KiCad 11/{BUNDLE}', '11.0.0')
    assert tools.which('kicad-cli') == eleven == tools.need('kicad-cli')
    assert tools.kicad_version() == (11, 0, 0)


def test_path_comes_first_when_recent_enough(kicads):
    kicads(f'Applications/KiCad 11/{BUNDLE}', '11.0.0')
    nightly = kicads('bin', '10.99.0-unknown')
    assert tools.need('kicad-cli') == nightly


def test_finds_a_kicad_11_in_the_usual_app_folder(kicads):
    assert tools.which('kicad-cli') is None
    eleven = kicads(f'Applications/KiCad/{BUNDLE}', '11.0.0')
    assert tools.need('kicad-cli') == eleven


def test_env_and_scoped_choice_override_the_search(kicads, monkeypatch):
    kicads('bin', '11.0.0')
    by_env, scoped = kicads('env', '11.0.1'), kicads('scoped', '11.0.2')
    monkeypatch.setenv('KICAD_CLI', by_env)
    assert tools.kicad_version() == (11, 0, 1)
    with pytest.raises(ValueError):
        with tools.use_kicad_cli(scoped):
            assert tools.which('kicad-cli') == scoped and tools.kicad_version() == (11, 0, 2)
            raise ValueError
    assert tools.which('kicad-cli') == by_env
    with pytest.raises(tools.ToolMissing, match='no kicad-cli at'):
        with tools.use_kicad_cli(scoped + '-absent'):
            pass


@pytest.mark.parametrize('version, said', [('10.0.8', 'is KiCad 10.0.8'), ('', 'does not run')])
def test_an_older_kicad_is_refused(kicads, version, said, capsys):
    """It would fail half-way, on a board KiCad 11 saved: every use says so at once."""
    old = kicads('bin', version)
    assert tools.which('kicad-cli') == old                  # what kh doctor shows
    with pytest.raises(tools.ToolMissing, match=f'{said}, and kicad-harness needs KiCad 11'):
        tools.kicad_cli('version')
    assert main(['pcb', 'positions', 'a.kicad_pcb', '--json']) == 2
    out = json.loads(capsys.readouterr().out)
    assert out['error'] == 'ToolMissing' and said in out['message']


def test_kicad_cli_option_works_on_any_command(kicads, capsys):
    kicads('bin', '10.0.8')
    eleven = kicads('eleven', '11.0.0')
    for args in (['--kicad-cli', eleven, 'doctor'], ['doctor', '--kicad-cli', eleven]):
        assert main([*args, '--json']) == 0
        row = json.loads(capsys.readouterr().out)['kicad-cli']
        assert (row['path'], row['version'], row['ok']) == (eleven, '11.0.0', True)
    assert main(['doctor', '--kicad-cli', eleven + '-absent', '--json']) == 2
    assert json.loads(capsys.readouterr().out)['error'] == 'ToolMissing'


def test_appimage_runs_its_kicad_cli(tmp_path, monkeypatch):
    image = tmp_path / 'KiCad-11.0.0-x86_64.AppImage'
    image.write_text('#!/bin/sh\necho "$1 11.0.0"\n')
    image.chmod(0o755)
    monkeypatch.setenv('KICAD_CLI', str(image))
    assert tools.kicad_cli('version').stdout == 'kicad-cli 11.0.0\n'
    assert tools.kicad_command() == [str(image.resolve()), 'kicad-cli']
