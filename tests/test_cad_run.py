"""`kh cad run` under FreeCAD."""
import os
import shutil
import tempfile

import pytest

from kicad_harness import cad_run
from kicad_harness.tools import which

pytestmark = pytest.mark.skipif(not which('freecadcmd'), reason='needs FreeCAD')


@pytest.fixture
def workdir(tmp_path):
    """tmp_path, or for the FreeCAD snap (its own /tmp) a folder under the home folder."""
    exe = which('freecadcmd') or ''
    if not exe.startswith('/snap/') and os.path.basename(exe) != 'freecad.cmd':
        yield tmp_path
        return
    d = tempfile.mkdtemp(prefix='kh-cad-test-', dir=os.path.expanduser('~'))
    try:
        yield type(tmp_path)(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_script_runs_beside_a_folder_of_its_name_and_reports_failure(workdir, monkeypatch):
    (workdir / 'gen').mkdir()
    (workdir / 'box').mkdir()                 # FreeCAD would import this as `box`
    ok = workdir / 'gen' / 'box.py'
    ok.write_text('import os, Part\n'
                  'open(os.path.join(os.path.dirname(__file__), "ran"), "w").close()\n')
    bad = workdir / 'gen' / 'bad.py'
    bad.write_text('raise ValueError("no")\n')
    monkeypatch.chdir(workdir)
    assert cad_run.run_script('gen/box.py') == 0
    assert (workdir / 'gen' / 'ran').exists()
    assert cad_run.run_script('gen/bad.py') == 1
