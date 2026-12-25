"""The harness core: state, confirmations, waivers, questions and stage gates (no KiCad:
the automated checks are stubbed)."""
import json
import os

import pytest

from kicad_harness import harness, project, rules
from kicad_harness.harness import gates, inputs
from kicad_harness.harness.state import State


def make(tmp_path, name='b'):
    root = tmp_path / name
    project.init(root, name)
    return root


def fake_check(findings=(), missing=None):
    """A rules.check stand-in: findings [(rule, severity, message[, unfinished])], missing
    {rule: (why, needs)}; confirm-rules from the catalogue."""
    stage_of = {r.id: r.stage for r in rules.catalogue()}

    def check(p, stage=None, stages=None):
        stages = [stage] if stage else list(stages or rules.STAGES)
        rep = rules.Report(str(p.root), stages)
        rep.findings = [rules.Finding(f[0], f[1], f[2], unfinished=bool(f[3:] and f[3]))
                        for f in findings if stage_of[f[0]] in stages]
        rep.ran = list(dict.fromkeys(f.rule for f in rep.findings))
        for r, (why, needs) in (missing or {}).items():
            if stage_of[r] in stages:
                rep.skipped.append((r, why))
                rep.missing[r] = needs
        rep.confirm = [r for r in rules.catalogue() if r.stage in stages and r.confirm]
        return rep
    return check


def confirm_all(root, stage):
    for r in rules.catalogue(stage):
        if r.confirm:
            harness.confirm(root, r.id, how=f'checked {r.id} against the datasheet p.3')


def test_state_is_written_when_something_is_recorded(tmp_path, cache):
    root = make(tmp_path)
    st = State.load(root)
    assert not st.exists and st.stage == 'process' and not st.data['history']
    st.stage = 'schematic'
    st.save()
    data = json.load(open(st.path))
    assert st.path.startswith(str(cache)) and data['stage'] == 'schematic'
    assert data['project'] == os.path.realpath(root / 'b.kicad_pro')
    with pytest.raises(ValueError):
        st.stage = 'nope'


def test_state_rejects_broken_file(tmp_path):
    root = make(tmp_path)
    path = State.load(root).save()
    with open(path, 'w') as f:
        f.write('{oops')
    with pytest.raises(ValueError, match='not valid JSON'):
        State.load(root)


def test_confirm_checks_its_input(tmp_path):
    root = make(tmp_path)
    with pytest.raises(KeyError):
        harness.confirm(root, 'Z9', how='long enough evidence text')
    for rid in ('S3', 'P2'):                         # auto-only, guidance
        with pytest.raises(ValueError, match='nothing to confirm'):
            harness.confirm(root, rid, how='long enough evidence text')
    with pytest.raises(ValueError, match='too short'):
        harness.confirm(root, 'S4', how='ok')
    r = harness.confirm(root, 's4', how='R3 with the 24 V rail shorted: 0.4 W in 0805, p.4')
    assert r['rule'] == 'S4' and r['stage'] == 'schematic' and r['inputs']
    assert State.load(root).data['history'][-1]['event'] == 'confirm'


def test_confirmation_goes_stale(tmp_path):
    root = make(tmp_path)
    harness.confirm(root, 'S4', how='worst-case calculations in the Notes, p.4')
    row = lambda: next(s for s in harness.status(root)['stages'] if s['stage'] == 'schematic')
    assert 'S4' in row()['confirm']['confirmed']
    (root / 'b.kicad_sch').write_text((root / 'b.kicad_sch').read_text() + '\n')
    assert 'S4' in row()['confirm']['stale']
    assert 'stale S4' in harness.status_text(harness.status(root))
    harness.confirm(root, 'S4', how='calculations read again after the edit')
    assert 'S4' in row()['confirm']['confirmed']


BOARD = '''(kicad_pcb (version 20241229) (generator "pcbnew")
  (setup (pad_to_mask_clearance 0))
  (footprint "Lib:R" (layer "F.Cu") (at {x} 20)
    (property "Reference" "R1" (at 0 0 0) (layer "F.SilkS")))
  (gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts") (width 0.1))
  (segment (start 10 20) (end {end} 20) (width 0.25) (layer "F.Cu") (net 1))
)
'''


def test_board_split_placement_and_routing(tmp_path):
    root = make(tmp_path)
    p = project.load(root)
    board = root / 'b.kicad_pcb'

    def hashes(x, end):
        board.write_text(BOARD.format(x=x, end=end))
        return inputs.compute(p, 'placement'), inputs.compute(p, 'routing')
    pl, rt = hashes(10, 30)
    pl2, rt2 = hashes(10, 35)               # a track moved: placement unchanged
    assert pl2 == pl and rt2 != rt
    pl3, rt3 = hashes(12, 35)               # a part moved
    assert pl3 != pl and rt3 != rt2  # the pad endpoints changed too


def test_silkscreen_leaves_the_routing_confirmed(tmp_path):
    """Where a reference stands and what the silkscreen shows is no evidence of R2; a value,
    a pad and copper drawn in a footprint are."""
    root = make(tmp_path)
    p, board = project.load(root), root / 'b.kicad_pcb'
    text = BOARD.format(x=10, end=30).replace('(property "Reference" "R1"', """
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1))
    (fp_line (start 0 0) (end 2 0) (layer "F.SilkS"))
    (fp_line (start 0 1) (end 3 1) (layer "F.Cu"))
    (property "Value" "10k" (at 0 1 0) (layer "F.Fab"))
    (property "Reference" "R1\"""")

    def routing(old='', new=''):
        assert old in text
        board.write_text(text.replace(old, new) if old else text)
        return inputs.compute(p, 'routing')
    first = routing()
    assert routing('(at 0 0 0) (layer "F.SilkS")', '(at 0.1 -1 0) (layer "F.SilkS")') == first
    assert routing('(end 2 0)', '(end 2.5 0)') == first
    for old, new in (('"10k"', '"12k"'), ('(size 1 1)', '(size 1 1.2)'), ('(end 3 1)', '(end 4 1)'),
                     ('(end 30 20)', '(end 31 20)')):
        assert routing(old, new) != first, old


def test_a_schematic_is_its_parts_nets_and_notes(tmp_path, monkeypatch):
    """Moving things on a sheet leaves S4 confirmed; another value, net or note doesn't.
    Without a netlist the files themselves tell."""
    root = make(tmp_path)
    p, sch = project.load(root), root / 'b.kicad_sch'
    said = {'nets': {'VIN': [('R1', '1', ''), ('C1', '1', '')]}, 'parts': {'R1': {'value': '10k'}}}
    monkeypatch.setattr(inputs, 'netlist', lambda p: (said['nets'], said['parts']))

    def schematic(note='EN on at 9 V', at='10 10'):
        sch.write_text(f'(kicad_sch (version 20250114) (text "{note}" (at {at} 0)))')
        return inputs.compute(p, 'schematic')
    first = schematic()
    assert schematic(at='20 30') == first
    assert schematic('EN on at 7 V') != first
    said['nets'] = {'VIN': [('C1', '1', ''), ('R1', '1', '')]}          # in another order
    assert schematic() == first
    said['nets'] = {'VIN': [('R1', '1', '')]}
    assert schematic() != first
    said.update(nets={'VIN': [('R1', '1', ''), ('C1', '1', '')]}, parts={'R1': {'value': '12k'}})
    assert schematic() != first
    monkeypatch.setattr(inputs, 'netlist', lambda p: None)
    assert schematic() != schematic(at='20 30')


def test_new_settings_leave_older_records(tmp_path):
    """bottom and thermal_vias_filled came after some records: unused, they change none."""
    root = make(tmp_path)
    toml = root / project.CONFIG
    toml.write_text('[project]\nname = "b"\nschema_version = 1\n[intent.placement]\n'
                    'edge_mm = 1.0\n')
    p = project.load(root)
    assert 'bottom' not in inputs._intent_rows(p, 'placement')[0]
    before = inputs.compute(p, 'placement'), inputs.compute(p, 'fab')
    toml.write_text(toml.read_text().replace(
        '[intent', '[project.fab]\nthermal_vias_filled = true\n[intent') + 'bottom = ["C1"]\n')
    p = project.load(root)
    after = inputs.compute(p, 'placement'), inputs.compute(p, 'fab')
    assert before[0] != after[0] and before[1] != after[1]


TOML = '''[project]
name = "b"
schema_version = 1
[intent.placement]
edge_mm = {edge}
[intent.nets.VM]
kind = "power"
current_a = {amps}
'''


def test_intent_split_placement_and_routing(tmp_path):
    """A current stated for routing doesn't make the placement confirmations stale, and one
    changed later makes routing's stale."""
    root = make(tmp_path)
    toml = root / project.CONFIG

    def hashes(edge, amps, note=''):
        toml.write_text(note + TOML.format(edge=edge, amps=amps))
        p = project.load(root)
        return [inputs.compute(p, s) for s in ('process', 'placement', 'routing')]
    ps, pl, rt = hashes(1.0, 2.0)
    ps2, pl2, rt2 = hashes(1.0, 3.0)        # a net's current changed: placement unchanged
    assert pl2 == pl and rt2 != rt
    ps3, pl3, rt3 = hashes(0.5, 3.0)        # a placement limit changed: routing unchanged
    assert pl3 != pl and rt3 == rt2
    assert ps == ps2 == ps3                 # neither is about the parts' datasheets
    assert hashes(0.5, 3.0, '# a comment\n') == [ps3, pl3, rt3]
    p = project.load(root)
    assert str(toml) in inputs.files(p, 'routing') and inputs.own_files(p)['routing'] == []


def test_content_hash_cached_by_fingerprint(tmp_path, monkeypatch):
    root = make(tmp_path)
    p = project.load(root)
    first = inputs.hashes(p)
    calls = []
    real = inputs.compute
    monkeypatch.setattr(inputs, 'compute', lambda p, s: calls.append(s) or real(p, s))
    assert inputs.hashes(p) == first and calls == []
    (root / 'b.kicad_sch').write_text((root / 'b.kicad_sch').read_text() + '\n')
    inputs.hashes(p)
    assert calls == ['schematic']


def test_waivers(tmp_path):
    root = make(tmp_path)
    harness.waive(root, 'S3', reason='user accepts J1 pin 1 open (question #1)',
                  match='J1 Pin 1')
    harness.waive(root, 'S4', reason='a breakout of wires only, user said so')
    st = State.load(root)
    rep = rules.Report(str(root), ['schematic', 'footprints'], findings=[
        rules.Finding('S3', 'error', 'Pin not connected: Symbol J1 Pin 1'),
        rules.Finding('S3', 'error', 'Pin not connected: Symbol J2 Pin 3')],
        confirm=[rules.get('S4'), rules.get('F1')])
    gates.annotate(rep, st, inputs.hashes(project.load(root)))
    assert [f.waived for f in rep.findings] == [True, False]
    assert rep.status == {'S4': 'waived', 'F1': 'open'} and not rep.ok()
    assert rep.as_dict()['summary']['waived'] == 1 and 'WAIVED' in rep.text()
    with pytest.raises(ValueError):
        harness.waive(root, 'S3', reason='no')
    # a second match is a second waiver of the rule, not instead of the first
    harness.waive(root, 'S3', reason='user accepts J2 pin 3 open too', match='J2 Pin 3')
    harness.waive(root, 'S3', reason='user, again: J1 pin 1 open', match='J1 Pin 1')
    st = State.load(root)
    gates.annotate(rep, st, inputs.hashes(project.load(root)))
    assert [f.waived for f in rep.findings] == [True, True]
    assert len(gates.waivers(st.waived['S3'])) == 2
    assert 'J2 Pin 3' in harness.status_text(harness.status(root))
    harness.unwaive(root, 'S3', match='J1 Pin 1')
    gates.annotate(rep, State.load(root), inputs.hashes(project.load(root)))
    assert [f.waived for f in rep.findings] == [False, True]
    with pytest.raises(KeyError):
        harness.unwaive(root, 'S3', match='J1 Pin 1')
    harness.unwaive(root, 'S3')
    with pytest.raises(KeyError):
        harness.unwaive(root, 'S3')


def test_gate_and_next_stage(tmp_path, monkeypatch):
    root = make(tmp_path)
    monkeypatch.setattr(rules, 'check', fake_check(
        [('S3', 'error', 'U1: no footprint')],
        {'S1': ('no stock symbols', 'tool'), 'L2': ('no board yet', 'board')}))
    harness.set_stage(root, 'schematic', reason='the process stage is not under test')
    g = harness.next_stage(root)
    kinds = sorted({b.kind for b in g.blockers})
    assert not g.ok and kinds == ['confirm', 'error', 'missing']
    assert [b.rule for b in g.blockers if b.kind == 'missing'] == ['S1']   # L2: later stage
    assert 'kh ask --rule S3' in next(b.fix for b in g.blockers if b.kind == 'error')
    assert State.load(root).stage == 'schematic'
    confirm_all(root, 'schematic')
    harness.waive(root, 'S3', reason='user: U1 is fitted by hand, no footprint', match='U1')
    harness.waive(root, 'S1', reason='no stock library on this machine: user said so')
    q = harness.ask(root, 'Which input voltage range?', rule='P2')
    g = harness.next_stage(root, dry_run=True)
    assert [b.kind for b in g.blockers] == ['question']
    harness.answer(root, q['id'], '9-36 V, automotive')
    assert harness.next_stage(root, dry_run=True).ok
    assert State.load(root).stage == 'schematic'        # dry run: nothing moved
    g = harness.next_stage(root)
    st = State.load(root)
    assert g.ok and st.stage == 'footprints' and 'schematic' in st.done
    assert harness.status(root)['stages'][1]['done']


def test_an_edit_cut_short_blocks_the_gate(tmp_path, monkeypatch):
    """Whatever the checks find on a project that is half as the edit wrote it."""
    from kicad_harness import transaction
    root = make(tmp_path)
    monkeypatch.setattr(rules, 'check', fake_check())
    confirm_all(root, 'process')
    assert harness.next_stage(root, dry_run=True).ok
    other, mine = (transaction.Journal.make(os.path.realpath(x)) for x in (tmp_path / 'c', root))
    for journal in (other, mine):
        assert harness.next_stage(root, dry_run=True).ok        # another's, or not begun
        journal.save('prepared')
    blocker, = harness.next_stage(root).blockers
    assert (blocker.kind, State.load(root).stage) == ('recovery', 'process')
    assert mine.path in blocker.message and f'kh edit {os.path.realpath(root)}' in blocker.fix
    mine.save('complete')                                       # only to be tidied up
    assert harness.next_stage(root, dry_run=True).ok


def test_gate_covers_earlier_stages(tmp_path, monkeypatch):
    root = make(tmp_path)
    monkeypatch.setattr(rules, 'check', fake_check(missing={
        'S3': ('no schematic', 'schematic'), 'L2': ('no board', 'board')}))
    harness.set_stage(root, 'footprints', reason='adopted design: earlier stages by hand')
    g = harness.next_stage(root, dry_run=True)
    stages = {b.stage for b in g.blockers}
    assert stages == {'schematic', 'footprints'}        # earlier confirm-rules count
    assert [b.rule for b in g.blockers if b.kind == 'missing'] == ['S3']


def test_set_stage(tmp_path):
    root = make(tmp_path)
    with pytest.raises(ValueError, match='reason'):
        harness.set_stage(root, 'placement')
    r = harness.set_stage(root, 'placement', reason='an adopted board, already placed')
    assert r['skipped'] == ['process', 'schematic', 'footprints']
    st = State.load(root)
    st.done['schematic'] = dict(at='x', inputs='y')
    st.save()
    harness.set_stage(root, 'schematic')                  # back: reopened, no reason needed
    st = State.load(root)
    assert st.stage == 'schematic' and 'schematic' not in st.done
    assert st.data['history'][-1]['event'] == 'stage-set'


def test_questions(tmp_path):
    root = make(tmp_path)
    with pytest.raises(ValueError):
        harness.ask(root, '  ')
    a = harness.ask(root, 'Board size limit?', stage='placement')
    b = harness.ask(root, 'Connector family?')
    assert (a['id'], b['id'], a['stage'], b['stage']) == (1, 2, 'placement', 'process')
    q = harness.answer(root, 2, 'JST-PH')
    assert 'heard' not in q                  # no hooks here: nothing to tell by
    assert [q['id'] for q in State.load(root).open_questions()] == [1]
    with pytest.raises(KeyError):
        harness.answer(root, 9, 'x')


def test_a_question_on_a_later_rule_takes_its_stage(tmp_path):
    root = make(tmp_path)                              # stage: process
    q = harness.ask(root, 'Fit the parts without LCSC numbers by hand?', rule='M1')
    assert q['stage'] == 'fab'                         # not the process gate
    q = harness.ask(root, 'Board size limit?', rule='P2')
    assert q['stage'] == 'process'


def test_a_question_on_a_finding_holds_its_gate(tmp_path, monkeypatch):
    root = make(tmp_path)
    q = harness.ask(root, 'J1 pin 1 is the shield, left open on purpose: waive it?',
                    stage='schematic', rule='s3')
    assert q['rule'] == 'S3' and q['answer'] is None
    monkeypatch.setattr(rules, 'check', fake_check())
    harness.set_stage(root, 'schematic', reason='the process stage is not under test')
    g = harness.next_stage(root, dry_run=True)
    assert [b.rule for b in g.blockers if b.kind == 'question'] == ['S3']


def test_cached_checks(tmp_path, monkeypatch):
    root = make(tmp_path)
    p = project.load(root)
    calls = []
    fake = fake_check([('S3', 'error', 'Pin not connected')])
    monkeypatch.setattr(rules, 'check', lambda *a, **k: calls.append(1) or fake(*a, **k))
    gates.run_checks(p, ['schematic'])
    rep = gates.run_checks(p, ['schematic'])
    assert len(calls) == 1 and [f.rule for f in rep.findings] == ['S3']
    (root / 'b.kicad_sch').write_text((root / 'b.kicad_sch').read_text() + '\n')
    gates.run_checks(p, ['schematic'])
    assert len(calls) == 2
    assert os.path.exists(inputs.S.cache_path(p, 'checks.json'))


def counting(monkeypatch, findings=(), missing=None):
    """Stub rules.check with fake_check; returns the list of the stage lists it ran."""
    calls, fake = [], fake_check(findings, missing)

    def check(p, stage=None, stages=None):
        rep = fake(p, stage, stages)
        calls.append(rep.stages)
        return rep
    monkeypatch.setattr(rules, 'check', check)
    return calls


def test_gate_reuses_the_check(tmp_path, monkeypatch):
    root = make(tmp_path)
    p = project.load(root)
    calls = counting(monkeypatch, [('S3', 'error', 'U1: no footprint')])
    harness.set_stage(root, 'schematic', reason='the process stage is not under test')
    gates.run_checks(p, ['schematic'])                 # one stage: not what the gate needs
    g = harness.next_stage(root, dry_run=True)
    assert not g.ok and calls == [['schematic'], ['process', 'schematic']]
    g = harness.next_stage(root, dry_run=True)         # nothing changed: from the cache
    assert [b.rule for b in g.blockers if b.kind == 'error'] == ['S3'] and len(calls) == 2
    assert g.report.ran == ['S3']
    gates.run_checks(p, ['schematic'])                 # a part of a bigger run serves too
    assert len(calls) == 2
    (root / 'b.kicad_sch').write_text((root / 'b.kicad_sch').read_text() + '\n')
    harness.next_stage(root, dry_run=True)
    assert len(calls) == 3


def test_a_check_missing_a_tool_runs_again(tmp_path, monkeypatch):
    root = make(tmp_path)
    p = project.load(root)
    calls = counting(monkeypatch, missing={'S1': ('no stock symbols', 'tool'),
                                           'S3': ('no schematic', 'schematic')})
    gates.run_checks(p, ['schematic'])
    gates.run_checks(p, ['schematic'])                 # the tool may be installed since
    assert len(calls) == 2
    calls = counting(monkeypatch, missing={'S3': ('no schematic', 'schematic')})
    gates.run_checks(p, ['schematic'])
    gates.run_checks(p, ['schematic'])                 # a missing file is in the key
    assert len(calls) == 1


def test_cache_key_covers_what_checks_read_besides_stage_files(tmp_path, monkeypatch):
    import kicad_harness
    root = make(tmp_path)
    p = project.load(root)
    keys = [gates.cache_key(p)]
    (root / 'docs').mkdir(exist_ok=True)
    (root / 'docs' / 'b.svg').write_text('<svg/>')             # P3: rendered sheets
    keys.append(gates.cache_key(p))
    (root / 'b.kicad_dru').write_text('(version 1)\n')         # R1: the board's rules
    keys.append(gates.cache_key(p))
    (tmp_path / 'datasheets').mkdir()                          # P1: a shared folder above
    (tmp_path / 'datasheets' / 'X.pdf').write_text('%PDF')
    keys.append(gates.cache_key(p))
    monkeypatch.setattr(kicad_harness, '__version__', '0.0.0-test')   # another checker
    keys.append(gates.cache_key(p))
    assert len(set(keys)) == len(keys)
    assert gates.cache_key(p) == keys[-1]


def test_advance_passes_the_gates_with_one_check(tmp_path, monkeypatch):
    root = make(tmp_path)
    calls = counting(monkeypatch)
    for stage in ('process', 'schematic', 'footprints'):
        confirm_all(root, stage)
    gs = harness.advance(root, 'placement', dry_run=True)
    assert [g.stage for g in gs] == ['process', 'schematic', 'footprints']
    assert all(g.ok for g in gs) and State.load(root).stage == 'process'   # dry run
    gs = harness.advance(root, 'placement')
    st = State.load(root)
    assert st.stage == 'placement' and set(st.done) == {'process', 'schematic', 'footprints'}
    assert calls == [['process', 'schematic', 'footprints']]  # the dry run's check served
    with pytest.raises(ValueError, match='not after the current stage'):
        harness.advance(root, 'schematic')
    with pytest.raises(ValueError, match='not after the current stage'):
        harness.advance(root, 'placement')


def test_advance_stops_at_the_gate_that_blocks(tmp_path, monkeypatch):
    root = make(tmp_path)
    counting(monkeypatch, [('F2', 'error', 'b:QFN: no 3D model')])
    confirm_all(root, 'schematic')
    gs = harness.advance(root, 'routing')
    assert [(g.stage, g.ok) for g in gs] == [('process', True), ('schematic', True),
                                             ('footprints', False)]
    assert [b.rule for b in gs[-1].blockers] == ['F2', 'F1']   # its error, its confirm
    st = State.load(root)
    assert st.stage == 'footprints' and set(st.done) == {'process', 'schematic'}


def test_routing_confirmation_tracks_constraints_and_restored_mtime(tmp_path):
    root = make(tmp_path)
    board = root / 'b.kicad_pcb'
    board.write_text(BOARD.format(x=10, end=30))
    p = project.load(root)
    before = inputs.hashes(p)
    stat = board.stat()
    board.write_text(BOARD.format(x=10, end=32))
    os.utime(board, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert inputs.hashes(p)['routing'] != before['routing']
    for path, body in [('b.kicad_dru', '(version 1)'),
                       ('b.kicad_pro', '{"net_settings": {"classes": []}}')]:
        confirm_all(root, 'routing')
        (root / path).write_text(body)
        assert harness.status(root)['stages'][4]['confirm']['stale'] == ['R2']


def test_completion_requires_current_evidence(tmp_path, monkeypatch):
    root = make(tmp_path)
    counting(monkeypatch)
    for stage in rules.STAGES:
        confirm_all(root, stage)
        assert harness.next_stage(root).ok
    assert harness.status(root)['complete']
    (root / 'b.kicad_sch').write_text('(kicad_sch)')
    assert not harness.status(root)['complete']
    confirm_all(root, 'schematic')
    assert harness.next_stage(root).ok and harness.status(root)['complete']
    harness.ask(root, 'Which assembly variant?')
    assert not harness.status(root)['complete']


def test_empty_match_cannot_waive_everything(tmp_path):
    with pytest.raises(ValueError, match='empty waiver match'):
        harness.waive(make(tmp_path), 'R7', 'only the named defect', match='  ')


def test_concurrent_save_rejects_stale_writer(tmp_path):
    root = make(tmp_path)
    a, b = State.load(root), State.load(root)
    a.log('first', 'process')
    a.save()
    a.log('also-first', 'process')
    a.save()
    b.log('second', 'process')
    with pytest.raises(RuntimeError, match='state changed'):
        b.save()
    assert [e['event'] for e in State.load(root).data['history']][-2:] == ['first', 'also-first']


def test_status_distinguishes_completion_and_current_gate(tmp_path, monkeypatch):
    root = make(tmp_path)
    counting(monkeypatch)
    for stage in rules.STAGES:
        confirm_all(root, stage)
        assert harness.next_stage(root).ok
    assert harness.status(root)['verification'] == 'passed'
    p = project.load(root)
    counting(monkeypatch, missing={'M1': ('cannot find KiCad', 'tool')})
    gates.run_checks(p, rules.STAGES, use_cache=False)
    row = harness.status(root)
    assert row['historical_completion'] and not row['complete']
    assert row['verification'] == 'blocked'
    harness.waive(root, 'M1', 'user accepts unavailable tool for this test')
    assert harness.status(root)['complete']
    os.unlink(inputs.S.cache_path(root, 'checks.json'))
    row = harness.status(root)
    assert row['verification'] == 'unknown' and not row['complete']


def test_cache_preserves_multiple_skip_reasons(tmp_path):
    p = project.load(make(tmp_path))
    rep = rules.Report(p.root, ['schematic'])
    rep.coverage = [dict(rule='S3', checker='first', status='skipped', reason='nothing to do'),
                    dict(rule='S3', checker='second', status='missing', reason='no schematic',
                         needs='schematic'),
                    dict(rule='S3', checker='third', status='ran')]
    rep.summarize_coverage()
    gates.record(p, rep)
    cached = gates.cached(p, rep.stages)
    assert cached.skipped == [('S3', 'nothing to do'), ('S3', 'no schematic')]
    assert cached.ran == ['S3'] and cached.missing == {'S3': 'schematic'}
    assert [s['needs'] for s in cached.as_dict()['skipped']] == [None, 'schematic']


def test_placement_geometry_invalidates_confirmation(tmp_path):
    root = make(tmp_path)
    p = project.load(root)
    board = root / 'b.kicad_pcb'
    text = BOARD.format(x=10, end=20).replace(
        '(property', '(pad "1" smd rect (size 1 1) (net 1)) '
        '(fp_rect (start 0 0) (end 2 2) (layer "F.CrtYd")) (property')
    board.write_text(text)
    confirm_all(root, 'placement')
    st = State.load(root)

    def status(old, new):
        board.write_text(text.replace(old, new))
        return gates.confirm_status(st, rules.get('L1'), inputs.hashes(p))
    assert status('size 1 1', 'size 4 4') == 'stale'
    assert status('end 2 2', 'end 4 4') == 'stale'
    assert status('net 1', 'net 2') == 'confirmed'


def test_a_reference_waiver_matches_no_longer_name(tmp_path):
    root = make(tmp_path)
    st = State.load(root)
    st.data.update(waived={'S3': dict(reason='user accepts J1 only', match='J1')})
    st.save()
    st = State.load(root)
    assert gates.waiver_for(st, rules.Finding('S3', 'error', 'J1.2'))
    assert not gates.waiver_for(st, rules.Finding('S3', 'error', 'J10.2'))


def test_fingerprints_detect_same_size_edits_with_equal_timestamps(tmp_path, monkeypatch):
    from types import SimpleNamespace

    root = make(tmp_path)
    p = project.load(root)
    board = root / 'b.kicad_pcb'
    board.write_text(BOARD.format(x=10, end=20))
    real_stat = inputs.os.stat

    def fixed_stat(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if path == p.board:
            return SimpleNamespace(st_mtime_ns=1, st_ctime_ns=1, st_size=st.st_size)
        return st

    with monkeypatch.context() as m:
        m.setattr(inputs.os, 'stat', fixed_stat)
        before = inputs._fingerprint(p, [p.board])
        board.write_text(BOARD.format(x=11, end=20))
        assert inputs._fingerprint(p, [p.board]) != before


def test_native_missing_coverage_blocks_cached_and_narrow_reports(tmp_path):
    (tmp_path / 'b.kicad_pro').write_text('{}')
    project.init(tmp_path, 'b', kicad_dir='.')
    p = project.load(tmp_path)
    rep = rules.check(p, stage='placement')
    assert not rep.ok()
    gates.record(p, rep)
    cached = gates.cached(p, rep.stages)
    assert cached.missing == rep.missing
    assert not cached.ok() and not gates.narrow(cached, rep.stages).ok()
