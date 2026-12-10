"""LLM failure classes: the provider side of the pipeline's fatal channel.

LLMError is an ordinary provider failure; LLMFatal (permanent refusal) and
LLMExhausted (resumable exhaustion) additionally inherit lib.errors'
PipelineError so no stage guard can absorb them. _PipelineError is an alias
of that very class object, preserving the identity pipeline code and the
fatal-channel tests assert.
"""

from lib.errors import PipelineError as _PipelineError


class LLMError(Exception):
    """Connection, HTTP, or response-shape failure talking to the LLM server."""


class LLMFatal(LLMError, _PipelineError):
    """A provider failure the pipeline must NOT absorb, ever.

    Two things make it fatal rather than merely failed:

    * `PipelineError` in the bases. Every stage guard in the pipeline package is
      written as `except PipelineError: raise` immediately before its broad
      `except Exception`, so this rides the codebase's existing fatal channel
      through all of them with no edits to any of them. It is the ONLY safe way
      to make a provider failure terminal from here: a plain LLMError is caught
      by the first broad handler it meets (retry feedback, "notes are
      optional", "one bad batch must not kill the review") and dies quietly
      several layers below `main()`.
    * `LLMError` in the bases, so every existing `except llm.errors.LLMError`
      and every `isinstance` check keeps working unchanged.

    Raised when the provider says the request itself is wrong (a
    ZAI_FATAL_CODES member): no retry, no degrade, no chapter. Retrying these
    spends real wall-clock and produces the same refusal every time.
    """


class LLMExhausted(LLMError, _PipelineError):
    """The provider stayed unavailable after the full retry ladder: resumable.

    Deliberately a SIBLING of LLMFatal, not a subclass. Both ride the
    `PipelineError` channel so no stage can absorb them, but they mean opposite
    things to the caller:

    * LLMFatal: the provider refused this request; retrying anything is
      pointless and must stop the run permanently.
    * LLMExhausted: rate limits (429), server errors (5xx) or connection
      failures outlasted the ladder. The request itself is fine; the work can
      continue later from the saved state. `main()` maps it to exit 4 so the
      orchestrator can schedule a resume instead of treating it as a permanent
      provider failure (exit 3).

    `retry_after_s` / `reset_at` carry the provider's own hint when one was
    present, so the terminal message (and the orchestrator's parser) can
    schedule the resume for the right moment instead of guessing.
    """

    def __init__(self, message: str, retry_after_s: float | None = None,
                 reset_at: str | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s
        self.reset_at = reset_at
