"""Chat dispatch over the provider block's wire protocol, plus the shared
cap/auth/URL helpers and wire constants both backends read.

chat() validates the protocol, resolves the retry policy (the caller's dict,
else retry._DEFAULT_RETRY looked up through the retry module object at CALL
time so a test swap takes effect), and dispatches to
openai_backend._chat_openai / anthropic_backend._chat_anthropic through those
module objects. Each backend owns its own time and SDK bindings.

_CHAT_TIMEOUT, _THINK_BLOCK_RE and _GUIDED_UNSUPPORTED_RE are shared by both
backends and live here once; the backends read them through this module
object at call time. _oneline is domain-local: it caps any object's text at
200 characters for stdout progress lines, unlike characters._oneline, which
maps non-strings to "" and does not cap.
"""

import os
import re
from typing import Callable
from urllib.parse import urlparse

from lib import config
from lib.llm import anthropic_backend, errors, openai_backend
from lib.llm import retry as retry_mod

_CHAT_TIMEOUT = 600

_OPENAI_PROTOCOL = "openai"
_ANTHROPIC_PROTOCOL = "anthropic"

_THINK_BLOCK_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)
_GUIDED_UNSUPPORTED_RE = re.compile(
    r"response_format|json_schema|guided json|x-guided|output_config|output_format", re.IGNORECASE)


def _oneline(text: object, limit: int = 200) -> str:
    """Error text flattened to one line and capped, for stdout progress
    lines -- a provider error body can be multi-line JSON, and the retry
    ladder's stdout notice must stay one line. The JSONL trace keeps the
    exception's full text where one is raised."""
    return " ".join(str(text).split())[:limit]


def _v1_url(base_url: str) -> str:
    """Normalize a base URL for OpenAI-compatible routing.

    A bare origin (no path, e.g. http://host:8888) gets /v1 appended;
    anything with a real path is trusted as-is - hosted providers version
    their routes differently (https://api.z.ai/api/paas/v4, an explicit
    .../v1, ...) and must not gain a /v1."""
    base = base_url.rstrip("/")
    parsed = urlparse(base)
    if not parsed.path or parsed.path == "/":
        return base + "/v1"
    return base


def _resolved_api_key(provider_cfg: dict) -> str:
    """The block's key: "api_key" directly, or "api_key_env" naming an
    environment variable (preferred - keeps keys out of config.json). Empty
    when the provider block carries neither."""
    api_key = provider_cfg.get("api_key")
    if not api_key and provider_cfg.get("api_key_env"):
        api_key = os.environ.get(str(provider_cfg["api_key_env"]))
    return api_key or ""


def auth_headers(provider_cfg: dict) -> dict | None:
    """Authorization header for hosted providers (see _resolved_api_key).
    None when the provider block carries no key - the request then goes out
    with no auth header at all (both SDKs suppress it via
    openai_backend._openai_auth_extra / anthropic_backend._anthropic_auth_extra)."""
    api_key = _resolved_api_key(provider_cfg)
    return {"Authorization": f"Bearer {api_key}"} if api_key else None


def _bearer_key(headers: dict | None) -> str:
    """The key inside an auth_headers() dict, or empty when there is none."""
    auth = (headers or {}).get("Authorization") or ""
    return auth[len("Bearer "):] if auth.startswith("Bearer ") else ""


def _resolve_cap(provider_cfg: dict, max_tokens: int | None,
                 enforce_ceiling: bool) -> int:
    """The output cap this request actually sends.

    Two independent clamps, in this order:

    1. A caller-supplied `max_tokens` is a CEILING, not an instruction: it may
       lower a block's own cap but never raise it. `enforce_ceiling=False` is
       the deliberate opt-out, used only by the consensus synthesis
       (llm.consensus.chat), which must be able to exceed its own block's cap to
       merge full-size candidates -- llm.consensus.chat computes
       max(task cap, block cap) on purpose.

    2. `max_tokens_limit`, when the block declares one, is a HARD ceiling: the
       provider's own rejection threshold, not a budget. It binds EVERY call,
       including that synthesis. This is the difference between "how much this
       block wants" and "how much the server will accept", which a single
       max_tokens cannot express -- without it, a consensus block set to its
       provider's real limit (say 131072) under a 256000 task cap was sent
       256000 and came back HTTP 400, degrading the merge away.

    See config.block_cap for why the two keys are separate.

    Provider `max_tokens` is NOT schema-validated (references/file-formats.md:
    provider sampling knobs are read per request and not validated), so it can
    arrive as null or a non-int -- and neither is max_tokens_limit.
    `or DEFAULT_MAX_TOKENS` is the repo-wide idiom (config.block_cap,
    llm.consensus.chat) and keeps null/0 meaning "unset", exactly as the previous
    `max_tokens or provider_cfg.get(...)` did.
    """
    block_max = config.block_cap(provider_cfg)
    if not max_tokens:
        cap = block_max
    elif enforce_ceiling:
        cap = min(int(max_tokens), block_max)
    else:
        cap = int(max_tokens)
    limit = provider_cfg.get("max_tokens_limit")
    return min(cap, int(limit)) if limit else cap


def chat(provider_cfg: dict, prompt: str, json_schema: dict | None = None,
         max_tokens: int | None = None,
         meta_hook: Callable[[dict], None] | None = None,
         enforce_ceiling: bool = True,
         retry: dict | None = None) -> str:
    """One chat completion over the provider block's protocol; returns the
    reply text (openai protocol: choices[0].message.content.strip();
    anthropic: the joined `type: "text"` content blocks, stripped).

    The `protocol` field selects the SDK: "openai" (the default when absent)
    speaks chat.completions; "anthropic" speaks the native Messages API,
    guided by output_config.format. `temperature`/`top_p`/`top_k` ride
    extra_body on the anthropic path (null-valued knobs are omitted there --
    a null temperature would 400 -- while the openai path sends them even
    null for wire parity); `repetition_penalty` and `thinking` are
    openai-protocol knobs (sglang) and are ignored on anthropic blocks,
    whose native thinking is reachable through extra_body.

    Auth for hosted providers: the provider block may carry "api_key"
    directly or "api_key_env" naming an environment variable (preferred -
    keeps keys out of config.json). The header is never included in
    trace-log metadata.

    Retries per `retry` (config.retry_policy(): total attempts, backoff
    schedule, jitter, and the longest honored provider hint). On connection
    errors, HTTP >= 500 and 429 every retry honors `Retry-After` /
    `X-RateLimit-Reset` when present (waiting at least the provider's hint, up
    to `max_wait_seconds`); a hint beyond that cap aborts immediately with
    LLMExhausted instead of sleeping for hours. A 400 received while the guided
    schema is set whose error text does not blame guided JSON is retried as a
    content failure and ends as a plain LLMError when exhausted (it is not
    resumable). A 400 whose text names the mechanism (response_format,
    json_schema, "guided json", x-guided, output_config, output_format)
    triggers one immediate retry WITHOUT the schema (the server may not support
    guided JSON). Other 4xx raise LLMError with the status code and the first
    400 chars of the response text. On the openai protocol, a body carrying a
    ZAI_FATAL_CODES member raises LLMFatal on the FIRST response, checked
    before the guided fallback. Exhausting the ladder on a retryable failure
    raises LLMExhausted (resumable, exit 4); exhausting it on a content 400
    raises plain LLMError. Every retry announces itself through meta_hook
    BEFORE the retry goes out, so the ladder is visible in the trace and on
    stdout instead of reading as a doubled or silently repeated call.

    meta_hook, when given, is invoked with call metadata for trace logs:
    once with the request (url, model, params, full prompt) BEFORE the call,
    once with the response (raw content, finish_reason, usage, elapsed,
    error) after it completes or exhausts retries, and once before EVERY
    in-call retry with an "llm_retry" meta (kind: "connection" / "status" /
    "guided_fallback"; the ordinal of the wire attempt that just failed --
    the guided fallback's extra send counts; a one-line error; and
    backoff_s, None for the immediate guided fallback). Every meta carries
    the same call_id and an "event" field ("llm_request" / "llm_retry" /
    "llm_response") so they pair up as the JSONL record of one call -- a
    call that hits the 400 fallback (retry without the guided schema) adds
    one extra "llm_request" line for the retried request, alongside its
    "llm_retry" line.

    `max_tokens` is the caller's ceiling and is clamped DOWN to the block's
    own cap (see _resolve_cap); it can never raise a block above its declared
    limit. `enforce_ceiling=False` disables that clamp and exists for the
    consensus synthesis only -- and never disables a block's
    `max_tokens_limit`, which is a provider limit rather than a budget.
    """
    protocol = provider_cfg.get("protocol", _OPENAI_PROTOCOL)
    if protocol not in (_OPENAI_PROTOCOL, _ANTHROPIC_PROTOCOL):
        base = str(provider_cfg.get("base_url", ""))
        raise errors.LLMError(
            f'provider block {base}: protocol must be "openai" or "anthropic" (got {protocol!r})')
    policy = retry if isinstance(retry, dict) else retry_mod._DEFAULT_RETRY
    if protocol == _OPENAI_PROTOCOL:
        return openai_backend._chat_openai(provider_cfg, prompt, json_schema, max_tokens,
                                           meta_hook, enforce_ceiling, policy)
    return anthropic_backend._chat_anthropic(provider_cfg, prompt, json_schema, max_tokens,
                                             meta_hook, enforce_ceiling, policy)
