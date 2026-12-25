"""Example: footprints drawn into the library of a project that exists (in a `kh build` program
use ctx.footprints(name) and the same calls without `out`, `generator` and `project_models`).

Two footprints: an HSOP-8 with a PowerPAD drawn from a datasheet's example board layout,
and a row of wire pads for soldered leads (plated holes, or surface pads with
surface=True for boards without plated holes).  Replace the numbers with the ones on your
datasheet page and cite it in the description.

usage, in the project folder: python3 /somewhere/else/footprints.py
The .kicad_mod files are the source afterwards: keep this program out of the project.
"""
import os

from kicad_harness.footprint import (
    Pad,
    connector,
    dual_pins,
    exposed_pad,
    footprint,
    line,
    wire_pad_size,
    wire_smd_pad_size,
)

NAME = 'my_board'
OUT = os.path.join('library', f'{NAME}.pretty')
KW = dict(out=OUT, generator=f'{NAME}_footprints',
          project_models=f'${{KIPRJMOD}}/library/{NAME}.3dshapes')


def hsop8():
    # Datasheet "Example board layout": 8x 1.55 x 0.6 pads, centres 5.4 apart, 1.27 pitch;
    # PowerPAD copper 2.95 x 4.9 with a 2.71 x 3.4 mask-defined opening; 2 x 4 vias.
    pads = dual_pins(4, 1.27, 5.4, 1.55, 0.6)
    vias = [(x, y) for x in (-0.65, 0.65) for y in (-1.5, -0.5, 0.5, 1.5)]
    # paste: bands between the via rows, short pieces between the via columns, all kept
    # 0.1 mm off the 0.3 mm holes
    paste = [(-1.25, -1.25, 1.25, -0.75), (-1.25, -0.25, 1.25, 0.25), (-1.25, 0.75, 1.25, 1.25),
             (-0.4, -1.65, 0.4, -1.25), (-0.4, -0.75, 0.4, -0.25), (-0.4, 0.25, 0.4, 0.75),
             (-0.4, 1.25, 0.4, 1.65)]
    pads += exposed_pad('9', 2.71, 3.4, vias, paste, mask=(2.71, 3.4), copper=(2.95, 4.9))
    return footprint('Vendor_HSOP-8-1EP_3.9x4.9mm_P1.27mm_EP2.95x4.9mm_ThermalVias',
                     'HSOP-8 PowerPAD, 1.27 mm pitch (DocID p.NN example board layout); '
                     'thermal vias 0.3/0.5 mm, paste kept off the vias', 'HSOP-8 PowerPAD',
                     3.9, 4.9, pads, model='Package_SO.3dshapes/HSOP-8-1EP_3.9x4.9mm_P1.27mm_'
                     'EP2.41x3.1mm.step', opening=(2.71, 3.4), **KW)


def wire_pads(n, pitch=2.0, awg=26, surface=False):
    if surface:                     # fab.wire_mount = "surface": the lead lies on the pad
        w, length = wire_smd_pad_size(awg)
        pitch = max(pitch, w + 0.5)
        pads = [Pad(str(i + 1), i * pitch, 0, w, length) for i in range(n)]
        hx, hy, size, kind = w / 2 + 0.25, length / 2 + 0.25, f'{w}x{length}mm', 'surface'
    else:
        drill, pad = wire_pad_size(awg)
        pads = [Pad(str(i + 1), i * pitch, 0, pad, pad, kind='tht', drill=drill,
                    radius=0.25 if i == 0 else None) for i in range(n)]
        hx = hy = pad / 2 + 0.25
        size, kind = f'Drill{drill}mm', 'plated'
    x1 = (n - 1) * pitch
    crt = [(-hx, -hy), (x1 + hx, -hy), (x1 + hx, hy), (-hx, hy)]
    items = [line((-hx + 0.1, -hy + 0.1), (x1 + hx - 0.1, -hy + 0.1), 'F.Fab', 0.1,
                  f'WirePads_1x{n:02d}', 'fab')]
    return connector(f'WirePads_1x{n:02d}_P{pitch:.2f}mm_{size}',
                     f'{n} {kind} wire pads for leads up to {awg} AWG, {pitch} mm pitch',
                     'wire pads solder', pads, items, crt, min_gap_mm=0.5, **KW)


if __name__ == '__main__':
    for info in (hsop8(), wire_pads(3)):
        print(info)
