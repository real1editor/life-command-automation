#!/usr/bin/env python3
"""GitHub REST wrapper for the Gemini Live bridge.

Uses GITHUB_PAT or GITHUB_TOKEN from environment; never logs token values.
All state paths are strictly allowlisted to reports/, data/, memory/, and PLAN.md.
Secret files, workflows, scripts, bridge code, and path traversal are blocked.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:  # package import
    from .policy import allowed_workflows
except ImportError:  # file/script import
    from policy import allowed_workflows

API = "https://api.github.com"
DEFAULT_REPO = "real1editor/life-command-automation"
ALLOWED_PREFIXES = ("reports/", "data/", "memory/")
ALLOWED_DIRS = ("reports", "data", "memory")
ALLOWED_EXACT_PATHS = {"PLAN.md"}
ALLOWED_EXTS = {".md", ".csv", ".json", ".txt"}
FORBIDDEN_PREFIXES = (
    ".env",
    ".github/",
    ".git/",
    ".opencode/",
    "scripts/",
    "live_bridge/",
    "webhook/",
    "profiles/",
)
SECRET_NAME_RE = re.compile(
    r"(^\.env|secret|credential|password|passwd|private[_-]?key|id_rsa|id_ed25519|"
    r"token|\.npmrc$|\.pypirc$|\.netrc$)",
    re.IGNORECASE,
)


class BridgeError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(f"[github-client] {msg}", flush=True)


def repo_slug() -> str:
    return (os.getenv("GITHUB_REPOSITORY") or DEFAULT_REPO).strip()


def token() -> str:
    return (os.getenv("GITHUB_PAT") or os.getenv("GITHUB_TOKEN") or "").strip()


def validate_path(path: str) -> str:
    """Validate a read/write path against the strict repository allowlist."""
    raw = str(path or "").strip()
    if not raw:
        raise BridgeError("path is empty")
    if "\x00" in raw:
        raise BridgeError(f"path not allowed: {path}")
    if raw.startswith(("/", "\\")):
        raise BridgeError(f"absolute path not allowed: {path}")
    norm = raw.replace("\\", "/")
    decoded = urllib.parse.unquote(norm)
    for candidate in (norm, decoded):
        parts = candidate.split("/")
        if any(part in {"..", ".", ""} for part in parts):
            raise BridgeError(f"path traversal/empty segment not allowed: {path}")

    low = norm.lower()
    parts_lower = [part.lower() for part in norm.split("/")]
    if low.startswith(FORBIDDEN_PREFIXES) or any(
        low.startswith(f"/{prefix}") for prefix in FORBIDDEN_PREFIXES
    ):
        raise BridgeError(f"path blocked by security boundary: {path}")
    # Explicitly deny secret/credential-like files anywhere in the repo path.
    if any(SECRET_NAME_RE.search(part) for part in parts_lower):
        raise BridgeError(f"secret/credential path blocked: {path}")
    if any(part.startswith(".env") for part in parts_lower):
        raise BridgeError(f"secret file blocked: {path}")

    is_exact_plan = norm in ALLOWED_EXACT_PATHS
    if not is_exact_plan and not norm.startswith(ALLOWED_PREFIXES):
        raise BridgeError(f"path outside allowlist: {path}")
    if Path(norm).suffix.lower() not in ALLOWED_EXTS:
        raise BridgeError(f"file type not allowed: {path}")
    return norm


def validate_write_path(path: str) -> str:
    """Writes share the strict path allowlist and secret-file guards."""
    return validate_path(path)


def validate_workflow_file(workflow_file: str) -> str:
    """Validate workflow_dispatch target: filename only, no paths/env/workflows."""
    wf = str(workflow_file or "").strip()
    if not wf or "/" in wf or "\\" in wf or ".." in wf or wf.startswith("."):
        raise BridgeError(f"invalid workflow file: {workflow_file}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml", wf):
        raise BridgeError(f"invalid workflow file: {workflow_file}")
    if wf not in allowed_workflows():
        raise BridgeError(f"workflow not in voice allowlist: {wf}")
    return wf


class GitHubClient:
    def __init__(self, dry_run: bool = False, repo: str | None = None, requester=None):
        self.dry_run = dry_run
        self.repo = (repo or repo_slug()).strip()
        self._requester = requester  # test hook: fn(method,url,headers,body)->(status, dict|str)

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, Any]:
        url = f"{API}{path}"
        headers = {
            "accept": "application/vnd.github+json",
            "user-agent": "life-agent-gemini-live-bridge",
            "x-github-api-version": "2022-11-28",
        }
        tok = token()
        if tok:
            headers["authorization"] = f"Bearer {tok}"
        elif not self.dry_run and self._requester is None:
            raise BridgeError("GITHUB_PAT/GITHUB_TOKEN not set")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        if data is not None:
            headers["content-type"] = "application/json"

        if self._requester is not None:
            return self._requester(method, url, headers, data.decode("utf-8") if data else None)

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    return resp.status, raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            return e.code, raw

    def _get_file(self, path: str, ref: str = "master") -> dict:
        status, data = self._request("GET", f"/repos/{self.repo}/contents/{path}?ref={ref}")
        if status != 200 or not isinstance(data, dict):
            raise BridgeError(f"GET {path} failed: HTTP {status}")
        return data

    def read_state_file(self, path: str, ref: str = "master") -> dict:
        """Return {path, sha, content}. Strict allowlist."""
        path = validate_path(path)
        if self.dry_run:
            local = Path(path)
            if not local.exists():
                raise BridgeError(f"dry-run fixture missing: {path}")
            content = local.read_text(encoding="utf-8", errors="replace")
            return {"path": path, "sha": "dry-run-sha", "content": content}
        data = self._get_file(path, ref=ref)
        raw = data.get("content") or ""
        try:
            content = base64.b64decode(raw).decode("utf-8", errors="replace")
        except Exception as e:
            raise BridgeError(f"decode failed for {path}: {e}") from e
        return {"path": path, "sha": data.get("sha", ""), "content": content}

    def update_state_file(self, path: str, content_or_patch: str, message: str, sha: str | None = None, ref: str = "master") -> dict:
        """Update a file via GitHub contents API with explicit SHA conflict check."""
        path = validate_write_path(path)
        if not (message or "").strip():
            raise BridgeError("commit message is required")
        if self.dry_run:
            return {"ok": True, "dry_run": True, "path": path, "message": message, "sha_used": sha or "dry-run-sha"}
        current = self._get_file(path, ref=ref)
        current_sha = str(current.get("sha") or "")
        if sha is not None:
            if str(sha) != current_sha:
                raise BridgeError(f"SHA conflict for {path}: expected {sha}, found {current_sha}")
        else:
            sha = current_sha
        payload = {
            "message": message,
            "content": base64.b64encode((content_or_patch or "").encode("utf-8")).decode("ascii"),
            "sha": sha,
            "branch": ref,
        }
        status, data = self._request("PUT", f"/repos/{self.repo}/contents/{path}", payload)
        if status not in (200, 201):
            raise BridgeError(f"PUT {path} failed: HTTP {status}")
        return {"ok": True, "path": path, "sha": (data.get("content") or {}).get("sha", "") if isinstance(data, dict) else ""}

    def list_dir(self, prefix: str, ref: str = "master") -> list[str]:
        prefix = prefix.strip().lstrip("/")
        if prefix and prefix not in ALLOWED_DIRS and not prefix.startswith(ALLOWED_PREFIXES):
            raise BridgeError(f"prefix outside allowlist: {prefix}")
        if self.dry_run:
            root = Path(prefix)
            if not root.exists():
                return []
            return [p.as_posix() for p in sorted(root.glob("*")) if p.is_file()]
        status, data = self._request("GET", f"/repos/{self.repo}/contents/{prefix}?ref={ref}")
        if status != 200 or not isinstance(data, list):
            return []
        return [str(item.get("path")) for item in data if item.get("type") == "file"]

    def get_latest_agent_reports(self, ref: str = "master") -> dict:
        """Collect latest focus report, memory, and compact CSV summaries."""
        focus_files = self.list_dir("reports", ref=ref)
        focus_files = [p for p in focus_files if re.match(r"reports/focus-\d{4}-\d{2}-\d{2}\.md$", p)]
        latest_focus = None
        focus_content = ""
        if focus_files:
            latest_path = sorted(focus_files)[-1]
            latest_focus = self.read_state_file(latest_path, ref=ref)
            focus_content = latest_focus["content"]

        memory_content = ""
        try:
            memory_content = self.read_state_file("memory/lessons-learned.md", ref=ref)["content"]
        except BridgeError:
            memory_content = ""

        digest: dict[str, Any] = {"items": 0, "subjects": []}
        try:
            raw_digest = self.read_state_file("data/daily_emails.json", ref=ref)["content"]
            parsed = json.loads(raw_digest)
            if isinstance(parsed, list):
                digest["items"] = len(parsed)
                digest["subjects"] = [str((it or {}).get("subject") or "")[:120] for it in parsed[:3] if isinstance(it, dict)]
        except Exception:
            pass

        summaries: dict[str, Any] = {}
        for name in ("job-tracker.csv", "content-queue.csv", "activity-log.csv"):
            try:
                raw = self.read_state_file(f"data/{name}", ref=ref)["content"]
            except BridgeError:
                summaries[name] = {"rows": 0, "status_counts": {}}
                continue
            rows = list(csv.DictReader(io.StringIO(raw)))
            status_key = "Status"
            if name == "activity-log.csv":
                status_key = "Status (Done/Partial/Dropped/Missed)"
            counts: dict[str, int] = {}
            for row in rows:
                status = (row.get(status_key) or "(blank)").strip() or "(blank)"
                counts[status] = counts.get(status, 0) + 1
            summaries[name] = {"rows": len(rows), "status_counts": counts}

        return {
            "repo": self.repo,
            "ref": ref,
            "latest_focus_report": latest_focus["path"] if latest_focus else None,
            "focus_content": focus_content[:12000],
            "memory_content": memory_content[:12000],
            "digest_summary": digest,
            "csv_summaries": summaries,
        }

    def trigger_github_workflow(self, workflow_file: str, ref: str = "master", inputs: dict | None = None) -> dict:
        wf = validate_workflow_file(workflow_file)
        if inputs is not None and not isinstance(inputs, dict):
            raise BridgeError("workflow inputs must be an object")
        payload = {"ref": ref or "master", "inputs": inputs or {}}
        if self.dry_run:
            return {"ok": True, "dry_run": True, "workflow_file": wf, "payload": payload}
        status, data = self._request("POST", f"/repos/{self.repo}/actions/workflows/{wf}/dispatches", payload)
        if status not in (200, 201, 204):
            raise BridgeError(f"workflow_dispatch failed: HTTP {status}: {str(data)[:300]}")
        return {"ok": True, "workflow_file": wf, "ref": payload["ref"]}
