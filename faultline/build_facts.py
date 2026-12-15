"""Step 1: turn every benchmark commit into code-graph facts with SelfGraph's parser and resolver.

For each (repository, base commit) of the benchmark we read the Python files straight from git objects, parse them
with `selfgraph.code` (tree-sitter), resolve calls, imports and inheritance with SelfGraph's resolver, and keep the
compact facts in cache/facts/<repo>/<commit>.pkl.gz. Parsed files are reused between commits of one repository by
blob hash, so an unchanged file is parsed once.

    python -m faultline.build_facts --split test --workers 5
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import pickle
import subprocess
import sys
import threading
import time
from multiprocessing import Pool

from .paths import in_corpus

KEEP_ENTITIES = {"File", "Class", "Function", "Method"}
KEEP_RELATIONS = {"CONTAINS", "IMPORTS", "CALLS", "CONSTRUCTS", "EXTENDS"}
FACTS_DIR = os.path.join("cache", "facts")


def repo_dir(repo: str) -> str:
    return os.path.join("repos", repo.replace("/", "__"))


def facts_path(repo: str, commit: str) -> str:
    return os.path.join(FACTS_DIR, repo.replace("/", "__"), commit + ".pkl.gz")


def load_instances(splits: list[str]) -> list[dict]:
    rows = []
    for split in splits:
        with open(os.path.join("data", f"swebench_lite_{split}.jsonl"), encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                row["split"] = split
                rows.append(row)
    return rows


def commit_time(repo: str, commit: str) -> int:
    out = subprocess.run(["git", "-C", repo_dir(repo), "log", "-1", "--format=%ct", commit], capture_output=True, check=True)
    return int(out.stdout.strip())


def load_facts(repo: str, commit: str) -> dict:
    with gzip.open(facts_path(repo, commit), "rb") as f:
        return pickle.load(f)


def snapshot(git, commit: str, cache: dict) -> dict:
    """Facts of one commit: nodes, edges, and the corpus files with their blob hashes."""
    from selfgraph.code._facts import assign_ids, file_facts
    from selfgraph.code._model import ProjectModel, SourceFile
    from selfgraph.code._parse import parse_file
    from selfgraph.code._resolve import resolve

    files = [(p, s) for p, s in git.tree(commit) if in_corpus(p)]
    models, kept = [], {}
    for path, sha in files:
        key = (path, sha)
        if key not in cache:
            text = git.text(sha)
            model = None
            if text is not None:
                try:
                    model = parse_file(SourceFile(0, path, path, "python", text))
                except (RuntimeError, ValueError):
                    model = None
            cache[key] = model
        if cache[key] is not None:
            models.append(cache[key])
            kept[path] = sha
    project = ProjectModel(roots=["/snapshot"], names=[""], files=models, configs=[])
    assign_ids(project)
    by_file: dict[str, list] = {}
    for edge in resolve(project):
        by_file.setdefault(edge.source_id, []).append(edge)
    nodes: dict[str, tuple] = {}
    edges: set[tuple[str, str, str]] = set()
    for model in models:
        facts = file_facts(model, by_file.get(model.source.source_id, []))
        for e in facts["entities"]:
            if e["type"] in KEEP_ENTITIES:
                p = e["properties"]
                nodes[e["id"]] = (e["type"], e["name"], p.get("path"), p.get("line", 0), p.get("end_line", p.get("lines", 0)), p.get("signature", ""))
        for r in facts["relations"]:
            if r["type"] in KEEP_RELATIONS:
                edges.add((r["from_entity"], r["type"], r["to_entity"]))
    edges = {e for e in edges if e[0] in nodes and e[2] in nodes}
    return {"commit": commit, "nodes": nodes, "edges": edges, "files": kept}


def _work(job: tuple[str, list[str]]) -> list[tuple[str, str, float, int, int, int]]:
    repo, commits = job
    done: list = []

    def run() -> None:
        from . import sg_patch
        from .gitsnap import Repo

        sg_patch.apply()
        git = Repo(repo_dir(repo))
        cache: dict = {}
        for commit in commits:
            path = facts_path(repo, commit)
            if os.path.exists(path):
                continue
            t = time.time()
            try:
                snap = snapshot(git, commit, cache)
            except Exception as exc:  # recorded, never hidden: the run fails at the end if any commit failed
                done.append((repo, commit, -1.0, 0, 0, 0))
                print(f"FAILED {repo} {commit[:10]}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with gzip.open(path + ".tmp", "wb", compresslevel=3) as f:
                pickle.dump(snap, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(path + ".tmp", path)
            done.append((repo, commit, time.time() - t, len(snap["files"]), len(snap["nodes"]), len(snap["edges"])))
            print(f"{repo} {commit[:10]} {time.time() - t:5.1f}s files={len(snap['files'])} nodes={len(snap['nodes'])} edges={len(snap['edges'])}", flush=True)
        git.close()

    sys.setrecursionlimit(100000)
    threading.stack_size(255 * 1024 * 1024)
    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    return done


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="dev,test")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--small-first", action="store_true")
    ap.add_argument("--repo", default=None)
    args = ap.parse_args()
    rows = load_instances(args.split.split(","))
    by_repo: dict[str, set[str]] = {}
    for r in rows:
        if args.repo in (None, r["repo"]):
            by_repo.setdefault(r["repo"], set()).add(r["base_commit"])
    jobs = []
    for repo, commits in by_repo.items():
        ordered = sorted(commits, key=lambda c: (commit_time(repo, c), c))
        pieces = max(1, min(args.workers, len(ordered) // 12))
        size = -(-len(ordered) // pieces)
        jobs.extend((repo, ordered[i:i + size]) for i in range(0, len(ordered), size))
    jobs.sort(key=lambda j: len(j[1]) if args.small_first else -len(j[1]))
    print(f"{sum(len(c) for _, c in jobs)} commits in {len(jobs)} jobs over {len(by_repo)} repositories", flush=True)
    t = time.time()
    with Pool(args.workers) as pool:
        results = [x for part in pool.imap_unordered(_work, jobs) for x in part]
    failed = [r for r in results if r[2] < 0]
    print(f"done in {time.time() - t:.0f}s: {len(results) - len(failed)} written, {len(failed)} failed", flush=True)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
