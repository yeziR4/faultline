"""Step 6: write the benchmark explorer's data (web/data) from the results of a split, so the page works as static files.

    python -m faultline.site_build --split test
"""
from __future__ import annotations

import argparse
import json
import os

from .build_facts import load_instances
from .evaluate import fused_for, load_config, read_rankings
from .locate import link, present, snapshots


def rank_of(ranked: list[str], gold: list[str]) -> int | None:
    pos = [ranked.index(g) + 1 for g in gold if g in ranked]
    return max(pos) if len(pos) == len(gold) else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    args = ap.parse_args()
    split = args.split
    cfg = load_config()
    rows = load_instances([split])
    fusedr, graph, vector = read_rankings(split, "faultline"), read_rankings(split, "graph"), read_rankings(split, "vector")
    answers: dict[str, dict[str, dict]] = {}
    path = os.path.join("results", split, "answers.jsonl")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                answers.setdefault(d["instance_id"], {})[d["system"]] = d
    os.makedirs(os.path.join("web", "data", "issue"), exist_ok=True)
    index = []
    for r in rows:
        iid, repo, commit, gold = r["instance_id"], r["repo"], r["base_commit"], r["gold_files"]
        if iid not in fusedr or iid not in vector:
            continue
        ranked = fused_for(split, r, vector[iid], cfg)
        commits = snapshots(repo)
        entry = {"id": iid, "repo": repo, "title": r["problem_statement"].strip().split("\n")[0][:140],
                 "faultline": rank_of(fusedr[iid]["ranked"], gold), "vector": rank_of(vector[iid]["ranked"], gold)}
        ans = answers.get(iid, {})
        if "faultline" in ans and "vector" in ans:
            entry["faultline_llm"] = rank_of(ans["faultline"]["ranked"], gold)
            entry["vector_llm"] = rank_of(ans["vector"]["ranked"], gold)
        index.append(entry)
        detail = {
            "id": iid, "repo": repo, "commit": commit, "snapshot": commits.index(commit), "snapshots": len(commits),
            "gold": gold, "text": r["problem_statement"][:8000], "faultline": present(repo, commit, ranked, top=8),
            "vector": [{"score": s, "path": p, "a": a, "b": b, "url": link(repo, commit, p, a, b)} for s, p, a, b in vector[iid]["chunks"][:8]],
            "answers": {s: {"model": d["model"], "picked": d["picked"], "why": d["why"]} for s, d in ans.items()},
        }
        with open(os.path.join("web", "data", "issue", iid + ".json"), "w", encoding="utf-8") as f:
            json.dump(detail, f)
    with open(os.path.join("web", "data", "issues.json"), "w", encoding="utf-8") as f:
        json.dump(index, f)
    cards = []
    scores_path = os.path.join("results", split, "retrieval_scores.json")
    if os.path.exists(scores_path):
        s = json.load(open(scores_path))
        for system, label in (("faultline", "Faultline"), ("vector", "Vector RAG")):
            if system in s:
                cards.append({"k": f"{label}: right file ranked first", "v": f"{s[system]['acc@1'] * 100:.1f}%",
                              "s": f"top 5: {s[system]['acc@5'] * 100:.1f}% · {s[system]['seconds_per_question']:.2f}s per question · no model call · {s[system]['n']} issues"})
    ans_path = os.path.join("results", split, "answer_scores.json")
    if os.path.exists(ans_path):
        a = json.load(open(ans_path))
        for system, label in (("faultline", "Faultline + LLM"), ("vector", "Vector RAG + LLM")):
            if system in a:
                cards.append({"k": f"{label}: right file named first", "v": f"{a[system]['acc@1'] * 100:.1f}%",
                              "s": f"${a[system]['cost']:.4f} and {a[system]['llm_seconds']:.1f}s per question · {a['n']} issues"})
    with open(os.path.join("web", "data", "summary.json"), "w", encoding="utf-8") as f:
        json.dump({"split": split, "n": len(index), "cards": cards}, f)
    print(f"wrote {len(index)} issues to web/data")


if __name__ == "__main__":
    main()
