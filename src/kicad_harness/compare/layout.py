"""Side-by-side images: each IC group as placed on the board next to the datasheet's
layout example.  The groups are those of [intent]; the figures are given with the command and
kept nowhere (Figures).

- Left: the figure, cropped from the datasheet page.
- Right: the group drawn from the board file: pads (top red, bottom blue, plated holes
  yellow), courtyards, references and the ratsnest of the group's nets (ground nets
  left out).  Other parts are grey, the board outline black.
- The view is turned (and mirrored for an IC on the bottom, i.e. seen from below) so the
  IC's pin 1 is top-left, as most datasheet figures draw it, unless the figure asks to
  keep the board's axes (view: board).  A figure of a bottom side drawn 'viewed from top'
  sets seen_from: top.  A group without an IC is centred on its first member."""
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict, Field

from ..pcb.spec import Figure
from ..settings import validate


class Figures(BaseModel):
    """What `kh pcb layout-compare` reads: a datasheet figure per group."""
    model_config = ConfigDict(extra='forbid')
    figures: dict[str, Figure] = Field(min_length=1, description='by the name of the group in '
                                       '[[intent.groups]]; `pdf` starts at the project folder')


def comparison(p, data, source='figures'):
    """What run_spec() draws for project p: its [intent] groups as they are on the board, with
    the figures of `data` (see Figures).  ValueError for a group that isn't there."""
    from ..intent import resolve_intent, take_snapshot
    figures = validate(Figures, data, source).figures
    view = resolve_intent(p, take_snapshot(p)).view
    groups = {g.name: g for g in view.groups if g.refs}
    lost = [n for n in figures if n not in groups]
    if lost:
        raise ValueError(f'{source}: no group {", ".join(map(repr, lost))} with parts on the board '
                         f'in [[intent.groups]] (it has {", ".join(map(repr, groups)) or "none"})')
    return SimpleNamespace(
        project_name=p.config.name, onto=None, origin=(0.0, 0.0), reserved=(), path=p.path,
        placer=view.placer, groups=[SimpleNamespace(
            name=n, ic=groups[n].ic, figure=fig,
            members=[SimpleNamespace(ref=r) for r in groups[n].refs])
            for n, fig in figures.items()])


def run_spec(spec, pcb, outdir, title=None):
    """One image per group with a figure: <n>_<ic>.png.  Returns the paths written."""
    from ..pcb.backend import current
    return current().compare_layout(spec, pcb, outdir, title)
