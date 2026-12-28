"""Prepare a temporary board, plan in local coordinates, commit poses over IPC."""

import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from kipy.board_types import BoardLayer as L, Group, Zone
from kipy.geometry import Angle, Vector2
from kipy.kicad import KiCad
from shapely.affinity import rotate, scale, translate
from shapely.geometry import box

from ...schematic import natural
from ...sexpr import S, Sym, find, find_all, parse
from .._shared import build as common
from .._shared.copper import write_stamp
from .._shared.hooks import hook_context
from .._shared.parts import Libraries, Part as BasePart, far_side_pads
from ..build import PlacementError, Result, board_polygon, load_hook, onto_outline
from ..draw import circle_pts, corners
from ..netlist import netlist
from ..parts import (
    file_pad_signature,
    module,
    node_pad_signature,
    owners,
    reference,
    replace,
    uid,
    ungroup,
)
from ..placer import other
from ..routes import Copper
from . import save
from .drawing import Drawer
from .geometry import bounds, courtyard, xy
from .library import board_text, encode, link
from .views import Footprint


class Reference:
    def __init__(self, fp):
        self.fp = fp
        self.field = fp.raw.reference_field

    def IsVisible(self):
        return self.field.visible

    def GetLayer(self):
        return self.field.layer

    def SetPosition(self, p):
        self.field.text.position = p

    def SetTextAngle(self, angle):
        self.field.text.attributes.angle = angle

    def GetBoundingBox(self):
        t = self.field.text
        text = t.as_text()
        text.value = self.fp.GetReference()
        b = KiCad.from_client(self.fp.board.api.client).get_text_extents(text)
        x, y = xy(t.position)
        w, h = xy(b.size)
        return bounds(box(x - w / 2, y - h / 2, x + w / 2, y + h / 2))


class Placed(Footprint):
    def Reference(self):
        return Reference(self)

    def SetLocked(self, lock):
        self.raw.locked = lock


class Part(BasePart):
    def __init__(self, fp, origin):
        super().__init__(fp.GetReference(), fp, origin)
        self.start = common.where_it_stands(self)
        self.mounting = fp.raw.definition.id.name.startswith("MountingHole")
        lid = L.BL_B_CrtYd if fp.IsFlipped() else L.BL_F_CrtYd
        # IPC reports the outline's centerline. KiCad's own courtyard includes
        # half the outline stroke and 0.02 mm polygon tolerance.
        width = max(
            (s.attributes.stroke.width for s in fp.raw.definition.shapes if s.layer == lid),
            default=0,
        )
        self.crt = courtyard(fp.raw, lid).buffer(width / 2 + 20000, join_style=2)
        if self.crt.is_empty:
            bb = fp.GetBoundingBox()
            self.crt = box(bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())
        self.far = [
            p.GetEffectivePolygon(L.BL_F_Cu if fp.IsFlipped() else L.BL_B_Cu).geometry
            for p in far_side_pads(fp)
        ]

    def local(self, shape, side, rot):
        x, y = xy(self.fp.raw.position)
        g = translate(shape, -x, -y)
        g = rotate(g, self.fp.GetOrientationDegrees(), origin=(0, 0))
        if (side == "bot") != self.fp.IsFlipped():
            g = scale(g, 1, -1, origin=(0, 0))
        return rotate(g, -rot, origin=(0, 0))

    def geom(self, side, rot):
        from shapely.geometry import Point

        key = side, rot
        if key not in self.cache:

            def offsets(g):
                return tuple(round(v / 1e6, 6) for v in self.local(g, side, rot).bounds)

            pads = []
            for p in self.fp.pads:
                q = self.local(Point(xy(p.GetPosition())), side, rot)
                if p.GetNumber():
                    pads.append((p.GetNumber(), q.x / 1e6, q.y / 1e6))
            self.cache[key] = (offsets(self.crt), pads)
            self.thru_cache[key] = [offsets(g) for g in self.far]
        return self.cache[key]

    def stay(self):
        self.pos = self.start

    def place(self, u, v, rot, side):
        self.pos = u, v, rot, side

    def through_keepouts(self, grow=0.25):
        return self.through(grow=grow)

    def copper_rule_areas(self):
        """[(side, box)] of the footprint's own rule areas, for each side of the board whose
        copper they are on with the part in its place: a flip swaps F.Cu and B.Cu."""
        u, v, rot, side = self.pos
        near, far = (L.BL_B_Cu, L.BL_F_Cu) if self.fp.IsFlipped() else (L.BL_F_Cu, L.BL_B_Cu)
        return [
            (s, (x / 1e6 + u, y / 1e6 + v, a / 1e6 + u, b / 1e6 + v))
            for z in self.fp.Zones()
            if z.GetIsRuleArea()
            for x, y, a, b in [self.local(z.Outline().geometry, side, rot).bounds]
            for s, lid in ((side, near), (other(side), far))
            if z.IsOnLayer(lid)
        ]


def regroup(tree, groups):
    """Free the parts of the spec's groups from the KiCad groups of an existing board, and
    return the spec groups still to be made.

    A KiCad group that holds a spec group's parts and no other part is that group already: it
    keeps its name, lock and other items. Taking a part out of a locked group is refused, as
    moving a locked part is. The thermal areas of an earlier run go: place() draws them again.
    """
    areas = [
        z
        for z in find_all(tree, "zone")
        if find(z, "keepout")
        and str((find(z, "name") or [None, ""])[1]).endswith(common.THERMAL_AREA)
    ]
    for z in areas:
        tree.remove(z)
    ungroup(tree, {uid(z) for z in areas})
    fps = {uid(fp): fp for fp in find_all(tree, "footprint") if uid(fp)}
    owner = owners(tree)
    held = {}  # KiCad group id -> its parts
    for i in fps.keys() & owner.keys():
        held.setdefault(uid(owner[i]), set()).add(reference(fps[i]))
    todo = [g for g in groups if g.members and {m.ref for m in g.members} not in held.values()]
    moving = {m.ref for g in todo for m in g.members}
    gone = {i for i, fp in fps.items() if reference(fp) in moving}
    stuck = set()
    for i in gone:
        g = owner.get(i)
        while g:  # a group in a locked group is locked too
            if (find(g, "locked") or [None, "no"])[1:] != ["no"]:
                stuck.add(reference(fps[i]))
            g = owner.get(uid(g))
    if stuck:
        raise PlacementError(
            f"{', '.join(sorted(stuck, key=natural))}: in a group locked in KiCad that differs "
            "from the spec's. Unlock the group in KiCad, or make the spec's `groups` match it"
        )
    ungroup(tree, gone)
    return todo


def join(path, members):
    """Put items in groups of a saved board, {item id: group id}. In the file, so that the
    group's name, lock and other members stay as KiCad wrote them."""
    if not members:
        return
    text = path.read_text(encoding="utf-8")
    for item, group in members.items():
        text, n = re.subn(
            rf'(\(uuid "{re.escape(group)}"\)(?:\s*\((?!members)[^()]*\))*\s*\(members)',
            rf'\1 "{item}"',
            text,
        )
        if n != 1:
            raise RuntimeError(f"KiCad group {group} is missing on the saved board")
    path.write_text(text, encoding="utf-8")


def seed(spec, base, comps, pins, log):
    """The board for KiCad to open: a new one or the `onto` board, with the schematic's
    footprints, fields and nets.

    Returns its text; the references added; {FIDn: fiducial}; the references whose footprint
    was replaced; the KiCad groups to make; and renamed()'s nets.
    """
    libs = Libraries(spec.project_dir, {k: spec.path(v) for k, v in spec.libraries.items()})

    def source(fpid):
        lib, _, name = fpid.partition(":")
        return Path(libs.path(lib)) / (name + ".kicad_mod")

    def load(fpid):
        fp = module(source(fpid))
        fp[1] = fpid
        return fp

    library = {}  # footprint id -> the copper pads in its library, None without a file

    def differs(fp):
        fpid = fp[1]
        if fpid not in library:
            file = source(fpid)
            library[fpid] = file_pad_signature(file) if file.is_file() else None
        return library[fpid] not in (None, node_pad_signature(fp))

    tree = parse(Path(base).read_text()) if base else []
    renames = renamed(tree, pins) if base else {}
    existing = {reference(fp): fp for fp in find_all(tree, "footprint")}
    added = set()
    swapped = []
    stale = {}
    for ref, c in comps.items():
        if not c["footprint"]:
            continue
        fp = existing.get(ref)
        if fp is None:
            fp = load(c["footprint"])
            tree.append(fp)
            added.add(ref)
        else:
            if fp[1] != c["footprint"]:
                log.append(f"{ref}: footprint {fp[1]} replaced by {c['footprint']}")
                swapped.append(ref)
            elif ref in spec.refresh and not source(fp[1]).is_file():
                raise PlacementError(f"{ref}: to refresh, but {source(fp[1])} doesn't exist")
            elif differs(fp):
                if ref in spec.refresh:
                    log.append(
                        f"{ref}: footprint {fp[1]} updated from the library (its pads changed "
                        "there)"
                    )
                    swapped.append(ref)
                else:
                    stale.setdefault(fp[1], []).append(ref)
            if ref in swapped:
                # Under the old id: a KiCad group lists its members by id.
                fp[:] = load(c["footprint"]) + find_all(fp, "uuid")
        fields = link(fp, ref, c, pins)
        if base and ref in added:
            log.append(f"{ref}: added from the schematic")
        elif base and fields and ref not in swapped:
            log.append(f"{ref}: {', '.join(fields)} from the schematic")
    for fpid, refs in stale.items():
        log.append(
            f"WARNING: {', '.join(sorted(refs, key=natural))}: the pads of {fpid} differ between "
            "the board and the library, and the board's stay. Name a part under `refresh` in "
            "the spec to take the library's, which loses what was edited in it on the board"
        )
    groups = regroup(tree, spec.groups) if base else spec.groups
    fids = {}
    for i, fid in enumerate(spec.fiducials, 1):
        ref = f"FID{i}"
        fids[ref] = fid
        if ref in existing:
            continue
        fp = load(spec.fiducial_footprint)
        for prop in find_all(fp, "property"):
            if prop[1] == "Reference":
                prop[2] = ref
                replace(prop, "hide", Sym("yes"))
        attr = find(fp, "attr")
        if attr is None:
            fp.append(S("attr", Sym("board_only")))
        elif "board_only" not in attr:
            attr.append(Sym("board_only"))
        tree.append(fp)
    return (
        (encode(tree) if base else board_text(tree, spec.layers, spec.paper or "A4")),
        added,
        fids,
        swapped,
        groups,
        renames,
    )


def vectors(message):
    """Yield every Vector2 message inside a graphic shape message."""
    if hasattr(message, "x_nm"):
        yield message
        return
    for field, value in message.ListFields():
        if field.message_type:
            for child in [value] if hasattr(value, "ListFields") else value:
                yield from vectors(child)


def orient(fp, rot):
    """Set a footprint's orientation, keeping quarter-turned graphics and pads exact and its models.

    kipy 0.9.3 truncates its floating-point rotation, which can shift a point of a graphic or a
    pad by 1 nm and trip KiCad's lib_footprint_mismatch check.
    """
    models = list(fp.definition.models)
    quarters, rest = divmod(rot - fp.orientation.degrees, 90)
    cx, cy = xy(fp.position)
    exact = []
    points = []
    if not rest:
        points = [p for shape in fp.definition.shapes for p in vectors(shape.proto.shape)]
        points += [pad.proto.position for pad in fp.definition.pads]
    for p in points:
        x, y = p.x_nm - cx, p.y_nm - cy
        for _ in range(int(quarters) % 4):
            x, y = y, -x
        exact.append((p, cx + x, cy + y))
    fp.orientation = Angle.from_degrees(rot)
    # The setter rotates these same messages in place; overwrite its rounding.
    for p, x, y in exact:
        p.x_nm, p.y_nm = x, y
    # The 0.9.3 setter omits the models.
    if not fp.definition.models:
        for model in models:
            fp.definition.add_item(model)


def stand(fp, rot, position):
    """Move and turn a footprint, its own zones left alone: KiCad 11 has them in the footprint's
    frame, and the setters of kipy 0.9.3 take them along as if they were on the page.

    It moves first. Off the quarter turns kipy makes a polygon of a rectangle, and a move after
    that would leave the polygon behind."""
    zones = [(z, type(z.proto)()) for z in fp.definition.items if isinstance(z, Zone)]
    for z, was in zones:
        was.CopyFrom(z.proto)
    fp.position = position
    orient(fp, rot)
    kept = {was.id.value: was for _, was in zones}
    for z in fp.definition.items:
        if isinstance(z, Zone):
            z.proto.CopyFrom(kept[z.id.value])


def inherit(board, old, refs, origin):
    """Stand each swapped footprint exactly where the old board's stood, locked if it was.

    Returns {ref: (u, v, rot, side)}, the old poses.
    """
    was = {r: old.FindFootprintByReference(r) for r in refs}
    new = {r: board.FindFootprintByReference(r).raw for r in refs}
    board.api.flip_items([f for r, f in new.items() if f.layer != was[r].raw.layer])
    # As in commit(): take the flipped children from KiCad, not from flip_items.
    fresh = {f.id.value: f for f in board.api.get_footprints()}
    edits = []
    for r, f in new.items():
        f = fresh[f.id.value]
        stand(f, was[r].GetOrientationDegrees(), was[r].GetPosition())
        f.locked = was[r].IsLocked()
        edits.append(f)
    board.api.update_items(edits)
    board.fps = [Footprint(board, f) for f in board.api.get_footprints()]
    return {r: common.where_it_stands(SimpleNamespace(fp=f, origin=origin)) for r, f in was.items()}


def track_nets(tree):
    """{id: (net name, what and where it is)} of a board file's tracks, arcs and vias."""
    copper = Copper(tree)
    out = {}
    for x in tree[1:]:
        if isinstance(x, list) and x[0] in ("segment", "arc", "via") and find(x, "uuid"):
            at = find(x, "at") or find(x, "start")
            kind = "track" if x[0] == "segment" else x[0]
            out[find(x, "uuid")[1]] = copper.net_of(x), f"{kind} at ({at[1]:g}, {at[2]:g})"
    return out


def renamed(tree, pins):
    """{old: new} of the nets renamed in the schematic: it no longer has the old name, and every
    pad that had it on the board now has the same new one. Copper that follows is no short."""
    now = {}
    for p in Copper(tree).pads:
        if p.net:
            now.setdefault(p.net, set()).add(pins.get((p.ref, p.num), p.net))
    names = set(pins.values())
    return {
        old: new
        for old, (new, *others) in now.items()
        if new != old and not others and old not in names
    }


# KiCad writes these characters of a net name as {slash} and so on in its files
ESCAPED = dict(
    slash="/", backslash="\\", lt="<", gt=">", colon=":", dblquote='"', quote="'", bar="|",
    comma=",", space=" ", dollar="$", tab="\t", brace="{",
)  # fmt: skip


def plain(net):
    return re.sub(r"\{(\w+)\}", lambda m: ESCAPED.get(m[1], m[0]), net)


def changed(nets, now, renames, name=str):
    """The ids of `nets`, a track_nets(), without their net in `now`, {id: net name}. `name`
    brings both to one spelling."""
    return {
        i
        for i, (net, _) in nets.items()
        if i not in now or name(now[i]) not in (name(net), name(renames.get(net, net)))
    }


def opened_nets(board):
    """{id: net name} of the tracks and vias as KiCad has them with the board open."""
    return {t.m_Uuid.AsString(): t.GetNetname() for t in board.tracks}


def some(items, sep):
    more = [f"and {len(items) - 10} more"] if len(items) > 10 else []
    return sep.join([*items[:10], *more])


def check_nets(session, path, nets, done, renames, already=()):
    """Refuse a staged board on which original copper changed net or went missing.

    `nets` is track_nets() of the original, without what a hook took off. KiCad gives copper
    that touches a pad that pad's net, which hides the short from DRC. It does so on opening a
    board too, whatever net the file has, so the board is compared both as saved and as
    reopened. `done` says what the run did to the parts; `already` has the ids whose net KiCad
    changed before any of it.
    """
    board = session.LoadBoard(path)
    saved = {i: net for i, (net, _) in track_nets(board.tree).items()}
    opened = opened_nets(board)
    in_file, on_opening = changed(nets, saved, renames), changed(nets, opened, renames, plain)
    bad = []
    for i, (net, item) in nets.items():
        if i in in_file | on_opening:
            now = saved if i in in_file else opened
            turned = f"became {now[i] or 'no net'}" if i in now else "is gone"
            before = " (before this run's moves too)" if i in already else ""
            bad.append(f"{item}: {net or 'no net'} {turned}{before}")
    if bad:
        raise PlacementError(
            f"board not saved: with {done}, {len(bad)} original tracks / vias changed net or "
            f"are gone: {some(bad, '; ')}. A changed net means the copper touches a pad of "
            "another net, a short KiCad would hide. Give the part another place in the spec, "
            "reroute that copper on the original board, or take it off in a post_build hook "
            "(ctx.board.remove_tracks), then place again"
        )


def summary(parts, swapped):
    """What a run did to the parts, for check_nets()."""
    moved = [r for r, p in parts.items() if p.pos != p.start and r not in swapped]
    done = [
        text.format(some(sorted(refs, key=natural), ", "))
        for text, refs in (("new footprints for {}", swapped), ("{} moved or added", moved))
        if refs
    ]
    return " and ".join(done) or "no part moved"


def commit(board, parts, refs):
    flip = [p.fp.raw for p in parts.values() if (p.pos[3] == "bot") != p.fp.IsFlipped()]
    if flip:
        board.api.flip_items(flip)
        # 0.9.3 can leave stale child coordinates on the object passed to flip_items.
        fresh = {f.id.value: f for f in board.api.get_footprints()}
        for part in parts.values():
            if part.fp.raw in flip:
                locked = part.fp.raw.locked
                part.fp.raw = fresh[part.fp.raw.id.value]
                part.fp.raw.locked = locked
    edits = []
    for ref, p in parts.items():
        u, v, rot, side = p.pos
        f = p.fp.raw
        if (f.layer == L.BL_B_Cu) != (side == "bot"):
            raise PlacementError(f"{ref}: flip failed")
        if ref not in refs:
            continue
        if p.pos != p.start:  # else it stays to the nanometre: from_xy_mm truncates
            stand(f, rot, Vector2.from_xy_mm(u + p.origin[0], v + p.origin[1]))
        edits.append(f)
    if edits:
        board.api.update_items(edits)
    board.fps = [Placed(board, f) for f in board.api.get_footprints()]
    for fp in board.fps:
        ref = fp.GetReference()
        part = parts[ref]
        part.fp = fp
        actual = common.where_it_stands(part)
        if actual[3] != part.pos[3] or any(
            abs(a - b) > 1e-5
            for a, b in zip(actual[:3], [part.pos[0], part.pos[1], part.pos[2] % 360])
        ):
            raise PlacementError(f"{ref}: KiCad returned {actual}, expected {part.pos}")


def place(session, spec, out, write, hook=None):
    base = spec.path(spec.onto) if spec.onto else None
    out = out or spec.path(spec.output) or base
    if write and not out:
        raise PlacementError("no output board specified")
    comps, pins = netlist(spec.schematic)
    log = []
    text, added, fids, swapped, groups, renames = seed(spec, base, comps, pins, log)
    if base:
        poly, spec.origin = onto_outline(base)
    else:
        poly = board_polygon(spec)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "seed.kicad_pcb"
        path.write_text(text)
        from shutil import copyfile

        project = (
            Path(base) if base else Path(spec.project_dir) / (spec.project_name + ".kicad_pro")
        )
        for ext in (".kicad_pro", ".kicad_dru"):
            sidecar = project.with_suffix(ext)
            if sidecar.exists():
                copyfile(sidecar, path.with_suffix(ext))
        board = session.LoadBoard(path)
    nets = track_nets(board.tree) if base else {}  # the file's, not yet KiCad's
    already = changed(nets, opened_nets(board), renames, plain)
    owner = owners(board.tree)
    stood = inherit(board, session.LoadBoard(base), swapped, spec.origin) if swapped else {}
    draw = Drawer(board, spec.origin)
    holes = spec.outline.holes if spec.outline else []
    if not base:
        o = spec.outline
        if o.dxf:
            draw.dxf_outline(spec.path(o.dxf), width=o.width)
        else:
            draw.rounded_outline(0, 0, *o.size, o.corner, "Edge.Cuts", o.width)
        for h in holes:
            draw.circle(*h.at, h.d, "Edge.Cuts", o.width)
        for d in spec.drawings:
            common.drawing(draw, d)
    board.fps = [Placed(board, f.raw) for f in board.fps]
    parts = {f.GetReference(): Part(f, spec.origin) for f in board.fps}
    if len(parts) != len(board.fps):
        raise PlacementError("duplicate footprint references")
    for r, pos in stood.items():  # commit() checks that KiCad has it there
        parts[r].start = pos
    others = {r: parts.pop(r) for r in list(parts) if r not in comps}
    locked = {r for r, p in parts.items() if p.fp.IsLocked()}
    added |= set(swapped) - locked  # named in the spec: a new package may not fit there
    locked, _, kept = common.validate_parts(spec, parts, locked, base, added, log)
    for p in others.values():
        p.stay()
    for r, f in fids.items():
        p = others.pop(r)
        if not p.fp.IsLocked():
            p.place(*f.at, 0, f.side)
        parts[r] = p
    if fids:
        spots = (f"{r} ({f.at[0]:g}, {f.at[1]:g}) {f.side}" for r, f in fids.items())
        log.append(f"{len(fids)} fiducials: {', '.join(spots)}")
    parts.update(others)
    placer = common.arrange(spec, parts, pins, poly, holes, others, locked, kept)
    refs = set(parts) - set(kept) - set(others) - set(locked)
    commit(board, parts, refs)
    refs -= set(fids)
    stuck = common.place_references(parts, refs, poly, spec.edge, holes)
    if stuck:
        log.append("no free reference position for " + ", ".join(stuck))
    if refs:
        board.api.update_items([parts[r].fp.raw for r in refs])
    common.draw_reservations(spec, draw, base)
    areas = {}
    for ref in spec.via_ics:
        layer = "B.Cu" if parts[ref].pos[3] == "top" else "F.Cu"
        name = f"{ref} {common.THERMAL_AREA}"
        areas[ref] = draw.rule_area(corners(parts[ref].box()), name, layer)
    for g in groups:
        members = [m.ref for m in g.members]
        items = [parts[r].fp for r in members] + [areas.pop(r) for r in members if r in areas]
        group = Group()
        group.items = [item.raw for item in items]
        board.create(group)
    joins = {}  # the areas left, of ICs whose KiCad group stays: into it on saving
    for ref, area in areas.items():
        home = owner.get(parts[ref].fp.raw.id.value)
        if home:
            joins[area.raw.id.value] = uid(home)
    for h in holes:
        if h.rule_area:
            for side in h.rule_area_sides:
                draw.rule_area(
                    circle_pts(*h.at, h.kept().get(side, h.d / 2)),
                    h.rule_area,
                    "F.Cu" if side == "top" else "B.Cu",
                )
    if hook or spec.post_build:
        # The router reads the outline and project rules from disk. The seed
        # predates the outline, reservations and final component positions.
        with TemporaryDirectory() as tmp:
            board.path = Path(tmp) / "placed.kicad_pcb"
            board.api.save_as(str(board.path), include_project=False)
            board.tree = parse(board.path.read_text())
            for ext in (".kicad_pro", ".kicad_dru"):
                sidecar = project.with_suffix(ext)
                if sidecar.exists():
                    copyfile(sidecar, board.path.with_suffix(ext))
            hook = hook or load_hook(spec)
            hook(hook_context(spec, draw, log, parts, comps, pins, placer))
    if any(z.IsFilled() for z in board.zones):
        count = draw.fill()
        if base:
            log.append(f"{count} copper zones refilled for the new positions")

    def finish(stage):
        """save() runs this on the staged board, before it replaces any file of the project."""
        if not base:  # KiCad gives a new board the stamp its project has of an earlier one
            write_stamp(stage, None)
        join(stage, joins)
        # What a hook took off is gone on purpose.
        left = {i: item for i, item in nets.items() if i not in board.deleted}
        if left:
            check_nets(session, stage, left, summary(parts, swapped), renames, already)

    if write:
        save(board.api, out, finish, spec=spec, log=log)
    return Result(out if write else None, {r: p.pos for r, p in parts.items()}, log)
