"""Download SWE-bench Lite (official dev and test splits) and keep the fields we use in data/swebench_lite_<split>.jsonl."""
import collections
import json
import os
import re

from datasets import load_dataset

from faultline.paths import is_test_path

os.makedirs("data", exist_ok=True)
for split in ("dev", "test"):
    ds = load_dataset("princeton-nlp/SWE-bench_Lite", split=split)
    out = []
    for r in ds:
        files = sorted(set(re.findall(r"^diff --git a/(\S+) b/", r["patch"], flags=re.M)))
        out.append({
            "instance_id": r["instance_id"], "repo": r["repo"], "base_commit": r["base_commit"],
            "created_at": r["created_at"], "problem_statement": r["problem_statement"],
            "gold_files": files, "patch": r["patch"],
        })
    with open(f"data/swebench_lite_{split}.jsonl", "w", encoding="utf-8") as f:
        for o in out:
            f.write(json.dumps(o) + "\n")
    print(split, len(out), "instances;", dict(collections.Counter(o["repo"] for o in out)))
    print("  gold files per instance:", dict(collections.Counter(len(o["gold_files"]) for o in out)),
          "| gold excluded by the test-path rule:", sum(is_test_path(g) or not g.endswith(".py") for o in out for g in o["gold_files"]))

# Tuning set: the dev split of the full SWE-bench (225 issues from the same 6 dev projects). Settings are chosen
# here and on Lite dev only; the Lite test split is never used to choose anything.
ds = load_dataset("princeton-nlp/SWE-bench", split="dev")
out = []
for r in ds:
    files = sorted(set(re.findall(r"^diff --git a/(\S+) b/", r["patch"], flags=re.M)))
    if all(g.endswith(".py") and not is_test_path(g) for g in files):
        out.append({
            "instance_id": r["instance_id"], "repo": r["repo"], "base_commit": r["base_commit"],
            "created_at": r["created_at"], "problem_statement": r["problem_statement"],
            "gold_files": files, "patch": r["patch"],
        })
with open("data/swebench_lite_tune.jsonl", "w", encoding="utf-8") as f:
    for o in out:
        f.write(json.dumps(o) + "\n")
print("tune", len(out), "of", len(ds), "instances;", dict(collections.Counter(o["repo"] for o in out)))
print("  gold files per instance:", dict(collections.Counter(len(o["gold_files"]) for o in out)))
