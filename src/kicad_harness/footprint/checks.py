"""Geometry checks run before a footprint is written.  Each returns a list of problems
(empty when the footprint passes); writer.footprint() raises FootprintError on any."""
import math
import re

from .geometry import pad_gap

PASTE_TO_DRILL = 0.1             # paste window edge to via hole edge, minimum
BALL = re.compile(r'^[A-Z]{0,2}\d+$')
KLC_NAMES = ('SH', 'MP')
MIN_PAD_GAP = 0.15               # signal pad to signal pad copper, minimum


class FootprintError(ValueError):
    """The footprint breaks a geometry rule; the message lists every problem."""


def paste_coverage(pads, opening):
    """Paste window area over the EP opening (w, h)."""
    ow, oh = opening
    return sum(p.w * p.h for p in pads if p.layers == ('F.Paste',)) / (ow * oh)


def check_paste(name, pads, opening, paste_to_drill=PASTE_TO_DRILL):
    """Paste windows inside the EP mask opening (w, h), clear of every drill by
    paste_to_drill and not overlapping each other."""
    ow, oh = opening
    vias = [p for p in pads if p.kind == 'via']
    windows = [p for p in pads if p.layers == ('F.Paste',)]
    errs = []
    for w in windows:
        x0, y0, x1, y1 = w.box()
        if not (x0 >= -ow / 2 - 1e-6 and x1 <= ow / 2 + 1e-6 and y0 >= -oh / 2 - 1e-6
                and y1 <= oh / 2 + 1e-6):
            errs.append(f'{name}: paste window {w.box()} outside EP opening')
        for v in vias:
            dx = max(x0 - v.x, 0, v.x - x1)
            dy = max(y0 - v.y, 0, v.y - y1)
            d = math.hypot(dx, dy) - v.drill / 2
            if d < paste_to_drill - 1e-6:
                errs.append(f'{name}: paste window {w.box()} {d:.3f} mm from via at '
                            f'({v.x}, {v.y})')
    for i, a in enumerate(windows):
        for b in windows[i + 1:]:
            ax0, ay0, ax1, ay1 = a.box()
            bx0, by0, bx1, by1 = b.box()
            if not (ax1 <= bx0 + 1e-6 or bx1 <= ax0 + 1e-6 or ay1 <= by0 + 1e-6
                    or by1 <= ay0 + 1e-6):
                errs.append(f'{name}: paste windows overlap at {a.box()} / {b.box()}')
    return errs


def check_pads(name, pads, min_gap=MIN_PAD_GAP):
    """Signal smd pads don't touch each other or the EP: >= min_gap copper gap, measured
    as the copper is (two QFN corner pads are apart across their diagonal, chamfered
    pads by their cut corners)."""
    sig = [p for p in pads if p.num and p.kind == 'smd' and 'F.Cu' in p.layers]
    errs = []
    for i, a in enumerate(sig):
        for b in sig[i + 1:]:
            if a.num == b.num:
                continue
            gap = pad_gap(a, b)             # corner to corner across the diagonal
            if gap < min_gap - 1e-6:
                errs.append(f'{name}: pads {a.num}/{b.num} gap {gap:.3f}')
    return errs


def check_gaps(name, pads, min_gap):
    """Copper of different numbered pads >= min_gap apart (round pads as circles)."""
    cu = [p for p in pads if p.num]
    errs = []
    for i, a in enumerate(cu):
        for b in cu[i + 1:]:
            if a.num == b.num:          # one pad drawn in parts: both sides, its vias
                continue
            g = pad_gap(a, b)
            if g < min_gap - 1e-6:
                errs.append(f'{name}: pads {a.num}/{b.num} gap {g:.3f}')
    return errs


def check_holes(name, pads, min_gap):
    """Non-plated holes (kind 'npth') keep min_gap from every copper pad and from each
    other, edge to edge."""
    holes = [p for p in pads if p.kind == 'npth']
    cu = [p for p in pads if p.num]
    errs = []
    for i, h in enumerate(holes):
        for p in cu + holes[i + 1:]:
            g = pad_gap(h, p)
            if g < min_gap - 1e-6:
                what = f'pad {p.num}' if p.num else f'hole at ({p.x}, {p.y})'
                errs.append(f'{name}: hole at ({h.x}, {h.y}) {g:.3f} mm from {what}')
    return errs


def check_pin_map(name, sym, pads, placed=()):
    """Every pin of a library symbol, in all its units, has a pad of its number among `pads`
    (read.pad_numbers()).  Pads without a pin (MP, NC) are no fault.  placed: the symbol on
    the sheet, which can have a pin map too."""
    from ..symbol import is_mapped, pads_of_pin, pin_names
    if is_mapped(sym) or is_mapped(placed):
        return [f'{name}: symbol {sym[1]} has a pin map, which kicad-harness does not read: '
                'choose its footprint in KiCad']
    lost = {pad for n in pin_names(sym) for pad in pads_of_pin(n)} - set(pads)
    return [f'{name} has no pad {", ".join(sorted(lost, key=_by_number))} for the pins of '
            f'{sym[1]}'] if lost else []


def _by_number(n):
    head, number = re.fullmatch(r'(.*?)(\d*)', n).groups()
    return head, int(number or 0)


def min_gap(pads):
    cu = [p for p in pads if p.num]
    gaps = [pad_gap(a, b) for i, a in enumerate(cu) for b in cu[i + 1:] if a.num != b.num]
    return min(gaps) if gaps else None


def check_numbers(name, pads):
    """Pad numbers are numbers or BGA balls (A1, AA12); an EP takes the next number, never
    'EP'.  Paste-only windows have no number.  KiCad's own names for pads that are no pin
    pass: SH (a connector's shield) and MP (mounting pads), as its stock footprints have."""
    return [f'{name}: pad number {p.num!r} is not numeric' for p in pads
            if p.num and not BALL.match(p.num) and p.num not in KLC_NAMES]
