# grok-repo-analyzer

Point it at a GitHub repository and Grok writes an onboarding report: what the
project does, how it is put together, the tech stack, concrete risks (with file
paths), and a few starter issues for new contributors.

Built on the [xAI Grok API](https://docs.grok.com) Responses endpoint. No
dependencies beyond the Python standard library and `git`.

## Quick start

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
4. **Log usage.** Every call appends model, token counts and the cost reported by
   the API (`cost_in_usd_ticks`) to `usage/usage_log.jsonl`.

```bash
python -m grok_repo_analyzer usage
# {"calls": 3, "input_tokens": ..., "output_tokens": ..., "cost_usd": ...}
```

## Options

| Flag | Default | Meaning |
|---|---|---|
| `--model` | `grok-4.7` | Any text model ID from the xAI docs |
| `--budget` | `200000` | Max characters of repo content in the prompt |
| `--out` | `reports` | Where Markdown reports are written |
| `--dry-run` | off | List packed files, skip the API call |
| `--log` | `usage/usage_log.jsonl` | Usage log path (goes before the subcommand) |

## Tests

```bash
python -m unittest discover -s tests -v
```

## Roadmap

- `issues` command: turn the "Suggested first issues" section into ready-to-file
  GitHub issue drafts.
- `readme` command: draft a README for repos that lack one.
- Cache packed repos by commit SHA so re-runs only pay for new questions.
