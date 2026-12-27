"""Compare proposed placement and local routing changes on disposable snapshots."""
import math
import os
import tempfile
from typing import Literal, Union

from pydantic import Field, TypeAdapter, model_validator

from . import project, session, transaction
from .harness import inputs
from .intent import Strict
from .pcb import repair
from .rules import checks


class Move(Strict):
    ref: str = Field(min_length=1)
    dx_mm: float = 0
    dy_mm: float = 0

    @model_validator(mode='after')
    def moved(self):
        if not self.dx_mm and not self.dy_mm:
            raise ValueError('specify a nonzero displacement in mm')
        return self


class Candidate(Strict):
    name: str = Field(min_length=1)
    moves: list[Move] = Field(min_length=1)
    repair: Union[dict, Literal[False]] = Field(default_factory=dict)

    def program(self, p):
        # Only validated strings and numbers as Python literals. No script from the file.
        lines = ['def edit(ctx):']
        for move in self.moves:
            lines.append(f'    ctx.pcb.move({move.ref!r}, {move.dx_mm!r}, {move.dy_mm!r})')
        if self.repair is not False:
            limits = repair.settings(p, self.repair).model_dump()
            lines.append(f'    ctx.pcb.repair({limits!r})')
        return '\n'.join(lines)


def metrics(p):
    ctx = checks.Context(p)
    cu = ctx.copper
    result = dict(length_mm=math.fsum(t.length for t in cu.tracks), vias=len(cu.vias))
    try:
        result['operating_limits'] = checks.operating_limits(ctx).measurements['requirements']
    except checks.Skip:
        pass
    return result


def compare(path, data):
    p = project.load_project(path)
    project.refuse_unsupported(p.root)
    if not os.path.isfile(p.board):
        raise ValueError('trials need a saved board')
    candidates = TypeAdapter(list[Candidate]).validate_python(data)
    if not candidates or len({c.name for c in candidates}) != len(candidates):
        raise ValueError('give one or more candidates with distinct names')
    programs = [c.program(p) for c in candidates]
    with tempfile.TemporaryDirectory(prefix='kh-trials-') as folder:
        base = session.stage(p, os.path.join(folder, 'base'))
        before = inputs.sources(base)
        results = []
        for i, (candidate, program) in enumerate(zip(candidates, programs)):
            trial = session.stage(base, os.path.join(folder, str(i)))
            result = transaction.run(trial.pro, source=program, mode='headless')
            row = dict(name=candidate.name, accepted=result.status == 'applied',
                       status=result.status, blockers=result.blockers, checks=result.checks)
            if row['accepted']:
                updated = project.load_project(trial.pro)
                changed = inputs.changed(before, inputs.sources(updated))
                if changed != [os.path.relpath(trial.board, trial.root)]:
                    raise ValueError(f'unexpected changes during trial: {changed}')
                row['metrics'] = metrics(updated)
            results.append(row)
        if inputs.sources(project.load_project(path)) != before:
            raise ValueError('design changed during comparison, repeat on a stable snapshot')
        return dict(sources=before, base=metrics(base), candidates=results)


def describe(report):
    def numbers(m):
        return f"{m['length_mm']:.3f} mm of tracks, {m['vias']} vias"
    lines = ['Original  ' + numbers(report['base'])]
    for row in report['candidates']:
        detail = numbers(row['metrics']) if row['accepted'] else ', '.join(
            b['message'] for b in row['blockers'])
        verdict = 'accepted on copy' if row['accepted'] else row['status']
        lines.append(f"{row['name']}  {verdict}  {detail}")
    return '\n'.join(lines)
