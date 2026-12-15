"""Faultline's final ranking: the code graph's files and the semantic seeds' files, joined by reciprocal rank fusion.

The semantic seeds are the vector baseline's own chunks (same embedding model, same index), so what separates
Faultline from the baseline is exactly the graph: names matched to declarations, the walk along edges, and the
evidence. The fusion is the standard one, 1 / (60 + rank) summed over the two lists, with no weights to tune.
"""
from __future__ import annotations

from typing import Any

K = 60
DEPTH = 50  # files taken from each list


def vector_files(chunks: list) -> list[str]:
    """Files in the order of their best chunk."""
    return list(dict.fromkeys(c[1] for c in chunks))


def fuse(graph_ranked: list[dict[str, Any]], vector_ranked: list[str], chunks: list) -> list[dict[str, Any]]:
    """Fused files, best first. Each keeps the graph evidence (matched, reached) and the similar chunks it has."""
    graph_order = [f["path"] for f in graph_ranked[:DEPTH]]
    score: dict[str, float] = {}
    for order in (graph_order, vector_ranked[:DEPTH]):
        for i, path in enumerate(order):
            score[path] = score.get(path, 0.0) + 1.0 / (K + i + 1)
    by_graph = {f["path"]: f for f in graph_ranked}
    by_chunk: dict[str, list] = {}
    for s, path, a, b in chunks:
        by_chunk.setdefault(path, []).append((s, a, b))
    g_rank = {p: i + 1 for i, p in enumerate(graph_order)}
    v_rank = {p: i + 1 for i, p in enumerate(vector_ranked[:DEPTH])}
    out = []
    for path in sorted(score, key=lambda p: (-score[p], p)):
        g = by_graph.get(path, {})
        out.append({"path": path, "score": score[path], "graph_rank": g_rank.get(path), "vector_rank": v_rank.get(path),
                    "matched": g.get("matched", []), "reached": g.get("reached", []), "chunks": by_chunk.get(path, [])[:3]})
    return out
