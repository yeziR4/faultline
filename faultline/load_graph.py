"""Step 2: merge each repository's snapshots into one versioned graph and write it to HydraDB.

Every node and edge gets the ranges of snapshots it exists in, so the graph holds all benchmark commits at once and
is read "as of" any of them. Writes are batched UNWIND statements over Bolt.

    python -m faultline.load_graph --split dev,test
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import time

from .build_facts import commit_time, facts_path, load_facts, load_instances, repo_dir
from .gitsnap import Repo
from .graphdb import REL, GraphDB, doc_words, key, label, name_terms, term_label

BATCH = 1000
SCHEMA = 2  # 2: path-suffix terms and docstring words
MAX_DF = 400  # a term naming more nodes than this is too common to seek on


def _spans(ranges: list[list[int]]) -> str:
    return "|".join(f"{r[0]}-{r[1]}" + (f":{r[2]}:{r[3]}" if len(r) > 2 else "") for r in ranges)


def merge(repo: str, commits: list[str]) -> tuple[list[dict], dict[str, list[dict]], list[dict], list[dict], list[dict]]:
    """Fold the snapshots of one repository, oldest first, into node rows, edge rows by type, term rows and name rows."""
    nodes: dict[str, dict] = {}
    edges: dict[tuple[str, str, str], list[list[int]]] = {}
    git = Repo(repo_dir(repo))
    for k, commit in enumerate(commits):
        snap = load_facts(repo, commit)
        for eid, (kind, name, path, line, end, sig) in snap["nodes"].items():
            if eid not in nodes:  # the docstring as first written: reading as of any later commit never sees newer words
                text = git.text(snap["files"].get(path, "")) if path in snap["files"] else None
                words = doc_words(text, 1 if kind == "File" else line) if text else []
                nodes[eid] = {"kind": kind, "name": name, "path": path, "sig": sig, "ranges": [], "doc": words}
            node = nodes[eid]
            node["sig"] = sig
            last = node["ranges"][-1] if node["ranges"] else None
            if last and last[1] == k - 1 and last[2] == line and last[3] == end:
                last[1] = k
            else:
                node["ranges"].append([k, k, line, end])
        for edge in snap["edges"]:
            ranges = edges.setdefault(edge, [])
            if ranges and ranges[-1][1] == k - 1:
                ranges[-1][1] = k
            else:
                ranges.append([k, k])
    git.close()
    node_rows, by_term, by_doc = [], collections.defaultdict(list), collections.defaultdict(list)
    for eid, n in nodes.items():
        nid = key(repo, eid)
        node_rows.append({
            "id": nid, "eid": eid, "kind": n["kind"], "name": n["name"], "path": n["path"] or "", "sig": (n["sig"] or "")[:300],
            "lo": n["ranges"][0][0], "hi": n["ranges"][-1][1], "spans": _spans(n["ranges"]),
        })
        named = name_terms(n["kind"], n["name"], n["path"] or "")
        for term in named:
            by_term[term].append(nid)
        for word in n["doc"]:
            if word not in named:
                by_doc[word].append(nid)
    edge_rows: dict[str, list[dict]] = collections.defaultdict(list)
    for (f, typ, t), ranges in edges.items():
        edge_rows[REL[typ]].append({
            "id": key(repo, f"{f}|{typ}|{t}"), "f": key(repo, f), "t": key(repo, t),
            "lo": ranges[0][0], "hi": ranges[-1][1], "spans": _spans(ranges),
        })
    term_rows, name_rows, doc_rows = [], [], []
    for term in set(by_term) | set(by_doc):
        tid = key(repo, "term\x00" + term)
        ids, docs = by_term.get(term, []), by_doc.get(term, [])
        term_rows.append({"id": tid, "t": term, "df": len(ids), "ddf": len(docs)})
        if len(ids) <= MAX_DF:
            name_rows.extend({"id": key(repo, f"names\x00{term}\x00{nid}"), "f": tid, "t": nid} for nid in ids)
        if len(docs) <= MAX_DF:
            doc_rows.extend({"id": key(repo, f"doc\x00{term}\x00{nid}"), "f": tid, "t": nid} for nid in docs)
    return node_rows, edge_rows, term_rows, name_rows, doc_rows


async def _send(db: GraphDB, query: str, batch: list[dict], sem: asyncio.Semaphore) -> None:
    """One UNWIND write. A batch that hits HydraDB's 30 s query limit is halved and sent again (the writes are MERGEs)."""
    try:
        async with sem:
            await db.run(query, {"rows": batch})
    except Exception as exc:  # neo4j ClientError: Transaction.Terminated, query timeout
        if "timeout" not in str(exc).lower() or len(batch) < 20:
            raise
        mid = len(batch) // 2
        await _send(db, query, batch[:mid], sem)
        await _send(db, query, batch[mid:], sem)


async def _write_nodes(db: GraphDB, lab: str, rows: list[dict], sem: asyncio.Semaphore) -> None:
    if not rows:
        return
    sets = ", ".join(f"n.{c} = row.{c}" for c in rows[0] if c != "id")

    query = f"UNWIND $rows AS row MERGE (n {{id: row.id}}) SET n:{lab}, {sets}"
    await asyncio.gather(*(_send(db, query, rows[i:i + BATCH], sem) for i in range(0, len(rows), BATCH)))


async def _write_edges(db: GraphDB, a: str, b: str, rel: str, rows: list[dict], sem: asyncio.Semaphore) -> None:
    if not rows:
        return
    cols = [c for c in rows[0] if c not in ("id", "f", "t")]
    sets = (" SET " + ", ".join(f"r.{c} = row.{c}" for c in cols)) if cols else ""

    query = f"UNWIND $rows AS row MATCH (a:{a} {{id: row.f}}), (b:{b} {{id: row.t}}) MERGE (a)-[r:{rel} {{id: row.id}}]->(b){sets}"
    await asyncio.gather(*(_send(db, query, rows[i:i + BATCH], sem) for i in range(0, len(rows), BATCH)))


async def load_repo(db: GraphDB, repo: str, commits: list[str], parallel: int) -> dict:
    t = time.time()
    node_rows, edge_rows, term_rows, name_rows, doc_rows = merge(repo, commits)
    merged = time.time() - t
    sem = asyncio.Semaphore(parallel)
    lab, tlab = label(repo), term_label(repo)
    t = time.time()
    snaps = [{"id": key(repo, "snap\x00" + c), "repo": repo, "commit": c, "k": k, "ts": commit_time(repo, c)} for k, c in enumerate(commits)]
    await _write_nodes(db, "FlSnap", snaps, sem)
    await _write_nodes(db, lab, node_rows, sem)
    await _write_nodes(db, tlab, term_rows, sem)
    for rel, rows in edge_rows.items():
        await _write_edges(db, lab, lab, rel, rows, sem)
    await _write_edges(db, tlab, lab, "FL_NAMES", name_rows, sem)
    await _write_edges(db, tlab, lab, "FL_DESCRIBES", doc_rows, sem)
    stats = {
        "repo": repo, "snapshots": len(commits), "nodes": len(node_rows), "terms": len(term_rows),
        "edges": {rel: len(rows) for rel, rows in edge_rows.items()}, "name_edges": len(name_rows), "doc_edges": len(doc_rows),
        "merge_seconds": round(merged, 1), "write_seconds": round(time.time() - t, 1),
    }
    print(json.dumps(stats), flush=True)
    return stats


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="dev,test")
    ap.add_argument("--repo", default=None)
    ap.add_argument("--parallel", type=int, default=4)
    args = ap.parse_args()
    by_repo: dict[str, set[str]] = {}
    for r in load_instances(args.split.split(",")):
        if args.repo in (None, r["repo"]):
            by_repo.setdefault(r["repo"], set()).add(r["base_commit"])
    db = GraphDB()
    os.makedirs("cache", exist_ok=True)
    state_path = os.path.join("cache", "graph_load.json")
    state = json.load(open(state_path)) if os.path.exists(state_path) else {}
    skipped = 0
    for repo, commits in sorted(by_repo.items(), key=lambda kv: len(kv[1])):
        ordered = sorted(commits, key=lambda c: (commit_time(repo, c), c))
        missing = [c for c in ordered if not os.path.exists(facts_path(repo, c))]
        if missing:
            print(f"{repo}: skipped, {len(missing)} commits have no facts yet (run faultline.build_facts)", flush=True)
            skipped += 1
            continue
        if state.get(repo, {}).get("commits") == ordered and state[repo].get("schema") == SCHEMA:
            print(f"{repo}: already loaded", flush=True)
            continue
        stats = await load_repo(db, repo, ordered, args.parallel)
        state[repo] = {"commits": ordered, "schema": SCHEMA, **stats}
        with open(state_path, "w") as f:
            json.dump(state, f, indent=1)
    await db.close()
    if skipped:
        raise SystemExit(f"{skipped} repositories were skipped")


if __name__ == "__main__":
    asyncio.run(main())
