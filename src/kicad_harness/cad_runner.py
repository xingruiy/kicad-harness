"""What `kh cad run` runs inside freecadcmd (see cad_run.run_script): the user's script,
with its folder and kicad-harness on sys.path, and the exit code it ends with.  Imported in
the normal Python it does nothing."""
if __name__ == '__main__':
    import os
    import sys
    import traceback

    path = os.environ['KH_SCRIPT']
    # the package goes on sys.path here, not only through PYTHONPATH: the FreeCAD snap sets
    # PYTHONPATH to its own folders (the other variables pass)
    sys.path.insert(0, os.environ['KH_PKG'])
    sys.path.insert(0, os.path.dirname(path))
    try:
        with open(path) as f:
            exec(compile(f.read(), path, 'exec'), {'__file__': path, '__name__': '__main__'})
    except SystemExit as e:
        sys.stdout.flush()
        os._exit(e.code if isinstance(e.code, int) else bool(e.code))
    except BaseException:
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)
    sys.stdout.flush()
    os._exit(0)
