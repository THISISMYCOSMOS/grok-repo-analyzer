"""Turn a report's "Suggested first issues" section into issue drafts (no API call)."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field

from . import verify

SECTION = "Suggested first issues"

_HEADING = re.compile(r"^##\s+(.+?)\s*$")
# "1. **Title**", "2) Title", "- **Title** rest", "### Title"
_ITEM = re.compile(r"^(\d+[.)]|[-*]|###)\s+(.+)$")
_BOLD = re.compile(r"^\*\*(.+?)\*\*[\s:.\-–—]*(.*)$")
_SOURCE = re.compile(r"^- Source:\s*(\S+)", re.MULTILINE)
_MISSING_ITEM = re.compile(r"^- `([^`]+)`$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dataclass
class IssueDraft:
    title: str
    body: str
    unverified_paths: list[str] = field(default_factory=list)


def _opens(line: str) -> str | None:
    m = _FENCE.match(line)
    # A backtick fence's info string cannot contain backticks, so
    # "```x``` is inline code" at the start of a line opens nothing.
    if m and not (m.group(1)[0] == "`" and "`" in line[m.end():]):
        return m.group(1)
    return None


def _closes(line: str, fence: str) -> bool:
    m = _FENCE.match(line)
    return bool(m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence)
                and not line.strip().lstrip(fence[0]))


def _with_fences(lines):
    """Yield (line, in_code); fence lines themselves count as code.

    A fence with no closing line is treated as plain text, so a stray or
    misread opener can never swallow the rest of the report.
    """
    lines = list(lines)
    i = 0
    while i < len(lines):
        fence = _opens(lines[i])
        end = next((j for j in range(i + 1, len(lines)) if _closes(lines[j], fence)),
                   None) if fence else None
        if end is None:
            yield lines[i], False
            i += 1
            continue
        for line in lines[i:end + 1]:
            yield line, True
        i = end + 1


def _section(text: str, name: str) -> list[str]:
    lines, inside = [], False
    for line, in_code in _with_fences(text.splitlines()):
        m = None if in_code else _HEADING.match(line)
        if m:
            if inside:
                break
            inside = m.group(1).strip().lower() == name.lower()
            continue
        if inside:
            lines.append(line)
    return lines


def missing_paths(text: str) -> set[str]:
    """Paths the report's own Path check could not find in the repository."""
    return {m.group(1) for line in _section(text, "Path check")
            if (m := _MISSING_ITEM.match(line.strip()))}


def parse(text: str) -> list[IssueDraft]:
    """Split the section into one draft per top-level item.

    The first item fixes the style (### heading, numbered or bulleted); lines in
    any other style are body text, so a list inside an issue stays in that issue.
    """
    items: list[tuple[str, list[str]]] = []
    style = None
    for line, in_code in _with_fences(_section(text, SECTION)):
        m = _ITEM.match(line) if not in_code and line[:1] not in (" ", "\t") else None
        kind = _kind(m.group(1)) if m else None
        if kind and style is None:
            style = kind
        if kind and kind == style:
            head = m.group(2).strip()
            b = _BOLD.match(head)
            title, rest = (b.group(1).strip(), b.group(2).strip()) if b else (head, "")
            items.append((title, [rest] if rest else []))
        elif items:
            items[-1][1].append(line)

    missing = missing_paths(text)
    drafts = []
    for title, body_lines in items:
        body = textwrap.dedent("\n".join(body_lines)).strip()
        cited = verify.cited_paths(title + "\n" + body)
        drafts.append(IssueDraft(title.strip("* "), body,
                                 [p for p in cited if p in missing]))
    return drafts


def _kind(marker: str) -> str:
    if marker == "###":
        return "heading"
    return "bullet" if marker in "-*" else "number"


def source_of(text: str) -> str | None:
    m = _SOURCE.search(text)
    return m.group(1) if m else None


def render_body(draft: IssueDraft, source: str | None) -> str:
    parts = [draft.body or "_No description in the report._"]
    if draft.unverified_paths:
        paths = ", ".join(f"`{p}`" for p in draft.unverified_paths)
        parts.append(f"> **Check first:** {paths} could not be found in the repository "
                     "when the report was written.")
    origin = f" for {source}" if source else ""
    parts.append(f"<sub>Drafted from a Grok repository report{origin}.</sub>")
    return "\n\n".join(parts)


def render_markdown(drafts: list[IssueDraft], source: str | None) -> str:
    out = []
    for i, d in enumerate(drafts, 1):
        out.append(f"## Issue {i}: {d.title}\n\n{render_body(d, source)}")
    return "\n\n---\n\n".join(out) + "\n"
