"""`kh cad run` without FreeCAD: finding a snap install, and a runner that needs no
PYTHONPATH (the FreeCAD snap replaces it)."""
import os
import subprocess
import sys

from kicad_harness import cad_run, tools


def test_which_finds_freecad_by_its_snap_name(tmp_path, monkeypatch):
    exe = tmp_path / 'freecad.cmd'
    exe.write_text('#!/bin/sh\n')
    exe.chmod(0o755)
    monkeypatch.delenv('FREECADCMD', raising=False)
    monkeypatch.setenv('PATH', str(tmp_path))
    assert tools.which('freecadcmd') == str(exe)


def test_runner_puts_the_package_on_sys_path_itself(tmp_path, monkeypatch):
    script = tmp_path / 'gen' / 'uses_kh.py'
    script.parent.mkdir()
    script.write_text('import os, kicad_harness\n'
                      'open(os.path.join(os.path.dirname(__file__), "ran"), "w").close()\n')
    real_run = subprocess.run

    def snap_like(cmd, env, **kw):              # what the snap does to PYTHONPATH
        env = {**env, 'PYTHONPATH': ''}
        return real_run([sys.executable, *cmd[1:]], env=env, cwd=str(tmp_path), **kw)

    monkeypatch.setattr(cad_run, 'need', lambda name: 'freecadcmd')
    monkeypatch.setattr(cad_run.subprocess, 'run', snap_like)
    monkeypatch.chdir(tmp_path)
    assert cad_run.run_script(os.path.join('gen', 'uses_kh.py')) == 0
    assert (script.parent / 'ran').exists()
