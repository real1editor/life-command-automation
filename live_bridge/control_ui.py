#!/usr/bin/env python3
"""Minimal local browser control UI for the bridge (localhost only)."""
from __future__ import annotations

import argparse
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

try:
    from .github_client import GitHubClient
    from .policy import status as policy_status
    from .tools import TOOL_SCHEMAS, ToolRegistry
except ImportError:
    from github_client import GitHubClient
    from policy import status as policy_status
    from tools import TOOL_SCHEMAS, ToolRegistry


class Handler(BaseHTTPRequestHandler):
    dry_run = False
    unlocked = False

    def log_message(self, fmt, *args):
        print(f"[control-ui] {fmt % args}", flush=True)

    def _send(self, body, status=200):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(data)))
        self.send_header("x-content-type-options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(self._page())

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length") or "0")).decode("utf-8")
        form = parse_qs(raw, keep_blank_values=True)
        tool = (form.get("tool") or [""])[0]
        try:
            args = json.loads((form.get("args") or ["{}"])[0])
        except Exception as e:
            self._send(self._page(f"Invalid JSON: {html.escape(str(e))}"), 400)
            return
        reg = ToolRegistry(GitHubClient(dry_run=self.dry_run), unlocked=self.unlocked)
        out = reg.call(tool, args)
        result = html.escape(json.dumps(out, ensure_ascii=False, indent=2))
        self._send(self._page(f"<pre>{result}</pre>"))

    def _page(self, message=""):
        opts = "".join(f'<option value="{t["name"]}">{t["name"]}</option>' for t in TOOL_SCHEMAS)
        return f"""<!doctype html><html><head><meta charset="utf-8"><title>Life Agent Control</title></head>
<body><h1>Life Agent Control</h1><p>Local only. Dry-run={self.dry_run} | Unlocked={self.unlocked}</p>
<pre>{html.escape(json.dumps(policy_status(), indent=2))}</pre>{message}
<form method="post"><label>Tool <select name="tool">{opts}</select></label><br>
<label>Args JSON<br><textarea name="args" rows="8" cols="80">{{}}</textarea></label><br>
<button type="submit">Call tool</button></form></body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--unlock", action="store_true")
    args = ap.parse_args()
    Handler.dry_run = args.dry_run
    Handler.unlocked = args.unlock
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Local control UI: http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
