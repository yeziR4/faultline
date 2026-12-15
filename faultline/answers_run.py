"""Step 5: the answer step. The same model reads each bug report with each system's context and names the files.

    python -m faultline.answers_run --split test [--models a,b,c] [--limit N]
    python -m faultline.answers_run --split test --score

Questions are taken in one fixed shuffled order. Question i is answered by model i mod (number of models), for both
systems, before that model moves on: whenever a run stops (a rate limit, a daily cap) every answered question has both
answers from one model. With one model this is the plain protocol; several models only spread the calls over
separate daily caps. Replies are cached in results/llm_cache, so a rerun without a key reproduces the table.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import threading
import time

from . import answer, llm
from .build_facts import load_facts, load_instances, repo_dir
from .evaluate import bootstrap, fused_for, hit, load_config, read_rankings
from .gitsnap import Repo

SYSTEMS = ("vector", "faultline")
DEFAULT_MODELS = "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b"


def answers_path(split: str) -> str:
    return os.path.join("results", split, "answers.jsonl")


def ordered(split: str) -> list[dict]:
    rows = load_instances([split])
    random.Random(20261214).shuffle(rows)
    return rows


def run(split: str, models: list[str], limit: int | None, cache_only: bool, wait_until: float = 0.0) -> None:
    cfg = load_config()
    vector_rows = read_rankings(split, "vector")
    fused_rows = read_rankings(split, "faultline")
    done: set[tuple[str, str]] = set()
    if os.path.exists(answers_path(split)):
        with open(answers_path(split), encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                done.add((d["instance_id"], d["system"]))
    rows = ordered(split)[:limit]
    lock = threading.Lock()
    out = open(answers_path(split), "a", encoding="utf-8")

    def work(model: str, mine: list[tuple[int, dict]]) -> None:
        gits: dict[str, Repo] = {}
        asked = 0
        for i, r in mine:
            iid = r["instance_id"]
            if all((iid, s) in done for s in SYSTEMS) or iid not in vector_rows or iid not in fused_rows:
                continue
            git = gits.setdefault(r["repo"], Repo(repo_dir(r["repo"])))
            files = load_facts(r["repo"], r["base_commit"])["files"]

            def read_lines(path: str, a: int, b: int) -> str:
                text = git.text(files[path]) or ""
                return "\n".join(text.split("\n")[a - 1:b])

            fused = fused_for(split, r, vector_rows[iid], cfg)
            contexts = {
                "vector": (answer.vector_context([tuple(c) for c in vector_rows[iid]["chunks"]], read_lines), vector_rows[iid]["ranked"]),
                "faultline": (answer.faultline_context(fused, read_lines), [x["path"] for x in fused[:50]]),
            }
            results = {}
            while len(results) < len(SYSTEMS):
                try:
                    for s in SYSTEMS:
                        if s not in results:
                            results[s] = answer.ask(r["problem_statement"], contexts[s][0], contexts[s][1], set(files), model=model, cache_only=cache_only)
                except llm.QuotaExhausted as exc:
                    if cache_only:  # replaying: this question was never asked, go on to the next
                        break
                    if time.time() + exc.wait + 30 > wait_until:
                        print(f"{model}: stopped after {asked} new questions: {str(exc)[:400]}", flush=True)
                        break
                    time.sleep(exc.wait + 5)  # a daily allowance that refills continuously: wait for the refill
                except RuntimeError as exc:
                    print(f"{model}: {iid} skipped: {str(exc)[:200]}", flush=True)
                    break
            if len(results) < len(SYSTEMS):
                if not cache_only and time.time() + 600 > wait_until:
                    break
                continue
            with lock:
                for s in SYSTEMS:
                    res = results[s]
                    out.write(json.dumps({
                        "instance_id": iid, "system": s, "model": model, "ranked": res["ranked"][:10], "picked": res["picked"], "why": res["why"],
                        "tokens_in": res["tokens_in"], "tokens_out": res["tokens_out"], "seconds": res["seconds"], "cost": res["cost"],
                        "context_chars": len(contexts[s][0]), "context_paths": answer.context_paths(contexts[s][0]),
                        "retriever": contexts[s][1][:10]}) + "\n")
                out.flush()
            asked += 1
            g, v = results["faultline"]["ranked"][:1], results["vector"]["ranked"][:1]
            print(f"{i + 1}/{len(rows)} {model} {iid}: faultline={'HIT' if g == r['gold_files'][:1] else 'miss'} vector={'HIT' if v == r['gold_files'][:1] else 'miss'}", flush=True)
        for git in gits.values():
            git.close()

    threads = [threading.Thread(target=work, args=(m, [(i, r) for i, r in enumerate(rows) if i % len(models) == j])) for j, m in enumerate(models)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    out.close()


def score(split: str) -> dict:
    rows = {r["instance_id"]: r for r in load_instances([split])}
    by: dict[str, dict[str, dict]] = {s: {} for s in SYSTEMS}
    with open(answers_path(split), encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            by[d["system"]][d["instance_id"]] = d
    both = [rows[i] for i in rows if all(i in by[s] for s in SYSTEMS) and by["faultline"][i]["model"] == by["vector"][i]["model"]]
    retrieval = {s: read_rankings(split, s) for s in SYSTEMS}
    table: dict = {"n": len(both), "models": sorted({d["model"] for s in SYSTEMS for d in by[s].values()})}
    print(f"answer step on {len(both)} of {len(rows)} questions; models: {', '.join(table['models'])}")
    print(f"{'system':10s} {'acc@1':>7s} {'acc@3':>7s} {'acc@5':>7s} {'LLM $/q':>9s} {'LLM s/q':>8s} {'retrieval s/q':>14s} {'tokens in':>10s}")
    # The same replies, read strictly: a named file counts only if the context showed it (the prompt asks for that).
    table["grounded"] = {}
    for s in SYSTEMS:
        strict = {}
        for r in both:
            d = by[s][r["instance_id"]]
            kept = [p for p in d["picked"] if p in set(d["context_paths"])]
            strict[r["instance_id"]] = list(dict.fromkeys(kept + d["retriever"] + d["ranked"]))
        table["grounded"][s] = {f"acc@{k}": sum(hit(strict[r["instance_id"]], r["gold_files"], k) for r in both) / max(1, len(both)) for k in (1, 3, 5)}
        table["grounded"][s]["ungrounded_picks"] = sum(1 for r in both if any(p not in set(by[s][r["instance_id"]]["context_paths"]) for p in by[s][r["instance_id"]]["picked"][:1])) / max(1, len(both))
    strict_ranks: dict[str, dict[str, list[str]]] = {}
    for s in SYSTEMS:
        strict_ranks[s] = {}
        for r in both:
            d = by[s][r["instance_id"]]
            kept = [p for p in d["picked"] if p in set(d["context_paths"])]
            strict_ranks[s][r["instance_id"]] = list(dict.fromkeys(kept + d["retriever"] + d["ranked"]))
    if both:
        for k in (1, 3):
            d, lo, hi = bootstrap(both, strict_ranks["faultline"], strict_ranks["vector"], k)
            table["grounded"][f"faultline_minus_vector_acc@{k}"] = {"diff": d, "lo": lo, "hi": hi}
    table["by_repo"] = {}
    for r in both:
        table["by_repo"][r["repo"]] = table["by_repo"].get(r["repo"], 0) + 1
    table["by_model"] = {}
    for model in table["models"]:
        part = [r for r in both if by["faultline"][r["instance_id"]]["model"] == model]
        table["by_model"][model] = {"n": len(part)} | {
            s: sum(hit(by[s][r["instance_id"]]["ranked"], r["gold_files"], 1) for r in part) / max(1, len(part)) for s in SYSTEMS}
    for s in SYSTEMS:
        ranks = {i: d["ranked"] for i, d in by[s].items()}
        m = {f"acc@{k}": sum(hit(ranks[r["instance_id"]], r["gold_files"], k) for r in both) / max(1, len(both)) for k in (1, 3, 5)}
        m["retrieval_only_acc@1"] = sum(hit(retrieval[s][r["instance_id"]]["ranked"], r["gold_files"], 1) for r in both) / max(1, len(both))
        ds = [by[s][r["instance_id"]] for r in both]
        m["cost"] = sum(d["cost"] for d in ds) / max(1, len(ds))
        m["llm_seconds"] = sum(d["seconds"] for d in ds) / max(1, len(ds))
        m["retrieval_seconds"] = sum(retrieval[s][r["instance_id"]]["seconds"] for r in both) / max(1, len(both))
        m["tokens_in"] = sum(d["tokens_in"] for d in ds) / max(1, len(ds))
        table[s] = m
        print(f"{s:10s} {m['acc@1'] * 100:6.1f}% {m['acc@3'] * 100:6.1f}% {m['acc@5'] * 100:6.1f}% {m['cost']:9.5f} {m['llm_seconds']:8.2f} {m['retrieval_seconds']:14.2f} {m['tokens_in']:10.0f}")
    for s in SYSTEMS:
        m = table["grounded"][s]
        print(f"grounded {s:10s} {m['acc@1'] * 100:6.1f}% {m['acc@3'] * 100:6.1f}% {m['acc@5'] * 100:6.1f}%   (first pick not in the shown context: {m['ungrounded_picks'] * 100:.1f}% of questions)")
    for k in (1, 3):
        d = table["grounded"].get(f"faultline_minus_vector_acc@{k}")
        if d:
            print(f"grounded faultline - vector, acc@{k}: {d['diff'] * 100:+.1f} points (95% interval {d['lo'] * 100:+.1f} to {d['hi'] * 100:+.1f})")
    print("  answered questions by project:", table["by_repo"])
    for model, m in table["by_model"].items():
        print(f"  {model}: n={m['n']} faultline acc@1 {m['faultline'] * 100:.1f}%, vector acc@1 {m['vector'] * 100:.1f}%")
    if both:
        g = {i: d["ranked"] for i, d in by["faultline"].items()}
        v = {i: d["ranked"] for i, d in by["vector"].items()}
        for k in (1, 3):
            d, lo, hi = bootstrap(both, g, v, k)
            table[f"faultline_minus_vector_acc@{k}"] = {"diff": d, "lo": lo, "hi": hi}
            print(f"faultline - vector, acc@{k}: {d * 100:+.1f} points (95% interval {lo * 100:+.1f} to {hi * 100:+.1f})")
    with open(os.path.join("results", split, "answer_scores.json"), "w") as f:
        json.dump(table, f, indent=1)
    return table


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--models", default=os.environ.get("FAULTLINE_LLM_MODELS", DEFAULT_MODELS))
    ap.add_argument("--cache-only", action="store_true")
    ap.add_argument("--wait-hours", type=float, default=0.0, help="keep waiting for the provider's allowance to refill for this long")
    ap.add_argument("--score", action="store_true")
    args = ap.parse_args()
    if not args.score:
        run(args.split, [m for m in args.models.split(",") if m], args.limit, args.cache_only, time.time() + args.wait_hours * 3600)
    score(args.split)


if __name__ == "__main__":
    main()
