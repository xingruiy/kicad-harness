"""Portable test plans and revision-bound evidence. No writes or stage transitions."""
import hashlib
import json
from dataclasses import asdict
from typing import Literal, Optional

from pydantic import Field, TypeAdapter, model_validator

from . import harness, project, rules
from .harness import gates, inputs
from .intent import Strict, Text


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def plan_inputs(p):
    """Bind each result to all native sources, including the tests and their assumptions."""
    sources = inputs.sources(p)
    revision = _digest(sources)
    requirements = {r.id: r.model_dump(mode='json') for r in p.intent.requirements} if (
        p.intent) else {}
    tests = []
    for t in p.intent.tests if p.intent else ():
        row = t.model_dump(mode='json', exclude_none=True)
        identity = {k: v for k, v in row.items() if k in (
            'id', 'method', 'requirement', 'unit', 'solver', 'probe', 'variant')}
        identity['revision'] = revision
        req = requirements[t.requirement]
        if 'case' in req:
            identity['case'] = req['case']
        if 'variant' in req:
            identity['variant'] = req['variant']
        tests.append(dict(row, input=identity, status='pending'))
    unplanned = [r['id'] for r in requirements.values() if r['kind'] == 'validation'
                 and not any(t['requirement'] == r['id'] for t in tests)]
    return dict(revision=revision, sources=sources, requirements=requirements, tests=tests,
                unplanned=unplanned)


def test_plan(path):
    """Fresh design risks, including unresolved decisions, distinct from pending hardware."""
    p, state = harness.open_project(path)
    plan = plan_inputs(p)
    hashes = {s: inputs.compute(p, s) for s in rules.STAGES}
    report = gates.annotate(rules.check(p), state, hashes)
    gate = gates.gate(p, state, 'fab', report=report, hashes=hashes)
    if inputs.sources(project.load_project(path)) != plan['sources']:
        raise ValueError('design changed during review, repeat on a stable snapshot')
    risks = [asdict(b) for b in gate.blockers]
    risks.extend(dict(kind='warning', rule=f.rule, message=f.message, where=f.where)
                 for f in report.findings if f.severity == 'warning' and not f.waived)
    risks.extend(dict(kind='missing', message=f'{key} lacks a verification test')
                 for key in plan['unplanned'])
    if not plan['tests']:
        risks.append(dict(kind='missing', message='no verification tests declared'))
    return dict(plan, risks=risks, waived=state.waived, coverage=report.coverage,
                manual=report.status)


def describe_plan(plan):
    lines = [f"Test plan for {plan['revision']}"]
    for t in plan['tests']:
        bounds = t.get('expected')
        target = f"{bounds[0]:g} to {bounds[1]:g} {t['unit']}" if bounds else 'record outcome'
        scope = ', '.join(str(t['input'][k]) for k in ('case', 'variant', 'probe')
                          if k in t['input'])
        lines.append(f"{t['id']}  {t['requirement']}  {t['method']} {scope}  "
                     f"{t['procedure']}  {target} (pending)")
    lines += [f"{r['kind']}  {r.get('rule') or ''}  {r['message']}" for r in plan['risks']]
    lines += [f'waiver recorded for {rule}' for rule in plan['waived']]
    return '\n'.join(lines)


class Record(Strict):
    id: Text
    revision: Text
    requirement: Text
    method: Text
    unit: Optional[Text] = None
    case: Optional[Text] = None
    probe: Optional[Text] = None
    variant: Optional[Text] = None
    solver: Optional[dict] = None
    evidence: Text
    value: Optional[float] = Field(None, strict=True)
    outcome: Optional[Literal['passed', 'failed']] = None
    note: Optional[Text] = None
    missing_tool: Optional[Text] = None

    @model_validator(mode='after')
    def one_result(self):
        if sum(v is not None for v in (self.value, self.outcome, self.missing_tool)) != 1:
            raise ValueError('give one measurement, review outcome or missing tool')
        if self.outcome and (not self.note or not self.note.strip()):
            raise ValueError('describe the review or investigation')
        if not self.evidence.strip() or (self.missing_tool and not self.missing_tool.strip()):
            raise ValueError('give an evidence reference and the reason for a missing tool')
        return self


def _judge(test, record):
    if not record:
        return 'pending'
    expected = test['input']
    if record.revision != expected['revision']:
        return 'stale'
    identity = record.model_dump(exclude_none=True, exclude={
        'evidence', 'value', 'outcome', 'note', 'missing_tool'})
    if _digest(expected) != _digest(identity):
        return 'mismatch'
    if record.missing_tool:
        return 'missing_tool'
    if 'expected' in test:
        if record.value is None:
            return 'mismatch'
        low, high = test['expected']
        return 'passed' if low <= record.value <= high else 'failed'
    return record.outcome or 'mismatch'


def _compare(previous, current):
    """A previous report is historical context only. Never carry over a pass."""
    if (not isinstance(previous, dict) or not isinstance(previous.get('revision'), str)
            or not isinstance(previous.get('results'), list)):
        raise ValueError('expected a previous validate report')
    old = {}
    for row in previous['results']:
        if (not isinstance(row, dict) or row.get('revision') != previous['revision']
                or not all(isinstance(row.get(k), str) for k in ('id', 'contract', 'status'))):
            raise ValueError('previous results have inconsistent design revisions')
        if row['id'] in old:
            raise ValueError('duplicate test in previous results')
        old[row['id']] = row
    comparison = []
    for row in current:
        before = old.pop(row['id'], None)
        if before is None:
            change = 'added'
        elif before['contract'] != row['contract']:
            change = 'changed_test'
        elif row['status'] == before['status']:
            change = 'unchanged'
        elif row['status'] == 'passed' and before['status'] == 'failed':
            change = 'resolved'
        elif row['status'] == 'failed' and before['status'] == 'passed':
            change = 'regressed'
        else:
            change = row['status']
        comparison.append(dict(id=row['id'], change=change, previous=before))
    comparison.extend(dict(id=k, change='removed', previous=v) for k, v in old.items())
    return comparison


def validate(p, data, previous=None):
    plan = plan_inputs(p)
    records = TypeAdapter(list[Record]).validate_python(data)
    by_id = {r.id: r for r in records}
    if len(records) != len(by_id):
        raise ValueError('duplicate results for a test')
    rows = []
    for test in plan['tests']:
        record = by_id.pop(test['id'], None)
        req = plan['requirements'][test['requirement']]
        contract = _digest([req, {k: v for k, v in test.items() if k != 'input'}])
        status = _judge(test, record)
        row = dict(test['input'], status=status, contract=contract, expected=test.get('expected'))
        if record is not None:
            row['submitted'] = record.model_dump(exclude_none=True)
            if status in ('passed', 'failed'):
                row.update(value=record.value, note=record.note, evidence=record.evidence)
        rows.append(row)
    if by_id:
        raise ValueError('unknown tests: ' + ', '.join(sorted(by_id)))
    return dict(revision=plan['revision'], results=rows, unplanned=plan['unplanned'],
                ok=bool(rows) and not plan['unplanned'] and all(
                    r['status'] == 'passed' for r in rows),
                comparison=_compare(previous, rows) if previous is not None else [])


def describe(report):
    lines = [f"Validation for {report['revision']}"]
    for r in report['results']:
        detail = r.get('note') or r.get('submitted', {}).get('missing_tool', '')
        if r.get('value') is not None:
            detail = f"{r['value']:g} {r['unit']} against {r['expected']}"
        lines.append(f"{r['id']}  {r['requirement']}  {r['status']}  {detail}")
    lines.extend(f'{key} lacks a verification test' for key in report['unplanned'])
    if not report['results']:
        lines.append('No tests declared')
    lines.extend(f"{r['id']}  {r['change']}" for r in report['comparison'])
    return '\n'.join(lines)
