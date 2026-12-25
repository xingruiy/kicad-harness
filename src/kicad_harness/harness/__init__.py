"""The harness: the rulebook's workflow, enforced instead of asked for.

What it records of a project is kept outside it, in the user's cache folder (harness.state):
the current stage, the confirm-rules confirmed with their evidence, waivers with their
reasons, and the questions put to the user with their answers.  `kh stage next` moves on
only when the stage's gate passes (harness.gates); a confirmation goes stale when the files
of its stage change (harness.inputs), and one that isn't on record is open.  harness.hooks
runs it all from Claude Code hooks.

    from kicad_harness import harness
    harness.status('my-board')                     # dict; no checks run
    g = harness.next_stage('my-board', dry_run=True)
    print(g.text())
    harness.advance('my-board', 'routing')         # [Gate]: the gates up to routing, in order
    harness.confirm('my-board', 'S4', how='R3 power with 24 V shorted: 0.4 W, 0805 (SLVS044X p.4)')
"""
import os

from .. import rules
from ..project import ProjectPaths, load
from ..rules import STAGES
from . import inputs
from .gates import Gate, annotate, gate, run_checks, upto, waivers
from .state import State

__all__ = ['State', 'Gate', 'gate', 'annotate', 'status', 'next_stage', 'advance',
           'set_stage', 'confirm', 'waive', 'unwaive', 'ask', 'answer', 'open_project',
           'MIN_TEXT', 'preview_waiver']

MIN_TEXT = 15           # evidence and reasons: enough words to be checked by someone else


def open_project(project):
    """(ProjectPaths, State) of a project path (or an already loaded ProjectPaths)."""
    p = project if isinstance(project, ProjectPaths) else load(project)
    return p, State.load(p)


def _rule(rule_id):
    r = rules.get(rule_id)
    if not r:
        raise KeyError(f'rule {rule_id} (kh rules --brief lists them)')
    return r


def _text(value, what):
    value = (value or '').strip()
    if len(value) < MIN_TEXT:
        raise ValueError(f'{what} too short ({len(value)} characters, {MIN_TEXT} at least): '
                         'say what was checked and where the evidence is')
    return value


# ------------------------------------------------------------------ stages
def _pass(st, stage, hashes):
    """Mark a stage whose gate passed done, and start the next one."""
    # The cumulative gate also revalidated earlier completed stages. Never silently
    # award a stage skipped with 'stage set'.
    for passed in upto(stage):
        if passed == stage or passed in st.done and st.done[passed]['inputs'] != hashes[passed]:
            st.done[passed] = dict(at=inputs.S.now(), inputs=hashes[passed])
    i = STAGES.index(stage)
    if i + 1 < len(STAGES):
        st.stage = STAGES[i + 1]
    st.log('stage-done', stage)


def next_stage(project, dry_run=False):
    """Run the current stage's gate; when it passes (and not dry_run) mark the stage done
    and move to the next one.  The checks come from the cache while nothing they read
    changed since the last `kh check`.  Returns the Gate."""
    p, st = open_project(project)
    hashes = inputs.hashes(p, STAGES)
    g = gate(p, st, hashes=hashes)
    if g.ok and not dry_run:
        _pass(st, st.stage, hashes)
        st.save()
    return g


def advance(project, to, dry_run=False):
    """Pass the gates in order, from the current stage's, until `to` is the current stage
    or a gate blocks (back where you were after `kh stage set`).  One check run serves all
    of them.  Returns [Gate]: the last one is the one that blocked, or the gate of the
    stage before `to`.  With dry_run nothing is recorded."""
    p, st = open_project(project)
    if to not in STAGES:
        raise ValueError(f'no stage {to!r}; stages: {", ".join(STAGES)}')
    i, j = STAGES.index(st.stage), STAGES.index(to)
    if j <= i:
        raise ValueError(f'{to} is not after the current stage, {st.stage} (kh stage set '
                         f'{to} goes back)')
    hashes = inputs.hashes(p, STAGES)
    report = annotate(run_checks(p, upto(STAGES[j - 1])), st, hashes)
    out = []
    for stage in STAGES[i:j]:
        g = gate(p, st, stage, report=report, hashes=hashes)
        out.append(g)
        if not g.ok:
            break
        _pass(st, stage, hashes)
    if not dry_run and any(g.ok for g in out):
        st.save()
    return out


def set_stage(project, stage, reason=None):
    """Go back to (reopen) an earlier stage, or jump forward past gates with a reason that
    the history keeps."""
    p, st = open_project(project)
    if stage not in STAGES:
        raise ValueError(f'no stage {stage!r}; stages: {", ".join(STAGES)}')
    old = st.stage
    forward = STAGES.index(stage) > STAGES.index(old)
    if forward:
        reason = _text(reason, 'a reason to skip a gate')
    for s in STAGES[STAGES.index(stage):]:
        st.done.pop(s, None)
    st.stage = stage
    st.log('stage-set', stage, **{'from': old, **({'reason': reason} if reason else {})})
    st.save()
    skipped = list(STAGES[STAGES.index(old):STAGES.index(stage)]) if forward else []
    return dict(stage=stage, previous=old, skipped=skipped)


# ------------------------------------------------------------------ records
def confirm(project, rule_id, how):
    """Record that a confirm-rule was checked: `how` says what was checked, against what
    (a datasheet page, an image looked at).  It goes stale when its stage's files change."""
    p, st = open_project(project)
    r = _rule(rule_id)
    if not r.confirm:
        raise ValueError(f'{r.id} is not a confirm-rule ({r.mode}): there is nothing to '
                         'confirm')
    rec = dict(how=_text(how, 'the evidence (--how)'), at=inputs.S.now(), stage=r.stage,
               inputs=inputs.hashes(p, [r.stage])[r.stage])
    st.confirmed[r.id] = rec
    st.log('confirm', r.stage, rule=r.id, how=rec['how'])
    st.save()
    return dict(rule=r.id, **rec)


def waiver_selector(match=None, exact_ref=None):
    from .gates import DESIGNATOR
    if match is None:
        if exact_ref is not None:
            raise ValueError('a waiver selector needs a match')
        return {}
    match = match.strip()
    if not match:
        raise ValueError('empty waiver match: specify the finding to accept')
    if exact_ref and not DESIGNATOR.fullmatch(match):
        raise ValueError('expected a component reference such as J1')
    return dict(match=match, exact_ref=bool(DESIGNATOR.fullmatch(match))
                if exact_ref is None else exact_ref)


def preview_waiver(project, rule_id, match=None, *, exact_ref=None):
    """List affected findings without touching the state or the cache."""
    from .gates import waiver_matches
    r = _rule(rule_id)
    selector = waiver_selector(match, exact_ref)
    p, _ = open_project(project)
    report = rules.check(p, stage=r.stage)
    return dict(rule=r.id, **selector, findings=[
        dict(message=f.message, where=f.where, severity=f.severity)
        for f in report.findings if f.rule == r.id and waiver_matches(selector, f)],
        missing=report.missing.get(r.id), confirms=bool(r.confirm and not selector))


def waive(project, rule_id, reason, match=None, *, exact_ref=None):
    """Accept a rule's findings on purpose (all of them, or those whose message or place
    holds `match`). Bare references match whole tokens unless exact_ref=False.
    Without match a confirm-rule counts as done too. A rule keeps one
    waiver per match: another match is added to its waivers (`also`), the same one
    replaced; a waiver without match replaces them all."""
    p, st = open_project(project)
    r = _rule(rule_id)
    reason = _text(reason, 'the reason (--reason)')
    selector = waiver_selector(match, exact_ref)
    match = selector.get('match')
    new = dict(reason=reason, at=inputs.S.now(), **selector)
    old = st.waived.get(r.id)
    if match and old and old.get('match') and old['match'] != match:
        old['also'] = [w for w in old.get('also', []) if w.get('match') != match] + [new]
    elif match and old and old.get('match') == match:
        st.waived[r.id] = dict(new, **({'also': old['also']} if old.get('also') else {}))
    else:
        st.waived[r.id] = new
    st.log('waive', r.stage, rule=r.id, reason=reason, **selector)
    st.save()
    return dict(rule=r.id, **new)


def unwaive(project, rule_id, match=None):
    """Take a rule's waivers back: all of them, or the one for `match`."""
    p, st = open_project(project)
    r = _rule(rule_id)
    w = st.waived.get(r.id)
    if w is None:
        raise KeyError(f'waiver of {r.id}')
    if match is None:
        del st.waived[r.id]
    else:
        ws = waivers(w)
        keep = [x for x in ws if x.get('match') != match]
        if len(keep) == len(ws):
            raise KeyError(f'waiver of {r.id} where {match!r}')
        if keep:
            first = {k: v for k, v in keep[0].items() if k != 'also'}
            st.waived[r.id] = dict(first, **({'also': keep[1:]} if keep[1:] else {}))
        else:
            del st.waived[r.id]
    st.done.pop(STAGES[-1], None)  # an accepted exception may now block release
    st.log('unwaive', r.stage, rule=r.id, **({'match': match} if match else {}))
    st.save()
    return dict(rule=r.id, **({'match': match} if match else {}))


def ask(project, text, stage=None, rule=None):
    """Record a question put to the user; the gate of its stage waits for the answer."""
    p, st = open_project(project)
    text = (text or '').strip()
    if not text:
        raise ValueError('the question is empty')
    if stage and stage not in STAGES:
        raise ValueError(f'no stage {stage!r}; stages: {", ".join(STAGES)}')
    if not stage:
        stage = st.stage
        if rule and STAGES.index(_rule(rule).stage) > STAGES.index(stage):
            stage = _rule(rule).stage       # a later rule's question holds its own gate
    if rule:
        rule = _rule(rule).id
    q = dict(id=max((q['id'] for q in st.questions), default=0) + 1,
             stage=stage, rule=rule, text=text, asked=inputs.S.now(),
             answer=None, answered=None)
    st.questions.append(q)
    st.log('ask', q['stage'], question=q['id'])
    st.save()
    return q


def answer(project, number, text):
    """Record the user's answer to question `number`, in their words."""
    p, st = open_project(project)
    q = next((q for q in st.questions if q['id'] == int(number)), None)
    if not q:
        raise KeyError(f'question #{number}')
    text = (text or '').strip()
    if not text:
        raise ValueError('the answer is empty')
    q.update(answer=text, answered=inputs.S.now())
    heard = last_prompt(p)
    if heard is not None:           # the hooks saw the user's messages: was one after it?
        q['heard'] = heard >= q['asked']
    st.log('answer', q['stage'], question=q['id'])
    st.save()
    return q


def last_prompt(p):
    """When the user last sent a message, as the prompt hook recorded it (harness.hooks),
    or None when no hook session is on record for the project."""
    import glob
    times = [inputs.S.read_json(f, {}).get('prompt_at') for f in glob.glob(
        os.path.join(glob.escape(inputs.S.folder(p)), 'session-*.json'))]
    return max((t for t in times if t), default=None)


# ------------------------------------------------------------------ status
def status(project):
    """Where the project stands, without running checks: the stage, per stage done /
    stale, the confirm-rules by status, waivers,
    open questions, answers recorded with no user message after the question, and the
    last check."""
    from .gates import S, cache_key, cached, confirm_status
    p, st = open_project(project)
    hashes = inputs.hashes(p, STAGES)
    checks = S.read_json(S.cache_path(p, 'checks.json'), {})
    key = cache_key(p)
    cat = rules.catalogue()
    stages = []
    for s in STAGES:
        conf = {}
        for r in cat:
            if r.stage == s and r.confirm:
                conf.setdefault(confirm_status(st, r, hashes), []).append(r.id)
        done = st.done.get(s)
        c = checks.get(s)
        last = None
        if c:
            from .gates import waiver_for
            errs = [f for f in c['findings'] if f['severity'] == 'error'
                    and not waiver_for(st, rules.Finding(**{**f, 'waived': False}))]
            last = dict(at=c['at'], current=c['key'] == key, errors=len(errs))
        stages.append(dict(stage=s, current=s == st.stage, done=bool(done),
                           changed_since_done=bool(done) and done['inputs'] != hashes[s],
                           confirm=conf, last_check=last))
    historical = all(row['done'] for row in stages)
    report = cached(p, STAGES, key, for_status=True, data=checks)
    verification = 'unknown'
    blocked = []
    if report is not None:
        result = gate(p, st, STAGES[-1], report=annotate(report, st, hashes), hashes=hashes)
        verification = 'passed' if result.ok else 'blocked'
        blocked = [b.message for b in result.blockers]
    complete = (historical and verification == 'passed' and not st.open_questions()
                and not any(row['changed_since_done'] for row in stages))
    return dict(project=os.path.relpath(p.root), name=p.config.name, stage=st.stage,
                complete=complete, historical_completion=historical, verification=verification,
                verification_blockers=blocked, state=st.path, saved=st.exists,
                stages=stages, waived=st.waived, questions=st.open_questions(),
                unheard=[q for q in st.questions if q.get('heard') is False],
                rules=[r.text(full=False) for r in cat if r.stage == st.stage])


def status_text(s, brief=False):
    where = '' if s['project'] in ('.', s['name']) else f' ({s["project"]})'
    lines = [f'{s["name"]}{where}: stage {s["stage"]}'
             + (' - all stages done' if s['complete'] else '')]
    if s.get('historical_completion') and not s['complete']:
        lines.append('  Previously completed. Current verification: ' + s['verification'])
        if not brief:
            lines.extend(f'  {message}' for message in s['verification_blockers'])
    for row in s['stages']:
        if brief and not (row['current'] or row['changed_since_done']):
            continue
        mark = 'done' if row['done'] else ('NOW ' if row['current'] else '    ')
        bits = []
        c = row['confirm']
        if c.get('open'):
            bits.append(f'to confirm {" ".join(c["open"])}')
        if c.get('stale'):
            bits.append(f'stale {" ".join(c["stale"])}')
        n = len(c.get('confirmed', [])) + len(c.get('waived', []))
        if n:
            bits.append(f'{n} confirmed/waived')
        lc = row['last_check']
        if lc:
            bits.append(f'last check {lc["errors"]} errors'
                        + ('' if lc['current'] else ' (files changed since)'))
        elif row['current']:
            bits.append('not checked yet')
        if row['changed_since_done']:
            bits.append('CHANGED since it was done')
        lines.append(f'  {mark} {row["stage"]:10s} ' + '; '.join(bits))
    for q in s['questions']:
        lines.append(f'  question #{q["id"]} ({q["stage"]}): {q["text"]}')
    for q in s.get('unheard', []):
        lines.append(f'  answer #{q["id"]} was recorded with no message from the user after '
                     f'the question: {q["text"]} -> {q["answer"]}')
    if s['waived'] and not brief:
        lines += [f'  waived {k}: {v["reason"]}' + (f' [match {v["match"]!r}]'
                                                    if v.get('match') else '')
                  for k, w in s['waived'].items() for v in waivers(w)]
    return '\n'.join(lines)
