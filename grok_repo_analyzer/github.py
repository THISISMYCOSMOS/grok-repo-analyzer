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


class EventError(RuntimeError):
    pass


def pr_from_event(event_path: str | None = None) -> dict:
    """Read the pull_request object from the Actions event payload."""
    path = event_path or os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        raise EventError("GITHUB_EVENT_PATH is not set (not running in GitHub Actions?)")
    event = json.loads(Path(path).read_text(encoding="utf-8"))
    pr = event.get("pull_request")
    if not pr:
        raise EventError("event has no pull_request")
    return pr


def find_comment(comments: list[dict], marker: str) -> dict | None:
    for c in comments:
        if marker in (c.get("body") or ""):
            return c
    return None


def find_pr_comment(repo: str, number: int, marker: str, token: str,
                    request=_request) -> dict | None:
    """Our earlier comment on this PR, searching up to MAX_PAGES pages."""
    url = f"{API}/repos/{repo}/issues/{number}/comments"
    page = 1
    while True:  # busy PRs can have more than one page of comments
        comments = request("GET", f"{url}?per_page={PAGE_SIZE}&page={page}", token) or []
        mine = find_comment(comments, marker)
        if mine or len(comments) < PAGE_SIZE or page >= MAX_PAGES:
            return mine
        page += 1


def repo_comments_with(repo: str, marker: str, token: str, request=_request) -> list[dict]:
    """All issue and PR comments in the repo that contain marker."""
    url = f"{API}/repos/{repo}/issues/comments"
    found = []
    for page in range(1, MAX_PAGES + 1):
        comments = request("GET", f"{url}?per_page={PAGE_SIZE}&page={page}", token) or []
        found += [c for c in comments if marker in (c.get("body") or "")]
        if len(comments) < PAGE_SIZE:
            break
    return found


def upsert_comment(repo: str, number: int, body: str, marker: str, token: str,
                   request=_request) -> str:
    """Edit our earlier comment if there is one, else create it. Returns the comment URL."""
    url = f"{API}/repos/{repo}/issues/{number}/comments"
    mine = find_pr_comment(repo, number, marker, token, request=request)
    if mine:
        out = request("PATCH", f"{API}/repos/{repo}/issues/comments/{mine['id']}", token,
                      {"body": body})
    else:
        out = request("POST", url, token, {"body": body})
    return out.get("html_url", "")
