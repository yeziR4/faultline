"""Check the graph context on tuning-split questions: retrieval rank of the gold file vs what the model names."""
import pickle, random, sys, os
from faultline import answer, llm
from faultline.build_facts import load_instances, load_facts, repo_dir
from faultline.evaluate import raw_path, load_config
from faultline.retrieve import rank
from faultline.gitsnap import Repo
llm.CACHE_DIR = os.path.join("results", "llm_cache_tune")
MODELS = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
cfg = load_config()
rows = [r for r in load_instances(["tune"]) if len(r["gold_files"]) == 1 and r["repo"] in ("sqlfluff/sqlfluff", "pylint-dev/astroid", "marshmallow-code/marshmallow")]
random.Random(7).shuffle(rows)
n = int(sys.argv[1]); r1 = l1 = l3 = r3 = 0
for i, r in enumerate(rows[:n]):
    git = Repo(repo_dir(r["repo"])); files = load_facts(r["repo"], r["base_commit"])["files"]
    rl = lambda p, a, b: "\n".join((git.text(files[p]) or "").split("\n")[a - 1:b])
    ranked = rank(pickle.load(open(raw_path("tune", r["instance_id"]), "rb")), cfg)
    paths = [x["path"] for x in ranked]
    ctx = answer.graph_context(ranked, rl)
    res = answer.ask(r["problem_statement"], ctx, paths[:50], set(files), model=MODELS[i % 3])
    g = r["gold_files"][0]; pos = paths.index(g) + 1 if g in paths else None
    r1 += pos == 1; r3 += bool(pos and pos <= 3); l1 += res["ranked"][:1] == [g]; l3 += g in res["ranked"][:3]
    print(f"{r['instance_id']:32s} retrieval rank {pos} | llm {'HIT' if res['ranked'][:1] == [g] else 'miss'} picked {res['picked'][:2]} | ctx {len(ctx)} chars, {ctx.count('###')} passages, {res['tokens_in']} tok", flush=True)
    git.close()
print(f"n={n} retrieval @1 {r1} @3 {r3} | llm @1 {l1} @3 {l3}")
