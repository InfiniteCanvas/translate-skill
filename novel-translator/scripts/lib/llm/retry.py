"""Retry policy and provider-error classification for the LLM ladder.

_DEFAULT_RETRY is the fallback policy for a hand-built provider block passed
to chat() outside a loaded config. config.DEFAULTS["retry"] is the authored
layer-0 policy; the copy here exists so this module has no import-time
dependency on a config that tests may monkeypatch after import. core.chat
reads it through this module object at call time, so a swap takes effect.

Sleeping is the backends' job: each backend module owns its own time
binding, and nothing here imports time.
"""

import random
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

_DEFAULT_RETRY = {
    "max_attempts": 4,
    "backoff_seconds": [5, 30, 120],
    "max_wait_seconds": 300,
    "jitter": 0.25,
    "respect_retry_after": True,
}

ZAI_FATAL_CODES = frozenset({
    "1000",
    "1001",
    "1003",
    "1005",
    "1113",
    "1220",
    "1309",
    "1311",
    "1313",
    "1314",
    "1315",
    "1210",
    "1211",
    "1212",
    "1213",
    "1214",
    "1215",
    "1221",
    "1222",
    "1261",
    "1301",
})


def _fatal_code(payload) -> str | None:
    """The provider's business error code from a parsed error body, or None.

    Tolerates every shape that can show up: the SDK's unwrapped error object
    (`{"code": 1214, ...}` -- openai lifts `error` out of the envelope when
    building its status exceptions), the raw wrapped envelope
    (`{"error": {"code": ...}}`), a non-object body, a missing/None `error`,
    an `error` that is not an object, and an `int` code where the vendor
    documented a string. Returns a string in every case so the comparison
    against ZAI_FATAL_CODES cannot miss on type.

    Never raises. A malformed body is not itself a reason to lose the real
    HTTP status, which the caller still needs for the ordinary ladder.
    """
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        error = payload if "code" in payload else None
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    if code is None or isinstance(code, bool):
        return None
    return str(code).strip() or None


def _status_fatal_code(exc) -> str | None:
    """The code from an SDK status error when it is one retrying cannot fix,
    else None. The SDK hands the parsed body over as `exc.body` -- UNWRAPPED
    to the inner error object on openai (openai/_client.py lifts `error` out
    of the envelope), so both shapes are read; a string body falls back to
    the raw response's JSON."""
    payload = getattr(exc, "body", None)
    if not isinstance(payload, dict):
        try:
            payload = exc.response.json()
        except Exception:
            return None
    code = _fatal_code(payload)
    return code if code in ZAI_FATAL_CODES else None


def _error_text(exc) -> str:
    """The provider's error text for messages and the guided-JSON regex: the
    body when the SDK kept it as a string, else the raw response text."""
    if isinstance(getattr(exc, "body", None), str):
        return exc.body
    try:
        return exc.response.text
    except Exception:
        return str(exc)


def _header_text(headers: object, name: str) -> str | None:
    """One response header as stripped text, or None. Tolerant of the SDK's
    header container being absent or raising (a synthesized test exception)."""
    try:
        value = headers.get(name)  # type: ignore[union-attr]
    except Exception:
        return None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _retry_after_seconds(exc: object) -> tuple[float | None, str | None]:
    """The provider's own wait hint for a retryable status, as
    (seconds_from_now, reset_at_iso) or (None, None).

    Two header families are read, in order:

    * `Retry-After` -- the standard. Either a number of seconds or an HTTP-date
      (RFC 9110); both are accepted.
    * `X-RateLimit-Reset` -- sent by OpenRouter and others. Its format is not
      documented consistently: an epoch in milliseconds (OpenRouter's
      key-management limit), an epoch in seconds, an ISO 8601 timestamp, or a
      plain duration in seconds. All four are recognised by magnitude/parse.

    A malformed or absent hint is not an error: the caller falls back to its
    own backoff schedule.
    """
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    now = datetime.now(timezone.utc)

    def _from_seconds(seconds: float) -> tuple[float, str]:
        seconds = max(0.0, float(seconds))
        reset_at = (now + timedelta(seconds=seconds)).isoformat(timespec="seconds")
        return seconds, reset_at

    raw = _header_text(headers, "retry-after")
    if raw is not None:
        try:
            return _from_seconds(float(raw))
        except ValueError:
            pass
        try:
            when = parsedate_to_datetime(raw)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return _from_seconds((when - now).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass

    raw = _header_text(headers, "x-ratelimit-reset")
    if raw is not None:
        try:
            numeric = float(raw)
        except ValueError:
            numeric = None
        if numeric is not None:
            if numeric > 1e12:
                return _from_seconds(numeric / 1000.0 - now.timestamp())
            if numeric > 1e9:
                return _from_seconds(numeric - now.timestamp())
            return _from_seconds(numeric)
        try:
            when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return _from_seconds((when - now).total_seconds())
        except (TypeError, ValueError):
            pass
    return None, None


def _wait_seconds(policy: dict, failures: int, hint: float | None) -> float:
    """How long to sleep before retry number `failures` (1-based).

    A provider hint is authoritative (and never jittered): the wait is at least
    the hint, so a server naming a longer reset is not hammered early. Without
    a hint, the configured backoff repeats its last entry and receives
    +/- `jitter` to keep many concurrent callers from retrying in lockstep.
    Every computed wait is clamped to `max_wait_seconds`; a hint above that cap
    is rejected by the caller BEFORE this function (it aborts instead of
    sleeping for hours).
    """
    backoff = policy.get("backoff_seconds") or [5]
    index = min(max(failures, 1) - 1, len(backoff) - 1)
    wait = float(backoff[index])
    respect = bool(policy.get("respect_retry_after", True))
    if hint is not None and respect:
        wait = max(wait, float(hint))
    else:
        jitter = float(policy.get("jitter") or 0.0)
        if jitter > 0:
            wait = max(0.0, wait * (1.0 + random.uniform(-jitter, jitter)))
    cap = float(policy.get("max_wait_seconds") or 0.0)
    return min(wait, cap) if cap > 0 else wait
