"""KiCad 11 over its IPC API, for one document at a time: headless servers on private copies
(part positions, a file as KiCad writes it), the documents open in running editors, and a
probe of what this KiCad and kicad-python can do.

`cli` is the command line that starts kicad-cli (tools.kicad_command)."""
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

from kipy.board import Board
from kipy.client import KiCadClient
from kipy.common_types import Commit
from kipy.editor import EditorCommandsHandler
from kipy.errors import ApiError, ConnectionError as IPCError, FutureVersionError
from kipy.kicad import KiCad
from kipy.proto.common import ApiStatusCode
from kipy.proto.common.types import KIID, DocumentType

from ..changes import ATOMS, Stale
from ..sexpr import parse
from ..tools import ToolMissing


@contextmanager
def _server(cli, board):
    """Own one server. kicad-python 0.9.3's readiness helper calls a missing close()."""
    socket = board.with_name('api.sock')
    cmd = [*cli, 'api-server', '--socket', str(socket), str(board)]
    with board.with_name('server.log').open('w+') as log:
        process = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield process, socket, log
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _ready(client, process, socket, log, load=KiCad.get_board):
    # The socket can appear before the board is available.
    deadline = time.monotonic() + 15
    while process.poll() is None and time.monotonic() < deadline:
        if socket.exists():
            try:
                return load(KiCad.from_client(client))
            except ApiError as exc:
                if exc.code not in (ApiStatusCode.AS_NOT_READY, ApiStatusCode.AS_BUSY):
                    raise
            except IPCError:
                if client.connected:
                    raise
        time.sleep(0.05)
    log.seek(0)
    raise ToolMissing('KiCad 11 api-server failed to start: ' + log.read()[-500:])


@contextmanager
def _opened(path, cli, name, load, project):
    # Keep project upgrades, sidecars and lock files away from the source.
    with TemporaryDirectory() as tmp:
        copy = Path(tmp) / name
        copyfile(path, copy)
        if project:
            for ext in ('.kicad_pro', '.kicad_dru'):
                source = Path(path).with_suffix(ext)
                if source.is_file():
                    copyfile(source, copy.with_suffix(ext))
        with _server(cli, copy) as (process, socket, log):
            client = KiCadClient(f'ipc://{socket}', 'kicad-harness', '', 10000)
            try:
                yield _ready(client, process, socket, log, load)
            except (ApiError, FutureVersionError, IPCError) as exc:
                raise RuntimeError(f'KiCad IPC call failed: {exc}') from exc
            finally:
                _close(client)


def _close(client):
    if client.connected:
        client._conn.close()  # 0.9.3 has no public close method.


def _board(path, cli, *, project=False):
    return _opened(path, cli, 'read.kicad_pcb', KiCad.get_board, project)


def _sheet(path, cli):
    """A sheet file opened by itself, under its own name: a symbol's references are kept by
    project name."""
    return _opened(path, cli, Path(path).name, _first_sheet, True)


class _Document(EditorCommandsHandler):
    """A document of any editor, the status of every item checked: kicad-python's own Board
    leaves out those KiCad refused."""

    def __init__(self, client, specifier):
        self._kicad, self._doc = client, specifier

    def _item_from_message(self, message):
        return message


def _first_sheet(kicad):
    docs = kicad.get_open_documents(DocumentType.DOCTYPE_SCHEMATIC)
    if not docs:
        raise ApiError('no sheet is open yet', code=ApiStatusCode.AS_NOT_READY)
    return _Document(kicad._client, docs[0])


def _library(path, cli):
    """A symbol library or footprint file as kicad-cli saves it anew, from a copy."""
    kind = Path(path).suffix.removeprefix('.kicad_')
    with TemporaryDirectory() as tmp:
        source, out = (Path(tmp) / d / Path(path).name for d in ('in.pretty', 'out.pretty'))
        source.parent.mkdir()
        copyfile(path, source)
        # a footprint is read and written with its folder, a symbol library as a file
        ends = (source, out) if kind == 'sym' else (source.parent, out.parent)
        if kind == 'sym':
            out.parent.mkdir()
        cmd = [*cli, 'sym' if kind == 'sym' else 'fp', 'upgrade', '--force', '-o', str(ends[1]),
               str(ends[0])]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode or not out.is_file():
            raise RuntimeError(f'KiCad does not read {Path(path).name}: '
                               + (p.stderr or p.stdout).strip()[-300:])
        return out.read_text(encoding='utf-8')


def native_text(path, cli, *, refill=False, flip=()):
    """A board, sheet or library file as KiCad writes it again after reading it.  `refill`: with
    a board's zones filled anew; RuntimeError when KiCad can't, or doesn't finish.  `flip`: with
    the footprints of these UUIDs turned over to the other side, each where it stands."""
    if Path(path).suffix in ('.kicad_sym', '.kicad_mod'):
        return _library(path, cli)
    if Path(path).suffix == '.kicad_sch':
        with _sheet(path, cli) as sheet:
            return sheet.get_as_string()
    with _board(path, cli, project=True) as board:
        if flip:
            if len(board.flip_items_by_id([KIID(value=x) for x in flip])) != len(flip):
                raise RuntimeError('KiCad did not flip every footprint')
        if refill:
            board.refill_zones()          # returns after 30 s too; a busy KiCad then says so
        return board.get_as_string()


# ------------------------------------------------------------------ running editors
class EditorLost(RuntimeError):
    """The editor stopped answering: whether the last call took effect is not known."""


class EditorRefused(RuntimeError):
    """The editor answered that it did not do what it was asked.  `invalid`: as there is no
    such thing (a commit that isn't open), not for being busy."""

    def __init__(self, message, invalid=False):
        super().__init__(message)
        self.invalid = invalid


@contextmanager
def _calls():
    try:
        yield
    except IPCError as e:
        raise EditorLost(f'the editor does not answer: {e}') from e
    except ApiError as e:
        if e.code == ApiStatusCode.AS_TOKEN_MISMATCH:
            raise EditorLost('another KiCad answers in place of the editor') from e
        raise EditorRefused(str(e), e.code == ApiStatusCode.AS_BAD_REQUEST) from e


class Editor:
    """A document open in a running KiCad.  `folder` and `name`: its project; `file`: a
    board's file name; `sheet`: a schematic's UUID path, '' for the whole hierarchy."""

    def __init__(self, socket, kind, specifier, version, client):
        self.socket, self.kind, self.version = socket, kind, version
        self.folder, self.name = specifier.project.path, specifier.project.name
        self.file = specifier.board_filename
        self.sheet = ''.join('/' + k.value for k in specifier.sheet_path.path)
        self._specifier = specifier
        self._bind(client)

    def _bind(self, client):
        self._client = client
        self._document = _Document(client, self._specifier)

    def text(self):
        """The document as it is in the editor, unsaved edits included."""
        with _calls():
            return self._document.get_as_string()

    def begin(self):
        with _calls():
            return self._document.begin_commit()

    def push(self, commit, message):
        with _calls():
            self._document.push_commit(commit, message)

    def drop(self, commit=None):
        """Cancel the open commit.  KiCad finds it by the client's name, so without its id too:
        that is lost when the answer to begin() is."""
        with _calls():
            self._document.drop_commit(commit or Commit(KIID()))

    def make(self, changes):
        """Send changes that unsupported() has nothing against, each checked against the item
        as the editor has it.  Within an open commit, as drop() then takes them back."""
        board = Board(self._client, self._specifier)
        with _calls():
            for c in changes:
                found = [i for i in board.get_items_by_id(KIID(value=c.uuid))
                         if i.id.value == c.uuid]
                if len(found) != 1:
                    raise Stale(f'{c.document}: {c.type} {c.name or c.uuid} is not there any more')
                if c.op == 'remove':
                    self._document.remove_items([SimpleNamespace(id=found[0].id)])
                    continue
                text = found[0].value_field.text if c.type == 'footprint' else found[0]
                old, new = _values(c.edits[0])
                if text.value != old:
                    raise Stale(f'{c.document}: {c.type} {c.name} has {text.value!r}, not {old!r}')
                text.value = new
                self._document.update_items(found)

    def reconnect(self):
        """Connect anew under the same name: an open commit belongs to the client's name."""
        old = self._client
        _close(old)
        self._bind(KiCadClient(old._socket_path, old._client_name, old._kicad_token,
                               old._timeout_ms))

    def close(self):
        _close(self._client)


def rehearse(path, cli, changes):
    """(the text before, after) of the changes sent, as Editor sends them, to a private copy of
    a board: kicad-python doesn't carry all of an item, so an update can change more of it
    than was asked for."""
    with _board(path, cli, project=True) as api:
        editor = Editor('', 'board', api.document, (), api.client)
        before = editor.text()
        commit = editor.begin()
        editor.make(changes)
        editor.push(commit, 'rehearsal')
        return before, editor.text()


def _values(edit):
    """The text an edit replaces, and its new one."""
    old, new = (parse(f'({t})')[0] for t in (edit.old, edit.new))
    return (old, new) if edit.path == ATOMS else (old[2], new[2])


def unsupported(change):
    """Why a change can't be sent to the board editor, or None.  It takes the removal of an
    item, a footprint's new Value and a text's new words."""
    what = f'{change.document}: {change.op} {change.type} {change.name}'
    if not change.document.endswith('.kicad_pcb'):
        return what + (': sheets are not edited over IPC' if change.document.endswith('.kicad_sch')
                       else ': libraries are not edited over IPC')
    if change.op == 'remove':
        return None
    path = {'footprint': 'property "Value"', 'gr_text': ATOMS}.get(change.type)
    if change.op == 'update' and [e.path for e in change.edits] == [path]:
        old, new = (parse(f'({t})') for t in (change.edits[0].old, change.edits[0].new))
        if path == ATOMS or [x for i, x in enumerate(old[0]) if i != 2] == [
                x for i, x in enumerate(new[0]) if i != 2]:
            return None
    return f'{what}: not one of the changes the board editor is sent'


KINDS = (('board', DocumentType.DOCTYPE_PCB), ('sheet', DocumentType.DOCTYPE_SCHEMATIC))


def editors(sockets, timeout_ms=2000):
    """([Editor] of every document open in the KiCads behind the socket files, [(socket, why)]
    of those that run and don't say).  A socket nobody listens to was left by a crash."""
    found, silent = [], []
    for socket in sockets:
        url, name = f'ipc://{socket}', f'kicad-harness-{os.getpid()}-{uuid4().hex[:8]}'
        client = KiCadClient(url, name, '', timeout_ms)
        try:
            kicad = KiCad.from_client(client)
            v = kicad.get_version()
            for kind, doctype in KINDS:
                try:
                    docs = kicad.get_open_documents(doctype)
                except ApiError as e:
                    if e.code == ApiStatusCode.AS_UNHANDLED:         # no such editor is open
                        continue
                    raise
                found += [Editor(socket, kind, d, (v.major, v.minor, v.patch), KiCadClient(
                    url, f'{name}-{len(found) + i}', client._kicad_token, 10000))
                    for i, d in enumerate(docs)]
        except IPCError as e:
            if client.connected:
                silent.append((socket, str(e)))
        except ApiError as e:
            silent.append((socket, str(e)))
        finally:
            _close(client)
    return found, silent


# ------------------------------------------------------------------ what works
PROBE_BOARD = '''(kicad_pcb (version 20260206) (generator "kicad-harness") (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (35 "F.Fab" user))
 (footprint "Probe" (layer "F.Cu") (uuid "11111111-1111-4111-8111-111111111111") (at 100 100)
  (property "Reference" "P1" (at 0 0 0) (layer "F.SilkS")
   (uuid "22222222-2222-4222-8222-222222222222") (effects (font (size 1 1))))
  (property "Value" "before" (at 0 2 0) (layer "F.Fab")
   (uuid "33333333-3333-4333-8333-333333333333") (effects (font (size 1 1))))
  (fp_text user "turned" (at 0 4 90) (layer "F.Fab")
   (uuid "55555555-5555-4555-8555-555555555555") (effects (font (size 1 1)))))
 (gr_text "before" (at 120 100 0) (layer "F.SilkS")
  (uuid "66666666-6666-4666-8666-666666666666") (effects (font (size 1 1)))))
'''
PROBE_SHEET = '''(kicad_sch (version 20250114) (generator "kicad-harness") (paper "A4")
 (uuid "44444444-4444-4444-8444-444444444444") (lib_symbols)
 (sheet_instances (path "/" (page "1"))))
'''


def probe(cli):
    """{'board': {operation: None, or why it doesn't work}, 'sheet': the same}, tried on
    documents of its own in a headless server.  An update works when the new text is there and
    nothing else changed.  'update_footprint' differs between KiCad versions, and is for a plain
    footprint: rehearse() judges the one at hand."""
    out = {}

    def attempt(name, call):
        try:
            result = call()
            rows[name] = None if result is not False else 'KiCad did not do it'
            return result
        except Exception as e:                       # whatever is wrong with it, it's not usable
            rows[name] = f'{type(e).__name__}: {str(e)[:200]}'

    def update(new):
        item, = api.get_text()
        item.value = new
        doc.update_items([item])

    def dropped():
        commit = doc.begin_commit()
        update('dropped')
        doc.drop_commit(commit)
        return doc.get_as_string() == text

    def pushed():
        commit = doc.begin_commit()
        update('after')
        doc.push_commit(commit, 'probe')
        now = doc.get_as_string()
        return 'gr_text "after"' in now and now == text.replace(
            'gr_text "before"', 'gr_text "after"')

    def footprint():
        before = doc.get_as_string()
        fp, = api.get_footprints()
        fp.value_field.text.value = 'after'
        doc.update_items([fp])
        now = doc.get_as_string()
        if '"Value" "after"' not in now:
            return False
        if now != before.replace('"Value" "before"', '"Value" "after"'):
            raise ValueError('it changes other parts of the footprint too')

    def undone():
        before = doc.get_as_string()
        api_kicad.run_action('common.Interactive.undo')
        return before != text and doc.get_as_string() == text
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / 'probe.kicad_pcb'
        path.write_text(PROBE_BOARD, encoding='utf-8')
        rows = out['board'] = {}
        with _board(path, cli) as api:
            doc, api_kicad = _Document(api.client, api.document), KiCad.from_client(api.client)
            text = attempt('snapshot', doc.get_as_string)
            attempt('drop', dropped)
            attempt('push', pushed)
            rows['update'] = rows['push']
            attempt('undo', undone)
            attempt('update_footprint', footprint)
            attempt('modified', lambda: doc.is_document_modified() in (True, False))
            attempt('remove', lambda: doc.remove_items(api.get_footprints()) is None
                    and not api.get_footprints())
        path = path.with_suffix('.kicad_sch')
        path.write_text(PROBE_SHEET, encoding='utf-8')
        rows = out['sheet'] = {}
        with _sheet(path, cli) as doc:
            attempt('snapshot', doc.get_as_string)
            attempt('drop', lambda: doc.drop_commit(doc.begin_commit()))
            attempt('update', _sheet_items)
    return out


def _sheet_items():
    """kicad-python's symbols, labels and wires."""
    from kipy import schematic_types  # noqa: F401
    raise NotImplementedError('kicad-harness sends no changes to the schematic editor')


# ------------------------------------------------------------------ positions


def positions(pcb, origin=(100.0, 50.0), *, cli):
    """pcb.build.positions() of a board file."""
    path = Path(pcb)
    if path.suffix != '.kicad_pcb':
        raise ValueError('expected a .kicad_pcb board')
    with _board(path, cli) as board:
        from kipy.board_types import BoardLayer
        from kipy.util.units import to_mm
        out = {}
        for fp in board.get_footprints():
            q = fp.position
            out[fp.reference_field.text.value] = (
                round(to_mm(q.x) - origin[0], 4), round(to_mm(q.y) - origin[1], 4),
                round(fp.orientation.degrees, 2) % 360,
                'bot' if fp.layer == BoardLayer.BL_B_Cu else 'top')
        return out
