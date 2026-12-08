"""Post or update the review comment on a pull request (GitHub REST API, stdlib only)."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

API = "https://api.github.com"
PAGE_SIZE = 100
MAX_PAGES = 20  # stop after 2,000 comments rather than loop forever


def _request(method: str, url: str, token: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "grok-repo-analyzer",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8") or "null")


def pr_from_event(event_path: str | None = None) -> dict:
    """Read the pull_request object from the Actions event payload."""
    path = event_path or os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        raise RuntimeError("GITHUB_EVENT_PATH is not set (not running in GitHub Actions?)")
    event = json.loads(Path(path).read_text(encoding="utf-8"))
    pr = event.get("pull_request")
    if not pr:
        raise RuntimeError("event has no pull_request")
    return pr


def find_comment(comments: list[dict], marker: str) -> dict | None:
    for c in comments:
        if marker in (c.get("body") or ""):
            return c
    return None


def upsert_comment(repo: str, number: int, body: str, marker: str, token: str,
                   request=_request) -> str:
    """Edit our earlier comment if there is one, else create it. Returns the comment URL."""
    url = f"{API}/repos/{repo}/issues/{number}/comments"
    mine = None
    page = 1
    while mine is None:  # busy PRs can have more than one page of comments
        comments = request("GET", f"{url}?per_page={PAGE_SIZE}&page={page}", token) or []
        mine = find_comment(comments, marker)
        if len(comments) < PAGE_SIZE or page >= MAX_PAGES:
            break
        page += 1
    if mine:
        out = request("PATCH", f"{API}/repos/{repo}/issues/comments/{mine['id']}", token,
                      {"body": body})
    else:
        out = request("POST", url, token, {"body": body})
    return out.get("html_url", "")
