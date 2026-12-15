"""Choose the graph retriever's settings on the tuning split (full SWE-bench dev), from cached graph reads.
Never touches the test split. Writes config.json."""
import gzip, json, pickle, os, random, sys, copy
from faultline.build_facts import load_instances
from faultline.retrieve import Config, rank
from faultline.evaluate import raw_path, hit, load_config

rows = load_instances(["tune"])
raws = {r["instance_id"]: pickle.load(gzip.open(raw_path("tune", r["instance_id"]), "rb")) for r in rows}
single = [r for r in rows if len(r["gold_files"]) == 1]

def evaluate(cfg, part=rows, use_walk=True):
    ranks = {r["instance_id"]: [x["path"] for x in rank(raws[r["instance_id"]], cfg, use_walk)[:20]] for r in part}
    acc = {k: sum(hit(ranks[r["instance_id"]], r["gold_files"], k) for r in part) / len(part) for k in (1, 3, 5, 10)}
    rr = 0
    for r in part:
        pos = [ranks[r["instance_id"]].index(g) + 1 for g in r["gold_files"] if g in ranks[r["instance_id"]]]
        rr += 1 / min(pos) if pos else 0
    return acc, rr / len(part)

def show(tag, cfg, **kw):
    for name, part in (("all", rows), ("single", single)):
        acc, mrr = evaluate(cfg, part, **kw)
        print(f"{tag:28s} {name:6s} n={len(part):3d} " + " ".join(f"@{k}={v*100:5.1f}" for k, v in acc.items()) + f" mrr={mrr:.3f}")

if __name__ == "__main__":
    base = Config()
    show("default", base); show("default, no walk", base, use_walk=False)
    show("config.json", load_config()); show("config.json, no walk", load_config(), use_walk=False)
    recall = sum(all(any(h["path"] == g for h in raws[r["instance_id"]]["hits"] + raws[r["instance_id"]]["walked"]) for g in r["gold_files"]) for r in rows)
    print("gold file reachable among fetched rows:", recall, "of", len(rows))
    print("avg hits", sum(len(x["hits"]) for x in raws.values()) / len(raws), "avg walked", sum(len(x["walked"]) for x in raws.values()) / len(raws))

def objective(cfg):
    ranks = {r["instance_id"]: [x["path"] for x in rank(raws[r["instance_id"]], cfg)[:10]] for r in rows}
    acc = lambda part, k: sum(hit(ranks[r["instance_id"]], r["gold_files"], k) for r in part) / len(part)
    return (acc(single, 1) + acc(single, 3) + acc(single, 5)) / 3 + 0.5 * (acc(rows, 5) + acc(rows, 10)) / 2

def search(rounds=300, seed=11):
    rng = random.Random(seed)
    best = load_config()  # continue from the last tuned settings when there are any
    best_score = objective(best)
    print("start", round(best_score, 4))
    for i in range(rounds):
        c = copy.deepcopy(best)
        for _ in range(rng.choice([1, 1, 2, 3])):
            knob = rng.choice(["doc", "file_suffix", "word", "file_path", "file_stem", "file_word", "method_factor", "walk_scale", "size_penalty", "idf_base", "walk"])
            if knob == "walk":
                key = rng.choice(list(c.walk))
                c.walk[key] = round(max(0.0, c.walk[key] * rng.choice([0, 0.5, 0.75, 1.5, 2.0])) or rng.choice([0, 0.1]), 3)
            elif knob == "size_penalty":
                c.size_penalty = rng.choice([0, 0.05, 0.1, 0.2, 0.3, 0.5])
            elif knob == "idf_base":
                c.idf_base = rng.choice([300, 1000, 3000, 10000, 30000])
            else:
                setattr(c, knob, round(getattr(c, knob) * rng.choice([0.5, 0.7, 0.85, 1.2, 1.5, 2.0]), 3))
        s = objective(c)
        if s > best_score + 1e-9:
            best, best_score = c, s
            print(i, round(s, 4), {k: v for k, v in c.__dict__.items() if k != "walk"}, c.walk, flush=True)
    return best

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "search":
    best = search(int(sys.argv[2]) if len(sys.argv) > 2 else 300)
    show("tuned", best); show("tuned, no walk", best, use_walk=False)
    data = {k: v for k, v in best.__dict__.items() if k != "walk"}
    data["walk"] = {"|".join(k): v for k, v in best.walk.items()}
    json.dump(data, open("config.json", "w"), indent=1)
