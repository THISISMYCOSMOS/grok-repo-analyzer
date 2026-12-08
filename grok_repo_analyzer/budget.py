"""Hard spending caps, so automation cannot run past a fixed dollar amount.

Two pools are capped separately:
- Repo pool (GitHub Action): every review comment carries a hidden running total
  for its PR; the sum over all review comments in the repo is the repo's spend.
- Local pool (CLI on your machine): the sum of the local usage log.

A call is refused when spend + a worst-case reserve for that call would exceed
the cap, so the cap is never crossed even by the call that hits it.
"""

from __future__ import annotations

import re

# Worst case for one call at default caps, rounded up:
# review: 40k chars (~10k tokens) in + 1,200 tokens out on the cheapest tier.
REVIEW_RESERVE_USD = 0.02
# analyze: 200k chars (~50k tokens) in + long output on grok-4.7.
ANALYZE_RESERVE_USD = 0.30

_TOTAL = re.compile(r"<!-- grok-cost-total: ([0-9]+(?:\.[0-9]+)?) -->")
_SUB_COST = re.compile(r"\$([0-9]+\.[0-9]+)</sub>")


class BudgetExceeded(RuntimeError):
    pass


def comment_cost(body: str) -> float:
    """Total spend recorded in a review comment (older comments: the visible cost)."""
    m = _TOTAL.search(body or "")
    if m:
        return float(m.group(1))
    m = _SUB_COST.search(body or "")
    return float(m.group(1)) if m else 0.0


def with_total(body: str, total: float) -> str:
    body = _TOTAL.sub("", body).rstrip("\n")
    return f"{body}\n<!-- grok-cost-total: {total:.6f} -->\n"


def check(spent: float, reserve: float, cap: float | None, pool: str) -> None:
    if cap is None:
        return
    if spent + reserve > cap:
        raise BudgetExceeded(
            f"{pool} budget reached: ${spent:.4f} spent of ${cap:.2f} "
            f"(next call may cost up to ${reserve:.2f}); no API call was made"
        )
