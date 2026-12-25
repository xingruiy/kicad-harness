"""Pictures of a board: 3D renders through `kicad-cli pcb render` (optionally with extra
model-only parts: standoffs, a mating board, an enclosure) and 2D layer plots."""
import os
import tempfile

from PIL import Image

from ..tools import kicad_cli, run

VIEWS = {   # name: kicad-cli pcb render options
    'top': ['--side', 'top'],
    'bottom': ['--side', 'bottom'],
    'iso': ['--side', 'top', '--rotate', '-62,0,25', '--zoom', '0.8'],
    'iso_right': ['--side', 'top', '--rotate', '-62,0,-40', '--zoom', '0.8'],
    'iso_bottom': ['--side', 'bottom', '--rotate', '-62,0,25', '--zoom', '0.8'],
    'front': ['--side', 'top', '--rotate', '-84,0,0', '--zoom', '0.75'],
}


def render(pcb, png, view='iso', width=2000, height=1400, quality='high', extra=()):
    """One 3D view to png; view is a VIEWS name, extra more kicad-cli options."""
    os.makedirs(os.path.dirname(os.path.abspath(png)), exist_ok=True)
    kicad_cli('pcb', 'render', '-w', width, '-h', height, '--quality', quality, '--perspective',
              '--background', 'opaque', '--light-side', '0.6', '--light-camera', '0.5',
              *VIEWS[view], *extra, '-o', png, pcb)
    return png


def svg_to_png(svg, png, width=2200):
    run('inkscape', svg, '--export-type=png', f'--export-width={width}',
        '--export-background=white', f'--export-filename={png}')
    return png


def plot(pcb, layers, png=None, mirror=False, width=2200):
    """The board as kicad-cli draws the given layers ('F.Cu,F.Courtyard,Edge.Cuts'), with no
    drawing sheet, as a PIL image (and saved to png if given)."""
    with tempfile.TemporaryDirectory() as d:
        svg, tmp_png = os.path.join(d, 'b.svg'), os.path.join(d, 'b.png')
        opts = ['--mode-single', '--fit-page-to-board', '--exclude-drawing-sheet']
        if mirror:
            opts.insert(0, '--mirror')
        kicad_cli('pcb', 'export', 'svg', *opts, '-l', layers, '-o', svg, pcb)
        svg_to_png(svg, tmp_png, width)
        im = Image.open(tmp_png).convert('RGB')
    if png:
        os.makedirs(os.path.dirname(os.path.abspath(png)), exist_ok=True)
        im.save(png)
    return im


def assembly(pcb, out, models, origin=(100.0, 50.0)):
    """A render-only copy of the board at `out` with project 3D model paths resolved and
    model-only footprints added.  models: [(ref, u, v, path, z)] in board mm."""
    from .backend import current
    return current().assembly(pcb, out, models, origin)
