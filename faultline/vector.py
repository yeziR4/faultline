"""The baseline: vector RAG over the same files the graph is built from.

Each file is cut at its function and class boundaries into chunks of at most 25 lines, each with a path header,
and embedded with sentence-transformers/all-MiniLM-L6-v2. The issue text is the query (embedded in up to four
windows, a chunk scoring its best window), and chunks are ranked by cosine similarity. Embeddings are kept per chunk
text, so code that did not change between two commits is embedded once; a snapshot's index is the chunks of its files.

    python -m faultline.vector --split tune,dev,test
"""
from __future__ import annotations

import argparse
import hashlib
import os
import pickle
import re
import time

import numpy as np

from .build_facts import load_facts, load_instances, repo_dir
from .gitsnap import Repo

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DIM = 384
MAX_LINES = 25  # lines per chunk
MAX_CHARS = 1100  # of a chunk that is embedded (the model reads 256 tokens)
QUERY_WINDOWS, QUERY_CHARS = 4, 1000
VEC_DIR = os.path.join("cache", "vectors")
_BOUNDARY = re.compile(r"\s*(?:async\s+def|def|class)\s")

_model = None


def model():
    global _model
    if _model is None:
        from fastembed import TextEmbedding

        _model = TextEmbedding(MODEL, threads=int(os.environ.get("FAULTLINE_EMBED_THREADS", "8")))
    return _model


def chunks(text: str) -> list[tuple[int, int, str]]:
    """(first line, last line, text) chunks of a file, 1-based and inclusive, cut at def/class boundaries."""
    lines = text.split("\n")
    starts = [0]
    for i, line in enumerate(lines):
        if i and _BOUNDARY.match(line):
            j = i
            while j > 0 and lines[j - 1].lstrip().startswith("@"):
                j -= 1
            if j > starts[-1]:
                starts.append(j)
    pieces: list[tuple[int, int]] = []
    for a, b in zip(starts, starts[1:] + [len(lines)]):
        for s in range(a, b, MAX_LINES):
            pieces.append((s, min(b, s + MAX_LINES)))
    out: list[tuple[int, int, str]] = []
    cur: tuple[int, int] | None = None
    for a, b in pieces:
        if cur is not None and b - cur[0] <= MAX_LINES:
            cur = (cur[0], b)
            continue
        if cur is not None:
            out.append(cur)
        cur = (a, b)
    if cur is not None:
        out.append(cur)
    return [(a + 1, b, body) for a, b in out if (body := "\n".join(lines[a:b])).strip()]


def chunk_text(path: str, body: str) -> str:
    return f"# file: {path}\n{body}"[:MAX_CHARS]


def chunk_key(text: str) -> bytes:
    return hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=12).digest()


def store_path(repo: str) -> str:
    return os.path.join(VEC_DIR, repo.replace("/", "__") + ".pkl")


def load_store(repo: str) -> dict:
    path = store_path(repo)
    if os.path.exists(path):
        with open(path, "rb") as f:
            return pickle.load(f)
    return {"files": {}, "vecs": {}}


def save_store(repo: str, store: dict) -> None:
    os.makedirs(VEC_DIR, exist_ok=True)
    with open(store_path(repo) + ".tmp", "wb") as f:
        pickle.dump(store, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(store_path(repo) + ".tmp", store_path(repo))


def embed_repo(repo: str, commits: list[str]) -> dict:
    """Chunk every (path, blob) of the given commits and embed the chunk texts not embedded yet."""
    store = load_store(repo)
    git = Repo(repo_dir(repo))
    pending: dict[bytes, str] = {}
    for commit in commits:
        for path, sha in load_facts(repo, commit)["files"].items():
            known = store["files"].get((path, sha))
            if known is not None and all(key in store["vecs"] for _, _, key in known):
                continue  # a file counts as done only when every one of its chunks has its vector (a run can stop midway)
            entry = []
            for a, b, body in chunks(git.text(sha) or ""):
                text = chunk_text(path, body)
                key = chunk_key(text)
                entry.append((a, b, key))
                if key not in store["vecs"]:
                    pending[key] = text
            store["files"][(path, sha)] = entry
    git.close()
    keys = list(pending)
    t = time.time()
    for i in range(0, len(keys), 2048):
        part = keys[i:i + 2048]
        vectors = np.array(list(model().embed([pending[k] for k in part], batch_size=64)), dtype=np.float16)
        for k, v in zip(part, vectors):
            store["vecs"][k] = v
        save_store(repo, store)
        print(f"{repo}: {i + len(part)}/{len(keys)} new chunks, {(i + len(part)) / max(1e-9, time.time() - t):.0f} chunks/s", flush=True)
    save_store(repo, store)
    return store


class VectorIndex:
    """The vector index of one snapshot: the chunks of its files."""

    def __init__(self, repo: str, commit: str, store: dict | None = None) -> None:
        store = store if store is not None else load_store(repo)
        self.repo, self.commit = repo, commit
        self.files = load_facts(repo, commit)["files"]
        self.meta: list[tuple[str, int, int]] = []
        vecs = []
        for path, sha in self.files.items():
            for a, b, key in store["files"][(path, sha)]:
                self.meta.append((path, a, b))
                vecs.append(store["vecs"][key])
        self.matrix = np.array(vecs, dtype=np.float32) if vecs else np.zeros((0, DIM), np.float32)

    def search(self, query: np.ndarray, top: int = 300) -> list[tuple[float, str, int, int]]:
        """Chunks by cosine similarity to the query; with several query windows a chunk takes its best one."""
        if not len(self.matrix):
            return []
        scores = (self.matrix @ query.T).max(axis=1)
        order = np.argsort(-scores)[:top]
        return [(float(scores[i]), *self.meta[i]) for i in order]


def embed_query(text: str, windows: int = QUERY_WINDOWS) -> np.ndarray:
    """The issue as up to `windows` embeddings of consecutive pieces; shape (windows, DIM)."""
    parts = [text[i:i + QUERY_CHARS] for i in range(0, max(1, len(text)), QUERY_CHARS)][:windows]
    return np.array(list(model().embed(parts)), dtype=np.float32)


def rank_files(hits: list[tuple[float, str, int, int]]) -> list[str]:
    """Files by their best chunk."""
    return list(dict.fromkeys(path for _, path, _, _ in hits))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="tune,dev,test")
    ap.add_argument("--repo", default=None)
    args = ap.parse_args()
    by_repo: dict[str, set[str]] = {}
    for r in load_instances(args.split.split(",")):
        if args.repo in (None, r["repo"]):
            by_repo.setdefault(r["repo"], set()).add(r["base_commit"])
    total = time.time()
    for repo, commits in sorted(by_repo.items(), key=lambda kv: len(kv[1])):
        t = time.time()
        store = embed_repo(repo, sorted(commits))
        print(f"{repo}: {len(store['files'])} file versions, {len(store['vecs'])} unique chunks, {time.time() - t:.0f}s", flush=True)
    print(f"all embedded in {time.time() - total:.0f}s", flush=True)


if __name__ == "__main__":
    main()
