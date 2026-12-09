"""Review a pull request diff with Grok and render it as a PR comment."""

from __future__ import annotations

from dataclasses import dataclass

from . import grok, verify
from .diffs import TrimmedDiff

REVIEW_MODEL = "grok-4.20-0309-non-reasoning"  # cheapest tier, no reasoning tokens
MARKER = "<!-- grok-repo-analyzer:review -->"

REVIEW_PROMPT = """You review a pull request diff. Be brief and concrete.
Reply in Markdown with exactly these sections:

### What changed
2-4 bullets.

### Issues
Real problems only: bugs, security holes, broken edge cases, missing error handling.
Each bullet: `path/to/file:line` - the problem - a one-line fix.
If there are none, write "None found." Do not pad with style nits.

### Tests
One or two bullets on what should be tested and is not.

Only comment on code in the diff. Cite paths exactly as they appear in the diff."""


@dataclass
class Review:
    body: str
    result: grok.GrokResult | None
    check: verify.PathCheck | None


def build_input(diff: TrimmedDiff, title: str = "", description: str = "") -> str:
    parts = []
    if title:
        parts.append(f"PR title: {title}")
    if description:
        parts.append(f"PR description:\n{description[:2000]}")
    parts.append(f"# Diff\n{diff.text}")
    return "\n\n".join(parts)


def run(diff: TrimmedDiff, title: str = "", description: str = "",
        model: str = REVIEW_MODEL, max_output_tokens: int = 1200) -> Review:
    if diff.empty:
        return Review(render_skip(diff), None, None)
    result = grok.ask(REVIEW_PROMPT, build_input(diff, title, description), model=model,
                      max_output_tokens=max_output_tokens, store=False)
    check = verify.check(result.text, diff.files)
    return Review(render(result, check, diff), result, check)


def _footer(diff: TrimmedDiff) -> list[str]:
    notes = []
    if diff.dropped:
        notes.append(f"Skipped {len(diff.dropped)} file(s): "
                     + ", ".join(f"`{p}`" for p in diff.dropped[:10])
                     + (" ..." if len(diff.dropped) > 10 else ""))
    if diff.truncated:
        notes.append("Truncated: " + ", ".join(f"`{p}`" for p in diff.truncated))
    return notes


def render(result: grok.GrokResult, check: verify.PathCheck, diff: TrimmedDiff) -> str:
    lines = [MARKER, "## Grok review", "", result.text.strip(), ""]
    if check.missing:
        lines += ["> Paths not in this diff (double-check these claims): "
                  + ", ".join(f"`{p}`" for p in check.missing), ""]
    meta = [f"{result.model}", f"{result.input_tokens:,} in / {result.output_tokens:,} out"]
    if result.cost_usd is not None:
        meta.append(f"${result.cost_usd:.4f}")
    lines += ["<sub>" + " · ".join(meta) + "</sub>"]
    lines += [f"<sub>{n}</sub>" for n in _footer(diff)]
    return "\n".join(lines) + "\n"


def render_budget(message: str) -> str:
    return "\n".join([MARKER, "## Grok review", "",
                      f"Skipped: {message}. Raise `repo-budget-usd` to resume reviews."]) + "\n"


def render_skip(diff: TrimmedDiff) -> str:
    lines = [MARKER, "## Grok review", "",
             "Nothing to review after filtering (no API call was made)."]
    lines += [f"<sub>{n}</sub>" for n in _footer(diff)]
    return "\n".join(lines) + "\n"
