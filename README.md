# grok-repo-analyzer

Point it at a GitHub repository and Grok writes an onboarding report: what the
project does, how it is put together, the tech stack, concrete risks (with file
paths), and a few starter issues for new contributors.

It also ships as a **GitHub Action**: every pull request gets a short Grok
review (what changed, real issues with `file:line`, missing tests) in a single
comment that is edited in place on each push.

Built on the [xAI Grok API](https://docs.grok.com) Responses endpoint. No
dependencies beyond the Python standard library and `git`.

## PR review Action

```yaml
# .github/workflows/grok-review.yml
name: Grok review
on:
  pull_request:
    types: [opened, synchronize, reopened]
permissions:
  contents: read
  pull-requests: write
  issues: read      # only needed with repo-budget-usd
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: THISISMYCOSMOS/grok-repo-analyzer@main
        with:
          xai-api-key: ${{ secrets.XAI_API_KEY }}
          repo-budget-usd: "5"   # optional hard cap for all reviews in this repo
```

Add `XAI_API_KEY` under *Settings → Secrets and variables → Actions*.

**Built to be cheap.** At list prices, a PR with ~5k tokens of diff and a
~1.5k-token review comes to roughly one cent. The actual cost is shown under
each review comment.

- Only the diff is sent, never the whole repo.
- Lockfiles, minified bundles, snapshots, generated code and binaries are dropped.
- Each file's diff is capped; if the total is still over `max-diff-chars`,
  the smallest changes are kept so one giant refactor cannot crowd out the rest.
- Defaults to `grok-4.20-0309-non-reasoning` (no reasoning tokens) with
  `max_output_tokens` set, and `store: false` so code is not kept server-side.
- If nothing reviewable is left, no API call is made.
- Paths the review cites are checked against the diff; unknown ones are flagged.

| Input | Default |
|---|---|
| `xai-api-key` | required |
| `model` | `grok-4.20-0309-non-reasoning` |
| `max-diff-chars` | `40000` |
| `max-output-tokens` | `1200` |
| `repo-budget-usd` | empty (no cap) |

### Hard spending caps

Automation should not be able to run up a bill, so both ways of calling Grok
have a dollar cap that stops API calls before it is crossed:

- **Action** (`repo-budget-usd`): each review comment keeps a hidden running
  total for its PR. Before calling Grok, the Action adds up those totals across
  every PR in the repo. If that sum plus the worst case for one review ($0.02)
  would exceed the cap, it skips the call and says so in the comment.
- **Local CLI** (`--local-budget-usd`, default `0.50`): before each API call the
  usage log is summed, with a worst-case reserve of $0.30 per `analyze` call and
  $0.02 per `review`. Over the cap, the command exits with code 3 and makes no call.

This repo runs with `repo-budget-usd: "3.5"` plus the $0.50 local default, so
this tool cannot spend more than $4 in total. (The Action reads past spend from
its own comments, so deleting a review comment also removes its cost from the
count. For a cap that covers everything, also set a limit in the xAI console.)

Run it locally against any two refs:

```bash
python -m grok_repo_analyzer review --base main --head my-branch            # prints the review
python -m grok_repo_analyzer review --base main --head my-branch --dry-run  # trimmed diff only, no API call
```

## Repository reports

### Quick start

```bash
export XAI_API_KEY=...            # PowerShell: $env:XAI_API_KEY="..."
python -m grok_repo_analyzer analyze https://github.com/pallets/itsdangerous
# -> reports/pallets-itsdangerous.md
```

Local directories work too:

```bash
python -m grok_repo_analyzer analyze ../some-project
```

See what would be sent, without calling the API:

```bash
python -m grok_repo_analyzer analyze https://github.com/pallets/itsdangerous --dry-run
```

## How it works

1. **Collect.** Shallow-clones the repo (or reads a local path), skips vendored
   and build directories (`node_modules`, `dist`, `.venv`, ...), binaries and
   files over 60 KB.
2. **Pack.** Puts the full file tree first, then file bodies in priority order
   (README and manifests, then source, then tests) until the character budget
   (`--budget`, default 200,000) is used up.
3. **Ask Grok.** Sends the packed repo to `POST /v1/responses` with a prompt that
   asks for a fixed report structure and forbids claims not backed by a file.
4. **Check paths.** Every file path the report cites in inline code is matched
   against the real file list. Paths that do not exist are listed under
   "Path check" at the end of the report, so hallucinated references stand out.
5. **Log usage.** Every call appends model, token counts and the cost reported by
   the API (`cost_in_usd_ticks`) to `usage/usage_log.jsonl`.

### Large repositories

With `--chunks N`, files are split into up to N parts of `--budget` characters
(first-fit, in priority order). Grok writes notes for each part, then a final
call merges the notes into one report: N+1 API calls in total.

```bash
python -m grok_repo_analyzer analyze https://github.com/psf/requests --chunks 3 --budget 80000
```

### Re-check an existing report (no API call)

```bash
python -m grok_repo_analyzer check reports/pallets-itsdangerous.md https://github.com/pallets/itsdangerous
# exit code 1 if any cited path is missing
```

### Turn suggested issues into drafts (no API call)

```bash
python -m grok_repo_analyzer issues reports/pallets-itsdangerous.md          # Markdown drafts
python -m grok_repo_analyzer issues reports/pallets-itsdangerous.md --json   # [{"title", "body"}, ...]
```

Each item under "Suggested first issues" becomes one draft with a title and a
body ready to paste into a new GitHub issue. If an item cites a path that the
report's Path check could not find, the draft says so at the top, so a
hallucinated file never reaches an issue tracker unnoticed. To file them with
the GitHub CLI:

```bash
python -m grok_repo_analyzer issues reports/pallets-itsdangerous.md --json \
  | jq -c '.[]' | while read -r i; do
      gh issue create -R pallets/itsdangerous \
        --title "$(jq -r .title <<<"$i")" --body "$(jq -r .body <<<"$i")"
    done
```

### Usage log

```bash
python -m grok_repo_analyzer usage
# {"calls": 3, "input_tokens": ..., "output_tokens": ..., "cost_usd": ...}
```

## Options

| Flag | Default | Meaning |
|---|---|---|
| `--model` | `grok-4.7` | Any text model ID from the xAI docs |
| `--budget` | `200000` | Max characters of file content per API call |
| `--chunks` | `1` | Split into up to N parts and merge (N+1 calls) |
| `--out` | `reports` | Where Markdown reports are written |
| `--dry-run` | off | List packed files, skip the API call |
| `--log` | `usage/usage_log.jsonl` | Usage log path (goes before the subcommand) |
| `--local-budget-usd` | `0.50` | Refuse API calls past this local spend (goes before the subcommand) |

## Tests

```bash
python -m unittest discover -s tests -v
```

## Roadmap

- `readme` command: draft a README for repos that lack one.
- Cache packed repos by commit SHA so re-runs only pay for new questions.
