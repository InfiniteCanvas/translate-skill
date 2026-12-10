"""Anthropic-protocol backend: the SDK client factory, auth suppression,
usage normalization and the native Messages API retry ladder.

Owns its own time and anthropic SDK bindings: the install-anthropic and
transport suites swap them HERE, and only this module's ladder sleeps
through them. Shared helpers (auth/URL/cap, _oneline, the wire regexes,
_CHAT_TIMEOUT) are read through the core module object at call time; retry
classification and wait computation through the retry module object; model
resolution through the probe module object; the OpenAI-shaped usage
flattening through the openai_backend module object.
"""

import time
import uuid
from typing import Any

import anthropic

from lib.llm import core, errors, openai_backend, probe
from lib.llm import retry as retry_mod


def _anthropic_client(provider_cfg: dict):
    """The anthropic-protocol SDK client for one provider block. base_url is
    the bare origin verbatim (the SDK appends /v1/messages); core._v1_url is
    NOT applied. max_retries=0 keeps OUR ladder the single retry policy."""
    api_key = core._resolved_api_key(provider_cfg)
    return anthropic.Anthropic(
        api_key=api_key or "",
        base_url=str(provider_cfg["base_url"]).rstrip("/"),
        timeout=core._CHAT_TIMEOUT,
        max_retries=0,
    )


def _anthropic_auth_extra(api_key: str) -> dict:
    """extra_headers that suppress the Authorization header when the block
    carries no key: anthropic turns an empty api_key into an empty
    "Authorization: Bearer" header, which a no-auth endpoint must not see."""
    return {} if api_key else {"Authorization": anthropic.Omit()}


def _anthropic_meta_usage(message) -> dict | None:
    usage = openai_backend._usage_dict(getattr(message, "usage", None))
    return _normalize_anthropic_usage(usage) if usage else None


def _normalize_anthropic_usage(usage: dict) -> dict:
    """input_tokens/output_tokens -> the OpenAI-shaped keys the trace
    counters read; raw anthropic extras (cache tokens) pass through as-is."""
    out = {k: v for k, v in usage.items()
           if k not in ("input_tokens", "output_tokens", "total_tokens")}
    prompt = usage.get("input_tokens")
    completion = usage.get("output_tokens")
    out["prompt_tokens"] = prompt
    out["completion_tokens"] = completion
    out["total_tokens"] = (prompt or 0) + (completion or 0)
    return out


def _chat_anthropic(provider_cfg: dict, prompt: str, json_schema: dict | None,
                    max_tokens: int | None, meta_hook, enforce_ceiling: bool,
                    retry: dict) -> str:
    raw_base = str(provider_cfg["base_url"])
    try:
        base = raw_base.rstrip("/")
        url = base + "/v1/messages"
        client = _anthropic_client(provider_cfg)
    except Exception as exc:
        raise errors.LLMError(f"request to {raw_base} failed: {exc}") from exc
    api_key = core._resolved_api_key(provider_cfg)
    no_auth = _anthropic_auth_extra(api_key)
    model = provider_cfg.get("model") or probe.resolve_model(
        base, headers=core.auth_headers(provider_cfg), protocol=core._ANTHROPIC_PROTOCOL)
    extra: dict[str, Any] = {}
    if provider_cfg.get("temperature") is not None:
        extra["temperature"] = float(provider_cfg["temperature"])
    if provider_cfg.get("top_p") is not None:
        extra["top_p"] = float(provider_cfg["top_p"])
    if provider_cfg.get("top_k") is not None:
        extra["top_k"] = int(provider_cfg["top_k"])
    user_extra = provider_cfg.get("extra_body")
    if user_extra is not None:
        if not isinstance(user_extra, dict):
            raise errors.LLMError("providers.<job>.extra_body must be a JSON object")
        extra.update(user_extra)
    armed = json_schema is not None
    cap = core._resolve_cap(provider_cfg, max_tokens, enforce_ceiling)

    call_id = uuid.uuid4().hex[:12]

    def _request_meta() -> dict[str, Any]:
        params: dict[str, Any] = {"max_tokens": extra.get("max_tokens", cap)}
        for key in ("temperature", "top_p", "top_k"):
            if key in extra:
                params[key] = extra[key]
        if isinstance(user_extra, dict) and user_extra:
            params["extra_body"] = user_extra
        return {
            "event": "llm_request",
            "call_id": call_id,
            "url": url,
            "model": model,
            "params": params,
            "guided_json": armed,
            "prompt": prompt,
        }

    def _response_meta(response: str | None = None, finish_reason: object = None,
                       usage: object = None, elapsed: float = 0.0,
                       error: str | None = None) -> dict[str, Any]:
        return {
            "event": "llm_response",
            "call_id": call_id,
            "url": url,
            "model": model,
            "response": response,
            "finish_reason": finish_reason,
            "usage": usage,
            "elapsed_s": round(elapsed, 2),
            "error": error,
        }

    def _retry_meta(attempt: int, kind: str, error: str,
                    backoff_s: float | None,
                    retry_after_s: float | None = None) -> dict[str, Any]:
        """One line per in-call retry, BEFORE the retry goes out (see the
        openai path for the full rationale -- the ladder must be visible,
        not inferred from a doubled request line or nothing at all)."""
        meta = {
            "event": "llm_retry",
            "call_id": call_id,
            "url": url,
            "model": model,
            "attempt": attempt,
            "kind": kind,
            "error": error,
            "backoff_s": backoff_s,
        }
        if retry_after_s is not None:
            meta["retry_after_s"] = retry_after_s
        return meta

    max_attempts = int(retry.get("max_attempts") or 4)
    max_wait = float(retry.get("max_wait_seconds") or 0.0)
    respect_hint = bool(retry.get("respect_retry_after", True))

    if meta_hook:
        meta_hook(_request_meta())
    started = time.monotonic()
    failures = 0
    attempts = 0
    while True:
        try:
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": cap,
            }
            if extra:
                kwargs["extra_body"] = dict(extra)
            if armed:
                kwargs["output_config"] = {"format": {"type": "json_schema",
                                                      "schema": json_schema}}
            if no_auth:
                kwargs["extra_headers"] = no_auth
            attempts += 1
            message = client.messages.create(**kwargs)
        except anthropic.APIConnectionError as exc:
            failures += 1
            if failures >= max_attempts:
                err = f"request to {url} failed after {failures} attempts: {exc}"
                if meta_hook:
                    meta_hook(_response_meta(elapsed=time.monotonic() - started, error=err))
                raise errors.LLMExhausted(err) from exc
            wait = retry_mod._wait_seconds(retry, failures, None)
            if meta_hook:
                meta_hook(_retry_meta(attempts, "connection",
                                      f"connection error: {core._oneline(exc)}", wait))
            time.sleep(wait)
            continue
        except anthropic.APIStatusError as exc:
            retryable_400 = False
            if exc.status_code == 400 and armed:
                if core._GUIDED_UNSUPPORTED_RE.search(retry_mod._error_text(exc)):
                    armed = False
                    if meta_hook:
                        meta_hook(_retry_meta(
                            attempts, "guided_fallback",
                            f"HTTP 400: {core._oneline(retry_mod._error_text(exc))}", None))
                        meta_hook(_request_meta())
                    continue
                retryable_400 = True

            rate_limited = exc.status_code == 429 or exc.status_code >= 500
            hint, reset_at = (retry_mod._retry_after_seconds(exc) if rate_limited
                              else (None, None))
            if (hint is not None and respect_hint and max_wait > 0
                    and hint > max_wait):
                err = (f"HTTP {exc.status_code} from {url}: provider rate limit "
                       f"resets in {int(hint)}s ({reset_at}) - beyond the "
                       f"{int(max_wait)}s in-run wait cap; retry_after_s={int(hint)}")
                if meta_hook:
                    meta_hook(_response_meta(elapsed=time.monotonic() - started,
                                             error=err))
                raise errors.LLMExhausted(err, retry_after_s=hint, reset_at=reset_at)

            if retryable_400 or rate_limited:
                failures += 1
                if failures >= max_attempts:
                    err = (f"HTTP {exc.status_code} from {url} after {failures} "
                           f"attempts: {retry_mod._error_text(exc)[:400]}")
                    if hint is not None:
                        err += f" (retry_after_s={int(hint)})"
                    if meta_hook:
                        meta_hook(_response_meta(elapsed=time.monotonic() - started,
                                                 error=err))
                    if retryable_400:
                        raise errors.LLMError(err)
                    raise errors.LLMExhausted(err, retry_after_s=hint, reset_at=reset_at)
                wait = retry_mod._wait_seconds(retry, failures, hint)
                if meta_hook:
                    meta_hook(_retry_meta(
                        attempts, "status",
                        f"HTTP {exc.status_code}: {core._oneline(retry_mod._error_text(exc))}",
                        wait, retry_after_s=hint))
                time.sleep(wait)
                continue

            err = f"HTTP {exc.status_code} from {url}: {retry_mod._error_text(exc)[:400]}"
            if meta_hook:
                meta_hook(_response_meta(elapsed=time.monotonic() - started, error=err))
            raise errors.LLMError(err)

        except Exception as exc:
            err = f"request to {url} failed: {exc}"
            if meta_hook:
                meta_hook(_response_meta(elapsed=time.monotonic() - started, error=err))
            raise errors.LLMError(err) from exc

        try:
            blocks = getattr(message, "content", None)
            if isinstance(message, str) or blocks is None:
                err = f"unexpected response payload from {url}: {str(message)[:400]}"
                if meta_hook:
                    meta_hook(_response_meta(elapsed=time.monotonic() - started, error=err))
                raise errors.LLMError(err)
            content = "".join(
                block.text for block in blocks
                if getattr(block, "type", None) == "text"
                and isinstance(getattr(block, "text", None), str))
            content = core._THINK_BLOCK_RE.sub("", content, count=1)
            if not content.strip():
                budgeted = any(getattr(block, "type", None) == "thinking" for block in blocks)
                hint = (" (the budget went to thinking: raise providers.<job>.extra_body."
                        "thinking.budget_tokens or max_tokens)") if budgeted else ""
                err = f"empty completion content from {url}{hint}"
                if meta_hook:
                    meta_hook(_response_meta(
                        response=None,
                        finish_reason=getattr(message, "stop_reason", None),
                        usage=_anthropic_meta_usage(message),
                        elapsed=time.monotonic() - started,
                        error=err,
                    ))
                raise errors.LLMError(err)
        except (TypeError, KeyError, IndexError, AttributeError) as exc:
            err = f"unexpected response payload from {url}: {exc}"
            if meta_hook:
                meta_hook(_response_meta(elapsed=time.monotonic() - started, error=err))
            raise errors.LLMError(err) from exc

        if meta_hook:
            meta_hook(_response_meta(
                response=content,
                finish_reason=getattr(message, "stop_reason", None),
                usage=_anthropic_meta_usage(message),
                elapsed=time.monotonic() - started,
            ))
        return content.strip()
