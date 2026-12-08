"""Check that file paths cited in a report actually exist in the repository."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .collector import TEXT_EXTS

# Inline code spans: `src/app.py`, `src/app.py:42`, `src/app.py::main`
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
# Something that looks like a path: has a slash, or ends with a file extension.
_PATHISH = re.compile(r"^[\w.\-/]+(?:/[\w.\-]*|\.[A-Za-z0-9]{1,8})$")
FILE_EXTS = {e.lstrip(".") for e in TEXT_EXTS} | {
    "rst", "lock", "cfg", "in", "mod", "sum", "env", "gradle", "xml", "proto",
    "png", "svg", "jpg", "csv", "tf", "lua", "ex", "exs", "dart", "zig",
}
_SUFFIX = re.compile(r"(?::\d+(?:-\d+)?|::[\w.]+|#L\d+(?:-L\d+)?)$")


@dataclass
class PathCheck:
    verified: list[str]
    missing: list[str]

    @property
    def total(self) -> int:
        return len(self.verified) + len(self.missing)


def cited_paths(text: str) -> list[str]:
    """Return unique path-like strings from inline code spans, in order of appearance."""
    seen: dict[str, None] = {}
    for span in _CODE_SPAN.findall(text):
        cand = _SUFFIX.sub("", span.strip()).strip("/").removeprefix("./")
        if not cand or " " in cand or cand.startswith(("http", "-")):
            continue
        if "/" not in cand and "." not in cand:
            continue
        if not _PATHISH.match(cand):
            continue
        # Without a slash, only accept known file extensions, so dotted identifiers
        # like `json.dumps` or `Signer.sign` and versions like `2.3.0` are ignored.
        if "/" not in cand and cand.rsplit(".", 1)[-1].lower() not in FILE_EXTS:
            continue
        seen.setdefault(cand, None)
    return list(seen)


def check(text: str, files: list[str]) -> PathCheck:
    """Match cited paths against the repo's file list.

    A path counts as verified if it is a file, a directory, or a bare file name
    that exists somewhere in the repo (e.g. `pyproject.toml`).
    """
    file_set = set(files)
    dirs = {f.rsplit("/", 1)[0] for f in files if "/" in f}
    for d in list(dirs):
        while "/" in d:
            d = d.rsplit("/", 1)[0]
            dirs.add(d)
    basenames = {f.rsplit("/", 1)[-1] for f in files}

    verified, missing = [], []
    for p in cited_paths(text):
        if p in file_set or p in dirs or ("/" not in p and p in basenames):
            verified.append(p)
        elif any(f.endswith("/" + p) for f in file_set):
            verified.append(p)  # cited relative to a package dir, e.g. `itsdangerous/signer.py`
        else:
            missing.append(p)
    return PathCheck(verified, missing)


def render(result: PathCheck) -> str:
    lines = ["## Path check", ""]
    if result.total == 0:
        lines.append("No file paths cited.")
        return "\n".join(lines) + "\n"
    lines.append(f"{len(result.verified)}/{result.total} cited paths exist in the repository.")
    if result.missing:
        lines += ["", "Not found (treat claims that rely on these with suspicion):", ""]
        lines += [f"- `{p}`" for p in result.missing]
    return "\n".join(lines) + "\n"
