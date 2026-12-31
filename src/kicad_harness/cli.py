"""kh: the kicad-harness command line.  Every command takes --json (machine-readable output
on stdout); exit status 0 = ok, 1 = check findings or a failed build, 2 = usage error or a
missing tool.
"""
import argparse
import json
import os
import re
import signal
import sys
import threading
from contextlib import contextmanager, nullcontext

from .settings import UnsupportedSchema
from .tools import ToolMissing, use_kicad_cli

EPILOG = '''examples:
  kh doctor
  kh init my-board --name my_board
  kh init .                        # an existing KiCad project in this folder
  kh build ./my-board --script -   # a new, finished project by the program on stdin
  kh edit . --script - --dry-run   # what the program on stdin would change here, checked
  kh rules --stage footprints
  kh check my-board --through schematic --json
  kh sch render my-board/my_board.kicad_sch -o my-board/docs/schematics
  kh fp compare - < figures.yaml   # footprints next to their datasheet figures
  kh pcb sync my-board --dry-run --json      # what the board lacks of its schematic
  kh pcb fab my-board                # Gerbers, drill, BOM, placement into my-board/fab
  kh pcb fab my-board --verify       # are the files in my-board/fab what the board makes?
  kh pcb plot my-board/fab/gerbers -o bottom.png --side bottom
  kh status my-board                 # stage, confirm-rules left, open questions
  kh confirm F1 my-board --how "QFN-24 compare image vs SLVS044X p.31: pads, EP match"
  kh stage next my-board             # the gate: moves on, or says what blocks it
  kh review my-board --through routing --json
  kh agent install codex --project .
  kh agent install claude --project . --hooks

Start with the skill: `kh agent install claude|codex`, then read its SKILL.md.'''

HOOK_EVENTS = ('session-start', 'prompt', 'pre-tool', 'post-tool', 'stop')   # harness.hooks


class Version(argparse.Action):
    """--version, asked of git only when it is given."""

    def __call__(self, parser, *_):
        from .settings import running
        print(f'kicad-harness {running()}')
        parser.exit()


def emit(args, data, text=None):
    if args.json:
        json.dump(data, sys.stdout, indent=2, default=str)
        sys.stdout.write('\n')
    elif text is not None:
        print(text)
    elif isinstance(data, (dict, list)):
        print(json.dumps(data, indent=2, default=str))
    else:
        print(data)


# ------------------------------------------------------------------ general
def cmd_doctor(args):
    from .tools import doctor
    d = doctor()
    lines = []
    for name, v in d.items():
        mark = 'ok ' if v['ok'] else '-- '
        src = f' [{v["source"]}]' if v.get('source') else ''
        lines.append(f'{mark}{name:13s} {v["version"] or ""} {v["path"] or "not found"}'
                     f'{src}  ({v["needed_for"]})')
        if v.get('hint'):
            lines.append(f'                 {v["hint"]}')
    ok = d['kicad-cli']['ok'] and d['kicad-python']['ok']
    if args.json:                        # tried out in headless KiCads of its own: seconds
        from .session import capabilities
        d = dict(d, capabilities=capabilities())
    emit(args, d, '\n'.join(lines))
    return 0 if ok else 2


def cmd_init(args):
    from .project import existing, init, refuse_unsupported
    refuse_unsupported(args.dir)
    try:
        found = existing(args.dir, args.kicad_dir)
        if found and args.name and args.name != found[0]:
            raise ValueError(f'the KiCad project in {found[1]} is {found[0]}, not {args.name}')
    except ValueError as e:
        return fail(args, e, 2)
    name, kicad_dir = found or (args.name or os.path.basename(
        os.path.abspath(args.dir)).replace('-', '_'), None)
    written = init(args.dir, name, args.title, args.force, kicad_dir)
    head = f'{args.dir}: project {name}' + (f' (adopted, KiCad files in {kicad_dir})'
                                             if found else '')
    todo = ('`kh check`, then declare what the KiCad files don\'t say under [intent] in '
            'kicad-harness.toml (`kh schema project`)' if found else
            'draw it in KiCad, or with `kh edit`; its datasheets go in datasheets/ (rule P1)')
    # reopen: whether KiCad has to reopen the project; adopting one adds no library table
    emit(args, dict(root=os.path.abspath(args.dir), name=name, adopted=bool(found),
                    kicad_dir=kicad_dir or '.', written=written, reopen=False),
         '\n'.join([head] + [f'  wrote {os.path.relpath(p)}' for p in written]
                   + [f'Next: {todo}.']))
    return 0


@contextmanager
def interruptible():
    """A termination signal raises KeyboardInterrupt while the block runs, so that a command
    whose caller gives up on it still cleans up after itself."""
    def stop(*_):
        raise KeyboardInterrupt
    old = {}
    if threading.current_thread() is threading.main_thread():
        old = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)


def cmd_build(args):
    from . import generation, workspace
    try:
        with interruptible():
            r = generation.run(args.target, sys.stdin.read(), args.name)
    except (workspace.TargetError, generation.ProgramError) as e:
        return fail(args, e, 2)
    except KeyboardInterrupt:
        done = os.path.isdir(args.target) and workspace.existing_design(args.target)
        return fail(args, RuntimeError(f'interrupted; {args.target} ' + (
            'holds the finished project' if done else 'is as it was')), 1)
    except generation.BuildFailed as e:
        if not args.json:
            return fail(args, e, 1)
        emit(args, dict(error='BuildFailed', message=str(e), stage=e.stage, problems=e.problems))
        return 1
    emit(args, r.as_dict(), r.text())
    return 0


def cmd_edit(args):
    def given():
        if not args.changes:
            return None
        from . import transaction
        with nullcontext(sys.stdin) if args.changes == '-' else open(
                args.changes, encoding='utf-8') as f:
            return transaction.change_set(f.read())
    return run_edit(args, given, sys.stdin.read, args.mode)


def run_edit(args, given, program, mode='auto'):
    """An edit by the change set that given() has, or else by the text that program() has."""
    from . import generation, transaction
    try:
        changes = given()
        with interruptible():
            r = transaction.run(args.project, None if changes else program(), changes, mode,
                                args.dry_run)
    except (generation.ProgramError, ValueError) as e:
        return fail(args, e, 2)
    emit(args, r.as_dict(), r.text())
    return 0 if r.ok else 1


def cmd_rules(args):
    from . import rules
    if args.markdown:
        print(rules.markdown(), end='')
        return 0
    if args.id:
        r = rules.get(args.id)
        if not r:
            print(f'no rule {args.id}', file=sys.stderr)
            return 2
        emit(args, r.as_dict(), r.text())
        return 0
    rs = rules.catalogue(args.stage)
    emit(args, [r.as_dict() for r in rs],
         ('\n' if args.brief else '\n\n').join(r.text(full=not args.brief) for r in rs))
    return 0


def cmd_check(args):
    """What the project's own files say: no record of a confirmation or waiver counts here."""
    from . import rules
    from .harness import gates
    from .project import load
    p = load(args.project)
    stages = [args.stage] if args.stage else gates.upto(args.through) if args.through else None
    key = gates.cache_key(p)
    report = rules.check(p, stages=stages)
    gates.record(p, report, key)                    # for the gates; it can be deleted any time
    emit(args, report.as_dict(), report.text())
    return 0 if report.ok(args.strict) else 1


# ------------------------------------------------------------------ harness
def usage_errors(func):
    """A harness command's bad input (unknown rule, evidence too short) exits 2."""
    def run(args):
        try:
            return func(args)
        except (ValueError, KeyError) as e:
            return fail(args, e, 2)
    run.__name__ = func.__name__
    return run


@usage_errors
def cmd_test_plan(args):
    from . import validation
    plan = validation.test_plan(args.project)
    emit(args, plan, validation.describe_plan(plan))
    return int(bool(plan['risks']))


@usage_errors
def cmd_validate(args):
    from . import project, validation
    with open(args.results, encoding='utf-8') as f:
        records = json.load(f)
    previous = None
    if args.previous:
        with open(args.previous, encoding='utf-8') as f:
            previous = json.load(f)
    report = validation.validate(project.load_project(args.project), records, previous)
    emit(args, report, validation.describe(report))
    if any(r['status'] == 'missing_tool' for r in report['results']):
        return 2
    return 0 if report['ok'] else 1


@usage_errors
def cmd_trials(args):
    from . import trials
    with open(args.candidates, encoding='utf-8') as f:
        report = trials.compare(args.project, json.load(f))
    emit(args, report, trials.describe(report))
    return int(any(not c['accepted'] for c in report['candidates']))


@usage_errors
def cmd_review(args):
    """One fresh cumulative review. No cache reads, state changes or stage advance."""
    from . import harness, rules
    from .harness import gates, inputs
    p, st = harness.open_project(args.project)
    stage = args.through or st.stage
    stages = gates.upto(stage)
    hashes = {s: inputs.compute(p, s) for s in stages}
    report = gates.annotate(rules.check(p, stages=stages), st, hashes)
    gate = gates.gate(p, st, stage, report=report, hashes=hashes)
    if args.strict:
        for f in report.findings:
            if f.severity == 'warning' and not f.waived:
                gate.blockers.append(gates.Blocker('warning', rules.get(f.rule).stage,
                                                   f.message, 'review this warning', f.rule))
        gate.ok = not gate.blockers
    ids = {r.id for r in rules.catalogue() if r.stage in stages}
    evidence = {k: v for k, v in st.confirmed.items() if k in ids}
    waived = {k: v for k, v in st.waived.items() if k in ids}
    data = dict(gate.as_dict(), current_stage=st.stage, inputs=hashes, evidence=evidence,
                waived=waived, strict=args.strict)
    notes = [f'{k} ({report.status[k]}): {v["how"]}' for k, v in evidence.items()
             if k in report.status]
    notes += [f'{k} waived ({w.get("match") or "whole rule"}): {w["reason"]}'
              for k, group in waived.items() for w in gates.waivers(group)]
    emit(args, data, '\n'.join([report.text(), *notes, gate.text()]))
    return 0 if gate.ok else 1


@usage_errors
def cmd_status(args):
    from . import harness
    s = harness.status(args.project)
    emit(args, s, harness.status_text(s))
    return 0


@usage_errors
def cmd_stage(args):
    from . import harness
    sub = args.sub or 'show'
    if sub == 'show':
        s = harness.status(args.project)
        emit(args, dict(project=s['project'], stage=s['stage'], complete=s['complete']),
             s['stage'] + (' (all stages done)' if s['complete'] else ''))
        return 0
    if sub == 'set':
        r = harness.set_stage(args.project, args.stage, args.reason)
        emit(args, r, f'stage {r["stage"]} (was {r["previous"]})' + (
            f'; gates skipped: {", ".join(r["skipped"])}' if r['skipped'] else ''))
        return 0
    if args.to:
        return stage_to(args)
    g = harness.next_stage(args.project, dry_run=args.dry_run)
    data = g.as_dict()
    text = g.text()
    if g.ok and not args.dry_run:
        _, st = harness.open_project(args.project)
        data['now'] = st.stage
        text += (f'\n{g.stage} done; now at {st.stage}' if st.stage != g.stage else
                 f'\n{g.stage} done: every stage is through its gate')
    emit(args, data, text)
    return 0 if g.ok else 1


def stage_to(args):
    """`kh stage next --to STAGE`: the gates in order until STAGE is the current stage."""
    from . import harness
    gs = harness.advance(args.project, args.to, dry_run=args.dry_run)
    ok = all(g.ok for g in gs)
    data = dict(gs[-1].as_dict(), passed=[g.stage for g in gs if g.ok])
    lines = [g.text() for g in gs]
    if args.dry_run:
        lines.append(f'(dry run) {args.to} would be the current stage' if ok else
                     '(dry run) nothing recorded')
    else:
        _, st = harness.open_project(args.project)
        data['now'] = st.stage
        lines.append(f'now at {st.stage}')
    emit(args, data, '\n'.join(lines))
    return 0 if ok else 1


@usage_errors
def cmd_confirm(args):
    from . import harness
    r = harness.confirm(args.project, args.rule, args.how)
    emit(args, r, f'{r["rule"]} confirmed: {r["how"]}')
    return 0


@usage_errors
def cmd_waive(args):
    from . import harness
    if args.ref is not None:
        match, exact = args.ref, True
    elif args.contains is not None:
        match, exact = args.contains, False
    else:
        match, exact = args.match, None
    if args.dry_run:
        if args.remove:
            raise ValueError('use --dry-run to preview a new waiver')
        d = harness.preview_waiver(args.project, args.rule, match, exact_ref=exact)
        lines = [f'{args.rule}: {len(d["findings"])} matching findings']
        lines.extend(f'{f["severity"]}: {f["message"]} {f["where"] or ""}' for f in d['findings'])
        if d['missing']:
            lines.append(f'Incomplete checks: missing {d["missing"]}')
        if d['confirms']:
            lines.append('Also waives manual confirmation')
        emit(args, d, '\n'.join(lines))
        return 0
    if args.remove:
        r = harness.unwaive(args.project, args.rule, match)
        emit(args, r, f'{r["rule"]}: waiver removed'
             + (f' where {r["match"]!r}' if r.get('match') else ''))
        return 0
    if not args.reason:
        return fail(args, ValueError('--reason is required (or --remove)'), 2)
    r = harness.waive(args.project, args.rule, args.reason, match, exact_ref=exact)
    emit(args, r, f'{r["rule"]} waived' + (f' where {r["match"]!r}' if r.get('match') else '')
         + f': {r["reason"]}')
    return 0


@usage_errors
def cmd_ask(args):
    from . import harness
    q = harness.ask(args.project, args.text, args.stage, args.rule)
    emit(args, q, f'question #{q["id"]} ({q["stage"]}) recorded: put it to the user and end '
         f'your turn; then kh answer {q["id"]} "<their answer>"')
    return 0


@usage_errors
def cmd_answer(args):
    from . import harness
    q = harness.answer(args.project, args.number, args.text)
    emit(args, q, f'#{q["id"]} answered: {q["answer"]}')
    return 0


def cmd_schema(args):
    if args.kind == 'placement':
        from .pcb.spec import build_schema
        print(json.dumps(build_schema(), indent=2))
        return 0
    if args.kind == 'fp-compare':
        from .compare.footprint import FpCompare as M
    elif args.kind == 'layout-compare':
        from .compare.layout import Figures as M
    else:
        from .project import ProjectFile as M
    print(json.dumps(M.model_json_schema(), indent=2))
    return 0


# ------------------------------------------------------------------ schematic
def cmd_sch(args):
    from . import schematic as S
    if args.sub == 'exclude' or getattr(args, 'fix', False):
        from .project import refuse_unsupported_file
        refuse_unsupported_file(args.sch)
    if args.sub == 'netlist':
        nets, comps = S.export(args.sch)
        emit(args, dict(nets=nets, components=comps),
             f'{len(comps)} parts, {len(nets)} nets\n' + '\n'.join(
                 f'{n}: ' + ' '.join(f'{r}.{p}' for r, p, _ in nodes)
                 for n, nodes in sorted(nets.items())))
        return 0
    if args.sub == 'symbols':
        syms = S.symbols(args.sch)
        emit(args, syms, '\n'.join(f'{s["ref"]:8s} {s["lib_id"]:40s} {s["value"]} '
                                   f'({s["sheet"]})' for s in syms))
        return 0
    if args.sub == 'erc':
        sev = S.erc(args.sch)
        kinds = ('error', 'warning', 'excluded', 'ignored')
        emit(args, sev, '\n'.join(f'{k.upper()} {v}' for k in kinds for v in sev.get(k, []))
             or 'ERC clean')
        return 1 if sev.get('error') else 0
    if args.sub == 'exclude':
        rule = dict(type=args.type, refs=args.refs, match=args.match or '', comment=args.comment)
        keys, missed = S.exclude_erc(args.sch, [rule])
        text = '\n'.join([f'{len(keys)} ERC violation(s) excluded: {args.comment}'] +
                          [f'  {k}' for k in keys] +
                          [f'WARNING: still reported: {m}' for m in missed])
        emit(args, dict(keys=keys, missed=missed), text)
        return 1 if missed or not keys else 0
    if args.sub == 'check':
        r = S.check(args.sch, need_footprints=not args.allow_missing_footprints,
                    rating_prefixes=tuple(args.rating_prefixes.split(',')))
        emit(args, r.as_dict(), r.text())
        return 0 if r.ok else 1
    if args.sub == 'pins':
        names = S.pin_names(args.sch, args.ref)
        nets, _ = S.export(args.sch)
        rows = S.pinmap(nets, args.ref, names)
        emit(args, [dict(pin=p, name=n, function=f, net=net) for p, n, f, net in rows],
             '\n'.join(f'{p:5s} {n:16s} {f:16s} {net}' for p, n, f, net in rows))
        return 0
    if args.sub == 'pinmap':
        nets, _ = S.export(args.sch)
        S.pinmap_md(nets, args.ref, args.out, args.title or f'{args.ref} pin map', args.intro,
                    S.pin_names(args.sch, args.ref))
        emit(args, dict(written=[args.out]), args.out)
        return 0
    if args.sub == 'render':
        if args.clean and os.path.isdir(args.out):
            for f in os.listdir(args.out):
                if f.endswith('.svg'):
                    os.remove(os.path.join(args.out, f))
        written = S.render(args.sch, args.out, args.root_name)
        emit(args, dict(written=written), '\n'.join(written))
        return 0
    if args.sub == 'bom':
        boards = []
        for item in args.sch:
            path, _, heading = item.partition('::')
            boards.append((heading or os.path.splitext(os.path.basename(path))[0],
                           S.export(path)[1]))
        cols = tuple(args.columns.split(',')) if args.columns else S.BOM_COLUMNS
        if args.out.lower().endswith('.csv'):
            S.bom_csv(boards, args.out, cols)
        else:
            S.bom_md(boards, args.out, args.title or 'Bill of materials', cols)
        emit(args, dict(written=[args.out]), args.out)
        return 0
    if args.sub == 'netdiff':
        d = S.netdiff(S.read_nets(args.before), S.read_nets(args.after))
        emit(args, d, S.netdiff_text(d))
        return 1 if any(d.values()) else 0
    if args.sub == 'fields':
        rows = S.field_fixes(args.sch, args.rating_field, tuple(args.rating_prefixes.split(',')),
                             args.package_field, args.mpn_field, fix=args.fix)
        verb = '' if args.fix else 'to '
        lines = [f'{r["ref"]} ({r["file"]}): ' + '; '.join(
            [f'{verb}set {k} = {v!r}' for k, v in r['set'].items()] +
            [f'{verb}show {k}' for k in r['show']] +
            ([r['problem']] if r['problem'] else [])) for r in rows]
        emit(args, dict(fixed=args.fix, parts=rows), '\n'.join(lines) or 'fields are fine')
        left = [r for r in rows if r['problem'] or ((r['set'] or r['show']) and not args.fix)]
        return 1 if left else 0
    if args.sub == 'notes':
        rows = S.note_fixes(args.sch, fix=args.fix)
        head = 'rewrote' if args.fix else 'to rewrite'
        emit(args, dict(fixed=args.fix, notes=rows), '\n'.join(
            f'{head} in {r["file"]}:\n' + '\n'.join('  ' + x for x in r['after'].splitlines())
            for r in rows) or 'notes are bullet points')
        return 0 if args.fix or not rows else 1
    return 2


# ------------------------------------------------------------------ footprints
def cmd_fp(args):
    if args.sub == 'inspect':
        from .footprint.read import read_footprint, read_library
        if ':' in args.lib and not args.name and not os.path.exists(args.lib):  # Lib:Name
            from .libraries import stock_dir
            nick, item = args.lib.split(':', 1)
            args.lib, args.name = os.path.join(stock_dir('footprints'), f'{nick}.pretty'), item
        if args.name or args.lib.endswith('.kicad_mod'):
            path = args.lib if args.lib.endswith('.kicad_mod') else \
                os.path.join(args.lib, args.name + '.kicad_mod')
            info = read_footprint(path)
            emit(args, info.as_dict(), '\n'.join(
                [f'{info.name}: {info.descr}', f'  attr {" ".join(info.attr)}; models '
                 f'{", ".join(info.models) or "none"}'] +
                [f'  pad {p.num or "(paste)":4s} {p.type:9s} {p.shape:9s} at ({p.x}, {p.y}) '
                 f'{p.w} x {p.h}' + (f' drill {p.drill}' if p.drill else '') +
                 f' {",".join(p.layers)}' for p in info.pads]))
        else:
            lib = read_library(args.lib)
            emit(args, {k: v.as_dict() for k, v in lib.items()}, '\n'.join(
                f'{k}: {sum(1 for p in v.pads if p.num)} pads, models '
                f'{"yes" if v.models else "none"}' for k, v in lib.items()))
        return 0
    if args.sub == 'compare':
        from .compare import footprint as F
        spec = F.load(args.spec, sys.stdin.read() if args.spec == '-' else None)
        if args.out:
            spec.output = os.path.abspath(args.out)
        written, missing = F.run_spec(spec, args.only)
        emit(args, dict(written=written, unlisted=missing), '\n'.join(written) + (
            f'\nno datasheet figure listed for: {", ".join(missing)}' if missing else ''))
        return 0
    return 2


# ------------------------------------------------------------------ boards
def pcb_power(args):
    """kh pcb power: the load cases of [intent] solved through the board's copper."""
    from . import project
    from .pcb.power import draw_case, footprint_area, solve_cases
    from .rules.checks import Context
    from .rules.routing import _layer_oz
    ctx = Context(project.load(args.root))
    view = ctx.placement
    cases = [c for c in view.load_cases if not args.case or c.name in args.case]
    unknown = set(args.case or ()) - {c.name for c in view.load_cases}
    if unknown or not cases:
        have = ', '.join(repr(c.name) for c in view.load_cases)
        why = list(ctx.intent.incomplete('R3'))
        raise SystemExit('\n'.join([
            f'no load case {", ".join(map(repr, sorted(unknown)))}: there are {have or "none"}'
            if unknown else 'no [[intent.load_cases]] in kicad-harness.toml to solve', *why]))
    if ctx.outline is None:
        raise SystemExit('the board has no closed outline')
    oz, (x0, y0) = list(_layer_oz(ctx).values()), ctx.board_origin
    lines, rows = [], []
    for res in solve_cases(ctx.copper, cases, oz, ctx.outline, view.cooling):
        lines.append(res.case.name)
        row = dict(name=res.case.name, problems=res.problems, paths=[])
        lines += [f'  FAILED {p}' for p in res.problems]
        for f in (f for f in res.flows if f):
            vias = [dict(u=round(v.at[0] - x0, 2), v=round(v.at[1] - y0, 2), drill=v.drill,
                         amps=round(v.amps, 2)) for v in f.vias[:5]]
            peak = {la: dict(a_per_mm=round(p, 1), u=round(at[0] - x0, 2),
                             v=round(at[1] - y0, 2))
                    for la, (p, at) in f.peak.items()}
            row['paths'].append(dict(net=f.net, amps=f.amps, drop_v=round(f.drop, 4),
                                     loss_w=round(f.loss, 3), busiest_vias=vias, peak=peak))
            lines.append(f'  {f.net}: {f.amps:g} A, {f.drop * 1000:.1f} mV, {f.loss:.2f} W')
            lines.append('    A per mm at most: ' + ', '.join(
                f'{la} {p["a_per_mm"]:g} at ({p["u"]:.1f}, {p["v"]:.1f})'
                for la, p in peak.items() if p['a_per_mm'] >= 0.1))
            if vias and vias[0]['amps'] >= 0.1:
                lines.append('    busiest vias: ' + ', '.join(
                    f'{v["amps"]:.1f} A at ({v["u"]:.1f}, {v["v"]:.1f})' for v in vias))
        if res.heat is not None:
            at = res.heat.where
            under = {r: round(res.heat.at(footprint_area(ctx.copper, r)) + view.air)
                     for r, _ in res.case.watts}
            row['heat'] = dict(watts=round(res.heat.watts, 2), air_c=view.air,
                               max_c=round(res.heat.most + view.air, 1),
                               u=round(at[0] - x0, 2), v=round(at[1] - y0, 2), under=under)
            lines.append(f'  {res.heat.watts:.1f} W in all: {res.heat.most + view.air:.0f} C '
                         f'at most, at ({at[0] - x0:.1f}, {at[1] - y0:.1f}), in air of '
                         f'{view.air:g} C')
            if under:
                lines.append('    under the parts: ' + ', '.join(
                    f'{r} {t:g}' for r, t in sorted(under.items(), key=lambda x: -x[1])))
        if args.out:
            os.makedirs(args.out, exist_ok=True)
            stem = re.sub(r'\W+', '-', res.case.name).strip('-').lower()
            if any(res.flows):
                row['picture'] = draw_case(res, ctx.copper, ctx.outline, os.path.join(
                    args.out, f'{stem}.png'), view.air, (x0, y0))
                lines.append(f'  {row["picture"]}')
        rows.append(row)
    emit(args, dict(cases=rows), '\n'.join(lines))
    return 1 if any(r['problems'] for r in rows) else 0


def fab_choices(args, config):
    """Ask only in an interactive export. Explicit options also work in scripts."""
    from .houses import house_names

    interactive = (not args.json and not args.verify and not args.non_interactive
                   and sys.stdin.isatty() and sys.stdout.isatty())

    def ask(prompt, default):
        try:
            return input(f'{prompt} [{default}] ').strip() or default
        except EOFError:
            return default

    files = args.files
    if interactive and not files and not args.no_assembly and not args.no_preview:
        files = ask('Files (all = Gerbers/drill + BOM/CPL + previews, order = no previews, '
                    'boards = Gerbers/drill only)', 'all' if config.assembly else 'boards')
    if files and files not in ('all', 'order', 'boards'):
        raise ValueError('choose all, order or boards')
    default_csv = config.assembly or args.house == 'hand-solder'
    assembly = (files != 'boards' if files else default_csv) and not args.no_assembly
    preview = files not in ('order', 'boards') and not args.no_preview
    choice = args.house
    default = config.house if 'house' in config.model_fields_set else 'hand-solder'
    if interactive and assembly and not choice:
        names = ', '.join(house_names(config.houses))
        choice = ask(f'Assembly format ({names}, hand-solder = JLCPCB columns)', default)
    choice = choice or default
    manual = assembly and choice == 'hand-solder'
    house = config.profile('jlcpcb' if choice == 'hand-solder' else choice)
    return house, assembly, preview, manual


def cmd_pcb(args):
    if args.sub == 'sync':
        from .pcb.sync import PROGRAM
        return run_edit(args, lambda: None, lambda: PROGRAM.format(args.remove))
    if args.sub == 'straighten':
        from .pcb.sync import STRAIGHTEN
        return run_edit(args, lambda: None, lambda: STRAIGHTEN.format(args.net or ['*']))
    if args.sub in ('necks', 'fanout'):
        from .project import refuse_unsupported_file
        refuse_unsupported_file(args.pcb)
    if args.sub == 'necks':
        from .pcb import setup
        pcb = os.path.abspath(args.pcb)
        log = setup.board_necks(pcb, save=not args.dry_run)
        emit(args, dict(output=None if args.dry_run else setup.dru_file(pcb), log=log),
             '\n'.join([f'{"(dry run)" if args.dry_run else setup.dru_file(pcb)}: '
                        'neck-downs'] + [f'  {x}' for x in log]))
        return 0
    if args.sub == 'power':
        return pcb_power(args)
    if args.sub == 'nets':
        from .pcb.routes import net_table
        rows = net_table(os.path.abspath(args.pcb), args.net)

        def width(r):
            if r['width_min'] is None:
                return '-'
            return (f"{r['width_min']:g}" if r['width_min'] == r['width_max']
                    else f"{r['width_min']:g}-{r['width_max']:g}")
        w = max([len(r['net']) for r in rows] + [3])
        c = max([len(r['cls']) for r in rows] + [5])
        lines = [f"{'net':{w}s}  {'class':{c}s}  {'layers':15s} {'length mm':>9s} "
                 f"{'vias':>4s}  width mm  zones"]
        lines += [f"{r['net']:{w}s}  {r['cls']:{c}s}  {','.join(r['layers']) or '-':15s} "
                  f"{r['length']:9.2f} {r['vias']:4d}  {width(r):8s}  {r['zones']}"
                  for r in rows]
        emit(args, dict(board=args.pcb, nets=rows), '\n'.join(lines))
        return 0
    if args.sub == 'fanout':
        from .pcb.fanout import fanout
        try:
            d, drill = (float(x) for x in args.via.split('/'))
        except ValueError:
            return fail(args, ValueError(f'--via {args.via!r}: give diameter/drill, e.g. '
                                         '0.4/0.25'), 2)
        dirs = None
        if args.directions:
            try:
                with open(args.directions, encoding='utf-8') as f:
                    dirs = json.load(f)
            except (OSError, ValueError) as e:
                return fail(args, ValueError(f'--directions {args.directions}: {e}'), 2)
        try:
            r = fanout(args.pcb, args.ref, (d, drill), args.width, args.out,
                       tuple(args.skip_net or ()), save=not args.dry_run,
                       surface_rings=args.surface_rings, plane_nets=args.plane_net,
                       replace=args.replace, prune=args.prune, directions=dirs,
                       plane_width=args.plane_width)
        except (KeyError, ValueError) as e:
            return fail(args, ValueError(str(e).strip('"')), 2)
        why = {}
        for pad, w in r.skipped.items():
            why.setdefault(w, []).append(pad)
        saved = (r.made or r.removed or r.via_only) and not args.dry_run
        gone = []
        if args.replace or args.prune:
            gone = [f'{args.ref}: removed {len(r.removed)} dogbones: {" ".join(r.removed)}']
            if r.via_only:
                gone.append(f'  only the via (tracks drawn on from it stay): '
                            f'{" ".join(r.via_only)}')
            if r.kept:
                gone.append('  kept (a track on another layer or another pad joins at the '
                            f'via): {" ".join(r.kept)}')
        made = [] if args.prune else [
            f'{args.ref}: {len(r.made)} dogbones (via {d:g}/{drill:g} mm, track '
            f'{args.width:g} mm, pitch {r.pitch:g} mm)']
        emit(args, r.as_dict(), '\n'.join(
            gone + made + [f'  skipped, {w}: {" ".join(ps)}' for w, ps in why.items()] +
            ([] if saved else ['(nothing saved)'])))
        return 0
    if args.sub == 'positions':
        from .pcb.build import positions
        pos = positions(args.pcb, tuple(args.origin))
        emit(args, pos, '\n'.join(f'{r:5s} ({u:7.2f}, {v:7.2f}) rot {rot:5.1f} {s}'
                                  for r, (u, v, rot, s) in sorted(pos.items())))
        return 0
    if args.sub == 'layout-compare':
        import yaml

        from .compare.layout import comparison, run_spec
        from .project import load
        p = load(args.project)
        with nullcontext(sys.stdin) if args.figures == '-' else open(
                args.figures, encoding='utf-8') as f:
            data = yaml.safe_load(f)
        written = run_spec(comparison(p, data, args.figures), p.board, args.out, args.title)
        emit(args, dict(written=written), '\n'.join(written))
        return 0
    if args.sub == 'render':
        from .pcb import render as R
        pcb = args.pcb
        if args.model:
            models = []
            for m in args.model:
                ref, rest = m.split('=', 1)
                path, _, at = rest.rpartition('@')
                u, v, z = (float(x) for x in at.split(','))
                models.append((ref, u, v, path, z))
            pcb = R.assembly(args.pcb, args.assembly_out or os.path.splitext(args.out)[0] +
                             '.kicad_pcb', models, tuple(args.origin))
        written = [R.render(pcb, args.out if len(args.view) == 1 else
                            f'{os.path.splitext(args.out)[0]}_{v}.png', v, args.width,
                            args.height) for v in args.view]
        emit(args, dict(written=written), '\n'.join(written))
        return 0
    if args.sub == 'plot':
        if args.pcb.endswith('.kicad_pcb'):
            if not args.layers:
                return fail(args, ValueError('--layers is needed to plot a .kicad_pcb'), 2)
            from .pcb.render import plot
            plot(args.pcb, args.layers, args.out, args.mirror, args.width)
            emit(args, dict(written=[args.out]), args.out)
            return 0
        from .pcb import gerber
        layers = gerber.load(args.pcb)
        gerber.plot(layers, args.out, args.layers.split(',') if args.layers else None,
                    args.side, args.mirror, args.width)
        emit(args, dict(written=[args.out], layers=sorted(layers)),
             f'{args.out} (from {", ".join(sorted(layers))})')
        return 0
    if args.sub == 'fab':
        from .pcb import fab
        from .project import config_root, load
        if args.project.endswith('.kicad_pcb'):
            pcb = os.path.abspath(args.project)
            p = load(config_root(pcb) or pcb)
        else:
            p = load(args.project)
            pcb = p.board
        f = p.config.fab
        try:
            house, assembly, preview, manual = fab_choices(args, f)
        except ValueError as e:
            return fail(args, e, 2)
        out = os.path.abspath(args.out) if args.out else p.path(f.output)
        kw = dict(house=house, assembly=assembly, hand_solder=manual,
                  part_field='LCSC' if manual else f.part_field,
                  exclude=tuple(f.exclude) + tuple(args.exclude or ()),
                  rotation_field=f.rotation_field, sides=f.sides,
                  rating_field=p.config.bom.rating_field, name=args.name or f.name)
        if args.verify:
            r = fab.verify(pcb, out, **kw)
        else:
            r = fab.make(pcb, out, preview=preview, force=args.force, **kw)
        emit(args, r.as_dict(),
             r.text(color=sys.stdout.isatty() and not os.environ.get('NO_COLOR')))
        return 0 if r.ok else 1
    return 2


def cmd_cad(args):
    from .cad_run import run_script
    return run_script(args.script, args.args)


def cmd_agent(args):
    from .agent import APPROVE, install, install_hooks, leftovers, skill_files
    if args.sub == 'show':
        files = skill_files()
        emit(args, dict(file=args.file, content=files[args.file]), files[args.file])
        return 0
    if args.sub == 'hook':
        return run_hook(args)
    scope = 'project' if args.project else 'user'
    if args.sub == 'hooks':
        path, warn = install_hooks(scope, args.project or '.', args.command, args.remove,
                                   args.agent)
        approve = APPROVE if args.agent == 'codex' and not args.remove else None
        emit(args, dict(settings=path, removed=args.remove, warning=warn,
                        **({'approve': approve} if approve else {})),
             '\n'.join(x for x in (
                 f'removed the kicad-harness hooks from {path}' if args.remove else
                 f'added the kicad-harness hooks to {path}', warn, approve) if x))
        return 0
    dest, written = install(args.agent, scope, args.project or '.', args.dest)
    kept = leftovers(dest)
    data, text = dict(dest=dest, written=written, kept=kept), \
        f'installed the kicad-harness skill for {args.agent} in {dest} ({len(written)} files)' \
        + (f'\nkept, not part of the skill: {", ".join(kept)} (agents read them too: delete what '
           'you don\'t need)' if kept else '')
    if args.hooks:
        path, warn = install_hooks(scope, args.project or '.', args.command, agent=args.agent)
        data.update(settings=path, warning=warn)
        text += f'\nadded the kicad-harness hooks to {path}' + (f'\n{warn}' if warn else '')
        if args.agent == 'codex':
            data['approve'] = APPROVE
            text += f'\n{APPROVE}'
    emit(args, data, text)
    return 0


def run_hook(args):
    """`kh agent hook EVENT`: the agent's event JSON on stdin, the reply on stdout.  It
    exits 0 whatever it decides (exit 2 would make the agent block on stderr); a crash
    exits 1, which the agent reports without blocking."""
    from .harness import hooks
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    try:
        out = hooks.run(args.event, data, args.agent)
    except Exception as e:                       # never stop the agent over a hook's bug
        print(f'kh agent hook {args.event}: {type(e).__name__}: {e}', file=sys.stderr)
        return 1
    if out:
        json.dump(out, sys.stdout)
        sys.stdout.write('\n')
    return 0


# ------------------------------------------------------------------ parser
def parser():
    common = argparse.ArgumentParser(add_help=False)
    # A nested subparser must not reset an earlier --json to False.
    common.add_argument('--json', action='store_true', default=argparse.SUPPRESS,
                        help='machine-readable output')
    common.add_argument('--kicad-cli', metavar='PATH', default=argparse.SUPPRESS,
                        help="KiCad 11's kicad-cli for this command (default: KICAD_CLI, else "
                        'the one found; see kh doctor)')
    p = argparse.ArgumentParser(
        prog='kh', parents=[common], epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description='KiCad 11 building blocks, checks and a design rulebook for coding agents.')
    p.add_argument('--version', action=Version, nargs=0,
                   help="show program's version number and exit")
    sub = p.add_subparsers(dest='cmd', required=True, metavar='command')

    def add(parent, name, func, help, **kw):
        sp = parent.add_parser(name, parents=[common], help=help, description=help, **kw)
        sp.set_defaults(func=func)
        return sp

    add(sub, 'doctor', cmd_doctor, 'check the toolchain (KiCad 11, stock libraries, '
        'poppler or macOS PDFKit, inkscape, FreeCAD)')
    s = add(sub, 'init', cmd_init, 'create a new, empty KiCad project with its '
            'kicad-harness.toml, or write only that file beside the KiCad project already in the '
            'folder')
    s.add_argument('dir')
    s.add_argument('--name', help='project name (default: the folder name)')
    s.add_argument('--kicad-dir', help='folder of an existing .kicad_pro, relative to dir '
                   '(default: found when there is exactly one)')
    s.add_argument('--title')
    s.add_argument('--force', action='store_true', help='overwrite existing files')
    s = add(sub, 'build', cmd_build, 'make a new KiCad project with a one-off Python program: '
            'its build(ctx) draws, places and routes, the checks run between the steps, and '
            'only a project that passes them is written. The program is trusted, not confined, '
            'and not kept')
    s.add_argument('target', help='the project folder: new, or one without a KiCad design '
                   '(datasheets, a kicad-harness.toml: they are kept)')
    s.add_argument('--script', choices=('-',), required=True, help='the program, on standard '
                   'input')
    s.add_argument('--name', help='project name (default: the folder name)')
    s = add(sub, 'edit', cmd_edit, 'change items of an existing native project with a one-off '
            'Python program: its edit(ctx) runs once on a copy, the change set it makes is '
            'checked against the project as it was, and then written whole or not at all. '
            'Exits 1 with the status that says why not (needs_close, stale_input, '
            'validation_failed, recovery_required, rejected, failed)')
    s.add_argument('project', nargs='?', default='.',
                   help='project folder, .kicad_pro, .kicad_pcb or .kicad_sch')
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument('--script', choices=('-',), help='the program, on standard input')
    g.add_argument('--changes', metavar='FILE', help='make the changes that a --dry-run --json '
                   'printed (- for standard input), without running a program: refused when '
                   'the project has changed since')
    s.add_argument('--mode', choices=('auto', 'headless', 'live'), default='auto',
                   help='headless: the saved files, which nothing may have open; live: the board '
                   'in the open editor, where that is proven to be safe (kh doctor --json); '
                   'auto (default): whichever the project is')
    s.add_argument('--dry-run', action='store_true', help='make and check the change set, and '
                   'write nothing')
    from .rules import STAGES
    s = add(sub, 'rules', cmd_rules, 'print the design rules')
    s.add_argument('--stage', choices=STAGES)
    s.add_argument('--id', help='one rule, e.g. F3')
    s.add_argument('--brief', action='store_true', help='titles only')
    s.add_argument('--markdown', action='store_true', help='the whole rulebook as Markdown')
    s = add(sub, 'check', cmd_check, 'run the automated rules of every stage on a project, from '
            'its KiCad files and kicad-harness.toml alone (no recorded waiver or confirmation '
            'counts: kh review); lists the rules left for you to confirm. Errors exit 1, and so '
            'does what could not be checked: a tool, a design file or an [intent] that is '
            'missing')
    s.add_argument('project', nargs='?', default='.',
                   help='project folder, .kicad_pro, .kicad_pcb or .kicad_sch')
    g = s.add_mutually_exclusive_group()
    g.add_argument('--stage', choices=STAGES, help='only this stage')
    g.add_argument('--through', choices=STAGES, help='this stage and those before it, as its '
                   'gate checks them')
    g.add_argument('--all', action='store_true', help='every stage (the default)')
    s.add_argument('--strict', action='store_true', help='warnings fail too')
    proj = dict(nargs='?', default='.', help='project folder (default: here)')
    s = add(sub, 'test-plan', cmd_test_plan, 'export prototype checks and open design risks')
    s.add_argument('project', **proj)
    s = add(sub, 'validate', cmd_validate, 'check external results against this design revision')
    s.add_argument('project', **proj)
    s.add_argument('--results', required=True, help='JSON list of measurements or review outcomes')
    s.add_argument('--previous', help='earlier validate --json report for comparison')
    s = add(sub, 'trials', cmd_trials, 'compare placement and local repairs on copies')
    s.add_argument('project', **proj)
    s.add_argument('--candidates', required=True, help='JSON list of named moves and repair limits')
    s = add(sub, 'review', cmd_review, 'fresh cumulative gate with the recorded evidence and '
            'waivers, without advancing or recording anything')
    s.add_argument('project', **proj)
    s.add_argument('--through', choices=STAGES, help='last stage to review (default: current)')
    s.add_argument('--strict', action='store_true', help='block on unwaived warnings too')
    s = add(sub, 'status', cmd_status, 'where the project stands: stage, confirm-rules left, '
            'waivers, open questions, last check (runs no checks)')
    s.add_argument('project', **proj)
    st = add(sub, 'stage', cmd_stage, 'the stage gates: show the stage, pass its gate '
             '(next) or go back to one (set)')
    sts = st.add_subparsers(dest='sub', metavar='sub')
    s = add(sts, 'show', cmd_stage, 'the current stage')
    s.add_argument('project', **proj)
    s = add(sts, 'next', cmd_stage, "run the current stage's gate; when it passes, the "
            'stage is done and the next one starts (exit 1: what blocks it)')
    s.add_argument('project', **proj)
    s.add_argument('--dry-run', action='store_true', help='only say whether it would pass')
    s.add_argument('--to', choices=STAGES, help='pass the gates in order until this stage '
                   'is the current one, or one blocks (back after `stage set`): one check '
                   'run for all of them')
    s = add(sts, 'set', cmd_stage, 'go back to a stage (it and later ones are reopened); '
            'forward past gates only with --reason')
    s.add_argument('stage', choices=STAGES)
    s.add_argument('project', **proj)
    s.add_argument('--reason')
    st.set_defaults(project='.', sub=None)
    s = add(sub, 'confirm', cmd_confirm, 'record that a confirm-rule was checked, with the '
            'evidence; it goes stale when the files of its stage change')
    s.add_argument('rule')
    s.add_argument('project', **proj)
    s.add_argument('--how', required=True, help='what you checked and the evidence (doc '
                   '+ page, an image you looked at)')
    s = add(sub, 'waive', cmd_waive, "accept a rule's findings on purpose (the user agreed); "
            'without a selector a confirm-rule counts as done too')
    s.add_argument('rule')
    s.add_argument('project', **proj)
    s.add_argument('--reason', help='why it is accepted, and who accepted it')
    selector = s.add_mutually_exclusive_group()
    selector.add_argument('--match', help='exact for bare references, substring otherwise')
    selector.add_argument('--ref', help='match a complete component reference, e.g. J1')
    selector.add_argument('--contains', help='substring match, even for references')
    s.add_argument('--dry-run', action='store_true', help='preview affected findings')
    s.add_argument('--remove', action='store_true', help='take the waiver back')
    s = add(sub, 'ask', cmd_ask, 'record a question for the user; the gate of its stage waits '
            'for the answer')
    s.add_argument('text')
    s.add_argument('project', **proj)
    s.add_argument('--stage', choices=STAGES,
                   help="default: the current stage, or a later --rule's stage")
    s.add_argument('--rule', help='the rule it is for; for a finding that looks wrong '
                   'here, say why: the user decides (kh waive) or the design changes')
    s = add(sub, 'answer', cmd_answer, "record the user's answer to a question, in their words")
    s.add_argument('number', type=int)
    s.add_argument('text')
    s.add_argument('project', **proj)
    s = add(sub, 'schema', cmd_schema, 'JSON Schema of an input (project: kicad-harness.toml, '
            'its settings and [intent]; placement: the arguments of ctx.place() in a kh build '
            'program; fp-compare, layout-compare: what those commands read)')
    s.add_argument('kind', choices=('project', 'placement', 'fp-compare', 'layout-compare'))

    sch = add(sub, 'sch', cmd_sch, 'schematic: netlist, ERC, checks, render, BOM, pin maps')
    ss = sch.add_subparsers(dest='sub', required=True, metavar='sub')
    for name, help in (('netlist', 'nets and parts'), ('symbols', 'placed symbols and lib_ids'),
                       ('erc', 'ERC by severity')):
        add(ss, name, cmd_sch, help).add_argument('sch')
    s = add(ss, 'exclude', cmd_sch, 'accept ERC violations on purpose: write them to the '
            "project file's ERC exclusions with a comment (KiCad shows it), then run ERC again")
    s.add_argument('sch')
    s.add_argument('--type', required=True, help="ERC check name as kicad-cli reports it "
                   "('pin_to_pin', 'power_pin_not_driven', ...)")
    s.add_argument('--refs', nargs='+', required=True, help='references the violation names')
    s.add_argument('--match', help='text in the violation or item descriptions (a pin name)')
    s.add_argument('--comment', required=True, help='why it is accepted')
    s = add(ss, 'check', cmd_sch, 'ERC + BOM rules (ratings, package / footprint match, '
            'footprints assigned)')
    s.add_argument('sch')
    s.add_argument('--allow-missing-footprints', action='store_true')
    s.add_argument('--rating-prefixes', default='R,C,L')
    s = add(ss, 'pins', cmd_sch, "every pin of a part: name, function, net")
    s.add_argument('sch')
    s.add_argument('--ref', required=True)
    s = add(ss, 'pinmap', cmd_sch, 'pin map of a part as Markdown')
    s.add_argument('sch')
    s.add_argument('--ref', required=True)
    s.add_argument('-o', '--out', required=True)
    s.add_argument('--title')
    s.add_argument('--intro', default='')
    s = add(ss, 'render', cmd_sch, 'every sheet to SVG: the root, <sheet file>.svg, and '
            '<sheet file>-<sheet name>.svg for each copy of a repeated sheet')
    s.add_argument('sch')
    s.add_argument('-o', '--out', required=True)
    s.add_argument('--root-name', help='file name for the root sheet (default: its file)')
    s.add_argument('--clean', action='store_true', help='remove old SVGs first')
    s = add(ss, 'bom', cmd_sch, 'BOM as Markdown, one table per schematic (SCH::Heading); to a '
            '.csv file as one CSV table')
    s.add_argument('sch', nargs='+')
    s.add_argument('-o', '--out', required=True)
    s.add_argument('--title', help='of the Markdown file')
    s.add_argument('--columns', help='comma-separated: Ref,Value,Footprint,LCSC or any field')
    s = add(ss, 'netdiff', cmd_sch, 'compare two netlists (rule S2): named nets by name, '
            "the ones KiCad named by their pins; exit 1 when they differ")
    s.add_argument('before', help='`sch netlist` output (text or --json) or a .kicad_sch')
    s.add_argument('after')
    s = add(ss, 'fields', cmd_sch, 'rule S3 fields: move a rating, package code or part '
            'number out of Value, show hidden ratings, fill Package from a footprint named '
            'after it (R_0603_1608Metric)')
    s.add_argument('sch')
    s.add_argument('--fix', action='store_true', help='write the changes (changed files only)')
    s.add_argument('--rating-field', default='Rating')
    s.add_argument('--rating-prefixes', default='R,C,L')
    s.add_argument('--package-field', default='Package')
    s.add_argument('--mpn-field', default='MPN', help='field a part number in Value moves to')
    s = add(ss, 'notes', cmd_sch, 'notes of more than one line as \u2022 bullet points '
            '(a title line and indented lines stay)')
    s.add_argument('sch')
    s.add_argument('--fix', action='store_true', help='rewrite them (changed files only)')

    fp = add(sub, 'fp', cmd_fp, 'footprints: inspect, compare with datasheets')
    fs = fp.add_subparsers(dest='sub', required=True, metavar='sub')
    s = add(fs, 'inspect', cmd_fp, 'pads, layers and models of a footprint or a library')
    s.add_argument('lib', help='.pretty folder, .kicad_mod file, or Lib:Name (a stock '
                   'footprint)')
    s.add_argument('name', nargs='?')
    s = add(fs, 'compare', cmd_fp, 'datasheet land pattern / stencil next to each footprint')
    s.add_argument('spec', help='YAML with the footprints and their figures (kh schema '
                   'fp-compare); -: standard input, paths from the current folder')
    s.add_argument('-o', '--out')
    s.add_argument('--only', nargs='+')

    pcb = add(sub, 'pcb', cmd_pcb, 'boards: sync, compare, render, plot, manufacturing files')
    ps = pcb.add_subparsers(dest='sub', required=True, metavar='sub')
    s = add(ps, 'sync', cmd_pcb, 'bring the board of a project up to date with its '
            'schematic, as an edit (kh edit): parts by the identity of their symbols, with their '
            'places, locks and copper kept. A new part, an open net or copper that joins nets '
            'now apart has to be placed and routed first: status needs_repair, exit 1, nothing '
            'written, and sync.handoff in the JSON says what')
    s.add_argument('project', nargs='?', default='.',
                   help='project folder, .kicad_pro, .kicad_pcb or .kicad_sch')
    s.add_argument('--remove', action='append', default=[], metavar='REF', help='take off this '
                   'footprint, which the schematic has no symbol for any more (reference or '
                   'UUID; repeatable): none is taken off without it')
    s.add_argument('--dry-run', action='store_true', help='report the differences and what they '
                   'need, and write nothing')
    s = add(ps, 'straighten', cmd_pcb, 'rule R4: lay each line of tracks that is at an odd '
            'angle or has bends to spare the straighter way that fits, as an edit (kh edit): '
            'between the same pads, vias and branches, on the same layer, and written only when '
            'KiCad finds nothing worse')
    s.add_argument('project', nargs='?', default='.',
                   help='project folder, .kicad_pro, .kicad_pcb or .kicad_sch')
    s.add_argument('--net', action='append', help='only nets matching this KiCad wildcard, '
                   "by full or last name ('*SW*', 'USB_D?'); repeatable")
    s.add_argument('--dry-run', action='store_true', help='report what would change, and write '
                   'nothing')
    s = add(ps, 'necks', cmd_pcb, "rule R0: write the neck-downs a placed board's "
            'pads need under its project file\'s net classes into its custom rules '
            '(<board>.kicad_dru); nothing else changes')
    s.add_argument('pcb')
    s.add_argument('--dry-run', action='store_true', help='check but do not write')
    s = add(ps, 'nets', cmd_pcb, "the routing report's rows (rule R7): each net's class, "
            'the layers of its tracks, their length, its vias, its track widths and zones')
    s.add_argument('pcb')
    s.add_argument('--net', action='append', help='only nets matching this KiCad wildcard, '
                   "by full or last name ('*SW*', 'USB_D?'); repeatable")
    s = add(ps, 'power', cmd_pcb, 'rule R3: solve the load cases of [intent] through the '
            "board's pours, tracks and vias: drop, loss, crowded places, busiest vias and the "
            "board's temperature")
    s.add_argument('root', nargs='?', default='.', help='the project folder')
    s.add_argument('--case', action='append', help='only the load case of this name; repeatable')
    s.add_argument('-o', '--out', help='a folder for a picture of each case')
    s = add(ps, 'fanout', cmd_pcb, 'dogbone fan-out of a BGA: a via half a pitch off each '
            'ball that has a net, away from the package centre, and a track to it; the '
            'outer ring\'s signal balls and balls with copper on them already are left alone')
    s.add_argument('pcb')
    s.add_argument('ref', help='the footprint, e.g. U3')
    s.add_argument('--via', default='0.4/0.25', help='via diameter/drill in mm')
    s.add_argument('--width', type=float, default=0.127, help='dogbone track width, mm')
    s.add_argument('--plane-width', type=float, help='dogbone track width on plane nets, mm '
                   '(default: --width)')
    s.add_argument('--directions', help='JSON file {ball: "NE" | "NW" | "SE" | "SW"}: fan '
                   'out only these balls, each via that way (footprint frame, N up), '
                   'whatever its ring; e.g. from an escape router')
    s.add_argument('--skip-net', action='append', help='a net to leave alone (repeatable)')
    s.add_argument('--surface-rings', type=int, default=1, help='outermost rings whose signal '
                   'balls are tracked out on the surface, no via (default 1; 0: every ball)')
    s.add_argument('--plane-net', action='append', help='a net whose outer balls still get a '
                   'via (repeatable; default: every net with a power pin)')
    s.add_argument('--replace', action='store_true', help="remove the footprint's existing "
                   'dogbones first, then fan out again')
    s.add_argument('--prune', action='store_true', help='only remove the dogbones these '
                   "settings leave out (e.g. the outer ring's signal balls); add none. Both "
                   'keep tracks drawn on from a dogbone')
    s.add_argument('--out', help='board file to write (default: in place)')
    s.add_argument('--dry-run', action='store_true', help='plan but do not save')
    s = add(ps, 'positions', cmd_pcb, 'part positions of a board in board coordinates')
    s.add_argument('pcb')
    s.add_argument('--origin', nargs=2, type=float, default=(100.0, 50.0))
    s = add(ps, 'layout-compare', cmd_pcb, "groups of [intent] as placed on the board, each next "
            "to its datasheet's layout example")
    s.add_argument('project', nargs='?', default='.',
                   help='project folder, .kicad_pro, .kicad_pcb or .kicad_sch')
    s.add_argument('--figures', required=True, metavar='FILE', help='YAML or JSON with the figure '
                   'of each group (kh schema layout-compare); -: standard input')
    s.add_argument('-o', '--out', required=True)
    s.add_argument('--title')
    from .pcb.render import VIEWS
    s = add(ps, 'render', cmd_pcb, '3D render; --model adds model-only parts (REF=path@u,v,z)')
    s.add_argument('pcb')
    s.add_argument('-o', '--out', required=True)
    s.add_argument('--view', nargs='+', choices=sorted(VIEWS), default=['iso'])
    s.add_argument('--model', action='append')
    s.add_argument('--assembly-out', help='where to save the render-only board copy')
    s.add_argument('--origin', nargs=2, type=float, default=(100.0, 50.0))
    s.add_argument('--width', type=int, default=2000)
    s.add_argument('--height', type=int, default=1400)
    s = add(ps, 'plot', cmd_pcb, 'layers to PNG: of a .kicad_pcb (kicad-cli SVG through '
            'inkscape), or of Gerber / drill files, the ones the house gets (a folder, .zip or '
            'file; without --layers the board as made, seen from --side)')
    s.add_argument('pcb', help='.kicad_pcb, or a Gerber folder, .zip or file')
    s.add_argument('--layers', help='e.g. F.Cu,F.Courtyard,Edge.Cuts (needed for a .kicad_pcb)')
    s.add_argument('-o', '--out', required=True)
    s.add_argument('--side', choices=('top', 'bottom'), default='top',
                   help='Gerbers without --layers: the side to show (bottom is mirrored)')
    s.add_argument('--mirror', action='store_true')
    s.add_argument('--width', type=int, default=2200)
    s = add(ps, 'fab', cmd_pcb, "manufacturing files: Gerbers + drill (and a zip), the "
            "assembly BOM and placement (CPL / position) file in the house's columns, "
            'pictures of the Gerbers; checks everything first and writes nothing while an '
            'error would fail the order ([project.fab] in kicad-harness.toml)')
    s.add_argument('project', nargs='?', default='.',
                   help='folder (with kicad-harness.toml), .kicad_pro, or the .kicad_pcb to use')
    s.add_argument('-o', '--out', help='output folder (default: fab.output)')
    s.add_argument('--files', choices=('all', 'order', 'boards'),
                   help='all includes previews, order skips previews, boards skips assembly too')
    s.add_argument('--non-interactive', action='store_true', help='use defaults without prompts')
    s.add_argument('--house', help='jlcpcb, generic, a project profile or hand-solder '
                   '(JLCPCB format with optional LCSC numbers, default unless configured)')
    s.add_argument('--no-assembly', action='store_true', help='bare boards: no BOM / '
                   'placement file, no part number check')
    s.add_argument('--exclude', nargs='+', metavar='REF', help='more refs the house does not '
                   'place (adds to fab.exclude)')
    s.add_argument('--name', help='name the files after this instead of the board file, '
                   'e.g. board-revB (default: fab.name)')
    s.add_argument('--no-preview', action='store_true', help='skip the pictures')
    s.add_argument('--force', action='store_true', help='write the files even when an '
                   'error would fail the order (still exits 1)')
    s.add_argument('--verify', action='store_true', help='write nothing: make the files again '
                   'in a scratch folder and say whether the output folder holds the same '
                   '(dates left out); exits 1 when not')

    cad = add(sub, 'cad', cmd_cad, '3D models with FreeCAD')
    cs = cad.add_subparsers(dest='sub', required=True, metavar='sub')
    s = add(cs, 'run', cmd_cad, 'run a script under freecadcmd with kicad-harness importable')
    s.add_argument('script')
    s.add_argument('args', nargs='*')

    ag = add(sub, 'agent', cmd_agent, 'the kicad-harness skill for coding agents')
    gs = ag.add_subparsers(dest='sub', required=True, metavar='sub')
    s = add(gs, 'install', cmd_agent, 'install the skill (Claude Code: ~/.claude/skills; '
            'Codex: ~/.agents/skills; --project for the repo, plus AGENTS.md for Codex)')
    s.add_argument('agent', choices=('claude', 'codex'))
    s.add_argument('--project', nargs='?', const='.', help='install into this repo instead')
    s.add_argument('--dest', help='exact folder to write the skill to')
    s.add_argument('--hooks', action='store_true', help="also add the harness hooks, which hold "
                   "the agent to the gates (see `kh agent hooks`)")
    s.add_argument('--command', default='kh', help='how the hooks run kh (default: kh on '
                   'PATH; e.g. .venv/bin/kh)')
    s = add(gs, 'hooks', cmd_agent, "add the harness hooks to Claude Code's settings.json "
            "(~/.claude/settings.json; --project: the repo's .claude/settings.json) or to Codex's "
            "hooks.json (~/.codex; --project: the repo's .codex), where you approve them under "
            '/hooks')
    s.add_argument('agent', choices=('claude', 'codex'))
    s.add_argument('--project', nargs='?', const='.', help='the repo to add them to')
    s.add_argument('--command', default='kh', help='how the hooks run kh (default: kh on '
                   'PATH; e.g. .venv/bin/kh)')
    s.add_argument('--remove', action='store_true', help='take the hooks out again')
    s = add(gs, 'hook', cmd_agent, "run one hook: the agent's event JSON on stdin, the "
            'reply on stdout (what the installed hooks call)')
    s.add_argument('event', choices=HOOK_EVENTS)
    s.add_argument('--agent', choices=('claude', 'codex'), default='claude')
    s = add(gs, 'show', cmd_agent, 'print a skill file (SKILL.md, rules.md, api.md, ...)')
    s.add_argument('file', nargs='?', default='SKILL.md')
    return p


def main(argv=None):
    args = parser().parse_args(argv, namespace=argparse.Namespace(json=False))
    chosen = getattr(args, 'kicad_cli', None)
    unheld(args)
    try:
        with nullcontext() if chosen is None else use_kicad_cli(chosen):
            return args.func(args)
    except (ToolMissing, PermissionError, UnsupportedSchema) as e:
        return fail(args, e, 2)
    except (FileNotFoundError, FileExistsError, ValueError, RuntimeError, KeyError) as e:
        return fail(args, e, 1)


DESIGNING = ('init', 'build', 'edit', 'check', 'review', 'stage', 'confirm', 'status')


def unheld(args):
    """Say, on stderr, that a command of design work runs in a Codex session that no hook of ours
    has run in: not installed, or not approved, which Codex passes over in silence."""
    thread = os.environ.get('CODEX_THREAD_ID')
    if not thread or args.cmd not in DESIGNING:
        return
    from .harness import work
    if not work.known(thread):
        print('kh: no kicad-harness hook has run in this Codex session, so nothing holds it to the '
              'gates. Tell the user: `kh agent hooks codex --project .` installs the hooks, and '
              'Codex runs them once they are trusted under /hooks.', file=sys.stderr)


def fail(args, e, code):
    msg = str(e) if not isinstance(e, KeyError) else f'not found: {e}'
    if getattr(args, 'json', False):
        json.dump(dict(error=type(e).__name__, message=msg, **getattr(e, 'details', {})),
                  sys.stdout, indent=2)
        sys.stdout.write('\n')
    else:
        print(f'kh: {msg}', file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
