import math
import os

import pytest

from kicad_harness.footprint import (
    FootprintError,
    Pad,
    connector,
    exposed_pad,
    footprint,
    mirror4,
    quad_pins,
    read_footprint,
    rect,
    side_pads,
    wire_pad_size,
    wire_smd_pad_size,
)
from kicad_harness.footprint.checks import check_numbers
from kicad_harness.footprint.geometry import pad_gap
from kicad_harness.sexpr import dump

GOLDEN = os.path.join(os.path.dirname(__file__), 'golden')
KW = dict(generator='kicad_harness_test', project_models='${KIPRJMOD}/library/t.3dshapes')


def qfn(out):
    pads = quad_pins(6, 0.5, 3.825, 0.58, 0.24)
    pads += exposed_pad('25', 2.7, 2.7, [(0, 0), (1.1, 0), (-1.1, 0), (0, 1.1), (0, -1.1)],
                        mirror4([(0.25, 0.25, 1.288, 1.288)]))
    return footprint('Test_QFN-24-1EP_4x4mm_P0.5mm_EP2.7x2.7mm_ThermalVias',
                     'QFN-24 test (Doc p.1)', 'QFN-24', 4, 4, pads,
                     'Package_DFN_QFN.3dshapes/QFN-24-1EP_4x4mm_P0.5mm_EP2.7x2.7mm.step',
                     opening=(2.7, 2.7), out=out, **KW)


def sot(out):
    pads = side_pads(1, [-1.3] * 3, [-0.95, 0, 0.95], 1.1, 0.6)
    pads += side_pads(4, [1.3] * 3, [0.95, 0, -0.95], 1.1, 0.6)
    return footprint('Test_SOT-23-6', 'SOT-23-6 test', 'SOT-23-6', 1.6, 2.9, pads, out=out, **KW)


def wires(out):
    drill, pad = wire_pad_size(26)
    pads = [Pad(str(i + 1), 2.0 * i, 0, pad, pad, kind='tht', drill=drill) for i in range(3)]
    crt = [(-0.85, -0.85), (4.85, -0.85), (4.85, 0.85), (-0.85, 0.85)]
    return connector('WirePads_1x03_P2.00mm_Drill0.7mm', 'wire pads', 'wire', pads,
                     rect(-0.7, -0.7, 4.7, 0.7, 'F.Fab', 0.1, 'WirePads', 'fab'), crt, 0.5,
                     model='project', out=out, **KW)


@pytest.mark.parametrize('make', [qfn, sot, wires])
def test_golden(tmp_path, make):
    """Byte-for-byte what the writer made when these goldens were checked against KiCad 11's
    own `kicad-cli fp upgrade`: the same items, in its format."""
    info = make(str(tmp_path))
    name = os.path.basename(info['path'])
    assert open(info['path']).read() == open(os.path.join(GOLDEN, name)).read()


def test_qfn_report(tmp_path):
    info = qfn(str(tmp_path))
    assert info['vias'] == 5 and 0.5 < info['paste_coverage'] < 0.95
    fp = read_footprint(info['path'])
    assert sum(p.signal for p in fp.pads) == 24
    vias = [p for p in fp.pads if p.type == 'thru_hole']
    assert {(p.drill, p.w) for p in vias} == {(0.3, 0.5)}
    assert fp.on('F.CrtYd') and fp.on('F.Fab') and fp.on('F.SilkS')


def test_paste_over_via_is_refused(tmp_path):
    pads = quad_pins(6, 0.5, 3.825, 0.58, 0.24)
    pads += exposed_pad('25', 2.7, 2.7, [(0, 0)], [(-1.2, -1.2, 1.2, 1.2)])
    with pytest.raises(FootprintError, match='from via'):
        footprint('Bad', 'bad', 'bad', 4, 4, pads, opening=(2.7, 2.7), out=str(tmp_path),
                  generator='t')


def test_pad_numbers():
    assert check_numbers('x', [Pad('EP', 0, 0, 1, 1)])
    # KiCad's names for a shield and for mounting pads, as stock footprints have them
    assert not check_numbers('x', [Pad('SH', 0, 0, 1, 1), Pad('MP', 2, 0, 1, 1)])
    assert not check_numbers('x', [Pad('1', 0, 0, 1, 1), Pad('A12', 0, 0, 1, 1),
                                   Pad('', 0, 0, 1, 1)])


def test_wire_pad_size():
    assert wire_pad_size(26) == (0.7, 1.2)
    assert wire_pad_size(22)[0] > 0.7
    assert wire_pad_size(10)[0] > wire_pad_size(18)[0]
    assert wire_smd_pad_size(26) == (1.0, 2.2)
    small = dict(margin=0.15, lap=2, end=0.8, min_len=1.2)         # a project's own size
    assert [wire_smd_pad_size(a, **small) for a in (22, 30)] == [(0.95, 2.1), (0.55, 1.3)]
    with pytest.raises(ValueError, match='known gauges'):
        wire_pad_size(17)


def test_tht_pads_are_round_by_default():
    """Staggered 30 AWG holes at 1.27 mm: round pads keep 0.536 mm apart, boxes only 0.22."""
    drill, pad = wire_pad_size(30)
    a = Pad('1', 0, 0, pad, pad, kind='tht', drill=drill)
    b = Pad('2', 1.27, 0.95, pad, pad, kind='tht', drill=drill)
    assert 'thru_hole circle' in dump(a.node('x'))
    assert pad_gap(a, b) == pytest.approx(0.536, abs=1e-3)
    assert Pad('1', 0, 0, 1, 1).radius == 0.05                      # smd keeps its corners
    assert Pad('1', 0, 0, pad, pad, kind='tht', drill=drill, radius=0.25).radius == 0.25


def test_check_gaps_one_pad_in_parts():
    from kicad_harness.footprint import Pad
    from kicad_harness.footprint.checks import check_gaps
    pads = [Pad('1', 0, 0, 2, 4, layers=('F.Cu', 'F.Mask')),
            Pad('1', 0, 0, 2, 4, layers=('B.Cu', 'B.Mask')),
            Pad('1', 0, 1, 0.5, 0.5, kind='via', drill=0.3),
            Pad('2', 2.3, 0, 2, 4)]
    assert check_gaps('x', pads, 0.5) == ['x: pads 1/2 gap 0.300', 'x: pads 1/2 gap 0.300']


def test_npth_holes(tmp_path):
    """A non-plated hole: no number, drill = size, *.Cu / *.Mask; kept off copper and other
    holes by check_holes; the klc courtyard check skips it."""
    from kicad_harness.footprint.checks import check_holes
    h = Pad('7', 0, 0, 3.0, 9, kind='npth')
    assert (h.num, h.h, h.drill, h.radius, h.layers) == ('', 3.0, 3.0, None, ('*.Cu', '*.Mask'))
    assert 'np_thru_hole circle' in dump(h.node('x'))
    pads = [h, Pad('1', 2.5, 0, 1.0, 1.0), Pad('', 0, 3.2, 1.7, 1.7, kind='npth')]
    assert pad_gap(h, pads[1]) == pytest.approx(0.5)
    assert check_holes('x', pads, 0.6) == ['x: hole at (0, 0) 0.500 mm from pad 1']
    assert check_holes('x', pads, 0.9)[1] == 'x: hole at (0, 0) 0.850 mm from hole at (0, 3.2)'
    with pytest.raises(FootprintError, match='from pad 1'):
        connector('X', 'x', 'x', pads, [], [(-3, -3), (3, -3), (3, 3), (-3, 3)], 0.6,
                  out=str(tmp_path), generator='t')
    info = read_footprint(connector('X', 'x', 'x', pads[1:], [], [(1, -1), (3, -1), (3, 1),
                                                                   (1, 1)], 0.2,
                                    out=str(tmp_path), generator='t')['path'])
    assert [p.type for p in info.pads] == ['smd', 'np_thru_hole']


def ref_at(path):
    from kicad_harness.sexpr import find, find_all, footprint_node, parse
    tree = footprint_node(parse(open(path).read()))
    ref = next(p for p in find_all(tree, 'property') if p[1] == 'Reference')
    return tuple(find(ref, 'at')[1:3])


def test_reference_clear_of_pin1_arrow_and_ref_at(tmp_path):
    # tall pads: the pin-1 arrow sits above pad 1, beyond the courtyard; the reference
    # goes above it
    pads = [Pad('1', -1.525, 0, 1.05, 1.5), Pad('2', 1.525, 0, 1.05, 1.5)]
    info = footprint('Two_Tall_Pads', 'two pads', 'x', 2.8, 1.78, pads, out=str(tmp_path), **KW)
    fp = read_footprint(info['path'])
    arrow_top = min(y for g in fp.graphics if g['layer'] == 'F.SilkS' and g['kind'] == 'poly'
                    for _, y in g['pts'])
    assert ref_at(info['path'])[1] + 0.575 < arrow_top - 0.06   # the text's lower edge
    pads = [Pad('1', -1, 0, 1, 2), Pad('2', 1, 0, 1, 2)]
    info = connector('WirePads_T', 'w', 'w', pads, [], [(-2, -2), (2, -2), (2, 2), (-2, 2)],
                     0.5, attr=('smd',), ref_at=(4, 0), out=str(tmp_path), **KW)
    assert ref_at(info['path']) == (4, 0)


def test_wire_pads_surface_double_sided(tmp_path):
    from kicad_harness.footprint import wire_pads
    info = wire_pads(2, 12, mount='surface', double_sided=True, out=str(tmp_path), **KW)
    fp = read_footprint(info['path'])
    assert os.path.basename(info['path']) == 'WirePads_1x02_SMD_DoubleSided_P4.10mm_12AWG.kicad_mod'
    w, h = wire_smd_pad_size(12)
    cu = [p for p in fp.pads if p.type == 'smd']
    assert {(p.num, p.x, p.w, p.h) for p in cu} == {('1', -2.05, w, h), ('2', 2.05, w, h)}
    assert {tuple(p.layers)[0] for p in cu} == {'F.Cu', 'B.Cu'}
    vias = [p for p in fp.pads if p.type == 'thru_hole']
    assert vias and all(p.drill == 0.3 for p in vias)
    assert all(abs(v.x - (-2.05 if v.num == '1' else 2.05)) + v.w / 2 <= w / 2 for v in vias)


def test_wire_pad_single(tmp_path):
    """One wire pad, a part of its own: no pitch in its name or description."""
    from kicad_harness.footprint import wire_pads
    info = wire_pads(1, 22, mount='surface', out=str(tmp_path), **KW)
    assert os.path.basename(info['path']) == 'WirePad_1x01_SMD_22AWG.kicad_mod'
    text = open(info['path']).read()
    assert '(descr "1 wire pad for 22 AWG leads: a surface pad 1.25 x 2.95 mm")' in text
    fp = read_footprint(info['path'])
    assert [(p.num, p.type, p.w, p.h) for p in fp.pads] == [('1', 'smd', 1.25, 2.95)]
    assert not fp.on('F.SilkS')                       # no pad 1 to tell from the others
    info = wire_pads(3, 26, mount='surface', out=str(tmp_path), **KW)      # a row keeps it
    assert 'pitch 1.6 mm for 1.1 mm insulation' in open(info['path']).read()
    assert read_footprint(info['path']).on('F.SilkS')                      # and its pad 1 tick


def test_wire_pads_take_the_projects_size(tmp_path):
    """smd=: the project's fab.wire_smd, as a dict or the setting, sizes surface pads."""
    from kicad_harness import project
    from kicad_harness.footprint import wire_pads
    small = project.WireSmd(margin=0.15, lap=2, end=0.8, min_len=1.2)
    for smd in (small, small.model_dump()):
        info = wire_pads(1, 30, mount='surface', smd=smd, out=str(tmp_path), **KW)
        assert [(p.w, p.h) for p in read_footprint(info['path']).pads] == [(0.55, 1.3)]


def test_wire_pads_wider_than_long_meet_the_rule(tmp_path):
    """F3 holds a surface pad to the size fab.wire_smd gives, whichever side is the longer."""
    from types import SimpleNamespace

    from kicad_harness import project
    from kicad_harness.footprint import wire_pads
    from kicad_harness.rules import checks
    wide = project.WireSmd(margin=1.45, lap=2, end=0.95, min_len=2.0)
    info = wire_pads(3, 18, mount='surface', pitch=7.3, smd=wide, out=str(tmp_path), **KW)
    made = read_footprint(info['path'])
    assert made.pads[0].w > made.pads[0].h

    def found(smd):
        ctx = SimpleNamespace(cfg=SimpleNamespace(fab=project.Fab(wire_smd=smd)),
                              project_footprints={'t:WirePads_1x03_SMD_18AWG': made},
                              p=SimpleNamespace(board=str(tmp_path / 'none.kicad_pcb')))
        return checks.wire_pads(ctx)
    assert found(wide) == []
    assert 'pad 1' in found(project.WireSmd(margin=2.0, lap=2, end=0.95, min_len=2.0))[0][1]


def test_a_flipped_copy_is_read_on_the_side_it_was_drawn_on():
    """kh fp compare: a part on the bottom has its layers swapped, both ways: a thermal via with
    copper on both sides is the library's via still."""
    from kicad_harness.pcb._shared.footprint import other_side
    drawn = ['F.Cu', 'F.Mask', 'B.Cu', 'In1.Cu', '*.Cu']
    assert [other_side(x) for x in drawn] == ['B.Cu', 'B.Mask', 'F.Cu', 'In1.Cu', '*.Cu']
    assert [other_side(other_side(x)) for x in drawn] == drawn


def test_wire_pads_hole_and_limits(tmp_path):
    from kicad_harness.footprint import wire_pads
    info = wire_pads(3, 26, out=str(tmp_path), **KW)
    fp = read_footprint(info['path'])
    drill, pad = wire_pad_size(26)
    assert [(p.num, p.drill, p.w) for p in fp.pads] == [(str(i), drill, pad) for i in (1, 2, 3)]
    assert 'THT' in info['path'] and '26AWG' in info['path']
    with pytest.raises(ValueError, match='both sides'):
        wire_pads(2, 26, double_sided=True, out=str(tmp_path), **KW)
    with pytest.raises(ValueError, match='between pads'):
        wire_pads(2, 12, mount='surface', pitch=2.5, out=str(tmp_path), **KW)


def test_copy_stock_swaps_the_model(tmp_path, monkeypatch):
    from kicad_harness.footprint import copy_stock
    lib = tmp_path / 'fp' / 'Package_SO.pretty'
    lib.mkdir(parents=True)
    (lib / 'X.kicad_mod').write_text('(footprint "X"\n\t(descr "SO-8")\n\t(pad "1" smd rect '
                                     '(at 0 0) (size 1 1) (layers "F.Cu"))\n\t(model '
                                     '"${KICAD10_3DMODEL_DIR}/gone.step")\n)\n')
    monkeypatch.setenv('KICAD11_FOOTPRINT_DIR', str(tmp_path / 'fp'))
    out = tmp_path / 'proj.pretty'
    path = copy_stock('Package_SO:X', str(out), '${KIPRJMOD}/m/X.step', note='KiCad 7 model')
    text = open(path).read()
    assert '(model "${KIPRJMOD}/m/X.step"' in text and 'gone.step' not in text
    assert '(descr "Stock Package_SO:X, 3D model replaced: KiCad 7 model; SO-8")' in text
    with pytest.raises(FileNotFoundError):
        copy_stock('Package_SO:Y', str(out), '${KIPRJMOD}/m/Y.step')


def test_copy_stock_turns_the_model(tmp_path, monkeypatch, capsys):
    """rotate= turns the stand-in model about z, with or without a rotate node in the stock
    footprint; kh fp inspect reads a stock footprint by Lib:Name."""
    from kicad_harness.cli import main
    from kicad_harness.footprint import copy_stock
    from kicad_harness.footprint.read import read_footprint
    lib = tmp_path / 'fp' / 'Oscillator.pretty'
    lib.mkdir(parents=True)
    pad = '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))'
    (lib / 'A.kicad_mod').write_text(
        f'(footprint "A"\n\t(descr "osc")\n\t{pad}\n\t(model "${{X}}/gone.step"\n'
        '\t\t(offset\n\t\t\t(xyz 0 0 0)\n\t\t)\n\t\t(rotate\n\t\t\t(xyz 0 0 0)\n\t\t)\n\t)\n)\n')
    (lib / 'B.kicad_mod').write_text(
        f'(footprint "B"\n\t(descr "osc")\n\t{pad}\n\t(model "${{X}}/gone.step")\n)\n')
    monkeypatch.setenv('KICAD11_FOOTPRINT_DIR', str(tmp_path / 'fp'))
    out = tmp_path / 'proj.pretty'
    for name in 'AB':
        text = open(copy_stock(f'Oscillator:{name}', str(out), '${KIPRJMOD}/m/S.step',
                               rotate=90)).read()
        assert text.count('(rotate') == 1 and '(xyz 0 0 90)' in text, text
        assert read_footprint(str(out / f'{name}.kicad_mod')).models == ['${KIPRJMOD}/m/S.step']
    assert main(['fp', 'inspect', 'Oscillator:A']) == 0
    assert 'pad 1' in capsys.readouterr().out


def test_through_hole_part_gets_the_attribute(tmp_path):
    """A part with plated-hole pins is through_hole, not smd (the assembly files read it)."""
    from kicad_harness.footprint import Pad, footprint
    th = dict(kind='tht', drill=1.0)
    pads = [Pad('1', -2.5, 1.7, 1.7, 1.7, **th), Pad('2', 2.5, 1.7, 1.7, 1.7, **th)]
    info = footprint('Pot', 'd', 't', 9.5, 13.4, pads, out=str(tmp_path), generator='test')
    text = open(info['path']).read()
    assert '(attr through_hole)' in text and '(attr smd)' not in text


def test_oval_holes_and_slots():
    """drill=(w, h): a plated slot inside an oval pad, or an oval non-plated hole; gaps
    measure them as stadiums, not as circles of their width."""
    slot = Pad('S1', 0, 0, 0.9, 1.5, kind='tht', drill=(0.5, 1.1))
    text = dump(slot.node('x'))
    assert 'thru_hole oval' in text and '(drill oval 0.5 1.1)' in text
    hole = Pad('', 3, 0, 0, 0, kind='npth', drill=(0.95, 0.65))
    assert (hole.w, hole.h, hole.num) == (0.95, 0.65, '')
    assert 'np_thru_hole oval' in dump(hole.node('x'))
    assert '(size 0.95 0.65)' in dump(hole.node('x'))
    below = Pad('1', 0, 1.3, 0.6, 0.6, kind='tht', drill=0.3)
    # the slot's straight part reaches y = 0.3; its round end ends at 0.75
    assert pad_gap(slot, below) == pytest.approx(1.3 - 0.75 - 0.3)
    assert pad_gap(slot, hole) == pytest.approx(3 - 0.475 - 0.45)


def test_chamfered_corner_pads(tmp_path):
    """Two rows meeting at a corner: the boxes come within 0.071 mm, the chamfers keep the
    pads apart, and check_pads measures the cut outline."""
    from kicad_harness.footprint.checks import check_pads
    a = Pad('1', -1.2, -1.8, 0.5, 0.2)
    b = Pad('30', -0.8, -2.2, 0.2, 0.5)
    assert check_pads('x', [a, b]) == ['x: pads 1/30 gap 0.071']
    a = Pad('1', -1.2, -1.8, 0.5, 0.2, chamfer=(0.5, 'top_right'))
    b = Pad('30', -0.8, -2.2, 0.2, 0.5, chamfer=(0.5, ['bottom_left']))
    assert pad_gap(a, b) == pytest.approx(0.3 / math.sqrt(2))      # the parallel cuts
    assert check_pads('x', [a, b]) == []
    text = dump(a.node('x'))
    assert 'smd roundrect' in text and '(chamfer_ratio 0.5)' in text
    assert '(chamfer top_right)' in text
    with pytest.raises(ValueError, match='chamfer'):
        Pad('2', 0, 0, 1, 1, chamfer=(0.3, 'top'))


def test_qfn_corner_pads_measure_the_diagonal():
    """Two QFN corner pads 0.11 mm apart in x and y are 0.156 mm apart: they pass 0.15."""
    from kicad_harness.footprint.checks import check_pads
    a = Pad('1', -3.845, -3.25, 0.69, 0.28)
    b = Pad('56', -3.25, -3.845, 0.28, 0.69)
    assert pad_gap(a, b) == pytest.approx(math.hypot(0.11, 0.11), abs=1e-3)
    assert check_pads('x', [a, b]) == []


def test_pad_gap_boxes_unchanged():
    """Boxes and circles measure as before: separated, overlapping, circle to box."""
    a, b = Pad('1', 0, 0, 1, 1), Pad('2', 2, 1.5, 1, 1)
    assert pad_gap(a, b) == pytest.approx(math.hypot(1, 0.5))
    assert pad_gap(a, Pad('3', 0.2, 0, 1, 1)) <= 0
    c = Pad('4', 0, 2, 1, 1, kind='tht', drill=0.5)
    assert pad_gap(a, c) == pytest.approx(1.0)


def test_connector_takes_rect_as_it_comes(tmp_path):
    """rect() gives four lines; connector() accepts it in items without unpacking."""
    from kicad_harness.footprint import rect
    pads = [Pad('1', 0, 0, 1, 1)]
    connector('R', 'r', 'r', pads, [rect(-1, -1, 1, 1, 'F.Fab', 0.1, 'R', 'b')],
              [(-2, -2), (2, -2), (2, 2), (-2, 2)], 0.2, out=str(tmp_path), generator='t')
    text = open(tmp_path / 'R.kicad_mod').read()
    assert text.count('(fp_line') == 8 and '\t(\n' not in text


def test_file_pad_signature_skips_bare_holes(tmp_path):
    """A bare NPTH (no copper ring) is no copper pad, as KiCad sees it: else every footprint
    with locating pegs looks changed in its library and is replaced on an `onto` board."""
    from kicad_harness.pcb.parts import file_pad_signature
    path = tmp_path / 'T.kicad_mod'
    path.write_text(
        '(footprint "T"\n\t(layer "F.Cu")\n\t(attr smd)\n'
        '\t(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))\n'
        '\t(pad "" np_thru_hole circle (at 2 0) (size 0.65 0.65) (drill 0.65)'
        ' (layers "*.Cu" "*.Mask"))\n'
        '\t(pad "" np_thru_hole circle (at 4 0) (size 1.2 1.2) (drill 0.65)'
        ' (layers "*.Cu" "*.Mask"))\n)\n')
    assert file_pad_signature(str(path)) == [('', 1.2, 1.2, 0.65), ('1', 1.0, 1.0, 0.0)]


def test_library_writes_paths_that_move(tmp_path, monkeypatch):
    from kicad_harness.footprint import Library, dual_pins
    from kicad_harness.libraries import lib_table
    project, stock = tmp_path / 'proj', tmp_path / 'stock' / 'Pkg.pretty'
    project.mkdir()
    stock.mkdir(parents=True)
    (stock / 'R.kicad_mod').write_text(
        '(footprint "R" (descr "a part") (model "${KICAD11_3DMODEL_DIR}/R.step"))')
    monkeypatch.setenv('KICAD11_FOOTPRINT_DIR', str(stock.parent))
    lib = Library('own', 'library/a/own.pretty', str(project))
    assert lib_table(str(project)) == {'own': str(project / 'library' / 'a' / 'own.pretty')}
    (tmp_path / 'vendor.step').write_text('a model')
    vendor = lib.model(str(tmp_path / 'vendor.step'))
    assert vendor == '${KIPRJMOD}/library/a/own.3dshapes/vendor.step'
    assert (tmp_path / 'vendor.step').exists()
    pads = dual_pins(4, 1.27, 5.4, 1.55, 0.6)

    def model(info):
        return read_footprint(info if isinstance(info, str) else info['path']).models
    args = ('SOIC', 'SOIC-8', 3.9, 4.9, pads)
    assert model(lib.footprint('A', *args, model='project')) == [
        '${KIPRJMOD}/library/a/own.3dshapes/A.step']
    inside = str(project / 'library' / 'a' / 'own.3dshapes' / 'vendor.step')
    assert model(lib.footprint('B', *args, model=inside)) == [vendor]
    assert model(lib.footprint('C', *args, model='SOIC.3dshapes/x.step')) == [
        '${KICAD10_3DMODEL_DIR}/SOIC.3dshapes/x.step']
    assert model(lib.wire_pads(2, 26, model=vendor)) == [vendor]
    assert model(lib.copy_stock('Pkg:R', inside)) == [vendor]
    with pytest.raises(ValueError, match='outside the project'):
        lib.footprint('D', *args, model=str(tmp_path / 'vendor.step'))


def test_pad_signature_of_a_placed_copy():
    """The copy of a footprint in a board file, turned and on the back, has its library's
    signature; one with a pad edited on the board has not."""
    from kicad_harness.pcb.parts import node_pad_signature
    from kicad_harness.sexpr import parse
    library = parse('(footprint "T" (layer "F.Cu") '
                    '(pad "1" smd rect (at -1 0.5) (size 1 2) (layers "F.Cu" "F.Mask")) '
                    '(pad "2" thru_hole circle (at 1 0) (size 1.6 1.6) (drill 0.8) '
                    '(layers "*.Cu" "*.Mask")))')
    placed = ('(footprint "lib:T" (layer "B.Cu") (at 10 20 90) '
              '(property "Reference" "U1" (at 0 0 90) (layer "B.SilkS")) '
              '(pad "2" thru_hole circle (at 1 0 90) (size 1.6 1.6) (drill 0.8) '
              '(layers "*.Cu" "*.Mask") (net "GND") (uuid "b")) '
              '(pad "1" smd rect (at -1 -0.5 90) (size 1 2) (layers "B.Cu" "B.Mask") '
              '(net "A") (uuid "a")))')
    assert node_pad_signature(parse(placed)) == node_pad_signature(library)
    edited = placed.replace('(size 1 2)', '(size 1.1 2)')
    assert node_pad_signature(parse(edited)) != node_pad_signature(library)
