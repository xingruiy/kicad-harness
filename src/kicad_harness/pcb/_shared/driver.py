"""The KiCad API the shared algorithms call, bound while a session (_ipc.Session) is open."""
from contextvars import ContextVar

bindings = ContextVar('pcb_bindings', default=None)      # a function that returns the API


def kicad():
    """The API of the backend at work.  There is no default: code that lost its session stops
    here."""
    api = bindings.get()
    if api is None:
        raise RuntimeError('no PCB backend at work: go through pcb.backend.current()')
    return api()
