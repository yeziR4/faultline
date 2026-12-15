"""The answer step, the same for every system: one model reads the bug report and the retrieved context and names
the files to change. Only the context differs: vector RAG supplies its top chunks; Faultline supplies the files it
ranked, the declarations and edges that put them there, and the code of those declarations and similar passages.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import llm

CONTEXT_CHARS = 14000  # the same context budget for every system
ISSUE_CHARS = 6000
SYSTEM = (
    "You locate the source file that has to be edited to fix a bug report in a Python repository. "
    "You get the report and context retrieved from the repository as it was when the report was filed. "
    'Reply with JSON only: {"files": ["path/one.py", "path/two.py"], "why": "one sentence"}. '
    "List up to 5 repository file paths, most likely first. Use only paths that appear in the context. "
    "The context is ordered most relevant first."
)


def vector_context(chunks: list[tuple[float, str, int, int]], read_lines) -> str:
    """Top chunks in rank order until the budget is spent."""
    parts, used = [], 0
    for _, path, a, b in chunks:
        block = f"### {path} (lines {a}-{b})\n{read_lines(path, a, b)}\n"
        if used + len(block) > CONTEXT_CHARS:
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts)


def faultline_context(fused: list[dict[str, Any]], read_lines, files: int = 30, coded: int = 10, lines: int = 22) -> str:
    """Faultline's answer as the model reads it: the candidate files in rank order, one line each with the declarations
    the report points at, one edge that reached the file and where its similar code is, then code for the first ten
    files. A graph hit is a declaration with a line range, so the budget buys exact passages as well as windows."""
    head = ["Candidate files, ranked by the code graph and semantic search (most likely first):"]
    for i, f in enumerate(fused[:files], 1):
        named = [f"{m['name']} (line {m['line']})" for m in f["matched"] if m["kind"] != "File"][:3]
        via = ""
        for w in f["reached"][:1]:
            via = f"{w['from']} -{w['rel']}-> {w['name']}" if w["direction"] == "out" else f"{w['name']} -{w['rel']}-> {w['from']}"
        near = f"lines {f['chunks'][0][1]}-{f['chunks'][0][2]}" if f["chunks"] else ""
        line = (f"{i}. {f['path']}" + (" | matched: " + "; ".join(named) if named else "") + (" | edge: " + via if via else "")
                + (" | similar code: " + near if near else ""))
        head.append(line[:360])
    text = "\n".join(head)[:5500] + "\n\nCode from the first files:\n"
    used = len(text)
    blocks: list[str] = []
    shown: dict[str, list[tuple[int, int]]] = {}
    for turn in range(3):  # one passage per file first, then second and third ones while the budget lasts
        for f in fused[:coded]:
            decls = [(m["name"], m["line"], min(m["end_line"], m["line"] + lines - 1)) for m in f["matched"] if m["kind"] != "File" and m["line"]]
            decls += [(w["name"], w["line"], min(w["end_line"], w["line"] + lines - 1)) for w in f["reached"] if w.get("path") == f["path"] and w.get("line")]
            windows = [("similar code", a, b) for _, a, b in f["chunks"]]
            graph_first = f["graph_rank"] is not None and (f["vector_rank"] is None or f["graph_rank"] <= f["vector_rank"])
            spots = (decls[:1] + windows[:1] + decls[1:] + windows[1:]) if graph_first else (windows[:1] + decls[:1] + windows[1:] + decls[1:])
            taken = shown.setdefault(f["path"], [])
            spot = next(((n, a, b) for n, a, b in spots if not any(a <= y and x <= b for x, y in taken)), None)
            if spot is None:
                continue
            name, a, b = spot
            taken.append((a, b))
            block = f"### {f['path']} (lines {a}-{b}) {name}\n{read_lines(f['path'], a, b)[:1100]}\n"
            if used + len(block) > CONTEXT_CHARS:
                continue
            blocks.append(block)
            used += len(block)
    return text + "\n".join(blocks)


def context_paths(context: str) -> list[str]:
    """The file paths a context shows the model: passage headers and numbered candidate lines."""
    found = re.findall(r"^### (\S+) \(lines ", context, re.M) + re.findall(r"^\d+\. (\S+)", context, re.M)
    return sorted(set(found))


def ask(issue: str, context: str, candidates: list[str], valid: set[str], *, model: str | None = None, cache_only: bool = False) -> dict[str, Any]:
    """The model's ranked files, completed with the retriever's own order so every system returns a full ranking."""
    user = f"Bug report:\n{issue[:ISSUE_CHARS]}\n\nContext:\n{context}"
    reply = llm.chat(SYSTEM, user, model=model, cache_only=cache_only)
    picked: list[str] = []
    why = ""
    match = re.search(r"\{.*\}", reply["text"], re.S)
    if match:
        try:
            data = json.loads(match.group(0))
            picked = [p.strip().lstrip("./") for p in data.get("files", []) if isinstance(p, str)]
            why = str(data.get("why", ""))
        except json.JSONDecodeError:
            picked = re.findall(r"[\w./-]+\.py", reply["text"])
    else:
        picked = re.findall(r"[\w./-]+\.py", reply["text"])
    picked = [p for p in dict.fromkeys(picked) if p in valid][:5]
    ranked = list(dict.fromkeys(picked + candidates))
    return {"ranked": ranked, "picked": picked, "why": why, "tokens_in": reply["tokens_in"], "tokens_out": reply["tokens_out"],
            "seconds": reply["seconds"], "cost": reply["cost"], "cached": reply["cached"]}
