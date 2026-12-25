"""KiCad's end of the IPC API for one open document, as far as kicad_harness.pcb.ipc calls it:
the messages are kicad-python's own.  It has what a headless server lacks, an undo list, and
faults to order: an answer that gets lost, an item it refuses, an edit of the user's in
between."""
from types import SimpleNamespace

from boards import layout
from google.protobuf.empty_pb2 import Empty
from kipy.board import Board
from kipy.errors import ApiError, ConnectionError as IPCError
from kipy.proto.board import board_types_pb2 as bt
from kipy.proto.common import ApiStatusCode, commands
from kipy.proto.common.commands import editor_commands_pb2 as ec
from kipy.proto.common.types import (
    DocumentSpecifier,
    DocumentType,
    KiCadObjectType,
    base_types_pb2,
)
from kipy.util import pack_any, unpack_any

from kicad_harness import changes as C
from kicad_harness.sexpr import parse

KINDS = {KiCadObjectType.KOT_PCB_FOOTPRINT: 'footprint', KiCadObjectType.KOT_PCB_TEXT: 'gr_text'}


def new_value(node, item):
    C.field(node, 'Value')[2] = item.value_field.text.text.text


def new_words(node, item):
    node[1] = item.text.text


class FakeKiCad:
    """`on`: {message name: what to call once before it is handled}; `lost`: {message name:
    'request' or 'answer'}, once; `refuse`: UUIDs it takes no update of; `makes`: {type: what an
    update that it takes does to the item's node}."""
    makes = dict(footprint=new_value, gr_text=new_words)

    def __init__(self, folder, name, text, kind='board', version=(11, 0, 0)):
        self.tree, self.kind, self.version = parse(text), kind, version
        self.alive, self.undo, self.pending, self.calls = True, [], {}, []
        self.on, self.lost, self.refuse, self.status = {}, {}, set(), None
        self.doc = DocumentSpecifier(type=DocumentType.DOCTYPE_PCB if kind == 'board'
                                     else DocumentType.DOCTYPE_SCHEMATIC)
        self.doc.project.path, self.doc.project.name = str(folder), name
        if kind == 'board':
            self.doc.board_filename = name + '.kicad_pcb'

    @property
    def text(self):
        return layout(self.tree) + '\n'

    def client(self, url='ipc://fake', name='test', token='', timeout_ms=1):
        c = SimpleNamespace(_socket_path=url, _client_name=name, _kicad_token=token,
                            _timeout_ms=timeout_ms, connected=False,
                            _conn=SimpleNamespace(close=lambda: None))
        c.send = lambda message, response: self.send(c, message)
        return c

    def board(self):
        return Board(self.client(), self.doc)

    def send(self, client, message):
        name = type(message).__name__
        if not self.alive:
            raise IPCError('connection refused')
        client.connected = True
        self.calls.append(name)
        if name in self.on:
            self.on.pop(name)()
        if not self.alive:
            raise IPCError('connection closed')
        if self.status is not None:
            raise ApiError('busy', code=self.status)
        lost = self.lost.pop(name, None)
        if lost == 'request':
            raise IPCError('timed out')
        answer = getattr(self, '_' + name)(client, message)
        if lost == 'answer':
            raise IPCError('timed out')
        return answer

    # -------------------------------------------------------------- what a user does
    def edit(self, change):
        """change(tree) by the user, an undo step of its own."""
        self.undo.append(self.text)
        change(self.tree)

    def undo_once(self):
        self.tree = parse(self.undo.pop())

    def item(self, uuid):
        return C.split(self.tree)[1].get(uuid)

    # -------------------------------------------------------------- messages
    def _GetVersion(self, client, message):
        v = base_types_pb2.KiCadVersion(major=self.version[0], minor=self.version[1],
                                        patch=self.version[2])
        return commands.GetVersionResponse(version=v)

    def _GetOpenDocuments(self, client, message):
        if message.type != self.doc.type:
            raise ApiError('no handler', code=ApiStatusCode.AS_UNHANDLED)
        return commands.GetOpenDocumentsResponse(documents=[self.doc])

    def _SaveDocumentToString(self, client, message):
        return ec.SavedDocumentResponse(document=self.doc, contents=self.text)

    def _BeginCommit(self, client, message):
        self.pending[client._client_name] = []
        return ec.BeginCommitResponse()

    def _EndCommit(self, client, message):
        if client._client_name not in self.pending:
            raise ApiError('the client does not have a commit in progress')
        made = self.pending.pop(client._client_name)
        for _, back in made[::-1]:
            back()
        if message.action == ec.CMA_COMMIT:
            self.undo.append(self.text)
            for change, _ in made:
                change()
        return ec.EndCommitResponse()

    def _GetItemsById(self, client, message):
        return self._items(k.value for k in message.items)

    def _GetItems(self, client, message):
        kinds = [KINDS.get(t) for t in message.types]
        return self._items(u for u, node in C.split(self.tree)[1].items() if node[0] in kinds)

    def _items(self, uuids):
        out = ec.GetItemsResponse(status=base_types_pb2.IRS_OK)
        for uuid in uuids:
            node = self.item(uuid)
            if node is None:
                continue
            if node[0] == 'footprint':
                item = bt.FootprintInstance()
                item.value_field.text.text.text = C.field(node, 'Value')[2]
            elif node[0] == 'gr_text':
                item = bt.BoardText()
                item.text.text = node[1]
            else:
                item = bt.Track()
            item.id.value = uuid
            out.items.append(pack_any(item))
        return out

    def _RunAction(self, client, message):
        """As a headless server: there is no editor window to run it in."""
        return commands.RunActionResponse(status=ec.RAS_FRAME_NOT_OPEN)

    def _UpdateItems(self, client, message):
        out = ec.UpdateItemsResponse(status=base_types_pb2.IRS_OK)
        for packed in message.items:
            item, row = unpack_any(packed), out.updated_items.add()
            uuid = item.id.value
            if uuid in self.refuse:
                row.status.code, row.status.error_message = ec.ISC_IMMUTABLE, 'locked'
                continue
            row.status.code = ec.ISC_OK
            row.item.CopyFrom(packed)

            def change(uuid=uuid, item=item):
                node = self.item(uuid)
                self.makes[node[0]](node, item)
            node, was = self.item(uuid), self.item(uuid)[1]
            self._make(client, change, None if node[0] == 'footprint' else
                       lambda node=node, was=was: node.__setitem__(1, was))
        return out

    def _DeleteItems(self, client, message):
        out = ec.DeleteItemsResponse(status=base_types_pb2.IRS_OK)
        for kiid in message.item_ids:
            row = out.deleted_items.add(id=kiid)
            row.status = ec.IDS_IMMUTABLE if kiid.value in self.refuse else ec.IDS_OK
            if row.status == ec.IDS_OK:
                self._make(client, lambda uuid=kiid.value: self.tree.remove(self.item(uuid)))
        return out

    def _make(self, client, change, back=None):
        """At once, or with the commit.  As KiCad 11.0.0-rc1 does, a snapshot has a text's new
        words (`back` takes them back) while the commit is open, and no other change."""
        if client._client_name not in self.pending:
            self.edit(lambda _: change())
            return
        self.pending[client._client_name].append((change, back or (lambda: None)))
        if back:
            change()

    def _Ping(self, client, message):
        return Empty()
