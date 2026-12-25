"""The board file readers give the same for a KiCad 11 file, where a footprint's place is
(transform (translate x y) (rotate a) (scale 1 1)), as for KiCad 10's (at x y a).  No KiCad
needed."""
import re

import pytest

from kicad_harness.harness import inputs
from kicad_harness.pcb import setup
from kicad_harness.pcb.routes import Copper
from kicad_harness.rules import board, placement
from kicad_harness.sexpr import footprint_at, parse


def fp(ref, layer, at, pad_angle):
    side = layer[0]
    pads = ''.join(
        f'\t\t(pad "{n}" smd rect (at {x} 0.5 {pad_angle}) (size 1 2) (layers "{layer}") '
        f'(net "{net}"))\n' for n, x, net in ((1, -1, 'A'), (2, 2, 'B')))
    return (f'\t(footprint "lib:{ref}"\n\t\t(layer "{layer}")\n\t\t(at {at})\n'
            f'\t\t(property "Reference" "{ref}" (at 0 0 0) (layer "{side}.SilkS"))\n'
            f'\t\t(fp_rect (start -3 -2) (end 4 2) (layer "{side}.CrtYd"))\n{pads}\t)\n')


KICAD10 = ('(kicad_pcb\n\t(version 20260206)\n'
           '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
           '\t(gr_rect (start 0 0) (end 40 30) (stroke (width 0.05)) (layer "Edge.Cuts"))\n'
           + fp('U1', 'F.Cu', '10 12', 0) + fp('C1', 'F.Cu', '25.5 8 -90', 270)
           + fp('R2', 'B.Cu', '30 20 180', 180) + fp('X1', 'F.Cu', '60 5 90', 90) + ')\n')


def kicad11(text):
    return re.sub(r'(\(footprint "[^"]*"\n\t\t\(layer "[^"]*"\)\n\t\t)'
                  r'\(at (\S+) (\S+?)(?: (\S+))?\)',
                  lambda m: f'{m[1]}(transform (translate {m[2]} {m[3]}) '
                            f'(rotate {m[4] or 0}) (scale 1 1))', text)


@pytest.fixture
def boards(tmp_path):
    out = []
    for name, text in (('ten', KICAD10), ('eleven', kicad11(KICAD10))):
        out.append(tmp_path / f'{name}.kicad_pcb')
        out[-1].write_text(text)
    assert out[1].read_text().count('(transform') == 4
    return [str(p) for p in out]


def test_readers_agree(boards):
    trees = [parse(open(p).read()) for p in boards]
    ten, eleven = ([(ref, num, net, g.wkt) for ref, pads in board.board_pads(t).items()
                    for num, net, g in pads] for t in trees)
    assert ten == eleven and len(ten) == 8
    assert [board.parts_off_board(t) for t in trees] == [['X1'], ['X1']]
    ten, eleven = ({r: (p.side, p.x, p.y, p.rot, p.courtyard.wkt)
                    for r, p in placement.board_parts(t).items()} for t in trees)
    assert ten == eleven and ten['R2'][:4] == ('bot', 30, 20, 180)
    ten, eleven = ([(p.ref, p.num, p.at, p.shape.wkt) for p in Copper.read(b).pads] for b in boards)
    assert ten == eleven and len(ten) == 8
    ten, eleven = ({r: [p.shape.wkt for p in pads] for r, (_, pads) in
                    setup.board_pads(b).items()} for b in boards)
    assert ten == eleven


def test_pad_nets_of_a_board_from_before_kicad_10():
    """An adopted project's board may still give a pad's net by code and name."""
    old = KICAD10.replace('(net "A")', '(net 1 "A")').replace('(net "B")', '(net 2 "B")')
    pads = board.board_pads(parse(old))
    assert {(num, net) for ps in pads.values() for num, net, _ in ps} == {('1', 'A'), ('2', 'B')}


def test_placement_evidence_follows_a_moved_part(boards):
    ten, eleven = (inputs._board_rows(b, 'placement') for b in boards)
    assert ten == eleven                       # a confirmation outlives the file upgrade
    with open(boards[1]) as f:
        text = f.read()
    with open(boards[1], 'w') as f:
        f.write(text.replace('(translate 10 12)', '(translate 10 13)'))
    assert inputs._board_rows(boards[1], 'placement') != eleven


def test_scaled_footprint_is_refused():
    node = parse('(footprint "l:X" (transform (translate 1 2) (rotate 0) (scale 2 1)))')
    with pytest.raises(ValueError, match='scaled'):
        footprint_at(node)
