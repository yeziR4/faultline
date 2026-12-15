"""The product call: a bug report in, the files to open out, each with the path through the code graph behind it."""
from __future__ import annotations

import json
import os
import time
from typing import Any

from .graphdb import GraphDB
from .retrieve import Config, fetch, rank


def snapshots(repo: str) -> list[str]:
    with open(os.path.join("cache", "graph_load.json"), encoding="utf-8") as f:
        return json.load(f)[repo]["commits"]


def repos() -> dict[str, dict[str, Any]]:
    with open(os.path.join("cache", "graph_load.json"), encoding="utf-8") as f:
        state = json.load(f)
    return {r: {"snapshots": len(v["commits"]), "nodes": v.get("nodes", 0), "edges": sum(v.get("edges", {}).values())} for r, v in state.items()}


def link(repo: str, commit: str, path: str, line: int = 0, end: int = 0) -> str:
    url = f"https://github.com/{repo}/blob/{commit}/{path}"
    if line:
        url += f"#L{line}" + (f"-L{end}" if end and end != line else "")
    return url


def present(repo: str, commit: str, ranked: list[dict[str, Any]], top: int = 10) -> list[dict[str, Any]]:
    """Ranked files as the interface shows them: declarations with lines and links, and the edges that reached them."""
    out = []
    for f in ranked[:top]:
        declares = [{
            "name": m["name"], "kind": m["kind"], "line": m["line"], "end_line": m["end_line"], "signature": m.get("sig", ""),
            "score": round(m["score"], 2), "url": link(repo, commit, f["path"], m["line"], m["end_line"]),
        } for m in f["matched"] if m["kind"] != "File"][:6]
        linked, seen = [], set()
        for w in f["reached"]:
            a, b = (w["from"], w["name"]) if w["direction"] == "out" else (w["name"], w["from"])
            if (a, w["rel"], b) in seen or len(linked) == 5:
                continue
            seen.add((a, w["rel"], b))
            linked.append({"from": a or f["path"], "rel": w["rel"], "to": b, "gain": round(w["gain"], 2),
                           "url": link(repo, commit, w["path"], w["line"], w["end_line"])})
        similar = [{"a": a, "b": b, "score": round(s, 3), "url": link(repo, commit, f["path"], a, b)} for s, a, b in f.get("chunks", [])[:2]]
        out.append({"path": f["path"], "score": round(f["score"], 4), "url": link(repo, commit, f["path"]),
                    "graph_rank": f.get("graph_rank"), "vector_rank": f.get("vector_rank"),
                    "declares": declares, "linked": linked, "similar": similar})
    return out


_stores: dict[str, dict] = {}


def semantic_seeds(repo: str, commit: str, text: str) -> tuple[list[str], list] | None:
    """The same chunks the vector baseline finds, when this repository's embeddings are on disk."""
    from . import vector

    if not os.path.exists(vector.store_path(repo)):
        return None
    if repo not in _stores:
        _stores.clear()
        _stores[repo] = vector.load_store(repo)
    try:
        hits = vector.VectorIndex(repo, commit, _stores[repo]).search(vector.embed_query(text), top=400)
    except KeyError:
        return None
    return vector.rank_files(hits)[:50], [(round(s, 4), p, a, b) for s, p, a, b in hits[:60]]


async def locate(db: GraphDB, repo: str, commit: str | None, text: str, cfg: Config) -> dict[str, Any]:
    """Answer one report against the graph as of a commit (the newest indexed commit when none is given)."""
    from .fuse import fuse

    commits = snapshots(repo)
    commit = commit or commits[-1]
    if commit not in commits:
        raise ValueError(f"{commit} is not an indexed commit of {repo}")
    k = commits.index(commit)
    t, q0 = time.time(), db.queries
    raw = await fetch(db, repo, k, text, cfg)
    ranked = rank(raw, cfg)
    graph_seconds = time.time() - t
    seeds = semantic_seeds(repo, commit, text)
    fused = fuse(ranked, seeds[0], seeds[1]) if seeds else fuse(ranked, [], [])
    return {"repo": repo, "commit": commit, "snapshot": k, "snapshots": len(commits), "seconds": round(time.time() - t, 2),
            "graph_seconds": round(graph_seconds, 2), "semantic": bool(seeds),
            "queries": db.queries - q0, "terms": len(raw["weights"]), "files": present(repo, commit, fused)}
