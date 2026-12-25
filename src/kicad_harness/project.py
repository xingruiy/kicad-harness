"""A KiCad project as kicad-harness sees it: its KiCad files, and the settings and intent in
kicad-harness.toml.

    my-board/
      <name>.kicad_pro       the KiCad project, in the root: .kicad_pro / .kicad_sch
      <name>.kicad_sch         (and any sub-sheets) / .kicad_pcb, fp-lib-table,
      fp-lib-table             sym-lib-table
      sym-lib-table
      library/               <name>.kicad_sym, <name>.pretty, <name>.3dshapes
      kicad-harness.toml     settings (below) and [intent]; its folder is the project root
      datasheets/            the user's: one PDF per part, Part_function_Vendor-DocID.pdf
      docs/, fab/            exports, when asked for (kh sch render, kh pcb fab)

`kh init` writes the KiCad files and the TOML of a new project.  One that exists needs only
the TOML (`kh init .`), or nothing at all: its KiCad files are the source, and what they don't
say (which parts serve which, what a net carries) goes in the TOML's [intent] table
(intent.py).  kicad-harness keeps nothing else in a project (harness/state.py), and refuses
settings of another schema_version before it writes anything (refuse_unsupported()).

    p = load_project('my-board')       # or 'my-board/amp.kicad_pro'
    p.schematic, p.board, p.sheets, p.fp_libs, p.config.fab, p.intent
"""
import glob
import json
import os
import sys
from functools import cached_property
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .footprint.geometry import awg_diameter
from .houses import House, house_names, profile
from .ids import uid
from .intent import Intent, forbidden, parse_intent, refuse
from .settings import UnsupportedSchema, install, validate
from .sexpr import KICAD, SCHEMATIC_FORMAT
from .symbol import EMPTY_LIB

if sys.version_info >= (3, 11):
    import tomllib
else:                                   # pragma: no cover
    import tomli as tomllib

CONFIG = 'kicad-harness.toml'


def config_file(folder):
    """The settings file in folder (kicad-harness.toml), or None."""
    path = os.path.join(folder, CONFIG)
    return path if os.path.exists(path) else None


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class WireSmd(Strict):
    """How large a surface wire pad is (wire_smd_pad_size): the lead's diameter plus
    `margin` each side, `lap` diameters plus `end` mm long, at least `min_len`."""
    margin: float = Field(0.3, ge=0, description='mm of copper each side of the lead')
    lap: float = Field(3, gt=0, description='lead diameters of solder joint along the pad')
    end: float = Field(1.0, ge=0, description='mm added to the lap length')
    min_len: float = Field(2.0, ge=0, description='mm, the shortest pad')


class Fab(Strict):
    """Manufacturing choices: what the footprint rules check against, and what
    `kh pcb fab` makes for the board house."""
    thermal_via_drill: float = Field(0.3, description='mm; a standard mechanical drill, '
                                     'larger than the 0.2 mm many datasheets show')
    thermal_via_pad: float = 0.5
    paste_to_drill: float = Field(0.1, description='paste window edge to via hole, minimum')
    thermal_vias_filled: bool = Field(False, description='the house fills and caps the vias '
                                      'in pads (ordered as such): paste may print over them')
    min_pad_gap: float = 0.15
    wire_awg: int = Field(26, description='largest wire soldered into wire pads')
    wire_pad_edge: float = Field(0.5, description='wire pad copper to board edge and to the '
                                 'next wire pad, minimum')
    wire_mount: Literal['hole', 'surface'] = Field(
        'hole', description='wires go through plated holes, or onto surface pads (boards '
        'without plated holes such as aluminum, or by choice; pads may sit on both sides, '
        'joined by stitching vias)')
    wire_smd: WireSmd = Field(
        default_factory=WireSmd, description='surface wire pad size: F3 checks the pads '
        "against it, and wire_pads(..., smd=) draws them to it")
    sides: Literal['both', 'top'] = Field(
        'both', description='copper sides made: "top" for a single-sided board (aluminum, '
        'one-layer FR-4): `kh pcb fab` sends only F.Cu and the front layers, and '
        'fails while anything is on the back or a hole is plated')
    house: str = Field(
        'jlcpcb', description='board house profile: the BOM and placement file columns of '
        '`kh pcb fab` and its part numbers; built in: ' + ', '.join(house_names()) +
        ', or one of `houses`.  Gerber and drill settings are the same for all')
    houses: dict[str, House] = Field(
        default_factory=dict, description="the project's own house profiles, by name")
    output: str = Field('fab', description='folder `kh pcb fab` writes, relative to the '
                        'root')
    name: Optional[str] = Field(None, description='what `kh pcb fab` names its files after '
                                '(e.g. "board-revB"); default: the board file\'s name')
    assembly: bool = Field(True, description='the house places parts: write the BOM and '
                           'placement file, check part numbers')
    part_field: str = Field('LCSC', description="field holding the house's part number")
    exclude: list[str] = Field(default_factory=list, description='refs the house does not '
                               'place (parts you fit yourself)')
    rotation_field: str = Field('Rotation Offset', description="field with degrees added to a "
                                "part's rotation in the placement file, where the house's "
                                "convention differs from KiCad's")

    @field_validator('wire_awg')
    @classmethod
    def known_gauge(cls, v):
        awg_diameter(v)
        return v

    @model_validator(mode='after')
    def known_house(self):
        self.profile()
        return self

    def profile(self, name=None):
        """The houses.House called `name` (default: house), the project's own first."""
        return profile(name or self.house, self.houses)


class Bom(Strict):
    rating_field: str = 'Rating'
    rating_prefixes: list[str] = Field(default_factory=lambda: ['R', 'C', 'L'])
    package_field: str = 'Package'
    require_datasheet: bool = True
    inventory: Optional[str] = Field(None, description='parts the user stocks (.csv/.xlsx/'
                                     '.xls): reuse them first')
    inventory_field: str = Field('LCSC', description='field that names the stocked part')


class Tooling(Strict):
    """What the user has on the bench, so designs don't assume tools they lack (a debug
    port for a cable they don't own)."""
    debug_probes: list[str] = Field(default_factory=list,
                                    description='e.g. ["ST-Link V3", "1.27 mm pogo clip"]')
    notes: list[str] = Field(default_factory=list)


class Harness(Strict):
    """How the harness (kh stage, the Claude Code hooks) treats this project."""
    stop: Literal['block', 'warn', 'off'] = Field(
        'block', description='the Stop hook, when the session changed files whose checks '
        'find errors: "block" keeps the agent working (fix, waive or ask the user), "warn" '
        'tells the user only, "off"')
    dirs: list[str] = Field(default_factory=list, description='top-level folders allowed '
                            'besides the project layout (the hooks deny others)')


class Repair(Strict):
    """How far `ctx.pcb.repair()` of `kh edit` may go round the pads that an edit moved or
    added.  It never routes a whole board: past these limits it says what is in the way."""
    margin_mm: float = Field(5.0, gt=0, le=100, description='mm round the changed pads, before '
                             'and after, that it looks for a way in first')
    max_margin_mm: float = Field(20.0, gt=0, le=100, description='mm it widens that to, by '
                                 'doubling, before it touches a neighbouring net')
    max_neighbor_nets: int = Field(2, ge=0, le=10, description='other nets whose unlocked '
                                   'tracks it may lay anew where they are in the way; 0: none')
    max_attempts: int = Field(8, ge=1, le=50, description='candidates it makes, each from the '
                              'board as it is')
    grid_mm: float = Field(0.1, ge=0.02, le=0.5, description='step of its routing grid: finer '
                           'for fine-pitch pads, and slower')

    @model_validator(mode='after')
    def widens(self):
        if self.margin_mm > self.max_margin_mm:
            raise ValueError('margin_mm is above max_margin_mm')
        return self

    def margins(self):
        """The margins to try, the narrowest first."""
        out = [self.margin_mm]
        while out[-1] < self.max_margin_mm:
            out.append(min(2 * out[-1], self.max_margin_mm))
        return out


SCHEMA = 1             # the schema_version read


class NativeSettings(Strict):
    """The [project] table.  The saved KiCad project supplies geometry and connectivity."""
    schema_version: Literal[1] = Field(description='the version of this file format')
    name: str = Field(description="the .kicad_pro's name, without the extension")
    kicad_dir: str = Field('.', description='folder of the .kicad_pro, relative to the root; '
                           'default the root itself')
    datasheets: str = 'datasheets'
    docs: str = 'docs'
    fab: Fab = Field(default_factory=Fab)
    bom: Bom = Field(default_factory=Bom)
    tooling: Tooling = Field(default_factory=Tooling)
    harness: Harness = Field(default_factory=Harness)
    repair: Repair = Field(default_factory=Repair, description='limits of the automatic repair '
                           'of a board that an edit changed (`kh edit`: ctx.pcb.repair())')


class ProjectFile(Strict):
    """kicad-harness.toml, for `kh schema project`."""
    project: NativeSettings
    intent: Intent = Field(default_factory=Intent)


class AmbiguousProject(FileNotFoundError):
    """More than one KiCad project could be meant."""


class ProjectPaths:
    """A project root, its settings and its declared intent; works without
    kicad-harness.toml too (defaults, name from the one .kicad_pro found)."""

    def __init__(self, root, config, intent=None):
        self.root, self.config, self.intent = os.path.abspath(root), config, intent

    @property
    def kicad_dir(self):
        return os.path.normpath(os.path.join(self.root, self.config.kicad_dir or '.'))

    @property
    def schematic(self):
        return os.path.join(self.kicad_dir, self.config.name + '.kicad_sch')

    @property
    def board(self):
        return os.path.join(self.kicad_dir, self.config.name + '.kicad_pcb')

    @property
    def library(self):
        return os.path.join(self.kicad_dir, 'library')

    @property
    def datasheets(self):
        return os.path.join(self.root, self.config.datasheets)

    @property
    def docs(self):
        return os.path.join(self.root, self.config.docs)

    def path(self, p):
        return p if not p or os.path.isabs(p) else os.path.join(self.root, p)


class Project(ProjectPaths):
    """The resolved project: its paths, settings and intent, and what its own KiCad files
    name (the hierarchy, the library tables), read when first asked for."""

    @property
    def pro(self):
        return os.path.join(self.kicad_dir, self.config.name + '.kicad_pro')

    @cached_property
    def sheets(self):
        """[(sheet path by names, UUID path, file)]: the root sheet, then every sheet under
        it, one entry per copy, and so for each more top-level sheet the project has; []
        without a schematic."""
        from .schematic import sheet_instances
        return sheet_instances(self.schematic) if os.path.exists(self.schematic) else []

    @cached_property
    def missing_sheets(self):
        """The sheet files the hierarchy names that aren't there."""
        from .schematic import sheet_tree, top_sheets
        if not os.path.exists(self.schematic):
            return []
        there = lambda f: os.path.exists(os.path.join(self.kicad_dir, f))
        files = {f for _, f in top_sheets(self.schematic)}
        for top in filter(there, sorted(files)):
            files |= {f for _, f in sheet_tree(os.path.join(self.kicad_dir, top))}
        return sorted(f for f in files if not there(f))

    @cached_property
    def fp_libs(self):
        """{nickname: .pretty path} of the project's own fp-lib-table."""
        from .libraries import lib_table as read_table
        return read_table(self.kicad_dir, 'fp')

    @cached_property
    def sym_libs(self):
        """{nickname: path} of the project's own sym-lib-table."""
        from .libraries import lib_table as read_table
        return read_table(self.kicad_dir, 'sym')


def find_kicad_pro(root):
    hits = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith('.') and not x.endswith('-backups')]
        hits += [os.path.join(d, f) for f in files if f.endswith('.kicad_pro')]
    return sorted(hits)


def read_settings(cfg):
    """(NativeSettings, Intent) of a settings file; SettingsError says what is wrong with it.
    It takes [project] and [intent] and nothing else, and refuses what a project may not
    declare (intent.FORBIDDEN).  UnsupportedSchema for another schema_version, or none."""
    with open(cfg, 'rb') as f:
        data = tomllib.load(f)
    table = data.get('project', data)
    table = table if isinstance(table, dict) else {}
    version = table.get('schema_version')
    if version is None:
        raise UnsupportedSchema(f'{cfg}: no schema_version. Nothing was changed. Set '
                                f'`schema_version = {SCHEMA}` under [project], then run `kh check`')
    if type(version) is not int or version != SCHEMA:
        raise UnsupportedSchema(f'{cfg}: schema_version {version!r}; this kicad-harness reads '
                                f'{SCHEMA}.  Written for a newer one? Update it: {install()[1]}')
    problems = [f'{k}: the tables are [project] and [intent] only'
                for k in data if k not in ('project', 'intent')]
    problems += forbidden(table, 'project', deep=False)
    refuse(problems, cfg)
    return (validate(NativeSettings, table, f'{cfg} [project]'),
            parse_intent(data.get('intent', {}), f'{cfg} [intent]'))


def refuse_unsupported(root):
    """Raise UnsupportedSchema for a folder whose settings this kicad-harness doesn't read: to
    call before the first write.  What else is wrong with its settings is for the command that
    reads them to say."""
    cfg = config_file(root)
    if cfg:
        try:
            read_settings(cfg)
        except UnsupportedSchema:
            raise
        except ValueError:
            pass


def refuse_unsupported_file(path):
    """refuse_unsupported() for the project that a KiCad file belongs to."""
    refuse_unsupported(config_root(path) or os.path.dirname(os.path.abspath(path)))


def _bare(root, pro):
    """The project of a .kicad_pro without kicad-harness.toml, with nothing declared."""
    return Project(root, NativeSettings(
        schema_version=SCHEMA, name=os.path.splitext(os.path.basename(pro))[0],
        kicad_dir=os.path.relpath(os.path.dirname(pro), root)))


def _pros(folder):
    return sorted(glob.glob(os.path.join(glob.escape(folder), '*.kicad_pro')))


def _holds(p, path):
    """Whether a KiCad file is project p's: its .kicad_pro, its board or one of its sheets."""
    if path in (p.pro, p.board, p.schematic):
        return True
    return path.endswith('.kicad_sch') and any(
        os.path.normpath(os.path.join(p.kicad_dir, f)) == path for _, _, f in p.sheets)


def _sheet_owner(path):
    """The .kicad_pro whose hierarchy holds a sheet file that has none of its own name: in
    the nearest folder at or above it with any.  None when there are none, or when those
    above don't use it; AmbiguousProject when several do, or none of those beside it."""
    here = d = os.path.dirname(path)
    while not _pros(d):
        if d == os.path.dirname(d):
            return None
        d = os.path.dirname(d)
    pros = _pros(d)
    mine = [pro for pro in pros if _holds(_bare(d, pro), path)]
    names = lambda xs: ', '.join(map(os.path.basename, xs))
    if len(mine) > 1:
        raise AmbiguousProject(f'{path}: a sheet of {names(mine)}: point at one of them')
    if not mine and d == here:
        raise AmbiguousProject(f'{path}: beside {names(pros)}, but no project there uses it: '
                               'point at the .kicad_pro meant')
    return mine[0] if mine else None


def _load_file(path):
    """load_project() of a KiCad file."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f'{path}: no such KiCad file')
    d = os.path.dirname(path)
    root = config_root(path)                          # a kicad-harness.toml above wins
    if root:
        p = load_project(root)
        if _holds(p, path):
            return p
        if p.kicad_dir == d:
            raise AmbiguousProject(f'{path}: {config_file(root)} there is for '
                                   f'{p.config.name}: select a file in that project')
    if path.endswith('.kicad_sch') and not os.path.exists(path[:-len('sch')] + 'pro'):
        path = _sheet_owner(path) or path
    return _bare(os.path.dirname(path), path)


def _load_settings(root):
    """load_project() of a folder with a settings file."""
    cfg = config_file(root)
    p = Project(root, *read_settings(cfg))
    if os.path.exists(p.pro):
        return p
    lost, others = f'{cfg}: no {p.config.name}.kicad_pro in {p.kicad_dir}', _pros(p.kicad_dir)
    if others:
        raise AmbiguousProject(f'{lost}, which holds {", ".join(map(os.path.basename, others))}'
                               ': set `name` to the one meant')
    found = [os.path.relpath(x, root) for x in find_kicad_pro(root)]
    raise FileNotFoundError(f'{lost}: set `name` and `kicad_dir` to the KiCad project'
                            + (f' (found {", ".join(found)})' if found else ''))


def load_project(path='.'):
    """The Project at `path`: a folder (with or without kicad-harness.toml, or inside a
    project that has one), a kicad-harness.toml, or a .kicad_pro / .kicad_sch / .kicad_pcb.
    AmbiguousProject when several could be meant, FileNotFoundError when there is none,
    UnsupportedSchema for one that this kicad-harness doesn't read."""
    path = os.path.abspath(path)
    if path.endswith(('.kicad_pro', '.kicad_sch', '.kicad_pcb')):
        return _load_file(path)
    if os.path.isfile(path):
        path = os.path.dirname(path)
    if config_file(path):
        return _load_settings(path)
    pros = find_kicad_pro(path)
    root = config_root(path) if pros else None
    if root:                             # the settings above, when they are for what is here
        p = load_project(root)
        if path == p.kicad_dir or pros == [p.pro]:
            return p
    if len(pros) > 1:
        raise AmbiguousProject(f'{path}: no {CONFIG}, and {len(pros)} .kicad_pro files found ('
                               f'{", ".join(os.path.relpath(p, path) for p in pros)}); point '
                               'at one or run `kh init --kicad-dir`')
    if not pros:
        raise FileNotFoundError(f'{path}: no {CONFIG}, and 0 .kicad_pro files found;'
                                ' point at one or run `kh init`')
    return _bare(path, pros[0])


load = load_project


def config_root(path):
    """The nearest folder at or above path that holds a kicad-harness.toml, or None."""
    d = os.path.abspath(path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path)))
    while True:
        if config_file(d):
            return d
        if d == os.path.dirname(d):
            return None
        d = os.path.dirname(d)


# ------------------------------------------------------------------ init
# only what the KiCad files can't say
TEMPLATE = '''# See `kh schema project` for every field, including those of
# [project.fab], [project.bom], [project.tooling], [project.harness] and [project.repair].
[project]
name = {name}
schema_version = 1
kicad_dir = {kicad_dir}

# What the design requires and its KiCad files don't say.  Positions, stack-up, net classes
# and track widths stay in KiCad, where the checks measure them.
#
# [[intent.groups]]             # the parts that serve a part, close to its pins (L2)
# name = "controller supply"
# anchor = "U1"
# members = ["C1", "C2"]
#
# [intent.thermal]
# hot = ["Q1"]                  # parts that dissipate; [] when none does (L7)
#
# [intent.nets.VBUS]
# current_a = 2.0               # the most the net carries: widths, vias, drop (R0, R3)
# branch_a = 0.1                # when that runs in pours: the most a track of it carries
#
# [[intent.load_cases]]         # solved through the pours and vias (R3, kh pcb power)
# name = "full load"
# paths = [{{net = "VBUS", amps = 2.0, from = ["J1"], to = ["U1"]}}]
'''


def kicad_pro(name, root_uuid):
    """The .kicad_pro of a new project.  It names its top-level sheet with the UUID of the
    file: KiCad 11 would add the entry on opening it, with a UUID of zeros."""
    return {
        'board': {'design_settings': {'defaults': {}, 'rules': {}}},
        'meta': {'filename': f'{name}.kicad_pro', 'version': 3},
        'schematic': {'legacy_lib_dir': '', 'legacy_lib_list': [], 'top_level_sheets': [
            {'filename': f'{name}.kicad_sch', 'name': name, 'uuid': root_uuid}]},
        'sheets': [[root_uuid, 'Root']],
        'text_variables': {},
    }


def kicad_sch(name, root_uuid, title):
    return f'''(kicad_sch
\t(version {SCHEMATIC_FORMAT})
\t(generator "kicad-harness")
\t(generator_version "{KICAD}")
\t(uuid "{root_uuid}")
\t(paper "A4")
\t(title_block
\t\t(title "{title}")
\t\t(comment 1 "Edit in KiCad: this schematic is the source")
\t)
\t(lib_symbols)
\t(sheet_instances
\t\t(path "/"
\t\t\t(page "1")
\t\t)
\t)
)
'''


def lib_table(kind, name, uri, descr):
    return (f'({kind}_lib_table\n\t(version 7)\n\t(lib (name "{name}")(type "KiCad")'
            f'(uri "{uri}")(options "")(descr "{descr}"))\n)\n')


def existing(root, kicad_dir=None):
    """(name, kicad_dir relative to root) of the KiCad project already in root (in
    kicad_dir when given), or None.  ValueError when there is more than one."""
    root = os.path.abspath(root)
    if kicad_dir:
        d = os.path.join(root, kicad_dir)
        pros = sorted(glob.glob(os.path.join(glob.escape(d), '*.kicad_pro')))
        if len(pros) != 1:
            raise ValueError(f'{d}: {len(pros)} .kicad_pro files; --kicad-dir needs a folder '
                             'with exactly one')
    else:
        pros = find_kicad_pro(root) if os.path.isdir(root) else []
        if not pros:
            return None
        if len(pros) > 1:
            raise ValueError(f'{root} holds {len(pros)} KiCad projects ('
                             f'{", ".join(os.path.relpath(p, root) for p in pros)}): pick one '
                             'with --kicad-dir')
    return (os.path.splitext(os.path.basename(pros[0]))[0],
            os.path.relpath(os.path.dirname(pros[0]), root))


def settings_text(name, kicad_dir='.'):
    """The kicad-harness.toml of a project with nothing declared yet."""
    return TEMPLATE.format(
        name=json.dumps(name, ensure_ascii=False),
        kicad_dir=json.dumps(kicad_dir.replace(os.sep, '/'), ensure_ascii=False))


def adopt(root, name, kicad_dir='.', force=False):
    """Take on the KiCad project already in root (its folder kicad_dir, relative to root; see
    existing()): write kicad-harness.toml, and touch nothing else.  A settings file already
    there is kept unless force, and one of another schema is refused (refuse_unsupported()).
    Returns the files written."""
    refuse_unsupported(root)
    path = os.path.join(root, CONFIG)
    if os.path.exists(path) and not force:
        return []
    with open(path, 'w', encoding='utf-8') as f:
        f.write(settings_text(name, kicad_dir))
    return [path]


def init(root, name, title=None, force=False, kicad_dir=None):
    """Create a new, empty project: its KiCad files, a library of its own and
    kicad-harness.toml.  Never overwrites a file unless force.  With kicad_dir: adopt() the
    KiCad project already there.  Returns the files written."""
    root = os.path.abspath(root)
    if kicad_dir is not None:
        return adopt(root, name, kicad_dir, force)
    refuse_unsupported(root)
    lib = os.path.join(root, 'library')
    ru = uid('project', name, 'root')
    files = {
        os.path.join(root, CONFIG): settings_text(name),
        os.path.join(root, f'{name}.kicad_pro'): json.dumps(kicad_pro(name, ru), indent=2)
        + '\n',
        os.path.join(root, f'{name}.kicad_sch'): kicad_sch(name, ru, title or name),
        os.path.join(root, 'fp-lib-table'): lib_table(
            'fp', name, f'${{KIPRJMOD}}/library/{name}.pretty', f'Footprints of {name}'),
        os.path.join(root, 'sym-lib-table'): lib_table(
            'sym', name, f'${{KIPRJMOD}}/library/{name}.kicad_sym', f'Symbols of {name}'),
        os.path.join(lib, f'{name}.kicad_sym'):
            EMPTY_LIB,
    }
    os.makedirs(os.path.join(lib, f'{name}.pretty'), exist_ok=True)
    written = []
    for path, text in files.items():
        if os.path.exists(path) and not force:
            continue
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        written.append(path)
    return written
