"""Collect a repository's files and pack them into a prompt-sized text block."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {
    ".git", "node_modules", "dist", "build", ".venv", "venv", "__pycache__",
    ".next", ".turbo", "target", "vendor", ".idea", ".vscode", "coverage",
}

TEXT_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".rb",
    ".php", ".c", ".h", ".cpp", ".hpp", ".cs", ".swift", ".scala", ".sh",
    ".md", ".txt", ".toml", ".yaml", ".yml", ".json", ".cfg", ".ini",
    ".html", ".css", ".scss", ".sql", ".vue", ".svelte", ".dockerfile",
}

# Files that explain a project fastest go first.
PRIORITY_NAMES = (
    "readme.md", "readme", "readme.rst", "pyproject.toml", "package.json",
    "cargo.toml", "go.mod", "setup.py", "requirements.txt", "dockerfile",
    "makefile", "contributing.md",
)

MAX_FILE_BYTES = 60_000


@dataclass
class PackedRepo:
    name: str
    tree: str
    body: str
    included: list[str]
    skipped: int

    @property
    def chars(self) -> int:
        return len(self.tree) + len(self.body)


def is_remote(source: str) -> bool:
    return source.startswith(("https://", "http://", "git@"))


class CloneError(RuntimeError):
    pass


def clone(url: str) -> Path:
    """Shallow-clone a remote repository into a temp dir and return its path."""
    dest = Path(tempfile.mkdtemp(prefix="gra-"))
    proc = subprocess.run(
        ["git", "clone", "--depth", "1", "--quiet", url, str(dest)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        cleanup(dest)
        detail = proc.stderr.strip().splitlines()
        raise CloneError(f"could not clone {url}: {detail[-1] if detail else 'git clone failed'}")
    return dest


def cleanup(path: Path) -> None:
    def _onerror(func, p, _exc):  # git pack files are read-only on Windows
        os.chmod(p, 0o700)
        func(p)

    shutil.rmtree(path, onerror=_onerror)


def _is_text(path: Path) -> bool:
    if path.suffix.lower() in TEXT_EXTS or path.name.lower() in PRIORITY_NAMES:
        return True
    return False


def _rank(rel: str) -> tuple[int, int, str]:
    name = rel.rsplit("/", 1)[-1].lower()
    depth = rel.count("/")
    if name in PRIORITY_NAMES:
        return (0, depth, rel)
    if "test" in rel.lower():
        return (2, depth, rel)
    return (1, depth, rel)


def list_files(root: Path) -> list[str]:
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fn in filenames:
            full = Path(dirpath) / fn
            files.append(full.relative_to(root).as_posix())
    return sorted(files)


def _tree(all_files: list[str]) -> str:
    tree = "\n".join(all_files[:2000])
    if len(all_files) > 2000:
        tree += f"\n... ({len(all_files) - 2000} more files)"
    return tree


def _candidates(root: Path, all_files: list[str]):
    """Yield (rel, block) for readable text files in priority order, or (rel, None)."""
    for rel in sorted(all_files, key=_rank):
        path = root / rel
        if not _is_text(path) or path.stat().st_size > MAX_FILE_BYTES:
            yield rel, None
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            yield rel, None
            continue
        yield rel, f"\n===== {rel} =====\n{text}\n"


@dataclass
class ChunkedRepo:
    name: str
    tree: str
    files: list[str]
    chunks: list[str]
    chunk_files: list[list[str]]
    skipped: int


def pack_chunks(root: Path, chunk_chars: int = 200_000, max_chunks: int = 4,
                name: str | None = None) -> ChunkedRepo:
    """Split file bodies into up to max_chunks groups of at most chunk_chars each.

    Files are taken in the same priority order as pack(), so if the repo is too
    big even for max_chunks, the least important files are the ones dropped.
    """
    all_files = list_files(root)
    bodies: list[list[str]] = []
    chunk_files: list[list[str]] = []
    sizes: list[int] = []
    skipped = 0
    for rel, block in _candidates(root, all_files):
        if block is None or len(block) > chunk_chars:
            skipped += 1
            continue
        # First fit: put the file in the earliest chunk with room, else open a new one.
        slot = next((i for i, s in enumerate(sizes) if s + len(block) <= chunk_chars), None)
        if slot is None:
            if len(sizes) >= max_chunks:
                skipped += 1
                continue
            bodies.append([])
            chunk_files.append([])
            sizes.append(0)
            slot = len(sizes) - 1
        bodies[slot].append(block)
        chunk_files[slot].append(rel)
        sizes[slot] += len(block)
    return ChunkedRepo(
        name=name or root.resolve().name,
        tree=_tree(all_files),
        files=all_files,
        chunks=["".join(b) for b in bodies],
        chunk_files=chunk_files,
        skipped=skipped,
    )


def pack(root: Path, budget_chars: int = 200_000, name: str | None = None) -> PackedRepo:
    """Build a file tree plus as many file bodies as fit in budget_chars."""
    all_files = list_files(root)
    tree = _tree(all_files)

    parts: list[str] = []
    included: list[str] = []
    used = len(tree)
    skipped = 0
    for rel, chunk in _candidates(root, all_files):
        if chunk is None:
            skipped += 1
            continue
        if used + len(chunk) > budget_chars:
            skipped += 1
            continue
        parts.append(chunk)
        included.append(rel)
        used += len(chunk)

    return PackedRepo(
        name=name or root.resolve().name,
        tree=tree,
        body="".join(parts),
        included=included,
        skipped=skipped,
    )
