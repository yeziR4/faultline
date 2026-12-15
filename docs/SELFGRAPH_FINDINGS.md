# What building on SelfGraph 0.3.0 and HydraDB 0.5.0 turned up

Notes from indexing 18 Python projects at more than 500 commits with the releases that were on PyPI and Docker Hub when
the build started (SelfGraph 0.3.0, HydraDB 0.5.0). Each item has what we saw, where, and what we did about it. The
workaround code is in `faultline/sg_patch.py` and `faultline/load_graph.py`.

**Status against SelfGraph's main branch (checked 2026-12-14, commit `c727aca`, version 0.3.1.dev0).** Item 1 is
already known and fixed there: it is issue #1408, closed the same day, and `scratch/selfgraph_repro.py` resolves
cleanly against main. Anyone on the 0.3.0 release still hits it. Main has also gained `code.commits` and `at_commit`,
which did not exist in 0.3.0; Faultline's own versioned layout was written against 0.3.0. We have not re-measured
items 2 and 3 on main.

## 1. On 0.3.0 the code resolver recurses without end (two cycles, each reproduced in a few lines)

`selfgraph.code._resolve.resolve` raises `RecursionError` on every django commit we tried. Both causes reduce to a
few lines of Python, and `scratch/selfgraph_repro.py` reproduces them with nothing but SelfGraph's own parser and
resolver (no database, no Faultline code):

```
$ python scratch/selfgraph_repro.py
star import inside a package: RecursionError
field assigned from a call to itself: RecursionError
control: an ordinary package: resolved, 2 edges
```

**Cycle A: a star import inside a package's `__init__.py`.**

```python
# pkg/__init__.py
from .sub import *
# pkg/sub.py
A = 1
# app.py
from pkg import Missing        # any name pkg/__init__.py does not bind itself
```

The traceback repeats `_top` -> `_member` -> `_top` with the same file and name. Tracing `_Resolver._import` shows
why: for the star binding in `pkg/__init__.py`, it returns the module `pkg/__init__.py` itself (the same happens with
the absolute form `from pkg.sub import *`). So `_top` falls through to its star loop, asks `_member` for the name in
the star's module, and `_member` calls `_top` on the file it came from. In django this is
`django/db/migrations/__init__.py` (`from .operations import *`), reached by any `migrations.RunPython`.
Two things look wrong: the star's module resolves to the importing package, and the `_top`/`_member` pair has no
"already resolving this" check of the kind `_import` has (`self.active`).

**Cycle B: a field assigned from a call to itself.**

```python
class F:
    def __init__(self):
        self.base = self.base()
```

The traceback repeats `_method` -> `_eval` -> `_resolve` -> `_final` -> `_method`. `_method` evaluates the field's
value with `self._eval(f, b.span.start, b.value, 1)`, which restarts the type-flow depth at 1, so the `_DEPTH` bound
never trips. In django this is `django/contrib/postgres/fields/ranges.py`
(`self.base_field = self.base_field()`).

**Workaround.** A re-entrancy guard on each (`faultline/sg_patch.py`): `_top` returns `None` when it is already
resolving the same `(module, name, types)`, and `_method` when it is already resolving the same `(class, name, args)`.
With both guards django resolves in 20 to 40 seconds per commit. On two projects that resolve without the guards
(requests and flask, one commit each) the facts are identical with and without them: `scratch/guard_check.py`.

**Upstream.** Fixed on main under issue #1408, which describes the same two loops (found there on `openai`,
`pydantic` and `httpx`). Our guards are only needed for the 0.3.0 release.

## 2. `graph.code.index` writes one file per transaction

Indexing a 76-file project through `graph.code.index` did not finish in 15 minutes against a local HydraDB.
`insert.facts` with 810 entities and 1,740 relations took 75 seconds. Writing the same kind of rows over Bolt with
batched `UNWIND` (1,000 rows per statement, four statements in flight) runs at roughly 2,900 nodes and 520 edges per
second on the same machine. For a code graph of many commits that is the difference between minutes and days, so
Faultline uses SelfGraph's parser and resolver in memory and writes the facts itself. A bulk path in the indexer
(collect a file's facts, write per batch, not per fact) would remove the need.

## 3. Sympy is slow to resolve

One sympy commit takes 3 to 17 minutes in the resolver on a loaded six-core laptop (about 700 files, up to 28,000
entities and 90,000 edges), against 20 to 40 seconds for a django commit. Most of the time is in type flow through sympy's deep class hierarchy.
A per-run memo of resolved `(class, name)` lookups would likely help.

## 4. HydraDB Cypher limits we hit, with the message each one gives

| What we wrote | What happened | What works |
|---|---|---|
| `MATCH (n) RETURN count(n)` | not supported | avoid aggregates; keep counts in the application |
| a node with a string `id` in an `UNWIND` write | `UNWIND row 0 field id must be a non-negative integer` | 63-bit integer ids (we hash) |
| `UNWIND ... MATCH (a {id: row.f}), (b {id: row.t}) CREATE (a)-[...]->(b)` | `UNWIND MATCH CREATE endpoints require exactly one label` | label both endpoints: `MATCH (a:L {id: ...}), (b:L {id: ...}) MERGE ...` |
| a filter on a non-id property over a whole label | slow, and times out at 30 s on the larger labels | seek by `id IN [...]`, then traverse |
| the container as the image's user on a named volume | `Permission denied` on `/data` | run with `-u 0`, or chown the volume first |

Seeks by `id IN`, and one- and two-hop traversals from them, are fast (0.1 to 0.5 s), which is what Faultline's
retrieval is built on: the term index is itself nodes and edges, so "find by name" is a seek plus one hop.

## 5. Small things

- `selfgraph.code._languages` does not export `available`; it lives in `selfgraph.code._parse`.
- `bolt_auth` lives in `selfgraph.stores._cypher`, not in `selfgraph.stores.hydradb`.
- On Windows, exporting a commit to disk and walking it with the indexer was slow (115 s plus 158 s for one
  project); reading blobs straight from git objects avoids the checkout.
