"""The local app: http://localhost:8000. The page in web/ plus a small JSON API over the HydraDB graph.

    python -m faultline.app

GET  /api/repos                       indexed repositories and their commits
POST /api/locate {repo, commit, text} ranked files with graph evidence, as of that commit
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .evaluate import load_config
from .graphdb import GraphDB
from .locate import locate, repos, snapshots

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
loop = asyncio.new_event_loop()
db: GraphDB | None = None


def call(coro):
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=120)


class Handler(BaseHTTPRequestHandler):
    def _json(self, status: int, data) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/repos":
            self._json(200, {r: {**v, "commits": snapshots(r)} for r, v in repos().items()})
            return
        rel = self.path.split("?")[0].lstrip("/") or "index.html"
        path = os.path.normpath(os.path.join(WEB, rel))
        if not path.startswith(WEB) or not os.path.isfile(path):
            self._json(404, {"error": "not found"})
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/locate":
            self._json(404, {"error": "not found"})
            return
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
            text = str(req.get("text", ""))[:20000]
            if not text.strip() or req.get("repo") not in repos():
                self._json(400, {"error": "give a repo from /api/repos and the text of a bug report"})
                return
            self._json(200, call(locate(db, req["repo"], req.get("commit") or None, text, load_config())))
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:  # the page shows the message instead of a blank result
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def log_message(self, *args) -> None:
        pass


def main() -> None:
    global db
    threading.Thread(target=loop.run_forever, daemon=True).start()

    async def connect() -> GraphDB:
        return GraphDB()

    db = call(connect())
    port = int(os.environ.get("PORT", "8000"))
    print(f"Faultline on http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
