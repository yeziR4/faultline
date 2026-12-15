"""The graph retriever: find where a bug lives by seeking names in the graph and walking its edges.

Every step is a HydraDB query against the graph as of the issue's commit:

  1. seek    the declarations and files the issue names (Term -NAMES-> node)
  2. walk    one hop from the best-matched declarations along CALLS, CONSTRUCTS, EXTENDS and IMPORTS, both ways
  3. rank    files by what they declare and by what reaches them, keeping the path that explains each score

Nothing here embeds text or scans file contents.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any

from .graphdb import GraphDB
from .issue import issue_terms


@dataclass
class Config:
    max_terms: int = 220  # terms looked up per issue
    max_seeds: int = 60  # declarations the walk starts from
    idf_base: float = 3000.0
    exact: float = 1.0  # the term is the declaration's name
    word: float = 0.35  # the term is one word of the name
    doc: float = 0.25  # the term is a word of the declaration's docstring
    file_suffix: float = 2.4  # the term is the end of the file's path, two or more segments
    file_path: float = 3.0  # the term is the file's path
    file_stem: float = 1.2  # the term is the file's name
    file_word: float = 0.5  # the term is a folder or a word of the file's name
    method_factor: float = 0.8  # a method match counts a little less than a class or function match
    walk: dict[tuple[str, str], float] = field(default_factory=lambda: {
        ("CALLS", "out"): 0.25, ("CALLS", "in"): 0.25, ("CONSTRUCTS", "out"): 0.25, ("CONSTRUCTS", "in"): 0.2,
        ("EXTENDS", "out"): 0.35, ("EXTENDS", "in"): 0.2, ("IMPORTS", "out"): 0.1, ("IMPORTS", "in"): 0.1,
    })
    walk_scale: float = 1.0
    size_penalty: float = 0.0  # divides a file's score by (1 + size_penalty * log(1 + matched declarations))
    as_of: bool = True  # read the graph as of the issue's commit; False reads the newest snapshot instead


def idf(df: int, cfg: Config) -> float:
    return math.log(1.0 + cfg.idf_base / max(1, df))


def _match(term: str, node: dict[str, Any], cfg: Config) -> float:
    if node.get("how") == "doc":
        return cfg.doc
    if node["kind"] == "File":
        path = node["path"].lower()
        if term == path:
            return cfg.file_path
        if "/" in term and path.endswith("/" + term):
            return cfg.file_suffix
        stem = path.rsplit("/", 1)[-1][:-3]
        parent = path.rsplit("/", 2)[-2] if "/" in path else ""
        if term == stem or (stem == "__init__" and term == parent):
            return cfg.file_stem
        return cfg.file_word
    name = node["name"].lower()
    factor = cfg.method_factor if node["kind"] == "Method" else 1.0
    if term == name or term == name.rsplit(".", 1)[-1]:
        return cfg.exact * factor
    return cfg.word * factor


def _is_exact(term: str, node: dict[str, Any]) -> bool:
    name = node["name"].lower()
    return term == name or term == name.rsplit(".", 1)[-1]


async def fetch(db: GraphDB, repo: str, k: int, text: str, cfg: Config) -> dict[str, Any]:
    """The graph reads for one issue: the seek rows and the walk rows. Scoring happens in `rank`."""
    weights = issue_terms(text)
    terms = sorted(weights, key=lambda t: -weights[t])[:cfg.max_terms]
    hits = await db.by_terms(repo, terms, k)
    seed_score: dict[int, float] = {}
    for h in hits:
        if h["kind"] != "File" and h.get("how") != "doc" and _is_exact(h["term"], h):
            s = weights[h["term"]] * idf(h["df"], cfg)
            seed_score[h["id"]] = max(seed_score.get(h["id"], 0.0), s)
    seeds = sorted(seed_score, key=lambda i: -seed_score[i])[:cfg.max_seeds]
    file_hits: dict[int, float] = {}
    for h in hits:
        if h["kind"] == "File" and h.get("how") != "doc":
            s = weights[h["term"]] * idf(h["df"], cfg) * _match(h["term"], h, cfg)
            file_hits[h["id"]] = file_hits.get(h["id"], 0.0) + s
    file_seeds = sorted(file_hits, key=lambda i: -file_hits[i])[:20]
    jobs = []
    if seeds:
        jobs.append(db.walk(repo, seeds, k, "out", ("FL_CALLS", "FL_CONSTRUCTS", "FL_EXTENDS")))
        jobs.append(db.walk(repo, seeds, k, "in", ("FL_CALLS", "FL_CONSTRUCTS", "FL_EXTENDS")))
    if file_seeds:
        jobs.append(db.walk(repo, file_seeds, k, "out", ("FL_IMPORTS",)))
        jobs.append(db.walk(repo, file_seeds, k, "in", ("FL_IMPORTS",)))
    walked: list[dict[str, Any]] = [row for rows in await asyncio.gather(*jobs) for row in rows]  # eight reads at once, order kept
    return {"weights": weights, "hits": hits, "walked": walked}


def rank(raw: dict[str, Any], cfg: Config, use_walk: bool = True) -> list[dict[str, Any]]:
    """Files ranked by score, each with the evidence behind it: matched declarations and the edges that reached it."""
    weights = raw["weights"]
    per_file: dict[str, dict[str, float]] = {}
    node_score: dict[int, float] = {}
    nodes: dict[int, dict[str, Any]] = {}
    matched: dict[str, dict[int, float]] = {}
    for h in raw["hits"]:
        df = (h.get("ddf") or 1) if h.get("how") == "doc" else h["df"]
        s = weights.get(h["term"], 0.0) * idf(df, cfg) * _match(h["term"], h, cfg)
        if s <= 0:
            continue
        terms = per_file.setdefault(h["path"], {})
        terms[h["term"]] = max(terms.get(h["term"], 0.0), s)
        nodes[h["id"]] = h
        node_score[h["id"]] = node_score.get(h["id"], 0.0) + s
        matched.setdefault(h["path"], {})[h["id"]] = node_score[h["id"]]
    scores = {path: sum(terms.values()) for path, terms in per_file.items()}
    if cfg.size_penalty:
        for path in scores:
            scores[path] /= 1.0 + cfg.size_penalty * math.log(1.0 + len(matched.get(path, {})))
    reached: dict[str, list[tuple[float, dict[str, Any]]]] = {}
    if use_walk:
        degree: dict[tuple[int, str, str], int] = {}
        for w in raw["walked"]:
            key = (w["src"], w["rel"], w["direction"])
            degree[key] = degree.get(key, 0) + 1
        gain: dict[tuple[str, int], float] = {}
        for w in raw["walked"]:
            src = node_score.get(w["src"], 0.0)
            beta = cfg.walk.get((w["rel"], w["direction"]), 0.0) * cfg.walk_scale
            if not src or not beta or not w["path"]:
                continue
            amount = beta * src / math.sqrt(degree[(w["src"], w["rel"], w["direction"])])
            key = (w["path"], w["src"])
            if amount > gain.get(key, 0.0):
                gain[key] = amount
            reached.setdefault(w["path"], []).append((amount, w))
        for (path, _), amount in gain.items():
            scores[path] = scores.get(path, 0.0) + amount
    out = []
    for path in sorted(scores, key=lambda p: (-scores[p], p)):
        decls = sorted(matched.get(path, {}).items(), key=lambda kv: -kv[1])
        out.append({
            "path": path, "score": scores[path],
            "matched": [nodes[i] | {"score": s} for i, s in decls[:12]],
            "reached": [w | {"gain": a, "from": nodes.get(w["src"], {}).get("name", "")} for a, w in sorted(reached.get(path, []), key=lambda x: -x[0])[:8]],
        })
    return out
