"""Do the two resolver guards change the facts of a project that resolves without them?"""
import sys, threading
from faultline import build_facts, sg_patch
from faultline.gitsnap import Repo
from selfgraph.code import _resolve
rows = [r for r in build_facts.load_instances(["test"]) if r["repo"] == sys.argv[1]]
commit = rows[0]["base_commit"]
def run():
    git = Repo(build_facts.repo_dir(sys.argv[1]))
    _resolve._Resolver._top, _resolve._Resolver._method = sg_patch._orig_top, sg_patch._orig_method
    a = build_facts.snapshot(git, commit, {})
    sg_patch.apply()
    b = build_facts.snapshot(git, commit, {})
    print(sys.argv[1], commit[:10], "nodes", len(a["nodes"]), len(b["nodes"]), a["nodes"] == b["nodes"], "edges", len(a["edges"]), len(b["edges"]), a["edges"] == b["edges"])
    git.close()
sys.setrecursionlimit(100000); threading.stack_size(255 * 1024 * 1024)
t = threading.Thread(target=run); t.start(); t.join()
