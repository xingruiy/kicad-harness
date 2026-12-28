import math

import pytest

from kicad_harness.pcb import gerber

HEAD = '%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\nG01*\n'
ROUNDRECT = '''%AMRoundRect*
0 Rectangle with rounded corners*
4,1,4,$2,$3,$4,$5,$6,$7,$8,$9,$2,$3,0*
1,1,$1+$1,$2,$3*
1,1,$1+$1,$4,$5*
1,1,$1+$1,$6,$7*
1,1,$1+$1,$8,$9*
20,1,$1+$1,$2,$3,$4,$5,0*
20,1,$1+$1,$4,$5,$6,$7,0*
20,1,$1+$1,$6,$7,$8,$9,0*
20,1,$1+$1,$8,$9,$2,$3,0*%
'''


def xy(x, y):
    return f'X{round(x * 1e6)}Y{round(y * 1e6)}'


def test_apertures_regions_and_polarity():
    text = (HEAD + ROUNDRECT +
            '%ADD10R,2.000000X1.000000*%\n%ADD11C,1.000000*%\n'
            '%ADD12RoundRect,0.250000X-0.750000X-0.250000X0.750000X-0.250000X0.750000X'
            '0.250000X-0.750000X0.250000X0*%\n%ADD13C,2.000000*%\n'
            f'D10*\n{xy(0, 0)}D03*\nD11*\n{xy(10, 0)}D03*\nD12*\n{xy(20, 0)}D03*\n'
            f'G36*\n{xy(30, 0)}D02*\n{xy(34, 0)}D01*\n{xy(34, 4)}D01*\n{xy(30, 4)}D01*\n'
            f'{xy(30, 0)}D01*\nG37*\n%LPC*%\nD13*\n{xy(32, 2)}D03*\n%LPD*%\nM02*\n')
    g = gerber.read_gerber(text).geom
    rect, circle = 2.0, math.pi / 4
    roundrect = 2 - (4 - math.pi) * 0.25 ** 2
    region = 16 - math.pi
    assert g.area == pytest.approx(rect + circle + roundrect + region, rel=2e-3)
    assert not g.contains(gerber.Point(32, 2))          # cleared by the dark-off flash


def test_strokes_arcs_and_outline():
    text = (HEAD + '%ADD10C,0.100000*%\nD10*\nG75*\n'
            f'{xy(5, 0)}D02*\nG03*\n{xy(5, 0)}I-5000000J0D01*\n'          # full circle
            f'G01*\n{xy(-10, -10)}D02*\n{xy(10, -10)}D01*\n{xy(10, 10)}D01*\n'
            f'{xy(-10, 10)}D01*\n{xy(-10, -10)}D01*\nM02*\n')
    layer = gerber.read_gerber(text, 'Edge.Cuts')
    board = gerber.outline(layer)
    assert board.area == pytest.approx(400 - math.pi * 25, rel=2e-3)    # circle is a cut-out
    assert not board.contains(gerber.Point(0, 0)) and board.contains(gerber.Point(8, 8))
    open_path = gerber.read_gerber(HEAD + f'%ADD10C,0.1*%\nD10*\n{xy(0, 0)}D02*\n'
                                   f'{xy(5, 0)}D01*\nM02*\n')
    assert gerber.outline(open_path) is None


def strokes(*lines):
    """An outline layer with a stroke for each (from, to)."""
    return gerber.read_gerber(HEAD + '%ADD10C,0.05*%\nD10*\n' + ''.join(
        f'{xy(*a)}D02*\n{xy(*b)}D01*\n' for a, b in lines) + 'M02*\n', 'Edge.Cuts')


@pytest.mark.parametrize('gap, closed', [
    (1e-6, True), (-1e-6, True), (0.0099, True), (0.0101, False)])
def test_an_outline_may_have_the_gaps_that_kicad_allows(gap, closed):
    """Between the ends of two strokes, or as far past each other; KiCad's DRC reports
    invalid_outline from 0.01 mm."""
    square = [((0, 0), (10 - gap, 0)), ((10, 0), (10, 10)), ((10, 10), (0, 10)), ((0, 10), (0, 0))]
    board = gerber.outline(strokes(*square))
    assert (board is not None) == closed
    assert not closed or board.area == pytest.approx(100, abs=0.1)


def test_inch_and_trailing_zeros():
    text = ('%FSTAX24Y24*%\n%MOIN*%\n%ADD10R,0.1X0.1*%\nD10*\nX01Y0D03*\nM02*\n')
    g = gerber.read_gerber(text).geom
    assert g.area == pytest.approx(2.54 ** 2)
    assert g.centroid.x == pytest.approx(25.4)


def test_excellon():
    text = '''M48
METRIC
T1C1.000
T2C0.500
%
G90
G05
T1
X1.0Y2.0
X3.0Y2.0
T2
X0.0Y0.0G85X2.0Y0.0
G00X5.0Y5.0
M15
G01X5.0Y7.0
M16
G05
M30
'''
    layer = gerber.read_drill(text)
    assert [(x, y, d) for x, y, d in layer.hits[:2]] == [(1.0, 2.0, 1.0), (3.0, 2.0, 1.0)]
    assert len(layer.hits) == 4
    slot = 2 * 0.5 + math.pi * 0.25 ** 2
    assert layer.geom.area == pytest.approx(2 * math.pi * 0.25 + 2 * slot, rel=2e-3)


def test_layer_names():
    assert gerber.layer_name('x.gbr', 'Copper,L1,Top') == 'F.Cu'
    assert gerber.layer_name('x.gbr', 'Copper,L3,Inr') == 'In2.Cu'
    assert gerber.layer_name('x.gbr', 'Copper,L4,Bot') == 'B.Cu'
    assert gerber.layer_name('x.gbr', 'Legend,Bot') == 'B.Silkscreen'
    assert gerber.layer_name('x.gbr', 'Profile,NP') == 'Edge.Cuts'
    assert gerber.layer_name('x.drl', 'NonPlated,1,2,NPTH') == 'Drill.NPTH'
    assert gerber.layer_name('x.gbr', 'AssemblyDrawing,Top') is None
    assert gerber.layer_name('b-In1_Cu.g1', '') == 'In1.Cu'
    assert gerber.layer_name('board.gts', '') == 'F.Mask'
    assert gerber.layer_name('board.g2', '') == 'In2.Cu'
    assert gerber.layer_name('board-NPTH.drl', '') == 'Drill.NPTH'


def test_bad_macro_expression():
    with pytest.raises(ValueError):
        gerber.evaluate('__import__("os")', {})
    assert gerber.evaluate('$1+$1x2', {1: 0.5}) == 1.5


def test_macro_split_across_lines():
    # KiCad wraps long outline primitives, so a parameter can start on a new line
    text = (HEAD + '%AMOutline4P*\n0 Free polygon, 4 corners*\n4,1,4,\n-1.0,-0.5,\n1.0,-0.5,'
            '\n1.0,0.5,\n-1.0,0.5,\n-1.0,-0.5,\n0*%\n%ADD10Outline4P*%\n'
            f'D10*\n{xy(0, 0)}D03*\nM02*\n')
    assert gerber.read_gerber(text).geom.area == pytest.approx(2.0)


def write_board(folder):
    """A 10 x 10 mm board: one top pad at (2, 5) with a mask opening and a hole at (8, 5)."""
    folder.mkdir()
    pad = '%ADD10C,1.0*%\nD10*\n' + xy(2, 5) + 'D03*\nM02*\n'
    (folder / 'b-F_Cu.gtl').write_text(HEAD + '%TF.FileFunction,Copper,L1,Top*%\n' + pad)
    (folder / 'b-F_Mask.gts').write_text(HEAD + '%TF.FileFunction,Soldermask,Top*%\n' + pad)
    edge = ''.join(f'{xy(*p)}D01*\n' for p in ((10, 0), (10, 10), (0, 10), (0, 0)))
    (folder / 'b-Edge_Cuts.gm1').write_text(HEAD + '%ADD10C,0.05*%\nD10*\n' + xy(0, 0) +
                                            'D02*\n' + edge + 'M02*\n')
    (folder / 'b-PTH.drl').write_text('M48\nMETRIC\nT1C1.0\n%\nT1\nX8.0Y5.0\nM30\n')
    (folder / 'notes.txt').write_text('not a Gerber')
    return folder


def test_load_and_plot(tmp_path):
    d = write_board(tmp_path / 'g')
    layers = gerber.load(str(d))
    assert sorted(layers) == ['Drill.PTH', 'Edge.Cuts', 'F.Cu', 'F.Mask']
    top = gerber.plot(layers, str(tmp_path / 'top.png'), width=500)
    c = gerber.Canvas((0, 0, 10, 10), 500)
    at = lambda im, x, y: im.getpixel(tuple(int(v) for v in c.px((x, y))))
    A = gerber.AS_MADE
    assert at(top, 2, 5) == A['finish'] and at(top, 5, 5) == A['mask']
    assert at(top, 8, 5) == A['bg']                                     # the hole
    bottom = gerber.plot(layers, side='bottom', width=500)              # mirrored
    assert at(bottom, 8, 5) == A['mask'] and at(bottom, 2, 5) == A['bg']
    with pytest.raises(ValueError, match='no file for B.Cu'):
        gerber.plot(layers, layers=['B.Cu'])


def test_load_zip(tmp_path):
    import zipfile
    d = write_board(tmp_path / 'g')
    z = tmp_path / 'g.zip'
    with zipfile.ZipFile(z, 'w') as zf:
        for f in d.iterdir():
            zf.write(f, f.name)
    assert sorted(gerber.load(str(z))) == ['Drill.PTH', 'Edge.Cuts', 'F.Cu', 'F.Mask']
    (d / 'copy.gtl').write_text((d / 'b-F_Cu.gtl').read_text())
    with pytest.raises(ValueError, match='both hold F.Cu'):
        gerber.load(str(d))
