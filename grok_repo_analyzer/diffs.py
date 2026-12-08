"""Collect a pull request diff and trim it so reviews stay cheap."""

from __future__ import annotations

import fnmatch
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# Files whose diffs cost tokens but rarely deserve review comments.
NOISE_PATTERNS = (
    "*.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock",
    "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock", "uv.lock",
    "*.min.js", "*.min.css", "*.map", "*.snap", "*.svg", "*.pb.go", "*_pb2.py",
    "dist/*", "build/*", "vendor/*", "node_modules/*", "*/generated/*",
)

_HEADER = re.compile(r"^diff --git a/(.+?) b/(.+)$", re.M)


@dataclass
class FileDiff:
    path: str
    text: str
    added: int
    removed: int


@dataclass
class TrimmedDiff:
    text: str
    files: list[str]
    dropped: list[str] = field(default_factory=list)  # noise, binary, or over budget
    truncated: list[str] = field(default_factory=list)  # kept, but cut short

    @property
    def empty(self) -> bool:
        return not self.files


def git_diff(repo: Path, base: str, head: str) -> str:
    """Diff of what head adds on top of the merge base with base (like a PR)."""
    out = subprocess.run(
        ["git", "-C", str(repo), "diff", "--no-color", "--no-ext-diff",
         "--unified=2", f"{base}...{head}"],
        check=True, capture_output=True,
    )
    return out.stdout.decode("utf-8", "replace")


def split(diff: str) -> list[FileDiff]:
    starts = [m.start() for m in _HEADER.finditer(diff)]
    files = []
    for i, s in enumerate(starts):
        chunk = diff[s: starts[i + 1] if i + 1 < len(starts) else len(diff)]
        path = _HEADER.match(chunk).group(2)
        lines = chunk.splitlines()
        added = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
        files.append(FileDiff(path, chunk, added, removed))
    return files


def is_noise(fd: FileDiff) -> bool:
    if "Binary files " in fd.text and fd.added == fd.removed == 0:
        return True
    name = fd.path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(fd.path, p) or fnmatch.fnmatch(name, p) for p in NOISE_PATTERNS)


def _cut(text: str, limit: int) -> str:
    cut = text[:limit]
    return cut[: cut.rfind("\n") + 1] + "... [diff truncated]\n"


def trim(diff: str, max_chars: int = 40_000, max_file_chars: int = 12_000) -> TrimmedDiff:
    """Drop noise, cap each file, then keep files (smallest change first) up to max_chars.

    Small changes first means one giant refactor cannot crowd out every other file.
    """
    kept: list[tuple[str, str]] = []
    dropped: list[str] = []
    truncated: list[str] = []
    candidates = []
    for fd in split(diff):
        if is_noise(fd):
            dropped.append(fd.path)
            continue
        text = fd.text
        if len(text) > max_file_chars:
            text = _cut(text, max_file_chars)
            truncated.append(fd.path)
        candidates.append((fd.path, text))

    used = 0
    for path, text in sorted(candidates, key=lambda c: len(c[1])):
        if used + len(text) > max_chars:
            dropped.append(path)
            continue
        kept.append((path, text))
        used += len(text)

    order = {p: i for i, (p, _) in enumerate(candidates)}
    kept.sort(key=lambda k: order[k[0]])  # back to diff order for readability
    return TrimmedDiff(
        text="".join(t for _, t in kept),
        files=[p for p, _ in kept],
        dropped=dropped,
        truncated=[p for p in truncated if p in {k for k, _ in kept}],
    )
