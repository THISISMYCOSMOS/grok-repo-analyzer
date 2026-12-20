"""Minimal client for the xAI Grok Responses API (stdlib only)."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

API_URL = "https://api.x.ai/v1/responses"
DEFAULT_MODEL = "grok-4.7"
TICKS_PER_USD = 10_000_000_000


class GrokError(RuntimeError):
    pass


class UsageLogError(ValueError):
    pass


@dataclass
class GrokResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    response_id: str | None


def extract_text(data: dict) -> str:
    """Join every output_text block from a Responses API payload."""
    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    chunks: list[str] = []
    for item in data.get("output", []) or []:
        if item.get("type") != "message":
            continue
        for block in item.get("content", []) or []:
            if block.get("type") in ("output_text", "text") and block.get("text"):
                chunks.append(block["text"])
    return "\n".join(chunks)


def extract_usage(data: dict) -> tuple[int, int, float | None]:
    usage = data.get("usage") or {}
    inp = usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0
    out = usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0
    cost = None
    if usage.get("cost_in_usd_ticks") is not None:
        cost = usage["cost_in_usd_ticks"] / TICKS_PER_USD
    elif usage.get("cost_in_nano_usd") is not None:
        cost = usage["cost_in_nano_usd"] / 1_000_000_000
    return int(inp), int(out), cost


def ask(system: str, user: str, model: str = DEFAULT_MODEL, timeout: int = 300,
        max_output_tokens: int | None = None, store: bool | None = None) -> GrokResult:
    key = os.environ.get("XAI_API_KEY")
    if not key:
        raise GrokError("XAI_API_KEY is not set")
    payload = {
        "model": model,
        "input": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if max_output_tokens is not None:
        payload["max_output_tokens"] = max_output_tokens
    if store is not None:
        payload["store"] = store
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:500]
        raise GrokError(f"HTTP {e.code}: {detail}") from e

    inp, out, cost = extract_usage(data)
    return GrokResult(
        text=extract_text(data),
        model=data.get("model", model),
        input_tokens=inp,
        output_tokens=out,
        cost_usd=cost,
        response_id=data.get("id"),
    )


def log_usage(result: GrokResult, task: str, target: str, log_path: Path) -> None:
    """Append one line per API call so total spend can be audited later."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "task": task,
        "target": target,
        "model": result.model,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cost_usd": result.cost_usd,
        "response_id": result.response_id,
    }
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def summarize_log(log_path: Path) -> dict:
    calls = inp = out = 0
    cost = 0.0
    if log_path.exists():
        for n, line in enumerate(log_path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                # Skipping it would undercount spend and loosen the budget cap.
                raise UsageLogError(
                    f"{log_path}:{n} is not valid JSON (an interrupted write?); "
                    "fix or delete that line, then run again"
                ) from None
            calls += 1
            inp += e.get("input_tokens", 0)
            out += e.get("output_tokens", 0)
            cost += e.get("cost_usd") or 0.0
    return {"calls": calls, "input_tokens": inp, "output_tokens": out, "cost_usd": round(cost, 4)}
