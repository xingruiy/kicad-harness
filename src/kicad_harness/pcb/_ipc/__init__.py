"""KiCad 11 over its IPC API. Each call owns an isolated set of headless sessions.

`cli` is the command line that starts kicad-cli (tools.kicad_command)."""

import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from kipy.board_types import BoardLayer as L, BoardPolygon, BoardRectangle, BoardSegment, Track, Via
from kipy.geometry import Vector2
from kipy.proto.board import board_types_pb2 as bt
from kipy.util.units import to_mm

from .. import ipc
from .._shared import driver
from .board import Board, Conductor
from .geometry import Polys
from .views import Graphic


class Session:
    DEGREES_T = 0
    EDA_ANGLE = staticmethod(lambda value, unit: value)
    F_Cu = L.BL_F_Cu
    B_Cu = L.BL_B_Cu
    F_CrtYd = L.BL_F_CrtYd
    B_CrtYd = L.BL_B_CrtYd
    F_Fab = L.BL_F_Fab
    F_Mask = L.BL_F_Mask
    F_Paste = L.BL_F_Paste
    F_SilkS = L.BL_F_SilkS
    B_SilkS = L.BL_B_SilkS
    ERROR_INSIDE = 0
    PAD_ATTRIB_SMD = bt.PT_SMD
    PAD_ATTRIB_NPTH = bt.PT_NPTH
    PAD_ATTRIB_PTH = bt.PT_PTH
    PAD_PROP_HEATSINK = bt.PFP_HEATSINK
    PAD_SHAPE_CIRCLE = bt.PSS_CIRCLE
    PAD_SHAPE_OVAL = bt.PSS_OVAL
    SHAPE_T_SEGMENT = BoardSegment
    SHAPE_T_RECTANGLE = BoardRectangle
    SHAPE_T_POLY = BoardPolygon
    PCB_SHAPE = Graphic
    PCB_TRACE_T = Track
    PCB_VIA_T = Via
    PCB_LAYER_ID_COUNT = 0
    SHAPE_POLY_SET = Polys
    VECTOR2I = staticmethod(Vector2.from_xy)
    FromMM = staticmethod(lambda mm: round(mm * 1e6))  # kipy's from_mm makes 8199999 of 8.2
    ToMM = staticmethod(to_mm)

    def __init__(self, cli):
        self.cli = cli
        self.stack = ExitStack()

    def __enter__(self):
        self.stack.callback(driver.bindings.reset, driver.bindings.set(lambda: self))
        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def LoadBoard(self, path):
        return Board(self.stack.enter_context(ipc._board(path, self.cli, project=True)), path)

    def PCB_TRACK(self, board):
        return Conductor(board, Track())

    def PCB_VIA(self, board):
        return Conductor(board, Via())

    def SaveBoard(self, out, board):
        save(board.api, out)

    def FootprintLoad(self, lib, name):
        from .library import seed

        # Cache the comparison layers before closing this library's server.
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.kicad_pcb"
            path.write_text(seed([Path(lib) / (name + ".kicad_mod")]))
            with ipc._board(path, self.cli) as api:
                board = Board(api, path)
                fp = board.fps[0]
                for lid in (self.F_Cu, self.F_Mask, self.F_Paste):
                    if any(p.IsOnLayer(lid) for p in fp.pads):
                        board.pad_shapes(lid)
                return fp


def save(api, out, modify=None, spec=None, log=None):
    target = Path(out).absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / target.name
        api.save_as(str(stage), include_project=False)
        if not stage.is_file():
            raise RuntimeError("KiCad failed to save the board")
        if spec is not None:
            from shutil import copyfile

            from ..setup import apply

            project = target.with_suffix(".kicad_pro")
            source = Path(spec.project_dir) / (spec.project_name + ".kicad_pro")
            if spec.onto:
                original = Path(spec.path(spec.onto)).with_suffix(".kicad_pro")
                if original.exists():
                    source = original
            staged = stage.with_suffix(".kicad_pro")
            if project.exists() or source.exists():
                copyfile(project if project.exists() else source, staged)
            # apply() puts the neck-downs in the .kicad_dru beside the board, next to the
            # user's own rules
            rules, staged_rules = (p.with_suffix(".kicad_dru") for p in (target, stage))
            if rules.exists():
                copyfile(rules, staged_rules)
            log.extend(apply(spec, str(stage)))
            if spec.drc_exclusions:
                from ..build import exclude_drc

                count, missed = exclude_drc(str(stage), spec.drc_exclusions)
                log.append(
                    f"DRC exclusions: {count} written, {count - len(missed)} honoured by KiCad"
                )
                log.extend(f"WARNING: DRC exclusion not honoured by KiCad: {m}" for m in missed)
        if modify:
            modify(stage)
        if spec is not None:
            for made, final in ((staged, project), (staged_rules, rules)):
                if made.exists():
                    os.replace(made, final)
        os.replace(stage, target)


class Backend:
    def __init__(self, cli):
        self.cli = cli

    def positions(self, pcb, origin):
        return ipc.positions(pcb, origin, cli=self.cli)

    def wire_pad_edge_findings(self, board, names, edge):
        from .._shared.footprints import wire_pad_edge_findings

        with Session(self.cli):
            return wire_pad_edge_findings(board, names, edge)

    def compare_layout(self, spec, pcb, outdir, title):
        from .._shared.layout import run_spec

        with Session(self.cli):
            return run_spec(spec, pcb, outdir, title)

    def compare_footprints(self, spec, only):
        from .._shared.footprint import run_spec

        with Session(self.cli):
            return run_spec(spec, only)

    def escape(self, *args, **kwargs):
        from .._shared.fanout import fanout

        with Session(self.cli):
            return fanout(*args, **kwargs)

    def assembly(self, pcb, out, models, origin):
        from .drawing import Drawer

        with Session(self.cli) as s:
            b = s.LoadBoard(pcb)
            changed = []
            for fp in b.fps:
                for model in fp.raw.definition.models:
                    if "${KIPRJMOD}" in model.filename:
                        model.filename = model.filename.replace(
                            "${KIPRJMOD}", str(Path(pcb).absolute().parent)
                        )
                        if fp.raw not in changed:
                            changed.append(fp.raw)
            if changed:
                b.api.update_items(changed)
            d = Drawer(b, origin)
            for item in models:
                # this copy is only looked at, and the viewer can hide what is in no position file
                d.model_only(*item, in_position_files=True)
            save(b.api, out)
            return out

    def route(self, spec, out=None, force=False, save=True, *, hook=None, fresh=False):
        from .routing import route

        with Session(self.cli) as s:
            return route(s, spec, out, force, save, hook, fresh)

    def place(self, spec, out=None, save=True, *, hook=None):
        from .placement import place

        with Session(self.cli) as s:
            return place(s, spec, out, save, hook)
