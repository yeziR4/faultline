"""Faultline as one tool for a coding agent: a Model Context Protocol server over stdio.

    python -m faultline.mcp_server

An agent's client config points at that command (run from this folder, with HydraDB up). The agent then has
`locate_bug`: a bug report in, the files to open out, with the declarations, line ranges and graph edges behind each.
No model call is made here; the answer is graph reads in HydraDB plus one small embedding.
"""
from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from .evaluate import load_config
from .graphdb import GraphDB
from .locate import locate, repos

TOOLS = [
    {
        "name": "locate_bug",
        "description": "Find the source files a bug report is about, in an indexed repository as of a commit. Returns ranked "
                       "files with the matching declarations (line ranges), the call/construct/inherit/import edges that led "
                       "there, and links. Call this before grepping or listing directories.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "owner/name, as listed by list_repositories"},
                "report": {"type": "string", "description": "the bug report or issue text, verbatim"},
                "commit": {"type": "string", "description": "an indexed commit hash; the newest indexed commit when omitted"},
                "top": {"type": "integer", "description": "how many files to return (default 5)", "minimum": 1, "maximum": 10},
            },
            "required": ["repo", "report"],
        },
    },
    {
        "name": "list_repositories",
        "description": "The repositories whose history is in the graph, with how many commits each has indexed.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def render(result: dict[str, Any], top: int) -> str:
    """The answer as text an agent can act on: one block per file, evidence first."""
    lines = [f"{result['repo']} as of {result['commit'][:10]} (snapshot {result['snapshot'] + 1} of {result['snapshots']}), "
             f"{result['queries']} graph reads, {result['seconds']} s"]
    for i, f in enumerate(result["files"][:top], 1):
        lines.append(f"{i}. {f['path']}  (graph rank {f['graph_rank'] or '-'}, semantic rank {f['vector_rank'] or '-'})")
        for d in f["declares"][:4]:
            lines.append(f"   declares {d['kind'].lower()} {d['name']} at lines {d['line']}-{d['end_line']}")
        for e in f["linked"][:3]:
            lines.append(f"   {e['from']} -{e['rel']}-> {e['to']}")
        for s in f["similar"][:1]:
            lines.append(f"   similar code at lines {s['a']}-{s['b']}")
        lines.append(f"   {f['url']}")
    return "\n".join(lines)


def main() -> None:
    loop = asyncio.new_event_loop()
    cfg = load_config()
    db: GraphDB | None = None

    def reply(msg_id: Any, result: Any = None, error: dict | None = None) -> None:
        out = {"jsonrpc": "2.0", "id": msg_id} | ({"error": error} if error else {"result": result})
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply(None, error={"code": -32700, "message": "parse error"})
            continue
        method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if msg_id is None:  # a notification: nothing to answer
            continue
        if method == "initialize":
            reply(msg_id, {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                           "serverInfo": {"name": "faultline", "version": "0.1.0"}})
        elif method == "ping":
            reply(msg_id, {})
        elif method == "tools/list":
            reply(msg_id, {"tools": TOOLS})
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            try:
                if name == "list_repositories":
                    text = "\n".join(f"{r}: {v['snapshots']} commits, {v['nodes']} nodes, {v['edges']} edges" for r, v in sorted(repos().items()))
                elif name == "locate_bug":
                    if args.get("repo") not in repos():
                        raise ValueError(f"{args.get('repo')!r} is not indexed; call list_repositories")
                    if db is None:
                        async def connect() -> GraphDB:
                            return GraphDB()
                        db = loop.run_until_complete(connect())
                    result = loop.run_until_complete(locate(db, args["repo"], args.get("commit"), args["report"], cfg))
                    text = render(result, int(args.get("top", 5)))
                else:
                    reply(msg_id, error={"code": -32602, "message": f"unknown tool {name!r}"})
                    continue
                reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
            except (KeyError, ValueError) as exc:
                reply(msg_id, {"content": [{"type": "text", "text": f"could not answer: {exc}"}], "isError": True})
        else:
            reply(msg_id, error={"code": -32601, "message": f"method not found: {method}"})
    if db is not None:
        loop.run_until_complete(db.close())


if __name__ == "__main__":
    main()
