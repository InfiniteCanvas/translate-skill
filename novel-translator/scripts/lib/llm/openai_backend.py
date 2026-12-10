"""OpenAI-protocol backend: the SDK client factory, auth suppression, usage
flattening and the chat.completions retry ladder.

Owns its own time and openai SDK bindings: the retry-policy and transport
suites swap them HERE, and only this module's ladder sleeps through them.
Shared helpers (auth/URL/cap, _oneline, the wire regexes, _CHAT_TIMEOUT) are
read through the core module object at call time; retry classification and
wait computation through the retry module object; model resolution through
the probe module object.
"""

import time
import uuid
from typing import Any

import openai

from lib.llm import core, errors, probe
from lib.llm import retry as retry_mod


def _openai_client(provider_cfg: dict):
    """The openai-protocol SDK client for one provider block. Tests patch
    this factory - it is the transport seam. max_retries=0 keeps OUR
    4-attempt ladder the single retry policy; openai 3.x refuses api_key=""
    at construction, so a no-key block gets a placeholder and suppresses the
    header per request."""
    api_key = core._resolved_api_key(provider_cfg)
    return openai.OpenAI(
        api_key=api_key or "unused",
        base_url=core._v1_url(str(provider_cfg["base_url"])),
        timeout=core._CHAT_TIMEOUT,
        max_retries=0,
    )


def _openai_auth_extra(api_key: str) -> dict:
    """extra_headers that suppress the Authorization header when the block
    carries no key: the auth layer yields nothing for an empty key, and the
    Omit sentinel marks the header explicitly omitted."""
    return {} if api_key else {"Authorization": openai.Omit()}


def _usage_dict(usage) -> dict | None:
    """The SDK's pydantic usage flattened to the OpenAI-shaped dict the
    trace-log counters consume (logs.logger._count requires a dict; the raw
    pydantic object would silently zero the token accounting AND break
    json.dumps). None-valued detail fields are dropped: the pydantic model
    declares more keys than the server sent, and a verbatim passthrough of
    the response -- today's contract -- carries only what arrived."""
    if usage is None:
        return None
    dump = (usage.model_dump(exclude_none=True)
            if hasattr(usage, "model_dump") else usage)
    return dump if isinstance(dump, dict) else None


def _chat_openai(provider_cfg: dict, prompt: str, json_schema: dict | None,
                 max_tokens: int | None, meta_hook, enforce_ceiling: bool,
                 retry: dict) -> str:
    raw_base = str(provider_cfg["base_url"])
    try:
        base_url = core._v1_url(raw_base)
        url = base_url + "/chat/completions"
        client = _openai_client(provider_cfg)
    except Exception as exc:
        raise errors.LLMError(f"request to {raw_base} failed: {exc}") from exc
    api_key = core._resolved_api_key(provider_cfg)
    no_auth = _openai_auth_extra(api_key)
    model = provider_cfg.get("model") or probe.resolve_model(
        base_url, headers=core.auth_headers(provider_cfg), protocol=core._OPENAI_PROTOCOL)
    body_extra: dict[str, Any] = {}
    if provider_cfg.get("thinking") is not None:
        body_extra["chat_template_kwargs"] = {"enable_thinking": bool(provider_cfg["thinking"])}
    if provider_cfg.get("top_k") is not None:
        body_extra["top_k"] = int(provider_cfg["top_k"])
    if provider_cfg.get("repetition_penalty") is not None:
        body_extra["repetition_penalty"] = float(provider_cfg["repetition_penalty"])
    extra = provider_cfg.get("extra_body")
    if extra is not None:
        if not isinstance(extra, dict):
            raise errors.LLMError("providers.<job>.extra_body must be a JSON object")
        body_extra.update(extra)
    if json_schema is not None:
        body_extra["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "response", "schema": json_schema},
        }
    temperature = provider_cfg.get("temperature", 0.2)
    cap = core._resolve_cap(provider_cfg, max_tokens, enforce_ceiling)

    call_id = uuid.uuid4().hex[:12]

    def _request_meta() -> dict[str, Any]:
        params: dict[str, Any] = {
            "temperature": body_extra.get("temperature", temperature),
            "max_tokens": body_extra.get("max_tokens", cap),
        }
        top_p = body_extra.get("top_p")
        if top_p is None and provider_cfg.get("top_p") is not None:
            top_p = float(provider_cfg["top_p"])
        if top_p is not None:
            params["top_p"] = top_p
        for key in ("top_k", "repetition_penalty", "chat_template_kwargs"):
            if key in body_extra:
                params[key] = body_extra[key]
        if isinstance(extra, dict) and extra:
            params["extra_body"] = extra
        return {
            "event": "llm_request",
            "call_id": call_id,
            "url": url,
            "model": model,
            "params": params,
            "guided_json": "response_format" in body_extra,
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
        """One line per in-call retry, BEFORE the retry goes out: the ladder
        must be visible in the trace and on stdout, not inferred from a
        doubled request line (or from nothing at all). `backoff_s` is the
        wait actually about to be slept (jittered / hint-raised), and
        retry_after_s records the provider's own hint when one drove it."""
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
                "temperature": temperature,
                "max_tokens": cap,
            }
            if provider_cfg.get("top_p") is not None:
                kwargs["top_p"] = float(provider_cfg["top_p"])
            if body_extra:
                kwargs["extra_body"] = dict(body_extra)
            if no_auth:
                kwargs["extra_headers"] = no_auth
            attempts += 1
            completion = client.chat.completions.create(**kwargs)
        except openai.APIConnectionError as exc:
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
        except openai.APIStatusError as exc:
            fatal = retry_mod._status_fatal_code(exc)
            if fatal is not None:
                err = (f"HTTP {exc.status_code} from {url}: provider code {fatal} "
                       f"(irrecoverable - retrying cannot help): {retry_mod._error_text(exc)[:400]}")
                if meta_hook:
                    meta_hook(_response_meta(elapsed=time.monotonic() - started,
                                             error=err))
                raise errors.LLMFatal(err)

            retryable_400 = False
            if exc.status_code == 400 and "response_format" in body_extra:
                if core._GUIDED_UNSUPPORTED_RE.search(retry_mod._error_text(exc)):
                    body_extra.pop("response_format")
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
            choices = getattr(completion, "choices", None)
            if isinstance(completion, str) or not choices:
                payload_error = getattr(completion, "error", None)
                if isinstance(payload_error, dict):
                    fatal = retry_mod._fatal_code({"error": payload_error})
                    if fatal in retry_mod.ZAI_FATAL_CODES:
                        err = (f"HTTP 200 from {url}: provider code {fatal} "
                               f"(irrecoverable - retrying cannot help): "
                               f"{str(completion)[:400]}")
                        if meta_hook:
                            meta_hook(_response_meta(elapsed=time.monotonic() - started,
                                                     error=err))
                        raise errors.LLMFatal(err)
                err = f"unexpected response payload from {url}: {str(completion)[:400]}"
                if meta_hook:
                    meta_hook(_response_meta(elapsed=time.monotonic() - started, error=err))
                raise errors.LLMError(err)
            choice = choices[0]
            message = getattr(choice, "message", None)
            content = getattr(message, "content", None)
            if isinstance(content, str):
                content = core._THINK_BLOCK_RE.sub("", content, count=1)
            if not isinstance(content, str) or not content.strip():
                reasoning = getattr(message, "reasoning_content", None)
                hint = (" (reasoning_content present - the budget went to thinking: lower "
                        "providers.<job>.extra_body.reasoning_effort for a hosted reasoning "
                        "model, or set providers.<job>.thinking=false for a local sglang "
                        "server)") if reasoning else ""
                err = f"empty completion content from {url}{hint}"
                if meta_hook:
                    meta_hook(_response_meta(
                        response=content if isinstance(content, str) else None,
                        finish_reason=getattr(choice, "finish_reason", None),
                        usage=_usage_dict(getattr(completion, "usage", None)),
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
                finish_reason=getattr(choice, "finish_reason", None),
                usage=_usage_dict(getattr(completion, "usage", None)),
                elapsed=time.monotonic() - started,
            ))
        return content.strip()
