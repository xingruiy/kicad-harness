"""Claude Code and Codex hooks: the harness run by the agent's own tool calls.

`kh agent hooks claude` writes them into .claude/settings.json, `kh agent hooks codex` into
.codex/hooks.json; the agent then runs `kh agent hook EVENT` with the event's JSON on stdin, and
reads the JSON it prints:

- session-start (SessionStart): where each KiCad project stands, as context; records the
  fingerprints the session starts from;
- prompt (UserPromptSubmit): the open questions, so an answer gets recorded;
- pre-tool (PreToolUse on Edit|Write|MultiEdit): denies a Write over an existing KiCad
  file (P3: it loses what was edited in KiCad) and a new top-level folder outside the
  project layout;
- post-tool (PostToolUse, same tools): a KiCad file that no longer parses, and errors in a
  project footprint just written, go back to the agent;
- stop (Stop): checks the stages whose files the session changed, up to the current
  stage (a later stage only when files no earlier stage covers changed: work ahead on the
  schematic is checked, routing and fab are not while the board is being placed), and
  keeps the agent working while they have errors nobody waived, unless it just asked the
  user something, or it was sent back MAX_BLOCKS times since the last prompt.  Work the
  current stage has yet to do (rules.Finding.unfinished: unrouted nets while routing)
  is noted, not sent back: it blocks the stage's gate.  A design that went on past gates it never
  passed in this session (ahead()) is sent back too, with all that blocks them.

Codex runs commands and patches where Claude Code edits files, so its hooks (`--agent codex`)
hold a session to the projects that its own calls name, wherever they are (harness.work), and
post-tool takes in each new one with the rules it is held to.

Every hook does nothing outside a kicad-harness project and always exits 0 (exit 2 would
make Claude Code block on stderr): what it decides is in the JSON.  They write nothing in a
project: what a session started from is kept with the other records (harness.state).  In a
project whose settings don't read (of another schema_version, say) session-start says so,
and the others only keep its KiCad files from being overwritten or broken.
"""
import json
import os
import re

from .. import rules
from ..project import config_root, load
from ..rules import STAGES
from . import gates as G, inputs, state as S, work as W

EVENTS = {'session-start': 'SessionStart', 'prompt': 'UserPromptSubmit',
          'pre-tool': 'PreToolUse', 'post-tool': 'PostToolUse', 'stop': 'Stop'}
MATCHER = 'Edit|Write|MultiEdit'
AGENTS = ('claude', 'codex')
CODEX_MATCHER = {'PreToolUse': '^apply_patch$', 'PostToolUse': '^(Bash|apply_patch)$'}
PAGES = {'placement': 'placement.md', 'routing': 'routing.md'}   # to read before that stage's work
TIMEOUT = {'Stop': 600}             # seconds; the others 60
MAX_BLOCKS = 3
MAX_LISTED = 15
KICAD_FILES = ('.kicad_sch', '.kicad_pcb', '.kicad_pro', '.kicad_sym')
SEXPR_FILES = ('.kicad_sch', '.kicad_pcb', '.kicad_sym', '.kicad_mod')
SEXPR_NAMES = ('fp-lib-table', 'sym-lib-table')
LAYOUT_DIRS = ('datasheets', 'docs', 'library', 'fab')
SKIP_DIRS = ('node_modules', 'venv', '__pycache__')
SCAN_DEPTH = 4


# ------------------------------------------------------------------ helpers
def tool_path(data):
    ti = data.get('tool_input') or {}
    path = ti.get('file_path') or ti.get('notebook_path')
    if not path:
        return None
    return os.path.abspath(os.path.join(data.get('cwd') or os.getcwd(), path))


def project_roots(data):
    """The kicad-harness projects a session works on: the one holding cwd, else those
    below it (a few levels down)."""
    cwd = os.path.abspath(data.get('cwd') or os.getcwd())
    r = config_root(cwd)
    if r:
        return [r]
    from ..project import config_file
    out = []
    base = cwd.rstrip(os.sep).count(os.sep)
    for d, dirs, _ in os.walk(cwd):
        if config_file(d):
            out.append(d)
            dirs[:] = []
            continue
        if d.count(os.sep) - base >= SCAN_DEPTH:
            dirs[:] = []
        dirs[:] = sorted(x for x in dirs if not x.startswith('.') and x not in SKIP_DIRS
                         and not x.endswith('-backups'))
    return out


def loaded(root):
    """(the Project at root or None, why it doesn't load)."""
    try:
        return load(root), None
    except (ValueError, OSError) as e:
        return None, str(e)


def projects(data, agent='claude'):
    """The projects a session works on that load."""
    return [p for p, _ in map(loaded, session_roots(data, agent)) if p]


def label(root):
    """How messages name a project: its path from here, or its folder name when here."""
    rel = os.path.relpath(root)
    return os.path.basename(os.path.abspath(root)) if rel == '.' else rel


def edits(data):
    """[(path, whether it is written whole)] of the files a tool call writes: one of Claude
    Code's, or each that a patch of Codex's names."""
    if data.get('tool_name') != 'apply_patch':
        path = tool_path(data)
        return [(path, data.get('tool_name') == 'Write')] if path else []
    cwd = data.get('cwd') or os.getcwd()
    rows = W.patched((data.get('tool_input') or {}).get('command'))
    return [(os.path.abspath(os.path.join(cwd, name)), how != 'update') for name, how in rows
            if how != 'delete']


def look_below(data):
    """Note how far the projects below a Codex session's folder have come; their names."""
    cwd = os.path.abspath(data.get('cwd') or os.getcwd())
    if config_root(cwd):
        return []
    out, sid = [], data.get('session_id')
    work = W.read(sid)
    seen = work.setdefault('seen', {})
    for root in W.below(cwd):
        p, _ = loaded(root)
        if p:
            seen.setdefault(root, W.reach(p))
            out.append(f'{label(root)} (stage {S.State.load(p).stage})')
    W.write(sid, work)
    return out


def session_roots(data, agent):
    """The project roots a session is held to."""
    if agent != 'codex':
        return project_roots(data)
    mine = config_root(os.path.abspath(data.get('cwd') or os.getcwd()))
    roots = [mine] if mine else []
    roots += [r for r in W.read(data.get('session_id'))['roots']
              if r != mine and _config_file(r)]
    return roots


def _config_file(root):
    from ..project import config_file
    return config_file(root)


def errors(n):
    return f'{n} error' + ('' if n == 1 else 's')


def session_file(sid):
    sid = re.sub(r'[^A-Za-z0-9_.-]', '_', sid or 'none')[:80]
    return f'session-{sid}.json'


def read_session(p, sid):
    return S.read_json(S.cache_path(p, session_file(sid)), None)


def write_session(p, sid, data):
    """False when it can't be kept: the stop hook has nothing to compare with then."""
    return S.write_cache(p, session_file(sid), data)


def new_session(p):
    """A session record: where the project's files stood when it started."""
    return dict(started=S.now(), prompt_at=S.now(), blocks=0, reach=W.reach(p),
                mode=p.config.harness.stop,
                baseline=inputs.fingerprints(p), own=inputs.fingerprints(p, own=True))


def take_in(p, sid, began, reach=None):
    """Hold a session to a project that its own command changed: from nothing when the session
    made it, else from what is older than the session; reach: how far it had come at the start."""
    if read_session(p, sid) is not None:
        return
    sess = new_session(p)
    sess['started'] = S.stamp(began)
    empty = inputs.no_files(p)
    if W.new(p.root, began):
        sess.update(baseline=empty, own=dict(empty), reach=STAGES[0], mode='block')
    else:
        late = [s for s in STAGES if any(W._ctime(f) >= began for f in inputs.files(p, s))]
        for k in ('baseline', 'own'):
            sess[k] = {s: empty[s] if s in late else v for s, v in sess[k].items()}
        sess['reach'] = reach or sess['reach']
    write_session(p, sid, sess)


def context(event, text):
    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}


def deny(reason):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                   'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


# ------------------------------------------------------------------ events
def session_start(data, agent='claude'):
    from . import status, status_text
    sid = data.get('session_id')
    fresh = data.get('source') in ('startup', 'clear')
    parts, others = [], []
    if agent == 'codex':
        W.begin(sid, fresh)
        others = look_below(data)
    for root in session_roots(data, agent):
        p, why = loaded(root)
        if p is None:
            parts.append(f'{label(root)}: can\'t be used as it is; change nothing in it before '
                         f'the user has decided what to do:\n{why}')
            continue
        # resume / compact: the same session goes on, and so does what it changed
        kept = True
        if read_session(p, sid) is None or fresh:
            kept = write_session(p, sid, new_session(p))
        s = status(p)
        parts.append(status_text(s) + ('' if kept else (
            f'\n  Nothing can be recorded in {S.folder(p)}: ending a turn checks nothing. Set '
            f'{S.ENV} to a folder that can be written.')) + '\n  Rules of the ' + s['stage']
            + ' stage:\n' + '\n'.join(f'    {r}' for r in s['rules']))
    if others:
        parts.append('  Projects below this folder: ' + ', '.join(others[:MAX_LISTED]) + (
            f' and {len(others) - MAX_LISTED} more' if len(others) > MAX_LISTED else ''))
    if not parts:
        return {}
    return context('SessionStart', (
        'kicad-harness: the KiCad projects here follow the kicad-harness skill, and hooks '
        'enforce it: ending a turn runs the checks of the stages you changed.\n'
        + '\n'.join(parts) +
        '\nPer stage: kh check <project> --through STAGE (it and the ones before it, as the gate); '
        'for each confirm-rule kh confirm ID --how "<evidence>"; then kh stage next (it '
        'reuses that check while nothing changed).  Put questions to the user with kh ask '
        '"..." and end your turn; record their answer with kh answer N "...".  Waive (kh '
        'waive ID --reason) only what the user accepted.'))


def prompt(data, agent='claude'):
    sid = data.get('session_id')
    if agent == 'codex' and W.known(sid):
        W.write(sid, {**W.read(sid), 'blocks': 0})
    lines = []
    for p in projects(data, agent):
        sess = read_session(p, sid) or new_session(p)
        sess.update(prompt_at=S.now(), blocks=0)
        write_session(p, sid, sess)
        for q in S.State.load(p).open_questions():
            lines.append(f'  #{q["id"]} ({label(p.root)}, {q["stage"]}): {q["text"]}')
    if not lines:
        return {}
    return context('UserPromptSubmit', (
        'kicad-harness: open questions to the user:\n' + '\n'.join(lines) +
        '\nIf this message answers one, record the answer in the user\'s words: '
        'kh answer N "..." (in that project).'))


def layout_ok(p, top):
    kd = os.path.relpath(p.kicad_dir, p.root).split(os.sep)[0]
    return (top in LAYOUT_DIRS or top.startswith('.') or top.endswith('-backups')
            or top == kd or top in p.config.harness.dirs)


def pre_tool(data, agent='claude'):
    for path, whole in edits(data):
        why = refused(path, whole)
        if why:
            return deny('kicad-harness' + why)
    return {}


def refused(path, whole):
    """Why a file may not be written so, or None."""
    root = config_root(path)
    if not root or not whole:
        return None
    if path.endswith(KICAD_FILES) and os.path.exists(path):
        return (f' (rule P3): writing {os.path.relpath(path, root)} whole would replace what was '
                'edited in KiCad.  Change it in place: `kh edit`, or an Edit of the lines that '
                'change.')
    p, _ = loaded(root)
    if p is None:
        return None
    rel = os.path.relpath(path, root)
    top, *rest = rel.split(os.sep)
    if rest and not rel.startswith('..') and not os.path.isdir(os.path.join(root, top)) \
            and not layout_ok(p, top):
        return (f': {top}/ is not part of the project layout ({", ".join(LAYOUT_DIRS)}, the KiCad '
                'folder).  A program for kh build or kh edit goes to its standard input and is '
                'not kept; put other files where the layout says (kicad-harness skill, "Start").  '
                'If the user wants this folder, add it to [project.harness] dirs in '
                f'{os.path.basename(_config(root))}.')
    return None


def _config(root):
    from ..project import config_file
    return config_file(root) or 'kicad-harness.toml'


def parse_problem(path):
    """Why a KiCad file no longer reads, or None."""
    try:
        text = open(path, encoding='utf-8').read()
    except (OSError, UnicodeDecodeError) as e:
        return str(e)
    try:
        if path.endswith('.kicad_pro'):
            json.loads(text)
        else:
            from ..sexpr import parse
            parse(text)
    except Exception as e:                    # ValueError, IndexError, AssertionError
        return f'{type(e).__name__}: {e}' if str(e) else type(e).__name__
    return None


def post_tool(data, agent='claude'):
    paths = [path for path, _ in edits(data)]
    if data.get('tool_name') == 'Bash':
        command = (data.get('tool_input') or {}).get('command')
        paths = [] if not isinstance(command, str) or W.reads_only(command) else W.named(
            command, os.path.abspath(data.get('cwd') or os.getcwd()))
    said = [x for x in map(after_edit, paths) if x]
    said += taken_in(data, paths) if agent == 'codex' else []
    wrong = [x['reason'] for x in said if 'reason' in x]
    if wrong:
        return {'decision': 'block', 'reason': '\n\n'.join(wrong)}
    notes = [x['hookSpecificOutput']['additionalContext'] for x in said]
    return context('PostToolUse', '\n\n'.join(notes)) if notes else {}


def after_edit(path):
    """What is wrong with a file just written: a reply, or {}."""
    root = config_root(path)
    if not root or not os.path.isfile(path):
        return {}
    name = os.path.basename(path)
    if path.endswith(SEXPR_FILES + ('.kicad_pro',)) or name in SEXPR_NAMES:
        why = parse_problem(path)
        if why:
            return {'decision': 'block', 'reason': (
                f'kicad-harness: {os.path.relpath(path)} no longer parses ({why}); KiCad '
                'will not open it.  Fix the edit (balanced parentheses, quoted strings), or '
                'restore the file from git and change it again.')}
    p, _ = loaded(root)
    if p and path.endswith('.kicad_mod') and os.path.abspath(path).startswith(p.library + os.sep):
        fp = os.path.splitext(name)[0]
        st = S.State.load(p)
        rep = G.annotate(G.run_checks(p, ['footprints']), st, {})
        mine = [f for f in rep.findings if (f':{fp}:' in f.message)
                and not f.waived]
        errs = [f for f in mine if f.severity == 'error']
        if errs:
            return {'decision': 'block', 'reason': 'kicad-harness: footprint check:\n' +
                    '\n'.join(f'  {f.rule}: {f.message}' for f in errs[:MAX_LISTED])}
        if mine:
            return context('PostToolUse', 'kicad-harness: footprint check:\n' + '\n'.join(
                f'  {f.severity} {f.rule}: {f.message}' for f in mine[:MAX_LISTED]))
    return {}


def taken_in(data, paths):
    """Replies for the projects and the loose KiCad files that a call of Codex's just made its
    session's work (harness.work)."""
    if not paths:
        return []
    sid, cwd = data.get('session_id'), os.path.abspath(data.get('cwd') or os.getcwd())
    work = W.read(sid)
    out = []
    for root in W.projects_at(paths):
        if root in work['roots'] or not W.changed(root, work['began']):
            continue
        p, why = loaded(root)
        work['roots'].append(root)
        if p is None:
            out.append(context('PostToolUse', f'kicad-harness: {label(root)}: {why}'))
        else:
            take_in(p, sid, work['began'], work.get('seen', {}).get(root))
            out.append(context('PostToolUse', held_to(p)))
    loose = [f for f in W.strays_at(paths, work['began'], cwd) if f not in work['strays']]
    if loose:
        work['strays'] += loose
        out.append(context('PostToolUse', no_project(loose)))
    if out:
        W.write(sid, work)
    return out


def held_to(p):
    """What a session is told of a project it has begun to work on."""
    st = S.State.load(p)
    return (
        f'kicad-harness: {label(p.root)} is now this session\'s work and is held to its gates; it '
        f'is at the {st.stage} stage.  Follow the kicad-harness skill.  What it does not leave '
        'open:\n'
        '  - Declare the requirements in [intent] before the board: groups with the pins their '
        'parts serve, zones, thermal, nets (kh schema project).\n'
        '  - Read placement.md before placing and routing.md before routing (kh agent show '
        'placement.md).\n'
        '  - Pass each gate before the next stage\'s work: kh check, kh confirm ID --how '
        '"<evidence>" for what you really checked, kh stage next.\n'
        '  - What only the user can decide: kh ask, then end your turn.\n'
        'A turn that ends with errors, or with the design ahead of its gates, is sent back.  The '
        f'records are kept in {S.folder(p)}: where a sandbox stops kh from writing there, ask to '
        'run that command outside it.')


def no_project(files):
    names = ', '.join(os.path.relpath(f) for f in files[:3]) + (
        f' and {len(files) - 3} more' if len(files) > 3 else '')
    return (f'kicad-harness: {names}: a KiCad design here is a kicad-harness project.  Run kh init '
            'in its folder (or make it with kh build), and follow the kicad-harness skill.')


def standing(st, since):
    """The stage a project really stands at.  A jump ahead (kh stage set) in this session counts
    once the user answered a question in it: past a gate is theirs to say."""
    if any(q.get('answered') and q['answered'] >= since and q.get('heard') is not False
           for q in st.questions):
        return st.stage
    skipped = [h['detail']['from'] for h in st.data['history']
               if h['event'] == 'stage-set' and h['at'] >= since]
    return min((s for s in skipped if s not in st.done), default=st.stage, key=STAGES.index)


def ahead(p, st, sess):
    """The last stage whose gate the session's work calls for, or None.  Work of a stage beyond
    where the project stands, that the design had not come to when the session began, calls for
    every gate before it; copper laid at the routing stage calls for the routing gate."""
    now, at = W.reach(p), standing(st, sess['started'])
    n = STAGES.index(now)
    if n > max(STAGES.index(at), STAGES.index(sess.get('reach', now))):
        return STAGES[n - 1]
    return 'routing' if now == at == 'routing' else None


def stop(data, agent='claude'):
    sid = data.get('session_id')
    reasons, notes = [], []
    for p in projects(data, agent):
        reason, more = ending(p, sid, agent)
        reasons += [reason] if reason else []
        notes += more
    if agent == 'codex':
        reason, more = beside(data)
        reasons += [reason] if reason else []
        notes += more
    out = {}
    if reasons:
        out.update(decision='block', reason='\n\n'.join(reasons))
    if notes:
        out['systemMessage'] = 'kicad-harness: ' + '; '.join(notes)
    return out


def ending(p, sid, agent):
    """(why a turn can't end with project p as it is, or None; notes for the user)."""
    sess = read_session(p, sid)
    if sess is None:                         # hooks added mid-session: start from here
        write_session(p, sid, new_session(p))
        return None, []
    # an agent that writes by commands could turn this off as well as pass it
    mode = sess.get('mode', p.config.harness.stop) if agent == 'codex' else p.config.harness.stop
    if mode == 'off':
        return None, []
    fps, own = inputs.fingerprints(p), inputs.fingerprints(p, own=True)
    base, base_own = sess.get('baseline', {}), sess['own']
    st = S.State.load(p)
    if sess.get('blocks') and sess.get('blocked_at', st.stage) != st.stage:
        sess['blocks'] = 0                   # a gate passed since: it gets on
    # a later stage waits for its gate unless its own files changed: placing a board
    # changes the routing and fab files too, and unrouted nets are no error yet
    reached = G.upto(st.stage)
    dirty = [s for s in STAGES if fps.get(s) != base.get(s)
             and (s in reached or own.get(s) != base_own.get(s))]
    due = ahead(p, st, sess) if sess.get('blocks') or fps != sess.get('seen') else None
    if not dirty and not due:
        return None, []
    look = [s for s in STAGES if s in dirty or due and s in G.upto(due)]
    hashes = inputs.hashes(p, STAGES if due else look)
    rep = G.annotate(G.run_checks(p, look), st, hashes)
    # work the current stage has yet to do (unrouted nets while routing) waits for its
    # gate; an earlier stage's is an error like any other
    stage_of = {r.id: r.stage for r in rules.catalogue()}
    todo_here = [f for f in rep.findings if f.severity == 'error' and not f.waived
                 and f.unfinished and stage_of.get(f.rule) == st.stage]
    errs = [f for f in rep.findings if f.severity == 'error' and not f.waived
            and f not in todo_here]
    rel, notes = label(p.root), []
    if todo_here:
        notes.append(f'{rel}: still to do before kh stage next: '
                     + '; '.join(f'{f.rule}: {f.message}' for f in todo_here[:3]))
    if not errs:
        sess['baseline'] = {**base, **{s: fps[s] for s in dirty}}
        sess['own'] = {**base_own, **{s: own[s] for s in dirty}}
        gate = G.gate(p, st, due, report=rep, hashes=hashes) if due else None
        # past a gate, or at one with all the work before it done
        if gate and (due != W.reach(p) or not (gate.ok or todo_here)):
            what = f'the design ahead of its gates (up to {due})'
            reason = unpassed(p, st, due, gate, standing(st, sess['started']))
        else:
            sess['seen'] = fps
            write_session(p, sid, sess)
            todo = [r.id for r in rep.open_confirms() if r.stage == st.stage]
            if todo:
                notes.append(f'{rel}: {st.stage} checks pass; to confirm before '
                             f'kh stage next: {" ".join(todo)}')
            return None, notes
    else:
        listed = '\n'.join(f'  {f.rule}: {f.message}' + (f' ({f.where})' if f.where else '')
                           for f in errs[:MAX_LISTED])
        more = f'\n  ... {len(errs) - MAX_LISTED} more' if len(errs) > MAX_LISTED else ''
        what = f'{errors(len(errs))} in {", ".join(look)}'
        reason = (
            f'kicad-harness: {rel}: this session changed the {", ".join(dirty or look)} files and '
            f'their checks find {errors(len(errs))}:\n{listed}{more}\n'
            'Fix them; or, if the user accepted one, kh waive RULE --reason "..." '
            '[--match TEXT]; or, if a finding is wrong for this design, ask the user '
            '(kh ask --rule RULE "...") instead of bending the design to it, and end your '
            'turn.' + (f'\nThe design has come to {W.reach(p)} while the project stands at the '
                       f'{st.stage} stage: next come the gates up to {due} (kh stage next).'
                       if due and due != st.stage else ''))
    asked = [q for q in st.open_questions() if q['asked'] >= sess.get('prompt_at', '')]
    if mode == 'warn' or asked:
        notes.append(f'{rel}: {what}' + (' (waiting on the user\'s answer)' if asked else ''))
    elif sess.get('blocks', 0) >= MAX_BLOCKS:
        notes.append(f'{rel}: ending the turn with {what} after {MAX_BLOCKS} tries (kh check '
                     f'{os.path.relpath(p.root)})')
    else:
        sess.update(blocks=sess.get('blocks', 0) + 1, blocked_at=st.stage)
        write_session(p, sid, sess)
        return reason, notes
    sess['seen'] = fps
    write_session(p, sid, sess)
    return None, notes


def unpassed(p, st, due, gate, at):
    """What an agent is told whose work went past gates; at: where the project really stands."""
    now = W.reach(p)
    rows = [f'  {b.stage} {b.rule or b.kind}: {b.message}\n      -> {b.fix}'
            for b in gate.blockers[:MAX_LISTED]]
    if len(gate.blockers) > MAX_LISTED:
        rows.append(f'  ... {len(gate.blockers) - MAX_LISTED} more (kh stage next --dry-run)')
    pages = [page for s, page in PAGES.items() if STAGES.index(s) <= STAGES.index(now)]
    return (
        f'kicad-harness: {label(p.root)}: the design has come to {now}, and the project stands at '
        f'the {at} stage with '
        + ('its gate' if due == at else f'the gates up to {due}') + ' not passed.'
        + ('  kh stage set went past gates in this session: only the user can allow that (kh ask). '
           f'Go back with kh stage set {at}.' if at != st.stage else '') + '\n'
        + ('\n'.join(rows) or '  nothing blocks them') + '\nWork through them, then kh stage next'
        + ('' if due == now else f' --to {now}') + '.'
        + (f'  Read {" and ".join(pages)} first if you have not (kh agent show {pages[-1]}).'
           if pages else '')
        + '  Confirm only what you checked, with its evidence.  Where a gate needs the user, '
        'kh ask "..." and end your turn.')


def beside(data):
    """(why a turn of Codex's can't end over KiCad files that are in no project, or None; notes on
    the projects that changed below cwd without a call of this session that names them)."""
    from ..project import config_file
    sid = data.get('session_id')
    work, mine, notes = W.read(sid), set(session_roots(data, 'codex')), []
    for root in [r for r in work.get('seen', {}) if r not in mine]:
        if root not in work.get('noted', []) and W.changed(root, work['began']):
            notes.append(f'{label(root)} changed during this session, by no command that names '
                         'it: not checked')
            work.setdefault('noted', []).append(root)
            W.write(sid, work)
    loose = [f for f in work['strays'] if os.path.exists(f) and not config_root(f)
             and not config_file(os.path.dirname(f))]
    if not loose:
        return None, notes
    if work.get('blocks', 0) >= MAX_BLOCKS:
        return None, [*notes, f'{os.path.relpath(loose[0])} is in no kicad-harness project']
    W.write(sid, {**work, 'blocks': work.get('blocks', 0) + 1})
    return no_project(loose), notes


HANDLERS = {'session-start': session_start, 'prompt': prompt, 'pre-tool': pre_tool,
            'post-tool': post_tool, 'stop': stop}


def run(event, data, agent='claude'):
    """The JSON reply to one hook event (a dict; {} when there is nothing to say)."""
    if event not in HANDLERS:
        raise ValueError(f'no hook event {event!r}; events: {", ".join(HANDLERS)}')
    return HANDLERS[event](data or {}, agent)


# ------------------------------------------------------------------ settings.json, hooks.json
def is_ours(hook):
    cmd = hook.get('command', '') if isinstance(hook, dict) else ''
    head, sep, ev = cmd.rpartition(' agent hook ')
    return bool(sep) and ev.split()[:1] != [] and ev.split()[0] in EVENTS


def entries(command='kh', agent='claude'):
    """{the agent's event: [matcher group]} running `command agent hook EVENT`.  command
    goes to the shell as given, so "$CLAUDE_PROJECT_DIR/.venv/bin/kh" works."""
    out = {}
    for ev, name in EVENTS.items():
        run = {'type': 'command', 'command': f'{command} agent hook {ev}',
               'timeout': TIMEOUT.get(name, 60)}
        if agent == 'codex':
            # installed for every folder, it must never stop work by failing: exit 2, which an
            # older kh gives for what it doesn't know, would block each prompt and patch
            run['command'] += ' --agent codex || exit 1'
            if name == 'Stop':
                run['statusMessage'] = 'kicad-harness: checking the boards you changed'
        group = {'hooks': [run]}
        matcher = CODEX_MATCHER.get(name) if agent == 'codex' else MATCHER
        if name in ('PreToolUse', 'PostToolUse'):
            group = {'matcher': matcher, **group}
        out[name] = [group]
    return out


def merge(settings, command='kh', remove=False, agent='claude'):
    """settings (a dict from settings.json) with these hooks added (or removed); every
    other hook is kept, and adding twice changes nothing."""
    settings = json.loads(json.dumps(settings or {}))
    hooks = settings.setdefault('hooks', {})
    for name in EVENTS.values():
        groups = []
        for g in hooks.get(name, []):
            kept = [h for h in g.get('hooks', []) if not is_ours(h)]
            if kept:
                groups.append({**g, 'hooks': kept})
        if not remove:
            groups += entries(command, agent)[name]
        if groups:
            hooks[name] = groups
        else:
            hooks.pop(name, None)
    if not hooks:
        settings.pop('hooks')
    return settings


def install(path, command='kh', remove=False, agent='claude'):
    """Add (or remove) the hooks in the settings file at path; returns path."""
    data = {}
    if os.path.exists(path):
        try:
            data = json.load(open(path, encoding='utf-8'))
        except ValueError as e:
            raise ValueError(f'{path} is not valid JSON ({e}): not touching it') from e
    new = merge(data, command, remove, agent)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(new, f, indent=2)
        f.write('\n')
    return path
