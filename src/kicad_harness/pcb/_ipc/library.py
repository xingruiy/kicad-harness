"""Load library footprints through the server's board reader.

0.9.3 has no library load command. Prepare an isolated board with unplaced
footprints and let KiCad parse their graphics, pad stacks and models.
"""

from ...sexpr import S, Sym, atom, find, find_all
from ..parts import module, replace


def encode(x):
    if isinstance(x, list):
        return "(" + " ".join(map(encode, x)) + ")"
    return str(x) if isinstance(x, float) else atom(x)


# What KiCad gives a new board besides copper.  A layer missing from the table is not on
# the board: KiCad drops what is drawn there and leaves it out of the Gerbers.
OTHER_LAYERS = (
    (9, "F.Adhes", "F.Adhesive"), (11, "B.Adhes", "B.Adhesive"),
    (13, "F.Paste"), (15, "B.Paste"),
    (5, "F.SilkS", "F.Silkscreen"), (7, "B.SilkS", "B.Silkscreen"),
    (1, "F.Mask"), (3, "B.Mask"),
    (17, "Dwgs.User", "User.Drawings"), (19, "Cmts.User", "User.Comments"),
    (21, "Eco1.User", "User.Eco1"), (23, "Eco2.User", "User.Eco2"),
    (25, "Edge.Cuts"), (27, "Margin"),
    (31, "F.CrtYd", "F.Courtyard"), (29, "B.CrtYd", "B.Courtyard"),
    (35, "F.Fab"), (33, "B.Fab"),
    (39, "User.1"), (41, "User.2"), (43, "User.3"), (45, "User.4"),
)


def board_text(items, layers=2, paper="A4"):
    copper = [S(0, "F.Cu", Sym("signal"))]
    copper.extend(S(2 * i + 2, f"In{i}.Cu", Sym("signal")) for i in range(1, layers - 1))
    copper.append(S(2, "B.Cu", Sym("signal")))
    return encode(
        S(
            "kicad_pcb",
            S("version", 20260206),
            S("generator", "kicad-harness"),
            S("paper", paper),
            S("layers", *copper, *(S(n, name, Sym("user"), *alias)
                                   for n, name, *alias in OTHER_LAYERS)),
            *items,
        )
    )


def seed(paths):
    return board_text([module(p) for p in paths])


def link(fp, ref, c, pins):
    """Seed the schematic link and pad nets before opening the board. Returns the names of the
    fields this changed."""
    from .._shared.parts import SKIP_FIELDS

    fields = {f[1]: f for f in find_all(fp, "property")}
    want = {"Reference": ref, "Value": c["value"]}
    want.update(
        {k: c[k.lower()] for k in ("Datasheet", "Description") if c[k.lower()] not in ("", "~")}
    )
    want.update(
        {k: v for k, v in c["props"].items() if k not in SKIP_FIELDS and not k.startswith("ki_")}
    )
    changed = [k for k, value in want.items() if k not in fields or fields[k][2] != value]
    for key, value in want.items():
        if key in fields:
            fields[key][2] = value
        else:
            fp.append(
                S(
                    "property",
                    key,
                    value,
                    S("at", 0, 0, 0),
                    S("layer", "F.Fab"),
                    S("hide", Sym("yes")),
                    S("effects", S("font", S("size", 1, 1))),
                )
            )
    replace(fp, "path", c["path"])
    # KiCad's Update PCB writes the sheet's whole path here, not the sheet's own name
    replace(fp, "sheetname", c.get("sheet") or c["props"].get("Sheetname", ""))
    replace(fp, "sheetfile", c["props"].get("Sheetfile", ""))
    attr = find(fp, "attr")
    if attr is None:
        attr = S("attr")
        fp.append(attr)
    for flag in ["dnp", "exclude_from_bom"]:
        if flag in attr:
            attr.remove(flag)
        if flag in c["props"]:
            attr.append(Sym(flag))
    for p in find_all(fp, "pad"):
        key = ref, str(p[1])
        if key in pins:
            replace(p, "net", pins[key])
        for field, value in zip(("pinfunction", "pintype"), pins.pins.get(key, ("", ""))):
            if value:
                replace(p, field, value)
    return changed
