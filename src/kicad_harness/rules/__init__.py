"""The design rulebook: catalogue.yaml holds the rules, checks.py the automated checks.

    from kicad_harness import rules
    rules.catalogue()                      # [Rule]
    report = rules.check('path/to/project', stage='schematic')
    print(report.text())
"""
import functools
import os
from dataclasses import asdict, dataclass, field
from importlib import resources

import yaml

from .common import Findings

STAGES = ('process', 'schematic', 'footprints', 'placement', 'routing', 'fab')
SEVERITIES = ('error', 'warning', 'info')


@dataclass
class Rule:
    id: str
    stage: str
    title: str
    rule: str
    why: str
    recipe: str = None            # how kicad-harness does or checks it
    auto: tuple = ()              # the checkers in checks.py that test it
    confirm: bool = False         # the gate waits for `kh confirm`

    def __post_init__(self):
        a = self.auto
        self.auto = tuple([a] if isinstance(a, str) else a or ())

    @property
    def mode(self):
        if self.auto:
            return 'auto + confirm' if self.confirm else 'auto'
        return 'confirm' if self.confirm else 'guidance'

    def as_dict(self):
        return {**asdict(self), 'auto': list(self.auto), 'mode': self.mode}

    def text(self, full=True):
        out = f'{self.id} [{self.stage}, {self.mode}] {self.title}'
        if full:
            rows = [('Rule', self.rule), ('Why', self.why), ('With kicad-harness', self.recipe)]
            out += ''.join(f'\n  {k}: {v}' for k, v in rows if v)
        return out


@functools.cache
def _rules():
    data = yaml.safe_load(resources.files(__package__).joinpath('catalogue.yaml').read_text(
        encoding='utf-8'))
    return tuple(Rule(**r) for r in data)


def catalogue(stage=None):
    """The rules (of one stage), in catalogue order; read once per process."""
    return [r for r in _rules() if not stage or r.stage == stage]


def get(rule_id):
    return next((r for r in catalogue() if r.id == rule_id.upper()), None)


def markdown():
    """The rulebook as Markdown (the skill's rules.md is this)."""
    out = ['# kicad-harness design rules', '',
           '**auto**: `kh check` tests it.  **confirm**: you check it and record how (`kh '
           'confirm ID --how "..."`).  **guidance**: keep to it; nothing to record.  '
           'Settings come from `kicad-harness.toml`.  When a rule and its *Why* pull apart '
           'in a case nobody foresaw, follow the *Why* and ask the user (`kh ask`).', '']
    for st in STAGES:
        rs = catalogue(st)
        if not rs:
            continue
        out += [f'## {st.capitalize()}', '']
        for r in rs:
            out += [f'### {r.id}. {r.title} ({r.mode})', '', r.rule, '', f'*Why:* {r.why}', '']
            if r.recipe:
                out += [f'*With kicad-harness:* {r.recipe}', '']
    return '\n'.join(out).rstrip() + '\n'


def gate_table():
    """What each stage's gate tests, as a Markdown table (the skill's SKILL.md gets it at
    install time, so it always matches the catalogue)."""
    out = ['| Stage | `kh check` tests | You confirm | Guidance |', '|---|---|---|---|']
    for st in STAGES:
        rs = catalogue(st)
        cols = (' '.join(r.id for r in rs if r.auto), ' '.join(r.id for r in rs if r.confirm),
                ' '.join(r.id for r in rs if r.mode == 'guidance'))
        out.append(f'| {st} | ' + ' | '.join(cols) + ' |')
    return '\n'.join(out)


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    where: str = ''
    waived: bool = False          # accepted on purpose (`kh waive`): doesn't fail the check
    # work the stage has yet to do (nets still unrouted, tracks not laid straight): an error
    # that blocks the gate, but neither an edit (harness.gates.regressions) nor the end of a
    # turn while the project is in that stage (harness.hooks)
    unfinished: bool = False


NEEDS = ('tool', 'schematic', 'board', 'intent')      # Missing.needs, what to get first
BOARD_STAGES = ('placement', 'routing')               # their rules read [intent]


@dataclass
class Report:
    project: str
    stages: list
    findings: list = field(default_factory=list)
    ran: list = field(default_factory=list)          # rule ids whose checks ran
    skipped: list = field(default_factory=list)      # (rule id, reason)
    confirm: list = field(default_factory=list)      # rules the agent must confirm
    missing: dict = field(default_factory=dict)      # skipped rule id: what it needed
    coverage: list = field(default_factory=list)     # one result per checker, even on partial rules
    status: dict = field(default_factory=dict)       # confirm rule id: open|confirmed|...
    intent: dict = None                              # intent.IntentReport.as_dict()

    # check() sets it: what could not be checked is no pass, whatever the errors say.
    require_complete: bool = False

    def summarize_coverage(self):
        """Rebuild rule-level summaries without dropping per-checker skip reasons."""
        self.ran = []
        self.skipped = []
        self.missing = {}
        for row in self.coverage:
            rid = row['rule']
            if row['status'] == 'ran':
                if rid not in self.ran:
                    self.ran.append(rid)
                continue
            self.skipped.append((rid, row['reason']))
            if row['status'] == 'missing':
                needs = row['needs']
                self.missing[rid] = min(self.missing.get(rid, needs), needs, key=NEEDS.index)

    def count(self, severity, waived=False):
        return sum(1 for f in self.findings if f.severity == severity and f.waived == waived)

    def ok(self, strict=False):
        if self.require_complete and self.missing:
            return False
        return not self.count('error') and not (strict and self.count('warning'))

    def open_confirms(self):
        """The confirm-rules not confirmed (or waived) yet, or confirmed before a change."""
        return [r for r in self.confirm if self.status.get(r.id, 'open') in ('open', 'stale')]

    def results(self):
        """[dict(rule, result, reasons, errors, warnings, waived)]: one row per automated rule
        checked, in catalogue order.  failed: an error that isn't waived; unavailable: part
        of the rule could not be checked (`reasons`: the tool, design file or [intent] it
        wants); passed: something was checked and nothing is wrong (warnings are counted);
        skipped: nothing on this project for it to check."""
        reasons = {}
        for r, why in self.skipped:
            if why not in reasons.setdefault(r, []):
                reasons[r].append(why)
        rows = []
        for r in catalogue():
            found = [f for f in self.findings if f.rule == r.id]
            if not (found or r.id in self.ran or r.id in reasons):
                continue
            count = lambda s: sum(f.severity == s and not f.waived for f in found)
            result = ('failed' if count('error') else 'unavailable' if r.id in self.missing
                      else 'passed' if found or r.id in self.ran else 'skipped')
            rows.append(dict(rule=r.id, result=result, reasons=reasons.get(r.id, []),
                             errors=count('error'), warnings=count('warning'),
                             waived=sum(f.waived for f in found)))
        return rows

    def as_dict(self):
        return dict(project=self.project, stages=self.stages,
                    summary={**{s: self.count(s) for s in SEVERITIES},
                             'waived': sum(f.waived for f in self.findings)},
                    rules=self.results(),
                    findings=[asdict(f) for f in self.findings], ran=self.ran,
                    coverage=self.coverage, intent=self.intent,
                    skipped=([dict(rule=c['rule'], reason=c['reason'], needs=c.get('needs'))
                              for c in self.coverage if c['status'] != 'ran']
                             if self.coverage else
                             [dict(rule=r, reason=w, needs=self.missing.get(r))
                              for r, w in self.skipped]),
                    confirm=[dict(id=r.id, title=r.title, rule=r.rule,
                                  status=self.status.get(r.id, 'open'))
                             for r in self.confirm])

    def text(self):
        waived = sum(f.waived for f in self.findings)
        lines = [f'{self.project}: stages {", ".join(self.stages)}',
                 f'  {self.count("error")} errors, {self.count("warning")} warnings, '
                 f'{self.count("info")} notes from {len(self.ran)} automated rules'
                 + (f' ({waived} waived)' if waived else '')]
        for f in self.findings:
            where = f' ({f.where})' if f.where else ''
            kind = 'WAIVED' if f.waived else f.severity.upper()
            lines.append(f'  {kind:7s} {f.rule}: {f.message}{where}')
        for row in self.coverage:
            if row.get('thermal'):
                from .routing import thermal_text
                lines.append('  R3 steady-state board temperature estimates')
                lines.extend('    ' + thermal_text(case) for case in row['thermal'])
            if row.get('requirements'):
                from .routing import requirement_text
                if row['rule'] != 'R8':
                    lines.extend(f"  {row['rule']} {req['id']} {req['status']} {req['detail']}"
                                 for req in row['requirements'])
                    continue
                lines.append('  R8 operating limits due at routing')
                lines.extend('    ' + requirement_text(req) for req in row['requirements'])
        missing = {(c['rule'], c['reason']) for c in self.coverage if c['status'] == 'missing'}
        for r, why in self.skipped:
            kind = 'MISSING' if (r, why) in missing or (
                not self.coverage and r in self.missing) else 'SKIPPED'
            lines.append(f'  {kind} {r}: {why}')
        partial = [r['rule'] for r in self.results() if r['result'] == 'unavailable']
        if partial:
            lines.append(f'  Not checked in full: {" ".join(partial)}')
        todo = self.open_confirms()
        done = len(self.confirm) - len(todo)
        if todo:
            lines.append('  Confirm yourself and report how (kh rules --id ID'
                         + (', then kh confirm ID --how ...' if self.status else '') + '):')
            for r in todo:
                lines.append(f'    {r.id} {r.title}' + (
                    ' (stale: confirmed before a change)'
                    if self.status.get(r.id) == 'stale' else ''))
        if done:
            lines.append(f'  {done} confirm-rules confirmed or waived')
        return '\n'.join(lines)


def check(project='.', stage=None, stages=None, ctx=None):
    """Run the automated checks of the given stage (or of the list `stages`; all stages
    when neither) on a project (folder, kicad-harness.toml, .kicad_pro or .kicad_sch, or a
    loaded ProjectPaths); returns a Report.  `ctx`: a checks.Context of these stages to go
    on with, what it has read and run already included."""
    from ..project import ProjectPaths, load_project
    from . import checks
    p = ctx.p if ctx else project if isinstance(project, ProjectPaths) else load_project(project)
    stages = [stage] if stage else [s for s in STAGES if s in (stages or STAGES)]
    ctx = ctx or checks.Context(p, stages)
    report = Report(os.path.relpath(p.root), stages, require_complete=True)
    for r in catalogue():
        if r.stage not in stages:
            continue
        if r.confirm:
            report.confirm.append(r)
        for name in r.auto:
            result = dict(rule=r.id, checker=name, status='ran')
            report.coverage.append(result)
            try:
                found = getattr(checks, name)(ctx)
            except checks.Skip as e:
                result.update(status='skipped', reason=str(e))
                if isinstance(e, checks.Missing):
                    result.update(status='missing', needs=e.needs)
                continue
            if isinstance(found, Findings):
                result.update(found.measurements)
            # (severity, message, where), or with a fourth item True: unfinished work
            report.findings += [Finding(r.id, *f[:3], unfinished=bool(f[3:] and f[3]))
                                for f in found]
        # requirements that are undeclared, or name what isn't there: the checks measured the
        # rest, so the rule is not covered in full
        if r.stage in BOARD_STAGES:
            report.coverage += [dict(rule=r.id, checker='intent', status='missing', reason=why,
                                     needs='intent') for why in ctx.intent.incomplete(r.id)]
            report.intent = report.intent or ctx.intent.as_dict()
    report.summarize_coverage()
    order = {s: i for i, s in enumerate(SEVERITIES)}
    report.findings.sort(key=lambda f: (order[f.severity], f.rule))
    return report
