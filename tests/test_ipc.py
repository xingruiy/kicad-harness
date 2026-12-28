"""Boards over KiCad's IPC API: the servers, the net checks, placement onto a board and the
routing guard.  The tests that start KiCad are marked `kicad`."""
import json
import re
import subprocess
from pathlib import Path

import pytest
from boards import (
    OWN_RULE,
    copper_items,
    footprints,
    full_spec,
    kicad_groups,
    library_drc,
    library_part,
    neck_rules,
    page,
    read_board,
    set_footprints,
    write_board,
    write_spec,
)
from generate import main as generate

from kicad_harness import cli, tools
from kicad_harness.pcb import ipc
from kicad_harness.sexpr import find, find_all

# The demo as its schematic and fixtures/generation/placement.yaml have it.
SIDES = dict(J1='top', U1='top', C1='top', C2='top', R1='top', R2='bot')
PIN_NETS = dict(J1={'1': '/VIN', '2': '/DIV', '3': '/GND'},
                U1={'1': '/GND', '2': '/+3V3', '3': '/VIN'},
                C1={'1': '/VIN', '2': '/GND'}, C2={'1': '/+3V3', '2': '/GND'},
                R1={'1': '/+3V3', '2': '/DIV'}, R2={'1': '/DIV', '2': '/GND'})


def test_commands_need_no_flag(monkeypatch, capsys):
    """The kicad-cli found is the one whose server reads the board."""
    seen = []
    monkeypatch.setattr(tools, 'need', lambda name: '/opt/kicad-cli')
    monkeypatch.setattr(ipc, 'positions', lambda pcb, origin, *, cli: seen.append(cli) or {
        'A': (1, 2, 0, 'top')})
    assert cli.main(['pcb', 'positions', 'a.kicad_pcb', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['A'] == [1, 2, 0, 'top']
    assert [Path(*command).name for command in seen] == ['kicad-cli']


@pytest.mark.kicad
def test_headless_positions_and_shutdown(demo, tmp_path, monkeypatch, capsys):
    """Positions read over IPC are the spec's, and the server ends with every read, failed
    ones too."""
    from kipy.board import Board

    from kicad_harness.pcb import build

    source = tmp_path / 'placed.kicad_pcb'
    build.build(write_spec(
        demo, 'new.yaml', layers=2, outline=dict(size=[40, 25], corner=1.0),
        fixed={**SPOTS, 'R2': dict(at=[26.1234, 20.5], rot=37.5, side='bot')}),
        out=str(source))
    capsys.readouterr()
    args = ['positions', str(source), '--origin', '98.125', '49.75']
    expected = dict(                 # the spec's places, from (100, 50): 1.875 and 0.25 more
        J1=[4.875, 10.25, 0, 'top'], U1=[19.875, 12.25, 0, 'top'],
        C1=[11.875, 14.55, 180, 'top'], C2=[27.875, 12.25, 0, 'top'],
        R1=[27.875, 18.25, 0, 'top'], R2=[27.9984, 20.75, 37.5, 'bot'])
    original = source.read_bytes()
    children = []
    popen = subprocess.Popen

    def capture(cmd, **kwargs):
        child = popen(cmd, **kwargs)
        if '--socket' in cmd:
            children.append((child, Path(cmd[cmd.index('--socket') + 1])))
        return child

    monkeypatch.setattr(subprocess, 'Popen', capture)
    command = ['pcb', *args, '--json']
    assert cli.main(command) == 0
    assert json.loads(capsys.readouterr().out) == expected

    def fail_read(self):
        raise RuntimeError('simulated read failure')

    monkeypatch.setattr(Board, 'get_footprints', fail_read)
    assert cli.main(command) == 1
    assert json.loads(capsys.readouterr().out)['message'] == 'simulated read failure'
    assert len(children) == 2
    for child, socket in children:
        assert child.poll() is not None
        assert not socket.parent.exists()
    assert source.read_bytes() == original


def test_server_reaps_unresponsive_child(tmp_path, monkeypatch):
    from unittest.mock import Mock
    child = Mock()
    child.poll.return_value = None
    child.wait.side_effect = [subprocess.TimeoutExpired('server', 5), -9]
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: child)
    with pytest.raises(RuntimeError, match='startup'):
        with ipc._server(['test-cli'], tmp_path / 'read.kicad_pcb'):
            raise RuntimeError('startup failed')
    child.terminate.assert_called_once()
    child.kill.assert_called_once()
    assert child.wait.call_count == 2


CUBE = """#VRML V2.0 utf8
Shape {
  appearance Appearance { material Material { diffuseColor 1 0 0 } }
  geometry IndexedFaceSet {
    coord Coordinate { point [
      -1 -1 0, 1 -1 0, 1 1 0, -1 1 0, -1 -1 2, 1 -1 2, 1 1 2, -1 1 2 ] }
    coordIndex [ 0 3 2 1 -1 4 5 6 7 -1 0 1 5 4 -1 1 2 6 5 -1 2 3 7 6 -1 3 0 4 7 -1 ]
  }
}
"""


@pytest.mark.kicad
def test_an_extra_model_is_in_the_picture(tmp_path, monkeypatch, capsys):
    """`kh pcb render --model`, also where KiCad's 3D viewer is set to hide the parts of no type
    and those left out of position files: kicad-cli renders as the viewer is set."""
    import numpy as np
    from PIL import Image
    settings = tmp_path / 'kicad' / '{}.{}'.format(*tools.kicad_version()) / '3d_viewer.json'
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({'render': {
        'show_footprints_virtual': False, 'show_footprints_not_in_posfile': False}}))
    monkeypatch.setenv('KICAD_CONFIG_HOME', str(settings.parents[1]))
    board, cube = write_board(tmp_path / 'b.kicad_pcb', (30, 20)), tmp_path / 'cube.wrl'
    cube.write_text(CUBE)
    red = {}
    for name, extra in dict(plain=[], cube=['--model', f'M1={cube}@15,10,0']).items():
        png = tmp_path / f'{name}.png'
        assert cli.main(['pcb', 'render', board, '-o', str(png), '--view', 'top',
                         '--width', '300', '--height', '200', *extra]) == 0
        r, g, b = np.moveaxis(np.asarray(Image.open(png).convert('RGB')).astype(int), 2, 0)
        red[name] = np.count_nonzero(r - np.maximum(g, b) > 60)
    assert red['plain'] == 0 and red['cube'] > 200, red


@pytest.mark.kicad
def test_ipc_workflows(demo, tmp_path, capsys):
    from kicad_harness.compare import layout
    from kicad_harness.footprint import dual_pins, footprint
    from kicad_harness.pcb import build, copper, fanout, render, spec
    from kicad_harness.rules import check
    from kicad_harness.rules.footprints import wire_pad_edge_findings
    from kicad_harness.sexpr import parse

    placement = str(demo / 'gen' / 'placement.yaml')
    board = tmp_path / 'ipc.kicad_pcb'

    def command(*args):
        assert cli.main([*map(str, args), '--json']) == 0
        return json.loads(capsys.readouterr().out)

    assert generate(['place', placement, '--out', board]) == 0
    parts = json.loads(capsys.readouterr().out)['parts']
    before = board.read_bytes()
    assert parts['J1'] == dict(u=3.0, v=10.0, rot=0, side='top')     # where the spec fixes them
    assert parts['U1'] == dict(u=18.0, v=12.0, rot=0, side='top')
    assert {ref: p['side'] for ref, p in parts.items()} == SIDES
    saved = command('pcb', 'positions', board)   # and the saved board has what was reported
    assert set(saved) == set(parts)
    for ref, (*at, side) in saved.items():
        p = parts[ref]
        assert at == pytest.approx([p['u'], p['v'], p['rot'] % 360], abs=0.001), ref
        assert side == p['side'], ref
    written = layout.run_spec(spec.load(placement), str(board), str(tmp_path / 'layout'))
    assert [Path(p).stat().st_size > 0 for p in written] == [True]
    footprint('Demo_SOIC-8', 'SOIC-8 test', 'SOIC-8', 3.9, 4.9,
              dual_pins(4, 1.27, 5.4, 1.55, 0.6),
              out=str(demo / 'library' / 'demo.pretty'), generator='t')
    report = command('fp', 'compare', demo / 'gen' / 'fp_compare.yaml')
    assert Path(report['written'][0]).stat().st_size > 0

    def route(ctx):
        ctx.draw.track(['R1.2', (7, 7)], '/DIV', 0.2)
        ctx.draw.via((7, 7), '/DIV')
        ctx.draw.zone([(1, 1), (39, 1), (39, 24), (1, 24)], '/GND', 'F.Cu')
        ctx.keepout([(2, 3), (3, 3), (3, 4)], 'B.Cu', 'test')
        assert ctx.router().courtyard('U1').area > 0
        assert ctx.board.positions()['R2'][3] == 'bot'

    assert wire_pad_edge_findings(board, ['R_0603_1608Metric'], 50)
    model = tmp_path / 'model.kicad_pcb'
    render.assembly(board, model, [('M1', 2, 4, 'example.step', 1)])
    assert 'example.step' in model.read_text()
    assert 'M1' in build.positions(model)
    escaped = tmp_path / 'escaped.kicad_pcb'
    f = fanout.fanout(str(board), 'U1', out=str(escaped), surface_rings=0)
    assert f.made and escaped.exists()
    assert not fanout.fanout(str(escaped), 'U1', surface_rings=0, save=False).made
    s = spec.load(placement)
    s.onto = str(board)
    fresh = spec.load(placement)
    hook = tmp_path / 'outline.py'
    hook.write_text('def check(ctx):\n    assert ctx.router().outline().area > 0\n')
    fresh.post_build = f'{hook}:check'
    build.build(fresh, out=str(tmp_path / 'hook.kicad_pcb'))
    edit = spec.load(placement)
    edit.onto = str(board)
    edit.outline = None
    edit.groups = []
    edit.fixed = {}
    edited = tmp_path / 'edited.kicad_pcb'
    build.build(edit, out=str(edited))
    assert build.positions(edited) == build.positions(board)
    output = tmp_path / 'routed.kicad_pcb'
    r = copper.route(s, out=str(output), hook=route)
    assert (r.tracks, r.vias, r.zones) == (1, 1, 1)
    placed = footprints(parse(board.read_text()))
    first = parse(output.read_text())
    assert footprints(first) == placed
    assert len(find_all(first, 'segment')) == len(find_all(first, 'via')) == 1

    def unchanged():             # new items each run, so new ids: the rest is the same
        tree = parse(output.read_text())
        assert footprints(tree) == placed
        assert copper_items(tree, 'uuid') == copper_items(first, 'uuid')
        assert any(find(z, 'filled_polygon') for z in find_all(tree, 'zone'))

    s.onto = str(output)
    for _ in range(2):
        r = copper.route(s, hook=route)
        assert (r.tracks, r.vias, r.zones) == (1, 1, 1)
        unchanged()
    text = output.read_text()
    start = text.index('(segment\n')
    for was, by_hand in (('(width 0.2)', '(width 0.3)'),
                         ('(layer "F.Cu")', '(layer "B.Cu")')):
        changed = text[:start] + text[start:].replace(was, by_hand, 1)
        assert text != changed
        output.write_text(changed)
        with pytest.raises(RuntimeError, match='force=True'):
            copper.route(s, hook=route)
        assert output.read_text() == changed
    copper.route(s, hook=route, force=True)
    unchanged()
    # C1 and C2 stand by the pins the spec names, as the placement check measures it
    (demo / 'demo.kicad_pcb').write_bytes(before)
    rep = check(str(demo), 'placement')
    assert 'L2' in rep.ran and not [f for f in rep.findings if f.rule == 'L2'
                                    and f.severity != 'info'], rep.text()
    assert board.read_bytes() == before          # read and built onto, never written


def test_session_binds_the_api_while_it_is_open():
    from kicad_harness.pcb._ipc import Session
    from kicad_harness.pcb._shared.driver import kicad

    with Session(['kicad-cli']) as session:
        assert kicad() is session
    with pytest.raises(RuntimeError, match='no PCB backend'):
        kicad()


COPPER = """(kicad_pcb
    (segment (start 1 2) (end 3 4) (width 0.2) (layer "F.Cu") (net "A") (uuid "s"))
    (arc (start 0 0) (mid 1 1) (end 2 0) (width 0.2) (layer "F.Cu") (net "A") (uuid "a"))
    (via blind (at 5 6) (size 0.6) (drill 0.3) (layers "F.Cu" "In2.Cu") (net "A") (uuid "v"))
    (zone (net "A") (layer "F.Cu") (uuid "z") (name "pour") (connect_pads (clearance 0.25))
        (filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))))
    (zone (layer "F.Cu") (uuid "k") (name "mine") (keepout (tracks not_allowed))))"""


@pytest.mark.parametrize('old, new, edited', [
    ('(end 3 4)', '(end 3 5)', True),
    ('(mid 1 1)', '(mid 1 -1)', True),                       # the other way round
    ('"In2.Cu"', '"In1.Cu"', True),                          # another span
    ('(clearance 0.25)', '(clearance 0.26)', True),
    ('(xy 1 1)', '(xy 2 2)', False),                         # a fill made again
    ('"mine"', '"yours"', False),                            # not a hook's rule area
])
def test_route_stamp_covers_what_an_edit_changes(old, new, edited):
    from kicad_harness.pcb._ipc.routing import signature
    from kicad_harness.sexpr import parse
    assert old in COPPER
    changed = signature(parse(COPPER.replace(old, new))) != signature(parse(COPPER))
    assert changed is edited


def test_route_stamp_is_in_the_project_too(tmp_path, monkeypatch):
    """KiCad replaces a board's properties by its project's text variables: the stamp survives
    that in the project, clears the copper it was made for and no other, and doesn't stop a
    board without copper."""
    from types import SimpleNamespace

    from kicad_harness.pcb._ipc import routing
    from kicad_harness.pcb._shared.copper import board_stamps, project_stamps, write_stamp
    board, pro = tmp_path / 'b.kicad_pcb', tmp_path / 'b.kicad_pro'
    bare = COPPER[:-1] + '\n)\n'
    board.write_text(bare)
    pro.write_text('{"text_variables": {"REV": "A"}}')
    routing.stamp(board)
    digest = routing.signature(read_board(board))
    assert board_stamps(read_board(board)) == project_stamps(board) == {digest}
    assert json.loads(pro.read_text())['text_variables']['REV'] == 'A'

    class Redrawn(Exception):
        pass

    def redraw(*_):
        raise Redrawn
    monkeypatch.setattr(routing, 'apply', lambda *a, **kw: None)
    monkeypatch.setattr(routing, 'onto_outline', lambda _: (None, (0, 0)))
    monkeypatch.setattr(routing, 'Drawer', redraw)

    def route(text):
        board.write_text(text)
        tree = read_board(board)
        loaded = SimpleNamespace(tree=tree, tracks=[SimpleNamespace(raw=x) for x in find_all(
            tree, 'segment')], zones=[], reload_zones=lambda: None,
            api=SimpleNamespace(remove_items=lambda items: None))
        spec = SimpleNamespace(onto=str(board), path=str, route='route.py:main')
        routing.route(SimpleNamespace(LoadBoard=lambda _: loaded), spec, None, False, True, None)
    with pytest.raises(Redrawn):
        route(bare)                                          # saved by KiCad: no property
    with pytest.raises(RuntimeError, match='force=True'):
        route(bare.replace('(end 3 4)', '(end 3 5)'))        # and edited
    with pytest.raises(Redrawn):
        route('(kicad_pcb\n)\n')                             # another board in its place
    write_stamp(board, None)
    assert not board_stamps(read_board(board)) and not project_stamps(board)
    assert json.loads(pro.read_text())['text_variables'] == {'REV': 'A'}


def test_zone_keeps_its_thermal_relief(tmp_path):
    """The gap and the spoke width asked for are in the zone KiCad is sent."""
    from types import SimpleNamespace

    from kipy.board_types import Net

    from kicad_harness.pcb._ipc import Session
    from kicad_harness.pcb._ipc.board import Board
    from kicad_harness.pcb._ipc.drawing import Drawer
    sent = []

    def create(items):
        items[0].proto.id.value = 'z'
        sent.extend(items)
        return items
    path = tmp_path / 'board.kicad_pcb'
    path.write_text('(kicad_pcb)')
    board = Board(SimpleNamespace(
        get_nets=lambda: [Net(name='GND')], get_enabled_layers=list, get_footprints=list,
        get_tracks=list, get_vias=list, get_zones=list, create_items=create), path)
    with Session(['kicad-cli']):
        Drawer(board).zone([(0, 0), (5, 0), (5, 5)], 'GND', 'F.Cu', solid=False,
                           thermal_gap=0.3, spoke=0.5)
    zone, = sent
    spokes = zone.proto.copper_settings.connection.thermal_spokes
    assert (spokes.gap.value_nm, spokes.width.value_nm) == (300000, 500000)


@pytest.mark.kicad
def test_route_reports_copper_that_shorts_to_a_pad(tmp_path):
    """A GND track drawn over a VIN pad: KiCad gives it VIN on opening the board, so DRC finds
    no short there.  The route's log does; a track clear of the pads leaves it silent."""
    from kicad_harness.pcb import copper, spec
    from kicad_harness.pcb.parts import stock_footprints
    resistor = Path(stock_footprints()) / 'Resistor_SMD.pretty' / 'R_0603_1608Metric.kicad_mod'
    board = write_board(tmp_path / 'b.kicad_pcb', (20, 10), [
        library_part(resistor, 'R1', page(10, 5), nets={'1': 'VIN', '2': 'GND'})])
    (tmp_path / 'spec.yaml').write_text('project: .\nname: b\nonto: b.kicad_pcb\n')
    s = spec.load(str(tmp_path / 'spec.yaml'))

    def warnings(u):
        def route(ctx):
            ctx.draw.track([(u, 2), (u, 8)], 'GND', 0.2)
        return [x for x in copper.route(s, hook=route).log if x.startswith('WARNING')]
    assert warnings(3) == []
    found, = warnings(9.175)                                 # R1.1, on VIN
    assert 'track at (109.175, 52): GND became VIN' in found
    assert find_all(read_board(board), 'segment')            # reported, and saved as drawn


def test_ipc_swap_checks_saved_and_reopened_nets(tmp_path):
    """KiCad can leave a shorted track its net in the file and change it on opening the board."""
    from types import SimpleNamespace

    from kicad_harness.pcb._ipc.placement import check_nets, track_nets
    from kicad_harness.pcb.build import PlacementError
    from kicad_harness.sexpr import parse

    track = ('(segment (start 1 2) (end 3 4) (width 0.2) (layer "F.Cu") (net "/DIV") '
             '(uuid "a"))')
    arc = ('(arc (start 7 8) (mid 8 9) (end 9 8) (width 0.2) (layer "F.Cu") (net "/VIN") '
           '(uuid "b"))')
    via = '(via (at 5 6) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "/GND") (uuid "c"))'
    path = tmp_path / 'stage.kicad_pcb'
    kept = dict(a='/DIV', b='/VIN', c='/GND')
    nets = track_nets(parse(f'(kicad_pcb {track} {arc} {via})'))
    assert {i: net for i, (net, _) in nets.items()} == kept

    def check(*items, nets=nets, renames={}, already=(), **opened):
        def load(p):
            return SimpleNamespace(tree=parse(p.read_text()), tracks=[
                SimpleNamespace(m_Uuid=SimpleNamespace(AsString=lambda i=i: i),
                                GetNetname=lambda net=net: net) for i, net in opened.items()])
        path.write_text(f'(kicad_pcb {" ".join(items)})')
        check_nets(SimpleNamespace(LoadBoard=load), path, nets, 'C1 moved or added', renames,
                   already)

    check(track, arc, via, **kept, new='/VIN')               # copper a hook added is no matter
    with pytest.raises(PlacementError, match=r'C1.*track at \(1, 2\): /DIV became /VIN[.;]'):
        check(track, arc, via, **{**kept, 'a': '/VIN'})      # only the reopened board shows it
    with pytest.raises(PlacementError, match=r'arc at \(7, 8\): /VIN became /GND'):
        check(track, arc.replace('/VIN', '/GND'), via, **kept)
    with pytest.raises(PlacementError, match=r'via at \(5, 6\): /GND is gone'):
        check(track, arc, a='/DIV', b='/VIN')
    with pytest.raises(PlacementError, match='/DIV became /VIN .before this run'):
        check(track, arc, via, already={'a'}, **{**kept, 'a': '/VIN'})

    renames = {'/DIV': '/FB'}                # copper that takes a new name, or keeps the old
    follows = track.replace('/DIV', '/FB')
    check(follows, arc, via, renames=renames, **{**kept, 'a': '/FB'})
    check(track, arc, via, renames=renames, **{**kept, 'a': '/FB'})
    check(track, arc, via, renames=renames, **kept)
    with pytest.raises(PlacementError, match='/DIV became /VIN'):
        check(track, arc, via, renames=renames, **{**kept, 'a': '/VIN'})
    with pytest.raises(PlacementError, match='/DIV became /FB'):
        check(follows, arc, via, **{**kept, 'a': '/FB'})

    # a file spells a slash inside a name {slash}: the same net, however KiCad answers
    spelled = track.replace('/DIV', 'Net-(U1-PA0{slash}WKUP)')
    own = track_nets(parse(f'(kicad_pcb {spelled})'))
    check(spelled, nets=own, a='Net-(U1-PA0/WKUP)')
    check(spelled, nets=own, a='Net-(U1-PA0{slash}WKUP)')
    with pytest.raises(PlacementError, match='became /GND'):
        check(spelled, nets=own, a='/GND')


def test_ipc_net_renames():
    """A net is renamed when the schematic lost its name and all its pads have one new net. If
    they were split, the name is still used or a pad has no part, copper that follows a pad may
    be a short."""
    from kicad_harness.pcb._ipc.placement import renamed
    from kicad_harness.sexpr import parse

    def part(ref, *nets):
        pads = ' '.join(f'(pad "{i}" smd rect (at {i} 0) (size 0.5 0.5) (layers "F.Cu") '
                        f'(net "{net}"))' for i, net in enumerate(nets, 1))
        return (f'(footprint "l:R" (layer "F.Cu") (at 1 2) (property "Reference" "{ref}") '
                f'{pads})')
    tree = parse(f'(kicad_pcb {part("R1", "/DIV", "/GND")} {part("R2", "/DIV", "/VIN")})')
    pins = {('R1', '1'): '/FB', ('R1', '2'): '/GND', ('R2', '1'): '/FB', ('R2', '2'): '/VIN'}
    assert renamed(tree, pins) == {'/DIV': '/FB'}
    assert renamed(tree, {**pins, ('R2', '1'): '/OTHER'}) == {}
    assert renamed(tree, {**pins, ('C9', '1'): '/DIV'}) == {}
    assert renamed(tree, {k: net for k, net in pins.items() if k[0] == 'R1'}) == {}


def test_ipc_hook_removals_are_recorded(tmp_path):
    """The net check leaves out what a hook took off, by id: only that."""
    from types import SimpleNamespace

    from kipy.board_types import Net, Track

    from kicad_harness.pcb._ipc.board import Board
    from kicad_harness.pcb._shared.hooks import Board as HookBoard

    def track(uid, net):
        t = Track()
        t.id.value = uid
        t.net = Net(name=net)
        return t
    sent = []
    path = tmp_path / 'board.kicad_pcb'
    path.write_text('(kicad_pcb)')
    board = Board(SimpleNamespace(
        get_nets=lambda: [Net(name='/DIV'), Net(name='/GND')], get_enabled_layers=list,
        get_footprints=list, get_vias=list, get_zones=list,
        get_tracks=lambda: [track('a', '/DIV'), track('b', '/GND'), track('c', '/DIV')],
        remove_items=lambda items: sent.extend(i.id.value for i in items)), path)
    assert board.deleted == set()
    assert HookBoard(SimpleNamespace(board=board)).remove_tracks('/DIV') == 2
    assert board.deleted == {'a', 'c'} == set(sent)
    assert [t.m_Uuid.AsString() for t in board.tracks] == ['b']


def test_ipc_regroup():
    """The spec's groups take their parts out of the board's KiCad groups, and leave the rest
    of those groups and the groups that already fit alone."""
    from kicad_harness.pcb._ipc.placement import common, regroup
    from kicad_harness.pcb.build import PlacementError
    from kicad_harness.pcb.spec import Group
    from kicad_harness.sexpr import parse

    def group(uid, *members, lock=''):
        ids = ' '.join(f'"{m}"' for m in members)
        return f'(group "{uid}" (uuid "{uid}") {lock} (members {ids}))'

    def run(*groups, spec=(Group(name='LDO', members=['U1', 'C1']),)):
        parts = ' '.join(f'(footprint "l:X" (uuid "{r}") (property "Reference" "{r}"))'
                         for r in ('C1', 'C2', 'R1', 'U1'))
        areas = ' '.join(f'(zone (uuid "{i}") (name "{name}") (keepout (tracks allowed)))'
                         for i, name in (('area', f'U1 {common.THERMAL_AREA}'),
                                         ('mine', 'antenna')))
        tree = parse(f'(kicad_pcb {parts} {areas} {" ".join(groups)})')
        todo = regroup(tree, list(spec))
        assert [find(z, 'uuid')[1] for z in find_all(tree, 'zone')] == ['mine']
        assert len(find_all(tree, 'footprint')) == 4
        return [g.name for g in todo], {find(g, 'uuid')[1]: find(g, 'members')[1:]
                                        for g in find_all(tree, 'group')}

    assert run() == (['LDO'], {})
    assert run(group('g', 'U1', 'C1', 'C2', 'text', 'area')) == (['LDO'], {'g': ['C2', 'text']})
    assert run(group('g', 'U1', 'C1', 'text', 'area')) == ([], {'g': ['U1', 'C1', 'text']})
    assert run(group('g', 'C2', 'R1')) == (['LDO'], {'g': ['C2', 'R1']})
    # emptied groups go, and then the group that held only them
    assert run(group('g', 'U1', 'area'), group('h', 'C1'), group('all', 'g', 'h')) == (
        ['LDO'], {})
    assert run(group('g', 'U1'), group('all', 'g', 'C2')) == (['LDO'], {'all': ['C2']})
    assert run(group('g', 'U1', 'C1', 'C2'), spec=()) == ([], {'g': ['U1', 'C1', 'C2']})
    assert run(spec=[Group(name='none', members=[])]) == ([], {})

    lock = '(locked yes)'
    assert run(group('g', 'U1', 'C1', lock=lock)) == ([], {'g': ['U1', 'C1']})
    assert run(group('g', 'C2', 'R1', lock=lock))[0] == ['LDO']
    with pytest.raises(PlacementError, match='C1, U1: in a group locked in KiCad'):
        run(group('g', 'U1', 'C1', 'C2', lock=lock))
    with pytest.raises(PlacementError, match='^U1: in a group locked in KiCad'):
        run(group('g', 'U1'), group('all', 'g', lock=lock))


def test_ipc_join_changes_only_the_members(tmp_path):
    from kicad_harness.pcb._ipc.placement import join
    path = tmp_path / 'board.kicad_pcb'
    text = ('(kicad_pcb\n\t(group "LDO"\n\t\t(uuid "11-a")\n\t\t(locked yes)\n'
            '\t\t(members "u1" "c1")\n\t)\n'
            '\t(group "all"\n\t\t(uuid "22-b")\n\t\t(members "11-a" "r1")\n\t)\n)\n')
    path.write_text(text)
    join(path, {})
    assert path.read_text() == text
    join(path, {'area': '11-a'})
    joined = text.replace('(members "u1"', '(members "area" "u1"')
    assert path.read_text() == joined != text
    with pytest.raises(RuntimeError, match='33-c is missing'):
        join(path, {'area': '33-c'})
    assert path.read_text() == joined


def test_ipc_library_change_needs_refresh(tmp_path):
    """Pads that differ between the board and the library may have been edited on either side:
    the board's stay and the log says so, until the spec asks for the library's."""
    from kicad_harness.pcb._ipc.placement import seed
    from kicad_harness.pcb.build import PlacementError
    from kicad_harness.pcb.netlist import PinNets
    from kicad_harness.pcb.parts import node_pad_signature
    from kicad_harness.pcb.spec import Placement
    from kicad_harness.sexpr import parse

    def footprint(name, width, place=''):
        pads = ' '.join(f'(pad "{n}" smd rect (at {x} 0) (size {width} 1) '
                        f'(layers "F.Cu" "F.Mask"))' for n, x in ((1, -1), (2, 1)))
        return (f'(footprint "{name}" (layer "F.Cu") {place} '
                '(property "Reference" "C1" (at 0 0 0) (layer "F.SilkS")) '
                f'(property "Value" "1u" (at 0 0 0) (layer "F.Fab")) {pads})')
    library = tmp_path / 'demo.pretty' / 'C.kicad_mod'
    library.parent.mkdir()
    base = tmp_path / 'base.kicad_pcb'
    base.write_text('(kicad_pcb (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) '
                    + footprint('demo:C', 0.9, '(uuid "id") (at 10 10 90)') + ')')
    comps = dict(C1=dict(value='1u', footprint='demo:C', datasheet='', description='',
                         path='/a', props={}))
    pins = PinNets({('C1', '1'): '/VIN', ('C1', '2'): '/GND'})

    def run(**options):
        spec = Placement(project=str(tmp_path), onto=str(base), fixed={'C1': {}},
                         libraries={'demo': str(library.parent)}, **options)
        log = []
        text, added, _, swapped, *_ = seed(spec, str(base), comps, pins, log)
        fp, = find_all(parse(text), 'footprint')
        assert not added and find(fp, 'uuid')[1] == 'id'
        assert [find(p, 'net')[1] for p in find_all(fp, 'pad')] == ['/VIN', '/GND']
        return swapped, node_pad_signature(fp)[0][1], log

    library.write_text(footprint('C', 1.2))
    swapped, width, log = run()
    assert (swapped, width) == ([], 0.9)
    assert len(log) == 1 and log[0].startswith('WARNING: C1: the pads of demo:C differ')
    assert run(refresh=['C1']) == (
        ['C1'], 1.2, ['C1: footprint demo:C updated from the library (its pads changed there)'])
    library.write_text(footprint('C', 0.9))                  # nothing to refresh
    assert run() == run(refresh=['C1']) == ([], 0.9, [])
    library.unlink()
    assert run() == ([], 0.9, [])
    with pytest.raises(PlacementError, match="C1: to refresh, but .*C.kicad_mod doesn't exist"):
        run(refresh=['C1'])


def test_link_writes_the_sheet_path():
    """A footprint's sheetname is the path KiCad's Update PCB writes, nested sheets too."""
    from kicad_harness.pcb._ipc.library import link
    from kicad_harness.pcb.netlist import PinNets
    from kicad_harness.sexpr import find, parse
    comp = dict(value='1k', datasheet='', description='', path='/a/b/c', sheet='/Power/Buck/',
                props={'Sheetname': 'Buck', 'Sheetfile': 'buck.kicad_sch'})
    fp = parse('(footprint "R" (layer "F.Cu") (sheetname "Buck") (pad "1" smd rect))')
    link(fp, 'R1', comp, PinNets())
    assert find(fp, 'sheetname')[1] == '/Power/Buck/'
    assert find(fp, 'sheetfile')[1] == 'buck.kicad_sch'


def test_ipc_logs_what_the_schematic_changed(tmp_path):
    """Onto a board: the fields it takes and the parts it adds.  A new board logs neither."""
    from kicad_harness.pcb._ipc.placement import seed
    from kicad_harness.pcb.netlist import PinNets
    from kicad_harness.pcb.spec import Placement
    library = tmp_path / 'demo.pretty' / 'R.kicad_mod'
    library.parent.mkdir()
    library.write_text('(footprint "R" (layer "F.Cu") (property "Reference" "REF**" (at 0 0 0) '
                       '(layer "F.SilkS")) (property "Value" "R" (at 0 0 0) (layer "F.Fab")))')

    def comp(value, **props):
        return dict(value=value, footprint='demo:R', datasheet='', description='', path='/a',
                    props=props)

    def run(comps, base=None):
        place = dict(onto=str(base)) if base else dict(outline=dict(size=[10, 10]))
        spec = Placement(project=str(tmp_path), libraries={'demo': str(library.parent)}, **place)
        log = []
        return seed(spec, base, comps, PinNets({}), log)[0], log

    text, log = run(dict(R1=comp('10k', Rating='1/10 W')))
    assert log == []
    base = tmp_path / 'base.kicad_pcb'
    base.write_text(text)
    assert run(dict(R1=comp('10k', Rating='1/10 W')), base)[1] == []
    assert run(dict(R1=comp('22k', Rating='1/8 W', MPN='X'), R2=comp('1k')), base)[1] == [
        'R1: Value, Rating, MPN from the schematic', 'R2: added from the schematic']


@pytest.mark.kicad
def test_ipc_place_onto_swaps_footprints(demo, tmp_path):
    """A part whose Footprint field changed gets the new footprint where the old one stood
    (side, angle, lock and KiCad group too) or where the spec puts it.  Other parts and the
    copper stay, nets included; a swap that would change a net of the copper is refused and
    the board stays as it was."""
    from functools import partial

    from kicad_harness.pcb import build, copper
    from kicad_harness.pcb.routes import Copper
    from kicad_harness.sexpr import parse

    write = partial(write_spec, demo)

    def groups(tree):
        return [members for _, members in kicad_groups(tree).values()]

    def pad_nets(tree):
        return {(p.ref, p.num): p.net for p in Copper(tree).pads if p.num}

    def route(ctx, x=12.5):
        # /DIV runs clear of C1's pads, both the 0805's and those of the 1206 that replaces it
        ctx.draw.track([(x, 10), (x, 18)], '/DIV', 0.2)
        ctx.draw.via((5, 5), '/GND')
        ctx.draw.zone([(1, 1), (39, 1), (39, 24), (1, 24)], '/GND', 'B.Cu')

    refs = ['C1', 'C2', 'J1', 'R1', 'R2', 'U1']
    new = dict(U1='Package_TO_SOT_SMD:SOT-89-3', C1='Capacitor_SMD:C_1206_3216Metric',
               C2='Capacitor_SMD:C_1206_3216Metric', R2='Resistor_SMD:R_0805_2012Metric')
    base = tmp_path / 'base.kicad_pcb'
    build.build(write(
        'new.yaml', layers=2, outline=dict(size=[40, 25], corner=1.0),
        fixed=dict(J1=dict(at=[3, 10]), U1=dict(at=[18, 12]),
                   C1=dict(at=[10, 14.3], rot=180), C2=dict(at=[26, 12], rot=90, lock=True),
                   R1=dict(at=[26, 18]),
                   R2=dict(at=[26.123457, 20.500003], rot=37.5, side='bot')),
        groups=[dict(name='U1 LDO', ic='U1', members=refs)]), out=str(base))
    crossed = tmp_path / 'crossed.kicad_pcb'         # clear of the 0805, across a 1206 pad
    copper.route(write('route.yaml', onto=str(base)), out=str(crossed),
                 hook=lambda ctx: route(ctx, 11.9))
    copper.route(write('route.yaml', onto=str(base)), hook=route)
    saved = base.read_bytes()
    before = parse(base.read_text())
    old = footprints(before)
    assert old['R2'][3:5] == (37.5, 'B.Cu') and old['C2'][3:] == (90, 'F.Cu', True)
    assert groups(before) == [refs]

    set_footprints(demo, new)

    def place(onto, out, **fixed):
        return build.build(write('onto.yaml', onto=str(onto), fixed=fixed), out=str(out))

    out = tmp_path / 'swapped.kicad_pcb'
    spots = dict(U1=dict(at=[18, 8], rot=90), C1={}, R2={})         # C2 is locked: no need
    log = place(base, out, **spots).log
    for ref, fpid in new.items():
        assert f'{ref}: footprint {old[ref][0]} replaced by {fpid}' in log
    after = parse(out.read_text())
    now = footprints(after)
    assert now == {**old, **{r: (fpid, *old[r][1:]) for r, fpid in new.items()},
                   'U1': (new['U1'], 118, 58, 90, 'F.Cu', False)}
    assert groups(after) == [refs]
    assert pad_nets(after) == pad_nets(before)
    assert copper_items(after) == copper_items(before)
    assert Copper(after).filled
    assert base.read_bytes() == saved

    again = tmp_path / 'again.kicad_pcb'             # nothing left to swap: nothing changes
    assert not [line for line in place(out, again, **spots).log if 'replaced by' in line]
    tree = parse(again.read_text())
    assert footprints(tree) == now and groups(tree) == [refs]
    assert copper_items(tree) == copper_items(before)

    files = {p: p.read_bytes() for p in tmp_path.glob('crossed.*')}
    assert '/DIV' in {t.net for t in Copper(parse(crossed.read_text())).tracks}
    with pytest.raises(build.PlacementError, match='/DIV became /VIN'):
        place(crossed, crossed, **spots)             # in place: board and project files stay
    assert {p: p.read_bytes() for p in tmp_path.glob('crossed.*')} == files

    refused = tmp_path / 'refused.kicad_pcb'
    with pytest.raises(build.PlacementError, match='C2 is locked'):
        place(base, refused, **spots, C2=dict(at=[30, 12], rot=90))
    del spots['C1']                                  # a new package may not fit there
    with pytest.raises(build.PlacementError, match=r"\['C1'\].*name them in the spec"):
        place(base, refused, **spots)
    assert not refused.exists()


# Every part placed by hand, with room to the right of C2 for C1 to move to.
SPOTS = dict(J1=dict(at=[3, 10]), U1=dict(at=[18, 12]), C1=dict(at=[10, 14.3], rot=180),
             C2=dict(at=[26, 12]), R1=dict(at=[26, 18]), R2=dict(at=[26, 21], side='bot'))


@pytest.mark.kicad
def test_ipc_place_onto_checks_moved_parts(demo, tmp_path):
    """A part moved, turned or flipped on a routed board: clear of other copper all of it
    stays, nets included.  Onto copper of another net the run is refused and the files stay
    as they were, unless a hook takes that copper off."""
    from kicad_harness.pcb import build, copper
    from kicad_harness.pcb.routes import Copper
    from kicad_harness.sexpr import parse

    def route(ctx):
        # Two /DIV tracks on no pad: KiCad gives them the net of a pad that lands on them.
        ctx.draw.track([(33.25, 6), (33.25, 16)], '/DIV', 0.2)
        ctx.draw.track([(36.25, 6), (36.25, 16)], '/DIV', 0.2, 'B.Cu')
        ctx.draw.track(['J1.2', (6, 12.54)], '/DIV', 0.2)
        ctx.draw.via((5, 5), '/GND')
        ctx.draw.zone([(1, 1), (39, 1), (39, 24), (1, 24)], '/GND', 'B.Cu')

    (demo / 'gen' / 'hook.py').write_text(
        "def redraw(ctx):\n"
        "    assert ctx.board.remove_tracks('/DIV') == 3\n"
        "    ctx.draw.track(['J1.2', (6, 12.54)], '/DIV', 0.3)\n"
        "def fail(ctx):\n"
        "    ctx.board.remove_tracks('/DIV')\n"
        "    raise ValueError('stopped')\n")
    base, out = tmp_path / 'base.kicad_pcb', tmp_path / 'out.kicad_pcb'

    def place(target, hook=None, **c1):
        options = dict(post_build=f'hook.py:{hook}') if hook else {}
        build.build(write_spec(demo, 'onto.yaml', onto=str(base), fixed=dict(C1=c1), **options),
                    out=str(target))
        return parse(target.read_text())

    build.build(write_spec(demo, 'new.yaml', layers=2, fixed=SPOTS,
                           outline=dict(size=[40, 25], corner=1.0)), out=str(base))
    copper.route(write_spec(demo, 'route.yaml', onto=str(base)), hook=route)
    files = {p: p.read_bytes() for p in tmp_path.glob('base.*')}
    before = parse(base.read_text())

    # C1's pads stand 0.95 mm either side of it, along u unless it is turned.
    for move in (dict(at=[32, 11], rot=90), dict(at=[35.25, 11])):
        tree = place(out, **move)
        u, v = move['at']
        assert footprints(tree) == {**footprints(before), 'C1': (
            'Capacitor_SMD:C_0805_2012Metric', 100 + u, 50 + v, move.get('rot', 0), 'F.Cu',
            False)}
        assert copper_items(tree) == copper_items(before)
        assert Copper(tree).filled

    # The same two places, turned and flipped, in place.
    for move in (dict(at=[32, 11]), dict(at=[32, 11], rot=180),
                 dict(at=[35.25, 11], side='bot')):
        with pytest.raises(build.PlacementError,
                           match='C1 moved or added.*/DIV became /(VIN|GND)'):
            place(base, **move)
        assert {p: p.read_bytes() for p in tmp_path.glob('base.*')} == files

    with pytest.raises(ValueError, match='stopped'):
        place(base, hook='fail', at=[32, 11])
    assert {p: p.read_bytes() for p in tmp_path.glob('base.*')} == files

    cu = Copper(place(out, hook='redraw', at=[32, 11]))
    assert [(t.net, t.width) for t in cu.tracks] == [('/DIV', 0.3)]
    assert [v.net for v in cu.vias] == ['/GND']

    sch = demo / 'demo.kicad_sch'                    # a net renamed in the schematic
    sch.write_text(sch.read_text().replace('(label "DIV"', '(label "FB"'))
    cu = Copper(place(out, at=[32, 11], rot=90))
    assert [p.net for p in cu.pads_of('J1', '2')] == ['/FB']
    assert len(cu.tracks) == 3 and {t.net for t in cu.tracks} <= {'/DIV', '/FB'}
    assert {p: p.read_bytes() for p in tmp_path.glob('base.*')} == files


@pytest.mark.kicad
def test_ipc_place_onto_regroups(demo, tmp_path):
    """The spec's groups replace the board's for the parts they name.  A group that already
    fits stays the same group, with its name, and takes the via IC's redrawn thermal area."""
    from kicad_harness.pcb import build
    from kicad_harness.sexpr import parse

    def rename(path, name):
        text = path.read_text()
        assert text.count('(group ""') == 1
        path.write_text(text.replace('(group ""', f'(group "{name}"'))
        return parse(path.read_text())

    def place(onto, out):
        build.build(write_spec(
            demo, 'onto.yaml', onto=str(onto), fixed=dict(U1={}, C1={}, C2={}), via_ics=['U1'],
            groups=[dict(name='U1 LDO', ic='U1', members=['U1', 'C1', 'C2'])]), out=str(out))
        return parse(out.read_text())

    base, first, second = (tmp_path / f'{n}.kicad_pcb' for n in ('base', 'first', 'second'))
    build.build(write_spec(
        demo, 'new.yaml', layers=2, outline=dict(size=[40, 25], corner=1.0), fixed=SPOTS,
        groups=[dict(name='all', members=sorted(SPOTS))]), out=str(base))
    before = rename(base, 'mine')
    (old, (_, members)), = kicad_groups(before).items()
    assert members == sorted(SPOTS)

    tree = place(base, first)
    made = kicad_groups(tree)
    assert made.pop(old) == ('mine', ['J1', 'R1', 'R2'])
    assert list(made.values()) == [('', ['C1', 'C2', 'U1', 'other'])]
    assert footprints(tree) == footprints(before)

    tree = rename(first, 'LDO')
    again = place(first, second)
    assert kicad_groups(again) == kicad_groups(tree)
    assert len(find_all(again, 'zone')) == len(find_all(tree, 'zone')) == 1


@pytest.mark.kicad
def test_ipc_place_onto_refreshes_on_request(demo, tmp_path):
    """A footprint whose library file has other pads now: the board's copy stays, with a
    warning, unless the spec lists the part under `refresh`.  The new copy stands where the
    old one stood, in its KiCad group."""
    from kicad_harness.pcb import build
    from kicad_harness.pcb.parts import stock_footprints
    from kicad_harness.pcb.routes import Copper
    from kicad_harness.sexpr import dump, parse

    stock = Path(stock_footprints()) / 'Capacitor_SMD.pretty' / 'C_0805_2012Metric.kicad_mod'

    def library(grow):
        fp = parse(stock.read_text())
        fp[1] = 'C'
        for pad in find_all(fp, 'pad'):
            find(pad, 'size')[1] += grow
        (demo / 'library' / 'demo.pretty' / 'C.kicad_mod').write_text(dump(fp))

    def place(onto, out, fixed=('C1', 'C2'), **options):
        log = build.build(write_spec(demo, 'onto.yaml', onto=str(onto),
                                     fixed={r: {} for r in fixed}, **options), out=str(out)).log
        return parse(out.read_text()), log

    def pads(tree):
        return {(p.ref, p.num): (round(p.size[0], 4), p.net) for p in Copper(tree).pads
                if p.ref in ('C1', 'C2')}

    library(0)
    set_footprints(demo, dict(C1='demo:C', C2='demo:C'))
    base, out, again = (tmp_path / f'{n}.kicad_pcb' for n in ('base', 'out', 'again'))
    build.build(write_spec(
        demo, 'new.yaml', layers=2, outline=dict(size=[40, 25], corner=1.0), fixed=SPOTS,
        groups=[dict(name='all', members=sorted(SPOTS))]), out=str(base))
    before = parse(base.read_text())
    old = pads(before)
    assert not [x for x in place(base, out)[1] if 'the pads of' in x]

    library(0.1)
    tree, log = place(base, out)
    assert pads(tree) == old
    assert [x for x in log if x.startswith('WARNING: C1, C2: the pads of demo:C differ')]

    tree, log = place(base, out, refresh=['C1'])
    assert 'C1: footprint demo:C updated from the library (its pads changed there)' in log
    assert pads(tree) == {(ref, num): (round(w + 0.1 * (ref == 'C1'), 4), net)
                          for (ref, num), (w, net) in old.items()}
    assert footprints(tree) == footprints(before)
    assert kicad_groups(tree) == kicad_groups(before)

    after, log = place(out, again, refresh=['C1'])           # it has the library's pads now
    assert pads(after) == pads(tree) and not [x for x in log if 'updated from' in x]

    again.unlink()
    with pytest.raises(build.PlacementError, match=r"\['C1'\].*name them in the spec"):
        place(base, again, fixed=['C2'], refresh=['C1'])
    with pytest.raises(build.PlacementError, match=r"to refresh but no footprint: \['C9'\]"):
        place(base, again, refresh=['C9'])
    assert not again.exists()


@pytest.mark.kicad
def test_ipc_board_is_complete(demo, tmp_path, capsys, session):
    """A placed board has all of a KiCad board's layers, the spec's texts, the schematic's
    nets and its custom rules, and the checks and the fab files read it."""
    from shapely.geometry import box

    from kicad_harness.pcb._ipc.drawing import Drawer
    from kicad_harness.rules.board import board_pads
    from kicad_harness.rules.placement import board_parts
    from kicad_harness.sexpr import parse

    made_board = tmp_path / 'made.kicad_pcb'
    path = full_spec(demo, made_board)

    def command(*args, ok=(0,)):
        assert cli.main([*map(str, args), '--json']) in ok
        return json.loads(capsys.readouterr().out)

    assert generate(['place', path, '--out', made_board]) == 0
    capsys.readouterr()
    tree = parse(made_board.read_text())
    layers = {x[1] for x in find(tree, 'layers')[1:]}
    assert {x for x in layers if x.endswith('.Cu')} == {'F.Cu', 'B.Cu'}
    assert {'Edge.Cuts', 'Margin', 'Cmts.User', *(
        f'{side}.{x}' for side in 'FB'
        for x in ('Adhes', 'Paste', 'SilkS', 'Mask', 'CrtYd', 'Fab'))} <= layers
    texts = {x[1]: find(x, 'layer')[1] for x in find_all(tree, 'gr_text')}
    assert set(texts) == {'demo board', 'demo rev A', 'label area'}
    assert (texts['demo board'], texts['demo rev A']) == ('Cmts.User', 'F.SilkS')

    parts = board_parts(tree)                    # the board's corner is at (100, 50)
    assert {r: p.side for r, p in parts.items()} == SIDES
    assert [(p.x, p.y, p.rot % 360) for p in (parts['J1'], parts['U1'])] == [
        (103, 60, 0), (118, 62, 0)]
    for ref, p in parts.items():
        assert box(100, 50, 140, 75).contains(p.courtyard), ref
        if p.side == 'top':                      # clear of the spec's reserved label area
            assert p.courtyard.intersection(box(130, 68, 139, 74)).area < 1e-6, ref
    pads = board_pads(tree)
    assert {r: {n: net for n, net, _ in ps} for r, ps in pads.items()} == PIN_NETS
    assert {n: (round(g.centroid.x, 3), round(g.centroid.y, 3)) for n, _, g in pads['J1']} == {
        '1': (103, 60), '2': (103, 62.54), '3': (103, 65.08)}
    found = library_drc(made_board)
    assert not {'courtyards_overlap', 'shorting_items', 'clearance'} & set(found), found

    # 3 mm tracks are wider than every pad here, so each net needs a neck-down
    rules = made_board.with_suffix('.kicad_dru').read_text()
    assert 'kicad-harness neck-downs' in rules and rules.endswith(OWN_RULE)
    assert {re.match(r'\(rule "neck (\S+) at ', x)[1] for x in neck_rules(made_board)} == {
        net for nets in PIN_NETS.values() for net in nets.values()}

    board = demo / 'demo.kicad_pcb'
    board.write_bytes(made_board.read_bytes())
    report = command('check', demo, '--stage', 'placement', ok=(0, 1))
    assert not any('JSONDecodeError' in str(f) for f in report['findings'])
    command('pcb', 'fab', demo, '--no-assembly', '--force', '--no-preview', ok=(0, 1))
    made = {p.name.split('-')[-1] for p in (demo / 'fab' / 'gerbers').iterdir()}
    assert {'F_Mask.gts', 'F_Paste.gtp', 'F_Silkscreen.gto'} <= made
    manifest = json.loads(next((demo / 'fab').glob('*-manifest.json')).read_text())
    assert manifest['kicad'] == '.'.join(map(str, tools.kicad_version()))

    copper_only = tmp_path / 'bare.kicad_pcb'
    copper_only.write_text('(kicad_pcb (version 20260206) (generator "t") (paper "A4") '
                           '(layers (0 "F.Cu" signal) (2 "B.Cu" signal)))')
    with pytest.raises(RuntimeError, match='rejected a BoardText on F.SilkS'):
        Drawer(session.LoadBoard(copper_only)).text('lost', 1, 1, 'F.SilkS')
