"""The code graph in HydraDB: ids, labels, and the seek-and-walk queries every answer is built from.

One graph per repository holds every benchmark commit. A node or edge carries `spans`, the ranges of snapshot
numbers it exists in ("0-12|20-40"; a node's ranges also carry its line numbers), and `lo`/`hi`, the hull of those
ranges. Reading the graph "as of commit k" keeps what has a span covering k.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from typing import Any, Iterable

from neo4j import AsyncGraphDatabase
from selfgraph.stores._cypher import bolt_auth

VERSION = "1"  # bump to load a fresh copy of the graph beside the old one
WALK_TYPES = ("FL_CALLS", "FL_CONSTRUCTS", "FL_EXTENDS", "FL_IMPORTS")
REL = {"CONTAINS": "FL_CONTAINS", "IMPORTS": "FL_IMPORTS", "CALLS": "FL_CALLS", "CONSTRUCTS": "FL_CONSTRUCTS", "EXTENDS": "FL_EXTENDS"}


def slug(repo: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", repo.split("/")[-1])


def label(repo: str) -> str:
    return f"Fl{VERSION}_{slug(repo)}"


def term_label(repo: str) -> str:
    return f"FlT{VERSION}_{slug(repo)}"


def key(repo: str, text: str) -> int:
    """A stable non-negative 63-bit integer id, derived the way SelfGraph's HydraDB store derives its own."""
    digest = hashlib.blake2b(f"fl{VERSION}\x00{repo}\x00{text}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") >> 1


def covers(spans: str, k: int) -> tuple[int, int] | None:
    """Whether a spans string covers snapshot k; returns (line, end_line) of that span, (0, 0) when it has none."""
    for part in spans.split("|"):
        rng, _, rest = part.partition(":")
        lo, _, hi = rng.partition("-")
        if int(lo) <= k <= int(hi):
            if rest:
                line, _, end = rest.partition(":")
                return int(line), int(end)
            return 0, 0
    return None


def split_words(name: str) -> list[str]:
    """Lowercase words of an identifier or path segment: snake_case, CamelCase and dots are all boundaries."""
    out = []
    for piece in re.split(r"[^A-Za-z0-9]+", name):
        out.extend(w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", piece))
    return [w for w in out if len(w) >= 3 and not w.isdigit()]


def name_terms(kind: str, name: str, path: str) -> set[str]:
    """The lookup terms a node answers to: its whole short name, its words, and for a file its path pieces."""
    terms: set[str] = set()
    if kind == "File":
        stem = path.rsplit("/", 1)[-1][:-3]
        segments = [s for s in path[:-3].split("/") if s and s != "__init__"]
        terms.update(s.lower() for s in segments)
        for s in segments:
            terms.update(split_words(s))
        terms.add(path.lower())
        parts = path.lower().split("/")
        for i in range(1, len(parts) - 1):  # path suffixes of two or more segments, so "pkg/mod.py" finds "src/pkg/mod.py"
            terms.add("/".join(parts[i:]))
        if stem != "__init__":
            terms.add(stem.lower())
    else:
        short = name.rsplit(".", 1)[-1]
        terms.add(short.lower())
        terms.add(name.lower())
        terms.update(split_words(short))
    return {t for t in terms if len(t) >= 3}


_DOC = re.compile(r'''(?:[rRuUbB]{0,2})("""|\'\'\')(.*?)(?:\1|\Z)''', re.S)
_DOC_STOP = set("""this that with from have will when then than there their they them which where while into also only such
some more most other each both must should would could been being does used using uses use return returns raise raises given
none true false self param params type types value values name names default object function method class instance called
call calls args kwargs note notes example examples see todo list dict tuple string str int bool float""".split())


def doc_words(text: str, line: int, limit: int = 12) -> list[str]:
    """The first words of the docstring that starts within a few lines of `line` (1-based) in a file's text."""
    lines = text.split("\n")
    window = "\n".join(lines[max(0, line - 1):line + 14])
    match = _DOC.search(window)
    if not match:
        return []
    out: list[str] = []
    for word in re.findall(r"[A-Za-z][A-Za-z_]{3,}", match.group(2)[:300]):
        for w in split_words(word) or [word.lower()]:
            if len(w) >= 4 and w not in _DOC_STOP and w not in out:
                out.append(w)
    return out[:limit]


# Ids per read. HydraDB answers a read on one core and returns rows in the order of the id list, so a seek split into
# small reads sent together gives the same rows in the same order, sooner.
SEEK = 8
HOP = 15


class GraphDB:
    def __init__(self, uri: str | None = None, token: str | None = None) -> None:
        uri = uri or os.environ.get("HYDRADB_URI", "bolt://127.0.0.1:7687")
        if token is None:
            token = os.environ.get("HYDRADB_TOKEN")
        if token is None and os.path.exists(os.path.join(".hydradb", "auth-token")):
            with open(os.path.join(".hydradb", "auth-token"), encoding="utf-8") as f:
                token = f.read().strip()
        self.driver = AsyncGraphDatabase.driver(uri, auth=bolt_auth(token))
        self.queries = 0
        self.seconds = 0.0

    async def close(self) -> None:
        await self.driver.close()

    async def run(self, query: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        import time

        t = time.time()
        async with self.driver.session() as session:
            result = await session.run(query, params or {})
            rows = [r.data() async for r in result]
        self.queries += 1
        self.seconds += time.time() - t
        return rows

    # ---- reads -----------------------------------------------------------------------------------------------

    async def snapshot(self, repo: str, commit: str) -> int | None:
        rows = await self.run("MATCH (s:FlSnap) WHERE s.id IN $ids RETURN s.k AS k", {"ids": [key(repo, "snap\x00" + commit)]})
        return rows[0]["k"] if rows else None

    async def by_terms(self, repo: str, terms: Iterable[str], k: int) -> list[dict[str, Any]]:
        """Nodes named by any of the terms, as of snapshot k. Each row: term, df, and the node."""
        ids = [key(repo, "term\x00" + t) for t in dict.fromkeys(terms)]
        query = (f"MATCH (t:{term_label(repo)})-[:%s]->(n:{label(repo)}) WHERE t.id IN $ids AND n.lo <= $k AND n.hi >= $k "
                 "RETURN t.t AS term, t.df AS df, t.ddf AS ddf, n.id AS id, n.eid AS eid, n.kind AS kind, n.name AS name, n.path AS path, n.sig AS sig, n.spans AS spans")
        jobs = [(how, self.run(query % rel, {"ids": ids[i:i + SEEK], "k": k}))
                for rel, how in (("FL_NAMES", "name"), ("FL_DESCRIBES", "doc")) for i in range(0, len(ids), SEEK)]
        out: list[dict[str, Any]] = []
        for (how, _), rows in zip(jobs, await asyncio.gather(*(job for _, job in jobs))):  # the reads run together; order is kept
            for row in _alive(rows, k):
                row["how"] = how
                out.append(row)
        return out

    async def walk(self, repo: str, ids: list[int], k: int, direction: str, types: Iterable[str] = WALK_TYPES) -> list[dict[str, Any]]:
        """One hop from the given nodes along call, construct, inherit and import edges that hold at snapshot k."""
        lab = label(repo)
        jobs = []
        for rel in types:
            pattern = f"(a:{lab})-[r:{rel}]->(n:{lab})" if direction == "out" else f"(n:{lab})-[r:{rel}]->(a:{lab})"
            for i in range(0, len(ids), HOP):
                jobs.append((rel, self.run(
                    f"MATCH {pattern} WHERE a.id IN $ids AND r.lo <= $k AND r.hi >= $k "
                    "RETURN a.id AS src, r.spans AS rspans, n.id AS id, n.eid AS eid, n.kind AS kind, n.name AS name, n.path AS path, n.sig AS sig, n.spans AS spans",
                    {"ids": ids[i:i + HOP], "k": k},
                )))
        out: list[dict[str, Any]] = []
        for (rel, _), rows in zip(jobs, await asyncio.gather(*(job for _, job in jobs))):
            for row in _alive(rows, k):
                if covers(row.pop("rspans"), k) is not None:
                    row["rel"] = rel[3:]
                    row["direction"] = direction
                    out.append(row)
        return out

    async def contents(self, repo: str, paths: list[str], k: int) -> dict[str, list[dict[str, Any]]]:
        """The declarations of files as of snapshot k: file -CONTAINS-> declaration -CONTAINS-> method."""
        lab = label(repo)
        ids = [key(repo, "file:" + p.lower()) for p in paths]
        out: dict[str, list[dict[str, Any]]] = {p: [] for p in paths}
        frontier = ids
        for _ in range(2):
            if not frontier:
                break
            found: list[int] = []
            for i in range(0, len(frontier), 200):
                rows = await self.run(
                    f"MATCH (a:{lab})-[r:FL_CONTAINS]->(n:{lab}) WHERE a.id IN $ids AND r.lo <= $k AND r.hi >= $k "
                    "RETURN r.spans AS rspans, n.id AS id, n.eid AS eid, n.kind AS kind, n.name AS name, n.path AS path, n.sig AS sig, n.spans AS spans",
                    {"ids": frontier[i:i + 200], "k": k},
                )
                for row in _alive(rows, k):
                    if covers(row.pop("rspans"), k) is not None and row["path"] in out:
                        out[row["path"]].append(row)
                        if row["kind"] == "Class":
                            found.append(row["id"])
            frontier = found
        for rows in out.values():
            rows.sort(key=lambda r: r["line"])
        return out


def _alive(rows: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        at = covers(row.pop("spans"), k)
        if at is not None:
            row["line"], row["end_line"] = at
            out.append(row)
    return out
