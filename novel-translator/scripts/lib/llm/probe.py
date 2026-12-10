"""Model resolution and connectivity probing.

_MODEL_CACHE lives here beside resolve_model, its only reader and writer:
the endpoint's first model id, cached per (normalized base, auth, protocol).
The SDK exception classes are read through the backend module objects
(openai_backend.openai / anthropic_backend.anthropic) so a transport-suite
SDK swap covers this module too; probe keeps no SDK binding of its own.

resolve_model's protocol default is the literal "openai" -- the value of
core._OPENAI_PROTOCOL -- spelled out so no cross-module attribute is read
at import time (the package's modules import each other circularly and
only resolve attributes at call time).
"""

from typing import Any

from lib.llm import anthropic_backend, core, errors, openai_backend, retry

_MODELS_TIMEOUT = 30

_MODEL_CACHE: dict[tuple[str, str | None, str], str] = {}


def resolve_model(base_url: str, headers: dict | None = None,
                  protocol: str = "openai") -> str:
    """Return the endpoint's first model id (cached per base_url + auth +
    protocol in a module dict), listing models through the protocol's SDK
    client. Raises LLMError on connection failure or an unexpected payload."""
    try:
        if protocol == core._OPENAI_PROTOCOL:
            base = core._v1_url(base_url)
        elif protocol == core._ANTHROPIC_PROTOCOL:
            base = base_url.rstrip("/")
        else:
            raise errors.LLMError(
                f'resolve_model: protocol must be "openai" or "anthropic" (got {protocol!r})')
    except errors.LLMError:
        raise
    except Exception as exc:
        raise errors.LLMError(f"failed to list models at {base_url}: {exc}") from exc
    auth = headers.get("Authorization") if headers else None
    key = (base, auth, protocol)
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]
    api_key = core._bearer_key(headers)
    try:
        if protocol == core._OPENAI_PROTOCOL:
            client = openai_backend._openai_client({"base_url": base, "api_key": api_key})
            no_auth = openai_backend._openai_auth_extra(api_key)
        else:
            client = anthropic_backend._anthropic_client({"base_url": base, "api_key": api_key})
            no_auth = anthropic_backend._anthropic_auth_extra(api_key)
    except Exception as exc:
        raise errors.LLMError(f"failed to list models at {base}: {exc}") from exc
    try:
        if no_auth:
            page = client.models.list(timeout=_MODELS_TIMEOUT, extra_headers=no_auth)
        else:
            page = client.models.list(timeout=_MODELS_TIMEOUT)
    except Exception as exc:
        raise errors.LLMError(f"failed to list models at {base}: {exc}") from exc
    data = getattr(page, "data", None)
    if not isinstance(data, list):
        raise errors.LLMError(f"unexpected payload from {base}: no 'data' list ({str(page)[:200]})")
    for item in data:
        item_id = getattr(item, "id", None)
        if item_id is None and isinstance(item, dict):
            item_id = item.get("id")
        if item_id:
            _MODEL_CACHE[key] = item_id
            return item_id
    raise errors.LLMError(f"unexpected payload from {base}: no model id in 'data' ({str(page)[:200]})")


def probe(provider_cfg: dict, timeout: int = 30) -> str:
    """One minimal chat completion with no retries - a connectivity + auth
    check for ping, over the block's protocol (model/messages/max_tokens: 8,
    nothing else, so optional provider-specific body fields can't skew the
    result). Returns the reply text (possibly empty - any 200 proves routing
    + auth); raises LLMError on any failure. Requires an explicit model in
    the provider block."""
    model = provider_cfg.get("model")
    if not model:
        raise errors.LLMError("probe needs an explicit model (set providers.<job>.model)")
    protocol = provider_cfg.get("protocol", core._OPENAI_PROTOCOL)
    if protocol not in (core._OPENAI_PROTOCOL, core._ANTHROPIC_PROTOCOL):
        base = str(provider_cfg.get("base_url", ""))
        raise errors.LLMError(
            f'provider block {base}: protocol must be "openai" or "anthropic" (got {protocol!r})')
    api_key = core._resolved_api_key(provider_cfg)
    if protocol == core._OPENAI_PROTOCOL:
        try:
            base = core._v1_url(str(provider_cfg["base_url"]))
            url = base + "/chat/completions"
            client = openai_backend._openai_client(provider_cfg)
        except Exception as exc:
            raise errors.LLMError(f"probe request to {provider_cfg['base_url']} failed: {exc}") from exc
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 8,
            "timeout": timeout,
        }
        if not api_key:
            kwargs["extra_headers"] = openai_backend._openai_auth_extra(api_key)
        try:
            completion = client.chat.completions.create(**kwargs)
        except openai_backend.openai.APIConnectionError as exc:
            raise errors.LLMError(f"probe request to {url} failed: {exc}") from exc
        except openai_backend.openai.APIStatusError as exc:
            fatal = retry._status_fatal_code(exc)
            detail = f"provider code {fatal} (irrecoverable)" if fatal else ""
            hint, reset_at = retry._retry_after_seconds(exc)
            wait = (f"; rate limit resets in {int(hint)}s ({reset_at})"
                    if hint is not None else "")
            raise errors.LLMError(f"probe HTTP {exc.status_code} from {url}"
                                  f"{': ' + detail if detail else ''}{wait}: {retry._error_text(exc)[:200]}")
        except Exception as exc:
            raise errors.LLMError(f"probe request to {url} failed: {exc}") from exc
        try:
            choices = getattr(completion, "choices", None)
            if isinstance(completion, str) or not choices:
                raise errors.LLMError(f"probe got an unexpected payload from {url}: {str(completion)[:200]}")
            content = getattr(getattr(choices[0], "message", None), "content", None)
            return str(content or "")
        except (TypeError, KeyError, IndexError, AttributeError) as exc:
            raise errors.LLMError(f"probe got an unexpected payload from {url}: {exc}") from exc
    try:
        base = str(provider_cfg["base_url"]).rstrip("/")
        url = base + "/v1/messages"
        client = anthropic_backend._anthropic_client(provider_cfg)
    except Exception as exc:
        raise errors.LLMError(f"probe request to {provider_cfg['base_url']} failed: {exc}") from exc
    kwargs = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 8,
        "timeout": timeout,
    }
    if not api_key:
        kwargs["extra_headers"] = anthropic_backend._anthropic_auth_extra(api_key)
    try:
        message = client.messages.create(**kwargs)
    except anthropic_backend.anthropic.APIConnectionError as exc:
        raise errors.LLMError(f"probe request to {url} failed: {exc}") from exc
    except anthropic_backend.anthropic.APIStatusError as exc:
        hint, reset_at = retry._retry_after_seconds(exc)
        wait = (f"; rate limit resets in {int(hint)}s ({reset_at})"
                if hint is not None else "")
        raise errors.LLMError(f"probe HTTP {exc.status_code} from {url}{wait}: {retry._error_text(exc)[:200]}")
    except Exception as exc:
        raise errors.LLMError(f"probe request to {url} failed: {exc}") from exc
    try:
        blocks = getattr(message, "content", None)
        if isinstance(message, str) or blocks is None:
            raise errors.LLMError(f"probe got an unexpected payload from {url}: {str(message)[:200]}")
        text = "".join(
            block.text for block in blocks
            if getattr(block, "type", None) == "text" and isinstance(getattr(block, "text", None), str))
        return text or ""
    except errors.LLMError:
        raise
    except (TypeError, KeyError, IndexError, AttributeError) as exc:
        raise errors.LLMError(f"probe got an unexpected payload from {url}: {exc}") from exc
