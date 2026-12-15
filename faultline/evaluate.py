"""Step 4: run a retriever over a split and score where it ranks the file the real fix changed.

    python -m faultline.evaluate graph  --split test     # seek and walk in HydraDB, as of each issue's commit
    python -m faultline.evaluate vector --split test     # the vector RAG baseline
    python -m faultline.evaluate faultline --split test  # the graph's files fused with the semantic seeds' files
    python -m faultline.evaluate score  --split test

Rankings are written to results/<split>/<system>.jsonl, one line per issue, so every number can be recomputed.
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import pickle
import random
import time

from .build_facts import load_instances

KS = (1, 3, 5, 10)


def out_path(split: str, system: str) -> str:
    os.makedirs(os.path.join("results", split), exist_ok=True)
    return os.path.join("results", split, system + ".jsonl")


def read_rankings(split: str, system: str) -> dict[str, dict]:
    with open(out_path(split, system), encoding="utf-8") as f:
        return {r["instance_id"]: r for r in map(json.loads, f)}


def hit(ranked: list[str], gold: list[str], k: int) -> bool:
    """Every file the fix changed is in the top k."""
    top = set(ranked[:k])
    return all(g in top for g in gold)


def metrics(rows: list[dict], rankings: dict[str, list[str]]) -> dict[str, float]:
    out: dict[str, float] = {}
    n = len(rows)
    for k in KS:
        out[f"acc@{k}"] = sum(hit(rankings.get(r["instance_id"], []), r["gold_files"], k) for r in rows) / n
    rr = 0.0
    for r in rows:
        ranked = rankings.get(r["instance_id"], [])
        pos = [ranked.index(g) + 1 for g in r["gold_files"] if g in ranked]
        rr += 1.0 / min(pos) if pos else 0.0
    out["mrr"] = rr / n
    return out


def bootstrap(rows: list[dict], a: dict[str, list[str]], b: dict[str, list[str]], k: int, rounds: int = 5000, seed: int = 7) -> tuple[float, float, float]:
    """Difference in acc@k between two systems (a minus b) with a 95% interval, resampling issues."""
    da = [hit(a.get(r["instance_id"], []), r["gold_files"], k) - hit(b.get(r["instance_id"], []), r["gold_files"], k) for r in rows]
    rng = random.Random(seed)
    n = len(da)
    means = sorted(sum(da[rng.randrange(n)] for _ in range(n)) / n for _ in range(rounds))
    return sum(da) / n, means[int(0.025 * rounds)], means[int(0.975 * rounds)]


def raw_path(split: str, instance_id: str) -> str:
    os.makedirs(os.path.join("cache", "raw", split), exist_ok=True)
    return os.path.join("cache", "raw", split, instance_id + ".pkl.gz")


async def run_graph(split: str, limit: int | None, refresh: bool, as_of: bool) -> None:
    from .graphdb import GraphDB
    from .load_graph import SCHEMA
    from .retrieve import Config, fetch, rank

    skipped: set[str] = set()

    cfg = load_config()
    cfg.as_of = as_of
    system = "graph" if as_of else "graph_stale"
    db = GraphDB()
    rows = load_instances([split])[:limit]
    newest: dict[str, int] = {}
    state = json.load(open(os.path.join("cache", "graph_load.json")))
    # The as-of run also writes the same reads ranked without the one-hop walk: what the edges add, on the same questions.
    with open(out_path(split, system), "w", encoding="utf-8") as out, \
            open(out_path(split, "graph_nowalk") if as_of else os.devnull, "w", encoding="utf-8") as out_nowalk:
        for i, r in enumerate(rows):
            if state.get(r["repo"], {}).get("schema") != SCHEMA or r["base_commit"] not in state[r["repo"]]["commits"]:
                skipped.add(r["repo"])  # this project's graph is not loaded yet: python -m faultline.load_graph
                continue
            path = raw_path(split, r["instance_id"]) if as_of else raw_path(split + "_stale", r["instance_id"])
            t = time.time()
            q0, s0 = db.queries, db.seconds
            if os.path.exists(path) and not refresh:
                with gzip.open(path, "rb") as f:
                    raw = pickle.load(f)
            else:
                if as_of:
                    k = await db.snapshot(r["repo"], r["base_commit"])
                else:
                    k = newest.setdefault(r["repo"], len(state[r["repo"]]["commits"]) - 1)
                for attempt in range(3):  # a read that hits HydraDB's 30 s limit on a busy machine is asked again
                    try:
                        t = time.time()
                        q0, s0 = db.queries, db.seconds
                        raw = await fetch(db, r["repo"], k, r["problem_statement"], cfg)
                        break
                    except Exception as exc:
                        if attempt == 2 or "timeout" not in str(exc).lower():
                            raise
                raw["k"] = k
                raw["queries"], raw["db_seconds"], raw["seconds"] = db.queries - q0, db.seconds - s0, time.time() - t
                with gzip.open(path + ".tmp", "wb", compresslevel=3) as f:
                    pickle.dump(raw, f)
                os.replace(path + ".tmp", path)
            ranked = rank(raw, cfg)
            out.write(json.dumps({
                "instance_id": r["instance_id"], "k": raw["k"], "ranked": [x["path"] for x in ranked[:50]],
                "seconds": raw["seconds"], "db_seconds": raw["db_seconds"], "queries": raw["queries"],
            }) + "\n")
            out_nowalk.write(json.dumps({
                "instance_id": r["instance_id"], "k": raw["k"], "ranked": [x["path"] for x in rank(raw, cfg, use_walk=False)[:50]],
                "seconds": raw["seconds"], "db_seconds": raw["db_seconds"], "queries": raw["queries"],
            }) + "\n")
            if (i + 1) % 25 == 0:
                print(f"{system} {split}: {i + 1}/{len(rows)}", flush=True)
    if skipped:
        print("graph not loaded yet, left out:", ", ".join(sorted(skipped)), flush=True)
    await db.close()


def run_vector(split: str, limit: int | None) -> None:
    from . import vector

    rows = load_instances([split])[:limit]
    stores: dict[str, dict] = {}
    skipped: set[str] = set()
    rows.sort(key=lambda r: r["repo"])
    with open(out_path(split, "vector"), "w", encoding="utf-8") as out:
        for i, r in enumerate(rows):
            try:
                store = stores.get(r["repo"])
                if store is None:
                    stores.clear()
                    store = stores[r["repo"]] = vector.load_store(r["repo"])
                index = vector.VectorIndex(r["repo"], r["base_commit"], store)
            except (KeyError, FileNotFoundError):  # this project is not embedded yet: python -m faultline.vector
                skipped.add(r["repo"])
                continue
            t = time.time()
            q = vector.embed_query(r["problem_statement"])
            hits = index.search(q, top=400)
            seconds = time.time() - t
            out.write(json.dumps({
                "instance_id": r["instance_id"], "ranked": vector.rank_files(hits)[:50],
                "chunks": [(round(s, 4), p, a, b) for s, p, a, b in hits[:60]], "seconds": seconds,
            }) + "\n")
            if (i + 1) % 25 == 0:
                print(f"vector {split}: {i + 1}/{len(rows)}", flush=True)
    if skipped:
        print("not embedded yet, left out:", ", ".join(sorted(skipped)), flush=True)


def fused_for(split: str, r: dict, vector_row: dict, cfg) -> list[dict]:
    """Faultline's ranking for one issue: the graph's files fused with the semantic seeds' files."""
    from .fuse import fuse
    from .retrieve import rank

    with gzip.open(raw_path(split, r["instance_id"]), "rb") as f:
        raw = pickle.load(f)
    return fuse(rank(raw, cfg), vector_row["ranked"], vector_row["chunks"])


def run_faultline(split: str) -> None:
    cfg = load_config()
    graph, vector = read_rankings(split, "graph"), read_rankings(split, "vector")
    with open(out_path(split, "faultline"), "w", encoding="utf-8") as out:
        for r in load_instances([split]):
            i = r["instance_id"]
            if i not in graph or i not in vector:
                continue
            t = time.time()
            fused = fused_for(split, r, vector[i], cfg)
            out.write(json.dumps({
                "instance_id": i, "ranked": [x["path"] for x in fused[:50]],
                "seconds": graph[i]["seconds"] + vector[i]["seconds"] + time.time() - t,
                "graph_seconds": graph[i]["seconds"], "vector_seconds": vector[i]["seconds"], "queries": graph[i]["queries"],
            }) + "\n")


def load_config():
    from .retrieve import Config

    cfg = Config()
    path = "config.json"
    if os.path.exists(path):
        data = json.load(open(path))
        for key, value in data.items():
            if key == "walk":
                cfg.walk = {tuple(k.split("|")): v for k, v in value.items()}
            else:
                setattr(cfg, key, value)
    return cfg


def score(split: str, systems: list[str]) -> dict:
    rows = load_instances([split])
    table = {}
    ranks = {}
    for system in systems:
        if not os.path.exists(out_path(split, system)):
            continue
        data = read_rankings(split, system)
        ranks[system] = {i: d["ranked"] for i, d in data.items()}
        part = [r for r in rows if r["instance_id"] in data]
        m = metrics(part, ranks[system])
        m["n"] = len(part)
        m["seconds_per_question"] = sum(d["seconds"] for d in data.values()) / max(1, len(data))
        table[system] = m
    print(f"{'system':14s} {'n':>4s} " + " ".join(f"{'acc@%d' % k:>7s}" for k in KS) + f" {'mrr':>7s} {'s/q':>7s}")
    for system, m in table.items():
        print(f"{system:14s} {m['n']:4d} " + " ".join(f"{m['acc@%d' % k] * 100:6.1f}%" for k in KS) + f" {m['mrr']:7.3f} {m['seconds_per_question']:7.2f}")
    if "faultline" in ranks and "vector" in ranks:
        both = [r for r in rows if r["instance_id"] in ranks["faultline"] and r["instance_id"] in ranks["vector"]]
        for k in KS:
            d, lo, hi = bootstrap(both, ranks["faultline"], ranks["vector"], k)
            print(f"faultline - vector, acc@{k}: {d * 100:+.1f} points (95% interval {lo * 100:+.1f} to {hi * 100:+.1f}, n={len(both)})")
            table[f"faultline_minus_vector_acc@{k}"] = {"diff": d, "lo": lo, "hi": hi, "n": len(both)}
        by_repo: dict[str, dict] = {}
        for r in both:
            m = by_repo.setdefault(r["repo"], {"n": 0, "faultline": 0, "graph": 0, "vector": 0})
            m["n"] += 1
            for system in ("faultline", "graph", "vector"):
                m[system] += hit(ranks.get(system, {}).get(r["instance_id"], []), r["gold_files"], 1)
        for m in by_repo.values():
            for system in ("faultline", "graph", "vector"):
                m[system] /= m["n"]
        with open(os.path.join("results", split, "by_repo.json"), "w") as f:
            json.dump(by_repo, f, indent=1)
        # Head to head at rank 1, and where the baseline had the file on the questions only Faultline gets.
        h = {"both": 0, "faultline_only": 0, "vector_only": 0, "neither": 0, "baseline_rank_on_faultline_only": {"2-3": 0, "4-10": 0, "beyond 10": 0}}
        for r in both:
            i, gold = r["instance_id"], r["gold_files"]
            f1, v1 = hit(ranks["faultline"][i], gold, 1), hit(ranks["vector"][i], gold, 1)
            h["both" if f1 and v1 else "faultline_only" if f1 else "vector_only" if v1 else "neither"] += 1
            if f1 and not v1:
                h["baseline_rank_on_faultline_only"]["2-3" if hit(ranks["vector"][i], gold, 3) else "4-10" if hit(ranks["vector"][i], gold, 10) else "beyond 10"] += 1
        table["head_to_head"] = h
        print("right file first: both", h["both"], "| only faultline", h["faultline_only"], "| only vector", h["vector_only"], "| neither", h["neither"],
              "| baseline's rank for the file on faultline-only questions:", h["baseline_rank_on_faultline_only"])
    return table


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["graph", "graph_stale", "vector", "faultline", "score"])
    ap.add_argument("--split", default="test")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    if args.what == "graph":
        asyncio.run(run_graph(args.split, args.limit, args.refresh, True))
    elif args.what == "graph_stale":
        asyncio.run(run_graph(args.split, args.limit, args.refresh, False))
    elif args.what == "vector":
        run_vector(args.split, args.limit)
    elif args.what == "faultline":
        run_faultline(args.split)
    else:
        table = score(args.split, ["faultline", "vector", "graph", "graph_nowalk", "graph_stale"])
        with open(os.path.join("results", args.split, "retrieval_scores.json"), "w") as f:
            json.dump(table, f, indent=1)


if __name__ == "__main__":
    main()
