"""Command line entry point: `python -m grok_repo_analyzer ...`."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from . import budget, collector, diffs, github, grok, issues, review, verify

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


CHUNK_PROMPT = """You are reading one part of a larger repository so that a later step can
write a full report. You see the whole file tree but only some file contents.
Write compact notes in Markdown:

- For each file you were given: one line on its role, plus its key classes/functions.
- How these files connect to each other and to other paths in the tree.
- Concrete problems you can see (bugs, missing tests, security issues), each with a file path.

Only describe what is in the provided files. Use inline code for every file path."""


def _analyze_single(args, root: Path, name: str, source: str):
    packed = collector.pack(root, budget_chars=args.budget, name=name)
    print(
        f"{name}: {len(packed.included)} files packed, {packed.skipped} skipped, "
        f"{packed.chars:,} chars (~{packed.chars // 4:,} tokens)",
        file=sys.stderr,
    )
    if args.dry_run:
        for rel in packed.included:
            print(rel)
        return None, ""
    user = f"Repository: {name}\n\n# File tree\n{packed.tree}\n\n# Files\n{packed.body}"
    result = _ask_local(args, SYSTEM_PROMPT, user)
    grok.log_usage(result, "analyze", source, Path(args.log))
    return [result], result.text


def _analyze_chunked(args, root: Path, name: str, source: str):
    """Map-reduce: notes per chunk of files, then one report written from all notes."""
    repo = collector.pack_chunks(root, chunk_chars=args.budget, max_chunks=args.chunks, name=name)
    n_files = sum(len(f) for f in repo.chunk_files)
    print(f"{name}: {n_files} files in {len(repo.chunks)} chunks, {repo.skipped} skipped",
          file=sys.stderr)
    if args.dry_run:
        for i, files in enumerate(repo.chunk_files, 1):
            print(f"# chunk {i} ({len(files)} files)")
            for rel in files:
                print(rel)
        return None, ""

    results = []
    notes = []
    for i, body in enumerate(repo.chunks, 1):
        user = (f"Repository: {name} (part {i} of {len(repo.chunks)})\n\n"
                f"# File tree\n{repo.tree}\n\n# Files in this part\n{body}")
        r = _ask_local(args, CHUNK_PROMPT, user)
        grok.log_usage(r, f"analyze-chunk-{i}", source, Path(args.log))
        print(f"  chunk {i}/{len(repo.chunks)}: {r.input_tokens:,} in / {r.output_tokens:,} out",
              file=sys.stderr)
        results.append(r)
        notes.append(f"## Notes from part {i}\n\n{r.text.strip()}")

    user = (f"Repository: {name}\n\n# File tree\n{repo.tree}\n\n"
            f"# Notes written by reviewers who each read part of the files\n\n"
            + "\n\n".join(notes))
    final = _ask_local(args, SYSTEM_PROMPT, user)
    grok.log_usage(final, "analyze-merge", source, Path(args.log))
    results.append(final)
    return results, final.text


def _slug(source: str) -> str:
    s = source.rstrip("/").removesuffix(".git")
    # "git@host:owner/repo" separates host and path with ":", not "/".
    parts = re.split(r"[/:]", s) if collector.is_remote(s) else s.split("/")
    s = parts[-2] + "-" + parts[-1] if len(parts) > 1 else s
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

        if args.chunks > 1:
            results, report = _analyze_chunked(args, root, name, source)
        else:
            results, report = _analyze_single(args, root, name, source)
        if results is None:  # dry run
            return 0

        check = verify.check(report, collector.list_files(root))
        model = results[-1].model
        tok_in = sum(r.input_tokens for r in results)
        tok_out = sum(r.output_tokens for r in results)
        costs = [r.cost_usd for r in results]
        cost = sum(costs) if all(c is not None for c in costs) else None

        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{name}.md"
        header = (
            f"# Repository report: {name}\n\n"
            f"- Source: {source}\n- Model: {model}\n"
            f"- API calls: {len(results)}\n"
            f"- Tokens: {tok_in:,} in / {tok_out:,} out\n"
        )
        if cost is not None:
            header += f"- Cost: ${cost:.4f}\n"
        out_path.write_text(
            header + "\n" + report.strip() + "\n\n" + verify.render(check), encoding="utf-8"
        )
        cost_s = f"${cost:.4f}" if cost is not None else "n/a"
        print(f"wrote {out_path} ({len(results)} calls, {tok_in:,} in / {tok_out:,} out, {cost_s}; "
              f"paths {len(check.verified)}/{check.total} verified)", file=sys.stderr)
        return 0
    except grok.GrokError as e:
        print(f"Grok API error: {e}", file=sys.stderr)
        return 1
    except budget.BudgetExceeded as e:
        print(e, file=sys.stderr)
        return 3
    except collector.CloneError as e:
        print(e, file=sys.stderr)
        return 2
    finally:
        if cloned is not None:
            collector.cleanup(cloned)


def _read_report(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as e:
        print(f"cannot read report {path}: {e.strerror or e}", file=sys.stderr)
        return None


def cmd_check(args: argparse.Namespace) -> int:
    text = _read_report(args.report)
    if text is None:
        return 2
    cloned = None
    try:
        if collector.is_remote(args.source):
            cloned = collector.clone(args.source)
            root = cloned
        else:
            root = Path(args.source)
            if not root.is_dir():
                # An empty file list would report every cited path as missing.
                print(f"not a directory: {args.source}", file=sys.stderr)
                return 2
        result = verify.check(text, collector.list_files(root))
    except collector.CloneError as e:
        print(e, file=sys.stderr)
        return 2
    finally:
        if cloned is not None:
            collector.cleanup(cloned)
    print(verify.render(result))
    return 1 if result.missing else 0


def cmd_issues(args: argparse.Namespace) -> int:
    text = _read_report(args.report)
    if text is None:
        return 2
    drafts = issues.parse(text)
    if not drafts:
        print(f'no "{issues.SECTION}" items found in {args.report}', file=sys.stderr)
        return 1
    source = issues.source_of(text)
    if args.json:
        print(json.dumps([{"title": d.title, "body": issues.render_body(d, source)}
                          for d in drafts], indent=2, ensure_ascii=False))
    else:
        print(issues.render_markdown(drafts, source), end="")
    flagged = sum(1 for d in drafts if d.unverified_paths)
    note = f", {flagged} with paths the report could not verify" if flagged else ""
    print(f"{len(drafts)} issue drafts{note}", file=sys.stderr)
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    pr = None
    if args.base is None or args.post:
        try:
            pr = github.pr_from_event()
        except github.EventError as e:
            hint = ("--post only works inside a pull_request workflow" if args.post
                    else "outside GitHub Actions, pass --base (and optionally --head)")
            print(f"{e}; {hint}", file=sys.stderr)
            return 2
    base = args.base or pr["base"]["sha"]
    head = args.head or (pr["head"]["sha"] if pr else "HEAD")
    title = pr.get("title", "") if pr else args.title
    description = (pr.get("body") or "") if pr else ""

    raw = diffs.git_diff(Path(args.repo_dir), base, head)
    trimmed = diffs.trim(raw, max_chars=args.max_diff_chars)
    print(f"diff: {len(trimmed.files)} files kept ({len(trimmed.text):,} chars), "
          f"{len(trimmed.dropped)} dropped, {len(trimmed.truncated)} truncated", file=sys.stderr)
    if args.dry_run:
        print(trimmed.text)
        return 0

    if not args.post:
        try:
            _check_local_budget(args, budget.REVIEW_RESERVE_USD)
        except budget.BudgetExceeded as e:
            print(e, file=sys.stderr)
            return 3
        try:
            rv = review.run(trimmed, title, description, model=args.model,
                            max_output_tokens=args.max_output_tokens)
        except grok.GrokError as e:
            print(f"Grok API error: {e}", file=sys.stderr)
            return 1
        _log_review(rv, args, base, head)
        print(rv.body)
        return 0

    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("GITHUB_TOKEN and GITHUB_REPOSITORY are required with --post", file=sys.stderr)
        return 2
    existing = github.find_pr_comment(repo, pr["number"], review.MARKER, token)
    pr_total = budget.comment_cost(existing["body"]) if existing else 0.0

    if args.repo_budget_usd is not None:
        spent = sum(budget.comment_cost(c["body"])
                    for c in github.repo_comments_with(repo, review.MARKER, token))
        print(f"repo spend so far: ${spent:.4f} of ${args.repo_budget_usd:.2f}", file=sys.stderr)
        try:
            budget.check(spent, budget.REVIEW_RESERVE_USD, args.repo_budget_usd, "repo")
        except budget.BudgetExceeded as e:
            print(e, file=sys.stderr)
            body = budget.with_total(review.render_budget(str(e)), pr_total)
            github.upsert_comment(repo, pr["number"], body, review.MARKER, token)
            return 0

    try:
        rv = review.run(trimmed, title, description, model=args.model,
                        max_output_tokens=args.max_output_tokens)
    except grok.GrokError as e:
        print(f"Grok API error: {e}", file=sys.stderr)
        return 1
    _log_review(rv, args, base, head)
    if rv.result is not None:
        # Unknown cost counts as the worst case so the cap stays conservative.
        cost = rv.result.cost_usd
        pr_total += cost if cost is not None else budget.REVIEW_RESERVE_USD
    url = github.upsert_comment(repo, pr["number"], budget.with_total(rv.body, pr_total),
                                review.MARKER, token)
    print(f"comment: {url}", file=sys.stderr)
    return 0


def _log_review(rv, args, base: str, head: str) -> None:
    if rv.result is None:
        return
    grok.log_usage(rv.result, "review", f"{base}...{head}", Path(args.log))
    cost = f"${rv.result.cost_usd:.4f}" if rv.result.cost_usd is not None else "n/a"
    print(f"review: {rv.result.input_tokens:,} in / {rv.result.output_tokens:,} out, {cost}",
          file=sys.stderr)


def _ask_local(args, system: str, user: str) -> grok.GrokResult:
    """One analyze call, refused if it could push the local log past its cap."""
    _check_local_budget(args, budget.ANALYZE_RESERVE_USD)
    return grok.ask(system, user, model=args.model)


def _check_local_budget(args, reserve: float) -> None:
    spent = grok.summarize_log(Path(args.log))["cost_usd"]
    budget.check(spent, reserve, args.local_budget_usd, "local")


def cmd_usage(args: argparse.Namespace) -> int:
    print(json.dumps(grok.summarize_log(Path(args.log)), indent=2))
    return 0


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from None
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {n}")
    return n


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="grok-repo-analyzer",
                                description="Analyze a GitHub repository with Grok.")
    p.add_argument("--log", default="usage/usage_log.jsonl", help="API usage log path")
    p.add_argument("--local-budget-usd", type=float, default=0.50,
                   help="refuse local API calls once the usage log reaches this (default 0.50)")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze", help="write a Markdown report for a repo")
    a.add_argument("source", help="GitHub URL or local directory")
    a.add_argument("--model", default=grok.DEFAULT_MODEL)
    a.add_argument("--budget", type=_positive_int, default=200_000,
                   help="max chars of file content per API call")
    a.add_argument("--chunks", type=_positive_int, default=1,
                   help="split files into up to N parts, summarize each, then merge "
                        "(N+1 API calls; default 1 = single call)")
    a.add_argument("--out", default="reports")
    a.add_argument("--dry-run", action="store_true", help="pack files only, no API call")
    a.set_defaults(func=cmd_analyze)

    u = sub.add_parser("usage", help="sum tokens and cost from the usage log")
    u.set_defaults(func=cmd_usage)

    r = sub.add_parser("review", help="review a PR diff (in GitHub Actions or locally)")
    r.add_argument("--base", help="base ref; default: PR base from the Actions event")
    r.add_argument("--head", help="head ref; default: PR head from the event, else HEAD")
    r.add_argument("--repo-dir", default=".")
    r.add_argument("--title", default="", help="PR title when running locally")
    r.add_argument("--model", default=review.REVIEW_MODEL)
    r.add_argument("--max-diff-chars", type=_positive_int, default=40_000)
    r.add_argument("--max-output-tokens", type=_positive_int, default=1200)
    r.add_argument("--post", action="store_true", help="post/update the PR comment")
    r.add_argument("--repo-budget-usd", type=float, default=None,
                   help="with --post: stop reviewing once all review comments in the repo "
                        "add up to this many dollars")
    r.add_argument("--dry-run", action="store_true", help="print the trimmed diff, no API call")
    r.set_defaults(func=cmd_review)

    c = sub.add_parser("check", help="check file paths cited in an existing report (no API call)")
    c.add_argument("report", help="Markdown report path")
    c.add_argument("source", help="GitHub URL or local directory the report is about")
    c.set_defaults(func=cmd_check)

    i = sub.add_parser("issues",
                       help="turn a report's suggested first issues into drafts (no API call)")
    i.add_argument("report", help="Markdown report path")
    i.add_argument("--json", action="store_true",
                   help="print a JSON list of {title, body} for scripting")
    i.set_defaults(func=cmd_issues)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except grok.UsageLogError as e:
        print(e, file=sys.stderr)
        return 2
