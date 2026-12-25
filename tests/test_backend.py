"""The public PCB API goes through the backend contract, and what may import what behind it."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest

from kicad_harness import pcb
from kicad_harness.compare import footprint, layout
from kicad_harness.pcb import backend, build, copper, fanout, render
from kicad_harness.rules import footprints


def test_dispatch(monkeypatch):
    fake = create_autospec(backend.Backend, instance=True, spec_set=True)
    monkeypatch.setattr(backend, 'current', lambda: fake)
    assert build.build('spec', save=False) is fake.place.return_value
    fake.place.assert_called_once_with('spec', None, False)
    assert build.positions('a', (1, 2)) is fake.positions.return_value
    fake.positions.assert_called_once_with('a', (1, 2))
    assert copper.route('spec', force=True) is fake.route.return_value
    fake.route.assert_called_once_with('spec', None, True, True, hook=None)
    assert fanout.fanout('a', 'U1') is fake.escape.return_value
    assert render.assembly('a', 'b', []) is fake.assembly.return_value
    assert layout.run_spec('spec', 'a', 'out') is fake.compare_layout.return_value
    assert footprint.run_spec('spec') is fake.compare_footprints.return_value
    fake.wire_pad_edge_findings.return_value = [['warning', 'close', 'U1']]
    ctx = SimpleNamespace(p=SimpleNamespace(board='a'))
    assert footprints.wire_pad_edges(ctx, {'U1'}, 1) == [('warning', 'close', 'U1')]
    fake.wire_pad_edge_findings.assert_called_once_with('a', ['U1'], 1)


def test_a_new_board_is_placed_and_routed_through_the_backend(monkeypatch):
    """`kh build`: hooks are functions of the run, and only its own board is `fresh`."""
    fake = create_autospec(backend.Backend, instance=True, spec_set=True)
    monkeypatch.setattr(backend, 'current', lambda: fake)
    spec, hook = SimpleNamespace(onto=None), lambda ctx: None
    assert build.build_new(spec, hook) is fake.place.return_value
    fake.place.assert_called_once_with(spec, None, True, hook=hook)
    assert copper.route_new(spec, hook) is fake.route.return_value
    fake.route.assert_called_once_with(spec, None, False, True, hook=hook, fresh=True)
    with pytest.raises(ValueError, match='new board'):
        build.build_new(SimpleNamespace(onto='a.kicad_pcb'))


@pytest.mark.parametrize('toml, out, refused', [
    (True, None, True), (True, 'copy/demo.kicad_pcb', False), (False, None, False)])
def test_a_native_boards_copper_is_never_replaced(tmp_path, monkeypatch, toml, out, refused):
    from kicad_harness.pcb._ipc import routing
    board = tmp_path / 'demo.kicad_pcb'
    board.write_text('(kicad_pcb)')
    (tmp_path / 'demo.kicad_pro').write_text('{}')
    if toml:
        (tmp_path / 'kicad-harness.toml').write_text(
            '[project]\nname = "demo"\nschema_version = 1\n')

    class Reached(Exception):
        pass

    def apply(*args, **kw):
        raise Reached
    monkeypatch.setattr(routing, 'apply', apply)
    spec = SimpleNamespace(onto=str(board), path=str, route=None)
    run = lambda write, fresh: routing.route(
        None, spec, out and str(tmp_path / out), True, write, lambda ctx: None, fresh)
    with pytest.raises(ValueError if refused else Reached, match='source' if refused else None):
        run(True, False)                                       # --force is no way round it
    for write, fresh in ((False, False), (True, True)):        # a dry run; a build's own board
        with pytest.raises(Reached):
            run(write, fresh)


def test_hook_contract_matches_adapters():
    from inspect import signature

    from kicad_harness.pcb import hooks
    from kicad_harness.pcb._shared import hooks as adapters

    for contract in (hooks.Board, hooks.Drawing, hooks.Routing):
        adapter = getattr(adapters, contract.__name__)
        public = {name for name in vars(adapter) if not name.startswith('_')}
        assert public == {name for name in vars(contract) if not name.startswith('_')}
        for name in public:
            expected = signature(getattr(contract, name))
            actual = signature(getattr(adapter, name))
            assert actual.parameters == expected.parameters, name


def imported(path, package):
    """Full names of all that a module imports, inside its functions too."""
    here = path.relative_to(package.parent).with_suffix('').parts
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = here[:-node.level] if node.level else ()
            for a in node.names:
                yield '.'.join(filter(None, (*base, node.module, a.name)))


def test_only_the_backend_drives_kicad():
    """pcbnew, which KiCad 11 no longer has, is imported nowhere, and KiCad's IPC client only
    in _ipc and its server helper: the algorithms and the public API take any backend."""
    package = Path(pcb.__file__).parents[1]
    users = dict(pcbnew=set(), kipy=set(), _ipc=set())
    for path in package.rglob('*.py'):
        file = path.relative_to(package).as_posix()
        for name in imported(path, package):
            for part in users.keys() & set(name.split('.')):
                if part == 'pcbnew' or not file.startswith('pcb/_ipc/'):
                    users[part].add(file)
    assert users == dict(pcbnew=set(), kipy={'pcb/ipc.py'}, _ipc={'pcb/backend.py'})


def test_shared_algorithms_have_no_default_backend():
    from kicad_harness.pcb._shared import driver

    with pytest.raises(RuntimeError, match='no PCB backend'):
        driver.kicad()
    api = object()
    token = driver.bindings.set(lambda: api)
    try:
        assert driver.kicad() is api
    finally:
        driver.bindings.reset(token)
    with pytest.raises(RuntimeError, match='no PCB backend'):
        driver.kicad()


def test_current_backend_runs_the_kicad_cli_in_use(tmp_path, monkeypatch):
    """No flag or import selects it: KICAD_CLI does, or a scoped choice over it."""
    from kicad_harness import tools
    paths = []
    for name in ('one', 'two'):
        paths.append(tmp_path / name)
        paths[-1].write_text('#!/bin/sh\necho 11.0.1\n')
        paths[-1].chmod(0o755)
    one, two = ([os.path.realpath(p)] for p in paths)
    monkeypatch.setenv('KICAD_CLI', str(paths[0]))
    assert backend.current().cli == one
    with tools.use_kicad_cli(paths[1]):
        assert backend.current().cli == two
    assert backend.current().cli == one
