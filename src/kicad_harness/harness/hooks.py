"""Claude Code hooks: the harness run by the agent's own tool calls.

`kh agent hooks claude` writes them into .claude/settings.json; Claude Code then runs
`kh agent hook EVENT` with the event's JSON on stdin, and reads the JSON it prints:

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
  is noted, not sent back: it blocks the stage's gate.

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
from . import gates as G, inputs, state as S

EVENTS = {'session-start': 'SessionStart', 'prompt': 'UserPromptSubmit',
          'pre-tool': 'PreToolUse', 'post-tool': 'PostToolUse', 'stop': 'Stop'}
MATCHER = 'Edit|Write|MultiEdit'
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


def projects(data):
    """The projects a session works on that load."""
    return [p for p, _ in map(loaded, project_roots(data)) if p]


def label(root):
    """How messages name a project: its path from here, or its folder name when here."""
    rel = os.path.relpath(root)
    return os.path.basename(os.path.abspath(root)) if rel == '.' else rel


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
    return dict(started=S.now(), prompt_at=S.now(), blocks=0,
                baseline=inputs.fingerprints(p), own=inputs.fingerprints(p, own=True))


def context(event, text):
    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}


def deny(reason):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                   'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


# ------------------------------------------------------------------ events
def session_start(data):
    from . import status, status_text
    sid = data.get('session_id')
    parts = []
    for root in project_roots(data):
        p, why = loaded(root)
        if p is None:
            parts.append(f'{label(root)}: can\'t be used as it is; change nothing in it before '
                         f'the user has decided what to do:\n{why}')
            continue
        # resume / compact: the same session goes on, and so does what it changed
        kept = True
        if read_session(p, sid) is None or data.get('source') in ('startup', 'clear'):
            kept = write_session(p, sid, new_session(p))
        s = status(p)
        parts.append(status_text(s) + ('' if kept else (
            f'\n  Nothing can be recorded in {S.folder(p)}: ending a turn checks nothing. Set '
            f'{S.ENV} to a folder that can be written.')) + '\n  Rules of the ' + s['stage']
            + ' stage:\n' + '\n'.join(f'    {r}' for r in s['rules']))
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


def prompt(data):
    sid = data.get('session_id')
    lines = []
    for p in projects(data):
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


def pre_tool(data):
    path = tool_path(data)
    root = path and config_root(path)
    if not root:
        return {}
    tool = data.get('tool_name', '')
    if tool == 'Write' and path.endswith(KICAD_FILES) and os.path.exists(path):
        return deny(
            f'kicad-harness (rule P3): writing {os.path.relpath(path, root)} whole would '
            'replace what was edited in KiCad.  Change it in place: `kh edit`, or an Edit of '
            'the lines that change.')
    p, _ = loaded(root)
    if p is None:
        return {}
    rel = os.path.relpath(path, root)
    parts = rel.split(os.sep)
    if tool == 'Write' and not rel.startswith('..') and len(parts) > 1:
        top = parts[0]
        if not os.path.isdir(os.path.join(root, top)) and not layout_ok(p, top):
            return deny(
                f'kicad-harness: {top}/ is not part of the project layout ('
                f'{", ".join(LAYOUT_DIRS)}, the KiCad folder).  A program for kh build or kh '
                'edit goes to its standard input and is not kept; put other files where the '
                'layout says (kicad-harness skill, "Start").  If the user wants this folder, '
                f'add it to [project.harness] dirs in {os.path.basename(_config(root))}.')
    return {}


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


def post_tool(data):
    path = tool_path(data)
    root = path and config_root(path)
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


def stop(data):
    sid = data.get('session_id')
    reasons, notes = [], []
    for p in projects(data):
        mode = p.config.harness.stop
        sess = read_session(p, sid)
        if sess is None:                     # hooks added mid-session: start from here
            write_session(p, sid, new_session(p))
            continue
        if mode == 'off':
            continue
        fps, own = inputs.fingerprints(p), inputs.fingerprints(p, own=True)
        base, base_own = sess.get('baseline', {}), sess['own']
        st = S.State.load(p)
        # a later stage waits for its gate unless its own files changed: placing a board
        # changes the routing and fab files too, and unrouted nets are no error yet
        reached = G.upto(st.stage)
        dirty = [s for s in STAGES if fps.get(s) != base.get(s)
                 and (s in reached or own.get(s) != base_own.get(s))]
        if not dirty:
            continue
        rep = G.annotate(G.run_checks(p, dirty), st, inputs.hashes(p, dirty))
        # work the current stage has yet to do (unrouted nets while routing) waits for its
        # gate; an earlier stage's is an error like any other
        stage_of = {r.id: r.stage for r in rules.catalogue()}
        todo_here = [f for f in rep.findings if f.severity == 'error' and not f.waived
                     and f.unfinished and stage_of.get(f.rule) == st.stage]
        errs = [f for f in rep.findings if f.severity == 'error' and not f.waived
                and f not in todo_here]
        rel = label(p.root)
        if todo_here:
            notes.append(f'{rel}: still to do before kh stage next: '
                         + '; '.join(f'{f.rule}: {f.message}' for f in todo_here[:3]))
        if not errs:
            sess['baseline'] = {**base, **{s: fps[s] for s in dirty}}
            sess['own'] = {**base_own, **{s: own[s] for s in dirty}}
            write_session(p, sid, sess)
            todo = [r.id for r in rep.open_confirms() if r.stage == st.stage]
            if todo:
                notes.append(f'{rel}: {st.stage} checks pass; to confirm before '
                             f'kh stage next: {" ".join(todo)}')
            continue
        listed = '\n'.join(f'  {f.rule}: {f.message}' + (f' ({f.where})' if f.where else '')
                           for f in errs[:MAX_LISTED])
        more = f'\n  ... {len(errs) - MAX_LISTED} more' if len(errs) > MAX_LISTED else ''
        asked = [q for q in st.open_questions() if q['asked'] >= sess.get('prompt_at', '')]
        if mode == 'warn' or asked:
            notes.append(f'{rel}: {errors(len(errs))} in {", ".join(dirty)}'
                         + (' (waiting on the user\'s answer)' if asked else ''))
            continue
        if sess.get('blocks', 0) >= MAX_BLOCKS:
            notes.append(f'{rel}: ending the turn with {errors(len(errs))} in '
                         f'{", ".join(dirty)} after {MAX_BLOCKS} tries (kh check '
                         f'{os.path.relpath(p.root)})')
            continue
        sess['blocks'] = sess.get('blocks', 0) + 1
        write_session(p, sid, sess)
        reasons.append(
            f'kicad-harness: {rel}: this session changed the {", ".join(dirty)} files and '
            f'their checks find {errors(len(errs))}:\n{listed}{more}\n'
            'Fix them; or, if the user accepted one, kh waive RULE --reason "..." '
            '[--match TEXT]; or, if a finding is wrong for this design, ask the user '
            '(kh ask --rule RULE "...") instead of bending the design to it, and end your '
            'turn.')
    out = {}
    if reasons:
        out.update(decision='block', reason='\n\n'.join(reasons))
    if notes:
        out['systemMessage'] = 'kicad-harness: ' + '; '.join(notes)
    return out


HANDLERS = {'session-start': session_start, 'prompt': prompt, 'pre-tool': pre_tool,
            'post-tool': post_tool, 'stop': stop}


def run(event, data):
    """The JSON reply to one hook event (a dict; {} when there is nothing to say)."""
    if event not in HANDLERS:
        raise ValueError(f'no hook event {event!r}; events: {", ".join(HANDLERS)}')
    return HANDLERS[event](data or {})


# ------------------------------------------------------------------ settings.json
def is_ours(hook):
    cmd = hook.get('command', '') if isinstance(hook, dict) else ''
    head, sep, ev = cmd.rpartition(' agent hook ')
    return bool(sep) and ev.strip() in EVENTS


def entries(command='kh'):
    """{Claude Code event: [matcher group]} running `command agent hook EVENT`.  command
    goes to the shell as given, so "$CLAUDE_PROJECT_DIR/.venv/bin/kh" works."""
    cmd = command
    out = {}
    for ev, name in EVENTS.items():
        group = {'hooks': [{'type': 'command', 'command': f'{cmd} agent hook {ev}',
                            'timeout': TIMEOUT.get(name, 60)}]}
        if name in ('PreToolUse', 'PostToolUse'):
            group = {'matcher': MATCHER, **group}
        out[name] = [group]
    return out


def merge(settings, command='kh', remove=False):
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
            groups += entries(command)[name]
        if groups:
            hooks[name] = groups
        else:
            hooks.pop(name, None)
    if not hooks:
        settings.pop('hooks')
    return settings


def install(path, command='kh', remove=False):
    """Add (or remove) the hooks in the settings file at path; returns path."""
    data = {}
    if os.path.exists(path):
        try:
            data = json.load(open(path, encoding='utf-8'))
        except ValueError as e:
            raise ValueError(f'{path} is not valid JSON ({e}): not touching it') from e
    new = merge(data, command, remove)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(new, f, indent=2)
        f.write('\n')
    return path
