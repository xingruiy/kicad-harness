"""The contract between the public PCB API and the code that drives KiCad.

The public workflows pass file paths and specs. Only portable results and hook
interfaces cross the boundary. The backend owns board lifetimes, including edits and
saves, and is imported on first use.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Optional, Protocol

if TYPE_CHECKING:
    from .build import Result
    from .copper import RouteResult
    from .fanout import FanoutResult
    from .hooks import HookContext


class Backend(Protocol):
    def place(self, spec, out, save, *,
              hook: Optional[Callable[[HookContext], None]] = None) -> Result: ...
    def positions(self, pcb, origin) -> dict[str, tuple[float, float, float, str]]: ...
    def route(self, spec, out, force, save, *,
              hook: Optional[Callable[[HookContext], None]],
              fresh: bool = False) -> RouteResult: ...
    def escape(
        self,
        pcb,
        ref,
        via,
        width,
        out,
        skip_nets,
        save,
        surface_rings,
        plane_nets,
        replace,
        prune,
        directions,
        plane_width,
    ) -> FanoutResult: ...
    def assembly(self, pcb, out, models, origin) -> str: ...
    def compare_layout(self, spec, pcb, outdir, title) -> list[str]: ...
    def compare_footprints(self, spec, only) -> tuple[list, list]: ...
    def wire_pad_edge_findings(self, board, names, edge) -> list: ...


def current() -> Backend:
    """KiCad 11 over its IPC API, on the kicad-cli in use (tools.which)."""
    from ..tools import ToolMissing, kicad_command
    try:
        from ._ipc import Backend as IPCBackend
    except ModuleNotFoundError as exc:
        if (exc.name or '').split('.')[0] != 'kipy':
            raise
        raise ToolMissing('kicad-python is not installed: install kicad-harness again') from exc
    return IPCBackend(kicad_command())
