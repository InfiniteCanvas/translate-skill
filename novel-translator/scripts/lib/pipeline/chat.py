"""The pipeline's model-call seam: one wrapper over llm.consensus.chat
that threads the chapter stem and the arbitration prompt name explicitly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lib.llm import consensus



def _chat(project_dir: Path, cfg: dict, job: str, prompt: str,
          json_schema: dict | None = None,
          max_tokens: int | None = None,
          chapter: str | None = None,
          arbitration: str | None = None) -> str:
    """llm.core.chat with per-project trace logging of the full exchange,
    fanned out over the job's provider blocks and merged by the consensus
    provider when there is more than one -- llm.consensus.chat owns the trace
    logging and the fan-out.

    `chapter` is the chapter's file stem (or None); it is threaded explicitly
    so the exchange lands in that chapter's tier-2 bucket. `arbitration`,
    when given, names the consensus_<arbitration>.md prompt that merges the
    candidates instead of consensus_<job>.md; it is passed on only when set,
    so every other call reaches llm.consensus.chat exactly as before."""
    extra: dict[str, Any] = {}
    if arbitration is not None:
        extra["arbitration"] = arbitration
    return consensus.chat(project_dir, cfg, job, prompt,
                          json_schema=json_schema, max_tokens=max_tokens,
                          chapter=chapter, **extra)
