"""Stage gates: what stands between a project and its next stage.

A stage passes when, for it and every stage before it:
1. the automated checks find no error that isn't waived;
2. no check was skipped for want of a tool, or of the design file a stage up to this one
   makes (rules.checks.Missing; a plain Skip, nothing there to check, is fine), or left
   incomplete for want of a requirement only the designer can state (needs 'intent': the
   [intent] table, intent.resolve_intent);
3. every confirm-rule is confirmed (`kh confirm`) since its stage's files last changed,
   or waived;
4. no question put to the user for those stages is still open (`kh ask` / `kh answer`);
5. no `kh edit` was cut short with only some of its files written (transaction.pending).

The checks come from the project's cache (state.cache_path: checks.json, written by `kh check`
and the hooks) while nothing they read has changed (cache_key()).  Confirmations, waivers and
answers are records outside the project too: one that is missing counts as not given.
"""
import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field

from .. import rules
from ..rules import STAGES
from . import inputs, state as S

NEED_STAGE = {'schematic': 'schematic', 'board': 'placement'}   # Missing.needs: made in
NEED_FIX = {'intent': 'declare it under [intent] in kicad-harness.toml (kh schema project)'}


@dataclass
class Blocker:
    kind: str           # error | missing | confirm | stale | question | recovery
    stage: str
    message: str
    fix: str
    rule: str = ''


@dataclass
class Gate:
    project: str
    stage: str
    ok: bool
    blockers: list = field(default_factory=list)
    report: object = None

    def as_dict(self):
        return dict(project=self.project, stage=self.stage, ok=self.ok,
                    blockers=[asdict(b) for b in self.blockers],
                    check=self.report.as_dict() if self.report else None)

    def text(self, limit=None):
        head = f'{self.project}: {self.stage} gate ' + (
            'passes' if self.ok else f'blocked by {len(self.blockers)}')
        rows = self.blockers if limit is None else self.blockers[:limit]
        lines = [head] + [f'  {b.kind.upper():8s} {b.rule + ": " if b.rule else ""}'
                          f'{b.message}\n           -> {b.fix}' for b in rows]
        if len(rows) < len(self.blockers):
            lines.append(f'  ... and {len(self.blockers) - len(rows)} more '
                         f'(kh stage next --dry-run)')
        return '\n'.join(lines)


def upto(stage):
    return list(STAGES[:STAGES.index(stage) + 1])


def waivers(w):
    """A rule's waivers: the one stored, and those for its other findings (`also`)."""
    return [w, *w.get('also', [])] if w else []


DESIGNATOR = re.compile(r'[A-Za-z]+[0-9]+[A-Za-z]*')


def waiver_matches(waiver, finding):
    match = waiver.get('match')
    if not match:
        return True
    fields = (finding.message, finding.where or '')
    # A bare component name must not silently accept longer names.
    if waiver.get('exact_ref', bool(DESIGNATOR.fullmatch(match))):
        pattern = re.compile(r'(?<!\w)' + re.escape(match) + r'(?!\w)')
        return any(pattern.search(text) for text in fields)
    return any(match in text for text in fields)


def waiver_for(st, finding):
    return next((w for w in waivers(st.waived.get(finding.rule))
                 if waiver_matches(w, finding)), None)


def confirm_status(st, rule, hashes):
    w = st.waived.get(rule.id)
    if w and not w.get('match'):
        return 'waived'
    c = st.confirmed.get(rule.id)
    if not c:
        return 'open'
    return 'confirmed' if c.get('inputs') == hashes.get(rule.stage) else 'stale'


def annotate(report, st, hashes):
    """Mark the report's waived findings and the status of its confirm-rules."""
    for f in report.findings:
        f.waived = waiver_for(st, f) is not None
    report.status = {r.id: confirm_status(st, r, hashes) for r in report.confirm}
    return report


def cache_key(p):
    """One key for the whole project: a check of one stage reads files of others (P1 reads
    the schematic's BOM), so any change makes every cached result old; so does a change
    to what the checks read besides the stages' files (inputs.extra_fingerprint)."""
    data = dict(inputs.fingerprints(p), extra=inputs.extra_fingerprint(p))
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def record(p, report, key=None):
    """Keep the report's results per stage in the project's cache (checks.json)."""
    path = S.cache_path(p, 'checks.json')
    data = S.read_json(path, {})
    key = key or cache_key(p)
    stage_of = {r.id: r.stage for r in rules.catalogue()}
    coverage = report.coverage
    if not coverage:  # a report without checker-level records
        coverage = [dict(rule=r, status='ran') for r in report.ran]
        for r, reason in report.skipped:
            row = dict(rule=r, status='skipped', reason=reason)
            if r in report.missing:
                row.update(status='missing', needs=report.missing[r])
            coverage.append(row)
    for st in report.stages:
        data[st] = dict(key=key, at=S.now(), scope=list(report.stages),
                        coverage=[c for c in coverage if stage_of[c['rule']] == st],
                        findings=[asdict(f) for f in report.findings
                                  if stage_of.get(f.rule) == st])
        if report.intent is not None:
            data[st]['intent'] = report.intent
    S.write_cache(p, 'checks.json', data)


def usable(entry, key, stages, *, for_status=False):
    """Whether a cached stage result serves a check of `stages`: made from these files, by
    a run of all of them (R7 leaves out what L2 and L8 report when they run too), and with no check
    skipped for want of a tool, which may be installed since."""
    return (entry.get('key') == key and set(stages) <= set(entry.get('scope', ()))
            and 'coverage' in entry and (for_status or not any(
                c.get('needs') == 'tool' for c in entry['coverage'])))


def cached(p, stages, key=None, *, for_status=False, data=None):
    """A Report rebuilt from the cache for these stages, or None when any is out of date."""
    if data is None:
        data = S.read_json(S.cache_path(p, 'checks.json'), {})
    key = key or cache_key(p)
    if not all(usable(data.get(st, {}), key, stages, for_status=for_status) for st in stages):
        return None
    rep = rules.Report(p.root, list(stages), require_complete=True)
    for st in stages:
        d = data[st]
        rep.coverage += d.get('coverage', [])
        rep.findings += [rules.Finding(**{**f, 'waived': False}) for f in d['findings']]
        rep.intent = d.get('intent', rep.intent)
    rep.summarize_coverage()
    rep.confirm = [r for r in rules.catalogue() if r.stage in stages and r.confirm]
    return rep


def run_checks(p, stages, use_cache=True):
    key = cache_key(p)
    rep = cached(p, stages, key) if use_cache else None
    if rep is None:
        rep = rules.check(p, stages=stages)
        record(p, rep, key)
    return rep


def blockers(p, st, stage, report, hashes):
    """What keeps `stage` from passing, given an annotated report of stages <= stage."""
    from .. import transaction
    out = [Blocker('recovery', stage, 'an edit is not finished: some files are as it wrote them '
                   f'and some as they were ({journal})', transaction.settle_step(p.root))
           for journal in transaction.pending(p.root)]
    stages = upto(stage)
    stage_of = {r.id: r.stage for r in rules.catalogue()}
    for f in report.findings:
        if f.severity == 'error' and not f.waived:
            out.append(Blocker('error', stage_of.get(f.rule, stage),
                               f.message + (f' ({f.where})' if f.where else ''),
                               f'fix it; if it is wrong for this design, ask the user: '
                               f'kh ask --rule {f.rule} "..."', f.rule))
    for rid, needs in report.missing.items():
        made = NEED_STAGE.get(needs)
        if made and STAGES.index(made) > STAGES.index(stage):
            continue
        if rid in st.waived and not st.waived[rid].get('match'):
            continue
        why = next((c['reason'] for c in report.coverage
                    if c['rule'] == rid and c.get('needs') == needs),
                   dict(report.skipped).get(rid, needs))
        fix = NEED_FIX.get(needs, 'install what it needs (kh doctor), or make the file')
        out.append(Blocker('missing', stage_of.get(rid, stage), f'not checked: {why}',
                           f'{fix}; or kh waive {rid} --reason "..."', rid))
    for r in report.confirm:
        s = report.status.get(r.id, 'open')
        if s in ('open', 'stale'):
            msg = r.title + (f': confirmed before the {r.stage} files changed'
                             if s == 'stale' else '')
            out.append(Blocker(s if s == 'stale' else 'confirm', r.stage, msg,
                               f'check it (kh rules --id {r.id}), then kh confirm {r.id} '
                               '--how "<what you checked, with the evidence>"', r.id))
    for q in st.open_questions(stages):
        out.append(Blocker('question', q.get('stage') or stage, f'#{q["id"]} {q["text"]}',
                           f'ask the user; record the answer: kh answer {q["id"]} "..."',
                           q.get('rule') or ''))
    return out


# ------------------------------------------------------------------ an edit against its baseline
CHECK_STAGE = {'erc': 'schematic', 'netlist': 'schematic', 'parity': 'placement'}
NEW_FIX = 'change the edit so that it adds no violation, or fix what it touches in the same edit'


def _problems(violations, kind, fix):
    return [Blocker(kind, CHECK_STAGE.get(v.check, 'routing'), f'{v.check}: {v.message}', fix)
            for v in violations]


def _lost(evidence, required, of=''):
    return [Blocker('evidence', CHECK_STAGE.get(c, 'routing'),
                    f'{c}{of} did not run: {evidence.missing.get(c, "no result")}',
                    'see kh doctor; nothing is judged without this check')
            for c in required if c not in evidence.ran]


def _restates(finding, violations):
    """Whether a rule's finding is one of ERC's or DRC's in the rule's words: those are
    compared as violations, as the words change with a value or a track's length."""
    return finding.unfinished or any(f'{v.type}: ' in finding.message for v in violations)


def _on(violation, nets, item_nets):
    """Whether an open connection is one of these nets': by its items' UUIDs, or for an item
    whose file gives it none by KiCad's words for it, `Pad 1 [/VIN] of C1`."""
    named = any(f'[{n.replace("{slash}", "/")}]' in violation.message for n in nets)
    return any(item_nets[uuid] in nets if uuid in item_nets else named
               for uuid, *_ in violation.items)


def regressions(before, after, nets=(), item_nets=None):
    """[Blocker] of an edited project against its baseline, both (Evidence, Report): the
    violations it didn't have, by type, items and place (as many as before proves nothing);
    connections still open on the `nets` the edit touches (item_nets: {uuid: net}); the
    rules' new errors, but for work that a stage has yet to do (a part that moved may leave a
    track beside it with bends to spare); every check that is missing now; and each
    requirement of [intent] that finds its part or net no more, also where the rule was not
    covered in full before."""
    (old, was), (new, now) = before, after
    out = _lost(old, old.required, ' before the edit')
    out += _lost(new, dict.fromkeys([*old.required, *new.required]))
    added = list((Counter(new.violations) - Counter(old.violations)).elements())
    # an open connection of a touched net, whether it was open before or not
    left = [v for v in new.violations if v.check == 'connectivity' and v not in added
            and _on(v, set(nets), item_nets or {})]
    out += _problems([v for v in added if not v.excluded], 'violation', NEW_FIX)
    out += _problems(left, 'connection', 'connect the nets that the edit touches')
    known = Counter((f.rule, f.message, f.where) for f in was.findings if f.severity == 'error')
    for f in now.findings:
        if f.severity != 'error' or f.unfinished or _restates(f, new.violations):
            continue
        key = f.rule, f.message, f.where
        known[key] -= 1
        if known[key] < 0:
            out.append(Blocker('rule', rules.get(f.rule).stage, f.message + (
                f' ({f.where})' if f.where else ''), NEW_FIX, f.rule))
    had = {(c['rule'], c['checker']) for c in was.coverage if c['status'] == 'missing'}
    # as intent._coverage() words a target that is not matched
    met = tuple(f'{t["name"]} ({t["where"]}) is ' for t in (was.intent or {}).get('matched', ()))
    out += [Blocker('evidence', rules.get(c['rule']).stage, f'not checked: {c["reason"]}',
                    'it was checked before the edit', c['rule'])
            for c in now.coverage if c['status'] == 'missing' and (
                (c['rule'], c['checker']) not in had
                or c['checker'] == 'intent' and c['reason'].startswith(met))]
    return out


def judged(blockers, evidence, report, stages, old=None):
    """`checks` in the JSON of `kh edit` and `kh build`.  result: fail with any blockers;
    partial when nothing is wrong in what ran and coverage.missing says what did not, tests
    that the project turned off included; else pass.  evidence: each check of KiCad's with the
    number of its findings (`old`: the Evidence before the edit)."""
    def row(check):
        count = lambda e: sum(v.check == check for v in e.violations)
        return dict(check=check, status='ran' if check in evidence.ran else 'missing',
                    **({'before': count(old)} if old else {}), after=count(evidence),
                    **({'reason': evidence.missing[check]} if check in evidence.missing else {}))
    missing = [c for c in report.coverage if c['status'] == 'missing']
    missing += [dict(rule=check.upper(), checker=key, status='missing', needs='settings',
                     reason=f'the test {key} is turned off in the project')
                for check, key in evidence.gaps]
    return dict(result='fail' if blockers else 'partial' if missing else 'pass',
                evidence=[row(c) for c in dict.fromkeys([
                    *(old.required if old else ()), *evidence.required])],
                coverage=dict(stages=list(stages), missing=missing,
                              disabled=sorted(set(evidence.disabled))))


def shortfalls(evidence, report):
    """[Blocker] of a new board (`kh build`), which has no baseline: everything KiCad finds,
    every open connection, every rule error and every check that didn't run in full."""
    need = ('erc', 'netlist', 'drc', 'connectivity', 'parity')
    out = _lost(evidence, dict.fromkeys([*need, *evidence.missing]))
    out += _problems([v for v in evidence.violations if not v.excluded and (
        v.severity == 'error' or v.check in ('parity', 'connectivity'))], 'violation', 'fix it')
    out += [Blocker('rule', rules.get(f.rule).stage, f.message, 'fix it', f.rule)
            for f in report.findings if f.severity == 'error' and not f.waived]
    out += [Blocker('evidence', rules.get(c['rule']).stage, f'not checked: {c["reason"]}',
                    NEED_FIX.get(c['needs'], 'install what it needs (kh doctor), or make the '
                                 'file'), c['rule'])
            for c in report.coverage if c['status'] == 'missing']
    return out


def narrow(report, stages):
    """The part of a Report that covers `stages` (a gate of an earlier stage read from a
    check of more)."""
    stage_of = {r.id: r.stage for r in rules.catalogue()}
    keep = lambda rid: stage_of.get(rid) in stages
    rep = rules.Report(report.project, [s for s in report.stages if s in stages],
                       require_complete=report.require_complete)
    rep.findings = [f for f in report.findings if keep(f.rule)]
    rep.coverage = [c for c in report.coverage if keep(c['rule'])]
    rep.ran = [r for r in report.ran if keep(r)]
    rep.skipped = [(r, w) for r, w in report.skipped if keep(r)]
    rep.confirm = [r for r in report.confirm if r.stage in stages]
    rep.missing = {r: n for r, n in report.missing.items() if keep(r)}
    rep.status = {r: v for r, v in report.status.items() if keep(r)}
    rep.intent = report.intent
    return rep


def gate(p, st, stage=None, use_cache=True, report=None, hashes=None):
    """The Gate of `stage` (default: the current one) for project p (ProjectPaths).  The
    checks come from the cache while nothing they read changed (use_cache), or from
    `report`, an annotated check of at least the stages up to this one."""
    stage = stage or st.stage
    stages = upto(stage)
    hashes = hashes or inputs.hashes(p, STAGES)
    if report is None:
        report = annotate(run_checks(p, stages, use_cache), st, hashes)
    else:
        report = narrow(report, stages)
    bl = blockers(p, st, stage, report, hashes)
    return Gate(os.path.relpath(p.root), stage, not bl, bl, report)
