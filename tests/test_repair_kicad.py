"""ctx.pcb.move() and repair() with KiCad 11: `kh edit` run to the end, and the saved board judged
by KiCad's DRC with its zones filled again.  tests/test_repair.py has the cases in detail."""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest
from boards import field, library_drc, part, read_board
from conftest import files
from test_edit_kicad import KILLED, opened, user_moves
from test_repair import (
    ENDS,
    J1,
    LINES,
    NEAR,
    PRO,
    REST,
    SHUT,
    area,
    board,
    chip,
    rect,
    seg,
    xy,
)
from test_sync_kicad import CAPACITOR, copper, in_step

from kicad_harness import generation, rules, tools, transaction, workspace
from kicad_harness.cli import main
from kicad_harness.harness import gates
from kicad_harness.pcb import ipc
from kicad_harness.project import load_project
from kicad_harness.rules import checks
from kicad_harness.sexpr import exact, find, find_all, footprint_at, parse

pytestmark = pytest.mark.kicad


@pytest.fixture
def kh(capsys, monkeypatch):
    """`kh edit` of a project with a program: (exit code, its JSON)."""
    def run(root, program):
        monkeypatch.setattr(sys, 'stdin', io.StringIO(program))
        code = main(['edit', str(root), '--script', '-', '--json'])
        return code, json.loads(capsys.readouterr().out)
    return run


def applied(code, r):
    """The edit is in the project; else all that the command said, but for the changes."""
    said = {k: v for k, v in r.items() if k not in ('changes', 'documents', 'sync')}
    assert (code, r.get('status')) == (0, 'applied'), json.dumps(said, ensure_ascii=False)


def clean(root):
    """The DRC of a saved board, its fills as saved and made anew: no error, nothing open."""
    c = checks.Context(load_project(root))
    for report in (c.drc, c.drc_filled):
        assert not [v for v in report['violations'] if v['severity'] == 'error'], report
        assert report['unconnected_items'] == []


def kept(old, new, *but):
    """All the copper that was there, but for these UUIDs, is there to the last digit."""
    return {u: x for u, x in old.items() if u not in but} == {
        u: new.get(u) for u in old if u not in but}


# ------------------------------------------------------------------ a real, routed project
@pytest.fixture
def root(routed_project, tmp_path):
    return shutil.copytree(routed_project, tmp_path / 'home' / 'demo')


def test_the_added_capacitor_is_placed_and_routed(root, kh):
    """tests/test_sync_kicad.py makes the repair by hand; here no place or track is named."""
    old, was = copper(root), read_board(root / 'demo.kicad_pcb')
    code, r = kh(root, CAPACITOR + '    assert ctx.pcb.repair().done\n')
    applied(code, r)
    done, now = r['repair']['repairs'][0], copper(root)
    assert done['nets'] == ['/GND', '/VIN'] and not done['neighbors'] and done['refilled']
    assert kept(old, now) and 0 < len(now) - len(old) < 6             # nothing there is touched
    assert {e['type'] for e in done['edited']} <= {'footprint', 'segment', 'via'}
    assert {find(now[u], 'net')[1] for u in now.keys() - old.keys()} == {'/VIN'}   # GND: the pour
    board_ = read_board(root / 'demo.kicad_pcb')
    for ref in ('J1', 'U1', 'C1', 'C2', 'R1', 'R2'):
        assert part(board_, ref) == part(was, ref)
    assert in_step(root) == []
    assert not library_drc(root / 'demo.kicad_pcb')['lib_footprint_mismatch']
    clean(root)


def test_a_routed_connector_moved_by_5_mm(root, kh):
    """J1's three nets: a power track, a signal on the back, and its pin in the ground pours."""
    old = copper(root)
    code, r = kh(root, "def edit(ctx):\n    ctx.pcb.move('J1', dy_mm=-5)\n    ctx.pcb.repair()\n")
    applied(code, r)
    done, now = r['repair']['repairs'][0], copper(root)
    assert done['nets'] == ['/DIV', '/GND', '/VIN'] and not done['neighbors']
    assert len(done['attempts']) == 1 and done['extent']['margin_mm'] == 5
    changed = {e['uuid'] for e in done['edited'] if e['op'] != 'add'}
    assert kept(old, now, *changed) and len(changed & old.keys()) <= 2
    assert {find(now[u], 'net')[1] for u in now.keys() - old.keys()} == {'/DIV', '/VIN'}
    assert {find(now[u], 'width')[1] for u in now.keys() - old.keys()
            if find(now[u], 'net')[1] == '/VIN'} == {0.4}              # as wide as it was
    assert footprint_at(part(read_board(root / 'demo.kicad_pcb'), 'J1'))[1:3] == [103, 55]
    assert in_step(root) == []
    clean(root)


# ------------------------------------------------------------------ one project, edit after edit
ADD = CAPACITOR + '    assert ctx.pcb.repair().done\n'
MOVE = "def edit(ctx):\n    ctx.pcb.move('J1', dy_mm=-5)\n    assert ctx.pcb.repair().done\n"
KICADS = ('*.lck', '*.kicad_prl', '*-backups', 'fp-info-cache')
OTHERS = ('U1', 'C1', 'C2', 'R1', 'R2')


def edited_by_hand(root, monkeypatch):
    """What a user does between two edits: a text and a reference on the board, saved by KiCad,
    and the title of the sheet.  Returns the check that all of it is there."""
    pro = (root / 'demo.kicad_pro').read_bytes()
    with opened(root, monkeypatch) as (api, _):
        text, = [t for t in api.get_text() if getattr(t, 'value', '') == 'demo rev A']
        text.value = 'by hand'
        api.update_items([text])
        user_moves(api, 'U1', 500000)
        api.save()
    # the editor's project file has the root sheet; a server without the schematic drops it
    (root / 'demo.kicad_pro').write_bytes(pro)
    sheet = root / 'demo.kicad_sch'
    assert sheet.read_text().count('(title "Build demo")') == 1
    sheet.write_text(sheet.read_text().replace('(title "Build demo")', '(title "By hand")'))
    at = field(part(read_board(root / 'demo.kicad_pcb'), 'U1'), 'Reference')

    def there(root):
        board_ = read_board(root / 'demo.kicad_pcb')
        return ([t[1] for t in find_all(board_, 'gr_text')] == ['by hand']
                and field(part(board_, 'U1'), 'Reference') == at
                and '(title "By hand")' in (root / 'demo.kicad_sch').read_text())
    assert there(root)
    return there


def test_the_life_of_a_project(root, tmp_path, kh, capsys, monkeypatch):
    """Generated, edited by hand, checked out elsewhere with nothing but its own files, given a
    capacitor, its connector moved: each step keeps what the ones before it did, and in the end
    board and schematic agree, in the files and as KiCad opens them."""
    there = edited_by_hand(root, monkeypatch)
    home = shutil.copytree(root, tmp_path / 'checkout' / 'demo', ignore=shutil.ignore_patterns(
        *KICADS, '.*'))
    shutil.rmtree(root.parent)                      # and all that a build or KiCad kept there
    names, pcb = files(home).keys(), home / 'demo.kicad_pcb'
    first, was = copper(home), read_board(pcb)

    code, r = kh(home, ADD)
    applied(code, r)
    second = copper(home)
    assert r['repair']['repairs'][0]['nets'] == ['/GND', '/VIN'] and kept(first, second)
    assert all(part(read_board(pcb), ref) == part(was, ref) for ref in (*OTHERS, 'J1'))
    added = part(read_board(pcb), 'C3')

    code, r = kh(home, MOVE)
    applied(code, r)
    changed = {e['uuid'] for e in r['repair']['repairs'][0]['edited'] if e['op'] != 'add'}
    now, third = read_board(pcb), copper(home)
    assert kept(second, third, *changed) and part(now, 'C3') == added
    assert all(part(now, ref) == part(was, ref) for ref in OTHERS)
    x, y = footprint_at(part(was, 'J1'))[1:3]
    assert footprint_at(part(now, 'J1'))[1:3] == [x, y - 5]

    before = files(home)
    code = main(['pcb', 'sync', str(home), '--json'])
    r = json.loads(capsys.readouterr().out)
    assert (code, r['status'], r['changes']) == (0, 'unchanged', [])
    assert not any(r['sync']['handoff'][k] for k in ('place', 'open', 'shorts', 'loose'))
    assert files(home) == before and before.keys() == names
    assert os.listdir(home.parent) == ['demo'] and there(home)

    # the bends that the move left are work of the routing stage; without them the board is as
    # good as a new one
    applied(main(['pcb', 'straighten', str(home), '--json']), json.loads(capsys.readouterr().out))
    now, third = read_board(pcb), copper(home)

    # opened and saved again by KiCad, it is the same board, and the checks find the same
    pcb.write_text(ipc.native_text(pcb, tools.kicad_command()))
    again = read_board(pcb)
    assert copper(home) == third and there(home) and in_step(home) == []
    for ref in (*OTHERS, 'J1', 'C3'):
        assert footprint_at(part(again, ref)) == footprint_at(part(now, ref))
        assert find(part(again, ref), 'path') == find(part(now, ref), 'path')
    ctx = checks.Context(load_project(home), list(generation.FINAL))    # as strict as for a new one
    report = rules.check(ctx=ctx, stages=list(generation.FINAL))
    assert gates.shortfalls(checks.evidence(ctx), report) == []


NATIVE = {'.kicad_pro', '.kicad_sch', '.kicad_pcb', '.kicad_dru', '.kicad_sym', '.kicad_mod',
          '.step'}


def test_what_a_released_project_holds(root, tmp_path, cache, kh, capsys, monkeypatch):
    """After a build, an edit and the stage commands a project is native files and one TOML, with
    no trace of where they ran.  On another machine it passes the same checks, and nothing that
    was recorded on this one counts there."""
    def run(*argv):
        code = main([*argv, '--json'])
        return code, json.loads(capsys.readouterr().out)

    def summary(report):
        return sorted((f['rule'], f['severity'], f['message']) for f in report['findings'])

    def ours(folder):
        return {f: data for f, data in files(folder).items()
                if not any(Path(f).match(p) for p in KICADS)}
    applied(*kh(root, MOVE))
    applied(*run('pcb', 'straighten', str(root)))
    published = ours(root)
    assert run('confirm', 'S4', str(root), '--how', 'worst case: p.4')[0] == 0
    code, here = run('check', str(root), '--through', 'routing')
    assert code == 0, summary(here)
    run('review', str(root), '--through', 'routing')
    assert files(cache) and ours(root) == published             # the records are in the cache

    assert {f for f in published if Path(f).suffix not in NATIVE} == {
        'kicad-harness.toml', 'fp-lib-table', 'sym-lib-table'}
    for token in (workspace.PREFIX, transaction.PREFIX):
        assert generation.unportable(str(root), token) == []
    places = [str(p).encode() for p in (root, tmp_path, cache, Path(tempfile.gettempdir()))]
    assert [(f, p) for f, data in published.items() for p in places if p in data] == []

    there = shutil.copytree(root, tmp_path / 'another machine' / 'demo',
                            ignore=shutil.ignore_patterns(*KICADS))
    shutil.rmtree(root.parent)
    shutil.rmtree(cache)
    monkeypatch.setenv('KICAD_HARNESS_CACHE', str(tmp_path / 'its cache'))
    code, again = run('check', str(there), '--through', 'routing')
    assert code == 0 and summary(again) == summary(here)
    code, status = run('status', str(there))
    assert status['stage'] == 'process' and 'worst case' not in json.dumps(status)
    assert ours(there) == published


def test_killed_while_an_added_part_is_written(root, kh, monkeypatch):
    """The sheet has the capacitor and the board does not: the next edit takes the sheet back,
    keeps what the user did before, and makes its own change."""
    there = edited_by_hand(root, monkeypatch)
    for f in root.glob('*.lck'):
        f.unlink()                                  # of the KiCad that the test killed
    before = files(root)
    p = subprocess.run([sys.executable, '-c', KILLED, str(root)], input=ADD, text=True,
                       capture_output=True)
    assert p.returncode == -signal.SIGKILL, p.stderr
    half = files(root)
    assert [f for f in before if half.get(f) != before[f]] == ['demo.kicad_sch']
    code, r = kh(root, 'def edit(ctx): pass\n')
    assert (code, r['status']) == (0, 'unchanged') and 'took back' in r['recovery']['notes'][0]
    assert files(root) == before and os.listdir(root.parent) == ['demo']
    applied(*kh(root, ADD))
    assert there(root) and in_step(root) == []
    clean(root)


# ------------------------------------------------------------------ boards for one case each
WALL = area('w', rect(6, 17.2, 14, 17.5))
LOCKED = [x.replace('(net "/B") ', '(net "/B") (locked yes)') if '"b1"' in x else x for x in REST]
POURS = [f'(zone (net "{net}") (layer "{layer}") (uuid "{uuid}") (hatch edge 0.5) (priority {p}) '
         f'(connect_pads (clearance 0.25)) (min_thickness 0.25) (fill yes (thermal_gap 0.3) '
         f'(thermal_bridge_width 0.4)) (polygon (pts {xy(points)})))'
         for net, layer, uuid, p, points in (
             ('GND', 'F.Cu', 'gf', 0, rect(1, 1, 39, 29)),
             ('GND', 'B.Cu', 'gb', 0, rect(1, 1, 39, 29)),
             ('/PWR', 'F.Cu', 'pf', 1, rect(5, 17.2, 14, 17.9)),
             ('/PWR', 'B.Cu', 'pb', 1, rect(5, 17.2, 14, 17.9)))]
CASES = {
    # name: (items, (part, dx, dy), nets that may change, UUIDs that stay)
    'detour': ([J1, *REST, WALL], ('J1', 0, 5), {'/A', '/B'}, {'a1', 'a2', 'w'}),
    'neighbour': ([J1, *REST, *SHUT, *NEAR, seg('nn', '/N', (4, 18), (35, 18))], ('J1', 0, 5),
                  {'/A', '/B', '/N'}, {'a1', 'a2', 'b1'}),
    'locked': ([J1, *LOCKED], ('J1', 5, 5), {'/A', '/B'}, {'b1', 'a2'}),
    'pair': ([*ENDS, *LINES], ('J1', 2, 4), {'/DP', '/DN'}, {'p2', 'n2'}),
    'pour': ([J1, *REST, *POURS, chip('c1', 'C1', (33, 8), ('/PWR', 'GND')),
              chip('c2', 'C2', (33, 22), ('', 'GND'))], ('J1', 0, 5), {'/A', '/B'},
             {'gf', 'gb', 'pf', 'pb', 'a1', 'a2'})}


def settled(folder, items):
    """A project with this board as KiCad saves it: UUIDs in their full form, and footprints that
    name no library, as KiCad reports one that it does not know anew wherever a part goes."""
    folder.mkdir(parents=True)
    text, ids = board(*items).replace('"l:R"', '"R"'), {}
    for i, name in enumerate(sorted({x.split('"')[1] for x in text.split('(uuid ')[1:]},
                                    key=lambda x: (-len(x), x))):
        ids[name] = f'0d7c2a50-0000-4000-8000-{i:012x}'
        text = text.replace(f'(uuid "{name}")', f'(uuid "{ids[name]}")')
    pcb = folder / 'demo.kicad_pcb'
    pcb.write_text(text)
    pcb.with_suffix('.kicad_pro').write_text(json.dumps(PRO))
    (folder / 'kicad-harness.toml').write_text('[project]\nname = "demo"\nschema_version = 1\n')
    pcb.write_text(ipc.native_text(pcb, tools.kicad_command(), refill='(zone' in text))
    return ids


@pytest.mark.parametrize('case', CASES)
def test_the_saved_board_in_kicad(tmp_path, kh, case):
    items, move, nets, still = CASES[case]
    root = tmp_path / 'home' / 'demo'
    ids = settled(root, items)
    old = copper(root)
    code, r = kh(root, f'def edit(ctx):\n    ctx.pcb.move{move}\n    ctx.pcb.repair()\n')
    applied(code, r)
    done, now = r['repair']['repairs'][0], copper(root)
    changed = {u for u in old if old[u] != now.get(u)}
    assert {find(x, 'net')[1] for u in changed for x in [old[u]]} <= nets
    assert not {ids[u] for u in still} & changed
    assert {find(now[u], 'net')[1] for u in now.keys() - old.keys()} <= nets
    assert changed | (now.keys() - old.keys()) <= {e['uuid'] for e in done['edited']}
    if case == 'pair':
        assert done['skew'][0]['after_mm'] <= done['skew'][0]['limit_mm']
    if case == 'neighbour':
        assert done['neighbors'] == ['/N'] and ids['nn'] in now
    clean(root)


def test_disposable_trials(root, capsys):
    from boards import edit_board

    from kicad_harness import harness
    from kicad_harness.harness import state

    with edit_board(root / 'demo.kicad_pcb') as board_:
        part(board_, 'U1').append(parse('(locked yes)'))
    p = load_project(root)
    harness.confirm(p, 'R2', 'Fixture confirmation for original routing')
    folder = Path(state.folder(p))
    original, records = files(root), files(folder)
    plan = root.parent / 'moves.json'
    plan.write_text(json.dumps([
        dict(name='up', moves=[dict(ref='J1', dy_mm=-5)]),
        dict(name='local', moves=[dict(ref='J1', dy_mm=-5)], repair={'max_neighbor_nets': 0}),
        dict(name='locked', moves=[dict(ref='U1', dx_mm=1)]),
        dict(name='disconnect', moves=[dict(ref='J1', dy_mm=-5)], repair=False)]))
    code = main(['trials', str(root), '--candidates', str(plan), '--json'])
    result = json.loads(capsys.readouterr().out)
    up, local, locked, broken = result['candidates']
    assert code == 1 and up['accepted'] and local['accepted'], [
        (r['status'], r['blockers']) for r in result['candidates']]
    assert up['metrics']['length_mm'] > 0 and 'vias' in result['base']
    assert not locked['accepted'] and 'locked' in str(locked['blockers'])
    assert not broken['accepted'] and broken['blockers']
    assert files(root) == original and files(folder) == records


def test_straighten_to_the_end(root, capsys):
    """`kh pcb straighten` of a routed project whose track got a bump: previewed, written, checked
    by KiCad with the zones filled again, and nothing left to do."""
    pcb = next(root.glob('*.kicad_pcb'))
    tree = parse(pcb.read_text())
    track = max((x for x in find_all(tree, 'segment') if find(x, 'layer')[1] == 'F.Cu'
                 and find(x, 'start')[2] == find(x, 'end')[2]),
                key=lambda x: abs(find(x, 'end')[1] - find(x, 'start')[1]))
    (x0, y), x1 = find(track, 'start')[1:3], find(track, 'end')[1]
    net, width, way = find(track, 'net')[1], find(track, 'width')[1], 1 if x1 > x0 else -1
    mid, d = (x0 + x1) / 2, 0.25
    points = [(x0, y), (mid - 2 * d * way, y), (mid - d * way, y - d), (mid + d * way, y - d),
              (mid + 2 * d * way, y), (x1, y)]
    tree.remove(track)
    tree += [parse(seg(str(uuid4()), net, a, b, width=width)) for a, b in zip(points, points[1:])]
    pcb.write_text(exact(tree))
    pcb.write_text(ipc.native_text(pcb, tools.kicad_command()))
    bumped = pcb.read_text()
    code = main(['pcb', 'straighten', str(root), '--dry-run', '--json'])
    seen = json.loads(capsys.readouterr().out)
    assert (code, seen['status']) == (0, 'preview'), seen['blockers']
    assert pcb.read_text() == bumped
    assert [(x['net'], len(x['was']), len(x['now'])) for x in seen['repair']['straightened']] == [
        (net, 6, 2)]
    applied(main(['pcb', 'straighten', str(root), '--json']), json.loads(capsys.readouterr().out))
    assert checks.track_shapes(checks.Context(load_project(root))) == []
    assert main(['pcb', 'straighten', str(root), '--json']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'unchanged'
