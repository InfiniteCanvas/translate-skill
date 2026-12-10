"""Shared exception base for the pipeline's fatal channel.

`PipelineError` lives here, not in the pipeline package, so the llm package
can build on it without an import cycle: the pipeline package imports `lib.llm`
(pipeline.chat wraps every provider call), so the llm modules resolve pipeline
names function-locally rather than at module level.

The reason it is a separate leaf module at all is one property. The pipeline's
stage guards are all written as

    except PipelineError:
        raise
    except Exception as exc:
        ... degrade, retry, or skip ...

so `PipelineError` already means "this is fatal, do not absorb me" at every
stage boundary. `llm.errors.LLMFatal` (permanent provider refusal) and
`llm.errors.LLMExhausted` (provider unavailable after the retry ladder, resumable)
both inherit from BOTH `LLMError` and `PipelineError`, which routes them
through all six of those guards with no edits to any of them — see
`llm.errors.LLMFatal` / `llm.errors.LLMExhausted`.
"""

from __future__ import annotations


class PipelineError(Exception):
    """Fatal pipeline error (bad spec, missing template, unfilled placeholder).

    Also the base of `llm.errors.LLMFatal` and `llm.errors.LLMExhausted`, so anything that
    must never be absorbed by a stage's broad handler inherits it and passes
    through untouched.
    """