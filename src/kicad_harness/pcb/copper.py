"""Scripted copper on a placed board: a hook draws tracks, vias and zones, with no part moved.

`kh build` draws a new board's copper with it (route_new()), as often as its program asks, and
leaves no trace of the run.  Afterwards the board is the source: its copper is edited (`kh
edit`), never replaced (refuse_native()).

route() is the same step on its own, for boards outside a project; no command calls it.  Each
run clears the copper and draws it again, and a hash of what it drew stays in the board's
properties: when the copper was changed since, the next run stops unless forced."""
import os
from dataclasses import dataclass, field

# what route() leaves, and a build must not
from ._shared.copper import HASH_PROPERTY as HASH_PROPERTY


@dataclass
class RouteResult:
    output: str
    tracks: int
    vias: int
    zones: int
    log: list
    shorts: list = field(default_factory=list)     # the log's lines on shorts DRC can't see

    def as_dict(self):
        return dict(output=self.output, tracks=self.tracks, vias=self.vias, zones=self.zones,
                    log=self.log)


def refuse_native(pcb):
    """ValueError when `pcb` is an existing board of a project with a kicad-harness.toml."""
    from ..project import config_root
    if os.path.exists(pcb) and config_root(pcb):
        raise ValueError(
            f'{pcb}: the board of a project is the source, and this would replace all of its '
            'copper. Edit it in KiCad, or with `kh edit`, which keep the rest')


def route(spec, out=None, force=False, save=True, *, hook=None):
    """Run a portable hook on the spec's `onto` board and return RouteResult.  Internal.

    If supplied, hook(ctx) replaces the script named in the spec. Both entry
    points enforce the same manual edit guard and save only after success.
    """
    from .backend import current
    return current().route(spec, out, force, save, hook=hook)


def route_new(spec, hook):
    """Draw the copper of the board `kh build` is making: hook(ctx) draws all of it, and a
    second call in the run draws it again.  The board keeps no hash of it."""
    from .backend import current
    return current().route(spec, None, False, True, hook=hook, fresh=True)
