"""Public checker names and the shared Context for catalogue.yaml.

The stage modules implement each checker. Each takes a Context and returns
[(severity, message, where)]. Skip marks inapplicable checks. Missing reports
a required tool or design file that is unavailable."""
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from functools import cached_property

from ..footprint.read import (
    read_footprint,
    read_library,
)
from ..libraries import stock_dir, symbol_libs, symbol_names
from ..schematic import (
    erc_report,
    export,
    natural,
    symbols,
)
from ..sexpr import find_all, parse
from ..tools import ToolMissing, kicad_cli, need
from .board import (
    CORE_DRC as CORE_DRC,
    _arc_points as _arc_points,
    board_outline as board_outline,
    board_pads as board_pads,
    describe as describe,
    drc_coverage as drc_coverage,
    drc_items as drc_items,
    parts_off_board as parts_off_board,
    summarize as summarize,
    support_distances as support_distances,
    support_parts as support_parts,
)
from .common import (
    CONNECTOR as CONNECTOR,
    DRC_PLACEMENT as DRC_PLACEMENT,
    DRC_SILK as DRC_SILK,
    NO_DATASHEET as NO_DATASHEET,
    NOTHING_TO_CITE as NOTHING_TO_CITE,
    PASSIVE as PASSIVE,
    POWER_PIN as POWER_PIN,
    Missing as Missing,
    Skip as Skip,
)
from .engineering import (
    feasibility as feasibility,
)
from .footprints import (
    klc as klc,
    models as models,
    need_footprints as need_footprints,
    pad_box as pad_box,
    pad_geom as pad_geom,
    resolve_model as resolve_model,
    thermal_vias as thermal_vias,
    wire_pad_edge_findings as wire_pad_edge_findings,
    wire_pad_edges as wire_pad_edges,
    wire_pads as wire_pads,
)
from .manufacturing import (
    assembly_variant as assembly_variant,
    drc_final as drc_final,
    fab_outputs as fab_outputs,
    fab_parts as fab_parts,
)
from .placement import (
    BATTERY as BATTERY,
    CONNECTOR_REF as CONNECTOR_REF,
    CRYSTAL_NAME as CRYSTAL_NAME,
    CRYSTAL_REACH as CRYSTAL_REACH,
    CRYSTAL_REF as CRYSTAL_REF,
    ELECTROLYTIC as ELECTROLYTIC,
    FIDUCIALS as FIDUCIALS,
    IC_REF as IC_REF,
    LARGE_CHIP as LARGE_CHIP,
    LARGE_IC_AREA as LARGE_IC_AREA,
    LARGE_INDUCTOR_AREA as LARGE_INDUCTOR_AREA,
    LARGE_MLCC as LARGE_MLCC,
    LARGE_PASSIVE as LARGE_PASSIVE,
    LISTED as LISTED,
    MLCC_REACH as MLCC_REACH,
    REVISION as REVISION,
    SERIES_REF as SERIES_REF,
    SILK_TEXT as SILK_TEXT,
    SWITCH_NODE as SWITCH_NODE,
    TEST_POINT_REF as TEST_POINT_REF,
    TP_PAD as TP_PAD,
    TP_PITCH as TP_PITCH,
    BoardPart as BoardPart,
    _closer as _closer,
    _font as _font,
    _hole_keep as _hole_keep,
    _in_line as _in_line,
    _quiet_net as _quiet_net,
    _refs as _refs,
    _same_group as _same_group,
    _transform as _transform,
    _yes as _yes,
    board_parts as board_parts,
    bottom_side as bottom_side,
    clearances as clearances,
    crystals as crystals,
    drc_placement as drc_placement,
    farads as farads,
    fiducials as fiducials,
    footprint_courtyard as footprint_courtyard,
    is_crystal as is_crystal,
    is_fiducial as is_fiducial,
    is_mounting_hole as is_mounting_hole,
    is_test_point as is_test_point,
    loose_capacitors as loose_capacitors,
    mounting_holes as mounting_holes,
    never_on_bottom as never_on_bottom,
    noise_separation as noise_separation,
    probe_access as probe_access,
    silkscreen as silkscreen,
    test_points as test_points,
    thermal as thermal,
    zones as zones,
)
from .process import (
    DESC_VALUE as DESC_VALUE,
    NUMBER as NUMBER,
    PREFIX_ALIASES as PREFIX_ALIASES,
    UNIT_ALIASES as UNIT_ALIASES,
    UNIT_ROWS as UNIT_ROWS,
    cover as cover,
    covers as covers,
    datasheet_dirs as datasheet_dirs,
    datasheet_pdfs as datasheet_pdfs,
    datasheets as datasheets,
    description_values as description_values,
    in_datasheet as in_datasheet,
    inventory as inventory,
    part_numbers as part_numbers,
    pdf_lines as pdf_lines,
    pdf_text_problem as pdf_text_problem,
    pdftool as pdftool,
    read_inventory as read_inventory,
    squash as squash,
    stale_outputs as stale_outputs,
)
from .readonly import on_copy
from .routing import (
    ACID as ACID,
    BALANCE as BALANCE,
    CLOCK_TOKENS as CLOCK_TOKENS,
    CORNER as CORNER,
    CORNER_MAX as CORNER_MAX,
    COUPLED as COUPLED,
    DECOUPLING_REACH as DECOUPLING_REACH,
    FB_REACH as FB_REACH,
    FEEDBACK_NET as FEEDBACK_NET,
    GAP_TOLERANCE as GAP_TOLERANCE,
    GROUND_NAME as GROUND_NAME,
    KIND_WORDS as KIND_WORDS,
    LIGHT_PART as LIGHT_PART,
    OVERLAP as OVERLAP,
    OWN_HOLE as OWN_HOLE,
    PLANE_COVER as PLANE_COVER,
    PLANE_PART as PLANE_PART,
    PLANE_ZONE as PLANE_ZONE,
    POUR_CURRENT as POUR_CURRENT,
    SMALL_CHIP as SMALL_CHIP,
    SPOKE as SPOKE,
    STITCH_REACH as STITCH_REACH,
    SUPPLY_PINS as SUPPLY_PINS,
    TOMBSTONE as TOMBSTONE,
    VIA_IN_PAD_AREA as VIA_IN_PAD_AREA,
    NetUse as NetUse,
    _angle as _angle,
    _carrying as _carrying,
    _corners as _corners,
    _layer_oz as _layer_oz,
    _light as _light,
    _nearest as _nearest,
    _nets as _nets,
    _node as _node,
    _parts as _parts,
    _rail_sources as _rail_sources,
    _routed as _routed,
    _routing as _routing,
    _rule_lines as _rule_lines,
    _short as _short,
    _uv as _uv,
    _via_clusters as _via_clusters,
    arc_length as arc_length,
    board_copper as board_copper,
    board_setup as board_setup,
    clocks as clocks,
    copper_cleanup as copper_cleanup,
    decoupling as decoupling,
    diff_pairs as diff_pairs,
    drc_gate as drc_gate,
    gate_setup as gate_setup,
    ground_nets as ground_nets,
    ground_plane as ground_plane,
    is_clock_net as is_clock_net,
    load_cases as load_cases,
    net_classes as net_classes,
    net_uses as net_uses,
    operating_limits as operating_limits,
    pair_findings as pair_findings,
    power_paths as power_paths,
    power_widths as power_widths,
    reference_planes as reference_planes,
    return_vias as return_vias,
    signal_routing as signal_routing,
    stale_necks as stale_necks,
    stitching as stitching,
    switch_nodes as switch_nodes,
    track_shapes as track_shapes,
)
from .schematic import (
    ASCII_SIGNS as ASCII_SIGNS,
    ASCII_VALUE as ASCII_VALUE,
    BOTH_NAMES as BOTH_NAMES,
    CORE_ERC as CORE_ERC,
    DRIVES as DRIVES,
    GENERIC_CONNECTOR as GENERIC_CONNECTOR,
    NOTE_REACH as NOTE_REACH,
    RAIL_NAME as RAIL_NAME,
    SECTION_TITLE_LONG as SECTION_TITLE_LONG,
    SMALL_PAPER as SMALL_PAPER,
    _alternates as _alternates,
    _directions as _directions,
    _shown as _shown,
    _style_alternates as _style_alternates,
    _text_size as _text_size,
    connector_symbols as connector_symbols,
    connector_values as connector_values,
    dnp_notes as dnp_notes,
    drawing as drawing,
    drawn_pins as drawn_pins,
    erc_bom as erc_bom,
    named_nets as named_nets,
    pins_without_pads as pins_without_pads,
    power_nets as power_nets,
    rails_shorted as rails_shorted,
    sheet_links as sheet_links,
    sheet_style as sheet_style,
    stock_symbols as stock_symbols,
    typed_pins as typed_pins,
)


class Context:
    """The project and everything read from it, read once.  KiCad reads disposable copies of it
    (readonly.on_copy): a check writes nothing in the project."""

    def __init__(self, project, stages=None):
        self.p = project
        self.cfg = project.config
        self.stages = stages  # the stages this check runs; None: all of them

    def need_schematic(self):
        if not os.path.exists(self.p.schematic):
            raise Missing(f'no schematic at {os.path.relpath(self.p.schematic, self.p.root)}',
                          'schematic')
        try:
            need('kicad-cli')
        except ToolMissing as e:             # or one too old
            raise Missing(str(e)) from e

    @cached_property
    def exported(self):
        self.need_schematic()
        return on_copy(self.p, self.p.schematic, export)

    @property
    def nets(self):
        return self.exported[0]

    @property
    def comps(self):
        return self.exported[1]

    @cached_property
    def symbols(self):
        if not os.path.exists(self.p.schematic):
            raise Missing('no schematic yet', 'schematic')
        return symbols(self.p.schematic)

    @cached_property
    def fp_libs(self):
        """{nickname: .pretty path} from the project's fp-lib-table."""
        return self.p.fp_libs

    @cached_property
    def stock_libs(self):
        """{library: path} of KiCad's stock symbol libraries; Skip when there are none."""
        libs = symbol_libs()
        if not libs:
            raise Missing(f'no stock symbols at {stock_dir("symbols")} (see `kh doctor`)')
        return libs

    @cached_property
    def project_footprints(self):
        """{name: FootprintInfo} of the footprints in the project's own libraries."""
        out = {}
        for lib, path in self.fp_libs.items():
            if os.path.isdir(path) and os.path.abspath(path).startswith(self.p.root):
                out.update({f'{lib}:{k}': v for k, v in read_library(path).items()})
        return out

    @cached_property
    def used_stock_footprints(self):
        """{fpid: (FootprintInfo, 'C1, C2')} of the KiCad stock footprints that the
        schematic's parts use (libraries not in the project's fp-lib-table); {} without a
        schematic."""
        try:
            comps = self.comps
        except Missing:
            return {}
        users = {}
        for ref, c in sorted(comps.items(), key=lambda kv: natural(kv[0])):
            fpid = c['footprint']
            if fpid and ':' in fpid and fpid.split(':', 1)[0] not in self.fp_libs:
                users.setdefault(fpid, []).append(ref)
        out = {}
        for fpid, refs in users.items():
            path = self.footprint_file(fpid)
            if os.path.exists(path):
                out[fpid] = (read_footprint(path), ', '.join(refs))
        return out

    @cached_property
    def stock_symbols(self):
        """{symbol name: library} of KiCad's stock symbols."""
        out = {}
        for lib, path in self.stock_libs.items():
            for name in symbol_names(path):
                out.setdefault(name, lib)
        return out

    def footprint_file(self, fpid):
        lib, name = fpid.split(':', 1)
        d = self.fp_libs.get(lib) or os.path.join(stock_dir('footprints'), lib + '.pretty')
        return os.path.join(d, name + '.kicad_mod')

    @cached_property
    def board(self):
        if not os.path.exists(self.p.board):
            raise Missing(f'no board at {os.path.relpath(self.p.board, self.p.root)}', 'board')
        return self.p.board

    def run_drc(self, *extra):
        def drc(pcb):
            with tempfile.TemporaryDirectory() as d:
                out = os.path.join(d, 'drc.json')
                kicad_cli('pcb', 'drc', '--format', 'json', '--severity-all',
                          '--schematic-parity', *extra, '-o', out, pcb)
                with open(out, encoding='utf-8') as f:
                    report = json.load(f)
            for key in ('violations', 'unconnected_items', 'schematic_parity'):
                if not isinstance(report, dict) or not isinstance(report.get(key), list):
                    raise ValueError(f'incomplete DRC report (missing {key})')
            return report
        pcb = self.board
        try:
            return on_copy(self.p, pcb, drc)
        except (ToolMissing, RuntimeError, OSError, ValueError) as e:
            raise Missing(f'KiCad DRC failed: {e}') from e

    @cached_property
    def drc(self):
        return self.run_drc()

    @cached_property
    def board_tree(self):
        return parse(open(self.board, encoding='utf-8').read())

    @cached_property
    def board_parts(self):
        """{ref: BoardPart} of the board's footprints."""
        return board_parts(self.board_tree)

    @cached_property
    def board_pad_map(self):
        """{ref: [(pad, net, copper shape)]} (board_pads)."""
        return board_pads(self.board_tree)

    @cached_property
    def outline(self):
        """The board outline (shapely, page mm), or None without a closed one."""
        return board_outline(self.board_tree)

    @property
    def board_origin(self):
        """Page (x, y) of the outline's top-left corner: (0, 0) of the messages' (u, v)."""
        return tuple(self.outline.bounds[:2]) if self.outline is not None else (0.0, 0.0)

    @cached_property
    def intent(self):
        """The IntentReport: the project's [intent] resolved against the schematic and the
        board."""
        from ..intent import resolve_intent, take_snapshot
        if not os.path.exists(self.p.board):
            return resolve_intent(self.p, take_snapshot(self.p, rails=self.rails))
        return resolve_intent(self.p, take_snapshot(self.p, self.board_tree, self.copper,
                                                    self.rails))

    @property
    def placement(self):
        """What the design requires of its board: the read-only view of [intent]
        (intent.IntentView)."""
        return self.intent.view

    @cached_property
    def rails(self):
        """The power symbols' nets (power_nets); empty without a schematic."""
        try:
            return power_nets(self.symbols)
        except Skip:
            return set()

    @cached_property
    def copper(self):
        """The board's copper as the file holds it (pcb.routes.Copper)."""
        from ..pcb.routes import Copper
        return Copper(self.board_tree)

    @cached_property
    def solved_cases(self):
        """R3 and R8 use the same flows and temperature map for each load case."""
        from ..pcb.power import solve_cases
        view = self.placement
        return solve_cases(self.copper, view.load_cases, list(_layer_oz(self).values()),
                           self.outline, view.cooling)

    @cached_property
    def ground_nets(self):
        """The board's ground nets (ground_nets())."""
        return ground_nets(self)

    @cached_property
    def net_uses(self):
        """{net: NetUse}: each net's class and kind (net_uses())."""
        return net_uses(self)

    @cached_property
    def drc_filled(self):
        """DRC with the zones refilled first (the board file is left as it is)."""
        return self.run_drc('--refill-zones')

    @cached_property
    def erc(self):
        """KiCad's ERC report of the whole hierarchy, exclusions included and marked."""
        self.need_schematic()
        try:
            return on_copy(self.p, self.p.schematic, erc_report)
        except (ToolMissing, RuntimeError, OSError, ValueError) as e:
            raise Missing(f'KiCad ERC failed: {e}') from e

    def rel(self, path):
        return os.path.relpath(path, self.p.root)


# ------------------------------------------------------------------ evidence to compare
@dataclass(frozen=True)
class Violation:
    """One finding of ERC or DRC by what it is and where: its type, and its items' UUIDs and
    positions.  Its words are in the user's language and hold measured lengths, so two runs
    are never compared by them.  An item without a UUID in its file has '' here: KiCad makes
    one up for it, another one each time."""
    check: str                      # erc | drc | parity | connectivity | zone_fill
    type: str
    sheet: str = ''
    items: tuple = ()               # ((uuid, x, y), ...) in the report's mm, sorted
    excluded: bool = False
    severity: str = field(default='error', compare=False)
    message: str = field(default='', compare=False)


@dataclass
class Evidence:
    """What KiCad says of a project: the checks that ran, those that could not, and what the
    ones that ran found."""
    ran: list = field(default_factory=list)
    missing: dict = field(default_factory=dict)             # {check: why}
    violations: list = field(default_factory=list)
    disabled: list = field(default_factory=list)            # tests the project turned off
    nets: dict = field(default_factory=dict)                # the schematic's (export())

    @property
    def required(self):
        return [*self.ran, *self.missing]

    @property
    def gaps(self):
        """[(check, key)] of the tests turned off that a run without findings says too little
        without."""
        return [(check, key) for check, core in (('erc', CORE_ERC), ('drc', CORE_DRC))
                for key in sorted(core & set(self.disabled))]


UUID = re.compile(r'\((?:uuid|tstamp) "?([^"\s()]+)')


def file_uuids(p):
    """The UUIDs that the board and sheet files of project p hold."""
    out = set()
    for path in {p.board, p.schematic, *(os.path.join(p.kicad_dir, f) for _, _, f in p.sheets)}:
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                out.update(UUID.findall(f.read()))
    return out


def violation(check, v, sheet='', known=None):
    """The Violation of a report's entry; `known`: file_uuids() of the project."""
    def place(i):
        pos, uuid = i.get('pos') or {}, i.get('uuid', '')
        return (uuid if known is None or uuid in known else '',
                round(pos.get('x', 0), 4), round(pos.get('y', 0), 4))
    return Violation(check, v.get('type', ''), sheet, tuple(sorted(map(place, v.get('items', [])))),
                     bool(v.get('excluded')), v.get('severity', 'error'), describe(v))


def evidence(ctx):
    """The Evidence of a project: ERC and the netlist with a schematic, DRC and connectivity
    with a board, the parity of the two with both, and DRC on refilled zones with any."""
    out, known = Evidence(), file_uuids(ctx.p)
    sch, pcb = (os.path.exists(p) for p in (ctx.p.schematic, ctx.p.board))

    def run(check, call):
        try:
            found = call()
        except (Missing, ToolMissing, RuntimeError, OSError, ValueError) as e:
            out.missing[check] = str(e)
            return
        out.ran.append(check)
        out.violations += found

    def rows(check, report, key):
        return [violation(check, v, known=known) for v in report[key]]

    def erc():
        from ..schematic import excluded_twins
        out.disabled += [t['key'] for t in ctx.erc.get('ignored_checks', [])]
        twins = excluded_twins(ctx.p.schematic, ctx.erc)
        return [violation('erc', {**v, 'excluded': True} if id(v) in twins else v,
                          s.get('uuid_path') or s.get('path', ''), known)
                for s in ctx.erc['sheets'] for v in s['violations']]

    def netlist():
        out.nets = ctx.nets
        return []

    def drc():
        out.disabled += [t['key'] for t in ctx.drc.get('ignored_checks', [])]
        return rows('drc', ctx.drc, 'violations')
    if sch:
        run('erc', erc)
        run('netlist', netlist)
    if pcb:
        run('drc', drc)
        run('connectivity', lambda: rows('connectivity', ctx.drc, 'unconnected_items'))
        if sch:
            run('parity', lambda: rows('parity', ctx.drc, 'schematic_parity'))
        if find_all(ctx.board_tree, 'zone'):
            run('zone_fill', lambda: rows('zone_fill', ctx.drc_filled, 'violations')
                + rows('zone_fill', ctx.drc_filled, 'unconnected_items'))
    return out
