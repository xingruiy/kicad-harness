"""`kh cad run`: start freecadcmd on a script with kicad-harness importable.  This module
must not import FreeCAD (it runs in the normal Python)."""
import json
import os
import subprocess

from .tools import need

# freecadcmd -c runs this line, which runs cad_runner.py.  The runner is not passed as
# the -c code itself: the FreeCAD snap ends some multi-line -c code with "Application
# unexpectedly terminated" before running any of it.
RUNNER = ("import os; p = os.environ['KH_RUNNER']; "
          "exec(compile(open(p).read(), p, 'exec'), {'__name__': '__main__'})")


def run_script(script, args=()):
    """Run script under freecadcmd; its arguments arrive as json in KH_ARGS."""
    exe = need('freecadcmd')
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join(p for p in (pkg_parent, env.get('PYTHONPATH')) if p)
    env['KH_PKG'] = pkg_parent
    env['KH_RUNNER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cad_runner.py')
    env['KH_ARGS'] = json.dumps(list(args))
    path = os.path.abspath(script)
    if not os.path.isfile(path):
        raise FileNotFoundError(f'no such script: {script}')
    # Not `freecadcmd script.py`: FreeCAD imports that as a module by its file name, so a
    # folder of the same name next to where it runs (enclosure.py and enclosure/) is taken
    # instead and nothing runs; and an exception in the script still exits 0.
    env['KH_SCRIPT'] = path
    return subprocess.run([exe, '-c', RUNNER], env=env).returncode
