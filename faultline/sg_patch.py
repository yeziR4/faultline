"""Workarounds for two SelfGraph 0.3.0 resolver bugs that end in RecursionError on large Python projects (django).

1. `_Resolver._top` recurses without end when two modules star-import each other (`from a import *` in b and
   `from b import *` in a): `_top` -> `_member` -> `_top` on the other file, and back.
2. `_Resolver._method` evaluates a class field's value with `self._eval(..., 1)`, which restarts the type-flow depth
   at 1. A field whose value is a call through the same field (`self.query = self.query.chain()`) then loops
   `_resolve` -> `_final` -> `_method` -> `_eval` -> `_resolve` and the `_DEPTH` bound never trips.

Both guards stop the walk when it re-enters a lookup it is already resolving, which is what the depth bound is
meant to do. Written up in docs/SELFGRAPH_FINDINGS.md for the SelfGraph maintainers; remove once fixed upstream.
"""
from selfgraph.code import _resolve

_orig_top = _resolve._Resolver._top
_orig_method = _resolve._Resolver._method


def _top(self, m, name, types=False):
    active = self.__dict__.setdefault("_fl_top", set())
    key = (m.sid, name, types)
    if key in active:
        return None
    active.add(key)
    try:
        return _orig_top(self, m, name, types)
    finally:
        active.discard(key)


def _method(self, cls, name, args=-1, *rest, **kw):
    active = self.__dict__.setdefault("_fl_method", set())
    key = (id(cls), name, args)
    if key in active:
        return None
    active.add(key)
    try:
        return _orig_method(self, cls, name, args, *rest, **kw)
    finally:
        active.discard(key)


def apply() -> None:
    _resolve._Resolver._top = _top
    _resolve._Resolver._method = _method
