"""Helpers verified identical across the logs domain's writers.

Only exact duplicates live here. The JSONL readers stay domain-local:
logs.dashboard.collect._rows reads with errors="replace",
logs.report._read_jsonl is strict, and commands.logs._log_jsonl returns a list
rather than an iterator, so no pair matches in both tolerance and return
type. The HTML escapers differ too (dashboard quote=True, report
quote=False) and stay with their domains.
"""

from __future__ import annotations

from typing import Any


def _usage_tokens(usage: Any) -> tuple[int, int]:
    """(prompt, completion) token counts. A missing or malformed usage
    contributes zeros -- the table must never invent numbers. Shared by the
    dashboard and report.md so the two can never disagree about one call."""
    if not isinstance(usage, dict):
        return 0, 0
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    return (prompt if isinstance(prompt, int) else 0,
            completion if isinstance(completion, int) else 0)
