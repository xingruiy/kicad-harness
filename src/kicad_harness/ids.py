"""Stable UUIDs: the same key always gives the same UUID, so regenerated files diff cleanly."""
import uuid

NS = uuid.UUID('6f1c1f3e-6a0e-4a52-9a43-0c2b1f6f0f00')


def uid(*key):
    return str(uuid.uuid5(NS, '/'.join(str(k) for k in key)))
