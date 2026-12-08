"""Command line entry point: `python -m grok_repo_analyzer ...`."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import collector, grok

SYSTEM_PROMPT = """You are a senior engineer reviewing an unfamiliar repository.
You receive the file tree and the contents of the most important files.
Write a Markdown report with exactly these sections:

## Summary
What the project does and who it is for, in 3-5 sentences.

## Architecture
Main components, how data flows between them, and the entry points. Cite file paths.

## Tech stack
Languages, frameworks, build and test tooling actually present in the files.

## Risks and smells
Up to 5 concrete problems (bugs, missing tests, security issues, outdated deps).
Each item must cite a file path. Do not invent problems you cannot see.

## Suggested first issues
Up to 3 small, well-scoped tasks a new contributor could pick up, each with a title
and a 2-3 sentence description.

Base every claim on the provided files. If something is not visible, say so."""


def _slug(source: str) -> str:
    s = source.rstrip("/").removesuffix(".git")
    s = s.split("/")[-2] + "-" + s.split("/")[-1] if "/" in s else s
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-") or "repo"


def cmd_analyze(args: argparse.Namespace) -> int:
    source = args.source
    cloned = None
    try:
        if collector.is_remote(source):
            print(f"cloning {source} ...", file=sys.stderr)
            cloned = collector.clone(source)
            root = cloned
            name = _slug(source)
        else:
            root = Path(source)
            if not root.is_dir():
                print(f"not a directory: {source}", file=sys.stderr)
                return 2
            name = root.resolve().name

        packed = collector.pack(root, budget_chars=args.budget, name=name)
        print(
            f"{name}: {len(packed.included)} files packed, {packed.skipped} skipped, "
            f"{packed.chars:,} chars (~{packed.chars // 4:,} tokens)",
            file=sys.stderr,
        )
        if args.dry_run:
            for rel in packed.included:
                print(rel)
            return 0

        user = f"Repository: {name}\n\n# File tree\n{packed.tree}\n\n# Files\n{packed.body}"
        result = grok.ask(SYSTEM_PROMPT, user, model=args.model)
        grok.log_usage(result, "analyze", source, Path(args.log))

        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{name}.md"
        header = (
            f"# Repository report: {name}\n\n"
            f"- Source: {source}\n- Model: {result.model}\n"
            f"- Tokens: {result.input_tokens:,} in / {result.output_tokens:,} out\n"
        )
        if result.cost_usd is not None:
            header += f"- Cost: ${result.cost_usd:.4f}\n"
        out_path.write_text(header + "\n" + result.text.strip() + "\n", encoding="utf-8")
        cost = f"${result.cost_usd:.4f}" if result.cost_usd is not None else "n/a"
        print(f"wrote {out_path} ({result.input_tokens:,} in / {result.output_tokens:,} out, {cost})",
              file=sys.stderr)
        return 0
    except grok.GrokError as e:
        print(f"Grok API error: {e}", file=sys.stderr)
        return 1
    finally:
        if cloned is not None:
            collector.cleanup(cloned)


def cmd_usage(args: argparse.Namespace) -> int:
    print(json.dumps(grok.summarize_log(Path(args.log)), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="grok-repo-analyzer",
                                description="Analyze a GitHub repository with Grok.")
    p.add_argument("--log", default="usage/usage_log.jsonl", help="API usage log path")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze", help="write a Markdown report for a repo")
    a.add_argument("source", help="GitHub URL or local directory")
    a.add_argument("--model", default=grok.DEFAULT_MODEL)
    a.add_argument("--budget", type=int, default=200_000, help="max prompt chars")
    a.add_argument("--out", default="reports")
    a.add_argument("--dry-run", action="store_true", help="pack files only, no API call")
    a.set_defaults(func=cmd_analyze)

    u = sub.add_parser("usage", help="sum tokens and cost from the usage log")
    u.set_defaults(func=cmd_usage)

    args = p.parse_args(argv)
    return args.func(args)
