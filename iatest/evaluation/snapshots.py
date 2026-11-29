"""Campaign-scoped transitive evaluation assets propagated through worker contexts."""
from contextlib import contextmanager
from contextvars import ContextVar

ACTIVE_MANIFESTS = ContextVar("iatest_evaluation_manifests", default={})


@contextmanager
def snapshot_scope(manifests):
    token = ACTIVE_MANIFESTS.set(manifests)
    try:
        yield
    finally:
        ACTIVE_MANIFESTS.reset(token)
