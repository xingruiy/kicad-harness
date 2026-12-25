"""The algorithms behind `kh build`, one at a time and on a file of placement data: place a board
(also onto one that exists), set it up, draw its copper with the hook of a script.  No command of
kicad-harness does this, and no project keeps such a file; these are the tests' own way
in, in this process (main) or in one of its own:

    python tests/generate.py place|setup|route SPEC [--out BOARD] [--force] [--dry-run]

It prints the result as JSON, or {"error", "message"} and exits 1."""
import argparse
import json
import os
import sys


def main(argv):
    p = argparse.ArgumentParser()
    p.add_argument('step', choices=('place', 'setup', 'route'))
    p.add_argument('spec')
    p.add_argument('--out')
    p.add_argument('--force', action='store_true')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args([str(a) for a in argv])
    from kicad_harness.pcb import build, copper, setup, spec
    save, out = not args.dry_run, args.out and os.path.abspath(args.out)
    try:
        s = spec.load(args.spec)
        r = (build.build(s, out=out, save=save) if args.step == 'place' else
             setup.setup(s, out=out, save=save) if args.step == 'setup' else
             copper.route(s, out=out, force=args.force, save=save))
    except (FileNotFoundError, ValueError, RuntimeError, KeyError) as e:
        print(json.dumps(dict(error=type(e).__name__, message=str(e))))
        return 1
    print(json.dumps(r.as_dict()))
    return 0


if __name__ == '__main__':
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src'))
    sys.exit(main(sys.argv[1:]))
